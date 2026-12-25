"""Deterministik mali, bordro gelir/damga vergisi ve banka erken ödeme/iskonto hesaplayıcısı."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
import re
import unicodedata
from typing import Any, Optional, Sequence

_CENT = Decimal("0.01")
_TR_FOLD_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")

# GVK m. 103 ücret gelirleri artan oranlı tarife varsayımları (kaynakla teyit edilmelidir).
DEFAULT_INCOME_TAX_BRACKETS: dict[int, tuple[tuple[Optional[Decimal], Decimal], ...]] = {
    2026: (
        (Decimal("190000"), Decimal("0.15")),
        (Decimal("400000"), Decimal("0.20")),
        (Decimal("1500000"), Decimal("0.27")),
        (Decimal("5300000"), Decimal("0.35")),
        (None, Decimal("0.40")),
    ),
    2025: (
        (Decimal("158000"), Decimal("0.15")),
        (Decimal("330000"), Decimal("0.20")),
        (Decimal("1200000"), Decimal("0.27")),
        (Decimal("4300000"), Decimal("0.35")),
        (None, Decimal("0.40")),
    ),
    2024: (
        (Decimal("110000"), Decimal("0.15")),
        (Decimal("230000"), Decimal("0.20")),
        (Decimal("870000"), Decimal("0.27")),
        (Decimal("3000000"), Decimal("0.35")),
        (None, Decimal("0.40")),
    ),
}


def _fold_tr(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    stripped = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return stripped.translate(_TR_FOLD_MAP).lower()


def quantize_tl(value: Decimal) -> Decimal:
    """Tutarı yarım yukarı yuvarlama ile 2 kuruş basamağına yuvarlar."""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def parse_decimal_tr(value: Any) -> Decimal:
    """Türkçe/uluslararası sayı, tutar ve yüzde metnini kesin Decimal değerine dönüştürür."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError("Mantıksal değer sayıya dönüştürülemez.")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        return Decimal(str(value))

    raw = str(value or "").strip()
    if not raw:
        raise ValueError("Boş sayısal değer ayrıştırılamadı.")

    is_percent = "%" in raw
    cleaned = re.sub(r"[^\d,.-]", "", raw)
    if not cleaned or cleaned in {"-", ".", ","}:
        raise ValueError(f"Geçersiz sayısal ifade: '{raw}'")

    if re.fullmatch(r"-?[1-9]\d{0,2}(?:\.\d{3})+", cleaned):
        cleaned = cleaned.replace(".", "")
    elif re.fullmatch(r"-?[1-9]\d{0,2}(?:,\d{3})+", cleaned):
        cleaned = cleaned.replace(",", "")
    elif "." in cleaned and "," in cleaned:
        dec_mark = "." if cleaned.rfind(".") > cleaned.rfind(",") else ","
        grp_mark = "," if dec_mark == "." else "."
        cleaned = cleaned.replace(grp_mark, "").replace(dec_mark, ".")
    else:
        cleaned = cleaned.replace(",", ".")

    try:
        dec = Decimal(cleaned)
    except InvalidOperation as exc:
        raise ValueError(f"Sayısal değer ayrıştırılamadı: '{raw}'") from exc

    if is_percent:
        return dec / Decimal("100")
    return dec


def format_decimal_tr(value: Decimal, places: int = 2) -> str:
    """Decimal değeri Türkçe binlik noktalı, ondalık virgüllü biçimde döndürür."""
    q = Decimal("1") if places <= 0 else Decimal("1." + ("0" * places))
    rounded = value.quantize(q, rounding=ROUND_HALF_UP)
    sign = "-" if rounded < 0 else ""
    abs_txt = format(abs(rounded), f".{places}f")
    if "." in abs_txt:
        int_part, frac_part = abs_txt.split(".", 1)
    else:
        int_part, frac_part = abs_txt, ""
    grouped = f"{int(int_part):,}".replace(",", ".")
    return f"{sign}{grouped},{frac_part}" if places > 0 else f"{sign}{grouped}"


def _parse_rate_decimal(value: Any) -> Decimal:
    raw = str(value or "").strip()
    if "%" in raw:
        return parse_decimal_tr(raw)
    dec = parse_decimal_tr(value)
    if dec > Decimal("1"):
        return dec / Decimal("100")
    return dec


def _parse_date_tr(value: Optional[str]) -> Optional[date]:
    raw = str(value or "").strip()
    if not raw:
        return None
    m_dmy = re.search(r"\b(\d{1,2})[./](\d{1,2})[./](\d{4})\b", raw)
    if m_dmy:
        d, m, y = int(m_dmy.group(1)), int(m_dmy.group(2)), int(m_dmy.group(3))
        try:
            return date(y, m, d)
        except ValueError:
            return None
    m_iso = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", raw)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        try:
            return date(y, m, d)
        except ValueError:
            return None
    return None


