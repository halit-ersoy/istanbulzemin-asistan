"""Çevrimdışı eski regresyon testleri için belirlenimci (offline) araç-çağrılı model taklit yardımcısı.

Yalnızca test ortamında kullanılır; üretim kodunda seçili modelin yerine geçmez.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from models.catalog_model import normalize_turkish
from services.bulk_research_service import is_bulk_research_request
from services.conversation_context_service import ConversationContextService
from services.official_document_service import (
    ASSISTANT_IDENTITY_ANSWER,
    OfficialDocumentService,
    detect_tc_preference,
    is_assistant_identity_question,
)
from services.person_field_table_service import (
    parse_explicit_person_field_request,
    parse_person_profile_request,
)


def extract_prompt_sections(prompt: str) -> tuple[str, str, str]:
    """_build_agent_prompt çıktısından (user_question, context_block, turn_suffix) ayrıştırır."""
    raw = str(prompt or "")
    q_marker = "\nKULLANICI İSTEĞİ: "
    q_idx = raw.rfind(q_marker)
    if q_idx == -1:
        return raw.strip(), "", ""

    ctx_block = ""
    ctx_marker = "\n\nOTURUM BAĞLAMI:\n"
    c_idx = raw.rfind(ctx_marker, 0, q_idx)
    if c_idx != -1:
        ctx_block = raw[c_idx + len(ctx_marker) : q_idx]

    turn_suffix = raw[q_idx + len(q_marker) :]
    end_candidates = [
        turn_suffix.find("\n\n[ASİSTAN ARAÇ ÇAĞRISI]"),
        turn_suffix.find("\n\n[ASİSTAN TASLAK YANITI]"),
        turn_suffix.find("\n\n[SİSTEM HATIRLATMASI]"),
        turn_suffix.find("\n\nYANIT VEYA ARAÇ ÇAĞRISI:"),
    ]
    valid_ends = [idx for idx in end_candidates if idx != -1]
    q_end = min(valid_ends) if valid_ends else len(turn_suffix)
    user_q = turn_suffix[:q_end].strip()
    return user_q, ctx_block, turn_suffix


def build_two_paragraph_technical_draft(raw_q: str, ctx_block: str = "") -> str:
    """Oturum devamlılığı testlerindeki iki paragraflık ilk özgün teknik yazı yanıtını üretir."""
    company: Optional[str] = None
    project: Optional[str] = None
    m_comp = re.search(r"Firma:\s*İlk='([^']*)'\s*->\s*Güncel='([^']*)'", ctx_block)
    if m_comp:
        cur_c = m_comp.group(2).strip()
        ini_c = m_comp.group(1).strip()
        company = (cur_c if cur_c and cur_c != "-" else None) or (ini_c if ini_c and ini_c != "-" else None)
    m_proj = re.search(r"Proje:\s*İlk='([^']*)'\s*->\s*Güncel='([^']*)'", ctx_block)
    if m_proj:
        cur_p = m_proj.group(2).strip()
        ini_p = m_proj.group(1).strip()
        project = (cur_p if cur_p and cur_p != "-" else None) or (ini_p if ini_p and ini_p != "-" else None)

    company = company or ConversationContextService._extract_company_mention(raw_q) or "İlgili Firma"
    project = project or ConversationContextService._extract_project_mention(raw_q) or "İlgili Proje Sahası"

    p1 = (
        f"{company} bünyesinde yürütülen {project} kapsamında geoteknik etüt, zemin iyileştirme, "
        f"iksa ve derin kazı imalatları onaylı uygulama projelerine ve teknik şartnamelere uygun olarak "
        f"planlanmış olup saha mühendislik ekiplerimiz tarafından kalite kontrol süreçleri titizlikle sürdürülmektedir."
    )
    p2 = (
        f"{project} sahasında gerçekleştirilen sondaj, inklinometre okumaları ve laboratuvar deney sonuçları "
        f"düzenli olarak kayıt altına alınmakta; iş sağlığı ve güvenliği standartları çerçevesinde tüm "
        f"imalat adımları {company} teknik koordinasyon birimi tarafından haftalık ilerleme raporlarıyla "
        f"ilgili paydaşlara sunulmaktadır. Ayrıca sahadaki zemin deformasyon ölçümleri ve ankraj germe testleri "
        f"her imalat kademesinde bağımsız denetim protokollerine göre doğrulanarak arşivlenmektedir."
    )
    return f"### {project} Teknik Bilgilendirme Yazısı\n\n{p1}\n\n{p2}"


def build_mock_assistant_response(prompt: str, *, allow_single_person: bool = False) -> Optional[str]:
    """Eski kabul testlerindeki promptları uygun araç çağrısına veya beklenen düz metne dönüştürür.

    Eşleşen eski iş akışı yoksa None döner.
    """
    user_q, ctx_block, turn_suffix = extract_prompt_sections(prompt)
    norm_q = normalize_turkish(user_q.lower().replace("’", "'"))

    # 1. Araç sonucu geri döndüyse modeli taklit ederek nihai metni sun
    tool_results = list(
        re.finditer(
            r"\[ARAÇ SONUCU \(([^)]+)\)\]\n(.*?)(?=\n\n\[(?:ASİSTAN|ARAÇ SONUCU|SİSTEM)|\n\nYANIT VEYA ARAÇ ÇAĞRISI:|$)",
            turn_suffix,
            flags=re.DOTALL,
        )
    )
    if tool_results:
        last_tool = tool_results[-1].group(1).strip().lower()
        last_body = tool_results[-1].group(2).strip()
        if last_tool == "recall_session_history":
            return last_body
        if last_tool in {
            "research_person_profiles",
            "run_bulk_archive_research",
            "prepare_official_document",
            "ask_clarification",
        } or (last_tool == "edit_session_draft" and last_body.startswith("Durum:")):
            cleaned = re.sub(r"^Durum:\s*\S+\n?", "", last_body).strip()
            cleaned = re.sub(
                r"\n?\[ETKİLEŞİMLİ KART BEKLENİYOR \([^)]*\):.*?\]\s*(?=\n\[ÜRETİLEN DOSYALAR:|$)",
                "",
                cleaned,
                flags=re.DOTALL,
            ).strip()
            cleaned = re.sub(r"\n?\[ÜRETİLEN DOSYALAR:[^\]]*\]\s*$", "", cleaned, flags=re.DOTALL).strip()
            return cleaned
        if last_tool == "edit_session_draft":
            cleaned = re.sub(r"\n*\[PDF oluşturuldu:[^\]]+\]\s*$", "", last_body).strip()
            return cleaned
        if last_tool in {"read_archive_document", "search_archive"}:
            return last_body

    # 2. Doğrudan asistan kimlik sorusu
    if is_assistant_identity_question(user_q):
        return ASSISTANT_IDENTITY_ANSWER

    # 3. Bağlamda belirsiz referans uyarısı varsa ask_clarification çağır
    if "Bağlam notu (belirsiz referans):" in ctx_block:
        return json.dumps(
            {
                "tool": "ask_clarification",
                "args": {"prompt": "Lütfen hangi belgeyi veya kaydı kastettiğinizi netleştirin."},
            },
            ensure_ascii=False,
        )

    # 4. Oturum geçmişi / arşiv yeniden doğrulama / firma geri çağırma
    if "Önceki yanıttaki bilgiyi arşivden yeniden doğrulama sinyali algılandı" in ctx_block:
        return json.dumps(
            {"tool": "recall_session_history", "args": {"target": "reverify_claim"}},
            ensure_ascii=False,
        )

    if any(
        m in norm_q
        for m in (
            "ilk mesajim",
            "ilk mesajimda",
            "1. mesajim",
            "birinci mesajim",
            "ilk sorumda",
            "ilk istegimde",
            "basta ne istemistim",
            "en basta ne istemistim",
        )
    ) and not ("pdf" in norm_q or "kisalt" in norm_q or "genislet" in norm_q):
        return json.dumps(
            {"tool": "recall_session_history", "args": {"target": "first_user_message"}},
            ensure_ascii=False,
        )

    if any(
        m in norm_q
        for m in (
            "simdi hangi firmayi",
            "su an hangi firmayi",
            "hangi firmayi kullanacagiz",
            "hangi firma adini kullanacagiz",
            "hangi sirketi kullanacagiz",
            "guncel firma adi ne",
            "son firma adi ne",
        )
    ):
        return json.dumps(
            {"tool": "recall_session_history", "args": {"target": "current_company"}},
            ensure_ascii=False,
        )

    if any(
        m in norm_q
        for m in (
            "ne demistin",
            "bana ne demistin",
            "once ne cevap vermistin",
            "bana once ne cevap vermistin",
            "sen bana once ne cevap vermistin",
            "ne cevap vermistin",
            "aynen ne yazmistin",
            "bana ne yazmistin",
            "onceki yanitinda ne",
            "onceki cevabinda ne",
        )
    ) and not ("pdf" in norm_q or "kisalt" in norm_q or "genislet" in norm_q):
        return json.dumps(
            {"tool": "recall_session_history", "args": {"target": "prior_assistant"}},
            ensure_ascii=False,
        )

    # 5. Toplu arşiv araştırması (007/008)
    if is_bulk_research_request(user_q):
        return json.dumps(
            {"tool": "run_bulk_archive_research", "args": {"question": user_q}},
            ensure_ascii=False,
        )

    # 6. Hedef taslak üzerinde düzenleme / PDF'ye çevirme / T.C. ekleme
    has_target_draft = "HEDEF TASLAK (" in ctx_block
    tc_req_now, tc_sup_now = detect_tc_preference(user_q)
    is_edit_followup = has_target_draft and (
        tc_req_now
        or tc_sup_now
        or any(
            m in norm_q
            for m in (
                "bunu pdf",
                "bu yaziyi pdf",
                "bu metni pdf",
                "verdigin yanit",
                "verdigin cevab",
                "verdigin cevap",
                "yazdigin yanit",
                "yazdigin cevab",
                "yazdigin cevap",
                "pdf yap",
                "pdf'e cevir",
                "pdfe cevir",
                "paragraf",
                "kisalt",
                "genislet",
                "detaylandir",
                "tarihi kaldir",
                "tarihsiz",
                "guncel firma",
                "yeni firma",
                "tc ekle",
                "t.c. ekle",
                "tc si de",
                "tc'si de",
            )
        )
    )
    if is_edit_followup:
        return json.dumps(
            {"tool": "edit_session_draft", "args": {"instruction": user_q}},
            ensure_ascii=False,
        )

    # 7. İki paragraflık ilk özgün yazı taslağı (dosya/resmi atama değilse)
    if (
        "iki paragraf" in norm_q
        and "pdf" not in norm_q
        and "atama" not in norm_q
        and "gorevlendirme" not in norm_q
    ):
        return build_two_paragraph_technical_draft(user_q, ctx_block)

    # 8. Resmî atama/görevlendirme yazısı
    if OfficialDocumentService.is_official_letter_workflow_request(user_q):
        return json.dumps(
            {"tool": "prepare_official_document", "args": {"kind": "official_letter", "question": user_q}},
            ensure_ascii=False,
        )

    # 9. Genel PDF tercih kartı veya şablonsuz PDF akışı
    if OfficialDocumentService.is_general_pdf_preference_workflow_request(
        user_q,
        export_pdf=("teslim sure" in norm_q and "karsilastir" in norm_q),
    ):
        return json.dumps(
            {"tool": "prepare_official_document", "args": {"kind": "general_pdf", "question": user_q}},
            ensure_ascii=False,
        )

    # 10. Kişi profili / T.C. alan tablosu araştırması (008 / 010)
    is_010_followup = any(
        m in norm_q
        for m in (
            "bu tarzda",
            "ayni tarzda",
            "ayni bicimde",
            "ayni formatta",
            "birincisini",
            "ikincisini",
            "ucuncusunu",
            "bu uc kisi",
        )
    )
    if (
        is_010_followup
        or parse_explicit_person_field_request(user_q) is not None
        or parse_person_profile_request(user_q, allow_single=allow_single_person) is not None
    ):
        return json.dumps(
            {"tool": "research_person_profiles", "args": {"question": user_q}},
            ensure_ascii=False,
        )

    return None


class OfflineToolMockProvider:
    """Eski UI/iş-akışı testleri için canlı Ollama'ya çıkmayan araç-çağrılı sağlayıcı."""

    ollama_model = "qwen3:8b"
    gemini_model = "gemini-2.5-flash"
    think_enabled = False

    def __init__(self, *, allow_single_person: bool = False) -> None:
        self._allow_single_person = allow_single_person

    def get_think_enabled(self) -> bool:
        return self.think_enabled

    def call_ollama_api(self, prompt: str, **kwargs: Any) -> str:
        return ""

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        ans = build_mock_assistant_response(prompt, allow_single_person=self._allow_single_person)
        yield {"type": "token", "delta": ans if ans is not None else "Kısa test yanıtı."}

    def call_gemini_api(self, prompt: str, **kwargs: Any) -> str:
        return ""

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        ans = build_mock_assistant_response(prompt, allow_single_person=self._allow_single_person)
        yield {"type": "token", "delta": ans if ans is not None else "Kısa test yanıtı."}

    def _strip_thinking_trace(self, text: str) -> str:
        return str(text or "")

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": True, "model": self.gemini_model}


