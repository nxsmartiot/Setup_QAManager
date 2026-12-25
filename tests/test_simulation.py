import asyncio
import math
import struct
import unittest
from nexa_qa.simulation import (
    Simulator, crc16, encode_value, decode_value, probe_tcp, register_width,
    GENERIC_PROFILES, validate_profile,
)
from nexa_qa.sim_bacnet import BMSModel


class SimulatorTests(unittest.IsolatedAsyncioTestCase):
    def test_all_datatypes_and_orders(self):
        values={"Int16":-321,"UInt16":65000,"Int32":-2_000_000,"UInt32":4_000_000_000,
                "Int64":-9_000_000_000,"UInt64":2**63+1,"Float32":1234.875,"Float64":1.5e100}
        for dtype,value in values.items():
            for byte in ("big","little"):
                for word in ("big","little"):
                    reg=dict(data_type=dtype,scale=1,word_order=word,byte_order=byte)
                    words=encode_value(value,reg)
                    self.assertEqual(len(words),register_width(reg))
                    self.assertEqual(decode_value(words,reg),value)

    def test_scaled_int_and_crc(self):
        reg=dict(data_type="Int16",scale=0.1,word_order="big",byte_order="little")
        self.assertAlmostEqual(decode_value(encode_value(-23.4,reg),reg),-23.4)
        self.assertEqual(crc16(bytes.fromhex("01030000000a")),0xcdc5)
    
    def test_deterministic_data_and_dimensions(self):
        a,b=Simulator(4,seed=7),Simulator(4,seed=7)
        first=a.snapshot();a.advance(30);b.advance(30)
        self.assertEqual(a.snapshot(),b.snapshot())
        byserial=a.snapshot()
        self.assertGreater(byserial["VIRTUAL-0001"]["energy_kwh"],first["VIRTUAL-0001"]["energy_kwh"])
        btu=byserial["VIRTUAL-0002"]
        self.assertAlmostEqual(btu["power_kw"],1.163*btu["flow_m3h"]*btu["delta_t_c"],places=4)
        self.assertAlmostEqual(btu["return_temp_c"]-btu["supply_temp_c"],btu["delta_t_c"],places=4)
        self.assertGreater(byserial["VIRTUAL-0003"]["volume_m3"],first["VIRTUAL-0003"]["volume_m3"])
        self.assertGreater(byserial["VIRTUAL-0004"]["volume_m3"],first["VIRTUAL-0004"]["volume_m3"])

    async def test_tcp_real_wire_for_multiple_units(self):
        sim=Simulator(12,seed=19,update_interval=1000)
        port=await sim.start_tcp()
        try:
            expected=sim.snapshot()
            for device in sim.devices:
                rd=device["registers"][0]
                val=await probe_tcp("127.0.0.1",port,device["unit_id"],rd)
                self.assertEqual(val,expected[device["serial"]][rd["name"]])
            self.assertEqual(sim.requests,12)
            self.assertEqual(sim.errors,0)
            self.assertEqual(len(sim.request_log),12)
        finally:
            await sim.stop()

    async def test_rtu_frame_and_crc_rejection(self):
        sim=Simulator(1,update_interval=100)
        reg=sim.devices[0]["registers"][0]
        width=register_width(reg)
        request=struct.pack(">BBHH",1,3,reg["address"],width)
        packet=request+crc16(request).to_bytes(2,"little")
        response=await sim.serve_rtu_frame(packet)
        self.assertEqual(response[:3],bytes([1,3,width*2]))
        self.assertEqual(crc16(response[:-2]),int.from_bytes(response[-2:],"little"))
        words=list(struct.unpack(">"+"H"*width,response[3:-2]))
        self.assertEqual(decode_value(words,reg),sim.snapshot()["VIRTUAL-0001"][reg["name"]])
        self.assertIsNone(await sim.serve_rtu_frame(packet[:-1]+bytes([packet[-1]^1])))
        self.assertGreater(sim.errors,0)

    async def test_timeout_and_reconnection(self):
        sim=Simulator(1,update_interval=10)
        port=await sim.start_tcp()
        rd=sim.devices[0]["registers"][0]
        try:
            sim.schedule("offline",duration=10)
            with self.assertRaises(TimeoutError):
                await probe_tcp("127.0.0.1",port,1,rd,timeout=0.1)
            sim.schedule("reconnect",duration=10)
            self.assertEqual(await probe_tcp("127.0.0.1",port,1,rd),
                             sim.snapshot()[sim.devices[0]["serial"]][rd["name"]])
        finally: await sim.stop()

    async def test_read_exceptions(self):
        sim=Simulator(1,update_interval=100)
        port=await sim.start_tcp()
        try:
            r,w=await asyncio.open_connection("127.0.0.1",port)
            try:
                pdu=struct.pack(">BHH",3,999,2)
                w.write(struct.pack(">HHHB",99,0,len(pdu)+1,1)+pdu);await w.drain()
                header=await r.readexactly(7); self.assertEqual(header[5],3)
                self.assertEqual(await r.readexactly(2),b"\x83\x02")
            finally:
                w.close();await w.wait_closed()
        finally:await sim.stop()

    async def test_custom_input_register_and_writable_map(self):
        profile=dict(name="Generic lab test",kind="water",registers=[
            dict(name="volume_m3",address=5,data_type="Float64",function=4),
            dict(name="setpoint",address=20,data_type="UInt16",scale=0.5,initial=20,writable=True),
        ])
        sim=Simulator(1,profiles=[profile],update_interval=100)
        port=await sim.start_tcp()
        try:
            self.assertEqual(await probe_tcp("127.0.0.1",port,1,sim.devices[0]["registers"][0]),200)
            r,w=await asyncio.open_connection("127.0.0.1",port)
            try:
                pdu=struct.pack(">BHH",6,20,54)
                w.write(struct.pack(">HHHB",3,0,6,1)+pdu);await w.drain()
                h=await r.readexactly(7)
                self.assertEqual(await r.readexactly(h[5]-1),pdu)
            finally:w.close();await w.wait_closed()
            self.assertEqual(await probe_tcp("127.0.0.1",port,1,sim.devices[0]["registers"][1]),27)
        finally:await sim.stop()
    
    async def test_scale_out_and_independent_resources(self):
        sims=[Simulator(200,seed=i,serial_prefix=f"BUS{i}",update_interval=100) for i in range(3)]
        ports=[]
        try:
            for sim in sims:ports.append(await sim.start_tcp())
            self.assertEqual(len(set(ports)),3)
            self.assertEqual(sum(len(sim.devices) for sim in sims),600)
            async def read_all(sim,port):
                expected=sim.snapshot()
                for d in sim.devices:
                    reg=d["registers"][0]
                    value=await probe_tcp("127.0.0.1",port,d["unit_id"],reg)
                    self.assertTrue(math.isfinite(value))
                    self.assertEqual(value,expected[d["serial"]][reg["name"]])
            await asyncio.gather(*(read_all(sim,port) for port,sim in zip(ports,sims)))
            self.assertEqual(sum(s.requests for s in sims),600)
            self.assertEqual(sum(s.errors for s in sims),0)
        finally:await asyncio.gather(*(s.stop() for s in sims))

    def test_scenario_meter_physics_and_reset(self):
        normal=Simulator(4,seed=17)
        peak=Simulator(4,seed=17)
        peak.schedule("peak")
        peak.schedule("low_delta_t")
        peak.schedule("leakage")
        normal.advance(60);peak.advance(60)
        a,b=normal.snapshot(),peak.snapshot()
        self.assertGreater(b["VIRTUAL-0001"]["power_kw"],a["VIRTUAL-0001"]["power_kw"])
        self.assertAlmostEqual(b["VIRTUAL-0002"]["delta_t_c"],0.8,places=5)
        self.assertGreater(b["VIRTUAL-0003"]["flow_m3h"],a["VIRTUAL-0003"]["flow_m3h"])
        meter=Simulator(1)
        before=meter.snapshot()["VIRTUAL-0001"]["energy_kwh"]
        meter.schedule("constant");meter.advance(10)
        self.assertEqual(meter.snapshot()["VIRTUAL-0001"]["energy_kwh"],before)
        reset=Simulator(1);reset.schedule("reset");reset.advance(1)
        self.assertLess(reset.snapshot()["VIRTUAL-0001"]["energy_kwh"],1)
        rollover=Simulator(1);rollover.schedule("rollover",counter_limit=10_000);rollover.advance(1)
        self.assertLess(rollover.snapshot()["VIRTUAL-0001"]["energy_kwh"],1)

    async def test_fault_scenarios_on_wire(self):
        sim=Simulator(1,update_interval=1000)
        reg=sim.devices[0]["registers"][0]
        port=await sim.start_tcp()
        try:
            sim.schedule("malformed")
            with self.assertRaises(ValueError):await probe_tcp("127.0.0.1",port,1,reg)
            self.assertFalse(sim.request_log[-1]["response_valid"])
        finally:await sim.stop()
        sim=Simulator(1,update_interval=1000)
        port=await sim.start_tcp()
        try:
            sim.schedule("incorrect_mapping")
            result=await probe_tcp("127.0.0.1",port,1,reg)
            self.assertNotEqual(result,sim.snapshot()["VIRTUAL-0001"][reg["name"]])
            self.assertFalse(sim.request_log[-1]["response_valid"])
        finally:await sim.stop()

    def test_bms_models(self):
        ch=BMSModel("chiller"); a=ch.step(60)
        self.assertAlmostEqual(a["cooling_capacity"],1.163*a["flow"]*(a["entering_water_temp"]-a["leaving_water_temp"]))
        self.assertGreater(a["energy"],10000)
        tank=BMSModel("tank"); a=tank.step(600)
        self.assertGreater(a["level"],65)
        for kind in ("ahu","fcu","environment","equipment","lighting","electricity","btu","water","gas"):
            d=BMSModel(kind); self.assertEqual(len(d.values),len(d.points)); d.step(1)

    def test_reject_invalid_profile_and_unit_count(self):
        with self.assertRaises(ValueError): Simulator(248)
        p=dict(name="bad",kind="water",registers=[
            dict(name="a",address=0,data_type="UInt32"),dict(name="b",address=1,data_type="UInt16")])
        with self.assertRaises(ValueError):validate_profile(p)
