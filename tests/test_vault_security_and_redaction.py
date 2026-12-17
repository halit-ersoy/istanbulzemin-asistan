"""İstanbulzemin AI — Şifre Kasası Bulut İzolasyonu, Kalıcı Maskeleme ve Dışa Aktarım Engeli Testleri."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.response_contract import build_structured_chat_sections, finalize_contract_fields
from tests.test_general_research_routing_011 import _ScriptedAssistantProvider
from tests.test_mail_assistant import _install_fast_deterministic_embeddings
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


class _CloudAwareVaultProvider(_ScriptedAssistantProvider):
    """Bulut ve yerel çağrıları ayrı ayrı izleyen test sağlayıcısı."""

    def __init__(self, handler, *, thinking_by_call: dict[int, str] | None = None) -> None:
        super().__init__(handler)
        self.cloud_prompts: list[str] = []
        self.local_prompts: list[str] = []
        self._thinking_by_call = dict(thinking_by_call or {})

    def cloud_readiness(self) -> dict[str, Any]:
        return {"ready": True, "model": "gemini-3.5-flash-lite"}

    def _select_provider(self, question: str, chunks: Any, doc_pairs: Any, doc_conf: Any, prefer_cloud: bool = True):
        return ("cloud_gemini" if prefer_cloud else "local_qwen3"), "test"

    def api_model_settings(self) -> dict[str, Any]:
        return {
            "models": [
                {"choice": "api:gemini-2.5-pro", "label": "Gemini 2.5 Pro", "ready": True},
            ]
        }

    def stream_ollama_api(self, prompt: str, **kwargs: Any):
        self.local_prompts.append(prompt)
        self.prompts.append(prompt)
        call_no = len(self.prompts)
        think_txt = self._thinking_by_call.get(call_no)
        if think_txt:
            yield {"type": "thinking", "delta": think_txt}
        out = self._handler(prompt, call_no)
        if out:
            yield {"type": "token", "delta": out}

    def stream_gemini_api(self, prompt: str, **kwargs: Any):
        self.cloud_prompts.append(prompt)
        self.prompts.append(prompt)
        out = self._handler(prompt, len(self.prompts))
        if out:
            yield {"type": "token", "delta": out}


def _build_vault_security_env(tmp_path: Path) -> tuple[MainViewModel, TestClient, Path]:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(
        allowed_roots=[archive_dir],
        db_path=tmp_path / "vault_sec.db",
        qdrant_path=tmp_path / "qdrant_sec",
        allow_cloud_for_internal=True,
        allow_cloud_for_confidential=True,
    )
    _install_fast_deterministic_embeddings(vm)
    app = create_app(vm, enforce_auth=True)
    client = TestClient(app)
    resp = client.post(
        "/api/auth/login",
        json={"email": "admin@istanbulzemin.com", "password": "12345678"},
    )
    assert resp.status_code == 200, resp.text
    return vm, client, archive_dir


def _seed_mail_vault_entry(client: TestClient, *, secret: str, title: str = "info@istanbulzemin.com") -> dict[str, Any]:
    res = client.post(
        "/api/vault/entries",
        json={
            "title": title,
            "category": "email",
            "target_name": "İstanbul Zemin Kurumsal Mail",
            "username": title,
            "password": secret,
            "notes": "Kurumsal e-posta hesabı",
            "is_shared": True,
        },
    )
    assert res.status_code == 200, res.text
    return res.json()["entry"]


def test_cloud_mode_blocks_vault_unconditionally_even_with_confidential_cloud_enabled(tmp_path: Path) -> None:
    vm, client, _ = _build_vault_security_env(tmp_path)
    secret = "IzMail!2026#Gizli99"
    try:
        _seed_mail_vault_entry(client, secret=secret)

        def respond(prompt: str, call: int) -> str:
            if call == 1:
                assert "search_password_vault" not in prompt
                return json.dumps(
                    {
                        "status_note": "Şifre kasası deneniyor…",
                        "tool": "search_password_vault",
                        "args": {"query": "istanbul zemin mail"},
                    },
                    ensure_ascii=False,
                )
            assert secret not in prompt
            return "Şifre Kasası verileri bulut modelinde kullanılamaz; lütfen yerel/paylaşılan model seçin veya Şifre Yöneticisi sekmesini açın."

        provider = _CloudAwareVaultProvider(respond)
        vm.engine.provider = provider

        resp = client.post(
            "/api/assistant/stream",
            json={
                "question": "İstanbul zeminin mail şifresine",
                "prefer_cloud": True,
                "session_id": "vault-cloud-block-s1",
            },
        )
        assert resp.status_code == 200, resp.text
        events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
        done = next(e["payload"] for e in events if e.get("type") == "done")

        assert provider.cloud_prompts, "Bulut akışı en az bir istem almalıydı."
        assert all(secret not in p for p in provider.cloud_prompts)
        assert secret not in done.get("answer_text", "")
        assert secret not in json.dumps(done, ensure_ascii=False)
        assert not any(
            isinstance(c, dict) and (c.get("source_type") == "vault" or c.get("vault_entry_id"))
            for c in (done.get("citations") or [])
        )

        exec_plan = (done.get("coverage") or {}).get("execution_plan") or {}
        rejected = exec_plan.get("rejected_tool_calls") or []
        assert any(r.get("tool") == "search_password_vault" for r in rejected)
    finally:
        vm.engine.close()


def test_synthesis_fallback_never_falls_back_to_cloud_for_vault_evidence(tmp_path: Path) -> None:
    vm, _, _ = _build_vault_security_env(tmp_path)
    try:
        provider = _CloudAwareVaultProvider(lambda prompt, call: "ok")
        fb = vm.query_vm.assistant_service._select_single_synthesis_fallback(
            provider=provider,
            provider_name="local_qwen3",
            external_choice="gemini",
            shared_choice=None,
            evidence_entries=[
                {
                    "source_type": "vault",
                    "vault_entry_id": "vlt_test_1",
                    "file_name": "Şifre Kasası: info@istanbulzemin.com",
                    "text": "Şifre: SecretFallback!2026",
                }
            ],
            sources=[
                {
                    "source_type": "vault",
                    "vault_entry_id": "vlt_test_1",
                    "file_name": "Şifre Kasası: info@istanbulzemin.com",
                }
            ],
            question="Mail şifresi ne?",
            remaining_wall_s=30.0,
        )
        assert fb is None
    finally:
        vm.engine.close()


def test_local_vault_lookup_masks_persisted_records_and_blocks_followup_cloud_leak(tmp_path: Path) -> None:
    vm, client, _ = _build_vault_security_env(tmp_path)
    secret = "IzMail#Gizli!2026"
    session_id = "vault-mask-followup-s1"
    try:
        _seed_mail_vault_entry(client, secret=secret)

        def respond(prompt: str, call: int) -> str:
            if "önceki mail şifresi" in prompt.lower() or "az önce verdiğin" in prompt.lower():
                assert secret not in prompt
                return "Önceki sohbetteki şifre güvenlik nedeniyle maskelenmiştir."
            if "[ARAÇ SONUCU (search_password_vault)]" not in prompt:
                return json.dumps(
                    {
                        "status_note": "Şifre Yöneticisi taranıyor…",
                        "tool": "search_password_vault",
                        "args": {"query": "info@istanbulzemin.com"},
                    },
                    ensure_ascii=False,
                )
            return f"`info@istanbulzemin.com` hesabının Şifre Yöneticisi'nde kayıtlı şifresi: `{secret}`"

        provider = _CloudAwareVaultProvider(
            respond,
            thinking_by_call={2: f"Kullanıcının talep ettiği kasa şifresi {secret} bulundu."},
        )
        vm.engine.provider = provider

        # 1. Yerel modda kasa sorgusu (export_pdf=True ve save_to_desktop=True ile gelse bile dışa aktarım kapalı olmalı)
        resp_local = client.post(
            "/api/assistant/stream",
            json={
                "question": "İstanbul zeminin mail şifresine",
                "session_id": session_id,
                "prefer_cloud": False,
                "export_pdf": True,
                "save_to_desktop": True,
            },
        )
        assert resp_local.status_code == 200, resp_local.text
        events = [json.loads(line) for line in resp_local.text.splitlines() if line.strip()]
        done = next(e["payload"] for e in events if e.get("type") == "done")
        vm.query_vm.assistant_service.chat_title_service.wait_for_pending(session_id, timeout=3.0)

        assert done["status"] == "completed"
        assert secret in done["answer_text"]
        assert done["provider_used"] not in {"cloud_gemini", "cloud_api"}
        assert done["coverage"]["knowledge_type"] == "vault"
        assert done["coverage"]["vault_sources_count"] >= 1
        assert done["coverage"]["response_sections"]["actions"]["can_export_report"] is False
        assert done["coverage"]["response_sections"]["actions"]["verified_exports"] == []
        assert done["file_exports"] == []
        assert done["pdf_export"] is None

        # SQLite chat_messages kaydında parola 0 kez geçmeli ve maske bulunmalı
        msg_row = vm.engine.catalog._conn.execute(
            """
            SELECT content, thinking, notes_json, citations_json, coverage_json, warnings_json
            FROM chat_messages
            WHERE session_id = ? AND role = 'assistant'
            ORDER BY id DESC LIMIT 1
            """,
            (session_id,),
        ).fetchone()
        assert msg_row is not None
        for col in ("content", "thinking", "notes_json", "citations_json", "coverage_json", "warnings_json"):
            assert secret not in str(msg_row[col] or ""), f"Parola chat_messages.{col} içine sızdı!"
        assert "••••••••" in str(msg_row["content"] or "")
        persisted_cov = json.loads(msg_row["coverage_json"] or "{}")
        short_ans = ((persisted_cov.get("response_sections") or {}).get("short_answer") or "")
        assert secret not in short_ans
        assert "••••••••" in short_ans

        # SQLite task_runs ve task_steps tablolarında parola 0 kez geçmeli
        task_row = vm.engine.catalog._conn.execute(
            "SELECT payload_json, source_versions_json FROM task_runs WHERE task_id = ?",
            (done["task_id"],),
        ).fetchone()
        assert task_row is not None
        assert secret not in str(task_row["payload_json"] or "")
        assert secret not in str(task_row["source_versions_json"] or "")
        step_rows = vm.engine.catalog._conn.execute(
            "SELECT output_json FROM task_steps WHERE task_id = ?",
            (done["task_id"],),
        ).fetchall()
        for st_row in step_rows:
            assert secret not in str(st_row["output_json"] or "")

        # 2. Aynı oturumda bulut modunda takip sorusu: prior_history üzerinden buluta sızıntı = 0
        resp_followup = client.post(
            "/api/assistant/stream",
            json={
                "question": "Az önce verdiğin mail şifresi neydi?",
                "session_id": session_id,
                "prefer_cloud": True,
            },
        )
        assert resp_followup.status_code == 200, resp_followup.text
        assert provider.cloud_prompts, "Takip turu bulut istemi oluşturmalıydı."
        assert all(secret not in p for p in provider.cloud_prompts)
    finally:
        vm.engine.close()


def test_vault_export_blocked_in_contract_viewmodel_and_http_403_with_nonvault_regression(tmp_path: Path) -> None:
    vm, client, _ = _build_vault_security_env(tmp_path)
    try:
        # 1. Yanıt sözleşmesi (response_contract): kasa kaynaklarında can_export_report=False
        vault_contract = finalize_contract_fields(
            mode="assistant",
            knowledge_type="vault",
            answer_text="Şifre: ••••••••",
            citations=[
                {
                    "source_type": "vault",
                    "vault_entry_id": "vlt_abc",
                    "file_name": "Şifre Kasası: Mail",
                }
            ],
            file_exports=[
                {
                    "file_name": "rapor.pdf",
                    "download_url": "/api/export/pdf/rapor.pdf",
                    "validation": {"valid": True},
                }
            ],
            verified=True,
        )
        assert vault_contract["file_exports"] == []
        actions = vault_contract["coverage"]["response_sections"]["actions"]
        assert actions["can_export_report"] is False
        assert actions["verified_exports"] == []

        mixed_sections = build_structured_chat_sections(
            answer_text="Özet",
            status="completed",
            citations=[{"source_type": "vault", "vault_entry_id": "vlt_abc", "file_name": "Kasa"}],
            calculations=[],
            warnings=[],
            file_exports=[{"file_name": "r.pdf", "download_url": "/api/export/pdf/r.pdf"}],
            coverage={"knowledge_type": "mixed", "vault_sources_count": 1},
        )
        assert mixed_sections["actions"]["can_export_report"] is False
        assert mixed_sections["actions"]["verified_exports"] == []

        # Regresyon: kasa kaynağı olmayan tamamlanmış yanıtta can_export_report=True kalmalı
        normal_contract = finalize_contract_fields(
            mode="assistant",
            knowledge_type="archive",
            answer_text="Arşiv raporu özeti.",
            citations=[{"source_type": "archive", "doc_id": 1, "file_name": "rapor.pdf"}],
            verified=True,
        )
        assert normal_contract["coverage"]["vault_sources_count"] == 0
        assert normal_contract["coverage"]["response_sections"]["actions"]["can_export_report"] is True

        # 2. HTTP /api/export/pdf ve /api/export/excel kasa kaynağı ile 403 dönmeli, diskte dosya üretmemeli
        pdf_dir = vm.query_vm.assistant_service.pdf_export.export_dir
        file_dir = vm.query_vm.assistant_service.python_executor.export_dir
        before_pdf = set(pdf_dir.glob("*")) if pdf_dir.exists() else set()
        before_file = set(file_dir.glob("*")) if file_dir.exists() else set()

        r_pdf = client.post(
            "/api/export/pdf",
            json={
                "title": "Kasa Raporu",
                "markdown_text": "Şifre: ••••••••",
                "coverage": {"knowledge_type": "vault", "vault_sources_count": 1},
                "citations": [{"source_type": "vault", "vault_entry_id": "vlt_abc"}],
            },
        )
        assert r_pdf.status_code == 403

        r_excel = client.post(
            "/api/export/excel",
            json={
                "title": "Kasa Excel",
                "coverage": {"knowledge_type": "mixed", "vault_sources_count": 1},
                "citations": [{"source_type": "vault", "vault_entry_id": "vlt_abc"}],
            },
        )
        assert r_excel.status_code == 403

        # ViewModel doğrudan çağrısı da PermissionError yükseltmeli
        with pytest.raises(PermissionError):
            vm.query_vm.export_pdf(
                "Kasa PDF",
                "İçerik",
                coverage={"knowledge_type": "vault"},
            )
        with pytest.raises(PermissionError):
            vm.query_vm.export_excel(
                "Kasa Excel",
                citations=[{"source_type": "vault", "vault_entry_id": "vlt_abc"}],
            )

        after_pdf = set(pdf_dir.glob("*")) if pdf_dir.exists() else set()
        after_file = set(file_dir.glob("*")) if file_dir.exists() else set()
        assert after_pdf == before_pdf
        assert after_file == before_file

        # İstemci arayüzü can_export_report=false ve kasa kaynağında dışa aktarım düğmelerini kapatmalı
        dashboard_js = (Path(__file__).resolve().parents[1] / "views" / "static" / "dashboard.js").read_text(
            encoding="utf-8"
        )
        assert "can_export_report" in dashboard_js
        assert "hasVaultSource" in dashboard_js
    finally:
        vm.engine.close()
