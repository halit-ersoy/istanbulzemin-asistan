"""İstanbulzemin AI — FastAPI Web Görünümü (Faz 0 Temel API)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import inspect
import io
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import zipfile
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.datastructures import Headers, URL
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from typing import Literal
from urllib.parse import unquote, urlsplit

from services.answer_feedback_service import AnswerFeedbackService, FeedbackAlreadyReviewed
from services.improvement_service import ImprovementSettings, save as save_improvement, settings as improvement_settings, storage as improvement_storage
from services.chat_incident_service import ChatIncidentService
from services.review_archive import ManualIssue, manual
from services import development_center as center
from services.partial_followup import continuation_question, find_partial_turn, partial_actions
from services.password_vault_service import has_vault_sources
from viewmodels.main_viewmodel import MainViewModel


_APP_VERSION_BASE_SHA = "1b823d59ae1bfc08346a7a3c1e64b16243d689c7"
_APP_VERSION_BASE_NUM = 15
_APP_VERSION_LIVE_OFFSET = 13
_APP_VERSION_CACHE: dict[tuple[str, str, str, int], str] = {}


def _read_git_head_sha(repo_dir: Path) -> str:
    git_entry = repo_dir / ".git"
    if git_entry.is_file():
        try:
            raw_ptr = git_entry.read_text(encoding="utf-8", errors="ignore").strip()
            if raw_ptr.lower().startswith("gitdir:"):
                ptr_path = Path(raw_ptr.split(":", 1)[1].strip())
                git_entry = ptr_path if ptr_path.is_absolute() else (repo_dir / ptr_path).resolve()
        except Exception:
            return ""
    if not git_entry.is_dir():
        return ""
    head_file = git_entry / "HEAD"
    if not head_file.is_file():
        return ""
    try:
        head_raw = head_file.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception:
        return ""
    if not head_raw.startswith("ref:"):
        return head_raw
    ref_rel = head_raw[4:].strip()
    ref_file = git_entry / ref_rel
    if ref_file.is_file():
        try:
            return ref_file.read_text(encoding="utf-8", errors="ignore").strip()
        except Exception:
            return ""
    packed_refs = git_entry / "packed-refs"
    if packed_refs.is_file():
        try:
            for ln in packed_refs.read_text(encoding="utf-8", errors="ignore").splitlines():
                if ln.startswith("#") or ln.startswith("^") or " " not in ln:
                    continue
                sha_part, name_part = ln.split(" ", 1)
                if name_part.strip() == ref_rel:
                    return sha_part.strip()
        except Exception:
            pass
    return ""


def _find_git_exe() -> str:
    env_git = os.getenv("ISTANBULZEMIN_GIT_EXE", "").strip()
    if env_git and Path(env_git).is_file():
        return env_git
    on_path = shutil.which("git")
    if on_path:
        return on_path
    candidates = [
        Path(r"C:\Program Files\Git\cmd\git.exe"),
        Path(r"C:\Program Files (x86)\Git\cmd\git.exe"),
        Path.home() / "AppData" / "Local" / "Programs" / "Git" / "cmd" / "git.exe",
    ]
    users_dir = Path(r"C:\Users")
    if users_dir.is_dir():
        try:
            for user_sub in users_dir.iterdir():
                candidates.append(user_sub / "AppData" / "Local" / "Programs" / "Git" / "cmd" / "git.exe")
        except OSError:
            pass
    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return env_git or "git"


def _run_git_version_cmd(repo_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    git_bin = _find_git_exe()
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("LC_ALL", "C.UTF-8")
    return subprocess.run(
        [git_bin, "-C", str(repo_dir), *args],
        cwd=str(repo_dir),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=3.0,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def resolve_app_version(
    repo_dir: Optional[Path] = None,
    *,
    base_sha: str = _APP_VERSION_BASE_SHA,
    base_version: int = _APP_VERSION_BASE_NUM,
) -> str:
    """Her `-live-` güncellemesinde otomatik 1 artan uygulama sürüm numarasını döner."""
    override = os.getenv("ISTANBULZEMIN_APP_VERSION", "").strip()
    if override:
        return override

    root = (repo_dir or Path(__file__).resolve().parents[1]).resolve()
    head_sha = _read_git_head_sha(root)
    cache_key = (str(root), head_sha, base_sha, int(base_version))
    if head_sha and cache_key in _APP_VERSION_CACHE:
        return _APP_VERSION_CACHE[cache_key]

    version_num: Optional[int] = None
    try:
        if not head_sha:
            rp = _run_git_version_cmd(root, ["rev-parse", "HEAD"])
            if rp.returncode == 0:
                head_sha = (rp.stdout or "").strip()
                cache_key = (str(root), head_sha, base_sha, int(base_version))
                if head_sha and cache_key in _APP_VERSION_CACHE:
                    return _APP_VERSION_CACHE[cache_key]

        if head_sha:
            anc = _run_git_version_cmd(root, ["merge-base", "--is-ancestor", base_sha, "HEAD"])
            if anc.returncode == 0:
                cnt_proc = _run_git_version_cmd(
                    root,
                    ["rev-list", "--count", "--regexp-ignore-case", "--grep=-live-", f"{base_sha}..HEAD"],
                )
                if cnt_proc.returncode == 0 and (cnt_proc.stdout or "").strip().isdigit():
                    version_num = int(base_version) + int((cnt_proc.stdout or "").strip())

            if version_num is None:
                all_live_proc = _run_git_version_cmd(
                    root,
                    ["rev-list", "--count", "--regexp-ignore-case", "--grep=-live-", "HEAD"],
                )
                if all_live_proc.returncode == 0 and (all_live_proc.stdout or "").strip().isdigit():
                    total_live = int((all_live_proc.stdout or "").strip())
                    if total_live >= 28:
                        version_num = max(int(base_version), total_live - _APP_VERSION_LIVE_OFFSET)

            if version_num is None:
                subj_proc = _run_git_version_cmd(root, ["log", "-1", "--format=%s"])
                if subj_proc.returncode == 0:
                    m_ver = re.search(r"\bv(\d+)\b", (subj_proc.stdout or "").strip(), flags=re.IGNORECASE)
                    if m_ver:
                        version_num = int(m_ver.group(1))
    except Exception:
        version_num = None

    resolved = f"v{version_num if version_num is not None else int(base_version)}"
    if head_sha:
        _APP_VERSION_CACHE[cache_key] = resolved
    return resolved


def _build_shared_worker_bundle(server: str) -> bytes:
    root = Path(__file__).resolve().parent
    bundle = io.BytesIO()
    bundle.write(b"#!/usr/bin/env python3\n")
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(root / "static" / "shared_model_worker.py", "shared_model_worker.py")
        archive.write(root.parent / "scripts" / "shared_model_window.py", "shared_model_window.py")
        archive.writestr("__main__.py", f"from shared_model_window import main\nmain({server!r})\n")
    return bundle.getvalue()


@lru_cache(maxsize=8)
def _build_shared_windows_launcher(server: str, compiler: str) -> bytes:
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="iz_shared_window_") as folder:
        directory = Path(folder)
        package = directory / "model_share.pyw"
        app = directory / "Istanbulzemin-Model-Paylas.exe"
        package.write_bytes(_build_shared_worker_bundle(server))
        subprocess.run(
            [compiler, "/nologo", "/target:winexe", "/reference:System.Windows.Forms.dll",
             f"/resource:{package},ModelPaylas", f"/out:{app}",
             str(root.parent / "scripts" / "shared_model_launcher.cs")],
            timeout=20,
            check=True,
            capture_output=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return app.read_bytes()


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


class AnswerIssueRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    category: Literal["wrong_document", "wrong_value", "incomplete_answer"]
    note: str = Field(default="", max_length=1500)


class AnswerIssueReviewRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    decision: Literal["approved", "rejected"]
    question: Optional[str] = Field(default=None, max_length=12000)
    expected_doc_id: Optional[int] = Field(default=None, gt=0)
    expected_answer: Optional[str] = Field(default=None, max_length=6000)


class PartialContinuationRequest(BaseModel):
    message_id: int = Field(gt=0)
    action: Literal["project", "compare", "reprocess"]
    doc_id: int = Field(gt=0)


class AssistantRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(default="", max_length=12000)
    prefer_cloud: bool = Field(default_factory=lambda: os.getenv("ISTANBULZEMIN_PREFER_CLOUD", "0") == "1")
    cloud_model: Optional[str] = Field(default=None, max_length=120)
    allow_web_search: bool = True
    allow_archive_search: bool = True
    allow_mail_search: bool = True
    allow_vault_search: bool = True
    export_pdf: bool = False
    save_to_desktop: bool = False
    local_model: Optional[str] = Field(default=None, max_length=120)
    think_mode: Optional[bool] = None
    session_id: Optional[str] = Field(default=None, max_length=80)
    archive_top_k: Optional[int] = Field(default=None, ge=1, le=50)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)
    continuation: Optional[PartialContinuationRequest] = None
    cancel_previous: bool = False


class VaultEntryCreateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=160)
    category: str = Field(default="other", max_length=40)
    target_name: str = Field(default="", max_length=260)
    doc_id: Optional[int] = Field(default=None, ge=1)
    url: str = Field(default="", max_length=500)
    username: str = Field(default="", max_length=200)
    password: str = Field(min_length=1, max_length=500)
    notes: str = Field(default="", max_length=2000)
    is_shared: bool = False


class VaultEntryUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    title: Optional[str] = Field(default=None, min_length=1, max_length=160)
    category: Optional[str] = Field(default=None, max_length=40)
    target_name: Optional[str] = Field(default=None, max_length=260)
    doc_id: Optional[int] = Field(default=None, ge=0)
    url: Optional[str] = Field(default=None, max_length=500)
    username: Optional[str] = Field(default=None, max_length=200)
    password: Optional[str] = Field(default=None, max_length=500)
    notes: Optional[str] = Field(default=None, max_length=2000)
    is_shared: Optional[bool] = None


class JobsModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    model: Optional[str] = Field(default=None, max_length=120)
    think_enabled: Optional[bool] = None


class SharedModelRegistration(BaseModel):
    label: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=160)


class SharedModelPoll(BaseModel):
    model: str = Field(min_length=1, max_length=160)


class SharedModelCode(BaseModel):
    code: str = Field(min_length=12, max_length=18)


class SharedModelWithdrawal(SharedModelCode):
    disconnect: bool = False


class SharedModelEvent(BaseModel):
    type: Literal["token", "thinking", "error"]
    delta: str = Field(default="", max_length=8000)
    message: str = Field(default="", max_length=300)
    truncated: bool = False
    retryable: bool = False


class SharedModelReport(BaseModel):
    job_id: str = Field(min_length=32, max_length=32)
    events: list[SharedModelEvent] = Field(default_factory=list, max_length=48)
    finished: bool = False


class CloudModelConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    gemini_api_key: Optional[str] = Field(default=None, max_length=512)
    clear_api_key: bool = False
    gemini_model: Optional[str] = Field(default=None, max_length=120)


class CloudApiConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    provider: Optional[str] = Field(default=None, max_length=32)
    api_key: Optional[str] = Field(default=None, max_length=512)
    clear_key: bool = False
    default_model: Optional[str] = Field(default=None, max_length=120)
    qwen_workspace: Optional[str] = Field(default=None, max_length=63)


class CloudApiTestRequest(BaseModel):
    model: str = Field(min_length=1, max_length=120)


class CloudModelTestRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    gemini_api_key: Optional[str] = Field(default=None, max_length=512)
    gemini_model: Optional[str] = Field(default=None, max_length=120)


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


class LoginRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    email: str = Field(min_length=3, max_length=200)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=6, max_length=200)


class AdminCreateUserRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    email: str = Field(min_length=3, max_length=200)
    full_name: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=6, max_length=200)
    role: Literal["admin", "user"] = "user"


class AdminUpdateUserRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    full_name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    is_active: Optional[bool] = None
    new_password: Optional[str] = Field(default=None, max_length=200)
    role: Optional[Literal["admin", "user"]] = None


class MailAccountSaveRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    id: Optional[str] = Field(default=None, max_length=80)
    display_name: str = Field(default="", max_length=160)
    email_address: str = Field(min_length=3, max_length=220)
    provider_type: str = Field(default="imap_smtp", max_length=40)
    automation_mode: str = Field(default="draft_approval", max_length=30)
    enabled: bool = True
    is_shared: Optional[bool] = None
    ignore_forwarded_shared: Optional[bool] = None
    shared_forward_addresses: Optional[list[str]] = None
    poll_interval_sec: int = Field(default=120, ge=30, le=3600)
    sync_limit: int = Field(default=500, ge=20, le=5000)
    imap_host: Optional[str] = Field(default=None, max_length=200)
    imap_port: Optional[int] = Field(default=None, ge=1, le=65535)
    imap_security: Optional[str] = Field(default=None, max_length=20)
    smtp_host: Optional[str] = Field(default=None, max_length=200)
    smtp_port: Optional[int] = Field(default=None, ge=1, le=65535)
    smtp_security: Optional[str] = Field(default=None, max_length=20)
    username: Optional[str] = Field(default=None, max_length=220)
    imap_inbox_folder: Optional[str] = Field(default=None, max_length=120)
    imap_sent_folder: Optional[str] = Field(default=None, max_length=120)
    password: Optional[str] = Field(default=None, max_length=512)
    oauth_client_id: Optional[str] = Field(default=None, max_length=512)
    oauth_client_secret: Optional[str] = Field(default=None, max_length=512)
    oauth_refresh_token: Optional[str] = Field(default=None, max_length=1024)
    draft_model: Optional[str] = Field(default=None, max_length=160)


class MailSyncRequest(BaseModel):
    limit_per_folder: Optional[int] = Field(default=None, ge=10, le=5000)
    process_new: bool = True
    lookback_days: int = Field(default=14, ge=1, le=365)


class MailDraftGenerateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    draft_model: Optional[str] = Field(default=None, max_length=160)


class MailModelPreferenceRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    draft_model: str = Field(default="", max_length=160)
    account_id: Optional[str] = Field(default=None, max_length=80)
    apply_to_accounts: bool = True


class MailDraftSenderExclusionRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    sender_email: str = Field(min_length=3, max_length=254)
    enabled: bool


class MailDraftUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    recipient_email: Optional[str] = Field(default=None, max_length=220)
    cc_emails: Optional[list[str]] = None
    subject: Optional[str] = Field(default=None, max_length=400)
    body_text: Optional[str] = Field(default=None, max_length=24000)
    include_signature: Optional[bool] = None


class MailDraftApproveRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    recipient_email: Optional[str] = Field(default=None, max_length=220)
    cc_emails: Optional[list[str]] = None
    subject: Optional[str] = Field(default=None, max_length=400)
    body_text: Optional[str] = Field(default=None, max_length=24000)
    include_signature: Optional[bool] = None


class MailDraftAttachArchiveRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    doc_id: int = Field(gt=0)
    external_filename: Optional[str] = Field(default=None, max_length=180)
    reason: str = Field(default="", max_length=300)


class MailDraftGenerateFileRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    file_type: Literal["pdf", "docx", "xlsx"] = "pdf"
    title: str = Field(default="", max_length=160)
    filename: Optional[str] = Field(default=None, max_length=160)
    content_markdown: str = Field(default="", max_length=80000)
    headers: Optional[list[str]] = None
    rows: Optional[list[list[Any]]] = None
    reason: str = Field(default="", max_length=300)


class MailMessageInspectRequest(BaseModel):
    force: bool = True


class MailSearchMemoryRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=600)
    account_id: Optional[str] = Field(default=None, max_length=80)
    top_k: int = Field(default=10, ge=1, le=40)


class MailTenderScanRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    account_id: Optional[str] = Field(default=None, max_length=80)
    force: bool = True
    limit: int = Field(default=400, ge=1, le=2000)


class MailTenderUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    manual_status: Optional[Literal["", "submitted", "dismissed"]] = None
    deadline_at: Optional[str] = Field(default=None, max_length=64)
    clear_deadline: bool = False
    project_name: Optional[str] = Field(default=None, max_length=160)
    company_name: Optional[str] = Field(default=None, max_length=120)
    notes: Optional[str] = Field(default=None, max_length=2000)


class MailStyleProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    greeting_style: Optional[str] = Field(default=None, max_length=160)
    closing_style: Optional[str] = Field(default=None, max_length=160)
    signature_block: Optional[str] = Field(default=None, max_length=600)
    formality_level: Optional[str] = Field(default=None, max_length=32)
    length_preference: Optional[str] = Field(default=None, max_length=32)
    tone_notes: Optional[str] = Field(default=None, max_length=1000)
    custom_rules: Optional[str] = Field(default=None, max_length=2000)
    pinned_examples: Optional[Any] = None


class MailStyleAnalyzeRequest(BaseModel):
    use_llm: bool = True
    limit: int = Field(default=80, ge=10, le=200)


class MailStyleInstructRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    instruction: str = Field(min_length=2, max_length=2000)


class MailStyleExampleItemRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str = Field(min_length=3, max_length=2000)
    label: Optional[str] = Field(default=None, max_length=160)


class MailStyleRuleItemRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    rule: str = Field(min_length=3, max_length=600)


class GoogleOAuthAppConfigRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    client_id: str = Field(min_length=5, max_length=512)
    client_secret: Optional[str] = Field(default=None, max_length=512)


class GoogleOAuthStartRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    automation_mode: Literal["draft_approval", "auto_reply"] = "draft_approval"
    sync_limit: int = Field(default=500, ge=20, le=5000)
    poll_interval_sec: int = Field(default=120, ge=30, le=3600)
    client_id: Optional[str] = Field(default=None, max_length=512)
    client_secret: Optional[str] = Field(default=None, max_length=512)
    login_hint: str = Field(default="", max_length=220)
    draft_model: Optional[str] = Field(default=None, max_length=160)
    is_shared: bool = False


class VoiceSpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=12000)
    voice: Optional[Literal["female", "male"]] = None


class VoiceDownloadRequest(BaseModel):
    voice: Optional[Literal["female", "male"]] = None


class VoicePreferencesRequest(BaseModel):
    tts_voice: Literal["female", "male"]


class DictationStartRequest(BaseModel):
    sample_rate: int = Field(ge=8000, le=192000)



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


_SHARED_HTTP_NETWORKS = tuple(ipaddress.ip_network(cidr) for cidr in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def _is_shared_lan_ip(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_loopback or any(addr in network for network in _SHARED_HTTP_NETWORKS)


def _shared_worker_download_origin(request: Request) -> str:
    host = (request.url.hostname or "").lower()
    if host in {"127.0.0.1", "::1", "localhost"}:
        return os.getenv("ISTANBULZEMIN_SHARED_MODEL_SERVER_URL", "").strip().rstrip("/")
    return f"{request.url.scheme}://{request.url.netloc}"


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
                b"img-src 'self' data:; media-src 'self' blob:; worker-src 'self'; frame-ancestors 'none'"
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
    from services.task_registry_service import TaskRegistryService

    cancel_event = threading.Event()

    async def _async_ndjson():
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Optional[str]] = asyncio.Queue()

        def _worker() -> None:
            gen = None
            latest_task_id: Optional[str] = None
            latest_message_id: Optional[int] = None
            try:
                gen = make_iter(cancel_event)
                for event in gen:
                    if isinstance(event, dict):
                        if event.get("task_id"):
                            latest_task_id = str(event["task_id"])
                        if event.get("message_id") is not None:
                            latest_message_id = event["message_id"]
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
                    err_msg = (
                        "Veritabanı şu anda meşgul. Biraz sonra yeniden deneyin."
                        if busy
                        else getattr(exc, "_iz_user_message", None) or str(exc) or "Akış sırasında beklenmeyen bir hata oluştu."
                    )
                    err_payload: dict[str, Any] = {
                        "type": "error",
                        "error_code": "database_busy" if busy else type(exc).__name__,
                        "message": err_msg,
                    }
                    eff_task_id = getattr(exc, "_iz_task_id", None) or latest_task_id
                    eff_message_id = getattr(exc, "_iz_message_id", None)
                    if eff_message_id is None:
                        eff_message_id = latest_message_id
                    if eff_task_id:
                        err_payload["task_id"] = eff_task_id
                    if eff_message_id is not None:
                        err_payload["message_id"] = eff_message_id
                    err_line = json.dumps(err_payload, ensure_ascii=False) + "\n"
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
        stream_finished_cleanly = False
        try:
            while True:
                if request is not None:
                    try:
                        if await request.is_disconnected():
                            TaskRegistryService.mark_cancel_reason(cancel_event, "client_disconnected")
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
                    stream_finished_cleanly = True
                    break
                yield item
        finally:
            if not stream_finished_cleanly:
                TaskRegistryService.mark_cancel_reason(cancel_event, "client_disconnected")
            cancel_event.set()

    return StreamingResponse(
        _async_ndjson(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


_SESSION_COOKIE_NAME = "iz_session"
_ANON_COOKIE_NAME = "iz_anon"
_SESSION_COOKIE_MAX_AGE = 30 * 24 * 3600
_ANON_COOKIE_MAX_AGE = 365 * 24 * 3600


def _resolve_enforce_auth(explicit: Optional[bool]) -> bool:
    if explicit is not None:
        return bool(explicit)
    env_flag = os.getenv("ISTANBULZEMIN_AUTH_ENFORCED", "").strip().lower()
    if env_flag in {"1", "true", "yes", "on"}:
        return True
    if env_flag in {"0", "false", "no", "off"}:
        return False
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("ISTANBULZEMIN_TEST_AUTH_COMPAT") == "1":
        return False
    return True


def create_app(main_vm: MainViewModel, *, enforce_auth: Optional[bool] = None) -> FastAPI:
    auth_enforced = _resolve_enforce_auth(enforce_auth)
    auth_service = getattr(main_vm, "auth_service", None)
    if auth_service is None:
        cat = getattr(getattr(main_vm, "engine", None), "catalog", None)
        if cat is not None:
            from services.auth_service import AuthService

            auth_service = AuthService(cat)
            try:
                auth_service.ensure_initial_admin()
            except Exception:
                pass
            main_vm.auth_service = auth_service

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        if not os.getenv("PYTEST_CURRENT_TEST") and not getattr(main_vm, "_closed", False):
            try:
                _get_mail_vm().start_worker()
            except Exception:
                pass
        try:
            yield
        finally:
            mvm = getattr(main_vm, "mail_vm", None)
            if mvm is not None:
                try:
                    mvm.stop_worker()
                except Exception:
                    pass

    app = FastAPI(
        title="İstanbulzemin AI — Kurumsal Araştırma Asistanı ve Yönetim Paneli",
        version="0.9.0-faz9",
        lifespan=_lifespan,
    )
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.add_middleware(_LocalAccessSecurityMiddleware)
    from services.local_model_sharing import LocalModelSharing, available_models, sharing_server
    from services.shared_model_service import MODEL_PREFIX

    local_model_sharing = LocalModelSharing()
    main_vm.local_model_sharing = local_model_sharing

    def _cookie_secure(request: Request) -> bool:
        try:
            return (request.url.scheme or "").lower() == "https"
        except Exception:
            return False

    def _set_cookie(response: Response, request: Request, name: str, value: str, max_age: int) -> None:
        response.set_cookie(
            key=name,
            value=value,
            max_age=max_age,
            httponly=True,
            samesite="lax",
            path="/",
            secure=_cookie_secure(request),
        )

    def _attach_anon_cookie(response: Response, request: Request, new_anon_token: Optional[str]) -> Response:
        if new_anon_token:
            _set_cookie(response, request, _ANON_COOKIE_NAME, new_anon_token, _ANON_COOKIE_MAX_AGE)
        return response

    def _resolve_auth_context(request: Request) -> tuple[Optional[dict[str, Any]], Optional[str], Optional[str]]:
        if not auth_enforced:
            return None, None, None
        raw_session = (request.cookies.get(_SESSION_COOKIE_NAME) or "").strip()
        user: Optional[dict[str, Any]] = None
        if raw_session and auth_service is not None:
            try:
                user = auth_service.resolve_session_user(raw_session)
            except Exception:
                user = None
        if user is not None:
            return user, None, None
        raw_anon = (request.cookies.get(_ANON_COOKIE_NAME) or "").strip()
        from services.auth_service import AuthService

        if len(raw_anon) >= 16:
            return None, AuthService.hash_token(raw_anon), None
        fresh_anon = secrets.token_urlsafe(24)
        return None, AuthService.hash_token(fresh_anon), fresh_anon

    def _build_permissions(user: Optional[dict[str, Any]]) -> dict[str, bool]:
        if not auth_enforced:
            return {
                "can_chat": True,
                "can_access_archive": True,
                "can_manage_users": True,
                "can_view_all_chats": True,
            }
        if user is not None:
            is_admin = user.get("role") == "admin"
            return {
                "can_chat": True,
                "can_access_archive": True,
                "can_manage_users": is_admin,
                "can_view_all_chats": is_admin,
            }
        return {
            "can_chat": True,
            "can_access_archive": False,
            "can_manage_users": False,
            "can_view_all_chats": False,
        }

    def _require_user(request: Request) -> Optional[dict[str, Any]]:
        if not auth_enforced:
            return None
        user, _, _ = _resolve_auth_context(request)
        if user is None:
            raise HTTPException(
                status_code=401,
                detail="Belge ve arşiv özelliklerine erişmek için giriş yapmanız gerekiyor.",
            )
        return user

    def _require_admin(request: Request) -> Optional[dict[str, Any]]:
        if not auth_enforced:
            return {"id": None, "role": "admin", "email": "admin@istanbulzemin.com", "full_name": "Sistem Yöneticisi"}
        user = _require_user(request)
        if user is None or user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="Bu işlem için yönetici yetkisi gerekiyor.")
        return user

    def _chat_scope(request: Request) -> tuple[dict[str, Any], Optional[str]]:
        if not auth_enforced:
            return {
                "owner_user_id": None,
                "anon_token_hash": None,
                "is_admin": True,
                "enforce_scope": False,
            }, None
        user, anon_hash, new_anon = _resolve_auth_context(request)
        if user is not None:
            return {
                "owner_user_id": str(user["id"]),
                "anon_token_hash": None,
                "is_admin": user.get("role") == "admin",
                "enforce_scope": True,
            }, None
        return {
            "owner_user_id": None,
            "anon_token_hash": anon_hash,
            "is_admin": False,
            "enforce_scope": True,
        }, new_anon

    def _query_kw_with_scope(fn: Any, base_kw: dict[str, Any], scope: dict[str, Any]) -> dict[str, Any]:
        kw = dict(base_kw)
        if _accepts_kwarg(fn, "owner_user_id"):
            kw["owner_user_id"] = scope["owner_user_id"]
        if _accepts_kwarg(fn, "anon_token_hash"):
            kw["anon_token_hash"] = scope["anon_token_hash"]
        if _accepts_kwarg(fn, "enforce_scope"):
            kw["enforce_scope"] = scope["enforce_scope"]
        if _accepts_kwarg(fn, "is_admin"):
            kw["is_admin"] = bool(scope.get("is_admin"))
        return kw

    from models.ollama_model import LocalModelUnavailable

    @app.exception_handler(LocalModelUnavailable)
    async def shared_model_unavailable(request: Request, exc: LocalModelUnavailable) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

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

    _index_cache: dict[str, Any] = {"sig": None, "html": ""}

    @app.get("/", response_class=HTMLResponse)
    def index_dashboard() -> HTMLResponse:
        import hashlib

        template_path = Path(__file__).parent / "templates" / "index.html"
        static_dir = Path(__file__).parent / "static"
        if template_path.exists():
            asset_names = ("dashboard.css", "dashboard.js", "install.js", "development.js", "development.css")
            sig_parts: list[tuple[str, int, int]] = []
            for p in (template_path, *(static_dir / name for name in asset_names)):
                if p.exists():
                    st = p.stat()
                    sig_parts.append((p.name, int(st.st_mtime_ns), int(st.st_size)))
                else:
                    sig_parts.append((p.name, -1, -1))
            app_version = resolve_app_version()
            sig = (tuple(sig_parts), app_version)
            if _index_cache.get("sig") != sig:
                rendered_html = template_path.read_text(encoding="utf-8")
                for asset_name in asset_names:
                    asset_path = static_dir / asset_name
                    if asset_path.exists():
                        digest = hashlib.sha256(asset_path.read_bytes()).hexdigest()[:12]
                        rendered_html = rendered_html.replace(f"/static/{asset_name}", f"/static/{asset_name}?v={digest}")
                rendered_html = rendered_html.replace("__APP_VERSION__", html.escape(app_version))
                _index_cache["sig"] = sig
                _index_cache["html"] = rendered_html
            return HTMLResponse(
                content=_index_cache["html"],
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return HTMLResponse(content="<h1>İstanbulzemin AI — Sistem Yönetim Merkezi</h1>")

    # ------------------------------------------------------------------------
    # Kimlik Doğrulama, Profil ve Yönetici Paneli Uç Noktaları
    # ------------------------------------------------------------------------

    @app.get("/api/auth/me")
    def get_auth_me(request: Request) -> JSONResponse:
        user, _, new_anon = _resolve_auth_context(request)
        payload = {
            "auth_enforced": auth_enforced,
            "authenticated": bool(user) if auth_enforced else True,
            "user": user,
            "permissions": _build_permissions(user),
        }
        resp = JSONResponse(payload)
        return _attach_anon_cookie(resp, request, new_anon)

    @app.post("/api/auth/login")
    def auth_login(req: LoginRequest, request: Request) -> JSONResponse:
        if auth_service is None:
            raise HTTPException(status_code=503, detail="Kimlik doğrulama servisi kullanılamıyor.")
        client_ip = request.client.host if request.client else ""
        user_agent = request.headers.get("user-agent") or ""
        try:
            res = auth_service.login(
                req.email,
                req.password,
                user_agent=user_agent,
                ip_address=client_ip,
            )
        except ValueError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        user = res["user"]
        resp = JSONResponse(
            {
                "auth_enforced": auth_enforced,
                "authenticated": True,
                "user": user,
                "permissions": _build_permissions(user),
            }
        )
        _set_cookie(resp, request, _SESSION_COOKIE_NAME, res["token"], _SESSION_COOKIE_MAX_AGE)
        return resp

    @app.post("/api/auth/logout")
    def auth_logout(request: Request) -> JSONResponse:
        raw_session = (request.cookies.get(_SESSION_COOKIE_NAME) or "").strip()
        if auth_service is not None and raw_session:
            try:
                auth_service.logout(raw_session)
            except Exception:
                pass
        resp = JSONResponse(
            {
                "auth_enforced": auth_enforced,
                "authenticated": False if auth_enforced else True,
                "user": None,
                "permissions": _build_permissions(None),
            }
        )
        resp.delete_cookie(key=_SESSION_COOKIE_NAME, path="/")
        raw_anon = (request.cookies.get(_ANON_COOKIE_NAME) or "").strip()
        if len(raw_anon) < 16:
            _set_cookie(resp, request, _ANON_COOKIE_NAME, secrets.token_urlsafe(24), _ANON_COOKIE_MAX_AGE)
        return resp

    @app.post("/api/auth/change-password")
    def auth_change_password(req: ChangePasswordRequest, request: Request) -> dict[str, Any]:
        if auth_service is None:
            raise HTTPException(status_code=503, detail="Kimlik doğrulama servisi kullanılamıyor.")
        user = _require_user(request)
        if user is None:
            raise HTTPException(status_code=400, detail="Test uyumluluk modunda aktif kullanıcı oturumu bulunmuyor.")
        try:
            updated = auth_service.change_password(
                user["id"],
                req.current_password,
                req.new_password,
                keep_token=request.cookies.get(_SESSION_COOKIE_NAME),
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"updated": True, "user": updated}

    @app.get("/api/admin/users")
    def admin_list_users(request: Request) -> list[dict[str, Any]]:
        _require_admin(request)
        if auth_service is None:
            return []
        return auth_service.list_users()

    @app.post("/api/admin/users")
    def admin_create_user(req: AdminCreateUserRequest, request: Request) -> dict[str, Any]:
        _require_admin(request)
        if auth_service is None:
            raise HTTPException(status_code=503, detail="Kimlik doğrulama servisi kullanılamıyor.")
        try:
            return auth_service.create_user(req.email, req.full_name, req.password, role=req.role)
        except FileExistsError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.patch("/api/admin/users/{user_id}")
    def admin_update_user(user_id: str, req: AdminUpdateUserRequest, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        if auth_service is None:
            raise HTTPException(status_code=503, detail="Kimlik doğrulama servisi kullanılamıyor.")
        try:
            return auth_service.update_user(
                user_id,
                full_name=req.full_name,
                is_active=req.is_active,
                new_password=req.new_password,
                role=req.role,
                actor_user_id=actor["id"] if actor else None,
            )
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/admin/users/{user_id}")
    def admin_delete_user(user_id: str, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        if auth_service is None:
            raise HTTPException(status_code=503, detail="Kimlik doğrulama servisi kullanılamıyor.")
        try:
            ok = auth_service.delete_user(user_id, actor_user_id=actor["id"] if actor else None)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=404, detail="Kullanıcı bulunamadı.")
        return {"deleted": True, "user_id": user_id}

    @app.get("/api/admin/chats")
    def admin_list_all_chats(
        request: Request,
        user_id: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        _require_admin(request)
        return main_vm.query_vm.list_chat_sessions(
            limit=limit,
            include_all=True,
            filter_user_id=user_id,
            query=q,
            enforce_scope=False,
        )

    @app.get("/api/admin/chats/{session_id}")
    def admin_get_chat_detail(session_id: str, request: Request) -> dict[str, Any]:
        actor = _require_admin(request)
        session = main_vm.query_vm.get_chat_session(
            session_id,
            owner_user_id=actor["id"] if actor else None,
            is_admin=True,
            enforce_scope=auth_enforced,
        )
        if session is None:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return session

    @app.get("/api/status")
    def get_status(request: Request) -> dict[str, Any]:
        app_version = resolve_app_version()
        if not auth_enforced:
            status = dict(main_vm.get_system_status())
            status["app_version"] = app_version
            return status
        user, _, _ = _resolve_auth_context(request)
        if user is not None:
            status = dict(main_vm.get_system_status())
            status["app_version"] = app_version
            return status
        status = main_vm.get_system_status(include_archive_details=False)
        sanitized = dict(status)
        sanitized["app_version"] = app_version
        sanitized["db_path"] = ""
        sanitized["qdrant_path"] = ""
        sanitized["collection_name"] = ""
        sanitized["allowed_roots"] = []
        sanitized["vector_backend"] = "Kısıtlı (Giriş gerekli)"
        sanitized["vector_store"] = {"enabled": False}
        sanitized["vector_verification"] = {}
        sanitized["vectors_ready"] = False
        sanitized["vector_status_code"] = "restricted"
        sanitized["vector_status_label"] = "Giriş gerekli"
        sanitized["catalog"] = {
            "total_documents": 0,
            "indexed_documents": 0,
            "failed_documents": 0,
            "pending_documents": 0,
            "active_chunks": 0,
        }
        if isinstance(sanitized.get("cloud_provider"), dict):
            cp = dict(sanitized["cloud_provider"])
            cp.pop("cli_path", None)
            sanitized["cloud_provider"] = cp
        return sanitized

    @app.post("/api/system/graceful-stop")
    def request_graceful_shutdown(request: Request) -> dict[str, Any]:
        _require_admin(request)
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
        mail_vm = getattr(main_vm, "mail_vm", None)
        if mail_vm is not None:
            try:
                mail_vm.stop_worker()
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

    @app.get("/api/workspace/models")
    def get_workspace_models(request: Request) -> JSONResponse:
        payload = main_vm.get_workspace_models()
        if not auth_enforced or _resolve_auth_context(request)[0] is not None:
            if _can_use_shared_transport(request):
                payload["shared_models"] = main_vm.engine.shared_models.list_models()
            catalog = getattr(main_vm.engine.provider, "api_model_settings", None)
            if callable(catalog):
                api_settings = catalog()
                payload["api_models"] = api_settings["models"]
                payload["default_api_model"] = api_settings["default_model"]
            prefs = main_vm.compute_service.preferences.to_dict()
            payload["scan_preferences"] = {
                key: prefs[key] for key in ("ocr_device", "embedding_device", "pdf_backend") if key in prefs
            }
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    def _can_use_shared_transport(request: Request) -> bool:
        if not auth_enforced:
            return False
        if request.url.scheme == "https":
            return True
        return (
            request.url.scheme == "http" and request.client is not None
            and _is_shared_lan_ip(request.client.host)
        )

    def _require_shared_transport(request: Request) -> None:
        if not _can_use_shared_transport(request):
            raise HTTPException(status_code=403, detail="Model paylaşımı için oturum korumalı HTTPS veya yerel ağdan HTTP bağlantısı gerekiyor.")

    def _validate_requested_model(request: Request, model: Optional[str]) -> None:
        if not model:
            return
        if not model.startswith(MODEL_PREFIX):
            raise HTTPException(status_code=422, detail="Sohbet için bulut veya paylaşılan bir model seçin.")
        _require_user(request)
        _require_shared_transport(request)

    @app.get("/api/models/shared")
    def get_shared_models(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.engine.shared_models.list_models()

    @app.post("/api/models/shared", status_code=201)
    def register_shared_model(req: SharedModelRegistration, request: Request) -> JSONResponse:
        _require_admin(request)
        _require_shared_transport(request)
        try:
            data = main_vm.engine.shared_models.register(req.label, req.model)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse(data, status_code=201, headers={"Cache-Control": "no-store"})

    @app.delete("/api/models/shared/{share_id}")
    def revoke_shared_model(share_id: str, request: Request) -> dict[str, bool]:
        _require_admin(request)
        _require_shared_transport(request)
        main_vm.engine.shared_models.revoke(share_id)
        return {"revoked": True}

    def _shared_worker_token(request: Request) -> str:
        _require_shared_transport(request)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not 24 <= len(token) <= 100:
            raise HTTPException(status_code=401, detail="Paylaşım anahtarı gerekiyor.")
        return token

    @app.get("/api/models/shared/windows")
    def download_shared_model_window(request: Request) -> Response:
        _require_user(request)
        _require_shared_transport(request)
        server = _shared_worker_download_origin(request)
        return Response(
            content=_build_shared_worker_bundle(server), media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="Istanbulzemin-Model-Paylas.pyw"',
                     "Cache-Control": "no-store"},
        )

    @app.get("/api/models/shared/windows-launcher")
    def download_shared_model_launcher(request: Request) -> Response:
        _require_admin(request)
        _require_shared_transport(request)
        windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        compilers = (windows / "Microsoft.NET" / arch / "v4.0.30319" / "csc.exe"
                     for arch in ("Framework64", "Framework"))
        compiler = next((path for path in compilers if path.is_file()), None)
        if compiler is None:
            raise HTTPException(status_code=503, detail="Windows başlatıcısı bu sunucuda hazırlanamadı.")
        try:
            content = _build_shared_windows_launcher(_shared_worker_download_origin(request), str(compiler))
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=503, detail="Windows başlatıcısı hazırlanamadı.") from exc
        return Response(
            content=content, media_type="application/octet-stream",
            headers={"Content-Disposition": 'attachment; filename="Istanbulzemin-Model-Paylas.exe"',
                     "Cache-Control": "no-store"},
        )

    @app.post("/api/models/shared/offers", status_code=201)
    def create_shared_model_offer(req: SharedModelRegistration, request: Request) -> JSONResponse:
        _require_shared_transport(request)
        peer = request.client.host if request.client else ""
        try:
            data = main_vm.engine.shared_models.offer(req.label, req.model, peer)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except OverflowError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        return JSONResponse(data, status_code=201, headers={"Cache-Control": "no-store"})

    @app.post("/api/models/shared/offers/status")
    def shared_model_offer_status(req: SharedModelCode, request: Request) -> JSONResponse:
        try:
            data = main_vm.engine.shared_models.offer_status(req.code, _shared_worker_token(request))
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @app.post("/api/models/shared/offers/withdraw")
    def withdraw_shared_model_offer(req: SharedModelWithdrawal, request: Request) -> dict[str, bool]:
        try:
            main_vm.engine.shared_models.withdraw_offer(req.code, _shared_worker_token(request), disconnect=req.disconnect)
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"ok": True}

    @app.post("/api/models/shared/{share_id}/disconnect")
    def disconnect_shared_model(share_id: str, request: Request) -> dict[str, bool]:
        try:
            main_vm.engine.shared_models.disconnect(share_id, _shared_worker_token(request))
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"ok": True}

    @app.post("/api/models/shared/claim")
    def claim_shared_model(req: SharedModelCode, request: Request) -> dict[str, str]:
        _require_admin(request)
        _require_shared_transport(request)
        try:
            return main_vm.engine.shared_models.claim_offer(req.code)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/models/shared/{share_id}/poll")
    def poll_shared_model(share_id: str, req: SharedModelPoll, request: Request) -> JSONResponse:
        try:
            job = main_vm.engine.shared_models.poll(share_id, _shared_worker_token(request), req.model)
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return JSONResponse({"job": job}, headers={"Cache-Control": "no-store"})

    @app.post("/api/models/shared/{share_id}/report")
    def report_shared_model(share_id: str, req: SharedModelReport, request: Request) -> dict[str, bool]:
        try:
            accepted = main_vm.engine.shared_models.publish(
                share_id, _shared_worker_token(request), req.job_id,
                [event.model_dump() for event in req.events], req.finished,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        return {"accepted": accepted}

    def _require_workstation(request: Request) -> None:
        loopback = {"127.0.0.1", "localhost", "::1"}
        if request.url.hostname not in loopback or request.client is None or request.client.host not in loopback:
            raise HTTPException(status_code=403, detail="Paylaşımı modelin kurulu olduğu bilgisayarda, yerel Asistan ekranından başlatın.")
        _require_admin(request)

    @app.get("/api/models/local/share")
    def get_local_model_share(request: Request, include_models: bool = False) -> JSONResponse:
        _require_workstation(request)
        payload = local_model_sharing.status()
        if include_models:
            try:
                payload["server"] = sharing_server()
                payload["models"] = available_models()
            except OSError:
                payload["models"] = []
                payload["model_error"] = "Ollama’ya ulaşılamadı. Ollama’yı açıp listeyi yenileyin."
            except ValueError as exc:
                payload["models"] = []
                payload["model_error"] = str(exc)
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    @app.post("/api/models/local/share", status_code=202)
    def start_local_model_share(req: SharedModelPoll, request: Request) -> dict[str, Any]:
        _require_workstation(request)
        try:
            return local_model_sharing.start(req.model)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.delete("/api/models/local/share")
    def stop_local_model_share(request: Request) -> dict[str, Any]:
        _require_workstation(request)
        return local_model_sharing.stop()

    @app.get("/api/models/cloud")
    def get_cloud_models(request: Request) -> dict[str, Any]:
        if not auth_enforced:
            return main_vm.get_cloud_model_settings()
        user, _, _ = _resolve_auth_context(request)
        if user is not None:
            return main_vm.get_cloud_model_settings()
        data = dict(main_vm.get_cloud_model_settings() or {})
        for secret_key in ("gemini_api_key", "gemini_api_key_masked", "agy_cli_path", "agy_cli_command"):
            if secret_key in data:
                data[secret_key] = ""
        return data

    @app.get("/api/models/cloud/providers")
    def get_cloud_api_providers(request: Request) -> JSONResponse:
        _require_user(request)
        return JSONResponse(main_vm.engine.provider.api_model_settings(), headers={"Cache-Control": "no-store"})

    @app.put("/api/models/cloud/providers")
    def configure_cloud_api_providers(req: CloudApiConfigRequest, request: Request) -> dict[str, Any]:
        _require_admin(request)
        return main_vm.engine.provider.configure_api_models(**req.model_dump())

    @app.post("/api/models/cloud/providers/test")
    def test_external_cloud_api(req: CloudApiTestRequest, request: Request) -> dict[str, Any]:
        _require_admin(request)
        return main_vm.engine.provider.test_external_api(req.model)

    @app.post("/api/models/cloud")
    def configure_cloud_models(req: CloudModelConfigRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        try:
            return main_vm.update_cloud_model_settings(
                gemini_api_key=req.gemini_api_key,
                clear_api_key=req.clear_api_key,
                gemini_model=req.gemini_model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/models/cloud/test")
    def test_cloud_connection(
        request: Request,
        req: Optional[CloudModelTestRequest] = Body(default=None),
    ) -> dict[str, Any]:
        _require_user(request)
        try:
            if req is None:
                return main_vm.test_cloud_connection()
            return main_vm.test_cloud_connection(
                gemini_api_key=req.gemini_api_key,
                gemini_model=req.gemini_model,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/voice/status")
    def get_voice_status() -> dict[str, Any]:
        return main_vm.get_voice_status()

    @app.put("/api/voice/preferences")
    def update_voice_preferences(req: VoicePreferencesRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        from services.voice_service import VoiceError
        try:
            return main_vm.set_voice_tts_gender(req.tts_voice)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/voice/tts/download", status_code=202)
    def download_voice_tts_model(
        request: Request,
        req: Optional[VoiceDownloadRequest] = Body(default=None),
    ) -> dict[str, Any]:
        _require_user(request)
        try:
            voice = req.voice if req is not None else None
            return main_vm.prepare_voice_tts(voice=voice)
        except Exception as exc:
            from services.voice_service import VoiceError
            if isinstance(exc, VoiceError):
                raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
            raise HTTPException(status_code=500, detail=str(exc) or "Sesli okuma modeli indirilemedi.") from exc

    @app.delete("/api/voice/tts/model")
    def delete_voice_tts_model(request: Request) -> dict[str, Any]:
        _require_user(request)
        from services.voice_service import VoiceError
        try:
            return main_vm.delete_voice_tts()
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/voice/stt/download", status_code=202)
    def download_voice_stt_model(request: Request) -> dict[str, Any]:
        _require_user(request)
        from services.voice_service import VoiceError
        try:
            return main_vm.prepare_voice_stt()
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc) or "Dikte modeli indirilemedi.") from exc

    @app.delete("/api/voice/stt/model")
    def delete_voice_stt_model(request: Request) -> dict[str, Any]:
        _require_user(request)
        from services.voice_service import VoiceError
        try:
            return main_vm.delete_voice_stt()
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/voice/tts/stream")
    async def stream_voice_tts(req: VoiceSpeakRequest, request: Request) -> StreamingResponse:
        from services.voice_service import VoiceError

        sample_rate = main_vm.get_voice_tts_sample_rate(req.voice)
        try:
            chunks_iter = main_vm.stream_voice_tts(req.text, voice=req.voice)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        stop_ev = threading.Event()

        def _worker() -> None:
            try:
                for chunk in chunks_iter:
                    if stop_ev.is_set():
                        break
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, ("chunk", chunk))
                    except RuntimeError:
                        break
                if not stop_ev.is_set():
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, ("eof", None))
                    except RuntimeError:
                        pass
            except Exception as exc:
                if not stop_ev.is_set():
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, ("error", exc))
                    except RuntimeError:
                        pass
            finally:
                close_fn = getattr(chunks_iter, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass

        worker = threading.Thread(target=_worker, name="iz-voice-tts-stream", daemon=True)
        worker.start()

        kind, first_payload = await queue.get()
        if kind == "error":
            stop_ev.set()
            if isinstance(first_payload, VoiceError):
                raise HTTPException(status_code=first_payload.status_code, detail=str(first_payload)) from first_payload
            raise HTTPException(status_code=500, detail="Ses üretilemedi.") from first_payload
        if kind == "eof" or not first_payload:
            stop_ev.set()
            raise HTTPException(status_code=422, detail="Metin seslendirilemedi.")

        async def _audio_body():
            try:
                yield first_payload
                while True:
                    try:
                        if await request.is_disconnected():
                            stop_ev.set()
                            break
                    except Exception:
                        pass
                    item_kind, item_payload = await queue.get()
                    if item_kind == "chunk":
                        yield item_payload
                    elif item_kind == "eof":
                        break
                    elif item_kind == "error":
                        break
            finally:
                stop_ev.set()

        return StreamingResponse(
            _audio_body(),
            media_type="application/octet-stream",
            headers={
                "X-Audio-Sample-Rate": str(sample_rate),
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @app.post("/api/voice/tts/speak")
    def speak_voice_tts_wav(req: VoiceSpeakRequest) -> Response:
        from services.voice_service import VoiceError
        try:
            body = main_vm.speak_voice_tts_wav(req.text, voice=req.voice)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Ses üretilemedi.") from exc
        return Response(
            content=body,
            media_type="audio/wav",
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    @app.post("/api/voice/dictation/start", status_code=201)
    def start_voice_dictation(req: DictationStartRequest) -> dict[str, str]:
        from services.voice_service import VoiceError
        try:
            return main_vm.start_voice_dictation(req.sample_rate)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc

    @app.post("/api/voice/dictation/audio")
    async def transcribe_voice_dictation_audio(request: Request) -> dict[str, str]:
        from services.voice_service import VoiceError
        session_key = request.headers.get("X-Dictation-Session")
        pcm = await request.body()
        if len(pcm) > 262_144 or len(pcm) < 2 or len(pcm) % 2:
            raise HTTPException(status_code=400, detail="Geçersiz mikrofon ses verisi.")
        try:
            return main_vm.transcribe_voice_dictation(session_key, pcm)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Dikte işlemi tamamlanamadı.") from exc

    @app.post("/api/voice/dictation/stop")
    async def stop_voice_dictation(request: Request) -> dict[str, str]:
        from services.voice_service import VoiceError
        session_key = request.headers.get("X-Dictation-Session")
        try:
            return main_vm.transcribe_voice_dictation(session_key, None)
        except VoiceError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="Dikte oturumu kapatılamadı.") from exc

    def _assert_chat_and_attachments_access(
        scope: dict[str, Any],
        session_id: Optional[str],
        attachment_ids: Optional[list[str]] = None,
    ) -> None:
        if not scope.get("enforce_scope"):
            return
        cat = getattr(getattr(main_vm, "engine", None), "catalog", None)
        if cat is None:
            return
        is_adm = bool(scope.get("is_admin"))
        clean_sid = (session_id or "").strip()
        if clean_sid and hasattr(cat, "check_chat_session_access"):
            chk_kw: dict[str, Any] = {
                "owner_user_id": scope["owner_user_id"],
                "anon_token_hash": scope["anon_token_hash"],
                "enforce_scope": True,
            }
            if _accepts_kwarg(cat.check_chat_session_access, "is_admin"):
                chk_kw["is_admin"] = is_adm
            status = cat.check_chat_session_access(clean_sid, **chk_kw)
            if status == "forbidden":
                raise HTTPException(status_code=403, detail="Bu sohbet oturumuna erişim yetkiniz yok.")
        if attachment_ids and hasattr(cat, "get_chat_attachments_by_ids"):
            try:
                att_kw: dict[str, Any] = {
                    "owner_user_id": scope["owner_user_id"],
                    "anon_token_hash": scope["anon_token_hash"],
                    "enforce_scope": True,
                }
                if _accepts_kwarg(cat.get_chat_attachments_by_ids, "is_admin"):
                    att_kw["is_admin"] = is_adm
                cat.get_chat_attachments_by_ids(attachment_ids, **att_kw)
            except PermissionError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc

    @app.get("/api/system/hardware")
    def get_system_hardware(request: Request, refresh: bool = False) -> dict[str, Any]:
        _require_user(request)
        return main_vm.get_hardware_and_compute(refresh=refresh)

    @app.post("/api/system/hardware/scan")
    def scan_system_hardware(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.get_hardware_and_compute(refresh=True)

    @app.get("/api/system/compute")
    def get_system_compute(request: Request, refresh: bool = False) -> dict[str, Any]:
        _require_user(request)
        return main_vm.get_hardware_and_compute(refresh=refresh)

    @app.put("/api/system/compute")
    def update_system_compute(req: ComputeUpdateRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        updates = req.model_dump(exclude_none=True)
        try:
            return main_vm.update_compute_settings(updates)
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/scan")
    def scan_archive(req: ScanRequest, request: Request) -> Any:
        if main_vm.archive_ops_vm.watcher.indexing_schedule:
            return start_background_archive_scan(request, ArchiveScanStartRequest(**req.model_dump()))
        _require_user(request)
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
    def get_archive_operations(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.archive_ops_vm.get_operations_overview()

    @app.get("/api/live/progress/stream")
    @app.get("/api/archive/operations/stream")
    def stream_live_progress(
        request: Request,
        max_events: Optional[int] = None,
        doc_limit: int = 120,
        doc_filter: Optional[str] = None,
        scope: Literal["full", "summary", "documents", "archive", "jobs"] = "full",
    ) -> StreamingResponse:
        _require_user(request)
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
                    detailed_archive = scope in {"full", "archive"}
                    detailed_jobs = scope in {"full", "jobs"}
                    archive_ops = (
                        main_vm.archive_ops_vm.get_operations_overview() if detailed_archive
                        else main_vm.archive_ops_vm.get_progress_summary()
                    )
                    jobs = main_vm.jobs_vm.get_queue_overview(
                        doc_limit=doc_limit,
                        doc_filter=doc_filter,
                        summary_only=not detailed_jobs,
                        include_models=scope == "full",
                    )
                    if scope == "full":
                        catalog = main_vm.engine.catalog.get_catalog_stats()
                    elif scope == "documents":
                        catalog = main_vm.archive_ops_vm.get_document_progress_counts()
                    else:
                        catalog = {}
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
                has_queued = bool(archive_ops.get("has_queued")) or any(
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
                focus_run = archive_ops.get("focus_run") or active_run or paused_run or {}
                live_job = (jobs.get("live_status") or {}).get("current_job") or {}
                seq_now = int(getattr(watcher, "_progress_seq", 0) or 0) if watcher is not None else 0
                sig = json.dumps(
                    {
                        "seq": seq_now,
                        "worker": [
                            worker_state.get("status"),
                            bool(worker_state.get("is_paused")),
                            bool(worker_state.get("pause_requested")),
                            has_queued,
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
                        "scope": scope,
                        "generated_at": datetime.now(timezone.utc).isoformat(),
                        "active": any_active,
                        "archive_ops": archive_ops,
                        "jobs": jobs,
                        "catalog": catalog,
                    }
                    emitted += 1
                    if max_events is not None and emitted >= max_events:
                        break

                wait_sec = (0.6 if any_active else 3.0) if scope != "full" else (0.35 if any_active else 1.5)
                if watcher is not None and scope in {"full", "archive"}:
                    watcher.wait_for_progress(last_seq, timeout=wait_sec)
                else:
                    cancel_event.wait(timeout=wait_sec)

        return _ndjson_streaming_response(_make_iter, request=request)

    @app.post("/api/archive/scans")
    def start_background_archive_scan(
        request: Request,
        req: Optional[ArchiveScanStartRequest] = Body(default=None),
    ) -> Any:
        _require_user(request)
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
    def pause_archive_operations(request: Request) -> Any:
        _require_user(request)
        return main_vm.archive_ops_vm.pause_operations()

    @app.post("/api/archive/resume")
    def resume_archive_operations(request: Request) -> Any:
        _require_user(request)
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
    def get_archive_run_detail(run_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        run = main_vm.archive_ops_vm.get_run_detail(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="Arşiv çalışması bulunamadı.")
        return run

    @app.get("/api/archive/sources")
    def list_archive_sources(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.archive_ops_vm.get_operations_overview().get("sources", [])

    @app.post("/api/archive/sources")
    def register_archive_source(req: ArchiveSourceRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.archive_ops_vm.register_source(
            req.path,
            name=req.name,
            source_id=req.source_id,
            watch_enabled=req.watch_enabled,
            read_only=req.read_only,
        )

    @app.post("/api/archive/sources/{source_id}/reconcile")
    def reconcile_archive_source(source_id: str, request: Request) -> Any:
        _require_user(request)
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
    def reconcile_all_archive_sources(request: Request) -> Any:
        _require_user(request)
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
    def retry_archive_queue_item(item_id: int, request: Request) -> dict[str, Any]:
        _require_user(request)
        try:
            return main_vm.archive_ops_vm.retry_queue_item(item_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/archive/queue/retry-failed")
    def retry_failed_archive_queue_items(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.archive_ops_vm.retry_failed_items()

    @app.post("/api/query")
    def query_archive(req: QueryRequest, request: Request) -> dict[str, Any]:
        _validate_requested_model(request, req.local_model)
        _require_user(request)
        scope, _ = _chat_scope(request)
        _assert_chat_and_attachments_access(scope, req.session_id)
        kw = _query_kw_with_scope(
            main_vm.query_vm.ask,
            {
                "question": req.question,
                "top_k": req.top_k,
                "prefer_cloud": req.prefer_cloud,
                "local_model": req.local_model,
                "think_mode": req.think_mode,
                "session_id": req.session_id,
            },
            scope,
        )
        return main_vm.query_vm.ask(**kw)

    @app.post("/api/query/stream")
    async def query_archive_stream(req: QueryRequest, request: Request) -> StreamingResponse:
        _validate_requested_model(request, req.local_model)
        _require_user(request)
        scope, _ = _chat_scope(request)
        _assert_chat_and_attachments_access(scope, req.session_id)

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            kw = _query_kw_with_scope(
                main_vm.query_vm.stream_ask,
                {
                    "question": req.question,
                    "top_k": req.top_k,
                    "prefer_cloud": req.prefer_cloud,
                    "local_model": req.local_model,
                    "think_mode": req.think_mode,
                    "session_id": req.session_id,
                },
                scope,
            )
            if _accepts_kwarg(main_vm.query_vm.stream_ask, "cancel_event"):
                kw["cancel_event"] = cancel_event
            return main_vm.query_vm.stream_ask(**kw)

        return _ndjson_streaming_response(_make_iter, request=request)

    @app.post("/api/assistant/ask")
    def ask_general_assistant(req: AssistantRequest, request: Request) -> JSONResponse:
        if req.continuation:
            raise HTTPException(422, "Kısmi yanıtı akış uç noktasından devam ettirin.")
        if not req.question.strip() and not req.attachment_ids:
            raise HTTPException(
                status_code=422,
                detail="Soru metni veya en az bir dosya eki gereklidir.",
            )
        scope, new_anon = _chat_scope(request)
        _assert_chat_and_attachments_access(scope, req.session_id, req.attachment_ids)
        is_anon = auth_enforced and scope["owner_user_id"] is None
        _validate_requested_model(request, req.local_model)
        if req.cloud_model:
            _require_user(request)
            if not req.prefer_cloud or req.local_model:
                raise HTTPException(status_code=422, detail="Tek bir model seçin ve bulut kullanımını etkinleştirin.")
            if req.cloud_model != 'gemini':
                main_vm.engine.provider.validate_api_model(req.cloud_model)
        cloud_choice = req.cloud_model
        if is_anon and req.prefer_cloud and getattr(main_vm.engine.provider, "default_api_model", ""):
            cloud_choice = 'gemini'
        eff_allow_archive = False if is_anon else req.allow_archive_search
        eff_allow_mail = False if is_anon else req.allow_mail_search
        eff_allow_vault = False if is_anon else req.allow_vault_search
        eff_allow_official = False if is_anon else True
        eff_save_desktop = False if is_anon else req.save_to_desktop
        mail_owner_id = scope["owner_user_id"] if auth_enforced else _mail_owner_id(request)
        vault_owner_id = scope["owner_user_id"] if auth_enforced else _mail_owner_id(request)
        base_kw: dict[str, Any] = {
            "question": req.question,
            "prefer_cloud": req.prefer_cloud,
            "allow_web_search": req.allow_web_search,
            "allow_archive_search": eff_allow_archive,
            "export_pdf": req.export_pdf,
            "save_to_desktop": eff_save_desktop,
            "local_model": req.local_model,
            "think_mode": req.think_mode,
            "session_id": req.session_id,
            "archive_top_k": req.archive_top_k,
        }
        if cloud_choice:
            base_kw["cloud_model"] = cloud_choice
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "allow_official_documents"):
            base_kw["allow_official_documents"] = eff_allow_official
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "allow_mail_search"):
            base_kw["allow_mail_search"] = eff_allow_mail
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "mail_owner_user_id"):
            base_kw["mail_owner_user_id"] = mail_owner_id
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "mail_is_admin"):
            base_kw["mail_is_admin"] = _is_mail_admin(request) if not is_anon else False
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "allow_vault_search"):
            base_kw["allow_vault_search"] = eff_allow_vault
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "vault_owner_user_id"):
            base_kw["vault_owner_user_id"] = vault_owner_id
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "vault_is_admin"):
            base_kw["vault_is_admin"] = _is_vault_admin(request) if not is_anon else False
        if _accepts_kwarg(main_vm.query_vm.ask_assistant, "attachment_ids"):
            base_kw["attachment_ids"] = req.attachment_ids
        kw = _query_kw_with_scope(main_vm.query_vm.ask_assistant, base_kw, scope)
        resp = JSONResponse(main_vm.query_vm.ask_assistant(**kw))
        return _attach_anon_cookie(resp, request, new_anon)

    def _partial_turn(request: Request, scope: dict[str, Any], session_id: Optional[str], message_id: int):
        _require_user(request)
        session = main_vm.engine.catalog.get_chat_session(
            session_id or "", owner_user_id=scope["owner_user_id"], anon_token_hash=scope["anon_token_hash"],
            enforce_scope=bool(scope.get("enforce_scope")),
        )
        try:
            return find_partial_turn((session or {}).get("messages") or [], message_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/api/chats/{session_id}/partial-actions/{message_id}")
    def get_partial_actions(session_id: str, message_id: int, request: Request):
        scope, _ = _chat_scope(request)
        prior, _ = _partial_turn(request, scope, session_id, message_id)
        return partial_actions(main_vm.engine, prior)

    @app.post("/api/assistant/stream")
    def stream_general_assistant(req: AssistantRequest, request: Request) -> StreamingResponse:
        continuation = req.continuation
        if not req.question.strip() and not req.attachment_ids and not continuation:
            raise HTTPException(
                status_code=422,
                detail="Soru metni veya en az bir dosya eki gereklidir.",
            )
        scope, new_anon = _chat_scope(request)
        question = req.question
        attachment_ids = req.attachment_ids
        option = None
        continuation_context = None
        if continuation:
            prior, original = _partial_turn(request, scope, req.session_id, continuation.message_id)
            option = next((item for item in partial_actions(main_vm.engine, prior)[continuation.action]
                           if item["doc_id"] == continuation.doc_id), None)
            if not option:
                raise HTTPException(409, "Bu devam işlemi artık kullanılamıyor.")
            question = continuation_question(main_vm.engine, original, prior, continuation.action, option)
            attachment_ids = [a["attachment_id"] for a in (original.get("attachments") or []) if a.get("attachment_id")]
            label = {"project": "Projeyi seç", "compare": "Sürümleri karşılaştır", "reprocess": "Belgeyi yeniden işle"}
            continuation_context = {
                "original_user_message_id": original["id"], "continued_from_message_id": prior["id"],
                "display_question": f"{label[continuation.action]} · {option['label']}",
                "reads": [{"doc_id": option["doc_id"], "version_id": version["id"], "query": original["content"]}
                          for version in option.get("versions", [])],
            }
            if continuation.action == "project":
                continuation_context["reads"] = [{"doc_id": option["doc_id"], "query": original["content"]}]
        _assert_chat_and_attachments_access(scope, req.session_id, attachment_ids)
        is_anon = auth_enforced and scope["owner_user_id"] is None
        _validate_requested_model(request, req.local_model)
        if req.cloud_model:
            _require_user(request)
            if not req.prefer_cloud or req.local_model:
                raise HTTPException(status_code=422, detail="Tek bir model seçin ve bulut kullanımını etkinleştirin.")
            if req.cloud_model != 'gemini':
                main_vm.engine.provider.validate_api_model(req.cloud_model)
        cloud_choice = req.cloud_model
        if is_anon and req.prefer_cloud and getattr(main_vm.engine.provider, "default_api_model", ""):
            cloud_choice = 'gemini'
        eff_allow_archive = False if is_anon else req.allow_archive_search
        eff_allow_mail = False if is_anon else req.allow_mail_search
        eff_allow_vault = False if is_anon else req.allow_vault_search
        eff_allow_official = False if is_anon else True
        eff_save_desktop = False if is_anon else req.save_to_desktop
        mail_owner_id = scope["owner_user_id"] if auth_enforced else _mail_owner_id(request)
        vault_owner_id = scope["owner_user_id"] if auth_enforced else _mail_owner_id(request)
        mail_admin_flag = _is_mail_admin(request) if not is_anon else False
        vault_admin_flag = _is_vault_admin(request) if not is_anon else False
        if req.cancel_previous and req.session_id:
            main_vm.jobs_vm.cancel_session_tasks(
                req.session_id,
                reason="Yeni istek gönderildiği için önceki görev durduruldu.",
            )

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            turn_question = question
            if continuation and continuation.action == "reprocess":
                yield {"type": "status", "stage": "reprocess", "message": f"{option['label']} yeniden işleniyor…"}
                try:
                    engine = main_vm.engine
                    doc = engine.catalog.get_document_by_id(continuation.doc_id)
                    if not doc or doc.get("is_deleted") or not Path(doc["file_path"]).is_file():
                        raise OSError("Belge artık erişilebilir değil.")
                    result = engine.ingestion_service.ingest_file(Path(doc["file_path"]), reextract=True, cancel_check=cancel_event.is_set)
                    turn_question = continuation_question(
                        engine, original, prior, continuation.action, {**option, "version_id": result.get("version_id")},
                    )
                    continuation_context["reads"] = [{"doc_id": continuation.doc_id, "version_id": result.get("version_id"),
                                                      "query": original["content"]}]
                except Exception as exc:
                    if cancel_event.is_set():
                        yield {"type": "cancelled", "message": "Belgeyi yeniden işleme durduruldu."}
                    else:
                        yield {"type": "error", "message": f"Belge yeniden işlenemedi: {exc}"}
                    return
            base_kw: dict[str, Any] = {
                "question": turn_question,
                "prefer_cloud": req.prefer_cloud,
                "allow_web_search": req.allow_web_search,
                "allow_archive_search": eff_allow_archive,
                "export_pdf": req.export_pdf,
                "save_to_desktop": eff_save_desktop,
                "local_model": req.local_model,
                "think_mode": req.think_mode,
                "session_id": req.session_id,
                "archive_top_k": req.archive_top_k,
            }
            if continuation_context:
                base_kw.update(continuation_context=continuation_context, allow_archive_search=True,
                               allow_web_search=False, export_pdf=False, save_to_desktop=False)
            if cloud_choice:
                base_kw["cloud_model"] = cloud_choice
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "allow_official_documents"):
                base_kw["allow_official_documents"] = eff_allow_official and not continuation
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "allow_mail_search"):
                base_kw["allow_mail_search"] = eff_allow_mail and not continuation
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "mail_owner_user_id"):
                base_kw["mail_owner_user_id"] = mail_owner_id
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "mail_is_admin"):
                base_kw["mail_is_admin"] = mail_admin_flag
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "allow_vault_search"):
                base_kw["allow_vault_search"] = eff_allow_vault and not continuation
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "vault_owner_user_id"):
                base_kw["vault_owner_user_id"] = vault_owner_id
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "vault_is_admin"):
                base_kw["vault_is_admin"] = vault_admin_flag
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "attachment_ids"):
                base_kw["attachment_ids"] = attachment_ids
            if _accepts_kwarg(main_vm.query_vm.stream_assistant, "cancel_event"):
                base_kw["cancel_event"] = cancel_event
            kw = _query_kw_with_scope(main_vm.query_vm.stream_assistant, base_kw, scope)
            yield from main_vm.query_vm.stream_assistant(**kw)

        resp = _ndjson_streaming_response(_make_iter, request=request)
        return _attach_anon_cookie(resp, request, new_anon)

    @app.post("/api/chats/attachments")
    async def upload_chat_attachment(request: Request) -> JSONResponse:
        scope, new_anon = _chat_scope(request)
        ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        file_name = ""
        session_id: Optional[str] = (
            request.query_params.get("session_id")
            or request.headers.get("x-session-id")
            or None
        )
        mime_type: Optional[str] = (
            request.query_params.get("mime_type")
            or request.headers.get("x-mime-type")
            or None
        )
        raw_bytes: bytes = b""

        if ctype == "application/json":
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Geçersiz JSON yükleme gövdesi.") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Geçersiz JSON yükleme biçimi.")
            file_name = str(body.get("file_name") or "").strip()
            session_id = str(body.get("session_id") or session_id or "").strip() or None
            mime_type = str(body.get("mime_type") or mime_type or "").strip() or None
            if body.get("content_base64") is not None:
                try:
                    raw_bytes = base64.b64decode(str(body.get("content_base64") or ""), validate=True)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail="Geçersiz base64 dosya içeriği.") from exc
            elif body.get("content_text") is not None:
                raw_bytes = str(body.get("content_text") or "").encode("utf-8")
        else:
            raw_name = (
                request.query_params.get("file_name")
                or request.headers.get("x-file-name")
                or ""
            )
            file_name = unquote(raw_name).strip()
            if not mime_type and ctype and ctype != "application/octet-stream":
                mime_type = ctype
            raw_bytes = await request.body()

        if not file_name:
            raise HTTPException(status_code=400, detail="Dosya adı (file_name) gereklidir.")

        _assert_chat_and_attachments_access(scope, session_id)
        try:
            kw = _query_kw_with_scope(
                main_vm.query_vm.upload_chat_attachment,
                {
                    "file_name": file_name,
                    "data": raw_bytes,
                    "mime_type": mime_type,
                    "session_id": session_id,
                },
                scope,
            )
            resp = JSONResponse(main_vm.query_vm.upload_chat_attachment(**kw))
            return _attach_anon_cookie(resp, request, new_anon)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/chats")
    def list_chats(request: Request) -> JSONResponse:
        scope, new_anon = _chat_scope(request)
        kw = _query_kw_with_scope(main_vm.query_vm.list_chat_sessions, {}, scope)
        resp = JSONResponse(main_vm.query_vm.list_chat_sessions(**kw))
        return _attach_anon_cookie(resp, request, new_anon)

    @app.post("/api/chats")
    def create_chat(request: Request, req: Optional[ChatCreateRequest] = Body(default=None)) -> JSONResponse:
        scope, new_anon = _chat_scope(request)
        kw = _query_kw_with_scope(
            main_vm.query_vm.create_chat_session,
            {
                "title": req.title if req else None,
                "mode": req.mode if req else "assistant",
                "model_name": req.model_name if req else None,
            },
            scope,
        )
        resp = JSONResponse(main_vm.query_vm.create_chat_session(**kw))
        return _attach_anon_cookie(resp, request, new_anon)

    @app.get("/api/chats/{session_id}")
    def get_chat(session_id: str, request: Request) -> dict[str, Any]:
        scope, _ = _chat_scope(request)
        kw: dict[str, Any] = _query_kw_with_scope(main_vm.query_vm.get_chat_session, {}, scope)
        if _accepts_kwarg(main_vm.query_vm.get_chat_session, "is_admin"):
            kw["is_admin"] = scope["is_admin"]
        session = main_vm.query_vm.get_chat_session(session_id, **kw)
        if session is None:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return session

    @app.post("/api/chats/{session_id}/messages/{message_id}/feedback")
    def report_answer_issue(session_id: str, message_id: int, response: AnswerIssueRequest, request: Request):
        scope, new_anon = _chat_scope(request)
        try:
            report = AnswerFeedbackService(main_vm.engine).report(
                session_id, message_id, response.category, response.note,
                owner_user_id=scope["owner_user_id"], anon_token_hash=scope["anon_token_hash"],
                enforce_scope=scope["enforce_scope"],
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(403, str(exc)) from exc
        return _attach_anon_cookie(JSONResponse(report, status_code=201 if report["created"] else 200), request, new_anon)

    def _nightly_db(request: Request):
        if not auth_enforced:
            raise HTTPException(status_code=403, detail="Geliştirme ayarları için oturum koruması gerekli.")
        _require_admin(request)
        return Path(main_vm.engine.catalog.db_path)

    @app.get("/api/admin/development")
    def development_status(request: Request, day: Optional[str] = None):
        try:
            return center.snapshot(_nightly_db(request), day)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/admin/development/{job_id}/{attempt}")
    def development_attempt(request: Request, job_id: str, attempt: int):
        try:
            return center.inspect_attempt(_nightly_db(request), job_id, attempt)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/admin/development")
    def development_control(request: Request, payload: center.Control):
        db = _nightly_db(request)
        if request.headers.get("sec-fetch-site") == "cross-site" or not request.headers.get("content-type", "").startswith("application/json"):
            raise HTTPException(status_code=403, detail="Bu istek kabul edilmedi.")
        try:
            return center.control(db, payload.action)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise HTTPException(status_code=503, detail="Zamanlayıcıya erişilemedi.") from exc

    @app.get("/api/admin/nightly/issues")
    def nightly_issues(request: Request):
        return manual(_nightly_db(request))

    @app.post("/api/admin/nightly/issues")
    def nightly_issue(request: Request, payload: ManualIssue):
        db = _nightly_db(request)
        try:
            return manual(db, payload, _require_admin(request)["id"])
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/admin/nightly")
    def nightly_status(request: Request):
        db = _nightly_db(request)
        root = improvement_storage(db)
        def read(name, default):
            path = root / name
            return json.loads(path.read_bytes()) if path.is_file() else default
        return {"settings": improvement_settings(db), "models": read("models.json", []),
                "report": read("latest.json", None), "worker": read("worker.json", None)}

    @app.post("/api/admin/nightly")
    def nightly_save(request: Request, payload: ImprovementSettings):
        db = _nightly_db(request)
        save_improvement(improvement_storage(db) / "settings.json", payload.model_dump())
        return {"settings": payload}

    @app.get("/api/admin/chat-incidents")
    def list_chat_incidents(request: Request, state: Literal["open", "reviewed", "all"] = "open",
                            before: Optional[int] = Query(default=None, gt=0)):
        _require_admin(request)
        return ChatIncidentService(main_vm.engine.catalog).list_incidents(state, before=before)

    @app.post("/api/admin/chat-incidents/{incident_id}/review")
    def review_chat_incident(incident_id: int, request: Request):
        _require_admin(request)
        if not ChatIncidentService(main_vm.engine.catalog).review(incident_id):
            raise HTTPException(404, "Sorun kaydı bulunamadı.")
        return {"reviewed": True}

    @app.get("/api/admin/answer-feedback")
    def list_answer_issues(request: Request, status: Literal["pending", "approved", "rejected"] = "pending",
                           before: Optional[int] = Query(default=None, gt=0)):
        _require_admin(request)
        return AnswerFeedbackService(main_vm.engine).list_reports(status, before=before)

    @app.get("/api/admin/answer-feedback/documents")
    def search_feedback_documents(request: Request, q: str = Query(min_length=2, max_length=150)):
        _require_admin(request)
        return AnswerFeedbackService(main_vm.engine).search_documents(q.strip()) if len(q.strip()) >= 2 else []

    @app.post("/api/admin/answer-feedback/{report_id}/review")
    def review_answer_issue(report_id: int, review: AnswerIssueReviewRequest, request: Request):
        actor = _require_admin(request)
        try:
            return AnswerFeedbackService(main_vm.engine).review(
                report_id, review.decision, actor.get("id") if actor else None,
                question=review.question, expected_doc_id=review.expected_doc_id, expected_answer=review.expected_answer,
            )
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except FeedbackAlreadyReviewed as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.patch("/api/chats/{session_id}")
    @app.post("/api/chats/{session_id}/rename")
    def rename_chat(session_id: str, req: ChatRenameRequest, request: Request) -> dict[str, Any]:
        scope, _ = _chat_scope(request)
        kw = _query_kw_with_scope(main_vm.query_vm.rename_chat_session, {}, scope)
        session = main_vm.query_vm.rename_chat_session(session_id, req.title, **kw)
        if session is None:
            raise HTTPException(status_code=404, detail="Sohbet oturumu bulunamadı.")
        return session

    @app.delete("/api/chats/{session_id}")
    def delete_chat(session_id: str, request: Request) -> Any:
        import sqlite3
        from models.catalog_model import CatalogBusyError, is_sqlite_lock_error

        scope, _ = _chat_scope(request)
        kw = _query_kw_with_scope(main_vm.query_vm.delete_chat_session, {}, scope)
        try:
            ok = main_vm.query_vm.delete_chat_session(session_id, **kw)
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
    def export_answer_pdf(req: PdfExportRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        eff_tid = req.task_id or (req.coverage.get("task_id") if isinstance(req.coverage, dict) else None)
        if has_vault_sources(coverage=req.coverage, citations=req.citations) or main_vm.query_vm._task_has_vault_sources(eff_tid):
            raise HTTPException(status_code=403, detail="Şifre Kasası kaynaklı yanıtlar güvenlik gereği PDF olarak dışa aktarılamaz.")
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
    def export_answer_excel(req: ExcelExportRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        eff_tid = req.task_id or (req.coverage.get("task_id") if isinstance(req.coverage, dict) else None)
        if has_vault_sources(coverage=req.coverage, citations=req.citations) or main_vm.query_vm._task_has_vault_sources(eff_tid):
            raise HTTPException(status_code=403, detail="Şifre Kasası kaynaklı yanıtlar güvenlik gereği Excel olarak dışa aktarılamaz.")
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
    def download_exported_pdf(export_id: str, request: Request) -> FileResponse:
        _require_user(request)
        path = main_vm.query_vm.resolve_pdf_export_path(export_id)
        if path is None:
            raise HTTPException(status_code=404, detail="PDF dosyası bulunamadı.")
        return FileResponse(path, filename=path.name, media_type="application/pdf")

    @app.get("/api/export/file/{export_id}")
    def download_exported_file(export_id: str, request: Request) -> FileResponse:
        _require_user(request)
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
    def search_multi_level(req: MultiLevelSearchRequest, request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.query_vm.search_multi_level(
            query=req.query,
            top_k=req.top_k,
            max_per_document=req.max_per_document,
            session_id=req.session_id,
        )

    @app.post("/api/research")
    def research_archive(req: ResearchRequest, request: Request) -> dict[str, Any]:
        _validate_requested_model(request, req.local_model)
        _require_user(request)
        return main_vm.query_vm.research(
            query=req.query,
            max_steps=req.max_steps,
            prefer_cloud=req.prefer_cloud,
            local_model=req.local_model,
            think_mode=req.think_mode,
            session_id=req.session_id,
        )

    @app.post("/api/research/stream")
    async def research_archive_stream(req: ResearchRequest, request: Request) -> StreamingResponse:
        _validate_requested_model(request, req.local_model)
        _require_user(request)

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
    def calculate_metric(req: CalculateMetricRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.query_vm.calculate_table_metric(
            doc_id=req.doc_id,
            target_column=req.target_column,
            operation=req.operation,
            sheet_name=req.sheet_name,
        )

    @app.post("/api/analytics/simulate-salary")
    def simulate_salary(req: SalarySimulationRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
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
    def list_document_tables(doc_id: int, request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.query_vm.get_document_tables(doc_id=doc_id)

    @app.get("/api/relations/project/{project_code}")
    def get_project_relations(project_code: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.query_vm.get_project_graph(project_code=project_code)

    @app.get("/api/relations/entity")
    def get_entity_relations(q: str, request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.query_vm.find_entity_relations(entity=q)

    @app.get("/api/relations/discrepancies/{project_code}")
    def get_project_discrepancies(project_code: str, request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.query_vm.detect_discrepancies(project_code=project_code)

    # ------------------------------------------------------------------------
    # Faz 8: Ağ, Güvenlik, KVKK, Artımlı Senkronizasyon ve Yedekleme Endpoints
    # ------------------------------------------------------------------------

    @app.post("/api/network/shares")
    def register_network_share(req: RegisterShareRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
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
    def list_network_shares(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.auth_vm.list_shares()

    @app.post("/api/network/sync")
    def run_network_sync(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.run_incremental_sync()

    @app.post("/api/security/mask-pii")
    def mask_pii(req: MaskPiiRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.mask_text_pii(req.text)

    @app.post("/api/security/verify-policy")
    def verify_ai_policy(req: VerifyAiPolicyRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.verify_ai_routing(
            confidentiality=req.confidentiality,
            content_sample=req.content_sample,
            requested_provider=req.requested_provider,
        )

    @app.post("/api/backup/create")
    def create_snapshot_backup(req: CreateBackupRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.create_backup(req.backup_dir)

    @app.get("/api/backup/list")
    def list_backups(backup_dir: str, request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.auth_vm.list_backups(backup_dir)

    @app.post("/api/backup/verify")
    def verify_backup(req: RestoreBackupRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.verify_backup(req.manifest_path)

    @app.post("/api/backup/restore")
    def restore_backup(req: RestoreBackupRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.auth_vm.restore_backup(req.manifest_path)

    # ------------------------------------------------------------------------
    # Faz 9: Arşiv Belgeleri ve Derin Analiz Kuyruk Yönetim Uç Noktaları
    # ------------------------------------------------------------------------

    @app.post("/api/evaluation/run")
    def evaluate_suite(dataset: dict[str, Any], request: Request):
        user = _require_user(request)
        is_admin = not auth_enforced or bool(user and user.get("role") == "admin")
        include = dataset.get("include_approved_feedback", is_admin)
        if not isinstance(include, bool):
            raise HTTPException(422, "include_approved_feedback bir boolean olmalı.")
        if include and not is_admin:
            _require_admin(request)
        return main_vm.eval_vm.evaluate_suite(dataset, include_approved_feedback=include)

    @app.get("/api/archive/documents")
    def list_archive_documents(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.engine.catalog.get_all_documents()

    @app.get("/api/archive/documents/{doc_id}/versions")
    def document_versions(doc_id: int, request: Request):
        _require_user(request)
        try:
            return main_vm.source_vm.versions(doc_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/source")
    def version_source(doc_id: int, version_id: int, request: Request):
        _require_user(request)
        try:
            return main_vm.source_vm.source(doc_id, version_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/trace/{level}/{item_id}")
    def source_trace(level: int, item_id: int, request: Request, source_kind: Optional[str] = None):
        _require_user(request)
        try:
            return main_vm.source_vm.trace(level, item_id, source_kind=source_kind)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/hierarchy")
    def version_hierarchy(doc_id: int, version_id: int, request: Request):
        _require_user(request)
        try:
            return main_vm.source_vm.hierarchy(doc_id,version_id)
        except LookupError as exc:
            raise HTTPException(404,str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/location")
    def version_location(doc_id: int, version_id: int, request: Request, page: Optional[int] = None,
                         sheet: Optional[str] = None, cell: Optional[str] = None, row: Optional[int] = None):
        _require_user(request)
        try:
            return main_vm.source_vm.location(doc_id, version_id, page=page, sheet=sheet, cell=cell, row=row)
        except LookupError as exc:
            raise HTTPException(404, str(exc))

    @app.get("/api/archive/documents/{doc_id}/versions/{version_id}/original")
    def original_document(doc_id: int, version_id: int, request: Request, inline_pdf: bool = False):
        _require_user(request)
        try:
            path=main_vm.source_vm.current_original(doc_id,version_id)
            if inline_pdf and path.suffix.lower() == '.pdf':
                return FileResponse(path, filename=path.name, media_type='application/pdf',
                                    content_disposition_type='inline')
            return FileResponse(path,filename=path.name,media_type='application/octet-stream')
        except LookupError as exc:
            raise HTTPException(404,str(exc))

    @app.get("/api/archive/live/{kind}/{candidate_id}")
    def live_archive_location(
        kind: str, candidate_id: int, request: Request, size: int, mtime_ns: int,
        sheet: Optional[str] = None, cell: Optional[str] = None,
    ):
        from html import escape
        from services.live_archive_search import read_cell_preview, resolve_candidate

        _require_user(request)
        candidate = main_vm.engine.catalog.get_live_file_candidate(kind, candidate_id)
        if not candidate:
            raise HTTPException(404, "Arşiv dosyası bulunamadı.")
        try:
            path, identity = resolve_candidate(main_vm.engine.security_policy, candidate)
            if identity != (size, mtime_ns):
                raise HTTPException(409, "Dosya incelendikten sonra değişti.")
            if path.suffix.lower() == ".pdf":
                return FileResponse(path, filename=path.name, media_type="application/pdf",
                                    content_disposition_type="inline", headers={"Cache-Control": "no-store"})
            if sheet is None or cell is None:
                raise LookupError("Sayfa ve hücre gerekli.")
            value = read_cell_preview(path, sheet, cell)
            if resolve_candidate(main_vm.engine.security_policy, candidate) != (path, identity):
                raise HTTPException(409, "Dosya incelendikten sonra değişti.")
        except (LookupError, OSError, ValueError) as exc:
            raise HTTPException(404, "Arşiv konumu açılamadı.") from exc
        return HTMLResponse(
            f'<!doctype html><html lang="tr"><meta charset="utf-8"><title>{escape(path.name)}</title>'
            f'<h1>{escape(path.name)}</h1><p>{escape(sheet)}!{escape(cell)}</p><pre>{escape(value)}</pre></html>',
            headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'"},
        )

    @app.get("/api/archive/problematic")
    def list_problematic_documents(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        docs = main_vm.engine.catalog.get_all_documents()
        return [d for d in docs if d.get("health_status") != "healthy"]

    @app.get("/api/jobs/overview")
    def get_jobs_overview(request: Request, doc_limit: int = 120, doc_filter: Optional[str] = None) -> dict[str, Any]:
        _require_user(request)
        return main_vm.jobs_vm.get_queue_overview(
            doc_limit=doc_limit, doc_filter=doc_filter, include_models=_can_use_shared_transport(request),
        )

    @app.get("/api/jobs/model-status")
    def get_local_model_status(request: Request) -> dict[str, Any]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.jobs_vm.get_model_settings()

    @app.get("/api/jobs/model")
    def get_jobs_model_settings(request: Request) -> dict[str, Any]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.jobs_vm.get_model_settings()

    @app.get("/api/jobs/model/preview")
    def preview_jobs_model_transition(request: Request, model: Optional[str] = None) -> dict[str, Any]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.jobs_vm.preview_model_transition(target_model=model)

    @app.post("/api/jobs/model")
    def configure_jobs_model_settings(req: JobsModelConfigRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.jobs_vm.update_model_settings(
            model=req.model,
            think_enabled=req.think_enabled,
        )

    @app.post("/api/jobs/start")
    def start_jobs_worker(request: Request, req: Optional[JobsModelConfigRequest] = Body(default=None)) -> dict[str, Any]:
        _require_user(request)
        _require_shared_transport(request)
        return main_vm.jobs_vm.start_background(
            model=req.model if req else None,
            think_enabled=req.think_enabled if req else None,
        )

    @app.post("/api/jobs/stop")
    def stop_jobs_worker(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.jobs_vm.stop_worker()

    @app.post("/api/jobs/retry")
    def retry_failed_jobs(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.jobs_vm.retry_failed_jobs()

    @app.post("/api/jobs/enqueue")
    def enqueue_unindexed_jobs(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.jobs_vm.enqueue_unindexed_documents()

    @app.get("/api/tasks")
    def list_tasks(
        request: Request,
        limit: int = 50,
        status: Optional[str] = None,
        task_type: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.jobs_vm.list_tasks(limit=limit, status=status, task_type=task_type)

    @app.get("/api/tasks/{task_id}")
    def get_task_detail(task_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        task = main_vm.jobs_vm.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="Görev kaydı bulunamadı.")
        return task

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel_task(task_id: str, request: Request) -> dict[str, Any]:
        if auth_enforced:
            scope, _ = _chat_scope(request)
            existing = main_vm.jobs_vm.get_task(task_id)
            if existing is not None:
                sid = str(existing.get("session_id") or "").strip()
                if sid:
                    _assert_chat_and_attachments_access(scope, sid)
                elif scope["owner_user_id"] is None:
                    raise HTTPException(status_code=401, detail="Bu görevi iptal etmek için giriş yapmanız gerekiyor.")
        task = main_vm.jobs_vm.cancel_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="İptal edilecek görev bulunamadı.")
        return task

    @app.post("/api/chats/{session_id}/cancel")
    def cancel_chat_session_tasks(session_id: str, request: Request) -> JSONResponse:
        scope, new_anon = _chat_scope(request)
        _assert_chat_and_attachments_access(scope, session_id)
        res = main_vm.jobs_vm.cancel_session_tasks(session_id)
        return _attach_anon_cookie(JSONResponse(res), request, new_anon)

    @app.post("/api/tasks/{task_id}/retry")
    def retry_task(task_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        try:
            return main_vm.jobs_vm.prepare_resume_task(task_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.get("/api/pilot/audit")
    def audit_pilot_readonly(request: Request) -> dict[str, Any]:
        _require_user(request)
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
    def get_migration_readiness(request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.jobs_vm.get_migration_readiness()

    @app.get("/api/migration/ledger")
    def list_migration_ledger(request: Request, limit: int = 20) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.engine.catalog.list_migration_ledger(limit=limit)

    # ------------------------------------------------------------------------
    # Kurum Profilleri ve Resmî Belge Etkileşimli Soru Kartı Uç Noktaları
    # ------------------------------------------------------------------------

    @app.get("/api/org-profiles")
    def list_org_profiles(request: Request) -> list[dict[str, Any]]:
        _require_user(request)
        return main_vm.query_vm.list_org_profiles()

    @app.post("/api/org-profiles")
    def create_org_profile(req: OrgProfileCreateRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
        return main_vm.query_vm.create_org_profile(
            legal_name=req.legal_name,
            address=req.address,
            signatory_name=req.signatory_name,
            signatory_title=req.signatory_title,
            require_tc_kimlik=req.require_tc_kimlik,
            is_default=req.is_default,
        )

    @app.put("/api/org-profiles/{profile_id}")
    def update_org_profile(profile_id: int, req: OrgProfileUpdateRequest, request: Request) -> dict[str, Any]:
        _require_user(request)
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
    def delete_org_profile(profile_id: int, request: Request) -> dict[str, Any]:
        _require_user(request)
        ok = main_vm.query_vm.delete_org_profile(profile_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Kurum profili bulunamadı.")
        return {"deleted": True, "profile_id": profile_id}

    @app.get("/api/official-documents/{document_id}")
    def get_official_document(document_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        doc = main_vm.query_vm.get_official_document(document_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Resmî belge taslağı bulunamadı.")
        return doc

    @app.post("/api/official-documents/{document_id}/questions/{question_id}/answer")
    def answer_official_document_question(
        document_id: str,
        question_id: str,
        req: OfficialDocumentAnswerRequest,
        request: Request,
    ):
        _require_user(request)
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
    def get_bulk_research_status(task_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        info = main_vm.query_vm.get_bulk_research_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Toplu araştırma görevi bulunamadı.")
        return info

    @app.post("/api/bulk-research/{task_id}/resume")
    async def resume_bulk_research_stream(
        task_id: str,
        request: Request,
        req: Optional[BulkResumeRequest] = Body(default=None),
    ) -> StreamingResponse:
        _require_user(request)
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
    def get_person_table_status(task_id: str, request: Request) -> dict[str, Any]:
        _require_user(request)
        info = main_vm.query_vm.get_person_table_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Kişi listesi tablo görevi bulunamadı.")
        return info

    @app.post("/api/person-table/{task_id}/resume")
    async def resume_person_table_stream(task_id: str, request: Request) -> StreamingResponse:
        _require_user(request)
        info = main_vm.query_vm.get_person_table_state(task_id)
        if info is None:
            raise HTTPException(status_code=404, detail="Kişi listesi tablo görevi bulunamadı.")

        def _make_iter(cancel_event: threading.Event) -> Iterator[dict[str, Any]]:
            return main_vm.query_vm.stream_resume_person_table(
                task_id,
                cancel_event=cancel_event,
            )

        return _ndjson_streaming_response(_make_iter, request=request)

    # ------------------------------------------------------------------------
    # Otomatik E-posta Taslak ve Yanıt Asistanı Uç Noktaları
    # ------------------------------------------------------------------------

    def _get_mail_vm():
        mvm = getattr(main_vm, "mail_vm", None)
        if mvm is None:
            from viewmodels.mail_viewmodel import MailViewModel

            mvm = MailViewModel(main_vm.engine)
            main_vm.mail_vm = mvm
        return mvm

    def _mail_owner_id(request: Request) -> str:
        user = _require_user(request)
        from services.mail_assistant_service import resolve_owner_scope

        return resolve_owner_scope(user)

    def _is_mail_admin(request: Request) -> bool:
        if not auth_enforced:
            return True
        user, _, _ = _resolve_auth_context(request)
        return bool(user and user.get("role") == "admin")

    @app.get("/api/mail/overview")
    def get_mail_overview(request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().get_overview(owner_id, is_admin=_is_mail_admin(request))

    @app.get("/api/mail/draft-sender-exclusions")
    def list_mail_draft_sender_exclusions(request: Request) -> dict[str, Any]:
        return _get_mail_vm().list_draft_sender_exclusions(
            _mail_owner_id(request), is_admin=_is_mail_admin(request),
        )

    @app.post("/api/mail/draft-sender-exclusions")
    def set_mail_draft_sender_exclusion(req: MailDraftSenderExclusionRequest, request: Request) -> dict[str, Any]:
        try:
            return _get_mail_vm().set_draft_sender_exclusion(
                _mail_owner_id(request), req.sender_email, enabled=req.enabled, is_admin=_is_mail_admin(request),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/model")
    def get_mail_draft_model(request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        return {"default_draft_model": _get_mail_vm().get_draft_model_preference(owner_id)}

    @app.post("/api/mail/model")
    def set_mail_draft_model(req: MailModelPreferenceRequest, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().set_draft_model_preference(
                owner_id,
                req.draft_model,
                account_id=req.account_id,
                apply_to_accounts=req.apply_to_accounts,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/accounts")
    def list_mail_accounts(request: Request) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().list_accounts(owner_id, is_admin=_is_mail_admin(request))

    @app.post("/api/mail/accounts")
    def save_mail_account(req: MailAccountSaveRequest, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().save_account(
                owner_id,
                req.model_dump(exclude_none=True),
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mail/accounts/{account_id}")
    def delete_mail_account(account_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            _get_mail_vm().delete_account(account_id, owner_id, is_admin=_is_mail_admin(request))
            return {"deleted": True, "account_id": account_id}
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/test")
    def test_mail_account(account_id: str, request: Request) -> dict[str, Any]:
        from services.mail_connector import GmailRateLimitError

        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().test_account_connection(
                account_id, owner_id, is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GmailRateLimitError as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(max(1, int(round(exc.retry_after_sec))))},
            ) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/sync")
    def sync_mail_account(
        account_id: str,
        request: Request,
        req: Optional[MailSyncRequest] = Body(default=None),
    ) -> dict[str, Any]:
        from services.mail_connector import GmailRateLimitError

        owner_id = _mail_owner_id(request)
        body = req or MailSyncRequest()
        try:
            return _get_mail_vm().sync_account(
                account_id,
                owner_id,
                limit_per_folder=body.limit_per_folder,
                process_new=body.process_new,
                lookback_days=body.lookback_days,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except GmailRateLimitError as exc:
            raise HTTPException(
                status_code=429,
                detail=str(exc),
                headers={"Retry-After": str(max(1, int(round(exc.retry_after_sec))))},
            ) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/process")
    def process_mail_account(
        account_id: str,
        request: Request,
        lookback_days: int = 14,
        max_messages: int = 20,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().process_account(
                account_id,
                owner_user_id=owner_id,
                lookback_days=lookback_days,
                max_messages=max_messages,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mail/accounts/{account_id}/style-profile")
    def get_mail_account_style_profile(account_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().get_style_profile(
                account_id, owner_id, is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.put("/api/mail/accounts/{account_id}/style-profile")
    def update_mail_account_style_profile(
        account_id: str,
        req: MailStyleProfileUpdateRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().update_style_profile(
                account_id,
                owner_id,
                req.model_dump(exclude_none=True),
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/style-profile/analyze")
    def analyze_mail_account_style_profile(
        account_id: str,
        request: Request,
        req: Optional[MailStyleAnalyzeRequest] = Body(default=None),
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        body = req or MailStyleAnalyzeRequest()
        try:
            return _get_mail_vm().analyze_style_profile(
                account_id,
                owner_id,
                use_llm=body.use_llm,
                limit=body.limit,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/style-profile/instruct")
    def instruct_mail_account_style_profile(
        account_id: str,
        req: MailStyleInstructRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().instruct_style_profile(
                account_id,
                owner_id,
                req.instruction,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/style-profile/examples")
    def add_mail_style_example(
        account_id: str,
        req: MailStyleExampleItemRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_example(
                account_id,
                owner_id,
                action="add",
                text=req.text,
                label=req.label,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/mail/accounts/{account_id}/style-profile/examples/{example_id}")
    def update_mail_style_example(
        account_id: str,
        example_id: str,
        req: MailStyleExampleItemRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_example(
                account_id,
                owner_id,
                action="update",
                example_id=example_id,
                text=req.text,
                label=req.label,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mail/accounts/{account_id}/style-profile/examples/{example_id}")
    def delete_mail_style_example(
        account_id: str,
        example_id: str,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_example(
                account_id,
                owner_id,
                action="delete",
                example_id=example_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/mail/accounts/{account_id}/style-profile/rules")
    def add_mail_style_rule(
        account_id: str,
        req: MailStyleRuleItemRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_learned_rule(
                account_id,
                owner_id,
                action="add",
                rule=req.rule,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.put("/api/mail/accounts/{account_id}/style-profile/rules/{rule_id}")
    def update_mail_style_rule(
        account_id: str,
        rule_id: str,
        req: MailStyleRuleItemRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_learned_rule(
                account_id,
                owner_id,
                action="update",
                rule_id=rule_id,
                rule=req.rule,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mail/accounts/{account_id}/style-profile/rules/{rule_id}")
    def delete_mail_style_rule(
        account_id: str,
        rule_id: str,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().manage_style_learned_rule(
                account_id,
                owner_id,
                action="delete",
                rule_id=rule_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mail/accounts/{account_id}/style-profile/feedback")
    def list_mail_style_feedback(
        account_id: str,
        request: Request,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().list_draft_feedback(
                account_id, owner_id, limit=limit, is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    async def _parse_mail_upload_request(request: Request) -> tuple[str, Optional[str], bytes, str]:
        ctype = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        file_name = ""
        mime_type: Optional[str] = (
            request.query_params.get("mime_type")
            or request.headers.get("x-mime-type")
            or None
        )
        reason = ""
        raw_bytes = b""
        if ctype == "application/json":
            try:
                body = await request.json()
            except Exception as exc:
                raise HTTPException(status_code=400, detail="Geçersiz JSON yükleme gövdesi.") from exc
            if not isinstance(body, dict):
                raise HTTPException(status_code=400, detail="Geçersiz JSON yükleme biçimi.")
            file_name = str(body.get("file_name") or "").strip()
            mime_type = str(body.get("mime_type") or mime_type or "").strip() or None
            reason = str(body.get("reason") or "").strip()[:300]
            if body.get("content_base64") is not None:
                try:
                    raw_bytes = base64.b64decode(str(body.get("content_base64") or ""), validate=True)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail="Geçersiz base64 dosya içeriği.") from exc
        else:
            raw_name = (
                request.query_params.get("file_name")
                or request.headers.get("x-file-name")
                or ""
            )
            file_name = unquote(raw_name).strip()
            if not mime_type and ctype and ctype != "application/octet-stream":
                mime_type = ctype
            raw_bytes = await request.body()
        if not file_name:
            raise HTTPException(status_code=400, detail="Dosya adı (file_name) gereklidir.")
        return file_name, mime_type, raw_bytes, reason

    @app.post("/api/mail/accounts/{account_id}/signature-image")
    async def upload_mail_account_signature_image(account_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        file_name, _, raw_bytes, _ = await _parse_mail_upload_request(request)
        try:
            return _get_mail_vm().save_signature_image(
                account_id,
                owner_id,
                file_name=file_name,
                raw_bytes=raw_bytes,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/accounts/{account_id}/signature-image")
    def get_mail_account_signature_image(account_id: str, request: Request) -> FileResponse:
        owner_id = _mail_owner_id(request)
        try:
            img_path, mime_type, fname = _get_mail_vm().get_signature_image_file(
                account_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path=str(img_path),
            media_type=mime_type,
            filename=fname,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    @app.delete("/api/mail/accounts/{account_id}/signature-image")
    def delete_mail_account_signature_image(account_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().delete_signature_image(
                account_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mail/messages")
    def list_mail_messages(
        request: Request,
        account_id: Optional[str] = None,
        folder_role: Optional[str] = None,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().list_messages(
            owner_id,
            account_id=account_id,
            folder_role=folder_role,
            limit=limit,
            is_admin=_is_mail_admin(request),
        )

    @app.post("/api/mail/messages/{message_id}/inspect")
    def inspect_mail_message_resources(
        message_id: int,
        request: Request,
        req: Optional[MailMessageInspectRequest] = Body(default=None),
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        body = req or MailMessageInspectRequest()
        try:
            return _get_mail_vm().inspect_message_resources(
                int(message_id),
                owner_id,
                force=bool(body.force),
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/messages/{message_id}/draft")
    def generate_mail_message_draft(
        message_id: int,
        request: Request,
        req: Optional[MailDraftGenerateRequest] = Body(default=None),
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        mvm = _get_mail_vm()
        row = main_vm.engine.catalog._conn.execute(
            "SELECT account_id FROM email_messages WHERE id = ?",
            (int(message_id),),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="E-posta iletisi bulunamadı.")
        try:
            return mvm.generate_draft_for_message(
                str(row["account_id"]),
                int(message_id),
                owner_id,
                force=True,
                draft_model=req.draft_model if req else None,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/mail/search")
    def search_mail_memory(req: MailSearchMemoryRequest, request: Request) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().search_memory(
            owner_id,
            req.query,
            account_id=req.account_id,
            top_k=req.top_k,
            is_admin=_is_mail_admin(request),
        )

    @app.get("/api/mail/archive-search")
    def search_mail_archive_candidates(
        request: Request,
        q: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().search_archive_documents_for_draft(
            owner_id,
            q,
            limit=limit,
        )

    @app.get("/api/mail/drafts")
    def list_mail_drafts(
        request: Request,
        status: str = "pending_approval",
        account_id: Optional[str] = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().list_drafts(
            owner_id,
            status=status,
            account_id=account_id,
            limit=limit,
            is_admin=_is_mail_admin(request),
        )

    @app.put("/api/mail/drafts/{draft_id}")
    def update_mail_draft(draft_id: str, req: MailDraftUpdateRequest, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().update_draft(
                draft_id,
                owner_id,
                recipient_email=req.recipient_email,
                cc_emails=req.cc_emails,
                subject=req.subject,
                body_text=req.body_text,
                include_signature=req.include_signature,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/drafts/{draft_id}/eml")
    def download_mail_draft_eml(draft_id: str, request: Request) -> Response:
        owner_id = _mail_owner_id(request)
        try:
            eml_bytes, eml_name = _get_mail_vm().build_draft_eml(
                draft_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        from urllib.parse import quote
        ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", eml_name).strip("_") or "taslak.eml"
        utf8_name = quote(eml_name)
        return Response(
            content=eml_bytes,
            media_type="message/rfc822",
            headers={
                "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{utf8_name}',
                "Cache-Control": "no-cache, no-store, must-revalidate",
            },
        )

    @app.post("/api/mail/drafts/{draft_id}/open-client")
    def open_mail_draft_in_default_client(draft_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            eml_bytes, eml_name = _get_mail_vm().build_draft_eml(
                draft_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        eml_url = f"/api/mail/drafts/{draft_id}/eml"
        client_host = request.client.host if request.client else ""
        is_local_workstation = (
            (request.url.hostname or "") in _LOOPBACK_HOSTS
            and client_host in _LOOPBACK_HOSTS
            and os.name == "nt"
            and hasattr(os, "startfile")
        )
        if not is_local_workstation:
            return {
                "opened": False,
                "mode": "download_fallback",
                "filename": eml_name,
                "eml_url": eml_url,
            }

        ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "_", eml_name).strip("_") or "taslak.eml"
        tmp_dir = Path(tempfile.gettempdir()) / "istanbulzemin_mail_eml"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f"{secrets.token_hex(4)}_{ascii_name}"
        tmp_path.write_bytes(eml_bytes)
        try:
            os.startfile(str(tmp_path))  # type: ignore[attr-defined]
            return {
                "opened": True,
                "mode": "os_startfile",
                "filename": eml_name,
                "eml_url": eml_url,
            }
        except OSError:
            return {
                "opened": False,
                "mode": "download_fallback",
                "filename": eml_name,
                "eml_url": eml_url,
            }

    @app.post("/api/mail/drafts/{draft_id}/attachments/upload")
    async def upload_mail_draft_attachment(draft_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        file_name, mime_type, raw_bytes, reason = await _parse_mail_upload_request(request)
        try:
            return _get_mail_vm().add_draft_upload_attachment(
                draft_id,
                owner_id,
                file_name=file_name,
                raw_bytes=raw_bytes,
                mime_type=mime_type,
                reason=reason,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/drafts/{draft_id}/attachments/archive")
    def attach_archive_to_mail_draft(
        draft_id: str,
        req: MailDraftAttachArchiveRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().attach_archive_document_to_draft(
                draft_id,
                owner_id,
                doc_id=req.doc_id,
                external_filename=req.external_filename,
                reason=req.reason,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/drafts/{draft_id}/attachments/generate")
    def generate_file_for_mail_draft(
        draft_id: str,
        req: MailDraftGenerateFileRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().generate_draft_attachment(
                draft_id,
                owner_id,
                file_type=req.file_type,
                title=req.title,
                filename=req.filename,
                content_markdown=req.content_markdown,
                headers=req.headers,
                rows=req.rows,
                reason=req.reason,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/drafts/{draft_id}/attachments/{attachment_id}")
    def download_mail_draft_attachment(
        draft_id: str,
        attachment_id: str,
        request: Request,
    ) -> FileResponse:
        owner_id = _mail_owner_id(request)
        try:
            att_path, mime_type, fname = _get_mail_vm().get_draft_attachment_file(
                draft_id,
                attachment_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FileResponse(
            path=str(att_path),
            media_type=mime_type,
            filename=fname,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    @app.delete("/api/mail/drafts/{draft_id}/attachments/{attachment_id}")
    def delete_mail_draft_attachment(
        draft_id: str,
        attachment_id: str,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().remove_draft_attachment(
                draft_id,
                attachment_id,
                owner_id,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/mail/drafts/{draft_id}/approve")
    def approve_mail_draft(
        draft_id: str,
        request: Request,
        req: Optional[MailDraftApproveRequest] = Body(default=None),
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        body = req or MailDraftApproveRequest()
        try:
            return _get_mail_vm().approve_draft(
                draft_id,
                owner_id,
                recipient_email=body.recipient_email,
                cc_emails=body.cc_emails,
                subject=body.subject,
                body_text=body.body_text,
                include_signature=body.include_signature,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mail/drafts/{draft_id}")
    def reject_mail_draft(draft_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().reject_draft(
                draft_id, owner_id, is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mail/tenders")
    def list_mail_tenders(
        request: Request,
        status: str = "active",
        account_id: Optional[str] = None,
        rescan: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        return _get_mail_vm().list_tenders(
            owner_id,
            status=status,
            account_id=account_id,
            rescan=rescan,
            limit=limit,
            is_admin=_is_mail_admin(request),
        )

    @app.post("/api/mail/tenders/scan")
    def scan_mail_tenders(
        request: Request,
        req: Optional[MailTenderScanRequest] = Body(default=None),
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        is_adm = _is_mail_admin(request)
        body = req or MailTenderScanRequest()
        mvm = _get_mail_vm()
        scan_res = mvm.scan_tenders(
            owner_id,
            account_id=body.account_id,
            force=body.force,
            limit=body.limit,
            is_admin=is_adm,
        )
        radar = mvm.list_tenders(
            owner_id,
            status="active",
            account_id=body.account_id,
            auto_scan=False,
            limit=100,
            is_admin=is_adm,
        )
        return {**scan_res, **radar}

    @app.patch("/api/mail/tenders/{tender_id}")
    def update_mail_tender(
        tender_id: int,
        req: MailTenderUpdateRequest,
        request: Request,
    ) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().update_tender(
                tender_id,
                owner_id,
                manual_status=req.manual_status,
                deadline_at=req.deadline_at,
                clear_deadline=req.clear_deadline,
                project_name=req.project_name,
                company_name=req.company_name,
                notes=req.notes,
                is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/google/oauth/config")
    def get_mail_google_oauth_config(request: Request) -> dict[str, Any]:
        _mail_owner_id(request)
        status = _get_mail_vm().get_google_oauth_app_status()
        is_admin = not auth_enforced
        if not is_admin:
            user, _, _ = _resolve_auth_context(request)
            is_admin = bool(user and user.get("role") == "admin")
        if not is_admin:
            return {"configured": bool(status.get("configured"))}
        status["recommended_redirect_uri"] = (
            str(request.base_url).rstrip("/") + "/api/mail/google/oauth/callback"
        )
        return status

    @app.post("/api/mail/google/oauth/config")
    def save_mail_google_oauth_config(req: GoogleOAuthAppConfigRequest, request: Request) -> dict[str, Any]:
        admin = _require_admin(request)
        try:
            status = _get_mail_vm().save_google_oauth_app(
                client_id=req.client_id,
                client_secret=req.client_secret,
                updated_by=str((admin or {}).get("email") or ""),
            )
            status["recommended_redirect_uri"] = (
                str(request.base_url).rstrip("/") + "/api/mail/google/oauth/callback"
            )
            return status
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/mail/google/oauth/config")
    def delete_mail_google_oauth_config(request: Request) -> dict[str, Any]:
        _require_admin(request)
        status = _get_mail_vm().delete_google_oauth_app()
        status["recommended_redirect_uri"] = (
            str(request.base_url).rstrip("/") + "/api/mail/google/oauth/callback"
        )
        return status

    @app.post("/api/mail/google/oauth/start")
    def start_mail_google_oauth(req: GoogleOAuthStartRequest, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        if req.client_id or req.client_secret:
            _require_admin(request)
        redirect_uri = str(request.base_url).rstrip("/") + "/api/mail/google/oauth/callback"
        try:
            return _get_mail_vm().start_google_oauth_flow(
                owner_id,
                redirect_uri=redirect_uri,
                automation_mode=req.automation_mode,
                sync_limit=req.sync_limit,
                poll_interval_sec=req.poll_interval_sec,
                client_id=req.client_id,
                client_secret=req.client_secret,
                login_hint=req.login_hint,
                draft_model=req.draft_model,
                is_shared=req.is_shared,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/mail/google/oauth/status/{flow_id}")
    def get_mail_google_oauth_status(flow_id: str, request: Request) -> dict[str, Any]:
        owner_id = _mail_owner_id(request)
        try:
            return _get_mail_vm().get_google_oauth_flow_status(
                flow_id, owner_id, is_admin=_is_mail_admin(request),
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/mail/google/oauth/callback", response_class=HTMLResponse)
    def mail_google_oauth_callback(
        state: str = "",
        code: Optional[str] = None,
        error: Optional[str] = None,
    ) -> HTMLResponse:
        flow_id = ""
        connected_email = ""
        is_ok = False
        message = ""
        http_status = 200
        try:
            res = _get_mail_vm().complete_google_oauth_callback(state=state, code=code, error=error)
            flow_id = str(res.get("flow_id") or "")
            acc = res.get("account") or {}
            connected_email = str(acc.get("email_address") or "")
            if res.get("ok") and acc:
                is_ok = True
                message = f"{connected_email} hesabı İstanbulzemin E-posta Asistanı ile bağlandı."
            else:
                http_status = 400
                message = str(res.get("error") or "Google bağlantısı tamamlanamadı.")
        except (LookupError, ValueError) as exc:
            http_status = 400
            message = str(exc)
        except Exception as exc:
            http_status = 400
            message = str(exc) or "Google OAuth2 bağlantısı tamamlanırken beklenmeyen bir hata oluştu."

        static_dir = Path(__file__).parent / "static"
        css_href = "/static/dashboard.css"
        js_href = "/static/oauth_done.js"
        css_file = static_dir / "dashboard.css"
        js_file = static_dir / "oauth_done.js"
        if css_file.exists():
            css_href += "?v=" + hashlib.sha256(css_file.read_bytes()).hexdigest()[:12]
        if js_file.exists():
            js_href += "?v=" + hashlib.sha256(js_file.read_bytes()).hexdigest()[:12]

        status_attr = "ok" if is_ok else "error"
        badge_cls = "mail-badge is-sent" if is_ok else "mail-badge is-danger"
        badge_txt = "Bağlantı Başarılı" if is_ok else "Bağlantı Tamamlanamadı"
        title_txt = "Google Hesabı Bağlandı" if is_ok else "Google Bağlantısı Başarısız"
        sub_txt = (
            "Bu pencere otomatik olarak kapanacaktır. Kapanmazsa aşağıdaki düğmeyi kullanabilirsiniz."
            if is_ok
            else "Bu pencereyi kapatıp İstanbulzemin E-posta Asistanı ekranından tekrar deneyebilirsiniz."
        )

        page_html = (
            "<!doctype html>\n"
            '<html lang="tr">\n'
            "<head>\n"
            '<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            "<title>Google E-posta Bağlantısı — İstanbulzemin AI</title>\n"
            f'<link rel="stylesheet" href="{html.escape(css_href, quote=True)}">\n'
            f'<script src="{html.escape(js_href, quote=True)}" defer></script>\n'
            "</head>\n"
            '<body class="oauth-done-body" data-theme="obsidian">\n'
            '<main class="oauth-done-wrap">\n'
            f'<article id="oauth-done-card" class="card oauth-done-card" '
            f'data-flow-id="{html.escape(flow_id, quote=True)}" '
            f'data-status="{html.escape(status_attr, quote=True)}" '
            f'data-email="{html.escape(connected_email, quote=True)}" '
            f'data-message="{html.escape(message, quote=True)}">\n'
            f'<span class="{badge_cls}">{html.escape(badge_txt)}</span>\n'
            f'<h1 class="oauth-done-title">{html.escape(title_txt)}</h1>\n'
            f'<p class="oauth-done-msg">{html.escape(message)}</p>\n'
            f'<p class="muted small">{html.escape(sub_txt)}</p>\n'
            '<div class="oauth-done-actions">\n'
            '<button type="button" id="oauth-done-close-btn" class="button primary-cta small-cta">Pencereyi Kapat</button>\n'
            "</div>\n"
            "</article>\n"
            "</main>\n"
            "</body>\n"
            "</html>\n"
        )
        return HTMLResponse(
            content=page_html,
            status_code=http_status,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    # ------------------------------------------------------------------------
    # Şifre Yöneticisi (Kasa) Uç Noktaları
    # ------------------------------------------------------------------------

    def _get_vault_service():
        vs = getattr(main_vm, "vault_service", None)
        if vs is None:
            from services.password_vault_service import PasswordVaultService

            vs = PasswordVaultService(main_vm.engine.catalog)
            main_vm.vault_service = vs
        return vs

    def _vault_owner_id(request: Request) -> str:
        user = _require_user(request)
        from services.mail_assistant_service import resolve_owner_scope

        return resolve_owner_scope(user)

    def _is_vault_admin(request: Request) -> bool:
        if not auth_enforced:
            return True
        user, _, _ = _resolve_auth_context(request)
        return bool(user and user.get("role") == "admin")

    @app.get("/api/vault/entries")
    def list_vault_entries(request: Request, q: str = "", category: str = "") -> JSONResponse:
        owner_id = _vault_owner_id(request)
        is_adm = _is_vault_admin(request)
        vs = _get_vault_service()
        data = vs.list_entries(owner_id, query=q, category=category, is_admin=is_adm)
        try:
            data["doc_choices"] = vs.list_archive_document_choices(limit=200)
        except Exception:
            data["doc_choices"] = []
        return JSONResponse(data, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    @app.get("/api/vault/entries/{entry_id}/secret")
    def reveal_vault_entry_secret(entry_id: str, request: Request) -> JSONResponse:
        owner_id = _vault_owner_id(request)
        is_adm = _is_vault_admin(request)
        vs = _get_vault_service()
        try:
            res = vs.reveal_entry_secret(entry_id, owner_id, is_admin=is_adm)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return JSONResponse(res, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    @app.post("/api/vault/entries")
    def create_vault_entry(req: VaultEntryCreateRequest, request: Request) -> JSONResponse:
        owner_id = _vault_owner_id(request)
        is_adm = _is_vault_admin(request)
        vs = _get_vault_service()
        try:
            entry = vs.create_entry(
                owner_id,
                title=req.title,
                password=req.password,
                category=req.category,
                target_name=req.target_name,
                doc_id=req.doc_id,
                url=req.url,
                username=req.username,
                notes=req.notes,
                is_shared=req.is_shared,
                is_admin=is_adm,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse({"entry": entry}, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    @app.put("/api/vault/entries/{entry_id}")
    def update_vault_entry(entry_id: str, req: VaultEntryUpdateRequest, request: Request) -> JSONResponse:
        owner_id = _vault_owner_id(request)
        is_adm = _is_vault_admin(request)
        vs = _get_vault_service()
        try:
            entry = vs.update_entry(
                entry_id,
                owner_id,
                title=req.title,
                password=req.password,
                category=req.category,
                target_name=req.target_name,
                doc_id=req.doc_id,
                url=req.url,
                username=req.username,
                notes=req.notes,
                is_shared=req.is_shared,
                is_admin=is_adm,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return JSONResponse({"entry": entry}, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    @app.delete("/api/vault/entries/{entry_id}")
    def delete_vault_entry(entry_id: str, request: Request) -> JSONResponse:
        owner_id = _vault_owner_id(request)
        is_adm = _is_vault_admin(request)
        vs = _get_vault_service()
        try:
            deleted = vs.delete_entry(entry_id, owner_id, is_admin=is_adm)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if not deleted:
            raise HTTPException(status_code=404, detail="Şifre kaydı bulunamadı.")
        return JSONResponse({"deleted": True}, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})

    return app


