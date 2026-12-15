"""Select and read authorized, previously generated document outputs."""

import re
from itertools import islice
from pathlib import Path

import pymupdf
from docx import Document
from openpyxl import load_workbook

from models.catalog_model import normalize_turkish
from services.output_validator import compute_file_sha256


FORMATS = {".pdf", ".docx", ".xlsx"}
INDEPENDENT = re.compile(r"\b(?:sifirdan|sablonsuz|bagimsiz|referans(?:siz| kullanmadan)|onceki\w* kullanma)\b")
REFERENCE = re.compile(r"\b(?:benzer\w*|onceki\w*|daha once\w*|eskisi\w*|ornek al\w*|referans\w*|baz al\w*|sablon\w*)\b")
CREATE = re.compile(r"\b(?:olustur|uret|hazirla|tasarla|yaz|yap|cikar|ver)\w*\b")
DOCUMENT = re.compile(r"\b(?:belge|dosya|pdf|word|docx|excel|xlsx|rapor|teklif|mektup|tutanak|sozlesme|liste|tablo)\w*\b")
STOP = set("bana bana bir bu su ve ile icin hazirla hazirlanan dosya dosyasini belge belgesi pdf docx word excel xlsx olustur yap yeni ornek benzer onceki esas olarak lütfen lutfen duzenlenmis".split())


def _terms(value: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", normalize_turkish(value.lower()))) - STOP


def previous_document_candidates(catalog, session_id, owner_user_id, question, export_dir):
    query = normalize_turkish(question.lower())
    if not session_id or INDEPENDENT.search(query):
        return []
    reference = bool(REFERENCE.search(query))
    if not reference and not (CREATE.search(query) and DOCUMENT.search(query)):
        return []
    read = getattr(catalog, "get_session_context_messages", None)
    if not callable(read):
        return []
    current = read(session_id, limit_messages=24)
    terms = _terms(question)
    if reference and len(terms) < 2:
        prior_request = next((str(m.get("content") or "") for m in reversed(current)
                              if m.get("role") == "user" and m.get("content") != question
                              and CREATE.search(normalize_turkish(str(m.get("content") or "").lower()))), "")
        terms |= _terms(prior_request)

    root = Path(export_dir).resolve()
    matches = []
    seen = set()

    def collect(messages, same_chat):
        previous_request = ""
        for message in messages:
            if message.get("role") == "user":
                previous_request = str(message.get("content") or "")
                continue
            if message.get("role") != "assistant" or message.get("status") not in ("completed", "", None):
                continue
            for output in message.get("file_exports") or []:
                if not isinstance(output, dict):
                    continue
                name = str(output.get("file_name") or "")
                relative = str(output.get("export_id") or output.get("relative_path") or "")
                path = (root / relative).resolve()
                fingerprint = str(output.get("sha256") or "")
                if (path.parent != root or path.suffix.lower() not in FORMATS or not fingerprint
                        or (output.get("validation") or {}).get("valid") is False or path in seen
                        or not path.is_file()):
                    continue
                named = bool(name and normalize_turkish(name.lower()) in query)
                score = len(terms & _terms(name + " " + previous_request))
                if not (named or score >= 2 or (reference and same_chat)):
                    continue
                seen.add(path)
                candidate = {"file_name": name or path.name, "format": path.suffix.lower(),
                             "path": path, "sha256": fingerprint, "same_chat": same_chat}
                matches.append(((named, score, same_chat, str(message.get("created_at") or "")), candidate))

    collect(current, True)
    list_sessions = getattr(catalog, "list_chat_sessions", None)
    if owner_user_id and callable(list_sessions):
        for session in list_sessions(limit=16, owner_user_id=owner_user_id, enforce_scope=True):
            other_id = session.get("id")
            if other_id and other_id != session_id and session.get("owner_user_id") == owner_user_id:
                collect(read(other_id, limit_messages=16), False)
    matches.sort(key=lambda item: item[0], reverse=True)
    return [{**candidate, "reference_id": f"previous_{index}"}
            for index, (_, candidate) in enumerate(matches[:6], start=1)]


def read_previous_document(candidate: dict) -> str:
    path = candidate["path"]
    if path.stat().st_size > 30 * 1024 * 1024 or compute_file_sha256(path) != candidate["sha256"]:
        raise ValueError("Önceki dosyanın boyutu veya bütünlük doğrulaması nedeniyle örnek okunamadı.")
    if path.suffix.lower() == ".pdf":
        with pymupdf.open(path) as doc:
            lines = [f"PDF, {len(doc)} sayfa. İlk sayfalardan metin:"]
            for page in islice(doc, 4):
                lines.append(f"Sayfa {page.number + 1}, {page.rect.width:.0f} × {page.rect.height:.0f} pt\n{page.get_text()[:1800]}")
    elif path.suffix.lower() == ".docx":
        doc = Document(path)
        lines = [f"[{p.style.name if p.style else 'Paragraf'}] {p.text[:600]}" for p in doc.paragraphs[:30] if p.text.strip()]
        for table in doc.tables[:4]:
            for row in table.rows[:3]:
                lines.append(" | ".join(cell.text[:120] for cell in row.cells[:12]))
    else:
        book = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            lines = []
            for sheet in book.worksheets[:4]:
                lines.append(f"Sekme: {sheet.title}")
                for row in sheet.iter_rows(max_row=8, max_col=12, values_only=True):
                    lines.append(" | ".join(str(value)[:120] if value is not None else "" for value in row))
        finally:
            book.close()
    return "\n".join(lines)[:7000]
