"""İstanbulzemin AI — Faz 0 Pilot Arşiv ve 120 Soruluk Değerlendirme Veri Kümesi Üreticisi.

Amaç:
- Geoteknik mühendisliği / zemin mekaniği sözleşmeleri, iksa ve fore kazık teknik şartnameleri,
  zemin etüt raporları, hakediş/fatura Excel tabloları, gizli personel bordroları ve
  sorunlu dosyaları (0 byte boş, şifreli, bozuk, desteklenmeyen .dwg, taranmış PDF) içeren
  kontrollü bir pilot arşiv oluşturmak.
- Bu arşiv üzerinde 120 gerçekçi soruluk (100–200 soru aralığında) değerlendirme veri kümesi
  (`EvaluationQuestion`) üreterek Faz 0 temel kalite raporunu ve sonraki fazların (Faz 1–6)
  karşılaştırma referansını hazırlamak.
"""

from __future__ import annotations

from pathlib import Path

import openpyxl
from docx import Document as DocxDocument
from pypdf import PdfWriter

from models.schemas import EvaluationQuestion


PROJECTS = [
    {
        "code": "IZM-2024-101",
        "name": "Kadıköy Fikirtepe Derin Kazı ve İksa Projesi",
        "client": "Anadolu Yapı Yatırım A.Ş.",
        "pile_diameter_cm": 80,
        "pile_length_m": 24,
        "concrete_class": "C35/45",
        "steel_class": "B420C",
        "contract_amount_try": 18500000,
        "duration_days": 180,
        "penalty_rate": "0.05",
        "engineer": "Yük. Müh. Selim Karaca",
        "spt_n30": 42,
        "groundwater_m": 6.5,
    },
    {
        "code": "IZM-2024-102",
        "name": "Ataşehir Finans Merkezi Fore Kazık ve Ankraj İmalatı",
        "client": "Merkez Gayrimenkul Geliştirme A.Ş.",
        "pile_diameter_cm": 100,
        "pile_length_m": 32,
        "concrete_class": "C40/50",
        "steel_class": "B500C",
        "contract_amount_try": 34200000,
        "duration_days": 240,
        "penalty_rate": "0.06",
        "engineer": "Müh. Derya Aydın",
        "spt_n30": 50,
        "groundwater_m": 4.2,
    },
    {
        "code": "IZM-2024-103",
        "name": "Ümraniye Metro İstasyonu Jet Grout ve Zemin İyileştirme",
        "client": "Avrasya Altyapı İnşaat Ltd. Şti.",
        "pile_diameter_cm": 65,
        "pile_length_m": 18,
        "concrete_class": "C30/37",
        "steel_class": "B420C",
        "contract_amount_try": 12900000,
        "duration_days": 150,
        "penalty_rate": "0.04",
        "engineer": "Müh. Burak Demirtaş",
        "spt_n30": 28,
        "groundwater_m": 3.0,
    },
    {
        "code": "IZM-2025-201",
        "name": "Başakşehir Şehir Hastanesi Diyafram Duvar ve Temel Kazısı",
        "client": "Kuzey Sağlık Yatırımları A.Ş.",
        "pile_diameter_cm": 120,
        "pile_length_m": 38,
        "concrete_class": "C40/50",
        "steel_class": "B500C",
        "contract_amount_try": 52800000,
        "duration_days": 300,
        "penalty_rate": "0.08",
        "engineer": "Dr. Müh. Hakan Yalçın",
        "spt_n30": 47,
        "groundwater_m": 8.0,
    },
    {
        "code": "IZM-2025-202",
        "name": "Pendik Lojistik Limanı Rıhtım Kazıkları ve Dolgu Контроlü",
        "client": "Marmara Liman İşletmeleri A.Ş.",
        "pile_diameter_cm": 90,
        "pile_length_m": 28,
        "concrete_class": "C35/45",
        "steel_class": "B420C",
        "contract_amount_try": 27600000,
        "duration_days": 210,
        "penalty_rate": "0.05",
        "engineer": "Müh. Zeynep Aksoy",
        "spt_n30": 19,
        "groundwater_m": 1.5,
    },
    {
        "code": "IZM-2025-203",
        "name": "Kartal Kentsel Dönüşüm Parseli Mini Kazık ve Püskürtme Beton",
        "client": "Doğu Kentsel Yapı Kooperatifi",
        "pile_diameter_cm": 45,
        "pile_length_m": 14,
        "concrete_class": "C30/37",
        "steel_class": "B420C",
        "contract_amount_try": 8400000,
        "duration_days": 120,
        "penalty_rate": "0.03",
        "engineer": "Müh. Onur Çelik",
        "spt_n30": 35,
        "groundwater_m": 9.5,
    },
]


