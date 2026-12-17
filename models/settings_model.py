"""Shared, explicit local configuration for web and CLI entry points."""
import json
import os
from pathlib import Path
from typing import Any, Optional, Sequence

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEEP_ANALYSIS_MODEL = "qwen3.5:4b"
DEFAULT_PROFILE_PATH = PROJECT_ROOT / "embedding-profile.json"
DEFAULT_MODELS_DIR = Path(r"D:\SourceFiles\models")
LEGACY_OLLAMA_MODELS_DIR = PROJECT_ROOT / "work" / "phase3" / "ollama-models"
LEGACY_DOCLING_CACHE_DIR = PROJECT_ROOT / "work" / "docling-cache"


def resolve_ollama_models_dir() -> Path:
    """Yerel Ollama model ağırlıkları/manifestleri için kök dizini çözer."""
    for env_key in ("OLLAMA_MODELS", "ISTANBULZEMIN_MODELS_DIR"):
        raw = os.getenv(env_key, "").strip()
        if raw:
            return Path(raw).expanduser()
    if DEFAULT_MODELS_DIR.exists():
        return DEFAULT_MODELS_DIR
    if LEGACY_OLLAMA_MODELS_DIR.exists():
        return LEGACY_OLLAMA_MODELS_DIR
    return DEFAULT_MODELS_DIR


def resolve_docling_cache_dir() -> Path:
    """Docling / HuggingFace / Torch yerel model önbellek dizinini çözer."""
    explicit = os.getenv("ISTANBULZEMIN_DOCLING_CACHE_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if (
        not os.getenv("OLLAMA_MODELS", "").strip()
        and not os.getenv("ISTANBULZEMIN_MODELS_DIR", "").strip()
        and not DEFAULT_MODELS_DIR.exists()
        and LEGACY_DOCLING_CACHE_DIR.exists()
    ):
        return LEGACY_DOCLING_CACHE_DIR
    return resolve_ollama_models_dir() / "docling-cache"


def resolve_voice_models_dir() -> Path:
    """Yerel Türkçe sesli okuma (TTS) ve sesli yazma (STT) modellerinin dizinini çözer."""
    explicit = os.getenv("ISTANBULZEMIN_VOICE_MODELS_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if os.getenv("PYTEST_CURRENT_TEST") and not (
        os.getenv("OLLAMA_MODELS", "").strip() or os.getenv("ISTANBULZEMIN_MODELS_DIR", "").strip()
    ):
        return PROJECT_ROOT / "work" / "test-voice-models"
    return resolve_ollama_models_dir() / "voice"


def archive_roots(validate_isolation: bool = False) -> list[Path]:
    configured = os.getenv("ISTANBULZEMIN_ARCHIVE_ROOTS")
    if configured is not None:
        paths = [p.strip() for p in configured.split(";") if p.strip()]
    else:
        config = PROJECT_ROOT / "archive-roots.json"
        paths = json.loads(config.read_text(encoding="utf-8")) if config.exists() else ["data"]
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ValueError("archive-roots.json bir klasör yolları listesi olmalıdır.")
    resolved = [(Path(p) if Path(p).is_absolute() else PROJECT_ROOT / p).resolve() for p in paths]
    if validate_isolation:
        validate_archive_root_isolation(resolved)
    return resolved


