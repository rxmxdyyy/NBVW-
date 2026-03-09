"""
bias_engine.py v2.1 — Full checklist processing for NQ / ES / GC macro bias.
Rules-based only. No AI opinions. No ML.

Fixes in v2.1:
- Rate direction arrow logic corrected in _detect_regime
- Secondary scoring now applies 1.5x NQ multiplier consistently
- _fed_tone negation handling added (negated dovish = hawkish, negated hawkish = dovish)
- Regime detection arrow semantics clarified and fixed
"""

import re
from datetime import datetime, timezone
from dataclasses import dataclass, field
from news_fetcher import fetch_headlines, fetch_economic_calendar
from context_reader import analyze_headlines_for_item, analyze_with_article
from ollama_analyzer import run_ollama_scan, blend_scores, OllamaScanResult

# ===============================================================================
# Data structures
# ===============================================================================

@dataclass
class CheckItem:
    name:       str
    found:      bool  = False
    tone:       str   = ""
    note:       str   = ""
    eq_score:   int   = 0
    gold_score: int   = 0
    tier:       int   = 1
    keyword:    str   = ""
    confidence:       str = "unconfirmed"
    trigger_headline: str = ""
    trigger_phrase:   str = ""
    fetch_source:     str = ""  # article | headline | fetch_failed | no_phrase


@dataclass
class YieldLayer:
    found:       bool  = False
    direction:   str   = "\u2192"
    keyword:     str   = ""
    eq_effect:   int   = 0
    gold_effect: int   = 0
    diverges:    bool  = False


@dataclass
class DXYLayer:
    found:       bool  = False
    direction:   str   = "\u2192"
    keyword:     str   = ""
    eq_effect:   int   = 0
    gold_effect: int   = 0


@dataclass
class BiasResult:
    timestamp:    datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    headlines:    list     = field(default_factory=list)
    cal_events:   list     = field(default_factory=list)

    cpi:   CheckItem = field(default_factory=lambda: CheckItem("CPI/Core CPI", tier=1))
    pce:   CheckItem = field(default_factory=lambda: CheckItem("PCE/Core PCE", tier=1))
    fomc:  CheckItem = field(default_factory=lambda: CheckItem("FOMC/Powell/Fed", tier=1))

    rate_direction: str = "\u2192"
    rate_reason:    str = "No change signal"

    risk_found:    bool = False
    risk_on:       bool = True
    volatility:    str  = "Neutral"
    risk_confirms: bool = True

    yield_layer: YieldLayer = field(default_factory=YieldLayer)
    dxy_layer:   DXYLayer   = field(default_factory=DXYLayer)

    regime:      str  = "NEUTRAL"
    regime_note: str  = ""

    secondary: list = field(default_factory=list)

    nq_score:   float = 0.0
    es_score:   float = 0.0
    gold_score: float = 0.0

    tier1_active: bool = False

    # ── Ollama AI scoring ────────────────────────────────────────────────────
    ollama_result: object = None   # OllamaScanResult | None
    ollama_enabled: bool  = False  # True if Ollama ran successfully


# ===============================================================================
# Keyword maps
# ===============================================================================

CPI_KEYWORDS  = ["cpi", "core cpi", "consumer price index", "inflation data",
                 "inflation report", "price index", "inflation rate",
                 "inflation soar", "inflation surge", "inflation rises",
                 "inflation climbs", "inflation jumps", "inflation cools",
                 "inflation falls", "inflation drops", "inflation slows"]
PCE_KEYWORDS  = ["pce", "core pce", "personal consumption expenditure",
                 "personal spending", "pce deflator"]
FOMC_KEYWORDS = ["fomc", "powell", "federal reserve", "fed decision",
                 "fed meeting", "rate decision", "monetary policy",
                 "interest rate decision", "central bank",
                 "fed rate", "fed cuts", "fed hikes", "fed holds",
                 "rate cut", "rate hike", "rate hold", "rate pause",
                 "fed's ", "fed chair", "boe rate", "ecb rate",
                 "goolsbee", "waller", "daly", "kashkari", "barkin",
                 "bostic", "cook", "jefferson", "kugler", "williams"]

