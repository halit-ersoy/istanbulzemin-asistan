"""İstanbulzemin AI — Faz 4: Qdrant Vektör Veritabanı ve EmbeddingGemma Doğrulama Testleri."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import SecurityPolicy
from services.backup_service import BackupService
from services.vector_store_service import VectorStoreService, sync_catalog_vectors
from viewmodels.main_viewmodel import MainViewModel


def _mp_setattr(monkeypatch: Any, target: object, attr_name: str, value: object) -> None:
    monkeypatch.setattr(target, attr_name, value)


def test_qdrant_3level_persistence_and_no_per_card_reembedding(tmp_path: Path, monkeypatch):
    archive = tmp_path / "archive"
    archive.mkdir()
    doc1 = archive / "geoteknik_raporu.md"
    doc1.write_text(
        "# 1. Sondaj ve Zemin Parametreleri\n"
        "Kadıköy IZM-2024-101 sahasında SPT-N30 değeri 28 ve taşıma gücü 220 kPa bulunmuştur.\n",
        encoding="utf-8",
    )
    doc2 = archive / "iksa_sozlesmesi.md"
    doc2.write_text(
        "# Madde 5 — Fore Kazık\n"
        "Beşiktaş IZM-2024-205 sahasında 80 cm çaplı fore kazık imalat bedeli 2.450.000 TL olarak belirlenmiştir.\n",
        encoding="utf-8",
    )

    db_path = tmp_path / "faz4.db"
    policy = SecurityPolicy(allowed_roots=[archive])

    engine = EngineModel(security_policy=policy, db_path=db_path)
    report = engine.scan_and_index([archive])
    assert report.total_files == 2

    status = engine.vector_store.status()
    assert status["enabled"] is True
    assert status["mode"] == "embedded"
    assert status["points_count"] >= 6  # 2x L1 + 2x L2 + 2+ L3
    assert status["level_counts"]["level1"] == 2
    assert status["level_counts"]["level2"] == 2
    assert status["level_counts"]["level3"] >= 2

    # Ensure retrieval embeds ONLY the query once (never re-embeds L1/L2 cards per query)
    embed_calls = []
    orig_embed_texts = engine.ollama.embed_texts

    def spy_embed_texts(texts, *args, **kwargs):
        embed_calls.append(list(texts))
        return orig_embed_texts(texts, *args, **kwargs)

    _mp_setattr(monkeypatch, engine.ollama, "embed_texts", spy_embed_texts)

    hits = engine.search_multi_level("taşıma gücü 220 kPa", top_k=5, max_per_document=3)
    assert len(hits) >= 2
    assert hits[0].doc_id == 1
    assert any(h.metadata.get("vector_source") in ("qdrant", "fts5+qdrant") for h in hits)
    assert embed_calls == [["taşıma gücü 220 kPa"]]

    vec_hits = engine.search_vector("fore kazık 80 cm", top_k=3)
    assert len(vec_hits) > 0
    assert vec_hits[0].search_source == "qdrant"
    engine.close()

    # Re-open from disk: Qdrant collection persists without losing vectors
    reopened = EngineModel(security_policy=policy, db_path=db_path)
    try:
        assert reopened.vector_store.total_points() == status["points_count"]
        vm = MainViewModel(engine=reopened)
        sys_status = vm.get_system_status()
        assert "Qdrant" in sys_status["vector_backend"]
        assert sys_status["vector_store"]["points_count"] == status["points_count"]
    finally:
        reopened.close()


def test_qdrant_excludes_stale_versions_and_deleted_docs(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    doc_path = archive / "revizyon_rapor.md"
    doc_path.write_text("# Revizyon 1\nEski gizli kod: ESKI_TOKEN_999\n", encoding="utf-8")

    db_path = tmp_path / "versions.db"
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    try:
        engine.scan_and_index([archive])
        first_hits = engine.search_vector("ESKI_TOKEN_999", top_k=5)
        assert any("ESKI_TOKEN_999" in h.snippet for h in first_hits)

        # Update document -> new active version, old vectors removed from Qdrant
        doc_path.write_text("# Revizyon 2\nYeni güncel kod: YENI_TOKEN_777\n", encoding="utf-8")
        engine.scan_and_index([archive])

        old_hits = engine.search_vector("ESKI_TOKEN_999", top_k=5)
        assert all("ESKI_TOKEN_999" not in h.snippet for h in old_hits)
        new_hits = engine.search_vector("YENI_TOKEN_777", top_k=5)
        assert any("YENI_TOKEN_777" in h.snippet for h in new_hits)

        # Delete document -> removed from Qdrant
        doc_id = engine.catalog.get_all_documents()[0]["id"]
        assert engine.catalog.remove_document(doc_id) is True
        engine.vector_store.delete_by_doc(doc_id)
        assert engine.vector_store.total_points() == 0
    finally:
        engine.close()


def test_ollama_batched_embed_and_dense_reindex_dimension_switch(tmp_path: Path, monkeypatch):
    # Verify /api/embed batching works cleanly when Ollama is mocked online
    ollama = OllamaModel(embedding_model="embeddinggemma")
    monkeypatch.setattr(ollama, "is_available", lambda: True)

    def fake_post(url, json=None, timeout=None, trust_env=None):
        req = httpx.Request("POST", url)
        if url.endswith("/api/embed"):
            inputs = json["input"]
            # Deterministic 8-dim dense mock vectors distinguishable by topic keyword
            vecs = []
            for txt in inputs:
                low = txt.lower()
                v = [0.05] * 8
                if "kira" in low or "binek" in low:
                    v[0] = 0.95
                elif "kazık" in low or "iksa" in low:
                    v[1] = 0.95
                else:
                    v[2] = 0.95
                vecs.append(v)
            return httpx.Response(200, json={"embeddings": vecs}, request=req)
        return httpx.Response(404, json={}, request=req)

    monkeypatch.setattr("models.ollama_model.httpx.post", fake_post)

    vecs, model_used = ollama.embed_texts(["binek oto kira", "fore kazık"], use_remote_if_available=True)
    assert model_used == "embeddinggemma"
    assert len(vecs) == 2 and len(vecs[0]) == 8

    # Reindex an existing 512-dim hash DB into 8-dim dense Qdrant without crashing
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "kira_tebligi.md").write_text("# Binek Oto\nAylık kira sınırı 26.000 TL dir.\n", encoding="utf-8")
    (archive / "kazik_raporu.md").write_text("# Fore Kazık\nÇap 80 cm uygulanacaktır.\n", encoding="utf-8")

    db_path = tmp_path / "reindex.db"
    # First index offline (512-dim hash)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: False)
    engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=db_path)
    try:
        engine.scan_and_index([archive])
        assert engine.vector_store.collection_dim() == 512

        # Now switch online with 8-dim mock embeddinggemma and reindex_vectors(reindex_all=True)
        _mp_setattr(monkeypatch, engine.ollama, "is_available", lambda: True)
        report = engine.reindex_vectors(reindex_all=True)
        assert report["embedding_model"] == "embeddinggemma"
        assert report["qdrant"]["vector_dim"] == 8
        assert engine.vector_store.collection_dim() == 8

        # Semantic query with zero lexical overlap still hits the right doc via dense vector!
        hits = engine.search_vector("binek kira", top_k=2)
        assert len(hits) > 0
        assert hits[0].file_name == "kira_tebligi.md"
        assert hits[0].search_source == "qdrant"
    finally:
        engine.close()


def test_backup_restore_rebuilds_qdrant_vectors(tmp_path: Path):
    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "not.md").write_text("# Not\nSPT-N30 değeri 32 olarak ölçüldü.\n", encoding="utf-8")

    src_db = tmp_path / "src.db"
    src_engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=src_db)
    src_engine.scan_and_index([archive])
    backup_dir = tmp_path / "backups"
    manifest = BackupService(src_engine.catalog).create_backup(backup_dir)
    src_points = src_engine.vector_store.total_points()
    src_engine.close()

    dest_db = tmp_path / "restored.db"
    dest_catalog = CatalogModel(dest_db)
    try:
        res = BackupService(dest_catalog).restore_backup(backup_dir / manifest.snapshot_id / "manifest.json")
        assert res.success is True
    finally:
        dest_catalog.close()

    reopened = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=dest_db)
    try:
        assert reopened.vector_store.total_points() == src_points
        hits = reopened.search_vector("SPT-N30", top_k=3)
        assert len(hits) > 0
        assert hits[0].search_source == "qdrant"
    finally:
        reopened.close()


def test_same_dim_wrong_model_rejected_on_write_and_query(tmp_path: Path, monkeypatch):
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "rapor1.md").write_text(
        "# Sondaj SK-1\nKadıköy parselinde taşıma gücü 240 kPa olarak ölçüldü.\n",
        encoding="utf-8",
    )
    (archive / "rapor2.md").write_text(
        "# Sondaj SK-2\nÜsküdar parselinde yeraltı su seviyesi 4.2 m dir.\n",
        encoding="utf-8",
    )

    def _mock_embed_for(model_name: str):
        def _fake(texts, **kwargs):
            return [[0.25] * 768 for _ in texts], model_name
        return _fake

    db_path = tmp_path / "same_dim.db"
    qdrant_dir = tmp_path / "same_dim.qdrant"

    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)
    engine_v1 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_dir,
        collection_name="same_dim_col",
        embedding_model="embeddinggemma:latest",
    )
    _mp_setattr(monkeypatch, engine_v1.ollama, "embed_texts", _mock_embed_for("embeddinggemma:latest"))
    try:
        engine_v1.scan_and_index([archive])
        assert engine_v1.vector_store.collection_dim() == 768
        assert engine_v1.vector_store.collection_embedding_model() == "embeddinggemma:latest"

        # Writing 768d vectors from embeddinggemma-2:270m into embeddinggemma:latest collection MUST fail
        with pytest.raises(RuntimeError, match="uyuşmuyor|bağlı"):
            engine_v1.vector_store.validate_model_compatibility(
                incoming_model="embeddinggemma-2:270m",
                vector_dim=768,
                require_dense=True,
                allow_recreate=False,
            )
    finally:
        engine_v1.close()

    # Querying that 768d index with embeddinggemma-2:270m MUST block dense retrieval and fall back to FTS5 with status warning
    engine_eg2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=db_path,
        qdrant_path=qdrant_dir,
        collection_name="same_dim_col",
        embedding_model="embeddinggemma-2:270m",
    )
    _mp_setattr(monkeypatch, engine_eg2.ollama, "embed_texts", _mock_embed_for("embeddinggemma-2:270m"))
    try:
        with pytest.raises(RuntimeError, match="uyuşmuyor|bağlı"):
            engine_eg2.ingestion_service.ingest_file(archive / "rapor1.md")

        hits = engine_eg2.search_multi_level("taşıma gücü 240 kPa", top_k=5)
        assert any(h.file_name == "rapor1.md" for h in hits)
        status = engine_eg2.retrieval_service.last_retrieval_status
        assert status["dense_used"] is False
        assert status["fts_used"] is True
        assert status["fallback_reason"] == "embedding_model_mismatch"
        assert status["warning_message"]
    finally:
        engine_eg2.close()


def test_interrupt_and_resume_preserves_checkpoint_and_reaches_full_parity(tmp_path: Path, monkeypatch):
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    for idx in range(1, 5):
        (archive / f"belge_{idx}.md").write_text(
            f"# Belge {idx}\n## Bölüm A\nSondaj SK-{idx} derinliği {10 + idx} m ve SPT-N30={20 + idx}.\n"
            f"## Bölüm B\nTaşıma gücü {180 + idx * 10} kPa.\n",
            encoding="utf-8",
        )

    src_db = tmp_path / "live.db"
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: False)
    live_engine = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=src_db)
    try:
        live_engine.scan_and_index([archive])
        expected_stats = {
            lvl: live_engine.catalog.get_embedding_level_stats(lvl)["active_rows"]
            for lvl in (1, 2, 3)
        }
    finally:
        live_engine.close()

    cand_db = tmp_path / "candidate.db"
    clone_info = CatalogModel.clone_sqlite_candidate(src_db, cand_db)
    assert clone_info["size_bytes"] > 0
    assert clone_info["levels"]["level3"]["active_rows"] == expected_stats[3]

    cand_qdrant = tmp_path / "candidate.qdrant"
    cand_catalog = CatalogModel(cand_db)
    cand_store = VectorStoreService(
        db_path=cand_db,
        qdrant_path=cand_qdrant,
        collection_name="cand_eg2_col",
        embedding_model="embeddinggemma-2:270m",
    )
    cand_ollama = OllamaModel(embedding_model="embeddinggemma-2:270m")
    monkeypatch.setattr(cand_ollama, "is_available", lambda: True)

    def _fake_eg2_embed(texts, **kwargs):
        return [[0.42] * 768 for _ in texts], "embeddinggemma-2:270m"

    monkeypatch.setattr(cand_ollama, "embed_texts", _fake_eg2_embed)

    try:
        with pytest.raises(InterruptedError):
            sync_catalog_vectors(
                catalog=cand_catalog,
                ollama=cand_ollama,
                vector_store=cand_store,
                reindex_all=True,
                batch_size=2,
                page_size=4,
                checkpoint_per_batch=True,
                require_dense=True,
                stop_after_batches=2,
                job_key="test-eg2-resume",
            )

        partial_points = cand_store.total_points()
        assert partial_points > 0
        cp = cand_catalog.get_vector_reindex_checkpoint("test-eg2-resume")
        assert cp is not None and cp["status"] == "in_progress"

        # Resume must keep existing points without recreating the collection and finish with 100% parity
        orig_recreate = cand_store.recreate_collection
        recreate_called = []
        monkeypatch.setattr(cand_store, "recreate_collection", lambda *a, **kw: (recreate_called.append(1), orig_recreate(*a, **kw))[1])

        report = sync_catalog_vectors(
            catalog=cand_catalog,
            ollama=cand_ollama,
            vector_store=cand_store,
            reindex_all=False,
            batch_size=2,
            page_size=4,
            checkpoint_per_batch=True,
            require_dense=True,
            resume=True,
            job_key="test-eg2-resume",
        )
        assert not recreate_called
        assert all(report["parity"][f"level{lvl}"]["parity_ok"] for lvl in (1, 2, 3))
        total_expected = sum(expected_stats.values())
        assert cand_store.total_points() == total_expected
        cp_done = cand_catalog.get_vector_reindex_checkpoint("test-eg2-resume")
        assert cp_done is not None and cp_done["status"] == "completed"
    finally:
        cand_store.close()
        cand_catalog.close()


def test_rejects_hash_fallback_for_candidate_and_eg2_index(tmp_path: Path, monkeypatch):
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    doc_path = archive / "ornek.md"
    doc_path.write_text("# Örnek\nSondaj SK-9 zemin etüt raporu.\n", encoding="utf-8")

    monkeypatch.setattr(OllamaModel, "is_available", lambda self: False)
    eg2_engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "eg2_offline.db",
        qdrant_path=tmp_path / "eg2_offline.qdrant",
        collection_name="eg2_offline_col",
        embedding_model="embeddinggemma-2:270m",
    )
    try:
        with pytest.raises(RuntimeError, match="hash"):
            eg2_engine.ingestion_service.ingest_file(doc_path, use_remote_embeddings=False)
        assert eg2_engine.catalog.get_all_documents() == []
    finally:
        eg2_engine.close()


def test_embeddinggemma2_task_prefix_idempotency_and_vector_validation(monkeypatch):
    import pytest

    ollama = OllamaModel(embedding_model="embeddinggemma-2:270m")
    q_once = ollama.format_embedding_inputs(["Sondaj logu"], input_role="query")
    assert q_once == ["task: search result | query: Sondaj logu"]
    q_twice = ollama.format_embedding_inputs(q_once, input_role="query")
    assert q_twice == q_once

    d_once = ollama.format_embedding_inputs(["SK-1 log içeriği"], input_role="document", titles=["SK-1 Raporu"])
    assert d_once == ["title: SK-1 Raporu | text: SK-1 log içeriği"]
    d_twice = ollama.format_embedding_inputs(d_once, input_role="document", titles=["SK-1 Raporu"])
    assert d_twice == d_once

    # Reject zero-norm or non-finite vectors returned from /api/embed
    with pytest.raises(ValueError, match="sıfır|sonlu"):
        ollama._validate_dense_vectors([[0.0] * 768])
    with pytest.raises(ValueError, match="sıfır|sonlu"):
        ollama._validate_dense_vectors([[float("nan")] + [0.1] * 767])


def test_source_catalog_protection_and_offline_fts5_status_propagation(tmp_path: Path, monkeypatch):
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    (archive / "zemin.md").write_text(
        "# Zemin Parametreleri\nZemin taşıma gücü 310 kPa ve SPT-N30=35 tir.\n",
        encoding="utf-8",
    )

    live_db = tmp_path / "live_wal.db"
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=live_db,
        qdrant_path=tmp_path / "live_wal.qdrant",
        collection_name="live_eg2",
        embedding_model="embeddinggemma-2:270m",
    )
    _mp_setattr(
        monkeypatch,
        engine.ollama,
        "embed_texts",
        lambda texts, **kwargs: ([[0.3] * 768 for _ in texts], "embeddinggemma-2:270m"),
    )
    try:
        engine.scan_and_index([archive])
        with pytest.raises(ValueError, match="aynı"):
            CatalogModel.clone_sqlite_candidate(live_db, live_db)
        # Clone while live DB is active -> quick_check must be ok and source untouched
        clone_target = tmp_path / "cloned_candidate.db"
        info = CatalogModel.clone_sqlite_candidate(live_db, clone_target)
        assert info["size_bytes"] > 0
        assert info["levels"]["level3"]["active_rows"] >= 1
        assert clone_target.is_file()

        # Simulate Ollama going offline during query -> explicit FTS5 fallback warning in answer & research
        _mp_setattr(
            monkeypatch,
            engine.ollama,
            "embed_texts",
            lambda texts, **kwargs: ([[0.2] * 512 for _ in texts], "deterministic-hash-512"),
        )
        engine.ollama.last_embed_used_fallback = True
        ans = engine.answer_question("taşıma gücü 310 kPa nedir?", prefer_cloud=False)
        assert ans.coverage.get("retrieval_status", {}).get("fallback_reason") == "embedding_model_offline_fts_fallback"
        assert any("FTS5" in w for w in ans.warnings)

        res = engine.plan_and_research("taşıma gücü 310 kPa nedir?", prefer_cloud=False)
        assert res.coverage.get("retrieval_status", {}).get("fallback_reason") == "embedding_model_offline_fts_fallback"
        assert any("FTS5" in w for w in res.warnings)
    finally:
        engine.close()


def test_fix1_joint_sqlite_and_qdrant_target_validation(tmp_path: Path, monkeypatch):
    """Düzeltme 1 Kabul Testi:
    - Katalog A aktifken yalnızca Katalog B'nin db_path'i verildiğinde A'nın Qdrant dizini ve koleksiyonu
      ASLA B'ye bağlanmaz; B izole hedefe yönlenir ve A'nın kayıtları/vektörleri değişmez.
    - Katalog B'nin db_path'i açıkça A'nın Qdrant dizini veya benzersiz koleksiyonu ile eşleştirilirse
      yazma öncesi açık hata üretilir ve A değişmez.
    """
    import json
    import pytest
    from models.settings_model import resolve_runtime_profile

    archive_a = tmp_path / "archive_a"
    archive_b = tmp_path / "archive_b"
    archive_a.mkdir()
    archive_b.mkdir()
    (archive_a / "rapor_a.md").write_text("# Rapor A\nSondaj SK-A1 taşıma gücü 420 kPa.\n", encoding="utf-8")
    (archive_b / "rapor_b.md").write_text("# Rapor B\nSondaj SK-B2 taşıma gücü 180 kPa.\n", encoding="utf-8")

    db_a = tmp_path / "cat_a.db"
    qd_a = tmp_path / "cat_a.qdrant"
    db_b = tmp_path / "cat_b.db"
    qd_b = tmp_path / "cat_b.qdrant"
    custom_db = tmp_path / "custom_only.db"

    profile_cfg = tmp_path / "test_embedding_profile.json"
    profile_cfg.write_text(
        json.dumps(
            {
                "active_profile": "profile_a",
                "profiles": {
                    "profile_a": {
                        "db_path": str(db_a),
                        "qdrant_path": str(qd_a),
                        "collection_name": "col_profile_a_unique",
                        "embedding_model": "embeddinggemma-2:270m",
                        "expected_dim": 768,
                        "model_digest": "digest_a_1111111111111111",
                    },
                    "profile_b": {
                        "db_path": str(db_b),
                        "qdrant_path": str(qd_b),
                        "collection_name": "col_profile_b_unique",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": "digest_b_2222222222222222",
                    },
                },
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", profile_cfg)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    # 1) Katalog A'yı oluştur ve indeksle
    eng_a = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive_a]),
        profile_name="profile_a",
    )
    _mp_setattr(
        monkeypatch,
        eng_a.ollama,
        "embed_texts",
        lambda texts, **kwargs: ([[0.25] * 768 for _ in texts], "embeddinggemma-2:270m"),
    )
    _mp_setattr(monkeypatch, eng_a.ollama, "get_live_embedding_digest", lambda *a, **kw: "digest_a_1111111111111111")
    eng_a.scan_and_index([archive_a])
    a_initial_points = eng_a.vector_store.total_points()
    a_initial_docs = len(eng_a.catalog.get_all_documents())
    assert a_initial_points > 0
    assert a_initial_docs == 1
    eng_a.close()

    # 2) A aktifken yalnızca B'nin veritabanı yolu verildiğinde B'nin kendi hedefi seçilmeli, A'ya dokunulmamalı
    prof_b_by_db = resolve_runtime_profile(db_path=db_b)
    assert prof_b_by_db["profile_name"] == "profile_b"
    assert Path(prof_b_by_db["db_path"]) == db_b.resolve()
    assert Path(prof_b_by_db["qdrant_path"]) == qd_b.resolve()
    assert prof_b_by_db["collection_name"] == "col_profile_b_unique"

    # 3) A aktifken tamamen özel (custom) bir db_path verildiğinde A'nın Qdrant yolunu/koleksiyonunu MİRAS ALMAMALI
    prof_custom = resolve_runtime_profile(db_path=custom_db)
    assert prof_custom["profile_name"] == "custom"
    assert Path(prof_custom["db_path"]) == custom_db.resolve()
    assert Path(prof_custom["qdrant_path"]) == custom_db.with_suffix(".qdrant").resolve()
    assert Path(prof_custom["qdrant_path"]) != qd_a.resolve()
    assert prof_custom["collection_name"] != "col_profile_a_unique"

    # Özel DB üzerinde yazma yapıldığında A'nın Qdrant ve SQLite verisi hiç değişmemeli
    eng_custom = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive_b]),
        db_path=custom_db,
    )
    _mp_setattr(
        monkeypatch,
        eng_custom.ollama,
        "embed_texts",
        lambda texts, **kwargs: ([[0.45] * 768 for _ in texts], eng_custom.ollama.embedding_model),
    )
    _mp_setattr(
        monkeypatch,
        eng_custom.ollama,
        "get_live_embedding_digest",
        lambda *a, **kw: eng_custom.ollama.expected_model_digest,
    )
    eng_custom.scan_and_index([archive_b])
    eng_custom.close()

    # 4) Çapraz eşleştirme (B veya custom DB + A'nın Qdrant yolu veya A'nın koleksiyonu) yazma öncesi hata vermeli
    with pytest.raises(ValueError) as exc_cross_qd:
        resolve_runtime_profile(db_path=custom_db, qdrant_path=qd_a)
    err_msg_1 = str(exc_cross_qd.value)
    assert str(custom_db.resolve()) in err_msg_1
    assert str(qd_a.resolve()) in err_msg_1

    with pytest.raises(ValueError) as exc_cross_col:
        resolve_runtime_profile(db_path=custom_db, collection_name="col_profile_a_unique")
    err_msg_2 = str(exc_cross_col.value)
    assert "col_profile_a_unique" in err_msg_2
    assert str(custom_db.resolve()) in err_msg_2

    with pytest.raises(ValueError) as exc_prof_mismatch:
        resolve_runtime_profile(profile_name="profile_a", db_path=db_b)
    err_msg_3 = str(exc_prof_mismatch.value)
    assert "profile_a" in err_msg_3
    assert str(db_b.resolve()) in err_msg_3

    # A'nın kayıtları ve vektörleri değişmemiş olmalı
    eng_a_check = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive_a]),
        profile_name="profile_a",
    )
    try:
        assert eng_a_check.vector_store.total_points() == a_initial_points
        docs_a = eng_a_check.catalog.get_all_documents()
        assert len(docs_a) == a_initial_docs
        assert docs_a[0]["file_name"] == "rapor_a.md"
    finally:
        eng_a_check.close()


def test_fix2_same_model_tag_different_digest_protection(tmp_path: Path, monkeypatch):
    """Düzeltme 2 Kabul Testi:
    Aynı model etiketi ('embeddinggemma-2:270m') ve aynı boyut (768) altında farklı iki digest simüle edilir:
    - Yanlış digest ile belge ekleme ve yeniden indeksleme ilk yazmadan önce durmalı; katalog ve indeks değişmemeli.
    - Yanlış digest ile aramada yoğun arama başarılı görünmemeli (dense_used=False, fallback_reason='embedding_model_digest_mismatch').
    - Doğru digest ile hem okuma hem yazma normal çalışmalı.
    """
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    doc1 = archive / "belge1.md"
    doc2 = archive / "belge2.md"
    doc1.write_text("# Belge 1\nFore kazık beton sınıfı C30/37 olarak belirlenmiştir.\n", encoding="utf-8")
    doc2.write_text("# Belge 2\nAnkraj öngerme deneyi yükü 450 kN olarak uygulanmıştır.\n", encoding="utf-8")

    digest_v1 = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"
    digest_v2 = "9999999999999999999999999999999999999999999999999999999999999999"

    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)
    engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=tmp_path / "digest_test.db",
        qdrant_path=tmp_path / "digest_test.qdrant",
        collection_name="digest_test_col",
        embedding_model="embeddinggemma-2:270m",
    )
    engine.ollama.expected_model_digest = digest_v1
    engine.vector_store.expected_model_digest = digest_v1

    live_digest_holder = {"digest": digest_v1}

    def _mock_live_digest(force_refresh: bool = False, cache_ttl_sec: float = 5.0):
        return live_digest_holder["digest"]

    def _mock_embed_texts(texts: list[str], **kwargs):
        engine.ollama.last_embedding_dim = 768
        engine.ollama.last_embed_model_used = "embeddinggemma-2:270m"
        engine.ollama.last_embed_model_digest = live_digest_holder["digest"]
        engine.ollama.last_embed_used_fallback = False
        return [[0.22] * 768 for _ in texts], "embeddinggemma-2:270m"

    _mp_setattr(monkeypatch, engine.ollama, "get_live_embedding_digest", _mock_live_digest)
    _mp_setattr(monkeypatch, engine.ollama, "embed_texts", _mock_embed_texts)

    try:
        # 1) Doğru digest (digest_v1) ile ilk belgeyi indeksle ve yoğun aramayı doğrula
        engine.ingestion_service.ingest_file(doc1)
        sync_catalog_vectors(
            catalog=engine.catalog,
            ollama=engine.ollama,
            vector_store=engine.vector_store,
            reindex_all=True,
            model_digest=digest_v1,
        )
        points_before = engine.vector_store.total_points()
        docs_before = len(engine.catalog.get_all_documents())
        assert points_before > 0
        assert docs_before == 1
        assert engine.catalog.get_recorded_embedding_digest() == digest_v1
        assert engine.vector_store.collection_model_digest() == digest_v1

        hits_ok = engine.search_multi_level("beton sınıfı C30/37", top_k=3)
        assert hits_ok
        assert engine.retrieval_service.last_retrieval_status["dense_used"] is True
        assert engine.retrieval_service.last_retrieval_status["fallback_reason"] is None

        # 2) Aynı model etiketi ('embeddinggemma-2:270m') ve 768 boyut altında ağırlık özeti değişsin (digest_v2)
        live_digest_holder["digest"] = digest_v2

        # 2a) Yeni belge ekleme ilk yazmadan önce reddedilmeli; SQLite ve Qdrant değişmemeli
        with pytest.raises(RuntimeError, match="digest"):
            engine.ingestion_service.ingest_file(doc2)
        assert len(engine.catalog.get_all_documents()) == docs_before
        assert engine.vector_store.total_points() == points_before

        # 2b) Yeniden indeksleme / artımlı senkronizasyon reddedilmeli
        with pytest.raises(RuntimeError, match="digest"):
            sync_catalog_vectors(
                catalog=engine.catalog,
                ollama=engine.ollama,
                vector_store=engine.vector_store,
                reindex_all=False,
            )
        assert engine.vector_store.total_points() == points_before

        # 2c) Arama yoğun vektör aramasını devre dışı bırakıp FTS5'e düşmeli ve digest uyuşmazlığını raporlamalı
        _ = engine.search_multi_level("beton sınıfı C30/37", top_k=3)
        st_mismatch = engine.retrieval_service.last_retrieval_status
        assert st_mismatch["dense_used"] is False
        assert st_mismatch["fallback_reason"] == "embedding_model_digest_mismatch"
        assert st_mismatch["mode"] == "fts_model_mismatch_fallback"
        assert "digest" in str(st_mismatch["warning_message"]).lower()

        # 3) Doğru digest geri yüklendiğinde hem arama hem yeni belge yazma tekrar başarılı olmalı
        live_digest_holder["digest"] = digest_v1
        engine.ingestion_service.ingest_file(doc2)
        assert len(engine.catalog.get_all_documents()) == 2
        _ = engine.search_multi_level("ankraj öngerme 450 kN", top_k=3)
        assert engine.retrieval_service.last_retrieval_status["dense_used"] is True
    finally:
        engine.close()


def test_fix3_safe_rollback_and_reconciliation_after_writes(tmp_path: Path, monkeypatch):
    """Düzeltme 3 Kabul Testi:
    Geçici aday katalogda:
    - Bir belge eklenir,
    - Bir belge güncellenir,
    - Bir belge silinir,
    - Bir sohbet kaydı oluşturulur.
    Eski profile (legacy) geri dönüş (rollback) yapılır ve ardından tekrar yeni profile (eg2) geçilir.
    Belge içerikleri, aktif sürümler, silinmiş belge durumu, sohbet mesajları ve yoğun vektör araması
    her iki yönde de doğrulanır.
    """
    import json
    from models.settings_model import resolve_runtime_profile
    from services.profile_switch_service import switch_embedding_profile

    archive = tmp_path / "archive"
    archive.mkdir()
    doc_keep = archive / "doc_update.md"
    doc_delete = archive / "doc_delete.md"
    doc_added = archive / "doc_added_after_cutover.md"

    doc_keep.write_text("# Zemin Raporu v1\nİlk sürüm temel derinliği 4 metredir.\n", encoding="utf-8")
    doc_delete.write_text("# Silinecek Belge\nBu geçici şantiye tutanağı silinecektir.\n", encoding="utf-8")

    leg_db = tmp_path / "pilot_leg.db"
    leg_qd = tmp_path / "pilot_leg.qdrant"
    eg2_db = tmp_path / "pilot_eg2.db"
    eg2_qd = tmp_path / "pilot_eg2.qdrant"

    leg_digest = "85462619ee721b466c5927d109d4cb765861907d5417b9109caebc4e614679f1"
    eg2_digest = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"

    cfg_path = tmp_path / "switch_profile.json"
    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "temp_legacy",
                "profiles": {
                    "temp_legacy": {
                        "db_path": str(leg_db),
                        "qdrant_path": str(leg_qd),
                        "collection_name": "temp_legacy_col",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": leg_digest,
                    },
                    "temp_eg2": {
                        "db_path": str(eg2_db),
                        "qdrant_path": str(eg2_qd),
                        "collection_name": "temp_eg2_col",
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
    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    def _patched_embed(self, texts: list[str], **kwargs):
        val = 0.15 if "embeddinggemma-2" in self.embedding_model else 0.35
        self.last_embedding_dim = 768
        self.last_embed_model_used = self.embedding_model
        self.last_embed_model_digest = eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        self.last_embed_used_fallback = False
        return [[val] * 768 for _ in texts], self.embedding_model

    def _patched_live_digest(self, force_refresh: bool = False, cache_ttl_sec: float = 5.0):
        return eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest

    monkeypatch.setattr(OllamaModel, "embed_texts", _patched_embed)
    monkeypatch.setattr(OllamaModel, "get_live_embedding_digest", _patched_live_digest)

    # 1) temp_legacy profilinde başlangıç verisini (doc_keep v1 + doc_delete) oluştur
    eng_leg = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name="temp_legacy",
    )
    eng_leg.scan_and_index([archive])
    sync_catalog_vectors(
        catalog=eng_leg.catalog,
        ollama=eng_leg.ollama,
        vector_store=eng_leg.vector_store,
        reindex_all=True,
        model_digest=leg_digest,
    )
    eng_leg.close()

    # 2) temp_legacy'den temp_eg2 adayını klonla ve eg2 ile vektörle, aktif profili temp_eg2 yap
    CatalogModel.clone_sqlite_candidate(leg_db, eg2_db, overwrite=True)
    eng_eg2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name="temp_eg2",
    )
    sync_catalog_vectors(
        catalog=eng_eg2.catalog,
        ollama=eng_eg2.ollama,
        vector_store=eng_eg2.vector_store,
        reindex_all=True,
        model_digest=eg2_digest,
    )
    eng_eg2.close()
    switch_embedding_profile("temp_eg2", from_profile="temp_legacy", profile_path=cfg_path, reconcile_writes=False)

    # 3) Cutover sonrasında temp_eg2 üzerinde yazmalar yap:
    #    - doc_added ekle
    #    - doc_keep'i v2'ye güncelle
    #    - doc_delete'i sil
    #    - bir sohbet oturumu ve mesajı kaydet
    live_prof = resolve_runtime_profile(profile_path=cfg_path)
    assert live_prof["profile_name"] == "temp_eg2"
    eng_eg2_live = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name=live_prof["profile_name"],
    )
    assert eng_eg2_live.runtime_profile["profile_name"] == "temp_eg2"
    doc_added.write_text("# Yeni Eklenen Sondaj\nSK-99 kuyusunda temel derinliği 18 metredir.\n", encoding="utf-8")
    doc_keep.write_text("# Zemin Raporu v2\nGüncellenmiş ikinci sürüm temel derinliği 12 metredir.\n", encoding="utf-8")

    eng_eg2_live.ingestion_service.ingest_file(doc_added)
    eng_eg2_live.ingestion_service.ingest_file(doc_keep)
    del_row = eng_eg2_live.catalog._conn.execute(
        "SELECT id FROM documents WHERE file_name = ?", ("doc_delete.md",)
    ).fetchone()
    assert del_row is not None
    eng_eg2_live.catalog.remove_document(int(del_row["id"]))
    eng_eg2_live.vector_store.delete_by_doc(int(del_row["id"]))

    sess = eng_eg2_live.catalog.create_chat_session(session_id="sess-cutover-1", title="Kesim Sonrası Sohbet")
    eng_eg2_live.catalog.append_chat_message(
        session_id=sess["id"],
        role="user",
        content="SK-99 temel derinliği kaç metredir?",
    )
    eng_eg2_live.catalog.append_chat_message(
        session_id=sess["id"],
        role="assistant",
        content="SK-99 kuyusunda temel derinliği 18 metredir.",
    )
    eng_eg2_live.close()

    # 4) temp_legacy profiline geri dön (ROLLBACK) ve uzlaştırmayı çalıştır
    rb_report = switch_embedding_profile(
        to_profile="temp_legacy",
        from_profile="temp_eg2",
        profile_path=cfg_path,
        reconcile_writes=True,
    )
    assert rb_report["runtime_verification"]["verified_ok"] is True
    assert rb_report["runtime_verification"]["active_profile"] == "temp_legacy"
    assert len(rb_report["reconciled_documents"]) == 2
    assert len(rb_report["reconciled_deletions"]) == 1
    assert rb_report["reconciled_chats"]["copied_messages"] == 2

    # Rollback sonrası temp_legacy kataloğunu gerçek çalışma zamanında açıp içerikleri doğrula
    rb_prof = resolve_runtime_profile(profile_path=cfg_path)
    assert rb_prof["profile_name"] == "temp_legacy"
    eng_after_rb = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name=rb_prof["profile_name"],
    )
    try:
        assert eng_after_rb.runtime_profile["profile_name"] == "temp_legacy"
        assert Path(eng_after_rb.catalog.db_path).resolve() == leg_db.resolve()
        active_docs_rb = {d["file_name"]: d for d in eng_after_rb.catalog.get_all_documents()}
        assert "doc_added_after_cutover.md" in active_docs_rb
        assert "doc_update.md" in active_docs_rb
        assert "doc_delete.md" not in active_docs_rb

        # Güncellenen belgenin aktif sürüm içeriği v2 ("12 metredir") olmalı
        upd_id = int(active_docs_rb["doc_update.md"]["id"])
        canon_upd = eng_after_rb.catalog.get_document_canonical_text(upd_id)
        assert "12 metredir" in canon_upd["full_text"]
        assert int(canon_upd["version_number"]) >= 2

        # Sohbet geçmişi korunmuş olmalı
        chat_rb = eng_after_rb.catalog.get_chat_session("sess-cutover-1")
        assert chat_rb is not None
        assert chat_rb["message_count"] == 2
        assert "18 metredir" in chat_rb["messages"][1]["content"]

        # Yoğun vektör araması temp_legacy modeliyle ('embeddinggemma:latest') çalışmalı
        hits_rb = eng_after_rb.search_multi_level("SK-99 temel derinliği 18 metre", top_k=5)
        assert any(h.file_name == "doc_added_after_cutover.md" for h in hits_rb)
        assert not any(h.file_name == "doc_delete.md" for h in hits_rb)
        assert eng_after_rb.retrieval_service.last_retrieval_status["dense_used"] is True
    finally:
        eng_after_rb.close()

    # 5) Tekrar temp_eg2 profiline ileri geçiş yap ve aynı doğrulamaları temp_eg2 üzerinde tekrarla
    fw_report = switch_embedding_profile(
        to_profile="temp_eg2",
        from_profile="temp_legacy",
        profile_path=cfg_path,
        reconcile_writes=True,
    )
    assert fw_report["runtime_verification"]["verified_ok"] is True
    assert fw_report["runtime_verification"]["active_profile"] == "temp_eg2"

    fw_prof = resolve_runtime_profile(profile_path=cfg_path)
    assert fw_prof["profile_name"] == "temp_eg2"
    eng_after_fw = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name=fw_prof["profile_name"],
    )
    try:
        assert eng_after_fw.runtime_profile["profile_name"] == "temp_eg2"
        assert Path(eng_after_fw.catalog.db_path).resolve() == eg2_db.resolve()
        active_docs_fw = {d["file_name"]: d for d in eng_after_fw.catalog.get_all_documents()}
        assert "doc_added_after_cutover.md" in active_docs_fw
        assert "doc_update.md" in active_docs_fw
        assert "doc_delete.md" not in active_docs_fw
        hits_fw = eng_after_fw.search_multi_level("ikinci sürüm temel derinliği 12 metre", top_k=5)
        assert any(h.file_name == "doc_update.md" for h in hits_fw)
        assert eng_after_fw.retrieval_service.last_retrieval_status["dense_used"] is True
    finally:
        eng_after_fw.close()


def test_fix4_granular_page_version_and_empty_excerpt_scoring():
    """Düzeltme 4 Kabul Testi:
    - Doğru belge ama yanlış sayfa -> doc_hit=True, page_hit=False
    - Aynı dosya adlı belgenin farklı sürümü -> doc_hit=True, version_hit=False
    - Boş alıntı ("") -> excerpt_verified=False
    """
    from scripts.evaluate_eg2_pilot import run_diagnostic_grounding_checks

    diag = run_diagnostic_grounding_checks(catalog=None)
    assert diag["right_doc_wrong_page"]["doc_hit"] is True
    assert diag["right_doc_wrong_page"]["page_hit"] is False
    assert diag["right_doc_wrong_page"]["passed"] is True

    assert diag["same_name_wrong_version"]["doc_hit"] is True
    assert diag["same_name_wrong_version"]["version_hit"] is False
    assert diag["same_name_wrong_version"]["passed"] is True

    assert diag["empty_excerpt_rejected"]["excerpt_verified"] is False
    assert diag["empty_excerpt_rejected"]["passed"] is True


def test_fix5_and_fix6_resume_throughput_and_two_step_cli_commands(tmp_path: Path, monkeypatch):
    """Düzeltme 5 ve 6 Kabul Testi:
    - Tam koşu, kesintiden devam eden koşu ve hiçbir kaydın güncellenmediği (no-op) koşuda
      run_updated_records, run_records_per_sec ve job_totals.unique_completed_records sayaçları doğrulanır.
    - --prepare-candidate ve --resume aynı komutta verildiğinde reddedilir.
    - İki adımlı aday oluşturma + kesintiden devam akışı tamamlanmış kayıtları yeniden klonlamadan korur.
    """
    import pytest

    archive = tmp_path / "archive"
    archive.mkdir()
    for i in range(3):
        (archive / f"doc_{i}.md").write_text(
            f"# Belge {i}\nFore kazık delgi derinliği {20 + i} metre ve SPT-N30={30 + i}.\n\n"
            f"## Bölüm {i}.2\nBeton sınıfı C35/45 ve donatı B420C olarak uygulanır.\n",
            encoding="utf-8",
        )

    src_db = tmp_path / "source_fix56.db"
    src_qd = tmp_path / "source_fix56.qdrant"
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    src_engine = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        db_path=src_db,
        qdrant_path=src_qd,
        collection_name="src_fix56_col",
        embedding_model="embeddinggemma:latest",
    )
    _mp_setattr(
        monkeypatch,
        src_engine.ollama,
        "embed_texts",
        lambda texts, **kwargs: ([[0.11] * 768 for _ in texts], "embeddinggemma:latest"),
    )
    src_engine.scan_and_index([archive])
    src_engine.close()

    # Adım 1: Kaynaktan aday klonla ve 2 grup sonra durdur
    cand_db = tmp_path / "cand_fix56.db"
    cand_qd = tmp_path / "cand_fix56.qdrant"
    CatalogModel.clone_sqlite_candidate(src_db, cand_db)

    cand_cat = CatalogModel(cand_db)
    cand_ollama = OllamaModel(embedding_model="embeddinggemma-2:270m")
    cand_store = VectorStoreService(
        db_path=cand_db,
        qdrant_path=cand_qd,
        collection_name="cand_fix56_eg2",
        embedding_model="embeddinggemma-2:270m",
    )
    monkeypatch.setattr(
        cand_ollama,
        "embed_texts",
        lambda texts, **kwargs: ([[0.29] * 768 for _ in texts], "embeddinggemma-2:270m"),
    )
    monkeypatch.setattr(cand_ollama, "get_live_embedding_digest", lambda *a, **kw: "eg2_test_digest")

    try:
        total_active = sum(cand_cat.get_embedding_level_stats(lvl)["active_rows"] for lvl in (1, 2, 3))
        assert total_active >= 6

        with pytest.raises(InterruptedError):
            sync_catalog_vectors(
                catalog=cand_cat,
                ollama=cand_ollama,
                vector_store=cand_store,
                reindex_all=True,
                batch_size=2,
                page_size=4,
                checkpoint_per_batch=True,
                stop_after_batches=2,
                job_key="fix56-job",
            )

        cp_mid = cand_cat.get_vector_reindex_checkpoint("fix56-job")
        assert cp_mid is not None
        first_slice_done = int(cp_mid["processed_l1"]) + int(cp_mid["processed_l2"]) + int(cp_mid["processed_l3"])
        assert 0 < first_slice_done < total_active

        # Adım 2: Kaldığı yerden devam et (--resume) -> yalnızca kalan kayıtlar bu koşuda güncellenmeli
        rep_resume = sync_catalog_vectors(
            catalog=cand_cat,
            ollama=cand_ollama,
            vector_store=cand_store,
            reindex_all=False,
            resume=True,
            batch_size=2,
            page_size=4,
            checkpoint_per_batch=True,
            job_key="fix56-job",
        )
        assert rep_resume["run_updated_records"] == total_active - first_slice_done
        assert rep_resume["run_records_per_sec"] > 0
        assert rep_resume["job_totals"]["unique_completed_records"] == total_active
        assert rep_resume["job_totals"]["run_count"] == 2
        assert rep_resume["job_totals"]["duration_estimated"] is False

        # Adım 3: Tüm kayıtlar güncellenmişken tekrar çalıştırıldığında (no-op) run_updated_records=0 ve hız=0.0 olmalı
        rep_noop = sync_catalog_vectors(
            catalog=cand_cat,
            ollama=cand_ollama,
            vector_store=cand_store,
            reindex_all=False,
            resume=True,
            batch_size=2,
            page_size=4,
            checkpoint_per_batch=True,
            job_key="fix56-job",
        )
        assert rep_noop["run_updated_records"] == 0
        assert rep_noop["run_records_per_sec"] == 0.0
        assert rep_noop["job_totals"]["unique_completed_records"] == total_active
    finally:
        cand_store.close()
        cand_cat.close()


def test_round2_fix1_preserve_intermediate_versions_citations_and_jobs_on_rollback(tmp_path: Path, monkeypatch):
    """İkinci Düzeltme Görevi Madde 1 Kabul Testi:
    - Hedefte (temp_legacy) v1, kaynakta (temp_eg2) v1 -> v2 -> v3 oluştur.
    - Hedefin birincil anahtarlarını (doc_id, version_id, chunk_id) kaynaktakinden farklı seç (araya dummy kayıtlar ekleyerek).
    - v2 için önceki bir sohbet atfı ve bekleyen bir iş (`processing_jobs`), v3 için tamamlanmış bir görev (`task_runs`) ve adım (`task_steps`) ile kaynakta `'running'` kalmış bir iş ekle.
    - Ayrıca ikinci bir belgede içerik `v1 -> v2 -> v1` şeklinde aynı özete (sha256) döndüğünde de ara sürüm v2'nin korunduğunu doğrula.
    - Rollback sonrası:
      1) v2 atfının hedefteki yeni `version_id` ve `chunk_id` ile doğru v2 metnini açtığını (`SourceViewModel.source` ve `SourceViewModel.trace`),
      2) v3'ün aktif olduğunu ve güncel Qdrant vektör aramasında yalnızca aktif sürümün hedef modele ait vektörlerinin kullanıldığını,
      3) İşlerin doğru sürüme bağlı kaldığını, `'running'` işin `'pending'` olarak kurtarıldığını ve bekleyen işin yalnızca bir kez çalıştırılabildiğini,
      4) Aynı aktarım ikinci kez çalıştırıldığında (`switch_embedding_profile`) sürüm, sohbet veya iş çoğalmadığını (idempotency) doğrula.
    """
    import json
    from models.schemas import JobStatus, JobType, ProcessingJobRecord
    from services.profile_switch_service import switch_embedding_profile
    from services.task_registry_service import TaskRegistryService
    from viewmodels.main_viewmodel import MainViewModel

    archive = tmp_path / "archive_r2_fix1"
    archive.mkdir()
    doc_main = archive / "zemin_etut_raporu.md"
    doc_revert = archive / "ankraj_hesap_notu.md"
    doc_dummy = archive / "dummy_offset.md"

    v1_text = "# Zemin Etüt Raporu Sürüm 1\nSondaj derinliği başlangıçta 10 metre olarak planlanmıştır.\n"
    v2_text = "# Zemin Etüt Raporu Sürüm 2\nRevize ara sürüm: Sondaj derinliği 24 metreye çıkarılmış ve SPT deneyi eklenmiştir.\n"
    v3_text = "# Zemin Etüt Raporu Sürüm 3\nNihai onaylı sürüm: Sondaj derinliği 32 metre ve fore kazık çapı 80 cm olarak kesinleşmiştir.\n"

    rev_v1_text = "# Ankraj Hesap Notu\nAnkraj öngerme yükü 450 kN olarak uygulanacaktır.\n"
    rev_v2_text = "# Ankraj Hesap Notu Ara Revizyon\nGeçici olarak ankraj öngerme yükü 600 kN denendi.\n"

    doc_main.write_text(v1_text, encoding="utf-8")
    doc_revert.write_text(rev_v1_text, encoding="utf-8")

    leg_db = tmp_path / "r2_fix1_legacy.db"
    leg_qd = tmp_path / "r2_fix1_legacy.qdrant"
    eg2_db = tmp_path / "r2_fix1_eg2.db"
    eg2_qd = tmp_path / "r2_fix1_eg2.qdrant"
    cfg_path = tmp_path / "r2_fix1_profile.json"

    leg_digest = "aaaa1111222233334444555566667777888899990000aaaabbbbccccddddeeee"
    eg2_digest = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"

    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "temp_eg2",
                "profiles": {
                    "temp_legacy": {
                        "db_path": str(leg_db),
                        "qdrant_path": str(leg_qd),
                        "collection_name": "r2_fix1_leg_col",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": leg_digest,
                    },
                    "temp_eg2": {
                        "db_path": str(eg2_db),
                        "qdrant_path": str(eg2_qd),
                        "collection_name": "r2_fix1_eg2_col",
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
    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    def _patched_embed(self, texts: list[str], **kwargs):
        val = 0.21 if "embeddinggemma-2" in self.embedding_model else 0.42
        self.last_embedding_dim = 768
        self.last_embed_model_used = self.embedding_model
        self.last_embed_model_digest = eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        self.last_embed_used_fallback = False
        return [[val] * 768 for _ in texts], self.embedding_model

    monkeypatch.setattr(OllamaModel, "embed_texts", _patched_embed)
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        ),
    )

    # 1) Hedefte (temp_legacy) birincil anahtarların kaynaktakinden farklı olması için önce dummy belge indeksle, sonra v1'leri ekle
    doc_dummy.write_text("# Dummy Belge\nSadece ID kaydırma amaçlıdır.\n", encoding="utf-8")
    eng_leg = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name="temp_legacy",
    )
    eng_leg.ingestion_service.ingest_file(doc_dummy)
    with eng_leg.catalog.atomic():
        eng_leg.catalog._conn.execute("DELETE FROM documents")
        for seq_tbl, offset_val in (
            ("documents", 50),
            ("document_versions", 200),
            ("sections", 300),
            ("chunks", 500),
            ("section_profiles", 700),
            ("document_profiles", 900),
        ):
            eng_leg.catalog._conn.execute("DELETE FROM sqlite_sequence WHERE name = ?", (seq_tbl,))
            eng_leg.catalog._conn.execute(
                "INSERT INTO sqlite_sequence(name, seq) VALUES (?, ?)",
                (seq_tbl, offset_val),
            )
    doc_dummy.unlink()

    eng_leg.ingestion_service.ingest_file(doc_main)
    eng_leg.ingestion_service.ingest_file(doc_revert)
    sync_catalog_vectors(
        catalog=eng_leg.catalog,
        ollama=eng_leg.ollama,
        vector_store=eng_leg.vector_store,
        reindex_all=True,
        model_digest=leg_digest,
    )
    leg_doc_main = eng_leg.catalog._conn.execute(
        "SELECT * FROM documents WHERE file_name = ?", ("zemin_etut_raporu.md",)
    ).fetchone()
    assert leg_doc_main is not None
    leg_doc_id = int(leg_doc_main["id"])
    assert leg_doc_id > 50
    eng_leg.close()

    # 2) Kaynakta (temp_eg2) normal 1'den başlayan ID'lerle v1 -> v2 -> v3 ve v1 -> v2 -> v1 oluştur
    eng_eg2 = EngineModel(
        security_policy=SecurityPolicy(allowed_roots=[archive]),
        profile_name="temp_eg2",
    )
    eng_eg2.ingestion_service.ingest_file(doc_main)
    eng_eg2.ingestion_service.ingest_file(doc_revert)

    src_doc_main = eng_eg2.catalog._conn.execute(
        "SELECT * FROM documents WHERE file_name = ?", ("zemin_etut_raporu.md",)
    ).fetchone()
    assert src_doc_main is not None
    src_doc_id = int(src_doc_main["id"])
    assert src_doc_id != leg_doc_id  # Birincil anahtarlar farklı!

    # v2 oluştur
    doc_main.write_text(v2_text, encoding="utf-8")
    eng_eg2.ingestion_service.ingest_file(doc_main)
    src_v2_ver = eng_eg2.catalog.get_active_document_version(src_doc_id)
    assert src_v2_ver is not None and int(src_v2_ver["version_number"]) == 2
    src_v2_id = int(src_v2_ver["id"])

    src_v2_chunk = eng_eg2.catalog._conn.execute(
        "SELECT id, section_id FROM chunks WHERE doc_id = ? AND version_id = ? ORDER BY chunk_index ASC LIMIT 1",
        (src_doc_id, src_v2_id),
    ).fetchone()
    assert src_v2_chunk is not None
    src_v2_chunk_id = int(src_v2_chunk["id"])

    src_v2_sec = eng_eg2.catalog._conn.execute(
        "SELECT id FROM sections WHERE doc_id = ? AND version_id = ? LIMIT 1",
        (src_doc_id, src_v2_id),
    ).fetchone()
    src_v2_sec_db_id = int(src_v2_sec["id"]) if src_v2_sec else None

    # v2 için önceki sohbet atfı ekle
    sess = eng_eg2.catalog.create_chat_session(session_id="sess-v2-history", title="Sürüm 2 Sorgusu")
    eng_eg2.catalog.append_chat_message(
        session_id=sess["id"],
        role="assistant",
        content="Ara sürüm v2'de sondaj derinliği 24 metreye çıkarılmıştır.",
        citations=[
            {
                "doc_id": src_doc_id,
                "version_id": src_v2_id,
                "chunk_id": src_v2_chunk_id,
                "level": 3,
                "source_id": src_v2_chunk_id,
                "file_name": "zemin_etut_raporu.md",
                "excerpt": "Revize ara sürüm: Sondaj derinliği 24 metreye çıkarılmış",
            }
        ],
    )

    # v2 için bekleyen özel bir iş (`processing_jobs`) ve kaynakta `'running'` kalmış bir iş ekle
    pending_v2_job_id = eng_eg2.catalog.enqueue_processing_job(
        ProcessingJobRecord(
            doc_id=src_doc_id,
            version_id=src_v2_id,
            index_version_id=1,
            section_db_id=src_v2_sec_db_id,
            job_type=JobType.FACT_EXTRACTION,
            status=JobStatus.PENDING,
        )
    )
    running_v2_job_id = eng_eg2.catalog.enqueue_processing_job(
        ProcessingJobRecord(
            doc_id=src_doc_id,
            version_id=src_v2_id,
            index_version_id=1,
            section_db_id=None,
            job_type=JobType.EMBEDDING_INDEX,
            status=JobStatus.RUNNING,
        )
    )
    assert pending_v2_job_id > 0 and running_v2_job_id > 0

    # Şimdi doc_main için v3 oluştur
    doc_main.write_text(v3_text, encoding="utf-8")
    eng_eg2.ingestion_service.ingest_file(doc_main)
    src_v3_ver = eng_eg2.catalog.get_active_document_version(src_doc_id)
    assert src_v3_ver is not None and int(src_v3_ver["version_number"]) == 3
    src_v3_id = int(src_v3_ver["id"])
    pending_v3_job_id = eng_eg2.catalog.enqueue_processing_job(
        ProcessingJobRecord(
            doc_id=src_doc_id,
            version_id=src_v3_id,
            index_version_id=1,
            section_db_id=None,
            job_type=JobType.FACT_EXTRACTION,
            status=JobStatus.PENDING,
        )
    )
    assert pending_v3_job_id > 0

    # doc_revert için v1 -> v2 -> v1 (son metin v1 ile aynı sha256!) oluştur
    doc_revert.write_text(rev_v2_text, encoding="utf-8")
    eng_eg2.ingestion_service.ingest_file(doc_revert)
    doc_revert.write_text(rev_v1_text, encoding="utf-8")
    eng_eg2.ingestion_service.ingest_file(doc_revert)
    src_doc_rev = eng_eg2.catalog._conn.execute(
        "SELECT * FROM documents WHERE file_name = ?", ("ankraj_hesap_notu.md",)
    ).fetchone()
    src_rev_versions = eng_eg2.catalog.get_document_versions(int(src_doc_rev["id"]))
    assert len(src_rev_versions) == 3  # v1, v2, v3 (v3 sha256 == v1 sha256)

    # v3 için tamamlanmış bir görev (`task_runs`) ve adım (`task_steps`) ekle
    task_reg = TaskRegistryService(eng_eg2.catalog)
    task_reg.create_task(
        task_type="deep_version_verification",
        query="Sürüm 3 fore kazık çapı nedir?",
        task_id="task-v3-completed",
        source_versions=[{"doc_id": src_doc_id, "version_id": src_v3_id}],
        steps=["verify_v3_step"],
        initial_status="running",
    )
    task_reg.complete_step(
        task_id="task-v3-completed",
        step_name="verify_v3_step",
        output_data={"detail": "Sürüm 3 doğrulandı"},
        metrics={"evidence_count": 3},
    )
    task_reg.finish_task("task-v3-completed", "completed")

    sync_catalog_vectors(
        catalog=eng_eg2.catalog,
        ollama=eng_eg2.ollama,
        vector_store=eng_eg2.vector_store,
        reindex_all=True,
        model_digest=eg2_digest,
    )
    eng_eg2.close()

    # 3) temp_legacy profiline geri dön (ROLLBACK)
    rb_rep = switch_embedding_profile(
        to_profile="temp_legacy",
        from_profile="temp_eg2",
        profile_path=cfg_path,
        reconcile_writes=True,
    )
    assert rb_rep["runtime_verification"]["verified_ok"] is True
    assert rb_rep["pre_cutover_verification"]["pre_cutover_verified"] is True

    # 4) Rollback sonrası hedefte ara sürümlerin, atıfların ve iş geçmişinin korunduğunu doğrula
    vm_leg = MainViewModel(
        allowed_roots=[archive],
        profile_name="temp_legacy",
    )
    try:
        # a) doc_main altında hem v1, hem ara sürüm v2, hem aktif sürüm v3 bulunmalı
        leg_versions = vm_leg.source_vm.versions(leg_doc_id)
        assert sorted(int(v["version_number"]) for v in leg_versions) == [1, 2, 3]
        v_by_num = {int(v["version_number"]): v for v in leg_versions}
        assert bool(v_by_num[1]["is_active"]) is False
        assert bool(v_by_num[2]["is_active"]) is False
        assert bool(v_by_num[3]["is_active"]) is True

        # b) v1 -> v2 -> v1 olan ikinci belgede de son metin v1 ile aynı olmasına rağmen v2 ve v3 aktarılmış olmalı
        leg_doc_rev = vm_leg.engine.catalog._conn.execute(
            "SELECT * FROM documents WHERE file_name = ?", ("ankraj_hesap_notu.md",)
        ).fetchone()
        leg_rev_versions = vm_leg.source_vm.versions(int(leg_doc_rev["id"]))
        assert sorted(int(v["version_number"]) for v in leg_rev_versions) == [1, 2, 3]

        # c) Sohbet geçmişindeki v2 atfı hedefteki yeni birincil anahtarlara (leg_doc_id, leg_v2_id, leg_v2_chunk_id) eşlenmiş olmalı
        chat_sess = vm_leg.engine.catalog.get_chat_session("sess-v2-history")
        assert chat_sess is not None
        cit = chat_sess["messages"][0]["citations"][0]
        assert int(cit["doc_id"]) == leg_doc_id
        assert int(cit["version_id"]) == int(v_by_num[2]["id"])
        assert int(cit["version_id"]) != src_v2_id  # Farklı PK'ya doğru eşlendi!

        # Geçmiş v2 atfı SourceViewModel üzerinden açıldığında v2'nin kendi metnini ("24 metreye çıkarılmış") getirmeli
        opened_v2 = vm_leg.source_vm.source(int(cit["doc_id"]), int(cit["version_id"]))
        assert opened_v2["source_available"] is True
        assert "24 metreye" in opened_v2["extraction"]["full_text"]
        assert "32 metre" not in opened_v2["extraction"]["full_text"]

        # Kaynak izi (trace) hedefteki yeni source_id ile v2 sürümüne çözülmeli
        tr_v2 = vm_leg.source_vm.trace(int(cit["level"]), int(cit["source_id"]))
        assert int(tr_v2["trace"]["doc_id"]) == leg_doc_id
        assert int(tr_v2["version_id"]) == int(v_by_num[2]["id"])

        # d) Güncel aramada yalnızca aktif sürümün (v3) hedef modele ('embeddinggemma:latest') ait vektörleri kullanılmalı
        hits_v3 = vm_leg.engine.search_multi_level("fore kazık çapı 80 cm", top_k=5)
        assert any(int(h.doc_id) == leg_doc_id for h in hits_v3)
        for h in hits_v3:
            if int(h.doc_id) == leg_doc_id:
                assert "24 metreye" not in (h.content or "")

        # e) İş geçmişi (`processing_jobs`, `task_runs`, `task_steps`) doğru sürüme bağlı kalmalı
        v2_jobs = vm_leg.engine.catalog._conn.execute(
            "SELECT job_type, status, section_db_id FROM processing_jobs WHERE doc_id = ? AND version_id = ?",
            (leg_doc_id, int(v_by_num[2]["id"])),
        ).fetchall()
        v2_job_map = {r["job_type"]: r for r in v2_jobs}
        assert JobType.FACT_EXTRACTION.value in v2_job_map
        assert v2_job_map[JobType.FACT_EXTRACTION.value]["status"] == JobStatus.SKIPPED.value
        assert v2_job_map[JobType.FACT_EXTRACTION.value]["section_db_id"] is not None
        # Kaynakta 'running' olan iş hedefte 'pending' (yeniden alınabilir) duruma çekilmiş olmalı
        assert JobType.EMBEDDING_INDEX.value in v2_job_map
        assert v2_job_map[JobType.EMBEDDING_INDEX.value]["status"] == JobStatus.PENDING.value

        # Aktif v3 için bekleyen işin yalnızca bir kez alınıp tamamlanabildiğini doğrula
        v3_pending = vm_leg.engine.catalog.get_pending_jobs(limit=10, job_types=[JobType.FACT_EXTRACTION.value])
        assert len(v3_pending) == 1
        assert int(v3_pending[0]["doc_id"]) == leg_doc_id
        assert int(v3_pending[0]["version_id"]) == int(v_by_num[3]["id"])
        vm_leg.engine.catalog.update_job_status(int(v3_pending[0]["id"]), JobStatus.COMPLETED)
        assert vm_leg.engine.catalog.get_pending_jobs(limit=10, job_types=[JobType.FACT_EXTRACTION.value]) == []

        # v3'e bağlı tamamlanmış task_runs ve task_steps korunmuş ve version_id eşlenmiş olmalı
        leg_task = TaskRegistryService(vm_leg.engine.catalog).get_task("task-v3-completed")
        assert leg_task is not None
        assert leg_task["status"] == "completed"
        assert leg_task["source_versions"][0]["doc_id"] == leg_doc_id
        assert leg_task["source_versions"][0]["version_id"] == int(v_by_num[3]["id"])
        assert len(leg_task["steps"]) == 1
        assert leg_task["steps"][0]["status"] == "completed"

        jobs_count_before_repeat = vm_leg.engine.catalog._conn.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0]
        vers_count_before_repeat = vm_leg.engine.catalog._conn.execute("SELECT COUNT(*) FROM document_versions").fetchone()[0]
        msgs_count_before_repeat = vm_leg.engine.catalog._conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
    finally:
        vm_leg.close()

    # 5) Aynı aktarımı tekrar çalıştır (Idempotency) -> iş, sürüm veya mesaj çoğalmamalı
    rb_rep_repeat = switch_embedding_profile(
        to_profile="temp_legacy",
        from_profile="temp_eg2",
        profile_path=cfg_path,
        reconcile_writes=True,
    )
    assert rb_rep_repeat["runtime_verification"]["verified_ok"] is True
    cat_check = CatalogModel(leg_db)
    try:
        assert cat_check._conn.execute("SELECT COUNT(*) FROM processing_jobs").fetchone()[0] == jobs_count_before_repeat
        assert cat_check._conn.execute("SELECT COUNT(*) FROM document_versions").fetchone()[0] == vers_count_before_repeat
        assert cat_check._conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == msgs_count_before_repeat
    finally:
        cat_check.close()


def test_round2_fix1_independent_branch_divergence_rejected(tmp_path: Path, monkeypatch):
    """İkinci Düzeltme Görevi Madde 1 Kabul Testi (Bağımsız Çatışma Reddi):
    - İki tarafın aynı belgeden bağımsız yeni sürüm (kaynakta v2_a, hedefte v2_b) oluşturduğu örnekte
      `switch_embedding_profile` `ProfileSwitchConflictError` fırlatmalı ve etkin profili korumalıdır.
    """
    import json
    import pytest
    from models.settings_model import resolve_runtime_profile
    from services.profile_switch_service import ProfileSwitchConflictError, switch_embedding_profile

    archive = tmp_path / "archive_r2_conflict"
    archive.mkdir()
    doc_shared = archive / "ortak_rapor.md"
    doc_shared.write_text("# Ortak Rapor v1\nOrtak başlangıç sürümü.\n", encoding="utf-8")

    leg_db = tmp_path / "conflict_leg.db"
    leg_qd = tmp_path / "conflict_leg.qdrant"
    eg2_db = tmp_path / "conflict_eg2.db"
    eg2_qd = tmp_path / "conflict_eg2.qdrant"
    cfg_path = tmp_path / "conflict_profile.json"

    leg_digest = "aaaa1111222233334444555566667777888899990000aaaabbbbccccddddeeee"
    eg2_digest = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"

    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "temp_eg2",
                "profiles": {
                    "temp_legacy": {
                        "db_path": str(leg_db),
                        "qdrant_path": str(leg_qd),
                        "collection_name": "conflict_leg_col",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": leg_digest,
                    },
                    "temp_eg2": {
                        "db_path": str(eg2_db),
                        "qdrant_path": str(eg2_qd),
                        "collection_name": "conflict_eg2_col",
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
    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)
    monkeypatch.setattr(
        OllamaModel,
        "embed_texts",
        lambda self, texts, **kw: ([[0.25] * 768 for _ in texts], self.embedding_model),
    )
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        ),
    )

    eng_leg = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_legacy")
    eng_leg.ingestion_service.ingest_file(doc_shared)
    eng_leg.close()

    CatalogModel.clone_sqlite_candidate(leg_db, eg2_db, overwrite=True)

    # Hedefte bağımsız v2_legacy oluştur
    doc_shared.write_text("# Ortak Rapor v2 (Legacy Dalı)\nLegacy üzerinde bağımsız değişiklik.\n", encoding="utf-8")
    eng_leg2 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_legacy")
    eng_leg2.ingestion_service.ingest_file(doc_shared)
    eng_leg2.close()

    # Kaynakta bağımsız v2_eg2 oluştur
    doc_shared.write_text("# Ortak Rapor v2 (EG2 Dalı)\nEG2 üzerinde tamamen farklı bağımsız değişiklik.\n", encoding="utf-8")
    eng_eg2 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_eg2")
    eng_eg2.ingestion_service.ingest_file(doc_shared)
    eng_eg2.close()

    with pytest.raises(ProfileSwitchConflictError, match="divergent_document_version"):
        switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )

    # Etkin profil değişmemiş (temp_eg2 olarak korunmuş) olmalı
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"


def test_round2_fix2_writer_gating_pre_cutover_validation_and_recovery(tmp_path: Path, monkeypatch):
    """İkinci Düzeltme Görevi Madde 2 Kabul Testi:
    1) Yazma kapısı (`<db_path>.switch.gate`) kapalıyken Web, CLI/Catalog ve Worker üzerinden gelen yazmalar
       `writer_wait_sec=0` olduğunda `ProfileSwitchInProgressError` (Web'de HTTP 503) ile açıkça reddedilir veya
       kapı açılana kadar bekleyip hiçbir başarılı yazımı kaybetmez; eşzamanlı ikinci bir geçiş isteği de reddedilir.
    2) Fark listesi çıkarıldıktan hemen sonra eşzamanlı bir yazıcı sohbet yazdığında, yazım geçiş bitene kadar bekler
       veya reddedilir; başarılı bildirilen hiçbir yazım kaybolmaz.
    3) Hedef koleksiyonda aynı isim ve boyutta farklı model digest'i olduğunda, Qdrant erişilemediğinde veya
       Ollama kapalı olduğunda geçiş `embedding-profile.json` dosyasını değiştirmeden başarısız çıkar ve kaynak etkin kalır.
    """
    import json
    import threading
    import time
    import pytest
    from fastapi.testclient import TestClient
    from models.settings_model import resolve_runtime_profile
    from services.profile_switch_service import (
        ProfileSwitchInProgressError,
        _write_gate_guard,
        switch_embedding_profile,
    )
    from viewmodels.main_viewmodel import MainViewModel
    from views.web_view import create_app

    archive = tmp_path / "archive_r2_fix2"
    archive.mkdir()
    (archive / "belge1.md").write_text("# Belge 1\nTemel kazık derinliği 15 metredir.\n", encoding="utf-8")

    leg_db = tmp_path / "fix2_leg.db"
    leg_qd = tmp_path / "fix2_leg.qdrant"
    eg2_db = tmp_path / "fix2_eg2.db"
    eg2_qd = tmp_path / "fix2_eg2.qdrant"
    cfg_path = tmp_path / "fix2_profile.json"

    leg_digest = "aaaa1111222233334444555566667777888899990000aaaabbbbccccddddeeee"
    eg2_digest = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"

    def _write_cfg(active_prof: str = "temp_eg2"):
        cfg_path.write_text(
            json.dumps(
                {
                    "active_profile": active_prof,
                    "profiles": {
                        "temp_legacy": {
                            "db_path": str(leg_db),
                            "qdrant_path": str(leg_qd),
                            "collection_name": "fix2_leg_col",
                            "embedding_model": "embeddinggemma:latest",
                            "expected_dim": 768,
                            "model_digest": leg_digest,
                        },
                        "temp_eg2": {
                            "db_path": str(eg2_db),
                            "qdrant_path": str(eg2_qd),
                            "collection_name": "fix2_eg2_col",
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

    _write_cfg("temp_eg2")
    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    def _patched_embed(self, texts: list[str], **kwargs):
        val = 0.19 if "embeddinggemma-2" in self.embedding_model else 0.39
        self.last_embedding_dim = 768
        self.last_embed_model_used = self.embedding_model
        self.last_embed_model_digest = eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        self.last_embed_used_fallback = False
        return [[val] * 768 for _ in texts], self.embedding_model

    monkeypatch.setattr(OllamaModel, "embed_texts", _patched_embed)
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        ),
    )

    # Her iki profili hazırla
    eng_leg = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_legacy")
    eng_leg.scan_and_index([archive])
    sync_catalog_vectors(catalog=eng_leg.catalog, ollama=eng_leg.ollama, vector_store=eng_leg.vector_store, reindex_all=True, model_digest=leg_digest)
    eng_leg.close()

    CatalogModel.clone_sqlite_candidate(leg_db, eg2_db, overwrite=True)
    eng_eg2 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_eg2")
    sync_catalog_vectors(catalog=eng_eg2.catalog, ollama=eng_eg2.ollama, vector_store=eng_eg2.vector_store, reindex_all=True, model_digest=eg2_digest)
    eng_eg2.close()

    # A) Yazma kapısı başka bir thread/süreç tarafından kapalı tutulurken Web, Catalog ve Worker'ın yazmaları denetlediğini doğrula
    monkeypatch.setenv("ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC", "0")
    vm_live = MainViewModel(allowed_roots=[archive], profile_name="temp_eg2")
    app = create_app(vm_live)
    client = TestClient(app, raise_server_exceptions=False)
    gate_ready = threading.Event()
    gate_release = threading.Event()

    def _gate_holder():
        with _write_gate_guard([eg2_db, leg_db], from_profile="temp_eg2", to_profile="temp_legacy", writer_wait_sec=0.0):
            gate_ready.set()
            gate_release.wait(timeout=10.0)

    t_gate = threading.Thread(target=_gate_holder)
    t_gate.start()
    assert gate_ready.wait(timeout=5.0)
    try:
        # 1) Web API üzerinden sohbet oluşturma HTTP 503 dönmeli
        resp = client.post("/api/chats", json={"title": "Kapı Kapalıyken Sohbet"})
        assert resp.status_code == 503
        assert resp.json().get("error_code") == "profile_switch_in_progress"

        # 2) Doğrudan CatalogModel üzerinden yazma ProfileSwitchInProgressError fırlatmalı
        with pytest.raises(ProfileSwitchInProgressError):
            vm_live.engine.catalog.create_chat_session(title="Doğrudan Yazma")

        # 3) IndexingWorker döngüsü yazma kapısını görüp güvenli şekilde durmalı
        w_res = vm_live.engine.worker.run_worker_cycle(max_jobs=1)
        assert w_res["total_processed"] == 0
        assert "profile_switch_in_progress" in str(w_res.get("blocked_reason") or "")
    finally:
        gate_release.set()
        t_gate.join(timeout=5.0)
        monkeypatch.delenv("ISTANBULZEMIN_SWITCH_WRITE_WAIT_SEC", raising=False)

    # B) Geçiş sırasında eşzamanlı yazıcı beklemesi ve hiçbir başarılı yazımın kaybolmaması + MainViewModel otomatik reload
    writer_result: dict[str, Any] = {}
    gate_entered = threading.Event()

    import services.profile_switch_service as pss
    orig_inspect = pss.inspect_catalog_divergence

    def _hooked_inspect(*args, **kwargs):
        res = orig_inspect(*args, **kwargs)
        gate_entered.set()
        time.sleep(0.25)
        return res

    monkeypatch.setattr(pss, "inspect_catalog_divergence", _hooked_inspect)

    def _concurrent_writer():
        gate_entered.wait(timeout=5.0)
        # Bu noktada yazma kapısı kapalıdır; writer_wait_sec=5.0 olduğu için
        # yazıcı kapı açılana (ve vm_live yeni profile reload edilene) kadar bekler ve yeni aktif profile yazar!
        s = vm_live.engine.catalog.create_chat_session(session_id="sess-no-lost-write", title="Geçiş Anı Yazımı")
        writer_result["session_id"] = s["id"]
        writer_result["db_path"] = str(vm_live.engine.catalog.db_path)

    t_writer = threading.Thread(target=_concurrent_writer)
    t_writer.start()

    sw_rep = switch_embedding_profile(
        to_profile="temp_legacy",
        from_profile="temp_eg2",
        profile_path=cfg_path,
        reconcile_writes=True,
        writer_wait_sec=5.0,
    )
    t_writer.join(timeout=10.0)
    monkeypatch.setattr(pss, "inspect_catalog_divergence", orig_inspect)

    assert sw_rep["runtime_verification"]["verified_ok"] is True
    # MainViewModel otomatik olarak temp_legacy profiline reload edilmiş olmalı
    assert vm_live.engine.runtime_profile["profile_name"] == "temp_legacy"
    assert Path(vm_live.engine.catalog.db_path).resolve() == leg_db.resolve()
    # Başarılı bildirilen eşzamanlı yazım kesinlikle kaybolmamış olmalı!
    assert writer_result.get("session_id") == "sess-no-lost-write"
    saved_chat = vm_live.engine.catalog.get_chat_session("sess-no-lost-write")
    assert saved_chat is not None
    vm_live.close()

    # Tekrar temp_eg2'ye geç
    switch_embedding_profile(to_profile="temp_eg2", from_profile="temp_legacy", profile_path=cfg_path, reconcile_writes=True)
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"

    # C1) Hedef koleksiyonda aynı isim ve boyutta FARKLI model digest'i varsa geçiş cutover ÖNCESİNDE reddedilmeli ve kaynak etkin kalmalı
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            "9999999999999999999999999999999999999999999999999999999999999999"
            if "embeddinggemma-2" not in self.embedding_model
            else eg2_digest
        ),
    )
    with pytest.raises(RuntimeError, match="digest"):
        switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"

    # Digest'i düzelt
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        ),
    )

    # C2) Ollama kapalıyken geçiş cutover ÖNCESİNDE reddedilmeli ve kaynak etkin kalmalı
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: False)
    with pytest.raises(RuntimeError, match="Ollama"):
        switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    # C3) Hedef Qdrant koleksiyonu bozuk/erişilemez olduğunda geçiş cutover ÖNCESİNDE reddedilmeli ve kaynak etkin kalmalı
    monkeypatch.setattr(VectorStoreService, "collection_exists", lambda self: False)
    with pytest.raises(RuntimeError, match="Qdrant"):
        switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"

    # C4) Hedef qdrant_path dizini silinmiş/erişilemez iken kaynakta delta yazımı olsa bile geçiş reddedilmeli ve eksik dizin yaratılmamalı
    missing_qd = tmp_path / "missing_target_qdrant_dir"
    assert not missing_qd.exists()
    eng_eg2_delta = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_eg2")
    eng_eg2_delta.catalog.create_chat_session(session_id="sess-delta-c4", title="C4 Delta")
    eng_eg2_delta.close()
    raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw_cfg["profiles"]["temp_legacy"]["qdrant_path"] = str(missing_qd)
    cfg_path.write_text(json.dumps(raw_cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    with pytest.raises(RuntimeError, match="Qdrant"):
        switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )
    assert not missing_qd.exists()
    assert resolve_runtime_profile(profile_path=cfg_path)["profile_name"] == "temp_eg2"


def test_round2_fix3_location_aware_excerpt_and_claim_level_verification(tmp_path: Path):
    """İkinci Düzeltme Görevi Madde 3 Kabul Testi:
    Tablodaki 5 kabul senaryosunu ve katalog destekli gerçek sayfa/Excel hücre çözümlemesini doğrular:
    1) Doğru PDF ve sürüm, alıntı Sayfa 7'de, atıf Sayfa 2'ye -> belge başarılı (`passed`), konum ve konuma dayanan alıntı başarısız (`failed`).
    2) Excel'de aynı sayı (`100.000 TL`) iki sayfada/hücrede var, alıntılanan hücre başka satıra ait -> yanlış hücreye bağlı iddia doğrulanmamalı (`failed`).
    3) Kaynak `"100.000 TL"`, yanıt `"10.000 TL"` veya kaynak `"ödeme onaylanmadı"`, yanıt `"ödeme onaylandı"` -> ortak kelimelere rağmen ilgili iddia başarısız (`failed`).
    4) Sürüm belirlenemiyor (`version_id=None`) veya kaynak izi ilgisiz bir belgeye gidiyor -> aktif sürümle otomatik doldurulmamalı (`unverifiable` / `failed`).
    5) Doğru sürüm, sayfa/hücre, dolu alıntı ve doğru iddia -> 5 ölçütün her biri ayrı başarılı (`passed`).
    """
    from scripts.evaluate_eg2_pilot import evaluate_hit_grounding_details, run_diagnostic_grounding_checks

    # 1) Sabit tanılayıcı 5 senaryo paketini çalıştır
    diag = run_diagnostic_grounding_checks(catalog=None)
    assert diag["right_doc_wrong_page"]["passed"] is True
    assert diag["excel_same_number_wrong_cell"]["passed"] is True
    assert diag["wrong_amount_claim_rejected"]["passed"] is True
    assert diag["polarity_inversion_claim_rejected"]["passed"] is True
    assert diag["missing_version_not_autofilled"]["passed"] is True
    assert diag["trace_to_unrelated_doc_rejected"]["passed"] is True
    assert diag["all_valid_reference_case"]["passed"] is True

    crit_summary = diag["fixture_criteria_summary"]
    assert crit_summary["retrieval_hit"]["passed"] == 7
    assert crit_summary["version_accuracy"]["unverifiable"] >= 1
    assert crit_summary["version_accuracy"]["failed"] >= 1
    assert crit_summary["location_accuracy"]["failed"] >= 2
    assert crit_summary["location_excerpt_grounding"]["failed"] >= 1
    assert crit_summary["claim_support"]["failed"] >= 5

    # 2) Gerçek SQLite kataloğu üzerinde çok sayfalı PDF ve çok hücreli Excel doğrulaması
    cat = CatalogModel(tmp_path / "fix3_grounding.db")
    try:
        pdf_doc_id = 10
        pdf_ver_id = 100
        xls_doc_id = 20
        xls_ver_id = 200
        with cat.atomic():
            cat._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES (?, ?, 'sartname.pdf', '.pdf', 2048, '2026-11-20T00:00:00Z', 'pdf_sha_v1', 'teknik', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """,
                (pdf_doc_id, str(tmp_path / "sartname.pdf")),
            )
            cat._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES (?, ?, 1, 'pdf_sha_v1', 2048, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """,
                (pdf_ver_id, pdf_doc_id),
            )
            cat._conn.execute(
                """
                INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number, section_id, section_title)
                VALUES (?, ?, 0, ?, ?, 0, 90, 2, 'sec-2', 'GENEL HÜKÜMLER')
                """,
                (
                    pdf_doc_id,
                    pdf_ver_id,
                    "Sayfa 2 metni: Şantiye kurulumu ve iş programı idareye teslim edilir.",
                    "sayfa 2 metni santiye kurulumu ve is programi idareye teslim edilir",
                ),
            )
            cat._conn.execute(
                """
                INSERT INTO chunks (doc_id, version_id, chunk_index, text, normalized_text, char_start, char_end, page_number, section_id, section_title)
                VALUES (?, ?, 1, ?, ?, 91, 220, 7, 'sec-7', 'KAZIK KAYITLARI')
                """,
                (
                    pdf_doc_id,
                    pdf_ver_id,
                    "Sayfa 7 metni: Her delme kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
                    "sayfa 7 metni her delme kazik icin kazik numarasi ust alt kot ve cap kayitlari tutulacaktir",
                ),
            )

            cat._conn.execute(
                """
                INSERT INTO documents (id, file_path, file_name, extension, size_bytes, modified_at, sha256, category, confidentiality, health_status, is_indexed, is_deleted, indexed_at)
                VALUES (?, ?, 'mizan.xlsx', '.xlsx', 4096, '2026-11-20T00:00:00Z', 'xls_sha_v1', 'finans', 'internal', 'healthy', 1, 0, '2026-11-20T00:00:00Z')
                """,
                (xls_doc_id, str(tmp_path / "mizan.xlsx")),
            )
            cat._conn.execute(
                """
                INSERT INTO document_versions (id, doc_id, version_number, sha256, size_bytes, modified_at, is_active, recorded_at)
                VALUES (?, ?, 1, 'xls_sha_v1', 4096, '2026-11-20T00:00:00Z', 1, '2026-11-20T00:00:00Z')
                """,
                (xls_ver_id, xls_doc_id),
            )

        q_pdf = {
            "expected_doc_ids": [pdf_doc_id],
            "expected_file_names": ["sartname.pdf"],
            "expected_page": 7,
            "expected_section": "KAZIK KAYITLARI",
            "expected_version_id": pdf_ver_id,
        }
        # Sayfa 7'deki cümleyi Sayfa 2 atfıyla gönder -> konum ve o konuma dayanan alıntı başarısız olmalı!
        res_wrong_page_live = evaluate_hit_grounding_details(
            cat,
            q_pdf,
            [
                {
                    "doc_id": pdf_doc_id,
                    "version_id": pdf_ver_id,
                    "file_name": "sartname.pdf",
                    "page_number": 2,
                    "section_title": "KAZIK KAYITLARI",
                    "excerpt": "Her delme kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
                }
            ],
            answer_text="Her delme kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
        )
        assert res_wrong_page_live["retrieval_status"] == "passed"
        assert res_wrong_page_live["version_status"] == "passed"
        assert res_wrong_page_live["location_status"] == "failed"
        assert res_wrong_page_live["excerpt_status"] == "failed"
        assert res_wrong_page_live["claim_status"] == "failed"

        # Sayfa 7 atfıyla gönder -> tüm ölçütler başarılı olmalı!
        res_right_page_live = evaluate_hit_grounding_details(
            cat,
            q_pdf,
            [
                {
                    "doc_id": pdf_doc_id,
                    "version_id": pdf_ver_id,
                    "file_name": "sartname.pdf",
                    "page_number": 7,
                    "section_title": "KAZIK KAYITLARI",
                    "excerpt": "Her delme kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
                }
            ],
            answer_text="Her delme kazık için kazık numarası, üst/alt kot ve çap kayıtları tutulacaktır.",
        )
        assert res_right_page_live["retrieval_status"] == "passed"
        assert res_right_page_live["version_status"] == "passed"
        assert res_right_page_live["location_status"] == "passed"
        assert res_right_page_live["excerpt_status"] == "passed"
        assert res_right_page_live["claim_status"] == "passed"

        # b) Gerçek Excel `cells` kaydında aynı sayının (100.000 TL) iki farklı satırda yer alması
        with cat.atomic():
            excel_cells = [
                (xls_doc_id, xls_ver_id, "Odemeler", "A2", 2, 1, "Demirbaş Alımı", "text", "Kalem", "Demirbaş Alımı"),
                (xls_doc_id, xls_ver_id, "Odemeler", "B2", 2, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                (xls_doc_id, xls_ver_id, "Odemeler", "C2", 2, 3, "Ödeme onaylandı", "text", "Durum", "Ödeme onaylandı"),
                (xls_doc_id, xls_ver_id, "Odemeler", "A3", 3, 1, "Kira Bedeli", "text", "Kalem", "Kira Bedeli"),
                (xls_doc_id, xls_ver_id, "Odemeler", "B3", 3, 2, "100.000 TL", "text", "Tutar", "100.000 TL"),
                (xls_doc_id, xls_ver_id, "Odemeler", "C3", 3, 3, "Ödeme onaylanmadı", "text", "Durum", "Ödeme onaylanmadı"),
            ]
            cat._conn.executemany(
                """
                INSERT INTO cells (doc_id, version_id, sheet_name, cell_address, row_index, col_index, raw_value, data_type, column_header, cached_value)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                excel_cells,
            )
        q_xls = {
            "expected_doc_ids": [xls_doc_id],
            "expected_file_names": ["mizan.xlsx"],
            "expected_sheet": "Odemeler",
            "expected_cell": "B3",
            "expected_version_id": xls_ver_id,
        }
        res_xls_wrong_cell = evaluate_hit_grounding_details(
            cat,
            q_xls,
            [
                {
                    "doc_id": xls_doc_id,
                    "version_id": xls_ver_id,
                    "file_name": "mizan.xlsx",
                    "sheet_name": "Odemeler",
                    "cell_address": "B2",
                    "excerpt": "Demirbaş Alımı | 100.000 TL",
                }
            ],
            answer_text="Kira Bedeli tutarı 100.000 TL olup ödeme onaylanmadı.",
        )
        assert res_xls_wrong_cell["retrieval_status"] == "passed"
        assert res_xls_wrong_cell["location_status"] == "failed"
        assert res_xls_wrong_cell["claim_status"] == "failed"

        # Doğru hücre (B3) gösterildiğinde fakat yanıtta "ödeme onaylandı" denildiğinde (kaynakta B3 satırı "Ödeme onaylanmadı") claim_status="failed" olmalı!
        res_xls_right_cell_wrong_polarity = evaluate_hit_grounding_details(
            cat,
            q_xls,
            [
                {
                    "doc_id": xls_doc_id,
                    "version_id": xls_ver_id,
                    "file_name": "mizan.xlsx",
                    "sheet_name": "Odemeler",
                    "cell_address": "B3",
                    "excerpt": "Kira Bedeli | 100.000 TL | Ödeme onaylanmadı",
                }
            ],
            answer_text="Kira Bedeli tutarı 100.000 TL olup ödeme onaylandı.",
        )
        assert res_xls_right_cell_wrong_polarity["location_status"] == "passed"
        assert res_xls_right_cell_wrong_polarity["excerpt_status"] == "passed"
        assert res_xls_right_cell_wrong_polarity["claim_status"] == "failed"
    finally:
        cat.close()


