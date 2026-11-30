"""İstanbulzemin AI — Sistem Saati ve Zaman Dilimi Servisi (011).

Özellikler:
- Gerçek zamanlı sistem saatini varsayılan `Europe/Istanbul` (UTC+03:00) veya
  istenen saat diliminde döndürür (`ZoneInfo` yoksa bilinen dilimler için güvenli sabit sapma yedeği kullanır).
- Testlerde kullanıcıya yeni ayar eklemeden sabit, ilerletilebilir veya gün/yıl sınırı
  üreten `clock_provider` çağrılabilirini destekler.
- Anlık tarih/saat ile "belgenin tarihi" ayrımının korunması için yalın zaman verisi üretir.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
import re
from typing import Any, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_TIMEZONE = "Europe/Istanbul"

_TURKISH_MONTHS = (
    "",
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
)

_TURKISH_WEEKDAYS = (
    "Pazartesi",
    "Salı",
    "Çarşamba",
    "Perşembe",
    "Cuma",
    "Cumartesi",
    "Pazar",
)

_FIXED_TZ_FALLBACKS: dict[str, tuple[str, int]] = {
    "europe/istanbul": ("Europe/Istanbul", 180),
    "asia/istanbul": ("Europe/Istanbul", 180),
    "turkey": ("Europe/Istanbul", 180),
    "istanbul": ("Europe/Istanbul", 180),
    "trt": ("Europe/Istanbul", 180),
    "utc": ("UTC", 0),
    "etc/utc": ("UTC", 0),
    "gmt": ("GMT", 0),
    "europe/london": ("Europe/London", 0),
    "europe/berlin": ("Europe/Berlin", 60),
    "europe/paris": ("Europe/Paris", 60),
    "america/new_york": ("America/New_York", -300),
    "asia/tokyo": ("Asia/Tokyo", 540),
}

_CITY_TO_IANA: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:istanbul|ankara|izmir|turkiye|tr)\b", re.IGNORECASE), "Europe/Istanbul"),
    (re.compile(r"\b(?:utc|gmt|zulu)\b", re.IGNORECASE), "UTC"),
    (re.compile(r"\b(?:londra|london)\b", re.IGNORECASE), "Europe/London"),
    (re.compile(r"\b(?:berlin|almanya|germany|cet)\b", re.IGNORECASE), "Europe/Berlin"),
    (re.compile(r"\b(?:paris|fransa|france)\b", re.IGNORECASE), "Europe/Paris"),
    (re.compile(r"\b(?:new[\s_]?york|est|edt)\b", re.IGNORECASE), "America/New_York"),
    (re.compile(r"\b(?:tokyo|japonya|japan|jst)\b", re.IGNORECASE), "Asia/Tokyo"),
)


def _format_offset(minutes: int) -> str:
    sign = "+" if minutes >= 0 else "-"
    abs_m = abs(int(minutes))
    hh, mm = divmod(abs_m, 60)
    return f"UTC{sign}{hh:02d}:{mm:02d}"


def resolve_timezone(timezone_name: Optional[str] = None) -> tuple[str, tzinfo]:
    """Verilen zaman dilimini çözümler; sistemde tzdata yoksa güvenli yedek uygular."""
    raw = str(timezone_name or "").strip() or DEFAULT_TIMEZONE
    low = raw.lower()

    # UTC+N / UTC-N / GMT+N:MM desteği
    m_off = re.fullmatch(r"(?:utc|gmt)\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?", low)
    if m_off:
        sign = 1 if m_off.group(1) == "+" else -1
        hh = int(m_off.group(2))
        mm = int(m_off.group(3) or 0)
        if hh <= 14 and mm < 60:
            total_min = sign * (hh * 60 + mm)
            label = _format_offset(total_min)
            return label, timezone(timedelta(minutes=total_min), name=label)

    canonical_name = raw
    if low in _FIXED_TZ_FALLBACKS:
        canonical_name = _FIXED_TZ_FALLBACKS[low][0]

    try:
        zi = ZoneInfo(canonical_name)
        return canonical_name, zi
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        pass

    fb = _FIXED_TZ_FALLBACKS.get(low) or _FIXED_TZ_FALLBACKS.get(canonical_name.lower())
    if fb is not None:
        canon, offset_min = fb
        return canon, timezone(timedelta(minutes=offset_min), name=canon)

    return DEFAULT_TIMEZONE, timezone(timedelta(hours=3), name=DEFAULT_TIMEZONE)


def infer_requested_timezone(norm_query: str) -> str:
    """Sorguda açık bir saat dilimi veya şehir varsa çıkarır; yoksa `Europe/Istanbul` döner."""
    raw = str(norm_query or "").strip()
    if not raw:
        return DEFAULT_TIMEZONE
    m_iana = re.search(r"\b([A-Za-z]+/[A-Za-z_]+)\b", raw)
    if m_iana:
        return m_iana.group(1)
    m_off = re.search(r"\b((?:utc|gmt)\s*[+-]\s*\d{1,2}(?::?\d{2})?)\b", raw, flags=re.IGNORECASE)
    if m_off:
        return re.sub(r"\s+", "", m_off.group(1).upper())
    for pat, iana in _CITY_TO_IANA:
        if pat.search(raw):
            return iana
    return DEFAULT_TIMEZONE


def get_current_time_info(
    timezone_name: Optional[str] = None,
    *,
    clock_provider: Optional[Callable[[], datetime]] = None,
) -> dict[str, Any]:
    """Sistem saatinden anlık zaman/tarih bilgilerini üretir."""
    canon_tz, tz_obj = resolve_timezone(timezone_name)
    raw_now = clock_provider() if clock_provider is not None else datetime.now(timezone.utc)
    if raw_now.tzinfo is None:
        raw_now = raw_now.replace(tzinfo=timezone.utc)
    local_dt = raw_now.astimezone(tz_obj)

    off = local_dt.utcoffset() or timedelta(0)
    off_min = int(off.total_seconds() // 60)
    month_name = _TURKISH_MONTHS[local_dt.month]
    weekday_name = _TURKISH_WEEKDAYS[local_dt.weekday()]

    return {
        "timezone": canon_tz,
        "utc_offset": _format_offset(off_min),
        "iso": local_dt.isoformat(timespec="seconds"),
        "time_hh_mm": local_dt.strftime("%H:%M"),
        "time_hh_mm_ss": local_dt.strftime("%H:%M:%S"),
        "date_dd_mm_yyyy": local_dt.strftime("%d.%m.%Y"),
        "date_iso": local_dt.strftime("%Y-%m-%d"),
        "date_tr": f"{local_dt.day} {month_name} {local_dt.year}",
        "weekday_tr": weekday_name,
        "unix_ts": round(local_dt.timestamp(), 3),
    }
