(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const state = {
    sessionId: localStorage.getItem("ow_session") || null,
    snapshot: null,
    customers: [],
    busy: false,
    optimistic: null,
    pollTimer: null,
    traceOpen: false,
    toastTimer: null,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function showToast(message, isError = false) {
    const box = $("#toast");
    box.textContent = message;
    box.className = "toast" + (isError ? " error" : "");
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => box.classList.add("hidden"), 3600);
  }

  async function api(path, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body !== undefined) opts.headers["Content-Type"] = "application/json";
    const res = await fetch(path, opts);
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty body */ }
    if (!res.ok) {
      const message = (data && data.error && data.error.message) || (data && data.detail) || `请求失败（${res.status}）`;
      throw new Error(message);
    }
    return data;
  }

  function formatTime(iso) {
    if (!iso) return "";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false });
  }

  const roleLabels = {
    reception: "接待",
    tech: "技术支持",
    returns: "退货办理",
    escalation: "人工升级",
    generalist: "单 Agent 综合客服",
    system: "系统",
    user: "客户",
    human: "人工坐席",
  };

  function phaseInfo(phase) {
    if (phase === "awaiting_confirmation") return { label: "等待您确认", cls: "pill-warn" };
    if (phase === "waiting_human") return { label: "人工处理中", cls: "pill-human" };
    if (phase === "closed") return { label: "已结束", cls: "pill-closed" };
    return { label: "智能客服在线", cls: "pill-live" };
  }

  function setBadge(node, text, cls) {
    node.textContent = text;
    node.className = "pill " + cls;
    node.classList.remove("hidden");
  }

  async function loadHealth() {
    try {
      const data = await api("/api/health");
      const cfg = data.config;
      const text = cfg.provider === "openai"
        ? `${cfg.model} · OpenAI 兼容接口`
        : "离线规则演示（未调用 LLM）";
      $("#providerBadge").textContent = text;
    } catch (error) {
      $("#providerBadge").textContent = "服务连接失败";
    }
  }

  async function loadCustomers() {
    try {
      const data = await api("/api/demo/customers");
      state.customers = data.customers || [];
      const select = $("#loginCustomer");
      select.replaceChildren();
      for (const customer of state.customers) {
        const option = el("option", "", `${customer.name} · ${customer.phone_masked}（${customer.customer_id}）`);
        option.value = customer.phone;
        select.appendChild(option);
      }
    } catch (error) {
      showToast(error.message, true);
    }
  }

  function stopPolling() {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
  }

  function schedulePoll() {
    stopPolling();
    const snap = state.snapshot;
    if (!snap || !state.sessionId) return;
    if (snap.state.phase === "waiting_human") {
      state.pollTimer = setTimeout(async () => {
        if (!state.busy) {
          try {
            const data = await api(`/api/sessions/${state.sessionId}`);
            state.snapshot = data;
            render();
          } catch (error) {
            // A transient polling failure is not worth interrupting the chat for.
          }
        }
        schedulePoll();
      }, 2500);
    }
  }

  async function refreshSnapshot(silent = false) {
    if (!state.sessionId) return;
    try {
      const data = await api(`/api/sessions/${state.sessionId}`);
      state.snapshot = data;
      render();
      schedulePoll();
    } catch (error) {
      if (!silent) showToast(error.message, true);
      if (error.message.includes("不存在")) {
        switchAccount();
      }
    }
  }

  function buildEmptyState() {
    const wrap = el("div", "empty-state");
    wrap.appendChild(el("div", "empty-mark", "⌁"));
    wrap.appendChild(el("h2", "", "您好，我是 Weave 客服"));
    wrap.appendChild(el("p", "", "我可以帮您查订单与物流、改地址、取消待发货订单、咨询政策和商品，也可以办理退货换货或转人工。涉及取消、退款、改地址的操作都会先给您确认草案，确认前不会执行。"));
    const chips = el("div", "empty-chips");
    for (const text of ["我的订单到哪了？", "耳机左耳没声音，用了三天想退货", "把订单 OW20260309001 取消", "转人工"]) {
      const button = el("button", "empty-chip", text);
      button.type = "button";
      button.addEventListener("click", () => sendMessage(text));
      chips.appendChild(button);
    }
    wrap.appendChild(chips);
    return wrap;
  }

  function appendMessage(message, isOptimistic = false) {
    const role = message.role || "assistant";
    const cls = role === "user" ? "user" : role === "human" ? "human" : "assistant";
    const wrap = el("div", `msg ${cls}`);
    const avatarText = cls === "user" ? "我" : cls === "human" ? "人" : "W";
    wrap.appendChild(el("div", "avatar", avatarText));
    const body = el("div", "bubble-wrap");
    const head = el("div", "msg-head");
    const label = cls === "user" ? "您" : cls === "human" ? "人工坐席" : "Weave 助手";
    head.appendChild(el("strong", "", label));
    if (message.meta && message.meta.kind === "handoff_resolved") {
      head.appendChild(el("span", "", "· 人工服务结束"));
    }
    if (!isOptimistic) head.appendChild(el("span", "msg-time", formatTime(message.created_at)));
    else head.appendChild(el("span", "msg-time", "发送中…"));
    body.appendChild(head);
    body.appendChild(el("div", "bubble", message.content || ""));
    wrap.appendChild(body);
    return wrap;
  }

  function appendTyping() {
    const wrap = el("div", "msg assistant");
    wrap.appendChild(el("div", "avatar", "W"));
    const body = el("div", "bubble-wrap");
    const head = el("div", "msg-head");
    head.appendChild(el("strong", "", "Weave 助手"));
    head.appendChild(el("span", "msg-time", "思考中…"));
    body.appendChild(head);
    const bubble = el("div", "bubble");
    const dots = el("span", "typing");
    dots.appendChild(el("i")); dots.appendChild(el("i")); dots.appendChild(el("i"));
    bubble.appendChild(dots);
    body.appendChild(bubble);
    wrap.appendChild(body);
    return wrap;
  }

  function appendPendingCard(pending) {
    const card = el("section", "pending-card");
    const top = el("div", "pending-top");
    const titleBox = el("div");
    titleBox.appendChild(el("div", "pending-kicker", "AWAITING YOUR CONFIRMATION · 需要确认"));
    titleBox.appendChild(el("h3", "pending-title", pending.title || "待确认操作"));
    top.appendChild(titleBox);
    top.appendChild(el("div", "pending-expiry", `有效至 ${formatTime(pending.expires_at)}`));
    card.appendChild(top);
    const dl = el("dl", "pending-lines");
    for (const line of pending.lines || []) {
      const row = el("div", "pending-line");
      row.appendChild(el("dt", "", line.label || ""));
      row.appendChild(el("dd", "", line.value || ""));
      dl.appendChild(row);
    }
    card.appendChild(dl);
    const actions = el("div", "pending-actions");
    actions.appendChild(el("div", "pending-note", "确认前不会修改订单或发起退款。"));
    const cancel = el("button", "btn btn-ghost btn-small", "取消，不办理");
    cancel.type = "button";
    cancel.disabled = state.busy;
    cancel.addEventListener("click", () => confirmAction("cancel"));
    const confirm = el("button", "btn btn-accent btn-small", "确认并提交");
    confirm.type = "button";
    confirm.disabled = state.busy;
    confirm.addEventListener("click", () => confirmAction("confirm"));
    actions.appendChild(cancel);
    actions.appendChild(confirm);
    card.appendChild(actions);
    return card;
  }

  function appendHumanBanner(snapshot) {
    const ticket = snapshot.ticket || {};
    const banner = el("div", "banner");
    const title = el("div");
    title.appendChild(el("strong", "", `人工坐席处理中${ticket.id ? " · " + ticket.id : ""}`));
    title.appendChild(document.createTextNode(ticket.assigned_to ? `　处理人：${ticket.assigned_to}` : "　等待坐席认领"));
    banner.appendChild(title);
    banner.appendChild(el("div", "", "AI 已暂停自动回复。您仍可以继续留言，消息会出现在人工坐席台的完整对话里。人工处理结束后，智能助手会自动恢复。"));
    const details = el("details");
    const summary = el("summary", "", "查看交接摘要");
    details.appendChild(summary);
    details.appendChild(el("div", "round-trace", ticket.summary || "正在整理交接信息…"));
    banner.appendChild(details);
    return banner;
  }

  function renderTrace() {
    const drawer = $("#traceDrawer");
    const hasSession = !!(state.snapshot && state.sessionId);
    const open = state.traceOpen && hasSession;
    drawer.classList.toggle("hidden", !open);
    const timeline = $("#traceTimeline");
    timeline.replaceChildren();
    if (!hasSession) return;
    const trace = state.snapshot.trace || [];
    if (!trace.length) {
      timeline.appendChild(el("div", "trace-empty", "发送一条消息后，这里会出现路由与 MCP 工具调用记录。"));
      return;
    }
    for (const item of trace) {
      const ok = item.ok && item.status === "ok";
      const row = el("div", "trace-item" + (ok ? "" : " error"));
      row.appendChild(el("div", "trace-tool", item.tool || "tool"));
      row.appendChild(el("div", "trace-meta", `${roleLabels[item.role] || item.role} · ${ok ? "成功" : "未执行成功"}`));
      timeline.appendChild(row);
    }
  }

  function render() {
    const snap = state.snapshot;
    const loggedIn = !!(state.sessionId && snap);
    $("#loginView").classList.toggle("hidden", loggedIn);
    $("#chatView").classList.toggle("hidden", !loggedIn);
    $("#modeBadge").classList.toggle("hidden", !loggedIn);
    $("#phaseBadge").classList.toggle("hidden", !loggedIn);
    $("#traceToggle").classList.toggle("hidden", !loggedIn);
    $("#switchAccountBtn").classList.toggle("hidden", !loggedIn);
    $("#pageTitle").textContent = loggedIn ? "智能零售客服" : "智能零售客服";

    if (!loggedIn) {
      $("#sessionMeta").textContent = "请选择演示账号开始";
      state.traceOpen = false;
      renderTrace();
      return;
    }
    const st = snap.state;
    const customer = snap.customer || {};
    const modeText = st.mode === "single" ? "单 Agent 对照基线" : "四角色多 Agent";
    $("#sessionMeta").textContent = `${customer.name || "客户"} · ${customer.phone_masked || st.customer_id} · ${modeText} · 会话 ${st.session_id.slice(0, 12)}…`;
    setBadge($("#modeBadge"), st.mode === "single" ? "单 Agent · 基线" : "多 Agent · 四角色", "pill-ghost");
    const phase = phaseInfo(st.phase);
    setBadge($("#phaseBadge"), phase.label, phase.cls);

    const scroll = $("#chatScroll");
    scroll.replaceChildren();
    if (!snap.messages.length) {
      scroll.appendChild(buildEmptyState());
    } else {
      for (const message of snap.messages) scroll.appendChild(appendMessage(message));
    }
    if (state.optimistic && state.busy) scroll.appendChild(appendMessage({ role: "user", content: state.optimistic }, true));
    if (state.busy) scroll.appendChild(appendTyping());

    if (st.phase === "waiting_human") scroll.appendChild(appendHumanBanner(snap));
    if (st.phase === "awaiting_confirmation" && snap.pending_action) scroll.appendChild(appendPendingCard(snap.pending_action));

    const input = $("#messageInput");
    const sendBtn = $("#sendBtn");
    input.disabled = state.busy;
    sendBtn.disabled = state.busy || !input.value.trim();
    for (const chip of document.querySelectorAll("#quickPrompts .quick-chip")) {
      chip.disabled = state.busy || st.phase === "awaiting_confirmation" || st.phase === "waiting_human";
    }
    renderTrace();
    requestAnimationFrame(() => { scroll.scrollTop = scroll.scrollHeight; });
  }

  async function sendMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || !state.sessionId || state.busy) return;
    const input = $("#messageInput");
    state.busy = true;
    state.optimistic = text;
    input.value = "";
    autoResize();
    render();
    try {
      const data = await api(`/api/sessions/${state.sessionId}/messages`, {
        method: "POST", body: JSON.stringify({ content: text }),
      });
      state.optimistic = null;
      if (data.stop_reason === "waiting_human" && data.messages && !data.messages.length) {
        showToast("留言已记录，人工坐席会看到。");
      }
      state.busy = false;
      await refreshSnapshot(true);
    } catch (error) {
      state.optimistic = null;
      state.busy = false;
      showToast(error.message, true);
      await refreshSnapshot(true);
    } finally {
      state.busy = false;
      render();
    }
  }

  async function confirmAction(decision) {
    if (!state.sessionId || state.busy) return;
    state.busy = true;
    render();
    try {
      const data = await api(`/api/sessions/${state.sessionId}/confirm`, {
        method: "POST", body: JSON.stringify({ decision }),
      });
      if (data.snapshot) state.snapshot = data.snapshot;
      state.busy = false;
      render();
      schedulePoll();
    } catch (error) {
      state.busy = false;
      showToast(error.message, true);
      await refreshSnapshot(true);
    }
  }

  async function login(event) {
    event.preventDefault();
    const button = $("#loginBtn");
    button.disabled = true;
    button.textContent = "正在进入…";
    try {
      const data = await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({
          phone: $("#loginCustomer").value,
          code: $("#loginCode").value,
          mode: $("#loginMode").value,
        }),
      });
      state.sessionId = data.state.session_id;
      localStorage.setItem("ow_session", state.sessionId);
      state.snapshot = data.snapshot;
      state.busy = false;
      state.optimistic = null;
      render();
      schedulePoll();
    } catch (error) {
      showToast(error.message, true);
    } finally {
      button.disabled = false;
      button.textContent = "进入客服会话";
    }
  }

  function switchAccount() {
    stopPolling();
    state.sessionId = null;
    state.snapshot = null;
    state.busy = false;
    state.optimistic = null;
    state.traceOpen = false;
    localStorage.removeItem("ow_session");
    render();
  }

  function autoResize() {
    const input = $("#messageInput");
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 150) + "px";
  }

  function bindEvents() {
    $("#loginForm").addEventListener("submit", login);
    $("#switchAccountBtn").addEventListener("click", switchAccount);
    $("#composer").addEventListener("submit", (event) => {
      event.preventDefault();
      sendMessage($("#messageInput").value);
    });
    const input = $("#messageInput");
    input.addEventListener("input", () => {
      autoResize();
      $("#sendBtn").disabled = state.busy || !input.value.trim();
    });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        sendMessage(input.value);
      }
    });
    for (const chip of document.querySelectorAll("#quickPrompts .quick-chip")) {
      chip.addEventListener("click", () => sendMessage(chip.dataset.text));
    }
    $("#traceToggle").addEventListener("click", () => {
      state.traceOpen = !state.traceOpen;
      renderTrace();
    });
    $("#traceClose").addEventListener("click", () => {
      state.traceOpen = false;
      renderTrace();
    });
  }

  async function boot() {
    bindEvents();
    await Promise.all([loadHealth(), loadCustomers()]);
    if (state.sessionId) {
      try {
        const data = await api(`/api/sessions/${state.sessionId}`);
        state.snapshot = data;
        render();
        schedulePoll();
        return;
      } catch (error) {
        switchAccount();
        return;
      }
    }
    render();
  }

  document.addEventListener("DOMContentLoaded", boot);
})();

