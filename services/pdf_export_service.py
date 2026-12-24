"""İstanbulzemin AI — Kurumsal PDF Çıktı ve Rapor Üretim Servisi (§12.1 & §12.5).

Özellikler:
- Kurumsal A4 (dikey ve geniş tablolarda otomatik yatay A4) PDF şablonu (`pymupdf.Story`).
- Rapor adı, proje, tarih, sürüm ve görev kimliği (`task_id`) künyesi.
- Yönetici özeti (amaç, temel bulgular, eksikler), konu bazlı bulgular/karşılaştırmalar,
  hesaplama yöntemi/birimler/filtreler, kaynakça (sürüm, SHA, konum, web URL/erişim) ve ekler.
- Çok sayfalı tablolarda başlık tekrarı, her sayfada Türkçe karakter destekli alt bilgi/sayfa numarası,
  boş taşma sayfası temizliği ve rapor manifesti (`sha256`, `task_id`, doğrulama kontrolleri).
"""

from __future__ import annotations

import html
import os
import re
import shutil
import sys
import uuid
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Optional, Sequence

import pymupdf

from services.output_validator import validate_output_file
from services.report_manifest import build_report_manifest, normalize_manifest_sources


def resolve_user_desktop_dir() -> Path:
    """Kullanıcının gerçek Masaüstü klasörünü (OneDrive/yerelleştirilmiş yol dahil) çözer."""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw_val, _ = winreg.QueryValueEx(key, "Desktop")
                expanded = os.path.expandvars(str(raw_val or "").strip())
                if expanded:
                    cand = Path(expanded)
                    if cand.exists():
                        return cand
        except OSError:
            pass
    for cand in (
        Path.home() / "OneDrive" / "Masaüstü",
        Path.home() / "OneDrive" / "Desktop",
        Path.home() / "Masaüstü",
        Path.home() / "Desktop",
    ):
        if cand.exists():
            return cand
    return Path.home() / "Desktop"


_TR_SLUG_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
_NEG_AMOUNT_RE = re.compile(
    r"(?<![A-Za-z0-9/])(-\s*\d[\d.,]*(?:\s*(?:TL|TRY|USD|EUR|%|gün|m|kPa|ton|kg|adet))?)",
    re.IGNORECASE,
)


def sanitize_pdf_filename(title: str, default: str = "istanbulzemin-rapor") -> str:
    clean = (title or "").strip().translate(_TR_SLUG_MAP)
    clean = re.sub(r"[^A-Za-z0-9._ -]+", " ", clean)
    clean = re.sub(r"\s+", "_", clean).strip("_.")
    if not clean:
        clean = default
    return clean[:64]


def _add_soft_wrap_breaks(text: str) -> str:
    """Uzun kesintisiz dosya adı / URL dizgelerine MuPDF satır kırma noktası (\u200b) ekler."""
    def _break_tok(m: re.Match[str]) -> str:
        tok = m.group(0)
        if len(tok) < 16:
            return tok
        if re.fullmatch(r"\.{2,8}/\.{2,8}/\d{4}", tok):
            return tok
        return re.sub(r"([_/.\\-])", "\\1\u200b", tok)

    return re.sub(r"\S{16,}", _break_tok, text)


def _format_cell_or_inline_html(
    text: str,
    *,
    highlight_negative: bool = True,
    soft_wrap: bool = False,
) -> str:
    src = text or ""
    # Inline links: [label](https://...) — önce placeholder ile href'i koru
    links: list[tuple[str, str]] = []

    def _stash_link(m: re.Match[str]) -> str:
        idx = len(links)
        lbl = _add_soft_wrap_breaks(m.group(1)) if soft_wrap else m.group(1)
        links.append((lbl, m.group(2)))
        return f"@@IZLNK{idx}@@"

    stashed = re.sub(r"\[([^]]+)]\((https?://[^)\s]+)\)", _stash_link, src)
    if soft_wrap:
        stashed = _add_soft_wrap_breaks(stashed)

    escaped = html.escape(stashed, quote=False)
    for idx, (lbl, href) in enumerate(links):
        escaped = escaped.replace(
            f"@@IZLNK{idx}@@",
            f'<a href="{html.escape(href, quote=True)}">{html.escape(lbl, quote=False)}</a>',
        )
    # Satır sonları / <br> desteği
    escaped = escaped.replace("&lt;br&gt;", "<br/>").replace("&lt;br/&gt;", "<br/>")
    escaped = escaped.replace("\n", "<br/>")
    # Inline code
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    # Bold & italic
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)
    if highlight_negative:
        escaped = _NEG_AMOUNT_RE.sub(r'<span class="neg-amount">\1</span>', escaped)
    return escaped


def _inline_markdown_to_html(text: str, *, soft_wrap: bool = False) -> str:
    return _format_cell_or_inline_html(text, highlight_negative=True, soft_wrap=soft_wrap)


def _split_md_table_row(line: str) -> list[str]:
    row = line.strip()
    if row.startswith("|"):
        row = row[1:]
    if row.endswith("|"):
        row = row[:-1]
    return [cell.strip() for cell in row.split("|")]


def _is_table_separator(line: str) -> bool:
    s = line.strip()
    if "|" not in s and "-" not in s:
        return False
    cells = _split_md_table_row(s)
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c or len(cells) == 1)


def _is_wide_table(headers: Sequence[str], rows: Sequence[Sequence[str]]) -> bool:
    """Geniş tablo eşiği: >= 6 sütun veya satır/başlık karakter genişliği dikey A4 sınırını aşıyor."""
    col_count = len(headers)
    if col_count >= 6:
        return True
    if col_count <= 2:
        return False
    max_col_widths = [len(str(h or "")) for h in headers]
    for r in rows[:25]:
        for idx in range(min(col_count, len(r))):
            cell_lines = str(r[idx] or "").split("\n")
            longest_line = max((len(ln) for ln in cell_lines), default=0)
            max_col_widths[idx] = max(max_col_widths[idx], min(38, longest_line))
    estimated_total = sum(max_col_widths) + (col_count * 3)
    return (col_count >= 5 and estimated_total >= 95) or estimated_total >= 120


def _build_table_chunks_html(
    headers: list[str],
    rows: list[list[str]],
    *,
    is_landscape: bool,
    repeat_headers: bool,
    col_widths: Optional[Sequence[str]] = None,
) -> str:
    """Çok sayfalı tablolarda başlık satırını tekrarlayarak parçalı HTML tablo üretir."""
    def _th_tag(col_idx: int, text: str) -> str:
        w_attr = f" style='width:{col_widths[col_idx]}'" if col_widths and col_idx < len(col_widths) else ""
        return f"<th{w_attr}>{_inline_markdown_to_html(text, soft_wrap=True)}</th>"

    if not rows:
        head_cells = "".join(_th_tag(i, h) for i, h in enumerate(headers))
        return f"<table><tr>{head_cells}</tr></table>"

    if not repeat_headers:
        chunks = [rows]
    else:
        # Sayfa yüksekliğine sığacak ağırlıklı satır bütçesi: uzun çok satırlı hücreler daha fazla yer kaplar
        budget_weight = 30 if is_landscape else 46
        chunks = []
        current_chunk: list[list[str]] = []
        current_weight = 0
        for row in rows:
            longest_cell = max((len(str(c or "")) for c in row), default=0)
            line_breaks = max((str(c or "").count("\n") + str(c or "").count("<br") for c in row), default=0)
            est_lines = max(1, (longest_cell // (34 if is_landscape else 32)) + 1, line_breaks + 1)
            row_weight = max(2, min(10, est_lines + 1))
            if current_chunk and current_weight + row_weight > budget_weight:
                chunks.append(current_chunk)
                current_chunk = [row]
                current_weight = row_weight
            else:
                current_chunk.append(row)
                current_weight += row_weight
        if current_chunk:
            chunks.append(current_chunk)

    col_count = max(1, len(headers))
    table_cls = "wide-table" if is_landscape or col_count >= 5 else "std-table"
    parts: list[str] = []
    for c_idx, chunk_rows in enumerate(chunks):
        if c_idx > 0:
            parts.append('<div style="page-break-before: always;"></div>')
            parts.append('<div class="table-cont-banner">Tablo devamı (sütun başlıkları yinelendi)</div>')
        head_cells = "".join(_th_tag(i, h) for i, h in enumerate(headers))
        body_rows: list[str] = []
        for r_idx, r in enumerate(chunk_rows):
            row_cls = " class='alt-row'" if r_idx % 2 == 1 else ""
            tds: list[str] = []
            for col_i in range(len(headers)):
                val = r[col_i] if col_i < len(r) else ""
                norm_val = str(val or "").strip().lower()
                td_cls = ""
                if norm_val.startswith("-") and any(ch.isdigit() for ch in norm_val):
                    td_cls = " class='num-cell'"
                elif "incelenen kaynakta bulunamad" in norm_val:
                    td_cls = " class='muted-cell'"
                tds.append(f"<td{td_cls}>{_inline_markdown_to_html(val, soft_wrap=True)}</td>")
            body_rows.append(f"<tr{row_cls}>" + "".join(tds) + "</tr>")
        parts.append(
            f"<table class='{table_cls}'><tr>{head_cells}</tr>"
            f"{''.join(body_rows)}</table>"
        )
    return "\n".join(parts)


def markdown_to_html_segments(
    markdown_text: str,
    *,
    landscape_wide_tables: bool = True,
    repeat_table_headers: bool = True,
) -> list[dict[str, Any]]:
    """Markdown'ı dikey (`portrait`) ve geniş tablo içeren yatay (`landscape`) HTML segmentlerine böler."""
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    segments: list[dict[str, Any]] = []
    current_out: list[str] = []
    in_ul = False
    in_ol = False
    in_code = False
    code_lines: list[str] = []

    def flush_portrait() -> None:
        if current_out:
            html_str = "\n".join(current_out).strip()
            if html_str:
                segments.append({"orientation": "portrait", "html": html_str})
            current_out.clear()

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            current_out.append("</ul>")
            in_ul = False
        if in_ol:
            current_out.append("</ol>")
            in_ol = False

    i = 0
    while i < len(lines):
        line = lines[i]
        trimmed = line.strip()

        if trimmed.startswith("```"):
            close_lists()
            if not in_code:
                in_code = True
                code_lines = []
            else:
                current_out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
                in_code = False
            i += 1
            continue

        if in_code:
            code_lines.append(line)
            i += 1
            continue

        if not trimmed:
            close_lists()
            i += 1
            continue

        if re.fullmatch(r"(-{3,}|\*{3,}|_{3,})", trimmed):
            close_lists()
            current_out.append("<hr/>")
            i += 1
            continue

        # Markdown Table
        if "|" in trimmed and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            close_lists()
            headers = _split_md_table_row(trimmed)
            rows: list[list[str]] = []
            i += 2
            while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                rows.append(_split_md_table_row(lines[i]))
                i += 1
            is_wide = bool(landscape_wide_tables and _is_wide_table(headers, rows))
            tbl_html = _build_table_chunks_html(
                headers,
                rows,
                is_landscape=is_wide,
                repeat_headers=repeat_table_headers,
            )
            if is_wide:
                leading_heading = ""
                if current_out and re.match(r"^<h[1-4]>.*</h[1-4]>$", current_out[-1].strip()):
                    leading_heading = current_out.pop()
                flush_portrait()
                seg_html = f"{leading_heading}\n{tbl_html}".strip() if leading_heading else tbl_html
                segments.append({"orientation": "landscape", "html": seg_html})
            else:
                current_out.append(tbl_html)
            continue

        h_match = re.match(r"^(#{1,6})\s+(.+)$", trimmed)
        if h_match:
            close_lists()
            lvl = min(4, len(h_match.group(1)))
            current_out.append(f"<h{lvl}>{_inline_markdown_to_html(h_match.group(2))}</h{lvl}>")
            i += 1
            continue

        q_match = re.match(r"^>\s?(.*)$", trimmed)
        if q_match:
            close_lists()
            current_out.append(f"<blockquote>{_inline_markdown_to_html(q_match.group(1))}</blockquote>")
            i += 1
            continue

        ul_match = re.match(r"^[-*•]\s+(.+)$", trimmed)
        if ul_match:
            if in_ol:
                current_out.append("</ol>")
                in_ol = False
            if not in_ul:
                current_out.append("<ul>")
                in_ul = True
            current_out.append(f"<li>{_inline_markdown_to_html(ul_match.group(1))}</li>")
            i += 1
            continue

        ol_match = re.match(r"^\d+[.)]\s+(.+)$", trimmed)
        if ol_match:
            if in_ul:
                current_out.append("</ul>")
                in_ul = False
            if not in_ol:
                current_out.append("<ol>")
                in_ol = True
            current_out.append(f"<li>{_inline_markdown_to_html(ol_match.group(1))}</li>")
            i += 1
            continue

        close_lists()
        current_out.append(f"<p>{_inline_markdown_to_html(trimmed)}</p>")
        i += 1

    if in_code:
        current_out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    close_lists()
    flush_portrait()
    return segments


def markdown_to_html_body(markdown_text: str) -> str:
    """Geriye dönük uyumlu tek blok HTML dönüşümü."""
    segs = markdown_to_html_segments(
        markdown_text,
        landscape_wide_tables=False,
        repeat_table_headers=False,
    )
    return "\n".join(s["html"] for s in segs)


def _build_font_archive() -> tuple[Optional[pymupdf.Archive], str, str, Optional[Path]]:
    """Türkçe karakterleri eksiksiz çizen sistem yazı tipi arşivini, CSS kurallarını ve TTF yolunu çözer."""
    candidates = [
        (Path("C:/Windows/Fonts"), "segoeui.ttf", "segoeuib.ttf"),
        (Path("C:/Windows/Fonts"), "arial.ttf", "arialbd.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu"), "DejaVuSans.ttf", "DejaVuSans-Bold.ttf"),
    ]
    for font_dir, reg_name, bold_name in candidates:
        reg_path = font_dir / reg_name
        if reg_path.exists():
            archive = pymupdf.Archive(str(font_dir))
            rules = f"@font-face {{ font-family: 'IZSans'; src: url('{reg_name}'); font-weight: 400; }}\n"
            if (font_dir / bold_name).exists():
                rules += f"@font-face {{ font-family: 'IZSans'; src: url('{bold_name}'); font-weight: 700; }}\n"
            return archive, rules, "IZSans, sans-serif", reg_path
    return None, "", "sans-serif", None


def _draw_story_pages(
    writer: pymupdf.DocumentWriter,
    story: pymupdf.Story,
    mediabox: pymupdf.Rect,
    margin: float,
    *,
    max_pages: Optional[int] = None,
) -> None:
    where = mediabox + (margin, margin, -margin, -margin)
    more = True
    pages = 0
    while more:
        if max_pages is not None and pages >= max_pages:
            raise ValueError(f"PDF içeriği {max_pages} sayfalık üretim sınırına sığmadı.")
        more, _filled = story.place(where)
        device = writer.begin_page(mediabox)
        try:
            story.draw(device)
        finally:
            writer.end_page()
        pages += 1


_PDF_PRICE_FIELD = re.compile(r"\{\{(quantity_\d+|unit_price_\d+|line_total_\d+|subtotal|tax_total|total)\}\}")


def apply_pdf_price_fields(
    html_source: str, price_lines: Any = None, tax_rate_percent: Any = None, *, number_locale: str = "tr",
) -> str:
    """Calculate display values while leaving the content and layout of the HTML intact."""
    if price_lines is None and tax_rate_percent is None and not _PDF_PRICE_FIELD.search(html_source):
        return html_source
    if not isinstance(price_lines, list) or not 1 <= len(price_lines) <= 200:
        raise ValueError("Fiyat alanları için price_lines dizisinde 1–200 geçerli kalem gönder.")

    def number(raw: Any, field: str) -> Decimal:
        value = str(raw).strip()
        if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,6})?", value):
            raise ValueError(f"{field} alanında noktalı ondalık sayı kullan (ör. 1200.50).")
        return Decimal(value)

    cent = Decimal("0.01")

    def format_number(value: Decimal, places: Optional[int] = None) -> str:
        formatted = f"{value:,.{places}f}" if places is not None else f"{value:,f}"
        return formatted.translate(str.maketrans(",.", ".,")) if number_locale != "en" else formatted

    values: dict[str, str] = {}
    subtotal = Decimal(0)
    for idx, row in enumerate(price_lines, start=1):
        if not isinstance(row, dict):
            raise ValueError(f"Fiyat tablosunun {idx}. kalemi bir JSON nesnesi olmalı.")
        quantity = number(row.get("quantity"), f"{idx}. kalemin miktar")
        price = number(row.get("unit_price"), f"{idx}. kalemin birim fiyat")
        total = (quantity * price).quantize(cent, rounding=ROUND_HALF_UP)
        subtotal += total
        values.update({
            f"quantity_{idx}": format_number(quantity),
            f"unit_price_{idx}": format_number(price, max(2, -price.as_tuple().exponent)),
            f"line_total_{idx}": format_number(total, 2),
        })

    values["subtotal"] = format_number(subtotal, 2)
    required = set(values)
    if tax_rate_percent is not None:
        rate = number(tax_rate_percent, "Vergi oranı")
        if rate > 100:
            raise ValueError("Vergi oranını yüzde olarak 0 ile 100 arasında gönder.")
        tax = (subtotal * rate / 100).quantize(cent, rounding=ROUND_HALF_UP)
        values["tax_total"] = format_number(tax, 2)
        values["total"] = format_number(subtotal + tax, 2)
        required.update(("tax_total", "total"))
    else:
        values["total"] = values["subtotal"]

    used = set(_PDF_PRICE_FIELD.findall(html_source))
    unknown = sorted(used - values.keys())
    if unknown:
        raise ValueError("HTML'deki hesap alanları fiyat verisiyle eşleşmiyor: " + ", ".join(unknown[:8]))
    if tax_rate_percent is None and "total" in used:
        required.remove("subtotal")
    missing = sorted(required - used)
    if missing:
        raise ValueError("HTML'de eksik hesap alanları: " + ", ".join(missing[:8]))
    return _PDF_PRICE_FIELD.sub(lambda match: values[match[1]], html_source)


