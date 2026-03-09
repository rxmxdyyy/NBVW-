# Futures News Bias Scanner - Web Version

## What Changed

We've converted your app from **Tkinter (desktop)** to **Flask + Web UI** for:
- ✅ Beautiful glassmorphism UI with the background image showing perfectly
- ✅ Smooth animations and transitions
- ✅ Better performance and responsiveness
- ✅ Easy to customize styling (just edit CSS)
- ✅ Access from any browser (localhost:5000)

## File Structure

```
project/
├── app.py                 # Flask backend
├── requirements.txt       # Python dependencies
├── run.bat               # Windows launcher
├── bg.png                # Background image
├── templates/
│   └── index.html        # Web UI
├── static/
│   └── bg.png            # Background for web
└── bias_engine.py        # (Keep your existing files)
    news_fetcher.py
    article_fetcher.py
    ... (etc)
```

## Installation & Running

### Windows:
1. Place all files in a folder (C:\YourProject\)
2. Double-click `run.bat`
3. Open browser to `http://localhost:5000`

### Mac/Linux:
```bash
pip install -r requirements.txt
python app.py
```

Then open `http://localhost:5000` in your browser

## Key Features

- **Background Image**: Now displays perfectly with glassmorphism effect
- **Real-time Analysis**: Click "RUN SCAN" to analyze
- **Time Windows**: Select 6h, 24h, 48h, or 72h analysis windows
- **Smooth UI**: No more Tkinter limitations
- **Responsive Layout**: Works on any screen size

## Customization

### Change Colors/Style
Edit `templates/index.html` - modify the `<style>` section:
- `#00ff88` = Green accent
- `#4da8ff` = Blue accent
- `#ff3358` = Red accent
- `rgba(26, 26, 26, 0.6)` = Card background opacity

### Change Background
Replace `static/bg.png` with any image (1536x1024 works best)

## Performance

The web version is:
- **Faster** than Tkinter UI rendering
- **Smoother** with CSS animations
- **More responsive** to interactions
- **Lighter on resources**

## Troubleshooting

**Port 5000 in use?**
Edit `app.py` last line:
```python
app.run(debug=True, port=5001, use_reloader=False)  # Change to 5001
```

**Not finding bg.png?**
Make sure `static/bg.png` exists and the Flask `templates/` and `static/` folders are in the same directory as `app.py`

**Analysis not running?**
Check that all your existing modules (bias_engine.py, etc) are in the same folder as app.py

## Next Steps

You can now:
1. Add more UI sections (modify `index.html`)
2. Add real-time updates (use WebSockets)
3. Deploy to a server (Heroku, AWS, etc)
4. Build a mobile app using the same API
5. Add database for historical data

The Flask backend handles all your existing logic - we just replaced the UI layer!
