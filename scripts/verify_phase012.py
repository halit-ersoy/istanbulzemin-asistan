"""Read-only phase 0-2 release gate against the real catalog and pre-change backup."""
import argparse,json,sqlite3,sys
from pathlib import Path
from typing import Any
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.extraction_codec import decode_extraction
from services.source_validation import validate_extraction


def audit(database,backup):
    c=sqlite3.connect(f'file:{Path(database).resolve().as_posix()}?mode=ro',uri=True);c.row_factory=sqlite3.Row
    report: dict[str, Any]={'integrity':c.execute('PRAGMA integrity_check').fetchone()[0],
            'foreign_key_errors':len(c.execute('PRAGMA foreign_key_check').fetchall()),'violations':[],
            'documents':c.execute('SELECT count(*) FROM documents WHERE is_deleted=0').fetchone()[0],
            'source_snapshots_validated':0,'section_cards_validated':0,'facts_validated':0,'exceptions':[]}
    c.execute('ATTACH DATABASE ? AS old',(str(Path(backup).resolve()),))
    report['historical_chunks_missing_or_changed']=c.execute('''SELECT count(*) FROM old.chunks old LEFT JOIN main.chunks new ON new.id=old.id
      WHERE new.id IS NULL OR new.text!=old.text OR new.char_start!=old.char_start OR new.char_end!=old.char_end''').fetchone()[0]
    report['historical_cells_missing_or_changed']=c.execute('''SELECT count(*) FROM old.cells old LEFT JOIN main.cells new ON new.id=old.id
      WHERE new.id IS NULL OR new.raw_value!=old.raw_value OR new.cell_address!=old.cell_address''').fetchone()[0]
    for doc in c.execute('''SELECT d.*,v.id AS version_id,x.extraction_json FROM documents d
          JOIN document_versions v ON v.doc_id=d.id AND v.is_active=1
          LEFT JOIN source_extractions x ON x.version_id=v.id WHERE d.is_deleted=0''').fetchall():
        if doc['health_status']!='healthy':report['exceptions'].append({'doc_id':doc['id'],'health':doc['health_status'],'detail':doc['status_detail']})
        if not doc['extraction_json']:
            if doc['is_indexed']:report['violations'].append(f"{doc['id']}: indexed source snapshot absent")
            continue
        extraction=decode_extraction(json.loads(doc['extraction_json']))
        try:validate_extraction(extraction)
        except Exception as exc:report['violations'].append(f"{doc['id']}: {exc}")
        report['source_snapshots_validated']+=1
        for card in c.execute('SELECT * FROM section_profiles WHERE version_id=?',(doc['version_id'],)).fetchall():
            ids=json.loads(card['source_chunk_ids_json'])
            if not ids:report['violations'].append(f"card {card['id']}: missing source chunks")
            for chunk_id in ids:
                chunk=c.execute('SELECT version_id,section_id FROM chunks WHERE id=?',(chunk_id,)).fetchone()
                if not chunk or chunk['version_id']!=doc['version_id'] or chunk['section_id']!=card['section_id']:
                    report['violations'].append(f"card {card['id']}: wrong chunk {chunk_id}")
            report['section_cards_validated']+=1
        for fact in c.execute('SELECT * FROM extracted_facts WHERE version_id=?',(doc['version_id'],)).fetchall():
            if extraction.full_text[fact['char_start']:fact['char_end']]!=fact['evidence_quote']:
                report['violations'].append(f"fact {fact['id']}: quote mismatch")
            report['facts_validated']+=1
    report['technical_gate_passed']=(report['integrity']=='ok' and not report['foreign_key_errors'] and not report['violations']
        and not report['historical_chunks_missing_or_changed'] and not report['historical_cells_missing_or_changed'])
    report['human_business_acceptance']='deferred_by_user_to_final_validation'
    c.close();return report


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--database',required=True);p.add_argument('--backup',required=True);p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();r=audit(a.database,a.backup);a.output.write_text(json.dumps(r,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in r.items() if k!='exceptions'},ensure_ascii=True))
    sys.exit(0 if r['technical_gate_passed'] else 1)
