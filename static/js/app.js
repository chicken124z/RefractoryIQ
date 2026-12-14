import {
  getHealth, getInquiries, getInquiry,
  getFolders, createFolder, renameFolder, deleteFolder, assignInquiryFolder,
  submitFollowUp, sendSimulatedEmail, draftOutboundEmail, getKnowledgeDoc,
} from "./api.js?v=41";
import { initAuthGate } from "./auth-gate.js?v=1";
import {
  actionButton, displayValue, element, renderEntries,
  renderHighlightedDocument,
} from "./components.js?v=39";

const byId = id => document.getElementById(id);
const put = (id, value, fallback = "—") => {
  const node = byId(id);
  if (node) node.textContent = displayValue(value, fallback);
};

const shell = byId("ag-shell");
const threadScroll = byId("thread-scroll");
const emailDraftForm = byId("email-draft-form");
const followupForm = byId("followup-form");
const citationPanel = byId("citation-panel");
const turnRail = byId("turn-rail");

let currentRecord = null;
let filter = "all";
let sortOrder = "desc";
let latestQueueRecords = [];
let filterDrawerOpen = false;
let llmAvailable = true;
const streaming = false;
let followingUp = false;
let sendingEmail = false;
let selectionVersion = 0;
let queueVersion = 0;
let citationRequestVersion = 0;
const docCache = new Map();
let activeCitationKey = null;
let navItems = [];
let activeTurnIdx = 0;
let dockTrayCollapsed = true;
let draftingEmail = false;
let emailDraftRequestVersion = 0;
let processingPollTimer = null;
let scrollAnimFrame = null;
const emailDraftCache = new Map();
const SEEN_STORAGE_KEY = "refractoryiq_seen_threads_v1";
const COLLAPSED_FOLDERS_KEY = "refractoryiq_collapsed_folders_v1";
let folders = [];
let draggedThreadId = null;
let editingFolderId = null;
let pendingDeleteFolderId = null;
let assignMenuThreadId = null;
let pendingAssignNewFolderThreadId = null;

function loadCollapsedFolders() {
  try {
    const raw = JSON.parse(window.localStorage.getItem(COLLAPSED_FOLDERS_KEY) || "[]");
    return new Set(Array.isArray(raw) ? raw : []);
  } catch {
    return new Set();
  }
}

const collapsedFolders = loadCollapsedFolders();

function saveCollapsedFolders() {
  try {
    window.localStorage.setItem(COLLAPSED_FOLDERS_KEY, JSON.stringify([...collapsedFolders]));
  } catch {
    // Ignore storage quota errors in sandboxed browsers
  }
}

const UNGROUPED_COLLAPSE_ID = "__ungrouped__";

function loadSeenThreads() {
  try {
    return JSON.parse(window.localStorage.getItem(SEEN_STORAGE_KEY) || "{}");
  } catch {
    return {};
  }
}

const seenThreads = loadSeenThreads();

function saveSeenThreads() {
  try {
    window.localStorage.setItem(SEEN_STORAGE_KEY, JSON.stringify(seenThreads));
  } catch {
    // Ignore storage quota errors in sandboxed browsers
  }
}

function isUnreadRecord(record) {
  if (!record?.thread_id) return false;
  if (currentRecord?.thread_id === record.thread_id) return false;
  const seenStamp = seenThreads[record.thread_id];
  if (!seenStamp) return record.status !== "approved";
  const recordStamp = record.updated_at || record.created_at || "";
  return Boolean(recordStamp && recordStamp > seenStamp);
}

function markThreadRead(record) {
  if (!record?.thread_id) return;
  seenThreads[record.thread_id] = record.updated_at || record.created_at || new Date().toISOString();
  saveSeenThreads();
  const dot = byId("inquiry-list")?.querySelector(`[data-thread-id="${record.thread_id}"] .conv-unread-dot`);
  if (dot) dot.remove();
}

function needsEngineeringReview(record) {
  if (!record) return false;
  const turns = record.turns ?? [];
  const latest = turns.length ? turns[turns.length - 1] : null;
  const ex = (latest?.extracted) ?? (record.extracted ?? {});
  if (ex.molten_contact_risk || (ex.safety_flags?.length ?? 0) > 0) return true;
  const rawText = latest ? (latest.customer_message || "") : `${record.email_subject || ""}\n${record.email_body || ""}`;
  const cleaned = rawText.replace(/(?:we\s+)?(?:note|noted|understand|understood|acknowledge|aware)\s+(?:that\s+)?IF-201\s+is\s+(?:strictly\s+)?prohibited[^.\n]*[.\n]?/gi, "");
  if (/(?:without|no|non[- ]?)\s*molten|(?:非|无|没有|不涉及)\s*(?:熔融|钢水|液态渣)/i.test(cleaned)) {
    return false;
  }
  return /molten[- ]contact|direct contact with molten|molten\s+metal|molten\s+steel|liquid\s+slag|熔融接触|直接接触熔融|钢水|液态渣/i.test(cleaned);
}

function hasPostApprovalFollowup(record) {
  if (!record || record.status !== "approved") return false;
  const turns = record.turns ?? [];
  if (turns.length <= 1) return false;
  const lastTurnMs = Date.parse(turns[turns.length - 1]?.created_at || "") || 0;
  const quoteMs = Date.parse(record.quotation_sent_at || "") || 0;
  return !quoteMs || lastTurnMs > quoteMs;
}

function canDraftOutboundEmail(record) {
  return Boolean(record && record.status !== "blocked" && record.status !== "rejected");
}

function userStatusLabel(status, record = null) {
  if (status === "pending_review" && record?.sent_emails?.length) {
    return "已发送邮件";
  }
  return ({
    idle: "未选择",
    pending_review: "待处理",
    approved: "已签发",
    rejected: "已拒绝",
    blocked: "需人工复核",
    running: "整理中",
  })[status] ?? displayValue(status);
}

const DEFAULT_SENDER = "RefractoryIQ Export Sales <sales@refractoryiq.com>";

function buildDemoRecipient(record) {
  const name = (record?.customer_name || "Customer").trim();
  const handle = name.toLowerCase().replace(/[^a-z0-9]+/g, ".").replace(/^\.+|\.+$/g, "") || "buyer";
  const domain = (record?.company || "client").toLowerCase().replace(/[^a-z0-9]+/g, "").slice(0, 20) || "company";
  return `${name} <${handle}@${domain}.com>`;
}

function draftCacheKey(record) {
  return `${record.thread_id}::${record.turns?.length || 1}::${record.sent_emails?.length || 0}::${record.final_quotation_letter ? 1 : 0}`;
}

function setDraftError(message) {
  const banner = byId("draft-error-banner");
  if (!banner) return;
  const text = (message || "").trim();
  banner.textContent = text;
  banner.hidden = !text;
}

function findUnfilledPlaceholders(text) {
  const matches = String(text || "").match(/\[INSERT[^\]]*\]/gi) || [];
  return [...new Set(matches.map(item => item.trim()).filter(Boolean))];
}

function focusFirstPlaceholder(inputEl) {
  if (!inputEl) return false;
  const match = /\[INSERT[^\]]*\]/i.exec(inputEl.value || "");
  if (!match) return false;
  inputEl.focus();
  if (typeof inputEl.setSelectionRange === "function") {
    inputEl.setSelectionRange(match.index, match.index + match[0].length);
  }
  return true;
}

function applyEmailDraftToForm(draftPayload) {
  setDraftError("");
  const subjEl = emailDraftForm?.elements.namedItem("subject");
  const bodyEl = emailDraftForm?.elements.namedItem("body");
  if (subjEl) subjEl.value = draftPayload.subject || "";
  if (bodyEl) bodyEl.value = draftPayload.body || "";
}

function hasActiveDraftContent(record) {
  if (!record?.thread_id) return false;
  if (emailDraftCache.has(draftCacheKey(record))) return true;
  const bodyEl = emailDraftForm?.elements.namedItem("body");
  return Boolean(bodyEl && bodyEl.value.trim());
}

function syncDraftActionButtons() {
  const draftable = canDraftOutboundEmail(currentRecord);
  const processing = isRecordProcessing(currentRecord);
  const hasDraft = hasActiveDraftContent(currentRecord);
  const hasBodyText = Boolean(emailDraftForm?.elements.namedItem("body")?.value.trim());
  const generateBtn = byId("generate-draft-btn");
  if (generateBtn) {
    generateBtn.disabled = !draftable || streaming || sendingEmail || draftingEmail || (!hasDraft && processing);
  }
  const idleLabel = dockTrayCollapsed
    ? (hasDraft ? "展开邮件草稿" : "AI生成邮件草稿")
    : (hasDraft ? "AI重新生成草稿" : "AI生成邮件草稿");
  put("generate-draft-btn-label", draftingEmail ? "生成与审核中…" : idleLabel, "AI生成邮件草稿");
  const sendBtn = byId("send-draft-btn");
  if (sendBtn) sendBtn.disabled = !draftable || streaming || sendingEmail || draftingEmail || !hasBodyText;
  const copyBtn = byId("copy-draft-btn");
  if (copyBtn) copyBtn.disabled = !draftable || streaming || draftingEmail || !hasBodyText;
}