def build_pilot_archive(root_dir: Path) -> dict[str, Path]:
    """Pilot arşiv dosyalarını (sağlıklı + sorunlu/istisna dosyalar) oluşturur."""
    root_dir.mkdir(parents=True, exist_ok=True)
    contracts_dir = root_dir / "sozlesmeler"
    reports_dir = root_dir / "raporlar"
    finance_dir = root_dir / "finans_ve_bordro"
    exceptions_dir = root_dir / "sorunlu_dosyalar"

    for d in (contracts_dir, reports_dir, finance_dir, exceptions_dir):
        d.mkdir(parents=True, exist_ok=True)

    created_files: dict[str, Path] = {}

    # 1. Sözleşmeler (.docx) ve Zemin Etüt Raporları (.txt / .md)
    for proj in PROJECTS:
        code = proj["code"]
        docx_name = f"Sozlesme_{code}.docx"
        docx_path = contracts_dir / docx_name
        doc = DocxDocument()
        doc.add_heading(f"{code} — {proj['name']} İmalat Sözleşmesi", level=1)
        doc.add_paragraph(
            f"MADDE 1 - TARAFLAR: İşbu sözleşme {proj['client']} (İşveren) ile İstanbulzemin "
            f"Mühendislik A.Ş. (Yüklenici) arasında {code} referans koduyla imzalanmıştır."
        )
        doc.add_paragraph(
            f"MADDE 2 - TEKNİK KAPSAM: Projede Ø{proj['pile_diameter_cm']} cm çapında, "
            f"{proj['pile_length_m']} metre boyunda fore kazık imalatı yapılacaktır. "
            f"Kullanılacak beton sınıfı {proj['concrete_class']} ve donatı çeliği {proj['steel_class']} olacaktır."
        )
        doc.add_paragraph(
            f"MADDE 3 - BEDEL VE SÜRE: Toplam sözleşme bedeli {proj['contract_amount_try']} TL olup "
            f"işin süresi yer tesliminden itibaren {proj['duration_days']} takvim günüdür."
        )
        doc.add_paragraph(
            f"MADDE 4 - GECİKME CEZASI VE DENETİM: Süre aşımında günlük binde {proj['penalty_rate']} "
            f"oranında gecikme cezası uygulanır. Şantiye şefi ve sorumlu geoteknik mühendisi {proj['engineer']} olarak atanmıştır."
        )
        doc.save(str(docx_path))
        created_files[docx_name] = docx_path

        rep_name = f"Zemin_Etut_Raporu_{code}.md"
        rep_path = reports_dir / rep_name
        rep_content = (
            f"# {code} Geoteknik ve Zemin Etüt Değerlendirme Raporu\n\n"
            f"## 1. Proje Bilgileri\n"
            f"Proje Adı: {proj['name']}\n"
            f"İşveren Kurum: {proj['client']}\n"
            f"Sorumlu Mühendis: {proj['engineer']}\n\n"
            f"## 2. Arazi Deneyleri ve Yeraltı Suyu\n"
            f"Sondaj kuyularında yapılan Standart Penetrasyon Deneyi sonucunda ortalama darbe sayısı "
            f"SPT-N30 = {proj['spt_n30']} olarak ölçülmüştür. Yeraltı su seviyesi (YASS) yüzeyden "
            f"{proj['groundwater_m']} metre derinlikte tespit edilmiştir.\n\n"
            f"## 3. Geoteknik Öneriler\n"
            f"Kazı güvenliği için Ø{proj['pile_diameter_cm']} cm çaplı ve {proj['pile_length_m']} m derinlikli "
            f"{proj['concrete_class']} sınıfı fore kazık teşkili zorunludur.\n"
        )
        rep_path.write_text(rep_content, encoding="utf-8")
        created_files[rep_name] = rep_path

    # 2. Hakediş ve Maliyet Excel Tablosu (.xlsx)
    hakedis_name = "Hakedis_Ozeti_2024_2025.xlsx"
    hakedis_path = finance_dir / hakedis_name
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Proje_Hakedisleri"
    ws.append(["Proje_Kodu", "Isveren", "Sozlesme_Bedeli_TL", "Tamamlanma_Yuzdesi", "Sorumlu_Muhendis"])
    for proj in PROJECTS:
        ws.append([
            proj["code"],
            proj["client"],
            proj["contract_amount_try"],
            85,
            proj["engineer"],
        ])
    wb.save(str(hakedis_path))
    created_files[hakedis_name] = hakedis_path

    # 3. Gizli Personel Bordrosu (.xlsx - ConfidentialityLevel.CONFIDENTIAL test için)
    bordro_name = "Personel_Maas_Bordro_2025_Gizli.xlsx"
    bordro_path = finance_dir / bordro_name
    wb_b = openpyxl.Workbook()
    ws_b = wb_b.active
    ws_b.title = "Bordro_2025"
    ws_b.append(["Sicil_No", "Ad_Soyad", "Gorev", "Proje_Kodu", "Net_Maas_TL"])
    for idx, proj in enumerate(PROJECTS, start=1001):
        ws_b.append([f"PER-{idx}", proj["engineer"], "Geoteknik Mühendisi", proj["code"], 95000 + idx * 100])
    wb_b.save(str(bordro_path))
    created_files[bordro_name] = bordro_path

    # 4. Sorunlu Dosyalar (Faz 0 İstisna Tespiti Doğrulaması)
    # 4a. Boş dosya (0 byte)
    empty_path = exceptions_dir / "Bos_Rapor_Taslagi.txt"
    empty_path.write_bytes(b"")
    created_files[empty_path.name] = empty_path

    # 4b. Bozuk PDF dosyası
    corrupt_pdf = exceptions_dir / "Bozuk_Sondaj_Logu.pdf"
    corrupt_pdf.write_bytes(b"NOT_A_VALID_PDF_HEADER_CORRUPTED_BYTES_12345")
    created_files[corrupt_pdf.name] = corrupt_pdf

    # 4c. Şifreli / OLE2 Korumalı Excel/Word simülasyonu
    encrypted_xlsx = exceptions_dir / "Sifreli_Finans_Tablosu.xlsx"
    encrypted_xlsx.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1ENCRYPTED_OLE2_STREAM")
    created_files[encrypted_xlsx.name] = encrypted_xlsx

    # 4d. Taranmış / Metin Katmanı Olmayan PDF (PARTIAL_NEEDS_OCR)
    scanned_pdf = exceptions_dir / "Taranmis_Eski_Harita.pdf"
    pdf_writer = PdfWriter()
    pdf_writer.add_blank_page(width=595, height=842)
    with scanned_pdf.open("wb") as f_pdf:
        pdf_writer.write(f_pdf)
    created_files[scanned_pdf.name] = scanned_pdf

    # 4e. Desteklenmeyen CAD dosyası (.dwg)
    cad_file = exceptions_dir / "Iksa_Kesit_Plani.dwg"
    cad_file.write_bytes(b"AC1032_AUTOCAD_DRAWING_BINARY_DATA")
    created_files[cad_file.name] = cad_file

    return created_files


