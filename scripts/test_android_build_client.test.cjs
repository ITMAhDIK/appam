const test = require("node:test");
const assert = require("node:assert/strict");
const { webcrypto } = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { createAndroidBuildClient } = require("../assets/js/android-build-client.js");

const APK = Uint8Array.from([0x50, 0x4b, 0x03, 0x04, 0x10, 0x00, 0x00, 0x00, 0x41, 0x50, 0x4b, 0x2d]);

async function hash(bytes) {
  const digest = await webcrypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, "0")).join("");
}

function makeHarness(options = {}) {
  const calls = [], buttons = [], downloads = [], toasts = [], logs = [], events = [];
  let versionId = options.versionId || "";
  let index = 0;
  const states = options.states || [
    { status: "queued" },
    { status: "succeeded", artifact: {
      size_bytes: APK.byteLength, sha256: options.sha256 || "0".repeat(64), name: "app-debug.apk"
    }}
  ];
  const auth = {
    hasSession: () => options.session !== false,
    async request(service, endpoint, requestOptions = {}) {
      calls.push({ service, endpoint, requestOptions });
      if (service === "build" && endpoint === "health")
        return options.health || { status: "ok", executor: "kubernetes" };
      if (service === "projects" && endpoint.endsWith("/versions?limit=1"))
        return { items: [{ id: "latest-version" }] };
      if (service === "build" && endpoint === "v1/builds" && requestOptions.method === "POST")
        return { id: "build-1" };
      if (service === "build" && endpoint === "v1/builds/build-1")
        return { build: states[Math.min(index++, states.length - 1)] };
      if (service === "build" && endpoint.endsWith("/logs"))
        return { logs: "assembleDebug completed" };
      throw new Error("Unexpected request: " + service + " " + endpoint);
    },
    async requestRaw(service, endpoint) {
      calls.push({ service, endpoint, raw: true });
      return options.rawResponse || new Response(new Blob([APK]), {
        status: 200, headers: { "Content-Type": "application/vnd.android.package-archive" }
      });
    }
  };
  const client = createAndroidBuildClient({
    auth, crypto: webcrypto, sleep: async () => {}, pollIntervalMs: 0, maxPollAttempts: 5,
    getProjectId: () => "project-1",
    getVersionId: () => versionId,
    setVersionId: value => { versionId = value; },
    isSourceDirty: () => Boolean(options.dirty),
    saveCurrentSourceFile: async () => { events.push("save"); versionId = "saved-version"; },
    onButton: (disabled, label) => buttons.push({ disabled, label }),
    onDownloadHidden: () => events.push("hide"),
    onDownloadAvailable: (id, artifact) => downloads.push({ id, artifact }),
    onLog: (message, kind) => logs.push({ message, kind }),
    onToast: message => toasts.push(message)
  });
  return { client, calls, buttons, downloads, toasts, logs, events, getVersionId: () => versionId };
}

test("Build saves unsaved Workspace edits, submits the saved version and polls to success", async () => {
  const h = makeHarness({ dirty: true });
  const result = await h.client.start();
  assert.equal(result.status, "succeeded");
  assert.deepEqual(h.events, ["hide", "save"]);
  const create = h.calls.find(x => x.service === "build" && x.endpoint === "v1/builds");
  assert.deepEqual(JSON.parse(create.requestOptions.body), {
    project_id: "project-1", project_version_id: "saved-version", variant: "debug", platform: "android"
  });
  assert.equal(h.downloads.length, 1);
  assert.equal(h.downloads[0].id, "build-1");
  assert.equal(h.buttons.at(-1).disabled, false);
});

test("Build looks up the latest immutable Project version when no version was supplied", async () => {
  const h = makeHarness();
  await h.client.start();
  assert.equal(h.getVersionId(), "latest-version");
  assert.ok(h.calls.some(x => x.service === "projects" && x.endpoint === "v1/projects/project-1/versions?limit=1"));
});

test("A degraded Kubernetes/PVC readiness response blocks Job submission", async () => {
  const h = makeHarness({ health: {
    status: "degraded", executor: "not_configured",
    message: "Build data PVC is not Bound (current phase: Pending)."
  }});
  await assert.rejects(() => h.client.start(), /PVC is not Bound/);
  assert.equal(h.calls.some(x => x.service === "build" && x.endpoint === "v1/builds" && x.requestOptions.method === "POST"), false);
  assert.equal(h.downloads.length, 0);
  assert.equal(h.buttons.at(-1).disabled, false);
  assert.match(h.toasts[0], /PVC is not Bound/);
});

test("A failed Gradle worker never offers an APK download", async () => {
  const h = makeHarness({ states: [{ status: "failed", error: "Gradle assembleDebug failed" }] });
  await assert.rejects(() => h.client.start(), /Gradle assembleDebug failed/);
  assert.equal(h.downloads.length, 0);
  assert.equal(h.buttons.at(-1).disabled, false);
});

test("An unauthenticated browser cannot initiate an Android Build request", async () => {
  const h = makeHarness({ session: false });
  await assert.rejects(() => h.client.start(), /وارد حساب Appam/);
  assert.equal(h.calls.length, 0);
  assert.ok(h.toasts.length > 0);
});

test("APK download checks MIME type, ZIP signature, exact size and SHA-256", async () => {
  const expected = await hash(APK);
  const h = makeHarness();
  const blob = await h.client.downloadArtifact("build-1", {
    size_bytes: APK.byteLength, sha256: expected, name: "app-debug.apk"
  });
  assert.equal(blob.size, APK.byteLength);
  assert.equal(h.calls.at(-1).raw, true);
});

test("APK download rejects a wrong size, MIME type, file signature or checksum", async () => {
  const expected = await hash(APK);
  const h = makeHarness();
  await assert.rejects(
    () => h.client.downloadArtifact("build-1", { size_bytes: APK.byteLength + 1, sha256: expected }),
    /حجم فایل APK/
  );
  const wrongMime = makeHarness({ rawResponse: new Response(new Blob([APK]), {
    status: 200, headers: { "Content-Type": "application/octet-stream" }
  })});
  await assert.rejects(
    () => wrongMime.client.downloadArtifact("build-1", { size_bytes: APK.byteLength, sha256: expected }),
    /فایل APK معتبر نیست/
  );
  const notZip = Uint8Array.from([0, 1, 2, 3]);
  const notZipHash = await hash(notZip);
  const wrongSignature = makeHarness({ rawResponse: new Response(new Blob([notZip]), {
    status: 200, headers: { "Content-Type": "application/vnd.android.package-archive" }
  })});
  await assert.rejects(
    () => wrongSignature.client.downloadArtifact("build-1", { size_bytes: notZip.byteLength, sha256: notZipHash }),
    /ZIP\/APK/
  );
  await assert.rejects(
    () => h.client.downloadArtifact("build-1", { size_bytes: APK.byteLength, sha256: "f".repeat(64) }),
    /SHA-256/
  );
});

test("Studio loads the tested Build client and wires its visible Build button to start()", () => {
  const studio = fs.readFileSync(path.join(__dirname, "../assets/js/studio.js"), "utf8");
  const html = fs.readFileSync(path.join(__dirname, "../studio.html"), "utf8");
  assert.match(html, /android-build-client\.js/);
  assert.match(studio, /androidBuildClient\.start\(\)/);
  assert.match(studio, /\$\("#buildBtn"\)\.addEventListener/);
});
