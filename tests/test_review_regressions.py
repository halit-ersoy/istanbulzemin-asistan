from pathlib import Path
from unittest.mock import MagicMock
import pytest
import openpyxl
from fastapi.testclient import TestClient
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy, NetworkShareConfig, ShareStatus
from services.network_scanner_service import NetworkScannerService
from services.incremental_sync_service import IncrementalSyncService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


@pytest.fixture
def engine(tmp_path):
    archive = tmp_path / 'archive'
    archive.mkdir()
    (archive / 'contract.md').write_text('# CONTRACT\nFoundation engineering requirements.\n', encoding='utf-8')
    e = EngineModel(SecurityPolicy(allowed_roots=[archive]), tmp_path / 'catalog.db')
    e.scan_and_index([archive])
    yield e
    e.close()


def test_scan_only_creates_pending_analysis(engine):
    assert engine.catalog.get_job_counts()['pending'] > 0
    assert engine.catalog.get_job_counts()['completed'] == 0


def test_offline_model_is_not_success(engine):
    result = engine.deep_index_service.process_pending_jobs(1)
    assert result['failed_count'] == 1
    assert result['succeeded_count'] == 0
    assert engine.catalog.get_job_counts()['completed'] == 0


def test_unchanged_scan_preserves_model_output_and_ids(engine):
    engine.catalog._conn.execute("UPDATE section_profiles SET summary='Verified existing summary'")
    engine.catalog._conn.execute("UPDATE processing_jobs SET status='completed'")
    engine.catalog._conn.commit()
    before = engine.catalog.get_job_counts()
    engine.scan_and_index(engine.security_policy.allowed_roots)
    assert engine.catalog.get_job_counts() == before
    assert engine.catalog.get_all_section_profiles()[0].summary == 'Verified existing summary'


def test_model_output_is_validated(engine):
    engine.deep_model.generate_structured_json = MagicMock(return_value={'summary': ''})
    result = engine.deep_index_service.process_pending_jobs(1)
    assert result['failed_count'] == 1
    assert engine.catalog.get_job_counts()['completed'] == 0


def test_long_section_tail_is_read(engine):
    engine.catalog._conn.execute("UPDATE sections SET content=?", ('x' * 15000 + 'TAIL_EVIDENCE',))
    engine.catalog._conn.commit()
    engine.deep_model.generate_structured_json = MagicMock(return_value={
        'summary':'Source summary', 'key_concepts':[], 'key_amounts':[], 'key_dates':[],
    })
    result = engine.deep_index_service.process_pending_jobs(1)
    assert result['succeeded_count'] == 1
    calls = engine.deep_model.generate_structured_json.call_args_list
    assert len(calls) == 3
    assert 'TAIL_EVIDENCE' in calls[-1].kwargs['prompt']


def test_worker_respects_exact_job_limit(engine):
    assert engine.worker.run_worker_cycle(max_jobs=1, idle_sleep_sec=0)['total_processed'] == 1
    assert engine.worker.run_worker_cycle(max_jobs=0, idle_sleep_sec=0)['total_processed'] == 0


def test_question_pii_forces_local_before_provider_call(engine):
    hits = engine.catalog.search_fts5('foundation')
    engine.provider.call_gemini_api = MagicMock(side_effect=AssertionError('No cloud call allowed'))
    engine.provider.call_ollama_api = MagicMock(return_value='Local answer')
    answer = engine.provider.synthesize_answer('TC 10758432640', hits, {}, min_score_threshold=0)
    assert answer.provider_used == 'local_qwen3'
    engine.provider.call_gemini_api.assert_not_called()


def test_fallback_provider_is_honest(engine):
    hits = engine.catalog.search_fts5('foundation')
    result = engine.provider.synthesize_answer('foundation', hits, {}, min_score_threshold=0)
    assert result.provider_used == 'extractive_fallback'


