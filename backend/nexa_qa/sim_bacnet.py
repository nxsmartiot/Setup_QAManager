"""BACnet/IP lab devices and generic BMS profiles.

The optional BACpypes3 adapter exposes real BACnet objects when its dependency
is installed. This environment has not validated a BACnet exchange. Bind
each independent BACnet device to its own IP/UDP endpoint; multi-device
discovery on a single physical address/port requires a validated virtual
network/router configuration, which this adapter does not create.
"""
from __future__ import annotations
import asyncio
from copy import deepcopy
import math
import random
from .simulation import Simulator, GENERIC_PROFILES

# Point types follow BACnet object type names. BACnet engineering units are
# expressed as BACpypes3 enumerated names.
def p(name, object_type, unit="noUnits", initial=0, states=None):
    out = dict(name=name, type=object_type, unit=unit, initial=initial)
    if states: out["states"] = states
    return out

BMS_TEMPLATES = {
    "ahu": [
        p("supply_air_temp","analogInput","degreesCelsius",14),
        p("return_air_temp","analogInput","degreesCelsius",24),
        p("room_temp","analogInput","degreesCelsius",23),
        p("temp_setpoint","analogValue","degreesCelsius",23),
        p("fan_running","binaryInput",initial=1), p("fan_speed","analogOutput","percent",55),
        p("filter_dp","analogInput","pascals",110), p("cooling_valve","analogOutput","percent",45),
        p("damper","analogOutput","percent",30), p("fault","binaryInput"),
        p("alarm","binaryValue"),
    ],
    "fcu": [
        p("room_temp","analogInput","degreesCelsius",23), p("temp_setpoint","analogValue","degreesCelsius",23),
        p("fan_speed","multiStateValue",initial=2,states=["Low","Medium","High"]),
        p("mode","multiStateOutput",initial=1,states=["Cooling","Fan Only","Off"]),
        p("cooling_valve","analogOutput","percent",40), p("on","binaryInput",initial=1),
    ],
    "chiller": [
        p("entering_water_temp","analogInput","degreesCelsius",12),
        p("leaving_water_temp","analogInput","degreesCelsius",6),
        p("flow","analogInput","cubicMetersPerHour",20),p("energy","analogInput","kilowattHours",10000),
        p("electrical_power","analogInput","kilowatts",27),p("cooling_capacity","analogInput","kilowatts",140),
        p("compressor","binaryInput",initial=1),p("alarm","binaryInput"),
    ],
    "environment": [
        p("temperature","analogInput","degreesCelsius",23),p("humidity","analogInput","percentRelativeHumidity",50),
        p("moisture","analogInput","percent",30),p("co2","analogInput","partsPerMillion",650),
        p("air_quality","multiStateInput",initial=1,states=["Good","Moderate","Poor"]),
        p("occupancy","binaryInput",initial=1),p("differential_pressure","analogInput","pascals",10),
    ],
    "tank": [
        p("level","analogInput","percent",65),p("capacity","analogValue","cubicMeters",20),
        p("inflow","analogInput","cubicMetersPerHour",2),p("outflow","analogInput","cubicMetersPerHour",1.9),
        p("high_alarm","binaryInput"),p("low_alarm","binaryInput"),p("pump","binaryOutput",initial=0),
    ],
    "equipment": [
        p("on","binaryOutput",initial=1),p("speed","analogOutput","percent",60),
        p("runtime","analogInput","hours",100),p("fault","binaryInput"),
        p("energy","analogInput","kilowattHours",400),p("setpoint","analogValue","percent",60),
    ],
    "lighting": [
        p("on","binaryOutput",initial=1),p("brightness","analogOutput","percent",80),
        p("runtime","analogInput","hours",100),p("fault","binaryInput"),
        p("energy","analogInput","kilowattHours",400),
    ],
}

_UNITS = {"kWh":"kilowattHours","kvarh":"kilovoltAmpereHoursReactive","V":"volts","A":"amperes",
          "kW":"kilowatts","kvar":"kilovoltAmperesReactive","kVA":"kilovoltAmperes",
          "Hz":"hertz","%":"percent","m³":"cubicMeters","m³/h":"cubicMetersPerHour","°C":"degreesCelsius"}
for kind, profile in GENERIC_PROFILES.items():
    BMS_TEMPLATES[kind] = [p(r["name"],"analogInput",_UNITS.get(r["unit"],"noUnits"))
                           for r in profile["registers"] if r["name"] != "meter_serial"]


