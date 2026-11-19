"""İstanbulzemin AI — FastAPI Web Görünümü (Faz 0 Temel API)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from urllib.parse import urlsplit

from viewmodels.main_viewmodel import MainViewModel


class ScanRequest(BaseModel):
    directories: list[str] = Field(min_length=1, max_length=10)


class QueryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=12000)
    top_k: int = Field(default=10, ge=1, le=50)
    prefer_cloud: bool = Field(default_factory=lambda: os.getenv("ISTANBULZEMIN_PREFER_CLOUD", "0") == "1")
    local_model: Optional[str] = Field(default=None, max_length=120)
    think_mode: Optional[bool] = None
    session_id: Optional[str] = Field(default=None, max_length=80)


class AssistantRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=12000)
    prefer_cloud: bool = Field(default_factory=lambda: os.getenv("ISTANBULZEMIN_PREFER_CLOUD", "0") == "1")
    allow_web_search: bool = True
    allow_archive_search: bool = True
    export_pdf: bool = False
    save_to_desktop: bool = False
    local_model: Optional[str] = Field(default=None, max_length=120)
    think_mode: Optional[bool] = None
    session_id: Optional[str] = Field(default=None, max_length=80)
    archive_top_k: int = Field(default=8, ge=1, le=50)


class LocalModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    model: Optional[str] = Field(default=None, max_length=120)
    think_enabled: Optional[bool] = None


class ChatCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: Optional[str] = Field(default=None, max_length=120)
    mode: str = Field(default="assistant", max_length=40)
    model_name: Optional[str] = Field(default=None, max_length=120)


class ChatRenameRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)


class PdfExportRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(default="İstanbulzemin AI Raporu", min_length=1, max_length=200)
    markdown_text: str = Field(min_length=1, max_length=120000)
    save_to_desktop: bool = False
    status: str = Field(default="completed", max_length=40)
    warnings: list[str] = Field(default_factory=list)
    coverage: Optional[dict[str, Any]] = None
    calculations: list[dict[str, Any]] = Field(default_factory=list)
    project_name: Optional[str] = Field(default=None, max_length=200)
    version_label: str = Field(default="v1.0", max_length=40)
    task_id: Optional[str] = Field(default=None, max_length=80)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    exec_summary: Optional[dict[str, Any]] = None
    methodology: Optional[str] = Field(default=None, max_length=2000)
    filters: list[str] = Field(default_factory=list)
    units: list[str] = Field(default_factory=list)
    appendices: list[dict[str, Any]] = Field(default_factory=list)
    enforce_verified: bool = False


class ExcelExportRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(default="İstanbulzemin AI Kurumsal Excel Raporu", min_length=1, max_length=200)
    project_name: str = Field(default="İstanbulzemin Kurumsal Arşiv Analizi", max_length=200)
    task_id: Optional[str] = Field(default=None, max_length=80)
    version_label: str = Field(default="v1.0", max_length=40)
    status: str = Field(default="completed", max_length=40)
    currency_or_unit: str = Field(default="TL", max_length=32)
    scope_summary: str = Field(default="Aktif arşiv belgeleri ve doğrulanmış kaynak kayıtları", max_length=500)
    filters: list[str] = Field(default_factory=list)
    data_rows: list[dict[str, Any]] = Field(default_factory=list)
    assumptions: list[dict[str, Any]] = Field(default_factory=list)
    calculation_specs: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    calculations: list[dict[str, Any]] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    inconsistencies: list[str] = Field(default_factory=list)
    coverage: Optional[dict[str, Any]] = None
    save_to_desktop: bool = False
    enforce_verified: bool = False


class MultiLevelSearchRequest(BaseModel):
    query: str
    top_k: int = Field(default=10, ge=1, le=50)
    max_per_document: int = Field(default=3, ge=1, le=20)
    session_id: Optional[str] = Field(default=None, max_length=80)


class ResearchRequest(BaseModel):
    query: str
    max_steps: int = Field(default=5, ge=1, le=10)
    prefer_cloud: bool = Field(default_factory=lambda: os.getenv("ISTANBULZEMIN_PREFER_CLOUD", "0") == "1")
    local_model: Optional[str] = Field(default=None, max_length=120)
    think_mode: Optional[bool] = None
    session_id: Optional[str] = Field(default=None, max_length=80)


class CalculateMetricRequest(BaseModel):
    doc_id: int
    target_column: str
    operation: Literal["SUM", "AVG", "MIN", "MAX", "COUNT"] = "SUM"
    sheet_name: Optional[str] = None


class SalarySimulationRequest(BaseModel):
    doc_id: int
    salary_column: str = "Maas"
    name_column: str = "Ad_Soyad"
    role_column: str = "Gorev"
    inflation_rate: float = 0.35
    senior_roles_bonus: float = 0.05
    employer_overhead_multiplier: float = 1.225
    sheet_name: Optional[str] = None


class RegisterShareRequest(BaseModel):
    share_id: str
    name: str
    path: str
    read_only: bool = True


class MaskPiiRequest(BaseModel):
    text: str


class VerifyAiPolicyRequest(BaseModel):
    confidentiality: str
    content_sample: str = ""
    requested_provider: str = "gemini"


class CreateBackupRequest(BaseModel):
    backup_dir: str


class RestoreBackupRequest(BaseModel):
    manifest_path: str


def create_app(main_vm: MainViewModel) -> FastAPI:
    app = FastAPI(
        title="İstanbulzemin AI — Kurumsal Araştırma Asistanı ve Yönetim Paneli",
        version="0.9.0-faz9",
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    @app.middleware("http")
    async def local_access(request: Request, call_next):
        # No authenticated multi-user deployment exists yet. Fail closed off loopback.
        host = request.url.hostname
        if host not in {"localhost", "127.0.0.1", "::1", "testserver"}:
            return JSONResponse({"detail": "Bu pilot yalnızca yerel erişime açıktır."}, status_code=403)
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.url.netloc:
            return JSONResponse({"detail": "Farklı kaynaktan erişim reddedildi."}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; frame-ancestors 'none'"
        return response

    @app.exception_handler(ValueError)
    async def invalid_value(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.get("/", response_class=HTMLResponse)
    def index_dashboard() -> HTMLResponse:
        template_path = Path(__file__).parent / "templates" / "index.html"
        if template_path.exists():
            return HTMLResponse(content=template_path.read_text(encoding="utf-8"))
        return HTMLResponse(content="<h1>İstanbulzemin AI — Sistem Yönetim Merkezi</h1>")

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        return main_vm.get_system_status()

    @app.get("/api/models/local")
    def get_local_models() -> dict[str, Any]:
        return main_vm.get_local_models_state()

    @app.post("/api/models/local")
    def configure_local_models(req: LocalModelConfigRequest) -> dict[str, Any]:
        return main_vm.update_local_model_settings(
            model=req.model,
            think_enabled=req.think_enabled,
        )

    @app.post("/api/scan")
    def scan_archive(req: ScanRequest) -> dict[str, Any]:
        try:
            return main_vm.scan_vm.run_archive_scan([Path(d) for d in req.directories])
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/query")
    def query_archive(req: QueryRequest) -> dict[str, Any]:
        return main_vm.query_vm.ask(
            question=req.question,
            top_k=req.top_k,
            prefer_cloud=req.prefer_cloud,
            local_model=req.local_model,
            think_mode=req.think_mode,
            session_id=req.session_id,
        )

    @app.post("/api/query/stream")
    def query_archive_stream(req: QueryRequest) -> StreamingResponse:
        def _ndjson_iter():
            for event in main_vm.query_vm.stream_ask(
                question=req.question,
                top_k=req.top_k,
                prefer_cloud=req.prefer_cloud,
                local_model=req.local_model,
                think_mode=req.think_mode,
                session_id=req.session_id,
            ):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(
            _ndjson_iter(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/assistant/ask")
    def ask_general_assistant(req: AssistantRequest) -> dict[str, Any]:
        return main_vm.query_vm.ask_assistant(
            question=req.question,
            prefer_cloud=req.prefer_cloud,
            allow_web_search=req.allow_web_search,
            allow_archive_search=req.allow_archive_search,
            export_pdf=req.export_pdf,
            save_to_desktop=req.save_to_desktop,
            local_model=req.local_model,
            think_mode=req.think_mode,
            session_id=req.session_id,
            archive_top_k=req.archive_top_k,
        )

    @app.post("/api/assistant/stream")
    def stream_general_assistant(req: AssistantRequest) -> StreamingResponse:
        def _ndjson_iter():
            for event in main_vm.query_vm.stream_assistant(
                question=req.question,
                prefer_cloud=req.prefer_cloud,
                allow_web_search=req.allow_web_search,
                allow_archive_search=req.allow_archive_search,
                export_pdf=req.export_pdf,
                save_to_desktop=req.save_to_desktop,
                local_model=req.local_model,
                think_mode=req.think_mode,
                session_id=req.session_id,
                archive_top_k=req.archive_top_k,
            ):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(
            _ndjson_iter(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/chats")
    def list_chats() -> list[dict[str, Any]]:
        return main_vm.query_vm.list_chat_sessions()

    @app.post("/api/chats")
    def create_chat(req: Optional[ChatCreateRequest] = Body(default=None)) -> dict[str, Any]:
        return main_vm.query_vm.create_chat_session(
            title=req.title if req else None,
            mode=req.mode if req else "assistant",
            model_name=req.model_name if req else None,
        )

    @app.get("/api/chats/{session_id}")
    def get_chat(session_id: str) -> dict[str, Any]:
        session = main_vm.query_vm.get_chat_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return session

    @app.patch("/api/chats/{session_id}")
    @app.post("/api/chats/{session_id}/rename")
    def rename_chat(session_id: str, req: ChatRenameRequest) -> dict[str, Any]:
        session = main_vm.query_vm.rename_chat_session(session_id, req.title)
        if session is None:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return session

    @app.delete("/api/chats/{session_id}")
    def delete_chat(session_id: str) -> dict[str, Any]:
        ok = main_vm.query_vm.delete_chat_session(session_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return {"deleted": True, "session_id": session_id}

    @app.post("/api/export/pdf")
    def export_answer_pdf(req: PdfExportRequest) -> dict[str, Any]:
        return main_vm.query_vm.export_pdf(
            title=req.title,
            markdown_text=req.markdown_text,
            save_to_desktop=req.save_to_desktop,
            status=req.status,
            warnings=req.warnings,
            coverage=req.coverage,
            calculations=req.calculations,
            project_name=req.project_name,
            version_label=req.version_label,
            task_id=req.task_id,
            citations=req.citations,
            exec_summary=req.exec_summary,
            methodology=req.methodology,
            filters=req.filters,
            units=req.units,
            appendices=req.appendices,
            enforce_verified=req.enforce_verified,
        )

    @app.post("/api/export/excel")
    def export_answer_excel(req: ExcelExportRequest) -> dict[str, Any]:
        return main_vm.query_vm.export_excel(
            title=req.title,
            project_name=req.project_name,
            task_id=req.task_id,
            version_label=req.version_label,
            status=req.status,
            currency_or_unit=req.currency_or_unit,
            scope_summary=req.scope_summary,
            filters=req.filters,
            data_rows=req.data_rows,
            assumptions=req.assumptions,
            calculation_specs=req.calculation_specs,
            citations=req.citations,
            calculations=req.calculations,
            warnings=req.warnings,
            inconsistencies=req.inconsistencies,
            coverage=req.coverage,
            save_to_desktop=req.save_to_desktop,
            enforce_verified=req.enforce_verified,
        )

    @app.get("/api/export/pdf/{export_id}")
    def download_exported_pdf(export_id: str) -> FileResponse:
        path = main_vm.query_vm.resolve_pdf_export_path(export_id)
        if path is None:
            raise HTTPException(status_code=404, detail="PDF dosyası bulunamadı.")
        return FileResponse(path, filename=path.name, media_type="application/pdf")

    @app.get("/api/export/file/{export_id}")
    def download_exported_file(export_id: str) -> FileResponse:
        import mimetypes

        path = main_vm.query_vm.resolve_file_export_path(export_id)
        if path is None:
            raise HTTPException(status_code=404, detail="Dosya bulunamadı.")
        ext_map = {
            ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            ".xls": "application/vnd.ms-excel",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ".csv": "text/csv; charset=utf-8",
            ".json": "application/json; charset=utf-8",
            ".pdf": "application/pdf",
        }
        media_type = ext_map.get(path.suffix.lower()) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        return FileResponse(path, filename=path.name, media_type=media_type)

    @app.post("/api/search/multi-level")
    def search_multi_level(req: MultiLevelSearchRequest) -> list[dict[str, Any]]:
        return main_vm.query_vm.search_multi_level(
            query=req.query,
            top_k=req.top_k,
            max_per_document=req.max_per_document,
            session_id=req.session_id,
        )

    @app.post("/api/research")
    def research_archive(req: ResearchRequest) -> dict[str, Any]:
        return main_vm.query_vm.research(
            query=req.query,
            max_steps=req.max_steps,
            prefer_cloud=req.prefer_cloud,
            local_model=req.local_model,
            think_mode=req.think_mode,
            session_id=req.session_id,
        )

    @app.post("/api/research/stream")
    def research_archive_stream(req: ResearchRequest) -> StreamingResponse:
        def _ndjson_iter():
            yield json.dumps(
                {"type": "status", "stage": "research", "message": "Planlı araştırma adımları yürütülüyor…"},
                ensure_ascii=False,
            ) + "\n"
            res = main_vm.query_vm.research(
                query=req.query,
                max_steps=req.max_steps,
                prefer_cloud=req.prefer_cloud,
                local_model=req.local_model,
                think_mode=req.think_mode,
                session_id=req.session_id,
            )
            yield json.dumps(
                {"type": "sources", "sources": res.get("sources_cited") or []},
                ensure_ascii=False,
            ) + "\n"
            yield json.dumps({"type": "done", "payload": res}, ensure_ascii=False) + "\n"

        return StreamingResponse(
            _ndjson_iter(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/analytics/calculate")
    def calculate_metric(req: CalculateMetricRequest) -> dict[str, Any]:
        return main_vm.query_vm.calculate_table_metric(
            doc_id=req.doc_id,
            target_column=req.target_column,
            operation=req.operation,
            sheet_name=req.sheet_name,
        )

    @app.post("/api/analytics/simulate-salary")
    def simulate_salary(req: SalarySimulationRequest) -> dict[str, Any]:
        return main_vm.query_vm.simulate_salary_raise(
            doc_id=req.doc_id,
            salary_column=req.salary_column,
            name_column=req.name_column,
            role_column=req.role_column,
            inflation_rate=req.inflation_rate,
            senior_roles_bonus=req.senior_roles_bonus,
            employer_overhead_multiplier=req.employer_overhead_multiplier,
            sheet_name=req.sheet_name,
        )

    @app.get("/api/analytics/tables/{doc_id}")
    def list_document_tables(doc_id: int) -> list[dict[str, Any]]:
        return main_vm.query_vm.get_document_tables(doc_id=doc_id)

    @app.get("/api/relations/project/{project_code}")
    def get_project_relations(project_code: str) -> dict[str, Any]:
        return main_vm.query_vm.get_project_graph(project_code=project_code)

    @app.get("/api/relations/entity")
    def get_entity_relations(q: str) -> list[dict[str, Any]]:
        return main_vm.query_vm.find_entity_relations(entity=q)

    @app.get("/api/relations/discrepancies/{project_code}")
    def get_project_discrepancies(project_code: str) -> list[dict[str, Any]]:
        return main_vm.query_vm.detect_discrepancies(project_code=project_code)

    # ------------------------------------------------------------------------
    # Faz 8: Ağ, Güvenlik, KVKK, Artımlı Senkronizasyon ve Yedekleme Endpoints
    # ------------------------------------------------------------------------

    @app.post("/api/network/shares")
    def register_network_share(req: RegisterShareRequest) -> dict[str, Any]:
        from models.schemas import NetworkShareConfig
        cfg = NetworkShareConfig(
            share_id=req.share_id,
            name=req.name,
            path=req.path,
            read_only=req.read_only,
        )
        main_vm.auth_vm.register_share(cfg)
        return {"success": True, "share": req.model_dump()}

    @app.get("/api/network/shares")
    def list_network_shares() -> list[dict[str, Any]]:
        return main_vm.auth_vm.list_shares()

    @app.post("/api/network/sync")
    def run_network_sync() -> dict[str, Any]:
        return main_vm.auth_vm.run_incremental_sync()

    @app.post("/api/security/mask-pii")
    def mask_pii(req: MaskPiiRequest) -> dict[str, Any]:
        return main_vm.auth_vm.mask_text_pii(req.text)

    @app.post("/api/security/verify-policy")
    def verify_ai_policy(req: VerifyAiPolicyRequest) -> dict[str, Any]:
        return main_vm.auth_vm.verify_ai_routing(
            confidentiality=req.confidentiality,
            content_sample=req.content_sample,
            requested_provider=req.requested_provider,
        )

    @app.post("/api/backup/create")
    def create_snapshot_backup(req: CreateBackupRequest) -> dict[str, Any]:
        return main_vm.auth_vm.create_backup(req.backup_dir)

    @app.get("/api/backup/list")
    def list_backups(backup_dir: str) -> list[dict[str, Any]]:
        return main_vm.auth_vm.list_backups(backup_dir)

    @app.post("/api/backup/verify")
    def verify_backup(req: RestoreBackupRequest) -> dict[str, Any]:
        return main_vm.auth_vm.verify_backup(req.manifest_path)

    @app.post("/api/backup/restore")
    def restore_backup(req: RestoreBackupRequest) -> dict[str, Any]:
        return main_vm.auth_vm.restore_backup(req.manifest_path)

    # ------------------------------------------------------------------------
    # Faz 9: Arşiv Belgeleri ve Derin Analiz Kuyruk Yönetim Uç Noktaları
    # ------------------------------------------------------------------------

    @app.post("/api/evaluation/run")
    def evaluate_suite(dataset: dict[str, Any]):
        return main_vm.eval_vm.evaluate_suite(dataset)

    @app.get("/api/archive/documents")
    def list_archive_documents() -> list[dict[str, Any]]:
        return main_vm.engine.catalog.get_all_documents()

    @app.get("/api/archive/documents/{doc_id}/versions")
    def document_versions(doc_id: int):
        try:
            return main_vm.source_vm.versions(doc_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/source")
    def version_source(doc_id: int, version_id: int):
        try:
            return main_vm.source_vm.source(doc_id, version_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/trace/{level}/{item_id}")
    def source_trace(level: int, item_id: int):
        try:
            return main_vm.source_vm.trace(level, item_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/hierarchy")
    def version_hierarchy(doc_id: int, version_id: int):
        try:
            return main_vm.source_vm.hierarchy(doc_id,version_id)
        except LookupError as exc:
            raise HTTPException(404,str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/original")
    def original_document(doc_id: int, version_id: int):
        try:
            path=main_vm.source_vm.current_original(doc_id,version_id)
            return FileResponse(path,filename=path.name,media_type='application/octet-stream')
        except LookupError as exc:
            raise HTTPException(404,str(exc))

    @app.get("/api/archive/problematic")
    def list_problematic_documents() -> list[dict[str, Any]]:
        docs = main_vm.engine.catalog.get_all_documents()
        return [d for d in docs if d.get("health_status") != "healthy"]

    @app.get("/api/jobs/overview")
    def get_jobs_overview() -> dict[str, Any]:
        return main_vm.jobs_vm.get_queue_overview()

    @app.get("/api/jobs/model-status")
    def get_local_model_status() -> dict[str, Any]:
        return main_vm.engine.ollama.readiness()

    @app.get("/api/jobs/model")
    def get_jobs_model_settings() -> dict[str, Any]:
        return main_vm.jobs_vm.get_model_settings()

    @app.post("/api/jobs/model")
    def configure_jobs_model_settings(req: LocalModelConfigRequest) -> dict[str, Any]:
        return main_vm.jobs_vm.update_model_settings(
            model=req.model,
            think_enabled=req.think_enabled,
        )

    @app.post("/api/jobs/start")
    def start_jobs_worker(req: Optional[LocalModelConfigRequest] = Body(default=None)) -> dict[str, Any]:
        return main_vm.jobs_vm.start_background(
            model=req.model if req else None,
            think_enabled=req.think_enabled if req else None,
        )

    @app.post("/api/jobs/stop")
    def stop_jobs_worker() -> dict[str, Any]:
        return main_vm.jobs_vm.stop_worker()

    @app.post("/api/jobs/retry")
    def retry_failed_jobs() -> dict[str, Any]:
        return main_vm.jobs_vm.retry_failed_jobs()

    @app.post("/api/jobs/enqueue")
    def enqueue_unindexed_jobs() -> dict[str, Any]:
        return main_vm.jobs_vm.enqueue_unindexed_documents()

    @app.get("/api/tasks")
    def list_tasks(
        limit: int = 50,
        status: Optional[str] = None,
        task_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        return main_vm.jobs_vm.list_tasks(limit=limit, status=status, task_type=task_type)

    @app.get("/api/tasks/{task_id}")
    def get_task_detail(task_id: str) -> dict[str, Any]:
        task = main_vm.jobs_vm.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Görev kaydı bulunamadı.")
        return task

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel_task(task_id: str) -> dict[str, Any]:
        task = main_vm.jobs_vm.cancel_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="İptal edilecek görev bulunamadı.")
        return task

    @app.post("/api/tasks/{task_id}/retry")
    def retry_task(task_id: str) -> dict[str, Any]:
        try:
            return main_vm.jobs_vm.prepare_resume_task(task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/pilot/audit")
    def audit_pilot_readonly() -> dict[str, Any]:
        from services.pilot_audit_service import audit_pilot_catalog

        db_path = getattr(main_vm.engine.catalog, "db_path", ":memory:")
        if not db_path or str(db_path) == ":memory:":
            raise HTTPException(status_code=400, detail="Bellek içi katalog salt-okunur dosya denetimi desteklemiyor.")
        return audit_pilot_catalog(
            sqlite_path=db_path,
            archive_roots=main_vm.engine.security_policy.allowed_roots,
            ollama=main_vm.engine.ollama,
            check_qdrant_parity=True,
        )

    @app.get("/api/migration/readiness")
    def get_migration_readiness() -> dict[str, Any]:
        return main_vm.jobs_vm.get_migration_readiness()

    @app.get("/api/migration/ledger")
    def list_migration_ledger(limit: int = 20) -> list[dict[str, Any]]:
        return main_vm.engine.catalog.list_migration_ledger(limit=limit)

    return app


