"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(
  path.join(__dirname, "..", "assets", "js", "billing.js"),
  "utf8"
);

function element() {
  const listeners = new Map();
  const classes = new Set();
  return {
    hidden: false,
    textContent: "",
    value: "",
    href: "",
    className: "",
    children: [],
    listeners,
    classList: {
      add(name) { classes.add(name); },
      remove(name) { classes.delete(name); },
      toggle(name, enabled) {
        if (enabled) classes.add(name);
        else classes.delete(name);
      },
      contains(name) { return classes.has(name); }
    },
    addEventListener(name, callback) { listeners.set(name, callback); },
    setAttribute() {},
    replaceChildren(...items) { this.children = items; },
    append(...items) { this.children.push(...items); }
  };
}

function runBilling({ hasSession, accessToken, restoreError = null }) {
  const selectors = [
    "#billingToast", "#billingNotice", "#authGate", "#billingApp",
    "#planList", "#subscriptionName", "#subscriptionExpiry",
    "#subscriptionState", "#walletLedger", "#walletBalance",
    "#topupForm", "#topupAmount", "#refreshBilling"
  ];
  const elements = new Map(selectors.map(selector => [selector, element()]));
  const loginLink = element();
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, element());
      return elements.get(selector);
    },
    querySelectorAll(selector) {
      return selector === "[data-billing-login]" ? [loginLink] : [];
    },
    createElement() { return element(); }
  };
  const requests = [];
  let restoreCalls = 0;
  let cleared = false;
  const auth = {
    hasSession: () => hasSession,
    getAccessToken: () => accessToken,
    async restoreSession() {
      restoreCalls += 1;
      if (restoreError) throw restoreError;
      return hasSession ? { id: "identity-user-1" } : null;
    },
    clearSession() { cleared = true; },
    async request(service, endpoint) {
      assert.equal(service, "billing");
      assert.ok(auth.getAccessToken(), "Billing requests require a real Identity access token");
      requests.push(endpoint);
      if (endpoint === "health") return { service: "billing", status: "ok", payment_provider_configured: false };
      if (endpoint === "/v1/plans") return { plans: [] };
      if (endpoint === "/v1/subscriptions/me") return { active_subscription: null };
      if (endpoint === "/v1/wallet") return { wallet: { balance_toman: 0 } };
      if (endpoint.startsWith("/v1/wallet/transactions")) return { items: [], total: 0 };
      throw new Error("Unexpected Billing endpoint: " + endpoint);
    }
  };
  const location = {
    pathname: "/billing.html",
    search: "?plan=pro-monthly",
    hash: "",
    origin: "https://app.appam.test"
  };
  const window = { AppamAuth: auth };
  vm.runInNewContext(source, {
    window, document, location, URLSearchParams, Date, Number, Math,
    Promise, Object, String, Error, JSON, encodeURIComponent,
    clearTimeout() {}, setTimeout() { return 1; }
  }, { filename: "assets/js/billing.js" });
  return { elements, loginLink, requests, get restoreCalls() { return restoreCalls; }, get cleared() { return cleared; } };
}

test("Billing restores a real Identity session before calling Billing through Gateway", async () => {
  const page = runBilling({ hasSession: true, accessToken: "signed-identity-access-token" });
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(page.restoreCalls, 1);
  assert.deepEqual(page.requests, [
    "health",
    "/v1/plans",
    "/v1/subscriptions/me",
    "/v1/wallet",
    "/v1/wallet/transactions?limit=10"
  ]);
  assert.equal(page.elements.get("#authGate").hidden, true);
  assert.equal(page.elements.get("#billingApp").hidden, false);
  assert.match(page.loginLink.href, /auth=login/);
  assert.match(page.loginLink.href, /return=/);
  assert.match(decodeURIComponent(page.loginLink.href), /billing\.html\?plan=pro-monthly/);
});

test("Billing never calls protected endpoints when no Identity session exists", async () => {
  const page = runBilling({ hasSession: false, accessToken: "" });
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(page.restoreCalls, 0);
  assert.deepEqual(page.requests, []);
  assert.equal(page.elements.get("#authGate").hidden, false);
  assert.equal(page.elements.get("#billingApp").hidden, true);
  assert.match(page.loginLink.href, /return=/);
});

test("Billing clears an expired session and does not send unauthenticated API requests", async () => {
  const page = runBilling({
    hasSession: true,
    accessToken: "expired-token",
    restoreError: Object.assign(new Error("Access token expired."), { status: 401 })
  });
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(page.restoreCalls, 1);
  assert.equal(page.cleared, true);
  assert.deepEqual(page.requests, []);
  assert.equal(page.elements.get("#authGate").hidden, false);
  assert.equal(page.elements.get("#billingApp").hidden, true);
});
