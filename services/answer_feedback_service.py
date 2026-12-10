"""Moderate chat feedback and publish reviewed cases to the evaluation suite."""

from datetime import datetime, timezone
import json
from pathlib import Path


class FeedbackAlreadyReviewed(ValueError):
    pass


class AnswerFeedbackService:
    def __init__(self, engine):
        self.engine = engine

    def report(self, session_id, message_id, category, note, *, owner_user_id, anon_token_hash, enforce_scope):
        catalog = self.engine.catalog._prepare_write_target()
        with catalog.atomic(label="report_answer_issue"):
            access = catalog.check_chat_session_access(
                session_id, owner_user_id=owner_user_id, anon_token_hash=anon_token_hash, enforce_scope=enforce_scope,
            )
            if access == "forbidden":
                raise PermissionError("Yalnızca kendi sohbetinizdeki yanıtları bildirebilirsiniz.")
            conn = catalog._conn
            answer = conn.execute(
                "SELECT coverage_json FROM chat_messages WHERE id=? AND session_id=? AND role='assistant' AND trim(content)<>''",
                (message_id, session_id),
            ).fetchone()
            if not answer:
                raise LookupError("Bildirilecek yanıt bulunamadı.")
            coverage = json.loads(answer["coverage_json"] or "{}")
            original = coverage.get("original_user_message_id")
            question = conn.execute(
                """SELECT id FROM chat_messages WHERE session_id=? AND role='user' AND id<?
                   AND (? IS NULL OR id=?) ORDER BY id DESC LIMIT 1""",
                (session_id, message_id, original, original),
            ).fetchone()
            if not question:
                raise LookupError("Yanıtın özgün sorusu bulunamadı.")
            inserted = conn.execute(
                """INSERT INTO answer_issue_reports (message_id,user_message_id,category,note,created_at)
                   VALUES (?,?,?,?,?) ON CONFLICT(message_id,category) DO NOTHING""",
                (message_id, question["id"], category, note, datetime.now(timezone.utc).isoformat()),
            ).rowcount
            existing = conn.execute(
                "SELECT id,status FROM answer_issue_reports WHERE message_id=? AND category=?", (message_id, category),
            ).fetchone()
            return {**dict(existing), "created": bool(inserted)}

    def list_reports(self, status, *, before=None, limit=30):
        rows = self.engine.catalog._conn.execute(
            """SELECT r.*, q.content AS question, a.content AS answer, a.citations_json
               FROM answer_issue_reports r JOIN chat_messages q ON q.id=r.user_message_id
               JOIN chat_messages a ON a.id=r.message_id
               WHERE r.status=? AND (? IS NULL OR r.id<?) ORDER BY r.id DESC LIMIT ?""",
            (status, before, before, limit + 1),
        ).fetchall()
        reports = []
        for row in rows[:limit]:
            report = dict(row)
            report["sources"] = [
                {"doc_id": source["doc_id"], "file_name": source.get("file_name") or "Belge"}
                for source in json.loads(report.pop("citations_json") or "[]")
                if isinstance(source, dict) and isinstance(source.get("doc_id"), int)
            ][:12]
            reports.append(report)
        return {"reports": reports, "next_before": reports[-1]["id"] if len(rows) > limit else None}

    def _eligible_document(self, catalog, doc_id):
        doc = catalog.get_document_by_id(doc_id)
        if doc and doc.get("is_indexed") and not doc.get("is_deleted"):
            if self.engine.security_policy.is_path_allowed(Path(doc["file_path"])):
                return doc
        return None

    def search_documents(self, query):
        catalog = self.engine.catalog
        return [{"id": doc["id"], "file_name": doc["file_name"], "folder": Path(doc["file_path"]).parent.name}
                for match in catalog.find_documents_by_query(query, limit=15)
                if (doc := self._eligible_document(catalog, match["doc_id"]))]

    def review(self, report_id, decision, reviewer_id, *, question=None, expected_doc_id=None, expected_answer=None):
        catalog = self.engine.catalog._prepare_write_target()
        with catalog.atomic(label="review_answer_issue"):
            row = catalog._conn.execute(
                """SELECT r.status,r.category,q.content AS question FROM answer_issue_reports r
                   JOIN chat_messages q ON q.id=r.user_message_id WHERE r.id=?""", (report_id,),
            ).fetchone()
            if not row:
                raise LookupError("Bildirim bulunamadı.")
            if row["status"] != "pending":
                raise FeedbackAlreadyReviewed("Bildirim daha önce incelendi.")
            if decision == "approved":
                question = question or row["question"].strip()
                if not question:
                    raise ValueError("Değerlendirme sorusu gerekli.")
                if row["category"] == "wrong_document" and not expected_doc_id:
                    raise ValueError("Doğru arşiv belgesini seçin.")
                if row["category"] != "wrong_document" and not expected_answer:
                    raise ValueError("Beklenen doğru veya tamamlanmış yanıtı yazın.")
                if expected_doc_id and not self._eligible_document(catalog, expected_doc_id):
                    raise ValueError("Değerlendirme için aramada erişilebilir bir arşiv belgesi seçin.")
            else:
                question = expected_doc_id = expected_answer = None
            catalog._conn.execute(
                """UPDATE answer_issue_reports SET status=?,reviewed_at=?,reviewer_user_id=?,
                   evaluation_question=?,expected_doc_id=?,expected_answer=? WHERE id=?""",
                (decision, datetime.now(timezone.utc).isoformat(), reviewer_id, question, expected_doc_id, expected_answer, report_id),
            )
        return {"id": report_id, "status": decision}

    def evaluation_questions(self):
        catalog = self.engine.catalog
        rows = catalog._conn.execute(
            """SELECT id,category,evaluation_question,expected_doc_id,expected_answer
               FROM answer_issue_reports WHERE status='approved' ORDER BY id""",
        ).fetchall()
        questions = []
        for row in rows:
            doc_id = row["expected_doc_id"]
            doc = self._eligible_document(catalog, doc_id) if doc_id else None
            questions.append({"question_id": f"feedback-{row['id']}", "question": row["evaluation_question"],
                              "feedback_category": row["category"], "expected_answer": row["expected_answer"],
                              "expected_file_paths": [doc["file_path"]] if doc else [],
                              "expected_source_unavailable": bool(doc_id and not doc)})
        return questions
