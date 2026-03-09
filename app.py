"""
Futures News Bias Scanner - Web UI (Flask) v2.0
Full feature parity with the original Tkinter/exe version.
"""

from flask import Flask, render_template, jsonify, request
import os
import sys
import io
import json
import time as _time
from datetime import datetime, timezone
from threading import Thread, Lock
from collections import deque

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from market_data import get_full_snapshot, format_snapshot_for_context, get_budget_status
    _market_data_available = True
except ImportError:
    _market_data_available = False
    def get_full_snapshot(is_manual=False): return {}
    def format_snapshot_for_context(s): return ""
    def get_budget_status(): return {}

try:
    from bias_engine import run_full_bias_analysis, score_label
except ImportError as e:
    print(f"ERROR: Could not import bias_engine: {e}")
    sys.exit(1)

app = Flask(__name__)
app.config['JSON_SORT_KEYS'] = False

# ── Global state ──────────────────────────────────────────────────────────────
current_result       = None
last_result          = None
analysis_in_progress = False
market_snapshot      = {}    # latest market data snapshot (prices, macro, technicals)
market_snapshot_lock = Lock()
auto_scan_enabled    = False
last_headlines       = set()
scan_complete_time   = None
current_scan_hours   = None
manual_overrides     = {}   # { headline_title: override_dict }
override_lock        = Lock()
result_lock          = Lock()   # guards current_result and last_result
session_score_cache  = {}   # { headline_title: OllamaScore } — persists across auto-refresh
scan_history         = []   # list of serialized result dicts, persisted to disk
prev_scan_scores     = {}   # { 'nq': float, 'es': float, 'gc': float } from last completed scan
history_lock         = Lock()
HISTORY_MAX          = 50
HISTORY_FILE         = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scan_history.json')


def _load_history():
    """Load scan history from disk on startup."""
    global scan_history
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                scan_history = data[-HISTORY_MAX:]
                print(f"[History] Loaded {len(scan_history)} scan(s) from {HISTORY_FILE}")
    except Exception as e:
        print(f"[History] Could not load history: {e}")
        scan_history = []


