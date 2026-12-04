@echo off
REM Abre a Clinica Atrator Teste (banco separado, porta 5002). A da Luana continua no run.py normal (porta 5001).
cd /d "%~dp0"
set ENV_FILE=.env.teste
python run.py
pause
