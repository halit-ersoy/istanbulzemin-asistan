from unittest.mock import MagicMock
import httpx
import pytest
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import SecurityPolicy
from services.deep_index_service import PROMPT_TEMPLATE_VERSION


@pytest.fixture
def engine(tmp_path):
    root = tmp_path / 'source'
    root.mkdir()
    (root/'report.md').write_text('# İş kapsamı\nTemel inşaatı 45 gün sürer. Bedel 12500 TL.\n', encoding='utf-8')
    e = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path/'catalog.db')
    e.scan_and_index([root])
    yield e
    e.close()


def output():
    return dict(summary='Temel inşaatı.', key_concepts=[], key_amounts=[], key_dates=[])


def test_segments_survive_failure_and_restart(engine):
    c = engine.catalog._conn
    c.execute('UPDATE sections SET content=?', ('a'*12001,))
    engine.ollama.generate_structured_json = MagicMock(side_effect=[output(), RuntimeError('interruption')])
    assert engine.deep_index_service.process_pending_jobs(1)['failed_count'] == 1
    assert c.execute('SELECT count(*) FROM analysis_segments').fetchone()[0] == 1
    engine.ollama.generate_structured_json = MagicMock(return_value=output())
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    assert engine.ollama.generate_structured_json.call_count == 2
    assert c.execute('SELECT model_name,prompt_version FROM analysis_runs').fetchone()[1] == PROMPT_TEMPLATE_VERSION


def test_failed_section_does_not_burn_document_attempts(engine):
    c = engine.catalog._conn
    c.execute("UPDATE processing_jobs SET status='failed',attempt_count=max_retries WHERE job_type='section_profile'")
    assert engine.deep_index_service.process_pending_jobs(10)['processed_count'] == 0
    assert c.execute("SELECT attempt_count FROM processing_jobs WHERE job_type='document_profile'").fetchone()[0] == 0


def test_optional_fields_validated(engine):
    bad = output(); bad['exceptions_and_notes'] = 'wrong'
    engine.ollama.generate_structured_json = MagicMock(return_value=bad)
    assert engine.deep_index_service.process_pending_jobs(1)['failed_count'] == 1


def test_local_model_rejects_remote_destination(monkeypatch):
    monkeypatch.delenv('ISTANBULZEMIN_OLLAMA_URL', raising=False)
    with pytest.raises(ValueError):
        OllamaModel(base_url='https://example.com')


def test_generation_uses_local_schema_and_rejects_truncation(monkeypatch):
    model = OllamaModel()
    monkeypatch.setattr(model, 'is_available', lambda: True)
    call = MagicMock(return_value=httpx.Response(200, request=httpx.Request('POST','http://localhost'), json={'response':'{}','done':True,'done_reason':'length'}))
    monkeypatch.setattr(httpx, 'post', call)
    with pytest.raises(RuntimeError):
        model.generate_structured_json('source', {'type':'object'})
    assert call.call_args.kwargs['trust_env'] is False
    assert call.call_args.kwargs['json']['think'] is False
    assert call.call_args.kwargs['timeout'].read == 300


def test_offline_worker_preserves_retry_budget(engine):
    result = engine.worker.run_worker_cycle(max_jobs=50, idle_sleep_sec=0)
    assert result['total_processed'] == 1
    assert result['blocked_reason']
    assert engine.catalog._conn.execute('SELECT sum(attempt_count) FROM processing_jobs').fetchone()[0] == 0


def test_model_digest_change_requeues_without_changing_sources(engine):
    service = engine.deep_index_service
    first = service.prepare_model_version('digest-1')
    c = engine.catalog._conn
    sources = [tuple(r) for r in c.execute('SELECT id,text FROM chunks')]
    c.execute("UPDATE processing_jobs SET status='completed',attempt_count=1")
    assert service.prepare_model_version('digest-1') == first
    assert engine.catalog.get_job_counts()['pending'] == 0
    second = service.prepare_model_version('digest-2')
    assert second != first
    assert engine.catalog.get_job_counts()['completed'] == 0
    assert sources == [tuple(r) for r in c.execute('SELECT id,text FROM chunks')]


