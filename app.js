/* ==========================================================================
   app.js — shared prototype logic (auth, wallet, orders, routing, UI).
   No backend: everything persists in localStorage and is intentionally
   lightweight. Passwords are stored in plain text — this is demo data only.
   ========================================================================== */

/* --------------------------------------------------------- brand + storage */
const BRAND = "MSTAR Panel"; // change once, every page follows

const K = {
  users: "smm.users",
  session: "smm.session",
  orders: "smm.orders",
  pending: "smm.pending",
  flash: "smm.flash",
  seq: "smm.seq"
};

const storage = (function () {
  const memory = new Map();
  let available = true;
  try {
    localStorage.setItem("__smm_probe", "1");
    localStorage.removeItem("__smm_probe");
  } catch (err) {
    available = false;
  }
  return {
    get(key, fallback) {
      try {
        const raw = available ? localStorage.getItem(key) : memory.get(key);
        return raw == null ? fallback : JSON.parse(raw);
      } catch (err) {
        return fallback;
      }
    },
    set(key, value) {
      const raw = JSON.stringify(value);
      try {
        if (available) localStorage.setItem(key, raw);
        else memory.set(key, raw);
      } catch (err) {
        memory.set(key, raw);
      }
    },
    remove(key) {
      try {
        if (available) localStorage.removeItem(key);
        else memory.delete(key);
      } catch (err) {
        memory.delete(key);
      }
    }
  };
})();

/* --------------------------------------------------------------- utilities */
const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function money(n) {
  const value = Number(n) || 0;
  if (value === 0) return "$0.00";
  if (value < 0.01) return "$" + value.toFixed(4);
  if (value < 1) return "$" + value.toFixed(3);
  return "$" + value.toFixed(2);
}

function decimals(n, d) {
  return Number(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}

function whole(n) {
  return Number(n).toLocaleString("en-US");
}

function isEmail(value) {
  return /^[^\s@]+@[^\s@]+\.[a-z]{2,}$/i.test(String(value || "").trim());
}

function normalizeUrl(value) {
  let v = String(value || "").trim();
  if (!v) return null;
  if (!/^https?:\/\//i.test(v)) {
    if (/^[\w-]+(\.[\w-]+)+(\/\S*)?$/i.test(v)) v = "https://" + v;
    else return null;
  }
  try {
    const parsed = new URL(v);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.toString() : null;
  } catch (err) {
    return null;
  }
}

function chargeOf(rate, qty) {
  return Math.round(((Number(rate) / 1000) * Number(qty)) * 1000) / 1000;
}

function formatCount(value, format) {
  if (format === "compact") {
    if (value >= 1e9) return (value / 1e9).toFixed(1).replace(/\.0$/, "") + "B";
    if (value >= 1e6) return (value / 1e6).toFixed(1).replace(/\.0$/, "") + "M";
    if (value >= 1e3) return (value / 1e3).toFixed(1).replace(/\.0$/, "") + "K";
    return String(Math.round(value));
  }
  if (format === "price") return "$" + Number(value).toFixed(4);
  return whole(Math.round(value));
}

/* -------------------------------------------------------------------- auth */
function users() {
  return storage.get(K.users, []);
}

function saveUsers(list) {
  storage.set(K.users, list);
}

function findUser(identity) {
  const key = String(identity || "").trim().toLowerCase();
  return users().find((u) => u.username.toLowerCase() === key || u.email.toLowerCase() === key) || null;
}

function currentUser() {
  const session = storage.get(K.session, null);
  if (!session) return null;
  return users().find((u) => u.username === session.username) || null;
}

function setBalance(username, balance) {
  const list = users();
  const user = list.find((u) => u.username === username);
  if (!user) return;
  user.balance = Math.round(balance * 1000) / 1000;
  saveUsers(list);
}

/* ------------------------------------------------------------------ orders */
function allOrders() {
  return storage.get(K.orders, []);
}

function saveOrders(list) {
  storage.set(K.orders, list);
}

function ordersFor(username) {
  return allOrders().filter((o) => o.user === username).sort((a, b) => b.id - a.id);
}

function nextOrderId() {
  const current = Number(storage.get(K.seq, 104000));
  const next = current + 1;
  storage.set(K.seq, next);
  return next;
}

function createOrder(data) {
  const list = allOrders();
  const order = {
    id: nextOrderId(),
    user: data.user,
    platform: data.platform,
    platformName: data.platformName,
    type: data.type,
    typeLabel: data.typeLabel,
    unit: data.unit || data.typeLabel,
    tier: data.tier,
    tierName: data.tierName,
    qty: Number(data.qty),
    link: data.link,
    charge: Math.round(Number(data.charge) * 1000) / 1000,
    status: data.status || "Pending",
    createdAt: Date.now()
  };
  list.push(order);
  saveOrders(list);
  return order;
}

function updateOrder(id, patch) {
  const list = allOrders();
  const order = list.find((o) => o.id === Number(id));
  if (!order) return null;
  Object.assign(order, patch, { updatedAt: Date.now() });
  saveOrders(list);
  return order;
}

function serviceFor(platform, type, tier) {
  const category = DATA.categoriesFor(platform).find((c) => c.type === type);
  if (!category) return null;
  return category.services.find((s) => s.tier === tier) || category.services[0] || null;
}

function seedOrders(username) {
  if (ordersFor(username).length) return;
  const templates = [
    { platform: "instagram", type: "followers", tier: "real", qty: 1000, link: "https://www.instagram.com/p/C7xK2mNqR4t/", status: "Pending" },
    { platform: "tiktok", type: "views", tier: "high", qty: 5000, link: "https://www.tiktok.com/@creatorstudio/video/7301234567890123456", status: "Pending" },
    { platform: "youtube", type: "subscribers", tier: "real", qty: 500, link: "https://www.youtube.com/@creatorsstudio", status: "In Progress" },
    { platform: "instagram", type: "likes", tier: "premium", qty: 2500, link: "https://www.instagram.com/p/C8bL9vQpW2s/", status: "Completed" },
    { platform: "facebook", type: "likes", tier: "real", qty: 1000, link: "https://www.facebook.com/zuck/posts/1010958391", status: "Partial" },
    { platform: "twitter", type: "followers", tier: "high", qty: 200, link: "https://x.com/creatorstudio", status: "Refunded" }
  ];
  const list = allOrders();
  let seqValue = Number(storage.get(K.seq, 104000));
  templates.forEach((tpl, index) => {
    const service = serviceFor(tpl.platform, tpl.type, tpl.tier);
    if (!service) return;
    const platform = DATA.platformById(tpl.platform);
    const typeMeta = DATA.typeFor(tpl.platform, tpl.type);
    seqValue += 1;
    list.push({
      id: seqValue,
      user: username,
      platform: tpl.platform,
      platformName: platform.name,
      type: tpl.type,
      typeLabel: typeMeta.label,
      unit: service.unit,
      tier: service.tier,
      tierName: service.tierName,
      qty: tpl.qty,
      link: tpl.link,
      charge: chargeOf(service.rate, tpl.qty),
      status: tpl.status,
      createdAt: Date.now() - (index + 1) * 3600000,
      updatedAt: Date.now() - (index + 1) * 3600000
    });
  });
  saveOrders(list);
  storage.set(K.seq, seqValue);
}

const ORDER_STATUSES = ["Pending", "In Progress", "Processing", "Completed", "Partial", "Canceled", "Refunded"];
const ORDER_TABS = ["All", "Pending", "In Progress", "Completed", "Partial", "Processing", "Canceled", "Refunds"];

function statusCounts(list) {
  const counts = { All: list.length };
  ORDER_STATUSES.forEach((s) => (counts[s] = 0));
  list.forEach((o) => {
    if (counts[o.status] != null) counts[o.status] += 1;
  });
  return counts;
}

const STATUS_STYLE = {
  Pending: "bg-slate-100 text-slate-600 ring-slate-200",
  "In Progress": "bg-blue-50 text-blue-700 ring-blue-200",
  Processing: "bg-violet-50 text-violet-700 ring-violet-200",
  Completed: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  Partial: "bg-amber-50 text-amber-700 ring-amber-200",
  Canceled: "bg-rose-50 text-rose-700 ring-rose-200",
  Refunded: "bg-teal-50 text-teal-700 ring-teal-200"
};

function statusPill(status) {
  const style = STATUS_STYLE[status] || STATUS_STYLE.Pending;
  return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ' + style + '">' +
    '<span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' + escapeHtml(status) + "</span>";
}

/* -------------------------------------------------------------------- todo */
function toast(message, type) {
  let host = $("toastHost");
  if (!host) {
    host = document.createElement("div");
    host.id = "toastHost";
    host.className = "fixed bottom-5 right-5 z-[100] flex flex-col items-end gap-2";
    document.body.appendChild(host);
  }
  const kind = type || "success";
  const icons = {
    success: "fa-solid fa-circle-check text-emerald-500",
    error: "fa-solid fa-circle-exclamation text-rose-500",
    info: "fa-solid fa-circle-info text-blue-500"
  };
  const node = document.createElement("div");
  node.className = "flex max-w-xs items-center gap-2.5 rounded-xl border border-slate-200 bg-white px-4 py-3 text-sm text-slate-700 shadow-xl opacity-0 translate-y-2 transition duration-200";
  node.innerHTML = '<i class="' + (icons[kind] || icons.info) + '"></i><span>' + escapeHtml(message) + "</span>";
  host.appendChild(node);
  requestAnimationFrame(() => node.classList.remove("opacity-0", "translate-y-2"));
  setTimeout(() => {
    node.classList.add("opacity-0", "translate-y-2");
    setTimeout(() => node.remove(), 250);
  }, 3600);
}

function setFlash(message, type) {
  storage.set(K.flash, { message: message, type: type || "success" });
}

function consumeFlash() {
  const flash = storage.get(K.flash, null);
  if (flash && flash.message) {
    storage.remove(K.flash);
    toast(flash.message, flash.type);
  }
}

/* --------------------------------------------------------------- page shared */
function applyBrand() {
  document.querySelectorAll("[data-brand]").forEach((node) => (node.textContent = BRAND));
  if (document.body.dataset.title) document.title = document.body.dataset.title + " · " + BRAND;
}

function avatarInitial(user) {
  return (user && user.username ? user.username[0] : "U").toUpperCase();
}

/* ================================================================ LANDING */
function initIndex() {
  const grid = $("servicesGrid");
  if (grid) {
    grid.innerHTML = DATA.landingPlatforms.map((entry) => {
      const p = entry.platform;
      const links = entry.services.map((svc) =>
        '<li><a class="text-[13px] text-slate-500 transition hover:text-blue-600" href="service.html?platform=' +
        encodeURIComponent(p.id) + "&service=" + encodeURIComponent(svc.key) + '">Buy ' +
        escapeHtml(p.short || p.name) + " " + escapeHtml(svc.label) + "</a></li>"
      ).join("");
      const more = entry.more
        ? '<li><a class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-blue-600 hover:text-blue-700" href="service.html?platform=' + encodeURIComponent(p.id) + '&service=' + encodeURIComponent(entry.services[0].key) + '">+' + entry.more + ' More <i class="fa-solid fa-arrow-right text-[10px]"></i></a></li>'
        : "";
      return (
        '<div class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm transition hover:-translate-y-0.5 hover:shadow-md">' +
        '<div class="flex items-center gap-2.5">' +
        '<span class="grid h-9 w-9 place-items-center rounded-xl text-[15px]" style="color:' + p.color + ";background:" + p.tint + '"><i class="' + p.icon + '"></i></span>' +
        '<h3 class="text-sm font-bold text-[#0F172A]">' + escapeHtml(p.name) + "</h3></div>" +
        '<ul class="mt-4 space-y-2.5">' + links + more + "</ul></div>"
      );
    }).join("");
  }

  const navMenu = $("servicesMenu");
  if (navMenu) {
    navMenu.innerHTML = DATA.landingPlatforms.map((entry) =>
      '<a href="service.html?platform=' + encodeURIComponent(entry.platform.id) + "&service=" + encodeURIComponent(entry.services[0].key) +
      '" class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 hover:text-blue-600">' +
      '<i class="' + entry.platform.icon + ' w-4 text-center" style="color:' + entry.platform.color + '"></i>' +
      escapeHtml(entry.platform.short || entry.platform.name) + "</a>"
    ).join("");
  }

  const toggle = $("servicesToggle");
  if (toggle && navMenu) {
    toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      navMenu.classList.toggle("hidden");
    });
    document.addEventListener("click", () => navMenu.classList.add("hidden"));
  }

  const activity = $("liveActivity");
  if (activity && DATA.activities.length) {
    let index = 0;
    activity.textContent = DATA.activities[0];
    setInterval(() => {
      index = (index + 1) % DATA.activities.length;
      activity.classList.add("opacity-0");
      setTimeout(() => {
        activity.textContent = DATA.activities[index];
        activity.classList.remove("opacity-0");
      }, 300);
    }, 4000);
  }

  const heroForm = $("heroForm");
  if (heroForm) {
    heroForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("heroEmail");
      const email = input.value.trim();
      if (email && !isEmail(email)) {
        toast("Enter a valid email address.", "error");
        input.focus();
        return;
      }
      location.href = "auth.html?mode=signup" + (email ? "&email=" + encodeURIComponent(email) : "");
    });
  }

  const statsBar = $("statsBar");
  if (statsBar) {
    const run = () => {
      statsBar.querySelectorAll("[data-count]").forEach((node) => {
        const target = parseFloat(node.dataset.count);
        const format = node.dataset.format || "plain";
        if (format === "price") {
          node.textContent = formatCount(target, "price");
          return;
        }
        const start = performance.now();
        const duration = 1400;
        const step = (now) => {
          const progress = Math.min(1, (now - start) / duration);
          const eased = 1 - Math.pow(1 - progress, 3);
          node.textContent = formatCount(target * eased, format);
          if (progress < 1) requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      });
    };
    if ("IntersectionObserver" in window) {
      const observer = new IntersectionObserver((entries) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            run();
            observer.disconnect();
          }
        });
      }, { threshold: 0.3 });
      observer.observe(statsBar);
    } else {
      run();
    }
  }

  renderPublicAuthArea();
  renderFaq();
}

