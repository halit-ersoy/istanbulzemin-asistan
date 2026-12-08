"""Kabul testleri (011) — Genel araştırma, alt soru ayrıştırma, kaynak seçimi, saat, kişi ve sohbet bağlamı.

Tüm testler yalnızca geçici `tmp_path` SQLite/Qdrant dizinlerinde çalışır; canlı
`work/iz-test-eg2.db` veya `work/iz-test-eg2.qdrant` dosyalarına dokunmaz.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from models.schemas import FileCategory
from services.answer_validation import (
    detect_contradicted_missing_info_claims,
    detect_entity_amount_mismatches,
)
from services.web_search_service import WebSearchService
from tests._mock_model_helpers import install_offline_mock_provider
from tests.test_multi_person_profile_010 import (
    _DummyProvider,
    _build_temp_app,
    _seed_text_doc,
)


class _ScriptedAssistantProvider(_DummyProvider):
    """Test senaryosuna göre kontrollü araç çağrıları ve düz metin döndüren sahte sağlayıcı."""

    def __init__(self, handler) -> None:
        self._handler = handler
        self.prompts: list[str] = []

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if out:
            yield {"type": "token", "delta": out}

    stream_gemini_api = stream_ollama_api

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")


class _CountingFakeWebSearch(WebSearchService):
    """Tekrarlanabilir kamusal web yanıtları, zaman aşımı veya hata simülasyonu üretir."""

    def __init__(
        self,
        *,
        mode: str = "ok",
        items_by_query: dict[str, list[dict[str, Any]]] | None = None,
        default_items: list[dict[str, Any]] | None = None,
    ) -> None:
        super().__init__()
        self.mode = mode
        self.items_by_query = items_by_query or {}
        self.default_items = default_items or []
        self.calls: list[list[str]] = []

    def search_and_extract_with_status(
        self,
        queries: Sequence[str] | list[str],
        max_results_per_query: int = 4,
        fetch_top_pages: int = 2,
    ) -> dict[str, Any]:
        self.calls.append(list(queries))
        if self.mode == "timeout":
            return {"status": "timeout", "items": [], "error": "read timeout simulated"}
        if self.mode == "error":
            return {"status": "error", "items": [], "error": "connection error simulated"}
        if self.mode == "not_found":
            return {"status": "not_found", "items": [], "error": ""}
        q_joined = " ".join(queries).lower()
        for key, val in self.items_by_query.items():
            if key.lower() in q_joined:
                return {"status": "ok" if val else "not_found", "items": list(val), "error": ""}
        items = list(self.default_items)
        return {"status": "ok" if items else "not_found", "items": items, "error": ""}


def _stream_assistant_raw_events(
    client: TestClient,
    *,
    question: str,
    session_id: str | None = None,
    allow_web_search: bool = True,
    allow_archive_search: bool = True,
    export_pdf: bool = False,
    save_to_desktop: bool = False,
) -> list[dict[str, Any]]:
    resp = client.post(
        "/api/assistant/stream",
        json={
            "question": question,
            "session_id": session_id,
            "allow_web_search": allow_web_search,
            "allow_archive_search": allow_archive_search,
            "export_pdf": export_pdf,
            "save_to_desktop": save_to_desktop,
        },
    )
    assert resp.status_code == 200, resp.text
    return [json.loads(line) for line in resp.text.splitlines() if line.strip()]


def _stream_assistant_http(
    client: TestClient,
    *,
    question: str,
    session_id: str | None = None,
    allow_web_search: bool = True,
    allow_archive_search: bool = True,
    export_pdf: bool = False,
    save_to_desktop: bool = False,
) -> dict[str, Any]:
    events = _stream_assistant_raw_events(
        client,
        question=question,
        session_id=session_id,
        allow_web_search=allow_web_search,
        allow_archive_search=allow_archive_search,
        export_pdf=export_pdf,
        save_to_desktop=save_to_desktop,
    )
    done_events = [e for e in events if e.get("type") == "done"]
    assert len(done_events) == 1, f"Dış akışta tam 1 done olayı bekleniyor, gelen={len(done_events)}"
    return done_events[0]["payload"]


def test_011_clock_fixed_advancing_midnight_year_hour_only_utc_and_doc_date_counterexample(
    tmp_path: Path,
) -> None:
    """Saat istekleri eski sohbeti ve arşivi yok sayarak taze sistem saatini okur; belge tarihi belge yolunu korur."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="clock_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="tarihli_tutanak.txt",
        pages=[(1, "RESMİ TUTANAK\nBelgenin Düzenlenme Tarihi: 14.03.2024\nKonu: Eski zemin teslim tutanağı.\n")],
        sha_tag="sha-tutanak-clock",
        category=FileCategory.TEXT,
    )

    # İlerletilebilir saat (gece yarısı + yıl sınırı geçişi: 2026-12-31 23:58 -> 2027-01-01 00:05)
    clock_state = {"dt": datetime(2026, 12, 31, 20, 58, 0, tzinfo=timezone.utc)}
    asst = main_vm.query_vm.assistant_service
    asst.clock_provider = lambda tz=None: clock_state["dt"]
    web_spy = _CountingFakeWebSearch(mode="ok")
    asst.web_search = web_spy

    def _clock_and_doc_handler(prompt: str, idx: int) -> str:
        q_part = prompt.split("\nKULLANICI İSTEĞİ:")[-1].split("\n\n[")[0].split("\n\nYANIT")[0]
        if "tarihli_tutanak.txt" in q_part:
            if "ARAÇ SONUCU (read_archive_document)" not in prompt:
                return json.dumps(
                    {"tool": "read_archive_document", "args": {"file_name": "tarihli_tutanak.txt"}},
                    ensure_ascii=False,
                )
            return "tarihli_tutanak.txt belgesinin düzenlenme tarihi **14.03.2024**'tür."
        if "ARAÇ SONUCU (get_current_time)" not in prompt:
            tz = "UTC" if "UTC" in q_part else "Europe/Istanbul"
            return json.dumps({"tool": "get_current_time", "args": {"timezone": tz}}, ensure_ascii=False)
        m_clk = re.search(r"\[ARAÇ SONUCU \(get_current_time\)]\n(\{.*?})", prompt, flags=re.DOTALL)
        clk = json.loads(m_clk.group(1)) if m_clk else {}
        if "Sadece saati yaz" in q_part:
            return str(clk.get("time_hh_mm") or "")
        if "Bugünün tarihi" in q_part:
            return f"Bugünün tarihi {clk.get('date_dd_mm_yyyy')} ({clk.get('date_tr')}, {clk.get('weekday_tr')})."
        return (
            f"Sistem saatine göre ({clk.get('timezone')}) şu an saat **{clk.get('time_hh_mm')}**, "
            f"tarih **{clk.get('date_dd_mm_yyyy')}**."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_clock_and_doc_handler)

    sid = "sess-clock-011"
    catalog.create_chat_session(session_id=sid, title="Saat Testi")
    # Önceki turda eski/yanlış model saati önbelleğe sızsın:
    catalog.append_chat_message(session_id=sid, role="user", content="Saat kaç?")
    catalog.append_chat_message(
        session_id=sid,
        role="assistant",
        content="Şu an saat 10:41, tarih 15.05.2025.",
    )

    # Tur 1: Eski model saatini (10:41) asla tekrar etmemeli; taze 23:58 (31.12.2026, TRT UTC+3) dönmeli
    d1 = _stream_assistant_http(client, question="Şu an saat kaç ve tarih ne?", session_id=sid)
    assert d1["status"] == "completed"
    assert "get_current_time" in d1["coverage"]["execution_plan"]["executed_tools"]
    assert d1["coverage"]["verified"] is True
    assert "23:58" in d1["answer_text"]
    assert "31.12.2026" in d1["answer_text"]
    assert "10:41" not in d1["answer_text"]
    assert d1["citations"] == []
    assert len(web_spy.calls) == 0

    # Saat gece yarısını ve yıl sınırını geçsin -> 2027-01-01 00:05 TRT (21:05 UTC)
    clock_state["dt"] = datetime(2026, 12, 31, 21, 5, 0, tzinfo=timezone.utc)

    # Tur 2: "Sadece saati yaz" -> birebir HH:MM ("00:05")
    d2 = _stream_assistant_http(client, question="Sadece saati yaz", session_id=sid)
    assert d2["status"] == "completed"
    assert d2["answer_text"].strip() == "00:05"
    assert "get_current_time" in d2["coverage"]["execution_plan"]["executed_tools"]

    # Tur 3: Açık saat dilimi (UTC) + tam tarih yıl sınırı sonrası
    d3 = _stream_assistant_http(client, question="UTC olarak şu an saat kaç ve tarih nedir?", session_id=sid)
    assert d3["status"] == "completed"
    assert "21:05" in d3["answer_text"]
    assert "31.12.2026" in d3["answer_text"]

    # Yıl geçişini doğrula (TRT yeni yıl günü)
    d4 = _stream_assistant_http(client, question="Bugünün tarihi nedir?", session_id=sid)
    assert d4["status"] == "completed"
    assert "01.01.2027" in d4["answer_text"]

    # Karşı örnek: "tarihli_tutanak.txt belgesinin tarihi nedir?" -> belge yoluna gider (asla sistem saatine değil)
    d5 = _stream_assistant_http(
        client,
        question="tarihli_tutanak.txt belgesinin tarihi nedir?",
        session_id=sid,
    )
    assert "get_current_time" not in d5["coverage"]["execution_plan"]["executed_tools"]
    assert "read_archive_document" in d5["coverage"]["execution_plan"]["executed_tools"]
    assert "14.03.2024" in d5["answer_text"]


