"""
MezarBot v2 — Giriş Noktası.

Çalıştırma: venv/bin/python main.py
Profiller:
- MEZARBOT_PROFIL=mezarbot (varsayılan): %100 Türkçe MezarBot
- MEZARBOT_PROFIL=member: %100 İngilizce MezarMember

Bu modülü import etmek yan etkisizdir; kilit, log, DB ve token kontrolleri
yalnızca baslat() içinde çalışır.
"""
from __future__ import annotations

import asyncio
import fcntl
import importlib.util
import logging
import logging.handlers
import os
import signal
import sys
import tracemalloc
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from database import db, veritabanini_kur
from dil import DilAgaci, kancalari_kur, metin
from utils.errors import hata_gonder
from yapilandirma import (
    EK_COGLAR,
    GECICI_DIZIN,
    KILIT_DOSYA,
    LOG_DOSYA,
    MEMBER_PROFILI,
    PREFIX,
    PROFIL,
    SAHIP_ID,
    VERI_DIZINI,
)

logger = logging.getLogger("MezarBot")

KILIT_CIKIS_KODU = 3           # Başka bir örnek zaten çalışıyor
YAPILANDIRMA_CIKIS_KODU = 78   # EX_CONFIG — DISCORD_TOKEN boş veya geçersiz

_kilit_dosyasi: Any = None

TR_VAGONLAR: tuple[str, ...] = (
    "cogs.muzik",
    "cogs.yardim",
    "cogs.yonetim",
    "cogs.kayit",
    "cogs.sunucu",
    "cogs.ozel_oda",
    "cogs.destek",
    "cogs.etkilesim",
    "cogs.mezarpoly",
    "cogs.yapayzeka",
    "cogs.durum_rotator",
)

EN_VAGONLAR: tuple[str, ...] = (
    "cogs.mezarpoly",
    "cogs.muzik",
    "cogs.yardim",
    "cogs.yonetim",
    "cogs.kayit",
    "cogs.sunucu",
    "cogs.ozel_oda",
    "cogs.destek",
    "cogs.etkilesim",
    "cogs.durum_rotator",
)


def aktif_vagonlar() -> list[str]:
    temel = list(EN_VAGONLAR if MEMBER_PROFILI else TR_VAGONLAR)
    for ek in EK_COGLAR:
        if ek not in temel and not ek.startswith("cogs_devre_disi"):
            temel.append(ek)
    return [v for v in temel if importlib.util.find_spec(v) is not None]


