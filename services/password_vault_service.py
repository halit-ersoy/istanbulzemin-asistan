"""İstanbulzemin AI — Şifreli Kasa (Password Vault) Servisi."""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence

from models.catalog_model import CatalogModel, normalize_turkish

logger = logging.getLogger("istanbulzemin.vault")

VAULT_MASK = "••••••••"

_VAULT_WRAPPED_SECRET_RE = re.compile(
    r"(?i)(\b(?:şifre(?:si|niz|m)?|parola(?:sı|nız|m)?|password|passcode|pin(?:\s+kodu)?)\b(?:\s*\*\*)?\s*:\s*(?:\*\*)?\s*)"
    r"(?:`([^`\n]+)`|\"([^\"\n]+)\"|'([^'\n]+)'|\*\*([^*\n]+)\*\*)"
)
_VAULT_PLAIN_SECRET_RE = re.compile(
    r"(?i)(\b(?:şifre(?:si|niz|m)?|parola(?:sı|nız|m)?|password|passcode|pin(?:\s+kodu)?)\b(?:\s*\*\*)?\s*:\s*(?:\*\*)?\s*)"
    r"([^\s`*\"'•\n][^\s\n]*)"
)
_VAULT_NON_SECRET_WORDS = frozenset(
    {
        "bulunamadı",
        "bulunamadi",
        "yok",
        "yoktur",
        "mevcut",
        "kapalı",
        "kapali",
        "reddedildi",
        "bilinmiyor",
        "gizli",
        "maskelendi",
    }
)


