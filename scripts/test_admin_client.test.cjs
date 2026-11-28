"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(
  path.join(__dirname, "..", "assets", "js", "admin.js"),
  "utf8"
);

function element() {
  const listeners = new Map();
  const classes = new Set();
  return {
    hidden: false,
    disabled: false,
    textContent: "",
    innerHTML: "",
    value: "",
    style: {},
    dataset: {},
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
    closest() { return null; }
  };
}

function runAdmin({ hasSession, user, restoreError = null, backendError = null }) {
  const elements = new Map();
  const documentListeners = new Map();
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, element());
      return elements.get(selector);
    },
    querySelectorAll() { return []; },
    addEventListener(name, callback) { documentListeners.set(name, callback); }
  };
  const events = [];
  let cleared = false;
  const auth = {
    hasSession() { return hasSession; },
    getAccessToken() { return hasSession ? "identity-signed-access-token" : ""; },
    async restoreSession() {
      events.push(["restoreSession"]);
      if (restoreError) {
        if (restoreError.status === 401) {
          cleared = true;
        }
        throw restoreError;
      }
      return user;
    },
    clearSession() {
      cleared = true;
      events.push(["clearSession"]);
    },
    async request(service, endpoint) {
      events.push(["request", service, endpoint]);
      assert.equal(service, "admin", "Admin requests must use the shared Gateway auth client");
      assert.ok(auth.getAccessToken(), "A current Identity access token must be available");
      if (backendError) throw backendError;
      if (endpoint === "/v1/models") return { items: [] };
      if (endpoint === "/v1/overview") {
        return {
          users: 4,
          projects: 3,
          enabled_models: 2,
          api_calls: 11,
          total_tokens: 900,
          estimated_cost_usd: 0.05,
          plans: 2
        };
      }
      throw new Error("Unexpected Admin endpoint: " + endpoint);
    }
  };

  const window = {
    AppamAuth: auth,
    setTimeout() { return 1; }
  };
  vm.runInNewContext(source, {
    window,
    document,
    Promise,
    Date,
    Number,
    String,
    Object,
    Array,
    JSON,
    Error,
    encodeURIComponent,
    FormData: class FormData {}
  }, { filename: "assets/js/admin.js" });

  return {
    elements,
    events,
    documentListeners,
    get cleared() { return cleared; }
  };
}

async function flush() {
  for (let i = 0; i < 8; i += 1) {
    await new Promise(resolve => setImmediate(resolve));
  }
}

test("Admin restores Identity session and connects to the Admin Backend through Gateway", async () => {
  const page = runAdmin({
    hasSession: true,
    user: { id: "admin-42", contact: "admin@appam.test", roles: ["user", "admin"] }
  });
  await flush();

  assert.deepEqual(page.events, [
    ["restoreSession"],
    ["request", "admin", "/v1/models"],
    ["request", "admin", "/v1/overview"]
  ]);
  assert.equal(page.elements.get("#authGate").classList.contains("hidden"), true);
  assert.equal(page.elements.get("#adminApp").classList.contains("hidden"), false);
  assert.equal(page.elements.get("#adminIdentity").textContent, "admin@appam.test");
});

test("Admin does not call protected Backend routes without an Identity session", async () => {
  const page = runAdmin({ hasSession: false, user: null });
  await flush();

  assert.deepEqual(page.events, []);
  assert.equal(page.elements.get("#authGate").classList.contains("hidden"), false);
  assert.equal(page.elements.get("#adminApp").classList.contains("hidden"), true);
  assert.match(page.elements.get("#gateMessage").textContent, /نقش مدیر/);
});

test("Admin blocks an authenticated user whose Identity account lacks the admin role", async () => {
  const page = runAdmin({
    hasSession: true,
    user: { id: "user-7", contact: "user@appam.test", roles: ["user"] }
  });
  await flush();

  assert.deepEqual(page.events, [["restoreSession"]]);
  assert.equal(page.elements.get("#authGate").classList.contains("hidden"), false);
  assert.equal(page.elements.get("#adminApp").classList.contains("hidden"), true);
  assert.match(page.elements.get("#gateMessage").textContent, /نقش Admin ندارد/);
});

test("Admin returns to the login gate when the shared Identity session has expired", async () => {
  const page = runAdmin({
    hasSession: true,
    user: null,
    restoreError: Object.assign(new Error("Access token expired."), { status: 401 })
  });
  await flush();

  assert.deepEqual(page.events, [["restoreSession"]]);
  assert.equal(page.cleared, true);
  assert.equal(page.elements.get("#authGate").classList.contains("hidden"), false);
  assert.equal(page.elements.get("#adminApp").classList.contains("hidden"), true);
});

test("Admin hides the dashboard when the Backend rejects the token or admin role", async () => {
  const page = runAdmin({
    hasSession: true,
    user: { id: "admin-42", roles: ["admin"] },
    backendError: Object.assign(new Error("Administrator role required."), { status: 403 })
  });
  await flush();

  assert.deepEqual(page.events, [
    ["restoreSession"],
    ["request", "admin", "/v1/models"]
  ]);
  assert.equal(page.elements.get("#authGate").classList.contains("hidden"), false);
  assert.equal(page.elements.get("#adminApp").classList.contains("hidden"), true);
  assert.match(page.elements.get("#gateMessage").textContent, /مجوز مدیر ندارد/);
});
