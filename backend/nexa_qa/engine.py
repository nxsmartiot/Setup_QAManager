from __future__ import annotations
import asyncio, ipaddress, math, re, time
from datetime import datetime, timezone
from .store import now, uid
from .catalog import MODULES
from .simulation import Simulator, probe_tcp
from .adapters import NX400Adapter
try:
    import psutil
except ImportError:
    psutil=None

def host_metrics():
    if not psutil: return {"cpu":None,"ram":None,"disk":None}
    return {"cpu":psutil.cpu_percent(interval=None),"ram":psutil.virtual_memory().percent,"disk":psutil.disk_usage(".").percent}

def approval_eligible(s):
    mandatory=[r for r in s["results"] if r["classification"]=="mandatory"]
    return bool(s["mode"]!="software" and s["state"]=="completed" and s.get("hardware_verified") is True
        and s.get("cleanup_verified") is True and mandatory and all(r["status"]=="Passed" for r in mandatory)
        and any(r["module"]=="cleanup" and r["status"]=="Passed" for r in mandatory)
        and any(r["module"] in {"modbus_tcp","modbus_rtu","bacnet","real_hardware"} and r["status"]=="Passed" for r in mandatory))

class Engine:
    def __init__(self,store,report_dir=None):
        self.report_dir=report_dir;self.store=store; self.tasks={}; self.cancels={}; self.locks={}
        for s in store.list("sessions"):
            if s["state"] in ("pending","running"):
                s["state"]="interrupted"; s["finished_at"]=now()
                for r in s["results"]:
                    if r["status"] in ("Pending","Running"):
                        r.update(status="Blocked",detail="Workstation restarted before test completion")
                if s["mode"]!="software":
                    s["cleanup_verified"]=False; s["recovery_required"]=True
                self.log(s,"Interrupted run recovered. Physical runs require manual reconciliation.")
                self.save(s); self.store.audit("system","session.interrupted",s["id"])
    def save(self,s): self.store.save_session(s)
    def log(self,s,msg):
        s["logs"].append({"at":now(),"message":str(msg)[:1000]})
        s["logs"]=s["logs"][-500:]
    def result(self,s,module,status,detail,evidence=None):
        r=next(x for x in s["results"] if x["module"]==module)
        if r["classification"] in ("disabled","not applicable","deferred"): return
        r.update(status=status,detail=detail,evidence=evidence or {})
        self.log(s,f"{module}: {status} — {detail}")
        self.save(s)
    def active_module(self,s,m):
        return any(r["module"]==m and r["classification"] in ("mandatory","optional") for r in s["results"])
    def resources(self,req,controller):
        ports=[str(p).upper() for p in req.get("com_ports",[])]
        if len(set(ports))!=len(ports): raise ValueError("Duplicate COM port")
        if any(not re.fullmatch(r"COM[1-9][0-9]{0,3}|/DEV/TTY[A-Z0-9_/-]+",p) for p in ports):
            raise ValueError("Invalid serial port name")
        res=["controller:"+controller["id"]]+["serial:"+p for p in ports]
        if req["mode"]!="software":
            base=controller.get("base_url") or controller.get("ip")
            if base: res.append("network-controller:"+str(base).lower().rstrip("/"))
        if req.get("tcp_port"): res.append("tcp:"+str(req["tcp_port"]))
        return res
    def start(self,req,controller,actor):
        mode=req["mode"]
        if controller.get("commissioned",True) and mode!="software":
            raise ValueError("Physical QA requires a registered uncommissioned factory controller")
        for old in self.store.list("sessions"):
            if old["controller"]["id"]==controller["id"] and old.get("recovery_required") and mode!="software":
                raise ValueError("An interrupted or unclean physical run requires factory reconciliation")
        res=self.resources(req,controller)
        if any(k in self.locks for k in res): raise ValueError("A controller, COM port or TCP port is already reserved")
        selections=req.get("modules",{})
        rows=[]
        for key,label,default in MODULES:
            cls=selections.get(key,default if mode!="software" else ("mandatory" if key in ("modbus_tcp","cleanup") else "disabled"))
            if key=="cleanup": cls="mandatory"
            status={"disabled":"Skipped","deferred":"Skipped","not applicable":"Not applicable"}.get(cls,"Pending")
            rows.append({"module":key,"label":label,"classification":cls,"status":status,"detail":cls if status!="Pending" else "Awaiting execution","evidence":{}})
        if req.get("scenario","normal")!="normal" and mode!="software":
            raise ValueError("Fault scenarios require a validated physical integration. Use software mode.")
        public_controller={k:v for k,v in controller.items() if k!="adapter_config"}
        s={"id":uid(),"controller":public_controller,"mode":mode,"profile":req["profile"],"created_at":now(),
           "created_by":actor,"finished_at":None,"state":"pending","progress":0,"results":rows,"logs":[],
           "metrics":[],"approval":None,"cleanup_verified":False,"hardware_verified":False,"recovery_required":False,
           "sync_status":"Not queued","count":req["count"],"duration_seconds":req["duration_seconds"],
           "seed":req.get("seed",42),"scenario":req.get("scenario","normal"),"resources":res,"meter_profile_ids":req.get("meter_profile_ids",[]),
           "metrics_summary":{},"configuration":{k:req[k] for k in ("host","tcp_port","com_ports","baudrate") if k in req}}
        for k in res:self.locks[k]=s["id"]
        self.save(s); self.store.audit(actor,"session.started",s["id"],mode)
        cancel=asyncio.Event();self.cancels[s["id"]]=cancel
        self.tasks[s["id"]]=asyncio.create_task(self.run(s,req,controller,cancel))
        return s
    def cancel(self,id):
        if id not in self.cancels: return False
        self.cancels[id].set();return True
    async def run(self,s,req,controller,cancel):
        sims=[]; adapter=None; touched=False; completed=False; started=time.monotonic()
        s["state"]="running";self.log(s,"Session started. Evidence source: "+("local software loopback only" if s["mode"]=="software" else "physical controller adapter"));self.save(s)
        try:
            if s["mode"]=="software":
                if self.active_module(s,"modbus_tcp"):
                    sim_count=req["count"]
                    endpoints=[]
                    for b in range(math.ceil(sim_count/247)):
                        sim=Simulator(min(247,sim_count-b*247),req.get("seed",42)+b,update_interval=1.0, profiles=req.get("meter_profiles") or None)
                        sims.append(sim)
                        bound=await sim.start_tcp("127.0.0.1",req.get("tcp_port",0) if b==0 else 0)
                        endpoints.append((sim,bound))
                    self.log(s,f"Listening on {len(endpoints)} isolated TCP endpoint(s) for {sim_count} virtual units")
                    self.result(s,"modbus_tcp","Running","Independent wire-level reads on local TCP")
                else: endpoints=[]
                for r in s["results"]:
                    if r["status"]=="Pending" and r["module"] not in ("modbus_tcp","cleanup"):
                        self.result(s,r["module"],"Blocked","Requires physical interfaces or a verified integration; no hardware test was executed")
                count=0; failed=0; evidence=[]; duration=req["duration_seconds"]
                scenario=req.get("scenario","normal")
                if scenario!="normal":
                    mapping={"rapid":"rapid_change","delay":"delayed","wrong_register":"incorrect_mapping"}
                    for sim,_ in endpoints:
                        try: sim.schedule(mapping.get(scenario,scenario))
                        except ValueError: self.log(s,"Scenario driver unavailable; not validated.")
                    self.log(s,"Fault scenario enabled where implemented; acceptance remains conservative.")
                while not cancel.is_set():
                    cycle_start=time.monotonic()
                    for sim,port in endpoints:
                        snapshot=sim.snapshot()
                        for dev in sim.devices:
                            if cancel.is_set():break
                            reg=dev["registers"][0]
                            try:
                                val=await asyncio.wait_for(probe_tcp("127.0.0.1",port,dev["unit_id"],reg),2)
                                trace=sim.last_served().get(dev["serial"],{})
                                expected=trace.get("values",{}).get(reg["name"],snapshot[dev["serial"]][reg["name"]])
                                ok=math.isclose(float(val),float(expected),rel_tol=1e-5,abs_tol=1e-4)
                                count+=1; failed+=not ok
                                if len(evidence)<30: evidence.append({"unit":dev["unit_id"],"port":port,"serial":dev["serial"],"point":reg["name"],"expected":expected,"actual":val,"matched":ok})
                            except Exception as e:
                                count+=1;failed+=1
                                if len(evidence)<30:evidence.append({"unit":dev["unit_id"],"port":port,"error":str(e)[:200]})
                    elapsed=time.monotonic()-started
                    metric={"at":now(),"host":host_metrics(),"reads":count,"errors":failed,"cycle_ms":round((time.monotonic()-cycle_start)*1000,1)}
                    s["metrics"].append(metric);s["metrics"]=s["metrics"][-1000:]
                    s["progress"]=min(95,int(elapsed/duration*95));s["metrics_summary"]={"reads":count,"errors":failed,"success_rate":round(100*(count-failed)/count,2) if count else None}
                    self.save(s)
                    if elapsed>=duration:break
                    try: await asyncio.wait_for(cancel.wait(), min(1,max(.05,duration-elapsed)))
                    except TimeoutError: pass
                if self.active_module(s,"modbus_tcp"):
                    status="Cancelled" if cancel.is_set() else "Passed" if count>0 and not failed and scenario=="normal" else "Failed" if failed else "Blocked"
                    detail=f"{count-failed}/{count} independent local wire reads matched. Not NX400 evidence."
                    if scenario!="normal":detail+=" Selected scenario not validated."
                    self.result(s,"modbus_tcp",status,detail,{"sample":evidence,"reads":count,"errors":failed,"scope":"software-loopback"})
                completed=not cancel.is_set()
            else:
                config={**controller.get("adapter_config",{}),"base_url":controller.get("base_url") or controller.get("adapter_config",{}).get("base_url")}
                adapter=NX400Adapter(config,controller["serial"])
                identity=await adapter.identity()
                self.result(s,"rest_api","Passed","Authenticated identity endpoint returned expected serial",{"serial":controller["serial"]})
                if cancel.is_set():return
                # Current source has no scoped QA API. Enforce contract via dedicated adapter.
                if not config.get("factory_authorized"): raise RuntimeError("Factory-authorized QA contract is not configured")
                if s["mode"] not in ("simulation","regression"):
                    raise RuntimeError("Physical and hybrid workflows require verified hardware-specific test drivers")
                if not self.active_module(s,"modbus_tcp") and not self.active_module(s,"modbus_rtu"):
                    raise RuntimeError("At least one Modbus protocol must be enabled")
                host=req.get("host","127.0.0.1")
                if ipaddress.ip_address(host).is_loopback and self.active_module(s,"modbus_tcp"):
                    raise RuntimeError("Select the isolated test LAN IP visible to NX400, not localhost")
                # All devices are individually identified by endpoint and session.
                descriptors=[]; by_serial={}; remaining=req["count"]; b=0
                if self.active_module(s,"modbus_rtu"):
                    ports=req.get("com_ports",[])
                    if not ports: raise RuntimeError("RTU enabled but no COM port assigned")
                    # Spread virtual meters across available serial buses; reserve half for TCP if enabled.
                    n=remaining//2 if self.active_module(s,"modbus_tcp") else remaining
                    n=max(1,n)
                    if n>len(ports)*247: raise RuntimeError("RTU address capacity exceeded; allocate more channels")
                    for i,port in enumerate(ports):
                        k=min(247,(n+i)//len(ports))
                        if k<=0:continue
                        sim=Simulator(k,req.get("seed",42)+b,update_interval=1.0, profiles=req.get("meter_profiles") or None);sims.append(sim);b+=1
                        await sim.start_rtu(port,req["baudrate"])
                        for d in sim.devices:
                            name=f"QA-{s['id'][:8]}-{b}-{d['unit_id']}"
                            descriptors.append({**d,"serial":name,"protocol":"modbus_rtu","qa_bus":i+1,"host_com_port":port})
                            by_serial[name]=(sim,d,"modbus_rtu")
                    remaining-=n
                if self.active_module(s,"modbus_tcp"):
                    if remaining<=0:raise RuntimeError("Allocate at least two virtual meters for both protocols")
                    for i in range(math.ceil(remaining/247)):
                        sim=Simulator(min(247,remaining-i*247),req.get("seed",42)+b,update_interval=1.0, profiles=req.get("meter_profiles") or None);sims.append(sim);b+=1
                        port=await sim.start_tcp(host,req.get("tcp_port",0) if i==0 else 0)
                        for d in sim.devices:
                            name=f"QA-{s['id'][:8]}-{b}-{d['unit_id']}"
                            descriptors.append({**d,"serial":name,"protocol":"modbus_tcp","host":host,"port":port})
                            by_serial[name]=(sim,d,"modbus_tcp")
                backup=await adapter.backup(s["id"])
                if not isinstance(backup,dict) or not backup.get("backup_id"):raise RuntimeError("Verified backup identifier missing")
                s["backup_id"]=str(backup["backup_id"]);self.save(s)
                if cancel.is_set():return
                touched=True;s["recovery_required"]=True;self.save(s)
                await adapter.configure(s["id"],descriptors)
                start_utc=datetime.now(timezone.utc); valid={}; invalid={}; examples=[]; total=0; seen=set()
                for module in ("modbus_tcp","modbus_rtu"):
                    if self.active_module(s,module):self.result(s,module,"Running","Checking independent controller readings against simulator evidence")
                while not cancel.is_set():
                    response=await adapter.readings(s["id"])
                    records=response.get("readings",[]) if isinstance(response,dict) else []
                    for row in records:
                        key=row.get("serial")
                        if key not in by_serial:continue
                        sim,d,module=by_serial[key];point=row.get("point")
                        try:
                            timestamp=datetime.fromisoformat(str(row["timestamp"]).replace("Z","+00:00"))
                            if timestamp.tzinfo is None or timestamp<start_utc or (datetime.now(timezone.utc)-timestamp).total_seconds()>120 or (timestamp-datetime.now(timezone.utc)).total_seconds()>5:continue
                            trace=next((event for event in reversed(sim.request_log) if event.get("serial")==d["serial"] and event.get("response_valid") and point in event.get("values",{}) and -2 <= (timestamp-datetime.fromisoformat(event["timestamp"].replace("Z","+00:00"))).total_seconds() <= 120),None)
                            if trace is None:continue
                            register=next((r for r in d["registers"] if r["name"]==point),None)
                            if not register or row.get("unit")!=register.get("unit") or row.get("quality") not in ("good","valid"):continue
                            unique=(key,point,row["timestamp"])
                            if unique in seen:continue
                            seen.add(unique)
                            expected=trace["values"][point];actual=float(row["value"])
                            if not math.isfinite(actual):raise ValueError()
                            if row.get("session_id")!=s["id"]:continue
                            # Require the simulator actually answered a protocol request for this unit.
                            if not sim.request_log:continue
                            total+=1
                            ok=math.isclose(actual,float(expected),rel_tol=1e-5,abs_tol=1e-3)
                            if ok:valid.setdefault(module,set()).add((key,point))
                            else:invalid[module]=invalid.get(module,0)+1
                            if len(examples)<50:examples.append({"serial":key,"point":point,"expected":expected,"actual":actual,"matched":ok,"timestamp":row["timestamp"]})
                        except (KeyError,TypeError,ValueError,OverflowError):continue
                    elapsed=time.monotonic()-started
                    try: metrics=await adapter.metrics()
                    except Exception: metrics={}
                    s["metrics"].append({"at":now(),"host":host_metrics(),"controller":metrics,"reads":total})
                    s["metrics"]=s["metrics"][-1000:];s["progress"]=min(95,int(elapsed/req["duration_seconds"]*95));self.save(s)
                    if elapsed>=req["duration_seconds"]:break
                    try:await asyncio.wait_for(cancel.wait(),min(2,max(.1,req["duration_seconds"]-elapsed)))
                    except TimeoutError:pass
                for m in ("modbus_tcp","modbus_rtu"):
                    if not self.active_module(s,m):continue
                    expected_points={(key,r["name"]) for key,x in by_serial.items() if x[2]==m for r in x[1]["registers"]}; expected_count=len(expected_points); matched=len(valid.get(m,set()) & expected_points)
                    status="Cancelled" if cancel.is_set() else "Passed" if expected_count and matched==expected_count and not invalid.get(m,0) else "Failed"
                    self.result(s,m,status,f"{matched}/{expected_count} independently observed datapoint(s); {invalid.get(m,0)} mismatches",{"sample":examples,"scope":"controller-observed"})
                # Evidence can be promoted only from the dedicated authenticated physical contract
                # after all enabled Modbus points have valid controller results joined to wire traces.
                # Loopback HTTP fixtures can never be promoted.
                protocol_results=[r for r in s["results"] if r["module"] in ("modbus_tcp","modbus_rtu") and r["classification"] in ("mandatory","optional")]
                s["hardware_verified"]=bool(protocol_results and all(r["status"]=="Passed" for r in protocol_results) and identity.get("commissioned") is False and not config.get("allow_loopback_http") and not cancel.is_set())
                completed=not cancel.is_set()
        except Exception as exc:
            self.log(s,"Execution stopped safely: "+str(exc)[:350])
            for r in s["results"]:
                if r["status"] in ("Pending","Running") and r["module"]!="cleanup":
                    self.result(s,r["module"],"Blocked","Execution prerequisite unavailable or failed")
        finally:
            stop_ok=True
            for sim in reversed(sims):
                try:await sim.stop()
                except Exception:stop_ok=False
            if s["mode"]=="software":
                s["cleanup_verified"]=stop_ok
            elif touched and adapter:
                try:
                    preview=await adapter.cleanup_preview(s["id"])
                    await adapter.cleanup(s["id"])
                    result=await adapter.verify_cleanup(s["id"])
                    s["cleanup_verified"]=bool(stop_ok and isinstance(result,dict) and result.get("temporary_resources_remaining")==0 and result.get("configuration_restored") is True and result.get("identity_unchanged") is True)
                except Exception as e:self.log(s,"Cleanup not verified: "+str(e)[:250])
                s["recovery_required"]=not s["cleanup_verified"]
            else:
                s["cleanup_verified"]=False
            if adapter:
                try:await adapter.close()
                except Exception:pass
            self.result(s,"cleanup","Passed" if s["cleanup_verified"] else "Blocked","Local listeners closed" if s["mode"]=="software" and stop_ok else "Scoped restoration verified" if s["cleanup_verified"] else "Physical restoration not verified")
            for r in s["results"]:
                if r["status"] in ("Pending","Running"):
                    self.result(s,r["module"],"Cancelled" if cancel.is_set() else "Blocked","Not executed or driver unavailable")
            s["state"]="cancelled" if cancel.is_set() else "completed" if completed else "failed"
            s["progress"]=100 if completed else s["progress"];s["finished_at"]=now();self.log(s,"Session finalized. No unexecuted test counted as passed.")
            self.save(s);self.store.audit("system","session.finalized",s["id"],s["state"])
            if self.report_dir:
                # Retain a completion snapshot even when no user downloads it.
                try:
                    from .reports import generate_report
                    await asyncio.to_thread(generate_report,s,"detailed",self.report_dir)
                    await asyncio.to_thread(generate_report,s,"json",self.report_dir)
                except Exception:
                    self.store.audit("system","report.generation_pending",s["id"],"Download can retry generation")
            for k in s["resources"]:self.locks.pop(k,None)
            self.cancels.pop(s["id"],None);self.tasks.pop(s["id"],None)
    async def shutdown(self):
        for ev in list(self.cancels.values()):ev.set()
        if self.tasks:await asyncio.gather(*list(self.tasks.values()),return_exceptions=True)
