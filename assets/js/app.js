(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => [...document.querySelectorAll(s)];
  const toast = (message) => { const el=$("#toast"); el.textContent=message; el.classList.add("show"); clearTimeout(window.__toastTimer); window.__toastTimer=setTimeout(()=>el.classList.remove("show"),3200); };
  const open = (id) => { $("#"+id).classList.add("open"); document.body.style.overflow="hidden"; };
  const close = (el) => { el.classList.remove("open"); if(!$(".modal-backdrop.open")) document.body.style.overflow=""; };
  $$("[data-close]").forEach(b=>b.addEventListener("click",()=>close(b.closest(".modal-backdrop"))));
  $$(".modal-backdrop").forEach(m=>m.addEventListener("click",e=>{if(e.target===m)close(m)}));
  const start = () => open("ideaModal");
  ["#startBtn","#heroStart","#featureStart","#ctaStart"].forEach(s=>$(s).addEventListener("click",start));
  $("#loginBtn").addEventListener("click",()=>open("authModal"));
  $("#mobileMenu").addEventListener("click",()=>toast("برای مشاهده بخش‌ها از لینک‌های صفحه استفاده کن."));
  let authMode="login";
  $$("[data-auth]").forEach(b=>b.addEventListener("click",()=>{authMode=b.dataset.auth;$$("[data-auth]").forEach(x=>x.classList.toggle("active",x===b));$("#authTitle").textContent=authMode==="login"?"به Appam خوش آمدی":"حساب Appam بساز";$("#authSubmit").textContent=authMode==="login"?"ورود نمایشی":"ثبت‌نام نمایشی";}));
  $("#authSubmit").addEventListener("click",()=>{if(!$("#authIdentity").value.trim()||!$("#authPassword").value.trim()){toast("لطفاً اطلاعات ورود را کامل کن.");return;}close($("#authModal"));toast("این نسخه رابط نمایشی است؛ احراز هویت در فاز اتصال Backend فعال می‌شود.");});
  $(".price-card button").forEach(b=>b.addEventListener("click",()=>{
    if(b.dataset.plan==="free"){start();return;}
    location.href="./billing.html?plan="+encodeURIComponent(b.dataset.plan);
  }));
  let project={name:"",idea:"",model:""};
  $("#generatePlan").addEventListener("click",()=>{
    project={name:$("#projectName").value.trim()||"پروژه جدید",idea:$("#projectIdea").value.trim(),model:$("#modelSelect").value};
    if(project.idea.length<20){toast("لطفاً ایده‌ات را کمی بیشتر توضیح بده (حداقل ۲۰ کاراکتر).");return;}
    close($("#ideaModal"));
    $("#chosenModel").textContent=project.model;
    $("#planContent").innerHTML='<h4>هدف محصول</h4><p>'+escapeHtml(project.idea)+'</p><h4>تیم پیشنهادی ایجنت‌ها</h4><ul><li>Product Agent — استخراج نیازمندی‌ها و سناریوهای کاربر</li><li>Architect Agent — معماری Android با Kotlin و طراحی داده</li><li>UI/UX Agent — طراحی صفحات فارسی و راست‌چین</li><li>Developer Agent — پیاده‌سازی اپلیکیشن و منطق کسب‌وکار</li><li>QA Agent — تست واحد، یکپارچگی و رابط کاربری</li><li>Debugger Agent — تحلیل لاگ‌ها و رفع خطا</li><li>Release Agent — ساخت APK قابل نصب و آماده‌سازی خروجی</li></ul><h4>مراحل تحویل</h4><p>طراحی اولیه ← پیاده‌سازی ← پیش‌نمایش و اصلاح ← تست ← ساخت APK و بسته سورس</p>';
    open("planModal");
  });
  $("#approvePlan").addEventListener("click",()=>{close($("#planModal"));location.href="./studio.html?name="+encodeURIComponent(project.name)+"&idea="+encodeURIComponent(project.idea);});
  $("#changePlan").addEventListener("click",()=>$("#changeBox").classList.add("show"));
  $("#submitChanges").addEventListener("click",()=>{const v=$("#changeText").value.trim();if(!v){toast("لطفاً تغییرات موردنظرت را بنویس.");return;}project.idea+="\n\nتغییرات درخواستی: "+v;$("#changeBox").classList.remove("show");$("#changeText").value="";toast("تغییرات ثبت شد. طرح جدید باید توسط Orchestrator تولید شود.");});
  function escapeHtml(s){return s.replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
})();