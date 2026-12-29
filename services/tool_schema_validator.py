"""Merkezi araç çağrısı JSON Schema kaydı ve yürütme öncesi doğrulayıcı."""

from __future__ import annotations

import json
from typing import Any, Optional

TOOL_ALIASES: dict[str, str] = {
    "open_web_page": "web_search",
    "read_web_page": "web_search",
    "fetch_web_page": "web_search",
    "browse_url": "web_search",
}

_WORD_OPERATIONS: tuple[str, ...] = (
    "inspect",
    "validate",
    "compare",
    "export_copy",
    "apply_plan",
    "replace_text",
    "replace_paragraph",
    "insert_caption",
    "insert_paragraph",
    "update_heading",
    "renumber_headings",
    "normalize_headings",
    "format_paragraph",
    "update_table_cell",
    "delete_paragraph",
    "delete_element",
    "delete_table_row",
    "delete_section",
    "rebuild_toc",
    "update_toc",
)

_WORKBOOK_OPERATIONS: tuple[str, ...] = (
    "extend_formulas",
    "extend_formula",
    "set_formula",
    "inspect",
    "export_copy",
    "export",
    "reexport",
)

TOOL_JSON_SCHEMAS: dict[str, dict[str, Any]] = {
    "get_current_time": {
        "type": "object",
        "description": "Güncel sistem saatini ve tarihini döndürür.",
        "properties": {
            "timezone": {"type": "string"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "search_password_vault": {
        "type": "object",
        "description": "Yetkili Şifre Yöneticisi kayıtlarında arama yapar.",
        "properties": {
            "query": {"type": "string"},
            "q": {"type": "string"},
            "category": {
                "type": "string",
                "enum": ["", "document", "web", "email", "server", "software", "other"],
            },
            "target_name": {"type": "string"},
            "document_name": {"type": "string"},
            "limit": {"type": "integer"},
            "top_k": {"type": "integer"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "list_inbox_emails": {
        "type": "object",
        "description": "Yetkili gelen kutusundaki senkronize e-postaları listeler.",
        "properties": {
            "limit": {"type": "integer"},
            "account_id": {"type": "string"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "search_emails": {
        "type": "object",
        "description": "Senkronize e-posta kayıtlarında arama yapar.",
        "properties": {
            "query": {"type": "string"},
            "q": {"type": "string"},
            "sender": {"type": "string"},
            "sender_email": {"type": "string"},
            "date_from": {"type": "string"},
            "date_to": {"type": "string"},
            "account_id": {"type": "string"},
            "folder_role": {"type": "string", "enum": ["inbox", "sent"]},
            "top_k": {"type": "integer"},
            "limit": {"type": "integer"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "read_email": {
        "type": "object",
        "description": "Belirli bir e-postanın tam gövdesini, eklerini ve isteğe bağlı bağlantılarını okur.",
        "properties": {
            "email_message_id": {"type": "integer"},
            "include_attachments": {"type": "boolean"},
            "include_links": {"type": "boolean"},
            "attachment_name": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
        },
        "required": ["email_message_id"],
        "additionalProperties": False,
    },
    "manage_mail_style": {
        "type": "object",
        "description": "E-posta yazım profili ve örneklerini görüntüler veya günceller.",
        "properties": {
            "action": {"type": "string", "enum": ["inspect", "instruct"], "case_insensitive": True},
            "instruction": {"type": "string"},
            "account": {"type": "string"},
            "account_id": {"type": "string"},
            "email": {"type": "string"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "search_archive": {
        "type": "object",
        "description": "Kurum arşivinde anlamsal + tam kelime araması yapar.",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "q": {"type": "string", "minLength": 1},
            "top_k": {"type": "integer"},
            "limit": {"type": "integer"},
            "per_doc": {"type": "integer"},
            "offset": {"type": "integer"},
            "qualifier": {"type": "string"},
            "core_entity": {"type": "string"},
        },
        "required": [],
        "required_any_of": ["query", "q"],
        "additionalProperties": False,
    },
    "find_archive_documents": {
        "type": "object",
        "description": "Klasör yolu ve dosya adında belge keşfi yapar.",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "q": {"type": "string", "minLength": 1},
            "limit": {"type": "integer"},
            "top_k": {"type": "integer"},
        },
        "required": [],
        "required_any_of": ["query", "q"],
        "additionalProperties": False,
    },
    "search_archive_tables": {
        "type": "object",
        "description": "Excel / CSV / tablo satırlarında hücre araması yapar.",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "q": {"type": "string", "minLength": 1},
            "limit": {"type": "integer"},
            "top_k": {"type": "integer"},
            "offset": {"type": "integer"},
            "doc_id": {"type": "integer"},
        },
        "required": [],
        "required_any_of": ["query", "q"],
        "additionalProperties": False,
    },
    "read_archive_document": {
        "type": "object",
        "description": "Belirli bir arşiv belgesinin tamamını veya bir aralığını okur.",
        "properties": {
            "doc_id": {"type": "integer"},
            "id": {"type": "integer"},
            "file_name": {"type": "string", "minLength": 1},
            "version_id": {"type": "integer"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
            "cursor": {"type": "string"},
            "section_id": {"type": "string"},
            "query": {"type": "string"},
        },
        "required": [],
        "required_any_of": ["doc_id", "id", "file_name"],
        "additionalProperties": False,
    },
    "read_chat_attachment": {
        "type": "object",
        "description": "Sohbete eklenen bir dosyanın tam veya sonraki bölüm metnini okur.",
        "properties": {
            "attachment_id": {"type": "string", "minLength": 1},
            "id": {"type": "string", "minLength": 1},
            "file_name": {"type": "string", "minLength": 1},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
            "query": {"type": "string"},
        },
        "required": [],
        "required_any_of": ["attachment_id", "id", "file_name"],
        "additionalProperties": False,
    },
    "calculate_archive_table": {
        "type": "object",
        "description": "Dizinlenmiş tablo sütunu üzerinde SUM/COUNT/AVG/MIN/MAX hesaplar.",
        "properties": {
            "doc_id": {"type": "integer"},
            "sheet_name": {"type": "string"},
            "column": {"type": "string", "minLength": 1},
            "operation": {
                "type": "string",
                "enum": ["SUM", "COUNT", "AVG", "MIN", "MAX"],
                "case_insensitive": True,
            },
        },
        "required": ["doc_id", "column", "operation"],
        "additionalProperties": False,
    },
    "calculate_financial_tax": {
        "type": "object",
        "description": "Artan oranlı gelir/damga vergisi (asgari ücret istisnası dahil) veya banka erken ödeme/iskonto dekontu (faiz + BSMV) hesabını Decimal hassasiyetle doğrular.",
        "properties": {
            "mode": {"type": "string", "enum": ["income_tax", "discount_receipt"]},
            "year": {"type": "integer"},
            "tax_base": {"type": ["number", "integer", "string"]},
            "cumulative_prev_base": {"type": ["number", "integer", "string"]},
            "gv_exemption": {"type": ["number", "integer", "string"]},
            "reported_net_tax": {"type": ["number", "integer", "string"]},
            "gross_wage": {"type": ["number", "integer", "string"]},
            "dv_exemption": {"type": ["number", "integer", "string"]},
            "reported_net_dv": {"type": ["number", "integer", "string"]},
            "principal": {"type": ["number", "integer", "string"]},
            "deduction_total": {"type": ["number", "integer", "string"]},
            "net_paid": {"type": ["number", "integer", "string"]},
            "annual_rate": {"type": ["number", "integer", "string"]},
            "days": {"type": "integer"},
            "issue_date": {"type": "string"},
            "maturity_date": {"type": "string"},
            "day_count_basis": {"type": "integer"},
            "bsmv_rate": {"type": ["number", "integer", "string"]},
        },
        "required": ["mode"],
        "additionalProperties": False,
    },
    "run_bulk_archive_research": {
        "type": "object",
        "description": "Toplu envanter/uyum taraması yapıp Excel tablosu üretir.",
        "properties": {
            "question": {"type": "string"},
            "save_to_desktop": {"type": "boolean"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "review_archive_scope": {
        "type": "object",
        "description": "Geniş kapsamlı arşiv incelemesini gruplar halinde yürütür.",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
    "research_person_profiles": {
        "type": "object",
        "description": "Kişi profili veya kişi alanı tablosu araştırmasını yürütür.",
        "properties": {
            "question": {"type": "string"},
            "persons": {"type": "array"},
            "requested_field": {"type": "string"},
            "output_format": {"type": "string"},
            "inherited_from_followup": {"type": "boolean"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "web_search": {
        "type": "object",
        "description": "İnternet araması yapar veya doğrudan verilen URL'yi okur.",
        "properties": {
            "query": {"type": "string", "minLength": 1},
            "q": {"type": "string", "minLength": 1},
            "url": {"type": "string", "minLength": 1},
            "target_url": {"type": "string", "minLength": 1},
            "urls": {"type": "array", "item_type": "string"},
            "crawl_subpages": {"type": "boolean"},
            "max_pages": {"type": "integer"},
        },
        "required": [],
        "required_any_of": ["query", "q", "url", "target_url", "urls"],
        "additionalProperties": False,
    },
    "market_quote": {
        "type": "object",
        "description": "Güncel döviz veya spot metal fiyatı alır.",
        "properties": {
            "base": {"type": "string", "minLength": 1},
            "currency": {"type": "string", "minLength": 1},
            "metal": {"type": "string", "enum": ["gold", "silver", "platinum", "palladium"]},
            "unit": {"type": "string", "enum": ["g", "toz"]},
        },
        "required": [],
        "required_any_of": ["base", "metal"],
        "additionalProperties": False,
    },
    "render_pdf": {
        "type": "object",
        "description": "HTML/CSS içeriğinden yeni bir PDF üretir.",
        "properties": {
            "title": {"type": "string"},
            "html": {"type": "string", "minLength": 1},
            "landscape": {"type": "boolean"},
            "price_lines": {"type": "array"},
            "tax_rate_percent": {"type": "number"},
            "number_locale": {"type": "string", "enum": ["tr", "en"]},
        },
        "required": ["html"],
        "additionalProperties": False,
    },
    "run_python": {
        "type": "object",
        "description": "İzole ortamda Python kodu çalıştırır ve isteğe bağlı çıktı üretir.",
        "properties": {
            "code": {"type": "string", "minLength": 1},
            "script": {"type": "string", "minLength": 1},
            "expected_type": {"type": "string"},
            "output_format": {"type": "string"},
            "expected_outputs": {"type": "array"},
            "output_spec": {"type": "array"},
            "outputs": {"type": "array"},
            "save_to_desktop": {"type": "boolean"},
        },
        "required": [],
        "required_any_of": ["code", "script"],
        "additionalProperties": False,
    },
    "prepare_official_document": {
        "type": "object",
        "description": "Resmî belge veya genel PDF tercih kartı akışını başlatır.",
        "properties": {
            "kind": {"type": "string", "enum": ["official_letter", "general_pdf"]},
            "question": {"type": "string"},
            "save_to_desktop": {"type": "boolean"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "recall_session_history": {
        "type": "object",
        "description": "Oturumun önceki mesajlarını veya iddialarını getirir.",
        "properties": {
            "target": {
                "type": "string",
                "enum": [
                    "first_user_message",
                    "current_company",
                    "prior_assistant",
                    "reverify_claim",
                    "summary",
                ],
            },
            "question": {"type": "string"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "edit_session_draft": {
        "type": "object",
        "description": "Oturumdaki mevcut taslak veya belgeyi düzenler.",
        "properties": {
            "instruction": {"type": "string"},
            "question": {"type": "string"},
            "export_pdf": {"type": "boolean"},
            "output_format": {"type": "string"},
            "no_file": {"type": "boolean"},
            "save_to_desktop": {"type": "boolean"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "ask_clarification": {
        "type": "object",
        "description": "Belirsiz atıf veya aday seçiminde kullanıcıya netleştirme sunar.",
        "properties": {
            "prompt": {"type": "string"},
            "question": {"type": "string"},
            "options": {"type": "array"},
            "selected_choice": {"type": "string"},
            "core_entity": {"type": "string"},
        },
        "required": [],
        "additionalProperties": False,
    },
    "read_previous_output": {
        "type": "object",
        "description": "Sohbette üretilmiş önceki belge adayını referans olarak okur.",
        "properties": {
            "reference_id": {"type": "string", "minLength": 1},
        },
        "required": ["reference_id"],
        "additionalProperties": False,
    },
    "edit_uploaded_word": {
        "type": "object",
        "description": "Yüklü .docx kopyasını OOXML üzerinden inceler veya düzenler.",
        "properties": {
            "attachment_id": {"type": "string"},
            "operation": {"type": "string", "enum": list(_WORD_OPERATIONS), "case_insensitive": True},
            "query": {"type": "string"},
            "offset": {"type": "integer"},
            "limit": {"type": "integer"},
            "view": {
                "type": "string",
                "enum": ["", "headings", "toc", "tables", "images", "elements", "outline", "compact"],
            },
            "operations": {"type": "array"},
            "action": {"type": "string"},
            "body_index": {"type": "integer"},
            "body_indices": {"type": "array", "item_type": "integer"},
            "heading_text": {"type": "string"},
            "headings": {"type": "array"},
            "sdt_index": {"type": "integer"},
            "table_index": {"type": "integer"},
            "row": {"type": "integer"},
            "col": {"type": "integer"},
            "position": {"type": "string", "enum": ["before", "after"]},
            "text": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"},
            "style": {"type": "string"},
            "max_level": {"type": "integer"},
            "title": {"type": "string"},
            "entries": {"type": "array"},
            "insert_before_body_index": {"type": "integer"},
            "level": {"type": "integer"},
            "numbered": {"type": "boolean"},
        },
        "required": ["operation"],
        "additionalProperties": False,
    },
    "edit_uploaded_workbook": {
        "type": "object",
        "description": "Yüklü .xls/.xlsx/.xlsm çalışma kitabını inceler veya düzenler.",
        "properties": {
            "attachment_id": {"type": "string"},
            "sheet_name": {"type": "string"},
            "sheet": {"type": "string"},
            "operation": {"type": "string", "enum": list(_WORKBOOK_OPERATIONS), "case_insensitive": True},
            "target_range": {"type": "string"},
            "source_row": {"type": "integer"},
            "source_range": {"type": "string"},
            "start_row": {"type": "integer"},
            "end_row": {"type": "integer"},
            "columns": {"type": ["array", "string"]},
            "operations": {"type": "array"},
            "allow_overwrite": {"type": "boolean"},
            "cell": {"type": "string"},
            "formula": {"type": "string"},
            "value": {"type": ["string", "number", "integer", "boolean"]},
        },
        "required": ["operation"],
        "additionalProperties": False,
    },
}


def normalize_tool_name(tool_name: str) -> str:
    """Araç adını küçük harfe indirger ve bilinen takma adları kanonik ada çevirir."""
    clean = str(tool_name or "").strip().lower()
    return TOOL_ALIASES.get(clean, clean)


def _matches_json_type(value: Any, expected: str | list[str]) -> bool:
    types = [expected] if isinstance(expected, str) else list(expected)
    for t in types:
        if t == "string" and isinstance(value, str):
            return True
        if t == "integer" and isinstance(value, int) and not isinstance(value, bool):
            return True
        if t == "number" and isinstance(value, (int, float)) and not isinstance(value, bool):
            return True
        if t == "boolean" and isinstance(value, bool):
            return True
        if t == "array" and isinstance(value, list):
            return True
        if t == "object" and isinstance(value, dict):
            return True
    return False


def _is_non_empty_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict)):
        return bool(value)
    return True


def validate_tool_call(tool_name: str, args: Any) -> dict[str, Any]:
    """Bir `(tool_name, args)` çiftini merkezi JSON şemasına göre doğrular."""
    raw_name = str(tool_name or "").strip()
    norm_name = normalize_tool_name(raw_name)
    schema = TOOL_JSON_SCHEMAS.get(norm_name)

    if schema is None:
        supported_list = ", ".join(sorted(TOOL_JSON_SCHEMAS.keys()))
        err = f"Geçersiz/tanımsız araç adı: '{raw_name}'. Desteklenen araçlar: {supported_list}."
        feedback = (
            "ARAÇ DOĞRULAMA HATASI\n"
            + json.dumps(
                {
                    "error": "unknown_tool",
                    "tool": raw_name,
                    "details": [err],
                    "instruction": "Yalnızca izin verilen araçlardan birini geçerli JSON şemasıyla çağır veya doğrudan Türkçe yanıt yaz.",
                },
                ensure_ascii=False,
            )
        )
        return {
            "ok": False,
            "tool": norm_name or raw_name,
            "errors": [err],
            "error_summary": err,
            "feedback": feedback,
            "schema": None,
        }

    if not isinstance(args, dict):
        err = f"'{norm_name}' aracı için 'args' alanı bir JSON nesnesi (object) olmalıdır."
        feedback = (
            f"ARAÇ DOĞRULAMA HATASI ({norm_name})\n"
            + json.dumps(
                {
                    "error": "invalid_args_type",
                    "tool": norm_name,
                    "details": [err],
                    "expected_properties": sorted((schema.get("properties") or {}).keys()),
                },
                ensure_ascii=False,
            )
        )
        return {
            "ok": False,
            "tool": norm_name,
            "errors": [err],
            "error_summary": err,
            "feedback": feedback,
            "schema": schema,
        }

    props: dict[str, dict[str, Any]] = dict(schema.get("properties") or {})
    errors: list[str] = []

    if schema.get("additionalProperties") is False:
        for key in args:
            if key not in props:
                allowed = ", ".join(sorted(props.keys())) or "(yok)"
                errors.append(
                    f"'{norm_name}' aracında desteklenmeyen parametre '{key}'. İzin verilen parametreler: {allowed}."
                )

    for req_key in schema.get("required") or []:
        if req_key not in args or args[req_key] is None:
            errors.append(f"'{norm_name}' aracı için zorunlu '{req_key}' parametresi eksik.")
        else:
            p_spec = props.get(req_key) or {}
            if p_spec.get("type") == "string" and isinstance(args[req_key], str) and not args[req_key].strip():
                errors.append(f"'{norm_name}' aracı için zorunlu '{req_key}' parametresi boş olamaz.")

    any_of_keys: list[str] = list(schema.get("required_any_of") or [])
    if any_of_keys and not any(_is_non_empty_value(args.get(k)) for k in any_of_keys):
        errors.append(
            f"'{norm_name}' aracı için şu parametrelerden en az biri dolu olmalıdır: {', '.join(any_of_keys)}."
        )

    for key, val in args.items():
        if key not in props or val is None:
            continue
        p_spec = props[key]
        expected_type = p_spec.get("type")
        if expected_type is not None and not _matches_json_type(val, expected_type):
            errors.append(
                f"'{norm_name}.{key}' parametresi yanlış tipte: beklenen={expected_type}, gelen={type(val).__name__}."
            )
            continue
        if isinstance(val, str) and p_spec.get("minLength", 0) > 0 and not val.strip():
            errors.append(f"'{norm_name}.{key}' parametresi boş metin olamaz.")
        enum_vals = p_spec.get("enum")
        if enum_vals is not None:
            if p_spec.get("case_insensitive") and isinstance(val, str):
                ok_enum = val.strip().upper() in {str(e).upper() for e in enum_vals}
            else:
                ok_enum = val in enum_vals
            if not ok_enum:
                errors.append(
                    f"'{norm_name}.{key}' için geçersiz değer '{val}'. İzin verilen değerler: {list(enum_vals)}."
                )
        if isinstance(val, list) and p_spec.get("item_type"):
            it = p_spec["item_type"]
            bad_items = [idx for idx, item in enumerate(val) if not _matches_json_type(item, it)]
            if bad_items:
                errors.append(
                    f"'{norm_name}.{key}' dizisinin öğeleri '{it}' tipinde olmalıdır (hatalı indeksler: {bad_items[:5]})."
                )

    if norm_name == "edit_uploaded_word" and str(args.get("operation") or "").strip().lower() == "apply_plan":
        ops = args.get("operations")
        if not (isinstance(ops, list) and ops and all(isinstance(item, dict) for item in ops)):
            errors.append("'edit_uploaded_word' ile 'operation=apply_plan' için boş olmayan bir 'operations' nesne listesi zorunludur.")

    if errors:
        summary = errors[0]
        feedback = (
            f"ARAÇ DOĞRULAMA HATASI ({norm_name})\n"
            + json.dumps(
                {
                    "error": "schema_validation_failed",
                    "tool": norm_name,
                    "details": errors,
                    "schema": {
                        "required": schema.get("required") or [],
                        "required_any_of": schema.get("required_any_of") or [],
                        "properties": {
                            k: {sk: sv for sk, sv in v.items() if sk in {"type", "enum"}}
                            for k, v in props.items()
                        },
                    },
                    "instruction": "Yukarıdaki şema hatalarını düzeltip tek geçerli JSON araç çağrısı gönder.",
                },
                ensure_ascii=False,
            )
        )
        return {
            "ok": False,
            "tool": norm_name,
            "errors": errors,
            "error_summary": summary,
            "feedback": feedback,
            "schema": schema,
        }

    return {
        "ok": True,
        "tool": norm_name,
        "errors": [],
        "error_summary": "",
        "feedback": "",
        "schema": schema,
    }
