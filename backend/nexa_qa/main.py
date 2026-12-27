from __future__ import annotations
import asyncio, ipaddress, json, os, re, sqlite3, time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from fastapi import FastAPI, Depends, HTTPException, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse,JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ConfigDict
from .store import Store, now, uid, InstanceLock
from .engine import Engine, host_metrics, approval_eligible
from .catalog import catalog, MODULES
from .adapters import DeviceManagerAdapter, AdapterBlocked
from .reports import generate_report, ReportUnavailable
from .simulation import GENERIC_PROFILES, validate_profile
from .installer import InstallerManager
from .installer_routes import build_router
from .rtu_bench import RTUBench, bench_router

HOME=Path(os.environ.get("LOCALAPPDATA",Path.home()/".local/share"))
DEFAULT=(HOME/"Nexa/QAManager") if os.name=="nt" else HOME/"nexa-qa-manager"
DATA=Path(os.environ.get("NEXA_QA_DATA",str(DEFAULT))).expanduser()
ROOT=Path(__file__).resolve().parents[2]
TERMINAL={"completed","failed","cancelled","interrupted"}
store=None;engine=None;installer=None;rtu_bench=None
sync_tasks=set(); login_attempts={}
def fail(status,msg): raise HTTPException(status_code=status,detail=msg)
def db():return store
def obj(model):return model.model_dump()
def session(id):
    s=store.get("sessions",id)
    if not s:fail(404,"Session not found")
    return s
def controller(id):
    c=store.get("controllers",id)
    if not c:fail(404,"Controller not found")
    return c

async def sync_one(id):
    if id in sync_tasks:return
    sync_tasks.add(id)
    adapter=None
    try:
        s=session(id)
        if s["mode"]=="software":return
        config=store.settings().get("device_manager",{})
        if not config.get("enabled"):return
        snapshot=s.get("sync_snapshot")
        if not snapshot:return
        adapter=DeviceManagerAdapter(config)
        paths=[Path(p) for p in s.get("sync_paths",[])]
        await adapter.sync(snapshot,paths)
        s=session(id);s["sync_status"]="Synced";s["sync_error"]=None;store.save_session(s);store.audit("system","sync.accepted",id)
    except Exception:
        s=session(id);s["sync_status"]="Queued";s["sync_error"]="Remote endpoint unavailable or contract not verified. Retry pending.";s["sync_attempts"]=s.get("sync_attempts",0)+1
        store.save_session(s)
    finally:
        if adapter:await adapter.close()
        sync_tasks.discard(id)
async def sync_worker():
    while True:
        await asyncio.sleep(30)
        if store.settings().get("device_manager",{}).get("enabled"):
            for s in store.list("sessions"):
                if s.get("sync_status")=="Queued": await sync_one(s["id"])

@asynccontextmanager
async def lifespan(app):
    global store,engine,installer,rtu_bench
    DATA.mkdir(parents=True,exist_ok=True)
    lock=InstanceLock(DATA/"workstation.lock")
    try:
        store=Store(DATA/"qa.sqlite3")
        engine=Engine(store,DATA/"reports")
        installer=InstallerManager(store,DATA,engine)
        rtu_bench=RTUBench(engine,store)
        task=asyncio.create_task(sync_worker())
        async def installer_tick():
            while True:
                await asyncio.sleep(2);await installer.tick()
        setup_task=asyncio.create_task(installer_tick())
        try:yield
        finally:
            task.cancel();setup_task.cancel()
            await asyncio.gather(task,setup_task,return_exceptions=True)
            await rtu_bench.shutdown()
            await installer.shutdown()
            await engine.shutdown()
            store.close()
    finally:lock.close()

app=FastAPI(title="Nexa Setup & QA Manager",version="0.3.1",lifespan=lifespan)
@app.exception_handler(RequestValidationError)
async def validation_error(request,exc):
    # Never echo submitted credentials or arbitrary input from the installer.
    if request.url.path.startswith("/api/installer"):
        return JSONResponse({"detail":[{"loc":list(e.get("loc",[])),"msg":"Invalid or missing field","type":e.get("type","validation")} for e in exc.errors()]},status_code=422)
    from fastapi.exception_handlers import request_validation_exception_handler
    return await request_validation_exception_handler(request,exc)
@app.middleware("http")
async def security(request:Request,call_next):
    if request.url.path.startswith("/api/") and request.method not in ("GET","HEAD","OPTIONS"):
        size=request.headers.get("content-length","0")
        if size.isdigit() and int(size)>1024*1024:
            from fastapi.responses import JSONResponse
            return JSONResponse({"detail":"Request too large"},status_code=413)
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    response.headers["X-Frame-Options"]="DENY"
    response.headers["Referrer-Policy"]="no-referrer"
    if request.url.path.startswith("/api/"):response.headers["Cache-Control"]="no-store"
    return response