def test_stop_between_segments_keeps_checkpoint(engine):
    c = engine.catalog._conn
    c.execute('UPDATE sections SET content=?', ('a'*12001,))
    def stop_after_first(**kwargs):
        engine.worker.stop()
        return output()
    engine.ollama.generate_structured_json = MagicMock(side_effect=stop_after_first)
    result = engine.worker.run_worker_cycle(max_jobs=10, idle_sleep_sec=0)
    assert result['total_succeeded'] == 0
    assert result['total_failed'] == 0
    assert c.execute('SELECT count(*) FROM analysis_segments').fetchone()[0] == 1
    assert c.execute('SELECT sum(attempt_count) FROM processing_jobs').fetchone()[0] == 0


def test_profile_and_success_commit_together(engine, monkeypatch):
    c = engine.catalog._conn
    previous = c.execute('SELECT summary,analysis_state FROM section_profiles').fetchone()
    engine.ollama.generate_structured_json = MagicMock(return_value=output())
    monkeypatch.setattr(engine.deep_index_service, '_record_run', MagicMock(side_effect=RuntimeError('disk failure')))
    assert engine.deep_index_service.process_pending_jobs(1)['failed_count'] == 1
    assert tuple(previous) == tuple(c.execute('SELECT summary,analysis_state FROM section_profiles').fetchone())
    assert engine.catalog.get_job_counts()['completed'] == 0


def test_model_fact_requires_exact_source_value_and_quote(engine):
    result = output()
    result['facts'] = [
        {'kind':'monetary_amount','value':'12500 TL','evidence_quote':'Bedel 12500 TL.'},
        {'kind':'monetary_amount','value':'90000 TL','evidence_quote':'Bedel 12500 TL.'},
        {'kind':'penalty_clause','value':'%5','evidence_quote':'Gecikme cezası %5.'},
    ]
    engine.ollama.generate_structured_json = MagicMock(return_value=result)
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    rows = engine.catalog._conn.execute('SELECT accepted,fact_id FROM analysis_evidence ORDER BY id').fetchall()
    assert [r['accepted'] for r in rows] == [1,0,0]
    assert rows[0]['fact_id']
    trace = engine.catalog.trace_from_extracted_fact(rows[0]['fact_id'])
    assert trace is not None


def test_long_document_reduction_reads_tail_and_saves_type(engine):
    c = engine.catalog._conn
    c.execute("UPDATE processing_jobs SET status='completed' WHERE job_type='section_profile'")
    c.execute("UPDATE section_profiles SET analysis_state='model_generated',summary=?", ('a'*24000+'TAIL_SOURCE',))
    generated = dict(document_type='Sözleşme',subject='Temel',purpose='İmalat',scope='Temel işleri',overall_summary='Kaynak özeti',key_entities=[])
    engine.ollama.generate_structured_json = MagicMock(return_value=generated)
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    prompts = [call.kwargs['prompt'] for call in engine.ollama.generate_structured_json.call_args_list]
    assert any('TAIL_SOURCE' in p for p in prompts)
    assert max(map(len,prompts)) < 18500
    assert c.execute('SELECT document_type FROM document_profiles').fetchone()[0] == 'Sözleşme'


def test_dense_worksheet_uses_smaller_segments_and_maps_offsets(engine):
    import json
    c = engine.catalog._conn
    prefix = '[Çalışma Sayfası: leasing] ' + ('x' * 2480)
    tail = 'ANAPARA (C20): 12500 TL.'
    full = prefix + tail
    sec_row = c.execute('SELECT id, version_id, section_id FROM sections').fetchone()
    c.execute('UPDATE sections SET content=?, char_start=0, char_end=? WHERE id=?', (full, len(full), sec_row['id']))
    c.execute('UPDATE chunks SET text=?, char_start=0, char_end=? WHERE version_id=?', (full, len(full), sec_row['version_id']))
    ext = json.loads(c.execute('SELECT extraction_json FROM source_extractions WHERE version_id=?', (sec_row['version_id'],)).fetchone()[0])
    ext['full_text'] = full
    c.execute('UPDATE source_extractions SET extraction_json=? WHERE version_id=?', (json.dumps(ext, ensure_ascii=False), sec_row['version_id']))
    c.commit()

    seg1 = output()
    seg2 = output()
    seg2['facts'] = [{'kind': 'monetary_amount', 'value': '12500 TL', 'evidence_quote': 'ANAPARA (C20): 12500 TL.'}]
    engine.ollama.generate_structured_json = MagicMock(side_effect=[seg1, seg2])
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    assert engine.ollama.generate_structured_json.call_count == 2
    fact = c.execute("SELECT fact_value, char_start, char_end FROM extracted_facts WHERE fact_key='model:monetary_amount'").fetchone()
    assert fact['fact_value'] == '12500 TL'
    assert full[fact['char_start']:fact['char_end']] == 'ANAPARA (C20): 12500 TL.'