DOVISH_WORDS  = ["cut", "cuts", "cutting", "dovish", "pause", "pausing",
                 "hold", "easing", "lower rates", "rate cut", "rate cuts",
                 "accommodative", "support growth", "below target",
                 "hopeful", "expects cuts", "sees cuts", "favors cuts"]
HAWKISH_WORDS = ["hike", "hikes", "hiking", "hawkish", "tighten", "tightening",
                 "raise rates", "higher for longer", "restrictive",
                 "above target", "inflation concern", "hot inflation",
                 "stagflation", "stagflationary", "inflation risk",
                 "inflation pressure", "inflation soar"]

# Negation words — flip Fed tone when found near keyword in same headline
FED_NEGATION_WORDS = [
    "not", "no", "never", "dismisses", "dismissed", "rejects", "rejected",
    "rules out", "ruled out", "pushes back", "pushed back", "denies", "denied",
    "unlikely", "not expected", "dashes hopes", "tempers", "dampens",
    "warns against", "cautions against", "no sign of", "little chance",
    "slim chance", "not imminent", "sees no need", "questions", "doubts",
]

RISK_ON_WORDS  = ["rally", "surge", "risk on", "risk-on", "gains", "green",
                  "futures rise", "futures up", "optimism", "stocks up",
                  "equity gains", "market up"]
RISK_OFF_WORDS = ["selloff", "sell-off", "risk off", "risk-off", "decline",
                  "futures fall", "futures down", "fear", "crash", "plunge",
                  "stocks down", "equity falls"]
VOL_HIGH_WORDS = ["volatility spikes", "vix surges", "vix rises",
                  "uncertainty", "volatile markets"]
VOL_LOW_WORDS  = ["volatility falls", "vix falls", "calm markets",
                  "low volatility", "steady markets"]

YIELD_RISING_WORDS  = ["10-year rises", "10-year yield rises", "yields climb",
                        "yields rise", "treasury selloff", "treasury sell-off",
                        "yields surge", "10yr rises", "10yr yield up",
                        "yields higher", "bond yields rise", "yields spike",
                        "10-year up", "yield climbs", "yields jump"]
YIELD_FALLING_WORDS = ["10-year falls", "10-year yield falls", "yields fall",
                        "yields decline", "treasury rally", "yields drop",
                        "10yr falls", "10yr yield down", "yields lower",
                        "bond yields fall", "yields tumble", "10-year down",
                        "yield falls", "yields retreat"]

DXY_RISING_WORDS  = ["dxy rises", "dollar strengthens", "usd climbs",
                      "dollar rallies", "greenback rises", "dollar higher",
                      "usd higher", "dollar gains", "dollar up",
                      "usd strengthening", "dollar index rises",
                      "dollar index higher", "strong dollar"]
DXY_FALLING_WORDS = ["dxy falls", "dollar weakens", "usd falls",
                      "greenback falls", "dollar lower", "usd lower",
                      "dollar drops", "dollar down", "usd weakening",
                      "dollar index falls", "dollar index lower",
                      "weak dollar", "dollar retreats"]

SECONDARY_MAP = {
    "GDP":            ["gdp", "gross domestic product", "economic growth",
                       "q1 gdp", "q2 gdp", "q3 gdp", "q4 gdp"],
    "Retail Sales":   ["retail sales", "consumer spending", "retail data"],
    "Jobless Claims": ["jobless claims", "initial claims", "unemployment claims",
                       "weekly claims"],
    "Payrolls":       ["nonfarm payrolls", "non-farm payrolls", "nfp", "payrolls",
                       "jobs report", "jobs data", "employment report",
                       "unemployment rate", "jobs added", "jobs lost",
                       "job gains", "job losses", "labor market",
                       "hiring slows", "hiring falls", "jobs miss",
                       "jobs beat", "payroll"],
    "PMI/ISM":        ["pmi", "ism", "manufacturing pmi", "services pmi",
                       "purchasing managers"],
    "Housing":        ["housing starts", "existing home sales", "new home sales",
                       "home sales", "housing data", "housing market"],
    "Oil/Energy":     ["oil prices", "crude oil", "oil surge", "oil soar",
                       "oil spike", "oil rally", "oil falls", "oil drops",
                       "oil plunges", "wti", "brent crude", "energy prices",
                       "oil shock", "opec", "oil supply"],
    "Geopolitical":   ["iran war", "middle east war", "military strike",
                       "war escalat", "conflict escalat", "sanctions",
                       "geopolit", "war risk", "supply disruption"],
}

