import base64, json, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from nexa_qa import deployment as d, installer_packages as p
from nexa_qa.store import Store
from test_installer_packages import manifest
import test_installer_workflow as workflow
FINGERPRINT=workflow.FINGERPRINT
from nexa_qa import main

def signed(m,key):
    raw=json.dumps(p.validate_manifest(m),sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()
    return {"key_id":"fixture","signature":base64.b64encode(key.sign(raw)).decode()}

def test_signature_cache_and_tamper(tmp_path,monkeypatch):
    key=Ed25519PrivateKey.generate()
    monkeypatch.setenv("NEXA_QA_TRUSTED_KEYS",json.dumps({"fixture":base64.b64encode(key.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw)).decode()}))
    catalog=p.PackageCatalog(tmp_path/"cache")
    blob=b"TEST-ONLY artifact";m=manifest(blob)
    (catalog.inbox/m["artifacts"][0]["name"]).write_bytes(blob)
    sig=signed(m,key)
    r=catalog.import_manifest(m,signature=sig)
    assert p.require_signed(r)
    assert catalog.list()[0]["signature_verified"]
    assert catalog.import_manifest(m,signature=sig).id==r.id
    with pytest.raises(p.PackageError):p.verify_signature(dict(m,version="2.0"),sig)
    (r.directory/m["artifacts"][0]["name"]).write_bytes(b"tampered")
    with pytest.raises(p.PackageError):catalog.load(r.id)

def test_profile_schema_no_secret_fields():
    with pytest.raises(ValueError):d.DeploymentProfile.model_validate({"password":"not-allowed"})
    with pytest.raises(ValueError):d.DeploymentProfile.model_validate({"required_components":["unknown"]})

def test_report_does_not_copy_raw_fields():
    job={"id":"fixture","serial":"NX-01","hostname":"nexa-400","state":"blocked","steps":[],"password":"private","plan":{"deployment":{"device_id":"NX001","release":"5.9.4"}}}
    assert "private" not in json.dumps(d.report_data(job))
    assert d.report_pdf(job).startswith(b"%PDF")

