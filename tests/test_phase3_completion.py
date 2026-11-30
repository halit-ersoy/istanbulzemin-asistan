from collections.abc import Iterator
from unittest.mock import MagicMock
import httpx
import pytest
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import SecurityPolicy
from services.deep_index_service import DeepIndexService, PROMPT_TEMPLATE_VERSION
from workers.indexing_worker import IndexingWorker


@pytest.fixture
def engine(tmp_path) -> Iterator[EngineModel]:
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
    monkeypatch.setattr('httpx.post', call)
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
    deep_index: DeepIndexService = engine.deep_index_service
    monkeypatch.setattr(deep_index, '_record_run', MagicMock(side_effect=RuntimeError('disk failure')))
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
    # 1) Heading-only meaningful title must reach the model cleanly without prompt leakage
    c.execute("UPDATE sections SET title='1. Hayat sigorta primleri,', content=''")
    c.commit()
    engine.ollama.generate_structured_json = MagicMock(
        return_value=dict(summary='1. Hayat sigorta primleri, kapsamındadır.', key_concepts=[], key_amounts=[], key_dates=[])
    )
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    assert engine.ollama.generate_structured_json.call_count == 1
    prof = c.execute('SELECT summary, analysis_state, production_method, exceptions_notes_json FROM section_profiles').fetchone()
    assert prof['analysis_state'] == 'model_generated'
    assert prof['production_method'] == 'llm_single'
    assert '1. Hayat sigorta primleri,' in prof['summary']
    assert prof['exceptions_notes_json'] == '[]'

    # 2) Truly empty source (empty title, empty body, no cells, healthy doc) skips model as empty_verified
    v2 = engine.deep_index_service.prepare_model_version('digest-empty-check')
    c.execute("UPDATE sections SET title='', content='   '")
    c.commit()
    engine.ollama.generate_structured_json = MagicMock(side_effect=AssertionError('Model should not be called on truly empty section'))
    assert engine.deep_index_service.process_pending_jobs(1)['succeeded_count'] == 1
    prof_empty = c.execute(
        'SELECT analysis_state, production_method FROM section_profiles WHERE index_version_id=?',
        (v2,),
    ).fetchone()
    assert prof_empty['analysis_state'] == 'empty_verified'
    assert prof_empty['production_method'] == 'empty_verified'



def test_default_deep_analysis_model_is_qwen35_4b(monkeypatch):
    from pathlib import Path
    from models.settings_model import DEFAULT_DEEP_ANALYSIS_MODEL

    assert DEFAULT_DEEP_ANALYSIS_MODEL == 'qwen3.5:4b'
    monkeypatch.delenv('ISTANBULZEMIN_LLM_MODEL', raising=False)
    assert OllamaModel().llm_model == 'qwen3.5:4b'
    monkeypatch.setenv('ISTANBULZEMIN_LLM_MODEL', '   ')
    assert OllamaModel().llm_model == 'qwen3.5:4b'

    root = Path(__file__).resolve().parents[1]
    antigravity_text = (root / 'antigravity.bat').read_text(encoding='utf-8')
    assert 'ISTANBULZEMIN_LLM_MODEL=qwen3.5:4b' in antigravity_text
    assert 'qwen3:4b-instruct' not in antigravity_text

    derin_text = (root / 'Derin-Analiz.bat').read_text(encoding='utf-8')
    assert 'max_seconds=None' in derin_text
    assert 'main_vm.close()' in derin_text


def test_enqueue_and_ingest_follow_active_index_version_after_prepare(tmp_path):
    from viewmodels.main_viewmodel import MainViewModel

    root = tmp_path / 'archive'
    root.mkdir()
    (root / 'doc1.md').write_text('# Bölüm 1\nTemel kazı 12500 TL.\n', encoding='utf-8')
    vm = MainViewModel(allowed_roots=[root], db_path=tmp_path / 'catalog.db')
    try:
        vm.engine.scan_and_index([root])
        v1_jobs_before = vm.engine.catalog._conn.execute(
            'SELECT COUNT(*) FROM processing_jobs WHERE index_version_id=1'
        ).fetchone()[0]
        v2 = vm.engine.deep_index_service.prepare_model_version('digest-qwen35')
        assert v2 != 1
        assert vm.engine.catalog.get_current_index_version_id() == v2

        # Enqueue must NOT create duplicate jobs under index_version_id=1 or v2, while preserving v1 history
        enq = vm.jobs_vm.enqueue_unindexed_documents()
        assert enq['enqueued_jobs'] == 0
        v1_jobs_after = vm.engine.catalog._conn.execute(
            'SELECT COUNT(*) FROM processing_jobs WHERE index_version_id=1'
        ).fetchone()[0]
        assert v1_jobs_after == v1_jobs_before
        active_vers = [
            r['index_version_id'] for r in vm.engine.catalog.get_pending_jobs(limit=50)
        ]
        assert active_vers and set(active_vers) == {v2}

        # Newly ingested document after prepare_model_version must target v2 and run cleanly
        (root / 'doc2.md').write_text('# Bölüm A\nSüre 30 gün, bedel 5000 TL.\n', encoding='utf-8')
        vm.engine.scan_and_index([root])
        def _grounded_mock(prompt, json_schema, fallback_data=None):
            text = 'Kaynak özeti: 30 gün, 5000 TL.' if '5000' in prompt else 'Kaynak özeti: 12500 TL.'
            return {
                key: ([] if spec['type'] == 'array' else (False if spec['type'] == 'boolean' else text))
                for key, spec in json_schema['properties'].items()
            }

        vm.engine.ollama.generate_structured_json = MagicMock(side_effect=_grounded_mock)
        stats = vm.engine.deep_index_service.process_pending_jobs(batch_size=20)
        assert stats['failed_count'] == 0
        assert vm.engine.catalog.get_job_counts(active_only=True)['pending'] == 0
    finally:
        vm.close()


