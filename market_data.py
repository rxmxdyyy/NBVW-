"""
market_data.py — Rate-limited, cached market data API manager.

Every external API is governed by:
  - A daily call budget   (hard limit — never exceeded)
  - A per-call cooldown   (minimum gap between calls)
  - A cache TTL           (how long results stay fresh)
  - A manual_only flag    (True = never called during auto-scan)

Call budget philosophy:
  Alpha Vantage  →  25/day     — manual only, 1 call per type per day max
  Twelve Data    →  800/day    — manual + chat only, never auto-scan
  FRED           →  unlimited  — but cache 6h to be polite
  yfinance       →  unlimited  — but cache 60s to avoid hammering
  Finnhub        →  60/min     — already used for calendar, protect budget
  DuckDuckGo     →  unlimited  — rate-limited to 1 req/3s to avoid blocks

Usage:
    from market_data import MarketData
    md = MarketData()

    # Manual scan — fetch everything
    snapshot = md.get_full_snapshot(is_manual=True)

    # Auto scan — only fast/free sources
    snapshot = md.get_full_snapshot(is_manual=False)

    # Chat context — live prices + web search allowed
    prices = md.get_prices(is_manual=False)
"""

import os
import time
import json
import threading
from datetime import datetime, timezone, date
from typing import Optional

import requests as _req

# ── .env loader ───────────────────────────────────────────────────────────────

def _load_env_key(key: str, default: str = "") -> str:
    val = os.getenv(key, "")
    if val:
        return val
    try:
        base = os.path.dirname(os.path.abspath(__file__))
        env_path = os.path.join(base, ".env")
        if os.path.exists(env_path):
            with open(env_path) as f:
                for line in f:
                    line = line.strip()
                    if line.startswith(f"{key}="):
                        return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return default


# ── API keys ──────────────────────────────────────────────────────────────────

ALPHA_VANTAGE_KEY = _load_env_key("ALPHA_VANTAGE_KEY", "")
TWELVE_DATA_KEY   = _load_env_key("TWELVE_DATA_KEY",   "")
FRED_KEY          = _load_env_key("FRED_KEY",           "")   # optional — anon works too
FINNHUB_KEY       = _load_env_key("FINNHUB_KEY",        "d6kl4qpr01qg51f4cs5gd6kl4qpr01qg51f4cs60")

REQUEST_TIMEOUT = 10


# ── Per-API budget tracker ─────────────────────────────────────────────────────

class _BudgetTracker:
    """
    Tracks daily call counts per API per endpoint type.
    Resets at midnight UTC. Thread-safe.
    """
    def __init__(self):
        self._lock   = threading.Lock()
        self._counts = {}   # {api_name: {date_str: count}}

    def _today(self) -> str:
        return date.today().isoformat()

    def used_today(self, api: str) -> int:
        with self._lock:
            return self._counts.get(api, {}).get(self._today(), 0)

    def increment(self, api: str):
        with self._lock:
            d = self._today()
            self._counts.setdefault(api, {})[d] = \
                self._counts.get(api, {}).get(d, 0) + 1

    def can_call(self, api: str, daily_limit: int) -> bool:
        return self.used_today(api) < daily_limit


_budget = _BudgetTracker()


# ── In-memory cache ───────────────────────────────────────────────────────────

class _Cache:
    """Simple TTL cache. Thread-safe."""
    def __init__(self):
        self._lock  = threading.Lock()
        self._store = {}   # {key: (value, expires_at)}

    def get(self, key: str):
        with self._lock:
            entry = self._store.get(key)
            if entry and time.time() < entry[1]:
                return entry[0]
            return None

    def set(self, key: str, value, ttl_seconds: int):
        with self._lock:
            self._store[key] = (value, time.time() + ttl_seconds)

    def invalidate(self, key: str):
        with self._lock:
            self._store.pop(key, None)


_cache = _Cache()


# ── Last-call timestamps for per-call cooldowns ────────────────────────────────

_last_call: dict = {}
_last_lock = threading.Lock()

def _enforce_cooldown(api: str, seconds: float):
    """Block until cooldown has elapsed for this API."""
    with _last_lock:
        last = _last_call.get(api, 0)
        gap  = time.time() - last
        if gap < seconds:
            time.sleep(seconds - gap)
        _last_call[api] = time.time()


# ─────────────────────────────────────────────────────────────────────────────
# DATA FETCHERS
# Each function returns a dict or None on failure.
# Every function documents its: limit / cooldown / cache / manual_only
# ─────────────────────────────────────────────────────────────────────────────

