# Baixador de Processos

Réplica da plataforma Radar de Cessão de Créditos com **uma única aba**: *Baixar processos*.

1. De dois cliques em `iniciar.bat` (instala o que falta na primeira vez e abre o navegador).
2. Clique em **Abrir Chrome para login** (ou rode `abrir_chrome.bat`) e entre no e-SAJ com o certificado A3; no eproc, com usuário/senha.
3. Envie a planilha com os números dos processos (CNJ em qualquer coluna), clique em **Criar lote** e depois em **Iniciar / Continuar**.
4. PJe da Justiça do Trabalho: a imagem do captcha aparece na tela e você digita as letras. O código 2FA do eproc também é digitado na tela.
5. Quando houver processos lidos, clique em **Gerar Excel** e depois em **Baixar Excel**.

Pasta da Central de Autos: procurada em `..\..\central-de-autos` (ou em `config.json` → `central_autos_dir`).
Os autos baixados ficam em `dados\autos` (reaproveitados se o mesmo processo for pedido de novo); os lotes, em `dados\lotes.db`.
Os dados dos autos (inclusive CPF) são pessoais: guarde os arquivos com cuidado.