def default_protected_runtime_paths(
    db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    work_dir: Optional[Path | str] = None,
    exports_dir: Optional[Path | str] = None,
    models_dir: Optional[Path | str] = None,
    docling_cache_dir: Optional[Path | str] = None,
) -> dict[str, Path]:
    """Çıktı, çalışma, model ve indeks dizinlerini çözer."""
    protected: dict[str, Path] = {}
    env_work = os.getenv("ISTANBULZEMIN_WORK_DIR", "").strip()
    eff_work = (
        Path(work_dir).expanduser().resolve()
        if work_dir
        else (Path(env_work).expanduser().resolve() if env_work else (PROJECT_ROOT / "work").resolve())
    )
    env_exports = os.getenv("ISTANBULZEMIN_EXPORTS_DIR", "").strip()
    eff_exports = (
        Path(exports_dir).expanduser().resolve()
        if exports_dir
        else (Path(env_exports).expanduser().resolve() if env_exports else (PROJECT_ROOT / "exports").resolve())
    )
    eff_models = Path(models_dir).expanduser().resolve() if models_dir else resolve_ollama_models_dir().resolve()
    eff_docling = Path(docling_cache_dir).expanduser().resolve() if docling_cache_dir else resolve_docling_cache_dir().resolve()

    protected["work_dir"] = eff_work
    protected["exports_dir"] = eff_exports
    protected["models_dir"] = eff_models
    protected["docling_cache_dir"] = eff_docling

    raw_db = db_path if db_path is not None else os.getenv("ISTANBULZEMIN_DB_PATH")
    if raw_db and str(raw_db).strip() and str(raw_db).strip() != ":memory:":
        p_db = Path(str(raw_db).strip()).expanduser()
        protected["db_path"] = (p_db if p_db.is_absolute() else PROJECT_ROOT / p_db).resolve()

    raw_qd = qdrant_path if qdrant_path is not None else os.getenv("ISTANBULZEMIN_QDRANT_PATH")
    if raw_qd and str(raw_qd).strip():
        p_qd = Path(str(raw_qd).strip()).expanduser()
        protected["qdrant_path"] = (p_qd if p_qd.is_absolute() else PROJECT_ROOT / p_qd).resolve()
    elif "db_path" in protected:
        protected["qdrant_path"] = protected["db_path"].with_suffix(".qdrant")

    return protected


def validate_archive_root_isolation(
    roots: Sequence[Path | str],
    db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    work_dir: Optional[Path | str] = None,
    exports_dir: Optional[Path | str] = None,
    models_dir: Optional[Path | str] = None,
    docling_cache_dir: Optional[Path | str] = None,
) -> list[Path]:
    """Arşiv köklerinin içine çıktı, çalışma, model veya indeks yollarının girmesini engeller."""
    resolved_roots = [Path(r).expanduser().resolve() for r in roots if str(r).strip()]
    protected = default_protected_runtime_paths(
        db_path=db_path,
        qdrant_path=qdrant_path,
        work_dir=work_dir,
        exports_dir=exports_dir,
        models_dir=models_dir,
        docling_cache_dir=docling_cache_dir,
    )
    labels_tr = {
        "db_path": "SQLite katalog yolu",
        "qdrant_path": "Qdrant indeks dizini",
        "work_dir": "çalışma (work) klasörü",
        "exports_dir": "çıktı (exports) klasörü",
        "models_dir": "yerel model deposu",
        "docling_cache_dir": "OCR / Docling önbelleği",
    }
    for root in resolved_roots:
        if len(root.parts) <= 1 and str(root) == str(Path(root.anchor)):
            raise ValueError(f"Güvenlik ve kararlılık gereği disk kökü ({root}) arşiv kaynağı olarak seçilemez.")
        for key, target in protected.items():
            label = labels_tr.get(key, key)
            if target == root or target.is_relative_to(root):
                raise ValueError(
                    f"Yapılandırma hatası: {label} ({target}) arşiv kaynağının ({root}) içine veya üstüne kurulamaz."
                )
            if key != "db_path" and root.is_relative_to(target):
                raise ValueError(
                    f"Yapılandırma hatası: Arşiv kaynağı ({root}) {label} ({target}) içinde yer alamaz."
                )
            if key == "db_path" and root.is_relative_to(target.parent) and target.parent.name.lower() in {
                "work", "index", "indeks", "qdrant", "models", "exports", "db"
            }:
                raise ValueError(
                    f"Yapılandırma hatası: Arşiv kaynağı ({root}) veritabanı/indeks klasörü ({target.parent}) içinde yer alamaz."
                )
    return resolved_roots