BULLISH_GROWTH = ["beat", "beats", "strong", "stronger", "above forecast",
                  "above expected", "better than expected", "surged",
                  "accelerated", "improved", "rose", "rose more",
                  "added", "gained", "unexpectedly rose", "topped",
                  "exceeded", "upside surprise", "outlier", "resilient"]
BEARISH_GROWTH = ["miss", "misses", "weak", "weaker", "below forecast",
                  "below expected", "worse than expected", "slowed",
                  "declined", "fell", "contracted", "soft",
                  "lost", "shed", "unexpectedly fell", "unexpectedly lost",
                  "unexpectedly declined", "downside surprise",
                  "sheds", "loses", "negative", "contraction",
                  "sharply lower", "sharp slide", "sharp drop"]

REGIME_SENSITIVE = {"Jobless Claims", "Retail Sales", "Payrolls"}

# Categories with fixed directional scoring (not growth-signal based)
OIL_RISING_WORDS  = ["oil surge", "oil soar", "oil spike", "oil rally", "oil climbs",
                     "oil rises", "oil jumps", "crude surges", "wti rises",
                     "energy prices rise", "oil higher", "oil up", "brent rises",
                     "oil hits", "opec cuts", "supply disruption"]
OIL_FALLING_WORDS = ["oil falls", "oil drops", "oil plunges", "oil declines",
                     "crude falls", "wti falls", "oil lower", "oil down",
                     "oil tumbles", "opec hikes", "oil weakness"]
GEO_ESCALATE_WORDS = ["war escalat", "conflict escalat", "military strike",
                      "iran attack", "middle east escalat", "iran war",
                      "broader conflict", "war spreads", "strikes iran",
                      "attack iran", "iran retaliat"]
GEO_DEESCALATE_WORDS = ["ceasefire", "peace deal", "diplomacy", "de-escalat",
                         "talks resume", "negotiations", "truce"]


# ===============================================================================
# Helpers
# ===============================================================================

def _text(h):
    return h["title"].lower()


def _match_keywords(headlines, keywords):
    for h in headlines:
        t = _text(h)
        for kw in keywords:
            if kw in t:
                return True, kw, h["title"]
    return False, "", ""


def _match_any(text, keywords):
    for kw in keywords:
        if kw in text:
            return True, kw
    return False, ""


def _parse_magnitude(val_str):
    try:
        cleaned = val_str.replace("%", "").replace("B", "").replace(",", "").strip()
        return float(cleaned)
    except (ValueError, AttributeError):
        return None


def _magnitude_score(diff):
    abs_diff = abs(diff)
    if abs_diff <= 0.1:
        return 1
    elif abs_diff <= 0.3:
        return 2
    else:
        return 3


def _actual_vs_forecast_magnitude(headlines, cal_events, keywords):
    for ev in cal_events:
        name = ev["event"].lower()
        for kw in keywords:
            if kw in name:
                a = _parse_magnitude(ev.get("actual", ""))
                f = _parse_magnitude(ev.get("forecast", ""))
                if a is not None and f is not None:
                    diff = a - f
                    mag  = _magnitude_score(diff)
                    if diff < 0:
                        return "A<F", f"Act {ev['actual']} < Fcst {ev['forecast']}", mag
                    elif diff > 0:
                        return "A>F", f"Act {ev['actual']} > Fcst {ev['forecast']}", mag
                    else:
                        return "A=F", f"Act {ev['actual']} = Fcst {ev['forecast']}", 0
    for h in headlines:
        t = _text(h)
        for kw in keywords:
            if kw in t:
                if any(w in t for w in ["below", "cool", "cooled", "eased", "miss",
                                         "lower than", "less than expected"]):
                    return "A<F", "Headline: below forecast", 1
                if any(w in t for w in ["above", "hot", "hotter", "beat",
                                         "higher than", "more than expected"]):
                    return "A>F", "Headline: above forecast", 1
    return "?", "Direction unclear", 0


