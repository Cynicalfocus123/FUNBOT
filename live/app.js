/* ==========================================================================
   app.js — page logic for the MSTAR Panel front-end.
   All account, catalog, wallet and order data comes from the API; the browser
   keeps no user, password, balance or order data in localStorage.
   ========================================================================== */

/* --------------------------------------------------------------- constants */
const BRAND = "MSTAR Panel";

let SESSION_USER = null;
let CATALOG = [];
let CATALOG_LOADED = false;
let catalogPromise = null;
let WALLET = { balance_cents: 0, transactions: [] };
let ordersTimer = null;

/* ----------------------------------------------------------------- helpers */
const $ = (id) => document.getElementById(id);

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/* Money is always integer cents from the API; this only affects display. */
function money(cents) {
  const value = Number(cents) || 0;
  return (value < 0 ? "-" : "") + "$" + (Math.abs(value) / 100).toFixed(2);
}

function unitMoney(cents) {
  const value = (Number(cents) || 0) / 100;
  if (value > 0 && value < 0.01) return "$" + value.toFixed(4);
  if (value > 0 && value < 1) return "$" + value.toFixed(3);
  return "$" + value.toFixed(2);
}

function decimals(n, d) {
  return Number(n || 0).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
}

function whole(n) {
  return Number(n || 0).toLocaleString("en-US");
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

function uuid() {
  if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0;
    return (c === "x" ? r : (r & 0x3) | 0x8).toString(16);
  });
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}

function errorText(err) {
  return (err && err.message) ? err.message : "Something went wrong. Please try again.";
}

function titleCase(value) {
  return String(value || "")
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

/* ----------------------------------------------------------------- session */
async function loadSession() {
  try {
    SESSION_USER = await api.get("/auth/me");
  } catch (err) {
    SESSION_USER = null;
  }
  return SESSION_USER;
}

function requireSession() {
  if (!SESSION_USER) {
    location.replace("auth.html?mode=login");
    return false;
  }
  return true;
}

async function logout() {
  try { await api.post("/auth/logout"); } catch (err) { /* session may already be gone */ }
  SESSION_USER = null;
  location.href = "index.html";
}

/* ----------------------------------------------------------------- catalog */
async function loadCatalog(force) {
  if (CATALOG_LOADED && !force) return CATALOG;
  if (!catalogPromise) {
    catalogPromise = api.get("/services")
      .then((list) => {
        CATALOG = Array.isArray(list) ? list : [];
        CATALOG_LOADED = true;
        return CATALOG;
      })
      .finally(() => { catalogPromise = null; });
  }
  return catalogPromise;
}

function serviceByCode(code) {
  return CATALOG.find((s) => s.code === code) || null;
}

function serviceByPublicId(id) {
  return CATALOG.find((s) => String(s.public_id) === String(id)) || null;
}

function platformMeta(platformId) {
  return DATA.platformById(platformId);
}

const ACTION_LABELS = {
  follow: "Followers",
  like: "Likes",
  view: "Views",
  subscribe: "Subscribers",
  comment: "Comments",
  share: "Shares",
  save: "Saves",
  repost: "Reposts",
  retweet: "Retweets",
  join: "Members"
};

function serviceTypeLabel(service) {
  const action = String(service.action || "").toLowerCase();
  if (ACTION_LABELS[action]) return ACTION_LABELS[action];
  const name = String(service.name || "").trim();
  const platformName = platformMeta(service.platform).name;
  if (name.toLowerCase().startsWith(platformName.toLowerCase() + " ")) {
    return name.slice(platformName.length + 1).trim();
  }
  const cleaned = name.replace(/^(Instagram|TikTok|YouTube|X\s*\/\s*Twitter|Twitter|Facebook)\s+/i, "").trim();
  return cleaned || titleCase(service.target_kind || "Service");
}

function groupKey(service) {
  if (service.category_name) return service.platform + ":cat:" + service.category_name;
  return service.platform + ":" + service.target_kind + ":" + service.action;
}

function buildGroups(services) {
  const groups = new Map();
  services.forEach((service) => {
    const key = groupKey(service);
    if (!groups.has(key)) {
      const meta = platformMeta(service.platform);
      groups.set(key, {
        id: key,
        platform: service.platform,
        label: service.category_name || (meta.name + " " + serviceTypeLabel(service)),
        tag: Number(service.refill_days) > 0 ? "Guaranteed" : "Not Guaranteed",
        services: []
      });
    }
    groups.get(key).services.push(service);
  });
  return Array.from(groups.values());
}

function groupsForPlatform(platformId) {
  return buildGroups(CATALOG.filter((s) => s.platform === platformId));
}

function matchType(service, term) {
  if (!term) return true;
  const t = String(term).toLowerCase();
  if (service.code.toLowerCase() === t) return true;
  const aliases = {
    followers: ["follow", "follower"],
    likes: ["like"],
    views: ["view"],
    subscribers: ["subscribe", "subscriber"],
    comments: ["comment"],
    shares: ["share"],
    saves: ["save"],
    retweets: ["retweet", "repost"],
    members: ["join"],
    "live-views": ["view"],
    plays: ["play"]
  };
  const terms = [t].concat(aliases[t] || []);
  const haystack = (service.code + " " + service.name + " " + (service.action || "") + " " + (service.target_kind || "")).toLowerCase();
  return terms.some((needle) => haystack.includes(needle));
}

/* --------------------------------------------------------------------- UI */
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
  }, 4200);
}

function applyBrand() {
  document.querySelectorAll("[data-brand]").forEach((node) => (node.textContent = BRAND));
  if (document.body.dataset.title) document.title = document.body.dataset.title + " · " + BRAND;
}

function avatarInitial(user) {
  return (user && user.username ? user.username[0] : "U").toUpperCase();
}

/* ================================================================ LANDING */
async function initIndex() {
  await Promise.all([
    loadCatalog().catch(() => []),
    loadSession()
  ]);
  renderLandingServices();
  renderLandingNav();
  renderFaq();
  renderPublicAuthArea();

  const toggle = $("servicesToggle");
  const navMenu = $("servicesMenu");
  if (toggle && navMenu) {
    toggle.addEventListener("click", (e) => {
      e.stopPropagation();
      navMenu.classList.toggle("hidden");
    });
    document.addEventListener("click", () => navMenu.classList.add("hidden"));
  }

  const heroForm = $("heroForm");
  if (heroForm) {
    heroForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const input = $("heroEmail");
      const email = input ? input.value.trim() : "";
      if (email && !isEmail(email)) {
        toast("Enter a valid email address.", "error");
        if (input) input.focus();
        return;
      }
      location.href = "auth.html?mode=signup" + (email ? "&email=" + encodeURIComponent(email) : "");
    });
  }
}

function renderLandingServices() {
  const grid = $("servicesGrid");
  if (!grid) return;
  if (!CATALOG.length) {
    grid.innerHTML = '<div class="col-span-full rounded-2xl border border-slate-200 bg-white px-6 py-10 text-center text-sm text-slate-500">The catalog is temporarily unavailable. Please try again shortly.</div>';
    return;
  }
  const cards = [];
  DATA.platforms.forEach((platform) => {
    const services = CATALOG.filter((s) => s.platform === platform.id);
    if (!services.length) return;
    const shown = services.slice(0, 6);
    const links = shown.map((svc) =>
      '<li><a class="text-[13px] text-slate-500 transition hover:text-blue-600" href="service.html?platform=' +
      encodeURIComponent(platform.id) + "&service=" + encodeURIComponent(svc.code) + '">Buy ' +
      escapeHtml(platform.short || platform.name) + " " + escapeHtml(serviceTypeLabel(svc)) + "</a></li>"
    ).join("");
    const more = services.length > shown.length
      ? '<li><a class="inline-flex items-center gap-1.5 text-[13px] font-semibold text-blue-600 hover:text-blue-700" href="service.html?platform=' +
        encodeURIComponent(platform.id) + "&service=" + encodeURIComponent(shown[0].code) + '">+' + (services.length - shown.length) +
        ' More <i class="fa-solid fa-arrow-right text-[10px]"></i></a></li>'
      : "";
    cards.push(
      '<div class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm transition hover:-translate-y-0.5 hover:shadow-md">' +
      '<div class="flex items-center gap-2.5">' +
      '<span class="grid h-9 w-9 place-items-center rounded-xl text-[15px]" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
      '<h3 class="text-sm font-bold text-[#0F172A]">' + escapeHtml(platform.name) + "</h3></div>" +
      '<ul class="mt-4 space-y-2.5">' + links + more + "</ul></div>"
    );
  });
  grid.innerHTML = cards.join("");
}

function renderLandingNav() {
  const navMenu = $("servicesMenu");
  if (!navMenu) return;
  navMenu.innerHTML = DATA.platforms.map((platform) => {
    const first = CATALOG.find((s) => s.platform === platform.id);
    if (!first) return "";
    return '<a href="service.html?platform=' + encodeURIComponent(platform.id) + "&service=" + encodeURIComponent(first.code) +
      '" class="flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-slate-600 hover:bg-slate-50 hover:text-blue-600">' +
      '<i class="' + platform.icon + ' w-4 text-center" style="color:' + platform.color + '"></i>' +
      escapeHtml(platform.short || platform.name) + "</a>";
  }).join("");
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
    if (body) body.classList.toggle("hidden");
    if (icon) icon.classList.toggle("rotate-45");
  });
}

function renderPublicAuthArea() {
  const area = $("navAuth");
  if (!area) return;
  const user = SESSION_USER;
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

/* ================================================================= SERVICE */
// Link examples for the Link placeholder. The live catalog decides which
// platforms appear; these only show the shape of the URL we expect.
const LINK_PLACEHOLDERS = {
  instagram: "https://www.instagram.com/yourprofile",
  tiktok: "https://www.tiktok.com/@yourprofile",
  youtube: "https://www.youtube.com/@yourchannel",
  twitter: "https://x.com/yourhandle",
  facebook: "https://www.facebook.com/yourpage",
  spotify: "https://open.spotify.com/artist/yourartist",
  reddit: "https://www.reddit.com/r/yoursubreddit/",
  linkedin: "https://www.linkedin.com/in/yourprofile",
  telegram: "https://t.me/yourchannel",
  discord: "https://discord.gg/yourinvite",
  snapchat: "https://www.snapchat.com/add/yourprofile",
  whatsapp: "https://wa.me/yournumber",
  tumblr: "https://yourblog.tumblr.com/",
  quora: "https://www.quora.com/profile/your-name",
  twitch: "https://www.twitch.tv/yourchannel",
  kick: "https://kick.com/yourchannel"
};

function linkPlaceholder(platformId) {
  return LINK_PLACEHOLDERS[platformId] || "https://example.com/your-link";
}

let buyPageAbort = null;
// { signature, key }: a retry of the same service + link + quantity reuses its
// key, so a double click or a lost reply can never place the order twice.
let buySubmitKey = null;
let buySubmitting = false;
let buyQuoteTimer = null;

/* Buy page: choose a platform, category and service, paste a link, type any
   quantity, see the charge and buy. */
async function initServicePage() {
  if (buyPageAbort) buyPageAbort.abort();
  buyPageAbort = new AbortController();
  const signal = buyPageAbort.signal;

  const statusBox = $("buyCatalogStatus");
  const statusMessage = $("buyCatalogMessage");
  const statusRetry = $("buyCatalogRetry");
  if (statusBox) statusBox.classList.add("hidden");
  if (statusRetry) statusRetry.classList.add("hidden");

  await loadSession();
  renderAuthShortcut();

  let catalogError = null;
  try {
    await loadCatalog();
  } catch (err) {
    catalogError = err;
  }

  function showCatalogStatus(message, retry) {
    if (statusMessage) statusMessage.textContent = message;
    if (statusRetry) {
      statusRetry.classList.toggle("hidden", !retry);
      if (retry) {
        statusRetry.addEventListener("click", () => { initServicePage(); }, { signal });
      }
    }
    if (statusBox) statusBox.classList.remove("hidden");
  }

  function disableBuyForm() {
    ["buyPlatform", "buyCategoryButton", "buyServiceButton", "buyLink", "buyQuantity", "buyNow"].forEach((id) => {
      const node = $(id);
      if (node) node.disabled = true;
    });
    const details = $("buyServiceDetails");
    if (details) {
      details.innerHTML = "";
      details.classList.add("hidden");
      details.classList.remove("grid");
    }
    if ($("buyQuantityHint")) $("buyQuantityHint").textContent = "";
    if ($("buyAvgTime")) $("buyAvgTime").textContent = "—";
  }

  if (catalogError) {
    disableBuyForm();
    showCatalogStatus("We could not load the service catalog. " + errorText(catalogError), true);
    return;
  }
  if (!CATALOG.length) {
    disableBuyForm();
    showCatalogStatus("No services available yet", false);
    return;
  }

  const params = new URLSearchParams(location.search);
  const platformSelect = $("buyPlatform");
  const categoryButton = $("buyCategoryButton");
  const categoryLabel = $("buyCategoryLabel");
  const categoryPanel = $("buyCategoryPanel");
  const categorySearch = $("buyCategorySearch");
  const categoryList = $("buyCategoryList");
  const serviceButton = $("buyServiceButton");
  const serviceLabel = $("buyServiceLabel");
  const servicePanel = $("buyServicePanel");
  const serviceSearch = $("buyServiceSearch");
  const serviceList = $("buyServiceList");
  const serviceDetails = $("buyServiceDetails");
  const linkInput = $("buyLink");
  const linkError = $("buyLinkError");
  const avgTimeBox = $("buyAvgTime");
  const quantityInput = $("buyQuantity");
  const quantityHint = $("buyQuantityHint");
  const quantityError = $("buyQuantityError");
  const chargeBox = $("buyCharge");
  const unitBox = $("buyUnit");
  const quoteError = $("buyQuoteError");
  const formError = $("buyError");
  const buyButton = $("buyNow");

  const state = {
    platform: "",
    categoryId: "",
    service: null,
    quote: null,
    quoteError: null,
    quoteSequence: 0,
    quantityTouched: false,
    linkTouched: false
  };

  /* -------------------------------------------------------------- helpers */
  function categoryGroup() {
    return groupsForPlatform(state.platform).find((group) => group.id === state.categoryId) || null;
  }

  function categoryHeadline() {
    const group = categoryGroup();
    if (!group) return "Services";
    const platformName = platformMeta(group.platform).name;
    const label = String(group.label || "");
    return label.toLowerCase().startsWith(platformName.toLowerCase() + " ")
      ? label.slice(platformName.length + 1).trim()
      : label;
  }

  function startTimeText(svc) {
    if (svc.start_time_text) return String(svc.start_time_text);
    if (Number(svc.avg_time_minutes) > 0) return Number(svc.avg_time_minutes) + " min";
    return "—";
  }

  function refillText(svc) {
    return Number(svc.refill_days) > 0 ? svc.refill_days + " days" : "None";
  }

  function completionTimeText(svc) {
    return Number(svc.avg_time_minutes) > 0 ? Number(svc.avg_time_minutes) + " min" : "—";
  }

  function quantityInRange(svc, qty) {
    if (qty === 0) return true;
    return qty >= Number(svc.min_quantity) && qty <= Number(svc.max_quantity);
  }

  function currentQuoteKey() {
    const svc = state.service;
    if (!svc) return "";
    const raw = quantityInput ? String(quantityInput.value).trim() : "";
    if (raw === "") return "";
    const qty = Number(raw);
    if (!Number.isInteger(qty) || !quantityInRange(svc, qty)) return "";
    return svc.code + ":" + qty;
  }

  function currentQuote() {
    const key = currentQuoteKey();
    return (state.quote && key && state.quote.key === key) ? state.quote : null;
  }

  function setService(svc) {
    const previous = state.service ? state.service.code : "";
    const next = svc ? svc.code : "";
    state.service = svc || null;
    if (next !== previous) {
      state.quote = null;
      state.quoteError = null;
    }
  }

  /* --------------------------------------------------------------- render */
  function paintHero() {
    const title = $("svcTitle");
    if (!title) return;
    title.innerHTML = "Buy " + escapeHtml(platformMeta(state.platform).name) + " " + escapeHtml(categoryHeadline()) +
      ' <span class="block bg-gradient-to-r from-blue-600 via-indigo-500 to-violet-500 bg-clip-text text-transparent">with Instant Engagement</span>';
  }

  function paintServiceDetails(svc) {
    if (!serviceDetails) return;
    if (!svc) {
      serviceDetails.innerHTML = "";
      serviceDetails.classList.add("hidden");
      serviceDetails.classList.remove("grid");
      return;
    }
    const facts = [
      ["Price per 1000", unitMoney(svc.price_per_1000_cents)],
      ["Min – Max", whole(svc.min_quantity) + " – " + whole(svc.max_quantity)],
      ["Start time", startTimeText(svc)],
      ["Refill", refillText(svc)]
    ];
    serviceDetails.innerHTML =
      '<div class="col-span-2 min-w-0 sm:col-span-4"><div class="text-[11px] text-slate-500">Service</div>' +
      '<div class="mt-0.5 break-words text-xs font-bold text-ink">' + escapeHtml(svc.name) + "</div></div>" +
      facts.map((fact) =>
        '<div class="min-w-0"><div class="text-[11px] text-slate-500">' + fact[0] + "</div>" +
        '<div class="mt-0.5 text-xs font-bold text-ink">' + escapeHtml(fact[1]) + "</div></div>"
      ).join("");
    serviceDetails.classList.remove("hidden");
    serviceDetails.classList.add("grid");
  }

  function paintQuote() {
    const key = currentQuoteKey();
    const quote = currentQuote();
    if (!key) state.quote = null;
    if (chargeBox) chargeBox.textContent = quote ? money(quote.charge_cents) : "$0.00";
    if (unitBox) {
      const unit = quote
        ? quote.unit_price_per_1000_cents
        : (state.service ? state.service.price_per_1000_cents : null);
      unitBox.textContent = unit === null || unit === undefined ? "" : unitMoney(unit) + " per 1000";
    }
    const problem = (state.quoteError && key && state.quoteError.key === key) ? state.quoteError.message : "";
    if (quoteError) {
      quoteError.textContent = problem;
      quoteError.classList.toggle("hidden", !problem);
    }
    if (buyButton) {
      const link = normalizeUrl(linkInput ? linkInput.value : "");
      buyButton.disabled = buySubmitting || !(state.service && key && quote && link);
    }
  }

  function paint() {
    const group = categoryGroup();
    const svc = state.service;

    paintHero();

    if (categoryLabel) {
      categoryLabel.textContent = group ? group.label + " — " + group.tag : "Select category";
      categoryLabel.className = "min-w-0 flex-1 truncate " + (group ? "text-slate-700" : "text-slate-400");
    }
    if (categoryButton) categoryButton.disabled = !platformSelect.value;

    if (serviceButton) serviceButton.disabled = !group;
    if (serviceLabel) {
      if (svc) {
        serviceLabel.className = "min-w-0 flex-1 text-[11px] leading-relaxed";
        serviceLabel.innerHTML = serviceBadgeHtml(svc) + escapeHtml(svc.name);
      } else {
        serviceLabel.className = "min-w-0 flex-1 text-xs text-slate-400";
        serviceLabel.textContent = group ? "Select service" : "Choose a category first";
      }
    }
    paintServiceDetails(svc);

    const platformName = platformMeta(state.platform).name;
    if (linkInput) {
      linkInput.placeholder = linkPlaceholder(state.platform);
      linkInput.disabled = false;
    }
    const linkRaw = linkInput ? String(linkInput.value).trim() : "";
    const link = normalizeUrl(linkRaw);
    const linkProblem = !linkRaw
      ? "Paste the " + platformName + " link you want to promote."
      : (!link ? "That does not look like a valid link. Use the full https:// address." : "");
    if (linkError) {
      const show = state.linkTouched && !!linkProblem;
      linkError.textContent = show ? linkProblem : "";
      linkError.classList.toggle("hidden", !show);
    }

    if (avgTimeBox) avgTimeBox.textContent = svc ? completionTimeText(svc) : "—";

    const raw = quantityInput ? String(quantityInput.value).trim() : "";
    const qty = Number(raw);
    const quantityOk = !!svc && raw !== "" && Number.isInteger(qty) && quantityInRange(svc, qty);
    if (quantityInput) {
      quantityInput.disabled = !svc;
      quantityInput.placeholder = svc ? "Type any amount" : "Select a service";
    }
    if (quantityHint) {
      quantityHint.textContent = svc ? "Min " + whole(svc.min_quantity) + " – Max " + whole(svc.max_quantity) : "";
    }
    if (quantityError) {
      let message = "";
      if (svc && !quantityOk && (state.quantityTouched || raw !== "")) {
        message = raw === ""
          ? "Enter a quantity between " + whole(svc.min_quantity) + " and " + whole(svc.max_quantity) + "."
          : "Enter a whole number between " + whole(svc.min_quantity) + " and " + whole(svc.max_quantity) + ".";
      }
      quantityError.textContent = message;
      quantityError.classList.toggle("hidden", !message);
    }

    paintQuote();
    scheduleQuote();
  }

  /* ------------------------------------------------------- category picker */
  function renderCategoryList(query) {
    if (!categoryList) return;
    const q = String(query || "").trim().toLowerCase();
    const groups = groupsForPlatform(state.platform).filter((group) => !q || group.label.toLowerCase().includes(q));
    if (!groups.length) {
      categoryList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No categories match</p>';
      return;
    }
    categoryList.innerHTML = groups.map((group) => {
      const platform = platformMeta(group.platform);
      const active = state.categoryId === group.id;
      return (
        '<button type="button" data-buy-category="' + escapeHtml(group.id) + '" class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-xs" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(group.label) + "</span>" +
        '<span class="block text-[10px] text-slate-400">' + escapeHtml(group.tag) + " · " + group.services.length + " services</span></span>" +
        (active ? '<i class="fa-solid fa-check text-[10px] text-blue-600"></i>' : "") +
        "</button>"
      );
    }).join("");
  }

  function openCategoryPanel() {
    if (!categoryPanel) return;
    closePickers();
    categoryPanel.classList.remove("hidden");
    if (categorySearch) {
      categorySearch.value = "";
      renderCategoryList("");
      categorySearch.focus();
    } else {
      renderCategoryList("");
    }
  }

  /* -------------------------------------------------------- service picker */
  function renderServiceList(query) {
    if (!serviceList) return;
    const group = categoryGroup();
    if (!group) {
      serviceList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">Choose a category first</p>';
      return;
    }
    const q = String(query || "").trim().toLowerCase();
    const services = group.services.filter((svc) =>
      !q || svc.name.toLowerCase().includes(q) || String(svc.public_id).includes(q) || svc.code.toLowerCase().includes(q)
    );
    if (!services.length) {
      serviceList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No services match</p>';
      return;
    }
    serviceList.innerHTML = services.map((svc) => {
      const active = state.service && state.service.code === svc.code;
      return (
        '<button type="button" data-buy-service="' + escapeHtml(svc.code) + '" title="' + escapeHtml(serviceFullText(svc)) + '" class="block w-full rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="flex items-start gap-2">' + serviceBadgeHtml(svc) +
        '<span class="min-w-0 flex-1 text-[11px] leading-relaxed">' + serviceLabelHtml(svc) + "</span>" +
        "</span></button>"
      );
    }).join("");
  }

  function openServicePanel() {
    if (!servicePanel) return;
    closePickers();
    servicePanel.classList.remove("hidden");
    if (serviceSearch) {
      serviceSearch.value = "";
      renderServiceList("");
      serviceSearch.focus();
    } else {
      renderServiceList("");
    }
  }

  function closePickers() {
    if (categoryPanel) categoryPanel.classList.add("hidden");
    if (servicePanel) servicePanel.classList.add("hidden");
  }

  /* ------------------------------------------------------------ the quote */
  async function fetchQuote() {
    const svc = state.service;
    const key = currentQuoteKey();
    if (!svc || !key) {
      // Nothing valid to price, so there is no charge to show. No request is
      // started and no in-flight reply can be mistaken for this state.
      state.quote = null;
      state.quoteError = null;
      paintQuote();
      return;
    }
    const sequence = ++state.quoteSequence;
    const qty = Number(quantityInput.value);
    try {
      const data = await api.get("/services/" + encodeURIComponent(svc.code) + "/quote?quantity=" + qty);
      // A late reply from an older service or quantity never paints.
      if (sequence !== state.quoteSequence || currentQuoteKey() !== key) return;
      state.quote = {
        key: key,
        charge_cents: data.charge_cents,
        unit_price_per_1000_cents: data.unit_price_per_1000_cents
      };
      state.quoteError = null;
      paintQuote();
    } catch (err) {
      if (sequence !== state.quoteSequence || currentQuoteKey() !== key) return;
      state.quote = null;
      state.quoteError = { key: key, message: errorText(err) };
      paintQuote();
    }
  }

  function scheduleQuote() {
    clearTimeout(buyQuoteTimer);
    buyQuoteTimer = setTimeout(fetchQuote, 300);
  }

  /* -------------------------------------------------------------- messages */
  function hideFormError() {
    if (!formError) return;
    formError.textContent = "";
    formError.classList.add("hidden");
  }

  function showFormError(message) {
    if (!formError) {
      toast(message, "error");
      return;
    }
    formError.textContent = message;
    formError.classList.remove("hidden");
  }

  function showBalanceError() {
    if (!formError) {
      toast("Not enough balance.", "error");
      return;
    }
    formError.innerHTML = 'Not enough balance. <a href="dashboard.html#add-funds" class="font-bold underline">Add funds</a>';
    formError.classList.remove("hidden");
  }

  /* --------------------------------------------------------------- buying */
  async function placeOrder() {
    if (buySubmitting) return;
    hideFormError();
    state.linkTouched = true;
    state.quantityTouched = true;
    paint();

    const svc = state.service;
    if (!svc) {
      showFormError("Choose a category and service first.");
      return;
    }
    const typedLink = linkInput ? String(linkInput.value).trim() : "";
    const link = normalizeUrl(typedLink);
    if (!link) {
      showFormError("Paste a valid " + platformMeta(state.platform).name + " link, e.g. " + linkPlaceholder(state.platform) + ".");
      return;
    }
    const raw = quantityInput ? String(quantityInput.value).trim() : "";
    const qty = Number(raw);
    if (raw === "" || !Number.isInteger(qty) || !quantityInRange(svc, qty)) {
      showFormError("Quantity must be a whole number between " + whole(svc.min_quantity) + " and " + whole(svc.max_quantity) + ".");
      return;
    }
    if (!currentQuote()) {
      showFormError("Wait for the charge to load, then try again.");
      return;
    }

    if (!SESSION_USER) {
      const query = new URLSearchParams({
        mode: "signup",
        checkout: "1",
        service: svc.code,
        qty: String(qty),
        target: link
      });
      location.href = "auth.html?" + query.toString();
      return;
    }

    const body = { service_code: svc.code, target: link, quantity: qty };
    const signature = JSON.stringify(body);
    if (!buySubmitKey || buySubmitKey.signature !== signature) {
      buySubmitKey = { signature: signature, key: uuid() };
    }
    buySubmitting = true;
    paintQuote();
    try {
      await api.post("/orders", body, { headers: { "Idempotency-Key": buySubmitKey.key } });
      buySubmitKey = null;
      location.href = "dashboard.html?placed=1#orders";
    } catch (err) {
      if (err.status === 402) showBalanceError();
      else showFormError(errorText(err));
    } finally {
      buySubmitting = false;
      paintQuote();
    }
  }

  /* --------------------------------------------------------------- events */
  if (categoryButton) {
    categoryButton.addEventListener("click", () => {
      if (categoryPanel && categoryPanel.classList.contains("hidden")) openCategoryPanel();
      else closePickers();
    }, { signal });
  }
  if (categorySearch) {
    categorySearch.addEventListener("input", () => renderCategoryList(categorySearch.value), { signal });
    categorySearch.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
      if (event.key === "Escape") closePickers();
    }, { signal });
  }
  if (categoryList) {
    categoryList.addEventListener("click", (event) => {
      const pick = event.target.closest("[data-buy-category]");
      if (!pick) return;
      state.categoryId = pick.dataset.buyCategory;
      setService(null);
      closePickers();
      hideFormError();
      paint();
    }, { signal });
  }

  if (serviceButton) {
    serviceButton.addEventListener("click", () => {
      if (!state.categoryId) {
        openCategoryPanel();
        return;
      }
      if (servicePanel && servicePanel.classList.contains("hidden")) openServicePanel();
      else closePickers();
    }, { signal });
  }
  if (serviceSearch) {
    serviceSearch.addEventListener("input", () => renderServiceList(serviceSearch.value), { signal });
    serviceSearch.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
      if (event.key === "Escape") closePickers();
    }, { signal });
  }
  if (serviceList) {
    serviceList.addEventListener("click", (event) => {
      const pick = event.target.closest("[data-buy-service]");
      if (!pick) return;
      const svc = serviceByCode(pick.dataset.buyService);
      if (!svc) return;
      setService(svc);
      closePickers();
      hideFormError();
      paint();
    }, { signal });
  }

  platformSelect.addEventListener("change", () => {
    state.platform = platformSelect.value;
    state.categoryId = "";
    setService(null);
    hideFormError();
    paint();
  }, { signal });

  if (linkInput) {
    linkInput.addEventListener("input", () => {
      state.linkTouched = true;
      paint();
    }, { signal });
    linkInput.addEventListener("blur", () => {
      state.linkTouched = true;
      paint();
    }, { signal });
  }

  if (quantityInput) {
    quantityInput.addEventListener("input", () => {
      state.quantityTouched = true;
      paint();
    }, { signal });
  }

  if (buyButton) {
    buyButton.addEventListener("click", () => { placeOrder(); }, { signal });
  }

  document.addEventListener("click", (event) => {
    if (!event.target.closest("[data-picker]")) closePickers();
  }, { signal });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closePickers();
  }, { signal });

  /* ------------------------------------------------------- initial state */
  const platformIds = Array.from(new Set(CATALOG.map((svc) => svc.platform)));
  platformSelect.innerHTML = platformIds.map((id) =>
    '<option value="' + escapeHtml(id) + '">' + escapeHtml(platformMeta(id).name) + "</option>"
  ).join("");

  const requestedService = params.get("service") || params.get("code") || "";
  const exactService = requestedService ? serviceByCode(requestedService) : null;
  const requestedPlatform = params.get("platform") || "";
  let platformId = platformIds.includes(requestedPlatform) ? requestedPlatform : "";
  if (!platformId && exactService && platformIds.includes(exactService.platform)) {
    platformId = exactService.platform;
  }
  if (!platformId && requestedService) {
    const match = CATALOG.find((svc) => matchType(svc, requestedService));
    if (match && platformIds.includes(match.platform)) platformId = match.platform;
  }
  if (!platformId) platformId = platformIds[0] || "";

  platformSelect.value = platformId;
  platformSelect.disabled = false;
  state.platform = platformId;

  if (exactService && exactService.platform === platformId) {
    const group = groupsForPlatform(platformId).find((item) =>
      item.services.some((svc) => svc.code === exactService.code)
    );
    if (group) {
      state.categoryId = group.id;
      state.service = exactService;
    }
  } else if (requestedService) {
    // A type word such as ?service=followers picks the platform and the
    // matching category; the customer still picks the exact service.
    const term = requestedService.toLowerCase();
    const group = groupsForPlatform(platformId).find((item) =>
      item.label.toLowerCase().includes(term) || item.services.some((svc) => matchType(svc, requestedService))
    );
    if (group) state.categoryId = group.id;
  }

  const requestedQty = params.get("qty");
  if (requestedQty !== null && requestedQty !== "" && quantityInput) {
    const qty = Number(requestedQty);
    if (Number.isInteger(qty)) {
      quantityInput.value = String(qty);
      state.quantityTouched = true;
    }
  }

  const requestedTarget = params.get("target");
  if (requestedTarget && linkInput) {
    linkInput.value = requestedTarget;
    state.linkTouched = true;
  }

  const orderError = params.get("order_error");
  if (orderError) {
    if (/insufficient balance/i.test(orderError)) showBalanceError();
    else showFormError(orderError);
  }

  paint();
}

