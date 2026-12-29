@echo off
cd /d "%~dp0"

if exist "%~dp0libs" (
    set "PYTHONPATH=%~dp0libs;%PYTHONPATH%"
)

py -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 goto run_py

python -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 goto run_python

for %%V in (Python314 Python313 Python312 Python311 Python310) do (
    if exist "%LOCALAPPDATA%\Programs\Python\%%V\python.exe" (
        "%LOCALAPPDATA%\Programs\Python\%%V\python.exe" "%~dp0pdf_text_viewer.py" --no-console %*
        exit /b 0
    )
)

set "P_CORE=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if exist "%P_CORE%" (
    "%P_CORE%" "%~dp0pdf_text_viewer.py" --no-console %*
    exit /b 0
)

chcp 65001 >nul
echo.
echo [오류] Python 3.10 이상을 찾을 수 없습니다.
echo.
pause
exit /b 1

:run_py
py "%~dp0pdf_text_viewer.py" --no-console %*
exit /b 0

:run_python
python "%~dp0pdf_text_viewer.py" --no-console %*
exit /b 0
