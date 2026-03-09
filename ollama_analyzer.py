"""
ollama_analyzer.py v3.0 — Local Ollama AI scoring with optimized tiered prompts.

Changes from v2.0:
- Tier 1 (CPI/PCE/FOMC) and Tier 2/confirmation headlines use separate focused prompts
- Gold scored independently from EQ — handles divergent cases correctly
- Regime context injected into every prompt so model knows current environment
- Negation scoped to nearest clause, not whole headline
- num_predict raised to 512 to prevent JSON truncation
- Recommended model switched to mistral:7b for better JSON reliability
- System prompt tightened — no filler, pure instruction

Pipeline per flagged headline:
  1. Fetch the RSS article link via article_fetcher
  2. Classify headline as Tier 1 or Tier 2
  3. Build tier-appropriate prompt with regime context injected
  4. Send to Ollama — expect strict JSON
  5. Derive eq_score / gold_score from response fields independently
  6. Report every step to the console in real time
"""

import os
import sys
import json
import time
import subprocess
import threading
import atexit
from dataclasses import dataclass, field
from typing import List, Optional

try:
    import requests as _requests
    _REQUESTS_OK = True
except ImportError:
    _REQUESTS_OK = False

# ── Safe stdout print ─────────────────────────────────────────────────────────
def _sp(*a, **k):
    try:
        if sys.stdout:
            print(*a, **k)
    except Exception:
        pass

# ── Config ────────────────────────────────────────────────────────────────────
OLLAMA_HOST       = "http://localhost:11434"
OLLAMA_API_URL    = f"{OLLAMA_HOST}/api/generate"
OLLAMA_HEALTH_URL = f"{OLLAMA_HOST}/api/tags"
REQUEST_TIMEOUT   = 120
STARTUP_WAIT      = 30
STARTUP_POLL      = 0.5
DEFAULT_MODEL     = "mistral:7b"   # better JSON compliance than llama3.1:8b

# ── Process state ─────────────────────────────────────────────────────────────
_ollama_proc:  Optional[subprocess.Popen] = None
_ollama_lock   = threading.Lock()
_we_started_it = False
_stop_event    = threading.Event()


# ── .env helpers ──────────────────────────────────────────────────────────────

def _read_env_file() -> dict:
    result = {}
    try:
        base = (os.path.dirname(sys.executable)
                if getattr(sys, 'frozen', False)
                else os.path.dirname(os.path.abspath(__file__)))
        env_path = os.path.join(base, ".env")
        if not os.path.exists(env_path):
            return result
        with open(env_path, "r", encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                result[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return result


def _get_config() -> dict:
    env = _read_env_file()
    model = (os.getenv("OLLAMA_MODEL", "").strip()
             or env.get("OLLAMA_MODEL", "").strip()
             or DEFAULT_MODEL)
    custom_path = (os.getenv("OLLAMA_PATH", "").strip()
                   or env.get("OLLAMA_PATH", "").strip())
    blend_str = (os.getenv("OLLAMA_BLEND_WEIGHT", "").strip()
                 or env.get("OLLAMA_BLEND_WEIGHT", "0.35"))
    try:
        blend = max(0.0, min(1.0, float(blend_str)))
    except Exception:
        blend = 0.35
    return {"model": model, "ollama_path": custom_path, "blend_weight": blend}


# ── Ollama process lifecycle ───────────────────────────────────────────────────

def _find_ollama_exe() -> Optional[str]:
    cfg = _get_config()
    if cfg["ollama_path"] and os.path.exists(cfg["ollama_path"]):
        return cfg["ollama_path"]
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""),
                     "Programs", "Ollama", "ollama.exe"),
        os.path.join(os.environ.get("USERPROFILE", ""),
                     "scoop", "apps", "ollama", "current", "ollama.exe"),
        "ollama", "ollama.exe",
    ]
    for c in candidates:
        try:
            if os.path.exists(c):
                return c
        except Exception:
            pass
    try:
        r = subprocess.run(["where", "ollama"],
                           capture_output=True, text=True, timeout=5)
        if r.returncode == 0:
            p = r.stdout.strip().splitlines()[0]
            if p:
                return p
    except Exception:
        pass
    return None


def _is_ollama_running() -> bool:
    try:
        r = _requests.get(OLLAMA_HEALTH_URL, timeout=3)
        return r.status_code == 200
    except Exception:
        return False


def _start_ollama() -> tuple:
    global _ollama_proc, _we_started_it
    with _ollama_lock:
        if _is_ollama_running():
            _sp("[Ollama] Already running — will not shut down after scan.", flush=True)
            _we_started_it = False
            return False, ""
        exe = _find_ollama_exe()
        if not exe:
            return False, (
                "Ollama not found. Install from https://ollama.com/download "
                "then restart the app."
            )
        _sp(f"[Ollama] Launching: {exe} serve", flush=True)
        try:
            kwargs = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            _ollama_proc   = subprocess.Popen([exe, "serve"], **kwargs)
            _we_started_it = True
            atexit.register(_shutdown_ollama)
        except Exception as e:
            return False, f"Failed to launch Ollama: {e}"

    deadline = time.time() + STARTUP_WAIT
    while time.time() < deadline:
        if _stop_event.is_set():
            return False, "Stopped by user."
        if _is_ollama_running():
            _sp("[Ollama] Ready.", flush=True)
            return True, ""
        time.sleep(STARTUP_POLL)
    return False, f"Ollama did not respond within {STARTUP_WAIT}s."


def _shutdown_ollama():
    global _ollama_proc, _we_started_it
    with _ollama_lock:
        if not _we_started_it or _ollama_proc is None:
            return
        if _ollama_proc.poll() is None:
            _sp("[Ollama] Economy shutdown — stopping local AI engine.", flush=True)
            try:
                _ollama_proc.terminate()
                try:
                    _ollama_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    _ollama_proc.kill()
            except Exception as e:
                _sp(f"[Ollama] Shutdown error: {e}", flush=True)
        _ollama_proc   = None
        _we_started_it = False


def set_stop_event(event):
    global _stop_event
    _stop_event = event


# ── Model management ──────────────────────────────────────────────────────────

