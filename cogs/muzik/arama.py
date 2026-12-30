"""
MezarBot v2 — Lavalink v4 / Wavelink 3.x Akıllı Arama, Parça Bilgisi ve Otomatik Tamamlama.

Öncelik ve doğruluk kuralları:
  1. Doğrudan YouTube URL'lerinde Radio/Mix (&list=RD..., &start_radio=1) parametreleri
     temizlenir; böylece yapıştırılan tek şarkı yerine rastgele Mix listesi açılmaz.
  2. Arama önceliği: ytmsearch: -> ytsearch: -> spsearch:
  3. Anti-remix stüdyo puanlaması (en_iyi_parca_sec): kullanıcı açıkça istemedikçe
     remix / 2.0 / slowed / hoodtrap / cover / shorts / live vb. varyantlar ağır ceza alır.
  4. 18+ yaş kısıtlamalı tekil YouTube bağlantılarında oEmbed yedeğiyle başlık/sanatçı
     çözülüp temiz stüdyo eşleşmesi bulunur.
  5. Yedek aramalarda sıkı başlık/süre benzerlik kontrolü ile alakasız şarkı açılması önlenir.
  6. Yerel akış vekili (127.0.0.1 / localhost) URL'leri kullanıcıya asla sızdırılmaz;
     geçerli YouTube kimliği varsa temiz izleme URL'si ve HQ kapak yeniden oluşturulur.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import random
import re
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import parse_qs, urlencode, urlparse

import aiohttp
import wavelink
from discord import app_commands

from cogs.muzik.deezer import (
    DeezerParca,
    deezer_parca_ara,
    deezer_radyo_getir,
)
from utils.timeparse import zaman_damgasi_bicimle

logger = logging.getLogger("MezarBot.Muzik.Arama")

ARAMA_ON_EKLERI: tuple[str, ...] = ("ytmsearch", "ytsearch", "spsearch")
ARAMA_ZAMAN_ASIMI_SN: float = 8.0

ONERI_MIN_SURE_MS: int = 90_000
ONERI_MAX_SURE_MS: int = 540_000
ONERI_HAVUZ_BOYUTU: int = 12
ONERI_ARAMA_ZAMAN_ASIMI_SN: float = 4.5
ISRC_ARAMA_ZAMAN_ASIMI_SN: float = 6.0

OEMBED_ZAMAN_ASIMI_SN: float = 4.0
OTOMATIK_TAMAMLAMA_TOPLAM_SURE_SN: float = 1.8
OTOMATIK_TAMAMLAMA_YTM_SURE_SN: float = 1.2

_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_ISRC_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}\d{7}$")
_PROXY_STREAM_RE = re.compile(r"^/stream/([A-Za-z0-9_-]{11})(?:\.[A-Za-z0-9]+)?$")
_PROXY_UNIVERSAL_RE = re.compile(r"^/u/([A-Za-z0-9_-]{8,64})(?:\.[A-Za-z0-9]+)?$")
_YEREL_HOSTLAR: frozenset[str] = frozenset({"127.0.0.1", "localhost", "0.0.0.0", "::1"})
_BILINMEYEN_BASLIKLAR: frozenset[str] = frozenset({"unknown title", "bilinmeyen parca", "bilinmeyen parça"})
_BILINMEYEN_SANATCILAR: frozenset[str] = frozenset({"unknown artist", "bilinmeyen sanatci", "bilinmeyen sanatçı"})

_GURULTU_DESENLERI = re.compile(
    r"\([^)]*(?:official|video|audio|lyrics?|visualizer|music\s*video|mv|prod\.?|remaster|hd|4k|clip|live|topic|karaoke)[^)]*\)"
    r"|\[[^\]]*(?:official|video|audio|lyrics?|visualizer|music\s*video|mv|prod\.?|remaster|hd|4k|clip|live|topic|karaoke)[^\]]*\]",
    re.IGNORECASE,
)
_GURULTU_KELIMELER: frozenset[str] = frozenset(
    {
        "official", "video", "audio", "music", "mv", "lyrics", "lyric", "visualizer",
        "hd", "4k", "hq", "prod", "by", "feat", "ft", "featuring", "vevo", "topic",
        "youtube", "remastered", "remaster", "version", "explicit", "clean", "radio",
        "edit", "original", "clip", "full",
    }
)
_TR_DONUSUM = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")

_FONETIK_ESITLER: dict[str, str] = {
    "klub": "kulup",
    "club": "kulup",
    "clup": "kulup",
    "klup": "kulup",
    "kulub": "kulup",
    "clube": "kulup",
}

_VARYANT_DESENLERI: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("remix", re.compile(r"\b(?:club\s+remix|remix|rmx)\b")),
    ("2.0", re.compile(r"(?<!\d)2\.0(?!\d)")),
    ("3.0", re.compile(r"(?<!\d)3\.0(?!\d)")),
    ("hoodtrap", re.compile(r"\bhood\s*trap\b")),
    ("drill", re.compile(r"\bdrill\b")),
    ("bootleg", re.compile(r"\bbootleg\b")),
    ("mashup", re.compile(r"\bmash\s*up\b")),
    ("slowed", re.compile(r"\bslowed\b")),
    ("reverb", re.compile(r"\breverb\b")),
    ("speed_up", re.compile(r"\b(?:sped|speed)\s*up\b")),
    ("nightcore", re.compile(r"\bnightcore\b")),
    ("daycore", re.compile(r"\bdaycore\b")),
    ("8d", re.compile(r"\b8d\b")),
    ("bass_boost", re.compile(r"\bbass\s*boost(?:ed)?\b")),
    ("cover", re.compile(r"\b(?:ai\s+)?cover\b")),
    ("karaoke", re.compile(r"\bkaraoke\b")),
    ("instrumental", re.compile(r"\binstrumental\b")),
    ("acapella", re.compile(r"\bacapella\b")),
    ("live", re.compile(r"\blive\b")),
    ("konser", re.compile(r"\bkonser\b")),
    ("acoustic", re.compile(r"\b(?:akustik|acoustic)\b")),
    ("tiktok", re.compile(r"\btiktok\b")),
    ("shorts", re.compile(r"(?:^|\s)#?shorts\b")),
    ("hakansiz", re.compile(r"\bhakansiz\b")),
    ("version", re.compile(r"\b(?:versiyon|version)\b")),
    ("extended_mix", re.compile(r"\bextended\s+(?:mix|version|edit)\b")),
    ("dub_mix", re.compile(r"\bdub\s+(?:mix|version)\b")),
    ("club_mix", re.compile(r"\bclub\s+mix\b")),
    ("radio_edit", re.compile(r"\bradio\s+(?:edit|mix)\b")),
    ("vip_mix", re.compile(r"\b(?:vip|festival|dj|afro|continuous)\s+mix\b")),
    ("rework", re.compile(r"\b(?:rework|refix|re-?edit|megamix|nonstop)\b")),
    ("parantez_edit", re.compile(r"\([^)]*\bedit\b[^)]*\)|\[[^\]]*\bedit\b[^\]]*\]")),
    ("slow_fast_reverb", re.compile(r"\b(?:slow|fast)\s*(?:and|&|\+)\s*reverb\b")),
    ("loop_hour", re.compile(r"\b(?:\d+\s*(?:hour|hours|hr|hrs|saat)|looped)\b")),
    ("parody_meme", re.compile(r"\b(?:parody|parodi|meme\s+version|chipmunk|earrape|ai\s+voice)\b")),
    ("dj_set", re.compile(r"\b(?:dj\s+set|live\s+set|boiler\s+room|mixtape\s+\d{4})\b")),
    ("reaction_review", re.compile(r"\b(?:reaction|reaksiyon|tepki|review|inceleme|breakdown|analysis|analiz|explained)\b")),
    ("tutorial_lesson", re.compile(r"\b(?:tutorial|lesson|how\s+to\s+play|synthesia|guitar\s+tab|piano\s+cover)\b")),
    ("teaser_trailer", re.compile(r"\b(?:teaser|trailer|fragman|snippet|preview|behind\s+the\s+scenes|making\s+of|kamera\s+arkasi)\b")),
)
_MUZIK_DISI_DESENLERI: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "spor",
        re.compile(
            r"\b(?:football|futbol|soccer|skills?\s*(?:and\s+)?goals?|goals?\s*(?:and\s+)?assists?|"
            r"highlights?|goller|mac\s+ozeti|dribbling|free\s*kicks?|champions\s+league|"
            r"premier\s+league|world\s+cup|la\s+liga|nba\s+highlights?|ufc|mma|f1\s+highlights?|"
            r"is\s+easy\s+for|insane\s+skills|crazy\s+skills|unbelievable\s+skills|best\s+goals|"
            r"greatest\s+moments|destroys|humiliates)\b"
        ),
    ),
    (
        "oyun_montaj",
        re.compile(
            r"\b(?:montage|montaj|gameplay|walkthrough|playthrough|let\s+s\s+play|lets\s+play|"
            r"speedrun|valorant|fortnite|minecraft|pubg|csgo|cs2|mlbb|mobile\s+legends|"
            r"league\s+of\s+legends|lol\s+montage|gta\s+v|gta\s+5|roblox|fifa\s*\d{2}|fc\s*2[456]|"
            r"twitch\s+clips?|funny\s+moments|best\s+moments|komik\s+anlar)\b"
        ),
    ),
    (
        "cocuk_dans",
        re.compile(
            r"\b(?:baby\s+dance|kids\s+dance|nursery\s+rhymes?|cocomelon|baby\s+shark|"
            r"cocuk\s+sarkilari|ninni|masal|cartoon|cizgi\s+film|just\s+dance|zumba|"
            r"workout\s+music|fitness\s+dance|aerobics)\b"
        ),
    ),
    (
        "konusma_vlog",
        re.compile(
            r"\b(?:podcast|interview|roportaj|soylesi|vlog|prank|saka|challenge|unboxing|"
            r"mukbang|asmr|stand\s+up|standup|haber|belgesel|documentary|ted\s+talk|"
            r"audiobook|sesli\s+kitap|motivasyon|speech)\b"
        ),
    ),
    (
        "edit_derleme",
        re.compile(
            r"\b(?:amv|gmv|mmv|edit\s+audio|anime\s+edit|football\s+edit|car\s+edit|"
            r"compilation|derleme|top\s*10|top\s*20|top\s*50|best\s+of\s+\d{4}|"
            r"try\s+not\s+to|en\s+iyi\s+\d+)\b"
        ),
    ),
)
_MUZIK_DISI_ALAN_ADLARI: frozenset[str] = frozenset(
    {
        "tiktok.com",
        "vm.tiktok.com",
        "instagram.com",
        "x.com",
        "twitter.com",
        "reddit.com",
        "redd.it",
        "facebook.com",
        "fb.watch",
        "twitch.tv",
        "kick.com",
    }
)
_FEAT_PARANTEZ_RE = re.compile(
    r"\(\s*(?:feat\.?|ft\.?|featuring|düet|duet)\b[^)]*\)|\[\s*(?:feat\.?|ft\.?|featuring|düet|duet)\b[^\]]*\]",
    re.IGNORECASE,
)
_FEAT_SONU_RE = re.compile(
    r"\s+(?:feat\.?|ft\.?|featuring|düet|duet)\b.*$", re.IGNORECASE
)
_HASHTAG_RE = re.compile(r"(?:^|\s)#[^\s#]+")
_SON_GURULTU_RE = re.compile(
    r"(?:\s+[-–—|]\s*|\s+)(?:official\s+(?:music\s+video|lyric\s+video|video|audio|visualizer)|music\s+video|lyric\s+video|visualizer)\s*$",
    re.IGNORECASE,
)
_UZUN_DERLEME_IZIN_RE = re.compile(r"\b(?:mix|megamix|compilation|playlist|full\s*album|saat|hour)\b")
_DEVAM_RAKAMI_RE = re.compile(r"(?<!\S)([2-9])(?!\S)")
_RESMI_STUDYO_RE = re.compile(r"\bofficial\s*(?:audio|video|music\s*video|lyric\s*video)\b", re.IGNORECASE)
_TOPIC_RE = re.compile(r"\s*-\s*topic\s*$", re.IGNORECASE)


@dataclass(slots=True, frozen=True)
class ParcaBilgisi:
    baslik: str
    sanatci: str
    url: str
    sure_ms: int
    canli_mi: bool
    asil_id: str
    kapak_url: str


def url_mi(sorgu: str) -> bool:
    temiz = sorgu.strip()
    if not temiz or " " in temiz:
        return False
    ayrik = urlparse(temiz)
    return ayrik.scheme in ("http", "https") and bool(ayrik.netloc)


def _yerel_url_mi(url: str) -> bool:
    temiz = (url or "").strip()
    if not temiz:
        return False
    ayrik = urlparse(temiz)
    host = (ayrik.hostname or "").lower()
    if host:
        return host in _YEREL_HOSTLAR or host.startswith("127.") or host.endswith(".localhost")
    alt = temiz.lower()
    if any(p in alt for p in ("127.0.0.1:", "localhost:", "0.0.0.0:", "[::1]:")) and (
        "/u/" in alt or "/stream/" in alt
    ):
        return True
    return bool(
        _PROXY_STREAM_RE.match(ayrik.path) or _PROXY_UNIVERSAL_RE.match(ayrik.path)
    )


def _youtube_video_id_cikar(deger: str | None) -> str | None:
    if not deger:
        return None
    temiz = deger.strip()
    if _VIDEO_ID_RE.match(temiz):
        return temiz
    if not url_mi(temiz):
        return None
    ayrik = urlparse(temiz)
    host = (ayrik.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if _yerel_url_mi(temiz):
        eslesme = _PROXY_STREAM_RE.match(ayrik.path)
        return eslesme.group(1) if eslesme else None
    if host == "youtu.be":
        parca = ayrik.path.strip("/").split("/", 1)[0]
        return parca if _VIDEO_ID_RE.match(parca) else None
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        qs = parse_qs(ayrik.query)
        if qs.get("v"):
            aday = qs["v"][0]
            return aday if _VIDEO_ID_RE.match(aday) else None
        parca = ayrik.path.strip("/").split("/")
        if len(parca) >= 2 and parca[0] in ("shorts", "embed", "live"):
            aday = parca[1]
            return aday if _VIDEO_ID_RE.match(aday) else None
    return None


def _ekstra_sozluk(parca: object) -> dict[str, object]:
    ekstra = getattr(parca, "extras", None)
    if ekstra is None:
        return {}
    if isinstance(ekstra, dict):
        return dict(ekstra)
    try:
        return dict(ekstra)  # type: ignore[arg-type]
    except TypeError:
        pass
    try:
        return dict(vars(ekstra))
    except TypeError:
        return {}


def _guvenli_int(deger: object) -> int:
    if deger is None or isinstance(deger, bool):
        return 0
    try:
        return max(0, int(deger))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def url_temizle(sorgu: str) -> str:
    """YouTube tek video URL'lerinden Radio/Mix (&list=RD..., &start_radio=1) eklerini temizler."""
    temiz = sorgu.strip()
    if not url_mi(temiz):
        return temiz
    ayrik = urlparse(temiz)
    host = (ayrik.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]

    video_id: str | None = None
    qs = parse_qs(ayrik.query)

    if host == "youtu.be":
        parca = ayrik.path.strip("/").split("/", 1)[0]
        if parca:
            video_id = parca
    elif host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        if ayrik.path == "/watch" and qs.get("v"):
            video_id = qs["v"][0]
        elif ayrik.path.startswith(("/shorts/", "/embed/", "/live/")):
            parca = ayrik.path.strip("/").split("/")
            if len(parca) >= 2:
                video_id = parca[1]

    if not video_id:
        return temiz

    liste = (qs.get("list") or [""])[0]
    start_radio = (qs.get("start_radio") or [""])[0]
    if (
        start_radio == "1"
        or liste.startswith(("RD", "LM", "WL", "LL"))
        or (liste and host == "youtu.be")
        or (not liste)
    ):
        return f"https://www.youtube.com/watch?v={video_id}"

    yeni_qs = {"v": video_id, "list": liste}
    return f"https://www.youtube.com/watch?{urlencode(yeni_qs)}"


