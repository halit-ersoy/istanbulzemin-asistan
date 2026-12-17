"""Gecikme azaltma, önbellekleme, FTS5/Qdrant hızlandırma, .xls önizleme ve basit sohbet hızlı yolu testleri."""

from __future__ import annotations

import json
import struct
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

import pytest

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.provider_model import ProviderModel
from models.schemas import (
    ConfidentialityLevel,
    ExtractedChunk,
    FileCategory,
    FileHealthStatus,
    FileInventoryRecord,
    SecurityPolicy,
)
from services.archive_review_service import byte_count, compact_history
from services.chat_attachment_service import ChatAttachmentService
from services.python_executor_service import PythonExecutorService
from services.retrieval_service import RetrievalService
from tests.test_multi_person_profile_010 import _DummyProvider, _build_temp_app, _seed_text_doc


def _seed_doc(
    catalog: CatalogModel,
    base_dir: Path,
    file_name: str,
    text: str,
    sha_tag: str,
) -> int:
    fpath = base_dir / file_name
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(text, encoding="utf-8")
    rec = FileInventoryRecord(
        path=str(fpath),
        name=file_name,
        extension=".md",
        category=FileCategory.TEXT,
        size_bytes=fpath.stat().st_size,
        modified_at="2026-06-01T10:00:00Z",
        sha256=f"sha-{sha_tag}",
        health_status=FileHealthStatus.HEALTHY,
        confidentiality=ConfidentialityLevel.INTERNAL,
        page_or_sheet_count=1,
    )
    chunk = ExtractedChunk(
        chunk_index=0,
        text=text,
        char_start=0,
        char_end=len(text),
        page_number=1,
        section_title="Bölüm 1",
    )
    return catalog.upsert_document(rec, [chunk], [])


