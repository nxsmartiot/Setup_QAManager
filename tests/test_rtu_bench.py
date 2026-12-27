import asyncio
import struct
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from nexa_qa.rtu_bench import BenchConfig, RTUBench, bench_sim
from nexa_qa.simulation import crc16

def request(unit=1,address=120,count=2):
    p=struct.pack(">BBHH",unit,3,address,count)
    return p+crc16(p).to_bytes(2,"little")

class FakePort:
    """Test serial transport only: feed actual request bytes, collect actual writes."""
    def __init__(self,*args,**kwargs):
        self.is_open=True
        self.buffer=bytearray()
        self.writes=[]
        self.lock=threading.Lock()
        self.config=kwargs
    @property
    def in_waiting(self):
        with self.lock:return len(self.buffer)
    def read(self,count):
        with self.lock:
            data=bytes(self.buffer[:count]);del self.buffer[:count]
        if not data:
            import time
            time.sleep(.005)
        return data
    def feed(self,data):
        with self.lock:self.buffer.extend(data)
    def write(self,data):
        self.writes.append(bytes(data))
        return len(data)
    def flush(self):pass
    def close(self):self.is_open=False

class FakeStore:
    def audit(self,*args):pass

async def wait_for(predicate):
    for _ in range(200):
        if predicate():return
        await asyncio.sleep(.01)
    raise AssertionError("Timed out waiting for serial fixture")

class BenchTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_unsolicited_data_and_real_reply_for_100th_unit(self):
        cfg=BenchConfig(port="COM5",meter_count=120,voltage_ll=400,parity="E",isolated=True)
        sim=bench_sim(cfg)
        with patch("serial.Serial",FakePort):
            await sim.start_rtu(cfg.port,cfg.baudrate,parity=cfg.parity)
            port=sim._serial
            try:
                await asyncio.sleep(.03)
                self.assertEqual(port.writes,[])
                self.assertEqual(sim.rtu_rx_frames,0)
                # Fragment a valid NX400 FC3 query into multiple USB reads.
                packet=request(100)
                port.feed(packet[:3]);await asyncio.sleep(.015);port.feed(packet[3:])
                await wait_for(lambda:sim.rtu_tx_frames==1 and len(sim.rtu_wire_log)==1)
                wire=port.writes[0]
                self.assertEqual(wire[:3],bytes([100,3,4]))
                self.assertAlmostEqual(struct.unpack(">f",wire[3:7])[0],400.0)
                self.assertEqual(int.from_bytes(wire[-2:],"little"),crc16(wire[:-2]))
                self.assertEqual(sim.rtu_rx_frames,1)
                self.assertEqual(sim.rtu_units_replied,{100})
                self.assertEqual(sim.rtu_wire_log[-1]["response_hex"],wire.hex(" "))
                # A nonexistent unit receives no response.
                port.feed(request(121));await wait_for(lambda:len(sim.rtu_wire_log)==2)
                self.assertEqual(len(port.writes),1)
                self.assertEqual(sim.rtu_wire_log[-1]["status"],"No reply")
                # An unmapped register yields a protocol exception, not fake data.
                port.feed(request(100,4000));await wait_for(lambda:sim.rtu_tx_frames==2)
                self.assertEqual(port.writes[-1][1:3],b"\x83\x02")
            finally:await sim.stop()
            self.assertFalse(port.is_open)
    async def test_independent_ports_and_resource_reservation(self):
        manager=RTUBench(SimpleNamespace(locks={}),FakeStore())
        with patch("serial.Serial",FakePort):
            a=await manager.start(BenchConfig(port="COM5",meter_count=100,isolated=True),"engineer")
            b=await manager.start(BenchConfig(port="COM6",meter_count=100,voltage_ll=415,isolated=True),"engineer")
            try:
                with self.assertRaises(ValueError):await manager.start(BenchConfig(port="com5",isolated=True),"engineer")
                port1=manager.buses[a["id"]].sim._serial;port2=manager.buses[b["id"]].sim._serial
                port1.feed(request(100));port2.feed(request(100))
                await wait_for(lambda:len(port1.writes)==1 and len(port2.writes)==1)
                self.assertEqual(struct.unpack(">f",port1.writes[0][3:7])[0],400)
                self.assertEqual(struct.unpack(">f",port2.writes[0][3:7])[0],415)
                await manager.stop(a["id"],"engineer")
                self.assertNotIn("serial:COM5",manager.engine.locks)
                self.assertIn("serial:COM6",manager.engine.locks)
                self.assertTrue(port2.is_open)
            finally:await manager.shutdown()
            self.assertEqual(manager.engine.locks,{})
    async def test_requires_isolated_confirmation_and_existing_qa_lock(self):
        manager=RTUBench(SimpleNamespace(locks={"serial:COM5":"existing QA"}),FakeStore())
        with self.assertRaises(ValueError):await manager.start(BenchConfig(port="COM6"),"engineer")
        with self.assertRaises(ValueError):await manager.start(BenchConfig(port="COM5",isolated=True),"engineer")
    async def test_bad_crc_silent_then_valid_query(self):
        sim=bench_sim(BenchConfig(port="COM7",isolated=True))
        with patch("serial.Serial",FakePort):
            await sim.start_rtu("COM7")
            try:
                port=sim._serial;packet=request(1)
                port.feed(packet[:-1]+bytes([packet[-1]^1]))
                await asyncio.sleep(.09)
                self.assertEqual(port.writes,[])
                self.assertGreaterEqual(sim.rtu_crc_errors,1)
                port.feed(request(1));await wait_for(lambda:sim.rtu_tx_frames==1)
            finally:await sim.stop()

    @unittest.skipUnless(__import__("os").name=="posix","OS pseudo-terminal test requires POSIX")
    async def test_actual_pyserial_os_loopback_request_and_response(self):
        # Real pyserial read/write through a kernel pseudo-terminal, with no
        # physical converter attached. This is still software evidence only.
        import os,pty,select
        master,slave=pty.openpty()
        sim=bench_sim(BenchConfig(port="COM8",meter_count=120,isolated=True))
        try:
            await sim.start_rtu(os.ttyname(slave),9600)
            os.write(master,request(100))
            def read_reply():
                out=bytearray()
                while len(out)<9:
                    ready,_,_=select.select([master],[],[],2)
                    if not ready:break
                    out.extend(os.read(master,128))
                return bytes(out)
            reply=await asyncio.to_thread(read_reply)
            self.assertEqual(reply[:3],bytes([100,3,4]))
            self.assertEqual(struct.unpack(">f",reply[3:7])[0],400)
            self.assertEqual(crc16(reply[:-2]),int.from_bytes(reply[-2:],"little"))
            await wait_for(lambda:sim.rtu_tx_frames==1)
        finally:
            await sim.stop()
            os.close(master);os.close(slave)

