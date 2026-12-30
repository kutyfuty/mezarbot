"""MezarBot v2 — Wavelink 3.x / Lavalink v4 Müzik Paketi."""
from __future__ import annotations

from discord.ext import commands

from cogs.muzik.cog import MezarOynatici, MuzikCog

__all__ = ["MezarOynatici", "MuzikCog", "setup"]


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MuzikCog(bot))
