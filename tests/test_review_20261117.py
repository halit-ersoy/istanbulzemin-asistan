from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock
import httpx
import pytest
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.provider_model import ProviderModel
from models.schemas import SecurityPolicy
from services.vector_store_service import sync_catalog_vectors

@pytest.fixture
def engine(tmp_path: Path) -> Iterator[EngineModel]:
    root=tmp_path/'archive';root.mkdir()
    (root/'izin.md').write_text('# İzin koşulları\nKazı izni verilmemiştir. İş süresi 45 gündür.\n',encoding='utf-8')
    e=EngineModel(SecurityPolicy(allowed_roots=[root]),tmp_path/'catalog.db')
    e.scan_and_index([root])
    yield e
    e.close()

def snapshot(e: EngineModel):
    return {table:[tuple(r) for r in e.catalog._conn.execute(f'SELECT id,embedding_json FROM {table} ORDER BY id')] for table in ['chunks','section_profiles','document_profiles']}

def dense(texts,**kwargs):
    return [[0.1]*8 for _ in texts], 'embeddinggemma'

def test_dense_outage_preserves_sqlite_and_qdrant(engine: EngineModel, monkeypatch):
    ollama: OllamaModel = engine.ollama
    monkeypatch.setattr(ollama,'embed_texts',dense)
    engine.reindex_vectors(reindex_all=True)
    before=snapshot(engine);count=engine.vector_store.total_points()
    monkeypatch.setattr(ollama,'embed_texts',lambda texts,**kw: ([[0.1]*512 for _ in texts],'deterministic-hash-512'))
    with pytest.raises(RuntimeError,match='hash'):
        engine.reindex_vectors(reindex_all=True)
    assert snapshot(engine)==before
    assert engine.vector_store.collection_dim()==8
    assert engine.vector_store.total_points()==count

def test_mid_batch_failure_does_not_commit_partial_vectors(engine: EngineModel, monkeypatch):
    before=snapshot(engine)
    responses=[([[0.1]*8],'embeddinggemma'),([[0.1]*8],'embeddinggemma'),([[0.1]*512],'deterministic-hash-512')]
    ollama: OllamaModel = engine.ollama
    monkeypatch.setattr(ollama,'embed_texts',MagicMock(side_effect=responses))
    with pytest.raises(RuntimeError):
        sync_catalog_vectors(engine.catalog,engine.ollama,engine.vector_store,reindex_all=True,require_dense=True)
    assert snapshot(engine)==before

def test_summary_uses_raw_source_not_wrong_model_card(engine: EngineModel):
    engine.catalog._conn.execute("UPDATE section_profiles SET summary='YANLIS_KART: Kazı izni verilmiştir.',analysis_state='model_generated'")
    engine.provider.call_ollama_api=MagicMock(return_value='Kaynakta kazı izni verilmemiştir.')
    result=engine.plan_and_research('izin.md belgesini özetle',max_steps=5)
    prompt=engine.provider.call_ollama_api.call_args.args[0]
    assert 'Kazı izni verilmemiştir' in prompt
    assert 'YANLIS_KART' not in prompt
    assert 'YANLIS_KART' not in result.final_synthesis
    assert 'kaynak karakterinin tamamı' in result.final_synthesis
    assert not any('örnekleme' in q for q in result.unresolved_questions)

def test_truncated_provider_output_is_not_success(monkeypatch):
    response=httpx.Response(200,request=httpx.Request('POST','http://localhost'),json={'done':True,'done_reason':'length','response':'Yarım cevap'})
    monkeypatch.setattr('httpx.post',lambda *a,**k:response)
    assert ProviderModel(SecurityPolicy())._post_ollama_generate('soru') is None

def test_numeric_guard_rejects_live_hallucination_and_preserves_amount_format():
    from services.answer_validation import unsupported_numbers
    source='Sözleşme bedeli 12500 TL, süre 45 gün. Gecikme cezası belirtilmemiştir.'
    assert unsupported_numbers('Bedel 12.500 TL, süre 45 gün.',source)==[]
    assert unsupported_numbers('Ceza %10 olarak hesaplanabilir.',source)==['10']
    assert unsupported_numbers('Tutar 1.5 TL.','Tutar 15 TL.')==['1.5']

def test_research_synthesis_rejects_unsupported_penalty(monkeypatch):
    provider=ProviderModel(SecurityPolicy())
    monkeypatch.setattr(provider,'call_ollama_api',lambda prompt:'Gecikme cezası %10 uygulanır.')
    text,backend,notes=provider.synthesize_research_blocks('Ceza nedir?',[{'doc_id':1,'file_name':'contract.md','content':'Gecikme cezası belirtilmemiştir.'}],'section_deep_read',{},prefer_cloud=False)
    assert text is None and backend=='extractive_fallback'
    assert any('sayı' in n for n in notes)
