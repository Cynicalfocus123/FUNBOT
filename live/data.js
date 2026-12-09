/* ==========================================================================
   data.js — mock catalog, landing content and demo activity for the prototype.
   Pure data only: no DOM access, no storage. Everything is generated in memory
   so the catalog stays consistent between the landing page, the buy page and
   the dashboard.
   ========================================================================== */

window.DATA = (function () {
  "use strict";

  /* ---------------------------------------------------------------- brands */
  const PLATFORMS = [
    { id: "instagram", name: "Instagram", icon: "fa-brands fa-instagram", color: "#E1306C", tint: "#FDF2F8" },
    { id: "tiktok", name: "TikTok", icon: "fa-brands fa-tiktok", color: "#111827", tint: "#F3F4F6" },
    { id: "youtube", name: "YouTube", icon: "fa-brands fa-youtube", color: "#FF0000", tint: "#FEF2F2" },
    { id: "twitter", name: "X (Twitter)", short: "X", icon: "fa-brands fa-x-twitter", color: "#0F172A", tint: "#F1F5F9" },
    { id: "facebook", name: "Facebook", icon: "fa-brands fa-facebook", color: "#1877F2", tint: "#EFF6FF" },
    { id: "spotify", name: "Spotify", icon: "fa-brands fa-spotify", color: "#1DB954", tint: "#ECFDF5" },
    { id: "reddit", name: "Reddit", icon: "fa-brands fa-reddit-alien", color: "#FF4500", tint: "#FFF7ED" },
    { id: "linkedin", name: "LinkedIn", icon: "fa-brands fa-linkedin", color: "#0A66C2", tint: "#EFF6FF" },
    { id: "telegram", name: "Telegram", icon: "fa-brands fa-telegram", color: "#229ED9", tint: "#EFF9FF" },
    { id: "discord", name: "Discord", icon: "fa-brands fa-discord", color: "#5865F2", tint: "#EEF2FF" },
    { id: "snapchat", name: "Snapchat", icon: "fa-brands fa-snapchat", color: "#D4B800", tint: "#FEFCE8" },
    { id: "whatsapp", name: "WhatsApp", icon: "fa-brands fa-whatsapp", color: "#25D366", tint: "#ECFDF5" },
    { id: "tumblr", name: "Tumblr", icon: "fa-brands fa-tumblr", color: "#36465D", tint: "#F1F5F9" },
    { id: "quora", name: "Quora", icon: "fa-brands fa-quora", color: "#B92B27", tint: "#FEF2F2" },
    { id: "twitch", name: "Twitch", icon: "fa-brands fa-twitch", color: "#9146FF", tint: "#F5F3FF" },
    { id: "kick", name: "Kick", icon: "fa-solid fa-bolt", color: "#2FA84F", tint: "#F0FDF4" }
  ];

  const TIERS = [
    { key: "real", name: "Real", mult: 1, blurb: "Gradual, natural-looking growth from real accounts. The safest default for profiles you care about." },
    { key: "high", name: "High Quality", mult: 1.25, blurb: "Our most popular tier: higher-quality accounts, slightly faster start, still safe for long-term use." },
    { key: "premium", name: "Premium", mult: 1.9, blurb: "Top-tier accounts with the most natural engagement pattern and the fastest activation." }
  ];

  /* ------------------------------------------------------------ type helper */
  // t(key, label, unit, base rate per 1000, min, max, avg time, guaranteed)
  function t(key, label, unit, base, min, max, avg, guaranteed) {
    return { key, label, unit, base, min, max, avg, guaranteed: !!guaranteed };
  }

  const TYPES = {
    instagram: [
      t("followers", "Followers", "Followers", 0.85, 100, 100000, "0-1 hours", true),
      t("likes", "Likes", "Likes", 0.12, 50, 50000, "0-30 minutes", true),
      t("views", "Views", "Views", 0.08, 500, 1000000, "0-15 minutes", true),
      t("comments", "Comments", "Comments", 1.40, 10, 10000, "1-3 hours", false),
      t("shares", "Shares", "Shares", 0.35, 50, 50000, "0-1 hours", true),
      t("saves", "Saves", "Saves", 0.22, 50, 50000, "0-1 hours", true)
    ],
    tiktok: [
      t("followers", "Followers", "Followers", 1.10, 100, 100000, "0-2 hours", true),
      t("likes", "Likes", "Likes", 0.10, 50, 100000, "0-30 minutes", true),
      t("views", "Video Views", "Views", 0.03, 1000, 10000000, "0-15 minutes", true),
      t("comments", "Comments", "Comments", 0.90, 10, 10000, "1-3 hours", false),
      t("live-views", "Live Views", "Viewers", 0.75, 100, 50000, "0-1 hours", true),
      t("shares", "Shares", "Shares", 0.25, 50, 50000, "0-1 hours", true)
    ],
    youtube: [
      t("subscribers", "Subscribers", "Subscribers", 3.20, 50, 50000, "1-6 hours", true),
      t("likes", "Likes", "Likes", 0.45, 50, 50000, "0-2 hours", true),
      t("views", "Views", "Views", 0.18, 500, 1000000, "0-6 hours", true),
      t("comments", "Comments", "Comments", 2.10, 10, 5000, "2-6 hours", false),
      t("shares", "Shares", "Shares", 0.60, 50, 50000, "0-2 hours", false),
      t("dislikes", "Dislikes", "Dislikes", 0.95, 50, 10000, "0-2 hours", true)
    ],
    twitter: [
      t("followers", "Followers", "Followers", 2.40, 100, 50000, "1-6 hours", true),
      t("likes", "Likes", "Likes", 0.30, 50, 50000, "0-2 hours", true),
      t("views", "Views", "Views", 0.02, 1000, 10000000, "0-1 hours", true),
      t("comments", "Comments", "Comments", 1.60, 10, 5000, "2-6 hours", false),
      t("retweets", "Retweets", "Retweets", 0.55, 50, 50000, "0-2 hours", true),
      t("space-listeners", "Space Listeners", "Listeners", 1.20, 100, 20000, "1-4 hours", true)
    ],
    facebook: [
      t("followers", "Followers", "Followers", 1.30, 100, 100000, "1-6 hours", true),
      t("likes", "Likes", "Likes", 0.18, 50, 100000, "0-2 hours", true),
      t("comments", "Comments", "Comments", 1.50, 10, 10000, "1-4 hours", false),
      t("shares", "Shares", "Shares", 0.40, 50, 50000, "0-2 hours", true),
      t("reactions", "Reactions", "Reactions", 0.25, 50, 50000, "0-2 hours", true),
      t("friends", "Friends", "Friends", 3.10, 100, 20000, "2-8 hours", false)
    ],
    spotify: [
      t("followers", "Followers", "Followers", 1.60, 100, 100000, "1-6 hours", true),
      t("monthly-listeners", "Monthly Listeners", "Listeners", 2.80, 100, 100000, "2-12 hours", true),
      t("plays", "Plays", "Plays", 0.06, 1000, 10000000, "0-2 hours", true),
      t("saves", "Saves", "Saves", 0.30, 100, 100000, "0-2 hours", true)
    ],
    reddit: [
      t("subscribers", "Subscribers", "Subscribers", 2.20, 100, 50000, "1-6 hours", true),
      t("followers", "Followers", "Followers", 1.80, 100, 50000, "1-6 hours", true),
      t("upvotes", "Upvotes", "Upvotes", 0.14, 50, 50000, "0-2 hours", true),
      t("comments", "Comments", "Comments", 1.10, 10, 5000, "1-3 hours", false)
    ],
    linkedin: [
      t("followers", "Followers", "Followers", 2.60, 100, 50000, "1-8 hours", true),
      t("likes", "Likes", "Likes", 0.40, 50, 50000, "0-2 hours", true),
      t("comments", "Comments", "Comments", 1.90, 10, 5000, "1-4 hours", false),
      t("connections", "Connections", "Connections", 3.40, 50, 20000, "2-12 hours", false),
      t("post-shares", "Post Shares", "Shares", 0.70, 50, 20000, "0-3 hours", true),
      t("shares", "Shares", "Shares", 0.65, 50, 20000, "0-3 hours", true)
    ],
    telegram: [
      t("members", "Members", "Members", 1.40, 100, 100000, "0-3 hours", true),
      t("views", "Views", "Views", 0.05, 500, 1000000, "0-1 hours", true),
      t("reactions", "Reactions", "Reactions", 0.20, 50, 100000, "0-1 hours", true)
    ],
    discord: [
      t("members", "Members", "Members", 1.80, 100, 50000, "1-6 hours", true),
      t("online-members", "Online Members", "Members", 0.60, 100, 100000, "0-2 hours", true)
    ],
    snapchat: [
      t("followers", "Followers", "Followers", 1.50, 100, 50000, "1-6 hours", true),
      t("views", "Story Views", "Views", 0.12, 500, 500000, "0-2 hours", true)
    ],
    whatsapp: [t("channel-members", "Channel Members", "Members", 2.10, 100, 50000, "1-8 hours", true)],
    tumblr: [t("followers", "Followers", "Followers", 1.05, 100, 50000, "0-3 hours", true)],
    quora: [
      t("followers", "Followers", "Followers", 1.25, 100, 50000, "1-6 hours", true),
      t("upvotes", "Upvotes", "Upvotes", 0.35, 50, 20000, "0-2 hours", true)
    ],
    twitch: [
      t("followers", "Followers", "Followers", 1.40, 100, 50000, "1-4 hours", true),
      t("live-viewers", "Live Stream Viewers", "Viewers", 0.90, 100, 50000, "0-2 hours", true)
    ],
    kick: [
      t("followers", "Followers", "Followers", 1.20, 100, 50000, "1-4 hours", true),
      t("live-viewers", "Live Stream Viewers", "Viewers", 0.70, 100, 50000, "0-2 hours", true),
      t("live-chatters", "Live Stream Chatters", "Chatters", 1.90, 50, 10000, "1-3 hours", false),
      t("video-views", "Video Views", "Views", 0.05, 1000, 1000000, "0-1 hours", true),
      t("clip-views", "Clip Views", "Views", 0.04, 1000, 1000000, "0-1 hours", true)
    ]
  };

  /* --------------------------------------------------------- catalog build */
  const round2 = (n) => Math.round(n * 100) / 100;

  let seq = 1000;
  const CATEGORIES = [];

  PLATFORMS.forEach((platform) => {
    (TYPES[platform.id] || []).forEach((type) => {
      const categoryId = platform.id + "-" + type.key;
      const category = {
        id: categoryId,
        platform: platform.id,
        type: type.key,
        name: platform.name + " " + type.label,
        tag: type.guaranteed ? "Guaranteed" : "Not Guaranteed",
        guaranteed: type.guaranteed,
        min: type.min,
        max: type.max,
        avg: type.avg,
        services: TIERS.map((tier) => {
          seq += 7;
          return {
            id: seq,
            category: categoryId,
            platform: platform.id,
            type: type.key,
            tier: tier.key,
            tierName: tier.name,
            name: platform.name + " " + type.label + " [" + tier.name + "]",
            unit: type.unit,
            rate: round2(type.base * tier.mult),
            min: type.min,
            max: type.max,
            avg: type.avg,
            guaranteed: type.guaranteed
          };
        })
      };
      CATEGORIES.push(category);
    });
  });

  /* ------------------------------------------------- landing page services */
  const LANDING = {
    instagram: { services: ["followers", "likes", "views", "comments", "shares", "saves"], more: 13 },
    youtube: { services: ["subscribers", "likes", "views", "comments", "shares", "dislikes"], more: 11 },
    tiktok: { services: ["followers", "likes", "views", "comments", "live-views"], more: 6 },
    twitter: { services: ["followers", "likes", "views", "comments", "retweets", "space-listeners"], more: 6 },
    facebook: { services: ["followers", "likes", "comments", "shares", "reactions", "friends"], more: 4 },
    reddit: { services: ["subscribers", "followers", "upvotes", "comments"], more: 0 },
    twitch: { services: ["followers", "live-viewers"], more: 0 },
    kick: { services: ["followers", "live-viewers", "live-chatters", "video-views", "clip-views"], more: 0 },
    spotify: { services: ["followers", "monthly-listeners", "plays", "saves"], more: 0 },
    linkedin: { services: ["followers", "likes", "comments", "connections", "post-shares", "shares"], more: 6 }
  };

  const landingPlatforms = Object.keys(LANDING).map((id) => {
    const platform = PLATFORMS.find((p) => p.id === id);
    const cfg = LANDING[id];
    return {
      platform,
      services: cfg.services.map((key) => {
        const type = (TYPES[id] || []).find((x) => x.key === key);
        return { key, label: type ? type.label : key };
      }),
      more: cfg.more
    };
  });

  /* --------------------------------------------------------------- lookups */
  function platformById(id) {
    return PLATFORMS.find((p) => p.id === id) || PLATFORMS[0];
  }

  function typeFor(platform, key) {
    const list = TYPES[platform] || [];
    return list.find((x) => x.key === key) || list[0] || TYPES.instagram[0];
  }

  function categoriesFor(platform) {
    return CATEGORIES.filter((c) => c.platform === platform);
  }

  function findCategory(id) {
    return CATEGORIES.find((c) => c.id === id) || null;
  }

  function findService(id) {
    for (const category of CATEGORIES) {
      const hit = category.services.find((s) => s.id === Number(id));
      if (hit) return hit;
    }
    return null;
  }

  /* ------------------------------------------------------- landing content */
  const stats = [
    { value: 3412890, label: "Orders Completed", format: "compact" },
    { value: 128540000, label: "Followers Delivered", format: "compact" },
    { value: 890000000, label: "Likes Delivered", format: "compact" },
    { value: 0.0001, label: "Starting From Price", format: "price" },
    { value: 1248, label: "Services", format: "plain" }
  ];

  const activities = [
    "859 comments delivered \u00b7 30 mins ago",
    "1,240 Instagram followers delivered \u00b7 12 mins ago",
    "5,000 TikTok views delivered \u00b7 4 mins ago",
    "320 YouTube likes delivered \u00b7 18 mins ago",
    "2,500 Spotify plays delivered \u00b7 25 mins ago",
    "150 X retweets delivered \u00b7 9 mins ago"
  ];

  const reviews = [
    { name: "Ava Mitchell", handle: "@avacreates", text: "Ordered Instagram followers twice and both deliveries landed early. The dashboard tracking is what sold me.", rating: 5 },
    { name: "Daniel Reyes", handle: "@dreyesmusic", text: "My Spotify plays order started within minutes and the numbers looked completely natural.", rating: 5 },
    { name: "Priya Shah", handle: "@priyashah", text: "Support answered in under two minutes when I pasted the wrong link. Refilled it for free.", rating: 5 }
  ];

  const faqs = [
    { q: "How fast does delivery start?", a: "Most services start within a few minutes of your order being accepted. Larger packages are split into smaller batches to keep growth looking natural." },
    { q: "Is my account safe?", a: "We never ask for your password. You simply paste the public link to the profile, post or video you want promoted." },
    { q: "What if an order drops?", a: "Guaranteed services include a free refill window. Open the order in your dashboard and use the Refill action." },
    { q: "Can I split an order across links?", a: "Yes. Create one order per link so each delivery can be tracked separately." }
  ];

  return {
    platforms: PLATFORMS,
    tiers: TIERS,
    categories: CATEGORIES,
    landingPlatforms,
    stats,
    activities,
    reviews,
    faqs,
    platformById,
    typeFor,
    categoriesFor,
    findCategory,
    findService
  };
})();
