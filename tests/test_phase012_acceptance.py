"""Phase 0-2 acceptance tests for immutable evidence and honest extraction."""
from pathlib import Path
from unittest.mock import MagicMock
import json
import pytest
import openpyxl
from docx import Document
from fastapi.testclient import TestClient
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy, NetworkShareConfig, ExtractionResult, FileHealthStatus
from services.document_structure_service import DocumentStructureService
from services.incremental_sync_service import IncrementalSyncService
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


@pytest.fixture
def archive(tmp_path):
    root = tmp_path / 'files'; root.mkdir()
    path = root / 'contract.md'
    path.write_text('# Contract\n## Payment\nInitial payment is 100 USD.\n', encoding='utf-8')
    engine = EngineModel(SecurityPolicy(allowed_roots=[root]), tmp_path / 'db.sqlite')
    engine.scan_and_index([root])
    yield engine, root, path
    engine.close()


def test_immutable_versions_old_trace_current_search(archive):
    engine, root, path = archive
    cat = engine.catalog
    old = cat.get_all_document_profiles()[0]
    old_text = cat.get_extraction(old.version_id)['full_text']
    old_chain = cat.trace_from_document_profile(old.id)
    path.write_text('# Contract\n## Payment\nReplacement payment is 250 EUR.', encoding='utf-8')
    engine.scan_and_index([root])
    assert len(cat.get_document_versions(old.doc_id)) == 2
    assert cat.get_extraction(old.version_id)['full_text'] == old_text
    assert cat.trace_from_document_profile(old.id) == old_chain
    assert cat.search_fts5('Initial') == []
    assert cat.search_fts5('Replacement')
    assert all('Initial' not in r['text'] for r in cat.get_all_indexed_chunks_with_embeddings())
    assert cat._conn.execute('PRAGMA foreign_key_check').fetchall() == []


def test_failure_rolls_back_metadata_source_fts_and_jobs(archive):
    engine, root, path = archive
    cat = engine.catalog
    before = cat.get_catalog_stats()
    version = cat.get_active_document_version(1)
    path.write_text('# Changed\nNew text 200 EUR.', encoding='utf-8')
    engine.ingestion_service.profiles.build_and_save_hierarchy = MagicMock(side_effect=RuntimeError('forced'))
    result = engine.scan_and_index([root])
    assert result.by_health_status['corrupted'] == 1
    assert cat.get_catalog_stats() == before
    assert cat.get_active_document_version(1) == version
    assert cat.search_fts5('Initial')
    assert cat.search_fts5('Changed') == []
    assert cat._conn.execute('SELECT count(*) FROM ingestion_events').fetchone()[0] == 1


def test_unchanged_skips_extractor_and_preserves_confidentiality(archive):
    engine, root, path = archive
    path.write_text('# Contract\nGizli belge.', encoding='utf-8')
    engine.scan_and_index([root])
    engine.structure_service.extract_structured = MagicMock(side_effect=AssertionError('must skip'))
    report = engine.scan_and_index([root])
    assert report.records[0].confidentiality.value == 'confidential'
    assert len(engine.catalog.get_document_versions(1)) == 2


def test_mid_read_source_change_is_not_committed(archive):
    engine, root, path = archive
    path.write_text('# Updated\nRead this.', encoding='utf-8')
    original = engine.structure_service.extract_structured
    def changing(p):
        result = original(p)
        p.write_text('# Race\nDifferent source.', encoding='utf-8')
        return result
    engine.structure_service.extract_structured = changing
    result = engine.scan_and_index([root])
    assert 'access_denied' in result.by_health_status
    assert len(engine.catalog.get_document_versions(1)) == 1


def test_network_uses_same_hierarchy_vectors_and_unchanged_behavior(archive):
    engine, root, path = archive
    new = root / 'network.md'; new.write_text('# Network\nBudget is 500 EUR.', encoding='utf-8')
    sync = IncrementalSyncService(engine.catalog, engine.security_policy)
    share = NetworkShareConfig(share_id='local',name='Local test',path=str(root))
    report = sync.sync_shares([share])
    assert report.added_files == [str(new)]
    profiles = engine.catalog.get_all_document_profiles()
    assert len(profiles) == 2
    assert all(r['embedding_json'] for r in engine.catalog.get_all_indexed_chunks_with_embeddings())
    assert engine.catalog.get_extraction(profiles[-1].version_id)
    assert engine.catalog.get_job_counts()['pending'] > 0
    assert sync.sync_shares([share]).unchanged_count == 2


