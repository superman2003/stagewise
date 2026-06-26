const state = {
  accounts: [],
  config: {},
  apiLogs: [],
  accountsPage: 1,
  accountsPageSize: 25,
};

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

function on(selector, eventName, handler) {
  const el = $(selector);
  if (el) el.addEventListener(eventName, handler);
}

function toast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  window.setTimeout(() => el.classList.remove("show"), 2400);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) {
    throw new Error(data.error || `HTTP ${response.status}`);
  }
  return data;
}

function getPath(obj, path) {
  return path.split(".").reduce((acc, key) => (acc ? acc[key] : undefined), obj);
}

function setPath(obj, path, value) {
  const parts = path.split(".");
  let cur = obj;
  while (parts.length > 1) {
    const key = parts.shift();
    cur[key] = cur[key] || {};
    cur = cur[key];
  }
  cur[parts[0]] = value;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function showView(name) {
  $$(".nav").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === name));
  $$(".view").forEach((view) => view.classList.remove("active"));
  const view = $(`#view-${name}`);
  if (view) view.classList.add("active");
}

function updateMailSourcePanels() {
  const source = $('[data-config="mail_source"]')?.value || state.config.mail_source || "cloudflare_temp_email";
  $$("[data-mail-source-panel]").forEach((panel) => {
    panel.classList.toggle("hidden", panel.dataset.mailSourcePanel !== source);
  });
}

function selectedAccountIds() {
  return $$(".account-check:checked").map((item) => item.value);
}

function usageCurrent(account) {
  return account.last_usage?.current?.data || {};
}

function usagePlan(account) {
  return account.last_usage?.plan?.data || {};
}

function apiUsage(account) {
  return account.api_usage || {};
}

function formatNumber(value) {
  return Number(value || 0).toLocaleString("en-US");
}

function sessionOk(account) {
  return !!account.last_usage?.session?.ok;
}

function windowPercent(account, type) {
  const current = usageCurrent(account);
  const item = (current.windows || []).find((entry) => entry.type === type);
  if (!item) return "无";
  const label = `${Number(item.usedPercent || 0).toFixed(1)}%`;
  return item.exceeded ? `${label} 超限` : label;
}

function statusBadge(account) {
  if (account.disabled) return '<span class="badge warn">停用</span>';
  if (account.last_error) return '<span class="badge bad">错误</span>';
  if (account.last_test?.ok === false) return '<span class="badge bad">测试失败</span>';
  if ((usageCurrent(account).windows || []).some((entry) => entry.exceeded || Number(entry.usedPercent || 0) >= 100)) {
    return '<span class="badge bad">超限</span>';
  }
  if (account.auth_token) return '<span class="badge ok">可用</span>';
  return '<span class="badge">等待</span>';
}

function setTestResult({ status, email, meta, answer, detail }) {
  const panel = $("#accountTestResult");
  panel.classList.remove("hidden");
  const badge = $("#testResultBadge");
  badge.className = "badge";
  if (status === "ok") badge.classList.add("ok");
  if (status === "bad") badge.classList.add("bad");
  if (status === "warn") badge.classList.add("warn");
  badge.textContent = status === "ok" ? "通过" : status === "bad" ? "失败" : "测试中";
  $("#testResultMeta").textContent = [email, meta].filter(Boolean).join(" | ");
  $("#testResultAnswer").textContent = answer || "";
  $("#testResultDetail").textContent = detail || "";
}

function summarizeAttempt(attempt, responseStatus) {
  const parts = [];
  if (attempt.candidate) parts.push(`Bearer 候选: ${attempt.candidate}`);
  if (attempt.status_code || responseStatus) parts.push(`状态码: ${attempt.status_code || responseStatus}`);
  if (attempt.token_preview) parts.push(`Token: ${attempt.token_preview}`);
  const error = attempt.error || attempt.body?.error?.message || attempt.body?.message || attempt.body?.error;
  if (error) parts.push(`错误: ${typeof error === "string" ? error : JSON.stringify(error)}`);
  return parts.join("\n");
}

