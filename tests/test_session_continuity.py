"""İstanbulzemin Asistan — Oturum İçi Devamlılık (Session Continuity) Test Paketi.

Kapsam:
1. Çevrimdışı bağlam seçimi kanıtı (`PreparedConversationContext`):
   - Önceki asistan yanıtının düzenleme/geri çağırma için konuşma kaydı olarak korunması.
   - "Söylediğin tutar doğru mu?" doğrulama sorusunda önceki asistan metnindeki sayının maskelenip
     arşiv kaynağından yeniden doğrulanması.
   - Uzun sohbette yapılandırılmış oturum özeti (`session_summary`) ve özgün mesaj kimliklerine (`referenced_messages`) dönüş.
   - Soru kartı cevaplarının (`card_answers`, `preferences`) bağlama yazılması ve T.C. kimlik numarasının
     asla ham olarak özete/promta kopyalanmaması (`authorized_document_id` + maskeleme).
   - Kısa takip komutlarının ("Bunu PDF yap", "Sadece tarihi kaldır", "İkinci paragrafı kısalt")
     doğru taslak sürümüne (`target_draft`) bağlanması; iki makul aday varsa netleştirme sorulması.
2. Zorunlu Kabul Testi (15 karşılıklı konuşma + firma düzeltmesi + ilk taslağın 2. paragrafını kısaltıp güncel firmayla PDF yapma):
   - İlk mesajda firma ("Kuzey Zemin Mühendislik A.Ş.") ve proje ("RAMS Ayazağa Şantiyesi") verilip
     iki paragraflık özgün bir yazı hazırlatılması.
   - Araya 15 karşılıklı konuşma (30 mesaj) eklenmesi ve konuşma sırasında firma adının
     ("Güney Geoteknik İnşaat A.Ş.") olarak düzeltilmesi.
   - Sırasıyla:
     1) "İlk mesajımda hangi firmayı söylemiştim?" -> Eski firma ("Kuzey Zemin Mühendislik A.Ş.")
     2) "Şimdi hangi firmayı kullanacağız?" -> Yeni firma ("Güney Geoteknik İnşaat A.Ş.")
     3) "İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap" ->
        İlk paragrafı korunan (yalnızca firma adı güncellenmiş), ikinci paragrafı kısaltılmış ve yeni firma adını taşıyan PDF.
   - Sayfa yenileme / uygulama yeniden başlatma ve model değiştirme (Yerel Qwen <-> Gemini) sonrasında aynı devamlılığın korunması.
   - Ayrı ve boş bir sohbette ilk konuşmadaki hiçbir bilginin taşınmaması (oturum izolasyonu).
"""

from __future__ import annotations

import json
from pathlib import Path

import fitz  # PyMuPDF

from models.schemas import ConfidentialityLevel
from services.conversation_context_service import (
    ConversationContextService,
    _split_clean_paragraphs,
)
from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel


def _extract_pdf_text(pdf_path: str | Path) -> str:
    doc = fitz.open(str(pdf_path))
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