function renderAuthShortcut() {
  const host = $("authShortcut");
  if (!host) return;
  host.innerHTML = SESSION_USER
    ? '<a href="dashboard.html#orders" class="text-sm font-semibold text-blue-600 hover:text-blue-700">Dashboard</a>'
    : '<a href="auth.html?mode=login" class="text-sm font-semibold text-slate-600 hover:text-blue-600">Log in</a>' +
      '<a href="auth.html?mode=signup" class="ml-2 rounded-full bg-blue-600 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-700">Sign Up</a>';
}

/* ==================================================================== AUTH */
async function initAuthPage() {
  const params = new URLSearchParams(location.search);
  let mode = params.get("mode") === "signup" ? "signup" : "login";
  const referralCode = (params.get("ref") || "").trim();
  const checkout = params.get("checkout") === "1" ? {
    service: params.get("service") || "",
    qty: Number(params.get("qty")) || 0,
    target: params.get("target") || ""
  } : null;

  const forms = { login: $("loginForm"), signup: $("signupForm") };
  if (!forms.login || !forms.signup) return;
  const title = $("authTitle");
  const sub = $("authSub");
  const tabs = document.querySelectorAll("#authTabs [data-mode]");

  await loadSession();
  if (SESSION_USER) {
    await afterAuth(SESSION_USER, checkout);
    return;
  }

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
      : "Create your account to place an order and track every delivery.";
    const nextParams = new URLSearchParams(location.search);
    nextParams.set("mode", mode);
    try {
      history.replaceState(null, "", "?" + nextParams.toString());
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
  if (emailParam && $("liIdentity")) $("liIdentity").value = emailParam;
  if (referralCode) {
    const hint = $("referralHint");
    if (hint) {
      hint.textContent = "Referral code " + referralCode + " will be applied to this signup.";
      hint.classList.remove("hidden");
    }
  }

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

  function applySignupError(err) {
    const message = errorText(err);
    if (err.status === 409) {
      if (/username/i.test(message)) setError("username", message);
      else if (/email/i.test(message)) setError("email", message);
      else showBanner(message);
    } else if (err.status === 422) {
      showBanner(message);
    } else {
      showBanner(message);
    }
  }

  async function afterAuth(user, pendingCheckout) {
    if (pendingCheckout && pendingCheckout.service) {
      try {
        await api.post("/orders", {
          service_code: pendingCheckout.service,
          target: pendingCheckout.target,
          quantity: pendingCheckout.qty
        }, { headers: { "Idempotency-Key": uuid() } });
        location.href = "dashboard.html?placed=1#orders";
        return;
      } catch (err) {
        const query = new URLSearchParams({
          service: pendingCheckout.service,
          qty: String(pendingCheckout.qty),
          target: pendingCheckout.target,
          order_error: errorText(err)
        });
        location.href = "service.html?" + query.toString();
        return;
      }
    }
    location.href = "dashboard.html#orders";
  }

  forms.signup.addEventListener("submit", async (e) => {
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
    }
    if (!isEmail(email)) {
      setError("email", "Enter a valid email address.");
      ok = false;
    }
    if (password.length < 8) {
      setError("password", "At least 8 characters.");
      ok = false;
    }
    if (!terms) {
      setError("terms", "Please accept the Terms of Service.");
      ok = false;
    }
    if (!ok) return;

    const submit = forms.signup.querySelector('button[type="submit"]');
    if (submit) submit.disabled = true;
    try {
      const body = { username, email, password, accept_terms: true };
      if (referralCode) body.referral_code = referralCode;
      await api.post("/auth/signup", body);
      const user = await loadSession();
      await afterAuth(user, checkout);
    } catch (err) {
      if (err.status === 429) showBanner(errorText(err));
      else applySignupError(err);
    } finally {
      if (submit) submit.disabled = false;
    }
  });

  forms.login.addEventListener("submit", async (e) => {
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

    const submit = forms.login.querySelector('button[type="submit"]');
    if (submit) submit.disabled = true;
    try {
      await api.post("/auth/login", { identity, password });
      const user = await loadSession();
      await afterAuth(user, checkout);
    } catch (err) {
      if (err.status === 429) showBanner(errorText(err));
      else if (err.status === 401) showBanner("Incorrect email/username or password. Please try again.");
      else showBanner(errorText(err));
    } finally {
      if (submit) submit.disabled = false;
    }
  });

  const googleBtn = $("googleBtn");
  if (googleBtn) {
    googleBtn.addEventListener("click", () => toast("Google sign-in is not available on this panel.", "info"));
  }

  setMode(mode);
}

/* =============================================================== DASHBOARD */
const VIEW_TITLES = {
  orders: "Orders",
  services: "Browse Services",
  "new-order": "New Order",
  "add-funds": "Add Funds",
  wallet: "Wallet",
  affiliate: "Affiliate Program",
  invoice: "Invoice",
  support: "Support",
  updates: "Updates",
  api: "API",
  settings: "Notifications"
};

async function initDashboard() {
  await loadSession();
  if (!requireSession()) return;
  await loadCatalog().catch(() => []);
  await loadWalletData().catch(() => {});
  paintUser(SESSION_USER);
  bindChrome();
  await renderView();
  await refreshSupportBadge();

  const params = new URLSearchParams(location.search);
  if (params.get("placed") === "1") toast("Order placed — delivery starts shortly.", "success");

  startOrdersRefresh();
}

function paintUser(user) {
  if (!user) return;
  if ($("userName")) $("userName").textContent = user.username;
  if ($("avatarInitial")) $("avatarInitial").textContent = avatarInitial(user);
  if ($("userEmail")) $("userEmail").textContent = user.email;
  paintAdminLink(user);
  paintBalance();
}

/* The operator entrance is only visible to administrators. */
function paintAdminLink(user) {
  const link = $("adminPanelLink");
  if (!link) return;
  const isAdmin = !!user && user.role === "admin";
  link.classList.toggle("hidden", !isAdmin);
  link.classList.toggle("flex", isAdmin);
}

function paintBalance() {
  if ($("balanceDisplay")) $("balanceDisplay").textContent = money(WALLET.balance_cents);
}

async function loadWalletData() {
  WALLET = await api.get("/me/wallet");
  paintBalance();
  return WALLET;
}

let chromeBound = false;

function bindChrome() {
  if (chromeBound) return;
  chromeBound = true;
  window.addEventListener("hashchange", renderView);

  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-fund-picker]") && $("fundMethodPanel")) {
      $("fundMethodPanel").classList.add("hidden");
    }
    const target = e.target.closest("[data-action]");
    if (!target) {
      const menu = $("userDropdown");
      if (menu && !e.target.closest("#userMenuButton")) menu.classList.add("hidden");
      return;
    }
    const action = target.dataset.action;

    if (action === "sidebar-open") {
      const sidebar = document.getElementById("sidebar");
      if (sidebar) sidebar.classList.remove("-translate-x-full");
      if ($("sidebarOverlay")) $("sidebarOverlay").classList.remove("hidden");
    }
    if (action === "sidebar-close") {
      const sidebar = document.getElementById("sidebar");
      if (sidebar) sidebar.classList.add("-translate-x-full");
      if ($("sidebarOverlay")) $("sidebarOverlay").classList.add("hidden");
    }
    if (action === "user-menu") {
      e.stopPropagation();
      if ($("userDropdown")) $("userDropdown").classList.toggle("hidden");
    }
    if (action === "logout") logout();
    if (action === "deposit") location.hash = "#add-funds";
    if (action === "wallet-view") {
      if ($("userDropdown")) $("userDropdown").classList.add("hidden");
      location.hash = "#wallet";
    }
    if (action === "demo") {
      toast(target.dataset.message || "This action is not available yet.", "info");
    }
  });

  document.addEventListener("click", (e) => {
    const pageButton = e.target.closest("[data-order-page]");
    if (pageButton) {
      stateOrderPage = Number(pageButton.dataset.orderPage) || 1;
      loadOrders();
      return;
    }
    const tab = e.target.closest("[data-order-tab]");
    if (tab) {
      stateOrderFilter = tab.dataset.orderTab;
      stateOrderPage = 1;
      loadOrders();
      return;
    }
    const cancel = e.target.closest("[data-cancel]");
    if (cancel) {
      cancelMyOrder(cancel.dataset.cancel);
      return;
    }
    const refill = e.target.closest("[data-refill]");
    if (refill) {
      refillMyOrder(refill.dataset.refill);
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
      stateSvc.category = "all";
      stateSvc.expanded.clear();
      paintPlatformRow();
      loadServices();
      return;
    }
    const buy = e.target.closest("[data-buy]");
    if (buy) {
      window.__prefillServiceCode = buy.dataset.buy;
      location.hash = "#new-order";
      return;
    }
    const expandAll = e.target.closest('[data-action="expand-all"]');
    if (expandAll) {
      const cats = filteredServiceGroups();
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
        stateSvc.category = "all";
        loadServices();
      }
    }
  });

  document.addEventListener("input", (e) => {
    if (e.target.id === "ordersSearch") {
      clearTimeout(ordersSearchTimer);
      ordersSearchTimer = setTimeout(() => {
        stateOrderSearch = e.target.value;
        stateOrderPage = 1;
        loadOrders();
      }, 300);
    }
    if (e.target.id === "svcSearch") {
      clearTimeout(servicesSearchTimer);
      servicesSearchTimer = setTimeout(() => {
        stateSvc.search = e.target.value;
        stateSvc.category = "all";
        loadServices();
      }, 300);
    }
  });

  document.addEventListener("change", (e) => {
    if (e.target.id === "svcGuarantee") {
      stateSvc.guarantee = e.target.value;
      paintServiceList();
    }
    if (e.target.id === "svcCategory") {
      stateSvc.category = e.target.value;
      paintServiceList();
    }
  });
}

function currentRoute() {
  const hash = location.hash.replace("#", "");
  return hash || "orders";
}

async function renderView() {
  const route = currentRoute();
  const host = $("view");
  if (!host) return;
  const activeRoute = route === "add-funds/history" ? "add-funds" : route;

  document.querySelectorAll("[data-view]").forEach((link) => {
    const active = link.dataset.view === activeRoute;
    link.classList.toggle("bg-blue-50", active);
    link.classList.toggle("text-blue-600", active);
    link.classList.toggle("font-semibold", active);
    link.classList.toggle("text-slate-600", !active);
    const bar = link.querySelector("[data-bar]");
    if (bar) bar.classList.toggle("opacity-0", !active);
  });

  if (route !== "api") stateApiSection.createdKey = "";
  if (route !== "settings") {
    stateSettings.createdSecret = "";
    stateSettings.createdUrl = "";
  }
  if (route !== "support") stateSupport.openId = "";

  if (route === "orders") {
    host.innerHTML = ordersView();
    await loadOrders();
  } else if (route === "services") {
    host.innerHTML = servicesView();
    await loadServices();
  } else if (route === "new-order") {
    host.innerHTML = newOrderView();
    await setupNewOrder();
  } else if (route === "add-funds" || route === "add-funds/history") {
    if (route === "add-funds/history") stateFunds.tab = "history";
    else stateFunds.tab = "add";
    stateFunds.step = "amount";
    stateFunds.historyError = null;
    host.innerHTML = addFundsView();
    await setupAddFunds();
  } else if (route === "wallet") {
    host.innerHTML = walletView();
    await loadWalletView();
  } else if (route === "support") {
    host.innerHTML = supportView();
    await setupSupport();
  } else if (route === "affiliate") {
    host.innerHTML = affiliateView();
    await setupAffiliate();
  } else if (route === "api") {
    host.innerHTML = apiSectionView();
    await setupApiSection();
  } else if (route === "settings") {
    host.innerHTML = settingsView();
    await setupSettings();
  } else if (route === "invoice") {
    host.innerHTML = invoiceView();
    await setupInvoice();
  } else if (route === "updates") {
    host.innerHTML = updatesView();
  } else {
    host.innerHTML = ordersView();
    await loadOrders();
  }
  window.scrollTo(0, 0);
  if ($("pageCrumb")) $("pageCrumb").textContent = VIEW_TITLES[activeRoute] || "Orders";
}