def test_profile_switch_skips_closed_and_unrelated_listeners_and_reloads_vm_engine_once(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Kapatılan veya farklı profile bağlı dinleyicilerin profil geçişinde yeniden yüklenmediğini
    ve açık `MainViewModel.engine` örneğinin yalnızca tek kez yenilendiğini doğrular.
    """
    import json
    from services import profile_switch_service as pss

    archive = tmp_path / "archive_listeners"
    archive.mkdir()
    (archive / "ornek.md").write_text("# Deneme\nTemel sondaj verisi.\n", encoding="utf-8")

    leg_db = tmp_path / "lst_leg.db"
    leg_qd = tmp_path / "lst_leg.qdrant"
    eg2_db = tmp_path / "lst_eg2.db"
    eg2_qd = tmp_path / "lst_eg2.qdrant"
    cfg_path = tmp_path / "lst_profile.json"

    leg_digest = "aaaa1111222233334444555566667777888899990000aaaabbbbccccddddeeee"
    eg2_digest = "c21dd30c1e38444d3b4faa091407b6fa97221447b4965d74931d43d7f09bbbfd"

    cfg_path.write_text(
        json.dumps(
            {
                "active_profile": "temp_eg2",
                "profiles": {
                    "temp_legacy": {
                        "db_path": str(leg_db),
                        "qdrant_path": str(leg_qd),
                        "collection_name": "lst_leg_col",
                        "embedding_model": "embeddinggemma:latest",
                        "expected_dim": 768,
                        "model_digest": leg_digest,
                    },
                    "temp_eg2": {
                        "db_path": str(eg2_db),
                        "qdrant_path": str(eg2_qd),
                        "collection_name": "lst_eg2_col",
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
    monkeypatch.setattr("models.settings_model.DEFAULT_PROFILE_PATH", cfg_path)
    monkeypatch.setattr(OllamaModel, "is_available", lambda self: True)

    def _patched_embed(_self: OllamaModel, texts: list[str], **_kwargs: Any) -> tuple[list[list[float]], str]:
        val = 0.17 if "embeddinggemma-2" in _self.embedding_model else 0.37
        _self.last_embedding_dim = 768
        _self.last_embed_model_used = _self.embedding_model
        _self.last_embed_model_digest = eg2_digest if "embeddinggemma-2" in _self.embedding_model else leg_digest
        _self.last_embed_used_fallback = False
        return [[val] * 768 for _ in texts], _self.embedding_model

    monkeypatch.setattr(OllamaModel, "embed_texts", _patched_embed)
    monkeypatch.setattr(
        OllamaModel,
        "get_live_embedding_digest",
        lambda self, force_refresh=False, cache_ttl_sec=5.0: (
            eg2_digest if "embeddinggemma-2" in self.embedding_model else leg_digest
        ),
    )

    eng_leg = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_legacy")
    eng_leg.scan_and_index([archive])
    sync_catalog_vectors(
        catalog=eng_leg.catalog,
        ollama=eng_leg.ollama,
        vector_store=eng_leg.vector_store,
        reindex_all=True,
        model_digest=leg_digest,
    )
    eng_leg.close()

    CatalogModel.clone_sqlite_candidate(leg_db, eg2_db, overwrite=True)
    eng_eg2 = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), profile_name="temp_eg2")
    sync_catalog_vectors(
        catalog=eng_eg2.catalog,
        ollama=eng_eg2.ollama,
        vector_store=eng_eg2.vector_store,
        reindex_all=True,
        model_digest=eg2_digest,
    )
    eng_eg2.close()

    # İzole özel DB motoru + kapatılan motor + canlı VM oluştur
    custom_eng = EngineModel(security_policy=SecurityPolicy(allowed_roots=[archive]), db_path=tmp_path / "custom_only.db")
    closed_vm = MainViewModel(allowed_roots=[archive], profile_name="temp_eg2")
    closed_vm.close()
    live_vm = MainViewModel(allowed_roots=[archive], profile_name="temp_eg2")

    reload_calls: list[int] = []
    orig_engine_reload = EngineModel.reload_runtime_profile

    def _spy_engine_reload(self_eng: EngineModel, *args: Any, **kwargs: Any) -> dict[str, Any]:
        reload_calls.append(id(self_eng))
        return orig_engine_reload(self_eng, *args, **kwargs)

    monkeypatch.setattr(EngineModel, "reload_runtime_profile", _spy_engine_reload)

    try:
        with pss._LISTENERS_LOCK:
            live_refs = [r() for r in pss._RUNTIME_LISTENERS if r() is not None]
        assert closed_vm not in live_refs
        assert closed_vm.engine not in live_refs
        assert eng_leg not in live_refs
        assert live_vm in live_refs

        sw = pss.switch_embedding_profile(
            to_profile="temp_legacy",
            from_profile="temp_eg2",
            profile_path=cfg_path,
            reconcile_writes=True,
        )
        assert sw["runtime_verification"]["verified_ok"] is True
        assert sw["runtime_verification"]["reloaded_runtime_instances"] == 1
        assert reload_calls == [id(live_vm.engine)]
        assert Path(custom_eng.catalog.db_path).resolve() == (tmp_path / "custom_only.db").resolve()
    finally:
        live_vm.close()
        custom_eng.close()


def test_deferred_qdrant_warmup_and_fast_status(tmp_path: Path, monkeypatch):
    import threading
    from qdrant_client import QdrantClient

    db_path = tmp_path / "warmup_test.db"
    qdrant_path = tmp_path / "warmup_test.qdrant"
    gate = threading.Event()
    orig_connect = VectorStoreService._connect

    def _gated_connect(self):
        gate.wait(timeout=5.0)
        self._client = QdrantClient(path=str(qdrant_path))
        self._client_lock = threading.RLock()
        self.enabled = True
        self.mode = "embedded"

    monkeypatch.setattr(VectorStoreService, "_connect", _gated_connect)

    ready_fired = threading.Event()
    vs = VectorStoreService(
        db_path=db_path,
        qdrant_path=qdrant_path,
        defer_connect=True,
        on_ready_callback=lambda: ready_fired.set(),
    )
    try:
        assert vs.is_warming_up() is True
        st_warming = vs.status(include_level_counts=False)
        assert st_warming["warming_up"] is True
        assert st_warming["mode"] == "warming_up"
        assert st_warming["level_counts"] is None
        assert vs.total_points() == 0
        assert vs.collection_dim() is None

        # Arka plan ısınması tamamlandığında bekleyen operasyonel çağrılar gerçek istemciyi kullanabilmeli
        gate.set()
        assert vs.ensure_ready(timeout=5.0) is True
        assert ready_fired.wait(timeout=2.0) is True
        assert vs.is_warming_up() is False
        st_ready = vs.status(include_level_counts=False)
        assert st_ready["warming_up"] is False
        assert st_ready["enabled"] is True
        assert st_ready["level_counts"] is None
    finally:
        gate.set()
        monkeypatch.setattr(VectorStoreService, "_connect", orig_connect)
        vs.close()

    from viewmodels.main_viewmodel import MainViewModel

    vm = MainViewModel(db_path=":memory:", defer_vector_connect=False)
    try:
        anon_status = vm.get_system_status(include_archive_details=False)
        assert anon_status["vector_status_code"] == "restricted"
        assert anon_status["allowed_roots"] == []
        assert anon_status["catalog"]["total_documents"] == 0
    finally:
        vm.close()

