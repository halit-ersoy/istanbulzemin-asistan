"""İstanbulzemin AI — E-posta Asistanı ViewModel ve Arka Plan İzleme İşçisi."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Optional, Sequence

from services.mail_assistant_service import MailAssistantService
from services.mail_connector import GmailRateLimitError


class MailViewModel:
    """E-posta bağlantıları, geçmiş tarama/vektörleme, taslak onayı ve otomatik yanıtlama koordinatörü."""

    def __init__(self, engine: Any, *, service: Optional[MailAssistantService] = None) -> None:
        self.engine = engine
        self.service = service or MailAssistantService(engine)
        self._op_lock = threading.RLock()
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._closed = False
        self._rate_limit_until: dict[str, float] = {}
        self._gmail_global_cooldown_until: float = 0.0

    def get_overview(self, owner_user_id: str, *, is_admin: bool = False) -> dict[str, Any]:
        ov = self.service.get_overview(owner_user_id, is_admin=is_admin)
        ov["worker_running"] = bool(self._worker_thread and self._worker_thread.is_alive())
        return ov

    def list_draft_sender_exclusions(self, owner_user_id: str, *, is_admin: bool = False) -> dict[str, Any]:
        return self.service.list_draft_sender_exclusions(owner_user_id, is_admin=is_admin)

    def set_draft_sender_exclusion(
        self, owner_user_id: str, sender_email: str, *, enabled: bool, is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.set_draft_sender_exclusion(owner_user_id, sender_email, enabled=enabled, is_admin=is_admin)

    def get_draft_model_preference(self, owner_user_id: str) -> str:
        return self.service.get_default_draft_model(owner_user_id)

    def set_draft_model_preference(
        self,
        owner_user_id: str,
        draft_model: str,
        *,
        account_id: Optional[str] = None,
        apply_to_accounts: bool = True,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.set_draft_model_preference(
            owner_user_id,
            draft_model,
            account_id=account_id,
            apply_to_accounts=apply_to_accounts,
            is_admin=is_admin,
        )

    def list_accounts(self, owner_user_id: str, *, is_admin: bool = False) -> list[dict[str, Any]]:
        return self.service.list_accounts(owner_user_id, is_admin=is_admin)

    def save_account(
        self,
        owner_user_id: str,
        payload: dict[str, Any],
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        acc = self.service.save_account(owner_user_id, payload, is_admin=is_admin)
        if acc.get("enabled") and not os.getenv("PYTEST_CURRENT_TEST") and not self._closed:
            self.start_worker()
        return acc

    def delete_account(self, account_id: str, owner_user_id: str, *, is_admin: bool = False) -> bool:
        return self.service.delete_account(account_id, owner_user_id, is_admin=is_admin)

    def test_account_connection(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.test_account_connection(account_id, owner_user_id, is_admin=is_admin)

    def get_google_oauth_app_status(self) -> dict[str, Any]:
        return self.service.get_google_oauth_app_status()

    def save_google_oauth_app(
        self,
        *,
        client_id: str,
        client_secret: Optional[str] = None,
        updated_by: str = "",
    ) -> dict[str, Any]:
        return self.service.save_google_oauth_app(
            client_id=client_id,
            client_secret=client_secret,
            updated_by=updated_by,
        )

    def delete_google_oauth_app(self) -> dict[str, Any]:
        return self.service.delete_google_oauth_app()

    def start_google_oauth_flow(
        self,
        owner_user_id: str,
        *,
        redirect_uri: str,
        automation_mode: str = "draft_approval",
        sync_limit: int = 500,
        poll_interval_sec: int = 120,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        login_hint: str = "",
        draft_model: Optional[str] = None,
        is_shared: bool = False,
    ) -> dict[str, Any]:
        return self.service.start_google_oauth_flow(
            owner_user_id,
            redirect_uri=redirect_uri,
            automation_mode=automation_mode,
            sync_limit=sync_limit,
            poll_interval_sec=poll_interval_sec,
            client_id=client_id,
            client_secret=client_secret,
            login_hint=login_hint,
            draft_model=draft_model,
            is_shared=is_shared,
        )

    def complete_google_oauth_callback(
        self,
        *,
        state: str,
        code: Optional[str] = None,
        error: Optional[str] = None,
    ) -> dict[str, Any]:
        res = self.service.complete_google_oauth_callback(state=state, code=code, error=error)
        acc = res.get("account")
        if res.get("ok") and acc and acc.get("enabled") and not os.getenv("PYTEST_CURRENT_TEST") and not self._closed:
            self.start_worker()
        return res

    def get_google_oauth_flow_status(
        self,
        flow_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.get_google_oauth_flow_status(flow_id, owner_user_id, is_admin=is_admin)

    def sync_account(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        limit_per_folder: Optional[int] = None,
        process_new: bool = True,
        lookback_days: int = 14,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        with self._op_lock:
            try:
                res = self.service.sync_account_history(
                    account_id,
                    owner_user_id,
                    limit_per_folder=limit_per_folder,
                    process_new=process_new,
                    lookback_days=lookback_days,
                    is_admin=is_admin,
                )
            except GmailRateLimitError as exc:
                self._record_rate_limit_cooldown(account_id, "google_workspace_oauth", exc.retry_after_sec)
                raise
            self._rate_limit_until.pop(str(account_id), None)
            return res

    def process_account(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        lookback_days: int = 14,
        max_messages: int = 20,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        with self._op_lock:
            return self.service.process_account_inbox(
                account_id,
                owner_user_id,
                lookback_days=lookback_days,
                max_messages=max_messages,
                is_admin=is_admin,
            )

    def list_messages(
        self,
        owner_user_id: str,
        *,
        account_id: Optional[str] = None,
        folder_role: Optional[str] = None,
        limit: int = 80,
        is_admin: bool = False,
    ) -> list[dict[str, Any]]:
        return self.service.list_messages(
            owner_user_id,
            account_id=account_id,
            folder_role=folder_role,
            limit=limit,
            is_admin=is_admin,
        )

    def generate_draft_for_message(
        self,
        account_id: str,
        message_id: int,
        owner_user_id: str,
        *,
        force: bool = True,
        draft_model: Optional[str] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        with self._op_lock:
            return self.service.evaluate_and_draft_message(
                account_id,
                message_id,
                owner_user_id,
                force=force,
                draft_model=draft_model,
                is_admin=is_admin,
            )

    def search_memory(
        self,
        owner_user_id: str,
        query: str,
        *,
        account_id: Optional[str] = None,
        top_k: int = 10,
        is_admin: bool = False,
    ) -> list[dict[str, Any]]:
        return self.service.search_mail_memory(
            owner_user_id,
            query,
            account_id=account_id,
            top_k=top_k,
            is_admin=is_admin,
        )

    def list_inbox_for_assistant(
        self,
        owner_user_id: str,
        *,
        account_id: Optional[str] = None,
        limit: int = 5,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.list_inbox_messages_for_assistant(
            owner_user_id,
            account_id=account_id,
            limit=limit,
            is_admin=is_admin,
        )

    def search_for_assistant(
        self,
        owner_user_id: str,
        *,
        query: str = "",
        sender: str = "",
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        account_id: Optional[str] = None,
        folder_role: Optional[str] = None,
        limit: int = 8,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.search_messages_for_assistant(
            owner_user_id,
            query=query,
            sender=sender,
            date_from=date_from,
            date_to=date_to,
            account_id=account_id,
            folder_role=folder_role,
            limit=limit,
            is_admin=is_admin,
        )

    def list_drafts(
        self,
        owner_user_id: str,
        *,
        status: Optional[str] = "pending_approval",
        account_id: Optional[str] = None,
        limit: int = 100,
        is_admin: bool = False,
    ) -> list[dict[str, Any]]:
        return self.service.list_drafts(
            owner_user_id,
            status=status,
            account_id=account_id,
            limit=limit,
            is_admin=is_admin,
        )

    def update_draft(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        recipient_email: Optional[str] = None,
        cc_emails: Optional[Sequence[str]] = None,
        subject: Optional[str] = None,
        body_text: Optional[str] = None,
        include_signature: Optional[bool] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.update_draft(
            draft_id,
            owner_user_id,
            recipient_email=recipient_email,
            cc_emails=cc_emails,
            subject=subject,
            body_text=body_text,
            include_signature=include_signature,
            is_admin=is_admin,
        )

    def approve_draft(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        recipient_email: Optional[str] = None,
        cc_emails: Optional[Sequence[str]] = None,
        subject: Optional[str] = None,
        body_text: Optional[str] = None,
        include_signature: Optional[bool] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        with self._op_lock:
            return self.service.approve_and_send_draft(
                draft_id,
                owner_user_id,
                recipient_email=recipient_email,
                cc_emails=cc_emails,
                subject=subject,
                body_text=body_text,
                include_signature=include_signature,
                is_admin=is_admin,
            )

    def reject_draft(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.reject_and_delete_draft(draft_id, owner_user_id, is_admin=is_admin)

    def list_tenders(
        self,
        owner_user_id: str,
        *,
        status: str = "active",
        account_id: Optional[str] = None,
        rescan: bool = False,
        auto_scan: bool = True,
        limit: int = 100,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.list_tender_radar(
            owner_user_id,
            status=status,
            account_id=account_id,
            rescan=rescan,
            auto_scan=auto_scan,
            limit=limit,
            is_admin=is_admin,
        )

    def scan_tenders(
        self,
        owner_user_id: str,
        *,
        account_id: Optional[str] = None,
        force: bool = True,
        limit: int = 400,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        with self._op_lock:
            return self.service.scan_messages_for_tenders(
                owner_user_id=owner_user_id,
                account_id=account_id,
                force=force,
                limit=limit,
                is_admin=is_admin,
            )

    def update_tender(
        self,
        tender_id: int,
        owner_user_id: str,
        *,
        manual_status: Optional[str] = None,
        deadline_at: Optional[str] = None,
        clear_deadline: bool = False,
        project_name: Optional[str] = None,
        company_name: Optional[str] = None,
        notes: Optional[str] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.update_tender_entry(
            tender_id,
            owner_user_id,
            manual_status=manual_status,
            deadline_at=deadline_at,
            clear_deadline=clear_deadline,
            project_name=project_name,
            company_name=company_name,
            notes=notes,
            is_admin=is_admin,
        )

    def get_style_profile(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.get_account_style_profile(account_id, owner_user_id, is_admin=is_admin)

    def update_style_profile(
        self,
        account_id: str,
        owner_user_id: str,
        payload: dict[str, Any],
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.update_account_style_profile(
            account_id,
            owner_user_id,
            payload,
            is_admin=is_admin,
        )

    def analyze_style_profile(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        use_llm: bool = True,
        limit: int = 80,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.analyze_account_style_profile(
            account_id,
            owner_user_id,
            use_llm=use_llm,
            preserve_manual=False,
            limit=limit,
            require_manage=True,
            is_admin=is_admin,
        )

    def instruct_style_profile(
        self,
        account_id: Optional[str],
        owner_user_id: str,
        instruction: str,
        *,
        account_query: Optional[str] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.instruct_account_style_profile(
            account_id,
            owner_user_id,
            instruction,
            account_query=account_query,
            is_admin=is_admin,
        )

    def manage_style_example(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        action: str,
        example_id: Optional[str] = None,
        text: Optional[str] = None,
        label: Optional[str] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.manage_style_example(
            account_id,
            owner_user_id,
            action=action,
            example_id=example_id,
            text=text,
            label=label,
            is_admin=is_admin,
        )

    def manage_style_learned_rule(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        action: str,
        rule_id: Optional[str] = None,
        rule: Optional[str] = None,
        reason: Optional[str] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.manage_style_learned_rule(
            account_id,
            owner_user_id,
            action=action,
            rule_id=rule_id,
            rule=rule,
            reason=reason,
            is_admin=is_admin,
        )

    def list_draft_feedback(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        limit: int = 20,
        is_admin: bool = False,
    ) -> list[dict[str, Any]]:
        return self.service.list_draft_feedback(
            account_id,
            owner_user_id,
            limit=limit,
            is_admin=is_admin,
        )

    def save_signature_image(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        file_name: str,
        raw_bytes: bytes,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.save_account_signature_image(
            account_id,
            owner_user_id,
            file_name=file_name,
            raw_bytes=raw_bytes,
            is_admin=is_admin,
        )

    def get_signature_image_file(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ):
        return self.service.get_account_signature_image_file(
            account_id,
            owner_user_id,
            is_admin=is_admin,
        )

    def delete_signature_image(
        self,
        account_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.delete_account_signature_image(
            account_id,
            owner_user_id,
            is_admin=is_admin,
        )

    def inspect_message_resources(
        self,
        message_id: int,
        owner_user_id: str,
        *,
        force: bool = True,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.inspect_message_resources(
            message_id,
            owner_user_id,
            force=force,
            is_admin=is_admin,
        )

    def search_archive_documents_for_draft(
        self,
        owner_user_id: str,
        query: str = "",
        *,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        return self.service.search_archive_documents_for_draft(
            owner_user_id,
            query=query,
            limit=limit,
        )

    def add_draft_upload_attachment(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        file_name: str,
        raw_bytes: bytes,
        mime_type: Optional[str] = None,
        reason: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.add_draft_upload_attachment(
            draft_id,
            owner_user_id,
            file_name=file_name,
            raw_bytes=raw_bytes,
            mime_type=mime_type,
            reason=reason,
            is_admin=is_admin,
        )

    def attach_archive_document_to_draft(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        doc_id: int,
        external_filename: Optional[str] = None,
        reason: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.attach_archive_document_to_draft(
            draft_id,
            owner_user_id,
            doc_id=doc_id,
            external_filename=external_filename,
            reason=reason,
            is_admin=is_admin,
        )

    def generate_draft_attachment(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        file_type: str = "pdf",
        title: str = "",
        filename: Optional[str] = None,
        content_markdown: str = "",
        headers: Optional[Sequence[str]] = None,
        rows: Optional[Sequence[Sequence[Any]]] = None,
        reason: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.generate_draft_attachment(
            draft_id,
            owner_user_id,
            file_type=file_type,
            title=title,
            filename=filename,
            content_markdown=content_markdown,
            headers=headers,
            rows=rows,
            reason=reason,
            is_admin=is_admin,
        )

    def remove_draft_attachment(
        self,
        draft_id: str,
        attachment_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        return self.service.remove_draft_attachment(
            draft_id,
            attachment_id,
            owner_user_id,
            is_admin=is_admin,
        )

    def get_draft_attachment_file(
        self,
        draft_id: str,
        attachment_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ):
        return self.service.get_draft_attachment_file(
            draft_id,
            attachment_id,
            owner_user_id,
            is_admin=is_admin,
        )

    def build_draft_eml(
        self,
        draft_id: str,
        owner_user_id: str,
        *,
        is_admin: bool = False,
    ) -> tuple[bytes, str]:
        return self.service.build_draft_eml(
            draft_id,
            owner_user_id,
            is_admin=is_admin,
        )

    # ------------------------------------------------------------------
    # Arka Plan Otomatik Mail İzleme İşçisi
    # ------------------------------------------------------------------

    def _record_rate_limit_cooldown(
        self,
        account_id: str,
        provider_type: str,
        retry_after_sec: float = 60.0,
    ) -> None:
        now_ts = time.time()
        acc_wait = min(max(float(retry_after_sec or 60.0), 120.0), 1800.0)
        self._rate_limit_until[str(account_id)] = max(
            self._rate_limit_until.get(str(account_id), 0.0),
            now_ts + acc_wait,
        )
        if str(provider_type or "").strip().lower() == "google_workspace_oauth":
            shared_wait = min(max(float(retry_after_sec or 60.0) * 0.5, 45.0), 600.0)
            self._gmail_global_cooldown_until = max(
                self._gmail_global_cooldown_until,
                now_ts + shared_wait,
            )

    def run_poll_cycle_once(self, *, inter_account_delay_sec: float = 1.0) -> int:
        if self._closed or getattr(self.engine.catalog, "_is_closed", False):
            return 0
        try:
            rows = self.engine.catalog._conn.execute(
                "SELECT id, owner_user_id, provider_type, poll_interval_sec, last_sync_at FROM email_accounts WHERE enabled = 1 ORDER BY is_shared ASC, last_sync_at ASC"
            ).fetchall()
        except Exception:
            return 0

        synced = 0
        gmail_synced_in_cycle = 0
        for r in rows:
            if self._stop_event.is_set() or self._closed or getattr(self.engine.catalog, "_is_closed", False):
                break
            now_ts = time.time()
            acc_id = str(r["id"])
            ptype = str(r["provider_type"] or "").strip().lower()
            if now_ts < self._rate_limit_until.get(acc_id, 0.0):
                continue
            if ptype == "google_workspace_oauth" and now_ts < self._gmail_global_cooldown_until:
                continue
            interval = max(30, int(r["poll_interval_sec"] or 120))
            last_sync_iso = r["last_sync_at"]
            due = True
            if last_sync_iso:
                try:
                    last_dt = datetime.fromisoformat(str(last_sync_iso))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    due = (now_ts - last_dt.timestamp()) >= interval
                except Exception:
                    due = True
            if not due:
                continue
            if ptype == "google_workspace_oauth" and gmail_synced_in_cycle > 0 and inter_account_delay_sec > 0:
                if self._stop_event.wait(timeout=inter_account_delay_sec):
                    break
            try:
                with self._op_lock:
                    if not self._closed and not getattr(self.engine.catalog, "_is_closed", False):
                        self.service.sync_account_history(
                            acc_id,
                            str(r["owner_user_id"]),
                            limit_per_folder=120,
                            process_new=True,
                        )
                        self._rate_limit_until.pop(acc_id, None)
                        synced += 1
                        if ptype == "google_workspace_oauth":
                            gmail_synced_in_cycle += 1
            except GmailRateLimitError as exc:
                self._record_rate_limit_cooldown(acc_id, ptype, exc.retry_after_sec)
                continue
            except Exception as exc:
                msg_low = str(exc).lower()
                if "429" in msg_low or "ratelimit" in msg_low or "quota" in msg_low:
                    self._record_rate_limit_cooldown(acc_id, ptype, 120.0)
                continue
        return synced

    def _worker_loop(self) -> None:
        if self._stop_event.wait(timeout=2.0):
            return
        while not self._closed and not getattr(self.engine.catalog, "_is_closed", False):
            try:
                self.run_poll_cycle_once()
            except Exception:
                pass
            if self._stop_event.wait(timeout=15.0):
                break

    def start_worker(self) -> bool:
        if self._closed:
            return False
        if self._worker_thread and self._worker_thread.is_alive():
            return False
        self._stop_event.clear()
        t = threading.Thread(target=self._worker_loop, name="MailSyncWorker", daemon=True)
        t.start()
        self._worker_thread = t
        return True

    def stop_worker(self) -> None:
        self._stop_event.set()
        t = self._worker_thread
        if t and t.is_alive():
            t.join(timeout=2.0)
        self._worker_thread = None

    def close(self) -> None:
        self._closed = True
        self.stop_worker()
