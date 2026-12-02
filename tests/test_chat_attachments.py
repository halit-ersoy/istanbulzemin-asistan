"""Sohbete harici dosya yükleme, sürükle-bırak arayüzü ve ek dosya analizi testleri."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import zipfile

from fastapi.testclient import TestClient

from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


def _make_client(tmp_path: Path) -> tuple[TestClient, MainViewModel]:
    archive = tmp_path / "archive"
    archive.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive], db_path=tmp_path / "attachments.db")
    app = create_app(vm)
    return TestClient(app), vm


def test_upload_various_external_file_types_and_persist_in_chat(tmp_path: Path) -> None:
    client, vm = _make_client(tmp_path)
    try:
        # 1) Dosya adı eksikse 400 dönmeli
        bad_resp = client.post("/api/chats/attachments", content=b"merhaba")
        assert bad_resp.status_code == 400

        # 2) Ham ikili yükleme: Python / metin dosyası
        py_code = b"def kazik_hesap(n):\n    return n * 42\n# Ikitelli santiyesi notu\n"
        r_py = client.post(
            "/api/chats/attachments?file_name=hesap_modulu.py",
            headers={"Content-Type": "text/x-python"},
            content=py_code,
        )
        assert r_py.status_code == 200
        d_py = r_py.json()
        assert d_py["attachment_id"]
        assert d_py["file_name"] == "hesap_modulu.py"
        assert d_py["extension"] == ".py"
        assert d_py["size_bytes"] == len(py_code)

        # 3) JSON yükleme: ZIP arşivi (içerik listesi + metin özeti)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("rapor/ozet.txt", "Toplam ankraj uzunlugu 18.5 m olarak olculdu.")
        zip_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        r_zip = client.post(
            "/api/chats/attachments",
            json={"file_name": "saha_paketi.zip", "content_base64": zip_b64},
        )
        assert r_zip.status_code == 200
        d_zip = r_zip.json()
        assert d_zip["extension"] == ".zip"

        # 4) Herhangi bir ikili (.bin) dosya
        bin_bytes = b"\x00\x01\x02BINHDR_KAZIK_300CM\x00\xff\xfe\x10"
        r_bin = client.post(
            "/api/chats/attachments?file_name=sensor_dump.bin",
            headers={"Content-Type": "application/octet-stream"},
            content=bin_bytes,
        )
        assert r_bin.status_code == 200
        d_bin = r_bin.json()
        assert d_bin["extension"] == ".bin"

        # 5) Hem metin hem ek dosya boş ise 422 dönmeli
        empty_ask = client.post("/api/assistant/ask", json={"question": "   "})
        assert empty_ask.status_code == 422

        # 6) Çevrimdışı model sağlayıcısını bağlayarak /api/assistant/ask'ta dosya içeriğinin prompta girdiğini doğrula
        captured_prompts: list[str] = []
        prov = install_offline_mock_provider(vm)

        def _fake_stream(prompt: str, **kwargs):
            captured_prompts.append(prompt)
            yield {
                "type": "token",
                "delta": (
                    "Ekli dosyadaki bilgilere göre `kazik_hesap` fonksiyonu 42 katsayısını kullanmaktadır "
                    "[Kaynak: hesap_modulu.py]. ZIP paketindeki ankraj uzunluğu ise 18.5 m olarak "
                    "görülmektedir [Kaynak: saha_paketi.zip]."
                ),
            }

        prov.stream_ollama_api = _fake_stream  # type: ignore[method-assign]

        # Soru metni olmadan sadece dosya ekiyle gönderim (kalıcı oturum içinde)
        chat_resp = client.post("/api/chats", json={"title": "Ekli Dosya Testi", "mode": "assistant"})
        assert chat_resp.status_code == 200
        sid = chat_resp.json()["id"]

        ask_resp = client.post(
            "/api/assistant/ask",
            json={
                "question": "",
                "session_id": sid,
                "allow_archive_search": False,
                "allow_web_search": False,
                "attachment_ids": [d_py["attachment_id"], d_zip["attachment_id"], d_bin["attachment_id"]],
            },
        )
        assert ask_resp.status_code == 200
        payload = ask_resp.json()
        assert payload["status"] == "completed", f"Unexpected payload: {payload}"
        assert captured_prompts
        prompt_text = captured_prompts[-1]
        assert "EKLİ KULLANICI DOSYALARI" in prompt_text
        assert "hesap_modulu.py" in prompt_text
        assert "kazik_hesap" in prompt_text
        assert "18.5 m" in prompt_text
        assert "BINHDR_KAZIK_300CM" in prompt_text

        citations = payload.get("citations") or []
        att_cites = [c for c in citations if c.get("source_type") == "attached"]
        assert att_cites
        assert any(c.get("attachment_id") == d_py["attachment_id"] for c in att_cites)

        # 7) Oturum yeniden yüklendiğinde kullanıcı mesajında ek dosya listesi korunmalı
        sess_resp = client.get(f"/api/chats/{sid}")
        assert sess_resp.status_code == 200
        msgs = sess_resp.json()["messages"]
        user_msgs = [m for m in msgs if m["role"] == "user"]
        assert user_msgs
        saved_atts = user_msgs[-1].get("attachments") or []
        saved_names = {a["file_name"] for a in saved_atts}
        assert {"hesap_modulu.py", "saha_paketi.zip", "sensor_dump.bin"} <= saved_names
    finally:
        vm.close()


def test_stream_endpoint_supports_attachment_only_turn(tmp_path: Path) -> None:
    client, vm = _make_client(tmp_path)
    try:
        r_txt = client.post(
            "/api/chats/attachments?file_name=notlar.txt",
            headers={"Content-Type": "text/plain"},
            content="Zemin sınıfı ZC ve taşıma gücü 320 kPa olarak belirlenmiştir.".encode("utf-8"),
        )
        assert r_txt.status_code == 200
        att_id = r_txt.json()["attachment_id"]

        prov = install_offline_mock_provider(vm)

        def _fake_stream(prompt: str, **kwargs):
            assert "320 kPa" in prompt
            yield {"type": "token", "delta": "Zemin sınıfı ZC ve taşıma gücü 320 kPa [Kaynak: notlar.txt]."}

        prov.stream_ollama_api = _fake_stream  # type: ignore[method-assign]

        with client.stream(
            "POST",
            "/api/assistant/stream",
            json={
                "question": "",
                "allow_archive_search": False,
                "allow_web_search": False,
                "attachment_ids": [att_id],
            },
        ) as resp:
            assert resp.status_code == 200
            events = [json.loads(line) for line in resp.iter_lines() if line.strip()]

        done_events = [e for e in events if e.get("type") == "done"]
        assert len(done_events) == 1
        done_payload = done_events[0]["payload"]
        assert "320 kPa" in done_payload["answer_text"]
        assert any(
            c.get("source_type") == "attached" and c.get("attachment_id") == att_id
            for c in (done_payload.get("citations") or [])
        )
    finally:
        vm.close()


def test_ui_templates_and_js_attachment_and_model_header_contract() -> None:
    root = Path(__file__).resolve().parents[1]
    html = (root / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (root / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")

    # Top-left model trigger must not render thinking pill
    assert "studio-model-think-pill" not in html
    assert "studio-model-think-pill" not in js

    # Popover, file input (any file type: no accept attr), drag-and-drop overlay, and non-required #query
    assert 'id="composer-attach-trigger"' in html
    assert 'id="composer-attach-popover"' in html
    assert 'id="chat-file-input" type="file" multiple hidden' in html
    assert 'id="chat-drop-overlay"' in html
    assert 'id="composer-attachments"' in html
    assert 'id="query" rows="1" placeholder="Bir soru sorun..." maxlength="12000"></textarea>' in html

    # Strict CSP / DOM safety: no .innerHTML anywhere in dashboard.js
    assert ".innerHTML" not in js
