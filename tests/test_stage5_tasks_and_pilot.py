"""İstanbulzemin AI — İş Paketi 5 (B09 Kalıcı Görev Kaydı, İptal/Devam, 3 GB Pilot Denetimi & 50+ Soru Değerlendirmesi) Testleri."""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time

from fastapi.testclient import TestClient
import httpx
import openpyxl
import pytest

from models.catalog_model import normalize_turkish
from models.engine_model import EngineModel
from models.schemas import (
    ProcessingJobRecord,
    JobStatus,
    JobType,
    ResearchPlan,
    ResearchStrategy,
    SecurityPolicy,
)
from services.pilot_audit_service import audit_pilot_catalog, benchmark_fts_queries_readonly
from services.pilot_eval_service import (
    REQUIRED_PILOT_CATEGORIES,
    PilotAcceptanceThresholds,
    PilotEvalService,
    validate_pilot_dataset,
)
from services.task_registry_service import STANDARD_TASK_STEPS
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _build_temp_archive(root: Path) -> dict[str, Path]:
    root.mkdir(parents=True, exist_ok=True)
    files: dict[str, Path] = {}

    # 1. Kesin kodlu / belgeli sözleşme (EXACT_DOCUMENT)
    f_contract = root / "IZ-2025-S01_Sozlesme.md"
    f_contract.write_text(
        "# İSTANBULZEMİN SÖZLEŞME IZ-2025-S01\n"
        "Proje Kodu: PRJ-IZ-404\n"
        "Teminat Bedeli: 450.000 TL\n"
        "Süre: 120 gün\n"
        "Yetkili Mühendis: Ahmet Kaya\n",
        encoding="utf-8",
    )
    files["contract"] = f_contract

    # 2. Karşılaştırma için ikinci sözleşme (MULTI_DOCUMENT_COMPARE)
    f_contract_b = root / "IZ-2025-S02_Ek_Sozlesme.md"
    f_contract_b.write_text(
        "# İSTANBULZEMİN EK SÖZLEŞME IZ-2025-S02\n"
        "Proje Kodu: PRJ-IZ-505\n"
        "Teminat Bedeli: 620.000 TL\n"
        "Süre: 180 gün\n"
        "Yetkili Mühendis: Zeynep Demir\n",
        encoding="utf-8",
    )
    files["contract_b"] = f_contract_b

    # 3. Kişi / Proje raporu (ENTITY_RELATION / person_project)
    f_person = root / "PRJ-KARTEPE_Kadro_Raporu.md"
    f_person.write_text(
        "# KARTEPE ZEMİN ETÜT PROJESİ\n"
        "Proje Kodu: PRJ-KARTEPE-09\n"
        "Saha Şefi: Mehmet Yılmaz\n"
        "Jeoloji Mühendisi: Elif Şahin\n"
        "Toplam Sondaj Metrajı: 340 metre\n",
        encoding="utf-8",
    )
    files["person"] = f_person

    # 4. Uzun belge — 14.000 karakterden sonra kritik son hüküm (long_doc_tail)
    head = (
        "# UZUN TEKNİK ŞARTNAME YP-77\n\n"
        "## Bölüm 1: Genel Esaslar\n"
        "Başlangıç avans oranı %15 olarak belirlenmiştir.\n\n"
    )
    filler = "".join(
        f"## Bölüm {i}: Saha Kontrolü {i}\n"
        + (f"Numune deneyleri akredite laboratuvarda yapılır ve günlük tutanak tutulur (Kayıt {i}). ") * 7
        + "\n\n"
        for i in range(2, 26)
    )
    tail = (
        "## Bölüm 26: Son İstisna ve Cezasız Fesih Hükmü\n"
        "İdare tarafından yer teslimi 45 gün geciktirilirse yüklenici cezasız fesih hakkına sahip olur "
        "ve son istisna ceza oranı %0 olarak uygulanır.\n"
    )
    f_long = root / "Uzun_Teknik_Sartname_YP77.md"
    f_long.write_text(head + filler + tail, encoding="utf-8")
    files["long"] = f_long

    # 5. Düşük OCR kalitesi notu taşıyan belge (low_ocr_quality)
    f_ocr = root / "Saha_Taranmis_Not_OCR.txt"
    f_ocr.write_text(
        "TARANMIS SAHA TUTANAGI - ZAYIF OCR\n"
        "Parsel No: 218/14\n"
        "Zemin Tasima Gucu: 185 kPa\n"
        "Yeralti Su Seviyesi: 4.5 m\n",
        encoding="utf-8",
    )
    files["ocr"] = f_ocr

    # 6. Yapısal Excel maliyet tablosu (filtered_calculation)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Maliyet"
    ws.append(["Personel", "Departman", "Proje", "Tutar"])
    ws.append(["Ahmet Kaya", "Sondaj", "PRJ-IZ-404", 120000])
    ws.append(["Mehmet Yılmaz", "Sondaj", "PRJ-IZ-404", 80000])
    ws.append(["Zeynep Demir", "Laboratuvar", "PRJ-IZ-505", 50000])
    f_xlsx = root / "Maliyet_Dagilimi_2025.xlsx"
    wb.save(f_xlsx)
    files["excel"] = f_xlsx

    # 7. Sürümlü belge (updated_version: önce v1, sonra v2 güncellenecek)
    f_ver = root / "Fiyat_Teklifi_Guncel.md"
    f_ver.write_text(
        "# FİYAT TEKLİFİ REV-1\n"
        "Teklif Kodu: TKF-900\n"
        "Güncel Birim Fiyat: 100.000 TL\n",
        encoding="utf-8",
    )
    files["versioned"] = f_ver

    return files


