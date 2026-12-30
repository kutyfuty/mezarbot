"""
MezarBot v2 — Discord Components V2 UI Kiti.

Mezar Café yüksek kontrastlı gece/editoryal paletini kullanır.
Tüm etkileşim yardımcıları 10062/40060 hatalarına karşı korumalıdır.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

import discord

logger = logging.getLogger("MezarBot.UI")

# Mezar Café renk paleti
RENK_ANA = 0xA6F05A     # Başarı / birincil vurgu (lime)
RENK_MOR = 0xC3B1FF     # Müzik / etkileşimli kartlar (lavanta)
RENK_HATA = 0xE5484D    # Hata / tehlikeli işlem (kızıl)
RENK_UYARI = 0xF2C94C   # Uyarı / moderasyon (amber)
RENK_BILGI = 0x2B2D31   # Nötr gece kartı


def kart_olustur(
    baslik: str,
    govde: str,
    *,
    renk: int = RENK_MOR,
    alt_bilgi: str | None = None,
    bolumler: Sequence[str] | None = None,
    bilesenler: Sequence[discord.ui.Item] | None = None,
    zaman_asimi: float | None = 180.0,
) -> discord.ui.LayoutView:
    """Temiz, yüksek kontrastlı Components V2 kartı (LayoutView + Container) üretir."""
    gorunum = discord.ui.LayoutView(timeout=zaman_asimi)
    icerikler: list[discord.ui.Item] = []

    ana_metin = f"### {baslik}\n{govde}" if baslik else govde
    icerikler.append(discord.ui.TextDisplay(ana_metin[:3800]))

    if bolumler:
        for bolum in bolumler:
            temiz = bolum.strip()
            if not temiz:
                continue
            icerikler.append(discord.ui.Separator(visible=True))
            icerikler.append(discord.ui.TextDisplay(temiz[:3800]))

    if bilesenler:
        icerikler.append(discord.ui.Separator(visible=True))
        icerikler.extend(bilesenler)

    if alt_bilgi:
        icerikler.append(discord.ui.TextDisplay(f"-# {alt_bilgi[:500]}"))

    kapsayici = discord.ui.Container(*icerikler, accent_color=renk)
    gorunum.add_item(kapsayici)
    return gorunum


def basari_karti(
    baslik: str,
    aciklama: str,
    *,
    alt_bilgi: str | None = None,
    bolumler: Sequence[str] | None = None,
    bilesenler: Sequence[discord.ui.Item] | None = None,
    zaman_asimi: float | None = 180.0,
) -> discord.ui.LayoutView:
    return kart_olustur(
        baslik,
        aciklama,
        renk=RENK_ANA,
        alt_bilgi=alt_bilgi,
        bolumler=bolumler,
        bilesenler=bilesenler,
        zaman_asimi=zaman_asimi,
    )


def hata_karti(
    baslik: str,
    aciklama: str,
    *,
    alt_bilgi: str | None = None,
    zaman_asimi: float | None = 60.0,
) -> discord.ui.LayoutView:
    return kart_olustur(
        baslik,
        aciklama,
        renk=RENK_HATA,
        alt_bilgi=alt_bilgi,
        zaman_asimi=zaman_asimi,
    )


def uyari_karti(
    baslik: str,
    aciklama: str,
    *,
    alt_bilgi: str | None = None,
    bolumler: Sequence[str] | None = None,
    zaman_asimi: float | None = 120.0,
) -> discord.ui.LayoutView:
    return kart_olustur(
        baslik,
        aciklama,
        renk=RENK_UYARI,
        alt_bilgi=alt_bilgi,
        bolumler=bolumler,
        zaman_asimi=zaman_asimi,
    )


def bilgi_karti(
    baslik: str,
    aciklama: str,
    *,
    alt_bilgi: str | None = None,
    bolumler: Sequence[str] | None = None,
    bilesenler: Sequence[discord.ui.Item] | None = None,
    zaman_asimi: float | None = 180.0,
) -> discord.ui.LayoutView:
    return kart_olustur(
        baslik,
        aciklama,
        renk=RENK_MOR,
        alt_bilgi=alt_bilgi,
        bolumler=bolumler,
        bilesenler=bilesenler,
        zaman_asimi=zaman_asimi,
    )


def embed_olustur(
    baslik: str,
    aciklama: str = "",
    *,
    renk: int = RENK_MOR,
    alt_bilgi: str | None = None,
    alanlar: Sequence[tuple[str, str, bool]] | None = None,
    kucuk_resim: str | None = None,
) -> discord.Embed:
    """Denetim kayıtları ve sade bildirimler için yedek Embed yardımcısı."""
    embed = discord.Embed(title=baslik[:256], description=aciklama[:4096], color=renk)
    if alanlar:
        for ad, deger, satir_ici in alanlar:
            embed.add_field(name=ad[:256], value=deger[:1024] or "-", inline=satir_ici)
    if kucuk_resim:
        embed.set_thumbnail(url=kucuk_resim)
    if alt_bilgi:
        embed.set_footer(text=alt_bilgi[:2048])
    return embed


async def guvenli_ertele(
    interaction: discord.Interaction,
    *,
    gizli: bool = False,
    dusunuyor: bool = True,
) -> bool:
    """Etkileşimi 10062/40060 hatası üretmeden güvenle erteler."""
    if interaction.response.is_done():
        return True
    try:
        if interaction.type == discord.InteractionType.component and not dusunuyor:
            await interaction.response.defer()
        else:
            await interaction.response.defer(ephemeral=gizli, thinking=dusunuyor)
        return True
    except (discord.NotFound, discord.InteractionResponded):
        return interaction.response.is_done()
    except discord.HTTPException as hata:
        if hata.code in (10062, 40060):
            return False
        logger.warning("Etkileşim ertelenemedi (kod=%s): %s", hata.code, hata)
        return False


async def guvenli_yanit(
    interaction: discord.Interaction,
    *,
    view: discord.ui.LayoutView | discord.ui.View | None = None,
    embed: discord.Embed | None = None,
    content: str | None = None,
    gizli: bool = False,
    dosya: discord.File | None = None,
) -> discord.Message | None:
    """Yanıtlanmamış veya ertelenmiş etkileşime güvenle yanıt gönderir.

    LayoutView (Components V2) gönderilirken Discord kuralı gereği content/embed
    birlikte gönderilmez.
    """
    kwargs: dict[str, object] = {"ephemeral": gizli}
    if isinstance(view, discord.ui.LayoutView):
        kwargs["view"] = view
    else:
        if view is not None:
            kwargs["view"] = view
        if embed is not None:
            kwargs["embed"] = embed
        if content is not None:
            kwargs["content"] = content
    if dosya is not None:
        kwargs["file"] = dosya

    try:
        if interaction.response.is_done():
            return await interaction.followup.send(wait=True, **kwargs)  # type: ignore[arg-type]
        await interaction.response.send_message(**kwargs)  # type: ignore[arg-type]
        try:
            return await interaction.original_response()
        except discord.HTTPException:
            return None
    except discord.HTTPException as hata:
        if hata.code in (10062, 40060):
            return None
        logger.warning("Etkileşim yanıtı gönderilemedi (kod=%s): %s", hata.code, hata)
        return None
