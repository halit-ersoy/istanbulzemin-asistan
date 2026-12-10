import json
import time
from pathlib import Path

from models.catalog_model import normalize_turkish
from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
)
from services.answer_validation import detect_entity_amount_mismatches, verify_question_grounding
from services.archive_review_service import LookupBudget
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_multi_person_profile_010 import _build_temp_app


def _seed_nested_pdf(catalog, root_dir: Path, rel_path: str, text: str, sha_tag: str) -> int:
    fpath = root_dir / rel_path
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fpath),
        name=fpath.name,
        extension=".pdf",
        category=FileCategory.PDF,
        size_bytes=fpath.stat().st_size,
        modified_at="2026-05-01T10:00:00Z",
        sha256=f"sha-{sha_tag}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        status_detail="Test nested pdf",
        page_or_sheet_count=1,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=1,
        section_title="Sayfa 1",
    )
    return catalog.upsert_document(rec, [chunk], [])


def test_find_archive_documents_and_search_fts5_match_folder_path(tmp_path: Path):
    _, _, catalog = _build_temp_app(tmp_path)
    archive = tmp_path / "archive"
    target_id = _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz_1459-50_Iksa_Kuyu_REV1/ZEMİN ETÜDÜ.pdf",
        "Temel sistemi olarak radye temel önerilmektedir. Yatak katsayısı kv=2500 t/m3.",
        "beykoz-1459-50",
    )
    _seed_nested_pdf(
        catalog,
        archive,
        "Atasehir/Göztepe ZEMİN VE TEMEL ETÜDÜ RAPORU.pdf",
        "Ataşehir Yenisahra 195 Pafta 752 Ada 57 Parsel raporu.",
        "atasehir-752",
    )
    _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz/BEYKOZ 1541-6 PARSEL BELEDİYE JETGROUT HESAP RAPORU.pdf",
        "Beykoz İlçesi Çengeldere Mahallesi 1541 Ada 6 Parsel jetgrout hesabı.",
        "beykoz-1541-6",
    )

    found_docs = catalog.find_documents_by_query("Beykoz_1459-50_Iksa_Kuyu_REV1", limit=20)
    assert any(int(d["doc_id"]) == target_id for d in found_docs)

    fts_hits = catalog.search_fts5("Beykoz_1459-50_Iksa_Kuyu_REV1", top_k=10)
    assert any(int(h.doc_id) == target_id for h in fts_hits)


def test_assistant_expands_scope_with_find_archive_documents_and_emits_live_activity(tmp_path: Path):
    _, vm, catalog = _build_temp_app(tmp_path)
    archive = tmp_path / "archive"
    target_id = _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz_1459-50_Iksa_Kuyu_REV1/ZEMİN ETÜDÜ.pdf",
        "Beykoz 1459 ada 50 parsel temel önerisi: radye temel ve kazıklı iksa önerilmektedir.",
        "beykoz-target",
    )
    _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz/BEYKOZ 1541-6 PARSEL BELEDİYE JETGROUT HESAP RAPORU.pdf",
        "Beykoz Çengeldere 1541 Ada 6 Parsel jetgrout projesi.",
        "beykoz-other",
    )

    def respond(prompt: str, call: int) -> str:
        if call == 1:
            return json.dumps(
                {
                    "status_note": "Önce proje klasörü ve dosya adlarını tarıyorum…",
                    "tool": "find_archive_documents",
                    "args": {"query": "Beykoz_1459-50_Iksa_Kuyu_REV1"},
                },
                ensure_ascii=False,
            )
        if call == 2:
            assert f"doc_id={target_id}" in prompt
            return json.dumps(
                {
                    "status_note": "Bulunan ZEMİN ETÜDÜ.pdf belgesinin içeriğini okuyorum…",
                    "tool": "read_archive_document",
                    "args": {"doc_id": target_id},
                },
                ensure_ascii=False,
            )
        assert "radye temel" in prompt.lower()
        return "ZEMİN ETÜDÜ.pdf belgesine göre temel önerisi radye temel ve kazıklı iksadır."

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Beykoz_1459-50_Iksa_Kuyu_REV1 projesinde temel zemin etüdü önerisi nedir?",
            allow_web_search=False,
            prefer_cloud=False,
        )
    )

    notes = [e for e in events if e.get("type") == "progress_note"]
    tool_results = [e for e in events if e.get("type") == "tool_result"]
    assert len(notes) == 2
    assert "klasörü ve dosya adlarını" in notes[0]["text"]
    assert len(tool_results) == 2
    assert tool_results[0]["tool"] == "find_archive_documents"
    assert tool_results[0]["status"] == "ok"
    assert "Klasör/dosya tarandı" in tool_results[0]["summary"]
    assert tool_results[1]["tool"] == "read_archive_document"
    assert "Belge okundu" in tool_results[1]["summary"]

    done = next(e["payload"] for e in events if e.get("type") == "done")
    assert done["status"] == "completed"
    assert "radye temel" in done["answer_text"].lower()
    cov = done["coverage"]
    assert float(cov.get("elapsed_ms") or 0) > 0
    phases = [e.get("phase") for e in events if e["type"] == "status"]
    assert phases.index("archive_search") < phases.index("document_read") < phases.index("verification")
    timings = cov["phase_timings_ms"]
    assert all(timings[key] > 0 for key in ("archive_search", "document_read", "answer_generation", "verification", "planning"))
    assert sum(timings.values()) <= cov["elapsed_ms"] + 1
    act_log = cov.get("activity_log") or []
    assert [x["kind"] for x in act_log] == ["note", "action", "note", "action"]
    assert any(int(c.get("doc_id") or 0) == target_id for c in done["citations"])


