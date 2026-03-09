"""
news_fetcher.py v3.0 — 100+ RSS feeds, concurrent fetch, full RSS body extraction.

Key improvements over v2.1:
- RSS entries now include `rss_body` field extracted from feed summary/content
  so Ollama can score from feed text even when the article URL is paywalled
- 30+ new free/open sources added — regional Feds, ECB, IMF, BIS, Substack
  economists, futures-specific sources, commodity feeds
- _fetch_one extracts and cleans RSS body text alongside title
- fetch_headlines returns rss_body in each headline dict
- investing.com calendar scraper hardened against Cloudflare challenge pages
"""

import feedparser
import requests
from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading
import os
import sys
import re

LOOKBACK_HOURS  = 36
# Finnhub API key — override via FINNHUB_KEY env var or .env file
_DEFAULT_FINNHUB_KEY = "d6kl4qpr01qg51f4cs5gd6kl4qpr01qg51f4cs60"
FINNHUB_KEY     = os.getenv("FINNHUB_KEY", _DEFAULT_FINNHUB_KEY)
REQUEST_TIMEOUT = 8
MAX_WORKERS     = 20

RSS_FEEDS = [
    # ── US Government / Central Bank ──────────────────────────────────────────
    ("Federal Reserve",            "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Fed H.15 Rates",             "https://www.federalreserve.gov/feeds/h15.xml"),
    ("Fed FRED Blog",              "https://fredblog.stlouisfed.org/feed/"),
    ("BLS (CPI / Jobs)",           "https://www.bls.gov/feed/bls_latest.rss"),
    ("BEA (GDP / PCE)",            "https://apps.bea.gov/rss/rss.xml"),
    ("US Treasury",                "https://home.treasury.gov/system/files/rss/rss.xml"),
    ("Congressional Budget Office","https://www.cbo.gov/rss/recurring/all.xml"),
    ("CFTC",                       "https://www.cftc.gov/rss/pressreleases.xml"),
    ("SEC News",                   "https://www.sec.gov/rss/news/press.rss"),
    ("White House",                "https://www.whitehouse.gov/feed/"),
    # ── Regional Federal Reserve Banks ────────────────────────────────────────
    ("NY Fed Liberty Street",      "https://libertystreeteconomics.newyorkfed.org/feed/"),
    ("Atlanta Fed Macroblog",      "https://www.atlantafed.org/rss/macroblog"),
    ("Chicago Fed Letter",         "https://www.chicagofed.org/publications/chicago-fed-letter/index.rss"),
    ("Dallas Fed Research",        "https://www.dallasfed.org/~/media/microsites/research/rss/dallasfed_research.xml"),
    ("San Francisco Fed",          "https://www.frbsf.org/feeds/"),
    # ── International Central Banks & Institutions ────────────────────────────
    ("ECB Press Releases",         "https://www.ecb.europa.eu/rss/press.html"),
    ("ECB Economic Bulletin",      "https://www.ecb.europa.eu/rss/publication_economic_bulletin.html"),
    ("Bank of England",            "https://www.bankofengland.co.uk/rss/news"),
    ("IMF News",                   "https://www.imf.org/en/News/rss?language=eng"),
    ("World Bank Finance",         "https://feeds.worldbank.org/worldbank/finances-development"),
    ("BIS",                        "https://www.bis.org/rss/press.rss"),
    # ── Exchanges / Market Infrastructure ─────────────────────────────────────
    ("CME Group News",             "https://www.cmegroup.com/rss-feeds/cmegroup-news.xml"),
    ("CME Investor Relations",     "https://www.cmegroup.com/rss-feeds/investor-news.xml"),
    ("NASDAQ Futures Alerts",      "https://www.nasdaqtrader.com/rss.aspx?feed=futurestraderalert"),
    ("NASDAQ General News",        "https://www.nasdaqtrader.com/rss.aspx?feed=generalnews"),
    # ── Wire Services ─────────────────────────────────────────────────────────
    ("Reuters Business",           "https://feeds.reuters.com/reuters/businessNews"),
    ("Reuters Top News",           "https://feeds.reuters.com/reuters/topNews"),
    ("Reuters Markets",            "https://feeds.reuters.com/reuters/financialsNews"),
    ("Reuters US News",            "https://feeds.reuters.com/Reuters/domesticNews"),
    ("AP Business",                "https://feeds.feedburner.com/associated-press/business-news"),
    ("AP Economy",                 "https://feeds.feedburner.com/associated-press/economy"),
    # ── Major Financial Outlets ────────────────────────────────────────────────
    ("Bloomberg Economics",        "https://feeds.bloomberg.com/economics/news.rss"),
    ("Bloomberg Markets",          "https://feeds.bloomberg.com/markets/news.rss"),
    ("Bloomberg Politics",         "https://feeds.bloomberg.com/politics/news.rss"),
    ("WSJ Economy",                "https://feeds.a.dj.com/rss/RSSEconomics.xml"),
    ("WSJ Markets",                "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("WSJ US Business",            "https://feeds.a.dj.com/rss/WSJcomUSBusiness.xml"),
    ("FT Markets",                 "https://www.ft.com/markets?format=rss"),
    ("FT Economics",               "https://www.ft.com/economics?format=rss"),
    ("FT Alphaville",              "https://www.ft.com/alphaville?format=rss"),
    ("FT US",                      "https://www.ft.com/us?format=rss"),
    ("CNBC Economy",               "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
    ("CNBC Top News",              "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
    ("CNBC Futures Now",           "https://www.cnbc.com/id/100000519/device/rss/rss.html"),
    ("CNBC Bonds/Rates",           "https://www.cnbc.com/id/20910887/device/rss/rss.html"),
    ("MarketWatch Top",            "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch Economy",        "https://feeds.content.dowjones.io/public/rss/mw_economy"),
    ("MarketWatch Commodities",    "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"),
    ("MarketWatch Bonds",          "https://feeds.content.dowjones.io/public/rss/mw_bonds"),
    ("Barron's Markets",           "https://feeds.barrons.com/barrons_marketpulse"),
    # ── Full-text RSS — body text available directly in feed ──────────────────
    ("ZeroHedge",                  "https://feeds.feedburner.com/zerohedge/feed"),
    ("ForexLive News",             "https://www.forexlive.com/feed/news"),
    ("ForexLive Analysis",         "https://www.forexlive.com/feed/analysis"),
    ("FXStreet News",              "https://www.fxstreet.com/rss/news"),
    ("FXStreet Analysis",          "https://www.fxstreet.com/rss/analysis"),
    ("FXStreet Central Banks",     "https://www.fxstreet.com/rss/central-banks"),
    ("ForexCrunch",                "https://www.forexcrunch.com/feed/"),
    ("DailyFX",                    "https://www.dailyfx.com/feeds/all"),
    ("Calculated Risk",            "https://calculatedrisk.substack.com/feed"),
    ("LeapRate",                   "https://www.leaprate.com/feed/"),
    # ── Substack Economists — full article text in feed ───────────────────────
    ("Noahpinion",                 "https://noahpinion.substack.com/feed"),
    ("The Overshoot",              "https://theovershoot.co/feed"),
    ("Apricitas Economics",        "https://apricitas.substack.com/feed"),
    ("Employ America",             "https://employamerica.substack.com/feed"),
    ("Kyla Scanlon",               "https://kylascan.substack.com/feed"),
    # ── Economic Data / Calendar ───────────────────────────────────────────────
    ("Trading Economics",          "https://tradingeconomics.com/rss"),
    ("EconDay",                    "https://www.econday.com/rss.asp"),
    ("Myfxbook Calendar",          "https://www.myfxbook.com/rss/forex-economic-calendar.xml"),
    ("Investing.com News",         "https://www.investing.com/rss/news.rss"),
    ("Investing.com Analysis",     "https://www.investing.com/rss/analysis.rss"),
    ("Investopedia News",          "https://www.investopedia.com/feedbuilder/feed/getfeed?feedName=rss_headline"),
    # ── Gold / Commodities — full text in feed ────────────────────────────────
    ("Kitco Gold News",            "https://www.kitco.com/rss/kitconews.rss"),
    ("Kitco Market Nuggets",       "https://www.kitco.com/rss/marketnuggets.rss"),
    ("Kitco Gold Commentary",      "https://www.kitco.com/rss/commentary.rss"),
    ("Gold Price News",            "https://goldprice.org/rss/gold-price-news.xml"),
    ("Mining.com",                 "https://www.mining.com/feed/"),
    # ── Futures / Derivatives ─────────────────────────────────────────────────
    ("Barchart Futures",           "https://www.barchart.com/news/rss"),
    ("Futures Magazine",           "https://www.futuresmag.com/rss"),
    # ── Broader Market / Macro ────────────────────────────────────────────────
    ("Yahoo Finance",              "https://finance.yahoo.com/news/rssindex"),
    ("Seeking Alpha Markets",      "https://seekingalpha.com/market_currents.xml"),
    ("Business Insider Markets",   "https://markets.businessinsider.com/rss/news"),
    ("The Street",                 "https://www.thestreet.com/rss/01_news_and_analysis.xml"),
    ("Motley Fool",                "https://www.fool.com/a/feeds/foolwatch?format=rss"),
    ("Global Finance",             "https://www.gfmag.com/feed"),
    ("The Bond Buyer",             "https://www.bondbuyer.com/feeds/rss"),
    ("Al Jazeera Economy",         "https://www.aljazeera.com/xml/rss/all.xml"),
    ("Politico Economy",           "https://www.politico.com/rss/economy.xml"),
    # ── Think Tanks / Policy ──────────────────────────────────────────────────
    ("Brookings Economics",        "https://www.brookings.edu/topic/economics/feed/"),
    ("Peterson Institute",         "https://www.piie.com/rss.xml"),
    ("Council on Foreign Relations","https://www.cfr.org/rss/economics"),
    # ── Options / Volatility ──────────────────────────────────────────────────
    ("Options Insider",            "https://www.optionsinsider.com/feed/"),
    ("Cboe News",                  "https://www.cboe.com/rss/newsroom/"),
    ("Sentiment Trader",           "https://sentimentrader.com/blog/feed/"),
    # ── Crypto (macro-relevant) ────────────────────────────────────────────────
    ("CoinDesk",                   "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("CoinTelegraph",              "https://cointelegraph.com/rss"),
    ("Decrypt",                    "https://decrypt.co/feed"),
    # ── Energy / Commodities ──────────────────────────────────────────────────
    ("OilPrice.com",               "https://oilprice.com/rss/main"),
    ("EIA Weekly",                 "https://www.eia.gov/rss/news.xml"),
    ("Platts Commodities",         "https://www.spglobal.com/commodity-insights/en/rss-feed/oil"),
    ("Agriculture USDA",           "https://www.usda.gov/rss/home.xml"),
    # ── International Markets ─────────────────────────────────────────────────
    ("South China Morning Post",   "https://www.scmp.com/rss/91/feed"),
    ("Nikkei Asia Business",       "https://asia.nikkei.com/rss/feed/business"),
    ("Reuters Asia Finance",       "https://feeds.reuters.com/reuters/AsiaFinanceNews"),
    ("Financial Post",             "https://financialpost.com/feed/"),
    # ── Technical Analysis / Charting ────────────────────────────────────────
    ("StockCharts CPRS",           "https://stockcharts.com/articles/mailbag/atom.xml"),
    ("TradingView Ideas",          "https://www.tradingview.com/feed/"),
    # ── Alternative / Sentiment Data ─────────────────────────────────────────
    ("NBER Working Papers",        "https://www.nber.org/rss/new_working_papers.rss"),
    ("St Louis Fed On The Economy","https://www.stlouisfed.org/on-the-economy/rss"),
    ("Bankrate Financial",         "https://www.bankrate.com/rss/"),
    ("Seeking Alpha Earnings",     "https://seekingalpha.com/tag/earnings.xml"),
    ("Morningstar News",           "https://www.morningstar.com/rss/news"),
    # ── Geopolitical / Risk ────────────────────────────────────────────────────
    ("Foreign Policy",             "https://foreignpolicy.com/feed/"),
    ("War on the Rocks",           "https://warontherocks.com/feed/"),
    ("Axios World",                "https://www.axios.com/feeds/feed.rss"),
    ("Axios Markets",              "https://www.axios.com/pro/markets-newsletter"),
    # ── Fixed Income / Rates ──────────────────────────────────────────────────
    ("MBS Highway",                "https://www.mbshighway.com/feed/"),
    ("Calculated Risk Housing",    "https://www.calculatedriskblog.com/feeds/posts/default"),
]


# ── Safe output ────────────────────────────────────────────────────────────────

def _safe_print(*args, **kwargs):
    try:
        if sys.stdout is not None:
            print(*args, **kwargs)
    except Exception:
        pass


# ── RSS body text extraction ──────────────────────────────────────────────────

_BOILERPLATE_FRAGS = [
    "subscribe", "sign up", "newsletter", "cookie", "privacy policy",
    "terms of service", "all rights reserved", "advertisement",
    "click here", "read more", "follow us", "share this",
    "javascript", "enable javascript", "loading",
    "you may also like", "related articles",
]

def _clean_rss_text(raw: str) -> str:
    """Strip HTML and boilerplate from RSS summary/content. Max 2000 chars."""
    if not raw:
        return ""
    try:
        soup = BeautifulSoup(raw, "html.parser")
        text = soup.get_text(separator=" ")
    except Exception:
        text = re.sub(r"<[^>]+>", " ", raw)

    text = re.sub(r"\s+", " ", text).strip()

    lines = []
    for line in text.split("."):
        line = line.strip()
        if len(line) < 15:
            continue
        if any(bp in line.lower() for bp in _BOILERPLATE_FRAGS):
            continue
        lines.append(line)

    cleaned = ". ".join(lines).strip()
    return cleaned[:2000] if cleaned else ""


def _extract_rss_body(entry) -> str:
    """
    Extract richest body text from RSS entry.
    Priority: content > summary_detail > summary > description
    Returns cleaned plain text or empty string.
    """
    # feedparser 'content' is a list
    content = getattr(entry, "content", None)
    if content:
        for c in content:
            val = c.get("value", "") if isinstance(c, dict) else getattr(c, "value", "")
            cleaned = _clean_rss_text(val)
            if len(cleaned) > 80:
                return cleaned

    # summary_detail
    sd = getattr(entry, "summary_detail", None)
    if sd:
        val = sd.get("value", "") if isinstance(sd, dict) else getattr(sd, "value", "")
        cleaned = _clean_rss_text(val)
        if len(cleaned) > 80:
            return cleaned

    # summary
    summary = getattr(entry, "summary", "") or ""
    cleaned = _clean_rss_text(summary)
    if len(cleaned) > 80:
        return cleaned

    # description
    desc = getattr(entry, "description", "") or ""
    cleaned = _clean_rss_text(desc)
    if len(cleaned) > 80:
        return cleaned

    return ""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _parse_date(entry):
    for attr in ("published_parsed", "updated_parsed"):
        t = getattr(entry, attr, None)
        if t:
            try:
                return datetime(*t[:6], tzinfo=timezone.utc)
            except Exception:
                pass
    return datetime.now(timezone.utc)


def _fetch_one(source, url, cutoff, lock, seen):
    items = []
    try:
        try:
            raw = requests.get(url, timeout=REQUEST_TIMEOUT,
                               headers={"User-Agent": "Mozilla/5.0"},
                               allow_redirects=True)
            feed = feedparser.parse(raw.text)
        except Exception:
            return items

        for entry in feed.entries:
            title = (getattr(entry, "title", None) or entry.get("title", "") or "").strip()
            if not title:
                continue
            pub = _parse_date(entry)
            if pub < cutoff:
                continue
            with lock:
                if title in seen:
                    continue
                seen.add(title)

            rss_body = _extract_rss_body(entry)

            items.append({
                "title":     title,
                "source":    source,
                "published": pub,
                "link":      entry.get("link", ""),
                "rss_body":  rss_body,
            })
    except Exception:
        pass
    return items


# ── Public API ────────────────────────────────────────────────────────────────

def fetch_headlines(show_progress=False, lookback_hours=None, progress_callback=None):
    hours  = lookback_hours if lookback_hours is not None else LOOKBACK_HOURS
    cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
    results, seen, lock = [], set(), threading.Lock()
    total = len(RSS_FEEDS)
    done  = 0
    ok    = 0
    fail  = 0

    if progress_callback:
        try:
            progress_callback(0, total, "Starting RSS fetch...")
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {
            pool.submit(_fetch_one, src, url, cutoff, lock, seen): src
            for src, url in RSS_FEEDS
        }
        for future in as_completed(futures):
            src   = futures[future]
            done += 1
            try:
                items = future.result()
                if items:
                    results.extend(items)
                ok += 1
            except Exception:
                fail += 1

            if progress_callback:
                try:
                    progress_callback(done, total, src)
                except Exception:
                    pass

    if progress_callback:
        try:
            progress_callback(total, total, "Done!")
        except Exception:
            pass

    results.sort(key=lambda x: x["published"], reverse=True)

    with_body = sum(1 for r in results if r.get("rss_body"))
    _safe_print(f"[RSS] {ok}/{total} feeds ok | {fail} failed | {len(results)} headlines ({hours}h)")
    _safe_print(f"[RSS] {with_body}/{len(results)} headlines have RSS body text")
    return results


def fetch_economic_calendar():
    return _calendar_finnhub() if FINNHUB_KEY else _calendar_investing()


def _calendar_finnhub():
    events = []
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        url   = (f"https://finnhub.io/api/v1/calendar/economic"
                 f"?from={today}&to={today}&token={FINNHUB_KEY}")
        data  = requests.get(url, timeout=REQUEST_TIMEOUT).json().get("economicCalendar", [])
        for ev in data:
            events.append({
                "event":    ev.get("event", ""),
                "actual":   str(ev.get("actual",   "")),
                "forecast": str(ev.get("estimate", "")),
                "previous": str(ev.get("prev",     "")),
            })
        _safe_print(f"[RSS] [finnhub] {len(events)} events")
    except Exception as e:
        _safe_print(f"[RSS] [finnhub] error: {e}")
    return events


def _calendar_investing():
    events = []
    try:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept":          "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "DNT":             "1",
            "Connection":      "keep-alive",
            "Upgrade-Insecure-Requests": "1",
        }
        resp = requests.get(
            "https://www.investing.com/economic-calendar/",
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )

        if resp.status_code != 200:
            _safe_print(f"  [investing.com] HTTP {resp.status_code} — skipping")
            return events

        text_lower = resp.text.lower()
        if (len(resp.text) < 5000
                or "challenge" in text_lower
                or "cf-browser-verification" in text_lower
                or "just a moment" in text_lower
                or "enable javascript" in text_lower):
            _safe_print("  [investing.com] Challenge/JS page — skipping")
            return events

        soup = BeautifulSoup(resp.text, "html.parser")
        rows = soup.select("tr.js-event-item")

        if not rows:
            _safe_print("  [investing.com] No calendar rows (JS-rendered?) — skipping")
            return events

        for row in rows:
            n = row.select_one(".event")
            if not n:
                continue
            def gt(sel, r=row):
                el = r.select_one(sel)
                return el.get_text(strip=True) if el else ""
            events.append({
                "event":    n.get_text(strip=True),
                "actual":   gt(".actual"),
                "forecast": gt(".forecast"),
                "previous": gt(".prev"),
            })
        _safe_print(f"  [investing.com] {len(events)} events")
    except requests.exceptions.Timeout:
        _safe_print("  [investing.com] Timeout — skipping")
    except Exception as e:
        _safe_print(f"  [investing.com] error: {e}")
    return events
