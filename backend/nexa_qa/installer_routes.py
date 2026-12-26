"""Admin-only local commissioning API. Credential inputs are never echoed."""
from __future__ import annotations
import asyncio
from typing import Callable
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from .deployment import DeploymentProfile,report_data,report_pdf
from .store import uid,now
from . import workstation_network
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from .installer import InstallerError,safe_message

class Body(BaseModel):
    model_config=ConfigDict(extra="forbid")
class Target(Body):
    host:str=Field(default="192.168.1.1",max_length=45)
    port:int=Field(default=22,ge=1,le=65535)
    allow_non_private:bool=False
class Inspect(Target):
    username:str=Field(default="root",min_length=1,max_length=64)
    password:SecretStr
    fingerprint:str=Field(min_length=25,max_length=100)
    automatic:bool=False
class Plan(Body):
    inspection_id:str
    deployment:DeploymentProfile|None=None
    serial:str=Field(min_length=1,max_length=100)
    hostname:str=Field(default="nexa-400",max_length=63)
    service_iface:str=Field(default="",max_length=15)
    service_cidr:str=Field(default="10.250.250.1/24",max_length=40)
    bridge_ifaces:list[str]=Field(default_factory=list,max_length=3)
    configure_network:bool=True
    package_ids:list[str]=Field(default_factory=list,max_length=25)
    change_password:bool=False
    precommissioned:bool=False
    rollback_seconds:int=Field(default=180,ge=90,le=600)
class Start(Body):
    plan_id:str
    identity_confirmation:str=Field(max_length=100)
    confirm_factory:bool
    new_password:SecretStr|None=None
class Manifest(Body):
    manifest:dict
    signature:dict|None=None
    source_dir:str="."
class Fetch(Body):
    manifest:dict
    signature:dict|None=None
class Confirm(Body):
    password:SecretStr|None=None
    confirm:bool=False
class Reconcile(Body):
    password:SecretStr
    host:str
    serial:str
    remarks:str=Field(min_length=12,max_length=1000)
    confirm:bool=False
class Refresh(Body):
    password:SecretStr
    host:str|None=None

class NamedProfile(Body):
    deployment:DeploymentProfile
    hostname:str=Field(default="nexa-400",max_length=63)
    service_cidr:str=Field(default="10.250.250.1/24",max_length=40)
    package_ids:list[str]=Field(default_factory=list,max_length=25)
class Workstation(Body):
    interface_index:int=Field(ge=1)
    mac:str=Field(min_length=12,max_length=30)
    factory_ip:str="192.168.1.1"
    service_cidr:str="10.250.250.1/24"
    confirmed:bool=False
class Resume(Body):
    password:SecretStr
    serial:str=Field(min_length=1,max_length=100)

