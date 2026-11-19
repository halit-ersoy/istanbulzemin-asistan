"""Prepare a bounded fixture and real-source excerpt in a separate catalog."""
import sys
import json
import sqlite3
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from models.engine_model import EngineModel
from models.schemas import SecurityPolicy


def main():
    root = Path('work/phase3/pilot-source').resolve()
    root.mkdir(parents=True, exist_ok=True)
    (root/'kontrollu-sozlesme.md').write_text(
        '# İş kapsamı\nİstanbul Zemin Pilot projesinde temel imalatı yapılacaktır. '
        'Sözleşme bedeli 12500 TL, iş süresi 45 gündür.\n\n'
        '# Ödeme koşulları\nİş tamamlanıp kabul tutanağı imzalandıktan sonra ödeme yapılır. '
        'Gecikme cezası bu belgede belirtilmemiştir.\n', encoding='utf-8')
    c = sqlite3.connect('istanbulzemin_archive.db')
    c.row_factory = sqlite3.Row
    row = c.execute('''SELECT s.*, d.file_name FROM sections s
        JOIN document_versions v ON v.id=s.version_id JOIN documents d ON d.id=s.doc_id
        WHERE s.doc_id=6 AND v.is_active=1 AND length(s.content) BETWEEN 300 AND 1000
        ORDER BY s.id LIMIT 1''').fetchone()
    if row:
        (root/'gercek-kaynak-ornek.md').write_text('# Gerçek belge bölüm örneği\n'+row['content'], encoding='utf-8')
        Path('work/phase3/pilot-source-provenance.json').write_text(json.dumps({
            'source_document_id': 6, 'source_version_id': row['version_id'],
            'source_section_db_id': row['id'], 'file_name': row['file_name'],
        }, ensure_ascii=False, indent=2), encoding='utf-8')
    c.close()
    e = EngineModel(SecurityPolicy(allowed_roots=[root]), Path('work/phase3/pilot.db'))
    e.scan_and_index([root])
    print(e.catalog.get_job_counts())
    e.close()


if __name__ == '__main__':
    main()
