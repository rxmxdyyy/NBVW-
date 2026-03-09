"""
context_reader.py v2.0 — Rule-based context analysis.
Works on full article text when available, headline title when not.
Returns: direction, confidence, reason, triggered_phrase
"""

import re
import os
import json
import sys

# ══════════════════════════════════════════════════════════════════════════════
# NEGATION WORDS
# Flip or nullify signal when found near a keyword or directional phrase
# ══════════════════════════════════════════════════════════════════════════════
# (Note: os and json are imported above — do not re-import below)

NEGATIONS = [
    "not", "no", "never", "neither", "nor", "without", "lack", "lacks",
    "lacking", "fails", "fail", "failed", "failure", "unlikely", "unlikely to",
    "don't", "doesn't", "didn't", "won't", "wouldn't", "can't", "cannot",
    "dismisses", "dismiss", "dismissed", "rejects", "reject", "rejected",
    "rules out", "ruled out", "pushes back", "pushed back", "denies", "denied",
    "delays", "delayed", "postpones", "postponed", "halts", "halted",
    "suspends", "suspended", "on hold", "holds off",
    "no sign of", "no signs of", "no evidence of", "little sign",
    "little chance", "slim chance", "not expected", "not anticipated",
    "not imminent", "far from", "still far",
    "dashes hopes", "tempers", "dampens", "cools hopes", "douses",
    "questions", "doubts", "skeptical", "cautious about",
    "warns against", "cautions against", "pushes back on",
    "no near-term", "no immediate", "not in the near term",
    "prematurely", "premature", "too early", "too soon",
    "sees no need", "no need to", "no reason to",
    "resists", "resisting", "resist", "opposes", "opposing",
]


# ── Negation word logger ──────────────────────────────────────────────────────
# Persists learned negation words to negation_log.json alongside the exe

def _neg_log_path():
    # Use the exe's directory for writable files (works both frozen and normal).
    # sys._MEIPASS is PyInstaller's read-only temp extraction dir — never write there.
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, "negation_log.json")

def load_learned_negations():
    """Load user-confirmed negation words from disk."""
    try:
        path = _neg_log_path()
        if os.path.exists(path):
            with open(path, "r") as f:
                data = json.load(f)
                return set(data.get("negations", []))
    except Exception:
        pass
    return set()

def save_negation_word(word):
    """Add a new negation word to the log and reload into NEGATIONS."""
    if not word or len(word.strip()) < 2:
        return
    word = word.strip().lower()
    try:
        path  = _neg_log_path()
        existing = load_learned_negations()
        existing.add(word)
        with open(path, "w") as f:
            json.dump({"negations": sorted(existing)}, f, indent=2)
        # Add to live list immediately
        if word not in NEGATIONS:
            NEGATIONS.append(word)
    except Exception:
        pass

# Load learned negations on import
_learned = load_learned_negations()
for _w in _learned:
    if _w not in NEGATIONS:
        NEGATIONS.append(_w)

# ══════════════════════════════════════════════════════════════════════════════
# UNCERTAINTY PHRASES — reduce confidence to low/medium
# ══════════════════════════════════════════════════════════════════════════════

UNCERTAINTY_PHRASES = [
    "may", "might", "could", "possibly", "potentially", "perhaps",
    "if", "should", "would", "expected to", "anticipated to",
    "projected to", "forecast to", "likely to", "appears to",
    "seems to", "suggests", "hints", "indicates", "according to",
    "sources say", "analysts say", "economists say", "traders bet",
    "markets expect", "debate", "unclear", "uncertain", "uncertainty",
    "mixed", "depends on", "contingent", "conditional", "pending",
    "questions", "concerns", "worries", "warns", "considering",
    "mulling", "weighing", "open to", "could consider",
    "would need to", "data dependent", "data-dependent",
]

# ══════════════════════════════════════════════════════════════════════════════
# CONFIRMATION PHRASES — boost confidence to high
# ══════════════════════════════════════════════════════════════════════════════

