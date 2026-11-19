"""İstanbulzemin AI — Kurumsal PDF Çıktı ve Rapor Üretim Servisi.

Özellikler:
- Markdown biçimindeki yanıtları (başlıklar, tablolar, listeler, alıntılar, kod blokları)
  temiz kurumsal A4 PDF belgesine dönüştürür (`pymupdf.Story`).
- Türkçe UTF-8 karakterleri (ğüşıöçĞÜŞİÖÇ) destekler.
- Varsayılan olarak kontrollü çıktı klasörüne yazar; yerel kullanıcı açıkça talep ettiğinde
  Desktop klasörüne çakışmasız (benzersiz) dosya adıyla kaydeder.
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
from typing import Any, Optional

import pymupdf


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


def sanitize_pdf_filename(title: str, default: str = "istanbulzemin-rapor") -> str:
    clean = (title or "").strip().translate(_TR_SLUG_MAP)
    clean = re.sub(r"[^A-Za-z0-9._ -]+", " ", clean)
    clean = re.sub(r"\s+", "_", clean).strip("_.")
    if not clean:
        clean = default
    return clean[:64]


def _inline_markdown_to_html(text: str) -> str:
    escaped = html.escape(text or "", quote=False)
    # Inline links: [label](https://...)
    escaped = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}">{m.group(1)}</a>',
        escaped,
    )
    # Inline code
    escaped = re.sub(r"`([^`]+)`", r"<code>\1</code>", escaped)
    # Bold & italic
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)
    return escaped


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


def markdown_to_html_body(markdown_text: str) -> str:
    """Güvenli (escape edilmiş) Markdown -> HTML dönüşümü."""
    lines = (markdown_text or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    in_ul = False
    in_ol = False
    in_code = False
    code_lines: list[str] = []

    def close_lists() -> None:
        nonlocal in_ul, in_ol
        if in_ul:
            out.append("</ul>")
            in_ul = False
        if in_ol:
            out.append("</ol>")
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
                out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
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
            out.append("<hr/>")
            i += 1
            continue

        # Markdown Table
        if "|" in trimmed and i + 1 < len(lines) and _is_table_separator(lines[i + 1]):
            close_lists()
            headers = _split_md_table_row(trimmed)
            out.append("<table><thead><tr>")
            for h in headers:
                out.append(f"<th>{_inline_markdown_to_html(h)}</th>")
            out.append("</tr></thead><tbody>")
            i += 2
            while i < len(lines) and "|" in lines[i].strip() and lines[i].strip():
                row_cells = _split_md_table_row(lines[i])
                out.append("<tr>")
                for col_idx in range(len(headers)):
                    val = row_cells[col_idx] if col_idx < len(row_cells) else ""
                    out.append(f"<td>{_inline_markdown_to_html(val)}</td>")
                out.append("</tr>")
                i += 1
            out.append("</tbody></table>")
            continue

        # Heading
        h_match = re.match(r"^(#{1,6})\s+(.+)$", trimmed)
        if h_match:
            close_lists()
            lvl = min(4, len(h_match.group(1)))
            out.append(f"<h{lvl}>{_inline_markdown_to_html(h_match.group(2))}</h{lvl}>")
            i += 1
            continue

        # Blockquote
        q_match = re.match(r"^>\s?(.*)$", trimmed)
        if q_match:
            close_lists()
            out.append(f"<blockquote>{_inline_markdown_to_html(q_match.group(1))}</blockquote>")
            i += 1
            continue

        # Bullet list
        ul_match = re.match(r"^(?:[-*•])\s+(.+)$", trimmed)
        if ul_match:
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline_markdown_to_html(ul_match.group(1))}</li>")
            i += 1
            continue

        # Ordered list
        ol_match = re.match(r"^\d+[.)]\s+(.+)$", trimmed)
        if ol_match:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append(f"<li>{_inline_markdown_to_html(ol_match.group(1))}</li>")
            i += 1
            continue

        close_lists()
        out.append(f"<p>{_inline_markdown_to_html(trimmed)}</p>")
        i += 1

    if in_code:
        out.append(f"<pre><code>{html.escape(chr(10).join(code_lines))}</code></pre>")
    close_lists()
    return "\n".join(out)


def _build_font_archive() -> tuple[Optional[pymupdf.Archive], str, str]:
    """Türkçe karakterleri eksiksiz çizen sistem yazı tipi arşivini ve CSS kurallarını çözer."""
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
            return archive, rules, "IZSans, sans-serif"
    return None, "", "sans-serif"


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
        subtitle: str = "İstanbulzemin AI · Hazırlanan Çıktı Raporu",
        status: str = "completed",
        warnings: Optional[list[str]] = None,
        coverage: Optional[dict[str, Any]] = None,
        calculations: Optional[list[dict[str, Any]]] = None,
    ) -> dict[str, Any]:
        clean_title = (title or "İstanbulzemin AI Raporu").strip()
        slug = sanitize_pdf_filename(clean_title)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}.pdf"
        pdf_path = self.export_dir / export_id

        font_archive, font_rules, font_family = _build_font_archive()
        date_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        body_html = markdown_to_html_body(markdown_text)

        norm_status = str(status or "completed").strip().lower()
        status_labels = {
            "completed": ("Doğrulandı / Tamamlandı", "#e8f5e9", "#137333", "#b9dec0"),
            "partial": ("Kısmi / Eksik Kanıt", "#fef7e0", "#9a5b00", "#ebd38c"),
            "failed": ("Başarısız / Doğrulanamadı", "#fce8e6", "#a50e0e", "#ebb5b0"),
            "needs_clarification": ("Açıklama Gerekli", "#edf3fb", "#1d4e89", "#b7cde8"),
        }
        st_label, st_bg, st_fg, st_bd = status_labels.get(norm_status, status_labels["partial"])
        status_banner_html = ""
        clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]
        if norm_status != "completed" or clean_warnings:
            warn_items = "".join(f"<li>{html.escape(w)}</li>" for w in clean_warnings)
            warn_list_html = f"<ul class='status-warn-list'>{warn_items}</ul>" if warn_items else ""
            status_banner_html = (
                f"<div class='status-callout' style='background:{st_bg};color:{st_fg};border:1px solid {st_bd};'>"
                f"<strong>Yanıt Durumu: {html.escape(st_label)}</strong>"
                f"{warn_list_html}"
                f"</div>"
            )

        calc_html = ""
        if calculations:
            calc_items = []
            for c in calculations[:12]:
                if not isinstance(c, dict):
                    continue
                op = html.escape(str(c.get("operation") or "HESAP"))
                expr = html.escape(str(c.get("expression") or ""))
                res_val = html.escape(str(c.get("result") or c.get("formatted_result") or ""))
                calc_items.append(f"<li><strong>{op}:</strong> {expr} = <code>{res_val}</code></li>")
            if calc_items:
                calc_html = (
                    "<div class='calc-box'><strong>Doğrulanmış Hesaplama Özeti</strong><ul>"
                    + "".join(calc_items)
                    + "</ul></div>"
                )

        cov_text = ""
        if isinstance(coverage, dict) and coverage.get("knowledge_type"):
            ktype_map = {
                "archive": "Arşiv Kanıtlı",
                "general": "Genel Bilgi",
                "web": "Web Kaynaklı",
                "mixed": "Arşiv + Web",
            }
            klabel = ktype_map.get(str(coverage["knowledge_type"]), str(coverage["knowledge_type"]))
            cov_text = f" · Kapsam: {klabel}"

        full_html = f"""<!doctype html>
