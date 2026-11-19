"""Reproducible, local-only phase 0-2 audit against a SQLite backup."""
import sys,json,sqlite3,shutil,time
from pathlib import Path
from dataclasses import asdict
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy
from services.phase0_audit_service import inventory,draft_source_questions
from services.faz0_benchmark_service import build_pilot_archive,build_evaluation_dataset_120


def save(path,data): path.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')


def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--backup',type=Path,required=True)
    parser.add_argument('--root',type=Path,required=True);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();out=args.output;out.mkdir(parents=True,exist_ok=True)
    save(out/'inventory.json',inventory([args.root]))
    conn=sqlite3.connect(f'file:{args.backup.resolve().as_posix()}?mode=ro',uri=True);conn.row_factory=sqlite3.Row
    questions=draft_source_questions(conn)
    save(out/'real-question-candidates.json',{'status':'draft_not_acceptance_set','questions':questions})
    health={r[0]:r[1] for r in conn.execute('SELECT health_status,count(*) FROM documents GROUP BY health_status')}
    save(out/'catalog-health.json',{'scope':'Previously indexed subset, not full archive','statuses':health,
        'problems':[dict(r) for r in conn.execute("SELECT file_path,health_status,status_detail FROM documents WHERE health_status!='healthy'")]})
    tables=['documents','document_versions','sections','chunks','cells','document_profiles','section_profiles','processing_jobs']
    before={table:conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in tables}
    conn.close()
    migrated=out/'migration-drill.db';shutil.copy2(args.backup,migrated)
    cat=CatalogModel(migrated)
    after={table:cat._conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in tables}
    migration={'counts_preserved':before==after,'before':before,'after':after,
        'integrity':cat._conn.execute('PRAGMA integrity_check').fetchone()[0],
        'foreign_key_errors':len(cat._conn.execute('PRAGMA foreign_key_check').fetchall()),
        'unbound_chunks':cat._conn.execute('SELECT count(*) FROM chunks WHERE version_id IS NULL').fetchone()[0],
        'unbound_cells':cat._conn.execute('SELECT count(*) FROM cells WHERE version_id IS NULL').fetchone()[0]}
    cat.close();cat=CatalogModel(migrated);migration['repeat_migration_ok']=cat._conn.execute('PRAGMA integrity_check').fetchone()[0]=='ok';cat.close()
    save(out/'migration-report.json',migration);print('migration complete',flush=True)
    engine=EngineModel(SecurityPolicy(allowed_roots=[args.root],allow_cloud_for_internal=False),migrated)
    docs=engine.catalog.get_all_documents();selected=[]
    for ext in ['.docx','.xlsx','.pdf','.txt','.md']:
        candidates=[d for d in docs if Path(d['file_path']).suffix.lower()==ext and d['health_status']=='healthy' and Path(d['file_path']).is_file()]
        selected.extend(sorted(candidates,key=lambda d:d['size_bytes'])[:4])
    pilot=EngineModel(SecurityPolicy(allowed_roots=[args.root],allow_cloud_for_internal=False),out/'real-pilot.db')
    outcomes=[]
    for doc in selected:
        started=time.perf_counter()
        try:
            result=pilot.ingestion_service.ingest_file(doc['file_path'])
            version=pilot.catalog.get_active_document_version(result['doc_id'])
            extraction=json.loads(pilot.catalog.get_extraction(version['id'])['extraction_json'])
            offset_ok=all(extraction['full_text'][s['char_start']:s['char_end']]==s['content'] for s in extraction['sections'])
            chunk_ok=all(extraction['full_text'][c['char_start']:c['char_end']] in c['text'] for c in extraction['chunks'])
            outcomes.append({'path':doc['file_path'],'status':result['record'].health_status.value,
                'sections':len(extraction['sections']),'chunks':len(extraction['chunks']),'tables':len(extraction['tables']),
                'cells':len(extraction['cells']),'section_offsets_valid':offset_ok,'chunk_offsets_valid':chunk_ok,
                'warnings':extraction['quality_warnings'],'seconds':round(time.perf_counter()-started,3)})
        except Exception as exc: outcomes.append({'path':doc['file_path'],'error':str(exc)})
    save(out/'real-pilot-results.json',outcomes);pilot.close();print('real pilot complete',flush=True)
    # All questions remain drafts. Scores measure retrieval only, not answer correctness.
    measured=[]
    for index,q in enumerate(questions):
        started=time.perf_counter();hits=engine.search_hybrid_rrf(q['question'],top_k=10)
        measured.append({'question_id':q['question_id'],'hit_at_10':q['expected_doc_id'] in [h.doc_id for h in hits],
                         'latency_ms':round((time.perf_counter()-started)*1000,2)})
        if (index+1)%20==0: print(f'retrieval {index+1}/{len(questions)}',flush=True)
    save(out/'real-draft-retrieval.json',{'scope':'Source-location diagnostic; filename hints; not production accuracy',
        'count':len(measured),'hit_at_10':sum(r['hit_at_10'] for r in measured)/max(1,len(measured)),
        'mean_latency_ms':sum(r['latency_ms'] for r in measured)/max(1,len(measured)),
        'faithfulness':None,'results':measured});engine.close()
    synthetic=out/'synthetic';build_pilot_archive(synthetic);comparisons={}
    for structural in [False,True]:
        engine=EngineModel(SecurityPolicy(allowed_roots=[synthetic],allow_cloud_for_internal=False),use_structural_chunking=structural)
        engine.scan_and_index([synthetic]);comparisons['structured' if structural else 'legacy']=asdict(engine.evaluate_dataset(build_evaluation_dataset_120()))
        engine.close()
    save(out/'synthetic-comparison.json',comparisons);print('audit complete',flush=True)


if __name__=='__main__': main()