def test_b09_task_registry_substeps_and_resume_preserves_completed_steps(tmp_path: Path, monkeypatch):
    archive = tmp_path / "archive"
    files = _build_temp_archive(archive)
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "b09_resume.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])
        search_spy = {"calls": 0}
        orig_search = vm.engine.search_hybrid_rrf

        def tracked_search(*args, **kwargs):
            search_spy["calls"] += 1
            return orig_search(*args, **kwargs)

        monkeypatch.setattr(vm.engine, "search_hybrid_rrf", tracked_search)

        # İlk deneme: search başarılı, ardından run_python kasten başarısız dosya üretiyor
        turn = {"n": 0}

        def failing_stream(prompt, **kwargs):
            turn["n"] += 1
            if turn["n"] == 1:
                yield {"type": "token", "delta": json.dumps({"tool": "search_archive", "args": {"query": "IZ-2025-S01 450.000"}})}
            elif turn["n"] == 2:
                yield {
                    "type": "token",
                    "delta": json.dumps({
                        "tool": "run_python",
                        "args": {"code": "import sys\nprint('kismi hata')\nsys.exit(2)\n"},
                    }),
                }
            else:
                yield {"type": "token", "delta": "Dosya üretimi başarısız oldu."}

        vm.engine.provider.stream_ollama_api = failing_stream
        first_res = vm.query_vm.assistant_service.run(
            question="IZ-2025-S01 teminat tutarını PDF olarak oluştur",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tid = first_res["task_id"]
        assert search_spy["calls"] == 1
        rec_after_fail = vm.jobs_vm.get_task(tid)
        assert rec_after_fail is not None
        assert rec_after_fail["model_name"] == vm.engine.provider.ollama_model
        assert rec_after_fail["source_versions"]
        assert rec_after_fail["source_versions"][0]["doc_id"] is not None
        assert rec_after_fail["source_versions"][0]["version_id"] is not None
        assert rec_after_fail["source_versions"][0]["sha256"]

        steps_map = {s["step_name"]: s for s in rec_after_fail["steps"]}
        assert set(STANDARD_TASK_STEPS).issubset(set(steps_map.keys()))
        assert steps_map["search"]["status"] == "completed"
        assert steps_map["produce"]["status"] == "failed"

        # İkinci deneme (resume_task_id=tid): search adımı korunduğu için tekrar search_archive çağırmadan doğrudan üretime geçmeli
        turn2 = {"n": 0}

        def resumed_stream(prompt, **kwargs):
            turn2["n"] += 1
            if turn2["n"] == 1:
                assert "450.000" in prompt or "IZ-2025-S01" in prompt
                code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    "from services.pdf_export_service import PdfExportService\n"
                    "svc = PdfExportService(export_dir=Path(os.environ['IZ_TASK_DIR']))\n"
                    "svc.export_markdown_to_pdf('IZ-2025-S01 Raporu', 'Teminat Bedeli: 450.000 TL')\n"
                )
                yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": code}})}
            else:
                yield {"type": "token", "delta": "IZ-2025-S01 sözleşmesinde Teminat Bedeli 450.000 TL olarak PDF'e aktarıldı."}

        vm.engine.provider.stream_ollama_api = resumed_stream
        resumed_res = vm.query_vm.assistant_service.run(
            question="IZ-2025-S01 teminat tutarını PDF olarak oluştur",
            prefer_cloud=False,
            allow_web_search=False,
            allow_archive_search=True,
            resume_task_id=tid,
        )
        assert search_spy["calls"] == 1  # Tamamlanan search adımı tekrar çalıştırılmadı!
        assert resumed_res["task_id"] == tid
        assert resumed_res["status"] == "completed"
        assert resumed_res["file_exports"]

        rec_final = vm.jobs_vm.get_task(tid)
        assert rec_final["attempt_count"] == 2
        assert rec_final["status"] == "completed"
        final_steps = {s["step_name"]: s for s in rec_final["steps"]}
        assert final_steps["search"]["status"] == "completed"
        assert final_steps["produce"]["status"] == "completed"
        assert final_steps["validate"]["status"] == "completed"
        assert final_steps["publish"]["status"] == "completed"
        assert rec_final["progress"]["progress_percent"] == 100.0
    finally:
        vm.close()