def _build_minimal_biff8_xls(sheet_names: list[str]) -> bytes:
    """Saf Python ile xlrd ve OLE2/BIFF ayrıştırıcılarıyla uyumlu geçerli bir BIFF8 .xls dosyası üretir."""
    def _rec(rec_id: int, payload: bytes) -> bytes:
        return struct.pack("<HH", rec_id, len(payload)) + payload

    bof_global = _rec(0x0809, struct.pack("<HHHHHHHH", 0x0600, 0x0005, 0x0DBB, 0x07CC, 0, 0, 0, 0))
    codepage = _rec(0x0042, struct.pack("<H", 0x04B0))
    eof_rec = _rec(0x000A, b"")

    sheet_substreams: list[bytes] = []
    for _ in range(len(sheet_names)):
        s_bof = _rec(0x0809, struct.pack("<HHHHHHHH", 0x0600, 0x0010, 0x0DBB, 0x07CC, 0, 0, 0, 0))
        s_dim = _rec(0x0200, struct.pack("<IIHHH", 0, 0, 0, 0, 0))
        sheet_substreams.append(s_bof + s_dim + eof_rec)

    # BOUNDSHEET ofsetlerini hesaplamak için önce sabit yer tutucu boyutu kullan
    bs_placeholders = b"".join(
        _rec(0x0085, struct.pack("<IBBB", 0, 0, 0, len(name.encode("ascii"))) + struct.pack("<B", 0) + name.encode("ascii"))
        for name in sheet_names
    )
    globals_len = len(bof_global) + len(codepage) + len(bs_placeholders) + len(eof_rec)

    bs_records = bytearray()
    cur_off = globals_len
    for name, sub in zip(sheet_names, sheet_substreams):
        name_b = name.encode("ascii")
        bs_payload = struct.pack("<IBBBB", cur_off, 0, 0, len(name_b), 0) + name_b
        bs_records.extend(_rec(0x0085, bs_payload))
        cur_off += len(sub)

    wb_stream = bof_global + codepage + bytes(bs_records) + eof_rec + b"".join(sheet_substreams)
    wb_size = len(wb_stream)
    # Mini-stream sınırının (4096) üzerinde tutmak için en az 4096 bayta hizala
    padded_wb_len = max(4096, ((wb_size + 511) // 512) * 512)
    wb_padded = wb_stream.ljust(padded_wb_len, b"\x00")
    wb_sectors = padded_wb_len // 512

    # OLE2 Header (512B): Sector 0 = FAT, Sector 1 = Directory, Sectors 2.. = Workbook
    header = bytearray(512)
    header[0:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHH", header, 24, 0x003E, 0x0003, 0xFFFE, 9)
    struct.pack_into("<H", header, 32, 6)
    struct.pack_into("<IIIIII", header, 44, 1, 1, 0, 4096, 0xFFFFFFFE, 0)
    struct.pack_into("<II", header, 68, 0xFFFFFFFE, 0)
    difat = [0xFFFFFFFF] * 109
    difat[0] = 0
    struct.pack_into("<109I", header, 76, *difat)

    fat = [0xFFFFFFFF] * 128
    fat[0] = 0xFFFFFFFD  # FATSECT
    fat[1] = 0xFFFFFFFE  # Directory end
    for i in range(wb_sectors):
        sec_idx = 2 + i
        fat[sec_idx] = (sec_idx + 1) if (i + 1 < wb_sectors) else 0xFFFFFFFE
    fat_sec = struct.pack("<128I", *fat)

    dir_sec = bytearray(512)
    # Entry 0: Root Entry
    root_name = "Root Entry".encode("utf-16-le") + b"\x00\x00"
    dir_sec[0:len(root_name)] = root_name
    struct.pack_into("<HBBiii", dir_sec, 64, len(root_name), 5, 1, -1, -1, 1)
    struct.pack_into("<II", dir_sec, 116, 0xFFFFFFFE, 0)
    # Entry 1: Workbook
    wb_name = "Workbook".encode("utf-16-le") + b"\x00\x00"
    dir_sec[128:128 + len(wb_name)] = wb_name
    struct.pack_into("<HBBiii", dir_sec, 128 + 64, len(wb_name), 2, 1, -1, -1, -1)
    struct.pack_into("<II", dir_sec, 128 + 116, 2, wb_size)
    # Entries 2..3: empty
    for idx in (2, 3):
        struct.pack_into("<iii", dir_sec, idx * 128 + 68, -1, -1, -1)

    return bytes(header) + fat_sec + bytes(dir_sec) + wb_padded


def _build_local_wheel(wheelhouse: Path, dist_name: str = "iz_cache_pkg", import_name: str = "iz_cache_mod") -> Path:
    wheelhouse.mkdir(parents=True, exist_ok=True)
    version = "0.1.0"
    dist_info = f"{dist_name}-{version}.dist-info"
    wheel_path = wheelhouse / f"{dist_name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{import_name}/__init__.py", "VALUE = 'iz_ok'\n")
        zf.writestr(
            f"{dist_info}/METADATA",
            f"Metadata-Version: 2.1\nName: {dist_name.replace('_', '-')}\nVersion: {version}\n",
        )
        zf.writestr(f"{dist_info}/WHEEL", "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        zf.writestr(
            f"{dist_info}/RECORD",
            f"{import_name}/__init__.py,,\n{dist_info}/METADATA,,\n{dist_info}/WHEEL,,\n{dist_info}/RECORD,,\n",
        )
    return wheel_path


def test_query_embedding_cache_works_for_all_models_and_extended_ttl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    embed_calls: list[tuple[str, str]] = []

    def _fake_embed_texts(
        self: OllamaModel,
        texts: list[str],
        use_remote_if_available: bool = True,
        batch_size: int = 64,
        input_role: str = "document",
        titles: Any = None,
        cancel_check: Any = None,
    ) -> tuple[list[list[float]], str]:
        embed_calls.append((str(input_role), str(texts[0])))
        return [[0.25, 0.5, 0.75] for _ in texts], self.embedding_model

    monkeypatch.setattr(OllamaModel, "embed_texts", _fake_embed_texts)

    fake_clock = {"t": 1000.0}
    monkeypatch.setattr("models.ollama_model.time.monotonic", lambda: fake_clock["t"])

    # EmbeddingGemma2 olmayan modelde bile EngineModel.search_vector input_role="query" ile önbelleği kullanmalı
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[tmp_path]),
        db_path=tmp_path / "embed_cache.db",
        embedding_model="nomic-embed-text",
    )
    try:
        engine.search_vector("Beykoz jetgrout raporu", top_k=5)
        fake_clock["t"] += 600.0  # 10 dakika (eski 30 sn TTL'nin çok üzerinde)
        engine.search_vector("Beykoz jetgrout raporu", top_k=5)
        assert len(embed_calls) == 1
        assert embed_calls[0][0] == "query"
    finally:
        engine.close()