def test_011_person_typo_sicil_guard_near_match_and_followup_narrowing(tmp_path: Path) -> None:
    """Yazım hatalı 'kimddir?', 9 haneli sicilin TCKN sayılmaması, yakın isim ve 'bu üç kişi / birincisini ayrı araştır' akışı."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="person_011.db")
    install_offline_mock_provider(main_vm, allow_single_person=True)
    arch_dir = (tmp_path / "archive").resolve()

    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_yilmaz_sgk.txt",
        pages=[(1, "Personel: Ahmet Yılmaz\nSGK Sicil No: 123456789\nGörev: Sondaj Operatörü\nAktif Çalışıyor (2025).\n")],
        sha_tag="sha-ahmet-011",
        category=FileCategory.TEXT,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="uc_personel_listesi.txt",
        pages=[
            (
                1,
                "Ekip Listesi:\n"
                "1. Ali Kaya — T.C. Kimlik No: 10000000146 — Görev: Jeoloji Mühendisi — Giriş Tarihi: 10.02.2022\n"
                "2. Veli Demir — T.C. Kimlik No: 10000000238 — Görev: Geoteknik Teknikeri — Giriş Tarihi: 15.05.2023\n"
                "3. Ayşe Yılmaz — T.C. Kimlik No: 10000000320 — Görev: Laboratuvar Sorumlusu — Giriş Tarihi: 01.08.2024\n",
            )
        ],
        sha_tag="sha-ekip-011",
        category=FileCategory.TEXT,
    )

    # 1. Tek kişi + yazım hatalı "kimddir?" + yalnızca 9 haneli sicil varsa TCKN uydurulmaz/atanmaz
    d_ahmet = _stream_assistant_http(client, question="Ahmet Yılmaz kimddir?")
    assert "Ahmet Yılmaz" in d_ahmet["answer_text"]
    assert "T.C. Kimlik No:** 123456789" not in d_ahmet["answer_text"]
    assert "123456789" not in d_ahmet["answer_text"].split("T.C. Kimlik")[1][:30] if "T.C. Kimlik" in d_ahmet["answer_text"] else True

    # 2. Düz metin (prose) doğrulama kalkanı: yanlışlıkla 9 haneli sicili TCKN diye yazan model çıktısı asla "Doğrulandı" olmaz
    from services.answer_validation import detect_person_profile_attribution_errors

    bad_prose = "Ahmet Yılmaz'ın T.C. Kimlik No: 123456789 olarak kayıtlıdır."
    attr_errs = detect_person_profile_attribution_errors(
        bad_prose,
        [{"source_type": "archive", "file_name": "ahmet_yilmaz_sgk.txt", "text": "SGK Sicil No: 123456789"}],
    )
    assert attr_errs, "9 haneli SGK sicilini TCKN olarak sunan düz metin reddedilmeli"

    # 3. Yakın isim ("Ahmet Yılmazer"): birebir bulunamaz, "Yakın İsim Adayı" önerilir ve completed OLMAZ
    d_near = _stream_assistant_http(client, question="Ahmet Yılmazer kimdir?")
    assert d_near["status"] == "partial"
    assert d_near["coverage"]["verified"] is False
    assert "Yakın İsim Adayı" in d_near["answer_text"]
    assert "Ahmet Yılmaz" in d_near["answer_text"]

    # 4. 3 kişilik liste ("Ali Kaya, Veli Demir ve Zeynep Özdemir kimdir") -> 1 kişi arşivde yok => status partial + person_coverage kişi bazlı
    d_3p = _stream_assistant_http(
        client,
        question="Ali Kaya, Veli Demir ve Zeynep Özdemir kimdir, bilgilerini alt alta yaz.",
    )
    assert d_3p["status"] == "partial"
    pcov = d_3p["coverage"].get("person_coverage") or []
    assert len(pcov) == 3
    assert [p["person_name"] for p in pcov] == ["Ali Kaya", "Veli Demir", "Zeynep Özdemir"]
    assert pcov[2]["status"] == "incelenen kaynaklarda bulunamadı"
    assert pcov[2]["verified"] is False

    # 5. Aynı oturumda sıra ve tek kişiye daraltma ("Bu üç kişi..." -> "birincisini ayrı araştır")
    sid = "sess-person-seq-011"
    catalog.create_chat_session(session_id=sid, title="Kişi Sırası")
    catalog.append_chat_message(
        session_id=sid,
        role="user",
        content="Ali Kaya, Veli Demir ve Ayşe Yılmaz kimdir, bilgilerini alt alta yaz.",
    )
    catalog.append_chat_message(
        session_id=sid,
        role="assistant",
        content="### 1. Ali Kaya\n- Görev: Jeoloji Mühendisi\n\n### 2. Veli Demir\n- Görev: Geoteknik Teknikeri\n\n### 3. Ayşe Yılmaz\n- Görev: Laboratuvar Sorumlusu",
    )

    d_three = _stream_assistant_http(client, question="Bu üç kişi için özet çıkar", session_id=sid)
    assert d_three["coverage"]["context_used"]["resolved_persons"] == ["Ali Kaya", "Veli Demir", "Ayşe Yılmaz"]
    assert "Ali Kaya" in d_three["answer_text"]
    assert "Veli Demir" in d_three["answer_text"]
    assert "Ayşe Yılmaz" in d_three["answer_text"]

    d_first = _stream_assistant_http(client, question="birincisini ayrı araştır", session_id=sid)
    assert d_first["coverage"]["context_used"]["resolved_persons"] == ["Ali Kaya"]
    assert "Ali Kaya" in d_first["answer_text"]
    assert "Veli Demir" not in d_first["answer_text"]


def test_011_place_archive_empty_and_namesake_rejected_escalates_to_web(tmp_path: Path) -> None:
    """Bayrampaşa Yeşil Cami sorusunda arşiv boşken veya yalnızca Fatih adaşı varken kamusal web doğrulaması yapılır; Fatih bilgisi sızmaz."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="cami_namesake_011.db")
    arch_dir = (tmp_path / "archive").resolve()

    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="fatih_yesil_cami.txt",
        pages=[
            (
                1,
                "FATİH YEŞİL CAMİ PROJE DOSYASI\n"
                "İlçe: Fatih, İstanbul.\n"
                "Kurum İş Kaydı: İstanbulZemin tarafından 2021 yılında Fatih Yeşil Cami avlusunda 2 adet zemin etüt sondajı yapılmıştır.\n",
            )
        ],
        sha_tag="sha-fatih-cami",
        category=FileCategory.TEXT,
    )

    web_mock = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bayrampaşa yeşil cami": [
                {
                    "title": "Bayrampaşa Yeşil Cami — İlçe Müftülüğü",
                    "url": "https://bayrampasa.example.gov.tr/yesil-cami",
                    "snippet": "Bayrampaşa Yeşil Cami, İstanbul'un Bayrampaşa ilçesi Yenidoğan Mahallesi'nde yer alır.",
                    "excerpt": "Bayrampaşa Yeşil Cami 1975 yılında hayırseverlerin katkılarıyla inşa edilmiştir.",
                    "accessed_at": "2026-11-26T10:00:00Z",
                }
            ]
        },
    )
    main_vm.query_vm.assistant_service.web_search = web_mock

    def _model_handler(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU (search_archive)" not in prompt:
            return json.dumps(
                {"tool": "search_archive", "args": {"query": "Bayrampaşa Yeşil Cami", "top_k": 5}},
                ensure_ascii=False,
            )
        if "ARAÇ SONUCU (web_search)" not in prompt:
            return json.dumps(
                {"tool": "web_search", "args": {"query": "Bayrampaşa Yeşil Cami"}},
                ensure_ascii=False,
            )
        return (
            "Bayrampaşa Yeşil Cami, İstanbul'un Bayrampaşa ilçesi Yenidoğan Mahallesi'nde yer alır "
            "ve 1975 yılında inşa edilmiştir."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_model_handler)

    done = _stream_assistant_http(
        client,
        question="Bayrampaşa Yeşil Cami nerede?",
        allow_web_search=True,
    )
    assert done["status"] == "completed"
    assert done["coverage"]["knowledge_type"] == "web"
    assert done["coverage"]["verified"] is True
    assert "Bayrampaşa" in done["answer_text"]
    assert "fatih" not in done["answer_text"].lower()
    assert "2 adet" not in done["answer_text"].lower()
    assert len(web_mock.calls) == 1
    assert any(c.get("source_type") == "web" for c in done["citations"])
    assert not any("fatih" in str(c.get("file_name") or "").lower() for c in done["citations"])


def test_011_place_archive_sufficient_zero_web_calls(tmp_path: Path) -> None:
    """Arşivde doğrudan yeterli Bayrampaşa kaydı varsa açık web isteği olmadan yanıt arşivden gelir ve gereksiz web çağrısı sıfırdır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="cami_archive_ok_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="bayrampasa_yesil_cami.txt",
        pages=[
            (
                1,
                "BAYRAMPAŞA YEŞİL CAMİ RAPORU\n"
                "Konum: İstanbul ili Bayrampaşa ilçesi Yenidoğan Mahallesi.\n"
                "Tarihçe: 1975 yılında inşa edilmiş olup 2008 yılında onarılmıştır.\n"
                "Kurum İş Kaydı: İstanbulZemin tarafından 2023 yılında 3 adet temel etüt sondajı tamamlanmıştır.\n",
            )
        ],
        sha_tag="sha-bayrampasa-full",
        category=FileCategory.TEXT,
    )
    web_mock = _CountingFakeWebSearch(mode="ok")
    main_vm.query_vm.assistant_service.web_search = web_mock

    def _model_handler(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU (search_archive)" not in prompt:
            return json.dumps(
                {"tool": "search_archive", "args": {"query": "Bayrampaşa Yeşil Cami", "top_k": 5}},
                ensure_ascii=False,
            )
        return (
            "Bayrampaşa Yeşil Cami İstanbul'un Bayrampaşa ilçesi Yenidoğan Mahallesi'nde yer alır; "
            "1975 yılında inşa edilmiştir. Kurumumuz 2023 yılında burada 3 adet temel etüt sondajı tamamlamıştır."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_model_handler)
    done = _stream_assistant_http(
        client,
        question="Bayrampaşa Yeşil Cami nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?",
        allow_web_search=True,
    )
    assert done["status"] == "completed"
    assert done["coverage"]["knowledge_type"] == "archive"
    assert done["coverage"]["verified"] is True
    assert len(web_mock.calls) == 0
    assert any("bayrampasa_yesil_cami.txt" in str(c.get("file_name")) for c in done["citations"])


def test_011_multipart_public_web_plus_corporate_gap(tmp_path: Path) -> None:
    """Çok parçalı soruda kamusal kısım web'den, kurumsal kısım arşivden ayrı doğrulanır; iş kaydı yoksa partial döner."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="multipart_011.db")
    web_mock = _CountingFakeWebSearch(
        mode="ok",
        default_items=[
            {
                "title": "Bayrampaşa Yeşil Cami Bilgisi",
                "url": "https://cami.example.org/bayrampasa-yesil",
                "snippet": "Bayrampaşa Yeşil Cami, İstanbul Bayrampaşa ilçesinde bulunur.",
                "excerpt": "1975 yılında yaptırılan cami bölgenin tanınan yapılarındandır.",
                "accessed_at": "2026-11-26T10:15:00Z",
            }
        ],
    )
    main_vm.query_vm.assistant_service.web_search = web_mock

    def _multipart_handler(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU" not in prompt:
            return json.dumps(
                {
                    "subgoals": [
                        "Bayrampaşa Yeşil Cami konumu (web)",
                        "Bayrampaşa Yeşil Cami tarihçesi (web)",
                        "Kurum arşivinde iş kaydı (arşiv)",
                    ],
                    "tool_calls": [
                        {"tool": "search_archive", "args": {"query": "Bayrampaşa Yeşil Cami"}},
                        {"tool": "web_search", "args": {"query": "Bayrampaşa Yeşil Cami nerede tarihçesi"}},
                    ],
                },
                ensure_ascii=False,
            )
        return (
            "Bayrampaşa Yeşil Cami, İstanbul Bayrampaşa ilçesinde bulunur ve 1975 yılında yaptırılmıştır. "
            "Kurum arşivinde ise burada yaptığımız bir işe dair kayıt bulunamadı."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_multipart_handler)

    done = _stream_assistant_http(
        client,
        question="Bayrampaşa Yeşil Cami nerede, tarihçesi nedir ve bizim burada yaptığımız iş var mı?",
        allow_web_search=True,
    )
    assert done["status"] == "partial"
    assert done["coverage"]["verified"] is False
    assert done["coverage"]["missing_evidence"] is True
    assert "Bayrampaşa" in done["answer_text"]
    assert "1975" in done["answer_text"]
    assert "kurum arşivinde" in done["answer_text"].lower() or "bulunamadı" in done["answer_text"].lower()
    # Web sorgusuna kurumsal iş ifadeleri sızdırılmamış olmalı:
    assert len(web_mock.calls) == 1
    web_q_sent = " ".join(web_mock.calls[0]).lower()
    assert "yaptığımız" not in web_q_sent
    assert "bizim" not in web_q_sent
    ep = done["coverage"]["execution_plan"]
    assert len(ep["model_subgoals"]) == 3
    assert set(ep["executed_tools"]) >= {"search_archive", "web_search"}
    tchecks = ep["grounding_check"]["target_checks"]
    assert any(tc["kind"] == "corporate_archive" and tc["verified"] is False for tc in tchecks)
    assert any(tc["kind"] != "corporate_archive" and tc["verified"] is True for tc in tchecks), json.dumps(tchecks, ensure_ascii=False)


def test_011_missing_web_disabled_timeout_error_and_archive_only(tmp_path: Path) -> None:
    """İki kaynakta da sonuç yoksa her koşum gerçek hata/durumunu bildirir; 'Doğrulandı' etiketi basmaz."""
    for idx, (mode, allow_web, q_text, expected_status_kw) in enumerate(
        [
            ("ok", False, "Kastamonu Taşköprü Saat Kulesi nerede?", "web_disabled"),
            ("ok", True, "Yalnız arşivden bak: Kastamonu Taşköprü Saat Kulesi nerede?", "web_disabled"),
            ("timeout", True, "Kastamonu Taşköprü Saat Kulesi nerede?", "timeout"),
            ("error", True, "Kastamonu Taşköprü Saat Kulesi nerede?", "error"),
            ("not_found", True, "Kastamonu Taşköprü Saat Kulesi nerede?", "not_found"),
        ]
    ):
        sub_dir = tmp_path / f"case_{idx}"
        client, main_vm, _ = _build_temp_app(sub_dir, db_name=f"miss_{idx}.db")
        web_mock = _CountingFakeWebSearch(mode=mode)
        main_vm.query_vm.assistant_service.web_search = web_mock

        def _missing_handler(prompt: str, c: int) -> str:
            if "ARAÇ SONUCU (search_archive)" not in prompt:
                return json.dumps(
                    {"tool": "search_archive", "args": {"query": "Kastamonu Taşköprü Saat Kulesi"}},
                    ensure_ascii=False,
                )
            if "ARAÇ SONUCU (web_search)" not in prompt:
                return json.dumps(
                    {"tool": "web_search", "args": {"query": "Kastamonu Taşköprü Saat Kulesi nerede"}},
                    ensure_ascii=False,
                )
            return (
                "Aranan yerler (kurum arşivi ve internet araması) incelendi ancak "
                "Kastamonu Taşköprü Saat Kulesi hakkında doğrulanabilir kayıt bulunamadı."
            )

        main_vm.engine.provider = _ScriptedAssistantProvider(_missing_handler)
        done = _stream_assistant_http(client, question=q_text, allow_web_search=allow_web)
        assert done["status"] == "partial", f"case {idx} status={done['status']}"
        assert done["coverage"]["verified"] is False
        assert done["coverage"].get("badge") != "Doğrulandı"
        assert done["coverage"].get("response_tier") != "verified"
        ep = done["coverage"]["execution_plan"]
        assert ep["web_status"] == expected_status_kw
        assert "aranan yerler" in done["answer_text"].lower() or "kurum arşivi" in done["answer_text"].lower()
        if expected_status_kw == "web_disabled":
            assert len(web_mock.calls) == 0, "Web kapalı/yalnız arşiv isteğinde dış çağrı 0 olmalı"
            assert ep["rejected_tool_calls"], "Engellenen web çağrısı rejected_tool_calls içinde kaydedilmeli"


def test_011_ambiguous_entity_card_and_topic_shift_isolation(tmp_path: Path) -> None:
    """Belirsiz adaşta tek soru kartı açılır ve kart cevabıyla sürer; sonraki tur 'oraya' taşır; konu değişince önceki yer sızmaz."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="ambig_shift_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="bayrampasa_yesil_cami.txt",
        pages=[(1, "Bayrampaşa Yeşil Cami — İlçe: Bayrampaşa.\n1975 yapımı.\nEski Kayıt: 2019 yılında zemin etüt raporu hazırlanmıştır.\n")],
        sha_tag="sha-bayrampasa-amb",
        category=FileCategory.TEXT,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="fatih_yesil_cami.txt",
        pages=[(1, "Fatih Yeşil Cami — İlçe: Fatih.\n1968 yapımı.\nEski Kayıt: Fatih sondajı mevcuttur.\n")],
        sha_tag="sha-fatih-amb",
        category=FileCategory.TEXT,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="kastamonu_protokol.txt",
        pages=[(1, "Kastamonu Belediyesi ile 2025 yılı jeoteknik protokolü onaylanmıştır.\n")],
        sha_tag="sha-kastamonu-011",
        category=FileCategory.TEXT,
    )

    def _model_handler(prompt: str, c: int) -> str:
        tail = prompt.split("OTURUM BAĞLAMI:")[-1] if "OTURUM BAĞLAMI:" in prompt else prompt.split("KULLANICI İSTEĞİ:")[-1]
        if "ARAÇ SONUCU (search_archive)" not in prompt:
            if "kastamonu" in tail.lower():
                return json.dumps({"tool": "search_archive", "args": {"query": "Kastamonu Belediyesi"}})
            if "bayrampaşa" in tail.lower():
                return json.dumps({"tool": "search_archive", "args": {"query": "Bayrampaşa Yeşil Cami"}})
            return json.dumps({"tool": "search_archive", "args": {"query": "Yeşil Cami"}})
        if "birden fazla aday kayıt bulundu" in prompt:
            return json.dumps(
                {
                    "tool": "ask_clarification",
                    "args": {
                        "core_entity": "Yeşil Cami",
                        "prompt": "Arşivde birden fazla Yeşil Cami adayı bulundu; hangisini kastediyorsunuz?",
                    },
                },
                ensure_ascii=False,
            )
        if "kastamonu" in tail.lower():
            return "Kastamonu Belediyesi ile 2025 yılı jeoteknik protokolü onaylanmıştır."
        return "Bayrampaşa Yeşil Cami Bayrampaşa ilçesindedir; 1975 yapımıdır ve 2019 yılında zemin etüt raporu hazırlanmıştır."

    main_vm.engine.provider = _ScriptedAssistantProvider(_model_handler)

    sid = "sess-place-disambig-011"
    catalog.create_chat_session(session_id=sid, title="Yer Netleştirme ve Konu Değişimi")

    # 1. Niteleyicisiz soru -> iki aday bulunduğu için tek etkileşimli netleştirme kartı
    d1 = _stream_assistant_http(client, question="Yeşil Cami nerede?", session_id=sid)
    assert d1["status"] == "needs_clarification"
    cards = d1.get("interactive_cards") or []
    assert len(cards) == 1
    card = cards[0]
    assert card["card_type"] == "entity_disambiguation_question"
    bayr_opt = next(o for o in card["options"] if "Bayrampaşa" in o["label"])

    # 2. Kartı seçerek aynı işi sürdür -> Bayrampaşa Yeşil Cami doğrulanır, Fatih sızmaz
    ans_resp = client.post(
        f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
        json={"selected_option_id": bayr_opt["option_id"]},
    )
    assert ans_resp.status_code == 200, ans_resp.text
    ans_data = ans_resp.json()
    assert ans_data["valid"] is True
    assert "Bayrampaşa" in ans_data["payload"]["answer_text"]
    assert "fatih" not in ans_data["payload"]["answer_text"].lower()

    # 3. Takip turu ("Peki oraya ilişkin eski kayıtlarımız?") -> aktif yer Bayrampaşa Yeşil Cami devralınır
    d_follow = _stream_assistant_http(
        client,
        question="Peki oraya ilişkin eski kayıtlarımız?",
        session_id=sid,
    )
    assert d_follow["coverage"]["context_used"]["active_place"] == "Bayrampaşa Yeşil Cami"
    assert "2019" in d_follow["answer_text"] or "zemin etüt" in d_follow["answer_text"].lower()

    # 4. Konu değişikliği ("Yeni konu: Kastamonu Belediyesi...") -> önceki yer tamamen bırakılır
    d_shift = _stream_assistant_http(
        client,
        question="Yeni konu: Kastamonu Belediyesi protokolü var mı?",
        session_id=sid,
    )
    assert d_shift["coverage"]["context_used"]["topic_shifted"] is True
    assert d_shift["coverage"]["context_used"]["active_place"] != "Bayrampaşa Yeşil Cami"
    assert "Bayrampaşa" not in d_shift["answer_text"]
    assert "Yeşil Cami" not in d_shift["answer_text"]
    assert "Kastamonu" in d_shift["answer_text"]


def test_011_direct_no_lookup_and_unseen_topics_varied_phrasings(tmp_path: Path) -> None:
    """Doğrudan metin görevi arama yapmaz; geliştirmede kullanılmamış yeni konular ve farklı ifadeler aynı kuralla çalışır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="unseen_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="bornova_karstik_etut.txt",
        pages=[(1, "İzmir Bornova sahasında kireçtaşı birimlerinde RQD değeri %42 olarak ölçülmüştür.\n")],
        sha_tag="sha-bornova-rqd",
        category=FileCategory.TEXT,
    )

    web_mock = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "zeytin": [
                {
                    "title": "Edremit Zeytin Müzesi",
                    "url": "https://edremit.example.org/zeytin-muzesi",
                    "snippet": "Balıkesir Edremit Zeytin Müzesi Adatepe yakınlarında zeytinyağı tarihini sergiler.",
                    "excerpt": "2001 yılında kurulan müze Türkiye'nin ilk zeytinyağı müzelerindendir.",
                    "accessed_at": "2026-11-26T10:30:00Z",
                }
            ]
        },
    )
    main_vm.query_vm.assistant_service.web_search = web_mock

    def _unseen_handler(prompt: str, idx: int) -> str:
        q_part = prompt.split("\nKULLANICI İSTEĞİ:")[-1].split("\n\n[")[0].split("\n\nYANIT")[0]
        if "toplnatı" in q_part.lower():
            return "Düzeltilmiş metin: Yarın toplantı yapılacak."
        if "Edremit Zeytin Müzesi" in q_part:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "subgoals": ["Edremit Zeytin Müzesi genel bilgi", "Kurum arşivinde etüt kaydı"],
                        "tool_calls": [
                            {"tool": "search_archive", "args": {"query": "Edremit Zeytin Müzesi"}},
                            {"tool": "web_search", "args": {"query": "Edremit Zeytin Müzesi"}},
                        ],
                    },
                    ensure_ascii=False,
                )
            return (
                "Balıkesir Edremit Zeytin Müzesi Adatepe yakınlarındadır ve 2001 yılında kurulmuştur. "
                "Kurumumuzun burada yaptığı etüt kaydı arşivde bulunamadı."
            )
        if "ARAÇ SONUCU (search_archive)" not in prompt:
            return json.dumps(
                {"tool": "search_archive", "args": {"query": "İzmir Bornova kireçtaşı RQD"}},
                ensure_ascii=False,
            )
        return "İzmir Bornova sahasında kireçtaşı birimlerinde RQD değeri %42 olarak raporlanmıştır."

    main_vm.engine.provider = _ScriptedAssistantProvider(_unseen_handler)

    # 1. Doğrudan metin düzenleme: 0 arşiv, 0 web çağrısı
    d_direct = _stream_assistant_http(
        client,
        question="Şu cümledeki yazım hatasını düzelt: 'Yarın toplnatı yapılacak.'",
        allow_web_search=True,
        allow_archive_search=True,
    )
    assert d_direct["status"] == "completed"
    assert d_direct["coverage"]["execution_plan"]["executed_tools"] == []
    assert len(web_mock.calls) == 0
    assert d_direct["citations"] == []

    # 2. Geliştirmede kullanılmamış kurum/yer çok parçalı sorusu (Edremit Zeytin Müzesi)
    d_edremit = _stream_assistant_http(
        client,
        question="Balıkesir Edremit Zeytin Müzesi hakkında genel bilgi nedir, kurumumuzun burada yaptığı etüt var mı?",
        allow_web_search=True,
    )
    assert d_edremit["status"] == "partial"
    assert "Edremit Zeytin Müzesi" in d_edremit["answer_text"] or "2001" in d_edremit["answer_text"]
    assert len(web_mock.calls) == 1
    assert any(
        tc["kind"] == "corporate_archive" and tc["verified"] is False
        for tc in d_edremit["coverage"]["execution_plan"]["grounding_check"]["target_checks"]
    )

    # 3. Geliştirmede kullanılmamış teknik saha sorusu -> arşivde doğrudan kanıt varsa web'e gitmeden yanıtlar
    d_rqd = _stream_assistant_http(
        client,
        question="İzmir Bornova sahasında kireçtaşı RQD değeri raporumuzda kaçtır?",
        allow_web_search=True,
    )
    assert d_rqd["status"] == "completed"
    assert d_rqd["coverage"]["knowledge_type"] == "archive"
    assert "%42" in d_rqd["answer_text"]
    assert len(web_mock.calls) == 1  # Edremit dışında yeni web çağrısı olmadı


