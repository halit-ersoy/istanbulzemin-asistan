"""Resume bounded catalog migration; never discovers or scans new archive files."""
import argparse,json,os,sqlite3,subprocess,sys,time
from pathlib import Path
from typing import Any
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from models.engine_model import EngineModel
from models.settings_model import archive_roots
from models.schemas import SecurityPolicy
from services.ingestion_service import PIPELINE_VERSION


def ingest_one(db,doc_id):
    engine=EngineModel(SecurityPolicy(allowed_roots=archive_roots(),allow_cloud_for_internal=False),db)
    doc=engine.catalog.get_document_by_id(doc_id)
    try:
        result=engine.ingestion_service.ingest_file(doc['file_path'])
        return {'status':'completed','changed':result['changed'],
                'health':result['record'].health_status.value}
    except Exception as exc:
        engine.ingestion_service.record_failure(doc['file_path'],exc)
        return {'status':'failed','error':str(exc),'previous_version_preserved':True}
    finally:engine.close()


def main():
    p=argparse.ArgumentParser();p.add_argument('--database',type=Path,required=True)
    p.add_argument('--report',type=Path,required=True);p.add_argument('--one',type=int)
    p.add_argument('--limit',type=int,default=0);p.add_argument('--timeout',type=int,default=360)
    a=p.parse_args()
    if a.one is not None:
        a.report.write_text(json.dumps(ingest_one(a.database,a.one),ensure_ascii=False),encoding='utf-8');return
    checkpoint: dict[str, Any]
    if a.report.exists():
        checkpoint=json.loads(a.report.read_text(encoding='utf-8'))
        if checkpoint['pipeline']!=PIPELINE_VERSION:raise ValueError('İşlem hattı değişti; yeni rapor yolu kullanın.')
    else:checkpoint={'pipeline':PIPELINE_VERSION,'results':{},'scope':'Existing catalog only'}
    identity=str(a.database.resolve())
    if checkpoint.get('database',identity)!=identity:raise ValueError('Kontrol noktası farklı veritabanına ait.')
    checkpoint['database']=identity
    a.report.parent.mkdir(parents=True,exist_ok=True)
    conn=sqlite3.connect(f'file:{a.database.resolve().as_posix()}?mode=ro',uri=True)
    ids=[r[0] for r in conn.execute('SELECT id FROM documents WHERE is_deleted=0 ORDER BY id')];conn.close()
    remaining=[i for i in ids if str(i) not in checkpoint['results']]
    if a.limit:remaining=remaining[:a.limit]
    for index,doc_id in enumerate(remaining,1):
        started=time.perf_counter();result_file=a.report.with_name(f'{a.report.stem}-item-{doc_id}.json')
        try:
            from services.local_process import run_local_process
            run=run_local_process([sys.executable,__file__,'--database',str(a.database),'--report',str(result_file),'--one',str(doc_id)],timeout=a.timeout)
            if run.returncode:result={'status':'failed','error':run.stderr[-1200:]}
            else:result=json.loads(result_file.read_text(encoding='utf-8'))
        except subprocess.TimeoutExpired:result={'status':'timeout','error':f'{a.timeout} saniyelik dosya sınırı aşıldı'}
        result['seconds']=round(time.perf_counter()-started,2)
        checkpoint['results'][str(doc_id)]=result
        checkpoint['remaining']=len(ids)-len(checkpoint['results'])
        temp=a.report.with_suffix('.tmp');temp.write_text(json.dumps(checkpoint,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temp,a.report)
        print(f'{index}/{len(remaining)} doc={doc_id} {result["status"]}',flush=True)
    print('Catalog batch finished',flush=True)


if __name__=='__main__':main()