def test_hybrid_search_skips_vector_on_high_conf_fts5_and_caches_results(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "archive"
    archive.mkdir()
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "hybrid_cache.db",
    )
    try:
        for i in range(4):
            _seed_doc(
                engine.catalog,
                archive,
                f"Ayazaga_IGB_Motorin_{i}.md",
                f"Ayazağa İGB motorin faturası kaydı #{i}: toplam 125.000 TL.",
                sha_tag=f"ayz-{i}",
            )

        vec_calls = {"n": 0}
        orig_search_vector = EngineModel.search_vector

        def _spy_vec(self: EngineModel, query: str, *args: Any, **kwargs: Any):
            vec_calls["n"] += 1
            return orig_search_vector(self, query, *args, **kwargs)

        monkeypatch.setattr(EngineModel, "search_vector", _spy_vec)

        hits1 = engine.search_hybrid_rrf("Ayazağa İGB motorin", top_k=3)
        assert len(hits1) == 3
        assert vec_calls["n"] == 0

        fts_calls = {"n": 0}
        orig_fts = CatalogModel.search_fts5

        def _spy_fts(self: CatalogModel, query: str, *args: Any, **kwargs: Any):
            fts_calls["n"] += 1
            return orig_fts(self, query, *args, **kwargs)

        monkeypatch.setattr(CatalogModel, "search_fts5", _spy_fts)

        hits_a = engine.search_hybrid_rrf("Ayazağa İGB motorin", top_k=4)
        hits_b = engine.search_hybrid_rrf("Ayazağa İGB motorin", top_k=4)
        assert len(hits_a) == 4
        assert [h.doc_id for h in hits_a] == [h.doc_id for h in hits_b]
        assert fts_calls["n"] == 1

        # Yeni belge eklendiğinde önbellek otomatik geçersizleşmeli
        doc5 = _seed_doc(
            engine.catalog,
            archive,
            "Ayazaga_IGB_Motorin_Yeni.md",
            "Ayazağa İGB motorin güncel zeyilname tutarı 250.000 TL.",
            sha_tag="ayz-new",
        )
        hits_c = engine.search_hybrid_rrf("Ayazağa İGB motorin", top_k=6)
        assert fts_calls["n"] == 2
        assert any(h.doc_id == doc5 for h in hits_c)
    finally:
        engine.close()


def test_search_fts5_skips_redundant_or_when_and_is_sufficient(tmp_path: Path) -> None:
    catalog = CatalogModel(db_path=tmp_path / "fts_opt.db")
    try:
        for i in range(5):
            _seed_doc(
                catalog,
                tmp_path,
                f"Talu_Tekstil_{i}.md",
                f"Talu Tekstil şantiyesi beton döküm raporu #{i}.",
                sha_tag=f"talu-{i}",
            )

        sql_traces: list[str] = []
        catalog._conn.set_trace_callback(sql_traces.append)
        hits = catalog.search_fts5("Talu Tekstil", top_k=3)
        catalog._conn.set_trace_callback(None)

        assert len(hits) == 3
        fts_match_queries = [s for s in sql_traces if "chunks_fts MATCH" in s]
        assert len(fts_match_queries) == 1
    finally:
        catalog.close()


def test_qdrant_searchable_hits_limits_retries_to_two_and_narrows_fetch() -> None:
    search_limits: list[int] = []

    class _FakeVectorStore:
        enabled = True

        def search(self, query_vector: list[float], *, level: int, limit: int, **kwargs: Any) -> list[dict[str, Any]]:
            search_limits.append(int(limit))
            return [
                {"record_id": i + 1, "doc_id": i + 1, "version_id": 1, "score": 0.9}
                for i in range(limit)
            ]

    class _FakeCatalog:
        def get_searchable_document_version_map(self, doc_ids: list[int]) -> dict[int, int]:
            return {did: 999 for did in doc_ids}

    retrieval = RetrievalService(catalog=_FakeCatalog(), ollama=OllamaModel(), vector_store=_FakeVectorStore())  # type: ignore[arg-type]
    hits = retrieval.search_qdrant_searchable_hits([0.1, 0.2], level=3, limit=20)
    assert hits == []
    assert len(search_limits) <= 2
    assert max(search_limits) <= 120