/* ------------------------------------------------------------------ orders */
const ORDER_TABS = [
  { key: "all", label: "All" },
  { key: "pending", label: "Pending" },
  { key: "in_progress", label: "In Progress" },
  { key: "completed", label: "Completed" },
  { key: "partial", label: "Partial" },
  { key: "processing", label: "Processing" },
  { key: "cancelled", label: "Canceled" },
  { key: "refunds", label: "Refunds" }
];

const STATUS_LABELS = {
  pending: "Pending",
  in_progress: "In Progress",
  awaiting: "Processing",
  completed: "Completed",
  partial: "Partial",
  cancelled: "Canceled",
  canceled: "Canceled",
  refunded: "Refunded",
  failed: "Failed",
  dead_letter: "Failed"
};

const STATUS_STYLE = {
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

let stateOrderFilter = "all";
let stateOrderSearch = "";
let stateOrderPage = 1;
let ordersSearchTimer = null;

function statusPill(status) {
  const key = String(status || "").toLowerCase();
  const style = STATUS_STYLE[key] || STATUS_STYLE.pending;
  return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ' + style + '">' +
    '<span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' + escapeHtml(STATUS_LABELS[key] || titleCase(status)) + "</span>";
}

function depositStatusPill(status) {
  const key = String(status || "pending").toLowerCase();
  const labels = { pending: "Pending", approved: "Approved", rejected: "Rejected" };
  const styles = {
    pending: "bg-slate-100 text-slate-600 ring-slate-200",
    approved: "bg-emerald-50 text-emerald-700 ring-emerald-200",
    rejected: "bg-rose-50 text-rose-700 ring-rose-200"
  };
  return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ' +
    (styles[key] || styles.pending) + '"><span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' +
    escapeHtml(labels[key] || titleCase(status)) + "</span>";
}

function ordersView() {
  return (
    '<div class="space-y-5">' +
    '<header class="flex flex-wrap items-end gap-3">' +
    '<div><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">Orders</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Track every delivery, cancel pending orders and request refills.</p></div>' +
    "</header>" +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4">' +
    '<div class="relative"><i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="ordersSearch" type="search" value="' + escapeHtml(stateOrderSearch) + '" placeholder="Search orders by ID, service or link…" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none transition focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></div>' +
    '<div id="ordersTabs" class="mt-4 flex gap-2 overflow-x-auto pb-1"></div></div>' +
    '<div id="ordersTableHost" class="hidden overflow-hidden rounded-2xl border border-slate-200/80 bg-white md:block"></div>' +
    '<div id="ordersCardsHost" class="space-y-3 md:hidden"></div>' +
    '<div id="ordersPagination" class="flex items-center justify-between gap-3 text-xs text-slate-500"></div>' +
    "</div>"
  );
}

function orderTabCount(counts, key) {
  return Number(counts && counts[key] != null ? counts[key] : 0);
}

function orderTabs(counts) {
  return ORDER_TABS.map((tab) => {
    const active = stateOrderFilter === tab.key;
    const count = orderTabCount(counts, tab.key);
    return (
      '<button type="button" data-order-tab="' + tab.key + '" class="inline-flex shrink-0 items-center gap-2 rounded-full px-4 py-2 text-xs font-semibold transition ' +
      (active ? "bg-blue-600 text-white shadow-sm" : "bg-slate-100 text-slate-600 hover:bg-slate-200") + '">' +
      escapeHtml(tab.label) +
      '<span class="rounded-full px-1.5 py-0.5 text-[10px] font-bold ' + (active ? "bg-white/20 text-white" : "bg-white text-slate-500") + '">' + count + "</span></button>"
    );
  }).join("");
}

function orderServiceName(code) {
  const svc = serviceByCode(code);
  return svc ? svc.name : code;
}

function orderAction(order) {
  if (order.status === "pending") {
    return '<button type="button" data-cancel="' + escapeHtml(order.id) + '" class="rounded-lg border border-rose-200 px-2.5 py-1.5 text-[11px] font-semibold text-rose-600 hover:bg-rose-50">Cancel</button>';
  }
  if (order.status === "completed" || order.status === "partial") {
    return '<button type="button" data-refill="' + escapeHtml(order.id) + '" class="rounded-lg border border-slate-200 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600 hover:bg-slate-50">Refill</button>';
  }
  return '<span class="text-xs text-slate-300">—</span>';
}

async function loadOrders() {
  const host = $("ordersTableHost");
  if (!host) return;
  const params = new URLSearchParams({
    status: stateOrderFilter,
    limit: "25",
    offset: String((stateOrderPage - 1) * 25)
  });
  if (stateOrderSearch) params.set("search", stateOrderSearch);

  let data;
  try {
    data = await api.get("/me/orders?" + params.toString());
  } catch (err) {
    host.classList.remove("hidden");
    host.innerHTML = '<div class="px-6 py-12 text-center text-sm text-rose-600">' + escapeHtml(errorText(err)) + "</div>";
    return;
  }

  const tabsHost = $("ordersTabs");
  if (tabsHost) tabsHost.innerHTML = orderTabs(data.counts || {});
  const orders = Array.isArray(data.orders) ? data.orders : [];

  if (!orders.length) {
    const empty =
      '<div class="flex flex-col items-center gap-2 px-6 py-16 text-center">' +
      '<span class="grid h-12 w-12 place-items-center rounded-2xl bg-slate-100 text-slate-400"><i class="fa-regular fa-folder-open"></i></span>' +
      '<p class="text-sm font-semibold text-slate-700">No orders here yet</p>' +
      '<p class="text-xs text-slate-400">Try another tab or place your first order.</p>' +
      '<a href="#new-order" class="mt-2 rounded-xl bg-blue-600 px-4 py-2 text-xs font-semibold text-white">New Order</a></div>';
    host.classList.remove("hidden");
    host.innerHTML = '<div class="divide-y divide-slate-100">' + empty + "</div>";
    if ($("ordersCardsHost")) $("ordersCardsHost").innerHTML = empty;
    renderOrderPagination(data.counts || {});
    return;
  }

  const head =
    '<table class="w-full min-w-[860px] text-left">' +
    '<thead class="bg-slate-50/70 text-[11px] uppercase tracking-wide text-slate-400"><tr>' +
    '<th class="px-4 py-3 font-semibold">ID</th><th class="px-4 py-3 font-semibold">Service</th>' +
    '<th class="px-4 py-3 font-semibold">Link</th><th class="px-4 py-3 font-semibold">Charge</th>' +
    '<th class="px-4 py-3 font-semibold">Status</th><th class="px-4 py-3 text-right font-semibold">Action</th>' +
    "</tr></thead><tbody class=\"divide-y divide-slate-100\">";

  const rows = orders.map((order) => {
    const shortId = String(order.id).slice(0, 10);
    const refunded = Number(order.refunded_cents) > 0
      ? '<div class="text-[10px] text-emerald-600">' + money(order.refunded_cents) + " refunded</div>"
      : "";
    return (
      '<tr class="hover:bg-slate-50/60">' +
      '<td class="whitespace-nowrap px-4 py-3 text-xs font-bold text-slate-500"><span title="' + escapeHtml(order.id) + '">#' + escapeHtml(shortId) + "</span></td>" +
      '<td class="px-4 py-3"><div class="text-sm font-semibold text-[#0F172A]">' + escapeHtml(orderServiceName(order.service_code)) + "</div>" +
      '<div class="text-xs text-slate-400">' + whole(order.quantity) + " units · " + escapeHtml(order.service_code) + "</div></td>" +
      '<td class="px-4 py-3"><a href="' + escapeHtml(order.target) + '" target="_blank" rel="noopener noreferrer" class="block max-w-[220px] break-all text-xs text-blue-600 hover:underline">' + escapeHtml(order.target) + "</a></td>" +
      '<td class="whitespace-nowrap px-4 py-3 text-sm font-bold text-amber-500">' + money(order.charge_cents) + refunded + "</td>" +
      "<td class=\"px-4 py-3\">" + statusPill(order.status) + "</td>" +
      '<td class="px-4 py-3 text-right">' + orderAction(order) + "</td></tr>"
    );
  }).join("");

  host.classList.remove("hidden");
  host.innerHTML = head + rows + "</tbody></table>";

  if ($("ordersCardsHost")) {
    $("ordersCardsHost").innerHTML = orders.map((order) =>
      '<article class="rounded-2xl border border-slate-200/80 bg-white p-4">' +
      '<div class="flex items-center justify-between"><span class="text-xs font-bold text-slate-400" title="' + escapeHtml(order.id) + '">#' + escapeHtml(String(order.id).slice(0, 10)) + "</span>" + statusPill(order.status) + "</div>" +
      '<h3 class="mt-2 text-sm font-semibold text-[#0F172A]">' + escapeHtml(orderServiceName(order.service_code)) + "</h3>" +
      '<p class="text-xs text-slate-400">' + whole(order.quantity) + " units</p>" +
      '<a href="' + escapeHtml(order.target) + '" target="_blank" rel="noopener noreferrer" class="mt-2 block break-all text-xs text-blue-600">' + escapeHtml(order.target) + "</a>" +
      '<div class="mt-3 flex items-center justify-between border-t border-slate-100 pt-3"><span class="text-sm font-bold text-amber-500">' + money(order.charge_cents) + "</span>" +
      orderAction(order) + "</div></article>"
    ).join("");
  }
  renderOrderPagination(data.counts || {});
}

function renderOrderPagination(counts) {
  const host = $("ordersPagination");
  if (!host) return;
  const total = orderTabCount(counts, stateOrderFilter);
  const pages = Math.max(1, Math.ceil(total / 25));
  const page = Math.min(Math.max(1, stateOrderPage), pages);
  stateOrderPage = page;
  host.innerHTML =
    '<span>Page ' + page + " of " + pages + " · " + total + " order" + (total === 1 ? "" : "s") + "</span>" +
    '<span class="flex gap-2">' +
    '<button type="button" data-order-page="' + (page - 1) + '" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40" ' + (page <= 1 ? "disabled" : "") + '>Previous</button>' +
    '<button type="button" data-order-page="' + (page + 1) + '" class="rounded-lg border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40" ' + (page >= pages ? "disabled" : "") + '>Next</button>' +
    "</span>";
}

async function cancelMyOrder(id) {
  try {
    await api.post("/me/orders/" + encodeURIComponent(id) + "/cancel");
    toast("Order canceled.", "success");
    await loadWalletData();
    await loadOrders();
  } catch (err) {
    toast(errorText(err), "error");
  }
}

async function refillMyOrder(id) {
  try {
    await api.post("/me/orders/" + encodeURIComponent(id) + "/refill");
    toast("Refill requested.", "success");
  } catch (err) {
    toast(errorText(err), "error");
  }
}

function startOrdersRefresh() {
  if (ordersTimer) clearInterval(ordersTimer);
  ordersTimer = setInterval(() => {
    if (currentRoute() === "orders" && $("ordersTableHost")) loadOrders();
    refreshSupportBadge();
  }, 30000);
}

/* ---------------------------------------------------------------- services */
const stateSvc = { platform: "all", search: "", category: "all", guarantee: "all", expanded: new Set(), services: [] };
let servicesSearchTimer = null;

function servicesView() {
  return (
    '<div class="space-y-5">' +
    '<header><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">Browse Services</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Live catalog with current prices per 1,000.</p></header>' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4"><div class="flex flex-col gap-3 md:flex-row">' +
    '<div class="relative flex-1"><i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="svcSearch" type="search" value="' + escapeHtml(stateSvc.search) + '" placeholder="Search services, e.g. Instagram followers" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></div>' +
    '<select id="svcCategory" class="rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-600 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></select>' +
    '<select id="svcGuarantee" class="rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-600 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50">' +
    '<option value="all">Services Filter: All</option><option value="guaranteed">Guaranteed only</option><option value="not">Not guaranteed</option></select>' +
    '<button type="button" data-action="svc-search" class="rounded-xl bg-blue-600 px-6 py-2.5 text-sm font-semibold text-white hover:bg-blue-700"><i class="fa-solid fa-magnifying-glass mr-1.5 text-xs"></i>Search</button>' +
    "</div></div>" +
    '<div id="platformRow" class="flex flex-wrap items-center gap-2"></div>' +
    '<div id="servicesList" class="space-y-3"></div>' +
    "</div>"
  );
}

async function loadServices() {
  const host = $("servicesList");
  if (!host) return;
  host.innerHTML = '<div class="rounded-2xl border border-slate-200/80 bg-white px-6 py-12 text-center text-sm text-slate-500">Loading services…</div>';
  const params = new URLSearchParams();
  if (stateSvc.platform !== "all") params.set("platform", stateSvc.platform);
  if (stateSvc.search) params.set("search", stateSvc.search);
  try {
    stateSvc.services = await api.get("/services" + (params.toString() ? "?" + params.toString() : ""));
  } catch (err) {
    host.innerHTML = '<div class="rounded-2xl border border-rose-200 bg-rose-50 px-6 py-12 text-center text-sm text-rose-600">' + escapeHtml(errorText(err)) + "</div>";
    return;
  }
  paintPlatformRow();
  renderCategoryOptions();
  paintServiceList();
}

function paintPlatformRow() {
  const host = $("platformRow");
  if (!host) return;
  const available = new Set((CATALOG.length ? CATALOG : stateSvc.services).map((s) => s.platform));
  const platforms = DATA.platforms.filter((p) => available.size === 0 || available.has(p.id));
  const entries = [{ id: "all", name: "All", icon: "fa-solid fa-border-all", color: "#0F172A" }].concat(platforms);
  host.innerHTML = entries.map((p) => {
    const active = stateSvc.platform === p.id;
    return '<button type="button" data-platform="' + p.id + '" title="' + escapeHtml(p.name) + '" class="grid h-11 w-11 place-items-center rounded-full border bg-white text-base transition ' +
      (active ? "border-transparent ring-2 ring-blue-500 ring-offset-2" : "border-slate-200 hover:border-slate-300") + '">' +
      '<i class="' + p.icon + '" style="color:' + (p.id === "all" ? "#0F172A" : p.color) + '"></i></button>';
  }).join("") +
    '<button type="button" data-action="expand-all" class="ml-auto rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-600 hover:bg-slate-50"><i class="fa-solid fa-angles-down mr-1.5"></i>Expand all</button>';
}

function renderCategoryOptions() {
  const select = $("svcCategory");
  if (!select) return;
  const groups = buildGroups(stateSvc.services);
  select.innerHTML = '<option value="all">All categories</option>' + groups.map((group) =>
    '<option value="' + escapeHtml(group.id) + '">' + escapeHtml(group.label) + "</option>"
  ).join("");
  select.value = groups.some((g) => g.id === stateSvc.category) ? stateSvc.category : "all";
  stateSvc.category = select.value;
}

function filteredServiceGroups() {
  return buildGroups(stateSvc.services.filter((service) => {
    if (stateSvc.category !== "all" && groupKey(service) !== stateSvc.category) return false;
    if (stateSvc.guarantee === "guaranteed" && !(Number(service.refill_days) > 0)) return false;
    if (stateSvc.guarantee === "not" && Number(service.refill_days) > 0) return false;
    return true;
  }));
}

function paintServiceList() {
  const host = $("servicesList");
  if (!host) return;
  const groups = filteredServiceGroups();
  if (!groups.length) {
    host.innerHTML = '<div class="rounded-2xl border border-slate-200/80 bg-white px-6 py-14 text-center">' +
      '<p class="text-sm font-semibold text-slate-700">No services match that filter</p>' +
      '<p class="mt-1 text-xs text-slate-400">Try another platform or clear the search.</p></div>';
    return;
  }
  host.innerHTML = groups.map((group) => {
    const platform = platformMeta(group.platform);
    const open = stateSvc.expanded.has(group.id) || !!stateSvc.search.trim();
    const rows = group.services.map((service) =>
      '<tr class="border-t border-slate-100 text-sm">' +
      '<td class="px-4 py-3 text-xs font-semibold text-slate-500">' + escapeHtml(service.public_id) + "</td>" +
      '<td class="px-4 py-3 font-medium text-[#0F172A]">' + escapeHtml(service.name) + "</td>" +
      '<td class="px-4 py-3 font-semibold text-amber-500">' + unitMoney(service.price_per_1000_cents) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + whole(service.min_quantity) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + whole(service.max_quantity) + "</td>" +
      '<td class="px-4 py-3 text-slate-500">' + (Number(service.avg_time_minutes) > 0 ? Number(service.avg_time_minutes) + " min" : "—") + "</td>" +
      '<td class="px-4 py-3 text-right"><button type="button" data-buy="' + escapeHtml(service.code) + '" class="rounded-lg bg-blue-600 px-3.5 py-1.5 text-xs font-semibold text-white hover:bg-blue-700">Buy</button></td></tr>'
    ).join("");
    return (
      '<section class="overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
      '<button type="button" data-cat="' + escapeHtml(group.id) + '" class="flex w-full items-center gap-3 px-4 py-3 text-left">' +
      '<span class="grid h-9 w-9 shrink-0 place-items-center rounded-xl text-base" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
      '<span class="min-w-0 leading-tight"><span class="block truncate text-sm font-bold text-[#0F172A]">' + escapeHtml(group.label) + "</span>" +
      '<span class="mt-1 flex items-center gap-2"><span class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-500">' + escapeHtml(group.tag) + "</span></span></span>" +
      '<span class="ml-auto grid h-6 w-6 place-items-center rounded-full bg-slate-100 text-[10px] font-bold text-slate-500">' + group.services.length + "</span>" +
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
let newOrderAbort = null;
let quoteTimer = null;
let quoteSequence = 0;
// { signature, key }: a retry of the same order reuses its key, so a lost reply
// can never charge the customer twice.
let currentSubmitKey = null;
let bulkRetryKey = null;
let submittingOrder = false;

function newOrderView() {
  return (
    '<div class="space-y-5">' +
    '<header><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">New Order</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Pick a service, paste your link and we start within minutes.</p></header>' +

    '<div class="grid gap-4 sm:grid-cols-3">' +
    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5"><div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-blue-50 text-blue-600"><i class="fa-solid fa-wallet"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">Account</span></div>' +
    '<div id="noBalanceCard" class="mt-3 text-2xl font-extrabold tracking-tight text-ink">$0.00</div>' +
    '<div class="text-xs font-medium text-slate-500">Account Balance</div></div>' +
    '<button type="button" data-action="deposit" class="flex w-full items-center justify-center gap-1.5 bg-blue-50 py-2.5 text-xs font-bold text-blue-700 transition hover:bg-blue-100">Add Funds <i class="fa-solid fa-arrow-right text-[10px]"></i></button>' +
    "</div>" +

    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5"><div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-emerald-50 text-emerald-600"><i class="fa-solid fa-receipt"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">History</span></div>' +
    '<div id="noOrdersCard" class="mt-3 text-2xl font-extrabold tracking-tight text-ink">0</div>' +
    '<div class="text-xs font-medium text-slate-500">My Orders</div></div>' +
    '<a href="#orders" class="flex w-full items-center justify-center gap-1.5 bg-emerald-50 py-2.5 text-xs font-bold text-emerald-700 transition hover:bg-emerald-100">See Orders <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
    "</div>" +

    '<div class="flex flex-col overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex-1 p-5"><div class="flex items-start justify-between gap-3">' +
    '<span class="grid h-10 w-10 place-items-center rounded-xl bg-rose-50 text-rose-600"><i class="fa-solid fa-coins"></i></span>' +
    '<span class="text-[10px] font-bold uppercase tracking-[0.12em] text-slate-400">Lifetime</span></div>' +
    '<div id="noSpentCard" class="mt-3 text-2xl font-extrabold tracking-tight text-ink">$0.00</div>' +
    '<div class="text-xs font-medium text-slate-500">Total Spent</div></div>' +
    '<a href="#wallet" class="flex w-full items-center justify-center gap-1.5 bg-rose-50 py-2.5 text-xs font-bold text-rose-700 transition hover:bg-rose-100">View Wallet <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
    "</div></div>" +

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
    '<div class="border-b border-slate-100 p-2"><input id="catSearch" type="search" placeholder="Search categories…" class="w-full rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs text-slate-700 outline-none focus:border-blue-300 focus:bg-white"></div>' +
    '<div id="catList" class="max-h-60 overflow-y-auto p-1.5"></div></div></div></div>' +

    '<div class="block sm:col-span-2"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Service</span>' +
    '<div class="relative" data-picker="svc">' +
    '<select id="noService" class="hidden"></select>' +
    '<button type="button" id="svcButton" disabled class="flex w-full items-start gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50 disabled:cursor-not-allowed disabled:bg-slate-50">' +
    '<span id="svcButtonLabel" class="min-w-0 flex-1 text-xs text-slate-400">Choose a category first</span>' +
    '<i class="fa-solid fa-chevron-down mt-1 shrink-0 text-[10px] text-slate-400"></i></button>' +
    '<div id="svcPanel" class="absolute left-0 right-0 z-30 mt-2 hidden overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">' +
    '<div class="border-b border-slate-100 p-2"><input id="svcSearch" type="search" placeholder="Search services by name or ID…" class="w-full rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs text-slate-700 outline-none focus:border-blue-300 focus:bg-white"></div>' +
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

    '<div id="noDripFields" class="hidden sm:col-span-2 grid gap-4 rounded-xl border border-blue-100 bg-blue-50/40 p-3 sm:grid-cols-2">' +
    '<label class="block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Drip runs</span>' +
    '<input id="noDripRuns" type="number" min="2" max="100" value="2" class="w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></label>' +
    '<label class="block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Interval (minutes)</span>' +
    '<input id="noDripInterval" type="number" min="5" max="1440" value="60" class="w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></label>' +
    '<p class="text-[11px] text-slate-400 sm:col-span-2">The total quantity is split across the runs.</p></div>' +
    "</div>" +
    '<div id="noError" class="mt-4 hidden rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600"></div>' +
    '<button id="noPlaceOrder" type="submit" disabled class="mt-5 inline-flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3 text-sm font-bold text-white shadow-sm transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300">' +
    '<i class="fa-solid fa-bolt text-xs"></i>Place Order</button>' +
    "</div>" +

    '<div data-no-panel="search" class="mt-5 hidden">' +
    '<label class="relative block"><i class="fa-solid fa-magnifying-glass pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-xs text-slate-400"></i>' +
    '<input id="noSearch" type="search" placeholder="Search by service name or ID" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-2.5 pl-9 pr-3 text-sm text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></label>' +
    '<div id="noSearchResults" class="mt-3 max-h-[420px] space-y-2 overflow-y-auto pr-1"></div></div>' +

    '<div data-no-panel="bulk" class="mt-5 hidden">' +
    '<label for="bulkInput" class="block text-xs font-semibold text-slate-500">Orders <span class="font-normal text-slate-400">— service ID | link | quantity</span></label>' +
    '<textarea id="bulkInput" rows="6" spellcheck="false" placeholder="service ID | link | quantity" class="mt-1.5 w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5 font-mono text-xs leading-6 text-slate-700 outline-none focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></textarea>' +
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
  return serviceByCode(select.value);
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

  const platform = platformMeta(svc.platform);
  host.innerHTML =
    '<div class="flex items-start gap-3">' +
    '<span class="grid h-11 w-11 shrink-0 place-items-center rounded-xl text-lg" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
    '<div class="min-w-0">' +
    '<div class="text-sm font-bold leading-snug text-ink">' + escapeHtml(svc.name) + "</div>" +
    '<div class="mt-1 text-[11px] text-slate-400">Service ID: ' + escapeHtml(svc.public_id) + " · " + (Number(svc.refill_days) > 0 ? "Guaranteed" : "Not Guaranteed") + "</div>" +
    "</div></div>" +
    '<div class="mt-4 grid grid-cols-3 gap-1 rounded-xl bg-surface px-2 py-3 text-center">' +
    miniStat("Completion", Number(svc.avg_time_minutes) > 0 ? Number(svc.avg_time_minutes) + " min" : "—") +
    miniStat("Rate", unitMoney(svc.price_per_1000_cents) + " / 1000") +
    miniStat("Limits", whole(svc.min_quantity) + "–" + whole(svc.max_quantity)) +
    "</div>";
}

function serviceFullText(svc) {
  return (
    "ID - " + svc.public_id + " " + svc.name +
    " | Start: " + (Number(svc.avg_time_minutes) > 0 ? Number(svc.avg_time_minutes) + " min" : "—") +
    " | " + (Number(svc.refill_days) > 0 ? "Refill: " + svc.refill_days + " days" : "No refill") +
    " | Min " + whole(svc.min_quantity) + " - Max " + whole(svc.max_quantity) +
    " | " + unitMoney(svc.price_per_1000_cents) + " per 1000"
  );
}

function serviceLabelHtml(svc) {
  return (
    '<span class="font-semibold text-ink">' + escapeHtml(svc.name) + "</span>" +
    '<span class="text-slate-500"> | Start: ' + (Number(svc.avg_time_minutes) > 0 ? Number(svc.avg_time_minutes) + " min" : "—") + " | " +
    (Number(svc.refill_days) > 0 ? "Refill: " + svc.refill_days + " days" : "No refill") +
    " | Min " + whole(svc.min_quantity) + " - Max " + whole(svc.max_quantity) + ' | <span class="font-semibold text-amber-600">' +
    unitMoney(svc.price_per_1000_cents) + " per 1000</span></span>"
  );
}

function serviceBadgeHtml(svc) {
  return '<span class="mr-1.5 inline-flex items-center rounded-md bg-blue-50 px-1.5 py-0.5 align-middle text-[10px] font-bold text-blue-600">ID ' + escapeHtml(svc.public_id) + "</span>";
}

async function fetchAllOrders(maxPages) {
  const pages = Math.max(1, Number(maxPages) || 20);
  const orders = [];
  let total = 0;
  for (let page = 0; page < pages; page += 1) {
    const response = await api.get("/me/orders?status=all&limit=500&offset=" + (page * 500));
    if (page === 0) total = Number((response.counts || {}).all || 0);
    const batch = Array.isArray(response.orders) ? response.orders : [];
    orders.push(...batch);
    if (batch.length < 500) break;
  }
  return { orders, total };
}

async function setupNewOrder() {
  const platformSelect = $("noPlatform");
  const categorySelect = $("noCategory");
  const serviceSelect = $("noService");
  const form = $("newOrderForm");
  if (!platformSelect || !categorySelect || !serviceSelect || !form) return;

  if (newOrderAbort) newOrderAbort.abort();
  newOrderAbort = new AbortController();
  const signal = newOrderAbort.signal;

  const prefill = window.__prefillServiceCode || null;
  window.__prefillServiceCode = null;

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

  /* summary cards from real data */
  try {
    const [wallet, orderHistory] = await Promise.all([
      loadWalletData(),
      fetchAllOrders()
    ]);
    if ($("noBalanceCard")) $("noBalanceCard").textContent = money(wallet.balance_cents);
    if ($("noOrdersCard")) $("noOrdersCard").textContent = whole(orderHistory.total);
    const spent = orderHistory.orders.reduce((sum, order) =>
      sum + Math.max(0, Number(order.charge_cents) - Number(order.refunded_cents)), 0);
    if ($("noSpentCard")) $("noSpentCard").textContent = money(spent);
  } catch (err) {
    /* summary cards are best-effort; the order form still works */
  }

  /* tab bar */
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

  /* category picker */
  function renderCategoryList(query) {
    if (!catList) return;
    const q = String(query || "").trim().toLowerCase();
    const groups = groupsForPlatform(platformSelect.value).filter((group) => !q || group.label.toLowerCase().includes(q));

    if (!groups.length) {
      catList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No categories match</p>';
      return;
    }

    catList.innerHTML = groups.map((group) => {
      const platform = platformMeta(group.platform);
      const active = categorySelect.value === group.id;
      return (
        '<button type="button" data-pick-cat="' + escapeHtml(group.id) + '" class="flex w-full items-center gap-2.5 rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="grid h-7 w-7 shrink-0 place-items-center rounded-lg text-xs" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(group.label) + "</span>" +
        '<span class="block text-[10px] text-slate-400">' + escapeHtml(group.tag) + " · " + group.services.length + " services</span></span>" +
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
      if (e.key === "Escape" && catPanel) catPanel.classList.add("hidden");
    });
  }
  if (catList) {
    catList.addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-cat]");
      if (!pick) return;
      categorySelect.value = pick.dataset.pickCat;
      categorySelect.dispatchEvent(new Event("change", { bubbles: true }));
      if (catPanel) catPanel.classList.add("hidden");
    });
  }

  /* service picker */
  function renderServiceList(query) {
    if (!svcList) return;
    const group = groupsForPlatform(platformSelect.value).find((item) => item.id === categorySelect.value);
    if (!group) {
      svcList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">Choose a category first</p>';
      return;
    }
    const q = String(query || "").trim().toLowerCase();
    const services = group.services.filter((svc) =>
      !q || svc.name.toLowerCase().includes(q) || String(svc.public_id).includes(q) || svc.code.toLowerCase().includes(q)
    );
    if (!services.length) {
      svcList.innerHTML = '<p class="px-3 py-6 text-center text-xs text-slate-400">No services match</p>';
      return;
    }
    svcList.innerHTML = services.map((svc) => {
      const active = serviceSelect.value === svc.code;
      return (
        '<button type="button" data-pick-svc="' + escapeHtml(svc.code) + '" class="block w-full rounded-xl px-2.5 py-2 text-left transition ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' +
        '<span class="flex items-start gap-2">' +
        '<span class="mt-0.5 shrink-0 rounded-md bg-blue-50 px-1.5 py-0.5 text-[10px] font-bold text-blue-600">ID ' + escapeHtml(svc.public_id) + "</span>" +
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
      if (e.key === "Escape" && svcPanel) svcPanel.classList.add("hidden");
    });
  }
  if (svcList) {
    svcList.addEventListener("click", (e) => {
      const pick = e.target.closest("[data-pick-svc]");
      if (!pick) return;
      serviceSelect.value = pick.dataset.pickSvc;
      serviceSelect.dispatchEvent(new Event("change", { bubbles: true }));
      if (svcPanel) svcPanel.classList.add("hidden");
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

  /* selection */
  function syncPickerLabels() {
    const group = groupsForPlatform(platformSelect.value).find((item) => item.id === categorySelect.value);
    if (catButtonLabel) {
      catButtonLabel.textContent = group ? group.label + " — " + group.tag : "Select category";
      catButtonLabel.className = "min-w-0 flex-1 truncate " + (group ? "text-slate-700" : "text-slate-400");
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

  function toggleDripFields(svc) {
    const box = $("noDripFields");
    if (!box) return;
    box.classList.toggle("hidden", !(svc && svc.drip_feed_allowed));
  }

  function syncSelection() {
    const svc = selectedServiceFromForm();
    const qtyInput = $("noQty");
    const placeButton = $("noPlaceOrder");

    if (placeButton) placeButton.disabled = !svc;

    if (svc) {
      qtyInput.disabled = false;
      qtyInput.min = svc.min_quantity;
      qtyInput.max = svc.max_quantity;
      const current = Number(qtyInput.value);
      if (qtyInput.value !== "" && (!Number.isFinite(current) || current < svc.min_quantity || current > svc.max_quantity)) {
        qtyInput.value = "";
      }
      const range = "Min: " + whole(svc.min_quantity) + " - Max: " + whole(svc.max_quantity);
      qtyInput.placeholder = range;
      if ($("noQtyHint")) $("noQtyHint").textContent = range;
      if ($("noAvgTime")) $("noAvgTime").textContent = Number(svc.avg_time_minutes) > 0 ? Number(svc.avg_time_minutes) + " min" : "—";
    } else {
      qtyInput.disabled = true;
      qtyInput.value = "";
      qtyInput.removeAttribute("min");
      qtyInput.removeAttribute("max");
      qtyInput.placeholder = "Select a service";
      if ($("noQtyHint")) $("noQtyHint").textContent = "";
      if ($("noAvgTime")) $("noAvgTime").textContent = "—";
    }

    toggleDripFields(svc);
    syncPickerLabels();
    renderSelectedService();
    scheduleQuote();
  }

  function fillCategories(selectedCategory, selectedService) {
    const groups = groupsForPlatform(platformSelect.value);
    categorySelect.innerHTML = '<option value="">Select category</option>' +
      groups.map((group) => '<option value="' + escapeHtml(group.id) + '">' + escapeHtml(group.label) + " — " + escapeHtml(group.tag) + "</option>").join("");
    categorySelect.value = selectedCategory && groups.some((group) => group.id === selectedCategory) ? selectedCategory : "";
    fillServices(selectedService);
  }

  function fillServices(selectedService) {
    const group = groupsForPlatform(platformSelect.value).find((item) => item.id === categorySelect.value);
    serviceSelect.disabled = !group;
    serviceSelect.innerHTML = '<option value="">' + (group ? "Select service" : "Choose a category first") + "</option>" +
      (group ? group.services.map((svc) => '<option value="' + escapeHtml(svc.code) + '">' + escapeHtml(serviceFullText(svc)) + "</option>").join("") : "");
    serviceSelect.value = selectedService && group && group.services.some((svc) => svc.code === selectedService) ? selectedService : "";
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
    if ($("noPreselectName")) $("noPreselectName").textContent = svc.name;
    bar.classList.remove("hidden");
    bar.classList.add("flex");
  }

  function applyServiceSelection(code) {
    const svc = serviceByCode(code);
    if (!svc) return;
    const group = groupsForPlatform(svc.platform).find((item) => item.services.some((itemSvc) => itemSvc.code === svc.code));
    platformSelect.value = svc.platform;
    fillCategories(group ? group.id : "", svc.code);
    hidePreselectBar();
    setTab("order");
    const link = $("noLink");
    if (link) {
      link.scrollIntoView({ block: "center" });
      link.focus({ preventScroll: true });
    }
  }

  /* search panel */
  function renderSearchResults(query) {
    const host = $("noSearchResults");
    if (!host) return;

    const q = String(query || "").trim().toLowerCase();
    if (!q) {
      host.innerHTML = '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">Search all ' +
        CATALOG.length + " services by name or ID.</div>";
      return;
    }

    const matches = CATALOG.filter((svc) =>
      String(svc.public_id).includes(q) || svc.name.toLowerCase().includes(q) || svc.code.toLowerCase().includes(q)
    );

    if (!matches.length) {
      host.innerHTML = '<div class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400">No services match “' +
        escapeHtml(query) + "”.</div>";
      return;
    }

    host.innerHTML = matches.slice(0, 40).map((svc) => {
      const platform = platformMeta(svc.platform);
      return (
        '<button type="button" data-pick-service="' + escapeHtml(svc.code) + '" class="flex w-full items-center gap-3 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left transition hover:border-blue-200 hover:bg-blue-50/40">' +
        '<span class="shrink-0 rounded-md bg-blue-50 px-1.5 py-0.5 text-[10px] font-bold text-blue-600">' + escapeHtml(svc.public_id) + "</span>" +
        '<span class="grid h-8 w-8 shrink-0 place-items-center rounded-lg text-xs" style="color:' + platform.color + ";background:" + platform.tint + '"><i class="' + platform.icon + '"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block truncate text-xs font-semibold text-ink">' + escapeHtml(svc.name) + "</span>" +
        '<span class="block text-[10px] text-slate-400">' + unitMoney(svc.price_per_1000_cents) + " per 1000</span></span>" +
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
      applyServiceSelection(pick.dataset.pickService);
    });
  }

  /* quote / charge */
  async function updateCharge() {
    const svc = selectedServiceFromForm();
    const qty = Number($("noQty").value) || 0;
    const seq = ++quoteSequence;
    if ($("noBalance")) $("noBalance").textContent = money(WALLET.balance_cents);
    if ($("bulkBalance")) $("bulkBalance").textContent = money(WALLET.balance_cents);
    if (!svc || qty <= 0) {
      if ($("noCharge")) $("noCharge").textContent = "$0.00";
      return;
    }
    try {
      const quote = await api.get("/services/" + encodeURIComponent(svc.code) + "/quote?quantity=" + qty);
      if (seq !== quoteSequence) return;
      if ($("noCharge")) $("noCharge").textContent = money(quote.charge_cents);
    } catch (err) {
      if (seq !== quoteSequence) return;
      if ($("noCharge")) $("noCharge").textContent = "—";
    }
  }

  function scheduleQuote() {
    clearTimeout(quoteTimer);
    quoteTimer = setTimeout(updateCharge, 300);
  }

  /* events */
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
  $("noQty").addEventListener("input", scheduleQuote);
  ["noDripRuns", "noDripInterval"].forEach((id) => {
    const node = $(id);
    if (node) node.addEventListener("input", scheduleQuote);
  });

  const changeButton = $("noChangeButton");
  if (changeButton) {
    changeButton.addEventListener("click", () => {
      hidePreselectBar();
      categorySelect.value = "";
      fillServices("");
      if (catButton) catButton.focus();
    });
  }

  /* initial state */
  const platformIds = Array.from(new Set(CATALOG.map((svc) => svc.platform)));
  platformSelect.innerHTML = platformIds.map((id) => '<option value="' + escapeHtml(id) + '">' + escapeHtml(platformMeta(id).name) + "</option>").join("");
  const prefillSvc = prefill ? serviceByCode(prefill) : null;
  platformSelect.value = prefillSvc && platformIds.includes(prefillSvc.platform) ? prefillSvc.platform : (platformIds[0] || "");
  if (prefillSvc) {
    const group = groupsForPlatform(prefillSvc.platform).find((item) => item.services.some((svc) => svc.code === prefillSvc.code));
    fillCategories(group ? group.id : "", prefillSvc.code);
    const svc = selectedServiceFromForm();
    if (svc) {
      showPreselectBar(svc);
      setTab("order");
      setTimeout(() => {
        const link = $("noLink");
        if (link) link.focus({ preventScroll: true });
      }, 60);
    }
  } else {
    fillCategories("", "");
  }

  /* bulk tab */
  const bulkInput = $("bulkInput");
  if (bulkInput) {
    bulkInput.addEventListener("input", () => renderBulkErrors([]));
    const first = CATALOG[0];
    const second = CATALOG[1];
    if (first && second) {
      bulkInput.placeholder =
        first.public_id + " | https://www.instagram.com/p/example/ | " + first.min_quantity + "\n" +
        second.public_id + " | https://www.instagram.com/p/example2/ | " + second.min_quantity;
    }
  }

  const bulkSubmit = $("bulkSubmit");
  if (bulkSubmit) {
    bulkSubmit.addEventListener("click", async () => {
      const parsed = parseBulkOrders($("bulkInput").value);
      const errors = parsed.errors.slice();
      const rows = parsed.orders;

      if (!errors.length && !rows.length) {
        errors.push({ line: 0, message: "Add at least one order line." });
      }
      if (!errors.length) {
        const quotes = await Promise.all(rows.map(async (row) => {
          try {
            const quote = await api.get("/services/" + encodeURIComponent(row.service.code) + "/quote?quantity=" + row.qty);
            return { row, charge: Number(quote.charge_cents) };
          } catch (err) {
            errors.push({ line: row.line, message: errorText(err) });
            return null;
          }
        }));
        if (!errors.length) {
          const total = quotes.reduce((sum, item) => sum + (item ? item.charge : 0), 0);
          if (total > Number(WALLET.balance_cents)) {
            errors.push({ line: 0, message: "Total " + money(total) + " exceeds your balance (" + money(WALLET.balance_cents) + "). Nothing was placed." });
          } else {
            bulkSubmit.disabled = true;
            const placedLines = new Set();
            try {
              for (const row of rows) {
                const body = { service_code: row.service.code, target: row.link, quantity: row.qty };
                const signature = JSON.stringify(body);
                if (!bulkRetryKey || bulkRetryKey.signature !== signature) {
                  bulkRetryKey = { signature: signature, key: uuid() };
                }
                await api.post("/orders", body, { headers: { "Idempotency-Key": bulkRetryKey.key } });
                bulkRetryKey = null;
                placedLines.add(row.line);
              }
              $("bulkInput").value = "";
              renderBulkErrors([]);
              toast(rows.length + (rows.length === 1 ? " order placed" : " orders placed"), "success");
              await loadWalletData();
              location.hash = "#orders";
            } catch (err) {
              // Keep only the lines that were not placed, so a retry cannot buy them twice.
              $("bulkInput").value = $("bulkInput").value.split(/\r?\n/)
                .filter((line, index) => !placedLines.has(index + 1)).join("\n");
              errors.push({ line: 0, message: errorText(err) + (placedLines.size
                ? " " + placedLines.size + " placed; the lines left above were not." : "") });
              await loadWalletData().catch(() => {});
            } finally {
              bulkSubmit.disabled = false;
            }
          }
        }
      }
      renderBulkErrors(errors);
    });
  }

  /* place order */
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (submittingOrder) return;
    const svc = selectedServiceFromForm();
    const errorBox = $("noError");
    const errorLink = $("noLinkError");
    if (errorBox) errorBox.classList.add("hidden");
    if (errorLink) errorLink.classList.add("hidden");

    if (!svc) {
      showOrderError("Choose a category and service first.");
      return;
    }

    const link = normalizeUrl($("noLink").value);
    if (!link) {
      if (errorLink) {
        errorLink.textContent = "Paste a valid link, e.g. https://www.instagram.com/p/…";
        errorLink.classList.remove("hidden");
      }
      return;
    }

    const qty = Number($("noQty").value);
    if (!Number.isInteger(qty) || qty < Number(svc.min_quantity) || qty > Number(svc.max_quantity)) {
      showOrderError("Quantity must be between " + whole(svc.min_quantity) + " and " + whole(svc.max_quantity) + ".");
      return;
    }

    const body = { service_code: svc.code, target: link, quantity: qty };
    if (svc.drip_feed_allowed && $("noDripFields") && !$("noDripFields").classList.contains("hidden")) {
      const runs = Number($("noDripRuns").value);
      const interval = Number($("noDripInterval").value);
      if (!Number.isInteger(runs) || runs < 2 || runs > 100) {
        showOrderError("Drip runs must be between 2 and 100.");
        return;
      }
      if (!Number.isInteger(interval) || interval < 5 || interval > 1440) {
        showOrderError("Drip interval must be between 5 and 1440 minutes.");
        return;
      }
      if (qty < Number(svc.min_quantity) * runs) {
        showOrderError("Drip feed needs at least " + whole(svc.min_quantity) + " units per run (" + whole(Number(svc.min_quantity) * runs) + " total).");
        return;
      }
      body.drip_feed = { runs: runs, interval_minutes: interval };
    }

    submittingOrder = true;
    const signature = JSON.stringify(body);
    if (!currentSubmitKey || currentSubmitKey.signature !== signature) {
      currentSubmitKey = { signature: signature, key: uuid() };
    }
    const submit = $("noPlaceOrder");
    if (submit) submit.disabled = true;
    try {
      await api.post("/orders", body, { headers: { "Idempotency-Key": currentSubmitKey.key } });
      currentSubmitKey = null;
      toast("Order placed for " + whole(qty) + " " + serviceTypeLabel(svc).toLowerCase() + ".", "success");
      await loadWalletData();
      location.hash = "#orders";
    } catch (err) {
      if (err.status === 402) {
        showOrderError(errorText(err), true);
      } else {
        showOrderError(errorText(err));
      }
    } finally {
      submittingOrder = false;
      if (submit) submit.disabled = !selectedServiceFromForm();
    }
  });

  function showOrderError(message, addFunds) {
    const box = $("noError");
    if (!box) {
      toast(message, "error");
      return;
    }
    box.innerHTML = escapeHtml(message) +
      (addFunds ? ' <button type="button" data-action="deposit" class="ml-2 rounded-lg bg-rose-600 px-2.5 py-1 text-[11px] font-bold text-white">Add funds</button>' : "");
    box.classList.remove("hidden");
  }

}

function parseBulkOrders(raw) {
  const errors = [];
  const orders = [];
  String(raw || "").split(/\r?\n/).forEach((line, index) => {
    const text = line.trim();
    if (!text) return;
    let parts = text.split(/\s*\|\s*|\t+/).map((part) => part.trim()).filter(Boolean);
    if (parts.length !== 3 && text.includes(",")) {
      parts = text.split(/\s*,\s*/).map((part) => part.trim()).filter(Boolean);
    }
    if (parts.length !== 3) {
      errors.push({ line: index + 1, message: "Use the format: service ID | link | quantity" });
      return;
    }
    const [idRaw, linkRaw, qtyRaw] = parts;
    const service = serviceByPublicId(idRaw) || serviceByCode(idRaw);
    if (!service) {
      errors.push({ line: index + 1, message: "No service with ID " + idRaw });
      return;
    }
    const link = normalizeUrl(linkRaw);
    if (!link) {
      errors.push({ line: index + 1, message: "Invalid link" });
      return;
    }
    if (!/^\d+$/.test(qtyRaw)) {
      errors.push({ line: index + 1, message: "Quantity must be a whole number" });
      return;
    }
    const qty = Number(qtyRaw);
    if (qty < Number(service.min_quantity) || qty > Number(service.max_quantity)) {
      errors.push({ line: index + 1, message: "Quantity must be " + whole(service.min_quantity) + "–" + whole(service.max_quantity) + " for " + service.name });
      return;
    }
    orders.push({ line: index + 1, service, link, qty });
  });
  return { orders, errors };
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

/* ----------------------------------------------------------------- wallet */
function walletView() {
  return (
    '<div class="space-y-5">' +
    '<header class="flex flex-wrap items-end gap-3">' +
    '<div><h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">Wallet</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Balance, deposits and every wallet transaction.</p></div>' +
    '<button type="button" data-action="deposit" class="ml-auto inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-emerald-600"><i class="fa-solid fa-wallet text-xs"></i>Deposit</button>' +
    "</header>" +
    '<div class="grid gap-4 sm:grid-cols-3">' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm"><div class="text-xs font-semibold uppercase tracking-wide text-slate-400">Account Balance</div>' +
    '<div id="walletBalance" class="mt-2 text-2xl font-extrabold text-ink">$0.00</div></div>' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm"><div class="text-xs font-semibold uppercase tracking-wide text-slate-400">Transactions</div>' +
    '<div id="walletTxCount" class="mt-2 text-2xl font-extrabold text-ink">0</div></div>' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm"><div class="text-xs font-semibold uppercase tracking-wide text-slate-400">Deposit requests</div>' +
    '<div id="walletDepositCount" class="mt-2 text-2xl font-extrabold text-ink">0</div></div>' +
    "</div>" +
    '<section class="overflow-hidden rounded-2xl border border-slate-200/80 bg-white"><div class="border-b border-slate-100 px-5 py-3"><h2 class="text-sm font-bold text-ink">Recent transactions</h2></div>' +
    '<div id="walletTransactions" class="overflow-x-auto"></div></section>' +
    '<section class="overflow-hidden rounded-2xl border border-slate-200/80 bg-white"><div class="border-b border-slate-100 px-5 py-3"><h2 class="text-sm font-bold text-ink">Deposit requests</h2></div>' +
    '<div id="walletDeposits" class="overflow-x-auto"></div></section>' +
    "</div>"
  );
}

function walletKindLabel(kind) {
  const labels = {
    deposit: "Deposit",
    order_charge: "Order charge",
    refund: "Refund",
    admin_credit: "Admin credit",
    admin_debit: "Admin debit",
    referral_commission: "Referral commission"
  };
  return labels[kind] || titleCase(kind);
}

async function loadWalletView() {
  const [wallet, deposits] = await Promise.all([
    loadWalletData(),
    api.get("/me/deposits").catch(() => [])
  ]);
  if ($("walletBalance")) $("walletBalance").textContent = money(wallet.balance_cents);
  if ($("walletTxCount")) $("walletTxCount").textContent = whole((wallet.transactions || []).length);
  if ($("walletDepositCount")) $("walletDepositCount").textContent = whole((deposits || []).length);

  const txHost = $("walletTransactions");
  if (txHost) {
    const rows = wallet.transactions || [];
    txHost.innerHTML = rows.length
      ? '<table class="w-full min-w-[640px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
        '<th class="px-4 py-2.5 font-semibold">T-ID</th><th class="px-4 py-2.5 font-semibold">Date</th><th class="px-4 py-2.5 font-semibold">Type</th>' +
        '<th class="px-4 py-2.5 font-semibold">Amount</th><th class="px-4 py-2.5 font-semibold">Balance after</th>' +
        '<th class="px-4 py-2.5 font-semibold">Note</th></tr></thead><tbody>' +
        rows.map((tx) =>
          '<tr class="border-t border-slate-100 text-sm">' +
          '<td class="px-4 py-3 font-mono text-xs font-bold text-slate-500">T-' + escapeHtml(tx.id) + "</td>" +
          '<td class="px-4 py-3 text-xs text-slate-500">' + escapeHtml(formatDate(tx.created_at)) + "</td>" +
          '<td class="px-4 py-3 font-medium text-[#0F172A]">' + escapeHtml(walletKindLabel(tx.kind)) + "</td>" +
          '<td class="px-4 py-3 font-semibold ' + (Number(tx.amount_cents) < 0 ? "text-rose-600" : "text-emerald-600") + '">' +
          (Number(tx.amount_cents) > 0 ? "+" : "") + money(tx.amount_cents) + "</td>" +
          '<td class="px-4 py-3 text-slate-500">' + money(tx.balance_after_cents) + "</td>" +
          '<td class="px-4 py-3 text-xs text-slate-500">' + escapeHtml(tx.note || "—") + "</td></tr>"
        ).join("") + "</tbody></table>"
      : '<div class="px-5 py-10 text-center text-sm text-slate-400">No wallet transactions yet.</div>';
  }

  const depHost = $("walletDeposits");
  if (depHost) {
    const rows = deposits || [];
    depHost.innerHTML = rows.length
      ? '<table class="w-full min-w-[640px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
        '<th class="px-4 py-2.5 font-semibold">Date</th><th class="px-4 py-2.5 font-semibold">Amount</th>' +
        '<th class="px-4 py-2.5 font-semibold">Method</th><th class="px-4 py-2.5 font-semibold">Reference</th>' +
        '<th class="px-4 py-2.5 font-semibold">Status</th></tr></thead><tbody>' +
        rows.map((deposit) =>
          '<tr class="border-t border-slate-100 text-sm">' +
          '<td class="px-4 py-3 text-xs text-slate-500">' + escapeHtml(formatDate(deposit.created_at)) + "</td>" +
          '<td class="px-4 py-3 font-semibold text-amber-500">' + money(deposit.amount_cents) + "</td>" +
          '<td class="px-4 py-3 text-slate-500">' + escapeHtml(titleCase(deposit.method)) + "</td>" +
          '<td class="px-4 py-3 text-xs text-slate-500">' + escapeHtml(deposit.reference || "—") + "</td>" +
          '<td class="px-4 py-3">' + depositStatusPill(deposit.status) + "</td></tr>"
        ).join("") + "</tbody></table>"
      : '<div class="px-5 py-10 text-center text-sm text-slate-400">No deposit requests yet.</div>';
  }
}

/* ------------------------------------------------------- add funds (task 20) */
/* Every amount here is integer cents. The input is parsed as a decimal string
   so values such as "10.005" are rejected instead of silently rounded. */
const FUND_STATUS = {
  pending: { label: "Pending", className: "bg-amber-50 text-amber-700 ring-amber-200" },
  approved: { label: "Completed", className: "bg-emerald-50 text-emerald-700 ring-emerald-200" },
  rejected: { label: "Rejected", className: "bg-rose-50 text-rose-700 ring-rose-200" }
};
const FUND_FILTERS = [
  { key: "all", label: "All" },
  { key: "completed", label: "Completed" },
  { key: "pending", label: "Pending" },
  { key: "rejected", label: "Rejected" }
];
const FUND_CHIP_VALUES = [1000, 2500, 5000, 10000];
const stateFunds = {
  tab: "add",
  methods: null,
  methodsError: null,
  methodsLoading: false,
  method: null,
  step: "amount",
  sending: false,
  history: null,
  historyError: null,
  filter: "all",
  search: ""
};

function fundDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  const month = date.toLocaleString("en-US", { month: "short" });
  const time = date.toLocaleTimeString("en-US", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false
  });
  return date.getDate() + " " + month + " " + date.getFullYear() + ", " + time;
}

function fundAmountCents(raw) {
  const text = String(raw == null ? "" : raw).trim();
  if (!/^\d+(\.\d{1,2})?$/.test(text)) return null;
  const parts = text.split(".");
  const cents = Number(parts[0]) * 100 + Number(((parts[1] || "") + "00").slice(0, 2));
  return Number.isSafeInteger(cents) && cents > 0 ? cents : null;
}

function fundBonusLabel(bps) {
  const percent = Number(bps) / 100;
  return "+" + (Number.isInteger(percent) ? percent : percent.toFixed(2)) + "% bonus";
}

function fundBonusCents(amountCents, bps) {
  return Math.floor((Number(amountCents) * Number(bps)) / 10000);
}

function fundStatusPill(status) {
  const style = FUND_STATUS[String(status)] || {
    label: titleCase(status),
    className: "bg-slate-100 text-slate-600 ring-slate-200"
  };
  return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-bold ring-1 ring-inset ' +
    style.className + '"><span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' +
    escapeHtml(style.label) + "</span>";
}

function fundMethodLine(method) {
  const icon = escapeHtml(method.icon || "fa-solid fa-wallet");
  return '<span class="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-slate-100 text-blue-600"><i class="' + icon + '"></i></span>' +
    '<span class="min-w-0 flex-1"><span class="block text-sm font-semibold text-ink">' + escapeHtml(method.name) + "</span>" +
    '<span class="block truncate text-[11px] text-slate-500">' + escapeHtml(method.description || "") +
    " · min " + money(method.min_cents) + "</span></span>" +
    (Number(method.bonus_bps) > 0
      ? '<span class="shrink-0 rounded-full bg-emerald-100 px-2 py-0.5 text-[10px] font-bold text-emerald-700">' +
        escapeHtml(fundBonusLabel(method.bonus_bps)) + "</span>"
      : "");
}

function addFundsView() {
  return (
    '<div class="mx-auto max-w-6xl space-y-5">' +
    '<header><h1 class="text-xl font-extrabold tracking-tight text-ink sm:text-2xl">Add Funds</h1>' +
    '<p class="mt-1 text-sm text-slate-500">Top up your balance, then use it for any order.</p></header>' +
    '<div class="inline-flex w-full gap-1 rounded-full bg-slate-200/60 p-1.5 sm:w-auto">' +
    '<button type="button" data-fund-tab="add" class="flex-1 rounded-full px-6 py-2 text-sm font-bold transition sm:flex-none">Add Funds</button>' +
    '<button type="button" data-fund-tab="history" class="flex-1 rounded-full px-6 py-2 text-sm font-bold transition sm:flex-none">Fund History</button>' +
    "</div>" +
    '<div id="fundAddPanel"></div>' +
    '<div id="fundHistoryPanel" class="hidden"></div>' +
    "</div>"
  );
}

async function setupAddFunds() {
  showFundsTab(stateFunds.tab);
  document.querySelectorAll("[data-fund-tab]").forEach((button) => {
    button.addEventListener("click", () => {
      const tab = button.dataset.fundTab === "history" ? "history" : "add";
      showFundsTab(tab);
      if (tab === "history") {
        paintFundHistory();
        loadFundHistory().then(paintFundHistory);
      }
    });
  });

  if (stateFunds.methods === null && !stateFunds.methodsLoading) {
    stateFunds.methodsLoading = true;
    paintFundAddPanel();
    await loadFundMethods();
  }
  paintFundAddPanel();

  const historyPanel = $("fundHistoryPanel");
  if (historyPanel) {
    historyPanel.addEventListener("click", (event) => {
      const filter = event.target.closest("[data-fund-filter]");
      if (filter) {
        stateFunds.filter = String(filter.dataset.fundFilter || "all");
        paintFundFilterPills();
        paintFundHistoryRows();
        return;
      }
    });
    historyPanel.addEventListener("input", (event) => {
      if (event.target.id === "fundSearch") {
        stateFunds.search = event.target.value;
        paintFundHistoryRows();
      }
    });
  }
  if (stateFunds.tab === "history") {
    paintFundHistory();
    await loadFundHistory();
    paintFundHistory();
  }
}

function showFundsTab(tab) {
  stateFunds.tab = tab === "history" ? "history" : "add";
  const addPanel = $("fundAddPanel");
  const historyPanel = $("fundHistoryPanel");
  if (addPanel) addPanel.classList.toggle("hidden", stateFunds.tab !== "add");
  if (historyPanel) historyPanel.classList.toggle("hidden", stateFunds.tab !== "history");
  document.querySelectorAll("[data-fund-tab]").forEach((button) => {
    const active = button.dataset.fundTab === stateFunds.tab;
    button.classList.toggle("bg-white", active);
    button.classList.toggle("shadow-sm", active);
    button.classList.toggle("text-blue-600", active);
    button.classList.toggle("text-slate-600", !active);
  });
  const target = stateFunds.tab === "history" ? "#add-funds/history" : "#add-funds";
  if (location.hash !== target) history.replaceState(null, "", target);
}

async function loadFundMethods() {
  stateFunds.methodsLoading = true;
  stateFunds.methodsError = null;
  try {
    const methods = await api.get("/me/payment-methods");
    stateFunds.methods = Array.isArray(methods) ? methods : [];
    if (stateFunds.method &&
        !stateFunds.methods.some((method) => method.code === stateFunds.method.code)) {
      stateFunds.method = null;
    }
  } catch (err) {
    stateFunds.methods = null;
    stateFunds.methodsError = err;
  } finally {
    stateFunds.methodsLoading = false;
  }
}

function fundErrorCard(message, retryId) {
  return (
    '<div class="rounded-2xl border border-rose-200 bg-white p-8 text-center shadow-sm">' +
    '<span class="mx-auto grid h-11 w-11 place-items-center rounded-2xl bg-rose-50 text-rose-500"><i class="fa-solid fa-triangle-exclamation"></i></span>' +
    '<p class="mt-3 text-sm font-semibold text-ink">' + escapeHtml(message) + "</p>" +
    '<button type="button" id="' + escapeHtml(retryId) + '" class="mt-4 rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700">Retry</button>' +
    "</div>"
  );
}

function paintFundAddPanel() {
  const host = $("fundAddPanel");
  if (!host) return;
  if (stateFunds.methodsLoading) {
    host.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-10 text-center text-sm text-slate-400">Loading payment methods…</div>';
    return;
  }
  if (stateFunds.methodsError) {
    host.innerHTML = fundErrorCard("We could not load the payment methods.", "fundRetryMethods");
    const retry = $("fundRetryMethods");
    if (retry) {
      retry.addEventListener("click", async () => {
        stateFunds.methods = null;
        stateFunds.methodsLoading = true;
        paintFundAddPanel();
        await loadFundMethods();
        paintFundAddPanel();
      });
    }
    return;
  }
  if (stateFunds.methods === null) {
    host.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-10 text-center text-sm text-slate-400">Loading payment methods…</div>';
    return;
  }
  if (!stateFunds.methods.length) {
    host.innerHTML =
      '<div class="rounded-2xl border border-slate-200/80 bg-white p-8 text-center shadow-sm">' +
      '<span class="mx-auto grid h-11 w-11 place-items-center rounded-2xl bg-slate-100 text-slate-400"><i class="fa-solid fa-wallet"></i></span>' +
      '<p class="mt-3 text-sm font-semibold text-ink">Adding funds is not available yet — contact support</p>' +
      '<p class="mt-1 text-xs text-slate-500">Our team will let you know as soon as a payment method is enabled.</p>' +
      '<a href="#support" class="mt-4 inline-flex items-center gap-1.5 text-xs font-bold text-blue-600">Open a ticket <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
      "</div>";
    return;
  }
  if ($("fundAmount")) {
    paintFundsForm();
    return;
  }
  host.innerHTML = fundFormHtml();
  bindFundForm();
  paintFundsForm();
}

function fundFormHtml() {
  return (
    '<div class="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(0,1fr)_340px]">' +
    '<section class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm sm:p-6">' +
    '<span class="mb-1.5 block text-xs font-semibold text-slate-500">Payment method</span>' +
    '<div class="relative" data-fund-picker>' +
    '<button id="fundMethodButton" type="button" class="flex w-full items-center gap-3 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-left outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></button>' +
    '<div id="fundMethodPanel" class="absolute inset-x-0 z-20 mt-2 hidden overflow-hidden rounded-2xl border border-slate-200 bg-white p-1.5 shadow-xl"></div>' +
    "</div>" +

    '<div class="mt-4 rounded-xl border border-blue-100 bg-blue-50/50 p-4">' +
    '<div class="flex items-center gap-2 text-xs font-bold text-ink"><i class="fa-solid fa-circle-info text-blue-500"></i>How it works</div>' +
    '<ol id="fundSteps" class="mt-2 list-decimal space-y-1 pl-5 text-xs leading-relaxed text-slate-600"></ol>' +
    "</div>" +

    '<label class="mt-5 block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Amount (USD)</span>' +
    '<span class="relative block"><span class="absolute left-3.5 top-1/2 -translate-y-1/2 text-sm font-bold text-slate-400">$</span>' +
    '<input id="fundAmount" type="number" inputmode="decimal" step="0.01" min="0" placeholder="0.00" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 py-3 pl-8 pr-3 text-base font-bold text-ink outline-none placeholder:font-normal placeholder:text-slate-400 focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50"></span></label>' +
    '<p id="fundHint" class="mt-1.5 text-[11px] font-semibold"></p>' +
    '<div id="fundChips" class="mt-3 grid grid-cols-4 gap-2"></div>' +

    '<label class="mt-5 flex cursor-pointer items-start gap-2.5 text-xs leading-relaxed text-slate-600">' +
    '<input id="fundConfirm" type="checkbox" class="mt-0.5 h-4 w-4 accent-blue-600">' +
    "I confirm this payment is mine and I am allowed to use this payment method.</label>" +

    '<div id="fundError" class="mt-4 hidden rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600"></div>' +

    '<div id="fundManual" class="mt-5 hidden rounded-2xl border border-blue-200 bg-blue-50/50 p-4">' +
    '<h2 class="text-sm font-bold text-ink">Transfer instructions</h2>' +
    '<p id="fundInstructions" class="mt-2 whitespace-pre-wrap break-words text-xs leading-relaxed text-slate-700"></p>' +
    '<label class="mt-4 block"><span class="mb-1.5 block text-xs font-semibold text-slate-500">Transfer reference</span>' +
    '<input id="fundReference" type="text" maxlength="128" placeholder="Reference from your bank transfer" class="w-full rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-sm text-slate-700 outline-none focus:border-blue-300 focus:ring-4 focus:ring-blue-50"></label>' +
    '<button id="fundSubmit" type="button" class="mt-4 flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 py-3.5 text-sm font-bold text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300">' +
    '<i class="fa-solid fa-paper-plane text-xs"></i>Submit request</button></div>' +

    '<button id="fundContinue" type="button" disabled class="mt-5 flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 py-3.5 text-sm font-bold text-white transition hover:bg-blue-700 disabled:cursor-not-allowed disabled:bg-slate-300">' +
    '<i class="fa-solid fa-arrow-right text-xs"></i>Continue</button>' +
    "</section>" +

    '<aside class="space-y-4">' +
    '<section class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">' +
    '<h2 class="text-sm font-bold text-ink">Summary</h2>' +
    '<dl id="fundSummary" class="mt-3 space-y-2.5 text-sm"></dl>' +
    "</section>" +
    '<section class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">' +
    '<h2 class="text-sm font-bold text-ink">Payment not showing?</h2>' +
    '<p class="mt-1 text-xs leading-relaxed text-slate-500">Check its status in Fund History first. If it still looks wrong, send us a ticket with the payment ID.</p>' +
    '<a href="#support" class="mt-3 inline-flex items-center gap-1.5 text-xs font-bold text-blue-600">Open a ticket <i class="fa-solid fa-arrow-right text-[10px]"></i></a>' +
    "</section></aside>" +
    "</div>"
  );
}

function bindFundForm() {
  const button = $("fundMethodButton");
  if (button) {
    button.addEventListener("click", () => {
      const panel = $("fundMethodPanel");
      if (panel) panel.classList.toggle("hidden");
    });
  }
  const panel = $("fundMethodPanel");
  if (panel) {
    panel.addEventListener("click", (event) => {
      const option = event.target.closest("[data-fund-method]");
      if (!option) return;
      const code = String(option.dataset.fundMethod || "");
      stateFunds.method = (stateFunds.methods || []).find((item) => item.code === code) || null;
      stateFunds.step = "amount";
      hideFundError();
      panel.classList.add("hidden");
      paintFundsForm();
    });
  }
  const amount = $("fundAmount");
  if (amount) {
    amount.addEventListener("input", () => {
      stateFunds.step = "amount";
      paintFundsForm();
    });
  }
  const confirm = $("fundConfirm");
  if (confirm) {
    confirm.addEventListener("change", () => {
      stateFunds.step = "amount";
      paintFundsForm();
    });
  }
  const chips = $("fundChips");
  if (chips) {
    chips.addEventListener("click", (event) => {
      const chip = event.target.closest("[data-fund-amount]");
      if (!chip) return;
      stateFunds.step = "amount";
      if ($("fundAmount")) $("fundAmount").value = String(Number(chip.dataset.fundAmount) / 100);
      paintFundsForm();
    });
  }
  const continueButton = $("fundContinue");
  if (continueButton) {
    continueButton.addEventListener("click", () => {
      if (!fundValidRequest()) return;
      hideFundError();
      stateFunds.step = "manual";
      paintFundsForm();
    });
  }
  const submit = $("fundSubmit");
  if (submit) submit.addEventListener("click", submitFundRequest);
}

function fundValidRequest() {
  const method = stateFunds.method;
  const amountInput = $("fundAmount");
  const amount = amountInput ? fundAmountCents(amountInput.value) : null;
  const checked = !!($("fundConfirm") && $("fundConfirm").checked);
  if (!method || amount == null || amount < Number(method.min_cents) || !checked) {
    return null;
  }
  return { method: method, amount: amount };
}

function paintFundsForm() {
  const method = stateFunds.method;
  const amountInput = $("fundAmount");
  const raw = amountInput ? amountInput.value : "";
  const amount = fundAmountCents(raw);
  const minimum = method ? Number(method.min_cents) : 0;
  const request = fundValidRequest();
  const valid = !!request;
  const belowMinimum = method && raw !== "" && amount != null && amount < minimum;

  if ($("fundMethodButton")) {
    $("fundMethodButton").innerHTML = method
      ? fundMethodLine(method) + '<i class="fa-solid fa-chevron-down shrink-0 text-[10px] text-slate-400"></i>'
      : '<span class="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-slate-100 text-slate-400"><i class="fa-solid fa-wallet"></i></span>' +
        '<span class="min-w-0 flex-1"><span class="block text-sm font-semibold text-slate-400">Select a payment method</span>' +
        '<span class="block text-[11px] text-slate-400">Choose how you want to pay</span></span>' +
        '<i class="fa-solid fa-chevron-down shrink-0 text-[10px] text-slate-400"></i>';
  }
  if ($("fundMethodPanel")) {
    $("fundMethodPanel").innerHTML = (stateFunds.methods || []).map((item) => {
      const active = method && item.code === method.code;
      return '<button type="button" data-fund-method="' + escapeHtml(item.code) +
        '" class="flex w-full items-center gap-3 rounded-xl px-2.5 py-2 text-left ' +
        (active ? "bg-blue-50" : "hover:bg-slate-50") + '">' + fundMethodLine(item) + "</button>";
    }).join("");
  }

  if ($("fundSteps")) {
    const steps = method
      ? [
        "Enter the amount and press Continue to see our payment details.",
        "Send the transfer and add your transfer reference.",
        "We check it and add the money to your balance."
      ]
      : [
        "Choose a payment method.",
        "Enter the amount and tick the confirmation.",
        "Press Continue and follow the payment details."
      ];
    $("fundSteps").innerHTML = steps.map((step) => "<li>" + escapeHtml(step) + "</li>").join("");
  }

  if ($("fundHint")) {
    if (!method) {
      $("fundHint").textContent = "Select a payment method to see its minimum.";
      $("fundHint").style.color = "#2563eb";
    } else if (raw !== "" && amount == null) {
      $("fundHint").textContent = "Enter a valid amount with at most two decimals, e.g. 10.00.";
      $("fundHint").style.color = "#e11d48";
    } else if (belowMinimum) {
      $("fundHint").textContent = "The minimum for " + method.name + " is " + money(minimum) + ".";
      $("fundHint").style.color = "#e11d48";
    } else {
      $("fundHint").textContent = "Minimum " + money(minimum) + ".";
      $("fundHint").style.color = "#2563eb";
    }
  }

  if ($("fundChips")) {
    const activeAmount = amount != null ? amount : 0;
    $("fundChips").innerHTML = FUND_CHIP_VALUES.map((value) =>
      '<button type="button" data-fund-amount="' + value + '" class="rounded-xl border py-2 text-xs font-bold transition ' +
      (activeAmount === value
        ? "border-blue-600 bg-blue-50 text-blue-600"
        : "border-slate-200 text-slate-600 hover:border-blue-200") + '">' +
      escapeHtml("$" + (value / 100)) + "</button>"
    ).join("");
  }

  const payCents = request ? request.amount : 0;
  const bonusCents = method && valid ? fundBonusCents(payCents, method.bonus_bps) : 0;
  if ($("fundSummary")) {
    $("fundSummary").innerHTML =
      fundSummaryRow("You pay", money(payCents)) +
      (method && Number(method.bonus_bps) > 0
        ? fundSummaryRow("Bonus (" + escapeHtml(String(Number(method.bonus_bps) / 100)) + "%)", "+" + money(bonusCents), "text-emerald-600") +
          '<p class="text-[11px] text-slate-400">The bonus is added to your balance after approval.</p>'
        : "") +
      '<div class="h-px bg-slate-100"></div>' +
      fundSummaryRow("Current balance", money(WALLET.balance_cents)) +
      '<div class="flex items-center justify-between gap-3 rounded-xl bg-amber-50 px-3 py-2.5">' +
      '<dt class="text-xs font-semibold text-slate-600">New balance</dt>' +
      '<dd class="text-lg font-extrabold text-amber-600">' + money(WALLET.balance_cents + payCents + bonusCents) + "</dd></div>";
  }

  if ($("fundContinue")) {
    $("fundContinue").disabled = !valid || stateFunds.sending || stateFunds.step === "manual";
    $("fundContinue").innerHTML = '<i class="fa-solid fa-arrow-right text-xs"></i>Continue' +
      (valid ? " " + money(payCents) : "");
    $("fundContinue").classList.toggle("hidden", stateFunds.step === "manual");
  }
  if ($("fundManual")) {
    const manual = stateFunds.step === "manual";
    $("fundManual").classList.toggle("hidden", !manual);
    if (manual && $("fundInstructions")) {
      $("fundInstructions").textContent = (method && method.instructions)
        ? method.instructions
        : "No payment details have been added for this method yet. Please contact support.";
    }
    if ($("fundSubmit")) {
      $("fundSubmit").disabled = !valid || stateFunds.sending;
      $("fundSubmit").innerHTML = stateFunds.sending
        ? '<i class="fa-solid fa-spinner fa-spin text-xs"></i>Sending…'
        : '<i class="fa-solid fa-paper-plane text-xs"></i>Submit request';
    }
  }
}

function fundSummaryRow(label, value, valueClass) {
  return '<div class="flex justify-between gap-3"><dt class="text-slate-500">' + escapeHtml(label) + "</dt>" +
    '<dd class="font-semibold text-ink ' + (valueClass || "") + '">' + escapeHtml(value) + "</dd></div>";
}

function showFundError(message) {
  const box = $("fundError");
  if (!box) {
    toast(message, "error");
    return;
  }
  box.textContent = message;
  box.classList.remove("hidden");
}

function hideFundError() {
  const box = $("fundError");
  if (!box) return;
  box.textContent = "";
  box.classList.add("hidden");
}

async function submitFundRequest() {
  if (stateFunds.sending) return;
  const valid = fundValidRequest();
  if (!valid) return;
  stateFunds.sending = true;
  hideFundError();
  paintFundsForm();
  try {
    const referenceInput = $("fundReference");
    const reference = referenceInput ? String(referenceInput.value || "").trim() : "";
    await api.post("/me/deposits", {
      method_code: valid.method.code,
      amount_cents: valid.amount,
      reference: reference || null
    });
    stateFunds.sending = false;
    stateFunds.step = "amount";
    stateFunds.history = null;
    if ($("fundAmount")) $("fundAmount").value = "";
    if ($("fundConfirm")) $("fundConfirm").checked = false;
    if ($("fundReference")) $("fundReference").value = "";
    await loadWalletData().catch(() => {});
    toast("Request sent — your balance updates after we check it", "success");
    showFundsTab("history");
    paintFundsForm();
    await loadFundHistory();
    paintFundHistory();
  } catch (err) {
    stateFunds.sending = false;
    paintFundsForm();
    showFundError(errorText(err));
  }
}

async function loadFundHistory() {
  if (stateFunds.history !== null) return;
  stateFunds.historyError = null;
  try {
    const deposits = await api.get("/me/deposits");
    stateFunds.history = Array.isArray(deposits) ? deposits : [];
  } catch (err) {
    stateFunds.historyError = err;
  }
}

function fundFilterCounts() {
  const rows = stateFunds.history || [];
  const counts = { all: rows.length, completed: 0, pending: 0, rejected: 0 };
  rows.forEach((deposit) => {
    if (deposit.status === "approved") counts.completed += 1;
    else if (deposit.status === "pending") counts.pending += 1;
    else if (deposit.status === "rejected") counts.rejected += 1;
  });
  return counts;
}

function fundFilteredRows() {
  const term = stateFunds.search.trim().toLowerCase();
  return (stateFunds.history || [])
    .slice()
    .sort((a, b) => Number(b.id) - Number(a.id))
    .filter((deposit) => {
      if (stateFunds.filter === "completed" && deposit.status !== "approved") return false;
      if (stateFunds.filter === "pending" && deposit.status !== "pending") return false;
      if (stateFunds.filter === "rejected" && deposit.status !== "rejected") return false;
      if (!term) return true;
      return (String(deposit.public_id || "") + " " + String(deposit.method || ""))
        .toLowerCase()
        .includes(term);
    });
}

function paintFundHistory() {
  const host = $("fundHistoryPanel");
  if (!host) return;
  if (stateFunds.historyError) {
    host.innerHTML = fundErrorCard("We could not load your payments.", "fundRetryHistory");
    const retry = $("fundRetryHistory");
    if (retry) {
      retry.addEventListener("click", () => {
        stateFunds.history = null;
        paintFundHistory();
        loadFundHistory().then(paintFundHistory);
      });
    }
    return;
  }
  if (stateFunds.history === null) {
    host.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-10 text-center text-sm text-slate-400">Loading payments…</div>';
    return;
  }
  host.innerHTML =
    '<section class="overflow-hidden rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    '<div class="flex flex-col gap-3 border-b border-slate-100 p-4 sm:flex-row sm:items-center">' +
    '<div id="fundFilters" class="flex flex-wrap gap-1.5"></div>' +
    '<input id="fundSearch" type="search" value="' + escapeHtml(stateFunds.search) + '" placeholder="Search payment ID or method…" class="w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2 text-xs outline-none focus:border-blue-300 sm:ml-auto sm:w-64">' +
    "</div>" +
    '<div id="fundHistoryRows"></div>' +
    "</section>";
  paintFundFilterPills();
  paintFundHistoryRows();
}

function paintFundFilterPills() {
  const host = $("fundFilters");
  if (!host) return;
  const counts = fundFilterCounts();
  host.innerHTML = FUND_FILTERS.map((filter) => {
    const active = stateFunds.filter === filter.key;
    return '<button type="button" data-fund-filter="' + filter.key +
      '" class="rounded-full px-3 py-1.5 text-xs font-semibold transition ' +
      (active ? "bg-blue-600 text-white" : "bg-slate-100 text-slate-600 hover:bg-slate-200") + '">' +
      escapeHtml(filter.label) + ' <span class="opacity-70">' + whole(counts[filter.key] || 0) + "</span></button>";
  }).join("");
}

function fundDepositMethod(deposit) {
  const known = (stateFunds.methods || []).find((method) => method.code === deposit.method_code);
  return {
    icon: (known && known.icon) || "fa-solid fa-wallet",
    name: deposit.method || (known && known.name) || "—"
  };
}

function fundHistoryRowsHtml() {
  const rows = fundFilteredRows();
  if (!rows.length) {
    return '<p class="p-12 text-center text-sm text-slate-500">No payments found.</p>';
  }
  const tableRows = rows.map((deposit) => {
    const info = fundDepositMethod(deposit);
    const rejectedNote = deposit.status === "rejected" && deposit.note
      ? '<span class="mt-0.5 block text-[10px] font-normal text-rose-600">' + escapeHtml(deposit.note) + "</span>"
      : "";
    return '<tr class="text-sm align-top">' +
      '<td class="px-4 py-3.5 text-xs font-bold text-slate-600">' + escapeHtml(deposit.public_id || "—") + rejectedNote + "</td>" +
      '<td class="px-4 py-3.5 text-xs text-slate-500">' + escapeHtml(fundDate(deposit.created_at)) + "</td>" +
      '<td class="px-4 py-3.5"><span class="inline-flex items-center gap-2 font-medium text-ink"><i class="' +
      escapeHtml(info.icon) + '"></i>' + escapeHtml(info.name) + "</span></td>" +
      '<td class="px-4 py-3.5 font-semibold text-ink">' + money(deposit.amount_cents) + "</td>" +
      '<td class="px-4 py-3.5 text-emerald-700">' +
      (Number(deposit.bonus_cents) > 0 ? "+" + money(deposit.bonus_cents) : "—") + "</td>" +
      '<td class="px-4 py-3.5 font-bold text-ink">' +
      (deposit.status === "approved"
        ? money(Number(deposit.amount_cents) + Number(deposit.bonus_cents || 0))
        : "—") + "</td>" +
      '<td class="px-4 py-3.5">' + fundStatusPill(deposit.status) + "</td></tr>";
  }).join("");

  const cards = rows.map((deposit) => {
    const info = fundDepositMethod(deposit);
    return '<article class="border-t border-slate-100 p-4 first:border-t-0">' +
      '<div class="flex items-center justify-between"><span class="text-xs font-bold text-slate-600">' +
      escapeHtml(deposit.public_id || "—") + "</span>" + fundStatusPill(deposit.status) + "</div>" +
      '<div class="mt-2 flex items-center justify-between gap-3">' +
      '<span class="inline-flex min-w-0 items-center gap-2 text-sm font-medium text-ink"><i class="' +
      escapeHtml(info.icon) + '"></i>' + escapeHtml(info.name) + "</span>" +
      '<b class="text-sm text-ink">' + money(deposit.amount_cents) + "</b></div>" +
      '<div class="mt-1 flex justify-between text-[11px] text-slate-500"><span>' + escapeHtml(fundDate(deposit.created_at)) + "</span>" +
      '<span class="text-emerald-700">' +
      (Number(deposit.bonus_cents) > 0 ? "+" + money(deposit.bonus_cents) + " bonus" : "") + "</span></div>" +
      (deposit.status === "rejected" && deposit.note
        ? '<p class="mt-1.5 text-[11px] text-rose-600">' + escapeHtml(deposit.note) + "</p>"
        : "") +
      "</article>";
  }).join("");

  return (
    '<table class="hidden w-full text-left sm:table">' +
    '<thead class="bg-slate-50 text-[11px] uppercase tracking-wide text-slate-500"><tr>' +
    ["Payment ID", "Date", "Method", "Paid", "Bonus", "Added to balance", "Status"]
      .map((header) => '<th class="px-4 py-3 font-semibold">' + header + "</th>").join("") +
    "</tr></thead><tbody class=\"divide-y divide-slate-100\">" + tableRows + "</tbody></table>" +
    '<div class="divide-y divide-slate-100 sm:hidden">' + cards + "</div>"
  );
}

function paintFundHistoryRows() {
  const host = $("fundHistoryRows");
  if (!host) return;
  host.innerHTML = fundHistoryRowsHtml();
}

/* ================================================ CUSTOMER ACCOUNT SECTIONS
   Support, affiliate, API, notifications, invoice and updates (task 17).
   Every user-supplied string is escaped before it is inserted into HTML. */

function csCard(title, body, footer) {
  return (
    '<section class="rounded-2xl border border-slate-200/80 bg-white shadow-sm">' +
    (title
      ? '<div class="flex flex-wrap items-center gap-2 border-b border-slate-100 px-5 py-3">' +
        '<h2 class="text-sm font-extrabold text-[#0F172A]">' + escapeHtml(title) + "</h2>" +
        (footer || "") + "</div>"
      : "") +
    '<div class="p-5">' + body + "</div></section>"
  );
}

function csDate(value) {
  return value ? formatDate(value) : "—";
}

function csEmpty(icon, title, text) {
  return (
    '<div class="flex flex-col items-center gap-2 px-6 py-10 text-center">' +
    '<span class="grid h-11 w-11 place-items-center rounded-2xl bg-slate-100 text-slate-400"><i class="' + icon + '"></i></span>' +
    '<p class="text-sm font-semibold text-slate-700">' + escapeHtml(title) + "</p>" +
    (text ? '<p class="text-xs text-slate-400">' + escapeHtml(text) + "</p>" : "") +
    "</div>"
  );
}

function csHeader(title, subtitle, extra) {
  return (
    '<header class="flex flex-wrap items-end gap-3"><div>' +
    '<h1 class="text-xl font-extrabold tracking-tight text-[#0F172A] sm:text-2xl">' + escapeHtml(title) + "</h1>" +
    '<p class="mt-1 text-sm text-slate-500">' + escapeHtml(subtitle) + "</p></div>" +
    '<div class="ml-auto flex flex-wrap items-center gap-2">' + (extra || "") + "</div></header>"
  );
}

function csError(err) {
  return '<div class="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600">' +
    escapeHtml(errorText(err)) + "</div>";
}

/* --------------------------------------------------------------- support */
const SUPPORT_STATUS_TABS = [
  { key: "all", label: "All" },
  { key: "open", label: "Open" },
  { key: "pending_staff", label: "Awaiting us" },
  { key: "pending_customer", label: "Awaiting you" },
  { key: "resolved", label: "Resolved" },
  { key: "closed", label: "Closed" }
];
const SUPPORT_CATEGORIES = [
  { value: "order", label: "Order" },
  { value: "payment", label: "Payment" },
  { value: "refill", label: "Refill" },
  { value: "api", label: "API" },
  { value: "account", label: "Account" },
  { value: "other", label: "Other" }
];
//: Mirrors SMM_TICKET_MAX_ATTACHMENTS / SMM_TICKET_MAX_ATTACHMENT_BYTES defaults.
const SUPPORT_MAX_FILES = 3;
const SUPPORT_MAX_FILE_BYTES = 2 * 1024 * 1024;
const stateSupport = { status: "all", openId: "", composing: false, tickets: [], orders: [] };

function ticketStatusPill(status) {
  const styles = {
    open: ["bg-blue-50 text-blue-700 ring-blue-200", "Open"],
    pending_staff: ["bg-amber-50 text-amber-700 ring-amber-200", "Awaiting us"],
    pending_customer: ["bg-violet-50 text-violet-700 ring-violet-200", "Awaiting you"],
    resolved: ["bg-emerald-50 text-emerald-700 ring-emerald-200", "Resolved"],
    closed: ["bg-slate-100 text-slate-600 ring-slate-200", "Closed"]
  };
  const pair = styles[String(status)] || styles.open;
  return '<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-[11px] font-semibold ring-1 ring-inset ' + pair[0] + '">' +
    '<span class="h-1.5 w-1.5 rounded-full bg-current opacity-70"></span>' + escapeHtml(pair[1]) + "</span>";
}

function supportTabs() {
  return SUPPORT_STATUS_TABS.map((tab) => {
    const active = stateSupport.status === tab.key;
    return '<button type="button" data-support-status="' + tab.key + '" class="inline-flex shrink-0 items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-semibold transition ' +
      (active ? "bg-blue-600 text-white shadow-sm" : "bg-slate-100 text-slate-600 hover:bg-slate-200") + '">' +
      escapeHtml(tab.label) + "</button>";
  }).join("");
}

function supportView() {
  const thread = !!stateSupport.openId;
  return (
    '<div class="space-y-5">' +
    csHeader(
      "Support",
      "Open a ticket, follow the thread and reply to our team.",
      thread
        ? '<button type="button" id="supportBack" class="rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50"><i class="fa-solid fa-arrow-left mr-1"></i>All tickets</button>'
        : '<button type="button" id="supportNew" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700"><i class="fa-solid fa-plus mr-1"></i>New ticket</button>'
    ) +
    (thread
      ? '<div id="supportBody"></div>'
      : '<div id="supportComposer" class="hidden"></div><div id="supportBody"></div>') +
    "</div>"
  );
}

function supportComposer(orderOptions) {
  return csCard(
    "New ticket",
    '<div class="grid gap-3 sm:grid-cols-2">' +
    '<label class="block"><span class="mb-1 block text-xs font-semibold text-slate-500">Subject</span>' +
    '<input id="ticketSubject" maxlength="120" placeholder="What can we help with?" class="' + FIELD_INPUT + '"></label>' +
    '<label class="block"><span class="mb-1 block text-xs font-semibold text-slate-500">Category</span>' +
    '<select id="ticketCategory" class="' + FIELD_INPUT + '">' +
    SUPPORT_CATEGORIES.map((item) => '<option value="' + item.value + '">' + escapeHtml(item.label) + "</option>").join("") +
    "</select></label>" +
    '<label class="block sm:col-span-2"><span class="mb-1 block text-xs font-semibold text-slate-500">Related order (optional)</span>' +
    '<select id="ticketOrder" class="' + FIELD_INPUT + '">' + orderOptions + "</select></label>" +
    '<label class="block sm:col-span-2"><span class="mb-1 block text-xs font-semibold text-slate-500">Message</span>' +
    '<textarea id="ticketBody" rows="5" maxlength="5000" placeholder="Tell us what happened…" class="' + FIELD_INPUT + '"></textarea></label>' +
    '<label class="block sm:col-span-2"><span class="mb-1 block text-xs font-semibold text-slate-500">Attachments (optional, up to ' +
    SUPPORT_MAX_FILES + " files, 2 MB each)</span>" +
    '<input id="ticketFiles" type="file" multiple class="mt-1 block w-full text-xs text-slate-500"></label>' +
    "</div>" +
    '<div id="ticketFormError" class="mt-3 hidden rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600"></div>' +
    '<div class="mt-4 flex gap-2"><button type="button" id="ticketCancel" class="rounded-xl border border-slate-200 px-4 py-2.5 text-sm font-semibold text-slate-600 hover:bg-slate-50">Cancel</button>' +
    '<button type="button" id="ticketCreate" class="flex-1 rounded-xl bg-blue-600 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Open ticket</button></div>'
  );
}

function supportListHtml() {
  if (!stateSupport.tickets.length) {
    return csCard("Your tickets", csEmpty("fa-regular fa-folder-open", "No tickets here", stateSupport.status === "all"
      ? "Open one if something needs our attention."
      : "Nothing in this state right now."));
  }
  const rows = stateSupport.tickets.map((ticket) =>
    '<button type="button" data-support-open="' + escapeHtml(ticket.public_id) + '" class="flex w-full flex-wrap items-center gap-3 border-t border-slate-100 px-5 py-3.5 text-left transition hover:bg-slate-50/70">' +
    '<span class="min-w-0 flex-1"><span class="block truncate text-sm font-semibold text-[#0F172A]">' + escapeHtml(ticket.subject) + "</span>" +
    '<span class="mt-0.5 block text-[11px] text-slate-400">' + escapeHtml(titleCase(ticket.category)) + " · #" + escapeHtml(String(ticket.public_id).slice(0, 8)) +
    " · " + escapeHtml(csDate(ticket.updated_at)) + "</span></span>" +
    ticketStatusPill(ticket.status) +
    '<i class="fa-solid fa-chevron-right text-[10px] text-slate-300"></i></button>'
  ).join("");
  return csCard("Your tickets", '<div class="-m-5">' + rows + "</div>",
    '<span class="ml-auto text-[11px] text-slate-400">' + stateSupport.tickets.length + " ticket(s)</span>");
}

async function setupSupport() {
  if (stateSupport.openId) {
    await renderSupportThread(stateSupport.openId);
    return;
  }
  const body = $("supportBody");
  const composeHost = $("supportComposer");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading tickets…</div>';

  const tab = $("supportTabsHost");
  try {
    const query = new URLSearchParams({ limit: "100" });
    if (stateSupport.status !== "all") query.set("status", stateSupport.status);
    const [tickets, ordersPage] = await Promise.all([
      api.get("/me/tickets?" + query.toString()),
      api.get("/me/orders?status=all&limit=100").catch(() => ({ orders: [] }))
    ]);
    stateSupport.tickets = Array.isArray(tickets) ? tickets : [];
    stateSupport.orders = Array.isArray(ordersPage.orders) ? ordersPage.orders : [];
  } catch (err) {
    body.innerHTML = csCard("Support", csError(err));
    return;
  }

  const orderOptions = '<option value="">No order</option>' +
    stateSupport.orders.map((order) =>
      '<option value="' + escapeHtml(order.id) + '">' + escapeHtml("#" + String(order.id).slice(0, 8) + " · " + orderServiceName(order.service_code) + " · " + order.status) + "</option>"
    ).join("");

  body.innerHTML =
    '<div class="space-y-4">' +
    '<div class="flex flex-wrap gap-2 rounded-2xl border border-slate-200/80 bg-white p-3">' + supportTabs() + "</div>" +
    supportListHtml() +
    "</div>";

  if (composeHost) {
    composeHost.className = stateSupport.composing ? "" : "hidden";
    composeHost.innerHTML = stateSupport.composing ? supportComposer(orderOptions) : "";
    if (stateSupport.composing) bindSupportComposer();
  }

  const newButton = $("supportNew");
  if (newButton) {
    newButton.addEventListener("click", () => {
      stateSupport.composing = !stateSupport.composing;
      renderView();
    });
  }
  const backButton = $("supportBack");
  if (backButton) {
    backButton.addEventListener("click", () => {
      stateSupport.openId = "";
      renderView();
    });
  }
  document.querySelectorAll("[data-support-status]").forEach((button) => {
    button.addEventListener("click", () => {
      stateSupport.status = button.dataset.supportStatus;
      renderView();
    });
  });
  document.querySelectorAll("[data-support-open]").forEach((button) => {
    button.addEventListener("click", () => {
      stateSupport.openId = button.dataset.supportOpen;
      stateSupport.composing = false;
      renderView();
    });
  });
}

function ticketAttachmentLinks(attachments) {
  return (attachments || []).map((file) =>
    '<a href="' + escapeHtml(file.url) + '" target="_blank" rel="noopener" class="inline-flex items-center gap-1 rounded-lg bg-slate-100 px-2 py-1 text-[10px] font-semibold text-slate-600 hover:bg-slate-200">' +
    '<i class="fa-solid fa-paperclip"></i>' + escapeHtml(file.original_name) + "</a>"
  ).join(" ");
}

async function renderSupportThread(publicId) {
  const body = $("supportBody");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading the thread…</div>';
  let ticket;
  try {
    ticket = await api.get("/me/tickets/" + encodeURIComponent(publicId));
  } catch (err) {
    body.innerHTML = csCard("Ticket", csError(err));
    return;
  }
  const replies = (ticket.replies || []).map((reply) =>
    '<div class="rounded-2xl border border-slate-200 p-4 ' + (reply.is_staff ? "bg-blue-50/40" : "bg-white") + '">' +
    '<div class="flex items-center gap-2"><span class="text-xs font-bold text-ink">' + escapeHtml(reply.author.username) + "</span>" +
    (reply.is_staff ? '<span class="rounded-full bg-blue-600 px-1.5 py-0.5 text-[9px] font-bold uppercase text-white">support</span>' : "") +
    '<span class="ml-auto text-[10px] text-slate-400">' + escapeHtml(csDate(reply.created_at)) + "</span></div>" +
    '<p class="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-slate-600">' + escapeHtml(reply.body) + "</p>" +
    ((reply.attachments || []).length ? '<div class="mt-2 flex flex-wrap gap-1.5">' + ticketAttachmentLinks(reply.attachments) + "</div>" : "") +
    "</div>"
  ).join("");

  const closed = ticket.status === "closed";
  body.innerHTML =
    '<div class="space-y-4">' +
    csCard(
      ticket.subject,
      '<div class="flex flex-wrap items-center gap-2">' + ticketStatusPill(ticket.status) +
      '<span class="text-[11px] text-slate-400">' + escapeHtml(titleCase(ticket.category)) + " · " + escapeHtml(csDate(ticket.created_at)) +
      (ticket.order_public_id ? " · order #" + escapeHtml(String(ticket.order_public_id).slice(0, 8)) : "") + "</span></div>" +
      '<div class="mt-4 space-y-3">' + (replies || csEmpty("fa-regular fa-comments", "No replies yet")) + "</div>",
      '<span class="ml-auto">' + (closed ? "" : '<button type="button" id="ticketClose" class="rounded-xl border border-slate-200 bg-white px-3 py-1.5 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Close ticket</button>') + "</span>"
    ) +
    (closed
      ? ""
      : csCard(
        "Reply",
        '<textarea id="ticketReply" rows="4" maxlength="5000" placeholder="Write your reply…" class="' + FIELD_INPUT + '"></textarea>' +
        '<label class="mt-3 block text-xs font-semibold text-slate-500">Attachments (up to ' + SUPPORT_MAX_FILES + " files, 2 MB each)" +
        '<input id="ticketReplyFiles" type="file" multiple class="mt-1 block w-full text-xs text-slate-500"></label>' +
        '<div id="ticketReplyError" class="mt-3 hidden rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600"></div>' +
        '<button type="button" id="ticketReplySend" class="mt-3 w-full rounded-xl bg-blue-600 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Send reply</button>'
      )) +
    "</div>";

  const backButton = $("supportBack");
  if (backButton) {
    backButton.addEventListener("click", () => {
      stateSupport.openId = "";
      renderView();
    });
  }
  const closeButton = $("ticketClose");
  if (closeButton) {
    closeButton.addEventListener("click", async () => {
      if (!window.confirm("Close this ticket?")) return;
      try {
        await api.post("/me/tickets/" + encodeURIComponent(ticket.public_id) + "/close");
        toast("Ticket closed.", "success");
        await refreshSupportBadge();
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
      }
    });
  }
  const send = $("ticketReplySend");
  if (send) {
    send.addEventListener("click", async () => {
      const errorBox = $("ticketReplyError");
      const text = String(($("ticketReply") || {}).value || "").trim();
      const files = ($("ticketReplyFiles") && $("ticketReplyFiles").files) || [];
      if (errorBox) errorBox.classList.add("hidden");
      if (text.length < 5) {
        if (errorBox) {
          errorBox.textContent = "Write at least 5 characters.";
          errorBox.classList.remove("hidden");
        }
        return;
      }
      const form = new FormData();
      form.append("body", text);
      if (files.length > SUPPORT_MAX_FILES) {
        if (errorBox) {
          errorBox.textContent = "At most " + SUPPORT_MAX_FILES + " attachments.";
          errorBox.classList.remove("hidden");
        }
        return;
      }
      for (const file of Array.from(files)) {
        if (file.size > SUPPORT_MAX_FILE_BYTES) {
          if (errorBox) {
            errorBox.textContent = file.name + " is larger than 2 MB.";
            errorBox.classList.remove("hidden");
          }
          return;
        }
        form.append("files", file);
      }
      send.disabled = true;
      try {
        await api.upload("/me/tickets/" + encodeURIComponent(ticket.public_id) + "/reply", form);
        toast("Reply sent.", "success");
        await refreshSupportBadge();
        renderView();
      } catch (err) {
        if (errorBox) {
          errorBox.textContent = errorText(err);
          errorBox.classList.remove("hidden");
        }
      } finally {
        send.disabled = false;
      }
    });
  }
}

function bindSupportComposer() {
  const cancel = $("ticketCancel");
  if (cancel) {
    cancel.addEventListener("click", () => {
      stateSupport.composing = false;
      renderView();
    });
  }
  const create = $("ticketCreate");
  if (!create) return;
  create.addEventListener("click", async () => {
    const errorBox = $("ticketFormError");
    const showError = (message) => {
      if (!errorBox) return;
      errorBox.textContent = message;
      errorBox.classList.remove("hidden");
    };
    if (errorBox) errorBox.classList.add("hidden");
    const subject = String(($("ticketSubject") || {}).value || "").trim();
    const category = String(($("ticketCategory") || {}).value || "other");
    const body = String(($("ticketBody") || {}).value || "").trim();
    const orderId = String(($("ticketOrder") || {}).value || "");
    const files = ($("ticketFiles") && $("ticketFiles").files) || [];
    if (subject.length < 3) return showError("Subject needs at least 3 characters.");
    if (body.length < 5) return showError("Message needs at least 5 characters.");
    if (files.length > SUPPORT_MAX_FILES) return showError("At most " + SUPPORT_MAX_FILES + " attachments.");
    for (const file of Array.from(files)) {
      if (file.size > SUPPORT_MAX_FILE_BYTES) return showError(file.name + " is larger than 2 MB.");
    }
    create.disabled = true;
    try {
      const ticket = await api.post("/me/tickets", {
        subject: subject,
        category: category,
        body: body,
        order_public_id: orderId || null
      });
      if (files.length) {
        const form = new FormData();
        form.append("body", "Files attached to this ticket.");
        for (const file of Array.from(files)) form.append("files", file);
        try {
          await api.upload("/me/tickets/" + encodeURIComponent(ticket.public_id) + "/reply", form);
        } catch (err) {
          toast("Ticket opened, but the attachments failed: " + errorText(err), "error");
        }
      }
      stateSupport.composing = false;
      stateSupport.openId = ticket.public_id;
      toast("Ticket opened.", "success");
      await refreshSupportBadge();
      renderView();
    } catch (err) {
      showError(errorText(err));
    } finally {
      create.disabled = false;
    }
  });
}

async function refreshSupportBadge() {
  const badge = $("supportBadge");
  if (!badge) return;
  try {
    const waiting = await api.get("/me/tickets?status=pending_customer&limit=500");
    const count = Array.isArray(waiting) ? waiting.length : 0;
    badge.textContent = count + (count === 1 ? " Message" : " Messages");
    badge.classList.toggle("hidden", count === 0);
  } catch (err) {
    badge.classList.add("hidden");
  }
}

/* ------------------------------------------------------------- affiliate */
//: SMM_REFERRAL_MIN_PAYOUT_CENTS default; the backend is still authoritative
//: and its 409 message (with the configured minimum) is shown on failure.
const REFERRAL_MIN_PAYOUT_CENTS = 1000;

function affiliateView() {
  return (
    '<div class="space-y-5">' +
    csHeader("Affiliate Program", "Share your link, earn a commission on every order and withdraw to your wallet.") +
    '<div id="affiliateBody" class="space-y-4"></div></div>'
  );
}

async function setupAffiliate() {
  const body = $("affiliateBody");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading your referrals…</div>';
  let data;
  try {
    data = await api.get("/me/referrals");
  } catch (err) {
    body.innerHTML = csCard("Affiliate Program", csError(err));
    return;
  }
  const totals = data.totals || {};
  const available = Number(totals.available_cents || 0);
  const shareUrl = new URL(data.share_link, location.href).href;
  const enough = available >= REFERRAL_MIN_PAYOUT_CENTS;
  const commissionRows = (data.commissions || []).map((commission) =>
    '<tr class="border-t border-slate-100">' +
    '<td class="px-4 py-3 text-xs text-slate-500">' + escapeHtml(csDate(commission.created_at)) + "</td>" +
    '<td class="px-4 py-3 text-xs font-semibold text-ink">' + escapeHtml(commission.referred_username || "—") + "</td>" +
    '<td class="px-4 py-3 font-mono text-[11px] text-slate-500">' + escapeHtml(commission.order_id ? "#" + String(commission.order_id).slice(0, 8) : "—") + "</td>" +
    '<td class="px-4 py-3 text-sm font-bold text-emerald-600">' + money(commission.amount_cents) + "</td>" +
    '<td class="px-4 py-3">' + statusPill(commission.status === "available" ? "completed" : commission.status === "held" ? "pending" : commission.status === "paid" ? "completed" : "cancelled") +
    '<span class="ml-2 text-[10px] text-slate-400">' + escapeHtml(titleCase(commission.status)) + "</span></td>" +
    '<td class="px-4 py-3 text-[11px] text-slate-400">' + escapeHtml(csDate(commission.paid_at)) + "</td></tr>"
  ).join("");

  body.innerHTML =
    csCard(
      "Your referral link",
      '<div class="flex flex-col gap-2 sm:flex-row">' +
      '<input id="referralLink" readonly value="' + escapeHtml(shareUrl) + '" class="' + FIELD_INPUT + ' font-mono text-xs">' +
      '<button type="button" id="referralCopy" class="rounded-xl bg-blue-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-blue-700"><i class="fa-regular fa-copy mr-1"></i>Copy</button>' +
      "</div>" +
      '<p class="mt-2 text-[11px] text-slate-400">Code ' + escapeHtml(data.referral_code) + " · new customers get tracked to you automatically.</p>"
    ) +
    '<div class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-sm"><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Referred users</div>' +
    '<div class="mt-1.5 text-xl font-extrabold text-ink">' + whole(data.referred_users) + "</div></div>" +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-sm"><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Held</div>' +
    '<div class="mt-1.5 text-xl font-extrabold text-ink">' + money(totals.held_cents) + '</div><div class="text-[11px] text-slate-400">clears after the hold period</div></div>' +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-sm"><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Available</div>' +
    '<div class="mt-1.5 text-xl font-extrabold text-emerald-600">' + money(available) + "</div></div>" +
    '<div class="rounded-2xl border border-slate-200/80 bg-white p-4 shadow-sm"><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Paid</div>' +
    '<div class="mt-1.5 text-xl font-extrabold text-ink">' + money(totals.paid_cents) + "</div></div>" +
    "</div>" +
    csCard(
      "Withdraw",
      '<div class="flex flex-wrap items-center gap-3">' +
      '<div class="min-w-0 flex-1"><div class="text-sm font-semibold text-ink">Available ' + money(available) + "</div>" +
      '<div class="text-[11px] text-slate-400">Minimum withdrawal ' + money(REFERRAL_MIN_PAYOUT_CENTS) + " · paid straight into your wallet.</div></div>" +
      '<button type="button" id="referralWithdraw" ' + (enough ? "" : "disabled ") +
      'class="rounded-xl bg-emerald-500 px-5 py-2.5 text-sm font-bold text-white hover:bg-emerald-600 disabled:cursor-not-allowed disabled:bg-slate-300">Withdraw to wallet</button>' +
      "</div>",
      ""
    ) +
    csCard("Commissions",
      commissionRows
        ? '<div class="-m-5 overflow-x-auto"><table class="w-full min-w-[720px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
          '<th class="px-4 py-2.5 font-semibold">Date</th><th class="px-4 py-2.5 font-semibold">Referred user</th>' +
          '<th class="px-4 py-2.5 font-semibold">Order</th><th class="px-4 py-2.5 font-semibold">Amount</th>' +
          '<th class="px-4 py-2.5 font-semibold">Status</th><th class="px-4 py-2.5 font-semibold">Paid</th></tr></thead><tbody>' +
          commissionRows + "</tbody></table></div>"
        : csEmpty("fa-solid fa-gift", "No commissions yet", "Share your link to earn on your referrals' orders."));

  const copyButton = $("referralCopy");
  if (copyButton) {
    copyButton.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(shareUrl);
        toast("Referral link copied.", "success");
      } catch (err) {
        const field = $("referralLink");
        if (field) {
          field.select();
          toast("Press Ctrl+C to copy the selected link.", "info");
        }
      }
    });
  }
  const withdraw = $("referralWithdraw");
  if (withdraw) {
    withdraw.addEventListener("click", async () => {
      withdraw.disabled = true;
      try {
        const result = await api.post("/me/referrals/withdraw");
        toast("Moved " + money(result.amount_cents || result.net_cents || available) + " to your wallet.", "success");
        await loadWalletData().catch(() => {});
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
        withdraw.disabled = false;
      }
    });
  }
}

/* ------------------------------------------------------------ shared field */
const FIELD_INPUT = "mt-1 w-full rounded-xl border border-slate-200 bg-slate-50/60 px-3 py-2.5 text-sm text-slate-700 outline-none placeholder:text-slate-400 focus:border-blue-300 focus:bg-white focus:ring-4 focus:ring-blue-50";

/* ------------------------------------------------------------------- API */
const stateApiSection = { createdKey: "", createdPrefix: "", test: null };

function apiSectionView() {
  return (
    '<div class="space-y-5">' +
    csHeader("API", "Create reseller API keys, test a connection and read the API documentation.") +
    '<div id="apiBody" class="space-y-4"></div></div>'
  );
}

function apiKeyRows(keys) {
  if (!keys.length) return csEmpty("fa-solid fa-key", "No API keys yet", "Create one to place orders through the reseller API.");
  const rows = keys.map((key) =>
    '<tr class="border-t border-slate-100">' +
    '<td class="px-4 py-3 font-mono text-xs text-slate-600">' + escapeHtml(key.prefix) + "…</td>" +
    '<td class="px-4 py-3 text-xs font-semibold text-ink">' + escapeHtml(key.name || "—") + "</td>" +
    '<td class="px-4 py-3">' + (key.status === "active"
      ? '<span class="inline-flex rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-bold uppercase text-emerald-700">Active</span>'
      : '<span class="inline-flex rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-bold uppercase text-slate-500">Revoked</span>') + "</td>" +
    '<td class="px-4 py-3 text-[11px] text-slate-500">' + escapeHtml(csDate(key.created_at)) + "</td>" +
    '<td class="px-4 py-3 text-[11px] text-slate-500">' + (key.last_used_at ? escapeHtml(csDate(key.last_used_at)) : "never") + "</td>" +
    '<td class="px-4 py-3 text-xs font-semibold text-ink">' + whole(key.orders_count) + "</td>" +
    '<td class="px-4 py-3 text-xs font-bold text-amber-600">' + money(key.spend_cents) + "</td>" +
    '<td class="px-4 py-3">' + (key.status === "active"
      ? '<button type="button" data-api-revoke="' + key.id + '" data-prefix="' + escapeHtml(key.prefix) + '" class="rounded-lg border border-rose-200 px-2.5 py-1 text-[11px] font-bold text-rose-600 hover:bg-rose-50">Revoke</button>'
      : "") + "</td></tr>"
  ).join("");
  return '<div class="-m-5 overflow-x-auto"><table class="w-full min-w-[860px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
    '<th class="px-4 py-2.5 font-semibold">Prefix</th><th class="px-4 py-2.5 font-semibold">Name</th>' +
    '<th class="px-4 py-2.5 font-semibold">Status</th><th class="px-4 py-2.5 font-semibold">Created</th>' +
    '<th class="px-4 py-2.5 font-semibold">Last used</th><th class="px-4 py-2.5 font-semibold">Orders</th>' +
    '<th class="px-4 py-2.5 font-semibold">Spend</th><th class="px-4 py-2.5 font-semibold"></th></tr></thead><tbody>' +
    rows + "</tbody></table></div>";
}

function apiDocsHtml(docs) {
  if (!docs) return csEmpty("fa-solid fa-book", "No documentation available");
  const actions = (docs.actions || []).map((entry) => {
    const parameterRows = (entry.parameters || []).map((parameter) =>
      '<tr class="border-t border-slate-100"><td class="px-2 py-1.5 font-mono text-[11px] text-slate-600">' + escapeHtml(parameter.name) + "</td>" +
      '<td class="px-2 py-1.5 text-[11px] ' + (parameter.required ? "font-bold text-rose-600" : "text-slate-400") + '">' + (parameter.required ? "yes" : "no") + "</td>" +
      '<td class="px-2 py-1.5 text-[11px] text-slate-500">' + escapeHtml(parameter.description) + "</td></tr>"
    ).join("");
    const parameterTable = parameterRows
      ? '<div class="mt-3 overflow-x-auto"><table class="w-full min-w-[520px] text-left"><thead class="text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
        '<th class="px-2 py-1.5 font-semibold">Parameter</th><th class="px-2 py-1.5 font-semibold">Required</th><th class="px-2 py-1.5 font-semibold">Description</th></tr></thead><tbody>' +
        parameterRows + "</tbody></table></div>"
      : "";
    return (
      '<details class="rounded-xl border border-slate-200 p-3">' +
      '<summary class="flex cursor-pointer flex-wrap items-center gap-2 text-sm font-bold text-ink">' +
      '<i class="fa-solid fa-chevron-right text-[10px] text-slate-400"></i>' + escapeHtml(entry.action) +
      '<span class="text-[11px] font-normal text-slate-400">' + escapeHtml(entry.description) + "</span></summary>" +
      parameterTable +
      '<div class="mt-3 grid gap-2 lg:grid-cols-2">' +
      '<div><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Example request</div>' +
      '<pre class="mt-1 max-h-56 overflow-auto whitespace-pre-wrap rounded-xl bg-slate-900 p-3 text-[10px] leading-relaxed text-emerald-200">' +
      escapeHtml(JSON.stringify(entry.example_request, null, 2)) + "</pre></div>" +
      '<div><div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">Example response</div>' +
      '<pre class="mt-1 max-h-56 overflow-auto whitespace-pre-wrap rounded-xl bg-slate-50 p-3 text-[10px] leading-relaxed text-slate-600">' +
      escapeHtml(JSON.stringify(entry.example_response, null, 2)) + "</pre></div></div>" +
      "</details>"
    );
  }).join("");
  return (
    '<div class="space-y-3">' +
    '<div class="rounded-xl border border-slate-200 bg-slate-50/70 p-3">' +
    '<div class="flex flex-wrap items-center gap-2"><span class="rounded-lg bg-slate-900 px-2 py-1 text-[10px] font-bold uppercase text-white">' + escapeHtml(docs.method) + "</span>" +
    '<code class="break-all font-mono text-xs text-slate-700">' + escapeHtml(docs.url) + "</code></div>" +
    '<p class="mt-2 text-[11px] leading-relaxed text-slate-500">' + escapeHtml(docs.authentication) + " Content types: " +
    escapeHtml((docs.content_types || []).join(", ")) + ". Currency: " + escapeHtml(docs.currency) + ".</p></div>" +
    actions + "</div>"
  );
}

async function setupApiSection() {
  const body = $("apiBody");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading your API section…</div>';
  let keys = [];
  let docs = null;
  try {
    const results = await Promise.all([api.get("/api-section/keys"), api.get("/api-section/docs")]);
    keys = results[0] || [];
    docs = results[1];
  } catch (err) {
    body.innerHTML = csCard("API", csError(err));
    return;
  }

  const created = stateApiSection.createdKey
    ? '<div class="mt-3 rounded-xl border border-amber-200 bg-amber-50 p-3">' +
      '<div class="text-[11px] font-bold uppercase tracking-wide text-amber-700">Copy this key now — it is shown once</div>' +
      '<div class="mt-2 flex flex-col gap-2 sm:flex-row">' +
      '<input id="apiCreatedKey" readonly value="' + escapeHtml(stateApiSection.createdKey) + '" class="' + FIELD_INPUT + ' font-mono text-xs">' +
      '<button type="button" id="apiCopyCreated" class="rounded-xl bg-amber-500 px-4 py-2.5 text-sm font-bold text-white hover:bg-amber-600">Copy</button>' +
      "</div></div>"
    : "";

  const testBox = stateApiSection.test && stateApiSection.test.ok
    ? '<div class="mt-3 rounded-xl border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-semibold text-emerald-700">Connection OK · key ' +
      escapeHtml(stateApiSection.test.key_prefix || "") + " · balance " + escapeHtml(stateApiSection.test.balance || "0.00") + " " +
      escapeHtml(stateApiSection.test.currency || "USD") + "</div>"
    : (stateApiSection.test
      ? '<div class="mt-3 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-600">' +
        escapeHtml(stateApiSection.test.error || "The test failed.") + "</div>"
      : "");

  body.innerHTML =
    csCard("Create a key",
      '<div class="flex flex-col gap-2 sm:flex-row sm:items-end">' +
      '<label class="min-w-0 flex-1"><span class="mb-1 block text-xs font-semibold text-slate-500">Name</span>' +
      '<input id="apiKeyName" maxlength="100" placeholder="e.g. my shop integration" class="' + FIELD_INPUT + '"></label>' +
      '<button type="button" id="apiKeyCreate" class="rounded-xl bg-blue-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Create key</button>' +
      "</div>" +
      '<p class="mt-2 text-[11px] text-slate-400">Up to five active keys. The secret is shown once and only its hash is stored.</p>' +
      created) +
    csCard("Your keys", apiKeyRows(keys),
      '<span class="ml-auto text-[11px] text-slate-400">' + keys.length + " key(s)</span>") +
    csCard("Test connection",
      '<label class="block"><span class="mb-1 block text-xs font-semibold text-slate-500">Paste an API key</span>' +
      '<input id="apiTestKey" class="' + FIELD_INPUT + ' font-mono text-xs" placeholder="smm_…"></label>' +
      '<button type="button" id="apiTestRun" class="mt-3 rounded-xl bg-slate-900 px-4 py-2.5 text-sm font-bold text-white hover:bg-slate-800">Test connection</button>' +
      testBox) +
    csCard("Documentation", apiDocsHtml(docs));

  const create = $("apiKeyCreate");
  if (create) {
    create.addEventListener("click", async () => {
      const name = String(($("apiKeyName") || {}).value || "").trim();
      if (!name) {
        toast("Give the key a name first.", "error");
        return;
      }
      create.disabled = true;
      try {
        const result = await api.post("/api-section/keys/generate", { name: name });
        stateApiSection.createdKey = result.key;
        stateApiSection.createdPrefix = result.prefix;
        toast("API key created. Copy it now.", "success");
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
      } finally {
        create.disabled = false;
      }
    });
  }
  const copyCreated = $("apiCopyCreated");
  if (copyCreated) {
    copyCreated.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(stateApiSection.createdKey);
        toast("API key copied.", "success");
      } catch (err) {
        const field = $("apiCreatedKey");
        if (field) {
          field.select();
          toast("Press Ctrl+C to copy the selected key.", "info");
        }
      }
    });
  }
  document.querySelectorAll("[data-api-revoke]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!window.confirm("Revoke the key starting with " + button.dataset.prefix + "? This cannot be undone.")) return;
      try {
        await api.post("/api-section/keys/" + button.dataset.apiRevoke + "/revoke");
        toast("API key revoked.", "success");
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
      }
    });
  });
  const testRun = $("apiTestRun");
  if (testRun) {
    testRun.addEventListener("click", async () => {
      const key = String(($("apiTestKey") || {}).value || "").trim();
      if (!key) {
        toast("Paste a key to test.", "error");
        return;
      }
      testRun.disabled = true;
      try {
        stateApiSection.test = await api.post("/api-section/test", { key: key });
      } catch (err) {
        stateApiSection.test = { ok: false, error: errorText(err) };
      } finally {
        testRun.disabled = false;
      }
      renderView();
    });
  }
}