def _model_is_pulled(model: str) -> bool:
    try:
        r = _requests.get(OLLAMA_HEALTH_URL, timeout=5)
        if r.status_code == 200:
            models = [m.get("name", "") for m in r.json().get("models", [])]
            base = model.split(":")[0].lower()
            return any(base in m.lower() for m in models)
    except Exception:
        pass
    return False


def _pull_model(model: str, progress_callback=None) -> tuple:
    if _model_is_pulled(model):
        _sp(f"[Ollama] Model '{model}' already downloaded.", flush=True)
        return True, ""
    _sp(f"[Ollama] Downloading model '{model}' — first run only...", flush=True)
    if progress_callback:
        progress_callback(0, 0, f"🦙 Ollama: Downloading {model} (first run only)...")
    exe = _find_ollama_exe()
    if not exe:
        return False, "Ollama executable not found for model pull."
    try:
        result = subprocess.run(
            [exe, "pull", model],
            capture_output=True, text=True, timeout=600
        )
        if result.returncode == 0:
            _sp(f"[Ollama] Model '{model}' ready.", flush=True)
            return True, ""
        err = (result.stderr or result.stdout or "").strip()
        return False, f"Model pull failed: {err[:200]}"
    except subprocess.TimeoutExpired:
        return False, "Model download timed out after 10 minutes."
    except Exception as e:
        return False, f"Model pull error: {e}"


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class OllamaScore:
    headline:           str   = ""
    link:               str   = ""
    source:             str   = ""
    tier:               str   = "tier2"      # "tier1_cpi" | "tier1_pce" | "tier1_fomc" | "tier2"
    direction:          str   = "neutral"
    confidence:         str   = "unconfirmed"
    reasoning:          str   = ""
    negated:            bool  = False
    neg_word:           str   = ""
    regime_note:        str   = "none"
    unable_to_analyze:  bool  = False
    unable_reason:      str   = ""
    eq_score:           float = 0.0
    gold_score:         float = 0.0          # now scored independently
    eq_direction:       str   = "neutral"    # raw eq direction before confidence weighting
    gold_direction:     str   = "neutral"    # raw gold direction before confidence weighting
    article_src:        str   = "headline_only"


@dataclass
class OllamaScanResult:
    scores:           List[OllamaScore] = field(default_factory=list)
    by_headline:      dict              = field(default_factory=dict)
    cant_read_titles: set               = field(default_factory=set)
    ai_eq_score:      float = 0.0
    ai_gold_score:    float = 0.0
    ai_summary:       str   = ""
    error:            str   = ""
    used:             bool  = False


# ══════════════════════════════════════════════════════════════════════════════
# PROMPT SYSTEM
# ══════════════════════════════════════════════════════════════════════════════
#
# Three prompt templates:
#   _build_tier1_prompt  — CPI, PCE, FOMC headlines (most important, most detail)
#   _build_tier2_prompt  — GDP, jobs, retail, PMI, yield, DXY, housing headlines
#   _build_system_prompt — system role, same for all calls
#
# Key improvements over v2:
#   - EQ and Gold scored SEPARATELY in JSON (gold is not always inverse to EQ)
#   - Regime passed in explicitly so model can apply regime-sensitive logic
#   - Negation rules clarified: scope to the CLAUSE containing the keyword,
#     not the whole headline
#   - Each prompt is focused on only the rules relevant to that tier
#   - num_predict raised to 512


def _build_system_prompt() -> str:
    return (
        "You are a macro financial analyst for a rules-based futures scanner. "
        "You score financial news for directional impact on NQ (Nasdaq futures), "
        "ES (S&P 500 futures), and GC (Gold futures). "
        "You apply the scoring rules exactly as given. "
        "You return ONLY a valid JSON object — no explanation, no markdown, "
        "no preamble, no trailing text. Raw JSON only."
    )