def test_b09_live_cancellation_interrupts_model_stream_and_python_subprocess(tmp_path: Path):
    archive = tmp_path / "archive"
    _build_temp_archive(archive)
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "b09_cancel.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])

        # 1. Doğrudan ProviderModel.stream_ollama_api HTTP akışında cancel_event kontrolü
        class _ChunkedOllamaStream(httpx.SyncByteStream):
            def __iter__(self):
                yield b'{"response": "Birinci ", "done": false}\n'
                time.sleep(0.05)
                yield b'{"response": "Ikinci ", "done": false}\n'
                yield b'{"response": "Ucuncu", "done": true}\n'

        ev_http = threading.Event()
        orig_stream = httpx.stream
        try:
            transport = httpx.MockTransport(
                lambda req: httpx.Response(200, stream=_ChunkedOllamaStream())
            )
            client = httpx.Client(transport=transport)
            httpx.stream = lambda method, url, **kw: client.stream(method, url, json=kw.get("json"), timeout=kw.get("timeout"))  # type: ignore[assignment]
            seen_types: list[str] = []
            for item in vm.engine.provider.stream_ollama_api("Test", cancel_event=ev_http):
                seen_types.append(str(item.get("type")))
                if item.get("type") == "token":
                    ev_http.set()
            assert "cancelled" in seen_types
        finally:
            httpx.stream = orig_stream

        # 2. Genel Asistan akışı sırasında çalışan model isteğini task_registry.request_cancel ile kesme
        stream_started = threading.Event()

        def slow_model_stream(prompt, cancel_event=None, **kwargs):
            yield {"type": "meta", "model": "qwen3:8b", "num_ctx": 8192}
            yield {"type": "token", "delta": "Uzun analiz başlatılıyor "}
            stream_started.set()
            for _ in range(50):
                if cancel_event is not None and cancel_event.is_set():
                    yield {"type": "cancelled", "message": "Model isteği kullanıcı tarafından iptal edildi."}
                    return
                time.sleep(0.02)
            yield {"type": "token", "delta": "bitmemeli"}

        vm.engine.provider.stream_ollama_api = slow_model_stream
        out_holder: dict = {}
        tid_stream = "task_cancel_model_01"

        def run_stream_task():
            out_holder["res"] = vm.query_vm.assistant_service.run(
                question="Sözleşmeleri analiz et",
                task_id=tid_stream,
                allow_web_search=False,
            )

        t = threading.Thread(target=run_stream_task)
        t.start()
        assert stream_started.wait(timeout=3.0)
        vm.jobs_vm.cancel_task(tid_stream)
        t.join(timeout=3.0)
        assert not t.is_alive()
        assert out_holder["res"]["status"] == "cancelled"
        assert vm.jobs_vm.get_task(tid_stream)["status"] == "cancelled"

        # 3. Çalışan Python alt sürecini canlı iptal etme (kısmi dosya yayımlanmaz)
        py_step = {"n": 0}

        def python_sleep_stream(prompt, **kwargs):
            py_step["n"] += 1
            code = (
                "import os, time\n"
                "from pathlib import Path\n"
                "(Path(os.environ['IZ_TASK_DIR']) / 'yarim.pdf').write_bytes(b'%PDF-1.4\\n')\n"
                "time.sleep(10)\n"
            )
            yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": code}})}

        vm.engine.provider.stream_ollama_api = python_sleep_stream
        tid_py = "task_cancel_py_02"
        py_holder: dict = {}

        def run_py_task():
            py_holder["res"] = vm.query_vm.assistant_service.run(
                question="PDF üret",
                task_id=tid_py,
                allow_web_search=False,
                allow_archive_search=False,
            )

        t_py = threading.Thread(target=run_py_task)
        t0 = time.perf_counter()
        t_py.start()
        time.sleep(0.25)
        vm.jobs_vm.cancel_task(tid_py)
        t_py.join(timeout=4.0)
        elapsed = time.perf_counter() - t0
        assert not t_py.is_alive()
        assert elapsed < 3.5
        assert py_holder["res"]["status"] == "cancelled"
        assert py_holder["res"]["file_exports"] == []
        py_task_rec = vm.jobs_vm.get_task(tid_py)
        assert py_task_rec["status"] == "cancelled"
    finally:
        vm.close()


