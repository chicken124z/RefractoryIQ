from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ExtractedInquiry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    skus: list[str]
    operating_temp_c: int | None = None
    application_scene: str = ""
    molten_contact_risk: bool = False
    safety_flags: list[str] = Field(default_factory=list)
    quantity_text: str = ""
    incoterms: str = ""
    destination_port: str = ""
    requested_parameters: list[str] = Field(default_factory=list)
    missing_data_risk: bool = False
    language: str = "zh-en"
    customer_intent: str = ""


class RetrievedChunk(BaseModel):
    chunk_id: str
    doc_id: str
    sku: str
    title: str
    section: str
    source_file: str
    content: str
    score: float = 0.0


class CitationItem(BaseModel):
    chunk_id: str
    sku: str
    quote: str
    reason: str = ""


class ReplyDraft(BaseModel):
    model_config = ConfigDict(extra="ignore")

    technical_answer: str
    citations: list[CitationItem]
    safety_warnings: list[str] = Field(default_factory=list)
    missing_info_notes: list[str] = Field(default_factory=list)
    commercial_pending_notice: str = ""
    draft_mode: str = "grounded"


class GuardrailIssue(BaseModel):
    code: str
    message: str
    citation_index: int | None = None
    sku: str | None = None


class GuardrailResult(BaseModel):
    passed: bool
    issues: list[GuardrailIssue] = Field(default_factory=list)
    checked_citations: int = 0
    covered_skus: list[str] = Field(default_factory=list)


class CommercialQuoteInput(BaseModel):
    decision: Literal["approve", "reject"] = "approve"
    unit_price: float = 0.0
    currency: Literal["USD", "EUR", "RMB"] = "USD"
    incoterms: str = ""
    stock_status: str = ""
    lead_time: str = "15-20 days"
    valid_days: int = 15
    reviewer_name: str = ""
    commercial_notes: str = ""
    sender: str = ""
    recipient: str = ""
    email_subject: str = ""
    email_body: str = ""


class NodeTraceEvent(BaseModel):
    node: str
    status: Literal["completed", "warning", "failed", "interrupted", "blocked"]
    attempt: int = 1
    summary: str
    duration_ms: int = 0
    details: dict[str, Any] = Field(default_factory=dict)


class InquiryCreateRequest(BaseModel):
    customer_name: str = "Global Refractory Buyer"
    company: str = ""
    email_subject: str
    email_body: str
    use_llm: bool = True
    simulate_guardrail_fault: bool = False
    preset_id: str | None = None
    async_process: bool = False


class FollowUpRequest(BaseModel):
    message: str
    use_llm: bool = True
    sender: Literal["customer", "sales"] = "customer"
    async_process: bool = False


class EmailDraftSendRequest(BaseModel):
    sender: str = "RefractoryIQ Export Sales <sales@refractoryiq.com>"
    recipient: str
    subject: str
    body: str
    email_type: Literal["auto", "technical_reply", "quotation"] = "auto"


class SentEmailRecord(BaseModel):
    email_id: str
    email_type: Literal["auto", "technical_reply", "quotation"] = "auto"
    sender: str = "RefractoryIQ Export Sales <sales@refractoryiq.com>"
    recipient: str
    subject: str
    body: str
    sent_at: str
    delivery_mode: Literal["simulated"] = "simulated"


class OutboundEmailDraftRequest(BaseModel):
    email_type: Literal["auto", "technical_reply", "quotation"] = "auto"
    unit_price: float | None = None
    currency: Literal["USD", "EUR", "RMB"] = "USD"
    lead_time: str = "15-20 days"
    valid_days: int = 15
    use_llm: bool = True
    force_regenerate: bool = False


class OutboundEmailDraftResponse(BaseModel):
    email_type: Literal["auto", "technical_reply", "quotation"] = "auto"
    subject: str
    body: str
    generated_by: Literal["llm", "fallback"] = "fallback"
    requires_engineering_review: bool = False
    intent_summary: str = ""
    review_attempts: int = 0
    review_passed: bool = True


class ConversationTurn(BaseModel):
    turn_index: int
    customer_message: str
    created_at: str
    sender: Literal["customer", "sales"] = "customer"
    extracted: ExtractedInquiry | None = None
    draft: ReplyDraft | None = None
    retrieved_chunks: list[RetrievedChunk] = Field(default_factory=list)
    guardrail: GuardrailResult | None = None


class InquiryRecord(BaseModel):
    thread_id: str
    status: Literal["running", "pending_review", "approved", "rejected", "blocked"]
    customer_name: str
    company: str
    email_subject: str
    email_body: str
    created_at: str
    updated_at: str
    preset_id: str | None = None
    folder_id: str | None = None
    simulate_guardrail_fault: bool = False
    retry_count: int = 0
    extracted: ExtractedInquiry | None = None
    retrieved_chunks: list[RetrievedChunk] = Field(default_factory=list)
    draft: ReplyDraft | None = None
    guardrail: GuardrailResult | None = None
    commercial_quote: CommercialQuoteInput | None = None
    final_quotation_letter: str = ""
    quotation_sent_at: str = ""
    escalation_reason: str = ""
    node_traces: list[NodeTraceEvent] = Field(default_factory=list)
    turns: list[ConversationTurn] = Field(default_factory=list)
    sent_emails: list[SentEmailRecord] = Field(default_factory=list)


class FolderRecord(BaseModel):
    folder_id: str
    name: str
    sort_order: int = 0
    created_at: str


class FolderCreateRequest(BaseModel):
    name: str


class FolderUpdateRequest(BaseModel):
    name: str


class InquiryFolderAssignRequest(BaseModel):
    folder_id: str | None = None


class KnowledgeDocSummary(BaseModel):
    doc_id: str
    sku: str
    title: str
    source_file: str
    chunk_count: int
    updated_at: str = ""


class KnowledgeDocDetail(KnowledgeDocSummary):
    content: str
    chunks: list[RetrievedChunk]


class PresetItem(BaseModel):
    preset_id: str
    title: str
    badge: str
    description: str
    customer_name: str
    company: str
    email_subject: str
    email_body: str
    simulate_guardrail_fault: bool = False


class HealthResponse(BaseModel):
    status: str
    service: str
    doc_count: int
    chunk_count: int
    inquiry_count: int
    pending_review_count: int
    llm_configured: bool
    llm_model: str


class DemoLoginRequest(BaseModel):
    code: str


class DemoAuthStatusResponse(BaseModel):
    authenticated: bool
    auth_enabled: bool
