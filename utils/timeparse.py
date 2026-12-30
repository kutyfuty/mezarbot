"""
Türkçe ve İngilizce süre çözücü & biçimleyici.

Desteklenen birimler:
- Türkçe: 30sn, 10dk, 2sa, 7g, 1h (veya 1hf / 1hafta)
- İngilizce: 30s, 10m, 2h, 7d, 1w
- Bileşik ifadeler: "1sa 30dk", "2g 4sa", "1h30m", "1w 2d"

Not: Tek harfli "h" birimi, bağlamda başka belirleyici birim yoksa etkin dile göre
çözülür ('tr' -> hafta / 7 gün, 'en' -> hour / 1 saat). Açık birimler ('hf', 'hafta',
'w', 'sa', 'saat', 'hr') her dilde kesin anlamını korur.
"""
from __future__ import annotations

import re

from dil import aktif_dil

_PARCA_DESEN = re.compile(
    r"^\s*(?:(\d+)\s*([a-zA-ZçğıöşüÇĞİÖŞÜ]+)\s*)+$"
)
_BIRIM_DESEN = re.compile(r"(\d+)\s*([a-zA-ZçğıöşüÇĞİÖŞÜ]+)")

_KESIN_CARPANLAR: dict[str, int] = {
    # Saniye
    "sn": 1,
    "saniye": 1,
    "s": 1,
    "sec": 1,
    "secs": 1,
    "second": 1,
    "seconds": 1,
    # Dakika
    "dk": 60,
    "dak": 60,
    "dakika": 60,
    "m": 60,
    "min": 60,
    "mins": 60,
    "minute": 60,
    "minutes": 60,
    # Saat
    "sa": 3600,
    "saat": 3600,
    "hr": 3600,
    "hrs": 3600,
    "hour": 3600,
    "hours": 3600,
    # Gün
    "g": 86400,
    "gun": 86400,
    "gün": 86400,
    "d": 86400,
    "day": 86400,
    "days": 86400,
    # Hafta
    "hf": 604800,
    "hafta": 604800,
    "w": 604800,
    "wk": 604800,
    "wks": 604800,
    "week": 604800,
    "weeks": 604800,
}

_TR_IPUCU = frozenset({"sn", "saniye", "dk", "dak", "dakika", "sa", "saat", "g", "gun", "gün", "hf", "hafta"})
_EN_IPUCU = frozenset({"s", "sec", "secs", "second", "seconds", "m", "min", "mins", "minute", "minutes", "hr", "hrs", "hour", "hours", "d", "day", "days", "w", "wk", "wks", "week", "weeks"})


def sure_coz(metin: str, *, dil: str | None = None, azami_sn: int | None = None) -> int | None:
    """Süre metnini toplam saniyeye çevirir. Geçersizse None döner."""
    if not isinstance(metin, str):
        return None
    temiz = metin.strip().lower()
    if not temiz or not _PARCA_DESEN.match(temiz):
        return None

    parcalar = _BIRIM_DESEN.findall(temiz)
    if not parcalar:
        return None

    birimler = {birim for _, birim in parcalar}
    etkin_dil = (dil or aktif_dil()).lower()
    if birimler & _EN_IPUCU and not (birimler & _TR_IPUCU):
        h_carpan = 3600
    elif birimler & _TR_IPUCU and not (birimler & _EN_IPUCU):
        h_carpan = 604800
    else:
        h_carpan = 3600 if etkin_dil == "en" else 604800

    toplam = 0
    for sayi_str, birim in parcalar:
        carpan = h_carpan if birim == "h" else _KESIN_CARPANLAR.get(birim)
        if carpan is None:
            return None
        deger = int(sayi_str)
        if deger <= 0:
            return None
        toplam += deger * carpan

    if toplam <= 0:
        return None
    if azami_sn is not None and toplam > azami_sn:
        return None
    return toplam


def sure_bicimle(saniye: float, *, dil: str | None = None) -> str:
    """Saniye cinsinden süreyi okunaklı TR veya EN metne çevirir."""
    toplam = max(0, int(saniye))
    etkin = (dil or aktif_dil()).lower()
    en = etkin == "en"

    if toplam == 0:
        return "0s" if en else "0 sn"

    birimler = (
        (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60), ("s", 1))
        if en
        else (("hafta", 604800), ("gün", 86400), ("saat", 3600), ("dk", 60), ("sn", 1))
    )

    parcalar: list[str] = []
    kalan = toplam
    for etiket, katsayi in birimler:
        if kalan >= katsayi:
            adet, kalan = divmod(kalan, katsayi)
            parcalar.append(f"{adet}{etiket}" if en else f"{adet} {etiket}")
        if len(parcalar) == 2:
            break
    return " ".join(parcalar)


def zaman_damgasi_bicimle(
    sure: float | None, *, milisaniye: bool = False, canli: bool = False, dil: str | None = None
) -> str:
    """Müzik parça süresini MM:SS veya HH:MM:SS biçimine çevirir."""
    etkin = (dil or aktif_dil()).lower()
    if canli:
        return "LIVE" if etkin == "en" else "CANLI"
    if sure is None or sure < 0:
        return "0:00"
    sn = int(sure // 1000) if milisaniye else int(sure)
    saat, kalan = divmod(sn, 3600)
    dakika, saniye = divmod(kalan, 60)
    if saat > 0:
        return f"{saat}:{dakika:02d}:{saniye:02d}"
    return f"{dakika}:{saniye:02d}"
