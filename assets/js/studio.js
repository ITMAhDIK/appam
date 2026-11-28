(() => {
 "use strict";
 const $=s=>document.querySelector(s),params=new URLSearchParams(location.search);
 const name=params.get("name")||"پروژه جدید",idea=params.get("idea")||"";
 const projectId=params.get("project_id")||params.get("projectId")||"";
 const apiBase=((window.APPAM_CONFIG&&window.APPAM_CONFIG.apiBase)||localStorage.getItem("appam.apiBase")||"").replace(/\/+$/,"");
 const token=(window.AppamAuth&&window.AppamAuth.getAccessToken())||sessionStorage.getItem("appam.accessToken")||"";
 let previewSession=null,streamController=null,selectedDevice="phone";
 $("#projectTitle").textContent=name;$("#treeProjectName").textContent=name.toLowerCase().replace(/\s+/g,"-");$("#chatProjectName").textContent=name;
 $("#previewFrame").srcdoc=emptyDocument("برای اتصال پیش‌نمایش زنده، Studio را با project_id باز کن و ابتدا با حساب خودت وارد شو تا نشست امن مرورگر به‌صورت خودکار استفاده شود.");
 const toast=m=>{const el=$("#studioToast");el.textContent=m;el.classList.add("show");clearTimeout(window.__st);window.__st=setTimeout(()=>el.classList.remove("show"),3200);};
 const logs=(msg,cls="log-info")=>{const p=document.createElement("p"),t=document.createElement("i"),s=document.createElement("span");t.textContent="["+new Date().toLocaleTimeString("fa-IR")+"] ";s.className=cls;s.textContent=msg;p.append(t,s);$("#terminalContent").append(p);$("#terminalContent").scrollTop=$("#terminalContent").scrollHeight;};
 function emptyDocument(message){return '<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>*{box-sizing:border-box}body{margin:0;padding:26px 18px;background:#f4f6fb;color:#26354b;font-family:Tahoma,Arial,sans-serif;line-height:2}section{background:white;padding:20px;border-radius:16px;box-shadow:0 8px 28px #152c5212}h2{font-size:18px}p{font-size:13px;color:#6d7890}</style><section><h2>پیش‌نمایش زنده Appam</h2><p>'+escapeHtml(message)+'</p></section></html>';}
 function escapeHtml(v){return String(v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
 function authHeaders(){return {"Authorization":"Bearer "+(window.AppamAuth.getAccessToken()||token),"Content-Type":"application/json"};}
 async function api(path,options={}){if(!window.AppamAuth)throw new Error("Auth client is unavailable.");const data=await window.AppamAuth.request("preview",path,options);return {ok:true,status:200,json:async()=>data,text:async()=>typeof data==="string"?data:JSON.stringify(data)};}
 function setPreviewStatus(label,ok=true){$("#previewStatusText").textContent=label;$("#previewStatusDot").style.background=ok?"#52d6a0":"#edc879";}
 async function loadPreviewDocument(){if(!previewSession)return;const path=previewSession.document_url+"?device="+selectedDevice;const response=await fetch(apiBase+"/preview"+path,{headers:{"Authorization":"Bearer "+(window.AppamAuth.getAccessToken()||token),"Accept":"text/html"}});if(!response.ok)throw new Error("Preview document HTTP "+response.status);$("#previewFrame").srcdoc=await response.text();$("#previewRevision").textContent="نسخه "+previewSession.revision+" · "+previewSession.project_version_id.slice(0,8);}
 async function consumeEvents(){
  if(!previewSession||streamController)return;streamController=new AbortController();
  try{
   const r=await fetch(apiBase+"/preview"+previewSession.events_url,{headers:{"Authorization":"Bearer "+(window.AppamAuth.getAccessToken()||token),"Accept":"text/event-stream"},signal:streamController.signal});
   if(!r.ok||!r.body)throw new Error("جریان رویداد پیش‌نمایش در دسترس نیست.");
   const reader=r.body.getReader(),decoder=new TextDecoder();let buffer="";
   while(true){const part=await reader.read();if(part.done)break;buffer+=decoder.decode(part.value,{stream:true});let split;
    while((split=buffer.indexOf("\n\n"))>=0){const block=buffer.slice(0,split);buffer=buffer.slice(split+2);let ev="message",data="";
     for(const line of block.split(/\r?\n/)){if(line.startsWith("event:"))ev=line.slice(6).trim();if(line.startsWith("data:"))data+=line.slice(5).trim();}
     if(ev==="update"){try{previewSession=JSON.parse(data);await loadPreviewDocument();setPreviewStatus("پیش‌نمایش زنده · متصل");logs("Workspace revision synchronized: "+previewSession.project_version_id,"log-success");}catch(e){logs("Preview refresh failed: "+e.message,"log-warn");}}
     else if(ev==="error"){setPreviewStatus("نیازمند همگام‌سازی",false);logs("Preview stream: "+data,"log-warn");}
    }
   }
  }catch(e){if(e.name!=="AbortError"){setPreviewStatus("اتصال قطع شد",false);logs("Preview event stream disconnected: "+e.message,"log-warn");}}
  finally{streamController=null;}
 }
 async function connectPreview(){
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){setPreviewStatus("در انتظار اتصال",false);logs("Preview Engine requires a project_id and an active Appam login session.","log-warn");return;}
  try{setPreviewStatus("در حال اتصال",false);const r=await api("/v1/previews",{method:"POST",body:JSON.stringify({project_id:projectId,device:selectedDevice})});previewSession=(await r.json()).session;await loadPreviewDocument();setPreviewStatus("پیش‌نمایش زنده · متصل");logs("Preview session connected · version "+previewSession.project_version_id,"log-success");consumeEvents();}
  catch(e){setPreviewStatus("اتصال ناموفق",false);$("#previewFrame").srcdoc=emptyDocument("اتصال به Preview Engine ناموفق بود: "+e.message);logs("Preview Engine: "+e.message,"log-warn");toast("اتصال پیش‌نمایش ناموفق بود: "+e.message);}
 }
 if(idea){const p=document.createElement("p"),box=document.createElement("div"),avatar=document.createElement("span"),inner=document.createElement("div"),small=document.createElement("small");p.textContent="شرح اولیه: "+idea;box.className="message assistant";avatar.className="message-avatar";avatar.textContent="✦";small.textContent="خلاصه درخواست";inner.append(small,p);box.append(avatar,inner);$("#chatMessages").append(box);}
 $("#chatForm").addEventListener("submit",e=>{e.preventDefault();const value=$("#chatInput").value.trim();if(!value)return;appendMessage("تو",value,"user");$("#chatInput").value="";appendMessage("دستیار Appam","درخواستت ثبت شد؛ اتصال ویرایش AI در این فاز فعال نشده است.","assistant");logs("User requested: "+value.slice(0,110));logs("AI chat pipeline is not connected in Preview Engine.","log-warn");});
 function appendMessage(who,text,kind){const wrap=document.createElement("div"),inner=document.createElement("div"),small=document.createElement("small"),p=document.createElement("p");wrap.className="message "+kind;small.textContent=who;p.textContent=text;inner.append(small,p);if(kind==="assistant"){const a=document.createElement("span");a.className="message-avatar";a.textContent="✦";wrap.append(a);}wrap.append(inner);$("#chatMessages").append(wrap);$("#chatMessages").scrollTop=$("#chatMessages").scrollHeight;}
 document.querySelectorAll("[data-prompt]").forEach(b=>b.addEventListener("click",()=>{$("#chatInput").value=b.dataset.prompt;$("#chatInput").focus();}));
 document.querySelectorAll("[data-file]").forEach(b=>b.addEventListener("click",()=>{document.querySelectorAll("[data-file]").forEach(x=>x.classList.remove("active"));b.classList.add("active");$("#selectedFile").textContent=b.dataset.file;toast("فایل "+b.dataset.file+" انتخاب شد.");}));
 $("#buildBtn").addEventListener("click",()=>{logs("Build requested — Android Build integration is separate from design preview.","log-warn");toast("ساخت APK از سرویس Android Build انجام می‌شود.");});
 $("#saveBtn").addEventListener("click",()=>toast("ذخیره تغییرات از طریق Workspace Service انجام می‌شود."));
 $("#refreshPreview").addEventListener("click",async()=>{if(!previewSession){toast("ابتدا پروژه را به Preview Engine متصل کن.");return;}try{const r=await api("/v1/previews/"+previewSession.id+"/refresh",{method:"POST"}),result=await r.json();previewSession=result.session;if(result.changed)logs("Preview synchronized to latest workspace revision.","log-success");await loadPreviewDocument();toast(result.changed?"پیش‌نمایش به‌روز شد.":"پیش‌نمایش از آخرین نسخه استفاده می‌کند.");}catch(e){toast("به‌روزرسانی پیش‌نمایش ناموفق بود: "+e.message);}});
 $("#clearLogs").addEventListener("click",()=>{$("#terminalContent").replaceChildren();logs("Console cleared.");});
 $("#newChat").addEventListener("click",()=>{$("#chatMessages").replaceChildren();appendMessage("دستیار Appam","گفتگوی جدید آماده است. چه تغییری در پروژه می‌خواهی؟","assistant");});
 document.querySelectorAll(".device").forEach(b=>b.addEventListener("click",async()=>{selectedDevice=b.dataset.device||"phone";document.querySelectorAll(".device").forEach(x=>x.classList.toggle("active",x===b));document.querySelector(".android-phone").classList.toggle("tablet-preview",selectedDevice==="tablet");if(previewSession){try{await loadPreviewDocument();}catch(e){logs("Device preview failed: "+e.message,"log-warn");}}}));
 connectPreview();window.addEventListener("beforeunload",()=>{if(streamController)streamController.abort();});
})();