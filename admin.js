/* ==========================================================================
   admin.js — the operator panel (admin.html).

   Only accounts with ``role === "admin"`` get past ``initAdminPanel``; everyone
   else is redirected to the customer dashboard. Every request goes through
   api.js, every destructive or money-moving action asks for confirmation and
   every user-supplied string is escaped before it reaches the DOM.
   ========================================================================== */

(function () {
  "use strict";

  /* ---------------------------------------------------------------- state */
  const ADMIN = {
    route: "overview",
    users: { search: "", role: "", status: "" },
    orders: { status: "", user: "", service: "", search: "", from: "", to: "", page: 1 },
    deposits: {
      status: "pending", tab: "deposits", q: "", method_code: "", user: "",
      from: "", to: "", min: "", max: "", page: 1
    },
    wallet: { q: "", kind: "", user: "", from: "", to: "", page: 1 },
    userDrawer: { publicId: "", tab: "orders", page: 1 },
    search: { q: "", results: null, flat: [], timer: null, open: false },
    services: { tab: "services", search: "", selected: new Set() },
    tickets: { status: "", priority: "", category: "", assigned: "", search: "", openId: "" },
    refills: { status: "pending" },
    audit: { entity_type: "", entity_id: "", actor: "", action: "", from: "", to: "" },
    lookups: { providers: null, categories: null, services: null, admins: null, canned: null }
  };

  const PLATFORMS = (window.DATA && DATA.platforms) || [];
  const TARGET_KINDS = ["profile", "post", "video", "channel", "group", "group_post", "story", "playlist"];
  const ORDER_STATUSES = [
    "pending", "in_progress", "awaiting", "completed", "partial",
    "refunded", "failed", "cancelled", "dead_letter"
  ];
  const TICKET_STATUSES = ["open", "pending_customer", "pending_staff", "resolved", "closed"];
  const TICKET_PRIORITIES = ["low", "normal", "high", "urgent"];
  const TICKET_CATEGORIES = ["order", "payment", "refill", "api", "account", "other"];
  const ROLES = ["customer", "reseller", "admin"];
  const WALLET_KINDS = [
    "deposit", "order_charge", "refund", "admin_credit", "admin_debit",
    "referral_commission"
  ];
  const NOTIFICATION_EVENTS = [
    "order.completed", "order.partial", "order.cancelled", "order.failed",
    "ticket.staff_reply", "deposit.approved", "deposit.rejected", "balance.low",
    "provider.low_balance", "order.stuck"
  ];

  /* ------------------------------------------------------------ utilities */
  function dt(value) {
    return value ? formatDate(value) : "—";
  }

  function shortId(value, length) {
    const text = String(value || "");
    const size = length || 10;
    return text.length > size ? text.slice(0, size) + "…" : text;
  }

  /* ------------------------------------------------- same ids / clipboard */
  function orderShortId(value) {
    return "#" + String(value || "").slice(0, 10);
  }

  function walletTid(value) {
    return "T-" + String(value);
  }

  function copyButton(value, label) {
    return '<button type="button" data-admin-action="copy" data-copy="' + escapeHtml(value == null ? "" : value) +
      '" data-copy-label="' + escapeHtml(label || "Value") +
      '" title="Copy" class="ml-1 inline-flex h-5 w-5 items-center justify-center rounded text-slate-400 transition hover:bg-slate-100 hover:text-blue-600">' +
      '<i class="fa-regular fa-copy text-[10px]"></i></button>';
  }

  async function copyText(value, label) {
    const text = String(value == null ? "" : value);
    if (!text) return;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const node = document.createElement("textarea");
        node.value = text;
        node.setAttribute("readonly", "");
        node.style.position = "fixed";
        node.style.opacity = "0";
        document.body.appendChild(node);
        node.select();
        document.execCommand("copy");
        node.remove();
      }
      toast((label || "Value") + " copied.", "success");
    } catch (err) {
      toast("Could not copy to the clipboard.", "error");
    }
  }

  /* ------------------------------------ customer-style labels (task 21) */
  const CUSTOMER_ORDER_LABELS = {
    pending: "Pending", in_progress: "In Progress", awaiting: "Processing",
    completed: "Completed", partial: "Partial", cancelled: "Canceled",
    canceled: "Canceled", refunded: "Refunded", failed: "Failed",
    dead_letter: "Failed"
  };
  const CUSTOMER_ORDER_STYLE = {
    pending: "bg-slate-100 text-slate-600 ring-slate-200",
    in_progress: "bg-blue-50 text-blue-700 ring-blue-200",
    awaiting: "bg-violet-50 text-violet-700 ring-violet-200",
    completed: "bg-emerald-50 text-emerald-700 ring-emerald-200",
    partial: "bg-amber-50 text-amber-700 ring-amber-200",
    cancelled: "bg-rose-50 text-rose-700 ring-rose-200",
    refunded: "bg-teal-50 text-teal-700 ring-teal-200",
    failed: "bg-rose-50 text-rose-700 ring-rose-200",
    dead_letter: "bg-rose-50 text-rose-700 ring-rose-200"
  };
  const CUSTOMER_PAYMENT_STATUS = {
    pending: ["Pending", "bg-amber-50 text-amber-700 ring-amber-200"],
    approved: ["Completed", "bg-emerald-50 text-emerald-700 ring-emerald-200"],
    rejected: ["Rejected", "bg-rose-50 text-rose-700 ring-rose-200"]
  };
  const CUSTOMER_TICKET_STATUS = {
    open: ["Open", "bg-blue-50 text-blue-700 ring-blue-200"],
    pending_staff: ["Awaiting us", "bg-amber-50 text-amber-700 ring-amber-200"],
    pending_customer: ["Awaiting you", "bg-violet-50 text-violet-700 ring-violet-200"],
    resolved: ["Resolved", "bg-emerald-50 text-emerald-700 ring-emerald-200"],
    closed: ["Closed", "bg-slate-100 text-slate-600 ring-slate-200"]
  };
  const WALLET_KIND_LABELS = {
    deposit: "Deposit", order_charge: "Order charge", refund: "Refund",
    admin_credit: "Admin credit", admin_debit: "Admin debit",
    referral_commission: "Referral commission"
  };

  function labelPill(label, className) {
    return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ' +
      className + '"><span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' +
      escapeHtml(label) + "</span>";
  }

  function customerOrderPill(value) {
    const key = String(value || "").toLowerCase();
    return labelPill(
      CUSTOMER_ORDER_LABELS[key] || titleCase(value),
      CUSTOMER_ORDER_STYLE[key] || CUSTOMER_ORDER_STYLE.pending
    );
  }

  function customerPaymentPill(value) {
    const key = String(value || "").toLowerCase();
    const pair = CUSTOMER_PAYMENT_STATUS[key] || [titleCase(value), "bg-slate-100 text-slate-600 ring-slate-200"];
    return labelPill(pair[0], pair[1]);
  }

  function customerTicketPill(value) {
    const key = String(value || "").toLowerCase();
    const pair = CUSTOMER_TICKET_STATUS[key] || [titleCase(value), "bg-slate-100 text-slate-600 ring-slate-200"];
    return labelPill(pair[0], pair[1]);
  }

  function walletKindLabel(value) {
    return WALLET_KIND_LABELS[String(value)] || titleCase(value);
  }

  function paginationHtml(action, page, total, pageSize) {
    const pages = Math.max(1, Math.ceil(total / pageSize));
    const current = Math.min(Math.max(1, Number(page) || 1), pages);
    const start = total ? (current - 1) * pageSize + 1 : 0;
    const end = Math.min(current * pageSize, total);
    return (
      '<div class="mt-4 flex flex-wrap items-center gap-2 text-[11px] text-slate-500">' +
      '<span>' + number(start) + "–" + number(end) + " of " + number(total) + "</span>" +
      '<span class="ml-auto">Page ' + current + " / " + pages + "</span>" +
      '<span class="flex gap-1.5">' +
      '<button type="button" data-admin-action="' + action + '" data-page="' + (current - 1) +
      '" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"' +
      (current <= 1 ? " disabled" : "") + ">Previous</button>" +
      '<button type="button" data-admin-action="' + action + '" data-page="' + (current + 1) +
      '" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"' +
      (current >= pages ? " disabled" : "") + ">Next</button></span></div>"
    );
  }

  function number(value) {
    return Number(value || 0).toLocaleString("en-US");
  }

  function percent(value) {
    return (Number(value) || 0).toFixed(2) + "%";
  }

  function label(text) {
    return titleCase(String(text || "").replace(/\./g, " "));
  }

  function statusClass(status) {
    const value = String(status || "");
    if (value === "completed" || value === "active" || value === "approved" || value === "resolved" || value === "sent" || value === "done" || value === "paid" || value === "available") {
      return "bg-emerald-50 text-emerald-700";
    }
    if (value === "pending" || value === "pending_customer" || value === "pending_staff" || value === "open" || value === "held") {
      return "bg-amber-50 text-amber-700";
    }
    if (value === "in_progress" || value === "awaiting" || value === "processing") {
      return "bg-blue-50 text-blue-700";
    }
    if (value === "failed" || value === "dead_letter" || value === "rejected" || value === "banned" || value === "urgent" || value === "high") {
      return "bg-rose-50 text-rose-700";
    }
    return "bg-slate-100 text-slate-600";
  }

  function pill(status, text) {
    return '<span class="inline-flex items-center rounded-full px-2 py-0.5 text-[10px] font-bold uppercase tracking-wide ' +
      statusClass(status) + '">' + escapeHtml(text || String(status || "").replace(/_/g, " ")) + "</span>";
  }

  function card(title, body, subtitle) {
    return (
      '<section class="rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
      '<div class="flex flex-wrap items-center gap-3 border-b border-slate-100 px-5 py-3.5">' +
      '<div class="min-w-0"><h2 class="text-sm font-extrabold text-ink">' + escapeHtml(title) + "</h2>" +
      (subtitle ? '<p class="mt-0.5 text-[11px] text-slate-400">' + escapeHtml(subtitle) + "</p>" : "") +
      "</div></div>" +
      '<div class="p-5">' + body + "</div></section>"
    );
  }

  function emptyRow(message) {
    return '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">' +
      escapeHtml(message) + "</div>";
  }

  function statCard(title, value, hint) {
    return (
      '<div class="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-sm">' +
      '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">' + escapeHtml(title) + "</div>" +
      '<div class="mt-1.5 text-xl font-extrabold tracking-tight text-ink">' + escapeHtml(value) + "</div>" +
      (hint ? '<div class="text-[11px] text-slate-400">' + escapeHtml(hint) + "</div>" : "") +
      "</div>"
    );
  }

  function table(headers, rows, options) {
    const opts = options || {};
    return (
      '<div class="overflow-x-auto">' +
      '<table class="w-full ' + (opts.width || "min-w-[720px]") + ' text-left">' +
      '<thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
      headers.map((header) => '<th class="px-4 py-2.5 font-semibold">' + escapeHtml(header) + "</th>").join("") +
      "</tr></thead><tbody>" + rows.join("") + "</tbody></table></div>"
    );
  }

  function td(html, extra) {
    return '<td class="px-4 py-3 align-middle ' + (extra || "") + '">' + (html == null ? "" : html) + "</td>";
  }

  function tr(cells, extra) {
    return '<tr class="border-t border-slate-100 ' + (extra || "") + '">' + cells.join("") + "</tr>";
  }

  function selectOptions(values, selected, labels) {
    return values.map((value) =>
      '<option value="' + escapeHtml(value) + '"' + (String(value) === String(selected) ? " selected" : "") + ">" +
      escapeHtml((labels && labels[value]) || label(value)) + "</option>"
    ).join("");
  }

  function field(labelText, control, hint) {
    return (
      '<label class="block min-w-0"><span class="mb-1.5 block text-xs font-semibold text-slate-500">' + escapeHtml(labelText) + "</span>" +
      control + (hint ? '<span class="mt-1 block text-[11px] text-slate-400">' + escapeHtml(hint) + "</span>" : "") + "</label>"
    );
  }

  const FIELD_CLASS =
    "w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-700 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50";

  function inputField(id, labelText, options) {
    const opts = options || {};
    return field(
      labelText,
      '<input id="' + id + '" type="' + (opts.type || "text") + '"' +
      (opts.value != null ? ' value="' + escapeHtml(opts.value) + '"' : "") +
      (opts.placeholder ? ' placeholder="' + escapeHtml(opts.placeholder) + '"' : "") +
      (opts.min != null ? ' min="' + escapeHtml(opts.min) + '"' : "") +
      (opts.max != null ? ' max="' + escapeHtml(opts.max) + '"' : "") +
      (opts.step != null ? ' step="' + escapeHtml(opts.step) + '"' : "") +
      ' class="' + FIELD_CLASS + '">',
      opts.hint
    );
  }

  function selectField(id, labelText, options, selected) {
    const html = options.map((option) =>
      '<option value="' + escapeHtml(option.value) + '"' +
      (String(option.value) === String(selected == null ? "" : selected) ? " selected" : "") + ">" +
      escapeHtml(option.label) + "</option>"
    ).join("");
    return field(labelText, '<select id="' + id + '" class="' + FIELD_CLASS + '">' + html + "</select>");
  }

  function errorBox(err) {
    return '<div class="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600">' +
      escapeHtml(errorText(err)) + "</div>";
  }

  function busy(message) {
    return '<div class="rounded-xl border border-slate-200 bg-white px-4 py-10 text-center text-sm text-slate-400">' +
      escapeHtml(message || "Loading…") + "</div>";
  }

  async function lookup(name) {
    if (ADMIN.lookups[name]) return ADMIN.lookups[name];
    const paths = {
      providers: "/admin/providers",
      categories: "/admin/categories",
      services: "/admin/services",
      admins: "/admin/users?role=admin&limit=500",
      canned: "/admin/canned-responses"
    };
    ADMIN.lookups[name] = await api.get(paths[name]);
    return ADMIN.lookups[name];
  }

  /* ------------------------------------------------------ confirm dialog */
  const confirmEls = {
    modal: null, title: null, message: null, fields: null,
    hint: null, error: null, submit: null
  };
  let confirmResolve = null;
  let confirmOnInput = null;

  function confirmSessionElements() {
    confirmEls.modal = $("confirmModal");
    confirmEls.title = $("confirmTitle");
    confirmEls.message = $("confirmMessage");
    confirmEls.fields = $("confirmFields");
    confirmEls.hint = $("confirmHint");
    confirmEls.error = $("confirmError");
    confirmEls.submit = $("confirmSubmit");
  }

  /**
   * Ask the operator to confirm. Resolves with the field values (an object) or
   * null when cancelled. ``config.fields`` is a list of
   * ``{ name, label, type, value, placeholder, min, max, options }``.
   */
  function confirmAction(config) {
    confirmSessionElements();
    const fields = (config.fields || []).map((item) => {
      const id = "confirmField_" + item.name;
      let control;
      if (item.type === "select") {
        control = '<select id="' + id + '" class="' + FIELD_CLASS + '">' +
          (item.options || []).map((option) =>
            '<option value="' + escapeHtml(option.value) + '"' +
            (String(option.value) === String(item.value == null ? "" : item.value) ? " selected" : "") + ">" +
            escapeHtml(option.label) + "</option>"
          ).join("") + "</select>";
      } else if (item.type === "textarea") {
        control = '<textarea id="' + id + '" rows="3" class="' + FIELD_CLASS + '" placeholder="' +
          escapeHtml(item.placeholder || "") + '">' + escapeHtml(item.value == null ? "" : item.value) + "</textarea>";
      } else {
        control = '<input id="' + id + '" type="' + (item.type || "text") + '" value="' +
          escapeHtml(item.value == null ? "" : item.value) + '"' +
          (item.placeholder ? ' placeholder="' + escapeHtml(item.placeholder) + '"' : "") +
          (item.min != null ? ' min="' + escapeHtml(item.min) + '"' : "") +
          (item.max != null ? ' max="' + escapeHtml(item.max) + '"' : "") +
          (item.step != null ? ' step="' + escapeHtml(item.step) + '"' : "") +
          ' class="' + FIELD_CLASS + '">';
      }
      return field(item.label, control, item.hint);
    }).join("");

    confirmEls.title.textContent = config.title || "Confirm";
    confirmEls.message.textContent = config.message || "";
    confirmEls.fields.innerHTML = fields;
    confirmEls.fields.classList.toggle("hidden", !fields);
    confirmEls.error.textContent = "";
    confirmEls.error.classList.add("hidden");
    confirmEls.submit.textContent = config.confirmLabel || "Confirm";
    confirmEls.submit.className =
      "flex-1 rounded-xl py-3 text-sm font-bold text-white " +
      (config.tone === "danger" ? "bg-rose-600 hover:bg-rose-700" : "bg-blue-600 hover:bg-blue-700");
    confirmOnInput = config.hint || null;
    renderConfirmHint();

    confirmEls.modal.classList.remove("hidden");
    confirmEls.modal.classList.add("flex");
    const first = confirmEls.fields.querySelector("input, select, textarea");
    if (first) setTimeout(() => first.focus(), 30);

    return new Promise((resolve) => { confirmResolve = resolve; });
  }

  function confirmValues() {
    const values = {};
    confirmEls.fields.querySelectorAll("[id^=confirmField_]").forEach((node) => {
      values[node.id.replace("confirmField_", "")] = node.value;
    });
    return values;
  }

  function renderConfirmHint() {
    if (!confirmEls.hint) return;
    const hint = confirmOnInput ? confirmOnInput(confirmValues()) : "";
    confirmEls.hint.textContent = hint || "";
    confirmEls.hint.classList.toggle("hidden", !hint);
  }

  function closeConfirm(result) {
    if (!confirmEls.modal) return;
    confirmEls.modal.classList.add("hidden");
    confirmEls.modal.classList.remove("flex");
    const resolve = confirmResolve;
    confirmResolve = null;
    confirmOnInput = null;
    if (resolve) resolve(result || null);
  }

  /* -------------------------------------------------------------- drawer */
  let drawerFooterHandler = null;

  function openDrawer(titleText, html, footer) {
    $("drawerTitle").textContent = titleText;
    $("drawerBody").innerHTML = html;
    const footerHost = $("drawerFooter");
    footerHost.innerHTML = footer || "";
    footerHost.classList.toggle("hidden", !footer);
    footerHost.classList.toggle("flex", !!footer);
    $("drawer").classList.remove("hidden");
    $("drawerOverlay").classList.remove("hidden");
    drawerFooterHandler = null;
  }

  function closeDrawer() {
    $("drawer").classList.add("hidden");
    $("drawerOverlay").classList.add("hidden");
    $("drawerFooter").classList.add("hidden");
    $("drawerFooter").classList.remove("flex");
    drawerFooterHandler = null;
  }

  /* -------------------------------------------------------------- routing */
  const VIEWS = {
    overview: viewOverview,
    users: viewUsers,
    deposits: viewDeposits,
    orders: viewOrders,
    services: viewServices,
    tickets: viewTickets,
    refills: viewRefills,
    reports: viewReports,
    audit: viewAudit,
    jobs: viewJobs
  };

  const TITLES = {
    overview: "Overview",
    users: "Users",
    deposits: "Deposits",
    orders: "Orders",
    services: "Services",
    tickets: "Tickets",
    refills: "Refills",
    reports: "Reports",
    audit: "Audit log",
    jobs: "Jobs"
  };

  function currentRoute() {
    const hash = location.hash.replace("#", "");
    return VIEWS[hash] ? hash : "overview";
  }

  async function renderAdminView() {
    closeAdminSearch();
    const route = currentRoute();
    ADMIN.route = route;
    const host = $("view");
    if (!host) return;
    document.querySelectorAll("[data-view]").forEach((link) => {
      const active = link.dataset.view === route;
      link.classList.toggle("bg-blue-50", active);
      link.classList.toggle("text-blue-600", active);
      link.classList.toggle("font-semibold", active);
      link.classList.toggle("text-slate-600", !active);
      const bar = link.querySelector("[data-bar]");
      if (bar) bar.classList.toggle("opacity-0", !active);
    });
    document.title = (TITLES[route] || "Admin") + " · " + BRAND;
    host.innerHTML = busy();
    try {
      await VIEWS[route](host);
    } catch (err) {
      host.innerHTML = card(TITLES[route] || "Admin", errorBox(err));
    }
    if (location.hash.replace("#", "") !== route) history.replaceState(null, "", "#" + route);
  }

  /* ------------------------------------------------------------- overview */
  function revenueChart(rows) {
    const width = 780;
    const height = 260;
    const padL = 56;
    const padR = 14;
    const padT = 16;
    const padB = 28;
    if (!rows.length) return emptyRow("No orders in this range yet.");
    const values = rows.flatMap((row) => [row.revenue_cents, row.profit_cents]);
    let min = Math.min(0, ...values);
    let max = Math.max(...values, 0);
    // An all-zero window still needs a readable scale (the chart stays flat).
    if (max <= 0) max = 1000;
    if (max === min) max = min + 1;
    const innerW = width - padL - padR;
    const innerH = height - padT - padB;
    const x = (index) => padL + (rows.length <= 1 ? innerW / 2 : (index * innerW) / (rows.length - 1));
    const y = (value) => padT + ((max - value) * innerH) / (max - min);
    const line = (key) =>
      rows.map((row, index) => (index ? "L" : "M") + x(index).toFixed(1) + " " + y(row[key]).toFixed(1)).join(" ");
    const area = (key) =>
      line(key) + " L" + x(rows.length - 1).toFixed(1) + " " + y(min).toFixed(1) +
      " L" + x(0).toFixed(1) + " " + y(min).toFixed(1) + " Z";

    const gridLines = [];
    for (let step = 0; step <= 4; step += 1) {
      const value = min + ((max - min) * step) / 4;
      const lineY = y(value).toFixed(1);
      gridLines.push(
        '<line x1="' + padL + '" y1="' + lineY + '" x2="' + (width - padR) + '" y2="' + lineY +
        '" stroke="#E2E8F0" stroke-width="1" stroke-dasharray="' + (step === 0 ? "0" : "3 3") + '"/>' +
        '<text x="' + (padL - 8) + '" y="' + (Number(lineY) + 3.5).toFixed(1) + '" text-anchor="end" font-size="9" fill="#94A3B8">' +
        escapeHtml(money(value)) + "</text>"
      );
    }
    const zeroY = min < 0 && max > 0 ? y(0) : null;
    const labels = rows.map((row, index) => {
      const every = Math.max(1, Math.ceil(rows.length / 8));
      if (index % every !== 0 && index !== rows.length - 1) return "";
      return '<text x="' + x(index).toFixed(1) + '" y="' + (height - 8) + '" text-anchor="middle" font-size="9" fill="#94A3B8">' +
        escapeHtml(String(row.date).slice(5)) + "</text>";
    }).join("");
    const dots = rows.map((row, index) =>
      '<circle cx="' + x(index).toFixed(1) + '" cy="' + y(row.revenue_cents).toFixed(1) + '" r="2.2" fill="#2563EB">' +
      "<title>" + escapeHtml(row.date + " · revenue " + money(row.revenue_cents) + " · profit " + money(row.profit_cents)) +
      "</title></circle>"
    ).join("");

    return (
      '<svg viewBox="0 0 ' + width + " " + height + '" class="h-64 w-full" role="img" aria-label="Revenue and profit per day">' +
      '<defs><linearGradient id="revFill" x1="0" y1="0" x2="0" y2="1">' +
      '<stop offset="0%" stop-color="#2563EB" stop-opacity="0.18"/>' +
      '<stop offset="100%" stop-color="#2563EB" stop-opacity="0"/>' +
      "</linearGradient></defs>" +
      gridLines.join("") +
      (zeroY != null ? '<line x1="' + padL + '" y1="' + zeroY.toFixed(1) + '" x2="' + (width - padR) + '" y2="' + zeroY.toFixed(1) + '" stroke="#94A3B8" stroke-width="1"/>' : "") +
      '<path d="' + area("revenue_cents") + '" fill="url(#revFill)"/>' +
      '<path d="' + line("revenue_cents") + '" fill="none" stroke="#2563EB" stroke-width="2" stroke-linejoin="round"/>' +
      '<path d="' + line("profit_cents") + '" fill="none" stroke="#10B981" stroke-width="2" stroke-dasharray="5 3" stroke-linejoin="round"/>' +
      dots + labels +
      "</svg>" +
      '<div class="mt-2 flex items-center gap-4 text-[11px] text-slate-500">' +
      '<span class="inline-flex items-center gap-1.5"><span class="h-0.5 w-4 rounded bg-blue-600"></span>Revenue</span>' +
      '<span class="inline-flex items-center gap-1.5"><span class="h-0.5 w-4 rounded bg-emerald-500"></span>Profit</span>' +
      "</div>"
    );
  }

  async function viewOverview(host) {
    const [summary, daily, ops] = await Promise.all([
      api.get("/admin/analytics/summary"),
      api.get("/admin/analytics/daily"),
      api.get("/admin/analytics/ops")
    ]);

    const warnings = [];
    if (ops.awaiting_over_24h > 0) warnings.push("orders >24h awaiting: " + number(ops.awaiting_over_24h));
    if (ops.dead_letter > 0) warnings.push("dead-letter orders: " + number(ops.dead_letter));
    if (ops.failed_last_24h > 0) warnings.push("failed in the last 24h: " + number(ops.failed_last_24h));
    if (ops.pending_deposits > 0) warnings.push("pending deposits: " + number(ops.pending_deposits));
    if (ops.pending_refills > 0) warnings.push("pending refills: " + number(ops.pending_refills));
    if (ops.open_tickets > 0) warnings.push("open tickets: " + number(ops.open_tickets));
    (ops.providers || []).forEach((provider) => {
      if (provider.last_error) warnings.push("provider " + provider.code + ": " + provider.last_error);
      else if (provider.balance_cents != null && provider.enabled && provider.balance_cents < 2000) {
        warnings.push("provider " + provider.code + " low balance: " + money(provider.balance_cents));
      }
    });

    const cards = [
      statCard("Revenue", money(summary.revenue_cents), summary.range.days + " days"),
      statCard("Profit", money(summary.profit_cents), "margin " + percent(summary.margin_pct)),
      statCard("Cost", money(summary.cost_cents), "provider cost"),
      statCard("Orders", number(summary.orders), "avg " + money(summary.average_order_value_cents)),
      statCard("New users", number(summary.new_users), "registered"),
      statCard("Active buyers", number(summary.active_buyers), "ordered"),
      statCard("Deposits", money(summary.approved_deposits_cents), "approved"),
      statCard("Refunds", money(summary.refunds_cents), "returned")
    ].join("");

    const warningHtml = warnings.length
      ? '<ul class="space-y-2">' + warnings.map((warning) =>
          '<li class="flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-700">' +
          '<i class="fa-solid fa-triangle-exclamation mt-0.5"></i><span>' + escapeHtml(warning) + "</span></li>"
        ).join("") + "</ul>"
      : '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-6 text-center text-xs text-slate-400">Nothing needs attention right now.</div>';

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header class="flex flex-wrap items-end gap-3"><div>' +
      '<h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Overview</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Revenue, profit and the operator signals that need a human today.</p></div>' +
      '<button type="button" data-admin-action="refresh" class="ml-auto rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">' +
      '<i class="fa-solid fa-rotate mr-1"></i>Refresh</button></header>' +
      '<div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">' + cards + "</div>" +
      '<div class="grid gap-5 xl:grid-cols-[minmax(0,1fr)_360px]">' +
      card("Revenue and profit (last 30 days)", revenueChart(daily), "Per calendar day, zero-filled") +
      card("Needs attention", warningHtml) +
      "</div></div>";
  }

  /* ---------------------------------------------------------------- users */
  async function viewUsers(host) {
    const query = new URLSearchParams({ limit: "100" });
    if (ADMIN.users.search.trim()) query.set("search", ADMIN.users.search.trim());
    if (ADMIN.users.role) query.set("role", ADMIN.users.role);
    if (ADMIN.users.status) query.set("status", ADMIN.users.status);
    const users = await api.get("/admin/users?" + query.toString());

    const rows = users.map((user) =>
      tr([
        td('<button type="button" data-admin-action="user-open" data-id="' + escapeHtml(user.public_id) + '" class="text-left">' +
          '<span class="block text-sm font-semibold text-ink">' + escapeHtml(user.username) + "</span>" +
          '<span class="block text-[11px] text-slate-400">' + escapeHtml(user.email) + "</span></button>"),
        td(pill(user.role, user.role)),
        td(pill(user.status, user.status)),
        td('<span class="font-semibold text-ink">' + money(user.balance_cents) + "</span>"),
        td(money(user.total_spent_cents)),
        td(number(user.order_count)),
        td('<span class="text-xs text-slate-500">' + dt(user.created_at) + "</span>"),
        td('<button type="button" data-admin-action="user-open" data-id="' + escapeHtml(user.public_id) +
          '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Open</button>')
      ])
    );

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Users</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Search accounts, open one for its orders and wallet, then act on it.</p></header>' +
      card("Accounts", 
        '<div class="flex flex-wrap items-end gap-2">' +
        '<label class="min-w-[200px] flex-1"><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Search</span>' +
        '<input id="userSearch" type="search" value="' + escapeHtml(ADMIN.users.search) + '" placeholder="username, email or id" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Role</span>' +
        '<select id="userRole" class="' + FIELD_CLASS + '"><option value="">All roles</option>' + selectOptions(ROLES, ADMIN.users.role) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Status</span>' +
        '<select id="userStatus" class="' + FIELD_CLASS + '"><option value="">Any status</option>' +
        selectOptions(["active", "banned"], ADMIN.users.status) + "</select></label>" +
        '<button type="button" data-admin-action="user-search" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Search</button>' +
        "</div>" +
        '<div class="mt-4">' + (users.length
          ? table(["Account", "Role", "Status", "Balance", "Spent", "Orders", "Joined", ""], rows)
          : emptyRow("No users match those filters.")) + "</div>",
        users.length + " account(s)") +
      "</div>";
  }

  function userDrawerItems(user, tab) {
    const items = Array.isArray(user.items) ? user.items : [];
    if (!items.length) {
      const emptyLabels = {
        orders: "No orders yet.",
        payments: "No payments yet.",
        wallet: "No wallet activity yet.",
        tickets: "No tickets yet."
      };
      return emptyRow(emptyLabels[tab] || "Nothing here.");
    }
    if (tab === "orders") {
      const rows = items.map((order) =>
        tr([
          td('<button type="button" data-admin-action="order-open" data-id="' + escapeHtml(order.public_id) +
            '" title="' + escapeHtml(order.public_id) + '" class="font-mono text-[11px] font-bold text-blue-600 hover:underline">' +
            escapeHtml(order.short_id || orderShortId(order.public_id)) + "</button>" + copyButton(order.public_id, "Order ID")),
          td('<span class="block text-xs font-semibold text-ink">' + escapeHtml(order.service_name || order.service_code) + "</span>" +
            '<span class="block text-[10px] text-slate-400">' + number(order.quantity) + " units · " + escapeHtml(order.service_code) + "</span>"),
          td('<a href="' + escapeHtml(order.target_url) + '" target="_blank" rel="noopener noreferrer" class="block max-w-[220px] break-all text-[11px] text-blue-600 hover:underline">' +
            escapeHtml(order.target_url) + "</a>"),
          td('<span class="font-semibold text-ink">' + money(order.charge_cents) + "</span>" +
            (Number(order.refunded_cents) > 0 ? '<span class="block text-[10px] text-emerald-600">' + money(order.refunded_cents) + " refunded</span>" : "")),
          td(customerOrderPill(order.status)),
          td('<button type="button" data-admin-action="order-open" data-id="' + escapeHtml(order.public_id) +
            '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Open</button>')
        ])
      );
      return table(["ID", "Service", "Link", "Charge", "Status", "Action"], rows, { width: "min-w-[860px]" });
    }
    if (tab === "payments") {
      const rows = items.map((deposit) =>
        tr([
          td('<button type="button" data-admin-action="payment-open" data-id="' + deposit.id +
            '" class="font-mono text-[11px] font-bold text-blue-600 hover:underline">' +
            escapeHtml(deposit.public_id || "—") + "</button>" + copyButton(deposit.public_id || "", "Payment ID")),
          td('<span class="text-[11px] text-slate-500">' + dt(deposit.created_at) + "</span>"),
          td(escapeHtml(deposit.method || "—")),
          td('<span class="font-semibold text-ink">' + money(deposit.amount_cents) + "</span>"),
          td('<span class="text-emerald-700">' + (Number(deposit.bonus_cents) > 0 ? "+" + money(deposit.bonus_cents) : "—") + "</span>"),
          td('<span class="font-bold text-ink">' + (deposit.status === "approved" ? money(deposit.added_cents || 0) : "—") + "</span>"),
          td(customerPaymentPill(deposit.status))
        ])
      );
      return table(["Payment ID", "Date", "Method", "Paid", "Bonus", "Added to balance", "Status"], rows, { width: "min-w-[860px]" });
    }
    if (tab === "wallet") {
      const rows = items.map((tx) =>
        tr([
          td('<span class="font-mono text-[11px] font-bold text-slate-600">' + escapeHtml(tx.t_id || walletTid(tx.id)) + "</span>" +
            copyButton(tx.t_id || walletTid(tx.id), "Transaction ID")),
          td('<span class="text-[11px] text-slate-500">' + dt(tx.created_at) + "</span>"),
          td(escapeHtml(walletKindLabel(tx.kind))),
          td('<span class="font-semibold ' + (Number(tx.amount_cents) < 0 ? "text-rose-600" : "text-emerald-600") + '">' +
            (Number(tx.amount_cents) > 0 ? "+" : "") + money(tx.amount_cents) + "</span>"),
          td(money(tx.balance_after_cents)),
          td('<span class="text-[11px] text-slate-500">' + escapeHtml(tx.note || "—") + "</span>")
        ])
      );
      return table(["T-ID", "Date", "Type", "Amount", "Balance after", "Note"], rows, { width: "min-w-[700px]" });
    }
    const ticketRows = items.map((ticket) =>
      tr([
        td('<button type="button" data-admin-action="search-open" data-type="ticket" data-id="' +
          escapeHtml(ticket.public_id) + '" class="font-mono text-[11px] font-bold text-blue-600 hover:underline">' +
          escapeHtml("#" + String(ticket.public_id).slice(0, 8)) + "</button>" + copyButton(ticket.public_id, "Ticket ID")),
        td(escapeHtml(ticket.subject)),
        td(escapeHtml(label(ticket.category))),
        td(customerTicketPill(ticket.status)),
        td(pill(ticket.priority, ticket.priority)),
        td('<span class="text-[11px] text-slate-400">' + dt(ticket.updated_at) + "</span>")
      ])
    );
    return table(["Ticket", "Subject", "Category", "Status", "Priority", "Updated"], ticketRows, { width: "min-w-[760px]" });
  }

  async function openUserDrawer(publicId, options) {
    const state = ADMIN.userDrawer;
    if (state.publicId !== publicId) {
      state.publicId = publicId;
      state.tab = "orders";
      state.page = 1;
    }
    if (options && options.tab) {
      state.tab = options.tab;
      state.page = 1;
    }
    if (options && options.page != null) {
      state.page = Math.max(1, Number(options.page) || 1);
    }
    const pageSize = 25;
    const page = Math.max(1, Number(state.page) || 1);
    openDrawer("User", busy("Loading…"), "");
    try {
      const query = new URLSearchParams({
        tab: state.tab,
        limit: String(pageSize),
        offset: String((page - 1) * pageSize)
      });
      const user = await api.get("/admin/users/" + encodeURIComponent(publicId) + "?" + query.toString());
      const counts = user.counts || {};
      const tabs = [
        { key: "orders", label: "Orders", count: counts.orders || 0 },
        { key: "payments", label: "Payments", count: counts.payments || 0 },
        { key: "wallet", label: "Wallet", count: counts.wallet || 0 },
        { key: "tickets", label: "Tickets", count: counts.tickets || 0 }
      ];
      const tabButtons = tabs.map((item) =>
        '<button type="button" data-admin-action="user-tab" data-id="' + escapeHtml(user.public_id) +
        '" data-tab="' + item.key + '" class="inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-bold transition ' +
        (item.key === user.tab ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200") + '">' +
        escapeHtml(item.label) + ' <span class="opacity-70">' + number(item.count) + "</span></button>"
      ).join("");

      const body =
        '<div class="space-y-4">' +
        '<div class="flex items-start gap-3">' +
        '<span class="grid h-12 w-12 place-items-center rounded-2xl bg-blue-100 text-lg font-extrabold text-blue-700">' +
        escapeHtml(avatarInitial(user)) + "</span><div class='min-w-0'>" +
        '<div class="text-base font-extrabold text-ink">' + escapeHtml(user.username) + "</div>" +
        '<div class="truncate text-xs text-slate-400">' + escapeHtml(user.email) + " · " + escapeHtml(user.public_id) + "</div>" +
        '<div class="mt-1 flex flex-wrap gap-1">' + pill(user.role, user.role) + pill(user.status, user.status) + "</div>" +
        '<div class="mt-2 flex flex-wrap gap-1.5">' +
        '<button type="button" data-admin-action="copy" data-copy="' + escapeHtml(user.username) +
        '" data-copy-label="Username" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">' +
        '<i class="fa-regular fa-copy mr-1"></i>Copy username</button>' +
        '<button type="button" data-admin-action="copy" data-copy="' + escapeHtml(user.email) +
        '" data-copy-label="Email" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">' +
        '<i class="fa-regular fa-copy mr-1"></i>Copy email</button>' +
        copyButton(user.public_id, "User ID") +
        "</div></div></div>" +
        '<div class="grid grid-cols-2 gap-2 sm:grid-cols-4">' +
        statCard("Balance", money(user.balance_cents)) +
        statCard("Spent", money(user.total_spent_cents)) +
        statCard("Orders", number(user.order_count)) +
        statCard("Joined", dt(user.created_at).slice(0, 10)) +
        "</div>" +
        '<div class="rounded-2xl border border-slate-200 p-3">' +
        '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Actions</div>' +
        '<div class="mt-2 flex flex-wrap gap-2">' +
        (user.status === "banned"
          ? '<button type="button" data-admin-action="user-unban" data-id="' + escapeHtml(user.public_id) + '" class="rounded-xl bg-emerald-500 px-3 py-2 text-xs font-bold text-white hover:bg-emerald-600">Unban</button>'
          : '<button type="button" data-admin-action="user-ban" data-id="' + escapeHtml(user.public_id) + '" data-name="' + escapeHtml(user.username) + '" class="rounded-xl bg-rose-500 px-3 py-2 text-xs font-bold text-white hover:bg-rose-600">Ban</button>') +
        '<button type="button" data-admin-action="user-role" data-id="' + escapeHtml(user.public_id) + '" data-name="' + escapeHtml(user.username) + '" data-role="' + escapeHtml(user.role) + '" class="rounded-xl border border-slate-200 px-3 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Change role</button>' +
        '<button type="button" data-admin-action="user-balance" data-id="' + escapeHtml(user.public_id) + '" data-name="' + escapeHtml(user.username) + '" data-balance="' + escapeHtml(String(user.balance_cents)) + '" class="rounded-xl border border-slate-200 px-3 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Adjust balance</button>' +
        "</div></div>" +
        '<div class="flex flex-wrap gap-1.5">' + tabButtons + "</div>" +
        '<div>' + userDrawerItems(user, user.tab) +
        paginationHtml("user-page", page, Number(user.total) || 0, pageSize) + "</div>" +
        "</div>";
      openDrawer(user.username, body, "");
    } catch (err) {
      openDrawer("User", errorBox(err), "");
    }
  }

  async function openOrderDrawer(publicId) {
    openDrawer("Order", busy("Loading…"), "");
    try {
      const order = await api.get("/admin/orders/" + encodeURIComponent(publicId));
      const row = (name, value) =>
        '<div class="flex justify-between gap-3 border-b border-slate-100 py-2 text-xs">' +
        '<dt class="text-slate-500">' + escapeHtml(name) + "</dt>" +
        '<dd class="min-w-0 break-words text-right font-semibold text-ink">' + value + "</dd></div>";
      const body =
        '<div class="space-y-4">' +
        '<div class="flex flex-wrap items-center gap-2">' +
        '<span class="font-mono text-sm font-extrabold text-ink" title="' + escapeHtml(order.public_id) + '">' +
        escapeHtml(order.short_id || orderShortId(order.public_id)) + "</span>" +
        copyButton(order.public_id, "Order ID") + customerOrderPill(order.status) + "</div>" +
        '<div class="rounded-2xl border border-slate-200 p-3">' +
        '<div class="flex flex-wrap items-center gap-2">' +
        '<button type="button" data-admin-action="user-open" data-id="' + escapeHtml(order.user_public_id || "") +
        '" class="rounded-lg bg-blue-600 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-blue-700">Open user</button>' +
        '<span class="text-xs text-slate-500">' + escapeHtml(order.username || "—") + " · " + escapeHtml(order.email || "") + "</span></div>" +
        '<dl class="mt-2">' +
        row("Full order id", '<span class="font-mono text-[11px]">' + escapeHtml(order.public_id) + "</span>") +
        row("Service", escapeHtml(order.service_name || order.service_code) + ' <span class="text-[10px] text-slate-400">' + escapeHtml(order.service_code) + "</span>") +
        row("Platform", escapeHtml(order.platform)) +
        row("Link", '<a href="' + escapeHtml(order.target_url) + '" target="_blank" rel="noopener noreferrer" class="text-blue-600 hover:underline">' + escapeHtml(order.target_url) + "</a>") +
        row("Quantity", number(order.quantity)) +
        row("Charge", money(order.charge_cents)) +
        row("Refunded", money(order.refunded_cents)) +
        row("Delivered", order.delivered_quantity == null ? "—" : number(order.delivered_quantity)) +
        row("Provider reference", escapeHtml(order.provider_ref || "—")) +
        row("External reference", escapeHtml(order.external_ref || "—")) +
        row("Attempts", number(order.attempts) + " / " + number(order.max_attempts)) +
        row("Created", escapeHtml(dt(order.created_at))) +
        row("Updated", escapeHtml(dt(order.updated_at))) +
        row("Completed", escapeHtml(dt(order.completed_at))) +
        "</dl>" +
        (order.last_error ? '<p class="mt-2 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] text-rose-600">' + escapeHtml(order.last_error) + "</p>" : "") +
        "</div></div>";
      openDrawer(order.short_id || orderShortId(order.public_id), body, "");
    } catch (err) {
      openDrawer("Order", errorBox(err), "");
    }
  }

  async function openPaymentDrawer(depositId) {
    openDrawer("Payment", busy("Loading…"), "");
    try {
      const deposit = await api.get("/admin/deposits/" + encodeURIComponent(depositId));
      const row = (name, value) =>
        '<div class="flex justify-between gap-3 border-b border-slate-100 py-2 text-xs">' +
        '<dt class="text-slate-500">' + escapeHtml(name) + "</dt>" +
        '<dd class="min-w-0 break-words text-right font-semibold text-ink">' + value + "</dd></div>";
      const body =
        '<div class="space-y-4">' +
        '<div class="flex flex-wrap items-center gap-2">' +
        '<span class="font-mono text-sm font-extrabold text-ink">' + escapeHtml(deposit.public_id || "—") + "</span>" +
        copyButton(deposit.public_id || "", "Payment ID") + customerPaymentPill(deposit.status) + "</div>" +
        '<div class="rounded-2xl border border-slate-200 p-3">' +
        '<div class="flex flex-wrap items-center gap-2">' +
        '<button type="button" data-admin-action="user-open" data-id="' + escapeHtml(deposit.user_public_id || "") +
        '" class="rounded-lg bg-blue-600 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-blue-700">Open user</button>' +
        '<span class="text-xs text-slate-500">' + escapeHtml(deposit.username || "—") + " · " + escapeHtml(deposit.email || "") + "</span></div>" +
        '<dl class="mt-2">' +
        row("Payment id", '<span class="font-mono text-[11px]">' + escapeHtml(deposit.public_id || "—") + "</span>") +
        row("Date", escapeHtml(dt(deposit.created_at))) +
        row("Method", escapeHtml(label(deposit.method)) + (deposit.method_code ? ' <span class="text-[10px] text-slate-400">' + escapeHtml(deposit.method_code) + "</span>" : "")) +
        row("Paid", money(deposit.amount_cents)) +
        row("Bonus", Number(deposit.bonus_cents) > 0 ? "+" + money(deposit.bonus_cents) : "—") +
        row("Added to balance", deposit.status === "approved" ? money(deposit.added_cents || 0) : "—") +
        row("Transfer reference", escapeHtml(deposit.reference || "—")) +
        row("Admin note", escapeHtml(deposit.note || "—")) +
        row("Decided by", escapeHtml(deposit.decided_by || "—")) +
        row("Decided at", escapeHtml(dt(deposit.decided_at))) +
        "</dl></div></div>";
      openDrawer(deposit.public_id || "Payment", body, "");
    } catch (err) {
      openDrawer("Payment", errorBox(err), "");
    }
  }

  async function runUserAction(action, target) {
    const publicId = target.dataset.id;
    if (!publicId) return;
    try {
      if (action === "user-ban") {
        const values = await confirmAction({
          title: "Ban " + target.dataset.name,
          message: "The account is blocked immediately and every session it holds is dropped. A reason is required.",
          confirmLabel: "Ban account",
          tone: "danger",
          fields: [{ name: "reason", label: "Reason", placeholder: "why this account is banned" }]
        });
        if (!values) return;
        const result = await api.post("/admin/users/" + encodeURIComponent(publicId) + "/ban", { reason: values.reason });
        toast("Banned " + target.dataset.name + " (" + result.sessions_deleted + " session(s) dropped).", "success");
      }
      if (action === "user-unban") {
        const ok = await confirmAction({
          title: "Unban account",
          message: "The account becomes active again. Its old sessions are not restored.",
          confirmLabel: "Unban"
        });
        if (!ok) return;
        await api.post("/admin/users/" + encodeURIComponent(publicId) + "/unban");
        toast("Account unbanned.", "success");
      }
      if (action === "user-role") {
        const values = await confirmAction({
          title: "Change role for " + target.dataset.name,
          message: "Roles decide pricing and access. At least one active admin must remain.",
          confirmLabel: "Save role",
          fields: [{
            name: "role", label: "Role", type: "select",
            value: target.dataset.role,
            options: ROLES.map((role) => ({ value: role, label: label(role) }))
          }]
        });
        if (!values) return;
        const result = await api.post("/admin/users/" + encodeURIComponent(publicId) + "/role", { role: values.role });
        toast("Role is now " + result.role + ".", "success");
      }
      if (action === "user-balance") {
        const current = Number(target.dataset.balance) || 0;
        const values = await confirmAction({
          title: "Adjust balance for " + target.dataset.name,
          message: "Positive amounts credit the wallet, negative amounts debit it. A note is required.",
          confirmLabel: "Apply adjustment",
          fields: [
            { name: "amount", label: "Amount (USD, e.g. 10.50 or -5)", type: "number", step: "0.01", placeholder: "0.00" },
            { name: "note", label: "Note", placeholder: "reason for the adjustment" }
          ],
          hint: (values) => {
            const cents = Math.round(Number(values.amount) * 100);
            if (!values.amount || !Number.isFinite(cents) || cents === 0) return "";
            return "New balance: " + money(current + cents) + " (was " + money(current) + ")";
          }
        });
        if (!values) return;
        const amountCents = Math.round(Number(values.amount) * 100);
        if (!Number.isInteger(amountCents) || amountCents === 0) {
          toast("Enter a non-zero amount.", "error");
          return;
        }
        const result = await api.post("/admin/users/" + encodeURIComponent(publicId) + "/balance", {
          amount_cents: amountCents,
          note: values.note
        });
        toast("Balance is now " + money(result.balance_cents) + ".", "success");
      }
    } catch (err) {
      toast(errorText(err), "error");
    }
    openUserDrawer(publicId);
  }

  /* ------------------------------------------------------------- deposits */
  function depositTabs(tab) {
    const tabs = [
      { key: "deposits", label: "Deposits" },
      { key: "payment-methods", label: "Payment methods" },
      { key: "wallet", label: "Wallet" }
    ];
    return '<div class="inline-flex flex-wrap gap-1 rounded-full bg-slate-100 p-1.5">' +
      tabs.map((item) =>
        '<button type="button" data-admin-action="deposits-tab" data-tab="' + item.key + '" class="rounded-full px-3.5 py-1.5 text-xs font-bold transition ' +
        (item.key === tab ? "bg-white text-blue-600 shadow-sm" : "text-slate-500 hover:text-slate-700") + '">' +
        escapeHtml(item.label) + "</button>"
      ).join("") + "</div>";
  }

  function depositsHeader(tab) {
    return (
      '<header class="flex flex-wrap items-end gap-3"><div>' +
      '<h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Deposits</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Approve payments and manage the methods customers can choose.</p></div>' +
      '<div class="ml-auto">' + depositTabs(tab) + "</div></header>"
    );
  }

  async function viewDeposits(host) {
    const tab = ADMIN.deposits.tab === "payment-methods" ? "payment-methods" : "deposits";
    if (tab === "payment-methods") {
      await viewPaymentMethods(host);
      return;
    }
    if (ADMIN.deposits.tab === "wallet") {
      await viewWalletTransactions(host);
      return;
    }
    const state = ADMIN.deposits;
    const page = Math.max(1, Number(state.page) || 1);
    const pageSize = 50;
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String((page - 1) * pageSize)
    });
    if (state.status) query.set("status", state.status);
    if (state.q.trim()) query.set("q", state.q.trim());
    if (state.method_code.trim()) query.set("method_code", state.method_code.trim());
    if (state.user.trim()) query.set("user", state.user.trim());
    if (state.from) query.set("from", state.from);
    if (state.to) query.set("to", state.to);
    const minCents = state.min === "" ? null : Math.round(Number(state.min) * 100);
    const maxCents = state.max === "" ? null : Math.round(Number(state.max) * 100);
    if (minCents != null && Number.isFinite(minCents)) query.set("min_cents", String(minCents));
    if (maxCents != null && Number.isFinite(maxCents)) query.set("max_cents", String(maxCents));
    const data = await api.get("/admin/deposits?" + query.toString());
    const deposits = Array.isArray(data.deposits) ? data.deposits : [];
    const total = Number(data.total) || 0;
    const counts = data.counts || {};

    const rows = deposits.map((deposit) =>
      tr([
        td('<span class="font-mono text-xs font-bold text-slate-600">' + escapeHtml(deposit.public_id || "—") + "</span>" +
          copyButton(deposit.public_id || "", "Payment ID")),
        td('<span class="text-[11px] text-slate-500">' + dt(deposit.created_at) + "</span>"),
        td('<span class="block text-xs font-semibold text-ink">' + escapeHtml(deposit.username || "—") + "</span>" +
          '<span class="block text-[10px] text-slate-400">' + escapeHtml(deposit.email || "") + "</span>"),
        td('<span class="font-extrabold text-ink">' + money(deposit.amount_cents) + "</span>"),
          td(escapeHtml(deposit.method || "—")),
        td('<span class="text-xs font-semibold text-emerald-700">' +
          (Number(deposit.bonus_cents) > 0 ? "+" + money(deposit.bonus_cents) : "—") + "</span>"),
        td('<span class="text-xs font-bold text-ink">' +
          (deposit.status === "approved" ? money(deposit.added_cents || 0) : "—") + "</span>"),
        td(customerPaymentPill(deposit.status)),
        td('<span class="text-[11px] text-slate-500">' + escapeHtml(deposit.reference || "—") + "</span>"),
        td('<span class="block text-[11px] font-semibold text-slate-600">' + escapeHtml(deposit.decided_by || "—") + "</span>" +
          (deposit.decided_at ? '<span class="block text-[10px] text-slate-400">' + dt(deposit.decided_at) + "</span>" : "") +
          (deposit.note ? '<span class="block text-[10px] text-rose-600">' + escapeHtml(deposit.note) + "</span>" : "")),
        td(deposit.status === "pending"
          ? '<div class="flex gap-1.5">' +
            '<button type="button" data-admin-action="deposit-approve" data-id="' + deposit.id + '" data-user="' + escapeHtml(deposit.username || "") +
            '" data-amount="' + deposit.amount_cents + '" class="rounded-lg bg-emerald-500 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-emerald-600">Approve</button>' +
            '<button type="button" data-admin-action="deposit-reject" data-id="' + deposit.id + '" data-user="' + escapeHtml(deposit.username || "") +
            '" data-amount="' + deposit.amount_cents + '" class="rounded-lg bg-rose-500 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-rose-600">Reject</button>' +
            "</div>"
          : '<button type="button" data-admin-action="payment-open" data-id="' + deposit.id +
            '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Open</button>')
      ])
    );

    const countBadges =
      '<div class="mb-3 flex flex-wrap gap-2">' +
      '<span class="rounded-full bg-amber-50 px-2.5 py-1 text-[11px] font-bold text-amber-700">Pending ' + number(counts.pending || 0) + "</span>" +
      '<span class="rounded-full bg-emerald-50 px-2.5 py-1 text-[11px] font-bold text-emerald-700">Completed ' + number(counts.approved || 0) + "</span>" +
      '<span class="rounded-full bg-rose-50 px-2.5 py-1 text-[11px] font-bold text-rose-700">Rejected ' + number(counts.rejected || 0) + "</span></div>";

    host.innerHTML =
      '<div class="space-y-5">' +
      depositsHeader(tab) +
      card("Deposit requests",
        countBadges +
        '<div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">' +
        '<label class="min-w-[180px]"><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Search</span>' +
        '<input id="depositQ" value="' + escapeHtml(state.q) + '" placeholder="F-10001, 10001, email, reference" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Status</span>' +
        '<select id="depositStatus" class="' + FIELD_CLASS + '"><option value="">All</option>' +
        selectOptions(["pending", "approved", "rejected"], state.status) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">User</span>' +
        '<input id="depositUser" value="' + escapeHtml(state.user) + '" placeholder="username, email or id" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Method code</span>' +
        '<input id="depositMethodCode" value="' + escapeHtml(state.method_code) + '" placeholder="bank_transfer" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">From</span>' +
        '<input id="depositFrom" type="date" value="' + escapeHtml(state.from) + '" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">To</span>' +
        '<input id="depositTo" type="date" value="' + escapeHtml(state.to) + '" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Min paid ($)</span>' +
        '<input id="depositMin" type="number" min="0" step="0.01" value="' + escapeHtml(state.min) + '" placeholder="0.00" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Max paid ($)</span>' +
        '<input id="depositMax" type="number" min="0" step="0.01" value="' + escapeHtml(state.max) + '" placeholder="0.00" class="' + FIELD_CLASS + '"></label>' +
        "</div>" +
        '<div class="mt-3 flex gap-2"><button type="button" data-admin-action="deposit-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Filter</button>' +
        '<button type="button" data-admin-action="deposit-reset" class="rounded-xl border border-slate-200 px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Reset</button></div>' +
        '<div class="mt-4">' + (deposits.length
          ? table(["Payment ID", "Date", "User", "Paid", "Method", "Bonus", "Added", "Status", "Reference", "Decision", "Actions"], rows, { width: "min-w-[1500px]" })
          : emptyRow("No deposit requests for this filter.")) +
        paginationHtml("deposit-page", page, total, pageSize) + "</div>",
        total + " request(s)") +
      "</div>";
  }

  async function viewPaymentMethods(host) {
    const methods = await api.get("/admin/payment-methods");
    const rows = methods.map((method) =>
      tr([
        td('<span class="block text-xs font-semibold text-ink">' + escapeHtml(method.name) + "</span>" +
          '<span class="block font-mono text-[10px] text-slate-400">' + escapeHtml(method.code) + "</span>"),
        td(pill(method.kind, method.kind === "gateway" ? "gateway (off)" : "manual")),
        td(money(method.min_cents)),
        td(Number(method.bonus_bps) > 0
          ? '<span class="font-semibold text-emerald-700">+' + (Number(method.bonus_bps) / 100) + "%</span>"
          : '<span class="text-slate-300">—</span>'),
        td(pill(method.enabled ? "active" : "disabled", method.enabled ? "enabled" : "disabled")),
        td(number(method.sort_order)),
        td('<button type="button" data-admin-action="payment-method-toggle" data-code="' + escapeHtml(method.code) +
          '" data-enabled="' + (method.enabled ? "1" : "0") + '" class="relative h-5 w-9 rounded-full transition ' +
          (method.enabled ? "bg-emerald-500" : "bg-slate-300") + '"><span class="absolute top-0.5 h-4 w-4 rounded-full bg-white transition ' +
          (method.enabled ? "left-4" : "left-0.5") + '"></span></button>'),
        td('<button type="button" data-admin-action="payment-method-edit" data-code="' + escapeHtml(method.code) +
          '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Edit</button>')
      ])
    );

    host.innerHTML =
      '<div class="space-y-5">' +
      depositsHeader("payment-methods") +
      card("Payment methods",
        '<div class="flex flex-wrap items-center gap-3 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2.5">' +
        '<i class="fa-solid fa-triangle-exclamation text-amber-500"></i>' +
        '<p class="min-w-0 flex-1 text-[11px] leading-relaxed text-amber-700">Gateway methods are saved for later, but they stay off until a payment gateway is connected. Only manual methods (for example a bank transfer) can be chosen by customers today.</p>' +
        '<button type="button" data-admin-action="payment-method-new" class="shrink-0 rounded-xl bg-blue-600 px-3 py-2 text-xs font-bold text-white hover:bg-blue-700">New payment method</button>' +
        "</div>" +
        '<div class="mt-4">' + (methods.length
          ? table(["Method", "Kind", "Minimum", "Bonus", "State", "Sort", "On", ""], rows, { width: "min-w-[880px]" })
          : emptyRow("No payment methods yet.")) + "</div>",
        methods.length + " method(s)") +
      "</div>";
  }

  async function viewWalletTransactions(host) {
    const state = ADMIN.wallet;
    const page = Math.max(1, Number(state.page) || 1);
    const pageSize = 50;
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String((page - 1) * pageSize)
    });
    if (state.q.trim()) query.set("q", state.q.trim());
    if (state.kind) query.set("kind", state.kind);
    if (state.user.trim()) query.set("user", state.user.trim());
    if (state.from) query.set("from", state.from);
    if (state.to) query.set("to", state.to);
    const data = await api.get("/admin/wallet-transactions?" + query.toString());
    const transactions = Array.isArray(data.transactions) ? data.transactions : [];
    const total = Number(data.total) || 0;

    const rows = transactions.map((tx) =>
      tr([
        td('<span class="font-mono text-[11px] font-bold text-slate-600">' + escapeHtml(tx.t_id || walletTid(tx.id)) + "</span>" +
          copyButton(tx.t_id || walletTid(tx.id), "Transaction ID")),
        td('<span class="text-[11px] text-slate-500">' + dt(tx.created_at) + "</span>"),
        td('<span class="block text-xs font-semibold text-ink">' + escapeHtml(tx.username || "—") + "</span>" +
          '<span class="block text-[10px] text-slate-400">' + escapeHtml(tx.email || "") + "</span>"),
        td(escapeHtml(walletKindLabel(tx.kind))),
        td('<span class="font-semibold ' + (Number(tx.amount_cents) < 0 ? "text-rose-600" : "text-emerald-600") + '">' +
          (Number(tx.amount_cents) > 0 ? "+" : "") + money(tx.amount_cents) + "</span>"),
        td(money(tx.balance_after_cents)),
        td(tx.order_public_id
          ? '<button type="button" data-admin-action="order-open" data-id="' + escapeHtml(tx.order_public_id) +
            '" class="font-mono text-[11px] font-semibold text-blue-600 hover:underline" title="' + escapeHtml(tx.order_public_id) + '">' +
            escapeHtml(orderShortId(tx.order_public_id)) + "</button>"
          : '<span class="text-slate-300">—</span>'),
        td('<span class="text-[11px] text-slate-500">' + escapeHtml(tx.note || "—") + "</span>"),
        td('<span class="text-[11px] text-slate-500">' + escapeHtml(tx.created_by || "system") + "</span>")
      ])
    );

    host.innerHTML =
      '<div class="space-y-5">' +
      depositsHeader("wallet") +
      card("Wallet transactions",
        '<div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">' +
        '<label class="min-w-[180px]"><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Search</span>' +
        '<input id="walletQ" value="' + escapeHtml(state.q) + '" placeholder="T-42, username, email, note" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Kind</span>' +
        '<select id="walletKind" class="' + FIELD_CLASS + '"><option value="">Any</option>' +
        selectOptions(WALLET_KINDS, state.kind, WALLET_KIND_LABELS) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">User</span>' +
        '<input id="walletUser" value="' + escapeHtml(state.user) + '" placeholder="username, email or id" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">From</span>' +
        '<input id="walletFrom" type="date" value="' + escapeHtml(state.from) + '" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">To</span>' +
        '<input id="walletTo" type="date" value="' + escapeHtml(state.to) + '" class="' + FIELD_CLASS + '"></label>' +
        "</div>" +
        '<div class="mt-3 flex gap-2"><button type="button" data-admin-action="wallet-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Filter</button>' +
        '<button type="button" data-admin-action="wallet-reset" class="rounded-xl border border-slate-200 px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Reset</button></div>' +
        '<div class="mt-4">' + (transactions.length
          ? table(["T-ID", "Date", "User", "Type", "Amount", "Balance after", "Order", "Note", "Created by"], rows, { width: "min-w-[1200px]" })
          : emptyRow("No wallet transactions for this filter.")) +
        paginationHtml("wallet-page", page, total, pageSize) + "</div>",
        total + " transaction(s)") +
      "</div>";
  }

  function paymentMethodDrawerField(item) {
    if (item.type === "textarea") {
      return field(item.label,
        '<textarea id="' + item.id + '" rows="5" class="' + FIELD_CLASS + '" placeholder="' +
        escapeHtml(item.placeholder || "") + '">' + escapeHtml(item.value == null ? "" : item.value) + "</textarea>",
        item.hint);
    }
    if (item.type === "select") {
      return selectField(item.id, item.label, item.options, item.value);
    }
    if (item.type === "checkbox") {
      return '<label class="flex items-center gap-2 rounded-xl border border-slate-200 px-3 py-2.5 text-xs font-semibold text-slate-600">' +
        '<input id="' + item.id + '" type="checkbox"' + (item.checked ? " checked" : "") +
        ' class="h-4 w-4 rounded border-slate-300 text-blue-600">' + escapeHtml(item.label) + "</label>";
    }
    return inputField(item.id, item.label, {
      type: item.type || "text",
      value: item.value == null ? "" : item.value,
      min: item.min,
      max: item.max,
      step: item.step,
      placeholder: item.placeholder,
      hint: item.hint
    });
  }

  async function openPaymentMethodDrawer(code) {
    openDrawer(code ? "Edit payment method" : "New payment method", busy("Loading…"), "");
    try {
      let method = null;
      if (code) {
        const methods = await api.get("/admin/payment-methods");
        method = methods.find((item) => item.code === code);
        if (!method) throw { status: 404, message: "payment method not found" };
      }
      const value = (field) => (method && method[field] != null ? method[field] : "");
      const fields = [
        { id: "pm_code", label: "Code", value: method ? method.code : "", placeholder: "bank_transfer", hint: "Lowercase letters, digits and _." },
        { id: "pm_name", label: "Name", value: method ? method.name : "", placeholder: "Bank transfer" },
        { id: "pm_description", label: "Description", value: method ? method.description : "", placeholder: "Checked by our team before it is added" },
        { id: "pm_icon", label: "Font Awesome icon", value: method ? method.icon : "", placeholder: "fa-solid fa-building-columns", hint: "A Font Awesome class, for example fa-solid fa-building-columns." },
        { id: "pm_kind", type: "select", label: "Kind", value: method ? method.kind : "manual", options: [
          { value: "manual", label: "Manual" },
          { value: "gateway", label: "Gateway (stays off until connected)" }
        ] },
        { id: "pm_min_cents", label: "Minimum (cents)", type: "number", min: 1, value: method ? method.min_cents : 2500 },
        { id: "pm_bonus_bps", label: "Bonus (basis points)", type: "number", min: 0, max: 2000, value: method ? method.bonus_bps : 0, hint: "500 = 5% added after approval. Maximum 2000." },
        { id: "pm_instructions", type: "textarea", label: "Instructions", value: method ? method.instructions : "", placeholder: "Bank name, account number, account holder…", hint: "Shown to the customer after Continue. Line breaks are kept." },
        { id: "pm_sort_order", label: "Sort order", type: "number", value: method ? method.sort_order : 0 },
        { id: "pm_enabled", type: "checkbox", label: "Enabled", checked: !!(method && method.enabled) }
      ];
      openDrawer(
        code ? "Edit " + (method.name || method.code) : "New payment method",
        '<div class="space-y-3">' +
        '<div class="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-relaxed text-amber-700">Gateway methods stay off until a payment gateway is connected, so enabling one is refused.</div>' +
        fields.map((item) => paymentMethodDrawerField(item)).join("") +
        "</div>",
        '<button type="button" data-drawer-close class="flex-1 rounded-xl border border-slate-200 py-2.5 text-sm font-semibold text-slate-600 hover:bg-slate-50">Cancel</button>' +
        '<button type="button" data-admin-action="payment-method-save" data-code="' + escapeHtml(code || "") +
        '" data-create="' + (code ? "0" : "1") + '" class="flex-1 rounded-xl bg-blue-600 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Save payment method</button>'
      );
    } catch (err) {
      openDrawer("Payment method", errorBox(err), "");
    }
  }

  async function savePaymentMethodDrawer(code, isNew) {
    const numeric = (id, fallback) => {
      const node = $(id);
      if (!node) return fallback;
      const text = String(node.value || "").trim();
      if (text === "") return fallback;
      const value = Number(text);
      return Number.isFinite(value) ? value : fallback;
    };
    const body = {
      code: String(($("pm_code") || {}).value || "").trim(),
      name: String(($("pm_name") || {}).value || "").trim(),
      description: String(($("pm_description") || {}).value || "").trim() || null,
      icon: String(($("pm_icon") || {}).value || "").trim() || null,
      kind: String(($("pm_kind") || {}).value || "manual"),
      min_cents: numeric("pm_min_cents", 0),
      bonus_bps: numeric("pm_bonus_bps", 0),
      instructions: String(($("pm_instructions") || {}).value || "").trim() || null,
      enabled: !!($("pm_enabled") && $("pm_enabled").checked),
      sort_order: numeric("pm_sort_order", 0)
    };
    try {
      if (isNew) {
        await api.post("/admin/payment-methods", body);
      } else {
        await api.patch("/admin/payment-methods/" + encodeURIComponent(code), body);
      }
      closeDrawer();
      toast("Payment method saved.", "success");
      renderAdminView();
    } catch (err) {
      toast(errorText(err), "error");
    }
  }

  /* --------------------------------------------------------------- orders */
  async function viewOrders(host) {
    const page = Math.max(1, Number(ADMIN.orders.page) || 1);
    const pageSize = 50;
    const query = new URLSearchParams({
      limit: String(pageSize),
      offset: String((page - 1) * pageSize)
    });
    if (ADMIN.orders.status) query.set("status", ADMIN.orders.status);
    if (ADMIN.orders.user.trim()) query.set("user", ADMIN.orders.user.trim());
    if (ADMIN.orders.service.trim()) query.set("service", ADMIN.orders.service.trim());
    if (ADMIN.orders.search.trim()) query.set("search", ADMIN.orders.search.trim());
    if (ADMIN.orders.from) query.set("from", ADMIN.orders.from);
    if (ADMIN.orders.to) query.set("to", ADMIN.orders.to);
    const data = await api.get("/admin/orders?" + query.toString());
    const orders = Array.isArray(data.orders) ? data.orders : [];
    const total = Number(data.total) || 0;

    const rows = orders.map((order) => {
      const actions = [];
      if (["pending", "awaiting"].includes(order.status)) {
        actions.push('<button type="button" data-admin-action="order-cancel" data-id="' + escapeHtml(order.public_id) + '" class="rounded-lg bg-rose-500 px-2 py-1 text-[10px] font-bold text-white hover:bg-rose-600">Cancel</button>');
      }
      if (["pending", "in_progress", "awaiting"].includes(order.status)) {
        actions.push('<button type="button" data-admin-action="order-complete" data-id="' + escapeHtml(order.public_id) + '" class="rounded-lg bg-emerald-500 px-2 py-1 text-[10px] font-bold text-white hover:bg-emerald-600">Complete</button>');
        actions.push('<button type="button" data-admin-action="order-partial" data-id="' + escapeHtml(order.public_id) + '" data-qty="' + order.quantity + '" class="rounded-lg border border-slate-200 px-2 py-1 text-[10px] font-bold text-slate-600 hover:bg-slate-50">Partial</button>');
      }
      if (["failed", "dead_letter"].includes(order.status)) {
        actions.push('<button type="button" data-admin-action="order-resend" data-id="' + escapeHtml(order.public_id) + '" class="rounded-lg bg-blue-600 px-2 py-1 text-[10px] font-bold text-white hover:bg-blue-700">Resend</button>');
      }
      return tr([
        td('<button type="button" data-admin-action="order-open" data-id="' + escapeHtml(order.public_id) +
          '" class="font-mono text-[11px] font-semibold text-blue-600 hover:underline" title="' + escapeHtml(order.public_id) + '">' +
          escapeHtml(order.short_id || orderShortId(order.public_id)) + "</button>" + copyButton(order.public_id, "Order ID") +
          '<span class="block text-[10px] text-slate-400">' + escapeHtml(order.platform) + "</span>"),
        td('<span class="text-xs font-semibold text-ink">' + escapeHtml(order.username || "—") + "</span>"),
        td('<span class="text-xs">' + escapeHtml(order.service_name || order.service_code) + "</span>" +
          '<span class="block text-[10px] text-slate-400">' + number(order.quantity) + " units</span>"),
        td('<span class="font-semibold">' + money(order.charge_cents) + "</span>" +
          (order.refunded_cents ? '<span class="block text-[10px] text-rose-500">-' + money(order.refunded_cents) + "</span>" : "")),
        td(customerOrderPill(order.status)),
        td('<span class="text-[11px] text-slate-400">' + dt(order.created_at) + "</span>"),
        td('<div class="flex flex-wrap gap-1">' + actions.join("") + "</div>")
      ]);
    });

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Orders</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Filter every customer order, then cancel, complete, mark partial or resend it.</p></header>' +
      card("All orders",
        '<div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-6">' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Status</span>' +
        '<select id="orderStatus" class="' + FIELD_CLASS + '"><option value="">Any</option>' +
        selectOptions(ORDER_STATUSES, ADMIN.orders.status) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">User</span>' +
        '<input id="orderUser" value="' + escapeHtml(ADMIN.orders.user) + '" placeholder="username, email or id" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Service</span>' +
        '<input id="orderService" value="' + escapeHtml(ADMIN.orders.service) + '" placeholder="service code" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Search</span>' +
        '<input id="orderSearch" value="' + escapeHtml(ADMIN.orders.search) + '" placeholder="#id, service, provider ref" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">From</span>' +
        '<input id="orderFrom" type="date" value="' + escapeHtml(ADMIN.orders.from) + '" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">To</span>' +
        '<input id="orderTo" type="date" value="' + escapeHtml(ADMIN.orders.to) + '" class="' + FIELD_CLASS + '"></label>' +
        "</div>" +
        '<div class="mt-3 flex gap-2"><button type="button" data-admin-action="order-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Apply filters</button>' +
        '<button type="button" data-admin-action="order-reset" class="rounded-xl border border-slate-200 px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Reset</button></div>' +
        '<div class="mt-4">' + (orders.length
          ? table(["Order", "User", "Service", "Charge", "Status", "Created", "Actions"], rows)
          : emptyRow("No orders match those filters.")) +
        paginationHtml("order-page", page, total, pageSize) + "</div>",
        total + " order(s)") +
      "</div>";
  }

  async function runOrderAction(action, target) {
    const publicId = target.dataset.id;
    if (!publicId) return;
    try {
      if (action === "order-cancel") {
        const ok = await confirmAction({
          title: "Cancel order " + shortId(publicId, 12),
          message: "The order is cancelled and its charge is refunded to the customer's wallet.",
          confirmLabel: "Cancel order",
          tone: "danger"
        });
        if (!ok) return;
        await api.post("/admin/orders/" + encodeURIComponent(publicId) + "/cancel");
        toast("Order cancelled and refunded.", "success");
      }
      if (action === "order-complete") {
        const values = await confirmAction({
          title: "Complete order " + shortId(publicId, 12),
          message: "Confirm delivery now. Only pending, in-progress or awaiting orders can be completed.",
          confirmLabel: "Complete",
          fields: [{ name: "provider_ref", label: "Provider reference (optional)", placeholder: "reference from the provider" }]
        });
        if (!values) return;
        const ref = (values.provider_ref || "").trim();
        await api.post(
          "/admin/orders/" + encodeURIComponent(publicId) + "/complete" + (ref ? "?provider_ref=" + encodeURIComponent(ref) : "")
        );
        toast("Order completed.", "success");
      }
      if (action === "order-partial") {
        const max = Number(target.dataset.qty) || 0;
        const values = await confirmAction({
          title: "Partial delivery for " + shortId(publicId, 12),
          message: "Record how many units were delivered; the rest of the charge is refunded (" + number(max) + " ordered).",
          confirmLabel: "Save partial",
          fields: [{ name: "delivered_quantity", label: "Delivered quantity", type: "number", min: 0, max: max, value: max }]
        });
        if (!values) return;
        const delivered = Number(values.delivered_quantity);
        if (!Number.isInteger(delivered) || delivered < 0 || delivered > max) {
          toast("Delivered quantity must be between 0 and " + number(max) + ".", "error");
          return;
        }
        await api.post("/admin/orders/" + encodeURIComponent(publicId) + "/partial", { delivered_quantity: delivered });
        toast("Partial delivery saved.", "success");
      }
      if (action === "order-resend") {
        const ok = await confirmAction({
          title: "Resend order " + shortId(publicId, 12),
          message: "The failed order goes back into the queue. Already refunded orders cannot be resent.",
          confirmLabel: "Resend"
        });
        if (!ok) return;
        await api.post("/admin/orders/" + encodeURIComponent(publicId) + "/resend");
        toast("Order requeued.", "success");
      }
    } catch (err) {
      toast(errorText(err), "error");
    }
    renderAdminView();
  }

  /* ------------------------------------------------------------- services */
  function serviceTabs(tab) {
    const tabs = [
      { key: "services", label: "Services" },
      { key: "categories", label: "Categories" },
      { key: "prices", label: "Price rules" },
      { key: "providers", label: "Providers" }
    ];
    return '<div class="inline-flex flex-wrap gap-1 rounded-full bg-slate-100 p-1.5">' +
      tabs.map((item) =>
        '<button type="button" data-admin-action="service-tab" data-tab="' + item.key + '" class="rounded-full px-3.5 py-1.5 text-xs font-bold transition ' +
        (item.key === tab ? "bg-white text-blue-600 shadow-sm" : "text-slate-500 hover:text-slate-700") + '">' +
        escapeHtml(item.label) + "</button>"
      ).join("") + "</div>";
  }

  async function servicesTableHtml() {
    const [services, providers, categories] = await Promise.all([
      lookup("services"),
      lookup("providers"),
      lookup("categories")
    ]);
    if (!services.length) return emptyRow("No services in the catalog yet.");
    const rows = services.map((service) => {
      const selected = ADMIN.services.selected.has(service.code);
      return tr([
        td('<input type="checkbox" data-service-select="' + escapeHtml(service.code) + '"' + (selected ? " checked" : "") +
          ' class="h-4 w-4 rounded border-slate-300 text-blue-600">'),
        td('<span class="text-xs font-bold text-slate-500">' + escapeHtml(String(service.public_id)) + "</span>"),
        td('<span class="block text-xs font-semibold text-ink">' + escapeHtml(service.name) + "</span>" +
          '<span class="block font-mono text-[10px] text-slate-400">' + escapeHtml(service.code) + "</span>"),
        td(escapeHtml(service.platform)),
        td('<span class="text-[11px]">' + escapeHtml(service.provider_code) + "</span>" +
          (service.provider_service_id ? '<span class="block text-[10px] text-slate-400">#' + escapeHtml(service.provider_service_id) + "</span>" : "")),
        td(money(service.cost_per_1000_cents)),
        td('<span class="font-semibold text-ink">' + money(service.price_per_1000_cents) + "</span>"),
        td('<span class="text-xs ' + (Number(service.margin_pct) < 0 ? "text-rose-600" : "text-emerald-600") + '">' +
          percent(service.margin_pct) + "</span>"),
        td('<button type="button" data-admin-action="service-toggle" data-code="' + escapeHtml(service.code) + '" data-enabled="' +
          (service.enabled ? "1" : "0") + '" class="relative h-5 w-9 rounded-full transition ' +
          (service.enabled ? "bg-emerald-500" : "bg-slate-300") + '"><span class="absolute top-0.5 h-4 w-4 rounded-full bg-white transition ' +
          (service.enabled ? "left-4" : "left-0.5") + '"></span></button>'),
        td('<button type="button" data-admin-action="service-edit" data-code="' + escapeHtml(service.code) +
          '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Edit</button>')
      ]);
    });
    const allSelected = services.every((service) => ADMIN.services.selected.has(service.code));
    return (
      '<div class="flex flex-wrap items-center gap-2">' +
      '<button type="button" data-admin-action="services-bulk" data-mode="enable" class="rounded-xl bg-emerald-500 px-3 py-2 text-xs font-bold text-white hover:bg-emerald-600">Enable selected</button>' +
      '<button type="button" data-admin-action="services-bulk" data-mode="disable" class="rounded-xl bg-slate-600 px-3 py-2 text-xs font-bold text-white hover:bg-slate-700">Disable selected</button>' +
      '<button type="button" data-admin-action="services-bulk" data-mode="set_markup" class="rounded-xl border border-slate-200 px-3 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Set markup</button>' +
      '<span class="ml-auto text-[11px] text-slate-400">' + ADMIN.services.selected.size + " selected · " + services.length + " services</span>" +
      "</div>" +
      '<div class="mt-4">' +
      table([
        '<input type="checkbox" data-service-select-all="1"' + (allSelected ? " checked" : "") + ' class="h-4 w-4 rounded border-slate-300 text-blue-600">',
        "ID", "Service", "Platform", "Provider", "Cost", "Price", "Margin", "On", ""
      ], rows, { width: "min-w-[980px]" }) +
      "</div>"
    );
  }

  function categoriesTableHtml(categories) {
    const rows = categories.map((category) =>
      tr([
        td('<span class="text-xs font-bold text-slate-500">' + category.id + "</span>"),
        td(escapeHtml(category.platform)),
        td('<span class="text-xs font-semibold text-ink">' + escapeHtml(category.name) + "</span>"),
        td(number(category.sort_order)),
        td(number(category.service_count)),
        td(pill(category.enabled ? "active" : "disabled", category.enabled ? "enabled" : "disabled")),
        td('<button type="button" data-admin-action="category-toggle" data-id="' + category.id + '" data-enabled="' +
          (category.enabled ? "1" : "0") + '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">' +
          (category.enabled ? "Disable" : "Enable") + "</button>")
      ])
    );
    return (
      '<div class="rounded-xl border border-slate-200 p-3">' +
      '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">New category</div>' +
      '<div class="mt-2 grid gap-2 sm:grid-cols-5">' +
      selectField("newCategoryPlatform", "Platform", PLATFORMS.map((p) => ({ value: p.id, label: p.name })), "instagram") +
      inputField("newCategoryName", "Name", { placeholder: "Followers" }) +
      inputField("newCategorySort", "Sort", { type: "number", value: 0 }) +
      selectField("newCategoryEnabled", "State", [{ value: "1", label: "Enabled" }, { value: "0", label: "Disabled" }], "1") +
      '<div class="flex items-end"><button type="button" data-admin-action="category-create" class="w-full rounded-xl bg-blue-600 px-3 py-2 text-xs font-bold text-white hover:bg-blue-700">Create</button></div>' +
      "</div></div>" +
      '<div class="mt-4">' + (categories.length
        ? table(["#", "Platform", "Name", "Sort", "Services", "State", ""], rows)
        : emptyRow("No categories yet.")) + "</div>"
    );
  }

  async function priceRulesTableHtml() {
    const [rules, services] = await Promise.all([api.get("/admin/price-rules"), lookup("services")]);
    const rows = rules.map((rule) =>
      tr([
        td('<span class="text-xs font-bold text-slate-500">' + rule.id + "</span>"),
        td('<span class="text-xs">' + escapeHtml(rule.service_code || "All services") + "</span>"),
        td(escapeHtml(rule.role || "All roles")),
        td(number(rule.min_quantity)),
        td('<span class="font-semibold">' + (Number(rule.discount_bps) / 100).toFixed(2) + "%</span>"),
        td(pill(rule.enabled ? "active" : "disabled", rule.enabled ? "enabled" : "disabled")),
        td('<button type="button" data-admin-action="price-toggle" data-id="' + rule.id + '" data-enabled="' +
          (rule.enabled ? "1" : "0") + '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">' +
          (rule.enabled ? "Disable" : "Enable") + "</button>")
      ])
    );
    const serviceOptions = [{ value: "", label: "All services" }].concat(
      services.map((service) => ({ value: service.code, label: service.public_id + " – " + service.name }))
    );
    return (
      '<div class="rounded-xl border border-slate-200 p-3">' +
      '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">New price rule</div>' +
      '<div class="mt-2 grid gap-2 sm:grid-cols-6">' +
      selectField("newRuleService", "Service", serviceOptions, "") +
      selectField("newRuleRole", "Role", [{ value: "", label: "All roles" }].concat(ROLES.map((role) => ({ value: role, label: label(role) }))), "") +
      inputField("newRuleMin", "Min quantity", { type: "number", value: 0, min: 0 }) +
      inputField("newRuleDiscount", "Discount (bps)", { type: "number", value: 500, min: 0, max: 9000 }) +
      selectField("newRuleEnabled", "State", [{ value: "1", label: "Enabled" }, { value: "0", label: "Disabled" }], "1") +
      '<div class="flex items-end"><button type="button" data-admin-action="price-create" class="w-full rounded-xl bg-blue-600 px-3 py-2 text-xs font-bold text-white hover:bg-blue-700">Create</button></div>' +
      "</div></div>" +
      '<div class="mt-4">' + (rules.length
        ? table(["#", "Service", "Role", "Min qty", "Discount", "State", ""], rows)
        : emptyRow("No price rules yet.")) + "</div>"
    );
  }

  function providersTableHtml(providers) {
    const rows = providers.map((provider) =>
      tr([
        td('<span class="text-xs font-semibold text-ink">' + escapeHtml(provider.code) + "</span>" +
          '<span class="block text-[10px] text-slate-400">' + escapeHtml(provider.adapter) + "</span>"),
        td(escapeHtml(provider.name)),
        td(pill(provider.enabled ? "active" : "disabled", provider.enabled ? "enabled" : "disabled")),
        td(provider.balance_cents == null ? "—" : money(provider.balance_cents)),
        td('<span class="text-[11px] text-slate-400">' + dt(provider.last_sync_at) + "</span>"),
        td('<span class="text-[11px] text-slate-400">' + dt(provider.balance_checked_at) + "</span>"),
        td(provider.last_error
          ? '<span class="text-[11px] text-rose-600">' + escapeHtml(provider.last_error) + "</span>"
          : '<span class="text-[11px] text-slate-300">—</span>'),
        td('<div class="flex flex-wrap gap-1">' +
          '<button type="button" data-admin-action="provider-sync" data-code="' + escapeHtml(provider.code) + '" class="rounded-lg border border-slate-200 px-2 py-1 text-[10px] font-bold text-slate-600 hover:bg-slate-50">Sync services</button>' +
          '<button type="button" data-admin-action="provider-balance" data-code="' + escapeHtml(provider.code) + '" class="rounded-lg border border-slate-200 px-2 py-1 text-[10px] font-bold text-slate-600 hover:bg-slate-50">Check balance</button>' +
          "</div>")
      ])
    );
    return (
      '<div class="flex flex-wrap items-center gap-2">' +
      '<button type="button" data-admin-action="provider-poll" class="rounded-xl bg-blue-600 px-3 py-2 text-xs font-bold text-white hover:bg-blue-700">Poll open orders now</button>' +
      '<span class="text-[11px] text-slate-400">Sync imports the provider catalogue; polling refreshes open orders.</span></div>' +
      '<div class="mt-4">' + (providers.length
        ? table(["Provider", "Name", "State", "Balance", "Last sync", "Balance checked", "Last error", ""], rows)
        : emptyRow("No providers configured.")) + "</div>"
    );
  }

  async function viewServices(host) {
    const tab = ADMIN.services.tab;
    let body = "";
    if (tab === "services") body = await servicesTableHtml();
    else if (tab === "categories") body = categoriesTableHtml(await lookup("categories"));
    else if (tab === "prices") body = await priceRulesTableHtml();
    else body = providersTableHtml(await lookup("providers"));

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header class="flex flex-wrap items-end gap-3"><div>' +
      '<h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Services</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Catalog, margin and the upstream mapping that fulfils each order.</p></div>' +
      '<div class="ml-auto">' + serviceTabs(tab) + "</div></header>" +
      card(tab === "services" ? "Catalog" : tab === "categories" ? "Categories" : tab === "prices" ? "Price rules" : "Providers", body) +
      "</div>";
  }

  function serviceDrawerField(item, service) {
    const id = "svc_" + item.field;
    if (item.type === "select") {
      return selectField(id, item.label, item.options, service[item.field] == null ? "" : service[item.field]);
    }
    if (item.type === "checkbox") {
      return '<label class="flex items-center gap-2 rounded-xl border border-slate-200 px-3 py-2.5 text-xs font-semibold text-slate-600">' +
        '<input id="' + id + '" type="checkbox"' + (service[item.field] ? " checked" : "") +
        ' class="h-4 w-4 rounded border-slate-300 text-blue-600">' + escapeHtml(item.label) + "</label>";
    }
    return inputField(id, item.label, {
      type: item.type || "text",
      value: service[item.field] == null ? "" : service[item.field],
      min: item.min,
      placeholder: item.placeholder,
      hint: item.hint
    });
  }

  async function openServiceDrawer(code) {
    openDrawer("Service", busy("Loading…"), "");
    try {
      const [services, providers, categories] = await Promise.all([
        lookup("services"),
        lookup("providers"),
        lookup("categories")
      ]);
      const service = services.find((item) => item.code === code);
      if (!service) throw { status: 404, message: "service not found" };
      const providerOptions = providers.map((provider) => ({ value: provider.code, label: provider.name + " (" + provider.code + ")" }));
      const categoryOptions = [{ value: "", label: "No category" }].concat(
        categories.map((category) => ({ value: String(category.id), label: category.platform + " / " + category.name }))
      );
      const fields = [
        { field: "name", label: "Name" },
        { field: "description", label: "Description" },
        { field: "platform", label: "Platform", type: "select", options: PLATFORMS.map((p) => ({ value: p.id, label: p.name })) },
        { field: "target_kind", label: "Target kind", type: "select", options: TARGET_KINDS.map((kind) => ({ value: kind, label: kind })) },
        { field: "action", label: "Action", hint: "follow, like, view, subscribe, …" },
        { field: "min_quantity", label: "Min quantity", type: "number", min: 1 },
        { field: "max_quantity", label: "Max quantity", type: "number", min: 1 },
        { field: "price_per_1000_cents", label: "Price per 1000 (cents)", type: "number", min: 0 },
        { field: "cost_per_1000_cents", label: "Cost per 1000 (cents)", type: "number", min: 0 },
        { field: "provider_code", label: "Provider", type: "select", options: providerOptions },
        { field: "provider_service_id", label: "Provider service id" },
        { field: "fallback_provider_code", label: "Fallback provider", type: "select", options: [{ value: "", label: "None" }].concat(providerOptions) },
        { field: "fallback_provider_service_id", label: "Fallback service id" },
        { field: "category_id", label: "Category", type: "select", options: categoryOptions },
        { field: "tier", label: "Tier" },
        { field: "refill_days", label: "Refill days", type: "number", min: 0 },
        { field: "start_time_text", label: "Start time text" },
        { field: "avg_time_minutes", label: "Average completion (minutes)", type: "number", min: 0 },
        { field: "tags", label: "Tags" },
        { field: "sort_order", label: "Sort order", type: "number" },
        { field: "public_id", label: "Public id", type: "number", min: 1 },
        { field: "enabled", label: "Enabled", type: "checkbox" },
        { field: "drip_feed_allowed", label: "Drip feed allowed", type: "checkbox" },
        { field: "cancel_allowed", label: "Cancel allowed", type: "checkbox" }
      ];
      const body =
        '<div class="space-y-3">' +
        '<div class="rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2 text-[11px] text-slate-500">' +
        "Code <span class='font-mono font-bold text-slate-700'>" + escapeHtml(service.code) + "</span> · margin " +
        percent(service.margin_pct) + "</div>" +
        fields.map((item) => serviceDrawerField(item, service)).join("") +
        "</div>";
      openDrawer(
        "Edit " + service.name,
        body,
        '<button type="button" data-drawer-close class="flex-1 rounded-xl border border-slate-200 py-2.5 text-sm font-semibold text-slate-600 hover:bg-slate-50">Cancel</button>' +
        '<button type="button" data-admin-action="service-save" data-code="' + escapeHtml(service.code) +
        '" class="flex-1 rounded-xl bg-blue-600 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Save service</button>'
      );
    } catch (err) {
      openDrawer("Service", errorBox(err), "");
    }
  }

  async function saveServiceDrawer(code) {
    const nullable = new Set([
      "provider_service_id", "fallback_provider_code", "fallback_provider_service_id",
      "category_id", "tier", "start_time_text", "avg_time_minutes", "tags"
    ]);
    const numeric = new Set([
      "min_quantity", "max_quantity", "price_per_1000_cents", "cost_per_1000_cents",
      "refill_days", "avg_time_minutes", "sort_order", "public_id"
    ]);
    const boolean = new Set(["enabled", "drip_feed_allowed", "cancel_allowed"]);
    const text = ["name", "description", "platform", "target_kind", "action", "provider_code",
      "provider_service_id", "fallback_provider_code", "fallback_provider_service_id",
      "category_id", "tier", "start_time_text", "avg_time_minutes", "tags",
      "min_quantity", "max_quantity", "price_per_1000_cents", "cost_per_1000_cents",
      "refill_days", "sort_order", "public_id"];
    const body = {};
    text.forEach((field) => {
      const node = $("svc_" + field);
      if (!node) return;
      const raw = String(node.value || "").trim();
      if (field === "public_id" && raw === "") return;
      if (numeric.has(field)) {
        body[field] = raw === "" ? (nullable.has(field) ? null : 0) : Number(raw);
      } else if (nullable.has(field)) {
        body[field] = raw === "" ? null : raw;
      } else {
        body[field] = raw;
      }
    });
    boolean.forEach((field) => {
      const node = $("svc_" + field);
      if (node) body[field] = node.checked;
    });
    try {
      await api.patch("/admin/services/" + encodeURIComponent(code), body);
      ADMIN.lookups.services = null;
      ADMIN.lookups.categories = null;
      closeDrawer();
      toast("Service saved.", "success");
      renderAdminView();
    } catch (err) {
      toast(errorText(err), "error");
    }
  }

  async function bulkServices(mode) {
    const codes = Array.from(ADMIN.services.selected);
    if (!codes.length) {
      toast("Select at least one service first.", "error");
      return;
    }
    let payload = { codes: codes, action: mode };
    if (mode === "set_markup") {
      const values = await confirmAction({
        title: "Set markup for " + codes.length + " service(s)",
        message: "Every selected price becomes cost × (1 + markup). Use 3000 for a 30% markup.",
        confirmLabel: "Apply markup",
        fields: [{ name: "markup_bps", label: "Markup (basis points)", type: "number", min: 0, max: 100000, value: 3000 }]
      });
      if (!values) return;
      payload.markup_bps = Number(values.markup_bps);
    } else {
      const ok = await confirmAction({
        title: (mode === "enable" ? "Enable " : "Disable ") + codes.length + " service(s)",
        message: "This changes what customers can order right now.",
        confirmLabel: mode === "enable" ? "Enable" : "Disable",
        tone: mode === "disable" ? "danger" : "primary"
      });
      if (!ok) return;
    }
    try {
      const result = await api.post("/admin/services/bulk", payload);
      ADMIN.services.selected.clear();
      ADMIN.lookups.services = null;
      toast(result.updated + " service(s) updated.", "success");
      renderAdminView();
    } catch (err) {
      toast(errorText(err), "error");
    }
  }

  /* -------------------------------------------------------------- tickets */
  async function viewTickets(host) {
    if (ADMIN.tickets.openId) {
      await renderTicketDetail(host, ADMIN.tickets.openId);
      return;
    }
    const query = new URLSearchParams({ limit: "200" });
    if (ADMIN.tickets.status) query.set("status", ADMIN.tickets.status);
    if (ADMIN.tickets.priority) query.set("priority", ADMIN.tickets.priority);
    if (ADMIN.tickets.category) query.set("category", ADMIN.tickets.category);
    if (ADMIN.tickets.assigned.trim()) query.set("assigned", ADMIN.tickets.assigned.trim());
    if (ADMIN.tickets.search.trim()) query.set("search", ADMIN.tickets.search.trim());
    const [tickets, stats] = await Promise.all([
      api.get("/admin/tickets?" + query.toString()),
      api.get("/admin/tickets/stats")
    ]);

    const rows = tickets.map((ticket) =>
      tr([
        td('<button type="button" data-admin-action="ticket-open" data-id="' + escapeHtml(ticket.public_id) + '" class="text-left">' +
          '<span class="block text-xs font-semibold text-ink">' + escapeHtml(ticket.subject) + "</span>" +
          '<span class="block text-[10px] text-slate-400">' + escapeHtml(shortId(ticket.public_id, 10)) + " · " + escapeHtml(ticket.username || "") + "</span></button>"),
        td(escapeHtml(ticket.category)),
        td(pill(ticket.priority, ticket.priority)),
        td(pill(ticket.status)),
        td('<span class="text-[11px]">' + escapeHtml(ticket.assigned_to_username || "—") + "</span>"),
        td(number(ticket.reply_count)),
        td('<span class="text-[11px] text-slate-400">' + dt(ticket.updated_at) + "</span>")
      ])
    );
    const openByPriority = stats.open_by_priority || {};

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Tickets</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Support queue with triage, internal notes and canned replies.</p></header>' +
      '<div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">' +
      statCard("Open", number(stats.open_total), "all priorities") +
      statCard("Urgent", number(openByPriority.urgent), "open") +
      statCard("High", number(openByPriority.high), "open") +
      statCard("First response (7d)", stats.first_response["7d"].avg_seconds == null ? "—" : Math.round(stats.first_response["7d"].avg_seconds / 60) + " min", "average") +
      "</div>" +
      card("Queue",
        '<div class="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Status</span>' +
        '<select id="ticketStatus" class="' + FIELD_CLASS + '"><option value="">Any</option>' + selectOptions(TICKET_STATUSES, ADMIN.tickets.status) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Priority</span>' +
        '<select id="ticketPriority" class="' + FIELD_CLASS + '"><option value="">Any</option>' + selectOptions(TICKET_PRIORITIES, ADMIN.tickets.priority) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Category</span>' +
        '<select id="ticketCategory" class="' + FIELD_CLASS + '"><option value="">Any</option>' + selectOptions(TICKET_CATEGORIES, ADMIN.tickets.category) + "</select></label>" +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Assigned</span>' +
        '<input id="ticketAssigned" value="' + escapeHtml(ADMIN.tickets.assigned) + '" placeholder="me / none / admin" class="' + FIELD_CLASS + '"></label>' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Search</span>' +
        '<input id="ticketSearch" value="' + escapeHtml(ADMIN.tickets.search) + '" placeholder="subject or id" class="' + FIELD_CLASS + '"></label>' +
        "</div>" +
        '<div class="mt-3"><button type="button" data-admin-action="ticket-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Apply filters</button></div>' +
        '<div class="mt-4">' + (tickets.length
          ? table(["Ticket", "Category", "Priority", "Status", "Assignee", "Replies", "Updated"], rows)
          : emptyRow("No tickets match those filters.")) + "</div>",
        tickets.length + " ticket(s)") +
      "</div>";
  }

  async function renderTicketDetail(host, publicId) {
    const [ticket, canned, admins] = await Promise.all([
      api.get("/admin/tickets/" + encodeURIComponent(publicId)),
      api.get("/admin/canned-responses?enabled=true").catch(() => []),
      lookup("admins").catch(() => [])
    ]);
    const replies = (ticket.replies || []).map((reply) => {
      const note = reply.internal_note;
      const attachments = (reply.attachments || []).map((file) =>
        '<a href="' + escapeHtml(file.url) + '" target="_blank" rel="noopener" class="inline-flex items-center gap-1 rounded-lg bg-slate-100 px-2 py-1 text-[10px] font-semibold text-slate-600 hover:bg-slate-200">' +
        '<i class="fa-solid fa-paperclip"></i>' + escapeHtml(file.original_name) + " · " + Math.round(Number(file.size_bytes) / 1024) + " KB</a>"
      ).join(" ");
      return (
        '<div class="rounded-2xl border p-3.5 ' + (note ? "border-amber-200 bg-amber-50/70" : "border-slate-200 bg-white") + '">' +
        '<div class="flex flex-wrap items-center gap-2">' +
        '<span class="text-xs font-bold text-ink">' + escapeHtml(reply.author.username) + "</span>" +
        (reply.is_staff ? '<span class="rounded-full bg-blue-50 px-1.5 py-0.5 text-[9px] font-bold uppercase text-blue-600">staff</span>' : "") +
        (note ? '<span class="rounded-full bg-amber-200 px-1.5 py-0.5 text-[9px] font-bold uppercase text-amber-800">internal note</span>' : "") +
        '<span class="ml-auto text-[10px] text-slate-400">' + dt(reply.created_at) + "</span></div>" +
        '<p class="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-slate-600">' + escapeHtml(reply.body) + "</p>" +
        (attachments ? '<div class="mt-2 flex flex-wrap gap-1.5">' + attachments + "</div>" : "") +
        "</div>"
      );
    }).join("");

    const assigneeOptions = [{ value: "", label: "Unassigned" }].concat(
      admins.map((admin) => ({ value: admin.public_id, label: admin.username }))
    );
    const cannedOptions = [{ value: "", label: "Canned response…" }].concat(
      canned.map((item) => ({ value: String(item.id), label: item.title }))
    );

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header class="flex flex-wrap items-start gap-3">' +
      '<button type="button" data-admin-action="ticket-back" class="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">' +
      '<i class="fa-solid fa-arrow-left mr-1"></i>Queue</button>' +
      '<div class="min-w-0"><h1 class="truncate text-xl font-extrabold tracking-tight text-ink sm:text-2xl">' + escapeHtml(ticket.subject) + "</h1>" +
      '<p class="mt-1 text-xs text-slate-500">' + escapeHtml(ticket.username || "") + " · opened " + dt(ticket.created_at) +
      (ticket.order_public_id ? " · order <span class=\"font-mono\">" + escapeHtml(shortId(ticket.order_public_id, 12)) + "</span>" : "") + "</p></div>" +
      '<div class="ml-auto flex flex-wrap gap-1">' + pill(ticket.status) + pill(ticket.priority, ticket.priority) + pill(ticket.category, ticket.category) + "</div></header>" +
      '<div class="grid gap-5 xl:grid-cols-[minmax(0,1fr)_340px]">' +
      card("Conversation", '<div class="space-y-3">' + (replies || emptyRow("No replies yet.")) + "</div>") +
      "<div class=\"space-y-5\">" +
      card("Triage",
        '<div class="space-y-3">' +
        selectField("ticketSetStatus", "Status", TICKET_STATUSES.map((value) => ({ value: value, label: label(value).replace(/ /g, " ") })), ticket.status) +
        selectField("ticketSetPriority", "Priority", TICKET_PRIORITIES.map((value) => ({ value: value, label: label(value) })), ticket.priority) +
        selectField("ticketSetAssignee", "Assignee", assigneeOptions, ticket.assigned_to || "") +
        '<button type="button" data-admin-action="ticket-apply" data-id="' + escapeHtml(ticket.public_id) + '" class="w-full rounded-xl bg-blue-600 py-2.5 text-xs font-bold text-white hover:bg-blue-700">Apply changes</button>' +
        "</div>") +
      card("Reply",
        '<div class="space-y-3">' +
        '<textarea id="ticketReplyBody" rows="5" class="' + FIELD_CLASS + '" placeholder="Reply to the customer…"></textarea>' +
        '<select id="ticketCanned" class="' + FIELD_CLASS + '">' + cannedOptions.map((option) =>
          '<option value="' + escapeHtml(option.value) + '">' + escapeHtml(option.label) + "</option>").join("") + "</select>" +
        '<label class="flex items-center gap-2 text-xs font-semibold text-slate-600"><input id="ticketInternal" type="checkbox" class="h-4 w-4 rounded border-slate-300 text-amber-500">Internal note (not shown to the customer)</label>' +
        '<label class="block text-xs font-semibold text-slate-600">Attachments (max 3, 2 MB each)' +
        '<input id="ticketFiles" type="file" multiple accept="image/*,application/pdf,text/plain" class="mt-1 block w-full text-[11px] text-slate-500"></label>' +
        '<button type="button" data-admin-action="ticket-reply" data-id="' + escapeHtml(ticket.public_id) + '" class="w-full rounded-xl bg-emerald-500 py-2.5 text-xs font-bold text-white hover:bg-emerald-600">Send reply</button>' +
        "</div>") +
      "</div></div></div>";
  }

  async function submitTicketReply(publicId) {
    const body = String(($("ticketReplyBody") || {}).value || "").trim();
    const canned = String(($("ticketCanned") || {}).value || "");
    const internal = !!($("ticketInternal") && $("ticketInternal").checked);
    const files = ($("ticketFiles") && $("ticketFiles").files) || [];
    if (!body && !canned) {
      toast("Write a reply or pick a canned response.", "error");
      return;
    }
    if (files.length > 3) {
      toast("At most 3 attachments per reply.", "error");
      return;
    }
    const form = new FormData();
    if (body) form.append("body", body);
    if (canned) form.append("canned_id", canned);
    form.append("internal_note", internal ? "true" : "false");
    Array.from(files).forEach((file) => form.append("files", file));
    try {
      await api.upload("/admin/tickets/" + encodeURIComponent(publicId) + "/reply", form);
      toast(internal ? "Internal note saved." : "Reply sent.", "success");
      renderAdminView();
    } catch (err) {
      toast(errorText(err), "error");
    }
  }

  async function applyTicketChanges(publicId) {
    const body = {};
    const status = ($("ticketSetStatus") || {}).value;
    const priority = ($("ticketSetPriority") || {}).value;
    const assigned = ($("ticketSetAssignee") || {}).value;
    if (status) body.status = status;
    if (priority) body.priority = priority;
    body.assigned_to = assigned || null;
    try {
      await api.patch("/admin/tickets/" + encodeURIComponent(publicId), body);
      toast("Ticket updated.", "success");
      renderAdminView();
    } catch (err) {
      toast(errorText(err), "error");
    }
  }

  /* -------------------------------------------------------------- refills */
  async function viewRefills(host) {
    const query = new URLSearchParams({ limit: "200" });
    if (ADMIN.refills.status) query.set("status", ADMIN.refills.status);
    const refills = await api.get("/admin/refills?" + query.toString());
    const rows = refills.map((refill) =>
      tr([
        td('<span class="text-xs font-bold text-slate-500">' + refill.id + "</span>"),
        td('<span class="font-mono text-[11px] text-slate-600">' + escapeHtml(shortId(refill.order_public_id, 12)) + "</span>"),
        td('<span class="text-xs font-semibold text-ink">' + escapeHtml(refill.username || "—") + "</span>"),
        td(pill(refill.status)),
        td('<span class="text-[11px] text-slate-400">' + dt(refill.created_at) + "</span>"),
        td('<span class="text-[11px] text-slate-400">' + dt(refill.decided_at) + "</span>"),
        td('<span class="text-[11px] text-slate-500">' + escapeHtml(refill.note || "—") + "</span>"),
        td(refill.status === "pending"
          ? '<div class="flex gap-1.5">' +
            '<button type="button" data-admin-action="refill-done" data-id="' + refill.id + '" class="rounded-lg bg-emerald-500 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-emerald-600">Done</button>' +
            '<button type="button" data-admin-action="refill-reject" data-id="' + refill.id + '" class="rounded-lg bg-rose-500 px-2.5 py-1 text-[11px] font-bold text-white hover:bg-rose-600">Reject</button>' +
            "</div>"
          : "")
      ])
    );
    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Refills</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Customer refill requests waiting for the provider.</p></header>' +
      card("Refill requests",
        '<div class="flex flex-wrap items-end gap-2">' +
        '<label><span class="mb-1 block text-[10px] font-bold uppercase tracking-wide text-slate-400">Status</span>' +
        '<select id="refillStatus" class="' + FIELD_CLASS + '"><option value="">All</option>' +
        selectOptions(["pending", "done", "rejected"], ADMIN.refills.status) + "</select></label>" +
        '<button type="button" data-admin-action="refill-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Filter</button>' +
        "</div>" +
        '<div class="mt-4">' + (refills.length
          ? table(["#", "Order", "User", "Status", "Requested", "Decided", "Note", ""], rows)
          : emptyRow("No refill requests for this filter.")) + "</div>") +
      "</div>";
  }

  /* -------------------------------------------------------------- reports */
  async function viewReports(host) {
    const summary = await api.get("/admin/analytics/summary");
    const reports = [
      { key: "orders", label: "Orders", hint: "one row per order with charge and refund" },
      { key: "daily", label: "Daily", hint: "one row per day with revenue, cost and profit" },
      { key: "services", label: "Services", hint: "revenue, cost and refund rate per service" },
      { key: "wallet", label: "Wallet", hint: "every wallet movement in the range" }
    ];
    const buttons = reports.map((report) =>
      '<button type="button" data-admin-action="report-download" data-report="' + report.key +
      '" class="rounded-xl border border-slate-200 bg-white px-4 py-3 text-left transition hover:border-blue-200 hover:bg-blue-50/40">' +
      '<span class="block text-xs font-bold text-ink"><i class="fa-solid fa-file-csv mr-1.5 text-emerald-600"></i>' + escapeHtml(report.label) + " CSV</span>" +
      '<span class="mt-0.5 block text-[11px] text-slate-400">' + escapeHtml(report.hint) + "</span></button>"
    ).join("");

    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Reports</h1>' +
      '<p class="mt-1 text-sm text-slate-500">CSV exports use the date range below (default: the last 30 days, max 366).</p></header>' +
      card("Date range",
        '<div class="grid gap-3 sm:grid-cols-3">' +
        inputField("reportFrom", "From (UTC)", { type: "date" }) +
        inputField("reportTo", "To (UTC)", { type: "date" }) +
        '<div class="flex items-end"><span class="rounded-xl bg-slate-50 px-3 py-2 text-[11px] text-slate-500">Current summary: ' +
        escapeHtml(money(summary.revenue_cents)) + " revenue · " + escapeHtml(money(summary.profit_cents)) + " profit over " +
        summary.range.days + " day(s)</span></div>" +
        "</div>" +
        '<div class="mt-4 grid gap-2 sm:grid-cols-2 xl:grid-cols-4">' + buttons + "</div>") +
      "</div>";
  }

  /* ------------------------------------------------------------ audit log */
  function jsonCell(text) {
    if (!text) return '<span class="text-slate-300">—</span>';
    let pretty = String(text);
    try { pretty = JSON.stringify(JSON.parse(text), null, 2); } catch (err) { /* keep as stored */ }
    return '<details><summary class="cursor-pointer text-[10px] font-bold text-blue-600">details</summary>' +
      '<pre class="mt-1 max-h-40 overflow-auto whitespace-pre-wrap rounded-lg bg-slate-50 p-2 text-[10px] text-slate-500">' +
      escapeHtml(pretty) + "</pre></details>";
  }

  async function viewAudit(host) {
    const query = new URLSearchParams({ limit: "200" });
    Object.keys(ADMIN.audit).forEach((key) => {
      const value = String(ADMIN.audit[key] || "").trim();
      if (value) query.set(key, value);
    });
    const rows = await api.get("/admin/audit?" + query.toString());
    const tableRows = rows.map((row) =>
      tr([
        td('<span class="text-[11px] text-slate-400">' + dt(row.at) + "</span>"),
        td('<span class="text-xs font-semibold text-ink">' + escapeHtml(row.actor_label) + "</span>"),
        td('<span class="font-mono text-[11px] text-slate-600">' + escapeHtml(row.action) + "</span>"),
        td('<span class="text-[11px]">' + escapeHtml(row.entity_type) + " #" + escapeHtml(String(row.entity_id)) + "</span>"),
        td('<span class="text-[11px] text-slate-400">' + escapeHtml(row.ip || "—") + "</span>"),
        td(jsonCell(row.before_json)),
        td(jsonCell(row.after_json))
      ])
    );
    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Audit log</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Every operator change, who made it and what changed.</p></header>' +
      card("Trail",
        '<div class="grid gap-2 sm:grid-cols-3 lg:grid-cols-6">' +
        inputField("auditEntityType", "Entity type", { value: ADMIN.audit.entity_type }) +
        inputField("auditEntityId", "Entity id", { value: ADMIN.audit.entity_id }) +
        inputField("auditActor", "Actor", { value: ADMIN.audit.actor }) +
        inputField("auditAction", "Action", { value: ADMIN.audit.action, placeholder: "user.ban" }) +
        inputField("auditFrom", "From (date)", { type: "date", value: ADMIN.audit.from }) +
        inputField("auditTo", "To (date)", { type: "date", value: ADMIN.audit.to }) +
        "</div>" +
        '<div class="mt-3 flex gap-2"><button type="button" data-admin-action="audit-filter" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Filter</button>' +
        '<button type="button" data-admin-action="audit-reset" class="rounded-xl border border-slate-200 px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50">Reset</button></div>' +
        '<div class="mt-4">' + (rows.length
          ? table(["When", "Actor", "Action", "Entity", "IP", "Before", "After"], tableRows, { width: "min-w-[980px]" })
          : emptyRow("No audit rows match those filters.")) + "</div>",
        rows.length + " row(s) (max 200)") +
      "</div>";
  }

  /* ---------------------------------------------------------------- jobs */
  function humanInterval(seconds) {
    const value = Number(seconds);
    if (!value) return "—";
    if (value < 60) return value + "s";
    if (value < 3600) return Math.round(value / 60) + "m";
    if (value < 86400) return Math.round(value / 360) / 10 + "h";
    return Math.round(value / 8640) / 10 + "d";
  }

  async function viewJobs(host) {
    const jobs = await api.get("/admin/jobs");
    const rows = jobs.map((job) =>
      tr([
        td('<span class="font-mono text-[11px] font-semibold text-ink">' + escapeHtml(job.name) + "</span>"),
        td(job.interval_seconds == null ? "—" : humanInterval(job.interval_seconds)),
        td('<span class="text-[11px] text-slate-400">' + dt(job.last_started_at) + "</span>"),
        td('<span class="text-[11px] text-slate-400">' + dt(job.last_finished_at) + "</span>"),
        td(job.last_status ? pill(job.last_status, job.last_status) : '<span class="text-[11px] text-slate-300">never</span>'),
        td(job.running ? pill("in_progress", "running") : '<span class="text-[11px] text-slate-300">idle</span>'),
        td('<span class="text-[11px] text-rose-600">' + escapeHtml(job.last_error || "") + "</span>"),
        td('<button type="button" data-admin-action="job-run" data-name="' + escapeHtml(job.name) +
          '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Run now</button>')
      ])
    );
    host.innerHTML =
      '<div class="space-y-5">' +
      '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Jobs</h1>' +
      '<p class="mt-1 text-sm text-slate-500">Scheduled maintenance: last run, lock state and a manual run button.</p></header>' +
      card("Scheduler",
        jobs.length
          ? table(["Job", "Interval", "Last start", "Last finish", "Status", "Now", "Error", ""], rows, { width: "min-w-[900px]" })
          : emptyRow("The scheduler is not running."),
        jobs.length + " job(s)") +
      "</div>";
  }

  /* -------------------------------------------------------- global search */
  const SEARCH_GROUPS = [
    { key: "users", label: "Users" },
    { key: "orders", label: "Orders" },
    { key: "payments", label: "Payments" },
    { key: "wallet_transactions", label: "Wallet" },
    { key: "tickets", label: "Tickets" }
  ];

  function closeAdminSearch() {
    const box = $("adminSearchResults");
    if (box) box.classList.add("hidden");
    ADMIN.search.open = false;
  }

  function searchItemHtml(item) {
    const type = String(item.type || "");
    const icon = {
      user: "fa-solid fa-user",
      order: "fa-solid fa-receipt",
      payment: "fa-solid fa-money-bill-wave",
      wallet_transaction: "fa-solid fa-wallet",
      ticket: "fa-solid fa-life-ring"
    }[type] || "fa-solid fa-magnifying-glass";
    let title = "";
    let subtitle = "";
    let id = "";
    let userPublicId = "";
    if (type === "user") {
      title = item.username;
      subtitle = item.email + " · " + money(item.balance_cents);
      id = item.public_id;
    } else if (type === "order") {
      title = item.short_id || orderShortId(item.public_id);
      subtitle = (item.service_name || item.service_code) + " · " + (item.username || "") + " · " + money(item.charge_cents);
      id = item.public_id;
      userPublicId = item.user_public_id || "";
    } else if (type === "payment") {
      title = item.public_id || "Payment";
      subtitle = (item.username || "") + " · " + money(item.amount_cents) + " · " + (CUSTOMER_PAYMENT_STATUS[item.status] || [item.status])[0];
      id = String(item.id);
    } else if (type === "wallet_transaction") {
      title = item.t_id || walletTid(item.id);
      subtitle = (item.username || "") + " · " + walletKindLabel(item.kind) + " · " + money(item.amount_cents);
      id = String(item.id);
      userPublicId = item.user_public_id || "";
    } else {
      title = "#" + String(item.public_id).slice(0, 8) + " · " + item.subject;
      subtitle = (item.username || "") + " · " + (CUSTOMER_TICKET_STATUS[item.status] || [item.status])[0];
      id = item.public_id;
    }
    return (
      '<button type="button" data-admin-action="search-open" data-type="' + escapeHtml(type) +
      '" data-id="' + escapeHtml(id) + '" data-user="' + escapeHtml(userPublicId) +
      '" class="flex w-full items-start gap-2 rounded-xl px-2.5 py-2 text-left transition hover:bg-slate-50">' +
      '<span class="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-lg bg-slate-100 text-[10px] text-slate-500"><i class="' + icon + '"></i></span>' +
      '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(title) + "</span>" +
      '<span class="block truncate text-[10px] text-slate-400">' + escapeHtml(subtitle) + "</span></span>" +
      (item.exact ? '<span class="mt-0.5 shrink-0 rounded-full bg-emerald-50 px-1.5 py-0.5 text-[9px] font-bold uppercase text-emerald-700">Exact</span>' : "") +
      "</button>"
    );
  }

  function renderAdminSearchResults() {
    const box = $("adminSearchResults");
    if (!box) return;
    const results = ADMIN.search.results;
    if (!results) {
      box.innerHTML = '<p class="px-3 py-4 text-center text-xs text-slate-400">Type at least 2 characters.</p>';
      box.classList.remove("hidden");
      ADMIN.search.open = true;
      return;
    }
    const groups = SEARCH_GROUPS.map((group) => {
      const items = Array.isArray(results[group.key]) ? results[group.key] : [];
      if (!items.length) return "";
      return '<div class="px-2 pb-1 pt-2 text-[10px] font-bold uppercase tracking-wide text-slate-400">' +
        escapeHtml(group.label) + "</div>" + items.map(searchItemHtml).join("");
    }).join("");
    box.innerHTML = groups || '<p class="px-3 py-4 text-center text-xs text-slate-400">No matches.</p>';
    box.classList.remove("hidden");
    ADMIN.search.open = true;
  }

  async function runAdminSearch() {
    const q = ADMIN.search.q.trim();
    const sequence = (ADMIN.search.sequence || 0) + 1;
    ADMIN.search.sequence = sequence;
    if (q.length < 2) {
      ADMIN.search.results = null;
      ADMIN.search.flat = [];
      renderAdminSearchResults();
      return;
    }
    const box = $("adminSearchResults");
    if (box) {
      box.innerHTML = '<p class="px-3 py-4 text-center text-xs text-slate-400">Searching…</p>';
      box.classList.remove("hidden");
      ADMIN.search.open = true;
    }
    try {
      const data = await api.get("/admin/search?q=" + encodeURIComponent(q));
      if (sequence !== ADMIN.search.sequence) return;
      ADMIN.search.results = data;
      const flat = [];
      SEARCH_GROUPS.forEach((group) => {
        (data[group.key] || []).forEach((item) => flat.push(item));
      });
      flat.sort((a, b) => Number(!!b.exact) - Number(!!a.exact));
      ADMIN.search.flat = flat;
      renderAdminSearchResults();
    } catch (err) {
      if (sequence !== ADMIN.search.sequence) return;
      if (box) box.innerHTML = errorBox(err);
      ADMIN.search.results = null;
      ADMIN.search.flat = [];
    }
  }

  function scheduleAdminSearch(value) {
    ADMIN.search.q = String(value || "");
    clearTimeout(ADMIN.search.timer);
    ADMIN.search.timer = setTimeout(runAdminSearch, 250);
  }

  function openSearchResult(type, id, userPublicId) {
    closeAdminSearch();
    if (type === "user") return openUserDrawer(id);
    if (type === "order") return openOrderDrawer(id);
    if (type === "payment") return openPaymentDrawer(id);
    if (type === "wallet_transaction") {
      return openUserDrawer(userPublicId, { tab: "wallet" });
    }
    if (type === "ticket") {
      ADMIN.tickets.openId = String(id || "");
      location.hash = "#tickets";
      return renderAdminView();
    }
  }

  function openFirstSearchResult() {
    const item = (ADMIN.search.flat || [])[0];
    if (!item) return;
    if (item.type === "payment" || item.type === "wallet_transaction") {
      openSearchResult(item.type, String(item.id), item.user_public_id || "");
    } else {
      openSearchResult(item.type, item.public_id, item.user_public_id || "");
    }
  }

  /* -------------------------------------------------------------- actions */
  async function handleAdminAction(action, target) {
    if (action === "refresh") return renderAdminView();
    if (action === "copy") {
      return copyText(target.dataset.copy, target.dataset.copyLabel);
    }
    if (action === "search-open") {
      return openSearchResult(
        String(target.dataset.type || ""),
        String(target.dataset.id || ""),
        String(target.dataset.user || "")
      );
    }
    if (action === "user-tab") {
      ADMIN.userDrawer.tab = String(target.dataset.tab || "orders");
      ADMIN.userDrawer.page = 1;
      return openUserDrawer(ADMIN.userDrawer.publicId);
    }
    if (action === "user-page") {
      ADMIN.userDrawer.page = Math.max(1, Number(target.dataset.page) || 1);
      return openUserDrawer(ADMIN.userDrawer.publicId);
    }
    if (action === "order-open") return openOrderDrawer(String(target.dataset.id || ""));
    if (action === "payment-open") return openPaymentDrawer(String(target.dataset.id || ""));
    if (action === "user-search") {
      ADMIN.users.search = String(($("userSearch") || {}).value || "");
      ADMIN.users.role = String(($("userRole") || {}).value || "");
      ADMIN.users.status = String(($("userStatus") || {}).value || "");
      return renderAdminView();
    }
    if (action === "user-open") return openUserDrawer(target.dataset.id);
    if (["user-ban", "user-unban", "user-role", "user-balance"].includes(action)) {
      return runUserAction(action, target);
    }
    if (action === "deposit-filter") {
      ADMIN.deposits.status = String(($("depositStatus") || {}).value || "");
      ADMIN.deposits.q = String(($("depositQ") || {}).value || "");
      ADMIN.deposits.method_code = String(($("depositMethodCode") || {}).value || "");
      ADMIN.deposits.user = String(($("depositUser") || {}).value || "");
      ADMIN.deposits.from = String(($("depositFrom") || {}).value || "");
      ADMIN.deposits.to = String(($("depositTo") || {}).value || "");
      ADMIN.deposits.min = String(($("depositMin") || {}).value || "");
      ADMIN.deposits.max = String(($("depositMax") || {}).value || "");
      ADMIN.deposits.page = 1;
      return renderAdminView();
    }
    if (action === "deposit-reset") {
      ADMIN.deposits = {
        status: "", tab: ADMIN.deposits.tab, q: "", method_code: "", user: "",
        from: "", to: "", min: "", max: "", page: 1
      };
      return renderAdminView();
    }
    if (action === "deposit-page") {
      ADMIN.deposits.page = Math.max(1, Number(target.dataset.page) || 1);
      return renderAdminView();
    }
    if (action === "deposit-approve") {
      const ok = await confirmAction({
        title: "Approve deposit",
        message: "Credit " + money(Number(target.dataset.amount)) + " to " + target.dataset.user + "'s wallet?",
        confirmLabel: "Approve deposit"
      });
      if (!ok) return;
      try {
        const result = await api.post("/admin/deposits/" + target.dataset.id + "/approve");
        toast("Deposit approved — new balance " + money(result.balance_cents) + ".", "success");
        ADMIN.lookups.services = null;
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "deposit-reject") {
      const values = await confirmAction({
        title: "Reject deposit",
        message: "Reject the " + money(Number(target.dataset.amount)) + " request from " + target.dataset.user + "? No money moves.",
        confirmLabel: "Reject deposit",
        tone: "danger",
        fields: [{ name: "note", label: "Note", placeholder: "why it is rejected" }]
      });
      if (!values) return;
      try {
        await api.post("/admin/deposits/" + target.dataset.id + "/reject", { note: values.note });
        toast("Deposit rejected.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "deposits-tab") {
      const next = String(target.dataset.tab || "deposits");
      ADMIN.deposits.tab = ["payment-methods", "wallet"].includes(next) ? next : "deposits";
      return renderAdminView();
    }
    if (action === "wallet-filter") {
      ADMIN.wallet.q = String(($("walletQ") || {}).value || "");
      ADMIN.wallet.kind = String(($("walletKind") || {}).value || "");
      ADMIN.wallet.user = String(($("walletUser") || {}).value || "");
      ADMIN.wallet.from = String(($("walletFrom") || {}).value || "");
      ADMIN.wallet.to = String(($("walletTo") || {}).value || "");
      ADMIN.wallet.page = 1;
      return renderAdminView();
    }
    if (action === "wallet-reset") {
      ADMIN.wallet = { q: "", kind: "", user: "", from: "", to: "", page: 1 };
      return renderAdminView();
    }
    if (action === "wallet-page") {
      ADMIN.wallet.page = Math.max(1, Number(target.dataset.page) || 1);
      return renderAdminView();
    }
    if (action === "payment-method-new") return openPaymentMethodDrawer("");
    if (action === "payment-method-edit") return openPaymentMethodDrawer(String(target.dataset.code || ""));
    if (action === "payment-method-save") {
      return savePaymentMethodDrawer(
        String(target.dataset.code || ""),
        target.dataset.create === "1"
      );
    }
    if (action === "payment-method-toggle") {
      const enabled = target.dataset.enabled !== "1";
      try {
        await api.patch(
          "/admin/payment-methods/" + encodeURIComponent(target.dataset.code),
          { enabled: enabled }
        );
        toast("Payment method " + (enabled ? "enabled" : "disabled") + ".", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "order-filter") {
      ADMIN.orders.status = String(($("orderStatus") || {}).value || "");
      ADMIN.orders.user = String(($("orderUser") || {}).value || "");
      ADMIN.orders.service = String(($("orderService") || {}).value || "");
      ADMIN.orders.search = String(($("orderSearch") || {}).value || "");
      ADMIN.orders.from = String(($("orderFrom") || {}).value || "");
      ADMIN.orders.to = String(($("orderTo") || {}).value || "");
      ADMIN.orders.page = 1;
      return renderAdminView();
    }
    if (action === "order-reset") {
      ADMIN.orders = { status: "", user: "", service: "", search: "", from: "", to: "", page: 1 };
      return renderAdminView();
    }
    if (action === "order-page") {
      ADMIN.orders.page = Math.max(1, Number(target.dataset.page) || 1);
      return renderAdminView();
    }
    if (["order-cancel", "order-complete", "order-partial", "order-resend"].includes(action)) {
      return runOrderAction(action, target);
    }
    if (action === "service-tab") {
      ADMIN.services.tab = String(target.dataset.tab || "services");
      ADMIN.services.selected.clear();
      return renderAdminView();
    }
    if (action === "service-toggle") {
      const enabled = target.dataset.enabled !== "1";
      if (!enabled) {
        const ok = await confirmAction({
          title: "Disable service",
          message: "Customers will not be able to order this service until it is enabled again.",
          confirmLabel: "Disable",
          tone: "danger"
        });
        if (!ok) return;
      }
      try {
        await api.patch("/admin/services/" + encodeURIComponent(target.dataset.code), { enabled: enabled });
        ADMIN.lookups.services = null;
        toast("Service " + (enabled ? "enabled" : "disabled") + ".", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "service-edit") return openServiceDrawer(target.dataset.code);
    if (action === "service-save") return saveServiceDrawer(target.dataset.code);
    if (action === "services-bulk") return bulkServices(String(target.dataset.mode || "enable"));
    if (action === "category-create") {
      try {
        await api.post("/admin/categories", {
          platform: String(($("newCategoryPlatform") || {}).value || "instagram"),
          name: String(($("newCategoryName") || {}).value || "").trim(),
          sort_order: Number(($("newCategorySort") || {}).value || 0),
          enabled: String(($("newCategoryEnabled") || {}).value || "1") === "1"
        });
        ADMIN.lookups.categories = null;
        toast("Category created.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "category-toggle") {
      const enabled = target.dataset.enabled !== "1";
      if (!enabled) {
        const ok = await confirmAction({
          title: "Disable category",
          message: "Its services stay in the catalog, but the category is hidden from the buy page.",
          confirmLabel: "Disable",
          tone: "danger"
        });
        if (!ok) return;
      }
      try {
        await api.patch("/admin/categories/" + target.dataset.id, { enabled: enabled });
        ADMIN.lookups.categories = null;
        toast("Category updated.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "price-create") {
      const serviceCode = String(($("newRuleService") || {}).value || "");
      const role = String(($("newRuleRole") || {}).value || "");
      try {
        await api.post("/admin/price-rules", {
          service_code: serviceCode || null,
          role: role || null,
          min_quantity: Number(($("newRuleMin") || {}).value || 0),
          discount_bps: Number(($("newRuleDiscount") || {}).value || 0),
          enabled: String(($("newRuleEnabled") || {}).value || "1") === "1"
        });
        toast("Price rule created.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "price-toggle") {
      const enabled = target.dataset.enabled !== "1";
      if (!enabled) {
        const ok = await confirmAction({
          title: "Disable price rule",
          message: "Customers go back to the base price for this rule's scope.",
          confirmLabel: "Disable",
          tone: "danger"
        });
        if (!ok) return;
      }
      try {
        await api.patch("/admin/price-rules/" + target.dataset.id, { enabled: enabled });
        toast("Price rule updated.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "provider-sync") {
      try {
        const result = await api.post("/admin/providers/" + encodeURIComponent(target.dataset.code) + "/sync-services");
        ADMIN.lookups.services = null;
        ADMIN.lookups.providers = null;
        toast("Sync finished: " + JSON.stringify(result.created || 0) + " created, " + JSON.stringify(result.updated || 0) + " updated.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "provider-balance") {
      try {
        const result = await api.post("/admin/providers/" + encodeURIComponent(target.dataset.code) + "/check-balance");
        ADMIN.lookups.providers = null;
        toast("Balance: " + money(result.balance_cents), "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "provider-poll") {
      try {
        const result = await api.post("/admin/providers/poll-now");
        toast(result.updated + " open order(s) updated.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "ticket-filter") {
      ADMIN.tickets.status = String(($("ticketStatus") || {}).value || "");
      ADMIN.tickets.priority = String(($("ticketPriority") || {}).value || "");
      ADMIN.tickets.category = String(($("ticketCategory") || {}).value || "");
      ADMIN.tickets.assigned = String(($("ticketAssigned") || {}).value || "");
      ADMIN.tickets.search = String(($("ticketSearch") || {}).value || "");
      return renderAdminView();
    }
    if (action === "ticket-open") {
      ADMIN.tickets.openId = String(target.dataset.id || "");
      ADMIN.lookups.admins = ADMIN.lookups.admins || null;
      return renderAdminView();
    }
    if (action === "ticket-back") {
      ADMIN.tickets.openId = "";
      return renderAdminView();
    }
    if (action === "ticket-apply") return applyTicketChanges(target.dataset.id);
    if (action === "ticket-reply") return submitTicketReply(target.dataset.id);
    if (action === "refill-filter") {
      ADMIN.refills.status = String(($("refillStatus") || {}).value || "");
      return renderAdminView();
    }
    if (action === "refill-done") {
      const ok = await confirmAction({
        title: "Mark refill done",
        message: "Confirm the refill was delivered to the customer's order.",
        confirmLabel: "Mark done"
      });
      if (!ok) return;
      try {
        await api.post("/admin/refills/" + target.dataset.id + "/done");
        toast("Refill marked done.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "refill-reject") {
      const values = await confirmAction({
        title: "Reject refill",
        message: "The customer sees the note on the request.",
        confirmLabel: "Reject refill",
        tone: "danger",
        fields: [{ name: "note", label: "Note", placeholder: "why the refill is rejected" }]
      });
      if (!values) return;
      try {
        await api.post("/admin/refills/" + target.dataset.id + "/reject", { note: values.note });
        toast("Refill rejected.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
    if (action === "report-download") {
      const params = new URLSearchParams({ report: String(target.dataset.report || "orders") });
      const from = String(($("reportFrom") || {}).value || "");
      const to = String(($("reportTo") || {}).value || "");
      if (from) params.set("from", from);
      if (to) params.set("to", to);
      const anchor = document.createElement("a");
      anchor.href = "/admin/analytics/export.csv?" + params.toString();
      anchor.download = "analytics-" + params.get("report") + ".csv";
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      toast("Preparing the " + params.get("report") + " CSV…", "info");
      return;
    }
    if (action === "audit-filter") {
      ADMIN.audit = {
        entity_type: String(($("auditEntityType") || {}).value || ""),
        entity_id: String(($("auditEntityId") || {}).value || ""),
        actor: String(($("auditActor") || {}).value || ""),
        action: String(($("auditAction") || {}).value || ""),
        from: String(($("auditFrom") || {}).value || ""),
        to: String(($("auditTo") || {}).value || "")
      };
      return renderAdminView();
    }
    if (action === "audit-reset") {
      ADMIN.audit = { entity_type: "", entity_id: "", actor: "", action: "", from: "", to: "" };
      return renderAdminView();
    }
    if (action === "job-run") {
      const ok = await confirmAction({
        title: "Run " + target.dataset.name + " now",
        message: "The job runs immediately, bypassing its interval (but not its lock).",
        confirmLabel: "Run now"
      });
      if (!ok) return;
      try {
        const result = await api.post("/admin/jobs/" + encodeURIComponent(target.dataset.name) + "/run");
        toast("Job finished: " + (result.status || "ok"), "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
      return renderAdminView();
    }
  }

  /* --------------------------------------------------------------- events */
  let bound = false;

  function bindAdminEvents() {
    if (bound) return;
    bound = true;
    confirmSessionElements();

    document.addEventListener("click", (event) => {
      const adminAction = event.target.closest("[data-admin-action]");
      if (adminAction) {
        event.preventDefault();
        handleAdminAction(String(adminAction.dataset.adminAction || ""), adminAction);
        return;
      }
      if (event.target.closest("[data-confirm-close]")) {
        closeConfirm(null);
        return;
      }
      if (event.target.closest("#confirmSubmit")) {
        closeConfirm(confirmValues());
        return;
      }
      if (event.target.closest("[data-drawer-close]")) {
        closeDrawer();
        return;
      }
      const actionTarget = event.target.closest("[data-action]");
      if (actionTarget) {
        const action = actionTarget.dataset.action;
        if (action === "sidebar-open") {
          $("sidebar").classList.remove("-translate-x-full");
          $("sidebarOverlay").classList.remove("hidden");
        } else if (action === "sidebar-close") {
          $("sidebar").classList.add("-translate-x-full");
          $("sidebarOverlay").classList.add("hidden");
        } else if (action === "user-menu") {
          event.stopPropagation();
          $("userDropdown").classList.toggle("hidden");
        } else if (action === "logout") {
          logout();
        }
        return;
      }
      const menu = $("userDropdown");
      if (menu && !event.target.closest("#userMenuButton")) menu.classList.add("hidden");
      if (!event.target.closest("#adminSearchWrap")) closeAdminSearch();
    });

    document.addEventListener("change", (event) => {
      if (event.target.matches("[data-service-select]")) {
        const code = event.target.dataset.serviceSelect;
        if (event.target.checked) ADMIN.services.selected.add(code);
        else ADMIN.services.selected.delete(code);
      }
      if (event.target.matches("[data-service-select-all]")) {
        const services = ADMIN.lookups.services || [];
        if (event.target.checked) services.forEach((service) => ADMIN.services.selected.add(service.code));
        else ADMIN.services.selected.clear();
        renderAdminView();
      }
    });

    document.addEventListener("input", (event) => {
      if (event.target.closest("#confirmFields")) renderConfirmHint();
      if (event.target.id === "adminSearch") scheduleAdminSearch(event.target.value);
    });

    document.addEventListener("keydown", (event) => {
      if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        const tag = String((event.target.tagName || "")).toLowerCase();
        const editing = ["input", "textarea", "select"].includes(tag) ||
          event.target.isContentEditable;
        if (!editing) {
          const input = $("adminSearch");
          if (input) {
            event.preventDefault();
            input.focus();
            input.select();
          }
        }
        return;
      }
      if (event.key === "Enter" && event.target.id === "adminSearch" &&
          ADMIN.search.open && (ADMIN.search.flat || []).length) {
        event.preventDefault();
        openFirstSearchResult();
        return;
      }
      if (event.key !== "Escape") return;
      if (ADMIN.search.open) {
        closeAdminSearch();
      } else if (!$("confirmModal").classList.contains("hidden")) closeConfirm(null);
      else if (!$("drawer").classList.contains("hidden")) closeDrawer();
    });

    window.addEventListener("hashchange", renderAdminView);
  }

  function paintAdminChrome() {
    if (typeof paintUser === "function") paintUser(SESSION_USER);
    if ($("userName")) $("userName").textContent = SESSION_USER.username;
    if ($("avatarInitial")) $("avatarInitial").textContent = avatarInitial(SESSION_USER);
    if ($("userEmail")) $("userEmail").textContent = SESSION_USER.email;
  }

  /* ----------------------------------------------------------------- boot */
  async function initAdminPanel() {
    try {
      await loadSession();
    } catch (err) {
      SESSION_USER = null;
    }
    if (!SESSION_USER) {
      location.replace("auth.html?mode=login");
      return;
    }
    if (SESSION_USER.role !== "admin") {
      location.replace("dashboard.html");
      return;
    }
    applyBrand();
    paintAdminChrome();
    bindAdminEvents();
    await renderAdminView();
  }

  document.addEventListener("DOMContentLoaded", initAdminPanel);
})();