# ── yfinance: live futures prices ─────────────────────────────────────────────
# Limit: unlimited  |  Cooldown: 5s  |  Cache: 60s  |  manual_only: False

_FUTURES_SYMBOLS = {
    "NQ": "NQ=F",    # Nasdaq-100 E-mini
    "ES": "ES=F",    # S&P 500 E-mini
    "GC": "GC=F",    # Gold
    "CL": "CL=F",    # Crude Oil
    "ZN": "ZN=F",    # 10-Year Treasury Note
    "DX": "DX-Y.NYB", # US Dollar Index
}

def get_futures_prices(is_manual: bool = False) -> Optional[dict]:
    """
    Live futures prices via yfinance. Fast, no key, no daily limit.
    Runs on both manual and auto-scan (but cached 60s so auto-scan is cheap).
    """
    cache_key = "futures_prices"
    cached = _cache.get(cache_key)
    if cached:
        return cached

    _enforce_cooldown("yfinance", 5)

    try:
        import yfinance as yf
        result = {}
        tickers = yf.Tickers(" ".join(_FUTURES_SYMBOLS.values()))
        for name, sym in _FUTURES_SYMBOLS.items():
            try:
                t    = tickers.tickers[sym]
                info = t.fast_info
                result[name] = {
                    "symbol":      sym,
                    "price":       round(float(info.last_price), 2) if info.last_price else None,
                    "prev_close":  round(float(info.previous_close), 2) if info.previous_close else None,
                    "change_pct":  round(((info.last_price - info.previous_close) / info.previous_close) * 100, 3)
                                   if info.last_price and info.previous_close else None,
                    "currency":    getattr(info, "currency", "USD"),
                }
            except Exception:
                result[name] = {"symbol": sym, "price": None, "error": "fetch failed"}
        _cache.set(cache_key, result, ttl_seconds=60)
        return result
    except ImportError:
        return {"error": "yfinance not installed — run: pip install yfinance"}
    except Exception as e:
        return {"error": str(e)[:120]}


# ── FRED: macro economic series ───────────────────────────────────────────────
# Limit: ~120k/day (effectively unlimited)  |  Cooldown: 1s  |  Cache: 6h  |  manual_only: False
# Key optional — anonymous works for most series

_FRED_SERIES = {
    "fed_funds_rate":    "FEDFUNDS",     # Effective Fed Funds Rate
    "cpi_yoy":           "CPIAUCSL",     # CPI All Urban Consumers
    "core_cpi":          "CPILFESL",     # Core CPI (less food & energy)
    "unemployment":      "UNRATE",       # Unemployment Rate
    "10y_yield":         "DGS10",        # 10-Year Treasury Constant Maturity
    "2y_yield":          "DGS2",         # 2-Year Treasury
    "yield_curve_2s10s": "T10Y2Y",       # 10Y-2Y spread (inversion signal)
    "real_gdp":          "A191RL1Q225SBEA",  # Real GDP growth rate
    "m2_money_supply":   "M2SL",         # M2 money supply
    "pce_yoy":           "PCEPI",        # PCE Price Index
}

def get_fred_macro(is_manual: bool = False) -> Optional[dict]:
    """
    Key macro series from FRED (St. Louis Fed).
    Runs on both manual and auto but cached 6 hours — FRED data only updates
    monthly/weekly so frequent calls waste nothing and return stale anyway.
    """
    cache_key = "fred_macro"
    cached = _cache.get(cache_key)
    if cached:
        return cached

    _enforce_cooldown("fred", 1)

    results = {}
    base_url = "https://api.stlouisfed.org/fred/series/observations"

    for name, series_id in _FRED_SERIES.items():
        try:
            params = {
                "series_id":     series_id,
                "api_key":       FRED_KEY if FRED_KEY else "anonymous",
                "file_type":     "json",
                "sort_order":    "desc",
                "limit":         2,         # just latest + previous
                "observation_start": "2020-01-01",
            }
            if not FRED_KEY:
                # FRED anonymous endpoint
                params.pop("api_key")
                url = f"https://fred.stlouisfed.org/graph/fredgraph.json?id={series_id}"
                r = _req.get(url, timeout=REQUEST_TIMEOUT)
            else:
                url = base_url
                r = _req.get(url, params=params, timeout=REQUEST_TIMEOUT)

            if r.status_code == 200:
                data = r.json()
                # Handle both API formats
                obs = data.get("observations") or []
                if obs:
                    latest   = obs[0]
                    previous = obs[1] if len(obs) > 1 else {}
                    results[name] = {
                        "series_id": series_id,
                        "value":     latest.get("value", ""),
                        "date":      latest.get("date", ""),
                        "prev":      previous.get("value", ""),
                        "prev_date": previous.get("date", ""),
                    }
                elif "observations" not in data:
                    # fredgraph.json format: {dates: [...], values: [...]}
                    dates  = data.get("dates",  [])
                    values = data.get("values", [])
                    if values:
                        results[name] = {
                            "series_id": series_id,
                            "value":     str(values[-1]),
                            "date":      str(dates[-1]) if dates else "",
                            "prev":      str(values[-2]) if len(values) > 1 else "",
                            "prev_date": str(dates[-2])  if len(dates)  > 1 else "",
                        }
        except Exception as e:
            results[name] = {"series_id": series_id, "error": str(e)[:80]}
        time.sleep(0.15)   # gentle pacing — FRED has generous limits but be polite

    _cache.set(cache_key, results, ttl_seconds=6 * 3600)
    return results


