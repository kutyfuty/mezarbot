"""
MezarBot v2 — Tek Mesajlık "Şimdi Çalıyor" Kartı (Components V2) ve Debounce Yöneticisi.

- Minimum 1.5 saniye güncelleme aralığı (429 hız sınırı fırtınasını önler).
- Kapak görseli (Section + Thumbnail), 2 buton satırı ve gerçek zamanlı DSP Filtre seçici.
- Etkileşimli sayfalı sıra görünümü (SiraSayfaGorunumu).
- Her etkileşim ilk satırda güvenli defer() çağırır (sıfır 10062 hatası).
- %100 profil dili izolasyonu (TR / EN).
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

import discord
import wavelink

from cogs.muzik.arama import parca_bilgisi_cikar
from database import db
from dil import metin
from utils.errors import hata_gonder
from utils.timeparse import zaman_damgasi_bicimle
from utils.ui_kit import RENK_MOR, guvenli_ertele, guvenli_yanit

if TYPE_CHECKING:
    from cogs.muzik.cog import MezarOynatici, MuzikCog

logger = logging.getLogger("MezarBot.Muzik.Panel")

DEBOUNCE_SN: float = 1.5
STICKY_DEBOUNCE_SN: float = 2.0

FILTRE_SIRASI: tuple[str, ...] = ("kapali", "bass", "nightcore", "slowed", "8d", "vokal")

_FILTRE_TAKMA_ADLAR: dict[str, str] = {
    "kapali": "kapali",
    "kapalı": "kapali",
    "off": "kapali",
    "none": "kapali",
    "normal": "kapali",
    "reset": "kapali",
    "sifirla": "kapali",
    "sıfırla": "kapali",
    "flat": "kapali",
    "bass": "bass",
    "bassboost": "bass",
    "bass-boost": "bass",
    "bas": "bass",
    "nightcore": "nightcore",
    "nc": "nightcore",
    "slowed": "slowed",
    "slow": "slowed",
    "reverb": "slowed",
    "slowed+reverb": "slowed",
    "yavas": "slowed",
    "yavaş": "slowed",
    "8d": "8d",
    "8d-audio": "8d",
    "rotation": "8d",
    "vokal": "vokal",
    "vocal": "vokal",
    "voice": "vokal",
}


def filtre_ad_coz(ad: str | None) -> str | None:
    """Kullanıcı girdisini standart DSP filtre anahtarına çevirir."""
    temiz = (ad or "").strip().lower()
    return _FILTRE_TAKMA_ADLAR.get(temiz)


def filtre_etiketi(ad: str | None) -> str:
    """DSP filtre anahtarının aktif profil dilindeki (TR/EN) kısa adını döndürür."""
    anahtar = filtre_ad_coz(ad) or "kapali"
    if anahtar == "bass":
        return "Bass Boost"
    if anahtar == "nightcore":
        return "Nightcore"
    if anahtar == "slowed":
        return "Slowed + Reverb"
    if anahtar == "8d":
        return "8D Audio"
    if anahtar == "vokal":
        return metin("Vokal", "Vocal")
    return metin("Kapalı", "Off")


def filtre_aciklamasi(ad: str) -> str:
    """DSP filtre anahtarının kısa açıklamasını döndürür."""
    if ad == "bass":
        return metin("Temiz alt-bass güçlendirme", "Clean sub-bass boost")
    if ad == "nightcore":
        return metin("Hızlı ve tiz tempo (1.18x)", "Faster & higher pitch (1.18x)")
    if ad == "slowed":
        return metin("Yavaş, yumuşak atmosfer (0.86x)", "Slowed mellow vibe (0.86x)")
    if ad == "8d":
        return metin("Dönen uzamsal ses efekti", "Rotating spatial audio")
    if ad == "vokal":
        return metin("Öne çıkarılmış vokal frekansları", "Mid-presence vocal clarity")
    return metin("Varsayılan düz ses", "Default flat sound")


def filtre_olustur(ad: str | None) -> wavelink.Filters | None:
    """Lavalink v4 / Wavelink 3.5.2 Filters nesnesi üretir ('kapali' -> None)."""
    anahtar = filtre_ad_coz(ad)
    if anahtar is None:
        raise ValueError(f"Bilinmeyen DSP filtresi: {ad!r}")
    if anahtar == "kapali":
        return None

    filtre = wavelink.Filters()
    if anahtar == "bass":
        filtre.volume = 0.90
        filtre.equalizer.set(
            bands=[
                {"band": 0, "gain": 0.22},
                {"band": 1, "gain": 0.18},
                {"band": 2, "gain": 0.12},
                {"band": 3, "gain": 0.05},
                {"band": 4, "gain": 0.0},
                {"band": 5, "gain": -0.02},
                {"band": 10, "gain": 0.02},
                {"band": 11, "gain": 0.03},
            ]
        )
    elif anahtar == "nightcore":
        filtre.volume = 0.96
        filtre.timescale.set(speed=1.18, pitch=1.20, rate=1.0)
    elif anahtar == "slowed":
        filtre.volume = 0.96
        filtre.timescale.set(speed=0.86, pitch=0.88, rate=1.0)
        filtre.low_pass.set(smoothing=18.0)
    elif anahtar == "8d":
        filtre.rotation.set(rotation_hz=0.18)
    elif anahtar == "vokal":
        filtre.volume = 0.95
        filtre.equalizer.set(
            bands=[
                {"band": 0, "gain": -0.06},
                {"band": 1, "gain": -0.05},
                {"band": 2, "gain": -0.03},
                {"band": 3, "gain": 0.02},
                {"band": 4, "gain": 0.08},
                {"band": 5, "gain": 0.12},
                {"band": 6, "gain": 0.14},
                {"band": 7, "gain": 0.12},
                {"band": 8, "gain": 0.08},
                {"band": 9, "gain": 0.04},
                {"band": 10, "gain": 0.02},
            ]
        )
    return filtre


def tekrar_etiketi(mod: wavelink.QueueMode) -> str:
    if mod == wavelink.QueueMode.loop:
        return metin("Parça", "Track")
    if mod == wavelink.QueueMode.loop_all:
        return metin("Sıra", "Queue")
    return metin("Kapalı", "Off")


def _ilerleme_cubugu(konum_ms: int, uzunluk_ms: int, canli: bool) -> str:
    if canli or uzunluk_ms <= 0:
        return metin("🔴 CANLI YAYIN", "🔴 LIVE STREAM")
    oran = max(0.0, min(1.0, konum_ms / uzunluk_ms))
    dolu = round(oran * 12)
    cubuk = "━" * dolu + "●" + "─" * max(0, 12 - dolu)
    simdi_str = zaman_damgasi_bicimle(konum_ms, milisaniye=True)
    toplam_str = zaman_damgasi_bicimle(uzunluk_ms, milisaniye=True)
    return f"`{simdi_str}` {cubuk} `{toplam_str}`"


def _gecerli_kapak_url(url: str) -> bool:
    temiz = (url or "").strip().lower()
    if not (temiz.startswith("https://") or temiz.startswith("http://")):
        return False
    return not any(h in temiz for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1"))


def _baslik_temiz(metin_str: str, sinir: int = 120) -> str:
    temiz = " ".join((metin_str or "").splitlines()).strip()
    if len(temiz) > sinir:
        temiz = temiz[: sinir - 1].rstrip() + "…"
    return temiz


def _guvenli_markdown_link(baslik: str, url: str) -> str:
    temiz_baslik = _baslik_temiz(baslik, 120) or metin("Bilinmeyen Parça", "Unknown Track")
    temiz_url = (url or "").strip()
    if temiz_url:
        kacisli = temiz_baslik.replace("[", "(").replace("]", ")")
        guvenli_url = temiz_url.replace("(", "%28").replace(")", "%29").replace(" ", "%20")
        return f"**[{kacisli}]({guvenli_url})**"
    return f"**{temiz_baslik}**"


def _isteyen_guvenli_getir(player: object, parca: wavelink.Playable) -> int | None:
    fonk = getattr(player, "isteyen_getir", None)
    if callable(fonk):
        return fonk(parca)
    return None


def _radyo_parcasi_mi(parca: wavelink.Playable) -> bool:
    ekstra = getattr(parca, "extras", None)
    if isinstance(ekstra, dict):
        return bool(ekstra.get("radyo_mu"))
    return bool(getattr(ekstra, "radyo_mu", False))


def _sure_okunur(toplam_ms: int) -> str:
    toplam_dk = max(0, int(toplam_ms) // 60_000)
    saat, dk = divmod(toplam_dk, 60)
    if saat > 0:
        return metin(f"{saat} sa {dk} dk", f"{saat}h {dk}m")
    return metin(f"{dk} dk", f"{dk}m")


def sozler_karti_olustur(baslik: str, sanatci: str, sozler: str) -> discord.ui.LayoutView:
    """LRCLIB şarkı sözleri için temiz ephemeral Components V2 kartı."""
    temiz_baslik = _baslik_temiz(baslik, 90) or metin("Bilinmeyen Parça", "Unknown Track")
    temiz_sanatci = _baslik_temiz(sanatci, 60)
    ust = f"### 🎤 {temiz_baslik}" + (f" — {temiz_sanatci}" if temiz_sanatci else "")
    govde = (sozler or "").strip()[:3600]
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(
        discord.ui.Container(
            discord.ui.TextDisplay(ust),
            discord.ui.Separator(visible=True),
            discord.ui.TextDisplay(govde or "-"),
            discord.ui.TextDisplay(f"-# {metin('Kaynak: LRCLIB', 'Source: LRCLIB')}"),
            accent_color=RENK_MOR,
        )
    )
    return view


def _donem_gun(donem: str) -> int | None:
    if donem == "7g":
        return 7
    if donem == "30g":
        return 30
    return None


def _donem_etiketi(donem: str) -> str:
    if donem == "7g":
        return metin("Son 7 Gün", "Last 7 Days")
    if donem == "30g":
        return metin("Son 30 Gün", "Last 30 Days")
    return metin("Tüm Zamanlar", "All Time")


class WrappedGorunumu(discord.ui.LayoutView):
    """Etkileşimli dönem seçicili Sunucu / Kişisel Müzik Özeti (Wrapped) kartı."""

    def __init__(
        self,
        sunucu_id: int,
        baslik_ad: str,
        ozet: dict[str, Any],
        *,
        donem: str = "30g",
        kullanici_id: int | None = None,
        zaman_asimi: float | None = 180.0,
    ) -> None:
        super().__init__(timeout=zaman_asimi)
        self.sunucu_id = sunucu_id
        self.baslik_ad = baslik_ad
        self.ozet = ozet
        self.donem = donem if donem in ("7g", "30g", "tum") else "30g"
        self.kullanici_id = kullanici_id
        self._olustur()

    def _olustur(self) -> None:
        self.clear_items()
        donem_yazi = _donem_etiketi(self.donem)
        kart_baslik = (
            metin(
                f"🎧 {self.baslik_ad} — Kişisel Müzik Özeti",
                f"🎧 {self.baslik_ad} — Personal Music Wrapped",
            )
            if self.kullanici_id
            else metin(
                f"🎧 {self.baslik_ad} — Müzik Özeti (Wrapped)",
                f"🎧 {self.baslik_ad} — Server Music Wrapped",
            )
        )
        toplam = int(self.ozet.get("toplam_calinma") or 0)
        toplam_ms = int(self.ozet.get("toplam_sure_ms") or 0)
        benzersiz = int(self.ozet.get("benzersiz_parca") or 0)
        oto = int(self.ozet.get("oto_calinma") or 0)

        ogeler: list[discord.ui.Item] = []
        if toplam == 0:
            ogeler.append(
                discord.ui.TextDisplay(
                    f"### {kart_baslik}\n"
                    f"**{donem_yazi}**\n\n"
                    + metin(
                        "Bu dönemde henüz kaydedilmiş müzik dinleme verisi yok. `/cal` ile birkaç parça çaldıktan sonra tekrar dene!",
                        "No listening history recorded for this period yet. Play some tracks with `/play` and check back!",
                    )
                )
            )
        else:
            ozet_satir = metin(
                "**Dönem:** {donem}  •  **Toplam Çalma:** `{toplam}`  •  **Süre:** `{sure}`  •  **Benzersiz Parça:** `{benzersiz}`",
                "**Period:** {donem}  •  **Plays:** `{toplam}`  •  **Listening Time:** `{sure}`  •  **Unique Tracks:** `{benzersiz}`",
                donem=donem_yazi,
                toplam=toplam,
                sure=_sure_okunur(toplam_ms),
                benzersiz=benzersiz,
            )
            parca_satirlari: list[str] = []
            for idx, p in enumerate(self.ozet.get("ust_parcalar") or (), start=1):
                link = _guvenli_markdown_link(str(p.get("baslik") or ""), str(p.get("url") or ""))
                parca_satirlari.append(f"`{idx}.` {link} — **{int(p.get('adet') or 0)}x**")

            sanatci_satirlari = [
                f"`{idx}.` **{_baslik_temiz(str(s.get('sanatci') or ''), 50)}** — {int(s.get('adet') or 0)}x"
                for idx, s in enumerate(self.ozet.get("ust_sanatcilar") or (), start=1)
            ]

            bloklar = [f"### {kart_baslik}\n{ozet_satir}"]
            if parca_satirlari:
                bloklar.append(
                    f"**{metin('En Çok Çalınan Parçalar', 'Top Tracks')}**\n"
                    + "\n".join(parca_satirlari)
                )
            if sanatci_satirlari:
                bloklar.append(
                    f"**{metin('En Çok Dinlenen Sanatçılar', 'Top Artists')}**\n"
                    + "\n".join(sanatci_satirlari)
                )
            djler = list(self.ozet.get("ust_djler") or ())
            if djler and not self.kullanici_id:
                dj_satirlari = [
                    f"`{idx}.` <@{int(d['kullanici_id'])}> — **{int(d.get('adet') or 0)}** "
                    + metin("istek", "plays")
                    + f" (`{_sure_okunur(int(d.get('toplam_ms') or 0))}`)"
                    for idx, d in enumerate(djler, start=1)
                ]
                bloklar.append(
                    f"**{metin('Sunucu DJ Sıralaması', 'Top Server DJs')}**\n"
                    + "\n".join(dj_satirlari)
                )
            ogeler.append(discord.ui.TextDisplay("\n\n".join(bloklar)[:3800]))

        ogeler.append(discord.ui.Separator(visible=True))
        btn_7g = discord.ui.Button(
            label=metin("Son 7 Gün", "Last 7 Days"),
            style=discord.ButtonStyle.primary if self.donem == "7g" else discord.ButtonStyle.secondary,
            custom_id=f"mz:wrapped:7g:{self.sunucu_id}",
        )
        btn_30g = discord.ui.Button(
            label=metin("Son 30 Gün", "Last 30 Days"),
            style=discord.ButtonStyle.primary if self.donem == "30g" else discord.ButtonStyle.secondary,
            custom_id=f"mz:wrapped:30g:{self.sunucu_id}",
        )
        btn_tum = discord.ui.Button(
            label=metin("Tüm Zamanlar", "All Time"),
            style=discord.ButtonStyle.primary if self.donem == "tum" else discord.ButtonStyle.secondary,
            custom_id=f"mz:wrapped:tum:{self.sunucu_id}",
        )
        btn_7g.callback = self._donem_7g_cb
        btn_30g.callback = self._donem_30g_cb
        btn_tum.callback = self._donem_tum_cb
        ogeler.append(discord.ui.ActionRow(btn_7g, btn_30g, btn_tum))

        alt = metin(
            "Otomatik çalma: {oto} parça  •  Son 90 gün saklanır",
            "Autoplay tracks: {oto}  •  90-day rolling history",
            oto=oto,
        )
        ogeler.append(discord.ui.TextDisplay(f"-# {alt}"))
        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))

    async def _donem_7g_cb(self, interaction: discord.Interaction) -> None:
        await self._donem_degistir(interaction, "7g")

    async def _donem_30g_cb(self, interaction: discord.Interaction) -> None:
        await self._donem_degistir(interaction, "30g")

    async def _donem_tum_cb(self, interaction: discord.Interaction) -> None:
        await self._donem_degistir(interaction, "tum")

    async def _donem_degistir(self, interaction: discord.Interaction, yeni_donem: str) -> None:
        self.donem = yeni_donem
        self.ozet = await db.muzik_ozet_getir(
            self.sunucu_id,
            gun=_donem_gun(yeni_donem),
            kullanici_id=self.kullanici_id,
        )
        self._olustur()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            pass


class SimdiCaliyorGorunumu(discord.ui.LayoutView):
    """Tek mesajlık etkileşimli müzik kontrol kartı (Components V2 + Kapak + DSP Select)."""

    def __init__(self, cog: MuzikCog, player: MezarOynatici) -> None:
        super().__init__(timeout=None)
        self.cog = cog
        self.sunucu_id = player.guild.id if player.guild else 0
        self._filtre_select: discord.ui.Select | None = None
        self._olustur(player)

    def _olustur(self, player: MezarOynatici) -> None:
        parca = player.current
        if parca is None:
            baslik = metin("Müzik Çalar Hazır", "Music Player Ready")
            govde = metin(
                "Yeni bir parça başlatmak için `/cal`, 24/7 radyo için `/radyo` komutunu kullanabilirsin.",
                "Use `/play` to queue a track or `/radio` for 24/7 live radio.",
            )
            kapsayici = discord.ui.Container(
                discord.ui.TextDisplay(f"### {baslik}\n{govde}"),
                accent_color=RENK_MOR,
            )
            self.add_item(kapsayici)
            return

        bilgi = parca_bilgisi_cikar(parca)
        durum_metni = (
            metin("Duraklatıldı", "Paused")
            if getattr(player, "paused", False)
            else metin("Şimdi Çalıyor", "Now Playing")
        )
        parca_satiri = _guvenli_markdown_link(bilgi.baslik, bilgi.url)
        sanatci = _baslik_temiz(bilgi.sanatci, 80) or metin("Bilinmeyen Sanatçı", "Unknown Artist")
        isteyen_id = _isteyen_guvenli_getir(player, parca)
        isteyen = f"<@{isteyen_id}>" if isteyen_id else metin("Otomatik", "Auto")
        konum_ms = max(0, int(getattr(player, "position", 0) or 0))
        ilerleme = _ilerleme_cubugu(konum_ms, bilgi.sure_ms, bilgi.canli_mi)

        sira_sayisi = len(player.queue)
        tekrar = tekrar_etiketi(player.queue.mode)
        ses = int(getattr(player, "volume", 100) or 100)
        aktif_filtre = filtre_ad_coz(getattr(player, "aktif_filtre", "kapali")) or "kapali"
        filtre_yazi = filtre_etiketi(aktif_filtre)
        mod_724 = bool(getattr(player, "mod_724", False))
        radyo_mu = _radyo_parcasi_mi(parca)

        ana_metin = (
            f"### {durum_metni}\n"
            f"{parca_satiri}\n"
            f"{metin('Sanatçı', 'Artist')}: **{sanatci}**  •  "
            f"{metin('İsteyen', 'Requested by')}: {isteyen}\n"
            f"{ilerleme}"
        )

        siradaki_satir = ""
        if sira_sayisi > 0:
            sonraki_bilgi = parca_bilgisi_cikar(player.queue[0])
            siradaki_satir = metin(
                "Sıradaki: **{baslik}** (+{adet} parça)",
                "Up next: **{baslik}** (+{adet} in queue)",
                baslik=_baslik_temiz(sonraki_bilgi.baslik, 60),
                adet=sira_sayisi,
            )

        oto_acik = bool(getattr(player, "oto_calma", False))
        oto_metni = metin("Açık", "On") if oto_acik else metin("Kapalı", "Off")
        alt_satir = metin(
            "Ses: %{ses}  •  Tekrar: {tekrar}  •  Oto: {oto}  •  Filtre: {filtre}  •  Sıra: {sira}",
            "Volume: {ses}%  •  Loop: {tekrar}  •  Auto: {oto}  •  Filter: {filtre}  •  Queue: {sira}",
            ses=ses,
            tekrar=tekrar,
            oto=oto_metni,
            filtre=filtre_yazi,
            sira=sira_sayisi,
        )
        if mod_724:
            alt_satir += metin("  •  7/24: Açık", "  •  24/7: On")

        # Üst bölüm: kapak görseli varsa Section + Thumbnail, yoksa düz metin
        ust_oge: discord.ui.Item = discord.ui.TextDisplay(ana_metin[:3800])
        if _gecerli_kapak_url(bilgi.kapak_url) and hasattr(discord.ui, "Section") and hasattr(discord.ui, "Thumbnail"):
            try:
                ust_oge = discord.ui.Section(
                    discord.ui.TextDisplay(ana_metin[:3800]),
                    accessory=discord.ui.Thumbnail(
                        bilgi.kapak_url,
                        description=_baslik_temiz(bilgi.baslik, 100),
                    ),
                )
            except (TypeError, ValueError, AttributeError) as hata:
                logger.debug("Kapak Thumbnail oluşturulamadı, metin moduna düşüldü: %s", hata)
                ust_oge = discord.ui.TextDisplay(ana_metin[:3800])

        # Satır 1: Önceki, Duraklat/Devam, Atla, Durdur
        btn_onceki = discord.ui.Button(
            label=metin("Önceki", "Previous"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:onceki:{self.sunucu_id}",
            disabled=not bool(getattr(player, "onceki_parcalar", ())),
        )
        btn_onceki.callback = self._onceki_cb

        duraklatildi = bool(getattr(player, "paused", False))
        btn_duraklat = discord.ui.Button(
            label=(
                metin("Devam Et", "Resume")
                if duraklatildi
                else metin("Duraklat", "Pause")
            ),
            style=(
                discord.ButtonStyle.success
                if duraklatildi
                else discord.ButtonStyle.primary
            ),
            custom_id=f"mz:duraklat:{self.sunucu_id}",
        )
        btn_duraklat.callback = self._duraklat_cb

        oy_sayisi = len(getattr(player, "_atlama_oylari", ()) or ())
        gereken_oy = int(getattr(player, "_gereken_atlama_oyu", 0) or 0)
        atla_etiket = (
            f"{metin('Atla', 'Skip')} ({oy_sayisi}/{gereken_oy})"
            if oy_sayisi > 0 and gereken_oy > 1
            else metin("Atla", "Skip")
        )
        btn_atla = discord.ui.Button(
            label=atla_etiket,
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:atla:{self.sunucu_id}",
        )
        btn_atla.callback = self._atla_cb

        btn_durdur = discord.ui.Button(
            label=metin("Durdur", "Stop"),
            style=discord.ButtonStyle.danger,
            custom_id=f"mz:durdur:{self.sunucu_id}",
        )
        btn_durdur.callback = self._durdur_cb

        # Satır 2: Tekrar, Karıştır, Oto Çalma, Sıra (N)
        btn_tekrar = discord.ui.Button(
            label=f"{metin('Tekrar', 'Loop')}: {tekrar}",
            style=(
                discord.ButtonStyle.success
                if player.queue.mode != wavelink.QueueMode.normal
                else discord.ButtonStyle.secondary
            ),
            custom_id=f"mz:tekrar:{self.sunucu_id}",
        )
        btn_tekrar.callback = self._tekrar_cb

        btn_karistir = discord.ui.Button(
            label=metin("Karıştır", "Shuffle"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:karistir:{self.sunucu_id}",
            disabled=sira_sayisi < 2,
        )
        btn_karistir.callback = self._karistir_cb

        btn_oto = discord.ui.Button(
            label=f"{metin('Oto Çalma', 'Autoplay')}: {oto_metni}",
            style=(
                discord.ButtonStyle.success
                if oto_acik
                else discord.ButtonStyle.secondary
            ),
            custom_id=f"mz:oto:{self.sunucu_id}",
        )
        btn_oto.callback = self._oto_cb

        btn_sira = discord.ui.Button(
            label=f"{metin('Sıra', 'Queue')} ({sira_sayisi})",
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:sira:{self.sunucu_id}",
        )
        btn_sira.callback = self._sira_cb

        # Satır 3: Ephemeral Favori ve Şarkı Sözleri
        btn_favori = discord.ui.Button(
            label=metin("♥ Favori", "♥ Favorite"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:favori:{self.sunucu_id}",
            disabled=radyo_mu,
        )
        btn_favori.callback = self._favori_cb

        btn_sozler = discord.ui.Button(
            label=metin("Şarkı Sözleri", "Lyrics"),
            style=discord.ButtonStyle.secondary,
            custom_id=f"mz:sozler:{self.sunucu_id}",
            disabled=bool(bilgi.canli_mi),
        )
        btn_sozler.callback = self._sozler_cb

        # Satır 4: Gerçek zamanlı DSP Ses Efekti / Filtre seçici
        filtre_secenekleri = [
            discord.SelectOption(
                label=filtre_etiketi(kod),
                value=kod,
                description=filtre_aciklamasi(kod)[:100],
                default=(kod == aktif_filtre),
            )
            for kod in FILTRE_SIRASI
        ]
        sel_filtre = discord.ui.Select(
            custom_id=f"mz:filtre:{self.sunucu_id}",
            placeholder=metin(
                f"Ses Efekti: {filtre_yazi}",
                f"Audio Filter: {filtre_yazi}",
            )[:150],
            min_values=1,
            max_values=1,
            options=filtre_secenekleri,
        )
        sel_filtre.callback = self._filtre_cb
        self._filtre_select = sel_filtre

        ogeler: list[discord.ui.Item] = [ust_oge]
        if siradaki_satir:
            ogeler.append(discord.ui.TextDisplay(f"-# {siradaki_satir}"))
        ogeler.append(discord.ui.Separator(visible=True))
        ogeler.append(discord.ui.ActionRow(btn_onceki, btn_duraklat, btn_atla, btn_durdur))
        ogeler.append(discord.ui.ActionRow(btn_tekrar, btn_karistir, btn_oto, btn_sira))
        ogeler.append(discord.ui.ActionRow(btn_favori, btn_sozler))
        ogeler.append(discord.ui.ActionRow(sel_filtre))
        ogeler.append(discord.ui.TextDisplay(f"-# {alt_satir}"))

        self.add_item(discord.ui.Container(*ogeler, accent_color=RENK_MOR))

    async def _kontrol_ve_oynatici(
        self, interaction: discord.Interaction, *, dj_gerekli: bool = True
    ) -> MezarOynatici | None:
        return await self.cog.etkilesim_oynatici_kontrol(interaction, dj_gerekli=dj_gerekli)

    async def _onceki_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        if not player.onceki_parcalar:
            await hata_gonder(
                interaction,
                "bulunamadi",
                oge=metin("önceki parça", "previous track"),
            )
            return
        onceki = player.onceki_parcalar.pop()
        if player.current is not None:
            player.queue.put_at(0, player.current)
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        isteyen = player.isteyen_getir(onceki)
        hazir_onceki = await self.cog.parca_hazirla(onceki, player=player, isteyen_id=isteyen)
        await player.play(hazir_onceki, replace=True)
        self.cog.siradakini_on_hazirla(player)
        self.cog.panel_guncelle_planla(player)

    async def _duraklat_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None or player.current is None:
            return
        await player.pause(not player.paused)
        self.cog.panel_guncelle_planla(player)

    async def _atla_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=False)
        if player is None or player.current is None:
            return
        await self.cog.etkilesim_atla_isle(interaction, player)

    async def _favori_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True, dusunuyor=False)
        await self.cog.etkilesim_favori_ekle(interaction)

    async def _sozler_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True, dusunuyor=True)
        await self.cog.etkilesim_sozleri_goster(interaction)

    async def _durdur_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = False
        player._oto_capa_parca = None
        player.aktif_filtre = "kapali"
        if hasattr(player, "liste_yukleme_iptal"):
            player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.autoplay = wavelink.AutoPlayMode.partial
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        if player.guild and hasattr(self.cog, "oturum_sil"):
            await self.cog.oturum_sil(player.guild.id)
        try:
            await player.set_filters(wavelink.Filters())
        except (wavelink.WavelinkException, Exception):  # noqa: BLE001
            pass
        await player.stop(force=True)
        self.cog.bosta_ayrilma_planla(player)
        self.cog.panel_guncelle_planla(player)

    async def _tekrar_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        dongu = {
            wavelink.QueueMode.normal: wavelink.QueueMode.loop,
            wavelink.QueueMode.loop: wavelink.QueueMode.loop_all,
            wavelink.QueueMode.loop_all: wavelink.QueueMode.normal,
        }
        player.queue.mode = dongu.get(player.queue.mode, wavelink.QueueMode.normal)
        self.cog.panel_guncelle_planla(player)

    async def _karistir_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        if len(player.queue) >= 2:
            player.queue.shuffle()
            player.on_hazir_oto_temizle()
            self.cog.siradakini_on_hazirla(player)
        self.cog.panel_guncelle_planla(player)

    async def _oto_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = not bool(getattr(player, "oto_calma", False))
        player.autoplay = wavelink.AutoPlayMode.partial
        if player.oto_calma:
            self.cog.siradakini_on_hazirla(player)
        else:
            player.on_hazir_oto_temizle()
        self.cog.panel_guncelle_planla(player)

    async def _filtre_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, dusunuyor=False)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=True)
        if player is None:
            return
        secim = "kapali"
        if self._filtre_select is not None and self._filtre_select.values:
            secim = self._filtre_select.values[0]
        elif interaction.data and isinstance(interaction.data.get("values"), list):
            degerler = interaction.data["values"]
            if degerler:
                secim = str(degerler[0])
        try:
            await self.cog.filtre_uygula(player, secim)
        except (ValueError, wavelink.WavelinkException) as hata:
            logger.warning("Panel DSP filtresi uygulanamadı (%s): %s", secim, hata)
            return
        self.cog.panel_guncelle_planla(player)

    async def _sira_cb(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True, dusunuyor=True)
        player = await self._kontrol_ve_oynatici(interaction, dj_gerekli=False)
        if player is None:
            return
        gorunum = sira_karti_olustur(player)
        await guvenli_yanit(interaction, view=gorunum, gizli=True)


class SiraSayfaGorunumu(discord.ui.LayoutView):
    """Çalma sırasının etkileşimli ◀ / ▶ sayfalı Components V2 görünümü."""

    def __init__(
        self,
        player: MezarOynatici,
        *,
        sayfa: int = 1,
        sayfa_boyutu: int = 10,
        zaman_asimi: float | None = 180.0,
    ) -> None:
        super().__init__(timeout=zaman_asimi)
        self.player = player
        self.sayfa_boyutu = max(1, sayfa_boyutu)
        self.sayfa = max(1, sayfa)
        self.sunucu_id = player.guild.id if getattr(player, "guild", None) else 0
        self._olustur()

    def _olustur(self) -> None:
        self.clear_items()
        mevcut = getattr(self.player, "current", None)
        parcalar = list(self.player.queue)
        toplam = len(parcalar)
        toplam_sayfa = max(1, (toplam + self.sayfa_boyutu - 1) // self.sayfa_boyutu)
        self.sayfa = max(1, min(self.sayfa, toplam_sayfa))

        satirlar: list[str] = []
        toplam_ms = 0
        if mevcut is not None:
            b_mevcut = parca_bilgisi_cikar(mevcut)
            sure = zaman_damgasi_bicimle(b_mevcut.sure_ms, milisaniye=True, canli=b_mevcut.canli_mi)
            satirlar.append(
                f"**{metin('Şimdi', 'Now')}:** {_baslik_temiz(b_mevcut.baslik, 70)} `{sure}`"
            )
            if not b_mevcut.canli_mi:
                konum = max(0, int(getattr(self.player, "position", 0) or 0))
                toplam_ms += max(0, b_mevcut.sure_ms - konum)

        if toplam == 0:
            satirlar.append(
                metin("Sırada bekleyen başka parça yok.", "No upcoming tracks in the queue.")
            )
        else:
            bas = (self.sayfa - 1) * self.sayfa_boyutu
            bitis = bas + self.sayfa_boyutu
            for indeks, parca in enumerate(parcalar[bas:bitis], start=bas + 1):
                bilgi = parca_bilgisi_cikar(parca)
                sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
                satirlar.append(f"`{indeks}.` {_baslik_temiz(bilgi.baslik, 65)} `{sure}`")
            if toplam_sayfa == 1 and toplam > bitis:
                satirlar.append(
                    metin(
                        "...ve {kalan} parça daha.",
                        "...and {kalan} more tracks.",
                        kalan=toplam - bitis,
                    )
                )

        for parca in parcalar:
            bilgi = parca_bilgisi_cikar(parca)
            if not bilgi.canli_mi:
                toplam_ms += bilgi.sure_ms

        sayfa_bilgi = (
            metin(
                "Sayfa {s}/{t}  •  ",
                "Page {s}/{t}  •  ",
                s=self.sayfa,
                t=toplam_sayfa,
            )
            if toplam_sayfa > 1
            else ""
        )
        alt = sayfa_bilgi + metin(
            "Toplam: {adet} sıradaki parça  •  Tahmini süre: {sure}  •  Tekrar: {tekrar}",
            "Total: {adet} queued tracks  •  Est. duration: {sure}  •  Loop: {tekrar}",
            adet=toplam,
            sure=zaman_damgasi_bicimle(toplam_ms, milisaniye=True),
            tekrar=tekrar_etiketi(self.player.queue.mode),
        )

        icerikler: list[discord.ui.Item] = [
            discord.ui.TextDisplay(f"### {metin('Çalma Sırası', 'Music Queue')}\n" + "\n".join(satirlar)[:3600])
        ]
        if toplam_sayfa > 1:
            btn_onceki = discord.ui.Button(
                label=metin("◀ Önceki", "◀ Prev"),
                style=discord.ButtonStyle.secondary,
                custom_id=f"mz:sira_prev:{self.sunucu_id}",
                disabled=(self.sayfa <= 1),
            )
            btn_onceki.callback = self._onceki_sayfa

            btn_durum = discord.ui.Button(
                label=f"{self.sayfa}/{toplam_sayfa}",
                style=discord.ButtonStyle.secondary,
                custom_id=f"mz:sira_page:{self.sunucu_id}",
                disabled=True,
            )

            btn_sonraki = discord.ui.Button(
                label=metin("Sonraki ▶", "Next ▶"),
                style=discord.ButtonStyle.secondary,
                custom_id=f"mz:sira_next:{self.sunucu_id}",
                disabled=(self.sayfa >= toplam_sayfa),
            )
            btn_sonraki.callback = self._sonraki_sayfa

            icerikler.append(discord.ui.Separator(visible=True))
            icerikler.append(discord.ui.ActionRow(btn_onceki, btn_durum, btn_sonraki))

        icerikler.append(discord.ui.TextDisplay(f"-# {alt[:500]}"))
        self.add_item(discord.ui.Container(*icerikler, accent_color=RENK_MOR))

    async def _onceki_sayfa(self, interaction: discord.Interaction) -> None:
        self.sayfa = max(1, self.sayfa - 1)
        self._olustur()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            pass

    async def _sonraki_sayfa(self, interaction: discord.Interaction) -> None:
        self.sayfa += 1
        self._olustur()
        try:
            await interaction.response.edit_message(view=self)
        except discord.HTTPException:
            pass


def sira_karti_olustur(
    player: MezarOynatici, *, sayfa: int = 1, sayfa_boyutu: int = 10
) -> discord.ui.LayoutView:
    """Sıradaki parçaların düzenli (10+ parçada sayfalı) Components V2 görünümünü üretir."""
    return SiraSayfaGorunumu(player, sayfa=sayfa, sayfa_boyutu=sayfa_boyutu)


def _muzik_paneli_mesaji_mi(mesaj: object, bot_id: int) -> bool:
    """Mesajın bu botun gönderdiği bir Components V2 müzik kontrol kartı olup olmadığını kontrol eder."""
    yazar = getattr(mesaj, "author", None)
    if getattr(yazar, "id", None) != bot_id:
        return False
    bilesenler = getattr(mesaj, "components", None) or ()
    if not bilesenler:
        return False

    def _incele(ogeler: Sequence[object]) -> bool:
        for oge in ogeler:
            cid = str(getattr(oge, "custom_id", "") or "")
            if cid.startswith("mz:"):
                return True
            icerik = str(getattr(oge, "content", "") or "")
            if icerik and any(
                baslik in icerik
                for baslik in (
                    "### Şimdi Çalıyor",
                    "### Now Playing",
                    "### Duraklatıldı",
                    "### Paused",
                    "### Müzik Çalar Hazır",
                    "### Music Player Ready",
                )
            ):
                return True
            alt = getattr(oge, "children", None) or getattr(oge, "components", None) or ()
            if alt and _incele(alt):
                return True
            aksesuar = getattr(oge, "accessory", None)
            if aksesuar is not None and _incele((aksesuar,)):
                return True
        return False

    return _incele(bilesenler)


class PanelYoneticisi:
    """Sunucu başına tek mesajlık paneli kilit + debounce + en-alta-sabitleme + öksüz kart süpürme ile günceller."""

    def __init__(self, cog: MuzikCog) -> None:
        self.cog = cog
        self._gorevler: dict[int, asyncio.Task[None]] = {}
        self._kilitler: dict[int, asyncio.Lock] = {}
        self._son_duzenleme: dict[int, float] = {}
        self._yeni_istek: dict[int, bool] = {}
        self._en_erken: dict[int, float] = {}
        self._son_panel: dict[int, tuple[int, int]] = {}
        self._supurulen_kanallar: set[int] = set()

    async def _mesaj_sil_guvenli(self, kanal_id: int, mesaj_id: int) -> None:
        if not kanal_id or not mesaj_id:
            return
        kanal = self.cog.bot.get_channel(kanal_id)
        if isinstance(kanal, (discord.TextChannel, discord.Thread, discord.VoiceChannel)) or hasattr(
            kanal, "get_partial_message"
        ):
            try:
                await kanal.get_partial_message(mesaj_id).delete()
            except discord.HTTPException:
                pass

    async def _eski_paneli_sil(self, player: MezarOynatici | None, sunucu_id: int = 0) -> None:
        """Önceki panel mesajını hem player üzerinden hem sunucu hafızasından güvenle siler."""
        sid = sunucu_id or (player.guild.id if (player is not None and player.guild) else 0)
        silinecekler: set[tuple[int, int]] = set()

        if player is not None:
            eski_mesaj_id = player.panel_mesaj_id
            eski_kanal_id = getattr(player, "panel_kanal_id", None) or player.metin_kanal_id
            player.panel_mesaj_id = None
            if hasattr(player, "panel_kanal_id"):
                player.panel_kanal_id = None
            if eski_mesaj_id and eski_kanal_id:
                silinecekler.add((int(eski_kanal_id), int(eski_mesaj_id)))

        kayitli = self._son_panel.pop(sid, None) if sid else None
        if kayitli is not None and kayitli[0] and kayitli[1]:
            silinecekler.add((int(kayitli[0]), int(kayitli[1])))

        for kanal_id, mesaj_id in silinecekler:
            await self._mesaj_sil_guvenli(kanal_id, mesaj_id)

    async def _kanal_eski_panelleri_supur(
        self, kanal: object, *, haric_mesaj_id: int | None = None
    ) -> int:
        """Restart/kopma sonrası kanalda kalmış öksüz müzik kartlarını temizler."""
        bot_user = getattr(self.cog.bot, "user", None)
        bot_id = getattr(bot_user, "id", None)
        if not bot_id or not hasattr(kanal, "history"):
            return 0
        silinen = 0
        try:
            async for mesaj in kanal.history(limit=15):
                if haric_mesaj_id is not None and getattr(mesaj, "id", None) == haric_mesaj_id:
                    continue
                if _muzik_paneli_mesaji_mi(mesaj, int(bot_id)):
                    try:
                        await mesaj.delete()
                        silinen += 1
                    except discord.HTTPException:
                        pass
        except (discord.HTTPException, TypeError, AttributeError):
            pass
        return silinen

    def planla(
        self,
        player: MezarOynatici,
        *,
        yeni_gonder: bool = False,
        bekle_sn: float = 0.0,
    ) -> None:
        if not player.guild:
            return
        sid = player.guild.id
        if yeni_gonder:
            self._yeni_istek[sid] = True
        if bekle_sn > 0.0:
            hedef = time.monotonic() + bekle_sn
            if hedef > self._en_erken.get(sid, 0.0):
                self._en_erken[sid] = hedef
        mevcut = self._gorevler.get(sid)
        if mevcut is not None and not mevcut.done():
            return
        self._gorevler[sid] = asyncio.create_task(
            self._guncelle_debounced(player),
            name=f"muzik-panel-{sid}",
        )

    async def simdi_yenile(
        self, player: MezarOynatici, kanal_id: int | None = None
    ) -> discord.Message | None:
        """Eski kartı (farklı kanalda veya önceki oturumda olsa bile) siler ve yeni kartı en alta gönderir."""
        if not player.guild:
            return None
        sid = player.guild.id
        bekleyen = self._gorevler.pop(sid, None)
        if bekleyen is not None and not bekleyen.done():
            bekleyen.cancel()
        self._yeni_istek.pop(sid, None)
        self._en_erken.pop(sid, None)

        kilit = self._kilitler.setdefault(sid, asyncio.Lock())
        async with kilit:
            eski_biliniyor = bool(player.panel_mesaj_id or self._son_panel.get(sid))
            await self._eski_paneli_sil(player, sunucu_id=sid)

            if kanal_id:
                player.metin_kanal_id = kanal_id

            kanal = self.cog.bot.get_channel(player.metin_kanal_id or 0)
            if not isinstance(kanal, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                return None

            if (not eski_biliniyor) or (kanal.id not in self._supurulen_kanallar):
                await self._kanal_eski_panelleri_supur(kanal)
                self._supurulen_kanallar.add(kanal.id)

            gorunum = SimdiCaliyorGorunumu(self.cog, player)
            self._son_duzenleme[sid] = time.monotonic()
            try:
                yeni_mesaj = await kanal.send(view=gorunum)
                player.panel_mesaj_id = yeni_mesaj.id
                if hasattr(player, "panel_kanal_id"):
                    player.panel_kanal_id = kanal.id
                self._son_panel[sid] = (kanal.id, yeni_mesaj.id)
                return yeni_mesaj
            except discord.HTTPException as hata:
                logger.debug("Panel mesajı yenilenemedi (%d): %s", sid, hata)
                return None

    async def _guncelle_debounced(self, player: MezarOynatici) -> None:
        if not player.guild:
            return
        sid = player.guild.id
        kilit = self._kilitler.setdefault(sid, asyncio.Lock())
        async with kilit:
            while True:
                for _ in range(2):
                    simdi = time.monotonic()
                    kalan_debounce = max(0.0, DEBOUNCE_SN - (simdi - self._son_duzenleme.get(sid, 0.0)))
                    kalan_bekle = max(0.0, self._en_erken.get(sid, 0.0) - simdi)
                    uyku = max(kalan_debounce, kalan_bekle)
                    if uyku <= 0.0:
                        break
                    await asyncio.sleep(uyku)

                yeni_gonder = self._yeni_istek.pop(sid, False)
                self._en_erken.pop(sid, None)

                if not player.connected and player.current is None:
                    if player.panel_mesaj_id or sid in self._son_panel:
                        await self._eski_paneli_sil(player, sunucu_id=sid)
                    return

                kanal = self.cog.bot.get_channel(player.metin_kanal_id or 0)
                if not isinstance(kanal, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
                    return

                # Yeni oluşturulan oynatıcıda eski oturumun panel kaydı varsa devral.
                if player.panel_mesaj_id is None and sid in self._son_panel:
                    kayitli_kanal_id, kayitli_mesaj_id = self._son_panel[sid]
                    player.panel_mesaj_id = kayitli_mesaj_id
                    if hasattr(player, "panel_kanal_id"):
                        player.panel_kanal_id = kayitli_kanal_id

                mevcut_panel_kanal_id = getattr(player, "panel_kanal_id", None)
                son_mesaj_id = getattr(kanal, "last_message_id", None)
                kanal_degisti = mevcut_panel_kanal_id is not None and mevcut_panel_kanal_id != kanal.id
                en_altta_degil = (
                    player.panel_mesaj_id is not None
                    and (
                        kanal_degisti
                        or (son_mesaj_id is not None and son_mesaj_id != player.panel_mesaj_id)
                    )
                )
                alta_tasi = yeni_gonder or (en_altta_degil and player.current is not None)

                gorunum = SimdiCaliyorGorunumu(self.cog, player)
                self._son_duzenleme[sid] = time.monotonic()

                if player.panel_mesaj_id and not alta_tasi:
                    try:
                        mesaj = kanal.get_partial_message(player.panel_mesaj_id)
                        await mesaj.edit(view=gorunum)
                        self._son_panel[sid] = (kanal.id, player.panel_mesaj_id)
                    except discord.NotFound:
                        player.panel_mesaj_id = None
                        if hasattr(player, "panel_kanal_id"):
                            player.panel_kanal_id = None
                        self._son_panel.pop(sid, None)
                    except discord.HTTPException as hata:
                        logger.debug("Panel düzenlenemedi (%d): %s", sid, hata)
                        return
                    else:
                        if self._yeni_istek.get(sid):
                            continue
                        return

                eski_biliniyor = bool(player.panel_mesaj_id or self._son_panel.get(sid))
                if eski_biliniyor:
                    await self._eski_paneli_sil(player, sunucu_id=sid)

                if (not eski_biliniyor) or (kanal.id not in self._supurulen_kanallar):
                    await self._kanal_eski_panelleri_supur(kanal)
                    self._supurulen_kanallar.add(kanal.id)

                try:
                    yeni_mesaj = await kanal.send(view=gorunum)
                    player.panel_mesaj_id = yeni_mesaj.id
                    if hasattr(player, "panel_kanal_id"):
                        player.panel_kanal_id = kanal.id
                    self._son_panel[sid] = (kanal.id, yeni_mesaj.id)
                except discord.HTTPException as hata:
                    logger.debug("Panel mesajı gönderilemedi (%d): %s", sid, hata)
                    return

                if not self._yeni_istek.get(sid):
                    return

    async def sil_sunucu_paneli(
        self, sunucu_id: int, player: MezarOynatici | None = None
    ) -> None:
        """Sunucuya ait aktif veya önceki oturumdan kalma paneli kilit altında siler."""
        if not sunucu_id:
            return
        self.temizle(sunucu_id)
        kilit = self._kilitler.setdefault(sunucu_id, asyncio.Lock())
        async with kilit:
            await self._eski_paneli_sil(player, sunucu_id=sunucu_id)

    async def sil_ve_temizle(self, player: MezarOynatici) -> None:
        if not player.guild:
            return
        await self.sil_sunucu_paneli(player.guild.id, player)

    def temizle(self, sunucu_id: int) -> None:
        gorev = self._gorevler.pop(sunucu_id, None)
        if gorev is not None and not gorev.done():
            gorev.cancel()
        self._en_erken.pop(sunucu_id, None)
        self._yeni_istek.pop(sunucu_id, None)
        self._son_duzenleme.pop(sunucu_id, None)