function renderAccounts() {
  const total = state.accounts.length;
  const totalPages = Math.max(1, Math.ceil(total / state.accountsPageSize));
  state.accountsPage = Math.min(Math.max(1, state.accountsPage), totalPages);
  const start = (state.accountsPage - 1) * state.accountsPageSize;
  const pageAccounts = state.accounts.slice(start, start + state.accountsPageSize);
  const rows = pageAccounts.map((account) => {
    const plan = usagePlan(account).plan || usageCurrent(account).plan || "无";
    return `
      <tr>
        <td class="check"><input class="account-check" type="checkbox" value="${account.id}"></td>
        <td title="${account.email || ""}">${account.email || ""}</td>
        <td>${plan}</td>
        <td>${windowPercent(account, "daily")}</td>
        <td>${windowPercent(account, "weekly")}</td>
        <td>${windowPercent(account, "monthly")}</td>
        <td>${statusBadge(account)}</td>
        <td>${account.last_usage_at || account.last_login_at || ""}</td>
        <td>
          <button data-usage-one="${account.id}">刷新用量</button>
          <button data-test-hi="${account.id}">测试</button>
        </td>
      </tr>`;
  });
  $("#accountsBody").innerHTML = rows.join("") || `<tr><td colspan="9">暂无账户</td></tr>`;
  $("#accountsPageInfo").textContent = total
    ? `第 ${state.accountsPage}/${totalPages} 页 | ${start + 1}-${Math.min(start + state.accountsPageSize, total)} / ${total}`
    : "暂无账户";
  $("#accountsPrevPage").disabled = state.accountsPage <= 1;
  $("#accountsNextPage").disabled = state.accountsPage >= totalPages;
  $("#selectAllAccounts").checked = false;
}

function renderUsage() {
  const total = state.accounts.length;
  const ok = state.accounts.filter((item) => sessionOk(item)).length;
  const exceeded = state.accounts.filter((item) =>
    (usageCurrent(item).windows || []).some((entry) => entry.exceeded),
  ).length;
  const errors = state.accounts.filter((item) => item.last_error).length;
  const apiTokens = state.accounts.reduce((sum, item) => sum + Number(apiUsage(item).total_tokens || 0), 0);
  const apiRequests = state.accounts.reduce((sum, item) => sum + Number(apiUsage(item).requests || 0), 0);

  $("#usageSummary").innerHTML = [
    ["账户", total],
    ["会话正常", ok],
    ["API请求", formatNumber(apiRequests)],
    ["API Tokens", formatNumber(apiTokens)],
    ["超限/错误", `${exceeded}/${errors}`],
  ].map(([label, value]) => `<div class="metric"><div>${label}</div><div class="value">${value}</div></div>`).join("");

  const rows = state.accounts.map((account) => {
    const current = usageCurrent(account);
    const plan = usagePlan(account);
    const api = apiUsage(account);
    return `
      <tr>
        <td class="check"><input class="account-check" type="checkbox" value="${account.id}"></td>
        <td title="${account.email || ""}">${account.email || ""}</td>
        <td>${plan.plan || current.plan || "无"}</td>
        <td>${current.prepaidBalance ?? plan.prepaidBalance ?? "无"}</td>
        <td>${windowPercent(account, "daily")}</td>
        <td>${windowPercent(account, "weekly")}</td>
        <td>${windowPercent(account, "monthly")}</td>
        <td title="${api.last_at || ""}">${formatNumber(api.requests)}</td>
        <td title="输入 ${formatNumber(api.input_tokens)} / 输出 ${formatNumber(api.output_tokens)} / 模型 ${api.last_model || ""}">${formatNumber(api.total_tokens)}</td>
        <td>${sessionOk(account) ? "正常" : "无"}</td>
        <td title="${account.last_error || ""}">${account.last_error || ""}</td>
      </tr>`;
  });
  $("#usageBody").innerHTML = rows.join("") || `<tr><td colspan="11">暂无 usage 数据</td></tr>`;
}

