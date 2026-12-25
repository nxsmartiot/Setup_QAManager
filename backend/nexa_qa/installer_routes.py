"""Admin-only local commissioning API. Credential inputs are never echoed."""
from __future__ import annotations
import asyncio
from typing import Callable
from fastapi import APIRouter, Depends, HTTPException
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
class Plan(Body):
    inspection_id:str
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
    source_dir:str="."
class Fetch(Body):
    manifest:dict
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

def build_router(get_manager:Callable,admin):
    r=APIRouter(prefix="/api/installer",tags=["Factory setup"])
    def error(exc):
        status=409 if isinstance(exc,InstallerError) else 422 if isinstance(exc,ValueError) else 502
        raise HTTPException(status_code=status,detail=safe_message(exc)) from None
    @r.post("/host-key")
    async def host_key(body:Target,u=Depends(admin)):
        try:return await get_manager().host_key(body.host,body.port,body.allow_non_private)
        except Exception as e:error(e)
    @r.post("/inspect")
    async def inspect(body:Inspect,u=Depends(admin)):
        try:return await get_manager().inspect(u["username"],body.host,body.port,body.username,body.password.get_secret_value(),body.fingerprint,body.allow_non_private)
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
            rec=await asyncio.to_thread(get_manager().package_catalog().import_manifest,body.manifest,body.source_dir)
            get_manager().store.audit(u["username"],"installer.package_import",rec.id)
            return rec.as_dict()
        except Exception as e:error(e)
    @r.post("/packages/fetch")
    async def fetch_package(body:Fetch,u=Depends(admin)):
        try:
            rec=await asyncio.to_thread(get_manager().package_catalog().fetch_manifest,body.manifest)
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
