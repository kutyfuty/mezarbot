"""
MezarBot v2 — Kapsamlı Sunucu Denetim Kaydı (Audit Log).

- `/kayit` / `/audit-log` etkileşimli tek mesajlı kurulum paneli (ChannelSelect + olay düğmeleri).
- Silinen mesajlar, düzenlenen mesajlar (önce/sonra), üye giriş/çıkış, ses kanalı
  hareketleri (giriş/çıkış/geçiş), rol & kanal oluşturma/silme/güncelleme ve tüm
  moderasyon işlemleri.
- %100 asenkron aiosqlite (`db`), sıfır dekoratif emoji, %100 TR/EN izolasyonu.
"""
from __future__ import annotations

import logging
import time
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from database import db
from dil import aciklama, en_mi, komut_adi, metin
from utils.errors import hata_gonder
from utils.ui_kit import (
    RENK_ANA,
    RENK_BILGI,
    RENK_HATA,
    RENK_MOR,
    RENK_UYARI,
    embed_olustur,
    guvenli_ertele,
    guvenli_yanit,
)

logger = logging.getLogger("MezarBot.Kayit")

OLAY_ALANLARI: tuple[tuple[str, str, str], ...] = (
    ("mesaj_silme", "Silinen Mesajlar", "Deleted Messages"),
    ("mesaj_duzenleme", "Düzenlenen Mesajlar", "Edited Messages"),
    ("uye_giris_cikis", "Üye Giriş / Çıkış", "Member Join / Leave"),
    ("ses_olaylari", "Ses Hareketleri", "Voice Activity"),
    ("rol_kanal_olaylari", "Rol & Kanal", "Roles & Channels"),
    ("moderasyon_olaylari", "Moderasyon", "Moderation Actions"),
)


def _durum(acik: bool) -> str:
    return metin("AÇIK", "ON") if acik else metin("KAPALI", "OFF")


class KayitKurulumPaneli(discord.ui.LayoutView):
    """Tek mesajlı Denetim Kaydı kurulum ve olay aç/kapa paneli."""

    def __init__(self, cog: Kayit, guild_id: int, kullanici_id: int, ayar: dict[str, Any]) -> None:
        super().__init__(timeout=300.0)
        self.cog = cog
        self.guild_id = guild_id
        self.kullanici_id = kullanici_id
        self.ayar = ayar
        self._kur()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.kullanici_id:
            await hata_gonder(interaction, "yetki_yok")
            return False
        return True

    async def _yenile(self, interaction: discord.Interaction) -> None:
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=self)
            else:
                await interaction.edit_original_response(view=self)
        except discord.HTTPException:
            pass

    def _kur(self) -> None:
        self.clear_items()
        ogeler: list[discord.ui.Item[Any]] = []
        kanal_id = self.ayar.get("kanal_id")

        satirlar = [
            f"**{metin('Kayıt Kanalı', 'Audit Log Channel')}:** {f'<#{kanal_id}>' if kanal_id else metin('Seçilmedi (kapalı)', 'Not selected (disabled)')}"
        ]
        for alan, tr_ad, en_ad in OLAY_ALANLARI:
            etiket = en_ad if en_mi() else tr_ad
            satirlar.append(f"• **{etiket}:** `[{_durum(bool(self.ayar.get(alan, 1)))}]`")

        ogeler.append(
            discord.ui.TextDisplay(
                f"### {metin('Denetim Kaydı Ayarları', 'Audit Log Configuration')}\n" + "\n".join(satirlar)
            )
        )
        ogeler.append(discord.ui.Separator(visible=True))

        kanal_sec = discord.ui.ChannelSelect(
            placeholder=metin("Denetim kayıtlarının düşeceği kanalı seç...", "Select the audit log channel..."),
            channel_types=[discord.ChannelType.text],
            min_values=0,
            max_values=1,
        )

        async def _kanal_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            secilen = kanal_sec.values[0].id if kanal_sec.values else None
            self.ayar = await db.kayit_ayar_guncelle(self.guild_id, kanal_id=secilen)
            self.cog.onbellek_temizle(self.guild_id)
            self._kur()
            await self._yenile(interaction)

        kanal_sec.callback = _kanal_cb
        ogeler.append(discord.ui.ActionRow(kanal_sec))

        # 6 olay düğmesini 2 satıra (3 + 3) böl
        for grup in (OLAY_ALANLARI[:3], OLAY_ALANLARI[3:]):
            butonlar: list[discord.ui.Item[Any]] = []
            for alan, tr_ad, en_ad in grup:
                acik = bool(self.ayar.get(alan, 1))
                etiket = en_ad if en_mi() else tr_ad
                btn = discord.ui.Button(
                    label=f"{etiket}: {_durum(acik)}"[:80],
                    style=discord.ButtonStyle.success if acik else discord.ButtonStyle.secondary,
                )

                async def _toggle(
                    interaction: discord.Interaction,
                    hedef_alan: str = alan,
                    yeni_deger: bool = not acik,
                ) -> None:
                    await guvenli_ertele(interaction, dusunuyor=False)
                    self.ayar = await db.kayit_ayar_guncelle(self.guild_id, **{hedef_alan: yeni_deger})
                    self.cog.onbellek_temizle(self.guild_id)
                    self._kur()
                    await self._yenile(interaction)

                btn.callback = _toggle
                butonlar.append(btn)
            ogeler.append(discord.ui.ActionRow(*butonlar))

        test_btn = discord.ui.Button(
            label=metin("Test Kaydı Gönder", "Send Test Log"),
            style=discord.ButtonStyle.primary,
            disabled=not kanal_id,
        )

        async def _test_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, gizli=True)
            if interaction.guild and kanal_id:
                embed = embed_olustur(
                    metin("Denetim Kaydı Testi", "Audit Log Test"),
                    metin(
                        "Kayıt kanalı bağlantısı başarıyla doğrulandı ({uye}).",
                        "Audit log channel connection verified by {uye}.",
                        uye=interaction.user.mention,
                    ),
                    renk=RENK_ANA,
                )
                gonderildi = await self.cog._kanala_gonder(interaction.guild, embed)
                mesaj = (
                    metin("Test kaydı başarıyla gönderildi.", "Test log sent successfully.")
                    if gonderildi
                    else metin("Kanala mesaj gönderilemedi. Bot izinlerini kontrol et.", "Could not send to the channel. Check bot permissions.")
                )
                await guvenli_yanit(interaction, content=mesaj, gizli=True)

        test_btn.callback = _test_cb
        ogeler.append(discord.ui.ActionRow(test_btn))
        ogeler.append(
            discord.ui.TextDisplay(
                f"-# {metin('Değişiklikler anında etkinleşir', 'Changes apply immediately')}"
            )
        )
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_ANA if kanal_id else RENK_UYARI))


