"""
MezarBot v2 — Wavelink 3.5.2 + Lavalink v4.3.0 Müzik Motoru.

Özellikler:
- Lavalink v4.3.0 yerel bağlantısı (http://127.0.0.1:2333, DAVE E2EE destekli).
- Çerezsiz yerel RAM / 1.2 GB Disk Opus Kasası vekili (0.09 ms önbellek isabeti).
- Anti-remix stüdyo orijinal parça puanlaması, Spotify köprüsü ve 18+ oEmbed yedeği.
- Proaktif ön-ısıtma (sıradaki 2 parça ve otomatik çalma adayı < 0.2s geçiş).
- Sıfır-YouTube 24/7 canlı radyo istasyonları (/radyo | /radio).
- Gerçek zamanlı Lavalink DSP ses filtreleri (/filtre | /filter + kart menüsü).
- HTTP-206 anında ileri/geri sarma (/sar | /seek) ve güçlü sıra yönetimi.
- Debounced canlı slash Autocomplete ve tek mesajlık Components V2 kart.
- %100 katı profil dili izolasyonu (mezarbot=TR / member=EN) ve tam DJ yetki paritesi.
"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
import os
import re
import time
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import discord
import wavelink
from discord import app_commands
from discord.ext import commands

from cogs.muzik.arama import (
    OtomatikTamamlamaOnbellek,
    baslik_anahtari,
    benzer_parca_oner,
    en_iyi_parca_sec,
    hedef_parca_sec,
    isrc_veya_studyo_ara,
    muzik_disi_mi,
    parca_ara,
    parca_bilgisi_cikar,
    sorgu_temizle,
    url_mi,
    url_temizle,
    youtube_oembed_coz,
)
from cogs.muzik.deezer import (
    DeezerParca,
    deezer_link_yukle,
    deezer_oturumu_kapat,
    deezer_url_mi,
)
from cogs.muzik.panel import (
    FILTRE_SIRASI,
    PanelYoneticisi,
    WrappedGorunumu,
    _donem_gun,
    filtre_ad_coz,
    filtre_etiketi,
    filtre_olustur,
    sira_karti_olustur,
    sozler_karti_olustur,
    tekrar_etiketi,
)
from cogs.muzik.sozler import sozleri_getir
from cogs.muzik.yt_akisi import (
    YerelYtAkisSunucusu,
    guvenli_genel_url_mi,
    youtube_video_id_cikar,
)
from database import db
from dil import aciklama, komut_adi, metin, secenek_adi
from utils.errors import hata_gonder, hata_gorunumu
from utils.timeparse import zaman_damgasi_bicimle
from utils.ui_kit import (
    basari_karti,
    bilgi_karti,
    guvenli_ertele,
    guvenli_yanit,
    uyari_karti,
)
from yapilandirma import LAVALINK_URI, MEMBER_PROFILI, lavalink_parolasi_oku

logger = logging.getLogger("MezarBot.Muzik")

BOS_AYRILMA_SURESI_SN: int = 180
AZAMI_GECMIS: int = 50
AZAMI_ISTEYEN_KAYDI: int = 200
AZAMI_YEDEK_DENEME: int = 3
ON_ISITMA_ADEDI: int = 2
SES_BAGLANTI_ZAMAN_ASIMI_SN: float = 15.0
LAVALINK_GOZCU_ARALIK_SN: float = 30.0
LAVALINK_HAZIR_BEKLEME_SN: float = 5.0
OTOMATIK_TAMAMLAMA_DIS_SINIR_SN: float = 2.2
OTURUM_KAYIT_ARALIK_SN: float = 15.0
OTURUM_AZAMI_YAS_SN: float = 600.0
OTURUM_AZAMI_SIRA: int = 40
DM_UYARI_SOGUMA_SN: float = 900.0
ARDISIK_AKIS_HATA_ESIGI: int = 3

_SAR_GORELI_RE = re.compile(
    r"^([+-])\s*(?:(\d+):(\d{2})|(\d+)\s*(sn|s|sec|saniye|dk|m|min|dakika)?)$",
    re.IGNORECASE,
)
_SAR_SAAT_RE = re.compile(r"^(\d+):(\d{2})(?::(\d{2}))?$")
_SAR_SN_RE = re.compile(r"^(\d+)\s*(sn|s|sec|saniye)?$", re.IGNORECASE)

# Lavalink /v4/loadtracks ile uyumlu 24/7 doğrudan HTTP radyo istasyonları (320kbps öncelikli + 128k yedek, sıfır YouTube).
RADYO_ISTASYONLARI: dict[str, dict[str, object]] = {
    "lofi": {
        "ad": "Chillhop & Lo-Fi Radio",
        "sanatci": "FluxFM 24/7",
        "etiket_tr": "Lo-Fi / Chillhop",
        "etiket_en": "Lo-Fi / Chillhop",
        "urller": (
            "https://streams.fluxfm.de/Chillhop/mp3-320/streams.fluxfm.de/",
            "https://streams.fluxfm.de/Chillhop/mp3-128/streams.fluxfm.de/",
            "https://play.streamafrica.net/lofiradio",
        ),
    },
    "synthwave": {
        "ad": "Nightride Chillsynth FM",
        "sanatci": "Nightride FM 24/7",
        "etiket_tr": "Synthwave / Chillsynth",
        "etiket_en": "Synthwave / Chillsynth",
        "urller": (
            "https://stream.nightride.fm/chillsynth.mp3",
        ),
    },
    "hiphop": {
        "ad": "181.FM The Beat (Hip-Hop / R&B)",
        "sanatci": "181.FM 24/7",
        "etiket_tr": "Hip-Hop / R&B",
        "etiket_en": "Hip-Hop / R&B",
        "urller": (
            "https://streams.fluxfm.de/hiphop/mp3-320/streams.fluxfm.de/",
            "https://listen.181fm.com/181-beat_128k.mp3",
            "https://streams.fluxfm.de/hiphop/mp3-128/streams.fluxfm.de/",
        ),
    },
    "pop": {
        "ad": "181.FM Power 181 (Top 40)",
        "sanatci": "181.FM 24/7",
        "etiket_tr": "Pop / Top 40",
        "etiket_en": "Pop / Top 40",
        "urller": (
            "https://streams.fluxfm.de/pop/mp3-320/streams.fluxfm.de/",
            "https://listen.181fm.com/181-power_128k.mp3",
            "https://streams.fluxfm.de/pop/mp3-128/streams.fluxfm.de/",
        ),
    },
    "rock": {
        "ad": "Radio Paradise Rock",
        "sanatci": "Radio Paradise 24/7",
        "etiket_tr": "Rock (Reklamsız)",
        "etiket_en": "Rock (Ad-Free)",
        "urller": (
            "https://stream.radioparadise.com/rock-320",
            "https://stream.radioparadise.com/rock-128",
            "https://listen.181fm.com/181-rock_128k.mp3",
        ),
    },
    "jazz": {
        "ad": "Radio Swiss Jazz",
        "sanatci": "SRG SSR 24/7",
        "etiket_tr": "Jazz (Reklamsız)",
        "etiket_en": "Jazz (Ad-Free)",
        "urller": (
            "https://streams.fluxfm.de/jazz/mp3-320/streams.fluxfm.de/",
            "https://stream.srg-ssr.ch/m/rsj/mp3_128",
            "https://streams.fluxfm.de/jazz/mp3-128/streams.fluxfm.de/",
        ),
    },
}

_RADYO_TAKMA_ADLAR: dict[str, str] = {
    "lofi": "lofi",
    "lo-fi": "lofi",
    "chill": "lofi",
    "chillhop": "lofi",
    "synthwave": "synthwave",
    "synth": "synthwave",
    "vaporwave": "synthwave",
    "chillsynth": "synthwave",
    "retrowave": "synthwave",
    "hiphop": "hiphop",
    "hip-hop": "hiphop",
    "rap": "hiphop",
    "rnb": "hiphop",
    "pop": "pop",
    "hits": "pop",
    "top40": "pop",
    "rock": "rock",
    "metal": "rock",
    "jazz": "jazz",
    "caz": "jazz",
}


def radyo_tur_coz(tur: str | None) -> str | None:
    """Kullanıcının yazdığı radyo türünü standart anahtara çevirir."""
    temiz = (tur or "").strip().lower()
    return _RADYO_TAKMA_ADLAR.get(temiz)


def zaman_konumu_coz(
    girdi: str,
    *,
    mevcut_ms: int = 0,
    toplam_ms: int = 0,
) -> int | None:
    """
    Sarma zaman ifadesini hedef milisaniyeye çevirir.
    Desteklenenler: `1:30`, `01:05:20`, `90`, `30sn`, `+15`, `-15`, `+30sn`, `-10s`, `+1:30`, `+2dk`.
    Geçersiz biçimde None döner; sınır kontrolü (0 <= hedef <= toplam) çağırana bırakılır.
    """
    temiz = (girdi or "").strip().lower()
    if not temiz:
        return None

    m_goreli = _SAR_GORELI_RE.match(temiz)
    if m_goreli:
        isaret = 1 if m_goreli.group(1) == "+" else -1
        if m_goreli.group(2) is not None and m_goreli.group(3) is not None:
            dk = int(m_goreli.group(2))
            sn = int(m_goreli.group(3))
            if sn >= 60:
                return None
            fark_ms = (dk * 60 + sn) * 1000
        else:
            miktar = int(m_goreli.group(4))
            birim = (m_goreli.group(5) or "s").lower()
            carpan = 60_000 if birim in ("dk", "m", "min", "dakika") else 1_000
            fark_ms = miktar * carpan
        return max(0, mevcut_ms) + isaret * fark_ms

    m_saat = _SAR_SAAT_RE.match(temiz)
    if m_saat:
        if m_saat.group(3) is not None:
            saat = int(m_saat.group(1))
            dk = int(m_saat.group(2))
            sn = int(m_saat.group(3))
            if dk >= 60 or sn >= 60:
                return None
            return (saat * 3600 + dk * 60 + sn) * 1000
        dk = int(m_saat.group(1))
        sn = int(m_saat.group(2))
        if sn >= 60:
            return None
        return (dk * 60 + sn) * 1000

    m_sn = _SAR_SN_RE.match(temiz)
    if m_sn:
        return int(m_sn.group(1)) * 1000

    _ = toplam_ms
    return None


_YEREL_STREAM_ID_RE = re.compile(r"/stream/([A-Za-z0-9_-]{11})(?:\.[A-Za-z0-9]+)?(?:$|[/?#])")


def _eski_url_onar(ham_url: str, yedek_baslik: str) -> str:
    """Eski sürümlerden SQLite'a sızan yerel 127.0.0.1 vekil URL'lerini YouTube watch URL'sine onarır."""
    temiz = (ham_url or "").strip()
    if temiz and any(h in temiz.lower() for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1")):
        vid = youtube_video_id_cikar(temiz)
        if not vid:
            eslesme = _YEREL_STREAM_ID_RE.search(temiz)
            if eslesme:
                vid = eslesme.group(1)
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
        return (yedek_baslik or "").strip()
    return temiz or (yedek_baslik or "").strip()


def _ekstra_dict(track: wavelink.Playable) -> dict[str, object]:
    """Wavelink Playable.extras (ExtrasNamespace veya dict) değerini güvenle dict olarak okur."""
    ekstra = getattr(track, "extras", None)
    if isinstance(ekstra, dict):
        return dict(ekstra)
    if ekstra is None:
        return {}
    try:
        return dict(vars(ekstra))
    except TypeError:
        return {}


def _ekstra_ayarla(track: wavelink.Playable, veri: dict[str, object]) -> None:
    """Mevcut ExtrasNamespace metaverisini ezmeden yeni anahtarları ekler."""
    ekstra = getattr(track, "extras", None)
    if isinstance(ekstra, dict):
        ekstra.update(veri)
        return
    if ekstra is None:
        track.extras = dict(veri)
        return
    for anahtar, deger in veri.items():
        setattr(ekstra, anahtar, deger)


def _spotify_parca_mi(parca: wavelink.Playable, asil_url: str = "") -> bool:
    kaynak = str(getattr(parca, "source", "") or "").lower()
    if kaynak == "spotify":
        return True
    uri = str(getattr(parca, "uri", "") or "").lower()
    return "open.spotify.com" in uri or "open.spotify.com" in (asil_url or "").lower()


def _gecerli_baslik(baslik: str | None) -> bool:
    temiz = (baslik or "").strip().lower()
    return bool(temiz) and temiz not in ("unknown title", "bilinmeyen parça", "bilinmeyen başlık")


_LAVALINK_YEREL_HOSTLAR: frozenset[str] = frozenset(
    {
        "soundcloud.com",
        "m.soundcloud.com",
        "on.soundcloud.com",
        "snd.sc",
        "twitch.tv",
        "m.twitch.tv",
        "clips.twitch.tv",
        "vimeo.com",
        "player.vimeo.com",
        "bandcamp.com",
    }
)
_DOGRUDAN_SES_UZANTILARI: tuple[str, ...] = (
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
    ".flac",
    ".aac",
    ".m4a",
    ".webm",
)


def _spotify_url_mi(url: str) -> bool:
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return host in ("open.spotify.com", "play.spotify.com", "spotify.link", "spoti.fi")


def _youtube_url_mi(url: str) -> bool:
    try:
        host = (urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    if host.startswith("www."):
        host = host[4:]
    return host in (
        "youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
    )


def _gercek_yt_playlist_mi(url: str) -> bool:
    try:
        ayrik = urlparse(url.strip())
    except ValueError:
        return False
    qs = parse_qs(ayrik.query)
    liste = (qs.get("list") or [""])[0].strip()
    if not liste:
        return False
    if (qs.get("start_radio") or [""])[0] == "1":
        return False
    return not liste.startswith(("RD", "LM", "WL", "LL"))


def _lavalink_yerel_url_mi(url: str) -> bool:
    try:
        ayrik = urlparse(url.strip())
    except ValueError:
        return False
    host = (ayrik.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in _LAVALINK_YEREL_HOSTLAR or host.endswith(".bandcamp.com"):
        return True
    return (ayrik.path or "").lower().endswith(_DOGRUDAN_SES_UZANTILARI)


def _evrensel_vekil_mi(parca: wavelink.Playable, ekstra: dict[str, object]) -> bool:
    if ekstra.get("evrensel_vekil"):
        return True
    for ham in (getattr(parca, "uri", None), getattr(parca, "identifier", None)):
        metin_ham = str(ham or "").strip().lower()
        if "/u/" in metin_ham and any(h in metin_ham for h in ("127.0.0.1", "localhost", "0.0.0.0", "::1")):
            return True
    return False


def _dugum_canli_mi(dugum: object) -> bool:
    """Wavelink düğümünün yalnızca statüsünü değil, aktif oturum ve canlı WS görevini de doğrular."""
    if getattr(dugum, "status", None) != wavelink.NodeStatus.CONNECTED:
        return False
    if not getattr(dugum, "session_id", None):
        return False
    ws = getattr(dugum, "_websocket", None)
    if ws is None:
        return False
    is_connected = getattr(ws, "is_connected", None)
    if not callable(is_connected) or not is_connected():
        return False
    keep_alive = getattr(ws, "keep_alive_task", None)
    if keep_alive is None or keep_alive.done():
        return False
    return True


def _parca_serilestir(
    parca: wavelink.Playable, *, isteyen_id: int | None = None
) -> dict[str, object]:
    """Oynanabilir parçayı yeniden başlatma sonrası kurtarma için JSON-uyumlu sözlüğe serileştirir."""
    bilgi = parca_bilgisi_cikar(parca)
    ekstra = _ekstra_dict(parca)
    isrc = str(
        ekstra.get("asil_isrc") or getattr(parca, "isrc", "") or ""
    ).strip().upper()
    radyo_mu = bool(ekstra.get("radyo_mu"))
    radyo_tur = str(ekstra.get("radyo_tur") or "").strip().lower()
    evrensel_url_mi = bool(
        ekstra.get("evrensel_vekil")
        or ekstra.get("evrensel_url_mi")
        or _evrensel_vekil_mi(parca, ekstra)
    )
    if isteyen_id is None:
        ham_isteyen = ekstra.get("isteyen_id")
        if isinstance(ham_isteyen, int) and not isinstance(ham_isteyen, bool):
            isteyen_id = ham_isteyen
    return {
        "baslik": bilgi.baslik,
        "sanatci": bilgi.sanatci,
        "url": bilgi.url,
        "sure_ms": int(bilgi.sure_ms or 0),
        "canli_mi": bool(bilgi.canli_mi),
        "asil_id": bilgi.asil_id,
        "kapak_url": bilgi.kapak_url,
        "isrc": isrc,
        "radyo_mu": radyo_mu,
        "radyo_tur": radyo_tur,
        "evrensel_url_mi": evrensel_url_mi,
        "isteyen_id": isteyen_id,
    }


class MezarOynatici(wavelink.Player):
    """Wavelink Player uzantısı: dayanıklı ses el sıkışması, panel durumu, geçmiş, DSP filtre ve ön-ısıtma."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.metin_kanal_id: int | None = None
        self.panel_kanal_id: int | None = None
        self.panel_mesaj_id: int | None = None
        self.onceki_parcalar: list[wavelink.Playable] = []
        self.bosta_gorev: asyncio.Task[None] | None = None
        self.oto_calma: bool = True
        self.aktif_filtre: str = "kapali"
        self.mod_724: bool = False
        self._atlama_oylari: set[int] = set()
        self._gereken_atlama_oyu: int = 0
        self._son_kayitli_parca: tuple[str, float] = ("", 0.0)
        self._kurtarma_sayaci: int = 0
        self._calinan_idler: deque[str] = deque(maxlen=60)
        self._calinan_basliklar: deque[str] = deque(maxlen=40)
        self._calinan_sanatcilar: deque[str] = deque(maxlen=10)
        self._oto_capa_parca: wavelink.Playable | None = None
        self._liste_yukleme_gorevi: asyncio.Task[None] | None = None
        self._isteyenler: dict[str, int] = {}
        self._on_hazir_oto_parca: wavelink.Playable | None = None
        self._on_hazir_oto_gorev: asyncio.Task[None] | None = None
        self._on_hazir_oto_surum: int = 0
        self._ses_aktarim_hatasi: Exception | None = None

    @property
    def connected(self) -> bool:  # type: ignore[override]
        """Kanal özniteliği eksik veya temizlenmiş olsa bile AttributeError fırlatmayan bağlantı kontrolü."""
        if not getattr(self, "_connected", False):
            return False
        if hasattr(self, "channel"):
            return self.channel is not None
        return True

    async def on_voice_state_update(self, data: Any, /) -> None:
        """VOICE_SERVER_UPDATE önce gelirse el sıkışmayı tamamlayarak 30sn zaman aşımını önler."""
        await super().on_voice_state_update(data)
        voice_data = self._voice_state.get("voice") if isinstance(self._voice_state, dict) else None
        if (
            data.get("channel_id")
            and isinstance(voice_data, dict)
            and voice_data.get("token")
            and voice_data.get("endpoint")
            and not self._connection_event.is_set()
        ):
            await self._dispatch_voice_update()

    async def _dispatch_voice_update(self) -> None:
        """Lavalink 404/oturum hatasında sessizce 30sn asılı kalmak yerine hatayı kaydedip hızlı çıkar."""
        if self.guild is None:
            return
        voice_data = self._voice_state["voice"]
        session_id = voice_data.get("session_id")
        token = voice_data.get("token")
        endpoint = voice_data.get("endpoint")
        channel_id = self._voice_state.get("channel_id")
        if not session_id or not token or not endpoint:
            return

        istek = {
            "voice": {
                "sessionId": session_id,
                "token": token,
                "endpoint": endpoint,
                "channelId": channel_id,
            }
        }
        try:
            await self.node._update_player(self.guild.id, data=istek)
        except (wavelink.LavalinkException, wavelink.NodeException) as hata:
            logger.warning(
                "Lavalink ses aktarımı başarısız (sunucu=%d, status=%s): %s",
                self.guild.id,
                getattr(hata, "status", "?"),
                hata,
            )
            self._ses_aktarim_hatasi = hata
            try:
                await self.disconnect()
            except Exception as disk_hata:  # noqa: BLE001
                logger.debug("Ses aktarım hatası sonrası disconnect uyarısı: %s", disk_hata)
            self._connection_event.set()
        else:
            self._ses_aktarim_hatasi = None
            self._connected = True
            self._connection_event.set()

    async def connect(
        self,
        *,
        timeout: float = SES_BAGLANTI_ZAMAN_ASIMI_SN,
        reconnect: bool = True,
        self_deaf: bool = False,
        self_mute: bool = False,
    ) -> None:
        """Zaman aşımı veya Lavalink ses aktarım hatasında sızan voice_client'ı temizleyerek hata fırlatır."""
        self._ses_aktarim_hatasi = None
        try:
            await super().connect(
                timeout=timeout,
                reconnect=reconnect,
                self_deaf=self_deaf,
                self_mute=self_mute,
            )
        except (wavelink.ChannelTimeoutException, TimeoutError):
            try:
                await self.disconnect()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                pass
            raise

        if self._ses_aktarim_hatasi is not None:
            hata = self._ses_aktarim_hatasi
            self._ses_aktarim_hatasi = None
            try:
                if self.connected:
                    await self.disconnect()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.cleanup()
            except Exception:  # noqa: BLE001
                pass
            raise hata

    def capa_kaydet(self, parca: wavelink.Playable) -> None:
        """Otomatik çalmanın sapmasını önlemek için kullanıcının seçtiği müzik çapasını kaydeder."""
        ekstra = _ekstra_dict(parca)
        if ekstra.get("radyo_mu"):
            return
        bilgi = parca_bilgisi_cikar(parca)
        if bilgi.canli_mi:
            return
        hedef_url = bilgi.url or str(ekstra.get("asil_url") or "")
        if muzik_disi_mi(bilgi.baslik, bilgi.sanatci, hedef_url):
            return
        self._oto_capa_parca = parca

    def liste_yukleme_iptal(self) -> None:
        """Devam eden arka plan Deezer albüm/liste köprü görevini iptal eder."""
        if self._liste_yukleme_gorevi is not None and not self._liste_yukleme_gorevi.done():
            self._liste_yukleme_gorevi.cancel()
        self._liste_yukleme_gorevi = None

    def _isteyen_anahtari(self, parca: wavelink.Playable) -> str:
        ekstra = _ekstra_dict(parca)
        bilgi = parca_bilgisi_cikar(parca)
        return (
            bilgi.asil_id
            or str(ekstra.get("asil_id") or "")
            or (parca.identifier if parca.identifier and not parca.identifier.startswith("http://127.0.0.1") else "")
            or bilgi.url
            or bilgi.baslik
        )

    def isteyen_kaydet(self, parca: wavelink.Playable, kullanici_id: int) -> None:
        anahtar = self._isteyen_anahtari(parca)
        if not anahtar:
            return
        if anahtar in self._isteyenler:
            self._isteyenler.pop(anahtar, None)
        elif len(self._isteyenler) >= AZAMI_ISTEYEN_KAYDI:
            ilk = next(iter(self._isteyenler))
            self._isteyenler.pop(ilk, None)
        self._isteyenler[anahtar] = kullanici_id

    def isteyen_getir(self, parca: wavelink.Playable) -> int | None:
        anahtar = self._isteyen_anahtari(parca)
        if anahtar and anahtar in self._isteyenler:
            return self._isteyenler[anahtar]
        ekstra = _ekstra_dict(parca)
        eski_id = str(ekstra.get("istenen_id") or "")
        if eski_id and eski_id in self._isteyenler:
            return self._isteyenler[eski_id]
        return None

    def gecmis_anahtar_kaydet(self, parca: wavelink.Playable) -> None:
        bilgi = parca_bilgisi_cikar(parca)
        if bilgi.asil_id and bilgi.asil_id not in self._calinan_idler:
            self._calinan_idler.append(bilgi.asil_id)
        elif (
            not bilgi.asil_id
            and parca.identifier
            and not parca.identifier.startswith("http://127.0.0.1")
            and parca.identifier not in self._calinan_idler
        ):
            self._calinan_idler.append(parca.identifier)
        anahtar = baslik_anahtari(bilgi.baslik)
        if anahtar and anahtar not in self._calinan_basliklar:
            self._calinan_basliklar.append(anahtar)
        sanatci_temiz = re.sub(r"\s*-\s*topic\s*$", "", bilgi.sanatci or "", flags=re.IGNORECASE).strip()
        if sanatci_temiz and sanatci_temiz.lower() not in ("unknown artist", "bilinmeyen sanatci", "bilinmeyen sanatçı"):
            self._calinan_sanatcilar.append(sanatci_temiz)

    def radyo_aktif_mi(self) -> bool:
        if self.current is None:
            return False
        return bool(_ekstra_dict(self.current).get("radyo_mu"))

    def on_hazir_oto_temizle(self) -> None:
        self._on_hazir_oto_surum += 1
        self._on_hazir_oto_parca = None
        if self._on_hazir_oto_gorev is not None and not self._on_hazir_oto_gorev.done():
            self._on_hazir_oto_gorev.cancel()
        self._on_hazir_oto_gorev = None

    def gecmise_ekle(self, parca: wavelink.Playable) -> None:
        self.onceki_parcalar.append(parca)
        if len(self.onceki_parcalar) > AZAMI_GECMIS:
            del self.onceki_parcalar[: len(self.onceki_parcalar) - AZAMI_GECMIS]

    def bosta_sayaci_iptal(self) -> None:
        if self.bosta_gorev is not None and not self.bosta_gorev.done():
            self.bosta_gorev.cancel()
        self.bosta_gorev = None


class CalmaListesiGrubu(app_commands.Group):
    """Kullanıcıya özel kalıcı çalma listesi alt komutları (/calmalistesi | /playlist)."""

    def __init__(self, cog: MuzikCog) -> None:
        super().__init__(
            name=komut_adi("calmalistesi", "playlist"),
            description=aciklama(
                "Kişisel çalma listelerini kaydet, oynat veya yönet.",
                "Save, play, or manage your personal playlists.",
            ),
            guild_only=True,
        )
        self.cog = cog

    @app_commands.command(
        name=komut_adi("kaydet", "save"),
        description=aciklama(
            "Şu an çalan parçayı ve sırayı çalma listesi olarak kaydeder.",
            "Save the current track and queue as a playlist.",
        ),
    )
    @app_commands.rename(ad=secenek_adi("ad", "name"))
    @app_commands.describe(
        ad=aciklama("Çalma listesi adı.", "Playlist name."),
    )
    async def kaydet(self, interaction: discord.Interaction, ad: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = self.cog.oynatici_getir(interaction.guild)
        if player is None or (player.current is None and player.queue.is_empty):
            await hata_gonder(interaction, "muzik_calmiyor")
            return

        parcalar: list[dict[str, object]] = []
        if player.current is not None:
            bilgi = parca_bilgisi_cikar(player.current)
            parcalar.append(
                {
                    "sorgu": bilgi.url or bilgi.baslik,
                    "baslik": bilgi.baslik,
                    "url": bilgi.url,
                    "sure": int(bilgi.sure_ms // 1000),
                }
            )
        for parca in list(player.queue)[:100]:
            bilgi = parca_bilgisi_cikar(parca)
            parcalar.append(
                {
                    "sorgu": bilgi.url or bilgi.baslik,
                    "baslik": bilgi.baslik,
                    "url": bilgi.url,
                    "sure": int(bilgi.sure_ms // 1000),
                }
            )

        await db.calma_listesi_kaydet(interaction.user.id, ad, parcalar)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Çalma Listesi Kaydedildi", "Playlist Saved"),
                metin(
                    "**{ad}** listesine **{adet} parça** kaydedildi.",
                    "Saved **{adet} tracks** to playlist **{ad}**.",
                    ad=ad.strip()[:60],
                    adet=len(parcalar),
                ),
            ),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("oynat", "play"),
        description=aciklama(
            "Kayıtlı bir çalma listesini sıraya ekler ve başlatır.",
            "Load and play a saved playlist.",
        ),
    )
    @app_commands.rename(ad=secenek_adi("ad", "name"))
    @app_commands.describe(
        ad=aciklama("Oynatılacak çalma listesi adı.", "Name of the playlist to play."),
    )
    async def oynat(self, interaction: discord.Interaction, ad: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        liste = await db.calma_listesi_getir(interaction.user.id, ad)
        if not liste or not liste.get("parcalar"):
            await hata_gonder(interaction, "bulunamadi", oge=ad)
            return

        player = await self.cog.baglan_veya_getir(interaction)
        if player is None:
            return

        eklenen = 0
        ilk_parca: wavelink.Playable | None = None
        for kayit in liste["parcalar"][:50]:
            ham_url = str(kayit.get("url") or kayit.get("sorgu") or "")
            yedek_baslik = str(kayit.get("baslik") or "")
            sorgu = _eski_url_onar(ham_url, yedek_baslik)
            if not sorgu:
                continue
            sonuc = await self.cog._sorgu_yukle(sorgu, zaman_asimi=5.0)
            if not sonuc:
                continue
            if isinstance(sonuc, wavelink.Playlist):
                if not sonuc.tracks:
                    continue
                parca = sonuc.tracks[0]
            else:
                parca = sonuc[0] if url_mi(sorgu) else (en_iyi_parca_sec(list(sonuc), sorgu) or sonuc[0])
            player.isteyen_kaydet(parca, interaction.user.id)
            if ilk_parca is None and not player.playing and not player.paused and player.current is None:
                ilk_parca = parca
            else:
                await player.queue.put_wait(parca)
            eklenen += 1

        if eklenen == 0:
            await hata_gonder(interaction, "bulunamadi", oge=ad)
            return

        player.on_hazir_oto_temizle()
        if ilk_parca is not None:
            player.capa_kaydet(ilk_parca)
            player._kurtarma_sayaci += 1
            hazir_ilk = await self.cog.parca_hazirla(ilk_parca, player=player, isteyen_id=interaction.user.id)
            await player.play(hazir_ilk)
        self.cog.siradakini_on_hazirla(player)
        self.cog.panel_guncelle_planla(player, yeni_gonder=(ilk_parca is not None))

        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Çalma Listesi Yüklendi", "Playlist Queued"),
                metin(
                    "**{ad}** listesinden **{adet} parça** sıraya eklendi.",
                    "Added **{adet} tracks** from **{ad}** to the queue.",
                    ad=liste["ad"],
                    adet=eklenen,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("listele", "list"),
        description=aciklama(
            "Kayıtlı kişisel çalma listelerini gösterir.",
            "Show your saved personal playlists.",
        ),
    )
    async def listele(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        listeler = await db.calma_listelerini_listele(interaction.user.id)
        if not listeler:
            await guvenli_yanit(
                interaction,
                view=bilgi_karti(
                    metin("Çalma Listelerin", "Your Playlists"),
                    metin(
                        "Henüz kayıtlı çalma listen yok. Müzik çalarken `/calmalistesi kaydet` ile oluşturabilirsin.",
                        "You have no saved playlists yet. Use `/playlist save` while playing music.",
                    ),
                ),
                gizli=True,
            )
            return

        satirlar = [
            f"• **{kayit['ad']}** — "
            + metin(
                "{adet} parça",
                "{adet} tracks",
                adet=kayit["parca_sayisi"],
            )
            for kayit in listeler[:20]
        ]
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Çalma Listelerin", "Your Playlists"),
                "\n".join(satirlar),
            ),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("sil", "delete"),
        description=aciklama(
            "Kayıtlı bir çalma listesini siler.",
            "Delete one of your saved playlists.",
        ),
    )
    @app_commands.rename(ad=secenek_adi("ad", "name"))
    @app_commands.describe(
        ad=aciklama("Silinecek çalma listesi adı.", "Playlist name to delete."),
    )
    async def sil(self, interaction: discord.Interaction, ad: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        silindi = await db.calma_listesi_sil(interaction.user.id, ad)
        if not silindi:
            await hata_gonder(interaction, "bulunamadi", oge=ad)
            return
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Çalma Listesi Silindi", "Playlist Deleted"),
                metin(
                    "**{ad}** çalma listesi kaldırıldı.",
                    "Deleted playlist **{ad}**.",
                    ad=ad.strip()[:60],
                ),
            ),
            gizli=True,
        )


def _tekrar_secenekleri() -> list[app_commands.Choice[str]]:
    if MEMBER_PROFILI:
        return [
            app_commands.Choice(name="Off", value="off"),
            app_commands.Choice(name="Track", value="track"),
            app_commands.Choice(name="Queue", value="queue"),
        ]
    return [
        app_commands.Choice(name="Kapalı", value="off"),
        app_commands.Choice(name="Parça", value="track"),
        app_commands.Choice(name="Sıra", value="queue"),
    ]


def _radyo_secenekleri() -> list[app_commands.Choice[str]]:
    secenekler: list[app_commands.Choice[str]] = []
    for kod, veri in RADYO_ISTASYONLARI.items():
        etiket = str(veri["etiket_en"] if MEMBER_PROFILI else veri["etiket_tr"])
        secenekler.append(app_commands.Choice(name=etiket, value=kod))
    return secenekler


def _724_radyo_secenekleri() -> list[app_commands.Choice[str]]:
    secenekler = [
        app_commands.Choice(
            name="None (Stay Idle)" if MEMBER_PROFILI else "Yok (Sessiz Bekle)",
            value="yok",
        )
    ]
    secenekler.extend(_radyo_secenekleri())
    return secenekler


def _wrapped_donem_secenekleri() -> list[app_commands.Choice[str]]:
    if MEMBER_PROFILI:
        return [
            app_commands.Choice(name="Last 7 Days", value="7g"),
            app_commands.Choice(name="Last 30 Days", value="30g"),
            app_commands.Choice(name="All Time", value="tum"),
        ]
    return [
        app_commands.Choice(name="Son 7 Gün", value="7g"),
        app_commands.Choice(name="Son 30 Gün", value="30g"),
        app_commands.Choice(name="Tüm Zamanlar", value="tum"),
    ]


def _filtre_secenekleri() -> list[app_commands.Choice[str]]:
    return [
        app_commands.Choice(name=filtre_etiketi(kod), value=kod)
        for kod in FILTRE_SIRASI
    ]


class MuzikCog(commands.Cog):
    """Lavalink v4 / Wavelink 3.5.2 tabanlı kesintisiz müzik eklentisi."""

    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.panel = PanelYoneticisi(self)
        self.yt_akisi = YerelYtAkisSunucusu()
        self.otomatik_tamamlama = OtomatikTamamlamaOnbellek(
            on_hazirla_cb=self.yt_akisi.on_hazirla
        )
        self._node_baglandi = False
        self._baglanti_gorevi: asyncio.Task[None] | None = None
        self._gozcu_gorevi: asyncio.Task[None] | None = None
        self._oturum_kayit_gorevi: asyncio.Task[None] | None = None
        self._kurtarma_gorevi: asyncio.Task[None] | None = None
        self._lavalink_kilit: asyncio.Lock = asyncio.Lock()
        self._kurtarma_kilidi: asyncio.Lock = asyncio.Lock()
        self._baglanti_kilitleri: dict[int, asyncio.Lock] = {}
        self._kurtarma_yapildi: set[int] = set()
        self._son_node_session_id: str | None = None
        self._dm_soguma: dict[str, float] = {}
        self._ardisik_akis_hatasi: int = 0
        self._mod_724_bellek: dict[int, dict[str, Any]] = {}
        self._istek_kanallari: dict[int, int] = {}
        self._ozel_ayar_yuklendi: bool = False
        self.calma_listesi_grubu = CalmaListesiGrubu(self)

    async def _ozel_ayarlari_yukle(self) -> None:
        try:
            satirlar = await db.muzik_tum_ozel_ayarlari_getir()
        except Exception as hata:  # noqa: BLE001
            logger.debug("Özel müzik ayarları yüklenemedi: %s", hata)
            return
        yeni_724: dict[int, dict[str, Any]] = {}
        yeni_istek: dict[int, int] = {}
        for satir in satirlar:
            sid = int(satir.get("sunucu_id") or 0)
            if not sid:
                continue
            if int(satir.get("mod_724_aktif") or 0) == 1 and satir.get("mod_724_ses_kanal_id"):
                yeni_724[sid] = {
                    "aktif": True,
                    "ses_kanal_id": int(satir["mod_724_ses_kanal_id"]),
                    "metin_kanal_id": (
                        int(satir["mod_724_metin_kanal_id"])
                        if satir.get("mod_724_metin_kanal_id")
                        else None
                    ),
                    "radyo_tur": str(satir.get("mod_724_radyo_tur") or "").strip().lower() or None,
                }
            if satir.get("istek_kanal_id"):
                yeni_istek[sid] = int(satir["istek_kanal_id"])
        self._mod_724_bellek = yeni_724
        self._istek_kanallari = yeni_istek
        self._ozel_ayar_yuklendi = True

    def _sunucu_724_bilgi(self, guild_id: int) -> dict[str, Any] | None:
        bilgi = self._mod_724_bellek.get(guild_id)
        if bilgi and bilgi.get("aktif"):
            return bilgi
        return None

    async def cog_load(self) -> None:
        try:
            await self.yt_akisi.baslat()
        except OSError as hata:
            logger.warning("Yerel yt-dlp akış vekili başlatılamadı: %s", hata)
        await self._ozel_ayarlari_yukle()
        self.bot.tree.add_command(self.calma_listesi_grubu)
        self._baglanti_gorevi = asyncio.create_task(
            self._lavalink_baglan(), name="lavalink-connect"
        )
        self._gozcu_gorevi = asyncio.create_task(
            self._lavalink_gozcu_dongusu(), name="lavalink-watchdog"
        )
        self._oturum_kayit_gorevi = asyncio.create_task(
            self._oturum_kayit_dongusu(), name="muzik-oturum-kayit"
        )

    async def cog_unload(self) -> None:
        # Kapanış öncesi tüm aktif müzik oturumlarını SQLite'a güvenle yaz (Zero-Drop) ve eski panelleri temizle.
        aktif_oynaticilar = self._aktif_oynaticilar()
        for player in aktif_oynaticilar:
            if getattr(player, "connected", False):
                try:
                    await self._oturum_kaydet(player)
                except Exception as hata:  # noqa: BLE001
                    logger.debug("Kapanış oturum kaydı hatası: %s", hata)
        temizlenecek_sunucular: dict[int, MezarOynatici | None] = {
            sid: None for sid in list(self.panel._son_panel.keys())
        }
        for player in aktif_oynaticilar:
            if player.guild is not None:
                temizlenecek_sunucular[player.guild.id] = player
        for sid, player in temizlenecek_sunucular.items():
            try:
                await self.panel.sil_sunucu_paneli(sid, player)
            except Exception as hata:  # noqa: BLE001
                logger.debug("Kapanış panel temizleme hatası (%d): %s", sid, hata)
        for gorev in (
            self._oturum_kayit_gorevi,
            self._kurtarma_gorevi,
            self._baglanti_gorevi,
            self._gozcu_gorevi,
        ):
            if gorev is not None and not gorev.done():
                gorev.cancel()
        await self.yt_akisi.durdur()
        await deezer_oturumu_kapat()
        self.bot.tree.remove_command(self.calma_listesi_grubu.name)

    def _aktif_oynaticilar(self) -> list[MezarOynatici]:
        bulunan: dict[int, MezarOynatici] = {}
        for vc in getattr(self.bot, "voice_clients", ()) or ():
            if isinstance(vc, MezarOynatici) and getattr(vc, "guild", None) is not None:
                bulunan[vc.guild.id] = vc
        for guild in getattr(self.bot, "guilds", ()) or ():
            oynatici = self.oynatici_getir(guild)
            if oynatici is not None and getattr(oynatici, "guild", None) is not None:
                bulunan[oynatici.guild.id] = oynatici
        return list(bulunan.values())

    async def oturum_sil(self, guild_id: int) -> None:
        """Kayıtlı müzik oturumunu SQLite'tan güvenle siler (panel/komutlar için açık arayüz)."""
        await self._oturum_sil_guvenli(guild_id)

    async def _oturum_sil_guvenli(self, guild_id: int) -> None:
        if not guild_id:
            return
        try:
            await db.muzik_oturum_sil(guild_id)
        except Exception as hata:  # noqa: BLE001
            logger.debug("Müzik oturumu silinemedi (sunucu=%d): %s", guild_id, hata)

    async def _oynatici_tam_temizle(
        self,
        guild_id: int,
        player: MezarOynatici | None,
        *,
        baglantiyi_kes: bool = True,
    ) -> None:
        """
        Bot ses kanalından atıldığında veya bağlantı zorla koptuğunda tüm oturum,
        kuyruk, filtre, çapa, panel ve Lavalink oynatıcı durumunu sıfırlar.
        Böylece bot yeniden çağrıldığında eski müzik/kuyruk ASLA devam etmez.
        """
        if guild_id:
            await self._oturum_sil_guvenli(guild_id)

        if player is not None:
            player._kurtarma_sayaci += 1
            player.oto_calma = False
            player.aktif_filtre = "kapali"
            player._oto_capa_parca = None
            player.bosta_sayaci_iptal()
            player.liste_yukleme_iptal()
            player.on_hazir_oto_temizle()
            player.onceki_parcalar.clear()
            if hasattr(player, "_atlama_oylari"):
                player._atlama_oylari.clear()
            if hasattr(player, "_gereken_atlama_oyu"):
                player._gereken_atlama_oyu = 0
            if getattr(player, "queue", None) is not None:
                try:
                    player.queue.clear()
                    player.queue.mode = wavelink.QueueMode.normal
                except Exception:  # noqa: BLE001
                    pass
            if getattr(player, "auto_queue", None) is not None:
                try:
                    player.auto_queue.clear()
                except Exception:  # noqa: BLE001
                    pass

        if guild_id:
            await self.panel.sil_sunucu_paneli(guild_id, player)

        if player is not None and baglantiyi_kes:
            try:
                await player.disconnect()
            except Exception as hata:  # noqa: BLE001
                logger.debug("Zorunlu temizlik disconnect uyarısı (%d): %s", guild_id, hata)
            try:
                cleanup = getattr(player, "cleanup", None)
                if callable(cleanup):
                    cleanup()
            except Exception as hata:  # noqa: BLE001
                logger.debug("Zorunlu temizlik cleanup uyarısı (%d): %s", guild_id, hata)

    async def _oturum_kaydet(self, player: MezarOynatici) -> None:
        guild = getattr(player, "guild", None)
        guild_id = int(guild.id) if guild is not None else 0
        if not guild_id:
            return
        kanal = getattr(player, "channel", None)
        insan_var = True
        if kanal is not None and hasattr(kanal, "members"):
            insan_var = any(not getattr(m, "bot", False) for m in (kanal.members or ()))
        sira_bos = bool(player.queue.is_empty) if getattr(player, "queue", None) is not None else True
        if getattr(player, "connected", False) and kanal is not None and insan_var and (
            player.current is not None or not sira_bos
        ):
            tekrar_mod = getattr(player.queue, "mode", wavelink.QueueMode.normal)
            if tekrar_mod == wavelink.QueueMode.loop:
                tekrar_str = "loop"
            elif tekrar_mod == wavelink.QueueMode.loop_all:
                tekrar_str = "loop_all"
            else:
                tekrar_str = "normal"

            mevcut_veri: dict[str, object] | None = None
            if player.current is not None:
                mevcut_veri = _parca_serilestir(
                    player.current, isteyen_id=player.isteyen_getir(player.current)
                )

            sira_veri: list[dict[str, object]] = [
                _parca_serilestir(p, isteyen_id=player.isteyen_getir(p))
                for p in list(player.queue)[:OTURUM_AZAMI_SIRA]
            ]

            capa_veri: dict[str, object] | None = None
            if player._oto_capa_parca is not None:
                capa_veri = _parca_serilestir(player._oto_capa_parca)

            veri: dict[str, object] = {
                "mevcut_parca": mevcut_veri,
                "konum_ms": max(0, int(getattr(player, "position", 0) or 0)),
                "sira": sira_veri,
                "tekrar_modu": tekrar_str,
                "oto_calma": bool(getattr(player, "oto_calma", True)),
                "capa_parca": capa_veri,
                "aktif_filtre": str(getattr(player, "aktif_filtre", "kapali") or "kapali"),
                "ses": max(1, min(100, int(getattr(player, "volume", 100) or 100))),
            }
            try:
                await db.muzik_oturum_kaydet(
                    guild_id,
                    int(kanal.id),
                    player.metin_kanal_id,
                    veri,
                )
            except Exception as hata:  # noqa: BLE001
                logger.debug("Müzik oturumu kaydedilemedi (sunucu=%d): %s", guild_id, hata)
        else:
            await self._oturum_sil_guvenli(guild_id)

    async def _oturum_kayit_dongusu(self) -> None:
        """Aktif bağlı müzik oturumlarını her 15 saniyede bir SQLite'a kaydeder."""
        if hasattr(self.bot, "wait_until_ready"):
            await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await asyncio.sleep(OTURUM_KAYIT_ARALIK_SN)
                if self.bot.is_closed():
                    return
                for player in self._aktif_oynaticilar():
                    if getattr(player, "connected", False):
                        await self._oturum_kaydet(player)
            except asyncio.CancelledError:
                return
            except Exception as hata:  # noqa: BLE001
                logger.debug("Oturum kayıt döngüsü hatası: %s", hata)

    async def _serilestirilmis_parca_coz(
        self, veri: dict[str, object]
    ) -> wavelink.Playable | None:
        """Kaydedilmiş parça sözlüğünü (radyo, YouTube, Spotify, Deezer, evrensel /u/) oynanabilir parçaya çözer."""
        if not isinstance(veri, dict):
            return None
        baslik = str(veri.get("baslik") or "").strip()
        sanatci = str(veri.get("sanatci") or "").strip()
        url = str(veri.get("url") or "").strip()
        asil_id = str(veri.get("asil_id") or "").strip()
        kapak_url = str(veri.get("kapak_url") or "").strip()
        isrc = str(veri.get("isrc") or "").strip().upper()
        sure_ms = int(veri.get("sure_ms") or 0)
        canli_mi = bool(veri.get("canli_mi"))
        radyo_mu = bool(veri.get("radyo_mu"))
        radyo_tur = str(veri.get("radyo_tur") or "").strip().lower()
        evrensel_url_mi = bool(veri.get("evrensel_url_mi"))

        # 1. Canlı 24/7 Radyo
        if radyo_mu:
            if radyo_tur and radyo_tur in RADYO_ISTASYONLARI:
                yuklenen = await self._radyo_yukle(radyo_tur)
                if yuklenen is not None:
                    parca, istasyon, radyo_url = yuklenen
                    _ekstra_ayarla(
                        parca,
                        {
                            "asil_baslik": str(istasyon["ad"]),
                            "asil_sanatci": str(istasyon["sanatci"]),
                            "asil_url": radyo_url,
                            "asil_sure_ms": 0,
                            "asil_kapak": kapak_url,
                            "radyo_mu": True,
                            "radyo_tur": radyo_tur,
                        },
                    )
                    return parca
            if url and url_mi(url):
                try:
                    sonuc = await asyncio.wait_for(
                        wavelink.Playable.search(url, source=None), timeout=8.0
                    )
                except (TimeoutError, wavelink.WavelinkException):
                    sonuc = []
                if sonuc:
                    parca = sonuc.tracks[0] if isinstance(sonuc, wavelink.Playlist) else sonuc[0]
                    _ekstra_ayarla(
                        parca,
                        {
                            "asil_baslik": baslik,
                            "asil_sanatci": sanatci,
                            "asil_url": url,
                            "asil_sure_ms": 0,
                            "asil_kapak": kapak_url,
                            "radyo_mu": True,
                            "radyo_tur": radyo_tur,
                        },
                    )
                    return parca
            return None

        # 2. Evrensel /u/ URL (TikTok, X, Instagram, Shorts, canlı akış vb.)
        if evrensel_url_mi and url and url_mi(url):
            if await asyncio.to_thread(guvenli_genel_url_mi, url):
                evrensel = await self._evrensel_url_parca_yukle(url)
                if evrensel is not None:
                    return evrensel

        parca: wavelink.Playable | None = None
        yt_vid = youtube_video_id_cikar(asil_id) or youtube_video_id_cikar(url)

        # 3. Doğrudan YouTube kimliği veya Deezer URL
        if yt_vid:
            sonuc = await self._sorgu_yukle(
                f"https://www.youtube.com/watch?v={yt_vid}", zaman_asimi=8.0
            )
            if sonuc:
                parca = sonuc.tracks[0] if isinstance(sonuc, wavelink.Playlist) else sonuc[0]

        if parca is None and url and deezer_url_mi(url):
            if baslik:
                parca = await self._dis_kaynak_kopru_coz(
                    baslik, sanatci, sure_ms=sure_ms, isrc=isrc
                )
            if parca is None:
                yuklenen = await deezer_link_yukle(url, limit=1)
                if yuklenen and yuklenen[2]:
                    parca = await self._deezer_parca_koprule(yuklenen[2][0])

        # 4. Spotify veya genel URL
        if parca is None and url and url_mi(url):
            sonuc = await self._sorgu_yukle(url, zaman_asimi=8.0)
            if sonuc:
                parca = sonuc.tracks[0] if isinstance(sonuc, wavelink.Playlist) else sonuc[0]

        # 5. Başlık + ISRC / metin yedeği
        if parca is None and baslik:
            if isrc:
                parca = await self._dis_kaynak_kopru_coz(
                    baslik, sanatci, sure_ms=sure_ms, isrc=isrc
                )
            if parca is None:
                temiz_sorgu = sorgu_temizle(baslik, sanatci)
                if temiz_sorgu:
                    sonuc = await parca_ara(temiz_sorgu, zaman_asimi=8.0)
                    if sonuc:
                        adaylar = (
                            list(sonuc.tracks)
                            if isinstance(sonuc, wavelink.Playlist)
                            else list(sonuc)
                        )
                        parca = en_iyi_parca_sec(adaylar, temiz_sorgu) or (
                            adaylar[0] if adaylar else None
                        )

        if parca is None:
            return None

        # Orijinal metaveriyi koru
        mevcut_ekstra = _ekstra_dict(parca)
        guncel_ekstra: dict[str, object] = {**mevcut_ekstra}
        if baslik and not _gecerli_baslik(str(guncel_ekstra.get("asil_baslik") or "")):
            guncel_ekstra["asil_baslik"] = baslik
        if sanatci and not guncel_ekstra.get("asil_sanatci"):
            guncel_ekstra["asil_sanatci"] = sanatci
        if sure_ms and not guncel_ekstra.get("asil_sure_ms"):
            guncel_ekstra["asil_sure_ms"] = sure_ms
        if url and not guncel_ekstra.get("asil_url"):
            guncel_ekstra["asil_url"] = url
        if kapak_url and not guncel_ekstra.get("asil_kapak"):
            guncel_ekstra["asil_kapak"] = kapak_url
        if isrc and not guncel_ekstra.get("asil_isrc"):
            guncel_ekstra["asil_isrc"] = isrc
        if canli_mi and "asil_canli_mi" not in guncel_ekstra:
            guncel_ekstra["asil_canli_mi"] = True
        _ekstra_ayarla(parca, guncel_ekstra)
        return parca

    async def _oturum_sira_kurtar(
        self,
        player: MezarOynatici,
        sira_listesi: list[dict[str, object]],
        capa_veri: dict[str, object] | None,
    ) -> None:
        """Kurtarılan oturumun çapa parçasını ve kuyruğunu arka planda sırayı koruyarak yükler."""
        try:
            if capa_veri and player._oto_capa_parca is None and player.connected:
                capa_parca = await self._serilestirilmis_parca_coz(capa_veri)
                if capa_parca is not None and player.connected and player._oto_capa_parca is None:
                    player.capa_kaydet(capa_parca)

            semafor = asyncio.Semaphore(3)

            async def _coz_oge(oge: dict[str, object]) -> tuple[wavelink.Playable | None, int | None]:
                async with semafor:
                    p = await self._serilestirilmis_parca_coz(oge)
                    ham_isteyen = oge.get("isteyen_id")
                    isteyen = (
                        int(ham_isteyen)
                        if isinstance(ham_isteyen, int) and not isinstance(ham_isteyen, bool)
                        else None
                    )
                    return p, isteyen

            eklendi = False
            for i in range(0, min(len(sira_listesi), OTURUM_AZAMI_SIRA), 3):
                if not player.connected:
                    return
                grup = [o for o in sira_listesi[i : i + 3] if isinstance(o, dict)]
                if not grup:
                    continue
                sonuclar = await asyncio.gather(*(_coz_oge(o) for o in grup), return_exceptions=True)
                for sonuc in sonuclar:
                    if not player.connected:
                        return
                    if isinstance(sonuc, tuple):
                        parca, isteyen_id = sonuc
                        if parca is not None:
                            if isteyen_id:
                                player.isteyen_kaydet(parca, isteyen_id)
                            await player.queue.put_wait(parca)
                            eklendi = True
            if eklendi and player.connected:
                self._siradakini_on_hazirla(player)
                self.panel_guncelle_planla(player)
        except asyncio.CancelledError:
            return
        except Exception as hata:  # noqa: BLE001
            logger.debug("Kurtarılan oturum sırası yüklenirken hata: %s", hata)

    async def _oturumlari_kurtar(self, *, gecikme_sn: float = 2.0) -> int:
        """Bot veya Lavalink yeniden başladığında aktif ses kanallarındaki müzik oturumlarını otomatik kurtarır."""
        if hasattr(self.bot, "wait_until_ready"):
            await self.bot.wait_until_ready()
        if gecikme_sn > 0:
            await asyncio.sleep(gecikme_sn)

        kurtarilan = 0
        async with self._kurtarma_kilidi:
            if self.bot.is_closed() or not self._dugum_hazir_mi():
                return 0
            try:
                oturumlar = await db.muzik_oturumlari_getir(azami_yas_sn=OTURUM_AZAMI_YAS_SN)
            except Exception as hata:  # noqa: BLE001
                logger.warning("Kayıtlı müzik oturumları okunamadı: %s", hata)
                return 0

            for kayit in oturumlar:
                guild_id = int(kayit.get("guild_id") or 0)
                if not guild_id or guild_id in self._kurtarma_yapildi:
                    continue

                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    continue

                mevcut = self.oynatici_getir(guild)
                if (
                    mevcut is not None
                    and mevcut.connected
                    and (mevcut.playing or mevcut.paused or mevcut.current is not None)
                ):
                    self._kurtarma_yapildi.add(guild_id)
                    continue

                ses_kanali_id = int(kayit.get("ses_kanali_id") or 0)
                ses_kanali = guild.get_channel(ses_kanali_id) if ses_kanali_id else None
                if ses_kanali is None or not hasattr(ses_kanali, "connect"):
                    await self._oturum_sil_guvenli(guild_id)
                    continue

                insanlar = [
                    m for m in getattr(ses_kanali, "members", ()) if not getattr(m, "bot", False)
                ]
                if len(insanlar) < 1:
                    await self._oturum_sil_guvenli(guild_id)
                    continue

                veri = kayit.get("veri")
                if not isinstance(veri, dict):
                    await self._oturum_sil_guvenli(guild_id)
                    continue

                mevcut_veri = veri.get("mevcut_parca")
                ham_sira = veri.get("sira")
                sira_listesi: list[dict[str, object]] = (
                    [o for o in ham_sira if isinstance(o, dict)][:OTURUM_AZAMI_SIRA]
                    if isinstance(ham_sira, list)
                    else []
                )
                if not isinstance(mevcut_veri, dict):
                    if sira_listesi:
                        mevcut_veri = sira_listesi.pop(0)
                    else:
                        await self._oturum_sil_guvenli(guild_id)
                        continue

                self._kurtarma_yapildi.add(guild_id)
                metin_kanal_id = kayit.get("metin_kanal_id")
                metin_id = int(metin_kanal_id) if metin_kanal_id is not None else None

                player, hata_kodu = await self._kanala_baglan_guvenli(
                    guild, ses_kanali, metin_id
                )
                if player is None:
                    logger.warning(
                        "Oturum kurtarma ses bağlantısı başarısız (sunucu=%d, kod=%s)",
                        guild_id,
                        hata_kodu,
                    )
                    continue

                player.metin_kanal_id = metin_id
                try:
                    ses = max(1, min(100, int(veri.get("ses") or 100)))
                    await player.set_volume(ses)
                except Exception as hata:  # noqa: BLE001
                    logger.debug("Kurtarma ses düzeyi ayarlanamadı (%d): %s", guild_id, hata)

                player.oto_calma = bool(veri.get("oto_calma", True))
                tekrar_modu = str(veri.get("tekrar_modu") or "normal")
                mod_harita = {
                    "loop": wavelink.QueueMode.loop,
                    "loop_all": wavelink.QueueMode.loop_all,
                    "normal": wavelink.QueueMode.normal,
                }
                player.queue.mode = mod_harita.get(tekrar_modu, wavelink.QueueMode.normal)

                ilk_parca = await self._serilestirilmis_parca_coz(mevcut_veri)
                if ilk_parca is None and sira_listesi:
                    while sira_listesi and ilk_parca is None:
                        aday_veri = sira_listesi.pop(0)
                        ilk_parca = await self._serilestirilmis_parca_coz(aday_veri)
                        if ilk_parca is not None:
                            mevcut_veri = aday_veri

                if ilk_parca is None:
                    await self._oturum_sil_guvenli(guild_id)
                    continue

                ham_isteyen = mevcut_veri.get("isteyen_id")
                isteyen_id = (
                    int(ham_isteyen)
                    if isinstance(ham_isteyen, int) and not isinstance(ham_isteyen, bool)
                    else None
                )
                if bool(mevcut_veri.get("radyo_mu")):
                    player.oto_calma = False
                    player.autoplay = wavelink.AutoPlayMode.partial
                if isteyen_id:
                    player.isteyen_kaydet(ilk_parca, isteyen_id)

                player.on_hazir_oto_temizle()
                player._kurtarma_sayaci += 1
                hazir_ilk = await self.parca_hazirla(
                    ilk_parca, player=player, isteyen_id=isteyen_id
                )
                await player.play(hazir_ilk, replace=True)

                # Konumu geri sar (canlı yayın değilse ve 5sn..süre-5sn aralığındaysa)
                konum_ms = max(0, int(veri.get("konum_ms") or 0))
                bilgi_ilk = parca_bilgisi_cikar(hazir_ilk)
                sure_ms = int(bilgi_ilk.sure_ms or mevcut_veri.get("sure_ms") or 0)
                if (
                    not bilgi_ilk.canli_mi
                    and not bool(mevcut_veri.get("canli_mi"))
                    and not bool(mevcut_veri.get("radyo_mu"))
                    and sure_ms > 10_000
                    and 5_000 <= konum_ms < sure_ms - 5_000
                ):
                    try:
                        await player.seek(konum_ms)
                    except (wavelink.WavelinkException, Exception) as hata:  # noqa: BLE001
                        logger.debug("Kurtarma konuma sarma uyarısı (%d): %s", guild_id, hata)

                # Aktif DSP filtresini geri yükle
                aktif_filtre = str(veri.get("aktif_filtre") or "kapali")
                if aktif_filtre != "kapali" and filtre_ad_coz(aktif_filtre):
                    try:
                        await self.filtre_uygula(player, aktif_filtre)
                    except (ValueError, wavelink.WavelinkException) as hata:
                        logger.debug("Kurtarma DSP filtresi uygulanamadı (%d): %s", guild_id, hata)

                # Çapa parça mevcut parçayla aynıysa anında kaydet; değilse arka planda çöz
                capa_veri_raw = veri.get("capa_parca")
                capa_veri = capa_veri_raw if isinstance(capa_veri_raw, dict) else None
                if capa_veri is not None:
                    capa_id = str(capa_veri.get("asil_id") or "").strip()
                    ilk_id = str(mevcut_veri.get("asil_id") or bilgi_ilk.asil_id or "").strip()
                    if capa_id and ilk_id and capa_id == ilk_id:
                        player.capa_kaydet(hazir_ilk)
                        capa_veri = None
                else:
                    player.capa_kaydet(hazir_ilk)

                # Kuyruğu ve kalan çapa parçasını arka planda yükle ki müzik anında çalsın
                if sira_listesi or capa_veri is not None:
                    asyncio.create_task(
                        self._oturum_sira_kurtar(player, sira_listesi, capa_veri),
                        name=f"muzik-sira-kurtar-{guild_id}",
                    )
                else:
                    self._siradakini_on_hazirla(player)

                self.panel_guncelle_planla(player, yeni_gonder=True)
                kurtarilan += 1
                logger.info(
                    "Müzik oturumu otomatik kurtarıldı (sunucu=%d, parça=%s, konum=%dms, sıra=%d).",
                    guild_id,
                    bilgi_ilk.baslik[:60],
                    konum_ms,
                    len(sira_listesi),
                )

            # Aktif 7/24 kanallarına otomatik bağlan (kurtarma sırasında bağlanmamış olanlar)
            if not self._ozel_ayar_yuklendi:
                await self._ozel_ayarlari_yukle()
            for guild_id, cfg in list(self._mod_724_bellek.items()):
                if not cfg.get("aktif"):
                    continue
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    continue
                mevcut = self.oynatici_getir(guild)
                if mevcut is not None and mevcut.connected:
                    mevcut.mod_724 = True
                    continue
                ses_id = int(cfg.get("ses_kanal_id") or 0)
                ses_kanali = guild.get_channel(ses_id) if ses_id else None
                if ses_kanali is None or not hasattr(ses_kanali, "connect"):
                    continue
                metin_id = cfg.get("metin_kanal_id")
                player, _ = await self._kanala_baglan_guvenli(guild, ses_kanali, metin_id)
                if player is None:
                    continue
                player.mod_724 = True
                radyo_tur = cfg.get("radyo_tur")
                if radyo_tur and radyo_tur in RADYO_ISTASYONLARI and player.current is None:
                    await self._radyo_baslat(player, str(radyo_tur), 0)
                    self.panel_guncelle_planla(player, yeni_gonder=True)
                logger.info("7/24 ses kanalına otomatik bağlanıldı (sunucu=%d, kanal=%d).", guild_id, ses_id)
        return kurtarilan

    async def _sahibe_dm_uyar(self, anahtar: str, mesaj: str) -> None:
        """Otomatik kurtarma başarısız olduğunda bot sahibine hız-sınırlı (15 dk) tek satır DM uyarısı gönderir."""
        simdi = time.monotonic()
        son = self._dm_soguma.get(anahtar)
        if son is not None and (simdi - son) < DM_UYARI_SOGUMA_SN:
            return

        hedef: Any = None
        try:
            sahip_id = int(os.getenv("BOT_SAHIBI_ID", "0") or 0)
        except ValueError:
            sahip_id = 0

        if sahip_id:
            if hasattr(self.bot, "get_user"):
                hedef = self.bot.get_user(sahip_id)
            if hedef is None and hasattr(self.bot, "fetch_user"):
                try:
                    hedef = await self.bot.fetch_user(sahip_id)
                except (discord.HTTPException, Exception):  # noqa: BLE001
                    hedef = None

        if hedef is None and hasattr(self.bot, "application_info"):
            try:
                app = await self.bot.application_info()
                takim = getattr(app, "team", None)
                if takim is not None and getattr(takim, "owner_id", None):
                    hedef = getattr(takim, "owner", None)
                    if hedef is None and hasattr(self.bot, "get_user"):
                        hedef = self.bot.get_user(takim.owner_id)
                    if hedef is None and hasattr(self.bot, "fetch_user"):
                        try:
                            hedef = await self.bot.fetch_user(takim.owner_id)
                        except (discord.HTTPException, Exception):  # noqa: BLE001
                            hedef = None
                elif getattr(app, "owner", None) is not None:
                    hedef = app.owner
            except (discord.HTTPException, Exception) as hata:  # noqa: BLE001
                logger.debug("Bot sahibi bilgisi alınamadı: %s", hata)

        if hedef is None or not hasattr(hedef, "send"):
            return

        self._dm_soguma[anahtar] = simdi
        tek_satir = " ".join((mesaj or "").splitlines()).strip()[:400]
        try:
            await hedef.send(f"⚠️ **MezarBot Sağlık Uyarısı:** {tek_satir}")
        except (discord.Forbidden, discord.HTTPException):
            pass
        except Exception as hata:  # noqa: BLE001
            logger.debug("Sahip DM uyarısı gönderilemedi (%s): %s", anahtar, hata)

    async def _lavalink_gozcu_dongusu(self) -> None:
        """Sessiz WS kopmalarını (Wavelink 3.5.2 close 1006 bug) tespit edip Lavalink'i otomatik yeniler."""
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await asyncio.sleep(LAVALINK_GOZCU_ARALIK_SN)
                if self.bot.is_closed():
                    return
                if not self._dugum_hazir_mi():
                    logger.warning(
                        "Lavalink WS sağlık kontrolü başarısız (ölü oturum/soket); otomatik yeniden bağlanılıyor..."
                    )
                    kurtarildi = await self._lavalink_yeniden_baglan()
                    if not kurtarildi or not self._dugum_hazir_mi():
                        await self._sahibe_dm_uyar(
                            "lavalink_kopma",
                            f"Lavalink düğümü ({LAVALINK_URI}) otomatik yeniden bağlanma sonrası kurtarılamadı.",
                        )
            except asyncio.CancelledError:
                return
            except Exception as hata:  # noqa: BLE001
                logger.warning("Lavalink gözcü döngüsü hatası: %s", hata)

    async def _lavalink_yeniden_baglan(self) -> bool:
        """Ölü/zombi Lavalink düğümlerini kapatıp temiz yeni oturumla bağlanır."""
        return await self._lavalink_baglan(zorla=True)

    async def _lavalink_baglan(self, *, zorla: bool = False) -> bool:
        if hasattr(self.bot, "wait_until_ready"):
            await self.bot.wait_until_ready()
        async with self._lavalink_kilit:
            if not zorla and self._dugum_hazir_mi():
                self._node_baglandi = True
                return True

            parola = lavalink_parolasi_oku()
            if not parola:
                logger.error("Lavalink parolası bulunamadı; müzik düğümü bağlanamıyor.")
                self._node_baglandi = False
                return False

            mevcut_dugumler = list(wavelink.Pool.nodes.values())
            if mevcut_dugumler:
                logger.info(
                    "Mevcut ölü/eski Lavalink düğümleri kapatılıyor (%d adet)...",
                    len(mevcut_dugumler),
                )
                for eski in mevcut_dugumler:
                    try:
                        await eski.close(eject=True)
                    except TypeError:
                        try:
                            await eski.close()
                        except Exception:  # noqa: BLE001
                            pass
                    except Exception as hata:  # noqa: BLE001
                        logger.debug("Eski Lavalink düğümü kapatılırken hata: %s", hata)
                havuz_map = getattr(wavelink.Pool, "_Pool__nodes", None)
                if isinstance(havuz_map, dict) and havuz_map:
                    havuz_map.clear()

            dugum = wavelink.Node(
                identifier="mezar-lavalink-1",
                uri=LAVALINK_URI,
                password=parola,
                inactive_player_timeout=BOS_AYRILMA_SURESI_SN,
            )
            try:
                await wavelink.Pool.connect(nodes=[dugum], client=self.bot, cache_capacity=128)
            except (wavelink.WavelinkException, OSError, TimeoutError) as hata:
                logger.error("Lavalink bağlantısı kurulamadı: %s", hata)
                self._node_baglandi = False
                return False

            # Ready olayı ve session_id gelene kadar kısa süre bekle.
            bitis = time.monotonic() + LAVALINK_HAZIR_BEKLEME_SN
            while time.monotonic() < bitis:
                if self._dugum_hazir_mi():
                    self._node_baglandi = True
                    logger.info("Lavalink v4 bağlantısı hazır (%s).", LAVALINK_URI)
                    return True
                await asyncio.sleep(0.1)

            hazir = self._dugum_hazir_mi()
            self._node_baglandi = hazir
            if not hazir:
                logger.warning("Lavalink düğümü bağlandı ancak session_id henüz hazır değil (%s).", LAVALINK_URI)
            return hazir

    def _dugum_hazir_mi(self) -> bool:
        return any(_dugum_canli_mi(n) for n in wavelink.Pool.nodes.values())

    async def _dis_kaynak_kopru_coz(
        self,
        baslik: str,
        sanatci: str,
        *,
        sure_ms: int = 0,
        isrc: str = "",
    ) -> wavelink.Playable | None:
        """Spotify/Deezer parçasını ISRC + kesin süre + anti-remix puanlamasıyla YouTube stüdyo kaydına köprüler."""
        return await isrc_veya_studyo_ara(
            baslik,
            sanatci,
            sure_ms=sure_ms,
            isrc=isrc,
            zaman_asimi=8.0,
        )

    async def _spotify_kopru_coz(
        self, baslik: str, sanatci: str
    ) -> wavelink.Playable | None:
        """Geriye dönük uyumlu Spotify köprü sarmalayıcısı."""
        return await self._dis_kaynak_kopru_coz(baslik, sanatci)

    async def _deezer_parca_koprule(
        self, d: DeezerParca
    ) -> wavelink.Playable | None:
        """Tek bir Deezer parçasını kesin stüdyo eşleşmeli oynanabilir parçaya köprüler."""
        kopru = await self._dis_kaynak_kopru_coz(
            d.baslik,
            d.sanatci,
            sure_ms=d.sure_ms,
            isrc=d.isrc,
        )
        if kopru is None:
            return None
        kopru_bilgi = parca_bilgisi_cikar(kopru)
        yt_vid = (
            youtube_video_id_cikar(kopru_bilgi.asil_id)
            or youtube_video_id_cikar(kopru.uri)
            or youtube_video_id_cikar(kopru.identifier)
        )
        _ekstra_ayarla(
            kopru,
            {
                **_ekstra_dict(kopru),
                "asil_baslik": d.baslik,
                "asil_sanatci": d.sanatci,
                "asil_sure_ms": d.sure_ms or kopru_bilgi.sure_ms,
                "asil_url": d.url or kopru_bilgi.url,
                "asil_kapak": d.kapak_url or kopru_bilgi.kapak_url,
                "asil_isrc": d.isrc,
                "asil_id": yt_vid or kopru_bilgi.asil_id,
                "spotify_kopru_denendi": True,
            },
        )
        return kopru

    async def _deezer_arka_plan_yukle(
        self,
        player: MezarOynatici,
        kalanlar: list[DeezerParca],
        user_id: int,
    ) -> None:
        semafor = asyncio.Semaphore(3)

        async def _coz(d: DeezerParca) -> wavelink.Playable | None:
            async with semafor:
                return await self._deezer_parca_koprule(d)

        try:
            for i in range(0, len(kalanlar), 3):
                if not player.connected:
                    return
                grup = kalanlar[i : i + 3]
                sonuclar = await asyncio.gather(*(_coz(d) for d in grup), return_exceptions=True)
                eklendi = False
                for sonuc in sonuclar:
                    if not player.connected:
                        return
                    if isinstance(sonuc, wavelink.Playable):
                        player.isteyen_kaydet(sonuc, user_id)
                        await player.queue.put_wait(sonuc)
                        eklendi = True
                if eklendi:
                    self._siradakini_on_hazirla(player)
                    self.panel_guncelle_planla(player)
        except asyncio.CancelledError:
            return
        except Exception as hata:  # noqa: BLE001
            logger.debug("Deezer arka plan yükleme hatası: %s", hata)
        finally:
            if player._liste_yukleme_gorevi is asyncio.current_task():
                player._liste_yukleme_gorevi = None

    async def _deezer_sorgu_isle(
        self,
        player: MezarOynatici,
        url: str,
        user_id: int,
    ) -> tuple[str, str, int, wavelink.Playable, bool] | None:
        """
        Deezer parça/albüm/playlist URL'sini yükler, ilk oynanabilir parçayı hemen
        başlatır veya sıraya ekler; kalan liste parçalarını arka planda sıraya aktarır.
        Dönüş: (tur, liste_adi, toplam_parca, ilk_parca, hemen_baslatildi_mi) veya None.
        """
        yuklenen = await deezer_link_yukle(url, limit=40)
        if not yuklenen:
            return None
        tur, ad, parcalar = yuklenen
        if not parcalar:
            return None

        ilk_secim: wavelink.Playable | None = None
        ilk_indeks = 0
        for idx, d in enumerate(parcalar[:5]):
            kopru = await self._deezer_parca_koprule(d)
            if kopru is not None:
                ilk_secim = kopru
                ilk_indeks = idx
                break
        if ilk_secim is None:
            return None

        hemen_baslat = not player.playing and not player.paused and player.current is None
        player.isteyen_kaydet(ilk_secim, user_id)
        player.capa_kaydet(ilk_secim)
        player.on_hazir_oto_temizle()

        if hemen_baslat:
            player._kurtarma_sayaci += 1
            hazir_ilk = await self.parca_hazirla(ilk_secim, player=player, isteyen_id=user_id)
            await player.play(hazir_ilk)
            ilk_sonuc = hazir_ilk
        else:
            await player.queue.put_wait(ilk_secim)
            ilk_sonuc = ilk_secim

        kalanlar = parcalar[ilk_indeks + 1 :]
        if tur in ("album", "playlist") and kalanlar:
            player.liste_yukleme_iptal()
            player._liste_yukleme_gorevi = asyncio.create_task(
                self._deezer_arka_plan_yukle(player, kalanlar, user_id),
                name=f"deezer-liste-{player.guild.id if player.guild else 0}",
            )

        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player, yeni_gonder=hemen_baslat)
        return (tur, ad, len(parcalar), ilk_sonuc, hemen_baslat)

    async def _yas_kisitli_alternatif_bul(
        self,
        yt_vid: str,
        asil_baslik: str,
        asil_sanatci: str,
    ) -> wavelink.Playable | None:
        """Tüm yt-dlp profillerinin engellediği 18+ YouTube videosu için oEmbed + stüdyo alternatif bulur."""
        oembed = await youtube_oembed_coz(yt_vid)
        if oembed and _gecerli_baslik(oembed[0]):
            arama_baslik, arama_sanatci = oembed
        else:
            arama_baslik, arama_sanatci = asil_baslik, asil_sanatci
        if not _gecerli_baslik(arama_baslik):
            return None

        alt_sorgu = sorgu_temizle(arama_baslik, arama_sanatci)
        if not alt_sorgu:
            return None
        alt_sonuc = await parca_ara(
            alt_sorgu,
            kaynaklar=("ytmsearch", "spsearch", "ytsearch"),
            zaman_asimi=8.0,
        )
        if not alt_sonuc:
            return None
        ham_adaylar = list(alt_sonuc.tracks) if isinstance(alt_sonuc, wavelink.Playlist) else list(alt_sonuc)
        adaylar = [
            a
            for a in ham_adaylar
            if getattr(a, "identifier", None) != yt_vid
            and youtube_video_id_cikar(getattr(a, "uri", None)) != yt_vid
        ]
        return en_iyi_parca_sec(adaylar, alt_sorgu)

    async def _evrensel_url_parca_yukle(self, url: str) -> wavelink.Playable | None:
        """Herhangi bir genel HTTP(S) ses/video bağlantısını /u/ yerel vekil parçası olarak yükler."""
        if not self.yt_akisi.hazir:
            return None
        medya = await self.yt_akisi.url_cozumle(url)
        if medya is None:
            return None
        vekil_url = self.yt_akisi.url_akis_url(medya.anahtar)
        vekil_sonuc = await parca_ara(vekil_url, zaman_asimi=18.0, oembed_yedek=False)
        if not vekil_sonuc:
            return None
        vekil_parca = (
            vekil_sonuc.tracks[0]
            if isinstance(vekil_sonuc, wavelink.Playlist)
            else vekil_sonuc[0]
        )
        yt_vid = youtube_video_id_cikar(medya.kaynak_url) or youtube_video_id_cikar(url)
        _ekstra_ayarla(
            vekil_parca,
            {
                **_ekstra_dict(vekil_parca),
                "asil_baslik": medya.baslik,
                "asil_sanatci": medya.sanatci,
                "asil_sure_ms": medya.sure_ms,
                "asil_url": medya.kaynak_url,
                "asil_kapak": medya.kapak_url,
                "asil_canli_mi": medya.canli_mi,
                "asil_id": yt_vid or f"u:{medya.anahtar}",
                "evrensel_vekil": True,
                "evrensel_cikarici": medya.cikarici,
                "yt_vekil_denendi": True,
                "dogrudan_url": True,
            },
        )
        return vekil_parca

    async def _sorgu_yukle(
        self, sarki: str, *, zaman_asimi: float = 8.0
    ) -> wavelink.Search:
        """
        Metin aramasını ve tüm genel URL türlerini (Spotify, YouTube, SoundCloud, Bandcamp,
        Twitch, Vimeo, TikTok, Instagram, X, Reddit, doğrudan MP3/MP4/HLS) SSRF korumalı olarak çözer.
        """
        temiz = (sarki or "").strip()
        if not temiz:
            return []

        if not url_mi(temiz):
            return await parca_ara(temiz, zaman_asimi=zaman_asimi)

        # 1. Spotify URL -> Lavalink LavaSrc (parca_hazirla ISRC stüdyo köprüsünü uygular)
        if _spotify_url_mi(temiz):
            return await parca_ara(temiz, zaman_asimi=zaman_asimi, oembed_yedek=False)

        # 2. YouTube URL -> birebir video koruması (Shorts/live/müzik dışı klip dahil)
        if _youtube_url_mi(temiz):
            hedef = url_temizle(temiz)
            yt_vid = youtube_video_id_cikar(hedef)
            gercek_liste = _gercek_yt_playlist_mi(hedef)
            sonuc = await parca_ara(hedef, zaman_asimi=zaman_asimi, oembed_yedek=False)
            if sonuc:
                if not isinstance(sonuc, wavelink.Playlist):
                    for p in sonuc:
                        _ekstra_ayarla(p, {**_ekstra_dict(p), "dogrudan_url": True})
                return sonuc
            if yt_vid and not gercek_liste:
                evrensel = await self._evrensel_url_parca_yukle(hedef)
                if evrensel is not None:
                    return [evrensel]
                return await parca_ara(hedef, zaman_asimi=zaman_asimi, oembed_yedek=True)
            return []

        # 3. Diğer tüm HTTP(S) bağlantıları: Lavalink ve yt-dlp öncesi sıkı SSRF kontrolü
        if not await asyncio.to_thread(guvenli_genel_url_mi, temiz):
            logger.warning("SSRF koruması genel olmayan URL'yi engelledi: %s", temiz[:120])
            return []

        yerel_destekli = _lavalink_yerel_url_mi(temiz)
        if yerel_destekli:
            sonuc = await parca_ara(temiz, zaman_asimi=zaman_asimi, oembed_yedek=False)
            if sonuc:
                if not isinstance(sonuc, wavelink.Playlist):
                    for p in sonuc:
                        _ekstra_ayarla(p, {**_ekstra_dict(p), "dogrudan_url": True})
                return sonuc

        evrensel = await self._evrensel_url_parca_yukle(temiz)
        if evrensel is not None:
            return [evrensel]

        if not yerel_destekli:
            sonuc = await parca_ara(temiz, zaman_asimi=min(zaman_asimi, 6.0), oembed_yedek=False)
            if sonuc:
                if not isinstance(sonuc, wavelink.Playlist):
                    for p in sonuc:
                        _ekstra_ayarla(p, {**_ekstra_dict(p), "dogrudan_url": True})
                return sonuc

        return []

    async def parca_hazirla(
        self,
        parca: wavelink.Playable,
        *,
        player: MezarOynatici | None = None,
        isteyen_id: int | None = None,
    ) -> wavelink.Playable:
        """
        Parçayı oynatma öncesi hazırlar:
        - Canlı radyo istasyonlarına ve /u/ evrensel vekil parçalarına dokunmaz (yeniden köprülemez).
        - Spotify parçalarını en iyi YouTube stüdyo karşılığına köprüler (orijinal metaveri korunur).
        - YouTube ID'lerini RAM / 5 GB Opus Kasası üzerinden ön-çözümler (0.09 ms önbellek isabeti).
        - Tekil YouTube videosu doğrudan çözülemezse önce /u/ evrensel vekilini (Shorts/live/ffmpeg),
          o da başarısız olursa 18+ oEmbed + alternatif stüdyo aramasını dener.
        """
        ekstra = _ekstra_dict(parca)
        bilgi = parca_bilgisi_cikar(parca)
        asil_baslik = bilgi.baslik
        asil_sanatci = bilgi.sanatci
        asil_sure_ms = bilgi.sure_ms
        asil_url = bilgi.url
        asil_kapak = (
            bilgi.kapak_url
            or str(ekstra.get("asil_kapak") or getattr(parca, "artwork", "") or "").strip()
        )

        # Canlı 24/7 radyo: YouTube vekiline veya Spotify köprüsüne girme.
        if ekstra.get("radyo_mu"):
            _ekstra_ayarla(
                parca,
                {
                    **ekstra,
                    "asil_baslik": asil_baslik,
                    "asil_sanatci": asil_sanatci,
                    "asil_sure_ms": 0,
                    "asil_url": asil_url,
                    "asil_kapak": asil_kapak,
                    "radyo_mu": True,
                },
            )
            if player is not None and isteyen_id:
                player.isteyen_kaydet(parca, isteyen_id)
            return parca

        # Evrensel /u/ vekil parçaları: asla başka parçayla değiştirme veya yeniden köprüleme.
        if _evrensel_vekil_mi(parca, ekstra):
            _ekstra_ayarla(
                parca,
                {
                    **ekstra,
                    "asil_baslik": asil_baslik,
                    "asil_sanatci": asil_sanatci,
                    "asil_sure_ms": asil_sure_ms,
                    "asil_url": asil_url,
                    "asil_kapak": asil_kapak,
                    "asil_canli_mi": bilgi.canli_mi,
                    "evrensel_vekil": True,
                    "yt_vekil_denendi": True,
                    "dogrudan_url": True,
                },
            )
            if player is not None and isteyen_id:
                player.isteyen_kaydet(parca, isteyen_id)
            return parca

        hedef_parca = parca
        yt_vid = (
            youtube_video_id_cikar(bilgi.asil_id)
            or youtube_video_id_cikar(asil_url)
            or youtube_video_id_cikar(parca.identifier)
        )
        orijinal_istenen_id = str(ekstra.get("istenen_id") or bilgi.asil_id or yt_vid or "")

        # Spotify köprüsü: ISRC + kesin süre + stüdyo eşleşmesiyle orijinal metaveriyi koruyarak YouTube'a bağla.
        if _spotify_parca_mi(parca, asil_url) and not ekstra.get("spotify_kopru_denendi"):
            ekstra["spotify_kopru_denendi"] = True
            parca_isrc = str(getattr(parca, "isrc", "") or ekstra.get("asil_isrc") or "").strip().upper()
            if parca_isrc:
                ekstra["asil_isrc"] = parca_isrc
            kopru = await self._dis_kaynak_kopru_coz(
                asil_baslik,
                asil_sanatci,
                sure_ms=asil_sure_ms,
                isrc=parca_isrc,
            )
            if kopru is not None:
                kopru_bilgi = parca_bilgisi_cikar(kopru)
                yt_vid = (
                    youtube_video_id_cikar(kopru_bilgi.asil_id)
                    or youtube_video_id_cikar(kopru.uri)
                    or youtube_video_id_cikar(kopru.identifier)
                )
                if not asil_kapak:
                    asil_kapak = kopru_bilgi.kapak_url or str(getattr(kopru, "artwork", "") or "").strip()
                hedef_parca = kopru
                if not yt_vid:
                    _ekstra_ayarla(
                        hedef_parca,
                        {
                            **ekstra,
                            "asil_baslik": asil_baslik,
                            "asil_sanatci": asil_sanatci,
                            "asil_sure_ms": asil_sure_ms or kopru_bilgi.sure_ms,
                            "asil_url": asil_url or kopru_bilgi.url,
                            "asil_kapak": asil_kapak,
                            "istenen_id": orijinal_istenen_id,
                            "spotify_kopru_denendi": True,
                        },
                    )
                    if player is not None and isteyen_id:
                        player.isteyen_kaydet(hedef_parca, isteyen_id)
                    return hedef_parca

        if yt_vid and not asil_kapak:
            asil_kapak = f"https://i.ytimg.com/vi/{yt_vid}/hqdefault.jpg"

        if yt_vid and not ekstra.get("yt_vekil_denendi") and self.yt_akisi.hazir:
            cozuldu = await self.yt_akisi.cozumle(yt_vid)
            alt_kullanildi = False

            # Canlı yayın / ffmpeg gerektiren YT videolarında önce AYNI videoyu /u/ evrensel motorla aç.
            if not cozuldu:
                yt_watch_url = f"https://www.youtube.com/watch?v={yt_vid}"
                evrensel_yt = await self._evrensel_url_parca_yukle(yt_watch_url)
                if evrensel_yt is not None:
                    ev_ekstra = _ekstra_dict(evrensel_yt)
                    _ekstra_ayarla(
                        evrensel_yt,
                        {
                            **ekstra,
                            **ev_ekstra,
                            "asil_baslik": asil_baslik if _gecerli_baslik(asil_baslik) else ev_ekstra.get("asil_baslik", ""),
                            "asil_sanatci": asil_sanatci or ev_ekstra.get("asil_sanatci", ""),
                            "asil_sure_ms": asil_sure_ms or ev_ekstra.get("asil_sure_ms", 0),
                            "asil_url": asil_url or yt_watch_url,
                            "asil_id": yt_vid,
                            "asil_kapak": asil_kapak or ev_ekstra.get("asil_kapak", ""),
                            "istenen_id": orijinal_istenen_id or yt_vid,
                            "evrensel_vekil": True,
                            "yt_vekil_denendi": True,
                        },
                    )
                    if player is not None and isteyen_id:
                        player.isteyen_kaydet(evrensel_yt, isteyen_id)
                    return evrensel_yt

            # Katı 18+ engel: oEmbed -> alternatif stüdyo kaydı bul ve yt_akisi ile ön-çözümle.
            if not cozuldu:
                logger.info("YouTube videosu çözümlenemedi (%s), alternatif aranıyor...", yt_vid)
                if player is not None and yt_vid not in player._calinan_idler:
                    player._calinan_idler.append(yt_vid)
                alt_parca = await self._yas_kisitli_alternatif_bul(yt_vid, asil_baslik, asil_sanatci)
                if alt_parca is not None:
                    alt_bilgi = parca_bilgisi_cikar(alt_parca)
                    alt_vid = (
                        youtube_video_id_cikar(alt_bilgi.asil_id)
                        or youtube_video_id_cikar(alt_parca.uri)
                        or youtube_video_id_cikar(alt_parca.identifier)
                    )
                    if not _gecerli_baslik(asil_baslik) and _gecerli_baslik(alt_bilgi.baslik):
                        asil_baslik = alt_bilgi.baslik
                        asil_sanatci = alt_bilgi.sanatci
                    if not asil_sure_ms and alt_bilgi.sure_ms:
                        asil_sure_ms = alt_bilgi.sure_ms
                    if not asil_kapak and alt_bilgi.kapak_url:
                        asil_kapak = alt_bilgi.kapak_url

                    if alt_vid:
                        alt_cozuldu = await self.yt_akisi.cozumle(alt_vid)
                        if alt_cozuldu:
                            logger.info(
                                "18+ / kısıtlı video alternatife yönlendirildi: %s -> %s (%s)",
                                yt_vid,
                                alt_vid,
                                asil_baslik[:60],
                            )
                            yt_vid = alt_vid
                            cozuldu = True
                            alt_kullanildi = True
                            if not asil_kapak:
                                asil_kapak = f"https://i.ytimg.com/vi/{alt_vid}/hqdefault.jpg"
                        else:
                            hedef_parca = alt_parca
                    else:
                        # Spotify gibi YouTube dışı alternatif bulundu: doğrudan Lavalink'e bırak.
                        _ekstra_ayarla(
                            alt_parca,
                            {
                                **ekstra,
                                "asil_baslik": asil_baslik,
                                "asil_sanatci": asil_sanatci,
                                "asil_sure_ms": asil_sure_ms,
                                "asil_url": alt_bilgi.url or asil_url,
                                "asil_id": alt_bilgi.asil_id,
                                "asil_kapak": asil_kapak,
                                "istenen_id": orijinal_istenen_id,
                                "yt_vekil_denendi": True,
                            },
                        )
                        if player is not None and isteyen_id:
                            player.isteyen_kaydet(alt_parca, isteyen_id)
                        return alt_parca

            if cozuldu and yt_vid:
                vekil_url = self.yt_akisi.akis_url(yt_vid)
                vekil_sonuc = await parca_ara(vekil_url, zaman_asimi=18.0, oembed_yedek=False)
                if vekil_sonuc:
                    vekil_parca = (
                        vekil_sonuc.tracks[0]
                        if isinstance(vekil_sonuc, wavelink.Playlist)
                        else vekil_sonuc[0]
                    )
                    yeni_url = (
                        asil_url
                        if (asil_url and not alt_kullanildi)
                        else f"https://www.youtube.com/watch?v={yt_vid}"
                    )
                    yeni_ekstra = {
                        **ekstra,
                        "asil_baslik": asil_baslik,
                        "asil_sanatci": asil_sanatci,
                        "asil_sure_ms": asil_sure_ms,
                        "asil_url": yeni_url,
                        "asil_id": yt_vid,
                        "asil_kapak": asil_kapak,
                        "istenen_id": orijinal_istenen_id or yt_vid,
                        "yt_vekil_denendi": True,
                    }
                    _ekstra_ayarla(vekil_parca, yeni_ekstra)
                    if player is not None and isteyen_id:
                        player.isteyen_kaydet(vekil_parca, isteyen_id)
                    return vekil_parca

        # Vekil kullanılmadıysa da temiz kimliği ve kapağı kilitle.
        kilit_ekstra: dict[str, object] = {
            **ekstra,
            "asil_baslik": asil_baslik,
            "asil_sanatci": asil_sanatci,
            "asil_sure_ms": asil_sure_ms,
            "asil_url": asil_url or (f"https://www.youtube.com/watch?v={yt_vid}" if yt_vid else ""),
            "asil_kapak": asil_kapak,
            "istenen_id": orijinal_istenen_id,
        }
        if yt_vid:
            kilit_ekstra["asil_id"] = yt_vid
        _ekstra_ayarla(hedef_parca, kilit_ekstra)
        if player is not None and isteyen_id:
            player.isteyen_kaydet(hedef_parca, isteyen_id)
        return hedef_parca

    def siradakini_on_hazirla(self, player: MezarOynatici) -> None:
        self._siradakini_on_hazirla(player)

    def _siradakini_on_hazirla(self, player: MezarOynatici) -> None:
        """
        Sırada parça varsa sonraki 2 YouTube ID'sini ön-ısıtır.
        Sıra boşsa ve otomatik çalma açıksa (canlı radyo değilse), arka planda bir sonraki
        benzer parçayı önceden seçip akışını ısıtır (< 0.2s geçiş).
        """
        if not player.connected or not self.yt_akisi.hazir:
            return

        if not player.queue.is_empty:
            idler: list[str] = []
            for p in list(player.queue)[:ON_ISITMA_ADEDI]:
                bilgi = parca_bilgisi_cikar(p)
                vid = (
                    youtube_video_id_cikar(bilgi.asil_id)
                    or youtube_video_id_cikar(bilgi.url)
                    or youtube_video_id_cikar(getattr(p, "identifier", None))
                )
                if vid and vid not in idler:
                    idler.append(vid)
            if idler:
                self.yt_akisi.on_hazirla(*idler)
            return

        if not player.oto_calma or player.radyo_aktif_mi() or player.current is None:
            return

        if player._on_hazir_oto_parca is not None:
            return
        if player._on_hazir_oto_gorev is not None and not player._on_hazir_oto_gorev.done():
            return

        surum = player._on_hazir_oto_surum
        son_parca = player.current
        player._on_hazir_oto_gorev = asyncio.create_task(
            self._oto_on_hazirla_gorev(player, son_parca, surum),
            name=f"muzik-oto-on-isit-{player.guild.id if player.guild else 0}",
        )

    async def _oto_on_hazirla_gorev(
        self, player: MezarOynatici, son_parca: wavelink.Playable, surum: int
    ) -> None:
        try:
            son_bilgi = parca_bilgisi_cikar(son_parca)
            son_ekstra = _ekstra_dict(son_parca)
            son_url = son_bilgi.url or str(son_ekstra.get("asil_url") or "")
            tohum_parca = son_parca
            if son_bilgi.canli_mi or muzik_disi_mi(son_bilgi.baslik, son_bilgi.sanatci, son_url):
                if player._oto_capa_parca is None:
                    return
                tohum_parca = player._oto_capa_parca

            gorulen_idler = set(player._calinan_idler)
            if son_bilgi.asil_id:
                gorulen_idler.add(son_bilgi.asil_id)
            gorulen_basliklar = set(player._calinan_basliklar)
            son_anahtar = baslik_anahtari(son_bilgi.baslik)
            if son_anahtar:
                gorulen_basliklar.add(son_anahtar)

            secilen = await benzer_parca_oner(
                tohum_parca,
                gorulen_idler=gorulen_idler,
                gorulen_basliklar=gorulen_basliklar,
                capa_parca=player._oto_capa_parca,
                son_sanatcilar=tuple(player._calinan_sanatcilar),
            )
            if (
                secilen is None
                or not player.connected
                or not player.oto_calma
                or not player.queue.is_empty
                or player.radyo_aktif_mi()
                or player._on_hazir_oto_surum != surum
            ):
                return

            secilen_bilgi = parca_bilgisi_cikar(secilen)
            secilen_ekstra = _ekstra_dict(secilen)
            if _spotify_parca_mi(secilen, secilen_bilgi.url) and not secilen_ekstra.get("spotify_kopru_denendi"):
                secilen_isrc = str(getattr(secilen, "isrc", "") or secilen_ekstra.get("asil_isrc") or "").strip().upper()
                kopru = await self._dis_kaynak_kopru_coz(
                    secilen_bilgi.baslik,
                    secilen_bilgi.sanatci,
                    sure_ms=secilen_bilgi.sure_ms,
                    isrc=secilen_isrc,
                )
                if kopru is not None:
                    kopru_bilgi = parca_bilgisi_cikar(kopru)
                    yt_vid = (
                        youtube_video_id_cikar(kopru_bilgi.asil_id)
                        or youtube_video_id_cikar(kopru.uri)
                        or youtube_video_id_cikar(kopru.identifier)
                    )
                    _ekstra_ayarla(
                        kopru,
                        {
                            "asil_baslik": secilen_bilgi.baslik,
                            "asil_sanatci": secilen_bilgi.sanatci,
                            "asil_sure_ms": secilen_bilgi.sure_ms or kopru_bilgi.sure_ms,
                            "asil_url": secilen_bilgi.url or kopru_bilgi.url,
                            "asil_kapak": secilen_bilgi.kapak_url or kopru_bilgi.kapak_url,
                            "asil_isrc": secilen_isrc,
                            "asil_id": yt_vid or kopru_bilgi.asil_id,
                            "spotify_kopru_denendi": True,
                        },
                    )
                    secilen = kopru
                    secilen_bilgi = parca_bilgisi_cikar(secilen)

            if player._on_hazir_oto_surum != surum or not player.connected or not player.queue.is_empty:
                return

            player._on_hazir_oto_parca = secilen
            vid = (
                youtube_video_id_cikar(secilen_bilgi.asil_id)
                or youtube_video_id_cikar(secilen_bilgi.url)
                or youtube_video_id_cikar(getattr(secilen, "identifier", None))
            )
            if vid:
                self.yt_akisi.on_hazirla(vid)
                logger.debug("Oto-çalma ön-ısıtıldı: %s (%s)", secilen_bilgi.baslik[:50], vid)
        except asyncio.CancelledError:
            return
        except Exception as hata:  # noqa: BLE001
            logger.debug("Oto-çalma ön-hazırlama hatası: %s", hata)
        finally:
            if player._on_hazir_oto_surum == surum:
                player._on_hazir_oto_gorev = None

    async def _oto_parca_sec_ve_cal(
        self, player: MezarOynatici, son_parca: wavelink.Playable
    ) -> bool:
        """Ön-ısıtılan otomatik çalma adayı uygunsa anında çalar, yoksa benzer_parca_oner ile seçer."""
        if not player.connected or not player.oto_calma or not player.queue.is_empty:
            return False
        if player.radyo_aktif_mi():
            return False

        son_bilgi = parca_bilgisi_cikar(son_parca)
        son_ekstra = _ekstra_dict(son_parca)
        son_url = son_bilgi.url or str(son_ekstra.get("asil_url") or "")
        tohum_parca = son_parca
        muzik_disi_son = bool(
            son_bilgi.canli_mi or muzik_disi_mi(son_bilgi.baslik, son_bilgi.sanatci, son_url)
        )
        if muzik_disi_son:
            if player._oto_capa_parca is None:
                return False
            tohum_parca = player._oto_capa_parca
        else:
            player.gecmis_anahtar_kaydet(son_parca)

        gorulen_idler = set(player._calinan_idler)
        if son_bilgi.asil_id:
            gorulen_idler.add(son_bilgi.asil_id)
        gorulen_basliklar = set(player._calinan_basliklar)
        son_anahtar = baslik_anahtari(son_bilgi.baslik)
        if son_anahtar:
            gorulen_basliklar.add(son_anahtar)

        islem_id = player._kurtarma_sayaci + 1
        player._kurtarma_sayaci = islem_id

        secilen: wavelink.Playable | None = None
        on_hazir = player._on_hazir_oto_parca
        player._on_hazir_oto_parca = None
        if on_hazir is not None:
            aday_bilgi = parca_bilgisi_cikar(on_hazir)
            aday_anahtar = baslik_anahtari(aday_bilgi.baslik)
            if (
                (not aday_bilgi.asil_id or aday_bilgi.asil_id not in gorulen_idler)
                and (not aday_anahtar or aday_anahtar not in gorulen_basliklar)
                and not aday_bilgi.canli_mi
            ):
                secilen = on_hazir

        if secilen is None:
            secilen = await benzer_parca_oner(
                tohum_parca,
                gorulen_idler=gorulen_idler,
                gorulen_basliklar=gorulen_basliklar,
                capa_parca=player._oto_capa_parca,
                son_sanatcilar=tuple(player._calinan_sanatcilar),
            )

        if secilen is None:
            return False
        if (
            not player.connected
            or not player.oto_calma
            or not player.queue.is_empty
            or player._kurtarma_sayaci != islem_id
        ):
            return False

        hazir = await self.parca_hazirla(secilen, player=player)
        if (
            not player.connected
            or not player.oto_calma
            or not player.queue.is_empty
            or player._kurtarma_sayaci != islem_id
        ):
            return False

        player.gecmis_anahtar_kaydet(hazir)
        hazir_bilgi = parca_bilgisi_cikar(hazir)
        await player.play(hazir, replace=True)
        logger.info("Otomatik çalma: %s (önceki: %s)", hazir_bilgi.baslik, son_bilgi.baslik)
        self.panel_guncelle_planla(player)
        return True

    async def sonraki_cal(self, player: MezarOynatici) -> None:
        """Atlama (skip) için sıradaki parçayı vekille başlatır; sıra boşsa ön-ısıtılmış oto-çalma çalışır."""
        onceki = player.current
        player._kurtarma_sayaci += 1
        if hasattr(player, "_atlama_oylari"):
            player._atlama_oylari.clear()
        if hasattr(player, "_gereken_atlama_oyu"):
            player._gereken_atlama_oyu = 0
        if onceki is not None:
            player.gecmise_ekle(onceki)
            player.gecmis_anahtar_kaydet(onceki)
        if not player.queue.is_empty:
            sonraki = player.queue.get()
            isteyen = player.isteyen_getir(sonraki)
            hazir = await self.parca_hazirla(sonraki, player=player, isteyen_id=isteyen)
            await player.play(hazir, replace=True)
            self.panel_guncelle_planla(player)
            return
        if player.oto_calma and onceki is not None and not player.radyo_aktif_mi():
            basladi = await self._oto_parca_sec_ve_cal(player, onceki)
            if basladi:
                return
        player.on_hazir_oto_temizle()
        await player.skip(force=True)
        self.panel_guncelle_planla(player)

    async def filtre_uygula(self, player: MezarOynatici, ad: str) -> str:
        """Lavalink v4 gerçek zamanlı DSP filtresini uygular ve aktif filtre adını kaydeder."""
        anahtar = filtre_ad_coz(ad)
        if anahtar is None:
            raise ValueError(f"Bilinmeyen filtre: {ad!r}")
        filtreler = filtre_olustur(anahtar)
        canli = bool(player.current is not None and parca_bilgisi_cikar(player.current).canli_mi)
        seek_et = bool(player.current is not None and not canli)
        await player.set_filters(filtreler, seek=seek_et)
        player.aktif_filtre = anahtar
        return anahtar

    async def _radyo_yukle(
        self, tur: str
    ) -> tuple[wavelink.Playable, dict[str, object], str] | None:
        """24/7 radyo istasyonunu doğrudan Lavalink HTTP kaynağından (sıfır YouTube) yükler."""
        istasyon = RADYO_ISTASYONLARI[tur]
        urller = cast(tuple[str, ...], istasyon["urller"])
        for url in urller:
            try:
                sonuc = await asyncio.wait_for(
                    wavelink.Playable.search(url, source=None),
                    timeout=8.0,
                )
            except (TimeoutError, wavelink.LavalinkLoadException, wavelink.WavelinkException) as hata:
                logger.warning("Radyo istasyonu yüklenemedi (%s): %s", url, hata)
                continue
            if sonuc:
                parca = sonuc.tracks[0] if isinstance(sonuc, wavelink.Playlist) else sonuc[0]
                return parca, istasyon, url
        return None

    async def _radyo_baslat(
        self, player: MezarOynatici, tur: str, user_id: int
    ) -> tuple[str, str] | None:
        yuklenen = await self._radyo_yukle(tur)
        if yuklenen is None:
            return None
        parca, istasyon, url = yuklenen
        player.oto_calma = False
        player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.autoplay = wavelink.AutoPlayMode.partial
        ad = str(istasyon["ad"])
        sanatci = str(istasyon["sanatci"])
        _ekstra_ayarla(
            parca,
            {
                "asil_baslik": ad,
                "asil_sanatci": sanatci,
                "asil_url": url,
                "asil_sure_ms": 0,
                "asil_kapak": "",
                "radyo_mu": True,
                "radyo_tur": tur,
            },
        )
        player.isteyen_kaydet(parca, user_id)
        await player.play(parca, replace=True)
        return ad, sanatci

    def oynatici_getir(self, guild: discord.Guild | None) -> MezarOynatici | None:
        if guild is None or guild.voice_client is None:
            return None
        if isinstance(guild.voice_client, MezarOynatici):
            return guild.voice_client
        return None

    def panel_guncelle_planla(
        self,
        player: MezarOynatici,
        *,
        yeni_gonder: bool = False,
        bekle_sn: float = 0.0,
    ) -> None:
        self.panel.planla(player, yeni_gonder=yeni_gonder, bekle_sn=bekle_sn)

    async def _dj_izni_var_mi(
        self, member: discord.Member, player: MezarOynatici | None
    ) -> bool:
        if member.guild_permissions.administrator or member.guild_permissions.manage_guild:
            return True
        ayar = await db.muzik_ayar_getir(member.guild.id)
        dj_rol_id = ayar.get("dj_rol_id")
        if not dj_rol_id:
            return True
        if any(rol.id == int(dj_rol_id) for rol in member.roles):
            return True
        if player and player.channel:
            insanlar = [m for m in player.channel.members if not m.bot]
            if len(insanlar) <= 1 and member in insanlar:
                return True
        return False

    async def etkilesim_oynatici_kontrol(
        self, interaction: discord.Interaction, *, dj_gerekli: bool = True
    ) -> MezarOynatici | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return None

        player = self.oynatici_getir(interaction.guild)
        if player is None or not player.connected:
            await hata_gonder(interaction, "muzik_calmiyor")
            return None

        uye_ses = interaction.user.voice
        if uye_ses is None or uye_ses.channel is None:
            await hata_gonder(interaction, "ses_kanali_gerekli")
            return None

        if player.channel and uye_ses.channel.id != player.channel.id:
            await hata_gonder(interaction, "farkli_ses_kanali")
            return None

        if dj_gerekli and not await self._dj_izni_var_mi(interaction.user, player):
            await hata_gonder(interaction, "dj_gerekli")
            return None

        return player

    async def _eski_ses_istemcisini_temizle(
        self, guild: discord.Guild, *, zorla: bool = False
    ) -> None:
        """Kopmuş, farklı tipteki veya takılı kalmış guild.voice_client kalıntısını temizler."""
        vc = getattr(guild, "voice_client", None)
        if vc is None:
            return
        bagli_mi = bool(getattr(vc, "connected", False)) and getattr(vc, "channel", None) is not None
        dugum_canli = _dugum_canli_mi(getattr(vc, "node", None))
        if not zorla and isinstance(vc, MezarOynatici) and bagli_mi and dugum_canli:
            return
        try:
            disconnect = getattr(vc, "disconnect", None)
            if callable(disconnect):
                try:
                    await disconnect(force=True)
                except TypeError:
                    await disconnect()
        except Exception as hata:  # noqa: BLE001
            logger.debug("Eski voice_client disconnect uyarısı (%d): %s", guild.id, hata)
        try:
            cleanup = getattr(vc, "cleanup", None)
            if callable(cleanup):
                cleanup()
        except Exception as hata:  # noqa: BLE001
            logger.debug("Eski voice_client cleanup uyarısı (%d): %s", guild.id, hata)

    async def _kanala_baglan_guvenli(
        self,
        guild: discord.Guild,
        ses_kanali: Any,
        metin_kanal_id: int | None,
    ) -> tuple[MezarOynatici | None, str]:
        """
        Ses kanalına dayanıklı ve yarış-güvenli (sunucu bazlı kilitli) şekilde bağlanır:
        - Aynı anda gelen çift !cal / /cal istekleri birbirinin el sıkışmasını ezmez.
        - Ölü/zombi Lavalink düğümü varsa önce taze oturumla yeniden bağlar.
        - Takılı kalmış `guild.voice_client` varsa connect() öncesi zorla temizler.
        - StageChannel ise konuşma iznini (suppress=False) otomatik talep eder.
        """
        kilit = self._baglanti_kilitleri.setdefault(guild.id, asyncio.Lock())
        async with kilit:
            mevcut = self.oynatici_getir(guild)
            if mevcut is not None and mevcut.connected and self._dugum_hazir_mi():
                if mevcut.channel and mevcut.channel.id == getattr(ses_kanali, "id", None):
                    if metin_kanal_id:
                        mevcut.metin_kanal_id = metin_kanal_id
                    mevcut.bosta_sayaci_iptal()
                    return mevcut, ""

            if not self._dugum_hazir_mi():
                await self._lavalink_baglan()
            if not self._dugum_hazir_mi():
                await self._sahibe_dm_uyar(
                    "ses_baglanti",
                    f"Ses bağlantısı kurulamadı (sunucu={guild.id}): Lavalink düğümü hazır değil.",
                )
                return None, "muzik_sunucu_yok"

            await self._eski_ses_istemcisini_temizle(guild)

            player: MezarOynatici | None = None
            for deneme in range(2):
                try:
                    player = cast(
                        MezarOynatici,
                        await ses_kanali.connect(
                            cls=MezarOynatici,
                            self_deaf=True,
                            timeout=SES_BAGLANTI_ZAMAN_ASIMI_SN,
                        ),
                    )
                    break
                except (
                    wavelink.LavalinkException,
                    wavelink.NodeException,
                    wavelink.ChannelTimeoutException,
                    TimeoutError,
                ) as hata:
                    logger.warning(
                        "Ses bağlantısı başarısız (sunucu=%d, deneme=%d/2): %s",
                        guild.id,
                        deneme + 1,
                        hata,
                    )
                    await self._eski_ses_istemcisini_temizle(guild, zorla=True)
                    if deneme == 0:
                        yenilendi = await self._lavalink_yeniden_baglan()
                        if yenilendi:
                            continue
                    await self._sahibe_dm_uyar(
                        "ses_baglanti",
                        f"Ses kanalına bağlanılamadı (sunucu={guild.id}, kanal={getattr(ses_kanali, 'id', 0)}); yeniden deneme başarısız ({type(hata).__name__}).",
                    )
                    return None, "muzik_sunucu_yok"
                except (
                    discord.Forbidden,
                    discord.ClientException,
                    discord.HTTPException,
                    wavelink.WavelinkException,
                ) as hata:
                    logger.warning("Ses kanalına bağlanılamadı (%d): %s", guild.id, hata)
                    await self._eski_ses_istemcisini_temizle(guild)
                    return None, "bot_yetki_yok"

            if player is None:
                await self._sahibe_dm_uyar(
                    "ses_baglanti",
                    f"Ses kanalına bağlanılamadı (sunucu={guild.id}, kanal={getattr(ses_kanali, 'id', 0)}).",
                )
                return None, "muzik_sunucu_yok"

            if isinstance(ses_kanali, discord.StageChannel) and getattr(guild, "me", None) is not None:
                try:
                    await guild.me.edit(suppress=False)
                except (discord.Forbidden, discord.HTTPException):
                    pass

            player.bosta_sayaci_iptal()
            player.autoplay = wavelink.AutoPlayMode.partial
            if metin_kanal_id:
                player.metin_kanal_id = metin_kanal_id

            ayar = await db.muzik_ayar_getir(guild.id)
            player.mod_724 = bool(ayar.get("mod_724_aktif"))
            ses = int(ayar.get("son_ses") or ayar.get("varsayilan_ses") or 100)
            await player.set_volume(max(1, min(100, ses)))
            return player, ""

    async def baglan_veya_getir(self, interaction: discord.Interaction) -> MezarOynatici | None:
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return None

        uye_ses = interaction.user.voice
        if uye_ses is None or uye_ses.channel is None:
            await hata_gonder(interaction, "ses_kanali_gerekli")
            return None

        mevcut = self.oynatici_getir(interaction.guild)
        if mevcut is not None and mevcut.connected and self._dugum_hazir_mi():
            if mevcut.channel and mevcut.channel.id != uye_ses.channel.id:
                await hata_gonder(interaction, "farkli_ses_kanali")
                return None
            if interaction.channel_id:
                mevcut.metin_kanal_id = interaction.channel_id
            mevcut.bosta_sayaci_iptal()
            return mevcut

        player, hata_kodu = await self._kanala_baglan_guvenli(
            interaction.guild, uye_ses.channel, interaction.channel_id
        )
        if player is None:
            await hata_gonder(interaction, hata_kodu or "bot_yetki_yok")
            return None
        return player

    def bosta_ayrilma_planla(
        self, player: MezarOynatici, sure_sn: int = BOS_AYRILMA_SURESI_SN
    ) -> None:
        self._bosta_ayrilma_planla(player, sure_sn=sure_sn)

    def _bosta_ayrilma_planla(self, player: MezarOynatici, sure_sn: int = BOS_AYRILMA_SURESI_SN) -> None:
        player.bosta_sayaci_iptal()
        sid_bas = player.guild.id if getattr(player, "guild", None) else 0
        if sid_bas and (getattr(player, "mod_724", False) or self._sunucu_724_bilgi(sid_bas) is not None):
            return
        if sid_bas and player.current is None and player.queue.is_empty:
            try:
                asyncio.get_running_loop().create_task(
                    self._oturum_sil_guvenli(sid_bas), name="muzik-oturum-sil-bosta"
                )
            except RuntimeError:
                pass

        async def _bekle_ve_ayril() -> None:
            await asyncio.sleep(sure_sn)
            if not player.connected:
                return
            guncel_kanal = player.channel
            if guncel_kanal is not None and player.guild is not None:
                taze_kanal = player.guild.get_channel(guncel_kanal.id)
                if taze_kanal is not None:
                    guncel_kanal = taze_kanal
            insan_sayisi = (
                len([m for m in getattr(guncel_kanal, "members", ()) if not m.bot])
                if guncel_kanal is not None
                else 0
            )
            if insan_sayisi == 0 or (not player.playing and player.queue.is_empty):
                sid = player.guild.id if player.guild else 0
                kanal = self.bot.get_channel(player.metin_kanal_id or 0)
                await self._oynatici_tam_temizle(sid, player, baglantiyi_kes=True)
                if isinstance(kanal, (discord.TextChannel, discord.Thread)):
                    try:
                        await kanal.send(
                            view=bilgi_karti(
                                metin("Ses Kanalından Ayrıldım", "Disconnected"),
                                metin(
                                    "Kanal 3 dakika boyunca boş kaldığı için oturum kapatıldı.",
                                    "Left the voice channel after 3 minutes of inactivity.",
                                ),
                            ),
                            delete_after=15,
                        )
                    except discord.HTTPException:
                        pass

        player.bosta_gorev = asyncio.create_task(_bekle_ve_ayril(), name="muzik-bosta-ayril")

    # ── Wavelink & Discord Olay Dinleyicileri ──

    @commands.Cog.listener()
    async def on_wavelink_node_ready(self, payload: wavelink.NodeReadyEventPayload) -> None:
        self._node_baglandi = True
        logger.info(
            "Lavalink düğümü hazır: %s (devam=%s)",
            payload.node.identifier,
            payload.resumed,
        )
        yeni_sid = str(getattr(payload.node, "session_id", "") or "")
        if yeni_sid and yeni_sid != self._son_node_session_id:
            self._son_node_session_id = yeni_sid
            self._kurtarma_yapildi.clear()
        if not payload.resumed and (
            self._kurtarma_gorevi is None or self._kurtarma_gorevi.done()
        ):
            self._kurtarma_gorevi = asyncio.create_task(
                self._oturumlari_kurtar(gecikme_sn=2.0),
                name="muzik-oturum-kurtar",
            )

    @commands.Cog.listener()
    async def on_wavelink_track_start(self, payload: wavelink.TrackStartEventPayload) -> None:
        if not isinstance(payload.player, MezarOynatici):
            return
        self._ardisik_akis_hatasi = 0
        player = payload.player
        if hasattr(player, "_atlama_oylari"):
            player._atlama_oylari.clear()
        if hasattr(player, "_gereken_atlama_oyu"):
            player._gereken_atlama_oyu = 0
        player.gecmis_anahtar_kaydet(payload.track)
        player.bosta_sayaci_iptal()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)

        # Server Music Wrapped geçmişine kaydet (radyo hariç, 45sn aynı-parça tekilleştirme)
        guild = getattr(player, "guild", None)
        if guild is not None and not _ekstra_dict(payload.track).get("radyo_mu"):
            bilgi = parca_bilgisi_cikar(payload.track)
            anahtar = (
                bilgi.asil_id
                or baslik_anahtari(bilgi.baslik)
                or (bilgi.baslik or "").strip().lower()
            )
            simdi = time.monotonic()
            son_anahtar, son_ts = getattr(player, "_son_kayitli_parca", ("", 0.0))
            if anahtar and not (anahtar == son_anahtar and (simdi - son_ts) < 45.0):
                player._son_kayitli_parca = (anahtar, simdi)
                isteyen = player.isteyen_getir(payload.track)
                oto_mu = isteyen is None or isteyen == 0
                try:
                    await db.muzik_gecmis_ekle(
                        guild.id,
                        int(isteyen or 0),
                        anahtar,
                        bilgi.baslik,
                        bilgi.sanatci,
                        bilgi.url,
                        bilgi.sure_ms,
                        oto_mu=oto_mu,
                    )
                except Exception as hata:  # noqa: BLE001
                    logger.debug("Müzik geçmişi kaydedilemedi (%d): %s", guild.id, hata)

    @commands.Cog.listener()
    async def on_wavelink_track_end(self, payload: wavelink.TrackEndEventPayload) -> None:
        if not isinstance(payload.player, MezarOynatici):
            return
        player = payload.player
        if not player.connected:
            return
        if payload.reason in ("finished", "stopped"):
            player.gecmise_ekle(payload.track)
            player.gecmis_anahtar_kaydet(payload.track)
        # Yalnızca doğal bitişte sıradaki parçayı (veya otomatik çalmayı) başlat.
        if payload.reason == "finished":
            beklenen_sayac = player._kurtarma_sayaci
            if player.queue.mode == wavelink.QueueMode.loop and payload.track is not None:
                isteyen = player.isteyen_getir(payload.track)
                hazir = await self.parca_hazirla(payload.track, player=player, isteyen_id=isteyen)
                if not player.connected or player._kurtarma_sayaci != beklenen_sayac:
                    return
                await player.play(hazir, replace=True)
                self.panel_guncelle_planla(player)
                return
            if player.queue.mode == wavelink.QueueMode.loop_all and payload.track is not None:
                await player.queue.put_wait(payload.track)
            if not player.queue.is_empty:
                sonraki = player.queue.get()
                isteyen = player.isteyen_getir(sonraki)
                hazir = await self.parca_hazirla(sonraki, player=player, isteyen_id=isteyen)
                if not player.connected or player._kurtarma_sayaci != beklenen_sayac:
                    return
                await player.play(hazir, replace=True)
                self.panel_guncelle_planla(player)
                return
            if player.oto_calma and not _ekstra_dict(payload.track).get("radyo_mu"):
                basladi = await self._oto_parca_sec_ve_cal(player, payload.track)
                if basladi:
                    return
            # 7/24 modunda radyo türü tanımlıysa ve sıra/oto-çalma bittiyse radyoyu başlat
            sid = player.guild.id if player.guild else 0
            cfg_724 = self._sunucu_724_bilgi(sid) if sid else None
            if cfg_724 and cfg_724.get("radyo_tur") in RADYO_ISTASYONLARI:
                await self._radyo_baslat(player, str(cfg_724["radyo_tur"]), 0)
                self.panel_guncelle_planla(player)
                return
        if not player.connected:
            return
        self.panel_guncelle_planla(player)
        if not player.playing and player.queue.is_empty:
            self._bosta_ayrilma_planla(player)

    @commands.Cog.listener()
    async def on_wavelink_track_exception(
        self, payload: wavelink.TrackExceptionEventPayload
    ) -> None:
        if not isinstance(payload.player, MezarOynatici):
            return
        player = payload.player
        mevcut_ekstra = _ekstra_dict(payload.track)
        bilgi = parca_bilgisi_cikar(payload.track)
        logger.warning(
            "Parça oynatma hatası (%s): %s",
            bilgi.baslik,
            payload.exception,
        )
        asil_baslik = bilgi.baslik
        asil_sanatci = bilgi.sanatci
        asil_sure_ms = bilgi.sure_ms
        asil_url = bilgi.url
        asil_kapak = bilgi.kapak_url
        sorgu = sorgu_temizle(asil_baslik, asil_sanatci)

        deneme_sayisi = int(mevcut_ekstra.get("yedek_deneme", 0) or 0)
        ham_kaynaklar = mevcut_ekstra.get("denenen_kaynaklar")
        denenen_kaynaklar: set[str] = (
            set(ham_kaynaklar) if isinstance(ham_kaynaklar, (list, set, tuple)) else set()
        )
        ham_idler = mevcut_ekstra.get("denenen_idler")
        denenen_idler: set[str] = (
            set(ham_idler) if isinstance(ham_idler, (list, set, tuple)) else set()
        )
        if payload.track.identifier:
            denenen_idler.add(payload.track.identifier)

        evrensel_mi = _evrensel_vekil_mi(payload.track, mevcut_ekstra)
        dogrudan_url_mi = bool(mevcut_ekstra.get("dogrudan_url"))

        # 1. ÖNCELİK: AYNI YouTube ID'sini RAM / Opus Kasası vekiliyle birebir oynat.
        yt_vid = (
            youtube_video_id_cikar(bilgi.asil_id)
            or youtube_video_id_cikar(asil_url)
            or youtube_video_id_cikar(payload.track.identifier)
        )
        vekil_denendi = bool(mevcut_ekstra.get("yt_vekil_denendi"))
        if yt_vid and not vekil_denendi and not evrensel_mi and self.yt_akisi.hazir and not mevcut_ekstra.get("radyo_mu"):
            islem_id = player._kurtarma_sayaci + 1
            player._kurtarma_sayaci = islem_id
            cozuldu = await self.yt_akisi.cozumle(yt_vid)
            if cozuldu:
                vekil_url = self.yt_akisi.akis_url(yt_vid)
                vekil_sonuc = await parca_ara(vekil_url, zaman_asimi=18.0, oembed_yedek=False)
                if vekil_sonuc:
                    if not player.connected or player._kurtarma_sayaci != islem_id:
                        return
                    vekil_parca = (
                        vekil_sonuc.tracks[0]
                        if isinstance(vekil_sonuc, wavelink.Playlist)
                        else vekil_sonuc[0]
                    )
                    yeni_ekstra = {
                        **mevcut_ekstra,
                        "asil_baslik": asil_baslik,
                        "asil_sanatci": asil_sanatci,
                        "asil_sure_ms": asil_sure_ms,
                        "asil_url": asil_url or f"https://www.youtube.com/watch?v={yt_vid}",
                        "asil_id": yt_vid,
                        "asil_kapak": asil_kapak,
                        "yt_vekil_denendi": True,
                        "yedek_deneme": deneme_sayisi + 1,
                        "denenen_kaynaklar": sorted(denenen_kaynaklar),
                        "denenen_idler": sorted(denenen_idler)[-20:],
                    }
                    _ekstra_ayarla(vekil_parca, yeni_ekstra)
                    isteyen = player.isteyen_getir(payload.track)
                    if isteyen:
                        player.isteyen_kaydet(vekil_parca, isteyen)
                    await player.play(vekil_parca, replace=True)
                    logger.info(
                        "Yerel Opus vekiliyle birebir oynatılıyor (%s): %s",
                        yt_vid,
                        asil_baslik,
                    )
                    return

        # 2. ÖNCELİK: Evrensel /u/ veya doğrudan kullanıcı URL'si — asla alakasız şarkıyla değiştirme!
        if (evrensel_mi or dogrudan_url_mi) and not mevcut_ekstra.get("radyo_mu"):
            hedef_url = asil_url or (f"https://www.youtube.com/watch?v={yt_vid}" if yt_vid else "")
            if (
                hedef_url
                and self.yt_akisi.hazir
                and deneme_sayisi < 1
                and not mevcut_ekstra.get("evrensel_kurtarma_denendi")
            ):
                islem_id = player._kurtarma_sayaci + 1
                player._kurtarma_sayaci = islem_id
                kurtarma = await self._evrensel_url_parca_yukle(hedef_url)
                if kurtarma is not None and player.connected and player._kurtarma_sayaci == islem_id:
                    _ekstra_ayarla(
                        kurtarma,
                        {
                            **_ekstra_dict(kurtarma),
                            "yedek_deneme": deneme_sayisi + 1,
                            "evrensel_kurtarma_denendi": True,
                        },
                    )
                    isteyen = player.isteyen_getir(payload.track)
                    if isteyen:
                        player.isteyen_kaydet(kurtarma, isteyen)
                    await player.play(kurtarma, replace=True)
                    logger.info("Evrensel akış vekiliyle yeniden oynatılıyor: %s", asil_baslik[:80])
                    return
            # Evrensel veya doğrudan spesifik URL başarısızsa rastgele arama yapmadan sıradakine geç.
            sorgu = ""

        if sorgu and deneme_sayisi < AZAMI_YEDEK_DENEME and not mevcut_ekstra.get("radyo_mu"):
            islem_id = player._kurtarma_sayaci + 1
            player._kurtarma_sayaci = islem_id
            mevcut_isrc = str(mevcut_ekstra.get("asil_isrc") or getattr(payload.track, "isrc", "") or "").strip().upper()
            if mevcut_isrc and "isrc" not in denenen_kaynaklar:
                denenen_kaynaklar.add("isrc")
                isrc_secim = await isrc_veya_studyo_ara(
                    asil_baslik,
                    asil_sanatci,
                    sure_ms=asil_sure_ms,
                    isrc=mevcut_isrc,
                    zaman_asimi=6.0,
                )
                if not player.connected or player._kurtarma_sayaci != islem_id:
                    return
                if isrc_secim is not None and getattr(isrc_secim, "identifier", None) not in denenen_idler:
                    yeni_ekstra = {
                        **mevcut_ekstra,
                        "asil_baslik": asil_baslik,
                        "asil_sanatci": asil_sanatci,
                        "asil_sure_ms": asil_sure_ms,
                        "asil_url": asil_url,
                        "asil_kapak": asil_kapak,
                        "asil_isrc": mevcut_isrc,
                        "yedek_deneme": deneme_sayisi + 1,
                        "denenen_kaynaklar": sorted(denenen_kaynaklar),
                        "denenen_idler": sorted(denenen_idler)[-20:],
                    }
                    _ekstra_ayarla(isrc_secim, yeni_ekstra)
                    isteyen = player.isteyen_getir(payload.track)
                    if isteyen:
                        player.isteyen_kaydet(isrc_secim, isteyen)
                    await player.play(isrc_secim, replace=True)
                    logger.info(
                        "ISRC yedek kaydıyla yeniden oynatılıyor (deneme %d/%d): %s",
                        deneme_sayisi + 1,
                        AZAMI_YEDEK_DENEME,
                        isrc_secim.title,
                    )
                    return

            for kaynak in ("ytmsearch", "spsearch", "ytsearch"):
                if kaynak in denenen_kaynaklar:
                    continue
                denenen_kaynaklar.add(kaynak)
                yedek = await parca_ara(sorgu, kaynaklar=(kaynak,), zaman_asimi=6.0)
                if not player.connected or player._kurtarma_sayaci != islem_id:
                    return
                if not yedek:
                    continue
                adaylar = list(yedek.tracks) if isinstance(yedek, wavelink.Playlist) else list(yedek)
                kalan_adaylar = [
                    a for a in adaylar if getattr(a, "identifier", None) not in denenen_idler
                ]
                secilen = hedef_parca_sec(
                    kalan_adaylar,
                    baslik=asil_baslik,
                    sanatci=asil_sanatci,
                    sure_ms=asil_sure_ms,
                )
                if secilen is None:
                    logger.info(
                        "Yedek kaynakta birebir eşleşme bulunamadı (%s) — sorgu='%s'",
                        kaynak,
                        sorgu[:80],
                    )
                    continue
                yeni_ekstra = {
                    **mevcut_ekstra,
                    "asil_baslik": asil_baslik,
                    "asil_sanatci": asil_sanatci,
                    "asil_sure_ms": asil_sure_ms,
                    "asil_url": asil_url,
                    "asil_kapak": asil_kapak,
                    "yedek_deneme": deneme_sayisi + 1,
                    "denenen_kaynaklar": sorted(denenen_kaynaklar),
                    "denenen_idler": sorted(denenen_idler)[-20:],
                }
                _ekstra_ayarla(secilen, yeni_ekstra)
                isteyen = player.isteyen_getir(payload.track)
                if isteyen:
                    player.isteyen_kaydet(secilen, isteyen)
                await player.play(secilen, replace=True)
                logger.info(
                    "Yedek kaynakla yeniden oynatılıyor (%s, deneme %d/%d): %s (orijinal: %s)",
                    kaynak,
                    deneme_sayisi + 1,
                    AZAMI_YEDEK_DENEME,
                    secilen.title,
                    asil_baslik,
                )
                return

        if not player.connected:
            return
        self._ardisik_akis_hatasi += 1
        if self._ardisik_akis_hatasi >= ARDISIK_AKIS_HATA_ESIGI:
            await self._sahibe_dm_uyar(
                "akis_hatasi",
                f"Ardışık {self._ardisik_akis_hatasi} parça kurtarma sonrası oynatılamadı (son parça: {asil_baslik[:80]}).",
            )

        kanal = self.bot.get_channel(player.metin_kanal_id or 0)
        if isinstance(kanal, (discord.TextChannel, discord.Thread)):
            try:
                await kanal.send(
                    view=uyari_karti(
                        metin("Parça Atlandı", "Track Skipped"),
                        metin(
                            "**{baslik}** oynatılamadı; sıradaki parçaya geçiliyor.",
                            "Could not play **{baslik}**; moving to the next track.",
                            baslik=asil_baslik[:80],
                        ),
                    ),
                    delete_after=15,
                )
            except discord.HTTPException:
                pass
        if not player.queue.is_empty:
            beklenen_sayac = player._kurtarma_sayaci
            sonraki = player.queue.get()
            isteyen = player.isteyen_getir(sonraki)
            hazir_sonraki = await self.parca_hazirla(sonraki, player=player, isteyen_id=isteyen)
            if not player.connected or player._kurtarma_sayaci != beklenen_sayac:
                return
            await player.play(hazir_sonraki)
        else:
            self._bosta_ayrilma_planla(player)

    @commands.Cog.listener()
    async def on_wavelink_track_stuck(
        self, payload: wavelink.TrackStuckEventPayload
    ) -> None:
        """Lavalink ses akışı donduğunda (TrackStuckEvent) sessiz asılı kalmak yerine sıradakine geçer."""
        if not isinstance(payload.player, MezarOynatici):
            return
        player = payload.player
        if not player.connected:
            return
        bilgi = parca_bilgisi_cikar(payload.track)
        logger.warning(
            "Parça akışı dondu (sunucu=%d, parça=%s, eşik=%sms); sıradakine geçiliyor.",
            player.guild.id if player.guild else 0,
            bilgi.baslik[:70],
            getattr(payload, "threshold", 0),
        )
        await self.sonraki_cal(player)

    @commands.Cog.listener()
    async def on_wavelink_websocket_closed(
        self, payload: wavelink.WebsocketClosedEventPayload
    ) -> None:
        """Discord ses WebSocket'i 4014 (kick/kanal silinmesi) ile kapandığında ölü oturumu tamamen temizler."""
        player = getattr(payload, "player", None)
        if not isinstance(player, MezarOynatici):
            return
        kod = int(getattr(payload, "code", 0) or 0)
        uzaktan = bool(getattr(payload, "by_remote", False))
        guild = getattr(player, "guild", None)
        guild_id = guild.id if guild is not None else 0
        logger.info(
            "Ses WebSocket kapandı (sunucu=%d, kod=%d, uzaktan=%s, sebep=%s)",
            guild_id,
            kod,
            uzaktan,
            getattr(payload, "reason", ""),
        )
        if kod == 4014 and uzaktan and guild is not None:
            me_voice = getattr(getattr(guild, "me", None), "voice", None)
            if me_voice is None or me_voice.channel is None:
                await self._oynatici_tam_temizle(guild_id, player, baglantiyi_kes=True)

    @commands.Cog.listener()
    async def on_wavelink_inactive_player(self, player: wavelink.Player) -> None:
        if isinstance(player, MezarOynatici) and player.connected:
            sid = player.guild.id if player.guild else 0
            if sid and (getattr(player, "mod_724", False) or self._sunucu_724_bilgi(sid) is not None):
                return
            await self._oynatici_tam_temizle(sid, player, baglantiyi_kes=True)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        # Botun kendisinin ses durumu değişiklikleri (kick, kanal taşıma, sunucu susturma)
        if self.bot.user is not None and member.id == self.bot.user.id:
            if before.channel == after.channel:
                if not before.mute and after.mute:
                    logger.info("MezarBot sunucuda susturuldu (sunucu=%d).", member.guild.id)
                return
            player = self.oynatici_getir(member.guild)
            # 1) Bot ses kanalından atıldı / bağlantısı kesildi -> SIFIR KALINTI (eski şarkı/kuyruk asla devam etmez)
            if after.channel is None:
                await self._oynatici_tam_temizle(member.guild.id, player, baglantiyi_kes=True)
                return
            # 2) Bot başka bir ses kanalına taşındı -> yeni kanaldaki dinleyicileri ve Stage durumunu kontrol et
            if isinstance(after.channel, discord.StageChannel):
                try:
                    await member.edit(suppress=False)
                except (discord.Forbidden, discord.HTTPException):
                    pass
            if player is not None and player.connected:
                insanlar = [m for m in getattr(after.channel, "members", ()) if not m.bot]
                if len(insanlar) == 0:
                    self._bosta_ayrilma_planla(player, BOS_AYRILMA_SURESI_SN)
                else:
                    player.bosta_sayaci_iptal()
            return

        if before.channel == after.channel:
            return
        player = self.oynatici_getir(member.guild)
        if player is None or not player.connected or player.channel is None:
            return
        insanlar = [m for m in player.channel.members if not m.bot]
        if len(insanlar) == 0:
            self._bosta_ayrilma_planla(player, BOS_AYRILMA_SURESI_SN)
        else:
            player.bosta_sayaci_iptal()
            cfg_724 = self._sunucu_724_bilgi(member.guild.id)
            if (
                cfg_724
                and cfg_724.get("radyo_tur") in RADYO_ISTASYONLARI
                and player.current is None
                and player.queue.is_empty
            ):
                await self._radyo_baslat(player, str(cfg_724["radyo_tur"]), 0)
                self.panel_guncelle_planla(player, yeni_gonder=True)

    _STICKY_YOKSAY_KOMUTLAR: frozenset[str] = frozenset(
        {
            "!cal",
            "!oynat",
            "!play",
            "!p",
            "!radyo",
            "!radio",
            "!fm",
            "!durdur",
            "!stop",
            "!cik",
            "!leave",
            "!dc",
            "!ayril",
            "!simdi",
            "!np",
            "!now",
            "!nowplaying",
            "!724",
            "!247",
            "!surekli",
            "!favori",
            "!fav",
            "!begen",
            "!sozler",
            "!lyrics",
            "!soz",
            "!wrapped",
            "!muzikozet",
            "!topmuzik",
            "!muzikstat",
        }
    )

    async def _istek_kanali_mesaj_isle(self, message: discord.Message) -> bool:
        """Ayarlı şarkı istek kanalındaki düz mesajları otomatik arayıp sıraya ekler."""
        if message.guild is None or message.author.bot or not isinstance(message.author, discord.Member):
            return False
        istek_kanal_id = self._istek_kanallari.get(message.guild.id)
        if not istek_kanal_id or message.channel.id != istek_kanal_id:
            return False
        ham = (message.content or "").strip()
        if not ham or len(ham) > 300 or ham.startswith(("!", "/")):
            return True

        try:
            await message.delete()
        except discord.HTTPException:
            pass

        uye_ses = getattr(message.author, "voice", None)
        if uye_ses is None or uye_ses.channel is None:
            try:
                await message.channel.send(
                    view=uyari_karti(
                        metin("Ses Kanalında Değilsin", "Not in a Voice Channel"),
                        metin(
                            "{uye}, şarkı istemek için önce bir ses kanalına katıl.",
                            "{uye}, join a voice channel before requesting a song.",
                            uye=message.author.mention,
                        ),
                    ),
                    delete_after=6,
                )
            except discord.HTTPException:
                pass
            return True

        player, hata_kodu = await self._kanala_baglan_guvenli(
            message.guild, uye_ses.channel, message.channel.id
        )
        if player is None:
            try:
                await message.channel.send(view=hata_gorunumu(hata_kodu or "bot_yetki_yok"), delete_after=6)
            except discord.HTTPException:
                pass
            return True

        if player.channel and player.channel.id != uye_ses.channel.id:
            try:
                await message.channel.send(view=hata_gorunumu("farkli_ses_kanali"), delete_after=6)
            except discord.HTTPException:
                pass
            return True

        if deezer_url_mi(ham):
            dz_sonuc = await self._deezer_sorgu_isle(player, ham, message.author.id)
            if dz_sonuc is None:
                try:
                    await message.channel.send(
                        view=uyari_karti(
                            metin("Parça Bulunamadı", "Track Not Found"),
                            metin("**{oge}** için sonuç bulunamadı.", "No results found for **{oge}**.", oge=ham[:60]),
                        ),
                        delete_after=6,
                    )
                except discord.HTTPException:
                    pass
                return True
            _tur, _ad, _toplam, ilk_parca, hemen = dz_sonuc
            bilgi = parca_bilgisi_cikar(ilk_parca)
            try:
                await message.channel.send(
                    view=basari_karti(
                        metin("Oynatma Başladı", "Playback Started") if hemen else metin("Sıraya Eklendi", "Added to Queue"),
                        f"**{bilgi.baslik[:80]}** — {message.author.mention}",
                    ),
                    delete_after=6,
                )
            except discord.HTTPException:
                pass
            self.panel_guncelle_planla(player, yeni_gonder=True)
            return True

        sonuc = await self._sorgu_yukle(ham)
        if not sonuc:
            try:
                await message.channel.send(
                    view=uyari_karti(
                        metin("Parça Bulunamadı", "Track Not Found"),
                        metin("**{oge}** için sonuç bulunamadı.", "No results found for **{oge}**.", oge=ham[:60]),
                    ),
                    delete_after=6,
                )
            except discord.HTTPException:
                pass
            return True

        hemen_baslat = not player.playing and not player.paused and player.current is None
        if isinstance(sonuc, wavelink.Playlist):
            parcalar = list(sonuc.tracks)
            if not parcalar:
                return True
            for p in parcalar:
                player.isteyen_kaydet(p, message.author.id)
            player.capa_kaydet(parcalar[0])
            player.on_hazir_oto_temizle()
            if hemen_baslat:
                for kalan in parcalar[1:]:
                    await player.queue.put_wait(kalan)
                player._kurtarma_sayaci += 1
                hazir_ilk = await self.parca_hazirla(parcalar[0], player=player, isteyen_id=message.author.id)
                await player.play(hazir_ilk)
            else:
                await player.queue.put_wait(sonuc)
            self._siradakini_on_hazirla(player)
            ozet_baslik = f"**{sonuc.name[:60]}** ({len(parcalar)})"
        else:
            parca = sonuc[0] if url_mi(ham) else (en_iyi_parca_sec(list(sonuc), ham) or sonuc[0])
            player.isteyen_kaydet(parca, message.author.id)
            player.capa_kaydet(parca)
            player.on_hazir_oto_temizle()
            if hemen_baslat:
                player._kurtarma_sayaci += 1
                hazir = await self.parca_hazirla(parca, player=player, isteyen_id=message.author.id)
                await player.play(hazir)
                ozet_baslik = f"**{parca_bilgisi_cikar(hazir).baslik[:80]}**"
            else:
                await player.queue.put_wait(parca)
                self._siradakini_on_hazirla(player)
                ozet_baslik = f"**{parca_bilgisi_cikar(parca).baslik[:80]}**"
        try:
            await message.channel.send(
                view=basari_karti(
                    metin("Oynatma Başladı", "Playback Started") if hemen_baslat else metin("Sıraya Eklendi", "Added to Queue"),
                    f"{ozet_baslik} — {message.author.mention}",
                ),
                delete_after=6,
            )
        except discord.HTTPException:
            pass
        self.panel_guncelle_planla(player, yeni_gonder=True)
        return True

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """İstek kanalı mesajlarını otomatik oynatır; aktif müzik kanalında kartı en alta taşır."""
        if message.guild is None:
            return
        if self.bot.user is not None and message.author.id == self.bot.user.id:
            return
        if await self._istek_kanali_mesaj_isle(message):
            return
        player = self.oynatici_getir(message.guild)
        if (
            player is None
            or not player.connected
            or player.current is None
            or player.panel_mesaj_id is None
        ):
            return
        hedef_kanal_id = player.panel_kanal_id or player.metin_kanal_id
        if not hedef_kanal_id or message.channel.id != hedef_kanal_id:
            return
        icerik = (message.content or "").strip().lower()
        ilk_kelime = icerik.split(None, 1)[0] if icerik else ""
        if ilk_kelime in self._STICKY_YOKSAY_KOMUTLAR:
            return
        self.panel.planla(player, yeni_gonder=True, bekle_sn=2.0)

    # ── Slash Komutları (%100 TR / %100 EN) ──

    async def _sarki_otomatik_tamamla(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        if hasattr(interaction, "is_expired") and callable(interaction.is_expired):
            try:
                if interaction.is_expired():
                    return []
            except Exception:  # noqa: BLE001
                pass
        try:
            return await asyncio.wait_for(
                self.otomatik_tamamlama.secenekleri_getir(interaction.user.id, current),
                timeout=OTOMATIK_TAMAMLAMA_DIS_SINIR_SN,
            )
        except (TimeoutError, discord.NotFound, discord.HTTPException):
            return []
        except Exception as hata:  # noqa: BLE001
            logger.debug("Otomatik tamamlama hatası: %s", hata)
            return []

    @app_commands.command(
        name=komut_adi("cal", "play"),
        description=aciklama(
            "Parça adı veya herhangi bir YouTube, Spotify, Deezer, video/ses bağlantısı çalar.",
            "Play a song or any YouTube, Spotify, Deezer, video/audio link.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(sarki=secenek_adi("sarki", "query"))
    @app_commands.describe(
        sarki=aciklama(
            "Parça adı veya herhangi bir YouTube, Spotify, Deezer, video/ses bağlantısı.",
            "Song name or any YouTube, Spotify, Deezer, video/audio link.",
        ),
    )
    @app_commands.autocomplete(sarki=_sarki_otomatik_tamamla)
    async def cal(self, interaction: discord.Interaction, sarki: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.baglan_veya_getir(interaction)
        if player is None:
            return

        if deezer_url_mi(sarki):
            dz_sonuc = await self._deezer_sorgu_isle(player, sarki, interaction.user.id)
            if dz_sonuc is None:
                await hata_gonder(interaction, "bulunamadi", oge=sarki[:60])
                return
            tur, ad, toplam, ilk_parca, hemen_baslat = dz_sonuc
            bilgi = parca_bilgisi_cikar(ilk_parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            if tur in ("album", "playlist"):
                await guvenli_yanit(
                    interaction,
                    view=basari_karti(
                        metin("Deezer Listesi Yüklendi", "Deezer List Queued"),
                        metin(
                            "**{ad}** (**{adet} parça**) yükleniyor — ilk parça: **{baslik}** (`{sure}`).",
                            "Loading **{ad}** (**{adet} tracks**) — first track: **{baslik}** (`{sure}`).",
                            ad=ad[:80],
                            adet=toplam,
                            baslik=bilgi.baslik[:70],
                            sure=sure,
                        ),
                    ),
                )
            elif hemen_baslat:
                await guvenli_yanit(
                    interaction,
                    view=basari_karti(
                        metin("Oynatma Başladı", "Playback Started"),
                        metin(
                            "**{baslik}** (`{sure}`) çalınıyor.",
                            "Now playing **{baslik}** (`{sure}`).",
                            baslik=bilgi.baslik[:90],
                            sure=sure,
                        ),
                    ),
                )
            else:
                await guvenli_yanit(
                    interaction,
                    view=basari_karti(
                        metin("Sıraya Eklendi", "Added to Queue"),
                        metin(
                            "**{baslik}** (`{sure}`) sıraya eklendi — sıra konumu: **#{konum}**.",
                            "Queued **{baslik}** (`{sure}`) — position **#{konum}**.",
                            baslik=bilgi.baslik[:90],
                            sure=sure,
                            konum=len(player.queue),
                        ),
                    ),
                )
            return

        sonuc = await self._sorgu_yukle(sarki)
        if not sonuc:
            await hata_gonder(interaction, "bulunamadi", oge=sarki[:60])
            return

        hemen_baslat = not player.playing and not player.paused and player.current is None

        if isinstance(sonuc, wavelink.Playlist):
            parcalar = list(sonuc.tracks)
            if not parcalar:
                await hata_gonder(interaction, "bulunamadi", oge=sarki[:60])
                return
            for parca in parcalar:
                player.isteyen_kaydet(parca, interaction.user.id)
            player.capa_kaydet(parcalar[0])
            player.on_hazir_oto_temizle()
            if hemen_baslat:
                ilk = parcalar[0]
                for kalan in parcalar[1:]:
                    await player.queue.put_wait(kalan)
                player._kurtarma_sayaci += 1
                hazir_ilk = await self.parca_hazirla(ilk, player=player, isteyen_id=interaction.user.id)
                await player.play(hazir_ilk)
            else:
                await player.queue.put_wait(sonuc)

            self._siradakini_on_hazirla(player)
            self.panel_guncelle_planla(player, yeni_gonder=True)
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Çalma Listesi Sıraya Eklendi", "Playlist Added"),
                    metin(
                        "**{ad}** listesi (**{adet} parça**) sıraya eklendi.",
                        "Queued playlist **{ad}** (**{adet} tracks**).",
                        ad=sonuc.name[:80],
                        adet=len(parcalar),
                    ),
                ),
            )
            return

        parca = sonuc[0] if url_mi(sarki) else (en_iyi_parca_sec(list(sonuc), sarki) or sonuc[0])
        player.isteyen_kaydet(parca, interaction.user.id)
        player.capa_kaydet(parca)

        if hemen_baslat:
            player.on_hazir_oto_temizle()
            player._kurtarma_sayaci += 1
            hazir_parca = await self.parca_hazirla(parca, player=player, isteyen_id=interaction.user.id)
            bilgi = parca_bilgisi_cikar(hazir_parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            await player.play(hazir_parca)
            self.panel_guncelle_planla(player, yeni_gonder=True)
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Oynatma Başladı", "Playback Started"),
                    metin(
                        "**{baslik}** (`{sure}`) çalınıyor.",
                        "Now playing **{baslik}** (`{sure}`).",
                        baslik=bilgi.baslik[:90],
                        sure=sure,
                    ),
                ),
            )
        else:
            bilgi = parca_bilgisi_cikar(parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            await player.queue.put_wait(parca)
            player.on_hazir_oto_temizle()
            self._siradakini_on_hazirla(player)
            self.panel_guncelle_planla(player, yeni_gonder=True)
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Sıraya Eklendi", "Added to Queue"),
                    metin(
                        "**{baslik}** (`{sure}`) sıraya eklendi — sıra konumu: **#{konum}**.",
                        "Queued **{baslik}** (`{sure}`) — position **#{konum}**.",
                        baslik=bilgi.baslik[:90],
                        sure=sure,
                        konum=len(player.queue),
                    ),
                ),
            )

    @app_commands.command(
        name=komut_adi("radyo", "radio"),
        description=aciklama(
            "YouTube gerektirmeyen 24/7 canlı radyo istasyonu başlatır.",
            "Start a zero-YouTube 24/7 live radio station.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(tur=secenek_adi("tur", "genre"))
    @app_commands.describe(
        tur=aciklama("Dinlemek istediğin radyo türü.", "Radio genre to stream."),
    )
    @app_commands.choices(tur=_radyo_secenekleri())
    async def radyo(
        self, interaction: discord.Interaction, tur: app_commands.Choice[str]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        mevcut = self.oynatici_getir(interaction.guild)
        if mevcut is not None and mevcut.connected and isinstance(interaction.user, discord.Member):
            player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
            if player is None:
                return
            if interaction.channel_id:
                player.metin_kanal_id = interaction.channel_id
            player.bosta_sayaci_iptal()
        else:
            player = await self.baglan_veya_getir(interaction)
            if player is None:
                return

        baslatildi = await self._radyo_baslat(player, tur.value, interaction.user.id)
        if baslatildi is None:
            await hata_gonder(interaction, "bulunamadi", oge=tur.name)
            return
        ad, sanatci = baslatildi
        self.panel_guncelle_planla(player, yeni_gonder=True)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("24/7 Canlı Radyo Başladı", "24/7 Live Radio Started"),
                metin(
                    "**{ad}** (`{sanatci}`) canlı yayında. Otomatik çalma radyo boyunca kapalı.",
                    "Streaming **{ad}** (`{sanatci}`) live. Autoplay is paused while radio is active.",
                    ad=ad,
                    sanatci=sanatci,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("filtre", "filter"),
        description=aciklama(
            "Müziğe gerçek zamanlı ses efekti / DSP filtresi uygular.",
            "Apply a real-time audio DSP filter to playback.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(efekt=secenek_adi("efekt", "preset"))
    @app_commands.describe(
        efekt=aciklama("Uygulanacak ses efekti.", "Audio filter preset to apply."),
    )
    @app_commands.choices(efekt=_filtre_secenekleri())
    async def filtre(
        self, interaction: discord.Interaction, efekt: app_commands.Choice[str]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        try:
            anahtar = await self.filtre_uygula(player, efekt.value)
        except (ValueError, wavelink.WavelinkException) as hata:
            logger.warning("DSP filtresi uygulanamadı (%s): %s", efekt.value, hata)
            await hata_gonder(interaction, "bilinmeyen", detay=str(hata)[:180])
            return
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Ses Efekti Güncellendi", "Audio Filter Updated"),
                metin(
                    "Aktif DSP filtresi: **{etiket}**.",
                    "Active DSP filter: **{etiket}**.",
                    etiket=filtre_etiketi(anahtar),
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("sar", "seek"),
        description=aciklama(
            "Çalan parçada belirli bir zamana anında sarar (örn. 1:30, +15, -10s).",
            "Seek instantly within the current track (e.g. 1:30, +15, -10s).",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(zaman=secenek_adi("zaman", "position"))
    @app_commands.describe(
        zaman=aciklama("Örnek: 1:30, 01:05:20, 90, +15, -15, +30sn.", "Example: 1:30, 01:05:20, 90, +15, -15, +30s."),
    )
    async def sar(self, interaction: discord.Interaction, zaman: str) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        if player.current is None:
            await hata_gonder(interaction, "muzik_calmiyor")
            return
        bilgi = parca_bilgisi_cikar(player.current)
        if bilgi.canli_mi or bilgi.sure_ms <= 0:
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Sarma Kullanılamaz", "Seeking Unavailable"),
                    metin("Canlı yayınlarda ileri/geri sarma desteklenmez.", "Seeking is not available on live streams."),
                ),
                gizli=True,
            )
            return

        hedef_ms = zaman_konumu_coz(zaman, mevcut_ms=int(player.position or 0), toplam_ms=bilgi.sure_ms)
        if hedef_ms is None:
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Geçersiz Zaman Biçimi", "Invalid Time Format"),
                    metin(
                        "Örnek biçimler: `1:30`, `01:05:20`, `90`, `+15`, `-15`, `+30sn`, `-10s`.",
                        "Valid examples: `1:30`, `01:05:20`, `90`, `+15`, `-15`, `+30s`, `-10s`.",
                    ),
                ),
                gizli=True,
            )
            return
        if hedef_ms < 0 or hedef_ms > bilgi.sure_ms:
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Zaman Sınır Dışında", "Position Out of Bounds"),
                    metin(
                        "Geçerli aralık: `0:00` – `{toplam}`.",
                        "Valid range: `0:00` – `{toplam}`.",
                        toplam=zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True),
                    ),
                ),
                gizli=True,
            )
            return

        await player.seek(hedef_ms)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Konum Güncellendi", "Seeked"),
                metin(
                    "**{baslik}** parçası `{konum}` konumuna sarıldı.",
                    "Seeked **{baslik}** to `{konum}`.",
                    baslik=bilgi.baslik[:80],
                    konum=zaman_damgasi_bicimle(hedef_ms, milisaniye=True),
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("simdi", "nowplaying"),
        description=aciklama(
            "Şimdi Çalıyor kontrol kartını yenileyip sohbetin en altına taşır.",
            "Refresh and move the Now Playing control card to the bottom of chat.",
        ),
    )
    @app_commands.guild_only()
    async def simdi(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = self.oynatici_getir(interaction.guild)
        if player is None or not player.connected or player.current is None:
            await hata_gonder(interaction, "muzik_calmiyor")
            return
        bilgi = parca_bilgisi_cikar(player.current)
        await self.panel.simdi_yenile(player, interaction.channel_id)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Kart Yenilendi", "Card Refreshed"),
                metin(
                    "**{baslik}** kontrol kartı sohbetin en altına taşındı.",
                    "Moved the control card for **{baslik}** to the bottom of the channel.",
                    baslik=bilgi.baslik[:80],
                ),
            ),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("kaldir", "remove"),
        description=aciklama(
            "Sıradan belirtilen numaradaki parçayı kaldırır.",
            "Remove a track from the queue by its 1-based position.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(sira_no=secenek_adi("sira_no", "position"))
    @app_commands.describe(
        sira_no=aciklama("Kaldırılacak sıra numarası (1'den başlar).", "1-based queue position to remove."),
    )
    async def kaldir(
        self, interaction: discord.Interaction, sira_no: app_commands.Range[int, 1, 500]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        if sira_no < 1 or sira_no > len(player.queue):
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Geçersiz Sıra Numarası", "Invalid Queue Position"),
                    metin(
                        "Sırada şu an **{adet}** parça var.",
                        "There are currently **{adet}** tracks in the queue.",
                        adet=len(player.queue),
                    ),
                ),
                gizli=True,
            )
            return
        hedef = player.queue.peek(sira_no - 1)
        bilgi = parca_bilgisi_cikar(hedef)
        player.queue.delete(sira_no - 1)
        player.on_hazir_oto_temizle()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Parça Kaldırıldı", "Track Removed"),
                metin(
                    "**#{no}** sıradaki **{baslik}** kaldırıldı.",
                    "Removed **#{no}**: **{baslik}**.",
                    no=sira_no,
                    baslik=bilgi.baslik[:80],
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("basa-al", "jump"),
        description=aciklama(
            "Sıradaki belirtilen parçayı hemen çalmaya başlar.",
            "Immediately jump to and play a track from the queue.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(sira_no=secenek_adi("sira_no", "position"))
    @app_commands.describe(
        sira_no=aciklama("Hemen çalınacak sıra numarası (1'den başlar).", "1-based queue position to play now."),
    )
    async def basa_al(
        self, interaction: discord.Interaction, sira_no: app_commands.Range[int, 1, 500]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        if sira_no < 1 or sira_no > len(player.queue):
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Geçersiz Sıra Numarası", "Invalid Queue Position"),
                    metin(
                        "Sırada şu an **{adet}** parça var.",
                        "There are currently **{adet}** tracks in the queue.",
                        adet=len(player.queue),
                    ),
                ),
                gizli=True,
            )
            return
        hedef = player.queue.peek(sira_no - 1)
        player.queue.delete(sira_no - 1)
        if player.current is not None:
            player.gecmise_ekle(player.current)
            player.gecmis_anahtar_kaydet(player.current)
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.capa_kaydet(hedef)
        isteyen = player.isteyen_getir(hedef)
        hazir = await self.parca_hazirla(hedef, player=player, isteyen_id=isteyen)
        bilgi = parca_bilgisi_cikar(hazir)
        await player.play(hazir, replace=True)
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Parçaya Atlandı", "Jumped to Track"),
                metin(
                    "**#{no}** sıradaki **{baslik}** şimdi çalıyor.",
                    "Now playing **#{no}**: **{baslik}**.",
                    no=sira_no,
                    baslik=bilgi.baslik[:80],
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("sira-temizle", "clear"),
        description=aciklama(
            "Çalan parçayı durdurmadan sıradaki tüm parçaları temizler.",
            "Clear all upcoming tracks without stopping the current song.",
        ),
    )
    @app_commands.guild_only()
    async def sira_temizle(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        adet = len(player.queue)
        player.liste_yukleme_iptal()
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        player.on_hazir_oto_temizle()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Sıra Temizlendi", "Queue Cleared"),
                metin(
                    "Sıradaki **{adet} parça** temizlendi.",
                    "Cleared **{adet} tracks** from the queue.",
                    adet=adet,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("sira", "queue"),
        description=aciklama(
            "Şu an çalan parçayı ve sıradaki parçaları gösterir.",
            "Display the current track and upcoming queue.",
        ),
    )
    @app_commands.guild_only()
    async def sira(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = self.oynatici_getir(interaction.guild)
        if player is None or (player.current is None and player.queue.is_empty):
            await hata_gonder(interaction, "muzik_calmiyor")
            return
        await guvenli_yanit(interaction, view=sira_karti_olustur(player))

    async def atlama_isle(
        self, member: discord.Member, player: MezarOynatici
    ) -> tuple[str, str]:
        """
        Akıllı atlama (Smart Vote-Skip):
        - Yönetici, DJ rolü sahibi veya parçayı isteyen kişi anında atlar.
        - DJ rolü olmayan sunucularda oto-çalma parçaları ve 1-3 kişilik odalar anında atlanır.
        - 4+ kişilik odada başkasının parçası (veya DJ rolü açıkken DJ olmayan üye) %50 oylama açar.
        """
        parca = player.current
        if parca is None:
            return ("bos", "")
        atlanan = parca_bilgisi_cikar(parca).baslik[:80]
        ayar = await db.muzik_ayar_getir(member.guild.id)
        dj_rol_id = ayar.get("dj_rol_id")
        yetkili = (
            member.guild_permissions.administrator
            or member.guild_permissions.manage_guild
            or (bool(dj_rol_id) and any(r.id == int(dj_rol_id) for r in member.roles))
        )
        isteyen_id = player.isteyen_getir(parca)
        isteyen_mi = bool(isteyen_id and isteyen_id == member.id)
        insanlar = (
            [m for m in getattr(player.channel, "members", ()) if not getattr(m, "bot", False)]
            if player.channel is not None
            else [member]
        )
        insan_idleri = {m.id for m in insanlar}
        insan_sayisi = max(1, len(insanlar))

        aninda = yetkili or isteyen_mi or (
            not dj_rol_id and (not isteyen_id or insan_sayisi <= 3)
        )
        if aninda:
            await self.sonraki_cal(player)
            return ("atlandi", atlanan)

        if not hasattr(player, "_atlama_oylari"):
            player._atlama_oylari = set()
        player._atlama_oylari.intersection_update(insan_idleri)
        gereken = max(2, (insan_sayisi + 1) // 2)
        player._gereken_atlama_oyu = gereken
        zaten_oy = member.id in player._atlama_oylari
        player._atlama_oylari.add(member.id)
        oy_sayisi = len(player._atlama_oylari)

        if oy_sayisi >= gereken:
            await self.sonraki_cal(player)
            return ("oyla_atlandi", f"{atlanan}|{oy_sayisi}/{gereken}")

        self.panel_guncelle_planla(player)
        durum = "zaten_oy" if zaten_oy else "oy_kaydedildi"
        return (durum, f"{oy_sayisi}/{gereken}")

    async def etkilesim_atla_isle(
        self, interaction: discord.Interaction, player: MezarOynatici
    ) -> None:
        if not isinstance(interaction.user, discord.Member):
            return
        durum, detay = await self.atlama_isle(interaction.user, player)
        if durum == "atlandi":
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Parça Atlandı", "Track Skipped"),
                    metin("**{baslik}** atlandı.", "Skipped **{baslik}**.", baslik=detay),
                ),
                gizli=True,
            )
        elif durum == "oyla_atlandi":
            baslik, oran = detay.split("|", 1)
            await guvenli_yanit(
                interaction,
                view=basari_karti(
                    metin("Oylama Tamamlandı", "Vote Skip Passed"),
                    metin(
                        "**{baslik}** oylamayla atlandı (`{oran}`).",
                        "Skipped **{baslik}** by vote (`{oran}`).",
                        baslik=baslik,
                        oran=oran,
                    ),
                ),
                gizli=True,
            )
        elif durum in ("oy_kaydedildi", "zaten_oy"):
            await guvenli_yanit(
                interaction,
                view=bilgi_karti(
                    metin("Atlama Oyu", "Vote Skip"),
                    metin(
                        "Oy durumu: **{oran}** (yarısı onaylarsa parça atlanır).",
                        "Vote status: **{oran}** (skips when half agree).",
                        oran=detay,
                    ),
                ),
                gizli=True,
            )

    async def _favori_kaydet_isle(
        self, user_id: int, parca: wavelink.Playable
    ) -> tuple[bool, int, str]:
        bilgi = parca_bilgisi_cikar(parca)
        liste_adi = "Favorites" if MEMBER_PROFILI else "Favoriler"
        eklendi, adet = await db.favori_parca_ekle(
            user_id,
            liste_adi,
            {
                "sorgu": bilgi.url or bilgi.baslik,
                "baslik": bilgi.baslik,
                "url": bilgi.url,
                "sure": int(bilgi.sure_ms // 1000),
            },
        )
        return (eklendi, adet, liste_adi)

    async def etkilesim_favori_ekle(self, interaction: discord.Interaction) -> None:
        player = self.oynatici_getir(interaction.guild)
        if player is None or player.current is None:
            await hata_gonder(interaction, "muzik_calmiyor")
            return
        if _ekstra_dict(player.current).get("radyo_mu"):
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Favoriye Eklenemez", "Cannot Favorite"),
                    metin(
                        "Canlı radyo istasyonları favori listesine eklenemez.",
                        "Live radio stations cannot be saved to favorites.",
                    ),
                ),
                gizli=True,
            )
            return
        bilgi = parca_bilgisi_cikar(player.current)
        eklendi, adet, liste_adi = await self._favori_kaydet_isle(interaction.user.id, player.current)
        if eklendi:
            mesaj = metin(
                "**{baslik}** kişisel **{liste}** listene eklendi (toplam **{adet}** parça).",
                "Saved **{baslik}** to your **{liste}** playlist (**{adet}** tracks total).",
                baslik=bilgi.baslik[:80],
                liste=liste_adi,
                adet=adet,
            )
            await guvenli_yanit(
                interaction,
                view=basari_karti(metin("Favorilere Eklendi", "Added to Favorites"), mesaj),
                gizli=True,
            )
        else:
            mesaj = metin(
                "**{baslik}** zaten **{liste}** listende kayıtlı ({adet} parça).",
                "**{baslik}** is already in your **{liste}** playlist ({adet} tracks).",
                baslik=bilgi.baslik[:80],
                liste=liste_adi,
                adet=adet,
            )
            await guvenli_yanit(
                interaction,
                view=bilgi_karti(metin("Zaten Favorilerde", "Already Favorited"), mesaj),
                gizli=True,
            )

    async def etkilesim_sozleri_goster(
        self, interaction: discord.Interaction, sorgu: str | None = None
    ) -> None:
        baslik = (sorgu or "").strip()
        sanatci = ""
        sure_ms = 0
        if not baslik:
            player = self.oynatici_getir(interaction.guild)
            if player is None or player.current is None:
                await hata_gonder(interaction, "muzik_calmiyor")
                return
            bilgi = parca_bilgisi_cikar(player.current)
            if bilgi.canli_mi:
                await guvenli_yanit(
                    interaction,
                    view=uyari_karti(
                        metin("Sözler Kullanılamaz", "Lyrics Unavailable"),
                        metin("Canlı yayınlarda şarkı sözü aranamaz.", "Lyrics are unavailable for live streams."),
                    ),
                    gizli=True,
                )
                return
            baslik = bilgi.baslik
            sanatci = bilgi.sanatci
            sure_ms = bilgi.sure_ms

        sonuc = await sozleri_getir(baslik, sanatci, sure_ms)
        if sonuc is None:
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Sözler Bulunamadı", "Lyrics Not Found"),
                    metin(
                        "**{baslik}** için LRCLIB üzerinde şarkı sözü bulunamadı.",
                        "No lyrics found on LRCLIB for **{baslik}**.",
                        baslik=baslik[:80],
                    ),
                ),
                gizli=True,
            )
            return
        k_baslik, k_sanatci, sozler = sonuc
        await guvenli_yanit(
            interaction,
            view=sozler_karti_olustur(k_baslik, k_sanatci, sozler),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("atla", "skip"),
        description=aciklama(
            "Çalan parçayı atlar veya kalabalık odada oylama başlatır.",
            "Skip the current track or start a vote-skip in busy rooms.",
        ),
    )
    @app_commands.guild_only()
    async def atla(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=False)
        if player is None:
            return
        if player.current is None:
            await hata_gonder(interaction, "muzik_calmiyor")
            return
        await self.etkilesim_atla_isle(interaction, player)

    @app_commands.command(
        name=komut_adi("duraklat", "pause"),
        description=aciklama("Çalan parçayı duraklatır.", "Pause the current track."),
    )
    @app_commands.guild_only()
    async def duraklat(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None or player.current is None:
            if player is not None:
                await hata_gonder(interaction, "muzik_calmiyor")
            return
        await player.pause(True)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Oynatma Duraklatıldı", "Playback Paused"),
                metin(
                    "Devam ettirmek için `/devam` komutunu veya karttaki butonu kullan.",
                    "Use `/resume` or the card button to continue.",
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("devam", "resume"),
        description=aciklama("Duraklatılan parçayı devam ettirir.", "Resume the paused track."),
    )
    @app_commands.guild_only()
    async def devam(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None or player.current is None:
            if player is not None:
                await hata_gonder(interaction, "muzik_calmiyor")
            return
        baslik = parca_bilgisi_cikar(player.current).baslik[:80]
        await player.pause(False)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Oynatma Devam Ediyor", "Playback Resumed"),
                metin(
                    "**{baslik}** kaldığı yerden çalıyor.",
                    "Resumed **{baslik}**.",
                    baslik=baslik,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("durdur", "stop"),
        description=aciklama(
            "Müziği durdurur ve çalma sırasını temizler.",
            "Stop playback and clear the queue.",
        ),
    )
    @app_commands.guild_only()
    async def durdur(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = False
        player._oto_capa_parca = None
        player.aktif_filtre = "kapali"
        player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.autoplay = wavelink.AutoPlayMode.partial
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        try:
            await player.set_filters(wavelink.Filters())
        except (wavelink.WavelinkException, Exception):  # noqa: BLE001
            pass
        await player.stop(force=True)
        if interaction.guild:
            await self._oturum_sil_guvenli(interaction.guild.id)
        self._bosta_ayrilma_planla(player)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Oynatma Durduruldu", "Playback Stopped"),
                metin(
                    "Müzik durduruldu ve çalma sırası temizlendi.",
                    "Playback stopped and the queue has been cleared.",
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("karistir", "shuffle"),
        description=aciklama(
            "Sıradaki parçaların sırasını karıştırır.",
            "Shuffle all upcoming tracks in the queue.",
        ),
    )
    @app_commands.guild_only()
    async def karistir(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        if len(player.queue) < 2:
            await guvenli_yanit(
                interaction,
                view=uyari_karti(
                    metin("Yeterli Parça Yok", "Not Enough Tracks"),
                    metin(
                        "Karıştırmak için sırada en az 2 parça bulunmalı.",
                        "At least 2 tracks must be in the queue to shuffle.",
                    ),
                ),
                gizli=True,
            )
            return
        player.queue.shuffle()
        player.on_hazir_oto_temizle()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Sıra Karıştırıldı", "Queue Shuffled"),
                metin(
                    "Sıradaki **{adet} parça** rastgele düzenlendi.",
                    "Shuffled **{adet} tracks** in the queue.",
                    adet=len(player.queue),
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("tekrarla", "loop"),
        description=aciklama(
            "Tekrar modunu değiştirir: kapalı, parça veya sıra.",
            "Set the repeat mode: off, track, or queue.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(mod=secenek_adi("mod", "mode"))
    @app_commands.describe(mod=aciklama("Tekrar modu.", "Repeat mode."))
    @app_commands.choices(mod=_tekrar_secenekleri())
    async def tekrarla(
        self, interaction: discord.Interaction, mod: app_commands.Choice[str]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        esleme = {
            "off": wavelink.QueueMode.normal,
            "track": wavelink.QueueMode.loop,
            "queue": wavelink.QueueMode.loop_all,
        }
        player.queue.mode = esleme.get(mod.value, wavelink.QueueMode.normal)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Tekrar Modu Güncellendi", "Loop Mode Updated"),
                metin(
                    "Tekrar modu **{etiket}** olarak ayarlandı.",
                    "Loop mode set to **{etiket}**.",
                    etiket=tekrar_etiketi(player.queue.mode),
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("ses", "volume"),
        description=aciklama(
            "Ses seviyesini 1 ile 100 arasında ayarlar.",
            "Adjust playback volume between 1 and 100.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(seviye=secenek_adi("seviye", "level"))
    @app_commands.describe(
        seviye=aciklama("Ses düzeyi (1-100).", "Volume level (1-100)."),
    )
    async def ses(
        self,
        interaction: discord.Interaction,
        seviye: app_commands.Range[int, 1, 100],
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        await player.set_volume(seviye)
        if interaction.guild:
            await db.muzik_ayar_guncelle(interaction.guild.id, son_ses=seviye)
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Ses Seviyesi Ayarlandı", "Volume Updated"),
                metin(
                    "Ses düzeyi **%{seviye}** olarak ayarlandı.",
                    "Volume set to **{seviye}%**.",
                    seviye=seviye,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("cik", "leave"),
        description=aciklama(
            "Botu ses kanalından çıkarır ve sırayı kapatır.",
            "Disconnect the bot from the voice channel.",
        ),
    )
    @app_commands.guild_only()
    async def cik(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        sid = interaction.guild.id if interaction.guild else 0
        player.oto_calma = False
        player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.aktif_filtre = "kapali"
        player.bosta_sayaci_iptal()
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        if sid:
            await self._oturum_sil_guvenli(sid)
        await player.disconnect()
        if sid:
            await self.panel.sil_ve_temizle(player)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Ses Kanalından Ayrıldım", "Disconnected"),
                metin(
                    "Ses kanalından çıkış yapıldı.",
                    "Disconnected from the voice channel.",
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("otomatik", "autoplay"),
        description=aciklama(
            "Sıra bittiğinde benzer parçaları otomatik çalmayı açar veya kapatır.",
            "Toggle automatic playback of similar tracks when the queue ends.",
        ),
    )
    @app_commands.guild_only()
    async def otomatik(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        player = await self.etkilesim_oynatici_kontrol(interaction, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = not player.oto_calma
        player.autoplay = wavelink.AutoPlayMode.partial
        if player.oto_calma:
            self._siradakini_on_hazirla(player)
        else:
            player.on_hazir_oto_temizle()
        durum_str = metin("Açıldı", "Enabled") if player.oto_calma else metin("Kapatıldı", "Disabled")
        self.panel_guncelle_planla(player)
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin("Otomatik Çalma", "Autoplay"),
                metin(
                    "Otomatik çalma **{durum}**.",
                    "Autoplay is now **{durum}**.",
                    durum=durum_str,
                ),
            ),
        )

    @app_commands.command(
        name=komut_adi("dj-rol", "dj-role"),
        description=aciklama(
            "Müzik kontrolleri için isteğe bağlı DJ rolünü ayarlar veya kaldırır.",
            "Set or clear the optional DJ role for music controls.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.rename(rol=secenek_adi("rol", "role"))
    @app_commands.describe(
        rol=aciklama("DJ rolü (boş bırakırsan DJ kısıtlaması kalkar).", "DJ role (leave empty to allow everyone)."),
    )
    async def dj_rol(
        self, interaction: discord.Interaction, rol: discord.Role | None = None
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if interaction.guild is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        await db.muzik_ayar_guncelle(interaction.guild.id, dj_rol_id=rol.id if rol else None)
        if rol:
            mesaj = metin(
                "DJ rolü {rol} olarak ayarlandı.",
                "DJ role set to {rol}.",
                rol=rol.mention,
            )
        else:
            mesaj = metin(
                "DJ rolü kısıtlaması kaldırıldı; ses kanalındaki herkes müziği kontrol edebilir.",
                "DJ role restriction removed; anyone in the voice channel can control playback.",
            )
        await guvenli_yanit(
            interaction,
            view=basari_karti(metin("DJ Ayarı Güncellendi", "DJ Setting Updated"), mesaj),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("724", "247"),
        description=aciklama(
            "Botun ses kanalında 7/24 kalmasını (ve isterse canlı radyo çalmasını) açar/kapatır.",
            "Toggle 24/7 mode so the bot stays in voice (optionally streaming live radio).",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(radyo=secenek_adi("radyo", "radio"))
    @app_commands.describe(
        radyo=aciklama(
            "7/24 modunda sıra boşalınca çalacak canlı radyo türü (isteğe bağlı).",
            "Optional 24/7 radio genre when idle.",
        ),
    )
    @app_commands.choices(radyo=_724_radyo_secenekleri())
    async def mod_724(
        self,
        interaction: discord.Interaction,
        radyo: app_commands.Choice[str] | None = None,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        player_mevcut = self.oynatici_getir(interaction.guild)
        if not await self._dj_izni_var_mi(interaction.user, player_mevcut):
            await hata_gonder(interaction, "dj_gerekli")
            return

        mevcut_cfg = self._sunucu_724_bilgi(interaction.guild.id)
        secilen_radyo = None if (radyo is None or radyo.value == "yok") else radyo.value

        # Radyo parametresi verilmediyse toggle; radyo verildiyse açıp güncelle.
        if mevcut_cfg is not None and radyo is None:
            await db.muzik_ayar_guncelle(
                interaction.guild.id,
                mod_724_aktif=0,
                mod_724_radyo_tur=None,
            )
            self._mod_724_bellek.pop(interaction.guild.id, None)
            if player_mevcut is not None:
                player_mevcut.mod_724 = False
                if not player_mevcut.playing and player_mevcut.queue.is_empty:
                    self._bosta_ayrilma_planla(player_mevcut)
                self.panel_guncelle_planla(player_mevcut)
            await guvenli_yanit(
                interaction,
                view=bilgi_karti(
                    metin("7/24 Modu Kapatıldı", "24/7 Mode Disabled"),
                    metin(
                        "Bot artık 3 dakika boş kalınca kanaldan ayrılacak.",
                        "The bot will now disconnect after 3 minutes of inactivity.",
                    ),
                ),
                gizli=True,
            )
            return

        player = await self.baglan_veya_getir(interaction)
        if player is None or player.channel is None:
            return
        await db.muzik_ayar_guncelle(
            interaction.guild.id,
            mod_724_aktif=1,
            mod_724_ses_kanal_id=player.channel.id,
            mod_724_metin_kanal_id=interaction.channel_id,
            mod_724_radyo_tur=secilen_radyo,
        )
        self._mod_724_bellek[interaction.guild.id] = {
            "aktif": True,
            "ses_kanal_id": player.channel.id,
            "metin_kanal_id": interaction.channel_id,
            "radyo_tur": secilen_radyo,
        }
        player.mod_724 = True
        player.bosta_sayaci_iptal()
        if secilen_radyo and player.current is None:
            await self._radyo_baslat(player, secilen_radyo, interaction.user.id)
        self.panel_guncelle_planla(player, yeni_gonder=(player.current is not None))
        radyo_not = (
            metin(
                " • Canlı radyo: **{tur}**",
                " • Idle radio: **{tur}**",
                tur=secilen_radyo,
            )
            if secilen_radyo
            else ""
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("7/24 Modu Açıldı", "24/7 Mode Enabled"),
                metin(
                    "Bot **{kanal}** kanalında kesintisiz kalacak{ek}.",
                    "Staying 24/7 in **{kanal}**{ek}.",
                    kanal=player.channel.name,
                    ek=radyo_not,
                ),
            ),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("istek-kanal", "request-channel"),
        description=aciklama(
            "Komut yazmadan doğrudan şarkı/link atılan özel istek kanalını ayarlar.",
            "Set or clear a dedicated channel where plain messages queue music.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.rename(kanal=secenek_adi("kanal", "channel"))
    @app_commands.describe(
        kanal=aciklama(
            "İstek kanalı (boş bırakırsan özellik kapatılır).",
            "Text channel for music requests (leave empty to disable).",
        ),
    )
    async def istek_kanal(
        self, interaction: discord.Interaction, kanal: discord.TextChannel | None = None
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        if interaction.guild is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        await db.muzik_ayar_guncelle(
            interaction.guild.id,
            istek_kanal_id=kanal.id if kanal else None,
        )
        if kanal:
            self._istek_kanallari[interaction.guild.id] = kanal.id
            mesaj = metin(
                "{kanal} artık **Şarkı İstek Kanalı**. Bu kanala yazılan şarkı adı veya linkler otomatik sıraya eklenir.",
                "{kanal} is now the **Song Request Channel**. Plain queries or links posted there auto-queue.",
                kanal=kanal.mention,
            )
        else:
            self._istek_kanallari.pop(interaction.guild.id, None)
            mesaj = metin(
                "Özel şarkı istek kanalı kapatıldı.",
                "Dedicated song request channel disabled.",
            )
        await guvenli_yanit(
            interaction,
            view=basari_karti(metin("İstek Kanalı Güncellendi", "Request Channel Updated"), mesaj),
            gizli=True,
        )

    @app_commands.command(
        name=komut_adi("muzik-ozet", "wrapped"),
        description=aciklama(
            "Sunucunun veya bir üyenin en çok dinlenen şarkı, sanatçı ve DJ özetini gösterir.",
            "Show the Server or Personal Music Wrapped summary card.",
        ),
    )
    @app_commands.guild_only()
    @app_commands.rename(donem=secenek_adi("donem", "period"), uye=secenek_adi("uye", "member"))
    @app_commands.describe(
        donem=aciklama("Özet zaman aralığı.", "Time range for stats."),
        uye=aciklama("Belirli bir üyenin özetini görmek için seç (boş: sunucu).", "Optional member for personal stats."),
    )
    @app_commands.choices(donem=_wrapped_donem_secenekleri())
    async def muzik_ozet(
        self,
        interaction: discord.Interaction,
        donem: app_commands.Choice[str] | None = None,
        uye: discord.Member | None = None,
    ) -> None:
        await guvenli_ertele(interaction, gizli=False)
        if interaction.guild is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        secilen = donem.value if donem else "30g"
        ozet = await db.muzik_ozet_getir(
            interaction.guild.id,
            gun=_donem_gun(secilen),
            kullanici_id=uye.id if uye else None,
        )
        baslik_ad = uye.display_name if uye else interaction.guild.name
        gorunum = WrappedGorunumu(
            interaction.guild.id,
            baslik_ad,
            ozet,
            donem=secilen,
            kullanici_id=uye.id if uye else None,
        )
        await guvenli_yanit(interaction, view=gorunum)

    @app_commands.command(
        name=komut_adi("sozler", "lyrics"),
        description=aciklama(
            "Çalan veya aranan şarkının sözlerini sohbeti kirletmeden (gizli) gösterir.",
            "Show lyrics ephemerally for the current song or a search query.",
        ),
    )
    @app_commands.rename(sarki=secenek_adi("sarki", "query"))
    @app_commands.describe(
        sarki=aciklama("Şarkı adı (boş bırakırsan çalan parça).", "Song title (defaults to current track)."),
    )
    async def sozler(
        self, interaction: discord.Interaction, sarki: str | None = None
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        await self.etkilesim_sozleri_goster(interaction, sarki)

    # ── Prefix (!) Hızlı Alias Komutları (Tam DJ Yetki Paritesi) ──

    async def _prefix_oynatici_getir(
        self,
        ctx: commands.Context,
        *,
        baglan: bool = False,
        dj_gerekli: bool = False,
    ) -> MezarOynatici | None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return None
        uye_ses = getattr(ctx.author, "voice", None)
        if uye_ses is None or uye_ses.channel is None:
            await ctx.send(
                view=uyari_karti(
                    metin("Ses Kanalında Değilsin", "Not in a Voice Channel"),
                    metin("Önce bir ses kanalına katılmalısın.", "Join a voice channel first."),
                ),
                delete_after=8,
            )
            return None
        mevcut = self.oynatici_getir(ctx.guild)
        if mevcut is not None and mevcut.connected and (not baglan or self._dugum_hazir_mi()):
            if mevcut.channel and mevcut.channel.id != uye_ses.channel.id:
                await ctx.send(
                    view=uyari_karti(
                        metin("Farklı Ses Kanalı", "Different Voice Channel"),
                        metin("Botla aynı ses kanalında olmalısın.", "Be in the same voice channel as the bot."),
                    ),
                    delete_after=8,
                )
                return None
            if dj_gerekli and not await self._dj_izni_var_mi(ctx.author, mevcut):
                await ctx.send(view=hata_gorunumu("dj_gerekli"), delete_after=8)
                return None
            if ctx.channel:
                mevcut.metin_kanal_id = ctx.channel.id
            mevcut.bosta_sayaci_iptal()
            return mevcut
        if not baglan:
            await ctx.send(
                view=uyari_karti(
                    metin("Müzik Çalmıyor", "Nothing Playing"),
                    metin("Şu an aktif bir müzik oturumu yok.", "There is no active music session."),
                ),
                delete_after=8,
            )
            return None
        player, hata_kodu = await self._kanala_baglan_guvenli(
            ctx.guild,
            uye_ses.channel,
            ctx.channel.id if ctx.channel else None,
        )
        if player is None:
            await ctx.send(view=hata_gorunumu(hata_kodu or "bot_yetki_yok"), delete_after=8)
            return None
        return player

    @commands.command(name="cal", aliases=["oynat", "play", "p"])
    @commands.guild_only()
    async def prefix_cal(self, ctx: commands.Context, *, sarki: str) -> None:
        player = await self._prefix_oynatici_getir(ctx, baglan=True)
        if player is None:
            return
        if deezer_url_mi(sarki):
            dz_sonuc = await self._deezer_sorgu_isle(player, sarki, ctx.author.id)
            if dz_sonuc is None:
                await ctx.send(
                    view=uyari_karti(
                        metin("Parça Bulunamadı", "Track Not Found"),
                        metin("**{oge}** için sonuç bulunamadı.", "No results found for **{oge}**.", oge=sarki[:60]),
                    ),
                    delete_after=8,
                )
                return
            tur, ad, toplam, ilk_parca, hemen_baslat = dz_sonuc
            bilgi = parca_bilgisi_cikar(ilk_parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            if tur in ("album", "playlist"):
                await ctx.send(
                    view=basari_karti(
                        metin("Deezer Listesi Yüklendi", "Deezer List Queued"),
                        metin(
                            "**{ad}** (**{adet} parça**) — ilk: **{baslik}** (`{sure}`).",
                            "**{ad}** (**{adet} tracks**) — first: **{baslik}** (`{sure}`).",
                            ad=ad[:80],
                            adet=toplam,
                            baslik=bilgi.baslik[:70],
                            sure=sure,
                        ),
                    ),
                    delete_after=8,
                )
            elif hemen_baslat:
                await ctx.send(
                    view=basari_karti(
                        metin("Oynatma Başladı", "Playback Started"),
                        metin("**{baslik}** (`{sure}`) çalınıyor.", "Now playing **{baslik}** (`{sure}`).", baslik=bilgi.baslik[:90], sure=sure),
                    ),
                    delete_after=8,
                )
            else:
                await ctx.send(
                    view=basari_karti(
                        metin("Sıraya Eklendi", "Added to Queue"),
                        metin("**{baslik}** (`{sure}`) — sıra: **#{konum}**.", "Queued **{baslik}** (`{sure}`) — position **#{konum}**.", baslik=bilgi.baslik[:90], sure=sure, konum=len(player.queue)),
                    ),
                    delete_after=8,
                )
            self.panel_guncelle_planla(player, yeni_gonder=True)
            return
        sonuc = await self._sorgu_yukle(sarki)
        if not sonuc:
            await ctx.send(
                view=uyari_karti(
                    metin("Parça Bulunamadı", "Track Not Found"),
                    metin("**{oge}** için sonuç bulunamadı.", "No results found for **{oge}**.", oge=sarki[:60]),
                ),
                delete_after=8,
            )
            return
        hemen_baslat = not player.playing and not player.paused and player.current is None
        if isinstance(sonuc, wavelink.Playlist):
            parcalar = list(sonuc.tracks)
            if not parcalar:
                return
            for parca in parcalar:
                player.isteyen_kaydet(parca, ctx.author.id)
            player.capa_kaydet(parcalar[0])
            player.on_hazir_oto_temizle()
            if hemen_baslat:
                ilk = parcalar[0]
                for kalan in parcalar[1:]:
                    await player.queue.put_wait(kalan)
                player._kurtarma_sayaci += 1
                hazir_ilk = await self.parca_hazirla(ilk, player=player, isteyen_id=ctx.author.id)
                await player.play(hazir_ilk)
            else:
                await player.queue.put_wait(sonuc)
            self._siradakini_on_hazirla(player)
            await ctx.send(
                view=basari_karti(
                    metin("Çalma Listesi Sıraya Eklendi", "Playlist Added"),
                    metin("**{ad}** (**{adet} parça**) sıraya eklendi.", "Queued **{ad}** (**{adet} tracks**).", ad=sonuc.name[:80], adet=len(parcalar)),
                ),
                delete_after=8,
            )
            self.panel_guncelle_planla(player, yeni_gonder=True)
            return
        parca = sonuc[0] if url_mi(sarki) else (en_iyi_parca_sec(list(sonuc), sarki) or sonuc[0])
        player.isteyen_kaydet(parca, ctx.author.id)
        player.capa_kaydet(parca)
        if hemen_baslat:
            player.on_hazir_oto_temizle()
            player._kurtarma_sayaci += 1
            hazir_parca = await self.parca_hazirla(parca, player=player, isteyen_id=ctx.author.id)
            bilgi = parca_bilgisi_cikar(hazir_parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            await player.play(hazir_parca)
            await ctx.send(
                view=basari_karti(
                    metin("Oynatma Başladı", "Playback Started"),
                    metin("**{baslik}** (`{sure}`) çalınıyor.", "Now playing **{baslik}** (`{sure}`).", baslik=bilgi.baslik[:90], sure=sure),
                ),
                delete_after=8,
            )
            self.panel_guncelle_planla(player, yeni_gonder=True)
        else:
            bilgi = parca_bilgisi_cikar(parca)
            sure = zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi)
            await player.queue.put_wait(parca)
            player.on_hazir_oto_temizle()
            self._siradakini_on_hazirla(player)
            await ctx.send(
                view=basari_karti(
                    metin("Sıraya Eklendi", "Added to Queue"),
                    metin("**{baslik}** (`{sure}`) — sıra: **#{konum}**.", "Queued **{baslik}** (`{sure}`) — position **#{konum}**.", baslik=bilgi.baslik[:90], sure=sure, konum=len(player.queue)),
                ),
                delete_after=8,
            )
            self.panel_guncelle_planla(player, yeni_gonder=True)

    @commands.command(name="radyo", aliases=["radio", "fm"])
    @commands.guild_only()
    async def prefix_radyo(self, ctx: commands.Context, *, tur: str = "lofi") -> None:
        anahtar = radyo_tur_coz(tur)
        if anahtar is None:
            turler = ", ".join(f"`{k}`" for k in RADYO_ISTASYONLARI)
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Radyo Türü", "Invalid Radio Genre"),
                    metin("Kullanılabilir türler: {turler}", "Available genres: {turler}", turler=turler),
                ),
                delete_after=8,
            )
            return
        mevcut = self.oynatici_getir(ctx.guild)
        dj_kontrol = bool(mevcut is not None and mevcut.connected and (mevcut.playing or mevcut.paused))
        player = await self._prefix_oynatici_getir(ctx, baglan=True, dj_gerekli=dj_kontrol)
        if player is None:
            return
        baslatildi = await self._radyo_baslat(player, anahtar, ctx.author.id)
        if baslatildi is None:
            await ctx.send(
                view=uyari_karti(
                    metin("Radyo Açılamadı", "Radio Unavailable"),
                    metin("İstasyon şu an yanıt vermiyor. Başka bir tür dene.", "Station is currently unavailable. Try another genre."),
                ),
                delete_after=8,
            )
            return
        ad, sanatci = baslatildi
        await ctx.send(
            view=basari_karti(
                metin("24/7 Canlı Radyo", "24/7 Live Radio"),
                metin("**{ad}** (`{sanatci}`) canlı yayında.", "Streaming **{ad}** (`{sanatci}`) live.", ad=ad, sanatci=sanatci),
            ),
            delete_after=8,
        )
        self.panel_guncelle_planla(player, yeni_gonder=True)

    @commands.command(name="filtre", aliases=["filter", "efekt", "dsp", "fx"])
    @commands.guild_only()
    async def prefix_filtre(self, ctx: commands.Context, *, efekt: str = "kapali") -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        anahtar = filtre_ad_coz(efekt)
        if anahtar is None:
            secenekler = ", ".join(f"`{k}`" for k in FILTRE_SIRASI)
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Ses Efekti", "Invalid Audio Filter"),
                    metin("Kullanılabilir filtreler: {liste}", "Available filters: {liste}", liste=secenekler),
                ),
                delete_after=8,
            )
            return
        try:
            await self.filtre_uygula(player, anahtar)
        except (ValueError, wavelink.WavelinkException):
            return
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Ses Efekti Güncellendi", "Audio Filter Updated"),
                metin("Aktif DSP filtresi: **{etiket}**.", "Active DSP filter: **{etiket}**.", etiket=filtre_etiketi(anahtar)),
            ),
            delete_after=8,
        )

    @commands.command(name="bass", aliases=["bassboost"])
    @commands.guild_only()
    async def prefix_bass(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        yeni = "kapali" if player.aktif_filtre == "bass" else "bass"
        await self.filtre_uygula(player, yeni)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Bass Boost", "Bass Boost"),
                metin("Aktif DSP filtresi: **{etiket}**.", "Active DSP filter: **{etiket}**.", etiket=filtre_etiketi(yeni)),
            ),
            delete_after=8,
        )

    @commands.command(name="sar", aliases=["seek"])
    @commands.guild_only()
    async def prefix_sar(self, ctx: commands.Context, *, zaman: str) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None or player.current is None:
            return
        bilgi = parca_bilgisi_cikar(player.current)
        if bilgi.canli_mi or bilgi.sure_ms <= 0:
            await ctx.send(
                view=uyari_karti(
                    metin("Sarma Kullanılamaz", "Seeking Unavailable"),
                    metin("Canlı yayınlarda sarma desteklenmez.", "Seeking is unavailable on live streams."),
                ),
                delete_after=8,
            )
            return
        hedef_ms = zaman_konumu_coz(zaman, mevcut_ms=int(player.position or 0), toplam_ms=bilgi.sure_ms)
        if hedef_ms is None or hedef_ms < 0 or hedef_ms > bilgi.sure_ms:
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Konum", "Invalid Position"),
                    metin(
                        "Örnek: `1:30`, `+15`, `-10s`. Aralık: `0:00` – `{toplam}`.",
                        "Example: `1:30`, `+15`, `-10s`. Range: `0:00` – `{toplam}`.",
                        toplam=zaman_damgasi_bicimle(bilgi.sure_ms, milisaniye=True),
                    ),
                ),
                delete_after=8,
            )
            return
        await player.seek(hedef_ms)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Konum Güncellendi", "Seeked"),
                metin(
                    "**{baslik}** -> `{konum}`.",
                    "**{baslik}** -> `{konum}`.",
                    baslik=bilgi.baslik[:70],
                    konum=zaman_damgasi_bicimle(hedef_ms, milisaniye=True),
                ),
            ),
            delete_after=8,
        )

    @commands.command(name="simdi", aliases=["np", "now", "nowplaying"])
    @commands.guild_only()
    async def prefix_simdi(self, ctx: commands.Context) -> None:
        player = self.oynatici_getir(ctx.guild)
        if player is None or not player.connected or player.current is None:
            await ctx.send(
                view=uyari_karti(
                    metin("Müzik Çalmıyor", "Nothing Playing"),
                    metin("Şu an aktif bir müzik oturumu yok.", "There is no active music session."),
                ),
                delete_after=8,
            )
            return
        await self.panel.simdi_yenile(player, ctx.channel.id if ctx.channel else None)

    @commands.command(name="kaldir", aliases=["rm", "remove"])
    @commands.guild_only()
    async def prefix_kaldir(self, ctx: commands.Context, sira_no: int) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        if sira_no < 1 or sira_no > len(player.queue):
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Sıra Numarası", "Invalid Queue Position"),
                    metin("Sırada şu an **{adet}** parça var.", "There are currently **{adet}** tracks in the queue.", adet=len(player.queue)),
                ),
                delete_after=8,
            )
            return
        hedef = player.queue.peek(sira_no - 1)
        bilgi = parca_bilgisi_cikar(hedef)
        player.queue.delete(sira_no - 1)
        player.on_hazir_oto_temizle()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Parça Kaldırıldı", "Track Removed"),
                metin("**#{no}** **{baslik}** kaldırıldı.", "Removed **#{no}** **{baslik}**.", no=sira_no, baslik=bilgi.baslik[:80]),
            ),
            delete_after=8,
        )

    @commands.command(name="basaal", aliases=["jump", "basa-al", "skipto"])
    @commands.guild_only()
    async def prefix_basaal(self, ctx: commands.Context, sira_no: int) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        if sira_no < 1 or sira_no > len(player.queue):
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Sıra Numarası", "Invalid Queue Position"),
                    metin("Sırada şu an **{adet}** parça var.", "There are currently **{adet}** tracks in the queue.", adet=len(player.queue)),
                ),
                delete_after=8,
            )
            return
        hedef = player.queue.peek(sira_no - 1)
        player.queue.delete(sira_no - 1)
        if player.current is not None:
            player.gecmise_ekle(player.current)
            player.gecmis_anahtar_kaydet(player.current)
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.capa_kaydet(hedef)
        isteyen = player.isteyen_getir(hedef)
        hazir = await self.parca_hazirla(hedef, player=player, isteyen_id=isteyen)
        bilgi = parca_bilgisi_cikar(hazir)
        await player.play(hazir, replace=True)
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Parçaya Atlandı", "Jumped to Track"),
                metin("**#{no}** **{baslik}** şimdi çalıyor.", "Now playing **#{no}** **{baslik}**.", no=sira_no, baslik=bilgi.baslik[:80]),
            ),
            delete_after=8,
        )

    @commands.command(name="siratemizle", aliases=["clearq", "clearqueue", "qclear"])
    @commands.guild_only()
    async def prefix_siratemizle(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        adet = len(player.queue)
        player.liste_yukleme_iptal()
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        player.on_hazir_oto_temizle()
        self._siradakini_on_hazirla(player)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Sıra Temizlendi", "Queue Cleared"),
                metin("Sıradaki **{adet} parça** temizlendi.", "Cleared **{adet} tracks** from the queue.", adet=adet),
            ),
            delete_after=8,
        )

    @commands.command(name="atla", aliases=["skip", "s", "gec"])
    @commands.guild_only()
    async def prefix_atla(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=False)
        if player is None or player.current is None or not isinstance(ctx.author, discord.Member):
            return
        durum, detay = await self.atlama_isle(ctx.author, player)
        if durum == "atlandi":
            await ctx.send(
                view=bilgi_karti(
                    metin("Parça Atlandı", "Track Skipped"),
                    metin("**{baslik}** atlandı.", "Skipped **{baslik}**.", baslik=detay),
                ),
                delete_after=8,
            )
        elif durum == "oyla_atlandi":
            baslik, oran = detay.split("|", 1)
            await ctx.send(
                view=basari_karti(
                    metin("Oylama Tamamlandı", "Vote Skip Passed"),
                    metin("**{baslik}** oylamayla atlandı (`{oran}`).", "Skipped **{baslik}** by vote (`{oran}`).", baslik=baslik, oran=oran),
                ),
                delete_after=8,
            )
        elif durum in ("oy_kaydedildi", "zaten_oy"):
            await ctx.send(
                view=bilgi_karti(
                    metin("Atlama Oyu", "Vote Skip"),
                    metin("Oy durumu: **{oran}**.", "Vote status: **{oran}**.", oran=detay),
                ),
                delete_after=8,
            )

    @commands.command(name="duraklat", aliases=["pause"])
    @commands.guild_only()
    async def prefix_duraklat(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None or player.current is None:
            return
        await player.pause(True)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=bilgi_karti(
                metin("Duraklatıldı", "Paused"),
                metin("Devam için `!devam` yaz.", "Use `!resume` to continue."),
            ),
            delete_after=8,
        )

    @commands.command(name="devam", aliases=["resume", "unpause"])
    @commands.guild_only()
    async def prefix_devam(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None or player.current is None:
            return
        baslik = parca_bilgisi_cikar(player.current).baslik[:80]
        await player.pause(False)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=bilgi_karti(
                metin("Devam Ediyor", "Resumed"),
                metin("**{baslik}** sürdürüldü.", "Resumed **{baslik}**.", baslik=baslik),
            ),
            delete_after=8,
        )

    @commands.command(name="durdur", aliases=["stop"])
    @commands.guild_only()
    async def prefix_durdur(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = False
        player._oto_capa_parca = None
        player.aktif_filtre = "kapali"
        player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.autoplay = wavelink.AutoPlayMode.partial
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        try:
            await player.set_filters(wavelink.Filters())
        except (wavelink.WavelinkException, Exception):  # noqa: BLE001
            pass
        await player.stop(force=True)
        if ctx.guild:
            await self._oturum_sil_guvenli(ctx.guild.id)
        self.bosta_ayrilma_planla(player)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=bilgi_karti(
                metin("Durduruldu", "Stopped"),
                metin("Müzik, otomatik çalma ve sıra durduruldu.", "Music, autoplay, and queue stopped."),
            ),
            delete_after=8,
        )

    @commands.command(name="cik", aliases=["leave", "dc", "ayril"])
    @commands.guild_only()
    async def prefix_cik(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = False
        player.liste_yukleme_iptal()
        player.on_hazir_oto_temizle()
        player._kurtarma_sayaci += 1
        player.aktif_filtre = "kapali"
        player.autoplay = wavelink.AutoPlayMode.partial
        player.queue.clear()
        if hasattr(player, "auto_queue") and player.auto_queue is not None:
            player.auto_queue.clear()
        sid = player.guild.id if player.guild else 0
        if sid:
            await self._oturum_sil_guvenli(sid)
        await player.disconnect()
        if sid:
            await self.panel.sil_ve_temizle(player)
        await ctx.send(
            view=bilgi_karti(
                metin("Ayrıldım", "Disconnected"),
                metin("Ses kanalından çıkıldı.", "Left the voice channel."),
            ),
            delete_after=8,
        )

    @commands.command(name="sira", aliases=["queue", "q"])
    @commands.guild_only()
    async def prefix_sira(self, ctx: commands.Context) -> None:
        player = self.oynatici_getir(ctx.guild)
        if player is None or (player.current is None and player.queue.is_empty):
            await ctx.send(
                view=bilgi_karti(metin("Çalma Sırası", "Music Queue"), metin("Sıra boş.", "Queue is empty.")),
                delete_after=8,
            )
            return
        gorunum = sira_karti_olustur(player)
        sure_sn = 30 if len(player.queue) > 10 else 8
        await ctx.send(view=gorunum, delete_after=sure_sn)

    @commands.command(name="ses", aliases=["vol", "volume"])
    @commands.guild_only()
    async def prefix_ses(self, ctx: commands.Context, seviye: int) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        seviye = max(1, min(100, seviye))
        await player.set_volume(seviye)
        if ctx.guild:
            await db.muzik_ayar_guncelle(ctx.guild.id, son_ses=seviye)
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=basari_karti(
                metin("Ses Ayarlandı", "Volume Updated"),
                metin("Ses seviyesi **%{ses}** yapıldı.", "Volume set to **{ses}%**.", ses=seviye),
            ),
            delete_after=8,
        )

    @commands.command(name="otomatik", aliases=["autoplay", "auto", "oto"])
    @commands.guild_only()
    async def prefix_otomatik(self, ctx: commands.Context) -> None:
        player = await self._prefix_oynatici_getir(ctx, dj_gerekli=True)
        if player is None:
            return
        player.oto_calma = not player.oto_calma
        player.autoplay = wavelink.AutoPlayMode.partial
        if player.oto_calma:
            self._siradakini_on_hazirla(player)
        else:
            player.on_hazir_oto_temizle()
        durum_str = metin("Açıldı", "Enabled") if player.oto_calma else metin("Kapatıldı", "Disabled")
        self.panel_guncelle_planla(player)
        await ctx.send(
            view=bilgi_karti(
                metin("Otomatik Çalma", "Autoplay"),
                metin("Otomatik çalma **{durum}**.", "Autoplay is now **{durum}**.", durum=durum_str),
            ),
            delete_after=8,
        )

    @commands.command(name="724", aliases=["247", "surekli"])
    @commands.guild_only()
    async def prefix_724(self, ctx: commands.Context, *, tur: str | None = None) -> None:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return
        mevcut_p = self.oynatici_getir(ctx.guild)
        if not await self._dj_izni_var_mi(ctx.author, mevcut_p):
            await ctx.send(view=hata_gorunumu("dj_gerekli"), delete_after=8)
            return
        radyo_tur = radyo_tur_coz(tur) if tur else None
        if tur and radyo_tur is None and tur.strip().lower() not in ("kapat", "off", "yok"):
            turler = ", ".join(f"`{k}`" for k in RADYO_ISTASYONLARI)
            await ctx.send(
                view=uyari_karti(
                    metin("Geçersiz Radyo Türü", "Invalid Radio Genre"),
                    metin("Türler: {turler}", "Genres: {turler}", turler=turler),
                ),
                delete_after=8,
            )
            return
        mevcut_cfg = self._sunucu_724_bilgi(ctx.guild.id)
        kapat = (tur and tur.strip().lower() in ("kapat", "off")) or (mevcut_cfg is not None and tur is None)
        if kapat:
            await db.muzik_ayar_guncelle(ctx.guild.id, mod_724_aktif=0, mod_724_radyo_tur=None)
            self._mod_724_bellek.pop(ctx.guild.id, None)
            if mevcut_p is not None:
                mevcut_p.mod_724 = False
                if not mevcut_p.playing and mevcut_p.queue.is_empty:
                    self._bosta_ayrilma_planla(mevcut_p)
                self.panel_guncelle_planla(mevcut_p)
            await ctx.send(
                view=bilgi_karti(metin("7/24 Modu Kapatıldı", "24/7 Mode Disabled"), metin("Bot boş kalınca ayrılacak.", "Bot will leave when idle.")),
                delete_after=8,
            )
            return
        player = await self._prefix_oynatici_getir(ctx, baglan=True)
        if player is None or player.channel is None:
            return
        await db.muzik_ayar_guncelle(
            ctx.guild.id,
            mod_724_aktif=1,
            mod_724_ses_kanal_id=player.channel.id,
            mod_724_metin_kanal_id=ctx.channel.id if ctx.channel else None,
            mod_724_radyo_tur=radyo_tur,
        )
        self._mod_724_bellek[ctx.guild.id] = {
            "aktif": True,
            "ses_kanal_id": player.channel.id,
            "metin_kanal_id": ctx.channel.id if ctx.channel else None,
            "radyo_tur": radyo_tur,
        }
        player.mod_724 = True
        player.bosta_sayaci_iptal()
        if radyo_tur and player.current is None:
            await self._radyo_baslat(player, radyo_tur, ctx.author.id)
        self.panel_guncelle_planla(player, yeni_gonder=(player.current is not None))
        await ctx.send(
            view=basari_karti(
                metin("7/24 Modu Açıldı", "24/7 Mode Enabled"),
                metin("Bot **{kanal}** kanalında kesintisiz kalacak.", "Staying 24/7 in **{kanal}**.", kanal=player.channel.name),
            ),
            delete_after=8,
        )

    @commands.command(name="wrapped", aliases=["muzikozet", "topmuzik", "muzikstat"])
    @commands.guild_only()
    async def prefix_wrapped(self, ctx: commands.Context, donem: str = "30g") -> None:
        if ctx.guild is None:
            return
        secilen = donem.lower() if donem.lower() in ("7g", "30g", "tum") else "30g"
        ozet = await db.muzik_ozet_getir(ctx.guild.id, gun=_donem_gun(secilen))
        await ctx.send(
            view=WrappedGorunumu(ctx.guild.id, ctx.guild.name, ozet, donem=secilen),
            delete_after=120,
        )

    @commands.command(name="sozler", aliases=["lyrics", "soz"])
    @commands.guild_only()
    async def prefix_sozler(self, ctx: commands.Context, *, sarki: str | None = None) -> None:
        baslik = (sarki or "").strip()
        sanatci = ""
        sure_ms = 0
        if not baslik:
            player = self.oynatici_getir(ctx.guild)
            if player is None or player.current is None:
                await ctx.send(view=hata_gorunumu("muzik_calmiyor"), delete_after=8)
                return
            bilgi = parca_bilgisi_cikar(player.current)
            baslik, sanatci, sure_ms = bilgi.baslik, bilgi.sanatci, bilgi.sure_ms
        sonuc = await sozleri_getir(baslik, sanatci, sure_ms)
        if sonuc is None:
            await ctx.send(
                view=uyari_karti(
                    metin("Sözler Bulunamadı", "Lyrics Not Found"),
                    metin("**{baslik}** için söz bulunamadı.", "No lyrics found for **{baslik}**.", baslik=baslik[:80]),
                ),
                delete_after=10,
            )
            return
        k_baslik, k_sanatci, sozler = sonuc
        await ctx.send(view=sozler_karti_olustur(k_baslik, k_sanatci, sozler), delete_after=45)

    @commands.command(name="favori", aliases=["fav", "begen"])
    @commands.guild_only()
    async def prefix_favori(self, ctx: commands.Context) -> None:
        player = self.oynatici_getir(ctx.guild)
        if player is None or player.current is None:
            await ctx.send(view=hata_gorunumu("muzik_calmiyor"), delete_after=8)
            return
        if _ekstra_dict(player.current).get("radyo_mu"):
            await ctx.send(
                view=uyari_karti(
                    metin("Favoriye Eklenemez", "Cannot Favorite"),
                    metin("Canlı radyo favorilere eklenemez.", "Live radio cannot be favorited."),
                ),
                delete_after=8,
            )
            return
        eklendi, adet, liste_adi = await self._favori_kaydet_isle(ctx.author.id, player.current)
        bilgi = parca_bilgisi_cikar(player.current)
        kart = (
            basari_karti(
                metin("Favorilere Eklendi", "Added to Favorites"),
                metin("**{b}** → **{l}** (`{a}`)", "**{b}** → **{l}** (`{a}`)", b=bilgi.baslik[:70], l=liste_adi, a=adet),
            )
            if eklendi
            else bilgi_karti(
                metin("Zaten Favorilerde", "Already Favorited"),
                metin("**{b}** zaten **{l}** listende.", "**{b}** is already in **{l}**.", b=bilgi.baslik[:70], l=liste_adi),
            )
        )
        await ctx.send(view=kart, delete_after=8)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MuzikCog(bot))
