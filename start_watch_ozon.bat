@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_CMD=python"
where python >nul 2>nul
if errorlevel 1 (
    set "PYTHON_CMD=py -3"
)

set "MUMU_CANDIDATE=%MUMU_EXE%"
if not defined MUMU_CANDIDATE (
    for %%F in (
        "C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell\MuMuPlayer.exe"
        "C:\Program Files\Netease\MuMuPlayer-12.0\shell\MuMuPlayer.exe"
        "C:\Program Files\MuMuPlayer-12.0\shell\MuMuPlayer.exe"
        "C:\Program Files\MuMuPlayerGlobal-12.0\shell\MuMuPlayer.exe"
        "C:\Program Files (x86)\Netease\MuMuPlayerGlobal-12.0\shell\MuMuPlayer.exe"
        "C:\Program Files (x86)\Netease\MuMuPlayer-12.0\shell\MuMuPlayer.exe"
    ) do (
        if exist %%~F (
            set "MUMU_CANDIDATE=%%~F"
            goto :launch_mumu
        )
    )
)

:launch_mumu
if defined MUMU_CANDIDATE (
    echo Starting MuMu: "%MUMU_CANDIDATE%"
    start "" "%MUMU_CANDIDATE%"
    echo Waiting 25 seconds for emulator startup...
    timeout /t 25 /nobreak >nul
) else (
    echo MuMu executable not found automatically.
    echo Start MuMu manually, or set MUMU_EXE in this .bat file.
    echo Continuing to monitor startup...
    timeout /t 5 /nobreak >nul
)

echo Launching watch_ozon.py...
call %PYTHON_CMD% "%~dp0watch_ozon.py"

echo.
echo watch_ozon.py finished. Press any key to close.
pause >nul