def _build_tier1_prompt(
    headline: str,
    keyword: str,
    category: str,          # "cpi" | "pce" | "fomc"
    regime: str,            # "RATE_CUT" | "HAWKISH" | "NEUTRAL"
    article_text: Optional[str]
) -> str:
    """
    Focused prompt for Tier 1 events: CPI, PCE, FOMC.
    These drive the largest score multipliers (ES x2, NQ x3).
    Gold is scored independently because it does NOT always move inverse to EQ
    (e.g. hot CPI = bearish EQ but bullish GC simultaneously).
    """

    # Category-specific rules block
    if category in ("cpi", "pce"):
        label = "CPI / Core CPI" if category == "cpi" else "PCE / Core PCE"
        rules = f"""\
EVENT TYPE: {label} — Inflation Data
Current macro regime: {regime}

SCORING RULES FOR INFLATION DATA:
==================================

EQ DIRECTION (NQ + ES):
  Actual BELOW forecast (inflation cooler than expected):
    → eq_direction: bullish
    Strong signal words: cools, slows, eases, falls, drops, below forecast,
    below expectations, cooler than expected, softer than expected, came in below,
    missed to the downside, disinflation, price pressures ease, core lower,
    better than expected on inflation

  Actual ABOVE forecast (inflation hotter than expected):
    → eq_direction: bearish
    Strong signal words: rises, accelerates, heats up, surges, jumps, climbs,
    above forecast, above expectations, hotter than expected, came in above,
    beat to the upside, sticky, persistent, stubborn, reaccelerates, price pressures build

  In line with forecast / no data:
    → eq_direction: neutral

GOLD DIRECTION (GC):
  Note: Gold does NOT simply mirror equities for inflation data.
  Hot inflation (bearish EQ) → gold_direction: bullish
    Reason: hot CPI/PCE = inflation hedge demand for gold rises
  Cool inflation (bullish EQ) → gold_direction: bearish
    Reason: cool inflation = rate cuts more likely = lower inflation hedge demand
  Neutral inflation → gold_direction: neutral

CONFIDENCE:
  high   — Actual vs forecast numbers present in headline or article
           OR confirmed strong directional language with no hedging
  medium — Clear direction but some hedging ("may signal", "suggests")
  low    — Heavy hedging: "could", "might", "if sustained", "analysts say"
  unconfirmed — No actual vs forecast data, no directional phrase found

NEGATION — scope to the clause containing the keyword, not the whole headline:
  Negation words: not, no, never, fails to, dismisses, rejects, rules out,
  pushed back, denies, unlikely, not expected, no sign of, little chance
  Example: "CPI not as hot as feared" → negation present → eq_direction: bullish
  Example: "Inflation cooling but not enough" → partial negation, direction: neutral, confidence: low
  IMPORTANT: Apply negation only to the clause it appears in.
  If two clauses have opposite signals, set direction: neutral, confidence: low."""

    else:  # fomc
        rules = f"""\
EVENT TYPE: FOMC / Federal Reserve / Powell
Current macro regime: {regime}

SCORING RULES FOR FED/FOMC HEADLINES:
=======================================

EQ DIRECTION (NQ + ES):
  Dovish language → eq_direction: bullish
    Signal words: rate cut, cuts, cutting rates, cut rates, dovish, pivot,
    pause, pausing, easing, lower rates, accommodative, signals cuts,
    opens door to cuts, paves way for cuts, below target, hints at easing,
    prepared to ease, prepared to cut, ready to cut

  Hawkish language → eq_direction: bearish
    Signal words: rate hike, hikes, hawkish, tighten, tightening, restrictive,
    higher for longer, no cuts, raises rates, signals hike, above target,
    not done hiking, more hikes needed, warns of inflation, inflation concern,
    delays cuts, cuts off the table

  Mixed or unclear → eq_direction: neutral

GOLD DIRECTION (GC):
  Dovish Fed (rate cuts more likely) → gold_direction: bearish
    Reason: dovish = lower rates = lower opportunity cost of gold = less demand
    EXCEPTION: if dovish because of recession/crisis fears → gold_direction: bullish
  Hawkish Fed (rate hikes or no cuts) → gold_direction: bullish
    Reason: hawkish = persistent inflation fears = inflation hedge demand
  Neutral → gold_direction: neutral

NEGATION — CRITICAL for Fed headlines. Scope to the specific clause:
  Negation words: not, no, never, dismisses, dismissed, rejects, rejected,
  rules out, ruled out, pushes back, pushed back, denies, denied,
  unlikely, not expected, dashes hopes, tempers, dampens, warns against,
  cautions against, no sign of, little chance, slim chance, sees no need,
  questions, doubts, not imminent, prematurely, too early

  Scoping examples:
    "Fed dismisses rate cut expectations"
      → 'dismisses' negates 'rate cut' → eq_direction: bearish (hawkish)
    "Fed rules out rate hikes but signals cuts"
      → Two clauses: 'rules out hikes' (dovish) + 'signals cuts' (dovish)
      → Net: eq_direction: bullish
    "Fed won't hike but won't cut either"
      → Two negations cancel each other → eq_direction: neutral
    "Fed not ready to cut rates yet"
      → 'not ready' negates 'cut' → eq_direction: bearish
    "Fed warns against premature easing"
      → 'warns against' negates 'easing' → eq_direction: bearish

CONFIDENCE:
  high   — Explicit statement from Fed/Powell with confirmed directional language
  medium — Clear tone but with hedging ("may", "could", "if data allows")
  low    — Speculation, analyst interpretation, "markets expect", "bets on"
  unconfirmed — Vague, no clear Fed action or stance indicated"""

    # Article section
    if article_text:
        body = article_text[:4000].strip()
        content_block = f"""
ARTICLE CONTENT (use this — it has more context than the headline):
{'─' * 50}
{body}
{'─' * 50}

Score using the article content above. The headline is a summary — the article has the detail.
If the article contradicts the headline, trust the article."""
    else:
        content_block = """
No article available. Score from the headline text only.
Lower confidence by one level from what you'd otherwise assign."""

    return f"""\
{rules}
{content_block}

HEADLINE: "{headline}"
KEYWORD THAT FLAGGED IT: {keyword}

UNABLE TO ANALYZE — set unable_to_analyze: true if:
  - Article/headline is too vague to determine any direction
  - Content is pure opinion with no macro data or Fed language
  - You genuinely cannot determine bullish vs bearish from available text

Return ONLY this JSON — no other text, no markdown:
{{
  "eq_direction": "bullish or bearish or neutral",
  "gold_direction": "bullish or bearish or neutral",
  "confidence": "high or medium or low or unconfirmed",
  "reasoning": "one sentence: what specific phrase or data drove your answer",
  "regime_note": "one phrase on how the regime affected your score, or none",
  "negation": true or false,
  "negation_word": "exact negation word/phrase if present, else empty string",
  "negation_scope": "brief note on which clause was negated, or empty string",
  "unable_to_analyze": true or false,
  "unable_reason": "reason if unable, else empty string"
}}"""


