"""MezarBot v2 — Çekirdek, asenkron aiosqlite göçleri, süre çözücü ve statik denetim testleri."""
from __future__ import annotations

import ast
import os
import pathlib
import shutil
import subprocess

import aiosqlite
import pytest

from config_schema import config_yukle
from database import Veritabani, seviye_icin_xp, xp_icin_seviye
from utils.timeparse import sure_bicimle, sure_coz, zaman_damgasi_bicimle

CT106_BACKUP = pathlib.Path("/opt/mezarnet/mezarbot/data/ct106-backup/mezarbot.db")
REPO_KOK = pathlib.Path(__file__).resolve().parent.parent


async def test_fresh_db_migration_and_wal_checkpoint(tmp_path: pathlib.Path) -> None:
    db_path = tmp_path / "fresh.db"
    db = Veritabani(str(db_path))
    await db.kur()
    try:
        jm = await db.sorgu_tek("PRAGMA journal_mode")
        fk = await db.sorgu_tek("PRAGMA foreign_keys")
        assert jm is not None and str(next(iter(jm.values()))).lower() == "wal"
        assert fk is not None and int(next(iter(fk.values()))) == 1

        tablolar = {
            r["name"]
            for r in await db.sorgu_hepsi(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        for zorunlu in (
            "sunucu_ayarlar",
            "uyarilar",
            "mod_ayarlar",
            "kayit_ayarlar",
            "karsilama_ayarlar",
            "kalici_roller",
            "rol_paneller",
            "yapiskan_mesajlar",
            "cekilisler",
            "hatirlaticilar",
            "oneriler",
            "takipler",
            "aktivite_xp",
            "destek_talepleri",
            "ozel_oda_ayarlar",
            "muzik_calma_listeleri",
        ):
            assert zorunlu in tablolar, f"Eksik tablo: {zorunlu}"

        ck = await db.wal_checkpoint()
        assert ck[0] == 0
    finally:
        await db.kapat()


@pytest.mark.skipif(not CT106_BACKUP.is_file(), reason="CT106 backup not present")
async def test_real_ct106_backup_migration_preserves_data_and_drops_dead_tables(
    tmp_path: pathlib.Path,
) -> None:
    kopya = tmp_path / "ct106_copy.db"
    shutil.copy2(CT106_BACKUP, kopya)

    korunacak = (
        "sunucu_ayarlar",
        "uyarilar",
        "muzik_calma_listeleri",
        "muzik_calma_listesi_parcalari",
        "ozel_oda_ayarlar",
        "ses_aktivite",
        "moderasyon_log",
    )
    once: dict[str, int] = {}
    async with aiosqlite.connect(str(kopya)) as ham:
        for tablo in korunacak:
            async with ham.execute(f"SELECT COUNT(*) FROM {tablo}") as cur:
                once[tablo] = int((await cur.fetchone())[0])

    assert once["sunucu_ayarlar"] >= 1
    assert once["ses_aktivite"] > 1000

    db = Veritabani(str(kopya))
    await db.kur()
    try:
        for tablo in korunacak:
            satir = await db.sorgu_tek(f"SELECT COUNT(*) AS c FROM {tablo}")
            assert satir is not None and int(satir["c"]) == once[tablo], f"{tablo} veri kaybı!"

        tablolar = {
            r["name"]
            for r in await db.sorgu_hepsi(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "turkce_sozluk" not in tablolar
        assert "dukkan_urunler" not in tablolar
        assert "eski_global_ekonomi" not in tablolar
        assert "mod_ayarlar" in tablolar
        assert "yapiskan_mesajlar" in tablolar
        assert "takipler" in tablolar

        ck = await db.wal_checkpoint()
        assert ck[0] == 0
    finally:
        await db.kapat()


def test_sure_coz_tr_and_en() -> None:
    assert sure_coz("30sn", dil="tr") == 30
    assert sure_coz("10dk", dil="tr") == 600
    assert sure_coz("2sa", dil="tr") == 7200
    assert sure_coz("7g", dil="tr") == 7 * 86400
    assert sure_coz("1h", dil="tr") == 7 * 86400
    assert sure_coz("1sa 30dk", dil="tr") == 5400

    assert sure_coz("30s", dil="en") == 30
    assert sure_coz("10m", dil="en") == 600
    assert sure_coz("2h", dil="en") == 7200
    assert sure_coz("7d", dil="en") == 7 * 86400
    assert sure_coz("1w", dil="en") == 7 * 86400
    assert sure_coz("1h 30m", dil="en") == 5400

    assert sure_coz("", dil="tr") is None
    assert sure_coz("0dk", dil="tr") is None
    assert sure_coz("abc", dil="en") is None
    assert sure_coz("10g", dil="tr", azami_sn=3600) is None

    assert "saat" in sure_bicimle(3660, dil="tr")
    assert "1h" in sure_bicimle(3660, dil="en")
    assert zaman_damgasi_bicimle(185_000, milisaniye=True) == "3:05"
    assert zaman_damgasi_bicimle(0, canli=True) in ("CANLI", "LIVE")


def test_xp_level_curve_monotonic() -> None:
    assert xp_icin_seviye(0) == 1
    assert xp_icin_seviye(seviye_icin_xp(5)) >= 5
    for lvl in range(1, 20):
        assert seviye_icin_xp(lvl + 1) > seviye_icin_xp(lvl)


def test_config_schema_strips_cogs_devre_disi(tmp_path: pathlib.Path) -> None:
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        '{"prefix": "!", "ek_coglar": ["cogs_devre_disi.eski", "cogs.yardim"], "lavalink_uri": "http://127.0.0.1:2333"}',
        encoding="utf-8",
    )
    cfg = config_yukle(cfg_file)
    assert cfg.ek_coglar == ("cogs.yardim",)
    assert cfg.lavalink_uri == "http://127.0.0.1:2333"


async def test_mezarbot_close_is_idempotent() -> None:
    import main

    bot = main.MezarBot()
    await bot.close()
    await bot.close()


def test_static_zero_sync_sqlite3_and_no_default_tracemalloc() -> None:
    app_files = [
        p
        for p in REPO_KOK.rglob("*.py")
        if ".venv" not in p.parts
        and "venv" not in p.parts
        and ".git" not in p.parts
        and "tests" not in p.parts
    ]
    assert len(app_files) >= 20
    assert not (REPO_KOK / "cogs_devre_disi").exists()

    for p in app_files:
        src = p.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(p))
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                for a in n.names:
                    assert a.name != "sqlite3", f"Sync sqlite3 in {p}:{n.lineno}"
            elif isinstance(n, ast.ImportFrom):
                assert (n.module or "") != "sqlite3", f"Sync sqlite3 in {p}:{n.lineno}"
            elif (
                isinstance(n, ast.Attribute)
                and n.attr == "start"
                and isinstance(n.value, ast.Name)
                and n.value.id == "tracemalloc"
            ):
                assert p.name == "main.py", f"Unexpected tracemalloc.start in {p}:{n.lineno}"
                assert "MEZARBOT_DEBUG_MEM" in src


def test_env_not_tracked_by_git() -> None:
    assert (REPO_KOK / ".env.example").is_file()
    gitignore_lines = [
        line.strip()
        for line in (REPO_KOK / ".gitignore").read_text(encoding="utf-8").splitlines()
    ]
    assert ".env" in gitignore_lines
    if (REPO_KOK / ".git").exists():
        res = subprocess.run(
            [
                "git",
                "-C",
                str(REPO_KOK),
                "ls-files",
                ".env",
                ".env.mezarbot",
                ".env.mezarmember",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        assert res.stdout.strip() == ""


def test_security_config_masking_and_subprocess_env(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from utils.guvenlik import alt_surec_ortami, hassas_metin_maskele

    cfg_file = tmp_path / "config_bad.json"
    cfg_file.write_text(
        '{"ek_coglar": ["os", "cogs_devre_disi.eski", "cogs.yardim", "cogs.bad;rm"], "lavalink_uri": "file:///etc/passwd"}',
        encoding="utf-8",
    )
    cfg = config_yukle(cfg_file)
    assert cfg.ek_coglar == ("cogs.yardim",)
    assert cfg.lavalink_uri == "http://127.0.0.1:2333"

    sahte_discord = ".".join(["MTEyMjMzNDQ1NTY2Nzc4ODk5", "ABCDEF", "a" * 28])
    sahte_groq = "gsk_" + ("1" * 24)
    ham = (
        f"tok={sahte_discord} "
        f"key={sahte_groq} "
        "url=http://127.0.0.1:2339/stream/abc.webm?t=secretToken123"
    )
    maskeli = hassas_metin_maskele(ham)
    assert "MTEyMjMz" not in maskeli
    assert sahte_groq not in maskeli
    assert "secretToken123" not in maskeli
    assert "<REDACTED>" in maskeli

    monkeypatch.setenv("DISCORD_TOKEN", "fake-discord-token")
    monkeypatch.setenv("GROQ_API_KEY", "fake-groq-key")
    monkeypatch.setenv("LAVALINK_PASSWORD", "fake-lavalink-password")
    temiz_env = alt_surec_ortami()
    assert "DISCORD_TOKEN" not in temiz_env
    assert "GROQ_API_KEY" not in temiz_env
    assert "LAVALINK_PASSWORD" not in temiz_env
