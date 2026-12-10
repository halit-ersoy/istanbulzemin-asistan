"""İstanbulzemin AI — Kullanıcı Kimlik Doğrulama, Oturum ve Yönetici Servisi."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from models.catalog_model import CatalogModel

_PBKDF2_ITERATIONS = 210_000
_SESSION_TTL_DAYS = 30
_DEFAULT_ADMIN_EMAIL = "admin@istanbulzemin.com"
_DEFAULT_ADMIN_NAME = "Sistem Yöneticisi"
_DEFAULT_ADMIN_PASSWORD = "12345678"


class AuthService:
    """Kullanıcı hesapları, şifre doğrulama, cookie oturumları ve yönetici işlemleri."""

    def __init__(self, catalog: CatalogModel) -> None:
        self.catalog = catalog

    def _active_catalog(self) -> CatalogModel:
        resolver = getattr(self.catalog, "_resolve_active_catalog", None)
        if callable(resolver):
            resolved = resolver()
            if resolved is not None:
                return resolved
        return self.catalog

    @staticmethod
    def normalize_email(email: str) -> str:
        return " ".join((email or "").strip().lower().split())

    @staticmethod
    def validate_email(email: str) -> str:
        clean = AuthService.normalize_email(email)
        if not clean or "@" not in clean:
            raise ValueError("Geçerli bir e-posta adresi girin (ör. zeynep@istanbulzemin.com).")
        local, domain = clean.split("@", 1)
        if not local or not domain or "." not in domain or " " in clean:
            raise ValueError("Geçerli bir e-posta adresi girin (ör. zeynep@istanbulzemin.com).")
        return clean

    @staticmethod
    def hash_token(raw_token: str) -> str:
        clean = (raw_token or "").strip()
        if not clean:
            return ""
        return hashlib.sha256(clean.encode("utf-8")).hexdigest()

    @staticmethod
    def hash_password(password: str) -> str:
        pw = str(password or "")
        salt = secrets.token_bytes(16)
        dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
        return f"pbkdf2_sha256${_PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"

    @staticmethod
    def verify_password(password: str, stored_hash: str) -> bool:
        try:
            algo, iter_str, salt_hex, dk_hex = str(stored_hash or "").split("$", 3)
            if algo != "pbkdf2_sha256":
                return False
            iterations = int(iter_str)
            salt = bytes.fromhex(salt_hex)
            expected_dk = bytes.fromhex(dk_hex)
        except Exception:
            return False
        actual_dk = hashlib.pbkdf2_hmac("sha256", str(password or "").encode("utf-8"), salt, iterations)
        return hmac.compare_digest(actual_dk, expected_dk)

    @staticmethod
    def _sanitize_user(row: Any) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "email": str(row["email"]),
            "full_name": str(row["full_name"]),
            "role": str(row["role"]),
            "is_active": bool(row["is_active"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
            "last_login_at": row["last_login_at"] if row["last_login_at"] else None,
        }

    def ensure_initial_admin(self) -> Optional[dict[str, Any]]:
        """Sistemde hiç yönetici yoksa varsayılan admin hesabını oluşturur."""
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        row = target._conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'").fetchone()
        if row and int(row["cnt"] or 0) > 0:
            return None
        now = datetime.now(timezone.utc).isoformat()
        admin_id = uuid.uuid4().hex
        pw_hash = self.hash_password(_DEFAULT_ADMIN_PASSWORD)
        with target.atomic(label="ensure_initial_admin"):
            recheck = target._conn.execute("SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin'").fetchone()
            if recheck and int(recheck["cnt"] or 0) > 0:
                return None
            existing_email = target._conn.execute(
                "SELECT id FROM users WHERE LOWER(email) = LOWER(?)",
                (_DEFAULT_ADMIN_EMAIL,),
            ).fetchone()
            if existing_email:
                target._conn.execute(
                    "UPDATE users SET role = 'admin', is_active = 1, updated_at = ? WHERE id = ?",
                    (now, existing_email["id"]),
                )
                updated = target._conn.execute("SELECT * FROM users WHERE id = ?", (existing_email["id"],)).fetchone()
                return self._sanitize_user(updated) if updated else None
            target._conn.execute(
                """
                INSERT INTO users (id, email, full_name, password_hash, role, is_active, created_at, updated_at, last_login_at)
                VALUES (?, ?, ?, ?, 'admin', 1, ?, ?, NULL)
                """,
                (admin_id, _DEFAULT_ADMIN_EMAIL, _DEFAULT_ADMIN_NAME, pw_hash, now, now),
            )
        created = target._conn.execute("SELECT * FROM users WHERE id = ?", (admin_id,)).fetchone()
        return self._sanitize_user(created) if created else None

    def login(
        self,
        email: str,
        password: str,
        *,
        user_agent: str = "",
        ip_address: str = "",
    ) -> dict[str, Any]:
        clean_email = self.normalize_email(email)
        pw = str(password or "")
        if not clean_email or not pw:
            raise ValueError("E-posta ve şifre gereklidir.")
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        user_row = target._conn.execute(
            "SELECT * FROM users WHERE LOWER(email) = LOWER(?)",
            (clean_email,),
        ).fetchone()
        if not user_row or not self.verify_password(pw, user_row["password_hash"]):
            raise ValueError("Geçersiz e-posta veya şifre.")
        if not bool(user_row["is_active"]):
            raise PermissionError("Hesabınız devre dışı bırakılmış. Lütfen yönetici ile iletişime geçin.")

        raw_token = secrets.token_urlsafe(32)
        token_hash = self.hash_token(raw_token)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        expires_at = (now_dt + timedelta(days=_SESSION_TTL_DAYS)).isoformat()
        clean_ua = str(user_agent or "")[:240]
        clean_ip = str(ip_address or "")[:64]

        with target.atomic(label="auth_login"):
            target._conn.execute(
                """
                INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at, last_seen_at, user_agent, ip_address)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (token_hash, user_row["id"], now, expires_at, now, clean_ua, clean_ip),
            )
            target._conn.execute(
                "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
                (now, now, user_row["id"]),
            )
        fresh = target._conn.execute("SELECT * FROM users WHERE id = ?", (user_row["id"],)).fetchone()
        return {
            "token": raw_token,
            "expires_at": expires_at,
            "user": self._sanitize_user(fresh or user_row),
        }

    def resolve_session_user(self, raw_token: Optional[str]) -> Optional[dict[str, Any]]:
        token_hash = self.hash_token(raw_token or "")
        if not token_hash:
            return None
        cat = self._active_catalog()
        row = cat._conn.execute(
            """
            SELECT s.token_hash, s.expires_at, s.last_seen_at,
                   u.id, u.email, u.full_name, u.role, u.is_active, u.created_at, u.updated_at, u.last_login_at
            FROM auth_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row:
            return None
        now_dt = datetime.now(timezone.utc)
        try:
            exp_dt = datetime.fromisoformat(str(row["expires_at"]))
            if exp_dt.tzinfo is None:
                exp_dt = exp_dt.replace(tzinfo=timezone.utc)
        except Exception:
            exp_dt = now_dt - timedelta(seconds=1)
        if exp_dt <= now_dt or not bool(row["is_active"]):
            try:
                target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
                with target.atomic(label="auth_session_expire"):
                    target._conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
            except Exception:
                pass
            return None
        try:
            seen_dt = datetime.fromisoformat(str(row["last_seen_at"]))
            if seen_dt.tzinfo is None:
                seen_dt = seen_dt.replace(tzinfo=timezone.utc)
            if (now_dt - seen_dt).total_seconds() >= 300:
                target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
                with target.atomic(label="auth_session_touch"):
                    target._conn.execute(
                        "UPDATE auth_sessions SET last_seen_at = ? WHERE token_hash = ?",
                        (now_dt.isoformat(), token_hash),
                    )
        except Exception:
            pass
        return self._sanitize_user(row)

    def logout(self, raw_token: Optional[str]) -> bool:
        token_hash = self.hash_token(raw_token or "")
        if not token_hash:
            return False
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        with target.atomic(label="auth_logout"):
            cur = target._conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))
            return cur.rowcount > 0

    def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
        *,
        keep_token: Optional[str] = None,
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        if not uid:
            raise LookupError("Kullanıcı oturumu bulunamadı.")
        if len(str(new_password or "")) < 6:
            raise ValueError("Yeni şifre en az 6 karakter olmalıdır.")
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        user_row = target._conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not user_row:
            raise LookupError("Kullanıcı bulunamadı.")
        if not self.verify_password(current_password, user_row["password_hash"]):
            raise ValueError("Mevcut şifreniz hatalı.")

        new_hash = self.hash_password(new_password)
        now = datetime.now(timezone.utc).isoformat()
        keep_hash = self.hash_token(keep_token or "")
        with target.atomic(label="auth_change_password"):
            target._conn.execute(
                "UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?",
                (new_hash, now, uid),
            )
            if keep_hash:
                target._conn.execute(
                    "DELETE FROM auth_sessions WHERE user_id = ? AND token_hash != ?",
                    (uid, keep_hash),
                )
            else:
                target._conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (uid,))
        fresh = target._conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return self._sanitize_user(fresh or user_row)

    def list_users(self) -> list[dict[str, Any]]:
        cat = self._active_catalog()
        rows = cat._conn.execute(
            """
            SELECT u.*, COUNT(s.id) AS chat_count
            FROM users u
            LEFT JOIN chat_sessions s ON s.owner_user_id = u.id
            GROUP BY u.id
            ORDER BY CASE WHEN u.role = 'admin' THEN 0 ELSE 1 END, u.created_at ASC
            """
        ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = self._sanitize_user(row)
            item["chat_count"] = int(row["chat_count"] or 0)
            items.append(item)
        return items

    def create_user(
        self,
        email: str,
        full_name: str,
        password: str,
        *,
        role: str = "user",
    ) -> dict[str, Any]:
        clean_email = self.validate_email(email)
        clean_name = " ".join((full_name or "").strip().split())
        if not clean_name:
            raise ValueError("Ad soyad alanı boş olamaz.")
        if len(str(password or "")) < 6:
            raise ValueError("Şifre en az 6 karakter olmalıdır.")
        clean_role = str(role or "user").strip().lower()
        if clean_role not in {"admin", "user"}:
            raise ValueError("Rol yalnızca 'admin' veya 'user' olabilir.")
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        existing = target._conn.execute(
            "SELECT id FROM users WHERE LOWER(email) = LOWER(?)",
            (clean_email,),
        ).fetchone()
        if existing:
            raise FileExistsError("Bu e-posta adresiyle kayıtlı bir kullanıcı zaten var.")
        user_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        pw_hash = self.hash_password(password)
        with target.atomic(label="admin_create_user"):
            target._conn.execute(
                """
                INSERT INTO users (id, email, full_name, password_hash, role, is_active, created_at, updated_at, last_login_at)
                VALUES (?, ?, ?, ?, ?, 1, ?, ?, NULL)
                """,
                (user_id, clean_email, clean_name[:120], pw_hash, clean_role, now, now),
            )
        row = target._conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        result = self._sanitize_user(row)
        result["chat_count"] = 0
        return result

    def update_user(
        self,
        user_id: str,
        *,
        full_name: Optional[str] = None,
        is_active: Optional[bool] = None,
        role: Optional[str] = None,
        new_password: Optional[str] = None,
        actor_user_id: Optional[str] = None,
    ) -> dict[str, Any]:
        uid = (user_id or "").strip()
        if not uid:
            raise LookupError("Kullanıcı bulunamadı.")
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        existing = target._conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not existing:
            raise LookupError("Kullanıcı bulunamadı.")

        updates: list[str] = []
        params: list[Any] = []
        revoke_sessions = False

        if full_name is not None:
            clean_name = " ".join(str(full_name).strip().split())
            if not clean_name:
                raise ValueError("Ad soyad alanı boş olamaz.")
            updates.append("full_name = ?")
            params.append(clean_name[:120])

        effective_role = str(existing["role"] or "user").strip().lower()
        if role is not None:
            next_role = str(role).strip().lower()
            if next_role not in {"admin", "user"}:
                raise ValueError("Rol yalnızca 'admin' veya 'user' olabilir.")
            if next_role != effective_role:
                if effective_role == "admin" and next_role != "admin":
                    if actor_user_id and actor_user_id == uid:
                        raise ValueError("Kendi yönetici yetkinizi kaldıramazsınız.")
                    other_admins = target._conn.execute(
                        "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                        (uid,),
                    ).fetchone()
                    if not other_admins or int(other_admins["cnt"] or 0) == 0:
                        raise ValueError("Sistemdeki son aktif yönetici hesabının rolü düşürülemez.")
                effective_role = next_role
                updates.append("role = ?")
                params.append(next_role)
                revoke_sessions = True

        if is_active is not None:
            next_active = bool(is_active)
            if not next_active:
                if actor_user_id and actor_user_id == uid:
                    raise ValueError("Kendi hesabınızı devre dışı bırakamazsınız.")
                if effective_role == "admin":
                    other_active = target._conn.execute(
                        "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND is_active = 1 AND id != ?",
                        (uid,),
                    ).fetchone()
                    if not other_active or int(other_active["cnt"] or 0) == 0:
                        raise ValueError("Sistemdeki son aktif yönetici hesabı devre dışı bırakılamaz.")
                revoke_sessions = True
            updates.append("is_active = ?")
            params.append(1 if next_active else 0)

        if new_password is not None and str(new_password) != "":
            if len(str(new_password)) < 6:
                raise ValueError("Yeni şifre en az 6 karakter olmalıdır.")
            updates.append("password_hash = ?")
            params.append(self.hash_password(str(new_password)))
            revoke_sessions = True

        if not updates:
            cnt = target._conn.execute("SELECT COUNT(*) AS cnt FROM chat_sessions WHERE owner_user_id = ?", (uid,)).fetchone()
            out = self._sanitize_user(existing)
            out["chat_count"] = int(cnt["cnt"] or 0) if cnt else 0
            return out

        now = datetime.now(timezone.utc).isoformat()
        updates.append("updated_at = ?")
        params.append(now)
        params.append(uid)

        with target.atomic(label="admin_update_user"):
            target._conn.execute(
                f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
                tuple(params),
            )
            if revoke_sessions:
                target._conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (uid,))

        fresh = target._conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        cnt = target._conn.execute("SELECT COUNT(*) AS cnt FROM chat_sessions WHERE owner_user_id = ?", (uid,)).fetchone()
        out = self._sanitize_user(fresh or existing)
        out["chat_count"] = int(cnt["cnt"] or 0) if cnt else 0
        return out

    def delete_user(self, user_id: str, *, actor_user_id: Optional[str] = None) -> bool:
        uid = (user_id or "").strip()
        if not uid:
            return False
        cat = self._active_catalog()
        target = cat._prepare_write_target() if hasattr(cat, "_prepare_write_target") else cat
        existing = target._conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        if not existing:
            raise LookupError("Kullanıcı bulunamadı.")
        if actor_user_id and actor_user_id == uid:
            raise ValueError("Kendi hesabınızı silemezsiniz.")
        if str(existing["role"]) == "admin":
            other_admins = target._conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE role = 'admin' AND id != ?",
                (uid,),
            ).fetchone()
            if not other_admins or int(other_admins["cnt"] or 0) == 0:
                raise ValueError("Sistemdeki son yönetici hesabı silinemez.")
        with target.atomic(label="admin_delete_user"):
            target._conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (uid,))
            target._conn.execute("DELETE FROM chat_attachments WHERE owner_user_id = ?", (uid,))
            target._conn.execute("DELETE FROM chat_sessions WHERE owner_user_id = ?", (uid,))
            cur = target._conn.execute("DELETE FROM users WHERE id = ?", (uid,))
            return cur.rowcount > 0
