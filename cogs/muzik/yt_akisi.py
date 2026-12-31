"""
MezarBot v2 — Yerel (127.0.0.1) Çerezsiz Evrensel Ses/Video Akış Vekili + 5 GB Opus Kasası.

Mimari:
1. %100 çerezsiz YouTube profil zinciri: `visionos` -> `deno` -> `tv_embedded,web_embedded`.
2. Evrensel URL akış motoru (`/u/{anahtar}.webm`):
   - TikTok, Instagram Reels, X/Twitter, SoundCloud, Bandcamp, Twitch, Kick, Vimeo,
     Reddit, Facebook, Dailymotion, YouTube Shorts/Live ve doğrudan MP3/MP4/M4A/OGG/WAV/HLS
     bağlantılarını %100 çerezsiz `yt-dlp` (+ mevcutsa `ffmpeg` libopus WebM transcode) ile çözer.
   - Katı SSRF koruması (`guvenli_genel_url_mi`): yalnızca `http`/`https`, özel/loopback/link-local
     IP literallerini ve DNS çözümlemelerini engeller.
3. Sınırlı 5 GB disk LRU Opus kasası (`~/mezarbot-v2/data/opus_kasa/`, 1.5 GB boş disk tabanı):
   - Tamamlanmış <= 25 MB YouTube parçaları atomik `.tmp` + `os.replace()` ile
     `{vid}.webm` + `{vid}.meta.json` olarak saklanır.
   - Diskte bulunan parçalarda `cozumle()` ve `/stream/{vid}.webm` sıfır `yt-dlp`
     ve sıfır YouTube isteğiyle doğrudan yerel diskten (`200`, `HEAD`, `206 Range`)
     < 1 ms TTFB ile hizmet verir.
4. RAM önbelleği (160 YT + 120 evrensel URL kaydı, TTL = min(20 dk, expire - 120 sn)) +
   per-anahtar ref-counted `asyncio.Lock` deduplication + ilk 64 KB (`ilk_64k`) anlık önek.
5. Arka plan kasa indiricisi (`Semaphore(1)`) ön plan oynatmasını yavaşlatmadan
   `mod="dogrudan"` parçaları diske indirir; `durdur()` tüm görev ve süreçleri
   temiz kapatır.
6. Upstream `403` durumunda ilgili RAM kaydı geçersiz kılınır ve bir kez yeniden
   çözülür; doğrudan Range 403 verirse temiz `yt-dlp -o -` alt süreç yedeği devreye
   girer. İstemci erken bağlantı kapattığında sıfır `aiohttp.server` traceback üretir.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import sys
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin, urlparse

import aiohttp
from aiohttp import web
from aiohttp.client_exceptions import ClientConnectionResetError

from utils.guvenlik import alt_surec_ortami, hassas_metin_maskele

try:
    import yt_dlp as _YTDLP_MODUL  # type: ignore[import-not-found]
except Exception:  # noqa: BLE001
    _YTDLP_MODUL = None

logger = logging.getLogger("MezarBot.Muzik.YtAkisi")

def _ytdlp_yolu_bul() -> str:
    python_dizin = os.path.dirname(sys.executable) if sys.executable else ""
    adaylar = [
        os.path.join(python_dizin, "yt-dlp") if python_dizin else "",
        os.path.join(python_dizin, "yt-dlp.exe") if python_dizin else "",
        "/home/kutay/mezarbot-v2/venv/bin/yt-dlp",
        "/home/kutay/mezarbot/venv/bin/yt-dlp",
    ]
    for yol in adaylar:
        if yol and os.path.isfile(yol):
            return yol
    return shutil.which("yt-dlp") or "yt-dlp"


YTDLP_YOL = _ytdlp_yolu_bul()
DENO_YOL = (
    "/home/kutay/.deno/bin/deno"
    if os.path.isfile("/home/kutay/.deno/bin/deno")
    else (shutil.which("deno") or "/usr/local/bin/deno")
)
FFMPEG_YOL = "/home/kutay/mezarbot/bin/ffmpeg"
NODE_YOL = "/usr/bin/node"
AKIS_HOST = "127.0.0.1"
AKIS_PORT = 2339

KASA_DIZIN = "/home/kutay/mezarbot-v2/data/opus_kasa"
KASA_MAKS_BAYT = int(
    os.getenv("MEZAR_KASA_MAKS_BAYT", str(int(3.2 * 1024 * 1024 * 1024)))
)  # 3.2 GiB
KASA_MIN_BOS_DISK_BAYT = int(
    os.getenv("MEZAR_KASA_MIN_BOS_DISK_BAYT", str(2 * 1024 * 1024 * 1024))
)  # 2.0 GiB boş disk emniyet tabanı
KASA_MAKS_DOSYA_BAYT = 25 * 1024 * 1024  # 25 MB
KASA_INDIRME_ESZAMANLILIK = 1
KASA_YAZMA_TAMPONU = 256 * 1024

ONBELLEK_MAKS_KAYIT = 160
URL_ONBELLEK_MAKS_KAYIT = 120
ONBELLEK_MAKS_TTL_SN = 20 * 60.0
EXPIRE_GUVENLIK_PAYI_SN = 120.0
ALT_SUREC_TTL_SN = 300.0
ILK_ONBELLEK_BOYUT = 65536
AKIS_PARCA_BOYUTU = 65536
UPSTREAM_SEGMENT_BOYUTU = 4 * 1024 * 1024
YTDLP_META_ZAMAN_ASIMI_SN = 20.0
ON_HAZIRLAMA_ESZAMANLILIK = 2

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_URL_ANAHTAR_RE = re.compile(r"^[a-f0-9]{16,32}$")
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$", re.IGNORECASE)

_COZUM_PROFILLERI: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("visionos", ("--extractor-args", "youtube:player_client=visionos")),
    ("mediaconnect", ("--extractor-args", "youtube:player_client=mediaconnect")),
    (
        "tv_simply",
        (
            "--js-runtimes",
            f"deno:{DENO_YOL}",
            "--extractor-args",
            "youtube:player_client=tv_simply",
        ),
    ),
    (
        "embedded",
        (
            "--js-runtimes",
            f"deno:{DENO_YOL}",
            "--extractor-args",
            "youtube:player_client=tv_embedded,web_embedded",
        ),
    ),
)

_YTDLP_FORMAT_SECICI = (
    "bestaudio[acodec=opus][abr>=100]/bestaudio[ext=webm][abr>=100]/"
    "bestaudio[acodec=opus][tbr>=100]/bestaudio[ext=m4a][abr>=100]/"
    "bestaudio[acodec=opus]/bestaudio[ext=webm]/bestaudio[ext=m4a]/bestaudio/best"
)
_YTDLP_SICAK_ISCI_SAYISI = 2
_YTDLP_ALINACAK_ALANLAR: tuple[str, ...] = (
    "url",
    "ext",
    "http_headers",
    "filesize",
    "filesize_approx",
    "title",
    "track",
    "artist",
    "creator",
    "uploader",
    "channel",
    "uploader_id",
    "duration",
    "is_live",
    "live_status",
    "thumbnail",
    "webpage_url",
    "extractor_key",
    "extractor",
    "protocol",
    "vcodec",
    "acodec",
    "abr",
    "tbr",
    "asr",
    "format_id",
)

_EXT_MIME_HARITASI = {
    "webm": "audio/webm",
    "m4a": "audio/mp4",
    "mp4": "audio/mp4",
    "ogg": "audio/ogg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "flac": "audio/flac",
}

_LAVALINK_DOGRUDAN_EXTLER: frozenset[str] = frozenset(
    {"webm", "m4a", "mp3", "ogg", "opus", "aac", "wav", "flac", "mp4"}
)
_DOGRUDAN_SES_UZANTILARI: frozenset[str] = frozenset(
    {"webm", "m4a", "mp3", "ogg", "opus", "aac", "wav", "flac"}
)
_DOGRUDAN_PROTOKOLLER: frozenset[str] = frozenset({"", "http", "https"})
_YASAK_HOSTLAR: frozenset[str] = frozenset(
    {"localhost", "ip6-localhost", "ip6-loopback"}
)
_YASAK_HOST_SON_EKLERI: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".home.arpa",
)

_KAPANIS_HATALARI = (
    ConnectionError,
    ClientConnectionResetError,
    aiohttp.ClientError,
    asyncio.CancelledError,
    web.HTTPException,
)


def _ffmpeg_yolu_bul() -> str | None:
    if FFMPEG_YOL and os.path.isfile(FFMPEG_YOL) and os.access(FFMPEG_YOL, os.X_OK):
        return FFMPEG_YOL
    return shutil.which("ffmpeg")


_NAT64_AGI = ipaddress.IPv6Network("64:ff9b::/96")


def _genel_ip_mi(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip.sixtofour is not None:
            ip = ip.sixtofour
        elif ip.teredo is not None:
            sunucu_ip, istemci_ip = ip.teredo
            return _genel_ip_mi(sunucu_ip) and _genel_ip_mi(istemci_ip)
        elif ip in _NAT64_AGI:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def guvenli_genel_url_mi(url: str) -> bool:
    """
    Katı SSRF koruması: yalnızca genel internet `http`/`https` adreslerine izin verir.
    `localhost`, özel/loopback/link-local/multicast/reserved IP literallerini ve bu IP'lere
    çözümlenen DNS kayıtlarını (fail-closed) reddeder.
    """
    if not isinstance(url, str):
        return False
    temiz = url.strip()
    if not temiz or len(temiz) > 4096 or any(ch.isspace() or ord(ch) < 32 for ch in temiz):
        return False
    try:
        ayrik = urlparse(temiz)
    except ValueError:
        return False
    if ayrik.scheme.lower() not in ("http", "https"):
        return False
    try:
        port = ayrik.port
    except ValueError:
        return False
    host = (ayrik.hostname or "").rstrip(".").lower()
    if not host:
        return False
    if host in _YASAK_HOSTLAR or host.endswith(_YASAK_HOST_SON_EKLERI):
        return False

    try:
        ip_literal = ipaddress.ip_address(host)
    except ValueError:
        ip_literal = None

    if ip_literal is not None:
        return _genel_ip_mi(ip_literal)

    hedef_port = port or (443 if ayrik.scheme.lower() == "https" else 80)
    try:
        kayitlar = socket.getaddrinfo(host, hedef_port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    if not kayitlar:
        return False

    cozuldu = False
    for _fam, _typ, _proto, _canon, sockaddr in kayitlar:
        if not sockaddr:
            continue
        ham_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ham_ip)
        except ValueError:
            return False
        if not _genel_ip_mi(ip_obj):
            return False
        cozuldu = True
    return cozuldu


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
    if liste.startswith(("RD", "LM", "WL", "LL")):
        return False
    return True


def _url_anahtar_uret(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]


@dataclass(slots=True, frozen=True)
class UrlMedyaBilgisi:
    anahtar: str
    baslik: str
    sanatci: str
    sure_ms: int
    canli_mi: bool
    kaynak_url: str
    kapak_url: str
    cikarici: str


def youtube_video_id_cikar(uri_veya_id: str | None) -> str | None:
    """YouTube URL'sinden veya ham 11 karakterlik kimlikten video ID çıkarır."""
    if not uri_veya_id:
        return None
    temiz = uri_veya_id.strip()
    if _VIDEO_ID_RE.match(temiz):
        return temiz
    hedef = temiz
    if "://" not in hedef and "youtu" in hedef.lower():
        hedef = f"https://{hedef}"
    try:
        ayrik = urlparse(hedef)
    except ValueError:
        return None
    host = (ayrik.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host == "youtu.be":
        aday = ayrik.path.strip("/").split("/", 1)[0]
        return aday if _VIDEO_ID_RE.match(aday) else None
    if host in (
        "youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
    ):
        qs = parse_qs(ayrik.query)
        if qs.get("v"):
            aday = qs["v"][0]
            return aday if _VIDEO_ID_RE.match(aday) else None
        parca = ayrik.path.strip("/").split("/")
        if len(parca) >= 2 and parca[0] in ("shorts", "embed", "live"):
            aday = parca[1]
            return aday if _VIDEO_ID_RE.match(aday) else None
    return None


@dataclass(slots=True)
class _AkisKaydi:
    video_id: str
    mod: str  # "dogrudan" | "alt_surec"
    son_kullanma: float  # time.monotonic()
    content_type: str = "audio/webm"
    content_length: int | None = None
    stream_url: str = ""
    http_headers: dict[str, str] | None = None
    ilk_64k: bytes = b""
    profil: str = "visionos"
    canli_mi: bool = False


@dataclass(slots=True)
class _UrlAkisKaydi:
    anahtar: str
    hedef_url: str
    medya: UrlMedyaBilgisi
    mod: str  # "dogrudan" | "ffmpeg" | "alt_surec" | "yt_yonlendir"
    son_kullanma: float  # time.monotonic()
    content_type: str = "audio/webm"
    content_length: int | None = None
    stream_url: str = ""
    http_headers: dict[str, str] | None = None
    ilk_64k: bytes = b""
    yt_video_id: str | None = None
    profil: str = ""


def _url_medya_cikar(
    anahtar: str, hedef_url: str, bilgi: dict[str, object], *, yt_vid: str | None = None
) -> UrlMedyaBilgisi:
    ayrik = urlparse(hedef_url)
    varsayilan_baslik = (
        os.path.basename(ayrik.path.rstrip("/")) or ayrik.hostname or "Medya"
    )
    ham_baslik = str(bilgi.get("track") or bilgi.get("title") or "").strip()
    baslik = ham_baslik or varsayilan_baslik

    sanatci = ""
    for alan in ("artist", "creator", "uploader", "channel", "uploader_id"):
        deger = str(bilgi.get(alan) or "").strip()
        if deger:
            sanatci = deger
            break
    cikarici = str(bilgi.get("extractor_key") or bilgi.get("extractor") or "Generic").strip()
    if not sanatci:
        sanatci = cikarici if cikarici.lower() != "generic" else (ayrik.hostname or "")

    sure_raw = bilgi.get("duration")
    sure_ms = 0
    if isinstance(sure_raw, (int, float)) and not isinstance(sure_raw, bool) and sure_raw > 0:
        sure_ms = int(round(float(sure_raw) * 1000.0))

    canli_mi = bool(bilgi.get("is_live")) or (
        str(bilgi.get("live_status") or "").strip().lower() == "is_live"
    )
    if canli_mi:
        sure_ms = 0

    kaynak_aday = str(bilgi.get("webpage_url") or "").strip()
    if kaynak_aday.startswith(("http://", "https://")):
        kaynak_url = kaynak_aday
    elif yt_vid:
        kaynak_url = f"https://www.youtube.com/watch?v={yt_vid}"
    else:
        kaynak_url = hedef_url

    kapak_aday = str(bilgi.get("thumbnail") or "").strip()
    if kapak_aday.startswith(("http://", "https://")):
        kapak_url = kapak_aday
    elif yt_vid:
        kapak_url = f"https://i.ytimg.com/vi/{yt_vid}/hqdefault.jpg"
    else:
        kapak_url = ""

    return UrlMedyaBilgisi(
        anahtar=anahtar,
        baslik=baslik,
        sanatci=sanatci,
        sure_ms=sure_ms,
        canli_mi=canli_mi,
        kaynak_url=kaynak_url,
        kapak_url=kapak_url,
        cikarici=cikarici,
    )


@dataclass(slots=True, frozen=True)
class _KasaKaydi:
    video_id: str
    veri_yol: str
    meta_yol: str
    content_type: str
    content_length: int


def _url_expire_ts_cikar(url: str) -> float | None:
    try:
        qs = parse_qs(urlparse(url).query)
        ham = qs.get("expire")
        if ham:
            return float(ham[0])
    except (ValueError, TypeError):
        pass
    return None


def _ttl_hesapla(stream_url: str) -> float:
    expire_ts = _url_expire_ts_cikar(stream_url)
    if expire_ts is None:
        return ONBELLEK_MAKS_TTL_SN
    kalan = expire_ts - time.time() - EXPIRE_GUVENLIK_PAYI_SN
    return max(0.0, min(ONBELLEK_MAKS_TTL_SN, kalan))


def _content_type_temizle(ham_ct: str | None, ext: str | None) -> str:
    if ham_ct:
        temel = ham_ct.split(";", 1)[0].strip().lower()
        if temel.startswith("audio/") or temel.startswith("video/"):
            return temel
    if ext:
        return _EXT_MIME_HARITASI.get(ext.strip().lower(), "audio/webm")
    return "audio/webm"


def _content_range_toplam_coz(header_val: str | None) -> int | None:
    if not header_val:
        return None
    m = _CONTENT_RANGE_RE.match(header_val.strip())
    if not m or m.group(3) == "*":
        return None
    try:
        deger = int(m.group(3))
        return deger if deger > 0 else None
    except ValueError:
        return None


def _range_baslik_coz(
    range_hdr: str | None, toplam: int | None
) -> tuple[bool, int, int | None, bool]:
    """Dönüş: (range_mi, baslangic, bitis_dahil, gecersiz_416_mi)."""
    if not range_hdr:
        return False, 0, (toplam - 1 if toplam is not None else None), False
    m = _RANGE_RE.match(range_hdr.strip())
    if not m:
        return False, 0, (toplam - 1 if toplam is not None else None), False
    bas_s, son_s = m.group(1), m.group(2)
    if not bas_s and not son_s:
        return False, 0, (toplam - 1 if toplam is not None else None), False
    if not bas_s:
        if toplam is None:
            return False, 0, None, False
        suffix = int(son_s)
        if suffix <= 0:
            return True, 0, None, True
        return True, max(0, toplam - suffix), toplam - 1, False
    bas = int(bas_s)
    if toplam is not None and bas >= toplam:
        return True, bas, None, True
    if son_s:
        son = int(son_s)
        if son < bas:
            return True, bas, None, True
        if toplam is not None:
            son = min(son, toplam - 1)
        return True, bas, son, False
    return True, bas, (toplam - 1 if toplam is not None else None), False


def _headerlari_hazirla(ham: dict[str, object] | None) -> dict[str, str]:
    temiz: dict[str, str] = {}
    if isinstance(ham, dict):
        for k, v in ham.items():
            kl = str(k).strip()
            if not kl or kl.lower() in ("host", "range", "content-length"):
                continue
            temiz[kl] = str(v)
    temiz.setdefault("Accept-Encoding", "identity")
    return temiz


def _istemci_kapandi_mi(request: web.Request) -> bool:
    transport = request.transport
    return transport is None or transport.is_closing()


def _dosya_sil(yol: str) -> None:
    try:
        os.unlink(yol)
    except OSError:
        pass


def _kasa_dilim_oku(yol: str, bas: int, boyut: int) -> bytes:
    with open(yol, "rb") as fp:
        fp.seek(bas)
        return fp.read(boyut)


class _YtdlpSessizLogger:
    """Sıcak yt_dlp.YoutubeDL çağrılarında stderr gürültüsünü bastırıp son hatayı yakalar."""

    __slots__ = ("son_hata",)

    def __init__(self) -> None:
        self.son_hata: str = ""

    def debug(self, msg: str) -> None:
        return None

    def info(self, msg: str) -> None:
        return None

    def warning(self, msg: str) -> None:
        return None

    def error(self, msg: str) -> None:
        temiz = str(msg or "").strip()
        if temiz:
            self.son_hata = temiz


def _ytdlp_secenekleri_hazirla(
    ek_arg: tuple[str, ...], format_spec: str
) -> dict[str, object]:
    """CLI `ek_arg` bayraklarını `yt_dlp.YoutubeDL` sözlük seçeneklerine çevirir (%100 çerezsiz)."""
    secenekler: dict[str, object] = {
        "format": format_spec,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "nocheckcertificate": False,
        "socket_timeout": 10,
        "ignore_no_formats_error": False,
    }
    extractor_args: dict[str, dict[str, list[str]]] = {}
    js_runtimes: dict[str, dict[str, str]] = {}

    i = 0
    uzunluk = len(ek_arg)
    while i < uzunluk:
        arg = ek_arg[i]
        deger: str | None = None
        if arg in ("--extractor-args", "--js-runtimes", "--ffmpeg-location"):
            if i + 1 < uzunluk:
                deger = ek_arg[i + 1]
                i += 2
            else:
                i += 1
                continue
        elif arg.startswith("--extractor-args="):
            arg, deger = "--extractor-args", arg.split("=", 1)[1]
            i += 1
        elif arg.startswith("--js-runtimes="):
            arg, deger = "--js-runtimes", arg.split("=", 1)[1]
            i += 1
        elif arg.startswith("--ffmpeg-location="):
            arg, deger = "--ffmpeg-location", arg.split("=", 1)[1]
            i += 1
        else:
            i += 1
            continue

        if not deger:
            continue

        if arg == "--extractor-args":
            cikarici, ayirici, govde = deger.partition(":")
            cikarici_ad = cikarici.strip().lower()
            if not ayirici or not cikarici_ad:
                continue
            hedef = extractor_args.setdefault(cikarici_ad, {})
            for parca in govde.split(";"):
                temiz_p = parca.strip()
                if not temiz_p:
                    continue
                if "=" in temiz_p:
                    k, v = temiz_p.split("=", 1)
                    anahtar = k.strip()
                    if anahtar:
                        degerler = [x.strip() for x in v.split(",") if x.strip()]
                        hedef[anahtar] = degerler or [""]
                else:
                    hedef[temiz_p] = [""]
        elif arg == "--js-runtimes":
            rt_ad, ayirici, rt_yol = deger.partition(":")
            rt_temiz = rt_ad.strip().lower()
            if not rt_temiz:
                continue
            if ayirici and rt_yol.strip():
                js_runtimes[rt_temiz] = {"path": rt_yol.strip()}
            else:
                js_runtimes[rt_temiz] = {}
        elif arg == "--ffmpeg-location":
            secenekler["ffmpeg_location"] = deger.strip()

    if extractor_args:
        secenekler["extractor_args"] = extractor_args
    if js_runtimes:
        secenekler["js_runtimes"] = js_runtimes
    return secenekler


def _ytdlp_bilgi_normalize(ham: object) -> dict[str, object] | None:
    """`yt_dlp.YoutubeDL.extract_info()` çıktısını alt süreç `-j` ile uyumlu sözlüğe indirger."""
    if not isinstance(ham, dict):
        return None
    ust_meta = ham
    kaynak: dict[str, object] = ham

    entries = kaynak.get("entries")
    if (
        not kaynak.get("url")
        and not kaynak.get("requested_formats")
        and entries is not None
        and not isinstance(entries, (str, bytes, dict))
        and hasattr(entries, "__iter__")
    ):
        secilen_oge: dict[str, object] | None = None
        for oge in entries:  # type: ignore[union-attr]
            if isinstance(oge, dict):
                secilen_oge = oge
                break
        if secilen_oge is None:
            return None
        kaynak = secilen_oge

    sonuc: dict[str, object] = {}
    for alan in _YTDLP_ALINACAK_ALANLAR:
        if alan in kaynak and kaynak[alan] is not None:
            sonuc[alan] = kaynak[alan]
        elif alan in ust_meta and ust_meta[alan] is not None:
            sonuc[alan] = ust_meta[alan]

    req_fmts = kaynak.get("requested_formats")
    if isinstance(req_fmts, (list, tuple)) and req_fmts:
        secilen_fmt: dict[str, object] | None = None
        for fmt in req_fmts:
            if not isinstance(fmt, dict) or not fmt.get("url"):
                continue
            ac = str(fmt.get("acodec") or "").strip().lower()
            vc = str(fmt.get("vcodec") or "").strip().lower()
            if ac and ac != "none" and (not vc or vc == "none"):
                secilen_fmt = fmt
                break
        if secilen_fmt is None:
            for fmt in req_fmts:
                if not isinstance(fmt, dict) or not fmt.get("url"):
                    continue
                ac = str(fmt.get("acodec") or "").strip().lower()
                if ac and ac != "none":
                    secilen_fmt = fmt
                    break
        if secilen_fmt is None:
            for fmt in req_fmts:
                if isinstance(fmt, dict) and fmt.get("url"):
                    secilen_fmt = fmt
                    break
        if secilen_fmt is not None:
            for alan in (
                "url",
                "ext",
                "http_headers",
                "filesize",
                "filesize_approx",
                "protocol",
                "vcodec",
                "acodec",
            ):
                if secilen_fmt.get(alan) is not None:
                    sonuc[alan] = secilen_fmt[alan]

    hdrs = sonuc.get("http_headers")
    if isinstance(hdrs, dict):
        sonuc["http_headers"] = dict(hdrs)
    else:
        sonuc["http_headers"] = {}

    return sonuc


class YerelYtAkisSunucusu:
    """127.0.0.1 üzerinde çalışan, 5 GB disk kasalı ve Range destekli ses vekili."""

    def __init__(
        self,
        host: str = AKIS_HOST,
        port: int = AKIS_PORT,
        *,
        kasa_dizin: str | os.PathLike[str] = KASA_DIZIN,
        kasa_maks_bayt: int = KASA_MAKS_BAYT,
        kasa_maks_dosya_bayt: int = KASA_MAKS_DOSYA_BAYT,
        kasa_min_bos_disk_bayt: int = KASA_MIN_BOS_DISK_BAYT,
    ) -> None:
        self.host = host
        self.port = port
        self._token = secrets.token_urlsafe(24)
        self._runner: web.AppRunner | None = None
        self._site: web.TCPSite | None = None
        self._session: aiohttp.ClientSession | None = None
        self._kasa_dizin = os.fspath(kasa_dizin)
        self._kasa_maks_bayt = max(0, int(kasa_maks_bayt))
        self._kasa_maks_dosya_bayt = max(0, int(kasa_maks_dosya_bayt))
        self._kasa_min_bos_disk_bayt = max(0, int(kasa_min_bos_disk_bayt))
        self._onbellek: OrderedDict[str, _AkisKaydi] = OrderedDict()
        self._url_onbellek: OrderedDict[str, _UrlAkisKaydi] = OrderedDict()
        self._kilitler: dict[str, tuple[asyncio.Lock, int]] = {}
        self._on_hazirlama_semafor = asyncio.Semaphore(ON_HAZIRLAMA_ESZAMANLILIK)
        self._on_hazirlama_aktif: set[str] = set()
        self._on_hazirlama_gorevleri: set[asyncio.Task[None]] = set()
        self._kasa_semafor = asyncio.Semaphore(KASA_INDIRME_ESZAMANLILIK)
        self._kasa_aktif: set[str] = set()
        self._kasa_gorevleri: set[asyncio.Task[None]] = set()
        self._kasa_indeks: dict[str, tuple[int, int, str]] = {}
        self._kasa_toplam_bayt: int = 0
        self._kasa_hazirlandi: bool = False
        self._aktif_surecler: set[asyncio.subprocess.Process] = set()
        self._alt_surec_semafor = asyncio.Semaphore(4)
        self._ytdlp_executor: ThreadPoolExecutor | None = ThreadPoolExecutor(
            max_workers=_YTDLP_SICAK_ISCI_SAYISI,
            thread_name_prefix="ytdlp-warm",
        )
        self._probe_timeout = aiohttp.ClientTimeout(
            total=12.0, connect=8.0, sock_connect=8.0, sock_read=10.0
        )

    def _ytdlp_executor_getir(self) -> ThreadPoolExecutor:
        if self._ytdlp_executor is None:
            self._ytdlp_executor = ThreadPoolExecutor(
                max_workers=_YTDLP_SICAK_ISCI_SAYISI,
                thread_name_prefix="ytdlp-warm",
            )
        return self._ytdlp_executor

    @property
    def hazir(self) -> bool:
        return self._site is not None

    def akis_url(self, video_id: str) -> str:
        return f"http://{self.host}:{self.port}/stream/{video_id}.webm?t={self._token}"

    def url_akis_url(self, anahtar: str) -> str:
        return f"http://{self.host}:{self.port}/u/{anahtar}.webm?t={self._token}"

    def _oturum_getir(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                limit=32,
                limit_per_host=12,
                ttl_dns_cache=300,
                enable_cleanup_closed=True,
            )
            timeout = aiohttp.ClientTimeout(
                total=None, connect=10.0, sock_connect=10.0, sock_read=20.0
            )
            self._session = aiohttp.ClientSession(
                connector=connector, timeout=timeout, auto_decompress=False
            )
        return self._session

    async def baslat(self) -> None:
        if self._runner is not None:
            self._oturum_getir()
            return
        await asyncio.to_thread(self._kasa_hazirla)
        self._oturum_getir()
        app = web.Application()
        app.router.add_get("/health", self._health)
        app.router.add_get("/stats", self._stats)
        app.router.add_get("/stream/{vid}.webm", self._stream)
        app.router.add_get("/u/{anahtar}.webm", self._url_stream)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, self.host, self.port)
        await self._site.start()
        logger.info(
            "Yerel çerezsiz ses vekili + %.1f GiB Opus kasası hazır: http://%s:%d (%s)",
            self._kasa_maks_bayt / (1024**3),
            self.host,
            self.port,
            self._kasa_dizin,
        )

    async def durdur(self) -> None:
        gorevler = list(self._on_hazirlama_gorevleri) + list(self._kasa_gorevleri)
        for gorev in gorevler:
            if not gorev.done():
                gorev.cancel()
        if gorevler:
            await asyncio.gather(*gorevler, return_exceptions=True)
        self._on_hazirlama_gorevleri.clear()
        self._on_hazirlama_aktif.clear()
        self._kasa_gorevleri.clear()
        self._kasa_aktif.clear()

        for proc in list(self._aktif_surecler):
            await self._sureci_kapat(proc)
        self._aktif_surecler.clear()

        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

        if self._session is not None:
            if not self._session.closed:
                await self._session.close()
            self._session = None

        if self._ytdlp_executor is not None:
            self._ytdlp_executor.shutdown(wait=False, cancel_futures=True)
            self._ytdlp_executor = None

    # ---------- Disk LRU Opus Kasası ----------

    def _kasa_yollari(self, video_id: str) -> tuple[str, str]:
        return (
            os.path.join(self._kasa_dizin, f"{video_id}.webm"),
            os.path.join(self._kasa_dizin, f"{video_id}.meta.json"),
        )

    def _kasa_indeks_hazir_sagla(self) -> None:
        if not self._kasa_hazirlandi and os.path.isdir(self._kasa_dizin):
            self._kasa_hazirla()

    def _kasa_hazirla(self) -> None:
        os.makedirs(self._kasa_dizin, exist_ok=True)
        try:
            dosyalar = os.listdir(self._kasa_dizin)
        except OSError:
            return
        yeni_indeks: dict[str, tuple[int, int, str]] = {}
        toplam = 0
        veri_idleri: set[str] = set()
        for ad in dosyalar:
            if ad.endswith(".tmp"):
                _dosya_sil(os.path.join(self._kasa_dizin, ad))
                continue
            if not ad.endswith(".webm"):
                continue
            vid = ad[:-5]
            if not _VIDEO_ID_RE.match(vid):
                continue
            veri_yol, meta_yol = self._kasa_yollari(vid)
            try:
                st = os.stat(veri_yol)
                with open(meta_yol, "r", encoding="utf-8") as fp:
                    meta = json.load(fp)
                if not isinstance(meta, dict):
                    raise ValueError("meta dict değil")
                cl = meta.get("content_length")
                ct = _content_type_temizle(str(meta.get("content_type") or "audio/webm"), "webm")
                if not isinstance(cl, int) or cl <= 0 or st.st_size != cl:
                    raise ValueError("boyut uyuşmuyor")
            except (OSError, ValueError):
                _dosya_sil(veri_yol)
                _dosya_sil(meta_yol)
                continue
            veri_idleri.add(vid)
            yeni_indeks[vid] = (st.st_size, st.st_mtime_ns, ct)
            toplam += st.st_size

        for ad in dosyalar:
            if ad.endswith(".meta.json") and ad[:-10] not in veri_idleri:
                _dosya_sil(os.path.join(self._kasa_dizin, ad))

        self._kasa_indeks = yeni_indeks
        self._kasa_toplam_bayt = toplam
        self._kasa_hazirlandi = True
        self._kasa_lru_temizle_ic()

    def _kasa_getir(self, video_id: str) -> _KasaKaydi | None:
        if not _VIDEO_ID_RE.match(video_id):
            return None
        self._kasa_indeks_hazir_sagla()
        veri_yol, meta_yol = self._kasa_yollari(video_id)

        indeks_kayit = self._kasa_indeks.get(video_id)
        if indeks_kayit is not None:
            boyut, eski_mtime_ns, ct = indeks_kayit
            if not os.path.isfile(veri_yol):
                self._kasa_indeks.pop(video_id, None)
                self._kasa_toplam_bayt = max(0, self._kasa_toplam_bayt - boyut)
                _dosya_sil(meta_yol)
                return None
            simdi_ns = time.time_ns()
            if simdi_ns - eski_mtime_ns > 60_000_000_000:
                try:
                    os.utime(veri_yol, None)
                except OSError:
                    pass
            self._kasa_indeks[video_id] = (boyut, simdi_ns, ct)
            return _KasaKaydi(
                video_id=video_id,
                veri_yol=veri_yol,
                meta_yol=meta_yol,
                content_type=ct,
                content_length=boyut,
            )

        if not (os.path.isfile(veri_yol) and os.path.isfile(meta_yol)):
            return None
        try:
            with open(meta_yol, "r", encoding="utf-8") as fp:
                meta = json.load(fp)
            if not isinstance(meta, dict):
                raise ValueError("meta dict değil")
            cl = meta.get("content_length")
            ct = _content_type_temizle(str(meta.get("content_type") or "audio/webm"), "webm")
            if not isinstance(cl, int) or cl <= 0:
                raise ValueError("geçersiz content_length")
            st = os.stat(veri_yol)
            if st.st_size != cl:
                _dosya_sil(veri_yol)
                _dosya_sil(meta_yol)
                return None
        except (OSError, ValueError):
            _dosya_sil(veri_yol)
            _dosya_sil(meta_yol)
            return None
        simdi_ns = time.time_ns()
        try:
            os.utime(veri_yol, None)
            os.utime(meta_yol, None)
        except OSError:
            pass
        self._kasa_indeks[video_id] = (cl, simdi_ns, ct)
        self._kasa_toplam_bayt += cl
        return _KasaKaydi(
            video_id=video_id,
            veri_yol=veri_yol,
            meta_yol=meta_yol,
            content_type=ct,
            content_length=cl,
        )

    def _kasa_lru_temizle_ic(self) -> int:
        """Hazır bellek içi indeks üzerinden disk kullanımını tavan ve boş disk tabanı altında tutar."""
        if not os.path.isdir(self._kasa_dizin):
            return 0
        bos_disk: int | None
        try:
            bos_disk = shutil.disk_usage(self._kasa_dizin).free
        except OSError:
            bos_disk = None

        tavan_asim = max(0, self._kasa_toplam_bayt - self._kasa_maks_bayt)
        taban_acigi = (
            max(0, self._kasa_min_bos_disk_bayt - bos_disk)
            if bos_disk is not None and self._kasa_min_bos_disk_bayt > 0
            else 0
        )
        silinecek_hedef = max(tavan_asim, taban_acigi)
        if silinecek_hedef <= 0:
            return 0

        sirali = sorted(self._kasa_indeks.items(), key=lambda item: item[1][1])
        silinen = 0
        silinen_bayt = 0
        for vid, (boyut, _mtime_ns, _ct) in sirali:
            if silinen_bayt >= silinecek_hedef:
                break
            veri_yol, meta_yol = self._kasa_yollari(vid)
            _dosya_sil(veri_yol)
            _dosya_sil(meta_yol)
            self._kasa_indeks.pop(vid, None)
            self._kasa_toplam_bayt = max(0, self._kasa_toplam_bayt - boyut)
            silinen_bayt += boyut
            silinen += 1
        return silinen

    def _kasa_lru_temizle(self) -> int:
        """O(1) bellek içi indeks ile disk kullanımını tavan ve boş disk emniyet tabanı altında tutar."""
        if not os.path.isdir(self._kasa_dizin):
            return 0
        self._kasa_indeks_hazir_sagla()
        return self._kasa_lru_temizle_ic()

    def kasa_istatistik(self) -> dict[str, int | bool]:
        """Opus kasası ve RAM önbelleği durum özetini O(1) karmaşıklıkla döndürür."""
        self._kasa_indeks_hazir_sagla()
        bos_disk_bayt = 0
        if os.path.isdir(self._kasa_dizin):
            try:
                bos_disk_bayt = int(shutil.disk_usage(self._kasa_dizin).free)
            except OSError:
                bos_disk_bayt = 0
        return {
            "dosya_sayisi": len(self._kasa_indeks),
            "toplam_bayt": self._kasa_toplam_bayt,
            "maks_bayt": self._kasa_maks_bayt,
            "min_bos_disk_bayt": self._kasa_min_bos_disk_bayt,
            "bos_disk_bayt": bos_disk_bayt,
            "ram_kayit": len(self._onbellek),
            "url_ram_kayit": len(self._url_onbellek),
            "sicak_ytdlp": bool(_YTDLP_MODUL is not None),
        }

    def _kasa_disk_uygun_mu(self, gereken_bayt: int) -> bool:
        if self._kasa_min_bos_disk_bayt <= 0:
            return True
        if not os.path.isdir(self._kasa_dizin):
            return True
        self._kasa_indeks_hazir_sagla()
        try:
            bos_disk = shutil.disk_usage(self._kasa_dizin).free
        except OSError:
            return True
        if bos_disk - gereken_bayt >= self._kasa_min_bos_disk_bayt:
            return True
        kasa_bayt = self._kasa_toplam_bayt
        # Kasa boşsa ve indirme emniyet tabanını delecekse hiç indirme başlatma.
        return kasa_bayt > 0 and (bos_disk + kasa_bayt - gereken_bayt >= self._kasa_min_bos_disk_bayt)

    def _kasa_indirmeyi_planla(self, kayit: _AkisKaydi) -> None:
        if (
            kayit.mod != "dogrudan"
            or kayit.canli_mi
            or kayit.content_length is None
            or kayit.content_length <= 0
            or kayit.content_length > self._kasa_maks_dosya_bayt
            or kayit.content_length > self._kasa_maks_bayt
            or not kayit.stream_url
            or kayit.video_id in self._kasa_aktif
        ):
            return
        if self._kasa_getir(kayit.video_id) is not None:
            return
        if not self._kasa_disk_uygun_mu(kayit.content_length):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        vid = kayit.video_id
        self._kasa_aktif.add(vid)
        gorev = loop.create_task(
            self._kasa_indir_gorev(kayit), name=f"yt-vault-{vid}"
        )
        self._kasa_gorevleri.add(gorev)
        gorev.add_done_callback(self._kasa_gorevleri.discard)

    async def _kasa_indir_gorev(self, kayit: _AkisKaydi) -> None:
        vid = kayit.video_id
        veri_yol, meta_yol = self._kasa_yollari(vid)
        veri_tmp = f"{veri_yol}.tmp"
        meta_tmp = f"{meta_yol}.tmp"
        try:
            async with self._kasa_semafor:
                if self._kasa_getir(vid) is not None:
                    return
                hedef_toplam = kayit.content_length
                if not hedef_toplam or hedef_toplam > self._kasa_maks_dosya_bayt:
                    return
                await asyncio.to_thread(os.makedirs, self._kasa_dizin, 0o755, True)
                await self._kasa_indir_ve_kaydet(
                    kayit, hedef_toplam, veri_yol, meta_yol, veri_tmp, meta_tmp
                )
        except asyncio.CancelledError:
            _dosya_sil(veri_tmp)
            _dosya_sil(meta_tmp)
            raise
        except Exception as hata:  # noqa: BLE001
            _dosya_sil(veri_tmp)
            _dosya_sil(meta_tmp)
            logger.debug("Opus kasası indirme hatası (%s): %s", vid, hata)
        finally:
            self._kasa_aktif.discard(vid)

    @asynccontextmanager
    async def _guvenli_get(
        self,
        session: aiohttp.ClientSession,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
        maks_yonlendirme: int = 5,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        """HTTP yönlendirmelerini takip etmeden önce her hedef URL'yi SSRF kontrolünden geçirir."""
        mevcut_url = url
        mevcut_hdrs = dict(headers or {})
        try:
            ilk_host = (urlparse(mevcut_url).hostname or "").lower()
        except ValueError:
            ilk_host = ""

        for _ in range(maks_yonlendirme + 1):
            istek_kw: dict[str, object] = {
                "headers": mevcut_hdrs,
                "allow_redirects": False,
            }
            if timeout is not None:
                istek_kw["timeout"] = timeout
            resp = await session.get(mevcut_url, **istek_kw)  # type: ignore[arg-type]
            konum = resp.headers.get("Location")
            if resp.status in (301, 302, 303, 307, 308) and konum:
                sonraki = urljoin(str(resp.url), konum)
                resp.release()
                if not await asyncio.to_thread(guvenli_genel_url_mi, sonraki):
                    logger.warning(
                        "SSRF koruması yönlendirme hedefini engelledi: %s",
                        hassas_metin_maskele(sonraki)[:120],
                    )
                    raise aiohttp.ClientError("SSRF redirect blocked")
                try:
                    yeni_host = (urlparse(sonraki).hostname or "").lower()
                except ValueError:
                    yeni_host = ""
                if yeni_host and ilk_host and yeni_host != ilk_host:
                    mevcut_hdrs = {
                        k: v
                        for k, v in mevcut_hdrs.items()
                        if k.lower() not in ("authorization", "cookie")
                    }
                    ilk_host = yeni_host
                mevcut_url = sonraki
                continue
            try:
                yield resp
            finally:
                resp.release()
            return
        raise aiohttp.ClientError("Too many redirects")

    async def _kasa_indir_ve_kaydet(
        self,
        kayit: _AkisKaydi,
        hedef_toplam: int,
        veri_yol: str,
        meta_yol: str,
        veri_tmp: str,
        meta_tmp: str,
    ) -> None:
        session = self._oturum_getir()
        aktif = kayit
        yeniden_cozuldu = False
        fp = await asyncio.to_thread(open, veri_tmp, "wb")
        tampon = bytearray()
        pos = 0
        try:
            if aktif.ilk_64k:
                ilk = aktif.ilk_64k[:hedef_toplam]
                tampon.extend(ilk)
                pos = len(ilk)

            while pos < hedef_toplam:
                seg_son = min(hedef_toplam - 1, pos + UPSTREAM_SEGMENT_BOYUTU - 1)
                istek_hdrs = {
                    **(aktif.http_headers or {}),
                    "Range": f"bytes={pos}-{seg_son}",
                }
                async with self._guvenli_get(session, aktif.stream_url, headers=istek_hdrs) as upstream:
                    if upstream.status == 403 and not yeniden_cozuldu:
                        yeniden_cozuldu = True
                        yeni = await self._yeniden_cozumle(
                            aktif.video_id,
                            aktif,
                            haric_profiller={aktif.profil} if aktif.profil else frozenset(),
                            dogrula_pos=pos,
                        )
                        if (
                            yeni is not None
                            and yeni.mod == "dogrudan"
                            and yeni.content_length
                            and 0 < yeni.content_length <= self._kasa_maks_dosya_bayt
                        ):
                            if (
                                yeni.content_length == hedef_toplam
                                and yeni.content_type == aktif.content_type
                            ):
                                aktif = yeni
                                continue
                            tampon.clear()
                            await asyncio.to_thread(fp.seek, 0)
                            await asyncio.to_thread(fp.truncate, 0)
                            aktif = yeni
                            hedef_toplam = yeni.content_length
                            pos = 0
                            if aktif.ilk_64k:
                                ilk = aktif.ilk_64k[:hedef_toplam]
                                tampon.extend(ilk)
                                pos = len(ilk)
                            continue
                        self._onbellek_sil(aktif.video_id, aktif)
                        return
                    if upstream.status != 206:
                        if upstream.status in (401, 403, 404, 410):
                            self._onbellek_sil(aktif.video_id, aktif)
                        return
                    onceki = pos
                    async for parca in upstream.content.iter_chunked(AKIS_PARCA_BOYUTU):
                        if not parca:
                            continue
                        kalan = hedef_toplam - pos
                        if kalan <= 0:
                            break
                        if len(parca) > kalan:
                            parca = parca[:kalan]
                        tampon.extend(parca)
                        pos += len(parca)
                        if len(tampon) >= KASA_YAZMA_TAMPONU:
                            veri_yaz = bytes(tampon)
                            tampon.clear()
                            await asyncio.to_thread(fp.write, veri_yaz)
                    if pos == onceki:
                        return

            if tampon:
                await asyncio.to_thread(fp.write, bytes(tampon))
                tampon.clear()
            await asyncio.to_thread(fp.flush)
        finally:
            await asyncio.to_thread(fp.close)

        gercek = os.path.getsize(veri_tmp)
        if pos != hedef_toplam or gercek != hedef_toplam or gercek > self._kasa_maks_dosya_bayt:
            _dosya_sil(veri_tmp)
            return

        meta_json = json.dumps(
            {"content_type": aktif.content_type, "content_length": hedef_toplam},
            separators=(",", ":"),
        ).encode("utf-8")

        def _atomik_kaydet() -> None:
            with open(meta_tmp, "wb") as mfp:
                mfp.write(meta_json)
            os.replace(veri_tmp, veri_yol)
            os.replace(meta_tmp, meta_yol)
            eski = self._kasa_indeks.get(aktif.video_id)
            if eski is not None:
                self._kasa_toplam_bayt = max(0, self._kasa_toplam_bayt - eski[0])
            self._kasa_indeks[aktif.video_id] = (
                hedef_toplam,
                time.time_ns(),
                _content_type_temizle(aktif.content_type, "webm"),
            )
            self._kasa_toplam_bayt += hedef_toplam
            self._kasa_hazirlandi = True
            self._kasa_lru_temizle()

        await asyncio.to_thread(_atomik_kaydet)
        logger.debug("Opus kasasına kaydedildi: %s (%d bayt)", aktif.video_id, hedef_toplam)

    # ---------- RAM Önbelleği & Kilitler ----------

    def _onbellek_getir(self, video_id: str) -> _AkisKaydi | None:
        kayit = self._onbellek.get(video_id)
        if kayit is None:
            return None
        if time.monotonic() >= kayit.son_kullanma:
            self._onbellek.pop(video_id, None)
            return None
        self._onbellek.move_to_end(video_id)
        return kayit

    def _onbellek_kaydet(self, kayit: _AkisKaydi) -> None:
        self._onbellek[kayit.video_id] = kayit
        self._onbellek.move_to_end(kayit.video_id)
        while len(self._onbellek) > ONBELLEK_MAKS_KAYIT:
            self._onbellek.popitem(last=False)

    def _onbellek_sil(self, video_id: str, beklenti: _AkisKaydi | None = None) -> None:
        mevcut = self._onbellek.get(video_id)
        if mevcut is not None and (beklenti is None or mevcut is beklenti):
            self._onbellek.pop(video_id, None)

    def _url_onbellek_getir(self, anahtar: str) -> _UrlAkisKaydi | None:
        kayit = self._url_onbellek.get(anahtar)
        if kayit is None:
            return None
        if time.monotonic() >= kayit.son_kullanma:
            self._url_onbellek.pop(anahtar, None)
            return None
        self._url_onbellek.move_to_end(anahtar)
        return kayit

    def _url_onbellek_kaydet(self, kayit: _UrlAkisKaydi) -> None:
        self._url_onbellek[kayit.anahtar] = kayit
        self._url_onbellek.move_to_end(kayit.anahtar)
        while len(self._url_onbellek) > URL_ONBELLEK_MAKS_KAYIT:
            self._url_onbellek.popitem(last=False)

    def _url_onbellek_sil(
        self, anahtar: str, beklenti: _UrlAkisKaydi | None = None
    ) -> None:
        mevcut = self._url_onbellek.get(anahtar)
        if mevcut is not None and (beklenti is None or mevcut is beklenti):
            self._url_onbellek.pop(anahtar, None)

    def onbellek_gecersiz_kil(self, video_id: str) -> None:
        """Disk kasasına dokunmadan yalnızca ilgili videonun RAM akış kaydını temizler."""
        vid = youtube_video_id_cikar(video_id) or (video_id or "").strip()
        if vid:
            self._onbellek.pop(vid, None)

    def _kayit_onbellek_sil(
        self, vid: str, kayit: _AkisKaydi | _UrlAkisKaydi
    ) -> None:
        if isinstance(kayit, _AkisKaydi):
            self._onbellek_sil(kayit.video_id, kayit)
        elif isinstance(kayit, _UrlAkisKaydi):
            self._url_onbellek_sil(kayit.anahtar, kayit)
        else:
            _ = vid

    def _kilit_al(self, video_id: str) -> asyncio.Lock:
        kayit = self._kilitler.get(video_id)
        if kayit is None:
            lock = asyncio.Lock()
            self._kilitler[video_id] = (lock, 1)
            return lock
        lock, ref = kayit
        self._kilitler[video_id] = (lock, ref + 1)
        return lock

    def _kilit_birak(self, video_id: str) -> None:
        kayit = self._kilitler.get(video_id)
        if kayit is None:
            return
        lock, ref = kayit
        if ref <= 1:
            self._kilitler.pop(video_id, None)
        else:
            self._kilitler[video_id] = (lock, ref - 1)

    # ---------- Çözümleme & Ön Hazırlama ----------

    async def cozumle(self, video_id: str) -> bool:
        """
        Disk kasasını kontrol eder; yoksa video akışını çözüp ilk 64 KB'yi RAM'e alır
        ve arka planda 5 GB Opus kasasına indirmeyi başlatır.
        """
        if not _VIDEO_ID_RE.match(video_id):
            return False
        if self._kasa_getir(video_id) is not None:
            return True
        mevcut = self._onbellek_getir(video_id)
        if mevcut is not None:
            self._kasa_indirmeyi_planla(mevcut)
            return True

        lock = self._kilit_al(video_id)
        try:
            async with lock:
                if self._kasa_getir(video_id) is not None:
                    return True
                mevcut = self._onbellek_getir(video_id)
                if mevcut is not None:
                    self._kasa_indirmeyi_planla(mevcut)
                    return True
                kayit = await self._cozumle_kilitsiz(video_id)
                if kayit is None:
                    return False
                self._onbellek_kaydet(kayit)
                self._kasa_indirmeyi_planla(kayit)
                return True
        finally:
            self._kilit_birak(video_id)

    async def _yeniden_cozumle(
        self,
        video_id: str,
        eski_kayit: _AkisKaydi | None,
        *,
        haric_profiller: set[str] | frozenset[str] = frozenset(),
        dogrula_pos: int = 0,
        beklenen_uzunluk: int | None = None,
        beklenen_ct: str | None = None,
    ) -> _AkisKaydi | None:
        tum_haric = set(haric_profiller)
        if eski_kayit is not None and eski_kayit.profil:
            tum_haric.add(eski_kayit.profil)
        lock = self._kilit_al(video_id)
        try:
            async with lock:
                mevcut = self._onbellek_getir(video_id)
                if mevcut is not None and mevcut is not eski_kayit:
                    uzunluk_uygun = (
                        beklenen_uzunluk is None
                        or mevcut.content_length == beklenen_uzunluk
                    )
                    ct_uygun = not beklenen_ct or mevcut.content_type == beklenen_ct
                    profil_uygun = mevcut.profil not in tum_haric
                    if uzunluk_uygun and ct_uygun and profil_uygun:
                        if (
                            dogrula_pos <= 0
                            or mevcut.mod != "dogrudan"
                            or await self._aralik_dogrula(
                                self._oturum_getir(),
                                mevcut.stream_url,
                                mevcut.http_headers or {},
                                dogrula_pos,
                                mevcut.content_length,
                            )
                        ):
                            return mevcut
                        self._onbellek_sil(video_id, mevcut)
                self._onbellek_sil(video_id, eski_kayit)
                kayit = await self._cozumle_kilitsiz(
                    video_id,
                    haric_profiller=tum_haric,
                    dogrula_pos=dogrula_pos,
                    beklenen_uzunluk=beklenen_uzunluk,
                    beklenen_ct=beklenen_ct,
                )
                if kayit is not None:
                    self._onbellek_kaydet(kayit)
                return kayit
        finally:
            self._kilit_birak(video_id)

    async def _cozumle_kilitsiz(
        self,
        video_id: str,
        *,
        haric_profiller: set[str] | frozenset[str] = frozenset(),
        dogrula_pos: int = 0,
        beklenen_uzunluk: int | None = None,
        beklenen_ct: str | None = None,
    ) -> _AkisKaydi | None:
        session = self._oturum_getir()
        yt_url = f"https://www.youtube.com/watch?v={video_id}"
        metadata_basarili = False
        alt_profil = "visionos"
        alt_ct = "audio/webm"
        alt_canli = False
        son_hata = ""
        profiller = sorted(
            _COZUM_PROFILLERI,
            key=lambda item: 1 if item[0] in haric_profiller else 0,
        )

        for profil_adi, ek_arg in profiller:
            bilgi, hata = await self._ytdlp_json_al(yt_url, ek_arg)
            if bilgi is None:
                son_hata = hata
                continue

            stream_url = str(bilgi.get("url") or "").strip()
            ext = str(bilgi.get("ext") or "webm").strip().lower()
            protocol = str(bilgi.get("protocol") or "").strip().lower()
            canli_mi = bool(bilgi.get("is_live")) or (
                str(bilgi.get("live_status") or "").strip().lower() == "is_live"
            )
            fallback_ct = _content_type_temizle(None, ext)
            metadata_basarili = True
            alt_profil = profil_adi
            alt_ct = fallback_ct
            alt_canli = canli_mi

            if canli_mi or protocol not in _DOGRUDAN_PROTOKOLLER:
                son_hata = f"{profil_adi}: doğrudan Range uygun değil (protocol={protocol or 'live'})"
                continue
            if not stream_url:
                son_hata = f"{profil_adi}: boş stream URL"
                continue
            ttl = _ttl_hesapla(stream_url)
            if ttl <= 0:
                son_hata = f"{profil_adi}: URL süresi dolmuş"
                continue

            headers = _headerlari_hazirla(bilgi.get("http_headers"))
            meta_cl_raw = bilgi.get("filesize") or bilgi.get("filesize_approx")
            meta_cl = (
                int(meta_cl_raw)
                if isinstance(meta_cl_raw, (int, float)) and meta_cl_raw > 0
                else None
            )
            probe = await self._ilk_64k_indir(
                session, stream_url, headers, fallback_ct, meta_cl
            )
            if probe is not None:
                ilk_64k, content_length, content_type = probe
                if beklenen_uzunluk is not None and content_length != beklenen_uzunluk:
                    son_hata = f"{profil_adi}: boyut uyuşmuyor"
                    continue
                if beklenen_ct and content_type != beklenen_ct:
                    son_hata = f"{profil_adi}: tür uyuşmuyor"
                    continue
                if dogrula_pos > 0 and not await self._aralik_dogrula(
                    session, stream_url, headers, dogrula_pos, content_length
                ):
                    son_hata = f"{profil_adi}: Range {dogrula_pos}+ reddedildi"
                    continue
                return _AkisKaydi(
                    video_id=video_id,
                    mod="dogrudan",
                    son_kullanma=time.monotonic() + ttl,
                    content_type=content_type,
                    content_length=content_length,
                    stream_url=stream_url,
                    http_headers=headers,
                    ilk_64k=ilk_64k,
                    profil=profil_adi,
                )
            son_hata = f"{profil_adi}: Range 0-65535 reddedildi veya boş döndü"

        if beklenen_uzunluk is not None:
            logger.warning(
                "Akış ortası yeniden çözümleme başarısız (%s, pos=%d): %s",
                video_id,
                dogrula_pos,
                son_hata,
            )
            return None

        if metadata_basarili:
            logger.warning(
                "Doğrudan Range akışı alınamadı (%s), alt süreç yedeğine geçiliyor: %s",
                video_id,
                son_hata,
            )
            return _AkisKaydi(
                video_id=video_id,
                mod="alt_surec",
                son_kullanma=time.monotonic() + ALT_SUREC_TTL_SN,
                content_type=alt_ct,
                profil=alt_profil,
                canli_mi=alt_canli,
            )

        logger.warning("yt-dlp çözümleme başarısız (%s): %s", video_id, son_hata)
        return None

    # ---------- Evrensel URL Çözümleme (/u/{anahtar}.webm) ----------

    async def url_cozumle(self, url: str) -> UrlMedyaBilgisi | None:
        """
        Herhangi bir genel HTTP(S) ses/video bağlantısını (%100 çerezsiz, SSRF korumalı)
        çözer ve `/u/{anahtar}.webm` üzerinden akışa hazırlar.
        """
        temiz = (url or "").strip()
        if not temiz:
            return None
        if not await asyncio.to_thread(guvenli_genel_url_mi, temiz):
            logger.warning("SSRF koruması genel olmayan URL'yi reddetti: %s", temiz[:120])
            return None

        yt_vid = youtube_video_id_cikar(temiz)
        tekil_yt = bool(yt_vid) and not _gercek_yt_playlist_mi(temiz)
        kanonik_url = f"https://www.youtube.com/watch?v={yt_vid}" if tekil_yt and yt_vid else temiz
        anahtar = _url_anahtar_uret(kanonik_url)

        mevcut = self._url_onbellek_getir(anahtar)
        if mevcut is not None:
            return mevcut.medya

        kilit_id = f"u:{anahtar}"
        lock = self._kilit_al(kilit_id)
        try:
            async with lock:
                mevcut = self._url_onbellek_getir(anahtar)
                if mevcut is not None:
                    return mevcut.medya
                kayit = await self._url_cozumle_kilitsiz(
                    anahtar, kanonik_url, yt_vid=yt_vid if tekil_yt else None
                )
                if kayit is None:
                    return None
                self._url_onbellek_kaydet(kayit)
                return kayit.medya
        finally:
            self._kilit_birak(kilit_id)

    async def _url_yeniden_cozumle(
        self, anahtar: str, eski_kayit: _UrlAkisKaydi | None
    ) -> _UrlAkisKaydi | None:
        if eski_kayit is None:
            return None
        kilit_id = f"u:{anahtar}"
        lock = self._kilit_al(kilit_id)
        try:
            async with lock:
                mevcut = self._url_onbellek_getir(anahtar)
                if mevcut is not None and mevcut is not eski_kayit:
                    return mevcut
                self._url_onbellek_sil(anahtar, eski_kayit)
                kayit = await self._url_cozumle_kilitsiz(
                    anahtar, eski_kayit.hedef_url, yt_vid=eski_kayit.yt_video_id
                )
                if kayit is not None:
                    self._url_onbellek_kaydet(kayit)
                return kayit
        finally:
            self._kilit_birak(kilit_id)

    def _evrensel_ytdlp_ek_arg(self) -> tuple[str, ...]:
        arglar: list[str] = []
        if DENO_YOL and os.path.isfile(DENO_YOL):
            arglar.extend(["--js-runtimes", f"deno:{DENO_YOL}"])
        ffmpeg_yol = _ffmpeg_yolu_bul()
        if ffmpeg_yol:
            arglar.extend(["--ffmpeg-location", os.path.dirname(ffmpeg_yol)])
        return tuple(arglar)

    async def _url_cozumle_kilitsiz(
        self,
        anahtar: str,
        hedef_url: str,
        *,
        yt_vid: str | None = None,
    ) -> _UrlAkisKaydi | None:
        session = self._oturum_getir()
        ffmpeg_yol = _ffmpeg_yolu_bul()

        bilgi: dict[str, object] | None = None
        secilen_profil = ""
        son_hata = ""

        if yt_vid:
            for profil_adi, ek_arg in _COZUM_PROFILLERI:
                aday, hata = await self._ytdlp_json_al(hedef_url, ek_arg)
                if aday is not None:
                    bilgi = aday
                    secilen_profil = profil_adi
                    break
                son_hata = hata
        else:
            bilgi, son_hata = await self._ytdlp_json_al(
                hedef_url, self._evrensel_ytdlp_ek_arg()
            )

        if bilgi is None:
            # Doğrudan ses dosyası bağlantısı için yt-dlp yedeği (örn. çıplak .mp3/.ogg/.wav URL).
            yol_ext = os.path.splitext(urlparse(hedef_url).path)[1].lstrip(".").lower()
            if not yt_vid and yol_ext in _DOGRUDAN_SES_UZANTILARI:
                fallback_ct = _content_type_temizle(None, yol_ext)
                probe = await self._ilk_64k_indir(
                    session,
                    hedef_url,
                    {"Accept-Encoding": "identity"},
                    fallback_ct,
                    None,
                    ssrf_kontrol=True,
                )
                if probe is not None:
                    ilk_64k, content_length, content_type = probe
                    medya = _url_medya_cikar(
                        anahtar,
                        hedef_url,
                        {"extractor_key": "DirectHTTP"},
                        yt_vid=None,
                    )
                    return _UrlAkisKaydi(
                        anahtar=anahtar,
                        hedef_url=hedef_url,
                        medya=medya,
                        mod="dogrudan",
                        son_kullanma=time.monotonic() + ONBELLEK_MAKS_TTL_SN,
                        content_type=content_type,
                        content_length=content_length,
                        stream_url=hedef_url,
                        http_headers={"Accept-Encoding": "identity"},
                        ilk_64k=ilk_64k,
                    )
            logger.warning("Evrensel URL çözümlenemedi (%s): %s", hedef_url[:100], son_hata)
            return None

        if not bilgi.get("url") and isinstance(bilgi.get("entries"), list):
            for oge in bilgi["entries"]:
                if isinstance(oge, dict):
                    bilgi = oge
                    break

        medya = _url_medya_cikar(anahtar, hedef_url, bilgi, yt_vid=yt_vid)

        # Tekil YouTube videosu Opus Kasası'nda zaten varsa sıfır ağ isteğiyle diskten akıt.
        if yt_vid and not medya.canli_mi and self._kasa_getir(yt_vid) is not None:
            return _UrlAkisKaydi(
                anahtar=anahtar,
                hedef_url=hedef_url,
                medya=medya,
                mod="yt_yonlendir",
                son_kullanma=time.monotonic() + ONBELLEK_MAKS_TTL_SN,
                content_type="audio/webm",
                yt_video_id=yt_vid,
                profil=secilen_profil or "visionos",
            )

        stream_url = str(bilgi.get("url") or "").strip()
        ext = str(bilgi.get("ext") or "").strip().lower()
        protocol = str(bilgi.get("protocol") or "").strip().lower()
        vcodec = str(bilgi.get("vcodec") or "").strip().lower()
        video_var = bool(vcodec) and vcodec != "none"
        dogrudan_proto = protocol in _DOGRUDAN_PROTOKOLLER
        lavalink_uyumlu_ext = ext in _LAVALINK_DOGRUDAN_EXTLER
        fallback_ct = _content_type_temizle(None, ext or "webm")

        # Dış kaynakların çıkardığı doğrudan akış URL'si de SSRF kontrolünden geçmelidir.
        if stream_url and dogrudan_proto:
            if not await asyncio.to_thread(guvenli_genel_url_mi, stream_url):
                logger.warning(
                    "SSRF koruması çıkarılan upstream URL'yi reddetti (%s)", hedef_url[:100]
                )
                return None

        # TikTok/Instagram/X/Reddit gibi videolu MP4 veya zor konteynerlerde mevcutsa ffmpeg libopus WebM tercih et.
        ffmpeg_tercih = bool(ffmpeg_yol) and (
            medya.canli_mi
            or not dogrudan_proto
            or not lavalink_uyumlu_ext
            or (video_var and ext in ("mp4", "mov", "mkv", "flv", "ts", "m4v"))
        )

        if (
            stream_url
            and dogrudan_proto
            and lavalink_uyumlu_ext
            and not medya.canli_mi
            and not ffmpeg_tercih
        ):
            ttl = _ttl_hesapla(stream_url)
            if ttl > 0:
                headers = _headerlari_hazirla(bilgi.get("http_headers"))
                meta_cl_raw = bilgi.get("filesize") or bilgi.get("filesize_approx")
                meta_cl = (
                    int(meta_cl_raw)
                    if isinstance(meta_cl_raw, (int, float)) and meta_cl_raw > 0
                    else None
                )
                probe = await self._ilk_64k_indir(
                    session,
                    stream_url,
                    headers,
                    fallback_ct,
                    meta_cl,
                    ssrf_kontrol=True,
                )
                if probe is not None:
                    ilk_64k, content_length, content_type = probe
                    if yt_vid:
                        yt_kayit = _AkisKaydi(
                            video_id=yt_vid,
                            mod="dogrudan",
                            son_kullanma=time.monotonic() + ttl,
                            content_type=content_type,
                            content_length=content_length,
                            stream_url=stream_url,
                            http_headers=headers,
                            ilk_64k=ilk_64k,
                            profil=secilen_profil or "visionos",
                        )
                        self._onbellek_kaydet(yt_kayit)
                        self._kasa_indirmeyi_planla(yt_kayit)
                    return _UrlAkisKaydi(
                        anahtar=anahtar,
                        hedef_url=hedef_url,
                        medya=medya,
                        mod="dogrudan",
                        son_kullanma=time.monotonic() + ttl,
                        content_type=content_type,
                        content_length=content_length,
                        stream_url=stream_url,
                        http_headers=headers,
                        ilk_64k=ilk_64k,
                        yt_video_id=yt_vid,
                        profil=secilen_profil,
                    )

        if ffmpeg_yol:
            return _UrlAkisKaydi(
                anahtar=anahtar,
                hedef_url=hedef_url,
                medya=medya,
                mod="ffmpeg",
                son_kullanma=time.monotonic() + ALT_SUREC_TTL_SN,
                content_type="audio/webm",
                yt_video_id=yt_vid,
                profil=secilen_profil,
            )

        return _UrlAkisKaydi(
            anahtar=anahtar,
            hedef_url=hedef_url,
            medya=medya,
            mod="alt_surec",
            son_kullanma=time.monotonic() + ALT_SUREC_TTL_SN,
            content_type=fallback_ct,
            yt_video_id=yt_vid,
            profil=secilen_profil,
        )

    def _ytdlp_json_sicak_senkron(
        self,
        hedef_url: str,
        ek_arg: tuple[str, ...],
        format_spec: str,
    ) -> tuple[dict[str, object] | None, str, bool]:
        """Süreç-içi sıcak `yt_dlp.YoutubeDL` meta çözümleyici (işçi iş parçacığında çalışır)."""
        modul = _YTDLP_MODUL
        if modul is None:
            return None, "yt_dlp yüklü değil", True
        ydl_sinif = getattr(modul, "YoutubeDL", None)
        if ydl_sinif is None:
            return None, "yt_dlp.YoutubeDL bulunamadı", True

        sessiz_log = _YtdlpSessizLogger()
        secenekler = _ytdlp_secenekleri_hazirla(ek_arg, format_spec)
        secenekler["logger"] = sessiz_log

        try:
            with ydl_sinif(secenekler) as ydl:
                ham = ydl.extract_info(hedef_url, download=False)
                if ham is None:
                    return None, (sessiz_log.son_hata or "boş sonuç")[:240], False
                sanitize_fn = getattr(ydl, "sanitize_info", None)
                if callable(sanitize_fn):
                    ham = sanitize_fn(ham)
        except ImportError as hata:
            return None, str(hata)[:240], True
        except Exception as hata:  # noqa: BLE001
            mesaj = str(hata).strip() or sessiz_log.son_hata or type(hata).__name__
            return None, mesaj[:240], False

        veri = _ytdlp_bilgi_normalize(ham)
        if veri is None:
            return None, "geçersiz yt-dlp çıktısı", False
        return veri, "", False

    async def _ytdlp_json_subprocess(
        self,
        hedef_url: str,
        ek_arg: tuple[str, ...],
        *,
        format_spec: str = _YTDLP_FORMAT_SECICI,
    ) -> tuple[dict[str, object] | None, str]:
        cmd = [
            YTDLP_YOL,
            "-q",
            "--no-warnings",
            "--no-playlist",
            *ek_arg,
            "-f",
            format_spec,
            "-j",
            "--",
            hedef_url,
        ]
        proc: asyncio.subprocess.Process | None = None
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=alt_surec_ortami(),
            )
            self._aktif_surecler.add(proc)
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=YTDLP_META_ZAMAN_ASIMI_SN
            )
        except TimeoutError:
            if proc is not None:
                await self._sureci_kapat(proc)
            return None, "yt-dlp -j timeout"
        except asyncio.CancelledError:
            if proc is not None:
                await self._sureci_kapat(proc)
            raise
        except OSError as hata:
            return None, str(hata)
        finally:
            if proc is not None:
                self._aktif_surecler.discard(proc)

        if proc.returncode != 0 or not stdout:
            err_txt = hassas_metin_maskele(stderr.decode("utf-8", "replace").strip())[:240]
            return None, err_txt or f"rc={proc.returncode}"
        try:
            ilk_satir = stdout.decode("utf-8", "replace").strip().splitlines()[0]
            veri = json.loads(ilk_satir)
            return (veri, "") if isinstance(veri, dict) else (None, "geçersiz json")
        except (IndexError, ValueError) as hata:
            return None, f"json hata: {hata}"

    async def _ytdlp_json_al(
        self,
        hedef_url: str,
        ek_arg: tuple[str, ...],
        *,
        format_spec: str = _YTDLP_FORMAT_SECICI,
    ) -> tuple[dict[str, object] | None, str]:
        if _YTDLP_MODUL is None:
            return await self._ytdlp_json_subprocess(
                hedef_url, ek_arg, format_spec=format_spec
            )

        loop = asyncio.get_running_loop()
        executor = self._ytdlp_executor_getir()
        try:
            bilgi, hata, alt_surece_dus = await asyncio.wait_for(
                loop.run_in_executor(
                    executor,
                    self._ytdlp_json_sicak_senkron,
                    hedef_url,
                    ek_arg,
                    format_spec,
                ),
                timeout=YTDLP_META_ZAMAN_ASIMI_SN,
            )
        except TimeoutError:
            return None, "yt-dlp warm timeout"
        except asyncio.CancelledError:
            raise
        except RuntimeError:
            return await self._ytdlp_json_subprocess(
                hedef_url, ek_arg, format_spec=format_spec
            )

        if alt_surece_dus:
            return await self._ytdlp_json_subprocess(
                hedef_url, ek_arg, format_spec=format_spec
            )
        return bilgi, hassas_metin_maskele(hata)[:240]

    async def _ilk_64k_indir(
        self,
        session: aiohttp.ClientSession,
        stream_url: str,
        headers: dict[str, str],
        fallback_ct: str,
        meta_cl: int | None,
        *,
        ssrf_kontrol: bool = False,
    ) -> tuple[bytes, int | None, str] | None:
        istek_hdrs = {**headers, "Range": f"bytes=0-{ILK_ONBELLEK_BOYUT - 1}"}
        try:
            async with self._guvenli_get(
                session, stream_url, headers=istek_hdrs, timeout=self._probe_timeout
            ) as upstream:
                if ssrf_kontrol:
                    son_url = str(upstream.url)
                    if son_url != stream_url and not await asyncio.to_thread(
                        guvenli_genel_url_mi, son_url
                    ):
                        return None
                if upstream.status not in (200, 206):
                    return None
                if upstream.status == 206:
                    veri = await upstream.read()
                    toplam = (
                        _content_range_toplam_coz(upstream.headers.get("Content-Range"))
                        or meta_cl
                    )
                else:
                    parcalar: list[bytes] = []
                    okunan = 0
                    while okunan < ILK_ONBELLEK_BOYUT:
                        parca = await upstream.content.read(ILK_ONBELLEK_BOYUT - okunan)
                        if not parca:
                            break
                        parcalar.append(parca)
                        okunan += len(parca)
                    veri = b"".join(parcalar)
                    cl_hdr = upstream.headers.get("Content-Length")
                    toplam = int(cl_hdr) if cl_hdr and cl_hdr.isdigit() else meta_cl
                if not veri:
                    return None
                if len(veri) > ILK_ONBELLEK_BOYUT:
                    veri = veri[:ILK_ONBELLEK_BOYUT]
                ham_ct = upstream.headers.get("Content-Type") or ""
                ct = (
                    _content_type_temizle(ham_ct, None)
                    if ham_ct.lower().startswith(("audio/", "video/"))
                    else fallback_ct
                )
                return veri, toplam, ct
        except (aiohttp.ClientError, TimeoutError, OSError):
            return None

    async def _aralik_dogrula(
        self,
        session: aiohttp.ClientSession,
        stream_url: str,
        headers: dict[str, str],
        dogrula_pos: int,
        toplam: int | None,
    ) -> bool:
        if dogrula_pos <= 0 or (toplam is not None and dogrula_pos >= toplam):
            return True
        if toplam is not None:
            probe_son = min(toplam - 1, dogrula_pos + ILK_ONBELLEK_BOYUT - 1)
        else:
            probe_son = dogrula_pos + ILK_ONBELLEK_BOYUT - 1
        istek_hdrs = {**headers, "Range": f"bytes={dogrula_pos}-{probe_son}"}
        try:
            async with self._guvenli_get(
                session, stream_url, headers=istek_hdrs, timeout=self._probe_timeout
            ) as upstream:
                if upstream.status != 206:
                    return False
                parca = await upstream.content.read(1024)
                return bool(parca)
        except (aiohttp.ClientError, TimeoutError, OSError):
            return False

    def on_hazirla(self, *video_idler: str) -> None:
        """Sıradaki veya otomatik çalma parçalarını arka planda önceden çözer."""
        if not video_idler:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        for ham in video_idler:
            vid = youtube_video_id_cikar(ham)
            if not vid or vid in self._on_hazirlama_aktif:
                continue
            if self._kasa_getir(vid) is not None or self._onbellek_getir(vid) is not None:
                continue
            self._on_hazirlama_aktif.add(vid)
            gorev = loop.create_task(
                self._on_hazirlama_calistir(vid), name=f"yt-prewarm-{vid}"
            )
            self._on_hazirlama_gorevleri.add(gorev)
            gorev.add_done_callback(self._on_hazirlama_gorevleri.discard)

    async def _on_hazirlama_calistir(self, video_id: str) -> None:
        try:
            async with self._on_hazirlama_semafor:
                if (
                    self._kasa_getir(video_id) is None
                    and self._onbellek_getir(video_id) is None
                ):
                    await self.cozumle(video_id)
        except asyncio.CancelledError:
            raise
        except Exception as hata:  # noqa: BLE001
            logger.debug("Ön hazırlama hatası (%s): %s", video_id, hata)
        finally:
            self._on_hazirlama_aktif.discard(video_id)

    # ---------- HTTP Sunucu Uç Noktaları ----------

    async def _health(self, request: web.Request) -> web.Response:
        return web.Response(text="OK")

    async def _stats(self, request: web.Request) -> web.Response:
        return web.json_response(self.kasa_istatistik())

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        gelen_token = request.query.get("t") or ""
        if not secrets.compare_digest(gelen_token, self._token):
            return web.Response(status=403, text="Forbidden")
        vid = request.match_info.get("vid", "")
        if not _VIDEO_ID_RE.match(vid):
            return web.Response(status=400, text="Bad video id")

        # 1. ÖNCELİK: Disk LRU Opus kasasından sıfır YouTube / sıfır yt-dlp.
        kasa = self._kasa_getir(vid)
        if kasa is not None:
            sonuc = await self._kasa_aktar(request, kasa)
            if sonuc is not None:
                return sonuc

        kayit = self._onbellek_getir(vid)
        if kayit is None:
            if not await self.cozumle(vid):
                return web.Response(status=502, text="Audio resolve failed")
            kasa = self._kasa_getir(vid)
            if kasa is not None:
                sonuc = await self._kasa_aktar(request, kasa)
                if sonuc is not None:
                    return sonuc
            kayit = self._onbellek_getir(vid)
            if kayit is None:
                return web.Response(status=502, text="Audio resolve failed")

        if request.method == "HEAD":
            hdrs = {
                "Content-Type": kayit.content_type,
                "Cache-Control": "no-store",
                "Accept-Ranges": "bytes" if kayit.mod == "dogrudan" else "none",
            }
            if kayit.content_length is not None:
                hdrs["Content-Length"] = str(kayit.content_length)
            return web.Response(status=200, headers=hdrs)

        if kayit.mod == "alt_surec":
            return await self._alt_surec_aktar(request, vid, kayit.profil, kayit.content_type)

        self._kasa_indirmeyi_planla(kayit)
        return await self._dogrudan_aktar(request, vid, kayit)

    async def _url_stream(self, request: web.Request) -> web.StreamResponse:
        gelen_token = request.query.get("t") or ""
        if not secrets.compare_digest(gelen_token, self._token):
            return web.Response(status=403, text="Forbidden")
        anahtar = request.match_info.get("anahtar", "")
        if not _URL_ANAHTAR_RE.match(anahtar):
            return web.Response(status=400, text="Bad media key")

        kayit = self._url_onbellek_getir(anahtar)
        if kayit is None:
            return web.Response(status=404, text="Media key not found")

        if kayit.mod == "yt_yonlendir" and kayit.yt_video_id:
            kasa = self._kasa_getir(kayit.yt_video_id)
            if kasa is not None:
                sonuc = await self._kasa_aktar(request, kasa)
                if sonuc is not None:
                    return sonuc
            if not await self.cozumle(kayit.yt_video_id):
                return web.Response(status=502, text="Audio resolve failed")
            kasa = self._kasa_getir(kayit.yt_video_id)
            if kasa is not None:
                sonuc = await self._kasa_aktar(request, kasa)
                if sonuc is not None:
                    return sonuc
            yt_kayit = self._onbellek_getir(kayit.yt_video_id)
            if yt_kayit is None:
                return web.Response(status=502, text="Audio resolve failed")
            if request.method == "HEAD":
                hdrs = {
                    "Content-Type": yt_kayit.content_type,
                    "Cache-Control": "no-store",
                    "Accept-Ranges": "bytes" if yt_kayit.mod == "dogrudan" else "none",
                }
                if yt_kayit.content_length is not None:
                    hdrs["Content-Length"] = str(yt_kayit.content_length)
                return web.Response(status=200, headers=hdrs)
            if yt_kayit.mod == "dogrudan":
                self._kasa_indirmeyi_planla(yt_kayit)
                return await self._dogrudan_aktar(request, kayit.yt_video_id, yt_kayit)
            return await self._alt_surec_aktar(
                request, kayit.yt_video_id, yt_kayit.profil, yt_kayit.content_type
            )

        if request.method == "HEAD":
            hdrs = {
                "Content-Type": kayit.content_type,
                "Cache-Control": "no-store",
                "Accept-Ranges": "bytes" if kayit.mod == "dogrudan" else "none",
            }
            if kayit.mod == "dogrudan" and kayit.content_length is not None:
                hdrs["Content-Length"] = str(kayit.content_length)
            return web.Response(status=200, headers=hdrs)

        if kayit.mod in ("ffmpeg", "alt_surec"):
            return await self._url_alt_surec_aktar(request, kayit)

        return await self._dogrudan_aktar(
            request,
            f"u:{anahtar}",
            kayit,
            yeniden_coz_fn=lambda eski: self._url_yeniden_cozumle(anahtar, eski),  # type: ignore[arg-type]
            alt_surec_fn=lambda req, aktif: self._url_alt_surec_aktar(req, aktif),  # type: ignore[arg-type]
        )

    async def _kasa_aktar(
        self, request: web.Request, kasa: _KasaKaydi
    ) -> web.StreamResponse | None:
        toplam = kasa.content_length
        if request.method == "HEAD":
            return web.Response(
                status=200,
                headers={
                    "Content-Type": kasa.content_type,
                    "Content-Length": str(toplam),
                    "Accept-Ranges": "bytes",
                    "Cache-Control": "no-store",
                },
            )
        range_mi, bas, son, gecersiz_416 = _range_baslik_coz(
            request.headers.get("Range"), toplam
        )
        if gecersiz_416:
            return web.Response(
                status=416, headers={"Content-Range": f"bytes */{toplam}"}
            )
        hedef_son = toplam - 1 if son is None else min(son, toplam - 1)
        uzunluk = hedef_son - bas + 1
        yanit_hdrs = {
            "Content-Type": kasa.content_type,
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
            "Content-Length": str(uzunluk),
        }
        if range_mi:
            yanit_hdrs["Content-Range"] = f"bytes {bas}-{hedef_son}/{toplam}"

        try:
            ilk = await asyncio.to_thread(
                _kasa_dilim_oku, kasa.veri_yol, bas, min(AKIS_PARCA_BOYUTU, uzunluk)
            )
        except OSError:
            return None
        if not ilk:
            return None

        resp = web.StreamResponse(status=206 if range_mi else 200, headers=yanit_hdrs)
        try:
            await resp.prepare(request)
            await resp.write(ilk)
            pos = bas + len(ilk)
            while pos <= hedef_son and not _istemci_kapandi_mi(request):
                adet = min(AKIS_PARCA_BOYUTU, hedef_son - pos + 1)
                parca = await asyncio.to_thread(_kasa_dilim_oku, kasa.veri_yol, pos, adet)
                if not parca:
                    break
                await resp.write(parca)
                pos += len(parca)
            if pos > hedef_son and not _istemci_kapandi_mi(request):
                await resp.write_eof()
        except _KAPANIS_HATALARI:
            pass
        return resp

    async def _dogrudan_aktar(
        self,
        request: web.Request,
        vid: str,
        kayit: _AkisKaydi | _UrlAkisKaydi,
        *,
        yeniden_coz_fn: Callable[[_AkisKaydi | _UrlAkisKaydi], Awaitable[_AkisKaydi | _UrlAkisKaydi | None]] | None = None,
        alt_surec_fn: Callable[[web.Request, _AkisKaydi | _UrlAkisKaydi], Awaitable[web.StreamResponse]] | None = None,
    ) -> web.StreamResponse:
        toplam = kayit.content_length
        range_mi, bas, son, gecersiz_416 = _range_baslik_coz(
            request.headers.get("Range"), toplam
        )
        if gecersiz_416:
            hdrs = {"Content-Range": f"bytes */{toplam}"} if toplam is not None else {}
            return web.Response(status=416, headers=hdrs)
        if bas >= len(kayit.ilk_64k):
            return await self._upstream_seek_aktar(
                request,
                vid,
                kayit,
                range_mi,
                bas,
                son,
                yeniden_coz_fn=yeniden_coz_fn,
                alt_surec_fn=alt_surec_fn,
            )

        onbellek_len = len(kayit.ilk_64k)
        if son is not None:
            onbellek_bitis = min(onbellek_len, son + 1)
            beklenen_uzunluk: int | None = son - bas + 1
        elif toplam is not None:
            onbellek_bitis = onbellek_len
            beklenen_uzunluk = toplam - bas
        else:
            onbellek_bitis = onbellek_len
            beklenen_uzunluk = None

        yanit_hdrs: dict[str, str] = {
            "Content-Type": kayit.content_type,
            "Accept-Ranges": "bytes",
            "Cache-Control": "no-store",
        }
        if range_mi and son is not None:
            yanit_hdrs["Content-Range"] = (
                f"bytes {bas}-{son}/{toplam}" if toplam is not None else f"bytes {bas}-{son}/*"
            )
        if beklenen_uzunluk is not None and beklenen_uzunluk >= 0:
            yanit_hdrs["Content-Length"] = str(beklenen_uzunluk)

        resp = web.StreamResponse(status=206 if range_mi else 200, headers=yanit_hdrs)
        try:
            await resp.prepare(request)
            await resp.write(kayit.ilk_64k[bas:onbellek_bitis])
            sonraki_pos = onbellek_bitis
            if son is not None and sonraki_pos > son:
                if not _istemci_kapandi_mi(request):
                    await resp.write_eof()
                return resp
            if _istemci_kapandi_mi(request):
                return resp
            tamamlandi = await self._upstream_kalan_aktar(
                request,
                resp,
                vid,
                kayit,
                sonraki_pos,
                son,
                yeniden_coz_fn=yeniden_coz_fn,
            )
            if tamamlandi and not _istemci_kapandi_mi(request):
                await resp.write_eof()
            elif not tamamlandi:
                resp.force_close()
                if request.transport is not None and not request.transport.is_closing():
                    request.transport.close()
        except _KAPANIS_HATALARI:
            pass
        return resp

    async def _upstream_seek_aktar(
        self,
        request: web.Request,
        vid: str,
        kayit: _AkisKaydi | _UrlAkisKaydi,
        range_mi: bool,
        bas: int,
        son: int | None,
        *,
        yeniden_coz_fn: Callable[[_AkisKaydi | _UrlAkisKaydi], Awaitable[_AkisKaydi | _UrlAkisKaydi | None]] | None = None,
        alt_surec_fn: Callable[[web.Request, _AkisKaydi | _UrlAkisKaydi], Awaitable[web.StreamResponse]] | None = None,
    ) -> web.StreamResponse:
        session = self._oturum_getir()
        aktif: _AkisKaydi | _UrlAkisKaydi = kayit
        azami_deneme = 2
        deneme = 0
        denenen_profiller: set[str] = set()

        async def _yeniden_coz(
            mevcut_kayit: _AkisKaydi | _UrlAkisKaydi,
        ) -> _AkisKaydi | _UrlAkisKaydi | None:
            if yeniden_coz_fn is not None:
                return await yeniden_coz_fn(mevcut_kayit)
            if isinstance(mevcut_kayit, _AkisKaydi):
                return await self._yeniden_cozumle(
                    vid,
                    mevcut_kayit,
                    haric_profiller=denenen_profiller,
                    dogrula_pos=bas,
                    beklenen_uzunluk=mevcut_kayit.content_length if bas > 0 else None,
                    beklenen_ct=mevcut_kayit.content_type if bas > 0 else None,
                )
            return None

        async def _alt_yedek(mevcut_kayit: _AkisKaydi | _UrlAkisKaydi) -> web.StreamResponse:
            if alt_surec_fn is not None:
                return await alt_surec_fn(request, mevcut_kayit)
            return await self._alt_surec_aktar(
                request, vid, mevcut_kayit.profil, mevcut_kayit.content_type
            )

        while True:
            if isinstance(aktif, _AkisKaydi):
                kasa = self._kasa_getir(aktif.video_id)
                if kasa is not None and (
                    aktif.content_length is None or kasa.content_length == aktif.content_length
                ):
                    kasa_yanit = await self._kasa_aktar(request, kasa)
                    if kasa_yanit is not None:
                        return kasa_yanit

            toplam = aktif.content_length
            hedef_son = toplam - 1 if son is None and toplam is not None else son
            if hedef_son is not None:
                rng_deger = f"bytes={bas}-{min(hedef_son, bas + UPSTREAM_SEGMENT_BOYUTU - 1)}"
            else:
                rng_deger = f"bytes={bas}-"

            istek_hdrs = {**(aktif.http_headers or {}), "Range": rng_deger}
            try:
                async with self._guvenli_get(session, aktif.stream_url, headers=istek_hdrs) as upstream:
                    if upstream.status == 403 and deneme < azami_deneme:
                        deneme += 1
                        if aktif.profil:
                            denenen_profiller.add(aktif.profil)
                        yeni = await _yeniden_coz(aktif)
                        if yeni is not None and yeni.mod == "dogrudan":
                            aktif = yeni
                            continue
                        if isinstance(aktif, _AkisKaydi):
                            kasa = self._kasa_getir(aktif.video_id)
                            if kasa is not None and (
                                aktif.content_length is None
                                or kasa.content_length == aktif.content_length
                            ):
                                continue
                        self._kayit_onbellek_sil(vid, aktif)
                        if bas == 0:
                            return await _alt_yedek(yeni if yeni is not None else aktif)
                        logger.warning(
                            "Upstream seek HTTP %d (%s, %s)", upstream.status, vid, rng_deger
                        )
                        return web.Response(status=502, text="Upstream audio error")
                    if upstream.status not in (200, 206):
                        if upstream.status in (401, 403, 404, 410):
                            self._kayit_onbellek_sil(vid, aktif)
                        if upstream.status == 403 and bas == 0:
                            return await _alt_yedek(aktif)
                        logger.warning(
                            "Upstream seek HTTP %d (%s, %s)", upstream.status, vid, rng_deger
                        )
                        return web.Response(status=502, text="Upstream audio error")
                    if upstream.status == 200 and bas > 0:
                        return await _alt_yedek(aktif)

                    upstream_toplam = (
                        _content_range_toplam_coz(upstream.headers.get("Content-Range")) or toplam
                    )
                    if upstream_toplam is not None and hedef_son is None:
                        hedef_son = upstream_toplam - 1

                    yanit_hdrs: dict[str, str] = {
                        "Content-Type": aktif.content_type,
                        "Accept-Ranges": "bytes",
                        "Cache-Control": "no-store",
                    }
                    if range_mi and hedef_son is not None:
                        yanit_hdrs["Content-Range"] = (
                            f"bytes {bas}-{hedef_son}/{upstream_toplam}"
                            if upstream_toplam is not None
                            else f"bytes {bas}-{hedef_son}/*"
                        )
                    if hedef_son is not None:
                        yanit_hdrs["Content-Length"] = str(hedef_son - bas + 1)

                    resp = web.StreamResponse(status=206 if range_mi else 200, headers=yanit_hdrs)
                    try:
                        await resp.prepare(request)
                        pos = bas
                        async for parca in upstream.content.iter_chunked(AKIS_PARCA_BOYUTU):
                            if not parca:
                                continue
                            if hedef_son is not None and pos + len(parca) - 1 > hedef_son:
                                kalan = hedef_son - pos + 1
                                if kalan > 0:
                                    await resp.write(parca[:kalan])
                                    pos += kalan
                                break
                            await resp.write(parca)
                            pos += len(parca)
                        tamamlandi = True
                        if hedef_son is None or pos <= hedef_son:
                            tamamlandi = await self._upstream_kalan_aktar(
                                request,
                                resp,
                                vid,
                                aktif,
                                pos,
                                hedef_son,
                                yeniden_cozuldu_mu=(deneme >= azami_deneme),
                                yeniden_coz_fn=yeniden_coz_fn,
                            )
                        if tamamlandi and not _istemci_kapandi_mi(request):
                            await resp.write_eof()
                        elif not tamamlandi:
                            resp.force_close()
                            if request.transport is not None and not request.transport.is_closing():
                                request.transport.close()
                    except _KAPANIS_HATALARI:
                        pass
                    return resp
            except (*_KAPANIS_HATALARI, TimeoutError) as hata:
                if isinstance(hata, asyncio.CancelledError) or _istemci_kapandi_mi(request):
                    return web.Response(status=499)
                if deneme < azami_deneme:
                    deneme += 1
                    if aktif.profil:
                        denenen_profiller.add(aktif.profil)
                    yeni = await _yeniden_coz(aktif)
                    if yeni is not None and yeni.mod == "dogrudan":
                        aktif = yeni
                        continue
                logger.warning("Upstream seek hatası (%s): %s", vid, hata)
                return web.Response(status=502, text="Upstream seek failed")

    async def _upstream_kalan_aktar(
        self,
        request: web.Request,
        resp: web.StreamResponse,
        vid: str,
        kayit: _AkisKaydi | _UrlAkisKaydi,
        baslangic_pos: int,
        son: int | None,
        *,
        yeniden_cozuldu_mu: bool = False,
        yeniden_coz_fn: Callable[[_AkisKaydi | _UrlAkisKaydi], Awaitable[_AkisKaydi | _UrlAkisKaydi | None]] | None = None,
    ) -> bool:
        session = self._oturum_getir()
        aktif: _AkisKaydi | _UrlAkisKaydi = kayit
        pos = baslangic_pos
        azami_deneme = 2
        deneme = 1 if yeniden_cozuldu_mu else 0
        denenen_profiller: set[str] = set()

        async def _yeniden_coz(
            mevcut_kayit: _AkisKaydi | _UrlAkisKaydi,
        ) -> _AkisKaydi | _UrlAkisKaydi | None:
            if yeniden_coz_fn is not None:
                return await yeniden_coz_fn(mevcut_kayit)
            if isinstance(mevcut_kayit, _AkisKaydi):
                return await self._yeniden_cozumle(
                    vid,
                    mevcut_kayit,
                    haric_profiller=denenen_profiller,
                    dogrula_pos=pos,
                    beklenen_uzunluk=mevcut_kayit.content_length,
                    beklenen_ct=mevcut_kayit.content_type,
                )
            return None

        while not _istemci_kapandi_mi(request):
            if son is not None and pos > son:
                return True
            if isinstance(aktif, _AkisKaydi):
                kasa = self._kasa_getir(aktif.video_id)
                if kasa is not None and (
                    aktif.content_length is None or kasa.content_length == aktif.content_length
                ):
                    kasa_son = (kasa.content_length - 1) if son is None else min(son, kasa.content_length - 1)
                    kasa_hata = False
                    while pos <= kasa_son and not _istemci_kapandi_mi(request):
                        adet = min(AKIS_PARCA_BOYUTU, kasa_son - pos + 1)
                        try:
                            parca = await asyncio.to_thread(_kasa_dilim_oku, kasa.veri_yol, pos, adet)
                        except OSError:
                            kasa_hata = True
                            break
                        if not parca:
                            break
                        await resp.write(parca)
                        pos += len(parca)
                    if not kasa_hata:
                        return pos > kasa_son

            if son is not None:
                seg_son: int | None = min(son, pos + UPSTREAM_SEGMENT_BOYUTU - 1)
                rng_deger = f"bytes={pos}-{seg_son}"
            else:
                seg_son = None
                rng_deger = f"bytes={pos}-"

            istek_hdrs = {**(aktif.http_headers or {}), "Range": rng_deger}
            try:
                async with self._guvenli_get(session, aktif.stream_url, headers=istek_hdrs) as upstream:
                    if upstream.status == 403 and deneme < azami_deneme:
                        deneme += 1
                        if aktif.profil:
                            denenen_profiller.add(aktif.profil)
                        yeni = await _yeniden_coz(aktif)
                        if yeni is not None and yeni.mod == "dogrudan":
                            aktif = yeni
                            continue
                        if isinstance(aktif, _AkisKaydi):
                            kasa = self._kasa_getir(aktif.video_id)
                            if kasa is not None and (
                                aktif.content_length is None
                                or kasa.content_length == aktif.content_length
                            ):
                                continue
                        self._kayit_onbellek_sil(vid, aktif)
                        logger.warning(
                            "Upstream 403 sonrası yeniden çözümleme başarısız (%s)", vid
                        )
                        return False
                    if upstream.status == 416:
                        return True
                    if upstream.status != 206:
                        if upstream.status in (401, 403, 404, 410):
                            self._kayit_onbellek_sil(vid, aktif)
                        logger.warning(
                            "Upstream akış HTTP %d (%s, pos=%d)", upstream.status, vid, pos
                        )
                        return False

                    onceki_pos = pos
                    async for parca in upstream.content.iter_chunked(AKIS_PARCA_BOYUTU):
                        if not parca:
                            continue
                        if son is not None and pos + len(parca) - 1 > son:
                            kalan = son - pos + 1
                            if kalan > 0:
                                await resp.write(parca[:kalan])
                                pos += kalan
                            return True
                        await resp.write(parca)
                        pos += len(parca)
                    if pos == onceki_pos or seg_son is None:
                        return True
            except (
                ConnectionError,
                ClientConnectionResetError,
                asyncio.CancelledError,
                web.HTTPException,
            ):
                return False
            except (aiohttp.ClientError, TimeoutError) as hata:
                if _istemci_kapandi_mi(request):
                    return False
                if deneme < azami_deneme:
                    deneme += 1
                    if aktif.profil:
                        denenen_profiller.add(aktif.profil)
                    yeni = await _yeniden_coz(aktif)
                    if yeni is not None and yeni.mod == "dogrudan":
                        aktif = yeni
                        continue
                logger.warning("Upstream akış kesildi (%s, pos=%d): %s", vid, pos, hata)
                return False
        return False

    async def _alt_surec_aktar(
        self, request: web.Request, vid: str, tercih_profil: str, content_type: str
    ) -> web.StreamResponse:
        try:
            await asyncio.wait_for(self._alt_surec_semafor.acquire(), timeout=10.0)
        except TimeoutError:
            return web.Response(status=503, text="Stream worker busy")
        try:
            yt_url = f"https://www.youtube.com/watch?v={vid}"
            profiller = sorted(
                _COZUM_PROFILLERI, key=lambda item: 0 if item[0] == tercih_profil else 1
            )
            proc: asyncio.subprocess.Process | None = None
            ilk_parca = b""
            son_hata = ""
            for _profil_adi, ek_arg in profiller:
                cmd = [
                    YTDLP_YOL,
                    "-q",
                    "--no-warnings",
                    "--no-playlist",
                    *ek_arg,
                    "-f",
                    _YTDLP_FORMAT_SECICI,
                    "-o",
                    "-",
                    "--",
                    yt_url,
                ]
                p = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=alt_surec_ortami(),
                )
                self._aktif_surecler.add(p)
                assert p.stdout is not None
                try:
                    veri = await asyncio.wait_for(p.stdout.read(16384), timeout=15.0)
                except TimeoutError:
                    await self._sureci_kapat(p)
                    son_hata = "timeout"
                    continue
                except asyncio.CancelledError:
                    await self._sureci_kapat(p)
                    return web.Response(status=499)
                if veri:
                    proc = p
                    ilk_parca = veri
                    break
                err = b""
                if p.stderr:
                    try:
                        err = await asyncio.wait_for(p.stderr.read(512), timeout=2.0)
                    except TimeoutError:
                        pass
                await self._sureci_kapat(p)
                son_hata = hassas_metin_maskele(err.decode("utf-8", "replace").strip())

            if proc is None or not ilk_parca:
                logger.warning("yt-dlp alt süreç boş akış (%s): %s", vid, son_hata)
                return web.Response(status=502, text="Empty audio stream")

            resp = web.StreamResponse(
                status=200,
                headers={
                    "Content-Type": content_type,
                    "Accept-Ranges": "none",
                    "Cache-Control": "no-store",
                },
            )
            try:
                await resp.prepare(request)
                await resp.write(ilk_parca)
                assert proc.stdout is not None
                while not _istemci_kapandi_mi(request):
                    parca = await proc.stdout.read(AKIS_PARCA_BOYUTU)
                    if not parca:
                        break
                    await resp.write(parca)
                if not _istemci_kapandi_mi(request):
                    await resp.write_eof()
            except _KAPANIS_HATALARI:
                pass
            finally:
                await self._sureci_kapat(proc)
            return resp
        finally:
            self._alt_surec_semafor.release()

    async def _url_alt_surec_aktar(
        self, request: web.Request, kayit: _UrlAkisKaydi
    ) -> web.StreamResponse:
        """
        HLS/DASH/canlı veya MP4/video konteynerleri için `yt-dlp -o -` (+ mevcutsa
        `ffmpeg -vn -c:a libopus -f webm pipe:1`) boru hattı ile akış sağlar.
        """
        try:
            await asyncio.wait_for(self._alt_surec_semafor.acquire(), timeout=10.0)
        except TimeoutError:
            return web.Response(status=503, text="Stream worker busy")
        ffmpeg_yol = _ffmpeg_yolu_bul() if kayit.mod == "ffmpeg" else None
        ek_arg: list[str] = []
        if kayit.yt_video_id:
            for p_ad, p_arg in _COZUM_PROFILLERI:
                if p_ad == kayit.profil:
                    ek_arg.extend(p_arg)
                    break
            else:
                ek_arg.extend(self._evrensel_ytdlp_ek_arg())
        else:
            ek_arg.extend(self._evrensel_ytdlp_ek_arg())

        ytdlp_cmd = [
            YTDLP_YOL,
            "-q",
            "--no-warnings",
            "--no-playlist",
            *ek_arg,
            "-f",
            _YTDLP_FORMAT_SECICI,
            "-o",
            "-",
            "--",
            kayit.hedef_url,
        ]

        ytdlp_proc: asyncio.subprocess.Process | None = None
        ffmpeg_proc: asyncio.subprocess.Process | None = None
        r_fd: int | None = None
        w_fd: int | None = None

        try:
            temiz_env = alt_surec_ortami()
            if ffmpeg_yol:
                r_fd, w_fd = os.pipe()
                ytdlp_proc = await asyncio.create_subprocess_exec(
                    *ytdlp_cmd,
                    stdout=w_fd,
                    stderr=asyncio.subprocess.PIPE,
                    env=temiz_env,
                )
                self._aktif_surecler.add(ytdlp_proc)
                os.close(w_fd)
                w_fd = None

                ffmpeg_cmd = [
                    ffmpeg_yol,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-protocol_whitelist",
                    "pipe,fd",
                    "-i",
                    "pipe:0",
                    "-vn",
                    "-c:a",
                    "libopus",
                    "-b:a",
                    "192k",
                    "-vbr",
                    "on",
                    "-compression_level",
                    "10",
                    "-frame_duration",
                    "20",
                    "-application",
                    "audio",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-f",
                    "webm",
                    "pipe:1",
                ]
                ffmpeg_proc = await asyncio.create_subprocess_exec(
                    *ffmpeg_cmd,
                    stdin=r_fd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=temiz_env,
                )
                self._aktif_surecler.add(ffmpeg_proc)
                os.close(r_fd)
                r_fd = None
                cikti_proc = ffmpeg_proc
                yanit_ct = "audio/webm"
            else:
                ytdlp_proc = await asyncio.create_subprocess_exec(
                    *ytdlp_cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=temiz_env,
                )
                self._aktif_surecler.add(ytdlp_proc)
                cikti_proc = ytdlp_proc
                yanit_ct = kayit.content_type

            assert cikti_proc.stdout is not None
            try:
                ilk_parca = await asyncio.wait_for(
                    cikti_proc.stdout.read(16384), timeout=25.0
                )
            except TimeoutError:
                logger.warning(
                    "Evrensel alt süreç ilk veri zaman aşımı (%s)", kayit.anahtar
                )
                return web.Response(status=502, text="Audio stream timeout")
            except asyncio.CancelledError:
                return web.Response(status=499)

            if not ilk_parca:
                err_txt = ""
                for p in (ffmpeg_proc, ytdlp_proc):
                    if p is not None and p.stderr is not None:
                        try:
                            err_b = await asyncio.wait_for(p.stderr.read(512), timeout=1.5)
                            if err_b:
                                err_txt = hassas_metin_maskele(
                                    err_b.decode("utf-8", "replace").strip()
                                )
                                break
                        except TimeoutError:
                            pass
                logger.warning(
                    "Evrensel alt süreç boş akış (%s): %s", kayit.anahtar, err_txt
                )
                return web.Response(status=502, text="Empty audio stream")

            resp = web.StreamResponse(
                status=200,
                headers={
                    "Content-Type": yanit_ct,
                    "Accept-Ranges": "none",
                    "Cache-Control": "no-store",
                },
            )
            try:
                await resp.prepare(request)
                await resp.write(ilk_parca)
                while not _istemci_kapandi_mi(request):
                    parca = await cikti_proc.stdout.read(AKIS_PARCA_BOYUTU)
                    if not parca:
                        break
                    await resp.write(parca)
                if not _istemci_kapandi_mi(request):
                    await resp.write_eof()
            except _KAPANIS_HATALARI:
                pass
            return resp
        except OSError as hata:
            logger.warning("Evrensel alt süreç başlatılamadı (%s): %s", kayit.anahtar, hata)
            return web.Response(status=502, text="Subprocess launch failed")
        finally:
            if r_fd is not None:
                try:
                    os.close(r_fd)
                except OSError:
                    pass
            if w_fd is not None:
                try:
                    os.close(w_fd)
                except OSError:
                    pass
            if ffmpeg_proc is not None:
                await self._sureci_kapat(ffmpeg_proc)
            if ytdlp_proc is not None:
                await self._sureci_kapat(ytdlp_proc)
            self._alt_surec_semafor.release()

    async def _sureci_kapat(self, proc: asyncio.subprocess.Process) -> None:
        self._aktif_surecler.discard(proc)
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except (ProcessLookupError, TimeoutError):
                try:
                    proc.kill()
                    await proc.wait()
                except ProcessLookupError:
                    pass
            except asyncio.CancelledError:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
