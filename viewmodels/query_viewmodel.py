"""İstanbulzemin AI — Sorgu ve Kaynak Araştırma ViewModel'i (Faz 0)."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict
import inspect
from pathlib import Path
import threading
from typing import Any, Iterator, Optional

from models.engine_model import EngineModel
from services.conversation_context_service import (
    ConversationContextService,
    PreparedConversationContext,
)
from services.general_assistant_service import GeneralAssistantService


class QueryViewModel:
    """Kullanıcı sorgularını ve kaynak doğrulamalı cevapları yöneten MVVM katmanı."""

    def __init__(self, engine: EngineModel) -> None:
        self.engine = engine
        self.assistant_service = GeneralAssistantService(engine)
        self.context_service = ConversationContextService(self.engine.catalog)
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

    def list_chat_sessions(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.engine.catalog.list_chat_sessions(limit=limit)

    def create_chat_session(
        self,
        title: Optional[str] = None,
        mode: str = "assistant",
        model_name: Optional[str] = None,
    ) -> dict[str, Any]:
        active_model = model_name or self.engine.provider.ollama_model
        return self.engine.catalog.create_chat_session(
            title=title,
            mode=mode,
            model_name=active_model,
        )

    def get_chat_session(self, session_id: str) -> Optional[dict[str, Any]]:
        return self.engine.catalog.get_chat_session(session_id)

    def rename_chat_session(self, session_id: str, title: str) -> Optional[dict[str, Any]]:
        return self.engine.catalog.rename_chat_session(session_id, title)

    def delete_chat_session(self, session_id: str) -> bool:
        return self.engine.catalog.delete_chat_session(session_id)

    def _prepare_chat_turn(
        self,
        session_id: Optional[str],
        question: str,
        mode: str,
        model_name: Optional[str] = None,
    ) -> tuple[Optional[str], list[dict[str, str]], Optional[PreparedConversationContext]]:
        sid = (session_id or "").strip() or None
        if not sid:
            return None, [], None
        self.engine.catalog.create_chat_session(session_id=sid, mode=mode, model_name=model_name)
        prior_context_msgs = self.engine.catalog.get_session_context_messages(sid, limit_messages=12)
        prior_history = self.engine.catalog.get_recent_chat_history(sid, limit_messages=8)
        prepared_ctx = self.context_service.prepare(
            session_id=sid,
            current_query=question,
            prior_messages=prior_context_msgs,
        )
        self.engine.catalog.append_chat_message(
            session_id=sid,
            role="user",
            content=question,
            mode=mode,
            model_name=model_name,
        )
        return sid, prior_history, prepared_ctx

    def _finalize_chat_turn(
        self,
        session_id: Optional[str],
        payload: dict[str, Any],
        mode: str,
        model_name: Optional[str] = None,
        meta_label: Optional[str] = None,
    ) -> None:
        if not session_id:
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
        self.engine.catalog.append_chat_message(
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
        )
        payload["session_id"] = session_id

    @staticmethod
    def _format_stream_meta(mode: str, payload: dict[str, Any], meta_model: Optional[str], meta_think: Optional[bool], meta_ctx: Optional[int]) -> str:
        provider_names = {
            "local_qwen3": "Yerel model",
            "cloud_gemini": "Bulut modeli (Gemini)",
            "cloud_antigravity_cli": "Antigravity CLI",
            "python_analytics": "Kaynak hücrelerle hesaplama",
            "research_agent": "Kaynak araştırması",
            "deterministic_analytics": "Kesin tablo analizi",
            "knowledge_graph": "Bilgi grafı",
            "extractive_fallback": "Model yanıtı alınamadı · Kaynak alıntıları",
            "none": "Yeterli kanıt bulunamadı",
        }
        if mode in {"research", "research_cloud"}:
            return f"Planlı araştırma ({payload.get('strategy') or mode}) · {payload.get('total_steps', 0)} adım"
        p_used = payload.get("provider_used") or ""
        base_provider = provider_names.get(p_used, p_used or "yerel")
        if mode in {"assistant", "assistant_cloud"}:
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

    def ask(
        self,
        question: str,
        top_k: int = 10,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
    ) -> dict[str, Any]:
        mode = "cloud" if prefer_cloud else "local"
        used_model = local_model or self.engine.provider.ollama_model
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, _, prepared_ctx = self._prepare_chat_turn(session_id, question, mode=mode, model_name=used_model)
            kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
            if local_model:
                kw["local_model"] = local_model
            if think_mode is not None:
                kw["think_mode"] = think_mode
            if prepared_ctx is not None and self._accepts_kwarg(self.engine.answer_question, "prepared_context"):
                kw["prepared_context"] = prepared_ctx
            payload = asdict(self.engine.answer_question(**kw))
            meta_str = self._format_stream_meta(mode, payload, None if prefer_cloud else used_model, think_mode, None)
            self._finalize_chat_turn(sid, payload, mode=mode, model_name=used_model, meta_label=meta_str)
            return payload

    def stream_ask(
        self,
        question: str,
        top_k: int = 10,
        prefer_cloud: bool = True,
        local_model: Optional[str] = None,
        think_mode: Optional[bool] = None,
        session_id: Optional[str] = None,
    ) -> Iterator[dict[str, Any]]:
        mode = "cloud" if prefer_cloud else "local"
        used_model = local_model or self.engine.provider.ollama_model
        clean_sid = (session_id or "").strip() or None
        if not clean_sid:
            kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
            if local_model:
                kw["local_model"] = local_model
            if think_mode is not None:
                kw["think_mode"] = think_mode
            return self.engine.stream_answer_question(**kw)

        lock = self._get_session_lock(clean_sid)

        def _tracked_iter() -> Iterator[dict[str, Any]]:
            with (lock if lock is not None else nullcontext()):
                sid, _, prepared_ctx = self._prepare_chat_turn(clean_sid, question, mode=mode, model_name=used_model)
                kw: dict[str, Any] = {"question": question, "top_k": top_k, "prefer_cloud": prefer_cloud}
                if local_model:
                    kw["local_model"] = local_model
                if think_mode is not None:
                    kw["think_mode"] = think_mode
                if prepared_ctx is not None and self._accepts_kwarg(self.engine.stream_answer_question, "prepared_context"):
                    kw["prepared_context"] = prepared_ctx
                raw_iter = self.engine.stream_answer_question(**kw)
                sess = self.engine.catalog.get_chat_session(sid) if sid else None
                if sess:
                    yield {"type": "session", "session_id": sid, "title": sess["title"]}
                meta_model: Optional[str] = None
                meta_think: Optional[bool] = None
                meta_ctx: Optional[int] = None
                for ev in raw_iter:
                    if ev.get("type") == "meta":
                        meta_model = ev.get("model") or meta_model
                        if isinstance(ev.get("think"), bool):
                            meta_think = ev["think"]
                        if ev.get("num_ctx"):
                            meta_ctx = int(ev["num_ctx"])
                    elif ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        meta_str = self._format_stream_meta(mode, payload, meta_model or used_model, meta_think, meta_ctx)
                        self._finalize_chat_turn(sid, payload, mode=mode, model_name=meta_model or used_model, meta_label=meta_str)
                        ev = {"type": "done", "payload": payload}
                    yield ev

        return _tracked_iter()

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
        archive_top_k: int = 8,
    ) -> dict[str, Any]:
        mode = "assistant_cloud" if prefer_cloud else "assistant"
        used_model = local_model or self.engine.provider.ollama_model
        lock = self._get_session_lock(session_id)
        with (lock if lock is not None else nullcontext()):
            sid, prior, prepared_ctx = self._prepare_chat_turn(session_id, question, mode=mode, model_name=used_model)
            run_kw: dict[str, Any] = {
                "question": question,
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
            if prepared_ctx is not None and self._accepts_kwarg(self.assistant_service.run, "prepared_context"):
                run_kw["prepared_context"] = prepared_ctx
            payload = self.assistant_service.run(**run_kw)
            meta_str = self._format_stream_meta(mode, payload, None if prefer_cloud else used_model, think_mode, None)
            self._finalize_chat_turn(sid, payload, mode=mode, model_name=used_model, meta_label=meta_str)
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
        archive_top_k: int = 8,
    ) -> Iterator[dict[str, Any]]:
        mode = "assistant_cloud" if prefer_cloud else "assistant"
        used_model = local_model or self.engine.provider.ollama_model
        clean_sid = (session_id or "").strip() or None
        if not clean_sid:
            return self.assistant_service.stream_run(
                question=question,
                prefer_cloud=prefer_cloud,
                allow_web_search=allow_web_search,
                allow_archive_search=allow_archive_search,
                export_pdf=export_pdf,
                save_to_desktop=save_to_desktop,
                local_model=local_model,
                think_mode=think_mode,
                conversation_history=[],
                archive_top_k=archive_top_k,
            )

        lock = self._get_session_lock(clean_sid)

        def _tracked_iter() -> Iterator[dict[str, Any]]:
            with (lock if lock is not None else nullcontext()):
                sid, prior, prepared_ctx = self._prepare_chat_turn(clean_sid, question, mode=mode, model_name=used_model)
                stream_kw: dict[str, Any] = {
                    "question": question,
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
                if prepared_ctx is not None and self._accepts_kwarg(self.assistant_service.stream_run, "prepared_context"):
                    stream_kw["prepared_context"] = prepared_ctx
                raw_iter = self.assistant_service.stream_run(**stream_kw)
                sess = self.engine.catalog.get_chat_session(sid) if sid else None
                if sess:
                    yield {"type": "session", "session_id": sid, "title": sess["title"]}
                meta_model: Optional[str] = None
                meta_think: Optional[bool] = None
                meta_ctx: Optional[int] = None
                for ev in raw_iter:
                    if ev.get("type") == "meta":
                        meta_model = ev.get("model") or meta_model
                        if isinstance(ev.get("think"), bool):
                            meta_think = ev["think"]
                        if ev.get("num_ctx"):
                            meta_ctx = int(ev["num_ctx"])
                    elif ev.get("type") == "done":
                        payload = dict(ev.get("payload") or {})
                        meta_str = self._format_stream_meta(mode, payload, meta_model or used_model, meta_think, meta_ctx)
                        self._finalize_chat_turn(sid, payload, mode=mode, model_name=meta_model or used_model, meta_label=meta_str)
                        ev = {"type": "done", "payload": payload}
                    yield ev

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
    ) -> dict[str, Any]:
        norm_st = str(status or "completed").strip().lower()
        if enforce_verified and norm_st != "completed":
            raise ValueError("Doğrulanmamış veya kısmi sonuç nihai kurumsal rapor olarak yayımlanamaz.")
        return self.assistant_service.pdf_export.export_markdown_to_pdf(
            title=title,
            markdown_text=markdown_text,
            save_to_desktop=save_to_desktop,
            status=status,
            warnings=warnings,
            coverage=coverage,
            calculations=calculations,
            project_name=project_name,
            version_label=version_label,
            task_id=task_id,
            citations=citations,
            exec_summary=exec_summary,
            methodology=methodology,
            filters=filters,
            units=units,
            appendices=appendices,
        )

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
        calculations: Optional[list[dict[str, Any]]] = None,
        warnings: Optional[list[str]] = None,
        inconsistencies: Optional[list[str]] = None,
        coverage: Optional[dict[str, Any]] = None,
        save_to_desktop: bool = False,
        enforce_verified: bool = False,
    ) -> dict[str, Any]:
        from datetime import datetime
        import shutil
        import uuid
        from services.excel_formatter import build_corporate_excel_report
        from services.pdf_export_service import sanitize_pdf_filename

        norm_st = str(status or "completed").strip().lower()
        if enforce_verified and norm_st != "completed":
            raise ValueError("Doğrulanmamış veya kısmi sonuç nihai kurumsal Excel raporu olarak yayımlanamaz.")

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

        desktop_path_str: Optional[str] = None
        if save_to_desktop and res.get("validation", {}).get("valid"):
            dest = self.assistant_service.python_executor._unique_desktop_destination(
                self.assistant_service.python_executor.desktop_dir,
                f"{slug}.xlsx",
            )
            shutil.copy2(out_path, dest)
            desktop_path_str = str(dest)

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
        used_model = local_model or self.engine.provider.ollama_model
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


