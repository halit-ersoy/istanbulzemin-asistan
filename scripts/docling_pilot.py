"""Compare native PDF extraction and optional local Docling on explicit files."""
import sys,json,time,argparse
from pathlib import Path
from dataclasses import asdict
from typing import Any
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from services.document_structure_service import DocumentStructureService
from services.docling_adapter import DoclingAdapter


def main():
    p=argparse.ArgumentParser();p.add_argument('--python',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('files',nargs='+',type=Path);a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    adapter=DoclingAdapter(a.python,timeout_sec=300);results=[]
    for i,path in enumerate(a.files,1):
        row: dict[str, Any]={'file':str(path.resolve()),'human_validated':False}
        for backend in ['native','docling']:
            started=time.perf_counter()
            r=DocumentStructureService(pdf_backend=backend,docling_adapter=adapter).extract_structured(path)
            row[backend]={'strategy':r.extraction_strategy,'status':r.health_status.value,
                'characters':len(r.full_text),'sections':len(r.sections),'tables':len(r.tables),
                'chunks':len(r.chunks),'seconds':round(time.perf_counter()-started,3),
                'warnings':r.quality_warnings,
                'layout_provenance_present':bool(r.layout_provenance),
                'section_offsets_valid':all(r.full_text[s.char_start:s.char_end]==s.content for s in r.sections)}
            (a.output/f'{i}-{backend}.json').write_text(json.dumps(asdict(r),ensure_ascii=False,indent=2),encoding='utf-8')
        results.append(row)
        (a.output/'comparison.json').write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf-8')
        print(f'Completed {i}/{len(a.files)}',flush=True)


if __name__=='__main__': main()