def _normalize_brackets(
    year: int,
    brackets: Optional[Sequence[Any]],
) -> tuple[tuple[tuple[Optional[Decimal], Decimal], ...], str]:
    if not brackets:
        if year in DEFAULT_INCOME_TAX_BRACKETS:
            return DEFAULT_INCOME_TAX_BRACKETS[year], "default_schedule"
        return DEFAULT_INCOME_TAX_BRACKETS[2026], "default_schedule"

    parsed: list[tuple[Optional[Decimal], Decimal]] = []
    for item in brackets:
        if isinstance(item, dict):
            raw_lim = item.get("limit") if "limit" in item else item.get("upper_limit")
            raw_rate = item.get("rate")
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            raw_lim, raw_rate = item[0], item[1]
        else:
            raise ValueError("Geçersiz vergi dilimi tanımı.")
        lim = parse_decimal_tr(raw_lim) if raw_lim is not None else None
        rate = _parse_rate_decimal(raw_rate)
        parsed.append((lim, rate))
    return tuple(parsed), "explicit"


def calculate_progressive_income_tax(
    tax_base: Any,
    *,
    cumulative_prev_base: Any = 0,
    year: int = 2026,
    brackets: Optional[Sequence[Any]] = None,
    gv_exemption: Any = None,
    reported_net_tax: Any = None,
    gross_wage: Any = None,
    dv_rate: Any = Decimal("0.00759"),
    dv_exemption: Any = None,
    reported_net_dv: Any = None,
    statutory_source_verified: bool = False,
) -> dict[str, Any]:
    """Artan oranlı gelir vergisi dilim hesabını, brüt vergiyi, asgari ücret istisnasını ve net vergiyi hesaplar."""
    period_base = parse_decimal_tr(tax_base)
    prev_cum = parse_decimal_tr(cumulative_prev_base or 0)
    if period_base < 0 or prev_cum < 0:
        raise ValueError("Vergi matrahı negatif olamaz.")

    bracket_table, brackets_source = _normalize_brackets(int(year), brackets)
    end_cum = prev_cum + period_base
    lower_bound = Decimal("0")

    bracket_lines: list[dict[str, Any]] = []
    calculations: list[dict[str, Any]] = []
    gross_tax_rounded_sum = Decimal("0.00")
    gross_tax_exact_sum = Decimal("0")

    for idx, (upper_limit, rate) in enumerate(bracket_table, start=1):
        band_start = max(prev_cum, lower_bound)
        band_end = end_cum if upper_limit is None else min(end_cum, upper_limit)
        slice_base = max(Decimal("0"), band_end - band_start)
        if slice_base > 0:
            exact_part = slice_base * rate
            rounded_part = quantize_tl(exact_part)
            gross_tax_exact_sum += exact_part
            gross_tax_rounded_sum += rounded_part
            pct_str = format_decimal_tr(rate * Decimal("100"), places=0 if (rate * 100) == int(rate * 100) else 2)
            base_str = format_decimal_tr(slice_base)
            tax_str = format_decimal_tr(rounded_part)
            expr = f"{base_str} × %{pct_str}"
            bracket_lines.append(
                {
                    "bracket_index": idx,
                    "upper_limit": str(upper_limit) if upper_limit is not None else None,
                    "rate": str(rate),
                    "rate_percent": pct_str,
                    "slice_base": str(quantize_tl(slice_base)),
                    "formatted_slice_base": base_str,
                    "tax_amount": str(rounded_part),
                    "formatted_tax_amount": tax_str,
                }
            )
            calculations.append(
                {
                    "operation": "BRACKET_TAX",
                    "expression": expr,
                    "operands": [base_str, f"%{pct_str}"],
                    "result": str(rounded_part),
                    "result_value": float(rounded_part),
                    "formatted_result": tax_str,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"{idx}. dilim: {expr} = {tax_str} TL",
                }
            )
        if upper_limit is not None:
            lower_bound = upper_limit
        if upper_limit is None or end_cum <= upper_limit:
            break

    gross_gv = quantize_tl(gross_tax_exact_sum)
    if len(bracket_lines) >= 2:
        sum_expr = " + ".join(b["formatted_tax_amount"] for b in bracket_lines)
        gross_str = format_decimal_tr(gross_gv)
        calculations.append(
            {
                "operation": "SUM",
                "expression": sum_expr,
                "operands": [b["formatted_tax_amount"] for b in bracket_lines],
                "result": str(gross_gv),
                "result_value": float(gross_gv),
                "formatted_result": gross_str,
                "unit": "TL",
                "verified": True,
                "is_exact_math": True,
                "summary": f"Brüt gelir vergisi: {sum_expr} = {gross_str} TL",
            }
        )

    rep_net_gv: Optional[Decimal] = None
    if reported_net_tax is not None:
        rep_net_gv = quantize_tl(parse_decimal_tr(reported_net_tax))

    if gv_exemption is not None:
        gv_ex_dec = quantize_tl(parse_decimal_tr(gv_exemption))
        net_gv = quantize_tl(gross_gv - gv_ex_dec)
        exemption_basis = "statutory_or_explicit" if statutory_source_verified else "explicit_unverified"
    elif rep_net_gv is not None:
        gv_ex_dec = quantize_tl(gross_gv - rep_net_gv)
        net_gv = rep_net_gv
        exemption_basis = "derived_table_difference"
    else:
        gv_ex_dec = Decimal("0.00")
        net_gv = gross_gv
        exemption_basis = "none"

    if gv_ex_dec != Decimal("0.00") or rep_net_gv is not None:
        gross_str = format_decimal_tr(gross_gv)
        ex_str = format_decimal_tr(gv_ex_dec)
        net_str = format_decimal_tr(net_gv)
        if rep_net_gv is not None and gv_exemption is None:
            calculations.append(
                {
                    "operation": "SUBTRACT",
                    "expression": f"{gross_str} - {net_str}",
                    "operands": [gross_str, net_str],
                    "result": str(gv_ex_dec),
                    "result_value": float(gv_ex_dec),
                    "formatted_result": ex_str,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"Tablo farkından türetilen GV istisnası: {gross_str} - {net_str} = {ex_str} TL",
                }
            )
        calculations.append(
            {
                "operation": "SUBTRACT",
                "expression": f"{gross_str} - {ex_str}",
                "operands": [gross_str, ex_str],
                "result": str(net_gv),
                "result_value": float(net_gv),
                "formatted_result": net_str,
                "unit": "TL",
                "verified": True,
                "is_exact_math": True,
                "summary": f"Net bordro gelir vergisi: {gross_str} - {ex_str} = {net_str} TL",
            }
        )

    dv_summary: Optional[dict[str, Any]] = None
    if gross_wage is not None or reported_net_dv is not None or dv_exemption is not None:
        dv_r = parse_decimal_tr(dv_rate)
        gross_w_dec = quantize_tl(parse_decimal_tr(gross_wage)) if gross_wage is not None else None
        gross_dv = quantize_tl(gross_w_dec * dv_r) if gross_w_dec is not None else None
        rep_dv_dec = quantize_tl(parse_decimal_tr(reported_net_dv)) if reported_net_dv is not None else None
        if dv_exemption is not None:
            dv_ex_dec = quantize_tl(parse_decimal_tr(dv_exemption))
            net_dv = quantize_tl(gross_dv - dv_ex_dec) if gross_dv is not None else rep_dv_dec
            dv_basis = "statutory_or_explicit" if statutory_source_verified else "explicit_unverified"
        elif gross_dv is not None and rep_dv_dec is not None:
            dv_ex_dec = quantize_tl(gross_dv - rep_dv_dec)
            net_dv = rep_dv_dec
            dv_basis = "derived_table_difference"
        else:
            dv_ex_dec = Decimal("0.00")
            net_dv = gross_dv if gross_dv is not None else rep_dv_dec
            dv_basis = "none"

        if gross_dv is not None and net_dv is not None:
            g_dv_s = format_decimal_tr(gross_dv)
            e_dv_s = format_decimal_tr(dv_ex_dec)
            n_dv_s = format_decimal_tr(net_dv)
            if dv_ex_dec != Decimal("0.00"):
                calculations.append(
                    {
                        "operation": "SUBTRACT",
                        "expression": f"{g_dv_s} - {e_dv_s}",
                        "operands": [g_dv_s, e_dv_s],
                        "result": str(net_dv),
                        "result_value": float(net_dv),
                        "formatted_result": n_dv_s,
                        "unit": "TL",
                        "verified": True,
                        "is_exact_math": True,
                        "summary": f"Net damga vergisi: {g_dv_s} - {e_dv_s} = {n_dv_s} TL",
                    }
                )
        dv_summary = {
            "gross_stamp_tax": str(gross_dv) if gross_dv is not None else None,
            "dv_exemption": str(dv_ex_dec),
            "net_stamp_tax": str(net_dv) if net_dv is not None else None,
            "formatted_gross_stamp_tax": format_decimal_tr(gross_dv) if gross_dv is not None else None,
            "formatted_dv_exemption": format_decimal_tr(dv_ex_dec),
            "formatted_net_stamp_tax": format_decimal_tr(net_dv) if net_dv is not None else None,
            "exemption_basis": dv_basis,
        }

    exemption_verified = bool(
        statutory_source_verified and exemption_basis == "statutory_or_explicit"
    )
    return {
        "mode": "income_tax",
        "year": int(year),
        "tax_base": str(quantize_tl(period_base)),
        "formatted_tax_base": format_decimal_tr(period_base),
        "cumulative_prev_base": str(quantize_tl(prev_cum)),
        "brackets": bracket_lines,
        "brackets_source": brackets_source,
        "gross_income_tax": str(gross_gv),
        "formatted_gross_income_tax": format_decimal_tr(gross_gv),
        "gv_exemption": str(gv_ex_dec),
        "formatted_gv_exemption": format_decimal_tr(gv_ex_dec),
        "net_income_tax": str(net_gv),
        "formatted_net_income_tax": format_decimal_tr(net_gv),
        "reported_net_tax": str(rep_net_gv) if rep_net_gv is not None else None,
        "net_tax_matches_reported": (rep_net_gv is None) or (abs(net_gv - rep_net_gv) <= _CENT),
        "exemption_basis": exemption_basis,
        "exemption_verified_by_statute": exemption_verified,
        "stamp_tax": dv_summary,
        "calculations": calculations,
    }