def render_pdf_html(html_source: str, output_path: Path | str, *, landscape: bool = False) -> None:
    """İsteğe özel HTML/CSS'i, sabit bir belge şablonu uygulamadan sayfalara yerleştirir."""
    font_archive, font_rules, font_family, _font_path = _build_font_archive()
    story = pymupdf.Story(
        html=html_source,
        user_css=f"{font_rules}\nbody {{ font-family: {font_family}; }}",
        archive=font_archive,
    )
    mediabox = pymupdf.paper_rect("a4-l" if landscape else "a4")
    writer = pymupdf.DocumentWriter(str(output_path))
    try:
        _draw_story_pages(writer, story, mediabox, 36, max_pages=100)
    finally:
        writer.close()


def _base_css(font_rules: str, font_family: str) -> str:
    return f"""
{font_rules}
body {{
  font-family: {font_family};
  font-size: 9.8pt;
  line-height: 1.48;
  color: #1e3138;
  margin: 0;
  overflow-wrap: anywhere;
  word-wrap: break-word;
}}
.doc-header {{
  border-bottom: 2.5px solid #1e4d40;
  padding-bottom: 10px;
  margin-bottom: 14px;
}}
.doc-kicker {{
  font-size: 8pt;
  font-weight: 700;
  letter-spacing: 1px;
  color: #1e4d40;
  text-transform: uppercase;
  margin-bottom: 4px;
}}
.doc-title {{
  font-size: 16pt;
  font-weight: 700;
  color: #12252c;
  margin: 0 0 6px 0;
  overflow-wrap: anywhere;
}}
.meta-grid {{
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  margin: 6px 0 4px 0;
  font-size: 8.5pt;
}}
.meta-grid td {{
  border: 1px solid #d5e0da;
  background-color: #f6faf8;
  padding: 4px 7px;
  vertical-align: top;
}}
.meta-key {{
  font-weight: 700;
  color: #1e4d40;
  width: 16%;
  background-color: #ebf3ee;
}}
.meta-val {{
  width: 34%;
}}
.status-callout {{
  border-radius: 5px;
  padding: 8px 10px;
  margin: 0 0 12px 0;
  font-size: 8.8pt;
}}
.status-warn-list {{
  margin: 4px 0 0 0;
  padding-left: 16px;
}}
.summary-card {{
  background-color: #f4f8f5;
  border: 1px solid #cddcd3;
  border-left: 4px solid #1e4d40;
  padding: 9px 12px;
  margin: 8px 0 14px 0;
  font-size: 9.2pt;
}}
.summary-card h3 {{
  margin-top: 0;
  color: #14362d;
}}
.calc-box {{
  background-color: #f7faf8;
  border: 1px solid #d5e2da;
  padding: 8px 10px;
  margin: 8px 0 12px 0;
  font-size: 9pt;
}}
.section-kicker {{
  font-size: 7.5pt;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.8px;
  color: #4d6b62;
  margin-top: 12px;
}}
h1, h2 {{
  font-size: 12.2pt;
  font-weight: 700;
  color: #12252c;
  margin: 14px 0 6px 0;
  border-bottom: 1px solid #d9e2dd;
  padding-bottom: 3px;
}}
h3, h4 {{
  font-size: 10.6pt;
  font-weight: 700;
  color: #1d4d45;
  margin: 10px 0 5px 0;
}}
p {{
  margin: 4px 0 8px 0;
}}
ul, ol {{
  margin: 4px 0 9px 0;
  padding-left: 18px;
}}
li {{
  margin: 2px 0;
}}
table {{
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  margin: 8px 0 12px 0;
  font-size: 8.4pt;
}}
th {{
  background-color: #1e4d40;
  color: #ffffff;
  font-weight: 700;
  text-align: left;
  border: 1px solid #14362d;
  padding: 5px 6px;
}}
td {{
  border: 1px solid #d6dfda;
  padding: 4px 6px;
  vertical-align: top;
}}
tr.alt-row td {{
  background-color: #f7faf8;
}}
td.num-cell {{
  text-align: right;
}}
td.muted-cell {{
  color: #6b7a75;
  font-style: italic;
}}
.neg-amount {{
  color: #a50e0e;
  font-weight: 700;
}}
.table-cont-banner {{
  font-size: 8pt;
  font-weight: 700;
  color: #355148;
  background-color: #edf4f0;
  padding: 3px 6px;
  border-left: 3px solid #1e4d40;
  margin-top: 8px;
}}
blockquote {{
  border-left: 3px solid #c6a877;
  background-color: #fafbf8;
  padding: 6px 10px;
  margin: 7px 0 10px 0;
  color: #465852;
  overflow-wrap: anywhere;
}}
code {{
  font-family: {font_family};
  font-size: 8.5pt;
  background-color: #eef3ef;
  padding: 1px 3px;
  overflow-wrap: anywhere;
}}
pre {{
  background-color: #f4f6f3;
  border: 1px solid #dce3df;
  padding: 7px;
  font-size: 8.2pt;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}}
hr {{
  border: 0;
  border-top: 1px solid #dce3df;
  margin: 10px 0;
}}
a {{
  color: #1e4d40;
  overflow-wrap: anywhere;
}}
.manifest-box {{
  background-color: #f5f7f6;
  border: 1px solid #cfd8d3;
  padding: 7px 9px;
  margin-top: 10px;
  font-size: 8.2pt;
}}
.plain-header {{
  border-bottom: 1.5px solid #cbd7d1;
  padding-bottom: 6px;
  margin-bottom: 10px;
}}
.plain-doc-title {{
  font-size: 14.5pt;
  font-weight: 700;
  color: #12252c;
  margin: 0;
  border-bottom: 0;
  padding-bottom: 0;
  overflow-wrap: anywhere;
}}
.plain-sources {{
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid #d9e2dd;
  font-size: 8.8pt;
}}
.plain-sources h3 {{
  margin-top: 0;
}}
body.compact-single {{
  font-size: 8.8pt;
  line-height: 1.32;
}}
body.compact-single .plain-header {{
  padding-bottom: 4px;
  margin-bottom: 6px;
}}
body.compact-single .plain-doc-title {{
  font-size: 13pt;
}}
body.compact-single h1, body.compact-single h2 {{
  font-size: 11pt;
  margin: 8px 0 4px 0;
}}
body.compact-single h3, body.compact-single h4 {{
  font-size: 9.8pt;
  margin: 6px 0 3px 0;
}}
body.compact-single p {{
  margin: 2px 0 5px 0;
}}
body.compact-single ul, body.compact-single ol {{
  margin: 2px 0 5px 0;
}}
body.compact-single table {{
  margin: 4px 0 7px 0;
  font-size: 8pt;
}}
body.compact-single th {{
  padding: 3.5px 5px;
}}
body.compact-single td {{
  padding: 3px 5px;
}}
body.table-only table {{
  margin: 0 0 6px 0;
}}
body.official-letter {{
  font-size: 10.4pt;
  line-height: 1.56;
  color: #161b1e;
}}
.letter-top-date {{
  text-align: right;
  font-size: 10pt;
  color: #252c30;
  margin: 0 0 22pt 0;
}}
.letter-doc-title {{
  text-align: center;
  font-size: 13.5pt;
  font-weight: 700;
  letter-spacing: 0.4px;
  color: #111619;
  margin: 0 0 22pt 0;
  border: 0;
  padding: 0;
}}
.letter-subject {{
  text-align: left;
  font-size: 10.4pt;
  color: #161b1e;
  margin: 0 0 14pt 0;
}}
body.official-letter p {{
  text-align: justify;
  margin: 0 0 10pt 0;
  line-height: 1.56;
}}
body.official-letter h1,
body.official-letter h2,
body.official-letter h3 {{
  font-size: 10.8pt;
  font-weight: 700;
  color: #161b1e;
  border: 0;
  padding: 0;
  margin: 12pt 0 6pt 0;
}}
body.official-letter ul,
body.official-letter ol {{
  margin: 4pt 0 10pt 0;
  padding-left: 18pt;
}}
.letter-signature {{
  margin-left: 295pt;
  width: 190pt;
  margin-top: 38pt;
  text-align: center;
  font-size: 10pt;
  line-height: 1.5;
  color: #161b1e;
}}
.letter-signature-line {{
  margin-top: 26pt;
  font-size: 9.5pt;
  color: #4a5459;
}}
.form-header {{
  border-top: 3px solid #1e4d40;
  border-bottom: 1.5px solid #9bb4a9;
  padding: 8pt 0 8pt 0;
  margin: 0 0 12pt 0;
}}
.form-kicker {{
  font-size: 8.2pt;
  font-weight: 700;
  letter-spacing: 0.8px;
  color: #1e4d40;
  margin: 0 0 3pt 0;
}}
.form-doc-title {{
  font-size: 13.5pt;
  font-weight: 700;
  color: #12252c;
  margin: 0;
  border: 0;
  padding: 0;
}}
.form-date {{
  font-size: 8.8pt;
  color: #4d625b;
  margin: 4pt 0 0 0;
}}
body.form-doc table {{
  margin: 8pt 0 12pt 0;
  font-size: 9pt;
}}
body.form-doc th {{
  background-color: #1e4d40;
  color: #ffffff;
  padding: 6px 8px;
}}
body.form-doc td {{
  padding: 5.5px 8px;
  border: 1px solid #c5d4cc;
}}
.form-approval {{
  margin-top: 14pt;
  padding-top: 8pt;
  border-top: 1px solid #cfdcd5;
  font-size: 9.5pt;
}}
"""


_PDF_PREF_TR_MAP = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _norm_tr_lower(text: Optional[str]) -> str:
    return (text or "").translate(_PDF_PREF_TR_MAP).lower().strip()


def _tr_upper(text: str) -> str:
    return (text or "").replace("i", "İ").replace("ı", "I").upper().strip()


def _tr_title_case(text: str) -> str:
    words = []
    for w in (text or "").split():
        if not w:
            continue
        first = _tr_upper(w[0])
        rest = w[1:].replace("I", "ı").replace("İ", "i").lower()
        words.append(first + rest)
    return " ".join(words)


def detect_pdf_layout_preferences(
    user_request: Optional[str] = None,
    title: str = "",
) -> dict[str, Any]:
    """Kullanıcı isteği ve başlıktan PDF belge türü ve düzen tercihlerini çıkarır."""
    req_norm = _norm_tr_lower(user_request)
    title_norm = _norm_tr_lower(title)
    combined = f"{req_norm} {title_norm}".strip()

    table_only = any(
        kw in combined
        for kw in (
            "sadece tablo",
            "yalnizca tablo",
            "yalniz tablo",
            "sirf tablo",
            "tablodan ibaret",
        )
    )
    headerless = any(
        kw in combined
        for kw in (
            "antetsiz",
            "basliksiz",
            "ust bilgisiz",
            "alt bilgisiz",
            "ust-alt bilgisiz",
            "antet olmasin",
            "antetsiz pdf",
        )
    )
    compact_single_page = any(
        kw in combined
        for kw in (
            "tek sayfa",
            "tek sayfalik",
            "bir sayfa",
            "1 sayfa",
            "tek sayfaya sigdir",
            "bir sayfaya sigdir",
        )
    )
    plain_explicit = any(
        kw in combined
        for kw in (
            "sade belge",
            "sade pdf",
            "duz pdf",
            "duz belge",
            "sade duzen",
            "yonetici ozeti olmasin",
            "rapor formati olmasin",
        )
    )
    corporate_phrases = (
        "kurumsal rapor",
        "kurumsal pdf",
        "kurumsal sablon",
        "yonetici ozeti",
        "yonetici ozetli",
        "yonetim raporu",
        "resmi rapor",
        "denetim raporu",
        "rapor manifesti",
        "kaynakcali kurumsal rapor",
        "ekler ve kaynakca",
    )
    corporate_explicit = any(kw in req_norm for kw in corporate_phrases) or any(
        kw in title_norm for kw in ("kurumsal rapor", "kurumsal pdf", "kurumsal sablon", "yonetici ozeti")
    )
    form_explicit = any(
        kw in combined
        for kw in (
            "atama formu",
            "gorevlendirme formu",
            "bilgi formu",
            "basvuru formu",
            "teslim formu",
            "tutanak formu",
            "bilgileri tablo halinde",
            "tablo halinde",
            "tablo seklinde",
            "tablo olarak",
            "form duzeni",
            "form olarak",
            "formu hazirla",
            "form hazirla",
        )
    )
    official_letter_explicit = any(
        kw in combined
        for kw in (
            "atama yazisi",
            "gorevlendirme yazisi",
            "resmi yazi",
            "resmi yazisma",
            "yazisma duzeni",
            "atama mektubu",
            "gorevlendirme mektubu",
        )
    )
    list_explicit = any(
        kw in combined
        for kw in (
            "siparis listesi",
            "malzeme listesi",
            "alisveris listesi",
            "stok listesi",
            "kontrol listesi",
            "urun listesi",
            "liste hazirla",
            "malzeme siparis",
        )
    )
    wants_sources = any(kw in combined for kw in ("kaynakca", "kaynakli", "kaynaklari"))
    date_suppressed = has_date_suppression_preference(user_request)

    if table_only:
        document_type = "table_only"
    elif corporate_explicit:
        document_type = "corporate"
    elif form_explicit:
        document_type = "form"
    elif plain_explicit:
        document_type = "plain"
    elif official_letter_explicit:
        document_type = "official_letter"
    elif list_explicit:
        document_type = "list"
    else:
        document_type = "plain"

    return {
        "table_only": table_only,
        "headerless": headerless,
        "compact_single_page": compact_single_page,
        "plain_explicit": plain_explicit,
        "corporate_explicit": corporate_explicit,
        "form_explicit": form_explicit,
        "official_letter_explicit": official_letter_explicit,
        "list_explicit": list_explicit,
        "wants_sources": wants_sources,
        "date_suppressed": date_suppressed,
        "document_type": document_type,
    }


