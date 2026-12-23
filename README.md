# Radar de Cessão de Créditos (versão 0.7)

Ferramenta local que, a partir do **nome ou CNPJ de uma empresa ré**, busca no
**DJEN** (Diário de Justiça Eletrônico Nacional) as comunicações dos processos
contra ela, aplica um **motor de regras** por palavras-chave e sinais das partes,
e aponta processos com **indício de cessão do crédito do autor a terceiros**.
Tudo roda e fica gravado no seu computador (`dados/radar.db`).

> Os resultados são indícios para triagem. A confirmação exige leitura dos autos.

## Leitura dos autos no e-SAJ do TJSP (aba "Autos TJSP (e-SAJ)" — 0.9)

Lê os autos dos processos da cessionária no TJSP com o **login do próprio advogado** e acha, nos documentos:
o **preço pago pela cessão** (contrato de cessão, cláusula de preço), o **valor cobrado** no pedido de
cumprimento e o **valor homologado** pelo juízo (decisões e sentenças), com a página dos autos como prova.

1. Botão **Abrir Chrome para login** (ou `abrir_chrome_esaj.bat`): abre um Chrome com perfil próprio
   (`dados\chrome-esaj`) e porta local 9222. Faça o login no e-SAJ: certificado (token A3; na primeira vez o
   e-SAJ pede a extensão Web Signer nesse perfil) ou CPF/senha. A plataforma nunca digita senha/PIN.
2. Escolha a busca e clique em **Iniciar leitura**. Para cada processo, a plataforma abre a pasta digital do
   processo, do processo principal e de cumprimentos vinculados, e lê só: contratos/instrumentos de cessão,
   pedidos de habilitação, pedido de cumprimento, decisões/sentenças/acórdãos e mandados de levantamento.
   Nada é baixado para o disco.
3. Ritmo seguro: 1 processo a cada 35–75 s e até 150 por dia (ajustáveis), por causa do limitador de
   consultas à pasta digital do TJSP. Se a sessão cair ou aparecer CAPTCHA, a leitura pausa e espera.
4. **Aplicar aos resultados** grava os valores na busca: valor final = homologado nos autos > homologado no
   DJEN > valor cobrado no cumprimento; valor pago = preço do contrato nos autos. Depois, gere o Excel.

Contratos digitalizados (imagem, ex.: CamScanner) precisam do **Tesseract OCR** instalado (instalador do UB
Mannheim, marcando o idioma Portuguese). Sem ele, esses casos ficam marcados para conferência manual.
Cada pasta digital aberta fica registrada no e-SAJ em nome do advogado.
Linha de comando: `python cli.py esaj 1 --processos 0004484-39.2024.8.26.0189` (teste) ou `python cli.py esaj 1`.

### Valores de uma lista de processos, lidos nos autos com o certificado A3 (0.9.9)

Nova aba **Valores de uma lista (autos)**:
1. **Abrir Chrome para login** e entrar no e-SAJ com o certificado digital A3.
2. Enviar uma planilha (qualquer formato: em cada linha, o 1º número CNJ é o principal e o 2º o cumprimento) e **Criar lista**.
3. **Iniciar leitura**: a plataforma abre a pasta digital do cumprimento e do principal e lê sentenças, acórdãos, decisões
   do cumprimento, planilhas, impugnações, depósitos e levantamentos (não baixa arquivos).
4. **Gerar Excel**: título judicial (danos morais/materiais, índice, juros, termos), valor final (decidido/homologado >
   reconhecido/depositado > planilha > cobrado > título), data-base, valor atualizado até hoje, já levantado, confiança e
   trechos com as folhas. Cumprimentos extintos por satisfação não são atualizados.
Limite: processos no **eproc** (4xxxxxx-… e cumprimentos migrados) ainda não são lidos; o principal no e-SAJ é lido no lugar.

### Top advogados: valor quando a sentença não traz o valor (0.9.8.2)

Quando a última sentença/acórdão publicado não traz o valor, a plataforma procura nas demais publicações do
processo, nesta ordem, e marca a fonte na coluna **Origem do valor**:
1. cumprimento de sentença (intimação para pagar, cálculos homologados, impugnação julgada) — corrigido e com juros
   desde a publicação;
