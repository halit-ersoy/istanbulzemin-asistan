"""Run a local evaluation dataset. Does not call any answer-generation provider."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from models.engine_model import EngineModel
from models.settings_model import archive_roots
from models.schemas import SecurityPolicy
from services.evaluation_suite_service import EvaluationSuiteService

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--database',type=Path,required=True)
    p.add_argument('--dataset',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--baseline-only', action='store_true', help='Exclude approved chat feedback from this run')
    a=p.parse_args();dataset=json.loads(a.dataset.read_text(encoding='utf-8-sig'))
    engine=EngineModel(SecurityPolicy(allowed_roots=archive_roots(),allow_cloud_for_internal=False),a.database)
    try:report=EvaluationSuiteService(engine).run(dataset, include_approved_feedback=not a.baseline_only)
    finally:engine.close()
    a.output.parent.mkdir(parents=True,exist_ok=True);a.output.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f"Measured {report['question_count']} questions; final human acceptance deferred.")
