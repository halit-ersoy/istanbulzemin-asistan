"""Bounded, local-only phase 3 worker; --check never opens the catalog."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from models.ollama_model import OllamaModel
from models.settings_model import DEFAULT_DEEP_ANALYSIS_MODEL, resolve_runtime_profile
from models.catalog_model import CatalogModel
from services.deep_index_service import DeepIndexService
from workers.indexing_worker import IndexingWorker
from services.vector_store_service import VectorStoreService


def _ensure_utf8_streams() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def main():
    _ensure_utf8_streams()
    p = argparse.ArgumentParser()
    p.add_argument('--database', type=Path)
    p.add_argument('--profile', type=str, default=None)
    p.add_argument('--model', default=DEFAULT_DEEP_ANALYSIS_MODEL)
    p.add_argument('--check', action='store_true')
    p.add_argument('--think', action='store_true')
    p.add_argument('--grouped', action='store_true')
    p.add_argument('--max-jobs', type=int, default=20)
    p.add_argument('--max-seconds', type=float, default=3600)
    p.add_argument('--output', type=Path)
    a = p.parse_args()
    if a.max_jobs < 1 or a.max_seconds <= 0:
        p.error('Positive job and time limits required')

    resolved_profile = resolve_runtime_profile(
        profile_name=a.profile,
        db_path=a.database,
    )
    model = OllamaModel(
        llm_model=a.model,
        embedding_model=resolved_profile.get("embedding_model") or "embeddinggemma",
        expected_model_digest=resolved_profile.get("model_digest"),
    )
    model.deep_think_enabled = bool(a.think)
    result = {
        'readiness': model.readiness(),
        'runtime_profile': {
            'profile_name': resolved_profile.get('profile_name'),
            'embedding_model': resolved_profile.get('embedding_model'),
            'collection_name': resolved_profile.get('collection_name'),
            'deep_think_enabled': model.deep_think_enabled,
            'grouped_batching': bool(a.grouped),
        },
    }
    if not a.check and result['readiness']['ready']:
        if not a.database or not a.database.is_file():
            p.error('An existing --database is required')
        catalog = CatalogModel(a.database)
        vector_store = None
        try:
            vector_store = VectorStoreService(
                a.database,
                qdrant_path=resolved_profile.get("qdrant_path"),
                collection_name=resolved_profile.get("collection_name") or "istanbulzemin_archive",
                embedding_model=resolved_profile.get("embedding_model"),
                expected_model_digest=resolved_profile.get("model_digest"),
            )
            deep_svc = DeepIndexService(
                catalog,
                model,
                enable_grouped_batching=bool(a.grouped),
            )
            raw_digest = result["readiness"].get("model_digest") if isinstance(result.get("readiness"), dict) else None
            result['worker'] = IndexingWorker(deep_svc, vector_store).run_worker_cycle(
                max_jobs=a.max_jobs, max_seconds=a.max_seconds,
                model_digest=str(raw_digest) if raw_digest else None)
            result['jobs'] = catalog.get_job_counts(active_only=True)
            result['evidence_candidates'] = {
                'accepted_source_matches': catalog._conn.execute('SELECT count(*) FROM analysis_evidence WHERE accepted=1').fetchone()[0],
                'rejected_source_matches': catalog._conn.execute('SELECT count(*) FROM analysis_evidence WHERE accepted=0').fetchone()[0],
                'note': 'Exact source matching is not independent semantic verification.',
            }
        finally:
            if vector_store:
                vector_store.close()
            catalog.close()
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    print(rendered)
    if a.output:
        a.output.write_text(rendered, encoding='utf-8')
    return 0 if result['readiness']['ready'] and not result.get('worker', {}).get('total_failed') and not result.get('worker', {}).get('vector_sync_error') else 1


if __name__ == '__main__':
    sys.exit(main())