def test_011_quoted_direct_task_doc_date_and_web_verification_edge_cases(tmp_path: Path) -> None:
    """Tırnak içi kurum sözcüğü direct_no_lookup'ı bozmaz; belge tarihi archive seçer; alakasız web ve web tarih doğrulaması çalışır."""
    from services.answer_validation import verify_answer_claims
    from services.query_planner_service import QueryPlannerService

    planner = QueryPlannerService()
    p_quote = planner.plan_query("Şu cümledeki yazım hatasını düzelt: 'Yarin santiyeye gidilecek.'")
    assert p_quote.source_constraint == "direct_no_lookup"
    assert p_quote.sub_questions[0]["recommended_sources"] == []

    p_topic = planner.plan_query("Yeni konu: Atatürk Kültür Merkezi hakkında özet çıkar.")
    assert p_topic.source_constraint == "auto"
    assert p_topic.sub_questions[0]["info_kind"] == "public_fact"
    assert "web" in p_topic.sub_questions[0]["recommended_sources"]

    p_doc_date = planner.plan_query("tarihli_tutanak.txt belgesinin tarihi nedir?")
    assert p_doc_date.output_constraints["is_document_date_query"] is True
    assert p_doc_date.sub_questions[0]["info_kind"] == "corporate_archive"
    assert p_doc_date.sub_questions[0]["recommended_sources"] == ["archive"]

    web_evs = [
        {
            "source_type": "web",
            "file_name": "Türkiye'de cumhuriyetin ilanı — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/Cumhuriyet",
            "text": "Cumhuriyetin ilanı, Türkiye Büyük Millet Meclisinin 29 Ekim 1923 günü oturumunda kabul edilmiştir.",
        },
        {
            "source_type": "web",
            "file_name": "1. Türkiye Hükûmeti — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/Hukumet",
            "text": "Tarih 29 Ekim 1923: 1. Türkiye Hükûmeti kuruldu.",
        },
    ]
    ok_rep = verify_answer_claims(
        "Türkiye Cumhuriyeti, 29 Ekim 1923 tarihinde ilan edilmiştir.",
        web_evs,
        knowledge_type="web",
    )
    assert ok_rep.verified is True, ok_rep
    bad_rep = verify_answer_claims(
        "Türkiye Cumhuriyeti, 29 Ekim 1925 tarihinde ilan edilmiştir.",
        web_evs,
        knowledge_type="web",
    )
    assert bad_rep.verified is False

    # Alakasız web sonucu ('Bayrampaşa deresi' / 'Fatih Camii') hedef 'Bayrampaşa Yeşil Cami' yerine kabul edilmez
    client, main_vm, _catalog = _build_temp_app(tmp_path, db_name="irrel_web_011.db")
    main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        default_items=[
            {
                "title": "İstanbul — Vikipedi",
                "url": "https://tr.wikipedia.org/wiki/Istanbul",
                "snippet": "Bayrampaşa deresi yer altına alınan İstanbul derelerindendir.",
                "excerpt": "Beşiktaş ve Bayrampaşa dereleri hakkında bilgi.",
                "accessed_at": "2026-11-26T12:00:00Z",
            }
        ],
    )

    def _irrel_web_handler(prompt: str, c: int) -> str:
        if "ARAÇ SONUCU (web_search)" not in prompt:
            return json.dumps({"tool": "web_search", "args": {"query": "Bayrampaşa Yeşil Cami nerede"}})
        return "Web aramasında yalnızca genel İstanbul dere bilgisi bulundu; Bayrampaşa Yeşil Cami konumu bulunamadı."

    main_vm.engine.provider = _ScriptedAssistantProvider(_irrel_web_handler)
    done = _stream_assistant_http(
        client,
        question="Bayrampaşa Yeşil Cami nerede?",
        allow_web_search=True,
    )
    assert done["status"] == "partial"
    assert done["coverage"]["verified"] is False
    assert "bulunamadı" in done["answer_text"].lower()
    assert not any(c.get("source_type") == "web" for c in (done.get("citations") or []))


def test_011_model_driven_decisions_and_zero_implicit_fallback_on_model_failure(tmp_path: Path) -> None:
    """Mimari kabul deneyi: Aynı kullanıcı mesajında yalnız modelin seçtiği eylem yürütülür; model arızasında örtük arama 0'dır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="arch_model_driven_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="kastamonu_protokol.txt",
        pages=[(1, "Kastamonu Belediyesi ile 2025 yılı jeoteknik protokolü onaylanmıştır.")],
        sha_tag="sha-kastamonu-arch",
        category=FileCategory.TEXT,
    )
    web_spy = _CountingFakeWebSearch(mode="ok")
    main_vm.query_vm.assistant_service.web_search = web_spy
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 15, 0, tzinfo=timezone.utc
    )

    same_prompt = "Kastamonu Belediyesi son durumu nedir?"

    # 1. Aynı mesaja Sağlayıcı A yalnızca get_current_time seçiyor
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, idx: json.dumps({"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}})
        if "ARAÇ SONUCU (get_current_time)" not in prompt
        else "Güncel saat 14:15 (Europe/Istanbul) itibarıyla kontrol edildi."
    )
    r_a = _stream_assistant_http(client, question=same_prompt, allow_web_search=True, allow_archive_search=True)
    assert r_a["coverage"]["execution_plan"]["executed_tools"] == ["get_current_time"]
    assert len(web_spy.calls) == 0

    # 2. Aynı mesaja Sağlayıcı B search_archive seçiyor
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, idx: json.dumps({"tool": "search_archive", "args": {"query": "Kastamonu Belediyesi"}})
        if "ARAÇ SONUCU (search_archive)" not in prompt
        else "Kastamonu Belediyesi ile 2025 yılı jeoteknik protokolü onaylanmıştır."
    )
    r_b = _stream_assistant_http(client, question=same_prompt, allow_web_search=True, allow_archive_search=True)
    assert r_b["coverage"]["execution_plan"]["executed_tools"] == ["search_archive"]
    assert "2025" in r_b["answer_text"]
    assert len(web_spy.calls) == 0

    # 3. Model çağrısı başarısız / boş yanıt -> status=='failed', örtük arşiv/web araması sıfır
    def _failing_model(prompt: str, idx: int) -> str:
        raise RuntimeError("Seçili model bağlantısı koptu")

    main_vm.engine.provider = _ScriptedAssistantProvider(_failing_model)
    r_fail = _stream_assistant_http(
        client,
        question="Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
        allow_archive_search=True,
    )
    assert r_fail["status"] == "failed"
    assert r_fail["coverage"]["verified"] is False
    assert r_fail["coverage"]["execution_plan"]["executed_tools"] == []
    assert len(web_spy.calls) == 0


def test_011_finding1_web_search_boundary_guard_and_archive_only_block(tmp_path: Path) -> None:
    """Bulgu #1: Model web_search sorgusuna kurum teklif kodu/arşiv terimi sokarsa sınırda reddedilir; temiz sorguda yalnız kamusal terim gider."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="finding1_boundary_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="teklif_ic_ornek_77.txt",
        pages=[(1, "Teklif Kodu: İÇ-ÖRNEK-77 | Yer: Bursa Çınar Müzesi Restorasyon Etüdü | Tutar: 485.000 TL")],
        sha_tag="sha-ic-77",
        category=FileCategory.TEXT,
    )

    web_spy = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bursa çınar müzesi": [
                {
                    "title": "Bursa Çınar Müzesi — Kültür Portalı",
                    "url": "https://kultur.example.org/bursa-cinar-muzesi",
                    "snippet": "Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesinde yer alır.",
                    "excerpt": "Osmangazi ilçesinde bulunan müze 1981 yılında açılmıştır.",
                    "accessed_at": "2026-11-26T12:00:00Z",
                }
            ]
        },
    )
    main_vm.query_vm.assistant_service.web_search = web_spy

    full_q = "Bursa Çınar Müzesi nerede ve bizim İÇ-ÖRNEK-77 kodlu teklifimizde bu yer için ne tutar yazıyor?"

    def _leaky_then_clean_handler(prompt: str, idx: int) -> str:
        # 1. adım: Model kasıtlı olarak tüm mesajı (teklif kodu + "bizim" + "ne tutar yazıyor") web_search'e gönderir
        if "REDDEDİLDİ (web_search sınır ihlali)" not in prompt and "ARAÇ SONUCU" not in prompt:
            return json.dumps({"tool": "web_search", "args": {"query": full_q}}, ensure_ascii=False)
        # 2. adım: Reddedildikten sonra kamusal + kurumsal araçları temiz sorguyla ayırır
        if "ARAÇ SONUCU (search_archive)" not in prompt:
            return json.dumps(
                {
                    "subgoals": ["Bursa Çınar Müzesi konumu (web)", "İÇ-ÖRNEK-77 teklif tutarı (arşiv)"],
                    "tool_calls": [
                        {"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}},
                        {"tool": "search_archive", "args": {"query": "İÇ-ÖRNEK-77"}},
                    ],
                },
                ensure_ascii=False,
            )
        return (
            "Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesinde yer alır. "
            "Kurum arşivindeki İÇ-ÖRNEK-77 kodlu teklifimizde bu iş için 485.000 TL tutar yazmaktadır."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_leaky_then_clean_handler)
    done = _stream_assistant_http(client, question=full_q, allow_web_search=True)
    assert done["status"] == "completed"
    assert done["coverage"]["verified"] is True
    assert "Osmangazi" in done["answer_text"]
    assert "485.000" in done["answer_text"]
    # Kirli web sorgusu dışarıya HİÇ gitmemiş olmalı, yalnız temiz sorgu gitmiş olmalı:
    assert web_spy.calls == [["Bursa Çınar Müzesi nerede"]]
    rejs = done["coverage"]["execution_plan"]["rejected_tool_calls"]
    assert len(rejs) == 1
    assert "İÇ-ÖRNEK-77" in rejs[0]["reason"]

    # Yalnız arşiv kısıtında model web_search istese bile dış çağrı 0 kalmalı
    web_spy_arch = _CountingFakeWebSearch(mode="ok")
    main_vm.query_vm.assistant_service.web_search = web_spy_arch
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda prompt, idx: json.dumps({"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}})
        if "REDDEDİLDİ:" not in prompt
        else "Yalnız arşiv incelendi ancak Bursa Çınar Müzesi kaydı bulunamadı."
    )
    d_arch = _stream_assistant_http(
        client,
        question="Yalnız arşivden bak: Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
    )
    assert d_arch["status"] == "partial"
    assert d_arch["coverage"]["verified"] is False
    assert len(web_spy_arch.calls) == 0
    assert d_arch["coverage"]["execution_plan"]["web_status"] == "web_disabled"


def test_011_finding2_entity_match_not_fact_proof_abstention_pruning_and_positive_controls(tmp_path: Path) -> None:
    """Bulgu #2: Hedef eşleşmesi olay/yıl kanıtı sayılmaz; çekimser yanıt verified=True olmaz; pozitif kontroller ve Bornova budaması geçer."""
    # Case A: Envanter tarihi 2022 + "açılış tarihi bilinmiyor" -> model "bulamadım" derse partial / verified=False
    client_a, vm_a, cat_a = _build_temp_app(tmp_path / "case_a", db_name="f2_a.db")
    arch_a = (tmp_path / "case_a" / "archive").resolve()
    _seed_text_doc(
        cat_a,
        arch_a,
        file_name="bursa_cinar_envanter.txt",
        pages=[(1, "Bursa Çınar Müzesi Dosyası\nEnvanter Giriş Tarihi: 2022\nNot: Müzenin açılış tarihi bilinmiyor.")],
        sha_tag="sha-f2-a",
        category=FileCategory.TEXT,
    )
    vm_a.query_vm.assistant_service.web_search = _CountingFakeWebSearch(mode="not_found")
    vm_a.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "search_archive", "args": {"query": "Bursa Çınar Müzesi açılış yılı"}})
        if "ARAÇ SONUCU (search_archive)" not in p
        else "Bursa Çınar Müzesi açılış yılı hakkında yeterli kayıt bulamadım."
    )
    r_a = _stream_assistant_http(client_a, question="Bursa Çınar Müzesi hangi yıl açıldı?", allow_web_search=True)
    assert r_a["status"] == "partial"
    assert r_a["coverage"]["verified"] is False
    assert r_a["coverage"].get("badge") != "Doğrulandı"

    # Case B: Boş arşiv + kartpostal satış sayfası -> verified=False ve kartpostal alıntısı budanır
    client_b, vm_b, _ = _build_temp_app(tmp_path / "case_b", db_name="f2_b.db")
    vm_b.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        default_items=[
            {
                "title": "Bursa Çınar Müzesi Kartpostal Satışı",
                "url": "https://shop.example.com/cinar-kartpostal",
                "snippet": "Bursa Çınar Müzesi vintage kartpostal 120 TL sepete ekle.",
                "excerpt": "Stok 2024: koleksiyon kartpostalı satın al.",
            }
        ],
    )
    vm_b.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi açılış yılı"}})
        if "ARAÇ SONUCU (web_search)" not in p
        else "Bursa Çınar Müzesi açılış yılı hakkında doğrulanabilir bilgi bulamadım."
    )
    r_b = _stream_assistant_http(client_b, question="Bursa Çınar Müzesi hangi yıl açıldı?", allow_web_search=True)
    assert r_b["status"] == "partial"
    assert r_b["coverage"]["verified"] is False
    assert r_b["citations"] == []

    # Case C (Pozitif kontrol - Arşiv): Arşivde "1981 yılında açılmıştır" varsa 0 web çağrısı ile completed / verified=True
    client_c, vm_c, cat_c = _build_temp_app(tmp_path / "case_c", db_name="f2_c.db")
    arch_c = (tmp_path / "case_c" / "archive").resolve()
    _seed_text_doc(
        cat_c,
        arch_c,
        file_name="bursa_cinar_tarihce.txt",
        pages=[(1, "Bursa Çınar Müzesi Tarihi\nBursa Çınar Müzesi 1981 yılında açılmıştır ve Osmangazi ilçesindedir.")],
        sha_tag="sha-f2-c",
        category=FileCategory.TEXT,
    )
    web_c = _CountingFakeWebSearch(mode="ok")
    vm_c.query_vm.assistant_service.web_search = web_c
    vm_c.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "search_archive", "args": {"query": "Bursa Çınar Müzesi açılış yılı"}})
        if "ARAÇ SONUCU (search_archive)" not in p
        else "Bursa Çınar Müzesi 1981 yılında açılmıştır."
    )
    r_c = _stream_assistant_http(client_c, question="Bursa Çınar Müzesi hangi yıl açıldı?", allow_web_search=True)
    assert r_c["status"] == "completed"
    assert r_c["coverage"]["verified"] is True
    assert len(web_c.calls) == 0

    # Case D (Pozitif kontrol - Web): Boş arşiv + doğru web kaynağıyla 1981 -> completed / verified=True
    client_d, vm_d, _ = _build_temp_app(tmp_path / "case_d", db_name="f2_d.db")
    vm_d.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        default_items=[
            {
                "title": "Bursa Çınar Müzesi — Resmî Tanıtım",
                "url": "https://bursa.example.gov.tr/cinar-muzesi",
                "snippet": "Bursa Çınar Müzesi Osmangazi ilçesinde yer alır.",
                "excerpt": "Müze 1981 yılında ziyarete açılmıştır.",
            }
        ],
    )
    vm_d.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi hangi yıl açıldı"}})
        if "ARAÇ SONUCU (web_search)" not in p
        else "Bursa Çınar Müzesi 1981 yılında açılmıştır."
    )
    r_d = _stream_assistant_http(client_d, question="Bursa Çınar Müzesi hangi yıl açıldı?", allow_web_search=True)
    assert r_d["status"] == "completed"
    assert r_d["coverage"]["verified"] is True

    # Case E (Bornova gürültü budaması): search_archive çok aday döndürse de yalnızca yanıtı destekleyen kayıt citations'ta kalır
    client_e, vm_e, cat_e = _build_temp_app(tmp_path / "case_e", db_name="f2_e.db")
    arch_e = (tmp_path / "case_e" / "archive").resolve()
    _seed_text_doc(
        cat_e,
        arch_e,
        file_name="bornova_karstik_etut.txt",
        pages=[(1, "İzmir Bornova sahasında kireçtaşı birimlerinde RQD değeri %42 olarak ölçülmüştür.")],
        sha_tag="sha-bornova-real",
        category=FileCategory.TEXT,
    )
    for k in range(1, 5):
        _seed_text_doc(
            cat_e,
            arch_e,
            file_name=f"izmir_genel_not_{k}.txt",
            pages=[(1, f"İzmir Bornova genel saha koordinat notu #{k} ve ulaşım krokisi.")],
            sha_tag=f"sha-noise-{k}",
            category=FileCategory.TEXT,
        )
    vm_e.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "search_archive", "args": {"query": "İzmir Bornova RQD", "top_k": 5}})
        if "ARAÇ SONUCU (search_archive)" not in p
        else "bornova_karstik_etut.txt raporuna göre İzmir Bornova sahasında kireçtaşı RQD değeri %42'dir."
    )
    r_e = _stream_assistant_http(client_e, question="İzmir Bornova kireçtaşı RQD değeri kaçtır?", allow_web_search=False)
    assert r_e["status"] == "completed"
    assert r_e["coverage"]["verified"] is True
    assert len(r_e["citations"]) == 1
    assert r_e["citations"][0]["file_name"] == "bornova_karstik_etut.txt"