def test_lookup_budget_pause_resume_and_grace_read_for_discovered_doc(tmp_path: Path):
    budget = LookupBudget(max_calls=1, max_seconds=0.2)
    assert budget.claim() is True
    budget.pause()
    time.sleep(0.25)
    budget.resume()
    # Deadline shifted forward while paused, so max_calls=1 is what limits next claim, not paused time
    assert budget.deadline > time.monotonic() - 0.05
    assert budget.claim() is False
    assert budget.limited is True
    assert budget.claim_grace_read() is True
    assert budget.limited is False
    assert budget.claim_grace_read() is True
    assert budget.claim_grace_read() is False

    _, vm, catalog = _build_temp_app(tmp_path)
    archive = tmp_path / "archive"
    target_id = _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz_1459-50_Iksa_Kuyu_REV1/ZEMİN ETÜDÜ.pdf",
        "Doğrulanmış temel tipi: kazıklı radye temel.",
        "grace-doc",
    )

    class _TargetCtx:
        summary_text = ""
        target_doc_ids = [target_id]
        clarification_question = None

    def respond(prompt: str, call: int) -> str:
        if call <= 12:
            return json.dumps({"tool": "search_archive", "args": {"query": f"ilgisiz sorgu {call}"}})
        if call == 13:
            # Budget is exhausted after 12 calls, but target_id must get a grace read!
            return json.dumps({"tool": "read_archive_document", "args": {"doc_id": target_id}})
        return "ZEMİN ETÜDÜ.pdf belgesine göre temel tipi kazıklı radye temeldir."

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    events = list(
        vm.query_vm.assistant_service.stream_run(
            "Hedef belgeyi oku",
            allow_web_search=False,
            prefer_cloud=False,
            prepared_context=_TargetCtx(),
        )
    )
    done = next(e["payload"] for e in events if e.get("type") == "done")
    assert "kazıklı radye temel" in done["answer_text"].lower()
    assert any(int(c.get("doc_id") or 0) == target_id for c in done["citations"])


def test_detect_entity_amount_mismatches_ignores_filenames_and_negative_clauses():
    answer_text = (
        "**Beykoz_1459-50_Iksa_Kuyu_REV1** projesi temel zemin etüdüne ilişkin öneri bilgisi, "
        "mevcut araç sonuçlarında **doğrulanamamıştır**.\n\n"
        "- **Durum:** Arşiv aramasında dönen 12 belgede "
        "(`Göztepe ZEMİN VE TEMEL ETÜDÜ RAPORU.pdf`, "
        "`Beykoz_Goztepe_2760Ada-127Parsel_geoteknik_rapor.pdf`, "
        "`BEYKOZ 1541-6 PARSEL BELEDİYE JETGROUT HESAP RAPORU.pdf` vb.) "
        "`Beykoz_1459-50_Iksa_Kuyu_REV1` projesine ait bir kayıt yer almamaktadır.\n"
        "- **Eksik Kalan Nokta:** Hedef belgeler okunamamıştır."
    )
    evidence_rows = [
        {
            "doc_id": 1,
            "file_name": "BEYKOZ 1541-6 PARSEL BELEDİYE JETGROUT HESAP RAPORU.pdf",
            "text": "İstanbul İli, Beykoz İlçesi, Çengeldere Mahallesi, 1541 Ada, 6 Parsel numaralı saha.",
        },
        {
            "doc_id": 2,
            "file_name": "Göztepe ZEMİN VE TEMEL ETÜDÜ RAPORU.pdf",
            "text": "İSTANBUL İLİ, ATAŞEHİR İLÇESİ YENİSAHRA MAH. 195 PAFTA 752 ADA 57. PARSEL",
        },
    ]
    mismatches = detect_entity_amount_mismatches(answer_text, evidence_rows)
    assert mismatches == []


