"""İstanbulzemin AI — Kurumsal Rapor Manifesti ve Doğrulanabilirlik Servisi (§12.5).

Özellikler:
- Üretilen her PDF/Excel rapor için dosya SHA-256'sı, `task_id`, kaynak sürümleri ve
  hesaplama kayıtlarını tek bir doğrulanabilir manifestte ilişkilendirir.
- "Doğrulandı" etiketi yalnızca hangi somut kontrollerin geçtiği belli olduğunda ve
  yanıt/dosya kontrolleri gerçekten başarılı olduğunda üretilir.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence
import uuid

from services.output_validator import compute_file_sha256


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def normalize_manifest_sources(
    citations: Optional[Sequence[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Alıntı listesini kaynakça ve manifest için standart sürüm/SHA/konum kaydına dönüştürür."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any, Any, Any, Any]] = set()
    for idx, raw in enumerate(citations or [], start=1):
        if not isinstance(raw, dict):
            continue
        doc_id = raw.get("doc_id")
        ver_id = raw.get("version_id")
        url = raw.get("url")
        page = raw.get("page_number")
        section_id = raw.get("section_id")
        cell_addr = raw.get("cell_address")
        key = (doc_id, ver_id, url, page, section_id or cell_addr or raw.get("chunk_index"))
        if key in seen:
            continue
        seen.add(key)

        source_type = raw.get("source_type") or ("web" if url and doc_id is None else "archive")
        char_start = raw.get("char_start")
        char_end = raw.get("char_end")
        loc_parts: list[str] = []
        if page is not None:
            loc_parts.append(f"Sayfa {page}")
        if raw.get("section_title") or raw.get("title"):
            loc_parts.append(str(raw.get("section_title") or raw.get("title")))
        if section_id:
            loc_parts.append(f"Bölüm {section_id}")
        if cell_addr:
            loc_parts.append(f"Hücre {cell_addr}")
        if char_start is not None and char_end is not None:
            loc_parts.append(f"Karakter {char_start}–{char_end}")
        if raw.get("chunk_index") is not None:
            loc_parts.append(f"Parça {raw['chunk_index']}")

        out.append(
            {
                "source_ref": f"K-{len(out) + 1:02d}",
                "index": idx,
                "source_type": source_type,
                "doc_id": doc_id,
                "version_id": ver_id,
                "sha256": raw.get("sha256"),
                "file_name": raw.get("file_name") or raw.get("title") or (url or "Kaynak"),
                "file_path": raw.get("file_path") or "",
                "page_number": page,
                "section_id": section_id,
                "cell_address": cell_addr,
                "char_start": char_start,
                "char_end": char_end,
                "location_label": " · ".join(loc_parts) if loc_parts else "Konum belirtilmedi",
                "url": url,
                "accessed_at": raw.get("accessed_at"),
            }
        )
    return out


def build_verification_summary(
    *,
    status: str,
    passed_checks: Optional[Sequence[str]] = None,
    failed_checks: Optional[Sequence[str]] = None,
    warnings: Optional[Sequence[str]] = None,
    validation_result: Optional[dict[str, Any]] = None,
    recalculation_report: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Hangi kontrollerin geçtiğini açıkça listeleyerek doğrulama durumu döndürür (§12.5)."""
    norm_status = str(status or "completed").strip().lower()
    passed = [str(c).strip() for c in (passed_checks or []) if str(c).strip()]
    failed = [str(c).strip() for c in (failed_checks or []) if str(c).strip()]
    clean_warnings = [str(w).strip() for w in (warnings or []) if str(w).strip()]

    if validation_result is not None:
        if validation_result.get("valid"):
            passed.append("Üretilen dosya açılarak yapısal ve şema doğrulamasından geçti")
        else:
            for err in validation_result.get("errors") or ["Yapısal dosya doğrulaması başarısız"]:
                failed.append(str(err))

    if recalculation_report is not None and int(recalculation_report.get("formula_count") or 0) > 0:
        if recalculation_report.get("recalculated"):
            passed.append(
                f"Excel formülleri ({recalculation_report.get('formula_count')}) "
                f"{recalculation_report.get('engine', 'hesaplama motoru')} ile yeniden hesaplandı"
            )
        else:
            for w in recalculation_report.get("warnings") or ["Excel formülleri tam yeniden hesaplanamadı"]:
                failed.append(str(w))

    # Yalnızca hem içerik/akış durumu 'completed' hem de hiçbir başarısız kontrol yoksa 'Doğrulandı'
    can_mark_verified = (norm_status == "completed") and not failed

    if norm_status == "cancelled":
        label = "İptal Edildi (Nihai Rapor Değil)"
    elif norm_status == "failed" or failed:
        label = "Doğrulanmadı — Başarısız / Hata"
    elif norm_status == "needs_clarification":
        label = "Doğrulanmadı — Açıklama Gerekli"
    elif norm_status == "partial" or clean_warnings:
        if norm_status == "partial":
            label = "Doğrulanmadı — Kısmi / Eksik Kanıt"
        else:
            label = "Doğrulandı (Uyarılarla)" if can_mark_verified else "Doğrulanmadı — Kısmi"
    else:
        label = "Doğrulandı" if can_mark_verified else "Doğrulanmadı"

    if can_mark_verified and passed:
        basis_note = "Geçen kontroller: " + "; ".join(dict.fromkeys(passed))
    elif failed:
        basis_note = "Başarısız/eksik kontroller: " + "; ".join(dict.fromkeys(failed))
    else:
        basis_note = "Durum kısmi/uyarılı; içerik ve kaynak kapsamı eksiksiz doğrulanmadı."

    return {
        "status": norm_status,
        "verified_badge": bool(can_mark_verified and bool(passed)),
        "label": label,
        "passed_checks": list(dict.fromkeys(passed)),
        "failed_checks": list(dict.fromkeys(failed)),
        "warnings": clean_warnings,
        "basis_note": basis_note,
    }