function setDraftBodyLoading(loading) {
  const bodyEl = emailDraftForm?.elements.namedItem("body");
  const overlay = byId("draft-loading-overlay");
  if (overlay) overlay.hidden = !loading;
  if (bodyEl) bodyEl.readOnly = Boolean(loading);
}

function clearAllDraftLoaders() {
  setDraftBodyLoading(false);
}

async function loadOutboundEmailDraft(record) {
  if (!record?.thread_id || !canDraftOutboundEmail(record) || isRecordProcessing(record)) return;
  const key = draftCacheKey(record);
  const force = emailDraftCache.has(key);

  setDockTrayCollapsed(false);
  setDraftError("");
  const version = ++emailDraftRequestVersion;
  draftingEmail = true;
  syncDraftActionButtons();
  setDraftBodyLoading(true);

  try {
    const res = await draftOutboundEmail(record.thread_id, {
      email_type: "auto",
      use_llm: llmAvailable,
      force_regenerate: force,
    });
    if (
      version !== emailDraftRequestVersion
      || !currentRecord
      || currentRecord.thread_id !== record.thread_id
      || draftCacheKey(currentRecord) !== key
    ) {
      return;
    }
    emailDraftCache.set(key, res);
    applyEmailDraftToForm(res);
  } catch (error) {
    if (
      version === emailDraftRequestVersion
      && currentRecord
      && currentRecord.thread_id === record.thread_id
      && draftCacheKey(currentRecord) === key
    ) {
      setDraftError(error?.message || "AI 审核未通过或生成失败，请重试");
    }
  } finally {
    if (version === emailDraftRequestVersion) {
      draftingEmail = false;
      clearAllDraftLoaders();
      syncDraftActionButtons();
    }
  }
}

function citationKey(citation) {
  return `${citation.chunk_id}::${citation.quote}`;
}

function inferCitationTopic(citation) {
  const rawReason = (citation.reason || "").trim();
  const skuPrefixPattern = citation.sku && citation.sku !== "GENERAL"
    ? new RegExp(`^${citation.sku.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\s*[:：\\-—]*\\s*`, "i")
    : null;
  const reason = skuPrefixPattern ? rawReason.replace(skuPrefixPattern, "").trim() : rawReason;
  if (
    reason
    && reason !== "Technical evidence"
    && reason !== "General inquiry guidance"
    && reason !== "Simulated hallucinated citation"
    && reason.length <= 8
    && !/[，。；：;,（）()/]/.test(reason)
  ) {
    return reason;
  }
  const probe = `${citation.quote || ""} ${rawReason}`;
  if (/烘炉|升温|保温|曲线/.test(probe)) return "烘炉曲线";
  if (/浇注|养护|施工|拆模/.test(probe)) return "施工与养护";
  if (/严禁|禁止|红线|熔融|钢水|液态渣/.test(probe)) return "安全红线规范";
  if (/COA|成分|百分比|化学/.test(probe)) return "成分确认说明";
  if (/FOB|CIF|DDP|贸易术语|装运港|清关/.test(probe)) return "贸易术语";
  if (/托盘|包装|交期|MOQ|起订|装柜|吨袋|纸箱/.test(probe)) return "包装与交期";
  if (/Al₂O₃|SiO₂|ZrO₂|CaO|°C|MPa|导热|密度|耐火度|230×|尺寸|最高使用温度/.test(probe)) return "规格参数";
  return citation.sku && citation.sku !== "GENERAL" ? "应用与选材" : "产品目录与合规";
}

function friendlyCitationLabel(citation) {
  const sku = citation.sku && citation.sku !== "GENERAL" ? citation.sku : null;
  const topic = inferCitationTopic(citation);
  return sku ? `${sku} ${topic}` : topic;
}

function setStatusPill(el, status, record = null) {
  if (!el) return;
  el.textContent = userStatusLabel(status, record);
  el.dataset.status = status || "idle";
}

function reportError(error) {
  const msg = error?.message || "处理失败，请重试";
  const lastStatus = byId("turns-container").querySelector(".turn-round:last-child .assistant-round-status");
  if (lastStatus) {
    lastStatus.textContent = msg;
    return;
  }
  const noticeEl = byId("commercial-pending-notice");
  if (noticeEl) {
    noticeEl.hidden = false;
    put("notice-text", `加载或提交异常：${msg}`);
  }
}

function closeCitationCard() {
  activeCitationKey = null;
  citationPanel.hidden = true;
  for (const btn of document.querySelectorAll(".inline-cite-link")) {
    btn.classList.remove("active");
  }
}

function buildExtractionChips(extracted) {
  const fields = [
    ["产品型号", extracted?.skus?.length ? extracted.skus.join("、") : ""],
    ["工况温度", extracted?.operating_temp_c != null ? `${extracted.operating_temp_c}°C` : ""],
    ["采购数量", extracted?.quantity_text || ""],
    ["贸易术语", extracted?.incoterms || ""],
    ["目的港", extracted?.destination_port || ""],
  ].filter(([, val]) => Boolean(val));

  if (!fields.length) return null;
  const dl = document.createElement("dl");
  dl.className = "extract-chips";
  for (const [label, val] of fields) {
    const chip = element("div", null, "extract-chip");
    chip.append(element("dt", label), element("dd", val));
    dl.append(chip);
  }
  return dl;
}

function setDockTrayCollapsed(collapsed) {
  const wasCollapsed = dockTrayCollapsed;
  dockTrayCollapsed = Boolean(collapsed);
  const tray = byId("dock-proposal-tray");
  const toggleBtn = byId("dock-toggle-btn");
  if (!tray) return;
  tray.classList.toggle("collapsed", dockTrayCollapsed);
  if (!dockTrayCollapsed && wasCollapsed) {
    tray.classList.remove("dock-rise-replay");
    void tray.offsetWidth;
    tray.classList.add("dock-rise-replay");
  }
  if (toggleBtn) toggleBtn.setAttribute("aria-expanded", String(!dockTrayCollapsed));
  put("dock-toggle-label", dockTrayCollapsed ? "展开" : "收起", "收起");
  syncDraftActionButtons();
}

function populateReviewForm(record, { resetCollapsed = false, turnChanged = false } = {}) {
  const draftable = canDraftOutboundEmail(record);
  const recipient = buildDemoRecipient(record);
  const defaultSubject = `Re: ${record.email_subject || "Refractory Inquiry"}`;
  const tray = byId("dock-proposal-tray");
  if (tray) tray.hidden = !draftable;

  emailDraftForm?.querySelector("fieldset")?.toggleAttribute("disabled", !draftable || streaming || sendingEmail);

  const setField = (name, val) => {
    const el = emailDraftForm?.elements.namedItem(name);
    if (el) el.value = val == null ? "" : String(val);
  };

  if (draftable) {
    if (resetCollapsed || turnChanged) {
      clearAllDraftLoaders();
      setDraftError("");
      draftingEmail = false;
      setField("sender", DEFAULT_SENDER);
      setField("recipient", recipient);
      const cached = emailDraftCache.get(draftCacheKey(record));
      if (cached) {
        applyEmailDraftToForm(cached);
      } else {
        setField("subject", defaultSubject);
        setField("body", "");
      }
    }
    if (resetCollapsed) {
      setDockTrayCollapsed(true);
    }
  } else if (resetCollapsed) {
    setDockTrayCollapsed(true);
  }
  syncDraftActionButtons();
}

function markActiveCitationPill() {
  for (const btn of document.querySelectorAll(".inline-cite-link")) {
    btn.classList.toggle("active", btn.dataset.citeKey === activeCitationKey);
  }
}

async function loadDocumentCached(docId) {
  if (docCache.has(docId)) return docCache.get(docId);
  const doc = await getKnowledgeDoc(docId);
  docCache.set(docId, doc);
  return doc;
}

async function openCitationCard(citation) {
  const docId = citation.chunk_id?.split("#")[0];
  if (!docId) return;

  const version = ++citationRequestVersion;
  activeCitationKey = citationKey(citation);
  markActiveCitationPill();

  citationPanel.hidden = false;

  const badge = byId("cite-panel-badge");
  badge.textContent = citation.sku && citation.sku !== "GENERAL" ? citation.sku : "合规/目录";
  badge.className = "badge verified";
  put("cite-panel-title", citation.sku && citation.sku !== "GENERAL" ? `${citation.sku} 产品规格书` : "贸易合规与选型指南");
  put("cite-panel-doc-name", citation.source_file || `${docId}.md`);
  put("cite-panel-quote", `“${citation.quote || ""}”`);
  put("cite-panel-content", "正在加载规格原文…");

  try {
    const doc = await loadDocumentCached(docId);
    if (version !== citationRequestVersion) return;
    put("cite-panel-title", doc.title || doc.doc_id);
    put("cite-panel-doc-name", doc.source_file);
    renderHighlightedDocument(byId("cite-panel-content"), doc.content, citation.quote);
  } catch (error) {
    if (version === citationRequestVersion) {
      put("cite-panel-content", `加载原文失败：${error.message}`);
    }
  }
}

