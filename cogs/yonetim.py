"""
MezarBot v2 — Moderasyon, Otomatik Koruma ve Lawliet Tarzı Tek Mesajlı `/mod-ayar` Sihirbazı.

- %100 asenkron aiosqlite (`db`), sıfır senkron sqlite3.
- Sağ-tık bağlam menüleri: "Uyar" / "Warn" ve "10 dk Sustur" / "Timeout 10m".
- Ceza merdiveni (ör. 7 günde 3 uyarı -> 1 saat susturma / atma / yasaklama).
- Gerçek zamanlı Otomatik Koruma: davet bağlantısı engeli, yasaklı kelime filtresi,
  hızlı mesaj/taşkın koruması, muaf rol ve kanallar.
- %100 Türkçe (mezarbot) / %100 İngilizce (member) profil izolasyonu.
"""
from __future__ import annotations

import logging
import re
import time
from collections import defaultdict, deque
from datetime import timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from database import db
from dil import aciklama, en_mi, komut_adi, metin, secenek_adi
from utils.errors import hata_gonder
from utils.timeparse import sure_bicimle, sure_coz
from utils.ui_kit import (
    RENK_ANA,
    RENK_UYARI,
    basari_karti,
    embed_olustur,
    guvenli_ertele,
    guvenli_yanit,
    hata_karti,
    uyari_karti,
)
from yapilandirma import GUVENILIR_IDLER

logger = logging.getLogger("MezarBot.Yonetim")

MAX_SUSTURMA_SN = 28 * 86400  # Discord 28 gün sınırı
DAVET_DESEN = re.compile(
    r"(?:https?://)?(?:www\.)?(?:discord\.gg|discord\.com/invite|discordapp\.com/invite)/[A-Za-z0-9\-]+",
    re.IGNORECASE,
)

# Varsayılan ceza merdiveni şablonları
VARSAYILAN_MERDIVEN: list[dict[str, Any]] = [
    {"esik": 3, "pencere_gun": 7, "eylem": "sustur", "sure": "1sa"},
    {"esik": 5, "pencere_gun": 14, "eylem": "at", "sure": ""},
]


def _durum_etiket(acik: bool) -> str:
    if acik:
        return metin("AÇIK", "ON")
    return metin("KAPALI", "OFF")


def _eylem_etiket(eylem: str) -> str:
    harita = {
        "sustur": ("Susturma", "Timeout"),
        "at": ("Sunucudan Atma", "Kick"),
        "yasakla": ("Yasaklama", "Ban"),
    }
    tr_ad, en_ad = harita.get(eylem, (eylem, eylem))
    return en_ad if en_mi() else tr_ad


def _hiyerarsi_kontrol(
    guild: discord.Guild,
    moderator: discord.Member,
    hedef: discord.Member,
) -> str | None:
    """Hedef üyeye işlem yapılabilir mi kontrol eder. Hata kodu veya None döner."""
    if hedef.id == moderator.id or hedef.id == guild.owner_id:
        return "dokunulmaz"
    if hedef.id in GUVENILIR_IDLER:
        return "dokunulmaz"
    if guild.me is not None and hedef.id == guild.me.id:
        return "dokunulmaz"
    if moderator.id != guild.owner_id and hedef.top_role >= moderator.top_role:
        return "dokunulmaz"
    if guild.me is not None and hedef.top_role >= guild.me.top_role:
        return "bot_yetki_yok"
    return None


async def _mod_log_gonder(
    bot: commands.Bot,
    guild: discord.Guild,
    islem: str,
    hedef_metin: str,
    moderator: discord.abc.User,
    sebep: str,
    *,
    hedef_id: int | None = None,
    hedef_nesne: discord.abc.User | None = None,
    ek_bilgi: str = "",
) -> None:
    """Hem DB kaydı oluşturur hem mod log kanalına yazar hem denetim olayını yayınlar."""
    await db.mod_log_ekle(guild.id, islem, hedef_id, moderator.id, sebep)
    bot.dispatch(
        "mezar_mod_eylem",
        guild,
        islem,
        hedef_nesne or hedef_metin,
        moderator,
        sebep if not ek_bilgi else f"{sebep} ({ek_bilgi})",
    )

    ayar = await db.mod_ayar_getir(guild.id)
    log_id = ayar.get("log_kanal_id")
    if not log_id:
        return
    kanal = guild.get_channel(int(log_id))
    if not isinstance(kanal, discord.TextChannel):
        return

    alanlar = [
        (metin("İşlem", "Action"), islem, True),
        (metin("Hedef", "Target"), hedef_metin, True),
        (metin("Yetkili", "Moderator"), f"{moderator.mention} (`{moderator.id}`)", True),
        (metin("Sebep", "Reason"), sebep or metin("Belirtilmedi", "Not provided"), False),
    ]
    if ek_bilgi:
        alanlar.append((metin("Detay", "Details"), ek_bilgi, False))

    embed = embed_olustur(
        metin("Moderasyon Kaydı", "Moderation Log"),
        renk=RENK_UYARI,
        alanlar=alanlar,
        alt_bilgi=f"ID: {hedef_id or '-'}",
    )
    try:
        await kanal.send(embed=embed)
    except discord.HTTPException:
        pass