CONFIRMATION_PHRASES = [
    "confirmed", "officially", "data shows", "report shows", "report reveals",
    "numbers show", "figures show", "released today", "published today",
    "announced", "formally", "finalized", "actual data", "final reading",
    "definitive", "conclusive", "sharply", "significantly", "substantially",
    "markedly", "notably", "dramatically", "surges", "plunges", "spikes",
    "collapses", "according to the report", "the data showed",
    "the report showed", "came in at", "printed at", "registered",
    "the bureau of labor statistics", "the commerce department",
    "the labor department", "the federal reserve said", "powell said",
    "chair powell", "the fed said", "the committee said",
    "statement said", "minutes showed", "minutes revealed",
]

# ══════════════════════════════════════════════════════════════════════════════
# BULLISH PHRASES — positive for equities, scored as bullish EQ
# ══════════════════════════════════════════════════════════════════════════════

BULLISH_PHRASES = [
    # Fed / rate cut signals
    "rate cut", "rate cuts", "cutting rates", "cut rates", "cuts rates",
    "rate reduction", "lower rates", "lowering rates", "reduces rates",
    "quarter-point cut", "half-point cut", "50bp cut", "25bp cut",
    "50 basis point cut", "25 basis point cut",
    "dovish", "dovish tone", "dovish pivot", "dovish shift",
    "pivot", "pivots", "pivoting",
    "easing", "monetary easing", "policy easing", "rate easing",
    "accommodative", "accommodative policy", "looser policy",
    "supportive policy", "supportive stance",
    "pause", "pauses", "pausing", "hold steady", "holds steady",
    "keeping rates steady", "keeping rates unchanged",
    "signals cuts", "signals easing", "signals rate cuts",
    "opens door to cuts", "paves way for cuts", "paves the way",
    "cut expectations rise", "cut bets rise", "markets price in cuts",
    "odds of cut rise", "probability of cut rises", "rate cut odds increase",
    "signals rate reduction", "hints at cuts", "hints at easing",
    "prepared to cut", "ready to cut", "cut when appropriate",
    "three cuts", "two cuts", "multiple cuts", "series of cuts",
    "cut cycle", "easing cycle", "cutting cycle",
    "below target", "inflation below target", "approaching target",
    "on track to meet target", "nearing 2%", "near 2 percent",

    # Inflation cooling — bullish for equities
    "inflation cools", "inflation cooling", "inflation slows", "inflation slowing",
    "inflation eases", "inflation easing", "inflation falls", "inflation falling",
    "inflation drops", "inflation lower", "inflation declines",
    "price pressures ease", "price pressures easing", "price pressures cool",
    "price growth slows", "prices cool", "prices fall", "prices decline",
    "prices ease", "prices lower",
    "below forecast", "below expectations", "below expected", "below estimates",
    "cooler than expected", "softer than expected", "lower than expected",
    "came in below", "fell below", "missed to the downside",
    "beat on inflation", "good inflation data", "welcome inflation data",
    "core cpi falls", "core cpi lower", "core cpi declined", "core cpi eased",
    "core pce lower", "core pce falls", "core pce eased", "core pce declined",
    "disinflation", "disinflationary", "deflationary pressure",
    "price stability", "stable prices", "contained inflation",
    "inflation under control", "inflation in check",
    "shelter costs ease", "shelter inflation slows",
    "services inflation cools", "goods deflation",

    # Growth beats — bullish
    "beats expectations", "beat expectations", "better than expected",
    "above forecast", "above expected", "above estimates",
    "stronger than expected", "exceeds forecast", "exceeded forecast",
    "surpassed expectations", "blowout", "blew past",
    "stronger than forecast", "solid beat", "strong beat",
    "upside surprise", "positive surprise", "surprise to the upside",
    "robust growth", "strong growth", "accelerated growth",
    "growth accelerates", "growth picks up", "growth rebounds",
    "economy grows", "economy expands", "economy strengthens",
    "expansion", "gdp beats", "gdp grew", "gdp expanded",
    "strong jobs", "job gains", "jobs added", "payrolls beat",
    "payrolls added", "nonfarm payrolls beat",
    "unemployment falls", "unemployment drops", "unemployment rate falls",
    "unemployment rate drops", "jobless rate falls",
    "labor market strong", "labor market resilient", "labor market healthy",
    "consumer confidence rises", "consumer confidence improves",
    "confidence improves", "sentiment improves", "sentiment rises",
    "retail sales beat", "retail sales rose", "consumer spending strong",
    "consumer spending beats",

    # Market / risk positive
    "rally", "rallies", "surges", "jumps", "climbs", "gains sharply",
    "rises sharply", "futures rise", "futures up", "stocks rise",
    "market gains", "equities rise", "equities gain",
    "risk on", "risk-on", "optimism", "relief rally", "buying",
    "soft landing", "goldilocks", "no recession", "avoids recession",
    "economic resilience", "resilient economy",
    "green light", "positive signal", "bullish signal",
]

