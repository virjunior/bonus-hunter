#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Envio de avisos do Bonus Hunter: WhatsApp (via CallMeBot) e balão do Windows.

Só dispara quando há oferta inédita. Nunca manda mensagem para terceiros —
o destino é sempre o número gravado em config_local.json pelo próprio usuário.
"""

from __future__ import annotations

import json
import logging
import subprocess
import textwrap
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
CONFIG_LOCAL = BASE / "config_local.json"
CALLMEBOT = "https://api.callmebot.com/whatsapp.php"
LIMITE_MENSAGEM = 3000          # CallMeBot corta mensagens muito longas
MAX_MENSAGENS = 3               # teto por varredura, para não virar spam

log = logging.getLogger("hunter.notificar")

ROTULOS = {
    "sem_deposito": "Sem depósito",
    "rodadas_gratis": "Rodadas grátis",
    "aposta_gratis": "Aposta grátis",
    "cashback": "Cashback",
    "recarga": "Recarga",
    "boas_vindas": "Boas-vindas",
    "sorteio": "Sorteio/torneio",
    "outro": "Promoção",
}

# Tipos que furam o score mínimo: são o que o usuário pediu para não perder.
PRIORITARIOS = ("sem_deposito", "rodadas_gratis", "aposta_gratis")

PADRAO = {
    "whatsapp": {"ativo": False, "telefone": "", "apikey": ""},
    "telegram": {"ativo": False, "token": "", "chat_id": "", "enviar_relatorio": True},
    "notificacao_windows": True,
    "max_ofertas_por_aviso": 10,
    "score_minimo_aviso": 3,
}


# --------------------------------------------------------------------------- #
# Configuração
# --------------------------------------------------------------------------- #

def carregar() -> dict:
    cfg = json.loads(json.dumps(PADRAO))          # cópia profunda do padrão
    if CONFIG_LOCAL.exists():
        try:
            salvo = json.loads(CONFIG_LOCAL.read_text(encoding="utf-8"))
            for chave, valor in salvo.items():
                if isinstance(valor, dict) and isinstance(cfg.get(chave), dict):
                    cfg[chave].update(valor)
                else:
                    cfg[chave] = valor
        except (json.JSONDecodeError, OSError) as e:
            log.warning("config_local.json ilegível (%s); usando padrões", e)
    return cfg


def gravar(cfg: dict) -> None:
    CONFIG_LOCAL.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def normalizar_telefone(numero: str) -> str:
    """'(11) 99999-9999' -> '+5511999999999' (assume Brasil se vier sem DDI)."""
    digitos = "".join(c for c in numero if c.isdigit())
    if not digitos:
        return ""
    if numero.strip().startswith("+"):
        return "+" + digitos
    if len(digitos) <= 11:                        # DDD + número, sem país
        digitos = "55" + digitos
    return "+" + digitos


# --------------------------------------------------------------------------- #
# WhatsApp
# --------------------------------------------------------------------------- #

def enviar_whatsapp(texto: str, cfg: dict | None = None) -> bool:
    cfg = cfg or carregar()
    wpp = cfg.get("whatsapp", {})
    if not wpp.get("ativo") or not wpp.get("telefone") or not wpp.get("apikey"):
        log.debug("WhatsApp não configurado; pulando envio")
        return False

    ok_geral = True
    for i, pedaco in enumerate(fatiar(texto, LIMITE_MENSAGEM)[:MAX_MENSAGENS]):
        if i:
            time.sleep(3)                          # CallMeBot limita a cadência
        try:
            resp = requests.get(
                CALLMEBOT,
                params={"phone": wpp["telefone"], "text": pedaco, "apikey": wpp["apikey"]},
                timeout=30,
            )
            corpo = (resp.text or "").lower()
            if resp.status_code == 200 and "error" not in corpo and "apikey" not in corpo:
                log.info("aviso enviado no WhatsApp (%d caracteres)", len(pedaco))
            else:
                log.warning("CallMeBot recusou: HTTP %s — %s",
                            resp.status_code, resp.text[:200].replace("\n", " "))
                ok_geral = False
        except requests.RequestException as e:
            log.warning("falha ao enviar WhatsApp: %s", type(e).__name__)
            ok_geral = False
    return ok_geral


def link_wa_me(texto: str, cfg: dict | None = None) -> str:
    """Fallback: link que abre a conversa com a mensagem pronta."""
    cfg = cfg or carregar()
    fone = "".join(c for c in cfg.get("whatsapp", {}).get("telefone", "") if c.isdigit())
    return f"https://wa.me/{fone}?text={urllib.parse.quote(texto[:1500])}"


def fatiar(texto: str, limite: int) -> list[str]:
    """Quebra respeitando as linhas, para não cortar uma oferta no meio."""
    partes, atual = [], ""
    for linha in texto.split("\n"):
        if len(linha) > limite:
            linha = textwrap.shorten(linha, limite - 3, placeholder="…")
        if len(atual) + len(linha) + 1 > limite:
            partes.append(atual.rstrip())
            atual = ""
        atual += linha + "\n"
    if atual.strip():
        partes.append(atual.rstrip())
    return partes or [texto[:limite]]


# --------------------------------------------------------------------------- #
# Telegram (API oficial, sem intermediário)
# --------------------------------------------------------------------------- #

LIMITE_TELEGRAM = 3800          # o limite real é 4096; sobra folga para as tags


def _api_telegram(token: str, metodo: str) -> str:
    return f"https://api.telegram.org/bot{token}/{metodo}"


def enviar_telegram(texto: str, cfg: dict | None = None) -> bool:
    cfg = cfg or carregar()
    tg = cfg.get("telegram", {})
    if not tg.get("ativo") or not tg.get("token") or not tg.get("chat_id"):
        log.debug("Telegram não configurado; pulando envio")
        return False

    ok_geral = True
    for i, pedaco in enumerate(fatiar(texto, LIMITE_TELEGRAM)):
        if i:
            time.sleep(1)
        try:
            resp = requests.post(
                _api_telegram(tg["token"], "sendMessage"),
                json={"chat_id": tg["chat_id"], "text": pedaco, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=30,
            )
            if resp.status_code == 200 and resp.json().get("ok"):
                log.info("aviso enviado no Telegram (%d caracteres)", len(pedaco))
            else:
                log.warning("Telegram recusou: HTTP %s — %s",
                            resp.status_code, resp.text[:200])
                ok_geral = False
        except (requests.RequestException, ValueError) as e:
            log.warning("falha ao enviar Telegram: %s", type(e).__name__)
            ok_geral = False
    return ok_geral


def enviar_arquivo_telegram(caminho: Path, legenda: str = "", cfg: dict | None = None) -> bool:
    """Manda o relatório HTML como anexo — o WhatsApp via CallMeBot não faz isso."""
    cfg = cfg or carregar()
    tg = cfg.get("telegram", {})
    if not (tg.get("ativo") and tg.get("token") and tg.get("chat_id")):
        return False
    if not caminho.exists():
        return False
    try:
        with open(caminho, "rb") as f:
            resp = requests.post(
                _api_telegram(tg["token"], "sendDocument"),
                data={"chat_id": tg["chat_id"], "caption": legenda[:1000]},
                files={"document": (caminho.name, f, "text/html")},
                timeout=90,
            )
        if resp.status_code == 200 and resp.json().get("ok"):
            log.info("relatório enviado no Telegram")
            return True
        log.warning("Telegram recusou o anexo: HTTP %s", resp.status_code)
    except (requests.RequestException, ValueError, OSError) as e:
        log.warning("falha ao anexar relatório: %s", type(e).__name__)
    return False


def descobrir_chat_id(token: str) -> tuple[str, str]:
    """Lê as mensagens recentes do bot e devolve (chat_id, nome). Exige que o
    usuário já tenha mandado algo para o bot — é o que autoriza o contato."""
    try:
        resp = requests.get(_api_telegram(token, "getUpdates"), timeout=30)
        dados = resp.json()
        if not dados.get("ok"):
            return "", dados.get("description", "token recusado")
        for item in reversed(dados.get("result", [])):
            msg = item.get("message") or item.get("edited_message") or {}
            chat = msg.get("chat") or {}
            if chat.get("id"):
                nome = chat.get("first_name") or chat.get("title") or chat.get("username") or ""
                return str(chat["id"]), nome
        return "", "nenhuma mensagem encontrada"
    except (requests.RequestException, ValueError) as e:
        return "", f"erro de rede ({type(e).__name__})"


def validar_token(token: str) -> tuple[bool, str]:
    try:
        resp = requests.get(_api_telegram(token, "getMe"), timeout=20)
        dados = resp.json()
        if dados.get("ok"):
            return True, "@" + dados["result"].get("username", "?")
        return False, dados.get("description", "token inválido")
    except (requests.RequestException, ValueError) as e:
        return False, f"erro de rede ({type(e).__name__})"


# --------------------------------------------------------------------------- #
# Mensagem
# --------------------------------------------------------------------------- #

def _detalhes(o: dict) -> str:
    return " · ".join(filter(None, [
        o.get("valor") or "",
        f"{o['rodadas']} rodadas" if o.get("rodadas") else "",
        f"{o['percentual']}%" if o.get("percentual") else "",
        f"cupom {o['cupom']}" if o.get("cupom") else "",
    ]))


def _esc_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def montar_mensagem(novas: list[dict], total_vigentes: int, maximo: int = 10,
                    formato: str = "whatsapp") -> str:
    """formato: 'whatsapp' (*negrito*) ou 'telegram' (HTML)."""
    tg = formato == "telegram"
    negrito = (lambda s: f"<b>{_esc_html(s)}</b>") if tg else (lambda s: f"*{s}*")
    italico = (lambda s: f"<i>{_esc_html(s)}</i>") if tg else (lambda s: f"_{s}_")
    limpo = _esc_html if tg else (lambda s: s)

    escolhidas = sorted(novas, key=lambda o: (o.get("tipo") not in PRIORITARIOS,
                                              -o.get("score", 0)))[:maximo]
    linhas = [f"🎰 {negrito('Bonus Hunter')} — {len(novas)} oferta(s) nova(s)",
              italico(f"{datetime.now():%d/%m %H:%M}"), ""]

    for i, o in enumerate(escolhidas, 1):
        detalhes = _detalhes(o)
        texto = textwrap.shorten(o.get("texto", ""), 160, placeholder="…")
        lic = o.get("licenciada", -1)
        selo = " ✅" if lic == 1 else " ⚠️ sem licença" if lic == 0 else ""
        estrela = "⭐ " if o.get("tipo") in PRIORITARIOS else ""
        linhas.append(f"{i}) {estrela}{negrito(str(o.get('marca', '?')))} — "
                      f"{limpo(ROTULOS.get(o.get('tipo'), 'Promoção'))}{selo}")
        if detalhes:
            linhas.append("   " + limpo(detalhes))
        linhas.append("   " + limpo(texto))
        linhas.append("   " + limpo(o.get("url", "")))
        linhas.append("")

    if len(novas) > len(escolhidas):
        linhas.append(f"…e mais {len(novas) - len(escolhidas)} no relatório.")
    linhas.append(f"Total vigente: {total_vigentes} ofertas.")
    linhas.append("⭐ = grátis/sem depósito · ✅ = casa autorizada pela SPA")
    linhas.append("⚠️ Confira rollover e prazo na fonte antes de aderir.")
    return "\n".join(linhas)


# --------------------------------------------------------------------------- #
# Balão do Windows
# --------------------------------------------------------------------------- #

def notificar_windows(titulo: str, texto: str) -> bool:
    ps = f"""