async def _ceza_merdiveni_degerlendir(
    bot: commands.Bot,
    guild: discord.Guild,
    hedef: discord.Member,
    moderator: discord.Member,
) -> str | None:
    """Uyarı sonrası ceza merdiveni kurallarını denetler ve gerekiyorsa otomatik ceza uygular."""
    ayar = await db.mod_ayar_getir(guild.id)
    kurallar: list[dict[str, Any]] = ayar.get("ceza_merdiveni") or []
    if not kurallar:
        return None

    # En yüksek eşikten başlayarak değerlendir
    sirali = sorted(kurallar, key=lambda k: int(k.get("esik", 0)), reverse=True)
    for kural in sirali:
        esik = int(kural.get("esik", 0))
        pencere = int(kural.get("pencere_gun", 7))
        eylem = str(kural.get("eylem", "sustur")).lower()
        sure_metin = str(kural.get("sure", "1sa"))
        if esik <= 0:
            continue
        uyarilar = await db.uyarilari_getir(guild.id, hedef.id, son_gun=pencere if pencere > 0 else None)
        if len(uyarilar) != esik:
            continue

        otomatik_sebep = metin(
            "Ceza merdiveni: {gun} günde {sayi} uyarı eşiği aşıldı.",
            "Auto-penalty ladder: reached {sayi} warnings in {gun} days.",
            gun=pencere,
            sayi=esik,
        )
        try:
            if eylem == "sustur":
                sn = sure_coz(sure_metin) or 3600
                sn = min(sn, MAX_SUSTURMA_SN)
                await hedef.timeout(timedelta(seconds=sn), reason=otomatik_sebep)
                await _mod_log_gonder(
                    bot,
                    guild,
                    metin("Otomatik Susturma", "Auto Timeout"),
                    f"{hedef.mention} (`{hedef.id}`)",
                    moderator,
                    otomatik_sebep,
                    hedef_id=hedef.id,
                    hedef_nesne=hedef,
                    ek_bilgi=sure_bicimle(sn),
                )
                return metin(
                    "Otomatik ceza uygulandı: **{sure}** susturma.",
                    "Auto-penalty applied: **{sure}** timeout.",
                    sure=sure_bicimle(sn),
                )
            if eylem == "at":
                await hedef.kick(reason=otomatik_sebep)
                await _mod_log_gonder(
                    bot,
                    guild,
                    metin("Otomatik Atma", "Auto Kick"),
                    f"{hedef.mention} (`{hedef.id}`)",
                    moderator,
                    otomatik_sebep,
                    hedef_id=hedef.id,
                    hedef_nesne=hedef,
                )
                return metin(
                    "Otomatik ceza uygulandı: kullanıcı sunucudan atıldı.",
                    "Auto-penalty applied: member was kicked.",
                )
            if eylem == "yasakla":
                await hedef.ban(reason=otomatik_sebep, delete_message_days=0)
                await _mod_log_gonder(
                    bot,
                    guild,
                    metin("Otomatik Yasaklama", "Auto Ban"),
                    f"{hedef.mention} (`{hedef.id}`)",
                    moderator,
                    otomatik_sebep,
                    hedef_id=hedef.id,
                    hedef_nesne=hedef,
                )
                return metin(
                    "Otomatik ceza uygulandı: kullanıcı sunucudan yasaklandı.",
                    "Auto-penalty applied: member was banned.",
                )
        except discord.HTTPException as hata:
            logger.warning("Ceza merdiveni uygulanamadı (%s): %s", hedef.id, hata)
            return None
    return None


# ── Sağ-Tık Bağlam Menüsü Modalları ──────────────────────────────────────────


class HizliUyariModal(discord.ui.Modal):
    def __init__(self, cog: Yonetim, hedef: discord.Member) -> None:
        super().__init__(
            title=metin(f"Üyeyi Uyar: {hedef.display_name}", f"Warn Member: {hedef.display_name}")[:45]
        )
        self.cog = cog
        self.hedef = hedef
        self.sebep = discord.ui.TextInput(
            label=metin("Uyarı Sebebi", "Warning Reason"),
            placeholder=metin("Kural ihlalini kısaca açıkla...", "Briefly describe the rule violation..."),
            style=discord.TextStyle.paragraph,
            max_length=400,
            required=True,
        )
        self.add_item(self.sebep)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        await self.cog._uyari_uygula(interaction, self.hedef, self.sebep.value.strip())


class HizliSusturModal(discord.ui.Modal):
    def __init__(self, cog: Yonetim, hedef: discord.Member) -> None:
        super().__init__(
            title=metin(f"10 dk Sustur: {hedef.display_name}", f"Timeout 10m: {hedef.display_name}")[:45]
        )
        self.cog = cog
        self.hedef = hedef
        self.sebep = discord.ui.TextInput(
            label=metin("Susturma Sebebi", "Timeout Reason"),
            placeholder=metin("Sohbet düzenini bozma, taşkın vb.", "Disrupting chat, spam, etc."),
            max_length=400,
            required=False,
        )
        self.add_item(self.sebep)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        sebep = self.sebep.value.strip() or metin("Hızlı susturma işlemi (10 dk)", "Quick timeout (10m)")
        await self.cog._sustur_uygula(interaction, self.hedef, 600, sebep)


# ── Uyarı Listesi Etkileşim Görünümü ─────────────────────────────────────────


class UyariYonetimView(discord.ui.LayoutView):
    def __init__(
        self,
        guild_id: int,
        hedef: discord.Member,
        moderator_id: int,
        uyarilar: list[dict[str, Any]],
        yetkili_mi: bool,
    ) -> None:
        super().__init__(timeout=180.0)
        self.guild_id = guild_id
        self.hedef = hedef
        self.moderator_id = moderator_id
        self.uyarilar = uyarilar
        self.yetkili_mi = yetkili_mi
        self._kur()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.moderator_id:
            await hata_gonder(interaction, "yetki_yok")
            return False
        return True

    def _kur(self) -> None:
        self.clear_items()
        ogeler: list[discord.ui.Item[Any]] = []
        baslik = metin(
            f"Uyarı Geçmişi — {self.hedef.display_name}",
            f"Warning History — {self.hedef.display_name}",
        )
        if not self.uyarilar:
            govde = metin("Bu üyenin kayıtlı uyarısı bulunmuyor.", "This member has no recorded warnings.")
        else:
            satirlar = []
            for u in self.uyarilar[:15]:
                tarih = str(u.get("tarih", ""))[:16].replace("T", " ")
                satirlar.append(
                    f"`#{u['id']}` • {tarih} • <@{u['moderator_id']}>\n{u.get('sebep') or '-'}"
                )
            govde = "\n\n".join(satirlar)

        ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"[:3800]))

        if self.yetkili_mi and self.uyarilar:
            ogeler.append(discord.ui.Separator(visible=True))
            secenekler = [
                discord.SelectOption(
                    label=f"#{u['id']} — {(u.get('sebep') or '-')[:60]}",
                    value=str(u["id"]),
                )
                for u in self.uyarilar[:25]
            ]
            secici = discord.ui.Select(
                placeholder=metin("Silmek istediğin uyarıyı seç...", "Select a warning to remove..."),
                options=secenekler,
            )

            async def _sil_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                uid = int(secici.values[0])
                await db.uyari_sil(self.guild_id, uid)
                self.uyarilar = await db.uyarilari_getir(self.guild_id, self.hedef.id)
                self._kur()
                try:
                    await interaction.edit_original_response(view=self)
                except discord.HTTPException:
                    pass

            secici.callback = _sil_cb
            ogeler.append(discord.ui.ActionRow(secici))

            temizle_btn = discord.ui.Button(
                label=metin("Tüm Uyarıları Temizle", "Clear All Warnings"),
                style=discord.ButtonStyle.danger,
            )

            async def _temizle_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                await db.uyarilari_temizle(self.guild_id, self.hedef.id)
                self.uyarilar = []
                self._kur()
                try:
                    await interaction.edit_original_response(view=self)
                except discord.HTTPException:
                    pass

            temizle_btn.callback = _temizle_cb
            ogeler.append(discord.ui.ActionRow(temizle_btn))

        ogeler.append(
            discord.ui.TextDisplay(
                f"-# {metin('Toplam {n} uyarı', 'Total {n} warnings', n=len(self.uyarilar))}"
            )
        )
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_UYARI if self.uyarilar else RENK_ANA))


# ── Lawliet Tarzı Tek Mesajlı /mod-ayar Sihirbazı ────────────────────────────


