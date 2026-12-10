"""Resolve follow-up actions from saved chat turns and their archive evidence."""

from pathlib import Path

from models.catalog_model import normalize_turkish


RETRYABLE_HEALTH = {"partial_ocr", "empty", "corrupted", "access_denied"}


def find_partial_turn(messages, message_id):
    users = {}
    original = None
    for message in messages:
        if message["role"] == "user":
            original = message
            users[message["id"]] = message
        if message["id"] == message_id and message["role"] == "assistant" and message.get("status") == "partial":
            original_id = (message.get("coverage") or {}).get("original_user_message_id")
            if original_id is not None:
                original = users.get(original_id)
            if original:
                return message, original
    raise LookupError("Devam edilebilecek kısmi yanıt bulunamadı.")


def partial_actions(engine, message):
    coverage = message.get("coverage") or {}
    hints = coverage.get("partial_followup") or {}
    archive = engine.catalog
    documents = {}

    def get_document(doc_id):
        if not isinstance(doc_id, int) or doc_id <= 0:
            return None
        if doc_id not in documents:
            doc = archive.get_document_by_id(doc_id)
            documents[doc_id] = (doc if doc and not doc.get("is_deleted")
                                 and engine.security_policy.is_path_allowed(Path(doc["file_path"])) else None)
        return documents[doc_id]

    projects = []
    for candidate in hints.get("projects", []):
        doc_id = candidate.get("doc_id")
        doc = get_document(doc_id)
        name = str(candidate.get("label") or "").strip()
        if doc and name and all(option["doc_id"] != doc_id for option in projects):
            projects.append({"doc_id": doc_id, "label": name})

    cited_versions = {}
    for citation in message.get("citations") or []:
        doc_id, version_id = citation.get("doc_id"), citation.get("version_id")
        if get_document(doc_id) and isinstance(version_id, int):
            cited_versions.setdefault(doc_id, set()).add(version_id)
    for group in hints.get("version_groups", []):
        doc_id = group.get("doc_id")
        if get_document(doc_id):
            cited_versions.setdefault(doc_id, set()).update(group.get("version_ids", []))

    comparisons = []
    for doc_id, version_ids in cited_versions.items():
        if len(version_ids) < 2 and not (coverage.get("row_progress") or {}).get("conflict_count"):
            continue
        versions = archive.get_document_versions(doc_id)
        current_id = next((v["id"] for v in versions if v.get("is_active")), None)
        if len(version_ids) == 1 and current_id:
            version_ids.add(current_id)
        selected = [{"id": v["id"], "number": v["version_number"]} for v in versions if v["id"] in version_ids]
        if len(selected) >= 2:
            comparisons.append({"doc_id": doc_id, "label": documents[doc_id]["file_name"], "versions": selected[:8]})

    unreadable = {doc_id for doc_id in hints.get("unreadable_doc_ids", []) if isinstance(doc_id, int)}
    unreadable.update(doc_id for doc_id in (coverage.get("archive_review") or {}).get("unreadable_doc_ids", [])
                      if isinstance(doc_id, int))
    unreadable.update(doc_id for doc_id, doc in documents.items()
                      if doc and doc.get("health_status") in RETRYABLE_HEALTH)
    retries = []
    for doc_id in sorted(unreadable):
        doc = get_document(doc_id)
        if doc and doc.get("health_status") not in {"encrypted", "unsupported"} and Path(doc["file_path"]).is_file():
            retries.append({"doc_id": doc_id, "label": doc["file_name"]})

    return {"project": projects[:8] if len(projects) >= 2 else [], "compare": comparisons[:8], "reprocess": retries[:8]}


def continuation_question(engine, original, prior, kind, option):
    doc_id = option["doc_id"]
    if kind == "project":
        direction = f"Seçilen proje: {option['label']} (doc_id={doc_id}). Bulguları bu proje için tamamla, farklı proje belgelerini karıştırma."
    elif kind == "compare":
        ids = ", ".join(str(v["id"]) for v in option["versions"])
        direction = (f"{option['label']} (doc_id={doc_id}) belgesinin şu version_id değerlerini karşılaştır: {ids}. "
                     "Her sürümü read_archive_document ile ayrı oku. Özgün soruyu etkileyen değerleri ve değişiklikleri sürüm bazında göster.")
    else:
        version = f", version_id={option['version_id']}" if option.get("version_id") else ""
        direction = (f"Yeniden işlenen belge: {option['label']} (doc_id={doc_id}{version}). Bu belgeyi read_archive_document ile yeniden oku "
                     "ve yeni bulgularla özgün soruyu tamamla.")
    refs = []
    for source in prior.get("citations") or []:
        if source.get("doc_id") and source.get("version_id"):
            doc = engine.catalog.get_document_by_id(source["doc_id"])
            if doc and engine.security_policy.is_path_allowed(Path(doc["file_path"])):
                refs.append(f"doc_id={source['doc_id']} version_id={source['version_id']} sayfa={source.get('page_number') or '-'}")
            if len(refs) >= 20:
                break
    evidence = "; ".join(dict.fromkeys(refs))
    return (f"Özgün soru: {original['content']}\n\n{direction}\n"
            f"Önceki yanıtta incelenen arşiv konumları: {evidence[:1600] or 'Belirtilmedi'}. "
            "Yalnız seçilen kapsamla ilgili önceki kanıtları kullan; yeni bulgularla önceki sonucu tamamla.")


def is_project_question(question):
    normalized = normalize_turkish(question or "")
    return any(word in normalized for word in ("proje", "santiye", "parsel", "ada "))


def project_folder_choices(documents):
    groups = {}
    for doc in documents:
        if not doc.get("doc_id") or not doc.get("file_path"):
            continue
        path = Path(doc["file_path"])
        group = groups.setdefault(normalize_turkish(path.stem), {})
        group.setdefault(path.parent, {"doc_id": doc["doc_id"], "label": f"{path.parent.name} · {path.name}"})
    for group in groups.values():
        if len({item["label"] for item in group.values()}) >= 2:
            return list(group.values())[:8]
    return []
