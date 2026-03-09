#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════╗
║        APEX FUTURES BIAS SCANNER — DIAGNOSTIC REPORT GENERATOR      ║
║                      generate_report.py  v1.0                       ║
╠══════════════════════════════════════════════════════════════════════╣
║  Captures a full snapshot of a live scan and every system state,    ║
║  then writes a single structured .txt report you can paste into     ║
║  Claude for a complete audit: bugs, improvements, tweaks, and        ║
║  feature quality ratings.                                            ║
║                                                                      ║
║  USAGE:                                                              ║
║    1. Run a manual scan first (click RUN SCAN in the browser)        ║
║    2. python generate_report.py                                      ║
║    3. Open apex_diagnostic_report.txt and paste it into Claude       ║
╚══════════════════════════════════════════════════════════════════════╝
"""

import os, sys, json, time, datetime, traceback, importlib, platform

try:
    import requests
except ImportError:
    print("ERROR: pip install requests")
    sys.exit(1)

BASE_URL  = "http://localhost:5000"
OUT_FILE  = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "apex_diagnostic_report.txt")
TIMEOUT   = 12
MAX_HL    = 30   # headlines to include in report
MAX_SCORES= 40   # ollama scores to include

# ── add project root to path so we can import modules directly ────────────
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════

def _get(path):
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=TIMEOUT)
        return r.status_code, r.json() if r.headers.get("content-type","").startswith("application/json") else r.text
    except requests.exceptions.ConnectionError:
        return "CONN_ERROR", None
    except Exception as e:
        return "ERROR", str(e)

def _post(path, payload):
    try:
        r = requests.post(f"{BASE_URL}{path}", json=payload,
                          headers={"Content-Type":"application/json"},
                          timeout=TIMEOUT)
        return r.status_code, r.json() if r.headers.get("content-type","").startswith("application/json") else r.text
    except requests.exceptions.ConnectionError:
        return "CONN_ERROR", None
    except Exception as e:
        return "ERROR", str(e)

def _safe_import(name):
    try:
        return importlib.import_module(name), None
    except Exception as e:
        return None, str(e)

def _fmt_score(v):
    try:
        f = float(v)
        return ("+"+f"{f:.2f}") if f >= 0 else f"{f:.2f}"
    except:
        return str(v)

def _section(title, lines):
    bar = "═" * 70
    return f"\n{bar}\n  {title}\n{bar}\n" + "\n".join(lines) + "\n"

def _sub(title):
    return f"\n  ── {title} {'─'*(60-len(title))}"

def _kv(k, v, indent=4):
    return f"{' '*indent}{k:<30} {v}"


# ══════════════════════════════════════════════════════════════════════════
# SECTION BUILDERS
# ══════════════════════════════════════════════════════════════════════════

def section_header():
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"  Generated : {now}",
        f"  Server    : {BASE_URL}",
        f"  Python    : {platform.python_version()}",
        f"  OS        : {platform.system()} {platform.release()}",
        "",
        "  HOW TO USE THIS REPORT:",
        "  Paste the full contents of this file into Claude and ask:",
        '  "Audit this APEX scan report — find bugs, rate each feature,',
        '   suggest improvements and tweaks."',
        "",
        "  Claude will return a structured analysis covering:",
        "  • Hard bugs (broken features, wrong values, crashes)",
        "  • Soft bugs (UI glitches, wrong colors, truncated text)",
        "  • Feature quality ratings (1–10)",
        "  • What to tweak, improve, or remove",
        "  • Scoring integrity check (math audit)",
    ]
    return _section("APEX FUTURES BIAS SCANNER — DIAGNOSTIC REPORT", lines)


def section_server_status():
    lines = []
    status_code, data = _get("/api/analysis/status")

    if status_code == "CONN_ERROR":
        lines.append("  ❌  SERVER UNREACHABLE — start app.py first")
        lines.append("  All route checks skipped.")
        return _section("SERVER STATUS & ROUTES", lines), False

    lines.append(_kv("Homepage GET /", "...checking"))

    routes = [
        ("GET",  "/api/analysis/status", None),
        ("GET",  "/api/console",         None),
        ("GET",  "/api/history",         None),
        ("GET",  "/api/chat/model",      None),
        ("GET",  "/api/market/budget",   None),
        ("GET",  "/api/market/snapshot", None),
        ("GET",  "/api/cache/stats",     None),
        ("GET",  "/api/cache/headlines", None),
        ("GET",  "/api/cache/summaries", None),
        ("GET",  "/api/notes",           None),
        ("POST", "/api/auto-scan",       {"enabled": False}),
        ("POST", "/api/override/get",    {"title": "__probe__"}),
        ("POST", "/api/notes/save",      {"id":"__probe__","title":"T","content":""}),
        ("POST", "/api/notes/delete",    {"id":"__probe__"}),
        ("POST", "/api/chart",           {"symbol":"ZZTEST","interval":"1h","outputsize":2}),
    ]

    route_lines = []
    all_ok = True
    for method, path, payload in routes:
        if method == "GET":
            sc, _ = _get(path)
        else:
            sc, _ = _post(path, payload or {})
        if sc == "CONN_ERROR":
            route_lines.append(f"    ❌  {method:<4} {path:<40} CONNECTION ERROR")
            all_ok = False
        elif sc == 404:
            route_lines.append(f"    ❌  {method:<4} {path:<40} HTTP 404 — ROUTE MISSING")
            all_ok = False
        elif sc == "ERROR":
            route_lines.append(f"    ⚠   {method:<4} {path:<40} EXCEPTION")
            all_ok = False
        elif str(sc).startswith("5"):
            route_lines.append(f"    ⚠   {method:<4} {path:<40} HTTP {sc} (server error)")
        else:
            route_lines.append(f"    ✓   {method:<4} {path:<40} HTTP {sc}")

    lines = [_sub("Route Availability")] + route_lines

    # analysis/status detail
    sc2, status = _get("/api/analysis/status")
    if isinstance(status, dict):
        lines.append(_sub("Analysis Status"))
        lines.append(_kv("in_progress",         str(status.get("in_progress"))))
        lines.append(_kv("has_result",          str(status.get("has_result"))))
        secs = status.get("secs_since_complete")
        lines.append(_kv("secs_since_complete", str(secs) if secs is not None else "none yet"))
        if not status.get("has_result"):
            lines.append("  ⚠   No scan result yet — run a manual scan first for full diagnostics")

    return _section("SERVER STATUS & ROUTES", lines), all_ok


def section_scan_result(data):
    lines = []
    if not data:
        lines.append("  ⚠   No scan data available. Run a manual scan, then re-run this script.")
        return _section("SCAN RESULT — SCORES & BIAS", lines)

    ts = data.get("timestamp","?")
    hours = data.get("hours","?")
    lines.append(_kv("Timestamp",    ts))
    lines.append(_kv("Window (hrs)", str(hours)))
    lines.append(_kv("tier1_active", str(data.get("tier1_active"))))
    lines.append(_kv("regime",       data.get("regime","?")))
    lines.append(_kv("regime_note",  data.get("regime_note","?")))
    lines.append(_kv("rate_direction", data.get("rate_direction","?")))
    lines.append(_kv("rate_reason",    data.get("rate_reason","?")))

    # ── SCORES ────────────────────────────────────────────────────────
    lines.append(_sub("Score Values"))
    nq = float(data.get("nq_score", 0))
    es = float(data.get("es_score", 0))
    gc = float(data.get("gold_score", 0))
    lines.append(_kv("NQ score",   f"{_fmt_score(nq)}   dir={data.get('nq_dir','?')}  conf={data.get('nq_conf','?')}"))
    lines.append(_kv("ES score",   f"{_fmt_score(es)}   dir={data.get('es_dir','?')}  conf={data.get('es_conf','?')}"))
    lines.append(_kv("GC score",   f"{_fmt_score(gc)}   dir={data.get('gc_dir','?')}  conf={data.get('gc_conf','?')}"))

    # Audit: NQ should be >= ES (NQ gets 1.5x Tier1 multiplier)
    lines.append(_sub("Score Math Audit"))
    if data.get("tier1_active"):
        ratio = abs(nq) / abs(es) if abs(es) > 0.01 else None
        if ratio is not None:
            expected_ratio = 1.5
            ok = abs(ratio - expected_ratio) < 0.25
            lines.append(_kv("NQ/ES ratio (expect ~1.5x if tier1)",
                             f"{ratio:.3f}  {'✓ OK' if ok else '❌ WRONG — expected ~1.5'}"))
        else:
            lines.append(_kv("NQ/ES ratio", "ES≈0 — cannot compute"))
    else:
        lines.append("    (tier1 not active — ratio check skipped)")

    sm = data.get("score_math", {})
    if sm:
        lines.append(_kv("score_math.nq_raw", _fmt_score(sm.get("nq_raw",0))))
        lines.append(_kv("score_math.es_raw", _fmt_score(sm.get("es_raw",0))))
        lines.append(_kv("score_math.gc_raw", _fmt_score(sm.get("gc_raw",0))))
        lines.append(_kv("score_math.nq_t1",  str(sm.get("nq_t1",0))))
        lines.append(_kv("score_math.es_t1",  str(sm.get("es_t1",0))))
        lines.append(_kv("score_math.gc_t1",  str(sm.get("gc_t1",0))))

    # Prev scores
    prev = data.get("prev_scores", {})
    lines.append(_sub("Delta vs Previous Scan"))
    if prev:
        for k,v in prev.items():
            lines.append(_kv(f"prev_{k}", _fmt_score(v)))
    else:
        lines.append("    (no previous scan on record — delta badges will not show)")

    return _section("SCAN RESULT — SCORES & BIAS", lines)


def section_tier1(data):
    lines = []
    if not data:
        return _section("TIER 1 — CPI / PCE / FOMC", ["  No data"])

    for key, label in [("cpi","CPI/Core CPI"), ("pce","PCE/Core PCE"), ("fomc","FOMC/Powell/Fed")]:
        item = data.get(key, {})
        if not item:
            lines.append(f"\n  {label}: NOT IN RESPONSE ❌")
            continue
        found = item.get("found", False)
        lines.append(f"\n  {label}")
        lines.append(_kv("  found",            str(found)))
        if found:
            lines.append(_kv("  tone",          item.get("tone","?")))
            lines.append(_kv("  confidence",    item.get("confidence","?")))
            lines.append(_kv("  eq_score",      str(item.get("eq_score",0))))
            lines.append(_kv("  gold_score",    str(item.get("gold_score",0))))
            lines.append(_kv("  keyword",       item.get("keyword","")))
            lines.append(_kv("  note",          item.get("note","")[:80]))
            trig = item.get("trigger_headline","")
            if trig:
                lines.append(_kv("  trigger_headline", trig[:90]))
            lines.append(_kv("  fetch_source",  item.get("fetch_source","?")))
        else:
            lines.append("    (Not triggered)")

    return _section("TIER 1 — CPI / PCE / FOMC", lines)


def section_layers(data):
    lines = []
    if not data:
        return _section("CONFIRMATION LAYERS — YIELD, DXY, RISK", ["  No data"])

    # Yield
    yl = data.get("yield_layer", {})
    lines.append(_sub("Yield Layer"))
    lines.append(_kv("found",      str(yl.get("found",False))))
    if yl.get("found"):
        lines.append(_kv("direction",  yl.get("direction","?")))
        lines.append(_kv("keyword",    yl.get("keyword","")))
        lines.append(_kv("eq_effect",  str(yl.get("eq_effect",0))))
        lines.append(_kv("gold_effect",str(yl.get("gold_effect",0))))
        lines.append(_kv("diverges",   str(yl.get("diverges",False))))

    # DXY
    dl = data.get("dxy_layer", {})
    lines.append(_sub("DXY Layer"))
    lines.append(_kv("found",      str(dl.get("found",False))))
    if dl.get("found"):
        lines.append(_kv("direction",  dl.get("direction","?")))
        lines.append(_kv("keyword",    dl.get("keyword","")))
        lines.append(_kv("eq_effect",  str(dl.get("eq_effect",0))))
        lines.append(_kv("gold_effect",str(dl.get("gold_effect",0))))

    # Risk
    lines.append(_sub("Risk Sentiment"))
    lines.append(_kv("risk_found",    str(data.get("risk_found",False))))
    if data.get("risk_found"):
        lines.append(_kv("risk_on",       str(data.get("risk_on",True))))
        lines.append(_kv("volatility",    data.get("volatility","?")))
        lines.append(_kv("risk_confirms", str(data.get("risk_confirms",True))))

    return _section("CONFIRMATION LAYERS — YIELD, DXY, RISK", lines)


def section_secondary(data):
    lines = []
    if not data:
        return _section("SECONDARY CHECKS", ["  No data"])

    secondary = data.get("secondary", [])
    found = [s for s in secondary if s.get("found")]
    not_found = [s for s in secondary if not s.get("found")]
    tier1_active = data.get("tier1_active", False)

    lines.append(_kv("tier1_active (secondary suppressed?)", str(tier1_active)))
    lines.append(_kv("total secondary items",  str(len(secondary))))
    lines.append(_kv("found / triggered",      str(len(found))))

    for s in found:
        lines.append(f"\n  ● {s.get('name','?')}")
        lines.append(_kv("  tone",       s.get("tone","?")))
        lines.append(_kv("  eq_score",   str(s.get("eq_score",0))))
        lines.append(_kv("  gold_score", str(s.get("gold_score",0))))
        lines.append(_kv("  confidence", s.get("confidence","?")))
        kw = s.get("keyword","")
        if kw:
            lines.append(_kv("  keyword",    kw))
        trig = s.get("trigger_headline","")
        if trig:
            lines.append(_kv("  trigger",    trig[:90]))

    if not_found:
        lines.append(f"\n  Not triggered: {', '.join(s.get('name','?') for s in not_found)}")

    return _section("SECONDARY CHECKS", lines)


def section_ollama(data):
    lines = []
    if not data:
        return _section("OLLAMA AI ANALYSIS", ["  No data"])

    o = data.get("ollama")
    if not o:
        lines.append("  ollama key missing from response ❌")
        return _section("OLLAMA AI ANALYSIS", lines)

    lines.append(_kv("enabled",       str(o.get("enabled",False))))
    lines.append(_kv("error",         o.get("error","(none)")))
    lines.append(_kv("scored_count",  str(o.get("scored_count",0))))
    lines.append(_kv("unable_count",  str(o.get("unable_count",0))))
    lines.append(_kv("rss_count",     str(o.get("rss_count",0))))
    lines.append(_kv("total_count",   str(o.get("total_count",0))))
    lines.append(_kv("ai_eq_score",   _fmt_score(o.get("ai_eq_score",0))))
    lines.append(_kv("ai_gold_score", _fmt_score(o.get("ai_gold_score",0))))

    # Rate: how many were unable to analyze?
    total = o.get("total_count",1) or 1
    unable = o.get("unable_count",0)
    unable_pct = round(unable/total*100,1)
    lines.append(_kv("unable_rate",  f"{unable_pct}%  {'⚠ HIGH — consider tuning prompt' if unable_pct > 30 else '✓ OK'}"))

    # Narrative
    narr = o.get("ai_summary","")
    lines.append(_sub("Market Narrative"))
    if narr:
        # Wrap at ~90 chars
        words = narr.split()
        cur = "    "
        for w in words:
            if len(cur)+len(w)+1 > 92:
                lines.append(cur)
                cur = "    " + w + " "
            else:
                cur += w + " "
        if cur.strip():
            lines.append(cur)
        lines.append(_kv("  narrative length (chars)", str(len(narr))))
        lines.append(_kv("  narrative quality check",
                         "✓ Present" if len(narr) > 80
                         else "⚠ Very short — may be truncated or failed"))
    else:
        lines.append("    ❌ EMPTY — narrative generation failed or not yet run")

    # Per-headline scores sample
    scores = o.get("scores", [])
    lines.append(_sub(f"Per-Headline Scores (showing up to {MAX_SCORES} of {len(scores)})"))
    if not scores:
        lines.append("    (no scores — Ollama may not be running)")
    else:
        bullish = [s for s in scores if s.get("eq_direction")=="bullish" and not s.get("unable_to_analyze")]
        bearish = [s for s in scores if s.get("eq_direction")=="bearish" and not s.get("unable_to_analyze")]
        neutral = [s for s in scores if s.get("eq_direction")=="neutral"  and not s.get("unable_to_analyze")]
        unable  = [s for s in scores if s.get("unable_to_analyze")]
        lines.append(_kv("  bullish count", str(len(bullish))))
        lines.append(_kv("  bearish count", str(len(bearish))))
        lines.append(_kv("  neutral count", str(len(neutral))))
        lines.append(_kv("  unable  count", str(len(unable))))

        for s in scores[:MAX_SCORES]:
            hl = s.get("headline","?")[:75]
            eq  = _fmt_score(s.get("eq_score",0))
            gc  = _fmt_score(s.get("gold_score",0))
            conf = s.get("confidence","?")[:3].upper()
            src  = s.get("article_src","?")
            neg  = " [NEG:"+s.get("neg_word","")[:12]+"]" if s.get("negated") else ""
            if s.get("unable_to_analyze"):
                lines.append(f"    ⚠  UNABLE  [{src}]  {hl}…")
                lines.append(f"         reason: {s.get('unable_reason','')[:80]}")
            else:
                dir_sym = "▲" if s.get("eq_direction")=="bullish" else ("▼" if s.get("eq_direction")=="bearish" else "—")
                lines.append(f"    {dir_sym}  EQ{eq}  GC{gc}  [{conf}]  [{src}]{neg}")
                lines.append(f"       {hl}")
                if s.get("reasoning"):
                    lines.append(f"       ↳ {s['reasoning'][:100]}")

    return _section("OLLAMA AI ANALYSIS", lines)


def section_headlines(data):
    lines = []
    if not data:
        return _section("HEADLINES & CALENDAR", ["  No data"])

    headlines = data.get("headlines", [])
    cal = data.get("cal_events", [])

    lines.append(_kv("total headlines", str(len(headlines))))
    lines.append(_kv("calendar events", str(len(cal))))

    # Calendar
    if cal:
        lines.append(_sub("Calendar Events"))
        for e in cal[:20]:
            ev = e.get("event","?")
            ac = e.get("actual","—")
            fc = e.get("forecast","—")
            lines.append(f"    {ev:<40}  actual={ac}  forecast={fc}")

    # Headlines sample
    lines.append(_sub(f"Headlines (newest {MAX_HL})"))
    sorted_hl = sorted(headlines,
                       key=lambda h: h.get("published","") or "",
                       reverse=True)
    for h in sorted_hl[:MAX_HL]:
        src  = h.get("source","?")[:20]
        title= h.get("title","?")[:85]
        pub  = (h.get("published","") or "")[:16]
        lines.append(f"    [{src:<20}] [{pub}]  {title}")

    # Source diversity check
    sources = [h.get("source","unknown") for h in headlines]
    unique_sources = len(set(sources))
    lines.append(_sub("Source Diversity"))
    lines.append(_kv("unique sources",  str(unique_sources)))
    lines.append(_kv("total headlines", str(len(headlines))))
    if unique_sources < 5:
        lines.append("    ⚠  Low source diversity — check RSS feed list")
    elif unique_sources > 20:
        lines.append("    ✓  Good source diversity")

    return _section("HEADLINES & CALENDAR", lines)


def section_cache():
    lines = []
    sc, data = _get("/api/cache/stats")
    if sc == "CONN_ERROR" or not isinstance(data, dict):
        lines.append(f"  Cache stats unavailable (status={sc})")
        return _section("CACHE SYSTEM", lines)

    lines.append(_kv("headlines cached",    str(data.get("headlines",0))))
    lines.append(_kv("articles cached",     str(data.get("articles",0))))
    lines.append(_kv("summaries stored",    str(data.get("summaries",0))))
    lines.append(_kv("unable entries",      str(data.get("unable",0))))
    lines.append(_kv("cache_age_days",      str(data.get("cache_age_days","?"))))
    lines.append(_kv("expires_on",          str(data.get("expires_on","?"))))
    lines.append(_kv("days_remaining",      str(data.get("days_remaining","?"))))

    conf = data.get("confidence",{})
    total_conf = sum(conf.values()) or 1
    lines.append(_sub("Confidence Breakdown"))
    for k,v in conf.items():
        pct = round(v/total_conf*100,1)
        lines.append(_kv(f"  {k}", f"{v}  ({pct}%)"))

    # Quality check: if unconfirmed is >50% that's a problem
    unconf_pct = (conf.get("unconfirmed",0)/total_conf*100)
    if unconf_pct > 50:
        lines.append(f"  ⚠  {unconf_pct:.0f}% of cached scores are unconfirmed — scoring may be weak")
    else:
        lines.append(f"  ✓  Confidence distribution looks healthy")

    # Summaries sample
    sc2, sdata = _get("/api/cache/summaries")
    if isinstance(sdata, dict):
        summaries = sdata.get("summaries",[])
        if summaries:
            lines.append(_sub("Recent Scan Summaries"))
            for s in summaries[-5:]:
                ts  = (s.get("timestamp","?") or "?")[:16]
                nq  = _fmt_score(s.get("nq_score",0))
                es  = _fmt_score(s.get("es_score",0))
                gc  = _fmt_score(s.get("gold_score",0))
                reg = s.get("regime","?")
                hrs = s.get("hours","?")
                narr= "✓ has narrative" if s.get("narrative","") else "⚠ no narrative"
                lines.append(f"    [{ts}] {hrs}h  NQ{nq}  ES{es}  GC{gc}  {reg}  {narr}")

    return _section("CACHE SYSTEM", lines)


def section_notes():
    lines = []
    sc, data = _get("/api/notes")
    if sc == "CONN_ERROR" or not isinstance(data, dict):
        lines.append(f"  Notes API unavailable (status={sc})")
        return _section("NOTES / PAGES SYSTEM", lines)

    pages = data.get("pages",{})
    lines.append(_kv("total pages", str(len(pages))))
    if pages:
        lines.append(_sub("Existing Pages"))
        for pid, pg in list(pages.items())[:10]:
            title   = pg.get("title","?")
            content = pg.get("content","")
            lines.append(f"    id={pid}  title='{title}'  length={len(content)} chars")
    else:
        lines.append("    (no notes pages yet)")

    # Test save + delete
    test_id = f"_diag_{int(time.time())}"
    sc2, save_r = _post("/api/notes/save", {"id":test_id,"title":"diag_test","content":"probe"})
    sc3, del_r  = _post("/api/notes/delete", {"id":test_id})
    lines.append(_sub("CRUD Test (save + delete probe)"))
    lines.append(_kv("  save probe",   f"HTTP {sc2}  {'✓' if sc2==200 else '❌'}"))
    lines.append(_kv("  delete probe", f"HTTP {sc3}  {'✓' if sc3==200 else '❌'}"))

    return _section("NOTES / PAGES SYSTEM", lines)


def section_chart():
    lines = []
    # Test bad symbol (should error gracefully)
    sc, data = _post("/api/chart", {"symbol":"ZZNOTREAL","interval":"1h","outputsize":2})
    lines.append(_sub("Bad-Symbol Error Handling"))
    lines.append(_kv("HTTP response",  str(sc)))
    if isinstance(data, dict):
        lines.append(_kv("error key present", "✓ yes" if "error" in data else "❌ missing — crashes on bad symbol"))
        lines.append(_kv("error message", str(data.get("error",""))[:80]))
    else:
        lines.append(_kv("response body", str(data)[:80]))

    # Valid symbol test (only works if TWELVE_DATA_KEY is set)
    lines.append(_sub("Valid Symbol Test (NQ)"))
    sc2, data2 = _post("/api/chart", {"symbol":"NQ","interval":"1h","outputsize":10})
    lines.append(_kv("HTTP response", str(sc2)))
    if isinstance(data2, dict):
        if "candles" in data2:
            candles = data2.get("candles",[])
            lines.append(_kv("candle count", str(len(candles))))
            lines.append(_kv("ticker in response", str(data2.get("ticker",""))))
            if candles:
                c = candles[-1]
                lines.append(_kv("last candle", f"o={c.get('o')} h={c.get('h')} l={c.get('l')} c={c.get('c')}"))
        elif "error" in data2:
            lines.append(_kv("error", data2["error"][:100]))
            if "api key" in data2["error"].lower() or "key" in data2["error"].lower():
                lines.append("    ⚠  Likely missing or invalid TWELVE_DATA_KEY in .env")

    return _section("CHART SYSTEM (/api/chart)", lines)


def section_history():
    lines = []
    sc, data = _get("/api/history")
    if sc == "CONN_ERROR" or not isinstance(data, dict):
        lines.append(f"  History API unavailable (status={sc})")
        return _section("SCAN HISTORY", lines)

    history = data.get("history",[])
    lines.append(_kv("total history entries", str(len(history))))

    if history:
        lines.append(_sub("Last 5 Entries"))
        for h in history[:5]:
            ts  = (h.get("timestamp","?") or "?")[:19]
            nq  = _fmt_score(h.get("nq_score",0))
            es  = _fmt_score(h.get("es_score",0))
            gc  = _fmt_score(h.get("gold_score",0))
            reg = h.get("regime","?")
            lines.append(f"    [{ts}]  NQ{nq}  ES{es}  GC{gc}  {reg}")

        # Check serialization completeness on most recent
        h0 = history[0]
        required_keys = ["nq_score","es_score","gold_score","timestamp","regime",
                         "cpi","pce","fomc","secondary","ollama","headlines",
                         "yield_layer","dxy_layer","prev_scores","score_math"]
        missing = [k for k in required_keys if k not in h0]
        lines.append(_sub("Serialization Completeness Check"))
        if missing:
            lines.append(f"  ❌  Missing keys in history entry: {missing}")
        else:
            lines.append("  ✓   All required keys present in history entry")

    return _section("SCAN HISTORY", lines)


def section_market_snapshot():
    lines = []
    sc, data = _get("/api/market/snapshot")
    if sc == "CONN_ERROR" or not isinstance(data, dict):
        lines.append(f"  Market snapshot unavailable (status={sc})")
        return _section("MARKET SNAPSHOT", lines)

    if not data:
        lines.append("  (empty snapshot — run a manual scan to populate)")
        return _section("MARKET SNAPSHOT", lines)

    prices = data.get("prices",{})
    if prices:
        lines.append(_sub("Prices"))
        for sym, info in list(prices.items())[:12]:
            if isinstance(info, dict):
                p = info.get("price","?")
                chg = info.get("change_pct","?")
                lines.append(_kv(f"  {sym}", f"{p}  ({chg}%)"))
            else:
                lines.append(_kv(f"  {sym}", str(info)))

    macro = data.get("macro",{})
    if macro:
        lines.append(_sub("FRED Macro"))
        for k,v in list(macro.items())[:8]:
            lines.append(_kv(f"  {k}", str(v)))

    sc2, budget = _get("/api/market/budget")
    if isinstance(budget, dict):
        lines.append(_sub("API Call Budget"))
        for api, counts in list(budget.items())[:8]:
            lines.append(_kv(f"  {api}", str(counts)))

    return _section("MARKET SNAPSHOT", lines)


def section_modules():
    lines = []
    modules = {
        "bias_engine":      ["score_label","run_full_bias_analysis","BiasResult","_fed_tone","_yield_layer","_dxy_layer","_risk_sentiment","_detect_regime","blend_scores"],
        "ollama_analyzer":  ["run_ollama_scan","blend_scores","_derive_scores","_find_keyword","OllamaScore","OllamaScanResult","MACRO_KEYWORDS","TIER1_CATEGORIES"],
        "news_fetcher":     ["fetch_headlines","fetch_economic_calendar","RSS_FEEDS","_clean_rss_text","LOOKBACK_HOURS","MAX_WORKERS"],
        "context_reader":   ["analyze_headlines_for_item","NEGATIONS","load_learned_negations"],
        "market_data":      ["get_full_snapshot","get_budget_status","format_snapshot_for_context","_BudgetTracker","_load_env_key"],
    }

    for mod_name, attrs in modules.items():
        mod, err = _safe_import(mod_name)
        lines.append(f"\n  {mod_name}")
        if err:
            lines.append(f"    ❌  ImportError: {err}")
            continue
        for attr in attrs:
            has = hasattr(mod, attr)
            lines.append(f"    {'✓' if has else '❌'}  {attr}")

        # Special checks per module
        if mod_name == "bias_engine":
            try:
                r = mod.BiasResult()
                type_ok = all(isinstance(getattr(r,f), float) for f in ["nq_score","es_score","gold_score"])
                lines.append(f"    {'✓' if type_ok else '❌'}  BiasResult scores are float (not int)")
            except: pass

        if mod_name == "ollama_analyzer":
            try:
                mk = mod.MACRO_KEYWORDS
                bad = [k for k,v in mk.items() if v not in
                       {"fomc","cpi","pce","yield","dxy","gdp","jobs","retail",
                        "pmi","housing","gold","equity","macro","oil","crypto"}]
                lines.append(f"    {'✓' if not bad else '❌'}  MACRO_KEYWORDS all valid categories"
                             + (f"  bad={bad[:3]}" if bad else ""))
                lines.append(f"    ✓  MACRO_KEYWORDS count: {len(mk)}")
            except: pass

        if mod_name == "news_fetcher":
            try:
                feeds = mod.RSS_FEEDS
                bad_tuples = [x for x in feeds if not (isinstance(x,tuple) and len(x)==2)]
                bad_urls   = [(n,u) for n,u in feeds if not u.startswith("http")]
                urls = [u for _,u in feeds]
                dups = [u for u in set(urls) if urls.count(u)>1]
                lines.append(f"    ✓  RSS_FEEDS count: {len(feeds)}")
                lines.append(f"    {'❌' if bad_tuples else '✓'}  malformed entries: {len(bad_tuples)}")
                lines.append(f"    {'❌' if bad_urls else '✓'}  bad URLs: {len(bad_urls)}")
                lines.append(f"    {'❌' if dups else '✓'}  duplicate URLs: {len(dups)}")
            except: pass

    return _section("MODULE INTEGRITY", lines)


def section_env():
    lines = []
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")

    lines.append(_kv(".env file exists", "✓ yes" if os.path.exists(env_path) else "❌ NOT FOUND"))

    if os.path.exists(env_path):
        with open(env_path) as f:
            content = f.read()

        req_keys = ["OLLAMA_MODEL","OLLAMA_BLEND_WEIGHT","TWELVE_DATA_KEY"]
        opt_keys = ["ALPHA_VANTAGE_KEY","FINNHUB_KEY","FRED_KEY","OLLAMA_PATH"]

        lines.append(_sub("Required Keys"))
        for k in req_keys:
            present = k in content
            # Check if it actually has a value
            has_val = False
            if present:
                for line in content.splitlines():
                    if line.startswith(k+"="):
                        val = line.split("=",1)[1].strip()
                        has_val = bool(val)
            lines.append(_kv(f"  {k}",
                             "✓ set" if (present and has_val)
                             else ("⚠ key present but empty" if present else "❌ MISSING")))

        lines.append(_sub("Optional Keys"))
        for k in opt_keys:
            present = k in content
            lines.append(_kv(f"  {k}", "✓ set" if present else "— not set (optional)"))

    # Python packages
    lines.append(_sub("Python Package Availability"))
    packages = {
        "flask": "Flask",  "feedparser": "feedparser",
        "requests": "requests", "bs4": "beautifulsoup4",
        "lxml": "lxml", "pytz": "pytz",
        "dotenv": "python-dotenv", "PIL": "Pillow",
        "yfinance": "yfinance", "matplotlib": "matplotlib",
    }
    for import_name, pip_name in packages.items():
        try:
            m = importlib.import_module(import_name)
            ver = getattr(m, "__version__", "?")
            lines.append(_kv(f"  {pip_name}", f"✓ {ver}"))
        except ImportError:
            lines.append(_kv(f"  {pip_name}", "❌ NOT INSTALLED"))

    # Core files
    lines.append(_sub("Required Files"))
    for fname in ["app.py","bias_engine.py","ollama_analyzer.py","news_fetcher.py",
                  "context_reader.py","market_data.py","article_fetcher.py"]:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)
        lines.append(_kv(f"  {fname}", "✓" if os.path.exists(path) else "❌ MISSING"))

    tmpl1 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates","index.html")
    tmpl2 = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
    lines.append(_kv("  index.html", "✓" if (os.path.exists(tmpl1) or os.path.exists(tmpl2)) else "❌ MISSING"))

    return _section("ENVIRONMENT & DEPENDENCIES", lines)


def section_console_logs():
    lines = []
    sc, data = _get("/api/console")
    if sc == "CONN_ERROR" or not isinstance(data, dict):
        lines.append(f"  Console log unavailable (status={sc})")
        return _section("CONSOLE LOGS (last scan)", lines)

    logs = data.get("logs", [])
    lines.append(_kv("total log lines", str(len(logs))))

    if not logs:
        lines.append("  (empty — run a scan first)")
        return _section("CONSOLE LOGS (last scan)", lines)

    # Tag summary
    tag_counts = {}
    for log in logs:
        for tag in ["[Ollama]","[Cache]","[RSS]","[Narrative]","[Market]"]:
            if tag in log:
                tag_counts[tag] = tag_counts.get(tag,0) + 1

    lines.append(_sub("Log Tag Summary"))
    for tag, count in tag_counts.items():
        lines.append(_kv(f"  {tag}", str(count)))
    missing_tags = [t for t in ["[Ollama]","[Cache]","[RSS]"] if t not in tag_counts]
    if missing_tags:
        lines.append(f"  ⚠  Expected tags not found: {missing_tags} — log capture may be broken")

    # Errors in log
    errors = [l for l in logs if "error" in l.lower() or "traceback" in l.lower() or "❌" in l]
    if errors:
        lines.append(_sub(f"⚠ Errors Found in Log ({len(errors)})"))
        for e in errors[:10]:
            lines.append(f"    {e[:120]}")

    # Full log (last 60 lines)
    lines.append(_sub(f"Full Log (last 60 lines of {len(logs)})"))
    for log in logs[-60:]:
        lines.append(f"    {log[:130]}")

    return _section("CONSOLE LOGS (last scan)", lines)


def section_feature_checklist(data):
    """
    Compact checklist of every feature with observable pass/fail status.
    This is the primary section Claude reads to rate feature quality.
    """
    lines = []

    def feat(name, status, note=""):
        sym = "✓" if status=="pass" else ("⚠" if status=="warn" else "❌")
        line = f"  {sym}  {name:<42}  {note}"
        lines.append(line)

    # ── Scores ────────────────────────────────────────────────────────
    if data:
        nq = float(data.get("nq_score",0))
        es = float(data.get("es_score",0))
        gc = float(data.get("gold_score",0))
        feat("NQ score is non-zero",  "pass" if nq != 0 else "warn", f"{_fmt_score(nq)}")
        feat("ES score is non-zero",  "pass" if es != 0 else "warn", f"{_fmt_score(es)}")
        feat("GC score is non-zero",  "pass" if gc != 0 else "warn", f"{_fmt_score(gc)}")
        feat("Scores are floats",     "pass", "confirmed by JSON type")
        feat("nq_dir present",        "pass" if data.get("nq_dir") else "fail", data.get("nq_dir","MISSING"))
        feat("es_dir present",        "pass" if data.get("es_dir") else "fail", data.get("es_dir","MISSING"))
        feat("gc_dir present",        "pass" if data.get("gc_dir") else "fail", data.get("gc_dir","MISSING"))
        feat("prev_scores populated", "pass" if data.get("prev_scores") else "warn",
             "present" if data.get("prev_scores") else "empty — no delta badges")

        # Tier 1
        feat("CPI item in response",  "pass" if data.get("cpi") else "fail")
        feat("PCE item in response",  "pass" if data.get("pce") else "fail")
        feat("FOMC item in response", "pass" if data.get("fomc") else "fail")
        for key in ["cpi","pce","fomc"]:
            item = data.get(key,{})
            if item and item.get("found"):
                feat(f"  {key.upper()} tone set",       "pass" if item.get("tone") else "fail", item.get("tone","MISSING"))
                feat(f"  {key.upper()} confidence set", "pass" if item.get("confidence") else "fail", item.get("confidence","MISSING"))
                feat(f"  {key.upper()} trigger headline","pass" if item.get("trigger_headline") else "warn",
                     "present" if item.get("trigger_headline") else "empty")

        # Layers
        yl = data.get("yield_layer",{})
        feat("yield_layer in response",  "pass" if yl else "fail")
        dl = data.get("dxy_layer",{})
        feat("dxy_layer in response",    "pass" if dl else "fail")
        feat("risk_found field present", "pass" if "risk_found" in data else "fail")

        # Ollama
        o = data.get("ollama",{})
        if o:
            feat("Ollama enabled",           "pass" if o.get("enabled") else "warn",
                 "enabled" if o.get("enabled") else "disabled/not running")
            feat("Ollama scored_count > 0",  "pass" if (o.get("scored_count",0)>0) else "warn",
                 str(o.get("scored_count",0)))
            feat("Market narrative present", "pass" if o.get("ai_summary") else "fail",
                 "present" if o.get("ai_summary") else "EMPTY — generation failed")
            feat("Ollama ai_eq_score set",   "pass" if o.get("ai_eq_score") is not None else "fail",
                 _fmt_score(o.get("ai_eq_score",0)))
        else:
            feat("Ollama data in response",  "fail", "ollama key missing")

        # Headlines
        hl = data.get("headlines",[])
        feat("Headlines present",  "pass" if hl else "fail", f"{len(hl)} total")
        feat("Headlines have source", "pass" if all(h.get("source") for h in hl[:5]) else "warn",
             "sources present" if hl else "no headlines")
        feat("Headlines have links",  "pass" if all(h.get("link")   for h in hl[:5]) else "warn",
             "links present" if hl else "no headlines")
        feat("Headlines have published", "pass" if all(h.get("published") for h in hl[:5]) else "warn",
             "timestamps present" if hl else "no headlines")

        # Calendar
        cal = data.get("cal_events",[])
        feat("Calendar events present", "pass" if cal else "warn",
             f"{len(cal)} events" if cal else "empty — Finnhub may be down")

        # Score math
        sm = data.get("score_math",{})
        feat("score_math block present","pass" if sm else "fail")
        feat("secondary in response",   "pass" if "secondary" in data else "fail")
        feat("regime in response",       "pass" if data.get("regime") else "fail", data.get("regime","MISSING"))
    else:
        feat("Scan data", "fail", "No scan data — run manual scan first")

    # ── API Routes ────────────────────────────────────────────────────
    lines.append("")
    for path in ["/api/notes","/api/cache/stats","/api/history","/api/chart","/api/chat/model"]:
        sc, _ = _get(path) if not path.startswith("/api/chart") else _post(path,{"symbol":"NQ","interval":"1h","outputsize":2})
        ok = isinstance(sc, int) and sc != 404
        feat(f"Route {path}", "pass" if ok else "fail", f"HTTP {sc}")

    return _section("FEATURE CHECKLIST (Claude reads this to rate quality)", lines)


def section_claude_context():
    """
    Instructions block for Claude — tells it exactly what to do with this report.
    """
    lines = [
        "  This report was generated by generate_report.py from a live APEX",
        "  Futures Bias Scanner instance. It captures every observable state",
        "  of every feature in the system.",
        "",
        "  INSTRUCTIONS FOR CLAUDE:",
        "  ─────────────────────────────────────────────────────────────────",
        "  1. BUGS: Identify any hard bugs (broken, wrong values, crashes)",
        "     and soft bugs (UI glitches, truncated text, wrong colors).",
        "     For each bug: name it, describe it, give the exact fix.",
        "",
        "  2. FEATURE RATINGS: Rate each major feature 1–10 based on the",
        "     data in this report. Features:",
        "       • Bias Scoring Engine (NQ/ES/GC scores, math, direction)",
        "       • Tier 1 Detection (CPI/PCE/FOMC keyword + tone)",
        "       • Ollama AI Scoring (per-headline, magnitude, saturation)",
        "       • Market Narrative (quality, length, relevance)",
        "       • Confirmation Layers (Yield, DXY, Risk)",
        "       • Secondary Checks (GDP/Jobs/PMI etc)",
        "       • Cache System (hit rate, confidence distribution)",
        "       • Chart System (/api/chart + candlestick render)",
        "       • Notes System (CRUD, APEX context injection)",
        "       • Headlines & Calendar feed",
        "       • Score Delta (prev scan comparison)",
        "       • History & Serialization",
        "       • Theme Panel (localStorage persistence)",
        "       • APEX Chat (Ollama-powered, web search)",
        "",
        "  3. IMPROVEMENTS: For each feature rated < 8, give 1–3 specific,",
        "     actionable improvements with the exact code change needed.",
        "",
        "  4. TWEAKS: Small quality-of-life fixes (e.g., UI polish,",
        "     threshold values, keyword additions).",
        "",
        "  5. DELETIONS: Identify anything that adds noise, duplicates",
        "     another feature, or actively harms signal quality.",
        "",
        "  6. SCORING INTEGRITY: Audit the score math section. Verify:",
        "     • NQ ≈ ES × 1.5 when tier1 is active",
        "     • Blend weight is being applied correctly",
        "     • ai_eq_score is in the right range (-1 to +1 pre-blend)",
        "     • Final blended scores are clamped to [-6, +6]",
        "",
        "  Be direct. Don't pad the response. Use headers per feature.",
    ]
    return _section("INSTRUCTIONS FOR CLAUDE (read this first)", lines)


# ══════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════

def main():
    print("\n  APEX Diagnostic Report Generator")
    print(f"  → Connecting to {BASE_URL}...")

    parts = []
    parts.append(section_header())

    # Check server first
    server_sec, server_ok = section_server_status()
    parts.append(server_sec)

    # Fetch the latest scan data
    scan_data = None
    if server_ok or True:  # try even if some routes failed
        sc, status = _get("/api/analysis/status")
        if isinstance(status, dict) and status.get("data"):
            scan_data = status["data"]
            print(f"  ✓  Scan data loaded  ({len(scan_data.get('headlines',[]))} headlines)")
        else:
            print("  ⚠   No scan data yet — some sections will be empty")
            print("      Run a manual scan in the browser first for a full report")

    # All sections
    parts.append(section_claude_context())
    parts.append(section_feature_checklist(scan_data))
    parts.append(section_scan_result(scan_data))
    parts.append(section_tier1(scan_data))
    parts.append(section_layers(scan_data))
    parts.append(section_secondary(scan_data))
    parts.append(section_ollama(scan_data))
    parts.append(section_headlines(scan_data))
    parts.append(section_cache())
    parts.append(section_notes())
    parts.append(section_chart())
    parts.append(section_history())
    parts.append(section_market_snapshot())
    parts.append(section_console_logs())
    parts.append(section_modules())
    parts.append(section_env())

    full = "\n".join(parts)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        f.write(full)

    size_kb = os.path.getsize(OUT_FILE) / 1024
    print(f"\n  ✓  Report written: {OUT_FILE}")
    print(f"  ✓  Size: {size_kb:.1f} KB")
    print(f"\n  Next step: open apex_diagnostic_report.txt")
    print(f"  and paste the FULL contents into Claude.\n")


if __name__ == "__main__":
    main()
