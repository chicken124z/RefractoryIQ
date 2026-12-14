import {
  getHealth, getPresets, getInquiries, getInquiry,
  createInquiry, submitFollowUp,
} from "./api.js?v=41";
import { initAuthGate } from "./auth-gate.js?v=1";
import { actionButton, displayValue, element, renderEntries } from "./components.js?v=37";

const byId = id => document.getElementById(id);

let selectedThreadId = null;
let sending = false;
let toastTimer = null;
let llmAvailable = true;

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
    return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  }
  const m = String(date.getMonth() + 1).padStart(2, "0");
  const d = String(date.getDate()).padStart(2, "0");
  return date.getFullYear() === now.getFullYear() ? `${m}-${d}` : `${date.getFullYear()}-${m}-${d}`;
}

function showToast(text) {
  const toast = byId("sim-toast");
  const msg = byId("sim-toast-text");
  if (!toast || !msg) return;
  msg.textContent = text;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 4500);
}

function showNewCustomerView() {
  selectedThreadId = null;
  byId("new-customer-btn").classList.add("active");
  byId("new-inquiry-view").hidden = false;
  byId("reply-thread-view").hidden = true;
  for (const btn of byId("sim-thread-list").querySelectorAll("[data-thread-id]")) {
    btn.setAttribute("aria-current", "false");
  }
}

function appendMessageBubble(container, { senderType, label, timeText, text }) {
  const row = element("div", null, "sim-msg-row");
  const bubble = element("div", null, `sim-bubble ${senderType === "customer" ? "from-customer" : "from-sales"}`);
  const meta = element("div", null, "sim-bubble-meta");
  meta.append(element("span", label));
  if (timeText) meta.append(element("span", timeText, "muted"));
  const body = element("div", text, "verbatim");
  bubble.append(meta, body);
  row.append(bubble);
  container.append(row);
}

function renderCustomerMailbox(record) {
  selectedThreadId = record.thread_id;
  byId("new-customer-btn").classList.remove("active");
  byId("new-inquiry-view").hidden = true;
  byId("reply-thread-view").hidden = false;

  for (const btn of byId("sim-thread-list").querySelectorAll("[data-thread-id]")) {
    btn.setAttribute("aria-current", String(btn.dataset.threadId === record.thread_id));
  }

  const container = byId("sim-messages");
  container.replaceChildren();

  const turns = record.turns?.length
    ? record.turns
    : [{
      turn_index: 1,
      sender: "customer",
      customer_message: record.email_body,
      created_at: record.created_at,
    }];

  const events = [];
  turns.forEach((turn, idx) => {
    const isSales = turn.turn_index > 1 && turn.sender === "sales";
    events.push({
      kind: "turn",
      isFirstTurn: turn.turn_index === 1,
      timestamp: turn.created_at || (turn.turn_index === 1 ? record.created_at : "") || "",
      order: idx,
      senderType: isSales ? "sales" : "customer",
      label: isSales ? "销售补充沟通" : `${record.customer_name || "客户"}（我方发送）`,
      timeText: formatRecentTime(turn.created_at),
      text: turn.customer_message || "",
    });
  });

  (record.sent_emails ?? []).forEach((email, idx) => {
    events.push({
      kind: "email",
      isFirstTurn: false,
      timestamp: email.sent_at || "",
      order: idx,
      senderType: "sales",
      label: email.email_type === "quotation"
        ? "收到销售报价邮件"
        : email.email_type === "technical_reply"
          ? "收到销售技术回复邮件"
          : "收到销售邮件",
      timeText: formatRecentTime(email.sent_at),
      text: `主题：${email.subject}\n\n${email.body}`,
    });
  });

  if (record.final_quotation_letter) {
    const letterTime = record.quotation_sent_at
      || (turns.length > 1 ? (turns[0].created_at || record.created_at || "") : (record.updated_at || ""));
    events.push({
      kind: "letter",
      isFirstTurn: false,
      timestamp: letterTime,
      order: 0,
      senderType: "sales",
      label: "收到正式报价函",
      timeText: formatRecentTime(letterTime),
      text: record.final_quotation_letter,
    });
  }

  events.sort((a, b) => {
    if (a.isFirstTurn !== b.isFirstTurn) return a.isFirstTurn ? -1 : 1;
    const msA = Date.parse(a.timestamp);
    const msB = Date.parse(b.timestamp);
    if (!Number.isNaN(msA) && !Number.isNaN(msB) && msA !== msB) return msA - msB;
    if (a.timestamp !== b.timestamp) return String(a.timestamp).localeCompare(String(b.timestamp));
    const kindRank = { turn: 0, email: 1, letter: 2 };
    if (kindRank[a.kind] !== kindRank[b.kind]) return kindRank[a.kind] - kindRank[b.kind];
    return a.order - b.order;
  });

  for (const item of events) {
    appendMessageBubble(container, item);
  }

  container.scrollTop = container.scrollHeight;
}