def calculate_discount_receipt(
    principal: Any,
    *,
    deduction_total: Any = None,
    net_paid: Any = None,
    annual_rate: Any = None,
    days: Optional[int] = None,
    issue_date: Optional[str] = None,
    maturity_date: Optional[str] = None,
    day_count_basis: int = 360,
    bsmv_rate: Any = Decimal("0.05"),
) -> dict[str, Any]:
    """Banka erken ödeme/iskonto dekontu (Anapara - Kesinti = Net Ödenen, Faiz + BSMV) hesabını doğrular."""
    principal_dec = quantize_tl(parse_decimal_tr(principal))
    if principal_dec <= 0:
        raise ValueError("İskonto edilen anapara tutarı pozitif olmalıdır.")

    ded_dec = quantize_tl(parse_decimal_tr(deduction_total)) if deduction_total is not None else None
    net_dec = quantize_tl(parse_decimal_tr(net_paid)) if net_paid is not None else None

    if ded_dec is None and net_dec is not None:
        ded_dec = quantize_tl(principal_dec - net_dec)
    elif net_dec is None and ded_dec is not None:
        net_dec = quantize_tl(principal_dec - ded_dec)

    calculations: list[dict[str, Any]] = []
    balance_matches = True
    if ded_dec is not None and net_dec is not None:
        expected_net = quantize_tl(principal_dec - ded_dec)
        balance_matches = abs(expected_net - net_dec) <= Decimal("0.02")
        p_s = format_decimal_tr(principal_dec)
        d_s = format_decimal_tr(ded_dec)
        n_s = format_decimal_tr(expected_net)
        calculations.append(
            {
                "operation": "SUBTRACT",
                "expression": f"{p_s} - {d_s}",
                "operands": [p_s, d_s],
                "result": str(expected_net),
                "result_value": float(expected_net),
                "formatted_result": n_s,
                "unit": "TL",
                "verified": True,
                "is_exact_math": True,
                "summary": f"Anapara - Kesinti = Net Ödenen: {p_s} - {d_s} = {n_s} TL",
            }
        )

    rate_dec = _parse_rate_decimal(annual_rate) if annual_rate is not None else None
    bsmv_dec = _parse_rate_decimal(bsmv_rate)
    basis_used = int(day_count_basis or 360)

    days_used: Optional[int] = int(days) if days is not None else None
    i_dt = _parse_date_tr(issue_date)
    m_dt = _parse_date_tr(maturity_date)
    if days_used is None and i_dt is not None and m_dt is not None and m_dt > i_dt:
        delta = (m_dt - i_dt).days
        if ded_dec is not None and rate_dec is not None:
            best_score: Optional[Decimal] = None
            best_pair = (delta, basis_used)
            for cand_days, cand_basis in ((delta, 360), (delta + 1, 360), (delta, 365), (delta + 1, 365)):
                cand_tot = quantize_tl(
                    principal_dec * rate_dec * Decimal(cand_days) / Decimal(cand_basis) * (Decimal("1") + bsmv_dec)
                )
                diff = abs(cand_tot - ded_dec)
                if best_score is None or diff < best_score:
                    best_score = diff
                    best_pair = (cand_days, cand_basis)
            days_used, basis_used = best_pair
        else:
            days_used = delta

    interest_dec: Optional[Decimal] = None
    bsmv_amt_dec: Optional[Decimal] = None
    formula_total_dec: Optional[Decimal] = None
    formula_matches: Optional[bool] = None

    if rate_dec is not None and days_used is not None and days_used > 0:
        raw_interest = principal_dec * rate_dec * Decimal(days_used) / Decimal(basis_used)
        interest_dec = quantize_tl(raw_interest)
        bsmv_amt_dec = quantize_tl(raw_interest * bsmv_dec)
        formula_total_dec = quantize_tl(raw_interest * (Decimal("1") + bsmv_dec))
        if ded_dec is not None:
            formula_matches = abs(formula_total_dec - ded_dec) <= Decimal("0.02")

        p_s = format_decimal_tr(principal_dec)
        r_pct = format_decimal_tr(rate_dec * Decimal("100"), places=0 if (rate_dec * 100) == int(rate_dec * 100) else 2)
        b_pct = format_decimal_tr(bsmv_dec * Decimal("100"), places=0 if (bsmv_dec * 100) == int(bsmv_dec * 100) else 2)
        int_s = format_decimal_tr(interest_dec)
        bsmv_s = format_decimal_tr(bsmv_amt_dec)
        tot_s = format_decimal_tr(formula_total_dec)
        rate_dec_s = format_decimal_tr(rate_dec)
        one_plus_bsmv_s = format_decimal_tr(Decimal("1") + bsmv_dec)
        calculations.extend(
            [
                {
                    "operation": "INTEREST",
                    "expression": f"{p_s} × %{r_pct} × {days_used} ÷ {basis_used}",
                    "operands": [p_s, f"%{r_pct}", rate_dec_s, str(days_used), str(basis_used)],
                    "result": str(interest_dec),
                    "result_value": float(interest_dec),
                    "formatted_result": int_s,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"İskonto faizi: {p_s} × %{r_pct} × {days_used}/{basis_used} = {int_s} TL",
                },
                {
                    "operation": "BSMV",
                    "expression": f"{int_s} × %{b_pct}",
                    "operands": [int_s, f"%{b_pct}"],
                    "result": str(bsmv_amt_dec),
                    "result_value": float(bsmv_amt_dec),
                    "formatted_result": bsmv_s,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"BSMV (%{b_pct}): {int_s} × %{b_pct} = {bsmv_s} TL",
                },
                {
                    "operation": "SUM",
                    "expression": f"{int_s} + {bsmv_s}",
                    "operands": [int_s, bsmv_s],
                    "result": str(formula_total_dec),
                    "result_value": float(formula_total_dec),
                    "formatted_result": tot_s,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"Faiz + BSMV toplam kesinti: {int_s} + {bsmv_s} = {tot_s} TL",
                },
                {
                    "operation": "DISCOUNT_TOTAL",
                    "expression": f"{p_s} × {rate_dec_s} × {days_used} ÷ {basis_used} × {one_plus_bsmv_s}",
                    "operands": [p_s, rate_dec_s, str(days_used), str(basis_used), one_plus_bsmv_s],
                    "result": str(formula_total_dec),
                    "result_value": float(formula_total_dec),
                    "formatted_result": tot_s,
                    "unit": "TL",
                    "verified": True,
                    "is_exact_math": True,
                    "summary": f"Toplam kesinti formülü: {p_s} × {rate_dec_s} × {days_used}/{basis_used} × {one_plus_bsmv_s} = {tot_s} TL",
                },
            ]
        )

    return {
        "mode": "discount_receipt",
        "principal": str(principal_dec),
        "formatted_principal": format_decimal_tr(principal_dec),
        "deduction_total": str(ded_dec) if ded_dec is not None else None,
        "formatted_deduction_total": format_decimal_tr(ded_dec) if ded_dec is not None else None,
        "net_paid": str(net_dec) if net_dec is not None else None,
        "formatted_net_paid": format_decimal_tr(net_dec) if net_dec is not None else None,
        "balance_matches": balance_matches,
        "annual_rate": str(rate_dec) if rate_dec is not None else None,
        "days_used": days_used,
        "day_count_basis": basis_used,
        "bsmv_rate": str(bsmv_dec),
        "interest_amount": str(interest_dec) if interest_dec is not None else None,
        "formatted_interest_amount": format_decimal_tr(interest_dec) if interest_dec is not None else None,
        "bsmv_amount": str(bsmv_amt_dec) if bsmv_amt_dec is not None else None,
        "formatted_bsmv_amount": format_decimal_tr(bsmv_amt_dec) if bsmv_amt_dec is not None else None,
        "formula_deduction_total": str(formula_total_dec) if formula_total_dec is not None else None,
        "formatted_formula_deduction_total": format_decimal_tr(formula_total_dec) if formula_total_dec is not None else None,
        "formula_matches": formula_matches,
        "principal_role": "iskonto_edilen_anapara_payi",
        "deduction_role": "faiz_ve_bsmv_kesintisi",
        "contains_stopaj": False,
        "calculations": calculations,
    }


