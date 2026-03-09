"""
embed_builder.py v3.0 — Discord embeds from BiasResult.
- All Gemini references replaced with Ollama
- AI score format fixed (float, not int)
- ai_eq_score / ai_gold_score sourced from ollama_result
"""

import discord
from bias_engine import BiasResult, score_label

# Keywords used to filter relevant headlines for the events embed
_EVENTS_FILTER_KW = [
    "cpi","pce","fed","fomc","powell","inflation","rate","gdp",
    "jobs","claims","pmi","ism","retail","housing","gold",
    "yield","treasury","10-year","dxy","dollar"
]

BULL_COLOR = 0x00C853
BEAR_COLOR = 0xFF1744
NEUT_COLOR = 0xFFAB00


def _dot(score):
    if score > 0: return "\U0001f7e2"
    if score < 0: return "\U0001f534"
    return "\u26aa"

def _arrow(score):
    if score > 0: return "\u2191"
    if score < 0: return "\u2193"
    return "\u2192"

def _sign(n):
    return f"+{n}" if n > 0 else str(n)

def _found_str(found):
    return "\u2705 YES" if found else "\u274c NO "

def _regime_emoji(regime):
    return {
        "RATE_CUT": "\u2702\ufe0f",
        "HAWKISH":  "\U0001f985",
        "NEUTRAL":  "\u2696\ufe0f",
    }.get(regime, "\u2696\ufe0f")

def _tier1_result_line(item):
    if not item.found:
        return f"\u274c {item.name}: NOT FOUND"
    tone_emoji = {
        "Bullish": "\U0001f7e2", "Bearish": "\U0001f534", "Neutral": "\u26aa",
        "Dovish":  "\U0001f7e2", "Hawkish": "\U0001f534",
    }.get(item.tone, "\u26aa")
    if item.name == "FOMC/Powell/Fed":
        return (f"\u2705 {item.name}: {tone_emoji} {item.tone} | kw: `{item.keyword}` "
                f"| EQ{_arrow(item.eq_score)} Gold{_arrow(item.gold_score)}")
    else:
        dtag = "A<F" if item.eq_score > 0 else ("A>F" if item.eq_score < 0 else "A=F")
        return f"\u2705 {item.name}: {dtag} | {item.note} | EQ{_arrow(item.eq_score)} Gold{_arrow(item.gold_score)}"


