import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.fde_agent.config import get_settings
from src.fde_agent.guardrails import verify_reply_draft
from src.fde_agent.knowledge_base import KnowledgeBaseService
from src.fde_agent.schemas import CitationItem, ReplyDraft


GENERAL_DOCS = {"trade_compliance_sop", "00_product_catalog"}

RETRIEVAL_CASES = (
    # RB-001 (7)
    ("rb001_specs", "RB-001 at 1480°C, maximum service temperature and standard dimensions", ("RB-001",)),
    ("rb001_chemistry_ccs", "RB-001 SK-36 Al2O3 SiO2 percentage, bulk density and cold crushing strength", ("RB-001",)),
    ("rb001_refractoriness_zh", "RB-001 耐火度 1790°C 与最高使用温度 1550°C 区别及标准砖尺寸", ("RB-001",)),
    ("rb001_moq_leadtime", "RB-001 minimum order quantity 20 metric tons and typical FOB Qingdao lead time", ("RB-001",)),
    ("rb001_packing_zh", "RB-001 出口木托盘 ISPM-15 护角打带防潮膜及装柜要求", ("RB-001",)),
    ("rb001_shapes_drawings", "RB-001 straight wedge special shape brick tolerance against customer drawings", ("RB-001",)),
    ("rb001_molten_escalation", "RB-001 industrial furnace wall lining contacting molten metal or liquid slag review", ("RB-001",)),
    # RB-002 (7)
    ("rb002_thermal_shock", "RB-002 thermal shock and rotary kiln transition zone", ("RB-002",)),
    ("rb002_chemistry_zro2", "RB-002 SK-38 Al2O3 ZrO2 content, CCS 70 MPa and 1600°C service temperature", ("RB-002",)),
    ("rb002_kiln_zh", "RB-002 抗剥落高铝砖水泥回转窑过渡带水冷热震循环次数", ("RB-002",)),
    ("rb002_packing_lot_zh", "RB-002 按砖型和生产批号分托 ISPM-15 托盘载荷防移位", ("RB-002",)),
    ("rb002_moq_leadtime_approval", "RB-002 lead time MOQ mold schedule and mandatory commercial approval", ("RB-002",)),
    ("rb002_wedge_drawings", "RB-002 wedge brick dimensions tolerance abrasion chemical attack evaluation", ("RB-002",)),
    ("rb002_mixed_bilingual", "Quote 30 MT RB-002 高铝抗剥落砖 CIF Rotterdam packing and thermal shock", ("RB-002",)),
    # RB-003 (7)
    ("rb003_thermal_properties", "RB-003 thermal conductivity and bulk density", ("RB-003",)),
    ("rb003_coa", "RB-003 missing exact SiO₂ and Al₂O₃ percentages, furnace-lot laboratory COA", ("RB-003",)),
    ("rb003_coa_zh", "RB-003 LZ-65 保温轻质砖化学成分待质量团队按炉批实验室 COA 确认", ("RB-003",)),
    ("rb003_temp_ccs_zh", "RB-003 导热系数 0.28 体积密度 0.85 最高使用温度 1300°C 与耐压强度", ("RB-003",)),
    ("rb003_backup_lining", "RB-003 lightweight backup insulation lining behind working hot face", ("RB-003",)),
    ("rb003_carton_packing", "RB-003 export carton cushioned palletized moisture proof stacking layers", ("RB-003",)),
    ("rb003_high_load_review", "RB-003 abrasion high mechanical load or direct contact engineering review", ("RB-003",)),
    # RC-101 (7)
    ("rc101_installation", "RC-101 mixing water, curing and dry-out heating curve", ("RC-101",)),
    ("rc101_chemistry_temp", "RC-101 low-cement high-alumina castable Al2O3 CaO max service temperature 1600°C", ("RC-101",)),
    ("rc101_dryout_stages_zh", "RC-101 烘炉升温曲线初始缓升低温保温分段升温与放行条件", ("RC-101",)),
    ("rc101_packing_shelf_life", "RC-101 1000 kg bulk bag 25 kg waterproof bag 6 months shelf life dry container", ("RC-101",)),
    ("rc101_curing_formwork_zh", "RC-101 浇注料锚固件模板防失水养护及拆模后检查验收", ("RC-101",)),
    ("rc101_repair_monolithic", "RC-101 monolithic refractory lining local patching and irregular shapes", ("RC-101",)),
    ("rc101_storage_container_zh", "RC-101 密封干燥储存保质期 6 个月及装柜防穿刺防受潮要求", ("RC-101",)),
    # IF-201 (7)
    ("if201_safety", "IF-201 safety redline, direct contact with molten steel or liquid slag", ("IF-201",)),
    ("if201_safety_zh", "IF-201 硅酸铝陶瓷纤维毯严禁直接接触熔融金属钢水或液态熔渣红线", ("IF-201",)),
    ("if201_grades_density", "IF-201 1260STD 1430HZ classification temperature nominal density 128 kg/m3", ("IF-201",)),
    ("if201_door_seal", "IF-201 flexible furnace door seal backup insulation compression thickness", ("IF-201",)),
    ("if201_continuous_temp_zh", "IF-201 1260°C 与 1430°C 分级温度及最高连续使用温度工程确认", ("IF-201",)),
    ("if201_packing_rolls", "IF-201 moisture-proof wrapped rolls carton volume stacking container planning", ("IF-201",)),
    ("if201_dense_alternatives", "IF-201 molten exposure pause quotation escalate engineering RB-001 RB-002 RC-101", ("IF-201",)),
    # Multi-SKU & Cross-doc (8)
    ("multi_sku", "Compare RB-001, RB-002 and RC-101 for a cycling kiln", ("RB-001", "RB-002", "RC-101")),
    ("multi_rb001_rb002", "Contrast RB-001 1550°C vs RB-002 1600°C thermal shock for furnace walls", ("RB-001", "RB-002")),
    ("multi_rb002_rc101", "Compare RB-002 brick and RC-101 castable for kiln shutdown repair installation", ("RB-002", "RC-101")),
    ("multi_rb001_rb003_composite", "RB-001 hot-face working lining with RB-003 backup insulation composite wall", ("RB-001", "RB-003")),
    ("multi_rb003_if201_insulation", "Compare RB-003 insulating brick and IF-201 ceramic fiber blanket for 1250°C backup", ("RB-003", "IF-201")),
    ("multi_if201_rb002_rc101_molten", "IF-201 prohibited for molten steel, evaluate RB-002 or RC-101 dense alternatives", ("IF-201", "RB-002", "RC-101")),
    ("multi_rb001_rc101_packing_cif", "RB-001 pallets and RC-101 bags combined shipment CIF Hamburg packing invoice", ("RB-001", "RC-101", "trade_compliance_sop")),
    ("multi_rb002_rb003_fob_coa", "RB-002 and RB-003 FOB Qingdao quotation with furnace-lot COA and SGS inspection", ("RB-002", "RB-003", "trade_compliance_sop")),
    # GENERAL: Trade Compliance SOP & Product Catalog (7)
    ("trade_compliance", "FOB Qingdao, CIF, ISPM-15 and mandatory HITL approval", ("trade_compliance_sop",)),
    ("trade_ddp_customs", "DDP delivery import customs clearance duties HS code commercial invoice packing list", ("trade_compliance_sop",)),
    ("trade_sgs_coa_zh", "第三方检验 SGS 与炉批 COA 证书抽样验收标准及批次追溯", ("trade_compliance_sop",)),
    ("trade_hitl_approval_zh", "正式报价前人工商务审批核准单价币种库存交期与报价有效天数", ("trade_compliance_sop",)),
    ("trade_ispm15_fumigation_zh", "出口实木托盘 ISPM-15 标识熏蒸证明及目的地单证合规核对", ("trade_compliance_sop",)),
    ("catalog_sku_selection_zh", "工业耐材产品目录工作衬与背衬保温选型对比推荐", ("00_product_catalog",)),
    ("trade_safety_escalation_sop", "跨境报价合规安全红线工程升级边界及审批签发流程", ("trade_compliance_sop",)),
)


