"""
MezarBot v2 — Çerezsiz ve API Anahtarsız Şarkı Sözleri Çözümleyici (LRCLIB).

- `https://lrclib.net/api/search` üzerinden düz (`plainLyrics`) veya zaman etiketli
  (`syncedLyrics`) sözleri getirir ve LRC zaman damgalarını temizler.
- Bellek içi LRU önbelleği (`OrderedDict`, 64 kayıt) ile tekrar aramalarda sıfır gecikme.
- Döngü riskini önlemek için yalnızca yaprak yardımcılar (`_TOPIC_RE`, `_ana_baslik`) kullanılır.
"""
from __future__ import annotations

import json
import logging
import re
from collections import OrderedDict

import aiohttp

from cogs.muzik.arama import _TOPIC_RE, _ana_baslik

logger = logging.getLogger("MezarBot.Muzik.Sozler")

LRCLIB_API = "https://lrclib.net/api/search"
SOZ_ZAMAN_ASIMI_SN = 4.5
SOZ_AZAMI_KARAKTER = 3400
SOZ_ONBELLEK_BOYUT = 64
SOZ_MAKS_YANIT_BAYT = 1_048_576

_ZAMAN_ETIKETI_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]\s*")
_BILINMEYEN_SANATCILAR = frozenset(
    {"", "unknown artist", "bilinmeyen sanatci", "bilinmeyen sanatçı", "various artists"}
)
_ONBELLEK: OrderedDict[tuple[str, str], tuple[str, str, str] | None] = OrderedDict()


def _lrc_temizle(metin: str) -> str:
    """Senkronize LRC zaman damgalarını temizleyip okunabilir satırlar üretir."""
    satirlar: list[str] = []
    for ham in (metin or "").splitlines():
        temiz = _ZAMAN_ETIKETI_RE.sub("", ham).strip()
        satirlar.append(temiz)
    # Ardışık 2+ boş satırı teke indir
    cikti: list[str] = []
    onceki_bos = True
    for satir in satirlar:
        if not satir:
            if not onceki_bos:
                cikti.append("")
            onceki_bos = True
        else:
            cikti.append(satir)
            onceki_bos = False
    while cikti and not cikti[-1]:
        cikti.pop()
    return "\n".join(cikti).strip()


def _soz_kirp(metin: str, sinir: int = SOZ_AZAMI_KARAKTER) -> str:
    temiz = (metin or "").strip()
    if len(temiz) <= sinir:
        return temiz
    kesme = temiz.rfind("\n", 0, sinir - 2)
    if kesme < int(sinir * 0.6):
        kesme = sinir - 2
    return temiz[:kesme].rstrip() + "\n…"


def _aday_puanla(
    kayit: dict[str, object],
    hedef_baslik: str,
    hedef_sanatci: str,
    hedef_sure_sn: float,
) -> tuple[float, str]:
    duz = str(kayit.get("plainLyrics") or "").strip()
    senk = str(kayit.get("syncedLyrics") or "").strip()
    icerik = duz if duz else (_lrc_temizle(senk) if senk else "")
    if not icerik:
        return (-1.0, "")

    puan = 0.0
    if bool(kayit.get("instrumental")):
        puan -= 50.0
    if duz:
        puan += 5.0

    k_baslik = str(kayit.get("trackName") or "").strip().lower()
    k_sanatci = str(kayit.get("artistName") or "").strip().lower()
    h_baslik = hedef_baslik.lower()
    h_sanatci = hedef_sanatci.lower()

    if k_baslik == h_baslik:
        puan += 40.0
    elif h_baslik and (h_baslik in k_baslik or k_baslik in h_baslik):
        puan += 20.0

    if h_sanatci:
        if k_sanatci == h_sanatci:
            puan += 30.0
        elif h_sanatci in k_sanatci or k_sanatci in h_sanatci:
            puan += 15.0

    if hedef_sure_sn > 0:
        try:
            k_sure = float(kayit.get("duration") or 0.0)
        except (TypeError, ValueError):
            k_sure = 0.0
        if k_sure > 0:
            fark = abs(k_sure - hedef_sure_sn)
            if fark <= 5.0:
                puan += 25.0
            elif fark <= 15.0:
                puan += 15.0
            elif fark > 45.0:
                puan -= 15.0

    return (puan, icerik)


