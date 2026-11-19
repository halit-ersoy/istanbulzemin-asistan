from __future__ import annotations

import json
import sys
from pathlib import Path

from services.faz0_benchmark_service import (
    build_evaluation_dataset_120,
    build_pilot_archive,
)
from viewmodels.main_viewmodel import MainViewModel


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    base_dir = Path(__file__).resolve().parent.parent
    data_dir = base_dir / "data"
    pilot_archive_dir = data_dir / "pilot_archive"
    db_path = data_dir / "istanbulzemin_faz0.sqlite"
    report_path = data_dir / "faz0_baseline_report.json"

    if db_path.exists():
        db_path.unlink()

    build_pilot_archive(pilot_archive_dir)
    questions = build_evaluation_dataset_120()

    vm = MainViewModel(allowed_roots=[pilot_archive_dir], db_path=db_path)
    try:
        inventory_summary = vm.scan_vm.run_archive_scan([pilot_archive_dir])
        eval_summary = vm.eval_vm.run_baseline_evaluation(questions, top_k=10)
        status = vm.get_system_status()
    finally:
        vm.close()

    full_report = {
        "system_status": status,
        "archive_inventory": inventory_summary,
        "baseline_evaluation": {
            k: v for k, v in eval_summary.items() if k != "item_results"
        },
    }
    report_path.write_text(json.dumps(full_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(full_report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
