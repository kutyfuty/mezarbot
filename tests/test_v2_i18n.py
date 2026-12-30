"""MezarBot v2 — %100 TR / %100 EN dil yalıtımı (command tree, errors, presence) testleri."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys

from dil import aktif_dil, dil_zorla
from utils.errors import hata_mesaji

TR_CHARS = re.compile(r"[çğıöşüÇĞİÖŞÜ]")
EN_LEAKS_IN_TR = re.compile(
    r"\b(leaderboard|mute|unmute|user#|!dil|ai sohbet|timeout|untimeout|giveaway|reminder|playlist|ticket|audit-log|temp-voice)\b",
    re.IGNORECASE,
)
TR_LEAKS_IN_EN = re.compile(
    r"\b(uyar|uyarilar|sustur|yasakla|temizle|kilitle|yardim|cal|sira|atla|duraklat|devam|durdur|karistir|tekrarla|ses|cik|cekilis|hatirlat|anket|oneri|sabitle|destek|ozel-oda|atlandi|atlandı)\b",
    re.IGNORECASE,
)

LOADER_SCRIPT = r"""
import asyncio, json, os
os.environ["MEZARBOT_PROFIL"] = os.environ["TEST_PROFIL"]
os.environ["MEZARBOT_DIL"] = os.environ["TEST_DIL"]
import main

async def run():
    bot = main.MezarBot()
    for ext in main.aktif_vagonlar():
        await bot.load_extension(ext)
    payload = [c.to_dict(bot.tree) for c in bot.tree.get_commands()]
    await bot.close()
    print(json.dumps(payload, ensure_ascii=False))

asyncio.run(run())
"""


def _komut_yukle(profil: str, dil: str) -> list[dict]:
    env = dict(os.environ, TEST_PROFIL=profil, TEST_DIL=dil)
    r = subprocess.run(
        [sys.executable, "-c", LOADER_SCRIPT],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return json.loads(r.stdout.strip().splitlines()[-1])


def _tum_metinleri_topla(payload: list[dict]) -> list[str]:
    metinler: list[str] = []

    def gez(oge: dict) -> None:
        metinler.append(oge.get("name", ""))
        if oge.get("description"):
            metinler.append(oge["description"])
        for ch in oge.get("choices", []):
            metinler.append(ch.get("name", ""))
        for opt in oge.get("options", []):
            gez(opt)

    for cmd in payload:
        gez(cmd)
    return metinler


def test_mezarbot_tr_100_percent_isolation() -> None:
    payload = _komut_yukle("mezarbot", "tr")
    names = {c["name"] for c in payload}
    has_mezarpoly = importlib.util.find_spec("cogs.mezarpoly") is not None
    has_destek = importlib.util.find_spec("cogs.destek") is not None
    min_count = 45 if (has_mezarpoly and has_destek) else 40
    assert len(payload) >= min_count
    beklenenler = [
        "cal",
        "sira",
        "yardim",
        "uyar",
        "sustur",
        "mod-ayar",
        "kayit",
        "sabitle",
        "cekilis",
        "sohbet-sifirla",
    ]
    if has_mezarpoly:
        beklenenler.append("masa")
    for beklenen in beklenenler:
        assert beklenen in names, f"TR komutu eksik: {beklenen}"

    for s in _tum_metinleri_topla(payload):
        assert not EN_LEAKS_IN_TR.search(s), f"TR profilinde EN sızıntısı: {s!r}"


def test_member_en_100_percent_isolation() -> None:
    payload = _komut_yukle("member", "en")
    names = {c["name"] for c in payload}
    has_mezarpoly = importlib.util.find_spec("cogs.mezarpoly") is not None
    has_destek = importlib.util.find_spec("cogs.destek") is not None
    min_count = 44 if (has_mezarpoly and has_destek) else 40
    assert len(payload) >= min_count
    beklenenler = [
        "play",
        "queue",
        "help",
        "warn",
        "timeout",
        "mod-setup",
        "audit-log",
        "sticky",
        "giveaway",
    ]
    if has_mezarpoly:
        beklenenler.append("table")
    for beklenen in beklenenler:
        assert beklenen in names, f"EN command missing: {beklenen}"
    assert "sohbet-sifirla" not in names

    for s in _tum_metinleri_topla(payload):
        temiz = s.replace("Mezar Café", "").replace("Mezarpoly", "")
        assert not TR_CHARS.search(temiz), f"EN profilinde Türkçe karakter sızıntısı: {s!r}"
        assert not TR_LEAKS_IN_EN.search(temiz), f"EN profilinde TR komut/kelime sızıntısı: {s!r}"


def test_error_factory_strict_bilingual() -> None:
    kodlar = (
        "yetki_yok",
        "bot_yetki_yok",
        "dokunulmaz",
        "sunucu_gerekli",
        "gecersiz_sure",
        "soguma",
        "bulunamadi",
        "genel",
    )
    eski = aktif_dil()
    try:
        dil_zorla("tr")
        for k in kodlar:
            baslik, aciklama = hata_mesaji(k, yetkiler="Yönetici", saniye=5)
            assert baslik and aciklama
            assert not EN_LEAKS_IN_TR.search(f"{baslik} {aciklama}")
        dil_zorla("en")
        for k in kodlar:
            baslik, aciklama = hata_mesaji(k, yetkiler="Administrator", saniye=5)
            assert baslik and aciklama
            assert not TR_CHARS.search(f"{baslik} {aciklama}")
    finally:
        dil_zorla(eski)
