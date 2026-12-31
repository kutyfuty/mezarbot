"""MezarBot v2 — Çevrimdışı müzik motoru, arama/öneri, akış vekili ve cilalama testleri.

Hem standart `python -m unittest tests/test_v2_music.py` hem de `pytest` ile çalışır.
Canlı Lavalink testi yalnızca `MEZAR_LIVE_TESTS=1` olduğunda çalışır.
"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import aiohttp
from aiohttp import web
from aiohttp.client_exceptions import ClientConnectionResetError
import discord
import wavelink

from cogs.durum_rotator import TR_DURUMLAR, DurumRotator
from cogs.muzik.arama import (
    ARAMA_ON_EKLERI,
    ONERI_MAX_SURE_MS,
    OTOMATIK_TAMAMLAMA_TOPLAM_SURE_SN,
    OtomatikTamamlamaOnbellek,
    ParcaBilgisi,
    _muzik_disi_isaretleri_bul,
    _varyant_isaretleri_bul,
    baslik_anahtari,
    benzer_parca_oner,
    deezer_parca_eslestir,
    en_iyi_parca_sec,
    eslesme_uygun_mu,
    hedef_parca_sec,
    isrc_veya_studyo_ara,
    muzik_disi_mi,
    parca_ara,
    parca_bilgisi_cikar,
    sorgu_temizle,
    url_mi,
    url_temizle,
    youtube_oembed_coz,
)
from cogs.muzik.cog import (
    ARDISIK_AKIS_HATA_ESIGI,
    DM_UYARI_SOGUMA_SN,
    MezarOynatici,
    MuzikCog,
    _dugum_canli_mi,
    _parca_serilestir,
)
import database
from database import Veritabani
from cogs.muzik.deezer import (
    DeezerParca,
    deezer_kisa_link_coz,
    deezer_url_coz,
    deezer_url_mi,
)
from cogs.muzik.panel import PanelYoneticisi, SimdiCaliyorGorunumu, sira_karti_olustur, tekrar_etiketi
from cogs.muzik.yt_akisi import (
    KASA_MAKS_BAYT,
    KASA_MIN_BOS_DISK_BAYT,
    UrlMedyaBilgisi,
    YerelYtAkisSunucusu,
    guvenli_genel_url_mi,
    youtube_video_id_cikar,
)
from cogs.yardim import HIZLI_CALISTIRILABILIR, YardimMenu, _parametre_ornegi
from dil import aktif_dil, dil_zorla
from utils.timeparse import sure_bicimle, sure_coz, zaman_damgasi_bicimle
from yapilandirma import LAVALINK_URI, lavalink_parolasi_oku

_UT_GECICI_DIZIN: str | None = None


def _ut_tekil_db_sifirla(yeni_yol: str | None = None) -> None:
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


def setUpModule() -> None:
    global _UT_GECICI_DIZIN
    _UT_GECICI_DIZIN = tempfile.mkdtemp(prefix="mezarbot_ut_")
    _ut_tekil_db_sifirla(os.path.join(_UT_GECICI_DIZIN, "singleton_ut.db"))


def tearDownModule() -> None:
    global _UT_GECICI_DIZIN
    _ut_tekil_db_sifirla()
    if _UT_GECICI_DIZIN is not None:
        shutil.rmtree(_UT_GECICI_DIZIN, ignore_errors=True)
        _UT_GECICI_DIZIN = None


def _bos_port_bul() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _sahte_parca(
    *,
    title: str = "Test Track",
    author: str = "Test Artist",
    length: int = 180_000,
    uri: str = "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    identifier: str = "dQw4w9WgXcQ",
    is_stream: bool = False,
    artwork: str | None = None,
    extras: object = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        title=title,
        author=author,
        length=length,
        uri=uri,
        identifier=identifier,
        is_stream=is_stream,
        artwork=artwork,
        extras=extras,
    )


class _LogYakalayici(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.kayitlar: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.kayitlar.append(record)


class TestUrlVeArama(unittest.TestCase):
    def test_url_detection(self) -> None:
        self.assertTrue(url_mi("https://www.youtube.com/watch?v=dQw4w9WgXcQ"))
        self.assertTrue(url_mi("https://open.spotify.com/track/12345"))
        self.assertFalse(url_mi("Ceza Yerli Plaka"))
        self.assertFalse(url_mi("https://example.com extra words"))
        self.assertFalse(url_mi(""))

    def test_url_temizle_strips_radio_mix_and_preserves_playlist(self) -> None:
        # Mix / Radio RD*
        self.assertEqual(
            url_temizle("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDdQw4w9WgXcQ&start_radio=1"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )
        self.assertEqual(
            url_temizle("https://music.youtube.com/watch?v=K-l1Z-GDVWY&list=RDAMVMK-l1Z-GDVWY"),
            "https://www.youtube.com/watch?v=K-l1Z-GDVWY",
        )
        # LM, WL, LL, start_radio=1
        for liste in ("LM", "WL", "LL"):
            self.assertEqual(
                url_temizle(f"https://www.youtube.com/watch?v=b4iVv91Z6lY&list={liste}"),
                "https://www.youtube.com/watch?v=b4iVv91Z6lY",
            )
        self.assertEqual(
            url_temizle("https://www.youtube.com/watch?v=b4iVv91Z6lY&start_radio=1"),
            "https://www.youtube.com/watch?v=b4iVv91Z6lY",
        )
        # youtu.be (plain + radio list stripped)
        self.assertEqual(
            url_temizle("https://youtu.be/VndAELY4uxY?si=abc123&list=PLrealPlaylist"),
            "https://www.youtube.com/watch?v=VndAELY4uxY",
        )
        # shorts / embed / live
        self.assertEqual(
            url_temizle("https://www.youtube.com/shorts/XSafAp9sDAA?feature=share"),
            "https://www.youtube.com/watch?v=XSafAp9sDAA",
        )
        self.assertEqual(
            url_temizle("https://www.youtube.com/embed/XSafAp9sDAA"),
            "https://www.youtube.com/watch?v=XSafAp9sDAA",
        )
        self.assertEqual(
            url_temizle("https://m.youtube.com/live/XSafAp9sDAA?si=xyz"),
            "https://www.youtube.com/watch?v=XSafAp9sDAA",
        )
        # Real PL* playlist MUST be preserved
        self.assertEqual(
            url_temizle("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234567890abcdef&index=3"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1234567890abcdef",
        )
        # Non-YT URL preserved untouched
        spotify = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"
        self.assertEqual(url_temizle(spotify), spotify)

    def test_sorgu_temizle(self) -> None:
        self.assertEqual(
            sorgu_temizle("Kriminal (Official Video) [4K]", "UZI - Topic"),
            "Kriminal UZI",
        )
        self.assertEqual(
            sorgu_temizle("UZI - Hızlı Sokaklar [Lyrics] ❌", "UZI - Topic"),
            "UZI - Hızlı Sokaklar",
        )
        self.assertEqual(
            sorgu_temizle("e yaani hani (Audio)", "Sanatçı"),
            "e yaani hani Sanatçı",
        )

    def test_eslesme_uygun_mu_rejections_and_acceptances(self) -> None:
        # Reject wrong songs
        self.assertFalse(
            eslesme_uygun_mu(
                "Casablanca", "Bertie Higgins", 270_000,
                "Marrakesh", "Other Artist", 200_000,
            )
        )
        self.assertFalse(
            eslesme_uygun_mu(
                "MLBB Best Fanny Montage 2024", "GamerChannel", 180_000,
                "Fanny", "Indie Band", 185_000,
            )
        )
        # Reject huge duration mismatch
        self.assertFalse(
            eslesme_uygun_mu(
                "Kriminal", "UZI", 360_000,
                "Kriminal", "UZI", 180_000,
            )
        )
        # Reject empty/noise title
        self.assertFalse(
            eslesme_uygun_mu("(Official Video)", "Artist", 180_000, "Kriminal", "UZI", 180_000)
        )
        # Accept valid matches
        self.assertTrue(
            eslesme_uygun_mu(
                "Kriminal (Official Music Video)", "UZI", 146_000,
                "Kriminal", "UZI - Topic", 144_000,
            )
        )
        self.assertTrue(
            eslesme_uygun_mu(
                "Chase Atlantic - SWIM (Official Audio)", "Chase Atlantic", 228_000,
                "SWIM", "Chase Atlantic - Topic", 226_000,
            )
        )
        self.assertTrue(
            eslesme_uygun_mu(
                "e yaani hani (Lyrics)", "Sanatçı", 172_000,
                "e yaani hani", "Sanatçı - Topic", 170_000,
            )
        )

    def test_baslik_anahtari_duplicate_detection(self) -> None:
        varyasyonlar = [
            "Hızlı Sokaklar",
            "UZI - Hızlı Sokaklar (Official Video)",
            "Hızlı Sokaklar - Topic",
            "Hızlı Sokaklar [Lyrics]",
            "hizli sokaklar!",
        ]
        anahtarlar = {baslik_anahtari(v) for v in varyasyonlar}
        self.assertEqual(anahtarlar, {"hizli sokaklar"})
        self.assertNotEqual(baslik_anahtari("Hızlı Sokaklar 2.0"), "hizli sokaklar")
        # Feat stripping must collapse duplicates like "Struggles & Pains (feat. Dearson)"
        self.assertEqual(
            baslik_anahtari("Struggles & Pains"),
            baslik_anahtari("Struggles & Pains (feat. Dearson)"),
        )
        self.assertEqual(
            baslik_anahtari("Struggles & Pains"),
            baslik_anahtari("Struggles & Pains ft. Dearson"),
        )

    def test_varyant_isaretleri_catches_mix_and_edit_drift(self) -> None:
        for ornek in (
            "Two Aladins (Extended Mix)",
            "You Won't Forget About Me 2010 (Bellatrax Dub Mix)",
            "Money for Nothing (Frank Eikam Radio Edit)",
            "Medicine (Crew 7 Edit)",
            "Afro mix",
            "Track Name (Club Mix)",
            "Song (VIP Mix)",
            "Hit (Rework)",
        ):
            with self.subTest(ornek=ornek):
                self.assertTrue(_varyant_isaretleri_bul(ornek), f"Missed variant: {ornek}")
        # Clean studio titles must stay clean
        for temiz in ("CUKKA CUKKA", "Fight Kulüp", "Struggles & Pains (feat. Dearson)", "Swim"):
            with self.subTest(temiz=temiz):
                self.assertEqual(_varyant_isaretleri_bul(temiz), set())

    def test_muzik_disi_isaretleri_and_extra_variants(self) -> None:
        yakalanacaklar = (
            "Lamine Yamal - Football is easy for him",
            "Baby Dance - Scooby Doo Pa Pa (Music Video 4k HD)",
            "Valorant Insane Montage",
            "Podcast #42 Interview",
            "Top 10 Best Goals 2026",
            "Piano Tutorial",
            "Song Reaction",
            "1 Hour Looped",
        )
        for ornek in yakalanacaklar:
            with self.subTest(ornek=ornek):
                self.assertTrue(
                    _muzik_disi_isaretleri_bul(ornek) or _varyant_isaretleri_bul(ornek),
                    f"Missed non-music/variant filter: {ornek}",
                )
        for temiz in (
            "LEONIDAS - CLANDESTINA (ORIGINAL MIX)",
            "Bailando - Reggaeton Latino",
            "Pepas",
            "CUKKA CUKKA",
            "Fight Kulüp",
        ):
            with self.subTest(temiz=temiz):
                self.assertEqual(_muzik_disi_isaretleri_bul(temiz), set())
                self.assertEqual(_varyant_isaretleri_bul(temiz), set())

    def test_en_iyi_parca_sec_blocks_non_music_unless_requested(self) -> None:
        adaylar = [
            _sahte_parca(title="Lamine Yamal - Football is easy for him", author="SportsHD", length=190_000, identifier="sp111111111"),
            _sahte_parca(title="Song Reaction & Review", author="Reactor", length=200_000, identifier="rc222222222"),
            _sahte_parca(title="Valorant Montage", author="Gamer", length=185_000, identifier="vl333333333"),
            _sahte_parca(title="Mi Gente", author="J Balvin - Topic", length=186_000, identifier="jg444444444"),
        ]
        secilen = en_iyi_parca_sec(adaylar, "Mi Gente")
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "jg444444444")

        montaj_adaylar = [
            _sahte_parca(title="Valorant Montage", author="Gamer", length=185_000, identifier="vl333333333"),
            _sahte_parca(title="Valorant Theme", author="Riot Games", length=185_000, identifier="rg555555555"),
        ]
        montaj_secilen = en_iyi_parca_sec(montaj_adaylar, "Valorant Montage")
        self.assertIsNotNone(montaj_secilen)
        self.assertEqual(montaj_secilen.identifier, "vl333333333")

        futbol_adaylar = [
            _sahte_parca(title="Football Highlights 2026", author="SportsHD", length=210_000, identifier="fh666666666"),
            _sahte_parca(title="World Anthem", author="Band", length=200_000, identifier="wa777777777"),
        ]
        futbol_secilen = en_iyi_parca_sec(futbol_adaylar, "Football Highlights")
        self.assertIsNotNone(futbol_secilen)
        self.assertEqual(futbol_secilen.identifier, "fh666666666")

    def test_parca_bilgisi_cikar_proxy_scrub_and_extras_types(self) -> None:
        vid = "K-l1Z-GDVWY"
        proxy_url = f"http://127.0.0.1:2339/stream/{vid}.webm?t=secret-token"

        # 1. ExtrasNamespace (real Wavelink object)
        ns = wavelink.ExtrasNamespace(
            {
                "asil_baslik": "Kriminal",
                "asil_sanatci": "UZI",
                "asil_sure_ms": 146_381,
                "asil_id": vid,
                "asil_kapak": "https://cdn.example.com/kriminal.jpg",
            }
        )
        parca_ns = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            length=0,
            uri=proxy_url,
            identifier=proxy_url,
            is_stream=True,
            artwork=None,
            extras=ns,
        )
        bilgi_ns = parca_bilgisi_cikar(parca_ns)
        self.assertIsInstance(bilgi_ns, ParcaBilgisi)
        self.assertEqual(bilgi_ns.baslik, "Kriminal")
        self.assertEqual(bilgi_ns.sanatci, "UZI")
        self.assertEqual(bilgi_ns.url, f"https://www.youtube.com/watch?v={vid}")
        self.assertNotIn("127.0.0.1", bilgi_ns.url)
        self.assertNotIn("secret-token", bilgi_ns.url)
        self.assertEqual(bilgi_ns.sure_ms, 146_381)
        self.assertFalse(bilgi_ns.canli_mi)
        self.assertEqual(bilgi_ns.asil_id, vid)
        self.assertEqual(bilgi_ns.kapak_url, "https://cdn.example.com/kriminal.jpg")

        # 2. Plain dict extras + YouTube HQ thumb fallback when asil_kapak/artwork missing
        parca_dict = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            length=0,
            uri="http://localhost:2339/stream/VndAELY4uxY.webm?t=tok",
            identifier="VndAELY4uxY",
            is_stream=True,
            artwork="http://127.0.0.1:2339/cover.jpg",
            extras={"asil_baslik": "Yerli Plaka", "asil_sanatci": "Ceza"},
        )
        bilgi_dict = parca_bilgisi_cikar(parca_dict)
        self.assertEqual(bilgi_dict.baslik, "Yerli Plaka")
        self.assertEqual(bilgi_dict.sanatci, "Ceza")
        self.assertEqual(bilgi_dict.url, "https://www.youtube.com/watch?v=VndAELY4uxY")
        self.assertEqual(bilgi_dict.kapak_url, "https://i.ytimg.com/vi/VndAELY4uxY/hqdefault.jpg")
        self.assertTrue(bilgi_dict.canli_mi)

        # 3. Proxy URL without any valid YT ID -> empty url & empty kapak_url
        parca_anon = _sahte_parca(
            title="Local Audio",
            author="Local",
            uri="http://127.0.0.1:2339/stream/invalid.webm?t=tok",
            identifier="bad-id",
            artwork=None,
            extras=None,
        )
        bilgi_anon = parca_bilgisi_cikar(parca_anon)
        self.assertEqual(bilgi_anon.url, "")
        self.assertEqual(bilgi_anon.kapak_url, "")

        # 4. Spotify non-YT URL preserved untouched
        sp_url = "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC"
        parca_sp = _sahte_parca(
            title="Never Gonna Give You Up",
            author="Rick Astley",
            uri=sp_url,
            identifier="4uLU6hMCjMI75M1A2tKUQC",
            artwork="https://i.scdn.co/image/abc",
            extras={},
        )
        bilgi_sp = parca_bilgisi_cikar(parca_sp)
        self.assertEqual(bilgi_sp.url, sp_url)
        self.assertEqual(bilgi_sp.kapak_url, "https://i.scdn.co/image/abc")


class TestYoutubeVideoIdCikar(unittest.TestCase):
    def test_valid_shapes_and_raw_id(self) -> None:
        gecerli = [
            ("dQw4w9WgXcQ", "dQw4w9WgXcQ"),
            ("K-l1Z-GDVWY", "K-l1Z-GDVWY"),
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RD1", "dQw4w9WgXcQ"),
            ("https://m.youtube.com/watch?v=b4iVv91Z6lY", "b4iVv91Z6lY"),
            ("https://music.youtube.com/watch?v=VndAELY4uxY&si=abc", "VndAELY4uxY"),
            ("https://youtu.be/XSafAp9sDAA?t=42", "XSafAp9sDAA"),
            ("https://www.youtube.com/shorts/XSafAp9sDAA", "XSafAp9sDAA"),
            ("https://www.youtube.com/embed/XSafAp9sDAA", "XSafAp9sDAA"),
            ("https://www.youtube-nocookie.com/embed/XSafAp9sDAA", "XSafAp9sDAA"),
            ("https://www.youtube.com/live/XSafAp9sDAA", "XSafAp9sDAA"),
            ("youtu.be/K-l1Z-GDVWY", "K-l1Z-GDVWY"),
            ("youtube.com/watch?v=K-l1Z-GDVWY", "K-l1Z-GDVWY"),
        ]
        for girdi, beklenen in gecerli:
            with self.subTest(girdi=girdi):
                self.assertEqual(youtube_video_id_cikar(girdi), beklenen)

    def test_invalid_inputs_rejected(self) -> None:
        gecersiz = [
            None,
            "",
            "   ",
            "short",
            "toolong123456",
            "bad!char$12",
            "https://example.com/watch?v=dQw4w9WgXcQ",
            "https://www.youtube.com/watch?list=PL1234567890",
            "https://www.youtube.com/playlist?list=PL1234567890",
            "https://youtu.be/bad",
        ]
        for girdi in gecersiz:
            with self.subTest(girdi=girdi):
                self.assertIsNone(youtube_video_id_cikar(girdi))


class TestTimeparse(unittest.TestCase):
    def test_sure_coz_and_bicimle(self) -> None:
        self.assertEqual(sure_coz("30sn", dil="tr"), 30)
        self.assertEqual(sure_coz("1sa 30dk", dil="tr"), 5400)
        self.assertEqual(sure_coz("1h", dil="tr"), 604800)
        self.assertEqual(sure_coz("1h", dil="en"), 3600)
        self.assertEqual(sure_coz("1h30m", dil="en"), 5400)
        self.assertIsNone(sure_coz("invalid", dil="tr"))
        self.assertIsNone(sure_coz("0m", dil="en"))
        self.assertIsNone(sure_coz("2h", dil="en", azami_sn=3600))
        self.assertEqual(sure_bicimle(3665, dil="tr"), "1 saat 1 dk")
        self.assertEqual(sure_bicimle(3665, dil="en"), "1h 1m")

    def test_zaman_damgasi_bicimle(self) -> None:
        self.assertEqual(zaman_damgasi_bicimle(90_000, milisaniye=True, dil="tr"), "1:30")
        self.assertEqual(zaman_damgasi_bicimle(3_661_000, milisaniye=True, dil="en"), "1:01:01")
        self.assertEqual(zaman_damgasi_bicimle(0, canli=True, dil="tr"), "CANLI")
        self.assertEqual(zaman_damgasi_bicimle(0, canli=True, dil="en"), "LIVE")
        self.assertEqual(zaman_damgasi_bicimle(None, dil="tr"), "0:00")


class TestAsyncAramaVePanel(unittest.IsolatedAsyncioTestCase):
    async def test_parca_ara_fallback_chain(self) -> None:
        sahte = _sahte_parca(title="Yerli Plaka", author="Ceza", length=240_000, uri="https://youtu.be/abc12345678")
        denenen: list[str | None] = []

        async def sahte_search(sorgu: str, *, source=None):
            denenen.append(source)
            if source == ARAMA_ON_EKLERI[0]:
                raise TimeoutError("first source slow")
            if source == ARAMA_ON_EKLERI[1]:
                return []
            if source == ARAMA_ON_EKLERI[2]:
                return [sahte]
            return []

        with patch.object(wavelink.Playable, "search", side_effect=sahte_search):
            sonuc = await parca_ara("Ceza Yerli Plaka")

        self.assertEqual(denenen, list(ARAMA_ON_EKLERI))
        self.assertEqual(sonuc, [sahte])

    async def test_benzer_parca_oner_anchored_yt_radio_and_bounds(self) -> None:
        capa = _sahte_parca(
            title="CUKKA CUKKA",
            author="Lvbel C5 - Topic",
            identifier="CCCCCCCCCCC",
            uri="https://www.youtube.com/watch?v=CCCCCCCCCCC",
        )
        son = _sahte_parca(
            title="Hızlı Sokaklar",
            author="UZI - Topic",
            identifier="AAAAAAAAAAA",
            uri="https://www.youtube.com/watch?v=AAAAAAAAAAA",
        )
        adaylar = [
            # Same title with different video ID -> MUST be rejected
            _sahte_parca(title="UZI - Hızlı Sokaklar (Official Video)", author="UZI", length=180_000, identifier="BBBBBBBBBBB"),
            # Feat duplicate -> rejected
            _sahte_parca(title="Hızlı Sokaklar (feat. Guest)", author="UZI", length=180_000, identifier="HHHHHHHHHHH"),
            # Too short (< 90s) -> rejected
            _sahte_parca(title="Kısa İntro", author="UZI", length=89_999, identifier="DDDDDDDDDDD"),
            # Variant mixes / edits -> rejected
            _sahte_parca(title="Yeni Şarkı 2.0 (Remix)", author="UZI", length=180_000, identifier="GGGGGGGGGGG"),
            _sahte_parca(title="Two Aladins (Extended Mix)", author="DJ", length=220_000, identifier="IIIIIIIIIII"),
            _sahte_parca(title="Medicine (Crew 7 Edit)", author="DJ", length=190_000, identifier="JJJJJJJJJJJ"),
            # Too long (> 9m / 540s) -> rejected
            _sahte_parca(title="Full Album Mix", author="UZI", length=ONERI_MAX_SURE_MS + 1, identifier="KKKKKKKKKKK"),
            # Live stream -> rejected
            _sahte_parca(title="Canlı Yayın", author="UZI", length=180_000, identifier="EEEEEEEEEEE", is_stream=True),
            # Non-music drift from YT Radio Mix -> rejected
            _sahte_parca(title="Lamine Yamal - Football is easy for him", author="SportsChannel", length=180_000, identifier="LLLLLLLLLLL"),
            _sahte_parca(title="Baby Dance - Scooby Doo Pa Pa (Music Video 4k HD)", author="KidsDance", length=180_000, identifier="MMMMMMMMMMM"),
            # Already seen ID -> rejected
            _sahte_parca(title="Görülen Parça", author="UZI", length=180_000, identifier="FFFFFFFFFFF"),
            # Valid pick
            _sahte_parca(title="CEHENNEM", author="UZI", length=209_000, identifier="fzvc0m5MHKg"),
        ]
        araman_urller: list[str] = []

        async def sahte_search(sorgu: str, *, source=None):
            araman_urller.append(sorgu)
            if "list=RDAMVMCCCCCCCCCCC" in sorgu:
                return adaylar
            return []

        with (
            patch.object(wavelink.Playable, "search", side_effect=sahte_search),
            patch("cogs.muzik.arama.deezer_parca_eslestir", new=AsyncMock(return_value=None)),
        ):
            secilen = await benzer_parca_oner(
                son,
                gorulen_idler={"FFFFFFFFFFF"},
                gorulen_basliklar={"Hızlı Sokaklar - Topic"},
                capa_parca=capa,
                son_sanatcilar=("Lvbel C5", "UZI"),
            )

        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "fzvc0m5MHKg")
        # Must anchor on capa_parca's RDAMVM Radio Mix instead of "* mix" text queries
        self.assertTrue(any("list=RDAMVMCCCCCCCCCCC" in u for u in araman_urller))
        self.assertFalse(any(u.lower().endswith(" mix") for u in araman_urller))

    async def test_benzer_parca_oner_deezer_radio_fallback_and_strict_artist_tier3(self) -> None:
        son = _sahte_parca(
            title="CUKKA CUKKA",
            author="Lvbel C5",
            identifier="ZZZZZZZZZZZ",
            uri="https://www.youtube.com/watch?v=ZZZZZZZZZZZ",
        )
        dz_seed = DeezerParca(
            id=1, baslik="CUKKA CUKKA", sanatci="Lvbel C5", sanatci_id=72272502,
            sure_ms=141_000, isrc="TR0012600459", url="https://www.deezer.com/track/1", kapak_url="",
        )
        dz_radio = [
            DeezerParca(
                id=2, baslik="LAF", sanatci="BLOK3", sanatci_id=100,
                sure_ms=126_000, isrc="TR0012600001", url="https://www.deezer.com/track/2", kapak_url="https://dz/2.jpg",
            ),
            DeezerParca(
                id=3, baslik="Bad (Extended Mix)", sanatci="DJ", sanatci_id=101,
                sure_ms=200_000, isrc="TR0012600002", url="https://www.deezer.com/track/3", kapak_url="",
            ),
        ]
        kopru_track = _sahte_parca(
            title="LAF", author="BLOK3 - Topic", length=127_000,
            identifier="lafVid12345", uri="https://www.youtube.com/watch?v=lafVid12345",
        )
        with (
            patch("cogs.muzik.arama._yt_radyo_mix_yukle", new=AsyncMock(return_value=[])),
            patch("cogs.muzik.arama.deezer_parca_eslestir", new=AsyncMock(return_value=dz_seed)),
            patch("cogs.muzik.arama.deezer_radyo_getir", new=AsyncMock(return_value=dz_radio)),
            patch("cogs.muzik.arama.isrc_veya_studyo_ara", new=AsyncMock(return_value=kopru_track)),
        ):
            secilen = await benzer_parca_oner(
                son,
                gorulen_idler=set(),
                gorulen_basliklar=set(),
                son_sanatcilar=("Lvbel C5",),
            )
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "lafVid12345")
        self.assertEqual(secilen.extras["asil_isrc"], "TR0012600001")

        # Tier 3 strict artist-only fallback must reject unrelated artists
        alakasiz = _sahte_parca(title="Bulaya Baba Shyam Ne", author="Bhajan Channel", length=180_000, identifier="bhajan12345")
        uygun = _sahte_parca(title="GAZ PEDAL", author="Lvbel C5", length=145_000, identifier="gaz12345678")
        with (
            patch("cogs.muzik.arama._yt_radyo_mix_yukle", new=AsyncMock(return_value=[])),
            patch("cogs.muzik.arama.deezer_parca_eslestir", new=AsyncMock(return_value=None)),
            patch("cogs.muzik.arama.parca_ara", new=AsyncMock(return_value=[alakasiz, uygun])),
        ):
            secilen_t3 = await benzer_parca_oner(son, gorulen_idler=set(), gorulen_basliklar=set())
        self.assertIsNotNone(secilen_t3)
        self.assertEqual(secilen_t3.identifier, "gaz12345678")

    def test_hedef_parca_sec_precision_and_rejection(self) -> None:
        adaylar = [
            _sahte_parca(title="Fight Kulüp 2 (Remix)", author="DJ X", length=437_000, identifier="11111111111"),
            _sahte_parca(title="Fight Kulüp 2", author="Other Artist", length=300_000, identifier="22222222222"),
            _sahte_parca(title="Fight Kulüp 2", author="Killa Hakan - Topic", length=438_000, identifier="33333333333"),
        ]
        secilen = hedef_parca_sec(
            adaylar, baslik="Fight Kulüp 2", sanatci="Killa Hakan", sure_ms=437_000
        )
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "33333333333")

        # Unrelated candidate must return None rather than playing the wrong song
        yanlis = [
            _sahte_parca(title="Ok Ok Ok (Koriginal Mix)", author="Uzi (KOR)", length=261_000, identifier="44444444444"),
        ]
        self.assertIsNone(
            hedef_parca_sec(yanlis, baslik="Kriminal", sanatci="UZI", sure_ms=146_000)
        )

    async def test_isrc_veya_studyo_ara_prefers_isrc(self) -> None:
        hedef = _sahte_parca(
            title="Fight Kulüp 2 (feat. Contra, Khontkar, Anıl Piyancı & Ceza)",
            author="Killa Hakan",
            length=438_000,
            identifier="fk2vid12345",
        )
        sorgular: list[str] = []

        async def sahte_ara(sorgu: str, *, kaynaklar=(), zaman_asimi=6.0):
            sorgular.append(sorgu)
            if sorgu == '"CH7812065532"' and kaynaklar == ("ytmsearch",):
                return [hedef]
            return []

        with patch("cogs.muzik.arama.parca_ara", side_effect=sahte_ara):
            secilen = await isrc_veya_studyo_ara(
                "Fight Kulüp 2", "Killa Hakan", sure_ms=437_000, isrc="CH7812065532"
            )
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "fk2vid12345")
        self.assertEqual(sorgular, ['"CH7812065532"'])

    async def test_deezer_parca_eslestir_rejects_korean_uzi_and_accepts_exact(self) -> None:
        yanlis_dz = [
            DeezerParca(
                id=2907185291, baslik="Ok Ok Ok (Koriginal Mix)", sanatci="Uzi (KOR)",
                sanatci_id=123340552, sure_ms=261_000, isrc="KRMIM2451576",
                url="https://www.deezer.com/track/2907185291", kapak_url="",
            ),
        ]
        with patch("cogs.muzik.arama.deezer_parca_ara", new=AsyncMock(return_value=yanlis_dz)):
            self.assertIsNone(await deezer_parca_eslestir("Kriminal", "UZI", sure_ms=146_000))

        dogru_dz = [
            DeezerParca(
                id=4439146191, baslik="CUKKA CUKKA", sanatci="Lvbel C5",
                sanatci_id=72272502, sure_ms=141_000, isrc="TR0012600459",
                url="https://www.deezer.com/track/4439146191", kapak_url="https://dz/cukka.jpg",
            ),
        ]
        with patch("cogs.muzik.arama.deezer_parca_ara", new=AsyncMock(return_value=dogru_dz)):
            eslesen = await deezer_parca_eslestir("CUKKA CUKKA", "Lvbel C5", sure_ms=141_000)
        self.assertIsNotNone(eslesen)
        self.assertEqual(eslesen.id, 4439146191)
        self.assertEqual(eslesen.isrc, "TR0012600459")

    def test_en_iyi_parca_sec_studio_over_remix_and_sequel(self) -> None:
        adaylar = [
            _sahte_parca(title="Fight Club 2.0 Remix", author="DJ X", length=140_000, identifier="11111111111"),
            _sahte_parca(title="Fight Kulüp (Hoodtrap)", author="Trap", length=110_000, identifier="22222222222"),
            _sahte_parca(title="Fight Kulüp (Killa Hakansız)", author="Fan", length=280_000, identifier="33333333333"),
            _sahte_parca(title="Fight Kulüp 2", author="Killa Hakan", length=438_000, identifier="44444444444"),
            _sahte_parca(title="Fight Kulüp", author="Ben Fero - Topic", length=379_000, identifier="55555555555"),
        ]
        secilen = en_iyi_parca_sec(adaylar, "killa hakan fight klub")
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "55555555555")

        remix_secilen = en_iyi_parca_sec(adaylar, "killa hakan fight club remix")
        self.assertIsNotNone(remix_secilen)
        self.assertEqual(remix_secilen.identifier, "11111111111")

    def test_en_iyi_parca_sec_compound_artist_and_remix_precision(self) -> None:
        # 1) "cashflow zehir" must match "Zehir (feat. Cash Flow)" over mashup upload
        cf_adaylar = [
            _sahte_parca(title="Zehir (feat. Cash Flow)", author="Halvetimeşk", length=226_000, identifier="rlm93RrU6hw"),
            _sahte_parca(title="CASHFLOW TRTÇOCUK & ZEHİR", author="ardaflexxx", length=122_000, identifier="WwLkcd87mcw"),
        ]
        cf_sec = en_iyi_parca_sec(cf_adaylar, "cashflow zehir")
        self.assertIsNotNone(cf_sec)
        self.assertEqual(cf_sec.identifier, "rlm93RrU6hw")

        # 2) "killa hakan fight club remix" must not pick unrelated remix of another Killa Hakan song
        rmx_adaylar = [
            _sahte_parca(title="İlk Kural Saygı (Remix)", author="Killa Hakan", length=341_000, identifier="pOCD-paZw18"),
            _sahte_parca(title="Killa Hakan X Ben Fero - Fight Kulüp (OIZ Music Remix)", author="OIZ Music", length=139_000, identifier="tRJQDzwGOqY"),
        ]
        rmx_sec = en_iyi_parca_sec(rmx_adaylar, "killa hakan fight club remix")
        self.assertIsNotNone(rmx_sec)
        self.assertEqual(rmx_sec.identifier, "tRJQDzwGOqY")

    async def test_parca_ara_augments_ytmsearch_with_ytsearch_on_weak_match(self) -> None:
        ytm_zayif = [
            _sahte_parca(title="mama i'm a criminal", author="Muti", length=175_000, identifier="Bwvwy00Hp7c"),
            _sahte_parca(title="Kriminell", author="Gzuz", length=148_000, identifier="V9LkSJSaDSw"),
        ]
        yt_dogru = [
            _sahte_parca(title="UZI – Criminal", author="DOZAJ", length=171_000, identifier="JGtojtxGPu0"),
        ]
        denenen: list[str | None] = []

        async def sahte_search(sorgu: str, *, source=None):
            denenen.append(source)
            if source == "ytmsearch":
                return ytm_zayif
            if source == "ytsearch":
                return yt_dogru
            return []

        with patch.object(wavelink.Playable, "search", side_effect=sahte_search):
            sonuc = await parca_ara("uzi kriminal")

        self.assertEqual(denenen, ["ytmsearch", "ytsearch"])
        secilen = en_iyi_parca_sec(list(sonuc), "uzi kriminal")
        self.assertIsNotNone(secilen)
        self.assertEqual(secilen.identifier, "JGtojtxGPu0")

    async def test_youtube_oembed_coz_success_and_failure(self) -> None:
        def _sahte_session_yap(status: int, payload: dict | None = None, hata: Exception | None = None):
            class _Resp:
                def __init__(self) -> None:
                    self.status = status

                async def __aenter__(self):
                    if hata is not None:
                        raise hata
                    return self

                async def __aexit__(self, *args):
                    return False

                async def json(self, content_type=None):
                    return payload or {}

            class _Sess:
                def __init__(self, *args, **kwargs) -> None:
                    pass

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

                def get(self, url: str):
                    return _Resp()

            return _Sess

        with patch(
            "cogs.muzik.arama.aiohttp.ClientSession",
            _sahte_session_yap(
                200,
                {"title": "Rammstein - Deutschland (Official Video)", "author_name": "Rammstein Official"},
            ),
        ):
            self.assertEqual(
                await youtube_oembed_coz("NeQM1c-XCDc"),
                ("Rammstein - Deutschland (Official Video)", "Rammstein Official"),
            )

        with patch("cogs.muzik.arama.aiohttp.ClientSession", _sahte_session_yap(404)):
            self.assertIsNone(await youtube_oembed_coz("NeQM1c-XCDc"))

        with patch(
            "cogs.muzik.arama.aiohttp.ClientSession",
            _sahte_session_yap(200, hata=aiohttp.ClientError("boom")),
        ):
            self.assertIsNone(await youtube_oembed_coz("NeQM1c-XCDc"))

        self.assertIsNone(await youtube_oembed_coz("bad-id"))

    async def test_autocomplete_debounce_ttl_and_clean_yt_value(self) -> None:
        onbellek = OtomatikTamamlamaOnbellek()
        self.assertEqual(onbellek._debounce_sn, 0.15)
        self.assertEqual(onbellek._ttl_sn, 180.0)
        self.assertEqual(onbellek._azami_kayit, 256)

        sahte = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            length=0,
            uri="http://127.0.0.1:2339/stream/K-l1Z-GDVWY.webm?t=secret",
            identifier="K-l1Z-GDVWY",
            extras={"asil_baslik": "Kriminal", "asil_sanatci": "UZI", "asil_sure_ms": 146_000},
        )
        cagri_sayisi = 0

        async def sahte_ara(sorgu: str, **kw):
            nonlocal cagri_sayisi
            cagri_sayisi += 1
            return [sahte]

        with (
            patch.dict(wavelink.Pool._Pool__nodes, {"ana": object()}, clear=False),
            patch("cogs.muzik.arama.parca_ara", side_effect=sahte_ara),
        ):
            t1 = asyncio.create_task(onbellek.secenekleri_getir(42, "krimi"))
            await asyncio.sleep(0.05)
            t2 = asyncio.create_task(onbellek.secenekleri_getir(42, "kriminal"))
            r1, r2 = await asyncio.gather(t1, t2)
            self.assertEqual(r1, [])
            self.assertEqual(len(r2), 1)
            self.assertEqual(r2[0].value, "https://www.youtube.com/watch?v=K-l1Z-GDVWY")
            self.assertNotIn("Unknown title", r2[0].name)
            self.assertEqual(cagri_sayisi, 1)

            r3 = await onbellek.secenekleri_getir(42, "kriminal")
            self.assertEqual(len(r3), 1)
            self.assertEqual(cagri_sayisi, 1)

    async def test_panel_yoneticisi_debounce_prevents_429_bursts(self) -> None:
        class SahteMesaj:
            async def edit(self, **kw):
                return None

        sahte_kanal = SimpleNamespace(send=AsyncMock(return_value=SahteMesaj()))
        sahte_track = _sahte_parca(title="Test Parça", author="Sanatçı", uri="https://youtu.be/test")
        sahte_player = SimpleNamespace(
            guild=SimpleNamespace(id=101),
            connected=True,
            current=sahte_track,
            position=15_000,
            paused=False,
            volume=75,
            queue=SimpleNamespace(
                mode=wavelink.QueueMode.normal,
                __len__=lambda self: 0,
                __iter__=lambda self: iter([]),
            ),
            metin_kanal_id=202,
            isteyen_getir=lambda t: "Kutay",
        )
        sahte_bot = SimpleNamespace(get_channel=lambda cid: sahte_kanal)
        sahte_cog = SimpleNamespace(bot=sahte_bot, oynatici_getir=lambda gid: sahte_player)

        yon = PanelYoneticisi(sahte_cog)
        for _ in range(5):
            yon.planla(sahte_player)
        await asyncio.sleep(0.08)
        self.assertLessEqual(sahte_kanal.send.await_count, 1)
        yon.temizle(101)

    async def test_panel_yoneticisi_sticky_bottom_and_channel_move(self) -> None:
        eski_partial = MagicMock()
        eski_partial.edit = AsyncMock()
        eski_partial.delete = AsyncMock()

        kanal_a = MagicMock(spec=discord.TextChannel)
        kanal_a.id = 202
        kanal_a.last_message_id = 500
        kanal_a.get_partial_message = MagicMock(return_value=eski_partial)
        kanal_a.send = AsyncMock(side_effect=[SimpleNamespace(id=501), SimpleNamespace(id=502)])

        kanal_b = MagicMock(spec=discord.TextChannel)
        kanal_b.id = 303
        kanal_b.last_message_id = 600
        kanal_b.get_partial_message = MagicMock(return_value=eski_partial)
        kanal_b.send = AsyncMock(return_value=SimpleNamespace(id=601))

        kanallar = {202: kanal_a, 303: kanal_b}
        sahte_track = _sahte_parca(title="Test Parça", author="Sanatçı", uri="https://youtu.be/test")
        kuyruk = MagicMock()
        kuyruk.__len__.return_value = 0
        kuyruk.__iter__.return_value = iter([])
        kuyruk.mode = wavelink.QueueMode.normal
        sahte_player = SimpleNamespace(
            guild=SimpleNamespace(id=101),
            connected=True,
            current=sahte_track,
            position=15_000,
            paused=False,
            volume=75,
            oto_calma=True,
            aktif_filtre="kapali",
            onceki_parcalar=[],
            panel_mesaj_id=500,
            panel_kanal_id=202,
            metin_kanal_id=202,
            queue=kuyruk,
            isteyen_getir=lambda t: None,
        )
        sahte_bot = SimpleNamespace(get_channel=lambda cid: kanallar.get(cid))
        sahte_cog = SimpleNamespace(bot=sahte_bot, oynatici_getir=lambda gid: sahte_player)

        yon = PanelYoneticisi(sahte_cog)
        with patch("cogs.muzik.panel.DEBOUNCE_SN", 0.01):
            # 1) Panel IS already the last message -> edits in place (no delete/send)
            yon.planla(sahte_player, yeni_gonder=False)
            await yon._gorevler[101]
            eski_partial.edit.assert_awaited_once()
            eski_partial.delete.assert_not_awaited()
            kanal_a.send.assert_not_awaited()

            # 2) A user posts a newer message below -> auto-deletes old and re-posts at bottom
            kanal_a.last_message_id = 999
            yon.planla(sahte_player, yeni_gonder=False)
            await yon._gorevler[101]
            eski_partial.delete.assert_awaited_once()
            kanal_a.send.assert_awaited_once()
            self.assertEqual(sahte_player.panel_mesaj_id, 501)
            self.assertEqual(sahte_player.panel_kanal_id, 202)

            # 3) Command invoked in another text channel -> deletes from old channel A and sends in B
            sahte_player.metin_kanal_id = 303
            yon.planla(sahte_player, yeni_gonder=False)
            await yon._gorevler[101]
            self.assertEqual(eski_partial.delete.await_count, 2)
            kanal_b.send.assert_awaited_once()
            self.assertEqual(sahte_player.panel_mesaj_id, 601)
            self.assertEqual(sahte_player.panel_kanal_id, 303)
        yon.temizle(101)

    async def test_panel_guild_tracking_orphan_sweep_and_voice_disconnect_cleanup(self) -> None:
        silinen_idler: list[int] = []

        def _partial_olustur(mid: int):
            pm = MagicMock()
            pm.delete = AsyncMock(side_effect=lambda m=mid: silinen_idler.append(m))
            return pm

        # Kanal geçmişinde önceki oturumdan/restarttan kalma öksüz bir müzik kartı ve normal mesaj olsun
        oksuz_kart = SimpleNamespace(
            id=400,
            author=SimpleNamespace(id=9999),
            components=[SimpleNamespace(children=[SimpleNamespace(custom_id="mz:duraklat:101")])],
            delete=AsyncMock(side_effect=lambda: silinen_idler.append(400)),
        )
        normal_bot_mesaj = SimpleNamespace(
            id=401,
            author=SimpleNamespace(id=9999),
            components=[SimpleNamespace(content="### Hoş Geldin")],
            delete=AsyncMock(side_effect=lambda: silinen_idler.append(401)),
        )

        async def _sahte_history(limit: int = 15):
            for m in (oksuz_kart, normal_bot_mesaj):
                yield m

        kanal = MagicMock(spec=discord.TextChannel)
        kanal.id = 202
        kanal.last_message_id = 401
        kanal.get_partial_message = MagicMock(side_effect=_partial_olustur)
        kanal.history = _sahte_history
        kanal.send = AsyncMock(side_effect=[SimpleNamespace(id=701), SimpleNamespace(id=702)])

        sahte_track = _sahte_parca(title="Test Parça", author="Sanatçı", uri="https://youtu.be/test")
        kuyruk = MagicMock()
        kuyruk.__len__.return_value = 0
        kuyruk.__iter__.return_value = iter([])
        kuyruk.mode = wavelink.QueueMode.normal

        def _yeni_player():
            return SimpleNamespace(
                guild=SimpleNamespace(id=101),
                connected=True,
                current=sahte_track,
                position=5_000,
                paused=False,
                volume=100,
                oto_calma=True,
                aktif_filtre="kapali",
                onceki_parcalar=[],
                panel_mesaj_id=None,
                panel_kanal_id=None,
                metin_kanal_id=202,
                queue=kuyruk,
                isteyen_getir=lambda t: None,
            )

        sahte_bot = SimpleNamespace(
            user=SimpleNamespace(id=9999),
            get_channel=lambda cid: kanal if cid == 202 else None,
        )
        sahte_cog = SimpleNamespace(bot=sahte_bot)
        yon = PanelYoneticisi(sahte_cog)

        with patch("cogs.muzik.panel.DEBOUNCE_SN", 0.01):
            # 1) İlk oturum açıldığında önceki öksüz müzik kartı (400) süpürülür, normal mesaj (401) kalır
            p1 = _yeni_player()
            yon.planla(p1, yeni_gonder=True)
            await yon._gorevler[101]
            self.assertIn(400, silinen_idler)
            self.assertNotIn(401, silinen_idler)
            self.assertEqual(p1.panel_mesaj_id, 701)

            # 2) Bot sesten atılıp yepyeni bir MezarOynatici (panel_mesaj_id=None) oluşsa bile 701 silinir
            p2 = _yeni_player()
            yon.planla(p2, yeni_gonder=True)
            await yon._gorevler[101]
            self.assertIn(701, silinen_idler)
            self.assertEqual(p2.panel_mesaj_id, 702)

            # 3) Sunucu paneli doğrudan silindiğinde (on_voice_state_update / cog_unload) 702 de silinir
            await yon.sil_sunucu_paneli(101, None)
            self.assertIn(702, silinen_idler)
            self.assertNotIn(101, yon._son_panel)
        yon.temizle(101)

    async def test_queue_card_and_loop_labels_bilingual(self) -> None:
        sahte_track = _sahte_parca(title="Parça 1", author="Sanatçı", length=120_000, uri="https://youtu.be/1")
        kuyruk = MagicMock()
        kuyruk.__len__.return_value = 1
        kuyruk.__iter__.return_value = iter([sahte_track])
        kuyruk.mode = wavelink.QueueMode.loop

        sahte_player = SimpleNamespace(
            current=sahte_track,
            position=30_000,
            queue=kuyruk,
            isteyen_getir=lambda t: "Kutay",
        )
        eski = aktif_dil()
        try:
            dil_zorla("tr")
            self.assertEqual(tekrar_etiketi(wavelink.QueueMode.loop), "Parça")
            self.assertIsNotNone(sira_karti_olustur(sahte_player))

            dil_zorla("en")
            self.assertEqual(tekrar_etiketi(wavelink.QueueMode.loop), "Track")
            self.assertIsNotNone(sira_karti_olustur(sahte_player))
        finally:
            dil_zorla(eski)


class TestYerelYtAkisSunucusuOffline(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.payload = bytes((i * 37) % 256 for i in range(200_000))
        self.upstream_istekler: list[str | None] = []

        async def _mock_audio(request: web.Request) -> web.Response:
            rng = request.headers.get("Range")
            self.upstream_istekler.append(rng)
            toplam = len(self.payload)
            if rng and rng.startswith("bytes="):
                bas_s, son_s = rng[6:].split("-", 1)
                bas = int(bas_s)
                son = int(son_s) if son_s else toplam - 1
                son = min(son, toplam - 1)
                if bas >= toplam or son < bas:
                    return web.Response(status=416, headers={"Content-Range": f"bytes */{toplam}"})
                dilim = self.payload[bas : son + 1]
                return web.Response(
                    status=206,
                    body=dilim,
                    headers={
                        "Content-Type": "audio/webm",
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes {bas}-{son}/{toplam}",
                        "Content-Length": str(len(dilim)),
                    },
                )
            return web.Response(
                status=200,
                body=self.payload,
                headers={
                    "Content-Type": "audio/webm",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(toplam),
                },
            )

        async def _broken64k(request: web.Request) -> web.Response:
            rng = request.headers.get("Range")
            toplam = len(self.payload)
            if rng and rng.startswith("bytes="):
                bas_s, son_s = rng[6:].split("-", 1)
                bas = int(bas_s)
                son = int(son_s) if son_s else toplam - 1
                son = min(son, toplam - 1)
                if bas >= 65_536:
                    return web.Response(status=403, text="Forbidden")
                dilim = self.payload[bas : son + 1]
                return web.Response(
                    status=206,
                    body=dilim,
                    headers={
                        "Content-Type": "audio/webm",
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes {bas}-{son}/{toplam}",
                        "Content-Length": str(len(dilim)),
                    },
                )
            return web.Response(status=403, text="Forbidden")

        self.mock_app = web.Application()
        self.mock_app.router.add_get("/audio.webm", _mock_audio)
        self.mock_app.router.add_get("/broken64k.webm", _broken64k)
        self.mock_runner = web.AppRunner(self.mock_app)
        await self.mock_runner.setup()
        self.mock_port = _bos_port_bul()
        self.mock_site = web.TCPSite(self.mock_runner, "127.0.0.1", self.mock_port)
        await self.mock_site.start()

        self._tmp_kasa = tempfile.TemporaryDirectory()
        self.proxy_port = _bos_port_bul()
        self.sunucu = YerelYtAkisSunucusu(
            host="127.0.0.1",
            port=self.proxy_port,
            kasa_dizin=self._tmp_kasa.name,
        )
        await self.sunucu.baslat()

        upstream_url = f"http://127.0.0.1:{self.mock_port}/audio.webm?expire={int(time.time()) + 3600}"
        self._ytdlp_patch = patch.object(
            self.sunucu,
            "_ytdlp_json_al",
            new=AsyncMock(return_value=({"url": upstream_url, "ext": "webm", "http_headers": {}}, "")),
        )
        self._ytdlp_patch.start()

    async def asyncTearDown(self) -> None:
        self._ytdlp_patch.stop()
        await self.sunucu.durdur()
        self.assertFalse(self.sunucu.hazir)
        await self.mock_runner.cleanup()
        self._tmp_kasa.cleanup()

    async def test_200_206_416_403_400_and_early_disconnect(self) -> None:
        vid = "K-l1Z-GDVWY"
        url = self.sunucu.akis_url(vid)
        bad_token_url = f"http://127.0.0.1:{self.proxy_port}/stream/{vid}.webm?t=wrong"
        bad_id_url = f"http://127.0.0.1:{self.proxy_port}/stream/badid.webm?t={self.sunucu._token}"

        yakalayici = _LogYakalayici()
        logger_isimleri = ("aiohttp.server", "aiohttp.web_protocol", "asyncio", "MezarBot.Muzik.YtAkisi")
        loggerlar = [logging.getLogger(ad) for ad in logger_isimleri]
        for lg in loggerlar:
            lg.addHandler(yakalayici)

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                # 403 bad token
                async with session.get(bad_token_url) as r403:
                    self.assertEqual(r403.status, 403)

                # 400 bad video id
                async with session.get(bad_id_url) as r400:
                    self.assertEqual(r400.status, 400)

                # Full 200 OK
                async with session.get(url) as r200:
                    self.assertEqual(r200.status, 200)
                    self.assertEqual(r200.headers.get("Content-Type"), "audio/webm")
                    self.assertEqual(r200.headers.get("Accept-Ranges"), "bytes")
                    body = await r200.read()
                    self.assertEqual(body, self.payload)

                # RAM/Vault-served Range bytes=0-1023 (must NOT send bytes=0-1023 upstream)
                async with session.get(url, headers={"Range": "bytes=0-1023"}) as r_ram:
                    self.assertEqual(r_ram.status, 206)
                    self.assertEqual(r_ram.headers.get("Content-Range"), f"bytes 0-1023/{len(self.payload)}")
                    self.assertEqual(await r_ram.read(), self.payload[:1024])
                self.assertNotIn("bytes=0-1023", self.upstream_istekler)

                # Upstream-forwarded Range bytes=65536-131071
                async with session.get(url, headers={"Range": "bytes=65536-131071"}) as r206:
                    self.assertEqual(r206.status, 206)
                    self.assertEqual(r206.headers.get("Content-Range"), f"bytes 65536-131071/{len(self.payload)}")
                    self.assertEqual(r206.headers.get("Content-Length"), "65536")
                    self.assertEqual(await r206.read(), self.payload[65536:131072])

                # 416 out of bounds
                async with session.get(url, headers={"Range": "bytes=999999-"}) as r416:
                    self.assertEqual(r416.status, 416)

                # HEAD
                async with session.head(url) as rh:
                    self.assertEqual(rh.status, 200)
                    self.assertEqual(rh.headers.get("Content-Length"), str(len(self.payload)))

            # Early client disconnect with TCP RST after reading 16 KB (non-blocking)
            reader, writer = await asyncio.open_connection("127.0.0.1", self.proxy_port)
            req = (
                f"GET /stream/{vid}.webm?t={self.sunucu._token} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{self.proxy_port}\r\n"
                f"Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(req)
            await writer.drain()
            okunan = 0
            while okunan < 16_384:
                parca = await asyncio.wait_for(reader.read(4096), timeout=5.0)
                if not parca:
                    break
                okunan += len(parca)
            sock = writer.get_extra_info("socket")
            if sock is not None:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
            await asyncio.sleep(0.15)

            self.assertEqual(
                yakalayici.kayitlar,
                [],
                f"Unexpected WARNING+ logs: {[r.getMessage() for r in yakalayici.kayitlar]}",
            )
        finally:
            for lg in loggerlar:
                lg.removeHandler(yakalayici)

    async def test_5gb_cap_disk_floor_lru_eviction_and_stats(self) -> None:
        self.assertEqual(KASA_MAKS_BAYT, int(3.2 * 1024 * 1024 * 1024))
        self.assertEqual(KASA_MIN_BOS_DISK_BAYT, 2 * 1024 * 1024 * 1024)

        # Create 3 fake cached webm files with distinct mtimes (1000 bytes each)
        vids = ("aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc")
        for idx, vid in enumerate(vids):
            dp, mp = self.sunucu._kasa_yollari(vid)
            with open(dp, "wb") as fp:
                fp.write(b"x" * 1000)
            with open(mp, "w", encoding="utf-8") as fp:
                fp.write('{"content_type":"audio/webm","content_length":1000}')
            ts = 1_700_000_000 + idx * 10
            os.utime(dp, (ts, ts))

        # Rebuild in-memory vault index after dropping raw fixture files onto disk
        self.sunucu._kasa_hazirla()
        # Mock disk_usage showing free space 1800 bytes BELOW safety floor -> must evict 2 oldest
        self.sunucu._kasa_min_bos_disk_bayt = 10_000
        sahte_kullanim = SimpleNamespace(total=100_000, used=91_800, free=8_200)
        with patch("cogs.muzik.yt_akisi.shutil.disk_usage", return_value=sahte_kullanim):
            silinen = self.sunucu._kasa_lru_temizle()
        self.assertEqual(silinen, 2)
        self.assertFalse(os.path.exists(self.sunucu._kasa_yollari("aaaaaaaaaaa")[0]))
        self.assertFalse(os.path.exists(self.sunucu._kasa_yollari("bbbbbbbbbbb")[0]))
        self.assertTrue(os.path.exists(self.sunucu._kasa_yollari("ccccccccccc")[0]))

        # /stats endpoint must expose integer counters
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get(f"http://127.0.0.1:{self.proxy_port}/stats") as rs:
                self.assertEqual(rs.status, 200)
                veri = await rs.json()
        self.assertEqual(veri["dosya_sayisi"], 1)
        self.assertEqual(veri["toplam_bayt"], 1000)
        self.assertEqual(veri["maks_bayt"], KASA_MAKS_BAYT)
        self.assertEqual(veri["min_bos_disk_bayt"], 10_000)

    async def test_midstream_403_at_64k_rotates_profile_verifies_offset_and_evicts_poisoned(self) -> None:
        vid = "uKs9Q9uaPaw"
        expire = int(time.time()) + 3600
        broken_url = f"http://127.0.0.1:{self.mock_port}/broken64k.webm?expire={expire}"
        saglam_url = f"http://127.0.0.1:{self.mock_port}/audio.webm?expire={expire}"

        async def _mock_ytdlp_rotate(hedef_url: str, ek_arg: tuple[str, ...], **kw):
            arg_metin = " ".join(ek_arg)
            if "youtube:player_client=mediaconnect" in arg_metin:
                return ({"url": saglam_url, "ext": "webm", "http_headers": {}}, "")
            return ({"url": broken_url, "ext": "webm", "http_headers": {}}, "")

        with (
            patch.object(self.sunucu, "_ytdlp_json_al", side_effect=_mock_ytdlp_rotate),
            patch.object(self.sunucu, "_kasa_indirmeyi_planla"),
        ):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                async with session.get(self.sunucu.akis_url(vid)) as resp:
                    self.assertEqual(resp.status, 200)
                    govde = await resp.read()
        self.assertEqual(govde, self.payload)
        kayit = self.sunucu._onbellek_getir(vid)
        self.assertIsNotNone(kayit)
        assert kayit is not None
        self.assertEqual(kayit.profil, "mediaconnect")

        # Subtest 2: If ALL profiles fail Range 65536+, poisoned RAM cache entry MUST be evicted
        self.sunucu.onbellek_gecersiz_kil(vid)
        with (
            patch.object(
                self.sunucu,
                "_ytdlp_json_al",
                new=AsyncMock(return_value=({"url": broken_url, "ext": "webm", "http_headers": {}}, "")),
            ),
            patch.object(self.sunucu, "_kasa_indirmeyi_planla"),
        ):
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                t0 = time.monotonic()
                async with session.get(self.sunucu.akis_url(vid)) as resp:
                    self.assertEqual(resp.status, 200)
                    try:
                        await resp.read()
                    except (aiohttp.ClientPayloadError, aiohttp.ClientError):
                        pass
                self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIsNone(self.sunucu._onbellek_getir(vid))

    async def test_midstream_vault_handoff_serves_from_disk_without_second_upstream(self) -> None:
        vid = "uKs9Q9uaPaw"
        broken_url = f"http://127.0.0.1:{self.mock_port}/broken64k.webm?expire={int(time.time()) + 3600}"

        with (
            patch.object(
                self.sunucu,
                "_ytdlp_json_al",
                new=AsyncMock(return_value=({"url": broken_url, "ext": "webm", "http_headers": {}}, "")),
            ),
            patch.object(self.sunucu, "_kasa_indirmeyi_planla"),
        ):
            self.assertTrue(await self.sunucu.cozumle(vid))
            kayit = self.sunucu._onbellek_getir(vid)
            self.assertIsNotNone(kayit)
            assert kayit is not None

            # Simulate background vault finishing while Lavalink is still reading ilk_64k
            dp, mp = self.sunucu._kasa_yollari(vid)
            with open(dp, "wb") as fp:
                fp.write(self.payload)
            with open(mp, "w", encoding="utf-8") as fp:
                fp.write(f'{{"content_type":"audio/webm","content_length":{len(self.payload)}}}')
            self.sunucu._kasa_hazirla()

            yazilan = bytearray()
            sahte_resp = SimpleNamespace(write=AsyncMock(side_effect=lambda b: yazilan.extend(b)))
            sahte_req = SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False))
            tamam = await self.sunucu._upstream_kalan_aktar(
                sahte_req, sahte_resp, vid, kayit, 65_536, len(self.payload) - 1
            )
            self.assertTrue(tamam)
            self.assertEqual(bytes(yazilan), self.payload[65_536:])

            # Seek >= 65536 directly hands off to _kasa_aktar (vault)
            sahte_seek_req = SimpleNamespace(
                method="GET",
                headers={"Range": "bytes=65536-131071"},
                transport=SimpleNamespace(is_closing=lambda: False),
            )
            with patch.object(
                self.sunucu,
                "_kasa_aktar",
                new=AsyncMock(return_value=web.Response(status=206, body=self.payload[65_536:131_072])),
            ) as mock_kasa_aktar:
                seek_resp = await self.sunucu._upstream_seek_aktar(
                    sahte_seek_req, vid, kayit, True, 65_536, 131_071
                )
            self.assertEqual(seek_resp.status, 206)
            mock_kasa_aktar.assert_awaited_once()
            self.assertEqual(mock_kasa_aktar.await_args.args[1].video_id, vid)


class TestDeezerUrlAndSecurity(unittest.IsolatedAsyncioTestCase):
    def test_deezer_url_parsing(self) -> None:
        self.assertTrue(deezer_url_mi("https://www.deezer.com/tr/track/1106505462"))
        self.assertTrue(deezer_url_mi("https://deezer.page.link/abc123"))
        self.assertFalse(deezer_url_mi("https://open.spotify.com/track/123"))
        self.assertFalse(deezer_url_mi("https://evil.com/track/123"))

        self.assertEqual(
            deezer_url_coz("https://www.deezer.com/tr/track/1106505462"),
            ("track", "1106505462"),
        )
        self.assertEqual(
            deezer_url_coz("https://deezer.com/album/302127"),
            ("album", "302127"),
        )
        self.assertEqual(
            deezer_url_coz("https://m.deezer.com/en/playlist/908622995?utm=1"),
            ("playlist", "908622995"),
        )
        self.assertIsNone(deezer_url_coz("https://www.deezer.com/artist/123"))

    async def test_deezer_kisa_link_ssrf_rejected_and_valid_resolved(self) -> None:
        def _mock_session(loc: str):
            class _Resp:
                def __init__(self) -> None:
                    self.status = 302
                    self.headers = {"Location": loc}
                    self.url = "https://deezer.page.link/xyz"

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *args):
                    return False

            class _Sess:
                closed = False

                def get(self, url, **kw):
                    return _Resp()

            return _Sess()

        with patch("cogs.muzik.deezer._oturum_getir", return_value=_mock_session("http://169.254.169.254/latest/meta-data/")):
            self.assertIsNone(await deezer_kisa_link_coz("https://deezer.page.link/xyz"))

        with patch("cogs.muzik.deezer._oturum_getir", return_value=_mock_session("https://www.deezer.com/tr/track/1106505462")):
            self.assertEqual(
                await deezer_kisa_link_coz("https://deezer.page.link/xyz"),
                "https://www.deezer.com/tr/track/1106505462",
            )


class TestNonMusicPolish(unittest.IsolatedAsyncioTestCase):
    def test_durum_rotator_uses_ozel_oda(self) -> None:
        metinler = [m for m, _ in TR_DURUMLAR]
        self.assertTrue(any("/ozel-oda" in m for m in metinler))
        self.assertFalse(any("/oda " in m or m.endswith("/oda") for m in metinler))

    async def test_durum_rotator_guards_closed_and_transient_errors(self) -> None:
        closed_bot = SimpleNamespace(is_closed=lambda: True, change_presence=AsyncMock())
        rot = DurumRotator(closed_bot)
        await rot._durum_uygula()
        closed_bot.change_presence.assert_not_awaited()

        active_bot = SimpleNamespace(
            is_closed=lambda: False,
            change_presence=AsyncMock(side_effect=ClientConnectionResetError("reset")),
        )
        rot2 = DurumRotator(active_bot)
        await rot2._durum_uygula()  # must not raise
        active_bot.change_presence.assert_awaited_once()

    async def test_durum_rotator_dynamic_live_track_and_brand_cycle(self) -> None:
        sahte_parca = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            extras={"asil_baslik": "Kriminal", "asil_sanatci": "UZI"},
        )
        sahte_vc = SimpleNamespace(connected=True, paused=False, current=sahte_parca)
        live_bot = SimpleNamespace(
            is_closed=lambda: False,
            voice_clients=[sahte_vc],
            change_presence=AsyncMock(),
        )
        rot = DurumRotator(live_bot)
        await rot._durum_uygula()  # tur 1 -> live track
        act1 = live_bot.change_presence.await_args_list[0].kwargs["activity"]
        self.assertEqual(act1.type, discord.ActivityType.listening)
        self.assertEqual(act1.name, "Kriminal — UZI")

        await rot._durum_uygula()  # tur 2 -> same live track (suppressed duplicate)
        self.assertEqual(live_bot.change_presence.await_count, 1)
        await rot._durum_uygula()  # tur 3 -> branded status
        self.assertEqual(live_bot.change_presence.await_count, 2)
        act3 = live_bot.change_presence.await_args_list[1].kwargs["activity"]
        self.assertNotEqual(act3.name, "Kriminal — UZI")

    def test_yardim_quick_run_params_and_music_shortcuts(self) -> None:
        for komut in ("mezarcafe", "simdi", "nowplaying"):
            self.assertIn(komut, HIZLI_CALISTIRILABILIR)
        for ad, tip, beklenen in (
            ("konum", discord.AppCommandOptionType.string, "1:30"),
            ("position", discord.AppCommandOptionType.string, "1:30"),
            ("filtre", discord.AppCommandOptionType.string, "bass"),
            ("filter", discord.AppCommandOptionType.string, "bass"),
            ("sira_no", discord.AppCommandOptionType.integer, "2"),
            ("index", discord.AppCommandOptionType.integer, "2"),
            ("sira_no", discord.AppCommandOptionType.string, "2"),
        ):
            p = SimpleNamespace(display_name=ad, type=tip, choices=[])
            self.assertEqual(_parametre_ornegi(p), beklenen)

        eski = aktif_dil()
        try:
            dil_zorla("tr")
            bot_tr = SimpleNamespace(get_command=lambda name: object() if name in ("filtre", "sar", "np", "radyo") else None)
            menu_tr = YardimMenu(bot_tr, 1, [], secili_kategori="muzik")
            satir_tr = menu_tr._muzik_kisayol_satiri()
            for kisayol in ("!p", "!atla", "!duraklat", "!devam", "!durdur", "!cik", "!sira", "!ses", "!otomatik", "!filtre", "!sar", "!np", "!radyo"):
                self.assertIn(kisayol, satir_tr)

            dil_zorla("en")
            bot_en = SimpleNamespace(get_command=lambda name: object() if name == "radio" else None)
            menu_en = YardimMenu(bot_en, 1, [], secili_kategori="muzik")
            satir_en = menu_en._muzik_kisayol_satiri()
            self.assertIn("!p", satir_en)
            self.assertIn("!skip", satir_en)
            self.assertIn("!radio", satir_en)
            self.assertNotIn("!filtre", satir_en)
            self.assertNotIn("!radyo", satir_en)

            bot_en_yok = SimpleNamespace(get_command=lambda name: None)
            satir_en_yok = YardimMenu(bot_en_yok, 1, [], secili_kategori="muzik")._muzik_kisayol_satiri()
            self.assertNotIn("!radio", satir_en_yok)
        finally:
            dil_zorla(eski)


class TestUniversalLinksAndSSRF(unittest.IsolatedAsyncioTestCase):
    def test_guvenli_genel_url_mi_ssrf_protection(self) -> None:
        engellenenler = (
            "",
            "   ",
            "file:///etc/passwd",
            "ftp://example.com/audio.mp3",
            "http://127.0.0.1:2333/v4/info",
            "http://127.0.0.1:2339/stream/abc.webm",
            "http://localhost:2333/",
            "http://sub.localhost/test",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal.mp3",
            "http://192.168.1.10/audio.mp3",
            "http://172.16.0.5/audio.mp3",
            "http://0.0.0.0/audio.mp3",
            "http://[::1]/audio.mp3",
            "http://[::ffff:127.0.0.1]/audio.mp3",
            "http://[64:ff9b::127.0.0.1]/audio.mp3",
            "http://[2002:7f00:0001::1]/audio.mp3",
            "http://metadata.google.internal/computeMetadata/v1/",
            "https://example.com/bad url",
        )
        for url in engellenenler:
            with self.subTest(engellenen=url):
                self.assertFalse(guvenli_genel_url_mi(url), f"SSRF URL should be blocked: {url}")

        # Public IP literal allowed
        self.assertTrue(guvenli_genel_url_mi("https://93.184.216.34/media/track.mp3"))

        # Public domain resolving to public IP allowed
        sahte_public = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        with patch("cogs.muzik.yt_akisi.socket.getaddrinfo", return_value=sahte_public):
            self.assertTrue(guvenli_genel_url_mi("https://www.tiktok.com/@user/video/1234567890"))

        # Public-looking domain resolving to private IP MUST be blocked (DNS rebinding guard)
        sahte_private = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch("cogs.muzik.yt_akisi.socket.getaddrinfo", return_value=sahte_private):
            self.assertFalse(guvenli_genel_url_mi("https://evil.example.com/audio.mp3"))

        # DNS failure fails closed
        with patch("cogs.muzik.yt_akisi.socket.getaddrinfo", side_effect=socket.gaierror("nxdomain")):
            self.assertFalse(guvenli_genel_url_mi("https://nonexistent.invalid/audio.mp3"))

    async def test_redirect_ssrf_blocked_before_connecting_internal(self) -> None:
        ic_isabet = 0

        async def _ic_hedef(_req: web.Request) -> web.Response:
            nonlocal ic_isabet
            ic_isabet += 1
            return web.Response(status=200, text="SECRET")

        ic_app = web.Application()
        ic_app.router.add_get("/secret", _ic_hedef)
        ic_runner = web.AppRunner(ic_app)
        await ic_runner.setup()
        ic_port = _bos_port_bul()
        await web.TCPSite(ic_runner, "127.0.0.1", ic_port).start()

        async def _yonlendiren(_req: web.Request) -> web.Response:
            raise web.HTTPFound(location=f"http://127.0.0.1:{ic_port}/secret")

        dis_app = web.Application()
        dis_app.router.add_get("/redir.mp3", _yonlendiren)
        dis_runner = web.AppRunner(dis_app)
        await dis_runner.setup()
        dis_port = _bos_port_bul()
        await web.TCPSite(dis_runner, "127.0.0.1", dis_port).start()

        tmp_kasa = tempfile.TemporaryDirectory()
        sunucu = YerelYtAkisSunucusu(host="127.0.0.1", port=_bos_port_bul(), kasa_dizin=tmp_kasa.name)
        await sunucu.baslat()
        try:
            session = sunucu._oturum_getir()
            sonuc = await sunucu._ilk_64k_indir(
                session,
                f"http://127.0.0.1:{dis_port}/redir.mp3",
                {"Accept-Encoding": "identity"},
                "audio/mpeg",
                None,
                ssrf_kontrol=True,
            )
            self.assertIsNone(sonuc)
            self.assertEqual(ic_isabet, 0)
        finally:
            await sunucu.durdur()
            await dis_runner.cleanup()
            await ic_runner.cleanup()
            tmp_kasa.cleanup()

    async def test_universal_u_endpoint_streaming_and_scrubbing(self) -> None:
        payload = bytes((i * 53) % 256 for i in range(140_000))

        async def _mock_media(request: web.Request) -> web.Response:
            rng = request.headers.get("Range")
            toplam = len(payload)
            if rng and rng.startswith("bytes="):
                bas_s, son_s = rng[6:].split("-", 1)
                bas = int(bas_s)
                son = int(son_s) if son_s else toplam - 1
                son = min(son, toplam - 1)
                if bas >= toplam or son < bas:
                    return web.Response(status=416, headers={"Content-Range": f"bytes */{toplam}"})
                dilim = payload[bas : son + 1]
                return web.Response(
                    status=206,
                    body=dilim,
                    headers={
                        "Content-Type": "audio/webm",
                        "Accept-Ranges": "bytes",
                        "Content-Range": f"bytes {bas}-{son}/{toplam}",
                        "Content-Length": str(len(dilim)),
                    },
                )
            return web.Response(
                status=200,
                body=payload,
                headers={
                    "Content-Type": "audio/webm",
                    "Accept-Ranges": "bytes",
                    "Content-Length": str(toplam),
                },
            )

        mock_app = web.Application()
        mock_app.router.add_get("/clip.webm", _mock_media)
        mock_runner = web.AppRunner(mock_app)
        await mock_runner.setup()
        mock_port = _bos_port_bul()
        await web.TCPSite(mock_runner, "127.0.0.1", mock_port).start()

        tmp_kasa = tempfile.TemporaryDirectory()
        proxy_port = _bos_port_bul()
        sunucu = YerelYtAkisSunucusu(host="127.0.0.1", port=proxy_port, kasa_dizin=tmp_kasa.name)
        await sunucu.baslat()

        upstream_url = f"http://127.0.0.1:{mock_port}/clip.webm?expire={int(time.time()) + 3600}"
        hedef_url = "https://www.tiktok.com/@mezar/video/7400000000000000001"
        sahte_json = {
            "url": upstream_url,
            "ext": "webm",
            "protocol": "https",
            "vcodec": "none",
            "title": "Komik Klip #1",
            "uploader": "MezarTV",
            "duration": 42,
            "webpage_url": hedef_url,
            "thumbnail": "https://cdn.example.com/thumb.jpg",
            "extractor_key": "TikTok",
            "http_headers": {},
        }

        try:
            with (
                patch("cogs.muzik.yt_akisi.guvenli_genel_url_mi", return_value=True),
                patch.object(sunucu, "_ytdlp_json_al", new=AsyncMock(return_value=(sahte_json, ""))),
            ):
                medya = await sunucu.url_cozumle(hedef_url)
                self.assertIsInstance(medya, UrlMedyaBilgisi)
                assert medya is not None
                self.assertEqual(medya.baslik, "Komik Klip #1")
                self.assertEqual(medya.sanatci, "MezarTV")
                self.assertEqual(medya.sure_ms, 42_000)
                self.assertEqual(medya.kaynak_url, hedef_url)

                u_url = sunucu.url_akis_url(medya.anahtar)
                self.assertIn(f"/u/{medya.anahtar}.webm", u_url)

                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
                    # 403 bad token
                    async with session.get(f"http://127.0.0.1:{proxy_port}/u/{medya.anahtar}.webm?t=wrong") as r403:
                        self.assertEqual(r403.status, 403)
                    # 404 unknown key
                    async with session.get(f"http://127.0.0.1:{proxy_port}/u/deadbeef00112233.webm?t={sunucu._token}") as r404:
                        self.assertEqual(r404.status, 404)
                    # 200 full stream
                    async with session.get(u_url) as r200:
                        self.assertEqual(r200.status, 200)
                        self.assertEqual(await r200.read(), payload)
                    # 206 partial Range stream
                    async with session.get(u_url, headers={"Range": "bytes=1024-8191"}) as r206:
                        self.assertEqual(r206.status, 206)
                        self.assertEqual(r206.headers.get("Content-Range"), f"bytes 1024-8191/{len(payload)}")
                        self.assertEqual(await r206.read(), payload[1024:8192])

            # parca_bilgisi_cikar MUST scrub /u/ local proxy URL & identifier and keep original metadata
            vekil_parca = _sahte_parca(
                title="Unknown title",
                author="Unknown artist",
                length=0,
                uri=u_url,
                identifier=u_url,
                is_stream=True,
                extras={
                    "asil_baslik": medya.baslik,
                    "asil_sanatci": medya.sanatci,
                    "asil_sure_ms": medya.sure_ms,
                    "asil_url": medya.kaynak_url,
                    "asil_kapak": medya.kapak_url,
                    "asil_canli_mi": False,
                    "asil_id": f"u:{medya.anahtar}",
                },
            )
            bilgi = parca_bilgisi_cikar(vekil_parca)
            self.assertEqual(bilgi.baslik, "Komik Klip #1")
            self.assertEqual(bilgi.sanatci, "MezarTV")
            self.assertEqual(bilgi.url, hedef_url)
            self.assertNotIn("127.0.0.1", bilgi.url)
            self.assertNotIn("/u/", bilgi.url)
            self.assertNotIn(sunucu._token, bilgi.url)
            self.assertEqual(bilgi.kapak_url, "https://cdn.example.com/thumb.jpg")
            self.assertFalse(bilgi.canli_mi)
            self.assertEqual(bilgi.sure_ms, 42_000)

            # Without asil_url, /u/ local proxy URL MUST be scrubbed to empty string
            anon_u = _sahte_parca(
                title="Unknown title",
                author="Unknown artist",
                uri=u_url,
                identifier=u_url,
                extras={},
            )
            bilgi_anon = parca_bilgisi_cikar(anon_u)
            self.assertEqual(bilgi_anon.url, "")
            self.assertEqual(bilgi_anon.asil_id, "")
        finally:
            await sunucu.durdur()
            await mock_runner.cleanup()
            tmp_kasa.cleanup()


class TestVoiceRecoveryAndDirectUrlWiring(unittest.IsolatedAsyncioTestCase):
    def test_dugum_canli_mi_detects_zombie_websocket(self) -> None:
        canli_gorev = MagicMock()
        canli_gorev.done.return_value = False
        olu_gorev = MagicMock()
        olu_gorev.done.return_value = True

        canli_ws = SimpleNamespace(is_connected=lambda: True, keep_alive_task=canli_gorev)
        kopuk_ws = SimpleNamespace(is_connected=lambda: False, keep_alive_task=canli_gorev)
        cokmus_ws = SimpleNamespace(is_connected=lambda: True, keep_alive_task=olu_gorev)

        # Truly alive node
        self.assertTrue(
            _dugum_canli_mi(
                SimpleNamespace(
                    status=wavelink.NodeStatus.CONNECTED,
                    session_id="sess123",
                    _websocket=canli_ws,
                )
            )
        )
        # Zombie node: CONNECTED status, stale session_id, dead WS (exact CT106 failure mode)
        self.assertFalse(
            _dugum_canli_mi(
                SimpleNamespace(
                    status=wavelink.NodeStatus.CONNECTED,
                    session_id="s1xx26iesn4tx3ce",
                    _websocket=kopuk_ws,
                )
            )
        )
        # Zombie node: keep_alive_task crashed
        self.assertFalse(
            _dugum_canli_mi(
                SimpleNamespace(
                    status=wavelink.NodeStatus.CONNECTED,
                    session_id="sess123",
                    _websocket=cokmus_ws,
                )
            )
        )
        # Missing session_id
        self.assertFalse(
            _dugum_canli_mi(
                SimpleNamespace(
                    status=wavelink.NodeStatus.CONNECTED,
                    session_id=None,
                    _websocket=canli_ws,
                )
            )
        )

    async def test_voice_connect_cleans_stale_vc_and_retries_on_timeout(self) -> None:
        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            wait_until_ready=AsyncMock(),
            is_closed=lambda: False,
            get_channel=lambda cid: None,
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)

        stale_vc = MagicMock()
        stale_vc.connected = False
        stale_vc.channel = None
        stale_vc.disconnect = AsyncMock()
        stale_vc.cleanup = MagicMock()

        yeni_player = MagicMock(spec=MezarOynatici)
        yeni_player.bosta_sayaci_iptal = MagicMock()
        yeni_player.set_volume = AsyncMock()

        guild = SimpleNamespace(id=777, voice_client=stale_vc)
        ses_kanali = SimpleNamespace(
            id=888,
            connect=AsyncMock(
                side_effect=[
                    wavelink.ChannelTimeoutException("timeout"),
                    yeni_player,
                ]
            ),
        )

        with (
            patch.object(cog, "_dugum_hazir_mi", return_value=True),
            patch.object(cog, "_lavalink_yeniden_baglan", new=AsyncMock(return_value=True)) as mock_reconn,
            patch("cogs.muzik.cog.db.muzik_ayar_getir", new=AsyncMock(return_value={"son_ses": 70})),
        ):
            player, hata_kodu = await cog._kanala_baglan_guvenli(guild, ses_kanali, 555)

        self.assertIs(player, yeni_player)
        self.assertEqual(hata_kodu, "")
        self.assertGreaterEqual(stale_vc.disconnect.await_count, 1)
        self.assertGreaterEqual(stale_vc.cleanup.call_count, 1)
        mock_reconn.assert_awaited_once()
        self.assertEqual(ses_kanali.connect.await_count, 2)
        yeni_player.bosta_sayaci_iptal.assert_called_once()
        yeni_player.set_volume.assert_awaited_once_with(70)

    async def test_player_dispatch_voice_update_fast_fails_and_server_first_race(self) -> None:
        player = MezarOynatici.__new__(MezarOynatici)
        player._guild = SimpleNamespace(id=42)
        player._connected = False
        player._connection_event = asyncio.Event()
        player._ses_aktarim_hatasi = None
        player._voice_state = {
            "channel_id": "100",
            "voice": {"session_id": "sid", "token": "tok", "endpoint": "eu.discord.gg"},
        }
        player._node = SimpleNamespace(
            _update_player=AsyncMock(
                side_effect=wavelink.LavalinkException(
                    "Session not found",
                    data={
                        "timestamp": 1_700_000_000,
                        "status": 404,
                        "error": "Not Found",
                        "message": "Session not found",
                        "path": "/v4/sessions/stale/players/42",
                    },
                )
            )
        )
        player.disconnect = AsyncMock()
        player.cleanup = MagicMock()

        await player._dispatch_voice_update()
        # Must set _connection_event immediately so connect() does NOT hang 30s!
        self.assertTrue(player._connection_event.is_set())
        self.assertIsInstance(player._ses_aktarim_hatasi, wavelink.LavalinkException)
        player.disconnect.assert_awaited_once()

        # VOICE_SERVER_UPDATE-first race: on_voice_state_update triggers _dispatch_voice_update
        player2 = MezarOynatici.__new__(MezarOynatici)
        player2._guild = SimpleNamespace(id=43)
        player2._connected = False
        player2._connection_event = asyncio.Event()
        player2._ses_aktarim_hatasi = None
        player2._voice_state = {
            "voice": {"token": "tok2", "endpoint": "eu2.discord.gg"},
        }
        player2.client = SimpleNamespace(get_channel=lambda cid: SimpleNamespace(id=cid))
        player2._node = SimpleNamespace(_update_player=AsyncMock(return_value={}))
        await player2.on_voice_state_update({"channel_id": "200", "session_id": "sid2"})
        player2._node._update_player.assert_awaited_once()
        self.assertTrue(player2._connection_event.is_set())

    async def test_specific_video_url_preserved_without_music_filter_or_swap(self) -> None:
        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            get_channel=lambda cid: None,
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)

        # 1) Non-music YouTube URL loaded via Lavalink -> preserved verbatim (NOT rejected by music filter)
        yt_non_music = _sahte_parca(
            title="Lamine Yamal - Football is easy for him",
            author="SportsHD",
            length=190_000,
            uri="https://www.youtube.com/watch?v=XSafAp9sDAA",
            identifier="XSafAp9sDAA",
            extras={},
        )
        with patch("cogs.muzik.cog.parca_ara", new=AsyncMock(return_value=[yt_non_music])) as mock_ara:
            sonuc = await cog._sorgu_yukle("https://www.youtube.com/shorts/XSafAp9sDAA")
        self.assertEqual(len(sonuc), 1)
        self.assertEqual(sonuc[0].identifier, "XSafAp9sDAA")
        self.assertTrue(sonuc[0].extras.get("dogrudan_url"))
        mock_ara.assert_awaited_once_with(
            "https://www.youtube.com/watch?v=XSafAp9sDAA",
            zaman_asimi=8.0,
            oembed_yedek=False,
        )

        # 2) When Lavalink fails on a specific YT Shorts/live URL, falls back DIRECTLY to yt_akisi.url_cozumle
        medya_yt = UrlMedyaBilgisi(
            anahtar="0123456789abcdef",
            baslik="Exact Shorts Clip",
            sanatci="Creator",
            sure_ms=35_000,
            canli_mi=False,
            kaynak_url="https://www.youtube.com/watch?v=XSafAp9sDAA",
            kapak_url="https://i.ytimg.com/vi/XSafAp9sDAA/hqdefault.jpg",
            cikarici="Youtube",
        )
        vekil_track = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            length=0,
            uri="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            identifier="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            extras={},
        )

        async def _sahte_ara_yt(sorgu: str, **kw):
            if "/u/0123456789abcdef.webm" in sorgu:
                return [vekil_track]
            return []

        with (
            patch.object(type(cog.yt_akisi), "hazir", new_callable=PropertyMock, return_value=True),
            patch.object(cog.yt_akisi, "url_cozumle", new=AsyncMock(return_value=medya_yt)) as mock_uc,
            patch.object(cog.yt_akisi, "url_akis_url", return_value=vekil_track.uri),
            patch("cogs.muzik.cog.parca_ara", side_effect=_sahte_ara_yt),
        ):
            sonuc2 = await cog._sorgu_yukle("https://www.youtube.com/shorts/XSafAp9sDAA")
        self.assertEqual(len(sonuc2), 1)
        mock_uc.assert_awaited_once_with("https://www.youtube.com/watch?v=XSafAp9sDAA")
        bilgi2 = parca_bilgisi_cikar(sonuc2[0])
        self.assertEqual(bilgi2.baslik, "Exact Shorts Clip")
        self.assertEqual(bilgi2.url, "https://www.youtube.com/watch?v=XSafAp9sDAA")

        # 3) parca_hazirla MUST NOT re-bridge or swap a /u/ universal proxy track
        with patch.object(cog.yt_akisi, "cozumle", new=AsyncMock()) as mock_yt_coz:
            hazir = await cog.parca_hazirla(sonuc2[0])
        self.assertIs(hazir, sonuc2[0])
        mock_yt_coz.assert_not_awaited()

        # 4) on_wavelink_track_exception on /u/ universal proxy track NEVER falls back to random text search
        u_failed_track = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            uri="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            identifier="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            extras={
                "asil_baslik": "Exact Shorts Clip",
                "asil_sanatci": "Creator",
                "asil_url": "https://www.tiktok.com/@mezar/video/7400000000000000001",
                "evrensel_vekil": True,
                "dogrudan_url": True,
                "yedek_deneme": 1,
                "evrensel_kurtarma_denendi": True,
            },
        )
        fake_player = MezarOynatici.__new__(MezarOynatici)
        fake_player.metin_kanal_id = None
        fake_player._kurtarma_sayaci = 0
        fake_player._connected = True
        fake_player.bosta_gorev = None
        fake_player.queue = SimpleNamespace(is_empty=True)
        fake_player.play = AsyncMock()
        payload_exc = SimpleNamespace(player=fake_player, track=u_failed_track, exception="decode error")
        with (
            patch("cogs.muzik.cog.parca_ara", new=AsyncMock()) as mock_fallback_ara,
            patch.object(cog, "_bosta_ayrilma_planla") as mock_idle,
        ):
            await cog.on_wavelink_track_exception(payload_exc)
        mock_fallback_ara.assert_not_awaited()
        fake_player.play.assert_not_awaited()
        mock_idle.assert_called_once()

        # 5) SSRF private URL MUST be blocked before Lavalink or yt-dlp
        with (
            patch("cogs.muzik.cog.parca_ara", new=AsyncMock()) as mock_ssrf_ara,
            patch.object(cog.yt_akisi, "url_cozumle", new=AsyncMock()) as mock_ssrf_uc,
        ):
            ssrf_sonuc = await cog._sorgu_yukle("http://169.254.169.254/latest/meta-data/")
        self.assertEqual(ssrf_sonuc, [])
        mock_ssrf_ara.assert_not_awaited()
        mock_ssrf_uc.assert_not_awaited()

    async def test_autocomplete_10062_not_found_and_tight_timeout_budget(self) -> None:
        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            get_channel=lambda cid: None,
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)

        # 1) discord.NotFound (10062 Unknown Interaction) swallowed cleanly
        sahte_resp = SimpleNamespace(status=404, reason="Not Found")
        not_found = discord.NotFound(sahte_resp, {"code": 10062, "message": "Unknown interaction"})
        inter = SimpleNamespace(user=SimpleNamespace(id=123), is_expired=lambda: False)
        with patch.object(cog.otomatik_tamamlama, "secenekleri_getir", new=AsyncMock(side_effect=not_found)):
            self.assertEqual(await cog._sarki_otomatik_tamamla(inter, "ceza"), [])

        # 2) Expired interaction returns [] immediately without searching
        expired_inter = SimpleNamespace(user=SimpleNamespace(id=123), is_expired=lambda: True)
        with patch.object(cog.otomatik_tamamlama, "secenekleri_getir", new=AsyncMock()) as mock_sec:
            self.assertEqual(await cog._sarki_otomatik_tamamla(expired_inter, "ceza"), [])
        mock_sec.assert_not_awaited()

        # 3) OtomatikTamamlamaOnbellek enforces tight <= 1.8s wall-clock budget even if search stalls
        onbellek = OtomatikTamamlamaOnbellek(debounce_sn=0.02)

        async def _yavas_ara(sorgu: str, **kw):
            await asyncio.sleep(5.0)
            return []

        with (
            patch.dict(wavelink.Pool._Pool__nodes, {"ana": object()}, clear=False),
            patch("cogs.muzik.arama.parca_ara", side_effect=_yavas_ara),
        ):
            t0 = time.monotonic()
            secenekler = await onbellek.secenekleri_getir(77, "yavas sorgu")
            sure = time.monotonic() - t0
        self.assertEqual(secenekler, [])
        self.assertLessEqual(sure, OTOMATIK_TAMAMLAMA_TOPLAM_SURE_SN + 0.35)


class TestZeroDropSessionAndPhases(unittest.IsolatedAsyncioTestCase):
    async def test_sqlite_muzik_oturumlari_crud_and_expiry_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_yol = os.path.join(tmpdir, "test_sessions.db")
            vt = Veritabani(yol=db_yol)
            await vt.kur()
            try:
                veri_1 = {
                    "mevcut_parca": {"baslik": "Kriminal", "asil_id": "K-l1Z-GDVWY"},
                    "konum_ms": 42_000,
                    "sira": [{"baslik": "Yerli Plaka", "asil_id": "VndAELY4uxY"}],
                    "tekrar_modu": "loop_all",
                    "oto_calma": True,
                    "aktif_filtre": "bass",
                    "ses": 65,
                }
                veri_2 = {
                    "mevcut_parca": {"baslik": "Eski Oturum", "asil_id": "dQw4w9WgXcQ"},
                    "konum_ms": 10_000,
                    "sira": [],
                }
                await vt.muzik_oturum_kaydet(1001, 2001, 3001, veri_1)
                await vt.muzik_oturum_kaydet(1002, 2002, None, veri_2)

                # Upsert overwrites cleanly for same guild
                veri_1["konum_ms"] = 55_000
                await vt.muzik_oturum_kaydet(1001, 2001, 3009, veri_1)

                # Backdate guild 1002 beyond expiry threshold (1000s old)
                await vt.calistir(
                    "UPDATE muzik_oturumlari SET guncelleme_ts = ? WHERE guild_id = ?",
                    (time.time() - 1000.0, 1002),
                )

                aktifler = await vt.muzik_oturumlari_getir(azami_yas_sn=600.0)
                self.assertEqual(len(aktifler), 1)
                kayit = aktifler[0]
                self.assertEqual(kayit["guild_id"], 1001)
                self.assertEqual(kayit["ses_kanali_id"], 2001)
                self.assertEqual(kayit["metin_kanal_id"], 3009)
                self.assertEqual(kayit["veri"]["konum_ms"], 55_000)
                self.assertEqual(kayit["veri"]["aktif_filtre"], "bass")

                # Expired row 1002 must have been pruned from SQLite
                kalan = await vt.sorgu_hepsi("SELECT guild_id FROM muzik_oturumlari")
                self.assertEqual([int(r["guild_id"]) for r in kalan], [1001])

                # Explicit delete removes row
                await vt.muzik_oturum_sil(1001)
                self.assertEqual(await vt.muzik_oturumlari_getir(azami_yas_sn=600.0), [])
            finally:
                await vt.kapat()

    async def test_session_serialize_save_unload_and_auto_restore(self) -> None:
        mevcut_parca = _sahte_parca(
            title="Kriminal",
            author="UZI",
            length=146_000,
            uri="https://www.youtube.com/watch?v=K-l1Z-GDVWY",
            identifier="K-l1Z-GDVWY",
            artwork="https://i.ytimg.com/vi/K-l1Z-GDVWY/hqdefault.jpg",
            extras={"asil_isrc": "TR0012345678"},
        )
        sira_parca = _sahte_parca(
            title="Yerli Plaka",
            author="Ceza",
            length=240_000,
            uri="https://www.youtube.com/watch?v=VndAELY4uxY",
            identifier="VndAELY4uxY",
            extras={},
        )
        seri = _parca_serilestir(mevcut_parca, isteyen_id=4242)
        self.assertEqual(seri["baslik"], "Kriminal")
        self.assertEqual(seri["sanatci"], "UZI")
        self.assertEqual(seri["asil_id"], "K-l1Z-GDVWY")
        self.assertEqual(seri["isrc"], "TR0012345678")
        self.assertEqual(seri["isteyen_id"], 4242)
        self.assertFalse(seri["radyo_mu"])
        self.assertFalse(seri["evrensel_url_mi"])

        # Prepare mock active player for _oturum_kaydet & cog_unload flush
        class _SahteKuyruk(list):
            def __init__(self, ogeler=()):
                super().__init__(ogeler)
                self.mode = wavelink.QueueMode.loop_all

            @property
            def is_empty(self) -> bool:
                return len(self) == 0

            async def put_wait(self, item):
                self.append(item)

        aktif_player = MezarOynatici.__new__(MezarOynatici)
        aktif_player._guild = SimpleNamespace(id=501)
        aktif_player._connected = True
        aktif_player.channel = SimpleNamespace(id=601)
        aktif_player.metin_kanal_id = 701
        aktif_player._current = mevcut_parca
        aktif_player.queue = _SahteKuyruk([sira_parca])
        aktif_player.oto_calma = True
        aktif_player._oto_capa_parca = mevcut_parca
        aktif_player.aktif_filtre = "bass"
        aktif_player._volume = 72
        aktif_player._isteyenler = {"K-l1Z-GDVWY": 4242}

        insan = SimpleNamespace(bot=False)
        dolu_ses_kanali = SimpleNamespace(id=601, members=[insan], connect=AsyncMock())
        bos_ses_kanali = SimpleNamespace(id=602, members=[SimpleNamespace(bot=True)], connect=AsyncMock())
        guild_dolu = SimpleNamespace(
            id=501,
            voice_client=None,
            get_channel=lambda cid: dolu_ses_kanali if cid == 601 else None,
        )
        guild_bos = SimpleNamespace(
            id=502,
            voice_client=None,
            get_channel=lambda cid: bos_ses_kanali if cid == 602 else None,
        )
        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            wait_until_ready=AsyncMock(),
            is_closed=lambda: False,
            get_channel=lambda cid: None,
            get_guild=lambda gid: {501: guild_dolu, 502: guild_bos}.get(gid),
            guilds=[guild_dolu, guild_bos],
            voice_clients=[aktif_player],
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)
        self.assertEqual(cog.otomatik_tamamlama._on_hazirla_cb, cog.yt_akisi.on_hazirla)

        kaydedilen: list[tuple[int, int, int | None, dict[str, object]]] = []

        async def _mock_kaydet(gid, sid, tid, veri):
            kaydedilen.append((gid, sid, tid, veri))

        with (
            patch.object(MezarOynatici, "position", new_callable=PropertyMock, return_value=45_000),
            patch("cogs.muzik.cog.db.muzik_oturum_kaydet", side_effect=_mock_kaydet),
            patch.object(cog.yt_akisi, "durdur", new=AsyncMock()),
            patch("cogs.muzik.cog.deezer_oturumu_kapat", new=AsyncMock()),
        ):
            await cog.cog_unload()

        self.assertEqual(len(kaydedilen), 1)
        self.assertEqual(kaydedilen[0][0], 501)
        self.assertEqual(kaydedilen[0][3]["konum_ms"], 45_000)
        self.assertEqual(kaydedilen[0][3]["tekrar_modu"], "loop_all")
        self.assertEqual(len(kaydedilen[0][3]["sira"]), 1)

        # Auto-restore: empty voice channel 502 is deleted & skipped; populated 501 restores + seeks + filters
        yeni_player = MezarOynatici.__new__(MezarOynatici)
        yeni_player._guild = guild_dolu
        yeni_player._connected = True
        yeni_player.channel = dolu_ses_kanali
        yeni_player.metin_kanal_id = None
        yeni_player.queue = _SahteKuyruk()
        yeni_player.oto_calma = False
        yeni_player._oto_capa_parca = None
        yeni_player.aktif_filtre = "kapali"
        yeni_player._kurtarma_sayaci = 0
        yeni_player._isteyenler = {}
        yeni_player._on_hazir_oto_surum = 0
        yeni_player._on_hazir_oto_parca = None
        yeni_player._on_hazir_oto_gorev = None
        yeni_player.set_volume = AsyncMock()
        yeni_player.play = AsyncMock()
        yeni_player.seek = AsyncMock()

        sahte_kayitlar = [
            {
                "guild_id": 502,
                "ses_kanali_id": 602,
                "metin_kanal_id": 702,
                "veri": kaydedilen[0][3],
                "guncelleme_ts": time.time(),
            },
            {
                "guild_id": 501,
                "ses_kanali_id": 601,
                "metin_kanal_id": 701,
                "veri": kaydedilen[0][3],
                "guncelleme_ts": time.time(),
            },
        ]

        with (
            patch.object(cog, "_dugum_hazir_mi", return_value=True),
            patch(
                "cogs.muzik.cog.db.muzik_oturumlari_getir",
                new=AsyncMock(side_effect=[sahte_kayitlar, [sahte_kayitlar[1]]]),
            ),
            patch("cogs.muzik.cog.db.muzik_oturum_sil", new=AsyncMock()) as mock_sil,
            patch.object(cog, "_kanala_baglan_guvenli", new=AsyncMock(return_value=(yeni_player, ""))),
            patch.object(
                cog,
                "_serilestirilmis_parca_coz",
                new=AsyncMock(side_effect=[mevcut_parca, sira_parca]),
            ),
            patch.object(cog, "parca_hazirla", new=AsyncMock(return_value=mevcut_parca)),
            patch.object(cog, "filtre_uygula", new=AsyncMock(return_value="bass")) as mock_filtre,
            patch.object(cog, "panel_guncelle_planla"),
            patch.object(cog, "_siradakini_on_hazirla"),
        ):
            kurtarilan = await cog._oturumlari_kurtar(gecikme_sn=0.0)
            await asyncio.sleep(0.05)
            # Second call in same session must NOT double-restore guild 501
            kurtarilan_ikinci = await cog._oturumlari_kurtar(gecikme_sn=0.0)

        self.assertEqual(kurtarilan, 1)
        self.assertEqual(kurtarilan_ikinci, 0)
        mock_sil.assert_awaited_once_with(502)
        yeni_player.set_volume.assert_awaited_once_with(72)
        self.assertEqual(yeni_player.queue.mode, wavelink.QueueMode.loop_all)
        yeni_player.play.assert_awaited_once_with(mevcut_parca, replace=True)
        yeni_player.seek.assert_awaited_once_with(45_000)
        mock_filtre.assert_awaited_once_with(yeni_player, "bass")
        self.assertIs(yeni_player._oto_capa_parca, mevcut_parca)
        self.assertEqual(len(yeni_player.queue), 1)

    async def test_autocomplete_predictive_prewarm_and_cooldown(self) -> None:
        tetiklenen: list[str] = []
        onbellek = OtomatikTamamlamaOnbellek(
            debounce_sn=0.01,
            on_hazirla_cb=lambda vid: tetiklenen.append(vid),
            on_hazirla_soguma_sn=3.0,
        )
        parca_a = _sahte_parca(
            title="Kriminal",
            author="UZI",
            identifier="K-l1Z-GDVWY",
            uri="https://www.youtube.com/watch?v=K-l1Z-GDVWY",
        )
        parca_b = _sahte_parca(
            title="Yerli Plaka",
            author="Ceza",
            identifier="VndAELY4uxY",
            uri="https://www.youtube.com/watch?v=VndAELY4uxY",
        )

        async def _sahte_ara(sorgu: str, **kw):
            return [parca_a] if "kri" in sorgu.lower() else [parca_b]

        with (
            patch.dict(wavelink.Pool._Pool__nodes, {"ana": object()}, clear=False),
            patch("cogs.muzik.arama.parca_ara", side_effect=_sahte_ara),
        ):
            # Query shorter than 4 chars -> does NOT pre-warm
            await onbellek.secenekleri_getir(10, "kri")
            self.assertEqual(tetiklenen, [])

            # Query >= 4 chars -> fires pre-warm immediately for top result
            await onbellek.secenekleri_getir(10, "kriminal")
            self.assertEqual(tetiklenen, ["K-l1Z-GDVWY"])

            # Within 3s cooldown for same user -> suppressed
            await onbellek.secenekleri_getir(10, "yerli plaka")
            self.assertEqual(tetiklenen, ["K-l1Z-GDVWY"])

            # Different user -> not blocked by user 10's cooldown
            await onbellek.secenekleri_getir(20, "yerli plaka")
            self.assertEqual(tetiklenen, ["K-l1Z-GDVWY", "VndAELY4uxY"])

            # After 3s cooldown passes for user 10 -> fires again
            onbellek._son_on_hazirla[10] -= 3.5
            await onbellek.secenekleri_getir(10, "yerli plaka")
            self.assertEqual(tetiklenen, ["K-l1Z-GDVWY", "VndAELY4uxY", "VndAELY4uxY"])

    async def test_muzik_disi_mi_anchor_policy_and_autoplay_guard(self) -> None:
        # Domain & title classification
        self.assertTrue(muzik_disi_mi("Komik Video", "MezarTV", "https://www.tiktok.com/@mezar/video/123"))
        self.assertTrue(muzik_disi_mi("Gündem", "Haber", "https://x.com/user/status/123456"))
        self.assertTrue(muzik_disi_mi("Short Clip", "Creator", "https://www.youtube.com/shorts/XSafAp9sDAA"))
        self.assertTrue(muzik_disi_mi("Lamine Yamal - Football Highlights 2026", "SportsHD", "https://www.youtube.com/watch?v=abcdefghijk"))
        self.assertFalse(muzik_disi_mi("Kriminal", "UZI", "https://www.youtube.com/watch?v=K-l1Z-GDVWY"))
        self.assertFalse(muzik_disi_mi("Yerli Plaka", "Ceza", "https://open.spotify.com/track/12345"))
        self.assertFalse(muzik_disi_mi("Nightcall", "Kavinsky", "https://soundcloud.com/kavinsky/nightcall"))

        # capa_kaydet preserves existing music anchor when TikTok/X/football/live clip plays
        player = MezarOynatici.__new__(MezarOynatici)
        player._oto_capa_parca = None
        player._connected = True
        player.channel = SimpleNamespace(id=100)
        player.oto_calma = True
        player._current = None
        player.queue = SimpleNamespace(is_empty=True)
        player._calinan_idler = deque(maxlen=60)
        player._calinan_basliklar = deque(maxlen=40)
        player._calinan_sanatcilar = deque(maxlen=10)
        player._kurtarma_sayaci = 0
        player._on_hazir_oto_parca = None
        player.play = AsyncMock()

        muzik_parca = _sahte_parca(
            title="Kriminal",
            author="UZI",
            identifier="K-l1Z-GDVWY",
            uri="https://www.youtube.com/watch?v=K-l1Z-GDVWY",
        )
        tiktok_klip = _sahte_parca(
            title="Komik Klip",
            author="Creator",
            identifier="u:0123456789abcdef",
            uri="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            extras={
                "asil_baslik": "Komik Klip",
                "asil_sanatci": "Creator",
                "asil_url": "https://www.tiktok.com/@mezar/video/999",
                "evrensel_vekil": True,
            },
        )
        futbol_klip = _sahte_parca(
            title="Best Football Goals & Highlights 2026",
            author="SportsHD",
            identifier="sp111111111",
            uri="https://www.youtube.com/watch?v=sp111111111",
        )
        canli_yayin = _sahte_parca(
            title="24/7 Haber",
            author="TV",
            identifier="lv222222222",
            uri="https://www.youtube.com/watch?v=lv222222222",
            is_stream=True,
        )

        # Standalone non-music clips must NOT set an anchor
        player.capa_kaydet(tiktok_klip)
        player.capa_kaydet(futbol_klip)
        player.capa_kaydet(canli_yayin)
        self.assertIsNone(player._oto_capa_parca)

        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            get_channel=lambda cid: None,
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)

        # Standalone non-music clip with NO anchor -> _oto_parca_sec_ve_cal returns False without guessing
        with patch("cogs.muzik.cog.benzer_parca_oner", new=AsyncMock()) as mock_oner:
            sonuc_yok = await cog._oto_parca_sec_ve_cal(player, tiktok_klip)
        self.assertFalse(sonuc_yok)
        mock_oner.assert_not_awaited()

        # Once a genuine music track plays, it becomes anchor; subsequent TikTok/football clips preserve it
        player.capa_kaydet(muzik_parca)
        self.assertIs(player._oto_capa_parca, muzik_parca)
        player.capa_kaydet(tiktok_klip)
        player.capa_kaydet(futbol_klip)
        player.capa_kaydet(canli_yayin)
        self.assertIs(player._oto_capa_parca, muzik_parca)

        # When TikTok clip finishes with an existing music anchor -> uses music anchor as seed!
        onerilen = _sahte_parca(
            title="CEHENNEM",
            author="UZI",
            identifier="fzvc0m5MHKg",
            uri="https://www.youtube.com/watch?v=fzvc0m5MHKg",
        )
        with (
            patch("cogs.muzik.cog.benzer_parca_oner", new=AsyncMock(return_value=onerilen)) as mock_oner2,
            patch.object(cog, "parca_hazirla", new=AsyncMock(return_value=onerilen)),
            patch.object(cog, "panel_guncelle_planla"),
        ):
            sonuc_var = await cog._oto_parca_sec_ve_cal(player, tiktok_klip)
        self.assertTrue(sonuc_var)
        mock_oner2.assert_awaited_once()
        self.assertIs(mock_oner2.await_args.args[0], muzik_parca)

    async def test_sahibe_dm_uyar_cooldown_and_consecutive_track_failures(self) -> None:
        sahip = SimpleNamespace(id=777777, send=AsyncMock())
        bot = SimpleNamespace(
            tree=SimpleNamespace(add_command=MagicMock(), remove_command=MagicMock()),
            get_channel=lambda cid: None,
            get_user=lambda uid: sahip if uid == 777777 else None,
            fetch_user=AsyncMock(return_value=sahip),
            application_info=AsyncMock(return_value=SimpleNamespace(owner=sahip, team=None)),
            user=SimpleNamespace(id=999),
        )
        cog = MuzikCog(bot)

        with patch.dict(os.environ, {"BOT_SAHIBI_ID": "777777"}, clear=False):
            await cog._sahibe_dm_uyar("lavalink_kopma", "Lavalink yeniden bağlanamadı")
            self.assertEqual(sahip.send.await_count, 1)
            self.assertIn("MezarBot Sağlık Uyarısı", sahip.send.await_args.args[0])

            # Duplicate within 15-min cooldown is suppressed
            await cog._sahibe_dm_uyar("lavalink_kopma", "Tekrar uyarı")
            self.assertEqual(sahip.send.await_count, 1)

            # Different key still fires
            await cog._sahibe_dm_uyar("ses_baglanti", "Ses bağlantısı koptu")
            self.assertEqual(sahip.send.await_count, 2)

            # After 15-min cooldown elapses, same key fires again
            cog._dm_soguma["lavalink_kopma"] -= DM_UYARI_SOGUMA_SN + 1.0
            await cog._sahibe_dm_uyar("lavalink_kopma", "Hâlâ kapalı")
            self.assertEqual(sahip.send.await_count, 3)

        # Consecutive track playback exceptions >= 3 triggers akis_hatasi DM; track_start resets counter
        fake_player = MezarOynatici.__new__(MezarOynatici)
        fake_player.metin_kanal_id = None
        fake_player._kurtarma_sayaci = 0
        fake_player._connected = True
        fake_player.bosta_gorev = None
        fake_player.queue = SimpleNamespace(is_empty=True)
        fake_player._calinan_idler = deque(maxlen=60)
        fake_player._calinan_basliklar = deque(maxlen=40)
        fake_player._calinan_sanatcilar = deque(maxlen=10)
        fake_player.bosta_sayaci_iptal = MagicMock()
        fake_player.play = AsyncMock()
        bozuk_parca = _sahte_parca(
            title="Bozuk Klip",
            author="X",
            uri="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            identifier="http://127.0.0.1:2339/u/0123456789abcdef.webm?t=tok",
            extras={"evrensel_vekil": True, "yedek_deneme": 1, "evrensel_kurtarma_denendi": True},
        )
        payload_exc = SimpleNamespace(player=fake_player, track=bozuk_parca, exception="decode error")
        with (
            patch.object(cog, "_sahibe_dm_uyar", new=AsyncMock()) as mock_dm,
            patch.object(cog, "_bosta_ayrilma_planla"),
            patch.object(cog, "_siradakini_on_hazirla"),
            patch.object(cog, "panel_guncelle_planla"),
        ):
            for _ in range(ARDISIK_AKIS_HATA_ESIGI - 1):
                await cog.on_wavelink_track_exception(payload_exc)
            mock_dm.assert_not_awaited()
            await cog.on_wavelink_track_exception(payload_exc)
            mock_dm.assert_awaited_once()
            self.assertEqual(mock_dm.await_args.args[0], "akis_hatasi")

            # Successful start resets consecutive failure counter
            await cog.on_wavelink_track_start(SimpleNamespace(player=fake_player, track=bozuk_parca))
            self.assertEqual(cog._ardisik_akis_hatasi, 0)

    async def test_warm_ytdlp_path_and_subprocess_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            sunucu = YerelYtAkisSunucusu(host="127.0.0.1", port=_bos_port_bul(), kasa_dizin=tmpdir)
            yakalanan_opts: list[dict[str, object]] = []

            class _SahteYoutubeDL:
                def __init__(self, opts):
                    yakalanan_opts.append(dict(opts))

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def extract_info(self, url, download=False):
                    return {
                        "url": "https://cdn.example.com/audio.webm",
                        "ext": "webm",
                        "title": "Warm Track",
                        "uploader": "Artist",
                        "duration": 180,
                        "http_headers": {"User-Agent": "WarmUA"},
                    }

            try:
                # 1) Warm in-process yt_dlp path
                with (
                    patch("cogs.muzik.yt_akisi._YTDLP_MODUL", SimpleNamespace(YoutubeDL=_SahteYoutubeDL)),
                    patch.object(sunucu, "_ytdlp_json_subprocess", new=AsyncMock()) as mock_sub,
                ):
                    veri, hata = await sunucu._ytdlp_json_al(
                        "https://www.youtube.com/watch?v=K-l1Z-GDVWY",
                        ("--extractor-args", "youtube:player_client=visionos"),
                    )
                    istat = sunucu.kasa_istatistik()

                self.assertIsNotNone(veri)
                assert veri is not None
                self.assertEqual(veri["url"], "https://cdn.example.com/audio.webm")
                self.assertEqual(hata, "")
                mock_sub.assert_not_awaited()
                self.assertTrue(istat["sicak_ytdlp"])
                self.assertEqual(
                    yakalanan_opts[0].get("extractor_args"),
                    {"youtube": {"player_client": ["visionos"]}},
                )

                # 2) Subprocess fallback when _YTDLP_MODUL is None
                sahte_sub_veri = {"url": "https://cdn.example.com/sub.webm", "ext": "webm"}
                with (
                    patch("cogs.muzik.yt_akisi._YTDLP_MODUL", None),
                    patch.object(
                        sunucu,
                        "_ytdlp_json_subprocess",
                        new=AsyncMock(return_value=(sahte_sub_veri, "")),
                    ) as mock_sub2,
                ):
                    veri2, hata2 = await sunucu._ytdlp_json_al(
                        "https://www.youtube.com/watch?v=K-l1Z-GDVWY",
                        ("--extractor-args", "youtube:player_client=visionos"),
                    )
                    istat2 = sunucu.kasa_istatistik()

                self.assertEqual(veri2, sahte_sub_veri)
                self.assertEqual(hata2, "")
                mock_sub2.assert_awaited_once()
                self.assertFalse(istat2["sicak_ytdlp"])
            finally:
                await sunucu.durdur()


class TestDiscordVoiceEdgeCases(unittest.IsolatedAsyncioTestCase):
    """Discord/Wavelink/Lavalink uç senaryo testleri: kick, kanal taşıma, stuck, WS 4014, eşzamanlı bağlanma, Durdur."""

    def _sahte_oynatici_olustur(self, *, guild_id: int = 555, connected: bool = True) -> MezarOynatici:
        p = object.__new__(MezarOynatici)
        p._guild = SimpleNamespace(id=guild_id)
        p._connected = connected
        p.metin_kanal_id = 888
        p.panel_kanal_id = 888
        p.panel_mesaj_id = 999
        p.onceki_parcalar = [_sahte_parca(title="Eski Şarkı", identifier="old12345678")]
        p.bosta_gorev = None
        p.oto_calma = True
        p.aktif_filtre = "bass"
        p._kurtarma_sayaci = 3
        p._calinan_idler = deque(maxlen=60)
        p._calinan_basliklar = deque(maxlen=40)
        p._calinan_sanatcilar = deque(maxlen=10)
        p._oto_capa_parca = _sahte_parca(title="Çapa", identifier="cap12345678")
        p._liste_yukleme_gorevi = None
        p._isteyenler = {}
        p._on_hazir_oto_parca = None
        p._on_hazir_oto_gorev = None
        p._on_hazir_oto_surum = 0
        p._ses_aktarim_hatasi = None
        p._current = _sahte_parca(title="Çalan", identifier="cur12345678")
        p.channel = SimpleNamespace(id=777, members=[])
        kuyruk = MagicMock()
        kuyruk.mode = wavelink.QueueMode.loop_all
        kuyruk.is_empty = False
        kuyruk.clear = MagicMock(side_effect=lambda: setattr(kuyruk, "is_empty", True))
        kuyruk.get = MagicMock(return_value=_sahte_parca(title="Sıradaki", identifier="nxt12345678"))
        p.queue = kuyruk
        p.auto_queue = MagicMock()
        p.auto_queue.clear = MagicMock()
        p.disconnect = AsyncMock()
        p.cleanup = MagicMock()
        p.play = AsyncMock()
        p.stop = AsyncMock()
        p.set_filters = AsyncMock()
        p.set_volume = AsyncMock()
        return p

    async def test_kick_from_voice_wipes_session_queue_filters_and_never_resumes(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        sahte_bot.is_closed.return_value = False
        cog = MuzikCog(sahte_bot)

        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        guild = SimpleNamespace(id=555, voice_client=player)
        player._guild = guild
        bot_member = SimpleNamespace(id=1000, guild=guild, bot=True)

        with (
            patch.object(cog, "_oturum_sil_guvenli", new=AsyncMock()) as mock_sil,
            patch.object(cog.panel, "sil_sunucu_paneli", new=AsyncMock()) as mock_panel_sil,
        ):
            before = SimpleNamespace(channel=SimpleNamespace(id=777), mute=False)
            after = SimpleNamespace(channel=None, mute=False)
            await cog.on_voice_state_update(bot_member, before, after)

        mock_sil.assert_awaited_once_with(555)
        mock_panel_sil.assert_awaited_once_with(555, player)
        player.queue.clear.assert_called_once()
        player.auto_queue.clear.assert_called_once()
        self.assertEqual(player.onceki_parcalar, [])
        self.assertIsNone(player._oto_capa_parca)
        self.assertEqual(player.aktif_filtre, "kapali")
        self.assertFalse(player.oto_calma)
        self.assertEqual(player._kurtarma_sayaci, 4)
        player.disconnect.assert_awaited_once()
        player.cleanup.assert_called_once()

    async def test_kick_during_track_end_prepare_aborts_ghost_playback(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        player.queue.mode = wavelink.QueueMode.normal

        async def _yavas_hazirla(parca, **kwargs):
            # Parça hazırlanırken bot sesten atılmış olsun (_kurtarma_sayaci artar)
            player._kurtarma_sayaci += 1
            return parca

        payload = SimpleNamespace(
            player=player,
            track=_sahte_parca(title="Biten", identifier="fin12345678"),
            reason="finished",
        )
        with patch.object(cog, "parca_hazirla", side_effect=_yavas_hazirla):
            await cog.on_wavelink_track_end(payload)

        player.play.assert_not_awaited()

    async def test_bot_moved_to_empty_populated_and_stage_channel(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        player.bosta_sayaci_iptal = MagicMock()
        guild = SimpleNamespace(id=555, voice_client=player)
        player._guild = guild
        bot_member = SimpleNamespace(id=1000, guild=guild, bot=True, edit=AsyncMock())

        bos_kanal = SimpleNamespace(id=801, members=[SimpleNamespace(id=1000, bot=True)])
        dolu_kanal = SimpleNamespace(id=802, members=[SimpleNamespace(id=1000, bot=True), SimpleNamespace(id=2000, bot=False)])
        stage_kanal = MagicMock(spec=discord.StageChannel)
        stage_kanal.id = 803
        stage_kanal.members = [SimpleNamespace(id=2000, bot=False)]

        with patch.object(cog, "_bosta_ayrilma_planla") as mock_bosta:
            # Boş kanala taşındı -> boşta ayrılma başlar
            await cog.on_voice_state_update(
                bot_member, SimpleNamespace(channel=dolu_kanal, mute=False), SimpleNamespace(channel=bos_kanal, mute=False)
            )
            mock_bosta.assert_called_once()

            # Dolu Stage kanalına taşındı -> boşta sayaç iptal + suppress=False
            await cog.on_voice_state_update(
                bot_member, SimpleNamespace(channel=bos_kanal, mute=False), SimpleNamespace(channel=stage_kanal, mute=False)
            )
            player.bosta_sayaci_iptal.assert_called_once()
            bot_member.edit.assert_awaited_once_with(suppress=False)

    async def test_track_stuck_advances_and_ws_4014_cleans_up(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        guild = SimpleNamespace(id=555, voice_client=player, me=SimpleNamespace(voice=None))
        player._guild = guild

        with patch.object(cog, "sonraki_cal", new=AsyncMock()) as mock_sonraki:
            await cog.on_wavelink_track_stuck(
                SimpleNamespace(player=player, track=_sahte_parca(title="Donan"), threshold=10_000)
            )
            mock_sonraki.assert_awaited_once_with(player)

        with patch.object(cog, "_oynatici_tam_temizle", new=AsyncMock()) as mock_temizle:
            await cog.on_wavelink_websocket_closed(
                SimpleNamespace(player=player, code=4014, by_remote=True, reason="Disconnected")
            )
            mock_temizle.assert_awaited_once_with(555, player, baglantiyi_kes=True)

    async def test_track_stuck_recovers_same_track_once_at_position_then_skips(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        player._guild = SimpleNamespace(id=555, voice_client=player)
        player._current = _sahte_parca(
            title="Kaçan Kurtulur",
            author="Killa Hakan",
            length=182_000,
            uri="https://www.youtube.com/watch?v=uKs9Q9uaPaw",
            identifier="uKs9Q9uaPaw",
            extras={"asil_id": "uKs9Q9uaPaw", "asil_baslik": "Kaçan Kurtulur", "asil_sure_ms": 182_000},
        )
        vekil_parca = _sahte_parca(
            title="Unknown title",
            author="Unknown artist",
            length=0,
            uri="http://127.0.0.1:2339/stream/uKs9Q9uaPaw.webm?t=tok",
            identifier="http://127.0.0.1:2339/stream/uKs9Q9uaPaw.webm?t=tok",
            extras={},
        )
        with (
            patch.object(type(cog.yt_akisi), "hazir", new_callable=PropertyMock, return_value=True),
            patch.object(MezarOynatici, "position", new_callable=PropertyMock, return_value=18_000),
            patch.object(cog.yt_akisi, "onbellek_gecersiz_kil") as mock_inv,
            patch.object(cog.yt_akisi, "cozumle", new=AsyncMock(return_value=True)) as mock_coz,
            patch("cogs.muzik.cog.parca_ara", new=AsyncMock(return_value=[vekil_parca])),
            patch.object(cog, "panel_guncelle_planla"),
            patch.object(cog, "sonraki_cal", new=AsyncMock()) as mock_sonraki,
        ):
            await cog.on_wavelink_track_stuck(
                SimpleNamespace(player=player, track=player._current, threshold=10_000)
            )
            mock_inv.assert_called_once_with("uKs9Q9uaPaw")
            mock_coz.assert_awaited_once_with("uKs9Q9uaPaw")
            player.play.assert_awaited_once_with(vekil_parca, replace=True, start=18_000)
            self.assertTrue(vekil_parca.extras.get("stuck_kurtarma_denendi"))
            mock_sonraki.assert_not_awaited()

            # Second stuck event on the already-recovered track MUST advance via sonraki_cal
            await cog.on_wavelink_track_stuck(
                SimpleNamespace(player=player, track=vekil_parca, threshold=10_000)
            )
            mock_sonraki.assert_awaited_once_with(player)

    async def test_concurrent_connect_serialized_by_per_guild_lock(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        ses_kanali = SimpleNamespace(id=777)
        player.channel = ses_kanali
        guild = SimpleNamespace(id=555, voice_client=None, me=None)

        connect_sayisi = 0

        async def _yavas_connect(**kwargs):
            nonlocal connect_sayisi
            connect_sayisi += 1
            await asyncio.sleep(0.05)
            guild.voice_client = player
            return player

        ses_kanali.connect = _yavas_connect
        with (
            patch.object(cog, "_dugum_hazir_mi", return_value=True),
            patch("cogs.muzik.cog.db.muzik_ayar_getir", new=AsyncMock(return_value={"son_ses": 80})),
        ):
            r1, r2 = await asyncio.gather(
                cog._kanala_baglan_guvenli(guild, ses_kanali, 888),
                cog._kanala_baglan_guvenli(guild, ses_kanali, 888),
            )

        self.assertEqual(connect_sayisi, 1)
        self.assertIs(r1[0], player)
        self.assertIs(r2[0], player)

    async def test_panel_durdur_button_clears_session_anchor_and_filters(self) -> None:
        player = self._sahte_oynatici_olustur(guild_id=555, connected=True)
        sahte_cog = SimpleNamespace(
            etkilesim_oynatici_kontrol=AsyncMock(return_value=player),
            oturum_sil=AsyncMock(),
            bosta_ayrilma_planla=MagicMock(),
            panel_guncelle_planla=MagicMock(),
        )
        gorunum = SimdiCaliyorGorunumu(sahte_cog, player)
        sahte_inter = MagicMock()
        sahte_inter.response = MagicMock(is_done=MagicMock(return_value=True))
        await gorunum._durdur_cb(sahte_inter)

        sahte_cog.oturum_sil.assert_awaited_once_with(555)
        self.assertIsNone(player._oto_capa_parca)
        self.assertEqual(player.aktif_filtre, "kapali")
        player.set_filters.assert_awaited_once()
        player.stop.assert_awaited_once_with(force=True)


from cogs.muzik.arama import _ana_baslik
from cogs.muzik.sozler import _lrc_temizle, sozleri_getir
from cogs.muzik.yt_akisi import (
    _YTDLP_FORMAT_SECICI,
    YerelYtAkisSunucusu,
)
from cogs.muzik.panel import WrappedGorunumu


class TestV2StudioQualityAndFeatures(unittest.IsolatedAsyncioTestCase):
    def test_format_selector_prefers_high_bitrate_opus_before_m4a_and_low_opus(self) -> None:
        self.assertTrue(_YTDLP_FORMAT_SECICI.startswith("bestaudio[acodec=opus][abr>=100]"))
        self.assertLess(
            _YTDLP_FORMAT_SECICI.index("bestaudio[ext=m4a][abr>=100]"),
            _YTDLP_FORMAT_SECICI.index("bestaudio[acodec=opus]/"),
        )

    def test_vault_o1_index_lazy_sync_caps_and_lru_eviction(self) -> None:
        import tempfile, json, time
        with tempfile.TemporaryDirectory() as tmp:
            sunucu = YerelYtAkisSunucusu(
                kasa_dizin=tmp,
                kasa_maks_bayt=250,
                kasa_min_bos_disk_bayt=0,
            )
            # Varsayılan CT106-güvenli limitler kontrolü
            varsayilan = YerelYtAkisSunucusu(kasa_dizin=tmp)
            self.assertLessEqual(varsayilan._kasa_maks_bayt, int(3.2 * 1024**3) + 1)
            self.assertGreaterEqual(varsayilan._kasa_min_bos_disk_bayt, 2 * 1024**3)

            for idx, vid in enumerate(("vid00000001", "vid00000002", "vid00000003")):
                veri_yol, meta_yol = sunucu._kasa_yollari(vid)
                with open(veri_yol, "wb") as fp:
                    fp.write(b"x" * 100)
                with open(meta_yol, "w", encoding="utf-8") as fp:
                    json.dump({"content_type": "audio/webm", "content_length": 100}, fp)
                ts = time.time() - (30 - idx * 5)
                os.utime(veri_yol, (ts, ts))

            sunucu._kasa_hazirla()
            # 300 bayt > 250 bayt tavan -> en eski vid00000001 silinmiş olmalı
            self.assertNotIn("vid00000001", sunucu._kasa_indeks)
            self.assertIn("vid00000002", sunucu._kasa_indeks)
            self.assertIn("vid00000003", sunucu._kasa_indeks)
            st = sunucu.kasa_istatistik()
            self.assertEqual(st["dosya_sayisi"], 2)
            self.assertEqual(st["toplam_bayt"], 200)
            self.assertIsNotNone(sunucu._kasa_getir("vid00000002"))

    def test_ana_baslik_strips_pipes_hashtags_and_duet(self) -> None:
        self.assertEqual(
            _ana_baslik("No.1 - Tekel Mavisi | Official Video"),
            "Tekel Mavisi",
        )
        self.assertEqual(
            _ana_baslik("Tekel Mavisi #Kron1k #SiyahBayrak"),
            "Tekel Mavisi",
        )
        self.assertEqual(
            _ana_baslik("No.1 - Yarım Kalan Sigara Düet Melek Mosso"),
            "Yarım Kalan Sigara",
        )

    async def test_database_volume_100_wrapped_and_favorites_dedup(self) -> None:
        import tempfile
        from database import Veritabani
        with tempfile.TemporaryDirectory() as tmp:
            tdb = Veritabani(os.path.join(tmp, "wrapped.db"))
            await tdb.kur()
            try:
                ayar = await tdb.muzik_ayar_getir(999)
                self.assertEqual(int(ayar["varsayilan_ses"]), 100)

                eklendi1, adet1 = await tdb.favori_parca_ekle(
                    42,
                    "Favoriler",
                    {"baslik": "Yerli Plaka", "url": "https://youtu.be/abc12345678", "sure": 210},
                )
                eklendi2, adet2 = await tdb.favori_parca_ekle(
                    42,
                    "Favoriler",
                    {"baslik": "Yerli Plaka", "url": "https://youtu.be/abc12345678", "sure": 210},
                )
                self.assertTrue(eklendi1)
                self.assertFalse(eklendi2)
                self.assertEqual(adet1, 1)
                self.assertEqual(adet2, 1)

                await tdb.muzik_gecmis_ekle(999, 10, "k1", "Tekel Mavisi", "No.1", "https://youtu.be/1", 200_000)
                await tdb.muzik_gecmis_ekle(999, 10, "k1", "Tekel Mavisi", "No.1", "https://youtu.be/1", 200_000)
                await tdb.muzik_gecmis_ekle(999, 0, "k2", "Yerli Plaka", "Ceza", "https://youtu.be/2", 240_000, oto_mu=True)

                ozet = await tdb.muzik_ozet_getir(999, gun=30)
                self.assertEqual(ozet["toplam_calinma"], 3)
                self.assertEqual(ozet["benzersiz_parca"], 2)
                self.assertEqual(ozet["oto_calinma"], 1)
                self.assertEqual(ozet["ust_parcalar"][0]["baslik"], "Tekel Mavisi")
                self.assertEqual(ozet["ust_djler"][0]["kullanici_id"], 10)

                view = WrappedGorunumu(999, "Mezar Café", ozet, donem="30g")
                self.assertTrue(len(view.children) > 0)
            finally:
                await tdb.kapat()

    async def test_lrclib_lrc_stripping_and_caching(self) -> None:
        from cogs.muzik import sozler as sozler_mod
        sozler_mod._onbellek_temizle()
        temiz = _lrc_temizle("[00:12.34] İlk satır\n[00:15.00] İkinci satır\n\n[00:20.00] Nakarat")
        self.assertEqual(temiz, "İlk satır\nİkinci satır\n\nNakarat")

        import json
        sahte_yanit = MagicMock()
        sahte_yanit.status = 200
        sahte_govde = json.dumps(
            [
                {
                    "trackName": "Tekel Mavisi",
                    "artistName": "No.1",
                    "duration": 210,
                    "syncedLyrics": "[00:01.00] Gece sokaklar boş\n[00:04.50] Duman ağır",
                }
            ]
        ).encode("utf-8")
        sahte_yanit.content = MagicMock()
        sahte_yanit.content.read = AsyncMock(return_value=sahte_govde)
        sahte_ctx = MagicMock()
        sahte_ctx.__aenter__ = AsyncMock(return_value=sahte_yanit)
        sahte_ctx.__aexit__ = AsyncMock(return_value=False)

        sahte_session = MagicMock()
        sahte_session.get = MagicMock(return_value=sahte_ctx)
        sahte_session.__aenter__ = AsyncMock(return_value=sahte_session)
        sahte_session.__aexit__ = AsyncMock(return_value=False)

        with patch("cogs.muzik.sozler.aiohttp.ClientSession", return_value=sahte_session):
            r1 = await sozleri_getir("No.1 - Tekel Mavisi | Official Video", "No.1", 210_000)
            r2 = await sozleri_getir("Tekel Mavisi", "No.1", 210_000)
        self.assertIsNotNone(r1)
        self.assertEqual(r1, r2)
        self.assertEqual(r1[2], "Gece sokaklar boş\nDuman ağır")
        self.assertEqual(sahte_session.get.call_count, 1)

    async def test_mode_724_bypasses_idle_disconnect_and_vote_skip_rules(self) -> None:
        sahte_bot = MagicMock()
        sahte_bot.user = SimpleNamespace(id=1000)
        cog = MuzikCog(sahte_bot)
        cog._mod_724_bellek[555] = {"aktif": True, "ses_kanal_id": 801, "metin_kanal_id": 901, "radyo_tur": "lofi"}

        player = MezarOynatici.__new__(MezarOynatici)
        player._guild = SimpleNamespace(id=555)
        player._connected = True
        player.mod_724 = True
        player.bosta_gorev = None
        player._current = _sahte_parca(title="Ortak Şarkı", author="Sanatçı", length=180_000, uri="https://youtu.be/abc12345678", identifier="abc12345678", extras={})
        player.queue = wavelink.Queue()
        player._isteyenler = {}
        player._atlama_oylari = set()
        player._gereken_atlama_oyu = 0
        player.bosta_sayaci_iptal = MagicMock()
        player.channel = SimpleNamespace(
            members=[SimpleNamespace(id=i, bot=False) for i in (1, 2, 3, 4)]
        )
        player.isteyen_kaydet(player.current, 99)

        # 7/24 aktifken idle timer kurulmamalı
        cog._bosta_ayrilma_planla(player)
        self.assertIsNone(player.bosta_gorev)

        # 4 kişilik odada başkasının parçasında %50 oylama (2 oy gerekli)
        normal_uye_1 = SimpleNamespace(
            id=1,
            roles=[],
            guild=SimpleNamespace(id=555),
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
        )
        normal_uye_2 = SimpleNamespace(
            id=2,
            roles=[],
            guild=SimpleNamespace(id=555),
            guild_permissions=SimpleNamespace(administrator=False, manage_guild=False),
        )
        with (
            patch("cogs.muzik.cog.db.muzik_ayar_getir", new=AsyncMock(return_value={"dj_rol_id": None})),
            patch.object(cog, "sonraki_cal", new=AsyncMock()) as mock_sonraki,
            patch.object(cog, "panel_guncelle_planla") as mock_panel,
        ):
            d1, r1 = await cog.atlama_isle(normal_uye_1, player)
            self.assertEqual(d1, "oy_kaydedildi")
            self.assertEqual(r1, "1/2")
            mock_sonraki.assert_not_awaited()
            mock_panel.assert_called_once()

            d2, r2 = await cog.atlama_isle(normal_uye_2, player)
            self.assertEqual(d2, "oyla_atlandi")
            self.assertTrue(r2.endswith("|2/2"))
            mock_sonraki.assert_awaited_once_with(player)

        # Yeni kart Favori ve Şarkı Sözleri butonlarını içermeli
        sahte_cog = SimpleNamespace(etkilesim_oynatici_kontrol=AsyncMock())
        gorunum = SimdiCaliyorGorunumu(sahte_cog, player)
        tum_id = []

        def _topla(oge):
            cid = getattr(oge, "custom_id", None)
            if cid:
                tum_id.append(cid)
            for alt in getattr(oge, "children", ()) or ():
                _topla(alt)

        for kok in gorunum.children:
            _topla(kok)
        self.assertIn("mz:favori:555", tum_id)
        self.assertIn("mz:sozler:555", tum_id)


@unittest.skipUnless(os.getenv("MEZAR_LIVE_TESTS") == "1", "Set MEZAR_LIVE_TESTS=1 for live Lavalink test")
class TestLiveLavalink(unittest.IsolatedAsyncioTestCase):
    async def test_live_lavalink_v4_info_and_track_load(self) -> None:
        parola = lavalink_parolasi_oku()
        if not parola:
            self.skipTest("Lavalink password unavailable")
        headers = {"Authorization": parola}
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as session:
            async with session.get(f"{LAVALINK_URI}/v4/info", headers=headers) as resp:
                self.assertEqual(resp.status, 200)
                info = await resp.json()
                plugin_names = {p.get("name", "") for p in info.get("plugins", [])}
                self.assertTrue(any("youtube" in n.lower() for n in plugin_names))
                self.assertTrue(any("lavasrc" in n.lower() for n in plugin_names))
            async with session.get(
                f"{LAVALINK_URI}/v4/loadtracks",
                params={"identifier": "ytsearch:Ceza Yerli Plaka"},
                headers=headers,
            ) as resp:
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertEqual(data.get("loadType"), "search")
                self.assertGreater(len(data.get("data") or []), 0)


if __name__ == "__main__":
    unittest.main()
