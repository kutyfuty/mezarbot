"""
Groq (ücretsiz katman) ortak yardımcıları — Sohbet Asistanı modülü kullanır.
- Tek paylaşılan istemci (GROQ_API_KEY boşsa None -> özellik kapalı, çökme yok).
- Model yedekleme: Groq bir modeli kaldırırsa (404) ya da boş cevap verirse sıradaki model denenir.
- Senkron: çağıran taraf thread'de çalıştırır (asyncio.to_thread).
"""
from __future__ import annotations

import logging
import os
import re

from groq import Groq

from utils.guvenlik import hassas_metin_maskele

logger = logging.getLogger("MezarBot.Groq")

AI_MODELLERI = (
    ("openai/gpt-oss-120b", {"reasoning_effort": "low"}),
    ("qwen/qwen3.8-27b", {"reasoning_format": "hidden"}),
    ("openai/gpt-oss-20b", {"reasoning_effort": "low"}),
)
HIZLI_MODELLER = (AI_MODELLERI[2], AI_MODELLERI[1], AI_MODELLERI[0])

_DUSUNME = re.compile(r"<think>.*?</think>", re.DOTALL)
_istemci: Groq | None = None


def groq_istemci() -> Groq | None:
    """Paylaşılan Groq istemcisi; GROQ_API_KEY yoksa ya da başlatılamazsa None."""
    global _istemci
    if _istemci is None:
        anahtar = (os.getenv("GROQ_API_KEY") or "").strip()
        if not anahtar:
            return None
        try:
            _istemci = Groq(api_key=anahtar)
        except Exception as e:  # noqa: BLE001
            logger.error("Groq başlatma hatası: %s", hassas_metin_maskele(e))
            return None
    return _istemci


def groq_tamamla(client, mesajlar, temperature, max_tokens, modeller=AI_MODELLERI):
    """Modelleri sırayla dener; ilk dolu cevabı döner. Hepsi başarısızsa None."""
    if client is None:
        return None
    son_hata = None
    for model, ek in modeller:
        try:
            yanit = client.chat.completions.create(
                messages=mesajlar,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                **ek,
            )
            metin = (yanit.choices[0].message.content or "") if yanit.choices else ""
            metin = _DUSUNME.sub("", metin).strip()
            if metin:
                return metin
            son_hata = f"{model}: boş cevap"
        except Exception as e:  # noqa: BLE001
            son_hata = f"{model}: {hassas_metin_maskele(e)}"
            logger.warning("Sohbet modeli başarısız, sıradaki deneniyor — %s", son_hata[:200])
    logger.error("Sohbet Asistanı: tüm modeller başarısız — %s", hassas_metin_maskele(son_hata)[:300])
    return None