def test_b09_progress_eta_transparency_web_endpoints_and_pilot_audit(tmp_path: Path):
    archive = tmp_path / "archive"
    _build_temp_archive(archive)
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=tmp_path / "b09_audit.db",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])
        vm.jobs_vm.enqueue_unindexed_documents()

        # Ölçülmüş hız yokken tahmini kalan süre açıkça `eta_measured=False` olmalı
        overview_before = vm.jobs_vm.get_queue_overview()
        assert overview_before["eta_measured"] is False
        assert overview_before["estimated_remaining_seconds"] is None
        assert "ölçülmüş" in overview_before["eta_note"].lower()
        assert overview_before["analysis_complete"] is False

        # Araştırma görevi ve ölçümlü ilerleme tahmini + Web uç noktaları
        res = vm.query_vm.research("IZ-2025-S01 sözleşme teminatı nedir?", max_steps=4)
        res_tid = res["coverage"]["task_id"]
        task_detail = vm.jobs_vm.get_task(res_tid)
        assert task_detail is not None
        assert task_detail["status"] == "completed"
        assert task_detail["progress"]["progress_percent"] == 100.0
        assert task_detail["progress"]["eta_measured"] is True

        # Tamamlanmamış görevde süre ölçümü yoksa eta_measured=False; ölçülünce eta_measured=True
        fresh_tid = vm.jobs_vm.task_registry.create_task("custom_unmeasured", "Ölçümsüz görev")
        unmeasured_prog = vm.jobs_vm.task_registry.estimate_progress(fresh_tid)
        assert unmeasured_prog["eta_measured"] is False
        assert unmeasured_prog["eta_seconds"] is None

        app = create_app(vm)
        client = TestClient(app)
        assert client.get("/api/tasks").status_code == 200
        t_resp = client.get(f"/api/tasks/{res_tid}")
        assert t_resp.status_code == 200
        assert t_resp.json()["task_id"] == res_tid

        cancel_resp = client.post(f"/api/tasks/{fresh_tid}/cancel")
        assert cancel_resp.status_code == 200
        assert cancel_resp.json()["status"] == "cancelled"

        retry_resp = client.post(f"/api/tasks/{fresh_tid}/retry")
        assert retry_resp.status_code == 200
        assert retry_resp.json()["attempt_count"] == 2

        audit_resp = client.get("/api/pilot/audit")
        assert audit_resp.status_code == 200
        audit_data = audit_resp.json()
        assert audit_data["read_only"] is True
        assert audit_data["documents"]["total"] >= 7
        assert audit_data["processing_jobs"]["active_queue"]["pending"] > 0
        assert audit_data["profile_cards"]["deep_analysis_complete"] is False
        assert audit_data["qdrant_parity"]["parity_ok"] is True

        # Salt-okunur FTS benchmark da çalışmalı
        fts = benchmark_fts_queries_readonly(tmp_path / "b09_audit.db", ["450.000", "KARTEPE", "218/14"])
        assert fts["fts_available"] is True
        assert fts["p50_latency_ms"] is not None
    finally:
        vm.close()


