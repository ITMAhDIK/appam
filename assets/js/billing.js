(() => {
 "use strict";
 const $=s=>document.querySelector(s);
 const params=new URLSearchParams(location.search);
 const format=n=>Number(n||0).toLocaleString("fa-IR");
 const toast=message=>{const el=$("#billingToast");el.textContent=message;el.classList.add("show");clearTimeout(window.__billingToastTimer);window.__billingToastTimer=setTimeout(()=>el.classList.remove("show"),3500);};
 function notice(message,isError=false){const el=$("#billingNotice");el.hidden=false;el.classList.toggle("error",isError);el.textContent=message;}
 function hideNotice(){const el=$("#billingNotice");el.hidden=true;el.textContent="";}
 function key(prefix){const id=window.crypto&&crypto.randomUUID?crypto.randomUUID():Date.now().toString(36)+"-"+Math.random().toString(36).slice(2);return prefix+"-"+id;}
 async function api(path,options={}){
  if(!window.AppamAuth)throw new Error("Auth client is unavailable.");
  if(!window.AppamAuth.getAccessToken())throw new Error("نشست معتبر Identity موجود نیست؛ ابتدا وارد حساب شو.");
  return window.AppamAuth.request("billing",path,options);
 }
 function configureLoginReturn(){
  const returnTo=location.pathname+location.search+location.hash;
  const href="./index.html?auth=login&return="+encodeURIComponent(returnTo);
  document.querySelectorAll("[data-billing-login]").forEach(link=>{link.href=href;});
 }
 function date(ts){return ts?new Date(Number(ts)*1000).toLocaleDateString("fa-IR"):"—";}
 function showApp(){ $("#authGate").hidden=true;$("#billingApp").hidden=false; }
 function showAuth(){ $("#authGate").hidden=false;$("#billingApp").hidden=true; }
 function renderPlans(plans){
  const target=$("#planList");target.replaceChildren();
  if(!plans.length){const p=document.createElement("p");p.className="loading-text";p.textContent="پلن فعالی ثبت نشده است.";target.append(p);return;}
  for(const plan of plans){
   const card=document.createElement("article");card.className="plan-option";
   if(params.get("plan")===plan.id){card.classList.add("selected");card.setAttribute("aria-current","true");}
   const meta=document.createElement("div");meta.className="plan-meta";
   const title=document.createElement("b");title.textContent=plan.name;
   const duration=document.createElement("small");duration.textContent=format(plan.duration_days)+" روز دسترسی";
   meta.append(title,duration);
   const price=document.createElement("div");price.className="plan-price";
   const amount=document.createElement("strong");amount.textContent=format(plan.amount_toman);
   const currency=document.createElement("small");currency.textContent="تومان";
   price.append(amount,currency);
   const actions=document.createElement("div");actions.className="plan-actions";
   const gatewayBtn=document.createElement("button");gatewayBtn.type="button";gatewayBtn.className="btn btn-primary";gatewayBtn.textContent="پرداخت ریالی";
   gatewayBtn.addEventListener("click",()=>startGatewayCheckout(plan.id));
   const walletBtn=document.createElement("button");walletBtn.type="button";walletBtn.className="btn btn-outline";walletBtn.textContent="پرداخت از کیف پول";
   walletBtn.addEventListener("click",()=>startWalletCheckout(plan.id));
   actions.append(gatewayBtn,walletBtn);
   card.append(meta,price,actions);target.append(card);
  }
 }
 function renderSubscription(subscription){
  if(!subscription){$("#subscriptionName").textContent="بدون اشتراک فعال";$("#subscriptionExpiry").textContent="پلن فعالی برای این حساب ثبت نشده است";$("#subscriptionState").textContent="می‌توانی یکی از پلن‌ها را تهیه کنی";return;}
  $("#subscriptionName").textContent=subscription.plan_name;
  $("#subscriptionExpiry").textContent="اعتبار تا "+date(subscription.ends_at);
  $("#subscriptionState").textContent="فعال · "+format(subscription.duration_days)+" روز";
 }
 function renderLedger(items){
  const target=$("#walletLedger");target.replaceChildren();
  if(!items.length){const p=document.createElement("p");p.className="loading-text";p.textContent="هنوز تراکنشی ثبت نشده است.";target.append(p);return;}
  for(const item of items){
   const row=document.createElement("div");row.className="ledger-row";
   const label=document.createElement("div"),title=document.createElement("b"),desc=document.createElement("small");
   title.textContent=item.description||"تراکنش کیف پول";
   desc.textContent=date(item.created_at)+" · "+(item.entry_type==="credit"?"واریز":"برداشت");
   label.append(title,desc);
   const amount=document.createElement("span");amount.className="ledger-amount "+item.entry_type;
   amount.textContent=(item.entry_type==="credit"?"+":"−")+format(item.amount_rial/10)+" تومان";
   row.append(label,amount);target.append(row);
  }
 }
 async function refresh(){
  hideNotice();
  const health=await api("health");
  if(!health||health.service!=="billing"||health.status!=="ok")
   throw new Error("سرویس Billing از مسیر API Gateway آماده پاسخ‌گویی نیست.");
  const [plans,subscription,wallet,ledger]=await Promise.all([
   api("/v1/plans"),api("/v1/subscriptions/me"),api("/v1/wallet"),api("/v1/wallet/transactions?limit=10")
  ]);
  renderPlans(plans.plans||[]);
  renderSubscription(subscription.active_subscription);
  $("#walletBalance").textContent=format(wallet.wallet.balance_toman);
  renderLedger(ledger.items||[]);
 }
 async function startGatewayCheckout(planId){
  try{
   const data=await api("/v1/checkout",{method:"POST",body:JSON.stringify({plan_id:planId,idempotency_key:key("checkout")})});
   if(!data.order.payment_url)throw new Error("نشانی پرداخت از درگاه دریافت نشد.");
   location.href=data.order.payment_url;
  }catch(error){notice(error.message,true);toast(error.message);}
 }
 async function startWalletCheckout(planId){
  try{
   const data=await api("/v1/wallet/checkout",{method:"POST",body:JSON.stringify({plan_id:planId,idempotency_key:key("wallet-subscription")})});
   notice("اشتراک با موفقیت از کیف پول پرداخت شد.");
   toast("اشتراک فعال شد.");
   await refresh();
  }catch(error){notice(error.message,true);toast(error.message);}
 }
 $("#topupForm").addEventListener("submit",async event=>{
  event.preventDefault();
  const toman=Number($("#topupAmount").value);
  if(!Number.isSafeInteger(toman)||toman<10000||toman>50000000){notice("مبلغ شارژ باید بین ۱۰٬۰۰۰ تا ۵۰٬۰۰۰٬۰۰۰ تومان باشد.",true);return;}
  try{
   const data=await api("/v1/wallet/topups",{method:"POST",body:JSON.stringify({amount_rial:toman*10,idempotency_key:key("wallet-topup")})});
   if(!data.order.payment_url)throw new Error("نشانی پرداخت از درگاه دریافت نشد.");
   location.href=data.order.payment_url;
  }catch(error){notice(error.message,true);toast(error.message);}
 });
 $("#refreshBilling").addEventListener("click",async()=>{try{await refresh();toast("اطلاعات حساب به‌روز شد.");}catch(error){notice(error.message,true);}});
 configureLoginReturn();
 async function bootstrapBilling(){
  if(!window.AppamAuth){
   showAuth();notice("سرویس احراز هویت در مرورگر بارگذاری نشده است.",true);return;
  }
  if(!window.AppamAuth.hasSession()){
   showAuth();return;
  }
  try{
   const user=await window.AppamAuth.restoreSession();
   const accessToken=window.AppamAuth.getAccessToken();
   if(!user||!accessToken){
    window.AppamAuth.clearSession();showAuth();
    notice("نشست ورود معتبر نیست یا منقضی شده است. دوباره وارد حساب شو.",true);return;
   }
   showApp();
   await refresh();
  }catch(error){
   if(error.status===401){
    window.AppamAuth.clearSession();showAuth();
    notice("اعتبار ورود تأیید نشد. دوباره از طریق Identity وارد شو.",true);
   }else{
    // Keep the authenticated page visible so the user can retry when the
    // Gateway/Billing service recovers; never replace the token with a demo token.
    showApp();notice(error.message||"ارتباط با Gateway یا Billing برقرار نشد.",true);
   }
  }
 }
 bootstrapBilling();
 if(params.get("payment")==="success"){notice("بازگشت از درگاه انجام شد؛ وضعیت پرداخت و کیف پول را تازه‌سازی کن.");}
 if(params.get("payment")==="failed"){notice("پرداخت تکمیل نشد. وضعیت سفارش را بررسی کن.",true);}
})();