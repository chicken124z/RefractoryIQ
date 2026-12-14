import unittest

from src.fde_agent.guardrails import verify_reply_draft
from src.fde_agent.schemas import CitationItem, ReplyDraft, RetrievedChunk


class GuardrailTests(unittest.TestCase):
    def setUp(self):
        self.brick = RetrievedChunk(
            chunk_id="RB-001#c01", doc_id="RB-001", sku="RB-001", title="Brick",
            section="Specifications", source_file="RB-001.md",
            content="Maximum service temperature is 1550°C.",
        )
        self.castable = RetrievedChunk(
            chunk_id="RC-101#c01", doc_id="RC-101", sku="RC-101", title="Castable",
            section="Installation", source_file="RC-101.md",
            content="Follow the published dry-out curve.",
        )
        self.chunks = [self.brick, self.castable]
        self.brick_citation = CitationItem(
            chunk_id=self.brick.chunk_id, sku=self.brick.sku, quote=self.brick.content,
        )
        self.draft = ReplyDraft(
            technical_answer="See the published specifications.", citations=[self.brick_citation],
        )

    def assert_issues(self, draft, codes, *, expected_skus=None, safety_flags=None):
        result = verify_reply_draft(
            draft, self.chunks, expected_skus or [self.brick.sku], safety_flags=safety_flags,
        )
        self.assertEqual(result.passed, not codes)
        self.assertEqual([issue.code for issue in result.issues], codes)
        self.assertEqual(result.checked_citations, len(draft.citations))
        return result

    def test_valid_single_sku_with_normalized_whitespace(self):
        citation = self.brick_citation.model_copy(update={"quote": "Maximum\n service   temperature is 1550°C."})
        draft = self.draft.model_copy(update={"citations": [citation]})
        self.assertEqual(self.assert_issues(draft, []).covered_skus, [self.brick.sku])

    def test_valid_multi_sku(self):
        citation = CitationItem(chunk_id=self.castable.chunk_id, sku=self.castable.sku, quote=self.castable.content)
        draft = self.draft.model_copy(update={"citations": [self.brick_citation, citation]})
        skus = [self.brick.sku, self.castable.sku]
        self.assertEqual(self.assert_issues(draft, [], expected_skus=skus).covered_skus, skus)

    def test_empty_answer(self):
        self.assert_issues(self.draft.model_copy(update={"technical_answer": "  "}), ["EMPTY_ANSWER"])

    def test_no_citations(self):
        self.assert_issues(self.draft.model_copy(update={"citations": []}), ["NO_CITATIONS", "MISSING_SKU_COVERAGE"])

    def test_invalid_chunk_id(self):
        invalid = self.brick_citation.model_copy(update={"chunk_id": "missing"})
        draft = self.draft.model_copy(update={"citations": [self.brick_citation, invalid]})
        self.assert_issues(draft, ["INVALID_CHUNK_ID"])

    def test_cross_sku_contamination(self):
        wrong_sku = self.brick_citation.model_copy(update={"sku": self.castable.sku})
        draft = self.draft.model_copy(update={"citations": [wrong_sku]})
        self.assert_issues(draft, ["CROSS_SKU_CONTAMINATION"])

    def test_general_chunk_must_mention_cited_sku(self):
        general = self.brick.model_copy(update={"chunk_id": "catalog#c01", "doc_id": "catalog", "sku": "GENERAL"})
        self.chunks.append(general)
        wrong_sku = self.brick_citation.model_copy(update={"chunk_id": general.chunk_id})
        draft = self.draft.model_copy(update={"citations": [self.brick_citation, wrong_sku]})
        self.assert_issues(draft, ["CROSS_SKU_CONTAMINATION"])

    def test_quote_too_short(self):
        short = self.brick_citation.model_copy(update={"quote": "is"})
        draft = self.draft.model_copy(update={"citations": [self.brick_citation, short]})
        self.assert_issues(draft, ["QUOTE_TOO_SHORT"])

    def test_quote_not_found(self):
        fabricated = self.brick_citation.model_copy(update={"quote": "Maximum service temperature is 1700°C."})
        draft = self.draft.model_copy(update={"citations": [self.brick_citation, fabricated]})
        self.assert_issues(draft, ["QUOTE_NOT_FOUND"])

    def test_missing_sku_coverage(self):
        result = self.assert_issues(
            self.draft, ["MISSING_SKU_COVERAGE"], expected_skus=[self.brick.sku, self.castable.sku],
        )
        self.assertEqual(result.issues[0].sku, self.castable.sku)

    def test_safety_redline_required(self):
        flags = ["molten_contact_risk"]
        blank = self.draft.model_copy(update={"safety_warnings": ["  "]})
        self.assert_issues(blank, ["MISSING_SAFETY_REDLINE"], safety_flags=flags)
        warned = self.draft.model_copy(update={"safety_warnings": ["Avoid direct molten steel contact."]})
        self.assert_issues(warned, [], safety_flags=flags)

    def test_invalid_inline_citation_marker(self):
        unresolved = self.draft.model_copy(update={"technical_answer": "See [[cite:RB-999#c99]] and [[cite:9]]."})
        self.assert_issues(unresolved, ["INVALID_INLINE_CITATION", "INVALID_INLINE_CITATION"])
