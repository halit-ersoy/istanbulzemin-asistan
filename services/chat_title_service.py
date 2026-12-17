"""Sohbet başlığı üretimi — yapay zekâ, okunur yedek başlık ve kullanıcı başlığı koruması.

Kurallar:
- İlk mesajdan kesik olmayan kısa geçici başlık üretilir.
- Bir yanıt kaydedildiğinde seçili model arka planda kısa bir Türkçe başlık üretir.
- Üretilen başlık veya kullanıcının verdiği başlık sonraki yanıtlarda korunur.
- Model kullanılamıyorsa proje adı, kişi ve belge türünden okunur yedek başlık üretilir.
- Kullanıcının elle adlandırdığı sohbet başlığı (title_locked=1 / title_source='user') asla ezilmez.
- T.C. kimlik numarası hiçbir koşulda sohbet başlığına yazılmaz.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Optional

from models.catalog_model import normalize_turkish
from services.password_vault_service import redact_vault_secrets


_TC_DIGITS_RE = re.compile(r"(?<!\d)\d{11}(?!\d)")

_COMMAND_TAIL_RE = re.compile(
    r"(?:[.,;]\s*|\s+)\b(?:"
    r"pdf\s*(?:olarak\s*(?:kaydet|ver|haz[ıi]rla|olu[şs]tur|indir)|ver|yap|kaydet|haz[ıi]rla)"
    r"|masa[üu]st[üu]ne\s+kaydet"
    r"|ayr[ıi]nt[ıi]l[ıi]\s+(?:bir\s+)?yaz[ıi]\s+olsun"
    r"|detayl[ıi]\s+(?:bir\s+)?yaz[ıi]\s+olsun"
    r"|kapsaml[ıi]\s+(?:bir\s+)?yaz[ıi]\s+olsun"
    r"|(?:t\.?\s*c\.?|tc|tckn|kimlik\s*(?:no|numara\w*))(?:'?\s*(?:si|sini|ni|yi))?(?:\s+(?:de|da|belgede|yaz[ıi]da|pdf'?de)){0,3}\s*(?:olsun|olmas[ıi]n|ekle\w*|yaz\w*|bulun\w*|yer\s+al\w*)"
    r"|[öo]nce\s+bana\s+sor"
    r"|tercihlerimi\s+sor"
    r"|tarihsiz\s*(?:olsun)?"
    r"|tarih\s+ekleme\w*"
    r")\b.*$",
    flags=re.IGNORECASE,
)

_TRAILING_VERB_RE = re.compile(
    r"\s+\b(?:yaz|yaz[ıi]n|haz[ıi]rla|haz[ıi]rlay[ıi]n|olu[şs]tur|olu[şs]turun|kaydet|ver|yap|d[üu]zenle|g[öo]ster)\s*\.?$",
    flags=re.IGNORECASE,
)


def scrub_sensitive_title_text(text: str) -> str:
    """Sohbet başlığından ham T.C. kimlik numaralarını ve gereksiz boşlukları temizler."""
    cleaned = re.sub(
        r"\b(?:t\.?\s*c\.?\s*kimlik\s*(?:no|numara\w*)?|tckn)\s*[:\-]?\s*(?=\d{11}(?!\d))",
        "", text or "", flags=re.IGNORECASE,
    )
    cleaned = _TC_DIGITS_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.replace("\r", " ").replace("\n", " ").split()).strip(" -–—:;,.\"'`“”‘’")
    return cleaned


def _tr_genitive_suffix(name: str) -> str:
    """Türkçe özel adlara kesme işaretli tamlayan eki ekler (Nuri Şahin -> Nuri Şahin’in)."""
    raw = (name or "").strip()
    if not raw:
        return raw
    vowels = "aeıioöuüAEIİOÖUÜ"
    last_char = raw[-1]
    last_vowel = ""
    for ch in reversed(raw):
        if ch in vowels:
            last_vowel = ch
            break
    ends_with_vowel = last_char in vowels
    lv_low = last_vowel.lower()
    if lv_low in ("e", "i", "İ".lower()):
        suf = "nin" if ends_with_vowel else "in"
    elif lv_low in ("a", "ı"):
        suf = "nın" if ends_with_vowel else "ın"
    elif lv_low in ("ö", "ü"):
        suf = "nün" if ends_with_vowel else "ün"
    else:
        suf = "nun" if ends_with_vowel else "un"
    return f"{raw}’{suf}"


def _shorten_site_for_title(site: str) -> str:
    """Başlıkta okunurluk için 'RAMS Ayazağa Şantiyesi' -> 'RAMS Ayazağa' biçiminde kısaltır."""
    clean = " ".join((site or "").strip().split())
    if not clean:
        return ""
    short = re.sub(r"\s+(?:Şantiyesi|Santiyesi|Şantiye|Santiye|Projesi|Proje)$", "", clean, flags=re.IGNORECASE).strip()
    return short or clean


def _trim_at_word_boundary(text: str, max_len: int = 64) -> str:
    clean = scrub_sensitive_title_text(text)
    if not clean:
        return "Yeni sohbet"
    if len(clean) <= max_len:
        return clean
    # Cümle sınırında kesmeyi dene
    first_clause = re.split(r"[.!?]\s+", clean, maxsplit=1)[0].strip()
    if 10 <= len(first_clause) <= max_len:
        return first_clause
    cut = clean[: max_len - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0].strip(" -–—,:;")
    return (cut or clean[: max_len - 1]).rstrip() + "…"


def _tr_title_phrase_safe(text: str) -> str:
    try:
        from services.official_document_service import tr_title_phrase
        return tr_title_phrase(text)
    except Exception:
        return " ".join(w.capitalize() for w in (text or "").split())


def build_fallback_title(
    initial_request: str = "",
    *,
    latest_edits: Optional[list[str]] = None,
    output_title: str = "",
    document_fields: Optional[dict[str, Any]] = None,
    document_type: str = "",
    person_name: str = "",
    project_or_site: str = "",
    role_title: str = "",
) -> str:
    """Yerel model kullanılamadığında veya anlık geçici başlık olarak proje/kişi/belge türünden okunur Türkçe başlık üretir."""
    fields = dict(document_fields or {})
    raw_req = scrub_sensitive_title_text(initial_request)
    req_norm = normalize_turkish(raw_req.lower())
    out_clean = scrub_sensitive_title_text(output_title)

    # Üretilen dosyanın varsayılan adı, konuşmanın konusu hakkında bilgi vermez.
    if re.fullmatch(r"(?:ozet|belge|rapor|cikti|tablo)(?:[_ -]?\d+)?\.(?:pdf|xlsx?|docx?|csv)",
                    normalize_turkish(out_clean.lower())):
        out_clean = ""

    # 1. Resmî atama / görevlendirme yazısı alanlarından anlamlı başlık üret
    person = scrub_sensitive_title_text(str(person_name or fields.get("assigned_person") or ""))
    project = scrub_sensitive_title_text(str(project_or_site or fields.get("project_or_site") or ""))
    role = scrub_sensitive_title_text(str(role_title or fields.get("role_title") or ""))

    is_official_hint = document_type == "official_letter" or any(
        k in req_norm
        for k in ("atama", "gorevlendirme", "santiye sefi", "proje muduru", "teknik mudur", "yetki belgesi")
    )
    if (not person or not project or not role) and is_official_hint and raw_req:
        try:
            from services.official_document_service import (
                _extract_person_name,
                _extract_project_or_site,
                _extract_role_title,
            )
            if not person:
                person = _extract_person_name(raw_req) or ""
            if not project:
                project = _extract_project_or_site(raw_req, person_name=person or None) or ""
            if not role:
                role = _extract_role_title(raw_req) or ""
        except Exception:
            pass

    if (person or project) and is_official_hint:
        site_short = _shorten_site_for_title(project)
        role_title = _tr_title_phrase_safe(role or "şantiye şefi")
        is_gor = "gorevlendirme" in req_norm and "atama" not in req_norm
        action = "Görevlendirmesi" if is_gor else "Ataması"
        if site_short and person:
            title = f"{site_short} – {_tr_genitive_suffix(person)} {role_title} {action}"
            return _trim_at_word_boundary(title, max_len=72)
        if person:
            title = f"{_tr_genitive_suffix(person)} {role_title} {action}"
            return _trim_at_word_boundary(title, max_len=72)
        if site_short:
            title = f"{site_short} – {role_title} {action}"
            return _trim_at_word_boundary(title, max_len=72)

    # 2. Sipariş listesi / malzeme kalemleri
    user_items = list(fields.get("user_items") or [])
    if not user_items and raw_req:
        try:
            from services.official_document_service import extract_user_supplied_items
            user_items = extract_user_supplied_items(raw_req)
        except Exception:
            user_items = []
    if user_items and any(k in req_norm for k in ("siparis", "malzeme", "liste", "al")):
        item_names = [_tr_title_phrase_safe(str(it.get("item") or "").strip()) for it in user_items if it.get("item")]
        item_names = [x for x in item_names if x]
        if item_names:
            summary_items = ", ".join(item_names[:2])
            if len(item_names) > 2:
                summary_items += " vb."
            return _trim_at_word_boundary(f"Sipariş Listesi – {summary_items}", max_len=68)
        return "Malzeme Sipariş Listesi"

    # 3. Karşılaştırma / analiz raporu
    if any(k in req_norm for k in ("karsilastir", "teslim sure", "farkin ise etkisi")):
        if "teslim" in req_norm and "sure" in req_norm:
            return "Teslim Süreleri Karşılaştırma Raporu"
        if out_clean and len(out_clean) >= 6:
            return _trim_at_word_boundary(out_clean, max_len=68)
        return "Belge Karşılaştırma Raporu"

    # 4. Çıktı başlığı anlamlıysa kullan
    generic_titles = {"belge", "dokuman", "rapor", "yeni sohbet", "pdf", "yazisma", "belge ozeti"}
    if out_clean and normalize_turkish(out_clean.lower()) not in generic_titles:
        return _trim_at_word_boundary(out_clean, max_len=68)

    # 5. İlk istekten komut kuyruklarını kırpıp okunur özet başlık çıkar
    if raw_req:
        distilled = _COMMAND_TAIL_RE.sub("", raw_req).strip(" ,;.-")
        distilled = _TRAILING_VERB_RE.sub("", distilled).strip(" ,;.-")
        if len(distilled) >= 4:
            # İlk harfi büyük yap
            distilled = distilled[0].upper() + distilled[1:]
            return _trim_at_word_boundary(distilled, max_len=64)
        return _trim_at_word_boundary(raw_req, max_len=64)

    return "Yeni sohbet"


def build_provisional_title(first_message: str) -> str:
    """İlk kullanıcı mesajından ortadan kesilmeyen kısa bir geçici sohbet başlığı üretir."""
    return build_fallback_title(initial_request=first_message)


def sanitize_llm_generated_title(raw_title: str) -> Optional[str]:
    """Yerel modelden gelen ham başlığı doğrular ve temizler."""
    if not raw_title:
        return None
    # İlk anlamlı satırı al
    lines = [ln.strip() for ln in str(raw_title).replace("\r\n", "\n").splitlines() if ln.strip()]
    if not lines:
        return None
    cand = lines[0]
    cand = cand.strip(" \"'`“”‘’*#")
    cand = re.sub(r"^(?:başlık|baslik|sohbet\s+başlığı|sohbet\s+basligi|title)\s*[:\-]\s*", "", cand, flags=re.IGNORECASE)
    cand = re.sub(r"^(?:\d+[.)]\s+|[#*\-•]+\s*)", "", cand)
    cand = cand.strip(" \"'`“”‘’*#")
    cand = scrub_sensitive_title_text(cand)
    cand = re.sub(r"\(\s*\)|\[\s*]", "", cand)
    cand = " ".join(cand.split()).strip(" -–—,:;")
    if not cand or len(cand) < 4:
        return None
    low = normalize_turkish(cand.lower())
    if low in {"yeni sohbet", "sohbet", "belge", "pdf", "yanit", "cevap", "hata"}:
        return None
    if len(cand) > 76:
        cand = _trim_at_word_boundary(cand, max_len=72)
    return cand


class ChatTitleService:
    """Görev tamamlandığında seçili model veya yedek strateji ile sohbet başlığı güncelleyen servis."""

    def __init__(
        self,
        catalog: Any,
        provider: Any = None,
        ollama: Any = None,
    ) -> None:
        self.catalog = catalog
        self.provider = provider
        self.ollama = ollama
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []

    def generate_title_with_model(
        self,
        *,
        initial_request: str,
        latest_edits: Optional[list[str]] = None,
        output_summary: str = "",
        document_fields: Optional[dict[str, Any]] = None,
        model: Optional[str] = None,
        cloud_model: Optional[str] = None,
    ) -> Optional[str]:
        """Seçili modelle tek satırlık Türkçe sohbet başlığı üretir."""
        if self.provider is None or (not model and cloud_model is None):
            return None

        safe_req = scrub_sensitive_title_text(initial_request)[:300]
        safe_edits = [scrub_sensitive_title_text(e)[:160] for e in (latest_edits or []) if scrub_sensitive_title_text(e)][:3]
        safe_out = scrub_sensitive_title_text(output_summary)[:300]
        fields = dict(document_fields or {})
        meta_bits: list[str] = []
        if fields.get("project_or_site"):
            meta_bits.append(f"Proje/Şantiye: {scrub_sensitive_title_text(str(fields['project_or_site']))}")
        if fields.get("assigned_person"):
            meta_bits.append(f"Kişi: {scrub_sensitive_title_text(str(fields['assigned_person']))}")
        if fields.get("role_title"):
            meta_bits.append(f"Görev: {scrub_sensitive_title_text(str(fields['role_title']))}")
        if fields.get("issuing_company"):
            meta_bits.append(f"Firma: {scrub_sensitive_title_text(str(fields['issuing_company']))}")
        if fields.get("topic_title"):
            meta_bits.append(f"Belge Konusu: {scrub_sensitive_title_text(str(fields['topic_title']))}")

        prompt_lines = [
            "Aşağıdaki sohbet için YALNIZCA tek satırlık, kısa ve açıklayıcı bir Türkçe sohbet başlığı üret.",
            "Kurallar:",
            "- Sohbeti tanımlayan konuyu, proje adını ve belge veya işlem türünü uygun olduğunda kullan.",
            "- İlk isteği tekrar etme. Konusu belirsiz başlıklardan kaçın.",
            "- En fazla 8 kelime ve en fazla 65 karakter olsun.",
            "- Tırnak işareti, madde işareti, 'Başlık:' öneki veya açıklama yazma.",
            "- T.C. kimlik numarası veya 11 haneli sayı ASLA yazma.",
            "- Örnek biçim: RAMS Ayazağa – Nuri Şahin’in Şantiye Şefi Ataması",
            "",
            f"İlk istek: {safe_req}",
        ]
        if safe_edits:
            prompt_lines.append("Son düzeltmeler: " + " | ".join(safe_edits))
        if meta_bits:
            prompt_lines.append("Doğrulanmış alanlar: " + " · ".join(meta_bits))
        if safe_out:
            prompt_lines.append(f"Üretilen çıktı: {safe_out}")
        prompt_lines.append("")
        prompt_lines.append("Başlık:")

        prompt = "\n".join(prompt_lines)
        deadline = time.monotonic() + 12
        try:
            if cloud_model is not None:
                events = self.provider.stream_gemini_api(
                    prompt, model="" if cloud_model == "gemini" else cloud_model, deadline=deadline,
                )
            else:
                shared = getattr(self.provider, "shared_models", None)
                if shared is None:
                    return None
                events = shared.stream(model, prompt, deadline=deadline, background=True)
            parts = []
            for event in events:
                if event["type"] in {"error", "cancelled"}:
                    return None
                if event["type"] == "token":
                    parts.append(event["delta"])
            return sanitize_llm_generated_title("".join(parts))
        except Exception:
            return None

    def schedule_session_title_refresh(
        self,
        session_id: str,
        *,
        initial_request: str = "",
        latest_edits: Optional[list[str]] = None,
        output_title: str = "",
        output_summary: str = "",
        document_fields: Optional[dict[str, Any]] = None,
        document_type: str = "",
        model: Optional[str] = None,
        cloud_model: Optional[str] = None,
        run_async: bool = True,
    ) -> Optional[str]:
        """Görev tamamlandığında kullanıcı başlığını koruyarak sohbet başlığını günceller.

        1) Önce anlık (<1ms) okunur yedek başlığı yazar (PDF teslimini ASLA bekletmez).
        2) Ardından arka planda seçili modelden daha doğal bir başlık üretip günceller.
        """
        sid = (session_id or "").strip()
        if not sid:
            return None
        session = self.catalog.get_chat_session(sid, include_messages=False)
        if not session:
            return None
        if session.get("title_locked") or session.get("title_source") in {"user", "auto_llm"}:
            return str(session.get("title") or "")

        # Oturumdaki ilk kullanıcı mesajını bul (initial_request boşsa)
        eff_initial = (initial_request or "").strip()
        eff_edits = list(latest_edits or [])
        if not eff_initial:
            try:
                sess = self.catalog.get_chat_session(sid)
                msgs = list((sess or {}).get("messages") or [])
                user_msgs = [str(m.get("content") or "").strip() for m in msgs if m.get("role") == "user" and str(m.get("content") or "").strip()]
                if user_msgs:
                    eff_initial = user_msgs[0]
                    if not eff_edits and len(user_msgs) > 1:
                        eff_edits = user_msgs[1:][-3:]
            except Exception:
                pass

        fallback = build_fallback_title(
            initial_request=eff_initial,
            latest_edits=eff_edits,
            output_title=output_title,
            document_fields=document_fields,
            document_type=document_type,
        )
        updated = self.catalog.update_auto_chat_title(sid, fallback, title_source="auto_fallback")
        current_title = str((updated or {}).get("title") or fallback)

        shared_model = model if model and model.startswith("shared:") else None
        if not shared_model and cloud_model is None:
            return current_title

        def _bg_worker() -> None:
            try:
                safe_summary = redact_vault_secrets(output_summary or output_title) if shared_model else ""
                # Bulut başlığı için yalnızca kullanıcı isteğini kullan.
                llm_title = self.generate_title_with_model(
                    initial_request=eff_initial,
                    latest_edits=eff_edits,
                    output_summary=safe_summary,
                    document_fields=document_fields if shared_model else None,
                    model=shared_model,
                    cloud_model=None if shared_model else cloud_model,
                )
                if llm_title:
                    self.catalog.update_auto_chat_title(sid, llm_title, title_source="auto_llm")
            except Exception:
                pass

        if run_async:
            name = f"chat-title-{sid}"
            with self._lock:
                self._threads = [th for th in self._threads if th.is_alive()]
                if not any(th.name == name for th in self._threads):
                    thread = threading.Thread(target=_bg_worker, name=name, daemon=True)
                    self._threads.append(thread)
                    thread.start()
        else:
            _bg_worker()
            refreshed = self.catalog.get_chat_session(sid, include_messages=False)
            if refreshed and refreshed.get("title"):
                current_title = str(refreshed["title"])

        return current_title

    def wait_for_pending(self, session_id: Optional[str] = None, timeout: float = 5.0) -> None:
        """Testlerde arka plan başlık iş parçacıklarının bitmesini bekler."""
        with self._lock:
            threads = list(self._threads)
        name = f"chat-title-{session_id}" if session_id else None
        for t in threads:
            if t.is_alive() and (name is None or t.name == name):
                t.join(timeout=timeout)