def test_precise_quote_currency_and_long_section_chunk(archive):
    engine, root, path = archive
    path.write_text('# Contract\n## Payment\n'+('Some contractual context. '*100)+'End amount 900 EUR.\n| Name | Cost |\n| --- | --- |\n| Item | 100 USD |', encoding='utf-8')
    engine.scan_and_index([root])
    v=engine.catalog.get_active_document_version(1)
    source=engine.catalog.get_extraction(v['id'])['full_text']
    rows=engine.catalog._conn.execute("SELECT * FROM extracted_facts WHERE version_id=?",(v['id'],)).fetchall()
    assert {r['unit'] for r in rows} == {'EUR','USD'}
    for row in rows:
        assert source[row['char_start']:row['char_end']] == row['evidence_quote']
        chunk=engine.catalog._conn.execute('SELECT * FROM chunks WHERE id=?',(row['chunk_id'],)).fetchone()
        assert row['evidence_quote'] in chunk['text']
        assert chunk['char_start'] <= row['char_start'] < row['char_end'] <= chunk['char_end']


def test_docx_reading_order_and_unknown_pages(tmp_path):
    path=tmp_path/'order.docx';doc=Document()
    doc.add_heading('Contract',0);doc.add_heading('First',1);doc.add_paragraph('Before table.')
    t=doc.add_table(rows=2, cols=2)
    for row, vals in zip(t.rows,[['Name','Cost'],['Alpha','100 USD']]):
        for cell,value in zip(row.cells,vals): cell.text=value
    doc.add_paragraph('After table.');doc.add_heading('Second',1);doc.add_paragraph('Final text.');doc.save(path)
    result=DocumentStructureService().extract_structured(path)
    assert result.full_text.index('Before table.') < result.full_text.index('Alpha') < result.full_text.index('After table.') < result.full_text.index('Final text.')
    assert result.tables[0].section_id == result.sections[1].section_id
    assert all(c.page_number is None for c in result.chunks)
    for s in result.sections: assert result.full_text[s.char_start:s.char_end] == s.content
    for c in result.chunks: assert result.full_text[c.char_start:c.char_end] in c.text


def test_excel_formula_cache_and_row_boundaries(tmp_path):
    path=tmp_path/'costs.xlsx';wb=openpyxl.Workbook();ws=wb.active
    ws.append(['Name','Amount']);ws.append(['Formula','=SUM(B3:B4)'])
    for i in range(40): ws.append([f'Full row {i}',i])
    wb.save(path);wb.close()
    result=DocumentStructureService(max_chunk_chars=300).extract_structured(path)
    formula=next(c for c in result.cells if c.cell_address=='B2')
    assert formula.formula == '=SUM(B3:B4)' and formula.cached_value is None
    assert any('B2' in w for w in result.quality_warnings)
    for c in result.chunks:
        assert c.is_table and c.page_number is None and 'Tablo Sütunları' in c.text
        assert result.full_text[c.char_start:c.char_end] in c.text
        assert c.char_start == 0 or result.full_text[c.char_start-1] == '\n'


def test_mult_page_offsets_and_docling_failure_are_explicit(tmp_path):
    svc=DocumentStructureService()
    base=ExtractionResult('x.pdf',FileHealthStatus.HEALTHY,'',page_or_sheet_count=2)
    result=svc._parse_text_or_markdown_structured(base,page_blocks=[(1,'# Heading\nFirst page.'),(2,'Second page 100 USD.')])
    sec=result.sections[0]
    assert (sec.page_start,sec.page_end)==(1,2)
    assert sec.page_spans[-1]['page']==2
    assert result.full_text[sec.char_start:sec.char_end]==sec.content
    from pypdf import PdfWriter
    path=tmp_path/'scan.pdf';w=PdfWriter();w.add_blank_page(width=595,height=842);w.write(path)
    adapter=MagicMock();adapter.convert.side_effect=RuntimeError('OCR unavailable')
    result=DocumentStructureService(pdf_backend='docling',docling_adapter=adapter).extract_structured(path)
    assert result.health_status==FileHealthStatus.PARTIAL_NEEDS_OCR
    assert result.extraction_strategy=='docling_failed_native_fallback'
    assert 'OCR unavailable' in result.quality_warnings


def test_source_api_version_binding_and_permissions(archive):
    engine,root,path=archive
    client=TestClient(create_app(MainViewModel(engine=engine)))
    assert client.get('/api/archive/documents/1/versions').status_code==200
    source=client.get('/api/archive/documents/1/versions/1/source').json()
    assert source['source_available'] and '100 USD' in source['extraction']['full_text']
    assert client.get('/api/archive/documents/1/versions/999/source').status_code==404
    profile=engine.catalog.get_all_document_profiles()[0]
    assert client.get(f'/api/archive/trace/1/{profile.id}').json()['version_id']==1
    engine.security_policy.allowed_roots=[]
    assert client.get('/api/archive/documents/1/versions/1/source').status_code==403