def _build_tier2_prompt(
    headline: str,
    keyword: str,
    category: str,      # "gdp" | "jobs" | "retail" | "pmi" | "housing" | "yield" | "dxy" | "gold" | "equity" | "macro"
    regime: str,
    article_text: Optional[str]
) -> str:
    """
    Focused prompt for Tier 2 events and confirmation layers.
    Only the rules relevant to the specific category are included.
    Regime context injected for regime-sensitive categories (jobs, retail).
    """

    if category == "yield":
        rules = """\
EVENT TYPE: 10-Year Treasury Yield
These are CONFIRMATION LAYER signals — they modify the main bias score.

SCORING:
  Yields RISING → eq_direction: bearish, gold_direction: bearish
    Reason: higher yields = higher discount rate = equities less attractive;
    gold loses to yield-bearing assets
    Signal words: yields rise, yields climb, yields surge, yields jump,
    10-year up, treasury selloff, bond yields rise, 10yr higher, yields spike

  Yields FALLING → eq_direction: bullish, gold_direction: bullish
    Reason: lower yields = cheaper discount rate = equities more attractive;
    gold becomes more competitive vs yield-bearing assets
    Signal words: yields fall, yields decline, yields drop, treasury rally,
    10yr lower, bond yields fall, yields tumble, yields retreat"""

    elif category == "dxy":
        rules = """\
EVENT TYPE: US Dollar Index (DXY)
These are CONFIRMATION LAYER signals — they modify the main bias score.

SCORING:
  Dollar STRENGTHENING → eq_direction: bearish, gold_direction: bearish
    Reason: strong dollar = gold more expensive globally = less demand;
    signals risk-off or hawkish expectations
    Signal words: dollar strengthens, dollar rallies, dollar gains, usd higher,
    dollar up, strong dollar, dxy rises, greenback rises, dollar index higher

  Dollar WEAKENING → eq_direction: bullish, gold_direction: bullish
    Reason: weak dollar = gold cheaper globally = more demand;
    signals risk-on or dovish expectations
    Signal words: dollar weakens, dollar falls, dollar drops, usd lower,
    weak dollar, dxy falls, greenback falls, dollar retreats"""

    elif category in ("jobs", "retail"):
        label = "Jobless Claims / Employment" if category == "jobs" else "Retail Sales / Consumer Spending"
        rules = f"""\
EVENT TYPE: {label}
Current macro regime: {regime}

CRITICAL — This category is REGIME-SENSITIVE. Apply the correct regime logic:

RATE_CUT REGIME (inflation cooling, Fed dovish):
  Weak data (miss) → eq_direction: bullish
    Reason: weak economy = Fed cuts sooner = cheap money = equities up
    Weak signal words: rises (claims), falls (retail), misses, below forecast,
    disappoints, weaker than expected, declined, soft
  Strong data (beat) → eq_direction: bearish
    Reason: strong economy = Fed holds off on cuts = equities pressured
    Strong signal words: falls (claims), beats, above forecast, better than expected,
    surged, strong, resilient

HAWKISH REGIME (inflation hot, Fed hawkish):
  Weak data (miss) → eq_direction: bearish
    Reason: weak economy under high rates = double pressure on equities
  Strong data (beat) → eq_direction: bullish
    Reason: economy resilient despite high rates = no hard landing fear

NEUTRAL REGIME:
  Strong data → eq_direction: bullish
  Weak data → eq_direction: bearish

Current regime is: {regime}

GOLD DIRECTION for {label}:
  Always opposite to eq_direction for this category.
  eq bullish → gold_direction: bearish
  eq bearish → gold_direction: bullish
  eq neutral → gold_direction: neutral"""

    elif category == "gdp":
        rules = f"""\
EVENT TYPE: GDP / Economic Growth
Current macro regime: {regime}

SCORING:
  Strong / beat forecast → eq_direction: bullish, gold_direction: bearish
    Signal words: beats, grew, expanded, above forecast, stronger than expected,
    acceleration, robust, solid, exceeded
  Weak / miss forecast → eq_direction: bearish, gold_direction: bullish
    Signal words: missed, contracted, shrank, below forecast, weaker than expected,
    recession, slowed, declined, fell short
  In line → eq_direction: neutral, gold_direction: neutral

  Regime note ({regime}):
    RATE_CUT: strong GDP may be slightly bearish EQ (delays cuts) — use medium confidence
    HAWKISH: weak GDP is clearly bearish EQ — double pressure"""

    elif category == "pmi":
        rules = """\
EVENT TYPE: PMI / ISM / Purchasing Managers Index

SCORING:
  Above 50 OR beat forecast → eq_direction: bullish, gold_direction: bearish
    Signal words: expansion, above 50, beat, rose, improved, stronger,
    manufacturing grows, services expand
  Below 50 OR miss forecast → eq_direction: bearish, gold_direction: bullish
    Signal words: contraction, below 50, missed, fell, declined, weakened,
    manufacturing contracts, services shrink
  In line with 50 or forecast → eq_direction: neutral, gold_direction: neutral"""

    elif category == "housing":
        rules = """\
EVENT TYPE: Housing Data (Starts, Sales, Permits)

SCORING:
  Strong / beat → eq_direction: bullish, gold_direction: bearish
    Signal words: beat, rose, surged, above forecast, strong, improved
  Weak / miss → eq_direction: bearish, gold_direction: bullish
    Signal words: missed, fell, declined, below forecast, weak, dropped"""

    elif category == "gold":
        rules = """\
EVENT TYPE: Gold / Precious Metals headline

SCORING — for gold-specific news:
  Gold rising / bullish gold news → gold_direction: bullish, eq_direction: neutral
    (gold movement alone doesn't directly score equities)
  Gold falling / bearish gold news → gold_direction: bearish, eq_direction: neutral
  If the gold headline is driven by a macro factor (e.g. Fed, inflation),
  score both eq and gold based on that macro factor instead."""

    else:
        # Fallback for macro / equity / futures / general category
        rules = f"""\
EVENT TYPE: General Macro / Market Headline
Current macro regime: {regime}

SCORING:
  Risk-on / bullish market tone → eq_direction: bullish, gold_direction: neutral
    Signal words: rally, surge, gains, futures rise, optimism, stocks up, risk-on
  Risk-off / bearish market tone → eq_direction: bearish, gold_direction: bullish
    Signal words: selloff, plunge, fear, crash, futures fall, risk-off, recession
  Stagflation signals → eq_direction: bearish, gold_direction: bullish
  Soft landing signals → eq_direction: bullish, gold_direction: bearish"""

    # Article section
    if article_text:
        body = article_text[:3000].strip()
        content_block = f"""
ARTICLE CONTENT:
{'─' * 50}
{body}
{'─' * 50}

Score using the article content above. If the article contradicts the headline, trust the article."""
    else:
        content_block = """
No article available. Score from the headline text only.
Lower confidence by one level from what you'd otherwise assign."""

    return f"""\
{rules}
{content_block}

HEADLINE: "{headline}"
KEYWORD THAT FLAGGED IT: {keyword}

UNABLE TO ANALYZE — set unable_to_analyze: true if:
  - Headline/article is too vague to determine direction
  - Pure opinion or commentary with no data

Return ONLY this JSON — no other text, no markdown:
{{
  "eq_direction": "bullish or bearish or neutral",
  "gold_direction": "bullish or bearish or neutral",
  "confidence": "high or medium or low or unconfirmed",
  "reasoning": "one sentence: what specific phrase or data drove your answer",
  "negation": true or false,
  "negation_word": "exact negation word/phrase if present, else empty string",
  "negation_scope": "brief note on which clause was negated, or empty string",
  "unable_to_analyze": true or false,
  "unable_reason": "reason if unable, else empty string"
}}"""