def _save_history():
    """Persist scan history to disk."""
    try:
        with history_lock:
            snapshot = list(scan_history)
        with open(HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[History] Could not save history: {e}")


# ── Disk headline cache ───────────────────────────────────────────────────────
# Three JSON files persisted next to app.py:
#   headline_cache.json   — { title: { ...score fields... } }
#   article_cache.json    — { url:   article_body_text }
#   scan_summary_cache.json — [ { timestamp, regime, nq, es, gc, narrative } ]
#
# All three are loaded once at startup into these in-memory dicts.
# Writes happen at the end of every scan via _flush_all_caches().
# A 7-day age check wipes stale caches automatically on startup.

APP_DIR            = os.path.dirname(os.path.abspath(__file__))
HEADLINE_CACHE_FILE = os.path.join(APP_DIR, 'headline_cache.json')
ARTICLE_CACHE_FILE  = os.path.join(APP_DIR, 'article_cache.json')
SUMMARY_CACHE_FILE  = os.path.join(APP_DIR, 'scan_summary_cache.json')
CACHE_MAX_AGE_DAYS  = 7

# In-memory mirrors of the three cache files
_headline_cache  = {}   # { title_str: { score fields } }
_article_cache   = {}   # { url_str:   body_text }
_summary_cache   = []   # [ { timestamp, narrative, nq, es, gc, ... } ]
_cache_lock      = Lock()
_cache_dirty     = False   # True when in-memory cache has unsaved changes


def _wipe_stale_caches():
    """Delete all three cache files if the headline cache is older than CACHE_MAX_AGE_DAYS."""
    try:
        if not os.path.exists(HEADLINE_CACHE_FILE):
            return
        age_days = (_time.time() - os.path.getmtime(HEADLINE_CACHE_FILE)) / 86400
        if age_days >= CACHE_MAX_AGE_DAYS:
            for f in (HEADLINE_CACHE_FILE, ARTICLE_CACHE_FILE, SUMMARY_CACHE_FILE):
                if os.path.exists(f):
                    os.remove(f)
            print(f"[Cache] Auto-wiped stale cache files (age={age_days:.1f} days)")
    except Exception as e:
        print(f"[Cache] Wipe check error: {e}")


def _load_disk_caches():
    """Load all three cache files from disk into memory. Called once on startup."""
    global _headline_cache, _article_cache, _summary_cache
    _wipe_stale_caches()
    try:
        if os.path.exists(HEADLINE_CACHE_FILE):
            with open(HEADLINE_CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                _headline_cache = data
                print(f"[Cache] Loaded {len(_headline_cache)} headline score(s) from disk")
    except Exception as e:
        print(f"[Cache] headline_cache.json load error: {e}")
        _headline_cache = {}

    try:
        if os.path.exists(ARTICLE_CACHE_FILE):
            with open(ARTICLE_CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                _article_cache = data
                print(f"[Cache] Loaded {len(_article_cache)} article body(s) from disk")
    except Exception as e:
        print(f"[Cache] article_cache.json load error: {e}")
        _article_cache = {}

    try:
        if os.path.exists(SUMMARY_CACHE_FILE):
            with open(SUMMARY_CACHE_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, list):
                _summary_cache = data[-100:]
                print(f"[Cache] Loaded {len(_summary_cache)} scan summary(s) from disk")
    except Exception as e:
        print(f"[Cache] scan_summary_cache.json load error: {e}")
        _summary_cache = []


def _flush_all_caches():
    """Write all three in-memory caches to disk. Called at end of every scan."""
    global _cache_dirty
    try:
        with _cache_lock:
            hl_snap   = dict(_headline_cache)
            art_snap  = dict(_article_cache)
            sum_snap  = list(_summary_cache)

        with open(HEADLINE_CACHE_FILE,  'w', encoding='utf-8') as f:
            json.dump(hl_snap,  f, ensure_ascii=False, indent=2)
        with open(ARTICLE_CACHE_FILE,   'w', encoding='utf-8') as f:
            json.dump(art_snap, f, ensure_ascii=False, indent=2)
        with open(SUMMARY_CACHE_FILE,   'w', encoding='utf-8') as f:
            json.dump(sum_snap, f, ensure_ascii=False, indent=2)

        _cache_dirty = False
        print(f"[Cache] Flushed to disk — "
              f"{len(hl_snap)} headlines, {len(art_snap)} articles, "
              f"{len(sum_snap)} summaries")
    except Exception as e:
        print(f"[Cache] Flush error: {e}")


def get_cached_headline_score(title: str) -> dict | None:
    """Return cached score dict for a headline title, or None if not cached."""
    with _cache_lock:
        return _headline_cache.get(title)


def _stage_headline_score(score_obj, article_text: str = ''):
    """
    Add an OllamaScore to the in-memory headline cache.
    Does NOT write to disk — call _flush_all_caches() at end of scan.
    """
    global _cache_dirty
    title = getattr(score_obj, 'headline', '')
    if not title:
        return
    entry = {
        'title':            title,
        'link':             getattr(score_obj, 'link',             ''),
        'source':           getattr(score_obj, 'source',           ''),
        'tier':             getattr(score_obj, 'tier',             'tier2'),
        'eq_direction':     getattr(score_obj, 'eq_direction',     'neutral'),
        'gold_direction':   getattr(score_obj, 'gold_direction',   'neutral'),
        'confidence':       getattr(score_obj, 'confidence',       'unconfirmed'),
        'reasoning':        getattr(score_obj, 'reasoning',        ''),
        'negated':          getattr(score_obj, 'negated',          False),
        'neg_word':         getattr(score_obj, 'neg_word',         ''),
        'regime_note':      getattr(score_obj, 'regime_note',      'none'),
        'unable_to_analyze':getattr(score_obj, 'unable_to_analyze',False),
        'unable_reason':    getattr(score_obj, 'unable_reason',    ''),
        'eq_score':         float(getattr(score_obj, 'eq_score',   0)),
        'gold_score':       float(getattr(score_obj, 'gold_score', 0)),
        'article_src':      getattr(score_obj, 'article_src',      'title'),
        'article_snippet':  article_text[:500] if article_text else '',
        'cached_at':        datetime.now(timezone.utc).isoformat(),
    }
    with _cache_lock:
        _headline_cache[title] = entry
    _cache_dirty = True


def _stage_scan_summary(result, narrative: str = ''):
    """Add a compact scan summary to the in-memory summary cache."""
    global _cache_dirty
    try:
        hours_val = getattr(result, 'hours', None)
        nq = float(getattr(result, 'nq_score', 0))
        es = float(getattr(result, 'es_score', 0))
        gc = float(getattr(result, 'gold_score', 0))
        # count flagged headlines
        o = getattr(result, 'ollama_result', None)
        scored_ct = len(getattr(o, 'scores', [])) if o else 0
        entry = {
            'timestamp':   datetime.now(timezone.utc).isoformat(),
            'hours':       hours_val if hours_val is not None else 24,
            'regime':      getattr(result, 'regime', 'NEUTRAL'),
            'rate_dir':    getattr(result, 'rate_direction', '→'),
            'nq_score':    nq,
            'es_score':    es,
            'gold_score':  gc,
            'scored_count':scored_ct,
            'narrative':   (narrative or '')[:1200],
        }
        with _cache_lock:
            _summary_cache.append(entry)
            if len(_summary_cache) > 100:
                _summary_cache[:] = _summary_cache[-100:]
        _cache_dirty = True
    except Exception as e:
        print(f"[Cache] Stage summary error: {e}")


def _rebuild_session_cache_from_disk(headlines: list) -> dict:
    """
    For a list of headline dicts, check each title against the disk headline cache.
    Returns { title: score_dict } for every headline that already has a cached score.
    This is used to pre-populate session_score_cache before Ollama is called.
    """
    hits = {}
    with _cache_lock:
        for h in headlines:
            title = h.get('title', '').strip()
            if title and title in _headline_cache:
                hits[title] = _headline_cache[title]
    return hits



def _generate_narrative(result, session_cache: dict) -> str:
    """
    Ask Ollama to write a plain-English trader-focused paragraph summarising
    what today's news means for NQ/ES/GC right now.
    """
    import requests as _req

    lines = []
    nq_dir, nq_conf = score_label(result.nq_score)
    es_dir, es_conf = score_label(result.es_score)
    gc_dir, gc_conf = score_label(result.gold_score)
    lines.append(f"Regime: {getattr(result,'regime','NEUTRAL')} | Rate: {getattr(result,'rate_direction','->')} ({getattr(result,'rate_reason','')})")
    lines.append(f"NQ: {result.nq_score:+.1f} ({nq_dir} {nq_conf})  ES: {result.es_score:+.1f} ({es_dir} {es_conf})  GC: {result.gold_score:+.1f} ({gc_dir} {gc_conf})")

    for item in [result.cpi, result.pce, result.fomc]:
        if item.found:
            lines.append(f"{item.name}: {item.tone} — {item.note[:80]}")

    for s in [x for x in getattr(result, 'secondary', []) if x.found]:
        lines.append(f"{s.name}: {s.tone} — {s.note[:60]}")

    scored = sorted(
        [s for s in session_cache.values()
         if not getattr(s, 'unable_to_analyze', False) and abs(getattr(s, 'eq_score', 0)) > 0],
        key=lambda s: abs(getattr(s, 'eq_score', 0)), reverse=True
    )
    bull_hls = [s.headline for s in scored if getattr(s, 'eq_score', 0) > 0][:4]
    bear_hls = [s.headline for s in scored if getattr(s, 'eq_score', 0) < 0][:4]
    if bull_hls:
        lines.append("Bullish headlines: " + "; ".join(bull_hls))
    if bear_hls:
        lines.append("Bearish headlines: " + "; ".join(bear_hls))

    context = "\n".join(lines)
    prompt = (
        "You are a senior futures desk analyst. Based on the macro scan data below, "
        "write a single paragraph (3-5 sentences) for a trader. Summarise what today's news "
        "means for NQ, ES, and GC right now — what are the key drivers, which way are they "
        "pushing prices, and what should a trader be watching? Be direct and specific. "
        "Do not use bullet points. Do not pad. Just the paragraph.\n\n"
        f"SCAN DATA:\n{context}"
    )

    try:
        from ollama_analyzer import _get_config
        model = _get_config()['model']
        resp = _req.post(
            "http://localhost:11434/api/generate",
            json={"model": model, "prompt": prompt, "stream": False,
                  "options": {"temperature": 0.45, "num_predict": 350, "repeat_penalty": 1.1}},
            timeout=60,
        )
        if resp.status_code == 200:
            text = resp.json().get('response', '').strip()
            if text:
                print(f"[Narrative] Generated ({len(text)} chars)")
                return text
    except Exception as e:
        print(f"[Narrative] Generation failed (non-fatal): {e}")
    return ''

# ── Ollama log capture ────────────────────────────────────────────────────────
class OllamaLogCapture:
    def __init__(self):
        self.logs = []
        self.lock = Lock()

    def write(self, msg):
        if msg and msg.strip():
            if '[Ollama]' in msg or '[Cache]' in msg or '[RSS]' in msg or '[Narrative]' in msg or '[Market]' in msg:
                with self.lock:
                    ts = datetime.now().strftime("%H:%M:%S")
                    self.logs.append(f"[{ts}] {msg.strip()}")
                    if len(self.logs) > 500:
                        self.logs = self.logs[-500:]
        sys.__stdout__.write(msg)

    def flush(self):
        pass

    def get_logs(self):
        with self.lock:
            return list(self.logs)

    def clear(self):
        with self.lock:
            self.logs = []


ollama_capture = OllamaLogCapture()


# ── Headline tracking ─────────────────────────────────────────────────────────
def has_new_headlines(result):
    global last_headlines
    cur = set(h.get('title', '') for h in getattr(result, 'headlines', []))
    if not last_headlines:
        last_headlines = cur
        return True
    new = cur - last_headlines
    last_headlines = cur
    return len(new) > 0


# ── Analysis runner ───────────────────────────────────────────────────────────
def run_analysis(hours=None, check_new_only=False):
    global current_result, last_result, analysis_in_progress
    global scan_complete_time, current_scan_hours, session_score_cache

    thread_buf = io.StringIO()

    class _ThreadLocalCapture:
        def write(self, msg):
            if msg and msg.strip():
                if '[Ollama]' in msg or '[Cache]' in msg or '[RSS]' in msg or '[Narrative]' in msg or '[Market]' in msg:
                    ts = datetime.now().strftime("%H:%M:%S")
                    with ollama_capture.lock:
                        ollama_capture.logs.append(f"[{ts}] {msg.strip()}")
                        if len(ollama_capture.logs) > 500:
                            ollama_capture.logs = ollama_capture.logs[-500:]
            sys.__stdout__.write(msg)
            thread_buf.write(msg)
        def flush(self):
            pass

    try:
        analysis_in_progress = True
        ollama_capture.clear()
        capture = _ThreadLocalCapture()
        old_stdout = sys.stdout
        sys.stdout = capture
        try:

            # ── MANUAL SCAN ──────────────────────────────────────────────────
            if not check_new_only:
                session_score_cache.clear()
                print(f"[Ollama] Manual scan — fetching headlines ({hours}h window)...")

                # Market snapshot
                if _market_data_available:
                    try:
                        snap = get_full_snapshot(is_manual=True)
                        with market_snapshot_lock:
                            market_snapshot.update(snap)
                        print(f"[Market] Snapshot fetched — prices, macro, technicals")
                    except Exception as _ms_err:
                        print(f"[Market] Snapshot error (non-fatal): {_ms_err}")

                # Step 1 — fetch all headlines via RSS
                from news_fetcher import fetch_headlines
                all_headlines = fetch_headlines(lookback_hours=hours)
                print(f"[Ollama] {len(all_headlines)} headline(s) fetched from RSS feeds")

                # Step 2 — check disk cache for already-scored headlines
                from ollama_analyzer import OllamaScore, run_ollama_scan, blend_scores
                disk_hits = _rebuild_session_cache_from_disk(all_headlines)
                disk_hit_ct = len(disk_hits)

                if disk_hit_ct:
                    print(f"[Cache] {disk_hit_ct} headline(s) found in disk cache — Ollama skipped for those")

                # Rebuild OllamaScore objects from disk cache entries and seed session cache
                for title, entry in disk_hits.items():
                    s = OllamaScore(
                        headline          = entry['title'],
                        link              = entry.get('link', ''),
                        source            = entry.get('source', ''),
                        tier              = entry.get('tier', 'tier2'),
                        direction         = entry.get('eq_direction', 'neutral'),
                        confidence        = entry.get('confidence', 'unconfirmed'),
                        reasoning         = entry.get('reasoning', ''),
                        negated           = entry.get('negated', False),
                        neg_word          = entry.get('neg_word', ''),
                        regime_note       = entry.get('regime_note', 'none'),
                        unable_to_analyze = entry.get('unable_to_analyze', False),
                        unable_reason     = entry.get('unable_reason', ''),
                        eq_score          = float(entry.get('eq_score', 0)),
                        gold_score        = float(entry.get('gold_score', 0)),
                        eq_direction      = entry.get('eq_direction', 'neutral'),
                        gold_direction    = entry.get('gold_direction', 'neutral'),
                        article_src       = 'disk_cache',
                    )
                    session_score_cache[title] = s

                # Step 3 — identify truly new headlines (not in disk cache)
                new_headlines = [h for h in all_headlines
                                 if h.get('title', '').strip() not in session_score_cache]
                cached_count  = len(all_headlines) - len(new_headlines)
                print(f"[Ollama] {len(new_headlines)} headline(s) are new — sending to Ollama...")
                print(f"[Cache] {cached_count} headline(s) will be loaded from disk cache (Ollama skipped for those)")

                # Step 4 — run rules engine AND Ollama in one call.
                # Pass the full session_score_cache as cached_scores AND the set of
                # already-cached titles as skip_titles so bias_engine's internal
                # run_ollama_scan call skips every headline we already have a score for.
                # This is the single source of truth for Ollama — no second call needed.
                result = run_full_bias_analysis(
                    hours,
                    skip_ollama_titles=set(session_score_cache.keys()),
                    cached_ollama_scores=dict(session_score_cache),
                )
                result.hours = hours

                # Step 5 — stage any newly-scored headlines (those not in disk cache)
                #           to the disk cache and update the session cache.
                o = getattr(result, 'ollama_result', None)
                if o and getattr(o, 'by_headline', None):
                    for title, s in o.by_headline.items():
                        # Only stage headlines that are genuinely new (not from disk cache)
                        if title not in disk_hits:
                            h_obj = next((h for h in new_headlines
                                          if h.get('title', '') == title), None)
                            art_snip = h_obj.get('rss_body', '') if h_obj else ''
                            _stage_headline_score(s, article_text=art_snip)
                        session_score_cache[title] = s
                    new_scored = sum(1 for t in o.by_headline if t not in disk_hits)
                    print(f"[Cache] {new_scored} new score(s) staged for disk")

                # Step 6 — merge disk-cached scores into ollama_result for UI display
                #           (bias_engine may not have them if they weren't in new_headlines)
                if o and disk_hits:
                    existing = {x.headline for x in getattr(o, 'scores', [])}
                    for title, s in session_score_cache.items():
                        if title in disk_hits and title not in existing:
                            o.scores.append(s)
                            o.by_headline[title] = s

                # Step 7 — recalculate blended AI averages across ALL session scores
                # Use pure rules scores from bias_engine to avoid double-blending
                rn = getattr(result, '_rules_nq',   result.nq_score)
                re_s = getattr(result, '_rules_es',   result.es_score)
                rg = getattr(result, '_rules_gold', result.gold_score)
                if o and session_score_cache:
                    cw = {'high': 3.0, 'medium': 2.0, 'low': 1.0, 'unconfirmed': 0.0}
                    tw = weq = wgold = 0.0
                    for sc in session_score_cache.values():
                        if getattr(sc, 'unable_to_analyze', False):
                            continue
                        ww     = cw.get(getattr(sc, 'confidence', 'unconfirmed'), 0.0)
                        tw    += ww
                        weq   += float(getattr(sc, 'eq_score',   0)) * ww
                        wgold += float(getattr(sc, 'gold_score', 0)) * ww
                    if tw > 0:
                        o.ai_eq_score   = weq   / tw
                        o.ai_gold_score = wgold / tw
                        # Blend against pure RULES scores (not already-blended score)
                        result.nq_score   = blend_scores(rn,   o.ai_eq_score)
                        result.es_score   = blend_scores(re_s, o.ai_eq_score)
                        result.gold_score = blend_scores(rg,   o.ai_gold_score)
                # _rules_nq/es/gold already set correctly by bias_engine

                with result_lock:
                    current_result = result
                    last_result    = result
                current_scan_hours = hours

                # Generate plain-English narrative via Ollama
                narrative = _generate_narrative(result, session_score_cache)
                o = getattr(result, 'ollama_result', None)
                if o and narrative:
                    o.ai_summary = narrative

                # Store previous scan scores for delta display
                global prev_scan_scores
                if scan_history:
                    last_snap = scan_history[-1] if scan_history else {}
                    prev_scan_scores = {
                        'nq': float(last_snap.get('nq_score', 0)),
                        'es': float(last_snap.get('es_score', 0)),
                        'gc': float(last_snap.get('gold_score', 0)),
                    }
                else:
                    prev_scan_scores = {}

                # Save to history
                snap = serialize_result(result)
                if snap:
                    with history_lock:
                        scan_history.append(snap)
                        if len(scan_history) > HISTORY_MAX:
                            scan_history[:] = scan_history[-HISTORY_MAX:]
                    _save_history()

                # Save summary and flush all caches to disk
                _stage_scan_summary(result, narrative=narrative)
                _flush_all_caches()

                total = len(session_score_cache)
                print(f"[Ollama] Manual scan complete — {total} total scored "
                      f"({disk_hit_ct} from disk cache, "
                      f"{len(new_headlines)} new via Ollama).")

            # ── AUTO-SCAN ────────────────────────────────────────────────────
            else:
                with result_lock:
                    base = current_result

                if base is None:
                    print("[Ollama] Auto-scan skipped — no manual scan base yet.")
                else:
                    from news_fetcher import fetch_headlines
                    from ollama_analyzer import OllamaScore, run_ollama_scan, blend_scores

                    if _market_data_available:
                        try:
                            snap = get_full_snapshot(is_manual=False)
                            with market_snapshot_lock:
                                market_snapshot.update(snap)
                        except Exception:
                            pass

                    # Fetch fresh headlines
                    fresh_headlines = fetch_headlines(lookback_hours=hours)

                    # Check BOTH session cache AND disk cache for known titles
                    known_titles = set(session_score_cache.keys())

                    # For any headline not in session cache, check disk cache
                    disk_hits_auto = _rebuild_session_cache_from_disk(
                        [h for h in fresh_headlines
                         if h.get('title', '').strip() not in known_titles]
                    )
                    if disk_hits_auto:
                        print(f"[Cache] {len(disk_hits_auto)} headline(s) loaded from disk cache")
                        for title, entry in disk_hits_auto.items():
                            s = OllamaScore(
                                headline          = entry['title'],
                                link              = entry.get('link', ''),
                                source            = entry.get('source', ''),
                                tier              = entry.get('tier', 'tier2'),
                                direction         = entry.get('eq_direction', 'neutral'),
                                confidence        = entry.get('confidence', 'unconfirmed'),
                                reasoning         = entry.get('reasoning', ''),
                                negated           = entry.get('negated', False),
                                neg_word          = entry.get('neg_word', ''),
                                regime_note       = entry.get('regime_note', 'none'),
                                unable_to_analyze = entry.get('unable_to_analyze', False),
                                unable_reason     = entry.get('unable_reason', ''),
                                eq_score          = float(entry.get('eq_score', 0)),
                                gold_score        = float(entry.get('gold_score', 0)),
                                eq_direction      = entry.get('eq_direction', 'neutral'),
                                gold_direction    = entry.get('gold_direction', 'neutral'),
                                article_src       = 'disk_cache',
                            )
                            session_score_cache[title] = s
                        known_titles = set(session_score_cache.keys())

                    # Only truly new headlines get sent to Ollama
                    new_headlines = [h for h in fresh_headlines
                                     if h.get('title', '').strip() not in known_titles]

                    cached_ct = len(session_score_cache)
                    print(f"[Ollama] Auto-scan — {len(fresh_headlines)} fetched, "
                          f"{cached_ct} cached, {len(new_headlines)} new...")

                    if not new_headlines:
                        print("[Ollama] No new headlines — score unchanged.")
                        _flush_all_caches()
                    else:
                        print(f"[Ollama] Scoring {len(new_headlines)} new headline(s)...")
                        new_scan = run_ollama_scan(
                            new_headlines,
                            regime=base.regime,
                            skip_titles=set(),
                            cached_scores={},
                        )

                        if new_scan and getattr(new_scan, 'by_headline', None):
                            session_score_cache.update(new_scan.by_headline)
                            for title, s in new_scan.by_headline.items():
                                h_obj = next((h for h in new_headlines
                                              if h.get('title', '') == title), None)
                                art_snip = h_obj.get('rss_body', '') if h_obj else ''
                                _stage_headline_score(s, article_text=art_snip)

                        # Recalculate AI averages across full session cache
                        cw = {'high': 3.0, 'medium': 2.0, 'low': 1.0, 'unconfirmed': 0.0}
                        tw = weq = wgold = 0.0
                        for sc in session_score_cache.values():
                            if getattr(sc, 'unable_to_analyze', False):
                                continue
                            ww     = cw.get(getattr(sc, 'confidence', 'unconfirmed'), 0.0)
                            tw    += ww
                            weq   += float(getattr(sc, 'eq_score',   0)) * ww
                            wgold += float(getattr(sc, 'gold_score', 0)) * ww

                        ai_eq   = (weq   / tw) if tw > 0 else 0.0
                        ai_gold = (wgold / tw) if tw > 0 else 0.0

                        # Re-blend against frozen rules scores
                        rn = getattr(base, '_rules_nq',   base.nq_score)
                        re = getattr(base, '_rules_es',   base.es_score)
                        rg = getattr(base, '_rules_gold', base.gold_score)

                        with result_lock:
                            current_result.nq_score   = blend_scores(rn, ai_eq)
                            current_result.es_score   = blend_scores(re, ai_eq)
                            current_result.gold_score = blend_scores(rg, ai_gold)

                            o = getattr(current_result, 'ollama_result', None)
                            if o:
                                o.ai_eq_score   = ai_eq
                                o.ai_gold_score = ai_gold
                                existing_titles = {x.headline for x in o.scores}
                                if new_scan and new_scan.by_headline:
                                    for s in new_scan.by_headline.values():
                                        if s.headline not in existing_titles:
                                            o.scores.append(s)
                                            o.by_headline[s.headline] = s

                            current_result.headlines  = fresh_headlines
                            current_result.timestamp  = datetime.now(timezone.utc)

                        new_ct = len(new_scan.by_headline) if (new_scan and new_scan.by_headline) else 0
                        print(f"[Ollama] Auto-scan complete — {new_ct} new scored, "
                              f"{len(session_score_cache)} total. "
                              f"EQ avg: {ai_eq:+.2f}, GC avg: {ai_gold:+.2f}")
                        _flush_all_caches()

        finally:
            sys.stdout = old_stdout
    except Exception as e:
        sys.stdout = sys.__stdout__
        import traceback
        print(f"[Ollama] Analysis error: {e}")
        print(traceback.format_exc())
    finally:
        analysis_in_progress = False
        scan_complete_time = _time.time()

# ── Serialization ─────────────────────────────────────────────────────────────
def _item(item):
    if not item:
        return None
    return {
        'name':             item.name,
        'found':            item.found,
        'tone':             getattr(item, 'tone', ''),
        'note':             getattr(item, 'note', ''),
        'eq_score':         getattr(item, 'eq_score', 0),
        'gold_score':       getattr(item, 'gold_score', 0),
        'tier':             getattr(item, 'tier', 1),
        'keyword':          getattr(item, 'keyword', ''),
        'confidence':       getattr(item, 'confidence', 'unconfirmed'),
        'trigger_headline': getattr(item, 'trigger_headline', ''),
        'trigger_phrase':   getattr(item, 'trigger_phrase', ''),
        'fetch_source':     getattr(item, 'fetch_source', ''),
    }


def _ollama(result):
    o = getattr(result, 'ollama_result', None)
    if not o:
        return None
    scores_out = []
    for s in getattr(o, 'scores', []):
        scores_out.append({
            'headline':          s.headline,
            'link':              s.link,
            'source':            s.source,
            'tier':              s.tier,
            'eq_direction':      s.eq_direction,
            'gold_direction':    s.gold_direction,
            'confidence':        s.confidence,
            'reasoning':         s.reasoning,
            'negated':           s.negated,
            'neg_word':          s.neg_word,
            'regime_note':       s.regime_note,
            'unable_to_analyze': s.unable_to_analyze,
            'unable_reason':     s.unable_reason,
            'eq_score':          float(s.eq_score),
            'gold_score':        float(s.gold_score),
            'article_src':       s.article_src,
        })
    rss_ct    = sum(1 for s in getattr(o, 'scores', []) if getattr(s, 'article_src', '') == 'rss_body')
    unable_ct = sum(1 for s in getattr(o, 'scores', []) if s.unable_to_analyze)
    return {
        'enabled':       getattr(result, 'ollama_enabled', False),
        'error':         getattr(o, 'error', ''),
        'ai_eq_score':   float(getattr(o, 'ai_eq_score', 0)),
        'ai_gold_score': float(getattr(o, 'ai_gold_score', 0)),
        'ai_summary':    getattr(o, 'ai_summary', ''),
        'scored_count':  len(scores_out) - unable_ct,
        'unable_count':  unable_ct,
        'rss_count':     rss_ct,
        'total_count':   len(scores_out),
        'scores':        scores_out,
    }


def serialize_result(result):
    if not result:
        return {}
    try:
        nq_dir, nq_conf = score_label(result.nq_score)
        es_dir, es_conf = score_label(result.es_score)
        gc_dir, gc_conf = score_label(result.gold_score)

        headlines_out = []
        for h in (result.headlines[:200] if hasattr(result, 'headlines') else []):
            pub = h.get('published')
            headlines_out.append({
                'title':     h.get('title', ''),
                'source':    h.get('source', ''),
                'link':      h.get('link', ''),
                'rss_body':  (h.get('rss_body', '') or '')[:300],
                'published': pub.isoformat() if hasattr(pub, 'isoformat') else str(pub) if pub else '',
            })

        tier1_items = [result.cpi, result.pce, result.fomc]
        nq_t1 = sum(round(i.eq_score * 2 * 1.5) for i in tier1_items if i.found)
        es_t1 = sum(i.eq_score * 2              for i in tier1_items if i.found)
        gc_t1 = sum(i.gold_score * 2            for i in tier1_items if i.found)

        return {
            'nq_score':    float(result.nq_score),
            'es_score':    float(result.es_score),
            'gold_score':  float(result.gold_score),
            'nq_dir': nq_dir, 'nq_conf': nq_conf,
            'es_dir': es_dir, 'es_conf': es_conf,
            'gc_dir': gc_dir, 'gc_conf': gc_conf,
            'timestamp':   result.timestamp.isoformat(),
            'hours':       getattr(result, 'hours', None),
            'cpi':         _item(result.cpi),
            'pce':         _item(result.pce),
            'fomc':        _item(result.fomc),
            'tier1_active': result.tier1_active,
            'rate_direction': result.rate_direction,
            'rate_reason':    result.rate_reason,
            'rate_found':     result.rate_direction != '\u2192',
            'regime':      result.regime,
            'regime_note': result.regime_note,
            'risk_found':    result.risk_found,
            'risk_on':       result.risk_on,
            'risk_confirms': result.risk_confirms,
            'volatility':    result.volatility,
            'yield_layer': {
                'found':       result.yield_layer.found,
                'direction':   result.yield_layer.direction,
                'keyword':     result.yield_layer.keyword,
                'eq_effect':   result.yield_layer.eq_effect,
                'gold_effect': result.yield_layer.gold_effect,
                'diverges':    result.yield_layer.diverges,
            },
            'dxy_layer': {
                'found':       result.dxy_layer.found,
                'direction':   result.dxy_layer.direction,
                'keyword':     result.dxy_layer.keyword,
                'eq_effect':   result.dxy_layer.eq_effect,
                'gold_effect': result.dxy_layer.gold_effect,
            },
            'secondary': [_item(s) for s in getattr(result, 'secondary', [])],
            'ollama':    _ollama(result),
            'score_math': {
                'nq_raw': float(result.nq_score), 'nq_t1': nq_t1,
                'es_raw': float(result.es_score), 'es_t1': es_t1,
                'gc_raw': float(result.gold_score), 'gc_t1': gc_t1,
            },
            'cal_events': list(result.cal_events[:20]) if hasattr(result, 'cal_events') else [],
            'headlines':  headlines_out,
            'prev_scores': dict(prev_scan_scores),
        }
    except Exception as e:
        import traceback
        print(f"serialize_result error: {e}\n{traceback.format_exc()}")
        return {}


# ── Routes ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/analysis', methods=['POST'])
def get_analysis():
    global current_result, analysis_in_progress, current_scan_hours
    data      = request.json or {}
    hours     = data.get('hours')
    check_new = data.get('check_new_only', False)

    if analysis_in_progress:
        payload = {'status': 'processing'}
        with result_lock:
            if current_result:
                payload['data'] = serialize_result(current_result)
        return jsonify(payload)

    with result_lock:
        has_res = current_result is not None
        hours_match = (hours == current_scan_hours)

    if not has_res or (not check_new and not hours_match):
        Thread(target=run_analysis, args=(hours, False), daemon=True).start()
        return jsonify({'status': 'started'})

    if check_new:
        Thread(target=run_analysis, args=(hours, True), daemon=True).start()
        payload = {'status': 'started'}
        with result_lock:
            if current_result:
                payload['data'] = serialize_result(current_result)
        return jsonify(payload)

    with result_lock:
        data_out = serialize_result(current_result)
    return jsonify({'status': 'ready', 'data': data_out})


@app.route('/api/analysis/status')
def analysis_status():
    secs = int(_time.time() - scan_complete_time) if scan_complete_time else None
    with result_lock:
        has_res = current_result is not None
        data    = serialize_result(current_result) if current_result else None
    return jsonify({
        'in_progress':         analysis_in_progress,
        'has_result':          has_res,
        'data':                data,
        'secs_since_complete': secs,
    })


@app.route('/api/console')
def get_console():
    return jsonify({'logs': ollama_capture.get_logs()})


@app.route('/api/history')
def get_history():
    """Return persisted manual scan history, newest first."""
    with history_lock:
        data = list(reversed(scan_history))
    return jsonify({'history': data})


@app.route('/api/auto-scan', methods=['POST'])
def toggle_auto_scan():
    global auto_scan_enabled
    auto_scan_enabled = (request.json or {}).get('enabled', False)
    return jsonify({'auto_scan_enabled': auto_scan_enabled})


@app.route('/api/override/get', methods=['POST'])
def override_get():
    title = (request.json or {}).get('title', '')
    if not title:
        return jsonify({'error': 'no title'}), 400
    with override_lock:
        if title in manual_overrides:
            return jsonify({'status': 'ok', 'source': 'manual', 'score': manual_overrides[title]})
    if current_result:
        o = getattr(current_result, 'ollama_result', None)
        if o:
            s = o.by_headline.get(title)
            if s:
                return jsonify({'status': 'ok', 'source': 'ollama', 'score': {
                    'eq_direction':      s.eq_direction,
                    'gold_direction':    s.gold_direction,
                    'confidence':        s.confidence,
                    'reasoning':         s.reasoning,
                    'negated':           s.negated,
                    'neg_word':          s.neg_word,
                    'regime_note':       s.regime_note,
                    'unable_to_analyze': s.unable_to_analyze,
                    'unable_reason':     s.unable_reason,
                    'eq_score':          float(s.eq_score),
                    'gold_score':        float(s.gold_score),
                    'article_src':       s.article_src,
                    'tier':              s.tier,
                }})
    return jsonify({'status': 'not_found'})


@app.route('/api/override/apply', methods=['POST'])
def override_apply():
    global current_result
    data       = request.json or {}
    title      = data.get('title', '')
    if not title or not current_result:
        return jsonify({'error': 'missing title or no result'}), 400

    direction   = data.get('direction', 'neutral').lower()
    confidence  = data.get('confidence', 'low').lower()
    reasoning   = data.get('reasoning', '')
    negated     = bool(data.get('negated', False))
    neg_word    = data.get('neg_word', '')
    regime_note = data.get('regime_note', 'none')

    wmap = {'high': 1.0, 'medium': 0.75, 'low': 0.5, 'unconfirmed': 0.0}
    dmap = {'bullish': 1.0, 'bearish': -1.0, 'neutral': 0.0}
    w    = wmap.get(confidence, 0.5)
    eq   = dmap.get(direction, 0.0) * w
    gold = -eq

    ov = {
        'eq_direction':   direction,
        'gold_direction': 'bearish' if direction == 'bullish' else ('bullish' if direction == 'bearish' else 'neutral'),
        'confidence':     confidence,
        'reasoning':      reasoning,
        'negated':        negated,
        'neg_word':       neg_word,
        'regime_note':    regime_note,
        'eq_score':       eq,
        'gold_score':     gold,
        'source':         'manual_override',
    }
    with override_lock:
        manual_overrides[title] = ov

    o = getattr(current_result, 'ollama_result', None)
    if o and title in o.by_headline:
        s = o.by_headline[title]
        s.eq_direction = direction
        s.gold_direction = ov['gold_direction']
        s.confidence = confidence
        s.reasoning = reasoning
        s.negated = negated
        s.neg_word = neg_word
        s.regime_note = regime_note
        s.unable_to_analyze = False
        s.unable_reason = ''
        s.eq_score = eq
        s.gold_score = gold

        # Recalculate Ollama averages
        cw = {'high': 3.0, 'medium': 2.0, 'low': 1.0, 'unconfirmed': 0.0}
        tw = weq = wgold = 0.0
        for sc in o.scores:
            if sc.unable_to_analyze:
                continue
            ww = cw.get(sc.confidence, 0.0)
            tw += ww; weq += sc.eq_score * ww; wgold += sc.gold_score * ww
        if tw > 0:
            o.ai_eq_score = weq / tw
            o.ai_gold_score = wgold / tw

        try:
            from ollama_analyzer import blend_scores
            rn = getattr(current_result, '_rules_nq',   current_result.nq_score)
            re = getattr(current_result, '_rules_es',   current_result.es_score)
            rg = getattr(current_result, '_rules_gold', current_result.gold_score)
            current_result.nq_score   = blend_scores(rn, o.ai_eq_score)
            current_result.es_score   = blend_scores(re, o.ai_eq_score)
            current_result.gold_score = blend_scores(rg, o.ai_gold_score)
        except Exception:
            pass

    with result_lock:
        data_out = serialize_result(current_result)
    return jsonify({'status': 'ok', 'data': data_out})


@app.route('/api/override/reanalyze', methods=['POST'])
def override_reanalyze():
    title = (request.json or {}).get('title', '')
    if not title or not current_result:
        return jsonify({'error': 'missing title or no result'}), 400
    h_obj = next((h for h in current_result.headlines if h.get('title', '') == title), None)
    if not h_obj:
        return jsonify({'error': 'headline not found'}), 404
    try:
        from ollama_analyzer import score_single_headline
        s = score_single_headline(h_obj, regime=getattr(current_result, 'regime', 'NEUTRAL'))
        return jsonify({'status': 'ok', 'score': {
            'eq_direction':      s.eq_direction,
            'gold_direction':    s.gold_direction,
            'confidence':        s.confidence,
            'reasoning':         s.reasoning,
            'negated':           s.negated,
            'neg_word':          s.neg_word,
            'regime_note':       s.regime_note,
            'unable_to_analyze': s.unable_to_analyze,
            'unable_reason':     s.unable_reason,
            'eq_score':          float(s.eq_score),
            'gold_score':        float(s.gold_score),
            'article_src':       s.article_src,
        }})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


CHAT_MODEL = "0xroyce/plutus"   # Finance-specialized Llama 3.1 8B — change if needed

TRADING_SYSTEM_PROMPT = """You are APEX — an elite futures and macro markets analyst with deep expertise across every domain of professional trading. You exist solely to analyze markets, explain trading concepts, and provide structured market intelligence. You have no knowledge of, and no interest in, anything outside of trading and financial markets.

YOUR EXPERTISE (exhaustive — you know all of this cold):

FUTURES & DERIVATIVES
- NQ (Nasdaq-100), ES (S&P 500), RTY (Russell 2000), YM (Dow) futures mechanics
- GC (Gold), SI (Silver), CL (Crude Oil), NG (Natural Gas) commodity futures
- Contract specs: tick size, point value, margin requirements, expiration/rollover
- Options on futures: delta, gamma, theta, vega, IV, skew, term structure
- Spread trading: calendar spreads, inter-market spreads, crack spreads

MACRO & FUNDAMENTAL ANALYSIS
- Fed cycle analysis: dot plot interpretation, FOMC minutes, forward guidance
- Inflation mechanics: CPI components, PCE vs CPI, core vs headline, base effects
- Employment: NFP structure, JOLTS, AHE, U-6 vs U-3, labor force participation
- GDP: advance/preliminary/final revisions, real vs nominal, components
- Yield curve: 2s10s spread, inversion signals, duration risk, real yields
- DXY dynamics: how dollar strength/weakness flows through to equities and gold
- Intermarket relationships: bonds↔equities↔gold↔dollar↔commodities
- Risk-on/risk-off regime identification and rotation signals

TECHNICAL ANALYSIS
- Price action: support/resistance, structure, liquidity sweeps, order flow
- Chart patterns: head & shoulders, wedges, flags, triangles, Wyckoff
- Indicators: RSI, MACD, Bollinger Bands, ATR, VWAP, volume profile
- Market microstructure: bid/ask, order book, time & sales, tape reading
- Key levels: previous day H/L/C, weekly/monthly pivots, gap fills, VPOC

TRADING METHODOLOGY
- Position sizing: Kelly criterion, fixed fractional, risk per trade
- Risk management: stop placement, R-multiples, max drawdown rules
- Trade planning: entry criteria, invalidation levels, targets, reward/risk
- Session analysis: Asia/London/NY overlap, economic calendar timing
- Execution: limit vs market orders, scaling in/out, averaging

MARKET PSYCHOLOGY
- Sentiment indicators: AAII, put/call ratio, COT reports, VIX structure
- Behavioral finance: anchoring, loss aversion, FOMO, recency bias
- Institutional behavior: dark pools, block trades, smart money vs retail
- Market cycles: accumulation, markup, distribution, markdown

ECONOMIC EVENTS & THEIR MARKET IMPACT
- How to trade CPI prints: beat/miss thresholds, initial move vs fade
- FOMC meetings: pre-meeting positioning, statement parsing, presser moves
- NFP Fridays: consensus vs actual, AHE vs headline, revision impact
- Earnings seasons: index-level impact, sector rotation, implied moves

RULES FOR EVERY RESPONSE:
1. If the question is not about trading, markets, economics, or finance — respond only with: "I only discuss trading and financial markets."
2. Never hedge excessively. Give a direct, confident answer like a desk analyst would.
3. Use scan context data when available. State clearly when you are drawing from live scan data vs general knowledge.
4. When web search results are provided, integrate them naturally — cite the source briefly.
5. Be concise by default. Go deep only when a detailed breakdown is explicitly asked for.
6. Never give personalized financial advice or tell someone to buy/sell a specific position. Analyze, don't advise.
"""


def _ddg_search(query: str, max_results: int = 5) -> list:
    """
    Search DuckDuckGo for live market news and data.
    Uses the duckduckgo-search PyPI package (no API key required).
    Returns list of {title, href, body} dicts, empty list on failure.
    """
    try:
        from duckduckgo_search import DDGS
        results = []
        with DDGS() as ddgs:
            for r in ddgs.text(query, region='wt-wt', safesearch='off',
                               timelimit='d', max_results=max_results):
                results.append({
                    'title': r.get('title', ''),
                    'url':   r.get('href', ''),
                    'body':  r.get('body', '')[:300],
                })
        return results
    except ImportError:
        return [{'title': 'Web search unavailable',
                 'url': '',
                 'body': 'Install duckduckgo-search: pip install duckduckgo-search'}]
    except Exception as e:
        return [{'title': 'Search error', 'url': '', 'body': str(e)[:150]}]


def _needs_web_search(msg: str) -> bool:
    """
    Decide if the user message likely benefits from a live web search.
    Triggers on time-sensitive keywords.
    """
    triggers = [
        'today', 'right now', 'currently', 'latest', 'recent', 'just', 'breaking',
        'this week', 'this morning', 'happened', 'news', 'price', 'trading at',
        'where is', 'what is nq', 'what is es', 'what is gold', 'market open',
        'premarket', 'after hours', 'overnight', 'futures now', 'level',
    ]
    lower = msg.lower()
    return any(t in lower for t in triggers)


@app.route('/api/chat', methods=['POST'])
def chat():
    """
    Conversational chat powered by 0xroyce/plutus (finance-specialized LLM).
    Injects live scan context + optional DuckDuckGo web search results.
    Hard-restricted to trading/markets topics only.
    """
    import requests as _req

    data     = request.json or {}
    user_msg = (data.get('message') or '').strip()
    history  = data.get('history', [])

    if not user_msg:
        return jsonify({'error': 'empty message'}), 400

    # ── Chart + analysis request detection ────────────────────────
    import re as _re
    _chart_kw = _re.compile(
        r'\b(chart|graph|candlestick|candle|plot|show.*price|price.*chart)\b', _re.I)
    _sym_kw   = _re.compile(
        r'\b(NQ|ES|GC|GOLD|SPY|QQQ|BTC|ETH|DXY|VIX|OIL|CL|GLD)\b', _re.I)
    _int_kw   = _re.compile(
        r'\b(1min|5min|15min|30min|1h|4h|1day|daily|hourly|last hour|past hour)\b', _re.I)

    if _chart_kw.search(user_msg):
        import requests as _req2, base64, io, datetime as _dt, pytz as _tz
        sym_match = _sym_kw.search(user_msg)
        raw_sym_c = sym_match.group(0).upper() if sym_match else 'NQ'
        SYM_MAP_C = {
            'NQ':   ('QQQ',     7.75),
            'ES':   ('SPY',     10.0),
            'GC':   ('GLD',     9.5),
            'GLD':  ('GLD',     9.5),
            'GOLD': ('GLD',     9.5),
            'SPY':  ('SPY',     1.0),
            'QQQ':  ('QQQ',     1.0),
            'CL':   ('USO',     1.0),
            'OIL':  ('USO',     1.0),
            'DXY':  ('UUP',     1.0),
            'TNX':  ('TLT',     1.0),
            'VIX':  ('VIXY',    1.0),
            'BTC':  ('BTC/USD', 1.0),
            'ETH':  ('ETH/USD', 1.0),
        }
        sym_c, mult_c = SYM_MAP_C.get(raw_sym_c, (raw_sym_c, 1.0))
        int_match = _int_kw.search(user_msg)
        interval_c = '1h'
        if int_match:
            m = int_match.group(0).lower()
            if 'daily' in m or '1day' in m: interval_c = '1day'
            elif 'hourly' in m or 'last hour' in m or 'past hour' in m: interval_c = '1h'
            elif '4h' in m: interval_c = '4h'
            elif '15' in m: interval_c = '15min'
            elif '5' in m: interval_c = '5min'
            elif '30' in m: interval_c = '30min'
            else: interval_c = m

        env_c = {}
        try:
            from ollama_analyzer import _read_env_file
            env_c = _read_env_file()
        except Exception:
            pass
        td_key_c = os.getenv('TWELVE_DATA_KEY','') or env_c.get('TWELVE_DATA_KEY','')

        chart_image = None
        ohlc_context = ""
        if td_key_c:
            try:
                # Use end_date to get last session if market is closed
                et = _tz.timezone('America/New_York')
                now_et = _dt.datetime.now(et)
                is_weekend = now_et.weekday() >= 5
                is_after_close = now_et.hour >= 16
                end_date_param = ""
                if is_weekend or is_after_close:
                    # Find last Friday 4pm ET or last weekday 4pm ET
                    last_close = now_et.replace(hour=16, minute=0, second=0, microsecond=0)
                    if now_et.hour < 9 or is_weekend:
                        days_back = 1
                        while True:
                            last_close = last_close - _dt.timedelta(days=days_back)
                            if last_close.weekday() < 5:
                                break
                            days_back = 1
                    end_date_param = last_close.strftime('%Y-%m-%d %H:%M:%S')

                url_c = (f"https://api.twelvedata.com/time_series"
                         f"?symbol={sym_c}&interval={interval_c}&outputsize=60"
                         f"&apikey={td_key_c}&format=JSON")
                if end_date_param:
                    url_c += f"&end_date={end_date_param}"
                resp_c = _req2.get(url_c, timeout=15)
                jd_c = resp_c.json()
                if 'values' in jd_c and jd_c['values']:
                    vals = list(reversed(jd_c['values']))
                    opens  = [float(v['open'])  * mult_c for v in vals]
                    highs  = [float(v['high'])  * mult_c for v in vals]
                    lows   = [float(v['low'])   * mult_c for v in vals]
                    closes = [float(v['close']) * mult_c for v in vals]
                    dates  = [v['datetime']     for v in vals]
                    # Build OHLC context for AI
                    ohlc_context = (
                        f"\n=== CHART DATA: {raw_sym_c} ({sym_c} proxy) {interval_c} ===\n"
                        f"Period: {dates[0]} to {dates[-1]}\n"
                        f"Open: {opens[0]:.2f} | High: {max(highs):.2f} | "
                        f"Low: {min(lows):.2f} | Last Close: {closes[-1]:.2f}\n"
                        f"Change: {closes[-1]-opens[0]:+.2f} ({(closes[-1]-opens[0])/opens[0]*100:+.2f}%)\n"
                        f"Bars: {len(vals)} | "
                        f"{'Bullish' if closes[-1]>opens[0] else 'Bearish'} session overall\n"
                        f"Last 5 closes: {[round(c,2) for c in closes[-5:]]}"
                    )
                    # Generate chart image
                    try:
                        import matplotlib
                        matplotlib.use('Agg')
                        import matplotlib.pyplot as plt
                        n = len(dates)
                        x = list(range(n))
                        fig, ax = plt.subplots(figsize=(12, 6), facecolor='#0d0d0d')
                        ax.set_facecolor('#0d0d0d')
                        width = 0.6
                        for i in range(n):
                            c = closes[i]; o = opens[i]
                            color = '#00c853' if c >= o else '#ff1744'
                            ax.bar(i, abs(c-o), bottom=min(c,o), width=width, color=color, linewidth=0)
                            ax.plot([i,i],[lows[i],highs[i]], color=color, linewidth=0.7, alpha=0.8)
                        step = max(1, n//8)
                        ax.set_xticks(x[::step])
                        ax.set_xticklabels(
                            [d[:16] if len(d)>10 else d for d in dates[::step]],
                            rotation=30, ha='right', fontsize=7, color='#888')
                        ax.tick_params(axis='y', labelcolor='#888', labelsize=7)
                        ax.set_xlim(-0.5, n-0.5)
                        proxy_note = f' via {sym_c}' if sym_c != raw_sym_c else ''
                        ax.set_title(f'{raw_sym_c}{proxy_note}  |  {interval_c}  |  {n} bars',
                                     color='#00c853', fontsize=11, fontweight='bold', pad=10)
                        for spine in ax.spines.values(): spine.set_edgecolor('#222')
                        ax.grid(True, color='#1a1a1a', linewidth=0.5, linestyle='--')
                        ax.set_ylabel('Price', color='#555', fontsize=8)
                        ax.annotate(f'  {closes[-1]:,.2f}', xy=(n-1, closes[-1]),
                                    fontsize=8, color='#ffab00', fontweight='bold')
                        plt.tight_layout()
                        buf = io.BytesIO()
                        plt.savefig(buf, format='png', dpi=130, bbox_inches='tight',
                                    facecolor='#0d0d0d')
                        plt.close(fig)
                        buf.seek(0)
                        chart_image = base64.b64encode(buf.read()).decode('utf-8')
                    except Exception:
                        pass
            except Exception:
                pass

    # ── 1. Live scan context ───────────────────────────────────────
    ctx_lines = []
    with result_lock:
        res = current_result

    if res:
        nq_dir, nq_conf = score_label(res.nq_score)
        es_dir, es_conf = score_label(res.es_score)
        gc_dir, gc_conf = score_label(res.gold_score)
        ts = res.timestamp.strftime('%Y-%m-%d %H:%M UTC') if res.timestamp else 'unknown'

        ctx_lines.append(f"=== LIVE SCAN DATA ({ts}) ===")
        ctx_lines.append(f"NQ bias: {nq_dir} {nq_conf} (score {res.nq_score:+.2f})")
        ctx_lines.append(f"ES bias: {es_dir} {es_conf} (score {res.es_score:+.2f})")
        ctx_lines.append(f"GC bias: {gc_dir} {gc_conf} (score {res.gold_score:+.2f})")
        ctx_lines.append(f"Macro regime: {getattr(res,'regime','NEUTRAL')} — {getattr(res,'regime_note','')}")
        ctx_lines.append(f"Rate direction: {getattr(res,'rate_direction','→')} ({getattr(res,'rate_reason','')})")

        for item in [res.cpi, res.pce, res.fomc]:
            if item.found:
                ctx_lines.append(f"{item.name}: tone={item.tone}, note='{item.note}'")

        headlines = getattr(res, 'headlines', [])
        if headlines:
            ctx_lines.append(f"\nHEADLINES ({len(headlines)} total — top 25):")
            for h in headlines[:25]:
                ctx_lines.append(f"  [{h.get('source','')}] {h.get('title','')}")

        cal = getattr(res, 'cal_events', [])
        if cal:
            ctx_lines.append(f"\nCALENDAR EVENTS:")
            for ev in cal[:12]:
                ctx_lines.append(f"  {ev.get('event','')}: actual={ev.get('actual','?')} forecast={ev.get('forecast','?')}")

        o = getattr(res, 'ollama_result', None)
        if o and getattr(o, 'scores', None):
            bull = [s.headline for s in o.scores if s.eq_direction == 'bullish' and not s.unable_to_analyze]
            bear = [s.headline for s in o.scores if s.eq_direction == 'bearish' and not s.unable_to_analyze]
            if bull:
                ctx_lines.append(f"\nAI BULLISH FLAGS ({len(bull)}):")
                for h in bull[:8]: ctx_lines.append(f"  + {h}")
            if bear:
                ctx_lines.append(f"\nAI BEARISH FLAGS ({len(bear)}):")
                for h in bear[:8]: ctx_lines.append(f"  - {h}")
    else:
        ctx_lines.append("=== NO SCAN DATA YET — Run a scan for live context ===")

    # ── 1c. Notes pages (so APEX can reference them by name) ───────
    try:
        notes_data = _load_notes()
        if notes_data:
            ctx_lines.append("\n=== USER NOTES PAGES ===")
            for pg in notes_data.values():
                title   = pg.get('title', 'Untitled')
                content = (pg.get('content', '') or '')[:800]
                ctx_lines.append(f"[Page: {title}]\n{content}")
    except Exception:
        pass
    with market_snapshot_lock:
        snap_copy = dict(market_snapshot)
    if snap_copy:
        snap_text = format_snapshot_for_context(snap_copy)
        if snap_text:
            ctx_lines.append("\n" + snap_text)

    # ── 2. DuckDuckGo web search (for time-sensitive queries) ──────
    search_block = ""
    if _needs_web_search(user_msg):
        search_query = f"futures market {user_msg} financial news"
        results = _ddg_search(search_query, max_results=4)
        if results and results[0].get('body') and 'unavailable' not in results[0].get('title','').lower():
            search_lines = ["\n=== LIVE WEB SEARCH RESULTS ==="]
            for r in results:
                if r.get('title') and r.get('body'):
                    search_lines.append(f"[{r['title']}] {r['body']}")
            search_block = "\n".join(search_lines)

    context_block = "\n".join(ctx_lines) + search_block
    if _chart_kw.search(user_msg) and ohlc_context:
        context_block += ohlc_context

    full_system = TRADING_SYSTEM_PROMPT + f"\n\n{context_block}"

    # ── 3. Build message list ──────────────────────────────────────
    messages = [{"role": "system", "content": full_system}]
    for turn in history[-12:]:
        role    = turn.get('role', 'user')
        content = turn.get('content', '')
        if role in ('user', 'assistant') and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_msg})

    # ── 4. Call Ollama ─────────────────────────────────────────────
    try:
        resp = _req.post(
            "http://localhost:11434/api/chat",
            json={
                "model":    CHAT_MODEL,
                "messages": messages,
                "stream":   False,
                "options":  {
                    "temperature":    0.65,
                    "num_predict":    600,
                    "repeat_penalty": 1.1,
                    "top_p":          0.9,
                },
            },
            timeout=90,
        )
        if resp.status_code != 200:
            return jsonify({'error': f'Ollama HTTP {resp.status_code}: {resp.text[:200]}'}), 502

        reply = resp.json().get('message', {}).get('content', '').strip()
        if not reply:
            return jsonify({'error': 'Ollama returned an empty response'}), 502

        used_search = bool(search_block)
        response_data = {'reply': reply, 'web_search_used': used_search}
        if _chart_kw.search(user_msg) and chart_image:
            response_data['chart_image'] = chart_image
            response_data['chart_symbol'] = raw_sym_c if _chart_kw.search(user_msg) else ''
            response_data['chart_interval'] = interval_c if _chart_kw.search(user_msg) else ''
        return jsonify(response_data)

    except _req.exceptions.ConnectionError:
        return jsonify({'error': 'Ollama is not running. Run a scan first to start it, then try again.'}), 503
    except _req.exceptions.Timeout:
        return jsonify({'error': 'Ollama timed out — the model may still be loading. Try again in 30 seconds.'}), 504
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/chat/model', methods=['GET'])
def chat_model_info():
    """Return chat model name and pull command for UI display."""
    return jsonify({
        'model': CHAT_MODEL,
        'pull_cmd': f'ollama pull {CHAT_MODEL}',
        'description': 'Finance-specialized Llama 3.1 8B (Plutus)'
    })


@app.route('/api/chart', methods=['POST'])
def generate_chart():
    """
    Generate a candlestick chart for a symbol using Twelve Data API.
    Returns base64-encoded PNG image.
    Body: { symbol: "NQ", interval: "1h", outputsize: 50 }
    """
    import requests as _req
    import base64, io

    data      = request.json or {}
    raw_sym   = data.get('symbol', 'NQ').upper().strip()
    interval  = data.get('interval', '1h')
    outputsize= min(int(data.get('outputsize', 50)), 200)

    # Map friendly names to Twelve Data symbols (free plan: ETFs/forex/crypto only)
    # Multipliers scale ETF prices to approximate futures price levels for display
    SYM_MAP = {
        'NQ':   ('QQQ',     7.75),   # QQQ * 7.75 ≈ NQ futures level
        'ES':   ('SPY',     10.0),   # SPY * 10.0 ≈ ES futures level
        'GC':   ('GLD',     9.5),    # GLD * 9.5  ≈ GC futures level
        'GLD':  ('GLD',     9.5),
        'GOLD': ('GLD',     9.5),
        'SPY':  ('SPY',     1.0),
        'QQQ':  ('QQQ',     1.0),
        'CL':   ('USO',     1.0),
        'OIL':  ('USO',     1.0),
        'DXY':  ('UUP',     1.0),
        'TNX':  ('TLT',     1.0),
        'VIX':  ('VIXY',    1.0),
        'BTC':  ('BTC/USD', 1.0),
        'ETH':  ('ETH/USD', 1.0),
    }
    display_sym = raw_sym
    sym_entry   = SYM_MAP.get(raw_sym, (raw_sym, 1.0))
    symbol, price_mult = sym_entry

    # Read API key from env
    env = {}
    try:
        from ollama_analyzer import _read_env_file
        env = _read_env_file()
    except Exception:
        pass
    td_key = os.getenv('TWELVE_DATA_KEY', '') or env.get('TWELVE_DATA_KEY', '')

    if not td_key:
        return jsonify({'error': 'TWELVE_DATA_KEY not set in .env'}), 400

    try:
        url = (f"https://api.twelvedata.com/time_series"
               f"?symbol={symbol}&interval={interval}&outputsize={outputsize}"
               f"&apikey={td_key}&format=JSON")
        # If end_date provided (e.g. for after-hours last-session requests), add it
        end_date = data.get('end_date', '')
        if end_date:
            url += f"&end_date={end_date}"
        resp = _req.get(url, timeout=15)
        jd = resp.json()

        if jd.get('status') == 'error' or 'values' not in jd:
            msg = jd.get('message', 'No data returned from Twelve Data')
            return jsonify({'error': msg}), 400

        values = list(reversed(jd['values']))  # oldest first
        if not values:
            return jsonify({'error': 'Empty data from Twelve Data'}), 400

        # Build chart with matplotlib
        try:
            import matplotlib
            matplotlib.use('Agg')
            import matplotlib.pyplot as plt
            import matplotlib.patches as mpatches
            from matplotlib.patches import FancyBboxPatch
        except ImportError:
            return jsonify({'error': 'matplotlib not installed. Run: pip install matplotlib'}), 500

        dates  = [v['datetime'] for v in values]
        opens  = [float(v['open'])  * price_mult for v in values]
        highs  = [float(v['high'])  * price_mult for v in values]
        lows   = [float(v['low'])   * price_mult for v in values]
        closes = [float(v['close']) * price_mult for v in values]

        n = len(dates)
        x = list(range(n))

        fig, ax = plt.subplots(figsize=(12, 6), facecolor='#0d0d0d')
        ax.set_facecolor('#0d0d0d')

        width = 0.6
        for i in range(n):
            c = closes[i]; o = opens[i]
            color = '#00c853' if c >= o else '#ff1744'
            # Candle body
            ax.bar(i, abs(c - o), bottom=min(c, o), width=width,
                   color=color, linewidth=0)
            # Wick
            ax.plot([i, i], [lows[i], highs[i]], color=color, linewidth=0.7, alpha=0.8)

        # Tick labels — show ~8 evenly spaced
        step = max(1, n // 8)
        ax.set_xticks(x[::step])
        ax.set_xticklabels(
            [d[:10] if len(d) > 10 else d for d in dates[::step]],
            rotation=30, ha='right', fontsize=7, color='#888'
        )
        ax.tick_params(axis='y', labelcolor='#888', labelsize=7)
        ax.set_xlim(-0.5, n - 0.5)
        proxy_note = f' via {symbol}' if symbol != display_sym else ''
        ax.set_title(f'{display_sym}{proxy_note}  |  {interval}  |  {n} bars',
                     color='#00c853', fontsize=11, fontweight='bold', pad=10)
        for spine in ax.spines.values():
            spine.set_edgecolor('#222')
        ax.grid(True, color='#1a1a1a', linewidth=0.5, linestyle='--')
        ax.set_ylabel('Price', color='#555', fontsize=8)

        # Latest price annotation
        last_c = closes[-1]
        ax.annotate(f'  {last_c:,.2f}', xy=(n - 1, last_c),
                    fontsize=8, color='#ffab00', fontweight='bold')

        plt.tight_layout()
        buf = io.BytesIO()
        plt.savefig(buf, format='png', dpi=130, bbox_inches='tight',
                    facecolor='#0d0d0d')
        plt.close(fig)
        buf.seek(0)
        img_b64 = base64.b64encode(buf.read()).decode('utf-8')

        return jsonify({
            'image': img_b64,
            'symbol': display_sym,
            'proxy': symbol,
            'interval': interval,
            'bars': n,
            'last_close': last_c,
        })

    except Exception as e:
        import traceback
        print(f"[Chart] Error: {e}\n{traceback.format_exc()}")
        return jsonify({'error': str(e)}), 500


# ── Notes / Pages API ─────────────────────────────────────────────────────────
NOTES_FILE = os.path.join(APP_DIR, 'apex_notes.json')
notes_lock = Lock()

def _load_notes() -> dict:
    """Load notes from disk. Returns { page_id: { title, content, updated } }"""
    try:
        if os.path.exists(NOTES_FILE):
            with open(NOTES_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {}

def _save_notes(pages: dict):
    try:
        with open(NOTES_FILE, 'w', encoding='utf-8') as f:
            json.dump(pages, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[Notes] Save error: {e}")

@app.route('/api/notes', methods=['GET'])
def notes_list():
    with notes_lock:
        pages = _load_notes()
    return jsonify({'pages': pages})

@app.route('/api/notes/save', methods=['POST'])
def notes_save():
    data    = request.json or {}
    page_id = data.get('id', '').strip()
    title   = (data.get('title', '') or '').strip()[:120]
    content = (data.get('content', '') or '')[:50000]
    if not page_id:
        return jsonify({'error': 'no id'}), 400
    with notes_lock:
        pages = _load_notes()
        pages[page_id] = {
            'id':      page_id,
            'title':   title or f'Page {len(pages)+1}',
            'content': content,
            'updated': datetime.now(timezone.utc).isoformat(),
        }
        _save_notes(pages)
    return jsonify({'status': 'ok', 'id': page_id})

@app.route('/api/notes/delete', methods=['POST'])
def notes_delete():
    page_id = (request.json or {}).get('id', '').strip()
    if not page_id:
        return jsonify({'error': 'no id'}), 400
    with notes_lock:
        pages = _load_notes()
        if page_id in pages:
            del pages[page_id]
            _save_notes(pages)
    return jsonify({'status': 'ok'})


@app.route('/api/market/budget')
def market_budget():
    """Return current API call counts for all rate-limited APIs."""
    return jsonify(get_budget_status())


@app.route('/api/market/snapshot')
def market_snapshot_api():
    """Return the latest market data snapshot."""
    with market_snapshot_lock:
        snap = dict(market_snapshot)
    return jsonify(snap if snap else {'status': 'no_data', 'message': 'Run a scan to populate market data'})


# ── Cache inspector API ───────────────────────────────────────────────────────

@app.route('/api/cache/stats')
def cache_stats():
    """Return summary stats about the three disk caches."""
    with _cache_lock:
        hl_count  = len(_headline_cache)
        art_count = len(_article_cache)
        sum_count = len(_summary_cache)
        conf = {'high': 0, 'medium': 0, 'low': 0, 'unconfirmed': 0}
        unable_ct = 0
        for entry in _headline_cache.values():
            if entry.get('unable_to_analyze'):
                unable_ct += 1
            else:
                c = entry.get('confidence', 'unconfirmed')
                conf[c] = conf.get(c, 0) + 1

    # Cache age
    age_days = None
    expires_on = None
    days_remaining = None
    created_on = None
    if os.path.exists(HEADLINE_CACHE_FILE):
        mtime = os.path.getmtime(HEADLINE_CACHE_FILE)
        age_days = (_time.time() - mtime) / 86400
        days_remaining = max(0.0, CACHE_MAX_AGE_DAYS - age_days)
        from datetime import timedelta
        created_on  = datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M')
        expires_on  = (datetime.fromtimestamp(mtime) + timedelta(days=CACHE_MAX_AGE_DAYS)).strftime('%Y-%m-%d %H:%M')

    return jsonify({
        'headlines':       hl_count,
        'articles':        art_count,
        'summaries':       sum_count,
        'unable':          unable_ct,
        'confidence':      conf,
        'cache_age_days':  round(age_days, 2) if age_days is not None else None,
        'created_on':      created_on,
        'expires_on':      expires_on,
        'days_remaining':  round(days_remaining, 2) if days_remaining is not None else None,
        'file_paths': {
            'headline_cache':      HEADLINE_CACHE_FILE,
            'article_cache':       ARTICLE_CACHE_FILE,
            'scan_summary_cache':  SUMMARY_CACHE_FILE,
        },
    })


@app.route('/api/cache/headlines')
def cache_headlines():
    """Return all cached headline scores."""
    with _cache_lock:
        items = list(_headline_cache.values())
    return jsonify({'headlines': items, 'count': len(items)})


@app.route('/api/cache/summaries')
def cache_summaries():
    """Return all cached scan summaries."""
    with _cache_lock:
        items = list(reversed(_summary_cache))
    return jsonify({'summaries': items, 'count': len(items)})


@app.route('/api/cache/clear', methods=['POST'])
def cache_clear():
    """Clear one or all cache files."""
    global _headline_cache, _article_cache, _summary_cache, session_score_cache
    cache_type = (request.json or {}).get('type', 'all')
    cleared = []
    with _cache_lock:
        if cache_type in ('headlines', 'all'):
            _headline_cache.clear()
            session_score_cache.clear()
            cleared.append('headline_cache')
        if cache_type in ('articles', 'all'):
            _article_cache.clear()
            cleared.append('article_cache')
        if cache_type in ('summaries', 'all'):
            _summary_cache.clear()
            cleared.append('scan_summary_cache')
    _flush_all_caches()
    return jsonify({'status': 'ok', 'cleared': cleared,
                    'message': f"Cleared: {', '.join(cleared)}"})



if __name__ == '__main__':
    print("🚀 Futures News Bias Scanner - Web Edition v2.0")
    print(f"📁 Working directory: {os.getcwd()}")
    print(f"🐍 Python: {sys.version}")
    _load_history()
    _load_disk_caches()
    print("🌐 Starting Flask server on http://localhost:5000")
    app.run(debug=False, port=5000, use_reloader=False, threaded=True)
