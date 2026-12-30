"""
MezarBot v2 — Çerezsiz / Anahtarsız Deezer REST İstemcisi (https://api.deezer.com).

- Tekil parça, albüm ve çalma listesi bağlantılarını (kısa deezer.page.link dahil)
  ISRC, kesin süre, sanatçı ID ve yüksek çözünürlüklü kapakla çözer.
- Yönlendirme (redirect) hedeflerinde yalnızca deezer.com alan adlarına izin verir (SSRF koruması).
- Sanatçı radyo grafiği (/artist/{id}/radio) ve ilgili sanatçıların en popüler parçalarıyla
  (/related + /top) 30 dk TTL'li LRU önbellekli benzer şarkı havuzu sağlar.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlparse

import aiohttp

logger = logging.getLogger("MezarBot.Muzik.Deezer")

DEEZER_API_KOK = "https://api.deezer.com"
DEEZER_ZAMAN_ASIMI_SN: float = 4.5
DEEZER_KISA_ZAMAN_ASIMI_SN: float = 4.0
DEEZER_RADYO_TTL_SN: float = 30 * 60.0
DEEZER_RADYO_MAKS_KAYIT: int = 128

_DEEZER_HOSTLAR: frozenset[str] = frozenset(
    {"deezer.com", "www.deezer.com", "m.deezer.com"}
)
_DEEZER_KISA_HOSTLAR: frozenset[str] = frozenset(
    {"deezer.page.link", "link.deezer.com"}
)
_DEEZER_YOL_RE = re.compile(
    r"^/(?:[a-z]{2}/)?(track|album|playlist)/(\d+)(?:/|$)",
    re.IGNORECASE,
)

_session: aiohttp.ClientSession | None = None
_radyo_onbellek: OrderedDict[int, tuple[float, list[DeezerParca]]] = OrderedDict()


@dataclass(slots=True, frozen=True)
class DeezerParca:
    id: int
    baslik: str
    sanatci: str
    sanatci_id: int
    sure_ms: int
    isrc: str
    url: str
    kapak_url: str


def _host_deezer_mi(host: str) -> bool:
    h = (host or "").strip().lower().rstrip(".")
    return h == "deezer.com" or h.endswith(".deezer.com")


def deezer_url_mi(url: str) -> bool:
    """Verilen metnin desteklenen bir Deezer bağlantısı olup olmadığını döndürür."""
    temiz = (url or "").strip()
    if not temiz or " " in temiz:
        return False
    try:
        ayrik = urlparse(temiz)
    except ValueError:
        return False
    if ayrik.scheme not in ("http", "https"):
        return False
    host = (ayrik.hostname or "").lower().rstrip(".")
    return host in _DEEZER_HOSTLAR or host in _DEEZER_KISA_HOSTLAR


def _kisa_deezer_url_mi(url: str) -> bool:
    try:
        ayrik = urlparse((url or "").strip())
    except ValueError:
        return False
    if ayrik.scheme not in ("http", "https"):
        return False
    return (ayrik.hostname or "").lower().rstrip(".") in _DEEZER_KISA_HOSTLAR


def deezer_url_coz(url: str) -> tuple[str, str] | None:
    """Standart Deezer URL'sinden (tur, nesne_id) çiftini çıkarır."""
    temiz = (url or "").strip()
    if not temiz or " " in temiz:
        return None
    try:
        ayrik = urlparse(temiz)
    except ValueError:
        return None
    if ayrik.scheme not in ("http", "https"):
        return None
    host = (ayrik.hostname or "").lower().rstrip(".")
    if host not in _DEEZER_HOSTLAR:
        return None
    eslesme = _DEEZER_YOL_RE.match(ayrik.path or "")
    if not eslesme:
        return None
    return eslesme.group(1).lower(), eslesme.group(2)


def _oturum_getir() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        zaman = aiohttp.ClientTimeout(total=DEEZER_ZAMAN_ASIMI_SN)
        _session = aiohttp.ClientSession(
            timeout=zaman,
            headers={"User-Agent": "MezarBot/2.0 (Deezer Public REST)"},
        )
    return _session


async def deezer_oturumu_kapat() -> None:
    """Paylaşılan aiohttp oturumunu güvenli biçimde kapatır."""
    global _session
    if _session is not None:
        if not _session.closed:
            await _session.close()
        _session = None


async def _json_getir(yol: str) -> dict[str, object] | None:
    oturum = _oturum_getir()
    url = f"{DEEZER_API_KOK}{yol}"
    try:
        async with oturum.get(url) as yanit:
            if yanit.status != 200:
                logger.debug("Deezer API HTTP %s: %s", yanit.status, yol)
                return None
            veri = await yanit.json(content_type=None)
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError) as hata:
        logger.debug("Deezer API hatası (%s): %s", yol, hata)
        return None
    if not isinstance(veri, dict) or veri.get("error"):
        return None
    return veri