def token_from(authorization):
    if not authorization or not authorization.startswith("Bearer "):fail(401,"Authentication required")
    return authorization[7:]
def user(authorization:str|None=Header(default=None)):
    u=store.user(token_from(authorization))
    if not u:fail(401,"Session expired")
    return u
def writer(u=Depends(user)):
    if u["role"] not in ("admin","engineer"):fail(403,"QA write permission required")
    return u
def admin(u=Depends(user)):
    if u["role"]!="admin":fail(403,"Administrator permission required")
    return u

app.include_router(build_router(lambda:installer,admin))
app.include_router(bench_router(lambda:rtu_bench,user,writer))

class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid")
class Credentials(Strict):
    username:str=Field(min_length=2,max_length=64,pattern=r"^[A-Za-z0-9_.@-]+$")
    password:str=Field(min_length=1,max_length=256)
class UserCredentials(Credentials):
    role:Literal["engineer","viewer","admin"]="engineer"
class Controller(Strict):
    serial:str=Field(min_length=1,max_length=100)
    name:str=Field(default="",max_length=120)
    model:str=Field(default="NX400",max_length=80)
    revision:str=Field(default="",max_length=80)
    firmware:str=Field(default="",max_length=80)
    version:str=Field(default="",max_length=80)
    device_number:str=Field(default="",max_length=80)
    ip:str=Field(default="",max_length=100)
    mac:str=Field(default="",max_length=100)
    imei:str=Field(default="",max_length=100)
    base_url:str=Field(default="",max_length=300)
    commissioned:bool=True
    adapter_config:dict=Field(default_factory=dict)
class SessionRequest(Strict):
    controller_id:str
    mode:Literal["software","simulation","real","hybrid","regression"]="software"
    profile:str=Field(default="custom",max_length=60)
    count:int=Field(default=10,ge=1,le=2000)
    duration_seconds:int=Field(default=10,ge=1,le=259200)
    seed:int=42
    host:str="127.0.0.1"
    tcp_port:int=Field(default=0,ge=0,le=65535)
    com_ports:list[str]=Field(default_factory=list,max_length=256)
    baudrate:int=Field(default=9600,ge=300,le=1000000)
    modules:dict[str,Literal["mandatory","optional","not applicable","disabled","deferred"]]=Field(default_factory=dict)
    scenario:str="normal"
    meter_profile_ids:list[str]=Field(default_factory=list,max_length=32)
class Approval(Strict):
    status:Literal["Tested","Tested & Approved","Rejected","Retest Required"]
    remarks:str=Field(default="",max_length=1500)

def checked_config(data):
    if not isinstance(data,dict):fail(422,"Configuration must be object")
    allowed={"base_url","token_env","endpoints","allow_loopback_http","allow_http","factory_authorized","enabled"}
    if set(data)-allowed:fail(422,"Unknown adapter settings. Supply only token_env, never credentials.")
    if "token_env" in data and not re.fullmatch(r"NEXA_[A-Z0-9_]+_QA_TOKEN",str(data["token_env"])):fail(422,"Use a dedicated NEXA_<NAME>_QA_TOKEN environment variable")
    endpoints=data.get("endpoints",{})
    if not isinstance(endpoints,dict) or any(not isinstance(v,(str,dict)) or (isinstance(v,dict) and (set(v)-{"path","method"})) for v in endpoints.values()):fail(422,"Endpoint mapping must contain path and method only")
    return data

@app.get("/api/auth/status")
def auth_status():return {"setup_required":store.setup_needed()}
@app.post("/api/auth/setup")
def setup(c:Credentials):
    if len(c.password)<12:fail(422,"Choose at least 12 characters")
    try:store.add_user(c.username,c.password,"admin",first=True)
    except (sqlite3.IntegrityError,ValueError):fail(409,"Initial account already configured")
    store.audit(c.username,"account.setup")
    return store.login(c.username,c.password)
@app.post("/api/auth/login")
def login(c:Credentials):
    key=c.username.casefold()
    attempts=[x for x in login_attempts.get(key,[]) if time.monotonic()-x<60]
    if len(attempts)>=6:fail(429,"Wait one minute before attempting to log in again")
    result=store.login(c.username,c.password)
    if not result:
        login_attempts[key]=attempts+[time.monotonic()]
        fail(401,"Invalid username or password")
    login_attempts.pop(key,None);store.audit(result["username"],"account.login")
    return result
