"""İstanbulzemin AI — FastAPI Web Görünümü (Faz 0 Temel API)."""

from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import os
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.datastructures import Headers, URL
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from urllib.parse import urlsplit

from viewmodels.main_viewmodel import MainViewModel


class ScanRequest(BaseModel):
    directories: list[str] = Field(min_length=1, max_length=10)
    ocr_device: Optional[str] = Field(default=None, max_length=16)
    embedding_device: Optional[str] = Field(default=None, max_length=16)
    pdf_backend: Optional[str] = Field(default=None, max_length=16)


class ArchiveScanStartRequest(BaseModel):
    directories: Optional[list[str]] = Field(default=None, max_length=20)
    run_kind: str = Field(default="initial_scan", max_length=40)
    ocr_device: Optional[str] = Field(default=None, max_length=16)
    embedding_device: Optional[str] = Field(default=None, max_length=16)
    pdf_backend: Optional[str] = Field(default=None, max_length=16)


class ComputeUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    ocr_device: Optional[str] = Field(default=None, max_length=16)
    ocr_threads: Optional[int] = Field(default=None, ge=0, le=64)
    pdf_backend: Optional[str] = Field(default=None, max_length=16)
    embedding_device: Optional[str] = Field(default=None, max_length=16)
    deep_analysis_device: Optional[str] = Field(default=None, max_length=16)
    chat_device: Optional[str] = Field(default=None, max_length=16)
    qdrant_mode: Optional[str] = Field(default=None, max_length=32)
    qdrant_url: Optional[str] = Field(default=None, max_length=300)


class ArchiveSourceRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    path: str = Field(min_length=1, max_length=1000)
    name: Optional[str] = Field(default=None, max_length=160)
    source_id: Optional[str] = Field(default=None, max_length=80)
    watch_enabled: bool = True
    read_only: bool = True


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
    archive_top_k: Optional[int] = Field(default=None, ge=1, le=50)


class LocalModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    model: Optional[str] = Field(default=None, max_length=120)
    think_enabled: Optional[bool] = None


class LocalModelPullRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    reference: str = Field(min_length=1, max_length=600)


class LocalModelDeleteRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    model: str = Field(min_length=1, max_length=240)


class CloudModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    gemini_api_key: Optional[str] = Field(default=None, max_length=512)
    clear_api_key: bool = False
    gemini_backend: Optional[str] = Field(default=None, max_length=32)
    gemini_model: Optional[str] = Field(default=None, max_length=120)
    agy_model: Optional[str] = Field(default=None, max_length=120)
    agy_cli_path: Optional[str] = Field(default=None, max_length=512)


class CloudCliInstallRequest(BaseModel):
    force_update: bool = False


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
    layout_mode: Optional[str] = Field(default=None, max_length=32)
    document_type: Optional[str] = Field(default=None, max_length=32)
    file_name: Optional[str] = Field(default=None, max_length=120)
    corporate_template: Optional[bool] = None
    user_request: Optional[str] = Field(default=None, max_length=2000)
    headerless: Optional[bool] = None
    table_only: Optional[bool] = None
    compact_single_page: Optional[bool] = None
    include_sources: Optional[bool] = None
    official_letter_date: Optional[str] = Field(default=None, max_length=80)
    form_template_requires_date: Optional[bool] = None
    document_id: Optional[str] = Field(default=None, max_length=80)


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


class OrgProfileCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    legal_name: str = Field(min_length=2, max_length=250)
    address: str = Field(default="", max_length=500)
    signatory_name: str = Field(default="", max_length=160)
    signatory_title: str = Field(default="", max_length=160)
    require_tc_kimlik: bool = False
    is_default: bool = False


class OrgProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    legal_name: Optional[str] = Field(default=None, min_length=2, max_length=250)
    address: Optional[str] = Field(default=None, max_length=500)
    signatory_name: Optional[str] = Field(default=None, max_length=160)
    signatory_title: Optional[str] = Field(default=None, max_length=160)
    require_tc_kimlik: Optional[bool] = None
    is_default: Optional[bool] = None


class OfficialDocumentAnswerRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    selected_option_id: Optional[str] = Field(default=None, max_length=120)
    free_text: Optional[str] = Field(default=None, max_length=600)
    action: Optional[str] = Field(default=None, max_length=40)
    idempotency_key: Optional[str] = Field(default=None, max_length=120)


class BulkResumeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    save_to_desktop: bool = False



_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "testserver"}


def _is_lan_access_enabled() -> bool:
    allow_lan = os.getenv("ISTANBULZEMIN_ALLOW_LAN", "").strip().lower()
    if allow_lan in {"1", "true", "yes", "on"}:
        return True
    if allow_lan in {"0", "false", "no", "off"}:
        return False
    bind_host = (os.getenv("ISTANBULZEMIN_BIND_HOST") or os.getenv("ISTANBULZEMIN_HOST") or "").strip().lower()
    return bool(bind_host and bind_host not in {"127.0.0.1", "localhost", "::1"})


def _host_matches_pattern(clean_host: str, pattern: str) -> bool:
    pat = pattern.strip().lower().strip("[]")
    if not pat:
        return False
    if pat == "*" or clean_host == pat:
        return True
    if pat.startswith("*.") and len(pat) > 2:
        suffix = pat[1:]  # '.istanbulzemin.com'
        return clean_host.endswith(suffix) or clean_host == pat[2:]
    return False


def _normalize_netloc(netloc: str, scheme: str) -> str:
    low = (netloc or "").strip().lower()
    if not low:
        return ""
    if scheme == "http" and low.endswith(":80") and not low.endswith("]:80"):
        return low[:-3]
    if scheme == "https" and low.endswith(":443") and not low.endswith("]:443"):
        return low[:-4]
    return low


def _is_allowed_request_host(host: Optional[str]) -> bool:
    if not host:
        return False
    clean = host.strip().lower().strip("[]")
    if clean in _LOOPBACK_HOSTS:
        return True

    raw_extra = os.getenv("ISTANBULZEMIN_ALLOWED_HOSTS", "").strip()
    if raw_extra:
        for part in raw_extra.split(","):
            if _host_matches_pattern(clean, part):
                return True

    if not _is_lan_access_enabled():
        return False

    try:
        ipaddress.ip_address(clean)
        return True
    except ValueError:
        pass

    if clean == "istanbulzemin.com" or clean.endswith(".istanbulzemin.com"):
        return True

    try:
        local_names = {
            socket.gethostname().strip().lower(),
            socket.getfqdn().strip().lower(),
        }
    except Exception:
        local_names = set()
    return clean in local_names or clean.endswith(".local") or clean.endswith(".lan")