def _kapak_sec(nesne: object) -> str:
    if not isinstance(nesne, dict):
        return ""
    for anahtar in ("cover_xl", "cover_big", "cover_medium", "picture_xl", "picture_big"):
        deger = str(nesne.get(anahtar) or "").strip()
        if deger.startswith(("https://", "http://")):
            return deger
    return ""


def _parca_coz(veri: object, *, yedek_kapak: str = "") -> DeezerParca | None:
    if not isinstance(veri, dict):
        return None
    ham_id = veri.get("id")
    if isinstance(ham_id, bool) or not isinstance(ham_id, int) or ham_id <= 0:
        return None
    baslik = str(veri.get("title") or veri.get("title_short") or "").strip()
    if not baslik:
        return None
    sanatci_dict = veri.get("artist") if isinstance(veri.get("artist"), dict) else {}
    sanatci = str(sanatci_dict.get("name") or "").strip()
    ham_sid = sanatci_dict.get("id")
    sanatci_id = ham_sid if isinstance(ham_sid, int) and not isinstance(ham_sid, bool) and ham_sid > 0 else 0
    ham_sure = veri.get("duration")
    sure_sn = ham_sure if isinstance(ham_sure, (int, float)) and not isinstance(ham_sure, bool) else 0
    sure_ms = max(0, int(sure_sn * 1000))
    isrc = str(veri.get("isrc") or "").strip().upper()
    kapak_url = _kapak_sec(veri.get("album")) or yedek_kapak
    url = f"https://www.deezer.com/track/{ham_id}"
    return DeezerParca(
        id=ham_id,
        baslik=baslik,
        sanatci=sanatci,
        sanatci_id=sanatci_id,
        sure_ms=sure_ms,
        isrc=isrc,
        url=url,
        kapak_url=kapak_url,
    )


async def deezer_kisa_link_coz(url: str) -> str | None:
    """
    `deezer.page.link` veya `link.deezer.com` kısa bağlantısını güvenli biçimde çözer.
    Yönlendirme sonucu deezer.com alan adı dışına çıkarsa SSRF koruması gereği None döner.
    """
    temiz = (url or "").strip()
    if not _kisa_deezer_url_mi(temiz):
        return None
    oturum = _oturum_getir()
    zaman = aiohttp.ClientTimeout(total=DEEZER_KISA_ZAMAN_ASIMI_SN)
    hedef = temiz
    try:
        for _ in range(5):
            async with oturum.get(hedef, allow_redirects=False, timeout=zaman) as yanit:
                konum = yanit.headers.get("Location")
                if yanit.status in (301, 302, 303, 307, 308) and konum:
                    sonraki = urljoin(str(yanit.url), konum)
                    ayrik = urlparse(sonraki)
                    if ayrik.scheme not in ("http", "https"):
                        return None
                    host = (ayrik.hostname or "").lower().rstrip(".")
                    if not (_host_deezer_mi(host) or host in _DEEZER_KISA_HOSTLAR):
                        logger.warning("Deezer kısa bağlantı dış alan adına yönlendirildi: %s", host)
                        return None
                    hedef = sonraki
                    if deezer_url_coz(hedef) is not None:
                        return hedef
                    continue
                if deezer_url_coz(str(yanit.url)) is not None:
                    return str(yanit.url)
                return None
    except (aiohttp.ClientError, TimeoutError, ValueError, OSError) as hata:
        logger.debug("Deezer kısa bağlantı çözülemedi (%s): %s", temiz[:80], hata)
        return None
    return hedef if deezer_url_coz(hedef) is not None else None


async def deezer_link_yukle(
    url: str, *, limit: int = 50
) -> tuple[str, str, list[DeezerParca]] | None:
    """
    Deezer parça, albüm veya çalma listesi bağlantısını yükler.
    Dönüş: (tur, ad, parcalar) veya başarısızlıkta None.
    """
    hedef = (url or "").strip()
    if not deezer_url_mi(hedef):
        return None
    if _kisa_deezer_url_mi(hedef):
        cozulen = await deezer_kisa_link_coz(hedef)
        if not cozulen:
            return None
        hedef = cozulen

    cozum = deezer_url_coz(hedef)
    if cozum is None:
        return None
    tur, nesne_id = cozum
    sinir = max(1, min(100, int(limit)))

    if tur == "track":
        veri = await _json_getir(f"/track/{nesne_id}")
        if not veri:
            return None
        parca = _parca_coz(veri)
        if parca is None:
            return None
        return ("track", parca.baslik, [parca])

    if tur == "album":
        veri = await _json_getir(f"/album/{nesne_id}")
        if not veri:
            return None
        ad = str(veri.get("title") or "Deezer Album").strip()
        album_kapak = _kapak_sec(veri)
        tracks_obj = veri.get("tracks")
        ham_liste = tracks_obj.get("data") if isinstance(tracks_obj, dict) else None
        if not isinstance(ham_liste, list):
            return None
        parcalar: list[DeezerParca] = []
        for oge in ham_liste[:sinir]:
            p = _parca_coz(oge, yedek_kapak=album_kapak)
            if p is not None:
                parcalar.append(p)
        return ("album", ad, parcalar) if parcalar else None

    if tur == "playlist":
        veri = await _json_getir(f"/playlist/{nesne_id}")
        if not veri:
            return None
        ad = str(veri.get("title") or "Deezer Playlist").strip()
        tracks_obj = veri.get("tracks")
        ham_liste = tracks_obj.get("data") if isinstance(tracks_obj, dict) else None
        if not isinstance(ham_liste, list):
            return None
        parcalar = []
        for oge in ham_liste[:sinir]:
            p = _parca_coz(oge)
            if p is not None:
                parcalar.append(p)
        return ("playlist", ad, parcalar) if parcalar else None

    return None