class BMSModel:
    def __init__(self,kind: str,seed:int=42):
        if kind not in BMS_TEMPLATES: raise ValueError("Unknown BMS template")
        self.kind=kind
        self.points=deepcopy(BMS_TEMPLATES[kind])
        ids={}
        for point in self.points:
            ids[point["type"]]=ids.get(point["type"],0)+1
            point["instance"]=ids[point["type"]]
        self.values={q["name"]:q["initial"] for q in self.points}
        self.rng=random.Random(seed); self.t=0
        self.meter=Simulator(1,seed,profiles=[GENERIC_PROFILES[kind]]) if kind in GENERIC_PROFILES else None

    def step(self, seconds:float=1.0):
        if not math.isfinite(seconds) or seconds<0: raise ValueError("Invalid simulated seconds")
        self.t+=seconds; dt=seconds/3600
        v=self.values; rng=self.rng
        load=0.5+0.35*math.sin(self.t/120)
        if self.meter:
            self.meter.advance(seconds)
            readings=next(iter(self.meter.snapshot().values()))
            self.values.update({k:readings[k] for k in v})
        elif self.kind in ("ahu","fcu"):
            room=v["temp_setpoint"]+0.75*math.sin(self.t/180)+rng.uniform(-0.15,0.15)
            v["room_temp"]=room; v["cooling_valve"]=max(0,min(100,50+15*(room-v["temp_setpoint"])))
            if self.kind=="ahu":
                v.update(supply_air_temp=13+0.4*math.sin(self.t/60),
                         return_air_temp=room+0.4,fan_speed=35+55*load,fan_running=1,
                         filter_dp=70+180*load**2,damper=15+40*load)
            else:
                v["fan_speed"]=min(3,max(1,round(1+2*load)))
        elif self.kind=="chiller":
            flow=10+20*load; leave=6+rng.uniform(-0.1,0.1); delta=4+2*load
            capacity=1.163*delta*flow
            v.update(flow=flow,leaving_water_temp=leave,entering_water_temp=leave+delta,
                     cooling_capacity=capacity,electrical_power=capacity/4.5)
            v["energy"]+=v["electrical_power"]*dt
        elif self.kind=="environment":
            v.update(temperature=23+math.sin(self.t/360),humidity=48+4*math.sin(self.t/240),
                     co2=480+550*load,differential_pressure=10+load*5)
            v["air_quality"]=1 if v["co2"]<800 else 2
        elif self.kind=="tank":
            v["pump"]=int(v["level"]<70)
            v["inflow"]=2.2 if v["pump"] else 0.0
            v["outflow"]=0.8+1.5*load
            v["level"]=max(0,min(100,v["level"]+(v["inflow"]-v["outflow"])*dt/v["capacity"]*100))
            v["high_alarm"]=int(v["level"]>=90); v["low_alarm"]=int(v["level"]<=15)
        else:
            v["runtime"]+=dt*int(v["on"]); v["energy"]+=(1 if self.kind=="lighting" else 3)*load*dt
            if self.kind=="equipment": v["speed"]=v["setpoint"]
        return deepcopy(self.values)

    def snapshot(self): return deepcopy(self.values)


class BACnetSimulator:
    """Optional one-device BACnet/IP endpoint, not a certification tool."""
    def __init__(self, kind:str, device_instance:int,seed:int=42):
        if not 0 <= device_instance <= 4194302:
            raise ValueError("Invalid BACnet device instance")
        self.instance=device_instance
        self.model=BMSModel(kind,seed)
        self.app=None; self.task=None; self.objects={}
        self.address=None

    async def start(self,address:str,interval:float=1.0):
        if self.app is not None: raise RuntimeError("BACnet endpoint already started")
        if not math.isfinite(interval) or interval<=0: raise ValueError("Invalid interval")
        try:
            from bacpypes3.app import Application
            from bacpypes3.argparse import SimpleArgumentParser
            from bacpypes3.local import analog, binary
            from bacpypes3.local import multistate
        except (ImportError,AttributeError) as exc:
            raise RuntimeError("BACnet unavailable: install and verify a compatible BACpypes3 build") from exc
        args=SimpleArgumentParser().parse_args(["--name",f"Nexa QA {self.model.kind} {self.instance}",
                                               "--instance",str(self.instance),"--address",address])
        self.app=Application.from_args(args)
        self.address=address
        module_map={"analog":analog,"binary":binary,"multiState":multistate}
        try:
            for q in self.model.points:
                prefix=next(x for x in module_map if q["type"].startswith(x))
                classname=q["type"][0].upper()+q["type"][1:]+"Object"
                cls=getattr(module_map[prefix],classname)
                kw=dict(objectIdentifier=(q["type"],q["instance"]),objectName=q["name"],
                        description=f"Generic simulated {self.model.kind} point: {q['name']}",
                        statusFlags=[0,0,0,0],outOfService=False,eventState="normal",
                        presentValue=self._pv(q,q["initial"]))
                if prefix=="analog":
                    kw.update(units=q["unit"])
                    if q["type"]=="analogValue":kw["covIncrement"]=0.1
                if prefix=="multiState":kw.update(numberOfStates=len(q["states"]),stateText=q["states"])
                obj=cls(**kw)
                self.app.add_object(obj)
                self.objects[q["name"]]=obj
            self.task=asyncio.create_task(self._update(interval))
        except Exception:
            await self.stop()
            raise

    @staticmethod
    def _pv(point,value):
        if point["type"].startswith("binary"):
            return "active" if value else "inactive"
        if point["type"].startswith("multiState"):
            return int(value)
        return float(value)

    async def _update(self,interval):
        while True:
            values=self.model.step(interval)
            for q in self.model.points:
                self.objects[q["name"]].presentValue=self._pv(q,values[q["name"]])
            await asyncio.sleep(interval)

    async def stop(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
            self.task=None
        if self.app:
            self.app.close()
            self.app=None
        self.objects.clear()
