"""İstanbulzemin AI — Ortak Yanıt Sözleşmesi ve Kaynak Zenginleştirme Katmanı (B01)."""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

from services.answer_validation import deduplicate_citations_by_sha256
from services.password_vault_service import has_vault_sources

STATUS_COMPLETED = "completed"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_NEEDS_CLARIFICATION = "needs_clarification"
STATUS_CANCELLED = "cancelled"
VALID_STATUSES = {
    STATUS_COMPLETED,
    STATUS_PARTIAL,
    STATUS_FAILED,
    STATUS_NEEDS_CLARIFICATION,
    STATUS_CANCELLED,
}


def normalize_status(raw: Optional[str]) -> str:
    val = str(raw or "").strip().lower()
    return val if val in VALID_STATUSES else STATUS_PARTIAL


def enrich_citations(
    citations: Sequence[dict[str, Any]],
    catalog: Optional[Any] = None,
) -> list[dict[str, Any]]:
    """Kaynak listesini sürüm, SHA-256 özeti ve karakter/hücre konumuyla zenginleştirir."""
    if not citations:
        return []

    doc_meta_cache: dict[int, dict[str, Any]] = {}
    ver_meta_cache: dict[int, dict[str, Any]] = {}
    chunk_meta_cache: dict[tuple[int, Optional[int], int], dict[str, Any]] = {}
    cell_rows_cache: dict[tuple[int, int], list[dict[str, Any]]] = {}

    if catalog is not None and getattr(catalog, "_conn", None) is not None:
        conn = catalog._conn
        doc_ids = sorted({int(c["doc_id"]) for c in citations if c.get("doc_id") is not None})
        if doc_ids:
            placeholders = ",".join("?" for _ in doc_ids)
            rows = conn.execute(
                f"""
                SELECT d.id AS doc_id, d.file_name AS file_name, d.file_path AS file_path, d.sha256 AS doc_sha256,
                       v.id AS version_id, v.sha256 AS version_sha256
                FROM documents d
                LEFT JOIN document_versions v
                  ON v.doc_id = d.id
                 AND (
                     (d.searchable_version_id IS NOT NULL AND v.id = d.searchable_version_id)
                     OR (d.searchable_version_id IS NULL AND COALESCE(d.vector_status, 'unmeasured') != 'activation_pending' AND v.is_active = 1)
                 )
                WHERE d.id IN ({placeholders})
                """,
                tuple(doc_ids),
            ).fetchall()
            for r in rows:
                doc_meta_cache[int(r["doc_id"])] = {
                    "file_name": str(r["file_name"] or ""),
                    "file_path": str(r["file_path"] or ""),
                    "version_id": int(r["version_id"]) if r["version_id"] is not None else None,
                    "sha256": r["version_sha256"] or r["doc_sha256"],
                }

        explicit_vids = sorted({int(c["version_id"]) for c in citations if c.get("version_id") is not None})
        if explicit_vids:
            v_placeholders = ",".join("?" for _ in explicit_vids)
            v_rows = conn.execute(
                f"SELECT id, doc_id, sha256 FROM document_versions WHERE id IN ({v_placeholders})",
                tuple(explicit_vids),
            ).fetchall()
            for r in v_rows:
                ver_meta_cache[int(r["id"])] = {
                    "doc_id": int(r["doc_id"]),
                    "sha256": r["sha256"],
                }

        chunk_keys = [
            (int(c["doc_id"]), int(c["chunk_index"]))
            for c in citations
            if c.get("doc_id") is not None and c.get("chunk_index") is not None
        ]
        if chunk_keys:
            unique_dids = sorted({k[0] for k in chunk_keys})
            placeholders = ",".join("?" for _ in unique_dids)
            searchable_sql = (
                catalog._searchable_version_sql("d", "c")
                if hasattr(catalog, "_searchable_version_sql")
                else "c.version_id IN (SELECT id FROM document_versions WHERE is_active = 1)"
            )
            explicit_chunk_versions = f" OR c.version_id IN ({','.join('?' for _ in explicit_vids)})" if explicit_vids else ""
            c_rows = conn.execute(
                f"""
                SELECT c.id AS chunk_id, c.doc_id, c.chunk_index, c.version_id, c.section_id,
                       c.page_number, c.char_start, c.char_end, c.text
                FROM chunks c
                JOIN documents d ON d.id = c.doc_id
                WHERE c.doc_id IN ({placeholders})
                  AND d.is_deleted = 0
                  AND ({searchable_sql}{explicit_chunk_versions})
                """,
                (*unique_dids, *explicit_vids),
            ).fetchall()
            for r in c_rows:
                chunk_meta_cache[(int(r["doc_id"]), r["version_id"], int(r["chunk_index"]))] = {
                    "chunk_id": int(r["chunk_id"]) if r["chunk_id"] is not None else None,
                    "version_id": int(r["version_id"]) if r["version_id"] is not None else None,
                    "section_id": r["section_id"],
                    "page_number": r["page_number"],
                    "char_start": int(r["char_start"]) if r["char_start"] is not None else None,
                    "char_end": int(r["char_end"]) if r["char_end"] is not None else None,
                    "text": str(r["text"] or ""),
                }

    def _load_cells(did: int, vid: Optional[int]) -> list[dict[str, Any]]:
        if catalog is None or getattr(catalog, "_conn", None) is None or vid is None:
            return []
        key = (did, int(vid))
        if key not in cell_rows_cache:
            try:
                rows = catalog._conn.execute(
                    """
                    SELECT sheet_name, cell_address, row_index, raw_value, cached_value, column_header
                    FROM cells
                    WHERE doc_id = ? AND version_id = ?
                    ORDER BY sheet_name ASC, row_index ASC, col_index ASC
                    LIMIT 400
                    """,
                    (did, int(vid)),
                ).fetchall()
                cell_rows_cache[key] = [dict(r) for r in rows]
            except Exception:
                cell_rows_cache[key] = []
        return cell_rows_cache[key]

    enriched: list[dict[str, Any]] = []
    for raw in citations:
        item = dict(raw)
        doc_id = item.get("doc_id")
        if doc_id is not None:
            try:
                did = int(doc_id)
            except (TypeError, ValueError):
                did = None
            if did is not None:
                explicit_vid = item.get("version_id")
                if explicit_vid is not None:
                    try:
                        v_meta = ver_meta_cache.get(int(explicit_vid), {})
                    except (TypeError, ValueError):
                        v_meta = {}
                    if not item.get("sha256") and v_meta.get("sha256"):
                        item["sha256"] = v_meta["sha256"]

                d_meta = doc_meta_cache.get(did, {})
                if not item.get("file_name") and d_meta.get("file_name"):
                    item["file_name"] = d_meta["file_name"]
                if not item.get("file_path") and d_meta.get("file_path"):
                    item["file_path"] = d_meta["file_path"]
                if item.get("version_id") is None and d_meta.get("version_id") is not None:
                    item["version_id"] = d_meta["version_id"]
                if not item.get("sha256") and d_meta.get("sha256"):
                    item["sha256"] = d_meta["sha256"]

                c_idx = item.get("chunk_index")
                if c_idx is not None:
                    try:
                        lookup_vid = int(item["version_id"]) if item.get("version_id") is not None else None
                        c_meta = chunk_meta_cache.get((did, lookup_vid, int(c_idx)), {})
                    except (TypeError, ValueError):
                        c_meta = {}
                    for k in ("chunk_id", "version_id", "section_id", "page_number", "char_start", "char_end"):
                        if item.get(k) is None and c_meta.get(k) is not None:
                            item[k] = c_meta[k]
                    if not item.get("snippet") and c_meta.get("text"):
                        item["snippet"] = str(c_meta["text"])[:400]
                    if not item.get("excerpt") and c_meta.get("text"):
                        item["excerpt"] = str(c_meta["text"])[:1200]
                    if item.get("source_id") is None and c_meta.get("chunk_id") is not None:
                        item["source_id"] = c_meta["chunk_id"]
                    if item.get("level") is None and c_meta.get("chunk_id") is not None:
                        item["level"] = 3

                fname_low = str(item.get("file_name") or d_meta.get("file_name") or "").lower()
                is_excel = fname_low.endswith((".xlsx", ".xls", ".csv")) or bool(item.get("sheet_name") or item.get("cell_address"))
                if is_excel and item.get("row_index") is None and (not item.get("sheet_name") or not item.get("cell_address") or item.get("source_value") is None):
                    cells_list = _load_cells(did, item.get("version_id"))
                    if cells_list:
                        want_sheet = str(item.get("sheet_name") or item.get("section_title") or "").strip().casefold()
                        want_cell = str(item.get("cell_address") or "").strip().casefold()
                        snip_txt = str(item.get("snippet") or item.get("excerpt") or "").casefold()
                        matched_cell: Optional[dict[str, Any]] = None
                        if want_cell:
                            for cr in cells_list:
                                if str(cr.get("cell_address") or "").strip().casefold() == want_cell and (
                                    not want_sheet or want_sheet in str(cr.get("sheet_name") or "").casefold()
                                ):
                                    matched_cell = cr
                                    break
                        if matched_cell is None and not want_cell and snip_txt:
                            excerpt_matches = []
                            for cr in cells_list:
                                sh = str(cr.get("sheet_name") or "")
                                if want_sheet and want_sheet not in sh.casefold():
                                    continue
                                val = str(cr.get("cached_value") if cr.get("cached_value") not in (None, "") else cr.get("raw_value") or "").strip()
                                if val and len(val) >= 2 and val.casefold() in snip_txt and int(cr.get("row_index") or 0) > 0:
                                    excerpt_matches.append(cr)
                            if len(excerpt_matches) == 1:
                                matched_cell = excerpt_matches[0]
                        if matched_cell is not None:
                            if not item.get("sheet_name") and matched_cell.get("sheet_name"):
                                item["sheet_name"] = matched_cell["sheet_name"]
                            if not item.get("cell_address") and matched_cell.get("cell_address"):
                                item["cell_address"] = matched_cell["cell_address"]
                            if item.get("source_value") is None:
                                item["source_value"] = (
                                    matched_cell.get("cached_value")
                                    if matched_cell.get("cached_value") not in (None, "")
                                    else matched_cell.get("raw_value")
                                )

        if item.get("source_id") is None and item.get("chunk_id") is not None:
            item["source_id"] = item["chunk_id"]
        if item.get("level") is None and item.get("source_id") is not None:
            item["level"] = 3

        raw_excerpt = str(item.get("excerpt") or "").strip()
        raw_snippet = str(item.get("snippet") or "").strip()
        if not raw_excerpt and raw_snippet:
            item["excerpt"] = raw_snippet
        elif not raw_snippet and raw_excerpt:
            item["snippet"] = raw_excerpt

        if not item.get("source_type"):
            item["source_type"] = "web" if item.get("url") and not item.get("doc_id") else "archive"
        if item["source_type"] == "web":
            item.setdefault("accessed_at", None)
        item.setdefault("version_id", None)
        item.setdefault("sha256", None)
        item.setdefault("section_id", None)
        item.setdefault("char_start", None)
        item.setdefault("char_end", None)
        item.setdefault("sheet_name", None)
        item.setdefault("cell_address", None)
        item.setdefault("source_value", None)
        item.setdefault("excerpt", str(item.get("snippet") or ""))
        enriched.append(item)

    return deduplicate_citations_by_sha256(enriched)


