"""
MezarBot giriş noktası.

Çalıştırma: venv/bin/python main.py
Tüm yollar bot dizinine göre çözülür (bkz. yapilandirma.py); çalışma dizininden bağımsızdır.
Bu modülü import etmek yan etkisizdir (kilit/log/token kontrolü sadece baslat() içinde).
"""
import asyncio
import difflib
import fcntl
import logging
import logging.handlers
import os
import signal
import ssl
import sys
import tracemalloc

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from yapilandirma import (
    EK_COGLAR, ENV_DOSYA, GECICI_DIZIN, KILIT_DOSYA, LOG_DOSYA,
    MEMBER_PROFILI, MUZIK_PROFILI, PREFIX, PROFIL_ENV_DOSYA, SAHIP_ID
)
from database import EkonomiMigrasyonHatasi, veritabanini_kur
from dil import DilAgaci, DilCevirmeni, _t, kancalari_kur

try:
    import certifi
except ImportError:
    certifi = None

logger = logging.getLogger('MezarBot')

# systemd birimi bu kodlarla çıkışta yeniden başlatmaz (RestartPreventExitStatus)
KILIT_CIKIS_KODU = 3           # başka bir örnek zaten çalışıyor
YAPILANDIRMA_CIKIS_KODU = 78   # EX_CONFIG — ör. DISCORD_TOKEN boş

_kilit_dosyasi = None  # süreç boyunca açık kalmalı: flock bu dosya tanıtıcısına bağlı

# Opsiyonel anahtarlar: boşsa ilgili özellik devre dışı kalır, bot çalışmaya devam eder
OPSIYONEL_ANAHTARLAR = (
    ("GROQ_API_KEY", "AI sohbet (@MezarBot)"),
    ("SPOTIFY_CLIENT_ID", "Spotify API (yoksa Spotify linkleri embed sayfasından çözülür)"),
    ("SPOTIFY_CLIENT_SECRET", "Spotify API"),
)


def opsiyonel_anahtarlari_raporla():
    """Hangi opsiyonel özelliklerin açık olduğunu log'a yazar. Anahtar DEĞERLERİNİ asla yazdırmaz."""
    for anahtar, ozellik in OPSIYONEL_ANAHTARLAR:
        if MUZIK_PROFILI and not anahtar.startswith("SPOTIFY"):
            continue   # MüzikBaba yalnızca müzik çalar
        if MEMBER_PROFILI:
            continue   # MezarMember yalnızca topluluk ve Mezarpoly yönetir
        if (os.getenv(anahtar) or "").strip():
            logger.info(f"🔑 {anahtar} ayarlı → {ozellik}: aktif")
        else:
            logger.warning(f"🔑 {anahtar} boş → {ozellik}: devre dışı")
    if not (MUZIK_PROFILI or MEMBER_PROFILI) and (os.getenv("HUGGINGFACE_TOKEN") or "").strip():
        logger.info("🔑 HUGGINGFACE_TOKEN ayarlı ama şu an hiçbir özellik kullanmıyor.")


def loglari_kur():
    """Konsol (systemd altında journal'a gider) + boyutu sınırlı dönen log dosyası."""
    bicim = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
    konsol = logging.StreamHandler()
    dosya = logging.handlers.RotatingFileHandler(
        LOG_DOSYA, maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8')
    for handler in (konsol, dosya):
        handler.setFormatter(bicim)
    logging.basicConfig(level=logging.INFO, handlers=[konsol, dosya])


def tek_ornek_kilidi_al():
    """flock tabanlı tek örnek kilidi (Linux).

    Kilit, dosya tanıtıcısı açık kaldığı sürece tutulur. Süreç ölürse (çökme / kill -9 dahil)
    çekirdek kilidi kendisi bırakır — bayat PID kontrolüne veya dosyayı silmeye gerek yoktur.
    Dosyadaki PID sadece bilgi amaçlıdır."""
    global _kilit_dosyasi
    try:
        dosya = open(KILIT_DOSYA, "a+", encoding="utf-8")
    except OSError as e:
        logger.critical(f"Kilit dosyası açılamadı ({KILIT_DOSYA}): {e}")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    try:
        fcntl.flock(dosya.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        dosya.seek(0)
        eski_pid = dosya.read().strip() or "?"
        dosya.close()
        logger.critical(f"HATA: Bot zaten çalışıyor! (PID: {eski_pid}, kilit: {KILIT_DOSYA})")
        sys.exit(KILIT_CIKIS_KODU)
    dosya.seek(0)
    dosya.truncate()
    dosya.write(str(os.getpid()))
    dosya.flush()
    _kilit_dosyasi = dosya


intents = discord.Intents.default()   # guilds, voice_states, reactions, DM'ler dahil; presences YOK
intents.message_content = True        # [PRIVILEGED] prefix komutları, kelime oyunu, AI, oto-mod
intents.members = True                # [PRIVILEGED] hoşgeldin/otorol, get_member, ses kanalı üyeleri

# owner_id: commands.is_owner() ile config.json'daki sahip_id aynı kaynaktan gelsin
# chunk_guilds_at_startup=False: Başlangıçta tüm üyeleri çekip Gateway'i tıkamaz, ihtiyaç anında önbelleğe alır
kancalari_kur()   # buton/menü/modal/olaylar sunucunun dilinde çalışsın
# Varsayılan: @everyone/@here ve rol etiketi asla tetiklenmez (yapay zekâ yanıtı, kullanıcı metni yankısı vb.);
# bilerek etiketleyen yer (ör. /yaz, yetkisi olana) gönderimde kendi AllowedMentions'ını verir.
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None, owner_id=SAHIP_ID,
                   chunk_guilds_at_startup=False, max_messages=200, tree_cls=DilAgaci,
                   allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True, replied_user=True))

