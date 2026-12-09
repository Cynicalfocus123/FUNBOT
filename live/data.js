/* ==========================================================================
   data.js — presentation data only: platform icons/colours, landing copy and
   FAQ text. The catalog, prices, tiers and orders now come from the API.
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

  /* ------------------------------------------------------- neutral features */
  const FEATURES = [
    {
      icon: "fa-solid fa-bolt",
      title: "Fast delivery",
      text: "Orders enter the queue immediately and start as soon as a provider accepts them."
    },
    {
      icon: "fa-solid fa-tag",
      title: "Transparent pricing",
      text: "Every price comes from the live catalog and the exact charge is shown before you order."
    },
    {
      icon: "fa-solid fa-rotate",
      title: "Refill guarantee",
      text: "Services with a refill window can be refilled from your dashboard in one click."
    }
  ];

  const FAQS = [
    { q: "How fast does delivery start?", a: "Most services start within a few minutes of your order being accepted. Larger packages are split into smaller batches to keep growth looking natural." },
    { q: "Is my account safe?", a: "We never ask for your password. You simply paste the public link to the profile, post or video you want promoted." },
    { q: "What if an order drops?", a: "Guaranteed services include a free refill window. Open the order in your dashboard and use the Refill action." },
    { q: "Can I split an order across links?", a: "Yes. Create one order per link so each delivery can be tracked separately." }
  ];

  function platformById(id) {
    return PLATFORMS.find((p) => p.id === id) || { id: id || "other", name: id || "Other", icon: "fa-solid fa-globe", color: "#0F172A", tint: "#F1F5F9" };
  }

  return {
    platforms: PLATFORMS,
    features: FEATURES,
    faqs: FAQS,
    platformById
  };
})();