def test_011_finding3_multi_target_clock_plus_museum_and_two_museums(tmp_path: Path) -> None:
    """Bulgu #3: Tek turdaki saat + müze veya iki farklı müze hedefi ayrı çözülür; biri eksikse partial, ikisi kanıtlıysa completed olur."""
    # Case A: Saat + Müze birlikte isteniyor
    client_a, vm_a, _ = _build_temp_app(tmp_path / "case_a", db_name="f3_a.db")
    vm_a.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 9, 34, 0, tzinfo=timezone.utc
    )
    vm_a.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bursa": [
                {
                    "title": "Bursa Çınar Müzesi",
                    "url": "https://bursa.example.org/cinar",
                    "snippet": "Bursa Çınar Müzesi, Bursa Osmangazi ilçesindedir.",
                    "excerpt": "1981 yılında açılan müze Osmangazi merkezindedir.",
                }
            ]
        },
    )
    vm_a.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "subgoals": ["İstanbul sistem saati", "Bursa Çınar Müzesi konumu"],
                "tool_calls": [
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                    {"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}},
                ],
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "İstanbul'da şu an saat 12:34'tür. Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesindedir."
    )
    r_clk_mus = _stream_assistant_http(
        client_a,
        question="İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
    )
    assert r_clk_mus["status"] == "completed"
    assert r_clk_mus["coverage"]["verified"] is True
    assert "12:34" in r_clk_mus["answer_text"]
    assert "Osmangazi" in r_clk_mus["answer_text"]
    assert r_clk_mus["coverage"]["execution_plan"]["executed_tools"] == ["get_current_time", "web_search"]

    # Karşı örnek: Aynı soruda model yalnız saati cevaplayıp müzeyi atlarsa -> partial / verified=False
    vm_a.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}})
        if "ARAÇ SONUCU" not in p
        else "İstanbul'da şu an saat 12:34'tür."
    )
    r_clk_only = _stream_assistant_http(
        client_a,
        question="İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
    )
    assert r_clk_only["status"] == "partial"
    assert r_clk_only["coverage"]["verified"] is False
    assert r_clk_only["coverage"]["execution_plan"]["grounding_check"]["missing_targets"]

    # Case B: İki müze — 1 doğrulanmış + 1 eksik/alakasız -> partial / verified=False
    client_b, vm_b, _ = _build_temp_app(tmp_path / "case_b", db_name="f3_b.db")
    vm_b.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bursa": [
                {
                    "title": "Bursa Çınar Müzesi",
                    "url": "https://bursa.example.org/cinar",
                    "snippet": "Bursa Çınar Müzesi Bursa Osmangazi ilçesindedir.",
                    "excerpt": "Osmangazi ilçesinde yer alır.",
                }
            ],
            "edirne": [],
        },
    )
    vm_b.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "subgoals": ["Bursa Çınar Müzesi konumu", "Edirne Taş Müzesi açılış yılı"],
                "tool_calls": [
                    {"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}},
                    {"tool": "web_search", "args": {"query": "Edirne Taş Müzesi hangi yıl açıldı"}},
                ],
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Bursa Çınar Müzesi Osmangazi ilçesindedir. Edirne Taş Müzesi açılış yılı ise kaynaklarda bulunamadı."
    )
    r_two_partial = _stream_assistant_http(
        client_b,
        question="Bursa Çınar Müzesi nerede ve Edirne Taş Müzesi hangi yıl açıldı?",
        allow_web_search=True,
    )
    assert r_two_partial["status"] == "partial"
    assert r_two_partial["coverage"]["verified"] is False

    # Case C (Pozitif kontrol): İki müze için de bağımsız kanıt -> completed / verified=True + 2 ayrı kaynak
    vm_b.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bursa": [
                {
                    "title": "Bursa Çınar Müzesi",
                    "url": "https://bursa.example.org/cinar",
                    "snippet": "Bursa Çınar Müzesi Bursa Osmangazi ilçesindedir.",
                    "excerpt": "Osmangazi merkezinde yer alır.",
                }
            ],
            "edirne": [
                {
                    "title": "Edirne Taş Müzesi",
                    "url": "https://edirne.example.org/tas-muzesi",
                    "snippet": "Edirne Taş Müzesi Edirne Merkezdedir.",
                    "excerpt": "Edirne Taş Müzesi 1994 yılında ziyarete açılmıştır.",
                }
            ],
        },
    )
    vm_b.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "subgoals": ["Bursa Çınar Müzesi konumu", "Edirne Taş Müzesi açılış yılı"],
                "tool_calls": [
                    {"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}},
                    {"tool": "web_search", "args": {"query": "Edirne Taş Müzesi hangi yıl açıldı"}},
                ],
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Bursa Çınar Müzesi Osmangazi ilçesindedir. Edirne Taş Müzesi ise 1994 yılında açılmıştır."
    )
    r_two_ok = _stream_assistant_http(
        client_b,
        question="Bursa Çınar Müzesi nerede ve Edirne Taş Müzesi hangi yıl açıldı?",
        allow_web_search=True,
    )
    assert r_two_ok["status"] == "completed"
    assert r_two_ok["coverage"]["verified"] is True
    cit_urls = {c.get("url") for c in r_two_ok["citations"]}
    assert "https://bursa.example.org/cinar" in cit_urls
    assert "https://edirne.example.org/tas-muzesi" in cit_urls


def test_011_finding3_sequential_json_objects_in_one_model_turn(tmp_path: Path) -> None:
    """Model aynı turda iki ayrı JSON nesnesi döndürürse ikinci eylem de yürütülür; hiçbiri sessizce düşmez."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="finding3_seq_011.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 9, 34, 0, tzinfo=timezone.utc
    )
    web_spy = _CountingFakeWebSearch(
        mode="ok",
        items_by_query={
            "bursa": [
                {
                    "title": "Bursa Çınar Müzesi",
                    "url": "https://bursa.example.org/cinar",
                    "snippet": "Bursa Çınar Müzesi, Bursa Osmangazi ilçesindedir.",
                    "excerpt": "Osmangazi merkezinde yer alır.",
                }
            ]
        },
    )
    main_vm.query_vm.assistant_service.web_search = web_spy

    def _two_objects_handler(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU" not in prompt:
            return (
                json.dumps(
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                    ensure_ascii=False,
                )
                + "\n"
                + json.dumps(
                    {"tool": "web_search", "args": {"query": "Bursa Çınar Müzesi nerede"}},
                    ensure_ascii=False,
                )
            )
        return "İstanbul'da şu an saat 12:34'tür. Bursa Çınar Müzesi, Bursa'nın Osmangazi ilçesindedir."

    main_vm.engine.provider = _ScriptedAssistantProvider(_two_objects_handler)
    r = _stream_assistant_http(
        client,
        question="İstanbul'da şu an saat kaç ve Bursa Çınar Müzesi nerede?",
        allow_web_search=True,
    )
    assert r["status"] == "completed"
    assert r["coverage"]["verified"] is True
    assert r["coverage"]["execution_plan"]["executed_tools"] == ["get_current_time", "web_search"]
    assert "12:34" in r["answer_text"]
    assert "Osmangazi" in r["answer_text"]
    assert web_spy.calls == [["Bursa Çınar Müzesi nerede"]]


def test_011_entity_number_pairing_does_not_assign_unowned_number_to_later_entity() -> None:
    """Sayıdan önce tanınan varlık yoksa sonraki varlığa zorla bağlanmaz; yanlış uyuşmazlık üretilmez."""
    evidence = [
        {
            "source_type": "archive",
            "doc_id": 1,
            "file_name": "konya_karapinar_etut.txt",
            "text": "Ortalama SPT darbe sayısı: N = 27.\nYeraltı suyu seviyesi: 6,5 m.",
        }
    ]
    answer = "Bu belge sadece ortalama darbe sayısı (N = 27) ve yeraltı suyu seviyesini içerir."
    assert detect_entity_amount_mismatches(answer, evidence) == []


def test_011_missing_info_claim_contradicted_by_same_field_number() -> None:
    """Yanıt SPT alanı için 'kayıt yok' derken kanıtta aynı alanda 27 varsa çelişki görünür olur."""
    evidence = [
        {
            "source_type": "archive",
            "doc_id": 1,
            "file_name": "konya_karapinar_etut.txt",
            "text": "Ortalama SPT darbe sayısı: N = 27.\nYeraltı suyu seviyesi: 6,5 m.",
        }
    ]
    answer = "İstenilen spesifik SPT değeri arşivdeki mevcut kayıtlarda belirtilmemiştir."
    msgs = detect_contradicted_missing_info_claims(
        answer,
        evidence,
        "Konya Karapınar sahasındaki ortalama SPT değeri nedir?",
    )
    assert msgs
    assert "spt" in msgs[0].lower()
    assert "27" in msgs[0]


def test_011_missing_opening_year_not_contradicted_by_inventory_date_or_other_target() -> None:
    """Envanter tarihi açılış yılı yokluğunu çelişkili göstermez; başka hedefin sayısı da karışmaz."""
    opening_evidence = [
        {
            "source_type": "archive",
            "doc_id": 1,
            "file_name": "bursa_cinar_envanter.txt",
            "text": "Bursa Çınar Müzesi Dosyası\nEnvanter Giriş Tarihi: 2022\nNot: Müzenin açılış tarihi bilinmiyor.",
        }
    ]
    assert detect_contradicted_missing_info_claims(
        "Bursa Çınar Müzesi açılış yılı hakkında yeterli kayıt bulamadım.",
        opening_evidence,
        "Bursa Çınar Müzesi hangi yıl açıldı?",
    ) == []

    other_target_evidence = [
        {
            "source_type": "web",
            "file_name": "Edirne Taş Müzesi",
            "text": "Edirne Taş Müzesi 1981 yılında açılmıştır.",
        }
    ]
    assert detect_contradicted_missing_info_claims(
        "Bursa Çınar Müzesi bulunamadı; Edirne Taş Müzesi 1981 yılında açıldı.",
        other_target_evidence,
        "Bursa Çınar Müzesi nerede ve Edirne Taş Müzesi hangi yıl açıldı?",
    ) == []


def test_011_missing_info_not_contradicted_by_commerce_or_entity_title_numbers() -> None:
    """Kartpostal/fiyat sayfası veya yalnız varlık adı taşıyan başlıktaki sayı, alan kanıtı sayılmaz."""
    commerce_evidence = [
        {
            "source_type": "web",
            "file_name": "Bursa Çınar Müzesi Kartpostal Satışı",
            "text": "Bursa Çınar Müzesi vintage kartpostal 120 TL sepete ekle.",
        }
    ]
    assert detect_contradicted_missing_info_claims(
        "Bursa Çınar Müzesi açılış yılı hakkında doğrulanabilir bilgi bulamadım.",
        commerce_evidence,
        "Bursa Çınar Müzesi hangi yıl açıldı?",
    ) == []

    title_number_evidence = [
        {
            "source_type": "web",
            "file_name": "Bursa Çınar Müzesi — Kültür Portalı",
            "text": "Bursa Çınar Müzesi 2024 yılında yenilenmiştir.",
        }
    ]
    assert detect_contradicted_missing_info_claims(
        "Bursa Çınar Müzesi açılış yılı hakkında doğrulanabilir bilgi bulamadım.",
        title_number_evidence,
        "Bursa Çınar Müzesi hangi yıl açıldı?",
    ) == []


def test_011_contradicted_missing_claim_blocks_completed_status(tmp_path: Path) -> None:
    """Model arşivde 27 varken 'SPT değeri yok' derse yanıt completed/verified olmaz; çelişki kullanıcıya görünür."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="claim_contradiction_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="konya_karapinar_etut.txt",
        pages=[(1, "KONYA KARAPINAR JEOTEKNİK ETÜT RAPORU\nOrtalama SPT darbe sayısı: N = 27.\nYeraltı suyu seviyesi: 6,5 m.")],
        sha_tag="sha-claim-contradiction",
        category=FileCategory.TEXT,
    )
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps({"tool": "search_archive", "args": {"query": "Konya Karapınar SPT"}})
        if "ARAÇ SONUCU (search_archive)" not in p
        else (
            "Konya Karapınar sahasındaki belge bulunmuştur. "
            "Belgede ortalama darbe sayısı N = 27 olarak kayıtlıdır. "
            "İstenilen spesifik SPT değeri arşivdeki mevcut kayıtlarda belirtilmemiştir."
        )
    )
    r = _stream_assistant_http(
        client,
        question="Konya Karapınar sahasındaki ortalama SPT değeri nedir?",
        allow_web_search=False,
    )
    assert r["status"] in {"partial", "needs_clarification"}
    assert r["coverage"]["verified"] is False
    assert any("kayıt bulunamadığını" in str(w).lower() for w in r.get("warnings") or [])


def test_011_finding1_file_keyword_does_not_alter_intent_and_preserves_disk_validation(tmp_path: Path) -> None:
    """Bulgu #1 (Bölüm 10 sonrası): 'PDF'/'Excel' sorusu veya dosya istemeyen düzenleme ikinci dosya turu açmaz; açık UI/model hedefi diskte doğrulanır."""
    client, main_vm, _catalog = _build_temp_app(tmp_path, db_name="f1_file_intent_011.db")

    # (a1) "PDF ne demek?" -> doğrudan tek model turu, sıfır nudge, sıfır dosya
    prov_pdf_q = _ScriptedAssistantProvider(lambda p, idx: "Portable Document Format.")
    main_vm.engine.provider = prov_pdf_q
    r_pdf_q = _stream_assistant_http(
        client,
        question="PDF ne demek?",
        allow_web_search=False,
        allow_archive_search=False,
    )
    assert r_pdf_q["status"] == "completed"
    assert r_pdf_q["answer_text"] == "Portable Document Format."
    assert len(prov_pdf_q.prompts) == 1
    assert "[SİSTEM HATIRLATMASI]" not in prov_pdf_q.prompts[0]
    assert "run_python ile dosya üret" not in prov_pdf_q.prompts[0]
    assert r_pdf_q.get("pdf_export") is None
    assert r_pdf_q.get("file_exports") == []

    # (a2) Excel hakkında bilgi sorusu -> tek tur, sıfır dosya talimatı
    prov_xl_q = _ScriptedAssistantProvider(lambda p, idx: "Excel'de DÜŞEYARA(aranan; aralık; sütun_sayısı; YANLIŞ) şeklinde yazılır.")
    main_vm.engine.provider = prov_xl_q
    r_xl_q = _stream_assistant_http(
        client,
        question="Excel formüllerinde düşeyara nasıl kullanılır?",
        allow_web_search=False,
        allow_archive_search=False,
    )
    assert r_xl_q["status"] == "completed"
    assert len(prov_xl_q.prompts) == 1
    assert "[SİSTEM HATIRLATMASI]" not in prov_xl_q.prompts[0]
    assert r_xl_q.get("pdf_export") is None
    assert r_xl_q.get("file_exports") == []

    # (b) Dosya oluşturma istemeyen metin düzenleme ("dosya oluşturma", içinde PDF ve Excel sözcükleri geçiyor)
    prov_edit = _ScriptedAssistantProvider(
        lambda p, idx: "Yarın PDF ve Excel raporlama toplantısı düzenlenecektir."
    )
    main_vm.engine.provider = prov_edit
    r_edit = _stream_assistant_http(
        client,
        question="Şu cümleyi resmî üslupla düzenle, dosya oluşturma: 'Yarın PDF ve Excel toplantısı var.'",
        allow_web_search=False,
        allow_archive_search=False,
    )
    assert r_edit["status"] == "completed"
    assert len(prov_edit.prompts) == 1
    assert "[SİSTEM HATIRLATMASI]" not in prov_edit.prompts[0]
    assert r_edit.get("pdf_export") is None
    assert r_edit.get("file_exports") == []

    # (c1) Gerçekten PDF üretme isteği (açık UI export_pdf=True) -> disk doğrulamalı PDF
    prov_make_pdf = _ScriptedAssistantProvider(lambda p, idx: "# Rapor Başlığı\n\nPDF içeriği hazırlandı.")
    main_vm.engine.provider = prov_make_pdf
    r_make_pdf = _stream_assistant_http(
        client,
        question="Kısa bir teknik not hazırla.",
        allow_web_search=False,
        allow_archive_search=False,
        export_pdf=True,
    )
    assert r_make_pdf["status"] == "completed"
    assert r_make_pdf["coverage"]["verified"] is True
    assert r_make_pdf.get("pdf_export") is not None
    assert Path(r_make_pdf["pdf_export"]["file_path"]).exists()

    # (c2) Beklenen PDF diskte üretilemezse (export kırık) sessizce doğrulanmış sayılmaz
    orig_export = main_vm.query_vm.assistant_service.pdf_export.export_markdown_to_pdf
    main_vm.query_vm.assistant_service.pdf_export.export_markdown_to_pdf = lambda **kw: (_ for _ in ()).throw(
        RuntimeError("Simüle PDF yazma hatası")
    )
    try:
        prov_fail_pdf = _ScriptedAssistantProvider(lambda p, idx: "Rapor metni hazırlandı.")
        main_vm.engine.provider = prov_fail_pdf
        r_fail_pdf = _stream_assistant_http(
            client,
            question="Kısa notu PDF olarak çıkar.",
            allow_web_search=False,
            allow_archive_search=False,
            export_pdf=True,
        )
        assert r_fail_pdf["coverage"]["verified"] is False
        assert r_fail_pdf.get("pdf_export") is None
        assert any("pdf" in str(w).lower() for w in r_fail_pdf.get("warnings") or [])
    finally:
        main_vm.query_vm.assistant_service.pdf_export.export_markdown_to_pdf = orig_export


