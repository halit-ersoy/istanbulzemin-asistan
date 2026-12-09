from datetime import datetime, timedelta, timezone
from pathlib import Path
import threading
from unittest.mock import Mock
from types import SimpleNamespace

import pytest

from models.catalog_model import CatalogModel
from models.schemas import SecurityPolicy
from services.archive_watcher_service import ArchiveWatcherService, archive_index_window


ISTANBUL = timezone(timedelta(hours=3))


@pytest.mark.parametrize(
    ("day", "hour", "minute", "is_open"),
    [(7, 7, 59, True), (7, 8, 0, False), (7, 21, 59, False), (7, 22, 0, True),
     (12, 12, 0, False), (12, 22, 0, True), (13, 12, 0, True), (14, 8, 0, False)],
)
def test_archive_index_window(day, hour, minute, is_open):
    local = datetime(2026, 12, day, hour, minute, tzinfo=ISTANBUL)
    assert archive_index_window(local.astimezone(timezone.utc)) == (
        is_open, None if is_open else local.replace(hour=22, minute=0)
    )


def test_scheduled_archive_scan_resumes_same_run_and_preserves_manual_pause(tmp_path: Path):
    root = tmp_path / "archive"
    root.mkdir()
    (root / "belge.txt").write_text("Arşiv kaydı", encoding="utf-8")
    cat = CatalogModel(tmp_path / "catalog.db")
    engine = SimpleNamespace(
        catalog=cat, runtime_profile={}, vector_store=None,
        security_policy=SecurityPolicy(allowed_roots=[root]),
        ollama=SimpleNamespace(embedding_model="test", expected_model_digest=None),
    )
    now = datetime(2026, 12, 12, 12, tzinfo=ISTANBUL)

    def new_watcher():
        return ArchiveWatcherService(
            engine, indexing_schedule=True, clock=lambda: now, force_polling=True
        )

    watcher = new_watcher()
    try:
        run = watcher.start_background_scan([root])
        run_id = run["run_id"]
        assert run["status"] == "paused"
        assert not run["discovery_complete"]
        assert watcher.reconcile_sources()["deferred"]
        assert watcher.get_worker_state()["next_indexing_start"] == "2026-12-12T22:00:00+03:00"
        assert watcher.get_worker_state()["pause_reason"] == "schedule"

        watcher.stop()
        watcher = new_watcher()
        watcher._start_discovery_worker = Mock()
        watcher.start(run_startup_reconcile=False)
        assert watcher.get_worker_state()["pause_reason"] == "schedule"

        now = datetime(2026, 12, 12, 22, tzinfo=ISTANBUL)
        watcher._apply_index_schedule()
        assert cat.get_archive_run(run_id)["status"] == "discovering"
        watcher._start_discovery_worker.assert_called_once_with(
            run_id, [root], "initial_scan", wait_for_discovery=False
        )

        now = datetime(2026, 12, 14, 8, tzinfo=ISTANBUL)
        assert watcher._is_cancelled()
        watcher._apply_index_schedule()
        assert cat.get_archive_run(run_id)["status"] == "paused"
        assert watcher.get_worker_state()["pause_reason"] == "schedule"
        watcher.pause(wait=False)

        watcher.stop()
        watcher = new_watcher()
        now = datetime(2026, 12, 14, 22, tzinfo=ISTANBUL)
        watcher.start(run_startup_reconcile=False)
        watcher._apply_index_schedule()
        assert watcher.get_worker_state()["pause_reason"] == "manual"
        assert watcher.get_worker_state()["is_paused"]
        assert cat.get_archive_run(run_id)["status"] == "paused"
    finally:
        watcher.stop()
        cat.close()


def test_incomplete_vector_restore_is_retried_even_if_collection_now_exists(tmp_path):
    cat = CatalogModel(tmp_path / "catalog.db")
    store = Mock(collection_name="archive", enabled=True)
    store.collection_exists.return_value = True
    store.sync_from_catalog.side_effect = [{"cancelled": True}, {"synced": 20}]
    watcher = ArchiveWatcherService(
        SimpleNamespace(catalog=cat, vector_store=store), indexing_schedule=True,
        clock=lambda: datetime(2026, 12, 13, 12, tzinfo=ISTANBUL),
    )
    try:
        cat._conn.execute(
            "INSERT INTO archive_index_control (id, pause_reason, seed_collection) VALUES (1, '', 'archive')"
        )
        cat._conn.commit()
        assert not watcher._seed_archive_vectors(cat)
        assert watcher._seed_archive_vectors(cat)
        assert watcher._seed_archive_vectors(cat)
        assert store.sync_from_catalog.call_count == 2
    finally:
        cat.close()




def test_daytime_ingestion_yields_to_search_and_night_ignores_cooldown(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    cat = CatalogModel(tmp_path / "catalog.db")
    ollama = SimpleNamespace(interactive_query_active=True)
    engine = SimpleNamespace(
        catalog=cat, vector_store=None, ollama=ollama,
        security_policy=SecurityPolicy(allowed_roots=[root]),
    )
    now = datetime(2026, 12, 12, 12, tzinfo=ISTANBUL)
    watcher = ArchiveWatcherService(engine, daytime_throttle=True, clock=lambda: now, force_polling=True)
    first = threading.Event()
    second = threading.Event()
    jobs = iter([{"id": 1}, {"id": 2}])
    watcher._next_ready_queue_item = Mock(side_effect=lambda _cat: next(jobs, None))
    watcher._process_one_item = Mock(side_effect=lambda _cat, item: (first if item["id"] == 1 else second).set())
    try:
        cat._conn.execute("INSERT INTO archive_index_control (id, pause_reason) VALUES (1, 'schedule')")
        cat._conn.commit()
        watcher.start(run_startup_reconcile=False)
        watcher._apply_index_schedule()
        state = watcher.get_worker_state()
        assert state["indexing_mode"] == "low"
        assert state["indexing_window_open"] and not state["is_paused"]
        assert state["waiting_for_search"]
        assert not first.wait(0.3)

        ollama.interactive_query_active = False
        assert first.wait(2)
        assert not second.wait(0.4)

        now = datetime(2026, 12, 12, 22, tzinfo=ISTANBUL)
        assert second.wait(2)
        assert watcher.get_worker_state()["indexing_mode"] == "full"

        now = datetime(2026, 12, 13, 12, tzinfo=ISTANBUL)
        assert watcher.get_worker_state()["indexing_mode"] == "full"
        watcher.pause()
        watcher._apply_index_schedule()
        assert watcher.get_worker_state()["pause_reason"] == "manual"
        assert watcher.get_worker_state()["is_paused"]
    finally:
        watcher.stop()
        cat.close()