/* ----------------------------------------------------------- notifications */
const NOTIFICATION_EVENT_OPTIONS = [
  "order.completed", "order.partial", "order.cancelled", "order.failed",
  "ticket.staff_reply", "deposit.approved", "deposit.rejected", "balance.low",
  "provider.low_balance", "order.stuck"
];
const NOTIFICATION_PREFS = [
  { key: "email_order_updates", title: "Order updates", text: "E-mail me when an order completes, partially delivers, fails or is cancelled." },
  { key: "email_ticket_replies", title: "Support replies", text: "E-mail me when support answers one of my tickets." },
  { key: "email_low_balance", title: "Low balance alerts", text: "Warn me when my wallet runs low so a delivery is not interrupted." }
];
const stateSettings = { prefs: null, webhooks: [], createdSecret: "", createdUrl: "" };

function settingsView() {
  return (
    '<div class="space-y-5">' +
    csHeader("Notifications", "Choose which e-mails you receive and where webhooks are delivered.") +
    '<div id="settingsBody" class="space-y-4"></div></div>'
  );
}

function settingsPrefsHtml(prefs) {
  return NOTIFICATION_PREFS.map((item) =>
    '<label class="flex cursor-pointer items-start gap-3 border-t border-slate-100 px-5 py-3.5 first:border-t-0">' +
    '<input type="checkbox" data-pref="' + item.key + '"' + (prefs[item.key] ? " checked" : "") +
    ' class="mt-0.5 h-4 w-4 rounded border-slate-300 text-blue-600">' +
    '<span class="min-w-0"><span class="block text-sm font-semibold text-ink">' + escapeHtml(item.title) + "</span>" +
    '<span class="block text-[11px] text-slate-400">' + escapeHtml(item.text) + "</span></span></label>"
  ).join("");
}

