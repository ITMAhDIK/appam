(() => {
  "use strict";
  const $ = s => document.querySelector(s);
  const $$ = s => [...document.querySelectorAll(s)];
  let currentTab = "overview";
  const esc = value => String(value == null ? "" : value).replace(/[&<>"']/g, c =>
    ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const money = value => Number(value || 0).toLocaleString("fa-IR") + " ریال";
  const date = value => value ? new Date(Number(value) * 1000).toLocaleString("fa-IR") : "—";

  function message(text, bad=false) {
    const el=$("#alert"); el.textContent=text; el.classList.remove("hidden");
    el.style.background=bad?"#342022":"#13332d";
    el.style.borderColor=bad?"#8d4149":"#286f5d";
    window.setTimeout(()=>el.classList.add("hidden"),5000);
  }
  function showAuthGate(text) {
    $("#adminApp").classList.add("hidden");
    $("#authGate").classList.remove("hidden");
    const gateMessage = $("#gateMessage");
    if (gateMessage && text) gateMessage.textContent = text;
  }

  async function api(path, options={}) {
    const auth = window.AppamAuth;
    if (!auth) throw new Error("Identity auth client is unavailable.");
    if (!auth.hasSession() || !auth.getAccessToken()) {
      const error = new Error("ابتدا با حساب مدیر وارد Appam شو.");
      error.status = 401;
      showAuthGate(error.message);
      throw error;
    }
    const headers=Object.assign({},options.headers||{});
    if(options.body && !headers["Content-Type"]) headers["Content-Type"]="application/json";
    try {
      // The shared client attaches the current Identity Bearer token and
      // rotates expired access tokens through Identity before retrying.
      return await auth.request("admin",path,Object.assign({},options,{headers}));
    } catch(error) {
      if (error.status === 401) {
        auth.clearSession();
        showAuthGate("نشست ورود معتبر نیست یا منقضی شده است. دوباره وارد حساب مدیر شو.");
      } else if (error.status === 403) {
        showAuthGate("این حساب مجوز مدیر ندارد. با حساب دارای نقش Admin وارد شو.");
      }
      throw error;
    }
  }
  function stat(label,value) {
    return '<div class="stat-card"><span>'+esc(label)+'</span><b>'+esc(value)+'</b></div>';
  }
  function showTab(tab) {
    currentTab=tab;
    $$("#adminNav button").forEach(b=>b.classList.toggle("active",b.dataset.tab===tab));
    $$(".panel-section").forEach(p=>p.classList.toggle("active",p.dataset.panel===tab));
    const titles={overview:"نمای کلی پلتفرم",users:"مدیریت کاربران",models:"مدل‌های هوش مصنوعی",
      pricing:"تعرفه‌ها و قیمت‌ها",usage:"مصرف API",projects:"پروژه‌های کاربران",audit:"گزارش فعالیت"};
    $("#pageTitle").textContent=titles[tab]||"مدیریت";
    load(tab).catch(error=>message(error.message,true));
  }
  async function load(tab) {
    if(tab==="overview") await loadOverview();
    if(tab==="users") await loadUsers();
    if(tab==="models") await loadModels();
    if(tab==="pricing") await loadPricing();
    if(tab==="usage") await loadUsage();
    if(tab==="projects") await loadProjects();
    if(tab==="audit") await loadAudit();
  }
  async function loadOverview() {
    const d=await api("/v1/overview");
    $("#overviewStats").innerHTML=[
      stat("کاربران",d.users==null?"—":Number(d.users).toLocaleString("fa-IR")),
      stat("پروژه‌ها",d.projects==null?"—":Number(d.projects).toLocaleString("fa-IR")),
      stat("مدل فعال",d.enabled_models),stat("فراخوانی API",d.api_calls)
    ].join("");
    $("#overviewNotes").textContent="مصرف ثبت‌شده: "+
      Number(d.total_tokens||0).toLocaleString("fa-IR")+" توکن · برآورد هزینه: "+
      Number(d.estimated_cost_usd||0).toFixed(4)+" دلار · تعداد طرح‌ها: "+d.plans;
  }
  async function loadUsers() {
    const d=await api("/v1/users?limit=100");
    $("#usersRows").innerHTML=(d.items||[]).map(u=>
      '<tr><td>'+esc(u.id)+'</td><td>'+esc(u.contact)+'</td><td>'+
      (u.is_verified?"تأیید شده":"در انتظار")+'</td><td>'+(u.is_active?"فعال":"غیرفعال")+
      '</td><td>'+esc((u.roles||[]).join(", ")||"user")+'</td><td>'+date(u.created_at)+'</td><td>'+
      '<button class="table-action" data-user-status="'+esc(u.id)+'" data-enabled="'+(!u.is_active)+'">'+
      (u.is_active?"غیرفعال‌سازی":"فعال‌سازی")+'</button>'+
      ((u.roles||[]).includes("admin")
        ? '<button class="table-action danger" data-user-remove-role="'+esc(u.id)+'" data-role="admin">حذف نقش مدیر</button>'
        : '<button class="table-action" data-user-role="'+esc(u.id)+'" data-role="admin">ارتقای مدیر</button>')+
      '</td></tr>'
    ).join("")||'<tr><td colspan="7">کاربری یافت نشد.</td></tr>';
  }
  async function loadModels() {
    const d=await api("/v1/models");
    $("#modelsRows").innerHTML=(d.items||[]).map(m=>
      '<tr><td>'+esc(m.role)+'</td><td>'+esc(m.model_name)+'</td><td>'+
      esc(m.input_cost_usd_per_million)+'</td><td>'+esc(m.output_cost_usd_per_million)+
      '</td><td>'+(m.enabled?"فعال":"غیرفعال")+'</td><td>'+
      '<button class="table-action" data-model-role="'+esc(m.role)+'" data-enabled="'+(!m.enabled)+'">'+
      (m.enabled?"غیرفعال‌سازی":"فعال‌سازی")+'</button>'+
      '<button class="table-action" data-model-edit="'+esc(m.role)+'">ویرایش</button></td></tr>'
    ).join("")||'<tr><td colspan="6">مدلی ثبت نشده است.</td></tr>';
  }
  async function loadPricing() {
    const d=await api("/v1/pricing");
    $("#pricingCards").innerHTML=(d.plans||[]).map(p=>
      '<article class="price-item"><h3>'+esc(p.name)+'</h3><div class="amount">'+money(p.amount_rial)+
      '</div><small>'+Number(p.duration_days).toLocaleString("fa-IR")+' روز · '+
      (p.is_active?"فعال":"غیرفعال")+'</small><form data-plan-form="'+esc(p.id)+'">'+
      '<input name="name" value="'+esc(p.name)+'" aria-label="نام تعرفه">'+
      '<input name="amount_rial" type="number" min="1" value="'+esc(p.amount_rial)+'" aria-label="مبلغ ریال">'+
      '<input name="duration_days" type="number" min="1" value="'+esc(p.duration_days)+'" aria-label="مدت روز">'+
      '<label><input name="is_active" type="checkbox" '+(p.is_active?"checked":"")+'> فعال</label>'+
      '<button class="btn btn-primary" type="submit">ذخیره تعرفه</button></form></article>'
    ).join("")||"تعرفه‌ای ثبت نشده است.";
  }
  async function loadUsage() {
    const d=await api("/v1/usage?limit=100"), t=d.totals||{};
    $("#usageTotals").innerHTML=[
      stat("درخواست‌ها",t.calls||0),
      stat("ورودی / خروجی",Number(t.prompt_tokens||0).toLocaleString("fa-IR")+
        " / "+Number(t.completion_tokens||0).toLocaleString("fa-IR")),
      stat("کل توکن",Number(t.total_tokens||0).toLocaleString("fa-IR"))
    ].join("");
    $("#usageRows").innerHTML=(d.items||[]).map(x=>
      '<tr><td>'+date(x.created_at)+'</td><td>'+esc(x.user_id)+'</td><td>'+
      esc(x.project_id||"—")+'</td><td>'+esc(x.role)+'</td><td>'+esc(x.model_name)+
      '</td><td>'+Number(x.prompt_tokens).toLocaleString("fa-IR")+'</td><td>'+
      Number(x.completion_tokens).toLocaleString("fa-IR")+'</td><td>'+
      Number(x.cost_microusd).toLocaleString("fa-IR")+'</td><td>'+esc(x.usage_source)+'</td></tr>'
    ).join("")||'<tr><td colspan="9">هنوز مصرفی ثبت نشده است.</td></tr>';
  }
  async function loadProjects() {
    const d=await api("/v1/projects?limit=100");
    $("#projectsRows").innerHTML=(d.items||[]).map(p=>
      '<tr><td>'+esc(p.name)+'</td><td>'+esc(p.owner_id)+'</td><td>'+esc(p.platform)+
      '</td><td>'+esc(p.file_count)+'</td><td>'+esc(p.version_count)+'</td><td>'+
      date(p.updated_at)+'</td></tr>'
    ).join("")||'<tr><td colspan="6">پروژه‌ای ثبت نشده است.</td></tr>';
  }
  async function loadAudit() {
    const d=await api("/v1/audit?limit=100");
    $("#auditRows").innerHTML=(d.items||[]).map(x=>
      '<tr><td>'+date(x.created_at)+'</td><td>'+esc(x.actor_id)+'</td><td>'+
      esc(x.action)+'</td><td>'+esc(x.target_id)+'</td><td>'+esc(JSON.stringify(x.detail))+'</td></tr>'
    ).join("")||'<tr><td colspan="5">رویدادی ثبت نشده است.</td></tr>';
  }

  async function connectAdmin() {
    const button = $("#connectBtn");
    button.disabled = true;
    try {
      const auth = window.AppamAuth;
      if (!auth || !auth.hasSession()) {
        showAuthGate("برای ادامه، با حساب دارای نقش مدیر وارد Appam شو.");
        return;
      }

      // Restore the shared Identity session first. This calls /auth/me and
      // transparently rotates the access token when the refresh token is valid.
      const user = await auth.restoreSession();
      if (!user) {
        showAuthGate("نشست Identity پیدا نشد. ابتدا با حساب مدیر وارد شو.");
        return;
      }
      if (!Array.isArray(user.roles) || !user.roles.includes("admin")) {
        showAuthGate("حساب فعلی نقش Admin ندارد. با حساب مدیر وارد شو.");
        return;
      }

      // Verify that the independent Admin service is reachable through
      // Gateway and accepts this signed Identity access token.
      await api("/v1/models");
      $("#authGate").classList.add("hidden");
      $("#adminApp").classList.remove("hidden");
      const identityLabel = $("#adminIdentity");
      if (identityLabel) identityLabel.textContent = user.contact || user.id || "Administrator";
      message("اتصال به Admin Backend برقرار شد و نقش مدیر تأیید شد.");
      showTab("overview");
    } catch (error) {
      const detail = error && error.status === 403
        ? "این حساب مجوز مدیر ندارد. با حساب دارای نقش Admin وارد شو."
        : error && error.status === 401
          ? "نشست ورود معتبر نیست. دوباره وارد حساب مدیر شو."
          : "اتصال به Admin Backend از طریق Gateway ناموفق بود: " + (error.message || "خطای ناشناخته");
      showAuthGate(detail);
    } finally {
      button.disabled = false;
    }
  }

  $("#connectBtn").addEventListener("click", connectAdmin);
  $("#refreshBtn").addEventListener("click",()=>load(currentTab)
    .then(()=>message("اطلاعات به‌روزرسانی شد.")).catch(e=>message(e.message,true)));
  $$("#adminNav button").forEach(button=>button.addEventListener("click",()=>showTab(button.dataset.tab)));
  $$("[data-reload]").forEach(button=>button.addEventListener("click",()=>load(button.dataset.reload)
    .catch(e=>message(e.message,true))));
  $("#modelForm").addEventListener("submit",async event=>{
    event.preventDefault();
    try {
      await api("/v1/models/"+encodeURIComponent($("#modelRole").value),{method:"PUT",
        body:JSON.stringify({model_name:$("#modelName").value.trim(),
          input_cost_usd_per_million:Number($("#inputRate").value),
          output_cost_usd_per_million:Number($("#outputRate").value),
          enabled:$("#modelEnabled").checked})});
      message("تنظیم مدل ذخیره شد.");await loadModels();
    } catch(error) { message(error.message,true); }
  });
  document.addEventListener("click",async event=>{
    const user=event.target.closest("[data-user-status]");
    const userRoleRemove=event.target.closest("[data-user-remove-role]");
    const role=event.target.closest("[data-user-role]");
    const model=event.target.closest("[data-model-role]");
    const edit=event.target.closest("[data-model-edit]");
    try {
      if(user){await api("/v1/users/"+encodeURIComponent(user.dataset.userStatus)+"/status",
        {method:"PATCH",body:JSON.stringify({enabled:user.dataset.enabled==="true"})});
        await loadUsers();message("وضعیت کاربر تغییر کرد.");}
      if(role){await api("/v1/users/"+encodeURIComponent(role.dataset.userRole)+"/role",
        {method:"PUT",body:JSON.stringify({role:role.dataset.role})});await loadUsers();message("نقش کاربر تغییر کرد.");}
      if(userRoleRemove){await api("/v1/users/"+encodeURIComponent(userRoleRemove.dataset.userRemoveRole)+
        "/role/"+encodeURIComponent(userRoleRemove.dataset.role),{method:"DELETE"});
        await loadUsers();message("نقش مدیر حذف شد.");}
      if(model){await api("/v1/models/"+encodeURIComponent(model.dataset.modelRole)+"/status",
        {method:"PATCH",body:JSON.stringify({enabled:model.dataset.enabled==="true"})});
        await loadModels();message("وضعیت مدل تغییر کرد.");}
      if(edit){const d=await api("/v1/models"), m=(d.items||[]).find(x=>x.role===edit.dataset.modelEdit);
        if(m){$("#modelRole").value=m.role;$("#modelName").value=m.model_name;
          $("#inputRate").value=m.input_cost_usd_per_million;
          $("#outputRate").value=m.output_cost_usd_per_million;$("#modelEnabled").checked=!!m.enabled;
          showTab("models");}}
    } catch(error) { message(error.message,true); }
  });
  document.addEventListener("submit",async event=>{
    const form=event.target.closest("[data-plan-form]");if(!form)return;event.preventDefault();
    try {
      const f=new FormData(form);
      await api("/v1/pricing/"+encodeURIComponent(form.dataset.planForm),{method:"PUT",
        body:JSON.stringify({name:f.get("name"),amount_rial:Number(f.get("amount_rial")),
          duration_days:Number(f.get("duration_days")),is_active:f.get("is_active")==="on"})});
      message("تعرفه به‌روزرسانی شد.");await loadPricing();
    } catch(error) { message(error.message,true); }
  });
  // Never trust a manually pasted token or a stale admin-only cache.
  // Restore the shared Identity session and verify the Admin Backend before
  // rendering any privileged dashboard data.
  connectAdmin();
})();