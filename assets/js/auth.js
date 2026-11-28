/* Shared browser client for Appam's public API Gateway. */
(() => {
  "use strict";
  const ACCESS_KEY = "appam.accessToken";
  const REFRESH_KEY = "appam.refreshToken";
  const USER_KEY = "appam.currentUser";
  let refreshPromise = null;

  function apiBase() {
    const configured = (window.APPAM_CONFIG && window.APPAM_CONFIG.apiBase) ||
      localStorage.getItem("appam.apiBase") ||
      (/^(localhost|127\.0\.0\.1)$/.test(location.hostname) ? "http://localhost:8080/api" : "");
    const base = String(configured || "").trim().replace(/\/+$/, "");
    if (!base) throw new Error("آدرس API Gateway تنظیم نشده است. مقدار apiBase را در assets/js/config.js وارد کن.");
    if (location.protocol === "https:" && base.startsWith("http://") &&
        !/^http:\/\/(localhost|127\.0\.0\.1)(:|\/)/i.test(base)) {
      throw new Error("سایت HTTPS نمی‌تواند به API ناامن HTTP متصل شود.");
    }
    return base;
  }

  function endpoint(service, path) {
    return apiBase() + "/" + service + "/" + String(path || "").replace(/^\/+/, "");
  }

  function saveSession(payload) {
    if (!payload || !payload.access_token || !payload.refresh_token) {
      throw new Error("پاسخ احراز هویت ناقص است.");
    }
    sessionStorage.setItem(ACCESS_KEY, payload.access_token);
    sessionStorage.setItem(REFRESH_KEY, payload.refresh_token);
    if (payload.user) sessionStorage.setItem(USER_KEY, JSON.stringify(payload.user));
    return payload.user || null;
  }

  function clearSession() {
    sessionStorage.removeItem(ACCESS_KEY);
    sessionStorage.removeItem(REFRESH_KEY);
    sessionStorage.removeItem(USER_KEY);
    sessionStorage.removeItem("appam.adminAccessToken");
    localStorage.removeItem("appam.accessToken");
    localStorage.removeItem("appam.access_token");
    localStorage.removeItem("appam.refreshToken");
  }

  async function readPayload(response) {
    if (response.status === 204) return null;
    const raw = await response.text();
    if (!raw) return null;
    try { return JSON.parse(raw); } catch (_) { return { detail: raw }; }
  }

  function errorFrom(response, payload) {
    const detail = payload && payload.detail;
    const message = (detail && typeof detail === "object" && detail.message) ||
      (typeof detail === "string" ? detail : null) ||
      (payload && payload.message) || ("خطای سرویس: " + response.status);
    const error = new Error(message);
    error.status = response.status;
    error.payload = payload;
    return error;
  }

  async function refreshSession() {
    if (refreshPromise) return refreshPromise;
    const current = (async () => {
      const refreshToken = sessionStorage.getItem(REFRESH_KEY);
      if (!refreshToken) return false;
      let response;
      try {
        response = await fetch(endpoint("identity", "v1/auth/refresh"), {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken })
        });
      } catch (_) {
        throw new Error("ارتباط با سرویس احراز هویت برقرار نشد.");
      }
      const payload = await readPayload(response);
      if (!response.ok) {
        clearSession();
        return false;
      }
      saveSession(payload);
      return true;
    })();
    refreshPromise = current;
    try {
      return await current;
    } finally {
      if (refreshPromise === current) refreshPromise = null;
    }
  }

  async function requestRaw(service, path, options = {}, allowRefresh = true) {
    const headers = Object.assign({ "Accept": "application/json" }, options.headers || {});
    if (options.body && !headers["Content-Type"]) headers["Content-Type"] = "application/json";
    const accessToken = sessionStorage.getItem(ACCESS_KEY);
    if (accessToken && !headers.Authorization) headers.Authorization = "Bearer " + accessToken;

    let response;
    try {
      response = await fetch(endpoint(service, path), Object.assign({}, options, { headers }));
    } catch (_) {
      throw new Error("ارتباط با API Gateway برقرار نشد. آدرس سرور و دسترسی شبکه را بررسی کن.");
    }
    if (response.status === 401 && allowRefresh &&
        !(service === "identity" && String(path).includes("/auth/refresh")) &&
        sessionStorage.getItem(REFRESH_KEY)) {
      const refreshed = await refreshSession();
      if (refreshed) return requestRaw(service, path, options, false);
    }
    if (!response.ok) {
      const payload = await readPayload(response.clone());
      throw errorFrom(response, payload);
    }
    return response;
  }

  async function request(service, path, options = {}, allowRefresh = true) {
    const response = await requestRaw(service, path, options, allowRefresh);
    return readPayload(response);
  }

  async function restoreSession() {
    if (!sessionStorage.getItem(ACCESS_KEY) && !sessionStorage.getItem(REFRESH_KEY)) return null;
    try {
      const payload = await request("identity", "v1/auth/me");
      if (payload && payload.user) {
        sessionStorage.setItem(USER_KEY, JSON.stringify(payload.user));
        return payload.user;
      }
      return null;
    } catch (error) {
      if (error.status === 401) clearSession();
      throw error;
    }
  }

  async function logout() {
    const refreshToken = sessionStorage.getItem(REFRESH_KEY);
    try {
      if (refreshToken) {
        const response = await fetch(endpoint("identity", "v1/auth/logout"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken })
        });
        if (!response.ok && response.status !== 401) {
          throw errorFrom(response, await readPayload(response));
        }
      }
    } finally {
      clearSession();
    }
  }

  window.AppamAuth = Object.freeze({
    request,
    requestRaw,
    saveSession,
    clearSession,
    refreshSession,
    restoreSession,
    logout,
    getAccessToken: () => sessionStorage.getItem(ACCESS_KEY) || "",
    getRefreshToken: () => sessionStorage.getItem(REFRESH_KEY) || "",
    getUser: () => {
      try { return JSON.parse(sessionStorage.getItem(USER_KEY) || "null"); }
      catch (_) { return null; }
    },
    hasSession: () => Boolean(sessionStorage.getItem(ACCESS_KEY) || sessionStorage.getItem(REFRESH_KEY)),
    getApiBase: apiBase
  });
})();