function settingsWebhooksHtml(webhooks) {
  if (!webhooks.length) return csEmpty("fa-solid fa-plug", "No webhooks yet", "Add one to receive signed event notifications.");
  return webhooks.map((webhook) =>
    '<div class="border-t border-slate-100 px-5 py-3.5 first:border-t-0">' +
    '<div class="flex flex-wrap items-center gap-2">' +
    '<span class="min-w-0 flex-1 break-all font-mono text-xs text-slate-700">' + escapeHtml(webhook.url) + "</span>" +
    (webhook.enabled
      ? '<span class="inline-flex rounded-full bg-emerald-50 px-2 py-0.5 text-[10px] font-bold uppercase text-emerald-700">Enabled</span>'
      : '<span class="inline-flex rounded-full bg-slate-100 px-2 py-0.5 text-[10px] font-bold uppercase text-slate-500">Disabled</span>') +
    "</div>" +
    '<div class="mt-1 flex flex-wrap gap-1">' + (webhook.events || []).map((event) =>
      '<span class="rounded-md bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-500">' + escapeHtml(event) + "</span>").join("") + "</div>" +
    '<div class="mt-2 flex flex-wrap items-center gap-2">' +
    '<span class="text-[10px] text-slate-400">added ' + escapeHtml(csDate(webhook.created_at)) + "</span>" +
    '<span class="ml-auto flex gap-1.5">' +
    (webhook.enabled
      ? '<button type="button" data-webhook-test="' + webhook.id + '" class="rounded-lg border border-slate-200 px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50">Send test</button>' +
        '<button type="button" data-webhook-disable="' + webhook.id + '" class="rounded-lg border border-rose-200 px-2.5 py-1 text-[11px] font-bold text-rose-600 hover:bg-rose-50">Disable</button>'
      : "") +
    "</span></div></div>"
  ).join("");
}