def test_compact_history_summarizes_earlier_run_python_outputs() -> None:
    history = []
    for step_idx in range(1, 5):
        history.append({"role": "ASİSTAN ARAÇ ÇAĞRISI", "content": json.dumps({"tool": "run_python", "args": {"code": "print(1)"}})})
        history.append({
            "role": "ARAÇ SONUCU (run_python)",
            "content": (
                f"Durum: ok (Adım {step_idx})\n"
                f"Çıktı dosyası: IZ_TASK_DIR/rapor_{step_idx}.xlsx\n"
                + ("A" * 24_000)
            ),
        })

    compacted = compact_history(history)
    py_results = [row for row in compacted if row["role"] == "ARAÇ SONUCU (run_python)"]
    assert len(py_results) == 4
    # İlk 3 run_python adımı yapısal özete indirgenmiş olmalı
    for prev_row in py_results[:-1]:
        assert byte_count(prev_row["content"]) <= 1200
        assert "rapor_" in prev_row["content"]
    # Toplam sıkıştırılmış geçmiş 35.000 bayt sınırının altında kalmalı
    assert sum(byte_count(row["content"]) for row in compacted) <= 30_000


def test_xls_attachment_extracts_all_sheets_nonbinary_and_caches_sha256(tmp_path: Path) -> None:
    catalog = CatalogModel(db_path=tmp_path / "xls_att.db")
    try:
        svc = ChatAttachmentService(catalog=catalog, upload_dir=tmp_path / "uploads")
        sheet_names = ["Ozet", "Ocak", "Subat", "Mart", "Nisan", "Mayis"]
        xls_bytes = _build_minimal_biff8_xls(sheet_names)

        dto = svc.save_uploaded_file(
            file_name="Mazot_Rapor.xls",
            data=xls_bytes,
            session_id="sess-xls-1",
        )
        assert dto["health_status"] != "binary"
        assert dto["page_or_sheet_count"] == len(sheet_names)

        rec = catalog.get_chat_attachments_by_ids([dto["attachment_id"]], enforce_scope=False)[0]
        for sname in sheet_names:
            assert sname in rec["extracted_text"]

        cache_file = tmp_path / "uploads" / "_xls_cache" / f"{dto['sha256']}.json"
        assert cache_file.is_file()
        cached_json = json.loads(cache_file.read_text(encoding="utf-8"))
        assert cached_json["page_or_sheet_count"] == len(sheet_names)
    finally:
        catalog.close()


def test_python_executor_skips_pypi_lookup_when_isolated_venv_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wheelhouse = tmp_path / "wheels"
    _build_local_wheel(wheelhouse, dist_name="iz_cache_pkg", import_name="iz_cache_mod")
    work_root = tmp_path / "work"

    setup_exec = PythonExecutorService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
        work_root=work_root,
        pip_find_links=wheelhouse,
        pip_no_index=True,
        allow_pypi_lookup=False,
        custom_import_map={"iz_cache_mod": "iz-cache-pkg"},
    )
    res1 = setup_exec.execute("import iz_cache_mod\nprint(iz_cache_mod.VALUE)")
    assert res1["ok"] is True

    pypi_calls: list[str] = []

    def _forbid_pypi(*args: Any, **kwargs: Any) -> Any:
        req_obj = args[0] if args else kwargs.get("url")
        url_val = getattr(req_obj, "full_url", None) or str(req_obj)
        pypi_calls.append(str(url_val))
        raise OSError("Mevcut izole venv varken PyPI ağ sorgusu yapılmamalı!")

    monkeypatch.setattr(urllib.request, "urlopen", _forbid_pypi)

    reuse_exec = PythonExecutorService(
        export_dir=tmp_path / "exports",
        desktop_dir=tmp_path / "desktop",
        work_root=work_root,
        allow_pypi_lookup=True,
        custom_import_map={"iz_cache_mod": "iz-cache-pkg"},
    )
    res2 = reuse_exec.execute("import iz_cache_mod\nprint(iz_cache_mod.VALUE)")
    assert res2["ok"] is True
    assert pypi_calls == []
    assert res2["recovery_log"][0]["reused_existing_venv"] is True


