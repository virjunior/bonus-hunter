#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Demonstração mínima de treinamento — sem biblioteca de IA nenhuma.

Tudo aqui é soma, multiplicação e um laço. É exatamente o que uma biblioteca
como o scikit-learn faz por baixo, só que escrito à mão para dar para ver.

    python aprender_exemplo.py

As 10 frases são reais, tiradas da mesma página que o robô varre. Os rótulos
(oferta / não é oferta) fui eu que dei, olhando uma por uma — e é justamente
esse o ponto: o modelo vai aprender o critério de quem rotulou.
"""

import math
import re
import sys

# --------------------------------------------------------------------------- #
# 1. Os dados. Frase real + rótulo dado à mão (1 = é oferta, 0 = não é)
# --------------------------------------------------------------------------- #

DADOS = [
    ("Betsson : 100 giros grátis, apostas grátis de R$ 15 e mais",          1),
    ("Novibet : 5 giros ou aposta extra de R$ 5 ou R$ 10 na Roleta",        1),
    ("BetMGM : Até R$100 Aposta Grátis + 25 Giros Grátis Toda Semana",      1),
    ("Receba seu bônus grátis : de 50 free spins;",                         1),
    ("Vbet : 20% de cashback + 20 rodadas extras",                          1),

    ("BetMGM : Jogo da Semana com giros extras",                            0),
    ("Bet Dá Sorte : SorteClub com rodadas para reivindicar",               0),
    ("Novibet : free spins para jogos populares",                           0),
    ("Betsson : torneios de cassino com giros adicionais",                  0),
    ("Estrela Bet : promoções semanais no cassino ao vivo",                 0),
]

# --------------------------------------------------------------------------- #
# 2. Transformar texto em número
#
# O computador não soma palavras. Cada característica vira 1 (presente) ou 0.
# Escolhi 6 para a tabela caber na tela — na prática seriam milhares.
# --------------------------------------------------------------------------- #

CARACTERISTICAS = {
    "tem_numero":  lambda t: 1 if re.search(r"\d", t) else 0,
    "tem_R$":      lambda t: 1 if "r$" in t.lower() else 0,
    "gratis":      lambda t: 1 if re.search(r"gr[áa]tis|free", t.lower()) else 0,
    "giros":       lambda t: 1 if re.search(r"giros?|rodadas?|spins?", t.lower()) else 0,
    "vago":        lambda t: 1 if re.search(r"extras|adicionais|populares|semanais|"
                                            r"reivindicar", t.lower()) else 0,
    "porcentagem": lambda t: 1 if "%" in t else 0,
}
NOMES = list(CARACTERISTICAS)


def vetorizar(texto: str) -> list[int]:
    """A frase vira uma lista de 0s e 1s. É isto que o modelo enxerga."""
    return [CARACTERISTICAS[n](texto) for n in NOMES]


# --------------------------------------------------------------------------- #
# 3. O modelo: uma soma com pesos
# --------------------------------------------------------------------------- #

def sigmoide(z: float) -> float:
    """Espreme qualquer número para o intervalo 0..1, virando probabilidade."""
    return 1 / (1 + math.exp(-max(-60, min(60, z))))


def prever(pesos: list[float], vies: float, x: list[int]) -> float:
    soma = vies + sum(p * v for p, v in zip(pesos, x))
    return sigmoide(soma)


# --------------------------------------------------------------------------- #
# 4. O treino
#
# Começa com tudo zerado. Para cada exemplo: chuta, compara com a resposta
# certa, e empurra os pesos um pouco na direção que diminui o erro.
# --------------------------------------------------------------------------- #

def treinar(dados, epocas=60, taxa=0.5, mostrar=(0, 1, 2, 10, 59)):
    pesos = [0.0] * len(NOMES)
    vies = 0.0
    exemplos = [(vetorizar(t), y) for t, y in dados]

    print("\nOs pesos começam todos em zero — o modelo não sabe nada:\n")
    tabela(pesos, vies, "início")

    for epoca in range(epocas):
        erro_total = 0.0
        for x, y in exemplos:
            p = prever(pesos, vies, x)          # o chute
            erro = y - p                        # + se chutou baixo, − se alto
            erro_total += abs(erro)
            for i in range(len(pesos)):         # empurra cada peso
                pesos[i] += taxa * erro * x[i]
            vies += taxa * erro
        if epoca in mostrar:
            tabela(pesos, vies, f"passada {epoca + 1}", erro_total / len(exemplos))
    return pesos, vies


def tabela(pesos, vies, rotulo, erro=None):
    linha = "  ".join(f"{n}={p:+.2f}" for n, p in zip(NOMES, pesos))
    extra = f"   erro médio: {erro:.3f}" if erro is not None else ""
    print(f"  [{rotulo:>10}] {linha}  viés={vies:+.2f}{extra}")


# --------------------------------------------------------------------------- #
# 5. Rodar
# --------------------------------------------------------------------------- #

def main() -> None:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

    print("=" * 78)
    print("  COMO UM MODELO APRENDE — 10 frases reais do seu robô")
    print("=" * 78)

    print("\nCada frase virou 0s e 1s:\n")
    print(f"  {'frase':<52} {'  '.join(n[:6] for n in NOMES)}")
    for texto, y in DADOS:
        v = "     ".join(str(b) for b in vetorizar(texto))
        print(f"  {texto[:50]:<52} {v}   -> {y}")

    pesos, vies = treinar(DADOS)

    print("\n" + "-" * 78)
    print("  O que ele aprendeu, do mais decisivo para o menos:\n")
    for nome, peso in sorted(zip(NOMES, pesos), key=lambda kv: -kv[1]):
        barra = "█" * int(abs(peso) * 4)
        lado = "indica OFERTA" if peso > 0 else "indica NÃO-oferta"
        print(f"    {nome:<12} {peso:+6.2f}  {barra:<20} {lado}")

    print("\n" + "-" * 78)
    print("  Testando em frases que ele NUNCA viu:\n")
    novas = [
        "KTO : 200 rodadas grátis ao apostar R$ 20",
        "Superbet : promoção especial no cassino esta semana",
        "Brazino777 : 300 giros grátis para usuários cadastrados",
        "Bet365 : conheça as vantagens da plataforma",
    ]
    for texto in novas:
        p = prever(pesos, vies, vetorizar(texto))
        veredito = "OFERTA    " if p >= 0.5 else "não-oferta"
        print(f"    {p * 100:5.1f}% -> {veredito}  {texto}")

    print("\n" + "=" * 78)
    print("  Nenhuma dessas 4 frases estava no treino. Ele generalizou a partir")
    print("  das 10 primeiras. Ninguém escreveu a regra — os pesos foram achados.")
    print("=" * 78)


if __name__ == "__main__":
    main()