def _metin_normalize(metin_str: str) -> str:
    s = (metin_str or "").translate(_TR_DONUSUM).lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _varyant_metin_normalize(metin_str: str) -> str:
    s = (metin_str or "").translate(_TR_DONUSUM).lower()
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9.#()\[\]\s]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _varyant_isaretleri_bul(metin_str: str) -> set[str]:
    norm = _varyant_metin_normalize(metin_str)
    if not norm:
        return set()
    return {anahtar for anahtar, desen in _VARYANT_DESENLERI if desen.search(norm)}


def _muzik_disi_isaretleri_bul(metin_str: str) -> set[str]:
    norm = _metin_normalize(metin_str)
    if not norm:
        return set()
    return {anahtar for anahtar, desen in _MUZIK_DISI_DESENLERI if desen.search(norm)}


def _muzik_disi_url_mi(url: str) -> bool:
    temiz = (url or "").strip()
    if not temiz:
        return False
    hedef = temiz if "://" in temiz else f"https://{temiz}"
    try:
        ayrik = urlparse(hedef)
    except ValueError:
        return False
    host = (ayrik.hostname or "").rstrip(".").lower()
    if not host:
        return False
    for alan in _MUZIK_DISI_ALAN_ADLARI:
        if host == alan or host.endswith(f".{alan}"):
            return True
    if host == "youtube.com" or host.endswith(".youtube.com"):
        yol = (ayrik.path or "").lower()
        if yol == "/shorts" or yol.startswith("/shorts/"):
            return True
    return False


def muzik_disi_mi(baslik: str, sanatci: str = "", url: str = "") -> bool:
    """Parçanın kısa sosyal video, canlı yayın platformu veya müzik dışı içerik olup olmadığını döndürür."""
    if url and _muzik_disi_url_mi(url):
        return True
    return bool(_muzik_disi_isaretleri_bul(f"{baslik or ''} {sanatci or ''}"))