# ── Alpha Vantage: technical indicators & intraday data ──────────────────────
# Limit: 25/day  |  Cooldown: 15s  |  Cache: 4h  |  manual_only: TRUE
# Hard-budgeted: max 6 calls/day (leaves 19 as buffer)

_AV_DAILY_BUDGET  = 6
_AV_SYMBOLS       = ["SPY", "QQQ", "GLD", "TLT", "UUP"]  # ETF proxies for futures

def get_alpha_vantage_technicals(is_manual: bool = False) -> Optional[dict]:
    """
    RSI + MACD for key ETF proxies via Alpha Vantage.
    MANUAL ONLY — never called during auto-scan.
    Hard budget: max 6 calls/day out of 25 limit.
    """
    if not is_manual:
        # Return cached data if available, otherwise None (don't call API)
        return _cache.get("av_technicals")

    if not ALPHA_VANTAGE_KEY:
        return {"error": "Set ALPHA_VANTAGE_KEY in your .env file to enable technical indicators"}

    cache_key = "av_technicals"
    cached = _cache.get(cache_key)
    if cached:
        return cached

    if not _budget.can_call("alpha_vantage", _AV_DAILY_BUDGET):
        used = _budget.used_today("alpha_vantage")
        return {"error": f"Alpha Vantage daily budget reached ({used}/{_AV_DAILY_BUDGET} calls used). Resets at midnight UTC."}

    _enforce_cooldown("alpha_vantage", 15)

    results = {}
    base = "https://www.alphavantage.co/query"

    for sym in _AV_SYMBOLS:
        if not _budget.can_call("alpha_vantage", _AV_DAILY_BUDGET):
            break

        try:
            # RSI (14-period, daily)
            r = _req.get(base, params={
                "function":   "RSI",
                "symbol":     sym,
                "interval":   "daily",
                "time_period": 14,
                "series_type": "close",
                "apikey":     ALPHA_VANTAGE_KEY,
            }, timeout=REQUEST_TIMEOUT)
            _budget.increment("alpha_vantage")

            rsi_val = None
            if r.status_code == 200:
                data = r.json()
                if "Technical Analysis: RSI" in data:
                    latest_key = next(iter(data["Technical Analysis: RSI"]))
                    rsi_val = float(data["Technical Analysis: RSI"][latest_key]["RSI"])

            results[sym] = {"rsi_14d": round(rsi_val, 2) if rsi_val else None}

            # Interpret RSI
            if rsi_val:
                if rsi_val >= 70:
                    results[sym]["rsi_signal"] = "overbought"
                elif rsi_val <= 30:
                    results[sym]["rsi_signal"] = "oversold"
                else:
                    results[sym]["rsi_signal"] = "neutral"

            _enforce_cooldown("alpha_vantage", 15)  # 4 calls/min on free tier

        except Exception as e:
            results[sym] = {"error": str(e)[:80]}

    _cache.set(cache_key, results, ttl_seconds=4 * 3600)
    return results


# ── Twelve Data: intraday OHLCV ───────────────────────────────────────────────
# Limit: 800/day  |  Cooldown: 8s  |  Cache: 5min  |  manual_only: TRUE
# Budget: max 20 calls/day (800 limit but we protect aggressively)

_TD_DAILY_BUDGET = 20
_TD_FUTURES = {
    "NQ/USD": "NQ1!",    # Twelve Data uses these symbols for futures
    "ES/USD": "ES1!",
    "GC/USD": "GC1!",
}