def _extract_receipt_fields_from_text(text: str) -> Optional[dict[str, Any]]:
    folded = re.sub(r"\s+", " ", _fold_tr(text))
    if "iskonto edilen" not in folded or "net odenen" not in folded:
        return None
    if not ("vergi dahil kesinti" in folded or "kesinti tutari" in folded):
        return None
    if "stopaj" in folded or "tevkifat" in folded:
        return None

    num_pat = r"(?:(?:tl|try|₺)\s*)?(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:,\d{1,2})?)"
    m_prin = re.search(rf"iskonto\s+edilen\s+tutar(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", folded)
    m_ded = re.search(rf"(?:vergi\s+dahil\s+kesinti\s+tutari|kesinti\s+tutari)(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", folded)
    m_net = re.search(rf"net\s+odenen\s+tutar(?:\s*\([^)]*\))?\s*[:|]?\s*{num_pat}", folded)
    if not (m_prin and m_ded and m_net):
        return None

    m_rate = re.search(r"faiz\s+orani\s*(?:\(\s*%\s*\))?\s*[:|]?\s*%?\s*(\d+(?:[.,]\d+)?)\s*%?", folded)
    m_issue = re.search(r"(?:duzenlenme|islem|dekont)\s+tarihi\s*[:|]?\s*(\d{1,2}[./]\d{1,2}[./]\d{4})", folded)
    m_mat = re.search(r"vade\s+tarihi\s*[:|]?\s*(\d{1,2}[./]\d{1,2}[./]\d{4})", folded)

    return {
        "principal": m_prin.group(1),
        "deduction_total": m_ded.group(1),
        "net_paid": m_net.group(1),
        "annual_rate": f"%{m_rate.group(1)}" if m_rate else None,
        "issue_date": m_issue.group(1) if m_issue else None,
        "maturity_date": m_mat.group(1) if m_mat else None,
    }