def _fonetik_kelimeler(metin_str: str) -> list[str]:
    norm = _metin_normalize(metin_str)
    if not norm:
        return []
    sonuc: list[str] = []
    for tok in norm.split():
        if len(tok) < 2 or tok in _GURULTU_KELIMELER:
            continue
        sonuc.append(_FONETIK_ESITLER.get(tok, tok))
    return sonuc


def _anlamli_kelimeler(metin_str: str) -> set[str]:
    temiz = _GURULTU_DESENLERI.sub(" ", metin_str or "")
    norm = _metin_normalize(temiz)
    return {w for w in norm.split() if len(w) >= 2 and w not in _GURULTU_KELIMELER}


def _ana_baslik(baslik: str) -> str:
    temiz = _GURULTU_DESENLERI.sub(" ", baslik or "")
    temiz = _FEAT_PARANTEZ_RE.sub(" ", temiz)
    temiz = _HASHTAG_RE.sub(" ", temiz)
    temiz = re.sub(r"\s+", " ", temiz).strip()
    if " | " in temiz:
        for parca in temiz.split(" | "):
            p = parca.strip()
            if len(p) >= 2 and _anlamli_kelimeler(p):
                temiz = p
                break
    secilen = temiz
    for ayirici in (" - ", " – ", " — "):
        if ayirici in temiz:
            sol, sag = temiz.split(ayirici, 1)
            sag_temiz = _SON_GURULTU_RE.sub("", _FEAT_SONU_RE.sub("", sag)).strip()
            sol_temiz = _SON_GURULTU_RE.sub("", _FEAT_SONU_RE.sub("", sol)).strip()
            if len(sag_temiz) >= 2 and _anlamli_kelimeler(sag_temiz):
                secilen = sag_temiz
                if ayirici in secilen:
                    ic_sol, ic_sag = secilen.rsplit(ayirici, 1)
                    if not _anlamli_kelimeler(ic_sag) and _anlamli_kelimeler(ic_sol):
                        secilen = ic_sol.strip()
                break
            if len(sol_temiz) >= 2 and _anlamli_kelimeler(sol_temiz):
                secilen = sol_temiz
                break
    secilen = _FEAT_SONU_RE.sub("", secilen)
    secilen = _SON_GURULTU_RE.sub("", secilen)
    return re.sub(r"\s+", " ", secilen).strip()


def baslik_anahtari(baslik: str) -> str:
    """Yinelenen şarkı tespiti için normalize edilmiş çekirdek başlık anahtarı üretir."""
    return _metin_normalize(_ana_baslik(baslik))


def _sanatci_temizle(sanatci: str) -> str:
    temiz = (sanatci or "").strip()
    if not temiz or temiz.lower() in _BILINMEYEN_SANATCILAR:
        return ""
    temiz = _TOPIC_RE.sub("", temiz)
    temiz = re.sub(
        r"\bOfficial(?:\s+(?:Channel|Music|Audio|Video|Artist))?\b",
        " ",
        temiz,
        flags=re.IGNORECASE,
    )
    temiz = re.sub(r"(?:\s+\bVEVO\b|(?<=[A-Za-z0-9])VEVO\b)", "", temiz)
    temiz = re.sub(r"\bvevo\b", "", temiz, flags=re.IGNORECASE)
    temiz = re.sub(r"\s+", " ", temiz).strip(" -|•")
    if temiz.lower() in _BILINMEYEN_SANATCILAR:
        return ""
    return temiz


def parca_bilgisi_cikar(parca: wavelink.Playable) -> ParcaBilgisi:
    """Wavelink parçasından yerel proxy URL'lerinden arındırılmış ve extras öncelikli metaveri çıkarır."""
    ekstra = _ekstra_sozluk(parca)

    asil_baslik = str(ekstra.get("asil_baslik") or "").strip()
    ham_baslik = str(getattr(parca, "title", "") or "").strip()
    if asil_baslik and asil_baslik.lower() not in _BILINMEYEN_BASLIKLAR:
        baslik = asil_baslik
    elif ham_baslik and ham_baslik.lower() not in _BILINMEYEN_BASLIKLAR:
        baslik = ham_baslik
    else:
        baslik = asil_baslik or ham_baslik

    asil_sanatci = str(ekstra.get("asil_sanatci") or "").strip()
    ham_sanatci = str(getattr(parca, "author", "") or "").strip()
    if asil_sanatci and asil_sanatci.lower() not in _BILINMEYEN_SANATCILAR:
        sanatci = asil_sanatci
    elif ham_sanatci and ham_sanatci.lower() not in _BILINMEYEN_SANATCILAR:
        sanatci = ham_sanatci
    else:
        sanatci = asil_sanatci or ham_sanatci

    asil_sure_ms = _guvenli_int(ekstra.get("asil_sure_ms"))
    ham_sure_ms = _guvenli_int(getattr(parca, "length", 0))
    sure_ms = asil_sure_ms if asil_sure_ms > 0 else ham_sure_ms
    if "asil_canli_mi" in ekstra:
        canli_mi = bool(ekstra.get("asil_canli_mi"))
    else:
        canli_mi = bool(getattr(parca, "is_stream", False)) and not bool(asil_sure_ms)

    asil_id_ham = str(ekstra.get("asil_id") or "").strip()
    asil_url_ham = str(ekstra.get("asil_url") or "").strip()
    ham_url = str(getattr(parca, "uri", "") or "").strip()
    ham_id = str(getattr(parca, "identifier", "") or "").strip()

    url = ""
    for aday_url in (asil_url_ham, ham_url):
        if aday_url and url_mi(aday_url) and not _yerel_url_mi(aday_url):
            url = url_temizle(aday_url)
            break

    yt_kaynak_olabilir = (not url) or ("youtube.com" in url) or ("youtu.be" in url)
    yt_vid = (
        (_youtube_video_id_cikar(asil_id_ham) if _VIDEO_ID_RE.match(asil_id_ham) else None)
        or _youtube_video_id_cikar(asil_url_ham)
        or _youtube_video_id_cikar(ham_url)
        or (
            _youtube_video_id_cikar(ham_id)
            if (yt_kaynak_olabilir or (url_mi(ham_url) and _yerel_url_mi(ham_url)))
            else None
        )
    )

    if not url and yt_vid:
        url = f"https://www.youtube.com/watch?v={yt_vid}"

    if asil_id_ham and not _yerel_url_mi(asil_id_ham):
        asil_id = asil_id_ham
    elif yt_vid:
        asil_id = yt_vid
    elif ham_id and not _yerel_url_mi(ham_id):
        asil_id = ham_id
    else:
        asil_id = ""

    asil_kapak = str(ekstra.get("asil_kapak") or "").strip()
    ham_kapak = str(getattr(parca, "artwork", "") or "").strip()
    kapak_url = ""
    for aday_kapak in (asil_kapak, ham_kapak):
        if aday_kapak and url_mi(aday_kapak) and not _yerel_url_mi(aday_kapak):
            kapak_url = aday_kapak
            break
    if not kapak_url and yt_vid:
        kapak_url = f"https://i.ytimg.com/vi/{yt_vid}/hqdefault.jpg"

    return ParcaBilgisi(
        baslik=baslik,
        sanatci=sanatci,
        url=url,
        sure_ms=sure_ms,
        canli_mi=canli_mi,
        asil_id=asil_id,
        kapak_url=kapak_url,
    )


def _token_eslesir_mi(hedef_tok: str, aday_toklar: Sequence[str]) -> bool:
    if hedef_tok in aday_toklar:
        return True
    # Bitişik/ayrık yazım eşleşmesi: "cashflow" <-> ["cash", "flow"], "benfero" <-> ["ben", "fero"].
    if len(hedef_tok) >= 4 and len(aday_toklar) >= 2:
        for i in range(len(aday_toklar) - 1):
            ikili = aday_toklar[i] + aday_toklar[i + 1]
            if ikili == hedef_tok:
                return True
            if abs(len(ikili) - len(hedef_tok)) <= 2 and difflib.SequenceMatcher(None, hedef_tok, ikili).ratio() >= 0.85:
                return True
    if len(hedef_tok) < 3:
        return False
    for aday_tok in aday_toklar:
        if len(aday_tok) >= 3 and difflib.SequenceMatcher(None, hedef_tok, aday_tok).ratio() >= 0.78:
            return True
        # Ters yön: sorguda "cash flow", adayda "cashflow" varsa önek/sonek eşleşmesi.
        if (
            len(hedef_tok) >= 4
            and len(aday_tok) >= len(hedef_tok) + 3
            and (aday_tok.startswith(hedef_tok) or aday_tok.endswith(hedef_tok))
        ):
            return True
    return False