function renderPublicAuthArea() {
  const area = $("navAuth");
  if (!area) return;
  const user = currentUser();
  if (user) {
    area.innerHTML =
      '<a href="dashboard.html#orders" class="inline-flex items-center gap-2 rounded-full bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-blue-700">' +
      '<i class="fa-solid fa-gauge-high text-xs"></i>Dashboard</a>' +
      '<span class="hidden items-center gap-2 rounded-full border border-slate-200 px-3 py-1.5 text-sm font-semibold text-slate-700 sm:inline-flex">' +
      '<span class="grid h-6 w-6 place-items-center rounded-full bg-blue-50 text-[11px] font-bold text-blue-600">' + escapeHtml(avatarInitial(user)) + "</span>" +
      escapeHtml(user.username) + "</span>";
  } else {
    area.innerHTML =
      '<a href="auth.html?mode=login" class="rounded-full border border-slate-200 px-5 py-2.5 text-sm font-semibold text-slate-700 transition hover:border-slate-300 hover:bg-slate-50">Log in</a>' +
      '<a href="auth.html?mode=signup" class="rounded-full bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white shadow-sm transition hover:bg-blue-700">Sign Up</a>';
  }
}

function renderFaq() {
  const host = $("faqList");
  if (!host) return;
  host.innerHTML = DATA.faqs.map((item, index) =>
    '<div class="rounded-2xl border border-slate-200/80 bg-white">' +
    '<button type="button" class="flex w-full items-center gap-4 px-5 py-4 text-left text-sm font-semibold text-[#0F172A]" data-faq="' + index + '">' +
    escapeHtml(item.q) + '<i class="fa-solid fa-plus ml-auto text-xs text-slate-400 transition"></i></button>' +
    '<div class="hidden px-5 pb-4 text-sm leading-relaxed text-slate-500" data-faq-body="' + index + '">' + escapeHtml(item.a) + "</div></div>"
  ).join("");
  host.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-faq]");
    if (!btn) return;
    const body = host.querySelector('[data-faq-body="' + btn.dataset.faq + '"]');
    const icon = btn.querySelector("i");
    body.classList.toggle("hidden");
    icon.classList.toggle("rotate-45");
  });
  const reviews = $("reviewGrid");
  if (reviews) {
    reviews.innerHTML = DATA.reviews.map((r) =>
      '<figure class="rounded-2xl border border-slate-200/80 bg-white p-6 shadow-sm">' +
      '<div class="flex gap-0.5 text-amber-400">' + '<i class="fa-solid fa-star text-xs"></i>'.repeat(r.rating) + "</div>" +
      '<blockquote class="mt-3 text-sm leading-relaxed text-slate-600">&ldquo;' + escapeHtml(r.text) + "&rdquo;</blockquote>" +
      '<figcaption class="mt-4 flex items-center gap-3"><span class="grid h-9 w-9 place-items-center rounded-full bg-slate-100 text-xs font-bold text-slate-600">' +
      escapeHtml(r.name[0]) + '</span><div><div class="text-sm font-semibold text-[#0F172A]">' + escapeHtml(r.name) +
      '</div><div class="text-xs text-slate-400">' + escapeHtml(r.handle) + "</div></div></figcaption></figure>"
    ).join("");
  }
}

/* ================================================================= SERVICE */
const QUANTITIES = [100, 500, 1000, 5000, 10000, 25000, 50000, 100000];

function initServicePage() {
  const params = new URLSearchParams(location.search);
  const platform = DATA.platformById(params.get("platform") || "instagram");
  const type = DATA.typeFor(platform.id, params.get("service") || "followers");

  const state = { tier: "real", qty: 100 };

  const title = $("svcTitle");
  const sub = $("svcSub");
  const desc = $("svcDesc");
  if (title) {
    title.innerHTML = "Buy " + escapeHtml(platform.name) + " " + escapeHtml(type.label) +
      ' <span class="block bg-gradient-to-r from-blue-600 via-indigo-500 to-violet-500 bg-clip-text text-transparent">with Instant Engagement</span>';
  }
  if (sub) sub.textContent = "Instant delivery · " + type.avg + " start · " + (type.guaranteed ? "guaranteed refill" : "no refill");
  if (desc) {
    desc.textContent = "Order " + platform.name + " " + type.label.toLowerCase() + " from " + BRAND +
      ". Paste the public link, choose a package and watch delivery start in minutes. No password, no app install and no risk to your account.";
  }

  const priceFor = (qty, tierKey) => {
    const tier = DATA.tiers.find((t) => t.key === tierKey) || DATA.tiers[0];
    return Math.round((type.base * tier.mult / 1000) * qty * 1000) / 1000;
  };

  const tierHost = $("tierTabs");
  if (tierHost) {
    tierHost.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-tier]");
      if (!btn) return;
      state.tier = btn.dataset.tier;
      paintTiers();
      renderPackages();
      updateTotal();
    });
  }

  function paintTiers() {
    tierHost.querySelectorAll("[data-tier]").forEach((btn) => {
      const active = btn.dataset.tier === state.tier;
      btn.className = "relative flex flex-col items-center justify-center rounded-full px-3 py-2.5 text-xs font-semibold transition sm:text-sm " +
        (active ? "bg-white text-blue-600 shadow-sm ring-1 ring-slate-200" : "text-slate-500 hover:text-slate-700");
    });
  }

  const packageHost = $("packages");
  if (packageHost) {
    packageHost.addEventListener("click", (e) => {
      const tile = e.target.closest("[data-qty]");
      if (!tile) return;
      state.qty = Number(tile.dataset.qty);
      renderPackages();
      updateTotal();
    });
  }

  function renderPackages() {
    packageHost.innerHTML = QUANTITIES.map((qty) => {
      const price = priceFor(qty, state.tier);
      const old = price / 0.67;
      const selected = qty === state.qty;
      const ribbon = qty === 10000
        ? '<span class="absolute -top-2.5 left-3 rounded-full bg-emerald-500 px-2 py-0.5 text-[9px] font-bold uppercase tracking-wide text-white">Best Seller</span>'
        : qty === 100000
          ? '<span class="absolute -top-2.5 left-3 rounded-full bg-violet-500 px-2 py-0.5 text-[9px] font-bold uppercase tracking-wide text-white">Bulk Price</span>'
          : "";
      return (
        '<button type="button" data-qty="' + qty + '" class="relative rounded-2xl border bg-white p-3.5 text-left transition ' +
        (selected ? "border-blue-600 ring-2 ring-blue-100" : "border-slate-200 hover:border-blue-200 hover:shadow-sm") + '">' +
        ribbon +
        (selected ? '<i class="fa-solid fa-circle-check absolute right-2.5 top-2.5 text-sm text-blue-600"></i>' : "") +
        '<div class="text-base font-extrabold text-[#0F172A]">' + whole(qty) + "</div>" +
        '<div class="text-[11px] text-slate-400">' + escapeHtml(type.unit) + "</div>" +
        '<div class="mt-2 flex items-center gap-1.5">' +
        '<span class="rounded bg-rose-50 px-1.5 py-0.5 text-[9px] font-bold text-rose-500">33% OFF</span>' +
        '<span class="text-[11px] text-slate-400 line-through">' + money(old) + "</span></div>" +
        '<div class="mt-1 text-sm font-bold text-blue-600">' + money(price) + "</div></button>"
      );
    }).join("");
  }

  function updateTotal() {
    const price = priceFor(state.qty, state.tier);
    const label = $("totalPrice");
    const unit = $("unitHint");
    if (label) label.textContent = money(price);
    if (unit) unit.textContent = decimals(type.base * (DATA.tiers.find((t) => t.key === state.tier) || DATA.tiers[0]).mult, 2) + " / 1000 " + type.unit.toLowerCase();
  }

  function showLinkError(message) {
    const box = $("linkError");
    if (!box) return;
    box.textContent = message;
    box.classList.remove("hidden");
  }

  function clearLinkError() {
    const box = $("linkError");
    if (box) box.classList.add("hidden");
  }

  const linkInput = $("targetLink");
  if (linkInput) {
    linkInput.addEventListener("input", () => {
      if (normalizeUrl(linkInput.value)) clearLinkError();
    });
  }

  const buyBtn = $("buyNow");
  if (buyBtn) {
    buyBtn.addEventListener("click", () => {
      const value = linkInput ? linkInput.value : "";
      const link = normalizeUrl(value);
      if (!link) {
        showLinkError("Paste a valid link, e.g. https://www." + platform.id + ".com/your-post");
        if (linkInput) linkInput.focus();
        return;
      }
      clearLinkError();

      const price = priceFor(state.qty, state.tier);
      const tierName = (DATA.tiers.find((t) => t.key === state.tier) || DATA.tiers[0]).name;
      const pending = {
        platform: platform.id,
        platformName: platform.name,
        type: type.key,
        typeLabel: type.label,
        tier: state.tier,
        tierName: tierName,
        qty: state.qty,
        price: price,
        charge: price,
        link: link,
        createdAt: Date.now()
      };

      const user = currentUser();
      if (!user) {
        storage.set(K.pending, pending);
        location.href = "auth.html?redirect=checkout";
        return;
      }
      if (user.balance < price) {
        showLinkError("Not enough balance (" + money(user.balance) + "). Top up in your dashboard first.");
        return;
      }

      createOrder({
        user: user.username,
        platform: pending.platform,
        platformName: pending.platformName,
        type: pending.type,
        typeLabel: pending.typeLabel,
        unit: type.unit,
        tier: pending.tier,
        tierName: pending.tierName,
        qty: pending.qty,
        link: pending.link,
        charge: pending.charge,
        status: "Pending"
      });
      setBalance(user.username, user.balance - price);
      setFlash("Order placed — delivery starts shortly.", "success");
      location.href = "dashboard.html#orders";
    });
  }

  const modal = $("tierModal");
  const openers = document.querySelectorAll("[data-open-tiers]");
  openers.forEach((btn) => btn.addEventListener("click", () => modal.classList.remove("hidden")));
  if (modal) {
    modal.addEventListener("click", (e) => {
      if (e.target === modal || e.target.closest("[data-close-modal]")) modal.classList.add("hidden");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") modal.classList.add("hidden");
    });
  }

  paintTiers();
  renderPackages();
  updateTotal();
  renderAuthShortcut();
}