def _headline_has_negation(text):
    """Return True if any Fed negation word is present in the headline text."""
    t = text.lower()
    return any(neg in t for neg in FED_NEGATION_WORDS)


def _fed_tone(headlines):
    """
    Determine Fed tone with clause-scoped negation.
    Negation is checked within ±6 words of the matched keyword only,
    not across the entire headline — fixes false flips on multi-clause headlines.
    e.g. "Fed won't hike but signals rate cuts" → dovish (not neutral)
    """
    dov_count  = 0
    hawk_count = 0
    matched_kw = ""

    for h in headlines:
        t = _text(h)
        if not any(kw in t for kw in FOMC_KEYWORDS):
            continue

        words = t.split()

        def _negation_near(kw, words, window=6):
            kw_words = kw.split()
            for i in range(len(words) - len(kw_words) + 1):
                if words[i:i+len(kw_words)] == kw_words:
                    start   = max(0, i - window)
                    end     = min(len(words), i + len(kw_words) + window)
                    context = " ".join(words[start:end])
                    if any(neg in context for neg in FED_NEGATION_WORDS):
                        return True
            return False

        for kw in DOVISH_WORDS:
            if kw in t:
                if _negation_near(kw, words):
                    hawk_count += 1
                else:
                    dov_count  += 1
                matched_kw = kw

        for kw in HAWKISH_WORDS:
            if kw in t:
                if _negation_near(kw, words):
                    dov_count  += 1
                else:
                    hawk_count += 1
                matched_kw = kw

    if dov_count > hawk_count:
        return "Dovish", matched_kw or "cut/pause"
    elif hawk_count > dov_count:
        return "Hawkish", matched_kw or "hike/tighten"
    else:
        return "Neutral", matched_kw or "\u2014"


def _risk_sentiment(headlines):
    on_count  = 0
    off_count = 0
    found     = False
    vol       = "Neutral"
    for h in headlines:
        t = _text(h)
        for kw in RISK_ON_WORDS:
            if kw in t:
                on_count += 1
                found = True
        for kw in RISK_OFF_WORDS:
            if kw in t:
                off_count += 1
                found = True
        for kw in VOL_HIGH_WORDS:
            if kw in t:
                vol = "Rising"
        for kw in VOL_LOW_WORDS:
            if kw in t:
                vol = "Falling"
    return found, on_count >= off_count, vol


def _yield_layer(headlines):
    yl = YieldLayer()
    for h in headlines:
        t = _text(h)
        hit, kw = _match_any(t, YIELD_RISING_WORDS)
        if hit:
            yl.found = True
            yl.direction = "\u2191"
            yl.keyword = kw
            yl.eq_effect = -1
            yl.gold_effect = -1
            break
        hit, kw = _match_any(t, YIELD_FALLING_WORDS)
        if hit:
            yl.found = True
            yl.direction = "\u2193"
            yl.keyword = kw
            yl.eq_effect = +1
            yl.gold_effect = +1
            break
    return yl


def _dxy_layer(headlines):
    dl = DXYLayer()
    for h in headlines:
        t = _text(h)
        hit, kw = _match_any(t, DXY_RISING_WORDS)
        if hit:
            dl.found = True
            dl.direction = "\u2191"
            dl.keyword = kw
            dl.eq_effect = -1
            dl.gold_effect = -1
            break
        hit, kw = _match_any(t, DXY_FALLING_WORDS)
        if hit:
            dl.found = True
            dl.direction = "\u2193"
            dl.keyword = kw
            dl.eq_effect = +1
            dl.gold_effect = +1
            break
    return dl