def loglari_kur() -> None:
    """Konsol (systemd journal) + dönen dosya günlüğünü kurar."""
    bicim = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    isleyiciler: list[logging.Handler] = []
    if os.getenv("MEZARBOT_SADECE_DOSYA") != "1":
        isleyiciler.append(logging.StreamHandler())
    isleyiciler.append(
        logging.handlers.RotatingFileHandler(
            LOG_DOSYA, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
    )
    for isleyici in isleyiciler:
        isleyici.setFormatter(bicim)
    logging.basicConfig(level=logging.INFO, handlers=isleyiciler, force=True)
    logging.getLogger("discord.gateway").setLevel(logging.INFO)
    logging.getLogger("wavelink").setLevel(logging.INFO)


def tek_ornek_kilidi_al() -> None:
    """Linux flock tabanlı tek örnek kilidi."""
    global _kilit_dosyasi
    try:
        dosya = open(KILIT_DOSYA, "a+", encoding="utf-8")  # noqa: SIM115
    except OSError as hata:
        logger.critical("Kilit dosyası açılamadı (%s): %s", KILIT_DOSYA, hata)
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    try:
        fcntl.flock(dosya.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        dosya.seek(0)
        eski_pid = dosya.read().strip() or "?"
        dosya.close()
        logger.critical("Bot zaten çalışıyor (PID=%s, kilit=%s).", eski_pid, KILIT_DOSYA)
        sys.exit(KILIT_CIKIS_KODU)
    dosya.seek(0)
    dosya.truncate()
    dosya.write(str(os.getpid()))
    dosya.flush()
    _kilit_dosyasi = dosya


def _yetki_listesi_bicimle(yetkiler: list[str]) -> str:
    return ", ".join(y.replace("_", " ").title() for y in yetkiler)


class MezarBot(commands.Bot):
    """Tekrarlı close() çökmesini engelleyen temiz asenkron Discord bot sınıfı."""

    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        kancalari_kur()
        super().__init__(
            command_prefix=commands.when_mentioned_or(PREFIX, "!"),
            intents=intents,
            help_command=None,
            owner_id=SAHIP_ID,
            chunk_guilds_at_startup=False,
            max_messages=200,
            tree_cls=DilAgaci,
            case_insensitive=True,
            allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=True, replied_user=False
            ),
        )
        self._hazir = False
        self._kapatiliyor = False

    async def setup_hook(self) -> None:
        os.makedirs(VERI_DIZINI, exist_ok=True)
        os.makedirs(GECICI_DIZIN, exist_ok=True)
        await veritabanini_kur()
        db.wal_gorevini_baslat(aralik_sn=600)

        self.tree.on_error = self._slash_hata_yakala

        yuklenen = 0
        for vagon in aktif_vagonlar():
            try:
                await self.load_extension(vagon)
                yuklenen += 1
            except commands.ExtensionError:
                logger.exception("Eklenti yüklenemedi: %s", vagon)
        logger.info("Profil=%s | %d eklenti yüklendi.", PROFIL, yuklenen)

    async def on_ready(self) -> None:
        if not self._hazir:
            self._hazir = True
            try:
                senkron = await self.tree.sync()
                logger.info(
                    "Slash komutları senkronize edildi (%s): %d komut.",
                    PROFIL,
                    len(senkron),
                )
            except discord.HTTPException as hata:
                logger.error("Global slash sync hatası: %s", hata)

            # Eski sunucu bazlı kopyalar yalnızca açıkça istendiğinde temizlenir
            if os.getenv("MEZARBOT_GUILD_TEMIZLE") == "1":
                for sunucu in self.guilds:
                    try:
                        self.tree.clear_commands(guild=sunucu)
                        await self.tree.sync(guild=sunucu)
                    except discord.HTTPException as hata:
                        logger.warning(
                            "Sunucu komut temizliği atlandı (%s / %d): %s",
                            sunucu.name,
                            sunucu.id,
                            hata,
                        )

        uye_toplam = sum(g.member_count or 0 for g in self.guilds)
        kullanici_adi = self.user.name if self.user else "MezarBot"
        logger.info(
            "%s hazır! %d sunucu | %d kullanıcı",
            kullanici_adi,
            len(self.guilds),
            uye_toplam,
        )

    async def _slash_hata_yakala(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        asil = getattr(error, "original", error)
        if isinstance(asil, discord.HTTPException) and asil.code in (10062, 40060):
            return

        if isinstance(error, app_commands.MissingPermissions):
            await hata_gonder(
                interaction,
                "yetki_yok",
                yetki=_yetki_listesi_bicimle(error.missing_permissions),
            )
            return

        if isinstance(error, app_commands.BotMissingPermissions):
            await hata_gonder(
                interaction,
                "bot_yetki_yok",
                yetki=_yetki_listesi_bicimle(error.missing_permissions),
            )
            return

        if isinstance(error, app_commands.CommandOnCooldown):
            await hata_gonder(interaction, "soguma", kalan=max(1, int(error.retry_after)))
            return

        if isinstance(error, app_commands.NoPrivateMessage):
            await hata_gonder(interaction, "sunucu_gerekli")
            return

        if isinstance(error, app_commands.CheckFailure):
            await hata_gonder(interaction, "yetki_yok")
            return

        komut_ad = interaction.command.qualified_name if interaction.command else "?"
        logger.exception("Slash komut hatası (/%s): %s", komut_ad, asil)
        await hata_gonder(
            interaction,
            "genel",
            detay=metin(
                "Komut çalıştırılırken beklenmeyen bir sorun oluştu. Birkaç saniye sonra tekrar dene.",
                "An unexpected error occurred while running this command. Please try again shortly.",
            ),
        )

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        """Prefix (!) ve @etiket komut hatalarını log kirliliği yapmadan yönetir."""
        asil = getattr(error, "original", error)
        if isinstance(error, (commands.CommandNotFound, commands.CheckFailure, commands.DisabledCommand)):
            return
        if isinstance(asil, discord.HTTPException) and asil.code in (10062, 40060):
            return
        if isinstance(error, commands.NoPrivateMessage):
            return

        from utils.ui_kit import uyari_karti

        if isinstance(error, commands.MissingRequiredArgument):
            param = error.param.name if getattr(error, "param", None) else "argüman"
            try:
                await ctx.send(
                    view=uyari_karti(
                        metin("Eksik Parametre", "Missing Argument"),
                        metin(
                            "Kullanım: `!{cmd} <{param}>`",
                            "Usage: `!{cmd} <{param}>`",
                            cmd=ctx.invoked_with or "cal",
                            param=param,
                        ),
                    ),
                    delete_after=8,
                )
            except discord.HTTPException:
                pass
            return

        if isinstance(error, commands.BadArgument):
            try:
                await ctx.send(
                    view=uyari_karti(
                        metin("Geçersiz Değer", "Invalid Argument"),
                        metin(
                            "Girdiğin değer anlaşılamadı. Örnek komutlar için `/yardim` yazabilirsin.",
                            "Could not parse that argument. Use `/help` to see examples.",
                        ),
                    ),
                    delete_after=8,
                )
            except discord.HTTPException:
                pass
            return

        if isinstance(error, commands.CommandOnCooldown):
            try:
                await ctx.send(
                    view=uyari_karti(
                        metin("Bekleme Süresi", "Cooldown"),
                        metin(
                            "Bu komutu tekrar kullanmak için **{sn} sn** bekle.",
                            "Wait **{sn}s** before using this command again.",
                            sn=max(1, int(error.retry_after)),
                        ),
                    ),
                    delete_after=8,
                )
            except discord.HTTPException:
                pass
            return

        komut_ad = ctx.command.qualified_name if ctx.command else (ctx.invoked_with or "?")
        logger.exception("Prefix komut hatası (!%s): %s", komut_ad, asil)

    async def close(self) -> None:
        """Çift çağrıya karşı korumalı, doğru sıralı (cog_unload -> Wavelink -> DB) temiz kapanış."""
        if self._kapatiliyor:
            return
        self._kapatiliyor = True
        logger.info("Bot kapatılıyor (%s)...", PROFIL)

        # Önce tüm eklentileri boşalt ki cog_unload() sırasında Discord HTTP, Wavelink ve SQLite hâlâ açık olsun.
        for uzanti in list(self.extensions.keys()):
            try:
                await self.unload_extension(uzanti)
            except Exception as hata:  # noqa: BLE001
                logger.debug("Eklenti kapatma uyarısı (%s): %s", uzanti, hata)

        try:
            import wavelink

            if wavelink.Pool.nodes:
                await wavelink.Pool.close()
        except Exception as hata:  # noqa: BLE001
            logger.debug("Wavelink kapatma uyarısı: %s", hata)

        try:
            await db.kapat()
        except Exception as hata:  # noqa: BLE001
            logger.warning("Veritabanı kapatma uyarısı: %s", hata)

        if not self.is_closed():
            await super().close()


def _opsiyonel_servisleri_raporla() -> None:
    """Anahtar değerlerini ASLA yazdırmadan opsiyonel servis durumunu raporlar."""
    if not MEMBER_PROFILI:
        groq_var = bool((os.getenv("GROQ_API_KEY") or "").strip())
        logger.info(
            "Opsiyonel servis — Sohbet Asistanı (GROQ_API_KEY): %s",
            "aktif" if groq_var else "devre dışı",
        )


async def _calistir(token: str) -> None:
    bot = MezarBot()
    dongu = asyncio.get_running_loop()

    def _sinyal_yakala() -> None:
        if not bot._kapatiliyor:
            dongu.create_task(bot.close(), name="bot-graceful-close")

    for sinyal in (signal.SIGINT, signal.SIGTERM):
        try:
            dongu.add_signal_handler(sinyal, _sinyal_yakala)
        except NotImplementedError:
            pass

    async with bot:
        await bot.start(token, reconnect=True)


def baslat() -> None:
    if os.getenv("MEZARBOT_DEBUG_MEM") == "1":
        tracemalloc.start(1)

    loglari_kur()
    tek_ornek_kilidi_al()

    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if not token:
        logger.critical("DISCORD_TOKEN tanımlı değil; bot başlatılamıyor.")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)

    _opsiyonel_servisleri_raporla()

    try:
        asyncio.run(_calistir(token))
    except discord.PrivilegedIntentsRequired:
        logger.critical(
            "Discord Developer Portal üzerinde Server Members ve Message Content intent'leri açık olmalıdır."
        )
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    except discord.LoginFailure:
        logger.critical("Discord token doğrulanamadı.")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    baslat()