class BenchAPITests(unittest.TestCase):
    def test_authenticated_manual_responder_separate_from_qa(self):
        import tempfile
        from pathlib import Path
        from fastapi.testclient import TestClient
        from nexa_qa import main
        prev=main.DATA
        with tempfile.TemporaryDirectory() as tmp:
            main.DATA=Path(tmp)
            try:
                with patch("serial.Serial",FakePort),TestClient(main.app) as client:
                    self.assertEqual(client.get("/api/rtu-bench").status_code,401)
                    auth=client.post("/api/auth/setup",json={"username":"benchadmin","password":"FixtureBenchPassword123"}).json()
                    headers={"Authorization":"Bearer "+auth["token"]}
                    self.assertEqual(client.post("/api/rtu-bench",json={"port":"COM5"},headers=headers).status_code,409)
                    r=client.post("/api/rtu-bench",json={"port":"COM5","isolated":True,"meter_count":100},headers=headers)
                    self.assertEqual(r.status_code,200,r.text)
                    self.assertEqual(r.json()["state"],"Listening")
                    self.assertEqual(r.json()["rx_frames"],0)
                    self.assertEqual(client.get("/api/sessions",headers=headers).json(),[])
                    self.assertEqual(client.post("/api/rtu-bench",json={"port":"COM5","isolated":True},headers=headers).status_code,409)
                    self.assertEqual(client.post("/api/rtu-bench/"+r.json()["id"]+"/stop",json={},headers=headers).json()["state"],"Stopped")
            finally:main.DATA=prev
