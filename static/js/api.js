let unauthorizedHandler = null;

export function setUnauthorizedHandler(fn) {
  unauthorizedHandler = typeof fn === "function" ? fn : null;
}

async function request(path, payload, method) {
  const resolvedMethod = method || (payload === undefined ? "GET" : "POST");
  const options = {
    method: resolvedMethod,
    credentials: "same-origin",
    ...(payload !== undefined ? {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    } : {}),
  };
  const response = await fetch("/api" + path, options);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const msg = typeof detail === "string" ? detail :
      Array.isArray(detail) ? detail.map(item => item.msg).join("；") :
      `请求失败（${response.status}）`;
    if (response.status === 401 && !path.startsWith("/auth/") && unauthorizedHandler) {
      unauthorizedHandler(msg);
    }
    const err = new Error(msg);
    err.status = response.status;
    throw err;
  }
  return response;
}

const json = async (path, payload, method) => (await request(path, payload, method)).json();
const inquiryPath = id => "/inquiries/" + encodeURIComponent(id);

export const getAuthStatus = () => json("/auth/me");
export const loginWithPasscode = code => json("/auth/login", { code }, "POST");
export const logoutDemo = () => json("/auth/logout", {}, "POST");

export const getHealth = () => json("/health");
export const getPresets = () => json("/presets");
export const getInquiries = status => json("/inquiries" +
  (status && status !== "all" ? "?" + new URLSearchParams({ status }) : ""));
export const getFolders = () => json("/folders");
export const createFolder = name => json("/folders", { name }, "POST");
export const renameFolder = (folderId, name) => json(`/folders/${encodeURIComponent(folderId)}`, { name }, "PATCH");
export const deleteFolder = folderId => json(`/folders/${encodeURIComponent(folderId)}`, undefined, "DELETE");
export const assignInquiryFolder = (threadId, folderId) => json(`${inquiryPath(threadId)}/folder`, { folder_id: folderId ?? null }, "PATCH");
export const getInquiry = id => json(inquiryPath(id));
export const createInquiry = payload => json("/inquiries", payload);
export const submitReview = (id, payload) => json(inquiryPath(id) + "/review", payload);
export const submitFollowUp = (id, payload) => json(inquiryPath(id) + "/followup", payload);
export const sendSimulatedEmail = (id, payload) => json(inquiryPath(id) + "/send-email", payload);
export const draftOutboundEmail = (id, payload) => json(inquiryPath(id) + "/draft-email", payload);
export const getKnowledgeDocs = () => json("/knowledge/docs");
export const getKnowledgeDoc = id => json("/knowledge/docs/" + encodeURIComponent(id));
export const getLatestEvals = () => json("/evals/latest");

export async function streamInquiry(payload, onEvent) {
  const response = await request("/inquiries/stream", payload);
  if (!response.body) throw new Error("响应没有可读取的事件流");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let event = "message";
  let data = [];

  async function consumeLine(line) {
    if (line === "") {
      const type = event;
      const message = data.join("\n");
      event = "message";
      data = [];
      if (message) await onEvent(type, JSON.parse(message));
      return;
    }
    const colon = line.indexOf(":");
    const field = colon < 0 ? line : line.slice(0, colon);
    const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
    if (field === "event") event = value || "message";
    if (field === "data") data.push(value);
  }

  let ended = false;
  try {
    while (!ended) {
      const { value, done } = await reader.read();
      ended = done;
      buffer += decoder.decode(value, { stream: !done });
      let start = 0;
      for (let i = 0; i < buffer.length; i += 1) {
        const char = buffer[i];
        if (char !== "\r" && char !== "\n") continue;
        if (char === "\r" && i === buffer.length - 1 && !done) break;
        await consumeLine(buffer.slice(start, i));
        if (char === "\r" && buffer[i + 1] === "\n") i += 1;
        start = i + 1;
      }
      buffer = buffer.slice(start);
    }
    if (buffer) await consumeLine(buffer);
    await consumeLine("");
  } finally {
    if (!ended) await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}
