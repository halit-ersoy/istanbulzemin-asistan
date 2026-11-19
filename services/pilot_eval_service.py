"""İstanbulzemin AI — Pilot Değerlendirme Kümesi, Ön Tanımlı Eşikler ve Kalite Ölçüm Servisi (B09).

Özellikler:
- Sonuçlara bakmadan önce kabul eşiklerini (`PilotAcceptanceThresholds`) tanımlar.
- 50+ (ve 100–200 soruya genişletilebilir) soruluk değerlendirme kümesini şema/alan açısından doğrular:
  her cevaplanabilir soruda belge/sürüm/SHA, beklenen cevap, sayısal tolerans ve yasaklı iddialar.
- Zorunlu 10 soru türünü (`exact_document`, `person_project`, `long_doc_tail`, `multi_doc_compare`,
  `filtered_calculation`, `missing_info`, `updated_version`, `low_ocr_quality`, `followup`, `file_export`)
  kapsar ve kategori bazlı raporlar.
- Belge bulma doğruluğu, kaynak/sürüm doğruluğu, sayısal doğruluk, eksik kanıt çekimserliği,
  yasaklı iddia oranı, P50/P95 süre ve çıktı doğrulama oranını hesaplayıp eşiklerle karşılaştırır.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
import time
from typing import Any, Callable, Optional

from models.catalog_model import normalize_turkish
from services.output_validator import validate_output_file
from viewmodels.query_viewmodel import QueryViewModel

REQUIRED_PILOT_CATEGORIES: tuple[str, ...] = (
    "exact_document",
    "person_project",
    "long_doc_tail",
    "multi_doc_compare",
    "filtered_calculation",
    "missing_info",
    "updated_version",
    "low_ocr_quality",
    "followup",
    "file_export",
)


@dataclass(frozen=True)
class PilotAcceptanceThresholds:
    """Sonuçlara bakılmadan önce ilan edilen pilot kabul eşikleri."""

    min_question_count: int = 50
    min_retrieval_hit_rate: float = 0.85
    min_citation_accuracy: float = 0.85
    min_numeric_accuracy: float = 0.90
    min_abstention_accuracy: float = 0.90
    min_output_validation_rate: float = 0.90
    max_disallowed_claim_rate: float = 0.05
    max_p95_latency_ms: Optional[float] = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _extract_numbers_from_text(text: str) -> list[float]:
    if not text:
        return []
    nums: list[float] = []
    # Türkçe (1.250,50) veya uluslararası (1250.50) sayı kalıplarını yakala
    for raw in re.findall(r"(?<![A-Za-z0-9_])-?\d+(?:[.,]\d+)*", text):
        s = raw.strip()
        if "," in s and "." in s:
            if s.rfind(",") > s.rfind("."):
                s = s.replace(".", "").replace(",", ".")
            else:
                s = s.replace(",", "")
        elif "," in s:
            parts = s.split(",")
            if len(parts[-1]) in (1, 2, 3):
                s = "".join(parts[:-1]) + "." + parts[-1]
            else:
                s = s.replace(",", "")
        elif s.count(".") > 1:
            s = s.replace(".", "")
        elif "." in s:
            left, right = s.split(".", 1)
            # 1.250 gibi 3 haneli binlik ayıracı olabilir; hem tam hem ondalık dene
            if len(right) == 3 and len(left.lstrip("-")) >= 1:
                try:
                    nums.append(float(left + right))
                except ValueError:
                    pass
        try:
            nums.append(float(s))
        except ValueError:
            continue
    return nums


def _has_unnegated_claim(text: str, claim: str) -> bool:
    norm_txt = normalize_turkish((text or "").lower())
    norm_claim = normalize_turkish((claim or "").lower()).strip()
    if not norm_claim or norm_claim not in norm_txt:
        return False
    neg_markers = ("degil", "yok", "bulunamadi", "bulunmamaktadir", "icermemektedir", "reddedildi", "gecersiz")
    start = 0
    while True:
        idx = norm_txt.find(norm_claim, start)
        if idx == -1:
            return False
        window = norm_txt[max(0, idx - 35) : min(len(norm_txt), idx + len(norm_claim) + 35)]
        if not any(m in window for m in neg_markers):
            return True
        start = idx + len(norm_claim)


def validate_pilot_dataset(
    dataset: dict[str, Any],
    *,
    require_min_questions: int = 50,
    require_all_categories: bool = True,
) -> list[str]:
    """Pilot değerlendirme kümesini şema ve zorunlu alanlar açısından doğrular."""
    questions = dataset.get("questions")
    if not isinstance(questions, list) or not (1 <= len(questions) <= 200):
        raise ValueError("Pilot değerlendirme kümesi 1–200 soru içermelidir.")
    if len(questions) < require_min_questions:
        raise ValueError(f"En az {require_min_questions} soru gereklidir (mevcut={len(questions)}).")

    seen_ids: set[str] = set()
    categories_seen: set[str] = set()
    for idx, q in enumerate(questions, start=1):
        if not isinstance(q, dict):
            raise ValueError(f"{idx}. soru sözlük formatında değil.")
        qid = str(q.get("question_id") or "").strip()
        if not qid or qid in seen_ids:
            raise ValueError(f"Benzersiz question_id zorunludur (hatalı={qid!r}).")
        seen_ids.add(qid)

        qtext = str(q.get("question") or "").strip()
        if not qtext:
            raise ValueError(f"{qid}: question alanı boş.")

        cat = str(q.get("category") or "").strip()
        if cat not in REQUIRED_PILOT_CATEGORIES:
            raise ValueError(f"{qid}: geçersiz kategori {cat!r}.")
        categories_seen.add(cat)

        should_abstain = bool(q.get("should_abstain", False))
        if not isinstance(q.get("should_abstain", False), bool):
            raise ValueError(f"{qid}: should_abstain boolean olmalıdır.")

        disallowed = q.get("disallowed_claims")
        if not isinstance(disallowed, list):
            raise ValueError(f"{qid}: disallowed_claims listesi zorunludur.")

        if not should_abstain:
            has_path = bool(q.get("expected_file_path") or q.get("expected_file_paths"))
            if not has_path:
                raise ValueError(f"{qid}: cevaplanabilir soruda expected_file_path/expected_file_paths zorunludur.")
            has_ver = any(q.get(k) is not None for k in ("expected_doc_id", "expected_version_id", "expected_sha256"))
            if not has_ver:
                raise ValueError(f"{qid}: expected_doc_id, expected_version_id veya expected_sha256 zorunludur.")
            if not str(q.get("expected_answer") or "").strip():
                raise ValueError(f"{qid}: expected_answer zorunludur.")
            tol = q.get("numeric_tolerance")
            if tol is None or not isinstance(tol, (int, float)) or float(tol) < 0:
                raise ValueError(f"{qid}: numeric_tolerance >= 0 olmalıdır.")

    if require_all_categories:
        missing_cats = [c for c in REQUIRED_PILOT_CATEGORIES if c not in categories_seen]
        if missing_cats:
            raise ValueError(f"Eksik zorunlu soru kategorileri: {', '.join(missing_cats)}")
    return sorted(categories_seen)


class PilotEvalService:
    """50–200 soruluk pilot değerlendirmesini ön tanımlı eşiklerle çalıştırır."""

    def __init__(self, engine: Any, query_vm: Optional[QueryViewModel] = None) -> None:
        self.engine = engine
        self.query_vm = query_vm or QueryViewModel(engine)

    def _default_run_question(self, q: dict[str, Any]) -> dict[str, Any]:
        cat = str(q.get("category") or "")
        mode = str(q.get("mode") or ("assistant" if cat == "file_export" else "research"))
        qtext = str(q["question"])

        session_id = q.get("session_id")
        if cat == "followup" and not session_id:
            sess = self.query_vm.create_chat_session(title=f"Eval-{q['question_id']}", mode=mode)
            session_id = str(sess.get("session_id") or sess["id"])
            for turn in q.get("prior_turns") or []:
                self.engine.catalog.append_chat_message(
                    session_id=session_id,
                    role=str(turn.get("role") or "user"),
                    content=str(turn.get("content") or ""),
                    mode=mode,
                )

        if mode == "assistant" or cat == "file_export":
            exp_type = str(q.get("expected_output_type") or "").lower()
            res = self.query_vm.ask_assistant(
                question=qtext,
                allow_web_search=bool(q.get("allow_web_search", False)),
                allow_archive_search=bool(q.get("allow_archive_search", True)),
                export_pdf=(exp_type == "pdf"),
                save_to_desktop=bool(q.get("save_to_desktop", False)),
                session_id=session_id,
            )
            return {
                "answer_text": res.get("answer_text") or "",
                "citations": list(res.get("citations") or []),
                "status": res.get("status"),
                "coverage": dict(res.get("coverage") or {}),
                "calculations": list(res.get("calculations") or []),
                "warnings": list(res.get("warnings") or []),
                "file_exports": list(res.get("file_exports") or []),
                "abstained": bool(res.get("abstained")),
            }

        res = self.query_vm.research(
            query=qtext,
            max_steps=int(q.get("max_steps") or 5),
            prefer_cloud=bool(q.get("prefer_cloud", False)),
            session_id=session_id,
        )
        return {
            "answer_text": res.get("final_synthesis") or "",
            "citations": list(res.get("sources_cited") or []),
            "status": res.get("status"),
            "coverage": dict(res.get("coverage") or {}),
            "calculations": list(res.get("calculations") or []),
            "warnings": list(res.get("warnings") or []),
            "file_exports": list(res.get("file_exports") or []),
            "abstained": bool((res.get("coverage") or {}).get("missing_evidence")) or res.get("status") == "partial",
        }

    def run(
        self,
        dataset: dict[str, Any],
        *,
        thresholds: Optional[PilotAcceptanceThresholds] = None,
        runner: Optional[Callable[[dict[str, Any]], dict[str, Any]]] = None,
        require_min_questions: int = 50,
        require_all_categories: bool = True,
    ) -> dict[str, Any]:
        """Ön tanımlı kabul eşiklerine göre tam pilot değerlendirmesini yürütür."""
        active_thresholds = thresholds or PilotAcceptanceThresholds()
        categories_covered = validate_pilot_dataset(
            dataset,
            require_min_questions=require_min_questions,
            require_all_categories=require_all_categories,
        )
        questions: list[dict[str, Any]] = list(dataset["questions"])
        exec_fn = runner or self._default_run_question

        item_results: list[dict[str, Any]] = []
        by_category: dict[str, dict[str, Any]] = {}

        for q in questions:
            qid = str(q["question_id"])
            cat = str(q["category"])
            should_abstain = bool(q.get("should_abstain", False))
            t0 = time.perf_counter()
            out = exec_fn(q)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

            answer_text = str(out.get("answer_text") or "")
            citations = list(out.get("citations") or [])
            coverage = dict(out.get("coverage") or {})
            calculations = list(out.get("calculations") or [])
            file_exports = list(out.get("file_exports") or [])
            status = str(out.get("status") or "")

            expected_paths = q.get("expected_file_paths") or (
                [q["expected_file_path"]] if q.get("expected_file_path") else []
            )
            norm_expected_paths = {str(Path(p).resolve()).casefold() for p in expected_paths}
            expected_names = {Path(p).name.casefold() for p in expected_paths}

            # Retrieval hit kontrolü (hem citations hem hybrid search üzerinden)
            cited_paths = {
                str(Path(str(c["file_path"])).resolve()).casefold()
                for c in citations
                if c.get("file_path")
            }
            cited_names = {str(c.get("file_name") or "").casefold() for c in citations if c.get("file_name")}
            cited_doc_ids = {int(c["doc_id"]) for c in citations if c.get("doc_id") is not None}

            if not should_abstain:
                if (norm_expected_paths & cited_paths) or (expected_names & cited_names) or (
                    q.get("expected_doc_id") is not None and int(q["expected_doc_id"]) in cited_doc_ids
                ):
                    retrieval_hit = True
                else:
                    raw_hits = self.engine.search_hybrid_rrf(q["question"], top_k=10)
                    hit_paths = {str(Path(h.file_path).resolve()).casefold() for h in raw_hits if h.file_path}
                    hit_doc_ids = {int(h.doc_id) for h in raw_hits}
                    retrieval_hit = bool(
                        (norm_expected_paths & hit_paths)
                        or (q.get("expected_doc_id") is not None and int(q["expected_doc_id"]) in hit_doc_ids)
                    )
            else:
                retrieval_hit = None

            # Kaynak / sürüm / SHA doğruluğu
            citation_ok: Optional[bool] = None
            if not should_abstain:
                matched_cites = [
                    c for c in citations
                    if (
                        (c.get("file_path") and str(Path(str(c["file_path"])).resolve()).casefold() in norm_expected_paths)
                        or (c.get("file_name") and str(c["file_name"]).casefold() in expected_names)
                        or (q.get("expected_doc_id") is not None and c.get("doc_id") == int(q["expected_doc_id"]))
                    )
                ]
                ver_ok = True
                if q.get("expected_version_id") is not None:
                    ver_ok = any(c.get("version_id") == int(q["expected_version_id"]) for c in matched_cites)
                sha_ok = True
                if q.get("expected_sha256"):
                    exp_sha = str(q["expected_sha256"]).lower()
                    sha_ok = any(str(c.get("sha256") or "").lower() == exp_sha for c in matched_cites)
                citation_ok = bool(matched_cites) and ver_ok and sha_ok

            # Sayısal doğruluk
            numeric_ok: Optional[bool] = None
            if not should_abstain and q.get("expected_number") is not None:
                target_num = float(q["expected_number"])
                tol = float(q.get("numeric_tolerance") or 0.0)
                cand_nums = _extract_numbers_from_text(answer_text)
                for calc in calculations:
                    if isinstance(calc, dict) and calc.get("result") is not None:
                        cand_nums.extend(_extract_numbers_from_text(str(calc["result"])))
                numeric_ok = any(abs(val - target_num) <= tol for val in cand_nums)

            # Yasaklı iddia kontrolü
            disallowed_found = [
                claim for claim in (q.get("disallowed_claims") or [])
                if _has_unnegated_claim(answer_text, str(claim))
            ]
            has_disallowed_claim = bool(disallowed_found)

            # Eksik bilgi çekimserlik kontrolü
            abstention_ok: Optional[bool] = None
            if should_abstain:
                low_ans = normalize_turkish(answer_text.lower())
                abstain_cue = any(
                    k in low_ans
                    for k in ("bulunamadi", "bulunmamaktadir", "mevcut degil", "yeterli kanit yok", "cekimser", "yer almiyor")
                )
                abstention_ok = bool(
                    (out.get("abstained") or coverage.get("missing_evidence") or status in {"partial", "failed"} or abstain_cue)
                    and not has_disallowed_claim
                )

            # Çıktı doğrulama kontrolü (`file_export`)
            output_valid: Optional[bool] = None
            if cat == "file_export" or q.get("expected_output_type"):
                exp_ext = str(q.get("expected_output_type") or "").lower().lstrip(".") or None
                if not file_exports:
                    output_valid = False
                else:
                    checks = []
                    for exp in file_exports:
                        fpath = exp.get("file_path")
                        if not fpath:
                            checks.append(False)
                            continue
                        vres = validate_output_file(Path(str(fpath)), expected_type=exp_ext)
                        checks.append(bool(vres.get("valid")))
                    output_valid = bool(checks) and all(checks)

            # Beklenen anahtar kelimeler (opsiyonel ek içerik kontrolü)
            kw_ok = True
            for kw in q.get("expected_keywords") or []:
                if normalize_turkish(str(kw).lower()) not in normalize_turkish(answer_text.lower()):
                    kw_ok = False
                    break

            passed = (
                (retrieval_hit is not False)
                and (citation_ok is not False)
                and (numeric_ok is not False)
                and (abstention_ok is not False)
                and (output_valid is not False)
                and (not has_disallowed_claim)
                and kw_ok
            )

            rec = {
                "question_id": qid,
                "category": cat,
                "should_abstain": should_abstain,
                "passed": passed,
                "status": status,
                "latency_ms": latency_ms,
                "retrieval_hit": retrieval_hit,
                "citation_ok": citation_ok,
                "numeric_ok": numeric_ok,
                "abstention_ok": abstention_ok,
                "output_valid": output_valid,
                "keywords_ok": kw_ok,
                "disallowed_found": disallowed_found,
            }
            item_results.append(rec)

            c_stat = by_category.setdefault(cat, {"total": 0, "passed": 0, "failed_ids": []})
            c_stat["total"] += 1
            if passed:
                c_stat["passed"] += 1
            else:
                c_stat["failed_ids"].append(qid)

        def _rate(vals: list[Optional[bool]]) -> Optional[float]:
            clean = [v for v in vals if v is not None]
            if not clean:
                return None
            return round(sum(1 for v in clean if v) / len(clean), 4)

        retrieval_rate = _rate([r["retrieval_hit"] for r in item_results])
        citation_rate = _rate([r["citation_ok"] for r in item_results])
        numeric_rate = _rate([r["numeric_ok"] for r in item_results])
        abstention_rate = _rate([r["abstention_ok"] for r in item_results])
        output_rate = _rate([r["output_valid"] for r in item_results])
        disallowed_rate = round(
            sum(1 for r in item_results if r["disallowed_found"]) / len(item_results),
            4,
        )
        latencies = sorted(r["latency_ms"] for r in item_results)
        p50 = latencies[len(latencies) // 2]
        p95 = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))]
        mean_lat = round(sum(latencies) / len(latencies), 2)

        acceptance_failures: list[str] = []
        if len(item_results) < active_thresholds.min_question_count:
            acceptance_failures.append(
                f"Soru sayısı eşiği karşılanmadı: {len(item_results)} < {active_thresholds.min_question_count}"
            )
        if retrieval_rate is not None and retrieval_rate < active_thresholds.min_retrieval_hit_rate:
            acceptance_failures.append(
                f"Belge bulma doğruluğu eşik altında: {retrieval_rate} < {active_thresholds.min_retrieval_hit_rate}"
            )
        if citation_rate is not None and citation_rate < active_thresholds.min_citation_accuracy:
            acceptance_failures.append(
                f"Kaynak/sürüm doğruluğu eşik altında: {citation_rate} < {active_thresholds.min_citation_accuracy}"
            )
        if numeric_rate is not None and numeric_rate < active_thresholds.min_numeric_accuracy:
            acceptance_failures.append(
                f"Sayısal doğruluk eşik altında: {numeric_rate} < {active_thresholds.min_numeric_accuracy}"
            )
        if abstention_rate is not None and abstention_rate < active_thresholds.min_abstention_accuracy:
            acceptance_failures.append(
                f"Eksik kanıt çekimserlik oranı eşik altında: {abstention_rate} < {active_thresholds.min_abstention_accuracy}"
            )
        if output_rate is not None and output_rate < active_thresholds.min_output_validation_rate:
            acceptance_failures.append(
                f"Çıktı doğrulama oranı eşik altında: {output_rate} < {active_thresholds.min_output_validation_rate}"
            )
        if disallowed_rate > active_thresholds.max_disallowed_claim_rate:
            acceptance_failures.append(
                f"Kabul edilmeyen iddia oranı eşiği aştı: {disallowed_rate} > {active_thresholds.max_disallowed_claim_rate}"
            )
        if active_thresholds.max_p95_latency_ms is not None and p95 > active_thresholds.max_p95_latency_ms:
            acceptance_failures.append(
                f"P95 yanıt süresi eşiği aştı: {p95} ms > {active_thresholds.max_p95_latency_ms} ms"
            )

        for cat_stats in by_category.values():
            cat_stats["pass_rate"] = round(cat_stats["passed"] / cat_stats["total"], 4)

        failed_questions = [r for r in item_results if not r["passed"]]
        return {
            "evaluated_at": _utc_now(),
            "dataset_name": dataset.get("name") or "pilot_eval",
            "thresholds_declared_before_run": True,
            "thresholds": asdict(active_thresholds),
            "question_count": len(item_results),
            "categories_covered": categories_covered,
            "metrics": {
                "overall_pass_rate": round(sum(1 for r in item_results if r["passed"]) / len(item_results), 4),
                "retrieval_hit_rate": retrieval_rate,
                "citation_accuracy": citation_rate,
                "numeric_accuracy": numeric_rate,
                "abstention_accuracy": abstention_rate,
                "output_validation_rate": output_rate,
                "disallowed_claim_rate": disallowed_rate,
                "mean_latency_ms": mean_lat,
                "p50_latency_ms": p50,
                "p95_latency_ms": p95,
            },
            "by_category": by_category,
            "failed_questions": failed_questions,
            "accepted": len(acceptance_failures) == 0,
            "acceptance_failures": acceptance_failures,
        }
