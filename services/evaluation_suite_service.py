"""Measure retrieval on the supplied dataset and any approved chat feedback."""

from datetime import datetime, timezone
from pathlib import Path
from statistics import mean
import time

from services.answer_feedback_service import AnswerFeedbackService


class EvaluationSuiteService:
    def __init__(self, engine):
        self.engine = engine

    def run(self, dataset, top_k=10, *, include_approved_feedback=False):
        questions = dataset.get("questions")
        approved = AnswerFeedbackService(self.engine).evaluation_questions() if include_approved_feedback else []
        if not isinstance(questions, list) or len(questions) > 200 or not (questions or approved):
            raise ValueError("Değerlendirme 1–200 temel soru veya onaylı bildirim içermeli.")

        result_rows = []
        seen = set()
        for items, from_feedback in ((questions, False), (approved, True)):
            for question in items:
                if not isinstance(question, dict) or not isinstance(question.get("question"), str) or not question["question"].strip():
                    raise ValueError("Her kayıtta soru metni bulunmalı.")
                key = question.get("question_id")
                if not isinstance(key, str) or not key or key in seen:
                    raise ValueError("Soru kimlikleri boş olamaz ve benzersiz olmalı.")
                seen.add(key)
                abstain = question.get("should_abstain", False)
                if not isinstance(abstain, bool):
                    raise ValueError("should_abstain boolean olmalı.")
                paths = question.get("expected_file_paths") or ([question["expected_file_path"]] if question.get("expected_file_path") else [])
                if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                    raise ValueError("Kaynak yolları liste olmalı.")
                if not (paths or abstain or from_feedback):
                    raise ValueError("Cevaplanabilir soruda beklenen tam dosya yolu gerekli.")
                for path in paths:
                    if not self.engine.security_policy.is_path_allowed(Path(path)):
                        raise PermissionError("Değerlendirme kaynağı izin verilen arşiv dışında.")
                result_rows.append((question, from_feedback, paths, abstain))

        results = []
        for question, from_feedback, paths, abstain in result_rows:
            result = {"question_id": question["question_id"], "hit_at_1": None, "hit_at_5": None,
                      "hit_at_10": None, "abstention_correct": None, "latency_ms": None, "returned_sources": []}
            if from_feedback:
                result.update(feedback_category=question["feedback_category"], expected_answer=question["expected_answer"],
                              expected_file_paths=paths, expected_source_unavailable=question["expected_source_unavailable"],
                              answer_review_required=bool(question["expected_answer"]))
            if paths or abstain:
                started = time.perf_counter()
                hits = [hit for hit in self.engine.search_hybrid_rrf(question["question"], top_k=top_k) if hit.score >= .16]
                expected = {str(Path(p).resolve()).casefold() for p in paths}
                found = [str(Path(hit.file_path).resolve()).casefold() for hit in hits]
                result.update(
                    hit_at_1=bool(expected & set(found[:1])), hit_at_5=bool(expected & set(found[:5])),
                    hit_at_10=bool(expected & set(found[:10])), abstention_correct=not hits if abstain else None,
                    latency_ms=round((time.perf_counter() - started) * 1000, 3),
                    returned_sources=[{"doc_id": hit.doc_id, "file_path": hit.file_path, "chunk_id": hit.chunk_id} for hit in hits],
                )
            results.append(result)

        retrieval = [r for r in results if r["abstention_correct"] is None and r["hit_at_1"] is not None]
        missing = [r for r in results if r["abstention_correct"] is not None]
        latencies = sorted(r["latency_ms"] for r in results if r["latency_ms"] is not None)
        return {
            "evaluated_at": datetime.now(timezone.utc).isoformat(), "dataset_name": dataset.get("name", "unnamed"),
            "dataset_status": dataset.get("status", "draft"), "scope": "retrieval_only", "question_count": len(results),
            "approved_feedback_count": len(approved), "answer_review_count": sum(bool(r.get("answer_review_required")) for r in results),
            "release_accepted": False, "human_acceptance": "deferred_to_final_validation", "answer_accuracy": None, "faithfulness": None,
            "hit_at_1": mean(r["hit_at_1"] for r in retrieval) if retrieval else None,
            "hit_at_5": mean(r["hit_at_5"] for r in retrieval) if retrieval else None,
            "hit_at_10": mean(r["hit_at_10"] for r in retrieval) if retrieval else None,
            "abstention_accuracy": mean(r["abstention_correct"] for r in missing) if missing else None,
            "mean_latency_ms": mean(latencies) if latencies else None,
            "p95_latency_ms": latencies[min(len(latencies) - 1, int(len(latencies) * .95))] if latencies else None,
            "results": results,
        }