# Yüklenecek Vagonlar
if MUZIK_PROFILI:
    # İkinci bot hesabı (MüzikBaba): yalnızca müzik. Ana botla aynı sunucuda başka bir ses kanalında çalar.
    vagonlar = ['cogs.muzik', 'cogs.muzikbaba']
elif MEMBER_PROFILI:
    # Mezar Cafe Topluluk & Mezarpoly bot hesabı (MezarMember): hesap eşleme, roller, destek/ticket ve İngilizce müzik
    vagonlar = ['cogs.mezarpoly', 'cogs.destek', 'cogs.yonetim', 'cogs.muzik', 'cogs.durum_rotator', 'cogs.ozel_oda']
else:
    # Klasik MezarBot: genel çok sunuculu müzik, ses odası ve topluluk botu
    vagonlar = [
        'cogs.yonetim', 'cogs.yapayzeka', 'cogs.muzik', 'cogs.yardim',
        'cogs.ses_aktivite', 'cogs.durum_rotator',
        'cogs.ozel_oda'
    ]
    vagonlar += [c for c in EK_COGLAR if c not in vagonlar]   # config.json → ek_coglar (kuruluma özel)


@bot.event
async def on_ready():
    # İlk bağlantıda slash sync yap, reconnect'lerde tekrarlama
    if not getattr(bot, '_hazir', False):
        bot._hazir = True

        # 1. Global senkronizasyon (Discord geneli arka plan)
        try:
            senkron = await bot.tree.sync()
            logger.info(f"{len(senkron)} slash komutu global olarak senkronize edildi.")
        except Exception as e:
            logger.error(f"Slash sync hatasi: {e}")

        # 2. Sunucuya özel kopyaları temizle: global + sunucu kopyası birlikte olunca Discord her komutu
        #    İKİ KEZ gösterir. (Eskiden burada copy_global_to ile her sunucuya kopyalanıyordu.)
        for g in bot.guilds:
            try:
                bot.tree.clear_commands(guild=g)
                await bot.tree.sync(guild=g)
            except Exception as e:
                logger.warning(f"{g.name} ({g.id}) sunucu komutları temizlenemedi: {e}")

        from cogs.muzik import kalici_durumu_yukle
        await kalici_durumu_yukle(bot)

    logger.info(f'{bot.user.name} hazir! {len(bot.guilds)} sunucu | {sum(g.member_count or 0 for g in bot.guilds)} kullanici')


def _ic_hata(error):
    """HybridCommandError → CommandInvokeError → asıl istisna zincirini açar."""
    for _ in range(4):
        ic = getattr(error, "original", None)
        if ic is None:
            break
        error = ic
    return error