def _detect_regime(cpi, pce, fomc, rate_direction):
    """
    Detect macro regime from Tier 1 signals.

    Rate direction semantics (from _rate_expectations):
      ↑  = cuts MORE likely  (cool inflation / dovish Fed)  → RATE_CUT signal
      ↓  = cuts LESS likely  (hot inflation  / hawkish Fed) → HAWKISH signal
      →  = neutral / mixed

    CPI/PCE tone semantics:
      Bullish = cool inflation = cuts more likely = RATE_CUT
      Bearish = hot  inflation = hawkish          = HAWKISH
    """
    cut_signals  = 0
    hawk_signals = 0

    if cpi.found:
        if cpi.tone == "Bullish":    cut_signals  += 1
        elif cpi.tone == "Bearish":  hawk_signals += 1

    if pce.found:
        if pce.tone == "Bullish":    cut_signals  += 1
        elif pce.tone == "Bearish":  hawk_signals += 1

    if fomc.found:
        if fomc.tone == "Dovish":    cut_signals  += 1
        elif fomc.tone == "Hawkish": hawk_signals += 1

    # ↑ = cuts more likely (RATE_CUT) | ↓ = cuts less likely (HAWKISH)
    if rate_direction == "\u2191":   cut_signals  += 1
    elif rate_direction == "\u2193": hawk_signals += 1

    if cut_signals > hawk_signals:
        return "RATE_CUT", "Cut expectations rising \u2014 weak labor/retail = EQ bullish"
    elif hawk_signals > cut_signals:
        return "HAWKISH", "Hawkish regime \u2014 weak labor/retail = EQ bearish"
    else:
        return "NEUTRAL", "No dominant regime signal"


def _secondary_checks(headlines, cal_events, regime):
    items = []
    for name, keywords in SECONDARY_MAP.items():
        found, kw, title = _match_keywords(headlines, keywords)
        if not found:
            for ev in cal_events:
                ev_name = ev["event"].lower()
                for k in keywords:
                    if k in ev_name:
                        found = True
                        kw    = k
                        title = ev["event"]
                        break
                if found:
                    break

        item = CheckItem(name=name, tier=2, found=found, keyword=kw)

        if found:
            bull = bear = 0
            for h in headlines:
                t = _text(h)
                if any(k in t for k in keywords):
                    for w in BULLISH_GROWTH:
                        if w in t: bull += 1
                    for w in BEARISH_GROWTH:
                        if w in t: bear += 1

            growth = "Strong" if bull > bear else ("Weak" if bear > bull else "Neutral")

            if name in REGIME_SENSITIVE and regime != "NEUTRAL":
                if regime == "RATE_CUT":
                    if growth == "Weak":
                        item.tone = "Weak (Cut-Regime: EQ\u2191)"
                        item.eq_score = +1; item.gold_score = -1
                        item.note = "Weak data \u2192 cuts more likely \u2192 EQ\u2191 Gold\u2193"
                    elif growth == "Strong":
                        item.tone = "Strong (Cut-Regime: EQ\u2193)"
                        item.eq_score = -1; item.gold_score = +1
                        item.note = "Strong data \u2192 cuts less likely \u2192 EQ\u2193 Gold\u2191"
                    else:
                        item.tone = "Neutral"; item.note = "No clear signal"
                elif regime == "HAWKISH":
                    if growth == "Weak":
                        item.tone = "Weak (Hawkish-Regime: EQ\u2193)"
                        item.eq_score = -1; item.gold_score = +1
                        item.note = "Weak data in hawkish regime \u2192 EQ\u2193 Gold\u2191"
                    elif growth == "Strong":
                        item.tone = "Strong (Hawkish-Regime: EQ\u2191)"
                        item.eq_score = +1; item.gold_score = -1
                        item.note = "Strong data in hawkish regime \u2192 EQ\u2191 Gold\u2193"
                    else:
                        item.tone = "Neutral"; item.note = "No clear signal"
            else:
                if growth == "Strong":
                    item.tone = "Strong"; item.eq_score = +1; item.gold_score = -1
                    item.note = "Growth beat \u2192 EQ\u2191 Gold\u2193"
                elif growth == "Weak":
                    item.tone = "Weak"; item.eq_score = -1; item.gold_score = +1
                    item.note = "Growth miss \u2192 EQ\u2193 Gold\u2191"
                else:
                    item.tone = "Neutral"; item.note = "No clear signal"

            # ── Special scoring: Oil/Energy (rising oil = bearish EQ, bullish GC) ──
            if name == "Oil/Energy":
                oil_up = oil_dn = 0
                for h in headlines:
                    t = _text(h)
                    if any(k in t for k in keywords):
                        for w in OIL_RISING_WORDS:
                            if w in t: oil_up += 1
                        for w in OIL_FALLING_WORDS:
                            if w in t: oil_dn += 1
                if oil_up > oil_dn:
                    item.tone = "Rising"; item.eq_score = -1; item.gold_score = +1
                    item.note = "Oil rising → cost pressure → EQ↓ Gold↑"
                elif oil_dn > oil_up:
                    item.tone = "Falling"; item.eq_score = +1; item.gold_score = -1
                    item.note = "Oil falling → relief → EQ↑ Gold↓"
                else:
                    item.tone = "Mixed"; item.note = "Oil direction unclear"

            # ── Special scoring: Geopolitical (escalation = bearish EQ, bullish GC) ──
            elif name == "Geopolitical":
                geo_esc = geo_de = 0
                for h in headlines:
                    t = _text(h)
                    if any(k in t for k in keywords):
                        for w in GEO_ESCALATE_WORDS:
                            if w in t: geo_esc += 1
                        for w in GEO_DEESCALATE_WORDS:
                            if w in t: geo_de += 1
                if geo_esc > geo_de:
                    item.tone = "Escalating"; item.eq_score = -1; item.gold_score = +1
                    item.note = "Geopolitical escalation → risk-off → EQ↓ Gold↑"
                elif geo_de > geo_esc:
                    item.tone = "De-escalating"; item.eq_score = +1; item.gold_score = -1
                    item.note = "De-escalation → risk-on → EQ↑ Gold↓"
                else:
                    item.tone = "Tense"; item.note = "Geopolitical risk present but direction unclear"

        items.append(item)
    return items