class OfflineDummyOllama:
    embedding_model = "nomic-embed-text"
    llm_model = "qwen3:8b"
    deep_think_enabled = False
    vector_dim = 64
    expected_model_digest = None

    def is_running(self) -> bool:
        return False

    def is_available(self) -> bool:
        return False

    def list_models(self) -> list[str]:
        return []

    def list_local_llm_models(self) -> list[str]:
        return []

    def readiness(self) -> dict[str, Any]:
        return {"online": False}

    def embedding_readiness(self) -> dict[str, Any]:
        return {"ready": False, "online": False}

    @staticmethod
    def is_embeddinggemma2_model(model_name: Optional[str] = None) -> bool:
        return False

    def embed_text(self, text: str, **kwargs: Any) -> list[float]:
        vec = [0.0] * self.vector_dim
        if self.vector_dim > 0:
            vec[0] = 1.0
        return vec

    def embed_texts(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        return [self.embed_text(t, **kwargs) for t in texts]


def install_offline_mock_provider(
    vm: Any,
    *,
    mock_ollama: bool = True,
    allow_single_person: bool = False,
) -> OfflineToolMockProvider:
    """MainViewModel üzerindeki tüm servisleri çevrimdışı araç-çağrılı mock sağlayıcıya bağlar."""
    prov = OfflineToolMockProvider(allow_single_person=allow_single_person)
    vm.engine.provider = prov
    if mock_ollama:
        vm.engine.ollama = OfflineDummyOllama()
    asst = getattr(getattr(vm, "query_vm", None), "assistant_service", None)
    if asst is not None:
        asst.chat_title_service.provider = prov
        if mock_ollama:
            asst.chat_title_service.ollama = vm.engine.ollama
        asst.official_doc_service.set_llm_provider(prov, vm.engine.ollama)
        asst.bulk_research_service.provider = prov
        if mock_ollama:
            asst.bulk_research_service.ollama = vm.engine.ollama
    return prov
