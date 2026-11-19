"""İstanbulzemin AI — Ortak Yanıt Sözleşmesi ve Kaynak Zenginleştirme Katmanı (B01)."""

from __future__ import annotations

from typing import Any, Optional, Sequence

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
    chunk_meta_cache: dict[tuple[int, int], dict[str, Any]] = {}

    if catalog is not None and getattr(catalog, "_conn", None) is not None:
        conn = catalog._conn
        doc_ids = sorted({int(c["doc_id"]) for c in citations if c.get("doc_id") is not None})
        if doc_ids:
            placeholders = ",".join("?" for _ in doc_ids)
            rows = conn.execute(
                f"""
                SELECT d.id AS doc_id, d.sha256 AS doc_sha256,
                       v.id AS version_id, v.sha256 AS version_sha256
                FROM documents d
                LEFT JOIN document_versions v ON v.doc_id = d.id AND v.is_active = 1
                WHERE d.id IN ({placeholders})
                """,
                tuple(doc_ids),
            ).fetchall()
            for r in rows:
                doc_meta_cache[int(r["doc_id"])] = {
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
            c_rows = conn.execute(
                f"""
                SELECT c.doc_id, c.chunk_index, c.version_id, c.section_id, c.char_start, c.char_end
                FROM chunks c
                JOIN document_versions v ON v.id = c.version_id AND v.is_active = 1
                WHERE c.doc_id IN ({placeholders})
                """,
                tuple(unique_dids),
            ).fetchall()
            for r in c_rows:
                chunk_meta_cache[(int(r["doc_id"]), int(r["chunk_index"]))] = {
                    "version_id": int(r["version_id"]) if r["version_id"] is not None else None,
                    "section_id": r["section_id"],
                    "char_start": int(r["char_start"]) if r["char_start"] is not None else None,
                    "char_end": int(r["char_end"]) if r["char_end"] is not None else None,
                }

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
                if item.get("version_id") is None and d_meta.get("version_id") is not None:
                    item["version_id"] = d_meta["version_id"]
                if not item.get("sha256") and d_meta.get("sha256"):
                    item["sha256"] = d_meta["sha256"]

                c_idx = item.get("chunk_index")
                if c_idx is not None:
                    try:
                        c_meta = chunk_meta_cache.get((did, int(c_idx)), {})
                    except (TypeError, ValueError):
                        c_meta = {}
                    for k in ("version_id", "section_id", "char_start", "char_end"):
                        if item.get(k) is None and c_meta.get(k) is not None:
                            item[k] = c_meta[k]

        if not item.get("source_type"):
            item["source_type"] = "web" if item.get("url") and not item.get("doc_id") else "archive"
        if item["source_type"] == "web":
            item.setdefault("accessed_at", None)
        item.setdefault("version_id", None)
        item.setdefault("sha256", None)
        item.setdefault("section_id", None)
        item.setdefault("char_start", None)
        item.setdefault("char_end", None)
        item.setdefault("cell_address", None)
        enriched.append(item)

    return enriched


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
    evidence_char_count: int = 0,
    extra_coverage: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    archive_count = sum(1 for c in citations if c.get("source_type") != "web")
    web_count = sum(1 for c in citations if c.get("source_type") == "web")
    cov: dict[str, Any] = {
        "mode": mode,
        "knowledge_type": knowledge_type,
        "sources_count": len(citations),
        "archive_sources_count": archive_count,
        "web_sources_count": web_count,
        "verified": bool(verified),
        "numeric_verified": bool(numeric_verified),
        "semantic_verified": bool(semantic_verified),
        "truncated": bool(truncated),
        "missing_evidence": bool(missing_evidence),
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
    clean_exports = [dict(f) for f in (file_exports or []) if isinstance(f, dict)]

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
        evidence_char_count=evidence_char_count,
        extra_coverage=extra_coverage,
    )
    return {
        "status": status,
        "citations": enriched_cites,
        "coverage": coverage,
        "calculations": clean_calcs,
        "warnings": clean_warnings,
        "file_exports": clean_exports,
    }