# ── Score derivation (graduated magnitude — EQ and Gold independent) ──────────

# Magnitude words — used to scale how strongly bullish/bearish a signal is.
# The AI will include these in its reasoning; we scan reasoning+headline for them.
MAGNITUDE_HIGH   = [
    "massive", "historic", "record", "unprecedented", "shock", "collapse",
    "surge", "crash", "plunge", "soar", "skyrocket", "catastrophic",
    "emergency", "crisis", "blowout", "blockbuster", "dramatic", "extreme",
    "far above", "far below", "significantly above", "significantly below",
    "well above forecast", "well below forecast", "huge miss", "huge beat",
    "beats by wide margin", "misses by wide margin",
]
MAGNITUDE_MEDIUM = [
    "beat", "miss", "above forecast", "below forecast", "stronger than expected",
    "weaker than expected", "hotter than expected", "cooler than expected",
    "above expectations", "below expectations", "outperforms", "underperforms",
    "rises", "falls", "higher", "lower", "positive", "negative",
    "came in above", "came in below",
]
MAGNITUDE_LOW    = [
    "gradual", "modest", "slight", "minor", "marginal", "mixed",
    "in line", "as expected", "roughly", "broadly", "somewhat",
    "slowly", "incrementally", "tepid", "mild",
]


def _gauge_magnitude(reasoning: str, headline: str) -> float:
    """
    Return a magnitude multiplier 0.4–1.0 based on how strong the signal is.
    1.0 = major/record-breaking signal
    0.7 = clear directional beat/miss
    0.4 = mild/gradual signal
    """
    combined = (reasoning + " " + headline).lower()
    for phrase in MAGNITUDE_HIGH:
        if phrase in combined:
            return 1.0
    for phrase in MAGNITUDE_MEDIUM:
        if phrase in combined:
            return 0.7
    for phrase in MAGNITUDE_LOW:
        if phrase in combined:
            return 0.4
    return 0.55   # default: mid-range when no magnitude signal found


def _derive_scores(eq_dir: str, gold_dir: str, confidence: str, negated: bool,
                   reasoning: str = '', headline: str = ''):
    """
    Convert eq_direction + gold_direction + confidence into numeric scores.
    EQ and Gold are scored independently — no automatic inversion.
    Magnitude is gauged from reasoning/headline text to produce graduated scores.
    Confidence weights the final result.
    Score range: -1.0 to +1.0
    """
    conf_weight = {"high": 1.0, "medium": 0.75, "low": 0.5, "unconfirmed": 0.0}.get(confidence, 0.0)
    magnitude   = _gauge_magnitude(reasoning, headline)

    def dir_to_score(d):
        return {"bullish": +1.0, "bearish": -1.0, "neutral": 0.0}.get(d, 0.0)

    eq   = dir_to_score(eq_dir)   * magnitude * conf_weight
    gold = dir_to_score(gold_dir) * magnitude * conf_weight
    return round(eq, 3), round(gold, 3)


# ── Tier classifier ───────────────────────────────────────────────────────────

TIER1_CATEGORIES = {"cpi", "pce", "fomc"}

def _get_tier(category: str) -> str:
    return "tier1" if category in TIER1_CATEGORIES else "tier2"


# ── Article fetch ─────────────────────────────────────────────────────────────

def _fetch_article(link: str, rss_body: str = "") -> tuple:
    """
    Fetch article body text. Falls back to RSS body if fetch fails.
    Returns (text_or_None, source_tag).
    source_tag: 'article' | 'rss_body' | 'paywalled' | 'blocked' | 'timeout' | 'failed' | 'no_link'
    """
    if not link:
        # No link — use RSS body if available
        if rss_body and len(rss_body) > 80:
            _sp(f"[Ollama]   ↳ No link — using RSS body ({len(rss_body)} chars)", flush=True)
            return rss_body, "rss_body"
        _sp("[Ollama]   ↳ No link, no RSS body — headline only", flush=True)
        return None, "no_link"

    try:
        from article_fetcher import fetch_article_text
        text, src = fetch_article_text(link)
        if text:
            _sp(f"[Ollama]   ↳ Article fetched ({len(text)} chars)", flush=True)
            return text, "article"
        else:
            tag = src if src in ("paywalled", "blocked", "timeout") else "failed"
            # Fall back to RSS body text before giving up
            if rss_body and len(rss_body) > 80:
                _sp(f"[Ollama]   ↳ Fetch {tag} — falling back to RSS body ({len(rss_body)} chars)", flush=True)
                return rss_body, "rss_body"
            _sp(f"[Ollama]   ↳ Fetch {tag}, no RSS body: {link[:60]}", flush=True)
            return None, tag
    except Exception as e:
        if rss_body and len(rss_body) > 80:
            _sp(f"[Ollama]   ↳ Fetch error — using RSS body. Error: {e}", flush=True)
            return rss_body, "rss_body"
        _sp(f"[Ollama]   ↳ Fetch error: {e}", flush=True)
        return None, "failed"


# ── Single headline scorer ────────────────────────────────────────────────────

