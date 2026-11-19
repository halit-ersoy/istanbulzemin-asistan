"""Completion acceptance tests for phase 0/1/2, without model network calls."""
from pathlib import Path
from unittest.mock import MagicMock
import json,zipfile
import pytest
import openpyxl
from docx import Document
from fastapi.testclient import TestClient
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy,ExtractionResult,FileHealthStatus
from services.document_structure_service import DocumentStructureService
from services.source_validation import validate_extraction
from services.evaluation_suite_service import EvaluationSuiteService
from workers.ocr_orientation import read_oriented,restore_box
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class FakeImage:
    def __init__(self,turn=0): self.turn=turn;self.size=(100,200)
    def rotate(self,angle,expand=True):return FakeImage(-angle)
    def close(self):pass


def test_empty_ocr_retries_rotations_and_restores_coordinates():
    box=[[10,20],[50,20],[50,60],[10,60]]
    def read(image):return [(box,'ELEKTRIK PANOSU KONTROL FORMU',.95)] if image.turn==90 else []
    lines,turn=read_oriented(FakeImage(),read)
    assert turn==90 and lines[0][0]==[[20.,150.],[60.,150.],[60.,190.],[20.,190.]]
    assert restore_box(box,180,100,200)==[[50.,140.],[90.,140.],[90.,180.],[50.,180.]]
    assert restore_box(box,270,100,200)==[[40.,10.],[80.,10.],[80.,50.],[40.,50.]]


def test_confident_ocr_does_not_rotate_needlessly():
    read=MagicMock(return_value=[([[0,0],[1,0],[1,1],[0,1]],'Reliable readable sentence',.99)]*3)
    _,turn=read_oriented(FakeImage(),read)
    assert turn==0 and read.call_count==1


def test_auto_ocr_only_receives_missing_pages_and_keeps_native_text(monkeypatch,tmp_path):
    adapter=MagicMock();adapter.convert.return_value={'pages':[(2,'Recovered second page 12500 USD.')],
        'document':{'selected_pages':[2]},'ocr_enabled':True,'status':'success','errors':[]}
    svc=DocumentStructureService(pdf_backend='auto',docling_adapter=adapter)
    monkeypatch.setattr(svc,'_native_pdf_pages',lambda path:[(1,'# Native\nOriginal first page.'),(2,'')])
    result=svc._parse_pdf_structured(tmp_path/'mixed.pdf',ExtractionResult('mixed.pdf',FileHealthStatus.PARTIAL_NEEDS_OCR,''))
    adapter.convert.assert_called_once_with(tmp_path/'mixed.pdf',needs_ocr=True,page_numbers=[2])
    assert 'Original first page.' in result.full_text and '12500 USD' in result.full_text
    assert {c.page_number for c in result.chunks}=={1,2}
    validate_extraction(result)


def test_auto_does_not_start_ocr_for_native_pdf(monkeypatch,tmp_path):
    adapter=MagicMock();svc=DocumentStructureService(pdf_backend='auto',docling_adapter=adapter)
    monkeypatch.setattr(svc,'_native_pdf_pages',lambda path:[(1,'# Heading\nNative contents.')])
    result=svc._parse_pdf_structured(tmp_path/'native.pdf',ExtractionResult('native.pdf',FileHealthStatus.HEALTHY,''))
    adapter.convert.assert_not_called();assert result.chunks


def test_structural_elements_and_real_word_footnotes(tmp_path):
    path=tmp_path/'notes.docx';doc=Document();doc.add_heading('Contract',0)
    doc.add_paragraph('Terms apply.');doc.add_paragraph('- Listed condition.')
    table=doc.add_table(rows=2,cols=2);table.cell(0,0).merge(table.cell(0,1)).text='Merged heading'
    table.cell(1,0).text='Item';table.cell(1,1).text='20 EUR';doc.save(path)
    with zipfile.ZipFile(path) as z:files={n:z.read(n) for n in z.namelist()}
    files['word/document.xml']=files['word/document.xml'].replace(b'Terms apply.</w:t>',b'Terms apply.</w:t><w:footnoteReference w:id="1"/>')
    files['word/footnotes.xml']=b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:footnote w:id="1"><w:p><w:r><w:t>Source footnote.</w:t></w:r></w:p></w:footnote></w:footnotes>'
    with zipfile.ZipFile(path,'w') as z:
        for name,data in files.items():z.writestr(name,data)
    r=DocumentStructureService().extract_structured(path)
    assert '[1] Source footnote.' in r.footnotes
    assert {'title','paragraph','list_item','footnote','table'} <= {e['type'] for e in r.structural_elements}
    assert r.tables[0].cell_spans==[{'row_start':0,'row_end':1,'col_start':0,'col_end':2}]
    validate_extraction(r)