function createInlineCiteLink(citation) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "inline-cite-link";
  btn.textContent = friendlyCitationLabel(citation);
  btn.dataset.citeKey = citationKey(citation);
  btn.title = citation.reason && citation.reason.length > 8
    ? `${citation.reason}\n${citation.quote || ""}`.trim()
    : (citation.quote || "");
  if (citationKey(citation) === activeCitationKey) {
    btn.classList.add("active");
  }
  btn.addEventListener("click", () => openCitationCard(citation).catch(reportError));
  return btn;
}

function appendInlineCiteGroup(target, citeList, prefix = "", suffix = "") {
  if (!citeList.length) return;
  if (prefix) target.append(document.createTextNode(prefix));
  citeList.forEach((citation, idx) => {
    if (idx > 0) target.append(document.createTextNode("、"));
    target.append(createInlineCiteLink(citation));
  });
  if (suffix) target.append(document.createTextNode(suffix));
}

function appendCitedSegment(target, segment, citations, used) {
  const citePattern = /\[\[cite:(\d+)\]\]/g;
  let lastIndex = 0;
  let match;
  let prevWasCite = false;
  let prevCiteKey = null;
  while ((match = citePattern.exec(segment)) !== null) {
    const between = segment.slice(lastIndex, match.index);
    if (between) {
      target.append(document.createTextNode(between));
      if (between.trim()) {
        prevWasCite = false;
        prevCiteKey = null;
      }
    }
    const idx = Number(match[1]) - 1;
    const citation = citations[idx];
    if (citation) {
      used.add(idx);
      const key = citationKey(citation);
      if (prevWasCite && key === prevCiteKey) {
        lastIndex = citePattern.lastIndex;
        continue;
      }
      if (prevWasCite) {
        target.append(document.createTextNode("、"));
      }
      target.append(createInlineCiteLink(citation));
      prevWasCite = true;
      prevCiteKey = key;
    }
    lastIndex = citePattern.lastIndex;
  }
  if (lastIndex < segment.length) {
    target.append(document.createTextNode(segment.slice(lastIndex)));
  }
}

function appendMatchingSkuCitations(target, line, citations, used) {
  const matched = [];
  citations.forEach((citation, idx) => {
    if (used.has(idx)) return;
    if (citation.sku && citation.sku !== "GENERAL" && line.toUpperCase().includes(citation.sku.toUpperCase())) {
      used.add(idx);
      matched.push(citation);
    }
  });
  if (matched.length) {
    appendInlineCiteGroup(target, matched, "（", "）");
  }
}

function splitClauses(text) {
  const parts = [];
  let depth = 0;
  let start = 0;
  const keepTogetherPattern = /^(?:若|如果|如为|如涉及|如属|但|然而|而|否则|且|同时|其中|不能|不可|仅|并|其|另|此外|因此|故|即)/;
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    if (ch === "（" || ch === "(") depth += 1;
    else if ((ch === "）" || ch === ")") && depth > 0) depth -= 1;
    else if (ch === "；" && depth === 0) {
      const slice = text.slice(start, i).trim();
      const rest = text.slice(i + 1).trim();
      if (slice.length >= 8 && rest.length >= 8 && !keepTogetherPattern.test(rest)) {
        parts.push(slice);
        start = i + 1;
      }
    }
  }
  const tail = text.slice(start).trim();
  if (tail) parts.push(tail);
  return parts;
}

function appendStructuredBody(block, bodyText, line, citations, used, hasExplicitMarkers) {
  const clauses = splitClauses(bodyText);
  if (clauses.length >= 2) {
    const list = element("ul", null, "reply-bullets");
    clauses.forEach((clause, idx) => {
      const li = element("li", null, "reply-bullet");
      appendCitedSegment(li, idx < clauses.length - 1 && !/[。！？.]$/.test(clause) ? `${clause}。` : clause, citations, used);
      if (!hasExplicitMarkers && idx === clauses.length - 1) {
        appendMatchingSkuCitations(li, line, citations, used);
      }
      list.append(li);
    });
    block.append(list);
    return;
  }
  const body = element("p", null, "reply-block-body");
  appendCitedSegment(body, bodyText, citations, used);
  if (!hasExplicitMarkers) appendMatchingSkuCitations(body, line, citations, used);
  block.append(body);
}

