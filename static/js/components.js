export function displayValue(value, fallback = "—") {
  if (value == null || value === "") return fallback;
  if (Array.isArray(value)) {
    return value.map(item => displayValue(item, "")).filter(Boolean).join("、") || fallback;
  }
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "object") {
    return Object.entries(value)
      .map(([key, item]) => `${key}: ${displayValue(item)}`)
      .join("\n") || fallback;
  }
  return String(value);
}

export function element(tag, value, className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value != null) node.textContent = displayValue(value, "");
  return node;
}

export function actionButton(label, onClick, className) {
  const button = element("button", label, className);
  button.type = "button";
  button.addEventListener("click", onClick);
  return button;
}

export function statusLabel(status) {
  return ({
    idle: "未选择",
    pending_review: "待核价",
    approved: "已签发",
    rejected: "已拒绝",
    blocked: "已拦截",
    running: "运行中",
    completed: "已完成",
    failed: "已拦截",
    warning: "含告警",
    interrupted: "待审批",
  })[status] ?? displayValue(status);
}

export function renderEntries(container, items, build, emptyText) {
  if (!container) return;
  container.replaceChildren(
    ...(items?.length ? items.map(build) : emptyText ? [element("div", emptyText, "empty-state")] : []),
  );
}

export function renderHighlightedDocument(container, content, quote) {
  const source = String(content ?? "");
  container.style.whiteSpace = "pre-wrap";
  const words = String(quote ?? "").trim().split(/\s+/u).filter(Boolean);
  const escaped = words.map(word => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const match = escaped.length ? new RegExp(escaped.join("\\s+"), "u").exec(source) : null;
  if (!match) {
    container.replaceChildren(document.createTextNode(source));
    return;
  }
  const mark = element("mark", match[0], "kb-highlight");
  container.replaceChildren(
    document.createTextNode(source.slice(0, match.index)),
    mark,
    document.createTextNode(source.slice(match.index + match[0].length)),
  );
  requestAnimationFrame(() => {
    if (mark.isConnected) mark.scrollIntoView({ behavior: "smooth", block: "center" });
  });
}

export function renderEvalSection(listContainer, badgeEl, sectionData, emptyText) {
  if (!sectionData) {
    if (badgeEl) {
      badgeEl.textContent = "未运行";
      badgeEl.className = "badge";
    }
    renderEntries(listContainer, [], () => null, emptyText);
    return;
  }
  const total = sectionData.total ?? 0;
  const passed = sectionData.passed ?? 0;
  const pct = total ? Math.round((passed / total) * 100) : 0;
  if (badgeEl) {
    badgeEl.textContent = `${passed}/${total} (${pct}%)`;
    badgeEl.className = `badge ${passed === total ? "verified" : "danger"}`;
  }
  renderEntries(
    listContainer,
    sectionData.cases ?? [],
    item => {
      const row = element("div", null, "eval-case-row");
      const title = element("span", item.name || item.query || "测试用例");
      const state = element("span", item.passed ? "PASS" : "FAIL", `badge ${item.passed ? "verified" : "danger"}`);
      row.append(title, state);
      return row;
    },
    emptyText,
  );
}