@bot.event
async def on_command_error(ctx, error):
    # Çoklu müzik botu: komutu başka bir müzik botu üstlendi → sessiz kal
    from cogs.muzik.ornekler import BaskaOrnekte   # içeride: main'i import etmek müzik paketini yüklemesin
    if isinstance(error, BaskaOrnekte):
        return
    # MüzikBaba ana botun komutlarını tanımaz; "Bunu mu demek istedin?" ile araya girmesin
    if MUZIK_PROFILI and isinstance(error, commands.CommandNotFound):
        return
    # Cooldown hatası
    if isinstance(error, commands.CommandOnCooldown):
        kalan_sure = int(error.retry_after)
        uyari_mesaji = await ctx.send(_t("⏳ **Yavaşla!** Sistemi soğutuyoruz. Yeni bir işlem yapmak için **{kalan_sure} saniye** daha beklemelisin.", kalan_sure=kalan_sure))
        await asyncio.sleep(7)
        try:
            await uyari_mesaji.delete()
        except discord.NotFound:
            pass
    # Komut bulunamadı
    elif isinstance(error, commands.CommandNotFound):
        t = difflib.get_close_matches(ctx.invoked_with, [c.name for c in bot.commands], n=1, cutoff=0.5)
        if t:
            await ctx.send(_t("Bunu mu demek istedin? 👉 **{PREFIX}{t}**", PREFIX=PREFIX, t=t[0]), delete_after=5)
    # Eksik argüman
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(_t("⚠️ Eksik parametre: `{name}`. Kullanım için `{PREFIX}yardim` yaz.", name=error.param.name, PREFIX=PREFIX), delete_after=7)
    # Yetki hatası
    elif isinstance(error, commands.MissingPermissions):
        await ctx.send(_t("🚫 Bu komutu kullanmak için yetkin yok!"), delete_after=5)
    # DM'de sunucu komutu
    elif isinstance(error, commands.NoPrivateMessage):
        # Özel (Türkçe) mesajla fırlatıldıysa onu göster (ör. ekonomi: "sunucu bazlıdır"),
        # discord.py'nin İngilizce varsayılan mesajı yerine genel Türkçe mesaj.
        mesaj = str(error)
        if not mesaj or mesaj == str(commands.NoPrivateMessage()):
            mesaj = _t("❌ Bu komut sadece sunucularda kullanılabilir.")
        await ctx.send(mesaj, delete_after=10)
    # Sahip komutu
    elif isinstance(error, commands.NotOwner):
        await ctx.send(_t("🚫 Bu komut sadece bot sahibine özel."), delete_after=5)
    # Check hatası (yönetici / VIP kontrolü vb.)
    elif isinstance(error, commands.CheckFailure):
        await ctx.send(_t("🚫 Bu komut için yetkin yok! (Sunucu yöneticisi — *Yönetici* / *Sunucuyu Yönet* yetkisi — gerekir)"), delete_after=5)
    # Etkileşim süresi dolmuş / başka bir süreç yanıtlamış (10062 / 40060): yanıt gönderilemez
    elif ctx.interaction is not None and getattr(_ic_hata(error), "code", None) in (10062, 40060):
        yas = (discord.utils.utcnow() - ctx.interaction.created_at).total_seconds()
        logger.warning(f"Etkileşim yanıtlanamadı ({ctx.command}, kod {_ic_hata(error).code}, etkileşim yaşı {yas:.1f} sn). "
                       f"Yaş < 3 sn ise aynı token başka bir yerde de çalışıyor olabilir.")
    # Diğer hatalar
    else:
        logger.error(f"Komut Hatası ({ctx.command}): {error}", exc_info=True)
        try:
            await ctx.send(_t("⚠️ Beklenmedik bir hata oluştu. Lütfen tekrar dene."), delete_after=7)
        except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorError):
            logger.warning(f"Hata mesajı gönderilemedi (ağ/SSL sorunu): {ctx.command}")


@bot.tree.error
async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    """Slash komutları için genel hata yakalayıcı."""
    from cogs.muzik.ornekler import OrnekYonlendirme
    if isinstance(error, OrnekYonlendirme):        # yanlış müzik botu seçildi → doğru botu söyle
        mesaj = str(error)
    elif isinstance(error, app_commands.CommandOnCooldown):
        kalan = int(error.retry_after)
        mesaj = _t("⏳ Yavaşla! Bu komut soğuma süresinde. **{kalan} saniye** sonra tekrar deneyebilirsin.", kalan=kalan)
    elif isinstance(error, app_commands.MissingPermissions):
        mesaj = _t("🚫 Bu komutu kullanmak için gerekli Discord yetkisine sahip değilsin.")
    elif isinstance(error, app_commands.BotMissingPermissions):
        mesaj = _t("🚫 Bot bu komutu çalıştırmak için gerekli sunucu yetkilerine sahip değil.")
    elif isinstance(error, app_commands.CheckFailure):
        mesaj = _t("🚫 Bu komutu kullanmak için yetkin yok (Yönetici yetkisi gereklidir).")
    elif isinstance(error, app_commands.NoPrivateMessage):
        mesaj = _t("❌ Bu komut sadece sunucularda kullanılabilir.")
    else:
        cmd_name = interaction.command.name if interaction.command else "Bilinmeyen"
        logger.error(f"Slash Komut Hatası ({cmd_name}): {error}", exc_info=True)
        mesaj = _t("⚠️ İşlem sırasında beklenmedik bir hata oluştu. Lütfen tekrar dene.")

    try:
        if interaction.response.is_done():
            await interaction.followup.send(mesaj, ephemeral=True)
        else:
            await interaction.response.send_message(mesaj, ephemeral=True)
    except Exception as e:
        logger.warning(f"Slash hata yanıtı iletilemedi: {e}")