$ErrorActionPreference='Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom, ContentType=WindowsRuntime] > $null
$xml = New-Object Windows.Data.Xml.Dom.XmlDocument
$xml.LoadXml(@'
<toast><visual><binding template="ToastText02">
<text id="1">{_xml_seguro(titulo)}</text><text id="2">{_xml_seguro(texto)}</text>
</binding></visual></toast>
'@)
$toast = New-Object Windows.UI.Notifications.ToastNotification $xml
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier(
  '{{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}}\\WindowsPowerShell\\v1.0\\powershell.exe').Show($toast)
"""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=25)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        log.debug("balão do Windows indisponível: %s", type(e).__name__)
        return False


def _xml_seguro(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
             .replace("'", "&apos;").replace('"', "&quot;"))[:220]


# --------------------------------------------------------------------------- #
# Ponto de entrada usado pelo hunter
# --------------------------------------------------------------------------- #

def avisar(novas: list[dict], total_vigentes: int, caminho_relatorio: Path,
           casas_novas: list[str] | None = None) -> None:
    """Chamado ao fim de cada varredura. Silencioso quando não há novidade."""
    cfg = carregar()

    # Casa recém-autorizada pela SPA é notícia por si só, mesmo sem oferta nova.
    if casas_novas:
        aviso = (f"🏛️ {len(casas_novas)} casa(s) recém-autorizada(s) pela SPA:\n"
                 + "\n".join(f"• {c}" for c in casas_novas))
        if cfg.get("telegram", {}).get("ativo"):
            enviar_telegram(f"<b>{_esc_html('Lista oficial atualizada')}</b>\n\n"
                            + _esc_html(aviso), cfg)
        if cfg.get("whatsapp", {}).get("ativo"):
            enviar_whatsapp("*Lista oficial atualizada*\n\n" + aviso, cfg)

    if not novas:
        log.info("sem ofertas inéditas — nenhum aviso enviado")
        return

    minimo = cfg.get("score_minimo_aviso", 3)
    relevantes = [o for o in novas
                  if o.get("score", 0) >= minimo or o.get("tipo") in PRIORITARIOS]
    if not relevantes:
        log.info("%d novas, nenhuma acima do score mínimo de aviso", len(novas))
        return
    # Grátis / sem depósito primeiro; dentro do grupo, o maior score.
    relevantes.sort(key=lambda o: (o.get("tipo") not in PRIORITARIOS, -o.get("score", 0)))

    maximo = cfg.get("max_ofertas_por_aviso", 10)
    mensagem = montar_mensagem(relevantes, total_vigentes, maximo)
    (caminho_relatorio.parent / "ultimo_aviso.txt").write_text(mensagem, encoding="utf-8")

    if cfg.get("whatsapp", {}).get("ativo"):
        if not enviar_whatsapp(mensagem, cfg):
            log.warning("WhatsApp falhou — mensagem salva em dados/ultimo_aviso.txt")

    tg = cfg.get("telegram", {})
    if tg.get("ativo"):
        enviar_telegram(montar_mensagem(relevantes, total_vigentes, maximo, "telegram"), cfg)
        if tg.get("enviar_relatorio", True):
            enviar_arquivo_telegram(
                caminho_relatorio,
                f"Relatório completo — {total_vigentes} ofertas vigentes", cfg)

    if cfg.get("notificacao_windows", True):
        resumo = ", ".join(o.get("marca", "?") for o in relevantes[:4])
        notificar_windows(f"{len(relevantes)} promoção(ões) nova(s)",
                          f"{resumo} — abra o relatório para ver os detalhes.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    teste = ("🎰 *Bonus Hunter* — teste de conexão\n"
             f"_{datetime.now():%d/%m %H:%M}_\nSe você recebeu isto, está tudo certo.")
    print("WhatsApp:", "ok" if enviar_whatsapp(teste) else "não configurado / falhou")
    print("Balão do Windows:", "ok" if notificar_windows("Bonus Hunter", "Teste de notificação.") else "falhou")