function renderReplyProse(container, text, citations, isStreamingNow) {
  container.replaceChildren();
  const raw = String(text || "").trim();
  if (!raw) {
    container.textContent = isStreamingNow ? "正在为您匹配产品规格数据…" : "暂无答复内容";
    return;
  }

  const used = new Set();
  const hasExplicitMarkers = /\[\[cite:(\d+)\]\]/.test(raw);
  const lines = raw.split(/\n+/).map(l => l.trim()).filter(Boolean);

  for (const line of lines) {
    const numbered = line.match(/^(\d+)\.\s*([^：:]+)[：:]\s*(.+)$/);
    if (numbered) {
      const [, num, title, bodyText] = numbered;
      const block = element("div", null, "reply-block");
      const head = element("div", null, "reply-block-head");
      head.append(
        element("span", `${num}.`, "reply-point-num"),
        element("strong", title.trim(), "reply-point-title"),
      );
      block.append(head);
      appendStructuredBody(block, bodyText, line, citations, used, hasExplicitMarkers);
      container.append(block);
      continue;
    }

    const callout = line.match(/^(选型结论|安全结论|核查结论|需进一步核实的信息|商务与合规说明|需向客户补充确认的工况信息|需贵司补充的工况信息)[：:]\s*(.+)$/);
    if (callout) {
      const [, label, bodyText] = callout;
      const block = element("div", null, "reply-block reply-block-section");
      const head = element("div", null, "reply-block-head");
      head.append(element("strong", label, "reply-point-label"));
      block.append(head);
      appendStructuredBody(block, bodyText, line, citations, used, hasExplicitMarkers);
      container.append(block);
      continue;
    }

    const cleanedHeading = line.replace(/^#{1,4}\s*/, "").replace(/^\*\*(.+)\*\*$/, "$1").trim();
    if (!line.includes("[[cite:") && cleanedHeading.length <= 60) {
      const cnHeading = cleanedHeading.match(/^([一二三四五六七八九十]+)[、.]\s*([^。！？；]+)$/);
      if (cnHeading) {
        const [, cnNum, title] = cnHeading;
        const heading = element("div", null, "reply-heading");
        heading.append(
          element("span", `${cnNum}、`, "reply-point-num"),
          element("strong", title.trim(), "reply-point-title"),
        );
        container.append(heading);
        continue;
      }
      if (/^#{1,4}\s+/.test(line) && /^[^。！？；]+$/.test(cleanedHeading)) {
        const heading = element("div", null, "reply-heading");
        heading.append(element("strong", cleanedHeading, "reply-point-title"));
        container.append(heading);
        continue;
      }
    }

    const lead = element("p", null, "reply-lead");
    appendCitedSegment(lead, line, citations, used);
    if (!hasExplicitMarkers) appendMatchingSkuCitations(lead, line, citations, used);
    container.append(lead);
  }

  const remaining = citations.filter((_, idx) => !used.has(idx));
  if (remaining.length) {
    const footnote = element("div", null, "reply-footnote");
    footnote.append(document.createTextNode("参考依据："));
    appendInlineCiteGroup(footnote, remaining);
    container.append(footnote);
  }
}

function buildRoundElement(round, record, isLast, isStreamingNow) {
  const section = document.createElement("section");
  section.className = "turn-round";
  section.id = `turn-round-${round.turn_index}`;
  section.dataset.turnIndex = String(round.turn_index);

  const isSalesTurn = round.turn_index > 1 && round.sender === "sales";
  // Left: Customer Turn (round 1) | Right: Sales User Turn (round 2+, pale blue)
  const userTurn = document.createElement("article");
  userTurn.className = isSalesTurn ? "turn turn-sales" : "turn turn-user";
  const userMeta = element("div", null, "turn-meta");
  const userAvatar = element("span", isSalesTurn ? "我" : "客", isSalesTurn ? "avatar avatar-sales" : "avatar avatar-user");
  userAvatar.setAttribute("aria-hidden", "true");
  const userId = element("div", null, "turn-identity");
  userId.append(
    element("strong", isSalesTurn ? "我" : (record.customer_name || "客户")),
    element("span", isSalesTurn ? "外贸销售" : (record.company || ""), "muted"),
  );
  userMeta.append(userAvatar, userId);

  const bubble = element("div", null, isSalesTurn ? "sales-bubble" : "user-bubble");
  if (round.turn_index === 1) {
    bubble.append(element("h2", record.email_subject || "未命名询盘", "email-subject"));
  }
  bubble.append(element("div", round.customer_message || "", "verbatim email-body"));
  const chips = buildExtractionChips(round.extracted);
  if (chips) bubble.append(chips);
  userTurn.append(userMeta, bubble);

  // Right: AI Assistant Turn
  const agentTurn = document.createElement("article");
  agentTurn.className = "turn turn-agent";
  const agentMeta = element("div", null, "turn-meta");
  const agentAvatar = element("span", "助", "avatar avatar-agent");
  agentAvatar.setAttribute("aria-hidden", "true");
  const agentId = element("div", null, "turn-identity");
  agentId.append(element("strong", "智能报价助手"));
  if (isStreamingNow) {
    agentId.append(element("span", "正在检索并整理建议…", "muted assistant-round-status"));
  }
  agentMeta.append(agentAvatar, agentId);

  const surface = element("div", null, "agent-surface");
  const draft = round.draft ?? {};
  const safetyItems = draft.safety_warnings ?? [];
  if (safetyItems.length) {
    surface.append(element("div", `安全使用提示：${safetyItems.join("；")}`, "alert-box danger"));
  }
  const missingItems = draft.missing_info_notes ?? [];
  if (missingItems.length) {
    surface.append(element("div", `待补充确认项：${missingItems.join("；")}`, "alert-box warning"));
  }

  const replyCard = element("section", null, "reply-card");
  const isBlockedGuidance = draft.draft_mode === "blocked_guidance" || round.guardrail?.passed === false;
  replyCard.append(element("div", isBlockedGuidance ? "人工复核与核实建议" : "建议技术答复", "reply-label"));
  const prose = element("div", null, "reply-prose");
  renderReplyProse(prose, draft.technical_answer, draft.citations ?? [], isStreamingNow);
  replyCard.append(prose);
  surface.append(replyCard);
  agentTurn.append(agentMeta, surface);

  section.append(userTurn, agentTurn);
  return section;
}

function syncDockClearance() {
  const floatingDock = byId("floating-dock");
  if (!floatingDock || !threadScroll) return;
  const dockH = floatingDock.hidden ? 0 : Math.ceil(floatingDock.offsetHeight);
  threadScroll.style.paddingBottom = `${dockH + 28}px`;
  syncScrollBottomButton();
}

function cancelBottomScrollAnimation() {
  if (scrollAnimFrame !== null) {
    cancelAnimationFrame(scrollAnimFrame);
    scrollAnimFrame = null;
  }
}

function syncScrollBottomButton() {
  const btn = byId("scroll-bottom-btn");
  if (!btn || !threadScroll) return;
  const distanceFromBottom = threadScroll.scrollHeight - threadScroll.scrollTop - threadScroll.clientHeight;
  const shouldShow = Boolean(
    currentRecord?.thread_id
    && threadScroll.scrollHeight > threadScroll.clientHeight + 80
    && distanceFromBottom > 80,
  );
  btn.classList.toggle("visible", shouldShow);
  btn.setAttribute("aria-hidden", String(!shouldShow));
  btn.tabIndex = shouldShow ? 0 : -1;
}

function animateScrollToBottom() {
  if (!threadScroll) return;
  cancelBottomScrollAnimation();
  syncDockClearance();

  const startTop = threadScroll.scrollTop;
  const targetTop = Math.max(0, threadScroll.scrollHeight - threadScroll.clientHeight);
  const distance = targetTop - startTop;
  if (distance <= 1) {
    threadScroll.scrollTop = targetTop;
    if (navItems.length) updateRailVisual(navItems.length - 1);
    syncScrollBottomButton();
    return;
  }

  if (window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches) {
    threadScroll.scrollTop = targetTop;
    if (navItems.length) updateRailVisual(navItems.length - 1);
    syncScrollBottomButton();
    return;
  }

  const duration = Math.min(680, Math.max(300, 240 + Math.sqrt(distance) * 9));
  const startTime = performance.now();

  const step = now => {
    const progress = Math.min(1, (now - startTime) / duration);
    const eased = progress < 0.5
      ? 8 * progress * progress * progress * progress
      : 1 - Math.pow(-2 * progress + 2, 4) / 2;
    const liveTarget = Math.max(0, threadScroll.scrollHeight - threadScroll.clientHeight);
    threadScroll.scrollTop = startTop + (liveTarget - startTop) * eased;

    if (progress < 1) {
      scrollAnimFrame = requestAnimationFrame(step);
    } else {
      scrollAnimFrame = null;
      threadScroll.scrollTop = liveTarget;
      if (navItems.length) updateRailVisual(navItems.length - 1);
      syncScrollBottomButton();
    }
  };

  scrollAnimFrame = requestAnimationFrame(step);
}

function scrollThreadToBottom(expectedThreadId) {
  if (!threadScroll) return;
  cancelBottomScrollAnimation();
  syncDockClearance();
  threadScroll.scrollTop = threadScroll.scrollHeight;
  syncScrollBottomButton();
  requestAnimationFrame(() => {
    if (!expectedThreadId || currentRecord?.thread_id === expectedThreadId) {
      syncDockClearance();
      threadScroll.scrollTop = threadScroll.scrollHeight;
      if (navItems.length) updateRailVisual(navItems.length - 1);
      syncScrollBottomButton();
    }
  });
}

function updateRailVisual(index) {
  if (!navItems.length) {
    turnRail.hidden = true;
    return;
  }
  activeTurnIdx = Math.max(0, Math.min(index, navItems.length - 1));
  turnRail.hidden = false;
  for (const btn of byId("turn-rail-list").querySelectorAll(".turn-rail-item")) {
    btn.classList.toggle("active", Number(btn.dataset.idx) === activeTurnIdx);
  }
}

function jumpToTurn(index) {
  if (!navItems.length) return;
  const clamped = Math.max(0, Math.min(index, navItems.length - 1));
  updateRailVisual(clamped);
  const target = byId(navItems[clamped].targetId);
  if (target) {
    target.scrollIntoView({ behavior: "smooth", block: "start" });
    target.classList.remove("flash-highlight");
    void target.offsetWidth;
    target.classList.add("flash-highlight");
    setTimeout(() => target.classList.remove("flash-highlight"), 900);
  }
}

function formatLocalDateTime(isoString) {
  if (!isoString) return "";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString.replace("T", " ").slice(0, 16);
  const y = date.getFullYear();
  const mo = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  return `${y}-${mo}-${d} ${hh}:${mm}`;
}

function buildSentEmailCard(item) {
  const card = element("section", null, "artifact-card turn-agent");
  card.id = `sent-email-${item.email_id}`;
  const head = element("div", null, "artifact-head");
  const titleWrap = element("div", null, "artifact-title");
  const badge = element("span", "已发送邮件", "badge sent-blue");
  const time = formatLocalDateTime(item.sent_at);
  const typeLabel = item.email_type === "quotation"
    ? "报价邮件"
    : item.email_type === "technical_reply"
      ? "技术答复邮件"
      : "外发邮件";
  const strip = element("span", `${typeLabel}${time ? ` · ${time}` : ""}`, "terms-strip");
  titleWrap.append(badge, strip);

  const copyEmailBtn = actionButton("复制邮件", async () => {
    const senderLine = item.sender ? `From: ${item.sender}\n` : "";
    const text = `${senderLine}To: ${item.recipient}\nSubject: ${item.subject}\n\n${item.body}`;
    await navigator.clipboard.writeText(text);
    copyEmailBtn.textContent = "已复制 ✓";
    setTimeout(() => { copyEmailBtn.textContent = "复制邮件"; }, 1800);
  }, "ghost-btn small");

  head.append(titleWrap, copyEmailBtn);

  const metaBar = element("div", null, "email-meta-bar");
  if (item.sender) metaBar.append(element("div", `发件人：${item.sender}`));
  metaBar.append(
    element("div", `收件人：${item.recipient}`),
    element("div", `主题：${item.subject}`),
  );
  const bodyPre = element("pre", item.body, "verbatim letter-body");
  card.append(head, metaBar, bodyPre);
  return card;
}

function buildQuotationLetterCard(record) {
  const card = element("section", null, "artifact-card turn-agent");
  card.id = "quotation-letter-inline";
  const head = element("div", null, "artifact-head");
  const titleWrap = element("div", null, "artifact-title");
  const badge = element("span", "已发送报价邮件", "badge sent-blue");
  const q = record.commercial_quote;
  const stripParts = q
    ? (q.decision === "approve"
      ? (q.unit_price > 0
        ? [`${q.unit_price} ${q.currency}`, q.lead_time, q.valid_days ? `有效期 ${q.valid_days} 天` : ""].filter(Boolean)
        : [])
      : ["已退回"])
    : [];
  const timeText = formatLocalDateTime(record.quotation_sent_at);
  if (timeText) stripParts.push(timeText);
  const strip = element("div", stripParts.join(" · "), "terms-strip");
  titleWrap.append(badge, strip);

  const copyBtn = actionButton("复制邮件全文", async () => {
    await navigator.clipboard.writeText((record.final_quotation_letter || "").trim());
    copyBtn.textContent = "已复制 ✓";
    setTimeout(() => { copyBtn.textContent = "复制邮件全文"; }, 1800);
  }, "ghost-btn small");

  head.append(titleWrap, copyBtn);
  const bodyPre = element("pre", record.final_quotation_letter || "", "verbatim letter-body");
  card.append(head, bodyPre);
  return card;
}

function buildTimelineEntries(rounds, record) {
  const entries = [];
  rounds.forEach((round, idx) => {
    entries.push({
      kind: "turn",
      isFirstTurn: round.turn_index === 1,
      timestamp: round.created_at || (round.turn_index === 1 ? record.created_at : "") || "",
      order: idx,
      round,
      isLastRound: idx === rounds.length - 1,
    });
  });
  (record.sent_emails ?? []).forEach((email, idx) => {
    entries.push({
      kind: "email",
      isFirstTurn: false,
      timestamp: email.sent_at || "",
      order: idx,
      email,
    });
  });
  if (record.final_quotation_letter) {
    const letterTime = record.quotation_sent_at
      || (rounds.length > 1 ? (rounds[0].created_at || record.created_at || "") : (record.updated_at || ""));
    entries.push({
      kind: "letter",
      isFirstTurn: false,
      timestamp: letterTime,
      order: 0,
      record,
    });
  }
  const kindRank = { turn: 0, email: 1, letter: 2 };
  entries.sort((a, b) => {
    if (a.isFirstTurn !== b.isFirstTurn) return a.isFirstTurn ? -1 : 1;
    const msA = Date.parse(a.timestamp);
    const msB = Date.parse(b.timestamp);
    if (!Number.isNaN(msA) && !Number.isNaN(msB) && msA !== msB) return msA - msB;
    if (a.timestamp !== b.timestamp) return String(a.timestamp).localeCompare(String(b.timestamp));
    if (kindRank[a.kind] !== kindRank[b.kind]) return kindRank[a.kind] - kindRank[b.kind];
    return a.order - b.order;
  });
  return entries;
}

function rebuildTurnRail(timeline, record) {
  navItems = timeline.map(entry => {
    if (entry.kind === "email") {
      return {
        label: entry.email.subject ? `已发邮件：${entry.email.subject}` : "已模拟发送邮件",
        targetId: `sent-email-${entry.email.email_id}`,
      };
    }
    if (entry.kind === "letter") {
      return {
        label: "已发送报价邮件",
        targetId: "quotation-letter-inline",
      };
    }
    const r = entry.round;
    return {
      label: r.turn_index === 1 ? (record.email_subject || r.customer_message) : r.customer_message,
      targetId: `turn-round-${r.turn_index}`,
    };
  });

  renderEntries(
    byId("turn-rail-list"),
    navItems,
    (item, idx) => {
      const btn = actionButton(null, () => jumpToTurn(idx), "turn-rail-item");
      btn.dataset.idx = String(idx);
      btn.replaceChildren(
        element("span", null, "turn-tick"),
        element("span", item.label || `第 ${idx + 1} 轮`, "turn-rail-label"),
      );
      return btn;
    },
    "",
  );
  updateRailVisual(Math.min(activeTurnIdx, Math.max(navItems.length - 1, 0)));
}

function renderSentEmails() {
  const stack = byId("sent-emails-container");
  stack.hidden = true;
  stack.replaceChildren();
}

function isRecordProcessing(record) {
  if (!record) return false;
  if (record.status === "running") return true;
  return (record.turns ?? []).some(t => (
    !t.draft?.technical_answer && !(record.status === "blocked" && t.turn_index === 1)
  ));
}

function clearProcessingPoll() {
  if (processingPollTimer) {
    clearTimeout(processingPollTimer);
    processingPollTimer = null;
  }
}

function scheduleProcessingPoll(record) {
  clearProcessingPoll();
  if (!isRecordProcessing(record) || !record?.thread_id) return;
  const tid = record.thread_id;
  processingPollTimer = setTimeout(async () => {
    processingPollTimer = null;
    if (currentRecord?.thread_id !== tid) return;
    const wasProcessing = isRecordProcessing(currentRecord);
    try {
      const fresh = await getInquiry(tid);
      if (currentRecord?.thread_id !== tid) return;
      renderRecord(fresh, { keepCitation: true });
      if (!isRecordProcessing(fresh)) {
        refreshQueue().catch(() => {});
      }
    } catch {
      scheduleProcessingPoll(currentRecord);
    }
  }, 2000);
}

function renderRecord(record, { keepCitation = false, jumpToLatest = false, scrollToBottom = false } = {}) {
  const switchedThread = currentRecord?.thread_id !== record.thread_id;
  const turnChanged = switchedThread || (currentRecord?.turns?.length || 1) !== (record.turns?.length || 1);
  const wasDraftable = canDraftOutboundEmail(currentRecord);
  const becameDraftable = !switchedThread && !wasDraftable && canDraftOutboundEmail(record);
  if (switchedThread) {
    cancelBottomScrollAnimation();
    if (!keepCitation) closeCitationCard();
  }
  currentRecord = record;
  markThreadRead(record);

  byId("thread-empty").hidden = true;

  for (const button of byId("inquiry-list").querySelectorAll("[data-thread-id]")) {
    button.setAttribute("aria-current", String(button.dataset.threadId === record.thread_id));
  }

  const status = record.status || "idle";
  const blocked = status === "blocked";
  put("topbar-thread-title", record.company || record.customer_name || record.email_subject, "询盘对话");

  const rounds = record.turns?.length
    ? record.turns
    : [{
      turn_index: 1,
      customer_message: record.email_body,
      created_at: record.created_at,
      extracted: record.extracted,
      draft: record.draft,
    }];
  const timeline = buildTimelineEntries(rounds, record);

  const container = byId("turns-container");
  container.replaceChildren(
    ...timeline.map(entry => {
      if (entry.kind === "email") return buildSentEmailCard(entry.email);
      if (entry.kind === "letter") return buildQuotationLetterCard(record);
      return buildRoundElement(
        entry.round,
        record,
        entry.isLastRound,
        Boolean((streaming && entry.isLastRound) || (!entry.round.draft?.technical_answer && !(blocked && entry.round.turn_index === 1))),
      );
    }),
  );
  markActiveCitationPill();

  const noticeEl = byId("commercial-pending-notice");
  noticeEl.hidden = !blocked;
  if (blocked) {
    put("notice-text", "该询盘暂未通过自动证据核验，已暂停自动报价与发信；请按上方助手列出的「需进一步核实的信息」核实后在下方输入框补充，核验通过后将自动解锁外发邮件草稿。");
  }

  byId("quotation-letter-card").hidden = true;
  put("quotation-letter", "", "");
  byId("copy-letter-btn").disabled = true;
  put("quotation-terms-strip", "");

  renderSentEmails();
  populateReviewForm(record, {
    resetCollapsed: switchedThread || becameDraftable,
    turnChanged: turnChanged || becameDraftable,
  });
  byId("floating-dock").hidden = !record.thread_id || streaming;
  byId("submit-followup-btn").disabled = streaming || followingUp;

  const shouldScrollBottom = (switchedThread || scrollToBottom) && !jumpToLatest;
  if (shouldScrollBottom) {
    activeTurnIdx = Math.max(timeline.length - 1, 0);
  }
  rebuildTurnRail(timeline, record);
  if (jumpToLatest && navItems.length) {
    jumpToTurn(timeline.length - 1);
  } else if (shouldScrollBottom) {
    scrollThreadToBottom(record.thread_id);
  } else {
    syncScrollBottomButton();
  }
  scheduleProcessingPoll(record);
}

async function refreshHealth() {
  const health = await getHealth();
  llmAvailable = Boolean(health.llm_configured);
  return health;
}

function sortRecords(records) {
  const sorted = [...records];
  sorted.sort((a, b) => {
    const stampA = a.updated_at || a.created_at || "";
    const stampB = b.updated_at || b.created_at || "";
    const cmp = stampA.localeCompare(stampB);
    return sortOrder === "asc" ? cmp : -cmp;
  });
  return sorted;
}

function formatRecentTime(isoString) {
  if (!isoString) return "";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const isToday = (
    date.getFullYear() === now.getFullYear()
    && date.getMonth() === now.getMonth()
    && date.getDate() === now.getDate()
  );
  if (isToday) {
    const hh = String(date.getHours()).padStart(2, "0");
    const mm = String(date.getMinutes()).padStart(2, "0");
    return `${hh}:${mm}`;
  }
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  if (date.getFullYear() === now.getFullYear()) {
    return `${m}-${d}`;
  }
  return `${date.getFullYear()}-${m}-${d}`;
}

function svgIcon(width, height, paths, className = "", strokeWidth = 2) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(width));
  svg.setAttribute("height", String(height));
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", String(strokeWidth));
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  if (className) svg.setAttribute("class", className);
  for (const [tag, attrs] of paths) {
    const node = document.createElementNS(ns, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v));
    svg.append(node);
  }
  return svg;
}