def _sorgu_eslesme_durumu(
    aday: wavelink.Playable, sorgu: str
) -> tuple[float, bool, set[str], set[str], set[str], set[str]]:
    """Adayın sorguyla kelime eşleşme oranını, tam eşleşme durumunu ve varyant/müzik-dışı kümelerini döner."""
    bilgi = parca_bilgisi_cikar(aday)
    birlesik = f"{bilgi.baslik} {bilgi.sanatci}"
    sorgu_varyantlari = _varyant_isaretleri_bul(sorgu)
    aday_varyantlari = _varyant_isaretleri_bul(birlesik)
    sorgu_muzik_disi = _muzik_disi_isaretleri_bul(sorgu)
    aday_muzik_disi = _muzik_disi_isaretleri_bul(birlesik)

    sorgu_varyant_kelimeleri = {
        tok
        for v in sorgu_varyantlari
        for tok in _fonetik_kelimeler(v.replace("_", " "))
    }
    sorgu_toklar = [t for t in _fonetik_kelimeler(sorgu) if t not in sorgu_varyant_kelimeleri]
    aday_toklar = _fonetik_kelimeler(birlesik)
    if not sorgu_toklar:
        return (1.0, True, sorgu_varyantlari, aday_varyantlari, sorgu_muzik_disi, aday_muzik_disi)
    if not aday_toklar:
        return (0.0, False, sorgu_varyantlari, aday_varyantlari, sorgu_muzik_disi, aday_muzik_disi)
    eslesen = sum(1 for tok in sorgu_toklar if _token_eslesir_mi(tok, aday_toklar))
    oran = eslesen / len(sorgu_toklar)
    return (oran, oran >= 0.99, sorgu_varyantlari, aday_varyantlari, sorgu_muzik_disi, aday_muzik_disi)


def _havuzda_guclu_eslesme_var_mi(
    adaylar: Sequence[wavelink.Playable], sorgu: str
) -> bool:
    """ytmsearch sonuçlarında sorguyu tam karşılayan temiz bir aday olup olmadığını kontrol eder."""
    if not adaylar or not sorgu.strip():
        return False
    for aday in adaylar[:10]:
        oran, tam, s_var, a_var, s_md, a_md = _sorgu_eslesme_durumu(aday, sorgu)
        if not tam:
            continue
        if a_var - s_var:
            continue
        if a_md - s_md:
            continue
        if s_var and not (s_var & a_var):
            continue
        return True
    return False


def _parca_puani(aday: wavelink.Playable, idx: int, sorgu: str) -> float:
    bilgi = parca_bilgisi_cikar(aday)
    puan = float(100 - min(idx, 8) * 3)

    ham_baslik = bilgi.baslik
    ham_sanatci = bilgi.sanatci
    birlesik = f"{ham_baslik} {ham_sanatci}"

    (
        oran,
        tam_eslesme,
        sorgu_varyantlari,
        aday_varyantlari,
        sorgu_muzik_disi,
        aday_muzik_disi,
    ) = _sorgu_eslesme_durumu(aday, sorgu)

    istenmeyen = aday_varyantlari - sorgu_varyantlari
    if istenmeyen:
        puan -= 65.0

    istenmeyen_muzik_disi = aday_muzik_disi - sorgu_muzik_disi
    if istenmeyen_muzik_disi:
        puan -= 75.0

    # Kademeli kelime eşleşme bilgileri (varyant bonusu ve yarım eşleşme koruması için).
    sorgu_varyant_kelimeleri = {
        tok
        for v in sorgu_varyantlari
        for tok in _fonetik_kelimeler(v.replace("_", " "))
    }
    sorgu_toklar = [t for t in _fonetik_kelimeler(sorgu) if t not in sorgu_varyant_kelimeleri]
    sorgu_tok_sayisi = len(sorgu_toklar)
    aday_baslik_toklar = [
        t for t in _fonetik_kelimeler(_ana_baslik(ham_baslik)) if t not in sorgu_varyant_kelimeleri
    ]
    baslik_tam_kapsam = (
        len(aday_baslik_toklar) >= 2
        and all(_token_eslesir_mi(bt, sorgu_toklar) for bt in aday_baslik_toklar)
    )

    # Kullanıcı açıkça remix / slowed / cover vb. istediyse — ama yalnızca şarkı adı/sanatçı da tutuyorsa — öne çıkar.
    if sorgu_varyantlari:
        if (sorgu_varyantlari & aday_varyantlari) and (oran >= 0.65 or baslik_tam_kapsam):
            puan += 30.0
        elif not (sorgu_varyantlari & aday_varyantlari):
            puan -= 45.0

    norm_sorgu = _metin_normalize(re.sub(r"\b\d+\.\d+\b", " ", sorgu))
    sorgu_devam = set(_DEVAM_RAKAMI_RE.findall(norm_sorgu))
    aday_devam = set(_DEVAM_RAKAMI_RE.findall(_metin_normalize(re.sub(r"\b\d+\.\d+\b", " ", _ana_baslik(ham_baslik)))))
    istenmeyen_devam = bool(aday_devam - sorgu_devam)
    if istenmeyen_devam:
        puan -= 45.0

    sure_ms = bilgi.sure_ms
    if sure_ms > 0:
        if sure_ms < 75_000 and not ({"shorts", "tiktok"} & sorgu_varyantlari):
            puan -= 45.0
        elif sure_ms > 900_000 and not _UZUN_DERLEME_IZIN_RE.search(norm_sorgu):
            puan -= 45.0

    # Kademeli kelime eşleşme puanı (yarım eşleşmeler yanlış şarkı/sanatçı açamaz).
    if sorgu_tok_sayisi >= 2:
        if tam_eslesme and not istenmeyen_devam:
            puan += 25.0
        elif oran >= 0.75:
            puan -= 18.0
        elif oran >= 0.50:
            # İşbirliği/-Topic kayıtlarında (örn. "Fight Kulüp — Ben Fero - Topic") şarkı başlığı tam tutuyorsa hafif ceza.
            puan -= 10.0 if (baslik_tam_kapsam and not istenmeyen_devam) else 50.0
        else:
            puan -= 80.0
    elif sorgu_tok_sayisi == 1 and tam_eslesme and not istenmeyen_devam:
        puan += 15.0

    # Resmi stüdyo sinyalleri (+25 üst sınır).
    studyo_bonus = 0.0
    if _TOPIC_RE.search(ham_sanatci) or _RESMI_STUDYO_RE.search(birlesik):
        studyo_bonus += 10.0
    if tam_eslesme and not istenmeyen_devam:
        studyo_bonus += 10.0
    if 90_000 <= sure_ms <= 480_000:
        studyo_bonus += 5.0
    if not istenmeyen and not istenmeyen_muzik_disi and (not sorgu_varyantlari or (sorgu_varyantlari & aday_varyantlari)):
        puan += studyo_bonus

    return puan


def _adaylari_sirala(adaylar: Sequence[wavelink.Playable], sorgu: str) -> list[wavelink.Playable]:
    ust_dilim = list(adaylar[:16])
    if not ust_dilim or not sorgu.strip() or url_mi(sorgu):
        return ust_dilim
    puanli = [(_parca_puani(aday, idx, sorgu), -idx, aday) for idx, aday in enumerate(ust_dilim)]
    puanli.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in puanli]


def en_iyi_parca_sec(
    adaylar: Sequence[wavelink.Playable], sorgu: str
) -> wavelink.Playable | None:
    """Anti-remix ve resmi stüdyo puanlamasıyla ilk 10 aday arasından en doğru parçayı seçer."""
    sirali = _adaylari_sirala(adaylar, sorgu)
    return sirali[0] if sirali else None


def _sanatci_eslesir_mi(hedef_sanatci: str, aday_sanatci: str, aday_baslik: str) -> bool:
    temiz_hedef = _sanatci_temizle(hedef_sanatci)
    hedef_toklar = _fonetik_kelimeler(temiz_hedef)
    if not hedef_toklar:
        return True
    aday_sanatci_toklar = _fonetik_kelimeler(_sanatci_temizle(aday_sanatci))
    aday_tum_toklar = _fonetik_kelimeler(f"{aday_sanatci} {aday_baslik}")
    if any(_token_eslesir_mi(tok, aday_sanatci_toklar) for tok in hedef_toklar):
        return True
    return any(_token_eslesir_mi(tok, aday_tum_toklar) for tok in hedef_toklar)


