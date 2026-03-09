@echo off
REM Run as Administrator to install Windows Service
REM Right-click and select "Run as Administrator"

setlocal enabledelayedexpansion

REM Get the directory where this script is located
set SCRIPT_DIR=%~dp0
set SCRIPT_DIR=%SCRIPT_DIR:~0,-1%

echo Installing Futures Bias Scanner as Windows Service...
echo Location: %SCRIPT_DIR%
echo.

REM Check if running as admin
net session >nul 2>&1
if %errorLevel% neq 0 (
    echo ERROR: This script must be run as Administrator!
    echo Right-click this file and select "Run as Administrator"
    pause
    exit /b 1
)

REM Install Python dependencies
echo Installing Python packages...
pip install -r "%SCRIPT_DIR%\requirements.txt" --quiet

REM Create a wrapper script for NSSM
echo Creating service wrapper...
powershell -Command "
`$content = @'
@echo off
cd /d \"%SCRIPT_DIR%\"
python app.py
'@
[System.IO.File]::WriteAllText('%SCRIPT_DIR%\start_service.bat', `$content)
"

REM Download NSSM if not present
if not exist "%SCRIPT_DIR%\nssm.exe" (
    echo Downloading NSSM (Non-Sucking Service Manager)...
    powershell -Command "
    `$url = 'https://nssm.cc/download/nssm-2.24-101-g897c7f7.zip'
    `$output = '%SCRIPT_DIR%\nssm.zip'
    `$wc = New-Object System.Net.WebClient
    `$wc.DownloadFile(`$url, `$output)
    
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::ExtractToDirectory(`$output, '%SCRIPT_DIR%')
    
    move '%SCRIPT_DIR%\nssm-*\win64\nssm.exe' '%SCRIPT_DIR%\nssm.exe'
    rmdir /s /q '%SCRIPT_DIR%\nssm-*'
    del `$output
    "
)

REM Install the service
echo Installing service...
"%SCRIPT_DIR%\nssm.exe" install "FuturesBiasScanner" "%SCRIPT_DIR%\start_service.bat"

REM Set it to start on boot
"%SCRIPT_DIR%\nssm.exe" set "FuturesBiasScanner" Start SERVICE_AUTO_START

REM Start the service
echo Starting service...
net start "FuturesBiasScanner"

echo.
echo ✓ Service installed successfully!
echo.
echo You can now access the app at: http://localhost:5000
echo.
echo The service will automatically start when you boot your computer.
echo.
echo To remove the service later, run: nssm remove FuturesBiasScanner confirm
echo.
pause