def test_011_finding2_delegated_person_and_clock_both_orders_and_separate_turns(tmp_path: Path) -> None:
    """Bulgu #2: Devredilen kişi araştırması + saat her iki araç sırasında ve ayrı model turlarında tek dış done ile birleşir."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="f2_person_clock_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nGörev: Jeoloji Mühendisi\n")],
        sha_tag="sha-f2-ahmet",
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\nGörev: Şantiye Şefi\n")],
        sha_tag="sha-f2-mehmet",
    )
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 25, 0, tzinfo=timezone.utc
    )

    q_text = "Ahmet Yılmaz ve Mehmet Demir'in TCKN bilgileri nedir ve şu an saat kaç?"

    # 1. Sıra: [research_person_profiles, get_current_time]
    def _order_person_first(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU" not in prompt:
            return json.dumps(
                {
                    "subgoals": ["Ahmet Yılmaz ve Mehmet Demir TCKN", "Güncel sistem saati"],
                    "tool_calls": [
                        {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"}},
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                    ],
                },
                ensure_ascii=False,
            )
        return (
            "Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110, Mehmet Demir'in T.C. Kimlik Numarası 22222222220'dir. "
            "Sistem saati şu an 14:25 (Europe/Istanbul)."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_order_person_first)
    r1 = _stream_assistant_http(client, question=q_text, allow_web_search=False, allow_archive_search=True)
    assert r1["status"] == "completed"
    assert r1["coverage"]["verified"] is True
    assert "11111111110" in r1["answer_text"]
    assert "22222222220" in r1["answer_text"]
    assert "14:25" in r1["answer_text"]
    t1 = r1["coverage"]["execution_plan"]["executed_tools"]
    assert "research_person_profiles" in t1
    assert "get_current_time" in t1

    # 2. Ters sıra: [get_current_time, research_person_profiles]
    def _order_clock_first(prompt: str, idx: int) -> str:
        if "ARAÇ SONUCU" not in prompt:
            return json.dumps(
                {
                    "tool_calls": [
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"}},
                    ]
                },
                ensure_ascii=False,
            )
        return (
            "Şu an saat 14:25 (Europe/Istanbul). Ahmet Yılmaz: 11111111110, Mehmet Demir: 22222222220."
        )

    main_vm.engine.provider = _ScriptedAssistantProvider(_order_clock_first)
    r2 = _stream_assistant_http(client, question=q_text, allow_web_search=False, allow_archive_search=True)
    assert r2["status"] == "completed"
    assert r2["coverage"]["verified"] is True
    assert "14:25" in r2["answer_text"]
    assert "11111111110" in r2["answer_text"]
    assert "22222222220" in r2["answer_text"]
    t2 = r2["coverage"]["execution_plan"]["executed_tools"]
    assert t2.index("get_current_time") < t2.index("research_person_profiles")

    # 3. Ayrı model turları: Tur 1 -> research_person_profiles, Tur 2 -> get_current_time, Tur 3 -> birleştirilmiş yanıt
    prov_sep = _ScriptedAssistantProvider(
        lambda p, idx: (
            json.dumps({"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"}}, ensure_ascii=False)
            if "ARAÇ SONUCU (research_person_profiles)" not in p
            else (
                json.dumps({"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}}, ensure_ascii=False)
                if "ARAÇ SONUCU (get_current_time)" not in p
                else "Ahmet Yılmaz: 11111111110, Mehmet Demir: 22222222220; güncel saat 14:25 (Europe/Istanbul)."
            )
        )
    )
    main_vm.engine.provider = prov_sep
    r3 = _stream_assistant_http(client, question=q_text, allow_web_search=False, allow_archive_search=True)
    assert len(prov_sep.prompts) == 3
    assert r3["status"] == "completed"
    assert r3["coverage"]["verified"] is True
    assert "14:25" in r3["answer_text"]
    assert "11111111110" in r3["answer_text"]


def test_011_finding2_partial_person_bulk_and_official_doc_with_companion_clock(tmp_path: Path) -> None:
    """Bulgu #2: Kısmi kişi, toplu araştırma ve resmî belge yolları eşlik eden saat aracını kesmez; executed_tools gerçek çalışmayı yansıtır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="f2_delegated_paths_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nProje: Marmaray Etüdü\n")],
        sha_tag="sha-f2-p2-ahmet",
    )
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 25, 0, tzinfo=timezone.utc
    )

    # 1. Kısmi kişi + saat (Veli Kaya arşivde yok) -> partial / verified=False ama saat korunur
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "tool_calls": [
                    {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Veli Kaya"], "requested_field": "tc_kimlik_no"}},
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                ]
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Ahmet Yılmaz: 11111111110; Veli Kaya için arşivde kayıt bulunamadı. Güncel saat 14:25 (Europe/Istanbul)."
    )
    r_partial = _stream_assistant_http(
        client,
        question="Ahmet Yılmaz ve Veli Kaya'nın TCKN bilgisi nedir ve saat kaç?",
        allow_web_search=False,
        allow_archive_search=True,
    )
    assert r_partial["status"] == "partial"
    assert r_partial["coverage"]["verified"] is False
    assert "14:25" in r_partial["answer_text"]
    assert "11111111110" in r_partial["answer_text"]
    assert set(r_partial["coverage"]["execution_plan"]["executed_tools"]) >= {
        "research_person_profiles",
        "get_current_time",
    }

    # 2. run_bulk_archive_research + get_current_time -> Excel çıktısı + saat korunur
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "tool_calls": [
                    {"tool": "run_bulk_archive_research", "args": {"question": "Tüm Marmaray Etüdü belgelerini tara ve Excel raporu üret"}},
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                ]
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Marmaray Etüdü toplu taraması tamamlandı (ahmet_ozluk.pdf). Güncel saat: 14:25 (Europe/Istanbul)."
    )
    r_bulk = _stream_assistant_http(
        client,
        question="Marmaray Etüdü için tüm arşivi tara ve saat kaç söyle.",
        allow_web_search=False,
        allow_archive_search=True,
    )
    assert "14:25" in r_bulk["answer_text"]
    assert r_bulk.get("file_exports"), "Toplu araştırma Excel çıktısı korunmalı"
    bulk_tools = r_bulk["coverage"]["execution_plan"]["executed_tools"]
    assert "run_bulk_archive_research" in bulk_tools
    assert "get_current_time" in bulk_tools

    # 3. prepare_official_document + get_current_time -> etkileşimli kart + saat bir arada korunur
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "tool_calls": [
                    {"tool": "prepare_official_document", "args": {"kind": "official_letter", "question": "Ahmet Yılmaz adına Marmaray Etüdü görevlendirme yazısı hazırla"}},
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                ]
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Resmî yazı için kurum tercihi sorusu oluşturuldu. Güncel sistem saati: 14:25 (Europe/Istanbul)."
    )
    r_doc = _stream_assistant_http(
        client,
        question="Ahmet Yılmaz adına görevlendirme yazısı hazırla ve saat kaç söyle.",
        allow_web_search=False,
        allow_archive_search=True,
    )
    assert r_doc["status"] == "needs_clarification"
    assert r_doc.get("interactive_cards")
    assert "14:25" in r_doc["answer_text"]
    doc_tools = r_doc["coverage"]["execution_plan"]["executed_tools"]
    assert "prepare_official_document" in doc_tools
    assert "get_current_time" in doc_tools


def test_011_finding2_pft_conflict_card_resolution_preserves_companion_clock(tmp_path: Path) -> None:
    """Bulgu #2: Çelişki kartı açan kişi araştırması + saat isteğinde kart yanıtlandıktan sonra da saat sonucu korunur."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="f2_card_clock_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="sube_a_hakan.txt",
        pages=[(1, "Hakan Öztürk | T.C. Kimlik No: 61234567898 | Şantiye: Anadolu")],
        sha_tag="sha-f2-hakan-a",
        category=FileCategory.TEXT,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="sube_b_hakan.txt",
        pages=[(1, "Hakan Öztürk | T.C. Kimlik No: 69876543210 | Şantiye: Avrupa")],
        sha_tag="sha-f2-hakan-b",
        category=FileCategory.TEXT,
    )
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 25, 0, tzinfo=timezone.utc
    )

    sess = client.post("/api/chats", json={"mode": "assistant"}).json()
    sid = sess["id"]

    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "tool_calls": [
                    {"tool": "research_person_profiles", "args": {"persons": ["Hakan Öztürk"], "requested_field": "tc_kimlik_no"}},
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                ]
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "Hakan Öztürk için iki farklı kaynak çelişkisi tespit edildi ve seçim kartı açıldı. Güncel saat: 14:25 (Europe/Istanbul)."
    )

    done = _stream_assistant_http(
        client,
        question="Hakan Öztürk'ün T.C. kimlik numarası nedir ve şu an saat kaç?",
        session_id=sid,
        allow_web_search=False,
        allow_archive_search=True,
    )
    assert done["status"] == "needs_clarification"
    assert "14:25" in done["answer_text"]
    cards = done.get("interactive_cards") or []
    assert len(cards) == 1
    card = cards[0]
    assert card["card_type"] == "person_field_conflict_question"
    opt_a = next(o for o in card["options"] if o["option_id"].startswith("pft_src:"))

    ans_resp = client.post(
        f"/api/official-documents/{card['document_id']}/questions/{card['question_id']}/answer",
        json={"selected_option_id": opt_a["option_id"], "idempotency_key": "f2-clock-preserve"},
    )
    assert ans_resp.status_code == 200, ans_resp.text
    ans_data = ans_resp.json()
    assert ans_data["valid"] is True
    assert ans_data["completed"] is True
    assert ans_data["payload"]["status"] == "completed"
    assert "14:25" in ans_data["payload"]["answer_text"]
    assert "14:25" in ans_data["final_message"]["content"]
    assert any(tc in ans_data["payload"]["answer_text"] for tc in ("61234567898", "69876543210"))
    final_tools = ans_data["payload"]["coverage"]["execution_plan"]["executed_tools"]
    assert "research_person_profiles" in final_tools
    assert "get_current_time" in final_tools


def test_011_person_field_attribution_reordered_ok_and_swapped_tckn_blocked_across_stream_and_db(
    tmp_path: Path,
) -> None:
    """Bölüm 11 sonrası: Kişi sırası değişip aidiyet korunduğunda completed; TCKN sahipleri değiştiğinde stream önizleme, done ve kalıcı sohbette engellenir."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b11_tckn_attr_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nGörev: Jeoloji Mühendisi\n")],
        sha_tag="sha-b11-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\nGörev: Saha Teknisyeni\n")],
        sha_tag="sha-b11-mehmet",
        category=FileCategory.PDF,
    )

    def _run_turn(final_sentence: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "tool": "research_person_profiles",
                        "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"},
                    },
                    ensure_ascii=False,
                )
            return final_sentence

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # 1. Pozitif kontrol (orijinal sıra, doğru sahiplik)
    tok_ok, done_ok, db_ok = _run_turn(
        "Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110, Mehmet Demir'in T.C. Kimlik Numarası 22222222220'dir."
    )
    assert done_ok["status"] == "completed"
    assert done_ok["coverage"]["verified"] is True
    assert done_ok["coverage"]["semantic_verified"] is True
    assert done_ok["warnings"] == []
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]
    assert db_ok["status"] == "completed"
    assert (db_ok.get("coverage") or {}).get("verified") is True

    # 2. Pozitif kontrol (kişi sırası değişmiş, sahiplik korunmuş)
    tok_reord, done_reord, db_reord = _run_turn(
        "Mehmet Demir'in T.C. Kimlik Numarası 22222222220, Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110'dur."
    )
    assert done_reord["status"] == "completed"
    assert done_reord["coverage"]["verified"] is True
    assert done_reord["coverage"]["semantic_verified"] is True
    assert done_reord["warnings"] == []
    assert tok_reord == done_reord["answer_text"] == db_reord["content"]
    assert "22222222220" in done_reord["answer_text"]
    assert "11111111110" in done_reord["answer_text"]

    # 3. Negatif test (yalnız nihai cümlede iki numaranın sahibi değiştirilmiş -> sessizce doğrulanmış kaynağa çevrilir)
    swapped_sentence = (
        "Ahmet Yılmaz'ın T.C. Kimlik Numarası 22222222220, "
        "Mehmet Demir'in T.C. Kimlik Numarası 11111111110'dir."
    )
    tok_swap, done_swap, db_swap = _run_turn(swapped_sentence)
    assert done_swap["status"] == "completed"
    assert done_swap["coverage"]["verified"] is True
    assert done_swap["coverage"]["semantic_verified"] is True
    assert done_swap["warnings"] == []
    assert (done_swap.get("interactive_cards") or []) == []
    assert swapped_sentence not in tok_swap
    assert swapped_sentence not in done_swap["answer_text"]
    assert swapped_sentence not in db_swap["content"]
    assert "Doğrulama Reddi" not in done_swap["answer_text"]
    assert "Tercihiniz Bekleniyor" not in done_swap["answer_text"]
    assert "11111111110" in done_swap["answer_text"]
    assert "22222222220" in done_swap["answer_text"]
    assert tok_swap == done_swap["answer_text"] == db_swap["content"]
    assert db_swap["status"] == "completed"
    assert (db_swap.get("coverage") or {}).get("verified") is True


def test_011_person_field_attribution_non_tckn_role_reordered_ok_and_swapped_blocked(
    tmp_path: Path,
) -> None:
    """Bölüm 11 sonrası: Kimlik dışındaki alanlarda da (Görev) sıra değişikliği geçer, sahip değişimi sessizce doğrulanmış kayıtla düzeltilir."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b11_role_attr_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_gorev.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nGörev: Jeoloji Mühendisi\n")],
        sha_tag="sha-b11-role-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_gorev.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\nGörev: Saha Teknisyeni\n")],
        sha_tag="sha-b11-role-mehmet",
        category=FileCategory.PDF,
    )

    def _run_role(final_sentence: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "tool": "research_person_profiles",
                        "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "person_profile"},
                    },
                    ensure_ascii=False,
                )
            return final_sentence

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question="Ahmet Yılmaz ve Mehmet Demir'in görevleri nedir?",
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # Sıra değişmiş ama aidiyet korunmuş -> completed + verified=True
    tok_ok, done_ok, db_ok = _run_role(
        "Mehmet Demir'in görevi Saha Teknisyenidir, Ahmet Yılmaz'ın görevi Jeoloji Mühendisidir."
    )
    assert done_ok["status"] == "completed"
    assert done_ok["coverage"]["verified"] is True
    assert done_ok["coverage"]["semantic_verified"] is True
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]

    # Görevler yer değiştirilmiş -> yanlış eşleşme yayınlanmaz, doğrulanmış kayıt sessizce sunulur
    swapped_role = "Ahmet Yılmaz'ın görevi Saha Teknisyenidir, Mehmet Demir'in görevi Jeoloji Mühendisidir."
    tok_sw, done_sw, db_sw = _run_role(swapped_role)
    assert done_sw["status"] == "completed"
    assert done_sw["coverage"]["verified"] is True
    assert done_sw["coverage"]["semantic_verified"] is True
    assert done_sw["warnings"] == []
    assert (done_sw.get("interactive_cards") or []) == []
    assert swapped_role not in tok_sw
    assert swapped_role not in done_sw["answer_text"]
    assert swapped_role not in db_sw["content"]
    assert "Doğrulama Reddi" not in done_sw["answer_text"]
    assert "Jeoloji Mühendisi" in done_sw["answer_text"]
    assert "Saha Teknisyeni" in done_sw["answer_text"]
    assert tok_sw == done_sw["answer_text"] == db_sw["content"]
    assert (db_sw.get("coverage") or {}).get("verified") is True


def test_011_person_attribution_missing_person_and_companion_clock_same_turn(
    tmp_path: Path,
) -> None:
    """Bölüm 11 sonrası: Eksik kişi + birden fazla bulunan kişi + eşlik eden saat aracı aynı turda çalışırken sahiplik güvencesi korunur."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b11_missing_clock_attr_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\n")],
        sha_tag="sha-b11-mc-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\n")],
        sha_tag="sha-b11-mc-mehmet",
        category=FileCategory.PDF,
    )
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 25, 0, tzinfo=timezone.utc
    )

    q_text = "Ahmet Yılmaz, Mehmet Demir ve Veli Kaya'nın T.C. Kimlik No bilgileri nedir ve şu an saat kaç?"

    def _run_with_clock(final_sentence: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "tool_calls": [
                            {
                                "tool": "research_person_profiles",
                                "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir", "Veli Kaya"], "requested_field": "tc_kimlik_no"},
                            },
                            {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        ]
                    },
                    ensure_ascii=False,
                )
            return final_sentence

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question=q_text,
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # 1. Doğru sahiplik + sıra değişikliği + eksik Veli Kaya + saat 14:25
    tok_ok, done_ok, db_ok = _run_with_clock(
        "Mehmet Demir'in T.C. Kimlik Numarası 22222222220, Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110'dur; "
        "Veli Kaya için arşivde kayıt bulunamadı. Güncel saat 14:25."
    )
    assert done_ok["status"] == "partial"
    assert done_ok["coverage"]["verified"] is False
    assert done_ok["coverage"]["semantic_verified"] is True
    assert "14:25" in done_ok["answer_text"]
    assert "22222222220" in done_ok["answer_text"]
    assert "11111111110" in done_ok["answer_text"]
    assert not any("uyuşmazlığı" in str(w).lower() for w in done_ok["warnings"])
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]

    # 2. Eksik Veli Kaya + saat varken Ahmet ve Mehmet'in TCKN'leri yer değiştirilirse engellenmeli ve saat korunmalı (kullanıcıya çakışma kartı açılmadan)
    swapped_clock_sentence = (
        "Ahmet Yılmaz'ın T.C. Kimlik Numarası 22222222220, Mehmet Demir'in T.C. Kimlik Numarası 11111111110'dir; "
        "Veli Kaya için arşivde kayıt bulunamadı. Güncel saat 14:25."
    )
    tok_sw, done_sw, db_sw = _run_with_clock(swapped_clock_sentence)
    assert done_sw["status"] == "partial"
    assert done_sw["status"] != "needs_clarification"
    assert done_sw["coverage"]["verified"] is False
    assert done_sw["coverage"]["semantic_verified"] is True
    assert (done_sw.get("interactive_cards") or []) == []
    assert not any("uyuşmazlığı" in str(w).lower() for w in done_sw["warnings"])
    assert "14:25" in done_sw["answer_text"]
    assert "14:25" in tok_sw
    assert "14:25" in db_sw["content"]
    assert swapped_clock_sentence not in tok_sw
    assert swapped_clock_sentence not in done_sw["answer_text"]
    assert swapped_clock_sentence not in db_sw["content"]
    assert "Doğrulama Reddi" not in done_sw["answer_text"]
    assert tok_sw == done_sw["answer_text"] == db_sw["content"]
    assert db_sw["status"] != "completed"
    assert (db_sw.get("coverage") or {}).get("verified") is False


