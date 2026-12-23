@echo off
setlocal EnableDelayedExpansion
REM ===================================================================
REM  Baixador de Processos - instalador e inicializador (Windows)
REM  Grava um registro completo em baixador_log.txt (envie esse arquivo
REM  se algo der errado).
REM ===================================================================
cd /d "%~dp0"
set "LOG=%~dp0baixador_log.txt"
echo ==== %date% %time% ==== > "%LOG%"
echo Pasta: %CD% >> "%LOG%"

echo.
echo  Baixador de Processos
echo  ---------------------------

REM --- 1. Rodando de dentro do zip? -----------------------------------
if not exist "%~dp0app.py" goto :sem_arquivos
echo %~dp0 | findstr /i /c:".zip" /c:"\Temp\Temp" >nul
if not errorlevel 1 goto :dentro_do_zip

REM --- 2. Procurar um Python que funcione de verdade ------------------
set "PY="
for %%C in ("py -3.12" "py -3.11" "py -3.13" "py -3.10" "py -3" "python" "python3") do (
    if not defined PY (
        %%~C -c "import sys; assert sys.version_info >= (3,10); print(sys.version)" >> "%LOG%" 2>&1
        if not errorlevel 1 set "PY=%%~C"
    )
)
if not defined PY goto :sem_python
echo  Python encontrado: !PY!
echo Python escolhido: !PY! >> "%LOG%"

REM --- 3. Ambiente virtual (recria se estiver quebrado) ----------------
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys" >nul 2>&1 || (
        echo  Ambiente anterior quebrado; recriando...
        rmdir /s /q .venv
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo  Criando ambiente Python ^(so na primeira vez^)...
    !PY! -m venv .venv >> "%LOG%" 2>&1
    if errorlevel 1 goto :erro_venv
)
set "VPY=%~dp0.venv\Scripts\python.exe"

REM --- 4. Dependencias -------------------------------------------------
echo  Conferindo dependencias ^(a primeira vez leva alguns minutos^)...
"%VPY%" -m pip install --upgrade pip >> "%LOG%" 2>&1
"%VPY%" -m pip install -r requirements.txt >> "%LOG%" 2>&1
if errorlevel 1 goto :erro_pip

REM --- 5. Iniciar ------------------------------------------------------
echo.
echo  Abrindo no navegador. Para encerrar, feche esta janela.
echo.
"%VPY%" -m streamlit run app.py --server.address localhost --browser.gatherUsageStats false
if errorlevel 1 (
    echo.
    echo  O aplicativo parou com erro. Veja a mensagem acima.
)
pause
exit /b

REM ===================== mensagens de erro ===========================
:sem_arquivos
echo  [ERRO] Nao achei o arquivo app.py nesta pasta.
echo  Extraia o zip ^(botao direito ^> Extrair tudo^) e rode o iniciar.bat
echo  que esta DENTRO da pasta baixador-processos extraida.
echo Sem app.py >> "%LOG%"
pause & exit /b 1

:dentro_do_zip
echo  [ERRO] Parece que o iniciar.bat foi aberto de dentro do arquivo .zip.
echo  1. Clique com o botao direito no baixador-processos.zip ^> "Extrair tudo..."
echo  2. Abra a pasta extraida baixador-processos e de dois cliques no iniciar.bat
echo Rodando de dentro do zip >> "%LOG%"
pause & exit /b 1

:sem_python
echo  [ERRO] Nao encontrei o Python 3.10 ou mais novo funcionando.
echo.
echo  Obs.: se ao digitar "python" abre a Microsoft Store, aquilo e so um
echo  atalho do Windows, nao o Python instalado.
echo.
where winget >nul 2>&1
if not errorlevel 1 (
    choice /c SN /m "  Instalar o Python 3.12 agora pelo winget (gratuito, oficial)"
    if !errorlevel! == 1 (
        winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
        echo.
        echo  Pronto. FECHE esta janela e de dois cliques no iniciar.bat de novo.
        pause & exit /b 0
    )
)
echo  Instale pelo site oficial que vai abrir agora: baixe o Python 3.12 e,
echo  na PRIMEIRA tela do instalador, marque "Add python.exe to PATH".
echo  Depois feche esta janela e rode o iniciar.bat de novo.
start "" "https://www.python.org/downloads/windows/"
echo Python nao encontrado >> "%LOG%"
pause & exit /b 1

:erro_venv
echo  [ERRO] Nao consegui criar o ambiente Python. Detalhes em baixador_log.txt
echo  Dica: a pasta nao pode estar sincronizada pelo OneDrive com arquivos
echo  "somente online". Tente mover a pasta baixador-processos para C:\baixador-processos
pause & exit /b 1

:erro_pip
echo  [ERRO] A instalacao das dependencias falhou. Ultimas linhas do registro:
echo.
powershell -NoProfile -Command "Get-Content -Tail 25 '%LOG%'"
echo.
echo  Causas comuns: sem internet, proxy/firewall da empresa bloqueando o
echo  pypi.org, ou antivirus. Envie o arquivo baixador_log.txt para analise.
pause & exit /b 1
