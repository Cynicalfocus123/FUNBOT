/* ==========================================================================
   api.js — tiny fetch wrapper for the panel API.
   Cookies are sent with every request (credentials: "same-origin"), so the
   session stays in the HttpOnly cookie the backend sets. A 401 from a
   protected endpoint sends the browser to the login page.
   ========================================================================== */

window.api = (function () {
  "use strict";

  function isProtected(path) {
    return !String(path).startsWith("/auth/");
  }

  function messageFrom(data, status) {
    if (data && typeof data === "object") {
      if (typeof data.detail === "string" && data.detail.trim()) return data.detail;
      if (Array.isArray(data.detail)) {
        const parts = data.detail
          .map((item) => (item && (item.msg || item.message)) || String(item))
          .filter(Boolean);
        if (parts.length) return parts.join(", ");
      }
      if (typeof data.message === "string" && data.message.trim()) return data.message;
      if (typeof data.error === "string" && data.error.trim()) return data.error;
    }
    if (typeof data === "string" && data.trim()) return data;
    return "Request failed (" + status + ")";
  }

  async function request(method, path, body, options) {
    const settings = options || {};
    const headers = Object.assign({}, settings.headers || {});
    const init = {
      method: method,
      credentials: "same-origin",
      headers: headers
    };
    if (body !== undefined) {
      headers["Content-Type"] = headers["Content-Type"] || "application/json";
      init.body = JSON.stringify(body);
    }

    let response;
    try {
      response = await fetch(path, init);
    } catch (err) {
      throw { status: 0, message: "Network error — check your connection and try again." };
    }

    let data = null;
    const text = await response.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (err) {
        data = text;
      }
    }

    if (!response.ok) {
      if (response.status === 401 && isProtected(path)) {
        window.location.href = "auth.html?mode=login";
      }
      throw { status: response.status, message: messageFrom(data, response.status) };
    }
    return data;
  }

  async function sendForm(path, formData, options) {
    const settings = options || {};
    const init = {
      method: "POST",
      credentials: "same-origin",
      body: formData
    };
    if (settings.headers) init.headers = Object.assign({}, settings.headers);

    let response;
    try {
      response = await fetch(path, init);
    } catch (err) {
      throw { status: 0, message: "Network error — check your connection and try again." };
    }

    let data = null;
    const text = await response.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (err) {
        data = text;
      }
    }

    if (!response.ok) {
      if (response.status === 401 && isProtected(path)) {
        window.location.href = "auth.html?mode=login";
      }
      throw { status: response.status, message: messageFrom(data, response.status) };
    }
    return data;
  }

  return {
    get: function (path, options) {
      return request("GET", path, undefined, options);
    },
    post: function (path, body, options) {
      return request("POST", path, body === undefined ? {} : body, options);
    },
    patch: function (path, body, options) {
      return request("PATCH", path, body === undefined ? {} : body, options);
    },
    put: function (path, body, options) {
      return request("PUT", path, body === undefined ? {} : body, options);
    },
    //: multipart upload: the browser sets the Content-Type (with the boundary).
    upload: function (path, formData, options) {
      return sendForm(path, formData, options);
    }
  };
})();