def _resolve_project_path(raw: Optional[str]) -> Optional[Path]:
    if not raw or not str(raw).strip():
        return None
    p = Path(str(raw).strip())
    return (p if p.is_absolute() else PROJECT_ROOT / p).resolve()


def _normalize_collection_base(name: Optional[str]) -> str:
    raw = str(name or "").strip()
    if not raw:
        return ""
    import re
    return re.sub(r"_d\d+$", "", raw)


def _collections_match(expected: Optional[str], actual: Optional[str]) -> bool:
    exp = str(expected or "").strip()
    act = str(actual or "").strip()
    if not exp or not act:
        return False
    return exp == act or _normalize_collection_base(exp) == _normalize_collection_base(act)


def resolve_runtime_profile(
    profile_name: Optional[str] = None,
    profile_path: Optional[Path | str] = None,
    db_path: Optional[Path | str] = None,
    qdrant_path: Optional[Path | str] = None,
    collection_name: Optional[str] = None,
    embedding_model: Optional[str] = None,
) -> dict[str, Any]:
    """Web, CLI ve yeniden indeksleme araçları için ortak katalog + Qdrant + embedding profili çözer.

    Kurallar:
    1. İsimli bir profil seçildiğinde (`profile_name` veya `ISTANBULZEMIN_EMBEDDING_PROFILE`),
       açıkça verilen `db_path`, `qdrant_path` veya `collection_name` bu profilin hedefleriyle
       birebir uyuşmalıdır; aksi halde yazma/açma öncesi `ValueError` fırlatılır.
    2. Özel bir `db_path` (`--database` / `ISTANBULZEMIN_DB_PATH`) verildiğinde ve bu yol aktif
       profile ait değilse, aktif pilotun Qdrant dizini ve koleksiyonu ASLA sessizce bu özel
       kataloğa bağlanmaz. Ya ilgili isimli profilin tüm hedefleri birlikte seçilir ya da
       izole özel hedef (`<db_stem>.qdrant` + `custom_<db_stem>`) türetilir.
    3. Hiçbir özel katalog veya farklı profil kataloğu, başka bir isimli profilin Qdrant dizinini
       veya benzersiz koleksiyon adını paylaşamaz.
    """
    in_pytest = bool(os.getenv("PYTEST_CURRENT_TEST"))
    env_profile_path = os.getenv("ISTANBULZEMIN_PROFILE_PATH", "").strip()
    cfg_path = (
        Path(profile_path).resolve()
        if profile_path
        else (Path(env_profile_path).resolve() if env_profile_path else DEFAULT_PROFILE_PATH)
    )

    raw_cfg: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_cfg = loaded
        except Exception:
            raw_cfg = {}

    raw_profiles = raw_cfg.get("profiles") if isinstance(raw_cfg.get("profiles"), dict) else {}
    normalized_profiles: dict[str, dict[str, Any]] = {}
    for pname, pdata in raw_profiles.items():
        if not isinstance(pdata, dict):
            continue
        p_db = _resolve_project_path(pdata.get("db_path"))
        p_qd = _resolve_project_path(pdata.get("qdrant_path")) or (p_db.with_suffix(".qdrant") if p_db else None)
        p_col = str(pdata.get("collection_name") or "istanbulzemin_archive").strip()
        normalized_profiles[str(pname)] = {
            **pdata,
            "resolved_db": p_db,
            "resolved_qdrant": p_qd,
            "resolved_collection": p_col,
        }

    explicit_profile = (profile_name or "").strip() or os.getenv("ISTANBULZEMIN_EMBEDDING_PROFILE", "").strip() or None
    explicit_db = (
        _resolve_project_path(str(db_path))
        if db_path and str(db_path) != ":memory:"
        else _resolve_project_path(os.getenv("ISTANBULZEMIN_DB_PATH"))
    )
    explicit_qdrant = (
        _resolve_project_path(str(qdrant_path))
        if qdrant_path
        else _resolve_project_path(os.getenv("ISTANBULZEMIN_QDRANT_PATH"))
    )
    explicit_collection = (
        (collection_name or "").strip()
        or os.getenv("ISTANBULZEMIN_QDRANT_COLLECTION", "").strip()
        or None
    )
    explicit_model = (
        (embedding_model or "").strip()
        or os.getenv("ISTANBULZEMIN_EMBEDDING_MODEL", "").strip()
        or None
    )

    if explicit_profile and normalized_profiles and explicit_profile not in normalized_profiles:
        raise ValueError(
            f"Bilinmeyen embedding profili: '{explicit_profile}'. "
            f"Geçerli profiller: {sorted(normalized_profiles.keys())}"
        )

    # Hangi moddayız: İsimli profil mi, özel (custom) katalog mu?
    chosen_profile_name: str
    selected: dict[str, Any] = {}

    if explicit_profile:
        chosen_profile_name = explicit_profile
        selected = normalized_profiles.get(chosen_profile_name, {})
        prof_db = selected.get("resolved_db")
        prof_qd = selected.get("resolved_qdrant")
        prof_col = selected.get("resolved_collection")

        mismatches: list[str] = []
        if explicit_db and prof_db and explicit_db != prof_db:
            mismatches.append(f"db_path ({explicit_db} != profil:{prof_db})")
        if explicit_qdrant and prof_qd and explicit_qdrant != prof_qd:
            mismatches.append(f"qdrant_path ({explicit_qdrant} != profil:{prof_qd})")
        if explicit_collection and prof_col and not _collections_match(prof_col, explicit_collection):
            mismatches.append(f"collection_name ({explicit_collection} != profil:{prof_col})")

        if mismatches:
            cand_db = explicit_db or prof_db
            cand_qd = explicit_qdrant or prof_qd
            cand_col = explicit_collection or prof_col
            raise ValueError(
                f"Hedef doğrulama hatası: '{chosen_profile_name}' profili ile çelişen hedef parametreleri verildi "
                f"[{', '.join(mismatches)}]. Çözümlenen hedefler -> "
                f"db_path={cand_db}, qdrant_path={cand_qd}, collection_name={cand_col}"
            )
        resolved_db = explicit_db or prof_db or (PROJECT_ROOT / "istanbulzemin_archive.db").resolve()
        resolved_qdrant = explicit_qdrant or prof_qd or resolved_db.with_suffix(".qdrant")
        resolved_collection = explicit_collection or prof_col or "istanbulzemin_archive"
    elif explicit_db is not None:
        # Özel bir db_path verildi ve explicit_profile verilmedi.
        # Bu db_path tanımlı bir profile mi ait?
        matching_profile_name: Optional[str] = None
        for pname, pdata in normalized_profiles.items():
            if pdata.get("resolved_db") == explicit_db:
                matching_profile_name = pname
                break

        if matching_profile_name is not None:
            chosen_profile_name = matching_profile_name
            selected = normalized_profiles[matching_profile_name]
            prof_qd = selected.get("resolved_qdrant")
            prof_col = selected.get("resolved_collection")
            if explicit_qdrant and prof_qd and explicit_qdrant != prof_qd:
                raise ValueError(
                    f"Hedef doğrulama hatası: '{matching_profile_name}' profilinin SQLite kataloğu "
                    f"farklı bir Qdrant dizini ile eşleştirilemez. Çözümlenen hedefler -> "
                    f"db_path={explicit_db}, qdrant_path={explicit_qdrant} (beklenen={prof_qd}), "
                    f"collection_name={explicit_collection or prof_col}"
                )
            if explicit_collection and prof_col and not _collections_match(prof_col, explicit_collection):
                raise ValueError(
                    f"Hedef doğrulama hatası: '{matching_profile_name}' profilinin SQLite kataloğu "
                    f"farklı bir Qdrant koleksiyonu ile eşleştirilemez. Çözümlenen hedefler -> "
                    f"db_path={explicit_db}, qdrant_path={explicit_qdrant or prof_qd}, "
                    f"collection_name={explicit_collection} (beklenen={prof_col})"
                )
            resolved_db = explicit_db
            resolved_qdrant = explicit_qdrant or prof_qd or resolved_db.with_suffix(".qdrant")
            resolved_collection = explicit_collection or prof_col or "istanbulzemin_archive"
        else:
            # Tamamen özel (custom) katalog: Aktif profilin Qdrant yolunu veya koleksiyonunu MİRAS ALMAZ!
            chosen_profile_name = "custom"
            selected = {}
            resolved_db = explicit_db
            resolved_qdrant = explicit_qdrant or resolved_db.with_suffix(".qdrant")
            safe_stem = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in resolved_db.stem).strip("_") or "archive"
            resolved_collection = explicit_collection or f"custom_{safe_stem}"
    else:
        # Ne explicit_profile ne de explicit_db verildi.
        if explicit_qdrant is not None:
            # Sadece qdrant_path verilip db_path verilmemesi aktif profilin DB'sine farklı Qdrant bağlama riskidir.
            matching_qdrant_profile: Optional[str] = None
            for pname, pdata in normalized_profiles.items():
                if pdata.get("resolved_qdrant") == explicit_qdrant:
                    matching_qdrant_profile = pname
                    break
            active_pname = str(raw_cfg.get("active_profile") or "default")
            if matching_qdrant_profile != active_pname:
                active_db = (
                    normalized_profiles.get(active_pname, {}).get("resolved_db")
                    or (PROJECT_ROOT / "istanbulzemin_archive.db").resolve()
                )
                raise ValueError(
                    f"Hedef doğrulama hatası: SQLite kataloğu belirtilmeden aktif profilden ('{active_pname}') "
                    f"farklı bir Qdrant hedefi bağlanamaz. Çözümlenen hedefler -> "
                    f"db_path={active_db}, qdrant_path={explicit_qdrant}, "
                    f"collection_name={explicit_collection or 'istanbulzemin_archive'}"
                )

        if in_pytest and profile_path is None and not env_profile_path:
            chosen_profile_name = "default"
            selected = {}
            resolved_db = (PROJECT_ROOT / "istanbulzemin_archive.db").resolve()
            resolved_qdrant = explicit_qdrant or resolved_db.with_suffix(".qdrant")
            resolved_collection = explicit_collection or "istanbulzemin_archive"
        else:
            chosen_profile_name = str(raw_cfg.get("active_profile") or "default")
            selected = normalized_profiles.get(chosen_profile_name, {})
            resolved_db = selected.get("resolved_db") or (PROJECT_ROOT / "istanbulzemin_archive.db").resolve()
            resolved_qdrant = explicit_qdrant or selected.get("resolved_qdrant") or resolved_db.with_suffix(".qdrant")
            if explicit_collection and selected.get("resolved_collection") and not _collections_match(
                selected.get("resolved_collection"), explicit_collection
            ):
                raise ValueError(
                    f"Hedef doğrulama hatası: Aktif '{chosen_profile_name}' profilinin SQLite kataloğu "
                    f"farklı bir Qdrant koleksiyonu ile açılamaz. Çözümlenen hedefler -> "
                    f"db_path={resolved_db}, qdrant_path={resolved_qdrant}, "
                    f"collection_name={explicit_collection} (beklenen={selected.get('resolved_collection')})"
                )
            resolved_collection = explicit_collection or selected.get("resolved_collection") or "istanbulzemin_archive"

    # Çapraz hedef (cross-binding) güvenlik kontrolü:
    # Çözümlenen db_path başka bir profile ait değilken, çözümlenen qdrant_path veya
    # profile özgü koleksiyon adı tanımlı bir profile ait olamaz.
    shared_default_collections = {"istanbulzemin_archive"}
    for pname, pdata in normalized_profiles.items():
        p_db = pdata.get("resolved_db")
        p_qd = pdata.get("resolved_qdrant")
        p_col = pdata.get("resolved_collection")
        if p_db and resolved_db != p_db:
            if p_qd and resolved_qdrant == p_qd:
                raise ValueError(
                    f"Çapraz hedef hatası: SQLite kataloğu '{pname}' profiline ait olmadığı halde "
                    f"('{pname}' db_path={p_db}), Qdrant dizini '{pname}' profilinin Qdrant hedefiyle çakışıyor! "
                    f"Çözümlenen hedefler -> db_path={resolved_db}, qdrant_path={resolved_qdrant}, "
                    f"collection_name={resolved_collection}"
                )
            if (
                p_col
                and _normalize_collection_base(p_col) not in shared_default_collections
                and _collections_match(p_col, resolved_collection)
            ):
                raise ValueError(
                    f"Çapraz hedef hatası: SQLite kataloğu '{pname}' profiline ait olmadığı halde "
                    f"('{pname}' db_path={p_db}), Qdrant koleksiyonu '{pname}' profilinin koleksiyonuyla ({p_col}) çakışıyor! "
                    f"Çözümlenen hedefler -> db_path={resolved_db}, qdrant_path={resolved_qdrant}, "
                    f"collection_name={resolved_collection}"
                )

    active_selected = normalized_profiles.get(str(raw_cfg.get("active_profile") or ""), {})
    resolved_model = (
        explicit_model
        or str(selected.get("embedding_model") or "").strip()
        or (str(active_selected.get("embedding_model") or "").strip() if not in_pytest else "")
        or "embeddinggemma"
    )

    # Model format ve digest bilgisi: Eğer seçilen model bir profille eşleşiyorsa veya selected içindeyse
    model_meta_source = selected
    if not model_meta_source or model_meta_source.get("embedding_model") != resolved_model:
        for pdata in normalized_profiles.values():
            if pdata.get("embedding_model") == resolved_model:
                model_meta_source = pdata
                break

    raw_active = str(raw_cfg.get("active_profile") or "").strip()
    followed_active = bool(
        cfg_path.exists()
        and chosen_profile_name in normalized_profiles
        and raw_active == str(chosen_profile_name)
    )
    return {
        "profile_name": str(chosen_profile_name),
        "profile_file": str(cfg_path) if cfg_path.exists() else None,
        "followed_active_profile": followed_active,
        "db_path": resolved_db,
        "qdrant_path": resolved_qdrant,
        "qdrant_url": (str(selected.get("qdrant_url") or os.getenv("ISTANBULZEMIN_QDRANT_URL") or "").strip() or None),
        "collection_name": resolved_collection,
        "embedding_model": resolved_model,
        "query_format": selected.get("query_format") or model_meta_source.get("query_format"),
        "document_format": selected.get("document_format") or model_meta_source.get("document_format"),
        "expected_dim": selected.get("expected_dim") or model_meta_source.get("expected_dim"),
        "model_digest": selected.get("model_digest") if selected else model_meta_source.get("model_digest"),
        "available_profiles": sorted(normalized_profiles.keys()),
    }


def resolve_cloud_settings_path(db_path: Optional[Path | str] = None) -> Optional[Path]:
    """Bulut (Gemini API / Antigravity CLI) ayarlarının git dışındaki kalıcı JSON yolunu çözer."""
    explicit = os.getenv("ISTANBULZEMIN_CLOUD_SETTINGS_PATH", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    if os.getenv("PYTEST_CURRENT_TEST"):
        if db_path and str(db_path).strip() and str(db_path).strip() != ":memory:":
            return Path(str(db_path)).expanduser().resolve().parent / "cloud-settings.json"
        return None
    env_work = os.getenv("ISTANBULZEMIN_WORK_DIR", "").strip()
    if env_work:
        return Path(env_work).expanduser().resolve() / "cloud-settings.json"
    if db_path and str(db_path).strip() and str(db_path).strip() != ":memory:":
        p_db = Path(str(db_path)).expanduser().resolve()
        if p_db.parent.name.lower() in {"index", "db"}:
            return p_db.parent.parent / "config" / "cloud-settings.json"
        return p_db.parent / "cloud-settings.json"
    return PROJECT_ROOT / "work" / "cloud-settings.json"