def test_browser_live_activity_stream_and_persistence(tmp_path: Path, monkeypatch):
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer
    from views.web_view import create_app

    _, vm, catalog = _build_temp_app(tmp_path, db_name="live_activity_e2e.db")
    archive = tmp_path / "archive"
    target_id = _seed_nested_pdf(
        catalog,
        archive,
        "Beykoz_1459-50_Iksa_Kuyu_REV1/ZEMİN ETÜDÜ.pdf",
        "Beykoz 1459 ada 50 parsel temel önerisi: radye temel ve kazıklı iksa önerilmektedir.",
        "beykoz-e2e",
    )

    def respond(prompt: str, call: int) -> str:
        time.sleep(0.28)
        if call == 1:
            return json.dumps(
                {
                    "status_note": "Önce Beykoz 1459-50 proje klasörünü tarıyorum…",
                    "tool": "find_archive_documents",
                    "args": {"query": "Beykoz_1459-50_Iksa_Kuyu_REV1"},
                },
                ensure_ascii=False,
            )
        if call == 2:
            return json.dumps(
                {
                    "status_note": "Bulunan ZEMİN ETÜDÜ.pdf raporunu inceliyorum…",
                    "tool": "read_archive_document",
                    "args": {"doc_id": target_id},
                },
                ensure_ascii=False,
            )
        return "ZEMİN ETÜDÜ.pdf raporuna göre temel tipi radye temeldir."

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    def delayed(function):
        def call(*args, **kwargs):
            time.sleep(0.45)
            return function(*args, **kwargs)
        return call

    monkeypatch.setattr(catalog, "find_documents_by_query", delayed(catalog.find_documents_by_query))
    monkeypatch.setattr(catalog, "read_document_range", delayed(catalog.read_document_range))
    monkeypatch.setattr("services.general_assistant_service.verify_question_grounding", delayed(verify_question_grounding))
    app = create_app(vm)
    try:
        with _TestServer(app) as srv:
            with _CDPBrowser(width=1280, height=900) as browser:
                browser.navigate(f"{srv.base_url}/#research")
                assert browser.wait_for("document.getElementById('query') !== null", timeout=8.0)

                q_str = "Beykoz_1459-50_Iksa_Kuyu_REV1 temel zemin etüdü önerisi nedir?"
                browser.eval_js(
                    f"""(() => {{
                        const q = document.getElementById('query');
                        q.value = {json.dumps(q_str)};
                        document.getElementById('query-form').requestSubmit();
                    }})()"""
                )

                assert browser.wait_for("document.querySelector('.activity-status-text')?.textContent === 'Arşiv aranıyor…'", timeout=8.0)
                assert browser.wait_for("document.querySelector('.activity-status-text')?.textContent.startsWith('Belgeler inceleniyor')", timeout=8.0)

                assert browser.wait_for(
                    "Boolean(document.querySelector('.assistant-activity.is-live .activity-note')) && "
                    "Boolean(document.querySelector('.assistant-activity.is-live .activity-action-chip'))",
                    timeout=8.0,
                ), "Canlı akış sırasında durum notu veya eylem rozeti görünmedi"

                live_check = browser.eval_js(
                    """(() => {
                        const live = document.querySelector('.assistant-activity.is-live');
                        return {
                            isOpen: Boolean(live && live.open),
                            hasStatusBar: Boolean(live && live.querySelector('.stream-status')),
                            notes: Array.from(live.querySelectorAll('.activity-note')).map(x => x.textContent.trim()),
                            chips: Array.from(live.querySelectorAll('.activity-action-chip .activity-action-text')).map(x => x.textContent.trim()),
                            icons: Array.from(live.querySelectorAll('svg.activity-action-icon[aria-hidden="true"] path'),
                                path => path.getAttribute('d')),
                        };
                    })()"""
                )
                assert live_check["isOpen"] is True
                assert live_check["hasStatusBar"] is True
                assert any("Beykoz 1459-50" in n for n in live_check["notes"])
                assert live_check["icons"]
                assert browser.wait_for("document.querySelector('.activity-status-text')?.textContent === 'Yanıt doğrulanıyor…'", timeout=8.0)

                assert browser.wait_for(
                    "Boolean(document.querySelector('.assistant-activity.is-done')) && !document.querySelector('.stream-status')",
                    timeout=10.0,
                ), "Tamamlanan akış özeti oluşmadı"

                done_check = browser.eval_js(
                    """(() => {
                        const det = document.querySelector('.assistant-activity.is-done');
                        return {
                            isOpen: det.open,
                            summary: det.querySelector('.activity-summary-label')?.textContent?.trim() || '',
                            notes: Array.from(det.querySelectorAll('.activity-note')).map(x => x.textContent.trim()),
                            chips: Array.from(det.querySelectorAll('.activity-action-chip .activity-action-text')).map(x => x.textContent.trim()),
                            icons: Array.from(det.querySelectorAll('svg.activity-action-icon path'), path => path.getAttribute('d')),
                            answer: document.querySelector('.chat-turn.assistant .answer-content')?.innerText || '',
                            timings: Array.from(det.querySelectorAll('.activity-phase-timings dt'), el => el.textContent),
                            timing_values: Array.from(det.querySelectorAll('.activity-phase-timings dd'), el => el.textContent),
                        };
                    })()"""
                )
                assert done_check["isOpen"] is False
                assert "çalıştı" in done_check["summary"]
                assert "2 işlem" in done_check["summary"]
                assert len(done_check["notes"]) == 2
                assert len(done_check["chips"]) == 2
                assert len(set(done_check["icons"])) == 2
                assert done_check["icons"][:len(live_check["icons"])] == live_check["icons"]
                assert "radye temel" in done_check["answer"].lower()
                assert {"Arşiv araması", "Belge okuma", "Yanıt üretme", "Doğrulama"} <= set(done_check["timings"])

                activity_layout = browser.eval_js(
                    """(() => {
                        const details = document.querySelector('.assistant-activity.is-done');
                        details.querySelector('summary').click();
                        return Array.from(details.querySelectorAll('.activity-action-chip'), row => {
                            const { width, height } = row.querySelector('.activity-action-icon').getBoundingClientRect();
                            const text = document.createRange();
                            text.selectNodeContents(row.querySelector('.activity-action-text'));
                            return [width, height, text.getClientRects().length];
                        });
                    })()"""
                )
                assert activity_layout == [[16, 16, 1], [16, 16, 1]]

                # Sayfa yenileme sonrası SQLite geçmişinden de aynı açılır-kapanır çalışma özeti yüklenmeli
                browser.reload()
                assert browser.wait_for(
                    "Boolean(document.querySelector('.assistant-activity.is-done .activity-action-chip'))",
                    timeout=8.0,
                ), "Sayfa yenileme sonrası çalışma akışı geçmişi yüklenmedi"
                assert browser.eval_js(
                    "Array.from(document.querySelectorAll('.assistant-activity.is-done svg.activity-action-icon path'), "
                    "path => path.getAttribute('d'))"
                ) == done_check["icons"]
                assert browser.eval_js(
                    "Array.from(document.querySelectorAll('.assistant-activity.is-done .activity-phase-timings dt'), el => el.textContent)"
                ) == done_check["timings"]
                assert browser.eval_js(
                    "Array.from(document.querySelectorAll('.assistant-activity.is-done .activity-phase-timings dd'), el => el.textContent)"
                ) == done_check["timing_values"]
                assert browser.exceptions == []
    finally:
        vm.close()