def build_bias_embed(r):
    nq_dir, nq_conf = score_label(r.nq_score)
    es_dir, es_conf = score_label(r.es_score)
    gc_dir, gc_conf = score_label(r.gold_score)
    color = BULL_COLOR if r.nq_score > 0 else (BEAR_COLOR if r.nq_score < 0 else NEUT_COLOR)
    ts    = r.timestamp.strftime("%Y-%m-%d %H:%M UTC")
    embed = discord.Embed(title="\U0001f4ca  FUTURES NEWS BIAS  v3.0", color=color)
    embed.set_footer(text=f"\u26a0\ufe0f Macro context only \u2014 not a trade signal  \u2022  {ts}")

    lines = [
        f"{_dot(r.nq_score)} **NQ:** {nq_dir} ({nq_conf}) `{_sign(r.nq_score)}`",
        f"{_dot(r.es_score)} **ES:** {es_dir} ({es_conf}) `{_sign(r.es_score)}`",
        f"{_dot(r.gold_score)} **GC:** {gc_dir} ({gc_conf}) `{_sign(r.gold_score)}`",
    ]
    embed.add_field(name="\u2500" * 28, value="\n".join(lines), inline=False)

    t1_lines = []
    for item in [r.cpi, r.pce, r.fomc]:
        if item.found:
            if item.name == "FOMC/Powell/Fed":
                tone_e = "\U0001f7e2" if item.tone == "Dovish" else ("\U0001f534" if item.tone == "Hawkish" else "\u26aa")
                t1_lines.append(
                    f"\U0001f534 **FED** | {tone_e} {item.tone} | kw:`{item.keyword}` "
                    f"| EQ{_arrow(item.eq_score)} Gold{_arrow(item.gold_score)}"
                )
            else:
                short = item.name.split("/")[0]
                dtag  = "A<F" if item.eq_score > 0 else ("A>F" if item.eq_score < 0 else "A=F")
                mag   = abs(item.eq_score)
                t1_lines.append(
                    f"\U0001f534 **{short}** | {dtag} (mag:{mag}) \u2192 "
                    f"EQ{_arrow(item.eq_score)} Gold{_arrow(item.gold_score)}"
                )
        else:
            short = item.name.split("/")[0]
            t1_lines.append(f"\u26ab **{short}** | Not found")
    embed.add_field(name="\U0001f534 TIER 1 \u2014 MACRO",
                    value="\n".join(t1_lines) if t1_lines else "_No Tier 1 events_",
                    inline=False)

    rate_e   = "\U0001f4c9" if r.rate_direction == "\u2193" else ("\U0001f4c8" if r.rate_direction == "\u2191" else "\U0001f4ca")
    risk_str = ("\U0001f7e2 ON" if r.risk_on else "\U0001f534 OFF") if r.risk_found else "\u26ab \u2014"
    conf_str = "confirm \u2705" if r.risk_confirms else "diverge \u26a0\ufe0f"
    embed.add_field(
        name="\U0001f4c9 RATES  \u2022  \U0001f30d RISK",
        value=(f"{rate_e} **Cuts:** {r.rate_direction}  |  {r.rate_reason}\n"
               f"\U0001f30d **Risk:** {risk_str}  |  Vol: {r.volatility}  |  Bias: {conf_str}"),
        inline=False,
    )

    layer_lines = []
    yl = r.yield_layer
    if yl.found:
        ye      = "\U0001f4c8" if yl.direction == "\u2191" else "\U0001f4c9"
        div_tag = " \u26a0\ufe0f DIVERGES" if yl.diverges else " \u2705 confirms"
        layer_lines.append(
            f"{ye} **10yr Yield:** {yl.direction} | kw:`{yl.keyword}` "
            f"| EQ{_arrow(yl.eq_effect)} Gold{_arrow(yl.gold_effect)}{div_tag}"
        )
    else:
        layer_lines.append("\U0001f4ca **10yr Yield:** \u26ab No signal")
    dl = r.dxy_layer
    if dl.found:
        layer_lines.append(
            f"\U0001f4b5 **DXY:** {dl.direction} | kw:`{dl.keyword}` "
            f"| EQ{_arrow(dl.eq_effect)} Gold{_arrow(dl.gold_effect)}"
        )
    else:
        layer_lines.append("\U0001f4b5 **DXY:** \u26ab No signal")
    embed.add_field(name="\U0001f4d0 YIELD  \u2022  DXY  (confirmation layers)",
                    value="\n".join(layer_lines), inline=False)

    reg_e = _regime_emoji(r.regime)
    embed.add_field(name=f"{reg_e} MACRO REGIME",
                    value=f"**{r.regime}** \u2014 {r.regime_note}", inline=False)

    found_sec = [s for s in r.secondary if s.found]
    if not r.tier1_active and found_sec:
        sec_lines = []
        for s in found_sec:
            tone_e = "\U0001f7e2" if s.eq_score > 0 else ("\U0001f534" if s.eq_score < 0 else "\u26aa")
            sec_lines.append(
                f"\U0001f7e1 **{s.name}** | {tone_e} {s.tone} \u2192 "
                f"EQ{_arrow(s.eq_score)} Gold{_arrow(s.gold_score)}"
            )
        embed.add_field(name="\U0001f7e1 SECONDARY (No Tier 1 Active)",
                        value="\n".join(sec_lines), inline=False)
    elif r.tier1_active:
        embed.add_field(name="\U0001f7e1 SECONDARY",
                        value="\u26a0\ufe0f Tier 1 active \u2014 secondary suppressed",
                        inline=False)
    else:
        embed.add_field(name="\U0001f7e1 SECONDARY", value="\u26ab None detected", inline=False)

    # ── Ollama AI section ─────────────────────────────────────────────────────
    g = getattr(r, "ollama_result", None)
    if g and getattr(r, "ollama_enabled", False):
        ai_eq_tag  = f"{'+' if g.ai_eq_score >= 0 else ''}{g.ai_eq_score:.2f}"
        ai_gc_tag  = f"{'+' if g.ai_gold_score >= 0 else ''}{g.ai_gold_score:.2f}"
        scored_ct  = sum(1 for s in g.scores if s.eq_score != 0 or s.gold_score != 0)
        rss_ct     = sum(1 for s in g.scores if getattr(s,"article_src","") == "rss_body")
        ai_lines   = [
            f"\U0001f999 **AI EQ avg:** `{ai_eq_tag}`  |  **AI GC avg:** `{ai_gc_tag}`  "
            f"|  {scored_ct}/{len(g.scores)} scored" +
            (f"  |  {rss_ct} via RSS" if rss_ct else ""),
        ]
        if g.ai_summary:
            summary = g.ai_summary[:300] + "\u2026" if len(g.ai_summary) > 300 else g.ai_summary
            ai_lines.append(f"\u2139\ufe0f {summary}")
        top = sorted(g.scores, key=lambda s: abs(s.eq_score)+abs(s.gold_score), reverse=True)[:3]
        for s in top:
            if abs(s.eq_score) >= 1 or abs(s.gold_score) >= 1:
                conf_e   = {"high":"\U0001f7e2","medium":"\U0001f7e1","low":"\u26aa"}.get(s.confidence, "\u26aa")
                hl_short = s.headline[:55] + "\u2026" if len(s.headline) > 55 else s.headline
                ai_lines.append(
                    f"{conf_e} EQ`{s.eq_score:+.2f}` GC`{s.gold_score:+.2f}` \u2014 _{hl_short}_"
                )
        embed.add_field(name="\U0001f999 OLLAMA AI ANALYSIS",
                        value="\n".join(ai_lines) if ai_lines else "_No AI signals_",
                        inline=False)
    elif g and g.error:
        embed.add_field(name="\U0001f999 OLLAMA AI",
                        value=f"\u26ab Disabled: {g.error[:120]}",
                        inline=False)

    return embed