class AdvancedWorkflow(unittest.TestCase):
    setUp=workflow.WorkflowTests.setUp
    tearDown=workflow.WorkflowTests.tearDown
    request=workflow.WorkflowTests.request
    wait=workflow.WorkflowTests.wait
    def advanced_plan(self,profile,package_ids=()):
        inspect=self.request("/inspect",{"host":"192.168.1.1","username":"root","password":self.device.password,"fingerprint":FINGERPRINT,"automatic":True})
        self.assertEqual(inspect.status_code,200,inspect.text)
        return self.request("/plan",{"inspection_id":inspect.json()["inspection_id"],"hostname":"nexa-400","serial":"FIXTURE-001","service_iface":"eth0","bridge_ifaces":["eth1"],"configure_network":True,"change_password":True,"precommissioned":True,"deployment":profile,"package_ids":list(package_ids)})
    def test_missing_advanced_requirements_block_before_mutation(self):
        plan=self.advanced_plan({"device_id":"NX01","release":"5.9.4"})
        self.assertEqual(plan.status_code,200,plan.text)
        self.assertTrue(plan.json()["plan"]["preflight_blockers"])
        start=self.request("/jobs",{"plan_id":plan.json()["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True,"new_password":"FixtureNewPassword123!"})
        self.assertEqual(start.status_code,409,start.text)
        self.assertEqual(self.device.mutations,[])
    def test_advanced_automatic_reconnect_and_gate(self):
        # Mock the signed package metadata and storage check; no executed controller commands.
        class R:
            id="fixture"
            manifest={"component":"dependency","services":["fixture.service"],"version":"1.0"}
            def as_dict(self):return {"id":self.id,"name":"Fixture dependency","version":"1.0",**self.manifest}
        rec=R()
        profile={"device_id":"NX01","release":"5.9.4","mode":"offline","required_components":[],"require_registration":False,"require_license":False,"reboot":False}
        with patch.object(main.installer.package_catalog(),"load",return_value=rec),patch.object(p,"require_signed",return_value=True),patch.object(p,"install_package",return_value={"status":"Installed","verified":True}),patch.object(d,"verify_storage",side_effect=ValueError("Fixture storage failure")):
            plan=self.advanced_plan(profile,["fixture"]);self.assertEqual(plan.status_code,200,plan.text)
            self.assertFalse(plan.json()["plan"]["preflight_blockers"])
            start=self.request("/jobs",{"plan_id":plan.json()["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True,"new_password":"FixtureNewPassword123!"})
            self.assertEqual(start.status_code,200,start.text)
            job=self.wait(start.json()["id"],{"blocked","failed","completed"})
            self.assertNotEqual(job["state"],"completed")
            self.assertEqual(self.device.mutations,["password","hostname","network","confirm"])
            self.assertTrue(main.installer.lock_for_qa({"serial":"FIXTURE-001"}))
            self.assertNotIn("FixtureNewPassword123!",json.dumps(job))
            self.assertEqual(self.request("/jobs/"+job["id"]+"/handoff",{}).status_code,409)
    def test_profile_save_no_device_id_or_password(self):
        r=self.request("/profiles",{"deployment":{"device_id":"UNIT","release":"5.9.4"}})
        self.assertEqual(r.status_code,200,r.text);self.assertEqual(r.json()["deployment"]["device_id"],"")
        r=self.request("/profiles",{"deployment":{"password":"secret"}})
        self.assertEqual(r.status_code,422,r.text);self.assertNotIn("secret",r.text)
    def test_resume_rechecks_completed_package_without_repeating_mutations(self):
        class R:
            id="fixture"
            manifest={"component":"dependency","services":["fixture.service"],"version":"1.0"}
            def as_dict(self):return {"id":self.id,"name":"Fixture dependency",**self.manifest}
        rec=R()
        profile={"device_id":"NX01","release":"5.9.4","mode":"offline","required_components":[],"require_registration":False,"require_license":False,"reboot":False}
        original=self.device.inventory
        from nexa_qa import installer_network as network
        with patch.object(network,"inventory",side_effect=lambda t:{**original(t),"ssh_server_ip":t.host}),patch.object(main.installer.package_catalog(),"load",return_value=rec),patch.object(p,"require_signed",return_value=True),patch.object(p,"install_package",return_value={"status":"Installed","verified":True}) as install,patch.object(p,"already_installed",return_value=True) as recheck,patch.object(d,"verify_storage",return_value="Fixture storage verified"),patch.object(d,"verify_vpn",return_value="Fixture VPN inactive"),patch.object(d,"verify_startup",side_effect=[ValueError("Fixture startup failure"),"Fixture startup verified"]):
            plan=self.advanced_plan(profile,["fixture"]);self.assertEqual(plan.status_code,200,plan.text)
            start=self.request("/jobs",{"plan_id":plan.json()["plan_id"],"identity_confirmation":"FIXTURE-001","confirm_factory":True,"new_password":"FixtureNewPassword123!"})
            self.assertEqual(start.status_code,200,start.text);id=start.json()["id"]
            first=self.wait(id,{"failed","blocked","completed"});self.assertEqual(first["state"],"failed",first)
            resume=self.request("/jobs/"+id+"/resume",{"password":self.device.password,"serial":"FIXTURE-001"});self.assertEqual(resume.status_code,200,resume.text)
            final=self.wait(id,{"failed","blocked","completed"});self.assertEqual(final["state"],"completed",final)
            self.assertEqual(install.call_count,1);self.assertTrue(recheck.called)
            self.assertEqual(self.device.mutations,["password","hostname","network","confirm"])
            self.assertEqual(len(final["attempts"]),1);self.assertFalse(main.installer.lock_for_qa({"serial":"FIXTURE-001"}))
