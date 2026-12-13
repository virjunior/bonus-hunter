# 🎰 Bonus Hunter

Robô que varre a web sozinho atrás de **promoções, bônus, rodadas grátis e freebets**
de casas de aposta e cassinos online, mostra o resultado na tela, monta um relatório
e te avisa no celular quando aparece coisa nova.

---

## Começando

**1. Rodar:** dê dois cliques em **`BONUS HUNTER.bat`**, ou:

```bash
python hunter.py
```

Aparece o menu:

```
  De quanto em quanto tempo você quer varrer a web?

    [1] a cada 1 hora        [4] a cada 12 horas
    [2] a cada 3 horas       [5] a cada 24 horas
    [3] a cada 6 horas       [6] só uma vez, agora
    [7] outro intervalo (ex.: 45m, 8h)
    [0] sair
```

Escolheu, ele varre na hora, **imprime o resultado na própria tela** e fica em
contagem regressiva até a próxima. As ofertas inéditas vêm marcadas com `● NOVA`.

**Para parar:** `Ctrl+C` volta ao menu (dá para trocar o intervalo sem reabrir).
No menu, `0` fecha.

**2. Ligar os avisos no celular** (opcional):

```bash
python configurar.py
```

Você pode ligar os dois canais, um só, ou nenhum — o relatório na tela e os arquivos
funcionam de qualquer jeito.

| | Telegram | WhatsApp (CallMeBot) |
|---|---|---|
| Como autoriza | cria um bot no `@BotFather` e manda um "oi" para ele | salva o contato **+34 621 331 709** e manda `I allow callmebot to send me messages` |
| Intermediário | nenhum, é a API oficial | serviço de terceiro |
| Mensagem longa | vai inteira | fatiada, no máximo 3 por rodada |
| Relatório anexado | sim, o HTML chega como arquivo | não dá |
| Confiabilidade | alta | depende do serviço estar de pé |

O assistente descobre sozinho o seu `chat_id` do Telegram depois que você manda a
primeira mensagem para o bot — é justamente essa mensagem que autoriza o contato.

> **Silêncio é o normal.** O aviso só sai quando aparece oferta **inédita**. Rodar
> duas vezes seguidas dá `0 novas` e nada é enviado — é o que impede o robô de te
> mandar a mesma promoção a cada 6 horas. Para conferir se o canal está de pé sem
> esperar novidade, use `python hunter.py --forcar-aviso`.

---

## O que sai disso

Além do **resumo impresso na tela** a cada varredura, tudo vai para a pasta `dados/`:

| Arquivo | O que é |
|---|---|
| **`relatorio.html`** | a página principal — filtro por tipo, busca por marca, ofertas novas em destaque |
| `ofertas.csv` | abre no Excel |
| `ofertas.json` | para usar em outro programa |
| `novas.md` | só o que apareceu na última rodada |
| `ofertas.db` | banco SQLite com o histórico (é ele que evita repetir aviso) |
| `licenciadas.json` | cópia da lista oficial da SPA (atualiza a cada 7 dias) |
| `marcas_aprendidas.json` | casas que ele descobriu sozinho — dá para revisar e apagar |
| `hunter.log` | o que aconteceu em cada varredura |
| `ultimo_aviso.txt` | a última mensagem montada para o celular |
| `config_local.json` | suas credenciais de Telegram/WhatsApp — não sai daqui |

As ofertas ficam "vigentes" por 21 dias sem serem vistas de novo; depois somem do
relatório, mas continuam no banco.

---

## De onde ele tira as ofertas

A espinha dorsal são os **hubs** (`sources.json` → `hubs`): 11 páginas-índice de
portais que acompanham o mercado. De cada hub o robô segue os links internos que
cheiram a promoção e é aí que estão as ofertas de verdade — `/bonus-sem-deposito`,
`/giros-gratis`, `/codigo-promocional-fulano`, uma página por casa.

Numa rodada típica isso vira ~120 páginas e ~400 ofertas de ~45 casas, em uns 5 minutos.

### Como ele sabe o nome das casas

Três origens, da mais confiável para a menos:

1. **Lista oficial da SPA/Ministério da Fazenda** — 201 marcas e 195 domínios
   licenciados, baixados da planilha do gov.br e guardados em
   `dados/licenciadas.json`. Atualiza sozinho a cada 7 dias; se o gov.br estiver
   fora do ar, usa a cópia local.
2. **Lista escrita à mão** no `sources.json` (`marcas_conhecidas`).
3. **Aprendizado pelo endereço da página** — quando um portal publica
   `/apostas/casanovabet/bonus`, o nome está no próprio endereço. Vai para
   `dados/marcas_aprendidas.json` e passa a valer depois de aparecer 2 vezes.

Nomes aprendidos passam por um filtro de formato: precisa ser palavra única e
carregar *bet*, *aposta*, *cassino* ou *jogo*. Sem isso, `chelsea-x-milan` e
`conteudo-publicitario` virariam "casas de aposta".

### A etiqueta de licença

Cada oferta sai marcada:

- **✓ licenciada** — a casa consta na lista oficial da SPA
- **⚠ sem licença** — não consta; não responde ao Procon nem à regulamentação brasileira
- **sem etiqueta** — não deu para conferir (lista oficial indisponível)

No relatório há um filtro **Só licenciadas**; no Telegram vem o ✅ na linha da casa.

**Por que não usa Google/Bing como base?** Porque não dá. O DuckDuckGo devolve
desafio anti-robô (HTTP 202), o Bing filtra o tema — pesquisar *"bônus sem depósito
cassino"* nele traz dicionário e imobiliária. As `buscas` continuam lá como reforço
oportunista, mas quem entrega resultado são os hubs.

**E as casas `.bet.br`?** Os sites dos operadores são aplicações JavaScript: baixar o
HTML puro rende 8 caracteres. O bet365 ainda por cima está atrás de Cloudflare. Para
ler essas páginas é preciso um navegador de verdade — vem desligado, veja abaixo.

### Ajustes que valem a pena

| Campo | Para quê |
|---|---|
| `hubs` | **o mais importante** — acrescente portais que você acompanha |
| `fontes_desativadas` | desliga um domínio que só dá ruído, sem apagar a linha |
| `buscas` | consultas de reforço; mantenha a lista curta |
| `opcoes.links_por_hub` | quantas subpáginas seguir por hub (18) |
| `opcoes.provas_para_aprender` | quantas vezes um nome novo precisa aparecer (2) |
| `opcoes.score_minimo` | 3 é o padrão; 5 deixa só o que é claramente promoção |
| `opcoes.max_paginas` | teto de páginas por rodada (190 ≈ 5 min) |
| `opcoes.pausa_entre_dominios_seg` | aumente se aparecer erro 429 no log |
| `opcoes.dias_para_expirar` | quanto tempo uma oferta continua no relatório |

### Ligar as casas .bet.br (opcional)

Instale o navegador headless uma vez:

```bash
pip install playwright
```

```bash
playwright install chromium
```

Depois ponha `"casas_com_js": true` em `opcoes`. O robô passa a abrir também os
domínios de `casas_bet_br` num Chromium invisível. Custa ~150 MB de disco e uns
2 minutos a mais por rodada — e mesmo assim várias casas mostram pouca coisa fora
da área logada.

Nos avisos (`config_local.json`, criado pelo assistente):
`score_minimo_aviso` (3 = equilibrado, 5 = só as fortes) e `max_ofertas_por_aviso`.

---

## Outros jeitos de rodar

```bash
python hunter.py --uma-vez        # uma varredura, sem menu
python hunter.py --loop 6h        # loop direto, sem menu
python hunter.py --relatorio      # mostra na tela o que já está no banco, sem varrer
python hunter.py --configurar     # mesmo que python configurar.py
python hunter.py --forcar-aviso   # avisa mesmo sem novidade (para testar o canal)
python hunter.py --abrir          # abre o relatório no navegador ao terminar
python hunter.py -v               # log detalhado
```

Rodar em segundo plano mesmo com o terminal fechado (Agendador do Windows):

```bash
python hunter.py --agendar 6
```

Cria a tarefa `BonusHunter` rodando a cada 6 horas. Para tirar:

```bash
schtasks /Delete /TN BonusHunter /F
```

---

## Como ele se comporta na web

- Lê **só página pública**, nada de login ou área restrita.
- Respeita `robots.txt` (dá para desligar em `opcoes`, mas não recomendo).
- Espera 2,5s entre acessos ao mesmo domínio e se identifica com User-Agent normal.
- Recua sozinho em HTTP 429/503.

## O que ele não faz bem

- **A extração erra às vezes.** Ele lê o texto da página e reconhece padrões
  ("R$ 500", "200 rodadas grátis", "cupom XYZ"). Uma promoção velha esquecida no meio
  do artigo entra como se fosse atual. **Sempre confira rollover, prazo, odds mínimas
  e jogos elegíveis na fonte antes de aderir a qualquer coisa.** O score ajuda a
  triar: 6–7 costuma ser oferta concreta, 3 é palpite.
- **Bônus de cadastro é raro nas casas legalizadas.** Pela regulamentação brasileira,
  operador licenciado tem forte restrição para anunciar bônus de boas-vindas ou de
  cadastro. Na prática o que aparece é cashback, missões, giros ligados a volume de
  apostas e programa de indicação. Oferta de "bônus grátis no cadastro" vinda de casa
  **sem** a etiqueta ✓ merece desconfiança redobrada.
- **A etiqueta diz o que a lista oficial diz, e nada além.** Uma casa licenciada
  ainda pode ter regra ruim de rollover. Licença é piso, não garantia.
- **Portal de comparação costuma ser afiliado.** O link tem código de rastreio e a
  oferta anunciada nem sempre bate com a do site oficial da casa. Confirme na fonte.
- **Só lê HTML.** Sem `casas_com_js` ligado, site em JavaScript vem vazio.

---

Apostas são para maiores de 18 anos. Se o jogo deixou de ser diversão,
o CVV atende de graça no 188.