def _score_one(
    model: str,
    headline_obj: dict,
    keyword: str,
    category: str,
    regime: str,
    idx: int,
    total: int
) -> OllamaScore:
    title    = headline_obj.get("title", "")
    link     = headline_obj.get("link", "")
    source   = headline_obj.get("source", "")
    rss_body = headline_obj.get("rss_body", "")
    short    = (title[:60] + "...") if len(title) > 60 else title
    tier     = _get_tier(category)

    _sp(f"[Ollama] [{idx}/{total}] [{tier.upper()}] ── {short}", flush=True)

    score = OllamaScore(
        headline = title,
        link     = link,
        source   = source,
        tier     = f"{tier}_{category}" if tier == "tier1" else "tier2",
    )

    # ── Step 1: Fetch article (with RSS body fallback) ───────────────────────
    article_text, article_src = _fetch_article(link, rss_body)
    score.article_src = article_src

    if article_src in ("paywalled", "blocked"):
        _sp(f"[Ollama]   ↳ ⚠ {article_src.upper()} — flagged for manual override", flush=True)
        score.unable_to_analyze = True
        score.unable_reason     = f"Article {article_src} — manual review required"
        score.confidence        = "unconfirmed"
        return score

    # ── Step 2: Build tier-appropriate prompt ────────────────────────────────
    if tier == "tier1":
        prompt = _build_tier1_prompt(title, keyword, category, regime, article_text)
    else:
        prompt = _build_tier2_prompt(title, keyword, category, regime, article_text)

    body = {
        "model":  model,
        "system": _build_system_prompt(),
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature":    0.0,   # fully deterministic
            "num_predict":    512,   # raised from 350 — prevents JSON truncation
            "top_p":          1.0,
            "repeat_penalty": 1.1,
        },
    }

    # ── Step 3: Call Ollama ──────────────────────────────────────────────────
    try:
        _sp("[Ollama]   ↳ Sending to model...", flush=True)
        resp = _requests.post(OLLAMA_API_URL, json=body, timeout=REQUEST_TIMEOUT)

        if resp.status_code != 200:
            raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:150]}")

        raw = resp.json().get("response", "").strip()

        # Strip markdown fences if model adds them despite instructions
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1] if len(parts) > 1 else raw
            if raw.lower().startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

        # Extract JSON object in case model adds preamble
        start = raw.find("{")
        end   = raw.rfind("}") + 1
        if start != -1 and end > start:
            raw = raw[start:end]

        # ── Step 4: Parse response ───────────────────────────────────────────
        data = json.loads(raw)

        eq_dir   = str(data.get("eq_direction",   "neutral")).lower().strip()
        gold_dir = str(data.get("gold_direction", "neutral")).lower().strip()

        # Validate directions
        valid = {"bullish", "bearish", "neutral"}
        if eq_dir   not in valid: eq_dir   = "neutral"
        if gold_dir not in valid: gold_dir = "neutral"

        score.eq_direction   = eq_dir
        score.gold_direction = gold_dir
        score.confidence     = str(data.get("confidence",       "unconfirmed")).lower().strip()
        score.reasoning      = str(data.get("reasoning",        ""))
        score.negated        = bool(data.get("negation",        False))
        score.neg_word       = str(data.get("negation_word",    ""))
        score.regime_note    = str(data.get("regime_note",      "none"))

        # negation_scope is logged but not stored — used for debugging
        neg_scope = str(data.get("negation_scope", ""))

        score.unable_to_analyze = bool(data.get("unable_to_analyze", False))
        score.unable_reason     = str(data.get("unable_reason",      ""))

        if score.confidence not in ("high", "medium", "low", "unconfirmed"):
            score.confidence = "unconfirmed"

        if score.unable_to_analyze:
            score.confidence = "unconfirmed"
            _sp(f"[Ollama]   ↳ ⚠ Unable: {score.unable_reason[:80]}", flush=True)
        else:
            neg_tag   = f" [NEGATED: '{score.neg_word}']" if score.negated else ""
            scope_tag = f" scope: '{neg_scope}'" if neg_scope else ""
            src_tag   = f" [{article_src.upper()}]" if article_src != "article" else " [ARTICLE]"
            _sp(
                f"[Ollama]   ↳ EQ:{eq_dir.upper()} GC:{gold_dir.upper()} "
                f"/ {score.confidence}{neg_tag}{scope_tag}{src_tag}",
                flush=True
            )
            _sp(f"[Ollama]   ↳ reason: {score.reasoning[:100]}", flush=True)

        # ── Step 5: Derive numeric scores ────────────────────────────────────
        score.eq_score, score.gold_score = _derive_scores(
            eq_dir, gold_dir, score.confidence, score.negated,
            reasoning=score.reasoning, headline=title)

    except json.JSONDecodeError as e:
        score.eq_direction      = "neutral"
        score.gold_direction    = "neutral"
        score.confidence        = "unconfirmed"
        score.reasoning         = f"JSON parse error: {e}"
        score.unable_to_analyze = True
        score.unable_reason     = f"Could not parse model JSON: {e}"
        _sp(f"[Ollama]   ↳ ✗ Parse error: {e}", flush=True)

    except Exception as e:
        score.eq_direction      = "neutral"
        score.gold_direction    = "neutral"
        score.confidence        = "unconfirmed"
        score.reasoning         = f"Error: {e}"
        score.unable_to_analyze = True
        score.unable_reason     = str(e)
        _sp(f"[Ollama]   ↳ ✗ Error: {e}", flush=True)

    return score


# ── Keyword map for flagging ──────────────────────────────────────────────────

MACRO_KEYWORDS = {
    # Tier 1
    "fed":               "fomc", "fomc":            "fomc",
    "powell":            "fomc", "federal reserve":  "fomc",
    "rate decision":     "fomc", "monetary policy":  "fomc",
    "interest rate":     "fomc", "central bank":     "fomc",
    "goolsbee":          "fomc", "waller":           "fomc",
    "daly":              "fomc", "kashkari":         "fomc",
    "bostic":            "fomc", "jefferson":        "fomc",
    "williams":          "fomc", "barkin":           "fomc",
    "kugler":            "fomc", "cook":             "fomc",
    "cpi":               "cpi",  "core cpi":         "cpi",
    "consumer price":    "cpi",  "inflation data":   "cpi",
    "inflation report":  "cpi",  "price index":      "cpi",
    "pce":               "pce",  "core pce":         "pce",
    "personal consumption": "pce", "pce inflation":   "pce",
    "pce data":          "pce",  "pce report":       "pce",
    "pce index":         "pce",  "pce price":        "pce",
    "pce inflation data": "pce",
    # Tier 2 / confirmation
    "rate":              "fomc", "rates":            "fomc",
    "inflation":         "cpi",  "cut":              "fomc",
    "hike":              "fomc", "hawkish":          "fomc",
    "dovish":            "fomc", "tightening":       "fomc",
    "easing":            "fomc", "yield":            "yield",
    "yields":            "yield","treasury":         "yield",
    "10-year":           "yield","10yr":             "yield",
    "10-yr":             "yield","bond yield":       "yield",
    "t-note":            "yield","t-bond":           "yield",
    "dollar":            "dxy",  "dxy":              "dxy",
    "usd":               "dxy",  "greenback":        "dxy",
    "gdp":               "gdp",  "gross domestic":   "gdp",
    "recession":         "gdp",  "growth":           "gdp",
    "jobs":              "jobs", "employment":       "jobs",
    "unemployment":      "jobs", "payrolls":         "jobs",
    "nonfarm":           "jobs", "jobless claims":   "jobs",
    "initial claims":    "jobs", "jolts":            "jobs",
    "labor market":      "jobs", "labor force":      "jobs",
    "retail sales":      "retail","consumer spending":"retail",
    "consumer confidence":"retail","consumer sentiment":"retail",
    "pmi":               "pmi",  "ism":              "pmi",
    "manufacturing":     "pmi",  "services pmi":     "pmi",
    "purchasing manager":"pmi",
    "housing":           "housing","home sales":     "housing",
    "existing home":     "housing","new home":       "housing",
    "mortgage":          "housing","home price":     "housing",
    "gold":              "gold", "futures":          "equity",
    "s&p":               "equity","nasdaq":          "equity",
    "stagflation":       "macro","soft landing":     "macro",
    "hard landing":      "macro","geopolit":         "macro",
    "tariff":            "macro","trade war":        "macro",
    "sanctions":         "macro","war":              "macro",
    # Energy / Commodities
    "oil":               "oil",  "crude":            "oil",
    "wti":               "oil",  "brent":            "oil",
    "opec":              "oil",  "energy":           "oil",
    "natural gas":       "oil",  "gasoline":         "oil",
    # Crypto
    "bitcoin":           "crypto","btc":             "crypto",
    "ethereum":          "crypto","crypto":          "crypto",
    "digital asset":     "crypto",
    # Volatility / Sentiment
    "vix":               "macro","volatility":       "macro",
    "fear":              "macro","risk off":         "macro",
    "risk-off":          "macro","risk on":          "macro",
    "risk-on":           "macro",
}