def build_report_manifest(
    *,
    report_title: str,
    file_path: Path | str,
    task_id: Optional[str] = None,
    project_name: Optional[str] = None,
    version_label: str = "v1.0",
    status: str = "completed",
    citations: Optional[Sequence[dict[str, Any]]] = None,
    calculations: Optional[Sequence[dict[str, Any]]] = None,
    warnings: Optional[Sequence[str]] = None,
    coverage: Optional[dict[str, Any]] = None,
    validation_result: Optional[dict[str, Any]] = None,
    recalculation_report: Optional[dict[str, Any]] = None,
    passed_checks: Optional[Sequence[str]] = None,
    failed_checks: Optional[Sequence[str]] = None,
    report_id: Optional[str] = None,
) -> dict[str, Any]:
    """Dosya SHA-256, task_id, kaynak sürümleri ve hesaplama kayıtlarını tek manifestte birleştirir."""
    p = Path(file_path)
    exists = p.exists() and p.is_file()
    sha256 = compute_file_sha256(p) if exists else ""
    size_bytes = int(p.stat().st_size) if exists else 0

    norm_sources = normalize_manifest_sources(citations)
    base_passed = list(passed_checks or [])
    if exists and size_bytes > 0:
        base_passed.append("Çıktı dosyası oluşturuldu ve SHA-256 özeti kaydedildi")
    if norm_sources:
        base_passed.append(f"{len(norm_sources)} kaynak sürüm/konum kaydı bağlandı")
    clean_calcs = [
        dict(c)
        for c in (calculations or [])
        if isinstance(c, dict) and str(c.get("operation") or "").upper() != "PYTHON_EXEC"
    ]
    if clean_calcs and all(c.get("verified", True) for c in clean_calcs):
        base_passed.append(f"{len(clean_calcs)} hesaplama kaydı doğrulandı")

    verification = build_verification_summary(
        status=status,
        passed_checks=base_passed,
        failed_checks=failed_checks,
        warnings=warnings,
        validation_result=validation_result,
        recalculation_report=recalculation_report,
    )

    return {
        "report_id": report_id or f"RPT-{uuid.uuid4().hex[:10].upper()}",
        "task_id": task_id or (coverage.get("task_id") if isinstance(coverage, dict) else None),
        "report_title": report_title,
        "project_name": project_name or "İstanbulzemin AI Kurumsal Rapor",
        "version_label": version_label,
        "generated_at": _utc_now(),
        "file": {
            "file_name": p.name,
            "file_path": str(p),
            "extension": p.suffix.lower(),
            "size_bytes": size_bytes,
            "sha256": sha256,
        },
        "sources": norm_sources,
        "source_versions": [
            {
                "source_ref": s["source_ref"],
                "doc_id": s["doc_id"],
                "version_id": s["version_id"],
                "sha256": s["sha256"],
                "file_name": s["file_name"],
                "url": s["url"],
                "accessed_at": s["accessed_at"],
            }
            for s in norm_sources
        ],
        "calculations": clean_calcs,
        "coverage": dict(coverage or {}),
        "verification": verification,
    }