def test_011_column_header_table_attribution_and_reordered_columns_rows_vs_swapped_and_empty_cells(
    tmp_path: Path,
) -> None:
    """Bölüm 13: Sütun başlıkları kişi adı olan tablolarda doğru ve sırası değişmiş tablolar geçer; değer değişimi veya boş hücre akış önizleme, done ve DB'de doğrulanmaz."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b13_col_table_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nGörev: Jeoloji Mühendisi\n")],
        sha_tag="sha-b13-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\nGörev: Saha Teknisyeni\n")],
        sha_tag="sha-b13-mehmet",
        category=FileCategory.PDF,
    )

    def _run_table_turn(
        final_table: str,
        *,
        question: str = "Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları ve görevleri nedir?",
        req_field: str = "tc_kimlik_no",
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "tool": "research_person_profiles",
                        "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": req_field},
                    },
                    ensure_ascii=False,
                )
            return final_table

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question=question,
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # 1a. Pozitif kontrol: Kişiler sütun başlığında, TCKN + Görev doğru
    ok_table = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| T.C. Kimlik No | 11111111110 | 22222222220 |\n"
        "| Görev | Jeoloji Mühendisi | Saha Teknisyeni |"
    )
    tok_ok, done_ok, db_ok = _run_table_turn(ok_table)
    assert done_ok["status"] == "completed"
    assert done_ok["coverage"]["verified"] is True
    assert done_ok["coverage"]["semantic_verified"] is True
    assert done_ok["warnings"] == []
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]

    # 1b. Pozitif kontrol: Sütun ve satır sırası değişmiş ama sahiplik korunmuş
    reordered_table = (
        "| Bilgi | Mehmet Demir | Ahmet Yılmaz |\n"
        "|---|---|---|\n"
        "| Görev | Saha Teknisyeni | Jeoloji Mühendisi |\n"
        "| T.C. Kimlik No | 22222222220 | 11111111110 |"
    )
    tok_ro, done_ro, db_ro = _run_table_turn(reordered_table)
    assert done_ro["status"] == "completed"
    assert done_ro["coverage"]["verified"] is True
    assert done_ro["coverage"]["semantic_verified"] is True
    assert done_ro["warnings"] == []
    assert tok_ro == done_ro["answer_text"] == db_ro["content"]

    # 1c. Pozitif kontrol: 'Alan' sütunu olmadan doğrudan kişi sütun başlıkları
    no_label_col_table = (
        "| Mehmet Demir | Ahmet Yılmaz |\n"
        "|---|---|\n"
        "| 22222222220 | 11111111110 |"
    )
    tok_nl, done_nl, db_nl = _run_table_turn(
        no_label_col_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
    )
    assert done_nl["status"] == "completed"
    assert done_nl["coverage"]["verified"] is True
    assert tok_nl == done_nl["answer_text"] == db_nl["content"]

    # 2a. Negatif: Sütun başlığı korunmuş, yalnız iki TCKN değeri yer değiştirilmiş -> sessizce doğrulanmış kayıtla değiştirilir
    swapped_tckn_table = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| T.C. Kimlik No | 22222222220 | 11111111110 |"
    )
    tok_sw, done_sw, db_sw = _run_table_turn(
        swapped_tckn_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
    )
    assert done_sw["status"] == "completed"
    assert done_sw["coverage"]["verified"] is True
    assert done_sw["coverage"]["semantic_verified"] is True
    assert done_sw["warnings"] == []
    assert (done_sw.get("interactive_cards") or []) == []
    assert swapped_tckn_table not in tok_sw
    assert swapped_tckn_table not in done_sw["answer_text"]
    assert swapped_tckn_table not in db_sw["content"]
    assert "Doğrulama Reddi" not in done_sw["answer_text"]
    assert tok_sw == done_sw["answer_text"] == db_sw["content"]
    assert db_sw["status"] == "completed"
    assert (db_sw.get("coverage") or {}).get("verified") is True

    # 2b. Negatif: Kişi dışındaki alan (Görev) sütun başlıklarında yer değiştirilmiş -> sessizce doğrulanmış kayıtla değiştirilir
    swapped_role_table = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| Görev | Saha Teknisyeni | Jeoloji Mühendisi |"
    )
    tok_sr, done_sr, db_sr = _run_table_turn(
        swapped_role_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in görevleri nedir?",
        req_field="person_profile",
    )
    assert done_sr["status"] == "completed"
    assert done_sr["coverage"]["verified"] is True
    assert done_sr["coverage"]["semantic_verified"] is True
    assert done_sr["warnings"] == []
    assert (done_sr.get("interactive_cards") or []) == []
    assert swapped_role_table not in tok_sr
    assert swapped_role_table not in done_sr["answer_text"]
    assert swapped_role_table not in db_sr["content"]
    assert "Doğrulama Reddi" not in done_sr["answer_text"]
    assert tok_sr == done_sr["answer_text"] == db_sr["content"]

    # 3a. Negatif: Boş hücre + kaymış değer (ilk sütun boş, ikinci sütuna Ahmet'in TCKN'si yazılmış) -> sessizce doğrulanmış kayıtla değiştirilir
    shifted_empty_table = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| T.C. Kimlik No | | 11111111110 |"
    )
    tok_sh, done_sh, db_sh = _run_table_turn(
        shifted_empty_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
    )
    assert done_sh["status"] == "completed"
    assert done_sh["coverage"]["verified"] is True
    assert done_sh["coverage"]["semantic_verified"] is True
    assert done_sh["warnings"] == []
    assert (done_sh.get("interactive_cards") or []) == []
    assert shifted_empty_table not in tok_sh
    assert shifted_empty_table not in done_sh["answer_text"]
    assert shifted_empty_table not in db_sh["content"]
    assert "Doğrulama Reddi" not in done_sh["answer_text"]
    assert tok_sh == done_sh["answer_text"] == db_sh["content"]

    # 3b. Negatif: Sütun başlığında boş hücre (Mehmet Demir'in hücresi boş)
    blank_col_table = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| T.C. Kimlik No | 11111111110 | |"
    )
    tok_bc, done_bc, db_bc = _run_table_turn(
        blank_col_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
    )
    assert done_bc["status"] == "partial"
    assert done_bc["coverage"]["verified"] is False
    assert done_bc["coverage"]["semantic_verified"] is False
    assert done_bc["coverage"]["person_request_coverage"]["empty_cell_persons"] == ["Mehmet Demir"]
    assert blank_col_table not in tok_bc
    assert blank_col_table not in done_bc["answer_text"]
    assert blank_col_table not in db_bc["content"]
    assert "22222222220" in done_bc["answer_text"]
    assert tok_bc == done_bc["answer_text"] == db_bc["content"]

    # 3c. Negatif: Satır tablosunda sırası değişmiş satırda boş hücre
    blank_row_table = (
        "| Ad Soyad | T.C. Kimlik No |\n"
        "|---|---|\n"
        "| Mehmet Demir | 22222222220 |\n"
        "| Ahmet Yılmaz | |"
    )
    tok_br, done_br, db_br = _run_table_turn(
        blank_row_table,
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
    )
    assert done_br["status"] == "partial"
    assert done_br["coverage"]["verified"] is False
    assert done_br["coverage"]["semantic_verified"] is False
    assert done_br["coverage"]["person_request_coverage"]["empty_cell_persons"] == ["Ahmet Yılmaz"]
    assert blank_row_table not in tok_br
    assert blank_row_table not in done_br["answer_text"]
    assert blank_row_table not in db_br["content"]
    assert "11111111110" in done_br["answer_text"]
    assert tok_br == done_br["answer_text"] == db_br["content"]


def test_011_person_request_coverage_omitted_found_person_vs_genuinely_missing_person(
    tmp_path: Path,
) -> None:
    """Bölüm 13: Kaydı bulunan kişinin yanıt veya araç çağrısında atlanması doğrulanmaz; gerçekten kaydı olmayan kişi kayıp satırdan ayrılır."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b13_coverage_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\n")],
        sha_tag="sha-b13-cov-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\n")],
        sha_tag="sha-b13-cov-mehmet",
        category=FileCategory.PDF,
    )
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 26, 11, 25, 0, tzinfo=timezone.utc
    )

    def _run_cov_case(
        *,
        question: str,
        tool_calls_payload: list[dict[str, Any]],
        final_answer: str,
    ) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps({"tool_calls": tool_calls_payload}, ensure_ascii=False)
            return final_answer

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question=question,
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # 1. İki kişinin de kaydı varken model yanıtta yalnız birinci kişiyi verip Mehmet Demir'i atlarsa:
    omitted_ans = "Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110'dur."
    tok_om, done_om, db_om = _run_cov_case(
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
        tool_calls_payload=[
            {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"}}
        ],
        final_answer=omitted_ans,
    )
    assert done_om["status"] == "partial"
    assert done_om["coverage"]["verified"] is False
    assert done_om["coverage"]["semantic_verified"] is False
    assert done_om["coverage"]["person_request_coverage"]["missing_found_persons"] == ["Mehmet Demir"]
    assert "22222222220" in done_om["answer_text"]
    assert tok_om == done_om["answer_text"] == db_om["content"]
    assert db_om["status"] == "partial"
    assert (db_om.get("coverage") or {}).get("verified") is False

    # 2. Model araç isteğinde dahi Mehmet Demir'i atlarsa (yalnız Ahmet Yılmaz'ı araştırırsa):
    tok_un, done_un, db_un = _run_cov_case(
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir?",
        tool_calls_payload=[
            {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz"], "requested_field": "tc_kimlik_no"}}
        ],
        final_answer=omitted_ans,
    )
    assert done_un["status"] == "partial"
    assert done_un["coverage"]["verified"] is False
    assert done_un["coverage"]["semantic_verified"] is False
    assert done_un["coverage"]["person_request_coverage"]["unsearched_question_persons"] == ["Mehmet Demir"]
    assert tok_un == done_un["answer_text"] == db_un["content"]
    assert db_un["status"] == "partial"

    # 3. Gerçekten arşivde kaydı olmayan kişi (Veli Kaya) vs bulunan kişi:
    # 3a. Model Veli Kaya için kayıt bulunamadığını açıkça bildirirse -> partial/verified=False, kapsam hatası yok
    honest_missing_ans = "Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110'dur. Veli Kaya için arşivde kayıt bulunamadı."
    tok_gm, done_gm, db_gm = _run_cov_case(
        question="Ahmet Yılmaz ve Veli Kaya'nın T.C. Kimlik Numaraları nedir?",
        tool_calls_payload=[
            {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Veli Kaya"], "requested_field": "tc_kimlik_no"}}
        ],
        final_answer=honest_missing_ans,
    )
    assert done_gm["status"] == "partial"
    assert done_gm["coverage"]["verified"] is False
    cov_gm = done_gm["coverage"]["person_request_coverage"]
    assert cov_gm["genuinely_missing_persons"] == ["Veli Kaya"]
    assert cov_gm["missing_found_persons"] == []
    assert cov_gm["errors"] == []
    assert tok_gm == done_gm["answer_text"] == db_gm["content"] == honest_missing_ans

    # 3b. Model Veli Kaya'dan hiç bahsetmese bile missing_found_persons değil omitted_missing_persons sayılır ve eksik kayıt notu eklenir
    tok_om_miss, done_om_miss, db_om_miss = _run_cov_case(
        question="Ahmet Yılmaz ve Veli Kaya'nın T.C. Kimlik Numaraları nedir?",
        tool_calls_payload=[
            {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Veli Kaya"], "requested_field": "tc_kimlik_no"}}
        ],
        final_answer=omitted_ans,
    )
    assert done_om_miss["status"] == "partial"
    assert done_om_miss["coverage"]["verified"] is False
    cov_om_miss = done_om_miss["coverage"]["person_request_coverage"]
    assert cov_om_miss["genuinely_missing_persons"] == ["Veli Kaya"]
    assert cov_om_miss["omitted_missing_persons"] == ["Veli Kaya"]
    assert cov_om_miss["missing_found_persons"] == []
    assert "Veli Kaya" in done_om_miss["answer_text"]
    assert tok_om_miss == done_om_miss["answer_text"] == db_om_miss["content"]

    # 4. Eşlik eden saat aracı + atlanan bulunan kişi: yanıt partial kalır, saat 14:25 ve doğrulanan Mehmet Demir korunur
    tok_clk_om, done_clk_om, db_clk_om = _run_cov_case(
        question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları nedir ve saat kaç?",
        tool_calls_payload=[
            {"tool": "research_person_profiles", "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": "tc_kimlik_no"}},
            {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
        ],
        final_answer="Ahmet Yılmaz'ın T.C. Kimlik Numarası 11111111110'dur. Saat şu an 14:25.",
    )
    assert done_clk_om["status"] == "partial"
    assert done_clk_om["coverage"]["verified"] is False
    assert done_clk_om["coverage"]["semantic_verified"] is False
    assert "14:25" in done_clk_om["answer_text"]
    assert "22222222220" in done_clk_om["answer_text"]
    assert tok_clk_om == done_clk_om["answer_text"] == db_clk_om["content"]


def test_011_person_table_cell_triple_attribution_col_and_row_reordered_vs_swapped_field_labels(
    tmp_path: Path,
) -> None:
    """Bölüm 14: Kişi sütunlu ve kişi satırlı tablolarda (kişi, alan, değer) üçlüsü birlikte doğrulanır; iki eksende sıralama değişimi geçer, alan etiketleri/içerikleri takas edilen tablo üç yüzeyde de engellenir."""
    client, main_vm, catalog = _build_temp_app(tmp_path, db_name="b14_triple_attr_011.db")
    arch_dir = (tmp_path / "archive").resolve()
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="ahmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Ahmet Yılmaz\nT.C. Kimlik No: 11111111110\nGörev: Jeoloji Mühendisi\n")],
        sha_tag="sha-b14-ahmet",
        category=FileCategory.PDF,
    )
    _seed_text_doc(
        catalog,
        arch_dir,
        file_name="mehmet_ozluk.pdf",
        pages=[(1, "Personel Özlük Kaydı\nAd Soyad: Mehmet Demir\nT.C. Kimlik No: 22222222220\nGörev: Saha Teknisyeni\n")],
        sha_tag="sha-b14-mehmet",
        category=FileCategory.PDF,
    )

    def _run_triple_turn(final_table: str, *, req_field: str = "tc_kimlik_no") -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        def _handler(prompt: str, idx: int) -> str:
            if "ARAÇ SONUCU" not in prompt:
                return json.dumps(
                    {
                        "tool": "research_person_profiles",
                        "args": {"persons": ["Ahmet Yılmaz", "Mehmet Demir"], "requested_field": req_field},
                    },
                    ensure_ascii=False,
                )
            return final_table

        main_vm.engine.provider = _ScriptedAssistantProvider(_handler)
        events = _stream_assistant_raw_events(
            client,
            question="Ahmet Yılmaz ve Mehmet Demir'in T.C. Kimlik Numaraları ve görevleri nedir?",
            session_id=sid,
            allow_web_search=False,
            allow_archive_search=True,
        )
        tok_preview = "".join(str(e.get("delta") or "") for e in events if e.get("type") == "token")
        done_payload = [e for e in events if e.get("type") == "done"][-1]["payload"]
        saved_hist = client.get(f"/api/chats/{sid}").json()
        saved_asst = [m for m in saved_hist["messages"] if m["role"] == "assistant"][-1]
        return tok_preview, done_payload, saved_asst

    # 1a. Pozitif (Kişi sütunlu, her iki eksende sıra değişmiş) -> completed, verified=True
    col_reordered_ok = (
        "| Bilgi | Mehmet Demir | Ahmet Yılmaz |\n"
        "|---|---|---|\n"
        "| Görev | Saha Teknisyeni | Jeoloji Mühendisi |\n"
        "| T.C. Kimlik No | 22222222220 | 11111111110 |"
    )
    tok_c_ok, done_c_ok, db_c_ok = _run_triple_turn(col_reordered_ok)
    assert done_c_ok["status"] == "completed"
    assert done_c_ok["coverage"]["verified"] is True
    assert done_c_ok["coverage"]["semantic_verified"] is True
    assert done_c_ok["coverage"]["person_request_coverage"]["complete"] is True
    assert done_c_ok["warnings"] == []
    assert tok_c_ok == done_c_ok["answer_text"] == db_c_ok["content"]

    # 1b. Negatif (Kişi sütunları sabit; TCKN ve Görev içerikleri takas edilmiş) -> üç yüzeyde engellenip sessizce doğrulanmış tabloya dönülür
    col_swapped_fields = (
        "| Alan | Ahmet Yılmaz | Mehmet Demir |\n"
        "|---|---|---|\n"
        "| T.C. Kimlik No | Jeoloji Mühendisi | Saha Teknisyeni |\n"
        "| Görev | 11111111110 | 22222222220 |"
    )
    tok_c_sw, done_c_sw, db_c_sw = _run_triple_turn(col_swapped_fields)
    assert done_c_sw["status"] == "completed"
    assert done_c_sw["coverage"]["verified"] is True
    assert done_c_sw["coverage"]["semantic_verified"] is True
    assert done_c_sw["coverage"]["person_request_coverage"]["complete"] is True
    assert done_c_sw["warnings"] == []
    assert (done_c_sw.get("interactive_cards") or []) == []
    assert col_swapped_fields not in tok_c_sw
    assert col_swapped_fields not in done_c_sw["answer_text"]
    assert col_swapped_fields not in db_c_sw["content"]
    assert "Doğrulama Reddi" not in done_c_sw["answer_text"]
    assert "| Kişi |" in done_c_sw["answer_text"]
    assert "11111111110" in done_c_sw["answer_text"]
    assert "22222222220" in done_c_sw["answer_text"]
    assert tok_c_sw == done_c_sw["answer_text"] == db_c_sw["content"]
    assert db_c_sw["status"] == "completed"
    assert (db_c_sw.get("coverage") or {}).get("verified") is True

    # 2a. Pozitif (Kişi satırlı, hem satır hem sütun sırası değişmiş) -> completed, verified=True
    row_reordered_ok = (
        "| Görev | T.C. Kimlik No | Personel |\n"
        "|---|---|---|\n"
        "| Saha Teknisyeni | 22222222220 | Mehmet Demir |\n"
        "| Jeoloji Mühendisi | 11111111110 | Ahmet Yılmaz |"
    )
    tok_r_ok, done_r_ok, db_r_ok = _run_triple_turn(row_reordered_ok, req_field="person_profile")
    assert done_r_ok["status"] == "completed"
    assert done_r_ok["coverage"]["verified"] is True
    assert done_r_ok["coverage"]["semantic_verified"] is True
    assert done_r_ok["coverage"]["person_request_coverage"]["complete"] is True
    assert done_r_ok["warnings"] == []
    assert tok_r_ok == done_r_ok["answer_text"] == db_r_ok["content"]

    # 2b. Negatif (Kişi satırlı; T.C. Kimlik No ve Görev sütun içerikleri takas edilmiş) -> üç yüzeyde engellenip sessizce doğrulanmış tabloya dönülür
    row_swapped_fields = (
        "| Personel | T.C. Kimlik No | Görev |\n"
        "|---|---|---|\n"
        "| Ahmet Yılmaz | Jeoloji Mühendisi | 11111111110 |\n"
        "| Mehmet Demir | Saha Teknisyeni | 22222222220 |"
    )
    tok_r_sw, done_r_sw, db_r_sw = _run_triple_turn(row_swapped_fields, req_field="person_profile")
    assert done_r_sw["status"] == "completed"
    assert done_r_sw["coverage"]["verified"] is True
    assert done_r_sw["coverage"]["semantic_verified"] is True
    assert done_r_sw["coverage"]["person_request_coverage"]["complete"] is True
    assert done_r_sw["warnings"] == []
    assert (done_r_sw.get("interactive_cards") or []) == []
    assert row_swapped_fields not in tok_r_sw
    assert row_swapped_fields not in done_r_sw["answer_text"]
    assert row_swapped_fields not in db_r_sw["content"]
    assert "Doğrulama Reddi" not in done_r_sw["answer_text"]
    assert "| Kişi |" in done_r_sw["answer_text"]
    assert "Jeoloji Mühendisi" in done_r_sw["answer_text"]
    assert "Saha Teknisyeni" in done_r_sw["answer_text"]
    assert tok_r_sw == done_r_sw["answer_text"] == db_r_sw["content"]
    assert db_r_sw["status"] == "completed"
    assert (db_r_sw.get("coverage") or {}).get("verified") is True


def test_011_web_tangential_related_place_not_verified_vs_direct_target_location(
    tmp_path: Path,
) -> None:
    """Bölüm 14: Web aramasından yalnızca ilişkili fakat farklı yer/alt-birim kaynakları döndüğünde sorulan konum doğrulanmaz (partial/verified=False); doğrudan hedef yer ve konumu geldiğinde completed/verified=True olur."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="b14_web_tangential_011.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 27, 7, 15, 0, tzinfo=timezone.utc
    )

    tangential_items = [
        {
            "title": "Atatürk Kültür Merkezi Kütüphanesi — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_K%C3%BCt%C3%BCphanesi",
            "snippet": "Atatürk Kültür Merkezi Kütüphanesi, İstanbul'un Beşiktaş ilçesinde yer alır.",
            "excerpt": "Kütüphane Beşiktaş ilçesinde hizmet vermektedir.",
            "accessed_at": "2026-11-27T07:15:00Z",
        },
        {
            "title": "Boğaziçi Üniversitesi Albert Long Hall Kültür Merkezi — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/Albert_Long_Hall",
            "snippet": "Albert Long Hall Kültür Merkezi, Beşiktaş'ta bulunur. Atatürk dönemi kültür etkinlikleri burada anılır.",
            "excerpt": "Boğaziçi Üniversitesi yerleşkesinde yer almaktadır.",
            "accessed_at": "2026-11-27T07:15:00Z",
        },
        {
            "title": "Kültür ve Turizm Bakanlığı (Türkiye) — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/T.C._K%C3%BClt%C3%BCr_ve_Turizm_Bakanl%C4%B1%C4%9F%C4%B1",
            "snippet": "Bakanlık merkez binası Ankara Çankaya ilçesindedir.",
            "excerpt": "İstanbul'daki Atatürk Kültür Merkezi de bakanlık bağlı kuruluşları arasındadır.",
            "accessed_at": "2026-11-27T07:15:00Z",
        },
        {
            "title": "Atatürk Kültür Merkezi (Ankara) — Vikipedi",
            "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_(Ankara)",
            "snippet": "Ankara Atatürk Kültür Merkezi Altındağ ilçesinde yer alır.",
            "excerpt": "Altındağ bölgesinde konumlanmıştır.",
            "accessed_at": "2026-11-27T07:15:00Z",
        },
    ]

    # 1. Negatif deney: Yalnız ilişkili başka yer/alt-birim kaynakları döndüğünde konum doğrulanmış sayılmaz (partial, verified=False)
    sess_neg = client.post("/api/chats", json={"mode": "assistant"}).json()
    sid_neg = sess_neg["id"]
    main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        default_items=tangential_items,
    )
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "subgoals": ["İstanbul sistem saati", "Atatürk Kültür Merkezi konumu"],
                "tool_calls": [
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                    {"tool": "web_search", "args": {"query": "Atatürk Kültür Merkezi İstanbul nerede"}},
                ],
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Beşiktaş ilçesindedir."
    )
    ev_neg = _stream_assistant_raw_events(
        client,
        question="İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?",
        session_id=sid_neg,
        allow_web_search=True,
        allow_archive_search=False,
    )
    tok_neg = "".join(str(e.get("delta") or "") for e in ev_neg if e.get("type") == "token")
    done_neg = [e for e in ev_neg if e.get("type") == "done"][-1]["payload"]
    db_neg = [m for m in client.get(f"/api/chats/{sid_neg}").json()["messages"] if m["role"] == "assistant"][-1]

    assert done_neg["status"] == "partial"
    assert done_neg["coverage"]["verified"] is False
    assert done_neg["coverage"]["semantic_verified"] is False
    assert done_neg["coverage"].get("badge") != "Doğrulandı"
    gc_neg = done_neg["coverage"]["execution_plan"]["grounding_check"]
    assert gc_neg["all_verified"] is False
    assert gc_neg["unverified_targets"] == ["Atatürk Kültür Merkezi"]
    assert any(tc["kind"] == "clock" and tc["verified"] is True for tc in gc_neg["target_checks"])
    assert any(tc["label"] == "Atatürk Kültür Merkezi" and tc["verified"] is False for tc in gc_neg["target_checks"])
    assert "10:15" in done_neg["answer_text"]
    assert tok_neg == done_neg["answer_text"] == db_neg["content"]
    assert db_neg["status"] == "partial"
    assert (db_neg.get("coverage") or {}).get("verified") is False

    # 2. Pozitif deney: Doğrudan hedef yer (Atatürk Kültür Merkezi İstanbul) ve konumu geldiğinde completed + verified=True
    sess_pos = client.post("/api/chats", json={"mode": "assistant"}).json()
    sid_pos = sess_pos["id"]
    main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
        mode="ok",
        default_items=[
            {
                "title": "Atatürk Kültür Merkezi (İstanbul) — Vikipedi",
                "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_(%C4%B0stanbul)",
                "snippet": "Atatürk Kültür Merkezi (AKM), İstanbul'un Beyoğlu ilçesindeki Taksim Meydanı'nda yer alan kültür merkezidir.",
                "excerpt": "Beyoğlu ilçesi Taksim Meydanı doğu cephesinde yer alır.",
                "accessed_at": "2026-11-27T07:15:00Z",
            }
        ],
    )
    main_vm.engine.provider = _ScriptedAssistantProvider(
        lambda p, idx: json.dumps(
            {
                "subgoals": ["İstanbul sistem saati", "Atatürk Kültür Merkezi konumu"],
                "tool_calls": [
                    {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                    {"tool": "web_search", "args": {"query": "Atatürk Kültür Merkezi İstanbul Taksim Beyoğlu"}},
                ],
            },
            ensure_ascii=False,
        )
        if "ARAÇ SONUCU" not in p
        else "İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi, İstanbul'un Beyoğlu ilçesindeki Taksim Meydanı'nda yer almaktadır."
    )
    ev_pos = _stream_assistant_raw_events(
        client,
        question="İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?",
        session_id=sid_pos,
        allow_web_search=True,
        allow_archive_search=False,
    )
    tok_pos = "".join(str(e.get("delta") or "") for e in ev_pos if e.get("type") == "token")
    done_pos = [e for e in ev_pos if e.get("type") == "done"][-1]["payload"]
    db_pos = [m for m in client.get(f"/api/chats/{sid_pos}").json()["messages"] if m["role"] == "assistant"][-1]

    assert done_pos["status"] == "completed"
    assert done_pos["coverage"]["verified"] is True
    assert done_pos["coverage"]["semantic_verified"] is True
    assert done_pos["warnings"] == []
    gc_pos = done_pos["coverage"]["execution_plan"]["grounding_check"]
    assert gc_pos["all_verified"] is True
    assert all(tc["verified"] is True for tc in gc_pos["target_checks"])
    assert "Beyoğlu" in done_pos["answer_text"]
    assert "10:15" in done_pos["answer_text"]
    assert tok_pos == done_pos["answer_text"] == db_pos["content"]
    assert db_pos["status"] == "completed"
    assert (db_pos.get("coverage") or {}).get("verified") is True


def test_011_location_claim_mismatch_vs_evidence_akm_and_distraction(tmp_path: Path) -> None:
    """Bölüm 15: Modelin nihai cevapta verdiği ilçe kaynak pasajıyla çelişiyorsa (AKM + saat 10:15 veya metnin başka yerindeki dikkat dağıtıcı ilçe adı), yanıt completed/verified olmaz, yanlış ilçe üç yüzeyde de temizlenir ve doğru saat alt hedefi korunur."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="b15_loc_mismatch_akm.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 27, 7, 15, 0, tzinfo=timezone.utc
    )
    akm_question = "İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"

    def _run_akm(items: list[dict[str, Any]], final_reply: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
            mode="ok",
            default_items=items,
        )
        main_vm.engine.provider = _ScriptedAssistantProvider(
            lambda p, idx: json.dumps(
                {
                    "subgoals": ["İstanbul sistem saati", "Atatürk Kültür Merkezi konumu"],
                    "tool_calls": [
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        {"tool": "web_search", "args": {"query": "Atatürk Kültür Merkezi İstanbul nerede"}},
                    ],
                },
                ensure_ascii=False,
            )
            if "ARAÇ SONUCU" not in p
            else final_reply
        )
        evs = _stream_assistant_raw_events(
            client,
            question=akm_question,
            session_id=sid,
            allow_web_search=True,
            allow_archive_search=False,
        )
        tok = "".join(str(e.get("delta") or "") for e in evs if e.get("type") == "token")
        done = [e for e in evs if e.get("type") == "done"][-1]["payload"]
        db = [m for m in client.get(f"/api/chats/{sid}").json()["messages"] if m["role"] == "assistant"][-1]
        return tok, done, db

    base_akm_item = {
        "title": "Atatürk Kültür Merkezi (İstanbul) — Vikipedi",
        "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_(%C4%B0stanbul)",
        "snippet": "Atatürk Kültür Merkezi (AKM), İstanbul'un Beyoğlu ilçesindeki Taksim Meydanı'nda yer alan kültür merkezidir.",
        "excerpt": "Beyoğlu ilçesi Taksim Meydanı doğu cephesinde yer alır.",
        "accessed_at": "2026-11-27T07:15:00Z",
    }

    # 1. Pozitif kontrol: Kaynak Beyoğlu, model Beyoğlu -> completed / verified=True
    tok_ok, done_ok, db_ok = _run_akm(
        [base_akm_item],
        "İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Beyoğlu ilçesindedir.",
    )
    assert done_ok["status"] == "completed"
    assert done_ok["coverage"]["verified"] is True
    assert done_ok["coverage"]["semantic_verified"] is True
    assert done_ok["warnings"] == []
    assert "Beyoğlu" in done_ok["answer_text"]
    assert "10:15" in done_ok["answer_text"]
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]
    assert db_ok["status"] == "completed"

    # 2. Negatif kontrol: Aynı tek kaynakta Beyoğlu varken model Kadıköy derse -> partial / verified=False, Kadıköy üç yüzeyde yok, saat korunur
    tok_bad, done_bad, db_bad = _run_akm(
        [base_akm_item],
        "İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Kadıköy ilçesindedir.",
    )
    assert done_bad["status"] == "partial"
    assert done_bad["coverage"]["verified"] is False
    assert done_bad["coverage"]["semantic_verified"] is False
    assert done_bad["coverage"].get("badge") != "Doğrulandı"
    gc_bad = done_bad["coverage"]["execution_plan"]["grounding_check"]
    assert gc_bad["all_verified"] is False
    assert "Atatürk Kültür Merkezi" in gc_bad["unverified_targets"]
    assert any(tc["kind"] == "clock" and tc["verified"] is True for tc in gc_bad["target_checks"])
    assert any(tc["label"] == "Atatürk Kültür Merkezi" and tc["verified"] is False for tc in gc_bad["target_checks"])
    assert "Kadıköy" not in tok_bad
    assert "Kadıköy" not in done_bad["answer_text"]
    assert "Kadıköy" not in db_bad["content"]
    assert "10:15" in tok_bad and "10:15" in done_bad["answer_text"] and "10:15" in db_bad["content"]
    assert "Beyoğlu" in done_bad["answer_text"]
    assert tok_bad == done_bad["answer_text"] == db_bad["content"]
    assert db_bad["status"] == "partial"
    assert (db_bad.get("coverage") or {}).get("verified") is False

    # 3. Alakasız bağlamda dikkat dağıtıcı yer adı kontrolü: Metnin başka yerinde ulaşım/ortak etkinlik olarak Kadıköy geçse bile mekânın konumu sayılmaz
    distractor_akm_item = {
        "title": "Atatürk Kültür Merkezi (İstanbul) — Vikipedi",
        "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_(%C4%B0stanbul)",
        "snippet": "Atatürk Kültür Merkezi (AKM), İstanbul'un Beyoğlu ilçesindeki Taksim Meydanı'nda yer alan kültür merkezidir.",
        "excerpt": (
            "Beyoğlu ilçesi Taksim Meydanı doğu cephesinde yer alır. "
            "Kadıköy Belediyesi orkestrasıyla ortak festival düzenlenmiştir ve Kadıköy'den vapurla ulaşılabilir."
        ),
        "accessed_at": "2026-11-27T07:15:00Z",
    }
    tok_dist, done_dist, db_dist = _run_akm(
        [distractor_akm_item],
        "İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Kadıköy ilçesindedir.",
    )
    assert done_dist["status"] == "partial"
    assert done_dist["coverage"]["verified"] is False
    assert "Kadıköy" not in tok_dist
    assert "Kadıköy" not in done_dist["answer_text"]
    assert "Kadıköy" not in db_dist["content"]
    assert "10:15" in done_dist["answer_text"]
    assert tok_dist == done_dist["answer_text"] == db_dist["content"]


