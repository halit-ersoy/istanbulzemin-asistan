"""İş Paketi 0 — İzole Sentetik Kabul Testi Fikstür Üreticisi.

Ana arşive, `istanbulzemin_archive.db`, `work/iz-test.db` veya gerçek Masaüstüne dokunmadan
geçici `tmp_path` üzerinde sonraki iş paketlerinin (B01–B08) ihtiyaç duyacağı sentetik belgeleri üretir.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pymupdf


def build_stage0_synthetic_suite(base_dir: Path) -> dict[str, Path]:
    """Geçici dizinde sentetik kısa PDF, metin, uzun sözleşme, formüllü Excel ve hata veren Python senaryosu oluşturur."""
    archive_dir = base_dir / "synthetic_archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    # 1. Kısa tutar belgesi (B01 kaynak dışı tutar kontrolü için: 100 TL mevcut, 999 TL yok)
    short_md = archive_dir / "sozlesme_kisa.md"
    short_md.write_text(
        "# Hizmet Özeti\n"
        "Yüklenici: Örnek Mühendislik Ltd.\n"
        "Birim Bedel: 100 TL.\n"
        "Ek Not: İzin verilmemiştir.\n",
        encoding="utf-8",
    )

    # 2. Kısa PDF belgesi (PyMuPDF ile geçerli PDF)
    short_pdf = archive_dir / "ornek_bilgi_notu.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), "Proje Kodu: IZM-STAGE0-001\nTutar: 100 TL\nDurum: Onaylandi")
    doc.save(str(short_pdf))
    doc.close()

    # 3. Uzun belge (> 18.000 karakter; B05 için 14.000 sınırının ötesinde kritik istisna maddesi içerir)
    filler_block = (
        "Madde 4.2 Genel Teknik Şartname uyarınca saha ölçüm kayıtları günlük olarak tutulur ve "
        "kontrol mühendisinin onayına sunulur. Tüm numune etiketleri proje koduyla eşleştirilir.\n"
    )
    long_prefix = "# Uzun Teknik Sözleşme\n\n" + (filler_block * 95)
    assert len(long_prefix) > 15000
    long_doc = archive_dir / "uzun_sozlesme_b05.md"
    long_doc.write_text(
        long_prefix
        + "\n# Madde 29 — İptal ve İstisna Hükmü\n"
        + "Kritik İstisna: İşveren 15 gün önceden yazılı bildirimle sözleşmeyi cezasız feshedebilir; "
        + "son hakediş kesintisi %0 olarak uygulanır.\n",
        encoding="utf-8",
    )

    # 4. Formüllü çok sayfalı Excel (B02 için: SUM, yüzde, $B$2, B$2, $B2, sayfalar arası başvuru, baştaki sıfırlar)
    formula_xlsx = archive_dir / "formullu_maliyet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Giderler"
    ws.append(["Kalem", "Tutar", "Oran", "Agirlikli", "Sicil_Kodu"])
    ws.append(["Sondaj", 100, 0.25, "=B2*$B$2", "001245"])
    ws.append(["Laboratuvar", 200, "=B3/$B$4", "=$B3*C$2", "009876"])
    ws.append(["Toplam", "=SUM(B2:B3)", "=SUM(C2:C3)", "=SUM(D2:D3)", "-"])

    ws_ref = wb.create_sheet("Ozet")
    ws_ref.append(["Aciklama", "Deger"])
    ws_ref.append(["Genel Toplam", "=Giderler!B4"])
    wb.save(formula_xlsx)
    wb.close()

    # 5. Hata veren / yarım dosya yazan Python senaryosu kodu (B03 doğrulama fikstürü)
    failing_script = base_dir / "failing_partial_pdf_script.py"
    failing_script.write_text(
        "import os\n"
        "from pathlib import Path\n"
        "out = Path(os.environ['IZ_DESKTOP_DIR']) / 'bozuk_yarim.pdf'\n"
        "out.write_bytes(b'%PDF-1.4\\n%yarim-kalmis-icerik')\n"
        "raise RuntimeError('Kasitli uretim hatasi')\n",
        encoding="utf-8",
    )

    return {
        "archive_dir": archive_dir,
        "short_md": short_md,
        "short_pdf": short_pdf,
        "long_doc": long_doc,
        "formula_xlsx": formula_xlsx,
        "failing_script": failing_script,
    }
