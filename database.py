"""
MezarBot v2 — %100 Asenkron aiosqlite Veritabanı Katmanı.

- Sıfır senkron sqlite3 çağrısı.
- WAL modu, busy_timeout=5000, foreign_keys=ON, 10 dakikalık otomatik WAL checkpoint.
- Mevcut CT106 / v1 mezarbot.db tablolarını veri kaybı olmadan korur, ölü tabloları
  güvenle temizler ve v2 tablolarını oluşturur.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import aiosqlite

from yapilandirma import DB_DOSYA

logger = logging.getLogger("MezarBot.DB")

OLU_TABLOLAR: tuple[str, ...] = (
    "turkce_sozluk",
    "dukkan_urunler",
    "eski_global_ekonomi",
    "eski_global_envanter",
    "eski_global_islem_gecmisi",
    "eski_global_basarimlar",
    "kullanilan_kelimeler",
    "kelime_oyunu",
    "kelime_puanlari",
    "cizim_haklari",
    "afk_listesi",
    "gonderilen_firsatlar",
)

_SEMA_SQL = """
-- Geriye dönük temel tablolar
CREATE TABLE IF NOT EXISTS sunucu_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    hosgeldin_kanal_id INTEGER,
    hosgeldin_mesaj TEXT DEFAULT 'Hoş geldin {uye}!',
    otorol_id INTEGER,
    otomod_aktif INTEGER DEFAULT 0,
    log_kanal_id INTEGER,
    uyari_kanal_id INTEGER,
    yama_notlari_kanal_id INTEGER,
    xp_aktif INTEGER DEFAULT 1,
    gorusuruz_kanal_id INTEGER,
    gorusuruz_mesaj TEXT,
    dil TEXT DEFAULT 'tr'
);

CREATE TABLE IF NOT EXISTS uyarilar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kullanici_id INTEGER NOT NULL,
    moderator_id INTEGER NOT NULL,
    sebep TEXT,
    tarih TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uyarilar_sunucu_kullanici
    ON uyarilar (sunucu_id, kullanici_id);

CREATE TABLE IF NOT EXISTS moderasyon_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    islem TEXT NOT NULL,
    hedef_id INTEGER,
    moderator_id INTEGER,
    sebep TEXT,
    tarih TEXT NOT NULL,
    sunucu_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_moderasyon_log_sunucu_tarih
    ON moderasyon_log (sunucu_id, tarih DESC);

