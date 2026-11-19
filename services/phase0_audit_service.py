"""Local phase-zero evidence collection; separates drafts from accepted QA."""
from collections import Counter
from pathlib import Path
import os


def inventory(roots):
    extensions, sizes, errors, empty = Counter(), Counter(), [], []
    total = 0
    for root in roots:
        for folder, _, files in os.walk(root, onerror=lambda e: errors.append(str(e))):
            for name in files:
                path=Path(folder)/name
                try:
                    size=path.stat().st_size
                    extensions[path.suffix.lower() or '(none)']+=1
                    sizes[path.suffix.lower() or '(none)']+=size
                    total+=size
                    if not size: empty.append(str(path))
                except OSError as exc: errors.append(str(exc))
    return {'roots':[str(p) for p in roots], 'total_files':sum(extensions.values()),
            'total_size_bytes':total,'by_extension':dict(extensions),'size_by_extension':dict(sizes),
            'empty_files':empty,'access_errors':errors,
            'health_scope':'Metadata only; parsing health is reported separately for the catalog/pilot.'}


def draft_source_questions(connection, limit=120):
    """Source-backed candidate questions. Never label generated candidates as human QA."""
    rows=connection.execute('''SELECT s.*,d.file_path,d.file_name,v.sha256 FROM sections s
        JOIN documents d ON d.id=s.doc_id JOIN document_versions v ON v.id=s.version_id
        WHERE v.is_active=1 AND length(s.content)>80 ORDER BY s.doc_id,s.id''').fetchall()
    by_doc={}
    for row in rows: by_doc.setdefault(row['doc_id'],[]).append(row)
    chosen=[]
    for round_index in range(4):
        for candidates in by_doc.values():
            if round_index<len(candidates): chosen.append(candidates[round_index])
            if len(chosen)>=limit: break
        if len(chosen)>=limit: break
    return [{'question_id':f'REAL-DRAFT-{i:03d}',
             'question':f"{r['file_name']} belgesinin «{r['title']}» bölümünde hangi bilgiler yer alıyor?",
             'category':'source_location_draft','expected_file_path':r['file_path'],
             'expected_doc_id':r['doc_id'],'expected_version_id':r['version_id'],
             'expected_sha256':r['sha256'],'expected_section_id':r['section_id'],
             'evidence_excerpt':r['content'][:600],
             'review_status':'needs_human_review',
             'answer_faithfulness':None,
             'limitation':'Source-derived question with filename hint; diagnostic, not independent user QA.'}
            for i,r in enumerate(chosen,1)]