function renderAuthShortcut() {
  const host = $("authShortcut");
  if (!host) return;
  const user = currentUser();
  host.innerHTML = user
    ? '<a href="dashboard.html#orders" class="text-sm font-semibold text-blue-600 hover:text-blue-700">Dashboard</a>'
    : '<a href="auth.html?mode=login" class="text-sm font-semibold text-slate-600 hover:text-blue-600">Log in</a>' +
      '<a href="auth.html?mode=signup" class="ml-2 rounded-full bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700">Sign Up</a>';
}

/* ==================================================================== AUTH */
function initAuthPage() {
  const params = new URLSearchParams(location.search);
  let mode = params.get("mode") === "signup" ? "signup" : "login";

  const forms = { login: $("loginForm"), signup: $("signupForm") };
  if (!forms.login || !forms.signup) return;
  const title = $("authTitle");
  const sub = $("authSub");
  const tabs = document.querySelectorAll("#authTabs [data-mode]");

  function setMode(next) {
    mode = next;
    tabs.forEach((tab) => {
      const active = tab.dataset.mode === mode;
      tab.className = "flex-1 rounded-full px-4 py-2.5 text-sm font-semibold transition " +
        (active ? "bg-white text-blue-600 shadow-sm" : "text-slate-500 hover:text-slate-700");
    });
    forms.login.classList.toggle("hidden", mode !== "login");
    forms.signup.classList.toggle("hidden", mode !== "signup");
    title.textContent = mode === "login" ? "Welcome back" : "Create your account";
    sub.textContent = mode === "login"
      ? "Log in to track orders, manage your wallet and re-order in one click."
      : "Start with a $5.00 demo balance and place your first order in under a minute.";
    try {
      history.replaceState(null, "", "?mode=" + mode);
    } catch (err) {
      /* file:// origins may disallow history rewrites — harmless */
    }
  }

  tabs.forEach((tab) => tab.addEventListener("click", () => setMode(tab.dataset.mode)));
  document.querySelectorAll("[data-switch]").forEach((link) =>
    link.addEventListener("click", (e) => {
      e.preventDefault();
      setMode(link.dataset.switch);
    })
  );

  const emailParam = params.get("email");
  if (emailParam && $("suEmail")) $("suEmail").value = emailParam;

  function setError(name, message) {
    const node = document.querySelector('[data-error="' + name + '"]');
    if (!node) return;
    node.textContent = message || "";
    node.classList.toggle("hidden", !message);
  }

  function clearErrors() {
    document.querySelectorAll("[data-error]").forEach((n) => {
      n.textContent = "";
      n.classList.add("hidden");
    });
    const banner = $("authBanner");
    if (banner) banner.classList.add("hidden");
  }

  function showBanner(message) {
    const banner = $("authBanner");
    if (!banner) return;
    banner.textContent = message;
    banner.classList.remove("hidden");
  }

  function finish(user) {
    storage.set(K.session, { username: user.username, at: Date.now() });
    const pending = storage.get(K.pending, null);
    if (pending) {
      storage.remove(K.pending);
      const fresh = currentUser();
      if (fresh.balance < pending.price) {
        setFlash("Your pending order was not placed: balance is too low.", "error");
      } else {
        createOrder({
          user: fresh.username,
          platform: pending.platform,
          platformName: pending.platformName,
          type: pending.type,
          typeLabel: pending.typeLabel,
          tier: pending.tier,
          tierName: pending.tierName,
          qty: pending.qty,
          link: pending.link,
          charge: pending.charge,
          status: "Pending"
        });
        setBalance(fresh.username, fresh.balance - pending.price);
        setFlash("Order placed — delivery starts shortly.", "success");
      }
    }
    location.href = "dashboard.html#orders";
  }

  /* ---- signup ---- */
  forms.signup.addEventListener("submit", (e) => {
    e.preventDefault();
    clearErrors();
    const username = $("suUsername").value.trim();
    const email = $("suEmail").value.trim();
    const password = $("suPassword").value;
    const terms = $("suTerms").checked;
    let ok = true;

    if (!/^[a-zA-Z0-9_]{3,20}$/.test(username)) {
      setError("username", "3-20 characters, letters, numbers and underscores.");
      ok = false;
    } else if (findUser(username)) {
      setError("username", "That username is already taken.");
      ok = false;
    }
    if (!isEmail(email)) {
      setError("email", "Enter a valid email address.");
      ok = false;
    } else if (users().some((u) => u.email.toLowerCase() === email.toLowerCase())) {
      setError("email", "An account with that email already exists.");
      ok = false;
    }
    if (password.length < 6) {
      setError("password", "At least 6 characters.");
      ok = false;
    }
    if (!terms) {
      setError("terms", "Please accept the Terms of Service.");
      ok = false;
    }
    if (!ok) return;

    const user = { username: username, email: email, password: password, balance: 5, createdAt: Date.now() };
    saveUsers(users().concat(user));
    finish(user);
  });

  /* ---- login ---- */
  forms.login.addEventListener("submit", (e) => {
    e.preventDefault();
    clearErrors();
    const identity = $("liIdentity").value.trim();
    const password = $("liPassword").value;
    let ok = true;

    if (!identity) {
      setError("identity", "Enter your email or username.");
      ok = false;
    }
    if (!password) {
      setError("password", "Enter your password.");
      ok = false;
    }
    if (!ok) return;

    const user = findUser(identity);
    if (!user || user.password !== password) {
      showBanner("Incorrect email/username or password. Please try again.");
      return;
    }
    finish(user);
  });

  const googleBtn = $("googleBtn");
  if (googleBtn) {
    googleBtn.addEventListener("click", () => toast("Google sign-in is mocked in this prototype.", "info"));
  }

  setMode(mode);
}

/* =============================================================== DASHBOARD */
const VIEW_TITLES = {
  orders: "Orders",
  services: "Browse Services",
  "new-order": "New Order",
  affiliate: "Affiliate Program",
  invoice: "Invoice",
  support: "Support",
  updates: "Updates",
  api: "API"
};

function initDashboard() {
  const user = currentUser();
  if (!user) {
    location.replace("auth.html?mode=login");
    return;
  }

  seedOrders(user.username);
  const fresh = currentUser();
  paintUser(fresh);
  bindChrome();
  renderView();
  consumeFlash();
  startSimulation();
}

function paintUser(user) {
  if ($("balanceDisplay")) $("balanceDisplay").textContent = money(user.balance);
  if ($("userName")) $("userName").textContent = user.username;
  if ($("avatarInitial")) $("avatarInitial").textContent = avatarInitial(user);
  if ($("userEmail")) $("userEmail").textContent = user.email;
}

function refreshBalance() {
  const user = currentUser();
  if (user && $("balanceDisplay")) $("balanceDisplay").textContent = money(user.balance);
}

function bindChrome() {
  window.addEventListener("hashchange", renderView);

  document.addEventListener("click", (e) => {
    const target = e.target.closest("[data-action]");
    if (!target) {
      const menu = $("userDropdown");
      if (menu && !e.target.closest("#userMenuButton")) menu.classList.add("hidden");
      return;
    }
    const action = target.dataset.action;

    if (action === "sidebar-open") {
      document.getElementById("sidebar").classList.remove("-translate-x-full");
      if ($("sidebarOverlay")) $("sidebarOverlay").classList.remove("hidden");
    }
    if (action === "sidebar-close") {
      document.getElementById("sidebar").classList.add("-translate-x-full");
      if ($("sidebarOverlay")) $("sidebarOverlay").classList.add("hidden");
    }
    if (action === "user-menu") {
      e.stopPropagation();
      $("userDropdown").classList.toggle("hidden");
    }
    if (action === "logout") {
      storage.remove(K.session);
      location.href = "index.html";
    }
    if (action === "demo") {
      toast(target.dataset.message || "This action is mocked in the prototype.", "info");
    }
  });
}

