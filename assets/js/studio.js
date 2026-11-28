(() => {
 "use strict";
 const $=s=>document.querySelector(s),params=new URLSearchParams(location.search);
 const name=params.get("name")||"پروژه جدید",idea=params.get("idea")||"";
 const projectId=params.get("project_id")||params.get("projectId")||"";
 let selectedVersionId=params.get("project_version_id")||params.get("version_id")||"";
 const apiBase=((window.APPAM_CONFIG&&window.APPAM_CONFIG.apiBase)||localStorage.getItem("appam.apiBase")||"").replace(/\/+$/,"");
 const token=(window.AppamAuth&&window.AppamAuth.getAccessToken())||sessionStorage.getItem("appam.accessToken")||"";
 let previewSession=null,streamController=null,selectedDevice="phone";
 let chatSubmitting=false;
 let conversationId=params.get("conversation_id")||"";
 let chatMode="edit";
 $("#projectTitle").textContent=name;$("#treeProjectName").textContent=name.toLowerCase().replace(/\s+/g,"-");$("#chatProjectName").textContent=name;
 $("#previewFrame").srcdoc=emptyDocument("برای اتصال پیش‌نمایش زنده، Studio را با project_id باز کن و ابتدا با حساب خودت وارد شو تا نشست امن مرورگر به‌صورت خودکار استفاده شود.");
 const toast=m=>{const el=$("#studioToast");el.textContent=m;el.classList.add("show");clearTimeout(window.__st);window.__st=setTimeout(()=>el.classList.remove("show"),3200);};
 const logs=(msg,cls="log-info")=>{const p=document.createElement("p"),t=document.createElement("i"),s=document.createElement("span");t.textContent="["+new Date().toLocaleTimeString("fa-IR")+"] ";s.className=cls;s.textContent=msg;p.append(t,s);$("#terminalContent").append(p);$("#terminalContent").scrollTop=$("#terminalContent").scrollHeight;};
 function emptyDocument(message){return '<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>*{box-sizing:border-box}body{margin:0;padding:26px 18px;background:#f4f6fb;color:#26354b;font-family:Tahoma,Arial,sans-serif;line-height:2}section{background:white;padding:20px;border-radius:16px;box-shadow:0 8px 28px #152c5212}h2{font-size:18px}p{font-size:13px;color:#6d7890}</style><section><h2>پیش‌نمایش زنده Appam</h2><p>'+escapeHtml(message)+'</p></section></html>';}
 function escapeHtml(v){return String(v).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));}
 function authHeaders(){return {"Authorization":"Bearer "+(window.AppamAuth.getAccessToken()||token),"Content-Type":"application/json"};}
 async function api(path,options={}){if(!window.AppamAuth)throw new Error("Auth client is unavailable.");const data=await window.AppamAuth.request("preview",path,options);return {ok:true,status:200,json:async()=>data,text:async()=>typeof data==="string"?data:JSON.stringify(data)};}
 async function serviceApi(service,path,options={}){if(!window.AppamAuth)throw new Error("Auth client is unavailable.");return window.AppamAuth.request(service,path,options);}
 async function assertBuildServiceReady(){
  const health=await serviceApi("build","health");
  if(!health||health.status!=="ok"||health.executor!=="kubernetes"){
   const reason=health&&health.status==="degraded"
    ?"سرویس Build اجرا شده اما Kubernetes Worker یا تنظیمات ذخیره‌سازی آن آماده نیست."
    :"سرویس Build وضعیت آماده اعلام نکرد.";
   throw new Error(reason+" ساخت APK آغاز نشد؛ هیچ فایل ساختگی تحویل داده نمی‌شود.");
  }
  return health;
 }
 async function resolveBuildVersion(){
  if(selectedVersionId)return selectedVersionId;
  if(!projectId)throw new Error("شناسه پروژه در آدرس Studio موجود نیست.");
  const data=await serviceApi("projects","v1/projects/"+encodeURIComponent(projectId)+"/versions?limit=1");
  const latest=data&&data.items&&data.items[0];
  if(!latest||!latest.id)throw new Error("نسخه‌ای از پروژه برای ساخت APK پیدا نشد.");
  selectedVersionId=latest.id;
  return selectedVersionId;
 }
 async function downloadBuildArtifact(buildId){
  const response=await window.AppamAuth.requestRaw("build","v1/builds/"+encodeURIComponent(buildId)+"/artifact");
  const contentType=response.headers.get("content-type")||"";
  if(!contentType.includes("application/vnd.android.package-archive"))throw new Error("پاسخ Build Service فایل APK معتبر نیست.");
  const blob=await response.blob();
  if(!blob||blob.size<=0)throw new Error("فایل APK خالی است و قابل دانلود نیست.");
  const objectUrl=URL.createObjectURL(blob);
  const link=document.createElement("a");
  link.href=objectUrl;link.download="app-debug.apk";document.body.append(link);link.click();link.remove();
  setTimeout(()=>URL.revokeObjectURL(objectUrl),30000);
  toast("دانلود APK آغاز شد.");
 }
 async function pollBuild(buildId){
  let lastLogs="",attempts=0;
  const terminal=new Set(["succeeded","failed","timed_out","cancelled"]);
  while(attempts<600){
   await new Promise(resolve=>setTimeout(resolve,3000));attempts++;
   const data=await serviceApi("build","v1/builds/"+encodeURIComponent(buildId));
   const build=data.build||data;
   const labels={queued:"در صف ساخت",running:"در حال ساخت APK",succeeded:"ساخت موفق",failed:"ساخت ناموفق",timed_out:"زمان ساخت به پایان رسید",cancelled:"ساخت لغو شد"};
   setPreviewStatus(labels[build.status]||"وضعیت ساخت: "+build.status,build.status==="succeeded");
   if(build.status==="succeeded"){
    if(!build.artifact||!Number(build.artifact.size_bytes)||! /^[a-f0-9]{64}$/i.test(String(build.artifact.sha256||"")))
     throw new Error("Build Service موفقیت را اعلام کرد اما مشخصات معتبر APK برنگرداند.");
    logs("Android Build completed. APK size: "+Number(build.artifact.size_bytes).toLocaleString("en-US")+" bytes · SHA-256: "+build.artifact.sha256,"log-success");
    $("#downloadBuild").hidden=false;
    $("#downloadBuild").onclick=()=>downloadBuildArtifact(buildId).catch(error=>toast("دانلود APK ناموفق بود: "+error.message));
    $("#buildBtn").disabled=false;$("#buildBtn").textContent="ساخت APK دوباره ↓";
    return build;
   }
   if(terminal.has(build.status)){
    logs("Android Build "+build.status+": "+(build.error||"بدون جزئیات خطا"),"log-warn");
    $("#buildBtn").disabled=false;$("#buildBtn").textContent="تلاش دوباره برای ساخت APK";
    throw new Error("ساخت APK با وضعیت "+build.status+" متوقف شد: "+(build.error||"جزئیات بیشتری موجود نیست."));
   }
   if(attempts%3===0){
    try{
     const logData=await serviceApi("build","v1/builds/"+encodeURIComponent(buildId)+"/logs");
     const textValue=String(logData.logs||"");
     if(textValue&&textValue!==lastLogs){const delta=textValue.startsWith(lastLogs)?textValue.slice(lastLogs.length):textValue;lastLogs=textValue;if(delta.trim())logs(delta.trim().slice(-5000),"log-info");}
    }catch(error){logs("Build log polling: "+error.message,"log-warn");}
   }
  }
  $("#buildBtn").disabled=false;$("#buildBtn").textContent="مشاهده وضعیت ساخت";
  throw new Error("مهلت انتظار برای ساخت APK به پایان رسید؛ وضعیت ساخت را در گزارش‌ها بررسی کن.");
 }
 async function startAndroidBuild(){
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){toast("برای ساخت APK باید وارد حساب شوی.");return;}
  const button=$("#buildBtn");
  button.disabled=true;button.textContent="در حال بررسی سرویس ساخت…";$("#downloadBuild").hidden=true;
  try{
   if($("#sourceEditorContent").dataset.dirty==="true"){
    logs("Unsaved source changes detected; creating a new immutable Workspace version before building.","log-info");
    await saveCurrentSourceFile({silent:true});
   }
   await assertBuildServiceReady();
   const versionId=await resolveBuildVersion();
   const created=await serviceApi("build","v1/builds",{
    method:"POST",
    body:JSON.stringify({project_id:projectId,project_version_id:versionId,variant:"debug",platform:"android"})
   });
   const buildId=created&&created.id;
   if(!buildId)throw new Error("سرویس Build شناسه درخواست را برنگرداند.");
   logs("Android Build queued · "+buildId,"log-success");
   button.textContent="در حال ساخت APK…";
   await pollBuild(buildId);
  }catch(error){
   logs("Android Build request failed: "+error.message,"log-warn");
   const message=/API Gateway|apiBase|آدرس API/i.test(error.message)
    ?"آدرس API Gateway برای نسخه وب تنظیم نشده است؛ متغیر APPAM_API_BASE در تنظیمات مخزن GitHub را بررسی کن."
    :error.message;
   toast("ساخت APK انجام نشد: "+message);
   button.disabled=false;button.textContent="تلاش دوباره برای ساخت APK";
  }
 }
 function setPreviewStatus(label,ok=true){$("#previewStatusText").textContent=label;$("#previewStatusDot").style.background=ok?"#52d6a0":"#edc879";}
 let runtimeCapabilities=null,runtimeSession=null,runtimeSocket=null,runtimePointer=null;
 async function checkEmulatorCapabilities(){
  const detail=$("#emulatorCapabilityDetail");
  if(detail)detail.textContent="در حال بررسی Android Emulator، ADB و KVM…";
  try{
   runtimeCapabilities=await serviceApi("runtime","v1/runtime/capabilities");
   const ready=Boolean(runtimeCapabilities&&runtimeCapabilities.status==="ready"&&
    runtimeCapabilities.android_emulator===true&&runtimeCapabilities.apk_execution===true&&
    runtimeCapabilities.screen_stream===true&&runtimeCapabilities.touch_input===true);
   if(detail)detail.textContent=ready?(runtimeCapabilities.acceleration_mode==="kvm"?"Runtime آماده است؛ KVM و ADB فعال‌اند.":"Runtime توسعه آماده است؛ Emulator با شتاب‌دهی نرم‌افزاری اجرا می‌شود."):(runtimeCapabilities.message||"Runtime برای اجرای Emulator آماده نیست.");
   const tab=$("#emulatorTab");
   if(tab){tab.disabled=!ready;tab.textContent=ready?"Android Emulator":"Android Emulator · غیرفعال";}
   return ready;
  }catch(error){
   runtimeCapabilities=null;
   if(detail)detail.textContent="وضعیت Emulator قابل دریافت نیست: "+error.message;
   const tab=$("#emulatorTab");if(tab){tab.disabled=true;tab.title="وضعیت Runtime قابل دریافت نیست";}
   return false;
  }
 }
 function setRuntimeMode(mode){
  const emulator=mode==="emulator";
  if(emulator&&!(runtimeSession&&runtimeCapabilities&&runtimeCapabilities.android_emulator&&runtimeCapabilities.apk_execution&&runtimeCapabilities.screen_stream&&runtimeCapabilities.touch_input)){
   toast("ابتدا از دکمه Run یک APK واقعی را روی Emulator اجرا کن.");
   mode="design";
  }
  const active=mode==="emulator";
  document.querySelectorAll("[data-runtime-tab]").forEach(button=>button.classList.toggle("active",button.dataset.runtimeTab===mode));
  $(".preview-stage").classList.toggle("emulator-mode",active);
  $("#runtimeViewport").hidden=!active;
  $("#emulatorUnavailable").hidden=active||Boolean(runtimeCapabilities&&runtimeCapabilities.android_emulator);
  $(".android-phone").hidden=active;
  $("#previewModeDescription").textContent=active?"صفحه واقعی Android Emulator · لمس فعال":"رندر امن appam.preview.json · بدون اجرای APK";
  $("#previewModeLabel").textContent=active?"Android Emulator · اجرای واقعی":"حالت طراحی · بدون اجرای APK";
 }
 async function waitForRuntimeSession(sessionId){
  const bootSeconds=Number(runtimeCapabilities&&runtimeCapabilities.boot_timeout_seconds||180);
  const deadline=Date.now()+(Math.max(180,bootSeconds)*1000)+420000;
  while(Date.now()<deadline){
   const result=await serviceApi("runtime","v1/runtime/sessions/"+encodeURIComponent(sessionId));
   const session=result.session||result;
   if(session.status==="running")return session;
   if(["failed","interrupted","stopped"].includes(session.status)){
    throw new Error("اجرای Emulator ناموفق بود: "+(session.error||session.status));
   }
   $("#runtimeStreamStatus").textContent="در حال راه‌اندازی Android… "+session.status;
   await new Promise(resolve=>setTimeout(resolve,2000));
  }
  throw new Error("Android Emulator در مهلت تعیین‌شده آماده نشد.");
 }
 function runtimeWebSocketUrl(sessionId){
  const address=new URL(apiBase+"/runtime/v1/runtime/sessions/"+encodeURIComponent(sessionId)+"/stream",location.href);
  address.protocol=address.protocol==="https:"?"wss:":"ws:";
  return address.toString();
 }
 async function connectRuntimeStream(sessionId){
  if(runtimeSocket){runtimeSocket.close();runtimeSocket=null;}
  if(!window.AppamAuth||typeof window.AppamAuth.refreshSession!=="function"||
     !(await window.AppamAuth.refreshSession())){
   throw new Error("نشست ورود منقضی شده است؛ دوباره وارد حساب شو و اتصال Emulator را برقرار کن.");
  }
  const canvas=$("#runtimeScreen"),context=canvas.getContext("2d");
  $("#runtimeStreamStatus").textContent="در حال اتصال به تصویر زنده…";
  const socket=new WebSocket(runtimeWebSocketUrl(sessionId));
  runtimeSocket=socket;
  socket.binaryType="blob";
  let resolveAuth,rejectAuth;
  const authHandshake=new Promise((resolve,reject)=>{resolveAuth=resolve;rejectAuth=reject;});
  socket.onmessage=async event=>{
   if(typeof event.data==="string"){
    try{
     const message=JSON.parse(event.data);
     if(message.type==="auth_ack"){resolveAuth();return;}
     if(message.type==="input_error")logs("Android touch input: "+message.message,"log-warn");
    }catch(_){}
    return;
   }
   try{
    const bitmap=await createImageBitmap(event.data);
    if(runtimeSocket!==socket){bitmap.close();return;}
    if(canvas.width!==bitmap.width||canvas.height!==bitmap.height){canvas.width=bitmap.width;canvas.height=bitmap.height;}
    context.drawImage(bitmap,0,0,canvas.width,canvas.height);
    bitmap.close();
    $("#runtimeStreamStatus").textContent="تصویر زنده · Android Emulator متصل";
    setPreviewStatus("Emulator واقعی · در حال اجرا",true);
   }catch(error){logs("Could not render Android screen frame: "+error.message,"log-warn");}
  };
  const authTimer=setTimeout(()=>rejectAuth(new Error("احراز هویت جریان تصویر Android ناموفق بود.")),20000);
  socket.onopen=()=>{
   socket.send(JSON.stringify({type:"auth",token:window.AppamAuth.getAccessToken()}));
  };
  socket.onerror=()=>{clearTimeout(authTimer);rejectAuth(new Error("اتصال WebSocket تصویر Emulator برقرار نشد."));};
  socket.onclose=event=>{
   clearTimeout(authTimer);
   if(runtimeSocket===socket)runtimeSocket=null;
   if(event.code!==1000)$("#runtimeStreamStatus").textContent="اتصال تصویر قطع شد · کد "+event.code;
   if(event.code===4401)logs("Runtime stream authentication failed or expired.","log-warn");
   if(event.code!==1000)rejectAuth(new Error("اتصال یا احراز هویت جریان تصویر قطع شد (کد "+event.code+")."));
  };
  await authHandshake;
  clearTimeout(authTimer);
  logs("Live Android Emulator screen stream connected.","log-success");
 }
 async function resumeRuntimeSession(){
  if(!projectId)return false;
  const result=await serviceApi("runtime","v1/runtime/sessions");
  const items=Array.isArray(result&&result.items)?result.items:[];
  const candidate=items.find(item=>item.project_id===projectId&&
   (item.status==="running"||item.status==="starting"));
  if(!candidate)return false;
  const available=await checkEmulatorCapabilities();
  if(!available)return false;
  runtimeSession=candidate;
  if(candidate.status==="starting")runtimeSession=await waitForRuntimeSession(candidate.id);
  await connectRuntimeStream(runtimeSession.id);
  setRuntimeMode("emulator");
  setPreviewStatus("Emulator واقعی · اتصال بازیابی شد",true);
  logs("Reconnected to the existing Android Runtime session · "+runtimeSession.id,"log-success");
  return true;
 }
 async function stopRuntimeSession(){
  const session=runtimeSession;
  runtimeSession=null;
  if(runtimeSocket){runtimeSocket.close(1000,"session stopped");runtimeSocket=null;}
  if(session){
   try{await serviceApi("runtime","v1/runtime/sessions/"+encodeURIComponent(session.id),{method:"DELETE"});}
   catch(error){logs("Runtime stop request failed: "+error.message,"log-warn");}
  }
  $("#runtimeScreen").getContext("2d").clearRect(0,0,$("#runtimeScreen").width,$("#runtimeScreen").height);
  $("#runtimeViewport").hidden=true;
  setRuntimeMode("design");
  setPreviewStatus("Emulator متوقف شد",false);
 }
 async function runInEmulator(){
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){
   toast("برای اجرای پروژه باید وارد حساب شوی و Studio را با project_id باز کنی.");return;
  }
  const button=$("#runEmulatorBtn");
  button.disabled=true;button.textContent="در حال اجرا…";
  $("#downloadBuild").hidden=true;
  try{
   if(runtimeSession)await stopRuntimeSession();
   const available=await checkEmulatorCapabilities();
   if(!available){
    $("#emulatorUnavailable").hidden=false;
    throw new Error(runtimeCapabilities&&runtimeCapabilities.message?runtimeCapabilities.message:"سرویس Android Runtime یا KVM در دسترس نیست.");
   }
   const versionId=await resolveBuildVersion();
   const build=await serviceApi("build","v1/builds",{
    method:"POST",
    body:JSON.stringify({project_id:projectId,project_version_id:versionId,variant:"debug",platform:"android"})
   });
   if(!build||!build.id)throw new Error("Android Build Service شناسه ساخت را برنگرداند.");
   logs("Run: APK build queued · "+build.id,"log-info");
   $("#buildBtn").disabled=true;$("#buildBtn").textContent="در حال ساخت APK…";
   const completed=await pollBuild(build.id);
   $("#runtimeStreamStatus").textContent="در حال دریافت و اعتبارسنجی APK در Android Runtime…";
   const created=await serviceApi("runtime","v1/runtime/sessions",{
    method:"POST",
    body:JSON.stringify({project_id:projectId,build_id:build.id})
   });
   runtimeSession=created&&created.session;
   if(!runtimeSession||!runtimeSession.id)throw new Error("Runtime Service نشست اجرای Emulator را ایجاد نکرد.");
   logs("APK delivered to isolated Android Runtime · "+runtimeSession.id,"log-success");
   runtimeSession=await waitForRuntimeSession(runtimeSession.id);
   await connectRuntimeStream(runtimeSession.id);
   setRuntimeMode("emulator");
   logs("Run completed: APK installed, Activity launched, screen streamed and touch bridge ready.","log-success");
   toast("اپلیکیشن واقعی روی Android Emulator اجرا شد.");
  }catch(error){
   logs("Studio Run failed: "+error.message,"log-warn");
   toast("اجرای واقعی Emulator ناموفق بود: "+error.message);
   if(runtimeSession)await stopRuntimeSession();
   $("#buildBtn").disabled=false;
  }finally{
   button.disabled=false;button.textContent="▶ Run";
  }
 }
 function runtimePointerCoordinates(event){
  const rect=$("#runtimeScreen").getBoundingClientRect();
  return {x:Math.max(0,Math.min(1,(event.clientX-rect.left)/rect.width)),
          y:Math.max(0,Math.min(1,(event.clientY-rect.top)/rect.height))};
 }
 $("#runtimeScreen").addEventListener("pointerdown",event=>{
  if(!runtimeSocket||runtimeSocket.readyState!==WebSocket.OPEN)return;
  event.preventDefault();runtimePointer=runtimePointerCoordinates(event);
  try{event.currentTarget.setPointerCapture(event.pointerId);}catch(_){}
 });
 $("#runtimeScreen").addEventListener("pointerup",event=>{
  if(!runtimePointer||!runtimeSocket||runtimeSocket.readyState!==WebSocket.OPEN)return;
  event.preventDefault();
  const end=runtimePointerCoordinates(event),startPoint=runtimePointer;runtimePointer=null;
  const distance=Math.hypot(end.x-startPoint.x,end.y-startPoint.y);
  const command=distance>0.025
   ?{type:"swipe",x1:startPoint.x,y1:startPoint.y,x2:end.x,y2:end.y,duration_ms:350}
   :{type:"tap",x:end.x,y:end.y};
  runtimeSocket.send(JSON.stringify(command));
 });
 $("#runtimeScreen").addEventListener("pointercancel",()=>{runtimePointer=null;});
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
  try{await checkEmulatorCapabilities();setRuntimeMode("design");setPreviewStatus("در حال اتصال",false);const r=await api("/v1/previews",{method:"POST",body:JSON.stringify({project_id:projectId,device:selectedDevice})});previewSession=(await r.json()).session;await loadPreviewDocument();setPreviewStatus("پیش‌نمایش طراحی · متصل");logs("Design preview connected · version "+previewSession.project_version_id,"log-success");consumeEvents();}
  catch(e){setPreviewStatus("اتصال ناموفق",false);$("#previewFrame").srcdoc=emptyDocument("اتصال به Preview Engine ناموفق بود: "+e.message);logs("Preview Engine: "+e.message,"log-warn");toast("اتصال پیش‌نمایش ناموفق بود: "+e.message);}
 }
 if(idea){const p=document.createElement("p"),box=document.createElement("div"),avatar=document.createElement("span"),inner=document.createElement("div"),small=document.createElement("small");p.textContent="شرح اولیه: "+idea;box.className="message assistant";avatar.className="message-avatar";avatar.textContent="✦";small.textContent="خلاصه درخواست";inner.append(small,p);box.append(avatar,inner);$("#chatMessages").append(box);}
 async function createConversation(){
  const result=await serviceApi("orchestrator","v1/projects/"+encodeURIComponent(projectId)+"/conversations",{
   method:"POST",body:JSON.stringify({title:"گفتگوی جدید"})
  });
  const conversation=result&&result.conversation;
  if(!conversation||!conversation.id)throw new Error("سرویس گفتگو شناسه معتبر برنگرداند.");
  conversationId=conversation.id;
  const url=new URL(location.href);url.searchParams.set("conversation_id",conversationId);
  history.replaceState(null,"",url.pathname+url.search+url.hash);
  return conversation;
 }
 function updateConversationSelector(items){
  const select=$("#conversationSelect");
  if(!select)return;
  select.replaceChildren();
  for(const item of items){
   const option=document.createElement("option");
   option.value=item.id;
   option.textContent=(item.title||"گفتگوی بدون عنوان")+" · "+Number(item.message_count||0)+" پیام";
   select.append(option);
  }
  if(conversationId)select.value=conversationId;
 }
 async function selectConversation(id){
  if(!id)return;
  const endpoint="v1/projects/"+encodeURIComponent(projectId)+"/conversations";
  const result=await serviceApi("orchestrator",endpoint+"/"+encodeURIComponent(id)+"/messages");
  conversationId=id;
  const url=new URL(location.href);url.searchParams.set("conversation_id",conversationId);
  history.replaceState(null,"",url.pathname+url.search+url.hash);
  $("#chatMessages").replaceChildren();
  const items=Array.isArray(result&&result.items)?result.items:[];
  if(!items.length)appendMessage("دستیار Appam","این گفتگو هنوز پیامی ندارد. درخواستت را بنویس.","assistant");
  for(const item of items){
   const who=item.role==="user"?"تو":(item.role==="assistant"?"دستیار Appam":"سیستم");
   const content=item.status==="failed"&&item.role==="assistant"?"⚠ "+item.content:item.content;
   appendMessage(who,content,item.role==="user"?"user":"assistant");
  }
 }
 async function loadConversationHistory(){
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession())return;
  const endpoint="v1/projects/"+encodeURIComponent(projectId)+"/conversations";
  const result=await serviceApi("orchestrator",endpoint);
  const conversations=Array.isArray(result&&result.items)?result.items:[];
  let active=conversations.find(item=>item.id===conversationId);
  if(!active&&conversations.length)active=conversations[0];
  if(!active)active=await createConversation();
  conversationId=active.id;
  updateConversationSelector(conversations.length?conversations:[active]);
  if(!conversations.length){
   const refreshed=await serviceApi("orchestrator",endpoint);
   updateConversationSelector(Array.isArray(refreshed.items)?refreshed.items:[active]);
  }
  await selectConversation(conversationId);
 }
 async function loadWorkspaceFiles(){
  const tree=$(".file-tree");
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){
   tree.textContent="برای مشاهده فایل‌های Workspace وارد حساب شو و پروژه را باز کن.";
   return;
  }
  const result=await serviceApi("projects","v1/projects/"+encodeURIComponent(projectId)+"/files");
  const files=Array.isArray(result&&result.items)?result.items:[];
  tree.replaceChildren();
  if(!files.length){
   const empty=document.createElement("p");
   empty.className="file-tree-empty";
   empty.textContent="هنوز فایلی در Workspace ثبت نشده است.";
   tree.append(empty);
   $("#selectedFile").textContent="هیچ فایلی انتخاب نشده";
   return;
  }
  for(const file of files){
   const button=document.createElement("button");
   button.type="button";
   button.className="tree-row file";
   button.dataset.file=file.path;
   button.title=file.path;
   button.textContent="◇　"+file.path;
   tree.append(button);
  }
  const first=tree.querySelector("[data-file]");
  if(first){first.classList.add("active");$("#selectedFile").textContent=first.dataset.file;}
 }
 async function openSourceFile(path){
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession())throw new Error("برای مشاهده فایل باید وارد حساب شوی.");
  const result=await serviceApi("projects","v1/projects/"+encodeURIComponent(projectId)+"/files/"+encodeURIComponent(path));
  if(!result||!result.file||typeof result.file.content!=="string")throw new Error("محتوای فایل از Workspace دریافت نشد.");
  $("#sourceEditorTitle").textContent="ویرایش سورس پروژه";
  $("#sourceEditorPath").textContent=result.file.path;
  $("#sourceEditorContent").value=result.file.content;
  $("#sourceEditorContent").dataset.savedContent=result.file.content;
  $("#sourceEditorContent").dataset.dirty="false";
  $("#sourceEditorContent").dataset.contentType=result.file.content_type||"text/plain";
  $("#sourceEditorContent").dataset.path=result.file.path;
  $("#sourceEditorStatus").textContent="آخرین ذخیره: "+Number(result.file.size_bytes||0).toLocaleString("en-US")+" bytes";
  $("#sourceEditorModal").hidden=false;
  $("#sourceEditorContent").focus();
 }
 $(".file-tree").addEventListener("click",async event=>{
  const button=event.target.closest("[data-file]");
  if(!button)return;
  document.querySelectorAll(".file-tree [data-file]").forEach(item=>item.classList.toggle("active",item===button));
  $("#selectedFile").textContent=button.dataset.file;
  try{await openSourceFile(button.dataset.file);}
  catch(error){toast("بازکردن فایل ناموفق بود: "+error.message);}
 });
 $("#closeSourceEditor").addEventListener("click",()=>{$("#sourceEditorModal").hidden=true;});
 $("#sourceEditorModal").addEventListener("click",event=>{if(event.target.id==="sourceEditorModal")event.currentTarget.hidden=true;});
 $("#sourceEditorContent").addEventListener("input",()=>{
  const editor=$("#sourceEditorContent");
  editor.dataset.dirty=String(editor.value!==editor.dataset.savedContent);
  if(editor.dataset.dirty==="true")$("#sourceEditorStatus").textContent="تغییرات ذخیره‌نشده؛ هنگام Build به‌صورت خودکار ذخیره می‌شوند.";
 });
 async function saveCurrentSourceFile({silent=false}={}){
  const editor=$("#sourceEditorContent"),path=editor.dataset.path;
  if(!path)throw new Error("ابتدا یک فایل از Workspace انتخاب کن.");
  if(editor.dataset.dirty!=="true")return selectedVersionId;
  const button=$("#saveSourceFile");button.disabled=true;button.textContent="در حال ذخیره…";
  try{
   const result=await serviceApi("projects","v1/projects/"+encodeURIComponent(projectId)+"/files/"+encodeURIComponent(path),{
    method:"PUT",
    body:JSON.stringify({content:editor.value,content_type:editor.dataset.contentType||"text/plain"})
   });
   if(!result||!result.version||!result.version.id)throw new Error("سرویس Workspace نسخه ذخیره‌شده را برنگرداند.");
   selectedVersionId=result.version.id;
   editor.dataset.savedContent=editor.value;editor.dataset.dirty="false";
   $("#sourceEditorStatus").textContent="ذخیره شد · نسخه "+result.version.sequence;
   logs("Source file saved to persistent Workspace: "+path,"log-success");
   await loadWorkspaceFiles();
   if(previewSession){
    try{
     const refreshed=await api("/v1/previews/"+encodeURIComponent(previewSession.id)+"/refresh",{method:"POST"});
     previewSession=refreshed.session||refreshed;await loadPreviewDocument();
    }catch(error){logs("Source saved; Preview refresh failed: "+error.message,"log-warn");}
   }
   if(!silent)toast("فایل و نسخه جدید پروژه ذخیره شدند.");
   return selectedVersionId;
  }catch(error){
   $("#sourceEditorStatus").textContent="ذخیره ناموفق بود: "+error.message;
   if(!silent)toast("ذخیره فایل ناموفق بود: "+error.message);
   throw error;
  }finally{button.disabled=false;button.textContent="ذخیره فایل و ثبت نسخه";}
 }
 $("#saveSourceFile").addEventListener("click",async()=>{try{await saveCurrentSourceFile();}catch(_){} });
 $("#chatForm").addEventListener("submit",async event=>{
  event.preventDefault();
  const value=$("#chatInput").value.trim();
  if(!value||chatSubmitting)return;
  appendMessage("تو",value,"user");
  $("#chatInput").value="";
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){
   appendMessage("دستیار Appam","برای ویرایش واقعی پروژه، وارد حساب شو و Studio را با شناسه پروژه باز کن.","assistant");
   $("#chatInput").value=value;
   return;
  }
  const submit=$("#chatForm button[type='submit']");
  chatSubmitting=true;submit.disabled=true;submit.textContent="…";
  logs("Studio AI request submitted to Orchestrator.","log-info");
  try{
   const result=await serviceApi("orchestrator","v1/projects/"+encodeURIComponent(projectId)+"/chat",{
    method:"POST",body:JSON.stringify({message:value,mode:chatMode,conversation_id:conversationId})
   });
   if(!result||!result.conversation_id||!result.assistant_message){
    throw new Error("Orchestrator did not return a persisted assistant response.");
   }
   conversationId=result.conversation_id;
   if(result.mode==="chat"){
    appendMessage("دستیار Appam",result.assistant_message,"assistant");
    logs("Studio conversation saved · "+(result.provider_model||"managed model"),"log-success");
    return;
   }
   if(result.mode!=="edit"||result.applied!==true||!result.version||!result.version.id){
    throw new Error("Orchestrator did not confirm a saved Workspace version.");
   }
   selectedVersionId=result.version.id;
   if(result.conversation_id)conversationId=result.conversation_id;
   appendMessage("دستیار Appam",result.assistant_message||("تغییرات ذخیره شدند. تعداد فایل‌های همگام‌شده: "+result.files),"assistant");
   const historyUrl=new URL(location.href);historyUrl.searchParams.set("conversation_id",conversationId);
   history.replaceState(null,"",historyUrl.pathname+historyUrl.search+historyUrl.hash);
   logs("AI edit saved · "+result.files+" files · "+(result.provider_model||"managed model"),"log-success");
   try{
    await loadWorkspaceFiles();
   }catch(filesError){
    logs("Workspace file list refresh failed after successful save: "+filesError.message,"log-warn");
   }
   if(previewSession){
    try{
     const refreshed=await api("/v1/previews/"+encodeURIComponent(previewSession.id)+"/refresh",{method:"POST"});
     previewSession=refreshed.session||refreshed;
     await loadPreviewDocument();
     setPreviewStatus("پیش‌نمایش زنده · به‌روز");
     logs("Preview synchronized to saved AI version.","log-success");
    }catch(refreshError){
     setPreviewStatus("تغییرات ذخیره شد؛ Preview نیازمند تازه‌سازی",false);
     logs("Workspace saved, but Preview refresh failed: "+refreshError.message,"log-warn");
     appendMessage("دستیار Appam","تغییرات با موفقیت در Workspace ذخیره شدند، اما پیش‌نمایش هنوز به‌روز نشده است. از دکمه تازه‌سازی Preview دوباره تلاش کن.","assistant");
    }
   }else{
    await connectPreview();
   }
  }catch(error){
   $("#chatInput").value=$("#chatInput").value||value;
   const conflict=error&&((error.status===409)||(error.statusCode===409)||/409|workspace changed/i.test(error.message||""));
   const message=conflict
    ?"هنگام پردازش AI نسخه جدیدتری از پروژه ثبت شد؛ هیچ فایل قدیمی روی آن نوشته نشد. آخرین نسخه را بارگذاری کن و دوباره تلاش کن."
    :"ویرایش انجام نشد؛ Workspace بدون تغییر باقی ماند: "+error.message;
   appendMessage("دستیار Appam",message,"assistant");
   if(conversationId){
    try{await loadConversationHistory();}catch(historyError){logs("Conversation history refresh failed: "+historyError.message,"log-warn");}
   }
   logs("Studio AI request failed: "+error.message,"log-warn");
   toast(conflict?"نسخه پروژه تغییر کرده است؛ دوباره تلاش کن.":"ویرایش AI ناموفق بود: "+error.message);
  }finally{
   chatSubmitting=false;submit.disabled=false;submit.textContent="↑";
  }
 });

 document.querySelectorAll("[data-studio-mode]").forEach(button=>button.addEventListener("click",()=>{
  chatMode=button.dataset.studioMode==="chat"?"chat":"edit";
  document.querySelectorAll("[data-studio-mode]").forEach(item=>item.classList.toggle("active",item===button));
  $("#chatInput").placeholder=chatMode==="chat"?"پرسشت را درباره پروژه یا برنامه‌نویسی بنویس…":"تغییر موردنظرت را برای اعمال در پروژه بنویس…";
 }));
 function appendMessage(who,text,kind){const wrap=document.createElement("div"),inner=document.createElement("div"),small=document.createElement("small"),p=document.createElement("p");wrap.className="message "+kind;small.textContent=who;p.textContent=text;inner.append(small,p);if(kind==="assistant"){const a=document.createElement("span");a.className="message-avatar";a.textContent="✦";wrap.append(a);}wrap.append(inner);$("#chatMessages").append(wrap);$("#chatMessages").scrollTop=$("#chatMessages").scrollHeight;}
 document.querySelectorAll("[data-prompt]").forEach(b=>b.addEventListener("click",()=>{$("#chatInput").value=b.dataset.prompt;$("#chatInput").focus();}));
 async function bootstrapStudio(){
  if(!window.AppamAuth||!window.AppamAuth.hasSession()){
   $(".file-tree").textContent="برای مشاهده فایل‌ها و گفتگوهای ذخیره‌شده وارد حساب Appam شو.";
   $("#chatMessages").replaceChildren();
   appendMessage("دستیار Appam","برای استفاده از Studio وارد حساب شو. پیام‌ها و تغییرات پروژه پس از ورود در حساب تو ذخیره می‌شوند.","assistant");
   setPreviewStatus("نیازمند ورود",false);
   return;
  }
  try{
   await window.AppamAuth.restoreSession();
   await Promise.all([loadWorkspaceFiles(),loadConversationHistory()]);
   const account=window.AppamAuth.getUser();
   $(".user-avatar").textContent=account&&account.contact?account.contact.slice(0,1).toUpperCase():"م";
   await connectPreview();
   try{await resumeRuntimeSession();}
   catch(runtimeError){runtimeSession=null;logs("Could not resume previous Android session: "+runtimeError.message,"log-warn");}
  }catch(error){
   logs("Studio initialization failed: "+error.message,"log-warn");
   toast("بارگذاری Studio ناموفق بود: "+error.message);
   setPreviewStatus("اتصال ناموفق",false);
  }
 }
 $(".user-avatar").addEventListener("click",async()=>{
  if(!window.AppamAuth||!window.AppamAuth.hasSession()){
   location.href="./index.html?auth=login&return="+encodeURIComponent(location.pathname+location.search);
   return;
  }
  if(!confirm("از حساب Appam خارج می‌شوی؟"))return;
  try{
   await window.AppamAuth.logout();
   location.href="./index.html";
  }catch(error){toast("خروج کامل نشد: "+error.message);}
 });
 bootstrapStudio();
 $("#buildBtn").addEventListener("click",()=>startAndroidBuild());
 $("#saveBtn").addEventListener("click",async()=>{
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){toast("برای ثبت نسخه باید وارد حساب شوی.");return;}
  const button=$("#saveBtn");button.disabled=true;
  try{
   const data=await serviceApi("projects","v1/projects/"+encodeURIComponent(projectId)+"/versions",{
    method:"POST",body:JSON.stringify({message:"Studio manual checkpoint"})
   });
   const version=data&&data.version;
   if(!version||!version.id)throw new Error("نسخه جدید از سرویس Workspace دریافت نشد.");
   selectedVersionId=version.id;
   logs("Workspace checkpoint saved · "+version.id,"log-success");
   toast("نسخه پروژه ثبت شد.");
  }catch(error){toast("ثبت نسخه ناموفق بود: "+error.message);}
  finally{button.disabled=false;}
 });
 $("#refreshPreview").addEventListener("click",async()=>{if(!previewSession){toast("ابتدا پروژه را به Preview Engine متصل کن.");return;}try{const r=await api("/v1/previews/"+previewSession.id+"/refresh",{method:"POST"}),result=await r.json();previewSession=result.session;if(result.changed)logs("Preview synchronized to latest workspace revision.","log-success");await loadPreviewDocument();toast(result.changed?"پیش‌نمایش به‌روز شد.":"پیش‌نمایش از آخرین نسخه استفاده می‌کند.");}catch(e){toast("به‌روزرسانی پیش‌نمایش ناموفق بود: "+e.message);}});
 $("#clearLogs").addEventListener("click",()=>{$("#terminalContent").replaceChildren();logs("Console cleared.");});
 $("#conversationSelect").addEventListener("change",async event=>{
  const id=event.target.value;
  if(!id)return;
  try{await selectConversation(id);}
  catch(error){toast("بازیابی گفتگو ناموفق بود: "+error.message);}
 });
 $("#newChat").addEventListener("click",async()=>{
  if(!projectId||!window.AppamAuth||!window.AppamAuth.hasSession()){toast("برای ساخت گفتگوی ذخیره‌شونده ابتدا وارد حساب شو.");return;}
  const button=$("#newChat");button.disabled=true;
  try{
   const created=await createConversation();
   const conversations=await serviceApi("orchestrator","v1/projects/"+encodeURIComponent(projectId)+"/conversations");
   updateConversationSelector(Array.isArray(conversations.items)?conversations.items:[created]);
   $("#conversationSelect").value=conversationId;
   $("#chatMessages").replaceChildren();
   appendMessage("دستیار Appam","گفتگوی جدید ایجاد شد و پیام‌ها به‌صورت پایدار ذخیره می‌شوند. چه تغییری می‌خواهی؟","assistant");
  }catch(error){toast("ساخت گفتگوی جدید ناموفق بود: "+error.message);}
  finally{button.disabled=false;}
 });
 document.querySelectorAll("[data-runtime-tab]").forEach(button=>button.addEventListener("click",()=>setRuntimeMode(button.dataset.runtimeTab)));
 $("#runEmulatorBtn").addEventListener("click",runInEmulator);
 $("#stopRuntimeBtn").addEventListener("click",()=>stopRuntimeSession());

 $("#retryEmulatorCapability").addEventListener("click",async()=>{await checkEmulatorCapabilities();setRuntimeMode("design");});
 document.querySelectorAll(".device").forEach(b=>b.addEventListener("click",async()=>{selectedDevice=b.dataset.device||"phone";document.querySelectorAll(".device").forEach(x=>x.classList.toggle("active",x===b));document.querySelector(".android-phone").classList.toggle("tablet-preview",selectedDevice==="tablet");if(previewSession){try{await loadPreviewDocument();}catch(e){logs("Device preview failed: "+e.message,"log-warn");}}}));
 window.addEventListener("beforeunload",()=>{if(streamController)streamController.abort();});
})();