def hedef_parca_sec(
    adaylar: Sequence[wavelink.Playable],
    *,
    baslik: str,
    sanatci: str = "",
    sure_ms: int = 0,
) -> wavelink.Playable | None:
    """
    Kanonik (başlık, sanatçı, süre) bilgisine göre en kesin stüdyo kaydını seçer.
    Eşik altı veya uyumsuz adaylarda yanlış parça açmak yerine None döner.
    """
    temiz_baslik = (baslik or "").strip()
    if not temiz_baslik or not adaylar:
        return None
    temiz_sanatci = _sanatci_temizle(sanatci)
    hedef_birlesik = f"{temiz_baslik} {temiz_sanatci}".strip()
    hedef_varyantlar = _varyant_isaretleri_bul(hedef_birlesik)
    hedef_muzik_disi = _muzik_disi_isaretleri_bul(hedef_birlesik)
    hedef_devam = set(_DEVAM_RAKAMI_RE.findall(_metin_normalize(_ana_baslik(temiz_baslik))))
    hedef_baslik_toklar = _fonetik_kelimeler(_ana_baslik(temiz_baslik))
    hedef_sanatci_toklar = _fonetik_kelimeler(temiz_sanatci)

    en_iyi_puan: float | None = None
    en_iyi_aday: wavelink.Playable | None = None

    for idx, aday in enumerate(adaylar[:10]):
        if bool(getattr(aday, "is_stream", False)):
            continue
        bilgi = parca_bilgisi_cikar(aday)
        if not bilgi.baslik or bilgi.baslik.lower() in _BILINMEYEN_BASLIKLAR:
            continue
        if not eslesme_uygun_mu(
            bilgi.baslik,
            bilgi.sanatci,
            bilgi.sure_ms,
            temiz_baslik,
            temiz_sanatci,
            sure_ms,
        ):
            continue

        puan = float(40 - idx * 2)
        aday_birlesik = f"{bilgi.baslik} {bilgi.sanatci}"
        aday_varyantlar = _varyant_isaretleri_bul(aday_birlesik)
        istenmeyen = aday_varyantlar - hedef_varyantlar
        if istenmeyen:
            puan -= 80.0
        elif hedef_varyantlar and (hedef_varyantlar & aday_varyantlar):
            puan += 25.0

        if _muzik_disi_isaretleri_bul(aday_birlesik) - hedef_muzik_disi:
            puan -= 85.0

        aday_devam = set(_DEVAM_RAKAMI_RE.findall(_metin_normalize(_ana_baslik(bilgi.baslik))))
        if aday_devam - hedef_devam:
            puan -= 30.0

        if sure_ms > 0 and bilgi.sure_ms > 0:
            fark_ms = abs(bilgi.sure_ms - sure_ms)
            if fark_ms <= 5_000:
                puan += 30.0
            elif fark_ms <= 12_000:
                puan += 18.0
            elif fark_ms <= 22_000:
                puan += 5.0
            elif fark_ms > 60_000:
                puan -= 90.0
            elif fark_ms > 30_000:
                puan -= 45.0

        aday_baslik_toklar = _fonetik_kelimeler(_ana_baslik(bilgi.baslik))
        if hedef_baslik_toklar and aday_baslik_toklar:
            eslesen_b = sum(1 for t in hedef_baslik_toklar if _token_eslesir_mi(t, aday_baslik_toklar))
            b_oran = eslesen_b / len(hedef_baslik_toklar)
            if b_oran >= 0.99:
                puan += 25.0
            elif b_oran < 0.60:
                puan -= 70.0

        if hedef_sanatci_toklar:
            if _sanatci_eslesir_mi(temiz_sanatci, bilgi.sanatci, bilgi.baslik):
                puan += 25.0
            else:
                puan -= 45.0

        if _TOPIC_RE.search(bilgi.sanatci) or _RESMI_STUDYO_RE.search(aday_birlesik):
            puan += 15.0

        if puan >= 40.0 and (en_iyi_puan is None or puan > en_iyi_puan):
            en_iyi_puan = puan
            en_iyi_aday = aday

    return en_iyi_aday


async def isrc_veya_studyo_ara(
    baslik: str,
    sanatci: str = "",
    *,
    sure_ms: int = 0,
    isrc: str = "",
    zaman_asimi: float = ISRC_ARAMA_ZAMAN_ASIMI_SN,
) -> wavelink.Playable | None:
    """Önce kesin ISRC koduyla, ardından temiz stüdyo sorgusuyla en doğru kaydı bulur."""
    temiz_isrc = (isrc or "").strip().upper()
    if _ISRC_RE.match(temiz_isrc):
        isrc_sorgu = f'"{temiz_isrc}"'
        for kaynak in ("ytmsearch", "ytsearch"):
            sonuc = await parca_ara(isrc_sorgu, kaynaklar=(kaynak,), zaman_asimi=zaman_asimi)
            if not sonuc:
                continue
            adaylar = list(sonuc.tracks) if isinstance(sonuc, wavelink.Playlist) else list(sonuc)
            secilen = hedef_parca_sec(
                adaylar, baslik=baslik, sanatci=sanatci, sure_ms=sure_ms
            )
            if secilen is not None:
                return secilen

    temiz_sorgu = sorgu_temizle(baslik, sanatci)
    if not temiz_sorgu:
        return None
    for kaynak in ("ytmsearch", "ytsearch"):
        sonuc = await parca_ara(temiz_sorgu, kaynaklar=(kaynak,), zaman_asimi=zaman_asimi)
        if not sonuc:
            continue
        adaylar = list(sonuc.tracks) if isinstance(sonuc, wavelink.Playlist) else list(sonuc)
        secilen = hedef_parca_sec(
            adaylar, baslik=baslik, sanatci=sanatci, sure_ms=sure_ms
        )
        if secilen is not None:
            return secilen
    return None


async def deezer_parca_eslestir(
    baslik: str,
    sanatci: str = "",
    *,
    sure_ms: int = 0,
) -> DeezerParca | None:
    """Deezer açık kataloğunda sıkı başlık/sanatçı/süre/anti-varyant doğrulamalı eşleşme bulur."""
    temiz_baslik = _ana_baslik(baslik)
    if not temiz_baslik or temiz_baslik.lower() in _BILINMEYEN_BASLIKLAR:
        return None
    temiz_sanatci = _sanatci_temizle(sanatci)
    hedef_birlesik = f"{baslik} {temiz_sanatci}"
    hedef_varyantlar = _varyant_isaretleri_bul(hedef_birlesik)
    hedef_muzik_disi = _muzik_disi_isaretleri_bul(hedef_birlesik)

    sorgular: list[str] = []
    if temiz_sanatci:
        sorgular.append(f'artist:"{temiz_sanatci}" track:"{temiz_baslik}"')
    genel = sorgu_temizle(temiz_baslik, temiz_sanatci)
    if genel:
        sorgular.append(genel)

    en_iyi_puan: float | None = None
    en_iyi: DeezerParca | None = None

    for sorgu in sorgular:
        adaylar = await deezer_parca_ara(sorgu, limit=8)
        for aday in adaylar:
            aday_birlesik = f"{aday.baslik} {aday.sanatci}"
            aday_varyantlar = _varyant_isaretleri_bul(aday_birlesik)
            if aday_varyantlar - hedef_varyantlar:
                continue
            if _muzik_disi_isaretleri_bul(aday_birlesik) - hedef_muzik_disi:
                continue
            if not eslesme_uygun_mu(
                aday.baslik,
                aday.sanatci,
                aday.sure_ms,
                baslik,
                temiz_sanatci,
                sure_ms,
            ):
                continue
            if temiz_sanatci and not _sanatci_eslesir_mi(temiz_sanatci, aday.sanatci, aday.baslik):
                continue

            puan = 50.0
            if sure_ms > 0 and aday.sure_ms > 0:
                fark_ms = abs(aday.sure_ms - sure_ms)
                if fark_ms <= 5_000:
                    puan += 30.0
                elif fark_ms <= 12_000:
                    puan += 15.0
                else:
                    puan -= 10.0
            if baslik_anahtari(aday.baslik) == baslik_anahtari(baslik):
                puan += 20.0
            if en_iyi_puan is None or puan > en_iyi_puan:
                en_iyi_puan = puan
                en_iyi = aday
        if en_iyi is not None:
            return en_iyi
    return en_iyi


def sorgu_temizle(baslik: str, sanatci: str = "") -> str:
    temiz_b = _GURULTU_DESENLERI.sub(" ", baslik or "")
    temiz_b = re.sub(r"[❌✖️•|]+", " ", temiz_b)
    temiz_b = re.sub(r"\s+", " ", temiz_b).strip()

    temiz_s = _TOPIC_RE.sub("", sanatci or "")
    temiz_s = re.sub(r"\s+", " ", temiz_s).strip()

    norm_b = _metin_normalize(temiz_b)
    norm_s = _metin_normalize(temiz_s)
    if temiz_s and norm_s and norm_s not in norm_b:
        return f"{temiz_b} {temiz_s}".strip()
    return temiz_b or temiz_s


def eslesme_uygun_mu(
    aday_baslik: str,
    aday_sanatci: str,
    aday_sure_ms: int,
    asil_baslik: str,
    asil_sanatci: str = "",
    asil_sure_ms: int = 0,
) -> bool:
    if asil_sure_ms > 0 and aday_sure_ms > 0:
        fark = abs(aday_sure_ms - asil_sure_ms)
        izin = max(25_000, int(asil_sure_ms * 0.20))
        if fark > izin:
            return False

    asil_ana_kelimeler = _anlamli_kelimeler(_ana_baslik(asil_baslik))
    aday_ana_kelimeler = _anlamli_kelimeler(_ana_baslik(aday_baslik))
    asil_tum_kelimeler = _anlamli_kelimeler(f"{asil_baslik} {asil_sanatci}")
    aday_tum_kelimeler = _anlamli_kelimeler(f"{aday_baslik} {aday_sanatci}")

    if not asil_ana_kelimeler or not aday_ana_kelimeler:
        return False

    ana_kesisim = asil_ana_kelimeler & aday_ana_kelimeler
    if not ana_kesisim:
        oran_ana = difflib.SequenceMatcher(
            None,
            _metin_normalize(_ana_baslik(asil_baslik)),
            _metin_normalize(_ana_baslik(aday_baslik)),
        ).ratio()
        if oran_ana < 0.80:
            return False
    else:
        asil_oran = len(ana_kesisim) / len(asil_ana_kelimeler)
        aday_oran = len(ana_kesisim) / len(aday_ana_kelimeler)
        tum_kesisim = asil_tum_kelimeler & aday_tum_kelimeler
        tum_oran = len(tum_kesisim) / max(1, len(asil_tum_kelimeler))
        aday_sanatci_kel = _anlamli_kelimeler(aday_sanatci)
        sanatci_baslikta = bool(aday_sanatci_kel and (aday_sanatci_kel & asil_ana_kelimeler))
        if asil_oran < 0.60 and tum_oran < 0.60 and not (sanatci_baslikta and aday_oran >= 0.80):
            return False
        if len(aday_ana_kelimeler) > len(asil_ana_kelimeler) and aday_oran < 0.50:
            return False

    return True