_TR_MONTH_NUMS: tuple[tuple[str, str], ...] = (
    ("ocak", "01"),
    ("subat", "02"),
    ("mart", "03"),
    ("nisan", "04"),
    ("mayis", "05"),
    ("haziran", "06"),
    ("temmuz", "07"),
    ("agustos", "08"),
    ("eylul", "09"),
    ("ekim", "10"),
    ("kasim", "11"),
    ("aralik", "12"),
)


def _classify_payroll_column(val_f: str) -> Optional[str]:
    if not val_f:
        return None
    if "donem" in val_f or val_f == "ay" or "tarih" in val_f or "yil/ay" in val_f or "yil / ay" in val_f:
        return "period"
    if "kumulatif" in val_f and "matrah" in val_f and "sgk" not in val_f and "damga" not in val_f:
        return "cumulative_base"
    if "sgk" in val_f:
        return None
    if (
        "gv matrah" in val_f
        or "gelir vergisi matrah" in val_f
        or ("matrah" in val_f and "damga" not in val_f and "kumulatif" not in val_f)
    ):
        return "tax_base"
    if "brut" in val_f and ("ucret" in val_f or "maas" in val_f or "toplam" in val_f):
        return "gross_wage"
    if "gelir vergi" in val_f and "matrah" not in val_f and "istisna" not in val_f and "kumulatif" not in val_f:
        return "income_tax"
    if "damga vergi" in val_f and "matrah" not in val_f and "istisna" not in val_f and "kumulatif" not in val_f:
        return "stamp_tax"
    return None


