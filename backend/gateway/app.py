"""Appam API Gateway with explicit allowlists for all public service APIs."""
import os
import re
import asyncio
import httpx
import websockets
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask
from starlette.middleware.cors import CORSMiddleware

app=FastAPI(title="Appam API Gateway",version="0.3.0")
ROUTES={
 "identity":os.getenv("IDENTITY_URL","http://identity:8001"),
 "orchestrator":os.getenv("ORCHESTRATOR_URL","http://orchestrator:8002"),
 "projects":os.getenv("PROJECTS_URL","http://projects:8003"),
 "billing":os.getenv("BILLING_URL","http://billing:8004"),
 "build":os.getenv("BUILD_URL","http://android-build:8005"),
 "preview":os.getenv("PREVIEW_URL","http://preview:8006"),
 "runtime":os.getenv("ANDROID_RUNTIME_URL","http://android-runtime:8008"),
 "admin":os.getenv("ADMIN_URL","http://admin:8007")}
APP_ENV=os.getenv("APP_ENV","development").lower()
origins=[x.strip() for x in os.getenv("GATEWAY_ALLOWED_ORIGINS","http://localhost:8000").split(",") if x.strip()]
if APP_ENV=="production" and (
 not origins
 or "*" in origins
 or any("localhost" in x or "127.0.0.1" in x or not x.startswith("https://") for x in origins)
):
 raise RuntimeError("Production Gateway requires exact HTTPS GATEWAY_ALLOWED_ORIGINS; wildcard, HTTP and localhost origins are forbidden.")
app.add_middleware(CORSMiddleware,allow_origins=origins,allow_credentials=False,
 allow_methods=["GET","POST","PUT","PATCH","DELETE","OPTIONS"],
 allow_headers=["Authorization","Content-Type","If-None-Match"])

def route_allowed(service:str,path:str,method:str)->bool:
 parts=path.split("/")
 if any(part in ("",".","..") for part in parts): return False
 if service=="identity":
  routes={
   "v1/auth/signup":"POST",
   "v1/auth/verify":"POST",
   "v1/auth/login":"POST",
   "v1/auth/refresh":"POST",
   "v1/auth/logout":"POST",
   "v1/auth/me":"GET",
   "v1/auth/verification/resend":"POST",
   "v1/auth/password-reset/request":"POST",
   "v1/auth/password-reset/confirm":"POST",
  }
  return method=="GET" if path=="health" else routes.get(path)==method
 if service=="projects":
  if path=="health": return method=="GET"
  if path=="v1/projects": return method in ("GET","POST")
  if re.fullmatch(r"v1/projects/[A-Za-z0-9_-]{1,80}",path):
   return method in ("GET","PATCH","DELETE")
  project_prefix=r"v1/projects/[A-Za-z0-9_-]{1,80}"
  if re.fullmatch(project_prefix+r"/(files|versions)",path):
   return method in ("GET","POST")
  if re.fullmatch(project_prefix+r"/versions/[A-Za-z0-9_-]{1,80}",path):
   return method=="GET"
  if re.fullmatch(project_prefix+r"/versions/[A-Za-z0-9_-]{1,80}/restore",path):
   return method=="POST"
  if re.fullmatch(project_prefix+r"/files/.+",path):
   return method in ("GET","PUT","DELETE")
  if re.fullmatch(project_prefix+r"/workspace/batch",path):
   return method=="PUT"
  return False
 if service=="orchestrator":
  if path=="health": return method=="GET"
  if re.fullmatch(r"v1/projects/[A-Za-z0-9_-]{1,80}/chat",path): return method=="POST"
  if re.fullmatch(r"v1/projects/[A-Za-z0-9_-]{1,80}/conversations",path): return method in ("GET","POST")
  if re.fullmatch(r"v1/projects/[A-Za-z0-9_-]{1,80}/conversations/[A-Za-z0-9_-]{1,80}/messages",path):
   return method=="GET"
  if path=="v1/plans": return method in ("GET","POST")
  match=re.fullmatch(r"v1/plans/([A-Za-z0-9_-]{1,80})(?:/(approve|changes))?",path)
  if match:
   action=match.group(2)
   return (method=="GET" and action is None) or (method=="POST" and action in ("approve","changes"))
  return False
 if service=="build":
  if path=="health": return method=="GET"
  if path in ("v1/builds",): return method in ("GET","POST")
  match=re.fullmatch(r"v1/builds/([A-Za-z0-9_-]{1,80})(?:/(logs|artifact))?",path)
  if match:
   action=match.group(2)
   return (method=="GET" and (action is None or action in ("logs","artifact"))) or (method=="DELETE" and action is None)
  return False
 if service=="preview":
  if path=="v1/runtime/capabilities": return method=="GET"
  return method in ("GET","POST","DELETE") and (path=="health" or parts[:2]==["v1","previews"])
 if service=="runtime":
  if path in ("health","health/live","v1/runtime/capabilities"):
   return method=="GET"
  if path=="v1/runtime/sessions":
   return method in ("GET","POST")
  match=re.fullmatch(r"v1/runtime/sessions/([A-Za-z0-9_-]{1,80})(?:/(stream))?",path)
  if match:
   action=match.group(2)
   return (method=="WEBSOCKET" and action=="stream") or (method in ("GET","DELETE") and action is None)
  return False
 if service=="admin":
  if path=="health" or path in {"v1/overview","v1/users","v1/projects","v1/models","v1/pricing","v1/usage","v1/audit"}:
   return method=="GET"
  if len(parts)==4 and parts[:2]==["v1","users"] and re.fullmatch(r"[A-Za-z0-9_-]{1,80}",parts[2]):
   return (method=="PATCH" and parts[3]=="status") or (method=="PUT" and parts[3]=="role")
  if len(parts)==5 and parts[:2]==["v1","users"] and parts[3]=="role":
   return method=="DELETE" and re.fullmatch(r"[A-Za-z0-9_-]{1,80}",parts[2]) is not None
  if len(parts)==3 and parts[:2]==["v1","models"]:
   return method=="PUT" and re.fullmatch(r"[A-Za-z0-9_-]{1,40}",parts[2]) is not None
  if len(parts)==4 and parts[:2]==["v1","models"] and parts[3]=="status":
   return method=="PATCH" and re.fullmatch(r"[A-Za-z0-9_-]{1,40}",parts[2]) is not None
  if len(parts)==3 and parts[:2]==["v1","pricing"]:
   return method=="PUT" and re.fullmatch(r"[A-Za-z0-9_-]{1,80}",parts[2]) is not None
  return False
 if service=="billing":
  if path=="health": return method=="GET"
  if path in {"v1/plans","v1/subscriptions/me","v1/wallet","v1/wallet/transactions",
              "v1/payments/zarinpal/callback"}: return method=="GET"
  if path in {"v1/checkout","v1/wallet/topups","v1/wallet/checkout"}: return method=="POST"
  if len(parts)==3 and parts[:2]==["v1","payments"]:
   return method=="GET" and re.fullmatch(r"[A-Za-z0-9_-]{1,80}",parts[2]) is not None
 return False

