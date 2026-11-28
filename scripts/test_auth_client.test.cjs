"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const source = fs.readFileSync(
  path.join(__dirname, "..", "assets", "js", "auth.js"),
  "utf8"
);

function storage(seed = {}) {
  const values = new Map(Object.entries(seed));
  return {
    getItem(key) { return values.has(key) ? values.get(key) : null; },
    setItem(key, value) { values.set(key, String(value)); },
    removeItem(key) { values.delete(key); },
    values
  };
}

function response(status, payload) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async text() { return JSON.stringify(payload); },
    clone() { return this; }
  };
}

function createAuth(fetchImpl, seed = {}) {
  const sessionStorage = storage(seed);
  const localStorage = storage();
  const window = {
    APPAM_CONFIG: { apiBase: "https://api.appam.test/api" }
  };
  const sandbox = {
    window,
    location: { protocol: "https:", hostname: "appam.test" },
    sessionStorage,
    localStorage,
    fetch: fetchImpl,
    Promise,
    JSON,
    Object,
    String,
    Error,
    console
  };
  vm.runInNewContext(source, sandbox, { filename: "assets/js/auth.js" });
  return { auth: window.AppamAuth, sessionStorage, localStorage };
}

test("restoreSession is public and validates the Identity profile", async () => {
  const user = { id: "user-1", contact: "person@example.com", roles: ["user"] };
  const calls = [];
  const { auth, sessionStorage } = createAuth(async (url, options) => {
    calls.push({ url, options });
    return response(200, { user });
  }, {
    "appam.accessToken": "access-1",
    "appam.refreshToken": "refresh-1"
  });

  assert.equal(typeof auth.restoreSession, "function");
  const restored = await auth.restoreSession();

  assert.equal(restored.id, "user-1");
  assert.equal(auth.getUser().contact, "person@example.com");
  assert.equal(calls.length, 1);
  assert.match(calls[0].url, /\/identity\/v1\/auth\/me$/);
  assert.equal(calls[0].options.headers.Authorization, "Bearer access-1");
  assert.equal(sessionStorage.getItem("appam.accessToken"), "access-1");
});

test("restoreSession rotates an expired access token and retries /me", async () => {
  const calls = [];
  const user = { id: "user-2", contact: "second@example.com", roles: ["user"] };
  let meCalls = 0;
  const { auth, sessionStorage } = createAuth(async (url, options) => {
    calls.push({ url, options });
    if (url.endsWith("/v1/auth/me")) {
      meCalls += 1;
      if (meCalls === 1) return response(401, { detail: "Access token expired." });
      return response(200, { user });
    }
    if (url.endsWith("/v1/auth/refresh")) {
      assert.deepEqual(JSON.parse(options.body), { refresh_token: "refresh-old" });
      return response(200, {
        access_token: "access-new",
        refresh_token: "refresh-new",
        user
      });
    }
    throw new Error("Unexpected request: " + url);
  }, {
    "appam.accessToken": "access-expired",
    "appam.refreshToken": "refresh-old"
  });

  const restored = await auth.restoreSession();

  assert.equal(restored.id, "user-2");
  assert.equal(meCalls, 2);
  assert.equal(calls.length, 3);
  assert.equal(calls[0].options.headers.Authorization, "Bearer access-expired");
  assert.equal(calls[2].options.headers.Authorization, "Bearer access-new");
  assert.equal(sessionStorage.getItem("appam.accessToken"), "access-new");
  assert.equal(sessionStorage.getItem("appam.refreshToken"), "refresh-new");
});

test("restoreSession is a no-op when no session exists", async () => {
  let calls = 0;
  const { auth } = createAuth(async () => {
    calls += 1;
    return response(500, {});
  });

  assert.equal(await auth.restoreSession(), null);
  assert.equal(calls, 0);
});