def _score_payroll_candidate(
    period_str: str,
    tax_dec: Decimal,
    base_dec: Decimal,
    question: str,
    q_fold: str,
) -> int:
    p_fold = _fold_tr(period_str)
    score = 0
    if p_fold and p_fold in q_fold:
        score += 12
    if format_decimal_tr(tax_dec) in question or format_decimal_tr(base_dec) in question:
        score += 10
    asked_month_match = False
    for m_name, m_num in _TR_MONTH_NUMS:
        if re.search(rf"\b{m_name}\b", q_fold) or re.search(rf"(?:^|\D)(?:202[4-9])?[/.-]{m_num}(?:\D|$)", q_fold):
            if re.search(rf"(?:^|\D){m_num}(?:\D|$)", p_fold):
                score += 10
                asked_month_match = True
    if not asked_month_match:
        if "2026/01" in p_fold:
            score += 5
        elif "2026" in p_fold:
            score += 2
    elif "2026" in p_fold:
        score += 3 if "2026" in q_fold else 2
    return score


def _extract_payroll_fields_from_xlsx(
    xlsx_path: Path,
    question: str,
) -> Optional[dict[str, Any]]:
    try:
        import openpyxl  # type: ignore
    except Exception:
        return None
    if not xlsx_path.is_file():
        return None

    q_fold = _fold_tr(question)
    wb = None
    try:
        wb = openpyxl.load_workbook(str(xlsx_path), data_only=True, read_only=True)
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=False))
            if len(rows) < 2:
                continue
            header_idx: Optional[int] = None
            col_roles: dict[int, str] = {}
            for r_idx, row in enumerate(rows[:40]):
                cand_roles: dict[int, str] = {}
                for c_idx, cell in enumerate(row):
                    val_f = re.sub(r"\s+", " ", _fold_tr(str(cell.value or "").strip()))
                    role = _classify_payroll_column(val_f)
                    if role is not None:
                        if role == "gross_wage":
                            cand_roles.setdefault(c_idx, role)
                        else:
                            cand_roles[c_idx] = role
                if "tax_base" in cand_roles.values() and "income_tax" in cand_roles.values():
                    header_idx = r_idx
                    col_roles = cand_roles
                    break
            if header_idx is None:
                continue

            role_to_col = {role: idx for idx, role in col_roles.items()}
            candidates: list[tuple[int, dict[str, Any]]] = []
            for r_idx in range(header_idx + 1, len(rows)):
                row = rows[r_idx]
                base_cell = row[role_to_col["tax_base"]] if role_to_col["tax_base"] < len(row) else None
                tax_cell = row[role_to_col["income_tax"]] if role_to_col["income_tax"] < len(row) else None
                if base_cell is None or tax_cell is None:
                    continue
                try:
                    base_dec = parse_decimal_tr(base_cell.value)
                    tax_dec = parse_decimal_tr(tax_cell.value)
                except Exception:
                    continue
                if base_dec <= Decimal("0") or tax_dec <= Decimal("0") or tax_dec >= base_dec:
                    continue

                period_str = ""
                if "period" in role_to_col and role_to_col["period"] < len(row):
                    period_str = str(row[role_to_col["period"]].value or "").strip()
                if "toplam" in _fold_tr(period_str):
                    continue

                cum_prev_val = Decimal("0")
                if "cumulative_base" in role_to_col and role_to_col["cumulative_base"] < len(row):
                    try:
                        cum_end_dec = parse_decimal_tr(row[role_to_col["cumulative_base"]].value)
                        if cum_end_dec >= base_dec:
                            cum_prev_val = quantize_tl(cum_end_dec - base_dec)
                    except Exception:
                        cum_prev_val = Decimal("0")

                gw_val = None
                if "gross_wage" in role_to_col and role_to_col["gross_wage"] < len(row):
                    try:
                        gw_val = parse_decimal_tr(row[role_to_col["gross_wage"]].value)
                    except Exception:
                        gw_val = None
                dv_val = None
                dv_coord = None
                if "stamp_tax" in role_to_col and role_to_col["stamp_tax"] < len(row):
                    dv_c = row[role_to_col["stamp_tax"]]
                    try:
                        dv_val = parse_decimal_tr(dv_c.value)
                        dv_coord = getattr(dv_c, "coordinate", None)
                    except Exception:
                        dv_val = None

                score = _score_payroll_candidate(period_str, tax_dec, base_dec, question, q_fold)
                year_m = re.search(r"(202[4-9])", period_str) or re.search(r"(202[4-9])", q_fold)
                yr = int(year_m.group(1)) if year_m else 2026

                candidates.append(
                    (
                        score,
                        {
                            "tax_base": base_dec,
                            "cumulative_prev_base": cum_prev_val,
                            "reported_net_tax": tax_dec,
                            "gross_wage": gw_val,
                            "reported_net_dv": dv_val,
                            "year": yr,
                            "period": period_str,
                            "sheet_name": sheet_name,
                            "cell_address": getattr(tax_cell, "coordinate", None) or f"R{r_idx + 1}",
                            "dv_cell_address": dv_coord,
                            "source_value": str(quantize_tl(tax_dec)),
                        },
                    )
                )
            if candidates:
                candidates.sort(key=lambda item: item[0], reverse=True)
                return candidates[0][1]
    except Exception:
        return None
    finally:
        if wb is not None:
            try:
                wb.close()
            except Exception:
                pass
    return None