class Kayit(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._onbellek: dict[int, tuple[float, dict[str, Any]]] = {}

    def onbellek_temizle(self, guild_id: int) -> None:
        self._onbellek.pop(guild_id, None)

    async def _ayar_al(self, guild_id: int) -> dict[str, Any]:
        simdi = time.monotonic()
        kayit = self._onbellek.get(guild_id)
        if kayit and simdi - kayit[0] < 60.0:
            return kayit[1]
        ayar = await db.kayit_ayar_getir(guild_id)
        self._onbellek[guild_id] = (simdi, ayar)
        return ayar

    async def _olay_aktif_mi(self, guild: discord.Guild, alan: str) -> bool:
        ayar = await self._ayar_al(guild.id)
        return bool(ayar.get("kanal_id")) and bool(ayar.get(alan, 1))

    async def _kanala_gonder(self, guild: discord.Guild, embed: discord.Embed) -> bool:
        ayar = await self._ayar_al(guild.id)
        kanal_id = ayar.get("kanal_id")
        if not kanal_id:
            return False
        kanal = guild.get_channel(int(kanal_id))
        if not isinstance(kanal, discord.TextChannel):
            return False
        embed.timestamp = discord.utils.utcnow()
        try:
            await kanal.send(embed=embed)
            return True
        except discord.HTTPException:
            return False

    # ── Slash Komutu ──

    @app_commands.command(
        name=komut_adi("kayit", "audit-log"),
        description=aciklama(
            "Sunucu denetim kaydı kanalını ve izlenecek olayları ayarlar",
            "Configure the server audit log channel and tracked events",
        ),
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def kayit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        ayar = await db.kayit_ayar_getir(interaction.guild.id)
        panel = KayitKurulumPaneli(self, interaction.guild.id, interaction.user.id, ayar)
        await guvenli_yanit(interaction, view=panel, gizli=True)

    # ── Olay Dinleyicileri ──

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot:
            return
        if not await self._olay_aktif_mi(message.guild, "mesaj_silme"):
            return
        icerik = (message.content or "").strip()
        if not icerik and not message.attachments:
            return
        ek_sayisi = len(message.attachments)
        deger = icerik[:1000] if icerik else metin("(Yalnızca ek dosya)", "(Attachments only)")
        alanlar = [
            (metin("Yazar", "Author"), f"{message.author.mention} (`{message.author.id}`)", True),
            (metin("Kanal", "Channel"), f"<#{message.channel.id}>", True),
            (metin("İçerik", "Content"), deger, False),
        ]
        if ek_sayisi:
            alanlar.append((metin("Ekler", "Attachments"), str(ek_sayisi), True))
        embed = embed_olustur(
            metin("Mesaj Silindi", "Message Deleted"),
            renk=RENK_HATA,
            alanlar=alanlar,
            alt_bilgi=f"ID: {message.id}",
        )
        await self._kanala_gonder(message.guild, embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        if not after.guild or after.author.bot:
            return
        if before.content == after.content:
            return
        if not await self._olay_aktif_mi(after.guild, "mesaj_duzenleme"):
            return
        alanlar = [
            (metin("Yazar", "Author"), f"{after.author.mention} (`{after.author.id}`)", True),
            (metin("Kanal", "Channel"), f"<#{after.channel.id}>", True),
            (metin("Önceki", "Before"), (before.content or "-")[:900], False),
            (metin("Sonraki", "After"), (after.content or "-")[:900], False),
        ]
        embed = embed_olustur(
            metin("Mesaj Düzenlendi", "Message Edited"),
            f"[{metin('Mesaja Git', 'Jump to Message')}]({after.jump_url})",
            renk=RENK_UYARI,
            alanlar=alanlar,
            alt_bilgi=f"ID: {after.id}",
        )
        await self._kanala_gonder(after.guild, embed)

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if not await self._olay_aktif_mi(member.guild, "uye_giris_cikis"):
            return
        olusturma = int(member.created_at.timestamp())
        alanlar = [
            (metin("Üye", "Member"), f"{member.mention} (`{member.id}`)", True),
            (metin("Hesap Oluşturma", "Account Created"), f"<t:{olusturma}:R>", True),
            (metin("Üye Sayısı", "Member Count"), str(member.guild.member_count or "-"), True),
        ]
        embed = embed_olustur(
            metin("Üye Katıldı", "Member Joined"),
            renk=RENK_ANA,
            alanlar=alanlar,
            kucuk_resim=member.display_avatar.url,
        )
        await self._kanala_gonder(member.guild, embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if not await self._olay_aktif_mi(member.guild, "uye_giris_cikis"):
            return
        roller = [r.name for r in member.roles if r != member.guild.default_role][:10]
        alanlar = [
            (metin("Üye", "Member"), f"{member} (`{member.id}`)", True),
            (metin("Kalan Üye", "Remaining Members"), str(member.guild.member_count or "-"), True),
            (metin("Roller", "Roles"), ", ".join(roller) if roller else metin("Yok", "None"), False),
        ]
        embed = embed_olustur(
            metin("Üye Ayrıldı", "Member Left"),
            renk=RENK_HATA,
            alanlar=alanlar,
            kucuk_resim=member.display_avatar.url,
        )
        await self._kanala_gonder(member.guild, embed)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot or before.channel == after.channel:
            return
        if not await self._olay_aktif_mi(member.guild, "ses_olaylari"):
            return
        if before.channel is None and after.channel is not None:
            baslik = metin("Ses Kanalına Katıldı", "Joined Voice Channel")
            acik = metin(
                "{uye} -> **{kanal}**",
                "{uye} joined **{kanal}**",
                uye=member.mention,
                kanal=after.channel.name,
            )
            renk = RENK_ANA
        elif before.channel is not None and after.channel is None:
            baslik = metin("Ses Kanalından Ayrıldı", "Left Voice Channel")
            acik = metin(
                "{uye} <- **{kanal}**",
                "{uye} left **{kanal}**",
                uye=member.mention,
                kanal=before.channel.name,
            )
            renk = RENK_BILGI
        else:
            baslik = metin("Ses Kanalı Değiştirdi", "Switched Voice Channel")
            acik = metin(
                "{uye}: **{eski}** -> **{yeni}**",
                "{uye} moved from **{eski}** to **{yeni}**",
                uye=member.mention,
                eski=before.channel.name if before.channel else "-",
                yeni=after.channel.name if after.channel else "-",
            )
            renk = RENK_MOR
        embed = embed_olustur(baslik, acik, renk=renk, alt_bilgi=f"ID: {member.id}")
        await self._kanala_gonder(member.guild, embed)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        if not await self._olay_aktif_mi(channel.guild, "rol_kanal_olaylari"):
            return
        embed = embed_olustur(
            metin("Kanal Oluşturuldu", "Channel Created"),
            f"{channel.mention} (`{channel.name}` • `{channel.type.name}`)",
            renk=RENK_ANA,
            alt_bilgi=f"ID: {channel.id}",
        )
        await self._kanala_gonder(channel.guild, embed)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        if not await self._olay_aktif_mi(channel.guild, "rol_kanal_olaylari"):
            return
        embed = embed_olustur(
            metin("Kanal Silindi", "Channel Deleted"),
            f"`#{channel.name}` (`{channel.type.name}`)",
            renk=RENK_HATA,
            alt_bilgi=f"ID: {channel.id}",
        )
        await self._kanala_gonder(channel.guild, embed)

    @commands.Cog.listener()
    async def on_guild_channel_update(
        self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel
    ) -> None:
        if before.name == after.name:
            return
        if not await self._olay_aktif_mi(after.guild, "rol_kanal_olaylari"):
            return
        embed = embed_olustur(
            metin("Kanal Güncellendi", "Channel Updated"),
            f"`{before.name}` -> `{after.name}` ({after.mention})",
            renk=RENK_UYARI,
            alt_bilgi=f"ID: {after.id}",
        )
        await self._kanala_gonder(after.guild, embed)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role) -> None:
        if not await self._olay_aktif_mi(role.guild, "rol_kanal_olaylari"):
            return
        embed = embed_olustur(
            metin("Rol Oluşturuldu", "Role Created"),
            f"{role.mention} (`{role.name}`)",
            renk=RENK_ANA,
            alt_bilgi=f"ID: {role.id}",
        )
        await self._kanala_gonder(role.guild, embed)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role) -> None:
        if not await self._olay_aktif_mi(role.guild, "rol_kanal_olaylari"):
            return
        embed = embed_olustur(
            metin("Rol Silindi", "Role Deleted"),
            f"`@{role.name}`",
            renk=RENK_HATA,
            alt_bilgi=f"ID: {role.id}",
        )
        await self._kanala_gonder(role.guild, embed)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role) -> None:
        if before.name == after.name and before.permissions == after.permissions:
            return
        if not await self._olay_aktif_mi(after.guild, "rol_kanal_olaylari"):
            return
        degisiklikler: list[str] = []
        if before.name != after.name:
            degisiklikler.append(f"{metin('Ad', 'Name')}: `{before.name}` -> `{after.name}`")
        if before.permissions != after.permissions:
            degisiklikler.append(metin("İzinler güncellendi", "Permissions updated"))
        embed = embed_olustur(
            metin("Rol Güncellendi", "Role Updated"),
            "\n".join(degisiklikler),
            renk=RENK_UYARI,
            alt_bilgi=f"ID: {after.id}",
        )
        await self._kanala_gonder(after.guild, embed)

    @commands.Cog.listener()
    async def on_mezar_mod_eylem(
        self,
        guild: discord.Guild,
        islem: str,
        hedef: Any,
        moderator: discord.abc.User,
        sebep: str,
    ) -> None:
        if not await self._olay_aktif_mi(guild, "moderasyon_olaylari"):
            return
        hedef_str = f"{hedef.mention} (`{hedef.id}`)" if isinstance(hedef, discord.abc.User) else str(hedef)
        embed = embed_olustur(
            metin("Moderasyon İşlemi", "Moderation Action"),
            renk=RENK_UYARI,
            alanlar=[
                (metin("İşlem", "Action"), islem, True),
                (metin("Hedef", "Target"), hedef_str, True),
                (metin("Yetkili", "Moderator"), f"{moderator.mention} (`{moderator.id}`)", True),
                (metin("Sebep", "Reason"), sebep or "-", False),
            ],
        )
        await self._kanala_gonder(guild, embed)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Member) -> None:
        if not await self._olay_aktif_mi(guild, "moderasyon_olaylari"):
            return
        embed = embed_olustur(
            metin("Üye Yasaklandı", "Member Banned"),
            f"{user} (`{user.id}`)",
            renk=RENK_HATA,
        )
        await self._kanala_gonder(guild, embed)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User) -> None:
        if not await self._olay_aktif_mi(guild, "moderasyon_olaylari"):
            return
        embed = embed_olustur(
            metin("Yasak Kaldırıldı", "Member Unbanned"),
            f"{user} (`{user.id}`)",
            renk=RENK_ANA,
        )
        await self._kanala_gonder(guild, embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Kayit(bot))
