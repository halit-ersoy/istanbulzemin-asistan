"""İstanbulzemin AI — Gmail API HTTP 429 / Kota Koruması, Ara Kayıt ve Soğuma Testleri."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from services.mail_assistant_service import LEGACY_OWNER_USER_ID
from services.mail_connector import GmailRateLimitError, MailConnector
from tests.test_mail_assistant import _install_fast_deterministic_embeddings, _make_raw_mime
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _b64url_mime(raw_bytes: bytes) -> str:
    return base64.urlsafe_b64encode(raw_bytes).decode("ascii").rstrip("=")


def test_gmail_fetch_history_retries_429_403_and_incremental_history(monkeypatch: Any) -> None:
    calls: list[str] = []
    sent_raw = _b64url_mime(
        _make_raw_mime(
            sender="Zeynep <zeynep@istanbulzemin.com>",
            to="musteri@ornek.com",
            subject="Teklif",
            body_text="Teklifimiz ektedir.",
            message_id="<sent-g-1@istanbulzemin.com>",
        )
    )
    inbox_raw = _b64url_mime(
        _make_raw_mime(
            sender="Müşteri <musteri@ornek.com>",
            to="zeynep@istanbulzemin.com",
            subject="Proje Talebi",
            body_text="Detay paylaşabilir misiniz?",
            message_id="<in-g-1@ornek.com>",
        )
    )

    state = {"sent_list": 0, "sent_get": 0, "history_404": False}

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        q = dict(request.url.params)
        calls.append(f"{request.method} {path}?{request.url.query.decode('utf-8') if isinstance(request.url.query, bytes) else request.url.query}")

        if path.endswith("/messages") and q.get("labelIds") == "SENT":
            state["sent_list"] += 1
            if state["sent_list"] == 1:
                return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Rate Limit Exceeded"}}, headers={"Retry-After": "2"})
            return httpx.Response(200, json={"messages": [{"id": "gid-sent-1"}]})

        if path.endswith("/messages") and q.get("labelIds") == "INBOX":
            return httpx.Response(200, json={"messages": [{"id": "gid-in-1"}]})

        if path.endswith("/messages/gid-sent-1"):
            state["sent_get"] += 1
            if state["sent_get"] == 1:
                return httpx.Response(403, json={"error": {"status": "PERMISSION_DENIED", "message": "userRateLimitExceeded"}})
            return httpx.Response(200, json={"id": "gid-sent-1", "threadId": "thr-1", "labelIds": ["SENT"], "historyId": "2040", "raw": sent_raw})

        if path.endswith("/messages/gid-in-1"):
            return httpx.Response(200, json={"id": "gid-in-1", "threadId": "thr-2", "labelIds": ["INBOX", "UNREAD"], "historyId": "2050", "raw": inbox_raw})

        if path.endswith("/history"):
            if state["history_404"]:
                return httpx.Response(404, json={"error": {"status": "NOT_FOUND", "message": "Start history id too old"}})
            return httpx.Response(200, json={"historyId": "2060", "history": []})

        return httpx.Response(404, json={"error": {"message": "unexpected"}})

    real_client = httpx.Client
    transport = httpx.MockTransport(_handler)
    monkeypatch.setattr("services.mail_connector.httpx.Client", lambda *a, **k: real_client(transport=transport))

    sleeps: list[float] = []
    creds = {
        "oauth_client_id": "cid",
        "oauth_client_secret": "csec",
        "oauth_refresh_token": "rtok",
        "oauth_access_token": "ya29.valid",
        "oauth_expires_at": 9999999999.0,
    }
    res1 = MailConnector.fetch_history(
        provider_type="google_workspace_oauth",
        email_address="zeynep@istanbulzemin.com",
        config={},
        credentials=creds,
        existing_uids=set(),
        limit_per_folder=100,
        sleep_fn=sleeps.append,
        per_message_delay_sec=0.0,
    )
    assert len(res1["messages"]) == 2
    assert res1["updated_config"]["gmail_history_id"] == "2050"
    assert len(sleeps) >= 2

    # 2. tur: known ve gmail_history_id varsa /history kullanılır (ek /messages listesi çağrılmaz)
    calls.clear()
    known = {("sent", "gid-sent-1"), ("inbox", "gid-in-1")}
    res2 = MailConnector.fetch_history(
        provider_type="google_workspace_oauth",
        email_address="zeynep@istanbulzemin.com",
        config=res1["updated_config"],
        credentials=creds,
        existing_uids=known,
        limit_per_folder=100,
        sleep_fn=sleeps.append,
        per_message_delay_sec=0.0,
    )
    assert res2["messages"] == []
    assert res2["updated_config"]["gmail_history_id"] == "2060"
    assert len(calls) == 1 and "/history" in calls[0]

    # 3. tur: /history 404 (süresi dolmuş) olursa sessizce /messages fallback çalışır
    calls.clear()
    state["history_404"] = True
    res3 = MailConnector.fetch_history(
        provider_type="google_workspace_oauth",
        email_address="zeynep@istanbulzemin.com",
        config=res2["updated_config"],
        credentials=creds,
        existing_uids=known,
        limit_per_folder=100,
        sleep_fn=sleeps.append,
        per_message_delay_sec=0.0,
    )
    assert res3["messages"] == []
    assert any("/messages?" in c for c in calls)


def test_gmail_429_persists_partial_batch_http_429_and_viewmodel_cooldown(tmp_path: Path, monkeypatch: Any) -> None:
    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "gmail_429.db")
    _install_fast_deterministic_embeddings(vm)

    try:
        svc = vm.mail_vm.service
        acc_info = svc.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "google_workspace_oauth",
                "email_address": "info@istanbulzemin.com",
                "display_name": "Bilgi",
                "oauth_client_id": "cid",
                "oauth_client_secret": "csec",
                "oauth_refresh_token": "rtok",
                "is_shared": True,
            },
        )
        acc_yakup = svc.save_account(
            LEGACY_OWNER_USER_ID,
            {
                "provider_type": "google_workspace_oauth",
                "email_address": "yakup@istanbulzemin.com",
                "display_name": "Yakup",
                "oauth_client_id": "cid",
                "oauth_client_secret": "csec",
                "oauth_refresh_token": "rtok",
            },
        )

        # SENT 22 ileti başarılı indirilip ara kayıt (checkpoint) yapılsın, ardından INBOX listesi sürekli 429 dönsün
        sent_ids = [{"id": f"s-{i}"} for i in range(22)]
        raw_by_id = {
            f"s-{i}": _b64url_mime(
                _make_raw_mime(
                    sender="Bilgi <info@istanbulzemin.com>",
                    to=f"alici{i}@ornek.com",
                    subject=f"Bilgi Notu {i}",
                    body_text="Detay.",
                    message_id=f"<s-{i}@istanbulzemin.com>",
                )
            )
            for i in range(22)
        }

        def _handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            q = dict(request.url.params)
            if path.endswith("/messages") and q.get("labelIds") == "SENT":
                return httpx.Response(200, json={"messages": sent_ids})
            if path.endswith("/messages") and q.get("labelIds") == "INBOX":
                return httpx.Response(
                    429,
                    json={"error": {"status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded for quota metric 'Queries'"}},
                    headers={"Retry-After": "95"},
                )
            for sid, r_b64 in raw_by_id.items():
                if path.endswith(f"/messages/{sid}"):
                    return httpx.Response(200, json={"id": sid, "threadId": f"t-{sid}", "labelIds": ["SENT"], "historyId": "3000", "raw": r_b64})
            return httpx.Response(404)

        real_client = httpx.Client
        transport = httpx.MockTransport(_handler)
        monkeypatch.setattr("services.mail_connector.httpx.Client", lambda *a, **k: real_client(transport=transport))
        monkeypatch.setattr("services.mail_connector.time.sleep", lambda _s: None)

        # Token refresh mock (oauth_access_token eksik olduğu için doğrudan verelim)
        with vm.engine.catalog.atomic("seed_tok"):
            enc_tok = svc._cipher.encrypt_dict(
                {
                    "oauth_client_id": "cid",
                    "oauth_client_secret": "csec",
                    "oauth_refresh_token": "rtok",
                    "oauth_access_token": "ya29.valid",
                    "oauth_expires_at": 9999999999.0,
                }
            )
            vm.engine.catalog._conn.execute("UPDATE email_accounts SET encrypted_credentials = ?", (enc_tok,))

        app = create_app(vm, enforce_auth=False)
        client = TestClient(app)

        resp = client.post(f"/api/mail/accounts/{acc_info['id']}/sync", json={"process_new": False})
        assert resp.status_code == 429
        assert int(resp.headers.get("Retry-After") or "0") >= 95
        assert "429" in resp.json()["detail"]

        # 22 ileti 429 hatasına rağmen ara kayıtla SQLite'a yazılmış olmalı
        saved_sent = svc.list_messages(LEGACY_OWNER_USER_ID, account_id=acc_info["id"], folder_role="sent", limit=50)
        assert len(saved_sent) == 22
        acc_after = svc.list_accounts(LEGACY_OWNER_USER_ID)
        info_row = next(a for a in acc_after if a["id"] == acc_info["id"])
        assert "22" in (info_row["last_sync_message"] or "")

        # MailViewModel.run_poll_cycle_once: ilk hesap 429 alırsa aynı döngüde diğer Gmail hesabını da zorlamamalı (global cooldown)
        called_accounts: list[str] = []

        def _fake_sync(account_id: str, owner_user_id: str, **kwargs: Any) -> dict[str, Any]:
            called_accounts.append(account_id)
            raise GmailRateLimitError("HTTP 429", retry_after_sec=120.0)

        vm.mail_vm._rate_limit_until.clear()
        vm.mail_vm._gmail_global_cooldown_until = 0.0
        vm.engine.catalog._conn.execute("UPDATE email_accounts SET last_sync_at = NULL")
        monkeypatch.setattr(vm.mail_vm.service, "sync_account_history", _fake_sync)

        vm.mail_vm.run_poll_cycle_once(inter_account_delay_sec=0.0)
        assert len(called_accounts) == 1
        assert acc_info["id"] in vm.mail_vm._rate_limit_until or acc_yakup["id"] in vm.mail_vm._rate_limit_until
        # İkinci hemen ardışık döngü hiçbir hesabı çağırmamalı
        called_accounts.clear()
        vm.mail_vm.run_poll_cycle_once(inter_account_delay_sec=0.0)
        assert called_accounts == []
    finally:
        vm.close()