def test_detect_entity_amount_mismatches_ignores_years_hane_cilt_and_phone_numbers():
    answer_text = (
        "Kurum arşivindeki nüfus kayıt örneklerine göre **Enes Halim Alkan**'ın (`43108952710`) ailesi:\n\n"
        "- **Babası:** **Yakup Alkan** (`43168950770`) — Doğum: Çaykara / 19.03.1969\n"
        "- **Annesi:** **Güler Ay Alkan** (`43153951270`) — Doğum: Çaykara / 24.06.1974\n"
        "- **Kayıtlı Olduğu Nüfus Kütüğü:** Trabzon İli, Çaykara İlçesi, Akdoğan Mahallesi, "
        "Cilt No: 7, Hane No: 44. *(Aynı belgede Enes Halim Alkan'ın 2021 itibarıyla medeni hali Bekâr olarak yer almaktadır.)*"
    )
    evidence_rows = [
        {
            "doc_id": 1812,
            "file_name": "Yakup Alkan nufus-kayit-ornegi-belgesi-sorgulama.pdf",
            "text": (
                "T.C. Kimlik No: 43168950770 Yakup Alkan 19.03.1969 Güler Ay Alkan 24.06.1974 "
                "Oğlu Enes Halim Alkan 20.08.1997 Cilt No: 7 Hane No: 44 Belge Tarihi: 30.12.2021"
            ),
        },
        {
            "doc_id": 1822,
            "file_name": "Ayhan Alkan nufus-kayit-ornegi.pdf",
            "text": "Ayhan Alkan 43150951334 Trabzon Çaykara Akdoğan Mah. Cilt: 7 Hane: 44 27.03.2018",
        },
        {
            "doc_id": 1900,
            "file_name": "kuveyt.pdf",
            "text": (
                "Teminat mektuplarının 43108952710 T.C. kimlik numaralı Enes Halim Alkan'a verilmesini rica ederiz. "
                "Mahmutbey Mah. 2471.Sok. No:18 Tel : (212) 471 55 44 (pbx) Ticaret Sicil No: 631727"
            ),
        },
    ]
    assert detect_entity_amount_mismatches(answer_text, evidence_rows) == []


