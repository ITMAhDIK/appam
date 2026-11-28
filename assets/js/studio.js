(() => {
 const $=s=>document.querySelector(s);
 const params=new URLSearchParams(location.search);
 const name=params.get("name")||"پروژه جدید";
 const idea=params.get("idea")||"";
 $("#projectTitle").textContent=name;
 $("#treeProjectName").textContent=name.toLowerCase().replace(/\s+/g,"-");
 $("#chatProjectName").textContent=name;
 $("#mockAppName").textContent=name;
 const toast=m=>{const el=$("#studioToast");el.textContent=m;el.classList.add("show");clearTimeout(window.__st);window.__st=setTimeout(()=>el.classList.remove("show"),3000)};
 const logs=(msg,cls="log-info")=>{const p=document.createElement("p");const t=document.createElement("i");t.textContent="[09:42:18] ";const s=document.createElement("span");s.className=cls;s.textContent=msg;p.append(t,s);$("#terminalContent").append(p);$("#terminalContent").scrollTop=$("#terminalContent").scrollHeight;};
 if(idea){const p=document.createElement("p");p.textContent="شرح اولیه: "+idea;const box=document.createElement("div");box.className="message assistant";const avatar=document.createElement("span");avatar.className="message-avatar";avatar.textContent="✦";const inner=document.createElement("div");const small=document.createElement("small");small.textContent="خلاصه درخواست";inner.append(small,p);box.append(avatar,inner);$("#chatMessages").append(box);}
 $("#chatForm").addEventListener("submit",e=>{e.preventDefault();const value=$("#chatInput").value.trim();if(!value)return;appendMessage("تو",value,"user");$("#chatInput").value="";appendMessage("دستیار Appam","درخواستت در این نمونه ثبت شد. پس از اتصال مدل هوش مصنوعی، Orchestrator آن را به ایجنت مناسب می‌فرستد و تغییرات را روی نسخه پروژه اعمال می‌کند.","assistant");logs("User requested: "+value.slice(0,110));logs("AI Orchestrator is not connected in this preview.","log-warn");});
 function appendMessage(who,text,kind){const wrap=document.createElement("div");wrap.className="message "+kind;const inner=document.createElement("div");const small=document.createElement("small");small.textContent=who;const p=document.createElement("p");p.textContent=text;inner.append(small,p);if(kind==="assistant"){const a=document.createElement("span");a.className="message-avatar";a.textContent="✦";wrap.append(a);}wrap.append(inner);$("#chatMessages").append(wrap);$("#chatMessages").scrollTop=$("#chatMessages").scrollHeight;}
 document.querySelectorAll("[data-prompt]").forEach(b=>b.addEventListener("click",()=>{$("#chatInput").value=b.dataset.prompt;$("#chatInput").focus();}));
 document.querySelectorAll("[data-file]").forEach(b=>b.addEventListener("click",()=>{document.querySelectorAll("[data-file]").forEach(x=>x.classList.remove("active"));b.classList.add("active");$("#selectedFile").textContent=b.dataset.file;toast("فایل "+b.dataset.file+" انتخاب شد؛ ویرایشگر کد در فاز بعد اضافه می‌شود.");}));
 $("#buildBtn").addEventListener("click",()=>{logs("Build requested — Android Build service unavailable.","log-warn");toast("سرویس Build هنوز متصل نیست؛ APK واقعی ساخته نشده است.");});
 $("#saveBtn").addEventListener("click",()=>toast("ذخیره‌سازی دائمی بعد از اتصال Project Service فعال می‌شود."));
 $("#refreshPreview").addEventListener("click",()=>toast("پیش‌نمایش نمونه تازه شد."));
 $("#clearLogs").addEventListener("click",()=>{$("#terminalContent").replaceChildren();logs("Console cleared.");});
 $("#newChat").addEventListener("click",()=>{$("#chatMessages").replaceChildren();appendMessage("دستیار Appam","گفتگوی جدید آماده است. چه تغییری در پروژه می‌خواهی؟","assistant");});
 document.querySelectorAll(".device").forEach(b=>b.addEventListener("click",()=>{document.querySelectorAll(".device").forEach(x=>x.classList.remove("active"));b.classList.add("active");toast("حالت پیش‌نمایش: "+b.textContent.trim());}));
})();