function currentRoute() {
  const hash = location.hash.replace("#", "");
  return hash || "orders";
}

function renderView() {
  const route = currentRoute();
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

  if (route === "orders") {
    host.innerHTML = ordersView();
    refreshOrders();
  } else if (route === "services") {
    host.innerHTML = servicesView();
    refreshServices();
  } else if (route === "new-order") {
    host.innerHTML = newOrderView();
    setupNewOrder();
  } else {
    host.innerHTML = comingSoonView(VIEW_TITLES[route] || "Coming soon");
  }
  window.scrollTo(0, 0);
  if ($("pageCrumb")) $("pageCrumb").textContent = VIEW_TITLES[route] || "Orders";
}

/* ------------------------------------------------------------------ orders */
function ordersView() {
  return (
    '<div class="space-y-5">' +
    '<header class="flex flex-wrap items-end gap-3">' +
    '<div><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">Orders</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Track every delivery, cancel pending orders and request refills.</p></div>' +
    '<button type="button" data-action="demo" data-message="Export started (mock)." class="ml-auto inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-sm font-semibold text-slate-600 hover:bg-slate-50"><i class="fa-solid fa-download text-xs"></i>Export</button>' +
    "</header>" +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4">' +
    '<div class="relative"><i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="ordersSearch" type="search" placeholder="Search orders by ID, service or link…" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none transition focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></div>' +
    '<div id="ordersTabs" class="mt-4 flex gap-2 overflow-x-auto pb-1"></div></div>' +
    '<div id="ordersTableHost" class="hidden overflow-hidden rounded-2xl border border-slate-200/80 bg-white md:block"></div>' +
    '<div id="ordersCardsHost" class="space-y-3 md:hidden"></div>' +
    "</div>"
  );
}

function filteredOrders() {
  const user = currentUser();
  if (!user) return [];
  let list = ordersFor(user.username);
  const search = ($("ordersSearch") ? $("ordersSearch").value : "").trim().toLowerCase();
  if (search) {
    list = list.filter((o) =>
      String(o.id).includes(search) ||
      (o.platformName + " " + o.typeLabel).toLowerCase().includes(search) ||
      String(o.link).toLowerCase().includes(search)
    );
  }
  return list;
}

function orderTabs(all) {
  const counts = statusCounts(all);
  const tabs = ORDER_TABS;
  return tabs.map((tab) => {
    const key = tab === "Refunds" ? "Refunded" : tab;
    const active = stateOrderFilter === tab;
    const count = tab === "All" ? counts.All : counts[key] || 0;
    return (
      '<button type="button" data-order-tab="' + tab + '" class="inline-flex shrink-0 items-center gap-2 rounded-full px-4 py-2 text-xs font-semibold transition ' +
      (active ? "bg-blue-600 text-white shadow-sm" : "bg-slate-100 text-slate-600 hover:bg-slate-200") + '">' +
      escapeHtml(tab) +
      '<span class="rounded-full px-1.5 py-0.5 text-[10px] font-bold ' + (active ? "bg-white/20 text-white" : "bg-white text-slate-500") + '">' + count + "</span></button>"
    );
  }).join("");
}

let stateOrderFilter = "All";

function refreshOrders() {
  const host = $("ordersTableHost");
  if (!host) return;
  const all = ordersFor(currentUser().username);
  $("ordersTabs").innerHTML = orderTabs(all);

  let list = filteredOrders();
  if (stateOrderFilter !== "All") {
    const key = stateOrderFilter === "Refunds" ? "Refunded" : stateOrderFilter;
    list = list.filter((o) => o.status === key);
  }

  if (!list.length) {
    const empty =
      '<div class="flex flex-col items-center gap-2 px-6 py-16 text-center">' +
      '<span class="grid h-12 w-12 place-items-center rounded-2xl bg-slate-100 text-slate-400"><i class="fa-regular fa-folder-open"></i></span>' +
      '<p class="text-sm font-semibold text-slate-700">No orders here yet</p>' +
      '<p class="text-xs text-slate-400">Try another tab or place your first order.</p>' +
      '<a href="#new-order" class="mt-2 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white">New Order</a></div>';
    host.innerHTML = '<div class="divide-y divide-slate-100">' + empty + "</div>";
    $("ordersCardsHost").innerHTML = empty;
    return;
  }

  const head =
    '<table class="w-full min-w-[860px] text-left">' +
    '<thead class="bg-slate-50/70 text-[11px] uppercase tracking-wide text-slate-400"><tr>' +
    '<th class="px-4 py-3 font-semibold">ID</th><th class="px-4 py-3 font-semibold">Service</th>' +
    '<th class="px-4 py-3 font-semibold">Link</th><th class="px-4 py-3 font-semibold">Charge</th>' +
    '<th class="px-4 py-3 font-semibold">Status</th><th class="px-4 py-3 text-right font-semibold">Action</th>' +
    "</tr></thead><tbody class=\"divide-y divide-slate-100\">";

  const rows = list.map((o) => {
    let action = '<span class="text-xs text-slate-300">—</span>';
    if (o.status === "Pending") {
      action = '<button type="button" data-cancel="' + o.id + '" class="rounded-lg border border-rose-200 px-2.5 py-1.5 text-[11px] font-semibold text-rose-600 hover:bg-rose-50">Cancel</button>';
    } else if (o.status === "Completed" || o.status === "Partial") {
      action = '<button type="button" data-refill="' + o.id + '" class="rounded-lg border border-slate-200 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 hover:bg-slate-50">Refill</button>';
    }
    return (
      '<tr class="hover:bg-slate-50/60">' +
      '<td class="whitespace-nowrap px-4 py-3 text-xs font-bold text-slate-500">#' + o.id + "</td>" +
      '<td class="px-4 py-3"><div class="text-sm font-semibold text-[#0F172A]">' + escapeHtml(o.platformName) + " " + escapeHtml(o.typeLabel) + "</div>" +
      '<div class="text-xs text-slate-400">[' + escapeHtml(o.tierName) + "] · " + whole(o.qty) + " " + escapeHtml(String(o.unit || o.typeLabel).toLowerCase()) + "</div></td>" +
      '<td class="px-4 py-3"><a href="' + escapeHtml(o.link) + '" target="_blank" rel="noopener noreferrer" class="block max-w-[220px] break-all text-xs text-blue-600 hover:underline">' + escapeHtml(o.link) + "</a></td>" +
      '<td class="whitespace-nowrap px-4 py-3 text-sm font-bold text-amber-500">' + money(o.charge) + "</td>" +
      "<td class=\"px-4 py-3\">" + statusPill(o.status) + "</td>" +
      '<td class="px-4 py-3 text-right">' + action + "</td></tr>"
    );
  }).join("");

  host.innerHTML = head + rows + "</tbody></table>";

  $("ordersCardsHost").innerHTML = list.map((o) =>
    '<article class="rounded-2xl border border-slate-200/80 bg-white p-4">' +
    '<div class="flex items-center justify-between"><span class="text-xs font-bold text-slate-400">#' + o.id + "</span>" + statusPill(o.status) + "</div>" +
    '<h3 class="mt-2 text-sm font-semibold text-[#0F172A]">' + escapeHtml(o.platformName) + " " + escapeHtml(o.typeLabel) + "</h3>" +
    '<p class="text-xs text-slate-400">[' + escapeHtml(o.tierName) + "] · " + whole(o.qty) + "</p>" +
    '<a href="' + escapeHtml(o.link) + '" target="_blank" rel="noopener noreferrer" class="mt-2 block break-all text-xs text-blue-600">' + escapeHtml(o.link) + "</a>" +
    '<div class="mt-3 flex items-center justify-between border-t border-slate-100 pt-3"><span class="text-sm font-bold text-amber-500">' + money(o.charge) + "</span>" +
    (o.status === "Pending"
      ? '<button type="button" data-cancel="' + o.id + '" class="rounded-lg border border-rose-200 px-3 py-1.5 text-xs font-semibold text-rose-600">Cancel</button>'
      : o.status === "Completed" || o.status === "Partial"
        ? '<button type="button" data-refill="' + o.id + '" class="rounded-lg border border-slate-200 px-3 py-1.5 text-xs font-semibold text-slate-600">Refill</button>'
        : "") +
    "</div></article>"
  ).join("");
}

function cancelOrder(id) {
  const order = allOrders().find((o) => o.id === Number(id));
  if (!order || order.status !== "Pending") return;
  const user = currentUser();
  updateOrder(order.id, { status: "Canceled" });
  setBalance(user.username, user.balance + order.charge);
  refreshBalance();
  refreshOrders();
  toast("Order #" + order.id + " canceled — " + money(order.charge) + " refunded.", "success");
}

/* ---------------------------------------------------------------- services */
const stateSvc = { platform: "all", search: "", guarantee: "all", expanded: new Set() };

function servicesView() {
  return (
    '<div class="space-y-5">' +
    '<header><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">Browse Services</h1>' +
    '<p class="mt-1 text-sm text-slate-500">1,248 services across every major platform. Prices per 1,000.</p></header>' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4"><div class="flex flex-col gap-3 md:flex-row">' +
    '<div class="relative flex-1"><i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="svcSearch" type="search" placeholder="Search services, e.g. Instagram followers" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></div>' +
    '<select id="svcGuarantee" class="rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-600 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50">' +
    '<option value="all">Services Filter: All</option><option value="guaranteed">Guaranteed only</option><option value="not">Not guaranteed</option></select>' +
    '<button type="button" data-action="svc-search" class="rounded-xl bg-blue-600 px-6 py-2.5 text-sm font-semibold text-white hover:bg-blue-700"><i class="fa-solid fa-magnifying-glass mr-1.5 text-xs"></i>Search</button>' +
    "</div></div>" +
    '<div id="platformRow" class="flex flex-wrap items-center gap-2"></div>' +
    '<div id="servicesList" class="space-y-3"></div>' +
    "</div>"
  );
}

function refreshServices() {
  paintPlatformRow();
  paintServiceList();
}

const PLATFORM_FILTERS = [
  "instagram", "tiktok", "youtube", "twitter", "spotify", "telegram", "facebook",
  "discord", "reddit", "snapchat", "linkedin", "whatsapp", "tumblr", "quora"
];

