@echo off
echo Futures News Bias Scanner - Web Version
echo.
echo Installing dependencies...
pip install -r requirements.txt

echo.
echo Starting Flask server...
python app.py

pause
