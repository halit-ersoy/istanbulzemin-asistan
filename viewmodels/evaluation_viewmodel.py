"""İstanbulzemin AI — Kalite Ölçüm ve Değerlendirme ViewModel'i (Faz 0)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Sequence

from models.engine_model import EngineModel
from models.schemas import BaselineQualityReport, EvaluationQuestion


class EvaluationViewModel:
    """Faz 0 değerlendirme veri kümesini (100-200 soru) çalıştırıp kalite raporu üreten ViewModel."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.last_report: BaselineQualityReport | None = None

    def run_baseline_evaluation(
        self,
        questions: Sequence[EvaluationQuestion],
        top_k: int = 10,
    ) -> dict[str, Any]:
        report = self.engine.evaluate_dataset(questions=questions, top_k=top_k)
        self.last_report = report
        return {
            "evaluated_at": report.evaluated_at,
            "total_questions": report.total_questions,
            "hit_rate_at_1": report.hit_rate_at_1,
            "hit_rate_at_5": report.hit_rate_at_5,
            "hit_rate_at_10": report.hit_rate_at_10,
            "mean_keyword_recall": report.mean_keyword_recall,
            "abstention_accuracy": report.abstention_accuracy,
            "mean_latency_ms": report.mean_latency_ms,
            "p95_latency_ms": report.p95_latency_ms,
            "by_category": report.by_category,
            "acceptance_targets_check": {
                "hit_at_10_target_90pct": report.hit_rate_at_10 >= 0.90,
                "abstention_target_100pct": report.abstention_accuracy >= 0.95,
            },
            "item_results": [asdict(item) for item in report.item_results],
        }

    def evaluate_suite(self, dataset, *, include_approved_feedback=False):
        from services.evaluation_suite_service import EvaluationSuiteService
        return EvaluationSuiteService(self.engine).run(dataset, include_approved_feedback=include_approved_feedback)
