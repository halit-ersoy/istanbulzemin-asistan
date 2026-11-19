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

    stashed = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", _stash_link, src)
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
                flush_portrait()
                segments.append({"orientation": "landscape", "html": tbl_html})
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

        ul_match = re.match(r"^(?:[-*•])\s+(.+)$", trimmed)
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
"""


def _extract_exec_summary_defaults(
    markdown_text: str,
    warnings: list[str],
    coverage: Optional[dict[str, Any]],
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
    return {
        "purpose": "Kurum arşivi ve doğrulanmış kaynak kayıtlarına dayanarak karar destek raporu üretmek.",
        "findings": findings or ["İlgili bulgular konu bazlı bölümde sunulmuştur."],
        "gaps": gaps or ["Belirlenen ek eksik veya çelişki kaydı yok."],
    }


def _stamp_headers_footers_and_prune(
    pdf_path: Path,
    *,
    report_title: str,
    task_id: Optional[str],
    version_label: str,
    date_str: str,
    ttf_path: Optional[Path],
) -> int:
    """Boş taşma sayfalarını temizler ve tüm sayfalara Türkçe karakter destekli üst/alt bilgi basar."""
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

        for page_idx, page in enumerate(doc, start=1):
            rect = page.rect
            w, h = rect.width, rect.height
            if font_file:
                page.insert_font(fontname="izsans", fontfile=font_file)
                font_name = "izsans"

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
                f"Kurumsal Rapor Çıktısı · {date_str}",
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
        for i, page in enumerate(doc, start=1):
            pix = page.get_pixmap(dpi=dpi)
            img_path = out_dir / f"{src.stem}_page_{i:02d}.png"
            pix.save(str(img_path))
            images.append(img_path)
    finally:
        doc.close()
    return images


def inspect_pdf_visual_layout(
    pdf_path: Path | str,
    *,
    render_dir: Optional[Path | str] = None,
    margin_x: float = 36.0,
    margin_y: float = 14.0,
) -> dict[str, Any]:
    """PDF sayfalarını açıp görsel sınır/taşma, boş taşma sayfası, sayfa no ve görüntü çıktısını kontrol eder."""
    src = Path(pdf_path)
    doc = pymupdf.open(str(src))
    issues: list[str] = []
    page_summaries: list[dict[str, Any]] = []
    try:
        for idx, page in enumerate(doc, start=1):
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
            has_page_num = f"Sayfa {idx} / {len(doc)}" in text
            if not has_page_num:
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


class PdfExportService:
    """Markdown yanıtları kurumsal A4 PDF dosyasına dönüştürür."""

    def __init__(
        self,
        export_dir: Path,
        desktop_dir: Optional[Path] = None,
    ) -> None:
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.desktop_dir = Path(desktop_dir) if desktop_dir is not None else resolve_user_desktop_dir()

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
        self.desktop_dir.mkdir(parents=True, exist_ok=True)
        candidate = self.desktop_dir / f"{base_name}.pdf"
        idx = 2
        while candidate.exists():
            candidate = self.desktop_dir / f"{base_name}_{idx}.pdf"
            idx += 1
        return candidate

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
        appendices: Optional[Sequence[dict[str, Any]]] = None,
        landscape_wide_tables: bool = True,
        repeat_table_headers: bool = True,
        corporate_template: bool = True,
    ) -> dict[str, Any]:
        clean_title = (title or "İstanbulzemin AI Raporu").strip()
        slug = sanitize_pdf_filename(clean_title)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}.pdf"
        pdf_path = self.export_dir / export_id

        font_archive, font_rules, font_family, ttf_path = _build_font_archive()
        date_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        css_block = _base_css(font_rules, font_family)

        norm_status = str(status or "completed").strip().lower()
        status_labels = {
            "completed": ("Doğrulandı / Tamamlandı", "#e8f5e9", "#137333", "#b9dec0"),
            "partial": ("Doğrulanmadı — Kısmi / Eksik Kanıt", "#fef7e0", "#9a5b00", "#ebd38c"),
            "failed": ("Doğrulanmadı — Başarısız / Hata", "#fce8e6", "#a50e0e", "#ebb5b0"),
            "cancelled": ("İptal Edildi — Nihai Rapor Değil", "#fce8e6", "#a50e0e", "#ebb5b0"),
            "needs_clarification": ("Doğrulanmadı — Açıklama Gerekli", "#edf3fb", "#1d4e89", "#b7cde8"),
        }
        st_label, st_bg, st_fg, st_bd = status_labels.get(norm_status, status_labels["partial"])
        clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]
        eff_task_id = task_id or (coverage.get("task_id") if isinstance(coverage, dict) else None) or "—"
        eff_project = (project_name or "İstanbulzemin Kurumsal Arşiv Analizi").strip()

        cov_text = "Belirtilmedi"
        if isinstance(coverage, dict) and coverage.get("knowledge_type"):
            ktype_map = {
                "archive": "Arşiv Kanıtlı",
                "general": "Genel Bilgi",
                "web": "Web Kaynaklı",
                "mixed": "Arşiv + Web",
            }
            cov_text = ktype_map.get(str(coverage["knowledge_type"]), str(coverage["knowledge_type"]))

        header_html = f"""
        <div class="doc-header">
          <div class="doc-kicker">{html.escape(subtitle)}</div>
          <div class="doc-title">{html.escape(clean_title)}</div>
          <table class="meta-grid">
            <tr>
              <td class="meta-key" style="width:16%">Proje</td><td class="meta-val" style="width:34%">{_inline_markdown_to_html(eff_project, soft_wrap=True)}</td>
              <td class="meta-key" style="width:16%">Tarih</td><td class="meta-val" style="width:34%">{html.escape(date_str)}</td>
            </tr>
            <tr>
              <td class="meta-key" style="width:16%">Sürüm</td><td class="meta-val" style="width:34%">{html.escape(version_label)}</td>
              <td class="meta-key" style="width:16%">Görev Kimliği</td><td class="meta-val" style="width:34%"><code>{html.escape(str(eff_task_id))}</code></td>
            </tr>
            <tr>
              <td class="meta-key" style="width:16%">Kapsam</td><td class="meta-val" style="width:34%">{html.escape(cov_text)}</td>
              <td class="meta-key" style="width:16%">Doğrulama</td><td class="meta-val" style="width:34%;color:{st_fg};font-weight:700;">{html.escape(st_label)}</td>
            </tr>
          </table>
        </div>
        """

        status_banner_html = ""
        if norm_status != "completed" or clean_warnings:
            warn_items = "".join(f"<li>{html.escape(w)}</li>" for w in clean_warnings)
            warn_list_html = f"<ul class='status-warn-list'>{warn_items}</ul>" if warn_items else ""
            status_banner_html = (
                f"<div class='status-callout' style='background:{st_bg};color:{st_fg};border:1px solid {st_bd};'>"
                f"<strong>Doğrulama ve Yanıt Durumu: {html.escape(st_label)}</strong>"
                f"{warn_list_html}"
                f"</div>"
            )

        exec_html = ""
        if corporate_template:
            summary_data = dict(exec_summary or _extract_exec_summary_defaults(markdown_text, clean_warnings, coverage))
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

        body_segments = markdown_to_html_segments(
            markdown_text,
            landscape_wide_tables=landscape_wide_tables,
            repeat_table_headers=repeat_table_headers,
        )
        if not body_segments:
            body_segments = [{"orientation": "portrait", "html": "<p>İçerik bulunmuyor.</p>"}]

        # Hesaplama yöntemi, birimler ve filtreler (§12.1)
        calc_section_html = ""
        clean_calcs = [dict(c) for c in (calculations or []) if isinstance(c, dict)]
        clean_filters = [str(f).strip() for f in (filters or []) if str(f).strip()]
        clean_units = [str(u).strip() for u in (units or []) if str(u).strip()]
        if corporate_template or clean_calcs or methodology or clean_filters or clean_units:
            method_p = (
                f"<p><strong>Hesaplama Yöntemi:</strong> {html.escape(methodology or 'Doğrulanmış kaynak değerleri üzerinde deterministik Decimal aritmetik ve Excel formül denetimi uygulanmıştır.')}</p>"
            )
            unit_p = (
                f"<p><strong>Birimler ve Filtreler:</strong> Birimler: {html.escape(', '.join(clean_units) if clean_units else 'Kaynak belgedeki özgün birimler (TL, gün, kPa, m vb.)')} · "
                f"Filtreler: {html.escape(', '.join(clean_filters) if clean_filters else 'Varsayılan aktif sürüm ve sorgu kapsamı')}</p>"
            )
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

        # Kaynakça (§12.1)
        norm_sources = normalize_manifest_sources(citations)
        bib_html = ""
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
                    repeat_headers=repeat_table_headers,
                    col_widths=["7%", "8%", "27%", "14%", "22%", "22%"],
                )
            )
        elif corporate_template:
            bib_html = (
                "<h2>4. Kaynakça</h2>"
                "<p class='muted-cell'>Bu yanıt/rapor için yapılandırılmış arşiv veya web kaynak kaydı bağlanmamıştır.</p>"
            )

        # Ekler ve Rapor Manifest Özeti (§12.1 & §12.5)
        app_parts: list[str] = []
        for idx, app_item in enumerate(appendices or [], start=1):
            if not isinstance(app_item, dict):
                continue
            a_title = html.escape(str(app_item.get("title") or f"Ek-{idx}"))
            a_body = str(app_item.get("content") or app_item.get("markdown") or "")
            app_parts.append(f"<h3>Ek-{idx}: {a_title}</h3>{markdown_to_html_body(a_body)}")
        appendix_html = ""
        if app_parts or corporate_template:
            app_inner = "".join(app_parts) if app_parts else "<p>Özgün kaynak alıntıları ve ayrıntılı doğrulama kayıtları yukarıdaki kaynakça ve manifest ile ilişkilidir.</p>"
            appendix_html = f"<h2>5. Ekler ve Rapor Manifesti</h2>{app_inner}"

        # Segmentleri birleştir: ilk dikey segment başlık + özet + 2. bölüm başlığıyla açılır
        intro_html = header_html + status_banner_html + exec_html + "<h2>2. Konu Bazlı Bulgular ve Karşılaştırmalar</h2>"
        render_jobs: list[dict[str, Any]] = []
        first_portrait_done = False
        for seg in body_segments:
            if seg["orientation"] == "portrait" and not first_portrait_done:
                render_jobs.append({"orientation": "portrait", "html": intro_html + seg["html"]})
                first_portrait_done = True
            else:
                if not first_portrait_done:
                    render_jobs.append({"orientation": "portrait", "html": intro_html})
                    first_portrait_done = True
                render_jobs.append(seg)

        trailing_portrait = calc_section_html + bib_html + appendix_html + (
            f"<div class='manifest-box'><strong>Doğrulanabilirlik Manifesti (§12.5):</strong> "
            f"Görev Kimliği: <code>{html.escape(str(eff_task_id))}</code> · "
            f"Sürüm: <code>{html.escape(version_label)}</code> · "
            f"Kaynak Sayısı: <code>{len(norm_sources)}</code> · "
            f"Hesaplama Kaydı: <code>{len(clean_calcs)}</code> · "
            f"Durum: <strong>{html.escape(st_label)}</strong></div>"
        )
        if render_jobs and render_jobs[-1]["orientation"] == "portrait":
            render_jobs[-1]["html"] += trailing_portrait
        else:
            render_jobs.append({"orientation": "portrait", "html": trailing_portrait})

        writer = pymupdf.DocumentWriter(str(pdf_path))
        try:
            for job in render_jobs:
                is_land = job["orientation"] == "landscape"
                mediabox = pymupdf.paper_rect("a4-l") if is_land else pymupdf.paper_rect("a4")
                where = mediabox + (42, 42, -42, -42)
                full_doc_html = (
                    f"<!doctype html><html lang='tr'><head><meta charset='utf-8'/>"
                    f"<style>{css_block}</style></head><body>{job['html']}</body></html>"
                )
                story = pymupdf.Story(html=full_doc_html, archive=font_archive)
                more = True
                while more:
                    device = writer.begin_page(mediabox)
                    more, _filled = story.place(where)
                    story.draw(device, None)
                    writer.end_page()
        finally:
            writer.close()

        page_count = _stamp_headers_footers_and_prune(
            pdf_path,
            report_title=clean_title,
            task_id=str(eff_task_id),
            version_label=version_label,
            date_str=date_str,
            ttf_path=ttf_path,
        )

        val_res = validate_output_file(pdf_path, expected_type="pdf")
        manifest = build_report_manifest(
            report_title=clean_title,
            file_path=pdf_path,
            task_id=None if eff_task_id == "—" else str(eff_task_id),
            project_name=eff_project,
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
            target = self._unique_desktop_target(slug)
            shutil.copy2(pdf_path, target)
            desktop_path_str = str(target)

        return {
            "export_id": export_id,
            "file_name": f"{slug}.pdf",
            "file_path": str(pdf_path),
            "desktop_path": desktop_path_str,
            "download_url": f"/api/export/pdf/{export_id}",
            "size_bytes": pdf_path.stat().st_size,
            "sha256": manifest["file"]["sha256"],
            "page_count": page_count,
            "status": norm_status,
            "verified_badge": manifest["verification"]["verified_badge"],
            "verification": manifest["verification"],
            "report_manifest": manifest,
        }
