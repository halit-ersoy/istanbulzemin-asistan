"""Typed, cached exchange-rate and spot-metal quotes from fixed endpoints."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
import json
import os
import re
import threading
import time
from xml.etree import ElementTree

import httpx

from models.catalog_model import normalize_turkish


TCMB = "https://www.tcmb.gov.tr/kurlar/today.xml"
FRANKFURTER = "https://api.frankfurter.dev/v2/rates"
METALS = "https://api.metals.dev/v1/latest"
CURRENCIES = {
    "usd": "USD", "dolar": "USD", "eur": "EUR", "euro": "EUR", "avro": "EUR",
    "gbp": "GBP", "sterlin": "GBP", "chf": "CHF", "jpy": "JPY",
    "tl": "TRY", "try": "TRY", "cad": "CAD", "aud": "AUD", "sar": "SAR", "aed": "AED",
}
METAL_NAMES = {"altin": "gold", "gumus": "silver", "platin": "platinum", "paladyum": "palladium"}


@dataclass(frozen=True)
class MarketQuote:
    base: str
    currency: str
    value: Decimal
    timestamp: str
    provider: str
    link: str
    kind: str
    unit: str = ""
    sell: Decimal | None = None

    def answer(self) -> str:
        def formatted(number):
            return format(number.quantize(Decimal("0.0001")), ",.4f").replace(",", "_").replace(".", ",").replace("_", ".")

        label = f"1 {self.unit} {self.base}" if self.unit else f"1 {self.base}"
        price = f"{label} = **{formatted(self.value)} {self.currency}**"
        if self.sell is not None:
            price += f" (alış), **{formatted(self.sell)} {self.currency}** (satış)"
        return f"{price}\n\n{self.kind}. Veri zamanı: {self.timestamp}. [{self.provider}]({self.link})"


def parse_market_question(question):
    """Only short, direct quote questions bypass normal planning."""
    norm = normalize_turkish(question.lower()).strip(" ?.!\n")
    if len(norm) > 90 or re.search(r"\b(?:cevir|hesapla|dosya|rapor|arsiv|karsilastir|grafik|dun|tarih|canli|tahmin)\w*\b", norm):
        return None
    metal = re.search(r"\b(altin|gumus|platin|paladyum)(?:in|un)?\b", norm)
    if metal:
        remainder = norm[:metal.start()] + norm[metal.end():]
        if re.fullmatch(r"[ /-]*(?:(?:gram|ons|spot|anlik|guncel|bugun|bugunku|fiyat\w*|kac|ne|nedir|kadar|tl|try|usd|dolar)[ /-]*)*", remainder):
            return {"metal": METAL_NAMES[metal[1]], "base": metal[1],
                    "currency": "USD" if re.search(r"\b(?:ons|usd|dolar)\b", norm) else "TRY",
                    "unit": "toz" if "ons" in norm else "g"}
        return None
    tokens = re.findall(r"[a-z]+", norm)
    codes = [CURRENCIES[token] for token in tokens if token in CURRENCIES]
    if not codes or len(codes) > 2 or any(
        token not in CURRENCIES and token not in {"guncel", "bugun", "bugunku", "kur", "kuru", "kac", "ne", "nedir", "kadar", "tcmb", "alis", "satis", "fiyati"}
        for token in tokens
    ) or re.search(r"[^a-z\s/-]", norm):
        return None
    base, currency = codes[0], codes[1] if len(codes) == 2 else "TRY"
    return {"base": base, "currency": currency} if base != currency else None


class MarketDataService:
    def __init__(self):
        self._locks = {url: threading.Lock() for url in (TCMB, FRANKFURTER, METALS)}
        self._fetch_bucket = lru_cache(maxsize=128)(self._fetch)

    @staticmethod
    def _fetch(url, params, _bucket):
        try:
            response = httpx.get(url, params=dict(params), timeout=6.0, follow_redirects=False)
            response.raise_for_status()
            return response.content
        except httpx.HTTPError:
            # Upstream exceptions may contain the credential in a query string.
            raise ValueError("Piyasa veri sağlayıcısı şu anda yanıt vermiyor.") from None

    def _raw(self, url, seconds, **params):
        with self._locks[url]:
            return self._fetch_bucket(url, tuple(sorted(params.items())), int(time.monotonic() // seconds))

    @staticmethod
    def _positive(value):
        try:
            number = Decimal(str(value))
            if number.is_finite() and number > 0:
                return number
        except InvalidOperation:
            pass
        raise ValueError("Veri sağlayıcısı geçerli bir pozitif fiyat vermedi.")

    def currency(self, base, currency="TRY"):
        base, currency = base.upper(), currency.upper()
        if not all(re.fullmatch(r"[A-Z]{3}", code) for code in (base, currency)) or base == currency:
            raise ValueError("İki farklı üç harfli para birimi kodu belirtin.")
        if currency == "TRY":
            root = ElementTree.fromstring(self._raw(TCMB, 300))
            item = next((item for item in root.findall("Currency") if item.get("CurrencyCode") == base), None)
            if item is None:
                raise ValueError(f"TCMB gösterge tablosunda {base} bulunamadı.")
            timestamp = root.get("Tarih")
            if not timestamp:
                raise ValueError("TCMB veri tarihi doğrulanamadı.")
            unit = self._positive(item.findtext("Unit"))
            return MarketQuote(base, currency, self._positive(item.findtext("ForexBuying")) / unit,
                               timestamp, "TCMB", TCMB, "TCMB gösterge döviz kuru", sell=self._positive(item.findtext("ForexSelling")) / unit)
        rates = json.loads(self._raw(FRANKFURTER, 900, base=base, quotes=currency))
        item = next((entry for entry in rates if entry.get("base") == base and entry.get("quote") == currency), None)
        if not item:
            raise ValueError("Bu para birimi çifti için referans kur bulunamadı.")
        observed = date.fromisoformat(item["date"]).isoformat()
        return MarketQuote(base, currency, self._positive(item.get("rate")), observed,
                           "Frankfurter", "https://frankfurter.dev/", "Günlük referans kur")

    def quote(self, criteria):
        if not criteria.get("metal"):
            return self.currency(str(criteria.get("base") or ""), str(criteria.get("currency") or "TRY"))
        metal = criteria["metal"]
        currency = str(criteria.get("currency") or "TRY").upper()
        unit = criteria.get("unit") or "g"
        if metal not in METAL_NAMES.values() or not re.fullmatch(r"[A-Z]{3}", currency) or unit not in {"g", "toz"}:
            raise ValueError("Metal, para birimi veya ölçü birimi desteklenmiyor.")
        key = os.getenv("ISTANBULZEMIN_METALS_DEV_API_KEY", "").strip()
        if not key:
            raise ValueError("Metals.Dev anahtarı yapılandırılmadığı için spot metal fiyatı alınamadı.")
        data = json.loads(self._raw(METALS, 60, api_key=key, currency=currency, unit=unit))
        if data.get("status") != "success" or data.get("currency") != currency or data.get("unit") != unit or not data.get("timestamp"):
            raise ValueError("Metals.Dev yanıtının para birimi, birimi veya veri zamanı doğrulanamadı.")
        label = {"gold": "altın", "silver": "gümüş", "platinum": "platin", "palladium": "paladyum"}[metal]
        return MarketQuote(label, currency, self._positive(data.get("metals", {}).get(metal)), data["timestamp"],
                           "Metals.Dev", "https://metals.dev/docs", "Spot metal fiyatı", "gram" if unit == "g" else "troy ons")