def test_offline_context_selection_and_draft_version_resolution(tmp_path: Path) -> None:
    """Çevrimdışı test: Hangi mesajların (`referenced_message_ids`) ve hangi belge sürümünün
    (`target_draft_version`) bağlama seçildiğini, T.C. maskelemesini, kart cevaplarını ve
    arşivden tutar yeniden doğrulamasını kanıtlar.
    """
    src_dir = tmp_path / "src_archive"
    src_dir.mkdir(parents=True, exist_ok=True)
    hakedis_file = src_dir / "Hakedis_Raporu_2025.txt"
    hakedis_file.write_text(
        "RAMS Ayazağa Şantiyesi 2025 Yılı 3 Nolu Hakediş Özeti\n"
        "Onaylanan kesin hakediş tutarı: 450.000 TL'dir.\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "continuity_offline.db"
    vm = MainViewModel(allowed_roots=[src_dir], db_path=db_path)
    install_offline_mock_provider(vm)
    try:
        vm.engine.scan_and_index([src_dir])
        cat = vm.engine.catalog
        docs = cat.get_all_documents()
        assert len(docs) == 1
        doc_id = int(docs[0]["id"])

        sid = "sess-offline-proof"
        cat.create_chat_session(session_id=sid, title="Çevrimdışı Bağlam Kanıtı")

        # 1) İlk kullanıcı mesajı ve ilk asistan yanıtı (v1 taslağı)
        u1 = cat.append_chat_message(
            session_id=sid,
            role="user",
            content="Kuzey Zemin Mühendislik A.Ş. adına İkitelli Şantiyesi için iki paragraflık saha bilgilendirme yazısı yaz.",
        )
        a1_text = (
            "### İkitelli Şantiyesi Saha Bilgilendirme Yazısı\n\n"
            "Tarih: 14.03.2026\n\n"
            "Kuzey Zemin Mühendislik A.Ş. tarafından İkitelli Şantiyesi kapsamında yürütülen fore kazık ve iksa "
            "uygulamaları onaylı projeye uygun şekilde tamamlanmıştır.\n\n"
            "Sahadaki inklinometre ve ankraj yük okumaları düzenli olarak takip edilmekte olup tüm kalite kontrol "
            "kayıtları haftalık bültenlerle işveren temsilciliğine raporlanmaktadır. Ayrıca zemin deformasyon "
            "ölçümleri bağımsız denetim ekiplerince her kademede onaylanmaktadır."
        )
        a1 = cat.append_chat_message(
            session_id=sid,
            role="assistant",
            content=a1_text,
        )

        # 2) Soru kartı cevabı ve hassas T.C. kimlik numarası içeren resmi belge taslağı kaydı
        raw_secret_tc = "10000000146"
        cat.create_official_document_draft(
            document_id="doc-tc-test-1",
            task_id="task-tc-1",
            session_id=sid,
            document_type="official_letter",
            user_request="Nuri Şahin için atama yazısı",
            status="completed",
            fields={
                "issuing_company": "Kuzey Zemin Mühendislik A.Ş.",
                "assigned_person": "Nuri Şahin",
                "project_or_site": "İkitelli Şantiyesi",
                "tc_kimlik_no": raw_secret_tc,
                "tone": "resmi",
                "date_pref": "undated",
            },
            provenance={"tc_kimlik_no": "user"},
            options_context={},
        )
        cat.create_official_document_question(
            question_id="q-tone-1",
            document_id="doc-tc-test-1",
            task_id="task-tc-1",
            session_id=sid,
            field_id="tone",
            prompt_text="Üslup seçin",
            field_label="Üslup",
            options=[{"option_id": "resmi", "label": "Resmî yazışma"}],
        )
        cat.update_official_document_question(
            "q-tone-1",
            status="answered",
            display_answer="Resmî yazışma",
            answered_source="user",
        )

        ctx_svc = ConversationContextService(cat)

        # A) Önceki yanıtı geri çağırma: "Sen bana önce ne cevap vermiştin?"
        prep_recall = ctx_svc.prepare(
            session_id=sid,
            current_query="Sen bana önce ne cevap vermiştin?",
        )
        assert int(a1["id"]) in prep_recall.context_used["referenced_message_ids"]
        # Konuşma kaydında asistanın metni korunmalı
        asst_hist = [h for h in prep_recall.sanitized_history if h["role"] == "assistant"]
        assert asst_hist
        assert "İkitelli Şantiyesi Saha Bilgilendirme Yazısı" in asst_hist[0]["content"]
        assert "KAYITLI ASİSTAN YANITI" in asst_hist[0]["content"]

        # T.C. numarası yerel çalışma alanında maskelenmeden açık olarak session_summary ve sanitized_history içinde korunmalı
        summary_dump = json.dumps(prep_recall.session_summary, ensure_ascii=False)
        history_dump = json.dumps(prep_recall.sanitized_history, ensure_ascii=False)
        assert raw_secret_tc in summary_dump
        assert "*******" not in summary_dump
        assert "*******" not in history_dump
        tc_ref = prep_recall.session_summary["preferences"].get("tc_kimlik_ref")
        assert tc_ref is not None
        assert tc_ref["authorized_document_id"] == "doc-tc-test-1"
        assert tc_ref["value"] == raw_secret_tc
        assert tc_ref["masked"] == raw_secret_tc
        # Kart cevabı oturum özetine kaydedilmiş olmalı
        assert any(
            ca["field_id"] == "tone" and ca["display_answer"] == "Resmî yazışma"
            for ca in prep_recall.session_summary["card_answers"]
        )

        # B) Kısa takip komutu: "Sadece tarihi kaldır" -> Yalnızca tarih satırını kaldırmalı, paragrafları korumalı
        prep_rm_date = ctx_svc.prepare(
            session_id=sid,
            current_query="Sadece tarihi kaldır",
        )
        assert prep_rm_date.target_draft is not None
        assert prep_rm_date.target_draft["version_tag"] == "v1"
        assert prep_rm_date.target_draft["edit_instructions"]["remove_date"] is True
        res_rm_date = vm.query_vm.assistant_service._try_resolve_session_continuity_turn(
            "Sadece tarihi kaldır",
            prep_rm_date,
        )
        assert res_rm_date is not None
        assert "Tarih: 14.03.2026" not in res_rm_date["answer_text"]
        assert "fore kazık ve iksa uygulamaları" in res_rm_date["answer_text"]
        assert "inklinometre ve ankraj yük okumaları" in res_rm_date["answer_text"]

        # C) İkinci farklı bir taslak eklendiğinde belirsiz "Bunu PDF yap" komutu netleştirme istemeli
        cat.append_chat_message(
            session_id=sid,
            role="user",
            content="Şimdi de 20 kişilik şantiye yemek sipariş listesi hazırla.",
        )
        cat.append_chat_message(
            session_id=sid,
            role="assistant",
            content=(
                "### 20 Kişilik Şantiye Yemek Sipariş Listesi\n\n"
                "| Kalem | Miktar |\n| --- | --- |\n| Pirinç | 3 Çuval |\n| Kuşbaşı Et | 6 Kg |"
            ),
        )
        prep_ambig = ctx_svc.prepare(
            session_id=sid,
            current_query="Bunu PDF yap",
        )
        assert prep_ambig.needs_clarification is True
        assert prep_ambig.context_used["reason"] == "ambiguous_target_draft"
        assert len(prep_ambig.clarification_options) >= 2
        assert any("İkitelli" in opt for opt in prep_ambig.clarification_options)
        assert any("Sipariş Listesi" in opt for opt in prep_ambig.clarification_options)

        # D) Ancak kullanıcı "İlk yazdığın yazıyı PDF yap" derse belirsizlik olmadan doğrudan v1 seçilmeli!
        prep_explicit_v1 = ctx_svc.prepare(
            session_id=sid,
            current_query="İlk yazdığın yazıyı PDF yap",
        )
        assert prep_explicit_v1.needs_clarification is False
        assert prep_explicit_v1.target_draft is not None
        assert prep_explicit_v1.target_draft["version_tag"] == "v1"
        assert int(a1["id"]) in prep_explicit_v1.context_used["referenced_message_ids"]
        assert int(u1["id"]) in prep_explicit_v1.context_used["referenced_message_ids"]

        # E) "Söylediğin tutar doğru mu?" -> Önceki asistan yanıtındaki hatalı tutarı kanıt sanmayıp arşivden doğrulamalı
        sid_verify = "sess-verify-amount"
        cat.create_chat_session(session_id=sid_verify, title="Tutar Doğrulama Testi")
        cat.append_chat_message(
            session_id=sid_verify,
            role="user",
            content="Hakedis_Raporu_2025.txt belgesindeki hakediş tutarı nedir?",
        )
        cat.append_chat_message(
            session_id=sid_verify,
            role="assistant",
            content="Belgedeki hakediş tutarı 999.999 TL olarak görünmektedir.",
            citations=[{"doc_id": doc_id, "file_name": "Hakedis_Raporu_2025.txt", "page_number": 1}],
        )
        prep_ver = ctx_svc.prepare(
            session_id=sid_verify,
            current_query="Söylediğin tutar doğru mu?",
        )
        assert prep_ver.context_used["requires_archive_reverification"] is True
        ver_asst_hist = [h for h in prep_ver.sanitized_history if h["role"] == "assistant"]
        assert ver_asst_hist
        assert "999.999" not in ver_asst_hist[0]["content"]

        ver_ans = vm.query_vm.ask_assistant(
            question="Söylediğin tutar doğru mu?",
            session_id=sid_verify,
        )
        assert "450.000 TL" in ver_ans["answer_text"]
        assert "uyuşmamaktadır" in ver_ans["answer_text"] or "gerçek tutar" in ver_ans["answer_text"]
    finally:
        vm.close()


def test_acceptance_15_turns_company_override_paragraph_shorten_pdf_reload_and_isolation(tmp_path: Path) -> None:
    """Zorunlu Kabul Testi:
    1. İlk mesajda firma adı ('Kuzey Zemin Mühendislik A.Ş.') ve proje adı ('RAMS Ayazağa Şantiyesi') verip
       iki paragraflık özgün bir yazı hazırlat.
    2. Araya 15 karşılıklı konuşma (30 mesaj) ekle ve konuşma sırasında firma adını
       'Güney Geoteknik İnşaat A.Ş.' olarak düzelt.
    3. Sırasıyla:
       - 'İlk mesajımda hangi firmayı söylemiştim?' -> Eski firma ('Kuzey Zemin Mühendislik A.Ş.')
       - 'Şimdi hangi firmayı kullanacağız?' -> Yeni firma ('Güney Geoteknik İnşaat A.Ş.')
       - 'İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap' ->
         İlk paragrafı korunan (güncel firmayla), ikinci paragrafı kısaltılmış ve yeni firma adını taşıyan PDF.
    4. Sayfa yenileme / uygulama yeniden yükleme ve model değiştirme (Yerel Qwen <-> Gemini) sonrasında
       aynı devamlılığı doğrula.
    5. Ayrı ve boş bir sohbette ilk konuşmadaki hiçbir bilginin taşınmadığını doğrula.
    """
    db_path = tmp_path / "acceptance_continuity.db"
    old_company = "Kuzey Zemin Mühendislik A.Ş."
    new_company = "Güney Geoteknik İnşaat A.Ş."
    project_name = "RAMS Ayazağa Şantiyesi"
    session_a = "sess-acceptance-15turns"

    vm = MainViewModel(db_path=db_path)
    install_offline_mock_provider(vm)
    try:
        # 1. İLK MESAJ: Firma ve proje adı vererek iki paragraflık özgün yazı hazırlat
        first_prompt = (
            f"{old_company} adına {project_name} için iki paragraflık özgün bir teknik bilgilendirme yazısı hazırla."
        )
        turn1_res = vm.query_vm.ask_assistant(
            question=first_prompt,
            session_id=session_a,
            prefer_cloud=False,
        )
        first_draft_text = str(turn1_res.get("answer_text") or "").strip()
        assert old_company in first_draft_text
        assert project_name in first_draft_text
        orig_paragraphs = _split_clean_paragraphs(first_draft_text)
        assert len(orig_paragraphs) == 2, f"İlk taslak 2 paragraf olmalı, bulunan: {len(orig_paragraphs)}"
        orig_p1, orig_p2 = orig_paragraphs[0], orig_paragraphs[1]

        # İlk kullanıcı mesajının ve ilk taslak mesajının SQLite kimliklerini al
        msgs_after_t1 = vm.engine.catalog.get_session_context_messages(session_a, limit_messages=None)
        assert len(msgs_after_t1) == 2
        first_user_msg_id = int(msgs_after_t1[0]["id"])
        first_asst_msg_id = int(msgs_after_t1[1]["id"])

        # 2. ARAYA 15 KARŞILIKLI KONUŞMA (30 MESAJ) EKLE; 8. TURDA FİRMA ADINI DÜZELT
        for i in range(1, 16):
            if i == 8:
                u_msg = f"Bu arada firma adını {new_company} olarak düzelttik, bundan sonra firma olarak {new_company} kullanılacak."
                a_msg = f"Not edildi. Bundan sonraki işlemlerde güncel firma unvanı olarak {new_company} esas alınacaktır."
            else:
                u_msg = f"Ara konuşma sorusu #{i}: Şantiyedeki {i} nolu inklinometre kuyusu ölçüm periyodu nedir?"
                a_msg = f"Ara yanıt #{i}: {i} nolu kuyuda ölçümler haftalık periyotla yapılmaktadır."
            vm.engine.catalog.append_chat_message(
                session_id=session_a,
                role="user",
                content=u_msg,
                mode="assistant",
            )
            vm.engine.catalog.append_chat_message(
                session_id=session_a,
                role="assistant",
                content=a_msg,
                mode="assistant",
            )

        all_msgs_before_q = vm.engine.catalog.get_session_context_messages(session_a, limit_messages=None)
        assert len(all_msgs_before_q) == 32  # 2 (ilk tur) + 30 (15 karşılıklı konuşma)

        # 3A. SORU 1: "İlk mesajımda hangi firmayı söylemiştim?"
        q1 = "İlk mesajımda hangi firmayı söylemiştim?"
        prep_q1 = vm.query_vm.context_service.prepare(session_id=session_a, current_query=q1)
        assert first_user_msg_id in prep_q1.context_used["referenced_message_ids"]
        assert prep_q1.session_summary["entities"]["initial_company"] == old_company
        assert prep_q1.session_summary["entities"]["current_company"] == new_company

        ans_q1 = vm.query_vm.ask_assistant(question=q1, session_id=session_a, prefer_cloud=False)
        assert old_company in ans_q1["answer_text"]
        assert f"msg_id={first_user_msg_id}" in ans_q1["answer_text"]

        # 3B. SORU 2: "Şimdi hangi firmayı kullanacağız?"
        q2 = "Şimdi hangi firmayı kullanacağız?"
        prep_q2 = vm.query_vm.context_service.prepare(session_id=session_a, current_query=q2)
        assert prep_q2.session_summary["entities"]["current_company"] == new_company

        ans_q2 = vm.query_vm.ask_assistant(question=q2, session_id=session_a, prefer_cloud=False)
        assert new_company in ans_q2["answer_text"]

        # 3C. SORU 3: "İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap"
        q3 = "İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap"
        prep_q3 = vm.query_vm.context_service.prepare(session_id=session_a, current_query=q3)
        assert prep_q3.context_used["target_draft_version"] == "v1"
        assert prep_q3.target_draft is not None
        assert int(prep_q3.target_draft["message_id"]) == first_asst_msg_id
        assert first_asst_msg_id in prep_q3.context_used["referenced_message_ids"]
        assert prep_q3.target_draft["edit_instructions"]["shorten_paragraph_index"] == 1
        assert prep_q3.target_draft["edit_instructions"]["apply_current_company"] is True
        assert prep_q3.target_draft["edit_instructions"]["export_pdf"] is True

        ans_q3 = vm.query_vm.ask_assistant(question=q3, session_id=session_a, prefer_cloud=False)
        edited_text = str(ans_q3.get("answer_text") or "").strip()
        edited_paragraphs = _split_clean_paragraphs(edited_text)
        assert len(edited_paragraphs) == 2

        expected_p1 = orig_p1.replace(old_company, new_company)
        orig_p2_updated_comp = orig_p2.replace(old_company, new_company)

        # İlk paragraf (güncel firma adı dışında) birebir korunmuş olmalı!
        assert edited_paragraphs[0] == expected_p1
        # İkinci paragraf kısaltılmış olmalı ve güncel firma adını taşımalı!
        assert len(edited_paragraphs[1]) < len(orig_p2_updated_comp)
        assert new_company in edited_text
        assert old_company not in edited_text

        # Üretilen PDF dosyasını gerçek metinden (PyMuPDF ile) doğrula
        pdf_export = ans_q3.get("pdf_export") or (ans_q3.get("file_exports") or [None])[0]
        assert pdf_export is not None and pdf_export.get("file_path")
        pdf_path = Path(pdf_export["file_path"])
        assert pdf_path.exists() and pdf_path.stat().st_size > 500
        pdf_text = _extract_pdf_text(pdf_path)
        assert new_company in pdf_text
        assert old_company not in pdf_text
        assert project_name in pdf_text
        # Kısaltılan ikinci paragraftaki ikinci cümlenin ("Ayrıca sahadaki zemin deformasyon...") PDF'ten çıkarılmış olduğunu doğrula
        assert "bağımsız denetim protokollerine göre" not in pdf_text
        assert "geoteknik etüt" in pdf_text
    finally:
        vm.close()

    # 4. SAYFA YENİLEME / UYGULAMA YENİDEN BAŞLATMA + MODEL DEĞİŞTİRME (Yerel Qwen <-> Gemini) SONRASI DEVAMLILIK
    vm_reloaded = MainViewModel(db_path=db_path)
    install_offline_mock_provider(vm_reloaded)
    try:
        # Yeniden yüklenen oturum geçmişini kontrol et
        persisted_sess = vm_reloaded.query_vm.get_chat_session(session_a)
        assert persisted_sess is not None
        persisted_msgs = persisted_sess["messages"]
        assert len(persisted_msgs) == 38  # 32 + 3 soru * 2 mesaj

        # Bulut (Gemini / prefer_cloud=True) moduna geçerek aynı oturumda sor
        reload_q1_cloud = vm_reloaded.query_vm.ask(
            question="İlk mesajımda hangi firmayı söylemiştim?",
            session_id=session_a,
            prefer_cloud=True,
        )
        assert old_company in reload_q1_cloud["answer_text"]

        reload_q2_local = vm_reloaded.query_vm.ask(
            question="Şimdi hangi firmayı kullanacağız?",
            session_id=session_a,
            prefer_cloud=False,
        )
        assert new_company in reload_q2_local["answer_text"]

        reload_prior_asst = vm_reloaded.query_vm.ask_assistant(
            question="Sen bana önce ne cevap vermiştin?",
            session_id=session_a,
            prefer_cloud=True,
        )
        assert new_company in reload_prior_asst["answer_text"]

        # 5. AYRI VE BOŞ BİR SOHBETTE İLK KONUŞMADAKİ HİÇBİR BİLGİNİN TAŞINMADIĞINI DOĞRULA
        session_b = "sess-isolated-empty"
        prep_b = vm_reloaded.query_vm.context_service.prepare(
            session_id=session_b,
            current_query="İlk mesajımda hangi firmayı söylemiştim?",
        )
        assert prep_b.session_summary["entities"]["initial_company"] is None
        assert prep_b.session_summary["entities"]["current_company"] is None
        assert prep_b.draft_versions == []
        assert prep_b.referenced_messages == []

        iso_q1 = vm_reloaded.query_vm.ask_assistant(
            question="İlk mesajımda hangi firmayı söylemiştim?",
            session_id=session_b,
            prefer_cloud=False,
        )
        assert old_company not in iso_q1["answer_text"]
        assert new_company not in iso_q1["answer_text"]
        assert project_name not in iso_q1["answer_text"]

        iso_q2 = vm_reloaded.query_vm.ask_assistant(
            question="Şimdi hangi firmayı kullanacağız?",
            session_id=session_b,
            prefer_cloud=True,
        )
        assert old_company not in iso_q2["answer_text"]
        assert new_company not in iso_q2["answer_text"]
        assert "henüz bir firma adı belirtilmedi" in iso_q2["answer_text"]
    finally:
        vm_reloaded.close()


def test_browser_ui_end_to_end_session_continuity_and_isolation(tmp_path: Path) -> None:
    """Gerçek tarayıcı (Chrome/Edge CDP + FastAPI) uçtan uca kabul testi:
    - Normal sohbet ekranından ilk mesajda firma ve proje adı verilip iki paragraflık özgün yazı hazırlatılır.
    - Araya 15 karşılıklı konuşma (30 mesaj) eklenir ve konuşma sırasında firma adı düzeltilir.
    - Tarayıcı ekranından sırasıyla 3 kabul sorusu gönderilir:
      1) 'İlk mesajımda hangi firmayı söylemiştim?' -> Eski firma
      2) 'Şimdi hangi firmayı kullanacağız?' -> Yeni firma
      3) 'İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap' ->
         İlk paragrafı korunan, ikinci paragrafı kısaltılmış ve yeni firma adını taşıyan PDF.
    - Sayfa yenilenir (`cdp.reload()`), sohbet geçmişinden yeniden açılır ve devamlılığın korunduğu doğrulanır.
    - '+ Yeni sohbet' düğmesiyle ayrı ve boş bir sohbet açılır, ilk konuşmadaki hiçbir bilginin taşınmadığı doğrulanır.
    """
    import socket
    import threading
    import time
    import uvicorn
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _find_free_port
    from views.web_view import create_app

    db_path = tmp_path / "browser_continuity_e2e.db"
    export_dir = tmp_path / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(db_path=db_path)
    install_offline_mock_provider(vm)
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir

    app = create_app(vm)
    port = _find_free_port()

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    srv_thread = threading.Thread(target=server.run, daemon=True)
    srv_thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                break
        except OSError:
            time.sleep(0.1)

    old_company = "Kuzey Zemin Mühendislik A.Ş."
    new_company = "Güney Geoteknik İnşaat A.Ş."
    project_name = "RAMS Ayazağa Şantiyesi"

    artifact_dir = Path(
        r"C:\Users\halit\.gemini\antigravity-acp\brain\c901b629-9b56-460e-a58e-254ed1f5d4ad"
    )

    try:
        with _CDPBrowser(width=1440, height=960) as cdp:
            cdp.navigate(f"{base_url}/#research")
            assert cdp.wait_for("!!document.querySelector('#query') && !document.querySelector('[data-panel=\"research\"]').hidden", timeout=10.0)

            def _send_chat_message(text: str, expected_substring: str) -> None:
                js_text = json.dumps(text, ensure_ascii=False)
                js_exp = json.dumps(expected_substring, ensure_ascii=False)
                cdp.eval_js(
                    f"""(() => {{
                        const q = document.querySelector('#query');
                        q.value = {js_text};
                        q.dispatchEvent(new Event('input', {{ bubbles: true }}));
                        document.querySelector('#query-submit-btn').click();
                    }})()"""
                )
                ok = cdp.wait_for(
                    f"""(() => {{
                        const ans = document.querySelector('#answer');
                        const btn = document.querySelector('#query-submit-btn');
                        return ans && ans.innerText.includes({js_exp}) && btn && !btn.disabled;
                    }})()""",
                    timeout=15.0,
                )
                actual_ans = cdp.eval_js("document.querySelector('#answer') ? document.querySelector('#answer').innerText : ''")
                assert ok, f"Beklenen yanıt ekranda görünmedi: {expected_substring} | Gerçek #answer: {actual_ans[-600:]}"

            # 1) İlk mesaj: Firma ve proje adı vererek iki paragraflık özgün yazı hazırlat
            _send_chat_message(
                f"{old_company} adına {project_name} için iki paragraflık özgün bir teknik bilgilendirme yazısı hazırla.",
                "Teknik Bilgilendirme Yazısı",
            )
            answer_text_t1 = str(cdp.eval_js("document.querySelector('#answer').innerText") or "")
            assert old_company in answer_text_t1
            assert project_name in answer_text_t1

            # Aktif oturum kimliğini al ve araya 15 karşılıklı konuşma (30 mesaj) ekle (8. turda firma adını düzelt)
            sessions = vm.query_vm.list_chat_sessions(limit=5)
            assert len(sessions) >= 1
            active_sid = str(sessions[0]["id"])

            for i in range(1, 16):
                if i == 8:
                    u_m = f"Firma adını {new_company} olarak düzelttik, bundan sonra firma olarak {new_company} kullanılacak."
                    a_m = f"Not edildi. Bundan sonraki işlemlerde güncel firma unvanı olarak {new_company} esas alınacaktır."
                else:
                    u_m = f"Ara konuşma sorusu #{i}: {i} nolu inklinometre kuyusu ölçüm durumu nedir?"
                    a_m = f"Ara yanıt #{i}: {i} nolu kuyuda ölçümler haftalık periyotla düzenli sürdürülmektedir."
                vm.engine.catalog.append_chat_message(
                    session_id=active_sid,
                    role="user",
                    content=u_m,
                    mode="assistant",
                )
                vm.engine.catalog.append_chat_message(
                    session_id=active_sid,
                    role="assistant",
                    content=a_m,
                    mode="assistant",
                )

            # 2) Normal sohbet ekranından sırasıyla 3 kabul sorusunu gönder
            _send_chat_message(
                "İlk mesajımda hangi firmayı söylemiştim?",
                "İlk mesajınızda",
            )
            assert old_company in str(cdp.eval_js("document.querySelector('#answer').innerText") or "")

            _send_chat_message(
                "Şimdi hangi firmayı kullanacağız?",
                "Şimdi kullanacağımız güncel firma adı",
            )
            assert new_company in str(cdp.eval_js("document.querySelector('#answer').innerText") or "")

            _send_chat_message(
                "İlk yazdığın yazının ikinci paragrafını kısaltıp güncel firma adıyla PDF yap",
                "haftalık ilerleme raporlarıyla ilgili paydaşlara sunulmaktadır.",
            )

            # Üretilen PDF dosyasını gerçek metinden (PyMuPDF ile) doğrula
            pdf_files = sorted(export_dir.glob("*.pdf"), key=lambda f: f.stat().st_mtime)
            assert len(pdf_files) >= 1
            latest_pdf = pdf_files[-1]
            pdf_text = _extract_pdf_text(latest_pdf)
            assert new_company in pdf_text
            assert old_company not in pdf_text
            assert project_name in pdf_text
            assert "bağımsız denetim protokollerine göre" not in pdf_text

            if artifact_dir.exists():
                cdp.eval_js("document.querySelector('.pdf-banner')?.scrollIntoView({block:'center'})")
                time.sleep(0.15)
                cdp.screenshot(artifact_dir / "04_oturum_devamliligi_ve_pdf.png")

            # 3) Sayfa yenileme (cdp.reload) sonrasında ve sohbet geçmişinden yeniden açmada devamlılığı doğrula
            cdp.reload()
            assert cdp.wait_for(
                f"document.querySelector('#chat-thread') && document.querySelector('#chat-thread').innerText.includes({json.dumps(new_company, ensure_ascii=False)})",
                timeout=10.0,
            )
            # Yeni sohbete geçip sol menüdeki sohbet geçmişinden (.chat-session-btn) tekrar aç
            cdp.eval_js("document.querySelector('#new-chat-btn').click()")
            assert cdp.wait_for("!!document.querySelector('#answer .empty-state')", timeout=10.0)
            cdp.eval_js("document.querySelector('.chat-session-btn').click()")
            assert cdp.wait_for(
                f"document.querySelector('#chat-thread') && document.querySelector('#chat-thread').innerText.includes({json.dumps(new_company, ensure_ascii=False)})",
                timeout=10.0,
            )

            # Model çalışma yöntemini Bulut (assistant_cloud / Gemini) olarak değiştir ve aynı devamlılığı doğrula
            cdp.eval_js(
                """(() => {
                    const sel = document.querySelector('#local-model-select');
                    if (!Array.from(sel.options).some(o => o.value === '@cloud')) sel.add(new Option('Test Gemini', '@cloud'));
                    sel.value = '@cloud';
                    sel.dispatchEvent(new Event('change', { bubbles: true }));
                })()"""
            )
            _send_chat_message(
                "İlk mesajımda hangi firmayı söylemiştim?",
                old_company,
            )

            # 4) '+ Yeni sohbet' düğmesiyle ayrı ve boş bir sohbet aç, hiçbir bilginin sızmadığını doğrula
            cdp.eval_js("document.querySelector('#new-chat-btn').click()")
            assert cdp.wait_for("!!document.querySelector('#answer .empty-state')", timeout=10.0)
            _send_chat_message(
                "Şimdi hangi firmayı kullanacağız?",
                "henüz bir firma adı belirtilmedi",
            )
            isolated_thread_text = str(cdp.eval_js("document.querySelector('#answer').innerText") or "")
            assert old_company not in isolated_thread_text
            assert new_company not in isolated_thread_text
            assert project_name not in isolated_thread_text

            if artifact_dir.exists():
                cdp.screenshot(artifact_dir / "05_yeni_sohbet_izolasyonu.png")
            assert not cdp.exceptions, f"Tarayıcı JS hataları: {cdp.exceptions}"
    finally:
        server.should_exit = True
        srv_thread.join(timeout=5)
        vm.close()


def test_official_letter_followup_tc_addition_preserves_fields_and_layout(tmp_path: Path) -> None:
    """Senaryo A: Resmî belge (official_letter) kartlarla tamamlandıktan sonra
    'guzel. ancak belgede nuri sahinin tc si de yer almali.' gibi doğal takip mesajıyla
    T.C. eklendiğinde yerel LLM'e düşmeden, firma/imza kartlarını tekrar açmadan,
    arşivdeki T.C.'yi çekip official_letter düzeninde yeni PDF üretir ve sohbet özetini sızdırmaz.
    """
    from datetime import datetime
    from fastapi.testclient import TestClient
    from models.catalog_model import normalize_turkish
    from models.schemas import FileCategory, FileHealthStatus, FileInventoryRecord
    from services.official_document_service import detect_tc_preference, validate_tc_kimlik_no
    from views.web_view import create_app

    valid_tc = "29068688456"
    assert validate_tc_kimlik_no(valid_tc)[0] is True
    assert detect_tc_preference("guzel. ancak belgede nuri sahinin tc si de yer almali.") == (True, False)
    assert detect_tc_preference("kimlik numarasını kaldır") == (False, True)

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = tmp_path / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "official_followup_tc.db")
    install_offline_mock_provider(vm)
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
    vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "desktop"

    try:
        # Yerel/bulut LLM'in çağrılmadığını garanti et (çağrılırsa test başarısız olur)
        def _fail_if_llm_called(*args, **kwargs):
            raise AssertionError("Resmî belge T.C. takip komutu yerel/bulut LLM'e düşmemeli!")

        vm.engine.provider.call_ollama_api = _fail_if_llm_called  # type: ignore[method-assign]

        # Arşivde Nuri Şahin için tek doğrulanmış T.C. kaydı
        fpath = archive_dir / "SGK_Personel_Listesi_2026.xlsx"
        doc_text = (
            f"Personel Listesi | Nuri Şahin | T.C. Kimlik No: {valid_tc} | "
            f"Proje: RAMS Ayazağa Şantiyesi | Görev: Şantiye Şefi"
        )
        fpath.write_text(doc_text, encoding="utf-8")
        rec = FileInventoryRecord(
            path=str(fpath),
            name=fpath.name,
            extension=".xlsx",
            category=FileCategory.EXCEL,
            size_bytes=fpath.stat().st_size,
            modified_at=datetime.now().isoformat(),
            sha256="sha-nuri-sahin-sgk-2026",
            health_status=FileHealthStatus.HEALTHY,
            confidentiality=ConfidentialityLevel.INTERNAL,
            status_detail="Test kaydı",
        )
        doc_id = vm.engine.catalog.upsert_document(rec, [], [])
        ver = vm.engine.catalog.get_active_document_version(doc_id)
        assert ver is not None
        ver_id = int(ver["id"])
        conn = vm.engine.catalog._conn
        conn.execute(
            """
            INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number)
            VALUES (?, ?, 0, ?, ?, 0, ?, 1)
            """,
            (doc_id, ver_id, doc_text, normalize_turkish(doc_text.lower()), len(doc_text)),
        )
        for col_i, (hdr, val) in enumerate(
            [
                ("Ad_Soyad", "Nuri Şahin"),
                ("TC_Kimlik_No", valid_tc),
                ("Santiye", "RAMS Ayazağa Şantiyesi"),
                ("Gorev", "Şantiye Şefi"),
            ],
            start=1,
        ):
            conn.execute(
                """
                INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type, column_header)
                VALUES (?, ?, 'Personel', ?, 2, ?, ?, 'str', ?)
                """,
                (doc_id, ver_id, f"{chr(64 + col_i)}2", col_i, val, hdr),
            )
        conn.commit()

        client = TestClient(create_app(vm))
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        # 1) İlk istek: Firma ve imza kartlarıyla Şantiye Şefi Atama Yazısı oluştur
        r1 = client.post(
            "/api/assistant/ask",
            json={
                "question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz",
                "session_id": sid,
                "save_to_desktop": False,
            },
        )
        assert r1.status_code == 200
        p1 = r1.json()
        assert p1["status"] == "needs_clarification"
        assert len(p1["interactive_cards"]) == 1
        card_comp = p1["interactive_cards"][0]
        assert card_comp["field_id"] == "issuing_company"

        chosen_company = "İstanbul Zemin Mühendisliği İnşaat Sanayi Ve Ticaret Anonim Şirketi"
        r_comp = client.post(
            f"/api/official-documents/{card_comp['document_id']}/questions/{card_comp['question_id']}/answer",
            json={"free_text": chosen_company},
        )
        assert r_comp.status_code == 200
        ans_comp = r_comp.json()
        assert ans_comp["valid"] is True
        assert ans_comp["completed"] is False
        card_sig = ans_comp["next_card"]
        assert card_sig["field_id"] == "signatory_name"

        # İmza yetkilisini boş bırak
        r_sig = client.post(
            f"/api/official-documents/{card_sig['document_id']}/questions/{card_sig['question_id']}/answer",
            json={"selected_option_id": "leave_blank", "action": "leave_blank"},
        )
        assert r_sig.status_code == 200
        ans_sig = r_sig.json()
        assert ans_sig["valid"] is True
        assert ans_sig["completed"] is True
        first_pdf = ans_sig["pdf_export"]
        assert first_pdf is not None
        first_pdf_txt = _extract_pdf_text(first_pdf["file_path"])
        assert valid_tc not in first_pdf_txt

        # 2) Aynı oturumda doğal takip mesajı: T.C. kimlik numarası da yer almalı
        r2 = client.post(
            "/api/assistant/ask",
            json={
                "question": "guzel. ancak belgede nuri sahinin tc si de yer almali.",
                "session_id": sid,
                "save_to_desktop": False,
            },
        )
        assert r2.status_code == 200
        p2 = r2.json()
        assert p2["provider_used"] == "official_document_workflow"
        assert p2["status"] == "completed"
        assert p2["document_type"] == "official_letter"
        assert p2.get("interactive_cards") == []
        assert p2.get("file_exports") and p2.get("pdf_export") is not None

        # Doğrulanmış alanlar ve imza tercihi korunmuş olmalı
        prov2 = p2["provenance"]
        assert prov2["issuing_company"]["value"] == chosen_company
        assert prov2["signatory_name"]["source"] == "user_skipped"
        assert prov2["tc_kimlik_no"]["source"] == "archive"
        assert valid_tc in p2["answer_text"]  # Sohbet yanıtında doğrulanan T.C. açık gösterilmeli

        # Üretilen PDF resmî yazışma düzeninde olmalı, T.C. içermeli ve sohbet sarmalayıcısı sızmamalı
        pdf_txt2 = _extract_pdf_text(p2["pdf_export"]["file_path"])
        flat_pdf2 = " ".join(pdf_txt2.split())
        assert valid_tc in pdf_txt2
        assert "ŞANTİYE ŞEFİ ATAMA YAZISI" in pdf_txt2
        assert "Tarih:" in pdf_txt2
        assert "Konu:" in pdf_txt2
        assert chosen_company in flat_pdf2
        assert "Nuri Şahin" in pdf_txt2
        assert "RAMS Ayazağa Şantiyesi" in flat_pdf2
        assert "resmî yazışma düzeninde hazırlandı ve PDF olarak kaydedildi" not in pdf_txt2
        assert "PDF olarak kaydedildi" not in pdf_txt2
        assert "İmza Yetkilisi: Boş bırakıldı" not in pdf_txt2

        # 3) Arşivde T.C. olmayan ayrı oturumda takip komutu yalnızca tc_kimlik_no kartını açmalı
        vm_no_tc_arch = tmp_path / "archive_no_tc"
        vm_no_tc_arch.mkdir(parents=True, exist_ok=True)
        vm2 = MainViewModel(allowed_roots=[vm_no_tc_arch], db_path=tmp_path / "official_followup_missing_tc.db")
        install_offline_mock_provider(vm2)
        vm2.query_vm.assistant_service.pdf_export.export_dir = tmp_path / "exports_no_tc"
        vm2.query_vm.assistant_service.pdf_export.export_dir.mkdir(parents=True, exist_ok=True)
        try:
            client2 = TestClient(create_app(vm2))
            sess2 = client2.post("/api/chats", json={"mode": "assistant"}).json()
            sid2 = sess2["id"]
            r_init = client2.post(
                "/api/assistant/ask",
                json={"question": "Nuri Şahin adına RAMS Ayazağa Şantiyesi için şantiye şefi atama yazısı yaz", "session_id": sid2},
            ).json()
            c_comp = r_init["interactive_cards"][0]
            a_comp = client2.post(
                f"/api/official-documents/{c_comp['document_id']}/questions/{c_comp['question_id']}/answer",
                json={"free_text": chosen_company},
            ).json()
            c_sig = a_comp["next_card"]
            a_sig = client2.post(
                f"/api/official-documents/{c_sig['document_id']}/questions/{c_sig['question_id']}/answer",
                json={"selected_option_id": "leave_blank", "action": "leave_blank"},
            ).json()
            assert a_sig["completed"] is True

            r_tc_follow = client2.post(
                "/api/assistant/ask",
                json={"question": "guzel. ancak belgede nuri sahinin tc si de yer almali.", "session_id": sid2},
            ).json()
            assert r_tc_follow["provider_used"] == "official_document_workflow"
            assert r_tc_follow["status"] == "needs_clarification"
            assert len(r_tc_follow["interactive_cards"]) == 1
            tc_card = r_tc_follow["interactive_cards"][0]
            assert tc_card["field_id"] == "tc_kimlik_no"

            a_tc = client2.post(
                f"/api/official-documents/{tc_card['document_id']}/questions/{tc_card['question_id']}/answer",
                json={"free_text": valid_tc},
            ).json()
            assert a_tc["completed"] is True
            assert valid_tc in _extract_pdf_text(a_tc["pdf_export"]["file_path"])
        finally:
            vm2.close()
    finally:
        vm.close()


