import json
import sqlite3
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.fde_agent.api import create_app
from src.fde_agent.config import Settings
from src.fde_agent.knowledge_base import KnowledgeBaseService
from src.fde_agent.workflow import WorkbenchService

ROOT = Path(__file__).resolve().parents[1]


class DemoSecurityTests(unittest.TestCase):
    def _build_settings(self, temp_dir: Path, **overrides) -> Settings:
        data_dir = temp_dir / "data"
        defaults = dict(
            openai_api_key="",
            openai_base_url="https://api.deepseek.com",
            openai_model="deepseek-chat",
            root_dir=ROOT,
            knowledge_dir=ROOT / "knowledge",
            data_dir=data_dir,
            chroma_dir=data_dir / "chroma",
            checkpoint_db_path=data_dir / "checkpoints.sqlite",
            workbench_db_path=data_dir / "workbench.sqlite",
            eval_report_path=data_dir / "latest_eval_report.json",
            static_dir=ROOT / "static",
            demo_auth_enabled=True,
            demo_access_code="849206",
            demo_auth_secret="test-demo-secret-key-32bytes-min",
            demo_session_ttl_hours=24,
            demo_cookie_secure=False,
            demo_login_max_attempts=5,
            demo_login_lockout_minutes=15,
            demo_rate_limit_enabled=True,
            demo_rate_limit_per_minute=10,
            demo_rate_limit_per_day=30,
            demo_max_input_chars=500,
            demo_session_retention_hours=24,
            demo_cleanup_interval_minutes=60,
        )
        defaults.update(overrides)
        return Settings(**defaults)

    def test_unauthenticated_requests_and_sse_return_401(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(Path(tmp))
            with TestClient(create_app(settings), base_url="https://testserver") as client:
                self.assertEqual(client.get("/health").status_code, 200)
                self.assertEqual(client.get("/").status_code, 200)
                self.assertEqual(client.get("/console").status_code, 200)

                me = client.get("/api/auth/me")
                self.assertEqual(me.status_code, 200)
                self.assertEqual(me.json(), {"authenticated": False, "auth_enabled": True})

                protected_gets = [
                    "/api/health",
                    "/api/presets",
                    "/api/inquiries",
                    "/api/folders",
                    "/api/knowledge/docs",
                    "/api/evals/latest",
                ]
                for path in protected_gets:
                    self.assertEqual(client.get(path).status_code, 401, f"Expected 401 for {path}")

                stream_res = client.post(
                    "/api/inquiries/stream",
                    json={
                        "customer_name": "Guest",
                        "company": "Test Co",
                        "email_subject": "RFQ RB-001",
                        "email_body": "Need 20 tons RB-001",
                        "use_llm": False,
                    },
                )
                self.assertEqual(stream_res.status_code, 401)

                create_res = client.post(
                    "/api/inquiries",
                    json={
                        "customer_name": "Guest",
                        "company": "Test Co",
                        "email_subject": "RFQ RB-001",
                        "email_body": "Need 20 tons RB-001",
                        "use_llm": False,
                    },
                )
                self.assertEqual(create_res.status_code, 401)
                self.assertEqual(
                    client.post("/api/inquiries/fake-id/followup", json={"message": "hi"}).status_code,
                    401,
                )
                self.assertEqual(
                    client.post("/api/inquiries/fake-id/review", json={"decision": "approve"}).status_code,
                    401,
                )

    def test_passcode_login_cookie_e2e_sse_followup_review_and_logout(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(Path(tmp), demo_cookie_secure=True)
            with TestClient(create_app(settings), base_url="https://testserver") as client:
                login_res = client.post("/api/auth/login", json={"code": "849206"})
                self.assertEqual(login_res.status_code, 200, login_res.text)
                self.assertEqual(login_res.json(), {"authenticated": True, "auth_enabled": True})

                set_cookie = login_res.headers.get("set-cookie", "").lower()
                self.assertIn("httponly", set_cookie)
                self.assertIn("samesite=lax", set_cookie)
                self.assertIn("secure", set_cookie)

                me = client.get("/api/auth/me")
                self.assertEqual(me.json(), {"authenticated": True, "auth_enabled": True})
                self.assertEqual(client.get("/api/inquiries").status_code, 200)

                stream_res = client.post(
                    "/api/inquiries/stream",
                    json={
                        "customer_name": "Elise",
                        "company": "North Delta",
                        "email_subject": "RFQ for RB-001",
                        "email_body": "Please quote 25 tons of RB-001 FOB Qingdao at 1480C.",
                        "use_llm": False,
                    },
                )
                self.assertEqual(stream_res.status_code, 200, stream_res.text)
                events = {}
                for frame in stream_res.text.replace("\r\n", "\n").split("\n\n"):
                    event = None
                    data = []
                    for line in frame.splitlines():
                        if line.startswith("event:"):
                            event = line.partition(":")[2].lstrip(" ")
                        elif line.startswith("data:"):
                            data.append(line.partition(":")[2].lstrip(" "))
                    if event and data:
                        events.setdefault(event, []).append(json.loads("\n".join(data)))
                for expected_ev in ("session_started", "node_event", "interrupt_waiting", "completed"):
                    self.assertIn(expected_ev, events)
                thread_id = events["session_started"][0]["thread_id"]

                followup = client.post(
                    f"/api/inquiries/{thread_id}/followup",
                    json={"message": "Also confirm ISPM-15 export pallet packing.", "use_llm": False},
                )
                self.assertEqual(followup.status_code, 200, followup.text)
                self.assertEqual(len(followup.json()["turns"]), 2)

                review = client.post(
                    f"/api/inquiries/{thread_id}/review",
                    json={
                        "decision": "approve",
                        "unit_price": 460,
                        "currency": "USD",
                        "incoterms": "FOB Qingdao",
                        "lead_time": "15-20 days",
                        "valid_days": 15,
                    },
                )
                self.assertEqual(review.status_code, 200, review.text)
                self.assertEqual(review.json()["status"], "approved")

                logout_res = client.post("/api/auth/logout")
                self.assertEqual(logout_res.status_code, 200)
                self.assertEqual(logout_res.json(), {"authenticated": False, "auth_enabled": True})
                self.assertEqual(client.get("/api/inquiries").status_code, 401)

    def test_bruteforce_lockout_by_forwarded_ip(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(Path(tmp), demo_login_max_attempts=5, demo_login_lockout_minutes=15)
            with TestClient(create_app(settings), base_url="https://testserver") as client:
                attacker_headers = {"X-Forwarded-For": "203.0.113.10, 10.0.0.1"}
                for attempt in range(1, 5):
                    bad = client.post("/api/auth/login", json={"code": "000000"}, headers=attacker_headers)
                    self.assertEqual(bad.status_code, 401, bad.text)
                    self.assertIn(str(5 - attempt), bad.json()["detail"])

                fifth = client.post("/api/auth/login", json={"code": "000000"}, headers=attacker_headers)
                self.assertEqual(fifth.status_code, 429, fifth.text)
                self.assertIn("已锁定", fifth.json()["detail"])

                even_correct = client.post("/api/auth/login", json={"code": "849206"}, headers=attacker_headers)
                self.assertEqual(even_correct.status_code, 429, even_correct.text)
                self.assertIn("已锁定", even_correct.json()["detail"])

                other_ip = client.post(
                    "/api/auth/login",
                    json={"code": "849206"},
                    headers={"X-Forwarded-For": "198.51.100.77"},
                )
                self.assertEqual(other_ip.status_code, 200, other_ip.text)

    def test_rate_limit_and_input_length_limit(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(
                Path(tmp),
                demo_rate_limit_per_minute=2,
                demo_rate_limit_per_day=3,
                demo_max_input_chars=20,
            )
            with TestClient(create_app(settings), base_url="https://testserver") as client:
                self.assertEqual(client.post("/api/auth/login", json={"code": "849206"}).status_code, 200)

                headers = {"X-Forwarded-For": "192.0.2.55"}
                too_long = client.post(
                    "/api/inquiries",
                    headers={"X-Forwarded-For": "192.0.2.11"},
                    json={
                        "customer_name": "Guest",
                        "company": "Co",
                        "email_subject": "RFQ RB-001",
                        "email_body": "x" * 25,
                        "use_llm": False,
                    },
                )
                self.assertEqual(too_long.status_code, 400)
                self.assertIn("最多支持 20 字", too_long.json()["detail"])

                ok_payload = {
                    "customer_name": "Guest",
                    "company": "Co",
                    "email_subject": "RFQ RB-001",
                    "email_body": "Quote RB-001",
                    "use_llm": False,
                }
                self.assertEqual(client.post("/api/inquiries", headers=headers, json=ok_payload).status_code, 200)
                self.assertEqual(client.post("/api/inquiries", headers=headers, json=ok_payload).status_code, 200)

                minute_blocked = client.post("/api/inquiries", headers=headers, json=ok_payload)
                self.assertEqual(minute_blocked.status_code, 429)
                self.assertIn("单分钟上限", minute_blocked.json()["detail"])

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(
                Path(tmp),
                demo_rate_limit_per_minute=10,
                demo_rate_limit_per_day=2,
                demo_max_input_chars=500,
            )
            with TestClient(create_app(settings), base_url="https://testserver") as client:
                self.assertEqual(client.post("/api/auth/login", json={"code": "849206"}).status_code, 200)
                ok_payload = {
                    "customer_name": "Guest",
                    "company": "Co",
                    "email_subject": "RFQ RB-001",
                    "email_body": "Quote RB-001",
                    "use_llm": False,
                }
                headers = {"X-Forwarded-For": "192.0.2.88"}
                self.assertEqual(client.post("/api/inquiries", headers=headers, json=ok_payload).status_code, 200)
                self.assertEqual(client.post("/api/inquiries", headers=headers, json=ok_payload).status_code, 200)
                day_blocked = client.post("/api/inquiries", headers=headers, json=ok_payload)
                self.assertEqual(day_blocked.status_code, 429)
                self.assertIn("单日调用已达上限", day_blocked.json()["detail"])

    def test_sqlite_expired_session_cleanup(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            settings = self._build_settings(Path(tmp), demo_session_retention_hours=24)
            service = WorkbenchService(settings)
            try:
                from src.fde_agent.schemas import InquiryCreateRequest

                old_rec = service.run_inquiry(
                    InquiryCreateRequest(
                        customer_name="Old Guest",
                        company="Old Co",
                        email_subject="Old RB-001",
                        email_body="Need 20 tons RB-001",
                        use_llm=False,
                    )
                )
                fresh_rec = service.run_inquiry(
                    InquiryCreateRequest(
                        customer_name="Fresh Guest",
                        company="Fresh Co",
                        email_subject="Fresh RB-002",
                        email_body="Need 20 tons RB-002",
                        use_llm=False,
                    )
                )
                expired_iso = (datetime.now(UTC) - timedelta(hours=30)).isoformat()
                expired_record = old_rec.model_copy(update={"updated_at": expired_iso, "created_at": expired_iso})
                with service._db:
                    service._db.execute(
                        "UPDATE inquiries SET updated_at = ?, created_at = ?, record_json = ? WHERE thread_id = ?",
                        (expired_iso, expired_iso, expired_record.model_dump_json(), old_rec.thread_id),
                    )

                stats = service.cleanup_expired_sessions(24)
                self.assertEqual(stats["deleted_inquiries"], 1)
                self.assertGreater(stats["deleted_checkpoints"], 0)
                self.assertGreater(stats["deleted_writes"], 0)

                self.assertIsNone(service.get_inquiry(old_rec.thread_id))
                self.assertIsNotNone(service.get_inquiry(fresh_rec.thread_id))

                cp_con = sqlite3.connect(str(settings.checkpoint_db_path))
                try:
                    old_cp = cp_con.execute(
                        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (old_rec.thread_id,)
                    ).fetchone()[0]
                    fresh_cp = cp_con.execute(
                        "SELECT COUNT(*) FROM checkpoints WHERE thread_id = ?", (fresh_rec.thread_id,)
                    ).fetchone()[0]
                    self.assertEqual(old_cp, 0)
                    self.assertGreater(fresh_cp, 0)
                finally:
                    cp_con.close()
            finally:
                service.close()

    def test_openai_embedding_provider_avoids_local_huggingface(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            kb = KnowledgeBaseService(
                ROOT / "knowledge",
                Path(tmp) / "chroma",
                embedding_model="text-embedding-3-small",
                embedding_provider="openai",
                embedding_api_key="sk-test-key",
                embedding_base_url="https://api.example.com/v1",
            )
            with patch("langchain_openai.OpenAIEmbeddings") as mock_cls:
                emb = kb._get_embeddings()
                mock_cls.assert_called_once_with(
                    model="text-embedding-3-small",
                    api_key="sk-test-key",
                    check_embedding_ctx_length=False,
                    base_url="https://api.example.com/v1",
                )
                self.assertEqual(emb, mock_cls.return_value)