async def deezer_parca_ara(sorgu: str, *, limit: int = 8) -> list[DeezerParca]:
    """Deezer açık kataloğunda parça arar."""
    temiz = (sorgu or "").strip()
    if not temiz:
        return []
    sinir = max(1, min(25, int(limit)))
    veri = await _json_getir(f"/search/track?limit={sinir}&q={quote(temiz)}")
    if not veri:
        return []
    ham_liste = veri.get("data")
    if not isinstance(ham_liste, list):
        return []
    sonuc: list[DeezerParca] = []
    for oge in ham_liste:
        parca = _parca_coz(oge)
        if parca is not None:
            sonuc.append(parca)
    return sonuc


def _radyo_onbellek_temizle() -> None:
    simdi = time.monotonic()
    silinecek = [
        sid for sid, (ts, _) in _radyo_onbellek.items() if simdi - ts > DEEZER_RADYO_TTL_SN
    ]
    for sid in silinecek:
        _radyo_onbellek.pop(sid, None)
    while len(_radyo_onbellek) > DEEZER_RADYO_MAKS_KAYIT:
        _radyo_onbellek.popitem(last=False)


async def deezer_radyo_getir(sanatci_id: int, *, limit: int = 25) -> list[DeezerParca]:
    """
    Sanatçının Deezer radyo grafiğini (/artist/{id}/radio) getirir.
    10'dan az sonuç dönerse ilgili sanatçıların (/related -> /top) en popüler parçalarıyla tamamlar.
    """
    if isinstance(sanatci_id, bool) or not isinstance(sanatci_id, int) or sanatci_id <= 0:
        return []
    _radyo_onbellek_temizle()
    simdi = time.monotonic()
    mevcut = _radyo_onbellek.get(sanatci_id)
    if mevcut is not None and simdi - mevcut[0] <= DEEZER_RADYO_TTL_SN:
        _radyo_onbellek.move_to_end(sanatci_id)
        return list(mevcut[1][:limit])

    sinir = max(1, min(50, int(limit)))
    gorulen: set[int] = set()
    parcalar: list[DeezerParca] = []

    def _ekle(ham_liste: object) -> None:
        if not isinstance(ham_liste, list):
            return
        for oge in ham_liste:
            p = _parca_coz(oge)
            if p is None or p.id in gorulen:
                continue
            gorulen.add(p.id)
            parcalar.append(p)

    radyo_veri = await _json_getir(f"/artist/{sanatci_id}/radio?limit={sinir}")
    if radyo_veri:
        _ekle(radyo_veri.get("data"))

    if len(parcalar) < 10:
        ilgili_veri = await _json_getir(f"/artist/{sanatci_id}/related?limit=5")
        ilgili_sanatcilar = (
            ilgili_veri.get("data") if isinstance(ilgili_veri, dict) else None
        )
        if isinstance(ilgili_sanatcilar, list):
            ust_gorevler: list[asyncio.Task[dict[str, object] | None]] = []
            for s_oge in ilgili_sanatcilar[:5]:
                if not isinstance(s_oge, dict):
                    continue
                ilgili_id = s_oge.get("id")
                if isinstance(ilgili_id, int) and not isinstance(ilgili_id, bool) and ilgili_id > 0:
                    ust_gorevler.append(
                        asyncio.create_task(_json_getir(f"/artist/{ilgili_id}/top?limit=3"))
                    )
            if ust_gorevler:
                yanitlar = await asyncio.gather(*ust_gorevler, return_exceptions=True)
                for y in yanitlar:
                    if isinstance(y, dict):
                        _ekle(y.get("data"))

    if parcalar:
        _radyo_onbellek[sanatci_id] = (time.monotonic(), parcalar)
        _radyo_onbellek_temizle()

    return list(parcalar[:sinir])
