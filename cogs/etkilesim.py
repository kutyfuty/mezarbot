"""
MezarBot v2 — Reklamsız Aktivite XP + YouTube / Twitch / Kick Yayın Takibi.

- Metin + Anti-AFK ses aktivitesi XP sistemi (`/profil`, `/siralama`, `/seviye-rol`).
- Kumar, kasa veya reklam yok — yalnızca adil topluluk etkileşimi.
- `/takip` (`/alerts`): YouTube (Atom RSS), Twitch ve Kick yayın/video bildirimleri.
- %100 asenkron aiosqlite (`db`) + `aiohttp`, %100 TR/EN profil izolasyonu.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

from database import db, seviye_icin_xp
from dil import aciklama, komut_adi, metin, secenek_adi
from utils.errors import hata_gonder
from utils.guvenlik import guvenli_xml_mi, rol_atanabilir_mi
from utils.ui_kit import (
    RENK_ANA,
    basari_karti,
    bilgi_karti,
    guvenli_ertele,
    guvenli_yanit,
    hata_karti,
    kart_olustur,
)

logger = logging.getLogger("MezarBot.Etkilesim")

MESAJ_XP_BEKLEME_SN = 60.0
SES_XP_DAKIKA = 10
YT_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}


# ── Saf Yayın/Feed Çözümleyiciler (Test Edilebilir) ──────────────────────────


def youtube_rss_coz(xml_metin: str) -> dict[str, str] | None:
    """YouTube Atom RSS çıktısından en son videonun bilgilerini çıkarır."""
    if not xml_metin or not xml_metin.strip() or not guvenli_xml_mi(xml_metin):
        return None
    try:
        kok = ET.fromstring(xml_metin)
    except ET.ParseError:
        return None
    girdi = kok.find("atom:entry", YT_ATOM_NS)
    if girdi is None:
        return None
    vid_el = girdi.find("yt:videoId", YT_ATOM_NS)
    baslik_el = girdi.find("atom:title", YT_ATOM_NS)
    link_el = girdi.find("atom:link", YT_ATOM_NS)
    yazar_el = girdi.find("atom:author/atom:name", YT_ATOM_NS)
    vid = (vid_el.text or "").strip() if vid_el is not None else ""
    if not vid:
        return None
    baslik = (baslik_el.text or "").strip() if baslik_el is not None else "YouTube"
    url = (
        link_el.attrib.get("href", f"https://www.youtube.com/watch?v={vid}")
        if link_el is not None
        else f"https://www.youtube.com/watch?v={vid}"
    )
    yazar = (yazar_el.text or "").strip() if yazar_el is not None else ""
    return {"id": vid, "baslik": baslik, "url": url, "yazar": yazar}


def kick_yayin_coz(veri: dict[str, Any] | None, slug: str) -> dict[str, str] | None:
    """Kick v2 kanal JSON verisinden canlı yayın bilgisini çıkarır."""
    if not isinstance(veri, dict):
        return None
    livestream = veri.get("livestream")
    if not isinstance(livestream, dict) or not livestream.get("is_live"):
        return None
    yayin_id = str(livestream.get("id") or livestream.get("slug") or "")
    if not yayin_id:
        return None
    baslik = str(livestream.get("session_title") or "Kick Live").strip()
    return {
        "id": yayin_id,
        "baslik": baslik,
        "url": f"https://kick.com/{slug}",
        "yazar": str((veri.get("user") or {}).get("username") or slug),
    }


def twitch_durum_coz(veri: dict[str, Any] | None, kullanici: str) -> dict[str, str] | None:
    """Twitch Helix veya durum sözlüğünden canlı yayın bilgisini çıkarır."""
    if not isinstance(veri, dict):
        return None
    liste = veri.get("data")
    if isinstance(liste, list) and liste:
        ilk = liste[0]
        if isinstance(ilk, dict) and ilk.get("id"):
            return {
                "id": str(ilk["id"]),
                "baslik": str(ilk.get("title") or "Twitch Live").strip(),
                "url": f"https://www.twitch.tv/{kullanici}",
                "yazar": str(ilk.get("user_name") or kullanici),
            }
    return None


def ses_uygun_mu(member: discord.Member, kanal: discord.VoiceChannel) -> bool:
    """Anti-AFK ses XP kuralı: AFK kanalı değil, sağır/susturulmuş değil, en az 2 insan var."""
    if member.bot:
        return False
    if member.guild.afk_channel and kanal.id == member.guild.afk_channel.id:
        return False
    vs = member.voice
    if vs is None or vs.self_deaf or vs.deaf:
        return False
    insanlar = [m for m in kanal.members if not m.bot and m.voice and not m.voice.self_deaf and not m.voice.deaf]
    return len(insanlar) >= 2


def _ilerleme_cubugu(mevcut: int, hedef: int, uzunluk: int = 12) -> str:
    oran = max(0.0, min(1.0, mevcut / max(1, hedef)))
    dolu = round(oran * uzunluk)
    return "█" * dolu + "░" * (uzunluk - dolu)


def _youtube_kanal_id_temizle(girdi: str) -> str:
    temiz = girdi.strip()
    eslesme = re.search(r"(UC[0-9A-Za-z_-]{20,})", temiz)
    if eslesme:
        return eslesme.group(1)
    return temiz.lstrip("@")


async def _sinirli_metin_oku(
    resp: aiohttp.ClientResponse, azami_bayt: int = 524_288
) -> str | None:
    veri = await resp.content.read(azami_bayt + 1)
    if len(veri) > azami_bayt:
        return None
    return veri.decode("utf-8", "replace")


class Etkilesim(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._http: aiohttp.ClientSession | None = None
        self._mesaj_bekleme: dict[tuple[int, int], float] = {}
        self._son_budama_ts: float = time.monotonic()
        self._ses_baslangic: dict[tuple[int, int], tuple[int, float]] = {}  # (gid, uid) -> (cid, ts)
        self._twitch_token: tuple[str, float] = ("", 0.0)

    async def cog_load(self) -> None:
        self._http = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=12),
            headers={"User-Agent": "MezarBot/2.0 (+https://mezarcafe.com)"},
        )
        if not self.ses_xp_dongusu.is_running():
            self.ses_xp_dongusu.start()
        if not self.takip_dongusu.is_running():
            self.takip_dongusu.start()

    async def cog_unload(self) -> None:
        self.ses_xp_dongusu.cancel()
        self.takip_dongusu.cancel()
        if self._http and not self._http.closed:
            await self._http.close()

    # ── Aktivite XP Dinleyicileri ──

    async def _seviye_rolleri_uygula(self, member: discord.Member, seviye: int) -> None:
        roller = await db.seviye_rollerini_getir(member.guild.id)
        eklenecek = [
            member.guild.get_role(int(r["rol_id"]))
            for r in roller
            if int(r["seviye"]) <= seviye
        ]
        temiz = [
            r
            for r in eklenecek
            if r is not None and r not in member.roles and rol_atanabilir_mi(member.guild, None, r)
        ]
        if temiz:
            try:
                await member.add_roles(*temiz, reason=f"MezarBot seviye {seviye}")
            except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError):
                pass

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.author.bot or not message.guild or not isinstance(message.author, discord.Member):
            return
        if len((message.content or "").strip()) < 2:
            return
        anahtar = (message.guild.id, message.author.id)
        simdi = time.monotonic()
        if simdi - self._son_budama_ts >= 300.0:
            self._son_budama_ts = simdi
            self._mesaj_bekleme = {
                k: v for k, v in self._mesaj_bekleme.items() if (simdi - v) < 300.0
            }
        if simdi - self._mesaj_bekleme.get(anahtar, 0.0) < MESAJ_XP_BEKLEME_SN:
            return
        self._mesaj_bekleme[anahtar] = simdi

        kazanc = random.randint(15, 25)
        sonuc = await db.xp_ekle(
            message.guild.id,
            message.author.id,
            kazanc,
            mesaj_mi=True,
            son_mesaj_ts=time.time(),
        )
        if sonuc.get("seviye_atladi"):
            await self._seviye_rolleri_uygula(message.author, int(sonuc["seviye"]))

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ) -> None:
        if member.bot or before.channel == after.channel:
            return
        anahtar = (member.guild.id, member.id)
        simdi = time.time()

        eski = self._ses_baslangic.pop(anahtar, None)
        if eski is not None:
            eski_cid, giris_ts = eski
            sure = int(simdi - giris_ts)
            if sure >= 30:
                await db.ses_oturumu_kaydet(
                    member.guild.id, member.id, eski_cid, giris_ts, simdi, sure
                )

        if isinstance(after.channel, discord.VoiceChannel):
            self._ses_baslangic[anahtar] = (after.channel.id, simdi)

    @tasks.loop(minutes=2)
    async def ses_xp_dongusu(self) -> None:
        if self.bot.is_closed():
            return
        for guild in self.bot.guilds:
            for kanal in guild.voice_channels:
                if guild.afk_channel and kanal.id == guild.afk_channel.id:
                    continue
                uygunlar = [m for m in kanal.members if ses_uygun_mu(m, kanal)]
                if len(uygunlar) < 2:
                    continue
                for uye in uygunlar:
                    try:
                        sonuc = await db.xp_ekle(
                            guild.id,
                            uye.id,
                            SES_XP_DAKIKA * 2,
                            ses_dakika=2,
                        )
                        if sonuc.get("seviye_atladi"):
                            await self._seviye_rolleri_uygula(uye, int(sonuc["seviye"]))
                    except (discord.HTTPException, aiohttp.ClientError, ConnectionError, OSError) as hata:
                        logger.debug("Ses XP geçici ağ hatası (%s): %s", uye.id, hata)
                    except Exception:
                        logger.exception("Ses XP hatası (%s)", uye.id)

    @ses_xp_dongusu.before_loop
    async def _ses_bekle(self) -> None:
        await self.bot.wait_until_ready()

    # ── Yayın Takibi (YouTube / Twitch / Kick) ──

    async def _youtube_id_coz(self, hedef: str) -> tuple[str, str] | None:
        temiz = _youtube_kanal_id_temizle(hedef)
        if temiz.startswith("UC") and len(temiz) >= 22:
            return (temiz, temiz)
        if not self._http:
            return None
        url = f"https://www.youtube.com/@{temiz}"
        try:
            async with self._http.get(url) as resp:
                if resp.status != 200:
                    return None
                html = await _sinirli_metin_oku(resp, 1_572_864)
                if not html:
                    return None
        except (aiohttp.ClientError, TimeoutError, OSError):
            return None
        eslesme = re.search(r'"channelId":"(UC[0-9A-Za-z_-]{20,})"', html)
        if not eslesme:
            return None
        return (eslesme.group(1), f"@{temiz}")

    async def _twitch_token_al(self) -> tuple[str, str] | None:
        cid = (os.getenv("TWITCH_CLIENT_ID") or "").strip()
        secret = (os.getenv("TWITCH_CLIENT_SECRET") or "").strip()
        if not cid or not secret or not self._http:
            return None
        tok, bitis = self._twitch_token
        if tok and time.time() < bitis - 60:
            return (cid, tok)
        try:
            async with self._http.post(
                "https://id.twitch.tv/oauth2/token",
                params={"client_id": cid, "client_secret": secret, "grant_type": "client_credentials"},
            ) as resp:
                if resp.status != 200:
                    return None
                veri = await resp.json()
                yeni_tok = str(veri.get("access_token") or "")
                omur = int(veri.get("expires_in", 3600))
                if yeni_tok:
                    self._twitch_token = (yeni_tok, time.time() + omur)
                    return (cid, yeni_tok)
        except (aiohttp.ClientError, TimeoutError, OSError):
            return None
        return None

    async def _takip_kontrol_et(self, kayit: dict[str, Any]) -> dict[str, str] | None:
        if not self._http:
            return None
        platform = str(kayit["platform"]).lower()
        hedef = str(kayit["hedef_id"]).strip()

        if platform == "youtube":
            url = f"https://www.youtube.com/feeds/videos.xml?channel_id={hedef}"
            try:
                async with self._http.get(url) as resp:
                    if resp.status != 200:
                        return None
                    xml_metin = await _sinirli_metin_oku(resp, 524_288)
                    return youtube_rss_coz(xml_metin) if xml_metin else None
            except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                return None

        if platform == "kick":
            url = f"https://kick.com/api/v2/channels/{hedef.lower()}"
            try:
                async with self._http.get(url, headers={"Accept": "application/json"}) as resp:
                    if resp.status != 200:
                        return None
                    return kick_yayin_coz(await resp.json(), hedef.lower())
            except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                return None

        if platform == "twitch":
            kimlik = await self._twitch_token_al()
            if kimlik:
                cid, tok = kimlik
                try:
                    async with self._http.get(
                        "https://api.twitch.tv/helix/streams",
                        params={"user_login": hedef.lower()},
                        headers={"Client-Id": cid, "Authorization": f"Bearer {tok}"},
                    ) as resp:
                        if resp.status == 200:
                            return twitch_durum_coz(await resp.json(), hedef.lower())
                except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                    return None
            # Kimlik tanımlı değilse hafif genel uç nokta (uptime) ile zarif yedek
            try:
                async with self._http.get(f"https://decapi.me/twitch/uptime/{hedef.lower()}") as resp:
                    if resp.status != 200:
                        return None
                    ham_cevap = await _sinirli_metin_oku(resp, 1024)
                    metin_cevap = (ham_cevap or "").strip()
                    if not metin_cevap or "offline" in metin_cevap.lower() or "error" in metin_cevap.lower():
                        return None
                    # Günlük yayın kimliği (aynı yayında tekrar bildirim atmamak için saatlik kova)
                    yayin_kovasi = f"live-{int(time.time() // 14400)}"
                    return {
                        "id": yayin_kovasi,
                        "baslik": metin("Canlı Yayın Başladı", "Live Now"),
                        "url": f"https://www.twitch.tv/{hedef.lower()}",
                        "yazar": hedef,
                    }
            except (aiohttp.ClientError, TimeoutError, ValueError, OSError):
                return None
        return None

    @tasks.loop(minutes=3)
    async def takip_dongusu(self) -> None:
        if self.bot.is_closed():
            return
        kayitlar = await db.takipleri_listele()
        if not kayitlar:
            return
        semafor = asyncio.Semaphore(4)

        async def _isle(kayit: dict[str, Any]) -> None:
            async with semafor:
                try:
                    sonuc = await self._takip_kontrol_et(kayit)
                    if not sonuc:
                        return
                    icerik_id = sonuc["id"]
                    eski_id = kayit.get("son_icerik_id")
                    await db.takip_son_icerik_guncelle(int(kayit["id"]), icerik_id)
                    if not eski_id or icerik_id == eski_id:
                        return
                    kanal = self.bot.get_channel(int(kayit["kanal_id"]))
                    if not isinstance(kanal, discord.TextChannel):
                        return
                    platform_ad = str(kayit["platform"]).capitalize()
                    ek_not = str(kayit.get("bildirim_mesaji") or "").strip()
                    govde = f"**{sonuc['baslik']}**"
                    if ek_not:
                        govde = f"{ek_not}\n\n{govde}"
                    btn = discord.ui.Button(
                        label=metin("Şimdi İzle", "Watch Now"),
                        style=discord.ButtonStyle.link,
                        url=sonuc["url"],
                    )
                    kart = kart_olustur(
                        f"{platform_ad} — {kayit['gorunen_ad']}",
                        govde,
                        renk=RENK_ANA,
                        bilesenler=[discord.ui.ActionRow(btn)],
                    )
                    await kanal.send(view=kart)
                except (discord.HTTPException, aiohttp.ClientError, TimeoutError, OSError, ValueError):
                    logger.warning("Takip kontrol hatası (id=%s)", kayit.get("id"))

        await asyncio.gather(*(_isle(k) for k in kayitlar))

    @takip_dongusu.before_loop
    async def _takip_bekle(self) -> None:
        await self.bot.wait_until_ready()

    # ── Slash Komutları: XP ──

    @app_commands.command(
        name=komut_adi("profil", "profile"),
        description=aciklama("Sunucu aktivite seviyesi, XP ve ses istatistiklerini gösterir", "View server activity level, XP, and voice stats"),
    )
    @app_commands.guild_only()
    @app_commands.rename(uye=secenek_adi("uye", "member"))
    @app_commands.describe(uye=aciklama("Profilini görmek istediğin üye (boşsa kendin)", "Member to inspect (defaults to you)"))
    async def profil(self, interaction: discord.Interaction, uye: discord.Member | None = None) -> None:
        await guvenli_ertele(interaction)
        if not interaction.guild:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        hedef = uye or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        if hedef is None:
            await hata_gonder(interaction, "sunucu_gerekli")
            return

        veri = await db.xp_profil_getir(interaction.guild.id, hedef.id)
        xp = int(veri.get("xp", 0))
        seviye = int(veri.get("seviye", 1))
        onceki_esik = 0 if seviye <= 1 else seviye_icin_xp(seviye - 1)
        sonraki_esik = seviye_icin_xp(seviye)
        cubuk = _ilerleme_cubugu(xp - onceki_esik, sonraki_esik - onceki_esik)

        siralama_satir = await db.sorgu_tek(
            "SELECT COUNT(*) + 1 AS sira FROM aktivite_xp WHERE sunucu_id = ? AND xp > ?",
            (interaction.guild.id, xp),
        )
        sira = int(siralama_satir["sira"]) if siralama_satir else 1

        govde = "\n".join(
            [
                f"**{metin('Seviye', 'Level')}:** `{seviye}` • **{metin('Sıra', 'Rank')}:** `#{sira}`",
                f"**XP:** `{xp}` / `{sonraki_esik}`\n`{cubuk}`",
                f"**{metin('Mesaj', 'Messages')}:** `{veri.get('mesaj_sayisi', 0)}` • **{metin('Ses Süresi', 'Voice Time')}:** `{veri.get('ses_dakika', 0)} {metin('dk', 'min')}`",
            ]
        )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin(f"Aktivite Profili — {hedef.display_name}", f"Activity Profile — {hedef.display_name}"),
                govde,
                alt_bilgi=interaction.guild.name,
            ),
        )

    @app_commands.command(
        name=komut_adi("siralama", "leaderboard"),
        description=aciklama("Sunucunun en aktif 10 üyesini listeler", "Show the top 10 most active members in this server"),
    )
    @app_commands.guild_only()
    async def siralama(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction)
        if not interaction.guild:
            await hata_gonder(interaction, "sunucu_gerekli")
            return
        liste = await db.xp_siralama_getir(interaction.guild.id, limit=10)
        if not liste:
            await guvenli_yanit(
                interaction,
                view=bilgi_karti(
                    metin("Aktivite Sıralaması", "Activity Leaderboard"),
                    metin("Henüz kayıtlı aktivite verisi yok.", "No activity recorded in this server yet."),
                ),
            )
            return

        satirlar: list[str] = []
        for idx, satir in enumerate(liste, start=1):
            satirlar.append(
                f"**#{idx}** <@{satir['kullanici_id']}> — "
                f"{metin('Sv.', 'Lv.')} `{satir['seviye']}` • `{satir['xp']} XP` "
                f"({satir['mesaj_sayisi']} {metin('mesaj', 'msg')} / {satir['ses_dakika']} {metin('dk ses', 'm voice')})"
            )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(
                metin(f"{interaction.guild.name} — Aktivite Sıralaması", f"{interaction.guild.name} — Activity Leaderboard"),
                "\n".join(satirlar),
                alt_bilgi=metin("Reklamsız topluluk aktivite puanı", "Ad-free community activity ranking"),
            ),
        )

    # ── /seviye-rol (/level-role) Grubu ──

    seviye_rol_grubu = app_commands.Group(
        name=komut_adi("seviye-rol", "level-role"),
        description=aciklama("Belirli aktivite seviyelerinde otomatik verilecek rolleri yönetir", "Manage automatic role rewards for activity levels"),
        default_permissions=discord.Permissions(manage_roles=True),
        guild_only=True,
    )

    @seviye_rol_grubu.command(
        name=komut_adi("ayarla", "set"),
        description=aciklama("Bir seviye için ödül rolü tanımlar", "Assign a role reward to a level"),
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    @app_commands.rename(seviye=secenek_adi("seviye", "level"), rol=secenek_adi("rol", "role"))
    async def seviye_rol_ayarla(
        self,
        interaction: discord.Interaction,
        seviye: app_commands.Range[int, 1, 200],
        rol: discord.Role,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        if not rol_atanabilir_mi(interaction.guild, interaction.user, rol):
            await hata_gonder(interaction, "dokunulmaz")
            return
        await db.seviye_rolu_ayarla(interaction.guild.id, seviye, rol.id)
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Seviye Rolü Kaydedildi", "Level Role Saved"),
                metin(
                    "**Seviye {sv}** ulaşan üyelere {rol} rolü otomatik verilecek.",
                    "Members reaching **Level {sv}** will automatically receive {rol}.",
                    sv=seviye,
                    rol=rol.mention,
                ),
            ),
            gizli=True,
        )

    @seviye_rol_grubu.command(
        name=komut_adi("sil", "remove"),
        description=aciklama("Bir seviyenin ödül rolünü kaldırır", "Remove a level role reward"),
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    @app_commands.rename(seviye=secenek_adi("seviye", "level"))
    async def seviye_rol_sil(
        self, interaction: discord.Interaction, seviye: app_commands.Range[int, 1, 200]
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        silindi = await db.seviye_rolu_sil(interaction.guild.id, seviye)
        if not silindi:
            await hata_gonder(interaction, "bulunamadi", oge=str(seviye))
            return
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Seviye Rolü Kaldırıldı", "Level Role Removed"),
                metin("**Seviye {sv}** rol ödülü silindi.", "Removed role reward for **Level {sv}**.", sv=seviye),
            ),
            gizli=True,
        )

    @seviye_rol_grubu.command(
        name=komut_adi("liste", "list"),
        description=aciklama("Tanımlı seviye rollerini gösterir", "List configured level roles"),
    )
    @app_commands.checks.has_permissions(manage_roles=True)
    async def seviye_rol_liste(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        roller = await db.seviye_rollerini_getir(interaction.guild.id)
        govde = (
            "\n".join(f"**{metin('Seviye', 'Level')} {r['seviye']}** -> <@&{r['rol_id']}>" for r in roller)
            if roller
            else metin("Tanımlı seviye rolü yok.", "No level roles configured.")
        )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(metin("Seviye Rolleri", "Level Roles"), govde),
            gizli=True,
        )

    # ── /takip (/alerts) Grubu ──

    takip_grubu = app_commands.Group(
        name=komut_adi("takip", "alerts"),
        description=aciklama("YouTube, Twitch ve Kick yayın/video bildirimlerini yönetir", "Manage YouTube, Twitch, and Kick live/upload alerts"),
        default_permissions=discord.Permissions(manage_guild=True),
        guild_only=True,
    )

    @takip_grubu.command(
        name=komut_adi("ekle", "add"),
        description=aciklama("Yeni bir YouTube, Twitch veya Kick kanalı takibe alır", "Add a YouTube, Twitch, or Kick alert"),
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.rename(
        platform=secenek_adi("platform", "platform"),
        hedef=secenek_adi("hedef", "channel-name"),
        kanal=secenek_adi("kanal", "announce-channel"),
        mesaj=secenek_adi("mesaj", "message"),
    )
    @app_commands.choices(
        platform=[
            app_commands.Choice(name="YouTube", value="youtube"),
            app_commands.Choice(name="Twitch", value="twitch"),
            app_commands.Choice(name="Kick", value="kick"),
        ]
    )
    @app_commands.describe(
        platform=aciklama("Platform seçimi", "Streaming platform"),
        hedef=aciklama("YouTube UC... ID veya @kullanici, Twitch/Kick kullanıcı adı", "YouTube UC... ID or @handle, or Twitch/Kick username"),
        kanal=aciklama("Bildirimin düşeceği metin kanalı", "Text channel for notifications"),
        mesaj=aciklama("İsteğe bağlı özel bildirim metni", "Optional custom notification text"),
    )
    async def takip_ekle(
        self,
        interaction: discord.Interaction,
        platform: app_commands.Choice[str],
        hedef: str,
        kanal: discord.TextChannel,
        mesaj: str | None = None,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        plat = platform.value
        hedef_id = hedef.strip()
        gorunen = hedef_id

        if plat == "youtube":
            cozulen = await self._youtube_id_coz(hedef_id)
            if not cozulen:
                await guvenli_yanit(
                    interaction,
                    view=hata_karti(
                        metin("YouTube Kanalı Bulunamadı", "YouTube Channel Not Found"),
                        metin(
                            "Geçerli bir `UC...` kanal kimliği veya `@kullanici` adı gir.",
                            "Provide a valid `UC...` channel ID or `@handle`.",
                        ),
                    ),
                    gizli=True,
                )
                return
            hedef_id, gorunen = cozulen
        else:
            hedef_id = hedef_id.lstrip("@").split("/")[-1].lower()
            gorunen = hedef_id

        await db.takip_ekle(
            interaction.guild.id,
            kanal.id,
            plat,
            hedef_id,
            gorunen,
            (mesaj or "").strip()[:300],
        )
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Takip Eklendi", "Alert Added"),
                metin(
                    "**{plat}** üzerinden **{ad}** kanalı {kanal} kanalına bağlandı.",
                    "Tracking **{ad}** on **{plat}** -> {kanal}.",
                    plat=platform.name,
                    ad=gorunen,
                    kanal=kanal.mention,
                ),
            ),
            gizli=True,
        )

    @takip_grubu.command(
        name=komut_adi("sil", "remove"),
        description=aciklama("Kayıtlı bir yayın/video takibini kaldırır", "Remove an existing stream/upload alert"),
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    @app_commands.rename(platform=secenek_adi("platform", "platform"), hedef=secenek_adi("hedef", "channel-name"))
    @app_commands.choices(
        platform=[
            app_commands.Choice(name="YouTube", value="youtube"),
            app_commands.Choice(name="Twitch", value="twitch"),
            app_commands.Choice(name="Kick", value="kick"),
        ]
    )
    async def takip_sil(
        self,
        interaction: discord.Interaction,
        platform: app_commands.Choice[str],
        hedef: str,
    ) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        silindi = await db.takip_sil(interaction.guild.id, platform.value, hedef.strip().lstrip("@"))
        if not silindi:
            await hata_gonder(interaction, "bulunamadi", oge=hedef)
            return
        await guvenli_yanit(
            interaction,
            view=basari_karti(
                metin("Takip Kaldırıldı", "Alert Removed"),
                metin("**{ad}** takipten çıkarıldı.", "Removed **{ad}** from alerts.", ad=hedef),
            ),
            gizli=True,
        )

    @takip_grubu.command(
        name=komut_adi("liste", "list"),
        description=aciklama("Bu sunucudaki tüm aktif yayın takiplerini listeler", "List all active alerts in this server"),
    )
    @app_commands.checks.has_permissions(manage_guild=True)
    async def takip_liste(self, interaction: discord.Interaction) -> None:
        await guvenli_ertele(interaction, gizli=True)
        assert interaction.guild is not None
        takipler = await db.takipleri_listele(interaction.guild.id)
        if not takipler:
            govde = metin("Bu sunucuda aktif takip bulunmuyor.", "No active alerts configured in this server.")
        else:
            govde = "\n".join(
                f"• **{t['platform'].capitalize()}** `{t['gorunen_ad']}` (`{t['hedef_id']}`) -> <#{t['kanal_id']}>"
                for t in takipler[:20]
            )
        await guvenli_yanit(
            interaction,
            view=bilgi_karti(metin("Aktif Takipler", "Active Alerts"), govde),
            gizli=True,
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Etkilesim(bot))