def test_excel_real_row_addresses_and_native_decimal(engine):
    path = engine.security_policy.allowed_roots[0] / 'numbers.xlsx'
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(['Name', 'Amount'])
    sheet.append(['A', 1.234])
    sheet.append([None, None])
    sheet.append(['B', 2.345])
    book.save(path)
    book.close()
    engine.scan_and_index([path.parent])
    doc = next(d for d in engine.catalog.get_all_documents() if d['file_name']=='numbers.xlsx')
    table = engine.reconstruct_table(doc['id'])[0]
    result = engine.calculate_metric(table, 'Amount')
    assert result.result_value == 3.579
    assert [c['cell_address'] for c in result.contributing_cells] == ['B2', 'B4']
    assert len(table.rows) == 2


def test_sync_does_not_delete_sibling_prefix(engine):
    root = engine.security_policy.allowed_roots[0]
    sibling = root.parent / 'archive_old'
    sibling.mkdir()
    (sibling / 'keep.md').write_text('# Keep\nOld archive document.', encoding='utf-8')
    engine.security_policy.allowed_roots.append(sibling)
    engine.scan_and_index([sibling])
    service = IncrementalSyncService(engine.catalog, engine.security_policy)
    service.sync_shares([NetworkShareConfig(share_id='a', name='Archive', path=str(root))])
    assert any(d['file_name']=='keep.md' for d in engine.catalog.get_all_documents())


def test_partial_walk_is_not_reported_online(engine, monkeypatch):
    def partial_walk(root, onerror=None):
        onerror(PermissionError('Unavailable subfolder'))
        return iter([])
    monkeypatch.setattr('services.network_scanner_service.os.walk', partial_walk)
    scanner = NetworkScannerService(engine.security_policy)
    result, records = scanner.scan_share(NetworkShareConfig(share_id='x',name='Test',path=str(engine.security_policy.allowed_roots[0])))
    assert result.status != ShareStatus.ONLINE


def test_api_bounds_origin_assets_and_safe_defaults(engine):
    vm = MainViewModel(engine=engine)
    client = TestClient(create_app(vm))
    assert client.post('/api/query', json={'question':'x','top_k':-1}).status_code == 422
    assert client.post('/api/query', json={'question':'   '}).status_code == 422
    assert client.post('/api/jobs/start', headers={'Origin':'https://foreign.example'}).status_code == 403
    assert client.get('/static/dashboard.js').status_code == 200
    assert "script-src 'self'" in client.get('/').headers['content-security-policy']


def test_enqueue_count_is_idempotent(engine):
    vm = MainViewModel(engine=engine)
    assert vm.jobs_vm.enqueue_unindexed_documents()['enqueued_jobs'] == 0


def test_confidential_text_after_first_2000_chars_is_detected():
    policy = SecurityPolicy()
    assert policy.classify_confidentiality(Path('report.md'), 'a'*3000+' bordro').value == 'confidential'


def test_restart_recovers_running_task_under_process_lock(engine):
    engine.catalog._conn.execute("UPDATE processing_jobs SET status='running', attempt_count=1")
    engine.catalog._conn.commit()
    engine.worker.run_worker_cycle(max_jobs=0)
    counts = engine.catalog.get_job_counts()
    assert counts['running'] == 0
    assert counts['pending'] > 0


def test_legacy_drafts_can_be_explicitly_requeued(engine):
    engine.catalog._conn.execute("UPDATE processing_jobs SET status='completed', attempt_count=0")
    engine.catalog._conn.commit()
    vm = MainViewModel(engine=engine)
    assert vm.jobs_vm.get_queue_overview()['legacy_unverified_count'] > 0
    assert vm.jobs_vm.enqueue_unindexed_documents()['enqueued_jobs'] > 0
    assert vm.jobs_vm.enqueue_unindexed_documents()['enqueued_jobs'] == 0
    assert engine.catalog.get_job_counts()['completed'] == 0


def test_formula_does_not_become_a_number(engine):
    with pytest.raises(ValueError, match='Formül'):
        engine.analytics_service.parse_numeric_value('=SUM(B2:B4)')


def test_research_budget_prevents_extra_work(engine):
    engine.research_service.retrieval.search_multi_level = MagicMock()
    result = engine.plan_and_research('ABC-204 sözleşmesini bul', max_steps=1)
    assert result.is_budget_exceeded
    assert result.total_steps == 0
    engine.research_service.retrieval.search_multi_level.assert_not_called()
