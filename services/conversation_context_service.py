"""İstanbulzemin AI — Ortak Sohbet Bağlamı Hazırlayıcı Servisi (B07).

Genel asistan, normal arşiv sorgusu ve planlı araştırma modlarının tamamında
tek bir oturuma (`session_id`) ait konuşma bağlamını tutarlı şekilde çözümler:
- Yalnızca ilgili oturumdaki önceki kullanıcı mesajları ve doğrulanmış kaynak
  atıfları (`citations`) / yapısal filtreler kullanılır; önceki model yanıt
  metni özgün arşiv kanıtı sayılmaz.
- "Diğer belge", "aynı yıl", "bu belge", "sadece mühendisler" gibi devam
  sorularını açık bir araştırma sorusuna ve filtre setine dönüştürür.
- Kullanıcının yeni turda açıkça değiştirdiği yıl/filtre/belge seçimleri eski
  bağlam tarafından asla ezilmez.
- Belirsiz referanslarda tahmin yürütmek yerine kısa netleştirme ister.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish


_YEAR_RE = re.compile(r"(?<![\w-])((?:19|20)\d{2})(?![\w-])")
_CODE_RE = re.compile(r"\b[A-ZÇĞİÖŞÜ0-9]{1,8}-[A-ZÇĞİÖŞÜ0-9]{2,6}(?:-[A-ZÇĞİÖŞÜ0-9]{2,6})*\b", re.IGNORECASE)
_RESTRICTIVE_FILTER_RE = re.compile(
    r"\b(?:sadece|yalnizca|yalniz)\s+([a-z0-9çğıöşü]+(?:\s+[a-z0-9çğıöşü]+){0,2})",
    re.IGNORECASE,
)

_SAME_YEAR_MARKERS = (
    "ayni yil",
    "o yil",
    "ayni donem",
    "o donem",
    "ayni senenin",
    "ayni sene",
)
_OTHER_DOC_MARKERS = (
    "diger belge",
    "oteki belge",
    "diger dosya",
    "oteki dosya",
    "diger sozlesme",
    "oteki sozlesme",
    "diger rapor",
    "ikinci belge",
    "ikinci dosya",
    "digeri",
    "oteki",
)
_SAME_DOC_MARKERS = (
    "bu belge",
    "bu dosya",
    "bu sozlesme",
    "bu rapor",
    "ayni belge",
    "ayni dosya",
    "ayni sozlesme",
    "o belge",
    "o dosya",
    "yukaridaki belge",
    "bunun ",
    "bununla",
    "belgenin tamam",
    "raporun tamam",
)
_ELLIPTICAL_PREFIXES = (
    "peki",
    "ya ",
    "simdi",
    "yalnizca",
    "yalniz",
    "sadece",
    "ayni ",
    "bunun ",
    "o yil",
    "diger ",
    "oteki ",
)
_STOP_ONLY = {
    "peki", "ya", "simdi", "icin", "ile", "ve", "veya", "olan", "ait", "gore",
    "sadece", "yalnizca", "yalniz", "ayni", "yil", "yili", "yilinda", "yilin", "yila",
    "donem", "donemi", "doneminde", "belge", "belgesi", "belgeyi", "belgede",
    "dosya", "dosyasi", "dosyayi", "dosyada",
    "nedir", "nelerdir", "nasil", "kac", "kactir", "ne", "kadar", "olur",
}


@dataclass
class PreparedConversationContext:
    """Tüm sorgu/araştırma/asistan modlarının tükettiği ortak bağlam sonucu."""

    session_id: Optional[str]
    original_query: str
    resolved_query: str
    prior_doc_ids: list[int] = field(default_factory=list)
    prior_files: list[dict[str, Any]] = field(default_factory=list)
    target_doc_ids: list[int] = field(default_factory=list)
    target_file_names: list[str] = field(default_factory=list)
    excluded_doc_ids: list[int] = field(default_factory=list)
    resolved_entities: list[str] = field(default_factory=list)
    resolved_years: list[str] = field(default_factory=list)
    active_filters: dict[str, Any] = field(default_factory=dict)
    context_used: dict[str, Any] = field(default_factory=dict)
    needs_clarification: bool = False
    clarification_question: Optional[str] = None
    clarification_options: list[str] = field(default_factory=list)
    sanitized_history: list[dict[str, str]] = field(default_factory=list)


class ConversationContextService:
    """B07 — Oturum bazlı ortak konuşma bağlamı ve referans çözümleyicisi."""

    def __init__(self, catalog: Optional[CatalogModel] = None) -> None:
        self.catalog = catalog

    @staticmethod
    def _extract_codes(text: str) -> list[str]:
        matches = _CODE_RE.findall(text or "")
        return list(dict.fromkeys(m.upper() for m in matches if any(ch.isdigit() for ch in m)))

    @staticmethod
    def _extract_years(text: str) -> list[str]:
        return list(dict.fromkeys(_YEAR_RE.findall(text or "")))

    @staticmethod
    def _extract_role_filter(text: str) -> Optional[str]:
        norm = normalize_turkish((text or "").lower())
        m = _RESTRICTIVE_FILTER_RE.search(norm)
        if not m:
            return None
        phrase = m.group(1).strip()
        # Trim trailing generic connector/question words
        parts = [
            p for p in phrase.split()
            if p not in {"icin", "olan", "ait", "gore", "nedir", "nelerdir", "kac", "toplam", "ortalama", "belge", "dosya"}
        ]
        if not parts:
            return None
        return " ".join(parts)

    def _find_named_docs_in_text(self, text: str) -> list[dict[str, Any]]:
        if self.catalog is None or not (text or "").strip():
            return []
        norm_q = normalize_turkish(text.lower())
        q_words = set(re.findall(r"[a-z0-9]+", norm_q))
        generic = {
            "belge", "belgesi", "dosya", "dosyasi", "rapor", "raporu",
            "sozlesme", "sozlesmesi", "ornek", "ozet", "ozeti", "kayit",
        }
        docs = [
            d for d in self.catalog.get_all_documents()
            if d.get("is_indexed") == 1 and not d.get("is_deleted")
        ]
        matched: list[tuple[float, dict[str, Any]]] = []
        for d in docs:
            fname = str(d.get("file_name") or "")
            norm_fname = normalize_turkish(fname.lower())
            if norm_fname and norm_fname in norm_q:
                matched.append((10.0, d))
                continue
            stem = fname.rsplit(".", 1)[0]
            norm_stem = normalize_turkish(stem.lower())
            tokens = [
                t for t in re.split(r"[^a-z0-9]+", norm_stem)
                if len(t) >= 4 and not t.isdigit() and t not in generic
            ]
            score = 0.0
            for tok in tokens:
                if tok in q_words:
                    score += 2.0
                elif len(tok) >= 5 and any(qw.startswith(tok[:5]) or tok.startswith(qw[:5]) for qw in q_words if len(qw) >= 5):
                    score += 1.5
            if score >= 2.0:
                matched.append((score, d))
        matched.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "doc_id": int(d["id"]),
                "file_name": str(d["file_name"]),
                "version_id": None,
            }
            for _, d in matched
        ]

    @staticmethod
    def _merge_file_entry(pool: list[dict[str, Any]], entry: dict[str, Any]) -> None:
        did = entry.get("doc_id")
        if did is None:
            return
        try:
            doc_id = int(did)
        except (TypeError, ValueError):
            return
        fname = str(entry.get("file_name") or "").strip()
        ver_id = entry.get("version_id")
        for existing in pool:
            if existing["doc_id"] == doc_id:
                if not existing.get("file_name") and fname:
                    existing["file_name"] = fname
                if existing.get("version_id") is None and ver_id is not None:
                    existing["version_id"] = ver_id
                return
        pool.append({"doc_id": doc_id, "file_name": fname or f"Belge #{doc_id}", "version_id": ver_id})

    @staticmethod
    def _build_sanitized_history(prior_messages: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
        """Önceki asistan metnini ham kanıt yerine koymadan, güvenli sohbet özeti üretir."""
        out: list[dict[str, str]] = []
        for msg in list(prior_messages)[-8:]:
            role = str(msg.get("role") or "user").lower()
            content = str(msg.get("content") or "").strip()
            if role == "user":
                if content:
                    out.append({"role": "user", "content": content[:1400]})
            else:
                cites = [
                    c for c in (msg.get("citations") or [])
                    if isinstance(c, dict) and (c.get("file_name") or c.get("doc_id"))
                ]
                cite_desc = ", ".join(
                    f"{c.get('file_name') or 'Belge'} (doc_id={c.get('doc_id')}"
                    + (f", v={c.get('version_id')}" if c.get("version_id") is not None else "")
                    + ")"
                    for c in cites[:6]
                )
                ctx_info = ((msg.get("coverage") or {}).get("context_used") or {})
                filt_desc = ctx_info.get("active_filters") or {}
                parts = []
                if cite_desc:
                    parts.append(f"Dayanak belgeler: {cite_desc}")
                if filt_desc:
                    parts.append(f"Önceki filtreler: {filt_desc}")
                parts.append(
                    "Not: Önceki model yanıtı kanıt değildir; her sayısal değer ve hüküm güncel arşiv araçlarıyla doğrulanmalıdır."
                )
                out.append({"role": "assistant", "content": " | ".join(parts)})
        return out

    def prepare(
        self,
        *,
        session_id: Optional[str],
        current_query: str,
        prior_messages: Optional[Sequence[dict[str, Any]]] = None,
        explicit_filters: Optional[dict[str, Any]] = None,
    ) -> PreparedConversationContext:
        raw_q = (current_query or "").strip()
        if not raw_q:
            return PreparedConversationContext(session_id=session_id, original_query="", resolved_query="")

        history = list(prior_messages or [])
        if self.catalog is not None and session_id and not history:
            # Strict session scoping: only read messages belonging to this exact session_id
            history = self.catalog.get_session_context_messages(session_id, limit_messages=12)

        # 1. Extract grounded context exclusively from THIS session's history
        session_files: list[dict[str, Any]] = []
        last_turn_files: list[dict[str, Any]] = []
        prior_years: list[str] = []
        prior_codes: list[str] = []
        prior_roles: list[str] = []
        prior_user_topics: list[str] = []

        for msg in history:
            role = str(msg.get("role") or "user").lower()
            content = str(msg.get("content") or "").strip()
            if role == "user":
                for y in self._extract_years(content):
                    if y not in prior_years:
                        prior_years.append(y)
                for c in self._extract_codes(content):
                    if c not in prior_codes:
                        prior_codes.append(c)
                rf = self._extract_role_filter(content)
                if rf and rf not in prior_roles:
                    prior_roles.append(rf)
                named_in_u = self._find_named_docs_in_text(content)
                for d in named_in_u:
                    self._merge_file_entry(session_files, d)
                if named_in_u:
                    last_turn_files = list(named_in_u)
                if content:
                    prior_user_topics.append(content)
            else:
                # Assistant turn: ONLY read grounded citations and verified structured context/filters!
                cites = [c for c in (msg.get("citations") or []) if isinstance(c, dict)]
                turn_cited: list[dict[str, Any]] = []
                for c in cites:
                    if c.get("source_type") == "web" or c.get("doc_id") is None:
                        continue
                    entry = {
                        "doc_id": int(c["doc_id"]),
                        "file_name": str(c.get("file_name") or ""),
                        "version_id": c.get("version_id"),
                    }
                    self._merge_file_entry(session_files, entry)
                    self._merge_file_entry(turn_cited, entry)
                if turn_cited:
                    last_turn_files = turn_cited
                cov_ctx = ((msg.get("coverage") or {}).get("context_used") or {})
                prev_filters = cov_ctx.get("active_filters") or {}
                if prev_filters.get("year") and str(prev_filters["year"]) not in prior_years:
                    prior_years.append(str(prev_filters["year"]))
                if prev_filters.get("role") and str(prev_filters["role"]) not in prior_roles:
                    prior_roles.append(str(prev_filters["role"]))

        sanitized_hist = self._build_sanitized_history(history)
        norm_q = normalize_turkish(raw_q.lower())

        # 2. Detect explicit parameters/overrides in current query
        curr_years = self._extract_years(raw_q)
        curr_codes = self._extract_codes(raw_q)
        curr_role = self._extract_role_filter(raw_q)
        curr_named_docs = self._find_named_docs_in_text(raw_q)

        active_filters: dict[str, Any] = dict(explicit_filters or {})
        overridden_filters: dict[str, Any] = {}
        used_sources: list[str] = []

        # Year resolution (User override NEVER gets clobbered by prior year)
        resolved_years: list[str] = []
        wants_same_year = any(m in norm_q for m in _SAME_YEAR_MARKERS)
        if curr_years:
            resolved_years = list(curr_years)
            active_filters["year"] = curr_years[-1]
            if prior_years and prior_years[-1] not in curr_years:
                overridden_filters["year"] = {"from": prior_years[-1], "to": curr_years[-1]}
        elif wants_same_year:
            if len(prior_years) == 1 or (len(prior_years) > 1 and history):
                chosen_y = prior_years[-1]
                resolved_years = [chosen_y]
                active_filters["year"] = chosen_y
                used_sources.append(f"year={chosen_y}")
            else:
                return PreparedConversationContext(
                    session_id=session_id,
                    original_query=raw_q,
                    resolved_query=raw_q,
                    prior_doc_ids=[d["doc_id"] for d in session_files],
                    prior_files=session_files,
                    needs_clarification=True,
                    clarification_question="Önceki sohbette hangi yılı kastettiğiniz net bulunamadı; lütfen yılı (ör. 2024) belirtin.",
                    context_used={
                        "session_id": session_id,
                        "applied": False,
                        "needs_clarification": True,
                        "reason": "missing_prior_year",
                    },
                    sanitized_history=sanitized_hist,
                )

        # Role / restrictive filter resolution (User override ALWAYS wins)
        if curr_role:
            active_filters["role"] = curr_role
            if prior_roles and prior_roles[-1] != curr_role:
                overridden_filters["role"] = {"from": prior_roles[-1], "to": curr_role}
        elif prior_roles and (wants_same_year or any(m in norm_q for m in _OTHER_DOC_MARKERS + _SAME_DOC_MARKERS)):
            # Only carry restrictive role if query doesn't explicitly widen scope
            if not any(w in norm_q for w in ("tum personel", "herkes", "butun", "tumu", "genel")):
                active_filters["role"] = prior_roles[-1]
                used_sources.append(f"role={prior_roles[-1]}")

        # 3. Document reference resolution
        wants_other_doc = any(m in norm_q for m in _OTHER_DOC_MARKERS)
        wants_same_doc = (not wants_other_doc) and any(m in norm_q for m in _SAME_DOC_MARKERS)

        target_docs: list[dict[str, Any]] = []
        excluded_doc_ids: list[int] = []

        if curr_named_docs and not wants_other_doc:
            target_docs = curr_named_docs
            if session_files and {d["doc_id"] for d in session_files} != {d["doc_id"] for d in curr_named_docs}:
                overridden_filters["documents"] = [d["file_name"] for d in curr_named_docs]
        elif wants_other_doc:
            # Resolve "diğer belge" strictly from THIS session's discussed/cited docs
            last_ids = {d["doc_id"] for d in last_turn_files}
            remaining = [d for d in session_files if d["doc_id"] not in last_ids]
            if len(session_files) >= 2 and len(remaining) == 1:
                target_docs = [remaining[0]]
                excluded_doc_ids = sorted(last_ids)
                used_sources.append(f"other_doc={remaining[0]['file_name']}")
            else:
                # Ambiguous: either <=1 doc in session or >1 candidate remaining docs
                candidate_names = [d["file_name"] for d in (remaining if remaining else session_files)]
                if not candidate_names and self.catalog is not None:
                    candidate_names = [
                        str(d["file_name"])
                        for d in self.catalog.get_all_documents()
                        if d.get("is_indexed") == 1 and not d.get("is_deleted")
                    ][:4]
                opts = candidate_names[:4]
                opts_txt = f" ({', '.join(opts)})" if opts else ""
                return PreparedConversationContext(
                    session_id=session_id,
                    original_query=raw_q,
                    resolved_query=raw_q,
                    prior_doc_ids=[d["doc_id"] for d in session_files],
                    prior_files=session_files,
                    needs_clarification=True,
                    clarification_question=f"'Diğer belge' ifadesi birden fazla aday nedeniyle belirsiz. Hangi belgeyi kastediyorsunuz{opts_txt}?",
                    clarification_options=opts,
                    context_used={
                        "session_id": session_id,
                        "applied": False,
                        "needs_clarification": True,
                        "reason": "ambiguous_other_document",
                        "candidates": opts,
                    },
                    sanitized_history=sanitized_hist,
                )
        elif wants_same_doc:
            if len(last_turn_files) == 1:
                target_docs = [last_turn_files[0]]
                used_sources.append(f"same_doc={last_turn_files[0]['file_name']}")
            elif len(last_turn_files) > 1:
                opts = [d["file_name"] for d in last_turn_files[:4]]
                return PreparedConversationContext(
                    session_id=session_id,
                    original_query=raw_q,
                    resolved_query=raw_q,
                    prior_doc_ids=[d["doc_id"] for d in session_files],
                    prior_files=session_files,
                    needs_clarification=True,
                    clarification_question=f"Önceki adımda birden fazla belge kullanıldı ({', '.join(opts)}). Hangisini inceleyeyim?",
                    clarification_options=opts,
                    context_used={
                        "session_id": session_id,
                        "applied": False,
                        "needs_clarification": True,
                        "reason": "ambiguous_this_document",
                        "candidates": opts,
                    },
                    sanitized_history=sanitized_hist,
                )
            elif len(session_files) == 1:
                target_docs = [session_files[0]]
                used_sources.append(f"same_doc={session_files[0]['file_name']}")
            else:
                return PreparedConversationContext(
                    session_id=session_id,
                    original_query=raw_q,
                    resolved_query=raw_q,
                    prior_doc_ids=[],
                    prior_files=[],
                    needs_clarification=True,
                    clarification_question="Bu sohbette henüz referans verilecek bir belge seçilmedi. Lütfen belge adını veya kodunu belirtin.",
                    context_used={
                        "session_id": session_id,
                        "applied": False,
                        "needs_clarification": True,
                        "reason": "missing_prior_document",
                    },
                    sanitized_history=sanitized_hist,
                )

        # 4. Elliptical short follow-up resolution (e.g., "sadece mühendisler", "2025 için?")
        meaningful_words = [
            w for w in re.findall(r"[a-z0-9]+", norm_q)
            if w not in _STOP_ONLY and not _YEAR_RE.fullmatch(w)
        ]
        is_short_followup = bool(
            history
            and (
                curr_role is not None
                or wants_same_year
                or wants_other_doc
                or wants_same_doc
                or (bool(curr_years) and len(meaningful_words) <= 2)
                or any(norm_q.startswith(pfx) for pfx in _ELLIPTICAL_PREFIXES)
            )
            and len(meaningful_words) <= 4
        )
        carried_topic = ""
        if is_short_followup and prior_user_topics:
            # Find the most substantive prior user turn (not itself just a 1-2 word filter)
            for prev_u in reversed(prior_user_topics):
                if len(prev_u.split()) >= 2:
                    carried_topic = prev_u
                    break
            if not target_docs and not curr_named_docs:
                if len(last_turn_files) == 1:
                    target_docs = [last_turn_files[0]]
                    used_sources.append(f"carried_doc={last_turn_files[0]['file_name']}")
                elif len(session_files) == 1:
                    target_docs = [session_files[0]]
                    used_sources.append(f"carried_doc={session_files[0]['file_name']}")
            if not resolved_years and prior_years and not curr_years:
                resolved_years = [prior_years[-1]]
                active_filters["year"] = prior_years[-1]
                used_sources.append(f"carried_year={prior_years[-1]}")

        # 5. Build explicit, unambiguous resolved_query
        resolved_parts: list[str] = []
        if target_docs:
            doc_names_str = ", ".join(d["file_name"] for d in target_docs)
            active_filters["documents"] = [d["file_name"] for d in target_docs]
            resolved_parts.append(f"{doc_names_str}")
        elif curr_codes:
            resolved_parts.append(" ".join(curr_codes))
        elif is_short_followup and prior_codes:
            resolved_parts.append(" ".join(prior_codes))

        if resolved_years and not any(y in raw_q for y in resolved_years):
            resolved_parts.append(f"{resolved_years[-1]}")

        if active_filters.get("role") and str(active_filters["role"]) not in norm_q:
            resolved_parts.append(f"sadece {active_filters['role']}")

        # Replace vague markers cleanly when forming explicit search text
        explicit_base = raw_q
        if target_docs and (wants_other_doc or wants_same_doc):
            doc_names_str = ", ".join(d["file_name"] for d in target_docs)
            explicit_base = re.sub(
                r"\b(?:diğer|diger|öteki|oteki|ikinci)\s+(?:belge(?:yi|de|nin|si|ler)?|dosya(?:yı|yi|da|nın|nin|sı|si)?|sözleşme(?:yi|de|nin)?|sozlesme(?:yi|de|nin)?|rapor(?:u|da|un)?|belge|dosya)\b|\b(?:diğeri|digeri|öteki|oteki)\b",
                doc_names_str,
                explicit_base,
                flags=re.IGNORECASE,
            )
            explicit_base = re.sub(
                r"\b(?:bu|aynı|ayni|o|yukarıdaki|yukaridaki)\s+(?:belge(?:yi|de|nin|si)?|dosya(?:yı|yi|da|nın|nin|sı|si)?|sözleşme(?:yi|de|nin)?|sozlesme(?:yi|de|nin)?|rapor(?:u|da|un)?)\b|\bbunun\b",
                doc_names_str,
                explicit_base,
                flags=re.IGNORECASE,
            )
        if resolved_years and wants_same_year:
            explicit_base = re.sub(
                r"\b(?:aynı|ayni|o)\s+(?:yıl(?:da|ın|ı|a)?|yil(?:da|in|i|a)?|dönem(?:de|in|i)?|donem(?:de|in|i)?|sene(?:de|nin|yi)?)\b",
                f"{resolved_years[-1]} yılı",
                explicit_base,
                flags=re.IGNORECASE,
            )

        if carried_topic and not any(w in norm_q for w in ("ozet", "karsilastir", "nedir", "toplam", "ortalama", "hesapla")):
            # Strip conflicting old year/role from carried topic before combining
            cleaned_topic = _YEAR_RE.sub("", carried_topic)
            cleaned_topic = _RESTRICTIVE_FILTER_RE.sub("", cleaned_topic)
            cleaned_topic = " ".join(cleaned_topic.split()).strip(" ,.-")
            if cleaned_topic:
                explicit_base = f"{cleaned_topic} ({explicit_base})"
                used_sources.append("carried_topic")

        if resolved_parts:
            extra_tokens = [
                p for p in resolved_parts
                if p.lower() not in explicit_base.lower()
            ]
            resolved_query = (f"{' · '.join(extra_tokens)} — {explicit_base}" if extra_tokens else explicit_base)
        else:
            resolved_query = explicit_base

        applied = bool(used_sources or overridden_filters or resolved_query != raw_q or target_docs)
        context_used = {
            "session_id": session_id,
            "applied": applied,
            "used_sources": used_sources,
            "resolved_query": resolved_query,
            "target_doc_ids": [d["doc_id"] for d in target_docs],
            "target_file_names": [d["file_name"] for d in target_docs],
            "active_filters": active_filters,
            "overridden_filters": overridden_filters,
            "used_prior_turns": len(history),
            "needs_clarification": False,
        }

        return PreparedConversationContext(
            session_id=session_id,
            original_query=raw_q,
            resolved_query=resolved_query,
            prior_doc_ids=[d["doc_id"] for d in session_files],
            prior_files=session_files,
            target_doc_ids=[d["doc_id"] for d in target_docs],
            target_file_names=[d["file_name"] for d in target_docs],
            excluded_doc_ids=excluded_doc_ids,
            resolved_entities=list(dict.fromkeys(curr_codes or prior_codes)),
            resolved_years=resolved_years,
            active_filters=active_filters,
            context_used=context_used,
            needs_clarification=False,
            clarification_question=None,
            sanitized_history=sanitized_hist,
        )