<html lang="tr">
<head>
<meta charset="utf-8"/>
<style>
{font_rules}
body {{
  font-family: {font_family};
  font-size: 10.5pt;
  line-height: 1.55;
  color: #20343b;
  margin: 0;
}}
.doc-header {{
  border-bottom: 2px solid #28645a;
  padding-bottom: 10px;
  margin-bottom: 16px;
}}
.doc-kicker {{
  font-size: 8pt;
  font-weight: 700;
  letter-spacing: 1.2px;
  color: #28645a;
  text-transform: uppercase;
  margin-bottom: 4px;
}}
.doc-title {{
  font-size: 17pt;
  font-weight: 700;
  color: #12252c;
  margin: 0 0 4px 0;
}}
.doc-meta {{
  font-size: 8.5pt;
  color: #6b7a75;
}}
.status-callout {{
  border-radius: 6px;
  padding: 8px 12px;
  margin: 0 0 14px 0;
  font-size: 9.2pt;
}}
.status-warn-list {{
  margin: 4px 0 0 0;
  padding-left: 16px;
}}
.calc-box {{
  background-color: #f4f8f5;
  border: 1px solid #d5e2da;
  border-radius: 6px;
  padding: 8px 12px;
  margin: 0 0 14px 0;
  font-size: 9.2pt;
}}
h1, h2 {{
  font-size: 13pt;
  font-weight: 700;
  color: #12252c;
  margin: 16px 0 6px 0;
  border-bottom: 1px solid #e3e7e5;
  padding-bottom: 3px;
}}
h3, h4 {{
  font-size: 11.2pt;
  font-weight: 700;
  color: #1d4d45;
  margin: 12px 0 5px 0;
}}
p {{
  margin: 5px 0 9px 0;
}}
ul, ol {{
  margin: 5px 0 10px 0;
  padding-left: 18px;
}}
li {{
  margin: 3px 0;
}}
table {{
  width: 100%;
  border-collapse: collapse;
  margin: 10px 0 14px 0;
  font-size: 9.5pt;
}}
th {{
  background-color: #edf4f0;
  color: #12252c;
  font-weight: 700;
  text-align: left;
  border: 1px solid #cfd9d4;
  padding: 6px 8px;
}}
td {{
  border: 1px solid #dce3df;
  padding: 5px 8px;
  vertical-align: top;
}}
blockquote {{
  border-left: 3px solid #c6a877;
  background-color: #fafbf8;
  padding: 6px 10px;
  margin: 8px 0 12px 0;
  color: #465852;
}}
code {{
  font-family: monospace;
  font-size: 9pt;
  background-color: #f0f4ec;
  padding: 1px 3px;
}}
pre {{
  background-color: #f4f6f3;
  border: 1px solid #dce3df;
  padding: 8px;
  font-size: 8.5pt;
  white-space: pre-wrap;
}}
hr {{
  border: 0;
  border-top: 1px solid #dce3df;
  margin: 12px 0;
}}
a {{
  color: #28645a;
}}
</style>
</head>
<body>
  <div class="doc-header">
    <div class="doc-kicker">{html.escape(subtitle)}</div>
    <div class="doc-title">{html.escape(clean_title)}</div>
    <div class="doc-meta">Oluşturulma tarihi: {html.escape(date_str)} · Durum: {html.escape(st_label)}{html.escape(cov_text)}</div>
  </div>
  {status_banner_html}
  {calc_html}
  {body_html}
</body>
</html>"""

        mediabox = pymupdf.paper_rect("a4")
        where = mediabox + (42, 42, -42, -42)
        story = pymupdf.Story(html=full_html, archive=font_archive)
        writer = pymupdf.DocumentWriter(str(pdf_path))
        more = True
        while more:
            device = writer.begin_page(mediabox)
            more, _filled = story.place(where)
            story.draw(device, None)
            writer.end_page()
        writer.close()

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
            "status": norm_status,
        }
