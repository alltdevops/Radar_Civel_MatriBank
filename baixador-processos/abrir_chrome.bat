@echo off
REM ===================================================================
REM  Abre o Chrome (mesmo perfil do Radar, para manter os logins) para baixar autos no
REM  e-SAJ (TJSP). Faca o login normalmente (token A3 ou CPF/senha).
REM  A plataforma usa essa mesma janela; nao feche enquanto ela le.
REM ===================================================================
cd /d "%~dp0"
set "PERFIL=%~dp0..\dados\chrome-esaj"
if not exist "%PERFIL%" mkdir "%PERFIL%"
set "CHROME="
for %%C in ("%ProgramFiles%\Google\Chrome\Application\chrome.exe" "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" "%LocalAppData%\Google\Chrome\Application\chrome.exe") do (
    if not defined CHROME if exist %%C set "CHROME=%%~C"
)
if not defined CHROME (
    echo  [ERRO] Nao encontrei o Google Chrome instalado.
    pause & exit /b 1
)
start "" "%CHROME%" --remote-debugging-port=9222 --user-data-dir="%PERFIL%" --no-first-run --no-default-browser-check "https://esaj.tjsp.jus.br/sajcas/login?service=https%%3A%%2F%%2Fesaj.tjsp.jus.br%%2Fesaj%%2Fj_spring_cas_security_check"
