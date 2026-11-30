"""Reproducible retrieval evaluation, independent of later human acceptance."""
from datetime import datetime,timezone
from pathlib import Path
from statistics import mean
import time


class EvaluationSuiteService:
    def __init__(self,engine):self.engine=engine

    def run(self,dataset,top_k=10):
        questions=dataset.get('questions')
        if not isinstance(questions,list) or not 1<=len(questions)<=200:
            raise ValueError('Değerlendirme 1–200 soru içermeli.')
        ids=set()
        for q in questions:
            if not isinstance(q,dict) or not isinstance(q.get('question'),str) or not q['question'].strip():
                raise ValueError('Her kayıtta soru metni bulunmalı.')
            key=q.get('question_id')
            if not isinstance(key,str) or not key or key in ids:raise ValueError('Soru kimlikleri boş olamaz ve benzersiz olmalı.')
            ids.add(key)
            if not isinstance(q.get('should_abstain',False),bool):raise ValueError('should_abstain boolean olmalı.')
            if not q.get('should_abstain') and not q.get('expected_file_path') and not q.get('expected_file_paths'):
                raise ValueError('Cevaplanabilir soruda beklenen tam dosya yolu gerekli.')
            paths=q.get('expected_file_paths') or ([q['expected_file_path']] if q.get('expected_file_path') else [])
            if not isinstance(paths,list) or not all(isinstance(p,str) for p in paths):raise ValueError('Kaynak yolları liste olmalı.')
            for path in paths:
                if not self.engine.security_policy.is_path_allowed(Path(path)):raise PermissionError('Değerlendirme kaynağı izin verilen arşiv dışında.')
        results=[]
        for q in questions:
            started=time.perf_counter();hits=self.engine.search_hybrid_rrf(q['question'],top_k=top_k)
            hits=[h for h in hits if h.score>=.16]
            expected=q.get('expected_file_paths') or ([q['expected_file_path']] if q.get('expected_file_path') else [])
            expected={str(Path(p).resolve()).casefold() for p in expected}
            found=[str(Path(h.file_path).resolve()).casefold() for h in hits]
            results.append({'question_id':q['question_id'],
                'hit_at_1':bool(expected & set(found[:1])), 'hit_at_5':bool(expected & set(found[:5])),
                'hit_at_10':bool(expected & set(found[:10])),
                'abstention_correct':not hits if q.get('should_abstain') else None,
                'latency_ms':round((time.perf_counter()-started)*1000,3),
                'returned_sources':[{'doc_id':h.doc_id,'file_path':h.file_path,'chunk_id':h.chunk_id} for h in hits]})
        retrieval=[r for r in results if r['abstention_correct'] is None]
        missing=[r for r in results if r['abstention_correct'] is not None]
        latencies:list[float]=sorted(float(r['latency_ms']) for r in results)
        return {'evaluated_at':datetime.now(timezone.utc).isoformat(),'dataset_name':dataset.get('name','unnamed'),
            'dataset_status':dataset.get('status','draft'),'scope':'retrieval_only',
            'question_count':len(results),'release_accepted':False,
            'human_acceptance':'deferred_to_final_validation', 'answer_accuracy':None,'faithfulness':None,
            'hit_at_1':mean(r['hit_at_1'] for r in retrieval) if retrieval else None,
            'hit_at_5':mean(r['hit_at_5'] for r in retrieval) if retrieval else None,
            'hit_at_10':mean(r['hit_at_10'] for r in retrieval) if retrieval else None,
            'abstention_accuracy':mean(r['abstention_correct'] for r in missing) if missing else None,
            'mean_latency_ms':mean(latencies),'p95_latency_ms':latencies[min(len(latencies)-1,int(len(latencies)*.95))],
            'results':results}