def _extract_payroll_fields_from_text(text: str, question: str) -> Optional[dict[str, Any]]:
    q_fold = _fold_tr(question)
    lines = str(text or "").splitlines()
    tax_col: Optional[int] = None
    base_col: Optional[int] = None
    cum_col: Optional[int] = None
    period_col: Optional[int] = None
    dv_col: Optional[int] = None
    sheet_name = "Sayfa1"
    candidates: list[tuple[int, dict[str, Any]]] = []

    for ln in lines:
        m_sh = re.search(r"\[(?:Çalışma Sayfası|Calisma Sayfasi)\s*:\s*([^\]\n]+)\]", ln, flags=re.IGNORECASE)
        if m_sh:
            sheet_name = m_sh.group(1).strip()
        if "sütunlar:" in ln.lower() or "sutunlar:" in _fold_tr(ln):
            hdr_part = ln.split(":", 1)[-1] if "sutunlar:" in _fold_tr(ln) else ln
            cols = [c.strip() for c in hdr_part.split(",")]
            for idx, col in enumerate(cols):
                role = _classify_payroll_column(re.sub(r"\s+", " ", _fold_tr(col)))
                if role == "period":
                    period_col = idx
                elif role == "cumulative_base":
                    cum_col = idx
                elif role == "tax_base":
                    base_col = idx
                elif role == "income_tax":
                    tax_col = idx
                elif role == "stamp_tax":
                    dv_col = idx
            continue

        if "|" in ln and base_col is not None and tax_col is not None:
            parts = [p.strip() for p in ln.split("|")]
            if max(base_col, tax_col) < len(parts):
                p_str = parts[period_col] if (period_col is not None and period_col < len(parts)) else ""
                if "toplam" in _fold_tr(p_str):
                    continue
                try:
                    b_dec = parse_decimal_tr(parts[base_col])
                    t_dec = parse_decimal_tr(parts[tax_col])
                except Exception:
                    continue
                if b_dec > t_dec > 0:
                    cum_prev_val = Decimal("0")
                    if cum_col is not None and cum_col < len(parts):
                        try:
                            cum_end_dec = parse_decimal_tr(parts[cum_col])
                            if cum_end_dec >= b_dec:
                                cum_prev_val = quantize_tl(cum_end_dec - b_dec)
                        except Exception:
                            cum_prev_val = Decimal("0")
                    yr_m = re.search(r"(202[4-9])", p_str) or re.search(r"(202[4-9])", q_fold)
                    dv_dec = None
                    if dv_col is not None and dv_col < len(parts):
                        try:
                            dv_dec = parse_decimal_tr(parts[dv_col])
                        except Exception:
                            dv_dec = None
                    score = _score_payroll_candidate(p_str, t_dec, b_dec, question, q_fold)
                    candidates.append(
                        (
                            score,
                            {
                                "tax_base": b_dec,
                                "cumulative_prev_base": cum_prev_val,
                                "reported_net_tax": t_dec,
                                "reported_net_dv": dv_dec,
                                "year": int(yr_m.group(1)) if yr_m else 2026,
                                "period": p_str,
                                "sheet_name": sheet_name,
                                "cell_address": None,
                                "source_value": str(quantize_tl(t_dec)),
                            },
                        )
                    )

    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    folded = _fold_tr(text)
    m_base = re.search(
        r"(?:gv\s*matrah\w*|gelir\s*vergisi\s*matrah\w*)\s*[:|]?\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)",
        folded,
    )
    m_tax = re.search(
        r"(?:gelir\s*vergisi)\s*[:|]?\s*(\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)",
        folded,
    )
    if m_base and m_tax:
        try:
            b_dec = parse_decimal_tr(m_base.group(1))
            t_dec = parse_decimal_tr(m_tax.group(1))
            if b_dec > t_dec > 0:
                yr_m = re.search(r"(202[4-9])", folded) or re.search(r"(202[4-9])", q_fold)
                return {
                    "tax_base": b_dec,
                    "cumulative_prev_base": Decimal("0"),
                    "reported_net_tax": t_dec,
                    "year": int(yr_m.group(1)) if yr_m else 2026,
                    "period": "",
                    "sheet_name": sheet_name,
                    "cell_address": None,
                    "source_value": str(quantize_tl(t_dec)),
                }
        except Exception:
            pass
    return None