function paintPlatformRow() {
  const host = $("platformRow");
  if (!host) return;
  const entries = [{ id: "all", name: "All", icon: "fa-solid fa-border-all", color: "#0F172A" }].concat(
    PLATFORM_FILTERS.map((id) => DATA.platformById(id))
  );
  const icons = entries.map((p) => {
    const active = stateSvc.platform === p.id;
    return '<button type="button" data-platform="' + p.id + '" title="' + escapeHtml(p.name) + '" class="grid h-11 w-11 place-items-center rounded-full border bg-white text-base transition ' +
      (active ? "border-transparent ring-2 ring-blue-500 ring-offset-2" : "border-slate-200 hover:border-slate-300") + '">' +
      '<i class="' + p.icon + '" style="color:' + (p.id === "all" ? "#0F172A" : p.color) + '"></i></button>';
  }).join("");
  host.innerHTML = icons +
    '<button type="button" data-action="demo" data-message="12 more platforms available in the full catalog." class="rounded-full border border-dashed border-slate-300 px-3 py-2 text-xs font-semibold text-slate-500 hover:bg-slate-50">+6 More</button>' +
    '<button type="button" data-action="expand-all" class="ml-auto rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"><i class="fa-solid fa-angles-down mr-1.5"></i>Expand all</button>';
}

function visibleCategories() {
  const search = stateSvc.search.trim().toLowerCase();
  return DATA.categories.filter((cat) => {
    if (stateSvc.platform !== "all" && cat.platform !== stateSvc.platform) return false;
    if (stateSvc.guarantee === "guaranteed" && !cat.guaranteed) return false;
    if (stateSvc.guarantee === "not" && cat.guaranteed) return false;
    if (!search) return true;
    return cat.name.toLowerCase().includes(search) || cat.services.some((s) => s.name.toLowerCase().includes(search));
  });
}

function paintServiceList() {
  const host = $("servicesList");
  if (!host) return;
  const list = visibleCategories();
  if (!list.length) {
    host.innerHTML = '<div class="rounded-2xl border border-slate-200/80 bg-white px-6 py-14 text-center">' +
      '<p class="text-sm font-semibold text-slate-700">No services match that filter</p>' +
      '<p class="mt-1 text-xs text-slate-400">Try another platform or clear the search.</p></div>';
    return;
  }
  host.innerHTML = list.map((cat) => {
    const platform = DATA.platformById(cat.platform);
    const open = stateSvc.expanded.has(cat.id) || !!stateSvc.search.trim();
    const rows = cat.services.map((s) =>
      "<tr class=\"border-t border-slate-100 text-sm\">" +
      '<td class="px-4 py-3 text-xs font-semibold text-slate-500">' + s.id + "</td>" +
      '<td class="px-4 py-3 font-medium text-[#0F172A]">' + escapeHtml(s.name) + "</td>" +
      '<td class="px-4 py-3 font-semibold text-amber-500">' + money(s.rate) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + whole(s.min) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + whole(s.max) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + escapeHtml(s.avg) + "</td>" +
      '<td class="px-4 py-3 text-right"><button type="button" data-buy="' + s.id + '" class="rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700">Buy</button></td></tr>'
    ).join("");
    return (
      '<section class="overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
      '<button type="button" data-cat="' + cat.id + '" class="flex w-full items-center gap-3 px-4 py-3 text-left">' +
      '<span class="grid h-9 w-9 shrink-0 place-items-center rounded-xl text-base" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
      '<span class="min-w-0 leading-tight"><span class="block truncate text-sm font-bold text-[#0F172A]">' + escapeHtml(cat.name) + "</span>" +
      '<span class="mt-1 flex items-center gap-2"><span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-500">' + escapeHtml(cat.tag) + "</span></span></span>" +
      '<span class="ml-auto grid h-6 w-6 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500">' + cat.services.length + "</span>" +
      '<i class="fa-solid fa-chevron-down text-xs text-slate-400 transition ' + (open ? "rotate-180" : "") + '"></i></button>' +
      '<div class="' + (open ? "" : "hidden ") + 'overflow-x-auto border-t border-slate-100">' +
      '<table class="w-full min-w-[720px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
      '<th class="px-4 py-2.5 font-semibold">ID</th><th class="px-4 py-2.5 font-semibold">Service</th>' +
      '<th class="px-4 py-2.5 font-semibold">Rate / 1000</th><th class="px-4 py-2.5 font-semibold">Min</th>' +
      '<th class="px-4 py-2.5 font-semibold">Max</th><th class="px-4 py-2.5 font-semibold">Avg time</th>' +
      '<th class="px-4 py-2.5"></th></tr></thead><tbody>' + rows + "</tbody></table></div></section>"
    );
  }).join("");
}

/* --------------------------------------------------------------- new order */
function newOrderView() {
  const user = currentUser();
  const userOrders = user ? ordersFor(user.username) : [];
  const spent = userOrders
    .filter((o) => o.status !== "Canceled" && o.status !== "Refunded")
    .reduce((sum, o) => sum + o.charge, 0);
  const balance = user ? user.balance : 0;
  const serviceCount = DATA.categories.reduce((total, cat) => total + cat.services.length, 0);

  return (
    '<div class="space-y-5">' +
    '<header><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">New Order</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Pick a service, paste your link and we start within minutes.</p></header>' +

    '<div class="grid gap-4 sm:grid-cols-3">' +
    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5">' +
    '<div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-blue-50 text-blue-600"><i class="fa-solid fa-wallet"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">Account</span></div>' +
    '<div class="mt-3 text-2xl font-extrabold tracking-tight text-ink">' + money(balance) + "</div>" +
    '<div class="text-xs font-medium text-slate-500">Account Balance</div></div>' +
    '<button type="button" data-action="demo" data-message="Deposits are mocked in this prototype." class="flex w-full items-center justify-center gap-1.5 bg-blue-50 py-2.5 text-xs font-bold text-blue-700 transition hover:bg-blue-100">Add Funds <i class="fa-solid fa-arrow-right text-[10px]"></i></button>' +
    "</div>" +

    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5">' +
    '<div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-emerald-50 text-emerald-600"><i class="fa-solid fa-receipt"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">History</span></div>' +
    '<div class="mt-3 text-2xl font-extrabold tracking-tight text-ink">' + whole(userOrders.length) + "</div>" +
    '<div class="text-xs font-medium text-slate-500">My Orders</div></div>' +
    '<a href="#orders" class="flex w-full items-center justify-center gap-1.5 bg-emerald-50 py-2.5 text-xs font-bold text-emerald-700 transition hover:bg-emerald-100">See Orders <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
    "</div>" +

    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5">' +
    '<div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-rose-50 text-rose-600"><i class="fa-solid fa-coins"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">Lifetime</span></div>' +
    '<div class="mt-3 text-2xl font-extrabold tracking-tight text-ink">' + money(spent) + "</div>" +
    '<div class="text-xs font-medium text-slate-500">Total Spent</div></div>' +
    '<a href="#invoice" class="flex w-full items-center justify-center gap-1.5 bg-rose-50 py-2.5 text-xs font-bold text-rose-700 transition hover:bg-rose-100">View Invoices <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
    "</div>" +
    "</div>" +

    '<div id="noPreselectBar" class="hidden items-center gap-3 rounded-2xl border border-blue-200 bg-blue-50 px-4 py-3">' +
    '<i class="fa-solid fa-circle-info text-blue-500"></i>' +
    '<p class="min-w-0 truncate text-sm text-slate-600">Selected: <span id="noPreselectName" class="font-semibold text-ink"></span></p>' +
    '<button type="button" id="noChangeButton" class="ml-auto shrink-0 text-xs font-bold text-blue-600 hover:text-blue-700">Change</button>' +
    "</div>" +

    '<div class="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_360px]">' +

    '<form id="newOrderForm" class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm sm:p-6">' +
    '<div class="flex gap-1 rounded-full bg-slate-100 p-1.5">' +
    '<button type="button" data-no-tab="order" class="flex-1 rounded-full bg-white px-3 py-2 text-xs font-bold text-blue-600 shadow-sm transition sm:text-sm">New Order</button>' +
    '<button type="button" data-no-tab="search" class="flex-1 rounded-full px-3 py-2 text-xs font-semibold text-slate-500 transition hover:text-slate-700 sm:text-sm">Search</button>' +
    '<button type="button" data-no-tab="bulk" class="flex-1 rounded-full px-3 py-2 text-xs font-semibold text-slate-500 transition hover:text-slate-700 sm:text-sm">Bulk Order</button>' +
    "</div>" +

    '<div data-no-panel="order" class="mt-5">' +
    '<div class="grid gap-4 sm:grid-cols-2">' +
    '<label class="block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Platform</span>' +
    '<select id="noPlatform" class="w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></select></label>' +

    '<div class="block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Category</span>' +
    '<div class="relative" data-picker="cat">' +
    '<select id="noCategory" class="hidden"></select>' +
    '<button type="button" id="catButton" class="flex w-full items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left text-sm outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50">' +
    '<span id="catButtonLabel" class="min-w-0 flex-1 truncate text-slate-400">Select category</span>' +
    '<i class="fa-solid fa-chevron-down shrink-0 text-[10px] text-slate-400"></i></button>' +
    '<div id="catPanel" class="absolute left-0 right-0 z-30 mt-2 hidden overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">' +
    '<div class="border-b border-slate-100 p-2">' +
    '<input id="catSearch" type="search" placeholder="Search categories…" class="w-full rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs text-slate-700 outline-none focus:border-blue-300 focus:bg-white"></div>' +
    '<div id="catList" class="max-h-60 overflow-y-auto p-1.5"></div></div></div></div>' +

    '<div class="block sm:col-span-2"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Service</span>' +
    '<div class="relative" data-picker="svc">' +
    '<select id="noService" class="hidden"></select>' +
    '<button type="button" id="svcButton" disabled class="flex w-full items-start gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50 disabled:cursor-not-allowed disabled:bg-slate-50">' +
    '<span id="svcButtonLabel" class="min-w-0 flex-1 text-xs text-slate-400">Choose a category first</span>' +
    '<i class="fa-solid fa-chevron-down mt-1 shrink-0 text-[10px] text-slate-400"></i></button>' +
    '<div id="svcPanel" class="absolute left-0 right-0 z-30 mt-2 hidden overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">' +
    '<div class="border-b border-slate-100 p-2">' +
    '<input id="svcSearch" type="search" placeholder="Search services by name or ID…" class="w-full rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs text-slate-700 outline-none focus:border-blue-300 focus:bg-white"></div>' +
    '<div id="svcList" class="max-h-72 overflow-y-auto p-1.5"></div></div></div></div>' +

    '<label class="block sm:col-span-2"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Link</span>' +
    '<input id="noLink" type="text" placeholder="https://www.instagram.com/p/…" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50">' +
    '<span id="noLinkError" class="mt-1.5 hidden text-xs font-medium text-rose-500"></span></label>' +

    '<div class="block sm:col-span-2"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Average completion time</span>' +
    '<div id="noAvgTime" class="rounded-xl border border-slate-200 bg-slate-100 px-3 py-2.5 text-sm font-semibold text-slate-600">—</div></div>' +

    '<label class="block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Quantity</span>' +
    '<input id="noQty" type="number" disabled placeholder="Select a service" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50 disabled:bg-slate-50 disabled:text-slate-400">' +
    '<span id="noQtyHint" class="mt-1.5 block text-right text-[11px] font-semibold text-blue-600"></span></label>' +
    '<div><span class="mb-1.5 block text-xs font-semibold text-slate-500">Charge</span>' +
    '<div id="noCharge" class="rounded-xl border border-amber-200 bg-amber-50 px-3 py-2.5 text-sm font-bold text-amber-600">$0.00</div>' +
    '<span class="mt-1.5 block text-xs text-slate-400">Balance: <span id="noBalance" class="font-semibold text-slate-600">$0.00</span></span></div>' +
    "</div>" +
    '<div id="noError" class="mt-4 hidden rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600"></div>' +
    '<button id="noPlaceOrder" type="submit" disabled class="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3 text-sm font-bold text-white shadow-sm transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300">' +
    '<i class="fa-solid fa-bolt text-xs"></i>Place Order</button>' +
    "</div>" +

    '<div data-no-panel="search" class="mt-5 hidden">' +
    '<label class="relative block">' +
    '<i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="noSearch" type="search" placeholder="Search by service name or ID" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50">' +
    "</label>" +
    '<div id="noSearchResults" class="mt-3 max-h-[420px] space-y-2 overflow-y-auto pr-1"></div>' +
    "</div>" +

    '<div data-no-panel="bulk" class="mt-5 hidden">' +
    '<label for="bulkInput" class="block text-xs font-semibold text-slate-500">Orders <span class="font-normal text-slate-400">— service ID | link | quantity</span></label>' +
    '<textarea id="bulkInput" rows="6" spellcheck="false" placeholder="service ID | link | quantity"' +
    ' class="mt-1.5 w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5 font-mono text-xs leading-6 text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></textarea>' +
    '<p class="mt-1.5 text-[11px] text-slate-400">Service IDs are shown in Browse Services. Every line is checked first — if one line fails, nothing is ordered.</p>' +
    '<ul id="bulkErrors" class="mt-3 hidden space-y-1 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2.5 text-xs text-rose-600"></ul>' +
    '<div class="mt-3 flex flex-wrap items-center gap-3">' +
    '<span class="text-xs text-slate-400">Balance: <span id="bulkBalance" class="font-semibold text-slate-600">$0.00</span></span>' +
    '<button type="button" id="bulkSubmit" class="ml-auto inline-flex items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-bold text-white shadow-sm transition hover:bg-blue-700">' +
    '<i class="fa-solid fa-list-check text-xs"></i>Submit bulk order</button>' +
    "</div></div>" +
    "</form>" +

    '<aside class="space-y-4 lg:sticky lg:top-24">' +
    '<section class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">' +
    '<h2 class="text-[10px] font-bold uppercase tracking-[0.14em] text-slate-400">Selected service</h2>' +
    '<div id="noSummary" class="mt-4"></div>' +
    '<div class="mt-5 border-t border-slate-100 pt-4">' +
    '<h3 class="text-xs font-bold text-ink">How to place an order?</h3>' +
    '<ol class="mt-2.5 space-y-2 text-xs leading-relaxed text-slate-500">' +
    '<li class="flex gap-2"><span class="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500">1</span>Paste your post or profile link.</li>' +
    '<li class="flex gap-2"><span class="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500">2</span>Choose how many you want (within min and max).</li>' +
    '<li class="flex gap-2"><span class="grid h-5 w-5 shrink-0 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500">3</span>Check the charge and submit.</li>' +
    "</ol></div></section></aside>" +
    "</div>" +
    "</div>"
  );
}

