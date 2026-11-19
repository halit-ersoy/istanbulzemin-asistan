"""İstanbulzemin AI — Faz 4: Qdrant Vektör Veritabanı ve EmbeddingGemma Doğrulama Testleri."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import httpx

from models.catalog_model import CatalogModel
from models.engine_model import EngineModel
from models.ollama_model import OllamaModel
from models.schemas import SecurityPolicy
from services.backup_service import BackupService
from services.vector_store_service import VectorStoreService, sync_catalog_vectors
from viewmodels.main_viewmodel import MainViewModel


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

    monkeypatch.setattr(engine.ollama, "embed_texts", spy_embed_texts)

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
        monkeypatch.setattr(engine.ollama, "is_available", lambda: True)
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