# ══════════════════════════════════════════════════════════════════════════════
# BEARISH PHRASES — negative for equities, scored as bearish EQ
# ══════════════════════════════════════════════════════════════════════════════

BEARISH_PHRASES = [
    # Fed / rate hike signals
    "rate hike", "rate hikes", "hiking rates", "hike rates", "hikes rates",
    "rate increase", "higher rates", "raising rates", "raises rates",
    "quarter-point hike", "half-point hike", "50bp hike", "25bp hike",
    "50 basis point hike", "25 basis point hike",
    "hawkish", "hawkish tone", "hawkish stance", "hawkish signal",
    "hawkish shift", "hawkish tilt",
    "tightening", "monetary tightening", "policy tightening",
    "restrictive policy", "restrictive stance", "restrictive territory",
    "higher for longer", "rates higher for longer",
    "no cuts", "no rate cuts", "cutting is off the table",
    "delays cuts", "pushes back cuts", "cuts off the table",
    "cut hopes fade", "cut bets fall", "markets price out cuts",
    "odds of cut fall", "probability of cut falls",
    "signals hike", "signals tightening", "warns of hikes",
    "open to hikes", "not done hiking", "more hikes needed",
    "further tightening", "additional tightening",
    "signals rate increase", "hints at hikes", "hints at tightening",
    "above target", "well above target", "still too high",
    "inflation still elevated", "inflation remains elevated",
    "inflation not at target",

    # Inflation hot — bearish for equities
    "inflation rises", "inflation rising", "inflation accelerates",
    "inflation heats up", "inflation surges", "inflation jumps",
    "inflation higher", "prices rise", "prices surge", "prices jump",
    "price pressures build", "price pressures rise", "price pressures mount",
    "above forecast", "above expectations", "above expected",
    "hotter than expected", "higher than expected",
    "came in above", "beat to the upside", "upside surprise on inflation",
    "core cpi rises", "core cpi higher", "core cpi accelerated",
    "core pce higher", "core pce rises", "core pce accelerated",
    "sticky inflation", "persistent inflation", "stubborn inflation",
    "inflation not cooling", "inflation reaccelerates",
    "inflation picks up", "inflation resurges",
    "shelter costs rise", "shelter inflation accelerates",
    "services inflation rises", "wage inflation",
    "broad-based inflation", "inflation broadens",

    # Growth misses / recession — bearish
    "misses expectations", "miss expectations", "worse than expected",
    "weaker than expected", "fell short", "disappoints", "disappointed",
    "disappointing", "downside surprise", "negative surprise",
    "surprise to the downside", "missed estimates",
    "weak growth", "growth slows", "growth slowing", "growth weakens",
    "growth disappoints", "economy contracts", "contraction",
    "recession", "recessionary", "recession risk", "recession fears",
    "gdp misses", "gdp fell", "gdp contracted", "gdp shrank",
    "job losses", "jobs lost", "layoffs", "layoff", "cuts jobs",
    "payrolls missed", "payrolls fell short", "weak payrolls",
    "unemployment rises", "unemployment rate rises", "unemployment climbs",
    "jobless claims rise", "claims rise", "claims jump", "claims surge",
    "labor market weakens", "labor market softens", "labor market cools",
    "consumer confidence falls", "confidence falls", "sentiment falls",
    "consumer spending weak", "retail sales miss", "retail sales fell",

    # Market / risk negative
    "selloff", "sell-off", "plunges", "tumbles", "falls sharply",
    "drops sharply", "slides", "slumps",
    "futures fall", "futures down", "stocks fall", "equities fall",
    "market falls", "market drops", "market selloff",
    "risk off", "risk-off", "fear", "panic", "crash", "correction",
    "hard landing", "downturn", "stagflation", "slowdown",
    "economic weakness", "economic deterioration",
    "growth scare", "slowdown fears",
]

