from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock
from pathlib import Path

import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import SecurityPolicy, StructuredTableRecord
from services.analytics_service import AnalyticsService
from services.backup_service import BackupService
from services.vector_store_service import VectorStoreService
from viewmodels.jobs_viewmodel import JobsViewModel


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[EngineModel]:
    root = tmp_path / 'archive'
    root.mkdir()
    (root / 'izin.md').write_text('# İzin\nKazı izni verilmemiştir. Süre 45 gündür.', encoding='utf-8')
    eng = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path / 'catalog.db')
    eng.scan_and_index([root])
    yield eng
    eng.close()


def test_filtered_arithmetic_and_unsupported_conditions():
    service = AnalyticsService(MagicMock())
    table = StructuredTableRecord(doc_id=1, file_name='bordro.xlsx', sheet_name='Personel',
        headers=['Görev', 'Maaş', 'Tarih'], rows=[
            {'Görev': 'Mühendis', 'Maaş': 100, 'Tarih': '2025-01-01'},
            {'Görev': 'Teknisyen', 'Maaş': 200, 'Tarih': '2025-01-01'},
            {'Görev': 'Mühendis', 'Maaş': 300, 'Tarih': '2026-01-01'}],
        cell_coordinates={'row_1:Maaş': 'B2', 'row_2:Maaş': 'B3', 'row_3:Maaş': 'B4'})
    predicate, labels = service.query_filter(table, '2025 sadece mühendis maaş toplamı')
    result = service.calculate_metric(table, 'Maaş', filter_fn=predicate)
    assert result.result_value == 100
    assert [c['cell_address'] for c in result.contributing_cells] == ['B2']
    assert len(labels) == 2
    for question in ('sadece müdür maaş toplamı', 'müdür maaş toplamı', 'mühendis hariç maaş toplamı', 'ocak maaş toplamı', 'tüm belgelerde maaş toplamı'):
        with pytest.raises(ValueError):
            service.query_filter(table, question)


def test_horizontal_sum_and_rows_after_subtotal_retained():
    cat = MagicMock()
    cat.get_document_by_id.return_value = {'file_name': 'test.xlsx'}
    def cell(r, col, raw, formula=None, cached=None):
        return dict(sheet_name='Veri', row_index=r, col_index=ord(col)-65,
                    cell_address=f'{col}{r}', raw_value=raw, formula=formula,
                    cached_value=cached, data_type='str')
    cat.get_cells_by_doc_id.return_value = [
        cell(1,'A','Personel'), cell(1,'B','Tutar'), cell(1,'C','Hesap'),
        cell(2,'A','Ali'),cell(2,'B','10'),cell(2,'C','=SUM(B2:B2)','=SUM(B2:B2)','10'),
        cell(3,'B','=SUM(B2:B2)','=SUM(B2:B2)','10'),
        cell(5,'A','Veli'),cell(5,'B','20'),cell(5,'C','=SUM(B5:B5)','=SUM(B5:B5)','20')]
    service = AnalyticsService(cat)
    table = service.reconstruct_table(1)[0]
    assert len(table.rows) == 2
    assert service.calculate_metric(table, 'Tutar').result_value == 30
    assert service.calculate_metric(table, 'Hesap').result_value == 30


def test_restore_reports_vector_failure(engine: EngineModel, tmp_path: Path, monkeypatch):
    backup = BackupService(engine.catalog)
    manifest = backup.create_backup(tmp_path / 'backup')
    monkeypatch.setattr('services.vector_store_service.VectorStoreService.sync_from_catalog',
                        MagicMock(side_effect=RuntimeError('index unavailable')))
    result = backup.restore_backup(tmp_path / 'backup' / manifest.snapshot_id / 'manifest.json')
    assert not result.success
    assert result.restored_documents == 1
    assert 'index unavailable' in result.message


def test_vector_retry_unchanged_document_and_old_vectors_preserved(engine: EngineModel, monkeypatch):
    store: VectorStoreService = engine.vector_store
    old_count = store.total_points()
    path = Path(engine.catalog.get_all_documents()[0]['file_path'])
    original = store.upsert_points
    monkeypatch.setattr(store, 'upsert_points', lambda *a, **k: 0)
    with pytest.raises(RuntimeError, match='Vektör yazımı eksik'):
        engine.ingestion_service.ingest_file(path)
    assert store.total_points() == old_count
    monkeypatch.setattr(store, 'upsert_points', original)
    assert not engine.ingestion_service.ingest_file(path)['changed']
    assert store.total_points() == old_count


def test_changed_source_embedding_outage_preserves_catalog_version(engine: EngineModel, monkeypatch):
    from services.vector_store_service import sync_catalog_vectors
    ollama: OllamaModel = engine.ollama
    monkeypatch.setattr(ollama, 'embed_texts', lambda texts, **kw: ([[0.1]*8 for _ in texts], 'dense-test'))
    sync_catalog_vectors(engine.catalog, engine.ollama, engine.vector_store, reindex_all=True)
    before = engine.catalog.get_active_document_version(1)['id']
    path = Path(engine.catalog.get_all_documents()[0]['file_path'])
    path.write_text('Değişmiş kaynak metni.', encoding='utf-8')
    monkeypatch.setattr(ollama, 'embed_texts', lambda texts, **kw: ([[0.1]*512 for _ in texts], 'hash'))
    with pytest.raises(RuntimeError, match='boyutu'):
        engine.ingestion_service.ingest_file(path)
    assert engine.catalog.get_active_document_version(1)['id'] == before
    assert engine.vector_store.collection_dim() == 8


