"""Pytest oturum ayarları — tekil database.db bağlantısını yalıtır ve temiz kapatır."""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import threading

import pytest

import database

_OTURUM_GECICI_DIZIN: str | None = None


def tekil_db_sifirla(yeni_yol: str | None = None) -> None:
    """Açık kalmış tekil aiosqlite bağlantısını ve WAL görevini güvenle kapatır."""
    tekil = database.db

    gorev = tekil._wal_gorevi
    if gorev is not None:
        if not gorev.done():
            try:
                if not gorev.get_loop().is_closed():
                    gorev.cancel()
            except RuntimeError:
                pass
        tekil._wal_gorevi = None

    conn = tekil._baglanti
    tekil._baglanti = None
    if conn is not None:
        if hasattr(conn, "stop"):
            conn.stop()
        else:
            try:
                asyncio.run(conn.close())
            except RuntimeError:
                pass
        if isinstance(conn, threading.Thread) and conn.is_alive():
            conn.join(timeout=2.0)

    tekil._kilit = asyncio.Lock()
    if yeni_yol is not None:
        tekil.yol = os.path.abspath(yeni_yol)


def pytest_configure(config: pytest.Config) -> None:
    global _OTURUM_GECICI_DIZIN
    _OTURUM_GECICI_DIZIN = tempfile.mkdtemp(prefix="mezarbot_pytest_")
    tekil_db_sifirla(os.path.join(_OTURUM_GECICI_DIZIN, "singleton_test.db"))


@pytest.fixture(autouse=True)
def _tekil_db_temizle():
    yield
    if database.db._baglanti is not None:
        tekil_db_sifirla()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    global _OTURUM_GECICI_DIZIN
    tekil_db_sifirla()
    if _OTURUM_GECICI_DIZIN is not None:
        shutil.rmtree(_OTURUM_GECICI_DIZIN, ignore_errors=True)
        _OTURUM_GECICI_DIZIN = None