# ══════════════════════════════════════════════════════════════════════════════
# SENTENCE SCORING — for full article text
# Score each sentence and pick dominant direction
# ══════════════════════════════════════════════════════════════════════════════

def _score_sentence(sentence):
    """
    Score a single sentence.
    Returns (bull_score, bear_score, best_bull_phrase, best_bear_phrase)
    Uses windowed negation (±6 words around matched keyword) instead of
    whole-sentence negation to avoid false flips on multi-clause headlines.
    """
    t     = sentence.lower()
    words = t.split()

    def _negation_near_kw(kw, words, window=6):
        """Return True if a negation word appears within `window` words of `kw`."""
        kw_words = kw.split()
        for i in range(len(words) - len(kw_words) + 1):
            if words[i:i + len(kw_words)] == kw_words:
                start   = max(0, i - window)
                end     = min(len(words), i + len(kw_words) + window)
                context = " ".join(words[start:end])
                if any(neg in context for neg in NEGATIONS):
                    return True
        return False

    bull_phrase = _find_best_phrase(t, BULLISH_PHRASES)
    bear_phrase = _find_best_phrase(t, BEARISH_PHRASES)

    bull = 1 if bull_phrase else 0
    bear = 1 if bear_phrase else 0

    # Confirmation boosts score
    if any(c in t for c in CONFIRMATION_PHRASES):
        bull = bull * 2 if bull else 0
        bear = bear * 2 if bear else 0

    # Windowed negation — only flip the direction whose keyword is actually negated
    if bull_phrase and _negation_near_kw(bull_phrase, words):
        bull, bear = 0, (bear + 1)
        bull_phrase, bear_phrase = "", bull_phrase  # the bull phrase is now bearing
    elif bear_phrase and _negation_near_kw(bear_phrase, words):
        bear, bull = 0, (bull + 1)
        bear_phrase, bull_phrase = "", bear_phrase

    return bull, bear, bull_phrase or "", bear_phrase or ""


def _is_negated_local(text):
    return any(neg in text for neg in NEGATIONS)


def _find_best_phrase(text, phrase_list):
    """Return the longest matching phrase found in text."""
    best = ""
    for phrase in phrase_list:
        if phrase in text:
            if len(phrase) > len(best):
                best = phrase
    return best


# ══════════════════════════════════════════════════════════════════════════════
# RELEVANCE — filter sentences to macro-relevant ones only
# ══════════════════════════════════════════════════════════════════════════════

RELEVANCE_KEYWORDS = [
    "fed", "federal reserve", "fomc", "powell", "rate", "rates",
    "inflation", "cpi", "pce", "price", "prices",
    "cut", "hike", "hikes", "cuts", "easing", "tightening",
    "yield", "yields", "treasury", "bond",
    "dollar", "dxy", "currency",
    "gdp", "growth", "economy", "economic",
    "jobs", "employment", "unemployment", "payrolls", "labor",
    "retail", "spending", "consumer",
    "pmi", "ism", "manufacturing", "services",
    "housing", "home sales",
    "gold", "equities", "stocks", "futures", "market",
    "recession", "expansion", "contraction",
    "monetary policy", "fiscal policy", "interest rate",
    "basis points", "bps", "percent", "%",
]

