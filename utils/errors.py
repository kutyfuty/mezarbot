"""
MezarBot v2 — Merkezi, çözüm odaklı hata fabrikası (%100 TR / %100 EN).
"""
from __future__ import annotations

from typing import Any

import discord

from dil import metin
from utils.ui_kit import guvenli_yanit, hata_karti


def hata_mesaji(kod: str, **degerler: Any) -> tuple[str, str]:
    """Hata koduna karşılık gelen (başlık, çözüm odaklı açıklama) ikilisini döner."""
    yetki = degerler.get("yetki")
    kalan = degerler.get("kalan", 3)
    parametre = degerler.get("parametre", "")
    oge = degerler.get("oge", "")
    detay = degerler.get("detay", "")

    if kod == "yetki_yok":
        if yetki:
            return (
                metin("Yetki Gerekli", "Permission Required"),
                metin(
                    "Bu işlemi kullanmak için **{yetki}** yetkisine sahip olmalısın.",
                    "You need the **{yetki}** permission to use this action.",
                    yetki=yetki,
                ),
            )
        return (
            metin("Yetki Gerekli", "Permission Required"),
            metin(
                "Bu işlemi gerçekleştirmek için yeterli sunucu yetkin bulunmuyor.",
                "You do not have sufficient server permissions to perform this action.",
            ),
        )

    if kod == "bot_yetki_yok":
        if yetki:
            return (
                metin("Bot Yetkisi Eksik", "Missing Bot Permission"),
                metin(
                    "Bu işlemi tamamlayabilmem için bana **{yetki}** yetkisi verilmeli ve rolüm hedef rolün üstünde olmalı.",
                    "I need the **{yetki}** permission and a higher role position to complete this action.",
                    yetki=yetki,
                ),
            )
        return (
            metin("Bot Yetkisi Eksik", "Missing Bot Permission"),
            metin(
                "Bu kanala veya kullanıcıya işlem yapabilmek için gerekli rol yetkilerim eksik.",
                "I am missing the required permissions for this channel or member.",
            ),
        )

    if kod == "dokunulmaz":
        return (
            metin("İşlem Uygulanamadı", "Action Blocked"),
            metin(
                "Bu kullanıcıya rol hiyerarşisi veya koruma kuralı nedeniyle işlem uygulanamaz.",
                "This member cannot be moderated due to role hierarchy or protection rules.",
            ),
        )

    if kod == "sunucu_gerekli":
        return (
            metin("Sunucu Gerekli", "Server Only"),
            metin(
                "Bu komut yalnızca bir sunucu kanalında kullanılabilir.",
                "This command can only be used inside a server channel.",
            ),
        )

    if kod == "ses_kanali_gerekli":
        return (
            metin("Ses Kanalında Değilsin", "Voice Channel Required"),
            metin(
                "Müzik başlatmak veya yönetmek için önce bir ses kanalına katıl.",
                "Join a voice channel first to start or control music playback.",
            ),
        )

    if kod == "farkli_ses_kanali":
        return (
            metin("Farklı Ses Kanalındasın", "Different Voice Channel"),
            metin(
                "Kontrol etmek için botun bulunduğu ses kanalına katılmalısın.",
                "You must be in the same voice channel as the bot to control playback.",
            ),
        )

    if kod == "dj_gerekli":
        return (
            metin("DJ Yetkisi Gerekli", "DJ Role Required"),
            metin(
                "Bu işlem için sunucunun DJ rolüne, yönetici yetkisine veya ses kanalında tek başına olmaya ihtiyacın var.",
                "This action requires the server DJ role, administrator permission, or being alone in the voice channel.",
            ),
        )

    if kod == "muzik_calmiyor":
        return (
            metin("Aktif Oynatma Yok", "Nothing Playing"),
            metin(
                "Şu anda çalan bir parça yok. Başlamak için `/cal` komutunu kullanabilirsin.",
                "Nothing is playing right now. Use `/play` to start a track.",
            ),
        )

    if kod == "muzik_sunucu_yok":
        return (
            metin("Ses Sunucusu Hazırlanıyor", "Audio Server Unavailable"),
            metin(
                "Müzik sunucusuyla bağlantı şu an kurulamıyor. Birkaç saniye sonra tekrar dene.",
                "The audio server is currently reconnecting. Please try again in a few seconds.",
            ),
        )

    if kod == "gecersiz_sure":
        return (
            metin("Geçersiz Süre Biçimi", "Invalid Duration Format"),
            metin(
                "Geçerli bir süre yaz. Örnekler: `30sn`, `10dk`, `2sa`, `7g`, `1h` veya `1sa 30dk`.",
                "Enter a valid duration. Examples: `30s`, `10m`, `2h`, `7d`, `1w`, or `1h 30m`.",
            ),
        )

    if kod == "soguma":
        return (
            metin("Kısa Bekleme Süresi", "Cooldown Active"),
            metin(
                "Bu komutu tekrar kullanmadan önce **{kalan} saniye** bekle.",
                "Please wait **{kalan} seconds** before using this command again.",
                kalan=kalan,
            ),
        )

    if kod == "eksik_parametre":
        return (
            metin("Eksik Bilgi", "Missing Parameter"),
            metin(
                "`{parametre}` alanı boş bırakılamaz. Komut açıklamasına göz atıp tekrar dene.",
                "The `{parametre}` parameter is required. Check the command usage and try again.",
                parametre=parametre,
            ),
        )

    if kod == "bulunamadi":
        return (
            metin("Sonuç Bulunamadı", "Not Found"),
            metin(
                "Aradığın kayıt bulunamadı{ek}. Yazımı kontrol edip tekrar dene.",
                "The requested item could not be found{ek}. Check the spelling and try again.",
                ek=f" (`{oge}`)" if oge else "",
            ),
        )

    return (
        metin("İşlem Tamamlanamadı", "Action Failed"),
        detay
        or metin(
            "Beklenmeyen bir hata oluştu. Birkaç saniye sonra tekrar dene.",
            "An unexpected error occurred. Please try again in a moment.",
        ),
    )


def hata_gorunumu(kod: str, **degerler: Any) -> discord.ui.LayoutView:
    """Hata kodunu Components V2 hata kartına dönüştürür."""
    baslik, aciklama = hata_mesaji(kod, **degerler)
    return hata_karti(baslik, aciklama)


async def hata_gonder(
    interaction: discord.Interaction,
    kod: str,
    *,
    gizli: bool = True,
    **degerler: Any,
) -> discord.Message | None:
    """Çözüm odaklı hata kartını etkileşime güvenle gönderir."""
    return await guvenli_yanit(interaction, view=hata_gorunumu(kod, **degerler), gizli=gizli)
