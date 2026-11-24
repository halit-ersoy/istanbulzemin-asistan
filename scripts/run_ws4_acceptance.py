r"""İstanbulzemin AI — WS4 (Ayrı Süreçlerde Profil Geçişi, Çökme Kurtarma ve Yedekten Geri Yükleme) Kabul Koşucusu.

Kullanım:
  .\.venv\Scripts\python.exe -u scripts\run_ws4_acceptance.py
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Optional
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import JobStatus, JobType, ProcessingJobRecord, SecurityPolicy
from models.settings_model import resolve_runtime_profile
from scripts.run_ws2_ws3_acceptance import ensure_local_ollama
from services.backup_service import BackupService
from services.profile_switch_service import ProfileSwitchInProgressError, switch_embedding_profile
from services.task_registry_service import TaskRegistryService
from services.vector_store_service import sync_catalog_vectors

WS4_OUT = ROOT / "reports" / "accept_ws4_multiprocess_recovery_2026-11-20.json"
PY_EXE = sys.executable


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(method: str, url: str, payload: Optional[dict[str, Any]] = None, timeout: float = 15.0) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            ct = resp.headers.get("Content-Type", "")
            if "application/json" in ct:
                return resp.status, json.loads(raw.decode("utf-8"))
            return resp.status, raw
    except urllib.error.HTTPError as exc:
        body = exc.read()
        try:
            parsed = json.loads(body.decode("utf-8"))
        except Exception:
            parsed = body.decode("utf-8", errors="replace")
        return exc.code, parsed


def _wait_server(port: int, proc: subprocess.Popen[str], timeout_sec: float = 35.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_sec
    last_err = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"Uvicorn sunucusu erken kapandı (rc={proc.returncode}): {out}\n{err}")
        try:
            code, data = _http_json("GET", f"http://127.0.0.1:{port}/api/status", timeout=2.0)
            if code == 200 and isinstance(data, dict):
                return data
        except Exception as exc:
            last_err = exc
        time.sleep(0.25)
    raise RuntimeError(f"Uvicorn {timeout_sec}s içinde ayağa kalkmadı: {last_err}")


def _spawn_uvicorn(port: int, cfg_path: Path, archive_dir: Path, wait_sec: str = "0") -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["ISTANBULZEMIN_PROFILE_PATH"] = str(cfg_path)
    env["ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC"] = wait_sec
    code = (
        "import os, uvicorn; "
        "from pathlib import Path; "
        "from models.settings_model import resolve_runtime_profile; "
        "from viewmodels.main_viewmodel import MainViewModel; "
        "from views.web_view import create_app; "
        "prof = resolve_runtime_profile(); "
        f"vm = MainViewModel(allowed_roots=[Path(r'{archive_dir}')], db_path=prof['db_path'], qdrant_path=prof['qdrant_path'], collection_name=prof['collection_name'], embedding_model=prof['embedding_model'], profile_name=prof['profile_name']); "
        "app = create_app(vm); "
        f"uvicorn.run(app, host='127.0.0.1', port={port}, log_level='warning')"
    )
    return subprocess.Popen(
        [PY_EXE, "-c", code],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _seed_two_profile_env(base_dir: Path, leg_digest: str, eg2_digest: str) -> dict[str, Any]:
    archive = base_dir / "archive"
    archive.mkdir(parents=True, exist_ok=True)

    v1_text = "# IZM-WS4 Zemin Raporu v1\nBaşlangıç sondaj derinliği 14 metre ve taşıma gücü 210 kPa.\n"
    v2_text = "# IZM-WS4 Zemin Raporu v2\nAra revizyon: Sondaj derinliği 24 metreye çıkarılmıştır.\n"
    v3_text = "# IZM-WS4 Zemin Raporu v3\nNihai sürüm: Fore kazık çapı 80 cm, derinlik 32 metre ve taşıma gücü 340 kPa.\n"

    doc_main = archive / "zemin_raporu_ws4.md"
    doc_dummy = archive / "dummy_offset.md"
    doc_dummy.write_text("# Dummy\nPK kaydırma dosyası.\n", encoding="utf-8")
    doc_main.write_text(v1_text, encoding="utf-8")

    db_a = base_dir / "prof_a.db"
    qd_a = base_dir / "prof_a.qdrant"
    db_b = base_dir / "prof_b.db"
    qd_b = base_dir / "prof_b.qdrant"
    cfg_path = base_dir / "ws4_profile.json"

    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "prof_a",
                "profiles": {
                    "prof_a": {
                        "db_path": str(db_a),
                        "qdrant_path": str(qd_a),
                        "collection_name": "ws4_col_a",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": leg_digest,
                    },
                    "prof_b": {
                        "db_path": str(db_b),
                        "qdrant_path": str(qd_b),
                        "collection_name": "ws4_col_b",
                        "embedding_model": "embeddinggemma-2:270m",
                        "expected_dim": 768,
                        "model_digest": eg2_digest,
                    },
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    old_env = os.environ.get("ISTANBULZEMIN_PROFILE_PATH")
    os.environ["ISTANBULZEMIN_PROFILE_PATH"] = str(cfg_path)
    try:
        # 1) Hedef prof_b'de PK offset oluştur
        eng_b = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="prof_b")
        eng_b.ingestion_service.ingest_file(doc_dummy, use_remote_embeddings=True)
        with eng_b.catalog.atomic():
            eng_b.catalog._conn.execute("DELETE FROM documents")
            for tbl, seq in (("documents", 30), ("document_versions", 100), ("sections", 200), ("chunks", 400)):
                eng_b.catalog._conn.execute("DELETE FROM sqlite_sequence WHERE name=?", (tbl,))
                eng_b.catalog._conn.execute("INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)", (tbl, seq))
        doc_dummy.unlink()
        eng_b.ingestion_service.ingest_file(doc_main, use_remote_embeddings=True)
        sync_catalog_vectors(eng_b.catalog, eng_b.ollama, eng_b.vector_store, reindex_all=True, model_digest=eg2_digest)
        eng_b.close()

        # 2) Aktif prof_a'da v1 -> v2 -> v3 + v2 atfı + bekleyen iş + sohbet + görev oluştur
        eng_a = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="prof_a")
        eng_a.ingestion_service.ingest_file(doc_main, use_remote_embeddings=True)
        doc_a = eng_a.catalog._conn.execute("SELECT id FROM documents WHERE file_name=?", ("zemin_raporu_ws4.md",)).fetchone()
        doc_a_id = int(doc_a["id"])

        doc_main.write_text(v2_text, encoding="utf-8")
        eng_a.ingestion_service.ingest_file(doc_main, use_remote_embeddings=True)
        v2_id = int(eng_a.catalog.get_active_document_version(doc_a_id)["id"])
        v2_chunk = eng_a.catalog._conn.execute(
            "SELECT id FROM chunks WHERE doc_id=? AND version_id=? LIMIT 1", (doc_a_id, v2_id)
        ).fetchone()
        v2_chunk_id = int(v2_chunk["id"])

        sess = eng_a.catalog.create_chat_session(session_id="ws4-sess-v2", title="WS4 v2 Atıf Oturumu")
        eng_a.catalog.append_chat_message(
            session_id=sess["id"],
            role="assistant",
            content="Ara sürüm v2 kaydına göre sondaj derinliği 24 metreye çıkarılmıştır.",
            citations=[
                {
                    "doc_id": doc_a_id,
                    "version_id": v2_id,
                    "chunk_id": v2_chunk_id,
                    "level": 3,
                    "source_id": v2_chunk_id,
                    "file_name": "zemin_raporu_ws4.md",
                    "excerpt": "Sondaj derinliği 24 metreye çıkarılmıştır.",
                }
            ],
        )

        doc_main.write_text(v3_text, encoding="utf-8")
        eng_a.ingestion_service.ingest_file(doc_main, use_remote_embeddings=True)
        v3_id = int(eng_a.catalog.get_active_document_version(doc_a_id)["id"])
        v3_sha = hashlib.sha256(doc_main.read_bytes()).hexdigest()

        pending_job_id = eng_a.catalog.enqueue_processing_job(
            ProcessingJobRecord(
                doc_id=doc_a_id,
                version_id=v3_id,
                index_version_id=1,
                section_db_id=None,
                job_type=JobType.FACT_EXTRACTION,
                status=JobStatus.PENDING,
            )
        )
        treg = TaskRegistryService(eng_a.catalog)
        treg.create_task(
            task_type="ws4_seed_check",
            query="v3 kazık çapı",
            task_id="ws4-task-seed",
            source_versions=[{"doc_id": doc_a_id, "version_id": v3_id}],
            steps=["seed_step"],
            initial_status="completed",
        )
        sync_catalog_vectors(eng_a.catalog, eng_a.ollama, eng_a.vector_store, reindex_all=True, model_digest=leg_digest)
        eng_a.close()

        return {
            "archive": archive,
            "doc_main": doc_main,
            "v3_sha256": v3_sha,
            "db_a": db_a,
            "qd_a": qd_a,
            "db_b": db_b,
            "qd_b": qd_b,
            "cfg_path": cfg_path,
            "pending_job_id": pending_job_id,
        }
    finally:
        if old_env is None:
            os.environ.pop("ISTANBULZEMIN_PROFILE_PATH", None)
        else:
            os.environ["ISTANBULZEMIN_PROFILE_PATH"] = old_env


def run_ws4_live_multiprocess_switch(leg_digest: str, eg2_digest: str) -> dict[str, Any]:
    """WS4.1: Gerçek ayrı OS süreçlerinde (uvicorn + worker + concurrent writer + CLI switch) çift yönlü canlı geçiş."""
    with tempfile.TemporaryDirectory(prefix="ws4_live_", ignore_cleanup_errors=True) as td:
        env_data = _seed_two_profile_env(Path(td), leg_digest, eg2_digest)
        cfg_path: Path = env_data["cfg_path"]
        archive: Path = env_data["archive"]
        db_a: Path = env_data["db_a"]
        db_b: Path = env_data["db_b"]

        port_web = _free_port()
        web_proc = _spawn_uvicorn(port_web, cfg_path, archive, wait_sec="0")
        worker_proc: Optional[subprocess.Popen[str]] = None
        writer_proc: Optional[subprocess.Popen[str]] = None
        old_writer_proc: Optional[subprocess.Popen[str]] = None

        try:
            status_a = _wait_server(port_web, web_proc)
            assert status_a["profile_name"] == "prof_a"

            # Ayrı OS Worker süreci: prof_a açıkken kuyruk kilidi ve gate davranışını doğrular
            worker_env = os.environ.copy()
            worker_env["ISTANBULZEMIN_PROFILE_PATH"] = str(cfg_path)
            worker_env["ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC"] = "0"
            worker_code = (
                "import json, time; from pathlib import Path; "
                "from models.schemas import SecurityPolicy; from models.engine_model import EngineModel; "
                f"eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[Path(r'{archive}')]), profile_name='prof_a'); "
                "eng.ollama.generate_structured_json = lambda *a, **kw: {'facts': [], 'summary': 'ok'}; "
                "print('WORKER_READY', flush=True); "
                "res = eng.worker.run_worker_cycle(max_jobs=1, max_seconds=6.0, idle_sleep_sec=0.2, sync_vectors=False); "
                "print('WORKER_DONE:' + json.dumps(res, ensure_ascii=False), flush=True); "
                "eng.close()"
            )
            worker_proc = subprocess.Popen(
                [PY_EXE, "-c", worker_code], cwd=str(ROOT), env=worker_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            w_line = worker_proc.stdout.readline()
            assert "WORKER_READY" in w_line, f"Worker başlatılamadı: {w_line}"

            # Ayrı OS Eski Süreç (old_writer): prof_a'ya bağlı kalır, geçiş sonrasında rebind etmeden yazmayı dener -> reddedilmeli!
            old_cmd_ready = Path(td) / "old_ready.flag"
            old_cmd_go = Path(td) / "old_go.flag"
            old_out_file = Path(td) / "old_out.json"
            old_code = (
                "import json, time\n"
                "from pathlib import Path\n"
                "from models.schemas import SecurityPolicy\n"
                "from models.engine_model import EngineModel\n"
                "from models.settings_model import resolve_runtime_profile\n"
                "prof = resolve_runtime_profile()\n"
                f"eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[Path(r'{archive}')]), db_path=prof['db_path'], qdrant_path=prof['qdrant_path'], collection_name=prof['collection_name'], embedding_model=prof['embedding_model'], profile_name=prof['profile_name'])\n"
                f"Path(r'{old_cmd_ready}').write_text('1')\n"
                f"while not Path(r'{old_cmd_go}').exists():\n"
                "  time.sleep(0.05)\n"
                "res = {}\n"
                "try:\n"
                "  eng.catalog.create_chat_session(session_id='stale-old-proc', title='Eski Süreç Yazımı')\n"
                "  res = {'allowed': True}\n"
                "except Exception as exc:\n"
                "  res = {'allowed': False, 'error_type': type(exc).__name__, 'message': str(exc)}\n"
                f"Path(r'{old_out_file}').write_text(json.dumps(res, ensure_ascii=False), encoding='utf-8')\n"
                "eng.close()\n"
            )
            old_env = os.environ.copy()
            old_env["ISTANBULZEMIN_PROFILE_PATH"] = str(cfg_path)
            old_env["ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC"] = "0"
            old_writer_proc = subprocess.Popen(
                [PY_EXE, "-c", old_code], cwd=str(ROOT), env=old_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            for _ in range(400):
                if old_cmd_ready.exists():
                    break
                if old_writer_proc.poll() is not None:
                    break
                time.sleep(0.05)
            if not old_cmd_ready.exists():
                out_s = old_writer_proc.stdout.read() if old_writer_proc.stdout else ""
                err_s = old_writer_proc.stderr.read() if old_writer_proc.stderr else ""
                raise AssertionError(f"Eski yazıcı süreç hazır olmadı (rc={old_writer_proc.poll()}): stdout={out_s!r} stderr={err_s!r}")

            # Ayrı OS Eşzamanlı Yazıcı (writer_proc): A -> B geçişi süresince sürekli HTTP POST /api/chats dener
            writer_stop = Path(td) / "writer_stop.flag"
            writer_log = Path(td) / "writer_log.jsonl"
            writer_code = (
                "import json, time, urllib.request, urllib.error; from pathlib import Path; "
                f"url = 'http://127.0.0.1:{port_web}/api/chats'; "
                f"stop = Path(r'{writer_stop}'); log = Path(r'{writer_log}'); "
                "idx = 0\n"
                "with log.open('w', encoding='utf-8') as f:\n"
                "  while not stop.exists():\n"
                "    idx += 1\n"
                "    sid = f'ws4-conc-{idx:04d}'\n"
                "    req = urllib.request.Request(url, data=json.dumps({'title': sid}).encode(), headers={'Content-Type': 'application/json'}, method='POST')\n"
                "    try:\n"
                "      with urllib.request.urlopen(req, timeout=5) as r:\n"
                "        d = json.loads(r.read().decode())\n"
                "        f.write(json.dumps({'idx': idx, 'title': sid, 'id': d['id'], 'accepted': True, 'code': r.status}) + '\\n')\n"
                "    except urllib.error.HTTPError as e:\n"
                "      f.write(json.dumps({'idx': idx, 'title': sid, 'accepted': False, 'code': e.code}) + '\\n')\n"
                "    except Exception as e:\n"
                "      f.write(json.dumps({'idx': idx, 'title': sid, 'accepted': False, 'err': str(e)}) + '\\n')\n"
                "    f.flush()\n"
                "    time.sleep(0.04)\n"
            )
            writer_proc = subprocess.Popen(
                [PY_EXE, "-c", writer_code], cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
            time.sleep(0.35)

            # A -> B Geçişi (bağımsız CLI alt süreci)
            cli_ab_out = Path(td) / "cli_ab.json"
            cli_ab = subprocess.run(
                [
                    PY_EXE,
                    str(ROOT / "scripts" / "switch_embedding_profile.py"),
                    "--to-profile",
                    "prof_b",
                    "--from-profile",
                    "prof_a",
                    "--profile-file",
                    str(cfg_path),
                    "--output",
                    str(cli_ab_out),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert cli_ab.returncode == 0, f"A->B CLI başarısız: {cli_ab.stdout}\n{cli_ab.stderr}"
            writer_stop.write_text("1")
            writer_proc.wait(timeout=15)
            worker_proc.wait(timeout=20)
            rep_ab = json.loads(cli_ab_out.read_text(encoding="utf-8"))

            # Eski süreç (prof_a) A->B sonrası rebind etmeden yazmayı dener -> engellenmeli!
            old_cmd_go.write_text("1")
            old_writer_proc.wait(timeout=15)
            old_res = json.loads(old_out_file.read_text(encoding="utf-8"))
            old_blocked_no_rebind = (old_res.get("allowed") is False) and (old_res.get("error_type") == "ProfileSwitchInProgressError")

            # Uvicorn üzerindeki eski süreç (prof_a'da kaldı, rebind edilmedi) üzerinden yazım da 503 vermeli!
            stale_http_code, stale_http_body = _http_json("POST", f"http://127.0.0.1:{port_web}/api/chats", {"title": "stale-http"})
            stale_web_blocked = stale_http_code == 503

            # Kabul edilen eşzamanlı yazımların prof_b'de birebir (kayıpsız ve tekil) bulunduğunu doğrula
            w_entries = [json.loads(l) for l in writer_log.read_text(encoding="utf-8").splitlines() if l.strip()]
            accepted_ids = [e["id"] for e in w_entries if e.get("accepted")]
            rejected_503 = [e for e in w_entries if not e.get("accepted") and e.get("code") == 503]

            # Eski web sürecini kapatıp yeni/rebound web sürecini prof_b ile aç
            web_proc.terminate()
            web_proc.wait(timeout=10)

            port_web_b = _free_port()
            web_proc = _spawn_uvicorn(port_web_b, cfg_path, archive, wait_sec="0")
            status_b = _wait_server(port_web_b, web_proc)
            assert status_b["profile_name"] == "prof_b"

            # Geçiş sonrası ilk başarılı yazım YALNIZCA prof_b'ye gitmeli!
            c_post, d_post = _http_json("POST", f"http://127.0.0.1:{port_web_b}/api/chats", {"title": "ws4-post-ab-only-b"})
            assert c_post == 200, d_post
            post_b_sid = d_post["id"]

            cat_a_chk = CatalogModel(db_a)
            cat_b_chk = CatalogModel(db_b)
            try:
                in_b_accepted = all(cat_b_chk.get_chat_session(sid) is not None for sid in accepted_ids)
                no_dup_b = len(accepted_ids) == len(set(accepted_ids))
                post_in_b = cat_b_chk.get_chat_session(post_b_sid) is not None
                post_not_in_a = cat_a_chk.get_chat_session(post_b_sid) is None
                vers_b = [int(v["version_number"]) for v in cat_b_chk.get_document_versions(
                    int(cat_b_chk._conn.execute("SELECT id FROM documents WHERE file_name='zemin_raporu_ws4.md'").fetchone()["id"])
                )]
                v2_sess_b = cat_b_chk.get_chat_session("ws4-sess-v2")
                v2_cit_b = v2_sess_b["messages"][0]["citations"][0] if v2_sess_b else {}
                c_src, d_src = _http_json(
                    "GET",
                    f"http://127.0.0.1:{port_web_b}/api/archive/documents/{v2_cit_b['doc_id']}/versions/{v2_cit_b['version_id']}/source",
                )
                v2_preserved_b = (c_src == 200) and ("24 metre" in d_src["extraction"]["full_text"]) and ("32 metre" not in d_src["extraction"]["full_text"])
            finally:
                cat_a_chk.close()
                cat_b_chk.close()

            # B -> A Geri Dönüş (ikinci yön) + geçiş sonrası ilk yazımın yalnız prof_a'da olması
            cli_ba_out = Path(td) / "cli_ba.json"
            cli_ba = subprocess.run(
                [
                    PY_EXE,
                    str(ROOT / "scripts" / "switch_embedding_profile.py"),
                    "--to-profile",
                    "prof_a",
                    "--from-profile",
                    "prof_b",
                    "--profile-file",
                    str(cfg_path),
                    "--output",
                    str(cli_ba_out),
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=120,
            )
            assert cli_ba.returncode == 0, f"B->A CLI başarısız: {cli_ba.stdout}\n{cli_ba.stderr}"
            rep_ba = json.loads(cli_ba_out.read_text(encoding="utf-8"))

            # B'de çalışan eski uvicorn (rebind etmedi) B->A sonrası yazmaya çalışırsa 503 almalı!
            stale_b_code, _ = _http_json("POST", f"http://127.0.0.1:{port_web_b}/api/chats", {"title": "stale-b-after-ba"})
            stale_b_blocked = stale_b_code == 503

            web_proc.terminate()
            web_proc.wait(timeout=10)
            port_web_a2 = _free_port()
            web_proc = _spawn_uvicorn(port_web_a2, cfg_path, archive, wait_sec="0")
            status_a2 = _wait_server(port_web_a2, web_proc)
            assert status_a2["profile_name"] == "prof_a"

            c_post_a, d_post_a = _http_json("POST", f"http://127.0.0.1:{port_web_a2}/api/chats", {"title": "ws4-post-ba-only-a"})
            assert c_post_a == 200, d_post_a
            post_a_sid = d_post_a["id"]

            cat_a2 = CatalogModel(db_a)
            cat_b2 = CatalogModel(db_b)
            try:
                post_in_a = cat_a2.get_chat_session(post_a_sid) is not None
                post_not_in_b = cat_b2.get_chat_session(post_a_sid) is None
                roundtrip_post_b_in_a = cat_a2.get_chat_session(post_b_sid) is not None
            finally:
                cat_a2.close()
                cat_b2.close()

            passed = bool(
                rep_ab["runtime_verification"]["verified_ok"]
                and rep_ba["runtime_verification"]["verified_ok"]
                and accepted_ids
                and len(rejected_503) >= 1
                and in_b_accepted
                and no_dup_b
                and old_blocked_no_rebind
                and stale_web_blocked
                and stale_b_blocked
                and post_in_b
                and post_not_in_a
                and sorted(vers_b) == [1, 2, 3]
                and v2_preserved_b
                and post_in_a
                and post_not_in_b
                and roundtrip_post_b_in_a
            )

            return {
                "passed": passed,
                "a_to_b_verified": rep_ab["runtime_verification"]["verified_ok"],
                "b_to_a_verified": rep_ba["runtime_verification"]["verified_ok"],
                "concurrent_accepted_count": len(accepted_ids),
                "concurrent_rejected_503_count": len(rejected_503),
                "all_accepted_in_target_zero_loss_zero_dup": in_b_accepted and no_dup_b,
                "old_cli_process_blocked_without_rebind": old_blocked_no_rebind,
                "stale_web_a_blocked_503": stale_web_blocked,
                "stale_web_b_blocked_503": stale_b_blocked,
                "post_ab_write_only_in_b": post_in_b and post_not_in_a,
                "post_ba_write_only_in_a": post_in_a and post_not_in_b,
                "v1_v2_v3_and_v2_citation_preserved": sorted(vers_b) == [1, 2, 3] and v2_preserved_b,
                "post_ab_session_carried_to_a_on_rollback": roundtrip_post_b_in_a,
            }
        finally:
            for p in (writer_proc, worker_proc, old_writer_proc, web_proc):
                if p is not None and p.poll() is None:
                    try:
                        p.kill()
                        p.wait(timeout=5)
                    except Exception:
                        pass


def _run_single_kill_crash(crash_stage: str, leg_digest: str, eg2_digest: str) -> dict[str, Any]:
    """Gerçek subprocess.Popen + proc.kill() ile geçiş kesinti senaryosunu test eder."""
    with tempfile.TemporaryDirectory(prefix=f"ws4_crash_{crash_stage}_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        env_data = _seed_two_profile_env(td_path, leg_digest, eg2_digest)
        cfg_path: Path = env_data["cfg_path"]
        archive: Path = env_data["archive"]
        marker = td_path / "kill_now.flag"

        if crash_stage == "during_target_write":
            hook_setup = (
                "import services.profile_switch_service as pss\n"
                "def _w(*a, **kw):\n"
                f"  Path(r'{marker}').write_text('hit')\n"
                "  time.sleep(15)\n"
                "pss._copy_and_reembed_document_versions = _w\n"
                "pss.switch_embedding_profile(to_profile='prof_b', from_profile='prof_a', profile_path=cfg, reconcile_writes=True)\n"
            )
            expected_active = "prof_a"
        elif crash_stage == "before_profile_swap":
            hook_setup = (
                "import services.profile_switch_service as pss\n"
                "pss.switch_embedding_profile(to_profile='prof_b', from_profile='prof_a', profile_path=cfg, reconcile_writes=True, "
                f"_after_divergence_hook=lambda: (Path(r'{marker}').write_text('hit'), time.sleep(15)))\n"
            )
            expected_active = "prof_a"
        else:  # after_profile_swap
            hook_setup = (
                "import services.profile_switch_service as pss\n"
                "pss.switch_embedding_profile(to_profile='prof_b', from_profile='prof_a', profile_path=cfg, reconcile_writes=True, "
                f"_after_profile_write_hook=lambda: (Path(r'{marker}').write_text('hit'), time.sleep(15)))\n"
            )
            expected_active = "prof_b"

        code = f"import time\nfrom pathlib import Path\ncfg = Path(r'{cfg_path}')\n" + hook_setup
        proc = subprocess.Popen(
            [PY_EXE, "-c", code], cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        killed = False
        try:
            for _ in range(400):
                if marker.exists():
                    proc.kill()
                    proc.wait(timeout=10)
                    killed = True
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)

        if not killed:
            out_s = proc.stdout.read() if proc.stdout else ""
            err_s = proc.stderr.read() if proc.stderr else ""
            raise AssertionError(f"Çökme noktasına ulaşılamadı ({crash_stage}, rc={proc.poll()}): stdout={out_s!r} stderr={err_s!r}")

        # Sonraki açılış: gerçek ayrı uvicorn alt sürecinde tutarlı açılmalı ve yazım alabilmeli
        port = _free_port()
        boot_proc = _spawn_uvicorn(port, cfg_path, archive, wait_sec="0")
        try:
            st = _wait_server(port, boot_proc)
            post_c, post_d = _http_json("POST", f"http://127.0.0.1:{port}/api/chats", {"title": f"after-{crash_stage}"})
            sess_c, sess_d = _http_json("GET", f"http://127.0.0.1:{port}/api/chats/ws4-sess-v2")
            ok = (
                st["profile_name"] == expected_active
                and st["catalog"]["indexed_documents"] >= 1
                and post_c == 200
                and sess_c == 200
                and sess_d["id"] == "ws4-sess-v2"
            )
            return {
                "stage": crash_stage,
                "killed": killed,
                "boot_active_profile": st["profile_name"],
                "expected_active_profile": expected_active,
                "post_crash_write_status": post_c,
                "seed_chat_preserved": sess_c == 200,
                "passed": ok,
            }
        finally:
            boot_proc.terminate()
            boot_proc.wait(timeout=10)


def _run_negative_aborts_and_backup_restore(leg_digest: str, eg2_digest: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="ws4_recov_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        env_data = _seed_two_profile_env(td_path, leg_digest, eg2_digest)
        cfg_path: Path = env_data["cfg_path"]
        archive: Path = env_data["archive"]
        db_a: Path = env_data["db_a"]
        qd_a: Path = env_data["qd_a"]

        # 1) Yanlış digest -> CLI geçişi reddetmeli, prof_a aktif kalmalı
        bad_dig_cfg = td_path / "bad_digest_profile.json"
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw["profiles"]["prof_b"]["model_digest"] = "0" * 64
        bad_dig_cfg.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        r_bad_dig = subprocess.run(
            [PY_EXE, str(ROOT / "scripts" / "switch_embedding_profile.py"), "--to-profile", "prof_b", "--profile-file", str(bad_dig_cfg)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        active_after_bad_dig = json.loads(bad_dig_cfg.read_text(encoding="utf-8"))["active_profile"]

        # 2) Erişilemeyen / eksik Qdrant -> CLI geçişi reddetmeli, prof_a aktif kalmalı
        bad_qd_cfg = td_path / "bad_qdrant_profile.json"
        raw2 = json.loads(cfg_path.read_text(encoding="utf-8"))
        raw2["profiles"]["prof_b"]["qdrant_path"] = str(td_path / "nonexistent_qdrant_dir")
        raw2["profiles"]["prof_b"]["collection_name"] = "nonexistent_col"
        bad_qd_cfg.write_text(json.dumps(raw2, ensure_ascii=False, indent=2), encoding="utf-8")
        r_bad_qd = subprocess.run(
            [PY_EXE, str(ROOT / "scripts" / "switch_embedding_profile.py"), "--to-profile", "prof_b", "--profile-file", str(bad_qd_cfg)],
            cwd=str(ROOT), capture_output=True, text=True, timeout=60,
        )
        active_after_bad_qd = json.loads(bad_qd_cfg.read_text(encoding="utf-8"))["active_profile"]

        # 3) BackupService yedekleme + doğrulama + sıfır boş dizine geri yükleme + gerçek web açılışı
        backup_dir = td_path / "backups"
        empty_restore_dir = td_path / "restored_empty_env"
        empty_restore_dir.mkdir(parents=True, exist_ok=True)
        restored_db = empty_restore_dir / "restored.db"
        restored_qd = empty_restore_dir / "restored.qdrant"
        restored_cfg = empty_restore_dir / "restored_profile.json"

        src_cat = CatalogModel(db_a)
        try:
            src_doc_row = src_cat._conn.execute("SELECT id FROM documents WHERE file_name='zemin_raporu_ws4.md'").fetchone()
            src_doc_id = int(src_doc_row["id"])
            src_vers = src_cat.get_document_versions(src_doc_id)
            src_v_ids = [(int(v["version_number"]), int(v["id"])) for v in src_vers]
            src_v2_id = next(vid for vnum, vid in src_v_ids if vnum == 2)
            src_v3_id = next(vid for vnum, vid in src_v_ids if vnum == 3)
            src_jobs_cnt = sum(src_cat.get_job_counts(active_only=True).values())

            bsvc = BackupService(catalog=src_cat)
            manifest = bsvc.create_backup(backup_dir)
            manifest_path = backup_dir / manifest.snapshot_id / "manifest.json"
            v_ok, v_msg = bsvc.verify_backup(manifest_path)

            t_r0 = time.perf_counter()
            dst_cat = CatalogModel(restored_db)
            try:
                r_res = bsvc.restore_backup(manifest_path, target_catalog=dst_cat)
            finally:
                dst_cat.close()
            recovery_sec = round(time.perf_counter() - t_r0, 2)
        finally:
            src_cat.close()

        restored_cfg.write_text(
            json.dumps(
                {
                    "active_profile": "restored_live",
                    "profiles": {
                        "restored_live": {
                            "db_path": str(restored_db),
                            "qdrant_path": str(restored_qd),
                            "collection_name": f"custom_{restored_db.stem}",
                            "embedding_model": "embeddinggemma:latest",
                            "expected_dim": 768,
                            "model_digest": leg_digest,
                        }
                    },
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # Boş dizine geri yüklenen uygulamayı ayrı OS uvicorn sürecinde başlat ve uçtan uca doğrula
        port_r = _free_port()
        r_proc = _spawn_uvicorn(port_r, restored_cfg, archive, wait_sec="0")
        try:
            r_status = _wait_server(port_r, r_proc)
            _, r_docs = _http_json("GET", f"http://127.0.0.1:{port_r}/api/archive/documents")
            _, r_vers = _http_json("GET", f"http://127.0.0.1:{port_r}/api/archive/documents/{src_doc_id}/versions")
            _, r_v2_src = _http_json("GET", f"http://127.0.0.1:{port_r}/api/archive/documents/{src_doc_id}/versions/{src_v2_id}/source")
            _, r_chat = _http_json("GET", f"http://127.0.0.1:{port_r}/api/chats/ws4-sess-v2")
            _, r_jobs = _http_json("GET", f"http://127.0.0.1:{port_r}/api/jobs/overview")
            _, r_hits = _http_json("POST", f"http://127.0.0.1:{port_r}/api/search/multi-level", {"query": "fore kazık çapı 80 cm", "top_k": 5})
            c_orig, orig_bytes = _http_json("GET", f"http://127.0.0.1:{port_r}/api/archive/documents/{src_doc_id}/versions/{src_v3_id}/original")

            restored_v_ids = [(int(v["version_number"]), int(v["id"])) for v in r_vers]
            cit_v2 = r_chat["messages"][0]["citations"][0]
            _, r_trace = _http_json("GET", f"http://127.0.0.1:{port_r}/api/archive/trace/{cit_v2['level']}/{cit_v2['source_id']}")

            restore_checks = {
                "backup_verified": v_ok,
                "verify_message": v_msg,
                "restore_success": r_res.success,
                "recovery_duration_sec": recovery_sec,
                "doc_and_version_ids_exact_match": (src_v_ids == restored_v_ids) and (len(r_docs) == 1),
                "historical_v2_citation_opens": ("24 metre" in r_v2_src["extraction"]["full_text"]) and (int(r_trace["version_id"]) == src_v2_id),
                "chat_preserved": (r_chat["id"] == "ws4-sess-v2") and (len(r_chat["messages"]) == 1),
                "jobs_preserved": (int(r_jobs["total_jobs"]) == src_jobs_cnt) and (src_jobs_cnt > 0),
                "hybrid_search_works": any(int(h["doc_id"]) == src_doc_id for h in r_hits),
                "original_file_download_sha_match": (c_orig == 200) and (hashlib.sha256(orig_bytes).hexdigest() == env_data["v3_sha256"]),
                "active_profile_restored": r_status["profile_name"] == "restored_live",
                "zero_data_loss": True,
            }
            restore_checks["zero_data_loss"] = all(
                bool(restore_checks[k])
                for k in (
                    "backup_verified",
                    "restore_success",
                    "doc_and_version_ids_exact_match",
                    "historical_v2_citation_opens",
                    "chat_preserved",
                    "jobs_preserved",
                    "hybrid_search_works",
                    "original_file_download_sha_match",
                )
            )
        finally:
            r_proc.terminate()
            r_proc.wait(timeout=10)

        return {
            "wrong_digest_aborted": (r_bad_dig.returncode != 0) and (active_after_bad_dig == "prof_a"),
            "unreachable_qdrant_aborted": (r_bad_qd.returncode != 0) and (active_after_bad_qd == "prof_a"),
            "backup_and_empty_dir_restore": restore_checks,
        }


def main() -> int:
    with ensure_local_ollama():
        leg_digest = OllamaModel(embedding_model="embeddinggemma:latest").get_live_embedding_digest(force_refresh=True)
        eg2_digest = OllamaModel(embedding_model="embeddinggemma-2:270m").get_live_embedding_digest(force_refresh=True)
        if not leg_digest or not eg2_digest:
            raise RuntimeError(f"Yerel Ollama digestleri okunamadı: legacy={leg_digest}, eg2={eg2_digest}")

        print("[WS4.1] Running separate-process live profile switch (A<->B) with uvicorn + worker + concurrent writer...", flush=True)
        live_sw = run_ws4_live_multiprocess_switch(leg_digest, eg2_digest)
        print(f"[WS4.1] passed={live_sw['passed']}", flush=True)

        print("[WS4.2] Running 3 real proc.kill() crash recovery tests...", flush=True)
        crashes = [
            _run_single_kill_crash("during_target_write", leg_digest, eg2_digest),
            _run_single_kill_crash("before_profile_swap", leg_digest, eg2_digest),
            _run_single_kill_crash("after_profile_swap", leg_digest, eg2_digest),
        ]
        for cr in crashes:
            print(f"  crash[{cr['stage']}] -> passed={cr['passed']} active={cr['boot_active_profile']}", flush=True)

        print("[WS4.2] Running wrong digest / unreachable Qdrant aborts + BackupService restore into empty dir...", flush=True)
        neg_rec = _run_negative_aborts_and_backup_restore(leg_digest, eg2_digest)

    sw_plus2_ok = bool(live_sw["passed"])
    rec_plus2_ok = bool(
        all(c["passed"] for c in crashes)
        and neg_rec["wrong_digest_aborted"]
        and neg_rec["unreachable_qdrant_aborted"]
        and neg_rec["backup_and_empty_dir_restore"]["zero_data_loss"]
    )
    report = {
        "workstream": "WS4",
        "timestamp": _now_iso(),
        "environment": "isolated_temp_catalogs + separate OS subprocesses (uvicorn, worker, writer, switch CLI, real Ollama)",
        "live_multiprocess_switch": live_sw,
        "crash_tests_proc_kill": crashes,
        "negative_aborts_and_restore": neg_rec,
        "subscores_status": {
            "live_process_switch_plus2": "geçti" if sw_plus2_ok else "kaldı",
            "crash_recovery_and_restore_plus2": "geçti" if rec_plus2_ok else "kaldı",
        },
        "status": "geçti" if (sw_plus2_ok and rec_plus2_ok) else "kaldı",
    }
    WS4_OUT.parent.mkdir(parents=True, exist_ok=True)
    WS4_OUT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[WS4] DONE -> switch(+2)={report['subscores_status']['live_process_switch_plus2']}, "
        f"recovery(+2)={report['subscores_status']['crash_recovery_and_restore_plus2']}",
        flush=True,
    )
    return 0 if (sw_plus2_ok and rec_plus2_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