function closeFolderAssignMenu() {
  const menu = byId("folder-assign-menu");
  if (menu) {
    menu.hidden = true;
    menu.replaceChildren();
  }
  assignMenuThreadId = null;
  for (const btn of byId("inquiry-list")?.querySelectorAll(".conv-folder-btn[aria-expanded='true']") ?? []) {
    btn.setAttribute("aria-expanded", "false");
  }
}

function openNewFolderCreator(assignThreadId = null) {
  const form = byId("new-folder-form");
  const input = byId("new-folder-input");
  const trigger = byId("new-folder-btn");
  if (!form || !input) return;
  pendingAssignNewFolderThreadId = assignThreadId;
  form.hidden = false;
  trigger?.classList.add("active");
  input.setCustomValidity("");
  input.value = "";
  requestAnimationFrame(() => input.focus());
}

function closeNewFolderCreator() {
  const form = byId("new-folder-form");
  const input = byId("new-folder-input");
  const trigger = byId("new-folder-btn");
  pendingAssignNewFolderThreadId = null;
  if (input) {
    input.setCustomValidity("");
    input.value = "";
  }
  if (form) form.hidden = true;
  trigger?.classList.remove("active");
}

async function moveInquiryToFolder(threadId, folderId) {
  closeFolderAssignMenu();
  const updated = await assignInquiryFolder(threadId, folderId);
  latestQueueRecords = latestQueueRecords.map(item => (
    item.thread_id === threadId ? { ...item, folder_id: updated.folder_id } : item
  ));
  if (currentRecord?.thread_id === threadId) {
    currentRecord = { ...currentRecord, folder_id: updated.folder_id };
  }
  if (updated.folder_id) {
    collapsedFolders.delete(updated.folder_id);
  } else {
    collapsedFolders.delete(UNGROUPED_COLLAPSE_ID);
  }
  saveCollapsedFolders();
  renderQueueItems(latestQueueRecords);
}

