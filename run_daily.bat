@echo off
cd /d "%~dp0"
python agent.py followup
python agent.py send
python agent.py status
pause