def _rate_expectations(cpi, pce, fomc):
    """
    Derive rate cut expectation direction from Tier 1 items.
    Returns (arrow, reason).
      ↑ = cuts more likely  (cool inflation / dovish Fed)
      ↓ = cuts less likely  (hot inflation  / hawkish Fed)
      → = mixed or no signal
    """
    signals = []
    if cpi.found:
        if cpi.tone == "Bullish":   signals.append(+1)  # cool CPI → cuts likely
        elif cpi.tone == "Bearish": signals.append(-1)  # hot CPI  → cuts unlikely
    if pce.found:
        if pce.tone == "Bullish":   signals.append(+1)
        elif pce.tone == "Bearish": signals.append(-1)
    if fomc.found:
        if fomc.tone == "Dovish":   signals.append(+1)
        elif fomc.tone == "Hawkish": signals.append(-1)
    if not signals:
        return "\u2192", "No Tier 1 signal"
    total = sum(signals)
    if total > 0:
        return "\u2191", "Inflation cool / Dovish Fed \u2192 cuts more likely"
    elif total < 0:
        return "\u2193", "Hot inflation / Hawkish Fed \u2192 cuts less likely"
    else:
        return "\u2192", "Mixed Tier 1 signals"


def score_label(score):
    s = float(score)
    if s >= 5.0:              return "Bullish", "High"
    elif s >= 3.0:            return "Bullish", "Med"
    elif s > 0.0:             return "Bullish", "Low"
    elif s == 0.0:            return "Neutral", "—"
    elif s >= -3.0:           return "Bearish", "Low"
    elif s >= -5.0:           return "Bearish", "Med"
    else:                     return "Bearish", "High"

