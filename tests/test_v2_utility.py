"""MezarBot v2 — Moderasyon, AutoMod, Sunucu, Özel Oda, Destek, Aktivite XP, Yayın Takibi ve Mezar Café testleri."""
from __future__ import annotations

import pathlib
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import aiosqlite
import discord
import pytest

import database as db_mod
try:
    from cogs.destek import _transkript_olustur
except ModuleNotFoundError:
    _transkript_olustur = None  # type: ignore[assignment]
from cogs.etkilesim import (
    kick_yayin_coz,
    ses_uygun_mu,
    twitch_durum_coz,
    youtube_rss_coz,
)
try:
    from cogs.mezarpoly import (
        Mezarpoly,
        dogrula_kullanici_async,
        oyuncu_profili_getir_async,
    )
except ModuleNotFoundError:
    Mezarpoly = None  # type: ignore[assignment,misc]
    dogrula_kullanici_async = None  # type: ignore[assignment]
    oyuncu_profili_getir_async = None  # type: ignore[assignment]
from cogs.ozel_oda import oda_kontrol_karti
from cogs.sunucu import AnketView, Sunucu, _karsilama_metni_doldur
from cogs.yonetim import Yonetim, _ceza_merdiveni_degerlendir
from database import Veritabani


class _SahteRol:
    def __init__(self, rid: int, pos: int, *, default: bool = False, managed: bool = False) -> None:
        self.id = rid
        self.position = pos
        self._default = default
        self.managed = managed

    def is_default(self) -> bool:
        return self._default

    def __lt__(self, other: object) -> bool:
        return self.position < getattr(other, "position", 0)