def test_skipped_section_does_not_block_document_profile(tmp_path):
    root = tmp_path / 'archive'
    root.mkdir()
    (root / 'multi.md').write_text(
        '# Başlık\n\n## 1. Birinci Bölüm\nİlk kısım 100 TL.\n\n## 2. Eksik Bölüm\nİkinci kısım 200 TL.\n',
        encoding='utf-8',
    )
    e = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path / 'catalog.db')
    try:
        e.scan_and_index([root])
        c = e.catalog._conn
        sec_jobs = c.execute(
            "SELECT id, section_db_id FROM processing_jobs WHERE job_type='section_profile' ORDER BY id"
        ).fetchall()
        assert len(sec_jobs) >= 2
        # Simulate last section missing in sections / skipped
        c.execute("UPDATE processing_jobs SET status='skipped', error_message='Atlandı' WHERE id=?", (sec_jobs[-1]['id'],))
        c.commit()

        def _grounded_multi(prompt, json_schema, fallback_data=None):
            text = 'İlk kısım 100 TL özetidir.' if '100' in prompt else 'Belge başlık bölümü.'
            return {
                key: ([] if spec['type'] == 'array' else (False if spec['type'] == 'boolean' else text))
                for key, spec in json_schema['properties'].items()
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_grounded_multi)
        res = e.deep_index_service.process_pending_jobs(batch_size=20)
        assert res['failed_count'] == 0
        doc_job = c.execute("SELECT status FROM processing_jobs WHERE job_type='document_profile'").fetchone()
        assert doc_job['status'] == 'completed'
    finally:
        e.close()


def test_deep_index_preserves_metadata_in_normalized_summary(engine):
    c = engine.catalog._conn
    c.execute("UPDATE document_profiles SET related_project_codes_json='[\"IZM-2026-77\"]'")
    c.commit()

    def _fake(prompt, json_schema, fallback_data=None):
        if 'summary' in json_schema['properties']:
            return {
                'summary': 'Temel inşaatı 45 gün sürer. Bedel 12500 TL.',
                'key_concepts': ['Kazık İmalatı'],
                'key_amounts': ['12500 TL'],
                'key_dates': ['45 gün'],
            }
        return {
            'document_type': 'Sözleşme',
            'subject': 'Fikirtepe İksa İşi',
            'purpose': 'Temel güvenliği',
            'scope': 'Fore kazık imalatı',
            'overall_summary': 'Bedel 12500 TL ve süre 45 gündür.',
            'key_entities': ['Anadolu Yapı'],
        }

    engine.ollama.generate_structured_json = MagicMock(side_effect=_fake)
    res = engine.deep_index_service.process_pending_jobs(batch_size=10)
    assert res['failed_count'] == 0

    sp_norm = c.execute('SELECT normalized_summary FROM section_profiles').fetchone()[0]
    assert 'kazik imalati' in sp_norm
    assert 'is kapsami' in sp_norm

    dp_norm = c.execute('SELECT normalized_summary FROM document_profiles').fetchone()[0]
    assert 'fikirtepe iksa isi' in dp_norm
    assert 'anadolu yapi' in dp_norm
    assert 'izm-2026-77' in dp_norm


