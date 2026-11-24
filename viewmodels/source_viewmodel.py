"""Version-aware source access; cached evidence obeys current root permissions."""
import json
from pathlib import Path
from dataclasses import asdict


class SourceViewModel:
    def __init__(self, engine):
        self.engine = engine
        self.catalog = engine.catalog

    def _document(self, doc_id):
        doc = self.catalog.get_document_by_id(doc_id)
        if doc is None:
            raise LookupError('Belge bulunamadı')
        if not self.engine.security_policy.is_path_allowed(Path(doc['file_path'])):
            raise PermissionError('Kaynak izin verilen arşiv köklerinin dışında')
        return doc

    def versions(self, doc_id):
        self._document(doc_id)
        return self.catalog.get_document_versions(doc_id)

    def source(self, doc_id, version_id):
        doc = self._document(doc_id)
        version = next((v for v in self.catalog.get_document_versions(doc_id) if v['id'] == version_id), None)
        if version is None:
            raise LookupError('Belge sürümü bulunamadı')
        saved = self.catalog.get_extraction(version_id)
        if saved is not None:
            return {'document_id': doc_id, 'file_path': doc['file_path'], 'version': version,
                    'source_available': True,
                    'source_kind': 'immutable_extracted_text',
                    'original_binary_archived': False,
                    'pipeline_version': saved['pipeline_version'],
                    'extraction': json.loads(saved['extraction_json']),
                    'notice': None}
        canonical = self.catalog.get_document_canonical_text(doc_id, version_id=version_id)
        if canonical and canonical.get('full_text'):
            reconstructed = {
                'full_text': canonical['full_text'],
                'sections': canonical.get('sections') or [],
                'status_detail': 'Kayıtlı sürüm parçalarından derlendi',
                'quality_warnings': [],
            }
            return {'document_id': doc_id, 'file_path': doc['file_path'], 'version': version,
                    'source_available': True,
                    'source_kind': 'reconstructed_from_chunks',
                    'original_binary_archived': False,
                    'pipeline_version': None,
                    'extraction': reconstructed,
                    'notice': 'Eski sürüm: tam anlık görüntü yok, kayıtlı parçalardan derlendi.'}
        return {'document_id': doc_id, 'file_path': doc['file_path'], 'version': version,
                'source_available': False,
                'source_kind': 'immutable_extracted_text',
                'original_binary_archived': False,
                'pipeline_version': None,
                'extraction': None,
                'notice': 'Eski kayıt: tam çıkarım anlık görüntüsü yok; yeniden tarama gerekiyor.'}

    def trace(self, level, item_id, source_kind=None):
        trace = self.engine.profile_service.trace(level, item_id, source_kind=source_kind)
        if trace is None:
            raise LookupError('Kaynak izi bulunamadı')
        self._document(trace.doc_id)
        version = next(v for v in self.catalog.get_document_versions(trace.doc_id)
                       if v['version_number'] == trace.version_number)
        return {'trace': asdict(trace), 'version_id': version['id'],
                'source_url': f"/api/archive/documents/{trace.doc_id}/versions/{version['id']}/source",
                'is_active': bool(version['is_active']),
                'page_zero_means': 'unknown_or_not_paginated'}

    def hierarchy(self, doc_id, version_id):
        self._document(doc_id)
        if not any(v['id']==version_id for v in self.catalog.get_document_versions(doc_id)):
            raise LookupError('Belge sürümü bulunamadı')
        return self.catalog.get_version_hierarchy(doc_id,version_id)

    def current_original(self, doc_id, version_id):
        doc=self._document(doc_id)
        version=next((v for v in self.catalog.get_document_versions(doc_id) if v['id']==version_id),None)
        if version is None:raise LookupError('Belge sürümü bulunamadı')
        path=Path(doc['file_path'])
        if not path.is_file():raise LookupError('Orijinal dosya artık erişilebilir değil; çıkarım kaydı korunuyor.')
        current_hash=self.engine.filesystem.compute_sha256(path)
        if not current_hash or current_hash!=version['sha256']:
            raise ValueError('Orijinal dosya bu sürümle eşleşmiyor; kayıtlı kaynak metnini kullanın.')
        return path