def _is_relevant(sentence):
    t = sentence.lower()
    return any(kw in t for kw in RELEVANCE_KEYWORDS)


def _extract_relevant_sentences(text):
    """Split text into sentences and return only macro-relevant ones."""
    # Split on . ! ? but keep sentence intact
    raw = re.split(r'(?<=[.!?])\s+', text)
    return [s.strip() for s in raw if len(s.strip()) > 20 and _is_relevant(s)]


# ══════════════════════════════════════════════════════════════════════════════
# MAIN ANALYSIS FUNCTIONS
# ══════════════════════════════════════════════════════════════════════════════

def analyze_article(article_text, keyword):
    """
    Analyze full article text against a matched keyword.
    Returns: (direction, confidence, reason, triggered_phrase)
    """
    sentences = _extract_relevant_sentences(article_text)

    if not sentences:
        # Fall back to treating whole text as one block
        return analyze_headline(article_text[:200], keyword)

    total_bull  = 0
    total_bear  = 0
    best_bull_p = ""
    best_bear_p = ""
    uncertain   = 0
    confirmed   = 0

    for sent in sentences:
        b, br, bp, brp = _score_sentence(sent)
        total_bull += b
        total_bear += br
        if b and len(bp) > len(best_bull_p):
            best_bull_p = bp
        if br and len(brp) > len(best_bear_p):
            best_bear_p = brp
        if any(u in sent.lower() for u in UNCERTAINTY_PHRASES):
            uncertain += 1
        if any(c in sent.lower() for c in CONFIRMATION_PHRASES):
            confirmed += 1

    # Determine direction
    if total_bull > total_bear:
        direction = "bullish"
        triggered = best_bull_p
    elif total_bear > total_bull:
        direction = "bearish"
        triggered = best_bear_p
    elif total_bull == total_bear == 0:
        return "neutral", "unconfirmed", \
               f"No directional phrases found in article (keyword: {keyword})", ""
    else:
        # Tied — neutral, low confidence
        direction = "neutral"
        triggered = best_bull_p or best_bear_p

    # Confidence based on signal strength and language
    signal_strength = abs(total_bull - total_bear)
    if signal_strength >= 3 and confirmed > uncertain:
        confidence = "high"
    elif signal_strength >= 2 or confirmed > 0:
        confidence = "medium"
    elif uncertain > confirmed * 2:
        confidence = "low"
    else:
        confidence = "medium"

    reason = f"'{triggered}' — {total_bull} bullish / {total_bear} bearish signals across {len(sentences)} relevant sentences"
    if confirmed:
        reason += f", {confirmed} confirmed"
    if uncertain:
        reason += f", {uncertain} hedged"

    return direction, confidence, reason, triggered


