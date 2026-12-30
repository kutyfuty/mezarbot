"""
MezarBot v2 — Profil bazlı durum (presence) döndürücü.

- `mezarbot` profili: %100 doğal Türkçe durum mesajları.
- `member` profili: %100 doğal İngilizce durum mesajları.
"""
from __future__ import annotations

import itertools
import logging

import aiohttp
import discord
from discord.ext import commands, tasks

from yapilandirma import DURUM_MESAJLARI, MEMBER_PROFILI

logger = logging.getLogger("MezarBot.Durum")

TR_DURUMLAR: tuple[tuple[str, str], ...] = (
    ("Mezar • /cal | !cal", "listening"),
    ("7/24 Müzik • /724 | /muzik-ozet", "listening"),
    ("mezarcafe.com", "playing"),
    ("YouTube • Spotify • Deezer", "listening"),
    ("7/24 Radyo • /radyo", "listening"),
    ("/ozel-oda • Özel Ses Odaları", "watching"),
)

EN_DURUMLAR: tuple[tuple[str, str], ...] = (
    ("Mezar Café • /play", "listening"),
    ("24/7 Music • /247 | /wrapped", "listening"),
    ("mezarcafe.com", "playing"),
    ("YouTube • Spotify • Deezer", "listening"),
    ("Mezar Café Community", "watching"),
)

_AKTIVITE_TIPLERI: dict[str, discord.ActivityType] = {
    "playing": discord.ActivityType.playing,
    "watching": discord.ActivityType.watching,
    "listening": discord.ActivityType.listening,
    "competing": discord.ActivityType.competing,
}


def durum_listesi_olustur() -> list[tuple[str, discord.ActivityType]]:
    kaynak = (
        EN_DURUMLAR
        if MEMBER_PROFILI
        else (tuple(DURUM_MESAJLARI) if DURUM_MESAJLARI else TR_DURUMLAR)
    )
    return [
        (metin, _AKTIVITE_TIPLERI.get(str(tip).lower(), discord.ActivityType.watching))
        for metin, tip in kaynak
    ]


def _aktif_muzik_durumu(bot: commands.Bot) -> tuple[str, discord.ActivityType] | None:
    """Aktif müzik çalan bir ses oturumu varsa canlı 'Dinliyor: Parça — Sanatçı' metni üretir."""
    ses_istemcileri = getattr(bot, "voice_clients", None) or ()
    aktif_parcalar: list[tuple[str, str]] = []
    for vc in ses_istemcileri:
        if not getattr(vc, "connected", False) or getattr(vc, "paused", False):
            continue
        parca = getattr(vc, "current", None)
        if parca is None:
            continue
        ekstra = getattr(parca, "extras", None)
        baslik = ""
        sanatci = ""
        if isinstance(ekstra, dict):
            baslik = str(ekstra.get("asil_baslik") or "").strip()
            sanatci = str(ekstra.get("asil_sanatci") or "").strip()
        elif ekstra is not None:
            baslik = str(getattr(ekstra, "asil_baslik", "") or "").strip()
            sanatci = str(getattr(ekstra, "asil_sanatci", "") or "").strip()
        if not baslik or baslik.lower() == "unknown title":
            baslik = str(getattr(parca, "title", "") or "").strip()
        if not sanatci or sanatci.lower() == "unknown artist":
            sanatci = str(getattr(parca, "author", "") or "").strip()
        if baslik and baslik.lower() != "unknown title":
            aktif_parcalar.append((baslik, sanatci))

    if not aktif_parcalar:
        return None
    if len(aktif_parcalar) == 1:
        baslik, sanatci = aktif_parcalar[0]
        etiket = f"{baslik} — {sanatci}" if sanatci and sanatci.lower() not in baslik.lower() else baslik
        if len(etiket) > 90:
            etiket = etiket[:87].rstrip() + "..."
        return (etiket, discord.ActivityType.listening)
    if MEMBER_PROFILI:
        return (f"Music in {len(aktif_parcalar)} channels • /play", discord.ActivityType.listening)
    return (f"{len(aktif_parcalar)} odada canlı müzik • /cal", discord.ActivityType.listening)


class DurumRotator(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._durumlar = durum_listesi_olustur()
        self._dongu = itertools.cycle(self._durumlar)
        self._tur: int = 0
        self._son_durum: tuple[str, discord.ActivityType] | None = None

    async def cog_load(self) -> None:
        if not self.rotator_loop.is_running():
            self.rotator_loop.start()

    async def cog_unload(self) -> None:
        if self.rotator_loop.is_running():
            self.rotator_loop.cancel()

    async def _durum_uygula(self) -> None:
        if self.bot.is_closed():
            return
        self._tur += 1
        canli = _aktif_muzik_durumu(self.bot)
        # Aktif müzik varken 3 turun 2'sinde canlı çalan parçayı, 1'inde şık marka durumunu göster.
        if canli is not None and (self._tur % 3 != 0):
            metin, tip = canli
        else:
            metin, tip = next(self._dongu)
        if self._son_durum == (metin, tip):
            return
        try:
            await self.bot.change_presence(
                status=discord.Status.online,
                activity=discord.Activity(type=tip, name=metin),
            )
            self._son_durum = (metin, tip)
        except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError) as hata:
            logger.debug("Durum güncellenemedi: %s", hata)

    @tasks.loop(seconds=30)
    async def rotator_loop(self) -> None:
        await self._durum_uygula()

    @rotator_loop.before_loop
    async def _hazir_bekle(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(DurumRotator(bot))
