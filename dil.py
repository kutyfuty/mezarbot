"""
MezarBot v2 — %100 katı dil izolasyonu.

- `mezarbot` profili: %100 doğal günlük Türkçe (sıfır İngilizce sızıntısı).
- `member` profili: %100 doğal İngilizce (sıfır Türkçe sızıntısı).

Komut adları, alt komutlar, seçenekler ve tüm metinler profil diline göre
tek kaynak üzerinden çözülür.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
from typing import Any

import discord
from discord import app_commands

from yapilandirma import MEMBER_PROFILI, PROFIL_DILI

logger = logging.getLogger("MezarBot.Dil")

DILLER = ("tr", "en")
_aktif: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mezarbot_dil", default=PROFIL_DILI
)

# Geriye dönük _t() çağrıları için kompakt çekirdek sözlük
CEVIRI_EN: dict[str, str] = {
    "Bu komut sadece sunucularda kullanılabilir.": "This command can only be used in a server.",
    "Bu komut sadece bot sahibine özeldir.": "This command is restricted to the bot owner.",
    "Bu komutu kullanmak için yetkin yok.": "You do not have permission to use this command.",
    "Beklenmeyen bir hata oluştu.": "An unexpected error occurred.",
    "İptal edildi.": "Cancelled.",
    "Kaydedildi.": "Saved.",
    "Açık": "Enabled",
    "Kapalı": "Disabled",
}


def aktif_dil() -> str:
    """Etkin dili döner ('tr' veya 'en')."""
    dil = _aktif.get()
    return dil if dil in DILLER else PROFIL_DILI


def tr_mi() -> bool:
    return aktif_dil() == "tr"


def en_mi() -> bool:
    return aktif_dil() == "en"


def dil_zorla(dil: str) -> str:
    """Testler ve önizleme için etkin dili doğrudan ayarlar."""
    hedef = dil.lower() if isinstance(dil, str) and dil.lower() in DILLER else PROFIL_DILI
    _aktif.set(hedef)
    return hedef


def dil_ayarla(_nesne: Any = None) -> str:
    """Profil dilini etkin bağlama uygular (katı profil izolasyonu)."""
    _aktif.set(PROFIL_DILI)
    return PROFIL_DILI


def dilli_gorev(coro: Any, guild: Any = None, name: str | None = None) -> asyncio.Task[Any]:
    """Profil dilini koruyan asyncio görevi oluşturur."""
    baglam = contextvars.copy_context()
    baglam.run(dil_ayarla, guild)
    return asyncio.create_task(coro, name=name, context=baglam)


def metin(tr: str, en: str, **degerler: Any) -> str:
    """Etkin dile göre TR veya EN metnini seçer ve yer tutucuları doldurur."""
    secilen = en if en_mi() else tr
    return secilen.format(**degerler) if degerler else secilen


sec = metin


def komut_adi(tr: str, en: str) -> str:
    """Slash komut veya alt komut adını aktif profile göre seçer."""
    return en if MEMBER_PROFILI else tr


def secenek_adi(tr: str, en: str) -> str:
    """Slash parametre adını aktif profile göre seçer."""
    return en if MEMBER_PROFILI else tr


def aciklama(tr: str, en: str) -> str:
    """Slash komut/parametre açıklamasını aktif profile göre seçer (max 100 karakter)."""
    deger = en if MEMBER_PROFILI else tr
    return deger[:100]


def _t(metin_tr: str, **degerler: Any) -> str:
    """Geriye dönük çeviri yardımcısı."""
    secilen = CEVIRI_EN.get(metin_tr, metin_tr) if en_mi() else metin_tr
    return secilen.format(**degerler) if degerler else secilen


def ceviri(metin_tr: str, dil: str) -> str:
    """Belirli bir dile çeviri döner."""
    return CEVIRI_EN.get(metin_tr, metin_tr) if dil == "en" else metin_tr


class DilAgaci(app_commands.CommandTree):
    """Slash komutları çalışmadan önce profil dilini etkinleştirir."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        dil_ayarla(interaction)
        return True


class DilCevirmeni(app_commands.Translator):
    """Opsiyonel Discord app_commands çevirmeni (profil izolasyonunu korur)."""

    async def translate(
        self,
        string: app_commands.locale_str,
        locale: discord.Locale,
        context: app_commands.TranslationContextTypes,
    ) -> str | None:
        if not MEMBER_PROFILI:
            return None
        return CEVIRI_EN.get(string.message)


_KURULDU = False


def kancalari_kur() -> None:
    """View, Modal ve olay görevlerinin profil dilini korumasını sağlar (bir kez çalışır)."""
    global _KURULDU
    if _KURULDU:
        return
    _KURULDU = True

    from discord.ui import modal as _modal
    from discord.ui import view as _view

    eski_view = _view.View._scheduled_task

    async def view_gorevi(self: Any, item: Any, interaction: Any) -> Any:
        dil_ayarla(interaction)
        return await eski_view(self, item, interaction)

    _view.View._scheduled_task = view_gorevi  # type: ignore[method-assign]

    eski_modal = _modal.Modal._scheduled_task

    async def modal_gorevi(self: Any, interaction: Any, *args: Any, **kwargs: Any) -> Any:
        dil_ayarla(interaction)
        return await eski_modal(self, interaction, *args, **kwargs)

    _modal.Modal._scheduled_task = modal_gorevi  # type: ignore[method-assign]

    eski_dinamik = _view.ViewStore.schedule_dynamic_item_call

    async def dinamik_gorev(
        self: Any, component_type: Any, factory: Any, interaction: Any, *args: Any, **kwargs: Any
    ) -> Any:
        dil_ayarla(interaction)
        return await eski_dinamik(self, component_type, factory, interaction, *args, **kwargs)

    _view.ViewStore.schedule_dynamic_item_call = dinamik_gorev  # type: ignore[method-assign]

    eski_olay = discord.Client._run_event

    async def olay(self: Any, coro: Any, event_name: str, *args: Any, **kwargs: Any) -> Any:
        dil_ayarla()
        return await eski_olay(self, coro, event_name, *args, **kwargs)

    discord.Client._run_event = olay  # type: ignore[method-assign]