def get_twelve_data_ohlcv(is_manual: bool = False) -> Optional[dict]:
    """
    1-day OHLCV candles for NQ/ES/GC via Twelve Data.
    MANUAL ONLY.
    Budget: 20 calls/day out of 800 limit.
    """
    if not is_manual:
        return _cache.get("twelve_data_ohlcv")

    if not TWELVE_DATA_KEY:
        return {"error": "Set TWELVE_DATA_KEY in your .env file to enable intraday OHLCV"}

    cache_key = "twelve_data_ohlcv"
    cached = _cache.get(cache_key)
    if cached:
        return cached

    if not _budget.can_call("twelve_data", _TD_DAILY_BUDGET):
        used = _budget.used_today("twelve_data")
        return {"error": f"Twelve Data daily budget reached ({used}/{_TD_DAILY_BUDGET} calls used). Resets at midnight UTC."}

    _enforce_cooldown("twelve_data", 8)

    results = {}
    base = "https://api.twelvedata.com/time_series"

    for name, sym in _TD_FUTURES.items():
        if not _budget.can_call("twelve_data", _TD_DAILY_BUDGET):
            break
        try:
            r = _req.get(base, params={
                "symbol":      sym,
                "interval":    "1day",
                "outputsize":  5,
                "apikey":      TWELVE_DATA_KEY,
            }, timeout=REQUEST_TIMEOUT)
            _budget.increment("twelve_data")

            if r.status_code == 200:
                data = r.json()
                if data.get("status") == "ok" and data.get("values"):
                    vals = data["values"]
                    latest   = vals[0]
                    previous = vals[1] if len(vals) > 1 else {}
                    results[name] = {
                        "date":       latest.get("datetime"),
                        "open":       float(latest.get("open", 0)),
                        "high":       float(latest.get("high", 0)),
                        "low":        float(latest.get("low", 0)),
                        "close":      float(latest.get("close", 0)),
                        "prev_close": float(previous.get("close", 0)) if previous else None,
                        "change_pct": round(
                            ((float(latest["close"]) - float(previous["close"])) / float(previous["close"])) * 100, 3
                        ) if previous and previous.get("close") else None,
                    }
                else:
                    results[name] = {"error": data.get("message", "unknown error")[:80]}
            _enforce_cooldown("twelve_data", 8)
        except Exception as e:
            results[name] = {"error": str(e)[:80]}

    _cache.set(cache_key, results, ttl_seconds=5 * 60)
    return results


# ── Finnhub: earnings + company news (supplement to calendar) ─────────────────
# Limit: 60/min  |  Cooldown: 2s  |  Cache: 30min  |  manual_only: TRUE
# We already use Finnhub for the calendar — protect the same key

_FH_DAILY_BUDGET = 50   # conservative — real limit is 60/min not daily

def get_finnhub_market_news(is_manual: bool = False) -> Optional[dict]:
    """
    Latest general market news from Finnhub.
    MANUAL ONLY — calendar already uses this key on every scan.
    """
    if not is_manual:
        return _cache.get("finnhub_news")

    if not FINNHUB_KEY:
        return None

    cache_key = "finnhub_news"
    cached = _cache.get(cache_key)
    if cached:
        return cached

    if not _budget.can_call("finnhub", _FH_DAILY_BUDGET):
        return {"error": "Finnhub budget limit reached for today"}

    _enforce_cooldown("finnhub", 2)

    try:
        r = _req.get(
            "https://finnhub.io/api/v1/news",
            params={"category": "general", "token": FINNHUB_KEY},
            timeout=REQUEST_TIMEOUT,
        )
        _budget.increment("finnhub")
        if r.status_code == 200:
            items = r.json()[:10]   # top 10 headlines
            result = [{"headline": i.get("headline",""), "source": i.get("source",""),
                       "summary": i.get("summary","")[:200]} for i in items]
            _cache.set(cache_key, result, ttl_seconds=30 * 60)
            return result
    except Exception as e:
        return {"error": str(e)[:100]}
    return None


# ─────────────────────────────────────────────────────────────────────────────
# MASTER SNAPSHOT
# ─────────────────────────────────────────────────────────────────────────────

def get_full_snapshot(is_manual: bool = False) -> dict:
    """
    Aggregate all available market data respecting rate limits.

    is_manual=True  → full fetch (all APIs that have budget remaining)
    is_manual=False → only free/unlimited sources (yfinance + FRED cached)
    """
    snapshot = {
        "timestamp":  datetime.now(timezone.utc).isoformat(),
        "is_manual":  is_manual,
        "prices":     None,
        "macro":      None,
        "technicals": None,
        "ohlcv":      None,
        "news":       None,
        "api_budget": get_budget_status(),
    }

    # yfinance — always, cached 60s (safe for auto-scan)
    snapshot["prices"] = get_futures_prices(is_manual=is_manual)

    # FRED — always, cached 6h (data only updates monthly anyway)
    snapshot["macro"] = get_fred_macro(is_manual=is_manual)

    # Manual-only APIs
    if is_manual:
        snapshot["technicals"] = get_alpha_vantage_technicals(is_manual=True)
        snapshot["ohlcv"]      = get_twelve_data_ohlcv(is_manual=True)
        snapshot["news"]       = get_finnhub_market_news(is_manual=True)

    return snapshot