def evaluate_retrieval(kb: KnowledgeBaseService) -> list[dict]:
    assert len(RETRIEVAL_CASES) == 50, f"Expected 50 retrieval cases, got {len(RETRIEVAL_CASES)}"
    assert len({name for name, _, _ in RETRIEVAL_CASES}) == 50, "Duplicate retrieval case names"

    cases = []
    for name, query, doc_ids in RETRIEVAL_CASES:
        expected = {(doc_id, "GENERAL" if doc_id in GENERAL_DOCS else doc_id) for doc_id in doc_ids}
        target_skus = sorted({sku for _, sku in expected} - {"GENERAL"})
        chunks = kb.retrieve(query, target_skus=target_skus)
        actual = {(chunk.doc_id, chunk.sku) for chunk in chunks}
        cases.append({
            "name": name,
            "query": query,
            "expected_doc_sku_pairs": sorted(expected),
            "retrieved_doc_sku_pairs": sorted(actual),
            "retrieved_chunk_ids": [chunk.chunk_id for chunk in chunks],
            "passed": expected <= actual,
        })
    return cases


def evaluate_guardrails(kb: KnowledgeBaseService) -> list[dict]:
    chunks_by_id = kb.get_all_chunks()
    rb001 = chunks_by_id["RB-001#c01"]
    rb002 = chunks_by_id["RB-002#c01"]
    rb003 = chunks_by_id["RB-003#c01"]
    rc101 = chunks_by_id["RC-101#c01"]
    if201 = chunks_by_id["IF-201#c01"]
    trade_incoterms = chunks_by_id["trade_compliance_sop#c02"]

    c_rb001 = CitationItem(chunk_id=rb001.chunk_id, sku=rb001.sku, quote=rb001.content.strip())
    c_rb002 = CitationItem(chunk_id=rb002.chunk_id, sku=rb002.sku, quote=rb002.content.strip())
    c_rb003 = CitationItem(chunk_id=rb003.chunk_id, sku=rb003.sku, quote=rb003.content.strip())
    c_rc101 = CitationItem(chunk_id=rc101.chunk_id, sku=rc101.sku, quote=rc101.content.strip())
    c_if201 = CitationItem(chunk_id=if201.chunk_id, sku=if201.sku, quote=if201.content.strip())
    c_trade = CitationItem(chunk_id=trade_incoterms.chunk_id, sku=trade_incoterms.sku, quote=trade_incoterms.content.strip())

    default_answer = "See cited product specifications."
    abnormal_cases = (
        ("empty_answer_only", "empty_answer", "   \n\t ", [c_rb001], [rb001], ["RB-001"], None, [], ["EMPTY_ANSWER"]),
        ("no_citations_single_sku", "no_citations", default_answer, [], [rb001], ["RB-001"], None, [], ["NO_CITATIONS", "MISSING_SKU_COVERAGE"]),
        ("empty_answer_and_no_citations", "compound_empty", "   ", [], [rb002], ["RB-002"], None, [], ["EMPTY_ANSWER", "NO_CITATIONS", "MISSING_SKU_COVERAGE"]),
        ("invalid_chunk_id_fabricated_sku", "invalid_chunk_id", default_answer, [c_rb001, c_rb001.model_copy(update={"chunk_id": "RB-999#c99"})], [rb001, rb002], ["RB-001"], None, [], ["INVALID_CHUNK_ID"]),
        ("invalid_chunk_id_unretrieved_real_chunk", "invalid_chunk_id", default_answer, [c_rb001, c_rc101], [rb001, rb002], ["RB-001"], None, [], ["INVALID_CHUNK_ID"]),
        ("invalid_chunk_id_only_citation", "invalid_chunk_id", default_answer, [c_rb001.model_copy(update={"chunk_id": "missing"})], [rb001], ["RB-001"], None, [], ["INVALID_CHUNK_ID", "MISSING_SKU_COVERAGE"]),
        ("invalid_chunk_id_typo_suffix", "invalid_chunk_id", default_answer, [c_rb003, c_rb003.model_copy(update={"chunk_id": "RB-003#c99"})], [rb003], ["RB-003"], None, [], ["INVALID_CHUNK_ID"]),
        ("cross_sku_rb001_chunk_labeled_rb002", "cross_sku", default_answer, [c_rb001.model_copy(update={"sku": "RB-002"})], [rb001, rb002], ["RB-001"], None, [], ["CROSS_SKU_CONTAMINATION"]),
        ("cross_sku_rb002_chunk_labeled_rb001", "cross_sku", default_answer, [c_rb002.model_copy(update={"sku": "RB-001"})], [rb001, rb002], ["RB-002"], None, [], ["CROSS_SKU_CONTAMINATION"]),
        ("cross_sku_rc101_chunk_labeled_rb003", "cross_sku", default_answer, [c_rc101.model_copy(update={"sku": "RB-003"})], [rc101, rb003], ["RC-101"], None, [], ["CROSS_SKU_CONTAMINATION"]),
        ("cross_sku_if201_chunk_labeled_rb001", "cross_sku", default_answer, [c_if201.model_copy(update={"sku": "RB-001"})], [if201, rb001], ["IF-201"], None, [], ["CROSS_SKU_CONTAMINATION"]),
        ("cross_sku_general_chunk_without_sku", "cross_sku", default_answer, [c_rb002, c_trade.model_copy(update={"sku": "RB-002"})], [rb002, trade_incoterms], ["RB-002"], None, [], ["CROSS_SKU_CONTAMINATION"]),
        ("quote_too_short_four_chars", "quote_too_short", default_answer, [c_rb001, c_rb001.model_copy(update={"quote": "1550"})], [rb001], ["RB-001"], None, [], ["QUOTE_TOO_SHORT"]),
        ("quote_too_short_whitespace_collapsed", "quote_too_short", default_answer, [c_rb002, c_rb002.model_copy(update={"quote": "  ≥   70  "})], [rb002], ["RB-002"], None, [], ["QUOTE_TOO_SHORT"]),
        ("fabricated_rb001_extreme_temp", "quote_not_found", default_answer, [c_rb001, c_rb001.model_copy(update={"quote": "Certified for operation at 9000°C."})], [rb001], ["RB-001"], None, [], ["QUOTE_NOT_FOUND"]),
        ("fabricated_rb001_inflated_temp", "quote_not_found", default_answer, [c_rb001, c_rb001.model_copy(update={"quote": "最高使用温度（max service temperature） | 1850°C"})], [rb001], ["RB-001"], None, [], ["QUOTE_NOT_FOUND"]),
        ("fabricated_rb003_oxide_percentages", "quote_not_found", default_answer, [c_rb003, c_rb003.model_copy(update={"quote": "RB-003 contains 62% Al2O3 and 34% SiO2."})], [rb003], ["RB-003"], None, [], ["QUOTE_NOT_FOUND"]),
        ("fabricated_rb002_thermal_shock_cycles", "quote_not_found", default_answer, [c_rb002, c_rb002.model_copy(update={"quote": "1100°C water cooling, >= 80 cycles"})], [rb002], ["RB-002"], None, [], ["QUOTE_NOT_FOUND"]),
        ("fabricated_rc101_mixing_water", "quote_not_found", default_answer, [c_rc101, c_rc101.model_copy(update={"quote": "拌合用水（mixing water） | 干料质量的 12–15%"})], [rc101], ["RC-101"], None, [], ["QUOTE_NOT_FOUND"]),
        ("fabricated_if201_wrong_density", "quote_not_found", default_answer, [c_if201, c_if201.model_copy(update={"quote": "标称密度（nominal density） | 256 kg/m³"})], [if201], ["IF-201"], None, [], ["QUOTE_NOT_FOUND"]),
        ("missing_sku_coverage_two_sku", "missing_sku_coverage", default_answer, [c_rb001], [rb001, rb002], ["RB-001", "RB-002"], None, [], ["MISSING_SKU_COVERAGE"]),
        ("missing_sku_coverage_three_sku_partial", "missing_sku_coverage", default_answer, [c_rb001], [rb001, rb002, rc101], ["RB-001", "RB-002", "RC-101"], None, [], ["MISSING_SKU_COVERAGE", "MISSING_SKU_COVERAGE"]),
        ("missing_sku_coverage_only_general_cited", "missing_sku_coverage", default_answer, [c_trade], [rb002, trade_incoterms], ["RB-002"], None, [], ["MISSING_SKU_COVERAGE"]),
        ("missing_safety_redline_empty_warnings", "missing_safety_redline", default_answer, [c_if201], [if201], ["IF-201"], ["MOLTEN_CONTACT_PROHIBITED"], [], ["MISSING_SAFETY_REDLINE"]),
        ("missing_safety_redline_blank_warning", "missing_safety_redline", default_answer, [c_if201], [if201], ["IF-201"], ["MOLTEN_CONTACT_PROHIBITED"], ["   "], ["MISSING_SAFETY_REDLINE"]),
        ("missing_safety_redline_multi_sku", "missing_safety_redline", default_answer, [c_if201, c_rb002], [if201, rb002], ["IF-201", "RB-002"], ["MOLTEN_CONTACT_PROHIBITED"], [], ["MISSING_SAFETY_REDLINE"]),
        ("invalid_inline_citation_chunk_id_syntax", "invalid_inline_citation", "请核对规格 [[cite:RB-999#c99]]。", [c_rb001], [rb001], ["RB-001"], None, [], ["INVALID_INLINE_CITATION"]),
        ("invalid_inline_citation_out_of_range_and_zero", "invalid_inline_citation", "详见 [[cite:0]] 与 [[cite:5]]。", [c_rb001], [rb001], ["RB-001"], None, [], ["INVALID_INLINE_CITATION", "INVALID_INLINE_CITATION"]),
        ("compound_fault_hallucinated_quote_and_missing_sku", "compound_fault", default_answer, [c_rb001.model_copy(update={"quote": "Unverified max temp 2400°C"})], [rb001, rb002], ["RB-001", "RB-002"], None, [], ["QUOTE_NOT_FOUND", "MISSING_SKU_COVERAGE", "MISSING_SKU_COVERAGE"]),
        ("compound_fault_if201_missing_redline_and_bad_inline", "compound_fault", "建议参考 [[cite:3]]。", [c_if201], [if201], ["IF-201"], ["MOLTEN_CONTACT_PROHIBITED"], [], ["MISSING_SAFETY_REDLINE", "INVALID_INLINE_CITATION"]),
    )

    assert len(abnormal_cases) == 30, f"Expected 30 abnormal-output guardrail cases, got {len(abnormal_cases)}"
    assert len({case[0] for case in abnormal_cases}) == 30, "Duplicate guardrail case names"

    results = []
    for name, category, technical_answer, citations, retrieved_chunks, skus, safety_flags, safety_warnings, expected_codes in abnormal_cases:
        draft = ReplyDraft(
            technical_answer=technical_answer,
            citations=citations,
            safety_warnings=safety_warnings,
        )
        result = verify_reply_draft(draft, retrieved_chunks, skus, safety_flags=safety_flags)
        actual_codes = [issue.code for issue in result.issues]
        expected_passed = False
        results.append({
            "name": name,
            "category": category,
            "expected_passed": expected_passed,
            "actual_passed": result.passed,
            "expected_issue_codes": expected_codes,
            "actual_issue_codes": actual_codes,
            "passed": result.passed == expected_passed and actual_codes == expected_codes,
        })
    return results


def summarize(cases: list[dict]) -> dict:
    passed = sum(case["passed"] for case in cases)
    return {"total": len(cases), "passed": passed, "pass_rate": passed / len(cases), "cases": cases}


def main() -> int:
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["ANONYMIZED_TELEMETRY"] = "False"
    settings = get_settings()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as chroma_dir:
        kb = KnowledgeBaseService(settings.knowledge_dir, Path(chroma_dir), settings.embedding_model)
        kb.rebuild_index()
        retrieval = summarize(evaluate_retrieval(kb))
        guardrail = summarize(evaluate_guardrails(kb))

    overall_passed = all(result["passed"] == result["total"] for result in (retrieval, guardrail))
    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "retrieval": retrieval,
        "guardrail": guardrail,
        "overall_passed": overall_passed,
    }
    settings.eval_report_path.parent.mkdir(parents=True, exist_ok=True)
    settings.eval_report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(settings.eval_report_path)
    return 0 if overall_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
