@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "HERE=%~dp0"
set "ROOT=%HERE%.."
set "PY="

rem 1) runtime kept inside the project
if exist "%ROOT%\runtime\python313\pythonw.exe" set "PY=%ROOT%\runtime\python313\pythonw.exe"

rem 2) relocated runtime; follow assets.local.json
if not defined PY if exist "%ROOT%\assets.local.json" call :from_pointer

rem 3) optional external interpreter
if not defined PY if defined MEMORY_PYTHON if exist "%MEMORY_PYTHON%" set "PY=%MEMORY_PYTHON%"

if not defined PY goto :missing

"%PY%" "%HERE%launcher\launch.py" %*
exit /b %errorlevel%

:from_pointer
for /f "usebackq delims=" %%A in (`powershell -NoProfile -ExecutionPolicy Bypass -Command "$j=ConvertFrom-Json (Get-Content -LiteralPath '%ROOT%\assets.local.json' -Raw -Encoding UTF8); $d=Split-Path -Parent $j.python; $w=Join-Path $d 'pythonw.exe'; if(Test-Path -LiteralPath $w){$w}else{If(Test-Path -LiteralPath $j.python){$j.python}}" 2^>nul`) do set "PY=%%A"
goto :eof

:missing
echo [memory-panel] Python runtime not found.
echo   tried: %ROOT%\runtime\python313\pythonw.exe
echo   tried: MEMORY_PYTHON
echo   fix:   restore runtime\python313, or point the "python" field of assets.local.json at a working python.exe
pause
exit /b 1