class YasakliKelimeModal(discord.ui.Modal):
    def __init__(self, sihirbaz: ModAyarSihirbazi, mevcut: list[str]) -> None:
        super().__init__(title=metin("Yasaklı Kelime Listesi", "Banned Word Filter"))
        self.sihirbaz = sihirbaz
        self.kelimeler = discord.ui.TextInput(
            label=metin("Kelimeler (virgül veya yeni satırla ayır)", "Words (comma or newline separated)"),
            style=discord.TextStyle.paragraph,
            default=", ".join(mevcut)[:1500],
            placeholder=metin("ornek1, ornek2, kotu ifade", "word1, word2, banned phrase"),
            required=False,
            max_length=1500,
        )
        self.add_item(self.kelimeler)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        parcalar = re.split(r"[,\n]+", self.kelimeler.value or "")
        temiz = sorted({p.strip().lower() for p in parcalar if p.strip()})[:100]
        self.sihirbaz.ayar = await db.mod_ayar_guncelle(self.sihirbaz.guild_id, yasakli_kelimeler=temiz)
        self.sihirbaz.cog.ayar_onbellegi_temizle(self.sihirbaz.guild_id)
        self.sihirbaz._arayuzu_kur()
        await self.sihirbaz._guncelle(interaction)


class SpamEsikModal(discord.ui.Modal):
    def __init__(self, sihirbaz: ModAyarSihirbazi, esik: int, pencere: int) -> None:
        super().__init__(title=metin("Hızlı Mesaj Koruma Eşiği", "Flood Protection Threshold"))
        self.sihirbaz = sihirbaz
        self.esik = discord.ui.TextInput(
            label=metin("Mesaj sayısı (3 - 20)", "Message count (3 - 20)"),
            default=str(esik),
            max_length=3,
            required=True,
        )
        self.pencere = discord.ui.TextInput(
            label=metin("Zaman penceresi saniye (2 - 30)", "Time window seconds (2 - 30)"),
            default=str(pencere),
            max_length=3,
            required=True,
        )
        self.add_item(self.esik)
        self.add_item(self.pencere)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        try:
            esik_val = max(3, min(20, int(self.esik.value.strip())))
            pencere_val = max(2, min(30, int(self.pencere.value.strip())))
        except ValueError:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz Sayı", "Invalid Number"),
                    metin("Lütfen yalnızca tam sayı gir.", "Please enter whole numbers only."),
                ),
                gizli=True,
            )
            return
        self.sihirbaz.ayar = await db.mod_ayar_guncelle(
            self.sihirbaz.guild_id,
            spam_esik=esik_val,
            spam_pencere_sn=pencere_val,
        )
        self.sihirbaz.cog.ayar_onbellegi_temizle(self.sihirbaz.guild_id)
        self.sihirbaz._arayuzu_kur()
        await self.sihirbaz._guncelle(interaction)


class CezaMerdiveniModal(discord.ui.Modal):
    def __init__(self, sihirbaz: ModAyarSihirbazi) -> None:
        super().__init__(title=metin("Ceza Merdiveni Kuralı Ekle", "Add Auto-Penalty Rule"))
        self.sihirbaz = sihirbaz
        self.esik = discord.ui.TextInput(
            label=metin("Uyarı sayısı eşiği (ör. 3)", "Warning count threshold (e.g. 3)"),
            default="3",
            max_length=2,
            required=True,
        )
        self.pencere = discord.ui.TextInput(
            label=metin("Son kaç gün içinde? (ör. 7)", "Within last N days (e.g. 7)"),
            default="7",
            max_length=3,
            required=True,
        )
        self.eylem = discord.ui.TextInput(
            label=metin("İşlem (sustur / at / yasakla)", "Action (timeout / kick / ban)"),
            default="timeout" if en_mi() else "sustur",
            max_length=12,
            required=True,
        )
        self.sure = discord.ui.TextInput(
            label=metin("Susturma süresi (ör. 1sa, at/yasakla boş)", "Timeout duration (e.g. 1h, blank for kick/ban)"),
            default="1h" if en_mi() else "1sa",
            max_length=16,
            required=False,
        )
        self.add_item(self.esik)
        self.add_item(self.pencere)
        self.add_item(self.eylem)
        self.add_item(self.sure)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        try:
            esik_val = max(1, min(20, int(self.esik.value.strip())))
            pencere_val = max(1, min(365, int(self.pencere.value.strip())))
        except ValueError:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz Değer", "Invalid Value"),
                    metin("Eşik ve gün alanları tam sayı olmalıdır.", "Threshold and days must be whole numbers."),
                ),
                gizli=True,
            )
            return

        ham_eylem = self.eylem.value.strip().lower()
        eylem_harita = {
            "sustur": "sustur",
            "timeout": "sustur",
            "at": "at",
            "kick": "at",
            "yasakla": "yasakla",
            "ban": "yasakla",
        }
        eylem_kod = eylem_harita.get(ham_eylem)
        if not eylem_kod:
            await guvenli_yanit(
                interaction,
                view=hata_karti(
                    metin("Geçersiz İşlem", "Invalid Action"),
                    metin("İşlem `sustur`, `at` veya `yasakla` olmalıdır.", "Action must be `timeout`, `kick`, or `ban`."),
                ),
                gizli=True,
            )
            return

        sure_val = self.sure.value.strip()
        if eylem_kod == "sustur" and not sure_coz(sure_val):
            await hata_gonder(interaction, "gecersiz_sure")
            return

        mevcut = [k for k in (self.sihirbaz.ayar.get("ceza_merdiveni") or []) if int(k.get("esik", 0)) != esik_val]
        mevcut.append(
            {
                "esik": esik_val,
                "pencere_gun": pencere_val,
                "eylem": eylem_kod,
                "sure": sure_val if eylem_kod == "sustur" else "",
            }
        )
        mevcut.sort(key=lambda x: int(x["esik"]))
        self.sihirbaz.ayar = await db.mod_ayar_guncelle(self.sihirbaz.guild_id, ceza_merdiveni=mevcut)
        self.sihirbaz.cog.ayar_onbellegi_temizle(self.sihirbaz.guild_id)
        self.sihirbaz._arayuzu_kur()
        await self.sihirbaz._guncelle(interaction)


