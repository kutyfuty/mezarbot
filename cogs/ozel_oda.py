"""
MezarBot v2 — %100 Asenkron Geçici Özel Ses Odaları.

- Sıfır senkron sqlite3 çağrısı (`db.ozel_oda_*` async CRUD).
- Hub ses kanalına katılınca otomatik özel ses odası açar ve odanın kendi metin
  sohbetine şık bir **Oda Kontrol Kartı** gönderir (Oda Adı, Kişi Limiti, Kilitle/Aç,
  Gizle/Göster, Kullanıcı At).
- Boş kalan odaları yapılandırılan gecikme sonunda otomatik siler.
- %100 Türkçe (mezarbot) / %100 İngilizce (member) profil izolasyonu.
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from database import db
from dil import aciklama, komut_adi, metin
from utils.errors import hata_gonder
from utils.ui_kit import (
    RENK_ANA,
    RENK_MOR,
    RENK_UYARI,
    basari_karti,
    guvenli_ertele,
    guvenli_yanit,
    hata_karti,
    kart_olustur,
)

logger = logging.getLogger("MezarBot.OzelOda")


def _durum(acik: bool) -> str:
    return metin("AÇIK", "ON") if acik else metin("KAPALI", "OFF")


async def _sahip_veya_yetkili_mi(
    interaction: discord.Interaction, oda: dict[str, Any]
) -> bool:
    if not isinstance(interaction.user, discord.Member):
        return False
    if interaction.user.id == int(oda["sahip_id"]):
        return True
    return interaction.user.guild_permissions.manage_channels


# ── Oda Kontrol Modalları ve Seçicisi ────────────────────────────────────────


class OdaAdiModal(discord.ui.Modal):
    def __init__(self, kanal: discord.VoiceChannel) -> None:
        super().__init__(title=metin("Oda Adını Değiştir", "Rename Voice Room"))
        self.kanal = kanal
        self.ad = discord.ui.TextInput(
            label=metin("Yeni oda adı (2-60 karakter)", "New room name (2-60 chars)"),
            default=kanal.name[:60],
            min_length=2,
            max_length=60,
            required=True,
        )
        self.add_item(self.ad)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        yeni_ad = self.ad.value.strip()
        try:
            await self.kanal.edit(name=yeni_ad, reason="Ozel oda ad degisimi")
        except discord.HTTPException as hata:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Oda Adı Değiştirilemedi", "Could Not Rename Room"),
                    metin(
                        "Discord hız sınırı veya izin nedeniyle isim güncellenemedi: {hata}",
                        "Discord rate limit or permission prevented renaming: {hata}",
                        hata=str(hata)[:160],
                    ),
                ),
                gizli=True,
            )
            return
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Oda Adı Güncellendi", "Room Renamed"),
                metin("Yeni oda adı: **{ad}**", "New room name: **{ad}**", ad=yeni_ad),
            ),
            gizli=True,
        )


class OdaLimitModal(discord.ui.Modal):
    def __init__(self, kanal: discord.VoiceChannel) -> None:
        super().__init__(title=metin("Kişi Limitini Ayarla", "Set User Limit"))
        self.kanal = kanal
        self.limit = discord.ui.TextInput(
            label=metin("Kişi sayısı (0 = sınırsız, 1-99)", "User limit (0 = unlimited, 1-99)"),
            default=str(kanal.user_limit),
            max_length=2,
            required=True,
        )
        self.add_item(self.limit)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        try:
            val = int(self.limit.value.strip())
            if not (0 <= val <= 99):
                raise ValueError
        except ValueError:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz Limit", "Invalid Limit"),
                    metin("0 ile 99 arasında bir tam sayı gir.", "Enter a whole number between 0 and 99."),
                ),
                gizli=True,
            )
            return
        try:
            await self.kanal.edit(user_limit=val, reason="Ozel oda limit guncelleme")
        except discord.HTTPException:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
            return
        etiket = metin("Sınırsız", "Unlimited") if val == 0 else str(val)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Kişi Limiti Güncellendi", "User Limit Updated"),
                metin("Oda limiti **{deger}** olarak ayarlandı.", "Room limit set to **{deger}**.", deger=etiket),
            ),
            gizli=True,
        )


class OdaKullaniciAtView(discord.ui.LayoutView):
    def __init__(self, kanal: discord.VoiceChannel, sahip_id: int) -> None:
        super().__init__(timeout=60.0)
        secenekler = [
            discord.SelectOption(label=m.display_name[:100], value=str(m.id))
            for m in kanal.members
            if m.id != sahip_id and not m.bot
        ][:25]
        secici = discord.ui.Select(
            placeholder=metin("Odadan çıkarılacak kullanıcıyı seç...", "Select member to disconnect..."),
            options=secenekler,
        )

        async def _at_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, gizli=True)
            hedef_id = int(secici.values[0])
            hedef = kanal.guild.get_member(hedef_id)
            if hedef and hedef.voice and hedef.voice.channel == kanal:
                try:
                    await hedef.move_to(None, reason="Ozel oda sahibi cikardi")
                    await kanal.set_permissions(hedef, connect=False)
                except discord.HTTPException:
                    await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri Taşı", "Move Members"))
                    return
                await guvenli_yanit(
                    interaction,
                    view=basari_karti(
                        metin("Kullanıcı Odadan Çıkarıldı", "Member Disconnected"),
                        metin("{uye} bu odadan çıkarıldı ve girişi engellendi.", "{uye} was disconnected and blocked from this room.", uye=hedef.mention),
                    ),
                    gizli=True,
                )
            else:
                await guvenli_yanit(
                    interaction,
                    content=metin("Kullanıcı artık odada değil.", "Member is no longer in this room."),
                    gizli=True,
                )

        secici.callback = _at_cb
        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(
                    f"### {metin('Odadan Kullanıcı Çıkar', 'Kick Member from Room')}\n"
                    f"{metin('Seçtiğin kişi ses kanalından ayrılır ve odaya tekrar bağlanamaz.', 'The selected member will be disconnected and blocked from rejoining.')}"
                ),
                discord.ui.Separator(visible=True),
                discord.ui.ActionRow(secici),
                accent_color=RENK_UYARI,
            )
        )


# ── Kalıcı Oda Kontrol Kartı Dinamik Düğmesi ─────────────────────────────────


class OdaKontrolButon(
    discord.ui.DynamicItem[discord.ui.Button[Any]],
    template=r"mezar:oda:(?P<eylem>ad|limit|kilit|gizli|at):(?P<kanal_id>\d+)",
):
    def __init__(
        self,
        eylem: str,
        kanal_id: int,
        *,
        kilitli: bool = False,
        gizli: bool = False,
    ) -> None:
        etiketler = {
            "ad": metin("Oda Adı", "Rename"),
            "limit": metin("Kişi Limiti", "User Limit"),
            "kilit": metin("Kilidi Aç", "Unlock") if kilitli else metin("Kilitle", "Lock"),
            "gizli": metin("Görünür Yap", "Unhide") if gizli else metin("Gizle", "Hide"),
            "at": metin("Kullanıcı At", "Kick User"),
        }
        stiller = {
            "ad": discord.ButtonStyle.secondary,
            "limit": discord.ButtonStyle.secondary,
            "kilit": discord.ButtonStyle.danger if kilitli else discord.ButtonStyle.primary,
            "gizli": discord.ButtonStyle.primary if gizli else discord.ButtonStyle.secondary,
            "at": discord.ButtonStyle.danger,
        }
        super().__init__(
            discord.ui.Button(
                label=etiketler.get(eylem, eylem),
                style=stiller.get(eylem, discord.ButtonStyle.secondary),
                custom_id=f"mezar:oda:{eylem}:{kanal_id}",
            )
        )
        self.eylem = eylem
        self.kanal_id = kanal_id

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button[Any],
        match: re.Match[str],
    ) -> OdaKontrolButon:
        return cls(match.group("eylem"), int(match.group("kanal_id")))

    async def callback(self, interaction: discord.Interaction) -> None:
        if not interaction.guild:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        oda = await db.ozel_oda_getir(self.kanal_id)
        if not oda:
            await guvenli_yanit(
                interaction,
                content=metin("Bu özel oda artık kayıtlı değil.", "This temporary room is no longer active."),
                gizli=True,
            )
            return
        if not await _sahip_veya_yetkili_mi(interaction, oda):
            await guvenli_yanit(
                interaction,
                content=metin("Bu odayı yalnızca oda sahibi yönetebilir.", "Only the room owner can manage this room."),
                gizli=True,
            )
            return
        kanal = interaction.guild.get_channel(self.kanal_id)
        if not isinstance(kanal, discord.VoiceChannel):
            await hata_gonder(interaction, "bulunamadi")
            return

        if self.eylem == "ad":
            await interaction.response.send_modal(OdaAdiModal(kanal))
            return

        if self.eylem == "limit":
            await interaction.response.send_modal(OdaLimitModal(kanal))
            return

        await guvenli_ertele(interaction, gizli=True)

        if self.eylem == "kilit":
            yeni_kilit = not bool(oda.get("kilitli"))
            izin = kanal.overwrites_for(interaction.guild.default_role)
            izin.connect = False if yeni_kilit else None
            try:
                await kanal.set_permissions(interaction.guild.default_role, overwrite=izin)
            except discord.Forbidden:
                await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
                return
            await db.ozel_oda_guncelle(self.kanal_id, kilitli=yeni_kilit)
            oda["kilitli"] = int(yeni_kilit)
            if interaction.message:
                try:
                    await interaction.message.edit(view=oda_kontrol_karti(kanal, oda))
                except discord.HTTPException:
                    pass
            await guvenli_yanit(
                interaction,
                content=metin("Oda kilitlendi.", "Room locked.")
                if yeni_kilit
                else metin("Oda kilidi açıldı.", "Room unlocked."),
                gizli=True,
            )
            return

        if self.eylem == "gizli":
            yeni_gizli = not bool(oda.get("gizli"))
            izin = kanal.overwrites_for(interaction.guild.default_role)
            izin.view_channel = False if yeni_gizli else None
            try:
                await kanal.set_permissions(interaction.guild.default_role, overwrite=izin)
            except discord.Forbidden:
                await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
                return
            await db.ozel_oda_guncelle(self.kanal_id, gizli=yeni_gizli)
            oda["gizli"] = int(yeni_gizli)
            if interaction.message:
                try:
                    await interaction.message.edit(view=oda_kontrol_karti(kanal, oda))
                except discord.HTTPException:
                    pass
            await guvenli_yanit(
                interaction,
                content=metin("Oda gizlendi.", "Room hidden.")
                if yeni_gizli
                else metin("Oda tekrar görünür yapıldı.", "Room is now visible."),
                gizli=True,
            )
            return

        if self.eylem == "at":
            uyeler = [m for m in kanal.members if m.id != int(oda["sahip_id"]) and not m.bot]
            if not uyeler:
                await guvenli_yanit(
                    interaction,
                    content=metin("Odada çıkarılacak başka üye bulunmuyor.", "There are no other members in the room."),
                    gizli=True,
                )
                return
            await guvenli_yanit(
                interaction,
                view=OdaKullaniciAtView(kanal, int(oda["sahip_id"])),
                gizli=True,
            )


def oda_kontrol_karti(kanal: discord.VoiceChannel, oda: dict[str, Any]) -> discord.ui.LayoutView:
    kilitli = bool(oda.get("kilitli"))
    gizli = bool(oda.get("gizli"))
    limit_str = metin("Sınırsız", "Unlimited") if kanal.user_limit == 0 else str(kanal.user_limit)
    govde = (
        f"**{metin('Oda Sahibi', 'Owner')}:** <@{oda['sahip_id']}>\n"
        f"**{metin('Durum', 'Status')}:** "
        f"{metin('Kilitli', 'Locked') if kilitli else metin('Açık', 'Open')} • "
        f"{metin('Gizli', 'Hidden') if gizli else metin('Görünür', 'Visible')} • "
        f"{metin('Limit', 'Limit')}: {limit_str}\n\n"
        f"-# {metin('Oda boş kaldığında otomatik olarak kapatılır.', 'This room is automatically deleted when empty.')}"
    )
    satir1 = discord.ui.ActionRow(
        OdaKontrolButon("ad", kanal.id, kilitli=kilitli, gizli=gizli),
        OdaKontrolButon("limit", kanal.id, kilitli=kilitli, gizli=gizli),
        OdaKontrolButon("kilit", kanal.id, kilitli=kilitli, gizli=gizli),
        OdaKontrolButon("gizli", kanal.id, kilitli=kilitli, gizli=gizli),
        OdaKontrolButon("at", kanal.id, kilitli=kilitli, gizli=gizli),
    )
    return kart_olustur(
        metin("Oda Kontrol Kartı", "Room Control Panel"),
        govde,
        renk=RENK_UYARI if kilitli else RENK_MOR,
        bilesenler=[satir1],
        zaman_asimi=None,
    )


# ── Kurulum Sihirbazı ────────────────────────────────────────────────────────


class OzelOdaSablonModal(discord.ui.Modal):
    def __init__(self, panel: OzelOdaKurulumPaneli) -> None:
        super().__init__(title=metin("Oda Şablonu & Boş Bekleme", "Room Template & Cleanup Delay"))
        self.panel = panel
        self.sablon = discord.ui.TextInput(
            label=metin("Oda ad şablonu ({kullanici})", "Room name template ({user})"),
            default=str(panel.ayar.get("ad_sablonu") or metin("{kullanici} Odası", "{user}'s Room"))[:50],
            max_length=50,
            required=True,
        )
        self.limit = discord.ui.TextInput(
            label=metin("Varsayılan kişi limiti (0 = sınırsız)", "Default user limit (0 = unlimited)"),
            default=str(panel.ayar.get("varsayilan_limit", 0)),
            max_length=2,
            required=True,
        )
        self.sure = discord.ui.TextInput(
            label=metin("Boş kalınca silme süresi (saniye, 5-300)", "Empty room delete delay (seconds, 5-300)"),
            default=str(panel.ayar.get("bos_silme_suresi", 30)),
            max_length=3,
            required=True,
        )
        self.add_item(self.sablon)
        self.add_item(self.limit)
        self.add_item(self.sure)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        try:
            lim = max(0, min(99, int(self.limit.value.strip())))
            sn = max(5, min(300, int(self.sure.value.strip())))
        except ValueError:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz Sayı", "Invalid Number"),
                    metin("Limit ve süre alanları tam sayı olmalıdır.", "Limit and delay must be whole numbers."),
                ),
                gizli=True,
            )
            return
        self.panel.ayar = await db.ozel_oda_ayar_guncelle(
            self.panel.guild.id,
            ad_sablonu=self.sablon.value.strip(),
            varsayilan_limit=lim,
            bos_silme_suresi=sn,
        )
        self.panel._kur()
        await self.panel._yenile(interaction)


class OzelOdaKurulumPaneli(discord.ui.LayoutView):
    def __init__(self, guild: discord.Guild, kullanici_id: int, ayar: dict[str, Any]) -> None:
        super().__init__(timeout=300.0)
        self.guild = guild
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
        a = self.ayar
        aktif = bool(a.get("aktif"))
        hub = a.get("hub_id")
        kat = a.get("kategori_id")
        govde = "\n".join(
            [
                f"**{metin('Durum', 'Status')}:** `[{_durum(aktif)}]`",
                f"**{metin('Oluşturma Kanalı (Hub)', 'Join-to-Create Channel')}:** {f'<#{hub}>' if hub else metin('Seçilmedi', 'Not set')}",
                f"**{metin('Hedef Kategori', 'Target Category')}:** {f'<#{kat}>' if kat else metin('Hub kategorisi', 'Hub category')}",
                f"**{metin('Ad Şablonu', 'Name Template')}:** `{a.get('ad_sablonu', '{kullanici} Odası')}`",
                f"**{metin('Varsayılan Limit / Silme Gecikmesi', 'Default Limit / Delete Delay')}:** `{a.get('varsayilan_limit', 0)}` / `{a.get('bos_silme_suresi', 30)}s`",
            ]
        )
        ogeler: list[discord.ui.Item[Any]] = [
            discord.ui.TextDisplay(f"### {metin('Özel Ses Odaları Kurulumu', 'Temp Voice Channels Setup')}\n{govde}"),
            discord.ui.Separator(visible=True),
        ]

        hub_sec = discord.ui.ChannelSelect(
            placeholder=metin("Oda oluşturma (Hub) ses kanalını seç...", "Select Join-to-Create voice channel..."),
            channel_types=[discord.ChannelType.voice],
            min_values=0,
            max_values=1,
        )

        async def _hub_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            sec = hub_sec.values[0] if hub_sec.values else None
            self.ayar = await db.ozel_oda_ayar_guncelle(
                self.guild.id,
                hub_id=sec.id if sec else None,
                kategori_id=(sec.category_id if sec and not self.ayar.get("kategori_id") else self.ayar.get("kategori_id")),
                aktif=bool(sec),
            )
            self._kur()
            await self._yenile(interaction)

        hub_sec.callback = _hub_cb
        ogeler.append(discord.ui.ActionRow(hub_sec))

        kat_sec = discord.ui.ChannelSelect(
            placeholder=metin("Yeni odaların açılacağı kategoriyi seç...", "Select category for created rooms..."),
            channel_types=[discord.ChannelType.category],
            min_values=0,
            max_values=1,
        )

        async def _kat_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            cid = kat_sec.values[0].id if kat_sec.values else None
            self.ayar = await db.ozel_oda_ayar_guncelle(self.guild.id, kategori_id=cid)
            self._kur()
            await self._yenile(interaction)

        kat_sec.callback = _kat_cb
        ogeler.append(discord.ui.ActionRow(kat_sec))

        oto_btn = discord.ui.Button(
            label=metin("Tek Tıkla Otomatik Kur", "Auto-Create Category & Hub"),
            style=discord.ButtonStyle.success,
        )

        async def _oto_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            try:
                kat_obj = await self.guild.create_category(
                    metin("Özel Ses Odaları", "Temp Voice Rooms"),
                    reason="MezarBot ozel oda otomatik kurulum",
                )
                hub_obj = await self.guild.create_voice_channel(
                    metin("+ Oda Oluştur", "+ Join to Create"),
                    category=kat_obj,
                    reason="MezarBot ozel oda otomatik kurulum",
                )
            except discord.Forbidden:
                await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
                return
            self.ayar = await db.ozel_oda_ayar_guncelle(
                self.guild.id,
                aktif=True,
                kategori_id=kat_obj.id,
                hub_id=hub_obj.id,
            )
            self._kur()
            await self._yenile(interaction)

        oto_btn.callback = _oto_cb

        durum_btn = discord.ui.Button(
            label=metin(f"Sistem: {_durum(aktif)}", f"System: {_durum(aktif)}"),
            style=discord.ButtonStyle.primary if aktif else discord.ButtonStyle.secondary,
        )

        async def _durum_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            self.ayar = await db.ozel_oda_ayar_guncelle(self.guild.id, aktif=not aktif)
            self._kur()
            await self._yenile(interaction)

        durum_btn.callback = _durum_cb

        sablon_btn = discord.ui.Button(
            label=metin("Şablon & Süre", "Template & Delay"),
            style=discord.ButtonStyle.secondary,
        )

        async def _sablon_cb(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(OzelOdaSablonModal(self))

        sablon_btn.callback = _sablon_cb
        ogeler.append(discord.ui.ActionRow(oto_btn, durum_btn, sablon_btn))
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_ANA if (aktif and hub) else RENK_UYARI))


# ── OzelOda Cog ──────────────────────────────────────────────────────────────


class OzelOda(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._silme_gorevleri: dict[int, asyncio.Task[None]] = {}
        self._olusturma_bekleme: dict[int, float] = {}

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(OdaKontrolButon)

    async def cog_unload(self) -> None:
        for t in self._silme_gorevleri.values():
            t.cancel()
        self._silme_gorevleri.clear()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        # Başlangıçta silinmiş veya boş kalmış eski geçici odaları temizle
        for oda in await db.sunucu_ozel_odalari():
            cid = int(oda["kanal_id"])
            guild = self.bot.get_guild(int(oda["sunucu_id"]))
            if not guild:
                continue
            kanal = guild.get_channel(cid)
            if not isinstance(kanal, discord.VoiceChannel):
                await db.ozel_oda_sil(cid)
                continue
            if not any(not m.bot for m in kanal.members):
                self._silme_planla(kanal, 10)

    def _silme_planla(self, kanal: discord.VoiceChannel, gecikme: int) -> None:
        eski = self._silme_gorevleri.pop(kanal.id, None)
        if eski and not eski.done():
            eski.cancel()

        async def _sil() -> None:
            try:
                await asyncio.sleep(max(3, gecikme))
                guncel = kanal.guild.get_channel(kanal.id)
                if not isinstance(guncel, discord.VoiceChannel):
                    await db.ozel_oda_sil(kanal.id)
                    return
                if any(not m.bot for m in guncel.members):
                    return
                try:
                    await guncel.delete(reason="MezarBot bos ozel oda temizligi")
                except discord.HTTPException:
                    pass
                await db.ozel_oda_sil(kanal.id)
            except asyncio.CancelledError:
                return
            finally:
                self._silme_gorevleri.pop(kanal.id, None)

        self._silme_gorevleri[kanal.id] = asyncio.create_task(_sil())

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot or before.channel == after.channel:
            return

        # 1) Ayrıldığı kanal özel oda ise ve boşaldıysa silme planla
        if isinstance(before.channel, discord.VoiceChannel):
            eski_oda = await db.ozel_oda_getir(before.channel.id)
            if eski_oda and not any(not m.bot for m in before.channel.members):
                ayar = await db.ozel_oda_ayar_getir(member.guild.id)
                self._silme_planla(before.channel, int(ayar.get("bos_silme_suresi", 30)))

        # 2) Katıldığı kanal özel oda ise bekleyen silmeyi iptal et
        if isinstance(after.channel, discord.VoiceChannel):
            gorev = self._silme_gorevleri.pop(after.channel.id, None)
            if gorev and not gorev.done():
                gorev.cancel()

            # 3) Hub kanalına katıldıysa yeni özel oda oluştur
            ayar = await db.ozel_oda_ayar_getir(member.guild.id)
            if not ayar.get("aktif") or ayar.get("hub_id") != after.channel.id:
                return

            mevcut = await db.kullanici_ozel_odasi(member.guild.id, member.id)
            if mevcut:
                var_kanal = member.guild.get_channel(int(mevcut["kanal_id"]))
                if isinstance(var_kanal, discord.VoiceChannel):
                    try:
                        await member.move_to(var_kanal, reason="Mevcut ozel odaya yonlendirildi")
                    except discord.HTTPException:
                        pass
                    return
                await db.ozel_oda_sil(int(mevcut["kanal_id"]))

            sablon = str(ayar.get("ad_sablonu") or metin("{kullanici} Odası", "{user}'s Room"))
            oda_adi = (
                sablon.replace("{kullanici}", member.display_name)
                .replace("{user}", member.display_name)
            )[:60]
            kategori = (
                member.guild.get_channel(int(ayar["kategori_id"]))
                if ayar.get("kategori_id")
                else after.channel.category
            )
            if not isinstance(kategori, discord.CategoryChannel):
                kategori = after.channel.category

            izinler = {
                member: discord.PermissionOverwrite(
                    view_channel=True,
                    connect=True,
                    manage_channels=True,
                    move_members=True,
                )
            }
            if member.guild.me:
                izinler[member.guild.me] = discord.PermissionOverwrite(
                    view_channel=True,
                    connect=True,
                    manage_channels=True,
                    move_members=True,
                    send_messages=True,
                )

            try:
                yeni_kanal = await member.guild.create_voice_channel(
                    name=oda_adi,
                    category=kategori,
                    user_limit=int(ayar.get("varsayilan_limit", 0)),
                    overwrites=izinler,
                    reason=f"Ozel oda: {member}",
                )
            except discord.HTTPException as hata:
                logger.warning("Özel oda oluşturulamadı (%s): %s", member.guild.id, hata)
                return

            try:
                await member.move_to(yeni_kanal, reason="Ozel odaya tasindi")
            except discord.HTTPException:
                pass

            oda_verisi = {
                "kanal_id": yeni_kanal.id,
                "sunucu_id": member.guild.id,
                "sahip_id": member.id,
                "kilitli": 0,
                "gizli": 0,
            }
            panel_msg_id: int | None = None
            try:
                panel_msg = await yeni_kanal.send(view=oda_kontrol_karti(yeni_kanal, oda_verisi))
                panel_msg_id = panel_msg.id
            except discord.HTTPException:
                pass

            await db.ozel_oda_kaydet(
                yeni_kanal.id,
                member.guild.id,
                member.id,
                kilitli=False,
                gizli=False,
                panel_mesaj_id=panel_msg_id,
            )

    @app_commands.command(
        name=komut_adi("ozel-oda", "temp-voice"),
        description=aciklama(
            "Geçici özel ses odaları sistemini kurar ve yönetir",
            "Configure and manage temporary voice channels",
        ),
    )
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def ozel_oda(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        ayar = await db.ozel_oda_ayar_getir(interaction.guild.id)
        await guvenli_yanit(
            interaction,
            view=OzelOdaKurulumPaneli(interaction.guild, interaction.user.id, ayar),
            gizli=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(OzelOda(bot))
