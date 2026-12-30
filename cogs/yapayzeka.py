"""
MezarBot v2 — %100 Asenkron & %100 Türkçe Sohbet Asistanı.

- Sıfır senkron veritabanı çağrısı, Groq yanıtları `asyncio.to_thread` ile bloklamadan üretilir.
- Sunucu + kullanıcı bazlı 5 mesajlık bağlam belleği ve 30 dakikalık otomatik temizlik.
- Doğal Türkçe arayüz (`Sohbet Asistanı`), sıfır İngilizce kalıntı.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict

import discord
from discord import app_commands
from discord.ext import commands, tasks

from dil import aciklama, komut_adi, metin
from groq_yardimci import groq_istemci, groq_tamamla
from utils.ui_kit import basari_karti, guvenli_ertele, guvenli_yanit

logger = logging.getLogger("MezarBot.SohbetAsistani")

DISCORD_MESAJ_SINIRI = 1900


class YapayZeka(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.client = groq_istemci()
        self.aktif = self.client is not None
        self.konusma_gecmisi: dict[tuple[int, int], list[dict[str, str]]] = defaultdict(list)
        self.max_gecmis = 5
        self._son_aktif: dict[tuple[int, int], float] = {}
        self._bekleme: dict[int, float] = {}
        self.sistem_yonergesi = metin(
            "Senin adın MezarBot. Discord sunucusunda doğal, samimi ve kısa yanıtlar veren bir sohbet asistanısın. "
            "Türkçe konuş, gereksiz uzatma, kibar ve akıcı ol.",
            "Your name is MezarBot, a concise and friendly Discord chat assistant. Keep replies brief, helpful, and natural in English.",
        )

        if self.aktif:
            logger.info("Sohbet Asistanı etkinleştirildi.")
        else:
            logger.warning("GROQ_API_KEY tanımlı değil — Sohbet Asistanı pasif.")

    async def cog_load(self) -> None:
        if not self.bellek_temizle.is_running():
            self.bellek_temizle.start()

    async def cog_unload(self) -> None:
        self.bellek_temizle.cancel()
        self.aktif = False

    @tasks.loop(minutes=30)
    async def bellek_temizle(self) -> None:
        simdi = time.monotonic()
        silinecek_gecmis = [k for k, t in self._son_aktif.items() if simdi - t > 1800]
        for anahtar in silinecek_gecmis:
            self.konusma_gecmisi.pop(anahtar, None)
            self._son_aktif.pop(anahtar, None)
        silinecek_bekleme = [uid for uid, t in self._bekleme.items() if simdi - t > 60]
        for uid in silinecek_bekleme:
            self._bekleme.pop(uid, None)

    async def cevap_uret(self, anahtar: tuple[int, int], kullanici_mesaji: str) -> str:
        if not self.aktif or self.client is None:
            return metin(
                "Sohbet Asistanı şu anda yapılandırılmamış.",
                "The Chat Assistant is currently unavailable.",
            )

        kullanici_mesaji = (kullanici_mesaji or "").strip()[:1200]
        if not kullanici_mesaji:
            return ""
        gecmis_kopya = list(self.konusma_gecmisi[anahtar])
        yonerge = self.sistem_yonergesi
        istemci = self.client

        def _istek() -> str:
            try:
                mesajlar: list[dict[str, str]] = [{"role": "system", "content": yonerge}]
                mesajlar.extend(gecmis_kopya)
                mesajlar.append({"role": "user", "content": kullanici_mesaji})
                yanit = groq_tamamla(istemci, mesajlar, temperature=0.6, max_tokens=700)
                if yanit:
                    return yanit[:DISCORD_MESAJ_SINIRI]
            except (RuntimeError, ValueError, OSError, TypeError) as hata:
                logger.error("Sohbet Asistanı yanıt hatası: %s", hata)
            return metin(
                "Şu an yanıt üretemedim, birkaç saniye sonra tekrar dene.",
                "I could not generate a reply right now. Please try again shortly.",
            )

        cevap = await asyncio.to_thread(_istek)
        gecmis = self.konusma_gecmisi[anahtar]
        gecmis.append({"role": "user", "content": kullanici_mesaji})
        gecmis.append({"role": "assistant", "content": cevap})
        if len(gecmis) > self.max_gecmis * 2:
            self.konusma_gecmisi[anahtar] = gecmis[-(self.max_gecmis * 2) :]
        self._son_aktif[anahtar] = time.monotonic()
        return cevap

    @app_commands.command(
        name=komut_adi("sohbet-sifirla", "chat-reset"),
        description=aciklama(
            "Bu sunucudaki Sohbet Asistanı geçmişini sıfırlar",
            "Reset your Chat Assistant conversation history in this server",
        ),
    )
    async def sohbet_sifirla(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        anahtar = (interaction.guild.id if interaction.guild else 0, interaction.user.id)
        self.konusma_gecmisi.pop(anahtar, None)
        self._son_aktif.pop(anahtar, None)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Sohbet Geçmişi Sıfırlandı", "Chat History Cleared"),
                metin(
                    "Sohbet Asistanı ile bu sunucudaki konuşma belleğin temizlendi.",
                    "Your Chat Assistant memory for this server has been cleared.",
                ),
            ),
            gizli=True,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild or not self.aktif or self.bot.user is None:
            return
        if not self.bot.user.mentioned_in(message) or message.mention_everyone:
            return
        temiz = (
            message.content.replace(f"<@{self.bot.user.id}>", "")
            .replace(f"<@!{self.bot.user.id}>", "")
            .strip()
        )[:1200]
        if not temiz:
            return

        simdi = time.monotonic()
        if simdi - self._bekleme.get(message.author.id, 0.0) < 5.0:
            return
        self._bekleme[message.author.id] = simdi

        anahtar = (message.guild.id, message.author.id)
        try:
            async with message.channel.typing():
                yanit = await self.cevap_uret(anahtar, temiz)
            await message.reply(
                yanit,
                mention_author=False,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(YapayZeka(bot))