def test_start_worker_cycle_passes_live_model_digest(tmp_path, monkeypatch):
    from viewmodels.main_viewmodel import MainViewModel

    vm = MainViewModel(allowed_roots=[tmp_path], db_path=tmp_path / 'digest_test.db')
    try:
        ollama: OllamaModel = vm.engine.ollama
        worker: IndexingWorker = vm.jobs_vm.worker
        monkeypatch.setattr(ollama, 'is_available', lambda: True)
        monkeypatch.setattr(ollama, 'readiness', lambda: {'ready': True, 'model_digest': 'sha256-live'})
        captured = {}

        def _fake_cycle(**kwargs):
            captured.update(kwargs)
            return {'total_processed': 0}

        monkeypatch.setattr(worker, 'run_worker_cycle', _fake_cycle)
        vm.jobs_vm.start_worker_cycle(max_jobs=10, max_seconds=None)
        assert captured['model_digest'] == 'sha256-live'
        assert captured['max_seconds'] is None
    finally:
        vm.close()


def test_outer_quoted_evidence_quote_still_grounds_fact(tmp_path):
    root = tmp_path / 'archive'
    root.mkdir()
    (root / 'quote.md').write_text('# Maliyet\nProje (B2): IZM-2025-901 bedeli 85000 TL.\n', encoding='utf-8')
    e = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path / 'catalog.db')
    try:
        e.scan_and_index([root])

        def _fake(prompt, json_schema, fallback_data=None):
            if 'summary' in json_schema['properties']:
                return {
                    'summary': 'IZM-2025-901 bedeli 85000 TL.',
                    'key_concepts': ['Maliyet'],
                    'key_amounts': ['85000 TL'],
                    'key_dates': [],
                    'exceptions_and_notes': [],
                    'facts': [
                        {
                            'kind': 'project_code',
                            'value': 'IZM-2025-901',
                            'evidence_quote': '"Proje (B2): IZM-2025-901"',
                        }
                    ],
                }
            return {
                'document_type': 'Not',
                'subject': 'Maliyet',
                'purpose': 'Takip',
                'scope': 'Proje bedeli',
                'overall_summary': 'IZM-2025-901 bedeli 85000 TL.',
                'key_entities': ['IZM-2025-901'],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_fake)
        res = e.deep_index_service.process_pending_jobs(batch_size=10)
        assert res['failed_count'] == 0
        ev = e.catalog._conn.execute('SELECT accepted, fact_id FROM analysis_evidence').fetchall()
        assert len(ev) == 1
        assert ev[0]['accepted'] == 1
        assert ev[0]['fact_id'] is not None
    finally:
        e.close()


def test_ungrounded_numbers_in_section_arrays_are_filtered(tmp_path):
    root = tmp_path / 'archive'
    root.mkdir()
    (root / 'clean.md').write_text('# Rapor\nStandart deney sonucu 42 darbedir.\n', encoding='utf-8')
    e = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path / 'catalog.db')
    try:
        e.scan_and_index([root])

        def _fake(prompt, json_schema, fallback_data=None):
            if 'summary' in json_schema['properties']:
                return {
                    'summary': 'Ortalama 42 darbe ölçüldü.',
                    'key_concepts': ['Deney sonucu', 'Uydurma 999 kavram'],
                    'key_amounts': ['%75', '42 darbe'],
                    'key_dates': ['4 gün'],
                    'exceptions_and_notes': ['100 TL ek maliyet'],
                    'facts': [],
                }
            assert '%75' not in prompt
            assert '100 TL' not in prompt
            assert '4 gün' not in prompt
            return {
                'document_type': 'Rapor',
                'subject': 'Arazi Deneyi',
                'purpose': 'Sonuç',
                'scope': 'Deney',
                'overall_summary': 'Ortalama 42 darbe ölçüldü.',
                'key_entities': ['Arazi Deneyi'],
            }

        e.ollama.generate_structured_json = MagicMock(side_effect=_fake)
        res = e.deep_index_service.process_pending_jobs(batch_size=10)
        assert res['failed_count'] == 0
        sp = e.catalog._conn.execute(
            'SELECT key_concepts_json, key_amounts_json, key_dates_json, exceptions_notes_json FROM section_profiles'
        ).fetchone()
        assert sp['key_concepts_json'] == '["Deney sonucu"]'
        assert sp['key_amounts_json'] == '["42 darbe"]'
        assert sp['key_dates_json'] == '[]'
        assert sp['exceptions_notes_json'] == '[]'
    finally:
        e.close()


def test_numeric_grounding_accepts_turkish_scale_words_when_exact_value_exists():
    from services.answer_validation import require_numeric_grounding, unsupported_numbers

    assert unsupported_numbers('Toplam tutar 85 bin liradır.', 'Tutar_TL: 85000') == []
    assert unsupported_numbers('Proje bedeli 2,5 milyon TL.', 'Bedel: 2.500.000 TL') == []
    assert unsupported_numbers('Toplam tutar 84 bin liradır.', 'Tutar_TL: 85000') == ['84']
    require_numeric_grounding('Toplam 85 bin TL ve tarih 15.03.2025.', '85.000 TL 15.03.2025')




