@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [빌드] PDF텍스트뷰어.exe 독립 실행 파일 생성 중...
py -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name "PDF텍스트뷰어" ^
    --icon "%~dp0app_icon.ico" ^
    --distpath "%~dp0" ^
    --workpath "%TEMP%\pdf_text_viewer_build" ^
    --specpath "%TEMP%\pdf_text_viewer_build" ^
    --paths "%~dp0" ^
    --exclude-module PySide6.QtNetwork ^
    --exclude-module PySide6.QtQml ^
    --exclude-module PySide6.QtQuick ^
    --exclude-module PySide6.QtQuickWidgets ^
    --exclude-module PySide6.QtSql ^
    --exclude-module PySide6.QtOpenGL ^
    --exclude-module PySide6.QtOpenGLWidgets ^
    --exclude-module PySide6.QtPrintSupport ^
    --exclude-module PySide6.QtXml ^
    --exclude-module PySide6.QtDBus ^
    --exclude-module PySide6.QtTest ^
    --exclude-module PySide6.QtSvg ^
    --exclude-module PySide6.QtSvgWidgets ^
    --exclude-module tkinter ^
    --exclude-module PIL ^
    --exclude-module unittest ^
    --exclude-module pydoc ^
    "%~dp0pdf_text_viewer.py"

if errorlevel 1 (
    echo [오류] 빌드에 실패했습니다.
    pause
    exit /b 1
)
echo [완료] PDF텍스트뷰어.exe 생성 완료!
pause