def run_full_bias_analysis(lookback_hours=None, progress_callback=None,
                           skip_ollama_titles=None, cached_ollama_scores=None):
    r = BiasResult()

    r.headlines  = fetch_headlines(lookback_hours=lookback_hours, progress_callback=progress_callback)
    r.cal_events = fetch_economic_calendar()

    # ── Tier 1 keyword detection (fast, no IO) ───────────────────────────────
    found_cpi,  kw_cpi,  _ = _match_keywords(r.headlines, CPI_KEYWORDS)
    found_pce,  kw_pce,  _ = _match_keywords(r.headlines, PCE_KEYWORDS)
    found_fomc, kw_fomc, _ = _match_keywords(r.headlines, FOMC_KEYWORDS)

    r.cpi.found  = found_cpi;  r.cpi.keyword  = kw_cpi
    r.pce.found  = found_pce;  r.pce.keyword  = kw_pce
    r.fomc.found = found_fomc; r.fomc.keyword = kw_fomc

    if found_cpi or found_pce or found_fomc:
        r.tier1_active = True

    # ── CPI scoring ───────────────────────────────────────────────────────────
    if found_cpi:
        direction, note, mag = _actual_vs_forecast_magnitude(r.headlines, r.cal_events, CPI_KEYWORDS)
        r.cpi.note = note
        best_h = next((h for h in r.headlines if any(k in h["title"].lower() for k in CPI_KEYWORDS)), None)
        ctx_dir, ctx_conf, ctx_reason, ctx_phrase = analyze_headlines_for_item(
            r.headlines, CPI_KEYWORDS, kw_cpi)[0:4]
        r.cpi.confidence       = ctx_conf
        r.cpi.trigger_headline = best_h["title"] if best_h else ""
        r.cpi.trigger_phrase   = ctx_phrase
        r.cpi.fetch_source     = "headline"
        if direction == "A<F" and mag > 0:
            r.cpi.tone = "Bullish"; r.cpi.eq_score = +mag; r.cpi.gold_score = -mag
        elif direction == "A>F" and mag > 0:
            r.cpi.tone = "Bearish"; r.cpi.eq_score = -mag; r.cpi.gold_score = +mag
        elif ctx_dir == "bullish" and ctx_conf != "unconfirmed":
            r.cpi.tone = "Bullish"; r.cpi.eq_score = +1; r.cpi.gold_score = -1
            r.cpi.note = ctx_reason
        elif ctx_dir == "bearish" and ctx_conf != "unconfirmed":
            r.cpi.tone = "Bearish"; r.cpi.eq_score = -1; r.cpi.gold_score = +1
            r.cpi.note = ctx_reason
        else:
            r.cpi.tone = "Neutral"
            if ctx_conf == "unconfirmed":
                r.cpi.note = "\u26a0 Context unconfirmed \u2014 review article"

    # ── PCE scoring ───────────────────────────────────────────────────────────
    if found_pce:
        direction, note, mag = _actual_vs_forecast_magnitude(r.headlines, r.cal_events, PCE_KEYWORDS)
        r.pce.note = note
        best_h = next((h for h in r.headlines if any(k in h["title"].lower() for k in PCE_KEYWORDS)), None)
        ctx_dir, ctx_conf, ctx_reason, ctx_phrase = analyze_headlines_for_item(
            r.headlines, PCE_KEYWORDS, kw_pce)[0:4]
        r.pce.confidence       = ctx_conf
        r.pce.trigger_headline = best_h["title"] if best_h else ""
        r.pce.trigger_phrase   = ctx_phrase
        r.pce.fetch_source     = "headline"
        if direction == "A<F" and mag > 0:
            r.pce.tone = "Bullish"; r.pce.eq_score = +mag; r.pce.gold_score = -mag
        elif direction == "A>F" and mag > 0:
            r.pce.tone = "Bearish"; r.pce.eq_score = -mag; r.pce.gold_score = +mag
        elif ctx_dir == "bullish" and ctx_conf != "unconfirmed":
            r.pce.tone = "Bullish"; r.pce.eq_score = +1; r.pce.gold_score = -1
            r.pce.note = ctx_reason
        elif ctx_dir == "bearish" and ctx_conf != "unconfirmed":
            r.pce.tone = "Bearish"; r.pce.eq_score = -1; r.pce.gold_score = +1
            r.pce.note = ctx_reason
        else:
            r.pce.tone = "Neutral"
            if ctx_conf == "unconfirmed":
                r.pce.note = "\u26a0 Context unconfirmed \u2014 review article"

    # ── FOMC scoring ──────────────────────────────────────────────────────────
    if found_fomc:
        tone, matched_kw = _fed_tone(r.headlines)
        best_h = next((h for h in r.headlines if any(k in h["title"].lower() for k in FOMC_KEYWORDS)), None)
        ctx_dir, ctx_conf, ctx_reason, ctx_phrase = analyze_headlines_for_item(
            r.headlines, FOMC_KEYWORDS, kw_fomc)[0:4]
        r.fomc.confidence       = ctx_conf
        r.fomc.trigger_headline = best_h["title"] if best_h else ""
        r.fomc.trigger_phrase   = ctx_phrase
        r.fomc.fetch_source     = "headline"
        r.fomc.keyword          = matched_kw
        if ctx_conf in ("high", "medium"):
            if ctx_dir == "bullish": tone = "Dovish"
            elif ctx_dir == "bearish": tone = "Hawkish"
        r.fomc.tone = tone
        if tone == "Dovish":
            r.fomc.eq_score = +1; r.fomc.gold_score = -1
            r.fomc.note = ctx_reason if ctx_conf != "unconfirmed" else f"Keyword: {matched_kw}"
        elif tone == "Hawkish":
            r.fomc.eq_score = -1; r.fomc.gold_score = +1
            r.fomc.note = ctx_reason if ctx_conf != "unconfirmed" else f"Keyword: {matched_kw}"
        else:
            r.fomc.note = "\u26a0 Context unconfirmed \u2014 review article" if ctx_conf == "unconfirmed" else f"Keyword: {matched_kw}"

    r.rate_direction, r.rate_reason = _rate_expectations(r.cpi, r.pce, r.fomc)
    r.regime, r.regime_note         = _detect_regime(r.cpi, r.pce, r.fomc, r.rate_direction)
    r.risk_found, r.risk_on, r.volatility = _risk_sentiment(r.headlines)
    r.yield_layer = _yield_layer(r.headlines)
    r.dxy_layer   = _dxy_layer(r.headlines)
    r.secondary   = _secondary_checks(r.headlines, r.cal_events, r.regime)

    es_eq   = 0.0
    nq_eq   = 0.0
    gold    = 0.0

    # ── Tier 1 scoring: ES x2, NQ x3 (x2 base * 1.5 NQ multiplier) ──────────
    for item in [r.cpi, r.pce, r.fomc]:
        if item.found:
            es_eq += item.eq_score * 2.0
            nq_eq += item.eq_score * 2.0 * 1.5
            gold  += item.gold_score * 2.0

    # ── Secondary scoring: NQ gets 1.5x multiplier (consistent with Tier 1) ──
    if not r.tier1_active:
        for item in r.secondary:
            if item.found:
                es_eq += float(item.eq_score)
                nq_eq += float(item.eq_score) * 1.5
                gold  += float(item.gold_score)

    if r.yield_layer.found:
        es_eq += r.yield_layer.eq_effect
        nq_eq += r.yield_layer.eq_effect
        gold  += r.yield_layer.gold_effect
        base_positive = (es_eq - r.yield_layer.eq_effect) > 0
        if (r.yield_layer.eq_effect < 0 and base_positive) or \
           (r.yield_layer.eq_effect > 0 and not base_positive):
            r.yield_layer.diverges = True

    if r.dxy_layer.found:
        es_eq += r.dxy_layer.eq_effect
        nq_eq += r.dxy_layer.eq_effect
        gold  += r.dxy_layer.gold_effect

    r.nq_score   = nq_eq
    r.es_score   = es_eq
    r.gold_score = gold

    # Stash pure rules-only scores so app.py can re-blend cleanly
    r._rules_nq   = nq_eq
    r._rules_es   = es_eq
    r._rules_gold = gold

    if r.risk_found:
        r.risk_confirms = (r.risk_on == (r.es_score > 0))

    # ── Ollama AI scoring — runs after rules-based engine ────────────────────
    try:
        ollama = run_ollama_scan(
            r.headlines,
            regime=r.regime,
            progress_callback=progress_callback,
            skip_titles=skip_ollama_titles or set(),
            cached_scores=cached_ollama_scores or {},
        )
        r.ollama_result = ollama

        if ollama.used and not ollama.error:
            r.ollama_enabled = True
            r.nq_score   = blend_scores(nq_eq,  ollama.ai_eq_score)
            r.es_score   = blend_scores(es_eq,  ollama.ai_eq_score)
            r.gold_score = blend_scores(gold,   ollama.ai_gold_score)
            if r.risk_found:
                r.risk_confirms = (r.risk_on == (r.es_score > 0))
        else:
            if ollama.error and progress_callback:
                progress_callback(0, 0, f"\u26a0\ufe0f Ollama skipped: {ollama.error}")
    except Exception as _ollama_err:
        if progress_callback:
            progress_callback(0, 0, f"\u26a0\ufe0f Ollama error (ignored): {_ollama_err}")

    return r