def build_why_embed(r):
    embeds = []
    ts = r.timestamp.strftime("%Y-%m-%d %H:%M UTC")

    e1 = discord.Embed(title="\U0001f534  TIER 1 \u2014 FULL CHECKLIST", color=0xFF6B35)
    e1.set_footer(text=f"\u26a0\ufe0f Context only \u2014 not a trade signal  \u2022  {ts}")
    for item in [r.cpi, r.pce, r.fomc]:
        val = _tier1_result_line(item)
        if item.found:
            mag   = abs(item.eq_score)
            nq_t1 = round(item.eq_score * 2 * 1.5)
            es_t1 = item.eq_score * 2
            val  += f"\n`Magnitude: \u00b1{mag} | ES: {_sign(es_t1)} (\u00d72) | NQ: {_sign(nq_t1)} (\u00d73=\u00d72\u00d71.5)`"
        e1.add_field(name=f"{'  \u2705' if item.found else '\u274c'} {item.name}",
                     value=val, inline=False)
    rate_e = "\U0001f4c9" if r.rate_direction == "\u2193" else ("\U0001f4c8" if r.rate_direction == "\u2191" else "\U0001f4ca")
    e1.add_field(name="\U0001f4c9 RATE EXPECTATIONS",
                 value=f"{rate_e} Cuts: **{r.rate_direction}**\n\u2514 {r.rate_reason}",
                 inline=False)
    reg_e = _regime_emoji(r.regime)
    e1.add_field(name=f"{reg_e} MACRO REGIME DETECTED",
                 value=f"**{r.regime}**\n\u2514 {r.regime_note}", inline=False)
    embeds.append(e1)

    e2 = discord.Embed(title="\U0001f4d0  CONFIRMATION LAYERS + SECONDARY DATA", color=0x0288D1)
    e2.set_footer(text=f"\u26a0\ufe0f Context only \u2014 not a trade signal  \u2022  {ts}")
    yl = r.yield_layer
    if yl.found:
        ye      = "\U0001f4c8" if yl.direction == "\u2191" else "\U0001f4c9"
        div_str = "\u26a0\ufe0f DIVERGES from equity bias" if yl.diverges else "\u2705 Confirms equity bias"
        e2.add_field(name=f"{ye} 10-YEAR TREASURY YIELD",
                     value=(f"Direction: **{yl.direction}** | Keyword: `{yl.keyword}`\n"
                            f"EQ effect: {_sign(yl.eq_effect)} | Gold effect: {_sign(yl.gold_effect)}\n"
                            f"Bias check: {div_str}"), inline=False)
    else:
        e2.add_field(name="\U0001f4ca 10-YEAR TREASURY YIELD",
                     value="\u26ab No yield signal detected", inline=False)
    dl = r.dxy_layer
    if dl.found:
        e2.add_field(name="\U0001f4b5 DXY / DOLLAR INDEX",
                     value=(f"Direction: **{dl.direction}** | Keyword: `{dl.keyword}`\n"
                            f"EQ effect: {_sign(dl.eq_effect)} | Gold effect: {_sign(dl.gold_effect)}"),
                     inline=False)
    else:
        e2.add_field(name="\U0001f4b5 DXY / DOLLAR INDEX",
                     value="\u26ab No dollar signal detected", inline=False)
    fut_str = "\U0001f7e2 Green" if r.risk_on else "\U0001f534 Red"
    e2.add_field(name="\U0001f30d RISK SENTIMENT (confirmation only)",
                 value=(f"Found: {_found_str(r.risk_found)}\nFutures: {fut_str}\n"
                        f"Volatility: {r.volatility}\n"
                        f"Bias effect: {'Strengthens \u2705' if r.risk_confirms else 'Weakens \u26a0\ufe0f'}"),
                 inline=False)
    sec_lines = []
    for s in r.secondary:
        tone_e = "\U0001f7e2" if s.eq_score > 0 else ("\U0001f534" if s.eq_score < 0 else "\u26aa")
        line   = f"{'  \u2705' if s.found else '\u274c'} **{s.name}**"
        if s.found:
            line += f" | {tone_e} {s.tone} \u2192 EQ{_arrow(s.eq_score)} Gold{_arrow(s.gold_score)}"
            if r.tier1_active:
                line += " _(suppressed)_"
        sec_lines.append(line)
    e2.add_field(name="\U0001f7e1 SECONDARY DATA",
                 value="\n".join(sec_lines) if sec_lines else "_None_", inline=False)
    nq_dir, nq_conf = score_label(r.nq_score)
    es_dir, es_conf = score_label(r.es_score)
    gc_dir, gc_conf = score_label(r.gold_score)
    e2.add_field(name="\U0001f4d0 FINAL SCORES",
                 value=(f"**NQ:** {_sign(r.nq_score)} \u2192 {nq_dir} ({nq_conf})\n"
                        f"**ES:** {_sign(r.es_score)} \u2192 {es_dir} ({es_conf})\n"
                        f"**GC:** {_sign(r.gold_score)} \u2192 {gc_dir} ({gc_conf})\n"
                        f"_NQ Tier 1: \u00d73 (\u00d72\u00d71.5) | ES Tier 1: \u00d72_"),
                 inline=False)
    embeds.append(e2)
    return embeds