def test_deleted_source_preserves_evidence_and_reappearance_versions(archive):
    engine,root,path=archive
    old=engine.catalog.get_all_document_profiles()[0]
    old_trace=engine.catalog.trace_from_document_profile(old.id)
    original=path.read_text(encoding='utf-8')
    path.unlink()
    sync=IncrementalSyncService(engine.catalog,engine.security_policy)
    share=NetworkShareConfig(share_id='local',name='Local',path=str(root))
    assert sync.sync_shares([share]).deleted_files
    assert engine.catalog.get_all_documents()==[]
    assert engine.catalog.search_fts5('Initial')==[]
    assert engine.catalog.trace_from_document_profile(old.id)==old_trace
    assert engine.catalog.get_extraction(old.version_id)
    path.write_text(original,encoding='utf-8')
    assert sync.sync_shares([share]).added_files
    assert engine.catalog.get_active_document_version(old.doc_id)['version_number']==2
    assert engine.catalog.search_fts5('Initial')


def test_concurrent_connection_write_cannot_join_failed_file_transaction(archive):
    import threading
    engine,root,path=archive; cat=engine.catalog
    entered=threading.Event(); attempted=threading.Event(); completed=threading.Event()
    def rollback_writer():
        try:
            with cat.atomic():
                cat._conn.execute("UPDATE documents SET file_name='rollback'")
                entered.set()
                assert attempted.wait(2)
                assert not completed.wait(.1)
                raise RuntimeError('rollback')
        except RuntimeError: pass
    def independent_writer():
        assert entered.wait(2)
        attempted.set()
        cat._conn.execute("UPDATE documents SET status_detail='independent'")
        cat._conn.commit();completed.set()
    a=threading.Thread(target=rollback_writer);b=threading.Thread(target=independent_writer)
    a.start();b.start();a.join(3);b.join(3)
    assert completed.is_set()
    row=cat.get_document_by_id(1)
    assert row['file_name']=='contract.md' and row['status_detail']=='independent'


def test_excel_old_cells_and_formula_cache_survive_versions(archive):
    import zipfile
    engine,root,_=archive
    path=root/'formulas.xlsx'
    wb=openpyxl.Workbook();ws=wb.active;ws.append(['Name','Amount']);ws.append(['Old','=1+2']);wb.save(path);wb.close()
    # Inject an Excel-saved cached result without calculating it in the extractor.
    with zipfile.ZipFile(path) as z: entries={name:z.read(name) for name in z.namelist()}
    entries['xl/worksheets/sheet1.xml']=entries['xl/worksheets/sheet1.xml'].replace(b'<f>1+2</f><v></v>',b'<f>1+2</f><v>3</v>')
    with zipfile.ZipFile(path,'w',zipfile.ZIP_DEFLATED) as z:
        for name,data in entries.items(): z.writestr(name,data)
    first=engine.ingestion_service.ingest_file(path)['doc_id']
    version=engine.catalog.get_active_document_version(first)
    cells=engine.catalog.get_cells_by_doc_id(first)
    cell=next(c for c in cells if c['cell_address']=='B2')
    assert cell['formula']=='=1+2' and cell['cached_value']=='3'
    wb=openpyxl.Workbook();ws=wb.active;ws.append(['Name','Amount']);ws.append(['New',9]);wb.save(path);wb.close()
    engine.ingestion_service.ingest_file(path)
    assert any(c['raw_value']=='New' for c in engine.catalog.get_cells_by_doc_id(first))
    assert all(c['raw_value']!='Old' for c in engine.catalog.get_cells_by_doc_id(first))
    assert engine.catalog._conn.execute('SELECT cached_value FROM cells WHERE version_id=? AND cell_address=?',(version['id'],'B2')).fetchone()[0]=='3'


def test_network_file_error_keeps_old_version_and_continues(archive):
    engine,root,path=archive
    path.write_text('# Update\nFail this one.',encoding='utf-8')
    other=root/'good.md';other.write_text('# Good\nContinue indexing.',encoding='utf-8')
    sync=IncrementalSyncService(engine.catalog,engine.security_policy)
    original=sync.structure_service.extract_structured
    def extract(p):
        if p==path: raise OSError('Unavailable source')
        return original(p)
    sync.structure_service.extract_structured=extract
    report=sync.sync_shares([NetworkShareConfig(share_id='x',name='x',path=str(root))])
    assert str(path) in report.failed_files
    assert str(other) in report.added_files
    assert len(engine.catalog.get_document_versions(1))==1
    assert engine.catalog.search_fts5('Initial')