async function setupSettings() {
  const body = $("settingsBody");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading notification settings…</div>';
  try {
    const results = await Promise.all([api.get("/me/notification-prefs"), api.get("/me/webhooks")]);
    stateSettings.prefs = results[0] || {};
    stateSettings.webhooks = Array.isArray(results[1]) ? results[1] : [];
  } catch (err) {
    body.innerHTML = csCard("Notifications", csError(err));
    return;
  }

  const secretBox = stateSettings.createdSecret
    ? '<div class="mt-3 rounded-xl border border-amber-200 bg-amber-50 p-3">' +
      '<div class="text-[11px] font-bold uppercase tracking-wide text-amber-700">Signing secret — shown once</div>' +
      '<div class="mt-2 flex flex-col gap-2 sm:flex-row">' +
      '<input id="webhookSecret" readonly value="' + escapeHtml(stateSettings.createdSecret) + '" class="' + FIELD_INPUT + ' font-mono text-xs">' +
      '<button type="button" id="webhookSecretCopy" class="rounded-xl bg-amber-500 px-4 py-2.5 text-sm font-bold text-white hover:bg-amber-600">Copy</button>' +
      "</div><p class=\"mt-1 text-[11px] text-amber-700\">Use it to verify the X-Signature header on " +
      escapeHtml(stateSettings.createdUrl) + ".</p></div>"
    : "";

  const eventChecks = NOTIFICATION_EVENT_OPTIONS.map((event) =>
    '<label class="flex items-center gap-2 rounded-lg border border-slate-200 px-2.5 py-1.5 text-[11px] font-semibold text-slate-600">' +
    '<input type="checkbox" data-webhook-event="' + escapeHtml(event) + '"' + (event === "order.completed" ? " checked" : "") +
    ' class="h-3.5 w-3.5 rounded border-slate-300 text-blue-600">' + escapeHtml(event) + "</label>"
  ).join("");

  body.innerHTML =
    csCard("E-mail notifications", '<div class="-m-5">' + settingsPrefsHtml(stateSettings.prefs) + "</div>") +
    csCard("Webhooks",
      '<div class="-m-5">' + settingsWebhooksHtml(stateSettings.webhooks) + "</div>" +
      '<div class="mt-4 rounded-xl border border-slate-200 p-3">' +
      '<div class="text-[10px] font-bold uppercase tracking-wide text-slate-400">New webhook</div>' +
      '<label class="mt-2 block"><span class="mb-1 block text-xs font-semibold text-slate-500">URL (https)</span>' +
      '<input id="webhookUrl" class="' + FIELD_INPUT + '" placeholder="https://example.com/hooks/smm"></label>' +
      '<div class="mt-2 flex flex-wrap gap-1.5">' + eventChecks + "</div>" +
      '<button type="button" id="webhookCreate" class="mt-3 rounded-xl bg-blue-600 px-4 py-2.5 text-sm font-bold text-white hover:bg-blue-700">Add webhook</button>' +
      secretBox + "</div>") ;

  document.querySelectorAll("[data-pref]").forEach((checkbox) => {
    checkbox.addEventListener("change", async () => {
      const next = {};
      NOTIFICATION_PREFS.forEach((item) => {
        const node = document.querySelector('[data-pref="' + item.key + '"]');
        next[item.key] = !!(node && node.checked);
      });
      try {
        stateSettings.prefs = await api.put("/me/notification-prefs", next);
        toast("Preferences saved.", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
    });
  });

  const create = $("webhookCreate");
  if (create) {
    create.addEventListener("click", async () => {
      const url = String(($("webhookUrl") || {}).value || "").trim();
      const events = Array.from(document.querySelectorAll("[data-webhook-event]"))
        .filter((node) => node.checked)
        .map((node) => node.dataset.webhookEvent);
      if (!url) {
        toast("Enter the webhook URL.", "error");
        return;
      }
      if (!events.length) {
        toast("Pick at least one event.", "error");
        return;
      }
      create.disabled = true;
      try {
        const result = await api.post("/me/webhooks", { url: url, events: events });
        stateSettings.createdSecret = result.secret || "";
        stateSettings.createdUrl = result.url || url;
        toast("Webhook added. Copy the signing secret now.", "success");
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
      } finally {
        create.disabled = false;
      }
    });
  }
  const secretCopy = $("webhookSecretCopy");
  if (secretCopy) {
    secretCopy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(stateSettings.createdSecret);
        toast("Secret copied.", "success");
      } catch (err) {
        const field = $("webhookSecret");
        if (field) {
          field.select();
          toast("Press Ctrl+C to copy the selected secret.", "info");
        }
      }
    });
  }
  document.querySelectorAll("[data-webhook-test]").forEach((button) => {
    button.addEventListener("click", async () => {
      try {
        const result = await api.post("/me/webhooks/" + button.dataset.webhookTest + "/test");
        toast("Test event queued (notification " + result.notification_id + ").", "success");
      } catch (err) {
        toast(errorText(err), "error");
      }
    });
  });
  document.querySelectorAll("[data-webhook-disable]").forEach((button) => {
    button.addEventListener("click", async () => {
      if (!window.confirm("Disable this webhook? It can be re-enabled only by adding it again.")) return;
      try {
        await api.post("/me/webhooks/" + button.dataset.webhookDisable + "/disable");
        toast("Webhook disabled.", "success");
        renderView();
      } catch (err) {
        toast(errorText(err), "error");
      }
    });
  });
}