async function refreshThreads() {
  const records = await getInquiries("all");
  const sorted = [...records].sort((a, b) => (b.updated_at || b.created_at || "").localeCompare(a.updated_at || a.created_at || ""));
  byId("sim-thread-count").textContent = String(sorted.length);

  renderEntries(
    byId("sim-thread-list"),
    sorted,
    record => {
      const btn = actionButton(null, () => openThread(record.thread_id), "sim-thread-item");
      btn.replaceChildren();
      const title = element("div", record.company || record.customer_name || "B2B 客户", "sim-item-title");
      const meta = element("div", null, "sim-item-meta");
      meta.append(
        element("span", record.email_subject || record.thread_id, "sim-item-sub"),
        element("span", formatRecentTime(record.updated_at || record.created_at), "sim-item-time"),
      );
      btn.append(title, meta);
      btn.dataset.threadId = record.thread_id;
      btn.setAttribute("aria-current", String(selectedThreadId === record.thread_id));
      return btn;
    },
    "暂无已有客户对话",
  );
  return sorted;
}

async function openThread(threadId) {
  const record = await getInquiry(threadId);
  renderCustomerMailbox(record);
}

async function loadPresets() {
  const presets = await getPresets();
  const form = byId("new-inquiry-form");
  renderEntries(
    byId("sim-preset-pills"),
    presets,
    preset => actionButton(preset.title, () => {
      form.elements.namedItem("customer_name").value = preset.customer_name || "";
      form.elements.namedItem("company").value = preset.company || "";
      form.elements.namedItem("email_subject").value = preset.email_subject || "";
      form.elements.namedItem("email_body").value = preset.email_body || "";
    }, "preset-pill"),
    "",
  );
}

function initializeSimulator() {
  const newInquiryForm = byId("new-inquiry-form");
  const simReplyForm = byId("sim-reply-form");
  const replyInput = simReplyForm.elements.namedItem("message");

  byId("new-customer-btn").addEventListener("click", showNewCustomerView);

  newInquiryForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (sending) return;
    const fields = new FormData(newInquiryForm);
    const payload = {
      customer_name: String(fields.get("customer_name") || "").trim(),
      company: String(fields.get("company") || "").trim(),
      email_subject: String(fields.get("email_subject") || "").trim(),
      email_body: String(fields.get("email_body") || "").trim(),
      use_llm: llmAvailable,
      simulate_guardrail_fault: false,
      async_process: true,
    };
    if (!payload.customer_name || !payload.email_subject || !payload.email_body) return;
    sending = true;
    byId("submit-new-inquiry-btn").disabled = true;
    byId("new-inquiry-status").textContent = "正在发送并触发工作流…";
    try {
      const created = await createInquiry(payload);
      newInquiryForm.reset();
      byId("new-inquiry-status").textContent = "";
      await refreshThreads();
      renderCustomerMailbox(created);
      showToast(`已以 ${created.customer_name} 身份发送新询盘`);
    } catch (error) {
      byId("new-inquiry-status").textContent = error.message || "发送失败";
    } finally {
      sending = false;
      byId("submit-new-inquiry-btn").disabled = false;
    }
  });

  replyInput.addEventListener("input", () => {
    replyInput.style.height = "auto";
    replyInput.style.height = `${Math.min(replyInput.scrollHeight, 140)}px`;
  });
  replyInput.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      simReplyForm.requestSubmit();
    }
  });

  simReplyForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (!selectedThreadId || sending) return;
    const message = replyInput.value.trim();
    if (!message) return;
    sending = true;
    byId("submit-sim-reply-btn").disabled = true;
    try {
      const updated = await submitFollowUp(selectedThreadId, {
        message,
        use_llm: llmAvailable,
        sender: "customer",
        async_process: true,
      });
      replyInput.value = "";
      replyInput.style.height = "auto";
      renderCustomerMailbox(updated);
      await refreshThreads();
      showToast(`已以 ${updated.customer_name || "客户"} 身份发出新消息`);
    } catch (error) {
      showToast(error.message || "发送失败");
    } finally {
      sending = false;
      byId("submit-sim-reply-btn").disabled = false;
    }
  });

  showNewCustomerView();
  initAuthGate({
    onAuthenticated: () => {
      getHealth().then(health => { llmAvailable = Boolean(health.llm_configured); }).catch(() => {});
      loadPresets().catch(() => {});
      refreshThreads().catch(() => {});
    },
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeSimulator, { once: true });
} else {
  initializeSimulator();
}