def test_research_applies_filter_to_real_excel(engine: EngineModel):
    from openpyxl import Workbook
    path = Path(engine.catalog.get_all_documents()[0]['file_path']).parent / 'bordro.xlsx'
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = 'Personel'
    sheet.append(['Görev', 'Maaş'])
    sheet.append(['Mühendis', 100])
    sheet.append(['Teknisyen', 200])
    book.save(path)
    book.close()
    engine.ingestion_service.ingest_file(path)
    result = engine.plan_and_research('bordro.xlsx sadece mühendis maaş toplamı ne kadar?')
    assert '100,00' in result.final_synthesis
    assert '300,00' not in result.final_synthesis
    assert 'B2' in result.final_synthesis
    answer = engine.answer_question('bordro.xlsx sadece mühendis maaş toplamı ne kadar?')
    assert answer.provider_used == 'python_analytics'
    assert '100,00' in answer.answer_text
    assert not answer.abstained


def test_profile_fts_update_delete_and_bounded_retrieval(engine: EngineModel, monkeypatch):
    cat: CatalogModel = engine.catalog
    pid = cat._conn.execute('SELECT id FROM section_profiles LIMIT 1').fetchone()[0]
    cat._conn.execute('UPDATE section_profiles SET summary=? WHERE id=?', ('eşsiz çığöşü',pid))
    rows = cat.get_profile_candidates(2, 'çığöşü')
    assert any(r['id'] == pid for r in rows)
    store: VectorStoreService = engine.vector_store
    original = store.search
    limits: list[int] = []
    def search(*args, **kwargs):
        limits.append(int(kwargs['limit']))
        return original(*args, **kwargs)
    monkeypatch.setattr(store, 'search', search)
    monkeypatch.setattr(cat, 'get_active_document_profile_rows', MagicMock(side_effect=AssertionError('full scan')))
    monkeypatch.setattr(cat, 'get_active_section_profile_rows', MagicMock(side_effect=AssertionError('full scan')))
    assert engine.search_multi_level('izin', top_k=3)
    assert max(limits) <= 400
    cat._conn.execute('DELETE FROM section_profiles WHERE id=?', (pid,))
    assert not cat.get_profile_candidates(2, 'çığöşü')


def test_long_summary_includes_tail_and_every_source_range(engine: EngineModel):
    path = Path(engine.catalog.get_all_documents()[0]['file_path'])
    source = '# Uzun İzin\n' + ''.join(f'\n## Bölüm {i}\n' + ('Kaynak bilgisi. ' * 180) for i in range(20))
    source += '\nSON HÜKÜM: Kazı izni kesinlikle verilmemiştir.'
    path.write_text(source, encoding='utf-8')
    engine.ingestion_service.ingest_file(path)
    result = engine.plan_and_research('izin.md belgesini özetle')
    assert 'SON HÜKÜM' in result.final_synthesis
    assert 'model sentezi değildir' in result.final_synthesis
    version = engine.catalog.get_active_document_version(1)
    assert version is not None
    canonical = engine.catalog.get_extraction(version['id'])['full_text']
    import re
    ranges = [(int(a),int(b)) for a,b in re.findall(r'Kaynak karakterleri (\d+)–(\d+)',result.final_synthesis)]
    assert ranges[0][0] == 0
    assert ranges[-1][1] == len(canonical)
    assert all(left[1] == right[0] for left,right in zip(ranges,ranges[1:]))


def test_draft_cards_are_not_reported_as_completed(engine: EngineModel):
    overview = JobsViewModel(engine).get_queue_overview()
    assert not overview['analysis_complete']
    assert overview['active_card_states']['draft'] > 0


def test_profile_index_migrates_existing_cards_and_bounds_large_candidates(engine: EngineModel):
    cat = engine.catalog
    for suffix in ('ai', 'au', 'ad'):
        cat._conn.execute(f'DROP TRIGGER document_profiles_fts_{suffix}')
    cat._conn.execute('DROP TABLE document_profiles_fts')
    row: dict[str, Any] = dict(cat._conn.execute('SELECT * FROM document_profiles LIMIT 1').fetchone())
    row.pop('id')
    columns = list(row)
    sql = f"INSERT INTO document_profiles({','.join(columns)}) VALUES({','.join('?' for _ in columns)})"
    with cat.atomic():
        cat._conn.executemany(sql, [tuple(row.values()) for _ in range(600)])
    last = cat._conn.execute('SELECT max(id) FROM document_profiles').fetchone()[0]
    cat._conn.execute('UPDATE document_profiles SET subject=? WHERE id=?', ('eşsizsonkayıt',last))
    cat._ensure_profile_search_indexes()
    result = cat.get_profile_candidates(1, 'eşsizsonkayıt', limit=5, small_fallback=True)
    assert len(result) == 1
    assert result[0]['id'] == last
    cat._ensure_profile_search_indexes()
    assert cat._conn.execute('SELECT count(*) FROM document_profiles_fts').fetchone()[0] == 601


def test_restore_updates_live_vector_collection(engine: EngineModel, tmp_path: Path, monkeypatch):
    from services.vector_store_service import sync_catalog_vectors
    backup = BackupService(engine.catalog, engine.vector_store)
    manifest = backup.create_backup(tmp_path / 'backup')
    old_dim = engine.vector_store.collection_dim()
    ollama: OllamaModel = engine.ollama
    monkeypatch.setattr(ollama, 'embed_texts', lambda texts, **kw: ([[0.1]*8 for _ in texts], 'dense-test'))
    sync_catalog_vectors(engine.catalog, engine.ollama, engine.vector_store, reindex_all=True)
    assert engine.vector_store.collection_dim() == 8
    result = backup.restore_backup(tmp_path / 'backup' / manifest.snapshot_id / 'manifest.json')
    assert result.success, result.message
    assert engine.vector_store.collection_dim() == old_dim
    assert engine.search_multi_level('izin')