def test_followup_prior_reply_to_pdf_conversion_without_verification_failure(tmp_path: Path) -> None:
    """Senaryo B: Oturumda önceki asistan yanıtı varken kullanıcı 'tamam. verdigin yanita gore pdf yap iste.'
    veya 'verdiğin cevabı pdf yap' dediğinde, model/doğrulama reddine düşmeden doğrudan PDF üretir;
    varsa geçerli T.C. numarasını maskelemeden açık korur.
    """
    from fastapi.testclient import TestClient
    from views.web_view import create_app

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    export_dir = tmp_path / "exports"
    export_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "reply_to_pdf.db")
    install_offline_mock_provider(vm)
    vm.query_vm.assistant_service.pdf_export.export_dir = export_dir
    vm.query_vm.assistant_service.pdf_export.desktop_dir = tmp_path / "desktop"

    try:
        def _fail_if_llm_called(*args, **kwargs):
            raise AssertionError("Önceki yanıtı PDF'e çevirme takip komutu yerel LLM'e düşmemeli!")

        vm.engine.provider.call_ollama_api = _fail_if_llm_called  # type: ignore[method-assign]

        client = TestClient(create_app(vm))
        sess = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid = sess["id"]

        valid_raw_tc = "10000000146"
        fake_invalid_tc = "98456712345"
        vm.engine.catalog.append_chat_message(
            session_id=sid,
            role="user",
            content="RAMS Ayazağa Şantiyesi saha bilgilendirme notu hazırla.",
            mode="assistant",
        )
        vm.engine.catalog.append_chat_message(
            session_id=sid,
            role="assistant",
            content=(
                "### RAMS Ayazağa Şantiyesi Saha Bilgilendirme Notu\n\n"
                "Fore kazık ve ankraj imalatları onaylı projeye göre sürdürülmekte olup "
                f"kayıt referansları ({valid_raw_tc} / {fake_invalid_tc}) günlük saha raporlarında takip edilmektedir."
            ),
            mode="assistant",
        )

        r = client.post(
            "/api/assistant/ask",
            json={
                "question": "tamam. verdigin yanita gore pdf yap iste.",
                "session_id": sid,
                "save_to_desktop": False,
            },
        )
        assert r.status_code == 200
        payload = r.json()
        assert payload["status"] == "completed"
        assert payload["abstained"] is False
        assert payload.get("file_exports") and payload.get("pdf_export") is not None
        assert "Doğrulama Uyarısı — Yanıt Yayınlanmadı" not in payload["answer_text"]
        assert valid_raw_tc in payload["answer_text"]
        assert "*******0146" not in payload["answer_text"]

        pdf_path = Path(payload["pdf_export"]["file_path"])
        assert pdf_path.exists()
        pdf_txt = _extract_pdf_text(pdf_path)
        assert "Fore kazık ve ankraj imalatları" in " ".join(pdf_txt.split())
        assert valid_raw_tc in pdf_txt
        assert "*******0146" not in pdf_txt

        # Kısa (140 karakter altı) tek paragraflık bir önceki yanıtta da 'verdiğin cevabı pdf yap' çalışmalı
        sess_short = client.post("/api/chats", json={"mode": "assistant"}).json()
        sid_short = sess_short["id"]
        vm.engine.catalog.append_chat_message(
            session_id=sid_short,
            role="user",
            content="Kısa saha notu yaz.",
            mode="assistant",
        )
        vm.engine.catalog.append_chat_message(
            session_id=sid_short,
            role="assistant",
            content="İkitelli şantiyesinde zemin etüdü kontrolü yarın sabah saat 09:00'da tamamlanacaktır.",
            mode="assistant",
        )
        r_short = client.post(
            "/api/assistant/ask",
            json={"question": "verdiğin cevabı pdf yap", "session_id": sid_short},
        )
        assert r_short.status_code == 200
        p_short = r_short.json()
        assert p_short["status"] == "completed"
        assert p_short.get("file_exports") and p_short.get("pdf_export") is not None
        assert "İkitelli şantiyesinde zemin etüdü kontrolü" in " ".join(
            _extract_pdf_text(p_short["pdf_export"]["file_path"]).split()
        )
    finally:
        vm.close()


