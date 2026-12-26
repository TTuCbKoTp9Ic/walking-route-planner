@echo off
cd /d "%~dp0"
python -m pip install -r requirements.txt || goto :end
python run.py
:end
pause