def _extract_markdown_tables_only(markdown_text: str) -> str:
    """Markdown içindeki yalnızca tablo bloklarını (başlık, ayırıcı ve satırlar) çıkarır."""
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    blocks: list[str] = []
    i = 0
    while i < len(lines):
        trimmed = lines[i].strip()
        if "|" in trimmed and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            tbl_lines = [lines[i], lines[i + 1]]
            i += 2
            while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                tbl_lines.append(lines[i])
                i += 1
            blocks.append("\n".join(tbl_lines))
            continue
        i += 1
    return "\n\n".join(blocks).strip() if blocks else (markdown_text or "")


def _looks_like_prompt_command(text: str) -> bool:
    norm = _norm_tr_lower(text)
    if not norm:
        return False
    if any(
        kw in norm
        for kw in (
            "pdf yap",
            "pdf ver",
            "pdf olustur",
            "pdf olarak",
            "pdf'e cevir",
            "hazirla",
            "masaustu",
            "kaydet",
            "sadece tablo",
            "antetsiz",
            "tek sayfalik",
            "sutunlari olsun",
            "tablo halinde",
        )
    ):
        return True
    return bool(re.search(r"\b(?:yaz|yaziniz|veriniz|duzenleyiniz)\b", norm)) and (
        "pdf" in norm or "adina" in norm
    )


def _extract_person_name_for_slug(
    user_request: Optional[str],
    markdown_text: str,
) -> str:
    """Atama/görevlendirme isteklerinden veya metninden kişi adını dosya adı eki için ayıklar."""
    skip_words = {
        "santiye",
        "santiyesi",
        "proje",
        "projesi",
        "firma",
        "firmasi",
        "sirket",
        "sirketi",
        "insaat",
        "kurum",
        "belediye",
        "mudurluk",
        "rams",
        "ayazaga",
        "istanbulzemin",
    }

    def _valid_person(cand: str) -> Optional[str]:
        cleaned = re.sub(r"[^A-Za-zÇĞİÖŞÜçğıöşü\s]+", " ", cand or "").strip()
        parts = [p for p in cleaned.split() if len(p) >= 2]
        if not (2 <= len(parts) <= 3):
            return None
        if any(_norm_tr_lower(p) in skip_words for p in parts):
            return None
        return _tr_title_case(" ".join(parts))

    sources_to_scan = [user_request or "", markdown_text or ""]
    for src in sources_to_scan:
        if not src:
            continue
        for m in re.finditer(
            r"\b([A-Za-zÇĞİÖŞÜçğıöşü]{2,}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,}){1,2})\s+adına\b",
            src,
            flags=re.IGNORECASE,
        ):
            ok = _valid_person(m.group(1))
            if ok:
                return ok
        for m in re.finditer(
            r"(?:Adı\s*Soyadı|Görevlendirilen(?:\s+Kişi)?|Atanan(?:\s+Kişi)?)\s*[:|]\s*\*{0,2}\s*([A-Za-zÇĞİÖŞÜçğıöşü]{2,}(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü]{2,}){1,2})",
            src,
            flags=re.IGNORECASE,
        ):
            ok = _valid_person(m.group(1))
            if ok:
                return ok
        for m in re.finditer(
            r"\bSayın\s+([A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,}(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]{1,}){1,2})\b",
            src,
        ):
            ok = _valid_person(m.group(1))
            if ok:
                return ok
    return ""


