"""
MezarBot v2 — Sunucu Yardımcı Araç Paketi.

- `/karsilama` (`/welcome`): Etkileşimli kurulum + Canlı Önizleme.
- `/otorol` (`/autorole`): Otomatik giriş rolü + Kalıcı Roller (StickyRoles).
- `/rol-panel` (`/role-panel`): Modern buton / seçim menüsü rol paneli oluşturucu.
- `/sabitle` (`/sticky`): Akıllı gecikmeli Yapışkan Mesaj (Sticky Message).
- `/cekilis` (`/giveaway`): Tek tıkla katılımlı çekiliş + otomatik kazanan + yeniden çekim.
- `/hatirlat` (`/remind`): Türkçe/İngilizce süre çözücü destekli kişisel hatırlatıcı.
- `/anket` (`/poll`): Çok seçenekli, canlı yüzde çubuklu buton anketi.
- `/oneri` (`/suggest`): Olumlu/olumsuz oy butonlu topluluk öneri kutusu.
- `/bilgi` (`/info`): Sunucu, üye, bot ve avatar bilgi kartları.
"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import Any

import aiohttp
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands, tasks

from database import db
from dil import aciklama, komut_adi, metin, secenek_adi
from utils.errors import hata_gonder
from utils.timeparse import sure_bicimle, sure_coz
from utils.ui_kit import (
    RENK_ANA,
    RENK_BILGI,
    RENK_MOR,
    RENK_UYARI,
    basari_karti,
    bilgi_karti,
    embed_olustur,
    guvenli_ertele,
    guvenli_yanit,
    hata_karti,
    kart_olustur,
)

logger = logging.getLogger("MezarBot.Sunucu")


def _durum(acik: bool) -> str:
    return metin("AÇIK", "ON") if acik else metin("KAPALI", "OFF")


def _karsilama_metni_doldur(sablon: str, member: discord.Member) -> str:
    return (
        sablon.replace("{uye}", member.mention)
        .replace("{member}", member.mention)
        .replace("{kullanici}", member.display_name)
        .replace("{user}", member.display_name)
        .replace("{sunucu}", member.guild.name)
        .replace("{server}", member.guild.name)
        .replace("{sayi}", str(member.guild.member_count or 0))
        .replace("{count}", str(member.guild.member_count or 0))
    )


# ── Kalıcı Dinamik Öğeler (Rol Paneli, Çekiliş, Öneri) ───────────────────────


class RolButonItem(
    discord.ui.DynamicItem[discord.ui.Button[Any]],
    template=r"mezar:rolbtn:(?P<rol_id>\d+):(?P<coklu>[01])",
):
    def __init__(self, rol_id: int, etiket: str, coklu: bool = True) -> None:
        super().__init__(
            discord.ui.Button(
                label=etiket[:80],
                style=discord.ButtonStyle.secondary,
                custom_id=f"mezar:rolbtn:{rol_id}:{1 if coklu else 0}",
            )
        )
        self.rol_id = rol_id
        self.coklu = coklu

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button[Any],
        match: re.Match[str],
    ) -> RolButonItem:
        return cls(
            int(match.group("rol_id")),
            item.label or "Role",
            match.group("coklu") == "1",
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        rol = interaction.guild.get_role(self.rol_id)
        if rol is None:
            await hata_gonder(interaction, "bulunamadi")
            return
        try:
            if rol in interaction.user.roles:
                await interaction.user.remove_roles(rol, reason="MezarBot rol paneli")
                mesaj = metin("{rol} rolü kaldırıldı.", "Removed role {rol}.", rol=rol.mention)
            else:
                if not self.coklu and interaction.message:
                    panel = await db.rol_paneli_getir(interaction.message.id)
                    if panel:
                        diger_idler = {int(r["id"]) for r in panel.get("roller") or [] if int(r["id"]) != rol.id}
                        kaldirilacak = [r for r in interaction.user.roles if r.id in diger_idler]
                        if kaldirilacak:
                            await interaction.user.remove_roles(*kaldirilacak, reason="MezarBot tekli rol seçimi")
                await interaction.user.add_roles(rol, reason="MezarBot rol paneli")
                mesaj = metin("{rol} rolü verildi.", "Assigned role {rol}.", rol=rol.mention)
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Rolleri Yönet", "Manage Roles"))
            return
        await guvenli_yanit(interaction, content=mesaj, gizli=True)


class RolSeciciItem(
    discord.ui.DynamicItem[discord.ui.Select[Any]],
    template=r"mezar:rolsel:(?P<coklu>[01]):(?P<anahtar>[a-zA-Z0-9]+)",
):
    def __init__(
        self,
        coklu: bool,
        anahtar: str,
        secenekler: list[discord.SelectOption] | None = None,
    ) -> None:
        opts = secenekler or [discord.SelectOption(label="-", value="0")]
        super().__init__(
            discord.ui.Select(
                placeholder=metin("Almak veya bırakmak istediğin rolleri seç...", "Select roles to toggle..."),
                min_values=0,
                max_values=len(opts) if coklu else 1,
                options=opts,
                custom_id=f"mezar:rolsel:{1 if coklu else 0}:{anahtar}",
            )
        )
        self.coklu = coklu
        self.anahtar = anahtar

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Select[Any],
        match: re.Match[str],
    ) -> RolSeciciItem:
        return cls(match.group("coklu") == "1", match.group("anahtar"), list(item.options))

    async def callback(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.message:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        panel = await db.rol_paneli_getir(interaction.message.id)
        if not panel:
            await hata_gonder(interaction, "bulunamadi")
            return
        panel_rol_idleri = {int(r["id"]) for r in panel.get("roller") or []}
        secilen_idler = {int(v) for v in self.item.values if v.isdigit()} & panel_rol_idleri

        eklenecek = [
            interaction.guild.get_role(rid)
            for rid in secilen_idler
            if interaction.guild.get_role(rid) not in interaction.user.roles
        ]
        kaldirilacak = [
            r for r in interaction.user.roles if r.id in panel_rol_idleri and r.id not in secilen_idler
        ]
        eklenecek_temiz = [r for r in eklenecek if r is not None]

        try:
            if eklenecek_temiz:
                await interaction.user.add_roles(*eklenecek_temiz, reason="MezarBot rol paneli")
            if kaldirilacak:
                await interaction.user.remove_roles(*kaldirilacak, reason="MezarBot rol paneli")
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Rolleri Yönet", "Manage Roles"))
            return

        parcalar: list[str] = []
        if eklenecek_temiz:
            parcalar.append(
                metin("Eklendi: ", "Added: ") + ", ".join(r.mention for r in eklenecek_temiz)
            )
        if kaldirilacak:
            parcalar.append(
                metin("Kaldırıldı: ", "Removed: ") + ", ".join(r.mention for r in kaldirilacak)
            )
        mesaj = "\n".join(parcalar) or metin("Rollerinde değişiklik yapılmadı.", "No role changes applied.")
        await guvenli_yanit(interaction, content=mesaj, gizli=True)


class CekilisKatilItem(
    discord.ui.DynamicItem[discord.ui.Button[Any]],
    template=r"mezar:cekilis:(?P<anahtar>[a-zA-Z0-9]+)",
):
    def __init__(self, anahtar: str, katilimci_sayisi: int = 0, kapali: bool = False) -> None:
        etiket = (
            metin("Çekiliş Sona Erdi", "Giveaway Ended")
            if kapali
            else metin(f"Katıl ({katilimci_sayisi})", f"Enter ({katilimci_sayisi})")
        )
        super().__init__(
            discord.ui.Button(
                label=etiket,
                style=discord.ButtonStyle.secondary if kapali else discord.ButtonStyle.success,
                disabled=kapali,
                custom_id=f"mezar:cekilis:{anahtar}",
            )
        )
        self.anahtar = anahtar

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button[Any],
        match: re.Match[str],
    ) -> CekilisKatilItem:
        return cls(match.group("anahtar"))

    async def callback(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.message:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        kayit = await db.cekilis_getir(mesaj_id=interaction.message.id)
        if not kayit or kayit.get("bitti"):
            await guvenli_yanit(
                interaction,
                content=metin("Bu çekiliş sona ermiş.", "This giveaway has already ended."),
                gizli=True,
            )
            return

        gerekli_rol_id = kayit.get("gerekli_rol_id")
        if gerekli_rol_id:
            rol = interaction.guild.get_role(int(gerekli_rol_id))
            if rol and rol not in interaction.user.roles:
                await guvenli_yanit(
                    interaction,
                    content=metin(
                        "Bu çekilişe katılmak için {rol} rolüne sahip olmalısın.",
                        "You need the {rol} role to enter this giveaway.",
                        rol=rol.mention,
                    ),
                    gizli=True,
                )
                return

        katildi, toplam = await db.cekilis_katilim_degistir(interaction.message.id, interaction.user.id)
        guncel_gorunum = _cekilis_karti_olustur(kayit, toplam, self.anahtar)
        try:
            await interaction.message.edit(view=guncel_gorunum)
        except discord.HTTPException:
            pass

        mesaj = (
            metin("Çekilişe katıldın. Bol şans!", "You entered the giveaway. Good luck!")
            if katildi
            else metin("Çekilişten ayrıldın.", "You left the giveaway.")
        )
        await guvenli_yanit(interaction, content=mesaj, gizli=True)


class OneriOyItem(
    discord.ui.DynamicItem[discord.ui.Button[Any]],
    template=r"mezar:oneri:(?P<yon>art|eks):(?P<anahtar>[a-zA-Z0-9]+)",
):
    def __init__(self, yon: str, anahtar: str, sayi: int = 0) -> None:
        etiket = (
            metin(f"Katılıyorum ({sayi})", f"Upvote ({sayi})")
            if yon == "art"
            else metin(f"Katılmıyorum ({sayi})", f"Downvote ({sayi})")
        )
        super().__init__(
            discord.ui.Button(
                label=etiket,
                style=discord.ButtonStyle.success if yon == "art" else discord.ButtonStyle.danger,
                custom_id=f"mezar:oneri:{yon}:{anahtar}",
            )
        )
        self.yon = yon
        self.anahtar = anahtar

    @classmethod
    async def from_custom_id(
        cls,
        interaction: discord.Interaction,
        item: discord.ui.Button[Any],
        match: re.Match[str],
    ) -> OneriOyItem:
        return cls(match.group("yon"), match.group("anahtar"))

    async def callback(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        if not interaction.message:
            return
        arti, eksi = await db.oneri_oy_ver(
            interaction.message.id, interaction.user.id, olumlu=(self.yon == "art")
        )
        kayit = await db.oneri_getir(interaction.message.id)
        if not kayit:
            return
        gorunum = _oneri_karti_olustur(
            kayit["icerik"],
            kayit["kullanici_id"],
            arti,
            eksi,
            self.anahtar,
        )
        try:
            await interaction.message.edit(view=gorunum)
        except discord.HTTPException:
            pass


def _cekilis_karti_olustur(
    kayit: dict[str, Any],
    katilimci_sayisi: int,
    anahtar: str,
    *,
    bitti: bool = False,
    kazananlar: list[int] | None = None,
) -> discord.ui.LayoutView:
    bitis_ts = int(kayit["bitis_ts"])
    gerekli_rol = kayit.get("gerekli_rol_id")
    satirlar = [
        f"**{metin('Ödül', 'Prize')}:** {kayit['odul']}",
        f"**{metin('Kazanan Sayısı', 'Winners')}:** {kayit.get('kazanan_sayisi', 1)}",
        f"**{metin('Katılımcı', 'Entries')}:** {katilimci_sayisi}",
        f"**{metin('Bitiş', 'Ends')}:** <t:{bitis_ts}:R> (<t:{bitis_ts}:f>)",
    ]
    if gerekli_rol:
        satirlar.append(f"**{metin('Gerekli Rol', 'Required Role')}:** <@&{gerekli_rol}>")
    if bitti:
        if kazananlar:
            satirlar.append(
                f"**{metin('Kazananlar', 'Winners')}:** " + ", ".join(f"<@{k}>" for k in kazananlar)
            )
        else:
            satirlar.append(f"**{metin('Sonuç', 'Result')}:** {metin('Yeterli katılımcı yoktu.', 'Not enough entries.')}")

    btn = CekilisKatilItem(anahtar, katilimci_sayisi, kapali=bitti)
    return kart_olustur(
        metin("Çekiliş Sona Erdi", "Giveaway Ended") if bitti else metin("Çekiliş Başladı", "Giveaway Live"),
        "\n".join(satirlar),
        renk=RENK_BILGI if bitti else RENK_ANA,
        bilesenler=[discord.ui.ActionRow(btn)],
        alt_bilgi=metin(
            "Başlatan ID: {uid}",
            "Hosted by ID: {uid}",
            uid=kayit.get("baslatan_id", "-"),
        ),
        zaman_asimi=None,
    )


def _oneri_karti_olustur(
    icerik: str, kullanici_id: int, arti: int, eksi: int, anahtar: str
) -> discord.ui.LayoutView:
    toplam = arti + eksi
    oran = f" ({round(100 * arti / toplam)}%)" if toplam > 0 else ""
    govde = (
        f"{icerik}\n\n"
        f"**{metin('Öneren', 'Submitted by')}:** <@{kullanici_id}>\n"
        f"**{metin('Oy Dağılımı', 'Votes')}:** +{arti} / -{eksi}{oran}"
    )
    row = discord.ui.ActionRow(
        OneriOyItem("art", anahtar, arti),
        OneriOyItem("eks", anahtar, eksi),
    )
    return kart_olustur(
        metin("Topluluk Önerisi", "Community Suggestion"),
        govde,
        renk=RENK_MOR,
        bilesenler=[row],
        zaman_asimi=None,
    )


# ── Karşılama Kurulum Paneli ─────────────────────────────────────────────────


class KarsilamaMesajModal(discord.ui.Modal):
    def __init__(self, panel: KarsilamaPaneli) -> None:
        super().__init__(title=metin("Karşılama & Ayrılma Mesajları", "Welcome & Leave Messages"))
        self.panel = panel
        self.giris = discord.ui.TextInput(
            label=metin("Giriş mesajı ({uye}, {sunucu}, {sayi})", "Welcome message ({member}, {server}, {count})"),
            style=discord.TextStyle.paragraph,
            default=str(panel.ayar.get("giris_mesaj") or metin("Hoş geldin {uye}! Artık {sayi} kişiyiz.", "Welcome {member}! We now have {count} members."))[:800],
            max_length=800,
            required=True,
        )
        self.cikis = discord.ui.TextInput(
            label=metin("Ayrılma mesajı (isteğe bağlı)", "Leave message (optional)"),
            style=discord.TextStyle.paragraph,
            default=str(panel.ayar.get("cikis_mesaj") or metin("{kullanici} aramızdan ayrıldı.", "{user} has left the server."))[:800],
            max_length=800,
            required=False,
        )
        self.add_item(self.giris)
        self.add_item(self.cikis)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        self.panel.ayar = await db.karsilama_ayar_guncelle(
            self.panel.guild_id,
            giris_mesaj=self.giris.value.strip(),
            cikis_mesaj=self.cikis.value.strip(),
        )
        self.panel._kur()
        await self.panel._yenile(interaction)


class KarsilamaPaneli(discord.ui.LayoutView):
    def __init__(self, guild_id: int, kullanici_id: int, ayar: dict[str, Any]) -> None:
        super().__init__(timeout=300.0)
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
        gk = self.ayar.get("giris_kanal_id")
        ck = self.ayar.get("cikis_kanal_id")
        gm = self.ayar.get("giris_mesaj") or metin("Hoş geldin {uye}!", "Welcome {member}!")
        cm = self.ayar.get("cikis_mesaj") or metin("Ayarlanmadı", "Not set")
        govde = (
            f"**{metin('Giriş Kanalı', 'Welcome Channel')}:** {f'<#{gk}>' if gk else metin('Kapalı', 'Off')}\n"
            f"**{metin('Giriş Mesajı', 'Welcome Message')}:** {gm[:200]}\n"
            f"**{metin('Ayrılma Kanalı', 'Leave Channel')}:** {f'<#{ck}>' if ck else metin('Kapalı', 'Off')}\n"
            f"**{metin('Ayrılma Mesajı', 'Leave Message')}:** {cm[:200]}"
        )
        ogeler: list[discord.ui.Item[Any]] = [
            discord.ui.TextDisplay(f"### {metin('Karşılama Sistemi', 'Welcome & Leave System')}\n{govde}"),
            discord.ui.Separator(visible=True),
        ]

        giris_sec = discord.ui.ChannelSelect(
            placeholder=metin("Karşılama (giriş) kanalını seç...", "Select welcome channel..."),
            channel_types=[discord.ChannelType.text],
            min_values=0,
            max_values=1,
        )

        async def _giris_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            cid = giris_sec.values[0].id if giris_sec.values else None
            self.ayar = await db.karsilama_ayar_guncelle(self.guild_id, giris_kanal_id=cid)
            self._kur()
            await self._yenile(interaction)

        giris_sec.callback = _giris_cb
        ogeler.append(discord.ui.ActionRow(giris_sec))

        cikis_sec = discord.ui.ChannelSelect(
            placeholder=metin("Ayrılma kanalını seç...", "Select leave channel..."),
            channel_types=[discord.ChannelType.text],
            min_values=0,
            max_values=1,
        )

        async def _cikis_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            cid = cikis_sec.values[0].id if cikis_sec.values else None
            self.ayar = await db.karsilama_ayar_guncelle(self.guild_id, cikis_kanal_id=cid)
            self._kur()
            await self._yenile(interaction)

        cikis_sec.callback = _cikis_cb
        ogeler.append(discord.ui.ActionRow(cikis_sec))

        mesaj_btn = discord.ui.Button(
            label=metin("Mesajları Düzenle", "Edit Messages"),
            style=discord.ButtonStyle.primary,
        )

        async def _mesaj_cb(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(KarsilamaMesajModal(self))

        mesaj_btn.callback = _mesaj_cb

        onizle_btn = discord.ui.Button(
            label=metin("Canlı Önizleme", "Live Preview"),
            style=discord.ButtonStyle.success,
        )

        async def _onizle_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, gizli=True)
            if not isinstance(interaction.user, discord.Member):
                return
            onizleme_metin = _karsilama_metni_doldur(str(gm), interaction.user)
            kart = kart_olustur(
                metin("Canlı Karşılama Önizlemesi", "Live Welcome Preview"),
                onizleme_metin,
                renk=RENK_ANA,
                alt_bilgi=interaction.user.guild.name,
            )
            await guvenli_yanit(interaction, view=kart, gizli=True)

        onizle_btn.callback = _onizle_cb
        ogeler.append(discord.ui.ActionRow(mesaj_btn, onizle_btn))
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_ANA if gk else RENK_UYARI))


# ── Otorol & Kalıcı Roller Paneli ────────────────────────────────────────────


class OtorolPaneli(discord.ui.LayoutView):
    def __init__(self, guild_id: int, kullanici_id: int, ayar: dict[str, Any]) -> None:
        super().__init__(timeout=240.0)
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
        oto = self.ayar.get("otorol_id")
        kalici = bool(self.ayar.get("kalici_roller_aktif"))
        govde = (
            f"**{metin('Giriş Otorolü', 'Auto-Role on Join')}:** {f'<@&{oto}>' if oto else metin('Kapalı', 'Disabled')}\n"
            f"**{metin('Kalıcı Roller', 'Sticky Roles')}:** `[{_durum(kalici)}]`\n"
            f"-# {metin('Kalıcı Roller açıkken sunucudan ayrılıp geri dönen üyelerin önceki rolleri otomatik geri verilir.', 'When Sticky Roles is enabled, returning members automatically regain their previous roles.')}"
        )
        ogeler: list[discord.ui.Item[Any]] = [
            discord.ui.TextDisplay(f"### {metin('Otorol & Kalıcı Roller', 'Auto-Role & Sticky Roles')}\n{govde}"),
            discord.ui.Separator(visible=True),
        ]

        rol_sec = discord.ui.RoleSelect(
            placeholder=metin("Yeni üyelere verilecek rolü seç (temizlemek için boş bırak)...", "Select auto-role for new members..."),
            min_values=0,
            max_values=1,
        )

        async def _rol_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            rid = rol_sec.values[0].id if rol_sec.values else None
            self.ayar = await db.karsilama_ayar_guncelle(self.guild_id, otorol_id=rid)
            self._kur()
            await self._yenile(interaction)

        rol_sec.callback = _rol_cb
        ogeler.append(discord.ui.ActionRow(rol_sec))

        kalici_btn = discord.ui.Button(
            label=metin(
                f"Kalıcı Roller: {_durum(kalici)}",
                f"Sticky Roles: {_durum(kalici)}",
            ),
            style=discord.ButtonStyle.success if kalici else discord.ButtonStyle.secondary,
        )

        async def _kalici_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            self.ayar = await db.karsilama_ayar_guncelle(self.guild_id, kalici_roller_aktif=not kalici)
            self._kur()
            await self._yenile(interaction)

        kalici_btn.callback = _kalici_cb
        ogeler.append(discord.ui.ActionRow(kalici_btn))
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_ANA if (oto or kalici) else RENK_BILGI))


# ── Rol Paneli Oluşturucu ────────────────────────────────────────────────────


class RolPanelMetinModal(discord.ui.Modal):
    def __init__(self, kurucu: RolPanelKurucu) -> None:
        super().__init__(title=metin("Rol Paneli Başlık & Açıklama", "Role Panel Title & Description"))
        self.kurucu = kurucu
        self.baslik = discord.ui.TextInput(
            label=metin("Panel Başlığı", "Panel Title"),
            default=kurucu.baslik[:100],
            max_length=100,
            required=True,
        )
        self.aciklama_in = discord.ui.TextInput(
            label=metin("Açıklama", "Description"),
            style=discord.TextStyle.paragraph,
            default=kurucu.aciklama_metni[:600],
            max_length=600,
            required=True,
        )
        self.add_item(self.baslik)
        self.add_item(self.aciklama_in)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        self.kurucu.baslik = self.baslik.value.strip()
        self.kurucu.aciklama_metni = self.aciklama_in.value.strip()
        self.kurucu._kur()
        await self.kurucu._yenile(interaction)


class RolPanelKurucu(discord.ui.LayoutView):
    def __init__(self, guild: discord.Guild, kullanici_id: int) -> None:
        super().__init__(timeout=300.0)
        self.guild = guild
        self.kullanici_id = kullanici_id
        self.baslik = metin("Rol Seçimi", "Role Selection")
        self.aciklama_metni = metin(
            "Aşağıdan istediğin rolleri tek tıkla alabilir veya bırakabilirsin.",
            "Choose the roles you want to add or remove below.",
        )
        self.tip = "buton"  # buton | menu
        self.coklu = True
        self.roller: list[discord.Role] = []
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
        rol_metin = ", ".join(r.mention for r in self.roller) or metin("Henüz rol seçilmedi", "No roles selected yet")
        tip_metin = (
            metin("Butonlar", "Buttons")
            if self.tip == "buton"
            else metin("Açılır Menü", "Select Menu")
        )
        secim_metin = (
            metin("Çoklu Seçim", "Multi-Select")
            if self.coklu
            else metin("Tekli Seçim", "Single-Select")
        )
        govde = (
            f"**{metin('Başlık', 'Title')}:** {self.baslik}\n"
            f"**{metin('Açıklama', 'Description')}:** {self.aciklama_metni}\n"
            f"**{metin('Görünüm', 'Mode')}:** {tip_metin} • {secim_metin}\n"
            f"**{metin('Seçili Roller', 'Selected Roles')}:** {rol_metin}"
        )
        ogeler: list[discord.ui.Item[Any]] = [
            discord.ui.TextDisplay(f"### {metin('Rol Paneli Oluşturucu', 'Role Panel Builder')}\n{govde}"),
            discord.ui.Separator(visible=True),
        ]

        rol_sec = discord.ui.RoleSelect(
            placeholder=metin("Panele eklenecek rolleri seç (en fazla 10)...", "Select roles to include (up to 10)..."),
            min_values=1,
            max_values=10,
        )

        async def _rol_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            self.roller = [
                r for r in rol_sec.values if not r.is_default() and not r.managed
            ]
            self._kur()
            await self._yenile(interaction)

        rol_sec.callback = _rol_cb
        ogeler.append(discord.ui.ActionRow(rol_sec))

        metin_btn = discord.ui.Button(
            label=metin("Başlık & Metin", "Title & Text"),
            style=discord.ButtonStyle.secondary,
        )

        async def _metin_cb(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(RolPanelMetinModal(self))

        metin_btn.callback = _metin_cb

        tip_btn = discord.ui.Button(
            label=metin(f"Tip: {tip_metin}", f"Style: {tip_metin}"),
            style=discord.ButtonStyle.secondary,
        )

        async def _tip_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            self.tip = "menu" if self.tip == "buton" else "buton"
            self._kur()
            await self._yenile(interaction)

        tip_btn.callback = _tip_cb

        coklu_btn = discord.ui.Button(
            label=secim_metin,
            style=discord.ButtonStyle.secondary,
        )

        async def _coklu_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, dusunuyor=False)
            self.coklu = not self.coklu
            self._kur()
            await self._yenile(interaction)

        coklu_btn.callback = _coklu_cb

        yayinla_btn = discord.ui.Button(
            label=metin("Bu Kanala Yayınla", "Publish Here"),
            style=discord.ButtonStyle.success,
            disabled=not self.roller,
        )

        async def _yayinla_cb(interaction: discord.Interaction) -> None:
            await guvenli_ertele(interaction, gizli=True)
            kanal = interaction.channel
            if not isinstance(kanal, discord.TextChannel):
                await hata_gonder(interaction, "sunucu_gerekli")
                return
            bilesenler: list[discord.ui.Item[Any]] = []
            if self.tip == "buton":
                for i in range(0, len(self.roller), 5):
                    grup = self.roller[i : i + 5]
                    bilesenler.append(
                        discord.ui.ActionRow(
                            *(RolButonItem(r.id, r.name, self.coklu) for r in grup)
                        )
                    )
            else:
                anahtar = f"{int(time.time()) % 1000000:x}"
                opts = [
                    discord.SelectOption(label=r.name[:100], value=str(r.id))
                    for r in self.roller[:25]
                ]
                bilesenler.append(discord.ui.ActionRow(RolSeciciItem(self.coklu, anahtar, opts)))

            yayin_view = kart_olustur(
                self.baslik,
                self.aciklama_metni,
                renk=RENK_MOR,
                bilesenler=bilesenler,
                alt_bilgi=metin(
                    "Çoklu seçim açık" if self.coklu else "Tekli seçim modu",
                    "Multi-select enabled" if self.coklu else "Single-select mode",
                ),
                zaman_asimi=None,
            )
            try:
                mesaj = await kanal.send(view=yayin_view)
            except discord.Forbidden:
                await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Mesaj Gönder", "Send Messages"))
                return

            await db.rol_paneli_kaydet(
                mesaj.id,
                self.guild.id,
                kanal.id,
                self.baslik,
                self.aciklama_metni,
                self.tip,
                self.coklu,
                [{"id": r.id, "ad": r.name} for r in self.roller],
            )
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Rol Paneli Yayınlandı", "Role Panel Published"),
                    metin(
                        "{n} rollü panel bu kanala gönderildi ve yeniden başlatmalarda kalıcıdır.",
                        "Published a {n}-role panel to this channel (persistent across restarts).",
                        n=len(self.roller),
                    ),
                ),
                gizli=True,
            )

        yayinla_btn.callback = _yayinla_cb
        ogeler.append(discord.ui.ActionRow(metin_btn, tip_btn, coklu_btn, yayinla_btn))
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))


# ── Çok Seçenekli Buton Anketi ───────────────────────────────────────────────


class AnketView(discord.ui.LayoutView):
    def __init__(self, soru: str, secenekler: list[str], olusturan: discord.abc.User) -> None:
        super().__init__(timeout=3600.0)
        self.soru = soru
        self.secenekler = secenekler
        self.olusturan = olusturan
        self.oylar: dict[int, int] = {}  # user_id -> option_index
        self._kur()

    def _kur(self) -> None:
        self.clear_items()
        toplam = len(self.oylar)
        sayim = [0] * len(self.secenekler)
        for idx in self.oylar.values():
            if 0 <= idx < len(sayim):
                sayim[idx] += 1

        satirlar: list[str] = []
        for i, met in enumerate(self.secenekler):
            oy = sayim[i]
            yuzde = round(100 * oy / toplam) if toplam else 0
            dolu = round(yuzde / 10)
            cubuk = "█" * dolu + "░" * (10 - dolu)
            satirlar.append(f"**{i + 1}. {met}**\n`{cubuk}` **{yuzde}%** ({oy})")

        butonlar: list[discord.ui.Item[Any]] = []
        for i, met in enumerate(self.secenekler):
            btn = discord.ui.Button(
                label=f"{i + 1}. {met[:30]} ({sayim[i]})",
                style=discord.ButtonStyle.secondary,
            )

            async def _oy_cb(interaction: discord.Interaction, hedef: int = i) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                if self.oylar.get(interaction.user.id) == hedef:
                    self.oylar.pop(interaction.user.id, None)
                else:
                    self.oylar[interaction.user.id] = hedef
                self._kur()
                try:
                    await interaction.edit_original_response(view=self)
                except discord.HTTPException:
                    pass

            btn.callback = _oy_cb
            butonlar.append(btn)

        ogeler: list[discord.ui.Item[Any]] = [
            discord.ui.TextDisplay(f"### {self.soru}\n\n" + "\n\n".join(satirlar)),
            discord.ui.Separator(visible=True),
            discord.ui.ActionRow(*butonlar),
            discord.ui.TextDisplay(
                f"-# {metin('Toplam {n} oy • Başlatan: {ad}', 'Total {n} votes • Started by {ad}', n=toplam, ad=self.olusturan.display_name)}"
            ),
        ]
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))


# ── Sunucu Cog ───────────────────────────────────────────────────────────────


class Sunucu(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._yapiskan_kanallar: dict[int, dict[str, Any]] = {}
        self._yapiskan_gorevler: dict[int, asyncio.Task[None]] = {}
        self._yapiskan_kilit: dict[int, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(RolButonItem, RolSeciciItem, CekilisKatilItem, OneriOyItem)
        try:
            for y in await db.yapiskanlari_listele():
                if y.get("aktif"):
                    self._yapiskan_kanallar[int(y["kanal_id"])] = y
        except aiosqlite.Error:
            logger.debug("Yapışkan mesaj önbelleği on_ready sırasında yüklenecek.")
        if not self.zamanlayici_dongusu.is_running():
            self.zamanlayici_dongusu.start()

    @commands.Cog.listener()
    async def on_ready(self) -> None:
        if not self._yapiskan_kanallar:
            for y in await db.yapiskanlari_listele():
                if y.get("aktif"):
                    self._yapiskan_kanallar[int(y["kanal_id"])] = y

    async def cog_unload(self) -> None:
        self.zamanlayici_dongusu.cancel()
        for t in self._yapiskan_gorevler.values():
            t.cancel()
        self._yapiskan_gorevler.clear()

    # ── Karşılama & Kalıcı Roller Dinleyicileri ──

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return
        ayar = await db.karsilama_ayar_getir(member.guild.id)

        # Kalıcı roller geri yükleme
        if ayar.get("kalici_roller_aktif"):
            kayitli_idler = await db.kalici_roller_getir(member.guild.id, member.id)
            if kayitli_idler:
                verilecek = [
                    r
                    for rid in kayitli_idler
                    if (r := member.guild.get_role(rid)) is not None
                    and not r.is_default()
                    and not r.managed
                    and (member.guild.me is None or r < member.guild.me.top_role)
                ]
                if verilecek:
                    try:
                        await member.add_roles(*verilecek, reason="MezarBot kalıcı roller")
                    except discord.HTTPException:
                        pass

        # Otorol
        oto_id = ayar.get("otorol_id")
        if oto_id:
            rol = member.guild.get_role(int(oto_id))
            if rol and rol not in member.roles:
                try:
                    await member.add_roles(rol, reason="MezarBot otorol")
                except discord.HTTPException:
                    pass

        # Karşılama mesajı
        kanal_id = ayar.get("giris_kanal_id")
        if kanal_id:
            kanal = member.guild.get_channel(int(kanal_id))
            if isinstance(kanal, discord.TextChannel):
                sablon = ayar.get("giris_mesaj") or metin("Hoş geldin {uye}!", "Welcome {member}!")
                kart = kart_olustur(
                    metin("Yeni Üye Katıldı", "New Member Joined"),
                    _karsilama_metni_doldur(str(sablon), member),
                    renk=RENK_ANA,
                    alt_bilgi=metin(
                        "{sunucu} • {sayi}. üye",
                        "{sunucu} • Member #{sayi}",
                        sunucu=member.guild.name,
                        sayi=member.guild.member_count or 0,
                    ),
                )
                try:
                    await kanal.send(view=kart)
                except discord.HTTPException:
                    pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member) -> None:
        if member.bot:
            return
        ayar = await db.karsilama_ayar_getir(member.guild.id)

        if ayar.get("kalici_roller_aktif"):
            roller = [
                r.id for r in member.roles if not r.is_default() and not r.managed
            ]
            if roller:
                await db.kalici_roller_kaydet(member.guild.id, member.id, roller)

        kanal_id = ayar.get("cikis_kanal_id")
        if kanal_id:
            kanal = member.guild.get_channel(int(kanal_id))
            if isinstance(kanal, discord.TextChannel):
                sablon = ayar.get("cikis_mesaj") or metin("{kullanici} aramızdan ayrıldı.", "{user} has left the server.")
                kart = kart_olustur(
                    metin("Üye Ayrıldı", "Member Left"),
                    _karsilama_metni_doldur(str(sablon), member),
                    renk=RENK_BILGI,
                    alt_bilgi=member.guild.name,
                )
                try:
                    await kanal.send(view=kart)
                except discord.HTTPException:
                    pass

    # ── Yapışkan Mesaj (Sticky Message) Akıllı Debounce Dinleyicisi ──

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if not message.guild or not isinstance(message.channel, discord.TextChannel):
            return
        if self.bot.user and message.author.id == self.bot.user.id:
            return
        muzik_cog = self.bot.get_cog("MuzikCog")
        istek_harita = getattr(muzik_cog, "_istek_kanallari", None)
        if isinstance(istek_harita, dict) and istek_harita.get(message.guild.id) == message.channel.id:
            return
        kayit = self._yapiskan_kanallar.get(message.channel.id)
        if not kayit or not kayit.get("aktif"):
            return

        # Aynı kanalda önceki zamanlanmış yenilemeyi iptal et (4 saniye debounce)
        eski_gorev = self._yapiskan_gorevler.get(message.channel.id)
        if eski_gorev and not eski_gorev.done():
            eski_gorev.cancel()

        async def _gecikmeli_yenile(kanal: discord.TextChannel) -> None:
            try:
                await asyncio.sleep(4.0)
            except asyncio.CancelledError:
                return
            try:
                kilit = self._yapiskan_kilit.setdefault(kanal.id, asyncio.Lock())
                async with kilit:
                    guncel = self._yapiskan_kanallar.get(kanal.id)
                    if not guncel or not guncel.get("aktif"):
                        return
                    eski_mid = guncel.get("son_mesaj_id")
                    if eski_mid:
                        try:
                            eski_msg = kanal.get_partial_message(int(eski_mid))
                            await eski_msg.delete()
                        except discord.HTTPException:
                            pass
                    kart = kart_olustur(
                        guncel.get("baslik") or metin("Sabit Bilgi", "Pinned Notice"),
                        guncel["icerik"],
                        renk=RENK_UYARI,
                        alt_bilgi=metin("Sabit kanal kartı", "Sticky channel notice"),
                    )
                    yeni = await kanal.send(view=kart)
                    guncel["son_mesaj_id"] = yeni.id
                    await db.yapiskan_son_mesaj_guncelle(kanal.id, yeni.id)
            except asyncio.CancelledError:
                return
            except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                return

        self._yapiskan_gorevler[message.channel.id] = asyncio.create_task(
            _gecikmeli_yenile(message.channel)
        )

    # ── Arka Plan Döngüsü (Çekilişler & Hatırlatıcılar) ──

    @tasks.loop(seconds=15)
    async def zamanlayici_dongusu(self) -> None:
        if self.bot.is_closed():
            return
        simdi = time.time()

        # 1) Biten çekilişler
        try:
            for c in await db.aktif_cekilisleri_getir():
                if float(c["bitis_ts"]) <= simdi:
                    await self._cekilisi_sonuclandir(c)
        except Exception:
            logger.exception("Çekiliş zamanlayıcı hatası")

        # 2) Vadesi gelen hatırlatıcılar
        try:
            for h in await db.vadesi_gelen_hatirlaticilar(simdi):
                await db.hatirlatici_tamamla(int(h["id"]))
                kanal = self.bot.get_channel(int(h["kanal_id"]))
                kart = kart_olustur(
                    metin("Hatırlatma", "Reminder"),
                    f"<@{h['kullanici_id']}>\n\n{h['mesaj']}",
                    renk=RENK_ANA,
                )
                gonderildi = False
                if isinstance(kanal, (discord.TextChannel, discord.Thread)):
                    try:
                        await kanal.send(view=kart)
                        gonderildi = True
                    except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                        pass
                if not gonderildi:
                    user = self.bot.get_user(int(h["kullanici_id"]))
                    if user:
                        try:
                            await user.send(view=kart)
                        except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                            pass
        except Exception:
            logger.exception("Hatırlatıcı zamanlayıcı hatası")

    @zamanlayici_dongusu.before_loop
    async def _bekle(self) -> None:
        await self.bot.wait_until_ready()

    async def _cekilisi_sonuclandir(
        self, kayit: dict[str, Any], *, yeniden: bool = False
    ) -> list[int]:
        katilimcilar: list[int] = list(kayit.get("katilimcilar") or [])
        adet = max(1, int(kayit.get("kazanan_sayisi", 1)))
        kazananlar = random.sample(katilimcilar, min(adet, len(katilimcilar))) if katilimcilar else []
        await db.cekilis_bitir(int(kayit["id"]), kazananlar)

        kanal = self.bot.get_channel(int(kayit["kanal_id"]))
        if isinstance(kanal, discord.TextChannel):
            mesaj_id = kayit.get("mesaj_id")
            if mesaj_id and not yeniden:
                try:
                    msg = await kanal.fetch_message(int(mesaj_id))
                    anahtar = f"{int(kayit['id']):x}"
                    await msg.edit(
                        view=_cekilis_karti_olustur(
                            kayit,
                            len(katilimcilar),
                            anahtar,
                            bitti=True,
                            kazananlar=kazananlar,
                        )
                    )
                except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                    pass

            if kazananlar:
                duyuru = metin(
                    "**{odul}** çekilişinin {ek}kazananları: {kazananlar}",
                    "{ek}Winners for **{odul}**: {kazananlar}",
                    odul=kayit["odul"],
                    ek=metin("yeniden çekilen ", "Rerolled ") if yeniden else "",
                    kazananlar=", ".join(f"<@{k}>" for k in kazananlar),
                )
            else:
                duyuru = metin(
                    "**{odul}** çekilişi katılımcı olmadığı için kazanan olmadan kapandı.",
                    "Giveaway **{odul}** ended with no participants.",
                    odul=kayit["odul"],
                )
            try:
                await kanal.send(duyuru)
            except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                pass
        return kazananlar

    # ── Slash Komutları ──

    @app_commands.command(
        name=komut_adi("karsilama", "welcome"),
        description=aciklama(
            "Karşılama/ayrılma kanalı, mesajı ve canlı önizleme panelini açar",
            "Open the welcome/leave channel, message, and live preview panel",
        ),
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def karsilama(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        ayar = await db.karsilama_ayar_getir(interaction.guild.id)
        await guvenli_yanit(
            interaction,
            view=KarsilamaPaneli(interaction.guild.id, interaction.user.id, ayar),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("otorol", "autorole"),
        description=aciklama(
            "Otomatik giriş rolünü ve Kalıcı Roller özelliğini ayarlar",
            "Configure auto-role on join and Sticky Roles restoration",
        ),
    )
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def otorol(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        ayar = await db.karsilama_ayar_getir(interaction.guild.id)
        await guvenli_yanit(
            interaction,
            view=OtorolPaneli(interaction.guild.id, interaction.user.id, ayar),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("rol-panel", "role-panel"),
        description=aciklama(
            "Butonlu veya açılır menülü modern rol seçim paneli oluşturur",
            "Build a modern button or select-menu role picker panel",
        ),
    )
    @app_commands.default_permissions(manage_roles=True)
    @app_commands.guild_only()
    async def rol_panel(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        await guvenli_yanit(
            interaction,
            view=RolPanelKurucu(interaction.guild, interaction.user.id),
            gizli=True,
        )

    # ── /sabitle (/sticky) Grubu ──

    sabitle_grubu = app_commands.Group(
        name=komut_adi("sabitle", "sticky"),
        description=aciklama(
            "Kanalın en altında kalan yapışkan bilgi kartlarını yönetir",
            "Manage sticky notice cards pinned to the bottom of a channel",
        ),
        default_permissions=discord.Permissions(manage_messages=True),
        guild_only=True,
    )

    @sabitle_grubu.command(
        name=komut_adi("kur", "set"),
        description=aciklama("Bu kanalda yapışkan mesaj kartı etkinleştirir", "Set a sticky notice card in this channel"),
    )
    @app_commands.rename(baslik=secenek_adi("baslik", "title"), icerik=secenek_adi("icerik", "content"))
    @app_commands.describe(
        baslik=aciklama("Kart başlığı", "Card title"),
        icerik=aciklama("Kart içeriği", "Card message body"),
    )
    async def sabitle_kur(self, interaction: discord.Interaction, baslik: str, icerik: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        kart = kart_olustur(
            baslik.strip()[:120],
            icerik.strip()[:2000],
            renk=RENK_UYARI,
            alt_bilgi=metin("Sabit kanal kartı", "Sticky channel notice"),
        )
        try:
            mesaj = await interaction.channel.send(view=kart)
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Mesaj Gönder", "Send Messages"))
            return
        await db.yapiskan_kaydet(
            interaction.channel.id,
            interaction.guild.id,
            baslik.strip()[:120],
            icerik.strip()[:2000],
            son_mesaj_id=mesaj.id,
            aktif=True,
        )
        self._yapiskan_kanallar[interaction.channel.id] = {
            "kanal_id": interaction.channel.id,
            "sunucu_id": interaction.guild.id,
            "baslik": baslik.strip()[:120],
            "icerik": icerik.strip()[:2000],
            "son_mesaj_id": mesaj.id,
            "aktif": 1,
        }
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Yapışkan Mesaj Etkinleştirildi", "Sticky Message Enabled"),
                metin(
                    "Bu kanala yeni mesajlar geldikçe kart otomatik olarak en altta tutulacak.",
                    "This notice card will stay pinned to the bottom as new messages arrive.",
                ),
            ),
            gizli=True,
        )

    @sabitle_grubu.command(
        name=komut_adi("kaldir", "remove"),
        description=aciklama("Bu kanaldaki yapışkan mesajı kaldırır", "Remove the sticky message from this channel"),
    )
    async def sabitle_kaldir(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.channel:
            return
        kayit = self._yapiskan_kanallar.pop(interaction.channel.id, None)
        silindi = await db.yapiskan_sil(interaction.channel.id)
        if kayit and kayit.get("son_mesaj_id") and isinstance(interaction.channel, discord.TextChannel):
            try:
                await interaction.channel.get_partial_message(int(kayit["son_mesaj_id"])).delete()
            except discord.HTTPException:
                pass
        if not silindi:
            await hata_gonder(interaction, "bulunamadi")
            return
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Yapışkan Mesaj Kaldırıldı", "Sticky Message Removed"),
                metin("Bu kanaldaki sabit kart kapatıldı.", "The sticky notice for this channel has been removed."),
            ),
            gizli=True,
        )

    # ── /cekilis (/giveaway) Grubu ──

    cekilis_grubu = app_commands.Group(
        name=komut_adi("cekilis", "giveaway"),
        description=aciklama("Süreli çekiliş başlatır, bitirir veya yeniden çeker", "Start, end, or reroll timed giveaways"),
        default_permissions=discord.Permissions(manage_guild=True),
        guild_only=True,
    )

    @cekilis_grubu.command(
        name=komut_adi("baslat", "start"),
        description=aciklama("Yeni çekiliş başlatır (ör. 30dk, 2sa, 3g)", "Start a new giveaway (e.g. 30m, 2h, 3d)"),
    )
    @app_commands.rename(
        sure=secenek_adi("sure", "duration"),
        odul=secenek_adi("odul", "prize"),
        kazanan=secenek_adi("kazanan", "winners"),
        gerekli_rol=secenek_adi("gerekli-rol", "required-role"),
    )
    @app_commands.describe(
        sure=aciklama("Çekiliş süresi (ör. 30dk, 2sa, 1g)", "Duration (e.g. 30m, 2h, 1d)"),
        odul=aciklama("Verilecek ödül", "Giveaway prize"),
        kazanan=aciklama("Kazanan sayısı (1-20)", "Number of winners (1-20)"),
        gerekli_rol=aciklama("Katılım için zorunlu rol (isteğe bağlı)", "Role required to enter (optional)"),
    )
    async def cekilis_baslat(
        self,
        interaction: discord.Interaction,
        sure: str,
        odul: str,
        kazanan: app_commands.Range[int, 1, 20] = 1,
        gerekli_rol: discord.Role | None = None,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        sn = sure_coz(sure, azami_sn=30 * 86400)
        if sn is None or sn < 15:
            await hata_gonder(interaction, "gecersiz_sure")
            return
        bitis_ts = time.time() + sn
        anahtar = f"{int(bitis_ts) % 1000000:x}{random.randint(10, 99)}"
        on_kayit = {
            "odul": odul.strip()[:200],
            "kazanan_sayisi": kazanan,
            "gerekli_rol_id": gerekli_rol.id if gerekli_rol else None,
            "baslatan_id": interaction.user.id,
            "bitis_ts": bitis_ts,
        }
        gorunum = _cekilis_karti_olustur(on_kayit, 0, anahtar)
        try:
            mesaj = await interaction.channel.send(view=gorunum)
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Mesaj Gönder", "Send Messages"))
            return
        cid = await db.cekilis_olustur(
            interaction.guild.id,
            interaction.channel.id,
            mesaj.id,
            on_kayit["odul"],
            kazanan,
            on_kayit["gerekli_rol_id"],
            interaction.user.id,
            bitis_ts,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Çekiliş Başlatıldı", "Giveaway Started"),
                metin(
                    "Çekiliş **#{id}** yayınlandı. Süre: **{sure}**.",
                    "Giveaway **#{id}** is now live for **{sure}**.",
                    id=cid,
                    sure=sure_bicimle(sn),
                ),
            ),
            gizli=True,
        )

    @cekilis_grubu.command(
        name=komut_adi("yeniden-cek", "reroll"),
        description=aciklama("Bitmiş bir çekiliş için yeni kazanan seçer", "Reroll winners for a finished giveaway"),
    )
    @app_commands.rename(cekilis_id=secenek_adi("cekilis-id", "giveaway-id"))
    @app_commands.describe(cekilis_id=aciklama("Çekiliş ID numarası", "Giveaway ID number"))
    async def cekilis_yeniden(self, interaction: discord.Interaction, cekilis_id: int) -> None:
        await guvenli_ertele(interaction, gizli=True)
        kayit = await db.cekilis_getir(cekilis_id)
        if not kayit or (interaction.guild and kayit["sunucu_id"] != interaction.guild.id):
            await hata_gonder(interaction, "bulunamadi", oge=str(cekilis_id))
            return
        kazananlar = await self._cekilisi_sonuclandir(kayit, yeniden=True)
        metin_sonuc = (
            ", ".join(f"<@{k}>" for k in kazananlar)
            if kazananlar
            else metin("Yeterli katılımcı yok.", "No eligible entries.")
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Yeniden Çekim Tamamlandı", "Reroll Complete"),
                metin("Yeni kazananlar: {k}", "New winners: {k}", k=metin_sonuc),
            ),
            gizli=True,
        )

    # ── /hatirlat (/remind) ──

    @app_commands.command(
        name=komut_adi("hatirlat", "remind"),
        description=aciklama(
            "Belirttiğin süre sonunda sana hatırlatma gönderir (ör. 15dk, 2sa, 1g)",
            "Set a personal reminder after a duration (e.g. 15m, 2h, 1d)",
        ),
    )
    @app_commands.rename(sure=secenek_adi("sure", "duration"), mesaj=secenek_adi("mesaj", "message"))
    @app_commands.describe(
        sure=aciklama("Ne kadar sonra hatırlatılsın (ör. 10dk, 1sa, 2g)", "When to remind you (e.g. 10m, 1h, 2d)"),
        mesaj=aciklama("Hatırlatma notu", "Reminder note"),
    )
    async def hatirlat(self, interaction: discord.Interaction, sure: str, mesaj: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        sn = sure_coz(sure, azami_sn=90 * 86400)
        if sn is None or sn < 10:
            await hata_gonder(interaction, "gecersiz_sure")
            return
        tetik_ts = time.time() + sn
        await db.hatirlatici_ekle(
            interaction.guild.id if interaction.guild else None,
            interaction.channel_id or 0,
            interaction.user.id,
            mesaj.strip()[:500],
            tetik_ts,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Hatırlatıcı Kuruldu", "Reminder Scheduled"),
                metin(
                    "<t:{ts}:R> sana şu notu hatırlatacağım:\n> {not_metni}",
                    "I will remind you <t:{ts}:R>:\n> {not_metni}",
                    ts=int(tetik_ts),
                    not_metni=mesaj.strip()[:500],
                ),
            ),
            gizli=True,
        )

    # ── /anket (/poll) ──

    @app_commands.command(
        name=komut_adi("anket", "poll"),
        description=aciklama(
            "Çok seçenekli buton anketi oluşturur (seçenekleri | ile ayır)",
            "Create a multi-option button poll (separate options with |)",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(soru=secenek_adi("soru", "question"), secenekler=secenek_adi("secenekler", "options"))
    @app_commands.describe(
        soru=aciklama("Anket sorusu", "Poll question"),
        secenekler=aciklama("Seçenekler, | ile ayrılmış (2-5 adet)", "Options separated by | (2-5 items)"),
    )
    async def anket(self, interaction: discord.Interaction, soru: str, secenekler: str) -> None:
        await guvenli_ertele(interaction)
        parcalar = [p.strip() for p in secenekler.split("|") if p.strip()]
        if len(parcalar) < 2 or len(parcalar) > 5:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz Seçenek Sayısı", "Invalid Option Count"),
                    metin(
                        "En az 2, en fazla 5 seçenek yaz ve `|` ile ayır. Örnek: `Evet | Hayır | Kararsızım`",
                        "Provide between 2 and 5 options separated by `|`. Example: `Yes | No | Maybe`",
                    ),
                ),
                gizli=True,
            )
            return
        gorunum = AnketView(soru.strip()[:200], parcalar, interaction.user)
        await guvenli_yanit(interaction, view=gorunum)

    # ── /oneri (/suggest) ──

    @app_commands.command(
        name=komut_adi("oneri", "suggest"),
        description=aciklama("Oylamalı topluluk önerisi gönderir", "Submit a community suggestion with voting buttons"),
    )
    @app_commands.guild_only()
    @app_commands.rename(icerik=secenek_adi("icerik", "idea"))
    @app_commands.describe(icerik=aciklama("Önerin veya fikrin", "Your suggestion or idea"))
    async def oneri(self, interaction: discord.Interaction, icerik: str) -> None:
        await guvenli_ertele(interaction)
        if not interaction.guild or not interaction.channel_id:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        anahtar = f"{int(time.time()) % 1000000:x}{random.randint(10, 99)}"
        gorunum = _oneri_karti_olustur(icerik.strip()[:1200], interaction.user.id, 0, 0, anahtar)
        mesaj = await guvenli_yanit(interaction, view=gorunum)
        if mesaj is not None:
            await db.oneri_ekle(
                interaction.guild.id,
                interaction.channel_id,
                mesaj.id,
                interaction.user.id,
                icerik.strip()[:1200],
            )

    # ── /bilgi (/info) Grubu ──

    bilgi_grubu = app_commands.Group(
        name=komut_adi("bilgi", "info"),
        description=aciklama("Sunucu, üye, bot veya avatar bilgilerini gösterir", "Show server, member, bot, or avatar details"),
    )

    @bilgi_grubu.command(
        name=komut_adi("sunucu", "server"),
        description=aciklama("Bu sunucunun özet istatistiklerini gösterir", "Show summary details for this server"),
    )
    @app_commands.guild_only()
    async def bilgi_sunucu(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction)
        g = interaction.guild
        if not g:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        govde = "\n".join(
            [
                f"**{metin('Sunucu Sahibi', 'Owner')}:** {g.owner.mention if g.owner else '-'}",
                f"**{metin('Kuruluş', 'Created')}:** <t:{int(g.created_at.timestamp())}:D> (<t:{int(g.created_at.timestamp())}:R>)",
                f"**{metin('Üye Sayısı', 'Members')}:** {g.member_count or len(g.members)}",
                f"**{metin('Kanallar', 'Channels')}:** {len(g.text_channels)} {metin('metin', 'text')} / {len(g.voice_channels)} {metin('ses', 'voice')}",
                f"**{metin('Roller', 'Roles')}:** {len(g.roles)}",
                f"**{metin('Takviye Seviyesi', 'Boost Tier')}:** {g.premium_tier} ({g.premium_subscription_count})",
            ]
        )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(g.name, govde, alt_bilgi=f"ID: {g.id}"),
        )

    @bilgi_grubu.command(
        name=komut_adi("uye", "member"),
        description=aciklama("Bir üyenin hesap ve sunucu bilgilerini gösterir", "Show account and server info for a member"),
    )
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"))
    @app_commands.describe(uye=aciklama("İncelenecek üye (boşsa kendin)", "Member to inspect (defaults to you)"))
    async def bilgi_uye(self, interaction: discord.Interaction, uye: discord.Member | None = None) -> None:
        await guvenli_ertele(interaction)
        hedef = uye or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        if hedef is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        roller = [r.mention for r in reversed(hedef.roles) if not r.is_default()][:10]
        katilim = f"<t:{int(hedef.joined_at.timestamp())}:R>" if hedef.joined_at else "-"
        govde = "\n".join(
            [
                f"**{metin('Kullanıcı', 'User')}:** {hedef.mention} (`{hedef.name}`)",
                f"**{metin('Hesap Oluşturma', 'Account Created')}:** <t:{int(hedef.created_at.timestamp())}:D>",
                f"**{metin('Sunucuya Katılım', 'Joined Server')}:** {katilim}",
                f"**{metin('En Üst Rol', 'Top Role')}:** {hedef.top_role.mention}",
                f"**{metin('Roller', 'Roles')} ({len(roller)}):** {', '.join(roller) if roller else '-'}",
            ]
        )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(hedef.display_name, govde, alt_bilgi=f"ID: {hedef.id}"),
        )

    @bilgi_grubu.command(
        name=komut_adi("bot", "bot"),
        description=aciklama("Botun gecikme, sürüm ve çalışma durumunu gösterir", "Show bot latency, runtime, and status"),
    )
    async def bilgi_bot(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction)
        gecikme = round(self.bot.latency * 1000)
        sunucu_sayisi = len(self.bot.guilds)
        komut_sayisi = len(self.bot.tree.get_commands())
        satirlar = [
            f"**{metin('Ağ Gecikmesi', 'Gateway Latency')}:** `{gecikme} ms`",
            f"**{metin('Sunucu Sayısı', 'Servers')}:** `{sunucu_sayisi}`",
            f"**{metin('Kayıtlı Komut Grubu', 'Command Groups')}:** `{komut_sayisi}`",
            f"**{metin('Kütüphane', 'Library')}:** `discord.py {discord.__version__}`",
            f"**{metin('Müzik Motoru', 'Audio Engine')}:** `Lavalink v4 (48kHz Opus Q10 Passthrough)`",
        ]
        muzik_cog = self.bot.get_cog("MuzikCog")
        if muzik_cog is not None:
            aktif_fn = getattr(muzik_cog, "_aktif_oynaticilar", None)
            aktif_adet = len(aktif_fn()) if callable(aktif_fn) else 0
            satirlar.append(
                f"**{metin('Aktif Ses Oturumu', 'Active Voice Sessions')}:** `{aktif_adet}`"
            )
            yt_akisi = getattr(muzik_cog, "yt_akisi", None)
            if yt_akisi is not None and callable(getattr(yt_akisi, "kasa_istatistik", None)):
                st = yt_akisi.kasa_istatistik()
                boyut_gb = float(st.get("toplam_bayt") or 0) / (1024**3)
                maks_gb = float(st.get("maks_bayt") or 0) / (1024**3)
                satirlar.append(
                    f"**{metin('Opus Kasası', 'Opus Vault')}:** `{st.get('dosya_sayisi', 0)}` "
                    f"{metin('parça', 'tracks')} (`{boyut_gb:.2f} / {maks_gb:.1f} GiB`)"
                )
        govde = "\n".join(satirlar)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("MezarBot v2 Durumu", "MezarMember v2 Status"),
                govde,
                alt_bilgi="mezarcafe.com",
            ),
        )

    @bilgi_grubu.command(
        name=komut_adi("avatar", "avatar"),
        description=aciklama("Bir üyenin yüksek çözünürlüklü profil görselini gösterir", "Display a member's high-resolution avatar"),
    )
    @app_commands.rename(uye=secenek_adi("uye", "member"))
    @app_commands.describe(uye=aciklama("Avatarı görüntülenecek üye", "Member whose avatar to display"))
    async def bilgi_avatar(self, interaction: discord.Interaction, uye: discord.Member | None = None) -> None:
        await guvenli_ertele(interaction)
        hedef = uye or interaction.user
        url = hedef.display_avatar.with_size(1024).url
        embed = embed_olustur(
            metin(f"{hedef.display_name} — Profil Görseli", f"{hedef.display_name} — Avatar"),
            f"[{metin('Tam Boyutta Aç', 'Open Full Size')}]({url})",
            renk=RENK_MOR,
        )
        embed.set_image(url=url)
        await guvenli_yanit(interaction, embed=embed)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Sunucu(bot))
