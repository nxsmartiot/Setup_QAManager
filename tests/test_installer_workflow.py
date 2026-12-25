import json,tempfile,time,unittest
from pathlib import Path
from unittest.mock import patch
from fastapi.testclient import TestClient
from nexa_qa import main,installer_network as network

FINGERPRINT="SHA256:"+"A"*43
class FakeDevice:
    def __init__(self):
        self.hostname="factory";self.password="fake-current-test-password";self.network_state="original";self.identity="a"*32
        self.fail_confirmation=False;self.mutations=[]
    def connect(self,host,username,password,fingerprint,port=22,**kwargs):
        if fingerprint!=FINGERPRINT:raise ValueError("SSH host-key mismatch; no credentials sent")
        if password!=self.password:raise RuntimeError("SSH authentication failed")
        if host not in ("192.168.1.1","10.250.250.1"):raise ValueError("wrong target")
        if host=="10.250.250.1" and self.network_state=="original":raise RuntimeError("Not reachable")
        class T:
            def __init__(self):self.host=host;self.port=port;self.username=username;self.fingerprint=fingerprint
            def close(self):pass
            def run(self,command):return "arm64" if command=="dpkg --print-architecture" else ""
        return T()
    def inventory(self,t):
        return {"hostname":self.hostname,"machine_id":self.identity,"serial":"FIXTURE-001","identity":"fixture-hash","interfaces":[{"name":"eth0","mac":"02:00:00:00:00:01","physical":True,"ethernet":True,"addresses":[]},{"name":"eth1","mac":"02:00:00:00:00:02","physical":True,"ethernet":True,"addresses":[]}],"root":True,"architecture":"arm64","os":{"ID":"ubuntu","VERSION_ID":"22.04"},"manager":"systemd-networkd","config_digest":"original-digest" if self.network_state=="original" else "new-digest","host":t.host,"port":t.port,"fingerprint":FINGERPRINT}
    def plan(self,inv,service,bridge,cidr,seconds):
        return {"service_iface":service,"bridge_ifaces":list(bridge),"service_cidr":cidr,"rollback_seconds":seconds,"service_ip":"10.250.250.1","config_digest":inv["config_digest"],"identity":inv["identity"],"warnings":[]}
    def set_hostname(self,t,h):self.hostname=h;self.mutations.append("hostname")
    def stage(self,t,plan,confirmed=False):
        assert confirmed;self.network_state="staged";self.mutations.append("network")
        return {"transaction_id":"fake-transaction","state":"rollback_armed_apply_queued","service_ip":"10.250.250.1"}
    def confirm(self,t,plan,transaction):
        if self.fail_confirmation:raise ValueError("Network configuration did not verify")
        assert t.host=="10.250.250.1";self.network_state="confirmed";self.mutations.append("confirm")
        return {"verified":True,"state":"confirmed"}
    def change_password(self,t,new):self.password=new;self.mutations.append("password")

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();main.DATA=Path(self.temp.name)
        self.device=FakeDevice()
        self.patches=[
           patch.object(network.SSHTransport,"connect",self.device.connect),
           patch.object(network,"inventory",self.device.inventory),patch.object(network,"create_network_plan",self.device.plan),
           patch.object(network,"set_hostname",self.device.set_hostname),patch.object(network,"stage_network",self.device.stage),
           patch.object(network,"confirm_network",self.device.confirm),patch.object(network,"change_root_password",self.device.change_password),
           patch.object(network,"inspect_host_key",lambda *args,**kw:{"host":args[0],"fingerprint":FINGERPRINT,"algorithm":"fixture"})
        ]
        for p in self.patches:p.start()
        self.cm=TestClient(main.app);self.client=self.cm.__enter__()
        auth=self.client.post("/api/auth/setup",json={"username":"setupadmin","password":"FixtureAdminPassword123!"})
        self.headers={"Authorization":"Bearer "+auth.json()["token"]}
    def tearDown(self):
        self.cm.__exit__(None,None,None)
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()
    def request(self,path,data=None):
        if data is None:return self.client.get("/api/installer"+path,headers=self.headers)
        return self.client.post("/api/installer"+path,json=data,headers=self.headers)
    def prepare(self,network=True,rotate=True,serial="FIXTURE-001"):
        key=self.request("/host-key",{"host":"192.168.1.1"});self.assertEqual(key.status_code,200,key.text)
        d=self.request("/inspect",{"host":"192.168.1.1","username":"root","password":self.device.password,"fingerprint":FINGERPRINT})
        self.assertEqual(d.status_code,200,d.text)
        plan=self.request("/plan",{"inspection_id":d.json()["inspection_id"],"hostname":"nexa-400","serial":serial,"service_iface":"eth0","bridge_ifaces":["eth1"],"configure_network":network,"change_password":rotate,"precommissioned":True})
        self.assertEqual(plan.status_code,200,plan.text);return plan.json()
    def wait(self,id,states):
        for _ in range(100):
            j=self.request("/jobs/"+id).json()
            if j["state"] in states:return j
            time.sleep(.05)
        self.fail("Job did not reach "+str(states))
    def test_full_staged_flow_and_no_credentials_persisted(self):
        p=self.prepare()
        r=self.request("/jobs",{"plan_id":p["plan_id"],"identity_confirmation":"WRONG","confirm_factory":True,"new_password":"FixtureNewPassword123!"})
        self.assertEqual(r.status_code,409);self.assertEqual(self.device.mutations,[])
        r=self.request("/jobs",{"plan_id":p["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True,"new_password":"FixtureNewPassword123!"})
        self.assertEqual(r.status_code,200,r.text);id=r.json()["id"]
        j=self.wait(id,{"awaiting_network_confirmation"});self.assertTrue(j["recovery_required"]);self.assertNotEqual(j["progress"],100)
        self.assertEqual(self.request("/jobs/"+id+"/handoff",{}).status_code,409)
        r=self.request("/jobs/"+id+"/confirm-network",{"password":self.device.password,"confirm":True})
        self.assertEqual(r.status_code,200,r.text)
        j=self.wait(id,{"completed","failed","blocked"});self.assertEqual(j["state"],"completed",j)
        self.assertEqual(j["progress"],100);self.assertFalse(j["recovery_required"]);self.assertEqual(self.device.mutations,["hostname","network","confirm","password"])
        h=self.request("/jobs/"+id+"/handoff",{});self.assertEqual(h.status_code,200,h.text)
        controllers=self.client.get("/api/controllers",headers=self.headers).json()
        self.assertEqual(controllers[0]["serial"],"FIXTURE-001");self.assertFalse(controllers[0]["commissioned"])
        saved=json.dumps(self.request("/jobs/"+id).json())
        self.assertNotIn("FixtureNewPassword123!",saved);self.assertNotIn("fake-current-test-password",saved)
    def test_no_public_target_no_unverified_key(self):
        self.assertEqual(self.request("/host-key",{"host":"182.168.1.1"}).status_code,409)
        r=self.request("/inspect",{"host":"192.168.1.1","username":"root","password":self.device.password,"fingerprint":"SHA256:"+"B"*43})
        self.assertEqual(r.status_code,422)
        self.assertNotIn(self.device.password,r.text)
        self.assertEqual(self.device.mutations,[])
    def test_cancellation_and_quarantine(self):
        p=self.prepare(rotate=False)
        r=self.request("/jobs",{"plan_id":p["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True});self.assertEqual(r.status_code,200,r.text)
        id=r.json()["id"];self.wait(id,{"awaiting_network_confirmation"})
        c=self.request("/jobs/"+id+"/cancel",{});self.assertEqual(c.status_code,200)
        j=self.wait(id,{"cancelled"});self.assertTrue(j["recovery_required"])
        self.assertEqual(self.request("/jobs/"+id+"/handoff",{}).status_code,409)
    def test_no_network_selected(self):
        p=self.prepare(network=False,rotate=False)
        r=self.request("/jobs",{"plan_id":p["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True});self.assertEqual(r.status_code,200,r.text)
        j=self.wait(r.json()["id"],{"completed","blocked","failed"});self.assertEqual(j["state"],"completed",j)
        self.assertEqual(self.device.mutations,["hostname"])
    def test_credential_validation_redaction(self):
        r=self.request("/inspect",{"host":"192.168.1.1","password":"SensitiveFixturePassword123!","fingerprint":"bad"})
        self.assertEqual(r.status_code,422);self.assertNotIn("SensitiveFixturePassword123!",r.text)
