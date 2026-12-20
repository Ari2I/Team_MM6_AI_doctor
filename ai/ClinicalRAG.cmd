@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if "%~1"=="" (
  "..\.venv\Scripts\python.exe" "run_clinical_rag.py" --open
) else (
  "..\.venv\Scripts\python.exe" "run_clinical_rag.py" --open -- "%~1"
)
if errorlevel 1 pause
endlocal
