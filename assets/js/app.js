(() => {
  "use strict";
  const $ = (selector) => document.querySelector(selector);
  const $$ = (selector) => [...document.querySelectorAll(selector)];
  const toast = (message) => {
    const element = $("#toast");
    if (!element) return;
    element.textContent = message;
    element.classList.add("show");
    clearTimeout(window.__toastTimer);
    window.__toastTimer = setTimeout(() => element.classList.remove("show"), 3800);
  };
  const open = (id) => {
    const element = $("#" + id);
    if (!element) return;
    element.classList.add("open");
    document.body.style.overflow = "hidden";
  };
  const close = (element) => {
    if (!element) return;
    element.classList.remove("open");
    if (element.id === "authModal") pendingAction = null;
    if (!$(".modal-backdrop.open")) document.body.style.overflow = "";
  };

  $$("[data-close]").forEach((button) =>
    button.addEventListener("click", () => close(button.closest(".modal-backdrop")))
  );
  $$(".modal-backdrop").forEach((modal) =>
    modal.addEventListener("click", (event) => {
      if (event.target === modal) close(modal);
    })
  );

  const pendingKey = "appam.pendingAuthChallenge";
  let authMode = "login";
  const requestedReturn = new URLSearchParams(location.search).get("return") || "";
  let authState = "credentials";
  let pendingChallenge = null;
  let pendingAction = null;
  let project = { name: "", idea: "", model: "" };

  function authMessage(message, isError = false) {
    const element = $("#authMessage");
    element.textContent = message || "";
    element.classList.toggle("error", Boolean(isError));
  }

  function normalizeDigits(value) {
    const persian = "۰۱۲۳۴۵۶۷۸۹";
    const arabic = "٠١٢٣٤٥٦٧٨٩";
    return String(value || "").replace(/[۰-۹٠-٩]/g, (digit) => {
      const faIndex = persian.indexOf(digit);
      const index = faIndex >= 0 ? faIndex : arabic.indexOf(digit);
      return index >= 0 ? String(index) : digit;
    });
  }

  function setAuthView(state) {
    authState = state;
    const panels = {
      credentials: "#authCredentialsPanel",
      verify: "#authVerifyPanel",
      "reset-request": "#authResetRequestPanel",
      "reset-confirm": "#authResetConfirmPanel"
    };
    Object.entries(panels).forEach(([key, selector]) => {
      $(selector).hidden = key !== state;
    });
    $("#authTabs").hidden = state !== "credentials";
    $("#authBack").hidden = state === "credentials";
    $("#authPasswordConfirmWrap").hidden = state !== "credentials" || authMode !== "signup";
    $("#authForgot").hidden = state !== "credentials" || authMode !== "login";
    $("#authSubmit").textContent = ({
      credentials: authMode === "login" ? "ورود به حساب" : "ایجاد حساب",
      verify: "تأیید کد و ورود",
      "reset-request": "ارسال کد بازیابی",
      "reset-confirm": "تغییر رمز عبور"
    })[state];
    if (state === "credentials") {
      $("#authTitle").textContent = authMode === "login" ? "به Appam خوش آمدی" : "ساخت حساب Appam";
      $("#authIntro").textContent = authMode === "login"
        ? "برای ذخیره پروژه‌ها و ادامه ساخت وارد حساب خودت شو."
        : "با شماره موبایل یا ایمیل خودت حساب بساز.";
      $("#authPassword").autocomplete = authMode === "login" ? "current-password" : "new-password";
    } else if (state === "verify") {
      $("#authTitle").textContent = "تأیید اطلاعات تماس";
      const target = pendingChallenge && pendingChallenge.contact ? " به " + pendingChallenge.contact : "";
      $("#authIntro").textContent = "کد شش‌رقمی" + target + " ارسال شده است. برای فعال‌سازی حساب آن را وارد کن.";
    } else if (state === "reset-request") {
      $("#authTitle").textContent = "بازیابی رمز عبور";
      $("#authIntro").textContent = "کد بازیابی برای حساب ثبت‌شده ارسال می‌شود.";
    } else {
      $("#authTitle").textContent = "تنظیم رمز عبور جدید";
      const target = pendingChallenge && pendingChallenge.contact ? " برای " + pendingChallenge.contact : "";
      $("#authIntro").textContent = "کد بازیابی" + target + " و رمز عبور جدید را وارد کن.";
    }
    authMessage("");
  }

  function resumePendingAction() {
    if (requestedReturn) {
      try {
        const target = new URL(requestedReturn, location.origin);
        const allowedReturn = target.pathname.endsWith("/studio.html") ||
          target.pathname.endsWith("/billing.html") ||
          target.pathname.endsWith("/admin.html");
        if (target.origin === location.origin && allowedReturn) {
          location.assign(target.pathname + target.search + target.hash);
          return;
        }
      } catch (_) {
        // Ignore malformed or cross-origin return targets.
      }
    }
    const action = pendingAction;
    pendingAction = null;
    close($("#authModal"));
    if (!action) return;
    if (action.type === "create-project") {
      open("ideaModal");
    } else if (action.type === "billing" && action.planId) {
      location.href = "./billing.html?plan=" + encodeURIComponent(action.planId);
    }
  }

  function readPendingChallenge() {
    try {
      pendingChallenge = JSON.parse(sessionStorage.getItem(pendingKey) || "null");
    } catch (_) {
      pendingChallenge = null;
    }
  }

  function savePendingChallenge(data, purpose, contact) {
    pendingChallenge = {
      challenge_id: data.challenge_id,
      purpose,
      contact: contact || "",
      expires_in: data.expires_in || 600
    };
    sessionStorage.setItem(pendingKey, JSON.stringify(pendingChallenge));
    if (data.development_verification_code) {
      if (purpose === "signup") $("#authCode").value = data.development_verification_code;
      else $("#authResetCode").value = data.development_verification_code;
    }
  }

  function updateAuthButton() {
    const button = $("#loginBtn");
    if (!button) return;
    button.textContent = AppamAuth.hasSession() ? "خروج" : "ورود";
    button.setAttribute("aria-label", AppamAuth.hasSession() ? "خروج از حساب" : "ورود به حساب");
  }

  async function authenticate() {
    const identity = $("#authIdentity").value.trim();
    const password = $("#authPassword").value;
    if (!identity || !password) {
      authMessage("شماره موبایل/ایمیل و رمز عبور را کامل کن.", true);
      return;
    }

    if (authMode === "login") {
      const data = await AppamAuth.request("identity", "v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ phone_or_email: identity, password })
      });
      AppamAuth.saveSession(data);
      updateAuthButton();
      toast("با موفقیت وارد حساب شدی.");
      resumePendingAction();
      return;
    }

    const confirmation = $("#authPasswordConfirm").value;
    if (password.length < 10 || !/[A-Za-zآ-ی]/.test(password) || !/[0-9]/.test(normalizeDigits(password))) {
      authMessage("رمز عبور باید حداقل ۱۰ کاراکتر و شامل حرف و عدد باشد.", true);
      return;
    }
    if (password !== confirmation) {
      authMessage("تکرار رمز عبور با رمز اصلی یکسان نیست.", true);
      return;
    }

    try {
      const data = await AppamAuth.request("identity", "v1/auth/signup", {
        method: "POST",
        body: JSON.stringify({ phone_or_email: identity, password })
      });
      savePendingChallenge(data, "signup", identity);
      setAuthView("verify");
      authMessage(data.development_verification_code
        ? "کد آزمایشی نمایش داده‌شده را وارد کن. در محیط عملیاتی کد از پیامک یا ایمیل می‌رسد."
        : "کد تأیید برای اطلاعات تماس تو ارسال شد.");
    } catch (error) {
      const detail = error.payload && error.payload.detail;
      if (error.status === 503 && detail && typeof detail === "object" && detail.challenge_id) {
        savePendingChallenge({ challenge_id: detail.challenge_id }, "signup", identity);
        setAuthView("verify");
        authMessage("ارسال اولیه کد با مشکل روبه‌رو شد. می‌توانی دوباره درخواست ارسال بدهی.", true);
        return;
      }
      throw error;
    }
  }

  async function verifySignup() {
    readPendingChallenge();
    if (!pendingChallenge || pendingChallenge.purpose !== "signup") {
      throw new Error("درخواست تأیید معتبری پیدا نشد. ثبت‌نام را دوباره آغاز کن.");
    }
    const code = normalizeDigits($("#authCode").value.trim()).replace(/\D/g, "");
    if (!/^\d{6}$/.test(code)) {
      authMessage("کد تأیید باید دقیقاً ۶ رقم باشد.", true);
      return;
    }
    const data = await AppamAuth.request("identity", "v1/auth/verify", {
      method: "POST",
      body: JSON.stringify({ challenge_id: pendingChallenge.challenge_id, code })
    });
    AppamAuth.saveSession(data);
    sessionStorage.removeItem(pendingKey);
    pendingChallenge = null;
    updateAuthButton();
    toast("حساب تو با موفقیت تأیید و وارد شد.");
    resumePendingAction();
  }

  async function requestPasswordReset() {
    const contact = $("#authResetIdentity").value.trim();
    if (!contact) {
      authMessage("شماره موبایل یا ایمیل حساب را وارد کن.", true);
      return;
    }
    const data = await AppamAuth.request("identity", "v1/auth/password-reset/request", {
      method: "POST",
      body: JSON.stringify({ phone_or_email: contact })
    });
    if (!data.challenge_id) throw new Error("پاسخ سرویس بازیابی ناقص است.");
    savePendingChallenge(data, "reset", contact);
    setAuthView("reset-confirm");
    authMessage(data.development_verification_code
      ? "کد آزمایشی در فیلد کد قرار گرفت."
      : "در صورت وجود حساب، کد بازیابی ارسال شده است.");
  }

  async function confirmPasswordReset() {
    readPendingChallenge();
    if (!pendingChallenge || pendingChallenge.purpose !== "reset") {
      throw new Error("درخواست بازیابی معتبری پیدا نشد. دوباره درخواست کد بده.");
    }
    const code = normalizeDigits($("#authResetCode").value.trim()).replace(/\D/g, "");
    const newPassword = $("#authNewPassword").value;
    const passwordConfirmation = $("#authNewPasswordConfirm").value;
    if (!/^\d{6}$/.test(code)) {
      authMessage("کد بازیابی باید دقیقاً ۶ رقم باشد.", true);
      return;
    }
    if (newPassword.length < 10 || !/[A-Za-zآ-ی]/.test(newPassword) || !/[0-9]/.test(normalizeDigits(newPassword))) {
      authMessage("رمز جدید باید حداقل ۱۰ کاراکتر و شامل حرف و عدد باشد.", true);
      return;
    }
    if (newPassword !== passwordConfirmation) {
      authMessage("تکرار رمز عبور جدید با رمز اصلی یکسان نیست.", true);
      return;
    }
    await AppamAuth.request("identity", "v1/auth/password-reset/confirm", {
      method: "POST",
      body: JSON.stringify({
        challenge_id: pendingChallenge.challenge_id,
        code,
        new_password: newPassword
      })
    });
    const contact = pendingChallenge.contact;
    sessionStorage.removeItem(pendingKey);
    pendingChallenge = null;
    authMode = "login";
    setAuthView("credentials");
    $("#authIdentity").value = contact;
    $("#authPassword").value = newPassword;
    try {
      const session = await AppamAuth.request("identity", "v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ phone_or_email: contact, password: newPassword })
      });
      AppamAuth.saveSession(session);
      updateAuthButton();
      toast("رمز عبور تغییر کرد و وارد حساب شدی.");
      resumePendingAction();
    } catch (_) {
      authMessage("رمز عبور تغییر کرد. اکنون با رمز جدید وارد شو.");
    }
  }

  $("#authSubmit").addEventListener("click", async () => {
    const button = $("#authSubmit");
    button.disabled = true;
    try {
      if (authState === "credentials") await authenticate();
      else if (authState === "verify") await verifySignup();
      else if (authState === "reset-request") await requestPasswordReset();
      else if (authState === "reset-confirm") await confirmPasswordReset();
    } catch (error) {
      authMessage(error.message || "عملیات انجام نشد. دوباره تلاش کن.", true);
    } finally {
      button.disabled = false;
    }
  });

  $$("[data-auth]").forEach((button) => button.addEventListener("click", () => {
    authMode = button.dataset.auth;
    $$("[data-auth]").forEach((item) => item.classList.toggle("active", item === button));
    setAuthView("credentials");
  }));

  $("#authForgot").addEventListener("click", () => {
    $("#authResetIdentity").value = $("#authIdentity").value.trim();
    setAuthView("reset-request");
  });

  $("#authBack").addEventListener("click", () => {
    if (authState === "reset-confirm") setAuthView("reset-request");
    else setAuthView("credentials");
  });

  $("#authResend").addEventListener("click", async () => {
    readPendingChallenge();
    if (!pendingChallenge || pendingChallenge.purpose !== "signup") {
      authMessage("درخواست تأیید معتبری پیدا نشد.", true);
      return;
    }
    const button = $("#authResend");
    button.disabled = true;
    try {
      const data = await AppamAuth.request("identity", "v1/auth/verification/resend", {
        method: "POST",
        body: JSON.stringify({ challenge_id: pendingChallenge.challenge_id })
      });
      savePendingChallenge(data, "signup", pendingChallenge.contact);
      authMessage(data.development_verification_code
        ? "کد جدید آزمایشی در کادر قرار گرفت."
        : "کد جدید ارسال شد.");
    } catch (error) {
      authMessage(error.message, true);
    } finally {
      button.disabled = false;
    }
  });

  $("#loginBtn").addEventListener("click", async () => {
    if (AppamAuth.hasSession()) {
      try {
        await AppamAuth.logout();
        toast("از حساب خارج شدی.");
      } catch (error) {
        toast(error.message);
      } finally {
        updateAuthButton();
      }
    } else {
      readPendingChallenge();
      if (pendingChallenge && pendingChallenge.purpose === "signup") setAuthView("verify");
      else if (pendingChallenge && pendingChallenge.purpose === "reset") setAuthView("reset-confirm");
      else {
        authMode = "login";
        setAuthView("credentials");
      }
      open("authModal");
    }
  });

  async function refreshAuthState() {
    updateAuthButton();
    if (!AppamAuth.hasSession()) return;
    try {
      await AppamAuth.restoreSession();
    } catch (error) {
      if (error.status === 401) AppamAuth.clearSession();
    }
    updateAuthButton();
  }

  const start = () => {
    if (!AppamAuth.hasSession()) {
      pendingAction = { type: "create-project" };
      authMode = "login";
      setAuthView("credentials");
      open("authModal");
      authMessage("برای ساخت و ذخیره پروژه ابتدا وارد حساب شو.");
      return;
    }
    pendingAction = null;
    open("ideaModal");
  };
  ["#startBtn", "#heroStart", "#featureStart", "#ctaStart"].forEach((selector) => {
    $(selector).addEventListener("click", start);
  });

  $("#mobileMenu").addEventListener("click", () => toast("برای مشاهده بخش‌ها از لینک‌های صفحه استفاده کن."));

  $$(".price-card button").forEach((button) => button.addEventListener("click", () => {
    if (button.dataset.plan === "free") {
      start();
      return;
    }
    if (!AppamAuth.hasSession()) {
      pendingAction = { type: "billing", planId: button.dataset.plan };
      authMode = "login";
      setAuthView("credentials");
      open("authModal");
      authMessage("برای خرید اشتراک ابتدا وارد حساب شو.");
      return;
    }
    location.href = "./billing.html?plan=" + encodeURIComponent(button.dataset.plan);
  }));

  function renderPlan(result, isRevision = false) {
    const plan = result.plan || result;
    const proposal = result.proposal || {};
    project.planId = plan.id || project.planId;
    project.planState = plan.state || "awaiting_approval";
    const outputs = plan.agent_results || {};
    const product = outputs.product;
    if (!product || typeof product !== "object" || !Array.isArray(product.target_users) ||
        !Array.isArray(product.mvp_features) || !Array.isArray(product.user_stories) ||
        !Array.isArray(product.acceptance_criteria) || !product.summary) {
      throw new Error("طرح دریافتی ناقص است؛ سرویس هوش مصنوعی باید یک طرح ساختاریافته و کامل برگرداند.");
    }
    const list = (items, renderItem) => "<ul>" + items.map(renderItem).join("") + "</ul>";
    const section = (label, value) => "<h4>" + label + "</h4><p>" +
      escapeHtml(String(value || "—")).replace(/\n/g, "<br>") + "</p>";
    const features = list(product.mvp_features, item =>
      "<li><b>" + escapeHtml(item.name) + "</b> — " + escapeHtml(item.description) +
      " <small>(" + escapeHtml(item.priority) + ")</small></li>");
    const stories = list(product.user_stories, item =>
      "<li><b>" + escapeHtml(item.role) + "</b>: " + escapeHtml(item.action) +
      "؛ " + escapeHtml(item.benefit) + "</li>");
    const criteria = list(product.acceptance_criteria, item => "<li>" + escapeHtml(item) + "</li>");
    const users = list(product.target_users, item => "<li>" + escapeHtml(item) + "</li>");
    const extras = [["معماری فنی", outputs.architect], ["طراحی تجربه کاربری", outputs.uiux]]
      .filter(([, value]) => value).map(([label, value]) =>
        section(label, typeof value === "string" ? value : JSON.stringify(value, null, 2))).join("");
    $("#planContent").innerHTML =
      "<h4>" + (isRevision ? "طرح بازنگری‌شده" : "طرح محصول تولیدشده با هوش مصنوعی") + "</h4>" +
      section("نام اپلیکیشن", product.app_name) +
      section("خلاصه محصول", proposal.summary || product.summary) +
      "<h4>کاربران هدف</h4>" + users +
      section("مسئله", product.problem) + section("راهکار", product.solution) +
      "<h4>امکانات نسخه اولیه (MVP)</h4>" + features +
      "<h4>سناریوهای کاربری</h4>" + stories +
      "<h4>معیارهای پذیرش و تست</h4>" + criteria +
      "<h4>فرضیات</h4>" + list(product.assumptions, item => "<li>" + escapeHtml(item) + "</li>") +
      "<h4>پرسش‌های باز</h4>" + list(product.open_questions, item => "<li>" + escapeHtml(item) + "</li>") +
      extras + "<p>پس از تأیید، ایجنت‌های Developer و QA سورس پروژه را تولید و بررسی می‌کنند.</p>";
    $("#chosenModel").textContent = plan.provider_model
      ? "مدل سرور: " + plan.provider_model
      : "مدل نهایی از تنظیمات امن سرور انتخاب می‌شود.";
    $("#approvePlan").disabled = false;
    $("#approvePlan").textContent = "✓ تأیید طرح و شروع ساخت";
    $("#changeBox").classList.remove("show");
  }

  $("#generatePlan").addEventListener("click", async () => {
    const button = $("#generatePlan");
    project = {
      name: $("#projectName").value.trim() || "پروژه جدید",
      idea: $("#projectIdea").value.trim(),
      model: "appam-managed",
      projectId: project.projectId || null,
      planId: null
    };
    if (project.idea.length < 20) {
      toast("لطفاً ایده‌ات را کمی بیشتر توضیح بده (حداقل ۲۰ کاراکتر).");
      return;
    }
    if (!AppamAuth.hasSession()) {
      close($("#ideaModal"));
      authMode = "login";
      setAuthView("credentials");
      open("authModal");
      authMessage("برای تولید و ذخیره طرح ابتدا وارد حساب شو.");
      return;
    }

    button.disabled = true;
    button.textContent = "در حال ذخیره و تحلیل ایده…";
    try {
      if (!project.projectId) {
        const created = await AppamAuth.request("projects", "v1/projects", {
          method: "POST",
          body: JSON.stringify({
            name: project.name,
            description: project.idea,
            platform: "android-kotlin"
          })
        });
        const saved = created && (created.project || created);
        if (!saved || !saved.id) throw new Error("سرویس پروژه شناسه معتبر برنگرداند.");
        project.projectId = saved.id;
      } else {
        await AppamAuth.request("projects", "v1/projects/" + encodeURIComponent(project.projectId), {
          method: "PATCH",
          body: JSON.stringify({ name: project.name, description: project.idea })
        });
      }

      button.textContent = "در حال تولید طرح با ایجنت‌های Appam…";
      const generated = await AppamAuth.request("orchestrator", "v1/plans", {
        method: "POST",
        body: JSON.stringify({
          project_id: project.projectId,
          idea: project.idea,
          model: "appam-managed",
          selected_agents: ["product", "architect", "uiux", "developer", "qa"]
        })
      });
      if (!generated || !generated.plan || !generated.plan.id) {
        throw new Error("Orchestrator طرح معتبر برنگرداند.");
      }
      renderPlan(generated);
      close($("#ideaModal"));
      open("planModal");
    } catch (error) {
      const suffix = project.projectId ? " پروژه با شناسه " + project.projectId + " ذخیره شده است؛ برای ادامه همین درخواست را دوباره بزن." : "";
      toast("تولید طرح کامل نشد: " + error.message + suffix);
    } finally {
      button.disabled = false;
      button.textContent = "ساخت طرح پیشنهادی ←";
    }
  });

  $("#approvePlan").addEventListener("click", async () => {
    if (!AppamAuth.hasSession()) {
      close($("#planModal"));
      authMode = "login";
      setAuthView("credentials");
      open("authModal");
      authMessage("برای شروع ساخت پروژه ابتدا وارد حساب شو.");
      return;
    }
    if (!project.projectId || !project.planId) {
      toast("طرح معتبری برای اجرا پیدا نشد. ایده را دوباره تحلیل کن.");
      return;
    }

    const button = $("#approvePlan");
    button.disabled = true;
    button.textContent = "ایجنت‌ها در حال تولید و بررسی کد هستند…";
    try {
      const applied = await AppamAuth.request(
        "orchestrator",
        "v1/plans/" + encodeURIComponent(project.planId) + "/approve",
        { method: "POST" }
      );
      const plan = applied && applied.plan;
      if (!plan || plan.state !== "applied") {
        throw new Error("اجرای طرح هنوز به وضعیت ذخیره‌شده نرسیده است.");
      }
      const versions = await AppamAuth.request(
        "projects",
        "v1/projects/" + encodeURIComponent(project.projectId) + "/versions?limit=1"
      );
      const latestVersion = versions && versions.items && versions.items[0];
      if (!latestVersion || !latestVersion.id) {
        throw new Error("کد تولید شد، اما نسخه ذخیره‌شده پروژه پیدا نشد.");
      }
      close($("#planModal"));
      location.href = "./studio.html?project_id=" + encodeURIComponent(project.projectId) +
        "&project_version_id=" + encodeURIComponent(latestVersion.id) +
        "&name=" + encodeURIComponent(project.name) +
        "&idea=" + encodeURIComponent(project.idea);
    } catch (error) {
      toast("اجرای طرح انجام نشد: " + error.message);
      button.disabled = false;
      button.textContent = "تلاش دوباره برای اجرای طرح";
    }
  });

  $("#changePlan").addEventListener("click", () => $("#changeBox").classList.add("show"));
  $("#submitChanges").addEventListener("click", async () => {
    const value = $("#changeText").value.trim();
    if (value.length < 5) {
      toast("لطفاً تغییرات موردنظرت را با جزئیات بیشتری بنویس.");
      return;
    }
    if (!project.planId) {
      toast("ابتدا باید طرح هوش مصنوعی تولید شده باشد.");
      return;
    }
    const button = $("#submitChanges");
    button.disabled = true;
    button.textContent = "در حال بازنگری طرح…";
    try {
      const result = await AppamAuth.request(
        "orchestrator",
        "v1/plans/" + encodeURIComponent(project.planId) + "/changes",
        { method: "POST", body: JSON.stringify({ feedback: value }) }
      );
      project.idea += "\n\nتغییرات درخواستی: " + value;
      renderPlan(result, true);
      $("#projectIdea").value = project.idea;
      $("#changeText").value = "";
      toast("طرح با بازخورد تو دوباره تولید شد.");
    } catch (error) {
      toast("بازنگری طرح ناموفق بود: " + error.message);
    } finally {
      button.disabled = false;
      button.textContent = "ارسال تغییرات";
    }
  });

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[character]));
  }

  readPendingChallenge();
  if (pendingChallenge && pendingChallenge.purpose === "signup") {
    setAuthView("verify");
  }
  refreshAuthState();
  if (new URLSearchParams(location.search).get("auth") === "login") {
    authMode = "login";
    setAuthView("credentials");
    open("authModal");
  }
})();