def build_router(get_manager:Callable,admin):
    r=APIRouter(prefix="/api/installer",tags=["Factory setup"])
    def error(exc):
        status=409 if isinstance(exc,InstallerError) else 422 if isinstance(exc,ValueError) else 502
        raise HTTPException(status_code=status,detail=safe_message(exc)) from None
    @r.get("/profiles")
    def profiles(u=Depends(admin)):
        return {"profiles":get_manager().store.list("installer_profiles")}
    @r.post("/profiles")
    def save_profile(body:NamedProfile,u=Depends(admin)):
        profile=body.model_dump()
        # Per-device identity is deliberately never reused.
        profile["deployment"]["device_id"]=""
        profile.update(id=uid(),created_at=now())
        manager=get_manager();manager.store.save_install_profile(profile)
        manager.store.audit(u["username"],"installer.profile_saved",profile["id"])
        return profile
    @r.get("/workstation/adapters")
    async def adapters(u=Depends(admin)):
        try:return {"adapters":await asyncio.to_thread(workstation_network.adapters)}
        except Exception as e:error(e)
    @r.post("/workstation/prepare")
    async def prepare(body:Workstation,u=Depends(admin)):
        try:
            manager=get_manager()
            if manager.active or manager.inspections:raise InstallerError("Finish active setup or inspection before modifying workstation networking")
            result=await asyncio.to_thread(workstation_network.prepare,body.interface_index,body.mac,body.factory_ip,body.service_cidr,body.confirmed)
            manager.store.audit(u["username"],"installer.workstation_prepare",str(body.interface_index))
            return result
        except Exception as e:error(e)
    @r.post("/host-key")
    async def host_key(body:Target,u=Depends(admin)):
        try:return await get_manager().host_key(body.host,body.port,body.allow_non_private)
        except Exception as e:error(e)
    @r.post("/inspect")
    async def inspect(body:Inspect,u=Depends(admin)):
        try:return await get_manager().inspect(u["username"],body.host,body.port,body.username,body.password.get_secret_value(),body.fingerprint,body.allow_non_private,body.automatic)
        except Exception as e:error(e)
    @r.get("/packages")
    async def packages(u=Depends(admin)):
        try:
            cat=get_manager().package_catalog()
            return {"packages":await asyncio.to_thread(cat.list),"import_root":str(cat.inbox),"approved_download_hosts":sorted(cat.approved_download_hosts)}
        except Exception as e:error(e)
    @r.post("/packages/import")
    async def import_package(body:Manifest,u=Depends(admin)):
        try:
            rec=await asyncio.to_thread(get_manager().package_catalog().import_manifest,body.manifest,body.source_dir,body.signature)
            get_manager().store.audit(u["username"],"installer.package_import",rec.id)
            return rec.as_dict()
        except Exception as e:error(e)
    @r.post("/packages/fetch")
    async def fetch_package(body:Fetch,u=Depends(admin)):
        try:
            rec=await asyncio.to_thread(get_manager().package_catalog().fetch_manifest,body.manifest,body.signature)
            get_manager().store.audit(u["username"],"installer.package_fetch",rec.id)
            return rec.as_dict()
        except Exception as e:error(e)
    @r.post("/plan")
    async def plan(body:Plan,u=Depends(admin)):
        try:return await get_manager().plan(u["username"],body.model_dump())
        except Exception as e:error(e)
    @r.post("/jobs")
    async def start(body:Start,u=Depends(admin)):
        try:return await get_manager().start(u["username"],body.plan_id,body.identity_confirmation,body.confirm_factory,body.new_password.get_secret_value() if body.new_password else None)
        except Exception as e:error(e)
    @r.get("/jobs")
    def jobs(u=Depends(admin)):
        return {"jobs":get_manager().list()}
    @r.get("/jobs/{id}")
    def job(id:str,u=Depends(admin)):
        try:return get_manager().get(id)
        except Exception as e:error(e)
    @r.get("/jobs/{id}/report/{kind}")
    def report(id:str,kind:str,u=Depends(admin)):
        try:
            job=get_manager().get(id)
            if kind=="json":return report_data(job)
            if kind=="pdf":return Response(report_pdf(job),media_type="application/pdf",headers={"Content-Disposition":f'attachment; filename="Nexa-Installation-{job["id"]}.pdf"'})
            raise ValueError("Choose PDF or JSON")
        except Exception as e:error(e)
    @r.post("/jobs/{id}/resume")
    async def resume(id:str,body:Resume,u=Depends(admin)):
        try:return await get_manager().resume(id,u["username"],body.password.get_secret_value(),body.serial)
        except Exception as e:error(e)
    @r.post("/jobs/{id}/confirm-network")
    async def confirm(id:str,body:Confirm,u=Depends(admin)):
        try:return await get_manager().confirm_network(id,u["username"],body.password.get_secret_value() if body.password else None,body.confirm)
        except Exception as e:error(e)
    @r.post("/jobs/{id}/cancel")
    async def cancel(id:str,u=Depends(admin)):
        try:return await get_manager().cancel(id,u["username"])
        except Exception as e:error(e)
    @r.post("/jobs/{id}/refresh")
    async def refresh(id:str,body:Refresh,u=Depends(admin)):
        try:return await get_manager().refresh(id,u["username"],body.password.get_secret_value(),body.host)
        except Exception as e:error(e)
    @r.post("/jobs/{id}/reconcile")
    async def reconcile(id:str,body:Reconcile,u=Depends(admin)):
        try:return await get_manager().reconcile(id,u["username"],body.password.get_secret_value(),body.host,body.serial,body.remarks,body.confirm)
        except Exception as e:error(e)
    @r.post("/jobs/{id}/handoff")
    def handoff(id:str,u=Depends(admin)):
        try:return get_manager().handoff(id,u["username"])
        except Exception as e:error(e)
    return r