function renderApiLogs() {
  const summary = $("#apiLogSummary");
  const body = $("#apiLogsBody");
  if (!summary || !body) return;
  const totals = state.apiLogs.reduce((acc, item) => {
    acc.requests += 1;
    acc.input += Number(item.input_tokens || 0);
    acc.output += Number(item.output_tokens || 0);
    acc.total += Number(item.total_tokens || 0);
    if (item.error || Number(item.upstream_status || 0) >= 400) acc.errors += 1;
    return acc;
  }, { requests: 0, input: 0, output: 0, total: 0, errors: 0 });
  summary.innerHTML = [
    ["请求", formatNumber(totals.requests)],
    ["总 Tokens", formatNumber(totals.total)],
    ["输入 Tokens", formatNumber(totals.input)],
    ["输出 Tokens", formatNumber(totals.output)],
    ["错误", formatNumber(totals.errors)],
  ].map(([label, value]) => `<div class="metric"><div>${label}</div><div class="value">${value}</div></div>`).join("");

  const rows = state.apiLogs.slice().reverse().map((item) => {
    const detail = item.error || item.answer_preview || item.raw_preview || item.request_preview || "";
    const status = item.upstream_status == null ? "本地" : item.upstream_status;
    const tokenText = item.total_tokens ? `${formatNumber(item.total_tokens)} (${formatNumber(item.input_tokens)}/${formatNumber(item.output_tokens)})` : "0";
    const tools = [
      item.tools_count ? `tools=${item.tools_count}` : "",
      item.tool_calls_count ? `calls=${item.tool_calls_count}` : "",
      item.tool_choice ? `choice=${typeof item.tool_choice === "string" ? item.tool_choice : JSON.stringify(item.tool_choice)}` : "",
    ].filter(Boolean).join(" ");
    return `
      <tr>
        <td title="${escapeHtml(item.time)}">${escapeHtml(item.time)}</td>
        <td>${escapeHtml(item.format)}</td>
        <td title="${escapeHtml(item.model)}">${escapeHtml(item.model)}</td>
        <td title="${escapeHtml(item.account_email)}">${escapeHtml(item.account_email)}</td>
        <td>${escapeHtml(status)}</td>
        <td title="${escapeHtml(item.upstream_content_type)}">${escapeHtml(item.upstream_content_type || "")}</td>
        <td>${item.elapsed_ms == null ? "" : `${escapeHtml(item.elapsed_ms)}ms`}</td>
        <td>${item.proxy_enabled ? "是" : "否"}</td>
        <td title="输入 ${escapeHtml(item.input_tokens)} / 输出 ${escapeHtml(item.output_tokens)}">${escapeHtml(tokenText)}</td>
        <td>${item.stream ? "是" : "否"}</td>
        <td title="${escapeHtml(tools)}">${escapeHtml(tools || "无")}</td>
        <td title="${escapeHtml(detail)}">${escapeHtml(detail)}</td>
      </tr>`;
  });
  body.innerHTML = rows.join("") || `<tr><td colspan="12">暂无 API 日志</td></tr>`;
}

async function loadAccounts() {
  const data = await api("/api/accounts");
  state.accounts = data.accounts || [];
  renderAccounts();
  renderUsage();
}

async function loadConfig() {
  const data = await api("/api/config");
  state.config = data.config || {};
  $$("[data-config]").forEach((input) => {
    const value = getPath(state.config, input.dataset.config);
    if (Array.isArray(value)) {
      input.value = value.join("\n");
    } else {
      input.value = typeof value === "boolean" ? String(value) : (value ?? "");
    }
  });
  updateMailSourcePanels();
  $("#registerWorkers").value = state.config.runtime?.default_workers || 1;
}