CREATE TABLE IF NOT EXISTS ses_aktivite (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    guild_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    giris_ts REAL NOT NULL,
    cikis_ts REAL NOT NULL,
    sure_sn INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ses_user_guild ON ses_aktivite (user_id, guild_id);
CREATE INDEX IF NOT EXISTS idx_ses_guild_tarih ON ses_aktivite (guild_id, giris_ts);

CREATE TABLE IF NOT EXISTS ses_kanal_ayar (
    guild_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    PRIMARY KEY (guild_id, kanal_id)
);

CREATE TABLE IF NOT EXISTS sunucu_onay_tercih (
    uye_id INTEGER PRIMARY KEY,
    dil TEXT DEFAULT 'tr',
    onay_mesaj_id INTEGER DEFAULT 0,
    guncelleme TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Müzik tabloları (v1 ile uyumlu + sade)
CREATE TABLE IF NOT EXISTS muzik_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    dj_rol_id INTEGER,
    varsayilan_ses INTEGER DEFAULT 100,
    son_ses INTEGER,
    bosta_zaman_asimi INTEGER DEFAULT 180,
    mod_724_aktif INTEGER DEFAULT 0,
    mod_724_ses_kanal_id INTEGER,
    mod_724_metin_kanal_id INTEGER,
    mod_724_radyo_tur TEXT,
    istek_kanal_id INTEGER
);

CREATE TABLE IF NOT EXISTS muzik_gecmis (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kullanici_id INTEGER NOT NULL DEFAULT 0,
    parca_anahtar TEXT NOT NULL,
    baslik TEXT NOT NULL,
    sanatci TEXT NOT NULL DEFAULT '',
    url TEXT DEFAULT '',
    sure_ms INTEGER NOT NULL DEFAULT 0,
    oto_mu INTEGER NOT NULL DEFAULT 0,
    calinma_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_muzik_gecmis_sunucu_ts
    ON muzik_gecmis (sunucu_id, calinma_ts DESC);
CREATE INDEX IF NOT EXISTS idx_muzik_gecmis_sunucu_parca
    ON muzik_gecmis (sunucu_id, parca_anahtar);

CREATE TABLE IF NOT EXISTS muzik_calma_listeleri (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kullanici_id INTEGER NOT NULL,
    ad TEXT NOT NULL,
    olusturma REAL NOT NULL,
    UNIQUE (kullanici_id, ad)
);
CREATE INDEX IF NOT EXISTS idx_muzik_liste_ad
    ON muzik_calma_listeleri (ad COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS muzik_calma_listesi_parcalari (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    liste_id INTEGER NOT NULL,
    sira INTEGER NOT NULL,
    sorgu TEXT NOT NULL,
    baslik TEXT,
    url TEXT,
    sure INTEGER,
    FOREIGN KEY (liste_id) REFERENCES muzik_calma_listeleri(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_muzik_liste_parca
    ON muzik_calma_listesi_parcalari (liste_id, sira);

CREATE TABLE IF NOT EXISTS muzik_bot_durum (
    anahtar TEXT PRIMARY KEY,
    deger TEXT
);

CREATE TABLE IF NOT EXISTS muzik_oturumlari (
    guild_id INTEGER PRIMARY KEY,
    ses_kanali_id INTEGER NOT NULL,
    metin_kanal_id INTEGER,
    veri_json TEXT NOT NULL,
    guncelleme_ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_muzik_oturumlari_guncelleme
    ON muzik_oturumlari (guncelleme_ts);

-- Özel Ses Odaları
CREATE TABLE IF NOT EXISTS ozel_oda_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    aktif INTEGER DEFAULT 0,
    kategori_id INTEGER,
    hub_id INTEGER,
    panel_kanal_id INTEGER,
    panel_mesaj_id INTEGER,
    varsayilan_limit INTEGER DEFAULT 0,
    ad_sablonu TEXT DEFAULT '{kullanici} Odası',
    bos_silme_suresi INTEGER DEFAULT 30,
    kisi_basi_oda INTEGER DEFAULT 1,
    gizlemeye_izin INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS ozel_odalar (
    kanal_id INTEGER PRIMARY KEY,
    sunucu_id INTEGER NOT NULL,
    sahip_id INTEGER NOT NULL,
    olusturma REAL NOT NULL,
    kilitli INTEGER DEFAULT 0,
    gizli INTEGER DEFAULT 0,
    panel_mesaj_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ozel_odalar_sahip
    ON ozel_odalar (sunucu_id, sahip_id);

-- v2 Moderasyon & Otomatik Mod
CREATE TABLE IF NOT EXISTS mod_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    log_kanal_id INTEGER,
    ceza_merdiveni_json TEXT DEFAULT '[]',
    davet_engelle INTEGER DEFAULT 0,
    yasakli_kelimeler_json TEXT DEFAULT '[]',
    spam_koruma INTEGER DEFAULT 0,
    spam_esik INTEGER DEFAULT 5,
    spam_pencere_sn INTEGER DEFAULT 5,
    muaf_roller_json TEXT DEFAULT '[]',
    muaf_kanallar_json TEXT DEFAULT '[]'
);

-- v2 Kapsamlı Denetim Kaydı
CREATE TABLE IF NOT EXISTS kayit_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    kanal_id INTEGER,
    mesaj_silme INTEGER DEFAULT 1,
    mesaj_duzenleme INTEGER DEFAULT 1,
    uye_giris_cikis INTEGER DEFAULT 1,
    ses_olaylari INTEGER DEFAULT 1,
    rol_kanal_olaylari INTEGER DEFAULT 1,
    moderasyon_olaylari INTEGER DEFAULT 1
);

-- v2 Karşılama & Otorol
CREATE TABLE IF NOT EXISTS karsilama_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    giris_kanal_id INTEGER,
    giris_mesaj TEXT DEFAULT 'Hoş geldin {uye}, {sunucu} sunucusuna katıldın.',
    cikis_kanal_id INTEGER,
    cikis_mesaj TEXT DEFAULT '{uye} sunucudan ayrıldı.',
    otorol_id INTEGER,
    kalici_roller_aktif INTEGER DEFAULT 0
);

-- v2 Kalıcı Roller (Sticky Roles)
CREATE TABLE IF NOT EXISTS kalici_roller (
    sunucu_id INTEGER NOT NULL,
    kullanici_id INTEGER NOT NULL,
    rol_idleri_json TEXT NOT NULL DEFAULT '[]',
    guncelleme REAL NOT NULL,
    PRIMARY KEY (sunucu_id, kullanici_id)
);

-- v2 Rol Seçim Panelleri
CREATE TABLE IF NOT EXISTS rol_paneller (
    mesaj_id INTEGER PRIMARY KEY,
    sunucu_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    baslik TEXT NOT NULL,
    aciklama TEXT DEFAULT '',
    tip TEXT NOT NULL DEFAULT 'buton',
    coklu_secim INTEGER DEFAULT 1,
    roller_json TEXT NOT NULL DEFAULT '[]',
    olusturma REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rol_paneller_sunucu ON rol_paneller (sunucu_id);

-- v2 Yapışkan Mesajlar (Sticky Messages)
CREATE TABLE IF NOT EXISTS yapiskan_mesajlar (
    kanal_id INTEGER PRIMARY KEY,
    sunucu_id INTEGER NOT NULL,
    baslik TEXT NOT NULL DEFAULT '',
    icerik TEXT NOT NULL,
    son_mesaj_id INTEGER,
    aktif INTEGER DEFAULT 1,
    guncelleme REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_yapiskan_sunucu ON yapiskan_mesajlar (sunucu_id);

-- v2 Çekilişler
CREATE TABLE IF NOT EXISTS cekilisler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    mesaj_id INTEGER UNIQUE,
    odul TEXT NOT NULL,
    kazanan_sayisi INTEGER DEFAULT 1,
    gerekli_rol_id INTEGER,
    baslatan_id INTEGER NOT NULL,
    bitis_ts REAL NOT NULL,
    bitti INTEGER DEFAULT 0,
    katilimcilar_json TEXT DEFAULT '[]',
    kazananlar_json TEXT DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_cekilisler_aktif ON cekilisler (bitti, bitis_ts);

-- v2 Hatırlatıcılar
CREATE TABLE IF NOT EXISTS hatirlaticilar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER,
    kanal_id INTEGER NOT NULL,
    kullanici_id INTEGER NOT NULL,
    mesaj TEXT NOT NULL,
    tetikleme_ts REAL NOT NULL,
    tamamlandi INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_hatirlaticilar_vade
    ON hatirlaticilar (tamamlandi, tetikleme_ts);

-- v2 Öneri Kutusu
CREATE TABLE IF NOT EXISTS oneriler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    mesaj_id INTEGER UNIQUE,
    kullanici_id INTEGER NOT NULL,
    icerik TEXT NOT NULL,
    durum TEXT DEFAULT 'beklemede',
    artilar_json TEXT DEFAULT '[]',
    eksiler_json TEXT DEFAULT '[]',
    olusturma REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oneriler_sunucu ON oneriler (sunucu_id, olusturma DESC);

-- v2 Yayın & İçerik Takipleri (YouTube / Twitch / Kick)
CREATE TABLE IF NOT EXISTS takipler (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kanal_id INTEGER NOT NULL,
    platform TEXT NOT NULL,
    hedef_id TEXT NOT NULL,
    gorunen_ad TEXT NOT NULL,
    bildirim_mesaji TEXT DEFAULT '',
    son_icerik_id TEXT,
    son_kontrol_ts REAL DEFAULT 0,
    UNIQUE (sunucu_id, platform, hedef_id)
);
CREATE INDEX IF NOT EXISTS idx_takipler_platform ON takipler (platform);

-- v2 Reklamsız Aktivite XP & Seviye Rolleri
CREATE TABLE IF NOT EXISTS aktivite_xp (
    sunucu_id INTEGER NOT NULL,
    kullanici_id INTEGER NOT NULL,
    xp INTEGER DEFAULT 0,
    seviye INTEGER DEFAULT 1,
    mesaj_sayisi INTEGER DEFAULT 0,
    ses_dakika INTEGER DEFAULT 0,
    son_mesaj_xp_ts REAL DEFAULT 0,
    PRIMARY KEY (sunucu_id, kullanici_id)
);
CREATE INDEX IF NOT EXISTS idx_aktivite_xp_siralama
    ON aktivite_xp (sunucu_id, xp DESC);

CREATE TABLE IF NOT EXISTS seviye_rolleri (
    sunucu_id INTEGER NOT NULL,
    seviye INTEGER NOT NULL,
    rol_id INTEGER NOT NULL,
    PRIMARY KEY (sunucu_id, seviye)
);

-- v2 Destek Talepleri (Ticket)
CREATE TABLE IF NOT EXISTS destek_ayarlar (
    sunucu_id INTEGER PRIMARY KEY,
    kategori_id INTEGER,
    yetkili_rol_id INTEGER,
    log_kanal_id INTEGER,
    panel_kanal_id INTEGER,
    panel_mesaj_id INTEGER,
    kategoriler_json TEXT DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS destek_talepleri (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sunucu_id INTEGER NOT NULL,
    kanal_id INTEGER UNIQUE NOT NULL,
    acan_id INTEGER NOT NULL,
    kategori TEXT NOT NULL DEFAULT 'genel',
    konu TEXT DEFAULT '',
    devralan_id INTEGER,
    durum TEXT NOT NULL DEFAULT 'acik',
    acilis_ts REAL NOT NULL,
    kapanis_ts REAL
);
CREATE INDEX IF NOT EXISTS idx_destek_sunucu_durum
    ON destek_talepleri (sunucu_id, durum);
"""


def _json_coz(deger: Any, varsayilan: Any) -> Any:
    if deger is None:
        return varsayilan
    if isinstance(deger, (list, dict)):
        return deger
    try:
        return json.loads(str(deger))
    except (ValueError, TypeError):
        return varsayilan


def _json_yaz(deger: Any) -> str:
    return json.dumps(deger, ensure_ascii=False)


def xp_icin_seviye(xp: int) -> int:
    """Toplam XP değerinden adil seviye hesaplar (seviye N -> 100 * N^2 eşiği)."""
    seviye = 1
    while xp >= 100 * (seviye * seviye):
        seviye += 1
    return seviye


def seviye_icin_xp(seviye: int) -> int:
    """Bir sonraki seviye için gereken toplam XP eşiğini döner."""
    return 100 * (max(1, seviye) ** 2)


class Veritabani:
    """Tek bağlantılı, WAL destekli %100 asenkron SQLite yöneticisi."""

    def __init__(self, yol: str | None = None) -> None:
        self.yol: str = os.path.abspath(yol or DB_DOSYA)
        self._baglanti: aiosqlite.Connection | None = None
        self._kilit = asyncio.Lock()
        self._wal_gorevi: asyncio.Task[None] | None = None
        self._gecmis_ekleme_sayaci: int = 0

    async def baglan(self) -> aiosqlite.Connection:
        if self._baglanti is not None:
            return self._baglanti
        async with self._kilit:
            if self._baglanti is not None:
                return self._baglanti
            ust_dizin = os.path.dirname(self.yol)
            if ust_dizin:
                os.makedirs(ust_dizin, exist_ok=True)
            conn = await aiosqlite.connect(self.yol, timeout=15.0)
            conn.row_factory = aiosqlite.Row
            await conn.execute("PRAGMA journal_mode=WAL;")
            await conn.execute("PRAGMA synchronous=NORMAL;")
            await conn.execute("PRAGMA busy_timeout=5000;")
            await conn.execute("PRAGMA foreign_keys=ON;")
            await conn.execute("PRAGMA temp_store=MEMORY;")
            await conn.commit()
            self._baglanti = conn
            return conn

    async def kapat(self) -> None:
        if self._wal_gorevi is not None and not self._wal_gorevi.done():
            self._wal_gorevi.cancel()
            try:
                await self._wal_gorevi
            except asyncio.CancelledError:
                pass
            self._wal_gorevi = None

        async with self._kilit:
            if self._baglanti is not None:
                try:
                    await self._baglanti.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    await self._baglanti.commit()
                except aiosqlite.Error as hata:
                    logger.warning("Kapanış WAL checkpoint hatası: %s", hata)
                await self._baglanti.close()
                self._baglanti = None

    async def wal_checkpoint(self, mod: str = "TRUNCATE") -> tuple[int, int, int]:
        izinli = (
            mod.upper()
            if mod.upper() in ("PASSIVE", "FULL", "RESTART", "TRUNCATE")
            else "TRUNCATE"
        )
        conn = await self.baglan()
        async with self._kilit, conn.execute(f"PRAGMA wal_checkpoint({izinli});") as imlec:
            satir = await imlec.fetchone()
            if satir is None:
                return (0, 0, 0)
            return (int(satir[0]), int(satir[1]), int(satir[2]))

    def wal_gorevini_baslat(self, aralik_sn: int = 600) -> asyncio.Task[None]:
        """Her 10 dakikada bir WAL dosyasını güvenle kırpar."""
        if self._wal_gorevi is not None and not self._wal_gorevi.done():
            return self._wal_gorevi

        async def _dongu() -> None:
            while True:
                await asyncio.sleep(aralik_sn)
                try:
                    sonuc = await self.wal_checkpoint("TRUNCATE")
                    logger.debug("WAL checkpoint tamamlandı: %s", sonuc)
                except asyncio.CancelledError:
                    raise
                except aiosqlite.Error as hata:
                    logger.warning("Periyodik WAL checkpoint hatası: %s", hata)

        self._wal_gorevi = asyncio.create_task(_dongu(), name="db-wal-checkpoint")
        return self._wal_gorevi

    async def _sutun_ekle(
        self, conn: aiosqlite.Connection, tablo: str, sutun: str, tanim: str
    ) -> None:
        async with conn.execute(f"PRAGMA table_info({tablo})") as imlec:
            mevcut = {row["name"] for row in await imlec.fetchall()}
        if sutun not in mevcut:
            await conn.execute(f"ALTER TABLE {tablo} ADD COLUMN {sutun} {tanim}")

    async def kur(self) -> dict[str, Any]:
        """Tüm v2 şemasını kurar, eski verileri taşır ve ölü tabloları temizler."""
        conn = await self.baglan()
        silinenler: list[str] = []
        tasinan_sunucu = 0

        async with self._kilit:
            await conn.executescript(_SEMA_SQL)

            await self._sutun_ekle(conn, "muzik_ayarlar", "bosta_zaman_asimi", "INTEGER DEFAULT 180")
            await self._sutun_ekle(conn, "muzik_ayarlar", "mod_724_aktif", "INTEGER DEFAULT 0")
            await self._sutun_ekle(conn, "muzik_ayarlar", "mod_724_ses_kanal_id", "INTEGER")
            await self._sutun_ekle(conn, "muzik_ayarlar", "mod_724_metin_kanal_id", "INTEGER")
            await self._sutun_ekle(conn, "muzik_ayarlar", "mod_724_radyo_tur", "TEXT")
            await self._sutun_ekle(conn, "muzik_ayarlar", "istek_kanal_id", "INTEGER")
            await self._sutun_ekle(conn, "sunucu_ayarlar", "yama_notlari_kanal_id", "INTEGER")
            await self._sutun_ekle(conn, "sunucu_ayarlar", "xp_aktif", "INTEGER DEFAULT 1")
            await self._sutun_ekle(conn, "sunucu_ayarlar", "gorusuruz_kanal_id", "INTEGER")
            await self._sutun_ekle(conn, "sunucu_ayarlar", "gorusuruz_mesaj", "TEXT")
            await self._sutun_ekle(conn, "ozel_odalar", "panel_mesaj_id", "INTEGER")

            # Tek seferlik 48kHz Opus Passthrough varsayılan ses (80 -> 100) geçişi
            async with conn.execute(
                "SELECT deger FROM muzik_bot_durum WHERE anahtar = ?",
                ("ses_100_passthrough_v1",),
            ) as imlec:
                ses_gocu = await imlec.fetchone()
            if ses_gocu is None:
                await conn.execute(
                    "UPDATE muzik_ayarlar SET varsayilan_ses = 100 WHERE varsayilan_ses = 80"
                )
                await conn.execute(
                    "UPDATE muzik_ayarlar SET son_ses = NULL WHERE son_ses = 80"
                )
                await conn.execute(
                    "INSERT OR REPLACE INTO muzik_bot_durum (anahtar, deger) VALUES (?, ?)",
                    ("ses_100_passthrough_v1", "1"),
                )

            async with conn.execute("SELECT * FROM sunucu_ayarlar") as imlec:
                eski_satirlar = await imlec.fetchall()
            for row in eski_satirlar:
                veri = dict(row)
                sid = veri["sunucu_id"]
                if veri.get("log_kanal_id"):
                    await conn.execute(
                        "INSERT OR IGNORE INTO kayit_ayarlar (sunucu_id, kanal_id) VALUES (?, ?)",
                        (sid, veri["log_kanal_id"]),
                    )
                    await conn.execute(
                        "INSERT OR IGNORE INTO mod_ayarlar (sunucu_id, log_kanal_id) VALUES (?, ?)",
                        (sid, veri["log_kanal_id"]),
                    )
                if (
                    veri.get("hosgeldin_kanal_id")
                    or veri.get("otorol_id")
                    or veri.get("gorusuruz_kanal_id")
                ):
                    await conn.execute(
                        """
                        INSERT OR IGNORE INTO karsilama_ayarlar
                            (sunucu_id, giris_kanal_id, giris_mesaj, cikis_kanal_id, cikis_mesaj, otorol_id)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            sid,
                            veri.get("hosgeldin_kanal_id"),
                            veri.get("hosgeldin_mesaj")
                            or "Hoş geldin {uye}, {sunucu} sunucusuna katıldın.",
                            veri.get("gorusuruz_kanal_id"),
                            veri.get("gorusuruz_mesaj") or "{uye} sunucudan ayrıldı.",
                            veri.get("otorol_id"),
                        ),
                    )
                tasinan_sunucu += 1

            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ) as imlec:
                mevcut_tablolar = {row["name"] for row in await imlec.fetchall()}

            for olu in OLU_TABLOLAR:
                if olu in mevcut_tablolar:
                    await conn.execute(f'DROP TABLE IF EXISTS "{olu}"')
                    silinenler.append(olu)

            await conn.commit()

        if silinenler:
            logger.info("Ölü tablolar temizlendi: %s", ", ".join(silinenler))
        logger.info("Veritabanı hazır (%s, aktarılan sunucu=%d)", self.yol, tasinan_sunucu)
        return {"silinen_tablolar": silinenler, "tasinan_sunucu": tasinan_sunucu}

    # ── Düşük Seviye Asenkron Yardımcılar ──

    async def sorgu_tek(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        conn = await self.baglan()
        async with conn.execute(sql, params) as imlec:
            satir = await imlec.fetchone()
            return dict(satir) if satir is not None else None

    async def sorgu_hepsi(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        conn = await self.baglan()
        async with conn.execute(sql, params) as imlec:
            satirlar = await imlec.fetchall()
            return [dict(s) for s in satirlar]

    async def calistir(self, sql: str, params: Sequence[Any] = ()) -> int:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(sql, params)
            await conn.commit()
            return int(imlec.lastrowid or 0)

    async def coklu_calistir(self, sql: str, satirlar: Sequence[Sequence[Any]]) -> None:
        conn = await self.baglan()
        async with self._kilit:
            await conn.executemany(sql, satirlar)
            await conn.commit()

    # ── Geriye Dönük Sunucu Ayarları ──

    async def sunucu_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM sunucu_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO sunucu_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM sunucu_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        return satir or {"sunucu_id": sunucu_id}

    async def sunucu_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        izinli = {
            "hosgeldin_kanal_id", "hosgeldin_mesaj", "otorol_id", "otomod_aktif",
            "log_kanal_id", "uyari_kanal_id", "yama_notlari_kanal_id",
            "xp_aktif", "gorusuruz_kanal_id", "gorusuruz_mesaj", "dil",
        }
        temiz = {k: v for k, v in alanlar.items() if k in izinli}
        await self.sunucu_ayar_getir(sunucu_id)
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE sunucu_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.sunucu_ayar_getir(sunucu_id)

    # ── Moderasyon, Uyarılar & Oto-Mod ──

    async def uyari_ekle(
        self, sunucu_id: int, kullanici_id: int, moderator_id: int, sebep: str = ""
    ) -> int:
        tarih = datetime.now(UTC).isoformat()
        return await self.calistir(
            """
            INSERT INTO uyarilar (sunucu_id, kullanici_id, moderator_id, sebep, tarih)
            VALUES (?, ?, ?, ?, ?)
            """,
            (sunucu_id, kullanici_id, moderator_id, sebep, tarih),
        )

    async def uyarilari_getir(
        self, sunucu_id: int, kullanici_id: int, *, son_gun: int | None = None
    ) -> list[dict[str, Any]]:
        if son_gun is not None and son_gun > 0:
            esik = (datetime.now(UTC) - timedelta(days=son_gun)).isoformat()
            return await self.sorgu_hepsi(
                """
                SELECT * FROM uyarilar
                WHERE sunucu_id = ? AND kullanici_id = ? AND tarih >= ?
                ORDER BY id DESC
                """,
                (sunucu_id, kullanici_id, esik),
            )
        return await self.sorgu_hepsi(
            """
            SELECT * FROM uyarilar
            WHERE sunucu_id = ? AND kullanici_id = ?
            ORDER BY id DESC
            """,
            (sunucu_id, kullanici_id),
        )

    async def uyari_sil(self, sunucu_id: int, uyari_id: int) -> bool:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM uyarilar WHERE id = ? AND sunucu_id = ?",
                (uyari_id, sunucu_id),
            )
            await conn.commit()
            return imlec.rowcount > 0

    async def uyarilari_temizle(self, sunucu_id: int, kullanici_id: int) -> int:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM uyarilar WHERE sunucu_id = ? AND kullanici_id = ?",
                (sunucu_id, kullanici_id),
            )
            await conn.commit()
            return imlec.rowcount

    async def mod_log_ekle(
        self,
        sunucu_id: int,
        islem: str,
        hedef_id: int | None,
        moderator_id: int | None,
        sebep: str = "",
    ) -> int:
        tarih = datetime.now(UTC).isoformat()
        return await self.calistir(
            """
            INSERT INTO moderasyon_log (sunucu_id, islem, hedef_id, moderator_id, sebep, tarih)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (sunucu_id, islem, hedef_id, moderator_id, sebep, tarih),
        )

    async def mod_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM mod_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO mod_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM mod_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        veri = dict(satir or {"sunucu_id": sunucu_id})
        veri["ceza_merdiveni"] = _json_coz(veri.get("ceza_merdiveni_json"), [])
        veri["yasakli_kelimeler"] = _json_coz(veri.get("yasakli_kelimeler_json"), [])
        veri["muaf_roller"] = _json_coz(veri.get("muaf_roller_json"), [])
        veri["muaf_kanallar"] = _json_coz(veri.get("muaf_kanallar_json"), [])
        return veri

    async def mod_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.mod_ayar_getir(sunucu_id)
        donusum = {
            "ceza_merdiveni": "ceza_merdiveni_json",
            "yasakli_kelimeler": "yasakli_kelimeler_json",
            "muaf_roller": "muaf_roller_json",
            "muaf_kanallar": "muaf_kanallar_json",
        }
        izinli = {
            "log_kanal_id", "ceza_merdiveni_json", "davet_engelle",
            "yasakli_kelimeler_json", "spam_koruma", "spam_esik",
            "spam_pencere_sn", "muaf_roller_json", "muaf_kanallar_json",
        }
        guncel: dict[str, Any] = {}
        for anahtar, deger in alanlar.items():
            if anahtar in donusum:
                guncel[donusum[anahtar]] = _json_yaz(deger)
            elif anahtar in izinli:
                guncel[anahtar] = int(deger) if isinstance(deger, bool) else deger
        if guncel:
            set_sql = ", ".join(f"{k} = ?" for k in guncel)
            await self.calistir(
                f"UPDATE mod_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*guncel.values(), sunucu_id),
            )
        return await self.mod_ayar_getir(sunucu_id)

    # ── Denetim Kaydı (Audit Log) ──

    async def kayit_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM kayit_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO kayit_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM kayit_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        return satir or {"sunucu_id": sunucu_id}

    async def kayit_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.kayit_ayar_getir(sunucu_id)
        izinli = {
            "kanal_id", "mesaj_silme", "mesaj_duzenleme", "uye_giris_cikis",
            "ses_olaylari", "rol_kanal_olaylari", "moderasyon_olaylari",
        }
        temiz = {
            k: (int(v) if isinstance(v, bool) else v)
            for k, v in alanlar.items()
            if k in izinli
        }
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE kayit_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.kayit_ayar_getir(sunucu_id)

    # ── Karşılama, Otorol & Kalıcı Roller ──

    async def karsilama_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM karsilama_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO karsilama_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM karsilama_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        return satir or {"sunucu_id": sunucu_id}

    async def karsilama_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.karsilama_ayar_getir(sunucu_id)
        izinli = {
            "giris_kanal_id", "giris_mesaj", "cikis_kanal_id",
            "cikis_mesaj", "otorol_id", "kalici_roller_aktif",
        }
        temiz = {
            k: (int(v) if isinstance(v, bool) else v)
            for k, v in alanlar.items()
            if k in izinli
        }
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE karsilama_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.karsilama_ayar_getir(sunucu_id)

    async def kalici_roller_kaydet(
        self, sunucu_id: int, kullanici_id: int, rol_idleri: Sequence[int]
    ) -> None:
        await self.calistir(
            """
            INSERT INTO kalici_roller (sunucu_id, kullanici_id, rol_idleri_json, guncelleme)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(sunucu_id, kullanici_id) DO UPDATE SET
                rol_idleri_json = excluded.rol_idleri_json,
                guncelleme = excluded.guncelleme
            """,
            (sunucu_id, kullanici_id, _json_yaz([int(r) for r in rol_idleri]), time.time()),
        )

    async def kalici_roller_getir(self, sunucu_id: int, kullanici_id: int) -> list[int]:
        satir = await self.sorgu_tek(
            "SELECT rol_idleri_json FROM kalici_roller WHERE sunucu_id = ? AND kullanici_id = ?",
            (sunucu_id, kullanici_id),
        )
        if not satir:
            return []
        return [int(r) for r in _json_coz(satir["rol_idleri_json"], [])]

    async def kalici_roller_sil(self, sunucu_id: int, kullanici_id: int) -> None:
        await self.calistir(
            "DELETE FROM kalici_roller WHERE sunucu_id = ? AND kullanici_id = ?",
            (sunucu_id, kullanici_id),
        )

    # ── Rol Panelleri ──

    async def rol_paneli_kaydet(
        self,
        mesaj_id: int,
        sunucu_id: int,
        kanal_id: int,
        baslik: str,
        aciklama: str,
        tip: str,
        coklu_secim: bool,
        roller: list[dict[str, Any]],
    ) -> None:
        await self.calistir(
            """
            INSERT INTO rol_paneller
                (mesaj_id, sunucu_id, kanal_id, baslik, aciklama, tip, coklu_secim, roller_json, olusturma)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(mesaj_id) DO UPDATE SET
                baslik = excluded.baslik,
                aciklama = excluded.aciklama,
                tip = excluded.tip,
                coklu_secim = excluded.coklu_secim,
                roller_json = excluded.roller_json
            """,
            (
                mesaj_id, sunucu_id, kanal_id, baslik, aciklama,
                tip, int(coklu_secim), _json_yaz(roller), time.time(),
            ),
        )

    async def rol_paneli_getir(self, mesaj_id: int) -> dict[str, Any] | None:
        satir = await self.sorgu_tek(
            "SELECT * FROM rol_paneller WHERE mesaj_id = ?", (mesaj_id,)
        )
        if not satir:
            return None
        satir["roller"] = _json_coz(satir.get("roller_json"), [])
        return satir

    async def rol_paneli_sil(self, mesaj_id: int) -> None:
        await self.calistir("DELETE FROM rol_paneller WHERE mesaj_id = ?", (mesaj_id,))

    async def rol_panellerini_listele(self, sunucu_id: int | None = None) -> list[dict[str, Any]]:
        if sunucu_id is None:
            satirlar = await self.sorgu_hepsi("SELECT * FROM rol_paneller ORDER BY olusturma DESC")
        else:
            satirlar = await self.sorgu_hepsi(
                "SELECT * FROM rol_paneller WHERE sunucu_id = ? ORDER BY olusturma DESC",
                (sunucu_id,),
            )
        for s in satirlar:
            s["roller"] = _json_coz(s.get("roller_json"), [])
        return satirlar

    # ── Yapışkan Mesajlar (Sticky Messages) ──

    async def yapiskan_kaydet(
        self,
        kanal_id: int,
        sunucu_id: int,
        baslik: str,
        icerik: str,
        son_mesaj_id: int | None = None,
        aktif: bool = True,
    ) -> None:
        await self.calistir(
            """
            INSERT INTO yapiskan_mesajlar
                (kanal_id, sunucu_id, baslik, icerik, son_mesaj_id, aktif, guncelleme)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kanal_id) DO UPDATE SET
                baslik = excluded.baslik,
                icerik = excluded.icerik,
                son_mesaj_id = excluded.son_mesaj_id,
                aktif = excluded.aktif,
                guncelleme = excluded.guncelleme
            """,
            (kanal_id, sunucu_id, baslik, icerik, son_mesaj_id, int(aktif), time.time()),
        )

    async def yapiskan_getir(self, kanal_id: int) -> dict[str, Any] | None:
        return await self.sorgu_tek(
            "SELECT * FROM yapiskan_mesajlar WHERE kanal_id = ?", (kanal_id,)
        )

    async def yapiskan_son_mesaj_guncelle(self, kanal_id: int, son_mesaj_id: int) -> None:
        await self.calistir(
            "UPDATE yapiskan_mesajlar SET son_mesaj_id = ?, guncelleme = ? WHERE kanal_id = ?",
            (son_mesaj_id, time.time(), kanal_id),
        )

    async def yapiskan_sil(self, kanal_id: int) -> bool:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM yapiskan_mesajlar WHERE kanal_id = ?", (kanal_id,)
            )
            await conn.commit()
            return imlec.rowcount > 0

    async def yapiskanlari_listele(self, sunucu_id: int | None = None) -> list[dict[str, Any]]:
        if sunucu_id is None:
            return await self.sorgu_hepsi("SELECT * FROM yapiskan_mesajlar WHERE aktif = 1")
        return await self.sorgu_hepsi(
            "SELECT * FROM yapiskan_mesajlar WHERE sunucu_id = ? AND aktif = 1", (sunucu_id,)
        )

    # ── Çekilişler ──

    async def cekilis_olustur(
        self,
        sunucu_id: int,
        kanal_id: int,
        mesaj_id: int,
        odul: str,
        kazanan_sayisi: int,
        gerekli_rol_id: int | None,
        baslatan_id: int,
        bitis_ts: float,
    ) -> int:
        return await self.calistir(
            """
            INSERT INTO cekilisler
                (sunucu_id, kanal_id, mesaj_id, odul, kazanan_sayisi, gerekli_rol_id, baslatan_id, bitis_ts)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sunucu_id, kanal_id, mesaj_id, odul,
                kazanan_sayisi, gerekli_rol_id, baslatan_id, bitis_ts,
            ),
        )

    def _cekilis_coz(self, satir: dict[str, Any]) -> dict[str, Any]:
        satir["katilimcilar"] = [int(x) for x in _json_coz(satir.get("katilimcilar_json"), [])]
        satir["kazananlar"] = [int(x) for x in _json_coz(satir.get("kazananlar_json"), [])]
        return satir

    async def cekilis_getir(
        self, cekilis_id: int | None = None, *, mesaj_id: int | None = None
    ) -> dict[str, Any] | None:
        if mesaj_id is not None:
            satir = await self.sorgu_tek("SELECT * FROM cekilisler WHERE mesaj_id = ?", (mesaj_id,))
        elif cekilis_id is not None:
            satir = await self.sorgu_tek("SELECT * FROM cekilisler WHERE id = ?", (cekilis_id,))
        else:
            return None
        return self._cekilis_coz(satir) if satir else None

    async def aktif_cekilisleri_getir(self) -> list[dict[str, Any]]:
        satirlar = await self.sorgu_hepsi(
            "SELECT * FROM cekilisler WHERE bitti = 0 ORDER BY bitis_ts ASC"
        )
        return [self._cekilis_coz(s) for s in satirlar]

    async def cekilis_katilim_degistir(self, mesaj_id: int, kullanici_id: int) -> tuple[bool, int]:
        conn = await self.baglan()
        async with self._kilit:
            async with conn.execute(
                "SELECT katilimcilar_json FROM cekilisler WHERE mesaj_id = ? AND bitti = 0",
                (mesaj_id,),
            ) as imlec:
                satir = await imlec.fetchone()
            if satir is None:
                return (False, 0)
            katilimcilar: list[int] = [int(x) for x in _json_coz(satir["katilimcilar_json"], [])]
            if kullanici_id in katilimcilar:
                katilimcilar.remove(kullanici_id)
                katildi = False
            else:
                katilimcilar.append(kullanici_id)
                katildi = True
            await conn.execute(
                "UPDATE cekilisler SET katilimcilar_json = ? WHERE mesaj_id = ?",
                (_json_yaz(katilimcilar), mesaj_id),
            )
            await conn.commit()
            return (katildi, len(katilimcilar))

    async def cekilis_bitir(self, cekilis_id: int, kazananlar: Sequence[int]) -> None:
        await self.calistir(
            "UPDATE cekilisler SET bitti = 1, kazananlar_json = ? WHERE id = ?",
            (_json_yaz([int(k) for k in kazananlar]), cekilis_id),
        )

    # ── Hatırlatıcılar ──

    async def hatirlatici_ekle(
        self,
        sunucu_id: int | None,
        kanal_id: int,
        kullanici_id: int,
        mesaj: str,
        tetikleme_ts: float,
    ) -> int:
        return await self.calistir(
            """
            INSERT INTO hatirlaticilar (sunucu_id, kanal_id, kullanici_id, mesaj, tetikleme_ts)
            VALUES (?, ?, ?, ?, ?)
            """,
            (sunucu_id, kanal_id, kullanici_id, mesaj, tetikleme_ts),
        )

    async def vadesi_gelen_hatirlaticilar(
        self, simdi_ts: float | None = None
    ) -> list[dict[str, Any]]:
        esik = time.time() if simdi_ts is None else simdi_ts
        return await self.sorgu_hepsi(
            """
            SELECT * FROM hatirlaticilar
            WHERE tamamlandi = 0 AND tetikleme_ts <= ?
            ORDER BY tetikleme_ts ASC
            """,
            (esik,),
        )

    async def hatirlatici_tamamla(self, hatirlatici_id: int) -> None:
        await self.calistir(
            "UPDATE hatirlaticilar SET tamamlandi = 1 WHERE id = ?", (hatirlatici_id,)
        )

    async def kullanici_hatirlaticilari(self, kullanici_id: int) -> list[dict[str, Any]]:
        return await self.sorgu_hepsi(
            """
            SELECT * FROM hatirlaticilar
            WHERE kullanici_id = ? AND tamamlandi = 0
            ORDER BY tetikleme_ts ASC
            """,
            (kullanici_id,),
        )

    # ── Öneriler ──

    async def oneri_ekle(
        self, sunucu_id: int, kanal_id: int, mesaj_id: int, kullanici_id: int, icerik: str
    ) -> int:
        return await self.calistir(
            """
            INSERT INTO oneriler (sunucu_id, kanal_id, mesaj_id, kullanici_id, icerik, olusturma)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (sunucu_id, kanal_id, mesaj_id, kullanici_id, icerik, time.time()),
        )

    async def oneri_getir(self, mesaj_id: int) -> dict[str, Any] | None:
        satir = await self.sorgu_tek("SELECT * FROM oneriler WHERE mesaj_id = ?", (mesaj_id,))
        if not satir:
            return None
        satir["artilar"] = [int(x) for x in _json_coz(satir.get("artilar_json"), [])]
        satir["eksiler"] = [int(x) for x in _json_coz(satir.get("eksiler_json"), [])]
        return satir

    async def oneri_oy_ver(
        self, mesaj_id: int, kullanici_id: int, olumlu: bool
    ) -> tuple[int, int]:
        conn = await self.baglan()
        async with self._kilit:
            async with conn.execute(
                "SELECT artilar_json, eksiler_json FROM oneriler WHERE mesaj_id = ?",
                (mesaj_id,),
            ) as imlec:
                satir = await imlec.fetchone()
            if satir is None:
                return (0, 0)
            artilar: list[int] = [int(x) for x in _json_coz(satir["artilar_json"], [])]
            eksiler: list[int] = [int(x) for x in _json_coz(satir["eksiler_json"], [])]
            if olumlu:
                if kullanici_id in eksiler:
                    eksiler.remove(kullanici_id)
                if kullanici_id in artilar:
                    artilar.remove(kullanici_id)
                else:
                    artilar.append(kullanici_id)
            else:
                if kullanici_id in artilar:
                    artilar.remove(kullanici_id)
                if kullanici_id in eksiler:
                    eksiler.remove(kullanici_id)
                else:
                    eksiler.append(kullanici_id)
            await conn.execute(
                "UPDATE oneriler SET artilar_json = ?, eksiler_json = ? WHERE mesaj_id = ?",
                (_json_yaz(artilar), _json_yaz(eksiler), mesaj_id),
            )
            await conn.commit()
            return (len(artilar), len(eksiler))

    async def oneri_durum_guncelle(self, mesaj_id: int, durum: str) -> None:
        await self.calistir(
            "UPDATE oneriler SET durum = ? WHERE mesaj_id = ?", (durum, mesaj_id)
        )

    # ── Yayın & İçerik Takipleri ──

    async def takip_ekle(
        self,
        sunucu_id: int,
        kanal_id: int,
        platform: str,
        hedef_id: str,
        gorunen_ad: str,
        bildirim_mesaji: str = "",
    ) -> int:
        return await self.calistir(
            """
            INSERT INTO takipler
                (sunucu_id, kanal_id, platform, hedef_id, gorunen_ad, bildirim_mesaji)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(sunucu_id, platform, hedef_id) DO UPDATE SET
                kanal_id = excluded.kanal_id,
                gorunen_ad = excluded.gorunen_ad,
                bildirim_mesaji = excluded.bildirim_mesaji
            """,
            (
                sunucu_id, kanal_id, platform.lower(),
                hedef_id.strip(), gorunen_ad.strip(), bildirim_mesaji,
            ),
        )

    async def takip_sil(self, sunucu_id: int, platform: str, hedef_id: str) -> bool:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM takipler WHERE sunucu_id = ? AND platform = ? AND hedef_id = ?",
                (sunucu_id, platform.lower(), hedef_id.strip()),
            )
            await conn.commit()
            return imlec.rowcount > 0

    async def takipleri_listele(self, sunucu_id: int | None = None) -> list[dict[str, Any]]:
        if sunucu_id is None:
            return await self.sorgu_hepsi("SELECT * FROM takipler ORDER BY id ASC")
        return await self.sorgu_hepsi(
            "SELECT * FROM takipler WHERE sunucu_id = ? ORDER BY id ASC", (sunucu_id,)
        )

    async def takip_son_icerik_guncelle(
        self, takip_id: int, son_icerik_id: str, kontrol_ts: float | None = None
    ) -> None:
        await self.calistir(
            "UPDATE takipler SET son_icerik_id = ?, son_kontrol_ts = ? WHERE id = ?",
            (son_icerik_id, time.time() if kontrol_ts is None else kontrol_ts, takip_id),
        )

    # ── Aktivite XP & Seviye Rolleri ──

    async def xp_profil_getir(self, sunucu_id: int, kullanici_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM aktivite_xp WHERE sunucu_id = ? AND kullanici_id = ?",
            (sunucu_id, kullanici_id),
        )
        if satir is None:
            return {
                "sunucu_id": sunucu_id,
                "kullanici_id": kullanici_id,
                "xp": 0,
                "seviye": 1,
                "mesaj_sayisi": 0,
                "ses_dakika": 0,
                "son_mesaj_xp_ts": 0.0,
            }
        return satir

    async def xp_ekle(
        self,
        sunucu_id: int,
        kullanici_id: int,
        miktar: int,
        *,
        mesaj_mi: bool = False,
        ses_dakika: int = 0,
        son_mesaj_ts: float | None = None,
    ) -> dict[str, Any]:
        conn = await self.baglan()
        async with self._kilit:
            async with conn.execute(
                "SELECT * FROM aktivite_xp WHERE sunucu_id = ? AND kullanici_id = ?",
                (sunucu_id, kullanici_id),
            ) as imlec:
                mevcut = await imlec.fetchone()
            eski_xp = int(mevcut["xp"]) if mevcut else 0
            eski_seviye = int(mevcut["seviye"]) if mevcut else 1
            mesaj_sayisi = (int(mevcut["mesaj_sayisi"]) if mevcut else 0) + (1 if mesaj_mi else 0)
            toplam_ses = (int(mevcut["ses_dakika"]) if mevcut else 0) + max(0, ses_dakika)
            son_ts = (
                son_mesaj_ts
                if son_mesaj_ts is not None
                else (float(mevcut["son_mesaj_xp_ts"]) if mevcut else 0.0)
            )
            yeni_xp = max(0, eski_xp + miktar)
            yeni_seviye = xp_icin_seviye(yeni_xp)
            await conn.execute(
                """
                INSERT INTO aktivite_xp
                    (sunucu_id, kullanici_id, xp, seviye, mesaj_sayisi, ses_dakika, son_mesaj_xp_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sunucu_id, kullanici_id) DO UPDATE SET
                    xp = excluded.xp,
                    seviye = excluded.seviye,
                    mesaj_sayisi = excluded.mesaj_sayisi,
                    ses_dakika = excluded.ses_dakika,
                    son_mesaj_xp_ts = excluded.son_mesaj_xp_ts
                """,
                (sunucu_id, kullanici_id, yeni_xp, yeni_seviye, mesaj_sayisi, toplam_ses, son_ts),
            )
            await conn.commit()
            return {
                "xp": yeni_xp,
                "seviye": yeni_seviye,
                "eski_seviye": eski_seviye,
                "seviye_atladi": yeni_seviye > eski_seviye,
                "mesaj_sayisi": mesaj_sayisi,
                "ses_dakika": toplam_ses,
            }

    async def xp_siralama_getir(self, sunucu_id: int, limit: int = 10) -> list[dict[str, Any]]:
        return await self.sorgu_hepsi(
            """
            SELECT * FROM aktivite_xp
            WHERE sunucu_id = ?
            ORDER BY xp DESC
            LIMIT ?
            """,
            (sunucu_id, limit),
        )

    async def seviye_rolu_ayarla(self, sunucu_id: int, seviye: int, rol_id: int) -> None:
        await self.calistir(
            """
            INSERT INTO seviye_rolleri (sunucu_id, seviye, rol_id)
            VALUES (?, ?, ?)
            ON CONFLICT(sunucu_id, seviye) DO UPDATE SET rol_id = excluded.rol_id
            """,
            (sunucu_id, seviye, rol_id),
        )

    async def seviye_rollerini_getir(self, sunucu_id: int) -> list[dict[str, Any]]:
        return await self.sorgu_hepsi(
            "SELECT * FROM seviye_rolleri WHERE sunucu_id = ? ORDER BY seviye ASC",
            (sunucu_id,),
        )

    async def seviye_rolu_sil(self, sunucu_id: int, seviye: int) -> bool:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM seviye_rolleri WHERE sunucu_id = ? AND seviye = ?",
                (sunucu_id, seviye),
            )
            await conn.commit()
            return imlec.rowcount > 0

    async def ses_oturumu_kaydet(
        self,
        sunucu_id: int,
        kullanici_id: int,
        kanal_id: int,
        giris_ts: float,
        cikis_ts: float,
        sure_sn: int,
    ) -> None:
        await self.calistir(
            """
            INSERT INTO ses_aktivite (user_id, guild_id, kanal_id, giris_ts, cikis_ts, sure_sn)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (kullanici_id, sunucu_id, kanal_id, giris_ts, cikis_ts, sure_sn),
        )

    # ── Destek Talepleri ──

    async def destek_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM destek_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO destek_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM destek_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        veri = dict(satir or {"sunucu_id": sunucu_id})
        veri["kategoriler"] = _json_coz(veri.get("kategoriler_json"), [])
        return veri

    async def destek_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.destek_ayar_getir(sunucu_id)
        izinli = {
            "kategori_id", "yetkili_rol_id", "log_kanal_id",
            "panel_kanal_id", "panel_mesaj_id", "kategoriler_json",
        }
        temiz: dict[str, Any] = {}
        for k, v in alanlar.items():
            if k == "kategoriler":
                temiz["kategoriler_json"] = _json_yaz(v)
            elif k in izinli:
                temiz[k] = v
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE destek_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.destek_ayar_getir(sunucu_id)

    async def destek_talebi_ac(
        self,
        sunucu_id: int,
        kanal_id: int,
        acan_id: int,
        kategori: str = "genel",
        konu: str = "",
    ) -> int:
        return await self.calistir(
            """
            INSERT INTO destek_talepleri (sunucu_id, kanal_id, acan_id, kategori, konu, durum, acilis_ts)
            VALUES (?, ?, ?, ?, ?, 'acik', ?)
            """,
            (sunucu_id, kanal_id, acan_id, kategori, konu, time.time()),
        )

    async def destek_talebi_getir(self, kanal_id: int) -> dict[str, Any] | None:
        return await self.sorgu_tek(
            "SELECT * FROM destek_talepleri WHERE kanal_id = ?", (kanal_id,)
        )

    async def destek_talebi_devral(self, kanal_id: int, yetkili_id: int) -> None:
        await self.calistir(
            "UPDATE destek_talepleri SET devralan_id = ? WHERE kanal_id = ?",
            (yetkili_id, kanal_id),
        )

    async def destek_talebi_kapat(self, kanal_id: int) -> None:
        await self.calistir(
            "UPDATE destek_talepleri SET durum = 'kapali', kapanis_ts = ? WHERE kanal_id = ?",
            (time.time(), kanal_id),
        )

    async def kullanici_acik_talepleri(self, sunucu_id: int, acan_id: int) -> list[dict[str, Any]]:
        return await self.sorgu_hepsi(
            """
            SELECT * FROM destek_talepleri
            WHERE sunucu_id = ? AND acan_id = ? AND durum = 'acik'
            """,
            (sunucu_id, acan_id),
        )

    # ── Özel Ses Odaları ──

    async def ozel_oda_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM ozel_oda_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO ozel_oda_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM ozel_oda_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        return satir or {"sunucu_id": sunucu_id}

    async def ozel_oda_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.ozel_oda_ayar_getir(sunucu_id)
        izinli = {
            "aktif", "kategori_id", "hub_id", "panel_kanal_id", "panel_mesaj_id",
            "varsayilan_limit", "ad_sablonu", "bos_silme_suresi", "kisi_basi_oda", "gizlemeye_izin",
        }
        temiz = {
            k: (int(v) if isinstance(v, bool) else v)
            for k, v in alanlar.items()
            if k in izinli
        }
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE ozel_oda_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.ozel_oda_ayar_getir(sunucu_id)

    async def ozel_oda_kaydet(
        self,
        kanal_id: int,
        sunucu_id: int,
        sahip_id: int,
        *,
        kilitli: bool = False,
        gizli: bool = False,
        panel_mesaj_id: int | None = None,
    ) -> None:
        await self.calistir(
            """
            INSERT INTO ozel_odalar
                (kanal_id, sunucu_id, sahip_id, olusturma, kilitli, gizli, panel_mesaj_id)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kanal_id) DO UPDATE SET
                sahip_id = excluded.sahip_id,
                kilitli = excluded.kilitli,
                gizli = excluded.gizli,
                panel_mesaj_id = excluded.panel_mesaj_id
            """,
            (kanal_id, sunucu_id, sahip_id, time.time(), int(kilitli), int(gizli), panel_mesaj_id),
        )

    async def ozel_oda_getir(self, kanal_id: int) -> dict[str, Any] | None:
        return await self.sorgu_tek("SELECT * FROM ozel_odalar WHERE kanal_id = ?", (kanal_id,))

    async def ozel_oda_guncelle(self, kanal_id: int, **alanlar: Any) -> None:
        izinli = {"sahip_id", "kilitli", "gizli", "panel_mesaj_id"}
        temiz = {
            k: (int(v) if isinstance(v, bool) else v)
            for k, v in alanlar.items()
            if k in izinli
        }
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE ozel_odalar SET {set_sql} WHERE kanal_id = ?",
                (*temiz.values(), kanal_id),
            )

    async def ozel_oda_sil(self, kanal_id: int) -> None:
        await self.calistir("DELETE FROM ozel_odalar WHERE kanal_id = ?", (kanal_id,))

    async def sunucu_ozel_odalari(self, sunucu_id: int | None = None) -> list[dict[str, Any]]:
        if sunucu_id is None:
            return await self.sorgu_hepsi("SELECT * FROM ozel_odalar")
        return await self.sorgu_hepsi(
            "SELECT * FROM ozel_odalar WHERE sunucu_id = ?", (sunucu_id,)
        )

    async def kullanici_ozel_odasi(self, sunucu_id: int, sahip_id: int) -> dict[str, Any] | None:
        return await self.sorgu_tek(
            "SELECT * FROM ozel_odalar WHERE sunucu_id = ? AND sahip_id = ?",
            (sunucu_id, sahip_id),
        )

    # ── Müzik Ayarları & Çalma Listeleri ──

    async def muzik_ayar_getir(self, sunucu_id: int) -> dict[str, Any]:
        satir = await self.sorgu_tek(
            "SELECT * FROM muzik_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
        )
        if satir is None:
            await self.calistir(
                "INSERT OR IGNORE INTO muzik_ayarlar (sunucu_id) VALUES (?)", (sunucu_id,)
            )
            satir = await self.sorgu_tek(
                "SELECT * FROM muzik_ayarlar WHERE sunucu_id = ?", (sunucu_id,)
            )
        return satir or {
            "sunucu_id": sunucu_id,
            "dj_rol_id": None,
            "varsayilan_ses": 100,
            "bosta_zaman_asimi": 180,
            "mod_724_aktif": 0,
            "mod_724_ses_kanal_id": None,
            "mod_724_metin_kanal_id": None,
            "mod_724_radyo_tur": None,
            "istek_kanal_id": None,
        }

    async def muzik_ayar_guncelle(self, sunucu_id: int, **alanlar: Any) -> dict[str, Any]:
        await self.muzik_ayar_getir(sunucu_id)
        izinli = {
            "dj_rol_id",
            "varsayilan_ses",
            "son_ses",
            "bosta_zaman_asimi",
            "mod_724_aktif",
            "mod_724_ses_kanal_id",
            "mod_724_metin_kanal_id",
            "mod_724_radyo_tur",
            "istek_kanal_id",
        }
        temiz = {
            k: (int(v) if k == "mod_724_aktif" and isinstance(v, bool) else v)
            for k, v in alanlar.items()
            if k in izinli
        }
        if temiz:
            set_sql = ", ".join(f"{k} = ?" for k in temiz)
            await self.calistir(
                f"UPDATE muzik_ayarlar SET {set_sql} WHERE sunucu_id = ?",
                (*temiz.values(), sunucu_id),
            )
        return await self.muzik_ayar_getir(sunucu_id)

    async def muzik_tum_ozel_ayarlari_getir(self) -> list[dict[str, Any]]:
        """Başlangıç önbelleklemesi için 7/24 veya istek kanalı tanımlı tüm sunucuları döndürür."""
        return await self.sorgu_hepsi(
            """
            SELECT sunucu_id, mod_724_aktif, mod_724_ses_kanal_id,
                   mod_724_metin_kanal_id, mod_724_radyo_tur, istek_kanal_id
            FROM muzik_ayarlar
            WHERE mod_724_aktif = 1 OR istek_kanal_id IS NOT NULL
            """
        )

    async def favori_parca_ekle(
        self, kullanici_id: int, liste_adi: str, parca: dict[str, Any]
    ) -> tuple[bool, int]:
        """Parçayı kullanıcının favori listesine tekil olarak ekler: (eklendi_mi, toplam_adet)."""
        temiz_ad = (liste_adi or "Favoriler").strip()[:60] or "Favoriler"
        hedef_url = str(parca.get("url") or "").strip()
        hedef_baslik = str(parca.get("baslik") or "").strip()[:200]
        hedef_sorgu = str(parca.get("sorgu") or hedef_url or hedef_baslik).strip()
        hedef_sure = max(0, int(parca.get("sure") or 0))
        if not hedef_sorgu:
            return (False, 0)

        conn = await self.baglan()
        async with self._kilit:
            async with conn.execute(
                "SELECT id FROM muzik_calma_listeleri WHERE kullanici_id = ? AND lower(ad) = lower(?)",
                (kullanici_id, temiz_ad),
            ) as imlec:
                mevcut = await imlec.fetchone()
            if mevcut is not None:
                liste_id = int(mevcut["id"])
            else:
                imlec = await conn.execute(
                    "INSERT INTO muzik_calma_listeleri (kullanici_id, ad, olusturma) VALUES (?, ?, ?)",
                    (kullanici_id, temiz_ad, time.time()),
                )
                liste_id = int(imlec.lastrowid or 0)

            async with conn.execute(
                "SELECT COUNT(*) AS adet, COALESCE(MAX(sira), 0) AS maks_sira FROM muzik_calma_listesi_parcalari WHERE liste_id = ?",
                (liste_id,),
            ) as imlec:
                sayim = await imlec.fetchone()
            mevcut_adet = int(sayim["adet"] or 0) if sayim else 0
            maks_sira = int(sayim["maks_sira"] or 0) if sayim else 0

            if hedef_url:
                dup_sql = "SELECT 1 FROM muzik_calma_listesi_parcalari WHERE liste_id = ? AND (url = ? OR (baslik != '' AND lower(baslik) = lower(?))) LIMIT 1"
                dup_params: tuple[Any, ...] = (liste_id, hedef_url, hedef_baslik)
            else:
                dup_sql = "SELECT 1 FROM muzik_calma_listesi_parcalari WHERE liste_id = ? AND lower(baslik) = lower(?) LIMIT 1"
                dup_params = (liste_id, hedef_baslik)
            async with conn.execute(dup_sql, dup_params) as imlec:
                if await imlec.fetchone() is not None:
                    return (False, mevcut_adet)

            if mevcut_adet >= 200:
                return (False, mevcut_adet)

            await conn.execute(
                """
                INSERT INTO muzik_calma_listesi_parcalari
                    (liste_id, sira, sorgu, baslik, url, sure)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (liste_id, maks_sira + 1, hedef_sorgu, hedef_baslik, hedef_url, hedef_sure),
            )
            await conn.execute(
                "UPDATE muzik_calma_listeleri SET olusturma = ? WHERE id = ?",
                (time.time(), liste_id),
            )
            await conn.commit()
            return (True, mevcut_adet + 1)

    async def muzik_gecmis_ekle(
        self,
        sunucu_id: int,
        kullanici_id: int,
        parca_anahtar: str,
        baslik: str,
        sanatci: str = "",
        url: str = "",
        sure_ms: int = 0,
        *,
        oto_mu: bool = False,
    ) -> int:
        """Çalınan parçayı Server Music Wrapped geçmişine ekler; her 100 kayıtta 90 gün öncesini budar."""
        temiz_anahtar = (parca_anahtar or "").strip()[:160]
        temiz_baslik = (baslik or "").strip()[:200]
        if not sunucu_id or not temiz_anahtar or not temiz_baslik:
            return 0
        simdi = time.time()
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                """
                INSERT INTO muzik_gecmis
                    (sunucu_id, kullanici_id, parca_anahtar, baslik, sanatci, url, sure_ms, oto_mu, calinma_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(sunucu_id),
                    int(kullanici_id or 0),
                    temiz_anahtar,
                    temiz_baslik,
                    (sanatci or "").strip()[:120],
                    (url or "").strip()[:400],
                    max(0, int(sure_ms or 0)),
                    1 if oto_mu else 0,
                    simdi,
                ),
            )
            self._gecmis_ekleme_sayaci += 1
            if self._gecmis_ekleme_sayaci >= 100:
                self._gecmis_ekleme_sayaci = 0
                await conn.execute(
                    "DELETE FROM muzik_gecmis WHERE calinma_ts < ?",
                    (simdi - 90 * 86400,),
                )
            await conn.commit()
            return int(imlec.lastrowid or 0)

    async def muzik_ozet_getir(
        self,
        sunucu_id: int,
        *,
        gun: int | None = 30,
        kullanici_id: int | None = None,
    ) -> dict[str, Any]:
        """Sunucu veya kullanıcı bazlı Music Wrapped özet istatistiklerini döndürür."""
        kosullar = ["sunucu_id = ?"]
        params: list[Any] = [int(sunucu_id)]
        if gun is not None and gun > 0:
            kosullar.append("calinma_ts >= ?")
            params.append(time.time() - gun * 86400)
        if kullanici_id is not None and kullanici_id > 0:
            kosullar.append("kullanici_id = ?")
            params.append(int(kullanici_id))
        where_sql = " AND ".join(kosullar)

        genel = await self.sorgu_tek(
            f"""
            SELECT
                COUNT(*) AS toplam_calinma,
                COALESCE(SUM(sure_ms), 0) AS toplam_sure_ms,
                COUNT(DISTINCT parca_anahtar) AS benzersiz_parca,
                COALESCE(SUM(CASE WHEN oto_mu = 1 THEN 1 ELSE 0 END), 0) AS oto_calinma
            FROM muzik_gecmis
            WHERE {where_sql}
            """,
            params,
        ) or {}

        ust_parcalar = await self.sorgu_hepsi(
            f"""
            SELECT
                parca_anahtar,
                MAX(baslik) AS baslik,
                MAX(sanatci) AS sanatci,
                MAX(url) AS url,
                COUNT(*) AS adet
            FROM muzik_gecmis
            WHERE {where_sql}
            GROUP BY parca_anahtar
            ORDER BY adet DESC, MAX(calinma_ts) DESC
            LIMIT 5
            """,
            params,
        )

        ust_sanatcilar = await self.sorgu_hepsi(
            f"""
            SELECT
                sanatci,
                COUNT(*) AS adet
            FROM muzik_gecmis
            WHERE {where_sql}
              AND TRIM(sanatci) != ''
              AND lower(TRIM(sanatci)) NOT IN ('unknown artist', 'bilinmeyen sanatci', 'bilinmeyen sanatçı')
            GROUP BY lower(TRIM(sanatci))
            ORDER BY adet DESC
            LIMIT 5
            """,
            params,
        )

        ust_djler: list[dict[str, Any]] = []
        if kullanici_id is None:
            ust_djler = await self.sorgu_hepsi(
                f"""
                SELECT
                    kullanici_id,
                    COUNT(*) AS adet,
                    COALESCE(SUM(sure_ms), 0) AS toplam_ms
                FROM muzik_gecmis
                WHERE {where_sql} AND kullanici_id > 0 AND oto_mu = 0
                GROUP BY kullanici_id
                ORDER BY adet DESC
                LIMIT 5
                """,
                params,
            )

        return {
            "toplam_calinma": int(genel.get("toplam_calinma") or 0),
            "toplam_sure_ms": int(genel.get("toplam_sure_ms") or 0),
            "benzersiz_parca": int(genel.get("benzersiz_parca") or 0),
            "oto_calinma": int(genel.get("oto_calinma") or 0),
            "ust_parcalar": ust_parcalar,
            "ust_sanatcilar": ust_sanatcilar,
            "ust_djler": ust_djler,
        }

    async def calma_listesi_kaydet(
        self, kullanici_id: int, ad: str, parcalar: Sequence[dict[str, Any]]
    ) -> int:
        temiz_ad = ad.strip()[:60]
        conn = await self.baglan()
        async with self._kilit:
            async with conn.execute(
                "SELECT id FROM muzik_calma_listeleri WHERE kullanici_id = ? AND lower(ad) = lower(?)",
                (kullanici_id, temiz_ad),
            ) as imlec:
                mevcut = await imlec.fetchone()
            if mevcut is not None:
                liste_id = int(mevcut["id"])
                await conn.execute(
                    "UPDATE muzik_calma_listeleri SET ad = ?, olusturma = ? WHERE id = ?",
                    (temiz_ad, time.time(), liste_id),
                )
                await conn.execute(
                    "DELETE FROM muzik_calma_listesi_parcalari WHERE liste_id = ?",
                    (liste_id,),
                )
            else:
                imlec = await conn.execute(
                    "INSERT INTO muzik_calma_listeleri (kullanici_id, ad, olusturma) VALUES (?, ?, ?)",
                    (kullanici_id, temiz_ad, time.time()),
                )
                liste_id = int(imlec.lastrowid or 0)

            satirlar = [
                (
                    liste_id,
                    sira,
                    str(p.get("sorgu") or p.get("url") or p.get("baslik") or ""),
                    str(p.get("baslik") or "")[:200],
                    str(p.get("url") or ""),
                    int(p.get("sure") or 0),
                )
                for sira, p in enumerate(parcalar, start=1)
            ]
            if satirlar:
                await conn.executemany(
                    """
                    INSERT INTO muzik_calma_listesi_parcalari
                        (liste_id, sira, sorgu, baslik, url, sure)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    satirlar,
                )
            await conn.commit()
            return liste_id

    async def calma_listesi_getir(self, kullanici_id: int, ad: str) -> dict[str, Any] | None:
        liste = await self.sorgu_tek(
            "SELECT * FROM muzik_calma_listeleri WHERE kullanici_id = ? AND lower(ad) = lower(?)",
            (kullanici_id, ad.strip()),
        )
        if not liste:
            return None
        liste["parcalar"] = await self.sorgu_hepsi(
            "SELECT * FROM muzik_calma_listesi_parcalari WHERE liste_id = ? ORDER BY sira ASC",
            (liste["id"],),
        )
        return liste

    async def calma_listelerini_listele(self, kullanici_id: int) -> list[dict[str, Any]]:
        return await self.sorgu_hepsi(
            """
            SELECT l.id, l.ad, l.olusturma, COUNT(p.id) AS parca_sayisi
            FROM muzik_calma_listeleri l
            LEFT JOIN muzik_calma_listesi_parcalari p ON p.liste_id = l.id
            WHERE l.kullanici_id = ?
            GROUP BY l.id
            ORDER BY l.olusturma DESC
            """,
            (kullanici_id,),
        )

    async def calma_listesi_sil(self, kullanici_id: int, ad: str) -> bool:
        conn = await self.baglan()
        async with self._kilit:
            imlec = await conn.execute(
                "DELETE FROM muzik_calma_listeleri WHERE kullanici_id = ? AND lower(ad) = lower(?)",
                (kullanici_id, ad.strip()),
            )
            await conn.commit()
            return imlec.rowcount > 0

    # ── Müzik Oturum Kalıcılığı (Zero-Drop Self-Healing) ──

    async def muzik_oturum_kaydet(
        self,
        guild_id: int,
        ses_kanali_id: int,
        metin_kanal_id: int | None,
        veri: dict[str, object],
    ) -> None:
        await self.calistir(
            """
            INSERT INTO muzik_oturumlari
                (guild_id, ses_kanali_id, metin_kanal_id, veri_json, guncelleme_ts)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id) DO UPDATE SET
                ses_kanali_id = excluded.ses_kanali_id,
                metin_kanal_id = excluded.metin_kanal_id,
                veri_json = excluded.veri_json,
                guncelleme_ts = excluded.guncelleme_ts
            """,
            (
                int(guild_id),
                int(ses_kanali_id),
                int(metin_kanal_id) if metin_kanal_id is not None else None,
                _json_yaz(veri),
                time.time(),
            ),
        )

    async def muzik_oturum_sil(self, guild_id: int) -> None:
        await self.calistir(
            "DELETE FROM muzik_oturumlari WHERE guild_id = ?",
            (int(guild_id),),
        )

    async def muzik_oturumlari_getir(
        self, azami_yas_sn: float = 600.0
    ) -> list[dict[str, object]]:
        esik = time.time() - float(azami_yas_sn)
        conn = await self.baglan()
        async with self._kilit:
            await conn.execute(
                "DELETE FROM muzik_oturumlari WHERE guncelleme_ts < ?",
                (esik,),
            )
            await conn.commit()
            async with conn.execute(
                """
                SELECT guild_id, ses_kanali_id, metin_kanal_id, veri_json, guncelleme_ts
                FROM muzik_oturumlari
                WHERE guncelleme_ts >= ?
                ORDER BY guncelleme_ts DESC
                """,
                (esik,),
            ) as imlec:
                satirlar = await imlec.fetchall()

        sonuc: list[dict[str, object]] = []
        for satir in satirlar:
            cozulen = _json_coz(satir["veri_json"], {})
            veri_dict: dict[str, object] = cozulen if isinstance(cozulen, dict) else {}
            sonuc.append(
                {
                    "guild_id": int(satir["guild_id"]),
                    "ses_kanali_id": int(satir["ses_kanali_id"]),
                    "metin_kanal_id": (
                        int(satir["metin_kanal_id"])
                        if satir["metin_kanal_id"] is not None
                        else None
                    ),
                    "veri": veri_dict,
                    "guncelleme_ts": float(satir["guncelleme_ts"]),
                }
            )
        return sonuc


# Uygulama geneli tekil veritabanı örneği
db = Veritabani()


async def veritabanini_kur() -> dict[str, Any]:
    """Ana veritabanını başlatır ve migrasyonları çalıştırır."""
    return await db.kur()
