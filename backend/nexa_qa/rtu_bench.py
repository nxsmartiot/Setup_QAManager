"""Manual serial responder only. Never mutates an NX400 or generates QA approval."""
from __future__ import annotations
import asyncio, copy, re, time
from dataclasses import dataclass
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
from .simulation import Simulator, GENERIC_PROFILES, register_width
from .store import uid, now

class BenchConfig(BaseModel):
    model_config=ConfigDict(extra="forbid")
    port:str=Field(min_length=1,max_length=64)
    meter_count:int=Field(default=100,ge=1,le=247)
    baudrate:Literal[1200,2400,4800,9600,19200,38400,57600,115200]=9600
    parity:Literal["N","E","O"]="N"
    stopbits:Literal[1,2]=1
    profile:Literal["electricity","btu","water","gas"]="electricity"
    voltage_ll:float=Field(default=400,ge=100,le=1000,allow_inf_nan=False)
    frequency:Literal[50,60]=50
    minutes:int=Field(default=30,ge=1,le=1440)
    isolated:bool=False

def bench_sim(config):
    profile=copy.deepcopy(GENERIC_PROFILES[config.profile])
    if config.profile=="electricity":
        profile["name"]="Generic electricity — bench voltage"
        profile["registers"].append({"name":"voltage_line_line_v","address":120,"unit":"V","data_type":"Float32","function":3,"scale":1,"byte_order":"big","word_order":"big","writable":False})
    sim=Simulator(config.meter_count,profiles=[profile])
    if config.profile=="electricity":
        for unit in range(1,config.meter_count+1):
            for phase in (1,2,3):
                sim.set_simulated_value(unit,f"voltage_l{phase}_v",config.voltage_ll/(3**0.5))
            sim.set_simulated_value(unit,"voltage_line_line_v",config.voltage_ll)
            sim.set_simulated_value(unit,"frequency_hz",config.frequency)
    return sim

@dataclass
class Bus:
    id:str
    actor:str
    config:BenchConfig
    sim:Simulator
    created_at:str
    deadline:float
    state:str="Starting"
    reason:str=""
    monitor:asyncio.Task|None=None

    def view(self):
        sim=self.sim
        # Show current values for the first unit; they are simulated values,
        # not evidence of a controller read.
        if self.state=="Listening":
            sim._advance()
        values=sim._words(1)[1]
        return {"id":self.id,"state":self.state,"reason":self.reason,"created_at":self.created_at,
                "config":self.config.model_dump(exclude={"isolated"}),"seconds_remaining":max(0,int(self.deadline-time.monotonic())),
                "rx_frames":sim.rtu_rx_frames,"tx_frames":sim.rtu_tx_frames,"crc_errors":sim.rtu_crc_errors,
                "units_replied":sorted(sim.rtu_units_replied),"protocol_errors":sim.errors,
                "events":list(sim.rtu_wire_log)[-30:],
                "registers":[{**r,"width":register_width(r),"example":values[r["name"]]} for r in sim.devices[0]["registers"]],
                "scope":"Manual bench diagnostic — not a QA result or certificate"}

class RTUBench:
    def __init__(self,engine,store):
        self.engine=engine;self.store=store;self.buses={};self.guard=asyncio.Lock()
    @staticmethod
    def key(port):
        if not re.fullmatch(r"COM[1-9][0-9]{0,3}|/dev/tty[A-Za-z0-9_-]+",port,re.IGNORECASE):
            raise ValueError("Select a valid COM/tty port")
        return "serial:"+port.upper()
    async def start(self,config,actor):
        if not config.isolated:raise ValueError("Confirm isolated uncommissioned bench and matching serial wiring")
        key=self.key(config.port)
        async with self.guard:
            if key in self.engine.locks:raise ValueError("COM port already reserved by another run")
            # Remove old stopped records first; keep bounded diagnostic history in memory.
            for bid in list(self.buses):
                if len(self.buses)<64:break
                if self.buses[bid].state not in ("Starting","Listening","Stopping"):self.buses.pop(bid)
            if len(self.buses)>=64:raise ValueError("Bench capacity reached; stop an existing channel")
            b=Bus(uid(),actor,config,bench_sim(config),now(),time.monotonic()+config.minutes*60)
            self.engine.locks[key]="rtu-bench:"+b.id
            self.buses[b.id]=b
            try:
                await b.sim.start_rtu(config.port,config.baudrate,parity=config.parity,stopbits=config.stopbits)
                b.state="Listening"
                self.store.audit(actor,"rtu_bench.start",b.id,config.port)
                b.monitor=asyncio.create_task(self._watch(b))
                return b.view()
            except (Exception,asyncio.CancelledError):
                await b.sim.stop()
                self.engine.locks.pop(key,None)
                self.buses.pop(b.id,None)
                raise
    async def _watch(self,b):
        try:
            while b.state=="Listening":
                if b.sim._rtu_task is None or b.sim._rtu_task.done():
                    await self.stop(b.id,"system","Serial transport stopped or failed",failed=True);return
                if time.monotonic()>=b.deadline:
                    await self.stop(b.id,"system","Configured duration reached");return
                await asyncio.sleep(.5)
        except asyncio.CancelledError:
            raise
    async def stop(self,id,actor,reason="Operator stopped",failed=False):
        async with self.guard:
            b=self.buses.get(id)
            if not b:raise KeyError(id)
            if b.state not in ("Starting","Listening"):return b.view()
            b.state="Stopping"
            if b.monitor and b.monitor is not asyncio.current_task():b.monitor.cancel()
            try:await b.sim.stop()
            except Exception:
                failed=True;reason="Serial cleanup failed; verify adapter before reusing"
            finally:
                key=self.key(b.config.port)
                # Do not free a lock that was somehow transferred to another run.
                if not failed or b.sim._serial is None:
                    if self.engine.locks.get(key)=="rtu-bench:"+b.id:self.engine.locks.pop(key,None)
                b.state="Failed" if failed else "Stopped";b.reason=reason
                self.store.audit(actor,"rtu_bench.stop",b.id,b.state)
            return b.view()
    async def shutdown(self):
        for b in list(self.buses.values()):
            if b.state in ("Starting","Listening"):
                await self.stop(b.id,"system","Application shutdown")
    def list(self):
        return [b.view() for b in reversed(list(self.buses.values()))]

def bench_router(get_manager,user,writer):
    router=APIRouter(prefix="/api/rtu-bench",tags=["RTU bench"])
    @router.get("")
    async def status(u=Depends(user)):
        return {"buses":get_manager().list()}
    @router.post("")
    async def start(config:BenchConfig,u=Depends(writer)):
        try:return await get_manager().start(config,u["username"])
        except ValueError as exc:raise HTTPException(409,str(exc)) from None
        except Exception:raise HTTPException(502,"Unable to open the serial channel. Check its driver, COM port and other applications.") from None
    @router.post("/{id}/stop")
    async def stop(id:str,u=Depends(writer)):
        try:return await get_manager().stop(id,u["username"])
        except KeyError:raise HTTPException(404,"Bench channel not found") from None
    return router
