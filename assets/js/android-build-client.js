/* Authenticated Android Build workflow shared by Studio and browser regression tests. */
(function (root, factory) {
  const api = factory();
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  if (root) root.AppamAndroidBuild = api;
})(typeof window !== "undefined" ? window : globalThis, function () {
  "use strict";

  const globalObject = typeof window !== "undefined" ? window : globalThis;
  const APK_CONTENT_TYPE = "application/vnd.android.package-archive";
  const SHA256_PATTERN = /^[a-f0-9]{64}$/i;
  const STATUS_LABELS = Object.freeze({
    queued: "در صف ساخت",
    running: "در حال ساخت APK",
    succeeded: "ساخت موفق",
    failed: "ساخت ناموفق",
    timed_out: "زمان ساخت به پایان رسید",
    cancelled: "ساخت لغو شد"
  });
  const TERMINAL = new Set(["succeeded", "failed", "timed_out", "cancelled"]);

  function digestHex(buffer) {
    return Array.from(new Uint8Array(buffer), value => value.toString(16).padStart(2, "0")).join("");
  }

  function createAndroidBuildClient(options) {
    const opts = options || {};
    const auth = opts.auth || globalObject.AppamAuth || null;
    const wait = opts.sleep || (milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds)));
    const pollIntervalMs = Number.isInteger(opts.pollIntervalMs) ? opts.pollIntervalMs : 3000;
    const maxPollAttempts = Number.isInteger(opts.maxPollAttempts) ? opts.maxPollAttempts : 600;
    const cryptoProvider = opts.crypto || globalObject.crypto;
    const getProjectId = opts.getProjectId || (() => "");
    const getVersionId = opts.getVersionId || (() => "");
    const setVersionId = opts.setVersionId || (() => {});
    const isSourceDirty = opts.isSourceDirty || (() => false);
    const saveCurrentSourceFile = opts.saveCurrentSourceFile || (async () => {});
    const onButton = opts.onButton || (() => {});
    const onDownloadHidden = opts.onDownloadHidden || (() => {});
    const onDownloadAvailable = opts.onDownloadAvailable || (() => {});
    const onPreviewStatus = opts.onPreviewStatus || (() => {});
    const onLog = opts.onLog || (() => {});
    const onToast = opts.onToast || (() => {});

    function ensureAuth() {
      if (!auth || typeof auth.request !== "function" || typeof auth.requestRaw !== "function") {
        throw new Error("سرویس احراز هویت Appam در دسترس نیست.");
      }
      if (typeof auth.hasSession !== "function" || !auth.hasSession()) {
        throw new Error("برای ساخت APK ابتدا وارد حساب Appam شو.");
      }
    }

    async function resolveVersion(projectId) {
      let versionId = getVersionId();
      if (versionId) return versionId;
      const data = await auth.request(
        "projects",
        "v1/projects/" + encodeURIComponent(projectId) + "/versions?limit=1"
      );
      const latest = data && Array.isArray(data.items) ? data.items[0] : null;
      if (!latest || !latest.id) {
        throw new Error("نسخه‌ای از پروژه برای ساخت APK پیدا نشد.");
      }
      versionId = latest.id;
      setVersionId(versionId);
      return versionId;
    }

    async function assertReady() {
      const health = await auth.request("build", "health");
      if (!health || health.status !== "ok" || health.executor !== "kubernetes") {
        const reason = health && health.message
          ? health.message
          : "سرویس Build یا Kubernetes Worker آماده نیست.";
        throw new Error(reason + " ساخت APK آغاز نشد؛ فایل ساختگی تحویل داده نمی‌شود.");
      }
      return health;
    }

    async function pollBuild(buildId) {
      let lastLogs = "";
      for (let attempt = 1; attempt <= maxPollAttempts; attempt += 1) {
        await wait(pollIntervalMs);
        const payload = await auth.request(
          "build",
          "v1/builds/" + encodeURIComponent(buildId)
        );
        const build = payload && (payload.build || payload);
        if (!build || typeof build.status !== "string") {
          throw new Error("پاسخ وضعیت Build Service معتبر نیست.");
        }
        onPreviewStatus(STATUS_LABELS[build.status] || "وضعیت ساخت: " + build.status,
          build.status === "succeeded");

        if (build.status === "succeeded") {
          const artifact = build.artifact;
          if (!artifact || !Number.isSafeInteger(Number(artifact.size_bytes)) ||
              Number(artifact.size_bytes) <= 0 || !SHA256_PATTERN.test(String(artifact.sha256 || ""))) {
            throw new Error("Build Service موفقیت را اعلام کرد اما مشخصات معتبر APK برنگرداند.");
          }
          onLog(
            "Android Build completed. APK size: " +
            Number(artifact.size_bytes).toLocaleString("en-US") +
            " bytes · SHA-256: " + artifact.sha256,
            "log-success"
          );
          onDownloadAvailable(buildId, artifact);
          onButton(false, "ساخت APK دوباره ↓");
          return build;
        }

        if (TERMINAL.has(build.status)) {
          const message = build.error || "جزئیات بیشتری موجود نیست.";
          onLog("Android Build " + build.status + ": " + message, "log-warn");
          throw new Error(
            "ساخت APK با وضعیت " + build.status + " متوقف شد: " + message
          );
        }

        if (attempt % 3 === 0) {
          try {
            const logData = await auth.request(
              "build",
              "v1/builds/" + encodeURIComponent(buildId) + "/logs"
            );
            const textValue = String(logData && logData.logs || "");
            if (textValue && textValue !== lastLogs) {
              const delta = textValue.startsWith(lastLogs)
                ? textValue.slice(lastLogs.length)
                : textValue;
              lastLogs = textValue;
              if (delta.trim()) onLog(delta.trim().slice(-5000), "log-info");
            }
          } catch (error) {
            onLog("Build log polling: " + error.message, "log-warn");
          }
        }
      }
      throw new Error("مهلت انتظار برای ساخت APK به پایان رسید؛ وضعیت ساخت را در گزارش‌ها بررسی کن.");
    }

    async function start() {
      let buttonStarted = false;
      try {
        ensureAuth();
        const projectId = String(getProjectId() || "").trim();
        if (!projectId) throw new Error("شناسه پروژه در آدرس Studio موجود نیست.");

        onButton(true, "در حال بررسی سرویس ساخت…");
        buttonStarted = true;
        onDownloadHidden();
        if (isSourceDirty()) {
          onLog(
            "Unsaved source changes detected; creating an immutable Workspace version before building.",
            "log-info"
          );
          await saveCurrentSourceFile({ silent: true });
        }

        await assertReady();
        const versionId = await resolveVersion(projectId);
        const created = await auth.request("build", "v1/builds", {
          method: "POST",
          body: JSON.stringify({
            project_id: projectId,
            project_version_id: versionId,
            variant: "debug",
            platform: "android"
          })
        });
        const buildId = created && created.id;
        if (!buildId) throw new Error("سرویس Build شناسه درخواست را برنگرداند.");

        onLog("Android Build queued · " + buildId, "log-success");
        onButton(true, "در حال ساخت APK…");
        return await pollBuild(buildId);
      } catch (error) {
        onLog("Android Build request failed: " + error.message, "log-warn");
        const message = /API Gateway|apiBase|آدرس API/i.test(error.message)
          ? "آدرس API Gateway برای نسخه وب تنظیم نشده است؛ متغیر APPAM_API_BASE را بررسی کن."
          : error.message;
        onToast("ساخت APK انجام نشد: " + message);
        if (buttonStarted) onButton(false, "تلاش دوباره برای ساخت APK");
        throw error;
      }
    }

    async function downloadArtifact(buildId, expectedArtifact) {
      if (!buildId || !expectedArtifact || !SHA256_PATTERN.test(String(expectedArtifact.sha256 || ""))) {
        throw new Error("اطلاعات فایل APK برای دانلود معتبر نیست.");
      }
      const response = await auth.requestRaw(
        "build",
        "v1/builds/" + encodeURIComponent(buildId) + "/artifact"
      );
      const contentType = response.headers && response.headers.get("content-type") || "";
      if (!contentType.toLowerCase().includes(APK_CONTENT_TYPE)) {
        throw new Error("پاسخ Build Service فایل APK معتبر نیست.");
      }
      const blob = await response.blob();
      if (!blob || blob.size <= 0) throw new Error("فایل APK خالی است و قابل دانلود نیست.");
      if (blob.size !== Number(expectedArtifact.size_bytes)) {
        throw new Error("حجم فایل APK با مشخصات Build Service مطابقت ندارد.");
      }
      const firstBytes = new Uint8Array(await blob.slice(0, 4).arrayBuffer());
      if (firstBytes[0] !== 0x50 || firstBytes[1] !== 0x4b) {
        throw new Error("فایل دریافت‌شده ساختار ZIP/APK معتبر ندارد.");
      }
      if (!cryptoProvider || !cryptoProvider.subtle) {
        throw new Error("مرورگر امکان بررسی SHA-256 فایل APK را فراهم نکرد.");
      }
      const actualHash = digestHex(await cryptoProvider.subtle.digest("SHA-256", await blob.arrayBuffer()));
      if (actualHash.toLowerCase() !== String(expectedArtifact.sha256).toLowerCase()) {
        throw new Error("SHA-256 فایل APK با مقدار ثبت‌شده در Build Service مطابقت ندارد.");
      }
      return blob;
    }

    return Object.freeze({ start, pollBuild, resolveVersion, downloadArtifact });
  }

  return Object.freeze({ createAndroidBuildClient, APK_CONTENT_TYPE });
});