def test_pdf_newline_wrapped_quote_resolves_verbatim_and_rejects_invalid_kind(engine):
    import json
    c = engine.catalog._conn
    full = 'Sözleşme kapsamında\nBedel 12500\nTL olarak\nbelirlendi. İndirim beş hesap dönemi sürer. yard1mlar hariç.\nSaygılarımızla.'
    sec_row = c.execute('SELECT id, version_id FROM sections').fetchone()
    c.execute('UPDATE sections SET content=?, char_start=0, char_end=? WHERE id=?', (full, len(full), sec_row['id']))
    c.execute('UPDATE chunks SET text=?, char_start=0, char_end=? WHERE version_id=?', (full, len(full), sec_row['version_id']))
    ext = json.loads(c.execute('SELECT extraction_json FROM source_extractions WHERE version_id=?', (sec_row['version_id'],)).fetchone()[0])
    ext['full_text'] = full
    c.execute('UPDATE source_extractions SET extraction_json=? WHERE version_id=?', (json.dumps(ext, ensure_ascii=False), sec_row['version_id']))
    c.commit()

    result = output()
    result['facts'] = [
        {'kind': 'monetary_amount', 'value': '12500 TL', 'evidence_quote': 'Bedel 12500 TL olarak belirlendi.'},
        {'kind': 'duration_date', 'value': 'Saygılarımızla', 'evidence_quote': 'Saygılarımızla.'},
        {'kind': 'monetary_amount', 'value': '12500 TL', 'evidence_quote': 'Bedel 12500 TL şeklinde belirlendi.'},
        {'kind': 'duration_date', 'value': 'beş hesap dönemi', 'evidence_quote': 'İndirim beş hesap dönemi sürer.'},
        {'kind': 'monetary_amount', 'value': 'yard1mlar', 'evidence_quote': 'yard1mlar hariç.'},
    ]
    engine.ollama.generate_structured_json = MagicMock(return_value=result)
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    ev = c.execute('SELECT accepted, rejection_reason, fact_id FROM analysis_evidence ORDER BY id').fetchall()
    assert [r['accepted'] for r in ev] == [1, 0, 0, 1, 0]
    assert 'uyuşmuyor' in ev[1]['rejection_reason']
    assert 'uyuşmuyor' in ev[4]['rejection_reason']
    fact = c.execute('SELECT evidence_quote, char_start, char_end FROM extracted_facts WHERE id=?', (ev[0]['fact_id'],)).fetchone()
    assert fact['evidence_quote'] == 'Bedel 12500\nTL olarak\nbelirlendi.'
    assert full[fact['char_start']:fact['char_end']] == fact['evidence_quote']


def test_boundary_aware_segmentation_keeps_numbers_intact(engine):
    c = engine.catalog._conn
    lines = ['[Çalışma Sayfası: kar] ' + ('A1: deneme | ' * 5)]
    while sum(len(x) + 1 for x in lines) < 2492:
        lines.append('SATIR: ' + ('k' * 70))
    lines.append('KALAN: 2.367.000,00 TL.')
    full = '\n'.join(lines)
    c.execute('UPDATE sections SET content=?', (full,))
    c.commit()

    engine.ollama.generate_structured_json = MagicMock(return_value=output())
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    prompts = [call.kwargs['prompt'] for call in engine.ollama.generate_structured_json.call_args_list]
    assert len(prompts) == 2
    assert '2.367.000,00 TL.' not in prompts[0]
    assert '2.367.000,00 TL.' in prompts[1]


def test_empty_body_section_skips_model_without_prompt_leakage(engine):
    c = engine.catalog._conn
    c.execute("UPDATE sections SET title='1. Hayat sigorta primleri,', content=''")
    c.commit()
    engine.ollama.generate_structured_json = MagicMock(side_effect=AssertionError('Model should not be called on empty body'))
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    prof = c.execute('SELECT summary, analysis_state, exceptions_notes_json FROM section_profiles').fetchone()
    assert prof['analysis_state'] == 'model_generated'
    assert '1. Hayat sigorta primleri,' in prof['summary']
    assert prof['exceptions_notes_json'] == '[]'


