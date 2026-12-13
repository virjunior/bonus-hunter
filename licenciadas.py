#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Lista oficial de casas autorizadas pela SPA/Ministério da Fazenda.

Serve para duas coisas:
  1. alimentar o reconhecimento de marcas (189 nomes oficiais contra os ~48
     que dava para escrever à mão);
  2. etiquetar cada oferta como licenciada ou sem licença.

A SPA publica uma planilha em https://www.gov.br/fazenda/... — o link do site
diz "Baixar Arquivo CSV" mas o arquivo é .xlsx. Guardamos uma cópia local em
dados/licenciadas.json para não depender do gov.br a cada varredura.

    python licenciadas.py            # atualiza e mostra um resumo
"""

from __future__ import annotations

import io
import json
import logging
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
DADOS = BASE / "dados"
CACHE = DADOS / "licenciadas.json"
HISTORICO = DADOS / "licenciadas_historico.json"

PAGINA = ("https://www.gov.br/fazenda/pt-br/composicao/orgaos/"
          "secretaria-de-premios-e-apostas/lista-de-empresas")
PLANILHA = PAGINA + "/planilha-de-autorizacoes.xlsx"
VALIDADE_DIAS = 1       # a planilha tem 77 KB; consultar todo dia não pesa,
                        # e casa recém-autorizada aparece no dia seguinte

log = logging.getLogger("hunter.licenciadas")

# Marcas oficiais curtas ou que colidem com palavra comum do português.
# "bra" bateria em "brasileiro", "ai" em "mais", "big" em "Big Bass Bonanza".
# Elas continuam valendo, mas exigem prova forte (aparecer na URL ou no título).
# Casas licenciadas cujo nome é palavra corriqueira. Existem de verdade — "Cassino",
# "Receba", "Super" e "Free" são marcas autorizadas pela SPA — mas encontrar essas
# palavras num texto sobre apostas não prova nada. Só valem quando vêm do endereço
# da página, onde a matéria é declaradamente sobre aquela casa.
AMBIGUAS = {
    "ai", "xx", "bra", "big", "bet", "b1", "bz", "6r", "6z", "5g", "9d", "9f",
    "7k", "p9", "r7", "ux", "cgg", "rdp", "pin", "mma", "ice", "vera", "vert",
    "aposta", "apostar", "apostou", "aposta bet", "aposta1", "apostamax",
    "brasil", "sorte", "jogo", "jogos", "jogao", "jogo online", "jogo de ouro",
    "cassino", "bingo", "receba", "super", "play", "free", "spin", "tiger",
    "bravo", "energia", "tradicional", "pitaco", "casa de apostas", "bolsa de aposta",
    "vip", "rei", "top", "up", "win", "gol", "pix", "vs - versus", "bet.bet",
}


def normalizar(texto: str) -> str:
    texto = unicodedata.normalize("NFD", str(texto).lower())
    return "".join(c for c in texto if unicodedata.category(c) != "Mn").strip()


def _compactar(texto: str) -> str:
    """'Estrela Bet' e 'estrelabet' viram a mesma chave."""
    return re.sub(r"[\s.\-_]+", "", normalizar(texto))


def _variantes(marca: str, consulta: bool = False) -> list[str]:
    """Formas equivalentes de escrever o mesmo nome, para casar os dois lados.

    Com `consulta=True` acrescenta a forma sem o "bet" **inicial**: a planilha
    grafa "7k" e "esportes da sorte", os portais escrevem "Bet7k". Essa forma só
    vale do lado de quem pergunta — se entrasse no índice, "betfast" viraria
    "fast" e emprestaria licença a qualquer texto que citasse a palavra.
    """
    c = _compactar(marca)
    formas = [c]
    sem_bet = re.sub(r"bet$", "", c)
    if len(sem_bet) >= 4 and sem_bet != c:
        formas.append(sem_bet)
    if consulta:
        # Só com dígito no que sobra. "7k", "b1" e "9f" são marcas oficiais de
        # verdade e 2 caracteres bastam; já "betsuper" -> "super" daria o selo
        # de licença a uma casa inventada, porque "Super" também é marca
        # autorizada. Preferimos deixar de reconhecer a reconhecer errado.
        sem_pre = re.sub(r"^bet", "", c)
        if len(sem_pre) >= 2 and sem_pre != c and any(ch.isdigit() for ch in sem_pre):
            formas.append(sem_pre)
    return formas


# --------------------------------------------------------------------------- #
# Download e leitura da planilha
# --------------------------------------------------------------------------- #

def _baixar_planilha(timeout: int = 90) -> dict | None:
    try:
        import openpyxl
    except ImportError:
        log.warning("openpyxl não instalado — rode: pip install openpyxl")
        return None

    cabecalho = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/131.0.0.0 Safari/537.36"}
    try:
        resp = requests.get(PLANILHA, headers=cabecalho, timeout=timeout)
        if resp.status_code != 200:
            log.warning("planilha da SPA respondeu HTTP %s", resp.status_code)
            return None
        planilha = openpyxl.load_workbook(io.BytesIO(resp.content),
                                          read_only=True, data_only=True)
    except (requests.RequestException, ValueError, OSError) as e:
        log.warning("não consegui baixar a lista oficial: %s", type(e).__name__)
        return None

    # A planilha tem três abas com recortes diferentes; a união cobre mais.
    marcas: dict[str, str] = {}          # marca normalizada -> domínio
    dominios: set[str] = set()
    for aba in planilha.sheetnames:
        for linha in planilha[aba].iter_rows(min_row=2, values_only=True):
            if len(linha) < 6:
                continue
            marca, dominio = linha[4], linha[5]
            marca = marca.strip() if isinstance(marca, str) else ""
            dominio = dominio.strip().lower() if isinstance(dominio, str) else ""
            if dominio and ".bet" in dominio:
                dominios.add(dominio)
            if len(marca) > 1 and not marca.upper().startswith("MARCA"):
                marcas.setdefault(normalizar(marca), dominio)

    if len(marcas) < 50:                 # planilha mudou de formato
        log.warning("lista oficial veio com só %d marcas — formato mudou?", len(marcas))
        return None

    return {
        "atualizado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fonte": PLANILHA,
        "marcas": dict(sorted(marcas.items())),
        "dominios": sorted(dominios),
    }


def atualizar(forcar: bool = False) -> dict:
    """Baixa se o cache estiver velho. Se a rede falhar, devolve o cache antigo."""
    cache = _ler_cache()
    if cache and not forcar:
        idade = datetime.now(timezone.utc) - datetime.fromisoformat(cache["atualizado_em"])
        if idade < timedelta(days=VALIDADE_DIAS):
            return cache

    novo = _baixar_planilha()
    if novo:
        novo["novas"], novo["removidas"] = _comparar(cache, novo)
        _registrar_historico(novo)
        DADOS.mkdir(exist_ok=True)
        CACHE.write_text(json.dumps(novo, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("lista oficial atualizada: %d marcas, %d domínios",
                 len(novo["marcas"]), len(novo["dominios"]))
        if novo["novas"]:
            log.info("CASAS RECÉM-AUTORIZADAS: %s", ", ".join(novo["novas"]))
        if novo["removidas"]:
            log.info("casas que saíram da lista: %s", ", ".join(novo["removidas"]))
        novo["recem_baixada"] = True        # só nesta execução; não vai para o disco
        return novo

    if cache:
        log.info("usando cópia local da lista oficial (%d marcas)", len(cache["marcas"]))
        return cache

    log.warning("sem lista oficial — as ofertas ficarão sem etiqueta de licença")
    return {"atualizado_em": "", "marcas": {}, "dominios": []}


def _comparar(antigo: dict | None, novo: dict) -> tuple[list[str], list[str]]:
    """Diferença entre a planilha anterior e a de agora.

    É daqui que sai o aviso de casa nova: marca que aparece na lista de hoje
    e não estava na de antes acabou de ser autorizada pela SPA.
    """
    if not antigo or not antigo.get("marcas"):
        return [], []           # primeira vez: tudo seria "novo", o que não ajuda
    antes, agora = set(antigo["marcas"]), set(novo["marcas"])
    return sorted(agora - antes), sorted(antes - agora)


def _registrar_historico(novo: dict) -> None:
    if not (novo.get("novas") or novo.get("removidas")):
        return
    try:
        historico = json.loads(HISTORICO.read_text(encoding="utf-8")) if HISTORICO.exists() else []
    except (json.JSONDecodeError, OSError):
        historico = []
    historico.append({
        "quando": novo["atualizado_em"],
        "novas": novo["novas"],
        "removidas": novo["removidas"],
        "total": len(novo["marcas"]),
    })
    HISTORICO.write_text(json.dumps(historico[-100:], ensure_ascii=False, indent=1),
                         encoding="utf-8")


def _ler_cache() -> dict | None:
    if not CACHE.exists():
        return None
    try:
        dados = json.loads(CACHE.read_text(encoding="utf-8"))
        if dados.get("marcas") and dados.get("atualizado_em"):
            dados["recem_baixada"] = False      # veio do disco, não da SPA agora
            return dados
    except (json.JSONDecodeError, OSError):
        pass
    return None


# --------------------------------------------------------------------------- #
# Consulta
# --------------------------------------------------------------------------- #

class Registro:
    """Consulta rápida: a marca X tem licença? o domínio Y é oficial?"""

    def __init__(self, dados: dict):
        self.marcas: dict[str, str] = dados.get("marcas", {})
        self.dominios: set[str] = set(dados.get("dominios", []))
        self.atualizado_em = dados.get("atualizado_em", "")
        # Casas recém-autorizadas, só quando a planilha foi baixada nesta rodada.
        # Vindo do cache, o aviso já foi dado antes e não deve repetir.
        recente = dados.get("recem_baixada", False)
        self.novas: list[str] = dados.get("novas", []) if recente else []
        self.removidas: list[str] = dados.get("removidas", []) if recente else []
        # Ordena por tamanho: "aposta ganha" tem que ganhar de "aposta".
        self.nomes = sorted(self.marcas, key=len, reverse=True)
        # Índice sem separadores: a planilha grafa "estrelabet", "f12.bet" e
        # "aposta ganha"; os portais escrevem "Estrela Bet", "F12Bet", "ApostaGanha".
        # A variante sem o "bet" final resolve "vera" (oficial) x "Vera Bet" (portal)
        # e "mr. jack bet" (oficial) x "Mr Jack" (portal).
        self._compacto: dict[str, str] = {}
        for m in self.marcas:
            for chave in _variantes(m):
                self._compacto.setdefault(chave, m)

    def __bool__(self) -> bool:
        return bool(self.marcas)

    def canonica(self, marca: str) -> str:
        """Devolve o nome oficial correspondente, ou '' se não houver."""
        n = normalizar(marca)
        if n in self.marcas:
            return n
        for chave in _variantes(n, consulta=True):
            if chave in self._compacto:
                return self._compacto[chave]
        return ""

    def licenciada(self, marca: str) -> bool | None:
        """True/False, ou None quando não há lista para comparar."""
        if not self.marcas:
            return None
        return bool(self.canonica(marca))

    def dominio_de(self, marca: str) -> str:
        return self.marcas.get(self.canonica(marca), "")

    def ambigua(self, marca: str) -> bool:
        n = normalizar(marca)
        return n in AMBIGUAS or len(n) < 4


def carregar(forcar: bool = False) -> Registro:
    return Registro(atualizar(forcar))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    reg = carregar(forcar="--forcar" in sys.argv)
    print(f"\n{len(reg.marcas)} marcas licenciadas · {len(reg.dominios)} domínios")
    print(f"atualizado em {reg.atualizado_em[:10]}\n")
    nomes = sorted(reg.marcas)
    for i in range(0, min(len(nomes), 60), 4):
        print("  " + "".join(f"{n[:22]:24}" for n in nomes[i:i + 4]))
    print(f"  … e mais {max(0, len(nomes) - 60)}")
    for teste in ["betano", "bet365", "Estrela Bet", "casa inventada xyz"]:
        print(f"\n  {teste:22} licenciada={reg.licenciada(teste)}  "
              f"dominio={reg.dominio_de(teste) or '—'}")