@app.post("/api/auth/logout")
def logout(authorization:str|None=Header(default=None),u=Depends(user)):
    store.revoke(token_from(authorization));return {"ok":True}
@app.get("/api/me")
def me(u=Depends(user)):return u
@app.get("/api/users")
def users(u=Depends(admin)):return [dict(x) for x in store.query("SELECT username,role FROM users ORDER BY username")]
@app.post("/api/users")
def new_user(c:UserCredentials,u=Depends(admin)):
    if len(c.password)<12:fail(422,"Choose at least 12 characters")
    try:store.add_user(c.username,c.password,c.role)
    except sqlite3.IntegrityError:fail(409,"Username already registered")
    store.audit(u["username"],"account.create",c.username,c.role);return {"username":c.username,"role":c.role}
def ports():
    try:
        from serial.tools.list_ports import comports
        return [{"device":x.device,"description":x.description,"hwid":x.hwid,"reserved":("serial:"+x.device.upper()) in engine.locks} for x in comports()]
    except ImportError:return []
@app.get("/api/ports")
def list_ports(u=Depends(user)):return {"ports":ports()}
@app.get("/api/profiles")
def profiles(u=Depends(user)):return catalog()
class MeterProfile(Strict):
    name:str=Field(min_length=1,max_length=100)
    kind:Literal["electricity","btu","water","gas"]
    registers:list[dict]=Field(min_length=1,max_length=512)
    source:Literal["generic","custom"]="custom"
def meter_profiles():
    return [{"id":f"generic-{k}","source":"generic",**v} for k,v in GENERIC_PROFILES.items()]+store.list("meter_profiles")
@app.get("/api/meter-profiles")
def get_meter_profiles(u=Depends(user)):return {"profiles":meter_profiles()}
@app.post("/api/meter-profiles")
def create_profile(p:MeterProfile,u=Depends(writer)):
    try:
        data=validate_profile({**obj(p),"source":"custom","verified":False})
        if any(r["name"] not in {x["name"] for x in GENERIC_PROFILES[p.kind]["registers"]} for r in data["registers"]):
            raise ValueError("Unknown generated measurement name. Use a generic point name and customize its register mapping.")
    except (KeyError,ValueError,TypeError,OverflowError) as e:fail(422,str(e))
    data["id"]=uid();store.execute("INSERT INTO meter_profiles VALUES(?,?)",(data["id"],json.dumps(data)))
    store.audit(u["username"],"meter_profile.create",data["id"],data["name"]);return data
@app.get("/api/controllers")
def controllers(u=Depends(user)):return store.list("controllers")
@app.post("/api/controllers")
def add_controller(c:Controller,u=Depends(admin)):
    d=obj(c);d["serial"]=d["serial"].strip()
    if not d["serial"]:fail(422,"Serial is required")
    d["name"]=d["name"].strip() or d["serial"];d["adapter_config"]=checked_config(d["adapter_config"]);d["id"]=uid();d["created_at"]=now()
    try:store.controller(d)
    except sqlite3.IntegrityError:fail(409,"Serial already registered")
    store.audit(u["username"],"controller.register",d["id"],d["serial"]);return d
@app.get("/api/sessions")
def sessions(u=Depends(user)):return store.list("sessions")
@app.get("/api/sessions/{id}")
def get_session(id:str,u=Depends(user)):return session(id)
@app.post("/api/sessions")
async def start(req:SessionRequest,u=Depends(writer)):
    d=obj(req);c=controller(req.controller_id)
    if installer.lock_for_qa(c):fail(409,"Controller installation is active, incomplete, or requires recovery")
    if set(d["modules"])-{m[0] for m in MODULES}:fail(422,"Unknown test module")
    try:ipaddress.ip_address(req.host)
    except ValueError:fail(422,"Specify a valid local bind address")
    if req.mode!="software" and u["role"]!="admin":fail(403,"Physical QA requires administrator authorization in this release")
    if req.scenario not in {x["id"] for x in catalog()["scenarios"]}:fail(422,"Unknown scenario")
    chosen={p["id"]:p for p in meter_profiles()}
    if any(id not in chosen for id in req.meter_profile_ids):fail(422,"Unknown meter profile")
    d["meter_profiles"]=[chosen[id] for id in req.meter_profile_ids]
    try:return engine.start(d,c,u["username"])
    except ValueError as exc:fail(409,str(exc))
@app.post("/api/sessions/{id}/cancel")
async def cancel(id:str,u=Depends(writer)):
    session(id)
    if not engine.cancel(id):fail(409,"Session not active")
    store.audit(u["username"],"session.cancel_requested",id);return {"ok":True}
