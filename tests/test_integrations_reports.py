"""Contract-level tests only: all HTTP traffic uses an in-process mock transport."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from openpyxl import load_workbook

from nexa_qa.adapters import AdapterBlocked, DeviceManagerAdapter, NX400Adapter
from nexa_qa.reports import ReportUnavailable, generate_report


def configured(endpoint_names):
    return {
        "base_url": "https://factory.example.invalid",
        "token_env": "NEXA_FIXTURE_QA_TOKEN",
        "factory_authorized": True,
        "enabled": True,
        "endpoints": {name: "/" + name for name in endpoint_names},
    }


class AdapterTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_endpoints_fail_closed(self):
        with self.assertRaises(AdapterBlocked):
            await NX400Adapter({}, "NX400-1").identity()

    async def test_wrong_serial_never_mutates(self):
        seen = []
        def response(request):
            seen.append(request.url.path)
            return httpx.Response(200, json={"serial":"different", "commissioned":False})
        config = configured(["identity", "backup"])
        with patch.dict(os.environ, {"NEXA_FIXTURE_QA_TOKEN":"fixture-only"}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                adapter = NX400Adapter(config, "NX400-1", client=client)
                with self.assertRaises(AdapterBlocked):
                    await adapter.backup("s1")
        self.assertEqual(seen, ["/identity"])

    async def test_scoped_workflow_and_guards(self):
        calls = []
        def response(request):
            operation = request.url.path.strip("/")
            calls.append(operation)
            data = json.loads(request.content) if request.content else {}
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-only")
            if operation == "identity":
                return httpx.Response(200, json={"serial":"NX400-1", "commissioned":False})
            response = {"session_id":"s1"}
            if operation == "backup":
                response["backup_id"] = "back-1"
            elif operation == "configure":
                self.assertEqual(data["backup_id"], "back-1")
                response["configured"] = True
            elif operation == "readings":
                response["readings"] = [{"field":"power","value":42}]
            elif operation == "cleanup_preview":
                response.update(session_only=True, preview_id="preview-1", resources=["qa-meter-1"])
            elif operation == "cleanup":
                self.assertTrue(data["session_only"])
                self.assertEqual(data["preview_id"], "preview-1")
                response["cleaned"] = True
            elif operation == "verify_cleanup":
                response.update(temporary_resources_remaining=0, configuration_restored=True, identity_unchanged=True)
            return httpx.Response(200, json=response)
        config = configured(["identity","backup","configure","readings","cleanup_preview","cleanup","verify_cleanup"])
        with patch.dict(os.environ, {"NEXA_FIXTURE_QA_TOKEN":"fixture-only"}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                qa = NX400Adapter(config,"NX400-1",client=client)
                with self.assertRaises(AdapterBlocked):
                    await qa.configure("s1", [{"unit":1}])
                with self.assertRaises(AdapterBlocked):
                    await qa.cleanup("s1")
                await qa.backup("s1")
                await qa.configure("s1", [{"unit":1}])
                self.assertEqual((await qa.readings("s1"))["readings"][0]["value"], 42)
                await qa.cleanup_preview("s1")
                await qa.cleanup("s1")
                self.assertEqual((await qa.verify_cleanup("s1"))["temporary_resources_remaining"],0)
        self.assertEqual(calls.count("configure"),1)
        self.assertEqual(calls.count("cleanup"),1)

    async def test_device_manager_sync_idempotency(self):
        requests=[]
        def response(request):
            requests.append((request.headers.get("Idempotency-Key"),json.loads(request.content)))
            return httpx.Response(200,json={"session_id":"run-1","accepted":True})
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ,{"NEXA_FIXTURE_QA_TOKEN":"fixture-only"}):
            p=Path(directory)/"report.pdf"
            p.write_bytes(b"test file")
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                dm=DeviceManagerAdapter(configured(["sync"]),client=client)
                session={"id":"run-1","state":"completed","controller":{"serial":"NX400-1"}}
                await dm.sync(session,[p])
                await dm.sync(session,[p])
        self.assertEqual(requests[0],requests[1])
        self.assertEqual(requests[0][1]["reports"][0]["sha256"],hashlib.sha256(b"test file").hexdigest())

    async def test_insecure_http_blocked(self):
        config = configured(["identity"])
        config["base_url"] = "http://factory.example.invalid"
        with self.assertRaisesRegex(AdapterBlocked,"TLS"):
            await NX400Adapter(config,"NX400-1").identity()

    async def test_commissioned_guard(self):
        def response(request):
            return httpx.Response(200, json={"serial":"NX400-1", "commissioned":True})
        with patch.dict(os.environ, {"NEXA_FIXTURE_QA_TOKEN":"fixture-only"}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                qa = NX400Adapter(configured(["identity","backup"]), "NX400-1", client=client)
                with self.assertRaisesRegex(AdapterBlocked, "commissioned"):
                    await qa.backup("s1")


def fixture():
    return {
        "id":"run-1","state":"completed","mode":"software","profile":"Software diagnostic",
        "controller":{"serial":"NX400-TEST","device_number":"DEMO-1","model":"NX400","version":"test","firmware":"test","api_key":"redact"},
        "created_at":"2026-12-24T04:00:00Z","finished_at":"2026-12-24T04:30:00Z",
        "cleanup_verified":True, "hardware_verified":False,
        "approval":{"status":"Tested & Approved","engineer":"Fixture Engineer","at":"2026-12-24T04:31:00Z","remarks":"Fixture, not a real run"},
        "results":[{"module":"Modbus TCP","classification":"mandatory","status":"Passed","detail":"Expected values independently compared in mock fixture","evidence":[{"expected":22,"observed":22}]},
                   {"module":"M-Bus","classification":"disabled","status":"Not applicable","detail":"No physical adapter"}],
        "metrics":[{"host_cpu":10,"host_ram":20},{"host_cpu":15,"host_ram":22}],
        "logs":[{"at":"2026-12-24T04:00:00Z","message":"=Formula risk"}],
    }


class ReportTests(unittest.TestCase):
    def test_detailed_excel_json_and_immutable_report(self):
        with tempfile.TemporaryDirectory() as directory:
            s=fixture()
            pdf=generate_report(s,"pdf",Path(directory))
            self.assertTrue(pdf.read_bytes().startswith(b"%PDF"))
            before=pdf.read_bytes()
            self.assertEqual(generate_report(s,"detailed",Path(directory)),pdf)
            self.assertEqual(pdf.read_bytes(),before)
            data=json.loads(generate_report(s,"json",Path(directory)).read_text())
            self.assertNotIn("api_key",data["controller"])
            excel=generate_report(s,"xlsx",Path(directory))
            book=load_workbook(excel)
            self.assertEqual(book["Log"]["B2"].value,"'=Formula risk")
            s["approval"]["remarks"]="New revision"
            self.assertNotEqual(generate_report(s,"detailed",Path(directory)),pdf)
            self.assertEqual(pdf.read_bytes(),before)

    def test_certificate_requires_hardware_and_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            s=fixture()
            with self.assertRaises(ReportUnavailable):
                generate_report(s,"certificate",Path(directory))
            s.update(mode="simulation",hardware_verified=True)
            s["results"][0]["status"]="Blocked"
            with self.assertRaises(ReportUnavailable):
                generate_report(s,"certificate",Path(directory))
            s["results"][0]["status"]="Passed"
            s["cleanup_verified"]=False
            with self.assertRaises(ReportUnavailable):
                generate_report(s,"certificate",Path(directory))
            s["cleanup_verified"]=True
            # This is a synthetic test fixture only. Do not use for delivery.
            cert=generate_report(s,"certificate",Path(directory))
            self.assertTrue(cert.read_bytes().startswith(b"%PDF"))


if __name__ == "__main__":
    unittest.main()