def get_budget_status() -> dict:
    """Return today's API call counts for UI display."""
    return {
        "alpha_vantage": {
            "used":  _budget.used_today("alpha_vantage"),
            "limit": _AV_DAILY_BUDGET,
            "pct":   round(_budget.used_today("alpha_vantage") / _AV_DAILY_BUDGET * 100),
        },
        "twelve_data": {
            "used":  _budget.used_today("twelve_data"),
            "limit": _TD_DAILY_BUDGET,
            "pct":   round(_budget.used_today("twelve_data") / _TD_DAILY_BUDGET * 100),
        },
        "finnhub": {
            "used":  _budget.used_today("finnhub"),
            "limit": _FH_DAILY_BUDGET,
            "pct":   round(_budget.used_today("finnhub") / _FH_DAILY_BUDGET * 100),
        },
    }


def format_snapshot_for_context(snapshot: dict) -> str:
    """
    Render the market data snapshot as clean text for injection
    into the APEX chat system prompt.
    """
    if not snapshot:
        return ""

    lines = []
    ts    = snapshot.get("timestamp", "")[:19].replace("T", " ")
    lines.append(f"=== LIVE MARKET DATA ({ts} UTC) ===")

    # Prices
    prices = snapshot.get("prices") or {}
    if prices and "error" not in prices:
        lines.append("\nFUTURES PRICES:")
        labels = {"NQ": "NQ (Nasdaq-100)", "ES": "ES (S&P 500)", "GC": "GC (Gold)",
                  "CL": "CL (Crude Oil)", "ZN": "ZN (10Y Treasury)", "DX": "DXY (Dollar Index)"}
        for key, label in labels.items():
            p = prices.get(key, {})
            if p and p.get("price"):
                chg = p.get("change_pct")
                chg_str = f" ({chg:+.2f}%)" if chg is not None else ""
                lines.append(f"  {label}: {p['price']:,.2f}{chg_str}")

    # FRED macro
    macro = snapshot.get("macro") or {}
    if macro and "error" not in macro:
        lines.append("\nMACRO DATA (FRED):")
        labels_m = {
            "fed_funds_rate":    "Fed Funds Rate",
            "10y_yield":         "10Y Treasury Yield",
            "2y_yield":          "2Y Treasury Yield",
            "yield_curve_2s10s": "Yield Curve (10Y-2Y)",
            "unemployment":      "Unemployment Rate",
            "cpi_yoy":           "CPI (All Urban)",
            "core_cpi":          "Core CPI",
            "pce_yoy":           "PCE Price Index",
            "real_gdp":          "Real GDP Growth",
        }
        for key, label in labels_m.items():
            m = macro.get(key, {})
            if m and m.get("value") and m["value"] not in (".", ""):
                prev = m.get("prev", "")
                prev_str = f" (prev: {prev})" if prev and prev not in (".", "") else ""
                lines.append(f"  {label}: {m['value']}{prev_str}  [{m.get('date','')}]")

    # Technicals (manual only)
    tech = snapshot.get("technicals") or {}
    if tech and "error" not in tech:
        lines.append("\nTECHNICAL INDICATORS (RSI-14, daily):")
        for sym, data in tech.items():
            if data.get("rsi_14d"):
                sig = data.get("rsi_signal", "")
                lines.append(f"  {sym}: RSI {data['rsi_14d']} — {sig}")

    # OHLCV (manual only)
    ohlcv = snapshot.get("ohlcv") or {}
    if ohlcv and "error" not in ohlcv:
        lines.append("\nOHLCV (1-day candle):")
        for sym, data in ohlcv.items():
            if data.get("close"):
                chg = data.get("change_pct")
                chg_str = f" ({chg:+.2f}%)" if chg is not None else ""
                lines.append(
                    f"  {sym}: O={data['open']:.2f} H={data['high']:.2f} "
                    f"L={data['low']:.2f} C={data['close']:.2f}{chg_str}"
                )

    # Budget status
    budget = snapshot.get("api_budget") or {}
    if budget:
        lines.append("\nAPI BUDGET TODAY:")
        for api, b in budget.items():
            lines.append(f"  {api}: {b['used']}/{b['limit']} calls ({b['pct']}%)")

    return "\n".join(lines)