@app.get("/health")
async def health():
 return {"service":"gateway","status":"ok","version":"0.3.0"}

@app.get("/health/services")
async def services_health():
 results={}
 async with httpx.AsyncClient(timeout=2.0) as client:
  for name,base in ROUTES.items():
   try:
    response=await client.get(f"{base}/health")
    results[name]={"status":"ok" if response.is_success else "unhealthy"}
   except httpx.HTTPError:
    results[name]={"status":"unavailable"}
 return results

@app.api_route("/api/{service}/{path:path}",methods=["GET","POST","PUT","PATCH","DELETE","OPTIONS"])
async def proxy(service:str,path:str,request:Request):
 if service not in ROUTES: raise HTTPException(404,"Unknown service.")
 if request.method=="OPTIONS": return Response(status_code=204)
 if not route_allowed(service,path,request.method):
  raise HTTPException(404,"Service route is not allowlisted.")
 body=await request.body()
 body_limit=100*1024*1024 if service=="runtime" and path=="v1/runtime/sessions" and request.method=="POST" else 1024*1024
 if len(body)>body_limit: raise HTTPException(413,"Gateway request body exceeds the configured service upload limit.")
 forwarded={}
 for name in ("authorization","content-type","accept","if-none-match","last-event-id","x-appam-project-id","x-appam-build-id"):
  value=request.headers.get(name)
  if value: forwarded[name]=value
 client=httpx.AsyncClient(timeout=None)
 upstream_request=client.build_request(request.method,
  f"{ROUTES[service].rstrip('/')}/{path}",params=request.query_params,
  headers=forwarded,content=body if body else None)
 try: upstream=await client.send(upstream_request,stream=True)
 except httpx.HTTPError as exc:
  await client.aclose()
  raise HTTPException(503,f"{service.title()} service is unavailable.") from exc
 headers={}
 for name in ("content-type","cache-control","etag","content-security-policy",
              "x-content-type-options","referrer-policy","retry-after","location","content-disposition","content-length"):
  value=upstream.headers.get(name)
  if value: headers[name]=value
 async def cleanup():
  await upstream.aclose()
  await client.aclose()
 if upstream.status_code==204:
  await cleanup()
  return Response(status_code=204,headers=headers)
 return StreamingResponse(upstream.aiter_raw(),status_code=upstream.status_code,
  headers=headers,background=BackgroundTask(cleanup))

@app.websocket("/api/{service}/{path:path}")
async def proxy_websocket(websocket:WebSocket,service:str,path:str):
 if service not in ROUTES or not route_allowed(service,path,"WEBSOCKET"):
  await websocket.close(code=1008)
  return
 base=ROUTES[service].rstrip("/")
 upstream_base=("wss://" + base[8:]) if base.startswith("https://") else ("ws://" + base[7:]) if base.startswith("http://") else base
 query=websocket.url.query
 upstream_url=f"{upstream_base}/{path}"+(f"?{query}" if query else "")
 try:
  protocols=[item.strip() for item in websocket.headers.get("sec-websocket-protocol","").split(",") if item.strip()]
  async with websockets.connect(upstream_url,max_size=None,ping_interval=20,ping_timeout=20,subprotocols=protocols or None) as upstream:
   await websocket.accept(subprotocol=upstream.subprotocol)
   async def browser_to_service():
    while True:
     item=await websocket.receive()
     if item["type"]=="websocket.disconnect":
      return
     if item.get("bytes") is not None:
      await upstream.send(item["bytes"])
     elif item.get("text") is not None:
      await upstream.send(item["text"])
   async def service_to_browser():
    async for item in upstream:
     if isinstance(item,bytes):
      await websocket.send_bytes(item)
     else:
      await websocket.send_text(item)
   tasks=[asyncio.create_task(browser_to_service()),asyncio.create_task(service_to_browser())]
   done,pending=await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
   for task in pending:
    task.cancel()
   await asyncio.gather(*tasks,return_exceptions=True)
   try:
    await websocket.close(code=1000)
   except RuntimeError:
    pass
 except WebSocketDisconnect:
  return
 except Exception:
  try:
   await websocket.close(code=1011)
  except Exception:
   pass
