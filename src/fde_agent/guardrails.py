import re

from .config import KNOWN_SKUS
from .schemas import GuardrailIssue, GuardrailResult, ReplyDraft, RetrievedChunk

__all__ = ["normalize_whitespace", "verify_reply_draft"]


def normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def verify_reply_draft(
    draft: ReplyDraft,
    retrieved_chunks: list[RetrievedChunk],
    expected_skus: list[str],
    safety_flags: list[str] | None = None,
) -> GuardrailResult:
    issues: list[GuardrailIssue] = []
    covered_skus_set: set[str] = set()

    if not draft.technical_answer.strip():
        issues.append(
            GuardrailIssue(code="EMPTY_ANSWER", message="The technical answer is blank.")
        )
    if not draft.citations:
        issues.append(
            GuardrailIssue(code="NO_CITATIONS", message="The draft has no citations.")
        )

    expected_skus = [sku.strip().upper() for sku in expected_skus]
    chunk_by_id = {chunk.chunk_id: chunk for chunk in retrieved_chunks}
    retrieved_skus = {chunk.sku for chunk in retrieved_chunks}
    general_contents = [
        chunk.content.upper() for chunk in retrieved_chunks if chunk.sku == "GENERAL"
    ]
    available_expected_skus = {
        sku
        for sku in expected_skus
        if sku in KNOWN_SKUS
        and (sku in retrieved_skus or any(sku in text for text in general_contents))
    }

    for idx, cit in enumerate(draft.citations):
        if cit.chunk_id not in chunk_by_id:
            issues.append(
                GuardrailIssue(
                    code="INVALID_CHUNK_ID",
                    message=f"Cited chunk {cit.chunk_id!r} was not retrieved.",
                    citation_index=idx,
                    sku=cit.sku or None,
                )
            )
            continue

        chunk = chunk_by_id[cit.chunk_id]
        cit_sku = (cit.sku or "").strip().upper()
        if cit_sku in KNOWN_SKUS:
            if chunk.sku in KNOWN_SKUS and chunk.sku != cit_sku:
                issues.append(
                    GuardrailIssue(
                        code="CROSS_SKU_CONTAMINATION",
                        message=f"Citation for {cit_sku} references a chunk for {chunk.sku}.",
                        citation_index=idx,
                        sku=cit_sku,
                    )
                )
            elif chunk.sku == "GENERAL" and cit_sku not in chunk.content.upper():
                issues.append(
                    GuardrailIssue(
                        code="CROSS_SKU_CONTAMINATION",
                        message=f"The cited GENERAL chunk does not mention {cit_sku}.",
                        citation_index=idx,
                        sku=cit_sku,
                    )
                )

        norm_quote = normalize_whitespace(cit.quote)
        norm_content = normalize_whitespace(chunk.content)
        if len(norm_quote) < 6:
            issues.append(
                GuardrailIssue(
                    code="QUOTE_TOO_SHORT",
                    message="The normalized quote is shorter than six characters.",
                    citation_index=idx,
                    sku=cit_sku or None,
                )
            )
            continue
        if norm_quote not in norm_content:
            issues.append(
                GuardrailIssue(
                    code="QUOTE_NOT_FOUND",
                    message="The normalized quote does not appear in the cited chunk.",
                    citation_index=idx,
                    sku=cit_sku or None,
                )
            )
            continue

        if cit_sku in KNOWN_SKUS:
            covered_skus_set.add(cit_sku)
            if chunk.sku == "GENERAL":
                upper_quote = norm_quote.upper()
                covered_skus_set.update(
                    sku for sku in expected_skus if sku and sku in upper_quote
                )
        if chunk.sku in KNOWN_SKUS:
            covered_skus_set.add(chunk.sku)

    for sku in expected_skus:
        if sku in available_expected_skus and sku not in covered_skus_set:
            issues.append(
                GuardrailIssue(
                    code="MISSING_SKU_COVERAGE",
                    message=f"No verified quote covers expected SKU {sku}.",
                    sku=sku,
                )
            )

    if safety_flags and not any(warning.strip() for warning in draft.safety_warnings):
        issues.append(
            GuardrailIssue(
                code="MISSING_SAFETY_REDLINE",
                message="Safety flags require at least one non-blank safety warning.",
            )
        )

    for match in re.finditer(r"\[\[cite:([^\]]+)\]\]", draft.technical_answer):
        token = match.group(1).strip()
        if not token.isdigit() or not (1 <= int(token) <= len(draft.citations)):
            issues.append(
                GuardrailIssue(
                    code="INVALID_INLINE_CITATION",
                    message=f"Inline citation marker [[cite:{token}]] does not resolve to a valid citation.",
                )
            )

    return GuardrailResult(
        passed=(len(issues) == 0),
        issues=issues,
        checked_citations=len(draft.citations),
        covered_skus=sorted(covered_skus_set),
    )