async function saveConfig() {
  const next = structuredClone(state.config);
  $$("[data-config]").forEach((input) => {
    const path = input.dataset.config;
    const current = getPath(state.config, path);
    let value = input.value;
    if (Array.isArray(current)) {
      value = value.split(/\r?\n|,/).map((item) => item.trim()).filter(Boolean);
    } else if (typeof current === "number") {
      value = Number(value);
    } else if (typeof current === "boolean") {
      value = value === "true";
    }
    setPath(next, path, value);
  });
  const data = await api("/api/config", { method: "POST", body: JSON.stringify(next) });
  state.config = data.config;
  updateMailSourcePanels();
  toast("配置已保存");
}

async function loadStatus() {
  const data = await api("/api/task/status");
  const s = data.status;
  const pct = s.total ? `${s.done}/${s.total}` : "0/0";
  $("#taskStatus").textContent = `${s.running ? "运行中" : "空闲"} | ${s.kind || "none"} | ${pct} | ok=${s.success} fail=${s.failed}`;
}

async function loadLogs() {
  const data = await api("/api/logs?limit=300");
  $("#logs").textContent = (data.logs || [])
    .map((item) => `${item.time} ${item.message}`)
    .join("\n");
  $("#logs").scrollTop = $("#logs").scrollHeight;
}

async function loadApiLogs() {
  if (!$("#apiLogsBody")) return;
  try {
    const data = await api("/api/api-logs?limit=200");
    state.apiLogs = data.logs || [];
    renderApiLogs();
  } catch (err) {
    state.apiLogs = [];
    renderApiLogs();
  }
}

async function clearLogs() {
  await api("/api/logs", { method: "DELETE" });
  toast("日志已清除");
  await loadLogs();
}

async function clearApiLogs() {
  await api("/api/api-logs", { method: "DELETE" });
  toast("API 日志已清除");
  await loadApiLogs();
}

async function startRegister() {
  await api("/api/register/start", {
    method: "POST",
    body: JSON.stringify({
      count: Number($("#registerCount").value),
      workers: Number($("#registerWorkers").value),
    }),
  });
  toast("注册任务已启动");
  await loadStatus();
}

async function stopTask() {
  await api("/api/task/stop", { method: "POST", body: "{}" });
  toast("已请求停止");
  await loadStatus();
}

async function deleteSelected() {
  const ids = selectedAccountIds();
  if (!ids.length) return toast("未选择账户");
  await api("/api/accounts", { method: "DELETE", body: JSON.stringify({ ids }) });
  toast("已删除");
  await loadAccounts();
}

async function refreshOneUsage(id) {
  await api(`/api/accounts/${id}/usage`, { method: "POST", body: "{}" });
  toast("用量已刷新");
  await loadAccounts();
}

async function testHi(id) {
  const account = state.accounts.find((item) => item.id === id) || {};
  setTestResult({
    status: "warn",
    email: account.email || id,
    meta: "正在请求上游",
    answer: "等待 AI 响应...",
    detail: "正在测试 Authorization: Bearer 候选值",
  });
  const response = await fetch(`/api/accounts/${id}/test-hi`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
  });
  const data = await response.json().catch(() => ({}));
  if (response.ok && data.ok) {
    const answer = data.result?.answer || data.result?.body?.choices?.[0]?.message?.content || "(无文本响应)";
    setTestResult({
      status: "ok",
      email: account.email || id,
      meta: `${data.result?.candidate || "Bearer"} | HTTP ${data.result?.status_code || 200}`,
      answer,
      detail: summarizeAttempt(data.result || {}, response.status),
    });
    toast("测试通过，已显示 AI 响应");
  } else {
    const attempt = data.attempts?.[0] || {};
    const detail = attempt.error || attempt.body?.error?.message || attempt.body?.message || `HTTP ${response.status}`;
    setTestResult({
      status: "bad",
      email: account.email || id,
      meta: `${attempt.candidate || "Bearer"} | HTTP ${attempt.status_code || response.status}`,
      answer: "",
      detail: summarizeAttempt(attempt, response.status) || detail,
    });
    toast("测试失败，已显示错误详情");
  }
  await loadAccounts();
}

