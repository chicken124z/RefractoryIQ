import {
  getAuthStatus,
  loginWithPasscode,
  logoutDemo,
  setUnauthorizedHandler,
} from "./api.js?v=41";

function createHexMark() {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", "24");
  svg.setAttribute("height", "24");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("aria-hidden", "true");

  const hex = document.createElementNS(ns, "path");
  hex.setAttribute("d", "M12 2L20.5 7V17L12 22L3.5 17V7L12 2Z");
  hex.setAttribute("stroke", "currentColor");
  hex.setAttribute("stroke-width", "1.8");

  const tri = document.createElementNS(ns, "path");
  tri.setAttribute("d", "M12 6.5L16.5 15.5H7.5L12 6.5Z");
  tri.setAttribute("fill", "currentColor");
  tri.setAttribute("fill-opacity", "0.16");
  tri.setAttribute("stroke", "currentColor");
  tri.setAttribute("stroke-width", "1.5");

  svg.append(hex, tri);
  return svg;
}

function buildGateDom() {
  const existing = document.getElementById("demo-auth-gate");
  if (existing) existing.remove();

  const backdrop = document.createElement("div");
  backdrop.id = "demo-auth-gate";
  backdrop.className = "auth-gate-backdrop";
  backdrop.hidden = true;

  const card = document.createElement("section");
  card.className = "auth-gate-card";
  card.setAttribute("aria-label", "RefractoryIQ 在线体验登录门禁");

  const brand = document.createElement("div");
  brand.className = "auth-gate-brand";

  const logo = document.createElement("div");
  logo.className = "auth-gate-logo";
  logo.append(createHexMark());

  const title = document.createElement("h1");
  title.className = "auth-gate-title";
  title.textContent = "RefractoryIQ 在线体验";

  brand.append(logo, title);

  const form = document.createElement("form");
  form.className = "auth-gate-form";
  form.noValidate = true;

  const input = document.createElement("input");
  input.type = "password";
  input.name = "passcode";
  input.className = "auth-gate-input";
  input.placeholder = "请输入 6 位数字访客口令";
  input.inputMode = "numeric";
  input.autocomplete = "one-time-code";
  input.maxLength = 6;
  input.setAttribute("aria-label", "6 位数字访客口令");
  input.required = true;

  const errorBox = document.createElement("div");
  errorBox.className = "auth-gate-error";
  errorBox.setAttribute("role", "alert");
  errorBox.hidden = true;

  const submitBtn = document.createElement("button");
  submitBtn.type = "submit";
  submitBtn.className = "auth-gate-submit";
  submitBtn.textContent = "进入体验";

  const hint = document.createElement("p");
  hint.className = "auth-gate-hint";
  hint.textContent = "访客口令请前往个人网站作品页查看";

  form.append(input, errorBox, submitBtn, hint);
  card.append(brand, form);
  backdrop.append(card);
  document.body.append(backdrop);

  return { backdrop, form, input, errorBox, submitBtn };
}

export async function initAuthGate({ onAuthenticated } = {}) {
  const { backdrop, form, input, errorBox, submitBtn } = buildGateDom();
  const logoutBtn = document.getElementById("demo-logout-btn");
  let booted = false;
  let authEnabled = false;

  const showError = message => {
    const text = (message || "").trim();
    errorBox.textContent = text;
    errorBox.hidden = !text;
  };

  const lock = (message = "") => {
    document.body.classList.add("auth-locked");
    backdrop.hidden = false;
    if (logoutBtn) logoutBtn.hidden = true;
    showError(message);
    requestAnimationFrame(() => input.focus());
  };

  const unlock = () => {
    document.body.classList.remove("auth-locked");
    backdrop.hidden = true;
    showError("");
    input.value = "";
    if (logoutBtn) logoutBtn.hidden = !authEnabled;
    if (!booted) {
      booted = true;
      if (typeof onAuthenticated === "function") onAuthenticated();
    } else {
      window.location.reload();
    }
  };

  setUnauthorizedHandler(message => {
    lock(message || "登录状态已失效，请重新输入 6 位访客口令。");
  });

  input.addEventListener("input", () => {
    const cleaned = input.value.replace(/\D+/g, "").slice(0, 6);
    if (input.value !== cleaned) input.value = cleaned;
    if (!errorBox.hidden) showError("");
  });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const code = input.value.replace(/\D+/g, "");
    if (code.length !== 6) {
      showError("请输入完整的 6 位数字访客口令。");
      input.focus();
      return;
    }
    submitBtn.disabled = true;
    submitBtn.textContent = "验证中…";
    try {
      const status = await loginWithPasscode(code);
      authEnabled = Boolean(status.auth_enabled);
      unlock();
    } catch (error) {
      showError(error?.message || "口令验证失败，请重试。");
      input.select();
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "进入体验";
    }
  });

  logoutBtn?.addEventListener("click", async () => {
    try {
      await logoutDemo();
    } catch {
      // Ignore logout network error and still lock locally
    }
    lock("已退出登录，如需继续体验请重新输入口令。");
  });

  try {
    const status = await getAuthStatus();
    authEnabled = Boolean(status.auth_enabled);
    if (status.authenticated) {
      unlock();
    } else {
      lock();
    }
  } catch (error) {
    lock(error?.message || "无法连接验证服务，请稍后重试。");
  }
}