def has_vault_sources(
    coverage: Optional[dict[str, Any]] = None,
    citations: Optional[Sequence[Any]] = None,
    knowledge_type: Optional[str] = None,
) -> bool:
    """Kasa kaynağı (knowledge_type=='vault', vault_sources_count>0 veya source_type=='vault') olup olmadığını döner."""
    if str(knowledge_type or "").strip().lower() == "vault":
        return True
    if isinstance(coverage, dict):
        if str(coverage.get("knowledge_type") or "").strip().lower() == "vault":
            return True
        try:
            if int(coverage.get("vault_sources_count") or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
        resp_secs = coverage.get("response_sections")
        if isinstance(resp_secs, dict):
            scope_gaps = resp_secs.get("scope_and_gaps")
            if isinstance(scope_gaps, dict) and str(scope_gaps.get("knowledge_type") or "").strip().lower() == "vault":
                return True
            for ev in resp_secs.get("evidence") or ():
                if isinstance(ev, dict) and (
                    str(ev.get("source_type") or "").strip().lower() == "vault"
                    or bool(ev.get("vault_entry_id"))
                ):
                    return True
    for cit in citations or ():
        if isinstance(cit, dict) and (
            str(cit.get("source_type") or "").strip().lower() == "vault"
            or bool(cit.get("vault_entry_id"))
        ):
            return True
    return False


def extract_vault_entry_ids(
    coverage: Optional[dict[str, Any]] = None,
    citations: Optional[Sequence[Any]] = None,
) -> list[str]:
    """Atıflar ve kapsama yapısındaki benzersiz vault_entry_id değerlerini çıkarır."""
    ids: list[str] = []
    seen: set[str] = set()
    candidates: list[Any] = list(citations or ())
    if isinstance(coverage, dict):
        resp_secs = coverage.get("response_sections")
        if isinstance(resp_secs, dict):
            candidates.extend(resp_secs.get("evidence") or ())
    for item in candidates:
        if not isinstance(item, dict):
            continue
        vid = str(item.get("vault_entry_id") or "").strip()
        if vid and vid not in seen:
            seen.add(vid)
            ids.append(vid)
    return ids


def redact_vault_secrets(
    text: str,
    secrets: Optional[Sequence[str]] = None,
    *,
    mask: str = VAULT_MASK,
) -> str:
    """Kasa parolalarını ve 'Şifre:' / 'Parola:' kalıplarını kalıcı kayıtlarda maskeler."""
    if not text:
        return text
    out = str(text)
    exact_tokens: set[str] = set()
    for raw_s in secrets or ():
        s_val = str(raw_s or "")
        if len(s_val) >= 2:
            exact_tokens.add(s_val)
        s_trim = s_val.strip()
        if len(s_trim) >= 2:
            exact_tokens.add(s_trim)
    for tok in sorted(exact_tokens, key=len, reverse=True):
        if tok in out:
            out = out.replace(tok, mask)

    def _replace_wrapped(m: re.Match[str]) -> str:
        prefix = m.group(1)
        inner = m.group(2) or m.group(3) or m.group(4) or m.group(5) or ""
        if not inner or inner.strip() == mask:
            return m.group(0)
        full_val = m.group(0)[len(prefix):]
        if full_val.startswith("`"):
            return f"{prefix}`{mask}`"
        if full_val.startswith("**"):
            return f"{prefix}**{mask}**"
        if full_val.startswith('"'):
            return f'{prefix}"{mask}"'
        if full_val.startswith("'"):
            return f"{prefix}'{mask}'"
        return f"{prefix}{mask}"

    def _replace_plain(m: re.Match[str]) -> str:
        prefix = m.group(1)
        val = m.group(2)
        if not val or val == mask or mask in val:
            return m.group(0)
        if val.lower().rstrip(".,;:!?)") in _VAULT_NON_SECRET_WORDS:
            return m.group(0)
        return f"{prefix}{mask}"

    out = _VAULT_WRAPPED_SECRET_RE.sub(_replace_wrapped, out)
    out = _VAULT_PLAIN_SECRET_RE.sub(_replace_plain, out)
    return out


def redact_vault_obj(
    obj: Any,
    secrets: Optional[Sequence[str]] = None,
    *,
    mask: str = VAULT_MASK,
) -> Any:
    """Sözlük/liste yapılarındaki tüm metin alanlarını kopya üzerinde maskeler."""
    if isinstance(obj, str):
        return redact_vault_secrets(obj, secrets=secrets, mask=mask)
    if isinstance(obj, list):
        return [redact_vault_obj(item, secrets=secrets, mask=mask) for item in obj]
    if isinstance(obj, tuple):
        return tuple(redact_vault_obj(item, secrets=secrets, mask=mask) for item in obj)
    if isinstance(obj, dict):
        return {k: redact_vault_obj(v, secrets=secrets, mask=mask) for k, v in obj.items()}
    return obj


VAULT_CATEGORIES: dict[str, str] = {
    "document": "Belge Şifresi",
    "web": "Web / Portal",
    "email": "E-posta",
    "server": "Sunucu / Ağ",
    "software": "Yazılım / Uygulama",
    "other": "Diğer",
}

_CATEGORY_SYNONYMS: dict[str, tuple[str, ...]] = {
    "document": ("belge", "dokuman", "evrak", "pdf", "excel", "xlsx", "word", "zip", "rar", "arsiv", "dosya"),
    "web": ("web", "portal", "site", "panel", "giris", "tarayici", "ekap", "edevlet", "banka", "url"),
    "email": ("eposta", "e-posta", "mail", "gmail", "yandex", "outlook", "imap", "smtp"),
    "server": ("sunucu", "server", "ssh", "vpn", "ag", "network", "rdp", "nas", "ip", "veritabani", "db"),
    "software": ("yazilim", "uygulama", "program", "lisans", "erp", "muhasebe", "autocad", "sap"),
    "other": ("diger", "genel", "not", "pin", "kasa"),
}

_LIST_ALL_QUERY_CUES = (
    "tum sifre",
    "butun sifre",
    "hepsi",
    "listele",
    "neler var",
    "hangi sifreler",
    "kayitli sifre",
    "sifrelerim",
    "kasadaki",
)

_GENERIC_QUERY_STOPWORDS = {
    "sifre",
    "sifresi",
    "sifrem",
    "sifremi",
    "sifreyi",
    "parola",
    "parolasi",
    "parolam",
    "pin",
    "kodu",
    "nedir",
    "ne",
    "neler",
    "soyle",
    "ver",
    "getir",
    "bul",
    "goster",
    "acil",
    "hangi",
    "icin",
    "ile",
    "olan",
    "ac",
    "belge",
    "belgenin",
    "dosya",
    "dosyanin",
    "kullanici",
    "adi",
    "hesap",
    "giris",
    "bilgisi",
    "bilgileri",
    "kasasi",
    "yoneticisi",
    "kasadaki",
    "kayitli",
    "bana",
    "lutfen",
    "bir",
    "ve",
    "ya",
    "da",
    "mi",
    "mu",
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_vault_category(raw: Optional[str]) -> str:
    cleaned = str(raw or "").strip().lower()
    if cleaned in VAULT_CATEGORIES:
        return cleaned
    norm = normalize_turkish(cleaned)
    for cat_key, cat_label in VAULT_CATEGORIES.items():
        if norm == normalize_turkish(cat_label.lower()):
            return cat_key
    for cat_key, syns in _CATEGORY_SYNONYMS.items():
        if any(s in norm for s in syns):
            return cat_key
    return "other"


class VaultCipher:
    """Saf Python HMAC-SHA256 CTR + HMAC-SHA256 doğrulamalı kasa şifrelemesi."""

    _MEMORY_EPHEMERAL_KEYS: dict[int, bytes] = {}

    def __init__(self, db_path: str) -> None:
        self.db_path = str(db_path or "")
        self._key = self._load_or_create_key()

    def _load_or_create_key(self) -> bytes:
        env_secret = os.environ.get("ISTANBULZEMIN_VAULT_SECRET_KEY", "").strip()
        if env_secret:
            return hashlib.sha256(env_secret.encode("utf-8")).digest()

        if self.db_path and self.db_path != ":memory:":
            key_path = Path(self.db_path).resolve().parent / ".vaultkey"
            if key_path.exists():
                raw = key_path.read_text(encoding="utf-8").strip()
                if raw:
                    return base64.urlsafe_b64decode(raw.encode("ascii"))
            raw_bytes = secrets.token_bytes(32)
            encoded = base64.urlsafe_b64encode(raw_bytes).decode("ascii")
            key_path.parent.mkdir(parents=True, exist_ok=True)
            key_path.write_text(encoded, encoding="utf-8")
            try:
                os.chmod(key_path, 0o600)
            except Exception:
                pass
            return raw_bytes

        cache_id = hash(self.db_path or ":memory:")
        cached = self._MEMORY_EPHEMERAL_KEYS.get(cache_id)
        if cached is not None:
            return cached
        ephemeral = secrets.token_bytes(32)
        self._MEMORY_EPHEMERAL_KEYS[cache_id] = ephemeral
        return ephemeral

    def _derive_keys(self) -> tuple[bytes, bytes]:
        enc_key = hmac.new(self._key, b"iz-vault-enc-v1", hashlib.sha256).digest()
        mac_key = hmac.new(self._key, b"iz-vault-mac-v1", hashlib.sha256).digest()
        return enc_key, mac_key

    @staticmethod
    def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
        out = bytearray()
        counter = 0
        while len(out) < length:
            block = hmac.new(enc_key, nonce + counter.to_bytes(4, "big"), hashlib.sha256).digest()
            out.extend(block)
            counter += 1
        return bytes(out[:length])

    def encrypt(self, plaintext: str) -> str:
        raw = str(plaintext or "").encode("utf-8")
        enc_key, mac_key = self._derive_keys()
        nonce = secrets.token_bytes(16)
        stream = self._keystream(enc_key, nonce, len(raw))
        ciphertext = bytes(a ^ b for a, b in zip(raw, stream))
        mac = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
        blob = b"v1" + nonce + mac + ciphertext
        return "v1:" + base64.urlsafe_b64encode(blob).decode("ascii")

    def decrypt(self, token: str) -> str:
        text = str(token or "").strip()
        if not text:
            return ""
        if not text.startswith("v1:"):
            raise ValueError("Desteklenmeyen kasa şifre formatı.")
        blob = base64.urlsafe_b64decode(text[3:].encode("ascii"))
        if len(blob) < 2 + 16 + 32 or blob[:2] != b"v1":
            raise ValueError("Bozuk veya geçersiz kasa şifresi.")
        nonce = blob[2:18]
        mac = blob[18:50]
        ciphertext = blob[50:]
        enc_key, mac_key = self._derive_keys()
        expected_mac = hmac.new(mac_key, b"v1" + nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected_mac):
            raise ValueError("Kasa şifresi bütünlük doğrulaması başarısız.")
        stream = self._keystream(enc_key, nonce, len(ciphertext))
        plain = bytes(a ^ b for a, b in zip(ciphertext, stream))
        return plain.decode("utf-8")


class PasswordVaultService:
    """Kullanıcıya özel ve ekip içi paylaşımlı şifreli kasa yönetimi."""

    def __init__(self, catalog: CatalogModel) -> None:
        self.catalog = catalog
        self.cipher = VaultCipher(catalog.db_path)

    @staticmethod
    def _clean_owner(owner_user_id: Optional[str]) -> str:
        cleaned = str(owner_user_id or "").strip()
        if not cleaned:
            raise PermissionError("Şifre Kasası yalnızca oturum açmış kullanıcılar tarafından kullanılabilir.")
        return cleaned

    @staticmethod
    def _row_to_safe_dict(
        row: Any,
        *,
        viewer_user_id: str,
        is_admin: bool = False,
        doc_file_name: Optional[str] = None,
        owner_display_name: Optional[str] = None,
    ) -> dict[str, Any]:
        owner_id = str(row["owner_user_id"] or "").strip()
        is_shared = bool(row["is_shared"])
        is_owner = owner_id == viewer_user_id
        can_modify = is_owner or bool(is_admin)
        cat_key = normalize_vault_category(row["category"])
        return {
            "id": str(row["id"]),
            "owner_user_id": owner_id,
            "owner_name": owner_display_name or "",
            "title": str(row["title"] or ""),
            "category": cat_key,
            "category_label": VAULT_CATEGORIES.get(cat_key, "Diğer"),
            "target_name": str(row["target_name"] or ""),
            "doc_id": int(row["doc_id"]) if row["doc_id"] is not None else None,
            "doc_file_name": doc_file_name or "",
            "url": str(row["url"] or ""),
            "username": str(row["username"] or ""),
            "masked_secret": "••••••••",
            "has_secret": bool(str(row["encrypted_secret"] or "").strip()),
            "notes": str(row["notes"] or ""),
            "is_shared": is_shared,
            "is_owner": is_owner,
            "can_edit": can_modify,
            "can_delete": can_modify,
            "created_at": str(row["created_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
        }

    def _resolve_doc_id_and_name(self, doc_id: Optional[Any], target_name: str) -> tuple[Optional[int], str]:
        resolved_id: Optional[int] = None
        resolved_name = str(target_name or "").strip()
        if doc_id not in (None, "", 0, "0"):
            try:
                candidate = int(doc_id)
                if candidate > 0:
                    row = self.catalog._conn.execute(
                        "SELECT id, file_name FROM documents WHERE id = ? AND is_deleted = 0",
                        (candidate,),
                    ).fetchone()
                    if row is not None:
                        resolved_id = int(row["id"])
                        if not resolved_name:
                            resolved_name = str(row["file_name"] or "").strip()
            except (TypeError, ValueError):
                pass
        if resolved_id is None and resolved_name:
            row = self.catalog._conn.execute(
                "SELECT id, file_name FROM documents WHERE lower(file_name) = lower(?) AND is_deleted = 0 LIMIT 1",
                (resolved_name,),
            ).fetchone()
            if row is not None:
                resolved_id = int(row["id"])
        return resolved_id, resolved_name

    def _fetch_accessible_rows(self, viewer_user_id: str, *, is_admin: bool = False) -> list[dict[str, Any]]:
        if is_admin:
            rows = self.catalog._conn.execute(
                """
                SELECT v.*,
                       d.file_name AS doc_file_name,
                       COALESCE(NULLIF(u.full_name, ''), u.email, '') AS owner_display_name
                FROM password_vault_entries v
                LEFT JOIN documents d ON d.id = v.doc_id AND d.is_deleted = 0
                LEFT JOIN users u ON u.id = v.owner_user_id
                ORDER BY v.updated_at DESC, v.created_at DESC
                """
            ).fetchall()
        else:
            rows = self.catalog._conn.execute(
                """
                SELECT v.*,
                       d.file_name AS doc_file_name,
                       COALESCE(NULLIF(u.full_name, ''), u.email, '') AS owner_display_name
                FROM password_vault_entries v
                LEFT JOIN documents d ON d.id = v.doc_id AND d.is_deleted = 0
                LEFT JOIN users u ON u.id = v.owner_user_id
                WHERE v.owner_user_id = ? OR v.is_shared = 1
                ORDER BY v.updated_at DESC, v.created_at DESC
                """,
                (viewer_user_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _searchable_blob(row: dict[str, Any]) -> str:
        cat_key = normalize_vault_category(row.get("category"))
        cat_label = VAULT_CATEGORIES.get(cat_key, "Diğer")
        parts = [
            str(row.get("title") or ""),
            cat_key,
            cat_label,
            str(row.get("target_name") or ""),
            str(row.get("doc_file_name") or ""),
            str(row.get("url") or ""),
            str(row.get("username") or ""),
            str(row.get("notes") or ""),
        ]
        return normalize_turkish(" ".join(p for p in parts if p).lower())

    def list_entries(
        self,
        owner_user_id: Optional[str],
        *,
        query: str = "",
        category: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        viewer = self._clean_owner(owner_user_id)
        rows = self._fetch_accessible_rows(viewer, is_admin=is_admin)
        cat_filter = normalize_vault_category(category) if str(category or "").strip() else ""
        q_norm = normalize_turkish(str(query or "").strip().lower())
        q_tokens = [tok for tok in q_norm.replace("/", " ").replace("-", " ").split() if tok]

        filtered: list[dict[str, Any]] = []
        total_accessible = len(rows)
        doc_count = 0
        shared_count = 0

        for r in rows:
            cat_key = normalize_vault_category(r.get("category"))
            if cat_key == "document":
                doc_count += 1
            if bool(r.get("is_shared")):
                shared_count += 1
            if cat_filter and cat_key != cat_filter:
                continue
            if q_tokens:
                blob = self._searchable_blob(r)
                if not all(tok in blob for tok in q_tokens):
                    continue
            filtered.append(
                self._row_to_safe_dict(
                    r,
                    viewer_user_id=viewer,
                    is_admin=is_admin,
                    doc_file_name=str(r.get("doc_file_name") or ""),
                    owner_display_name=str(r.get("owner_display_name") or ""),
                )
            )

        return {
            "entries": filtered,
            "stats": {
                "total": total_accessible,
                "document_count": doc_count,
                "shared_count": shared_count,
                "private_count": max(0, total_accessible - shared_count),
            },
            "categories": [
                {"key": k, "label": v}
                for k, v in VAULT_CATEGORIES.items()
            ],
        }

    def reveal_entry_secret(
        self,
        entry_id: str,
        owner_user_id: Optional[str],
        *,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        viewer = self._clean_owner(owner_user_id)
        eid = str(entry_id or "").strip()
        if not eid:
            raise ValueError("Geçersiz kayıt kimliği.")
        row = self.catalog._conn.execute(
            "SELECT * FROM password_vault_entries WHERE id = ?",
            (eid,),
        ).fetchone()
        if row is None:
            raise KeyError("Şifre kaydı bulunamadı.")
        row_owner = str(row["owner_user_id"] or "").strip()
        is_shared = bool(row["is_shared"])
        if row_owner != viewer and not is_shared and not is_admin:
            raise PermissionError("Bu özel şifre kaydını görüntüleme yetkiniz yok.")
        password = self.cipher.decrypt(str(row["encrypted_secret"] or ""))
        return {
            "id": eid,
            "title": str(row["title"] or ""),
            "username": str(row["username"] or ""),
            "password": password,
        }

    def create_entry(
        self,
        owner_user_id: Optional[str],
        *,
        title: str,
        password: str,
        category: str = "other",
        target_name: str = "",
        doc_id: Optional[int] = None,
        url: str = "",
        username: str = "",
        notes: str = "",
        is_shared: bool = False,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        owner = self._clean_owner(owner_user_id)
        clean_title = str(title or "").strip()
        clean_password = str(password or "")
        if not clean_title:
            raise ValueError("Başlık alanı zorunludur.")
        if not clean_password:
            raise ValueError("Şifre / parola alanı zorunludur.")

        clean_cat = normalize_vault_category(category)
        resolved_doc_id, resolved_target = self._resolve_doc_id_and_name(doc_id, target_name)
        now = _now_iso()
        entry_id = f"vlt_{uuid.uuid4().hex[:16]}"
        encrypted = self.cipher.encrypt(clean_password)

        with self.catalog._write_lock:
            self.catalog._conn.execute(
                """
                INSERT INTO password_vault_entries (
                    id, owner_user_id, title, category, target_name, doc_id,
                    url, username, encrypted_secret, notes, is_shared, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry_id,
                    owner,
                    clean_title[:160],
                    clean_cat,
                    resolved_target[:260],
                    resolved_doc_id,
                    str(url or "").strip()[:500],
                    str(username or "").strip()[:200],
                    encrypted,
                    str(notes or "").strip()[:2000],
                    1 if is_shared else 0,
                    now,
                    now,
                ),
            )
            self.catalog._conn.commit()

        row = self.catalog._conn.execute(
            """
            SELECT v.*, d.file_name AS doc_file_name,
                   COALESCE(NULLIF(u.full_name, ''), u.email, '') AS owner_display_name
            FROM password_vault_entries v
            LEFT JOIN documents d ON d.id = v.doc_id AND d.is_deleted = 0
            LEFT JOIN users u ON u.id = v.owner_user_id
            WHERE v.id = ?
            """,
            (entry_id,),
        ).fetchone()
        return self._row_to_safe_dict(
            row,
            viewer_user_id=owner,
            is_admin=is_admin,
            doc_file_name=str(row["doc_file_name"] or ""),
            owner_display_name=str(row["owner_display_name"] or ""),
        )

    def update_entry(
        self,
        entry_id: str,
        owner_user_id: Optional[str],
        *,
        title: Optional[str] = None,
        password: Optional[str] = None,
        category: Optional[str] = None,
        target_name: Optional[str] = None,
        doc_id: Optional[int] = None,
        url: Optional[str] = None,
        username: Optional[str] = None,
        notes: Optional[str] = None,
        is_shared: Optional[bool] = None,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        actor = self._clean_owner(owner_user_id)
        eid = str(entry_id or "").strip()
        if not eid:
            raise ValueError("Geçersiz kayıt kimliği.")
        existing = self.catalog._conn.execute(
            "SELECT * FROM password_vault_entries WHERE id = ?",
            (eid,),
        ).fetchone()
        if existing is None:
            raise KeyError("Şifre kaydı bulunamadı.")

        row_owner = str(existing["owner_user_id"] or "").strip()
        row_shared = bool(existing["is_shared"])
        if row_owner != actor and not is_admin:
            raise PermissionError("Bu şifre kaydını düzenleme yetkiniz yok.")

        new_title = str(existing["title"] or "") if title is None else str(title).strip()
        if not new_title:
            raise ValueError("Başlık alanı boş bırakılamaz.")
        new_cat = str(existing["category"] or "other") if category is None else normalize_vault_category(category)
        raw_target = str(existing["target_name"] or "") if target_name is None else str(target_name).strip()
        raw_doc_id = existing["doc_id"] if doc_id is None else doc_id
        resolved_doc_id, resolved_target = self._resolve_doc_id_and_name(raw_doc_id, raw_target)
        new_url = str(existing["url"] or "") if url is None else str(url).strip()
        new_username = str(existing["username"] or "") if username is None else str(username).strip()
        new_notes = str(existing["notes"] or "") if notes is None else str(notes).strip()
        new_shared = row_shared if is_shared is None else bool(is_shared)

        if password is not None and str(password) != "":
            new_encrypted = self.cipher.encrypt(str(password))
        else:
            new_encrypted = str(existing["encrypted_secret"] or "")

        now = _now_iso()
        with self.catalog._write_lock:
            self.catalog._conn.execute(
                """
                UPDATE password_vault_entries
                SET title = ?,
                    category = ?,
                    target_name = ?,
                    doc_id = ?,
                    url = ?,
                    username = ?,
                    encrypted_secret = ?,
                    notes = ?,
                    is_shared = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title[:160],
                    new_cat,
                    resolved_target[:260],
                    resolved_doc_id,
                    new_url[:500],
                    new_username[:200],
                    new_encrypted,
                    new_notes[:2000],
                    1 if new_shared else 0,
                    now,
                    eid,
                ),
            )
            self.catalog._conn.commit()

        row = self.catalog._conn.execute(
            """
            SELECT v.*, d.file_name AS doc_file_name,
                   COALESCE(NULLIF(u.full_name, ''), u.email, '') AS owner_display_name
            FROM password_vault_entries v
            LEFT JOIN documents d ON d.id = v.doc_id AND d.is_deleted = 0
            LEFT JOIN users u ON u.id = v.owner_user_id
            WHERE v.id = ?
            """,
            (eid,),
        ).fetchone()
        return self._row_to_safe_dict(
            row,
            viewer_user_id=actor,
            is_admin=is_admin,
            doc_file_name=str(row["doc_file_name"] or ""),
            owner_display_name=str(row["owner_display_name"] or ""),
        )

    def delete_entry(self, entry_id: str, owner_user_id: Optional[str], *, is_admin: bool = False) -> bool:
        actor = self._clean_owner(owner_user_id)
        eid = str(entry_id or "").strip()
        if not eid:
            return False
        existing = self.catalog._conn.execute(
            "SELECT owner_user_id, is_shared FROM password_vault_entries WHERE id = ?",
            (eid,),
        ).fetchone()
        if existing is None:
            return False
        row_owner = str(existing["owner_user_id"] or "").strip()
        if row_owner != actor and not is_admin:
            raise PermissionError("Bu şifre kaydını silme yetkiniz yok.")
        with self.catalog._write_lock:
            cur = self.catalog._conn.execute(
                "DELETE FROM password_vault_entries WHERE id = ?",
                (eid,),
            )
            self.catalog._conn.commit()
            return cur.rowcount > 0

    def list_archive_document_choices(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.catalog._conn.execute(
            """
            SELECT id, file_name
            FROM documents
            WHERE is_deleted = 0
            ORDER BY file_name COLLATE NOCASE ASC
            LIMIT ?
            """,
            (max(1, min(int(limit or 200), 500)),),
        ).fetchall()
        return [{"doc_id": int(r["id"]), "file_name": str(r["file_name"] or "")} for r in rows]

    def search_entries_for_assistant(
        self,
        owner_user_id: Optional[str],
        *,
        query: str = "",
        category: str = "",
        target_name: str = "",
        limit: int = 8,
        is_admin: bool = False,
    ) -> dict[str, Any]:
        viewer = self._clean_owner(owner_user_id)
        rows = self._fetch_accessible_rows(viewer, is_admin=is_admin)
        eff_limit = max(1, min(int(limit or 8), 20))
        if not rows:
            return {"matches": [], "total_accessible": 0}

        cat_filter = normalize_vault_category(category) if str(category or "").strip() else ""
        combined_raw = " ".join(p for p in (str(query or "").strip(), str(target_name or "").strip()) if p).strip()
        combined_norm = normalize_turkish(combined_raw.lower())
        wants_all = (not combined_norm) or any(cue in combined_norm for cue in _LIST_ALL_QUERY_CUES)

        raw_tokens = [
            tok.strip(".,:;!?()[]{}\"'`")
            for tok in combined_norm.replace("/", " ").replace("-", " ").replace("_", " ").split()
        ]
        meaningful_tokens = [
            tok for tok in raw_tokens
            if len(tok) >= 2 and tok not in _GENERIC_QUERY_STOPWORDS
        ]

        scored: list[tuple[int, dict[str, Any]]] = []
        for r in rows:
            cat_key = normalize_vault_category(r.get("category"))
            if cat_filter and cat_key != cat_filter:
                continue

            title_norm = normalize_turkish(str(r.get("title") or "").lower())
            target_norm = normalize_turkish(str(r.get("target_name") or "").lower())
            doc_norm = normalize_turkish(str(r.get("doc_file_name") or "").lower())
            user_norm = normalize_turkish(str(r.get("username") or "").lower())
            url_norm = normalize_turkish(str(r.get("url") or "").lower())
            notes_norm = normalize_turkish(str(r.get("notes") or "").lower())
            cat_label_norm = normalize_turkish(VAULT_CATEGORIES.get(cat_key, "").lower())
            full_blob = " ".join((title_norm, target_norm, doc_norm, user_norm, url_norm, notes_norm, cat_label_norm))

            if wants_all and not meaningful_tokens:
                scored.append((10, r))
                continue

            score = 0
            if combined_norm and len(combined_norm) >= 3:
                if combined_norm in title_norm or combined_norm in target_norm or combined_norm in doc_norm:
                    score += 60
                elif combined_norm in full_blob:
                    score += 35

            matched_tokens = 0
            for tok in meaningful_tokens:
                if tok in title_norm:
                    score += 24
                    matched_tokens += 1
                elif tok in target_norm or tok in doc_norm:
                    score += 20
                    matched_tokens += 1
                elif tok in url_norm or tok in user_norm:
                    score += 14
                    matched_tokens += 1
                elif tok in notes_norm or tok in cat_label_norm:
                    score += 10
                    matched_tokens += 1

            if meaningful_tokens and matched_tokens == len(meaningful_tokens):
                score += 20
            if score > 0 or (wants_all and not meaningful_tokens):
                scored.append((score, r))

        # Eğer anlamlı anahtar kelimelerle kesin eşleşme yoksa ama kullanıcının
        # sorduğu kategori/belge filtresinde az sayıda kayıt varsa adayları döndürmek
        # yerine yalnızca eşleşenleri döndür (alakasız şifre sızmasını önle); ancak
        # "tüm şifreler" sorulduysa hepsini döndür.
        scored.sort(key=lambda item: (-item[0], str(item[1].get("updated_at") or "")), reverse=False)
        selected_rows = [item[1] for item in scored[:eff_limit]]

        matches: list[dict[str, Any]] = []
        for r in selected_rows:
            cat_key = normalize_vault_category(r.get("category"))
            try:
                decrypted = self.cipher.decrypt(str(r.get("encrypted_secret") or ""))
            except Exception:
                logger.warning("Kasa kaydı şifresi çözülemedi: %s", r.get("id"))
                continue
            matches.append(
                {
                    "id": str(r["id"]),
                    "title": str(r.get("title") or ""),
                    "category": cat_key,
                    "category_label": VAULT_CATEGORIES.get(cat_key, "Diğer"),
                    "target_name": str(r.get("target_name") or ""),
                    "doc_id": int(r["doc_id"]) if r.get("doc_id") is not None else None,
                    "doc_file_name": str(r.get("doc_file_name") or ""),
                    "url": str(r.get("url") or ""),
                    "username": str(r.get("username") or ""),
                    "password": decrypted,
                    "notes": str(r.get("notes") or ""),
                    "is_shared": bool(r.get("is_shared")),
                    "is_owner": str(r.get("owner_user_id") or "") == viewer,
                    "owner_name": str(r.get("owner_display_name") or ""),
                    "updated_at": str(r.get("updated_at") or ""),
                }
            )

        return {
            "matches": matches,
            "total_accessible": len(rows),
        }

    def resolve_entry_secrets(self, entry_ids: Sequence[str]) -> list[str]:
        """Verilen kasa kayıt ID'lerinin çözülmüş parolalarını yalnız maskeleme amacıyla döndürür."""
        clean_ids = [str(eid or "").strip() for eid in (entry_ids or ()) if str(eid or "").strip()]
        if not clean_ids:
            return []
        placeholders = ",".join("?" for _ in clean_ids)
        try:
            rows = self.catalog._conn.execute(
                f"SELECT encrypted_secret FROM password_vault_entries WHERE id IN ({placeholders})",
                tuple(clean_ids),
            ).fetchall()
        except Exception:
            return []
        resolved: list[str] = []
        for r in rows:
            try:
                plain = self.cipher.decrypt(str(r["encrypted_secret"] or ""))
            except Exception:
                continue
            if plain and plain not in resolved:
                resolved.append(plain)
        return resolved