async def _kapat(sinyal):
    """SIGTERM/SIGINT: botu düzgün kapat. Bot.close() cog'ları kaldırır → ekonomi XP buffer'ı DB'ye yazılır."""
    logger.info(f"{sinyal.name} alındı, bot kapatılıyor...")
    try:
        await bot.close()
    except AttributeError as e:
        # aiohttp bağlayıcısı zaten kapanmışsa ('NoneType' ... '_abort') kapanış zaten tamam; yakalanmamış görev hatası üretme
        logger.debug(f"Kapanışta zararsız aiohttp hatası: {e}")


async def main(token):
    # ── Discord.py SSL Connector ──
    # Keep-alive havuzu ile TLS el sıkışma yükü azaltılır; eski bağlantılar 15 sn'de kapanır.
    _ssl_ctx = ssl.create_default_context()   # sistem CA deposu
    if certifi:
        _ssl_ctx.load_verify_locations(certifi.where())
    bot.http.connector = aiohttp.TCPConnector(
        ssl=_ssl_ctx, limit=30, keepalive_timeout=15, ttl_dns_cache=300, enable_cleanup_closed=True
    )
    logger.info("🔒 SSL connector (keepalive pool) yapılandırıldı.")

    loop = asyncio.get_running_loop()
    for sinyal in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sinyal, lambda s=sinyal: asyncio.create_task(_kapat(s)))

    async with bot:
        await bot.tree.set_translator(DilCevirmeni())   # slash açıklamaları İngilizce istemcilerde İngilizce
        for vagon in vagonlar:
            try:
                await bot.load_extension(vagon)
                logger.info(f"📦 Yüklendi: {vagon}")
            except Exception as e:
                logger.error(f"❌ Hata: {vagon} yüklenemedi. Sebep: {e}", exc_info=True)
        await bot.start(token)


def baslat():
    if not tracemalloc.is_tracing():
        tracemalloc.start(1)
    loglari_kur()
    tek_ornek_kilidi_al()

    token = (os.getenv("DISCORD_TOKEN") or "").strip()
    if not token:
        logger.critical(f"HATA: DISCORD_TOKEN boş! Bot token'ını {PROFIL_ENV_DOSYA or ENV_DOSYA} dosyasına yaz.")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    opsiyonel_anahtarlari_raporla()

    os.makedirs(GECICI_DIZIN, exist_ok=True)
    # Şema + migrasyonlar + cache: cog'lar yüklenmeden ve Discord'a bağlanmadan önce hazır olsun
    try:
        veritabanini_kur()
    except EkonomiMigrasyonHatasi as e:
        # Migrasyon geri alındı, DB değişmedi. Yeniden başlatma aynı hatayı verir (78 → systemd tekrar denemez).
        logger.critical(f"HATA: Ekonomi migrasyonu yapılamadı, bot başlatılmıyor: {e}")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    try:
        asyncio.run(main(token))
    except discord.PrivilegedIntentsRequired:
        logger.critical("HATA: Discord Developer Portal → Bot → 'Server Members Intent' ve 'Message Content Intent' açık olmalı.")
        sys.exit(YAPILANDIRMA_CIKIS_KODU)
    # Müzik: yt-dlp güncellendiyse bot.cikis_kodu = 75 → systemd (Restart=on-failure) yeni sürümle yeniden başlatır
    cikis_kodu = getattr(bot, 'cikis_kodu', 0)
    if cikis_kodu:
        sys.exit(cikis_kodu)


if __name__ == "__main__":
    baslat()
