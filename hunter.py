#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Bonus Hunter — varredura automática da web atrás de promoções, bônus e
rodadas grátis de casas de aposta e cassinos online.

Uso rápido:
    python hunter.py                 # uma varredura completa
    python hunter.py --loop 6h       # roda sozinho, a cada 6 horas
    python hunter.py --agendar 6     # cria tarefa no Agendador do Windows
    python hunter.py --relatorio     # só regera o HTML a partir do banco

Saídas em ./dados/ : ofertas.db (SQLite), relatorio.html, ofertas.json,
ofertas.csv, novas.md e hunter.log
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import logging
import os
import random
import re
import sqlite3
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

import licenciadas
import notificar

BASE = Path(__file__).resolve().parent
DADOS = BASE / "dados"
DADOS.mkdir(exist_ok=True)
BANCO = DADOS / "ofertas.db"
LOG = DADOS / "hunter.log"
APRENDIDAS = DADOS / "marcas_aprendidas.json"

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
]

log = logging.getLogger("hunter")


# --------------------------------------------------------------------------- #
# Infra: log, config, HTTP educado
# --------------------------------------------------------------------------- #

def configurar_log(verboso: bool) -> None:
    log.setLevel(logging.DEBUG if verboso else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%d/%m %H:%M:%S")

    arquivo = logging.FileHandler(LOG, encoding="utf-8")
    arquivo.setFormatter(fmt)
    arquivo.setLevel(logging.DEBUG)
    log.addHandler(arquivo)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    log.addHandler(console)


def carregar_config(caminho: Path) -> dict:
    with open(caminho, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg.setdefault("hubs", [])
    cfg.setdefault("buscas", [])
    cfg.setdefault("sementes", [])
    cfg.setdefault("casas_bet_br", [])
    cfg.setdefault("rotas_promocao", ["/promocoes", "/"])
    cfg.setdefault("fontes_desativadas", [])
    cfg.setdefault("marcas_conhecidas", [])
    cfg.setdefault("dominios_bloqueados", [])
    cfg.setdefault("opcoes", {})
    return cfg


def renderizar_com_js(urls: list[str], timeout: int = 25) -> dict[str, str]:
    """Abre as páginas num Chromium headless. Os sites das casas .bet.br são
    aplicações JavaScript: sem isso vêm 8 caracteres de HTML vazio.

    Precisa do Playwright, que é opcional:
        pip install playwright && playwright install chromium
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.warning("opcoes.casas_com_js está ligado, mas o Playwright não está "
                    "instalado — rode: pip install playwright && playwright install chromium")
        return {}

    resultado: dict[str, str] = {}
    try:
        with sync_playwright() as p:
            navegador = p.chromium.launch(headless=True)
            pagina = navegador.new_page(locale="pt-BR", user_agent=USER_AGENTS[0])
            for url in urls:
                try:
                    pagina.goto(url, timeout=timeout * 1000, wait_until="domcontentloaded")
                    pagina.wait_for_timeout(3500)          # deixa o app montar a tela
                    html_final = pagina.content()
                    if len(html_final) > 2000:
                        resultado[url] = html_final
                        log.debug("renderizado: %s (%d KB)", url, len(html_final) // 1024)
                except Exception as e:
                    log.debug("falha ao renderizar %s: %s", url, type(e).__name__)
            navegador.close()
    except Exception as e:
        log.warning("Playwright não conseguiu abrir o navegador: %s", e)
    log.info("%d/%d páginas de casas renderizadas com JS", len(resultado), len(urls))
    return resultado


def carregar_aprendidas() -> dict[str, dict]:
    """Marcas que o robô descobriu sozinho, com as provas que juntou."""
    if not APRENDIDAS.exists():
        return {}
    try:
        return json.loads(APRENDIDAS.read_text(encoding="utf-8")).get("marcas", {})
    except (json.JSONDecodeError, OSError):
        return {}


def gravar_aprendidas(marcas: dict[str, dict]) -> None:
    APRENDIDAS.write_text(json.dumps(
        {"_comentario": "Marcas descobertas pelo endereço das páginas. 'fontes' são "
                        "as URLs onde apareceu; quanto mais, mais confiável. "
                        "Apague uma linha se for lixo — ele reaprende se reaparecer.",
         "atualizado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
         "marcas": dict(sorted(marcas.items()))},
        ensure_ascii=False, indent=1), encoding="utf-8")


def registrar_aprendizado(aprendidas: dict, url: str, registro,
                          vocabulario: list[str]) -> None:
    """Guarda o nome de casa que apareceu no endereço de uma página.

    Só interessa o que ainda não conhecemos: se a página é /apostas/<nome>/bonus,
    <nome> é quase certamente uma casa — o portal dedicou uma matéria a ela.
    """
    marca = marca_do_slug(url, registro)
    if not marca or marca in vocabulario or registro.licenciada(marca):
        return

    entrada = aprendidas.setdefault(marca, {"vezes": 0, "fontes": [],
                                            "licenciada": False})
    if url not in entrada["fontes"]:
        entrada["fontes"] = (entrada["fontes"] + [url])[:5]
        entrada["vezes"] = entrada.get("vezes", 0) + 1
        entrada["visto_em"] = datetime.now(timezone.utc).isoformat(timespec="seconds")


def montar_vocabulario(cfg: dict, registro) -> list[str]:
    """Junta as três origens de nome de casa, da mais confiável para a menos."""
    vocab: dict[str, None] = {}
    for nome in registro.marcas:                    # 1. lista oficial da SPA
        vocab[nome] = None
    for nome in cfg["marcas_conhecidas"]:           # 2. lista escrita à mão
        vocab[sem_acento(nome)] = None
    for nome, dados in carregar_aprendidas().items():   # 3. aprendidas
        if dados.get("vezes", 0) >= cfg["opcoes"].get("provas_para_aprender", 2):
            vocab[nome] = None
    return list(vocab)


def urls_das_casas(cfg: dict) -> list[str]:
    """Combina os domínios licenciados com as rotas de promoção."""
    urls = []
    for dominio in cfg["casas_bet_br"]:
        dominio = dominio.strip().rstrip("/")
        if not dominio:
            continue
        if not dominio.startswith("http"):
            dominio = "https://www." + dominio.removeprefix("www.")
        for rota in cfg["rotas_promocao"]:
            urls.append(dominio.rstrip("/") + "/" + rota.lstrip("/"))
    return urls


class Navegador:
    """Sessão HTTP com rate limit por domínio, retry e cache de robots.txt."""

    def __init__(self, opcoes: dict):
        self.timeout = opcoes.get("timeout_seg", 20)
        self.pausa = opcoes.get("pausa_entre_dominios_seg", 2.5)
        self.respeitar_robots = opcoes.get("respeitar_robots", True)
        self.sessao = requests.Session()
        self.sessao.headers.update({
            "User-Agent": random.choice(USER_AGENTS),
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        })
        self._ultimo_acesso: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._trava = threading.Lock()

    def _esperar_vez(self, dominio: str) -> None:
        while True:
            with self._trava:
                agora = time.monotonic()
                pronto = self._ultimo_acesso.get(dominio, 0) + self.pausa
                if agora >= pronto:
                    self._ultimo_acesso[dominio] = agora
                    return
                falta = pronto - agora
            time.sleep(min(falta, 1.0))

    def permitido(self, url: str) -> bool:
        if not self.respeitar_robots:
            return True
        partes = urllib.parse.urlsplit(url)
        raiz = f"{partes.scheme}://{partes.netloc}"
        with self._trava:
            conhecido = raiz in self._robots
            rp = self._robots.get(raiz)
        if not conhecido:
            rp = urllib.robotparser.RobotFileParser()
            try:
                resp = self.sessao.get(raiz + "/robots.txt", timeout=self.timeout)
                if resp.status_code == 200 and len(resp.text) < 500_000:
                    rp.parse(resp.text.splitlines())
                else:
                    rp = None          # sem robots.txt legível => liberado
            except requests.RequestException:
                rp = None
            with self._trava:
                self._robots[raiz] = rp
        if rp is None:
            return True
        return rp.can_fetch(self.sessao.headers["User-Agent"], url)

    def buscar_pagina(self, url: str, tentativas: int = 2) -> str | None:
        dominio = urllib.parse.urlsplit(url).netloc
        if not self.permitido(url):
            log.debug("robots.txt bloqueia %s", url)
            return None
        for tentativa in range(tentativas):
            self._esperar_vez(dominio)
            try:
                resp = self.sessao.get(url, timeout=self.timeout, allow_redirects=True)
                if resp.status_code == 200:
                    tipo = resp.headers.get("Content-Type", "")
                    if "html" not in tipo and "text" not in tipo:
                        return None
                    resp.encoding = resp.encoding or resp.apparent_encoding
                    return resp.text
                if resp.status_code in (429, 503):
                    time.sleep(4 * (tentativa + 1))
                    continue
                log.debug("HTTP %s em %s", resp.status_code, url)
                return None
            except requests.RequestException as e:
                log.debug("falha em %s: %s", url, type(e).__name__)
                time.sleep(1.5 * (tentativa + 1))
        return None


# --------------------------------------------------------------------------- #
# Busca na web (DuckDuckGo HTML — sem chave de API)
# --------------------------------------------------------------------------- #

RE_LINK_PROMO = re.compile(
    r"(b[oô]nus|bonus|promoc|promoç|rodadas|giros|gr[aá]tis|gratis|freebet|free-bet|"
    r"sem-deposito|sem-dep[óo]sito|codigo-promo|c[óo]digo-promo|cupom|cashback|"
    r"casas-de-apostas|sites-de-apostas|cassino)", re.I)


def descobrir_links(nav: Navegador, hub: str, limite: int) -> list[str]:
    """A partir de uma página-índice, segue os links internos que cheiram a promoção.

    Vale mais que buscador: os portais organizam as ofertas em subpáginas
    (/bonus-sem-deposito, /giros-gratis, /codigo-promocional-fulano) e é isso
    que queremos, sem depender de um mecanismo de busca que bloqueia robôs.
    """
    corpo = nav.buscar_pagina(hub)
    if not corpo:
        log.warning("hub inacessível: %s", hub)
        return []

    base = urllib.parse.urlsplit(hub)
    achados: dict[str, int] = {}
    for a in BeautifulSoup(corpo, "lxml").find_all("a", href=True):
        url = urllib.parse.urljoin(hub, a["href"]).split("#")[0].split("?")[0]
        parte = urllib.parse.urlsplit(url)
        if parte.netloc != base.netloc or parte.path in ("", "/"):
            continue
        if url == hub or url.rstrip("/") == hub.rstrip("/"):
            continue
        peso = 0
        if RE_LINK_PROMO.search(parte.path):
            peso += 2
        if RE_LINK_PROMO.search(a.get_text(" ")):
            peso += 1
        if peso:
            achados[url] = max(achados.get(url, 0), peso)

    ordenados = sorted(achados, key=lambda u: (-achados[u], len(u)))
    log.info("%d link(s) de promoção em %s", len(ordenados), base.netloc)
    return ordenados[:limite]


def buscar_na_web(nav: Navegador, consulta: str, limite: int) -> list[str]:
    """Reforço oportunista via RSS do Bing. Buscador bloqueia robô e filtra tema de
    aposta, então isso é bônus: a espinha dorsal são os hubs + descobrir_links()."""
    url = ("https://www.bing.com/search?q=" + urllib.parse.quote(consulta) +
           "&format=rss&mkt=pt-BR&count=" + str(limite))
    try:
        resp = nav.sessao.get(url, timeout=nav.timeout)
        if resp.status_code != 200:
            log.debug("busca recusada (HTTP %s): %s", resp.status_code, consulta)
            return []
        sopa = BeautifulSoup(resp.content, "xml")
        urls = [i.find("link").text.strip() for i in sopa.find_all("item")
                if i.find("link") and i.find("link").text.startswith("http")]
        return urls[:limite]
    except (requests.RequestException, AttributeError) as e:
        log.debug("busca falhou: %s", type(e).__name__)
        return []


# --------------------------------------------------------------------------- #
# Extração de ofertas
# --------------------------------------------------------------------------- #

RE_DINHEIRO = re.compile(r"R\$\s?\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?", re.I)
RE_RODADAS = re.compile(
    r"\b(\d{1,4})\s*(?:rodadas?|giros?|free\s?spins?|spins?)\s*(?:gr[áa]tis|gratuit[oa]s?|free)?",
    re.I)
# O "%" só conta perto de palavra de bônus — senão "casa 100% brasileira" viraria oferta.
RE_PERCENTUAL = re.compile(
    r"b[ôo]nus\s+de\s+(\d{2,3})\s?%"
    r"|(\d{2,3})\s?%\s*(?:de\s+|em\s+)?"
    r"(?:b[ôo]nus|extra|cashback|de\s+volta|at[ée]\s*R?\$|do\s+(?:seu\s+)?(?:primeiro\s+)?dep[óo]sito)",
    re.I)
RE_CUPOM = re.compile(
    r"(?:c[óo]digo|cupom|promo\s?code)\s*(?:promocional|de\s*b[ôo]nus|bonus)?\s*[:\-–]?\s*"
    r"([A-Z][A-Z0-9]{2,14})\b")
RE_ROLLOVER = re.compile(r"\b(\d{1,3})\s?x\b|\brollover\b|\brolagem\b", re.I)
RE_ESPACOS = re.compile(r"[ \t ]+")

GATILHOS = {
    "sem_deposito": [r"sem\s+dep[óo]sito", r"no\s?deposit", r"b[ôo]nus\s+gr[áa]tis",
                     r"gr[áa]tis\s+sem\s+dep[óo]sito", r"cadastro\s+gr[áa]tis"],
    "rodadas_gratis": [r"rodadas?\s+gr[áa]tis", r"giros?\s+gr[áa]tis", r"free\s?spins?",
                       r"giros?\s+gratuitos?", r"\d+\s*(?:rodadas?|giros?)\b",
                       r"rodadas?\s+b[ôo]nus"],
    "aposta_gratis": [r"aposta\s+gr[áa]tis", r"free\s?bets?", r"freebet", r"aposta\s+sem\s+risco",
                      r"palpite\s+gr[áa]tis"],
    "cashback": [r"cashback", r"dinheiro\s+de\s+volta", r"reembolso", r"seguro\s+de\s+aposta"],
    "recarga": [r"b[ôo]nus\s+de\s+recarga", r"reload\s+bonus", r"segundo\s+dep[óo]sito",
                r"dep[óo]sito\s+semanal"],
    "boas_vindas": [r"b[ôo]nus\s+de\s+boas[-\s]?vindas", r"welcome\s+bonus", r"primeiro\s+dep[óo]sito",
                    r"b[ôo]nus\s+de\s+cadastro"],
    "sorteio": [r"sorteio", r"giveaway", r"torneio", r"premia[çc][ãa]o", r"rifa"],
}
GATILHOS_RE = {k: [re.compile(p, re.I) for p in v] for k, v in GATILHOS.items()}

RUIDO = re.compile(
    r"(cookie|pol[íi]tica de privacidade|termos e condi[çc][õo]es|jogue com responsabilidade"
    r"|proibido para menores|\+?18\s?\+|todos os direitos reservados|assine|newsletter"
    r"|aceitar\s+todos|configura[çc][õo]es de cookies)", re.I)

# Texto que explica em vez de ofertar: FAQ, guia, matéria didática.
RE_PERGUNTA = re.compile(
    r"^(o que|como|quais|qual|quando|onde|por que|porque|existe[m]?|vale a pena|é possível|"
    r"quanto|quem|d[áa] para|posso|devo|ainda existe)", re.I)
RE_DIDATICO = re.compile(
    r"(neste artigo|nesta p[áa]gina|nos t[óo]picos a seguir|saiba mais|entenda como|"
    r"vamos explicar|voc[êe] vai conhecer|significa que|funcionam? de forma|"
    r"diferentemente d|em resumo|por exemplo,|geralmente|costumam ser|frequentemente)", re.I)
# Verbo de chamada — sinal de oferta de verdade, não de explicação.
RE_CHAMADA = re.compile(
    r"\b(ganhe|receba|resgate|aproveite|cadastre|deposite|aposte|gire|leve|garanta|"
    r"abra sua conta|use o c[óo]digo|ao se cadastrar|ao depositar)\b", re.I)
# Números que não são bônus: piso de depósito, taxa, avaliação.
RE_NUMERO_ENGANOSO = re.compile(
    r"(a partir de\s*R?\$|dep[óo]sito m[íi]nimo|saque m[íi]nimo|valor m[íi]nimo|"
    r"saque m[áa]ximo|ganho m[áa]ximo|aposta m[áa]xima|limite de saque|"
    r"\bm[íi]n\.?\s*R\$|\bm[áa]x\.?\s*R\$|por transa[çc][ãa]o|taxa de saque|"
    r"odds? m[íi]nimas?|nota\s*\d|avalia[çc][ãa]o|reclame aqui|consumidor\.gov)", re.I)

# Os tipos que o usuário quer ver primeiro: dinheiro ou giro sem pôr do bolso.
PRIORITARIOS = ("sem_deposito", "rodadas_gratis", "aposta_gratis")

ROTULOS = {
    "sem_deposito": "Sem depósito",
    "rodadas_gratis": "Rodadas grátis",
    "aposta_gratis": "Aposta grátis / freebet",
    "cashback": "Cashback",
    "recarga": "Recarga",
    "boas_vindas": "Boas-vindas",
    "sorteio": "Sorteio / torneio",
    "outro": "Outro",
}


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFKC", texto)
    return RE_ESPACOS.sub(" ", texto).strip()


def sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", texto.lower())
                   if unicodedata.category(c) != "Mn")


def extrair_blocos(sopa: BeautifulSoup) -> list[tuple[str, str]]:
    """Devolve (texto, título mais próximo acima). O título costuma trazer a marca."""
    for tag in sopa(["script", "style", "noscript", "svg", "form", "iframe"]):
        tag.decompose()

    # Menu e rodapé só saem se forem mesmo menu e rodapé: tem site que enfia o
    # artigo inteiro dentro de um <header>, e aí a limpeza levaria tudo junto.
    total = len(sopa.get_text(" "))
    for tag in sopa(["nav", "header", "footer", "aside"]):
        tamanho = len(tag.get_text(" "))
        if tamanho < 4000 and (not total or tamanho < 0.25 * total):
            tag.decompose()

    blocos: list[tuple[str, str]] = []
    titulo_atual = ""
    for el in sopa.find_all(["h1", "h2", "h3", "h4", "p", "li", "td", "dd", "figcaption"]):
        texto = normalizar(el.get_text(" "))
        if el.name[0] == "h":
            if 3 <= len(texto) <= 160:
                titulo_atual = texto
            continue
        if not (20 <= len(texto) <= 500):
            continue
        if len(texto) > 320:
            for pedaco in re.split(r"(?<=[.!?;])\s+(?=[A-ZÀ-Ú0-9])", texto):
                pedaco = pedaco.strip()
                if 20 <= len(pedaco) <= 320:
                    blocos.append((pedaco, titulo_atual))
        else:
            blocos.append((texto, titulo_atual))
    return blocos


def classificar(bloco: str) -> list[str]:
    achados = [tipo for tipo, regexes in GATILHOS_RE.items()
               if any(r.search(bloco) for r in regexes)]
    return achados


def pontuar(bloco: str, tipos: list[str]) -> tuple[int, dict]:
    """Score de relevância + dados estruturados. Só pontua alto quem traz número."""
    dados: dict = {}
    score = 0

    dinheiro = RE_DINHEIRO.findall(bloco)
    if dinheiro:
        dados["valor"] = dinheiro[0]
        score += 2

    m = RE_RODADAS.search(bloco)
    if m and m.group(1).isdigit() and 1 <= int(m.group(1)) <= 2000:
        dados["rodadas"] = int(m.group(1))
        score += 2

    m = RE_PERCENTUAL.search(bloco)
    if m:
        pct = int(m.group(1) or m.group(2))
        if 10 <= pct <= 500:
            dados["percentual"] = pct
            score += 2

    m = RE_CUPOM.search(bloco)
    if m:
        cupom = m.group(1)
        if cupom.upper() not in {"BONUS", "CODIGO", "CUPOM", "PROMO", "AQUI", "VER",
                                 "PARA", "COMO", "MAIS", "OFERTA"}:
            dados["cupom"] = cupom
            score += 3

    dados["duro"] = any(k in dados for k in ("valor", "rodadas", "percentual", "cupom"))

    if "sem_deposito" in tipos:
        score += 3                      # o mais procurado
    if "rodadas_gratis" in tipos or "aposta_gratis" in tipos:
        score += 2
    if RE_CHAMADA.search(bloco):
        score += 2                      # "ganhe", "receba", "use o código"…
    if RE_ROLLOVER.search(bloco):
        dados["rollover"] = True

    if RE_PERGUNTA.match(bloco) or bloco.rstrip().endswith("?"):
        score -= 4                      # pergunta de FAQ, não é oferta
    if RE_DIDATICO.search(bloco):
        score -= 3                      # texto explicativo
    if RUIDO.search(bloco):
        score -= 3
    if RE_NUMERO_ENGANOSO.search(bloco):
        score -= 3

    return score, dados


# Pedaços de URL que não são nome de casa.
SLUG_LIXO = {
    "apostas", "aposta", "sites", "site", "casas", "casa", "bonus", "bônus",
    "promocao", "promocoes", "codigo", "codigos", "cupom", "cupons", "cassino",
    "cassinos", "online", "gratis", "rodadas", "giros", "melhores", "melhor",
    "plataformas", "plataforma", "esportivas", "esportiva", "esportes", "br",
    "com", "www", "index", "html", "php", "blog", "noticias", "artigo", "guia",
    "review", "analise", "sem", "deposito", "cadastro", "boas", "vindas",
    "freebet", "cashback", "de", "do", "da", "com-bonus", "e", "top", "lista",
    "reais", "real", "dicas", "palpites", "futebol", "hoje", "agora", "novo",
    "nova", "novos", "novas", "melhor", "com", "para", "seu", "sua", "que",
}
RE_SLUG_AFIXO = re.compile(
    r"^(codigo[-_]?(promocional|de[-_]?bonus|bonus)?|cupom|bonus|promocao|"
    r"review|analise|melhores?)[-_]+|"
    r"[-_]+(bonus|promocao|review|analise|codigo|cupom|gratis|brasil|\d{4})$", re.I)


def marca_do_slug(url: str, registro=None) -> str:
    """Extrai o nome da casa do endereço da página.

    Os portais organizam o conteúdo por casa: /apostas/bet7k/bonus,
    /sites-de-apostas/codigo-promocional-novibet.html, /betmgm-bonus.html.
    É a pista mais confiável que existe — a matéria inteira é sobre aquela casa.
    """
    caminho = urllib.parse.urlsplit(url).path.lower()
    caminho = re.sub(r"\.(html?|php|aspx?)$", "", caminho)

    candidatos: list[str] = []
    for pedaco in caminho.strip("/").split("/"):
        if pedaco in SLUG_LIXO:
            continue        # /cassino/ é seção do site, não a casa "Cassino"

        # Marca oficial tem prioridade sobre a limpeza: "esportes-da-sorte" é
        # uma casa licenciada, mas "esportes" e "da" estão na lista de lixo e
        # o descascamento a destruiria.
        if registro is not None:
            oficial = registro.canonica(pedaco.replace("-", " "))
            if oficial:
                return oficial

        anterior = None
        while pedaco != anterior:                 # tira afixos em cascata
            anterior = pedaco
            pedaco = RE_SLUG_AFIXO.sub("", pedaco).strip("-_")

        # Descasca palavra genérica das pontas: "do-cupom-kto" -> "kto".
        partes = [p for p in pedaco.split("-") if p]
        while partes and (partes[0] in SLUG_LIXO or partes[0].isdigit()):
            partes.pop(0)
        while partes and (partes[-1] in SLUG_LIXO or partes[-1].isdigit()):
            partes.pop()
        pedaco = "-".join(partes)

        if not pedaco or pedaco in SLUG_LIXO:
            continue
        if not (3 <= len(pedaco) <= 22) or pedaco.isdigit():
            continue
        if all(p in SLUG_LIXO for p in pedaco.split("-")):
            continue
        candidatos.append(pedaco.replace("_", "-"))

    # O último segmento útil costuma ser o mais específico. Marca oficial passa
    # sempre; nome desconhecido só passa se tiver cara de casa de aposta.
    for candidato in reversed(candidatos):
        if registro is not None:
            oficial = registro.canonica(candidato.replace("-", " "))
            if oficial:
                return oficial
        if parece_casa(candidato):
            return candidato
    return ""


# Palavras que aparecem em slug de matéria, não em nome de casa.
SLUG_NAO_MARCA = {
    "conteudo", "publicitario", "slots", "slot", "aviator", "basquete", "volei",
    "tenis", "carreira", "collaboration", "economia", "autoexclusao", "irregulares",
    "autorizadas", "confiavel", "confiaveis", "seguras", "seguro", "tigre", "fortune",
    "bonanza", "roleta", "blaze-crash", "mines", "spaceman", "penalty", "aposte",
    "ranking", "resenha", "opiniao", "tutorial", "regras", "estrategia", "estrategias",
    "pagamento", "pagamentos", "metodos", "metodo", "saque", "saques", "deposito",
}
RE_CONFRONTO = re.compile(r"\b[a-z]+-x-[a-z]+\b")        # brighton-x-roma


def parece_casa(slug: str) -> bool:
    """Filtra slug de matéria comum, que não é nome de casa de aposta.

    Nome de casa é quase sempre uma palavra só ("betano", "bet7k", "novibet").
    Slug de matéria é composto ("como-apostar-em-rugby", "chelsea-x-milan").
    E, no mercado brasileiro, o nome quase sempre carrega bet/aposta/cassino.
    """
    s = slug.lower()
    if RE_CONFRONTO.search(s) or "-" in s:
        return False                                     # composto: é matéria
    if s in SLUG_NAO_MARCA or s in SLUG_LIXO:
        return False
    if not (4 <= len(s) <= 22):
        return False
    if any(p in s for p in ("bet", "cassino", "casino", "aposta", "jogo")):
        return True
    # "game" só vale na ponta do nome: solto no meio ele casa dentro de
    # "pagamento" — pa-GAME-nto — e transforma a seção de pagamentos numa casa.
    return s.startswith(("game", "games")) or s.endswith(("game", "games"))


def _casa_no_texto(marca: str, alvo_compacto: str, alvo: str) -> bool:
    """Casamento por palavra inteira — 'bra' não pode bater dentro de 'brasileiro'."""
    n = sem_acento(marca)
    if re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", alvo):
        return True
    # Ponte entre "Estrela Bet" no texto e "estrelabet" na lista. Exige nome longo:
    # com 5 letras, "super" casaria dentro de "Superspin".
    compacta = re.sub(r"[\s.\-_]+", "", n)
    return len(compacta) >= 8 and compacta in alvo_compacto


def detectar_marca(textos: list[str], marcas: list[str], registro=None,
                   marca_pagina: str = "") -> str:
    """Ordem de confiança: bloco > título da seção > slug da URL > título da página.

    Marca curta ou ambígua ("ai", "big", "bra" são casas licenciadas de verdade)
    só é aceita vinda do slug ou de um título — no meio do texto corrido daria
    falso positivo em qualquer frase em português.
    """
    def ambigua(m: str) -> bool:
        if registro is not None:
            return registro.ambigua(m)
        return len(sem_acento(m)) < 4

    for texto in textos:
        if not texto:
            continue
        alvo = sem_acento(texto)
        alvo_compacto = re.sub(r"[\s.\-_]+", "", alvo)
        achadas = [m for m in marcas
                   if not ambigua(m) and _casa_no_texto(m, alvo_compacto, alvo)]
        if achadas:
            return max(achadas, key=len)      # "estrela bet" ganha de "bet"

    # Marca ambígua só entra por aqui: o endereço da página é declaração explícita
    # de que a matéria é sobre aquela casa.
    return marca_pagina


def analisar_pagina(url: str, texto_html: str, cfg: dict,
                    registro=None, vocabulario: list[str] | None = None) -> list[dict]:
    sopa = BeautifulSoup(texto_html, "lxml")
    titulo = normalizar(sopa.title.get_text()) if sopa.title else ""
    dominio = urllib.parse.urlsplit(url).netloc.lower()
    marcas = vocabulario if vocabulario is not None else cfg["marcas_conhecidas"]
    minimo = cfg["opcoes"].get("score_minimo", 2)
    marca_pagina = marca_do_slug(url, registro)

    vistos: set[str] = set()
    ofertas: list[dict] = []
    for bloco, titulo_secao in extrair_blocos(sopa):
        tipos = classificar(bloco)
        tipos += [t for t in classificar(titulo_secao) if t not in tipos]
        if not tipos:
            continue
        score, dados = pontuar(bloco, tipos)

        marca = detectar_marca([bloco, titulo_secao, titulo], marcas,
                               registro, marca_pagina)
        if not marca:
            continue            # bônus sem dono não serve para nada
        if not dados.pop("duro", False):
            continue            # sem valor, rodada, % ou cupom não é oferta:
                                # "Cadastre-se para ter acesso ao Clube VIP" é passo,
                                # não promoção. Verbo de chamada sozinho não basta.

        licenciada = registro.licenciada(marca) if registro else None
        if licenciada:
            score += 1          # casa autorizada vale mais que promessa de site solto
        if score < minimo:
            continue

        chave = re.sub(r"\W+", "", sem_acento(bloco))[:120]
        if chave in vistos:
            continue
        vistos.add(chave)

        principal = next((t for t in ("sem_deposito", "rodadas_gratis", "aposta_gratis",
                                      "cashback", "recarga", "boas_vindas", "sorteio")
                          if t in tipos), "outro")
        ofertas.append({
            "hash": hashlib.sha1(f"{dominio}|{chave}".encode()).hexdigest()[:16],
            "dominio": dominio,
            "marca": registro.canonica(marca) or marca if registro else marca,
            "licenciada": 1 if licenciada else (0 if licenciada is False else -1),
            "marca_pagina": marca_pagina,
            "url": url,
            "titulo": titulo[:200],
            "tipo": principal,
            "tipos": ",".join(tipos),
            "valor": dados.get("valor", ""),
            "rodadas": dados.get("rodadas", 0),
            "percentual": dados.get("percentual", 0),
            "cupom": dados.get("cupom", ""),
            "rollover": 1 if dados.get("rollover") else 0,
            "texto": bloco[:400],
            "score": score,
        })
    ofertas.sort(key=lambda o: -o["score"])
    return ofertas[:25]          # teto por página, evita inundar com uma fonte só


# --------------------------------------------------------------------------- #
# Banco de dados
# --------------------------------------------------------------------------- #

ESQUEMA = """
CREATE TABLE IF NOT EXISTS ofertas (
    hash        TEXT PRIMARY KEY,
    dominio     TEXT NOT NULL,
    marca       TEXT,
    url         TEXT,
    titulo      TEXT,
    tipo        TEXT,
    tipos       TEXT,
    valor       TEXT,
    rodadas     INTEGER DEFAULT 0,
    percentual  INTEGER DEFAULT 0,
    cupom       TEXT,
    rollover    INTEGER DEFAULT 0,
    licenciada  INTEGER DEFAULT -1,
    sumiu_em    TEXT,
    faltas      INTEGER DEFAULT 0,
    texto       TEXT,
    score       INTEGER DEFAULT 0,
    visto_em    TEXT,
    primeira_vez TEXT,
    ultima_vez  TEXT,
    vezes       INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_ultima ON ofertas(ultima_vez);
CREATE INDEX IF NOT EXISTS idx_tipo   ON ofertas(tipo);
CREATE TABLE IF NOT EXISTS execucoes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    inicio TEXT, fim TEXT, paginas INTEGER, ofertas INTEGER, novas INTEGER
);
"""


def abrir_banco() -> sqlite3.Connection:
    con = sqlite3.connect(BANCO)
    con.row_factory = sqlite3.Row
    con.executescript(ESQUEMA)

    # Banco criado antes da etiqueta de licença: acrescenta a coluna sem perder nada.
    existentes = {c["name"] for c in con.execute("PRAGMA table_info(ofertas)")}
    for coluna, tipo in (("licenciada", "INTEGER DEFAULT -1"),
                         ("sumiu_em", "TEXT"),
                         ("faltas", "INTEGER DEFAULT 0")):
        if coluna not in existentes:
            con.execute(f"ALTER TABLE ofertas ADD COLUMN {coluna} {tipo}")
            log.info("banco migrado: coluna '%s' acrescentada", coluna)
    con.commit()
    return con


def salvar(con: sqlite3.Connection, ofertas: list[dict]) -> list[dict]:
    """Grava/atualiza e devolve só as que nunca tinham aparecido."""
    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    novas: list[dict] = []
    for o in ofertas:
        existente = con.execute("SELECT hash FROM ofertas WHERE hash=?", (o["hash"],)).fetchone()
        if existente:
            # Reapareceu: zera o contador de faltas e desfaz um encerramento
            # anterior — promoção que volta ao ar volta a valer.
            con.execute(
                "UPDATE ofertas SET ultima_vez=?, vezes=vezes+1, score=MAX(score,?), "
                "url=?, licenciada=?, faltas=0, sumiu_em=NULL WHERE hash=?",
                (agora, o["score"], o["url"], o.get("licenciada", -1), o["hash"]))
        else:
            con.execute(
                "INSERT INTO ofertas (hash,dominio,marca,url,titulo,tipo,tipos,valor,rodadas,"
                "percentual,cupom,rollover,licenciada,texto,score,primeira_vez,ultima_vez,vezes) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                (o["hash"], o["dominio"], o["marca"], o["url"], o["titulo"], o["tipo"],
                 o["tipos"], o["valor"], o["rodadas"], o["percentual"], o["cupom"],
                 o["rollover"], o.get("licenciada", -1), o["texto"], o["score"],
                 agora, agora))
            novas.append(o)
    con.commit()
    return novas


# Quantas varreduras seguidas a oferta pode faltar antes de ser dada como encerrada.
# Uma falta só pode ser hipo do extrator; duas seguidas na mesma página é sumiço.
FALTAS_PARA_ENCERRAR = 2


def marcar_encerradas(con: sqlite3.Connection, urls_lidas: set[str],
                      hashes_vistos: set[str]) -> list[dict]:
    """Encerra a oferta que sumiu da página onde vivia.

    A regra de ouro: só conta falta se a página foi lida COM SUCESSO nesta
    rodada. Se o site caiu ou deu timeout, o silêncio não prova nada — marcar
    como encerrada aí seria mentir para o usuário.
    """
    if not urls_lidas:
        return []

    agora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    encerradas: list[dict] = []
    lote = list(urls_lidas)

    for i in range(0, len(lote), 400):              # SQLite limita parâmetros
        pedaco = lote[i:i + 400]
        marcadores = ",".join("?" * len(pedaco))
        candidatas = con.execute(
            f"SELECT * FROM ofertas WHERE sumiu_em IS NULL AND url IN ({marcadores})",
            pedaco).fetchall()

        for linha in candidatas:
            if linha["hash"] in hashes_vistos:
                continue                            # continua lá, tudo certo
            faltas = (linha["faltas"] or 0) + 1
            if faltas >= FALTAS_PARA_ENCERRAR:
                con.execute("UPDATE ofertas SET faltas=?, sumiu_em=? WHERE hash=?",
                            (faltas, agora, linha["hash"]))
                encerradas.append(dict(linha))
            else:
                con.execute("UPDATE ofertas SET faltas=? WHERE hash=?",
                            (faltas, linha["hash"]))
    con.commit()
    if encerradas:
        log.info("%d oferta(s) encerrada(s) — sumiram da página de origem",
                 len(encerradas))
    return encerradas


def ofertas_vigentes(con: sqlite3.Connection, dias: int) -> list[sqlite3.Row]:
    corte = (datetime.now(timezone.utc) - timedelta(days=dias)).isoformat(timespec="seconds")
    return con.execute(
        "SELECT * FROM ofertas WHERE ultima_vez >= ? AND sumiu_em IS NULL "
        "ORDER BY score DESC, ultima_vez DESC", (corte,)).fetchall()


# --------------------------------------------------------------------------- #
# Varredura
# --------------------------------------------------------------------------- #

def montar_fila(nav: Navegador, cfg: dict) -> list[str]:
    op = cfg["opcoes"]
    bloqueados = set(cfg["dominios_bloqueados"]) | set(cfg["fontes_desativadas"])

    fila: list[str] = list(cfg["hubs"])
    for hub in cfg["hubs"]:
        fila += descobrir_links(nav, hub, op.get("links_por_hub", 20))

    fila += list(cfg["sementes"])

    for consulta in cfg["buscas"]:
        achados = buscar_na_web(nav, consulta, op.get("resultados_por_busca", 10))
        log.info("busca '%s': %d resultado(s)", consulta[:45], len(achados))
        fila += achados
        time.sleep(op.get("pausa_entre_buscas_seg", 4.0) * random.uniform(0.8, 1.4))

    vistos: set[str] = set()
    limpa: list[str] = []
    for url in fila:
        url = url.split("#")[0]
        dominio = urllib.parse.urlsplit(url).netloc.lower()
        if not dominio or url in vistos:
            continue
        if any(b in dominio for b in bloqueados):
            continue
        vistos.add(url)
        limpa.append(url)
    return limpa[:op.get("max_paginas", 70)]


def varrer(cfg: dict) -> tuple[int, list[dict], list[dict], list[dict], list[str]]:
    """Devolve (páginas lidas, ofertas novas, vigentes, encerradas, casas recém-autorizadas)."""
    op = cfg["opcoes"]
    nav = Navegador(op)
    inicio = datetime.now(timezone.utc).isoformat(timespec="seconds")

    registro = licenciadas.carregar()
    vocabulario = montar_vocabulario(cfg, registro)
    log.info("vocabulário: %d marcas (%d oficiais da SPA)",
             len(vocabulario), len(registro.marcas))

    fila = montar_fila(nav, cfg)
    log.info("%d páginas na fila", len(fila))

    aprendidas = carregar_aprendidas()
    todas: list[dict] = []
    urls_lidas: set[str] = set()        # só as que responderam de verdade
    paginas_ok = 0
    with ThreadPoolExecutor(max_workers=op.get("threads", 4)) as pool:
        futuros = {pool.submit(nav.buscar_pagina, url): url for url in fila}
        for fut in as_completed(futuros):
            url = futuros[fut]
            try:
                corpo = fut.result()
            except Exception as e:                       # rede é imprevisível
                log.debug("erro em %s: %s", url, e)
                continue
            if not corpo:
                continue
            paginas_ok += 1
            urls_lidas.add(url)
            try:
                achadas = analisar_pagina(url, corpo, cfg, registro, vocabulario)
            except Exception as e:
                log.debug("erro ao analisar %s: %s", url, e)
                continue
            registrar_aprendizado(aprendidas, url, registro, vocabulario)
            if achadas:
                log.info("%2d oferta(s) em %s", len(achadas), urllib.parse.urlsplit(url).netloc)
            todas += achadas

    gravar_aprendidas(aprendidas)

    # Sites das casas .bet.br: só rendem alguma coisa com um navegador de verdade.
    if op.get("casas_com_js"):
        for url, corpo in renderizar_com_js(urls_das_casas(cfg),
                                            op.get("timeout_seg", 20)).items():
            paginas_ok += 1
            try:
                achadas = analisar_pagina(url, corpo, cfg)
            except Exception as e:
                log.debug("erro ao analisar %s: %s", url, e)
                continue
            if achadas:
                log.info("%2d oferta(s) em %s", len(achadas), urllib.parse.urlsplit(url).netloc)
            todas += achadas

    con = abrir_banco()
    novas = salvar(con, todas)
    encerradas = marcar_encerradas(con, urls_lidas, {o["hash"] for o in todas})
    con.execute("INSERT INTO execucoes (inicio,fim,paginas,ofertas,novas) VALUES (?,?,?,?,?)",
                (inicio, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 paginas_ok, len(todas), len(novas)))
    con.commit()
    vigentes = [dict(r) for r in ofertas_vigentes(con, op.get("dias_para_expirar", 21))]
    con.close()

    log.info("%d páginas lidas · %d ofertas detectadas · %d novas · %d encerradas · %d vigentes",
             paginas_ok, len(todas), len(novas), len(encerradas), len(vigentes))
    return paginas_ok, novas, vigentes, encerradas, registro.novas


# --------------------------------------------------------------------------- #
# Relatórios
# --------------------------------------------------------------------------- #

def exportar(vigentes: list[dict], novas: list[dict]) -> None:
    (DADOS / "ofertas.json").write_text(
        json.dumps({"gerado_em": datetime.now().isoformat(timespec="seconds"),
                    "total": len(vigentes), "ofertas": vigentes},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    colunas = ["marca", "tipo", "valor", "rodadas", "percentual", "cupom",
               "score", "dominio", "url", "texto", "ultima_vez"]
    with open(DADOS / "ofertas.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=colunas, extrasaction="ignore")
        w.writeheader()
        w.writerows(vigentes)

    linhas = [f"# Novas ofertas — {datetime.now():%d/%m/%Y %H:%M}", ""]
    if novas:
        for o in sorted(novas, key=lambda x: -x["score"]):
            extra = " · ".join(filter(None, [
                o["valor"], f"{o['rodadas']} rodadas" if o["rodadas"] else "",
                f"{o['percentual']}%" if o["percentual"] else "",
                f"cupom {o['cupom']}" if o["cupom"] else ""]))
            linhas.append(f"- **{o['marca']}** — {ROTULOS.get(o['tipo'], o['tipo'])}"
                          f"{' (' + extra + ')' if extra else ''}  \n"
                          f"  {o['texto'][:180]}  \n  <{o['url']}>")
    else:
        linhas.append("_Nenhuma oferta inédita nesta rodada._")
    (DADOS / "novas.md").write_text("\n".join(linhas), encoding="utf-8")

    gerar_html(vigentes, {o["hash"] for o in novas})


def gerar_html(vigentes: list[dict], hashes_novos: set[str]) -> None:
    def esc(s) -> str:
        return html.escape(str(s or ""))

    por_tipo: dict[str, int] = {}
    for o in vigentes:
        por_tipo[o["tipo"]] = por_tipo.get(o["tipo"], 0) + 1

    # Prioridade: grátis / sem depósito primeiro, e dentro disso o maior score.
    vigentes = sorted(vigentes, key=lambda o: (o["tipo"] not in PRIORITARIOS, -o["score"]))
    prioritarias = sum(1 for o in vigentes if o["tipo"] in PRIORITARIOS)
    licenciadas_n = sum(1 for o in vigentes if o.get("licenciada") == 1)

    cartoes = []
    for o in vigentes:
        novo = o["hash"] in hashes_novos
        etiquetas = []
        if o["valor"]:
            etiquetas.append(f'<span class="tag">{esc(o["valor"])}</span>')
        if o["rodadas"]:
            etiquetas.append(f'<span class="tag">{o["rodadas"]} rodadas</span>')
        if o["percentual"]:
            etiquetas.append(f'<span class="tag">{o["percentual"]}%</span>')
        if o["cupom"]:
            etiquetas.append(f'<span class="tag cupom">cupom {esc(o["cupom"])}</span>')
        if o["rollover"]:
            etiquetas.append('<span class="tag alerta">tem rollover</span>')
        visto = o["ultima_vez"][:10] if o["ultima_vez"] else ""
        lic = o.get("licenciada", -1)
        selo = ('<span class="lic sim" title="Autorizada pela SPA/Ministério da Fazenda">'
                '✓ licenciada</span>' if lic == 1 else
                '<span class="lic nao" title="Não consta na lista oficial da SPA">'
                '⚠ sem licença</span>' if lic == 0 else "")
        prio = o["tipo"] in PRIORITARIOS
        cartoes.append(f"""
      <article class="card{' destaque' if prio else ''}" data-tipo="{esc(o['tipo'])}"
               data-novo="{int(novo)}" data-lic="{lic}" data-prio="{int(prio)}"
               data-busca="{esc((o['marca'] + ' ' + o['texto']).lower())}">
        <header>
          <h3>{esc(o['marca'])}</h3>
          {'<span class="novo">novo</span>' if novo else ''}
          <span class="tipo">{esc(ROTULOS.get(o['tipo'], o['tipo']))}</span>
          {selo}
        </header>
        <p class="texto">{esc(o['texto'])}</p>
        <div class="tags">{''.join(etiquetas)}</div>
        <footer>
          <a href="{esc(o['url'])}" target="_blank" rel="noopener nofollow">{esc(o['dominio'])}</a>
          <span class="meta">score {o['score']} · visto em {esc(visto)}</span>
        </footer>
      </article>""")

    filtros = "".join(
        f'<button data-filtro="{esc(t)}">{esc(ROTULOS.get(t, t))} <b>{n}</b></button>'
        for t, n in sorted(por_tipo.items(), key=lambda kv: -kv[1]))

    doc = f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Bonus Hunter — {len(vigentes)} ofertas</title>
<style>
  :root {{ --bg:#0f1115; --card:#171a21; --linha:#262b36; --txt:#e6e8ee; --dim:#9aa3b2;
           --acc:#4ade80; --alerta:#fbbf24; }}
  @media (prefers-color-scheme: light) {{
    :root {{ --bg:#f6f7f9; --card:#fff; --linha:#e3e6ec; --txt:#14171f; --dim:#5b6472;
             --acc:#15803d; --alerta:#b45309; }} }}
  * {{ box-sizing:border-box }}
  body {{ margin:0; padding:24px; background:var(--bg); color:var(--txt);
          font:15px/1.5 system-ui,Segoe UI,sans-serif; }}
  h1 {{ font-size:22px; margin:0 0 4px }}
  .sub {{ color:var(--dim); font-size:13px; margin-bottom:18px }}
  .barra {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:18px; align-items:center }}
  button {{ background:var(--card); color:var(--txt); border:1px solid var(--linha);
            border-radius:20px; padding:6px 13px; cursor:pointer; font-size:13px }}
  button.on {{ border-color:var(--acc); color:var(--acc) }}
  button b {{ color:var(--dim); font-weight:600 }}
  input {{ background:var(--card); color:var(--txt); border:1px solid var(--linha);
           border-radius:20px; padding:7px 14px; font-size:13px; min-width:220px; flex:1 }}
  .grade {{ display:grid; gap:12px; grid-template-columns:repeat(auto-fill,minmax(330px,1fr)) }}
  .card {{ background:var(--card); border:1px solid var(--linha); border-radius:12px; padding:14px }}
  .card.destaque {{ border-color:color-mix(in srgb, var(--acc) 45%, var(--linha)) }}
  .lic {{ font-size:11px; border-radius:6px; padding:2px 7px; white-space:nowrap }}
  .lic.sim {{ background:color-mix(in srgb, var(--acc) 15%, transparent); color:var(--acc) }}
  .lic.nao {{ background:color-mix(in srgb, var(--alerta) 18%, transparent); color:var(--alerta) }}
  .card header {{ display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:8px }}
  .card h3 {{ margin:0; font-size:15px; text-transform:capitalize }}
  .tipo {{ font-size:11px; color:var(--dim); border:1px solid var(--linha);
           border-radius:6px; padding:2px 7px }}
  .novo {{ font-size:11px; background:var(--acc); color:var(--bg); border-radius:6px;
           padding:2px 7px; font-weight:700 }}
  .texto {{ margin:0 0 10px; font-size:13.5px; color:var(--txt) }}
  .tags {{ display:flex; flex-wrap:wrap; gap:6px; margin-bottom:10px }}
  .tag {{ font-size:12px; background:color-mix(in srgb, var(--acc) 15%, transparent);
          color:var(--acc); border-radius:6px; padding:2px 8px }}
  .tag.cupom {{ font-family:ui-monospace,Consolas,monospace }}
  .tag.alerta {{ background:color-mix(in srgb, var(--alerta) 15%, transparent); color:var(--alerta) }}
  .card footer {{ display:flex; justify-content:space-between; gap:8px; font-size:11.5px;
                  color:var(--dim); border-top:1px solid var(--linha); padding-top:9px }}
  .card footer a {{ color:var(--dim) }}
  .rodape {{ margin-top:28px; color:var(--dim); font-size:12px; border-top:1px solid var(--linha);
             padding-top:14px }}
</style></head><body>
<h1>Bonus Hunter</h1>
<div class="sub">{len(vigentes)} ofertas vigentes · {len(hashes_novos)} novas ·
  {prioritarias} grátis/sem depósito · {licenciadas_n} de casa licenciada ·
  atualizado em {datetime.now():%d/%m/%Y %H:%M}</div>
<div class="barra">
  <input id="q" placeholder="filtrar por marca ou texto…">
  <button data-filtro="todos" class="on">Todos <b>{len(vigentes)}</b></button>
  <button data-filtro="prio">Grátis / sem depósito <b>{prioritarias}</b></button>
  <button data-filtro="lic">Só licenciadas <b>{licenciadas_n}</b></button>
  <button data-filtro="novo">Só novos <b>{len(hashes_novos)}</b></button>
  {filtros}
</div>
<div class="grade" id="grade">{''.join(cartoes) or '<p>Nada encontrado ainda.</p>'}</div>
<p class="rodape">Gerado automaticamente a partir de páginas públicas. Confira sempre os termos
  (rollover, prazo, jogos elegíveis) na fonte antes de aderir. Apostas são para maiores de 18 anos.</p>
<script>
  const cards=[...document.querySelectorAll('.card')], botoes=[...document.querySelectorAll('[data-filtro]')];
  let filtro='todos', termo='';
  function aplicar(){{
    for(const c of cards){{
      const okF = filtro==='todos'
        || (filtro==='novo' ? c.dataset.novo==='1'
        : filtro==='prio'   ? c.dataset.prio==='1'
        : filtro==='lic'    ? c.dataset.lic==='1'
        : c.dataset.tipo===filtro);
      const okQ = !termo || c.dataset.busca.includes(termo);
      c.style.display = (okF && okQ) ? '' : 'none';
    }}
  }}
  botoes.forEach(b=>b.onclick=()=>{{
    botoes.forEach(x=>x.classList.remove('on')); b.classList.add('on');
    filtro=b.dataset.filtro; aplicar();
  }});
  document.getElementById('q').oninput=e=>{{ termo=e.target.value.toLowerCase().trim(); aplicar(); }};
</script></body></html>"""
    (DADOS / "relatorio.html").write_text(doc, encoding="utf-8")


# --------------------------------------------------------------------------- #
# Modos de execução
# --------------------------------------------------------------------------- #

def parse_intervalo(txt: str) -> int:
    m = re.fullmatch(r"(\d+)\s*([smhd]?)", txt.strip().lower())
    if not m:
        raise argparse.ArgumentTypeError("use algo como 30m, 6h ou 1d")
    n, unidade = int(m.group(1)), m.group(2) or "h"
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unidade]


OPCOES_MENU = {
    "1": ("a cada 1 hora", 3600),
    "2": ("a cada 3 horas", 3 * 3600),
    "3": ("a cada 6 horas", 6 * 3600),
    "4": ("a cada 12 horas", 12 * 3600),
    "5": ("a cada 24 horas", 24 * 3600),
    "6": ("só uma vez, agora", 0),
}


def menu_inicial() -> int | None:
    """Devolve o intervalo em segundos, 0 para rodada única, None para sair."""
    print("\n" + "═" * 60)
    print("  🎰  BONUS HUNTER — caçador de promoções de aposta e cassino")
    print("═" * 60)

    cfg_avisos = notificar.carregar()
    canais = []
    if cfg_avisos.get("whatsapp", {}).get("ativo"):
        canais.append("WhatsApp " + cfg_avisos["whatsapp"]["telefone"][:-4] + "****")
    if cfg_avisos.get("telegram", {}).get("ativo"):
        canais.append("Telegram")
    if cfg_avisos.get("notificacao_windows", True):
        canais.append("balão do Windows")
    if canais:
        print("  Avisos: " + ", ".join(canais))
    else:
        print("  Avisos desligados (rode 'python configurar.py' para ligar)")
    print("  O resultado aparece nesta tela e em dados/relatorio.html de qualquer forma.")

    print("\n  De quanto em quanto tempo você quer varrer a web?\n")
    print("    [1] a cada 1 hora        [4] a cada 12 horas")
    print("    [2] a cada 3 horas       [5] a cada 24 horas")
    print("    [3] a cada 6 horas       [6] só uma vez, agora")
    print("    [7] outro intervalo (ex.: 45m, 8h)")
    print("    [0] sair\n")

    while True:
        try:
            escolha = input("  Escolha: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if escolha == "0":
            return None
        if escolha in OPCOES_MENU:
            rotulo, segundos = OPCOES_MENU[escolha]
            print(f"  → {rotulo}\n")
            return segundos
        if escolha == "7":
            bruto = input("  Intervalo (ex.: 45m, 8h, 2d): ").strip()
            try:
                segundos = parse_intervalo(bruto)
            except argparse.ArgumentTypeError:
                print("  Não entendi. Use algo como 45m, 8h ou 2d.")
                continue
            if segundos < 300:
                print("  Muito curto — o mínimo é 5 minutos, para não martelar os sites.")
                continue
            print(f"  → a cada {formatar_duracao(segundos)}\n")
            return segundos
        print("  Opção inválida.")


def formatar_duracao(segundos: int) -> str:
    h, resto = divmod(int(segundos), 3600)
    m, s = divmod(resto, 60)
    if h and m:
        return f"{h}h{m:02d}"
    if h:
        return f"{h}h"
    if m:
        return f"{m}min"
    return f"{s}s"


def esperar_com_contador(segundos: int) -> bool:
    """Contagem regressiva. Devolve False se o usuário interromper com Ctrl+C."""
    fim = time.monotonic() + segundos
    alvo = datetime.now() + timedelta(seconds=segundos)
    print(f"\n  Próxima varredura às {alvo:%d/%m %H:%M}  ·  Ctrl+C volta ao menu")
    try:
        while True:
            falta = fim - time.monotonic()
            if falta <= 0:
                break
            h, resto = divmod(int(falta), 3600)
            m, s = divmod(resto, 60)
            print(f"\r  aguardando… {h:02d}:{m:02d}:{s:02d}   ", end="", flush=True)
            time.sleep(min(1.0, falta))
        print("\r" + " " * 40 + "\r", end="")
        return True
    except KeyboardInterrupt:
        print("\r" + " " * 40 + "\r", end="")
        return False


def _cor(codigo: str) -> str:
    """ANSI só quando a saída é um terminal de verdade (não em arquivo/agendador)."""
    return codigo if sys.stdout.isatty() and os.name != "java" else ""


def imprimir_relatorio(vigentes: list[dict], novas: list[dict], limite: int = 15,
                       encerradas: list[dict] | None = None,
                       casas_novas: list[str] | None = None) -> None:
    """O relatório na tela, logo depois da varredura."""
    zero, forte, fraco, verde, amarelo = (_cor("\033[0m"), _cor("\033[1m"), _cor("\033[2m"),
                                          _cor("\033[32m"), _cor("\033[33m"))
    largura = 78
    hashes_novos = {o["hash"] for o in novas}

    print(f"\n{forte}{'═' * largura}{zero}")
    print(f"{forte}  RESULTADO — {datetime.now():%d/%m/%Y %H:%M}{zero}")
    print(f"{forte}{'═' * largura}{zero}")

    if casas_novas:
        print(f"\n  {verde}★ {len(casas_novas)} CASA(S) RECÉM-AUTORIZADA(S) PELA SPA:{zero}")
        print(f"    {', '.join(casas_novas)}")

    if encerradas:
        print(f"\n  {amarelo}✖ {len(encerradas)} oferta(s) encerrada(s) "
              f"— sumiram da página de origem:{zero}")
        for o in encerradas[:5]:
            print(f"    {fraco}{o['marca'][:18]:18} {o['texto'][:52]}{zero}")
        if len(encerradas) > 5:
            print(f"    {fraco}…e mais {len(encerradas) - 5}{zero}")
        print()

    if not vigentes:
        print("  Nada encontrado. Confira dados/hunter.log.")
        return

    por_tipo: dict[str, int] = {}
    for o in vigentes:
        por_tipo[o["tipo"]] = por_tipo.get(o["tipo"], 0) + 1
    resumo = " · ".join(f"{ROTULOS.get(t, t)}: {n}"
                        for t, n in sorted(por_tipo.items(), key=lambda kv: -kv[1]))
    marcas = len({o["marca"] for o in vigentes})
    licenciadas_n = sum(1 for o in vigentes if o.get("licenciada") == 1)
    print(f"  {len(vigentes)} ofertas vigentes · {marcas} casas · "
          f"{verde}{len(novas)} novas{zero}")
    print(f"  {licenciadas_n} de casa licenciada · "
          f"{len(vigentes) - licenciadas_n} sem licença ou não identificada")
    print(f"  {fraco}{resumo}{zero}\n")

    # Novas primeiro; sem novidade, mostra as mais fortes do acervo.
    # Dentro de cada grupo, grátis / sem depósito vem na frente.
    mostrar = novas if novas else vigentes
    mostrar = sorted(mostrar, key=lambda o: (o["tipo"] not in PRIORITARIOS,
                                             -o["score"]))[:limite]
    if not novas:
        print(f"  {fraco}Nenhuma oferta inédita nesta rodada — melhores do acervo:{zero}\n")

    for o in mostrar:
        etiqueta = f"{verde}● NOVA{zero} " if o["hash"] in hashes_novos else "  "
        detalhes = " · ".join(filter(None, [
            o["valor"], f"{o['rodadas']} rodadas" if o["rodadas"] else "",
            f"{o['percentual']}%" if o["percentual"] else "",
            f"{amarelo}cupom {o['cupom']}{zero}" if o["cupom"] else ""]))
        rotulo = ROTULOS.get(o["tipo"], o["tipo"]).split(" / ")[0]
        lic = o.get("licenciada", -1)
        selo = (f"{verde}✓licenciada{zero}" if lic == 1 else
                f"{amarelo}⚠ sem licença{zero}" if lic == 0 else f"{fraco}—{zero}")
        print(f"  {etiqueta}{forte}{o['marca'][:20]:<20}{zero} "
              f"{fraco}{rotulo:<16}{zero} {selo}  {fraco}score {o['score']}{zero}")
        if detalhes:
            print(f"          {detalhes}")
        texto = o["texto"][:150] + ("…" if len(o["texto"]) > 150 else "")
        print(f"          {texto}")
        print(f"          {fraco}{o['url']}{zero}\n")

    restantes = len(novas) - len(mostrar) if novas else 0
    if restantes > 0:
        print(f"  {fraco}…e mais {restantes} nova(s) no relatório.{zero}")
    print(f"  {fraco}Confira rollover e prazo na fonte antes de aderir.{zero}")
    print(f"{forte}{'═' * largura}{zero}")


def rodar_varredura(cfg: dict, abrir: bool, forcar_aviso: bool = False) -> bool:
    """Uma varredura completa + exportação + aviso. False se interrompida."""
    try:
        _, novas, vigentes, encerradas, casas_novas = varrer(cfg)
    except KeyboardInterrupt:
        log.info("varredura cancelada")
        return False
    except Exception as e:
        log.exception("erro na varredura: %s", e)
        return True

    exportar(vigentes, novas)
    relatorio = DADOS / "relatorio.html"

    # Sem novidade o robô fica quieto. --forcar-aviso ignora isso e manda as
    # melhores do acervo — serve para testar se o canal está mesmo funcionando.
    a_avisar = novas
    if forcar_aviso and not novas and vigentes:
        a_avisar = sorted(vigentes, key=lambda o: -o["score"])[:10]
        log.info("--forcar-aviso: mandando as %d melhores do acervo", len(a_avisar))

    try:
        notificar.avisar(a_avisar, len(vigentes), relatorio, casas_novas)
    except Exception as e:
        log.warning("falha ao enviar aviso: %s", e)

    imprimir_relatorio(vigentes, novas, encerradas=encerradas, casas_novas=casas_novas)
    print(f"  → relatório completo: {relatorio}")
    if abrir:
        try:
            os.startfile(relatorio)
        except OSError:
            pass
    return True


def agendar_windows(horas: int) -> None:
    import subprocess
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    comando = f'"{exe}" "{BASE / "hunter.py"}" --uma-vez'
    resultado = subprocess.run(
        ["schtasks", "/Create", "/TN", "BonusHunter", "/TR", comando,
         "/SC", "HOURLY", "/MO", str(horas), "/F"],
        capture_output=True, text=True)
    print(resultado.stdout or resultado.stderr)
    if resultado.returncode == 0:
        print(f"Tarefa 'BonusHunter' criada: roda a cada {horas}h em segundo plano.")
        print("Para remover:  schtasks /Delete /TN BonusHunter /F")


def main() -> int:
    ap = argparse.ArgumentParser(description="Caçador automático de bônus de apostas e cassinos")
    ap.add_argument("--config", type=Path, default=BASE / "sources.json")
    ap.add_argument("--loop", type=parse_intervalo, metavar="INTERVALO",
                    help="roda continuamente (ex.: 6h, 90m)")
    ap.add_argument("--agendar", type=int, metavar="HORAS",
                    help="cria tarefa no Agendador do Windows e sai")
    ap.add_argument("--relatorio", action="store_true", help="só regera o HTML do banco atual")
    ap.add_argument("--uma-vez", action="store_true", help="uma varredura, sem menu")
    ap.add_argument("--configurar", action="store_true", help="assistente de avisos")
    ap.add_argument("--forcar-aviso", action="store_true",
                    help="avisa mesmo sem novidade (para testar o canal)")
    ap.add_argument("--abrir", action="store_true", help="abre o relatório ao terminar")
    ap.add_argument("-v", "--verboso", action="store_true")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    configurar_log(args.verboso)

    if args.configurar:
        import configurar
        return configurar.main()

    if args.agendar:
        agendar_windows(args.agendar)
        return 0

    cfg = carregar_config(args.config)

    if args.relatorio:
        con = abrir_banco()
        vigentes = [dict(r) for r in ofertas_vigentes(con, cfg["opcoes"].get("dias_para_expirar", 21))]
        con.close()
        exportar(vigentes, [])
        imprimir_relatorio(vigentes, [])
        print(f"  → relatório completo: {DADOS / 'relatorio.html'}")
        if args.abrir:
            os.startfile(DADOS / "relatorio.html")
        return 0

    # Modos não-interativos: --uma-vez (usado pelo Agendador) e --loop N
    if args.uma_vez or args.loop:
        while True:
            rodar_varredura(cfg, args.abrir, args.forcar_aviso)
            if not args.loop:
                return 0
            log.info("próxima varredura em %s", formatar_duracao(args.loop))
            try:
                time.sleep(args.loop)
            except KeyboardInterrupt:
                log.info("encerrado")
                return 0

    # Modo interativo: menu, roda, espera, e volta ao menu se interromper
    while True:
        intervalo = menu_inicial()
        if intervalo is None:
            print("  Até mais.\n")
            return 0

        while True:
            if not rodar_varredura(cfg, args.abrir, args.forcar_aviso):
                break                       # Ctrl+C na varredura → volta ao menu
            if intervalo == 0:
                print("\n  Rodada única concluída.\n")
                return 0
            if not esperar_com_contador(intervalo):
                break                       # Ctrl+C na espera → volta ao menu
        print("\n  Varredura interrompida — de volta ao menu.")


if __name__ == "__main__":
    sys.exit(main())