@app.post("/api/sessions/{id}/approval")
def approve(id:str,a:Approval,u=Depends(writer)):
    s=session(id)
    if s["state"] not in TERMINAL:fail(409,"Finalize the test before recording approval")
    if s.get("sync_status") in ("Queued","Synced"):fail(409,"Synced or queued approval is immutable; open a retest")
    if (s.get("approval") or {}).get("status")=="Tested & Approved":fail(409,"Approved report is immutable; create a new test")
    if a.status=="Tested & Approved" and not approval_eligible(s):fail(409,"Approval blocked: verified physical evidence, mandatory passes and cleanup are required")
    if a.status=="Tested" and s["state"]!="completed":fail(409,"Only completed sessions may be marked tested")
    entry={**obj(a),"engineer":u["username"],"at":now()}
    s.setdefault("approval_history",[]).append(entry);s["approval"]=entry;store.save_session(s)
    store.audit(u["username"],"session.approval",id,a.status)
    try:
        generate_report(s,"detailed",DATA/"reports")
        if a.status=="Tested & Approved":generate_report(s,"certificate",DATA/"reports")
    except Exception:store.audit("system","report.generation_pending",id,"Download can retry generation")
    return s
@app.get("/api/sessions/{id}/reports/{kind}")
def report(id:str,kind:str,u=Depends(user)):
    s=session(id)
    try:path=generate_report(s,kind,DATA/"reports")
    except ReportUnavailable as e:fail(409,str(e))
    return FileResponse(path,filename=path.name)
@app.post("/api/sessions/{id}/sync")
async def sync(id:str,u=Depends(writer)):
    s=session(id)
    if s["mode"]=="software":fail(409,"Software-only results cannot be synchronized as factory hardware QA")
    if s["state"] not in TERMINAL:fail(409,"Complete testing first")
    if s.get("sync_status")=="Synced":return s
    if not s.get("sync_snapshot"):
        snapshot={k:v for k,v in s.items() if not k.startswith("sync_")}
        kinds=["detailed","json"]+([] if not approval_eligible(s) or (s.get("approval") or {}).get("status")!="Tested & Approved" else ["certificate"])
        paths=[str(generate_report(snapshot,k,DATA/"reports")) for k in kinds]
        s["sync_snapshot"]=snapshot;s["sync_paths"]=paths
    s["sync_status"]="Queued";store.save_session(s);store.audit(u["username"],"sync.queued",id)
    if store.settings().get("device_manager",{}).get("enabled"):await sync_one(id)
    return session(id)
@app.get("/api/dashboard")
def dashboard(u=Depends(user)):return {"controllers":store.list("controllers"),"sessions":store.list("sessions"),"host":host_metrics(),"ports":ports()}
@app.get("/api/settings")
def settings(u=Depends(user)):return store.settings()
@app.put("/api/settings")
def set_settings(data:dict,u=Depends(admin)):
    if set(data)-{"device_manager","retention_days"}:fail(422,"Unknown settings")
    manager=checked_config(data.get("device_manager",{}))
    try:days=int(data.get("retention_days",365))
    except (TypeError,ValueError):fail(422,"Retention days must be numeric")
    if not 7<=days<=3650:fail(422,"Retention must be 7–3650 days")
    value={"device_manager":manager,"retention_days":days}
    store.put_settings(value);store.audit(u["username"],"settings.update");return value
@app.get("/api/audit")
def audit(u=Depends(admin)):return [dict(x) for x in store.query("SELECT * FROM audit ORDER BY seq DESC LIMIT 500")]
@app.websocket("/api/live")
async def live(ws:WebSocket):
    await ws.accept()
    try:
        token=await asyncio.wait_for(ws.receive_text(),timeout=5)
        if not store.user(token):await ws.close(code=1008);return
        while store.user(token):
            await ws.send_json({"sessions":store.list("sessions"),"host":host_metrics()})
            await asyncio.sleep(2)
    except (WebSocketDisconnect,TimeoutError,RuntimeError):pass
    finally:
        try:await ws.close()
        except RuntimeError:pass

@app.get("/health")
def health():return {"status":"ok","version":"0.3.1"}
dist=Path(os.environ.get("NEXA_QA_FRONTEND",str(ROOT/"frontend/dist")))
if dist.is_dir():
    app.mount("/",StaticFiles(directory=dist,html=True),name="frontend")
else:
    @app.get("/")
    def index():return {"name":"Nexa QA Manager","setup":"Build frontend (npm ci && npm run build) then restart the application.","docs":"/docs"}