class ModAyarSihirbazi(discord.ui.LayoutView):
    """Tek mesajlı, sekme tabanlı Moderasyon & Otomatik Koruma kurulum sihirbazı."""

    def __init__(self, cog: Yonetim, guild_id: int, kullanici_id: int, ayar: dict[str, Any]) -> None:
        super().__init__(timeout=300.0)
        self.cog = cog
        self.guild_id = guild_id
        self.kullanici_id = kullanici_id
        self.ayar = ayar
        self.sekme = "ozet"  # ozet | kayit | merdiven | otomasyon
        self._arayuzu_kur()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.kullanici_id:
            await hata_gonder(interaction, "yetki_yok")
            return False
        return True

    async def _guncelle(self, interaction: discord.Interaction) -> None:
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=self)
            else:
                await interaction.edit_original_response(view=self)
        except discord.HTTPException as hata:
            if hata.code not in (10062, 40060):
                logger.warning("Mod ayar sihirbazı güncellenemedi: %s", hata)

    def _sekme_satiri(self) -> discord.ui.ActionRow[Any]:
        sekmeler = [
            ("ozet", metin("Genel Bakış", "Overview")),
            ("kayit", metin("Kayıt & Muafiyet", "Logs & Exempt")),
            ("merdiven", metin("Ceza Merdiveni", "Penalty Ladder")),
            ("otomasyon", metin("Otomatik Koruma", "AutoMod")),
        ]
        butonlar: list[discord.ui.Item[Any]] = []
        for kod, etiket in sekmeler:
            btn = discord.ui.Button(
                label=etiket,
                style=discord.ButtonStyle.primary if self.sekme == kod else discord.ButtonStyle.secondary,
            )

            async def _sec(interaction: discord.Interaction, hedef: str = kod) -> None:
                self.sekme = hedef
                self._arayuzu_kur()
                await self._guncelle(interaction)

            btn.callback = _sec
            butonlar.append(btn)
        return discord.ui.ActionRow(*butonlar)

    def _arayuzu_kur(self) -> None:
        self.clear_items()
        ogeler: list[discord.ui.Item[Any]] = []
        a = self.ayar
        log_id = a.get("log_kanal_id")
        davet = bool(a.get("davet_engelle"))
        spam = bool(a.get("spam_koruma"))
        kelimeler: list[str] = a.get("yasakli_kelimeler") or []
        merdiven: list[dict[str, Any]] = a.get("ceza_merdiveni") or []
        muaf_roller: list[int] = a.get("muaf_roller") or []
        muaf_kanallar: list[int] = a.get("muaf_kanallar") or []

        aktif_sayisi = sum([bool(log_id), davet, spam, bool(kelimeler), bool(merdiven)])
        renk = RENK_ANA if aktif_sayisi >= 2 else RENK_UYARI

        if self.sekme == "ozet":
            baslik = metin("Moderasyon Kurulum Sihirbazı", "Moderation Setup Wizard")
            govde = "\n".join(
                [
                    f"**{metin('Kayıt Kanalı', 'Log Channel')}:** {f'<#{log_id}>' if log_id else metin('Ayarlanmadı', 'Not set')}",
                    f"**{metin('Davet Bağlantısı Engeli', 'Invite Link Blocker')}:** `[{_durum_etiket(davet)}]`",
                    f"**{metin('Hızlı Mesaj Koruması', 'Flood / Spam Guard')}:** `[{_durum_etiket(spam)}]` ({a.get('spam_esik', 5)} / {a.get('spam_pencere_sn', 6)}s)",
                    f"**{metin('Yasaklı Kelime Filtresi', 'Banned Words Filter')}:** `[{_durum_etiket(bool(kelimeler))}]` ({len(kelimeler)})",
                    f"**{metin('Ceza Merdiveni', 'Auto-Penalty Ladder')}:** `[{_durum_etiket(bool(merdiven))}]` ({len(merdiven)})",
                    f"**{metin('Muaf Roller / Kanallar', 'Exempt Roles / Channels')}:** {len(muaf_roller)} / {len(muaf_kanallar)}",
                ]
            )
            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"))
            ogeler.append(discord.ui.Separator(visible=True))
            ogeler.append(self._sekme_satiri())

        elif self.sekme == "kayit":
            baslik = metin("Kayıt Kanalı ve Muafiyetler", "Log Channel & Exemptions")
            roller_metin = ", ".join(f"<@&{r}>" for r in muaf_roller[:8]) or metin("Yok", "None")
            kanallar_metin = ", ".join(f"<#{c}>" for c in muaf_kanallar[:8]) or metin("Yok", "None")
            govde = (
                f"**{metin('Moderasyon Kayıt Kanalı', 'Moderation Log Channel')}:** {f'<#{log_id}>' if log_id else metin('Seçilmedi', 'Not selected')}\n"
                f"**{metin('Muaf Roller', 'Exempt Roles')}:** {roller_metin}\n"
                f"**{metin('Muaf Kanallar', 'Exempt Channels')}:** {kanallar_metin}"
            )
            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"))
            ogeler.append(discord.ui.Separator(visible=True))

            kanal_sec = discord.ui.ChannelSelect(
                placeholder=metin("Moderasyon kayıt kanalını seç...", "Select moderation log channel..."),
                channel_types=[discord.ChannelType.text],
                min_values=0,
                max_values=1,
            )

            async def _kanal_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                secilen = kanal_sec.values[0].id if kanal_sec.values else None
                self.ayar = await db.mod_ayar_guncelle(self.guild_id, log_kanal_id=secilen)
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            kanal_sec.callback = _kanal_cb
            ogeler.append(discord.ui.ActionRow(kanal_sec))

            rol_sec = discord.ui.RoleSelect(
                placeholder=metin("Otomatik korumadan muaf roller...", "Select exempt roles..."),
                min_values=0,
                max_values=10,
            )

            async def _rol_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(
                    self.guild_id, muaf_roller=[r.id for r in rol_sec.values]
                )
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            rol_sec.callback = _rol_cb
            ogeler.append(discord.ui.ActionRow(rol_sec))

            muaf_kanal_sec = discord.ui.ChannelSelect(
                placeholder=metin("Otomatik korumadan muaf kanallar...", "Select exempt channels..."),
                channel_types=[discord.ChannelType.text],
                min_values=0,
                max_values=10,
            )

            async def _mkanal_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(
                    self.guild_id, muaf_kanallar=[c.id for c in muaf_kanal_sec.values]
                )
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            muaf_kanal_sec.callback = _mkanal_cb
            ogeler.append(discord.ui.ActionRow(muaf_kanal_sec))
            ogeler.append(self._sekme_satiri())

        elif self.sekme == "merdiven":
            baslik = metin("Otomatik Ceza Merdiveni", "Auto-Penalty Ladder")
            if merdiven:
                satirlar = []
                for k in merdiven:
                    sure_ek = f" ({k['sure']})" if k.get("sure") else ""
                    satirlar.append(
                        metin(
                            "• **{gun} gün** içinde **{esik} uyarı** -> **{eylem}**{sure}",
                            "• **{esik} warnings** in **{gun} days** -> **{eylem}**{sure}",
                            gun=k.get("pencere_gun", 7),
                            esik=k.get("esik", 3),
                            eylem=_eylem_etiket(str(k.get("eylem", "sustur"))),
                            sure=sure_ek,
                        )
                    )
                govde = "\n".join(satirlar)
            else:
                govde = metin(
                    "Henüz ceza merdiveni kuralı eklenmedi. Hızlı şablon uygulayabilir veya özel kural tanımlayabilirsin.",
                    "No auto-penalty rules configured yet. Apply the recommended preset or add a custom rule.",
                )

            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"))
            ogeler.append(discord.ui.Separator(visible=True))

            sablon_btn = discord.ui.Button(
                label=metin("Önerilen Şablon (3->1sa, 5->At)", "Apply Preset (3->1h, 5->Kick)"),
                style=discord.ButtonStyle.success,
            )

            async def _sablon_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(self.guild_id, ceza_merdiveni=VARSAYILAN_MERDIVEN)
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            sablon_btn.callback = _sablon_cb

            ekle_btn = discord.ui.Button(
                label=metin("Kural Ekle", "Add Rule"),
                style=discord.ButtonStyle.primary,
            )

            async def _ekle_cb(interaction: discord.Interaction) -> None:
                await interaction.response.send_modal(CezaMerdiveniModal(self))

            ekle_btn.callback = _ekle_cb

            sifirla_btn = discord.ui.Button(
                label=metin("Kuralları Temizle", "Clear Rules"),
                style=discord.ButtonStyle.danger,
                disabled=not merdiven,
            )

            async def _sifirla_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(self.guild_id, ceza_merdiveni=[])
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            sifirla_btn.callback = _sifirla_cb
            ogeler.append(discord.ui.ActionRow(sablon_btn, ekle_btn, sifirla_btn))
            ogeler.append(self._sekme_satiri())

        else:  # otomasyon
            baslik = metin("Otomatik Koruma Kuralları", "AutoMod Filters")
            kelime_ozet = ", ".join(f"`{k}`" for k in kelimeler[:12]) or metin("Tanımlı kelime yok", "No words configured")
            if len(kelimeler) > 12:
                kelime_ozet += f" (+{len(kelimeler) - 12})"
            govde = (
                f"**{metin('Davet Bağlantısı Engeli', 'Invite Link Blocker')}:** `[{_durum_etiket(davet)}]`\n"
                f"**{metin('Hızlı Mesaj / Taşkın Koruması', 'Rapid Flood / Spam Guard')}:** `[{_durum_etiket(spam)}]` "
                f"({a.get('spam_esik', 5)} / {a.get('spam_pencere_sn', 6)}s)\n"
                f"**{metin('Yasaklı Kelimeler', 'Banned Words')}:** {kelime_ozet}"
            )
            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"))
            ogeler.append(discord.ui.Separator(visible=True))

            davet_btn = discord.ui.Button(
                label=metin(
                    f"Davet Engeli: {_durum_etiket(davet)}",
                    f"Invite Blocker: {_durum_etiket(davet)}",
                ),
                style=discord.ButtonStyle.success if davet else discord.ButtonStyle.danger,
            )

            async def _davet_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(self.guild_id, davet_engelle=not davet)
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            davet_btn.callback = _davet_cb

            spam_btn = discord.ui.Button(
                label=metin(
                    f"Taşkın Koruması: {_durum_etiket(spam)}",
                    f"Spam Guard: {_durum_etiket(spam)}",
                ),
                style=discord.ButtonStyle.success if spam else discord.ButtonStyle.danger,
            )

            async def _spam_cb(interaction: discord.Interaction) -> None:
                await guvenli_ertele(interaction, dusunuyor=False)
                self.ayar = await db.mod_ayar_guncelle(self.guild_id, spam_koruma=not spam)
                self.cog.ayar_onbellegi_temizle(self.guild_id)
                self._arayuzu_kur()
                await self._guncelle(interaction)

            spam_btn.callback = _spam_cb

            kelime_btn = discord.ui.Button(
                label=metin("Yasaklı Kelimeleri Düzenle", "Edit Banned Words"),
                style=discord.ButtonStyle.secondary,
            )

            async def _kelime_cb(interaction: discord.Interaction) -> None:
                await interaction.response.send_modal(YasakliKelimeModal(self, kelimeler))

            kelime_btn.callback = _kelime_cb

            esik_btn = discord.ui.Button(
                label=metin("Taşkın Eşiği", "Spam Threshold"),
                style=discord.ButtonStyle.secondary,
            )

            async def _esik_cb(interaction: discord.Interaction) -> None:
                await interaction.response.send_modal(
                    SpamEsikModal(self, int(a.get("spam_esik", 5)), int(a.get("spam_pencere_sn", 6)))
                )

            esik_btn.callback = _esik_cb

            ogeler.append(discord.ui.ActionRow(davet_btn, spam_btn, kelime_btn, esik_btn))
            ogeler.append(self._sekme_satiri())

        ogeler.append(
            discord.ui.TextDisplay(
                f"-# {metin('Değişiklikler anında kaydedilir • Ham ID gerekmez', 'Changes save immediately • Zero raw IDs needed')}"
            )
        )
        self.add_item(discord.ui.Container(*ogeler, accent_color=renk))