function selectedServiceFromForm() {
  const select = document.getElementById("noService");
  if (!select || !select.value) return null;
  return DATA.findService(select.value);
}

function miniStat(label, value) {
  return (
    '<div><div class="text-[9px] font-semibold uppercase tracking-wide text-slate-400">' + label + "</div>" +
    '<div class="mt-1 text-[11px] font-bold leading-tight text-ink">' + escapeHtml(value) + "</div></div>"
  );
}

function renderSelectedService() {
  const host = document.getElementById("noSummary");
  if (!host) return;
  const svc = selectedServiceFromForm();

  if (!svc) {
    host.innerHTML =
      '<div class="rounded-xl border border-dashed border-slate-200 bg-surface px-4 py-7 text-center">' +
      '<span class="mx-auto grid h-10 w-10 place-items-center rounded-xl bg-white text-slate-300 shadow-sm"><i class="fa-regular fa-lightbulb"></i></span>' +
      '<p class="mt-3 text-xs font-semibold text-slate-500">Choose a category and service to see details</p></div>';
    return;
  }

  const platform = DATA.platformById(svc.platform);
  host.innerHTML =
    '<div class="flex items-start gap-3">' +
    '<span class="grid h-11 w-11 shrink-0 place-items-center rounded-xl text-lg" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
    '<div class="min-w-0">' +
    '<div class="text-sm font-bold leading-snug text-ink">' + escapeHtml(svc.name) + "</div>" +
    '<div class="mt-1 text-[11px] text-slate-400">Service ID: ' + svc.id + " · " + (svc.guaranteed ? "Guaranteed" : "Not Guaranteed") + "</div>" +
    "</div></div>" +
    '<div class="mt-4 grid grid-cols-3 gap-1 rounded-xl bg-surface px-2 py-3 text-center">' +
    miniStat("Completion", svc.avg) +
    miniStat("Rate", money(svc.rate) + " / 1000") +
    miniStat("Limits", whole(svc.min) + "–" + whole(svc.max)) +
    "</div>";
}

function serviceFullText(svc) {
  return (
    "ID - " + svc.id + " " + svc.name +
    " | Start: " + svc.avg +
    " | " + (svc.guaranteed ? "Refill: 30 days" : "No refill") +
    " | Min " + whole(svc.min) + " - Max " + whole(svc.max) +
    " | " + money(svc.rate) + " per 1000"
  );
}

function serviceLabelHtml(svc) {
  return (
    '<span class="font-semibold text-ink">' + escapeHtml(svc.name) + "</span>" +
    '<span class="text-slate-500"> | Start: ' + escapeHtml(svc.avg) + " | " +
    (svc.guaranteed ? "Refill: 30 days" : "No refill") +
    " | Min " + whole(svc.min) + " - Max " + whole(svc.max) + ' | <span class="font-semibold text-amber-600">' +
    money(svc.rate) + " per 1000</span></span>"
  );
}

function serviceBadgeHtml(svc) {
  return '<span class="mr-1.5 inline-flex items-center rounded-md bg-blue-50 px-1.5 py-0.5 align-middle text-[10px] font-bold text-blue-600">ID ' + svc.id + "</span>";
}

function parseBulkLine(text) {
  let parts = text.split(/\s*\|\s*|\t+/).map((part) => part.trim()).filter(Boolean);
  if (parts.length !== 3 && text.includes(",")) {
    parts = text.split(/\s*,\s*/).map((part) => part.trim()).filter(Boolean);
  }
  if (parts.length !== 3) return { error: "Use the format: service ID | link | quantity" };

  const [idRaw, linkRaw, qtyRaw] = parts;
  if (!/^\d+$/.test(idRaw)) return { error: "Service ID must be a number" };

  const svc = DATA.findService(Number(idRaw));
  if (!svc) return { error: "No service with ID " + idRaw };

  const link = normalizeUrl(linkRaw);
  if (!link) return { error: "Invalid link" };

  if (!/^\d+$/.test(qtyRaw)) return { error: "Quantity must be a whole number" };
  const qty = Number(qtyRaw);
  if (qty < svc.min || qty > svc.max) {
    return { error: "Quantity must be " + whole(svc.min) + "–" + whole(svc.max) + " for " + svc.name };
  }

  return { svc, link, qty, charge: chargeOf(svc.rate, qty) };
}

function validateBulkOrders(raw) {
  const errors = [];
  const orders = [];

  String(raw || "").split(/\r?\n/).forEach((line, index) => {
    const text = line.trim();
    if (!text) return;
    const parsed = parseBulkLine(text);
    if (parsed.error) errors.push({ line: index + 1, message: parsed.error });
    else orders.push({ line: index + 1, svc: parsed.svc, link: parsed.link, qty: parsed.qty, charge: parsed.charge });
  });

  const total = orders.reduce((sum, row) => sum + row.charge, 0);
  return { orders, errors, total: Math.round(total * 1000) / 1000 };
}

function renderBulkErrors(errors) {
  const host = document.getElementById("bulkErrors");
  if (!host) return;
  if (!errors || !errors.length) {
    host.innerHTML = "";
    host.classList.add("hidden");
    return;
  }
  host.innerHTML = errors.map((issue) =>
    '<li class="flex gap-2"><span class="shrink-0 font-semibold">' +
    (issue.line ? "Line " + issue.line + ":" : "Bulk:") +
    "</span><span>" + escapeHtml(issue.message) + "</span></li>"
  ).join("");
  host.classList.remove("hidden");
}

let newOrderAbort = null;

