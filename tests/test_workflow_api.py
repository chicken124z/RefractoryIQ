import json
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from inspect import signature
from pathlib import Path
from typing import get_type_hints
from unittest.mock import patch

from fastapi.testclient import TestClient

from src.fde_agent.api import create_app
from src.fde_agent.config import Settings
from src.fde_agent.schemas import (
    CitationItem,
    EmailDraftSendRequest,
    ExtractedInquiry,
    FollowUpRequest,
    GuardrailIssue,
    GuardrailResult,
    InquiryCreateRequest,
    ReplyDraft,
    RetrievedChunk,
)
from src.fde_agent.workflow import (
    WorkbenchService,
    _CustomerIntentAnalysis,
    _EmailDraftReview,
    _GeneratedEmailDraft,
    _clean_outbound_email_body,
    _normalize_citation_labels,
    build_grounded_draft,
    extract_inquiry_deterministic,
)


ROOT = Path(__file__).resolve().parents[1]


class WorkflowApiTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name) / "data"
        self.settings = Settings(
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
        )

    def inquiry_payload(self, subject, body, preset_id, *, simulate_guardrail_fault=False):
        return {
            "customer_name": "Morgan Lee",
            "company": "Example Robotics",
            "email_subject": subject,
            "email_body": body,
            "use_llm": False,
            "simulate_guardrail_fault": simulate_guardrail_fault,
            "preset_id": preset_id,
        }

    def test_health_presets_and_seeded_states(self):
        app = create_app(self.settings)
        with TestClient(app) as client:
            self.assertEqual(client.get("/").status_code, 200)

            response = client.get("/api/health")
            self.assertEqual(response.status_code, 200, response.text)
            health = response.json()
            self.assertEqual(health["doc_count"], 7)
            self.assertGreaterEqual(health["chunk_count"], 20)
            self.assertGreaterEqual(health["inquiry_count"], 3)
            self.assertIs(health["llm_configured"], False)

            response = client.get("/api/presets")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(len(response.json()), 5)

            response = client.get("/api/inquiries")
            self.assertEqual(response.status_code, 200, response.text)
            statuses = {record["status"] for record in response.json()}
            self.assertTrue({"pending_review", "approved", "blocked"} <= statuses, statuses)

    def test_fault_injection_self_repair_and_hitl_approve(self):
        payload = self.inquiry_payload(
            "RFQ for RB-002 and RC-101",
            "Please compare the RB-002 and RC-101 and quote 10 units of each. "
            "Please include key specifications and lead time for delivery to Singapore.",
            "fault_injection_self_repair",
            simulate_guardrail_fault=True,
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            response = client.post("/api/inquiries", json=payload)
            self.assertTrue(response.is_success, response.text)
            record = response.json()
            self.assertEqual(record["status"], "pending_review")
            self.assertEqual(record["retry_count"], 1)
            self.assertIs(record["guardrail"]["passed"], True)
            verification = [
                trace for trace in record["node_traces"] if trace["node"] == "verify_evidence"
            ]
            self.assertTrue(
                any(trace["status"] == "failed" and trace["attempt"] == 1 for trace in verification),
                verification,
            )
            self.assertTrue(
                any(
                    trace["attempt"] >= 2 and trace["status"] in {"passed", "success", "completed", "ok"}
                    for trace in verification
                ),
                verification,
            )

            response = client.post(
                f"/api/inquiries/{record['thread_id']}/review",
                json={
                    "decision": "approve",
                    "unit_price": 520,
                    "currency": "USD",
                    "incoterms": "FOB Qingdao",
                    "stock_status": "In stock",
                    "lead_time": "2 weeks",
                    "valid_days": 30,
                    "reviewer_name": "Morgan Lee",
                    "commercial_notes": "Quote covers the requested quantities.",
                },
            )
            self.assertTrue(response.is_success, response.text)
            reviewed = response.json()
            self.assertEqual(reviewed["status"], "approved")
            self.assertIn("520", reviewed["final_quotation_letter"])
            self.assertIn("FOB Qingdao", reviewed["final_quotation_letter"])

    def test_stream_sse_and_hitl_reject(self):
        payload = self.inquiry_payload(
            "RFQ for RB-001",
            "Please quote 10 units of RB-001 for delivery to Singapore and include lead time.",
            "single_sku_rb001",
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            response = client.post("/api/inquiries/stream", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers["content-type"].split(";", 1)[0], "text/event-stream")

            events = {}
            for frame in response.text.replace("\r\n", "\n").split("\n\n"):
                event = None
                data = []
                for line in frame.splitlines():
                    if line.startswith("event:"):
                        event = line.partition(":")[2].lstrip(" ")
                    elif line.startswith("data:"):
                        data.append(line.partition(":")[2].lstrip(" "))
                if event is not None and data:
                    events.setdefault(event, []).append(json.loads("\n".join(data)))

            for event in ("session_started", "node_event", "interrupt_waiting", "completed"):
                self.assertIn(event, events)
            thread_id = events["session_started"][0]["thread_id"]
            self.assertTrue(thread_id)

            response = client.post(
                f"/api/inquiries/{thread_id}/review",
                json={
                    "decision": "reject",
                    "reviewer_name": "Morgan Lee",
                    "commercial_notes": "Declined after commercial review.",
                },
            )
            self.assertTrue(response.is_success, response.text)
            self.assertEqual(response.json()["status"], "rejected")

    def test_blocked_escalation_and_knowledge_doc(self):
        payload = self.inquiry_payload(
            "RFQ for RB-003",
            "Please quote 10 units of RB-003 and confirm its specifications for our application.",
            "missing_param_rb003",
        )
        service = WorkbenchService(self.settings)
        try:
            run_inquiry = service.run_inquiry
            request_parameter = next(iter(signature(run_inquiry).parameters))
            request_type = get_type_hints(run_inquiry)[request_parameter]
            record = run_inquiry(request_type(**payload), force_unrecoverable_block=True)
            self.assertEqual(record.status, "blocked")
            self.assertFalse(record.guardrail.passed)
            self.assertTrue(record.escalation_reason)
            self.assertIsNotNone(record.draft)
            self.assertEqual(record.draft.draft_mode, "blocked_guidance")
            self.assertIn("核查结论：", record.draft.technical_answer)
            self.assertIn("需进一步核实的信息：", record.draft.technical_answer)
            self.assertIn("RB-003", record.draft.technical_answer)
            self.assertNotIn("2100C", record.draft.technical_answer)
            self.assertTrue(record.draft.citations)
            self.assertFalse(any(cit.chunk_id == "RB-999#c99" for cit in record.draft.citations))
        finally:
            service.close()

        app = create_app(self.settings)
        with TestClient(app) as client:
            response = client.get("/api/knowledge/docs/RB-003")
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["doc_id"], "RB-003")
            self.assertTrue(response.json()["chunks"])
            self.assertEqual(client.get("/api/knowledge/docs/DOES_NOT_EXIST").status_code, 404)

    def test_multi_turn_followup(self):
        payload = self.inquiry_payload(
            "RFQ for RB-001",
            "Please share specifications of RB-001 brick at 1480C.",
            "single_sku_rb001",
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            created = client.post("/api/inquiries", json=payload)
            self.assertTrue(created.is_success, created.text)
            thread_id = created.json()["thread_id"]

            followup = client.post(
                f"/api/inquiries/{thread_id}/followup",
                json={
                    "message": "Also compare thermal shock of RB-002 and export packing for CIF Rotterdam.",
                    "use_llm": False,
                },
            )
            self.assertTrue(followup.is_success, followup.text)
            body = followup.json()
            self.assertEqual(len(body["turns"]), 2)
            self.assertEqual(body["turns"][1]["turn_index"], 2)
            self.assertTrue(body["turns"][1]["guardrail"]["passed"])
            self.assertIn("RB-002", body["turns"][1]["extracted"]["skus"])

            fetched = client.get(f"/api/inquiries/{thread_id}")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(len(fetched.json()["turns"]), 2)

    def test_simulated_email_send(self):
        payload = self.inquiry_payload(
            "Compare RB-001 and RB-002",
            "Please compare RB-001 and RB-002 for our cement rotary kiln transition zone.",
            "multi_sku_compare",
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            created = client.post("/api/inquiries", json=payload)
            self.assertTrue(created.is_success, created.text)
            thread_id = created.json()["thread_id"]

            sent = client.post(
                f"/api/inquiries/{thread_id}/send-email",
                json={
                    "recipient": "Morgan Lee <morgan@example.com>",
                    "subject": "Re: Compare RB-001 and RB-002",
                    "body": "Dear Morgan Lee,\n\nPlease find our technical comparison attached.\n\nBest regards,\nSales Team",
                    "email_type": "technical_reply",
                },
            )
            self.assertTrue(sent.is_success, sent.text)
            sent_data = sent.json()
            self.assertEqual(len(sent_data["sent_emails"]), 1)
            self.assertEqual(sent_data["sent_emails"][0]["delivery_mode"], "simulated")
            self.assertEqual(sent_data["sent_emails"][0]["email_type"], "technical_reply")

            fetched = client.get(f"/api/inquiries/{thread_id}")
            self.assertEqual(fetched.status_code, 200)
            self.assertEqual(len(fetched.json()["sent_emails"]), 1)

            reviewed = client.post(
                f"/api/inquiries/{thread_id}/review",
                json={
                    "decision": "approve",
                    "unit_price": 480,
                    "currency": "USD",
                    "incoterms": "FOB Qingdao",
                    "stock_status": "In Stock",
                    "lead_time": "15-20 days",
                    "valid_days": 15,
                    "reviewer_name": "Morgan Lee",
                    "commercial_notes": "Follow-up quotation after technical approval.",
                },
            )
            self.assertTrue(reviewed.is_success, reviewed.text)
            self.assertEqual(len(reviewed.json()["sent_emails"]), 1)

    def test_live_llm_safety_flag_filtering_and_citation_label_normalization(self):
        chunks = [
            RetrievedChunk(
                chunk_id="RB-001#c1",
                doc_id="doc_rb001",
                sku="RB-001",
                title="RB-001 High-Alumina Brick",
                section="标准技术规格 | Standard Technical Specifications",
                content="最高使用温度 1550°C，标准砖 230×114×65 mm。",
                source_file="01_rb001.md",
                score=0.95,
            ),
            RetrievedChunk(
                chunk_id="GEN#c1",
                doc_id="doc_general",
                sku="GENERAL",
                title="General Trade Terms",
                section="贸易术语 | Trade Terms",
                content="FOB Qingdao 与 CIF 条款复核要点。",
                source_file="07_general.md",
                score=0.88,
            ),
        ]
        verbose_draft = ReplyDraft(
            technical_answer="RB-001 [[cite:1]] 及贸易说明 [[cite:2]]。",
            citations=[
                CitationItem(
                    chunk_id="RB-001#c1",
                    sku="RB-001",
                    quote="最高使用温度 1550°C，标准砖 230×114×65 mm。",
                    reason="RB-001 该栏对应指标为 1550°C，高于客户 1480°C 工况温度",
                ),
                CitationItem(
                    chunk_id="GEN#c1",
                    sku="GENERAL",
                    quote="FOB Qingdao 与 CIF 条款复核要点。",
                    reason="贸易术语",
                ),
            ],
        )
        normalized = _normalize_citation_labels(verbose_draft, chunks)
        self.assertEqual(normalized.citations[0].reason, "规格参数")
        self.assertEqual(normalized.citations[1].reason, "贸易术语")

        chunk_id_draft = ReplyDraft(
            technical_answer=(
                "贸易条款 [[cite:GEN#c1]]，又重复贸易条款 [[cite:GEN#c1]]；"
                "规格 [[cite:RB-001#c1]]。"
            ),
            citations=[
                CitationItem(
                    chunk_id="RB-001#c1",
                    sku="RB-001",
                    quote="最高使用温度 1550°C，标准砖 230×114×65 mm。",
                    reason="规格参数",
                ),
                CitationItem(
                    chunk_id="RB-001#c1",
                    sku="RB-001",
                    quote="标准砖 230×114×65 mm。",
                    reason="砖型尺寸",
                ),
                CitationItem(
                    chunk_id="GEN#c1",
                    sku="GENERAL",
                    quote="FOB Qingdao 与 CIF 条款复核要点。",
                    reason="贸易术语",
                ),
            ],
        )
        resolved = _normalize_citation_labels(chunk_id_draft, chunks)
        self.assertEqual(len(resolved.citations), 2)
        self.assertEqual(resolved.technical_answer, "贸易条款 [[cite:2]]，又重复贸易条款；规格 [[cite:1]]。")

        llm_settings = Settings(
            openai_api_key="test-key",
            openai_base_url="https://api.deepseek.com",
            openai_model="deepseek-chat",
            root_dir=ROOT,
            knowledge_dir=ROOT / "knowledge",
            data_dir=self.settings.data_dir,
            chroma_dir=self.settings.chroma_dir,
            checkpoint_db_path=self.settings.checkpoint_db_path,
            workbench_db_path=self.settings.workbench_db_path,
            eval_report_path=self.settings.eval_report_path,
            static_dir=ROOT / "static",
        )
        service = WorkbenchService(llm_settings)
        self.addCleanup(service.close)

        class FakeStructured:
            def __init__(self, schema):
                self.schema = schema

            def invoke(self, _prompt):
                if self.schema is ExtractedInquiry:
                    return ExtractedInquiry(
                        skus=["RB-001"],
                        operating_temp_c=1480,
                        safety_flags=["high_temperature"],
                    )
                return ExtractedInquiry(
                    skus=["IF-201"],
                    safety_flags=["high_temperature", "MOLTEN_CONTACT_PROHIBITED"],
                )

        class FakeLLM:
            def with_structured_output(self, schema):
                return FakeStructured(schema)

        with patch.object(service, "_llm", return_value=FakeLLM()):
            rb001_extracted = service._extract({
                "request": {
                    "email_subject": "RFQ for RB-001 at 1480C",
                    "email_body": "Please quote 40 tons of RB-001 for a 1480C reheating furnace.",
                    "use_llm": True,
                }
            })["extracted"]
            self.assertEqual(rb001_extracted["safety_flags"], [])

            if201_extracted = service._extract({
                "request": {
                    "email_subject": "Can IF-201 contact molten steel?",
                    "email_body": "Can IF-201 go in direct contact with molten steel?",
                    "use_llm": True,
                }
            })["extracted"]
            self.assertEqual(if201_extracted["safety_flags"], ["MOLTEN_CONTACT_PROHIBITED"])

    def test_quotation_email_wysiwyg_and_sender_fields(self):
        payload = self.inquiry_payload(
            "RFQ for 40 tons of RB-001 SK-36 brick",
            "Please quote 40 metric tons of RB-001 SK-36 brick for our reheating furnace.",
            "single_sku_rb001",
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            created = client.post("/api/inquiries", json=payload)
            self.assertTrue(created.is_success, created.text)
            thread_id = created.json()["thread_id"]

            tech_sent = client.post(
                f"/api/inquiries/{thread_id}/send-email",
                json={
                    "sender": "RefractoryIQ Export Sales <sales@refractoryiq.com>",
                    "recipient": "Morgan Lee <morgan@example.com>",
                    "subject": "Re: RFQ for 40 tons of RB-001 SK-36 brick",
                    "body": "Dear Morgan Lee,\n\nPlease find our technical notes below.\n\nBest regards,\nRefractoryIQ Export Technical Team",
                    "email_type": "technical_reply",
                },
            )
            self.assertTrue(tech_sent.is_success, tech_sent.text)
            self.assertEqual(
                tech_sent.json()["sent_emails"][0]["sender"],
                "RefractoryIQ Export Sales <sales@refractoryiq.com>",
            )

            reviewed = client.post(
                f"/api/inquiries/{thread_id}/review",
                json={
                    "decision": "approve",
                    "unit_price": 465,
                    "currency": "USD",
                    "lead_time": "15-20 days",
                    "valid_days": 20,
                    "sender": "RefractoryIQ Export Sales <sales@refractoryiq.com>",
                    "recipient": "Morgan Lee <morgan@example.com>",
                    "email_subject": "Re: Quotation for RB-001 SK-36 brick",
                    "email_body": "Dear Morgan Lee,\n\nUnit Price: 465 USD / MT\nEstimated Lead Time: 15-20 days\n\nBest regards,\nRefractoryIQ Export Sales Team",
                },
            )
            self.assertTrue(reviewed.is_success, reviewed.text)
            letter = reviewed.json()["final_quotation_letter"]
            self.assertIn("From: RefractoryIQ Export Sales <sales@refractoryiq.com>", letter)
            self.assertIn("To: Morgan Lee <morgan@example.com>", letter)
            self.assertIn("Subject: Re: Quotation for RB-001 SK-36 brick", letter)
            self.assertIn("Unit Price: 465 USD / MT", letter)

    def test_quantity_ignores_brick_grade_and_followup_drops_acknowledged_if201(self):
        direct = extract_inquiry_deterministic(
            "",
            "Product: RB-001 SK-36 brick\nQuantity: 40 metric tons",
        )
        self.assertEqual(direct.quantity_text, "40 metric tons")

        payload = self.inquiry_payload(
            "Can IF-201 go in direct contact with molten steel and slag?",
            "Can we use IF-201 ceramic fiber blanket in direct contact with molten steel at 1500C?",
            "safety_redline_if201",
        )
        app = create_app(self.settings)
        with TestClient(app) as client:
            created = client.post("/api/inquiries", json=payload)
            self.assertTrue(created.is_success, created.text)
            thread_id = created.json()["thread_id"]

            followup = client.post(
                f"/api/inquiries/{thread_id}/followup",
                json={
                    "message": (
                        "We note that IF-201 is strictly prohibited from direct contact with molten steel and slag.\n"
                        "- Product: RB-001 SK-36 brick (for molten-contact working lining)\n"
                        "- Quantity: 40 metric tons\n"
                        "- Required confirmation: Maximum service temperature, standard dimensions, and export packing\n"
                        "- Pricing: Please quote CIF Rotterdam and FOB Qingdao\n"
                        "- Lead time: Please include your lead time\n"
                        "Please also advise whether RB-002 or RC-101 would be more suitable for our 1480C reheating furnace."
                    ),
                    "use_llm": False,
                    "sender": "customer",
                },
            )
            self.assertTrue(followup.is_success, followup.text)
            turn2 = followup.json()["turns"][1]
            self.assertEqual(turn2["extracted"]["skus"], ["RB-001", "RB-002", "RC-101"])
            self.assertEqual(turn2["extracted"]["safety_flags"], [])
            self.assertEqual(turn2["extracted"]["quantity_text"], "40 metric tons")
            self.assertIn("ISPM-15", turn2["draft"]["technical_answer"])
            self.assertIn("15–20", turn2["draft"]["technical_answer"])
            self.assertTrue(turn2["guardrail"]["passed"])

    def test_outbound_email_draft_endpoint_and_sop_modes(self):
        cleaned_sig = _clean_outbound_email_body(
            "Dear Nadia,\n\nSee specs.\n\nBest regards,\n[Your Name]\n[Your Title]\n[Company]",
            "technical_reply",
        )
        self.assertEqual(
            cleaned_sig,
            "Dear Nadia,\n\nSee specs.\n\nBest regards,\nRefractoryIQ Export Technical Team",
        )

        app = create_app(self.settings)
        with TestClient(app) as client:
            # 1. Molten-contact follow-up inquiry
            molten_res = client.post(
                "/api/inquiries",
                json=self.inquiry_payload(
                    "Can IF-201 go in direct contact with molten steel?",
                    "Can we use IF-201 in direct contact with molten steel at 1500C?",
                    "safety_redline_if201",
                ),
            )
            self.assertTrue(molten_res.is_success, molten_res.text)
            molten_id = molten_res.json()["thread_id"]

            fu = client.post(
                f"/api/inquiries/{molten_id}/followup",
                json={
                    "message": (
                        "We note IF-201 is strictly prohibited. "
                        "Please quote 40 metric tons of RB-001 (for molten-contact working lining) "
                        "CIF Rotterdam and compare RB-002 vs RC-101 for our 1480C reheating furnace."
                    ),
                    "use_llm": False,
                    "sender": "customer",
                },
            )
            self.assertTrue(fu.is_success, fu.text)

            # Scheme 2: technical reply has requires_engineering_review=True and no unit price
            tech_draft = client.post(
                f"/api/inquiries/{molten_id}/draft-email",
                json={"email_type": "technical_reply", "use_llm": False},
            )
            self.assertTrue(tech_draft.is_success, tech_draft.text)
            tech_data = tech_draft.json()
            self.assertTrue(tech_data["requires_engineering_review"])
            self.assertNotIn("Unit Price:", tech_data["body"])

            # Scheme 1: indicative quotation caches & patches pricing without LLM
            q_draft_1 = client.post(
                f"/api/inquiries/{molten_id}/draft-email",
                json={
                    "email_type": "quotation",
                    "unit_price": 420,
                    "currency": "USD",
                    "lead_time": "15-20 days",
                    "valid_days": 15,
                    "use_llm": False,
                },
            )
            self.assertTrue(q_draft_1.is_success, q_draft_1.text)
            q_data_1 = q_draft_1.json()
            self.assertTrue(q_data_1["requires_engineering_review"])
            self.assertIn("Indicative", q_data_1["subject"] + q_data_1["body"])
            self.assertIn("Unit Price: 420 USD / MT", q_data_1["body"])

            q_draft_2 = client.post(
                f"/api/inquiries/{molten_id}/draft-email",
                json={
                    "email_type": "quotation",
                    "unit_price": 485,
                    "currency": "EUR",
                    "lead_time": "20-25 days",
                    "valid_days": 30,
                    "use_llm": False,
                    "force_regenerate": False,
                },
            )
            self.assertTrue(q_draft_2.is_success, q_draft_2.text)
            q_body_2 = q_draft_2.json()["body"]
            self.assertIn("Unit Price: 485 EUR / MT", q_body_2)
            self.assertIn("Estimated Lead Time: 20-25 days", q_body_2)
            self.assertIn("Quotation Validity: 30 days from issue date", q_body_2)

            # 2. Normal non-molten inquiry
            normal_res = client.post(
                "/api/inquiries",
                json=self.inquiry_payload(
                    "RFQ for 40 tons of RB-001 SK-36 brick",
                    "Please quote 40 metric tons of RB-001 for our 1480C reheating furnace CIF Rotterdam.",
                    "single_sku_rb001",
                ),
            )
            self.assertTrue(normal_res.is_success, normal_res.text)
            normal_id = normal_res.json()["thread_id"]
            normal_draft = client.post(
                f"/api/inquiries/{normal_id}/draft-email",
                json={"email_type": "quotation", "unit_price": 420, "use_llm": False},
            )
            self.assertTrue(normal_draft.is_success, normal_draft.text)
            self.assertFalse(normal_draft.json()["requires_engineering_review"])

            unpriced_draft = client.post(
                f"/api/inquiries/{normal_id}/draft-email",
                json={"email_type": "quotation", "use_llm": False},
            )
            self.assertTrue(unpriced_draft.is_success, unpriced_draft.text)
            self.assertIn("Unit Price: [INSERT UNIT PRICE, e.g. USD/MT]", unpriced_draft.json()["body"])
            self.assertIn("Estimated Lead Time: [INSERT LEAD TIME, e.g. 15-20 days]", unpriced_draft.json()["body"])
            self.assertIn("Quotation Validity: [INSERT VALIDITY, e.g. 15 days] from issue date", unpriced_draft.json()["body"])
            self.assertNotIn("420 USD / MT", unpriced_draft.json()["body"])

    def test_add_followup_releases_lock_during_llm_and_sets_llm_timeouts(self):
        service = WorkbenchService(replace(self.settings, openai_api_key="sk-test-dummy"))
        try:
            default_llm = service._llm()
            extract_llm = service._llm(timeout=30.0)
            self.assertEqual(default_llm.request_timeout, 90.0)
            self.assertEqual(default_llm.max_retries, 0)
            self.assertEqual(extract_llm.request_timeout, 30.0)
            self.assertEqual(extract_llm.max_retries, 0)

            created = service.run_inquiry(InquiryCreateRequest(**self.inquiry_payload(
                "RFQ for RB-001",
                "Please share specifications of RB-001 brick at 1480C.",
                "single_sku_rb001",
            )))
            entered = threading.Event()
            release = threading.Event()
            call_timeouts = []
            errors = []

            class _SlowStructuredLlm:
                def invoke(self, _prompt):
                    entered.set()
                    release.wait(timeout=5.0)
                    raise TimeoutError("simulated timeout")

            class _FakeLlm:
                def with_structured_output(self, _schema):
                    return _SlowStructuredLlm()

            def fake_llm(timeout=45.0):
                call_timeouts.append(timeout)
                return _FakeLlm()

            def run_followup():
                try:
                    service.add_followup(
                        created.thread_id,
                        FollowUpRequest(
                            message="Please compare RB-002 thermal shock.",
                            use_llm=True,
                        ),
                    )
                except Exception as exc:  # pragma: no cover - surfaced via assertion below
                    errors.append(exc)

            with patch.object(service, "_llm", side_effect=fake_llm):
                worker = threading.Thread(target=run_followup, daemon=True)
                worker.start()
                self.assertTrue(entered.wait(timeout=5.0), "add_followup did not invoke _llm")

                # While add_followup is blocked in LLM calls, reads and other writes must not block on _lock
                self.assertEqual(len(service.list_inquiries()), 1)
                self.assertIsNotNone(service.get_inquiry(created.thread_id))
                sent = service.send_simulated_email(
                    created.thread_id,
                    EmailDraftSendRequest(
                        recipient="Buyer <buyer@example.com>",
                        subject="Re: RFQ for RB-001",
                        body="Initial technical summary.",
                        email_type="technical_reply",
                    ),
                )
                self.assertEqual(len(sent.sent_emails), 1)

                release.set()
                worker.join(timeout=10.0)
                self.assertFalse(worker.is_alive())
                self.assertEqual(errors, [])

            final_record = service.get_inquiry(created.thread_id)
            self.assertEqual(len(final_record.turns), 2)
            self.assertEqual(len(final_record.sent_emails), 1)
            self.assertEqual(call_timeouts, [30.0, 90.0])
        finally:
            service.close()

    def test_async_console_inquiry_and_followup_return_immediately(self):
        app = create_app(replace(self.settings, openai_api_key="sk-test-dummy"))
        with TestClient(app) as client:
            service = app.state.service
            payload = {
                **self.inquiry_payload(
                    "RFQ for RB-001",
                    "Please quote 40 tons of RB-001 for our 1480C reheating furnace.",
                    "single_sku_rb001",
                ),
                "use_llm": False,
                "async_process": True,
            }
            created_res = client.post("/api/inquiries", json=payload)
            self.assertEqual(created_res.status_code, 200, created_res.text)
            created = created_res.json()
            self.assertEqual(created["status"], "running")
            thread_id = created["thread_id"]

            # Wait for background workflow to reach pending_review
            deadline = time.time() + 10.0
            fetched = created
            while time.time() < deadline:
                fetched = client.get(f"/api/inquiries/{thread_id}").json()
                if fetched["status"] == "pending_review":
                    break
                time.sleep(0.1)
            self.assertEqual(fetched["status"], "pending_review")

            reviewed = client.post(
                f"/api/inquiries/{thread_id}/review",
                json={
                    "decision": "approve",
                    "unit_price": 420,
                    "currency": "USD",
                    "lead_time": "15-20 days",
                    "valid_days": 15,
                },
            )
            self.assertEqual(reviewed.status_code, 200, reviewed.text)
            self.assertTrue(reviewed.json()["quotation_sent_at"])

            entered = threading.Event()
            release = threading.Event()

            class _SlowStructuredLlm:
                def invoke(self, _prompt):
                    entered.set()
                    release.wait(timeout=5.0)
                    raise TimeoutError("simulated timeout")

            class _FakeLlm:
                def with_structured_output(self, _schema):
                    return _SlowStructuredLlm()

            with patch.object(service, "_llm", return_value=_FakeLlm()):
                t0 = time.time()
                followup_res = client.post(
                    f"/api/inquiries/{thread_id}/followup",
                    json={
                        "message": "Please also compare RB-002 thermal shock.",
                        "use_llm": True,
                        "sender": "customer",
                        "async_process": True,
                    },
                )
                elapsed = time.time() - t0
                self.assertEqual(followup_res.status_code, 200, followup_res.text)
                self.assertLess(elapsed, 2.0)
                followup_data = followup_res.json()
                self.assertEqual(len(followup_data["turns"]), 2)
                self.assertIsNone(followup_data["turns"][1]["draft"])

                self.assertTrue(entered.wait(timeout=5.0), "Background followup did not enter LLM")
                release.set()

                deadline = time.time() + 10.0
                latest = followup_data
                while time.time() < deadline:
                    latest = client.get(f"/api/inquiries/{thread_id}").json()
                    if latest["turns"][1]["draft"] is not None:
                        break
                    time.sleep(0.1)
                self.assertIsNotNone(latest["turns"][1]["draft"])
                self.assertTrue(latest["turns"][1]["guardrail"]["passed"])

    def test_missing_data_risk_on_non_rb003_does_not_leak_rb003_note(self):
        extracted = ExtractedInquiry(
            skus=["RB-002"],
            operating_temp_c=1500,
            application_scene="kiln",
            missing_data_risk=True,
            customer_intent="Request a quotation",
        )
        chunks = [
            RetrievedChunk(
                chunk_id="RB-002#c01",
                doc_id="RB-002",
                sku="RB-002",
                title="RB-002 SK-38 Spalling-Resistant High-Alumina Brick",
                section="标准技术规格 | Standard Technical Specifications",
                source_file="RB-002.md",
                content="最高使用温度 1600°C，Al₂O₃ ≥ 78%，热震稳定性 1100°C 水冷 ≥ 25 次循环。",
                score=0.95,
            ),
        ]
        draft = build_grounded_draft(extracted, chunks)
        self.assertTrue(draft.missing_info_notes)
        self.assertNotIn("RB-003", " ".join(draft.missing_info_notes))

    def test_generated_email_draft_has_unverified_checklist_and_reply_guardrail_retry(self):
        self.assertEqual(
            list(_GeneratedEmailDraft.model_fields.keys()),
            ["unverified_customer_requests", "subject", "body"],
        )
        extracted = ExtractedInquiry(skus=["RB-002"], customer_intent="Request a quotation")
        chunks = [
            RetrievedChunk(
                chunk_id="RB-002#c01",
                doc_id="RB-002",
                sku="RB-002",
                title="RB-002 SK-38 Spalling-Resistant High-Alumina Brick",
                section="标准技术规格 | Standard Technical Specifications",
                source_file="RB-002.md",
                content="最高使用温度 1600°C，Al₂O₃ ≥ 78%，热震稳定性 1100°C 水冷 ≥ 25 次循环。",
                score=0.95,
            ),
        ]
        baseline = build_grounded_draft(extracted, chunks)
        bad_draft = ReplyDraft(
            technical_answer="RB-002 最高使用温度 1600°C [[cite:RB-999#c99]]。",
            citations=[
                CitationItem(
                    chunk_id="RB-999#c99",
                    sku="RB-002",
                    quote="最高使用温度 1600°C，Al₂O₃ ≥ 78%",
                    reason="bad",
                ),
            ],
        )
        good_draft = ReplyDraft(
            technical_answer="RB-002 最高使用温度 1600°C，Al₂O₃ ≥ 78% [[cite:RB-002#c01]]。",
            citations=[
                CitationItem(
                    chunk_id="RB-002#c01",
                    sku="RB-002",
                    quote="最高使用温度 1600°C，Al₂O₃ ≥ 78%",
                    reason="good",
                ),
            ],
        )
        prompts = []
        service = WorkbenchService(replace(self.settings, openai_api_key="sk-test-dummy"))
        try:
            class _FakeStructured:
                def invoke(self, prompt):
                    prompts.append(prompt)
                    return bad_draft if len(prompts) == 1 else good_draft

            class _FakeLlm:
                def with_structured_output(self, _schema):
                    return _FakeStructured()

            with patch.object(service, "_llm", return_value=_FakeLlm()):
                result = service._invoke_verified_reply_draft(
                    "Initial prompt", baseline, chunks, extracted, "test",
                )
            self.assertEqual(len(prompts), 2)
            self.assertIn("failed evidence verification", prompts[1])
            self.assertIn("RB-002 最高使用温度 1600°C", result.technical_answer)
        finally:
            service.close()

    def test_unified_auto_email_draft_and_send_eligibility(self):
        app = create_app(self.settings)
        with TestClient(app) as client:
            rfq_res = client.post(
                "/api/inquiries",
                json=self.inquiry_payload(
                    "RFQ for 30 tons of RB-002 SK-38 brick",
                    "Please quote 30 metric tons of RB-002 SK-38 brick FOB Qingdao, and confirm packing and lead time.",
                    "single_sku_rb001",
                ),
            )
            self.assertTrue(rfq_res.is_success, rfq_res.text)
            rfq_id = rfq_res.json()["thread_id"]

            d_rfq = client.post(
                f"/api/inquiries/{rfq_id}/draft-email",
                json={"use_llm": False},
            )
            self.assertTrue(d_rfq.is_success, d_rfq.text)
            self.assertEqual(d_rfq.json()["email_type"], "auto")
            self.assertIn("Commercial Offer:", d_rfq.json()["body"])
            self.assertIn("Unit Price: [INSERT UNIT PRICE, e.g. USD/MT]", d_rfq.json()["body"])
            self.assertIn("Estimated Lead Time: [INSERT LEAD TIME, e.g. 15-20 days]", d_rfq.json()["body"])
            self.assertNotIn("420 USD / MT", d_rfq.json()["body"])

            fu = client.post(
                f"/api/inquiries/{rfq_id}/followup",
                json={
                    "message": "Please confirm GB/T 2988 compliance and whether COA, packing list, and SGS inspection are available.",
                    "use_llm": False,
                    "sender": "customer",
                },
            )
            self.assertTrue(fu.is_success, fu.text)
            d_tech_fu = client.post(
                f"/api/inquiries/{rfq_id}/draft-email",
                json={"use_llm": False},
            )
            self.assertTrue(d_tech_fu.is_success, d_tech_fu.text)
            self.assertNotIn("Commercial Offer:", d_tech_fu.json()["body"])
            self.assertNotIn("Unit Price:", d_tech_fu.json()["body"])

            sent_ok = client.post(
                f"/api/inquiries/{rfq_id}/send-email",
                json={
                    "sender": "RefractoryIQ Export Sales <sales@refractoryiq.com>",
                    "recipient": "Buyer <buyer@example.com>",
                    "subject": d_tech_fu.json()["subject"],
                    "body": d_tech_fu.json()["body"],
                },
            )
            self.assertTrue(sent_ok.is_success, sent_ok.text)
            self.assertEqual(sent_ok.json()["sent_emails"][-1]["email_type"], "auto")

            service = WorkbenchService(self.settings)
            try:
                blocked_record = service.run_inquiry(
                    InquiryCreateRequest(**self.inquiry_payload(
                        "Unverified claim",
                        "Please verify RB-001",
                        "fault",
                    )),
                    force_unrecoverable_block=True,
                )
                blocked_id = blocked_record.thread_id
                self.assertEqual(blocked_record.status, "blocked")
            finally:
                service.close()

            blocked_send = client.post(
                f"/api/inquiries/{blocked_id}/send-email",
                json={
                    "recipient": "Buyer <buyer@example.com>",
                    "subject": "Re: Inquiry",
                    "body": "Hello",
                },
            )
            self.assertEqual(blocked_send.status_code, 400)

    def test_three_stage_email_draft_context_isolation_and_review_loop(self):
        mock_settings = replace(self.settings, openai_api_key="mock-live-llm-key")
        captured: list[tuple[str, str]] = []
        intent_calls = 0
        draft_calls = 0
        review_calls = 0

        class _FakeChain:
            def __init__(self, schema):
                self.schema = schema

            def invoke(self, prompt: str):
                nonlocal intent_calls, draft_calls, review_calls
                captured.append((self.schema.__name__, prompt))
                if self.schema is _CustomerIntentAnalysis:
                    intent_calls += 1
                    return _CustomerIntentAnalysis(
                        primary_intent=f"INTENT_MARKER_{intent_calls}_RB003_TECHNICAL",
                        requests_pricing_or_quotation=False,
                        customer_questions=["Confirm RB-003 SiO2 content and max temp"],
                        target_skus_to_quote=[],
                        comparison_only_skus=["RB-003"],
                        requested_trade_terms=[],
                    )
                if self.schema is _GeneratedEmailDraft:
                    draft_calls += 1
                    return _GeneratedEmailDraft(
                        unverified_customer_requests=["RB-003 SiO2 content"],
                        subject=f"Re: RB-003 Technical Inquiry (Attempt {draft_calls})",
                        body=(
                            f"Dear Buyer,\n\nDRAFT_ATTEMPT_{draft_calls}_MARKER: "
                            "Regarding RB-003, our quality team will confirm exact SiO2 content.\n\n"
                            "Best regards,\nRefractoryIQ Export Technical Team"
                        ),
                    )
                if self.schema is _EmailDraftReview:
                    review_calls += 1
                    if review_calls == 1:
                        return _EmailDraftReview(
                            approved=False,
                            issues=["UNIQUE_REVIEW_1_FEEDBACK: include max service temp 1350C."],
                            revision_instructions="Add RB-003 max service temperature 1350C from KB.",
                        )
                    return _EmailDraftReview(approved=True, issues=[], revision_instructions="")
                raise AssertionError(f"Unexpected schema: {self.schema}")

        app = create_app(mock_settings)
        with patch.object(WorkbenchService, "_structured_llm", lambda _self, schema, timeout=90.0: _FakeChain(schema)):
            with TestClient(app) as client:
                created = client.post(
                    "/api/inquiries",
                    json=self.inquiry_payload(
                        "RB-003 thermal insulation inquiry",
                        "TURN1_CUSTOMER_TEXT: We need 1350C insulation info for RB-003.",
                        "single_sku_rb001",
                    ),
                )
                self.assertTrue(created.is_success, created.text)
                thread_id = created.json()["thread_id"]
                record_detail = client.get(f"/api/inquiries/{thread_id}").json()
                chunk_marker = record_detail["retrieved_chunks"][0]["chunk_id"]
                internal_analysis = record_detail["draft"]["technical_answer"]

                sent = client.post(
                    f"/api/inquiries/{thread_id}/send-email",
                    json={
                        "recipient": "Buyer <buyer@example.com>",
                        "subject": "Re: RB-003 thermal insulation inquiry",
                        "body": "SALES_EMAIL_1_TEXT: Thank you for your interest in RB-003.",
                    },
                )
                self.assertTrue(sent.is_success, sent.text)

                sales_note = client.post(
                    f"/api/inquiries/{thread_id}/followup",
                    json={
                        "message": "INTERNAL_SALES_NOTE_SECRET: remind team about pallet size",
                        "use_llm": False,
                        "sender": "sales",
                    },
                )
                self.assertTrue(sales_note.is_success, sales_note.text)

                customer_fu = client.post(
                    f"/api/inquiries/{thread_id}/followup",
                    json={
                        "message": "TURN2_CUSTOMER_TEXT: Please confirm RB-003 SiO2 content and max temp.",
                        "use_llm": False,
                        "sender": "customer",
                    },
                )
                self.assertTrue(customer_fu.is_success, customer_fu.text)

                res1 = client.post(
                    f"/api/inquiries/{thread_id}/draft-email",
                    json={"email_type": "auto", "use_llm": True},
                )
                self.assertTrue(res1.is_success, res1.text)
                body1 = res1.json()
                self.assertEqual(body1["generated_by"], "llm")
                self.assertEqual(body1["review_attempts"], 2)
                self.assertTrue(body1["review_passed"])
                self.assertEqual(body1["intent_summary"], "INTENT_MARKER_1_RB003_TECHNICAL")
                self.assertIn("DRAFT_ATTEMPT_2_MARKER", body1["body"])

                # Force a second run to verify Intent AI does not inherit the first Intent judgment
                res2 = client.post(
                    f"/api/inquiries/{thread_id}/draft-email",
                    json={"email_type": "auto", "use_llm": True, "force_regenerate": True},
                )
                self.assertTrue(res2.is_success, res2.text)

        intent_prompts = [p for name, p in captured if name == "_CustomerIntentAnalysis"]
        draft_prompts = [p for name, p in captured if name == "_GeneratedEmailDraft"]
        review_prompts = [p for name, p in captured if name == "_EmailDraftReview"]

        self.assertEqual(len(intent_prompts), 2)
        self.assertEqual(len(draft_prompts), 3)
        self.assertEqual(len(review_prompts), 3)

        # Stage 1 isolation: ONLY bilateral emails (customer + sent_emails), NO KB chunks, NO internal analysis/sales notes, NO prior intent
        for ip in intent_prompts:
            self.assertIn("TURN1_CUSTOMER_TEXT", ip)
            self.assertIn("SALES_EMAIL_1_TEXT", ip)
            self.assertIn("TURN2_CUSTOMER_TEXT", ip)
            self.assertNotIn(chunk_marker, ip)
            self.assertNotIn("INTERNAL_SALES_NOTE_SECRET", ip)
            if internal_analysis:
                self.assertNotIn(internal_analysis[:40], ip)
        self.assertNotIn("INTENT_MARKER_1_RB003_TECHNICAL", intent_prompts[1])

        # Stage 2 Draft attempt 1 & attempt 2 checks
        self.assertIn("INTENT_MARKER_1_RB003_TECHNICAL", draft_prompts[0])
        self.assertIn(chunk_marker, draft_prompts[0])
        self.assertIn("INTERNAL_SALES_NOTE_SECRET", draft_prompts[0])
        self.assertIn("UNIQUE_REVIEW_1_FEEDBACK", draft_prompts[1])
        self.assertIn("DRAFT_ATTEMPT_1_MARKER", draft_prompts[1])

        # Stage 3 Reviewer attempt 2 isolation: has Intent + bilateral emails + KB chunks + Draft 2,
        # and STRICTLY NO prior review feedback or prior rejected draft body
        self.assertIn("INTENT_MARKER_1_RB003_TECHNICAL", review_prompts[1])
        self.assertIn("TURN2_CUSTOMER_TEXT", review_prompts[1])
        self.assertIn("SALES_EMAIL_1_TEXT", review_prompts[1])
        self.assertIn(chunk_marker, review_prompts[1])
        self.assertIn("DRAFT_ATTEMPT_2_MARKER", review_prompts[1])
        self.assertNotIn("UNIQUE_REVIEW_1_FEEDBACK", review_prompts[1])
        self.assertNotIn("DRAFT_ATTEMPT_1_MARKER", review_prompts[1])

    def test_three_stage_email_draft_blocks_display_when_all_reviews_reject(self):
        mock_settings = replace(self.settings, openai_api_key="mock-live-llm-key")
        review_count = 0

        class _RejectAllChain:
            def __init__(self, schema):
                self.schema = schema

            def invoke(self, prompt: str):
                nonlocal review_count
                if self.schema is _CustomerIntentAnalysis:
                    return _CustomerIntentAnalysis(
                        primary_intent="Customer requests RB-001 quotation",
                        requests_pricing_or_quotation=True,
                        customer_questions=["Quote 20 tons RB-001 FOB Qingdao"],
                        target_skus_to_quote=["RB-001"],
                    )
                if self.schema is _GeneratedEmailDraft:
                    return _GeneratedEmailDraft(
                        unverified_customer_requests=[],
                        subject="Re: RB-001 RFQ",
                        body="REJECTED_DRAFT_BODY_MUST_NOT_LEAK\n\nBest regards,\nRefractoryIQ Export Sales Team",
                    )
                if self.schema is _EmailDraftReview:
                    review_count += 1
                    return _EmailDraftReview(
                        approved=False,
                        issues=[f"Defect #{review_count}: missing FOB Qingdao trade term."],
                        revision_instructions="Add Trade Term: FOB Qingdao.",
                    )
                raise AssertionError(f"Unexpected schema: {self.schema}")

        app = create_app(mock_settings)
        with patch.object(WorkbenchService, "_structured_llm", lambda _self, schema, timeout=90.0: _RejectAllChain(schema)):
            with TestClient(app) as client:
                created = client.post(
                    "/api/inquiries",
                    json=self.inquiry_payload(
                        "RFQ RB-001",
                        "Please quote 20 tons of RB-001 FOB Qingdao.",
                        "single_sku_rb001",
                    ),
                )
                self.assertTrue(created.is_success, created.text)
                thread_id = created.json()["thread_id"]

                res = client.post(
                    f"/api/inquiries/{thread_id}/draft-email",
                    json={"email_type": "auto", "use_llm": True},
                )
                self.assertEqual(res.status_code, 422, res.text)
                detail = res.json()["detail"]
                self.assertIn("AI 审核连续 3 次未通过", detail)
                self.assertIn("Defect #3", detail)
                self.assertNotIn("REJECTED_DRAFT_BODY_MUST_NOT_LEAK", res.text)
                self.assertEqual(review_count, 3)

    def test_unpriced_quotation_prompts_enforce_final_send_perspective_and_insert_slots(self):
        mock_settings = replace(self.settings, openai_api_key="mock-live-llm-key")
        captured: list[tuple[str, str]] = []

        class _QuotationPromptChain:
            def __init__(self, schema):
                self.schema = schema

            def invoke(self, prompt: str):
                captured.append((self.schema.__name__, prompt))
                if self.schema is _CustomerIntentAnalysis:
                    return _CustomerIntentAnalysis(
                        primary_intent="Quote 30 tons of RB-002 SK-38 brick FOB Qingdao",
                        requests_pricing_or_quotation=True,
                        customer_questions=["Quote 30 tons RB-002 FOB Qingdao", "Confirm packing and lead time"],
                        target_skus_to_quote=["RB-002"],
                    )
                if self.schema is _GeneratedEmailDraft:
                    return _GeneratedEmailDraft(
                        unverified_customer_requests=[],
                        subject="Quotation: RB-002 SK-38 Brick (30 MT, FOB Qingdao)",
                        body=(
                            "Dear Buyer,\n\nCommercial Offer:\n- Product: RB-002 SK-38\n"
                            "- Unit Price: [INSERT UNIT PRICE, e.g. USD/MT]\n"
                            "- Estimated Lead Time: [INSERT LEAD TIME, e.g. 15-20 days]\n"
                            "- Quotation Validity: [INSERT VALIDITY, e.g. 15 days] from issue date\n\n"
                            "Best regards,\nRefractoryIQ Export Sales Team"
                        ),
                    )
                if self.schema is _EmailDraftReview:
                    return _EmailDraftReview(approved=True, issues=[], revision_instructions="")
                raise AssertionError(f"Unexpected schema: {self.schema}")

        app = create_app(mock_settings)
        with patch.object(WorkbenchService, "_structured_llm", lambda _self, schema, timeout=90.0: _QuotationPromptChain(schema)):
            with TestClient(app) as client:
                created = client.post(
                    "/api/inquiries",
                    json=self.inquiry_payload(
                        "RFQ RB-002",
                        "Please quote 30 tons of RB-002 SK-38 FOB Qingdao, and confirm packing and lead time.",
                        "single_sku_rb001",
                    ),
                )
                self.assertTrue(created.is_success, created.text)
                thread_id = created.json()["thread_id"]
                res = client.post(
                    f"/api/inquiries/{thread_id}/draft-email",
                    json={"email_type": "auto", "use_llm": True},
                )
                self.assertTrue(res.is_success, res.text)
                self.assertIn("[INSERT UNIT PRICE, e.g. USD/MT]", res.json()["body"])

        draft_prompt = next(p for name, p in captured if name == "_GeneratedEmailDraft")
        review_prompt = next(p for name, p in captured if name == "_EmailDraftReview")
        for prompt in (draft_prompt, review_prompt):
            self.assertIn("[INSERT UNIT PRICE, e.g. USD/MT]", prompt)
            self.assertIn("[INSERT LEAD TIME, e.g. 15-20 days]", prompt)
            self.assertIn("[INSERT VALIDITY, e.g. 15 days] from issue date", prompt)
            self.assertIn("in our formal quotation", prompt)
            self.assertIn("internal sign-off", prompt)
        self.assertIn("NEVER reject the draft because those `[INSERT ...]` slots appear", review_prompt)

    def test_blocked_inquiry_auto_unlocks_on_guardrail_passing_followup(self):
        payload = self.inquiry_payload(
            "RFQ for RB-003",
            "Please quote 10 units of RB-003 and confirm its specifications for our application.",
            "missing_param_rb003",
        )
        service = WorkbenchService(self.settings)
        try:
            blocked_record = service.run_inquiry(
                InquiryCreateRequest(**payload),
                force_unrecoverable_block=True,
            )
            thread_id = blocked_record.thread_id
            self.assertEqual(blocked_record.status, "blocked")
            self.assertFalse(blocked_record.guardrail.passed)
            self.assertTrue(blocked_record.escalation_reason)
            self.assertEqual(blocked_record.draft.draft_mode, "blocked_guidance")
        finally:
            service.close()

        app = create_app(self.settings)
        with TestClient(app) as client:
            blocked_send = client.post(
                f"/api/inquiries/{thread_id}/send-email",
                json={
                    "recipient": "Morgan Lee <morgan@example.com>",
                    "subject": "Re: RFQ for RB-003",
                    "body": "Hello",
                },
            )
            self.assertEqual(blocked_send.status_code, 400)

            followup = client.post(
                f"/api/inquiries/{thread_id}/followup",
                json={
                    "message": "已人工核实：客户工况为非熔融接触保温层，按 RB-003 规格表继续报价。",
                    "use_llm": False,
                    "sender": "sales",
                    "async_process": False,
                },
            )
            self.assertTrue(followup.is_success, followup.text)
            body = followup.json()
            self.assertEqual(body["status"], "pending_review")
            self.assertEqual(body["escalation_reason"], "")
            self.assertTrue(body["guardrail"]["passed"])
            self.assertEqual(len(body["turns"]), 2)
            self.assertEqual(body["turns"][0]["draft"]["draft_mode"], "blocked_guidance")
            self.assertTrue(body["turns"][1]["guardrail"]["passed"])
            self.assertNotEqual(body["turns"][1]["draft"]["draft_mode"], "blocked_guidance")
            self.assertTrue(body["node_traces"][-1]["details"]["unblocked"])

            persisted = client.get(f"/api/inquiries/{thread_id}")
            self.assertEqual(persisted.status_code, 200)
            self.assertEqual(persisted.json()["status"], "pending_review")

            draft_res = client.post(
                f"/api/inquiries/{thread_id}/draft-email",
                json={"email_type": "auto", "use_llm": False},
            )
            self.assertEqual(draft_res.status_code, 200, draft_res.text)

            sent_res = client.post(
                f"/api/inquiries/{thread_id}/send-email",
                json={
                    "recipient": "Morgan Lee <morgan@example.com>",
                    "subject": draft_res.json()["subject"],
                    "body": draft_res.json()["body"],
                },
            )
            self.assertEqual(sent_res.status_code, 200, sent_res.text)
            self.assertEqual(len(sent_res.json()["sent_emails"]), 1)

    def test_blocked_inquiry_auto_unlocks_on_async_followup(self):
        payload = self.inquiry_payload(
            "RFQ for RB-003 async unblock",
            "Please quote 10 units of RB-003 and confirm its specifications.",
            "missing_param_rb003",
        )
        service = WorkbenchService(self.settings)
        try:
            blocked_record = service.run_inquiry(
                InquiryCreateRequest(**payload),
                force_unrecoverable_block=True,
            )
            thread_id = blocked_record.thread_id
            self.assertEqual(blocked_record.status, "blocked")
        finally:
            service.close()

        app = create_app(self.settings)
        with TestClient(app) as client:
            queued = client.post(
                f"/api/inquiries/{thread_id}/followup",
                json={
                    "message": "已核实非熔融接触工况，请继续按 RB-003 生成建议。",
                    "use_llm": False,
                    "sender": "sales",
                    "async_process": True,
                },
            )
            self.assertTrue(queued.is_success, queued.text)

            final_data = None
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                fetched = client.get(f"/api/inquiries/{thread_id}")
                self.assertEqual(fetched.status_code, 200)
                candidate = fetched.json()
                if len(candidate.get("turns") or []) >= 2 and candidate["turns"][1].get("draft"):
                    final_data = candidate
                    break
                time.sleep(0.05)

            self.assertIsNotNone(final_data, "Timed out waiting for async follow-up to complete")
            self.assertEqual(final_data["status"], "pending_review")
            self.assertEqual(final_data["escalation_reason"], "")
            self.assertTrue(final_data["guardrail"]["passed"])

    def test_blocked_inquiry_stays_blocked_when_followup_fails_guardrail(self):
        payload = self.inquiry_payload(
            "RFQ for RB-003 remain blocked",
            "Please quote 10 units of RB-003 and confirm its specifications.",
            "missing_param_rb003",
        )
        service = WorkbenchService(self.settings)
        try:
            blocked_record = service.run_inquiry(
                InquiryCreateRequest(**payload),
                force_unrecoverable_block=True,
            )
            thread_id = blocked_record.thread_id
            self.assertEqual(blocked_record.status, "blocked")
        finally:
            service.close()

        failed_guardrail = GuardrailResult(
            passed=False,
            issues=[GuardrailIssue(code="HALLUCINATED_VALUE", message="Unverified claim")],
        )
        app = create_app(self.settings)
        with patch("src.fde_agent.workflow.verify_reply_draft", return_value=failed_guardrail):
            with TestClient(app) as client:
                followup = client.post(
                    f"/api/inquiries/{thread_id}/followup",
                    json={
                        "message": "补充一条仍包含未核实参数的信息",
                        "use_llm": False,
                        "sender": "sales",
                        "async_process": False,
                    },
                )
                self.assertTrue(followup.is_success, followup.text)
                body = followup.json()
                self.assertEqual(body["status"], "blocked")
                self.assertFalse(body["guardrail"]["passed"])
                self.assertEqual(body["draft"]["draft_mode"], "blocked_guidance")
                self.assertEqual(body["turns"][-1]["draft"]["draft_mode"], "blocked_guidance")
                self.assertTrue(body["escalation_reason"])
                self.assertEqual(body["node_traces"][-1]["status"], "blocked")
                self.assertFalse(body["node_traces"][-1]["details"]["unblocked"])

                still_blocked_send = client.post(
                    f"/api/inquiries/{thread_id}/send-email",
                    json={
                        "recipient": "Morgan Lee <morgan@example.com>",
                        "subject": "Re: RFQ for RB-003",
                        "body": "Hello",
                    },
                )
                self.assertEqual(still_blocked_send.status_code, 400)

    def test_sidebar_folders_crud_and_inquiry_assignment(self):
        app = create_app(self.settings)
        with TestClient(app) as client:
            initial = client.get("/api/folders")
            self.assertEqual(initial.status_code, 200)
            self.assertEqual(initial.json(), [])

            empty_name = client.post("/api/folders", json={"name": "   "})
            self.assertEqual(empty_name.status_code, 400)

            created = client.post("/api/folders", json={"name": "重点客户"})
            self.assertEqual(created.status_code, 200, created.text)
            folder = created.json()
            folder_id = folder["folder_id"]
            self.assertEqual(folder["name"], "重点客户")

            duplicate = client.post("/api/folders", json={"name": "重点客户"})
            self.assertEqual(duplicate.status_code, 400)

            renamed = client.patch(f"/api/folders/{folder_id}", json={"name": "VIP 报价"})
            self.assertEqual(renamed.status_code, 200, renamed.text)
            self.assertEqual(renamed.json()["name"], "VIP 报价")

            inq = client.post(
                "/api/inquiries",
                json=self.inquiry_payload(
                    "RFQ for RB-001",
                    "Please quote 20 tons of RB-001 FOB Qingdao.",
                    "single_sku_rb001",
                ),
            )
            self.assertTrue(inq.is_success, inq.text)
            thread_id = inq.json()["thread_id"]
            original_updated_at = inq.json()["updated_at"]

            missing_folder_assign = client.patch(
                f"/api/inquiries/{thread_id}/folder",
                json={"folder_id": "fld_does_not_exist"},
            )
            self.assertEqual(missing_folder_assign.status_code, 404)

            assigned = client.patch(
                f"/api/inquiries/{thread_id}/folder",
                json={"folder_id": folder_id},
            )
            self.assertEqual(assigned.status_code, 200, assigned.text)
            self.assertEqual(assigned.json()["folder_id"], folder_id)
            self.assertEqual(assigned.json()["updated_at"], original_updated_at)

            followup = client.post(
                f"/api/inquiries/{thread_id}/followup",
                json={"message": "Confirm pallet packing", "use_llm": False, "sender": "sales"},
            )
            self.assertTrue(followup.is_success, followup.text)
            self.assertEqual(followup.json()["folder_id"], folder_id)

            unassigned = client.patch(
                f"/api/inquiries/{thread_id}/folder",
                json={"folder_id": None},
            )
            self.assertEqual(unassigned.status_code, 200, unassigned.text)
            self.assertIsNone(unassigned.json()["folder_id"])

            reassigned = client.patch(
                f"/api/inquiries/{thread_id}/folder",
                json={"folder_id": folder_id},
            )
            self.assertEqual(reassigned.status_code, 200, reassigned.text)

            deleted = client.delete(f"/api/folders/{folder_id}")
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertEqual(client.get("/api/folders").json(), [])

            after_delete = client.get(f"/api/inquiries/{thread_id}")
            self.assertEqual(after_delete.status_code, 200, after_delete.text)
            self.assertIsNone(after_delete.json()["folder_id"])
