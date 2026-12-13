#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Assistente de configuração do Bonus Hunter — liga o aviso no WhatsApp.

    python configurar.py

Grava tudo em config_local.json, que fica só neste computador.
"""

from __future__ import annotations

import sys
from datetime import datetime

import notificar

BOT_CALLMEBOT = "+34 621 331 709"
FRASE = "I allow callmebot to send me messages"


def linha(c: str = "─", n: int = 66) -> None:
    print(c * n)


def perguntar(rotulo: str, atual: str = "") -> str:
    sufixo = f" [{atual}]" if atual else ""
    resposta = input(f"{rotulo}{sufixo}: ").strip()
    return resposta or atual


def sim_nao(pergunta: str, padrao: bool = True) -> bool:
    marca = "S/n" if padrao else "s/N"
    r = input(f"{pergunta} ({marca}): ").strip().lower()
    if not r:
        return padrao
    return r.startswith("s") or r.startswith("y")


def configurar_telegram(cfg: dict) -> None:
    tg = cfg["telegram"]
    linha("═")
    print("  TELEGRAM")
    linha("═")

    if not sim_nao("\nQuer receber as promoções no Telegram?", True):
        tg["ativo"] = False
        return

    print("""
O Telegram usa a API oficial, sem intermediário. Vantagens sobre o WhatsApp aqui:
mensagem longa inteira e o relatório HTML chega como anexo.

  1. No Telegram, abra uma conversa com  @BotFather
  2. Mande  /newbot  e siga as perguntas (nome e um usuário terminado em "bot")
  3. Ele responde com um token, algo como  1234567890:AAF...
""")
    token = perguntar("Cole o token do seu bot", tg.get("token", ""))
    if not token:
        print("Sem token não dá para seguir. Telegram fica desligado.")
        tg["ativo"] = False
        return

    ok, detalhe = notificar.validar_token(token)
    if not ok:
        print(f"Token recusado: {detalhe}")
        tg["ativo"] = False
        return
    print(f"  → bot {detalhe} reconhecido.")

    print(f"""
  4. Agora abra a conversa com {detalhe} e mande qualquer coisa (um "oi" serve).
     É isso que autoriza o bot a te escrever.
""")
    input("Feito? Aperte ENTER para eu descobrir seu chat… ")

    chat_id, nome = notificar.descobrir_chat_id(token)
    if not chat_id:
        print(f"Não achei nenhuma mensagem ({nome}).")
        chat_id = perguntar("Se souber, informe o chat_id manualmente", tg.get("chat_id", ""))
        if not chat_id:
            tg["ativo"] = False
            return
    else:
        print(f"  → conversa encontrada: {nome} (chat {chat_id})")

    tg.update({"ativo": True, "token": token.strip(), "chat_id": str(chat_id)})
    tg["enviar_relatorio"] = sim_nao("Anexar o relatório HTML junto do aviso?", True)

    if sim_nao("Mandar uma mensagem de teste agora?", True):
        teste = (f"🎰 <b>Bonus Hunter</b> — teste de conexão\n"
                 f"<i>{datetime.now():%d/%m %H:%M}</i>\n"
                 "Se você recebeu isto, o robô já consegue te avisar por aqui.")
        print("Enviado." if notificar.enviar_telegram(teste, cfg)
              else "Não rolou. Veja dados/hunter.log.")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    cfg = notificar.carregar()
    wpp = cfg["whatsapp"]

    linha("═")
    print("  BONUS HUNTER — configuração dos avisos")
    linha("═")
    print("\n  Você pode ligar os dois canais, um só, ou nenhum.")
    print("  O relatório na tela e os arquivos em dados/ funcionam de qualquer jeito.\n")

    if not sim_nao("Quer receber as promoções novas no WhatsApp?", True):
        wpp["ativo"] = False
        configurar_telegram(cfg)
        cfg["notificacao_windows"] = sim_nao("\nE balão de notificação no Windows?", True)
        notificar.gravar(cfg)
        print(f"\nSalvo em {notificar.CONFIG_LOCAL.name}.")
        return 0

    print(f"""
O envio usa o CallMeBot, um serviço gratuito. Ele só consegue te mandar mensagem
depois que VOCÊ autorizar — é uma liberação única, feita do seu próprio celular:

  1. Salve este número nos contatos:   {BOT_CALLMEBOT}   (nome: CallMeBot)
  2. Abra o WhatsApp e mande para ele exatamente esta frase:

        {FRASE}

  3. Em poucos minutos ele responde com a sua chave (API key).
""")
    linha()

    input("Feito? Aperte ENTER quando tiver a chave em mãos… ")
    print()

    apikey = perguntar("Cole a chave (API key) que o bot respondeu", wpp.get("apikey", ""))
    if not apikey:
        print("\nSem a chave não dá para seguir. Rode de novo quando tiver.")
        return 1

    bruto = perguntar("Seu número do WhatsApp com DDD (ex.: 11999998888)",
                      wpp.get("telefone", ""))
    telefone = notificar.normalizar_telefone(bruto)
    if len(telefone) < 12:
        print(f"\nNúmero '{bruto}' não parece válido. Use DDD + número, ou +55…")
        return 1
    print(f"  → será usado: {telefone}")

    wpp.update({"ativo": True, "telefone": telefone, "apikey": apikey.strip()})

    print()
    configurar_telegram(cfg)

    print()
    cfg["notificacao_windows"] = sim_nao("Quer também o balão de notificação do Windows?", True)

    try:
        cfg["max_ofertas_por_aviso"] = int(
            perguntar("Máximo de ofertas por mensagem", str(cfg["max_ofertas_por_aviso"])))
    except ValueError:
        pass
    try:
        cfg["score_minimo_aviso"] = int(
            perguntar("Score mínimo para avisar (3 = equilibrado, 5 = só as fortes)",
                      str(cfg["score_minimo_aviso"])))
    except ValueError:
        pass

    notificar.gravar(cfg)
    print(f"\nSalvo em {notificar.CONFIG_LOCAL.name}.")

    linha()
    if sim_nao("Mandar uma mensagem de teste no WhatsApp agora?", True):
        teste = ("🎰 *Bonus Hunter* — teste de conexão\n"
                 f"_{datetime.now():%d/%m %H:%M}_\n"
                 "Se você recebeu isto, o robô já consegue te avisar.")
        if notificar.enviar_whatsapp(teste, cfg):
            print("Enviado. Confira o WhatsApp.")
        else:
            print("Não rolou. Confira a chave e o número, e veja dados/hunter.log.")
            print("Alternativa manual:", notificar.link_wa_me(teste, cfg)[:120] + "…")

    print("\nTudo pronto. Agora é só rodar:  python hunter.py")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelado.")
        sys.exit(130)