# ── Yonetim Cog ──────────────────────────────────────────────────────────────


class Yonetim(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._ayar_onbellek: dict[int, tuple[float, dict[str, Any]]] = {}
        self._mesaj_iz: dict[tuple[int, int], deque[float]] = defaultdict(deque)
        self._son_budama_ts: float = time.monotonic()
        self._uyari_menu = app_commands.ContextMenu(
            name=komut_adi("Uyar", "Warn"),
            callback=self._baglam_uyar,
        )
        self._sustur_menu = app_commands.ContextMenu(
            name=komut_adi("10 dk Sustur", "Timeout 10m"),
            callback=self._baglam_sustur,
        )

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self._uyari_menu)
        self.bot.tree.add_command(self._sustur_menu)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self._uyari_menu.name, type=self._uyari_menu.type)
        self.bot.tree.remove_command(self._sustur_menu.name, type=self._sustur_menu.type)

    def ayar_onbellegi_temizle(self, guild_id: int) -> None:
        self._ayar_onbellek.pop(guild_id, None)

    async def _mod_ayar_getir_onbellekli(self, guild_id: int) -> dict[str, Any]:
        simdi = time.monotonic()
        kayit = self._ayar_onbellek.get(guild_id)
        if kayit and simdi - kayit[0] < 60.0:
            return kayit[1]
        ayar = await db.mod_ayar_getir(guild_id)
        self._ayar_onbellek[guild_id] = (simdi, ayar)
        return ayar

    # ── Sağ-Tık Bağlam Menüleri ──

    async def _baglam_uyar(self, interaction: discord.Interaction, uye: discord.Member) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        if not interaction.user.guild_permissions.moderate_members:
            await hata_gonder(interaction, "yetki_yok", yetki=metin("Üyeleri Sustur", "Timeout Members"))
            return
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return
        await interaction.response.send_modal(HizliUyariModal(self, uye))

    async def _baglam_sustur(self, interaction: discord.Interaction, uye: discord.Member) -> None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        if not interaction.user.guild_permissions.moderate_members:
            await hata_gonder(interaction, "yetki_yok", yetki=metin("Üyeleri Sustur", "Timeout Members"))
            return
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return
        await interaction.response.send_modal(HizliSusturModal(self, uye))

    # ── Ortak Uygulama Yardımcıları ──

    async def _uyari_uygula(
        self, interaction: discord.Interaction, uye: discord.Member, sebep: str
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return

        uyari_id = await db.uyari_ekle(interaction.guild.id, uye.id, interaction.user.id, sebep)
        tum_uyarilar = await db.uyarilari_getir(interaction.guild.id, uye.id)
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Uyarı", "Warning"),
            f"{uye.mention} (`{uye.id}`)",
            interaction.user,
            sebep,
            hedef_id=uye.id,
            hedef_nesne=uye,
            ek_bilgi=f"#{uyari_id}",
        )
        merdiven_notu = await _ceza_merdiveni_degerlendir(
            self.bot, interaction.guild, uye, interaction.user
        )

        detay = metin(
            "{uye} uyarıldı (**#{id}**).\n**Sebep:** {sebep}\n**Toplam Uyarı:** {sayi}",
            "{uye} has been warned (**#{id}**).\n**Reason:** {sebep}\n**Total Warnings:** {sayi}",
            uye=uye.mention,
            id=uyari_id,
            sebep=sebep,
            sayi=len(tum_uyarilar),
        )
        if merdiven_notu:
            detay += f"\n\n{merdiven_notu}"
        await guvenli_yanit(
            interaction,
            view=uyari_karti(metin("Uyarı Kaydedildi", "Warning Recorded"), detay),
        )

    async def _sustur_uygula(
        self, interaction: discord.Interaction, uye: discord.Member, saniye: int, sebep: str
    ) -> None:
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return

        try:
            await uye.timeout(timedelta(seconds=saniye), reason=f"{interaction.user}: {sebep}")
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri Sustur", "Timeout Members"))
            return
        except discord.HTTPException as exc:
            await hata_gonder(interaction, "genel", detay=str(exc))
            return

        sure_metni = sure_bicimle(saniye)
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Susturma", "Timeout"),
            f"{uye.mention} (`{uye.id}`)",
            interaction.user,
            sebep,
            hedef_id=uye.id,
            hedef_nesne=uye,
            ek_bilgi=sure_metni,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Üye Susturuldu", "Member Timed Out"),
                metin(
                    "{uye}, **{sure}** boyunca susturuldu.\n**Sebep:** {sebep}",
                    "{uye} has been timed out for **{sure}**.\n**Reason:** {sebep}",
                    uye=uye.mention,
                    sure=sure_metni,
                    sebep=sebep,
                ),
            ),
        )

    # ── Slash Komutları ──

    @app_commands.command(
        name=komut_adi("uyar", "warn"),
        description=aciklama("Bir üyeye kayıtlı uyarı verir", "Issue a recorded warning to a member"),
    )
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"), sebep=secenek_adi("sebep", "reason"))
    @app_commands.describe(
        uye=aciklama("Uyarılacak üye", "Member to warn"),
        sebep=aciklama("Uyarı sebebi", "Reason for the warning"),
    )
    async def uyar(
        self,
        interaction: discord.Interaction,
        uye: discord.Member,
        sebep: str,
    ) -> None:
        await guvenli_ertele(interaction)
        await self._uyari_uygula(interaction, uye, sebep.strip())

    @app_commands.command(
        name=komut_adi("uyarilar", "warnings"),
        description=aciklama("Bir üyenin uyarı geçmişini gösterir ve yönetir", "View and manage a member's warnings"),
    )
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"))
    @app_commands.describe(uye=aciklama("Uyarıları incelenecek üye", "Member whose warnings to inspect"))
    async def uyarilar(self, interaction: discord.Interaction, uye: discord.Member) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        liste = await db.uyarilari_getir(interaction.guild.id, uye.id)
        yetkili = interaction.user.guild_permissions.moderate_members
        view = UyariYonetimView(interaction.guild.id, uye, interaction.user.id, liste, yetkili)
        await guvenli_yanit(interaction, view=view, gizli=True)

    @app_commands.command(
        name=komut_adi("sustur", "timeout"),
        description=aciklama(
            "Bir üyeyi belirli süre susturur (ör. 30sn, 10dk, 1sa, 2g)",
            "Timeout a member for a duration (e.g. 30s, 10m, 1h, 2d)",
        ),
    )
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    @app_commands.rename(
        uye=secenek_adi("uye", "member"),
        sure=secenek_adi("sure", "duration"),
        sebep=secenek_adi("sebep", "reason"),
    )
    @app_commands.describe(
        uye=aciklama("Susturulacak üye", "Member to timeout"),
        sure=aciklama("Süre (30sn, 10dk, 1sa, 2g, en fazla 28g)", "Duration (30s, 10m, 1h, 2d, max 28d)"),
        sebep=aciklama("Susturma sebebi (isteğe bağlı)", "Reason for the timeout (optional)"),
    )
    async def sustur(
        self,
        interaction: discord.Interaction,
        uye: discord.Member,
        sure: str,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        saniye = sure_coz(sure, azami_sn=MAX_SUSTURMA_SN)
        if saniye is None:
            await hata_gonder(interaction, "gecersiz_sure")
            return
        aciklama_sebep = (sebep or "").strip() or metin("Sebep belirtilmedi", "No reason provided")
        await self._sustur_uygula(interaction, uye, saniye, aciklama_sebep)

    @app_commands.command(
        name=komut_adi("susturma-kaldir", "untimeout"),
        description=aciklama("Bir üyenin susturma cezasını kaldırır", "Remove an active timeout from a member"),
    )
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"), sebep=secenek_adi("sebep", "reason"))
    @app_commands.describe(
        uye=aciklama("Susturması kaldırılacak üye", "Member to remove timeout from"),
        sebep=aciklama("Kaldırma sebebi (isteğe bağlı)", "Reason (optional)"),
    )
    async def susturma_kaldir(
        self,
        interaction: discord.Interaction,
        uye: discord.Member,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return
        aciklama_sebep = (sebep or "").strip() or metin("Susturma kaldırıldı", "Timeout removed")
        try:
            await uye.timeout(None, reason=f"{interaction.user}: {aciklama_sebep}")
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri Sustur", "Timeout Members"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Susturma Kaldırıldı", "Timeout Removed"),
            f"{uye.mention} (`{uye.id}`)",
            interaction.user,
            aciklama_sebep,
            hedef_id=uye.id,
            hedef_nesne=uye,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Susturma Kaldırıldı", "Timeout Removed"),
                metin(
                    "{uye} artık tekrar konuşabilir.\n**Sebep:** {sebep}",
                    "{uye} can now communicate again.\n**Reason:** {sebep}",
                    uye=uye.mention,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("at", "kick"),
        description=aciklama("Bir üyeyi sunucudan atar", "Kick a member from the server"),
    )
    @app_commands.default_permissions(kick_members=True)
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"), sebep=secenek_adi("sebep", "reason"))
    @app_commands.describe(
        uye=aciklama("Sunucudan atılacak üye", "Member to kick"),
        sebep=aciklama("Atma sebebi (isteğe bağlı)", "Reason for kicking (optional)"),
    )
    async def at(
        self,
        interaction: discord.Interaction,
        uye: discord.Member,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return
        aciklama_sebep = (sebep or "").strip() or metin("Sebep belirtilmedi", "No reason provided")
        try:
            await uye.kick(reason=f"{interaction.user}: {aciklama_sebep}")
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri At", "Kick Members"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Sunucudan Atma", "Kick"),
            f"{uye} (`{uye.id}`)",
            interaction.user,
            aciklama_sebep,
            hedef_id=uye.id,
            hedef_nesne=uye,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Üye Atıldı", "Member Kicked"),
                metin(
                    "**{uye}** sunucudan atıldı.\n**Sebep:** {sebep}",
                    "**{uye}** has been kicked from the server.\n**Reason:** {sebep}",
                    uye=uye.display_name,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("yasakla", "ban"),
        description=aciklama("Bir üyeyi sunucudan yasaklar", "Ban a member from the server"),
    )
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    @app_commands.rename(
        uye=secenek_adi("uye", "member"),
        sebep=secenek_adi("sebep", "reason"),
        mesaj_gun=secenek_adi("mesaj-sil-gun", "delete-days"),
    )
    @app_commands.describe(
        uye=aciklama("Yasaklanacak üye", "Member to ban"),
        sebep=aciklama("Yasaklama sebebi (isteğe bağlı)", "Reason for the ban (optional)"),
        mesaj_gun=aciklama("Son kaç günlük mesajı silinsin (0-7)", "Days of message history to delete (0-7)"),
    )
    async def yasakla(
        self,
        interaction: discord.Interaction,
        uye: discord.Member,
        sebep: str | None = None,
        mesaj_gun: app_commands.Range[int, 0, 7] = 0,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None and isinstance(interaction.user, discord.Member)
        hata = _hiyerarsi_kontrol(interaction.guild, interaction.user, uye)
        if hata:
            await hata_gonder(interaction, hata)
            return
        aciklama_sebep = (sebep or "").strip() or metin("Sebep belirtilmedi", "No reason provided")
        try:
            await uye.ban(
                reason=f"{interaction.user}: {aciklama_sebep}",
                delete_message_seconds=mesaj_gun * 86400,
            )
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri Yasakla", "Ban Members"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Yasaklama", "Ban"),
            f"{uye} (`{uye.id}`)",
            interaction.user,
            aciklama_sebep,
            hedef_id=uye.id,
            hedef_nesne=uye,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Üye Yasaklandı", "Member Banned"),
                metin(
                    "**{uye}** sunucudan yasaklandı.\n**Sebep:** {sebep}",
                    "**{uye}** has been banned from the server.\n**Reason:** {sebep}",
                    uye=uye.display_name,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("yasak-kaldir", "unban"),
        description=aciklama("Kullanıcı ID ile yasağı kaldırır", "Unban a user by their Discord user ID"),
    )
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    @app_commands.rename(
        kullanici_id=secenek_adi("kullanici-id", "user-id"),
        sebep=secenek_adi("sebep", "reason"),
    )
    @app_commands.describe(
        kullanici_id=aciklama("Yasağı kaldırılacak kullanıcı ID'si", "Discord ID of the banned user"),
        sebep=aciklama("Kaldırma sebebi (isteğe bağlı)", "Reason for unbanning (optional)"),
    )
    async def yasak_kaldir(
        self,
        interaction: discord.Interaction,
        kullanici_id: str,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None
        if not kullanici_id.strip().isdigit():
            await hata_gonder(interaction, "bulunamadi", oge=kullanici_id)
            return
        uid = int(kullanici_id.strip())
        aciklama_sebep = (sebep or "").strip() or metin("Yasak kaldırıldı", "Ban lifted")
        try:
            await interaction.guild.unban(discord.Object(id=uid), reason=f"{interaction.user}: {aciklama_sebep}")
        except discord.NotFound:
            await hata_gonder(interaction, "bulunamadi", oge=str(uid))
            return
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Üyeleri Yasakla", "Ban Members"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Yasak Kaldırma", "Unban"),
            f"`{uid}`",
            interaction.user,
            aciklama_sebep,
            hedef_id=uid,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Yasak Kaldırıldı", "User Unbanned"),
                metin(
                    "`{uid}` kimlikli kullanıcının yasağı kaldırıldı.\n**Sebep:** {sebep}",
                    "User `{uid}` has been unbanned.\n**Reason:** {sebep}",
                    uid=uid,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("temizle", "purge"),
        description=aciklama("Kanaldan toplu mesaj siler (1-100)", "Bulk delete messages from the channel (1-100)"),
    )
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.guild_only()
    @app_commands.rename(adet=secenek_adi("adet", "amount"), uye=secenek_adi("uye", "member"))
    @app_commands.describe(
        adet=aciklama("Silinecek mesaj sayısı (1-100)", "Number of messages to delete (1-100)"),
        uye=aciklama("Yalnızca belirli bir üyenin mesajları (isteğe bağlı)", "Only delete messages from this member (optional)"),
    )
    async def temizle(
        self,
        interaction: discord.Interaction,
        adet: app_commands.Range[int, 1, 100],
        uye: discord.Member | None = None,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        kanal = interaction.channel
        if not isinstance(kanal, (discord.TextChannel, discord.Thread)):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        try:
            silinen = await kanal.purge(
                limit=adet,
                check=(lambda m: m.author.id == uye.id) if uye else (lambda _m: True),
            )
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Mesajları Yönet", "Manage Messages"))
            return

        if interaction.guild:
            await _mod_log_gonder(
                self.bot,
                interaction.guild,
                metin("Mesaj Temizleme", "Message Purge"),
                f"{kanal.mention}",
                interaction.user,
                metin("{n} mesaj silindi", "{n} messages deleted", n=len(silinen)),
                hedef_id=kanal.id,
            )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Mesajlar Temizlendi", "Messages Purged"),
                metin(
                    "**{n}** mesaj bu kanaldan silindi.",
                    "Deleted **{n}** messages from this channel.",
                    n=len(silinen),
                ),
            ),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("kilitle", "lock"),
        description=aciklama("Bir metin kanalında mesaj göndermeyi kilitler", "Lock a text channel for @everyone"),
    )
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    @app_commands.rename(kanal=secenek_adi("kanal", "channel"), sebep=secenek_adi("sebep", "reason"))
    @app_commands.describe(
        kanal=aciklama("Kilitlenecek kanal (boşsa bu kanal)", "Channel to lock (defaults to current)"),
        sebep=aciklama("Kilitleme sebebi (isteğe bağlı)", "Reason for locking (optional)"),
    )
    async def kilitle(
        self,
        interaction: discord.Interaction,
        kanal: discord.TextChannel | None = None,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None
        hedef = kanal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if hedef is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        aciklama_sebep = (sebep or "").strip() or metin("Kanal kilitlendi", "Channel locked")
        izin = hedef.overwrites_for(interaction.guild.default_role)
        izin.send_messages = False
        try:
            await hedef.set_permissions(
                interaction.guild.default_role,
                overwrite=izin,
                reason=f"{interaction.user}: {aciklama_sebep}",
            )
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Kanal Kilitlendi", "Channel Locked"),
            hedef.mention,
            interaction.user,
            aciklama_sebep,
            hedef_id=hedef.id,
        )
        await guvenli_yanit(
            interaction,
            view=uyari_karti(
                metin("Kanal Kilitlendi", "Channel Locked"),
                metin(
                    "{kanal} yazışmaya kapatıldı.\n**Sebep:** {sebep}",
                    "{kanal} has been locked.\n**Reason:** {sebep}",
                    kanal=hedef.mention,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("kilit-ac", "unlock"),
        description=aciklama("Kilitli bir metin kanalını tekrar açar", "Unlock a previously locked text channel"),
    )
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    @app_commands.rename(kanal=secenek_adi("kanal", "channel"), sebep=secenek_adi("sebep", "reason"))
    @app_commands.describe(
        kanal=aciklama("Kilidi açılacak kanal (boşsa bu kanal)", "Channel to unlock (defaults to current)"),
        sebep=aciklama("Açma sebebi (isteğe bağlı)", "Reason for unlocking (optional)"),
    )
    async def kilit_ac(
        self,
        interaction: discord.Interaction,
        kanal: discord.TextChannel | None = None,
        sebep: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction)
        assert interaction.guild is not None
        hedef = kanal or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
        if hedef is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        aciklama_sebep = (sebep or "").strip() or metin("Kanal kilidi açıldı", "Channel unlocked")
        izin = hedef.overwrites_for(interaction.guild.default_role)
        izin.send_messages = None
        try:
            await hedef.set_permissions(
                interaction.guild.default_role,
                overwrite=izin,
                reason=f"{interaction.user}: {aciklama_sebep}",
            )
        except discord.Forbidden:
            await hata_gonder(interaction, "bot_yetki_yok", yetki=metin("Kanalları Yönet", "Manage Channels"))
            return
        await _mod_log_gonder(
            self.bot,
            interaction.guild,
            metin("Kanal Kilidi Açıldı", "Channel Unlocked"),
            hedef.mention,
            interaction.user,
            aciklama_sebep,
            hedef_id=hedef.id,
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Kanal Kilidi Açıldı", "Channel Unlocked"),
                metin(
                    "{kanal} tekrar yazışmaya açıldı.\n**Sebep:** {sebep}",
                    "{kanal} is now unlocked.\n**Reason:** {sebep}",
                    kanal=hedef.mention,
                    sebep=aciklama_sebep,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("mod-ayar", "mod-setup"),
        description=aciklama(
            "Tek mesajlı moderasyon, ceza merdiveni ve otomatik koruma sihirbazı",
            "Single-message moderation, penalty ladder, and AutoMod setup wizard",
        ),
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.guild_only()
    async def mod_ayar(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        ayar = await db.mod_ayar_getir(interaction.guild.id)
        sihirbaz = ModAyarSihirbazi(self, interaction.guild.id, interaction.user.id, ayar)
        await guvenli_yanit(interaction, view=sihirbaz, gizli=True)

    # ── Gerçek Zamanlı Otomatik Koruma (AutoMod) ──

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild or not isinstance(message.author, discord.Member):
            return
        if message.author.guild_permissions.manage_messages or message.author.id in GUVENILIR_IDLER:
            return

        simdi_budama = time.monotonic()
        if simdi_budama - self._son_budama_ts >= 300.0:
            self._son_budama_ts = simdi_budama
            self._ayar_onbellek = {
                gid: kv for gid, kv in self._ayar_onbellek.items() if (simdi_budama - kv[0]) < 300.0
            }
            silinecek_iz = [
                k for k, dq in self._mesaj_iz.items() if not dq or (simdi_budama - dq[-1]) >= 300.0
            ]
            for k in silinecek_iz:
                self._mesaj_iz.pop(k, None)

        ayar = await self._mod_ayar_getir_onbellekli(message.guild.id)
        davet_acik = bool(ayar.get("davet_engelle"))
        spam_acik = bool(ayar.get("spam_koruma"))
        kelimeler: list[str] = ayar.get("yasakli_kelimeler") or []
        if not (davet_acik or spam_acik or kelimeler):
            return

        muaf_kanallar = set(ayar.get("muaf_kanallar") or [])
        if message.channel.id in muaf_kanallar:
            return
        muaf_roller = set(ayar.get("muaf_roller") or [])
        if any(r.id in muaf_roller for r in message.author.roles):
            return

        ihlal_sebep: str | None = None
        icerik = message.content or ""

        if davet_acik and DAVET_DESEN.search(icerik):
            ihlal_sebep = metin("İzinsiz davet bağlantısı", "Unauthorized invite link")
        elif kelimeler:
            kucuk = icerik.lower()
            for kelime in kelimeler:
                if kelime and kelime in kucuk:
                    ihlal_sebep = metin("Yasaklı ifade kullanımı", "Banned phrase detected")
                    break

        if ihlal_sebep is None and spam_acik:
            esik = max(3, int(ayar.get("spam_esik", 5)))
            pencere = max(2, int(ayar.get("spam_pencere_sn", 6)))
            simdi = time.monotonic()
            kuyruk = self._mesaj_iz[(message.guild.id, message.author.id)]
            kuyruk.append(simdi)
            while kuyruk and simdi - kuyruk[0] > pencere:
                kuyruk.popleft()
            if len(kuyruk) >= esik:
                kuyruk.clear()
                ihlal_sebep = metin("Hızlı mesaj taşkını (otomatik koruma)", "Rapid message flood (AutoMod)")
                try:
                    await message.author.timeout(timedelta(seconds=120), reason=ihlal_sebep)
                except discord.HTTPException:
                    pass

        if ihlal_sebep is None:
            return

        try:
            await message.delete()
        except discord.HTTPException:
            pass

        try:
            await message.channel.send(
                f"{message.author.mention} — {ihlal_sebep}.",
                delete_after=6.0,
            )
        except discord.HTTPException:
            pass

        bot_uye = message.guild.me
        if bot_uye is not None:
            await _mod_log_gonder(
                self.bot,
                message.guild,
                metin("Otomatik Koruma", "AutoMod"),
                f"{message.author.mention} (`{message.author.id}`)",
                bot_uye,
                ihlal_sebep,
                hedef_id=message.author.id,
                hedef_nesne=message.author,
                ek_bilgi=f"<#{message.channel.id}>",
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Yonetim(bot))