async def youtube_oembed_coz(video_id_veya_url: str) -> tuple[str, str] | None:
    """18+ veya kısıtlı YouTube videolarında giriş gerektirmeden oEmbed (başlık, sanatçı) çözer."""
    vid = _youtube_video_id_cikar(video_id_veya_url)
    if not vid:
        return None
    oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json"
    zaman = aiohttp.ClientTimeout(total=OEMBED_ZAMAN_ASIMI_SN)
    try:
        async with aiohttp.ClientSession(timeout=zaman) as oturum:
            async with oturum.get(oembed_url) as yanit:
                if yanit.status != 200:
                    logger.debug("YouTube oEmbed başarısız (%s): HTTP %s", vid, yanit.status)
                    return None
                veri = await yanit.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError) as hata:
        logger.debug("YouTube oEmbed hatası (%s): %s", vid, hata)
        return None

    if not isinstance(veri, dict):
        return None
    baslik = str(veri.get("title") or "").strip()
    sanatci = str(veri.get("author_name") or "").strip()
    if not baslik:
        return None
    return (baslik, sanatci)


async def parca_ara(
    sorgu: str,
    *,
    kaynaklar: Sequence[str] = ARAMA_ON_EKLERI,
    zaman_asimi: float = ARAMA_ZAMAN_ASIMI_SN,
    oembed_yedek: bool = True,
) -> wavelink.Search:
    temiz = sorgu.strip()
    if not temiz:
        return []

    if url_mi(temiz):
        hedef = url_temizle(temiz)
        if hedef != temiz:
            logger.info("YouTube URL temizlendi (Mix/Radio kaldırıldı): %s -> %s", temiz[:90], hedef)
        try:
            sonuc = await asyncio.wait_for(
                wavelink.Playable.search(hedef, source=None),
                timeout=zaman_asimi,
            )
            if sonuc:
                return sonuc
        except (TimeoutError, wavelink.LavalinkLoadException, wavelink.WavelinkException) as hata:
            logger.warning("URL yüklenemedi (%s): %s", hedef[:80], hata)

        if not oembed_yedek:
            return []

        # 18+ yaş kısıtlamalı veya engelli tekil YouTube bağlantısı için oEmbed yedeği.
        qs = parse_qs(urlparse(hedef).query)
        vid = _youtube_video_id_cikar(hedef)
        if vid and not qs.get("list"):
            oembed = await youtube_oembed_coz(vid)
            if oembed:
                baslik, sanatci = oembed
                yedek_sorgu = sorgu_temizle(baslik, sanatci)
                if yedek_sorgu:
                    logger.info("YouTube oEmbed yedeği aranıyor (%s): %s", vid, yedek_sorgu[:80])
                    yedek_sure = min(zaman_asimi, 6.0)
                    for kaynak in ("ytmsearch", "spsearch", "ytsearch"):
                        try:
                            yedek_sonuc = await asyncio.wait_for(
                                wavelink.Playable.search(yedek_sorgu, source=kaynak),
                                timeout=yedek_sure,
                            )
                        except (TimeoutError, wavelink.LavalinkLoadException) as hata:
                            logger.debug("oEmbed yedek kaynağı başarısız (%s): %s", kaynak, hata)
                            continue
                        except wavelink.WavelinkException as hata:
                            logger.warning("oEmbed yedek Wavelink hatası (%s): %s", kaynak, hata)
                            break
                        if not yedek_sonuc:
                            continue
                        parcalar = (
                            yedek_sonuc.tracks
                            if isinstance(yedek_sonuc, wavelink.Playlist)
                            else list(yedek_sonuc)
                        )
                        kalan = [
                            p
                            for p in parcalar
                            if str(getattr(p, "identifier", "") or "").strip() != vid
                            and _youtube_video_id_cikar(getattr(p, "uri", None)) != vid
                        ]
                        if kalan:
                            secilen = en_iyi_parca_sec(kalan, yedek_sorgu)
                            if secilen is not None:
                                return [secilen] + [p for p in kalan if p is not secilen]
                            return kalan
        return []

    birlesik_sonuc: list[wavelink.Playable] = []

    def _parcalari_birlestir(oncelikli: Sequence[wavelink.Playable], ikincil: Sequence[wavelink.Playable]) -> list[wavelink.Playable]:
        sonuc_listesi: list[wavelink.Playable] = []
        gorulen_kimlikler: set[str] = set()
        for p in list(oncelikli) + list(ikincil):
            kimlik = str(getattr(p, "identifier", "") or getattr(p, "uri", "") or id(p))
            if kimlik in gorulen_kimlikler:
                continue
            gorulen_kimlikler.add(kimlik)
            sonuc_listesi.append(p)
        return sonuc_listesi

    ytsearch_planli = "ytsearch" in kaynaklar
    for kaynak in kaynaklar:
        try:
            kalan_sure = min(zaman_asimi, 4.5) if (birlesik_sonuc and kaynak == "ytsearch") else zaman_asimi
            sonuc = await asyncio.wait_for(
                wavelink.Playable.search(temiz, source=kaynak),
                timeout=kalan_sure,
            )
        except TimeoutError:
            logger.warning("Arama zaman aşımı (%s): %s", kaynak, temiz[:60])
            continue
        except wavelink.LavalinkLoadException as hata:
            logger.debug("Kaynak başarısız (%s): %s", kaynak, hata)
            continue
        except wavelink.WavelinkException as hata:
            logger.warning("Wavelink arama hatası (%s): %s", kaynak, hata)
            break

        if not sonuc:
            continue

        sonuc_listesi = list(sonuc.tracks) if isinstance(sonuc, wavelink.Playlist) else list(sonuc)

        # ytmsearch'te tam ve temiz eşleşme yoksa ytsearch sonuçlarıyla birleştirip en iyisini seç.
        if (
            kaynak == "ytmsearch"
            and ytsearch_planli
            and not isinstance(sonuc, wavelink.Playlist)
            and not _havuzda_guclu_eslesme_var_mi(sonuc_listesi, temiz)
        ):
            birlesik_sonuc = sonuc_listesi[:8]
            continue

        if birlesik_sonuc:
            # ytmsearch zayıf kaldı: ytsearch güçlü eşleşme bulduysa ytsearch'ü öne al, aksi halde dengeli birleştir.
            if _havuzda_guclu_eslesme_var_mi(sonuc_listesi, temiz):
                return _parcalari_birlestir(sonuc_listesi[:10], birlesik_sonuc[:6])
            return _parcalari_birlestir(birlesik_sonuc[:6], sonuc_listesi[:10])
        return sonuc

    return birlesik_sonuc


def _ekstra_dict_kopya(parca: object) -> dict[str, object]:
    return _ekstra_sozluk(parca)


def _ekstra_guncelle(parca: object, veri: dict[str, object]) -> None:
    ekstra = getattr(parca, "extras", None)
    if isinstance(ekstra, dict):
        ekstra.update(veri)
    elif ekstra is None:
        try:
            setattr(parca, "extras", dict(veri))
        except AttributeError:
            pass
    else:
        for k, v in veri.items():
            try:
                setattr(ekstra, k, v)
            except AttributeError:
                pass


def _son_sanatci_anahtarlari(son_sanatcilar: Sequence[str], limit: int = 2) -> set[str]:
    sonuc: set[str] = set()
    for s in list(son_sanatcilar)[-limit:]:
        norm = _metin_normalize(_sanatci_temizle(s))
        if norm:
            sonuc.add(norm)
    return sonuc


def _parca_yt_id(parca: wavelink.Playable | None) -> str | None:
    if parca is None:
        return None
    bilgi = parca_bilgisi_cikar(parca)
    return (
        (_youtube_video_id_cikar(bilgi.asil_id) if _VIDEO_ID_RE.match(bilgi.asil_id) else None)
        or _youtube_video_id_cikar(bilgi.url)
        or _youtube_video_id_cikar(getattr(parca, "identifier", None))
    )


async def _yt_radyo_mix_yukle(vid: str) -> list[wavelink.Playable]:
    if not _VIDEO_ID_RE.match(vid):
        return []
    urller = (
        f"https://music.youtube.com/watch?v={vid}&list=RDAMVM{vid}",
        f"https://www.youtube.com/watch?v={vid}&list=RD{vid}",
    )
    for url in urller:
        try:
            sonuc = await asyncio.wait_for(
                wavelink.Playable.search(url, source=None),
                timeout=ONERI_ARAMA_ZAMAN_ASIMI_SN,
            )
        except (TimeoutError, wavelink.LavalinkLoadException, wavelink.WavelinkException) as hata:
            logger.debug("YT Radio Mix yüklenemedi (%s): %s", url[:65], hata)
            continue
        if not sonuc:
            continue
        parcalar = list(sonuc.tracks) if isinstance(sonuc, wavelink.Playlist) else list(sonuc)
        if parcalar:
            return parcalar
    return []