def _find_keyword(title: str) -> tuple:
    t = title.lower()
    for phrase in sorted(MACRO_KEYWORDS.keys(), key=len, reverse=True):
        if phrase in t:
            return phrase, MACRO_KEYWORDS[phrase]
    return "", ""


# ── Main scan entry point ─────────────────────────────────────────────────────

def run_ollama_scan(
    headlines: list,
    regime: str = "NEUTRAL",
    progress_callback=None,
    skip_titles: set = None,       # titles already scored this session
    cached_scores: dict = None,    # title -> OllamaScore cache
) -> OllamaScanResult:
    """
    Full scan pipeline.
    regime: pass current BiasResult regime string so model gets context.
    """
    result = OllamaScanResult()

    if not _REQUESTS_OK:
        result.error = "requests library not available"
        return result

    cfg   = _get_config()
    model = cfg["model"]

    _sp("[Ollama] ══════════════════════════════════", flush=True)
    _sp("[Ollama] Starting AI analysis pipeline...", flush=True)
    _sp(f"[Ollama] Regime context: {regime}", flush=True)

    if progress_callback:
        progress_callback(0, 0, "🦙 Ollama: Starting local AI engine...")

    # Filter to macro-relevant headlines  # (Ollama startup deferred until we know there are new headlines to score)
    flagged = []
    for h in headlines:
        phrase, category = _find_keyword(h.get("title", ""))
        if phrase:
            flagged.append((h, phrase, category))

    total = len(flagged)
    if total == 0:
        result.error = "No macro-relevant headlines found"
        _sp("[Ollama] No macro headlines to score.", flush=True)
        if _we_started_it:
            _shutdown_ollama()
        return result
    # (new_total / cached counts computed after split below)

    # Sort: Tier 1 first so highest-impact headlines run first
    tier1_flagged = [(h, p, c) for h, p, c in flagged if c in TIER1_CATEGORIES]
    tier2_flagged = [(h, p, c) for h, p, c in flagged if c not in TIER1_CATEGORIES]
    flagged = tier1_flagged + tier2_flagged

    # ── Split flagged into cached (skip) vs new (needs scoring) ──────────
    _skip  = skip_titles or set()
    _cache = cached_scores or {}
    new_flagged    = [(h, p, c) for h, p, c in flagged if h.get("title", "") not in _skip]
    cached_flagged = [(h, p, c) for h, p, c in flagged if h.get("title", "") in _skip]
    cached_injected = []
    for h, p, c in cached_flagged:
        t = h.get("title", "")
        if t in _cache:
            cached_injected.append(_cache[t])
            _sp(f"[Ollama] ↩ Reusing cached score: {t[:60]}", flush=True)

    new_total = len(new_flagged)
    skip_ct  = len(cached_flagged)
    _sp(f"[Ollama] {total} flagged — {new_total} new, {skip_ct} reusing cached score", flush=True)
    _sp(f"[Ollama] Model: {model} | Regime: {regime}", flush=True)
    _sp("[Ollama] ══════════════════════════════════", flush=True)

    if progress_callback:
        progress_callback(0, 0,
            f"🦙 Ollama ({model}): {new_total} new headlines to score ({skip_ct} cached)...")

    # ── Start Ollama only if there are new headlines to score ─────────────
    if new_total > 0:
        _, err = _start_ollama()
        if err:
            result.error = err
            _sp(f"[Ollama] ✗ Startup failed: {err}", flush=True)
            # Return with just cached scores rather than failing entirely
            result.scores      = list(cached_injected)
            result.by_headline = {s.headline: s for s in cached_injected}
            result.used        = bool(cached_injected)
            return result
        ok, pull_err = _pull_model(model, progress_callback)
        if not ok:
            result.error = pull_err
            _sp(f"[Ollama] ✗ Model pull failed: {pull_err}", flush=True)
            if _we_started_it:
                _shutdown_ollama()
            result.scores      = list(cached_injected)
            result.by_headline = {s.headline: s for s in cached_injected}
            result.used        = bool(cached_injected)
            return result
    else:
        _sp("[Ollama] All flagged headlines already cached — skipping Ollama entirely.", flush=True)
        if progress_callback:
            progress_callback(0, 0, f"🦙 Ollama: All {skip_ct} headlines cached — no new scoring needed.")

    all_scores = list(cached_injected)   # pre-fill with cached scores
    for idx, (h, phrase, category) in enumerate(new_flagged, 1):
        if _stop_event.is_set():
            _sp("[Ollama] Scan stopped by user.", flush=True)
            break

        if progress_callback:
            short = h["title"][:50] + "..." if len(h["title"]) > 50 else h["title"]
            tier_tag = "T1" if category in TIER1_CATEGORIES else "T2"
            progress_callback(idx, new_total, f"🦙 [{idx}/{new_total}][{tier_tag}] {short}")

        score = _score_one(model, h, phrase, category, regime, idx, new_total)
        all_scores.append(score)

        if score.unable_to_analyze:
            result.cant_read_titles.add(h["title"])

    _sp("[Ollama] ══════════════════════════════════", flush=True)

    if _we_started_it:
        if progress_callback:
            progress_callback(0, 0, "🦙 Ollama: Scan complete — shutting down (economy mode).")
        _shutdown_ollama()

    # ── Topic saturation amplifier ─────────────────────────────────────────
    # If multiple sources are scoring the SAME directional theme,
    # that theme likely has outsized market impact. Amplify scores
    # when 3+ headlines share the same category AND direction.
    from collections import Counter
    cat_dir_counts: Counter = Counter()
    for s in all_scores:
        if s.unable_to_analyze or s.eq_direction == 'neutral':
            continue
        # Find the category from the keyword map
        _, cat = _find_keyword(s.headline)
        if cat:
            cat_dir_counts[(cat, s.eq_direction)] += 1

    for s in all_scores:
        if s.unable_to_analyze:
            continue
        _, cat = _find_keyword(s.headline)
        if not cat:
            continue
        eq_count   = cat_dir_counts.get((cat, s.eq_direction), 0)
        # 3+ sources: 1.3x, 5+ sources: 1.5x, 8+ sources: 1.7x — capped at 1.7x
        if eq_count >= 8:
            amp = 1.7
        elif eq_count >= 5:
            amp = 1.5
        elif eq_count >= 3:
            amp = 1.3
        else:
            amp = 1.0
        if amp > 1.0:
            s.eq_score   = round(max(-1.0, min(1.0, s.eq_score   * amp)), 3)
            s.gold_score = round(max(-1.0, min(1.0, s.gold_score * amp)), 3)

    # Aggregate scores — confidence-weighted average
    result.scores      = all_scores
    result.by_headline = {s.headline: s for s in all_scores}
    result.used        = True

    CONF_W  = {"high": 3.0, "medium": 2.0, "low": 1.0, "unconfirmed": 0.0}
    total_w = w_eq = w_gold = 0.0
    for s in all_scores:
        if s.unable_to_analyze:
            continue
        w        = CONF_W.get(s.confidence, 0.0)
        total_w += w
        w_eq    += s.eq_score   * w
        w_gold  += s.gold_score * w

    if total_w > 0:
        result.ai_eq_score   = w_eq   / total_w
        result.ai_gold_score = w_gold / total_w

    # Summary — top 3 by impact
    scored = [s for s in all_scores
              if not s.unable_to_analyze
              and (abs(s.eq_score) > 0 or abs(s.gold_score) > 0)]
    top3 = sorted(scored,
                  key=lambda s: abs(s.eq_score) + abs(s.gold_score),
                  reverse=True)[:3]
    parts = []
    for s in top3:
        tags = []
        if abs(s.eq_score)   >= 0.5: tags.append(f"EQ{s.eq_score:+.0f}")
        if abs(s.gold_score) >= 0.5: tags.append(f"GC{s.gold_score:+.0f}")
        if tags:
            parts.append(f"{'/'.join(tags)}: {s.reasoning[:80]}")
    result.ai_summary = " | ".join(parts) if parts else "No strong macro signals detected"

    unable_count = len(result.cant_read_titles)
    scored_count = len(all_scores) - unable_count

    _sp(f"[Ollama] Done — EQ avg: {result.ai_eq_score:+.2f}  GC avg: {result.ai_gold_score:+.2f}", flush=True)
    _sp(f"[Ollama] {scored_count} scored | {unable_count} flagged for manual review", flush=True)

    if progress_callback:
        progress_callback(total, total,
            f"🦙 Ollama: Done — EQ {result.ai_eq_score:+.2f}  GC {result.ai_gold_score:+.2f} "
            f"| {scored_count} scored | {unable_count} need manual review")

    return result


