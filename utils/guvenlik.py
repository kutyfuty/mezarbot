"""
MezarBot v2 — Merkezi güvenlik yardımcıları (yaprak modül, sıfır iç bağımlılık).

- Rol hiyerarşisi ve tehlikeli izin denetimi (yetki yükseltme engeli).
- Loglar için hassas token/anahtar maskeleme.
- Alt süreç (`yt-dlp`, `ffmpeg`) ortam değişkeni beyaz listesi.
- XML DTD/ENTITY ve boyut denetimi.
"""
from __future__ import annotations

import os
import re

TEHLIKELI_ROL_IZINLERI: tuple[str, ...] = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "moderate_members",
)

ALT_SUREC_ENV_BEYAZ_LISTE: tuple[str, ...] = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TMPDIR",
    "TMP",
    "TEMP",
    "XDG_CACHE_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "CURL_CA_BUNDLE",
    "SYSTEMROOT",
    "WINDIR",
    "USERPROFILE",
    "PYTHONPATH",
)

_DISCORD_TOKEN_RE = re.compile(
    r"[MN][A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{20,}"
)
_API_KEY_RE = re.compile(r"(?:gsk_|sk-|r8_)[A-Za-z0-9_-]{16,}")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{12,}", re.IGNORECASE)
_QUERY_TOKEN_RE = re.compile(r"([?&]t=)[A-Za-z0-9_-]+")
_XML_YASAK_RE = re.compile(r"<!\s*(?:doctype|entity)\b", re.IGNORECASE)


def tehlikeli_rol_izni_var_mi(rol: object) -> bool:
    """Rolün tehlikeli/yönetici düzeyinde bir izne sahip olup olmadığını kontrol eder."""
    izinler = getattr(rol, "permissions", None)
    if izinler is None:
        return False
    return any(bool(getattr(izinler, ad, False)) for ad in TEHLIKELI_ROL_IZINLERI)


def rol_atanabilir_mi(
    guild: object,
    duzenleyen: object | None,
    rol: object,
    *,
    tehlikeli_izin_engelle: bool = True,
) -> bool:
    """
    Rolün bot tarafından güvenle atanıp atanamayacağını denetler:
    - `@everyone` ve yönetilen (bot/entegre) roller reddedilir.
    - İstenirse tehlikeli/yönetici izinli roller reddedilir.
    - Botun ve (sunucu sahibi olmayan) düzenleyen yetkilinin en üst rolünün altındaki rollere izin verilir.
    """
    if rol is None:
        return False
    is_default = getattr(rol, "is_default", None)
    if callable(is_default) and is_default():
        return False
    if bool(getattr(rol, "managed", False)):
        return False
    if tehlikeli_izin_engelle and tehlikeli_rol_izni_var_mi(rol):
        return False

    bot_uye = getattr(guild, "me", None)
    bot_ust_rol = getattr(bot_uye, "top_role", None) if bot_uye is not None else None
    if bot_ust_rol is not None:
        try:
            if not (rol < bot_ust_rol):  # type: ignore[operator]
                return False
        except TypeError:
            return False

    if duzenleyen is not None:
        owner_id = getattr(guild, "owner_id", None)
        duzenleyen_id = getattr(duzenleyen, "id", None)
        if owner_id is None or duzenleyen_id != owner_id:
            uye_ust_rol = getattr(duzenleyen, "top_role", None)
            if uye_ust_rol is not None:
                try:
                    if not (rol < uye_ust_rol):  # type: ignore[operator]
                        return False
                except TypeError:
                    return False

    return True


def hassas_metin_maskele(metin_str: object) -> str:
    """Hata/log metinlerindeki token, API anahtarı ve akış anahtarlarını maskeler."""
    sonuc = str(metin_str or "")
    if not sonuc:
        return ""
    sonuc = _DISCORD_TOKEN_RE.sub("<REDACTED>", sonuc)
    sonuc = _API_KEY_RE.sub("<REDACTED>", sonuc)
    sonuc = _BEARER_RE.sub(r"\1<REDACTED>", sonuc)
    sonuc = _QUERY_TOKEN_RE.sub(r"\1<REDACTED>", sonuc)
    return sonuc


def alt_surec_ortami() -> dict[str, str]:
    """`yt-dlp` / `ffmpeg` için token ve parolalardan arındırılmış beyaz listeli ortam sözlüğü döner."""
    return {
        anahtar: os.environ[anahtar]
        for anahtar in ALT_SUREC_ENV_BEYAZ_LISTE
        if anahtar in os.environ
    }


def guvenli_xml_mi(xml_metin: str, *, azami_uzunluk: int = 524_288) -> bool:
    """XML boyut ve DTD/ENTITY enjeksiyonu (XXE/billion laughs) ön denetimi."""
    if not xml_metin or not isinstance(xml_metin, str):
        return False
    if len(xml_metin) > azami_uzunluk:
        return False
    return _XML_YASAK_RE.search(xml_metin) is None
