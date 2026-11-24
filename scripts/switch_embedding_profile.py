"""İstanbulzemin AI — Güvenli Embedding Profili Geçiş ve Geri Dönüş (Rollback) Aracı."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.catalog_model import CatalogModel
from models.settings_model import DEFAULT_PROFILE_PATH, resolve_runtime_profile
from services.profile_switch_service import (
    ProfileSwitchConflictError,
    inspect_catalog_divergence,
    switch_embedding_profile,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Yazma başladıktan sonra veri kaybı olmadan embedding profili değiştirir veya geri alır (rollback)."
    )
    parser.add_argument("--to-profile", type=str, required=True, help="Geçilecek hedef profil adı (örn. pilot_legacy veya pilot_eg2)")
    parser.add_argument("--from-profile", type=str, default=None, help="Kaynak profil adı (varsayılan: active_profile)")
    parser.add_argument("--profile-file", type=Path, default=DEFAULT_PROFILE_PATH, help="Profil yapılandırma dosyası")
    parser.add_argument("--dry-run", action="store_true", help="Yalnızca iki katalog arasındaki farkları (delta) ve çatışmaları raporla")
    parser.add_argument("--no-reconcile", action="store_true", help="Katalog farklarını kopyalamadan yalnızca aktif profili değiştir")
    parser.add_argument("--output", type=Path, default=None, help="Raporu JSON dosyasına kaydet")
    args = parser.parse_args()

    cfg_path = args.profile_file.resolve()
    raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    from_name = args.from_profile or str(raw_cfg.get("active_profile") or "")
    from_prof = resolve_runtime_profile(profile_name=from_name, profile_path=cfg_path)
    to_prof = resolve_runtime_profile(profile_name=args.to_profile, profile_path=cfg_path)

    if args.dry_run:
        from_cat = CatalogModel(from_prof["db_path"])
        to_cat = CatalogModel(to_prof["db_path"])
        try:
            divergence = inspect_catalog_divergence(from_cat, to_cat)
        finally:
            to_cat.close()
            from_cat.close()
        payload = {
            "dry_run": True,
            "from_profile": from_name,
            "to_profile": args.to_profile,
            "divergence": divergence,
        }
        rendered = json.dumps(payload, ensure_ascii=False, indent=2)
        print(rendered)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        return 2 if divergence["has_conflicts"] else 0

    try:
        report = switch_embedding_profile(
            to_profile=args.to_profile,
            from_profile=from_name,
            profile_path=cfg_path,
            reconcile_writes=not args.no_reconcile,
        )
        rendered = json.dumps(report, ensure_ascii=False, indent=2)
        print(rendered)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        return 0
    except ProfileSwitchConflictError as exc:
        err_payload = {
            "error": "conflict",
            "message": str(exc),
            "from_profile": from_name,
            "to_profile": args.to_profile,
        }
        rendered = json.dumps(err_payload, ensure_ascii=False, indent=2)
        print(rendered)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        return 2
    except Exception as exc:
        err_payload = {
            "error": type(exc).__name__,
            "message": str(exc),
            "from_profile": from_name,
            "to_profile": args.to_profile,
        }
        rendered = json.dumps(err_payload, ensure_ascii=False, indent=2)
        print(rendered)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(rendered, encoding="utf-8")
        return 1


if __name__ == "__main__":
    sys.exit(main())
