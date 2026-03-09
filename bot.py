"""
Futures News Bias Bot v2.1 — Discord
NQ | ES | GC — Macro context only. No trade execution.

Hosting on your own PC:
  1. Edit the .env file with your token and channel ID
  2. Double-click FuturesBiasBot.exe  (or: python bot.py)
"""

import asyncio
import os
import sys
import discord
from discord.ext import commands, tasks
from discord import app_commands
from datetime import datetime, time
import pytz
from dotenv import load_dotenv

# Load .env from same directory as the script/exe
if getattr(sys, 'frozen', False):
    base_dir = os.path.dirname(sys.executable)
else:
    base_dir = os.path.dirname(os.path.abspath(__file__))

load_dotenv(os.path.join(base_dir, ".env"))

# Windows event loop fix — must be set before anything else async
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from bias_engine import run_full_bias_analysis
from embed_builder import build_bias_embed, build_why_embed, build_events_embed

# ── Config ────────────────────────────────────────────────────────────────────
TOKEN      = os.getenv("DISCORD_TOKEN", "")
CHANNEL_ID = int(os.getenv("BIAS_CHANNEL_ID", "0"))
DAILY_HOUR = int(os.getenv("DAILY_POST_HOUR", "7"))
DAILY_MIN  = int(os.getenv("DAILY_POST_MIN", "0"))
DAILY_TIME = time(hour=DAILY_HOUR, minute=DAILY_MIN, tzinfo=pytz.timezone("America/New_York"))

if not TOKEN:
    print("[ERROR] DISCORD_TOKEN not set. Please edit your .env file.")
    input("Press Enter to exit...")
    sys.exit(1)

# ── Bot setup ─────────────────────────────────────────────────────────────────
intents = discord.Intents.default()
bot     = commands.Bot(command_prefix="!", intents=intents)
tree    = bot.tree

ANALYSIS_TIMEOUT = 300  # seconds


async def _safe_analysis(hours=None):
    if hours is not None:
        return await asyncio.wait_for(
            asyncio.to_thread(run_full_bias_analysis, hours),
            timeout=ANALYSIS_TIMEOUT
        )
    return await asyncio.wait_for(
        asyncio.to_thread(run_full_bias_analysis),
        timeout=ANALYSIS_TIMEOUT
    )


# ── Time-window button view ────────────────────────────────────────────────────

class TimeWindowView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=600)

    async def _run_and_reply(self, interaction: discord.Interaction, hours: int):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await _safe_analysis(hours)
            embed  = build_bias_embed(result)
            embed.title = f"📊  FUTURES NEWS BIAS  —  {hours}h WINDOW"
            await interaction.followup.send(embed=embed, ephemeral=True)
        except asyncio.TimeoutError:
            await interaction.followup.send(
                "⏰ Analysis timed out. RSS feeds may be slow. Try again in a moment.",
                ephemeral=True
            )
        except Exception as e:
            await interaction.followup.send(f"❌ Error during analysis: {e}", ephemeral=True)

    @discord.ui.button(label="48h", style=discord.ButtonStyle.secondary, emoji="📆")
    async def btn_48h(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._run_and_reply(interaction, 48)

    @discord.ui.button(label="24h", style=discord.ButtonStyle.primary, emoji="🕒")
    async def btn_24h(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._run_and_reply(interaction, 24)

    @discord.ui.button(label="6h", style=discord.ButtonStyle.success, emoji="⚡")
    async def btn_6h(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._run_and_reply(interaction, 6)

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


# ── Slash Commands ─────────────────────────────────────────────────────────────

@tree.command(name="bias", description="Show current futures macro bias card")
async def slash_bias(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        result = await _safe_analysis()
        embed  = build_bias_embed(result)
        view   = TimeWindowView()
        await interaction.followup.send(embed=embed, view=view)
    except asyncio.TimeoutError:
        await interaction.followup.send("⏰ Analysis timed out. RSS feeds may be slow.")
    except Exception as e:
        await interaction.followup.send(f"❌ Error: {e}")


@tree.command(name="why", description="Show full checklist breakdown for current bias")
async def slash_why(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        result = await _safe_analysis()
        embeds = build_why_embed(result)
        await interaction.followup.send(embeds=embeds)
    except asyncio.TimeoutError:
        await interaction.followup.send("⏰ Analysis timed out. RSS feeds may be slow.")
    except Exception as e:
        await interaction.followup.send(f"❌ Error: {e}")


@tree.command(name="events", description="Show today's economic events found in feeds")
async def slash_events(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    try:
        result = await _safe_analysis()
        embed  = build_events_embed(result)
        await interaction.followup.send(embed=embed)
    except asyncio.TimeoutError:
        await interaction.followup.send("⏰ Analysis timed out. RSS feeds may be slow.")
    except Exception as e:
        await interaction.followup.send(f"❌ Error: {e}")


# ── Scheduled daily post ───────────────────────────────────────────────────────

@tasks.loop(time=DAILY_TIME)
async def daily_bias_post():
    if CHANNEL_ID == 0:
        return
    channel = bot.get_channel(CHANNEL_ID)
    if channel is None:
        return
    try:
        result = await _safe_analysis()
        embed  = build_bias_embed(result)
        view   = TimeWindowView()
        await channel.send(embed=embed, view=view)
    except Exception as e:
        print(f"[DAILY POST ERROR] {e}")


# ── Events ─────────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    await tree.sync()
    daily_bias_post.start()
    print(f"[BOT] Logged in as {bot.user} — slash commands synced. Built by Rem | v2.1")
    print(f"[BOT] Daily post scheduled at {DAILY_HOUR:02d}:{DAILY_MIN:02d} ET")
    print(f"[BOT] Monitoring channel ID: {CHANNEL_ID if CHANNEL_ID else 'NOT SET'}")


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    bot.run(TOKEN)