def build_coverage(
    *,
    mode: str,
    knowledge_type: str,
    citations: Sequence[dict[str, Any]],
    verified: bool,
    numeric_verified: bool = True,
    semantic_verified: bool = True,
    truncated: bool = False,
    missing_evidence: bool = False,
    validation_rejected: bool = False,
    evidence_char_count: int = 0,
    extra_coverage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    attached_count = sum(1 for c in citations if c.get("source_type") == "attached")
    archive_count = sum(1 for c in citations if c.get("source_type") not in {"web", "email", "vault", "attached"})
    web_count = sum(1 for c in citations if c.get("source_type") == "web")
    email_count = sum(1 for c in citations if c.get("source_type") == "email")
    vault_count = sum(1 for c in citations if c.get("source_type") == "vault")
    cov: dict[str, Any] = {
        "mode": mode,
        "knowledge_type": knowledge_type,
        "sources_count": len(citations),
        "archive_sources_count": archive_count,
        "attached_sources_count": attached_count,
        "web_sources_count": web_count,
        "email_sources_count": email_count,
        "vault_sources_count": vault_count,
        "verified": bool(verified),
        "numeric_verified": bool(numeric_verified),
        "semantic_verified": bool(semantic_verified),
        "truncated": bool(truncated),
        "missing_evidence": bool(missing_evidence),
        "validation_rejected": bool(validation_rejected),
        "evidence_char_count": int(max(0, evidence_char_count)),
    }
    if extra_coverage:
        for k, v in extra_coverage.items():
            if k not in cov or v is not None:
                cov[k] = v
    return cov


def resolve_response_status(
    *,
    has_answer: bool,
    abstained: bool,
    verified: bool,
    truncated: bool = False,
    stream_error: bool = False,
    missing_evidence: bool = False,
    needs_clarification: bool = False,
    validation_rejected: bool = False,
    is_fallback: bool = False,
    budget_exceeded: bool = False,
    cancelled: bool = False,
) -> str:
    """Ortak sonuç sözleşmesi durumunu belirler; hata/kesilme/reddedilme asla `completed` olmaz."""
    if cancelled:
        return STATUS_CANCELLED
    if not has_answer or validation_rejected or (stream_error and is_fallback) or (budget_exceeded and abstained):
        return STATUS_FAILED
    if needs_clarification:
        return STATUS_NEEDS_CLARIFICATION
    if truncated or stream_error or not verified or missing_evidence or abstained or is_fallback or budget_exceeded:
        return STATUS_PARTIAL
    return STATUS_COMPLETED


def _simplify_table_row(line: str) -> str:
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    cells = [c for c in cells if c]
    if not cells:
        return ""
    if len(cells) == 2:
        return f"{cells[0]}: {cells[1]}"
    return " · ".join(cells)


def _extract_short_answer(answer_text: str, max_chars: int = 320) -> str:
    """Yanıt metninden iki nokta girişi, başlık, liste ve tabloları koruyarak kısa özet çıkarır."""
    clean_answer = (answer_text or "").strip()
    if not clean_answer:
        return ""

    def _is_table_sep(ln: str) -> bool:
        return bool(re.fullmatch(r"[\s|:\-]+", ln)) and "-" in ln

    def _is_list_item(ln: str) -> bool:
        return bool(re.match(r"^(?:[-*•]+|\d+[.)])\s+", ln))

    def _ends_with_colon(ln: str) -> bool:
        plain = re.sub(r"[*_`]+$", "", ln.strip()).rstrip()
        return plain.endswith(":")

    def _is_short_label(ln: str) -> bool:
        plain = re.sub(r"[*_`#]+", "", ln).strip()
        if not plain or len(plain) > 48:
            return False
        return plain[-1] not in ".!?…"

    parts: list[str] = []
    headings_fallback: list[str] = []
    collecting = False
    list_mode = False
    table_mode = False

    for raw_line in clean_answer.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            if parts and not collecting and not table_mode and not list_mode:
                break
            if parts and (list_mode or table_mode):
                break
            continue

        if stripped in {"---", "***", "___"} or _is_table_sep(stripped):
            continue

        if stripped.startswith("#"):
            heading_txt = stripped.lstrip("#").strip()
            if heading_txt:
                headings_fallback.append(heading_txt)
            if parts and not collecting:
                break
            continue

        if stripped.startswith(">"):
            stripped = stripped.lstrip(">").strip()
            if not stripped:
                continue

        is_tbl = stripped.startswith("|") or ("|" in stripped and stripped.count("|") >= 2)
        if is_tbl:
            row_txt = _simplify_table_row(stripped)
            if not row_txt:
                continue
            parts.append(row_txt)
            table_mode = True
            collecting = True
        elif _is_list_item(stripped):
            parts.append(stripped)
            list_mode = True
            collecting = True
        else:
            if parts and not collecting:
                break
            parts.append(stripped)
            if len(parts) == 1:
                if _ends_with_colon(stripped) or _is_short_label(stripped):
                    collecting = True
                else:
                    break
            else:
                if _ends_with_colon(stripped):
                    collecting = True
                elif not list_mode and not table_mode:
                    collecting = False
                    break

        sep = "; " if table_mode else " "
        if len(sep.join(parts)) >= max_chars:
            break

    if not parts:
        first_para = " — ".join(headings_fallback) if headings_fallback else clean_answer
    elif table_mode:
        if len(parts) >= 2 and _ends_with_colon(parts[0]):
            first_para = f"{parts[0]} {'; '.join(parts[1:])}"
        else:
            first_para = "; ".join(parts)
    else:
        first_para = " ".join(parts)

    if len(first_para) <= max_chars:
        return first_para
    cut_limit = max(1, max_chars - 3)
    cut = first_para[:cut_limit].rstrip()
    last_space = cut.rfind(" ")
    if last_space >= cut_limit // 2:
        cut = cut[:last_space].rstrip(" ,;:-")
    return cut + "..."


def build_structured_chat_sections(
    *,
    answer_text: str,
    status: str,
    citations: Sequence[Any],
    calculations: Sequence[Any],
    warnings: Sequence[str],
    file_exports: Sequence[dict[str, Any]],
    coverage: dict[str, Any],
) -> dict[str, Any]:
    """§12.4 Sohbet yanıtı için 5+1 bölümlü standart yapısal özeti oluşturur.

    Sıra:
    1. short_answer      — Kısa cevap
    2. evidence          — Kanıtlar (kaynak bağlantıları)
    3. calculation       — Hesaplama (işlem, satırlar, filtreler, birim)
    4. scope_and_gaps    — Kapsam ve eksikler
    5. actions           — İşlemler (yalnızca doğrulanmış çıktılar için indirme)
    6. technical_details — İsteğe bağlı açılan teknik yürütme alanı
    """
    clean_answer = (answer_text or "").strip()
    short_answer = _extract_short_answer(clean_answer)

    evidence_items: list[dict[str, Any]] = []
    for c in citations:
        if not isinstance(c, dict):
            continue
        evidence_items.append(
            {
                "doc_id": c.get("doc_id"),
                "version_id": c.get("version_id"),
                "sha256": c.get("sha256"),
                "file_name": c.get("file_name") or c.get("title") or c.get("url") or "Kaynak",
                "file_path": c.get("file_path"),
                "source_type": c.get("source_type") or "archive",
                "page_number": c.get("page_number"),
                "section_id": c.get("section_id"),
                "sheet_name": c.get("sheet_name"),
                "cell_address": c.get("cell_address"),
                "source_value": c.get("source_value"),
                "url": c.get("url"),
                "accessed_at": c.get("accessed_at"),
            }
        )

    calc_items: list[dict[str, Any]] = []
    units: list[str] = []
    for calc in calculations:
        if not isinstance(calc, dict):
            continue
        if calc.get("unit") and str(calc["unit"]) not in units:
            units.append(str(calc["unit"]))
        calc_items.append(
            {
                "operation": calc.get("operation") or "HESAP",
                "expression": calc.get("expression") or "",
                "result": calc.get("result") or calc.get("formatted_result") or "",
                "unit": calc.get("unit") or "",
                "verified": bool(calc.get("verified", True)),
            }
        )

    # §12.4 & §12.5: Başarısız/iptal durumundaki veya yapısal doğrulamadan kalmış dosyaları indirme eylemine koyma
    norm_status = normalize_status(status)
    vault_blocked = has_vault_sources(coverage=coverage, citations=citations)
    verified_exports: list[dict[str, Any]] = []
    if not vault_blocked and norm_status not in {STATUS_FAILED, STATUS_CANCELLED}:
        for f in file_exports:
            if not isinstance(f, dict) or not f.get("download_url"):
                continue
            val_obj = f.get("validation")
            if isinstance(val_obj, dict) and val_obj.get("valid") is False:
                continue
            verified_exports.append(f)

    exec_plan = coverage.get("execution_plan") if isinstance(coverage.get("execution_plan"), dict) else {}
    gc = exec_plan.get("grounding_check") if isinstance(exec_plan.get("grounding_check"), dict) else {}
    grounding_applicable = bool(gc.get("applicable") is True)
    raw_rejs = exec_plan.get("rejected_tool_calls")
    rejected_summary = [
        {
            "step": r.get("step"),
            "tool": r.get("tool"),
            "reason": r.get("reason"),
        }
        for r in (raw_rejs if isinstance(raw_rejs, (list, tuple)) else ())
        if isinstance(r, dict)
    ]

    return {
        "order": [
            "short_answer",
            "evidence",
            "calculation",
            "scope_and_gaps",
            "actions",
        ],
        "short_answer": short_answer,
        "evidence": evidence_items,
        "calculation": {
            "count": len(calc_items),
            "items": calc_items,
            "units": units,
        },
        "scope_and_gaps": {
            "knowledge_type": coverage.get("knowledge_type"),
            "sources_count": int(coverage.get("sources_count") or 0),
            "document_coverage": coverage.get("document_coverage"),
            "truncated": bool(coverage.get("truncated")),
            "missing_evidence": bool(coverage.get("missing_evidence")),
            "grounding_applicable": grounding_applicable,
            "rejected_tool_calls": rejected_summary,
            "warnings": list(warnings),
        },
        "actions": {
            "can_open_source": any(bool(e.get("doc_id") or e.get("url")) for e in evidence_items),
            "can_export_report": (not vault_blocked) and norm_status not in {STATUS_FAILED, STATUS_CANCELLED} and bool(clean_answer),
            "verified_exports": verified_exports,
        },
        "technical_details": {
            "collapsible": True,
            "task_id": coverage.get("task_id"),
            "task_progress": coverage.get("task_progress"),
        },
    }


def resolve_response_tier(status: str, coverage: dict[str, Any]) -> tuple[str, str]:
    """Durum, doğrulama sonucu ve grounding_check kapsamına göre status ve response_tier değerlerini belirler."""
    st = normalize_status(status)
    exec_plan = coverage.get("execution_plan")
    gc = exec_plan.get("grounding_check") if isinstance(exec_plan, dict) else None
    grounding_applicable = bool(isinstance(gc, dict) and gc.get("applicable") is True)
    coverage["grounding_applied"] = grounding_applicable

    if st in {STATUS_FAILED, STATUS_CANCELLED}:
        coverage["verified"] = False
        return st, "failed"

    search_incomplete = bool(coverage.get("search_incomplete"))
    if search_incomplete or (grounding_applicable and gc.get("all_verified") is False):
        coverage["verified"] = False

    if st != STATUS_COMPLETED or not coverage.get("verified") or search_incomplete:
        if st == STATUS_COMPLETED:
            st = STATUS_PARTIAL
        return st, "partial"

    if not grounding_applicable:
        return st, "unverified"

    return st, "verified"


def finalize_contract_fields(
    *,
    mode: str,
    knowledge_type: str,
    answer_text: str,
    citations: Sequence[dict[str, Any]],
    catalog: Optional[Any] = None,
    calculations: Optional[Sequence[dict[str, Any]]] = None,
    warnings: Optional[Sequence[str]] = None,
    file_exports: Optional[Sequence[dict[str, Any]]] = None,
    abstained: bool = False,
    verified: bool = True,
    numeric_verified: bool = True,
    semantic_verified: bool = True,
    truncated: bool = False,
    stream_error: bool = False,
    missing_evidence: bool = False,
    needs_clarification: bool = False,
    validation_rejected: bool = False,
    is_fallback: bool = False,
    budget_exceeded: bool = False,
    cancelled: bool = False,
    evidence_char_count: int = 0,
    extra_coverage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    enriched_cites = enrich_citations(citations, catalog=catalog)
    clean_warnings = list(dict.fromkeys(str(w).strip() for w in (warnings or []) if str(w).strip()))
    clean_calcs = [dict(c) for c in (calculations or []) if isinstance(c, dict)]
    clean_exports = (
        []
        if has_vault_sources(coverage=extra_coverage, citations=enriched_cites, knowledge_type=knowledge_type)
        else [dict(f) for f in (file_exports or []) if isinstance(f, dict)]
    )

    status = resolve_response_status(
        has_answer=bool((answer_text or "").strip()),
        abstained=abstained,
        verified=verified,
        truncated=truncated,
        stream_error=stream_error,
        missing_evidence=missing_evidence,
        needs_clarification=needs_clarification,
        validation_rejected=validation_rejected,
        is_fallback=is_fallback,
        budget_exceeded=budget_exceeded,
        cancelled=cancelled,
    )
    coverage = build_coverage(
        mode=mode,
        knowledge_type=knowledge_type,
        citations=enriched_cites,
        verified=verified and not truncated and not stream_error and not validation_rejected and not cancelled,
        numeric_verified=numeric_verified,
        semantic_verified=semantic_verified,
        truncated=truncated or stream_error,
        missing_evidence=missing_evidence,
        validation_rejected=validation_rejected,
        evidence_char_count=evidence_char_count,
        extra_coverage=extra_coverage,
    )
    status, response_tier = resolve_response_tier(status, coverage)
    coverage["response_tier"] = response_tier
    coverage["response_sections"] = build_structured_chat_sections(
        answer_text=answer_text,
        status=status,
        citations=enriched_cites,
        calculations=clean_calcs,
        warnings=clean_warnings,
        file_exports=clean_exports,
        coverage=coverage,
    )
    return {
        "status": status,
        "citations": enriched_cites,
        "coverage": coverage,
        "calculations": clean_calcs,
        "warnings": clean_warnings,
        "file_exports": clean_exports,
    }


def sync_contract_task_progress(
    contract: dict[str, Any],
    *,
    task_id: Optional[str],
    task_progress: Optional[dict[str, Any]],
) -> None:
    """Sözleşme `coverage` ve `response_sections.technical_details` görev ilerleme alanlarını senkronize eder."""
    if not isinstance(contract, dict):
        return
    cov = contract.get("coverage")
    if not isinstance(cov, dict):
        return
    if task_id is not None:
        cov["task_id"] = task_id
    if task_progress is not None:
        cov["task_progress"] = task_progress
    sections = cov.get("response_sections")
    if isinstance(sections, dict):
        tech = sections.get("technical_details")
        if not isinstance(tech, dict):
            tech = {"collapsible": True}
            sections["technical_details"] = tech
        tech["task_id"] = cov.get("task_id")
        tech["task_progress"] = cov.get("task_progress")
