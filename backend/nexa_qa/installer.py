"""Persistent, fail-closed commissioning workflow. SSH passwords live only in RAM."""
from __future__ import annotations
import asyncio, hashlib, ipaddress, json, os, re, threading, time
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from .store import now, uid

TERMINAL={"completed","blocked","failed","cancelled","interrupted"}
ACTIVE={"pending","running","awaiting_network_confirmation"}
PLAN_TTL=600

class InstallerError(RuntimeError):
    pass

def future(seconds):
    return (datetime.now(timezone.utc)+timedelta(seconds=seconds)).isoformat(timespec="milliseconds")

def iso_epoch(s):
    return datetime.fromisoformat(s.replace("Z","+00:00")).timestamp()

def _network():
    from . import installer_network as n
    return n

def _packages():
    from . import installer_packages as p
    return p

def identity(inv):
    # Machine ID / serial are not always unique on vendor-cloned images. Include
    # stable hardware Ethernet addresses alongside authenticated SSH host key.
    ifaces=inv.get("interfaces",[])
    if not isinstance(ifaces,list):ifaces=[]
    macs=sorted({str(x.get("mac") or x.get("address") or "").lower() for x in ifaces if isinstance(x,dict) and (x.get("physical") is True or x.get("type") in ("ether","physical","ethernet")) and re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}",str(x.get("mac") or x.get("address") or ""))})
    # Stable physical list provided by discovery, not a synthetic bridge MAC.
    raw=inv.get("identity")
    if isinstance(raw,dict):
        machine=str(raw.get("machine_id") or inv.get("machine_id") or "").strip()
        serial=str(raw.get("serial") or inv.get("serial") or "").strip()
    else:
        machine=str(inv.get("machine_id") or raw or "").strip()
        serial=str(inv.get("serial") or "").strip()
    # Fallback to discovery's separate physical interface list if applicable.
    extra=inv.get("physical_interfaces",[])
    if isinstance(extra,list):
        for x in extra:
            if isinstance(x,dict):
                val=str(x.get("mac") or x.get("address") or "").lower()
                if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}",val):macs.append(val)
    macs=sorted(set(macs))
    if not machine and not serial:raise InstallerError("No stable controller identity was discovered. Do not provision this device.")
    return {"machine_id":machine,"hardware_serial":serial,"physical_macs":macs}

def same_identity(expected,actual):
    if expected["machine_id"] and actual["machine_id"]!=expected["machine_id"]:return False
    if expected["hardware_serial"] and actual["hardware_serial"]!=expected["hardware_serial"]:return False
    # Physical MACs must remain present even after creating the bridge.
    if expected["physical_macs"] and not set(expected["physical_macs"]).issubset(actual["physical_macs"]):return False
    return bool(expected["machine_id"] or expected["hardware_serial"])

def safe_inventory(inv):
    # The discovery module emits an allowlisted structured inventory. Never
    # retain raw command output or passwords in commissioning journals.
    allowed={"hostname","machine_id","serial","hardware_serial","identity","arch","architecture","os","os_id","os_version","os_release","interfaces","physical_interfaces","network_manager","networkd","networkd_active","routes","default_routes","disks","storage","memory","cpu","root","uid","services","firmware","application_version","ssh_connection","systemd","network_files","networkd_configs","network_conflicts","network_warnings","warnings","kernel","uptime","dpkg_arch","hardware","service_status","capabilities","manager","manager_states","serials","routes6","rollback_supported","inventory_complete","config_digest","fingerprint","ssh_server_ip","host","port","filesystems","packages","vpn_status","application_status","system_services","vpn"}
    return {k:v for k,v in inv.items() if k in allowed}

def progress(job):
    steps=job.get("steps",[])
    done=sum(s["status"] in (("passed","skipped") if job.get("plan",{}).get("deployment") else ("passed","skipped","blocked","failed","cancelled")) for s in steps)
    return min(100,round(100*done/max(len(steps),1)))

def safe_message(exc):
    if isinstance(exc,InstallerError):return str(exc)[:420]
    # Only exception classes from our deliberately redacted adapter modules.
    if isinstance(exc,ValueError) or exc.__class__.__module__ in ("nexa_qa.installer_network","nexa_qa.installer_packages"):
        return str(exc)[:420]
    return "Operation could not be verified ("+exc.__class__.__name__+"). Check physical connection and requirements."

@dataclass
class Inspection:
    id:str
    actor:str
    host:str
    port:int
    username:str
    fingerprint:str
    allow_non_private:bool
    inv:dict
    transport:Any
    expiry:float
    used:bool=False
    current_password:str|None=field(default=None,repr=False)

@dataclass
class Prepared:
    id:str
    inspection:Inspection
    plan:dict
    expiry:float

@dataclass
class ActiveRun:
    job:dict
    inspection:Inspection
    plan:dict
    new_password:str|None
    cancel:threading.Event=field(default_factory=threading.Event)
    transaction:dict|None=None
    transport:Any=None
    current_password:str|None=field(default=None,repr=False)

