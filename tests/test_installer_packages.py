"""Package safety tests. All controller commands and uploads are mocked."""
import hashlib
import io
import json
import os
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexa_qa import installer_packages as p


def digest(data): return hashlib.sha256(data).hexdigest()


def artifact(data, *, filename="tailscale_1.82.0_arm64.deb"):
    return {"name":filename,"sha256":digest(data),"size":len(data),"package":"tailscale",
            "version":"1.82.0","architecture":"arm64"}


def manifest(data):
    return {"schema_version":1,"id":"fixture-ts","name":"Tailscale test fixture",
            "version":"1.82.0","kind":"debian","component":"tailscale",
            "architecture":"arm64","os_id":"ubuntu","os_versions":["22.04"],
            "services":["tailscaled.service"],"artifacts":[artifact(data)]}


def target(**changes):
    return {"factory_authorized":True,"commissioned":False,"architecture":"arm64",
            "os_id":"ubuntu","os_version":"22.04",**changes}


class Transport:
    def __init__(self,*,wrong_hash=False,architecture="arm64",service="active",install_fails=False):
        self.calls=[]
        self.uploads={}
        self.wrong_hash=wrong_hash
        self.architecture=architecture
        self.service=service
        self.install_fails=install_fails
        self.before_version="5.9.3"
        self.upgraded=False

    def upload(self,path,remote):
        self.calls.append(("upload",remote))
        self.uploads[remote]=Path(path).read_bytes()

    def run(self,command,timeout=30):
        self.calls.append(("run",command))
        if command=="dpkg --print-architecture":return self.architecture
        if command=="cat /etc/os-release":return 'ID=ubuntu\nVERSION_ID="22.04"'
        if command.startswith("mktemp"):return "/var/tmp/nexa-qa-Aa1234567890"
        if command.startswith("chmod"):return ""
        if command.startswith("sha256sum"):
            remote=command.split()[-1]
            if remote.endswith("upgrade-v5.9.4.sh"):return p.MANAGED_594_WRAPPER_SHA+"  "+remote
            if remote.endswith("upgrade-v5.9.4.py"):return p.MANAGED_594_IMPL_SHA+"  "+remote
            raw=self.uploads[remote]
            return ("0"*64 if self.wrong_hash else digest(raw))+"  "+remote
        if command.startswith("stat -c %s"):
            return str(len(self.uploads[command.split()[-1]]))
        if command.startswith("dpkg-deb --field"):
            field=command.split()[-1]
            return {"Package":"tailscale","Version":"1.82.0","Architecture":"arm64"}[field]
        if command=="id -u":return "0"
        if command=="dpkg --audit":return ""
        if command.startswith("DEBIAN_FRONTEND=noninteractive dpkg --install"):
            if self.install_fails:raise RuntimeError("fixture timeout")
            return ""
        if command.startswith("dpkg-query"):
            return "install ok installed\t1.82.0\tarm64"
        if command.startswith("systemctl show --property=ActiveState"):
            return self.service
        if command.startswith("systemctl show --property=WorkingDirectory"):
            return "/data/Nexa"
        if command.startswith("readlink -f --"):
            return command.split()[-1]
        if command.startswith("python3 -c"):
            return "5.9.4" if self.upgraded else self.before_version
        if command.startswith(("mkdir -m","tar --extract","unzip -q")):
            return ""
        if "&& /bin/bash ./deploy/upgrade-v5.9.4.sh" in command:
            if "--apply" in command:
                if self.install_fails:raise RuntimeError("fixture timeout")
                self.upgraded=True
            return ""
        raise AssertionError(f"Unexpected command {command}")

    def command_texts(self):return [command for kind,command in self.calls if kind=="run"]


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        root=Path(self.tmp.name)
        self.catalog=p.PackageCatalog(root/"catalog",inbox=root/"inbox")
        # Invalid Debian bytes are used only as local fixture data. The transport
        # explicitly mocks dpkg-deb output; never submit these bytes to a device.
        self.raw=b"fixture-only package data"
        self.m=manifest(self.raw)
        self.src=self.catalog.inbox/self.m["artifacts"][0]["name"]
        self.src.write_bytes(self.raw)

    def tearDown(self):
        self.tmp.cleanup()

    def record(self):
        return self.catalog.import_manifest(self.m)

    def test_import_verify_immutable(self):
        rec=self.record()
        self.assertEqual(rec.id,"fixture-ts")
        self.assertEqual(self.catalog.list()[0]["id"],rec.id)
        self.assertEqual(self.catalog.load(rec.id).manifest,self.m)
        changed={**self.m,"name":"Changed"}
        with self.assertRaisesRegex(p.PackageError,"immutable"):
            self.catalog.import_manifest(changed)
        (rec.directory/self.src.name).write_bytes(b"changed on disk")
        with self.assertRaisesRegex(p.PackageError,"mismatch"):
            self.catalog.load(rec.id)

    def test_bad_hash_and_path_confined(self):
        bad=json.loads(json.dumps(self.m))
        bad["artifacts"][0]["sha256"]="0"*64
        with self.assertRaisesRegex(p.PackageError,"mismatch"):
            self.catalog.import_manifest(bad)
        self.assertEqual(self.catalog.list(),[])
        with self.assertRaisesRegex(p.PackageError,"relative"):
            self.catalog.import_manifest(self.m,"../")
        with self.assertRaisesRegex(p.PackageError,"relative"):
            self.catalog.import_manifest(self.m,self.catalog.inbox)
        unsafe=json.loads(json.dumps(self.m))
        unsafe["artifacts"][0]["name"]="../evil.deb"
        with self.assertRaises(p.PackageError):
            p.validate_manifest(unsafe)

    def test_unknown_fields_and_https_restrictions(self):
        bad={**self.m,"command":"curl fixture | bash"}
        with self.assertRaisesRegex(p.PackageError,"Unknown"):
            p.validate_manifest(bad)
        m=json.loads(json.dumps(self.m))
        m["artifacts"][0]["url"]="https://example.invalid/release.deb"
        with self.assertRaisesRegex(p.PackageError,"approved"):
            self.catalog.fetch_manifest(m)
        for url in ("http://example.invalid/a.deb","https://u:p@example.invalid/a.deb","https://example.invalid/a.deb?token=abc"):
            m["artifacts"][0]["url"]=url
            with self.assertRaises(p.PackageError):
                p.validate_manifest(m)

    def test_pinned_https_download_and_redirect_refusal(self):
        # A mocked URL response proves the policy without external traffic.
        url="https://release.example.invalid/tailscale.deb"
        m=json.loads(json.dumps(self.m))
        m["artifacts"][0]["url"]=url
        catalog=p.PackageCatalog(Path(self.tmp.name)/"https-catalog",approved_download_hosts=["release.example.invalid"])
        class Response(io.BytesIO):
            def __init__(self,data,final_url):
                super().__init__(data)
                self.headers={"Content-Length":str(len(data))}
                self.final_url=final_url
            def getcode(self):return 200
            def geturl(self):return self.final_url
        class Opener:
            def __init__(self,data,final_url):self.data=data;self.final_url=final_url
            def open(self,req,timeout):
                self.req=req
                return Response(self.data,self.final_url)
        with patch.object(p.urllib.request,"build_opener",return_value=Opener(self.raw,"https://other.invalid/a")):
            with self.assertRaisesRegex(p.PackageError,"Redirects"):
                catalog.fetch_manifest(m)
        with patch.object(p.urllib.request,"build_opener",return_value=Opener(self.raw,url)) as builder:
            record=catalog.fetch_manifest(m)
            self.assertEqual(record.id,m["id"])
            self.assertTrue(any(isinstance(handler,p._NoRedirect) for handler in builder.call_args.args))
        self.assertEqual(catalog.load(record.id).manifest,m)

    def test_unapproved_commissioned_or_inconsistent_device_blocked(self):
        rec=self.record()
        for info,approved in (
            (target(),False),(target(commissioned=True),True),
            (target(factory_authorized=False),True),(target(architecture="amd64"),True),
        ):
            transport=Transport()
            result=p.install_package(rec,transport,info,operator_approved=approved)
            self.assertEqual(result["status"],"Blocked")
            self.assertFalse(any("mktemp" in cmd for cmd in transport.command_texts()))

    def test_remote_digest_mismatch_blocks_dpkg(self):
        transport=Transport(wrong_hash=True)
        outcome=p.install_package(self.record(),transport,target(),operator_approved=True)
        self.assertEqual(outcome["status"],"Blocked")
        self.assertFalse(any("dpkg --install" in c for c in transport.command_texts()))
        self.assertIsNotNone(outcome["staging_path"])

    def test_offline_debian_install_and_cancellation(self):
        record=self.record()
        transport=Transport()
        result=p.install_package(record,transport,target(),operator_approved=True)
        self.assertEqual(result["status"],"Installed",result)
        commands=transport.command_texts()
        self.assertTrue(any("dpkg --install" in c for c in commands))
        self.assertTrue(any("dpkg-query" in c for c in commands))
        self.assertFalse(any("apt " in c or "curl " in c or "tailscale up" in c or "reboot" in c for c in commands))
        self.assertEqual(result["evidence"]["services"],{"tailscaled.service":"active"})
        t=Transport()
        result=p.install_package(record,t,target(),operator_approved=True,stage_only=True)
        self.assertEqual(result["status"],"Staged")
        self.assertFalse(any("dpkg --install" in c for c in t.command_texts()))
        t=Transport()
        result=p.install_package(record,t,target(),operator_approved=True,cancelled=lambda:True)
        self.assertEqual(result["status"],"Cancelled")
        self.assertEqual(t.calls,[])

    def test_install_ambiguous_failure_and_inactive_service(self):
        rec=self.record()
        failed=p.install_package(rec,Transport(install_fails=True),target(),operator_approved=True)
        self.assertEqual(failed["status"],"Needs review")
        self.assertIn("uncertain",failed["detail"])
        inactive=p.install_package(rec,Transport(service="inactive"),target(),operator_approved=True)
        self.assertEqual(inactive["status"],"Needs review")

    def archive(self,entries,entrypoint=None,installer=None):
        path=self.catalog.inbox/"fixture.tar.gz"
        with tarfile.open(path,"w:gz") as archive:
            for name,data,kind in entries:
                item=tarfile.TarInfo(name);item.mode=0o644
                if kind=="file":
                    item.size=len(data);archive.addfile(item,io.BytesIO(data))
                else:
                    item.type=tarfile.SYMTYPE;item.linkname="/etc/shadow";archive.addfile(item)
        data=path.read_bytes()
        m={"schema_version":1,"id":"fixture-app","name":"Application fixture","version":"5.9.4",
           "kind":"application_bundle","component":"nexa_application","architecture":"arm64",
           "os_id":"ubuntu","os_versions":["22.04"],"services":["nexa-web.service"],
           "artifacts":[{"name":path.name,"size":len(data),"sha256":digest(data)}]}
        if entrypoint:
            m["entrypoint"]=entrypoint
            m["entrypoint_sha256"]=digest(next(d for n,d,k in entries if n==entrypoint))
        if installer:m["installer"]=installer
        return m

    def test_archives_only_stage_without_known_contract(self):
        m=self.archive([("deploy/setup.sh",b"fixture-no-execution","file")],entrypoint="deploy/setup.sh")
        t=Transport()
        r=p.install_package(self.catalog.import_manifest(m),t,target(),operator_approved=True)
        self.assertEqual(r["status"],"Staged")
        self.assertFalse(any("/bin/bash" in c or "tar --extract" in c for c in t.command_texts()))

    def test_archive_path_traversal_and_links_blocked(self):
        for entries in ([("../escape",b"x","file")],[("etc-link",b"","symlink")],
                        [("directory/file",b"x","file"),("directory",b"y","file")]):
            with self.subTest(entries=entries):
                m=self.archive(entries)
                with self.assertRaises(p.PackageError):
                    self.catalog.import_manifest(m)

    def test_managed_contract_pins_both_reviewed_scripts_and_preview(self):
        # Mock reviewed hashes only for tiny synthetic test fixture. Production
        # code contains fixed reviewed-source hashes and never executes these.
        sh=b"fixture shell script; never execute"
        py=b"fixture Python script; never execute"
        m=self.archive([("deploy/upgrade-v5.9.4.sh",sh,"file"),("deploy/upgrade-v5.9.4.py",py,"file")],
                       entrypoint="deploy/upgrade-v5.9.4.sh",installer="managed_594")
        with self.assertRaises(p.PackageError):
            self.catalog.import_manifest(m)
        with patch.object(p,"MANAGED_594_WRAPPER_SHA",digest(sh)),patch.object(p,"MANAGED_594_IMPL_SHA",digest(py)):
            record=self.catalog.import_manifest(m)
            t=Transport()
            bad=p.install_package(record,t,target(),operator_approved=True,stage_only=True)
            self.assertEqual(bad["status"],"Staged")
            t=Transport()
            result=p.install_package(record,t,target(),operator_approved=True)
            self.assertEqual(result["status"],"Installed",result)
            commands=[c for c in t.command_texts() if "/bin/bash" in c]
            self.assertEqual(len(commands),2)
            self.assertNotIn("--apply",commands[0])
            self.assertTrue(commands[1].endswith("--apply --confirm UPGRADE-NEXA-594"))
            self.assertEqual(result["evidence"]["after"]["version"],"5.9.4")
            t=Transport();t.before_version="5.8.9"
            result=p.install_package(record,t,target(),operator_approved=True)
            self.assertEqual(result["status"],"Blocked")
            self.assertFalse(any("--apply" in c for c in t.command_texts()))


if __name__=="__main__":
    unittest.main()