def test_xlsx_merged_ranges_and_blank_column_addresses(tmp_path):
    path=tmp_path/'merged.xlsx';wb=openpyxl.Workbook();ws=wb.active
    ws.merge_cells('A1:B1');ws['A1']='Budget';ws['C1']='Amount';ws['A2']='Item';ws['C2']=45;wb.save(path);wb.close()
    r=DocumentStructureService().extract_structured(path)
    assert r.excel_schemas[0].merged_ranges==['A1:B1']
    assert next(c for c in r.cells if c.cell_address=='C2').column_header=='Amount'
    validate_extraction(r)


def test_bad_source_coordinates_are_rejected_before_indexing(tmp_path):
    path=tmp_path/'test.md';path.write_text('# Heading\nCorrect text.',encoding='utf-8')
    r=DocumentStructureService().extract_structured(path);r.chunks[0].char_end=len(r.full_text)+5
    with pytest.raises(ValueError,match='sınırı'):validate_extraction(r)


@pytest.fixture
def engine(tmp_path):
    path=tmp_path/'document.md';path.write_text('# Foundation\nFoundation report states 500 USD.',encoding='utf-8')
    e=EngineModel(SecurityPolicy(allowed_roots=[tmp_path],allow_cloud_for_internal=False));e.ingestion_service.ingest_file(path)
    yield e,path
    e.close()


def test_source_hierarchy_and_original_are_version_bound(engine):
    e,path=engine;client=TestClient(create_app(MainViewModel(engine=e)))
    prefix='/api/archive/documents/1/versions/1'
    hierarchy=client.get(prefix+'/hierarchy').json()
    assert hierarchy['document_profiles'] and hierarchy['sections']
    assert client.get(prefix+'/original').content==path.read_bytes()
    path.write_text('Changed after indexing',encoding='utf-8')
    assert client.get(prefix+'/original').status_code==422
    assert client.get('/api/archive/documents/2/versions/1/hierarchy').status_code==404
    e.security_policy.allowed_roots=[]
    assert client.get(prefix+'/hierarchy').status_code==403
    assert client.get(prefix+'/original').status_code==403


def test_evaluation_records_measurements_without_claiming_acceptance(engine):
    e,path=engine;data={'name':'Pilot','status':'draft','questions':[
        {'question_id':'q1','question':'Foundation report','expected_file_path':str(path)},
        {'question_id':'q2','question':'zxqnovalue submarine quasar','should_abstain':True}]}
    result=EvaluationSuiteService(e).run(data)
    assert result['hit_at_10']==1 and result['question_count']==2
    assert result['release_accepted'] is False and result['faithfulness'] is None
    data['questions'][1]['question_id']='q1'
    with pytest.raises(ValueError,match='benzersiz'):EvaluationSuiteService(e).run(data)


def test_evaluation_api_and_source_viewer_are_available(engine):
    e,path=engine;client=TestClient(create_app(MainViewModel(engine=e)))
    assert 'source-dialog' in client.get('/').text
    assert 'openSource' in client.get('/static/dashboard.js').text
    assert client.post('/api/evaluation/run',json={'questions':[]}).status_code==422
    result=client.post('/api/evaluation/run',json={'questions':[{'question_id':'q','question':'Foundation','expected_file_path':str(path)}]})
    assert result.status_code==200 and result.json()['scope']=='retrieval_only'


def test_heading_only_cards_have_exact_source_chunks(tmp_path):
    path=tmp_path/'headings.md';path.write_text('# Main\n## Sub\n### Detail\nContent.',encoding='utf-8')
    e=EngineModel(SecurityPolicy(allowed_roots=[tmp_path]))
    try:
        e.ingestion_service.ingest_file(path)
        source=e.catalog.get_extraction(e.catalog.get_active_document_version(1)['id'])['full_text']
        for card in e.catalog.get_all_section_profiles():
            trace=e.catalog.trace_from_section_profile(card.id)
            assert trace.source_chunks
            for chunk in trace.source_chunks:assert source[chunk['char_start']:chunk['char_end']] in chunk['text']
    finally:e.close()


def test_v3_snapshot_upgrade_reuses_extraction_without_rereading(engine):
    e,path=engine
    version=e.catalog.get_active_document_version(1)
    e.catalog._conn.execute("UPDATE source_extractions SET pipeline_version=replace(pipeline_version,'phase012-source-v4','phase012-source-v3') WHERE version_id=?",(version['id'],))
    e.structure_service.extract_structured=MagicMock(side_effect=AssertionError('Must reuse source snapshot'))
    result=e.ingestion_service.ingest_file(path)
    assert result['changed'] and e.catalog.get_active_document_version(1)['version_number']==2


def test_local_worker_timeout_reaps_owned_process():
    import subprocess,sys,time
    from services.local_process import run_local_process
    started=time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        run_local_process([sys.executable,'-c','import time; time.sleep(30)'],timeout=.2)
    assert time.monotonic()-started<10
    result=run_local_process([sys.executable,'-c','print("worker recovered")'],timeout=10)
    assert result.returncode==0 and result.stdout.strip()=='worker recovered'