async function refreshUsageBatch(ids) {
  await api("/api/usage/start", {
    method: "POST",
    body: JSON.stringify({ ids: ids || null, workers: 4 }),
  });
  toast("用量刷新任务已启动");
  await loadStatus();
}

async function refreshModels() {
  const data = await api("/api/models/refresh", { method: "POST", body: "{}" });
  toast(`已重置模型列表：${(data.models || []).length} 个`);
  await loadConfig();
}

function bindEvents() {
  $$(".nav").forEach((btn) => btn.addEventListener("click", () => showView(btn.dataset.view)));
  on('[data-config="mail_source"]', "change", updateMailSourcePanels);
  on("#saveConfig", "click", () => saveConfig().catch((err) => toast(err.message)));
  on("#refreshModels", "click", () => refreshModels().catch((err) => toast(err.message)));
  on("#startRegister", "click", () => startRegister().catch((err) => toast(err.message)));
  on("#stopTask", "click", () => stopTask().catch((err) => toast(err.message)));
  on("#refreshStatus", "click", () => loadStatus().catch((err) => toast(err.message)));
  on("#refreshLogs", "click", () => loadLogs().catch((err) => toast(err.message)));
  on("#clearLogs", "click", () => clearLogs().catch((err) => toast(err.message)));
  on("#refreshApiLogs", "click", () => loadApiLogs().catch((err) => toast(err.message)));
  on("#clearApiLogs", "click", () => clearApiLogs().catch((err) => toast(err.message)));
  on("#refreshAccounts", "click", () => loadAccounts().catch((err) => toast(err.message)));
  on("#refreshUsagePage", "click", () => loadAccounts().catch((err) => toast(err.message)));
  on("#deleteSelected", "click", () => deleteSelected().catch((err) => toast(err.message)));
  on("#probeSelectedUsage", "click", () => {
    const ids = selectedAccountIds();
    if (!ids.length) return toast("未选择账户");
    return refreshUsageBatch(ids).catch((err) => toast(err.message));
  });
  on("#probeAllUsage", "click", () => refreshUsageBatch(null).catch((err) => toast(err.message)));
  on("#accountsPageSize", "change", (event) => {
    state.accountsPageSize = Number(event.target.value) || 25;
    state.accountsPage = 1;
    renderAccounts();
  });
  on("#accountsPrevPage", "click", () => {
    state.accountsPage -= 1;
    renderAccounts();
  });
  on("#accountsNextPage", "click", () => {
    state.accountsPage += 1;
    renderAccounts();
  });
  on("#selectAllAccounts", "change", (event) => {
    $$(".account-check").forEach((box) => {
      box.checked = event.target.checked;
    });
  });
  document.body.addEventListener("click", (event) => {
    const id = event.target?.dataset?.usageOne;
    if (id) refreshOneUsage(id).catch((err) => toast(err.message));
    const testId = event.target?.dataset?.testHi;
    if (testId) testHi(testId).catch((err) => toast(err.message));
  });
}

async function boot() {
  bindEvents();
  await Promise.all([loadConfig(), loadAccounts(), loadStatus(), loadLogs(), loadApiLogs()]);
  window.setInterval(() => {
    loadStatus().catch(() => {});
    loadLogs().catch(() => {});
    if ($("#view-api-logs")?.classList.contains("active")) {
      loadApiLogs().catch(() => {});
    }
    if ($("#view-accounts")?.classList.contains("active") || $("#view-usage")?.classList.contains("active")) {
      loadAccounts().catch(() => {});
    }
  }, 5000);
}

boot().catch((err) => toast(err.message));
