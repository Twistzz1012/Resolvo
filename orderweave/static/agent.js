(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const state = {
    tickets: [],
    selectedId: null,
    detail: null,
    filter: "",
    busy: false,
    replyDraft: "",
    pollTimer: null,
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
    state.toastTimer = setTimeout(() => box.classList.add("hidden"), 3500);
  }

  async function api(path, options = {}) {
    const opts = { ...options, headers: { ...(options.headers || {}) } };
    if (opts.body !== undefined) opts.headers["Content-Type"] = "application/json";
    const res = await fetch(path, opts);
    let data = {};
    try { data = await res.json(); } catch (_) { /* empty */ }
    if (!res.ok) {
      const message = (data && data.error && data.error.message) || (data && data.detail) || `请求失败（${res.status}）`;
      throw new Error(message);
    }
    return data;
  }

  const statusLabels = { open: "待认领", claimed: "处理中", resolved: "已结束" };
  const reasonLabels = {
    human_request: "主动要求人工",
    complaint: "投诉 / 强烈不满",
    tech_unresolved: "技术支持未解决",
    policy_exception: "政策例外",
    other: "其他",
  };
  const priorityLabels = { urgent: "紧急", high: "高", normal: "普通", low: "低" };

  function agentName() {
    return ($("#agentName").value || "演示坐席").trim();
  }

  function formatTime(iso) {
    if (!iso) return "—";
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
  }

  function renderTicketList() {
    const list = $("#ticketList");
    list.replaceChildren();
    if (!state.tickets.length) {
      list.appendChild(el("div", "ticket-list-empty", "这个筛选下还没有工单。\n打开用户聊天页，发送“转人工”或“我要投诉”即可生成一张。"));
      return;
    }
    for (const ticket of state.tickets) {
      const card = el("article", "ticket-card" + (ticket.id === state.selectedId ? " selected" : ""));
      card.tabIndex = 0;
      const top = el("div", "ticket-top");
      top.appendChild(el("span", "ticket-id", ticket.id));
      top.appendChild(el("span", `ticket-priority priority-${ticket.priority}`, priorityLabels[ticket.priority] || ticket.priority));
      card.appendChild(top);
      card.appendChild(el("p", "ticket-summary", ticket.summary));
      const meta = el("div", "ticket-meta");
      meta.appendChild(el("span", "", `${ticket.customer_name || ticket.customer_id} · ${statusLabels[ticket.status] || ticket.status}`));
      meta.appendChild(el("span", "", formatTime(ticket.created_at)));
      card.appendChild(meta);
      card.addEventListener("click", () => selectTicket(ticket.id));
      card.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectTicket(ticket.id); }
      });
      list.appendChild(card);
    }
  }

  function messageRoleInfo(role) {
    if (role === "user") return { label: "客户", cls: "user", avatar: "客" };
    if (role === "human") return { label: "人工坐席", cls: "human", avatar: "人" };
    if (role === "assistant") return { label: "AI 助手", cls: "assistant", avatar: "W" };
    return { label: role, cls: "assistant", avatar: "·" };
  }

  function renderDetail() {
    const detail = state.detail;
    $("#ticketEmpty").classList.toggle("hidden", !!detail);
    $("#ticketContent").classList.toggle("hidden", !detail);
    if (!detail) return;
    $("#detailTitle").textContent = detail.id;
    const status = statusLabels[detail.status] || detail.status;
    const meta = $("#detailMeta");
    meta.replaceChildren();
    meta.appendChild(el("span", "pill pill-ghost", status));
    meta.appendChild(el("span", "", `原因：${reasonLabels[detail.reason_code] || detail.reason_code}`));
    meta.appendChild(el("span", "", `· 优先级 ${priorityLabels[detail.priority] || detail.priority}`));
    meta.appendChild(el("span", "", `· 创建于 ${formatTime(detail.created_at)}`));
    $("#detailSummary").textContent = detail.summary;
    const facts = $("#detailFacts");
    facts.replaceChildren();
    const entries = [
      ["客户", `${detail.customer_name || "—"}（${detail.customer_id}）`],
      ["手机", detail.customer_phone || "—"],
      ["状态", status],
      ["处理人", detail.assigned_to || "尚未认领"],
    ];
    for (const [label, value] of entries) {
      const row = el("div", "fact");
      row.appendChild(el("dt", "", label));
      row.appendChild(el("dd", "", value));
      facts.appendChild(row);
    }
    const actions = $("#detailActions");
    actions.replaceChildren();
    if (detail.status === "open") {
      const claim = el("button", "btn btn-primary btn-small", "认领工单");
      claim.type = "button";
      claim.disabled = state.busy;
      claim.addEventListener("click", claimTicket);
      actions.appendChild(claim);
    } else if (detail.status === "claimed") {
      actions.appendChild(el("span", "pill pill-warn", `由 ${detail.assigned_to || "人工坐席"} 处理中`));
    } else {
      actions.appendChild(el("span", "pill pill-closed", "已结束 · AI 已恢复"));
    }

    const box = $("#operatorMessages");
    box.replaceChildren();
    for (const message of detail.messages || []) {
      const info = messageRoleInfo(message.role);
      if (info.cls === "assistant" && message.meta && message.meta.kind === "handoff_resolved") {
        const note = el("div", "banner");
        note.style.margin = "0 0 12px";
        note.appendChild(el("strong", "", "AI 服务已恢复"));
        note.appendChild(el("div", "", message.content));
        box.appendChild(note);
        continue;
      }
      const row = el("div", `op-msg ${info.cls}`);
      row.appendChild(el("div", "avatar", info.avatar));
      const body = el("div", "op-msg-body");
      const head = el("div", "msg-head");
      const label = info.label + (message.role === "human" && message.meta && message.meta.agent ? ` · ${message.meta.agent}` : "");
      head.appendChild(el("strong", "", label));
      head.appendChild(el("span", "msg-time", formatTime(message.created_at)));
      body.appendChild(head);
      body.appendChild(el("div", "bubble", message.content));
      row.appendChild(body);
      box.appendChild(row);
    }
    requestAnimationFrame(() => { box.scrollTop = box.scrollHeight; });
    const reply = $("#replyInput");
    reply.disabled = detail.status === "resolved";
    $("#replyBtn").disabled = state.busy || detail.status === "resolved";
    $("#resolveBtn").disabled = state.busy || detail.status === "resolved";
    if (document.activeElement !== reply) reply.value = state.replyDraft || "";
  }

  async function loadTickets(silent = false) {
    try {
      const query = state.filter ? `?status=${encodeURIComponent(state.filter)}` : "";
      const data = await api(`/api/agent/tickets${query}`);
      state.tickets = data.tickets || [];
      if (state.selectedId && !state.tickets.some((t) => t.id === state.selectedId)) {
        state.selectedId = null;
        state.detail = null;
      }
      renderTicketList();
      if (!state.selectedId && state.tickets.length) {
        await selectTicket(state.tickets[0].id);
      } else if (state.selectedId) {
        await loadDetail(true);
      } else {
        renderDetail();
      }
    } catch (error) {
      if (!silent) showToast(error.message, true);
    }
  }

  async function selectTicket(ticketId) {
    state.selectedId = ticketId;
    state.replyDraft = "";
    renderTicketList();
    await loadDetail(false);
  }

  async function loadDetail(silent = false) {
    if (!state.selectedId) return;
    try {
      const data = await api(`/api/agent/tickets/${state.selectedId}`);
      state.detail = data.ticket;
      renderDetail();
    } catch (error) {
      if (!silent) showToast(error.message, true);
      state.selectedId = null;
      state.detail = null;
      renderDetail();
    }
  }

  async function claimTicket() {
    if (!state.detail || state.busy) return;
    state.busy = true;
    try {
      await api(`/api/agent/tickets/${state.detail.id}/claim`, {
        method: "POST", body: JSON.stringify({ agent_name: agentName() }),
      });
      showToast("已认领工单，现在可以回复客户。");
    } catch (error) {
      showToast(error.message, true);
    } finally {
      state.busy = false;
      await loadDetail(true);
    }
  }

  async function sendReply(event) {
    event.preventDefault();
    const input = $("#replyInput");
    const text = input.value.trim();
    if (!text || !state.detail || state.busy) return;
    state.busy = true;
    renderDetail();
    try {
      await api(`/api/agent/tickets/${state.detail.id}/reply`, {
        method: "POST",
        body: JSON.stringify({ agent_name: agentName(), content: text }),
      });
      state.replyDraft = "";
      input.value = "";
      showToast("回复已发送，客户端会自动看到。");
    } catch (error) {
      showToast(error.message, true);
    } finally {
      state.busy = false;
      await loadDetail(true);
      await refreshTicketsOnly();
    }
  }

  async function refreshTicketsOnly() {
    try {
      const query = state.filter ? `?status=${encodeURIComponent(state.filter)}` : "";
      const data = await api(`/api/agent/tickets${query}`);
      state.tickets = data.tickets || [];
      renderTicketList();
    } catch (error) { /* ignore silent refresh */ }
  }

  async function resolveTicket() {
    if (!state.detail || state.detail.status === "resolved" || state.busy) return;
    if (!window.confirm("结束这张工单，并把会话交还给 AI 助手吗？")) return;
    state.busy = true;
    try {
      await api(`/api/agent/tickets/${state.detail.id}/resolve`, {
        method: "POST", body: JSON.stringify({ agent_name: agentName() }),
      });
      showToast("工单已结束，用户会话已恢复 AI 服务。");
    } catch (error) {
      showToast(error.message, true);
    } finally {
      state.busy = false;
      await refreshTicketsOnly();
      await loadDetail(true);
    }
  }

  function bindEvents() {
    const nameInput = $("#agentName");
    nameInput.value = localStorage.getItem("ow_agent_name") || "演示坐席";
    nameInput.addEventListener("input", () => localStorage.setItem("ow_agent_name", agentName()));
    $("#refreshTickets").addEventListener("click", () => loadTickets(false));
    $("#statusTabs").addEventListener("click", (event) => {
      const button = event.target.closest(".status-tab");
      if (!button) return;
      state.filter = button.dataset.status || "";
      for (const tab of document.querySelectorAll(".status-tab")) tab.classList.toggle("active", tab === button);
      loadTickets(false);
    });
    $("#replyForm").addEventListener("submit", sendReply);
    $("#resolveBtn").addEventListener("click", resolveTicket);
    $("#replyInput").addEventListener("input", () => {
      state.replyDraft = $("#replyInput").value;
      $("#replyBtn").disabled = state.busy || !(state.detail && state.detail.status !== "resolved") || !state.replyDraft.trim();
    });
  }

  async function boot() {
    bindEvents();
    await loadTickets(false);
    state.pollTimer = setInterval(async () => {
      if (state.busy) return;
      await refreshTicketsOnly();
      if (state.selectedId) await loadDetail(true);
    }, 4000);
  }

  document.addEventListener("DOMContentLoaded", boot);
})();