class _LocalAccessSecurityMiddleware:
    """Pure ASGI loopback/LAN/Origin koruması ve güvenlik başlıkları (akış tamponlamasız)."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        url = URL(scope=scope)
        if not _is_allowed_request_host(url.hostname):
            resp = JSONResponse({"detail": "Bu sunucu adresi (Host) üzerinden erişime izin verilmiyor."}, status_code=403)
            await resp(scope, receive, send)
            return

        headers = Headers(scope=scope)
        origin = headers.get("origin")
        if origin:
            parsed_origin = urlsplit(origin)
            req_scheme = (url.scheme or "http").lower()
            if _normalize_netloc(parsed_origin.netloc, parsed_origin.scheme.lower()) != _normalize_netloc(url.netloc, req_scheme):
                resp = JSONResponse({"detail": "Farklı kaynaktan erişim reddedildi."}, status_code=403)
                await resp(scope, receive, send)
                return

        sec_headers: dict[bytes, bytes] = {
            b"x-content-type-options": b"nosniff",
            b"referrer-policy": b"same-origin",
            b"content-security-policy": (
                b"default-src 'self'; script-src 'self'; style-src 'self'; "
                b"img-src 'self' data:; frame-ancestors 'none'"
            ),
        }
        req_path = str(scope.get("path") or "")
        if req_path in {"", "/"} or req_path.startswith("/static/"):
            sec_headers[b"cache-control"] = b"no-cache, must-revalidate"

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                raw_headers = [
                    (k, v)
                    for k, v in (message.get("headers") or ())
                    if k.lower() not in sec_headers
                ]
                raw_headers.extend(sec_headers.items())
                message["headers"] = raw_headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _accepts_kwarg(fn: Any, kwarg_name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == kwarg_name:
            return True
    return False


def _ndjson_streaming_response(
    make_iter: Callable[[threading.Event], Iterator[dict[str, Any]]],
    *,
    request: Optional[Request] = None,
) -> StreamingResponse:
    cancel_event = threading.Event()

    async def _async_ndjson():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        def _worker() -> None:
            gen = None
            try:
                gen = make_iter(cancel_event)
                for event in gen:
                    if cancel_event.is_set() and event.get("type") not in {"cancelled", "done"}:
                        if event.get("type") in {"status", "heartbeat"}:
                            continue
                        break
                    line = json.dumps(event, ensure_ascii=False) + "\n"
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, line)
                    except RuntimeError:
                        break
            except Exception as exc:
                if not cancel_event.is_set():
                    from models.catalog_model import is_sqlite_lock_error
                    busy = is_sqlite_lock_error(exc)
                    err_line = (
                        json.dumps(
                            {
                                "type": "error",
                                "error_code": "database_busy" if busy else type(exc).__name__,
                                "message": "Veritabanı şu anda meşgul. Biraz sonra yeniden deneyin." if busy else str(exc) or "Akış sırasında beklenmeyen bir hata oluştu.",
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, err_line)
                    except RuntimeError:
                        pass
            finally:
                if gen is not None and hasattr(gen, "close"):
                    try:
                        gen.close()
                    except Exception:
                        pass
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, None)
                except RuntimeError:
                    pass

        worker = threading.Thread(target=_worker, name="iz-ndjson-stream", daemon=True)
        worker.start()
        try:
            while True:
                if request is not None:
                    try:
                        if await request.is_disconnected():
                            cancel_event.set()
                    except Exception:
                        pass
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=0.15)
                    except asyncio.TimeoutError:
                        continue
                else:
                    item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            cancel_event.set()

    return StreamingResponse(
        _async_ndjson(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def create_app(main_vm: MainViewModel) -> FastAPI:
    app = FastAPI(
        title="İstanbulzemin AI — Kurumsal Araştırma Asistanı ve Yönetim Paneli",
        version="0.9.0-faz9",
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.add_middleware(_LocalAccessSecurityMiddleware)

    @app.exception_handler(ValueError)
    async def invalid_value(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(PermissionError)
    async def denied(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    from services.profile_switch_service import ProfileSwitchConflictError, ProfileSwitchInProgressError

    @app.exception_handler(ProfileSwitchInProgressError)
    async def switch_in_progress(request, exc):
        return JSONResponse(
            {"detail": str(exc), "error_code": "profile_switch_in_progress"},
            status_code=503,
        )

    @app.exception_handler(ProfileSwitchConflictError)
    async def switch_conflict(request, exc):
        return JSONResponse(
            {"detail": str(exc), "error_code": "profile_switch_conflict"},
            status_code=409,
        )

    @app.get("/service-worker.js", include_in_schema=False)
    def app_service_worker() -> FileResponse:
        return FileResponse(
            Path(__file__).parent / "static" / "service-worker.js",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/", response_class=HTMLResponse)
    def index_dashboard() -> HTMLResponse:
        import hashlib

        template_path = Path(__file__).parent / "templates" / "index.html"
        static_dir = Path(__file__).parent / "static"
        if template_path.exists():
            html = template_path.read_text(encoding="utf-8")
            for asset_name in ("dashboard.css", "dashboard.js", "install.js"):
                asset_path = static_dir / asset_name
                if asset_path.exists():
                    digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:12]
                    html = html.replace(f"/static/{asset_name}", f"/static/{asset_name}?v={digest}")
            return HTMLResponse(
                content=html,
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return HTMLResponse(content="<h1>İstanbulzemin AI — Sistem Yönetim Merkezi</h1>")

    @app.get("/api/status")
    def get_status() -> dict[str, Any]:
        return main_vm.get_system_status()

    @app.post("/api/system/graceful-stop")
    def request_graceful_shutdown() -> dict[str, Any]:
        active_desc = ""
        watcher = getattr(getattr(main_vm, "archive_ops_vm", None), "watcher", None)
        if watcher is not None:
            try:
                watcher.request_stop()
                active_desc = watcher.describe_active_work()
            except Exception:
                pass
        jobs_vm = getattr(main_vm, "jobs_vm", None)
        if jobs_vm is not None:
            try:
                jobs_vm.stop_worker()
            except Exception:
                pass
        hook = getattr(app.state, "shutdown_hook", None)
        if callable(hook):
            timer = threading.Timer(0.15, hook)
            timer.daemon = True
            timer.start()
        return {
            "stopping": True,
            "hook_registered": callable(hook),
            "active_work": active_desc or "boşta",
        }

    @app.get("/api/models/local")
    def get_local_models() -> dict[str, Any]:
        return main_vm.get_local_models_state()

    @app.post("/api/models/local")
    def configure_local_models(req: LocalModelConfigRequest) -> dict[str, Any]:
        return main_vm.update_local_model_settings(
            model=req.model,
            think_enabled=req.think_enabled,
        )

    @app.post("/api/models/local/pull")
    def pull_local_model(req: LocalModelPullRequest) -> dict[str, Any]:
        try:
            return main_vm.pull_local_model(req.reference)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/models/local/pull/stream")
    async def pull_local_model_stream(req: LocalModelPullRequest) -> StreamingResponse:
        # Bulut / geçersiz referans hatalarını akış başlamadan 422 ile yakala
        main_vm.engine.ollama.normalize_model_pull_reference(req.reference)

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            return main_vm.stream_pull_local_model(req.reference, cancel_event=cancel_event)

        return _ndjson_streaming_response(_make_iter)

    @app.post("/api/models/local/delete")
    def delete_local_model_post(req: LocalModelDeleteRequest) -> dict[str, Any]:
        try:
            return main_vm.delete_local_model(req.model)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.delete("/api/models/local/{model_name:path}")
    def delete_local_model_by_path(model_name: str) -> dict[str, Any]:
        try:
            return main_vm.delete_local_model(model_name)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.get("/api/models/cloud")
    def get_cloud_models(probe: bool = False) -> dict[str, Any]:
        return main_vm.get_cloud_model_settings(probe_cli=probe)

    @app.post("/api/models/cloud")
    def configure_cloud_models(req: CloudModelConfigRequest) -> dict[str, Any]:
        try:
            return main_vm.update_cloud_model_settings(
                gemini_api_key=req.gemini_api_key,
                clear_api_key=req.clear_api_key,
                gemini_backend=req.gemini_backend,
                gemini_model=req.gemini_model,
                agy_model=req.agy_model,
                agy_cli_path=req.agy_cli_path,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/models/cloud/install-cli")
    def install_cloud_antigravity_cli(req: CloudCliInstallRequest = Body(default_factory=CloudCliInstallRequest)) -> dict[str, Any]:
        try:
            return main_vm.install_antigravity_cli(force_update=req.force_update)
        except RuntimeError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/models/cloud/test")
    def test_cloud_connection() -> dict[str, Any]:
        return main_vm.test_cloud_connection()

    @app.get("/api/system/hardware")
    def get_system_hardware(refresh: bool = False) -> dict[str, Any]:
        return main_vm.get_hardware_and_compute(refresh=refresh)

    @app.post("/api/system/hardware/scan")
    def scan_system_hardware() -> dict[str, Any]:
        return main_vm.get_hardware_and_compute(refresh=True)

    @app.get("/api/system/compute")
    def get_system_compute(refresh: bool = False) -> dict[str, Any]:
        return main_vm.get_hardware_and_compute(refresh=refresh)

    @app.put("/api/system/compute")
    def update_system_compute(req: ComputeUpdateRequest) -> dict[str, Any]:
        updates = req.model_dump(exclude_none=True)
        try:
            return main_vm.update_compute_settings(updates)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/scan")
    def scan_archive(req: ScanRequest) -> dict[str, Any]:
        overrides = {
            k: v
            for k, v in {
                "ocr_device": req.ocr_device,
                "embedding_device": req.embedding_device,
                "pdf_backend": req.pdf_backend,
            }.items()
            if v is not None
        }
        if overrides:
            main_vm.update_compute_settings(overrides)
        try:
            return main_vm.scan_vm.run_archive_scan([Path(d) for d in req.directories])
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/archive/operations")
    def get_archive_operations() -> dict[str, Any]:
        return main_vm.archive_ops_vm.get_operations_overview()

    @app.get("/api/live/progress/stream")
    @app.get("/api/archive/operations/stream")
    async def stream_live_progress(
        request: Request,
        max_events: Optional[int] = None,
        doc_limit: int = 120,
        doc_filter: Optional[str] = None,
    ) -> StreamingResponse:
        import time
        from datetime import datetime, timezone

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            watcher = getattr(getattr(main_vm, "archive_ops_vm", None), "watcher", None)
            last_seq = -1
            last_digest: Optional[str] = None
            last_emit_at = 0.0
            emitted = 0

            while not cancel_event.is_set():
                if max_events is not None and emitted >= max_events:
                    break
                try:
                    archive_ops = main_vm.archive_ops_vm.get_operations_overview()
                    jobs = main_vm.jobs_vm.get_queue_overview(doc_limit=doc_limit, doc_filter=doc_filter)
                    catalog = main_vm.engine.catalog.get_catalog_stats()
                except Exception as exc:
                    yield {
                        "type": "status",
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "message": f"Durum okunurken geçici hata: {exc}",
                    }
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        break
                    cancel_event.wait(timeout=0.5)
                    continue

                active_run = archive_ops.get("active_run")
                paused_run = archive_ops.get("paused_run")
                worker_state = archive_ops.get("worker") or {}
                sources = archive_ops.get("sources") or []
                has_queued = any(
                    int(s.get("pending_count") or 0) > 0 or int(s.get("processing_count") or 0) > 0
                    for s in sources
                )
                any_active = (
                    bool(active_run)
                    or (has_queued and not bool(worker_state.get("is_paused")))
                    or bool(worker_state.get("pause_requested"))
                    or bool(jobs.get("is_running"))
                    or bool(jobs.get("stop_requested"))
                )
                focus_run = archive_ops.get("focus_run") or {}
                live_job = (jobs.get("live_status") or {}).get("current_job") or {}
                seq_now = int(getattr(watcher, "_progress_seq", 0) or 0) if watcher is not None else 0
                sig = json.dumps(
                    {
                        "seq": seq_now,
                        "worker": [
                            worker_state.get("status"),
                            bool(worker_state.get("is_paused")),
                            bool(worker_state.get("pause_requested")),
                        ],
                        "paused_run_id": paused_run.get("run_id") if isinstance(paused_run, dict) else None,
                        "run": [
                            focus_run.get("run_id"),
                            focus_run.get("status"),
                            focus_run.get("discovery_complete"),
                            focus_run.get("discovered_files"),
                            focus_run.get("processed_files"),
                            focus_run.get("total_files"),
                            focus_run.get("current_stage"),
                            focus_run.get("current_file"),
                            focus_run.get("chunks_written"),
                            focus_run.get("chunks_expected"),
                        ],
                        "jobs": [
                            jobs.get("is_running"),
                            jobs.get("stop_requested"),
                            jobs.get("completed_count"),
                            jobs.get("pending_count"),
                            jobs.get("failed_count"),
                            live_job.get("id"),
                            live_job.get("stage"),
                            live_job.get("segment_index"),
                            live_job.get("response_chars"),
                            live_job.get("thinking_chars"),
                        ],
                        "cat": [
                            catalog.get("total_documents"),
                            catalog.get("indexed_documents"),
                            catalog.get("active_chunks"),
                        ],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
                now_m = time.monotonic()
                should_emit = (
                    emitted == 0
                    or sig != last_digest
                    or seq_now != last_seq
                    or (any_active and (now_m - last_emit_at) >= 0.8)
                    or ((now_m - last_emit_at) >= 5.0)
                )
                if should_emit:
                    last_digest = sig
                    last_seq = seq_now
                    last_emit_at = now_m
                    yield {
                        "type": "progress",
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "active": any_active,
                        "archive_ops": archive_ops,
                        "jobs": jobs,
                        "catalog": catalog,
                    }
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        break

                wait_sec = 0.35 if any_active else 1.5
                if watcher is not None:
                    watcher.wait_for_progress(last_seq, timeout=wait_sec)
                else:
                    cancel_event.wait(timeout=wait_sec)

        return _ndjson_streaming_response(_make_iter, request=request)

    @app.post("/api/archive/scans")
    def start_background_archive_scan(
        req: Optional[ArchiveScanStartRequest] = Body(default=None),
    ) -> Any:
        from services.archive_watcher_service import WorkerLockConflictError

        if req is not None:
            overrides = {
                k: v
                for k, v in {
                    "ocr_device": req.ocr_device,
                    "embedding_device": req.embedding_device,
                    "pdf_backend": req.pdf_backend,
                }.items()
                if v is not None
            }
            if overrides:
                main_vm.update_compute_settings(overrides)
        dirs = req.directories if (req and req.directories) else None
        kind = req.run_kind if req else "initial_scan"
        try:
            return main_vm.archive_ops_vm.start_background_scan(directories=dirs, run_kind=kind)
        except WorkerLockConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "error": "worker_lock_conflict",
                    "lock_conflict": True,
                    "worker": exc.worker_state,
                },
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.post("/api/archive/pause")
    def pause_archive_operations() -> Any:
        return main_vm.archive_ops_vm.pause_operations()

    @app.post("/api/archive/resume")
    def resume_archive_operations() -> Any:
        from services.archive_watcher_service import WorkerLockConflictError

        try:
            return main_vm.archive_ops_vm.resume_operations()
        except WorkerLockConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "error": "worker_lock_conflict",
                    "lock_conflict": True,
                    "worker": exc.worker_state,
                },
            )

    @app.get("/api/archive/runs/{run_id}")
    def get_archive_run_detail(run_id: str) -> dict[str, Any]:
        run = main_vm.archive_ops_vm.get_run_detail(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Arşiv çalışması bulunamadı.")
        return run

    @app.get("/api/archive/sources")
    def list_archive_sources() -> list[dict[str, Any]]:
        return main_vm.archive_ops_vm.get_operations_overview().get("sources", [])

    @app.post("/api/archive/sources")
    def register_archive_source(req: ArchiveSourceRequest) -> dict[str, Any]:
        return main_vm.archive_ops_vm.register_source(
            req.path,
            name=req.name,
            source_id=req.source_id,
            watch_enabled=req.watch_enabled,
            read_only=req.read_only,
        )

    @app.post("/api/archive/sources/{source_id}/reconcile")
    def reconcile_archive_source(source_id: str) -> Any:
        from services.archive_watcher_service import WorkerLockConflictError

        try:
            return main_vm.archive_ops_vm.reconcile_sources(source_id=source_id)
        except WorkerLockConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "error": "worker_lock_conflict",
                    "lock_conflict": True,
                    "worker": exc.worker_state,
                },
            )

    @app.post("/api/archive/watcher/reconcile")
    def reconcile_all_archive_sources() -> Any:
        from services.archive_watcher_service import WorkerLockConflictError

        try:
            return main_vm.archive_ops_vm.reconcile_sources(source_id=None)
        except WorkerLockConflictError as exc:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": str(exc),
                    "error": "worker_lock_conflict",
                    "lock_conflict": True,
                    "worker": exc.worker_state,
                },
            )

    @app.post("/api/archive/queue/{item_id}/retry")
    def retry_archive_queue_item(item_id: int) -> dict[str, Any]:
        try:
            return main_vm.archive_ops_vm.retry_queue_item(item_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/archive/queue/retry-failed")
    def retry_failed_archive_queue_items() -> dict[str, Any]:
        return main_vm.archive_ops_vm.retry_failed_items()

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
    async def query_archive_stream(req: QueryRequest) -> StreamingResponse:
        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            kw: dict[str, Any] = {
                "question": req.question,
                "top_k": req.top_k,
                "prefer_cloud": req.prefer_cloud,
                "local_model": req.local_model,
                "think_mode": req.think_mode,
                "session_id": req.session_id,
            }
            if _accepts_kwarg(main_vm.query_vm.stream_ask, "cancel_event"):
                kw["cancel_event"] = cancel_event
            return main_vm.query_vm.stream_ask(**kw)

        return _ndjson_streaming_response(_make_iter)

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
    async def stream_general_assistant(req: AssistantRequest, request: Request) -> StreamingResponse:
        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            kw: dict[str, Any] = {
                "question": req.question,
                "prefer_cloud": req.prefer_cloud,
                "allow_web_search": req.allow_web_search,
                "allow_archive_search": req.allow_archive_search,
                "export_pdf": req.export_pdf,
                "save_to_desktop": req.save_to_desktop,
                "local_model": req.local_model,
                "think_mode": req.think_mode,
                "session_id": req.session_id,
                "archive_top_k": req.archive_top_k,
            }
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "cancel_event"):
                kw["cancel_event"] = cancel_event
            return main_vm.query_vm.stream_assistant(**kw)

        return _ndjson_streaming_response(_make_iter, request=request)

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
    def delete_chat(session_id: str) -> Any:
        import sqlite3
        from models.catalog_model import CatalogBusyError, is_sqlite_lock_error

        try:
            ok = main_vm.query_vm.delete_chat_session(session_id)
        except CatalogBusyError as exc:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": str(exc),
                    "error_code": "database_busy",
                    "retryable": True,
                    "retry_after": 2,
                },
                headers={"Retry-After": "2"},
            )
        except sqlite3.Error as exc:
            if is_sqlite_lock_error(exc):
                return JSONResponse(
                    status_code=503,
                    content={
                        "detail": "Veritabanı yazma kilidi geçici olarak meşgul; sohbet silme işlemi birkaç saniye sonra yeniden denenebilir.",
                        "error_code": "database_busy",
                        "retryable": True,
                        "retry_after": 2,
                    },
                    headers={"Retry-After": "2"},
                )
            raise HTTPException(status_code=500, detail=f"Sohbet silinirken veritabanı hatası oluştu: {exc}") from exc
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
            layout_mode=req.layout_mode,
            document_type=req.document_type,
            file_name=req.file_name,
            corporate_template=req.corporate_template,
            user_request=req.user_request,
            headerless=req.headerless,
            table_only=req.table_only,
            compact_single_page=req.compact_single_page,
            include_sources=req.include_sources,
            official_letter_date=req.official_letter_date,
            form_template_requires_date=req.form_template_requires_date,
            document_id=req.document_id,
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
    async def research_archive_stream(req: ResearchRequest) -> StreamingResponse:
        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            yield {"type": "status", "stage": "research", "message": "Planlı araştırma adımları yürütülüyor…"}
            if cancel_event.is_set():
                yield {"type": "cancelled", "message": "Araştırma isteği iptal edildi."}
                return
            res = main_vm.query_vm.research(
                query=req.query,
                max_steps=req.max_steps,
                prefer_cloud=req.prefer_cloud,
                local_model=req.local_model,
                think_mode=req.think_mode,
                session_id=req.session_id,
            )
            yield {"type": "sources", "sources": res.get("sources_cited") or []}
            yield {"type": "done", "payload": res}

        return _ndjson_streaming_response(_make_iter)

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
    def source_trace(level: int, item_id: int, source_kind: Optional[str] = None):
        try:
            return main_vm.source_vm.trace(level, item_id, source_kind=source_kind)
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
    def get_jobs_overview(doc_limit: int = 120, doc_filter: Optional[str] = None) -> dict[str, Any]:
        return main_vm.jobs_vm.get_queue_overview(doc_limit=doc_limit, doc_filter=doc_filter)

    @app.get("/api/jobs/model-status")
    def get_local_model_status() -> dict[str, Any]:
        return main_vm.engine.ollama.readiness()

    @app.get("/api/jobs/model")
    def get_jobs_model_settings() -> dict[str, Any]:
        return main_vm.jobs_vm.get_model_settings()

    @app.get("/api/jobs/model/preview")
    def preview_jobs_model_transition(model: Optional[str] = None) -> dict[str, Any]:
        return main_vm.jobs_vm.preview_model_transition(target_model=model)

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

    # ------------------------------------------------------------------------
    # Kurum Profilleri ve Resmî Belge Etkileşimli Soru Kartı Uç Noktaları
    # ------------------------------------------------------------------------

    @app.get("/api/org-profiles")
    def list_org_profiles() -> list[dict[str, Any]]:
        return main_vm.query_vm.list_org_profiles()

    @app.post("/api/org-profiles")
    def create_org_profile(req: OrgProfileCreateRequest) -> dict[str, Any]:
        return main_vm.query_vm.create_org_profile(
            legal_name=req.legal_name,
            address=req.address,
            signatory_name=req.signatory_name,
            signatory_title=req.signatory_title,
            require_tc_kimlik=req.require_tc_kimlik,
            is_default=req.is_default,
        )

    @app.put("/api/org-profiles/{profile_id}")
    def update_org_profile(profile_id: int, req: OrgProfileUpdateRequest) -> dict[str, Any]:
        updated = main_vm.query_vm.update_org_profile(
            profile_id,
            legal_name=req.legal_name,
            address=req.address,
            signatory_name=req.signatory_name,
            signatory_title=req.signatory_title,
            require_tc_kimlik=req.require_tc_kimlik,
            is_default=req.is_default,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Kurum profili bulunamadı.")
        return updated

    @app.delete("/api/org-profiles/{profile_id}")
    def delete_org_profile(profile_id: int) -> dict[str, Any]:
        ok = main_vm.query_vm.delete_org_profile(profile_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Kurum profili bulunamadı.")
        return {"deleted": True, "profile_id": profile_id}

    @app.get("/api/official-documents/{document_id}")
    def get_official_document(document_id: str) -> dict[str, Any]:
        doc = main_vm.query_vm.get_official_document(document_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Resmî belge taslağı bulunamadı.")
        return doc

    @app.post("/api/official-documents/{document_id}/questions/{question_id}/answer")
    def answer_official_document_question(
        document_id: str,
        question_id: str,
        req: OfficialDocumentAnswerRequest,
    ):
        try:
            res = main_vm.query_vm.answer_official_document_question(
                document_id=document_id,
                question_id=question_id,
                selected_option_id=req.selected_option_id,
                free_text=req.free_text,
                action=req.action,
                idempotency_key=req.idempotency_key,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if res.get("valid") is False:
            return JSONResponse(content=res, status_code=422)
        return res

    @app.get("/api/bulk-research/{task_id}")
    def get_bulk_research_status(task_id: str) -> dict[str, Any]:
        info = main_vm.query_vm.get_bulk_research_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Toplu araştırma görevi bulunamadı.")
        return info

    @app.post("/api/bulk-research/{task_id}/resume")
    async def resume_bulk_research_stream(
        task_id: str,
        req: Optional[BulkResumeRequest] = Body(default=None),
    ) -> StreamingResponse:
        info = main_vm.query_vm.get_bulk_research_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Toplu araştırma görevi bulunamadı.")
        save_desktop = bool(req.save_to_desktop) if req is not None else False

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            return main_vm.query_vm.stream_resume_bulk_research(
                task_id,
                save_to_desktop=save_desktop,
                cancel_event=cancel_event,
            )

        return _ndjson_streaming_response(_make_iter)

    @app.get("/api/person-table/{task_id}")
    def get_person_table_status(task_id: str) -> dict[str, Any]:
        info = main_vm.query_vm.get_person_table_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Kişi listesi tablo görevi bulunamadı.")
        return info

    @app.post("/api/person-table/{task_id}/resume")
    async def resume_person_table_stream(task_id: str, request: Request) -> StreamingResponse:
        info = main_vm.query_vm.get_person_table_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Kişi listesi tablo görevi bulunamadı.")

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            return main_vm.query_vm.stream_resume_person_table(
                task_id,
                cancel_event=cancel_event,
            )

        return _ndjson_streaming_response(_make_iter, request=request)

    return app