/* --------------------------------------------------------------- invoice */
function invoiceView() {
  return (
    '<div class="space-y-5">' +
    csHeader("Invoice", "Your deposit transactions grouped by month.", '<span id="invoiceDownloadHost"></span>') +
    '<div id="invoiceBody" class="space-y-4"></div></div>'
  );
}

function csvCell(value) {
  const text = value == null ? "" : String(value);
  return /^[=+\-@]/.test(text) ? "'" + text : text;
}

function depositCsv(transactions) {
  const header = ["date", "kind", "amount_usd", "balance_after_usd", "note"];
  const lines = [header.join(",")];
  transactions.forEach((tx) => {
    lines.push([
      csvCell(tx.created_at),
      csvCell(tx.kind),
      csvCell((Number(tx.amount_cents) / 100).toFixed(2)),
      csvCell((Number(tx.balance_after_cents) / 100).toFixed(2)),
      csvCell(tx.note || "")
    ].map((cell) => '"' + String(cell).replace(/"/g, '""') + '"').join(","));
  });
  return lines.join("\r\n");
}

async function setupInvoice() {
  const body = $("invoiceBody");
  if (!body) return;
  body.innerHTML = '<div class="rounded-2xl border border-slate-200 bg-white px-4 py-8 text-center text-sm text-slate-400">Loading your invoices…</div>';
  let wallet;
  try {
    wallet = await api.get("/me/wallet");
  } catch (err) {
    body.innerHTML = csCard("Invoice", csError(err));
    return;
  }
  const deposits = (wallet.transactions || []).filter((tx) => tx.kind === "deposit");
  const months = new Map();
  deposits.forEach((tx) => {
    const month = String(tx.created_at || "").slice(0, 7);
    if (!months.has(month)) months.set(month, []);
    months.get(month).push(tx);
  });

  const monthCards = Array.from(months.entries()).map(([month, rows]) => {
    const total = rows.reduce((sum, tx) => sum + Number(tx.amount_cents || 0), 0);
    const items = rows.map((tx) =>
      '<tr class="border-t border-slate-100">' +
      '<td class="px-4 py-2.5 font-mono text-xs font-bold text-slate-500">T-' + escapeHtml(tx.id) + "</td>" +
      '<td class="px-4 py-2.5 text-xs text-slate-500">' + escapeHtml(csDate(tx.created_at)) + "</td>" +
      '<td class="px-4 py-2.5 text-sm font-bold text-emerald-600">' + money(tx.amount_cents) + "</td>" +
      '<td class="px-4 py-2.5 text-[11px] text-slate-500">' + escapeHtml(tx.note || "deposit") + "</td>" +
      '<td class="px-4 py-2.5 text-[11px] text-slate-400">' + money(tx.balance_after_cents) + "</td></tr>"
    ).join("");
    return csCard(
      month || "Unknown month",
      '<div class="flex flex-wrap items-center gap-2">' +
      '<span class="text-xs text-slate-500">' + rows.length + " deposit(s)</span>" +
      '<span class="ml-auto text-lg font-extrabold text-ink">' + money(total) + "</span></div>" +
      '<div class="-m-5 mt-2 overflow-x-auto"><table class="w-full min-w-[560px] text-left"><thead class="bg-slate-50/70 text-[10px] uppercase tracking-wide text-slate-400"><tr>' +
      '<th class="px-4 py-2 font-semibold">T-ID</th><th class="px-4 py-2 font-semibold">Date</th><th class="px-4 py-2 font-semibold">Amount</th>' +
      '<th class="px-4 py-2 font-semibold">Note</th><th class="px-4 py-2 font-semibold">Balance after</th></tr></thead><tbody>' +
      items + "</tbody></table></div>"
    );
  }).join("");

  body.innerHTML =
    (deposits.length
      ? '<p class="text-[11px] text-slate-400">Last 50 transactions from your wallet — download the CSV for the full deposit list.</p>' +
        monthCards
      : csCard("Invoice", csEmpty("fa-solid fa-file-invoice", "No deposits yet", "Approved deposits appear here as invoices.")));

  const downloadHost = $("invoiceDownloadHost");
  if (downloadHost) {
    downloadHost.innerHTML = deposits.length
      ? '<button type="button" id="invoiceDownload" class="rounded-xl bg-blue-600 px-4 py-2 text-xs font-bold text-white hover:bg-blue-700"><i class="fa-solid fa-download mr-1"></i>Download CSV</button>'
      : "";
    const button = $("invoiceDownload");
    if (button) {
      button.addEventListener("click", () => {
        const blob = new Blob([depositCsv(deposits)], { type: "text/csv;charset=utf-8" });
        const link = document.createElement("a");
        link.href = URL.createObjectURL(blob);
        link.download = "deposit-invoices.csv";
        document.body.appendChild(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(link.href);
        toast("CSV downloaded (last 50 transactions).", "success");
      });
    }
  }
}

/* --------------------------------------------------------------- updates */
function updatesView() {
  const entries = [
    {
      date: "2026-12",
      title: "Support desk, affiliate payouts and the reseller API dashboard",
      points: [
        "Open and follow support tickets with attachments, right from the dashboard.",
        "Referral earnings can be withdrawn to the wallet once they clear the minimum.",
        "API keys get per-key order counts, spend, documentation and a connection test.",
        "Deposit invoices can be downloaded as CSV, grouped by month."
      ]
    },
    {
      date: "2026-11",
      title: "Smarter buy page",
      points: [
        "Choose a service, paste the link and type any quantity — the charge follows the live quote.",
        "Service details (rate, limits, start time, refill) are shown before you order."
      ]
    },
    {
      date: "2026-10",
      title: "Notifications and scheduled jobs",
      points: [
        "E-mail alerts for order updates, ticket replies and low balance.",
        "Signed webhooks for your own integrations.",
        "Background jobs keep provider balances and stuck orders in check."
      ]
    }
  ];
  return (
    '<div class="space-y-5">' +
    csHeader("Updates", "What changed in the panel recently.") +
    entries.map((entry) =>
      '<section class="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">' +
      '<div class="flex flex-wrap items-center gap-2"><span class="rounded-full bg-blue-50 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-blue-600">' +
      escapeHtml(entry.date) + '</span><h2 class="text-sm font-extrabold text-ink">' + escapeHtml(entry.title) + "</h2></div>" +
      '<ul class="mt-3 space-y-1.5">' + entry.points.map((point) =>
        '<li class="flex gap-2 text-xs leading-relaxed text-slate-500"><i class="fa-solid fa-check mt-0.5 text-emerald-500"></i><span>' +
        escapeHtml(point) + "</span></li>").join("") + "</ul></section>"
    ).join("") +
    "</div>"
  );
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
    }
  });

  if (page === "index") initIndex();
  if (page === "service") initServicePage();
  if (page === "auth") initAuthPage();
  if (page === "dashboard") initDashboard();
});