function setupNewOrder() {
  const platformSelect = $("noPlatform");
  const categorySelect = $("noCategory");
  const serviceSelect = $("noService");
  const form = $("newOrderForm");
  if (!platformSelect || !categorySelect || !serviceSelect || !form) return;

  if (newOrderAbort) newOrderAbort.abort();
  newOrderAbort = new AbortController();
  const signal = newOrderAbort.signal;

  const prefill = window.__prefillService || null;
  window.__prefillService = null;

  const catButton = $("catButton");
  const catPanel = $("catPanel");
  const catList = $("catList");
  const catSearch = $("catSearch");
  const catButtonLabel = $("catButtonLabel");
  const svcButton = $("svcButton");
  const svcPanel = $("svcPanel");
  const svcList = $("svcList");
  const svcSearch = $("svcSearch");
  const svcButtonLabel = $("svcButtonLabel");
  const serviceCount = DATA.categories.reduce((total, cat) => total + cat.services.length, 0);

  /* ------------------------------------------------------------- tab bar */
  const TAB_ACTIVE = "flex-1 rounded-full bg-white px-3 py-2 text-xs font-bold text-blue-600 shadow-sm transition sm:text-sm";
  const TAB_IDLE = "flex-1 rounded-full px-3 py-2 text-xs font-semibold text-slate-500 transition hover:text-slate-700 sm:text-sm";

  function setTab(name) {
    document.querySelectorAll("[data-no-tab]").forEach((btn) => {
      btn.className = btn.dataset.noTab === name ? TAB_ACTIVE : TAB_IDLE;
    });
    document.querySelectorAll("[data-no-panel]").forEach((panel) => {
      panel.classList.toggle("hidden", panel.dataset.noPanel !== name);
    });
    if (name === "search") {
      const input = $("noSearch");
      if (input) input.focus();
    }
  }

  document.querySelectorAll("[data-no-tab]").forEach((btn) => {
    btn.addEventListener("click", () => setTab(btn.dataset.noTab));
  });

  /* --------------------------------------------------- category dropdown */
  function renderCategoryList(query) {
    if (!catList) return;
    const q = String(query || "").trim().toLowerCase();
    const cats = DATA.categoriesFor(platformSelect.value).filter((cat) => !q || cat.name.toLowerCase().includes(q));

    if (!cats.length) {
      catList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No categories match</p>';
      return;
    }

    catList.innerHTML = cats.map((cat) => {
      const platform = DATA.platformById(cat.platform);
      const active = categorySelect.value === cat.id;
      return (
        '<button type="button" data-pick-cat="' + cat.id + '" class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-xs" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(cat.name) + "</span>" +
        '<span class="block text-[10px] text-slate-400">' + escapeHtml(cat.tag) + " · " + cat.services.length + " services</span></span>" +
        (active ? '<i class="fa-solid fa-check text-[10px] text-blue-600"></i>' : "") +
        "</button>"
      );
    }).join("");
  }

  function openCategoryPanel() {
    if (!catPanel) return;
    closePickers();
    catPanel.classList.remove("hidden");
    if (catSearch) {
      catSearch.value = "";
      renderCategoryList("");
      catSearch.focus();
    }
  }

  if (catButton) {
    catButton.addEventListener("click", () => {
      if (catPanel.classList.contains("hidden")) openCategoryPanel();
      else catPanel.classList.add("hidden");
    });
  }
  if (catSearch) {
    catSearch.addEventListener("input", () => renderCategoryList(catSearch.value));
    catSearch.addEventListener("keydown", (e) => {
      if (e.key === "Enter") e.preventDefault();
      if (e.key === "Escape") catPanel.classList.add("hidden");
    });
  }
  if (catList) {
    catList.addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-cat]");
      if (!pick) return;
      categorySelect.value = pick.dataset.pickCat;
      categorySelect.dispatchEvent(new Event("change", { bubbles: true }));
      catPanel.classList.add("hidden");
    });
  }

  /* ---------------------------------------------------- service dropdown */
  function renderServiceList(query) {
    if (!svcList) return;
    const cat = DATA.findCategory(categorySelect.value);
    if (!cat) {
      svcList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">Choose a category first</p>';
      return;
    }

    const q = String(query || "").trim().toLowerCase();
    const services = cat.services.filter((svc) => !q || svc.name.toLowerCase().includes(q) || String(svc.id).includes(q));

    if (!services.length) {
      svcList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No services match</p>';
      return;
    }

    svcList.innerHTML = services.map((svc) => {
      const active = serviceSelect.value === String(svc.id);
      return (
        '<button type="button" data-pick-svc="' + svc.id + '" class="block w-full rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="flex items-start gap-2">' +
        '<span class="mt-0.5 shrink-0 rounded-md bg-blue-50 px-1.5 py-0.5 text-[10px] font-bold text-blue-600">ID ' + svc.id + "</span>" +
        '<span class="min-w-0 flex-1 text-[11px] leading-relaxed">' + serviceLabelHtml(svc) + "</span>" +
        "</span></button>"
      );
    }).join("");
  }

  function openServicePanel() {
    if (!svcPanel) return;
    closePickers();
    svcPanel.classList.remove("hidden");
    if (svcSearch) {
      svcSearch.value = "";
      renderServiceList("");
      svcSearch.focus();
    } else {
      renderServiceList("");
    }
  }

  if (svcButton) {
    svcButton.addEventListener("click", () => {
      if (!categorySelect.value) {
        openCategoryPanel();
        return;
      }
      if (svcPanel.classList.contains("hidden")) openServicePanel();
      else svcPanel.classList.add("hidden");
    });
  }
  if (svcSearch) {
    svcSearch.addEventListener("input", () => renderServiceList(svcSearch.value));
    svcSearch.addEventListener("keydown", (e) => {
      if (e.key === "Enter") e.preventDefault();
      if (e.key === "Escape") svcPanel.classList.add("hidden");
    });
  }
  if (svcList) {
    svcList.addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-svc]");
      if (!pick) return;
      serviceSelect.value = pick.dataset.pickSvc;
      serviceSelect.dispatchEvent(new Event("change", { bubbles: true }));
      svcPanel.classList.add("hidden");
    });
  }

  function closePickers() {
    if (catPanel) catPanel.classList.add("hidden");
    if (svcPanel) svcPanel.classList.add("hidden");
  }

  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-picker]")) closePickers();
  }, { signal });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closePickers();
  }, { signal });

  /* ---------------------------------------------------------- selection */
  function syncPickerLabels() {
    const cat = DATA.findCategory(categorySelect.value);
    if (catButtonLabel) {
      catButtonLabel.textContent = cat ? cat.name + " — " + cat.tag : "Select category";
      catButtonLabel.className = "min-w-0 flex-1 truncate " + (cat ? "text-slate-700" : "text-slate-400");
    }

    const svc = selectedServiceFromForm();
    if (svcButton) svcButton.disabled = !categorySelect.value;
    if (svcButtonLabel) {
      if (svc) {
        svcButtonLabel.className = "min-w-0 flex-1 text-[11px] leading-relaxed";
        svcButtonLabel.innerHTML = serviceBadgeHtml(svc) + serviceLabelHtml(svc);
      } else {
        svcButtonLabel.className = "min-w-0 flex-1 text-xs text-slate-400";
        svcButtonLabel.textContent = categorySelect.value ? "Select service" : "Choose a category first";
      }
    }
  }

  function syncSelection() {
    const svc = selectedServiceFromForm();
    const qtyInput = $("noQty");
    const placeButton = $("noPlaceOrder");

    if (placeButton) placeButton.disabled = !svc;

    if (svc) {
      qtyInput.disabled = false;
      qtyInput.min = svc.min;
      qtyInput.max = svc.max;
      const current = Number(qtyInput.value);
      if (qtyInput.value !== "" && (!Number.isFinite(current) || current < svc.min || current > svc.max)) {
        qtyInput.value = "";
      }
      const range = "Min: " + whole(svc.min) + " - Max: " + whole(svc.max);
      qtyInput.placeholder = range;
      if ($("noQtyHint")) $("noQtyHint").textContent = range;
      if ($("noAvgTime")) $("noAvgTime").textContent = svc.avg;
    } else {
      qtyInput.disabled = true;
      qtyInput.value = "";
      qtyInput.removeAttribute("min");
      qtyInput.removeAttribute("max");
      qtyInput.placeholder = "Select a service";
      if ($("noQtyHint")) $("noQtyHint").textContent = "";
      if ($("noAvgTime")) $("noAvgTime").textContent = "—";
    }

    syncPickerLabels();
    renderSelectedService();
    updateCharge();
  }

  function updateCharge() {
    const svc = selectedServiceFromForm();
    const qty = Number($("noQty").value) || 0;
    $("noCharge").textContent = money(svc ? chargeOf(svc.rate, qty) : 0);
    const user = currentUser();
    if ($("noBalance")) $("noBalance").textContent = money(user ? user.balance : 0);
    if ($("bulkBalance")) $("bulkBalance").textContent = money(user ? user.balance : 0);
  }

  function fillCategories(selectedCategory, selectedService) {
    const cats = DATA.categoriesFor(platformSelect.value);
    categorySelect.innerHTML = '<option value="">Select category</option>' +
      cats.map((c) => '<option value="' + c.id + '">' + escapeHtml(c.name) + " — " + escapeHtml(c.tag) + "</option>").join("");
    categorySelect.value = selectedCategory && cats.some((c) => c.id === selectedCategory) ? selectedCategory : "";
    fillServices(selectedService);
  }

  function fillServices(selectedService) {
    const cat = DATA.findCategory(categorySelect.value);
    serviceSelect.disabled = !cat;
    serviceSelect.innerHTML = '<option value="">' + (cat ? "Select service" : "Choose a category first") + "</option>" +
      (cat
        ? cat.services.map((s) => '<option value="' + s.id + '">' + escapeHtml(serviceFullText(s)) + "</option>").join("")
        : "");
    serviceSelect.value =
      selectedService && cat && cat.services.some((s) => s.id === Number(selectedService)) ? String(selectedService) : "";
    syncSelection();
  }

  function hidePreselectBar() {
    const bar = $("noPreselectBar");
    if (bar) {
      bar.classList.add("hidden");
      bar.classList.remove("flex");
    }
  }

  function showPreselectBar(svc) {
    const bar = $("noPreselectBar");
    if (!bar) return;
    $("noPreselectName").textContent = svc.name;
    bar.classList.remove("hidden");
    bar.classList.add("flex");
  }

  function applyServiceSelection(id) {
    const svc = DATA.findService(id);
    if (!svc) return;
    platformSelect.value = svc.platform;
    fillCategories(svc.category, svc.id);
    hidePreselectBar();
    setTab("order");
    const link = $("noLink");
    if (link) {
      link.scrollIntoView({ block: "center" });
      link.focus({ preventScroll: true });
    }
  }

  /* ------------------------------------------------------- search panel */
  function renderSearchResults(query) {
    const host = $("noSearchResults");
    if (!host) return;

    const q = String(query || "").trim().toLowerCase();
    if (!q) {
      host.innerHTML = '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">Search all ' +
        serviceCount + " services by name or ID.</div>";
      return;
    }

    const matches = [];
    DATA.categories.forEach((cat) => {
      cat.services.forEach((svc) => {
        if (String(svc.id).includes(q) || svc.name.toLowerCase().includes(q)) matches.push(svc);
      });
    });

    if (!matches.length) {
      host.innerHTML = '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">No services match “' +
        escapeHtml(query) + "”.</div>";
      return;
    }

    host.innerHTML = matches.slice(0, 40).map((svc) => {
      const platform = DATA.platformById(svc.platform);
      return (
        '<button type="button" data-pick-service="' + svc.id + '" class="flex w-full items-center gap-3 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left transition hover:border-blue-200 hover:bg-blue-50/40">' +
        '<span class="shrink-0 rounded-md bg-blue-50 px-1.5 py-0.5 text-[10px] font-bold text-blue-600">' + svc.id + "</span>" +
        '<span class="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-xs" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(svc.name) + "</span>" +
        '<span class="block text-[10px] text-slate-400">' + money(svc.rate) + " per 1000 · " + escapeHtml(svc.avg) + "</span></span>" +
        '<i class="fa-solid fa-arrow-right text-[10px] text-slate-300"></i></button>'
      );
    }).join("");
  }

  const searchInput = $("noSearch");
  if (searchInput) {
    searchInput.addEventListener("input", () => renderSearchResults(searchInput.value));
    searchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") e.preventDefault();
    });
    renderSearchResults("");
  }
  const searchResults = $("noSearchResults");
  if (searchResults) {
    searchResults.addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-service]");
      if (!pick) return;
      applyServiceSelection(Number(pick.dataset.pickService));
    });
  }

  /* ------------------------------------------------------------- events */
  platformSelect.addEventListener("change", () => {
    hidePreselectBar();
    fillCategories("", "");
  });
  categorySelect.addEventListener("change", () => {
    hidePreselectBar();
    fillServices("");
  });
  serviceSelect.addEventListener("change", () => {
    hidePreselectBar();
    syncSelection();
  });
  $("noQty").addEventListener("input", updateCharge);

  const changeButton = $("noChangeButton");
  if (changeButton) {
    changeButton.addEventListener("click", () => {
      hidePreselectBar();
      categorySelect.value = "";
      fillServices("");
      if (catButton) catButton.focus();
    });
  }

  /* ------------------------------------------------------ initial state */
  const platformIds = DATA.platforms.filter((p) => DATA.categoriesFor(p.id).length);
  platformSelect.innerHTML = platformIds
    .map((p) => '<option value="' + p.id + '">' + escapeHtml(p.name) + "</option>")
    .join("");
  platformSelect.value =
    prefill && platformIds.some((p) => p.id === prefill.platform) ? prefill.platform : platformIds[0].id;

  fillCategories(prefill ? prefill.category : "", prefill ? prefill.serviceId : "");

  if (prefill) {
    const svc = selectedServiceFromForm();
    if (svc) {
      showPreselectBar(svc);
      const qty = Number(prefill.qty);
      if (Number.isFinite(qty) && qty > 0) {
        $("noQty").value = qty;
        updateCharge();
      }
      setTimeout(() => {
        const link = $("noLink");
        if (!link) return;
        link.scrollIntoView({ block: "center" });
        link.focus({ preventScroll: true });
      }, 60);
    }
  }

  /* ---------------------------------------------------------- bulk tab */
  const bulkInput = $("bulkInput");
  if (bulkInput) {
    bulkInput.addEventListener("input", () => renderBulkErrors([]));
    const first = DATA.categories[0] && DATA.categories[0].services[0];
    const second = DATA.categories[1] && DATA.categories[1].services[0];
    if (first && second) {
      bulkInput.placeholder =
        first.id + " | https://www.instagram.com/p/C7xK2mNqR4t/ | " + first.min + "\n" +
        second.id + " | https://www.instagram.com/p/C8bL9vQpW2s/ | " + second.min;
    }
  }

  const bulkSubmit = $("bulkSubmit");
  if (bulkSubmit) {
    bulkSubmit.addEventListener("click", () => {
      const result = validateBulkOrders($("bulkInput").value);
      renderBulkErrors(result.errors);
      if (result.errors.length) return;

      if (!result.orders.length) {
        renderBulkErrors([{ line: 0, message: "Add at least one order line." }]);
        return;
      }

      const user = currentUser();
      if (!user) return;

      if (result.total > user.balance) {
        renderBulkErrors([{
          line: 0,
          message: "Total " + money(result.total) + " exceeds your balance (" + money(user.balance) + "). Nothing was placed."
        }]);
        return;
      }

      result.orders.forEach((row) => {
        createOrder({
          user: user.username,
          platform: row.svc.platform,
          platformName: DATA.platformById(row.svc.platform).name,
          type: row.svc.type,
          typeLabel: DATA.typeFor(row.svc.platform, row.svc.type).label,
          unit: row.svc.unit,
          tier: row.svc.tier,
          tierName: row.svc.tierName,
          qty: row.qty,
          link: row.link,
          charge: row.charge,
          status: "Pending"
        });
      });

      setBalance(user.username, user.balance - result.total);
      refreshBalance();
      $("bulkInput").value = "";
      renderBulkErrors([]);
      toast(result.orders.length + (result.orders.length === 1 ? " order placed" : " orders placed"), "success");
      location.hash = "#orders";
    });
  }

  /* ------------------------------------------------------- place order */
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const svc = selectedServiceFromForm();
    const errorBox = $("noError");
    errorBox.classList.add("hidden");
    $("noLinkError").classList.add("hidden");

    if (!svc) {
      errorBox.textContent = "Choose a category and service first.";
      errorBox.classList.remove("hidden");
      return;
    }

    const link = normalizeUrl($("noLink").value);
    if (!link) {
      $("noLinkError").textContent = "Paste a valid link, e.g. https://www.instagram.com/p/…";
      $("noLinkError").classList.remove("hidden");
      return;
    }

    const qty = Number($("noQty").value);
    if (!Number.isInteger(qty) || qty < svc.min || qty > svc.max) {
      errorBox.textContent = "Quantity must be between " + whole(svc.min) + " and " + whole(svc.max) + ".";
      errorBox.classList.remove("hidden");
      return;
    }

    const charge = chargeOf(svc.rate, qty);
    const user = currentUser();
    if (!user) return;
    if (user.balance < charge) {
      errorBox.textContent = "Not enough balance (" + money(user.balance) + "). Add funds to continue.";
      errorBox.classList.remove("hidden");
      return;
    }

    createOrder({
      user: user.username,
      platform: svc.platform,
      platformName: DATA.platformById(svc.platform).name,
      type: svc.type,
      typeLabel: DATA.typeFor(svc.platform, svc.type).label,
      unit: svc.unit,
      tier: svc.tier,
      tierName: svc.tierName,
      qty: qty,
      link: link,
      charge: charge,
      status: "Pending"
    });
    setBalance(user.username, user.balance - charge);
    refreshBalance();
    toast("Order placed for " + whole(qty) + " " + svc.unit.toLowerCase() + ".", "success");
    location.hash = "#orders";
  });
}