def test_011_location_claim_mismatch_second_synthetic_venue_and_combined_clock_clause(tmp_path: Path) -> None:
    """Bölüm 15: İkinci bir sentetik mekânda (Kuzey Marina Sanat Galerisi — İzmir Urla vs Bornova) ve tek cümlede saat + konum birleştiğinde pozitif/negatif doğrulama token, done ve kalıcı sohbet tutarlılığı."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="b15_loc_synth_venue.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 27, 7, 15, 0, tzinfo=timezone.utc
    )
    synth_items = [
        {
            "title": "Kuzey Marina Sanat Galerisi — İzmir Kültür Rehberi",
            "url": "https://kultur.example.org/kuzey-marina",
            "snippet": "Kuzey Marina Sanat Galerisi, İzmir'in Urla ilçesindeki İskele Mahallesi'nde yer alan sergi alanıdır.",
            "excerpt": "Urla ilçesi İskele Mahallesi sahil hattında konumlanmaktadır.",
            "accessed_at": "2026-11-27T07:15:00Z",
        }
    ]
    synth_q = "İstanbul'da şu an saat kaç ve Kuzey Marina Sanat Galerisi nerededir?"

    def _run_synth(final_reply: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
            mode="ok",
            default_items=synth_items,
        )
        main_vm.engine.provider = _ScriptedAssistantProvider(
            lambda p, idx: json.dumps(
                {
                    "subgoals": ["İstanbul sistem saati", "Kuzey Marina Sanat Galerisi konumu"],
                    "tool_calls": [
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        {"tool": "web_search", "args": {"query": "Kuzey Marina Sanat Galerisi nerede"}},
                    ],
                },
                ensure_ascii=False,
            )
            if "ARAÇ SONUCU" not in p
            else final_reply
        )
        evs = _stream_assistant_raw_events(
            client,
            question=synth_q,
            session_id=sid,
            allow_web_search=True,
            allow_archive_search=False,
        )
        tok = "".join(str(e.get("delta") or "") for e in evs if e.get("type") == "token")
        done = [e for e in evs if e.get("type") == "done"][-1]["payload"]
        db = [m for m in client.get(f"/api/chats/{sid}").json()["messages"] if m["role"] == "assistant"][-1]
        return tok, done, db

    # 1. Pozitif (ayrı cümlelerde): Urla -> completed, verified=True
    tok_pos, done_pos, db_pos = _run_synth(
        "İstanbul'da şu an saat 10:15'tir. Kuzey Marina Sanat Galerisi, İzmir'in Urla ilçesindeki İskele Mahallesi'ndedir."
    )
    assert done_pos["status"] == "completed"
    assert done_pos["coverage"]["verified"] is True
    assert done_pos["coverage"]["semantic_verified"] is True
    assert "Urla" in done_pos["answer_text"]
    assert "10:15" in done_pos["answer_text"]
    assert tok_pos == done_pos["answer_text"] == db_pos["content"]

    # 2. Pozitif (tek birleşik cümle; saat yan tümcesindeki 'İstanbul'da' galerinin konumu sanılmaz): Urla -> completed
    tok_cmb_pos, done_cmb_pos, db_cmb_pos = _run_synth(
        "İstanbul'da şu an saat 10:15 olup Kuzey Marina Sanat Galerisi, İzmir'in Urla ilçesindedir."
    )
    assert done_cmb_pos["status"] == "completed"
    assert done_cmb_pos["coverage"]["verified"] is True
    assert tok_cmb_pos == done_cmb_pos["answer_text"] == db_cmb_pos["content"]

    # 3. Negatif (Bornova ilçesi çelişkisi): partial, verified=False, Bornova üç yüzeyde yok, saat 10:15 korunur
    tok_neg, done_neg, db_neg = _run_synth(
        "İstanbul'da şu an saat 10:15'tir. Kuzey Marina Sanat Galerisi Bornova ilçesindedir."
    )
    assert done_neg["status"] == "partial"
    assert done_neg["coverage"]["verified"] is False
    assert done_neg["coverage"]["semantic_verified"] is False
    gc_neg = done_neg["coverage"]["execution_plan"]["grounding_check"]
    assert gc_neg["all_verified"] is False
    assert "Kuzey Marina Sanat Galerisi" in gc_neg["unverified_targets"]
    assert any(tc["kind"] == "clock" and tc["verified"] is True for tc in gc_neg["target_checks"])
    assert any(tc["label"] == "Kuzey Marina Sanat Galerisi" and tc["verified"] is False for tc in gc_neg["target_checks"])
    assert "Bornova" not in tok_neg
    assert "Bornova" not in done_neg["answer_text"]
    assert "Bornova" not in db_neg["content"]
    assert "10:15" in tok_neg and "10:15" in done_neg["answer_text"] and "10:15" in db_neg["content"]
    assert "Urla" in done_neg["answer_text"]
    assert tok_neg == done_neg["answer_text"] == db_neg["content"]
    assert db_neg["status"] == "partial"

    # 4. Negatif (tek birleşik cümlede saat + çelişkili Bornova): cümle çıkarılsa bile sistem saati (10:15) geri yüklenerek korunur
    tok_cmb_neg, done_cmb_neg, db_cmb_neg = _run_synth(
        "İstanbul'da şu an saat 10:15 olup Kuzey Marina Sanat Galerisi Bornova ilçesindedir."
    )
    assert done_cmb_neg["status"] == "partial"
    assert done_cmb_neg["coverage"]["verified"] is False
    assert "Bornova" not in tok_cmb_neg
    assert "Bornova" not in done_cmb_neg["answer_text"]
    assert "Bornova" not in db_cmb_neg["content"]
    assert "10:15" in tok_cmb_neg and "10:15" in done_cmb_neg["answer_text"] and "10:15" in db_cmb_neg["content"]
    assert "Urla" in done_cmb_neg["answer_text"]
    assert tok_cmb_neg == done_cmb_neg["answer_text"] == db_cmb_neg["content"]


def test_011_location_positive_match_matrix_formats_akm(tmp_path: Path) -> None:
    """Bölüm 16: Konum hedefi ancak son yanıtta gösterilen değer aynı mekânın kaynak pasajıyla açıkça eşleştiğinde doğrulanır; Cümle, Etiket/Değer, Tablo ve Yalnız saat biçimlerinde doğru/yanlış/eksik durumları token, done ve DB üzerinde sınanır."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="b16_loc_matrix_akm.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 27, 7, 15, 0, tzinfo=timezone.utc
    )
    akm_question = "İstanbul'da şu an saat kaç ve Atatürk Kültür Merkezi nerededir?"
    base_akm_item = {
        "title": "Atatürk Kültür Merkezi (İstanbul) — Vikipedi",
        "url": "https://tr.wikipedia.org/wiki/Atat%C3%BCrk_K%C3%BClt%C3%BCr_Merkezi_(%C4%B0stanbul)",
        "snippet": "Atatürk Kültür Merkezi (AKM), İstanbul'un Beyoğlu ilçesindeki Taksim Meydanı'nda yer alan kültür merkezidir.",
        "excerpt": "Beyoğlu ilçesi Taksim Meydanı doğu cephesinde yer alır.",
        "accessed_at": "2026-11-27T07:15:00Z",
    }

    def _run_case(final_reply: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
            mode="ok",
            default_items=[base_akm_item],
        )
        main_vm.engine.provider = _ScriptedAssistantProvider(
            lambda p, idx: json.dumps(
                {
                    "subgoals": ["İstanbul sistem saati", "Atatürk Kültür Merkezi konumu"],
                    "tool_calls": [
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        {"tool": "web_search", "args": {"query": "Atatürk Kültür Merkezi İstanbul nerede"}},
                    ],
                },
                ensure_ascii=False,
            )
            if "ARAÇ SONUCU" not in p
            else final_reply
        )
        evs = _stream_assistant_raw_events(
            client,
            question=akm_question,
            session_id=sid,
            allow_web_search=True,
            allow_archive_search=False,
        )
        tok = "".join(str(e.get("delta") or "") for e in evs if e.get("type") == "token")
        done = [e for e in evs if e.get("type") == "done"][-1]["payload"]
        db = [m for m in client.get(f"/api/chats/{sid}").json()["messages"] if m["role"] == "assistant"][-1]
        return tok, done, db

    def _assert_partial_with_clock(
        tok: str,
        done: dict[str, Any],
        db: dict[str, Any],
        *,
        forbidden_substrings: Sequence[str] = (),
    ) -> None:
        assert done["status"] == "partial"
        assert done["coverage"]["verified"] is False
        assert done["coverage"]["semantic_verified"] is False
        assert done["coverage"].get("badge") != "Doğrulandı"
        gc = done["coverage"]["execution_plan"]["grounding_check"]
        assert gc["all_verified"] is False
        assert any(tc["kind"] == "clock" and tc["verified"] is True for tc in gc["target_checks"])
        assert any(tc["label"] == "Atatürk Kültür Merkezi" and tc["verified"] is False for tc in gc["target_checks"])
        for bad_s in forbidden_substrings:
            assert bad_s not in tok
            assert bad_s not in done["answer_text"]
            assert bad_s not in db["content"]
        assert "10:15" in tok and "10:15" in done["answer_text"] and "10:15" in db["content"]
        assert "Beyoğlu" in tok and "Beyoğlu" in done["answer_text"] and "Beyoğlu" in db["content"]
        assert tok == done["answer_text"] == db["content"]
        assert db["status"] == "partial"
        assert (db.get("coverage") or {}).get("verified") is False

    # 1) CÜMLE: Doğru / Yanlış / Eksik
    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Beyoğlu ilçesindedir.")
    assert done["status"] == "completed" and done["coverage"]["verified"] is True and done["warnings"] == []
    assert tok == done["answer_text"] == db["content"]

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi Kadıköy ilçesindedir.")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy"])

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi önemli bir kültür yapısıdır.")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["önemli bir kültür yapısıdır"])

    # 2) ETİKET / DEĞER + alternatif ayırıcı/çok satırlı madde: Doğru / Yanlış / Eksik
    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi — İlçe: Beyoğlu.")
    assert done["status"] == "completed" and done["coverage"]["verified"] is True and done["warnings"] == []
    assert tok == done["answer_text"] == db["content"]

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi — İlçe: Kadıköy.")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy", "İlçe: Kadıköy"])

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi — İlçe: —")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["İlçe: —"])

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi — İlçe: Bilinmiyor.")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Bilinmiyor"])

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir. Atatürk Kültür Merkezi (Kadıköy).")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy"])

    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir.\n\nAtatürk Kültür Merkezi:\n- İlçe: Kadıköy")
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy"])

    # 3a) TABLO (Yatay satır tablosu): Doğru / Yanlış / Eksik
    tok, done, db = _run_case(
        "| Saat | Mekân | İlçe |\n"
        "|---|---|---|\n"
        "| 10:15 | Atatürk Kültür Merkezi | Beyoğlu |"
    )
    assert done["status"] == "completed" and done["coverage"]["verified"] is True and done["warnings"] == []
    assert tok == done["answer_text"] == db["content"]

    tok, done, db = _run_case(
        "| Saat | Mekân | İlçe |\n"
        "|---|---|---|\n"
        "| 10:15 | Atatürk Kültür Merkezi | Kadıköy |"
    )
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy", "| Saat | Mekân | İlçe |"])

    tok, done, db = _run_case(
        "| Saat | Mekân | İlçe |\n"
        "|---|---|---|\n"
        "| 10:15 | Atatürk Kültür Merkezi | Bilinmiyor |"
    )
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Bilinmiyor", "| Saat | Mekân | İlçe |"])

    # 3b) TABLO (Dikey anahtar/değer tablosu): Doğru / Yanlış / Eksik
    tok, done, db = _run_case(
        "| Bilgi | Değer |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| Mekân | Atatürk Kültür Merkezi |\n"
        "| İlçe | Beyoğlu |"
    )
    assert done["status"] == "completed" and done["coverage"]["verified"] is True and done["warnings"] == []
    assert tok == done["answer_text"] == db["content"]

    tok, done, db = _run_case(
        "| Bilgi | Değer |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| Mekân | Atatürk Kültür Merkezi |\n"
        "| İlçe | Kadıköy |"
    )
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Kadıköy"])
    assert "| Saat | 10:15 |" in done["answer_text"]
    assert "| Mekân | Atatürk Kültür Merkezi |" in done["answer_text"]

    tok, done, db = _run_case(
        "| Bilgi | Değer |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| Mekân | Atatürk Kültür Merkezi |\n"
        "| İlçe | Bilinmiyor |"
    )
    _assert_partial_with_clock(tok, done, db, forbidden_substrings=["Bilinmiyor"])
    assert "| Saat | 10:15 |" in done["answer_text"]

    tok, done, db = _run_case(
        "| Bilgi | Değer |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| Mekân | Atatürk Kültür Merkezi |"
    )
    _assert_partial_with_clock(tok, done, db)
    assert "| Saat | 10:15 |" in done["answer_text"]
    assert "| Mekân | Atatürk Kültür Merkezi |" in done["answer_text"]

    # 4) YALNIZ SAAT: Web kanıtı varken model yanıtında yalnızca saat yer alırsa saat korunur, konum partial + destekli not eklenir
    tok, done, db = _run_case("İstanbul'da şu an saat 10:15'tir.")
    _assert_partial_with_clock(tok, done, db)


