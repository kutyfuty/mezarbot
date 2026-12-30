"""
MezarBot v2 — config.json şeması ve doğrulama.

Gizli anahtarlar (DISCORD_TOKEN, GROQ_API_KEY, LAVALINK_PASSWORD) hiçbir zaman
config.json içinde tutulmaz; yalnızca .env* veya /opt/mezarnet/lavalink/.password
dosyalarından okunur.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("MezarBot.Config")

GECERLI_DURUM_TIPLERI = frozenset({"playing", "watching", "listening", "competing"})
_COG_MODUL_RE = re.compile(r"^cogs\.[A-Za-z_][A-Za-z0-9_.]*$")


def _id_coz(deger: Any, alan: str) -> int | None:
    if deger is None:
        return None
    metin = str(deger).strip()
    if not metin or metin == "0":
        return None
    try:
        sonuc = int(metin)
        return sonuc if sonuc > 0 else None
    except ValueError:
        logger.warning("config.json: '%s' geçerli bir Discord ID değil, yok sayılıyor.", alan)
        return None


def _id_listesi_coz(deger: Any, alan: str) -> tuple[int, ...]:
    if not isinstance(deger, list):
        return ()
    sonuc: list[int] = []
    for oge in deger:
        kimlik = _id_coz(oge, alan)
        if kimlik is not None and kimlik not in sonuc:
            sonuc.append(kimlik)
    return tuple(sonuc)


def _durum_listesi_coz(deger: Any) -> tuple[tuple[str, str], ...]:
    if not isinstance(deger, list):
        return ()
    sonuc: list[tuple[str, str]] = []
    for oge in deger:
        if isinstance(oge, (list, tuple)) and len(oge) == 2:
            metin = str(oge[0]).strip()
            tip = str(oge[1]).strip().lower()
            if metin and tip in GECERLI_DURUM_TIPLERI:
                sonuc.append((metin, tip))
    return tuple(sonuc)


@dataclass(frozen=True)
class BotYapilandirma:
    prefix: str = "!"
    sahip_id: int | None = None
    guvenilir_idler: tuple[int, ...] = field(default_factory=tuple)
    durum_mesajlari: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    ek_coglar: tuple[str, ...] = field(default_factory=tuple)
    lavalink_uri: str = "http://127.0.0.1:2333"

    @property
    def tum_guvenilirler(self) -> frozenset[int]:
        idler = set(self.guvenilir_idler)
        if self.sahip_id:
            idler.add(self.sahip_id)
        return frozenset(idler)


def config_yukle(yol: str | Path) -> BotYapilandirma:
    """config.json dosyasını okur ve doğrular. Eski/bilinmeyen anahtarları güvenle yok sayar."""
    dosya = Path(yol)
    if not dosya.exists():
        logger.warning("config.json bulunamadı (%s), varsayılan ayarlar kullanılıyor.", dosya)
        return BotYapilandirma()

    try:
        ham = json.loads(dosya.read_text(encoding="utf-8"))
    except json.JSONDecodeError as hata:
        logger.critical("config.json geçersiz JSON biçiminde: %s", hata)
        raise SystemExit(78) from hata

    if not isinstance(ham, dict):
        return BotYapilandirma()

    prefix = str(ham.get("prefix") or "!").strip() or "!"
    sahip_id = _id_coz(ham.get("sahip_id"), "sahip_id")
    guvenilir = _id_listesi_coz(ham.get("guvenilir_idler"), "guvenilir_idler")
    durumlar = _durum_listesi_coz(ham.get("durum_mesajlari"))
    ek_coglar_liste: list[str] = []
    for ham_cog in ham.get("ek_coglar") or []:
        cog_adi = str(ham_cog).strip()
        if not cog_adi or cog_adi.startswith("cogs_devre_disi"):
            continue
        if not _COG_MODUL_RE.match(cog_adi):
            logger.warning("config.json: geçersiz ek cog yolu yok sayıldı: %s", cog_adi)
            continue
        ek_coglar_liste.append(cog_adi)
    ek_coglar = tuple(ek_coglar_liste)

    lavalink_uri = str(ham.get("lavalink_uri") or "http://127.0.0.1:2333").strip() or "http://127.0.0.1:2333"
    if not lavalink_uri.lower().startswith(("http://", "https://")):
        logger.warning("config.json: geçersiz lavalink_uri şeması, varsayılana dönülüyor.")
        lavalink_uri = "http://127.0.0.1:2333"

    return BotYapilandirma(
        prefix=prefix,
        sahip_id=sahip_id,
        guvenilir_idler=guvenilir,
        durum_mesajlari=durumlar,
        ek_coglar=ek_coglar,
        lavalink_uri=lavalink_uri,
    )