def _en_iyi_kayit_sec(
    veriler: object,
    hedef_baslik: str,
    hedef_sanatci: str,
    sure_ms: int,
) -> tuple[str, str, str] | None:
    if not isinstance(veriler, list) or not veriler:
        return None
    hedef_sure_sn = (sure_ms / 1000.0) if sure_ms > 0 else 0.0
    en_iyi_puan = 0.0
    en_iyi: tuple[str, str, str] | None = None
    for oge in veriler:
        if not isinstance(oge, dict):
            continue
        puan, icerik = _aday_puanla(oge, hedef_baslik, hedef_sanatci, hedef_sure_sn)
        if puan > en_iyi_puan and icerik:
            en_iyi_puan = puan
            en_iyi = (
                str(oge.get("trackName") or hedef_baslik).strip(),
                str(oge.get("artistName") or hedef_sanatci).strip(),
                _soz_kirp(icerik),
            )
    return en_iyi


def _onbellek_temizle() -> None:
    _ONBELLEK.clear()


async def sozleri_getir(
    baslik: str,
    sanatci: str = "",
    sure_ms: int = 0,
) -> tuple[str, str, str] | None:
    """LRCLIB üzerinden şarkı sözlerini getirir; (baslik, sanatci, sozler) veya None döner."""
    temiz_baslik = _ana_baslik(baslik) or (baslik or "").strip()
    if not temiz_baslik:
        return None
    temiz_sanatci = _TOPIC_RE.sub("", sanatci or "").strip()
    if temiz_sanatci.lower() in _BILINMEYEN_SANATCILAR:
        temiz_sanatci = ""

    anahtar = (temiz_baslik.lower(), temiz_sanatci.lower())
    if anahtar in _ONBELLEK:
        _ONBELLEK.move_to_end(anahtar)
        return _ONBELLEK[anahtar]

    aramalar: list[dict[str, str]] = []
    if temiz_sanatci:
        aramalar.append({"track_name": temiz_baslik, "artist_name": temiz_sanatci})
        aramalar.append({"q": f"{temiz_sanatci} {temiz_baslik}"})
    aramalar.append({"q": temiz_baslik})

    sonuc: tuple[str, str, str] | None = None
    timeout = aiohttp.ClientTimeout(total=SOZ_ZAMAN_ASIMI_SN)
    headers = {"User-Agent": "MezarBot/2.0 (+https://kutayonur.dev/mezarbot)"}
    try:
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            for params in aramalar:
                try:
                    async with session.get(LRCLIB_API, params=params) as resp:
                        if resp.status != 200:
                            continue
                        ham = await resp.content.read(SOZ_MAKS_YANIT_BAYT + 1)
                        if len(ham) > SOZ_MAKS_YANIT_BAYT:
                            continue
                        veri = json.loads(ham.decode("utf-8", "replace"))
                except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                    continue
                secilen = _en_iyi_kayit_sec(veri, temiz_baslik, temiz_sanatci, sure_ms)
                if secilen is not None:
                    sonuc = secilen
                    break
    except (aiohttp.ClientError, TimeoutError, OSError) as hata:
        logger.debug("LRCLIB şarkı sözleri alınamadı (%s): %s", temiz_baslik[:60], hata)
        return None

    _ONBELLEK[anahtar] = sonuc
    _ONBELLEK.move_to_end(anahtar)
    while len(_ONBELLEK) > SOZ_ONBELLEK_BOYUT:
        _ONBELLEK.popitem(last=False)
    return sonuc