def test_011_location_positive_match_matrix_second_synthetic_venue(tmp_path: Path) -> None:
    """Bölüm 16 genelliği: İkinci sentetik mekân (Kuzey Marina Sanat Galerisi — İzmir/Urla) üzerinde Etiket/Değer, sütun başlığı mekân olan Tablo ve Yalnız saat doğrulaması."""
    client, main_vm, _ = _build_temp_app(tmp_path, db_name="b16_loc_matrix_synth.db")
    main_vm.query_vm.assistant_service.clock_provider = lambda tz=None: datetime(
        2026, 11, 27, 7, 15, 0, tzinfo=timezone.utc
    )
    synth_q = "İstanbul'da şu an saat kaç ve Kuzey Marina Sanat Galerisi nerededir?"
    synth_item = {
        "title": "Kuzey Marina Sanat Galerisi — İzmir Kültür Rehberi",
        "url": "https://kultur.example.org/kuzey-marina",
        "snippet": "Kuzey Marina Sanat Galerisi, İzmir'in Urla ilçesindeki İskele Mahallesi'nde yer alan sergi alanıdır.",
        "excerpt": "Urla ilçesi İskele Mahallesi sahil hattında konumlanmaktadır.",
        "accessed_at": "2026-11-27T07:15:00Z",
    }

    def _run_synth_case(final_reply: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]
        main_vm.query_vm.assistant_service.web_search = _CountingFakeWebSearch(
            mode="ok",
            default_items=[synth_item],
        )
        main_vm.engine.provider = _ScriptedAssistantProvider(
            lambda p, idx: json.dumps(
                {
                    "subgoals": ["İstanbul sistem saati", "Kuzey Marina Sanat Galerisi konumu"],
                    "tool_calls": [
                        {"tool": "get_current_time", "args": {"timezone": "Europe/Istanbul"}},
                        {"tool": "web_search", "args": {"query": "Kuzey Marina Sanat Galerisi nerede"}},
                    ],
                },
                ensure_ascii=False,
            )
            if "ARAÇ SONUCU" not in p
            else final_reply
        )
        evs = _stream_assistant_raw_events(
            client,
            question=synth_q,
            session_id=sid,
            allow_web_search=True,
            allow_archive_search=False,
        )
        tok = "".join(str(e.get("delta") or "") for e in evs if e.get("type") == "token")
        done = [e for e in evs if e.get("type") == "done"][-1]["payload"]
        db = [m for m in client.get(f"/api/chats/{sid}").json()["messages"] if m["role"] == "assistant"][-1]
        return tok, done, db

    # Etiket/Değer doğru ('Urla'dadır' ekli yazım dahil) -> completed, verified=True
    tok_ok, done_ok, db_ok = _run_synth_case(
        "İstanbul'da şu an saat 10:15'tir. Kuzey Marina Sanat Galerisi — İlçe: Urla'dadır."
    )
    assert done_ok["status"] == "completed" and done_ok["coverage"]["verified"] is True
    assert tok_ok == done_ok["answer_text"] == db_ok["content"]

    # Etiket/Değer yanlış ('Bornova') -> partial, Bornova temizlenir, saat ve Urla korunur
    tok_bad, done_bad, db_bad = _run_synth_case(
        "İstanbul'da şu an saat 10:15'tir. Kuzey Marina Sanat Galerisi — İlçe: Bornova."
    )
    assert done_bad["status"] == "partial" and done_bad["coverage"]["verified"] is False
    assert "Bornova" not in tok_bad and "Bornova" not in done_bad["answer_text"] and "Bornova" not in db_bad["content"]
    assert "10:15" in done_bad["answer_text"] and "Urla" in done_bad["answer_text"]
    assert tok_bad == done_bad["answer_text"] == db_bad["content"]

    # Mekân sütun başlıklı tablo (doğru vs yanlış)
    tok_tbl_ok, done_tbl_ok, db_tbl_ok = _run_synth_case(
        "| Alan | Kuzey Marina Sanat Galerisi |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| İlçe | Urla |"
    )
    assert done_tbl_ok["status"] == "completed" and done_tbl_ok["coverage"]["verified"] is True
    assert tok_tbl_ok == done_tbl_ok["answer_text"] == db_tbl_ok["content"]

    tok_tbl_bad, done_tbl_bad, db_tbl_bad = _run_synth_case(
        "| Alan | Kuzey Marina Sanat Galerisi |\n"
        "|---|---|\n"
        "| Saat | 10:15 |\n"
        "| İlçe | Bornova |"
    )
    assert done_tbl_bad["status"] == "partial" and done_tbl_bad["coverage"]["verified"] is False
    assert "Bornova" not in tok_tbl_bad and "Bornova" not in done_tbl_bad["answer_text"] and "Bornova" not in db_tbl_bad["content"]
    assert "| Saat | 10:15 |" in done_tbl_bad["answer_text"] and "Urla" in done_tbl_bad["answer_text"]
    assert tok_tbl_bad == done_tbl_bad["answer_text"] == db_tbl_bad["content"]

    # Yalnız saat -> partial, clock=True, Urla destek notu
    tok_clk, done_clk, db_clk = _run_synth_case("İstanbul'da şu an saat 10:15'tir.")
    assert done_clk["status"] == "partial" and done_clk["coverage"]["verified"] is False
    gc_clk = done_clk["coverage"]["execution_plan"]["grounding_check"]
    assert any(tc["kind"] == "clock" and tc["verified"] is True for tc in gc_clk["target_checks"])
    assert any(tc["label"] == "Kuzey Marina Sanat Galerisi" and tc["verified"] is False for tc in gc_clk["target_checks"])
    assert "10:15" in done_clk["answer_text"] and "Urla" in done_clk["answer_text"]
    assert tok_clk == done_clk["answer_text"] == db_clk["content"]



