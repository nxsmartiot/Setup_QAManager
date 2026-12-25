from __future__ import annotations
import tempfile,time,unittest
from pathlib import Path
from fastapi.testclient import TestClient
from nexa_qa import main
from nexa_qa.store import Store
from nexa_qa.engine import Engine

class ApplicationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();main.DATA=Path(self.temp.name)
        self.cm=TestClient(main.app);self.client=self.cm.__enter__()
        auth=self.client.post("/api/auth/setup",json={"username":"qaadmin","password":"StrongTestPassword123"})
        self.assertEqual(auth.status_code,200,auth.text)
        self.headers={"Authorization":"Bearer "+auth.json()["token"]}
    def tearDown(self):
        self.cm.__exit__(None,None,None);self.temp.cleanup()
    def post(self,path,body):
        return self.client.post("/api"+path,json=body,headers=self.headers)
    def get(self,path):
        return self.client.get("/api"+path,headers=self.headers)
    def controller(self,serial):
        r=self.post("/controllers",{"serial":serial,"name":serial,"commissioned":False});self.assertEqual(r.status_code,200,r.text);return r.json()
    def wait(self,id):
        for _ in range(100):
            result=self.get("/sessions/"+id).json()
            if result["state"] not in ("pending","running"):return result
            time.sleep(.1)
        self.fail("run timeout")
    def test_login_and_role_guard(self):
        self.assertEqual(self.client.get("/api/dashboard").status_code,401)
        self.assertEqual(self.post("/auth/setup",{"username":"other","password":"OtherStrongPass99"}).status_code,409)
        self.assertEqual(self.post("/users",{"username":"viewer","password":"AnotherStrongPass9","role":"viewer"}).status_code,200)
        r=self.client.post("/api/auth/login",json={"username":"viewer","password":"AnotherStrongPass9"})
        self.assertEqual(r.status_code,200)
        self.assertEqual(self.client.post("/api/controllers",json={"serial":"NO"},headers={"Authorization":"Bearer "+r.json()["token"]}).status_code,403)
    def test_parallel_runs_and_approval(self):
        controllers=[self.controller("LAB-"+str(i)) for i in range(3)]
        runs=[]
        for c in controllers:
            response=self.post("/sessions",{"controller_id":c["id"],"mode":"software","count":4,"duration_seconds":2})
            self.assertEqual(response.status_code,200,response.text);runs.append(response.json()["id"])
        duplicate=self.post("/sessions",{"controller_id":controllers[-1]["id"],"mode":"software","duration_seconds":1})
        self.assertEqual(duplicate.status_code,409)
        for id in runs:
            s=self.wait(id);self.assertEqual(s["state"],"completed",s["logs"]);self.assertTrue(s["cleanup_verified"])
            self.assertEqual(next(x["status"] for x in s["results"] if x["module"]=="modbus_tcp"),"Passed",s["logs"])
            self.assertFalse(s["hardware_verified"])
            self.assertEqual(self.post("/sessions/"+id+"/approval",{"status":"Tested & Approved"}).status_code,409)
            self.assertEqual(self.get("/sessions/"+id+"/reports/certificate").status_code,409)
            self.assertEqual(self.get("/sessions/"+id+"/reports/detailed").status_code,200)
            self.assertEqual(self.get("/sessions/"+id+"/reports/excel").status_code,200)
            self.assertEqual(self.post("/sessions/"+id+"/approval",{"status":"Tested","remarks":"Loopback reviewed"}).status_code,200)
    def test_missing_physical_contract_blocks(self):
        c=self.controller("NX400-NOT-CONNECTED")
        s=self.post("/sessions",{"controller_id":c["id"],"mode":"simulation","count":4,"duration_seconds":1})
        self.assertEqual(s.status_code,200,s.text)
        result=self.wait(s.json()["id"])
        self.assertFalse(result["hardware_verified"])
        self.assertFalse(result["cleanup_verified"])
        self.assertNotEqual(result["state"],"completed")
        self.assertTrue(any(x["status"]=="Blocked" for x in result["results"]))
    def test_meter_profile_import_and_use(self):
        profiles=self.get("/meter-profiles").json()["profiles"]
        generic=next(p for p in profiles if p["kind"]=="water")
        r=self.post("/meter-profiles",{"name":"Custom water map","kind":"water","registers":generic["registers"],"source":"custom"})
        self.assertEqual(r.status_code,200,r.text)
        profile=r.json();self.assertFalse(profile["verified"])
        c=self.controller("LAB-PROFILE")
        s=self.post("/sessions",{"controller_id":c["id"],"count":2,"duration_seconds":1,"meter_profile_ids":[profile["id"]]})
        self.assertEqual(s.status_code,200,s.text)
        outcome=self.wait(s.json()["id"])
        self.assertEqual(next(x["status"] for x in outcome["results"] if x["module"]=="modbus_tcp"),"Passed",outcome["logs"])
    def test_cancel(self):
        c=self.controller("LAB-CANCEL")
        s=self.post("/sessions",{"controller_id":c["id"],"count":2,"duration_seconds":20}).json()
        self.assertEqual(self.post("/sessions/"+s["id"]+"/cancel",{}).status_code,200)
        result=self.wait(s["id"]);self.assertEqual(result["state"],"cancelled");self.assertTrue(result["cleanup_verified"])
    def test_interrupted_physical_recovery(self):
        s=Store(Path(self.temp.name)/"recovery.sqlite")
        c={"id":"a","serial":"factory","commissioned":False};s.controller(c)
        s.save_session({"id":"r","controller":c,"state":"running","mode":"simulation","results":[{"module":"cleanup","status":"Pending"}],"logs":[]})
        Engine(s)
        res=s.get("sessions","r");self.assertEqual(res["state"],"interrupted");self.assertTrue(res["recovery_required"]);self.assertFalse(res["cleanup_verified"]);s.close()

if __name__=="__main__":unittest.main()
