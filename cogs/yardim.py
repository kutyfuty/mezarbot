"""
MezarBot v2 — Lawliet-kalitesinde Components V2 Dinamik Yardım Sistemi.

- Bot ağacındaki canlı slash komutlarını dinamik olarak okur (ölü komut göstermez).
- Gerçekçi kullanım örnekleri ve gerekli izinleri otomatik çıkarır.
- Parametresiz bilgi/durum komutları için tek tıkla "Çalıştır" düğmesi sunar.
- %100 Türkçe (mezarbot) / %100 İngilizce (member) profil izolasyonu.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from dil import aciklama, en_mi, komut_adi, metin, secenek_adi
from utils.ui_kit import (
    RENK_ANA,
    RENK_BILGI,
    RENK_MOR,
    guvenli_ertele,
    guvenli_yanit,
    kart_olustur,
)

logger = logging.getLogger("MezarBot.Yardim")

# Kategori anahtarları ve ait oldukları cog / komut eşlemeleri
KATEGORI_SIRASI: tuple[str, ...] = (
    "muzik",
    "moderasyon",
    "sunucu",
    "etkilesim",
    "mezarcafe",
    "bilgi",
)

COG_KATEGORI: dict[str, str] = {
    "Muzik": "muzik",
    "Yonetim": "moderasyon",
    "Kayit": "sunucu",
    "Sunucu": "sunucu",
    "OzelOda": "sunucu",
    "Destek": "sunucu",
    "Etkilesim": "etkilesim",
    "Mezarpoly": "mezarcafe",
    "Yardim": "bilgi",
    "YapayZeka": "bilgi",
}

KOMUT_KATEGORI_OZEL: dict[str, str] = {
    "bilgi": "bilgi",
    "info": "bilgi",
    "yardim": "bilgi",
    "help": "bilgi",
    "sohbet-sifirla": "bilgi",
    "chat-reset": "bilgi",
}

# Tek tıkla çalıştırılabilir güvenli, parametresiz komutlar
HIZLI_CALISTIRILABILIR: frozenset[str] = frozenset(
    {
        "bilgi bot",
        "bilgi sunucu",
        "info bot",
        "info server",
        "profil",
        "profile",
        "siralama",
        "leaderboard",
        "mezarcafe",
        "eslestir",
        "link",
        "sira",
        "queue",
        "simdi",
        "nowplaying",
    }
)


@dataclass(slots=True)
class KomutKaydi:
    tam_ad: str
    kategori: str
    aciklama_metni: str
    ornek: str
    yetki_metni: str
    parametresiz: bool
    komut_nesnesi: app_commands.Command[Any, Any, Any]


def _kategori_bilgisi(anahtar: str) -> tuple[str, str]:
    harita: dict[str, tuple[str, str, str, str]] = {
        "muzik": (
            "Müzik",
            "Music",
            "Lavalink v4 tabanlı kesintisiz müzik oynatma, sıra ve çalma listeleri.",
            "Uninterrupted Lavalink v4 music playback, queue controls, and playlists.",
        ),
        "moderasyon": (
            "Moderasyon",
            "Moderation",
            "Uyarı, susturma, yasaklama, temizlik ve otomatik koruma sihirbazı.",
            "Warnings, timeouts, bans, purge tools, and the AutoMod setup wizard.",
        ),
        "sunucu": (
            "Sunucu Yönetimi",
            "Server Management",
            "Denetim kaydı, karşılama, rol panelleri, yapışkan mesajlar, özel odalar ve destek.",
            "Audit logs, welcome cards, role panels, sticky messages, temp voice, and tickets.",
        ),
        "etkilesim": (
            "Etkileşim & Takip",
            "Activity & Alerts",
            "Reklamsız aktivite XP sistemi ve YouTube, Twitch, Kick yayın bildirimleri.",
            "Ad-free activity XP tracking and YouTube, Twitch, and Kick live alerts.",
        ),
        "mezarcafe": (
            "Mezar Café",
            "Mezar Café",
            "Hesap eşleştirme, oyuncu kartları ve canlı masa davet bağlantıları.",
            "Account linking, player cards, and live table invite links.",
        ),
        "bilgi": (
            "Bilgi & Asistan",
            "Info & Assistant",
            "Sunucu/üye/bot bilgileri, yardım menüsü ve sohbet asistanı.",
            "Server, member, and bot info cards, help directory, and chat assistant.",
        ),
    }
    tr_ad, en_ad, tr_acik, en_acik = harita.get(
        anahtar,
        ("Diğer", "Other", "Genel bot komutları.", "General bot commands."),
    )
    return (en_ad if en_mi() else tr_ad, en_acik if en_mi() else tr_acik)


def _parametre_ornegi(param: app_commands.Parameter) -> str:
    ad = param.display_name.lower()
    tip = param.type
    if tip == discord.AppCommandOptionType.user:
        return "@member" if en_mi() else "@uye"
    if tip == discord.AppCommandOptionType.channel:
        return "#channel" if en_mi() else "#kanal"
    if tip == discord.AppCommandOptionType.role:
        return "@role" if en_mi() else "@rol"
    if tip == discord.AppCommandOptionType.boolean:
        return "true" if en_mi() else "evet"
    if tip == discord.AppCommandOptionType.integer:
        if any(k in ad for k in ("adet", "miktar", "count", "amount")):
            return "20"
        if any(k in ad for k in ("limit", "kazanan", "winner")):
            return "2"
        if any(k in ad for k in ("ses", "volume")):
            return "75"
        if any(k in ad for k in ("sira_no", "sıra_no", "index")):
            return "2"
        return "1"
    if param.choices:
        return str(param.choices[0].name)
    if any(k in ad for k in ("konum", "position")):
        return "1:30"
    if any(k in ad for k in ("filtre", "filter")):
        return "bass"
    if any(k in ad for k in ("sira_no", "sıra_no", "index")):
        return "2"
    if any(k in ad for k in ("sure", "duration", "time")):
        return "10m" if en_mi() else "10dk"
    if any(k in ad for k in ("sarki", "track", "query", "sorgu")):
        return "Daft Punk Instant Crush" if en_mi() else "Ceza Yerli Plaka"
    if any(k in ad for k in ("oda", "kod", "code")):
        return "A7K9M"
    if any(k in ad for k in ("sebep", "reason")):
        return "Spam" if en_mi() else "Kural ihlali"
    if any(k in ad for k in ("mesaj", "not", "note", "icerik", "content", "konu")):
        return "Hello!" if en_mi() else "Katılmak isteyen gelsin"
    return f"<{param.display_name}>"


def _yetki_ozeti(cmd: app_commands.Command[Any, Any, Any]) -> str:
    izinler = cmd.default_permissions
    if izinler is None and cmd.parent is not None:
        izinler = getattr(cmd.parent, "default_permissions", None)
    if izinler is None:
        return metin("Herkes", "Everyone")

    isim_haritasi: list[tuple[str, str, str]] = [
        ("administrator", "Yönetici", "Administrator"),
        ("manage_guild", "Sunucuyu Yönet", "Manage Server"),
        ("manage_channels", "Kanalları Yönet", "Manage Channels"),
        ("manage_roles", "Rolleri Yönet", "Manage Roles"),
        ("manage_messages", "Mesajları Yönet", "Manage Messages"),
        ("moderate_members", "Üyeleri Sustur", "Timeout Members"),
        ("kick_members", "Üyeleri At", "Kick Members"),
        ("ban_members", "Üyeleri Yasakla", "Ban Members"),
    ]
    bulunan: list[str] = []
    for attr, tr_ad, en_ad in isim_haritasi:
        if getattr(izinler, attr, False):
            bulunan.append(en_ad if en_mi() else tr_ad)
    if not bulunan:
        return metin("Yetkili", "Staff")
    return ", ".join(bulunan[:2])


def _canli_komutlari_topla(bot: commands.Bot) -> list[KomutKaydi]:
    kayitlar: list[KomutKaydi] = []

    def _gez(
        komut: app_commands.Command[Any, Any, Any] | app_commands.Group,
        ust_ad: str = "",
        ust_kategori: str | None = None,
    ) -> None:
        if isinstance(komut, app_commands.Group):
            cog_ad = type(komut.binding).__name__ if komut.binding else ""
            kat = KOMUT_KATEGORI_OZEL.get(komut.name) or COG_KATEGORI.get(cog_ad) or ust_kategori or "bilgi"
            yeni_ust = f"{ust_ad} {komut.name}".strip()
            for alt in komut.commands:
                _gez(alt, yeni_ust, kat)
            return

        if not isinstance(komut, app_commands.Command):
            return

        tam_ad = f"{ust_ad} {komut.name}".strip()
        kok_ad = tam_ad.split()[0]
        cog_ad = type(komut.binding).__name__ if komut.binding else ""
        kategori = (
            KOMUT_KATEGORI_OZEL.get(kok_ad)
            or ust_kategori
            or COG_KATEGORI.get(cog_ad)
            or "bilgi"
        )

        ornek_parcalar = [f"/{tam_ad}"]
        zorunlu_var = False
        for p in komut.parameters:
            if p.required:
                zorunlu_var = True
                ornek_parcalar.append(f"{p.display_name}:{_parametre_ornegi(p)}")
            elif len(ornek_parcalar) < 3:
                ornek_parcalar.append(f"[{p.display_name}:{_parametre_ornegi(p)}]")

        kayitlar.append(
            KomutKaydi(
                tam_ad=tam_ad,
                kategori=kategori,
                aciklama_metni=komut.description or metin("Açıklama yok.", "No description."),
                ornek=" ".join(ornek_parcalar),
                yetki_metni=_yetki_ozeti(komut),
                parametresiz=(not zorunlu_var and tam_ad in HIZLI_CALISTIRILABILIR),
                komut_nesnesi=komut,
            )
        )

    for top in bot.tree.get_commands():
        if isinstance(top, (app_commands.Command, app_commands.Group)):
            _gez(top)

    kayitlar.sort(key=lambda k: (KATEGORI_SIRASI.index(k.kategori) if k.kategori in KATEGORI_SIRASI else 99, k.tam_ad))
    return kayitlar


async def _komutu_calistir(interaction: discord.Interaction, kayit: KomutKaydi) -> None:
    """Parametresiz güvenli bir komutu doğrudan etkileşim üzerinden çalıştırır."""
    komut = kayit.komut_nesnesi
    try:
        if komut.binding is not None:
            await komut.callback(komut.binding, interaction)  # type: ignore[arg-type]
        else:
            await komut.callback(interaction)  # type: ignore[arg-type]
    except (discord.DiscordException, RuntimeError, ValueError, TypeError) as hata:
        logger.warning("Yardım hızlı çalıştırma hatası (%s): %s", kayit.tam_ad, hata)
        await guvenli_yanit(
            interaction,
            view=kart_olustur(
                metin("Komut Çalıştırılamadı", "Command Failed"),
                metin(
                    "`/{ad}` şu anda çalıştırılamadı. Komutu doğrudan sohbetten deneyebilirsin.",
                    "Could not run `/{ad}` right now. Try invoking it directly in chat.",
                    ad=kayit.tam_ad,
                ),
                renk=RENK_BILGI,
            ),
            gizli=True,
        )


class YardimMenu(discord.ui.LayoutView):
    """Lawliet-kalitesinde tek mesajlı, kategorili Components V2 Yardım Rehberi."""

    def __init__(
        self,
        bot: commands.Bot,
        kullanici_id: int,
        kayitlar: list[KomutKaydi],
        secili_kategori: str = "genel",
        secili_komut: KomutKaydi | None = None,
    ) -> None:
        super().__init__(timeout=240.0)
        self.bot = bot
        self.kullanici_id = kullanici_id
        self.kayitlar = kayitlar
        self.secili_kategori = secili_kategori
        self.secili_komut = secili_komut
        self._arayuzu_kur()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.kullanici_id:
            await guvenli_yanit(
                interaction,
                view=kart_olustur(
                    metin("Başka Kullanıcının Menüsü", "Menu Locked"),
                    metin(
                        "Kendi yardım menünü açmak için `/yardim` komutunu kullan.",
                        "Run `/help` to open your own interactive help menu.",
                    ),
                    renk=RENK_BILGI,
                ),
                gizli=True,
            )
            return False
        return True

    def _arayuzu_kur(self) -> None:
        self.clear_items()
        ogeler: list[discord.ui.Item[Any]] = []

        if self.secili_komut is not None:
            k = self.secili_komut
            kat_ad, _ = _kategori_bilgisi(k.kategori)
            baslik = f"/{k.tam_ad}"
            govde = (
                f"{k.aciklama_metni}\n\n"
                f"**{metin('Kategori', 'Category')}:** {kat_ad}\n"
                f"**{metin('Gerekli İzin', 'Required Permission')}:** {k.yetki_metni}\n"
                f"**{metin('Örnek Kullanım', 'Example Usage')}:** `{k.ornek}`"
            )
            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{govde}"))
            ogeler.append(discord.ui.Separator(visible=True))
            ogeler.append(self._kategori_secici_satiri())

            butonlar: list[discord.ui.Item[Any]] = []
            if k.parametresiz:
                calistir_btn = discord.ui.Button(
                    label=metin(f"Çalıştır: /{k.tam_ad}", f"Run: /{k.tam_ad}"),
                    style=discord.ButtonStyle.success,
                )

                async def _calistir_cb(interaction: discord.Interaction, hedef: KomutKaydi = k) -> None:
                    await _komutu_calistir(interaction, hedef)

                calistir_btn.callback = _calistir_cb
                butonlar.append(calistir_btn)

            geri_btn = discord.ui.Button(
                label=metin("Kategoriye Dön", "Back to Category"),
                style=discord.ButtonStyle.secondary,
            )

            async def _geri_cb(interaction: discord.Interaction) -> None:
                self.secili_kategori = k.kategori
                self.secili_komut = None
                self._arayuzu_kur()
                await self._mesaji_guncelle(interaction)

            geri_btn.callback = _geri_cb
            butonlar.append(geri_btn)
            ogeler.append(discord.ui.ActionRow(*butonlar))
            ogeler.append(
                discord.ui.TextDisplay(
                    f"-# {metin('MezarBot v2 • Canlı Komut Rehberi', 'MezarMember v2 • Live Command Directory')}"
                )
            )
            self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_ANA))
            return

        if self.secili_kategori == "genel":
            toplam = len(self.kayitlar)
            baslik = metin("MezarBot v2 — Komut Rehberi", "MezarMember v2 — Command Guide")
            giris = metin(
                "Aşağıdaki menüden bir kategori seçerek tüm aktif slash komutlarını, gerçekçi örneklerini ve gerekli izinleri görebilirsin. Belirli bir komutun detayı için `/yardim komut:<ad>` yaz.",
                "Select a category below to browse all live slash commands, realistic examples, and required permissions. Use `/help command:<name>` to inspect a single command.",
            )
            satirlar: list[str] = []
            for kat in KATEGORI_SIRASI:
                adet = sum(1 for k in self.kayitlar if k.kategori == kat)
                if adet == 0:
                    continue
                ad, ozet = _kategori_bilgisi(kat)
                satirlar.append(f"**{ad}** (`{adet}`) — {ozet}")

            ogeler.append(discord.ui.TextDisplay(f"### {baslik}\n{giris}"))
            ogeler.append(discord.ui.Separator(visible=True))
            ogeler.append(discord.ui.TextDisplay("\n".join(satirlar) or metin("Aktif komut yok.", "No active commands.")))
            ogeler.append(discord.ui.Separator(visible=True))
            ogeler.append(self._kategori_secici_satiri())

            hizli = next((k for k in self.kayitlar if k.parametresiz), None)
            if hizli is not None:
                btn = discord.ui.Button(
                    label=metin(f"Hızlı Çalıştır: /{hizli.tam_ad}", f"Quick Run: /{hizli.tam_ad}"),
                    style=discord.ButtonStyle.primary,
                )

                async def _hizli_cb(interaction: discord.Interaction, hedef: KomutKaydi = hizli) -> None:
                    await _komutu_calistir(interaction, hedef)

                btn.callback = _hizli_cb
                ogeler.append(discord.ui.ActionRow(btn))

            ogeler.append(
                discord.ui.TextDisplay(
                    f"-# {metin('Toplam {n} aktif slash komutu • Sıfır ölü komut', 'Total {n} live slash commands • Zero dead entries', n=toplam)}"
                )
            )
            self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))
            return

        # Kategori görünümü
        kat_ad, kat_ozet = _kategori_bilgisi(self.secili_kategori)
        kat_komutlar = [k for k in self.kayitlar if k.kategori == self.secili_kategori]
        baslik_metni = f"### {kat_ad}\n{kat_ozet}"
        if self.secili_kategori == "muzik":
            baslik_metni = f"{baslik_metni}\n\n{self._muzik_kisayol_satiri()}"
        ogeler.append(discord.ui.TextDisplay(baslik_metni))
        ogeler.append(discord.ui.Separator(visible=True))

        satir_listesi: list[str] = []
        for k in kat_komutlar[:18]:
            yetki_etiket = f" • `{k.yetki_metni}`" if k.yetki_metni not in ("Herkes", "Everyone") else ""
            satir_listesi.append(f"`/{k.tam_ad}`{yetki_etiket}\n{k.aciklama_metni}\n-# {metin('Örnek', 'Example')}: `{k.ornek}`")

        blok = "\n\n".join(satir_listesi) if satir_listesi else metin("Bu kategoride aktif komut bulunmuyor.", "No live commands in this category.")
        ogeler.append(discord.ui.TextDisplay(blok[:3800]))
        ogeler.append(discord.ui.Separator(visible=True))
        ogeler.append(self._kategori_secici_satiri())

        aksiyonlar: list[discord.ui.Item[Any]] = []
        ana_btn = discord.ui.Button(
            label=metin("Ana Sayfa", "Overview"),
            style=discord.ButtonStyle.secondary,
        )

        async def _ana_cb(interaction: discord.Interaction) -> None:
            self.secili_kategori = "genel"
            self.secili_komut = None
            self._arayuzu_kur()
            await self._mesaji_guncelle(interaction)

        ana_btn.callback = _ana_cb
        aksiyonlar.append(ana_btn)

        # Kategorideki parametresiz ilk 2 komut için tek tıkla "Çalıştır"
        for k in [x for x in kat_komutlar if x.parametresiz][:2]:
            btn = discord.ui.Button(
                label=metin(f"Çalıştır: /{k.tam_ad}", f"Run: /{k.tam_ad}"),
                style=discord.ButtonStyle.success,
            )

            async def _kat_calistir(interaction: discord.Interaction, hedef: KomutKaydi = k) -> None:
                await _komutu_calistir(interaction, hedef)

            btn.callback = _kat_calistir
            aksiyonlar.append(btn)

        ogeler.append(discord.ui.ActionRow(*aksiyonlar))
        ogeler.append(
            discord.ui.TextDisplay(
                f"-# {metin('{n} komut listelendi', 'Showing {n} commands', n=len(kat_komutlar))}"
            )
        )
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))

    def _muzik_kisayol_satiri(self) -> str:
        temel = (
            ["!p", "!atla", "!duraklat", "!devam", "!durdur", "!cik", "!sira", "!ses", "!otomatik"]
            if not en_mi()
            else ["!p", "!skip", "!pause", "!resume", "!stop", "!leave", "!queue", "!vol", "!autoplay"]
        )
        ek_adaylar = ("filtre", "sar", "np", "radyo") if not en_mi() else ("filter", "seek", "np", "radio")
        get_cmd = getattr(self.bot, "get_command", None)
        if callable(get_cmd):
            for ad in ek_adaylar:
                if get_cmd(ad) is not None:
                    temel.append(f"!{ad}")
        kisayollar = ", ".join(f"`{k}`" for k in temel)
        return metin(
            "**Hızlı `!` Kısayolları:** {kisayollar}",
            "**Quick `!` Shortcuts:** {kisayollar}",
            kisayollar=kisayollar,
        )

    def _kategori_secici_satiri(self) -> discord.ui.ActionRow[Any]:
        secenekler: list[discord.SelectOption] = [
            discord.SelectOption(
                label=metin("Genel Bakış", "Overview"),
                value="genel",
                description=metin("Tüm kategorilerin özeti", "Summary of all categories"),
                default=(self.secili_kategori == "genel" and self.secili_komut is None),
            )
        ]
        for kat in KATEGORI_SIRASI:
            adet = sum(1 for k in self.kayitlar if k.kategori == kat)
            if adet == 0:
                continue
            ad, ozet = _kategori_bilgisi(kat)
            secenekler.append(
                discord.SelectOption(
                    label=f"{ad} ({adet})",
                    value=kat,
                    description=ozet[:100],
                    default=(self.secili_kategori == kat and self.secili_komut is None),
                )
            )

        secici = discord.ui.Select(
            placeholder=metin("Kategori seç...", "Choose a category..."),
            options=secenekler,
        )

        async def _secim_cb(interaction: discord.Interaction) -> None:
            self.secili_kategori = secici.values[0]
            self.secili_komut = None
            self._arayuzu_kur()
            await self._mesaji_guncelle(interaction)

        secici.callback = _secim_cb
        return discord.ui.ActionRow(secici)

    async def _mesaji_guncelle(self, interaction: discord.Interaction) -> None:
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=self)
            else:
                await interaction.edit_original_response(view=self)
        except discord.HTTPException as hata:
            if hata.code not in (10062, 40060):
                logger.warning("Yardım menüsü güncellenemedi: %s", hata)


class Yardim(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def _komut_otomatik_tamamla(
        self, interaction: discord.Interaction, mevcut: str
    ) -> list[app_commands.Choice[str]]:
        sorgu = mevcut.strip().lower().lstrip("/")
        kayitlar = _canli_komutlari_topla(self.bot)
        eslesen = [
            k for k in kayitlar if not sorgu or sorgu in k.tam_ad.lower() or sorgu in k.aciklama_metni.lower()
        ]
        return [
            app_commands.Choice(name=f"/{k.tam_ad} — {k.aciklama_metni}"[:100], value=k.tam_ad)
            for k in eslesen[:25]
        ]

    @app_commands.command(
        name=komut_adi("yardim", "help"),
        description=aciklama(
            "Kategorili etkileşimli komut rehberini açar",
            "Open the interactive categorized command guide",
        ),
    )
    @app_commands.rename(komut=secenek_adi("komut", "command"))
    @app_commands.describe(
        komut=aciklama(
            "Detayını görmek istediğin komut adı (isteğe bağlı)",
            "Specific command name to inspect (optional)",
        )
    )
    @app_commands.autocomplete(komut=_komut_otomatik_tamamla)
    async def yardim(self, interaction: discord.Interaction, komut: str | None = None) -> None:
        await guvenli_ertele(interaction, gizli=True)
        kayitlar = _canli_komutlari_topla(self.bot)

        secili: KomutKaydi | None = None
        if komut:
            hedef = komut.strip().lower().lstrip("/")
            secili = next((k for k in kayitlar if k.tam_ad.lower() == hedef), None)
            if secili is None:
                secili = next((k for k in kayitlar if hedef in k.tam_ad.lower()), None)
            if secili is None:
                await guvenli_yanit(
                    interaction,
                    view=kart_olustur(
                        metin("Komut Bulunamadı", "Command Not Found"),
                        metin(
                            "`/{ad}` adında aktif bir komut bulunamadı. Tüm listeyi görmek için `/yardim` yazabilirsin.",
                            "No active command named `/{ad}` was found. Run `/help` to browse all commands.",
                            ad=hedef,
                        ),
                        renk=RENK_BILGI,
                    ),
                    gizli=True,
                )
                return

        gorunum = YardimMenu(
            self.bot,
            interaction.user.id,
            kayitlar,
            secili_kategori=secili.kategori if secili else "genel",
            secili_komut=secili,
        )
        await guvenli_yanit(interaction, view=gorunum, gizli=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Yardim(bot))