@pytest.fixture
async def gecici_db(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    yeni_db = Veritabani(str(tmp_path / "test_utility.db"))
    await yeni_db.kur()
    monkeypatch.setattr(db_mod, "db", yeni_db)
    import cogs.etkilesim
    import cogs.kayit
    import cogs.ozel_oda
    import cogs.sunucu
    import cogs.yonetim

    moduller = [cogs.yonetim, cogs.sunucu, cogs.ozel_oda, cogs.etkilesim, cogs.kayit]
    try:
        import cogs.destek
        moduller.append(cogs.destek)
    except ModuleNotFoundError:
        pass
    for mod in moduller:
        monkeypatch.setattr(mod, "db", yeni_db)
    try:
        yield yeni_db
    finally:
        await yeni_db.kapat()


async def test_moderation_warnings_and_auto_penalty_ladder(gecici_db: Veritabani) -> None:
    sid, uid, mod_id = 1001, 2002, 3003
    await gecici_db.mod_ayar_guncelle(
        sid,
        ceza_merdiveni=[{"esik": 3, "pencere_gun": 7, "eylem": "sustur", "sure": "1sa"}],
    )
    for i in range(3):
        await gecici_db.uyari_ekle(sid, uid, mod_id, f"Sebep {i + 1}")
    uyarilar = await gecici_db.uyarilari_getir(sid, uid, son_gun=7)
    assert len(uyarilar) == 3

    hedef = SimpleNamespace(
        id=uid,
        mention=f"<@{uid}>",
        timeout=AsyncMock(),
        kick=AsyncMock(),
        ban=AsyncMock(),
        top_role=_SahteRol(1, 1),
    )
    guild = SimpleNamespace(
        id=sid,
        me=SimpleNamespace(top_role=_SahteRol(99, 10)),
        get_channel=lambda cid: None,
    )
    mod = SimpleNamespace(id=mod_id, mention=f"<@{mod_id}>")
    bot = SimpleNamespace(dispatch=MagicMock())

    sonuc = await _ceza_merdiveni_degerlendir(bot, guild, hedef, mod)
    assert sonuc is not None
    hedef.timeout.assert_awaited_once()


async def test_automod_filters_invites_banned_words_and_spam(gecici_db: Veritabani) -> None:
    sid = 1100
    await gecici_db.mod_ayar_guncelle(
        sid,
        davet_engelle=True,
        yasakli_kelimeler=["yasakkelime"],
        spam_koruma=True,
        spam_esik=3,
        spam_pencere_sn=10,
    )
    bot = SimpleNamespace(dispatch=MagicMock(), tree=MagicMock())
    cog = Yonetim(bot)

    def sahte_mesaj(icerik: str, *, author_id: int = 500, is_admin: bool = False):
        author = MagicMock(spec=discord.Member)
        author.id = author_id
        author.bot = False
        author.mention = f"<@{author_id}>"
        author.roles = []
        author.guild_permissions = SimpleNamespace(administrator=is_admin, manage_messages=is_admin)
        author.timeout = AsyncMock()
        return SimpleNamespace(
            guild=SimpleNamespace(id=sid, me=SimpleNamespace(id=999), get_channel=lambda cid: None),
            channel=SimpleNamespace(id=900, send=AsyncMock()),
            author=author,
            content=icerik,
            delete=AsyncMock(),
        )

    m_invite = sahte_mesaj("gelin discord.gg/test123")
    await cog.on_message(m_invite)
    m_invite.delete.assert_awaited_once()

    m_word = sahte_mesaj("burada yasakkelime var")
    await cog.on_message(m_word)
    m_word.delete.assert_awaited_once()

    m_admin = sahte_mesaj("discord.gg/admin-ok", author_id=501, is_admin=True)
    await cog.on_message(m_admin)
    m_admin.delete.assert_not_awaited()

    m1 = sahte_mesaj("selam 1", author_id=502)
    m2 = sahte_mesaj("selam 2", author_id=502)
    m3 = sahte_mesaj("selam 3", author_id=502)
    await cog.on_message(m1)
    await cog.on_message(m2)
    await cog.on_message(m3)
    m3.author.timeout.assert_awaited_once()
    m3.delete.assert_awaited_once()


async def test_sticky_roles_and_welcome_template(gecici_db: Veritabani) -> None:
    sid, uid = 2001, 2002
    await gecici_db.karsilama_ayar_guncelle(sid, kalici_roller_aktif=True, otorol_id=99)

    bot = SimpleNamespace(add_dynamic_items=MagicMock(), wait_until_ready=AsyncMock())
    cog = Sunucu.__new__(Sunucu)
    cog.bot = bot
    cog._yapiskan_zaman = {}

    r1 = _SahteRol(10, 2)
    r2 = _SahteRol(20, 3)
    r99 = _SahteRol(99, 1)
    guild = SimpleNamespace(
        id=sid,
        name="Mezar Sunucu",
        member_count=55,
        me=SimpleNamespace(top_role=_SahteRol(999, 10)),
        get_role=lambda rid: {10: r1, 20: r2, 99: r99}.get(rid),
        get_channel=lambda cid: None,
    )
    ayrilan = SimpleNamespace(id=uid, bot=False, guild=guild, roles=[r1, r2], display_name="Kutay", mention=f"<@{uid}>")
    await cog.on_member_remove(ayrilan)
    kayitli = await gecici_db.kalici_roller_getir(sid, uid)
    assert set(kayitli) == {10, 20}

    donen = SimpleNamespace(
        id=uid,
        bot=False,
        guild=guild,
        roles=[],
        add_roles=AsyncMock(),
        display_name="Kutay",
        mention=f"<@{uid}>",
    )
    await cog.on_member_join(donen)
    # 1x sticky roles restore + 1x auto-role
    assert donen.add_roles.await_count == 2

    rendered = _karsilama_metni_doldur("Hoş geldin {uye}, {sunucu} ({sayi})", donen)
    assert "Mezar Sunucu" in rendered and "55" in rendered


async def test_sticky_messages_giveaways_polls_reminders_suggestions(gecici_db: Veritabani) -> None:
    sid, kid, uid = 3001, 3002, 3003

    await gecici_db.yapiskan_kaydet(kid, sid, "Kurallar", "Saygılı olun", son_mesaj_id=777)
    y = await gecici_db.yapiskan_getir(kid)
    assert y is not None and y["baslik"] == "Kurallar" and y["son_mesaj_id"] == 777
    await gecici_db.yapiskan_son_mesaj_guncelle(kid, 888)
    assert (await gecici_db.yapiskan_getir(kid))["son_mesaj_id"] == 888

    cid = await gecici_db.cekilis_olustur(sid, kid, 9001, "Nitro", 1, None, uid, time.time() + 3600)
    katildi, toplam = await gecici_db.cekilis_katilim_degistir(9001, 4001)
    assert katildi is True and toplam == 1
    katildi2, toplam2 = await gecici_db.cekilis_katilim_degistir(9001, 4001)
    assert katildi2 is False and toplam2 == 0
    await gecici_db.cekilis_katilim_degistir(9001, 4002)
    await gecici_db.cekilis_bitir(cid, [4002])
    assert (await gecici_db.cekilis_getir(cekilis_id=cid))["bitti"] == 1

    poll = AnketView("En iyi oyun?", ["Mezarpoly", "Piştisi"], SimpleNamespace(display_name="Kutay", mention="<@1>"))
    assert len(poll.secenekler) == 2
    poll.oylar[10] = 0
    poll.oylar[20] = 1
    poll._kur()
    assert len(poll.oylar) == 2

    rid = await gecici_db.hatirlatici_ekle(sid, kid, uid, "Yayına geç", time.time() - 5)
    vadesi = await gecici_db.vadesi_gelen_hatirlaticilar()
    assert any(r["id"] == rid for r in vadesi)
    await gecici_db.hatirlatici_tamamla(rid)
    assert not any(r["id"] == rid for r in await gecici_db.vadesi_gelen_hatirlaticilar())

    await gecici_db.oneri_ekle(sid, kid, 9500, uid, "Yeni tema ekleyelim")
    arti, eksi = await gecici_db.oneri_oy_ver(9500, 5001, True)
    assert (arti, eksi) == (1, 0)
    arti, eksi = await gecici_db.oneri_oy_ver(9500, 5001, False)
    assert (arti, eksi) == (0, 1)


async def test_tickets_and_transcript_and_temp_voice_rooms(gecici_db: Veritabani) -> None:
    sid, kid, uid, yetkili = 4001, 4002, 4003, 4004
    await gecici_db.destek_ayar_guncelle(sid, kategori_id=11, log_kanal_id=12, yetkili_rol_id=13)
    await gecici_db.destek_talebi_ac(sid, kid, uid, "Teknik", "Ses gelmiyor")
    talep = await gecici_db.destek_talebi_getir(kid)
    assert talep is not None and talep["durum"] == "acik"
    await gecici_db.destek_talebi_devral(kid, yetkili)
    assert (await gecici_db.destek_talebi_getir(kid))["devralan_id"] == yetkili
    await gecici_db.destek_talebi_kapat(kid)
    assert (await gecici_db.destek_talebi_getir(kid))["durum"] == "kapali"

    async def sahte_history(**kw):
        yield SimpleNamespace(
            created_at=SimpleNamespace(strftime=lambda fmt: "2026-12-19 14:00"),
            author=SimpleNamespace(display_name="Kutay", id=uid),
            content="Merhaba destek!",
            attachments=[],
        )

    sahte_kanal = SimpleNamespace(
        name="destek-kutay",
        id=kid,
        guild=SimpleNamespace(name="Mezar Sunucu"),
        history=sahte_history,
    )
    if _transkript_olustur is not None:
        dosya = await _transkript_olustur(sahte_kanal)
        assert isinstance(dosya, discord.File)
        assert "Merhaba destek!" in dosya.fp.read().decode("utf-8")

    await gecici_db.ozel_oda_ayar_guncelle(sid, aktif=True, tetik_kanal_id=501, kategori_id=502)
    await gecici_db.ozel_oda_kaydet(601, sid, uid, kilitli=False, gizli=False)
    oda = await gecici_db.ozel_oda_getir(601)
    assert oda is not None and oda["sahip_id"] == uid
    kart = oda_kontrol_karti(SimpleNamespace(id=601, name="Kutay Odası", user_limit=5), oda)
    assert kart is not None


async def test_activity_xp_anti_afk_and_stream_parsers(gecici_db: Veritabani) -> None:
    sid, uid = 5001, 5002
    await gecici_db.xp_ekle(sid, uid, 120, mesaj_mi=True)
    prof = await gecici_db.xp_profil_getir(sid, uid)
    assert prof["xp"] == 120 and prof["mesaj_sayisi"] == 1

    def uye(
        uid_i: int,
        guild_obj: SimpleNamespace,
        *,
        bot: bool = False,
        sm: bool = False,
        sd: bool = False,
        m: bool = False,
        d: bool = False,
    ):
        return SimpleNamespace(
            id=uid_i,
            bot=bot,
            guild=guild_obj,
            voice=SimpleNamespace(self_mute=sm, self_deaf=sd, mute=m, deaf=d),
        )

    g_normal = SimpleNamespace(afk_channel=None)
    g_afk = SimpleNamespace(afk_channel=SimpleNamespace(id=12))
    u1, u2 = uye(1, g_normal), uye(2, g_normal)
    u1_afk, u2_afk = uye(1, g_afk), uye(2, g_afk)

    kanal_aktif = SimpleNamespace(id=10, members=[u1, u2], guild=g_normal)
    kanal_yalniz = SimpleNamespace(id=11, members=[u1], guild=g_normal)
    kanal_afk = SimpleNamespace(id=12, members=[u1_afk, u2_afk], guild=g_afk)

    assert ses_uygun_mu(u1, kanal_aktif) is True
    assert ses_uygun_mu(u1, kanal_yalniz) is False
    assert ses_uygun_mu(u1_afk, kanal_afk) is False
    assert ses_uygun_mu(uye(3, g_normal, d=True), kanal_aktif) is False
    assert ses_uygun_mu(uye(4, g_normal, sd=True), kanal_aktif) is False
    assert ses_uygun_mu(uye(5, g_normal, bot=True), kanal_aktif) is False

    yt_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <yt:videoId>vid12345</yt:videoId>
        <title>MezarBot v2 Tanıtım</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=vid12345"/>
        <author><name>Kutay</name></author>
      </entry>
    </feed>"""
    yt = youtube_rss_coz(yt_xml)
    assert yt is not None and yt["id"] == "vid12345" and "Tanıtım" in yt["baslik"]
    assert youtube_rss_coz("<broken xml") is None

    kick_live = kick_yayin_coz({"livestream": {"id": 999, "is_live": True, "session_title": "Mezarpoly Gecesi"}}, "kutay")
    assert kick_live is not None and kick_live["id"] == "999" and "kick.com/kutay" in kick_live["url"]
    assert kick_yayin_coz({"livestream": None}, "kutay") is None

    tw_live = twitch_durum_coz(
        {"data": [{"id": "tw777", "title": "Kodlama Yayını", "user_name": "KutayDev"}]},
        "kutaydev",
    )
    assert tw_live is not None and tw_live["id"] == "tw777" and "twitch.tv/kutaydev" in tw_live["url"]
    assert twitch_durum_coz({"data": []}, "kutaydev") is None


@pytest.mark.skipif(Mezarpoly is None, reason="Optional private cog absent")
async def test_mezarcafe_player_lookup_and_live_room_invite(tmp_path: pathlib.Path) -> None:
    acc_db = tmp_path / "accounts.db"
    async with aiosqlite.connect(str(acc_db)) as conn:
        await conn.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, games INT, wins INT, play_seconds INT, public_profile INT, banned INT, created INT);
            CREATE TABLE identities (provider TEXT, subject TEXT, user_id INT);
            CREATE TABLE orders (user_id INT, status TEXT, paid_amount INT);
            CREATE TABLE achievements (user_id INT, code TEXT);
            INSERT INTO users VALUES (1, 'Kutay', 42, 19, 7200, 1, 0, 1700000000);
            INSERT INTO identities VALUES ('discord', '123456789', 1);
            INSERT INTO orders VALUES (1, 'paid', 100);
            INSERT INTO achievements VALUES (1, 'first_win');
            """
        )
        await conn.commit()

    ad, oyuncu_mu, destekci_mi = await dogrula_kullanici_async(123456789, str(acc_db))
    assert ad == "Kutay" and oyuncu_mu is True and destekci_mi is True

    profil = await oyuncu_profili_getir_async(123456789, str(acc_db))
    assert profil is not None and profil["games"] == 42 and profil["wins"] == 19 and profil["achievements"] == 1
    assert await oyuncu_profili_getir_async(999999, str(acc_db)) is None

    cog = Mezarpoly.__new__(Mezarpoly)
    sahte_resp = MagicMock()
    sahte_resp.status = 200
    sahte_resp.json = AsyncMock(
        return_value={
            "ok": True,
            "game": "mezarpoly",
            "players": 2,
            "maxPlayers": 4,
            "status": "waiting",
        }
    )
    sahte_cm = MagicMock()
    sahte_cm.__aenter__ = AsyncMock(return_value=sahte_resp)
    sahte_cm.__aexit__ = AsyncMock(return_value=False)
    cog._http = SimpleNamespace(get=MagicMock(return_value=sahte_cm))

    sent_payloads: list[dict] = []

    async def sahte_yanit(interaction, **kw):
        sent_payloads.append(kw)

    interaction = SimpleNamespace(
        user=SimpleNamespace(display_name="Kutay", mention="<@123>"),
        response=SimpleNamespace(is_done=lambda: True, defer=AsyncMock()),
    )
    oyun_choice = discord.app_commands.Choice(name="Mezarpoly", value="mezarpoly")
    with (
        patch("cogs.mezarpoly.guvenli_ertele", new=AsyncMock()),
        patch("cogs.mezarpoly.guvenli_yanit", side_effect=sahte_yanit),
    ):
        await cog.masa.callback(cog, interaction, oyun_choice, "A7K9M", "Gelin oynayalım")

    assert len(sent_payloads) == 1
    assert sent_payloads[0].get("view") is not None