def analyze_headline(headline, keyword):
    """
    Analyze a headline title string (fallback when no article available).
    Returns: (direction, confidence, reason, triggered_phrase)
    Uses windowed negation scoped to the matched phrase, not the whole headline.
    """
    t     = headline.lower()
    words = t.split()

    def _negation_near_kw(kw, words, window=6):
        kw_words = kw.split()
        for i in range(len(words) - len(kw_words) + 1):
            if words[i:i + len(kw_words)] == kw_words:
                start   = max(0, i - window)
                end     = min(len(words), i + len(kw_words) + window)
                context = " ".join(words[start:end])
                if any(neg in context for neg in NEGATIONS):
                    return True
        return False

    bull_phrase = _find_best_phrase(t, BULLISH_PHRASES)
    bear_phrase = _find_best_phrase(t, BEARISH_PHRASES)
    uncertain   = any(p in t for p in UNCERTAINTY_PHRASES)
    confirmed   = any(p in t for p in CONFIRMATION_PHRASES)

    if bull_phrase and not bear_phrase:
        direction = "bullish"
        triggered = bull_phrase
    elif bear_phrase and not bull_phrase:
        direction = "bearish"
        triggered = bear_phrase
    elif bull_phrase and bear_phrase:
        # Prefer longer (more specific) phrase; break ties by position
        bull_pos = t.find(bull_phrase)
        bear_pos = t.find(bear_phrase)
        if len(bull_phrase) > len(bear_phrase):
            direction, triggered = "bullish", bull_phrase
        elif len(bear_phrase) > len(bull_phrase):
            direction, triggered = "bearish", bear_phrase
        elif bull_pos < bear_pos:
            direction, triggered = "bullish", bull_phrase
        else:
            direction, triggered = "bearish", bear_phrase
    else:
        return "neutral", "unconfirmed", \
               f"Keyword '{keyword}' matched but no directional phrase in title", ""

    # Apply windowed negation scoped to the triggered phrase only
    if _negation_near_kw(triggered, words):
        direction = "bearish" if direction == "bullish" else "bullish"
        reason    = f"Negated: '{triggered}' reversed by negation word near keyword"
        return direction, "low", reason, triggered

    # Confidence
    if confirmed and not uncertain:
        confidence = "high"
    elif uncertain and not confirmed:
        confidence = "low"
    else:
        confidence = "medium"

    reason = f"'{triggered}' detected in headline"
    if uncertain:
        reason += " (hedged)"
    if confirmed:
        reason += " (confirmed)"

    return direction, confidence, reason, triggered


def analyze_headlines_for_item(headlines, item_keywords, keyword_matched):
    """
    Run context analysis across all headlines matching an item's keywords.
    Title-only version — used for secondary checks and fallback.
    Returns best (direction, confidence, reason, headline, triggered_phrase).
    """
    priority  = {"high": 3, "medium": 2, "low": 1, "unconfirmed": 0}
    best      = None
    best_score = -1

    for h in headlines:
        t = h["title"].lower()
        for kw in item_keywords:
            if kw in t:
                direction, confidence, reason, triggered = analyze_headline(
                    h["title"], kw)
                score = priority.get(confidence, 0)
                if score > best_score:
                    best_score = score
                    best = (direction, confidence, reason, h["title"], triggered)

    if best is None:
        return ("neutral", "unconfirmed",
                f"Keyword '{keyword_matched}' matched but no context read",
                "", "")
    return best


def analyze_with_article(headline_obj, item_keywords):
    """
    Full pipeline: try to fetch article, run article analysis.
    Falls back to headline-only if fetch fails.
    Returns (direction, confidence, reason, source, triggered_phrase)
    where source is 'article' | 'headline' | 'unconfirmed'
    """
    from article_fetcher import fetch_article_text

    title   = headline_obj.get("title", "")
    link    = headline_obj.get("link", "")
    kw_hit  = ""
    for kw in item_keywords:
        if kw in title.lower():
            kw_hit = kw
            break

    # Try article fetch
    fetch_failed = False
    if link:
        article_text, fetch_source = fetch_article_text(link)
        if article_text:
            direction, confidence, reason, triggered = analyze_article(
                article_text, kw_hit)
            # Article read but no phrase matched
            if confidence == "unconfirmed":
                return direction, confidence, reason, "no_phrase", triggered
            reason = f"[Article] {reason}"
            return direction, confidence, reason, "article", triggered
        else:
            # fetch_source tells us why: timeout, paywalled, blocked, failed
            fetch_failed = True

    # Fallback to headline title
    direction, confidence, reason, triggered = analyze_headline(title, kw_hit)
    if confidence == "unconfirmed":
        # If we know why fetch failed, tag it appropriately
        src = "fetch_failed" if fetch_failed else "no_phrase"
        return direction, confidence, reason, src, triggered
    reason = f"[Title] {reason}"
    return direction, confidence, reason, "headline", triggered