class InstallerManager:
    def __init__(self,store,data_dir:Path,qa_engine):
        self.store=store;self.data_dir=data_dir;self.qa_engine=qa_engine
        self.inspections={};self.plans={};self.active={};self.tasks={};self.lock=threading.RLock()
        self.catalog=None;self.confirming=set()
        for job in store.list("installer_jobs"):
            if job.get("state") in ACTIVE:
                job["state"]="interrupted";job["error"]="Workstation restarted. Reconcile controller and rollback status manually before retry."
                job["recovery_required"]=True
                for step in job["steps"]:
                    if step["status"] in ("pending","running","awaiting_confirmation"):step.update(status="blocked",detail="Interrupted; physical state not verified",finished_at=now())
                self.log(job,"Installation interrupted; no success inferred from previous progress.")
                self.save(job)
    def package_catalog(self):
        if self.catalog is None:self.catalog=_packages().PackageCatalog(self.data_dir/"packages",inbox=self.data_dir/"package-inbox",approved_download_hosts=os.getenv("NEXA_APPROVED_PACKAGE_HOSTS","").split(","))
        return self.catalog
    def save(self,job):
        with self.lock:
            job["updated_at"]=now();job["progress"]=progress(job);self.store.save_install_job(job)
    def log(self,job,message):
        with self.lock:
            job.setdefault("logs",[]).append({"at":now(),"message":str(message)[:500]})
            job["logs"]=job["logs"][-300:]
    def step(self,job,id,status,detail=""):
        with self.lock:
            s=next(x for x in job["steps"] if x["id"]==id)
            s["status"]=status;s["detail"]=str(detail)[:500]
            if status=="running" and not s.get("started_at"):s["started_at"]=now()
            if status in ("passed","skipped","blocked","failed","cancelled"):s["finished_at"]=now()
            self.log(job,s["label"]+": "+status+((" — "+detail) if detail else ""));self.save(job)
    def get(self,id):
        job=self.store.get("installer_jobs",id)
        if not job:raise InstallerError("Installation job not found")
        return job
    def list(self):return self.store.list("installer_jobs")
    def expiration(self):
        # Remove idle unconsumed connections and plans; no credentials are retained.
        t=time.time()
        for k,p in list(self.plans.items()):
            if p.expiry<=t:self.plans.pop(k,None)
        for k,i in list(self.inspections.items()):
            if i.expiry<=t and not i.used:
                try:i.transport.close()
                except Exception:pass
                self.inspections.pop(k,None)
        for k,i in list(self.inspections.items()):
            if i.used:self.inspections.pop(k,None)
    def _target(self,host,allow_non_private):
        try:ip=ipaddress.ip_address(host)
        except ValueError:raise InstallerError("Enter the controller's numeric IPv4 address")
        if ip.version!=4 or ip.is_loopback or ip.is_multicast or ip.is_unspecified:raise InstallerError("Enter a valid directly connected controller IPv4 address")
        private=any(ip in ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16","169.254.0.0/16"))
        if not private:raise InstallerError("Only RFC1918 private controller addresses are supported. Confirm the factory IP on the isolated bench.")
        return str(ip)
    async def host_key(self,host,port,allow_non_private):
        host=self._target(host,allow_non_private)
        try:return await asyncio.to_thread(_network().inspect_host_key,host,port,allow_non_private=allow_non_private)
        except TypeError:
            if allow_non_private:raise InstallerError("Non-private factory addressing is not supported by this transport")
            return await asyncio.to_thread(_network().inspect_host_key,host,port)
    async def connect(self,host,port,username,password,fingerprint,allow_non_private):
        host=self._target(host,allow_non_private)
        try:return await asyncio.to_thread(_network().SSHTransport.connect,host,username,password,fingerprint,port=port,allow_non_private=allow_non_private)
        except TypeError:
            if allow_non_private:raise InstallerError("Non-private factory addressing is not supported by this transport")
            return await asyncio.to_thread(_network().SSHTransport.connect,host,username,password,fingerprint,port=port)
    async def inspect(self,actor,host,port,username,password,fingerprint,allow_non_private,automatic=False):
        self.expiration()
        if len(self.inspections)>=12:raise InstallerError("Too many open inspections; wait or close an existing inspection")
        t=await self.connect(host,port,username,password,fingerprint,allow_non_private)
        try:
            inv=await asyncio.to_thread(_network().inventory,t)
            identity(inv)
            fingerprint=getattr(t,"fingerprint",fingerprint);id=uid();self.inspections[id]=Inspection(id,actor,host,port,username,fingerprint,allow_non_private,inv,t,time.time()+PLAN_TTL,current_password=password if automatic else None)
            self.store.audit(actor,"installer.inspect",id,"Authenticated read-only inventory")
            return {"inspection_id":id,"expires_at":future(PLAN_TTL),"fingerprint":fingerprint,"inventory":safe_inventory(inv)}
        except Exception:
            t.close();raise
    def _conflicts(self,serial,host,fp=None,ident=None,ignore=None,service_ip=None):
        for j in self.list():
            if j.get("id")==ignore:continue
            if j.get("state") not in ACTIVE and not j.get("recovery_required"):continue
            if str(j.get("serial","")).casefold()==serial.casefold() or bool(({host,service_ip}-{None}) & {j.get("original_host"),j.get("service_ip")}) or (fp and j.get("fingerprint")==fp) or (ident and j.get("identity")==ident):
                raise InstallerError("Another setup session or unresolved recovery already owns this controller")
        for s in self.store.list("sessions"):
            if s.get("state") not in ("pending","running"):continue
            c=s.get("controller") or {}
            if str(c.get("serial","")).casefold()==serial.casefold() or c.get("ip") in ({host,service_ip}-{None}):
                raise InstallerError("A QA session is active for this controller")
        for c in self.store.list("controllers"):
            if str(c.get("serial","")).casefold()==serial.casefold() and c.get("commissioned",True):
                raise InstallerError("This serial is registered as commissioned; factory setup is blocked")
    def lock_for_qa(self,controller):
        latest=None
        for j in self.list():
            if str(j.get("serial","")).casefold()==str(controller.get("serial","")).casefold() or (controller.get("ip") and controller.get("ip") in (j.get("original_host"),j.get("service_ip"))):
                if j.get("state") in ACTIVE or j.get("recovery_required"):return True
                if latest is None and j.get("plan",{}).get("deployment") and str(j.get("serial","")).casefold()==str(controller.get("serial","")).casefold():latest=j
        return latest is not None and latest.get("state")!="completed"
    async def plan(self,actor,body):
        self.expiration()
        ins=self.inspections.get(body["inspection_id"])
        if not ins or ins.actor!=actor or ins.used:raise InstallerError("Inspection expired or already used. Reconnect and inspect again.")
        if not body.get("precommissioned"):raise InstallerError("Confirm this is an uncommissioned factory controller")
        ser=body["serial"].strip()
        if not ser:raise InstallerError("Enter the physical serial from the device label")
        hostname=body["hostname"].strip().lower()
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?",hostname):raise InstallerError("Hostname must be a DNS label (letters, digits, hyphens); use nexa-400")
        inv=ins.inv;ident=identity(inv)
        self._conflicts(ser,ins.host,ins.fingerprint,ident)
        if ins.username!="root":raise InstallerError("Factory changes require an authenticated root account")
        if inv.get("root") is not True or inv.get("uid") not in (None,0,"0"):raise InstallerError("Remote account is not root")
        if body.get("configure_network"):
            net=await asyncio.to_thread(_network().create_network_plan,inv,body["service_iface"],tuple(body["bridge_ifaces"]),body["service_cidr"],body["rollback_seconds"])
        else:net=None
        catalog=self.package_catalog()
        records=[await asyncio.to_thread(catalog.load,pid) for pid in body["package_ids"]]
        if len(set(body["package_ids"]))!=len(body["package_ids"]):raise InstallerError("Duplicate package selections")
        deployment=body.get("deployment")
        if deployment:
            from .deployment import DeploymentProfile
            deployment=DeploymentProfile.model_validate(deployment).model_dump()
            if not deployment["device_id"] or not deployment["release"]:raise InstallerError("Advanced installation requires device ID and target software release")
            if not net or not body.get("change_password"):raise InstallerError("Advanced installation requires service network configuration and root password rotation")
            if deployment["auto_reconnect"] and not ins.current_password:raise InstallerError("Reconnect with automatic mode enabled before planning")
            for record in records:await asyncio.to_thread(_packages().require_signed,record)
            if any(r.manifest["component"] in ("tailscale","zerotier") and r.manifest["component"]!=deployment["vpn"] for r in records):raise InstallerError("Only the selected VPN may be installed in this profile")
        steps=[{"id":"identity","label":"Verify controller identity and preflight"},{"id":"hostname","label":"Set and verify hostname"}]
        if net:
            steps.extend([{"id":"network","label":"Stage service port and LAN bridge"},{"id":"network_confirm","label":"Reconnect and confirm network transaction"}])
        for record in records:
            item=record.as_dict();steps.append({"id":"package:"+item["id"],"label":"Install "+item["name"]+" "+item["version"]})
        if body.get("change_password"):steps.append({"id":"password","label":"Rotate root password and verify new login"})
        if deployment:
            from .deployment import steps as deployment_steps
            steps.extend(deployment_steps(deployment,records))
        steps.append({"id":"verify","label":"Final authenticated inventory and service verification"})
        warnings=["This is a factory-only privileged operation. Connect one device on an isolated bench, verify SSH fingerprint out-of-band, and label physical ports before proceeding.","Installation success applies only to selected steps. It does not certify hardware or authorize customer delivery."]
        if net:warnings.append("Network changes temporarily disconnect SSH. Configure the laptop's Ethernet interface in the service subnet and reconnect before the rollback timer expires.")
        if not records:warnings.append("No deployment packages selected: application and VPN installation are not performed.")
        if body.get("change_password"):warnings.append("Store the new root credential in your own password vault. It is not recorded in the installer.")
        plan={"serial":ser,"hostname":hostname,"identity":ident,"fingerprint":ins.fingerprint,"original_host":ins.host,"service_ip":str(ipaddress.ip_interface(body["service_cidr"]).ip) if net else ins.host,"network":net,"package_ids":body["package_ids"],"packages":[r.as_dict() for r in records],"change_password":body["change_password"],"steps":steps,"warnings":warnings,"identity_confirmation":ser,"configure_network":bool(net),"rollback_seconds":body["rollback_seconds"]}
        if deployment:
            plan["deployment"]=deployment
            required=set(deployment["required_components"])
            if deployment["vpn"]!="none":required.add(deployment["vpn"])
            missing=sorted(required-{r.manifest["component"] for r in records})
            blockers=["Missing signed package for "+c for c in missing]
            if "nexa_application" in required and not any(r.manifest["component"]=="nexa_application" and r.manifest["version"]==deployment["release"] for r in records):blockers.append("Target Nexa application version is not in the signed selection")
            if not any(r.manifest["services"] for r in records):blockers.append("Select an approved package declaring required services for startup verification")
            if deployment["mode"]=="online" and not net.get("bridge_ifaces"):blockers.append("Online deployment requires DHCP LAN bridge")
            central=self.store.settings().get("device_manager",{})
            for op,enabled in (("identity_registration",deployment["require_registration"]),("license",deployment["require_license"])):
                if enabled and (not central.get("enabled") or not all(k in central.get("endpoints",{}) for k in (op,op+"_status"))):blockers.append("Required Device Manager endpoint mapping missing: "+op)
            plan["preflight_blockers"]=blockers
            plan["warnings"].extend(blockers)
        pid=uid();expiry=min(ins.expiry,time.time()+PLAN_TTL);self.plans[pid]=Prepared(pid,ins,plan,expiry)
        self.store.audit(actor,"installer.plan",pid,ser)
        return {"plan_id":pid,"plan":plan,"expires_at":datetime.fromtimestamp(expiry,timezone.utc).isoformat()}
    async def start(self,actor,plan_id,identity_confirmation,confirm_factory,new_password):
        self.expiration();prepared=self.plans.get(plan_id)
        if not prepared or prepared.inspection.actor!=actor or prepared.inspection.used:raise InstallerError("Plan expired or already consumed")
        plan=prepared.plan;ins=prepared.inspection
        if plan.get("preflight_blockers"):raise InstallerError("Resolve mandatory installation prerequisites before starting: "+plan["preflight_blockers"][0])
        if not confirm_factory or identity_confirmation.strip()!=plan["identity_confirmation"]:raise InstallerError("Confirm factory-only operation and exact physical serial")
        if plan["change_password"]:
            if plan.get("deployment") and ins.current_password==new_password:raise InstallerError("New password must differ from the current password")
            if not new_password or len(new_password)<12 or len(new_password)>128 or any(c in new_password for c in ("\r","\n","\x00",":")):raise InstallerError("New password must be 12–128 characters without colon, newline or NUL")
        elif new_password:raise InstallerError("Password rotation was not enabled in the preview")
        self._conflicts(plan["serial"],ins.host,ins.fingerprint,plan["identity"],service_ip=plan["service_ip"])
        job={"id":uid(),"serial":plan["serial"],"hostname":plan["hostname"],"state":"pending","progress":0,"created_at":now(),"updated_at":now(),"created_by":actor,"identity":plan["identity"],"fingerprint":ins.fingerprint,"original_host":ins.host,"port":ins.port,"username":ins.username,"allow_non_private":ins.allow_non_private,"service_ip":plan["service_ip"],"inventory":safe_inventory(ins.inv),"plan":plan,"steps":[{**s,"status":"pending","detail":"","started_at":None,"finished_at":None} for s in plan["steps"]],"logs":[],"rollback_deadline":None,"controller_id":None,"error":None,"recovery_required":False}
        ins.used=True;self.plans.pop(plan_id,None)
        run=ActiveRun(job,ins,plan,new_password if plan["change_password"] else None,transport=ins.transport,current_password=ins.current_password)
        ins.current_password=None
        self.active[job["id"]]=run;self.save(job);self.store.audit(actor,"installer.started",job["id"],job["serial"])
        self.tasks[job["id"]]=asyncio.create_task(self.run_initial(run))
        return job
    def check_cancel(self,run):
        if run.cancel.is_set():raise InstallerError("Cancellation requested")
    async def verify(self,run,transport):
        inv=await asyncio.to_thread(_network().inventory,transport)
        if not same_identity(run.plan["identity"],identity(inv)):raise InstallerError("Controller identity changed; operation blocked")
        if getattr(transport,"fingerprint",run.inspection.fingerprint)!=run.inspection.fingerprint:raise InstallerError("SSH host key no longer matches")
        run.job["inventory"]=safe_inventory(inv);run.job["last_contact_at"]=now();self.save(run.job)
        return inv
    async def run_initial(self,run):
        j=run.job;t=run.transport
        try:
            j["state"]="running";self.save(j)
            self.step(j,"identity","running","Re-read controller inventory")
            inv=await self.verify(run,t);self.check_cancel(run)
            self.step(j,"identity","passed","Pinned SSH key and controller identity verified")
            if run.plan.get("deployment"):
                await self.rotate_password(run,t)
            self.step(j,"hostname","running")
            await asyncio.to_thread(_network().set_hostname,t,run.plan["hostname"])
            self.step(j,"hostname","passed","Hostname verified by target")
            self.check_cancel(run)
            if run.plan["configure_network"]:
                self.step(j,"network","running","Scheduling controller-side rollback before network changes")
                # Conservatively persist an uncertain physical mutation before invoking the remote change.
                j["recovery_required"]=True;self.save(j)
                # Network transaction is derived from the same inspected controller;
                # the network adapter performs its own configuration/identity rechecks.
                conservative_deadline=future(run.plan["rollback_seconds"])
                run.transaction=await asyncio.to_thread(_network().stage_network,t,run.plan["network"],confirmed=True)
                j["network_transaction"]={k:v for k,v in run.transaction.items() if k not in ("password","secret","token")}
                seconds=run.plan["rollback_seconds"]
                j["rollback_deadline"]=run.transaction.get("rollback_deadline") or conservative_deadline
                j["state"]="awaiting_network_confirmation";self.step(j,"network","awaiting_confirmation","Rollback armed and apply queued; not yet verified" if run.transaction.get("state")=="rollback_armed_apply_queued" else "SSH interrupted; network state unknown, rollback must be verified")
                self.step(j,"network_confirm","awaiting_confirmation","Reconnect laptop to service subnet and verify same controller before confirming")
                self.save(j);t.close();run.transport=None
                if run.plan.get("deployment",{}).get("auto_reconnect"):
                    self.confirming.add(j["id"])
                    try:
                        while time.time()<iso_epoch(j["rollback_deadline"])-12:
                            self.check_cancel(run)
                            candidate=None
                            try:
                                candidate=await self.connect(j["service_ip"],j["port"],j["username"],run.current_password,j["fingerprint"],False)
                                await self.verify(run,candidate)
                            except Exception:
                                if candidate:candidate.close()
                                await asyncio.sleep(3);continue
                            try:
                                self.check_cancel(run)
                                await self.commit_network(run,candidate)
                            except Exception:
                                candidate.close();raise
                            run.transport=candidate
                            await self.run_remaining(run,candidate)
                            return
                    finally:self.confirming.discard(j["id"])
                    self.log(j,"Automatic reconnect did not complete; rollback is still armed. Manual confirmation available until deadline.");self.save(j)
                self.tasks.pop(j["id"],None);return
            await self.run_remaining(run,t)
        except Exception as exc:
            self.finish_error(run,exc)
        finally:
            if j["state"]!="awaiting_network_confirmation":self.close_run(run)
    async def confirm_network(self,id,actor,password,confirm):
        if id in self.confirming:raise InstallerError("Network confirmation is already in progress")
        run=self.active.get(id);j=self.get(id)
        if not run or j["state"]!="awaiting_network_confirmation":raise InstallerError("No active network transaction awaiting confirmation")
        if j.get("created_by")!=actor:raise InstallerError("Only the installation operator can confirm")
        if not confirm:raise InstallerError("Explicit network confirmation is required")
        if not password:raise InstallerError("Re-enter the current root password to authenticate on the new service IP")
        if j.get("rollback_deadline") and time.time()>=iso_epoch(j["rollback_deadline"]):
            raise InstallerError("Rollback deadline passed. Do not confirm; reconcile the actual controller network.")
        self.confirming.add(id);t=None
        try:
            t=await self.connect(j["service_ip"],j["port"],j["username"],password,j["fingerprint"],False)
            await self.commit_network(run,t)
            j=run.job;run.transport=t;run.current_password=password;t=None
            self.tasks[id]=asyncio.create_task(self.continue_run(run,run.transport))
            return j
        finally:
            if t:
                try:t.close()
                except Exception:pass
            self.confirming.discard(id)
    async def commit_network(self,run,t):
        inv=await self.verify(run,t)
        confirmation=await asyncio.to_thread(_network().confirm_network,t,run.plan["network"],run.transaction)
        if confirmation.get("verified") is not True:raise InstallerError("Network transaction not independently verified")
        j=run.job;j["inventory"]=safe_inventory(inv);j["recovery_required"]=False;j["rollback_deadline"]=None
        j["network_evidence"]={k:confirmation[k] for k in ("state","verified","bridge_ipv4_lease_observed","bridge_default_route_observed") if k in confirmation}
        self.step(j,"network","passed","Staged profiles and interface configuration independently verified")
        self.step(j,"network_confirm","passed","Reconnected at new service IP, same key and identity; rollback cancelled")
        j["state"]="running";self.save(j)
    async def rotate_password(self,run,t):
        j=run.job
        self.step(j,"password","running","Rotate root credential and verify fresh login")
        if not run.new_password:raise InstallerError("New credential no longer available in memory")
        j["recovery_required"]=True;self.save(j)
        await asyncio.to_thread(_network().change_root_password,t,run.new_password)
        host=j["original_host"] if not any(s["id"]=="network_confirm" and s["status"]=="passed" for s in j["steps"]) else j["service_ip"]
        new=await self.connect(host,j["port"],j["username"],run.new_password,j["fingerprint"],False)
        try:await self.verify(run,new)
        finally:new.close()
        run.current_password=run.new_password;run.new_password=None;j["recovery_required"]=False
        self.step(j,"password","passed","Fresh pinned-key login with new password verified")
    async def continue_run(self,run,t):
        try:await self.run_remaining(run,t)
        except Exception as exc:self.finish_error(run,exc)
        finally:self.close_run(run)
    async def run_remaining(self,run,t):
        j=run.job
        target=await self.verify(run,t)
        os_release=target.get("os",{}) if isinstance(target.get("os"),dict) else {}
        target={**target,"architecture":target.get("architecture") or target.get("arch") or await asyncio.to_thread(t.run,"dpkg --print-architecture"),"os_id":target.get("os_id") or os_release.get("ID"),"os_version":target.get("os_version") or os_release.get("VERSION_ID"),"factory_authorized":True,"commissioned":False}
        profile=run.plan.get("deployment")
        if profile:
            from . import deployment as d
            self.step(j,"storage","running")
            detail=await asyncio.to_thread(d.verify_storage,t,profile["data_min_gib"])
            self.step(j,"storage","passed",detail)
            if profile["mode"]=="offline":self.step(j,"internet","skipped","Not applicable to offline installation")
            else:
                self.step(j,"internet","running","Connect the uplink cable if not already connected")
                deadline=time.monotonic()+90
                while True:
                    self.check_cancel(run)
                    try:detail=await asyncio.to_thread(d.verify_internet,t,run.plan["network"]);break
                    except Exception:
                        if time.monotonic()>=deadline:raise InstallerError("DHCP uplink or HTTPS connectivity not verified; connect router and resume")
                        await asyncio.sleep(4)
                self.step(j,"internet","passed",detail)
        for package_id in run.plan["package_ids"]:
            self.check_cancel(run);step_id="package:"+package_id;self.step(j,step_id,"running")
            rec=await asyncio.to_thread(self.package_catalog().load,package_id)
            if profile:await asyncio.to_thread(_packages().require_signed,rec)
            if profile and j.get("package_results",{}).get(package_id,{}).get("verified") and await asyncio.to_thread(_packages().already_installed,rec,t):
                self.step(j,step_id,"passed","Previously completed package independently reverified");continue
            def on_progress(phase,detail):
                self.step(j,step_id,"running",str(phase)+": "+str(detail)[:350])
            j["recovery_required"]=True;self.save(j)
            result=await asyncio.to_thread(_packages().install_package,rec,t,target,progress=on_progress,cancelled=run.cancel.is_set,operator_approved=True)
            j.setdefault("package_results",{})[package_id]=result
            # Staging is not installing. Only verified install result can pass.
            state=str(result.get("status",result.get("state",""))).lower()
            if state in ("installed","passed","verified","completed") and result.get("verified",True) is not False:
                j["recovery_required"]=False;self.step(j,step_id,"passed","Package installation and selected checks verified")
            else:
                if state in ("staged","blocked","cancelled") and not result.get("install_started"):j["recovery_required"]=False
                self.step(j,step_id,"blocked",str(result.get("detail") or result.get("message") or "Package staged or not independently installed"))
                raise InstallerError("A deployment package is not verified installed; complete the authorized procedure before retesting")
        self.check_cancel(run)
        if run.plan["change_password"] and not profile:
            self.step(j,"password","running","Rotate only after network and package stages")
            if not run.new_password:raise InstallerError("New credential no longer available in memory")
            # A command may succeed even if the connection drops. Set recovery gate first.
            j["recovery_required"]=True;self.save(j)
            await asyncio.to_thread(_network().change_root_password,t,run.new_password)
            new=await self.connect(j["service_ip"],j["port"],j["username"],run.new_password,j["fingerprint"],j["allow_non_private"] and not run.plan["configure_network"])
            try:await self.verify(run,new)
            finally:new.close()
            run.new_password=None;j["recovery_required"]=False
            self.step(j,"password","passed","Fresh pinned-key login with new password verified")
        if profile:
            records=[await asyncio.to_thread(self.package_catalog().load,p) for p in run.plan["package_ids"]]
            for step in j["steps"]:
                if step["id"].startswith("component:"):
                    c=step["id"].split(":",1)[1];self.step(j,step["id"],"running")
                    if not d.package_component_ok(c,profile,records,j.get("package_results",{})):
                        raise InstallerError("Required component lacks independently verified signed installation: "+c)
                    self.step(j,step["id"],"passed","Signed component and installed version verified")
            for k,required in (("identity_registration",profile["require_registration"]),("license",profile["require_license"])):
                if required:
                    self.step(j,k,"running")
                    detail=await d.central_check(self.store.settings().get("device_manager",{}),j,k)
                    self.step(j,k,"passed",detail)
                else:self.step(j,k,"skipped","Explicitly not selected in profile")
            self.step(j,"vpn","running")
            self.step(j,"vpn","passed",await asyncio.to_thread(d.verify_vpn,t,profile["vpn"]))
            self.step(j,"startup","running")
            self.step(j,"startup","passed",await asyncio.to_thread(d.verify_startup,t,records))
            if profile["reboot"]:
                self.step(j,"reboot","running")
                boot=await asyncio.to_thread(t.run,"cat /proc/sys/kernel/random/boot_id")
                if not run.current_password:raise InstallerError("Current credential needed for reboot verification")
                j["recovery_required"]=True;self.save(j)
                try:await asyncio.to_thread(t.run,"systemctl reboot",15)
                except Exception:pass
                t.close();run.transport=None
                end=time.monotonic()+180
                while time.monotonic()<end:
                    self.check_cancel(run);candidate=None
                    try:
                        candidate=await self.connect(j["service_ip"],j["port"],j["username"],run.current_password,j["fingerprint"],False)
                        await self.verify(run,candidate)
                        if await asyncio.to_thread(candidate.run,"cat /proc/sys/kernel/random/boot_id")==boot:raise InstallerError("Old boot still active")
                        await asyncio.to_thread(d.verify_startup,candidate,records)
                    except Exception:
                        if candidate:candidate.close()
                        await asyncio.sleep(5);continue
                    t=candidate;run.transport=t;j["verified_boot_id"]=await asyncio.to_thread(t.run,"cat /proc/sys/kernel/random/boot_id");break
                else:raise InstallerError("Restart and service recovery could not be verified")
                j["recovery_required"]=False;self.step(j,"reboot","passed","New boot identity and active/enabled services verified")
            else:self.step(j,"reboot","skipped","Not selected in profile")
        self.check_cancel(run);self.step(j,"verify","running")
        inv=await self.verify(run,t)
        if inv.get("hostname")!=run.plan["hostname"]:raise InstallerError("Final hostname verification failed")
        j["inventory"]=safe_inventory(inv);j["last_contact_at"]=now()
        if profile:
            selected=[r for r in records if r.manifest["component"]=="nexa_application"]
            if selected:
                if not all([await asyncio.to_thread(_packages().already_installed,r,t) for r in selected]):raise InstallerError("Nexa application version or required services no longer verified")
                j["inventory"]["application_version"]=profile["release"]
            await asyncio.to_thread(d.verify_vpn,t,profile["vpn"])
            await asyncio.to_thread(d.verify_storage,t,profile["data_min_gib"])
        self.step(j,"verify","passed","Final authenticated inventory collected")
        j["state"]="completed";j["finished_at"]=now();self.save(j)
        self.store.audit(j["created_by"],"installer.completed",j["id"],"Selected setup checks completed; no hardware QA approval")
    def finish_error(self,run,exc):
        j=run.job;detail=safe_message(exc)
        state="cancelled" if run.cancel.is_set() else "blocked" if isinstance(exc,InstallerError) else "failed"
        j["state"]=state;j["error"]=detail;j["finished_at"]=now()
        for s in j["steps"]:
            if s["status"] in ("pending","running","awaiting_confirmation"):
                self.step(j,s["id"],"cancelled" if state=="cancelled" else "blocked" if state=="blocked" else "failed" if s["status"]=="running" else "blocked",detail if s["status"]!="pending" else "Not executed")
        self.save(j);self.store.audit(j["created_by"],"installer."+state,j["id"],detail)
    def close_run(self,run):
        run.new_password=None;run.current_password=None;run.inspection.current_password=None
        if run.transport:
            try:run.transport.close()
            except Exception:pass
        self.active.pop(run.job["id"],None);self.tasks.pop(run.job["id"],None)
    async def tick(self):
        self.expiration()
        for run in list(self.active.values()):
            j=run.job
            if j["id"] not in self.confirming and j["state"]=="awaiting_network_confirmation" and j.get("rollback_deadline") and time.time()>=iso_epoch(j["rollback_deadline"]):
                # Do not falsely claim rollback happened; the target timer is responsible.
                self.finish_error(run,InstallerError("Network confirmation expired. Remote rollback should run; verify the original port/IP locally."))
                self.close_run(run)
    async def cancel(self,id,actor):
        run=self.active.get(id)
        if not run:raise InstallerError("Job is not active")
        run.cancel.set();self.store.audit(actor,"installer.cancel_requested",id,"Cancellation at safe stage boundary")
        if run.job["state"]=="awaiting_network_confirmation" and id not in self.confirming:
            self.finish_error(run,InstallerError("Network confirmation cancelled. Wait for device-side rollback and verify original connection."));self.close_run(run)
        return self.get(id)
    async def resume(self,id,actor,password,serial):
        j=self.get(id)
        if id in self.active or id in self.confirming:raise InstallerError("Job already active")
        if j["state"] not in TERMINAL-{"completed"} or j.get("recovery_required") or not j["plan"].get("deployment"):raise InstallerError("Resume requires an advanced failed job with resolved recovery")
        if serial!=j["serial"]:raise InstallerError("Confirm physical serial")
        passed={s["id"] for s in j["steps"] if s["status"]=="passed"}
        if not {"network_confirm","password","hostname"}.issubset(passed):raise InstallerError("Network, password and hostname must be verified before resuming; start a fresh inspected plan otherwise")
        self._conflicts(j["serial"],j["original_host"],j["fingerprint"],j["identity"],ignore=id,service_ip=j["service_ip"])
        self.confirming.add(id);t=None
        try:
            t=await self.connect(j["service_ip"],j["port"],j["username"],password,j["fingerprint"],False)
            inv=await asyncio.to_thread(_network().inventory,t)
            if not same_identity(j["identity"],identity(inv)) or inv.get("hostname")!=j["hostname"]:raise InstallerError("Resume identity or hostname mismatch")
            if inv.get("ssh_server_ip")!=j["service_ip"]:raise InstallerError("Service IP not verified")
            if (await asyncio.to_thread(t.run,"dpkg --audit")).strip():raise InstallerError("Package manager requires reconciliation")
            ins=Inspection(uid(),actor,j["service_ip"],j["port"],j["username"],j["fingerprint"],False,inv,t,time.time()+PLAN_TTL,used=True)
            j.setdefault("attempts",[]).append({"ended_at":j.get("finished_at"),"state":j["state"],"error":j.get("error"),"steps":json.loads(json.dumps(j["steps"]))})
            for step in j["steps"]:
                if step["id"] not in {"identity","hostname","password","network","network_confirm"}:step.update(status="pending",detail="",started_at=None,finished_at=None)
            j.update(state="running",finished_at=None,error=None)
            run=ActiveRun(j,ins,j["plan"],None,transport=t,current_password=password)
            self.active[id]=run;self.save(j);self.store.audit(actor,"installer.resumed",id,"Pinned identity and package audit verified; checkpoints rechecked")
            self.tasks[id]=asyncio.create_task(self.continue_run(run,t));return j
        except Exception:
            if t:t.close()
            raise
        finally:self.confirming.discard(id)
    async def refresh(self,id,actor,password,host=None):
        j=self.get(id)
        if j["state"] in ACTIVE:raise InstallerError("Wait for the active operation; use network confirmation if prompted")
        # Do not scan. Refresh one explicitly selected original/service endpoint.
        host=host or j["service_ip"]
        if host not in (j["original_host"],j["service_ip"]):raise InstallerError("Refresh target must be the job's original or service IP")
        t=await self.connect(host,j["port"],j["username"],password,j["fingerprint"],j["allow_non_private"] and host==j["original_host"])
        try:
            inv=await asyncio.to_thread(_network().inventory,t)
            if not same_identity(j["identity"],identity(inv)):raise InstallerError("Refresh identity mismatch")
            j["inventory"]=safe_inventory(inv);j["last_contact_at"]=now();self.log(j,"Read-only inventory refreshed; recovery status not automatically cleared");self.save(j)
        finally:t.close()
        self.store.audit(actor,"installer.refresh",id,"Read-only check")
        return j
    async def reconcile(self,id,actor,password,host,serial,remarks,confirm):
        j=self.get(id)
        if j["state"] not in TERMINAL or not j.get("recovery_required"):raise InstallerError("No quarantined completed or interrupted job to reconcile")
        if not confirm or serial.strip()!=j["serial"] or len(remarks.strip())<12:raise InstallerError("Reconciliation requires the serial, explicit manual recovery confirmation and meaningful remarks")
        if host not in (j["original_host"],j["service_ip"]):raise InstallerError("Select the original or service IP")
        if j.get("rollback_deadline") and time.time()<iso_epoch(j["rollback_deadline"]):raise InstallerError("Wait for the pending rollback window to expire")
        t=await self.connect(host,j["port"],j["username"],password,j["fingerprint"],False)
        try:
            inv=await asyncio.to_thread(_network().inventory,t)
            if not same_identity(j["identity"],identity(inv)):raise InstallerError("Reconciliation identity mismatch")
            audit=await asyncio.to_thread(t.run,"dpkg --audit")
            if str(audit).strip():raise InstallerError("Package manager still has an incomplete transaction")
            # If the network did not reach confirmed, require proof of original
            # network configuration; never silently clear a live rollback.
            net=j.get("plan",{}).get("network")
            nstep=next((s for s in j["steps"] if s["id"]=="network_confirm"),{})
            if net and nstep.get("status")!="passed":
                if host!=j["original_host"] or inv.get("config_digest")!=net.get("config_digest"):
                    raise InstallerError("Original network configuration is not verified; restore it before reconciliation")
            j["inventory"]=safe_inventory(inv);j["last_contact_at"]=now()
            j["recovery_required"]=False
            j.setdefault("recovery_history",[]).append({"at":now(),"engineer":actor,"remarks":remarks.strip()[:1000],"host":host,"identity_verified":True,"package_audit_clear":True,"manual_reconciliation":True})
            self.log(j,"Manual recovery acknowledged after authenticated identity and package audit. Original job result remains unchanged.")
            self.save(j);self.store.audit(actor,"installer.reconciled",id,"Manual recovery; not hardware approval")
        finally:t.close()
        return j
    def handoff(self,id,actor):
        j=self.get(id)
        if j["state"]!="completed" or j.get("recovery_required"):raise InstallerError("Complete setup and resolve any recovery first")
        if j.get("controller_id"):return {"controller_id":j["controller_id"],"job":j}
        existing=next((c for c in self.store.list("controllers") if c["serial"].casefold()==j["serial"].casefold()),None)
        if existing:
            if existing.get("commissioned",True):raise InstallerError("Existing serial belongs to commissioned controller")
            if existing.get("setup_identity")!=j["identity"]:raise InstallerError("Existing serial record lacks matching setup identity; reconcile manually")
            c={**existing,"name":j["hostname"],"ip":j["service_ip"],"setup_job_id":j["id"]}
            self.store.replace_controller(c)
        else:
            inv=j["inventory"];ident=j["identity"]
            c={"id":uid(),"serial":j["serial"],"name":j["hostname"],"model":"NX400","revision":"","firmware":str(inv.get("firmware") or ""),"version":str(inv.get("application_version") or ""),"device_number":j["plan"].get("deployment",{}).get("device_id",""),"ip":j["service_ip"],"mac":(ident["physical_macs"] or [""])[0],"imei":"","base_url":"","commissioned":False,"adapter_config":{},"created_at":now(),"setup_identity":ident,"setup_job_id":j["id"]}
            self.store.controller(c)
        j["controller_id"]=c["id"];self.save(j);self.store.audit(actor,"installer.qa_handoff",j["id"],c["id"])
        return {"controller_id":c["id"],"job":j}
    async def shutdown(self):
        for run in list(self.active.values()):
            run.cancel.set()
            if run.job["state"]=="awaiting_network_confirmation" and run.job["id"] not in self.confirming:
                self.finish_error(run,InstallerError("Workstation shutdown; controller rollback must be verified"));self.close_run(run)
        if self.tasks:await asyncio.gather(*list(self.tasks.values()),return_exceptions=True)
        for i in list(self.inspections.values()):
            if not i.used:
                try:i.transport.close()
                except Exception:pass
        self.inspections.clear();self.plans.clear()