async def test_role_escalation_sticky_admin_and_xml_safety(gecici_db: Veritabani) -> None:
    from utils.guvenlik import rol_atanabilir_mi, tehlikeli_rol_izni_var_mi

    r_safe = _SahteRol(10, 2)
    r_safe.permissions = SimpleNamespace(administrator=False, manage_roles=False)
    r_admin = _SahteRol(11, 2)
    r_admin.permissions = SimpleNamespace(administrator=True, manage_roles=False)
    r_high = _SahteRol(12, 8)
    r_high.permissions = SimpleNamespace(administrator=False, manage_roles=False)

    sid, uid = 6001, 6002
    guild = SimpleNamespace(
        id=sid,
        owner_id=1,
        me=SimpleNamespace(top_role=_SahteRol(99, 10)),
        get_role=lambda rid: {10: r_safe, 11: r_admin}.get(rid),
        get_channel=lambda cid: None,
    )
    junior_mod = SimpleNamespace(id=2, top_role=_SahteRol(50, 5))

    assert tehlikeli_rol_izni_var_mi(r_safe) is False
    assert tehlikeli_rol_izni_var_mi(r_admin) is True
    assert rol_atanabilir_mi(guild, junior_mod, r_safe) is True
    assert rol_atanabilir_mi(guild, junior_mod, r_admin) is False
    assert rol_atanabilir_mi(guild, junior_mod, r_high) is False

    # Sticky roles must NOT save or restore privileged admin roles
    await gecici_db.karsilama_ayar_guncelle(sid, kalici_roller_aktif=True)
    cog = Sunucu.__new__(Sunucu)
    cog.bot = SimpleNamespace()
    ayrilan = SimpleNamespace(
        id=uid,
        bot=False,
        guild=guild,
        roles=[r_safe, r_admin],
        display_name="U",
        mention=f"<@{uid}>",
    )
    await cog.on_member_remove(ayrilan)
    assert await gecici_db.kalici_roller_getir(sid, uid) == [10]

    # XML bomb / DTD / oversized payload guard
    dtd_xml = '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "bar">]><feed/>'
    assert youtube_rss_coz(dtd_xml) is None
    assert youtube_rss_coz(" " * 600_000) is None
