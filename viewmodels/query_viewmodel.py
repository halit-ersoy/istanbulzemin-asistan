"""İstanbulzemin AI — Sorgu ve Kaynak Araştırma ViewModel'i (Faz 0)."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
import inspect
from pathlib import Path
import os
import threading
import time
import uuid
from typing import Any, Iterator, Optional, Sequence

from models.engine_model import EngineModel
from services.chat_attachment_service import ChatAttachmentService
from services.chat_incident_service import ChatIncidentService
from services.conversation_context_service import (
    ConversationContextService,
    PreparedConversationContext,
)
from services.general_assistant_service import GeneralAssistantService

SESSION_LOCK_WAIT_TIMEOUT_SEC = 20.0


class QueryViewModel:
    """Kullanıcı sorgularını ve kaynak doğrulamalı cevapları yöneten MVVM katmanı."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.assistant_service = GeneralAssistantService(engine)
        self.context_service = ConversationContextService(self.engine.catalog)
        self.attachment_service = ChatAttachmentService(self.engine.catalog)
        self._locks_guard = threading.Lock()
        self._session_locks: dict[str, threading.RLock] = {}

    def _get_session_lock(self, session_id: Optional[str]) -> Optional[threading.RLock]:
        sid = (session_id or "").strip() or None
        if not sid:
            return None
        with self._locks_guard:
            lock = self._session_locks.get(sid)
            if lock is None:
                lock = threading.RLock()
                self._session_locks[sid] = lock
            return lock

    @staticmethod
    def _resolve_lock_wait_timeout() -> float:
        raw = os.getenv("ISTANBULZEMIN_SESSION_LOCK_TIMEOUT_SEC", "").strip()
        if raw:
            try:
                return max(0.1, float(raw))
            except ValueError:
                pass
        return max(0.1, float(SESSION_LOCK_WAIT_TIMEOUT_SEC))

    def _acquire_session_lock_streaming(
        self,
        lock: Optional[threading.RLock],
        cancel_event: Optional[threading.Event],
    ) -> Iterator[tuple[bool, Optional[dict[str, Any]]]]:
        """Oturum kilidini canlı akışı kilitlemeden bekler; iptal/zaman aşımında açık olay üretir."""
        if lock is None:
            yield True, None
            return
        if lock.acquire(blocking=False):
            yield True, None
            return

        yield False, {
            "type": "status",
            "stage": "queue",
            "message": "Aynı sohbette önceki işlemin tamamlanması bekleniyor…",
        }
        timeout_sec = self._resolve_lock_wait_timeout()
        deadline = time.monotonic() + timeout_sec
        last_heartbeat = time.monotonic()

        while True:
            if cancel_event is not None and cancel_event.is_set():
                yield False, {
                    "type": "cancelled",
                    "message": "İşlem oturum sırası beklenirken iptal edildi.",
                }
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                yield False, {
                    "type": "error",
                    "error_code": "session_busy",
                    "message": (
                        "Bu sohbette önceki bir işlem uzun süredir devam ettiği için yeni istek zaman aşımına uğradı. "
                        "Lütfen önceki görevi durdurun veya yeni sohbet açın."
                    ),
                }
                return
            if lock.acquire(blocking=True, timeout=min(0.25, remaining)):
                yield True, None
                return
            now = time.monotonic()
            if now - last_heartbeat >= 4.0:
                last_heartbeat = now
                yield False, {
                    "type": "status",
                    "stage": "queue",
                    "message": "Önceki işlem hâlâ sürüyor, oturum sırası bekleniyor…",
                }

    @staticmethod
    def _accepts_kwarg(fn: Any, kwarg_name: str) -> bool:
        try:
            sig = inspect.signature(fn)
        except (TypeError, ValueError):
            return False
        for param in sig.parameters.values():
            if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg_name:
                return True
        return False

    # ------------------------------------------------------------------
    # Sohbet Geçmişi ve Oturum Yönetimi
    # ------------------------------------------------------------------

    def list_chat_sessions(
        self,
        limit: int = 100,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        include_all: bool = False,
        filter_user_id: Optional[str] = None,
        query: Optional[str] = None,
        enforce_scope: bool = False,
    ) -> list[dict[str, Any]]:
        return self.engine.catalog.list_chat_sessions(
            limit=limit,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            include_all=include_all,
            filter_user_id=filter_user_id,
            query=query,
            enforce_scope=enforce_scope,
        )

    def create_chat_session(
        self,
        title: Optional[str] = None,
        mode: str = "assistant",
        model_name: Optional[str] = None,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        enforce_scope: bool = False,
    ) -> dict[str, Any]:
        active_model = model_name or self.engine.provider.ollama_model
        return self.engine.catalog.create_chat_session(
            title=title,
            mode=mode,
            model_name=active_model,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            enforce_scope=enforce_scope,
        )

    def get_chat_session(
        self,
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> Optional[dict[str, Any]]:
        session = self.engine.catalog.get_chat_session(
            session_id,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if not session:
            return None
        for msg in session.get("messages") or []:
            cards = msg.get("interactive_cards")
            if isinstance(cards, list) and cards:
                msg["interactive_cards"] = self.assistant_service.official_doc_service.hydrate_interactive_cards(cards)
        try:
            row = self.engine.catalog._conn.execute(
                """
                SELECT task_id, status FROM person_field_table_jobs
                WHERE session_id = ? AND status IN ('running', 'partial')
                ORDER BY updated_at DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
            if row:
                session["pending_person_table_task_id"] = str(row["task_id"])
        except Exception:
            pass
        return session

    def rename_chat_session(
        self,
        session_id: str,
        title: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> Optional[dict[str, Any]]:
        return self.engine.catalog.rename_chat_session(
            session_id,
            title,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )

    def _is_session_deleted(self, session_id: Optional[str]) -> bool:
        sid = (session_id or "").strip()
        if not sid:
            return False
        fn = getattr(self.engine.catalog, "is_chat_session_deleted", None)
        if callable(fn):
            try:
                return bool(fn(sid))
            except Exception:
                return False
        return False

    def delete_chat_session(
        self,
        session_id: str,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> bool:
        from services.task_registry_service import TaskRegistryService

        deleted = self.engine.catalog.delete_chat_session(
            session_id,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if deleted:
            TaskRegistryService.cancel_session_events(session_id)
        return deleted

    def upload_chat_attachment(
        self,
        *,
        file_name: str,
        data: bytes,
        mime_type: Optional[str] = None,
        session_id: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> dict[str, Any]:
        clean_sid = (session_id or "").strip() or None
        if enforce_scope and clean_sid:
            status = self.engine.catalog.check_chat_session_access(
                clean_sid,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                allow_admin_write=is_admin,
                enforce_scope=True,
            )
            if status == "forbidden":
                raise PermissionError("Bu sohbet oturumuna dosya ekleme yetkiniz yok.")
        return self.attachment_service.save_uploaded_file(
            file_name=file_name,
            data=data,
            mime_type=mime_type,
            session_id=clean_sid,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
        )

    def _resolve_turn_attachments(
        self,
        question: str,
        attachment_ids: Optional[Sequence[str]],
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]]]:
        resolved = self.attachment_service.get_attachments(
            attachment_ids,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            allow_admin_read=is_admin,
            enforce_scope=enforce_scope,
        )
        lightweight = [self.attachment_service.to_public_dto(r) for r in resolved]
        clean_q = (question or "").strip()
        if not clean_q and resolved:
            clean_q = (
                "Ekli dosyayı incele ve özetle."
                if len(resolved) == 1
                else "Ekli dosyaları incele ve özetle."
            )
        return clean_q, resolved, lightweight

    def _prepare_chat_turn(
        self,
        session_id: Optional[str],
        question: str,
        mode: str,
        model_name: Optional[str] = None,
        attachments: Optional[list[dict[str, Any]]] = None,
        *,
        display_question: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> tuple[Optional[str], list[dict[str, str]], Optional[PreparedConversationContext]]:
        sid = (session_id or "").strip() or None
        if not sid:
            return None, [], None
        if self._is_session_deleted(sid):
            return None, [], None
        created = self.engine.catalog.create_chat_session(
            session_id=sid,
            mode=mode,
            model_name=model_name,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if isinstance(created, dict) and created.get("deleted"):
            return None, [], None
        clean_att_meta = [dict(a) for a in (attachments or []) if isinstance(a, dict)]
        if clean_att_meta:
            att_ids = [str(a.get("attachment_id") or a.get("id") or "") for a in clean_att_meta]
            self.attachment_service.bind_to_session(
                att_ids,
                sid,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
        prior_context_msgs = self.engine.catalog.get_session_context_messages(sid, limit_messages=None)
        prior_history = self.engine.catalog.get_recent_chat_history(sid, limit_messages=8)
        prepared_ctx = self.context_service.prepare(
            session_id=sid,
            current_query=question,
            prior_messages=prior_context_msgs,
            resolve_archive_names=mode not in {"assistant", "assistant_cloud"},
        )
        msg_res = self.engine.catalog.append_chat_message(
            session_id=sid,
            role="user",
            content=display_question or question,
            mode=mode,
            model_name=model_name,
            attachments=clean_att_meta,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if isinstance(msg_res, dict) and msg_res.get("ignored_deleted"):
            return None, [], None
        return sid, prior_history, prepared_ctx

    def _finalize_chat_turn(
        self,
        session_id: Optional[str],
        payload: dict[str, Any],
        mode: str,
        model_name: Optional[str] = None,
        meta_label: Optional[str] = None,
        *,
        title_model: Optional[str] = None,
        title_cloud_model: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> None:
        if not session_id or self._is_session_deleted(session_id):
            return
        content = str(payload.get("answer_text") or payload.get("final_synthesis") or "")
        provider_used = str(payload.get("provider_used") or payload.get("strategy") or mode or "")
        thinking = str(payload.get("thinking") or "")
        citations = payload.get("citations") or payload.get("sources_cited") or []
        notes = payload.get("security_notes") or payload.get("unresolved_questions") or []
        executed_scripts = payload.get("executed_scripts") or []
        file_exports = payload.get("file_exports") or (
            [payload["pdf_export"]] if payload.get("pdf_export") else []
        )
        status = str(payload.get("status") or "completed")
        coverage = payload.get("coverage") if isinstance(payload.get("coverage"), dict) else {}
        calculations = payload.get("calculations") if isinstance(payload.get("calculations"), list) else []
        warnings = payload.get("warnings") if isinstance(payload.get("warnings"), list) else []
        raw_cards = payload.get("interactive_cards")
        interactive_cards: list[Any] = list(raw_cards) if isinstance(raw_cards, list) else []
        saved_msg = self.engine.catalog.append_chat_message(
            session_id=session_id,
            role="assistant",
            content=content,
            mode=mode,
            meta=meta_label,
            provider_used=provider_used,
            thinking=thinking,
            citations=citations,
            notes=notes,
            executed_scripts=executed_scripts,
            file_exports=file_exports,
            model_name=model_name,
            status=status,
            coverage=coverage,
            calculations=calculations,
            warnings=warnings,
            interactive_cards=interactive_cards,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if isinstance(saved_msg, dict) and saved_msg.get("ignored_deleted"):
            return
        payload["session_id"] = session_id
        if isinstance(saved_msg, dict) and saved_msg.get("id") is not None:
            payload["message_id"] = int(saved_msg["id"])
            ChatIncidentService(self.engine.catalog).record_outcome(session_id, payload["message_id"], payload)
            for card in interactive_cards:
                if isinstance(card, dict) and card.get("question_id"):
                    try:
                        self.assistant_service.official_doc_service.attach_question_message_id(
                            str(card["question_id"]),
                            int(saved_msg["id"]),
                        )
                    except Exception:
                        pass
        shared_title_model = title_model or model_name
        cloud_title_model = title_cloud_model if provider_used in {"cloud_gemini", "cloud_api"} else None
        has_title_model = bool(shared_title_model and shared_title_model.startswith("shared:")) or cloud_title_model is not None
        if (
            (status == "completed" and not interactive_cards and not payload.get("session_title"))
            or (has_title_model and status in {"completed", "partial", "needs_clarification"})
        ):
            try:
                sess_meta = self.engine.catalog.get_chat_session(session_id, include_messages=False)
                if sess_meta and not sess_meta.get("title_locked") and sess_meta.get("title_source") not in {"user", "auto_llm"}:
                    sess_msgs = self.engine.catalog.get_session_context_messages(session_id, limit_messages=None)
                    user_msgs = [str(m.get("content") or "") for m in sess_msgs if m.get("role") == "user"]
                    doc_title_hint = ""
                    if file_exports and isinstance(file_exports[0], dict):
                        doc_title_hint = str(file_exports[0].get("title") or file_exports[0].get("file_name") or "")
                    new_title = self.assistant_service.chat_title_service.schedule_session_title_refresh(
                        session_id,
                        initial_request=(
                            user_msgs[-1 if cloud_title_model is not None else 0]
                            if user_msgs else str(payload.get("question") or "")
                        ),
                        latest_edits=[] if cloud_title_model is not None else user_msgs[1:][-3:],
                        output_title=doc_title_hint,
                        output_summary=content[:500],
                        document_type=str(payload.get("document_type") or ("pdf" if file_exports else "")),
                        model=shared_title_model,
                        cloud_model=cloud_title_model,
                    )
                    if new_title:
                        payload["session_title"] = new_title
                elif sess_meta and sess_meta.get("title"):
                    payload["session_title"] = str(sess_meta["title"])
            except Exception:
                pass
        if not payload.get("session_title") and not self._is_session_deleted(session_id):
            try:
                sess_meta = self.engine.catalog.get_chat_session(session_id, include_messages=False)
                if sess_meta and sess_meta.get("title"):
                    payload["session_title"] = str(sess_meta["title"])
            except Exception:
                pass

    @staticmethod
    def _format_stream_meta(mode: str, payload: dict[str, Any], meta_model: Optional[str], meta_think: Optional[bool], meta_ctx: Optional[int]) -> str:
        provider_names = {
            "local_qwen3": "Yerel model",
            "cloud_gemini": "Bulut modeli (Gemini)",
            "cloud_api": "Bulut modeli (API)",
            "python_analytics": "Kaynak hücrelerle hesaplama",
            "research_agent": "Kaynak araştırması",
            "deterministic_analytics": "Kesin tablo analizi",
            "knowledge_graph": "Bilgi grafı",
            "official_document_workflow": "Resmî Belge Asistanı",
            "general_pdf_workflow": "Belge Hazırlama Asistanı",
            "bulk_research_pipeline": "Kanıtlı Toplu Araştırma",
            "person_field_table_workflow": "Kaynaklı Alan Tablosu",
            "extractive_fallback": "Model yanıtı alınamadı · Kaynak alıntıları",
            "none": "Yeterli kanıt bulunamadı",
        }
        if mode in {"research", "research_cloud"}:
            return f"Planlı araştırma ({payload.get('strategy') or mode}) · {payload.get('total_steps', 0)} adım"
        p_used = payload.get("provider_used") or ""
        base_provider = provider_names.get(p_used, p_used or "yerel")
        if p_used == "person_field_table_workflow":
            base_meta = base_provider
        elif mode in {"assistant", "assistant_cloud"}:
            base_meta = f"Akıllı Asistan · {meta_model or base_provider}"
        elif p_used == "local_qwen3" and meta_model:
            base_meta = f"Yerel ({meta_model})"
        else:
            base_meta = base_provider
        parts = [base_meta]
        if isinstance(meta_think, bool):
            parts.append(f"Düşünme: {'Açık' if meta_think else 'Kapalı'}")
        if meta_ctx:
            parts.append(f"context: {meta_ctx:,}".replace(",", "."))
        return " · ".join(parts)

    def _resolve_continuity_payload_if_applicable(
        self,
        question: str,
        prepared_ctx: Optional[PreparedConversationContext],
        prefer_cloud: bool,
    ) -> Optional[dict[str, Any]]:
        if prepared_ctx is None or getattr(prepared_ctx, "needs_clarification", False):
            return None
        from services.response_contract import finalize_contract_fields

        prov_label = "cloud_gemini" if prefer_cloud else "local_qwen3"
        ctx_used = dict(getattr(prepared_ctx, "context_used", None) or {})

        rev_res = self.assistant_service._try_verify_prior_assistant_claim(question, prepared_ctx)
        if rev_res is not None:
            rev_cits = list(rev_res.get("citations") or [])
            rev_text = str(rev_res.get("answer_text") or "")
            contract = finalize_contract_fields(
                mode="archive_qa",
                knowledge_type="archive",
                answer_text=rev_text,
                citations=rev_cits,
                catalog=self.engine.catalog,
                abstained=False,
                verified=True,
                extra_coverage={"provider_used": prov_label, "context_used": ctx_used},
            )
            return {
                "question": question,
                "answer_text": rev_text,
                "provider_used": prov_label,
                "abstained": False,
                "citations": rev_cits,
                "security_notes": ["Önceki asistan yanıtındaki tutar iddiası arşiv belgesinden yeniden doğrulandı."],
                "status": contract["status"],
                "coverage": contract["coverage"],
                "calculations": [],
                "warnings": [],
                "file_exports": [],
            }

        cont_res = self.assistant_service._try_resolve_session_continuity_turn(
            question,
            prepared_ctx,
            export_pdf=False,
            save_to_desktop=False,
        )
        if cont_res is not None:
            cont_text = str(cont_res.get("answer_text") or "")
            cont_pdf = cont_res.get("pdf_export")
            cont_cits = list(cont_res.get("citations") or [])
            linked_doc_id = cont_res.get("linked_document_id")
            cont_exports = [cont_pdf] if isinstance(cont_pdf, dict) and cont_pdf.get("file_path") else []
            extra_cov = {"provider_used": prov_label, "context_used": ctx_used}
            if linked_doc_id:
                extra_cov["document_id"] = linked_doc_id
            contract = finalize_contract_fields(
                mode="session_continuity",
                knowledge_type="archive" if cont_cits else "general",
                answer_text=cont_text,
                citations=cont_cits,
                catalog=self.engine.catalog,
                file_exports=cont_exports,
                abstained=False,
                verified=True,
                extra_coverage=extra_cov,
            )
            return {
                "question": question,
                "answer_text": cont_text,
                "provider_used": prov_label,
                "abstained": False,
                "citations": contract["citations"],
                "security_notes": ["Oturum geçmişindeki özgün mesaj ve taslak sürümüne dayanarak işlem yapıldı."],
                "status": contract["status"],
                "coverage": contract["coverage"],
                "calculations": [],
                "warnings": [],
                "pdf_export": cont_pdf,
                "file_exports": cont_exports,
            }
        return None

    def ask(
        self,
        question: str,
        top_k: int = 10,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> dict[str, Any]:
        mode = "cloud" if prefer_cloud else "local"
        used_model = self.engine.provider.cloud_readiness()["model"] if prefer_cloud else (local_model or self.engine.provider.ollama_model)
        title_cloud_model = (getattr(self.engine.provider, "default_api_model", "") or "gemini") if prefer_cloud else None
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, _, prepared_ctx = self._prepare_chat_turn(
                session_id,
                question,
                mode=mode,
                model_name=used_model,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
            if session_id and self._is_session_deleted(session_id):
                return {"question": question, "answer_text": "Sohbet oturumu silindiği için işlem iptal edildi.", "status": "cancelled", "cancelled": True}
            cont_payload = self._resolve_continuity_payload_if_applicable(question, prepared_ctx, prefer_cloud)
            if cont_payload is not None:
                meta_str = self._format_stream_meta(mode, cont_payload, None if prefer_cloud else used_model, think_mode, None)
                self._finalize_chat_turn(
                    sid,
                    cont_payload,
                    mode=mode,
                    model_name=used_model,
                    title_model=local_model,
                    title_cloud_model=title_cloud_model,
                    meta_label=meta_str,
                    owner_user_id=owner_user_id,
                    anon_token_hash=anon_token_hash,
                    is_admin=is_admin,
                    enforce_scope=enforce_scope,
                )
                return cont_payload
            kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
            if local_model:
                kw["local_model"] = local_model
            if think_mode is not None:
                kw["think_mode"] = think_mode
            if prepared_ctx is not None and self._accepts_kwarg(self.engine.answer_question, "prepared_context"):
                kw["prepared_context"] = prepared_ctx
            payload = asdict(self.engine.answer_question(**kw))
            meta_str = self._format_stream_meta(mode, payload, None if prefer_cloud else used_model, think_mode, None)
            self._finalize_chat_turn(
                sid,
                payload,
                mode=mode,
                model_name=used_model,
                title_model=local_model,
                title_cloud_model=title_cloud_model,
                meta_label=meta_str,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
            return payload

    def stream_ask(
        self,
        question: str,
        top_k: int = 10,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
        cancel_event: Optional[threading.Event] = None,
        *,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> Iterator[dict[str, Any]]:
        mode = "cloud" if prefer_cloud else "local"
        used_model = self.engine.provider.cloud_readiness()["model"] if prefer_cloud else (local_model or self.engine.provider.ollama_model)
        title_cloud_model = (getattr(self.engine.provider, "default_api_model", "") or "gemini") if prefer_cloud else None
        clean_sid = (session_id or "").strip() or None
        if enforce_scope and clean_sid:
            if self.engine.catalog.check_chat_session_access(
                clean_sid,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                allow_admin_write=is_admin,
                enforce_scope=True,
            ) == "forbidden":
                raise PermissionError("Bu sohbet oturumuna erişim yetkiniz yok.")
        if not clean_sid:
            kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
            if local_model:
                kw["local_model"] = local_model
            if think_mode is not None:
                kw["think_mode"] = think_mode
            if cancel_event is not None and self._accepts_kwarg(self.engine.stream_answer_question, "cancel_event"):
                kw["cancel_event"] = cancel_event
            return self.engine.stream_answer_question(**kw)

        from services.task_registry_service import TaskRegistryService

        lock = self._get_session_lock(clean_sid)
        eff_cancel = cancel_event or threading.Event()
        TaskRegistryService.register_session_cancel_event(clean_sid, eff_cancel)

        def _tracked_iter() -> Iterator[dict[str, Any]]:
            acquired = False
            raw_iter: Any = None
            try:
                if self._is_session_deleted(clean_sid):
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için işlem iptal edildi."}
                    return
                for ok, status_ev in self._acquire_session_lock_streaming(lock, eff_cancel):
                    if status_ev is not None:
                        yield status_ev
                    if ok:
                        acquired = lock is not None
                        break
                else:
                    return

                if self._is_session_deleted(clean_sid) or eff_cancel.is_set():
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindi veya işlem iptal edildi."}
                    return

                yield {"type": "status", "stage": "context", "message": "Sohbet bağlamı hazırlanıyor…"}
                sid, _, prepared_ctx = self._prepare_chat_turn(
                    clean_sid,
                    question,
                    mode=mode,
                    model_name=used_model,
                    owner_user_id=owner_user_id,
                    anon_token_hash=anon_token_hash,
                    is_admin=is_admin,
                    enforce_scope=enforce_scope,
                )
                if sid is None or self._is_session_deleted(clean_sid):
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için işlem durduruldu."}
                    return
                sess = self.engine.catalog.get_chat_session(sid) if sid else None
                if sess:
                    yield {"type": "session", "session_id": sid, "title": sess["title"]}
                cont_payload = self._resolve_continuity_payload_if_applicable(question, prepared_ctx, prefer_cloud)
                if cont_payload is not None:
                    yield {"type": "sources", "sources": cont_payload.get("citations") or []}
                    yield {"type": "token", "delta": cont_payload.get("answer_text") or ""}
                    if cont_payload.get("pdf_export"):
                        yield {"type": "pdf_ready", "pdf_export": cont_payload["pdf_export"]}
                    meta_str = self._format_stream_meta(mode, cont_payload, None if prefer_cloud else used_model, think_mode, None)
                    self._finalize_chat_turn(
                        sid,
                        cont_payload,
                        mode=mode,
                        model_name=used_model,
                        title_model=local_model,
                        title_cloud_model=title_cloud_model,
                        meta_label=meta_str,
                        owner_user_id=owner_user_id,
                        anon_token_hash=anon_token_hash,
                        is_admin=is_admin,
                        enforce_scope=enforce_scope,
                    )
                    yield {"type": "done", "payload": cont_payload}
                    return
                kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
                if local_model:
                    kw["local_model"] = local_model
                if think_mode is not None:
                    kw["think_mode"] = think_mode
                if prepared_ctx is not None and self._accepts_kwarg(self.engine.stream_answer_question, "prepared_context"):
                    kw["prepared_context"] = prepared_ctx
                if self._accepts_kwarg(self.engine.stream_answer_question, "cancel_event"):
                    kw["cancel_event"] = eff_cancel
                raw_iter = self.engine.stream_answer_question(**kw)
                meta_model: Optional[str] = None
                meta_think: Optional[bool] = None
                meta_ctx: Optional[int] = None
                for ev in raw_iter:
                    if self._is_session_deleted(clean_sid) or (eff_cancel.is_set() and ev.get("type") not in {"cancelled", "done", "status", "sources"}):
                        eff_cancel.set()
                        yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
                        break
                    if ev.get("type") == "meta":
                        meta_model = ev.get("model") or meta_model
                        if isinstance(ev.get("think"), bool):
                            meta_think = ev["think"]
                        if ev.get("num_ctx"):
                            meta_ctx = int(ev["num_ctx"])
                    elif ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        meta_str = self._format_stream_meta(mode, payload, meta_model or used_model, meta_think, meta_ctx)
                        self._finalize_chat_turn(
                            sid,
                            payload,
                            mode=mode,
                            model_name=meta_model or used_model,
                            title_model=local_model,
                            title_cloud_model=title_cloud_model,
                            meta_label=meta_str,
                            owner_user_id=owner_user_id,
                            anon_token_hash=anon_token_hash,
                            is_admin=is_admin,
                            enforce_scope=enforce_scope,
                        )
                        ev = {"type": "done", "payload": payload}
                    yield ev
            finally:
                TaskRegistryService.unregister_session_cancel_event(clean_sid, eff_cancel)
                if raw_iter is not None and hasattr(raw_iter, "close"):
                    try:
                        raw_iter.close()
                    except Exception:
                        pass
                if acquired and lock is not None:
                    lock.release()

        return _tracked_iter()

    def _assistant_model_label(self, prefer_cloud, local_model, cloud_model):
        provider = self.engine.provider
        if not prefer_cloud:
            return local_model or provider.ollama_model
        if cloud_model or getattr(provider, "default_api_model", ""):
            return provider.cloud_model_label(cloud_model)
        return provider.cloud_readiness()["model"]

    def ask_assistant(
        self,
        question: str,
        prefer_cloud: bool = False,
        allow_web_search: bool = True,
        allow_archive_search: bool = True,
        export_pdf: bool = False,
        save_to_desktop: bool = False,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
        archive_top_k: Optional[int] = None,
        attachment_ids: Optional[Sequence[str]] = None,
        *,
        allow_official_documents: bool = True,
        allow_mail_search: bool = True,
        mail_owner_user_id: Optional[str] = None,
        mail_is_admin: bool = False,
        allow_vault_search: bool = True,
        vault_owner_user_id: Optional[str] = None,
        vault_is_admin: bool = False,
        cloud_model: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> dict[str, Any]:
        mode = "assistant_cloud" if prefer_cloud else "assistant"
        used_model = self._assistant_model_label(prefer_cloud, local_model, cloud_model)
        title_cloud_model = (cloud_model or getattr(self.engine.provider, "default_api_model", "") or "gemini") if prefer_cloud else None
        eff_question, resolved_atts, att_meta = self._resolve_turn_attachments(
            question,
            attachment_ids,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, prior, prepared_ctx = self._prepare_chat_turn(
                session_id,
                eff_question,
                mode=mode,
                model_name=used_model,
                attachments=att_meta,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
            if session_id and self._is_session_deleted(session_id):
                return {"question": eff_question, "answer_text": "Sohbet oturumu silindiği için işlem iptal edildi.", "status": "cancelled", "cancelled": True}
            run_kw: dict[str, Any] = {
                "question": eff_question,
                "prefer_cloud": prefer_cloud,
                "allow_web_search": allow_web_search,
                "allow_archive_search": allow_archive_search,
                "export_pdf": export_pdf,
                "save_to_desktop": save_to_desktop,
                "local_model": local_model,
                "think_mode": think_mode,
                "conversation_history": prior,
                "archive_top_k": archive_top_k,
            }
            if cloud_model:
                run_kw["cloud_model"] = cloud_model
            if prepared_ctx is not None and self._accepts_kwarg(self.assistant_service.run, "prepared_context"):
                run_kw["prepared_context"] = prepared_ctx
            if sid is not None and self._accepts_kwarg(self.assistant_service.run, "session_id"):
                run_kw["session_id"] = sid
            if resolved_atts and self._accepts_kwarg(self.assistant_service.run, "attachments"):
                run_kw["attachments"] = resolved_atts
            if self._accepts_kwarg(self.assistant_service.run, "allow_official_documents"):
                run_kw["allow_official_documents"] = allow_official_documents
            if self._accepts_kwarg(self.assistant_service.run, "allow_mail_search"):
                run_kw["allow_mail_search"] = allow_mail_search
            if self._accepts_kwarg(self.assistant_service.run, "mail_owner_user_id"):
                run_kw["mail_owner_user_id"] = mail_owner_user_id
            if self._accepts_kwarg(self.assistant_service.run, "mail_is_admin"):
                run_kw["mail_is_admin"] = mail_is_admin
            if self._accepts_kwarg(self.assistant_service.run, "allow_vault_search"):
                run_kw["allow_vault_search"] = allow_vault_search
            if self._accepts_kwarg(self.assistant_service.run, "vault_owner_user_id"):
                run_kw["vault_owner_user_id"] = vault_owner_user_id
            if self._accepts_kwarg(self.assistant_service.run, "vault_is_admin"):
                run_kw["vault_is_admin"] = vault_is_admin
            if self._accepts_kwarg(self.assistant_service.run, "owner_user_id"):
                run_kw["owner_user_id"] = owner_user_id
            if self._accepts_kwarg(self.assistant_service.run, "enforce_scope"):
                run_kw["enforce_scope"] = enforce_scope
            payload = self.assistant_service.run(**run_kw)
            meta_str = self._format_stream_meta(mode, payload, None if prefer_cloud else used_model, think_mode, None)
            self._finalize_chat_turn(
                sid,
                payload,
                mode=mode,
                model_name=used_model,
                title_model=local_model,
                title_cloud_model=title_cloud_model,
                meta_label=meta_str,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                enforce_scope=enforce_scope,
            )
            return payload

    def stream_assistant(
        self,
        question: str,
        prefer_cloud: bool = False,
        allow_web_search: bool = True,
        allow_archive_search: bool = True,
        export_pdf: bool = False,
        save_to_desktop: bool = False,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
        archive_top_k: Optional[int] = None,
        cancel_event: Optional[threading.Event] = None,
        attachment_ids: Optional[Sequence[str]] = None,
        *,
        continuation_context: Optional[dict[str, Any]] = None,
        allow_official_documents: bool = True,
        allow_mail_search: bool = True,
        mail_owner_user_id: Optional[str] = None,
        mail_is_admin: bool = False,
        allow_vault_search: bool = True,
        vault_owner_user_id: Optional[str] = None,
        vault_is_admin: bool = False,
        cloud_model: Optional[str] = None,
        owner_user_id: Optional[str] = None,
        anon_token_hash: Optional[str] = None,
        is_admin: bool = False,
        enforce_scope: bool = False,
    ) -> Iterator[dict[str, Any]]:
        mode = "assistant_cloud" if prefer_cloud else "assistant"
        used_model = self._assistant_model_label(prefer_cloud, local_model, cloud_model)
        title_cloud_model = (cloud_model or getattr(self.engine.provider, "default_api_model", "") or "gemini") if prefer_cloud else None
        clean_sid = (session_id or "").strip() or None
        if enforce_scope and clean_sid:
            if self.engine.catalog.check_chat_session_access(
                clean_sid,
                owner_user_id=owner_user_id,
                anon_token_hash=anon_token_hash,
                is_admin=is_admin,
                allow_admin_write=is_admin,
                enforce_scope=True,
            ) == "forbidden":
                raise PermissionError("Bu sohbet oturumuna erişim yetkiniz yok.")
        eff_question, resolved_atts, att_meta = self._resolve_turn_attachments(
            question,
            attachment_ids,
            owner_user_id=owner_user_id,
            anon_token_hash=anon_token_hash,
            is_admin=is_admin,
            enforce_scope=enforce_scope,
        )
        if not clean_sid:
            stream_kw: dict[str, Any] = {
                "question": eff_question,
                "prefer_cloud": prefer_cloud,
                "allow_web_search": allow_web_search,
                "allow_archive_search": allow_archive_search,
                "export_pdf": export_pdf,
                "save_to_desktop": save_to_desktop,
                "local_model": local_model,
                "think_mode": think_mode,
                "conversation_history": [],
                "archive_top_k": archive_top_k,
            }
            if cloud_model:
                stream_kw["cloud_model"] = cloud_model
            if cancel_event is not None and self._accepts_kwarg(self.assistant_service.stream_run, "cancel_event"):
                stream_kw["cancel_event"] = cancel_event
            if resolved_atts and self._accepts_kwarg(self.assistant_service.stream_run, "attachments"):
                stream_kw["attachments"] = resolved_atts
            if self._accepts_kwarg(self.assistant_service.stream_run, "allow_official_documents"):
                stream_kw["allow_official_documents"] = allow_official_documents
            if self._accepts_kwarg(self.assistant_service.stream_run, "allow_mail_search"):
                stream_kw["allow_mail_search"] = allow_mail_search
            if self._accepts_kwarg(self.assistant_service.stream_run, "mail_owner_user_id"):
                stream_kw["mail_owner_user_id"] = mail_owner_user_id
            if self._accepts_kwarg(self.assistant_service.stream_run, "mail_is_admin"):
                stream_kw["mail_is_admin"] = mail_is_admin
            if self._accepts_kwarg(self.assistant_service.stream_run, "allow_vault_search"):
                stream_kw["allow_vault_search"] = allow_vault_search
            if self._accepts_kwarg(self.assistant_service.stream_run, "vault_owner_user_id"):
                stream_kw["vault_owner_user_id"] = vault_owner_user_id
            if self._accepts_kwarg(self.assistant_service.stream_run, "vault_is_admin"):
                stream_kw["vault_is_admin"] = vault_is_admin
            if self._accepts_kwarg(self.assistant_service.stream_run, "owner_user_id"):
                stream_kw["owner_user_id"] = owner_user_id
            if self._accepts_kwarg(self.assistant_service.stream_run, "enforce_scope"):
                stream_kw["enforce_scope"] = enforce_scope
            return self.assistant_service.stream_run(**stream_kw)

        from services.task_registry_service import TaskRegistryService

        lock = self._get_session_lock(clean_sid)
        eff_cancel = cancel_event or threading.Event()
        TaskRegistryService.register_session_cancel_event(clean_sid, eff_cancel)

        def _tracked_iter() -> Iterator[dict[str, Any]]:
            acquired = False
            raw_iter: Any = None
            sid = clean_sid
            stream_key = uuid.uuid4().hex
            stream_task_id = None
            terminal = False
            stream_error = False
            try:
                if self._is_session_deleted(clean_sid):
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için işlem iptal edildi."}
                    return
                for ok, status_ev in self._acquire_session_lock_streaming(lock, eff_cancel):
                    if status_ev is not None:
                        yield status_ev
                    if ok:
                        acquired = lock is not None
                        break
                else:
                    return

                if self._is_session_deleted(clean_sid) or eff_cancel.is_set():
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindi veya işlem iptal edildi."}
                    return

                yield {"type": "status", "stage": "context", "message": "Sohbet bağlamı hazırlanıyor…"}
                sid, prior, prepared_ctx = self._prepare_chat_turn(
                    clean_sid,
                    eff_question,
                    mode=mode,
                    model_name=used_model,
                    attachments=att_meta,
                    display_question=(continuation_context or {}).get("display_question"),
                    owner_user_id=owner_user_id,
                    anon_token_hash=anon_token_hash,
                    is_admin=is_admin,
                    enforce_scope=enforce_scope,
                )
                if sid is None or self._is_session_deleted(clean_sid):
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için işlem durduruldu."}
                    return
                stream_kw: dict[str, Any] = {
                    "question": eff_question,
                    "prefer_cloud": prefer_cloud,
                    "allow_web_search": allow_web_search,
                    "allow_archive_search": allow_archive_search,
                    "export_pdf": export_pdf,
                    "save_to_desktop": save_to_desktop,
                    "local_model": local_model,
                    "think_mode": think_mode,
                    "conversation_history": prior,
                    "archive_top_k": archive_top_k,
                }
                if cloud_model:
                    stream_kw["cloud_model"] = cloud_model
                if prepared_ctx is not None and self._accepts_kwarg(self.assistant_service.stream_run, "prepared_context"):
                    stream_kw["prepared_context"] = prepared_ctx
                if self._accepts_kwarg(self.assistant_service.stream_run, "cancel_event"):
                    stream_kw["cancel_event"] = eff_cancel
                if sid is not None and self._accepts_kwarg(self.assistant_service.stream_run, "session_id"):
                    stream_kw["session_id"] = sid
                if resolved_atts and self._accepts_kwarg(self.assistant_service.stream_run, "attachments"):
                    stream_kw["attachments"] = resolved_atts
                if self._accepts_kwarg(self.assistant_service.stream_run, "allow_official_documents"):
                    stream_kw["allow_official_documents"] = allow_official_documents
                if self._accepts_kwarg(self.assistant_service.stream_run, "allow_mail_search"):
                    stream_kw["allow_mail_search"] = allow_mail_search
                if self._accepts_kwarg(self.assistant_service.stream_run, "mail_owner_user_id"):
                    stream_kw["mail_owner_user_id"] = mail_owner_user_id
                if self._accepts_kwarg(self.assistant_service.stream_run, "mail_is_admin"):
                    stream_kw["mail_is_admin"] = mail_is_admin
                if self._accepts_kwarg(self.assistant_service.stream_run, "allow_vault_search"):
                    stream_kw["allow_vault_search"] = allow_vault_search
                if self._accepts_kwarg(self.assistant_service.stream_run, "vault_owner_user_id"):
                    stream_kw["vault_owner_user_id"] = vault_owner_user_id
                if self._accepts_kwarg(self.assistant_service.stream_run, "vault_is_admin"):
                    stream_kw["vault_is_admin"] = vault_is_admin
                if self._accepts_kwarg(self.assistant_service.stream_run, "owner_user_id"):
                    stream_kw["owner_user_id"] = owner_user_id
                if self._accepts_kwarg(self.assistant_service.stream_run, "enforce_scope"):
                    stream_kw["enforce_scope"] = enforce_scope
                if continuation_context and self._accepts_kwarg(self.assistant_service.stream_run, "continuation_reads"):
                    stream_kw["continuation_reads"] = continuation_context["reads"]
                raw_iter = self.assistant_service.stream_run(**stream_kw)
                sess = self.engine.catalog.get_chat_session(sid) if sid else None
                if sess:
                    yield {"type": "session", "session_id": sid, "title": sess["title"]}
                meta_model: Optional[str] = None
                meta_think: Optional[bool] = None
                meta_ctx: Optional[int] = None
                for ev in raw_iter:
                    stream_task_id = ev.get("task_id") or stream_task_id
                    terminal = terminal or ev.get("type") in {"done", "cancelled"}
                    stream_error = stream_error or ev.get("type") == "error"
                    if self._is_session_deleted(clean_sid) or (
                        eff_cancel.is_set() and ev.get("type") not in {"cancelled", "done", "status", "sources", "heartbeat"}
                    ):
                        eff_cancel.set()
                        yield {"type": "cancelled", "message": "İstek kullanıcı tarafından iptal edildi."}
                        break
                    if ev.get("type") == "meta":
                        meta_model = ev.get("model") or meta_model
                        if isinstance(ev.get("think"), bool):
                            meta_think = ev["think"]
                        if ev.get("num_ctx"):
                            meta_ctx = int(ev["num_ctx"])
                    elif ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        if continuation_context:
                            payload["coverage"] = {
                                **(payload.get("coverage") or {}),
                                "original_user_message_id": continuation_context["original_user_message_id"],
                                "continued_from_message_id": continuation_context["continued_from_message_id"],
                            }
                        meta_str = self._format_stream_meta(mode, payload, meta_model or used_model, meta_think, meta_ctx)
                        self._finalize_chat_turn(
                            sid,
                            payload,
                            mode=mode,
                            model_name=meta_model or used_model,
                            title_model=local_model,
                            title_cloud_model=title_cloud_model,
                            meta_label=meta_str,
                            owner_user_id=owner_user_id,
                            anon_token_hash=anon_token_hash,
                            is_admin=is_admin,
                            enforce_scope=enforce_scope,
                        )
                        ev = {"type": "done", "payload": payload}
                    elif ev.get("type") == "cancelled" and ev.get("payload") and not self._is_session_deleted(clean_sid):
                        payload = dict(ev.get("payload") or {})
                        meta_str = self._format_stream_meta(mode, payload, meta_model or used_model, meta_think, meta_ctx)
                        self._finalize_chat_turn(
                            sid,
                            payload,
                            mode=mode,
                            model_name=meta_model or used_model,
                            meta_label=meta_str,
                            owner_user_id=owner_user_id,
                            anon_token_hash=anon_token_hash,
                            is_admin=is_admin,
                            enforce_scope=enforce_scope,
                        )
                        ev = dict(ev)
                        ev["payload"] = payload
                    yield ev
            except Exception:
                stream_error = True
                raise
            finally:
                if not terminal and not eff_cancel.is_set() and (stream_error or raw_iter is not None):
                    ChatIncidentService(self.engine.catalog).record(
                        sid, "stream_failed" if stream_error else "stream_interrupted",
                        task_id=stream_task_id, stream_key=stream_key,
                    )
                TaskRegistryService.unregister_session_cancel_event(clean_sid, eff_cancel)
                if raw_iter is not None and hasattr(raw_iter, "close"):
                    try:
                        raw_iter.close()
                    except Exception:
                        pass
                if acquired and lock is not None:
                    lock.release()

        return _tracked_iter()

    def export_pdf(
        self,
        title: str,
        markdown_text: str,
        save_to_desktop: bool = False,
        status: str = "completed",
        warnings: Optional[list[str]] = None,
        coverage: Optional[dict[str, Any]] = None,
        calculations: Optional[list[dict[str, Any]]] = None,
        *,
        project_name: Optional[str] = None,
        version_label: str = "v1.0",
        task_id: Optional[str] = None,
        citations: Optional[list[dict[str, Any]]] = None,
        exec_summary: Optional[dict[str, Any]] = None,
        methodology: Optional[str] = None,
        filters: Optional[list[str]] = None,
        units: Optional[list[str]] = None,
        appendices: Optional[list[dict[str, Any]]] = None,
        enforce_verified: bool = False,
        layout_mode: Optional[str] = None,
        document_type: Optional[str] = None,
        file_name: Optional[str] = None,
        corporate_template: Optional[bool] = None,
        user_request: Optional[str] = None,
        headerless: Optional[bool] = None,
        table_only: Optional[bool] = None,
        compact_single_page: Optional[bool] = None,
        include_sources: Optional[bool] = None,
        official_letter_date: Optional[str] = None,
        form_template_requires_date: Optional[bool] = None,
        document_id: Optional[str] = None,
    ) -> dict[str, Any]:
        norm_st = str(status or "completed").strip().lower()
        if enforce_verified and norm_st != "completed":
            raise ValueError("Doğrulanmamış veya kısmi sonuç nihai kurumsal rapor olarak yayımlanamaz.")

        # Doğrudan üretilen PDF ile sohbetten indirilen PDF aynı onaylı sürümü kullansın
        eff_doc_id = (document_id or "").strip() or (
            str(coverage.get("document_id") or "").strip() if isinstance(coverage, dict) else ""
        )
        req_layout_norm = str(document_type or layout_mode or "").strip().lower()
        if eff_doc_id and req_layout_norm not in {"corporate", "table_only"} and not corporate_template and not table_only:
            try:
                approved_draft = self.engine.catalog.get_official_document_draft(eff_doc_id)
                approved_pdf = (
                    dict(approved_draft.get("pdf_export") or {})
                    if isinstance(approved_draft, dict)
                    else {}
                )
                approved_fp = Path(str(approved_pdf.get("file_path") or "")) if approved_pdf.get("file_path") else None
                if approved_fp is not None and approved_fp.exists() and approved_pdf.get("download_url"):
                    if save_to_desktop and not approved_pdf.get("desktop_path"):
                        from services.atomic_file_delivery import atomic_deliver_file

                        target, _ = atomic_deliver_file(
                            approved_fp,
                            self.assistant_service.pdf_export.desktop_dir,
                            str(approved_pdf.get("file_name") or approved_fp.name),
                            expected_sha256=approved_pdf.get("sha256"),
                        )
                        approved_pdf["desktop_path"] = str(target)
                    approved_pdf["document_id"] = eff_doc_id
                    approved_pdf["reused_approved_version"] = True
                    return approved_pdf
            except Exception:
                pass

        clean_calcs = [
            dict(c)
            for c in (calculations or [])
            if isinstance(c, dict) and str(c.get("operation") or "").upper() != "PYTHON_EXEC"
        ]
        res = self.assistant_service.pdf_export.export_markdown_to_pdf(
            title=title,
            markdown_text=markdown_text,
            save_to_desktop=False if enforce_verified else save_to_desktop,
            status=status,
            warnings=warnings,
            coverage=coverage,
            calculations=clean_calcs,
            project_name=project_name,
            version_label=version_label,
            task_id=task_id,
            citations=citations,
            exec_summary=exec_summary,
            methodology=methodology,
            filters=filters,
            units=units,
            appendices=appendices,
            corporate_template=corporate_template,
            layout_mode=layout_mode,
            document_type=document_type,
            file_name=file_name,
            user_request=user_request,
            headerless=headerless,
            table_only=table_only,
            compact_single_page=compact_single_page,
            include_sources=include_sources,
            enforce_verified=enforce_verified,
            official_letter_date=official_letter_date,
            form_template_requires_date=form_template_requires_date,
        )
        if enforce_verified and not res.get("verified_badge"):
            Path(res["file_path"]).unlink(missing_ok=True)
            raise ValueError("Oluşturulan PDF raporu doğrulama rozeti alamadığı için yayımlanamaz.")
        if enforce_verified and save_to_desktop:
            from services.atomic_file_delivery import atomic_deliver_file

            pdf_fp = Path(res["file_path"])
            try:
                target, _ = atomic_deliver_file(
                    pdf_fp,
                    self.assistant_service.pdf_export.desktop_dir,
                    res["file_name"],
                    expected_sha256=res.get("sha256"),
                )
                res["desktop_path"] = str(target)
            except Exception:
                pdf_fp.unlink(missing_ok=True)
                raise
        return res

    def export_excel(
        self,
        title: str,
        *,
        project_name: str = "İstanbulzemin Kurumsal Arşiv Analizi",
        task_id: Optional[str] = None,
        version_label: str = "v1.0",
        status: str = "completed",
        currency_or_unit: str = "TL",
        scope_summary: str = "Aktif arşiv belgeleri ve doğrulanmış kaynak kayıtları",
        filters: Optional[list[str]] = None,
        data_rows: Optional[list[dict[str, Any]]] = None,
        assumptions: Optional[list[dict[str, Any]]] = None,
        calculation_specs: Optional[list[dict[str, Any]]] = None,
        citations: Optional[list[dict[str, Any]]] = None,
        calculations: Optional[Sequence[Any]] = None,
        warnings: Optional[list[str]] = None,
        inconsistencies: Optional[list[str]] = None,
        coverage: Optional[dict[str, Any]] = None,
        save_to_desktop: bool = False,
        enforce_verified: bool = False,
    ) -> dict[str, Any]:
        from datetime import datetime
        import uuid
        from services.excel_formatter import build_corporate_excel_report
        from services.pdf_export_service import sanitize_pdf_filename

        norm_st = str(status or "completed").strip().lower()
        if enforce_verified and norm_st != "completed":
            raise ValueError("Doğrulanmamış veya kısmi sonuç nihai kurumsal Excel raporu olarak yayımlanamaz.")

        bulk_tid = (
            (task_id or "").strip()
            or (str(coverage.get("bulk_task_id") or "").strip() if isinstance(coverage, dict) else "")
            or (str(coverage.get("task_id") or "").strip() if isinstance(coverage, dict) else "")
        )
        if bulk_tid and self.engine.catalog.get_bulk_research_plan(bulk_tid):
            return self.assistant_service.bulk_research_service.export_from_persisted_task(
                bulk_tid,
                save_to_desktop=save_to_desktop,
            )

        # calculations verildiyse ve data_rows verilmediyse otomatik satırlar üret
        eff_rows = list(data_rows or [])
        if not eff_rows and calculations:
            for idx, c in enumerate(calculations, start=1):
                if not isinstance(c, dict):
                    continue
                raw_res = c.get("result")
                num_val: Any = None
                if isinstance(raw_res, (int, float)) and not isinstance(raw_res, bool):
                    num_val = raw_res
                elif isinstance(raw_res, str):
                    cleaned = raw_res.replace("TL", "").replace("TRY", "").replace("gün", "").strip()
                    cleaned = cleaned.replace(".", "").replace(",", ".") if "," in cleaned else cleaned
                    try:
                        num_val = float(cleaned)
                    except ValueError:
                        num_val = None
                eff_rows.append(
                    {
                        "item": c.get("topic") or c.get("operation") or f"Hesap {idx}",
                        "unit": c.get("unit") or currency_or_unit,
                        "value": num_val,
                        "kind": "Hesaplama Kaydı",
                        "source_ref": f"K-{idx:02d}",
                        "source_detail": str(c.get("expression") or "Doğrulanmış hesaplama"),
                        "note": "Doğrulandı" if c.get("verified", True) else "Doğrulanmadı",
                    }
                )

        clean_title = (title or "İstanbulzemin AI Kurumsal Excel Raporu").strip()
        slug = sanitize_pdf_filename(clean_title, default="istanbulzemin_rapor")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        export_id = f"{slug}_{stamp}_{uuid.uuid4().hex[:6]}.xlsx"
        export_dir = self.assistant_service.python_executor.export_dir
        export_dir.mkdir(parents=True, exist_ok=True)
        out_path = export_dir / export_id

        res = build_corporate_excel_report(
            out_path,
            report_title=clean_title,
            project_name=project_name,
            task_id=task_id or (coverage.get("task_id") if isinstance(coverage, dict) else None),
            version_label=version_label,
            status=norm_st,
            currency_or_unit=currency_or_unit,
            scope_summary=scope_summary,
            filters=filters,
            data_rows=eff_rows or None,
            assumptions=assumptions,
            calculation_specs=calculation_specs,
            citations=citations,
            warnings=warnings,
            inconsistencies=inconsistencies,
            coverage=coverage,
        )

        if not res.get("validation", {}).get("valid"):
            out_path.unlink(missing_ok=True)
            raise ValueError("Oluşturulan Excel raporu yapısal doğrulamadan geçemediği için yayımlanmadı.")
        if enforce_verified and not res.get("verified_badge"):
            out_path.unlink(missing_ok=True)
            raise ValueError("Oluşturulan Excel raporu doğrulama rozeti alamadığı için yayımlanmadı.")

        desktop_path_str: Optional[str] = None
        if save_to_desktop:
            from services.atomic_file_delivery import atomic_deliver_file

            try:
                dest, _ = atomic_deliver_file(
                    out_path,
                    self.assistant_service.python_executor.desktop_dir,
                    f"{slug}.xlsx",
                )
                desktop_path_str = str(dest)
            except Exception:
                out_path.unlink(missing_ok=True)
                raise

        res["export_id"] = export_id
        res["download_url"] = f"/api/export/file/{export_id}"
        res["desktop_path"] = desktop_path_str
        return res

    def resolve_pdf_export_path(self, export_id: str) -> Optional[Path]:
        return self.assistant_service.pdf_export.resolve_export_path(export_id)

    def resolve_file_export_path(self, export_id: str) -> Optional[Path]:
        return self.assistant_service.python_executor.resolve_export_path(export_id)

    def search_only(self, query: str, top_k: int = 10) -> list[dict[str, Any]]:
        hits = self.engine.search_hybrid_rrf(query=query, top_k=top_k)
        return [asdict(h) for h in hits]

    def search_multi_level(
        self,
        query: str,
        top_k: int = 10,
        max_per_document: int = 3,
        session_id: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Faz 4 — 3 Seviyeli Hibrit Arama ve Belge Çeşitliliği MVVM fonksiyonu."""
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, _, _ = self._prepare_chat_turn(session_id, query, mode="search", model_name="search")
            priority = getattr(getattr(self.engine, "ollama", None), "interactive_query_priority", nullcontext)
            with priority():
                results = self.engine.search_multi_level(
                    query=query,
                    top_k=top_k,
                    max_per_document=max_per_document,
                )
            items = [r.to_dict() for r in results]
            if sid:
                answer = (
                    "\n\n".join(f"### [{i + 1}] {h.get('title') or h.get('file_name')}\n{h.get('content', '')}" for i, h in enumerate(items))
                    if items
                    else "İlgili kaynak bulunamadı."
                )
                self.engine.catalog.append_chat_message(
                    session_id=sid,
                    role="assistant",
                    content=answer,
                    mode="search",
                    meta="Üç seviyeli arama · Model yanıtı üretilmedi",
                    provider_used="search",
                    citations=items,
                    status="completed" if items else "partial",
                    coverage={
                        "mode": "search",
                        "knowledge_type": "archive",
                        "sources_count": len(items),
                        "verified": bool(items),
                        "missing_evidence": not bool(items),
                    },
                )
            return items

    def research(
        self,
        query: str,
        max_steps: int = 5,
        prefer_cloud: bool = False,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """Faz 5 — Soru Yönlendirme ve Akıllı Araştırma (Research Agent) MVVM fonksiyonu."""
        mode = "research_cloud" if prefer_cloud else "research"
        used_model = self.engine.provider.cloud_readiness()["model"] if prefer_cloud else (local_model or self.engine.provider.ollama_model)
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, _, prepared_ctx = self._prepare_chat_turn(session_id, query, mode=mode, model_name=used_model)
            prev_model = self.engine.provider.ollama_model
            prev_think = self.engine.provider.think_enabled
            try:
                if local_model:
                    clean = local_model.strip()
                    if "cloud" in clean.lower():
                        raise ValueError("Yerel araştırma için bulut modeli seçilemez.")
                    self.engine.provider.ollama_model = clean
                if think_mode is not None:
                    self.engine.provider.think_enabled = bool(think_mode)
                r_kw: dict[str, Any] = {"query": query, "max_steps": max_steps, "prefer_cloud": prefer_cloud}
                if prepared_ctx is not None and self._accepts_kwarg(self.engine.plan_and_research, "prepared_context"):
                    r_kw["prepared_context"] = prepared_ctx
                result = asdict(self.engine.plan_and_research(**r_kw))
                meta_str = self._format_stream_meta(mode, result, None if prefer_cloud else used_model, think_mode, None)
                self._finalize_chat_turn(sid, result, mode=mode, model_name=used_model, meta_label=meta_str)
                return result
            finally:
                self.engine.provider.ollama_model = prev_model
                self.engine.provider.think_enabled = prev_think

    def calculate_table_metric(
        self,
        doc_id: int,
        target_column: str,
        operation: str = "SUM",
        sheet_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Faz 6 — Tablo verileri üzerinde kesin analitik hesaplama yapar."""
        tables = self.engine.reconstruct_table(doc_id=doc_id, sheet_name=sheet_name)
        if not tables:
            return {"error": f"ID {doc_id} için yapısal tablo bulunamadı."}
        if len(tables) > 1 and sheet_name is None:
            raise ValueError("Birden fazla çalışma sayfası var; hesaplanacak sayfayı seçin.")
        res = self.engine.calculate_metric(
            table=tables[0],
            target_column=target_column,
            operation=operation,
        )
        return asdict(res)

    def simulate_salary_raise(
        self,
        doc_id: int,
        salary_column: str = "Maas",
        name_column: str = "Ad_Soyad",
        role_column: str = "Gorev",
        inflation_rate: float = 0.35,
        senior_roles_bonus: float = 0.05,
        employer_overhead_multiplier: float = 1.225,
        sheet_name: Optional[str] = None,
    ) -> dict[str, Any]:
        """Faz 6 — Personel maaş zammı ve şirket toplam maliyet simülasyonu yapar."""
        tables = self.engine.reconstruct_table(doc_id=doc_id, sheet_name=sheet_name)
        if not tables:
            return {"error": f"ID {doc_id} için yapısal bordro tablosu bulunamadı."}
        return self.engine.simulate_salary_raise(
            table=tables[0],
            salary_column=salary_column,
            name_column=name_column,
            role_column=role_column,
            inflation_rate=inflation_rate,
            senior_roles_bonus=senior_roles_bonus,
            employer_overhead_multiplier=employer_overhead_multiplier,
        )

    def get_document_tables(self, doc_id: int) -> list[dict[str, Any]]:
        """Faz 9/6 — Seçilen belgedeki sayfa adlarını ve sütun başlıklarını listeler."""
        tables = self.engine.reconstruct_table(doc_id=doc_id, sheet_name=None)
        return [
            {
                "sheet_name": t.sheet_name,
                "headers": t.headers,
                "row_count": len(t.rows),
            }
            for t in tables
        ]

    def find_entity_relations(self, entity: str) -> list[dict[str, Any]]:
        """Faz 7 — Verilen kişi, kurum veya kavram adıyla ilişkili belgeleri döner."""
        cleaned = (entity or "").strip()
        if not cleaned:
            return []
        return self.engine.relation_service.find_documents_by_entity(cleaned)

    def get_project_graph(self, project_code: str) -> dict[str, Any]:
        """Faz 7 — Bir projeye ait ilişkili belgeler ve varlık ağını döner."""
        network = self.engine.get_project_ecosystem(project_code=project_code)
        return asdict(network)

    def detect_discrepancies(self, project_code: str) -> list[dict[str, Any]]:
        """Faz 7 — Bir projeye ait belgeler arasındaki tutarsızlıkları döner."""
        discrepancies = self.engine.detect_cross_document_discrepancies(project_code=project_code)
        return [asdict(d) for d in discrepancies]

    # ------------------------------------------------------------------
    # Kurum Profilleri ve Resmî Belge Etkileşimli İş Akışı
    # ------------------------------------------------------------------

    def list_org_profiles(self) -> list[dict[str, Any]]:
        return self.engine.catalog.list_organization_profiles()

    def create_org_profile(
        self,
        *,
        legal_name: str,
        address: str = "",
        signatory_name: str = "",
        signatory_title: str = "",
        require_tc_kimlik: bool = False,
        is_default: bool = False,
    ) -> dict[str, Any]:
        return self.engine.catalog.create_organization_profile(
            legal_name=legal_name,
            address=address,
            signatory_name=signatory_name,
            signatory_title=signatory_title,
            require_tc_kimlik=require_tc_kimlik,
            is_default=is_default,
        )

    def update_org_profile(
        self,
        profile_id: int,
        *,
        legal_name: Optional[str] = None,
        address: Optional[str] = None,
        signatory_name: Optional[str] = None,
        signatory_title: Optional[str] = None,
        require_tc_kimlik: Optional[bool] = None,
        is_default: Optional[bool] = None,
    ) -> Optional[dict[str, Any]]:
        return self.engine.catalog.update_organization_profile(
            profile_id,
            legal_name=legal_name,
            address=address,
            signatory_name=signatory_name,
            signatory_title=signatory_title,
            require_tc_kimlik=require_tc_kimlik,
            is_default=is_default,
        )

    def delete_org_profile(self, profile_id: int) -> bool:
        return self.engine.catalog.delete_organization_profile(profile_id)

    def get_official_document(self, document_id: str) -> Optional[dict[str, Any]]:
        return self.assistant_service.official_doc_service.get_document_state(document_id)

    def answer_official_document_question(
        self,
        *,
        document_id: str,
        question_id: str,
        selected_option_id: Optional[str] = None,
        free_text: Optional[str] = None,
        action: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> dict[str, Any]:
        return self.assistant_service.official_doc_service.answer_question(
            document_id=document_id,
            question_id=question_id,
            selected_option_id=selected_option_id,
            free_text=free_text,
            action=action,
            idempotency_key=idempotency_key,
        )

    def get_bulk_research_state(self, task_id: str) -> Optional[dict[str, Any]]:
        plan = self.engine.catalog.get_bulk_research_plan(task_id)
        if plan is None:
            return None
        ds = plan.get("dataset") if isinstance(plan.get("dataset"), dict) else {}
        return {
            "task_id": plan["task_id"],
            "session_id": plan.get("session_id"),
            "user_request": plan.get("user_request"),
            "entity_type": plan.get("entity_type"),
            "inclusion_criterion": plan.get("inclusion_criterion"),
            "criterion_label": plan.get("criterion_label"),
            "status": plan.get("status"),
            "phase": plan.get("phase"),
            "total_accessible_docs": int(plan.get("total_accessible_docs") or 0),
            "candidate_docs_total": int(plan.get("candidate_docs_total") or 0),
            "scanned_docs_count": int(plan.get("scanned_docs_count") or 0),
            "unreadable_docs_count": int(plan.get("unreadable_docs_count") or 0),
            "inspected_records_count": int(plan.get("inspected_records_count") or 0),
            "re_search_count": int(plan.get("re_search_count") or 0),
            "dataset_version": int(plan.get("dataset_version") or 0),
            "dataset_summary": ds.get("summary") if isinstance(ds, dict) else None,
            "output_file": plan.get("output_file"),
            "error_message": plan.get("error_message"),
        }

    def stream_resume_bulk_research(
        self,
        task_id: str,
        *,
        save_to_desktop: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        plan = self.engine.catalog.get_bulk_research_plan(task_id)
        if plan is None:
            raise LookupError(f"Toplu araştırma görevi bulunamadı: {task_id}")
        sid = (plan.get("session_id") or "").strip() or None
        lock = self._get_session_lock(sid)
        eff_cancel = cancel_event or threading.Event()

        def _tracked() -> Iterator[dict[str, Any]]:
            acquired = False
            raw_iter: Any = None
            try:
                for ok, status_ev in self._acquire_session_lock_streaming(lock, eff_cancel):
                    if status_ev is not None:
                        yield status_ev
                    if ok:
                        acquired = lock is not None
                        break
                else:
                    return

                raw_iter = self.assistant_service.bulk_research_service.stream_resume(
                    task_id,
                    save_to_desktop=save_to_desktop,
                    cancel_event=eff_cancel,
                )
                for ev in raw_iter:
                    if ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        if sid and not payload.get("idempotent_replay"):
                            meta_str = self._format_stream_meta("assistant", payload, None, None, None)
                            self._finalize_chat_turn(
                                sid,
                                payload,
                                mode="assistant",
                                model_name="bulk_research_pipeline",
                                meta_label=meta_str,
                            )
                        ev = {"type": "done", "payload": payload}
                    yield ev
            finally:
                if raw_iter is not None and hasattr(raw_iter, "close"):
                    try:
                        raw_iter.close()
                    except Exception:
                        pass
                if acquired and lock is not None:
                    lock.release()

        return _tracked()

    def get_person_table_state(self, task_id: str) -> Optional[dict[str, Any]]:
        job = self.engine.catalog.get_person_field_job(task_id)
        if job is None:
            return None
        rows = self.engine.catalog.get_person_field_rows(task_id)
        stats = self.assistant_service.person_field_table_service.compute_row_stats(rows)
        return {
            "found": True,
            "task_id": job["task_id"],
            "session_id": job.get("session_id"),
            "user_request": job.get("user_request"),
            "requested_field": job.get("requested_field"),
            "field_label": job.get("field_label"),
            "output_format": job.get("output_format"),
            "status": job.get("status"),
            "total_rows": int(job.get("total_rows") or 0),
            "current_row_index": int(job.get("current_row_index") or 0),
            "checked_count": int(job.get("checked_count") or 0),
            "verified_count": int(job.get("verified_count") or 0),
            "row_progress": stats,
            "rows": rows,
            "payload": job.get("payload"),
            "error_message": job.get("error_message"),
        }

    def stream_resume_person_table(
        self,
        task_id: str,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> Iterator[dict[str, Any]]:
        job = self.engine.catalog.get_person_field_job(task_id)
        if job is None:
            raise LookupError(f"Kişi listesi tablo görevi bulunamadı: {task_id}")
        sid = (job.get("session_id") or "").strip() or None
        lock = self._get_session_lock(sid)
        eff_cancel = cancel_event or threading.Event()

        from services.task_registry_service import TaskRegistryService

        def _tracked() -> Iterator[dict[str, Any]]:
            acquired = False
            raw_iter: Any = None
            TaskRegistryService.register_session_cancel_event(sid, eff_cancel)
            try:
                for ok, status_ev in self._acquire_session_lock_streaming(lock, eff_cancel):
                    if status_ev is not None:
                        yield status_ev
                    if ok:
                        acquired = lock is not None
                        break
                else:
                    return

                if self._is_session_deleted(sid):
                    yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için devam işlemi durduruldu."}
                    return

                raw_iter = self.assistant_service.person_field_table_service.stream_resume(
                    task_id,
                    cancel_event=eff_cancel,
                )
                for ev in raw_iter:
                    if self._is_session_deleted(sid):
                        eff_cancel.set()
                        yield {"type": "cancelled", "message": "Sohbet oturumu silindiği için işlem durduruldu."}
                        break
                    if ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        is_replay = bool(ev.get("idempotent_replay") or payload.get("idempotent_replay"))
                        if sid and not is_replay:
                            meta_str = self._format_stream_meta("assistant", payload, None, None, None)
                            self._finalize_chat_turn(
                                sid,
                                payload,
                                mode="assistant",
                                model_name="person_field_table_workflow",
                                meta_label=meta_str,
                            )
                        done_ev: dict[str, Any] = {"type": "done", "payload": payload}
                        if is_replay:
                            done_ev["idempotent_replay"] = True
                        ev = done_ev
                    elif ev.get("type") == "cancelled" and ev.get("payload"):
                        payload = dict(ev.get("payload") or {})
                        if sid and not ev.get("idempotent_replay"):
                            meta_str = self._format_stream_meta("assistant", payload, None, None, None)
                            self._finalize_chat_turn(
                                sid,
                                payload,
                                mode="assistant",
                                model_name="person_field_table_workflow",
                                meta_label=meta_str,
                            )
                        ev = dict(ev)
                        ev["payload"] = payload
                    yield ev
            finally:
                TaskRegistryService.unregister_session_cancel_event(sid, eff_cancel)
                if raw_iter is not None and hasattr(raw_iter, "close"):
                    try:
                        raw_iter.close()
                    except Exception:
                        pass
                if acquired and lock is not None:
                    lock.release()

        return _tracked()
