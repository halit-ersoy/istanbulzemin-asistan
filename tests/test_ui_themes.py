"""İstanbulzemin AI — 6 Temalı Döngüsel Geçiş ve Tüm Site Uyum Testleri."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests._mock_model_helpers import install_offline_mock_provider
from viewmodels.main_viewmodel import MainViewModel
from views.web_view import create_app


ROOT = Path(__file__).resolve().parents[1]


def test_theme_static_csp_and_markup_invariants() -> None:
    html = (ROOT / "views" / "templates" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "views" / "static" / "dashboard.js").read_text(encoding="utf-8")
    css = (ROOT / "views" / "static" / "dashboard.css").read_text(encoding="utf-8")

    # CSP kuralları
    assert "style=" not in html
    assert "<style" not in html.lower()
    assert not re.search(r"\son[a-z]+\s*=", html, flags=re.IGNORECASE)
    assert ".innerHTML" not in js
    assert "function renderAnswer(value,sources=[])" in js

    # Ayrı ayrı tema düğmeleri olmamalı; yalnızca tek #theme-toggle-btn satırı bulunmalı
    assert 'id="theme-toggle-btn"' in html
    assert 'id="theme-picker-grid"' not in html
    assert "data-theme-choice=" not in html

    # 6 tema seçeneği JS ve CSS'te eksiksiz tanımlı olmalı
    for theme_id in ("obsidian", "cosmic", "emerald", "amber", "crimson", "daylight"):
        assert f"{theme_id}:" in js
        assert f'body[data-theme="{theme_id}"]' in css


def test_themes_browser_e2e_cyclic_switching_persistence_and_panels(tmp_path: Path) -> None:
    from tests.test_browser_question_cards_e2e import _CDPBrowser, _TestServer, _find_browser_exe

    exe = _find_browser_exe()
    if not exe:
        pytest.skip("Chrome veya Edge tarayıcı bulunamadı.")

    archive_dir = tmp_path / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    vm = MainViewModel(allowed_roots=[archive_dir], db_path=tmp_path / "themes_e2e.db")
    install_offline_mock_provider(vm)
    app = create_app(vm, enforce_auth=True)

    # Başlangıç: obsidian; her #theme-toggle-btn tıklamasında sırayla 6 tema arasında döner
    cycle_sequence = [
        ("cosmic", "Kozmik Mavi", "#090911"),
        ("emerald", "Zümrüt Saha", "#060e0c"),
        ("amber", "Altın Toprak", "#0d0a08"),
        ("crimson", "Yakut Kuvars", "#0f070a"),
        ("daylight", "Aydınlık", "#f2f5f9"),
        ("obsidian", "Saf Siyah", "#060709"),
    ]

    try:
        with _TestServer(app) as srv:
            with _CDPBrowser() as browser:
                browser.navigate(srv.base_url)
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )

                # Ayarlar çekmecesini aç ve ayrı swatch grid bulunmadığını doğrula
                browser.eval_js("document.getElementById('open-settings-sheet-btn')?.click()")
                assert browser.wait_for("document.getElementById('settings-sheet')?.open === true", timeout=5.0)
                assert browser.eval_js("document.getElementById('theme-picker-grid')") is None
                assert browser.eval_js("document.body.dataset.theme") == "obsidian"
                assert browser.eval_js("document.getElementById('theme-current-label')?.textContent") == "Saf Siyah"

                body_bgs: dict[str, str] = {}
                for theme_id, label, meta_color in cycle_sequence:
                    browser.eval_js("document.getElementById('theme-toggle-btn')?.click()")
                    assert browser.wait_for(
                        f"document.body.dataset.theme === '{theme_id}'",
                        timeout=5.0,
                    )
                    snapshot = browser.eval_js(
                        """
                        (() => {
                          const cs = getComputedStyle(document.body);
                          return {
                            bodyTheme: document.body.dataset.theme,
                            htmlTheme: document.documentElement.dataset.theme,
                            stored: localStorage.getItem('iz_ui_theme'),
                            label: document.getElementById('theme-current-label')?.textContent,
                            metaColor: document.querySelector('meta[name="theme-color"]')?.getAttribute('content'),
                            sheetStillOpen: document.getElementById('settings-sheet')?.open,
                            bodyBg: cs.backgroundColor,
                            scheme: cs.colorScheme
                          };
                        })()
                        """
                    )
                    assert snapshot["bodyTheme"] == theme_id
                    assert snapshot["htmlTheme"] == theme_id
                    assert snapshot["stored"] == theme_id
                    assert snapshot["label"] == label
                    assert snapshot["metaColor"] == meta_color
                    assert snapshot["sheetStillOpen"] is True
                    body_bgs[theme_id] = snapshot["bodyBg"]

                    if theme_id == "daylight":
                        daylight_metrics = browser.eval_js(
                            """
                            (() => {
                              const parseRgb = str => (str.match(/\\d+/g) || [0,0,0]).slice(0, 3).map(Number);
                              const lum = ([r, g, b]) => 0.2126*r + 0.7152*g + 0.0722*b;
                              const bcs = getComputedStyle(document.body);
                              const drawer = document.getElementById('workspace-menu');
                              const dcs = getComputedStyle(drawer);
                              const sheet = document.getElementById('settings-sheet');
                              const scs = getComputedStyle(sheet);
                              return {
                                bodyBgLum: lum(parseRgb(bcs.backgroundColor)),
                                bodyInkLum: lum(parseRgb(bcs.color)),
                                drawerBgLum: lum(parseRgb(dcs.backgroundColor)),
                                sheetBgLum: lum(parseRgb(scs.backgroundColor)),
                                scheme: bcs.colorScheme
                              };
                            })()
                            """
                        )
                        assert daylight_metrics["scheme"] == "light"
                        assert daylight_metrics["bodyBgLum"] > 210
                        assert daylight_metrics["bodyInkLum"] < 60
                        assert daylight_metrics["drawerBgLum"] > 220
                        assert daylight_metrics["sheetBgLum"] > 220

                # 6 temanın arka plan renkleri birbirinden tamamen farklı olmalı
                assert len(set(body_bgs.values())) == 6

                # #theme-toggle-btn ile Yakut Kuvars (crimson) temasına geç ve sayfa yenilemede kalıcılığı doğrula
                for target in ("cosmic", "emerald", "amber", "crimson"):
                    browser.eval_js("document.getElementById('theme-toggle-btn')?.click()")
                    assert browser.wait_for(f"document.body.dataset.theme === '{target}'", timeout=4.0)

                browser.eval_js("document.getElementById('settings-sheet-close')?.click()")
                browser.reload()
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )
                assert browser.eval_js("document.body.dataset.theme") == "crimson"
                assert browser.eval_js("document.getElementById('theme-current-label')?.textContent") == "Yakut Kuvars"

                # Admin oturumu aç, Aydınlık (daylight) temaya geç ve tüm panelleri gez
                login_ok = browser.eval_js(
                    """
                    (async () => {
                      const r = await fetch('/api/auth/login', {
                        method: 'POST',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({email: 'admin@istanbulzemin.com', password: '12345678'})
                      });
                      return r.ok;
                    })()
                    """
                )
                assert login_ok is True
                browser.reload()
                assert browser.wait_for(
                    "document.body && !document.body.classList.contains('is-booting')",
                    timeout=15.0,
                )
                browser.eval_js("document.getElementById('open-settings-sheet-btn')?.click()")
                browser.eval_js("document.getElementById('theme-toggle-btn')?.click()")
                assert browser.wait_for("document.body.dataset.theme === 'daylight'", timeout=5.0)
                browser.eval_js("document.getElementById('settings-sheet-close')?.click()")

                for view_name in ("research", "overview", "archive", "archive-ops", "analytics", "mail", "vault", "hardware", "security", "quality"):
                    browser.eval_js(f"document.querySelector('button[data-view=\"{view_name}\"]')?.click()")
                    assert browser.wait_for(
                        f"document.body.dataset.screen === '{view_name}'",
                        timeout=6.0,
                    )
                    if view_name == "overview":
                        card_bg = browser.eval_js(
                            "getComputedStyle(document.querySelector('[data-panel=\"overview\"] .card')).backgroundColor"
                        )
                        assert "255, 255, 255" in card_bg
                    elif view_name == "mail":
                        mail_tabs_bg = browser.eval_js(
                            "getComputedStyle(document.querySelector('[data-panel=\"mail\"] .mail-tabs')).backgroundColor"
                        )
                        assert mail_tabs_bg == "rgb(255, 255, 255)"
                    elif view_name == "vault":
                        vault_bg = browser.eval_js(
                            "getComputedStyle(document.querySelector('[data-panel=\"vault\"] .mail-surface')).backgroundColor"
                        )
                        assert vault_bg == "rgb(255, 255, 255)"

                assert browser.exceptions == [], f"Tarayıcı JS hataları: {browser.exceptions}"
    finally:
        vm.engine.close()