def test_simple_chat_fast_path_and_single_malformed_retry_with_thinking_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, vm, _ = _build_temp_app(tmp_path, db_name="fastpath_and_thinking.db")
    try:
        vm.engine.security_policy.allow_cloud_for_internal = True
        vm.engine.security_policy.allow_cloud_for_confidential = True
        real_provider = ProviderModel(
            vm.engine.security_policy,
            gemini_api_key="AIzaTestKey",
            gemini_model="gemini-4-hydrogen",
            cloud_settings_path=tmp_path / "cloud_fp.json",
        )
        vm.engine.provider = real_provider

        captured_payloads: list[dict[str, Any]] = []

        class _FakeSSE:
            def __init__(self, lines: list[str]) -> None:
                self.status_code = 200
                self._lines = lines

            def __enter__(self):
                return self

            def __exit__(self, *args: Any) -> bool:
                return False

            def iter_lines(self):
                return iter(self._lines)

            def read(self) -> bytes:
                return b""

        def _fake_simple_stream(method: str, url: str, json: dict[str, Any] | None = None, **kwargs: Any):
            captured_payloads.append(dict(json or {}))
            return _FakeSSE([
                'data: {"candidates":[{"content":{"parts":[{"text":"Ben İstanbulzemin Asistanıyım."}]},"finishReason":"STOP"}]}'
            ])

        monkeypatch.setattr("models.provider_model.httpx.stream", _fake_simple_stream)
        ev_simple = list(
            vm.query_vm.assistant_service.stream_run(
                "Sen kimsin?",
                prefer_cloud=True,
                allow_archive_search=True,
                allow_web_search=True,
            )
        )
        done_simple = next(e["payload"] for e in ev_simple if e["type"] == "done")
        assert done_simple["status"] == "completed"
        assert done_simple["coverage"]["execution_plan"]["executed_tools"] == []
        assert done_simple["coverage"]["synthesis_input"]["prompt_chars"] <= 2000
        assert len(captured_payloads) == 1
        assert captured_payloads[0]["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 0

        # Karmaşık sorguda iç içe retry olmamalı (<= 2 HTTP çağrısı) ve planning thinkingBudget ayarlı olmalı
        malformed_payloads: list[dict[str, Any]] = []

        def _fake_malformed_stream(method: str, url: str, json: dict[str, Any] | None = None, **kwargs: Any):
            malformed_payloads.append(dict(json or {}))
            return _FakeSSE([
                'data: {"candidates":[{"content":{"parts":[]},"finishReason":"MALFORMED_FUNCTION_CALL"}]}'
            ])

        monkeypatch.setattr("models.provider_model.httpx.stream", _fake_malformed_stream)
        ev_mal = list(
            vm.query_vm.assistant_service.stream_run(
                "Ayazağa İGB projesinin zemin etüdü değerlerini analiz et",
                prefer_cloud=True,
                allow_web_search=False,
            )
        )
        done_mal = next(e["payload"] for e in ev_mal if e["type"] == "done")
        assert len(malformed_payloads) <= 2
        assert malformed_payloads[0]["generationConfig"]["thinkingConfig"]["thinkingBudget"] == 512
        assert done_mal["coverage"]["execution_plan"]["malformed_recovery_attempts"] <= 1
    finally:
        vm.close()


def test_search_archive_subtimings_and_unified_activity_phase_timer(tmp_path: Path) -> None:
    _, vm, catalog = _build_temp_app(tmp_path, db_name="subtimings_sync.db")
    try:
        _seed_text_doc(
            catalog,
            tmp_path / "archive",
            file_name="Arti_Beton_Fatura.pdf",
            pages=[(1, "Artı Beton A.Ş. 2025 yılı C30 hazır beton faturası 420.000 TL.")],
            sha_tag="arti-1",
        )

        class _SearchOnceProvider(_DummyProvider):
            def __init__(self) -> None:
                self.calls = 0

            def stream_ollama_api(self, prompt: str, **kwargs: Any):
                self.calls += 1
                if self.calls == 1:
                    yield {"type": "token", "delta": json.dumps({"tool": "search_archive", "args": {"query": "Artı Beton"}})}
                    return
                yield {"type": "token", "delta": "Artı Beton A.Ş. fatura tutarı 420.000 TL'dir."}

            stream_gemini_api = stream_ollama_api

        vm.engine.provider = _SearchOnceProvider()
        events = list(
            vm.query_vm.assistant_service.stream_run(
                "Artı Beton faturası tutarı nedir?",
                allow_web_search=False,
                prefer_cloud=False,
            )
        )
        done = next(e["payload"] for e in events if e["type"] == "done")
        cov = done["coverage"]
        assert "archive_search_subtimings" in cov
        sub = cov["archive_search_subtimings"]
        assert {"fts5_ms", "embed_ms", "qdrant_ms", "rerank_ms"} <= set(sub.keys())
        search_act = next(a for a in cov["activity_log"] if a.get("tool") == "search_archive")
        assert "duration_ms" in search_act
        assert abs(float(search_act["duration_ms"]) - float(cov["phase_timings_ms"]["archive_search"])) <= 1.0
    finally:
        vm.close()