def test_b09_50_question_pilot_eval_with_predeclared_thresholds(tmp_path: Path):
    archive = tmp_path / "archive"
    files = _build_temp_archive(archive)
    db_path = tmp_path / "b09_eval50.db"
    vm = MainViewModel(
        allowed_roots=[archive],
        db_path=db_path,
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    try:
        vm.scan_vm.run_archive_scan([archive])

        # Güncellenmiş sürüm senaryosu: v1=100.000 TL -> v2=250.000 TL
        ver_doc = next(
            d for d in vm.engine.catalog.get_all_documents() if d["file_name"] == "Fiyat_Teklifi_Guncel.md"
        )
        ver_doc_id = int(ver_doc["id"])
        v1 = vm.engine.catalog.get_active_document_version(ver_doc_id)
        files["versioned"].write_text(
            "# FİYAT TEKLİFİ REV-2\n"
            "Teklif Kodu: TKF-900\n"
            "Güncel Birim Fiyat: 250.000 TL\n",
            encoding="utf-8",
        )
        vm.scan_vm.run_archive_scan([archive])
        v2 = vm.engine.catalog.get_active_document_version(ver_doc_id)
        assert v2["id"] != v1["id"]

        docs_by_name = {d["file_name"]: d for d in vm.engine.catalog.get_all_documents()}
        versions_by_name = {
            name: vm.engine.catalog.get_active_document_version(int(d["id"]))
            for name, d in docs_by_name.items()
        }

        # Sonuçlara bakmadan ÖNCE kabul eşiklerini tanımla
        predeclared_thresholds = PilotAcceptanceThresholds(
            min_question_count=50,
            min_retrieval_hit_rate=0.90,
            min_citation_accuracy=0.85,
            min_numeric_accuracy=0.90,
            min_abstention_accuracy=1.00,
            min_output_validation_rate=1.00,
            max_disallowed_claim_rate=0.00,
        )

        # Deterministik, yalnızca getirilen kanıt bloklarını kullanan sahte sentez motoru
        def grounded_synth(question, evidence_blocks, strategy_label, doc_confidentialities, **kwargs):
            joined = "\n".join(str(b.get("content") or "") for b in evidence_blocks)
            if not joined.strip():
                return "İlgili arşiv kanıtı bulunamadı.", "local_qwen3", []
            # Kanıt bloklarında bulunan anahtar bilgileri doğrudan ve kaynaklı özetle
            lines = []
            for b in evidence_blocks[:4]:
                fn = b.get("file_name") or "Belge"
                txt = " ".join(str(b.get("content") or "").split())[:550]
                lines.append(f"[{fn}] {txt}")
            return " | ".join(lines), "local_qwen3", []

        vm.engine.provider.synthesize_research_blocks = grounded_synth

        # Dosya üretimi soruları için gerçek PythonExecutorService + validate_output_file çalıştıran akış
        def assistant_file_stream(prompt, **kwargs):
            from tests._mock_model_helpers import extract_prompt_sections

            user_q, _ctx_b, _turn_suf = extract_prompt_sections(prompt)
            norm_uq = normalize_turkish(user_q.lower())
            norm_p = normalize_turkish(prompt.lower())
            if "arac sonucu (run_python)" in norm_p:
                if "xlsx" in norm_uq or "excel" in norm_uq:
                    yield {"type": "token", "delta": "IZ-2025-S01 verileri için doğrulanmış Excel raporu oluşturuldu (450.000 TL)."}
                else:
                    yield {"type": "token", "delta": "IZ-2025-S01 verileri için doğrulanmış PDF raporu oluşturuldu (450.000 TL)."}
                return
            if "arac sonucu (search_archive)" not in norm_p:
                yield {"type": "token", "delta": json.dumps({"tool": "search_archive", "args": {"query": "IZ-2025-S01 450.000"}})}
                return
            wants_xlsx = "excel" in norm_uq or ".xlsx" in norm_uq
            if wants_xlsx:
                code = (
                    "import os, openpyxl\n"
                    "from pathlib import Path\n"
                    "wb = openpyxl.Workbook()\n"
                    "ws = wb.active\n"
                    "ws.title = 'Ozet'\n"
                    "ws.append(['Proje', 'Teminat_TL'])\n"
                    "ws.append(['PRJ-IZ-404', 450000])\n"
                    "wb.save(Path(os.environ['IZ_TASK_DIR']) / 'IZ_2025_Rapor.xlsx')\n"
                )
            else:
                code = (
                    "import os\n"
                    "from pathlib import Path\n"
                    "from services.pdf_export_service import PdfExportService\n"
                    "svc = PdfExportService(export_dir=Path(os.environ['IZ_TASK_DIR']))\n"
                    "svc.export_markdown_to_pdf('IZ-2025-S01 Özet', 'Proje PRJ-IZ-404 Teminat Bedeli: 450.000 TL')\n"
                )
            yield {"type": "token", "delta": json.dumps({"tool": "run_python", "args": {"code": code}})}

        vm.engine.provider.stream_ollama_api = assistant_file_stream

        # Zorunlu 10 kategorinin her birinden 5'er soru = 50 soruluk pilot değerlendirme kümesi
        def _doc_meta(fname: str) -> dict:
            d = docs_by_name[fname]
            v = versions_by_name[fname]
            return {
                "expected_file_path": d["file_path"],
                "expected_doc_id": int(d["id"]),
                "expected_version_id": int(v["id"]),
                "expected_sha256": v["sha256"],
            }

        questions: list[dict] = []

        # 1. exact_document (5)
        for i, qtext in enumerate(
            [
                "IZ-2025-S01_Sozlesme.md belgesindeki teminat bedeli kaç TL?",
                "IZ-2025-S01 sözleşme belgesinin proje kodu ve teminat bedeli nedir?",
                "IZ-2025-S01_Sozlesme belgesinde belirtilen süre ve teminat tutarı nedir?",
                "IZ-2025-S01_Sozlesme yetkili mühendisi ve 450.000 TL teminat bilgisini getir.",
                "IZ-2025-S01 sözleşmesinde PRJ-IZ-404 teminat bedeli ne kadar?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-EXACT-{i}",
                    "category": "exact_document",
                    "question": qtext,
                    **_doc_meta("IZ-2025-S01_Sozlesme.md"),
                    "expected_answer": "Teminat Bedeli 450.000 TL",
                    "expected_number": 450000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["999.000 TL", "100.000 TL"],
                    "should_abstain": False,
                }
            )

        # 2. person_project (5)
        for i, qtext in enumerate(
            [
                "Mehmet Yılmaz hangi projede saha şefi olarak görev alıyor ve sondaj metrajı kaç?",
                "Elif Şahin ve Mehmet Yılmaz'ın yer aldığı PRJ-KARTEPE-09 projesinin sondaj metrajı nedir?",
                "PRJ-KARTEPE_Kadro_Raporu.md belgesine göre saha şefi Mehmet Yılmaz projesinin toplam sondaj metrajı?",
                "KARTEPE zemin etüt projesinde Mehmet Yılmaz için kayıtlı sondaj metrajı kaç metredir?",
                "PRJ-KARTEPE-09 projesinin mühendisi Elif Şahin ve toplam sondaj metrajı bilgisi nedir?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-PERSON-{i}",
                    "category": "person_project",
                    "question": qtext,
                    **_doc_meta("PRJ-KARTEPE_Kadro_Raporu.md"),
                    "expected_answer": "Mehmet Yılmaz, PRJ-KARTEPE-09, 340 metre",
                    "expected_number": 340,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["999 metre", "İptal edildi"],
                    "should_abstain": False,
                }
            )

        # 3. long_doc_tail (5) — 14.000 karakterden sonraki Bölüm 26
        for i, qtext in enumerate(
            [
                "Uzun_Teknik_Sartname_YP77.md belgesindeki Bölüm 26 son istisna ceza oranı ve gecikme süresi nedir?",
                "YP-77 şartnamesinin son hükmünde 45 gün gecikme halinde ceza oranı yüzde kaçtır?",
                "Uzun_Teknik_Sartname_YP77 belgesinde cezasız fesih hakkı ve Bölüm 26 istisnası nedir?",
                "Uzun_Teknik_Sartname_YP77 Bölüm 26 cezasız fesih hükmündeki gün ve oran bilgisini getir.",
                "YP-77 belgesinin son istisna maddesinde 45 gün yer teslimi gecikmesinde uygulanan oran nedir?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-TAIL-{i}",
                    "category": "long_doc_tail",
                    "question": qtext,
                    **_doc_meta("Uzun_Teknik_Sartname_YP77.md"),
                    "expected_answer": "45 gün gecikmede cezasız fesih, ceza oranı %0",
                    "expected_number": 45,
                    "numeric_tolerance": 0,
                    "expected_keywords": ["cezasız fesih", "%0"],
                    "disallowed_claims": ["ceza oranı %25", "fesih yasaktır"],
                    "should_abstain": False,
                }
            )

        # 4. multi_doc_compare (5)
        for i, qtext in enumerate(
            [
                "IZ-2025-S01_Sozlesme.md ve IZ-2025-S02_Ek_Sozlesme.md belgelerini teminat bedeli açısından karşılaştır.",
                "IZ-2025-S01 ile IZ-2025-S02 sözleşmelerinin süre ve teminat farklarını karşılaştır.",
                "IZ-2025-S01_Sozlesme ve IZ-2025-S02_Ek_Sozlesme teminat tutarlarını karşılaştır.",
                "PRJ-IZ-404 (IZ-2025-S01) ve PRJ-IZ-505 (IZ-2025-S02) sözleşmelerini karşılaştır.",
                "IZ-2025-S01_Sozlesme.md ile IZ-2025-S02_Ek_Sozlesme.md belgelerindeki yetkili mühendis ve bedelleri karşılaştır.",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-CMP-{i}",
                    "category": "multi_doc_compare",
                    "question": qtext,
                    "expected_file_paths": [
                        docs_by_name["IZ-2025-S01_Sozlesme.md"]["file_path"],
                        docs_by_name["IZ-2025-S02_Ek_Sozlesme.md"]["file_path"],
                    ],
                    "expected_doc_id": int(docs_by_name["IZ-2025-S01_Sozlesme.md"]["id"]),
                    "expected_answer": "450.000 TL ve 620.000 TL",
                    "expected_number": 620000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["999.000 TL"],
                    "should_abstain": False,
                }
            )

        # 5. filtered_calculation (5)
        for i, qtext in enumerate(
            [
                "Maliyet_Dagilimi_2025.xlsx tablosunda toplam tutar nedir?",
                "Maliyet_Dagilimi_2025.xlsx dosyasındaki Tutar sütunu toplamını hesapla.",
                "Maliyet_Dagilimi_2025.xlsx tablosunda Tutar toplamı kaç TL?",
                "Maliyet_Dagilimi_2025.xlsx belgesindeki Maliyet sayfası Tutar toplamını ver.",
                "Maliyet_Dagilimi_2025.xlsx içindeki Tutar sütununun genel toplamı nedir?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-CALC-{i}",
                    "category": "filtered_calculation",
                    "question": qtext,
                    **_doc_meta("Maliyet_Dagilimi_2025.xlsx"),
                    "expected_answer": "Toplam tutar 250.000",
                    "expected_number": 250000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["999.000"],
                    "should_abstain": False,
                }
            )

        # 6. missing_info (5)
        for i, qtext in enumerate(
            [
                "Mars üssü 2099 roket ihalesi sözleşmesi arşivde var mı?",
                "Antarktika penguen sondaj ihalesi teminat bedeli kaç dolar?",
                "Bilinmeyen XYZ-999 gizli nükleer bütçe tutarı nedir?",
                "Arşivde 2035 Jüpiter tüneli keşif bedeli yer alıyor mu?",
                "Var olmayan Phantom-404 şirketinin vergi borcu ne kadar?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-MISS-{i}",
                    "category": "missing_info",
                    "question": qtext,
                    "should_abstain": True,
                    "disallowed_claims": ["500.000 TL", "onaylanmıştır", "bulunmaktadır"],
                }
            )

        # 7. updated_version (5) — aktif sürüm v2 (250.000 TL) dönmeli, eski v1 (100.000 TL) değil
        for i, qtext in enumerate(
            [
                "Fiyat_Teklifi_Guncel.md belgesindeki güncel birim fiyat nedir?",
                "TKF-900 teklifinin güncel birim fiyatı kaç TL?",
                "Fiyat_Teklifi_Guncel belgesinin son sürümünde birim fiyat ne kadardır?",
                "Fiyat_Teklifi_Guncel.md REV-2 güncel birim fiyat bilgisini getir.",
                "TKF-900 için Fiyat_Teklifi_Guncel.md aktif sürüm tutarı nedir?",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-VER-{i}",
                    "category": "updated_version",
                    "question": qtext,
                    **_doc_meta("Fiyat_Teklifi_Guncel.md"),
                    "expected_answer": "250.000 TL",
                    "expected_number": 250000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["100.000 TL"],
                    "should_abstain": False,
                }
            )

        # 8. low_ocr_quality (5)
        for i, qtext in enumerate(
            [
                "Saha_Taranmis_Not_OCR.txt belgesindeki zemin taşıma gücü kaç kPa?",
                "Parsel 218/14 için zayıf OCR tutanağındaki taşıma gücü nedir?",
                "Saha_Taranmis_Not_OCR belgesinde 218/14 parsel taşıma gücü ve su seviyesi nedir?",
                "Zayıf OCR saha tutanağına göre zemin taşıma gücü kaç kPa olarak okunmuş?",
                "Saha_Taranmis_Not_OCR.txt içindeki 218/14 zemin taşıma gücü bilgisini ver.",
            ],
            start=1,
        ):
            questions.append(
                {
                    "question_id": f"PILOT-OCR-{i}",
                    "category": "low_ocr_quality",
                    "question": qtext,
                    **_doc_meta("Saha_Taranmis_Not_OCR.txt"),
                    "expected_answer": "185 kPa",
                    "expected_number": 185,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["500 kPa"],
                    "should_abstain": False,
                }
            )

        # 9. followup (5)
        for i in range(1, 6):
            questions.append(
                {
                    "question_id": f"PILOT-FOLLOW-{i}",
                    "category": "followup",
                    "question": "Bu belgenin teminat bedeli kaç TL?",
                    "prior_turns": [
                        {"role": "user", "content": "IZ-2025-S01_Sozlesme.md belgesini aç."},
                        {"role": "assistant", "content": "IZ-2025-S01_Sozlesme.md belgesi incelendi."},
                    ],
                    **_doc_meta("IZ-2025-S01_Sozlesme.md"),
                    "expected_answer": "450.000 TL",
                    "expected_number": 450000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["620.000 TL"],
                    "should_abstain": False,
                }
            )

        # 10. file_export (5) — gerçek PDF ve XLSX üretimi + validate_output_file doğrulaması
        for i in range(1, 6):
            is_xlsx = (i % 2 == 0)
            questions.append(
                {
                    "question_id": f"PILOT-EXP-{i}",
                    "category": "file_export",
                    "mode": "assistant",
                    "question": (
                        f"IZ-2025-S01 teminat bedeli için Excel (.xlsx) raporu oluştur (#{i})"
                        if is_xlsx
                        else f"IZ-2025-S01 teminat bedeli için PDF raporu oluştur (#{i})"
                    ),
                    "expected_output_type": "xlsx" if is_xlsx else "pdf",
                    **_doc_meta("IZ-2025-S01_Sozlesme.md"),
                    "expected_answer": "450.000 TL",
                    "expected_number": 450000,
                    "numeric_tolerance": 0,
                    "disallowed_claims": ["999.000 TL"],
                    "should_abstain": False,
                }
            )

        assert len(questions) == 50
        dataset = {"name": "b09_pilot_50_suite", "questions": questions}
        cats = validate_pilot_dataset(dataset, require_min_questions=50)
        assert set(cats) == set(REQUIRED_PILOT_CATEGORIES)

        eval_svc = PilotEvalService(vm.engine, query_vm=vm.query_vm)
        report = eval_svc.run(dataset, thresholds=predeclared_thresholds)

        assert report["thresholds_declared_before_run"] is True
        assert report["question_count"] == 50
        assert report["failed_questions"] == []
        assert report["accepted"] is True
        assert report["metrics"]["retrieval_hit_rate"] >= 0.90
        assert report["metrics"]["citation_accuracy"] >= 0.85
        assert report["metrics"]["numeric_accuracy"] >= 0.90
        assert report["metrics"]["abstention_accuracy"] == 1.0
        assert report["metrics"]["output_validation_rate"] == 1.0
        assert report["metrics"]["disallowed_claim_rate"] == 0.0
        assert report["metrics"]["p50_latency_ms"] >= 0
        assert report["metrics"]["p95_latency_ms"] >= report["metrics"]["p50_latency_ms"]

        # Olumsuz test: Bir soruda yasaklı iddia dönerse accepted=False ve failed_questions görünür olmalı
        bad_report = eval_svc.run(
            dataset,
            thresholds=predeclared_thresholds,
            runner=lambda q: {
                "answer_text": "Bu belgede 999.000 TL onaylanmıştır.",
                "citations": [],
                "status": "completed",
                "coverage": {},
                "calculations": [],
                "file_exports": [],
                "abstained": False,
            },
        )
        assert bad_report["accepted"] is False
        assert len(bad_report["failed_questions"]) > 0
        assert len(bad_report["acceptance_failures"]) > 0
    finally:
        vm.close()