2. levantamento/pagamento (alvará, MLE, depósito; o maior, se houver vários) — sem atualização;
3. acordo homologado — sem atualização;
4. valor de condenação em outra decisão publicada;
5. valor da causa — do cabeçalho da publicação no DJEN ou, para processos do TJSP com trânsito atestado, da
   consulta pública do e-SAJ (sem login, 1 consulta a cada 1,5 s, guardada no banco) — corrigido pela Tabela
   Prática desde a 1ª publicação, sem juros.
Todos entram na soma. Ao clicar em **Revisar**, os pares já revisados são reclassificados (rápido: as publicações
completas já baixadas são reaproveitadas).

### Top advogados sem as companhias aéreas (0.9.8.1)

- Novo levantamento: a opção **Excluir as companhias aéreas** vem marcada (Gol, Azul, LATAM e qualquer empresa com
  `setor: aereo` no alvos.yaml).
- Levantamento já feito (ex.: #4): ligue **Excluir as companhias aéreas deste levantamento**. Elas saem da contagem,
  do ranking (top geral e por empresa), do Excel e das próximas etapas; os dados coletados continuam guardados e
  voltam se você desligar.
- Linha de comando: `python cli.py advogados-continuar 4 --sem-aereas` (ou `--com-aereas`); novos levantamentos
  pela linha de comando excluem as aéreas, salvo `--com-aereas`.

### Top advogados: só trânsito em julgado atestado + valor da condenação atualizado (0.9.8)

- Conta apenas processos com decisão desfavorável à empresa e **trânsito em julgado atestado** numa publicação do
  DJEN (certidão/certificação, "transitou em julgado", "transitada em julgado em dd/mm/aaaa", "tendo em vista o
  trânsito em julgado"...). Frases condicionais ("após o trânsito em julgado, arquive-se", "certifique-se o
  trânsito") não contam. Cumprimento de sentença ou baixa sem o trânsito atestado ficam como "Não atestado".
- Para os processos favoráveis sem trânsito atestado, busca no DJEN todas as publicações do processo.
- Novas colunas: valor da condenação (morais/materiais) da última sentença/acórdão, decisão e link, índice e juros
  fixados, termos iniciais, **valor atualizado até hoje** e observações. Índices oficiais baixados do Banco Central
  (SGS) uma vez por dia e guardados no banco; precisa de internet.
- Para revisar um levantamento já concluído: selecione-o e clique em **Revisar: só trânsito em julgado atestado +
  valor da condenação atualizado**. Aproveita as publicações já coletadas.

### Sem limite diário (0.9.7)

Os limites da própria plataforma (processos e pastas digitais por dia) agora vêm em 0 = sem limite. Continua
valendo a pausa entre processos. Se o TJSP bloquear a pasta digital, a plataforma espera e tenta de novo a cada
30 minutos (opção "esperar e continuar sozinha"). O download do processo principal tenta de novo e, se preciso,
usa o link "Processo principal" da página do cumprimento.

### Cópia integral dos autos (0.9.6)

Opção **"Baixar a cópia integral (processo principal + cumprimento)"** na aba "Autos TJSP (e-SAJ)". Para cada
processo já lido que tem contrato de cessão, a plataforma localiza o par **processo principal + cumprimento /
execução de sentença**, abre a pasta digital de cada um, marca todas as peças, pede ao e-SAJ o PDF em arquivo
único e grava em `dados\autos\<número>.pdf` (o link do PDF vale uma vez só e é lido direto). Arquivos que já
existem não são baixados de novo. Cada processo usa 2 pastas digitais; valem o limite diário, a pausa entre
processos e a retomada às 07:00. Processos muito grandes, que o e-SAJ não gera em 10 minutos, ficam marcados
para baixar pelo e-mail do próprio e-SAJ. Linha de comando: `python cli.py esaj 1 --baixar`.
Os PDFs contêm dados pessoais das partes: mantenha a pasta protegida e apague-a ao fim do trabalho.

### Último valor da dívida antes do contrato (0.9.5)

Para cada processo com contrato de cessão nos autos, a plataforma volta a partir da folha do contrato e lê as
peças anteriores (até 12): primeiro no processo em que o contrato foi juntado e, se preciso, no processo
principal. Vale o último valor da dívida indicado antes do contrato: decisão, sentença ou acórdão; planilha de
cálculo; depósito ou pagamento da devedora; impugnação; ou petição de cumprimento do autor. A petição em que a
própria cessionária junta o contrato (e o que vem junto com ela) não conta: peças que mencionam a cessão ou a
cessionária são descartadas, com tudo o que veio depois delas. Quando só há a condenação da sentença ou do
acórdão, ela entra pelo valor nominal, sem correção, e a coluna "O que é esse valor" diz isso (com a soma de
danos materiais + morais quando os dois estão no dispositivo). Citações de outros julgados, honorários,
multas, custas e valor da causa são ignorados.

Na aba "Autos TJSP (e-SAJ)", escolha **"Buscar o último valor da dívida antes do contrato nos processos já
lidos"** e clique em Iniciar. Cada processo usa 1 ou 2 pastas digitais; o limite diário e a retomada às 07:00
continuam valendo. Leituras novas já fazem essa busca. Depois, **Aplicar aos resultados** e gere o Excel
(colunas "Último valor da dívida antes do contrato"). Linha de comando: `python cli.py esaj 1 --antes`.

A contagem de pastas digitais do dia passou a ser registrada a cada abertura (tabela `esaj_pastas`).

### Valor final: hierarquia (0.9.3)

O valor final nunca fica sem origem. Ordem usada: (1) homologado pelo juízo nos autos; (2) homologado citado no
DJEN; (3) último valor da condenação indicado nos autos — a peça mais recente entre decisões/sentenças,
planilhas de cálculo, impugnação da executada, pedido de cumprimento e depósitos (a coluna diz qual peça e
folha); (4) valor cobrado no cumprimento; (5) último valor em execução citado no DJEN; (6) último valor de
condenação citado no DJEN. Sem nada disso, a coluna "Base do valor final" diz "Não identificado nas
publicações — depende da leitura dos autos". Processos lidos na versão 0.9.0–0.9.2 podem ser relidos
(opção "Reler os processos já lidos") para buscar o último valor.

## Valor homologado x preço da cessão (0.8)

Na aba "Cessionária após trânsito" agora dá para informar várias cessionárias de uma vez (uma por linha:
`NOME COMPLETO | termo de busca`); cada uma vira uma busca e elas rodam em sequência. Para cada processo da
cessionária a plataforma procura, nas publicações:

- **Valor final homologado**: o último valor homologado ou fixado pelo juízo (homologação de cálculos,
  impugnação ao cumprimento, liquidação). Na falta, o valor do crédito citado junto à cessão; na falta, o
  último valor em execução citado. A coluna "Base do valor final" diz de onde veio.
- **Valor pago pelo crédito**: o preço da cessão citado ("cedeu … pelo valor de R$", "preço ajustado de R$",
  "comprovante de pagamento do preço de R$"); na falta, o valor que o cedente diz ter recebido; na falta,
  estimado pelo deságio citado (sempre rotulado como estimativa).
- **Diferença** em R$ e em % do valor final.

Limite importante: o contrato de cessão é um anexo dos autos e o DJEN não publica anexos. O preço só aparece
quando uma decisão ou despacho o menciona (no teste com a PBL, ~2% dos processos).

Buscas já concluídas podem ser **reprocessadas** com as regras novas sem consultar o DJEN (botão
"Reprocessar…" ou `python cli.py cessionaria x --reprocessar 1 --saida pbl.xlsx`).

## Cessionária após o trânsito + advogados (aba "Cessionária após trânsito" — 0.7)

Traz **todos os processos da cessionária** (padrão: PBL COMPRA DE CRÉDITOS JUDICIAIS LTDA — cerca de 1,7 mil
processos no DJEN desde 2022), **qualquer que seja a parte contrária**, e **todos os processos dos advogados
indicados** (padrão: ELISANGELA BERNARDI TABORDA, OAB 483310/SP). Para cada processo, lê todas as publicações
(e as do processo principal citado) e informa: polos ativo e passivo, terceiros, parte contrária, classe,
tribunal e órgão, fase, resultado, trânsito em julgado, situação (em andamento / encerrado), último andamento,
e os **valores citados** (valor da causa, condenação, execução, alvarás e o maior valor citado), com o trecho.

Critérios da cessão (aplicados a todos): cessionária credora; cessão identificada (expressa no texto ou
presumida, quando a cessionária é a exequente); cessão do crédito do autor e não só dos honorários; decisão
desfavorável à parte contrária; trânsito em julgado; entrada da cessionária depois do trânsito. Resultado:
"Atende a todos os critérios", "Atende parcialmente" (com "O que falta"), "Não atende" ou "Cessionária não
participa" (processos só do advogado). Leva cerca de 1 a 1,5 hora. Excel: Cessionária — atendem · Cessionária —
todos · Advogado(s) — todos · Resumo · Metodologia.

Linha de comando: `python cli.py cessionaria "PBL COMPRA" --advogado "ELISANGELA BERNARDI TABORDA (483310/SP)" --saida pbl.xlsx`.

## Top advogados (aba "Top advogados" — novo na 0.4)

Identifica o **top 3 de advogados por empresa** (e o top 3 geral, somando as empresas) entre os que mais
ajuizaram ações contra as empresas mapeadas (alvos.yaml), e lista
**todos os processos deles contra essas empresas com decisão desfavorável à empresa já transitada em julgado**. Tudo vem do DJEN (consulta pública do CNJ); nada é estimado ou inventado.

Como usar: aba **Top advogados** → escolha as empresas e o período (padrão: últimos 24 meses) →
**Iniciar levantamento**. Roda em segundo plano (cerca de 1 a 1,5 hora com as 9 empresas); dá para
fechar a aba, **Parar** e **Continuar de onde parou**. Ao final, **Gerar Excel** → **Baixar Excel**.
Linha de comando: `python cli.py advogados --saida top_advogados.xlsx`.

Etapas:
1. **Amostra** — 6 dias recentes por empresa, 8 páginas sorteadas por dia (100 publicações cada).
2. **Lado do advogado** — os advogados que mais aparecem com a empresa são, em geral, os da própria
   empresa. A plataforma separa pelo destinatário da intimação: publicação endereçada só à empresa →
   advogado da defesa; só a pessoas físicas → advogado do autor; e pelo texto "AUTOR: … ADVOGADO(A): …".
   Os candidatos mais frequentes são conferidos nas publicações da própria OAB. Sem evidência clara,
   o advogado fica "Indefinido" e não entra no ranking.
3. **Dimensionamento** — conta, no período, as publicações de cada advogado de autor contra cada empresa
   (filtro OAB + nome da empresa).
4. **Carteira completa** — para cada empresa, dos 4 advogados de autor mais volumosos contra ela (top 3 + 1 de
   folga), e dos 4 mais volumosos no geral contra todas as empresas, traz todas as publicações, agrupa por processo e confere: a empresa precisa ser **ré** (sai, por exemplo, o banco
   cobrando o cliente do advogado) e o texto não pode mostrar o advogado do lado da empresa.
5. **Fase e resultado** — lidos no texto: sentença (procedente / parcialmente procedente / improcedente),
   acórdão (quem recorreu e se foi provido; ementas citadas como jurisprudência são ignoradas), trânsito
   em julgado, cumprimento de sentença contra a empresa e alvará. "Favorável" inclui procedência parcial.
   **Trânsito em julgado:** a lista principal só traz processos com decisão desfavorável à empresa e trânsito
   "Confirmado" (publicação certifica ou menciona o trânsito) ou "Presumido" (cumprimento DEFINITIVO de sentença
   contra a empresa, ou baixa/arquivamento definitivo depois da decisão). Cumprimento provisório não conta.
   Processos sem decisão nas publicações do advogado são completados com as demais publicações do
   processo (até 400 por levantamento; ajustável).

Levantamento feito na versão 0.4 e já concluído: abra-o na aba e clique em **Atualizar: top 3 por empresa e trânsito em julgado** — só o que falta é buscado no DJEN.

Excel: **Top 3 por empresa** (empresa, posição, advogado, OAB, processos contra a empresa, favoráveis,
se também está no top geral) · **Top advogados (geral)** (posição, OAB, processos, favoráveis, empresas com que se relaciona, evidência
de que é advogado de autor) · **Advogados x Empresas** (matriz) · **Processos favoráveis** (com trecho
da decisão e link) · **Todos os processos (top)** · **Candidatos avaliados** · **Metodologia**.

Validação (08–09/12/2026, dados reais do DJEN): numa amostra de 1.469 publicações da Azul, os advogados
mais frequentes eram da defesa e foram identificados pelas intimações endereçadas só à empresa; nos
candidatos conferidos pela OAB, os de autor tiveram de 52 a 114 publicações endereçadas só a pessoas
físicas e 0 a 4 só a empresas. O classificador de decisões foi calibrado em 5.230 publicações reais de um
advogado de autor contra a Azul (sentenças, acórdãos do TJSP/turmas recursais, eproc e PJe).

Limitações: o DJEN só mostra o que foi publicado no período; decisão não publicada (ou anterior ao período)
não aparece. Acórdãos sem identificação de quem recorreu ficam "Indeterminado" se não houver outra pista.
Grafias diferentes do nome do advogado ou OAB não listada podem deixar publicações de fora. Confira o
trecho e o link antes de usar um caso.

## Como usar

**Windows:**
1. Clique com o botão direito no `radar-cessao.zip` → **Extrair tudo…** (não rode de dentro do zip).
2. Abra a pasta extraída `radar-cessao` e dê dois cliques em `iniciar.bat`.
3. Se o Python não estiver instalado, o próprio `iniciar.bat` oferece instalar o Python 3.12
   (pelo winget) ou abre o site oficial. No instalador do site, marque **Add python.exe to PATH**.
4. Na primeira vez ele cria o ambiente e instala as dependências (alguns minutos); depois abre
   a interface no navegador. Tudo fica registrado em `radar_log.txt` — envie esse arquivo se
   algo der errado.

**macOS/Linux:** `./iniciar.sh`

**Primeiro passo:** rode `python testar_conexao.py` (ou `.venv\Scripts\python testar_conexao.py`
depois do primeiro `iniciar.bat`). Ele consulta DJEN, BrasilAPI e DataJud de verdade e roda
uma busca de 30 dias de ponta a ponta, sem gravar nada na sua base.

Na aba **Nova busca**:
1. As **9 rés pré-cadastradas** já vêm marcadas: Gol, Azul, LATAM (TAM), Banco Pan,
   Banco do Brasil, Meta/Facebook, Bradesco, Santander e Itaú (arquivo `alvos.yaml`,
   CNPJs conferidos na Receita). Desmarque as que não quiser, ou informe outra empresa
   por nome ou CNPJ.
2. Escolha o período e, se quiser, os tribunais (ex.: `TJSP, TJRJ`).
3. *Aprofundar* traz **todas** as comunicações dos processos suspeitos, inclusive
   as que não foram endereçadas à ré.

Na aba **Resultados** o filtro já abre em **fortíssimos e fortes**; o expansor
"Consolidado da carteira" baixa um Excel único com esses casos de todas as rés. Você filtra, marca *Confirma/Descarta* com motivo, vê as
evidências de cada processo e baixa o Excel (abas Processos, Evidências e Busca).

## Rés pré-cadastradas (alvos.yaml)

| Ré | Nome pesquisado no DJEN | Setor | Publicações/dia (02/12/2026) |
|---|---|---|---|
| Gol | GOL LINHAS AEREAS | aéreo | ~1.950 |
| Azul | AZUL LINHAS AEREAS BRASILEIRAS | aéreo | ~1.780 |
| LATAM | TAM LINHAS AEREAS | aéreo | ~2.070 |
| Banco Pan | BANCO PAN | banco | ~6.750 |
| Banco do Brasil | BANCO DO BRASIL | banco | ≥10.000 (teto da API) |
| Meta/Facebook | FACEBOOK SERVICOS ONLINE DO BRASIL | plataforma | ~4.650 |
| Bradesco | BANCO BRADESCO | banco | ≥10.000 (teto da API) |
| Santander | BANCO SANTANDER | banco | ~9.000 |
| Itaú | ITAU UNIBANCO + BANCO ITAU | banco | ~8.990 + ~2.350 |

Para acrescentar outra empresa, copie um bloco do `alvos.yaml`.
Linha de comando: `python cli.py carteira --inicio 2026-09-01 --fim 2026-11-30 --saida carteira.xlsx`.

## Faixa "Indício fortíssimo"

Pontuação ≥ 15 **e** confirmação (termo de cessão explícita no texto ou compradora de crédito
nas partes) **e** nenhum redutor (sub-rogação, óbito, milhas, cessão feita pela ré etc.).
A forma mais comum é uma **compradora de créditos judiciais** (ex.: "… ATIVOS JUDICIAIS LTDA",
"… COMPRA DE CRÉDITOS JUDICIAIS LTDA") aparecendo como parte num processo contra a ré.

## Tipos de busca

- **Compradoras (padrão):** procura no DJEN as compradoras de créditos judiciais como parte
  (`nomes_compradoras_djen` em regras.yaml) e guarda os processos em que a ré-alvo é parte.
  Em 3 meses, "ATIVOS JUDICIAIS" e "CREDITOS JUDICIAIS" aparecem em ~6.800 publicações;
  os réus mais frequentes numa amostra foram Facebook e Bradesco. É a fonte principal dos
  fortíssimos. Na carteira, essa busca é feita uma única vez e compartilhada entre as rés.
- **Direcionada (padrão):** pede ao DJEN só as publicações da ré que contêm os termos de
  `termos_busca_djen` (regras.yaml), usando o filtro `texto` da API. Para a Gol, 3 meses
  rendem ~150 publicações e a busca leva poucos minutos.
- **Completa:** traz todas as publicações da ré (≈2.000 por dia para a Gol) e aplica as
  regras localmente. Necessária para os sinais de partes (PJ autora recorrente, nome novo
  no polo ativo) em processos cujo texto não menciona cessão. Leva horas para períodos longos.

## Fluxo

```
CNPJ/nome ─► BrasilAPI (nomes) ─► DJEN: busca por nome da parte, em janelas de datas
         ─► filtra processos em que a ré está no polo passivo
         ─► motor de regras (texto + partes) ─► aprofunda candidatos (DJEN por nº do processo)
         ─► DataJud (opcional: movimentos de alteração de parte) ─► pontuação final ─► revisão/Excel
```

## Motor de regras (`regras.yaml`, editável na aba Regras)

| Camada | O que faz | Peso padrão |
|---|---|---|
| Cessão explícita | "cessão de crédito", "cessionário", "cedente", "instrumento de cessão"… | +10 |
| Habilitação de terceiro | art. 109 CPC, habilitação/inclusão do cessionário, substituto processual do credor | +8 |
| Alteração genérica do polo ativo | sucessão processual, retificação do polo ativo | +3 |
| Cessionária típica citada | FIDC, securitizadora, "novo credor" | +6 |
| Destino dos valores a terceiro | alvará/levantamento em favor de terceiro | +3 |
| Compradora de crédito judicial nas partes | "ativos judiciais", "créditos judiciais", "compra de créditos"… em qualquer polo | +15 |
| FIDC/securitizadora no polo ativo | | +8 |
| FIDC/recuperadora no polo passivo (ao lado da ré) | cessão da dívida feita pela ré | −10 |
| Redutores do setor bancário | arts. 290/294 CC, fundo/banco cessionário, cessão de carteira, consignado, negativação, contratos originários, endosso | −12 |
| Redutores | sub-rogação, cessão de honorários, recuperação judicial, sindicato, óbito/espólio, cessão negada, menção hipotética, milhas, cessão fiduciária | −2 a −10, com categoria própria |
| Tipos de documento ignorados | pauta de julgamento | texto não avaliado |
| Documento decisório | decisão, despacho, sentença, acórdão | ×1,5 |
| PJ no polo ativo | empresa (não pública) como autora | +4 |
| Nome típico de cessionária no polo ativo | FIDC, securitizadora, "direitos creditórios"… | +8 |
| Nome novo no polo ativo | parte que aparece depois da 1ª comunicação | +6 |
| PJ autora recorrente | mesma PJ autora em 3+ processos da busca | +5 |
| Movimento no DataJud | alteração/retificação de parte | +3 |

Faixas: **fortíssimo ≥ 15 (com confirmação, ver acima)**, **forte ≥ 10**, **moderado ≥ 5**, **fraco ≥ 1**. Mudou as regras? Aumente
`versao` e clique em *Reanalisar*: as comunicações já coletadas são reprocessadas
sem nova consulta, e as revisões feitas são mantidas.

Dica: inclua em `padroes_cessionaria` os nomes das compradoras de crédito que
você já conhece no seu setor.

## Linha de comando (para agendar no Agendador de Tarefas do Windows)

```
python cli.py buscar "07.575.651/0001-59" --inicio 2026-11-01 --fim 2026-11-30 --saida nov.xlsx
python cli.py reanalisar 3
python cli.py exportar 3 resultado.xlsx
python cli.py diagnostico "Gol Linhas Aereas"   # mostra a resposta crua do DJEN
```

## Configurações (aba Configurações ou `config.json`)

- **Chave do DataJud**: já vem preenchida com a chave pública divulgada pelo CNJ
  (datajud-wiki.cnj.jus.br/api-publica/acesso). O CNJ pode trocá-la; se o DataJud
  responder 401/403, copie a nova.
- **Itens por página / pausa / dias por janela**: ajuste se o DJEN devolver erros em rajada.

## Testes com dados reais (05/12/2026)

Feitos contra a API pública do DJEN e o DataJud, sem dados simulados:

| Verificação | Resultado |
|---|---|
| Resposta do DJEN | Partes vêm com polo (`A` ativo, `P` passivo, `T` terceiro) — o filtro "ré no polo passivo" funciona |
| Itens por página | 100 funciona |
| Teto por consulta | `count` para em 10.000 — o app divide o período automaticamente |
| Nome da parte | Ignora acento e maiúsculas |
| Filtro `texto` | Funciona e combina com o nome da parte; "FIDC" provoca erro 500 (o app pula e registra) |
| DataJud | Funciona, mas lento (40–60 s por processo) e com erros 429/504 em horário de carga; é opcional |
| Movimentos do DataJud | Num caso real de cessão, não havia movimento de "alteração de parte" — sinal fraco |

**Bancos (regras versão 6).** Em bancos, "cessionário" quase sempre é o FIDC ou outro banco
que comprou a dívida do consumidor — cessão feita pela ré, não pelo autor. Sem regras próprias,
15 de 17 casos reais desse tipo cairiam em "forte/fortíssimo". Com os redutores do setor
bancário (arts. 290/294 CC, fundo cessionário, consignado, negativação, FIDC no polo passivo
etc.), nenhum dos 17 passou de "moderado", e os 4 casos reais com compradora de crédito
judicial contra o Bradesco ficaram em "fortíssimo". Ressalva: esses 4 foram achados buscando
as próprias compradoras, então o teste valida a pontuação, não a descoberta.

**Precisão do motor de regras (versão 4, aéreas)** — leitura humana × classificação:

- Gol, set–dez/2026, 24 processos (amostra usada para calibrar): 7 de 7 cessões reais
  detectadas; nenhum falso positivo.
- Azul, ago–dez/2026, 20 processos **não usados na calibração**: 3 de 3 cessões reais na
  faixa "forte", sem falso positivo nessa faixa; 2 menções hipotéticas ficaram em "moderado".

Falsos positivos que as regras agora tratam: pautas de julgamento (listam outros processos),
"conCESSIONÁRIA", sucessão por óbito/espólio, retificação de polo por erro de cadastro ou
menor, cláusulas de programa de milhas, frases negativas ("inexistindo cessão") e hipotéticas.
Cessionárias reais vistas: BB Ativos Judiciais Ltda, JudCréditos Judiciais Ltda, Juris Capital
Securitizadora, além de pessoas físicas cessionárias.

## Limitações conhecidas

- A API do DJEN não tem documentação oficial; os achados acima podem mudar.
  `python cli.py diagnostico "NOME"` mostra a resposta crua.
- O DJEN só mostra o que virou intimação publicada. Pedido de habilitação ainda
  não despachado não aparece; os sinais de partes ajudam nesse caso.
- Cobertura histórica do DJEN varia por tribunal (a adoção foi gradual em 2024–2025).
- Processos em segredo de justiça não aparecem.
- Busca por nome depende de como o tribunal grafou a parte: cadastre variações.

## Dados pessoais (LGPD)

Os dados vêm de publicações oficiais, mas o tratamento segue a LGPD: defina a
finalidade (ex.: defesa da empresa em juízo), limite o acesso à base local,
estabeleça prazo de retenção e não compartilhe o acesso à API do DataJud com
terceiros sem autorização do CNJ (termos de uso da API).

## Estrutura

```
alvos.yaml        rés pré-cadastradas
app.py            interface (Streamlit)
cli.py            linha de comando
testar_conexao.py teste com as fontes reais
regras.yaml       motor de regras
radar/djen.py     cliente do DJEN (paginação, janelas, novas tentativas)
radar/fontes_extras.py  CNPJ (BrasilAPI) e DataJud
radar/regras.py   pontuação de texto e de processo
radar/carteira.py leitura do alvos.yaml
radar/pipeline.py coleta → análise → aprofundamento
radar/db.py       SQLite local
radar/exportar.py Excel
```

## Levantamento de créditos (novo escopo)

Aba **Levantamento de créditos** (ou `python cli.py levantamento`). Alvos em `alvos.yaml` (11 empresas, CNPJ da matriz;
Mercado Livre tem dois CNPJs). Só entram **ações indenizatórias** contra essas empresas (como rés) cuja fase está **comprovada**:
trânsito em julgado certificado, cumprimento de sentença definitivo ou provisório.

- **DJEN** descobre e traz as publicações; **DataJud** (`radar/datajud.py`) confirma classe, assuntos e movimentos, com repetição
  automática em 504/429, espera crescente, pausa por tribunal e cache de 7 dias.
- Saída em Excel: Resultado, Revisar (com motivo), Resumo, Fases por empresa, Critérios.
- **Antes da primeira execução completa, rode** `python cli.py levantamento-teste --empresa bradesco --processo <número CNJ>`:
  confere se o DJEN aplica os filtros `texto`/`nomeClasse` e se o DataJud responde nesta máquina.
- **CPF do autor** só aparece quando consta nas publicações do DJEN; senão a planilha indica que depende da leitura dos autos.
- Os dados contêm informações pessoais: mantenha a pasta protegida.

### Fonte da fase: autos do e-SAJ / eproc (substitui o DataJud)

O levantamento agora baixa os autos dos processos candidatos (e-SAJ e eproc) com o motor da **Central de Autos** e lê o PDF:
CPF e advogado (OAB) da petição inicial/procuração, sentença e acórdão (valor e critério), certidão de trânsito em julgado e classe do
cumprimento. O DataJud ficou opcional e desligado (`usar_datajud`). Para o PJe (TRTs etc.) o levantamento ainda não baixa autos:
esses processos vão para "Revisar".

1. Instale os pacotes novos: `.venv\Scripts\pip install -r requirements.txt`.
2. Abra o Chrome da Central de Autos (`abrir_chrome.bat` da pasta da Central) e entre no e-SAJ e no eproc. Se a Central estiver em outra
   pasta, informe em `config.json`: `"central_autos_dir": "C:\\caminho\\central-de-autos"`.
3. Teste com um processo: `.venv\Scripts\python cli.py levantamento-teste --autos --processo <número CNJ>`.
4. Rode o levantamento. Se o tribunal limitar o acesso ou pedir login, a etapa pausa; use "Continuar" (ou `--continuar N`).
Os PDFs ficam em `dados/autos_levantamento/` (dados pessoais: mantenha a pasta protegida). O ritmo de download segue o
`limites` do `config.yaml` da Central (TJSP: 40 s por processo).
