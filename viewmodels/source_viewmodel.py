"""Version-aware source access; cached evidence obeys current root permissions."""
import json
import re
from itertools import islice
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

    def location(self, doc_id, version_id, *, page=None, sheet=None, cell=None, row=None):
        self._document(doc_id)
        if not any(v['id'] == version_id for v in self.catalog.get_document_versions(doc_id)):
            raise LookupError('Belge sürümü bulunamadı')
        if sheet and (cell or row is not None):
            addresses = []
            limited = False
            if cell:
                from openpyxl.utils.cell import get_column_letter, range_boundaries

                cell = cell.replace('$', '').upper()
                if re.fullmatch(r'[A-Z]{1,3}[1-9]\d{0,6}(?::[A-Z]{1,3}[1-9]\d{0,6})?', cell):
                    left, top, right, bottom = range_boundaries(cell)
                    if 1 <= left <= right <= 16384 and 1 <= top <= bottom <= 1048576:
                        coordinates = (f'{get_column_letter(col)}{r}'
                                       for r in range(top, bottom + 1) for col in range(left, right + 1))
                        addresses = list(islice(coordinates, 250))
                        limited = (right - left + 1) * (bottom - top + 1) > len(addresses)
                elif re.fullmatch(r'R[1-9]\d{0,6}C[1-9]\d{0,4}', cell):
                    addresses = [cell]
                if not addresses:
                    raise LookupError('Atıftaki hücre adresi çözülemedi.')
            rows = self.catalog.get_cells_for_claim_verification(
                doc_id, version_id, sheet_name=sheet, cell_addresses=addresses,
                raw_row_index=row if not addresses else None, strict_version=True,
            )
            matches = set(addresses)
            if matches:
                rows = [r for r in rows if str(r['cell_address']).upper() in matches]
            if rows:
                return {'kind': 'cells', 'sheet': sheet, 'cell': cell, 'row': row,
                        'cells': [{'address': r['cell_address'], 'header': r['column_header'],
                                   'value': r['cached_value'] if r['cached_value'] is not None else r['raw_value']}
                                  for r in rows[:250]],
                        'limited': limited or len(rows) > 250}
            raise LookupError('Atıftaki hücre bu sürümün kayıtlı verilerinde bulunamadı.')
        if page:
            text = self.catalog.get_cited_page_text(doc_id, version_id, page)
            if text:
                return {'kind': 'page', 'page': page, 'text': text}
            raise LookupError('Atıftaki sayfanın metni bu sürümde bulunamadı.')
        raise LookupError('Atıf için sayfa veya hücre konumu verilmedi.')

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