# ── On-demand scorer (Re-analyze button in override window) ───────────────────

def score_single_headline(headline_obj: dict, regime: str = "NEUTRAL") -> OllamaScore:
    """Score one headline on demand. Starts/stops Ollama as needed."""
    cfg   = _get_config()
    model = cfg["model"]

    _, err = _start_ollama()
    if err:
        return OllamaScore(
            headline          = headline_obj.get("title", ""),
            eq_direction      = "neutral",
            gold_direction    = "neutral",
            confidence        = "unconfirmed",
            reasoning         = err,
            unable_to_analyze = True,
            unable_reason     = err,
        )

    ok, pull_err = _pull_model(model)
    if not ok:
        if _we_started_it:
            _shutdown_ollama()
        return OllamaScore(
            headline          = headline_obj.get("title", ""),
            eq_direction      = "neutral",
            gold_direction    = "neutral",
            confidence        = "unconfirmed",
            reasoning         = pull_err,
            unable_to_analyze = True,
            unable_reason     = pull_err,
        )

    phrase, category = _find_keyword(headline_obj.get("title", ""))
    score = _score_one(model, headline_obj, phrase or "macro",
                       category or "macro", regime, 1, 1)

    if _we_started_it:
        _shutdown_ollama()
    return score


# ── Blend helper ──────────────────────────────────────────────────────────────

def blend_scores(rules_score: float, ai_float_score: float, weight: float = None) -> float:
    """
    Blend rules-based score with Ollama AI score.
    Returns float with 1 decimal precision.
    Skips blending if ai_float_score is near zero to avoid diluting valid rules scores.
    """
    if weight is None:
        weight = _get_config()["blend_weight"]
    if abs(ai_float_score) < 0.05:
        return round(float(rules_score), 1)
    ai_scaled = ai_float_score * 6.0
    blended   = (float(rules_score) * (1.0 - weight)) + (ai_scaled * weight)
    return round(max(-6.0, min(6.0, blended)), 1)