def _safe_field(lines, limit=1020):
    out = ""
    for idx, line in enumerate(lines):
        candidate = out + line + "\n"
        if len(candidate) > limit:
            remaining = len(lines) - idx
            out += f"_...+{remaining} more_"
            break
        out = candidate
    return out.strip() or "_None_"


def build_events_embed(r):
    ts    = r.timestamp.strftime("%Y-%m-%d %H:%M UTC")
    embed = discord.Embed(title="\U0001f4c5  ECONOMIC EVENTS DETECTED", color=0x7B1FA2)
    embed.set_footer(text=f"Scanning last 36h  \u2022  {ts}")
    if r.cal_events:
        cal_lines = []
        for ev in r.cal_events[:20]:
            act  = ev.get("actual",   "\u2014") or "\u2014"
            fcst = ev.get("forecast", "\u2014") or "\u2014"
            cal_lines.append(f"\u2022 **{ev['event'][:38]}** | A:{act} F:{fcst}")
        embed.add_field(name="\U0001f4cb Calendar Events",
                        value=_safe_field(cal_lines), inline=False)
    else:
        embed.add_field(name="\U0001f4cb Calendar Events",
                        value="_No calendar data scraped_", inline=False)
    rel_heads = [h for h in r.headlines
                 if any(kw in h["title"].lower() for kw in _EVENTS_FILTER_KW)][:20]
    if rel_heads:
        hlines = [f"\u2022 {h['title'][:55]} _({h['source'][:18]})_" for h in rel_heads]
        embed.add_field(name="\U0001f4f0 Relevant Headlines",
                        value=_safe_field(hlines[:10]), inline=False)
        if hlines[10:]:
            embed.add_field(name="\U0001f4f0 Headlines (cont.)",
                            value=_safe_field(hlines[10:]), inline=False)
    else:
        embed.add_field(name="\U0001f4f0 Relevant Headlines",
                        value="_None detected_", inline=False)
    return embed