def _derive_official_letter_titles(
    markdown_text: str,
    user_request: Optional[str],
    raw_title: str,
    *,
    is_form: bool = False,
) -> tuple[str, str]:
    """Resmî yazışma veya form için görünür sayfa başlığı ile dosya adı slug'ını birbirinden ayırır."""
    combined_norm = _norm_tr_lower(f"{raw_title} {user_request or ''}")
    first_md_heading = ""
    for ln in (markdown_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*$", s)
        if m:
            cand = re.sub(r"\s+#+\s*$", "", m.group(2)).strip()
            if cand and not _looks_like_prompt_command(cand):
                first_md_heading = cand
        break

    person_name = _extract_person_name_for_slug(user_request, markdown_text)

    if is_form:
        base_visible = ""
        if "santiye sefi" in combined_norm and ("atama" in combined_norm or "form" in combined_norm):
            base_visible = "ŞANTİYE ŞEFİ ATAMA FORMU"
        elif "gorevlendirme" in combined_norm and "form" in combined_norm:
            base_visible = "GÖREVLENDİRME FORMU"
        elif "atama form" in combined_norm:
            base_visible = "ATAMA FORMU"
        elif first_md_heading:
            base_visible = _tr_upper(first_md_heading)
        else:
            clean_fb = derive_clean_pdf_title(markdown_text, user_request, raw_title or "Atama Formu")
            base_visible = _tr_upper(clean_fb)
    else:
        base_visible = ""
        if first_md_heading and len(first_md_heading) <= 64 and (
            "yazı" in _norm_tr_lower(first_md_heading) or "yazi" in _norm_tr_lower(first_md_heading)
        ):
            cleaned_h = first_md_heading
            if person_name:
                cleaned_h = re.sub(
                    rf"\s*[-–:|]\s*{re.escape(person_name)}\b",
                    "",
                    cleaned_h,
                    flags=re.IGNORECASE,
                ).strip()
            base_visible = _tr_upper(cleaned_h)
        if not base_visible:
            if "santiye sefi" in combined_norm and "gorevlendirme" in combined_norm:
                base_visible = "ŞANTİYE ŞEFİ GÖREVLENDİRME YAZISI"
            elif "santiye sefi" in combined_norm:
                base_visible = "ŞANTİYE ŞEFİ ATAMA YAZISI"
            elif "gorevlendirme yazisi" in combined_norm:
                base_visible = "GÖREVLENDİRME YAZISI"
            elif "atama yazisi" in combined_norm:
                base_visible = "ATAMA YAZISI"
            elif first_md_heading:
                base_visible = _tr_upper(first_md_heading)
            else:
                clean_fb = derive_clean_pdf_title(markdown_text, user_request, raw_title or "Görevlendirme Yazısı")
                base_visible = _tr_upper(clean_fb)

    slug_src = base_visible
    if person_name and _norm_tr_lower(person_name) not in _norm_tr_lower(slug_src):
        slug_src = f"{_tr_title_case(base_visible)} {person_name}"
    else:
        slug_src = _tr_title_case(base_visible)
    return base_visible, sanitize_pdf_filename(slug_src)


_TR_MONTHS_PAT = (
    r"ocak|şubat|subat|mart|nisan|mayıs|mayis|haziran|temmuz|"
    r"ağustos|agustos|eylül|eylul|ekim|kasım|kasim|aralık|aralik"
)
_NUMERIC_DATE_PAT = r"\b\d{1,2}[./-]\d{1,2}[./-]\d{4}\b"
_ISO_DATE_PAT = r"\b\d{4}-\d{2}-\d{2}\b"
_TEXTUAL_DATE_PAT = rf"\b\d{{1,2}}\s+(?:{_TR_MONTHS_PAT})\s+\d{{4}}\b"
_ANY_DATE_PAT = rf"(?:{_NUMERIC_DATE_PAT}|{_ISO_DATE_PAT}|{_TEXTUAL_DATE_PAT})"
_BLANK_DATE_TEMPLATE_RE = re.compile(r"^\.{3,6}\s*/\s*\.{3,6}\s*/\s*\d{4}$")

_CODE_DATE_EXPR_RE = re.compile(
    r"\{[^}\n]*(?:date\.today|datetime\.now|datetime\.today|strftime|time\.strftime)[^}\n]*}"
    r"|(?:datetime\.)?(?:date\.today|datetime\.now|datetime\.today)\(\)(?:\.strftime\([^)\n]*\))?"
    r"|time\.strftime\([^)\n]*\)",
    flags=re.IGNORECASE,
)

_DATE_SUPPRESS_PHRASES = (
    "tarih ekleme",
    "tarih koyma",
    "tarih yazma",
    "tarihsiz",
    "tarih satiri olmasin",
    "tarih satiri ekleme",
    "tarih satiri koyma",
    "tarih satiri bulunmasin",
    "tarih satiri yok",
    "tarih alani olmasin",
    "tarih alani ekleme",
    "tarih olmasin",
    "tarih bulunmasin",
    "tarih gosterme",
    "tarih basma",
    "belge tarihi olmasin",
    "belge tarihi ekleme",
    "duzenleme tarihi olmasin",
    "duzenleme tarihi ekleme",
    "otomatik tarih ekleme",
    "otomatik tarih olmasin",
    "no date",
    "without date",
    "undated",
)

_TODAY_DATE_PHRASES = (
    "bugunun tarihini yaz",
    "bugunun tarihi",
    "bugunku tarih",
    "bugunku tarihi",
    "gunun tarihi",
    "gunun tarihini",
    "tarih bugun",
    "today's date",
    "todays date",
)


def _strip_code_date_expressions(text: str) -> str:
    """Metin içindeki {date.today()...}, datetime.now().strftime(...) vb. kod ifadelerini temizler."""
    if not text:
        return ""
    out_lines: list[str] = []
    for ln in text.replace("\r\n", "\n").split("\n"):
        if _CODE_DATE_EXPR_RE.search(ln):
            cleaned = _CODE_DATE_EXPR_RE.sub("", ln)
            clean_plain = re.sub(r"^(?:[-*]\s+)?\*{0,2}|\*{0,2}$", "", cleaned.strip()).strip()
            m_empty_lbl = re.match(r"^\*{0,2}([^:*|\n]{2,35}?)\*{0,2}\s*[:\-]\s*$", clean_plain)
            if m_empty_lbl and _is_document_date_label_norm(_norm_tr_lower(m_empty_lbl.group(1))):
                continue
            out_lines.append(cleaned)
        else:
            out_lines.append(ln)
    return "\n".join(out_lines)


def has_date_suppression_preference(user_request: Optional[str]) -> bool:
    """Kullanıcının açıkça 'tarih ekleme / tarihsiz olsun / tarih satırı olmasın' tercihini algılar."""
    norm = _norm_tr_lower(user_request)
    if not norm:
        return False
    return any(p in norm for p in _DATE_SUPPRESS_PHRASES)


def sanitize_and_validate_date_value(value: Optional[str]) -> Optional[str]:
    """Tarih değerini doğrular; kod/şablon ifadelerini reddeder, yalnızca geçerli tarih veya boş yıl şablonunu kabul eder."""
    if not value:
        return None
    s = " ".join(str(value).strip().split())
    if not s or len(s) > 48:
        return None
    if re.search(
        r"[\[\]{}<>`$()]|date\.today|datetime|strftime|now\(|today\(|os\.|time\.",
        s,
        flags=re.IGNORECASE,
    ):
        return None
    if _BLANK_DATE_TEMPLATE_RE.fullmatch(s):
        return re.sub(r"\s+", "", s)
    # Geçerli sayısal/ISO/Türkçe ay tarihi (isteğe bağlı HH:MM saat eki ile)
    if re.fullmatch(rf"{_ANY_DATE_PAT}(?:\s+\d{{2}}:\d{{2}})?", s, flags=re.IGNORECASE):
        return s
    return None


def _is_document_date_label_norm(label_norm: str) -> bool:
    """Belge üst-bilgi tarihi mi (Tarih / Belge Tarihi / Düzenleme Tarihi) yoksa içerik tarihi mi (Göreve Başlama / Teslim) ayırır."""
    lbl = re.sub(r"\s+", " ", (label_norm or "").strip())
    if not lbl:
        return False
    # İçerik tarihleri korunmalı
    if any(
        keep in lbl
        for keep in (
            "baslama",
            "teslim",
            "bitis",
            "gecerlilik",
            "vade",
            "son basvuru",
            "dogum",
            "start",
            "delivery",
            "due",
        )
    ):
        return False
    return lbl in {
        "tarih",
        "belge tarihi",
        "yazi tarihi",
        "duzenleme tarihi",
        "form tarihi",
        "rapor tarihi",
        "olusturma tarihi",
        "date",
        "document date",
        "issue date",
    }


def _strip_document_date_lines(markdown_text: str) -> str:
    """Tarihsiz istendiğinde Markdown içindeki otomatik belge tarihi satır/tablo alanlarını temizler; başlama/teslim tarihlerini korur."""
    lines = _strip_code_date_expressions((markdown_text or "").replace("\r\n", "\n")).split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        ln = lines[i]
        stripped = ln.strip()
        # Markdown tablosu içinde sadece belge tarihi satırlarını at (Teslim Tarihi / Göreve Başlama Tarihi korunur!)
        if "|" in stripped and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            tbl = [lines[i], lines[i + 1]]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                tbl.append(lines[j])
                j += 1
            headers = _split_md_table_row(tbl[0])
            if len(headers) == 2:
                kept_tbl = [tbl[0], tbl[1]]
                for rln in tbl[2:]:
                    cells = _split_md_table_row(rln)
                    if cells and _is_document_date_label_norm(_norm_tr_lower(cells[0])):
                        continue
                    kept_tbl.append(rln)
                if len(kept_tbl) >= 3:
                    out.extend(kept_tbl)
            else:
                out.extend(tbl)
            i = j
            continue

        clean_plain = re.sub(r"^(?:[-*]\s+)?\*{0,2}|\*{0,2}$", "", stripped).strip()
        m_lbl = re.match(r"^\*{0,2}([^:*|\n]{2,35}?)\*{0,2}\s*[:\-]\s*(.*)$", clean_plain)
        if m_lbl and _is_document_date_label_norm(_norm_tr_lower(m_lbl.group(1))):
            i += 1
            continue
        out.append(ln)
        i += 1
    return "\n".join(out)


def _extract_markdown_header_date(markdown_text: Optional[str]) -> Optional[str]:
    """Doğrudan Markdown çağrılarında geçerli ve kod-dışı tekil 'Tarih:' değerini okur."""
    if not markdown_text:
        return None
    for ln in (markdown_text or "").replace("\r\n", "\n").split("\n"):
        clean_plain = re.sub(r"^\*{1,2}|\*{1,2}$", "", ln.strip()).strip()
        m_date = re.match(r"^\*{0,2}Tarih\s*[:\-]\s*\*{0,2}\s*(.*)$", clean_plain, flags=re.IGNORECASE)
        if m_date:
            cand = re.sub(r"\*{1,2}", "", m_date.group(1)).strip()
            valid = sanitize_and_validate_date_value(cand)
            if valid:
                return valid
    return None


def resolve_pdf_document_date(
    user_request: Optional[str],
    *,
    document_type: str = "plain",
    explicit_date: Optional[str] = None,
    markdown_text: Optional[str] = None,
    form_template_requires_date: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Tüm PDF yolları için tek kaynaklı tarih çözümleyici.

    Öncelik sırası:
    1. Göreve başlama ve teslim tarihlerini içerik tarihi olarak ayırır (belge tarihinden bağımsız korur).
    2. Kullanıcının açık 'tarih ekleme / tarihsiz olsun / tarih satırı olmasın' tercihi her belge türünde kazanır.
    3. Doğrulanmış açık tarih (`explicit_date` veya kullanıcı isteğindeki belge tarihi) ya da 'bugünün tarihini yaz'.
    4. Kullanıcı tercih belirtmediyse belge türüne göre:
       - `plain` / `list` / `table_only`: tarih eklenmez (`include_date=False`).
       - `official_letter`: `...../...../<çalışma yılı>` (doğrudan Markdown çağrısında geçerli Tarih varsa o korunur).
       - `form`: yalnızca `form_template_requires_date=True` ise `...../...../<çalışma yılı>`; aksi halde başlığa tarih basılmaz.
       - `corporate`: `GG.AA.YYYY HH:MM`.
    """
    dt = now or datetime.now()
    raw = (user_request or "").strip()
    residual = raw
    start_date: Optional[str] = None
    delivery_date: Optional[str] = None

    # 1. İçerik tarihlerini (göreve başlama / teslim tarihi) ayır ve koru
    start_patterns = (
        re.compile(
            rf"(?:göreve|goreve|işe|ise)\s+başlama\s+tarihi\s*[:\-]?\s*({_ANY_DATE_PAT})",
            flags=re.IGNORECASE,
        ),
        re.compile(
            rf"({_ANY_DATE_PAT})\s*(?:tarihinden\s+itibaren|tarihi\s+itibar[ıi]yla|tarihi\s+itibar[ıi]yle|itibar[ıi]yla|itibar[ıi]yle)",
            flags=re.IGNORECASE,
        ),
    )
    for pat in start_patterns:
        m = pat.search(residual)
        if m:
            start_date = " ".join(m.group(1).split())
            residual = residual[: m.start()] + " " + residual[m.end() :]
            break

    delivery_patterns = (
        re.compile(
            rf"(?:teslim(?:at)?\s+tarihi|son\s+teslim\s+tarihi)\s*[:\-]?\s*({_ANY_DATE_PAT})",
            flags=re.IGNORECASE,
        ),
        re.compile(
            rf"({_ANY_DATE_PAT})\s*(?:tarihine\s+kadar\s+teslim|tarihinde\s+teslim)",
            flags=re.IGNORECASE,
        ),
    )
    for pat in delivery_patterns:
        m = pat.search(residual)
        if m:
            delivery_date = " ".join(m.group(1).split())
            residual = residual[: m.start()] + " " + residual[m.end() :]
            break

    base_extra = {
        "start_date": start_date,
        "start_date_source": "user" if start_date else None,
        "delivery_date": delivery_date,
        "delivery_date_source": "user" if delivery_date else None,
    }

    # 2. Kullanıcının açık "tarih ekleme / tarihsiz olsun / tarih satırı olmasın" tercihi (en yüksek öncelik)
    if has_date_suppression_preference(raw):
        return {
            "include_date": False,
            "document_date": None,
            "document_date_source": "suppressed",
            "date_suppressed": True,
            **base_extra,
        }

    # 3. Doğrulanmış explicit_date (kod ifadeleri kesinlikle reddedilir; ham değer ASLA geri yazılmaz)
    valid_exp = sanitize_and_validate_date_value(explicit_date)
    if valid_exp:
        exp_src = "blank_template" if _BLANK_DATE_TEMPLATE_RE.fullmatch(valid_exp) else "user"
        return {
            "include_date": True,
            "document_date": valid_exp,
            "document_date_source": exp_src,
            "date_suppressed": False,
            **base_extra,
        }

    # 4. Kullanıcı isteğinde kalan açık belge tarihi
    doc_date_explicit_patterns = (
        re.compile(
            rf"(?:belge\s+tarihi|yazı\s+tarihi|yazi\s+tarihi|düzenleme\s+tarihi|duzenleme\s+tarihi|tarih)\s*[:\-]?\s*({_ANY_DATE_PAT})",
            flags=re.IGNORECASE,
        ),
        re.compile(rf"({_ANY_DATE_PAT})\s*tarihli", flags=re.IGNORECASE),
        re.compile(rf"({_ANY_DATE_PAT})", flags=re.IGNORECASE),
    )
    for pat in doc_date_explicit_patterns:
        m = pat.search(residual)
        if m:
            valid_found = sanitize_and_validate_date_value(" ".join(m.group(1).split()))
            if valid_found:
                return {
                    "include_date": True,
                    "document_date": valid_found,
                    "document_date_source": "user",
                    "date_suppressed": False,
                    **base_extra,
                }

    # 5. Kullanıcı "bugünün tarihini yaz" dediyse
    norm_res = _norm_tr_lower(residual)
    if any(kw in norm_res for kw in _TODAY_DATE_PHRASES):
        return {
            "include_date": True,
            "document_date": dt.strftime("%d/%m/%Y"),
            "document_date_source": "user_today",
            "date_suppressed": False,
            **base_extra,
        }

    # 6. Kullanıcı tercih belirtmedi -> belge türüne göre belirle
    dtype = _norm_tr_lower(document_type)
    if dtype == "official_letter":
        if not raw:
            md_date = _extract_markdown_header_date(markdown_text)
            if md_date:
                return {
                    "include_date": True,
                    "document_date": md_date,
                    "document_date_source": "markdown",
                    "date_suppressed": False,
                    **base_extra,
                }
        return {
            "include_date": True,
            "document_date": f"...../...../{dt.year}",
            "document_date_source": "blank_template",
            "date_suppressed": False,
            **base_extra,
        }

    if dtype == "form":
        if form_template_requires_date is True:
            return {
                "include_date": True,
                "document_date": f"...../...../{dt.year}",
                "document_date_source": "blank_template",
                "date_suppressed": False,
                **base_extra,
            }
        return {
            "include_date": False,
            "document_date": None,
            "document_date_source": "none",
            "date_suppressed": False,
            **base_extra,
        }

    if dtype == "corporate":
        return {
            "include_date": True,
            "document_date": dt.strftime("%d.%m.%Y %H:%M"),
            "document_date_source": "corporate_auto",
            "date_suppressed": False,
            **base_extra,
        }

    # plain / list / table_only: varsayılan olarak tarih eklenmez
    return {
        "include_date": False,
        "document_date": None,
        "document_date_source": "none",
        "date_suppressed": False,
        **base_extra,
    }


def _strip_unverified_draft_claims(text: str, user_request: Optional[str]) -> str:
    """İmzaya hazırlanmış taslakta gerçekleştiği bilinmeyen işlem ve yetkinlik iddialarını temizler."""
    req_norm = _norm_tr_lower(user_request)
    out = _strip_code_date_expressions(text or "")
    if "iki nusha" not in req_norm and "2 nusha" not in req_norm:
        out = re.sub(
            r"[^.\n]*(?:\biki\s*(?:\(\s*2\s*\)\s*)?nüsha|\b2\s*nüsha)[^.\n]*\.\s*",
            "",
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(
            r",?\s*(?:işbu\s+yazı\s+)?(?:\biki\s*(?:\(\s*2\s*\)\s*)?nüsha|\b2\s*nüsha)\s*(?:halinde|olarak)?\s*düzenlenmiştir\.?",
            "",
            out,
            flags=re.IGNORECASE,
        )
    if "imzalanmistir" not in req_norm:
        out = re.sub(
            r"\b(?:taraflarca|yetkililerce|karşılıklı\s+olarak)\s+imza(?:ya|)\s*(?:altına\s+alınmıştır|alınmıştır|imzalanmıştır)",
            "yetkili imzasına sunulmuştur",
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(r"\bimza\s+altına\s+alınmıştır\b", "imzaya sunulmuştur", out, flags=re.IGNORECASE)
        out = re.sub(r"\bimzalanmıştır\b", "imzaya sunulmuştur", out, flags=re.IGNORECASE)
    # Dayanağı olmayan yetkinlik ve mevzuat denetimi beyanlarını temizle
    if "yetkinlik" not in req_norm:
        out = re.sub(
            r"[^.\n]*(?:mesleki\s+yetkinliği|yetkinliği\s+(?:doğrulanmıştır|tespit\s+edilmiştir|onaylanmıştır))[^.\n]*\.\s*",
            "",
            out,
            flags=re.IGNORECASE,
        )
    if "mevzuat" not in req_norm and "denetim" not in req_norm:
        out = re.sub(
            r"[^.\n]*(?:mevzuat\s+denetimi|mevzuata\s+uygunluğu\s+(?:denetlenmiştir|doğrulanmıştır))[^.\n]*\.\s*",
            "",
            out,
            flags=re.IGNORECASE,
        )
    # Aynı yazıda çelişen kip karışımını ('atamak istemektedir' + 'talep etmektedir' + 'onaylamaktadır') düzelt
    out_norm = _norm_tr_lower(out)
    mixed_hits = sum(
        1 for p in ("atamak istemektedir", "talep etmektedir", "onaylamaktadir") if p in out_norm
    )
    if mixed_hits >= 2:
        out = re.sub(r"\batamak\s+istemektedir\b", "görevlendirmiştir", out, flags=re.IGNORECASE)
        out = re.sub(r"\btalep\s+etmektedir\b", "bildirmektedir", out, flags=re.IGNORECASE)
        out = re.sub(r"\bonaylamaktadır\b", "uygun görmüştür", out, flags=re.IGNORECASE)
    return out


def _convert_markdown_table_block_to_prose(tbl_lines: list[str]) -> list[str]:
    """Markdown tablo satırlarını düz metin paragraf/madde satırlarına çevirir."""
    if len(tbl_lines) < 3:
        return []
    headers = _split_md_table_row(tbl_lines[0])
    out: list[str] = []
    for raw_row in tbl_lines[2:]:
        cells = _split_md_table_row(raw_row)
        if not any(c.strip() for c in cells):
            continue
        if len(headers) == 2 and len(cells) >= 2:
            k = cells[0].strip()
            v = cells[1].strip()
            if k and v:
                out.append(f"- **{k}:** {v}")
        else:
            pairs = [
                f"{headers[i]}: {cells[i]}"
                for i in range(min(len(headers), len(cells)))
                if cells[i].strip()
            ]
            if pairs:
                out.append("- " + " · ".join(pairs))
    return out


def _prepare_official_letter_parts(
    markdown_text: str,
    visible_title: str,
    user_request: Optional[str],
    resolved_date_info: dict[str, Any],
) -> dict[str, Any]:
    """Resmî yazışma metnini doğrulanmış tek tarih sonucu, konu (solda), düz paragraf gövde ve sağ alt imza bloklarına ayırır."""
    raw = _strip_unverified_draft_claims((markdown_text or "").replace("\r\n", "\n"), user_request)
    lines = raw.split("\n")

    # Baştaki tekrar başlığı kaldır
    first_non_empty = next((idx for idx, ln in enumerate(lines) if ln.strip()), None)
    if first_non_empty is not None:
        hm = re.match(r"^(#{1,6})\s+(.+?)\s*$", lines[first_non_empty].strip())
        if hm:
            h_norm = _norm_tr_lower(re.sub(r"\s+#+\s*$", "", hm.group(2)))
            t_norm = _norm_tr_lower(visible_title)
            if h_norm == t_norm or h_norm in t_norm or t_norm in h_norm or _looks_like_prompt_command(hm.group(2)):
                lines[first_non_empty] = ""

    req_norm = _norm_tr_lower(user_request)
    title_norm = _norm_tr_lower(visible_title)
    # Yalnızca tek kaynaklı doğrulanmış tarih sonucu kullanılır; ham explicit_date asla geri yazılmaz!
    letter_date: Optional[str] = (
        resolved_date_info.get("document_date") if resolved_date_info.get("include_date") else None
    )
    letter_subject = ""
    kept_lines: list[str] = []

    for ln in lines:
        stripped = ln.strip()
        clean_plain = re.sub(r"^\*{1,2}|\*{1,2}$", "", stripped).strip()
        heading_candidate = re.sub(r"^#{1,6}\s+", "", clean_plain).strip()
        heading_candidate = re.sub(r"\s+#+\s*$", "", heading_candidate).strip()
        cand_norm = _norm_tr_lower(heading_candidate)
        if cand_norm and cand_norm == title_norm and (
            stripped.startswith("#") or stripped.startswith("**") or len(kept_lines) < 3
        ):
            continue
        if req_norm and cand_norm and (cand_norm == req_norm or _looks_like_prompt_command(clean_plain)):
            continue
        # Belge üst-bilgi tarih satırlarını (Tarih:, Belge Tarihi:, Düzenleme Tarihi:) gövdeden çıkar
        # Göreve başlama tarihi / Teslim tarihi satırları korunur!
        m_date = re.match(
            r"^\*{0,2}(Tarih|Belge\s+Tarihi|Yazı\s+Tarihi|Yazi\s+Tarihi|Düzenleme\s+Tarihi|Duzenleme\s+Tarihi)\s*[:\-]\s*\*{0,2}\s*(.*)$",
            clean_plain,
            flags=re.IGNORECASE,
        )
        if m_date:
            continue
        m_subj = re.match(r"^\*{0,2}Konu\s*[:\-]\s*\*{0,2}\s*(.*)$", clean_plain, flags=re.IGNORECASE)
        if m_subj:
            cand_subj = re.sub(r"\*{1,2}", "", m_subj.group(1)).strip()
            if cand_subj and not re.search(r"[\[\]{}<>]", cand_subj):
                letter_subject = cand_subj
            continue
        m_docno = re.match(
            r"^\*{0,2}(?:Sayı|Belge\s*No|Evrak\s*No|Dosya\s*No)\s*[:\-]\s*\*{0,2}\s*(.+)$",
            clean_plain,
            flags=re.IGNORECASE,
        )
        if m_docno:
            val_norm = _norm_tr_lower(m_docno.group(1))
            if val_norm and val_norm not in req_norm:
                continue
        kept_lines.append(ln)

    if not letter_subject:
        vt_norm = _norm_tr_lower(visible_title)
        if "santiye sefi" in vt_norm and "gorevlendirme" in vt_norm:
            letter_subject = "Şantiye Şefi Görevlendirmesi"
        elif "santiye sefi" in vt_norm:
            letter_subject = "Şantiye Şefi Ataması"
        elif "gorevlendirme" in vt_norm:
            letter_subject = "Görevlendirme"
        elif "atama" in vt_norm:
            letter_subject = "Atama / Görevlendirme"
        else:
            letter_subject = _tr_title_case(visible_title)

    # Gövde içindeki tabloları (özellikle "Alan | Bilgi" tekrar tablolarını) temizle / düzyazıya indirge
    no_table_lines: list[str] = []
    prose_count = sum(
        1
        for ln in kept_lines
        if ln.strip()
        and "|" not in ln
        and not ln.strip().startswith("#")
        and not _is_table_separator(ln)
    )
    i = 0
    while i < len(kept_lines):
        cur = kept_lines[i]
        if "|" in cur.strip() and i + 1 < len(kept_lines) and _is_table_separator(kept_lines[i + 1]):
            tbl_block = [cur, kept_lines[i + 1]]
            i += 2
            while i < len(kept_lines) and "|" in kept_lines[i].strip() and kept_lines[i].strip():
                tbl_block.append(kept_lines[i])
                i += 1
            headers_norm = [_norm_tr_lower(h) for h in _split_md_table_row(tbl_block[0])]
            is_summary_kv_tbl = len(headers_norm) == 2 and any(
                k in headers_norm[0] for k in ("alan", "bilgi", "ozellik", "parametre", "kalem")
            )
            # Önceki satır tablo başlığıysa (ör. "### Atama Bilgileri") ve özet tablo düşüyorsa başlığı da kaldır
            if is_summary_kv_tbl and prose_count > 0:
                while no_table_lines and not no_table_lines[-1].strip():
                    no_table_lines.pop()
                if no_table_lines and re.match(r"^#{1,6}\s+", no_table_lines[-1].strip()):
                    no_table_lines.pop()
                continue
            if prose_count == 0:
                no_table_lines.extend(_convert_markdown_table_block_to_prose(tbl_block))
            continue
        no_table_lines.append(cur)
        i += 1

    # Sonda kalan imza / yetkili bloğunu (firma + yetkili adı + unvan + imza satırı) sağ alt imza alanına taşı
    sig_lines: list[str] = []
    body_lines = list(no_table_lines)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()

    sig_marker_idx: Optional[int] = None
    for idx in range(max(0, len(body_lines) - 8), len(body_lines)):
        s_norm = _norm_tr_lower(re.sub(r"[#*_:`.\-]+", " ", body_lines[idx]))
        if any(
            kw in s_norm
            for kw in (
                "yetkili imza",
                "saygilarimla",
                "bilgilerinize",
                "onaylayan",
                "imza kase",
            )
        ) or re.match(r"^imza\s*:?\s*$", s_norm) or re.match(r"^imza\s*:", body_lines[idx].strip(), flags=re.IGNORECASE):
            sig_marker_idx = idx
            break

    if sig_marker_idx is not None:
        # Eğer imza işaretinin hemen üzerinde boş satır olmadan firma/yetkili adı-unvanı yer alıyorsa
        # aynı imza paragraf bloğunu birlikte sağ alta taşı (en fazla 4 satır geriye).
        sig_start_idx = sig_marker_idx
        back_limit = max(0, sig_marker_idx - 4)
        while sig_start_idx > back_limit and body_lines[sig_start_idx - 1].strip():
            prev_line = body_lines[sig_start_idx - 1].strip()
            # Uzun bir düz cümle (paragraf) ise imza bloğuna katma; ancak A.Ş. / Ltd. Şti. gibi firma kısaltmaları imza bloğunda kalmalı
            ends_with_company_abbr = bool(
                re.search(
                    r"(?:A\.?\s*[ŞS]\.|Ltd\.?\s*[ŞS]ti\.?|Ltd\.|[ŞS]ti\.|Tic\.|San\.)$",
                    prev_line,
                    flags=re.IGNORECASE,
                )
            )
            if len(prev_line) > 95 or (prev_line.endswith(".") and not ends_with_company_abbr):
                break
            sig_start_idx -= 1

        raw_sig = body_lines[sig_start_idx:]
        body_lines = body_lines[:sig_start_idx]
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()
        if body_lines and re.match(r"^#{1,6}\s*(?:İmza|Yetkili\s*İmza|Onay)\s*$", body_lines[-1].strip(), flags=re.IGNORECASE):
            body_lines.pop()
        for sl in raw_sig:
            cleaned_sl = re.sub(r"^#+\s*", "", sl).replace("**", "").strip()
            if not cleaned_sl or re.fullmatch(r"[-_.…\s]+", cleaned_sl):
                continue
            # Asistan ürün adı imza bloğuna otomatik yazılmasın
            sl_norm = _norm_tr_lower(cleaned_sl)
            if any(bad in sl_norm for bad in ("istanbulzemin asistan", "istanbulzemin ai")):
                continue
            sig_lines.append(cleaned_sl)

    if not sig_lines:
        sig_lines = ["Yetkili İmza"]

    body_md = "\n".join(body_lines).strip()
    site_phrase = _extract_site_phrase(user_request)
    person_name = _extract_person_name_for_slug(user_request, "")
    if site_phrase:
        body_norm = _norm_tr_lower(body_md)
        site_norm = _norm_tr_lower(site_phrase)
        site_tokens = [t for t in site_norm.split() if t not in {"santiyesi", "projesi", "santiye", "proje"}]
        if site_tokens and not all(t in body_norm for t in site_tokens):
            tail_tok = site_tokens[-1]
            replaced = re.sub(
                rf"\b{re.escape(tail_tok)}\s+(?:[şs]antiyesi|[şs]antiye|projesi|proje)\b",
                site_phrase,
                body_md,
                flags=re.IGNORECASE,
            )
            if _norm_tr_lower(replaced) != body_norm:
                body_md = replaced
                body_norm = _norm_tr_lower(body_md)
        if site_tokens and not any(t in body_norm for t in site_tokens):
            if site_norm not in _norm_tr_lower(letter_subject):
                letter_subject = f"{site_phrase} – {letter_subject}"
            if person_name and _norm_tr_lower(person_name) not in body_norm:
                body_md = f"{site_phrase} için {person_name} adına yapılan görevlendirme aşağıda belirtilmiştir.\n\n{body_md}".strip()
            else:
                body_md = f"{site_phrase} kapsamında yapılan görevlendirme aşağıda belirtilmiştir.\n\n{body_md}".strip()
            body_norm = _norm_tr_lower(body_md)
    if person_name and _norm_tr_lower(person_name) not in _norm_tr_lower(body_md):
        body_md = f"Görevlendirilen Kişi: {person_name}\n\n{body_md}".strip()
    return {
        "date": letter_date,
        "subject": letter_subject,
        "body_markdown": body_md,
        "signature_lines": sig_lines[:5],
    }


def _extract_site_phrase(user_request: Optional[str]) -> str:
    """Kullanıcı isteğindeki '<Ad> Şantiyesi/Projesi' tam adını genel kurallarla ayıklar."""
    req = (user_request or "").strip()
    if not req:
        return ""
    m = re.search(
        r"\b([A-Za-zÇĞİÖŞÜçğıöşü0-9\-]+(?:\s+[A-Za-zÇĞİÖŞÜçğıöşü0-9\-]+){0,5})\s+(şantiyesi|santiyesi|projesi)\b",
        req,
        flags=re.IGNORECASE,
    )
    if not m:
        return ""
    raw_prefix = re.split(r"\b(?:adına|adina|için|icin|üzere|uzere|ile)\b", m.group(1), flags=re.IGNORECASE)[-1].strip()
    suffix_raw = m.group(2).strip().lower()
    prefix_tokens = [t for t in raw_prefix.split() if _norm_tr_lower(t) not in {"adina", "icin", "uzere", "ile", "ve"}]
    if not prefix_tokens:
        return ""
    fmt_tokens: list[str] = []
    for tok in prefix_tokens:
        if tok.isupper() and 2 <= len(tok) <= 6:
            fmt_tokens.append(tok)
        else:
            fmt_tokens.append(_tr_title_case(tok))
    suffix = "Şantiyesi" if "santiye" in _norm_tr_lower(suffix_raw) else "Projesi"
    return f"{' '.join(fmt_tokens)} {suffix}".strip()


def _filter_ungrounded_form_rows(
    lines: list[str],
    user_request: Optional[str],
    *,
    resolved_date_info: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> list[str]:
    """Harici kaynak olmadan üretilen formlarda kullanıcının vermediği sahte satırları ayıklar."""
    req_norm = _norm_tr_lower(user_request)
    if not req_norm:
        return lines
    dt = now or datetime.now()
    date_suppressed = bool((resolved_date_info or {}).get("date_suppressed"))
    include_doc_date = bool((resolved_date_info or {}).get("include_date"))
    resolved_doc_date = (resolved_date_info or {}).get("document_date")
    req_roots = {tok[:4] for tok in re.findall(r"[a-z0-9]+", req_norm) if len(tok) >= 3}
    always_blocked_keys = (
        "belge no",
        "evrak no",
        "dosya no",
        "sayi",
        "telefon",
        "e-posta",
        "eposta",
        "e posta",
        "adres",
        "t.c.",
        "kimlik",
        "baslangic",
        "bitis",
        "proje turu",
        "proje yeri",
        "proje durumu",
        "proje sorumlusu",
        "gorev alani",
        "kaynaklar",
        "destekleyen",
        "basari",
        "ekonomik",
        "teknik sorumlu",
        "mali sorumlu",
        "yurutmeyi",
        "sef adi",
        "sef unvani",
        "yetkili adi",
        "imza durumu",
        "onay durumu",
    )
    site_phrase = _extract_site_phrase(user_request)

    out: list[str] = []
    i = 0
    while i < len(lines):
        if "|" in lines[i] and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            tbl_lines = [lines[i], lines[i + 1]]
            j = i + 2
            while j < len(lines) and "|" in lines[j] and lines[j].strip():
                tbl_lines.append(lines[j])
                j += 1
            headers = _split_md_table_row(tbl_lines[0])
            if len(headers) == 2 and len(tbl_lines) >= 4:
                kept_rows: list[str] = []
                seen_pairs: set[str] = set()
                for row_ln in tbl_lines[2:]:
                    cells = _split_md_table_row(row_ln)
                    if len(cells) < 2:
                        continue
                    k_raw, v_raw = cells[0].strip(), _strip_code_date_expressions(cells[1]).strip()
                    k_norm = _norm_tr_lower(k_raw)
                    v_norm = _norm_tr_lower(v_raw)
                    is_doc_date_row = _is_document_date_label_norm(k_norm)
                    if is_doc_date_row:
                        if date_suppressed or not include_doc_date or not resolved_doc_date:
                            continue
                        v_raw = str(resolved_doc_date)
                        v_norm = _norm_tr_lower(v_raw)
                    is_content_date = any(
                        cw in k_norm for cw in ("baslama tarihi", "teslim tarihi", "teslimat tarihi")
                    )
                    if is_content_date and not v_raw:
                        continue
                    is_blocked_key = (not is_content_date) and any(bk in k_norm for bk in always_blocked_keys)
                    if is_blocked_key and not (v_norm and v_norm in req_norm):
                        continue
                    if site_phrase and any(sw in k_norm for sw in ("santiye", "proje")) and (
                        _norm_tr_lower(site_phrase) not in v_norm
                    ):
                        site_tokens = [
                            t for t in _norm_tr_lower(site_phrase).split() if t not in {"santiyesi", "projesi"}
                        ]
                        if site_tokens and site_tokens[-1] in v_norm:
                            v_raw = site_phrase
                            v_norm = _norm_tr_lower(v_raw)

                    has_fake_contact = "@" in v_raw or bool(re.search(r"\+?90\s*\(?\d{3}\)?", v_raw))
                    if has_fake_contact and v_norm not in req_norm:
                        continue

                    val_tokens = [t for t in re.findall(r"[a-z0-9]+", v_norm) if len(t) >= 3]
                    grounded_in_req = any(t[:4] in req_roots for t in val_tokens)
                    if not (is_doc_date_row or is_content_date or grounded_in_req or v_raw in {"...", "—", "-", "Taslak"}):
                        continue
                    dedup_key = f"{k_norm}:{v_norm}"
                    if dedup_key in seen_pairs:
                        continue
                    seen_pairs.add(dedup_key)
                    kept_rows.append(f"| {k_raw} | {v_raw} |")
                if len(kept_rows) >= 2:
                    out.extend([tbl_lines[0], tbl_lines[1], *kept_rows])
                    i = j
                    continue
            out.extend(tbl_lines)
            i = j
            continue
        out.append(lines[i])
        i += 1
    return out


def _prepare_form_markdown(
    markdown_text: str,
    user_request: Optional[str],
    *,
    has_external_sources: bool = False,
    resolved_date_info: Optional[dict[str, Any]] = None,
    now: Optional[datetime] = None,
) -> str:
    """Form düzeninde düz anahtar-değer listelerini tabloya dönüştürür ve doğrulanmamış iddiaları temizler."""
    cleaned = _strip_unverified_draft_claims((markdown_text or "").replace("\r\n", "\n"), user_request)
    if (resolved_date_info or {}).get("date_suppressed"):
        cleaned = _strip_document_date_lines(cleaned)
    lines = cleaned.split("\n")
    has_table = any(
        "|" in lines[i] and i + 1 < len(lines) and _is_table_separator(lines[i + 1])
        for i in range(len(lines) - 1)
    )
    if has_table:
        if not has_external_sources:
            lines = _filter_ungrounded_form_rows(
                lines,
                user_request,
                resolved_date_info=resolved_date_info,
                now=now,
            )
        return "\n".join(lines)

    kv_rows: list[tuple[str, str]] = []
    other_lines: list[str] = []
    for ln in lines:
        s = ln.strip()
        m_kv = re.match(r"^(?:[-*]\s+)?\*{0,2}([^:*|\n]{2,45}?)\*{0,2}\s*:\s*\*{0,2}(.+?)\*{0,2}$", s)
        if m_kv and not s.startswith("#") and not s.lower().startswith("http"):
            k = m_kv.group(1).strip(" -*")
            v = m_kv.group(2).strip()
            if k and v and _norm_tr_lower(k) not in {"not", "aciklama"}:
                if (resolved_date_info or {}).get("date_suppressed") and _is_document_date_label_norm(_norm_tr_lower(k)):
                    continue
                kv_rows.append((k, v))
                continue
        other_lines.append(ln)

    if len(kv_rows) >= 2:
        tbl = ["| Bilgi Alanı | Değer / Açıklama |", "|---|---|"] + [f"| {k} | {v} |" for k, v in kv_rows]
        if not has_external_sources:
            tbl = _filter_ungrounded_form_rows(
                tbl,
                user_request,
                resolved_date_info=resolved_date_info,
                now=now,
            )
        rest = "\n".join(other_lines).strip()
        return "\n".join(tbl) + ("\n\n" + rest if rest else "")
    return cleaned


def _dedupe_leading_heading(markdown_text: str, title: str) -> tuple[str, str]:
    """İçeriğin ilk satırı başlıkla aynıysa veya istem cümlesi yerine gerçek başlık içeriyorsa tekilleştirir."""
    clean_title = (title or "").strip()
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    first_idx: Optional[int] = None
    for idx, ln in enumerate(lines):
        if ln.strip():
            first_idx = idx
            break
    if first_idx is None:
        return clean_title, markdown_text

    m = re.match(r"^(#{1,6})\s+(.+?)\s*$", lines[first_idx].strip())
    if not m:
        return clean_title, markdown_text

    heading_text = re.sub(r"\s+#+\s*$", "", m.group(2)).strip()
    if not heading_text:
        return clean_title, markdown_text

    norm_h = re.sub(r"[^a-z0-9]+", " ", _norm_tr_lower(heading_text)).strip()
    norm_t = re.sub(r"[^a-z0-9]+", " ", _norm_tr_lower(clean_title)).strip()

    strip_idx = int(first_idx)

    def _strip_heading() -> str:
        remaining = lines[:strip_idx] + lines[strip_idx + 1 :]
        while remaining and not remaining[0].strip():
            remaining.pop(0)
        return "\n".join(remaining)

    if norm_h and norm_t and (norm_h == norm_t or norm_h in norm_t or norm_t in norm_h):
        chosen = heading_text if (_looks_like_prompt_command(clean_title) and not _looks_like_prompt_command(heading_text)) else clean_title
        return chosen, _strip_heading()

    if _looks_like_prompt_command(clean_title) and not _looks_like_prompt_command(heading_text):
        return heading_text, _strip_heading()

    if clean_title in {"", "İstanbulzemin AI Raporu", "Araştırma Yanıtı"}:
        return heading_text, _strip_heading()

    return clean_title, markdown_text


def derive_clean_pdf_title(
    markdown_text: str,
    user_request: Optional[str] = None,
    fallback_title: str = "Belge",
) -> str:
    """Markdown içeriğinin ilk başlığından veya kullanıcı isteminden temiz belge başlığı üretir."""
    for ln in (markdown_text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*$", s)
        if m:
            candidate = re.sub(r"\s+#+\s*$", "", m.group(2)).strip()
            if candidate and not _looks_like_prompt_command(candidate):
                return candidate[:120]
        break

    raw = (user_request or "").strip()
    if raw:
        cleaned = re.sub(
            r"[\s,;:.–-]*(?:pdf\s*(?:yap|ver|oluştur|olarak\s*(?:ver|oluştur|hazırla|kaydet)|'e\s*çevir|e\s*çevir)|bunu\s*pdf\s*(?:olarak\s*)?(?:ver|yap)|masaüstüne\s*kaydet)\b.*$",
            "",
            raw,
            flags=re.IGNORECASE,
        ).strip()
        cleaned = re.sub(
            r"[\s,;:.–-]*(?:hazırla|oluştur|yaz)\s*$",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip(" ,;:.–-")
        if cleaned:
            return cleaned[:100]

    return (fallback_title or "Belge").strip()


def _extract_exec_summary_defaults(
    markdown_text: str,
    warnings: list[str],
    coverage: Optional[dict[str, Any]],
    *,
    has_archive_sources: bool = False,
    has_web_sources: bool = False,
) -> dict[str, Any]:
    plain_lines = [
        re.sub(r"[#>*`|]+", " ", ln).strip()
        for ln in (markdown_text or "").splitlines()
        if ln.strip() and not _is_table_separator(ln)
    ]
    findings = [ln for ln in plain_lines if len(ln) >= 12][:4]
    gaps = list(warnings)
    if isinstance(coverage, dict) and coverage.get("missing_evidence") and not gaps:
        gaps.append("Arşivde ilgili soru için eksiksiz kanıt bulunamadı; kapsam kısmi işaretlendi.")
    if isinstance(coverage, dict) and coverage.get("truncated"):
        gaps.append("Yanıt/akış kesintiye uğradı; kapsam tam değil.")
    if has_archive_sources:
        purpose = "Kurum arşivi ve ekli kaynak kayıtlarına dayanarak yapılandırılmış rapor sunmak."
    elif has_web_sources:
        purpose = "İnternet kaynaklarına dayanarak yapılandırılmış özet rapor sunmak."
    else:
        purpose = "Kullanıcı isteği doğrultusunda yapılandırılmış rapor sunmak (arşiv kaynak doğrulaması yapılmamıştır)."
    return {
        "purpose": purpose,
        "findings": findings or ["İlgili bulgular aşağıda sunulmuştur."],
        "gaps": gaps or ["Belirlenen ek eksik veya çelişki kaydı yok."],
    }


def _stamp_headers_footers_and_prune(
    pdf_path: Path,
    *,
    report_title: str,
    task_id: Optional[str],
    version_label: str,
    date_str: Optional[str],
    ttf_path: Optional[Path],
    stamp_corporate: bool = True,
    stamp_page_numbers: bool = True,
) -> int:
    """Boş taşma sayfalarını temizler; kurumsal düzende şerit ve sayfa no, sade düzende isteğe bağlı yalın sayfa no basar."""
    doc = pymupdf.open(str(pdf_path))
    try:
        # İçeriksiz (metin/çizim/görsel bulunmayan) boş taşma sayfalarını sil
        to_delete = [
            idx
            for idx in range(len(doc))
            if not (doc[idx].get_text("text") or "").strip()
            and not doc[idx].get_drawings()
            and not doc[idx].get_images(full=False)
        ]
        for idx in reversed(to_delete):
            if len(doc) > 1:
                doc.delete_page(idx)

        total_pages = len(doc)
        font_name = "helv"
        font_file = str(ttf_path) if (ttf_path and ttf_path.exists()) else None
        short_title = (report_title[:68] + "…") if len(report_title) > 69 else report_title
        task_tag = f"Görev: {task_id}" if task_id else "Görev: —"
        footer_left_text = f"Kurumsal Rapor Çıktısı · {date_str}" if date_str else "Kurumsal Rapor Çıktısı"

        should_stamp_pages = stamp_corporate or (stamp_page_numbers and total_pages > 1)
        if should_stamp_pages:
            for page_idx in range(1, total_pages + 1):
                page = doc[page_idx - 1]
                rect = page.rect
                w, h = rect.width, rect.height
                if font_file:
                    page.insert_font(fontname="izsans", fontfile=font_file)
                    font_name = "izsans"

                if stamp_corporate:
                    # Üst kurumsal şerit
                    page.draw_line((42, 30), (w - 42, 30), color=(0.76, 0.83, 0.79), width=0.7)
                    page.insert_text(
                        (42, 24),
                        f"İSTANBULZEMİN AI · {short_title}",
                        fontsize=7.6,
                        fontname=font_name,
                        color=(0.21, 0.32, 0.28),
                    )
                    page.insert_text(
                        (w - 190, 24),
                        f"{task_tag} · {version_label}",
                        fontsize=7.6,
                        fontname=font_name,
                        color=(0.35, 0.44, 0.40),
                    )

                    # Alt bilgi ve sayfa numarası
                    page.draw_line((42, h - 32), (w - 42, h - 32), color=(0.76, 0.83, 0.79), width=0.7)
                    page.insert_text(
                        (42, h - 20),
                        footer_left_text,
                        fontsize=7.6,
                        fontname=font_name,
                        color=(0.38, 0.45, 0.43),
                    )
                    page.insert_text(
                        (w - 115, h - 20),
                        f"Sayfa {page_idx} / {total_pages}",
                        fontsize=8.0,
                        fontname=font_name,
                        color=(0.12, 0.30, 0.25),
                    )
                else:
                    # Sade çok sayfalı belgede yalnızca yalın sayfa numarası
                    page.insert_text(
                        (w - 108, h - 18),
                        f"Sayfa {page_idx} / {total_pages}",
                        fontsize=8.0,
                        fontname=font_name,
                        color=(0.40, 0.46, 0.44),
                    )

        tmp_out = pdf_path.with_suffix(".stamped.pdf")
        doc.save(str(tmp_out), garbage=4, deflate=True)
    finally:
        doc.close()

    shutil.move(str(tmp_out), str(pdf_path))
    return total_pages


def render_pdf_pages_to_images(
    pdf_path: Path | str,
    output_dir: Path | str,
    *,
    dpi: int = 120,
) -> list[Path]:
    """Kabul denetimi için PDF'in her sayfasını PNG görüntüsüne dönüştürür (§12.1)."""
    src = Path(pdf_path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    images: list[Path] = []
    doc = pymupdf.open(str(src))
    try:
        for i in range(1, len(doc) + 1):
            page = doc[i - 1]
            pix = page.get_pixmap(dpi=dpi)
            img_path = out_dir / f"{src.stem}_page_{i:02d}.png"
            pix.save(str(img_path))
            images.append(img_path)
    finally:
        doc.close()
    return images


def _find_pdf_text_overlaps(page: pymupdf.Page, limit: int = 8) -> list[tuple[str, str]]:
    spans: list[tuple[pymupdf.Rect, str]] = []
    flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            direction = line.get("dir", (1, 0))
            if abs(direction[1]) > 0.05:
                continue
            for span in line["spans"]:
                text = " ".join(span["text"].split())
                box = pymupdf.Rect(span["bbox"])
                if text and box.width > 0 and box.height > 0:
                    spans.append((box, text))

    found: list[tuple[str, str]] = []
    active: list[tuple[pymupdf.Rect, str]] = []
    for box, text in sorted(spans, key=lambda item: (item[0].y0, item[0].x0)):
        active = [(other, other_text) for other, other_text in active if other.y1 > box.y0]
        for other, other_text in active:
            overlap = box & other
            if (
                overlap.width < max(3, 0.25 * min(box.width, other.width))
                or overlap.height < 0.65 * min(box.height, other.height)
            ):
                continue
            # Identical overprinting at the same position can be used to simulate a bolder weight.
            if text == other_text and abs(box.x0 - other.x0) < 1 and abs(box.y0 - other.y0) < 1:
                continue
            found.append((other_text[:55], text[:55]))
            if len(found) == limit:
                return found
        active.append((box, text))
    return found


def inspect_pdf_visual_layout(
    pdf_path: Path | str,
    *,
    render_dir: Optional[Path | str] = None,
    margin_x: float = 36.0,
    margin_y: float = 14.0,
    require_page_numbers: bool = True,
    check_text_overlap: bool = False,
) -> dict[str, Any]:
    """PDF sayfalarını boşluk, taşma, sayfa numarası ve isteğe bağlı metin çakışması için denetler."""
    src = Path(pdf_path)
    doc = pymupdf.open(str(src))
    issues: list[str] = []
    page_summaries: list[dict[str, Any]] = []
    try:
        for idx in range(1, len(doc) + 1):
            page = doc[idx - 1]
            rect = page.rect
            text = (page.get_text("text") or "").strip()
            if not text:
                issues.append(f"Sayfa {idx}: boş taşma sayfası tespit edildi.")
            blocks = page.get_text("blocks") or []
            overflow_blocks = 0
            for blk in blocks:
                x0, y0, x1, y1, btxt = blk[0], blk[1], blk[2], blk[3], str(blk[4] or "").strip()
                if not btxt:
                    continue
                if x0 < -2 or x1 > rect.width + 2 or y0 < -2 or y1 > rect.height + 2:
                    overflow_blocks += 1
                    issues.append(f"Sayfa {idx}: içerik sayfa sınırının dışına taşıyor ({x1:.1f}>{rect.width:.1f}).")
            if check_text_overlap:
                for left, right in _find_pdf_text_overlaps(page):
                    issues.append(f"Sayfa {idx}: metin çakışması: «{left}» ile «{right}» üst üste geliyor.")
            has_page_num = f"Sayfa {idx} / {len(doc)}" in text
            if require_page_numbers and not has_page_num:
                issues.append(f"Sayfa {idx}: alt bilgi sayfa numarası eksik.")
            page_summaries.append(
                {
                    "page": idx,
                    "width": round(rect.width, 1),
                    "height": round(rect.height, 1),
                    "orientation": "landscape" if rect.width > rect.height else "portrait",
                    "text_chars": len(text),
                    "overflow_blocks": overflow_blocks,
                    "has_page_number": has_page_num,
                }
            )
    finally:
        doc.close()

    image_paths: list[str] = []
    if render_dir is not None:
        imgs = render_pdf_pages_to_images(src, render_dir)
        image_paths = [str(p) for p in imgs]

    return {
        "valid_layout": len(issues) == 0,
        "page_count": len(page_summaries),
        "issues": issues,
        "pages": page_summaries,
        "rendered_images": image_paths,
    }


class PdfExportResult(dict):
    """PDF dışa aktarım sonucunu hem sözlük (`dict`) hem de `os.PathLike` olarak kullanılabilir kılar."""

    def __fspath__(self) -> str:
        return str(self.get("file_path") or "")


class PdfExportService:
    """Markdown yanıtları kurumsal A4 PDF dosyasına dönüştürür."""

    def __init__(
        self,
        export_dir: Optional[Path] = None,
        desktop_dir: Optional[Path] = None,
    ) -> None:
        default_exp = os.environ.get("IZ_EXPORT_DIR") or os.environ.get("IZ_OUTPUT_DIR") or os.getcwd()
        self.export_dir = Path(export_dir) if export_dir is not None else Path(default_exp)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        default_desk = Path(os.environ["IZ_DESKTOP_DIR"]) if os.environ.get("IZ_DESKTOP_DIR") else None
        self.desktop_dir = (
            Path(desktop_dir)
            if desktop_dir is not None
            else (default_desk if default_desk is not None else resolve_user_desktop_dir())
        )

    def export_pdf(
        self,
        title: str = "Belge",
        markdown_text: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Model betiklerinde sık kullanılan `export_pdf` / `create_pdf` çağrılarını `export_markdown_to_pdf`'e yönlendirir."""
        eff_md = (
            markdown_text
            or str(kwargs.pop("content", "") or kwargs.pop("text", "") or kwargs.pop("body", "") or "")
        )
        out_path = kwargs.pop("output_path", None) or kwargs.pop("path", None)
        if out_path and not kwargs.get("file_name"):
            kwargs["file_name"] = Path(str(out_path)).stem
        res = self.export_markdown_to_pdf(title=title, markdown_text=eff_md, **kwargs)
        if out_path:
            target_p = Path(str(out_path))
            src_p = Path(str(res.get("file_path") or ""))
            if src_p.exists() and target_p.resolve() != src_p.resolve():
                target_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_p, target_p)
        return res

    create_pdf = export_pdf
    generate_pdf = export_pdf

    def resolve_export_path(self, export_id: str) -> Optional[Path]:
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.pdf", export_id or ""):
            return None
        candidate = (self.export_dir / export_id).resolve()
        try:
            candidate.relative_to(self.export_dir.resolve())
        except ValueError:
            return None
        return candidate if candidate.exists() and candidate.is_file() else None

    def _unique_desktop_target(self, base_name: str) -> Path:
        from services.atomic_file_delivery import atomic_reserve_destination

        return atomic_reserve_destination(self.desktop_dir, f"{base_name}.pdf")

    def export_markdown_to_pdf(
        self,
        title: str,
        markdown_text: str,
        save_to_desktop: bool = False,
        subtitle: str = "İstanbulzemin AI · Kurumsal Rapor Çıktısı",
        status: str = "completed",
        warnings: Optional[list[str]] = None,
        coverage: Optional[dict[str, Any]] = None,
        calculations: Optional[list[dict[str, Any]]] = None,
        *,
        project_name: Optional[str] = None,
        version_label: str = "v1.0",
        task_id: Optional[str] = None,
        citations: Optional[Sequence[dict[str, Any]]] = None,
        exec_summary: Optional[dict[str, Any]] = None,
        methodology: Optional[str] = None,
        filters: Optional[Sequence[str]] = None,
        units: Optional[Sequence[str]] = None,
        appendices: Optional[Sequence[Any]] = None,
        landscape_wide_tables: bool = True,
        repeat_table_headers: bool = True,
        corporate_template: Optional[bool] = None,
        layout_mode: Optional[str] = None,
        document_type: Optional[str] = None,
        file_name: Optional[str] = None,
        user_request: Optional[str] = None,
        headerless: Optional[bool] = None,
        table_only: Optional[bool] = None,
        compact_single_page: Optional[bool] = None,
        include_sources: Optional[bool] = None,
        enforce_verified: bool = False,
        official_letter_date: Optional[str] = None,
        form_template_requires_date: Optional[bool] = None,
        document_language: Optional[str] = None,
        include_signature: Optional[bool] = None,
        suppress_document_date: Optional[bool] = None,
        now: Optional[datetime] = None,
    ) -> dict[str, Any]:
        eff_now = now or datetime.now()
        eff_user_request = user_request if user_request is not None else (os.environ.get("IZ_USER_REQUEST") or None)
        env_doc_type = _norm_tr_lower(os.environ.get("IZ_PDF_DOCUMENT_TYPE"))
        prefs = detect_pdf_layout_preferences(eff_user_request, title or "")

        eff_lang_norm = _norm_tr_lower(document_language)
        is_english_doc = eff_lang_norm in {"en", "eng", "english", "ingilizce"}
        date_label_text = "Date" if is_english_doc else "Tarih"
        subject_label_text = "Subject" if is_english_doc else "Konu"
        html_lang = "en" if is_english_doc else "tr"

        eff_table_only = prefs["table_only"] if table_only is None else bool(table_only)
        eff_headerless = prefs["headerless"] if headerless is None else bool(headerless)
        eff_compact = prefs["compact_single_page"] if compact_single_page is None else bool(compact_single_page)
        eff_include_sources = True if include_sources is None else bool(include_sources)

        raw_mode = _norm_tr_lower(document_type or layout_mode)
        has_explicit_corp_meta = any(
            x is not None and bool(x)
            for x in (project_name, exec_summary, methodology, filters, units, appendices)
        )

        if eff_table_only:
            resolved_layout_mode = "plain"
        elif raw_mode in {"corporate", "kurumsal", "report"} or corporate_template is True:
            resolved_layout_mode = "corporate"
        elif raw_mode in {"official_letter", "resmi_yazi", "resmi_yazisma", "atama_yazisi", "gorevlendirme_yazisi"}:
            resolved_layout_mode = "official_letter"
        elif raw_mode in {"form", "table_form", "tablo_form", "atama_formu"}:
            resolved_layout_mode = "form"
        elif raw_mode in {"plain", "sade", "simple"}:
            resolved_layout_mode = "plain"
        elif prefs["plain_explicit"] or eff_headerless:
            resolved_layout_mode = "plain"
        elif prefs["corporate_explicit"] and corporate_template is not False:
            resolved_layout_mode = "corporate"
        elif prefs["form_explicit"]:
            resolved_layout_mode = "form"
        elif prefs["official_letter_explicit"]:
            resolved_layout_mode = "official_letter"
        elif env_doc_type in {"official_letter", "form"}:
            resolved_layout_mode = env_doc_type
        elif env_doc_type == "corporate" and corporate_template is not False:
            resolved_layout_mode = "corporate"
        elif (has_explicit_corp_meta or enforce_verified) and corporate_template is not False:
            resolved_layout_mode = "corporate"
        else:
            resolved_layout_mode = "plain"

        is_corporate = resolved_layout_mode == "corporate"
        is_official_letter = resolved_layout_mode == "official_letter"
        is_form = resolved_layout_mode == "form"
        resolved_document_type = (
            "table_only"
            if eff_table_only
            else ("list" if (resolved_layout_mode == "plain" and prefs["list_explicit"]) else resolved_layout_mode)
        )

        # Tüm PDF yolları için tek kaynaklı, doğrulanmış tarih sonucu
        date_info = resolve_pdf_document_date(
            eff_user_request,
            document_type=resolved_document_type,
            explicit_date=None if suppress_document_date is True else official_letter_date,
            markdown_text=markdown_text,
            form_template_requires_date=form_template_requires_date,
            now=eff_now,
        )
        if suppress_document_date is True:
            date_info = {
                **date_info,
                "include_date": False,
                "document_date": None,
                "document_date_source": "suppressed",
                "date_suppressed": True,
            }
        include_doc_date = bool(date_info["include_date"] and date_info["document_date"])
        resolved_doc_date: Optional[str] = str(date_info["document_date"]) if include_doc_date else None

        raw_title = (title or ("İstanbulzemin AI Raporu" if is_corporate else "Belge")).strip()
        letter_parts: Optional[dict[str, Any]] = None

        if eff_table_only:
            clean_title = raw_title
            eff_markdown = _strip_code_date_expressions(_extract_markdown_tables_only(markdown_text))
            if date_info["date_suppressed"]:
                eff_markdown = _strip_document_date_lines(eff_markdown)
            slug = sanitize_pdf_filename(file_name or clean_title)
        elif is_official_letter:
            clean_title, auto_slug = _derive_official_letter_titles(
                markdown_text,
                eff_user_request,
                raw_title,
                is_form=False,
            )
            slug = sanitize_pdf_filename(file_name) if file_name else auto_slug
            letter_parts = _prepare_official_letter_parts(
                markdown_text,
                clean_title,
                eff_user_request,
                resolved_date_info=date_info,
            )
            eff_markdown = letter_parts["body_markdown"]
        elif is_form:
            clean_title, auto_slug = _derive_official_letter_titles(
                markdown_text,
                eff_user_request,
                raw_title,
                is_form=True,
            )
            slug = sanitize_pdf_filename(file_name) if file_name else auto_slug
            _, stripped_md = _dedupe_leading_heading(markdown_text, clean_title)
            eff_markdown = _prepare_form_markdown(
                stripped_md,
                eff_user_request,
                has_external_sources=bool(citations),
                resolved_date_info=date_info,
                now=eff_now,
            )
        else:
            clean_title, eff_markdown = _dedupe_leading_heading(markdown_text, raw_title)
            eff_markdown = _strip_code_date_expressions(eff_markdown)
            if date_info["date_suppressed"]:
                eff_markdown = _strip_document_date_lines(eff_markdown)
            if _looks_like_prompt_command(clean_title):
                clean_title = derive_clean_pdf_title(
                    eff_markdown,
                    user_request=eff_user_request or clean_title,
                    fallback_title=clean_title,
                )
            if not clean_title:
                clean_title = raw_title
            slug = sanitize_pdf_filename(file_name or clean_title)

        if include_signature is False and eff_markdown:
            md_lines = eff_markdown.replace("\r\n", "\n").split("\n")
            while md_lines and not md_lines[-1].strip():
                md_lines.pop()
            trimmed = True
            while trimmed and md_lines:
                trimmed = False
                tail_norm = _norm_tr_lower(re.sub(r"[#*_:`.\-]+", " ", md_lines[-1])).strip()
                if (
                    not tail_norm
                    or tail_norm in {"imza", "yetkili imza", "signature", "authorized signature", "onay", "imza kase"}
                    or re.match(r"^(?:imza|yetkili imza|signature|authorized signature)\b", tail_norm)
                ):
                    md_lines.pop()
                    trimmed = True
                    while md_lines and not md_lines[-1].strip():
                        md_lines.pop()
            eff_markdown = "\n".join(md_lines).strip()

        stamp = eff_now.strftime("%Y%m%d_%H%M%S")
        export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}.pdf"
        pdf_path = self.export_dir / export_id

        font_archive, font_rules, font_family, ttf_path = _build_font_archive()
        date_str: Optional[str] = resolved_doc_date
        css_block = _base_css(font_rules, font_family)

        norm_status = str(status or "completed").strip().lower()
        clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]
        clean_calcs = [
            dict(c)
            for c in (calculations or [])
            if isinstance(c, dict) and str(c.get("operation") or "").upper() != "PYTHON_EXEC"
        ]
        norm_sources = normalize_manifest_sources(citations)
        has_archive_sources = any(s.get("source_type") != "web" for s in norm_sources)
        has_web_sources = any(s.get("source_type") == "web" for s in norm_sources)
        cov_ktype = str(coverage.get("knowledge_type") or "").strip().lower() if isinstance(coverage, dict) else ""
        has_real_verification_evidence = bool(
            norm_sources or clean_calcs or cov_ktype in {"archive", "attached", "web", "mixed"}
        )

        completed_label = (
            "Doğrulandı / Tamamlandı"
            if has_real_verification_evidence
            else "Tamamlandı (Harici Kaynak Doğrulaması Yok)"
        )
        status_labels = {
            "completed": (completed_label, "#e8f5e9", "#137333", "#b9dec0"),
            "partial": ("Doğrulanmadı — Kısmi / Eksik Kanıt", "#fef7e0", "#9a5b00", "#ebd38c"),
            "failed": ("Doğrulanmadı — Başarısız / Hata", "#fce8e6", "#a50e0e", "#ebb5b0"),
            "cancelled": ("İptal Edildi — Nihai Rapor Değil", "#fce8e6", "#a50e0e", "#ebb5b0"),
            "needs_clarification": ("Doğrulanmadı — Açıklama Gerekli", "#edf3fb", "#1d4e89", "#b7cde8"),
        }
        st_label, st_bg, st_fg, st_bd = status_labels.get(norm_status, status_labels["partial"])
        eff_task_id = task_id or (coverage.get("task_id") if isinstance(coverage, dict) else None) or "—"
        eff_project = (project_name or "İstanbulzemin Kurumsal Arşiv Analizi").strip()

        cov_text = "Belirtilmedi"
        if cov_ktype:
            ktype_map = {
                "archive": "Arşiv Kanıtlı",
                "attached": "Ekli Dosya Kanıtlı",
                "general": "Genel Bilgi",
                "web": "Web Kaynaklı",
                "mixed": "Arşiv + Web",
            }
            cov_text = ktype_map.get(cov_ktype, cov_ktype)
        prov_used = str(coverage.get("provider_used") or "").strip() if isinstance(coverage, dict) else ""
        prov_row_html = (
            f"<tr><td class='meta-key' style='width:16%'>Sağlayıcı</td>"
            f"<td class='meta-val' colspan='3'>{html.escape(prov_used)}</td></tr>"
            if prov_used
            else ""
        )

        if eff_table_only or eff_headerless:
            header_html = ""
        elif is_official_letter and letter_parts is not None:
            letter_date_html = (
                f"<div class='letter-top-date'>{date_label_text}: {html.escape(letter_parts['date'])}</div>"
                if letter_parts.get("date")
                else ""
            )
            header_html = (
                f"{letter_date_html}"
                f"<h1 class='letter-doc-title'>{html.escape(clean_title)}</h1>"
                f"<div class='letter-subject'><strong>{subject_label_text}:</strong> {html.escape(letter_parts['subject'])}</div>"
            )
        elif is_form:
            form_kicker = (
                "GÖREVLENDİRME / ATAMA FORMU"
                if any(k in _norm_tr_lower(clean_title) for k in ("atama", "gorevlendirme"))
                else ("INFORMATION FORM" if is_english_doc else "BİLGİ FORMU")
            )
            form_date_html = ""
            if include_doc_date and resolved_doc_date:
                # Tabloda zaten aynı tarih varsa başlıkta ikinci kez tekrarlama
                if resolved_doc_date not in eff_markdown:
                    form_date_html = f"<div class='form-date'>{date_label_text}: {html.escape(resolved_doc_date)}</div>"
            header_html = (
                f"<div class='form-header'>"
                f"<div class='form-kicker'>{form_kicker}</div>"
                f"<h1 class='form-doc-title'>{html.escape(clean_title)}</h1>"
                f"{form_date_html}"
                f"</div>"
            )
        elif is_corporate:
            if include_doc_date and date_str:
                first_meta_row = (
                    f'<tr>'
                    f'<td class="meta-key" style="width:16%">{"Project" if is_english_doc else "Proje"}</td>'
                    f'<td class="meta-val" style="width:34%">{_inline_markdown_to_html(eff_project, soft_wrap=True)}</td>'
                    f'<td class="meta-key" style="width:16%">{date_label_text}</td>'
                    f'<td class="meta-val" style="width:34%">{html.escape(date_str)}</td>'
                    f'</tr>'
                )
            else:
                first_meta_row = (
                    f'<tr>'
                    f'<td class="meta-key" style="width:16%">{"Project" if is_english_doc else "Proje"}</td>'
                    f'<td class="meta-val" colspan="3">{_inline_markdown_to_html(eff_project, soft_wrap=True)}</td>'
                    f'</tr>'
                )
            header_html = f"""
            <div class="doc-header">
              <div class="doc-kicker">{html.escape(subtitle)}</div>
              <div class="doc-title">{html.escape(clean_title)}</div>
              <table class="meta-grid">
                {first_meta_row}
                <tr>
                  <td class="meta-key" style="width:16%">Sürüm</td><td class="meta-val" style="width:34%">{html.escape(version_label)}</td>
                  <td class="meta-key" style="width:16%">Görev Kimliği</td><td class="meta-val" style="width:34%"><code style="font-size:8pt">{html.escape(_add_soft_wrap_breaks(str(eff_task_id)))}</code></td>
                </tr>
                <tr>
                  <td class="meta-key" style="width:16%">Kapsam</td><td class="meta-val" style="width:34%">{html.escape(cov_text)}</td>
                  <td class="meta-key" style="width:16%">Doğrulama</td><td class="meta-val" style="width:34%;color:{st_fg};font-weight:700;">{html.escape(st_label)}</td>
                </tr>
                {prov_row_html}
              </table>
            </div>
            """
        else:
            plain_date_html = (
                f"<div class='form-date'>{date_label_text}: {html.escape(resolved_doc_date)}</div>"
                if (include_doc_date and resolved_doc_date and resolved_doc_date not in eff_markdown)
                else ""
            )
            header_html = (
                f"<div class='plain-header'>"
                f"<h1 class='plain-doc-title'>{html.escape(clean_title)}</h1>"
                f"{plain_date_html}"
                f"</div>"
            )

        status_banner_html = ""
        if not eff_table_only and not is_official_letter and (norm_status != "completed" or clean_warnings):
            warn_items = "".join(f"<li>{html.escape(w)}</li>" for w in clean_warnings)
            warn_list_html = f"<ul class='status-warn-list'>{warn_items}</ul>" if warn_items else ""
            status_banner_html = (
                f"<div class='status-callout' style='background:{st_bg};color:{st_fg};border:1px solid {st_bd};'>"
                f"<strong>Doğrulama ve Yanıt Durumu: {html.escape(st_label)}</strong>"
                f"{warn_list_html}"
                f"</div>"
            )

        exec_html = ""
        if is_corporate and not eff_table_only:
            summary_data = dict(
                exec_summary
                or _extract_exec_summary_defaults(
                    eff_markdown,
                    clean_warnings,
                    coverage,
                    has_archive_sources=has_archive_sources,
                    has_web_sources=has_web_sources,
                )
            )
            purpose_txt = html.escape(str(summary_data.get("purpose") or ""))
            findings_li = "".join(
                f"<li>{_inline_markdown_to_html(str(x), soft_wrap=True)}</li>" for x in (summary_data.get("findings") or [])[:5]
            )
            gaps_li = "".join(
                f"<li>{html.escape(str(x))}</li>" for x in (summary_data.get("gaps") or [])[:5]
            )
            exec_html = f"""
            <div class="summary-card">
              <h3>1. Yönetici Özeti</h3>
              <p><strong>Amaç:</strong> {purpose_txt}</p>
              <p><strong>Temel Bulgular:</strong></p><ul>{findings_li}</ul>
              <p><strong>Kapsam ve Eksikler:</strong></p><ul>{gaps_li}</ul>
            </div>
            """

        eff_repeat_headers = bool(repeat_table_headers and not eff_compact and not is_official_letter)
        body_segments = markdown_to_html_segments(
            eff_markdown,
            landscape_wide_tables=(landscape_wide_tables and not is_official_letter),
            repeat_table_headers=eff_repeat_headers,
        )
        if not body_segments:
            body_segments = [{"orientation": "portrait", "html": "<p>İçerik bulunmuyor.</p>"}]

        # Hesaplama yöntemi, birimler ve filtreler (§12.1 — yalnızca gerçekte uygulanan verilerle)
        calc_section_html = ""
        clean_filters = [str(f).strip() for f in (filters or []) if str(f).strip()]
        clean_units = [str(u).strip() for u in (units or []) if str(u).strip()]
        if not eff_table_only and not is_official_letter:
            calc_rows = []
            for c in clean_calcs[:20]:
                op = html.escape(str(c.get("operation") or "HESAP"))
                expr = html.escape(str(c.get("expression") or ""))
                res_val = _inline_markdown_to_html(str(c.get("result") or c.get("formatted_result") or ""), soft_wrap=True)
                unit_lbl = html.escape(str(c.get("unit") or "—"))
                ver_lbl = "Doğrulandı" if c.get("verified", True) else "Doğrulanmadı"
                calc_rows.append(
                    f"<tr><td>{op}</td><td><code>{expr}</code></td><td class='num-cell'><strong>{res_val}</strong></td>"
                    f"<td>{unit_lbl}</td><td>{ver_lbl}</td></tr>"
                )
            if is_corporate:
                if methodology:
                    eff_method_text = methodology
                elif calc_rows:
                    eff_method_text = "Kayıtlı sayısal hesaplama adımları üzerinden üretilmiştir."
                else:
                    eff_method_text = "Bu belgede ayrıca otomatik hesaplama veya Excel formül denetimi uygulanmamıştır."
                method_p = f"<p><strong>Hesaplama Yöntemi:</strong> {html.escape(eff_method_text)}</p>"
                unit_p = (
                    f"<p><strong>Birimler ve Filtreler:</strong> "
                    f"Birimler: {html.escape(', '.join(clean_units) if clean_units else 'Belirtilmedi')} · "
                    f"Filtreler: {html.escape(', '.join(clean_filters) if clean_filters else 'Ek filtre uygulanmadı')}</p>"
                )
                calc_tbl = (
                    "<table><tr><th>İşlem</th><th>İfade / Dayanak</th><th>Sonuç</th><th>Birim</th><th>Durum</th></tr>"
                    f"{''.join(calc_rows)}</table>"
                    if calc_rows
                    else "<p class='muted-cell'>Bu raporda ayrıca kayıtlı sayısal hesaplama adımı bulunmamaktadır.</p>"
                )
                calc_section_html = (
                    "<h2>3. Hesaplama Yöntemi, Birimler ve Filtreler</h2>"
                    f"<div class='calc-box'>{method_p}{unit_p}{calc_tbl}</div>"
                )
            elif calc_rows or methodology or clean_filters or clean_units:
                extra_meta: list[str] = []
                if methodology:
                    extra_meta.append(f"<p><strong>Yöntem:</strong> {html.escape(methodology)}</p>")
                if clean_units:
                    extra_meta.append(f"<p><strong>Birimler:</strong> {html.escape(', '.join(clean_units))}</p>")
                if clean_filters:
                    extra_meta.append(f"<p><strong>Filtreler:</strong> {html.escape(', '.join(clean_filters))}</p>")
                calc_tbl = (
                    "<table><tr><th>İşlem</th><th>İfade / Dayanak</th><th>Sonuç</th><th>Birim</th><th>Durum</th></tr>"
                    f"{''.join(calc_rows)}</table>"
                    if calc_rows
                    else ""
                )
                calc_section_html = f"<h3>Hesaplamalar</h3><div class='calc-box'>{''.join(extra_meta)}{calc_tbl}</div>"

        # Kaynakça / Kaynaklar (§12.1)
        bib_html = ""
        if not eff_table_only and not is_official_letter and eff_include_sources:
            if is_corporate:
                if norm_sources:
                    bib_html = (
                        "<h2>4. Kaynakça (Dosya, Sürüm ve Konum Eşleştirmesi)</h2>"
                        + _build_table_chunks_html(
                            ["Ref", "Tür", "Kaynak / Dosya", "Sürüm / SHA", "Sayfa / Bölüm / Hücre", "Web URL / Erişim"],
                            [
                                [
                                    s["source_ref"],
                                    "Web" if s["source_type"] == "web" else "Arşiv",
                                    str(s["file_name"]),
                                    f"{'v' + str(s['version_id']) if s['version_id'] is not None else '—'} / {str(s['sha256'])[:10] if s['sha256'] else '—'}",
                                    s["location_label"],
                                    (
                                        f"[{s['url']}]({s['url']}) (Erişim: {s['accessed_at']})"
                                        if s["url"] and s["accessed_at"]
                                        else (f"[{s['url']}]({s['url']})" if s["url"] else "Kurum Arşivi")
                                    ),
                                ]
                                for s in norm_sources
                            ],
                            is_landscape=False,
                            repeat_headers=eff_repeat_headers,
                            col_widths=["7%", "8%", "27%", "14%", "22%", "22%"],
                        )
                    )
                else:
                    bib_html = (
                        "<h2>4. Kaynakça</h2>"
                        "<p class='muted-cell'>Bu yanıt/rapor için harici arşiv veya web kaynak kaydı bağlanmamıştır.</p>"
                    )
            elif norm_sources:
                src_items: list[str] = []
                for s in norm_sources:
                    lbl = html.escape(str(s["file_name"]))
                    loc = html.escape(str(s["location_label"])) if s.get("location_label") and s["location_label"] != "Konum belirtilmedi" else ""
                    url_part = ""
                    if s.get("url"):
                        u = str(s["url"])
                        u_disp = u if len(u) <= 60 else _add_soft_wrap_breaks(u)
                        url_part = f" — <a href='{html.escape(u)}'>{html.escape(u_disp)}</a>"
                    loc_part = f" ({loc})" if loc else ""
                    src_items.append(f"<li><strong>{lbl}</strong>{loc_part}{url_part}</li>")
                bib_html = f"<div class='plain-sources'><h3>Kaynaklar</h3><ol>{''.join(src_items)}</ol></div>"

        # Ekler ve Rapor Manifest Özeti (yalnızca kurumsal düzende veya açık ekler verildiğinde)
        app_parts: list[str] = []
        if not eff_table_only and not is_official_letter:
            for idx, app_item in enumerate(appendices or [], start=1):
                if not isinstance(app_item, dict):
                    continue
                a_title = html.escape(str(app_item.get("title") or f"Ek-{idx}"))
                a_body = str(app_item.get("content") or app_item.get("markdown") or "")
                app_parts.append(f"<h3>Ek-{idx}: {a_title}</h3>{markdown_to_html_body(a_body)}")

        appendix_html = ""
        if is_corporate and not eff_table_only:
            app_inner = (
                "".join(app_parts)
                if app_parts
                else "<p class='muted-cell'>Ek belge bölümü bulunmamaktadır; dosya bütünlük özeti aşağıdadır.</p>"
            )
            appendix_html = f"<h2>5. Ekler ve Rapor Manifesti</h2>{app_inner}"
        elif app_parts and not eff_table_only and not is_official_letter:
            appendix_html = "".join(app_parts)

        signature_html = ""
        if include_signature is False:
            signature_html = ""
        elif is_official_letter and letter_parts is not None:
            sig_lines_clean = list(letter_parts["signature_lines"])
            if is_english_doc and sig_lines_clean == ["Yetkili İmza"]:
                sig_lines_clean = ["Authorized Signature"]
            sig_inner = "".join(f"<div>{html.escape(ln)}</div>" for ln in sig_lines_clean)
            has_dots = any("..." in ln or "…" in ln for ln in sig_lines_clean)
            dot_line = "" if has_dots else "<div class='letter-signature-line'>...........................</div>"
            signature_html = (
                "<div class='letter-signature'>"
                f"{sig_inner}"
                f"{dot_line}"
                "</div>"
            )
        elif include_signature is True and not eff_table_only:
            eff_norm_tail = _norm_tr_lower(eff_markdown[-400:]) if eff_markdown else ""
            if not any(kw in eff_norm_tail for kw in ("yetkili imza", "authorized signature", "imza:", "signature:")):
                sig_title_txt = "Authorized Signature" if is_english_doc else "Yetkili İmza"
                sig_line_txt = "Signature: ........................" if is_english_doc else "İmza: ........................"
                signature_html = (
                    "<div class='letter-signature'>"
                    f"<div>{html.escape(sig_title_txt)}</div>"
                    f"<div class='letter-signature-line'>{html.escape(sig_line_txt)}</div>"
                    "</div>"
                )

        body_heading_html = "<h2>2. Konu Bazlı Bulgular ve Karşılaştırmalar</h2>" if (is_corporate and not eff_table_only) else ""
        intro_html = header_html + status_banner_html + exec_html + body_heading_html
        render_jobs: list[dict[str, Any]] = []
        first_portrait_done = False
        for seg in body_segments:
            if seg["orientation"] == "portrait" and not first_portrait_done:
                render_jobs.append({"orientation": "portrait", "html": intro_html + seg["html"]})
                first_portrait_done = True
            else:
                if not first_portrait_done:
                    if intro_html:
                        render_jobs.append({"orientation": "portrait", "html": intro_html})
                    first_portrait_done = True
                render_jobs.append(seg)

        manifest_box_html = ""
        if is_corporate and not eff_table_only:
            manifest_box_html = (
                f"<div class='manifest-box'><strong>Doğrulanabilirlik Manifesti (§12.5):</strong> "
                f"Görev Kimliği: <code>{html.escape(str(eff_task_id))}</code> · "
                f"Sürüm: <code>{html.escape(version_label)}</code> · "
                f"Kaynak Sayısı: <code>{len(norm_sources)}</code> · "
                f"Hesaplama Kaydı: <code>{len(clean_calcs)}</code> · "
                f"Durum: <strong>{html.escape(st_label)}</strong></div>"
            )
        trailing_portrait = calc_section_html + bib_html + appendix_html + manifest_box_html + signature_html
        if trailing_portrait:
            if render_jobs and render_jobs[-1]["orientation"] == "portrait":
                render_jobs[-1]["html"] += trailing_portrait
            else:
                render_jobs.append({"orientation": "portrait", "html": trailing_portrait})

        body_classes: list[str] = []
        if is_official_letter:
            body_classes.append("official-letter")
        elif is_form:
            body_classes.append("form-doc")
        elif not is_corporate:
            body_classes.append("plain-doc")
        if eff_compact:
            body_classes.append("compact-single")
        if eff_table_only:
            body_classes.append("table-only")
        body_cls_attr = f" class='{' '.join(body_classes)}'" if body_classes else ""

        margin_pt = 26 if (eff_compact or eff_table_only) else (50 if is_official_letter else (42 if is_corporate else 34))
        writer = pymupdf.DocumentWriter(str(pdf_path))
        try:
            for job in render_jobs:
                is_land = job["orientation"] == "landscape"
                mediabox = pymupdf.paper_rect("a4-l") if is_land else pymupdf.paper_rect("a4")
                full_doc_html = (
                    f"<!doctype html><html lang='{html_lang}'><head><meta charset='utf-8'/>"
                    f"<style>{css_block}</style></head><body{body_cls_attr}>{job['html']}</body></html>"
                )
                story = pymupdf.Story(html=full_doc_html, archive=font_archive)
                _draw_story_pages(writer, story, mediabox, margin_pt)
        finally:
            writer.close()

        stamp_corporate = bool(is_corporate and not eff_headerless and not eff_table_only)
        stamp_page_numbers = bool(is_corporate or (not eff_headerless and not eff_table_only))
        page_count = _stamp_headers_footers_and_prune(
            pdf_path,
            report_title=clean_title,
            task_id=str(eff_task_id),
            version_label=version_label,
            date_str=date_str,
            ttf_path=ttf_path,
            stamp_corporate=stamp_corporate,
            stamp_page_numbers=stamp_page_numbers,
        )

        val_res = validate_output_file(pdf_path, expected_type="pdf")
        if not val_res.get("valid"):
            pdf_path.unlink(missing_ok=True)
            raise ValueError(
                "Üretilen PDF yapısal doğrulamadan geçemediği için yayımlanmadı: "
                + "; ".join(val_res.get("errors") or [])
            )

        manifest = build_report_manifest(
            report_title=clean_title,
            file_path=pdf_path,
            task_id=None if eff_task_id == "—" else str(eff_task_id),
            project_name=eff_project if is_corporate else clean_title,
            version_label=version_label,
            status=norm_status,
            citations=citations,
            calculations=clean_calcs,
            warnings=clean_warnings,
            coverage=coverage,
            validation_result=val_res,
        )

        desktop_path_str: Optional[str] = None
        if save_to_desktop:
            from services.atomic_file_delivery import atomic_deliver_file

            try:
                target, _ = atomic_deliver_file(
                    pdf_path,
                    self.desktop_dir,
                    f"{slug}.pdf",
                    expected_sha256=manifest["file"]["sha256"],
                )
                desktop_path_str = str(target)
            except Exception:
                pdf_path.unlink(missing_ok=True)
                raise

        return PdfExportResult(
            {
                "export_id": export_id,
                "file_name": f"{slug}.pdf",
                "visible_title": clean_title,
                "file_path": str(pdf_path),
                "desktop_path": desktop_path_str,
                "download_url": f"/api/export/pdf/{export_id}",
                "size_bytes": pdf_path.stat().st_size,
                "sha256": manifest["file"]["sha256"],
                "page_count": page_count,
                "layout_mode": resolved_layout_mode,
                "document_type": resolved_document_type,
                "document_date": resolved_doc_date,
                "document_date_source": date_info["document_date_source"],
                "date_suppressed": bool(date_info["date_suppressed"]),
                "headerless": eff_headerless,
                "table_only": eff_table_only,
                "compact_single_page": eff_compact,
                "status": norm_status,
                "verified_badge": manifest["verification"]["verified_badge"],
                "verification": manifest["verification"],
                "report_manifest": manifest,
            }
        )