def _aday_filtre_uygun_mu(
    aday: wavelink.Playable,
    *,
    yasak_idler: set[str],
    yasak_basliklar: set[str],
    havuz_idleri: set[str],
    havuz_basliklari: set[str],
) -> tuple[bool, set[str], str]:
    if bool(getattr(aday, "is_stream", False)):
        return False, set(), ""
    aday_bilgi = parca_bilgisi_cikar(aday)
    sure_ms = aday_bilgi.sure_ms or _guvenli_int(getattr(aday, "length", 0))
    if sure_ms < ONERI_MIN_SURE_MS or sure_ms > ONERI_MAX_SURE_MS:
        return False, set(), ""
    aday_baslik = aday_bilgi.baslik
    if not aday_baslik or aday_baslik.lower() in _BILINMEYEN_BASLIKLAR:
        return False, set(), ""
    if _varyant_isaretleri_bul(f"{aday_baslik} {aday_bilgi.sanatci}"):
        return False, set(), ""
    if _muzik_disi_isaretleri_bul(f"{aday_baslik} {aday_bilgi.sanatci}"):
        return False, set(), ""
    aday_id = str(getattr(aday, "identifier", "") or "").strip()
    aday_kimlikler = {x for x in (aday_id, aday_bilgi.asil_id) if x}
    if aday_kimlikler & yasak_idler:
        return False, set(), ""
    aday_anahtar = baslik_anahtari(aday_baslik)
    if not aday_anahtar or aday_anahtar in yasak_basliklar:
        return False, set(), ""
    if (aday_kimlikler & havuz_idleri) or (aday_anahtar in havuz_basliklari):
        return False, set(), ""
    return True, aday_kimlikler, aday_anahtar


def _agirlikli_havuz_sec(
    havuz: Sequence[wavelink.Playable],
    son_sanatci_normlar: set[str],
) -> wavelink.Playable | None:
    if not havuz:
        return None
    if len(havuz) == 1:
        return havuz[0]
    agirliklar: list[float] = []
    uzunluk = len(havuz)
    for i, parca in enumerate(havuz):
        bilgi = parca_bilgisi_cikar(parca)
        temel = float(uzunluk - i)
        sanatci_norm = _metin_normalize(_sanatci_temizle(bilgi.sanatci))
        if sanatci_norm and sanatci_norm in son_sanatci_normlar:
            temel *= 0.35
        birlesik = f"{bilgi.baslik} {bilgi.sanatci}"
        if (
            _TOPIC_RE.search(bilgi.sanatci)
            or _RESMI_STUDYO_RE.search(birlesik)
            or "vevo" in (bilgi.sanatci or "").lower()
        ):
            temel *= 1.40
        if len(bilgi.baslik) > 85 or (
            " | " in bilgi.baslik and not _RESMI_STUDYO_RE.search(bilgi.baslik)
        ):
            temel *= 0.50
        agirliklar.append(max(0.2, temel))
    return random.choices(list(havuz), weights=agirliklar, k=1)[0]


async def _deezer_radyodan_sec(
    tohum_bilgi: ParcaBilgisi,
    *,
    yasak_idler: set[str],
    yasak_basliklar: set[str],
    son_sanatci_normlar: set[str],
) -> wavelink.Playable | None:
    eslesen = await deezer_parca_eslestir(
        tohum_bilgi.baslik,
        tohum_bilgi.sanatci,
        sure_ms=tohum_bilgi.sure_ms,
    )
    if eslesen is None or eslesen.sanatci_id <= 0:
        return None
    radyo_parcalar = await deezer_radyo_getir(eslesen.sanatci_id, limit=25)
    if not radyo_parcalar:
        return None

    uygun_taze: list[DeezerParca] = []
    uygun_diger: list[DeezerParca] = []
    for d in radyo_parcalar:
        if d.sure_ms < ONERI_MIN_SURE_MS or d.sure_ms > ONERI_MAX_SURE_MS:
            continue
        if _varyant_isaretleri_bul(f"{d.baslik} {d.sanatci}"):
            continue
        if _muzik_disi_isaretleri_bul(f"{d.baslik} {d.sanatci}"):
            continue
        anahtar = baslik_anahtari(d.baslik)
        if not anahtar or anahtar in yasak_basliklar:
            continue
        sanatci_norm = _metin_normalize(_sanatci_temizle(d.sanatci))
        if sanatci_norm and sanatci_norm in son_sanatci_normlar:
            uygun_diger.append(d)
        else:
            uygun_taze.append(d)

    sirali = uygun_taze + uygun_diger
    if not sirali:
        return None
    ust = sirali[:8]
    random.shuffle(ust)
    sirali = ust + sirali[8:]
    for d in sirali[:5]:
        kopru = await isrc_veya_studyo_ara(
            d.baslik,
            d.sanatci,
            sure_ms=d.sure_ms,
            isrc=d.isrc,
            zaman_asimi=ONERI_ARAMA_ZAMAN_ASIMI_SN,
        )
        if kopru is None:
            continue
        kopru_bilgi = parca_bilgisi_cikar(kopru)
        kopru_vid = _parca_yt_id(kopru)
        kopru_id = str(getattr(kopru, "identifier", "") or "").strip()
        kopru_kimlikler = {x for x in (kopru_id, kopru_bilgi.asil_id, kopru_vid) if x}
        if kopru_kimlikler & yasak_idler:
            continue
        _ekstra_guncelle(
            kopru,
            {
                **_ekstra_dict_kopya(kopru),
                "asil_baslik": d.baslik,
                "asil_sanatci": d.sanatci,
                "asil_sure_ms": d.sure_ms or kopru_bilgi.sure_ms,
                "asil_url": d.url or kopru_bilgi.url,
                "asil_kapak": d.kapak_url or kopru_bilgi.kapak_url,
                "asil_isrc": d.isrc,
                "asil_id": kopru_vid or kopru_bilgi.asil_id,
                "spotify_kopru_denendi": True,
            },
        )
        return kopru
    return None