function openFolderAssignMenu(record, anchorEl) {
  const menu = byId("folder-assign-menu");
  if (!menu || !record?.thread_id) return;
  if (assignMenuThreadId === record.thread_id && !menu.hidden) {
    closeFolderAssignMenu();
    return;
  }
  closeFolderAssignMenu();
  assignMenuThreadId = record.thread_id;
  anchorEl.setAttribute("aria-expanded", "true");

  menu.replaceChildren();
  menu.append(element("div", "移动到文件夹", "folder-menu-title"));

  const validIds = new Set(folders.map(f => f.folder_id));
  const currentFolderId = record.folder_id && validIds.has(record.folder_id) ? record.folder_id : null;

  for (const folder of folders) {
    const isCurrent = currentFolderId === folder.folder_id;
    const item = actionButton(null, () => {
      moveInquiryToFolder(record.thread_id, folder.folder_id).catch(reportError);
    }, `folder-menu-item${isCurrent ? " active" : ""}`);
    item.setAttribute("role", "menuitem");
    item.append(element("span", folder.name, "folder-menu-item-label"));
    if (isCurrent) item.append(element("span", "✓", "folder-menu-check"));
    menu.append(item);
  }

  if (currentFolderId !== null) {
    const unassignBtn = actionButton(null, () => {
      moveInquiryToFolder(record.thread_id, null).catch(reportError);
    }, "folder-menu-item");
    unassignBtn.setAttribute("role", "menuitem");
    unassignBtn.append(element("span", "移出文件夹（未分组）", "folder-menu-item-label"));
    menu.append(unassignBtn);
  }

  if (folders.length) {
    menu.append(element("div", null, "folder-menu-divider"));
  }

  const createAndAssignBtn = actionButton(null, () => {
    const tid = record.thread_id;
    closeFolderAssignMenu();
    openNewFolderCreator(tid);
  }, "folder-menu-item");
  createAndAssignBtn.setAttribute("role", "menuitem");
  createAndAssignBtn.append(element("span", "+ 新建文件夹并移入", "folder-menu-item-label"));
  menu.append(createAndAssignBtn);

  menu.hidden = false;
  const anchorRect = anchorEl.getBoundingClientRect();
  const menuRect = menu.getBoundingClientRect();
  const left = Math.min(
    window.innerWidth - menuRect.width - 10,
    Math.max(10, anchorRect.right - menuRect.width + 8),
  );
  const fitsBelow = anchorRect.bottom + 6 + menuRect.height <= window.innerHeight - 10;
  const top = fitsBelow
    ? anchorRect.bottom + 6
    : Math.max(10, anchorRect.top - menuRect.height - 6);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

function buildConvItem(record) {
  const item = element("div", null, "conv-item");
  item.setAttribute("role", "button");
  item.tabIndex = 0;
  item.draggable = true;
  item.dataset.threadId = record.thread_id;
  item.setAttribute("aria-current", String(currentRecord?.thread_id === record.thread_id));

  item.addEventListener("click", event => {
    if (event.target.closest(".conv-folder-btn")) return;
    selectInquiry(record.thread_id).catch(reportError);
  });
  item.addEventListener("keydown", event => {
    if (event.target !== item) return;
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      selectInquiry(record.thread_id).catch(reportError);
    }
  });
  item.addEventListener("dragstart", event => {
    draggedThreadId = record.thread_id;
    item.classList.add("dragging");
    closeFolderAssignMenu();
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = "move";
      event.dataTransfer.setData("text/plain", record.thread_id);
    }
  });
  item.addEventListener("dragend", () => {
    draggedThreadId = null;
    item.classList.remove("dragging");
    for (const el of byId("inquiry-list")?.querySelectorAll(".folder-group.drag-over") ?? []) {
      el.classList.remove("drag-over");
    }
  });

  const top = element("div", null, "conv-top");
  const dot = element("span", null, "status-dot");
  dot.dataset.status = record.status;
  dot.title = userStatusLabel(record.status, record);
  const companyTitle = element("span", record.company || record.customer_name || "B2B 客户", "conv-subject");
  top.append(dot, companyTitle);
  if (isUnreadRecord(record)) {
    const unreadDot = element("span", null, "conv-unread-dot");
    unreadDot.title = "未读新消息";
    unreadDot.setAttribute("aria-label", "未读新消息");
    top.append(unreadDot);
  }

  const folderBtn = actionButton(null, event => {
    event.stopPropagation();
    openFolderAssignMenu(record, folderBtn);
  }, "conv-folder-btn");
  folderBtn.title = "移动到文件夹";
  folderBtn.setAttribute("aria-label", "移动到文件夹");
  folderBtn.setAttribute("aria-haspopup", "menu");
  folderBtn.setAttribute("aria-expanded", String(assignMenuThreadId === record.thread_id));
  folderBtn.append(svgIcon(13, 13, [
    ["path", { d: "M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" }],
  ], "", 1.9));
  top.append(folderBtn);

  const meta = element("div", null, "conv-meta");
  const subjectSub = element("span", record.email_subject || record.thread_id, "conv-company");
  const timeLabel = element("span", formatRecentTime(record.updated_at || record.created_at), "conv-time");
  timeLabel.title = userStatusLabel(record.status, record);
  meta.append(subjectSub, timeLabel);

  item.append(top, meta);
  return item;
}