/* --------------------------------------------------------------- coming soon */
function comingSoonView(title) {
  return (
    '<div class="mx-auto max-w-xl rounded-2xl border border-slate-200/80 bg-white p-10 text-center shadow-sm">' +
    '<span class="mx-auto grid h-14 w-14 place-items-center rounded-2xl bg-blue-50 text-blue-600"><i class="fa-solid fa-wand-magic-sparkles text-lg"></i></span>' +
    '<h1 class="mt-4 text-xl font-extrabold text-[#0F172A]">' + escapeHtml(title) + "</h1>" +
    '<p class="mt-2 text-sm text-slate-500">This section is a placeholder in the prototype. Orders, services and the wallet are fully interactive.</p>' +
    '<a href="#orders" class="mt-5 inline-flex items-center gap-2 rounded-xl bg-blue-600 px-5 py-2.5 text-sm font-semibold text-white hover:bg-blue-700"><i class="fa-solid fa-arrow-left text-xs"></i>Back to orders</a></div>'
  );
}

/* --------------------------------------------------------------- simulation */
function startSimulation() {
  setInterval(() => {
    const user = currentUser();
    if (!user) return;
    const list = ordersFor(user.username);
    const inProgress = list.filter((o) => o.status === "In Progress");
    const pending = list.filter((o) => o.status === "Pending");
    if (!inProgress.length && !pending.length) return;

    if (inProgress.length) {
      updateOrder(inProgress[0].id, { status: "Completed" });
    } else {
      updateOrder(pending[0].id, { status: "In Progress" });
    }
    if (currentRoute() === "orders" && $("ordersTabs")) refreshOrders();
  }, 20000);
}

/* ------------------------------------------------------------- page routing */
document.addEventListener("DOMContentLoaded", () => {
  applyBrand();
  const page = document.body.dataset.page;

  document.addEventListener("click", (e) => {
    const menuToggle = e.target.closest("[data-menu-toggle]");
    if (menuToggle) {
      const panel = document.getElementById(menuToggle.dataset.menuToggle);
      if (panel) panel.classList.toggle("hidden");
      return;
    }
    const demo = e.target.closest("[data-demo]");
    if (demo) {
      e.preventDefault();
      toast(demo.dataset.demo, "info");
      return;
    }
    const tab = e.target.closest("[data-order-tab]");
    if (tab) {
      stateOrderFilter = tab.dataset.orderTab;
      refreshOrders();
      return;
    }
    const cancel = e.target.closest("[data-cancel]");
    if (cancel) {
      cancelOrder(cancel.dataset.cancel);
      return;
    }
    const refill = e.target.closest("[data-refill]");
    if (refill) {
      toast("Refill requested for order #" + refill.dataset.refill + ".", "info");
      return;
    }
    const cat = e.target.closest("[data-cat]");
    if (cat) {
      const id = cat.dataset.cat;
      if (stateSvc.expanded.has(id)) stateSvc.expanded.delete(id);
      else stateSvc.expanded.add(id);
      paintServiceList();
      return;
    }
    const platform = e.target.closest("[data-platform]");
    if (platform) {
      stateSvc.platform = platform.dataset.platform;
      paintPlatformRow();
      paintServiceList();
      return;
    }
    const buy = e.target.closest("[data-buy]");
    if (buy) {
      const svc = DATA.findService(buy.dataset.buy);
      if (!svc) return;
      window.__prefillService = { platform: svc.platform, category: svc.category, serviceId: svc.id };
      location.hash = "#new-order";
      return;
    }
    const expandAll = e.target.closest('[data-action="expand-all"]');
    if (expandAll) {
      const cats = visibleCategories();
      const allOpen = cats.every((c) => stateSvc.expanded.has(c.id));
      cats.forEach((c) => (allOpen ? stateSvc.expanded.delete(c.id) : stateSvc.expanded.add(c.id)));
      paintServiceList();
      return;
    }
    const svcSearch = e.target.closest('[data-action="svc-search"]');
    if (svcSearch) {
      const input = $("svcSearch");
      if (input) {
        stateSvc.search = input.value;
        paintServiceList();
      }
    }
  });

  document.addEventListener("input", (e) => {
    if (e.target.id === "ordersSearch" && $("ordersTabs")) refreshOrders();
    if (e.target.id === "svcSearch") {
      stateSvc.search = e.target.value;
      paintServiceList();
    }
  });

  document.addEventListener("change", (e) => {
    if (e.target.id === "svcGuarantee") {
      stateSvc.guarantee = e.target.value;
      paintServiceList();
    }
  });

  if (page === "index") initIndex();
  if (page === "service") initServicePage();
  if (page === "auth") initAuthPage();
  if (page === "dashboard") initDashboard();
});