def extract_and_calculate_from_evidence(
    question: str,
    evidence_entries: Sequence[dict[str, Any]],
    *,
    has_statutory_source: bool = False,
) -> Optional[dict[str, Any]]:
    """Kanıt kayıtlarından VİNOV/iskonto dekontu veya bordro gelir vergisi hesabını deterministik olarak çıkarır."""
    if not evidence_entries:
        return None

    doc_texts: list[str] = []
    xlsx_paths: list[Path] = []
    for ent in evidence_entries:
        if not isinstance(ent, dict):
            continue
        st = str(ent.get("source_type") or "archive").strip().lower()
        if st in {"web", "clock"}:
            continue
        txt = str(ent.get("text") or ent.get("content") or ent.get("snippet") or "").strip()
        if txt:
            doc_texts.append(txt)
        fp = str(ent.get("file_path") or "").strip()
        if fp and fp.lower().endswith((".xlsx", ".xlsm")):
            p = Path(fp)
            if p.is_file() and p not in xlsx_paths:
                xlsx_paths.append(p)

    combined_txt = "\n".join(doc_texts)
    receipt_fields = _extract_receipt_fields_from_text(combined_txt)
    if receipt_fields is not None:
        calc_res = calculate_discount_receipt(**receipt_fields)
        return {
            "kind": "discount_receipt",
            "result": calc_res,
            "calculations": list(calc_res["calculations"]),
            "summary_text": (
                f"İskonto Edilen Anapara: {calc_res['formatted_principal']} TL | "
                f"Faiz + BSMV Kesinti: {calc_res['formatted_deduction_total']} TL "
                + (
                    f"(Faiz {calc_res['formatted_interest_amount']} TL + BSMV {calc_res['formatted_bsmv_amount']} TL, "
                    f"{calc_res['days_used']}/{calc_res['day_count_basis']} gün) | "
                    if calc_res.get("formatted_interest_amount")
                    else ""
                )
                + f"Net Ödenen: {calc_res['formatted_net_paid']} TL | Belgede stopaj/tevkifat yoktur."
            ),
            "has_stopaj": False,
        }

    payroll_fields: Optional[dict[str, Any]] = None
    for xp in xlsx_paths:
        payroll_fields = _extract_payroll_fields_from_xlsx(xp, question)
        if payroll_fields is not None:
            break
    if payroll_fields is None and combined_txt:
        payroll_fields = _extract_payroll_fields_from_text(combined_txt, question)

    if payroll_fields is not None:
        calc_res = calculate_progressive_income_tax(
            payroll_fields["tax_base"],
            cumulative_prev_base=payroll_fields.get("cumulative_prev_base") or 0,
            year=int(payroll_fields.get("year") or 2026),
            reported_net_tax=payroll_fields.get("reported_net_tax"),
            gross_wage=payroll_fields.get("gross_wage"),
            reported_net_dv=payroll_fields.get("reported_net_dv"),
            statutory_source_verified=has_statutory_source,
        )
        bracket_parts = ", ".join(
            f"{b['bracket_index']}. dilim ({b['formatted_slice_base']} × %{b['rate_percent']} = {b['formatted_tax_amount']} TL)"
            for b in calc_res["brackets"]
        )
        return {
            "kind": "payroll_income_tax",
            "result": calc_res,
            "calculations": list(calc_res["calculations"]),
            "sheet_name": payroll_fields.get("sheet_name"),
            "cell_address": payroll_fields.get("cell_address"),
            "source_value": payroll_fields.get("source_value"),
            "summary_text": (
                f"Matrah: {calc_res['formatted_tax_base']} TL | {bracket_parts} | "
                f"Brüt GV: {calc_res['formatted_gross_income_tax']} TL | "
                f"Asgari Ücret GV İstisnası (tablo farkı): {calc_res['formatted_gv_exemption']} TL | "
                f"Net Bordro GV: {calc_res['formatted_net_income_tax']} TL"
            ),
        }

    return None


def run_financial_tax_tool(args: dict[str, Any]) -> dict[str, Any]:
    """`calculate_financial_tax` aracı için birleşik giriş noktası."""
    mode = str(args.get("mode") or "").strip().lower()
    if mode == "income_tax":
        if args.get("tax_base") is None:
            raise ValueError("income_tax modu için 'tax_base' zorunludur.")
        cum_prev = args.get("cumulative_prev_base")
        if cum_prev is None and args.get("cumulative_base") is not None:
            cum_end = parse_decimal_tr(args["cumulative_base"])
            tb_dec = parse_decimal_tr(args["tax_base"])
            cum_prev = max(Decimal("0"), cum_end - tb_dec)
        return calculate_progressive_income_tax(
            args["tax_base"],
            cumulative_prev_base=cum_prev or 0,
            year=int(args.get("year") or 2026),
            gv_exemption=args.get("gv_exemption"),
            reported_net_tax=args.get("reported_net_tax"),
            gross_wage=args.get("gross_wage"),
            dv_exemption=args.get("dv_exemption"),
            reported_net_dv=args.get("reported_net_dv"),
        )
    if mode == "discount_receipt":
        if args.get("principal") is None:
            raise ValueError("discount_receipt modu için 'principal' zorunludur.")
        return calculate_discount_receipt(
            args["principal"],
            deduction_total=args.get("deduction_total"),
            net_paid=args.get("net_paid"),
            annual_rate=args.get("annual_rate"),
            days=int(args["days"]) if args.get("days") is not None else None,
            issue_date=args.get("issue_date"),
            maturity_date=args.get("maturity_date"),
            day_count_basis=int(args.get("day_count_basis") or 360),
            bsmv_rate=args.get("bsmv_rate") if args.get("bsmv_rate") is not None else Decimal("0.05"),
        )
    raise ValueError("Geçersiz mode; 'income_tax' veya 'discount_receipt' olmalıdır.")