function buildFolderGroup({ folder, items, isUngrouped }) {
  const collapseKey = isUngrouped ? UNGROUPED_COLLAPSE_ID : folder.folder_id;
  const collapsed = collapsedFolders.has(collapseKey);
  const group = element("section", null, `folder-group${collapsed ? " collapsed" : ""}${isUngrouped ? " is-ungrouped" : ""}`);
  if (!isUngrouped) group.dataset.folderId = folder.folder_id;

  const head = element("div", null, "folder-head");
  const isEditing = !isUngrouped && editingFolderId === folder.folder_id;

  if (isEditing) {
    const renameInput = document.createElement("input");
    renameInput.type = "text";
    renameInput.className = "folder-rename-input";
    renameInput.maxLength = 40;
    renameInput.value = folder.name;
    let settled = false;
    const commitRename = async save => {
      if (settled) return;
      settled = true;
      const nextName = renameInput.value.trim();
      editingFolderId = null;
      if (save && nextName && nextName !== folder.name) {
        try {
          const updated = await renameFolder(folder.folder_id, nextName);
          folders = folders.map(f => (f.folder_id === folder.folder_id ? updated : f));
        } catch (err) {
          reportError(err);
        }
      }
      renderQueueItems(latestQueueRecords);
    };
    renameInput.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        commitRename(true);
      } else if (event.key === "Escape") {
        event.preventDefault();
        commitRename(false);
      }
    });
    renameInput.addEventListener("blur", () => commitRename(true));
    head.append(renameInput);
    requestAnimationFrame(() => {
      renameInput.focus();
      renameInput.select();
    });
  } else {
    const toggle = actionButton(null, () => {
      pendingDeleteFolderId = null;
      if (collapsedFolders.has(collapseKey)) {
        collapsedFolders.delete(collapseKey);
      } else {
        collapsedFolders.add(collapseKey);
      }
      saveCollapsedFolders();
      renderQueueItems(latestQueueRecords);
    }, "folder-toggle");
    toggle.setAttribute("aria-expanded", String(!collapsed));
    toggle.append(
      svgIcon(12, 12, [["polyline", { points: "6 9 12 15 18 9" }]], "folder-chevron", 2.2),
      svgIcon(13, 13, [
        ["path", { d: "M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z" }],
      ], "folder-icon", 1.9),
      element("span", folder.name, "folder-name"),
    );
    if (collapsed && items.some(isUnreadRecord)) {
      const unreadDot = element("span", null, "folder-unread-dot");
      unreadDot.title = "文件夹内有未读消息";
      toggle.append(unreadDot);
    }
    toggle.append(element("span", String(items.length), "folder-count"));
    head.append(toggle);

    if (!isUngrouped) {
      const confirmingDelete = pendingDeleteFolderId === folder.folder_id;
      const actions = element("div", null, `folder-actions${confirmingDelete ? " confirming" : ""}`);
      if (confirmingDelete) {
        const confirmBtn = actionButton("确认删除", async event => {
          event.stopPropagation();
          pendingDeleteFolderId = null;
          try {
            await deleteFolder(folder.folder_id);
            folders = folders.filter(f => f.folder_id !== folder.folder_id);
            collapsedFolders.delete(folder.folder_id);
            saveCollapsedFolders();
            latestQueueRecords = latestQueueRecords.map(r => (
              r.folder_id === folder.folder_id ? { ...r, folder_id: null } : r
            ));
            if (currentRecord?.folder_id === folder.folder_id) {
              currentRecord = { ...currentRecord, folder_id: null };
            }
            renderQueueItems(latestQueueRecords);
          } catch (err) {
            reportError(err);
          }
        }, "folder-delete-confirm");
        actions.append(confirmBtn);
      } else {
        const renameBtn = actionButton(null, event => {
          event.stopPropagation();
          pendingDeleteFolderId = null;
          editingFolderId = folder.folder_id;
          renderQueueItems(latestQueueRecords);
        }, "folder-action-btn");
        renameBtn.title = "重命名文件夹";
        renameBtn.setAttribute("aria-label", "重命名文件夹");
        renameBtn.append(svgIcon(12, 12, [
          ["path", { d: "M12 20h9" }],
          ["path", { d: "M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z" }],
        ], "", 2));

        const deleteBtn = actionButton(null, event => {
          event.stopPropagation();
          pendingDeleteFolderId = folder.folder_id;
          renderQueueItems(latestQueueRecords);
        }, "folder-action-btn delete");
        deleteBtn.title = "删除文件夹";
        deleteBtn.setAttribute("aria-label", "删除文件夹");
        deleteBtn.append(svgIcon(12, 12, [
          ["polyline", { points: "3 6 5 6 21 6" }],
          ["path", { d: "M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" }],
          ["path", { d: "M10 11v6" }],
          ["path", { d: "M14 11v6" }],
        ], "", 2));
        actions.append(renameBtn, deleteBtn);
      }
      head.append(actions);
    }
  }

  const itemsWrap = element("div", null, "folder-items");
  if (items.length) {
    itemsWrap.append(...items.map(buildConvItem));
  } else {
    itemsWrap.append(element("div", isUngrouped ? "暂无未分组询盘" : "拖拽对话到此处分组", "folder-empty"));
  }

  const targetFolderId = isUngrouped ? null : folder.folder_id;
  group.addEventListener("dragover", event => {
    const tid = draggedThreadId || event.dataTransfer?.getData("text/plain");
    if (!tid) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
    group.classList.add("drag-over");
  });
  group.addEventListener("dragleave", event => {
    if (!group.contains(event.relatedTarget)) {
      group.classList.remove("drag-over");
    }
  });
  group.addEventListener("drop", event => {
    group.classList.remove("drag-over");
    const tid = draggedThreadId || event.dataTransfer?.getData("text/plain");
    draggedThreadId = null;
    if (!tid) return;
    event.preventDefault();
    const rec = latestQueueRecords.find(r => r.thread_id === tid);
    const validIds = new Set(folders.map(f => f.folder_id));
    const currentFolderId = rec?.folder_id && validIds.has(rec.folder_id) ? rec.folder_id : null;
    if (currentFolderId === targetFolderId) return;
    moveInquiryToFolder(tid, targetFolderId).catch(reportError);
  });

  group.append(head, itemsWrap);
  return group;
}

function renderQueueItems(records) {
  put("inquiry-count", String(records.length));
  const ordered = sortRecords(records);
  const listEl = byId("inquiry-list");
  if (!listEl) return ordered;

  if (!folders.length) {
    renderEntries(
      listEl,
      ordered,
      buildConvItem,
      "当前筛选下暂无询盘",
    );
    return ordered;
  }

  const validIds = new Set(folders.map(f => f.folder_id));
  const buckets = new Map(folders.map(f => [f.folder_id, []]));
  const ungrouped = [];
  for (const record of ordered) {
    if (record.folder_id && validIds.has(record.folder_id)) {
      buckets.get(record.folder_id).push(record);
    } else {
      ungrouped.push(record);
    }
  }

  const nodes = folders.map(folder => buildFolderGroup({
    folder,
    items: buckets.get(folder.folder_id) || [],
    isUngrouped: false,
  }));
  nodes.push(buildFolderGroup({
    folder: { folder_id: null, name: "未分组" },
    items: ungrouped,
    isUngrouped: true,
  }));
  listEl.replaceChildren(...nodes);
  return ordered;
}

async function refreshQueue(selectFirstIfEmpty = false) {
  const version = ++queueVersion;
  const [records, fetchedFolders] = await Promise.all([
    getInquiries(filter),
    getFolders().catch(() => folders),
  ]);
  if (version !== queueVersion) return records;
  folders = fetchedFolders;
  latestQueueRecords = records;

  let preferred = null;
  if (selectFirstIfEmpty && !currentRecord && records.length) {
    const orderedPreview = sortRecords(records);
    preferred = orderedPreview.find(r => r.status === "pending_review") || orderedPreview[0];
    if (preferred?.folder_id) {
      collapsedFolders.delete(preferred.folder_id);
      saveCollapsedFolders();
    }
  }

  const ordered = renderQueueItems(records);

  if (preferred) {
    renderRecord(preferred);
  } else if (!ordered.length && !currentRecord) {
    byId("thread-empty").hidden = false;
    byId("turns-container").replaceChildren();
    navItems = [];
    updateRailVisual(0);
  }
  return ordered;
}

async function selectInquiry(id) {
  if (streaming) return;
  const version = ++selectionVersion;
  const record = await getInquiry(id);
  if (version === selectionVersion) renderRecord(record, { scrollToBottom: true });
}

