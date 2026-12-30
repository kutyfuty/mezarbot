"""
MezarBot v2 — Merkezi yol, profil ve ortam yapılandırması.

Profiller:
- MEZARBOT_PROFIL=mezarbot (veya boş): %100 Türkçe çok sunuculu MezarBot (.env.mezarbot -> .env)
- MEZARBOT_PROFIL=member: %100 İngilizce Mezar Café topluluk botu MezarMember (.env.mezarmember -> .env)
"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

from config_schema import config_yukle

_HAM_PROFIL = (os.getenv("MEZARBOT_PROFIL") or "").strip().lower()
MEMBER_PROFILI: bool = _HAM_PROFIL in ("member", "mezarmember")
MUZIK_PROFILI: bool = False  # v2'de MüzikBaba MezarBot içine birleştirildi
PROFIL: str = "member" if MEMBER_PROFILI else "mezarbot"
PROFIL_DILI: str = "en" if MEMBER_PROFILI else "tr"

BOT_DIZINI: str = os.path.dirname(os.path.abspath(__file__))
VERI_DIZINI: str = os.path.join(BOT_DIZINI, "data")
GECICI_DIZIN: str = os.path.join(VERI_DIZINI, "tmp")
CONFIG_DOSYA: str = os.path.join(BOT_DIZINI, "config.json")
ENV_DOSYA: str = os.path.join(BOT_DIZINI, ".env")

if MEMBER_PROFILI:
    PROFIL_ENV_DOSYA: str | None = os.path.join(BOT_DIZINI, ".env.mezarmember")
    LOG_DOSYA: str = os.path.join(BOT_DIZINI, "mezarmember.log")
    KILIT_DOSYA: str = os.path.join(BOT_DIZINI, "mezarmember.lock")
else:
    _mezarbot_env = os.path.join(BOT_DIZINI, ".env.mezarbot")
    PROFIL_ENV_DOSYA = _mezarbot_env if os.path.isfile(_mezarbot_env) else None
    LOG_DOSYA = os.path.join(BOT_DIZINI, "mezarbot.log")
    KILIT_DOSYA = os.path.join(BOT_DIZINI, "bot.lock")

# Profil env dosyası önce yüklenir; ortak anahtarlar .env dosyasından tamamlanır.
# Ortamda zaten tanımlı değişkenler (systemd EnvironmentFile vb.) ezilmez.
if PROFIL_ENV_DOSYA and os.path.isfile(PROFIL_ENV_DOSYA):
    load_dotenv(PROFIL_ENV_DOSYA, override=False)
if os.path.isfile(ENV_DOSYA):
    load_dotenv(ENV_DOSYA, override=False)


def _varsayilan_db_yolu() -> str:
    if MEMBER_PROFILI:
        return os.path.join(VERI_DIZINI, "mezarmember.db")
    veri_db = os.path.join(VERI_DIZINI, "mezarbot.db")
    kok_db = os.path.join(BOT_DIZINI, "mezarbot.db")
    if os.path.isfile(veri_db):
        return veri_db
    if os.path.isfile(kok_db):
        return kok_db
    return veri_db


DB_DOSYA: str = os.path.abspath(os.getenv("MEZARBOT_DB") or _varsayilan_db_yolu())

AYARLAR = config_yukle(CONFIG_DOSYA)
PREFIX: str = AYARLAR.prefix
SAHIP_ID: int | None = AYARLAR.sahip_id
GUVENILIR_IDLER: frozenset[int] = AYARLAR.tum_guvenilirler
EK_COGLAR: list[str] = list(AYARLAR.ek_coglar)
DURUM_MESAJLARI: list[tuple[str, str]] = list(AYARLAR.durum_mesajlari)

LAVALINK_URI: str = (os.getenv("LAVALINK_URI") or AYARLAR.lavalink_uri).strip()
_YEREL_LAVALINK_PASSWORD = os.path.join(BOT_DIZINI, ".lavalink_password")
_VARSAYILAN_LAVALINK_PASSWORD = (
    _YEREL_LAVALINK_PASSWORD
    if os.path.isfile(_YEREL_LAVALINK_PASSWORD)
    else "/opt/mezarnet/lavalink/.password"
)
LAVALINK_PASSWORD_DOSYA: str = os.getenv(
    "LAVALINK_PASSWORD_FILE", _VARSAYILAN_LAVALINK_PASSWORD
)


def lavalink_parolasi_oku() -> str:
    """Lavalink parolasını ortam değişkeninden veya .password dosyasından okur. Asla loglamaz."""
    env_parola = (os.getenv("LAVALINK_PASSWORD") or "").strip()
    if env_parola:
        return env_parola
    yol = Path(LAVALINK_PASSWORD_DOSYA)
    if yol.is_file():
        try:
            return yol.read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return ""