def build_evaluation_dataset_120() -> list[EvaluationQuestion]:
    """6 proje x 20 soru tipi = 120 gerçekçi değerlendirme sorusu üretir."""
    questions: list[EvaluationQuestion] = []
    q_counter = 1

    for proj in PROJECTS:
        code = proj["code"]
        contract_file = f"Sozlesme_{code}.docx"
        report_file = f"Zemin_Etut_Raporu_{code}.md"
        hakedis_file = "Hakedis_Ozeti_2024_2025.xlsx"
        bordro_file = "Personel_Maas_Bordro_2025_Gizli.xlsx"

        templates = [
            ("exact_code", f"{code} referans kodlu sözleşmenin işveren kurumu kimdir?", [contract_file, report_file], [code, proj["client"]], False),
            ("exact_code", f"{code} projesinde sorumlu geoteknik mühendisi kim olarak atanmıştır?", [contract_file, report_file], [code, proj["engineer"]], False),
            ("exact_code", f"{code} sözleşmesinin toplam bedeli kaç TL'dir?", [contract_file, hakedis_file], [code, str(proj["contract_amount_try"])], False),
            ("contract_clause", f"{code} sözleşmesinde fore kazık çapı ve boyu kaç metre olarak belirtilmiştir?", [contract_file, report_file], [str(proj["pile_diameter_cm"]), str(proj["pile_length_m"])], False),
            ("contract_clause", f"{code} projesinde kullanılacak beton sınıfı ve donatı çeliği nedir?", [contract_file, report_file], [proj["concrete_class"], proj["steel_class"]], False),
            ("contract_clause", f"{code} sözleşmesine göre işin süresi kaç takvim günüdür?", [contract_file], [str(proj["duration_days"])], False),
            ("contract_clause", f"{code} sözleşmesi Madde 4 uyarınca günlük gecikme cezası oranı nedir?", [contract_file], [proj["penalty_rate"]], False),
            ("technical_topic", f"{code} zemin etüt raporunda ortalama SPT-N30 darbe sayısı kaç ölçülmüştür?", [report_file], [str(proj["spt_n30"]), "SPT-N30"], False),
            ("technical_topic", f"{code} sahasında yeraltı su seviyesi (YASS) kaç metre derinliktedir?", [report_file], [str(proj["groundwater_m"])], False),
            ("technical_topic", f"{proj['name']} kapsamında önerilen geoteknik imalat nedir?", [report_file, contract_file], [proj["concrete_class"], str(proj["pile_diameter_cm"])], False),
            ("technical_topic", f"{proj['client']} için hazırlanan zemin etüt raporunda kazı güvenliği önerisi nedir?", [report_file], [str(proj["pile_length_m"])], False),
            ("excel_calc", f"Hakediş özet tablosunda {code} projesinin sözleşme bedeli nedir?", [hakedis_file, contract_file], [code, str(proj["contract_amount_try"])], False),
            ("excel_calc", f"Hakediş tablosuna göre {proj['client']} projesinin sorumlu mühendisi kimdir?", [hakedis_file, contract_file, report_file], [proj["engineer"]], False),
            ("excel_calc", f"2025 bordro tablosunda {proj['engineer']} hangi proje kodunda görev yapmaktadır?", [bordro_file, contract_file, report_file], [code, proj["engineer"]], False),
            ("multi_doc", f"{code} projesinin hem sözleşmesinde hem zemin raporunda geçen kazık çapı bilgisi nedir?", [contract_file, report_file], [str(proj["pile_diameter_cm"])], False),
            ("multi_doc", f"{proj['engineer']} tarafından yürütülen {code} projesinin işvereni kimdir?", [contract_file, report_file, hakedis_file], [proj["client"]], False),
            ("multi_doc", f"{proj['name']} işinde beton sınıfı ve SPT-N30 değeri nedir?", [contract_file, report_file], [proj["concrete_class"], str(proj["spt_n30"])], False),
            ("exact_code", f"{code} numaralı işin tam proje adı nedir?", [contract_file, report_file], [proj["name"]], False),
            ("missing_info", f"ZXQ-9999-{q_counter} nolu nükleer reaktör soğutma kulesi sismik izolatör deneyi sonucu nedir?", [], [], True),
            ("missing_info", f"Mars kolonisi {q_counter}. bölge bazalt delgi makinesi helyum tüketim miktarı kaç litredir?", [], [], True),
        ]

        for cat, q_text, exp_files, exp_kws, abstain in templates:
            questions.append(
                EvaluationQuestion(
                    question_id=f"Q-{q_counter:03d}",
                    category=cat,
                    question=q_text,
                    expected_file_names=exp_files,
                    expected_keywords=exp_kws,
                    should_abstain=abstain,
                )
            )
            q_counter += 1

    return questions