export function initializeApp() {
  const generateBtn = byId("generate-draft-btn");
  const dockToggleBtn = byId("dock-toggle-btn");
  const floatingDock = byId("floating-dock");
  generateBtn?.addEventListener("click", () => {
    if (!currentRecord) return;
    if (dockTrayCollapsed && hasActiveDraftContent(currentRecord)) {
      setDockTrayCollapsed(false);
      return;
    }
    loadOutboundEmailDraft(currentRecord);
  });
  dockToggleBtn?.addEventListener("click", () => {
    setDockTrayCollapsed(!dockTrayCollapsed);
  });
  byId("scroll-bottom-btn")?.addEventListener("click", () => {
    animateScrollToBottom();
  });
  if (typeof ResizeObserver === "function" && floatingDock) {
    new ResizeObserver(syncDockClearance).observe(floatingDock);
    syncDockClearance();
  }

  threadScroll.addEventListener("wheel", cancelBottomScrollAnimation, { passive: true });
  threadScroll.addEventListener("touchstart", cancelBottomScrollAnimation, { passive: true });
  threadScroll.addEventListener("scroll", () => {
    syncScrollBottomButton();
    if (!navItems.length) return;
    if (threadScroll.scrollTop + threadScroll.clientHeight >= threadScroll.scrollHeight - 8) {
      if (activeTurnIdx !== navItems.length - 1) updateRailVisual(navItems.length - 1);
      return;
    }
    const scrollTop = threadScroll.getBoundingClientRect().top + 80;
    let closest = 0;
    let bestDist = Infinity;
    navItems.forEach((item, idx) => {
      const el = byId(item.targetId);
      if (!el || el.hidden) return;
      const dist = Math.abs(el.getBoundingClientRect().top - scrollTop);
      if (dist < bestDist) {
        bestDist = dist;
        closest = idx;
      }
    });
    if (closest !== activeTurnIdx) updateRailVisual(closest);
  }, { passive: true });

  const filterDrawer = byId("liquid-filter-drawer");
  const filterTrigger = byId("filter-trigger-btn");
  const filterTrack = byId("inquiry-filters");
  const liquidThumb = byId("liquid-glass-thumb");
  const sortTimeBtn = byId("sort-time-btn");
  const newFolderBtn = byId("new-folder-btn");
  const newFolderForm = byId("new-folder-form");
  const newFolderInput = byId("new-folder-input");
  const cancelNewFolderBtn = byId("cancel-new-folder-btn");
  const folderAssignMenu = byId("folder-assign-menu");

  newFolderBtn?.addEventListener("click", () => {
    if (newFolderForm?.hidden) {
      openNewFolderCreator();
    } else {
      closeNewFolderCreator();
    }
  });
  cancelNewFolderBtn?.addEventListener("click", closeNewFolderCreator);
  newFolderInput?.addEventListener("input", () => newFolderInput.setCustomValidity(""));
  newFolderInput?.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      event.preventDefault();
      closeNewFolderCreator();
    }
  });
  newFolderForm?.addEventListener("submit", async event => {
    event.preventDefault();
    const rawName = newFolderInput?.value.trim() || "";
    if (!rawName) {
      newFolderInput?.focus();
      return;
    }
    const targetThreadId = pendingAssignNewFolderThreadId;
    try {
      const created = await createFolder(rawName);
      folders = [...folders, created];
      collapsedFolders.delete(created.folder_id);
      saveCollapsedFolders();
      closeNewFolderCreator();
      if (targetThreadId) {
        await moveInquiryToFolder(targetThreadId, created.folder_id);
      } else {
        renderQueueItems(latestQueueRecords);
      }
    } catch (error) {
      if (newFolderInput) {
        newFolderInput.setCustomValidity(error?.message || "创建文件夹失败");
        newFolderInput.reportValidity();
      } else {
        reportError(error);
      }
    }
  });

  byId("inquiry-list")?.addEventListener("scroll", () => {
    if (assignMenuThreadId) closeFolderAssignMenu();
  }, { passive: true });

  const activeFilterButton = () => filterTrack.querySelector("[data-filter].active");

  function moveLiquidThumb(targetBtn) {
    if (!targetBtn || !liquidThumb) return;
    liquidThumb.style.width = `${targetBtn.offsetWidth}px`;
    liquidThumb.style.height = `${targetBtn.offsetHeight}px`;
    liquidThumb.style.transform = `translate(${targetBtn.offsetLeft}px, ${targetBtn.offsetTop}px)`;
    liquidThumb.style.opacity = "1";
  }

  function setFilterDrawer(open) {
    filterDrawerOpen = open;
    filterDrawer.classList.toggle("open", open);
    filterDrawer.setAttribute("aria-hidden", String(!open));
    filterTrigger.classList.toggle("open", open);
    filterTrigger.setAttribute("aria-expanded", String(open));
    if (open) {
      requestAnimationFrame(() => moveLiquidThumb(activeFilterButton()));
    }
  }

  filterTrigger.addEventListener("click", () => {
    setFilterDrawer(!filterDrawerOpen);
  });

  document.addEventListener("click", event => {
    if (
      !citationPanel.hidden
      && !citationPanel.contains(event.target)
      && !event.target.closest(".inline-cite-link")
    ) {
      closeCitationCard();
    }
    if (
      filterDrawerOpen
      && !filterDrawer.contains(event.target)
      && !filterTrigger.contains(event.target)
    ) {
      setFilterDrawer(false);
    }
    if (
      assignMenuThreadId
      && folderAssignMenu
      && !folderAssignMenu.contains(event.target)
      && !event.target.closest(".conv-folder-btn")
    ) {
      closeFolderAssignMenu();
    }
    if (pendingDeleteFolderId && !event.target.closest(".folder-actions")) {
      pendingDeleteFolderId = null;
      renderQueueItems(latestQueueRecords);
    }
  });

  document.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      if (!citationPanel.hidden) closeCitationCard();
      if (filterDrawerOpen) setFilterDrawer(false);
      if (assignMenuThreadId) closeFolderAssignMenu();
      if (pendingDeleteFolderId) {
        pendingDeleteFolderId = null;
        renderQueueItems(latestQueueRecords);
      }
    }
  });

  for (const btn of filterTrack.querySelectorAll("[data-filter]")) {
    btn.addEventListener("pointerenter", () => moveLiquidThumb(btn));
  }
  filterTrack.addEventListener("pointerleave", () => moveLiquidThumb(activeFilterButton()));
  window.addEventListener("resize", () => {
    if (filterDrawerOpen) moveLiquidThumb(activeFilterButton());
    syncScrollBottomButton();
  });

  filterTrack.addEventListener("click", event => {
    const button = event.target.closest("[data-filter]");
    if (!button) return;
    filter = button.dataset.filter;
    for (const control of filterTrack.querySelectorAll("[data-filter]")) {
      const active = control === button;
      control.classList.toggle("active", active);
      control.setAttribute("aria-pressed", String(active));
    }
    put("filter-trigger-label", button.textContent.trim(), "全部");
    moveLiquidThumb(button);
    refreshQueue().catch(reportError);
  });

  sortTimeBtn.addEventListener("click", () => {
    sortOrder = sortOrder === "desc" ? "asc" : "desc";
    sortTimeBtn.dataset.order = sortOrder;
    sortTimeBtn.title = sortOrder === "desc" ? "时间排序：最新优先" : "时间排序：最早优先";
    renderQueueItems(latestQueueRecords);
  });

  const msgInput = followupForm.elements.namedItem("message");
  msgInput.addEventListener("input", () => {
    msgInput.style.height = "auto";
    msgInput.style.height = `${Math.min(msgInput.scrollHeight, 140)}px`;
  });
  msgInput.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      followupForm.requestSubmit();
    }
  });

  followupForm.addEventListener("submit", async event => {
    event.preventDefault();
    const record = currentRecord;
    if (!record?.thread_id || streaming || followingUp) return;
    const message = msgInput.value.trim();
    if (!message) return;
    followingUp = true;
    byId("submit-followup-btn").disabled = true;
    try {
      const updated = await submitFollowUp(record.thread_id, {
        message,
        use_llm: llmAvailable,
        sender: "sales",
      });
      msgInput.value = "";
      msgInput.style.height = "auto";
      if (currentRecord?.thread_id === record.thread_id) {
        renderRecord(updated, { keepCitation: false, jumpToLatest: true });
      }
      await refreshQueue();
    } catch (error) {
      reportError(error);
    } finally {
      followingUp = false;
      byId("submit-followup-btn").disabled = false;
    }
  });

  const copyDraftBtn = byId("copy-draft-btn");
  const draftSubjectInput = emailDraftForm?.elements.namedItem("subject");
  const draftBodyInput = emailDraftForm?.elements.namedItem("body");
  const clearResolvedPlaceholderError = () => {
    const banner = byId("draft-error-banner");
    if (!banner || banner.hidden || !banner.textContent.includes("请先替换草稿中的待填项")) return;
    const leftover = findUnfilledPlaceholders(`${draftSubjectInput?.value || ""}\n${draftBodyInput?.value || ""}`);
    if (!leftover.length) setDraftError("");
  };
  draftSubjectInput?.addEventListener("input", clearResolvedPlaceholderError);
  draftBodyInput?.addEventListener("input", () => {
    syncDraftActionButtons();
    clearResolvedPlaceholderError();
  });
  copyDraftBtn?.addEventListener("click", async () => {
    if (!emailDraftForm) return;
    const fields = new FormData(emailDraftForm);
    const sender = String(fields.get("sender") || "").trim();
    const recipient = String(fields.get("recipient") || "").trim();
    const subject = String(fields.get("subject") || "").trim();
    const body = String(fields.get("body") || "").trim();
    const fullDraft = recipient && subject
      ? `${sender ? `From: ${sender}\n` : ""}To: ${recipient}\nSubject: ${subject}\n\n${body}`
      : body;
    if (!fullDraft) return;
    try {
      await navigator.clipboard.writeText(fullDraft);
      copyDraftBtn.textContent = "已复制 ✓";
      setTimeout(() => { copyDraftBtn.textContent = "复制草稿"; }, 1800);
    } catch (error) {
      reportError(error);
    }
  });

  emailDraftForm?.addEventListener("submit", async event => {
    event.preventDefault();
    const record = currentRecord;
    if (!record?.thread_id || streaming || sendingEmail) return;
    const fields = new FormData(emailDraftForm);
    const sender = String(fields.get("sender") || DEFAULT_SENDER).trim();
    const recipient = String(fields.get("recipient") || "").trim();
    const subject = String(fields.get("subject") || "").trim();
    const body = String(fields.get("body") || "").trim();
    if (!recipient || !subject || !body) return;
    const unfilled = findUnfilledPlaceholders(`${subject}\n${body}`);
    if (unfilled.length) {
      setDraftError(`发送前请先替换草稿中的待填项：${unfilled.join("、")}`);
      if (!focusFirstPlaceholder(emailDraftForm.elements.namedItem("subject"))) {
        focusFirstPlaceholder(emailDraftForm.elements.namedItem("body"));
      }
      return;
    }
    setDraftError("");
    sendingEmail = true;
    emailDraftForm.querySelector("fieldset")?.setAttribute("disabled", "");
    syncDraftActionButtons();
    try {
      const updated = await sendSimulatedEmail(record.thread_id, {
        sender,
        recipient,
        subject,
        body,
        email_type: "auto",
      });
      if (currentRecord?.thread_id === record.thread_id) {
        renderRecord(updated, { keepCitation: true });
        setDockTrayCollapsed(true);
        const sentId = updated.sent_emails?.at(-1)?.email_id;
        byId(sentId ? `sent-email-${sentId}` : "turns-container")?.scrollIntoView({ behavior: "smooth", block: "center" });
      }
      await refreshQueue();
    } catch (error) {
      reportError(error);
    } finally {
      sendingEmail = false;
      populateReviewForm(currentRecord || record);
    }
  });

  const copyBtn = byId("copy-letter-btn");
  copyBtn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(byId("quotation-letter").textContent.trim());
      copyBtn.textContent = "已复制 ✓";
      setTimeout(() => { copyBtn.textContent = "复制邮件全文"; }, 1800);
    } catch (error) {
      reportError(error);
    }
  });

  initAuthGate({
    onAuthenticated: () => {
      refreshHealth().catch(() => {});
      refreshQueue(true).catch(reportError);
    },
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeApp, { once: true });
} else {
  initializeApp();
}
