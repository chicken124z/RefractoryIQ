from typing import Literal, NotRequired, TypedDict

from .schemas import CommercialQuoteInput, InquiryCreateRequest, PresetItem


INQUIRY_PRESETS: list[PresetItem] = [
    PresetItem(
        preset_id="single_sku_rb001",
        title="RB-001 brick for Rotterdam",
        badge="Single SKU",
        description="Check suitability at 1480°C and request CIF and FOB quotes.",
        customer_name="Elise van Dijk",
        company="North Delta Furnace Services",
        email_subject="RFQ for 40 tons of RB-001 SK-36 brick",
        email_body=(
            "We need 40 metric tons of RB-001 SK-36 brick for the working lining "
            "of a reheating furnace operating at 1480°C. Please confirm the maximum "
            "service temperature, standard dimensions, and export packing. "
            "Please quote CIF Rotterdam and FOB Qingdao and include your lead time."
        ),
    ),
    PresetItem(
        preset_id="multi_sku_compare",
        title="Cement kiln transition zone comparison",
        badge="Multi-SKU",
        description="Compare two brick grades and a castable for a cycling kiln.",
        customer_name="Mateo Ruiz",
        company="Iber Ridge Cement",
        email_subject="Compare RB-001, RB-002, and RC-101 for our rotary kiln",
        email_body=(
            "We are planning a relining of the transition zone in our cement rotary "
            "kiln. Can you compare RB-001, RB-002, and RC-101 for this application? "
            "We see frequent startups and shutdowns. Please compare service "
            "temperature, thermal shock data, and installation constraints, and let "
            "us know what operating details you need to recommend a lining."
        ),
    ),
    PresetItem(
        preset_id="missing_param_rb003",
        title="RB-003 exact chemical composition",
        badge="Missing data",
        description="Request batch-specific SiO₂ and Al₂O₃ values for approval.",
        customer_name="Nadia Mansour",
        company="Atlas Thermal Engineering",
        email_subject="Exact SiO₂ and Al₂O₃ percentages for RB-003 LZ-65",
        email_body=(
            "We are evaluating RB-003 LZ-65 insulating firebrick for a furnace "
            "back-up lining. Our materials approval requires the exact SiO₂ and "
            "Al₂O₃ percentages by weight for the batch you would ship. Can you "
            "supply those values and the corresponding furnace-lot laboratory COA?"
        ),
    ),
    PresetItem(
        preset_id="safety_redline_if201",
        title="IF-201 direct molten contact request",
        badge="Safety redline",
        description="Check a proposed use involving direct molten steel and slag contact.",
        customer_name="Avery Brooks",
        company="Harbor Arc Metals",
        email_subject="Can IF-201 go in direct contact with molten steel and slag?",
        email_body=(
            "Can we use IF-201 ceramic fiber blanket as the exposed lining in a "
            "transfer vessel where it would directly contact molten steel and "
            "liquid slag at 1500°C? Please confirm whether this use is permissible."
        ),
    ),
    PresetItem(
        preset_id="fault_injection_self_repair",
        title="RB-002 and RC-101 citation repair",
        badge="Guardrail retry",
        description="Simulate a citation fault on attempt 1 and verify the repair on attempt 2.",
        customer_name="Priya Nair",
        company="Meridian Kiln Maintenance",
        email_subject="RB-002 versus RC-101 for a kiln shutdown repair",
        email_body=(
            "We are planning repairs in the transition zone of a cement rotary kiln. "
            "Please compare RB-002 brick and RC-101 castable for our upcoming "
            "shutdown. For each SKU, cite its published temperature rating and "
            "explain the installation requirements we should allow for."
        ),
        simulate_guardrail_fault=True,
    ),
]


class _SeedInquirySpec(TypedDict):
    status: Literal["pending_review", "approved", "blocked"]
    request: InquiryCreateRequest
    commercial_quote: NotRequired[CommercialQuoteInput]
    force_unrecoverable_block: NotRequired[bool]


def _seed_request(preset_id: str) -> InquiryCreateRequest:
    preset = next(preset for preset in INQUIRY_PRESETS if preset.preset_id == preset_id)
    return InquiryCreateRequest(
        customer_name=preset.customer_name,
        company=preset.company,
        email_subject=preset.email_subject,
        email_body=preset.email_body,
        use_llm=False,
        simulate_guardrail_fault=preset.simulate_guardrail_fault,
        preset_id=preset.preset_id,
    )


SEED_INQUIRIES: list[_SeedInquirySpec] = [
    {
        "status": "pending_review",
        "request": _seed_request("multi_sku_compare"),
    },
    {
        "status": "pending_review",
        "request": _seed_request("single_sku_rb001"),
    },
    {
        "status": "pending_review",
        "request": _seed_request("missing_param_rb003"),
    },
    {
        "status": "pending_review",
        "request": _seed_request("safety_redline_if201"),
    },
    {
        "status": "approved",
        "request": InquiryCreateRequest(
            customer_name="Klara Weber",
            company="Rhine Cement Works",
            email_subject="RFQ for 30 tons of RB-002 SK-38 brick",
            email_body=(
                "Please quote 30 metric tons of RB-002 SK-38 brick FOB Qingdao "
                "for our cement rotary kiln maintenance, and confirm packing and lead time."
            ),
            use_llm=False,
            preset_id="approved_demo_rb002",
        ),
        "commercial_quote": CommercialQuoteInput(
            unit_price=540.0,
            incoterms="FOB Qingdao",
            commercial_notes="Unit price is per metric ton on ISPM-15 export pallets for the 30-ton order.",
        ),
    },
    {
        "status": "blocked",
        "request": _seed_request("fault_injection_self_repair"),
        "force_unrecoverable_block": True,
    },
]