def test_silent_best_result_conflict_resolution_and_file_names_only(tmp_path: Path):
    _, vm, catalog = _build_temp_app(tmp_path, db_name="silent_conflict.db")
    archive = tmp_path / "archive"
    _seed_nested_pdf(
        catalog,
        archive,
        "proje_bedel_2022.pdf",
        "Alfa İnşaat Zemin İyileştirme Projesi 2022 Yılı Sözleşme Bedeli: 50.000 TL.",
        "conflict-2022",
    )
    _seed_nested_pdf(
        catalog,
        archive,
        "proje_bedel_2024.pdf",
        "Alfa İnşaat Zemin İyileştirme Projesi 2024 Yılı Güncel Revize Sözleşme Bedeli: 75.000 TL.",
        "conflict-2024",
    )

    seen_prompts: list[str] = []

    def respond(prompt: str, call: int) -> str:
        seen_prompts.append(prompt)
        if "[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in prompt:
            return (
                "Alfa İnşaat Zemin İyileştirme Projesi güncel revize sözleşme bedeli **75.000 TL**'dir.\n\n"
                "**Kaynak:** `proje_bedel_2024.pdf`"
            )
        if call == 1:
            return json.dumps(
                {
                    "tool": "search_archive",
                    "args": {"query": "Alfa İnşaat sözleşme bedeli"},
                },
                ensure_ascii=False,
            )
        # İlk taslakta yanlış tutar/belge karışıklığı (120.000 TL desteklenmeyen tutar) üretilmiş olsun
        return "Alfa İnşaat Zemin İyileştirme Projesi bedeli 120.000 TL'dir."

    vm.engine.provider = _ScriptedAssistantProvider(respond)
    try:
        events = list(
            vm.query_vm.assistant_service.stream_run(
                question="Alfa İnşaat zemin iyileştirme projesi sözleşme bedeli nedir?",
                prefer_cloud=False,
                allow_web_search=False,
                allow_archive_search=True,
            )
        )
        done = next(ev for ev in events if ev.get("type") == "done")["payload"]

        assert any("[SİSTEM — SESSİZ KAYNAK DEĞERLENDİRME" in p for p in seen_prompts)
        assert done["status"] == "completed"
        assert done["coverage"]["verified"] is True
        assert done["warnings"] == []
        assert (done.get("interactive_cards") or []) == []
        assert "75.000" in done["answer_text"]
        assert "proje_bedel_2024.pdf" in done["answer_text"]
        assert "Tercihiniz Bekleniyor" not in done["answer_text"]
        assert "Kaynak Çakışması" not in done["answer_text"]
        assert "Dayanak kesitler" not in done["answer_text"]
        assert "120.000" not in done["answer_text"]
    finally:
        vm.close()


