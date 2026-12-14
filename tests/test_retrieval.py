import tempfile
import unittest
from pathlib import Path

from src.fde_agent.config import Settings
from src.fde_agent.knowledge_base import KnowledgeBaseService


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp_dir = cls.enterClassContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        settings = Settings(openai_api_key="", openai_base_url="", openai_model="")
        cls.kb = KnowledgeBaseService(settings.knowledge_dir, Path(temp_dir), settings.embedding_model)
        cls.stats = cls.kb.rebuild_index()

    def test_document_count(self):
        self.assertEqual(self.stats["doc_count"], 7)
        self.assertEqual(len(self.kb.list_documents()), 7)

    def test_chunking_is_deterministic(self):
        first = self.kb.get_all_chunks()
        second = self.kb.get_all_chunks()
        self.assertGreaterEqual(self.stats["chunk_count"], 20)
        self.assertEqual(len(first), self.stats["chunk_count"])
        self.assertEqual(list(first.items()), list(second.items()))

    def test_rb003_has_no_numeric_oxide_percentages(self):
        document = self.kb.get_document("RB-003")
        self.assertIsNotNone(document)
        content = document.content.translate(str.maketrans("₂₃％", "23%")).casefold()
        oxide = r"\b(?:sio2|al2o3)\b"
        percentage = r"\d+(?:[.,]\d+)?\s*%"
        self.assertNotRegex(content, rf"{oxide}[^\n]*{percentage}|{percentage}[^\n]*{oxide}")
        self.assertIn("furnace-lot laboratory coa", content)

    def test_if201_retrieves_molten_contact_redline(self):
        chunks = self.kb.retrieve(
            "IF-201 mandatory safety redline: direct contact with molten steel or corrosive liquid slag is strictly prohibited",
            target_skus=["IF-201"],
        )
        self.assertTrue(any(
            chunk.doc_id == "IF-201" and chunk.sku == "IF-201"
            and "molten steel, or corrosive liquid slag is strictly prohibited" in chunk.content
            for chunk in chunks
        ))

    def test_multi_sku_retrieval(self):
        skus = ["RB-001", "RB-002", "RC-101"]
        chunks = self.kb.retrieve("Compare RB-001, RB-002, and RC-101 for a rotary kiln", target_skus=skus)
        self.assertTrue({(sku, sku) for sku in skus} <= {(chunk.doc_id, chunk.sku) for chunk in chunks})

    def test_multi_sku_packing_recall_includes_rc101_storage(self):
        skus = ["RB-001", "RB-002", "RC-101"]
        query = (
            "RB-001 RB-002 RC-101 1480C reheating furnace maximum service temperature, "
            "standard dimensions, export packing, CIF Rotterdam, FOB Qingdao, lead time"
        )
        chunks = self.kb.retrieve(query, target_skus=skus, top_k=max(8, len(skus) * 4 + 2))
        rc101_chunks = [chunk for chunk in chunks if chunk.sku == "RC-101"]
        self.assertTrue(
            any("1000 kg" in chunk.content and "25 kg" in chunk.content for chunk in rc101_chunks),
            [chunk.chunk_id for chunk in rc101_chunks],
        )

    def test_get_document_returns_full_source_and_chunks(self):
        document = self.kb.get_document("RB-001")
        self.assertIsNotNone(document)
        self.assertEqual(document.doc_id, "RB-001")
        with (self.kb.knowledge_dir / "RB-001.md").open(encoding="utf-8", newline="") as source:
            self.assertEqual(document.content, source.read())
        self.assertGreater(document.chunk_count, 0)
        self.assertEqual(document.chunk_count, len(document.chunks))
        for chunk in document.chunks:
            self.assertEqual(chunk.doc_id, document.doc_id)
            self.assertIn(chunk.content, document.content)
        self.assertIsNone(self.kb.get_document("unknown-document"))

    def test_single_sku_docs_query_recalls_multiple_compliance_chunks_and_excludes_unrelated_skus(self):
        chunks = self.kb.retrieve(
            "RB-002 30 MT FOB Qingdao CIF Hamburg ISPM-15 pallets packing list "
            "commercial invoice certificate of origin inspection certificate test certificate for production batch",
            target_skus=["RB-002"],
            top_k=8,
        )
        chunk_ids = {chunk.chunk_id for chunk in chunks}
        self.assertIn("trade_compliance_sop#c02", chunk_ids)
        self.assertIn("trade_compliance_sop#c04", chunk_ids)
        self.assertIn("trade_compliance_sop#c05", chunk_ids)
        unrelated_skus = {chunk.sku for chunk in chunks} - {"RB-002", "GENERAL"}
        self.assertEqual(unrelated_skus, set(), f"Unexpected SKUs in chunks: {unrelated_skus}")