async def benzer_parca_oner(
    son_parca: wavelink.Playable,
    *,
    gorulen_idler: set[str],
    gorulen_basliklar: set[str],
    capa_parca: wavelink.Playable | None = None,
    son_sanatcilar: Sequence[str] = (),
) -> wavelink.Playable | None:
    """
    Çapalı Çoklu-Graf Radyo Motoru:
    1) YouTube Music Radio Mix (RDAMVM{vid} -> RD{vid}) — kullanıcının seçtiği çapa parçaya bağlı.
    2) Deezer Sanatçı Radyosu (/artist/{id}/radio + /related) -> ISRC stüdyo köprüsü.
    3) Sadece ilk iki katman boş kalırsa sıkı sanatçı-içi arama yedeği (asla '* mix' metin araması yok).
    """
    son_bilgi = parca_bilgisi_cikar(son_parca)
    capa_bilgi = parca_bilgisi_cikar(capa_parca) if capa_parca is not None else son_bilgi
    son_sanatci_normlar = _son_sanatci_anahtarlari(son_sanatcilar, limit=2)

    yasak_idler: set[str] = {str(x).strip() for x in gorulen_idler if x}
    if son_bilgi.asil_id:
        yasak_idler.add(son_bilgi.asil_id)
    ham_son_id = str(getattr(son_parca, "identifier", "") or "").strip()
    if ham_son_id and not (url_mi(ham_son_id) and _yerel_url_mi(ham_son_id)):
        yasak_idler.add(ham_son_id)

    yasak_basliklar: set[str] = set()
    for b in gorulen_basliklar:
        if not b:
            continue
        yasak_basliklar.add(str(b).strip().lower())
        norm_b = baslik_anahtari(str(b))
        if norm_b:
            yasak_basliklar.add(norm_b)
    son_anahtar = baslik_anahtari(son_bilgi.baslik)
    if son_anahtar:
        yasak_basliklar.add(son_anahtar)

    adaylar: list[wavelink.Playable] = []
    havuz_idleri: set[str] = set()
    havuz_basliklari: set[str] = set()

    def _adaylari_ekle(parcalar: Sequence[wavelink.Playable], *, sanatci_sart_toklar: Sequence[str] = ()) -> None:
        for aday in parcalar:
            uygun, kimlikler, anahtar = _aday_filtre_uygun_mu(
                aday,
                yasak_idler=yasak_idler,
                yasak_basliklar=yasak_basliklar,
                havuz_idleri=havuz_idleri,
                havuz_basliklari=havuz_basliklari,
            )
            if not uygun:
                continue
            if sanatci_sart_toklar:
                aday_bilgi = parca_bilgisi_cikar(aday)
                aday_toklar = _fonetik_kelimeler(f"{aday_bilgi.sanatci} {aday_bilgi.baslik}")
                if not any(_token_eslesir_mi(t, aday_toklar) for t in sanatci_sart_toklar):
                    continue
            havuz_idleri.update(kimlikler)
            havuz_basliklari.add(anahtar)
            adaylar.append(aday)

    # Tier 1: Çapa parçaya bağlı YouTube Music Radio Mix (RDAMVM -> RD).
    tohum_idler: list[str] = []
    capa_vid = _parca_yt_id(capa_parca) if capa_parca is not None else None
    son_vid = _parca_yt_id(son_parca)
    if capa_vid:
        tohum_idler.append(capa_vid)
    if son_vid and son_vid not in tohum_idler:
        tohum_idler.append(son_vid)

    for vid in tohum_idler:
        mix_parcalar = await _yt_radyo_mix_yukle(vid)
        if mix_parcalar:
            _adaylari_ekle(mix_parcalar)
        if len(adaylar) >= 6:
            break

    # Tier 2: Deezer Sanatçı Radyosu + ilgili sanatçılar grafiği (keşif çeşitliliği / yedek).
    tekrar_egilimi = (
        len(son_sanatcilar) >= 2
        and len(_son_sanatci_anahtarlari(son_sanatcilar, limit=2)) == 1
    )
    deezer_dene = (
        (len(adaylar) < 4)
        or (tekrar_egilimi and random.random() < 0.45)
        or (bool(son_sanatcilar) and random.random() < 0.25)
    )
    if deezer_dene:
        deezer_secim = await _deezer_radyodan_sec(
            capa_bilgi,
            yasak_idler=yasak_idler,
            yasak_basliklar=yasak_basliklar,
            son_sanatci_normlar=son_sanatci_normlar,
        )
        if deezer_secim is not None:
            return deezer_secim

    if adaylar:
        return _adaylar_icinden_sec(adaylar, son_sanatci_normlar)

    # Tier 3: Yalnızca sıkı sanatçı-içi yedek arama (asla '* mix' metin sorgusu yok).
    temiz_sanatci = _sanatci_temizle(capa_bilgi.sanatci) or _sanatci_temizle(son_bilgi.sanatci)
    sanatci_toklar = _fonetik_kelimeler(temiz_sanatci)
    if temiz_sanatci and sanatci_toklar:
        for kaynak in ("ytmsearch", "spsearch", "ytsearch"):
            sonuc = await parca_ara(
                temiz_sanatci,
                kaynaklar=(kaynak,),
                zaman_asimi=ONERI_ARAMA_ZAMAN_ASIMI_SN,
            )
            if not sonuc:
                continue
            parcalar = list(sonuc.tracks) if isinstance(sonuc, wavelink.Playlist) else list(sonuc)
            _adaylari_ekle(parcalar, sanatci_sart_toklar=sanatci_toklar)
            if len(adaylar) >= 6:
                break

    if adaylar:
        return _adaylar_icinden_sec(adaylar, son_sanatci_normlar)
    return None


def _adaylar_icinden_sec(
    adaylar: Sequence[wavelink.Playable],
    son_sanatci_normlar: set[str],
) -> wavelink.Playable | None:
    havuz = list(adaylar[: min(ONERI_HAVUZ_BOYUTU, len(adaylar))])
    return _agirlikli_havuz_sec(havuz, son_sanatci_normlar)


class OtomatikTamamlamaOnbellek:
    def __init__(
        self,
        *,
        ttl_sn: float = 180.0,
        azami_kayit: int = 256,
        debounce_sn: float = 0.15,
        on_hazirla_cb: Callable[[str], None] | None = None,
        on_hazirla_soguma_sn: float = 3.0,
    ) -> None:
        self._ttl_sn = ttl_sn
        self._azami_kayit = azami_kayit
        self._debounce_sn = debounce_sn
        self._on_hazirla_cb = on_hazirla_cb
        self._on_hazirla_soguma_sn = max(0.0, float(on_hazirla_soguma_sn))
        self._onbellek: OrderedDict[str, tuple[float, list[app_commands.Choice[str]]]] = OrderedDict()
        self._son_istek: dict[int, float] = {}
        self._son_on_hazirla: dict[int, float] = {}

    def _temizle(self) -> None:
        simdi = time.monotonic()
        silinecek = [k for k, (ts, _) in self._onbellek.items() if simdi - ts > self._ttl_sn]
        for anahtar in silinecek:
            self._onbellek.pop(anahtar, None)
        while len(self._onbellek) > self._azami_kayit:
            self._onbellek.popitem(last=False)
        eski_kullanicilar = [uid for uid, ts in self._son_istek.items() if simdi - ts > 60.0]
        for uid in eski_kullanicilar:
            self._son_istek.pop(uid, None)
        on_hazirla_esik = max(60.0, self._on_hazirla_soguma_sn * 4.0)
        eski_hazirla = [
            uid for uid, ts in self._son_on_hazirla.items() if simdi - ts > on_hazirla_esik
        ]
        for uid in eski_hazirla:
            self._son_on_hazirla.pop(uid, None)

    def _on_hazirla_tetikle(
        self,
        kullanici_id: int,
        temiz: str,
        secenekler: Sequence[app_commands.Choice[str]],
    ) -> None:
        if self._on_hazirla_cb is None or len(temiz) < 4 or not secenekler:
            return
        yt_vid = _youtube_video_id_cikar(secenekler[0].value)
        if not yt_vid:
            return
        simdi = time.monotonic()
        onceki = self._son_on_hazirla.get(kullanici_id)
        if onceki is not None and (simdi - onceki) < self._on_hazirla_soguma_sn:
            return
        self._son_on_hazirla[kullanici_id] = simdi
        try:
            self._on_hazirla_cb(yt_vid)
        except Exception as hata:  # noqa: BLE001
            logger.debug("Otomatik tamamlama ön hazırlama geri çağrısı hatası (%s): %s", yt_vid, hata)

    async def secenekleri_getir(
        self, kullanici_id: int, sorgu: str
    ) -> list[app_commands.Choice[str]]:
        temiz = sorgu.strip()
        if len(temiz) < 2 or url_mi(temiz):
            return []

        anahtar = temiz.lower()
        simdi = time.monotonic()
        self._temizle()

        if anahtar in self._onbellek:
            ts, secenekler = self._onbellek[anahtar]
            if simdi - ts <= self._ttl_sn:
                self._onbellek.move_to_end(anahtar)
                self._on_hazirla_tetikle(kullanici_id, temiz, secenekler)
                return secenekler

        self._son_istek[kullanici_id] = simdi
        await asyncio.sleep(self._debounce_sn)
        if self._son_istek.get(kullanici_id, 0.0) > simdi:
            return []

        if not wavelink.Pool.nodes:
            return []

        bitis_siniri = simdi + OTOMATIK_TAMAMLAMA_TOPLAM_SURE_SN
        sonuc: wavelink.Search = []

        kalan_ytm = bitis_siniri - time.monotonic()
        if kalan_ytm >= 0.1:
            ytm_butce = min(OTOMATIK_TAMAMLAMA_YTM_SURE_SN, kalan_ytm)
            try:
                sonuc = await asyncio.wait_for(
                    parca_ara(temiz, kaynaklar=("ytmsearch",), zaman_asimi=ytm_butce),
                    timeout=ytm_butce,
                )
            except TimeoutError:
                sonuc = []

        if not sonuc:
            kalan_yt = bitis_siniri - time.monotonic()
            if kalan_yt >= 0.15:
                try:
                    sonuc = await asyncio.wait_for(
                        parca_ara(temiz, kaynaklar=("ytsearch",), zaman_asimi=kalan_yt),
                        timeout=kalan_yt,
                    )
                except TimeoutError:
                    sonuc = []

        if not sonuc:
            return []

        parcalar = sonuc.tracks if isinstance(sonuc, wavelink.Playlist) else list(sonuc)
        sirali_parcalar = _adaylari_sirala(parcalar, temiz)
        secenekler: list[app_commands.Choice[str]] = []
        gorulen: set[str] = set()
        for parca in sirali_parcalar[:8]:
            bilgi = parca_bilgisi_cikar(parca)
            yt_vid = _youtube_video_id_cikar(bilgi.asil_id) or _youtube_video_id_cikar(bilgi.url)
            if yt_vid:
                deger = f"https://www.youtube.com/watch?v={yt_vid}"
            elif bilgi.url and len(bilgi.url) <= 100:
                deger = bilgi.url
            else:
                deger = (bilgi.baslik or parca.title or "")[:100]
            if not deger or len(deger) > 100 or deger in gorulen:
                continue
            gorulen.add(deger)
            sure = zaman_damgasi_bicimle(
                bilgi.sure_ms, milisaniye=True, canli=bilgi.canli_mi
            )
            yazar = f" - {bilgi.sanatci}" if bilgi.sanatci else ""
            etiket = f"{bilgi.baslik}{yazar} ({sure})"
            if len(etiket) > 100:
                etiket = f"{etiket[:96]}..."
            secenekler.append(app_commands.Choice(name=etiket, value=deger))

        self._onbellek[anahtar] = (time.monotonic(), secenekler)
        self._temizle()
        self._on_hazirla_tetikle(kullanici_id, temiz, secenekler)
        return secenekler
