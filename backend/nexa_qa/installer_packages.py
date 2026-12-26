"""Pinned installer artifact catalogue and fail-closed NX400 staging/installation.

Nothing in a manifest is interpreted as a shell command. Only explicit operations
known to this module can run, and the connected device is checked before staging.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import shutil
import ssl
import stat
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

MAX_FILE = 1024 * 1024 * 1024
MAX_TOTAL = 2 * MAX_FILE
MAX_MEMBERS = 50_000
MAX_EXTRACTED = 2 * MAX_FILE
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+~-]{0,127}$")
HEX = re.compile(r"^[0-9a-f]{64}$")
DEB_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]{0,99}$")
SERVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,100}\.service$")
REMOTE_STAGE = re.compile(r"^/var/tmp/nexa-qa-[A-Za-z0-9]{8,24}$")
VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+:~_-]{0,79}$")
ARCH = {"amd64", "arm64", "armhf", "i386", "armel", "riscv64"}
ARCH_ALIASES = {"aarch64": "arm64", "x86_64": "amd64", "armv7l": "armhf"}
COMPONENTS = {"nexa_application", "tailscale", "zerotier", "dependency", "os_updates", "database", "mqtt", "device_agent", "security"}
MANAGED_594_WRAPPER_SHA = "1f2268c5f12018e140fe25bc7f57b9ccecdb4cc908889b40b622d22ed2e3498d"
MANAGED_594_IMPL_SHA = "0f0c2a681b6e1e2c84db73ef33bd81bd42066a7f32be2f41df2f262b7d1aec52"
MANAGED_APP_DIRS = {"/data/Nexa", "/data/EdgeController/Nexa"}
ARCHIVE_SUFFIX = (".tar", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".zip")


class PackageError(RuntimeError):
    """Artifact is invalid or cannot be safely installed."""


class InstallCancelled(PackageError):
    """Cancellation requested at a safe boundary."""


def _require(condition, message):
    if not condition:
        raise PackageError(message)


def _str(value, field, pattern=None, limit=120):
    _require(isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
             and not any(ord(c) < 32 for c in value), f"Invalid {field}")
    if pattern is not None:
        _require(bool(pattern.fullmatch(value)), f"Invalid {field}")
    return value


def _reserved_name(name):
    return name.split(".")[0].upper() in {
        "CON", "PRN", "AUX", "NUL", *("COM"+str(i) for i in range(1,10)),
        *("LPT"+str(i) for i in range(1,10)),
    }


def _artifact_name(name):
    name = _str(name, "artifact filename", FILE, 128)
    _require(not _reserved_name(name) and not name.endswith("."), "Invalid reserved artifact filename")
    return name


def _safe_url(value):
    value = _str(value, "approved HTTPS artifact URL", limit=2048)
    try:
        url = urlsplit(value)
        _require(url.scheme == "https" and bool(url.hostname) and url.path.startswith("/")
                 and not url.username and not url.password and not url.query and not url.fragment
                 and "\\" not in value and "%" not in (url.netloc or ""),
                 "Artifact URL must be HTTPS without credentials, query or fragment")
        _ = url.port
        return url
    except ValueError as exc:
        raise PackageError("Invalid HTTPS artifact URL") from exc


def _member_name(name):
    _require(isinstance(name,str) and len(name) <= 1024 and "\\" not in name and ":" not in name
             and not name.startswith("/") and not any(ord(c)<32 for c in name),
             "Unsafe archive member path")
    parts = PurePosixPath(name).parts
    _require(not any(part in {"..", "/"} for part in parts), "Archive path traversal")
    for part in parts:
        _require(not _reserved_name(part) and not part.endswith((" ", ".")),
                 "Unsafe archive member filename")
    return "/".join(parts)


def validate_manifest(manifest: dict) -> dict:
    """Strictly validate and normalize the immutable schema."""
    _require(isinstance(manifest,dict),"Manifest must be an object")
    fields = {"schema_version","id","name","version","kind","component","architecture",
              "os_id","os_versions","artifacts","services","entrypoint","entrypoint_sha256",
              "installer","description"}
    _require(not (set(manifest) - fields), "Unknown manifest fields; commands and credentials are prohibited")
    _require(type(manifest.get("schema_version")) is int and manifest["schema_version"]==1,
             "Unsupported manifest schema version")
    mid = _str(manifest.get("id"), "package ID", ID,80)
    _require(not _reserved_name(mid) and not mid.endswith("."), "Invalid reserved package ID")
    kind = manifest.get("kind")
    component = manifest.get("component")
    _require(isinstance(kind,str) and kind in {"debian","application_bundle"}, "Unsupported package kind")
    _require(isinstance(component,str) and component in COMPONENTS, "Unsupported package component")
    architecture = manifest.get("architecture")
    _require(isinstance(architecture,str) and architecture in ARCH,"Expected Debian target architecture required")
    os_id = _str(manifest.get("os_id"), "OS ID", re.compile(r"^[a-z0-9_][a-z0-9_-]{0,31}$"),32)
    versions = manifest.get("os_versions")
    _require(isinstance(versions,list) and 0 < len(versions) <= 12,"Expected OS release(s) required")
    versions = [_str(version,"OS release",VERSION,80) for version in versions]
    _require(len(set(versions))==len(versions),"Duplicate OS release")
    version = _str(manifest.get("version"),"release version",VERSION,80)
    name = _str(manifest.get("name"),"package name",limit=120)
    services = manifest.get("services",[])
    _require(isinstance(services,list) and len(services)<=24,"Invalid service list")
    services = [_str(value,"systemd unit",SERVICE,108) for value in services]
    _require(len(set(services))==len(services),"Duplicate service names")
    artifacts = manifest.get("artifacts")
    _require(isinstance(artifacts,list) and 0<len(artifacts)<=32,"Expected 1–32 pinned artifacts")
    normalized=[]
    total=0
    names = set()
    deb_packages=set()
    for raw in artifacts:
        _require(isinstance(raw,dict),"Artifact entry must be object")
        allowed={"name","sha256","size","url"}|({"package","version","architecture"} if kind=="debian" else set())
        _require(not set(raw)-allowed,"Unknown artifact fields")
        filename = _artifact_name(raw.get("name"))
        _require(filename.lower() not in names and filename.lower() not in {"manifest.json","signature.json"},"Duplicate or reserved artifact filename")
        names.add(filename.lower())
        sha = _str(raw.get("sha256"),"SHA-256",HEX,64)
        size=raw.get("size")
        _require(type(size) is int and 0<size<=MAX_FILE,"Invalid or unsupported artifact byte size")
        total += size
        _require(total<=MAX_TOTAL,"Package exceeds total size limit")
        entry={"name":filename,"sha256":sha,"size":size}
        if "url" in raw:
            _safe_url(raw["url"])
            entry["url"]=raw["url"]
        if kind=="debian":
            _require(filename.endswith(".deb"),"Debian artifacts must be .deb")
            package=_str(raw.get("package"),"Debian package name",DEB_PACKAGE,100)
            _require(package not in deb_packages,"Duplicate Debian package")
            deb_packages.add(package)
            dv = _str(raw.get("version"),"Debian package version",VERSION,80)
            da = raw.get("architecture")
            _require(isinstance(da,str) and da in {architecture,"all"},"Debian package architecture conflicts with target")
            entry.update(package=package,version=dv,architecture=da)
        else:
            _require(filename.lower().endswith(ARCHIVE_SUFFIX),"Application bundle must be TAR or ZIP")
        normalized.append(entry)
    _require(kind=="debian" or len(normalized)==1,"Application bundle must contain one archive")
    _require(kind=="debian" or component=="nexa_application","Only Nexa application archives may be staged")
    if component=="tailscale":
        _require(kind=="debian" and "tailscale" in deb_packages and "tailscaled.service" in services,
                 "Tailscale requires the reviewed tailscale package and tailscaled.service")
    if component=="zerotier":
        _require(kind=="debian" and "zerotier-one" in deb_packages and "zerotier-one.service" in services,
                 "ZeroTier requires reviewed zerotier-one and zerotier-one.service")
    output={"schema_version":1,"id":mid,"name":name,"version":version,"kind":kind,"component":component,
            "architecture":architecture,"os_id":os_id,"os_versions":versions,
            "artifacts":normalized,"services":services}
    if "description" in manifest:
        output["description"] = _str(manifest["description"],"description",limit=1200)
    if "entrypoint" in manifest:
        _require(kind=="application_bundle","Only an application bundle has a recorded entrypoint")
        value = _str(manifest["entrypoint"],"entrypoint",limit=300)
        safe = _member_name(value)
        _require(safe == value and bool(safe),"Entrypoint must be a canonical relative file path")
        output["entrypoint"]=safe
    if "entrypoint_sha256" in manifest:
        _require("entrypoint" in output,"Entrypoint hash requires an entrypoint")
        output["entrypoint_sha256"] = _str(manifest["entrypoint_sha256"],"entrypoint SHA-256",HEX,64)
    if "installer" in manifest:
        _require(kind=="application_bundle" and isinstance(manifest["installer"],str) and manifest["installer"] in {"stage_only","managed_594"},
                 "Unknown application installer contract")
        output["installer"] = manifest["installer"]
        if output["installer"]=="managed_594":
            _require(version=="5.9.4" and output.get("entrypoint_sha256")==MANAGED_594_WRAPPER_SHA
                     and output.get("entrypoint","").split("/")[-2:]==["deploy","upgrade-v5.9.4.sh"]
                     and len(output["entrypoint"].split("/")) in {2,3},
                     "Managed upgrade requires reviewed 5.9.4 wrapper entrypoint and checksum")
    return output


def _read_hash(stream, destination, size_limit, expected_sha=None):
    h = hashlib.sha256(); count=0
    while True:
        chunk=stream.read(1024*1024)
        if not chunk:
            break
        count+=len(chunk)
        _require(count<=size_limit,"Artifact exceeds manifest byte size")
        h.update(chunk)
        if destination is not None:
            destination.write(chunk)
    if expected_sha is not None:
        _require(count==size_limit and h.hexdigest()==expected_sha,"Artifact size or SHA-256 mismatch")
    return h.hexdigest(),count


def _validate_archive(path, manifest):
    seen=set(); regular=set(); uncompressed=0; count=0; wanted=manifest.get("entrypoint")
    expected=manifest.get("entrypoint_sha256")
    required_hashes = {wanted: expected} if wanted and expected else {}
    if manifest.get("installer")=="managed_594":
        implementation=wanted.rsplit("/",1)[0]+"/upgrade-v5.9.4.py"
        required_hashes[implementation]=MANAGED_594_IMPL_SHA
    verified_hashes=set()
    def check(name,size,is_regular,mode):
        nonlocal count,uncompressed
        normalized=_member_name(name)
        count+=1
        _require(count<=MAX_MEMBERS,"Archive exceeds member-count limit")
        if not normalized:
            _require(not is_regular,"Invalid archive root object")
            return normalized
        _require(normalized not in seen,"Archive contains duplicate member paths")
        seen.add(normalized)
        _require(not mode & (stat.S_ISUID|stat.S_ISGID|stat.S_ISVTX),"Archive contains privileged mode bits")
        if is_regular:
            _require(type(size) is int and 0<=size<=MAX_FILE,"Archive member exceeds size limit")
            uncompressed+=size
            _require(uncompressed<=MAX_EXTRACTED,"Archive exceeds expanded-size limit")
            regular.add(normalized)
        return normalized
    try:
        if path.name.lower().endswith(".zip"):
            with zipfile.ZipFile(path) as archive:
                for item in archive.infolist():
                    mode=(item.external_attr>>16)&0xFFFF
                    _require(not (item.flag_bits&1),"Encrypted ZIP member not permitted")
                    _require(stat.S_IFMT(mode) in {0,stat.S_IFREG,stat.S_IFDIR},"ZIP symlinks or special objects prohibited")
                    is_file=not item.is_dir()
                    normalized=check(item.filename,item.file_size,is_file,mode)
                    if normalized in required_hashes and is_file:
                        with archive.open(item) as source:
                            _read_hash(source,None,item.file_size,required_hashes[normalized])
                        verified_hashes.add(normalized)
        else:
            with tarfile.open(path,"r:*") as archive:
                for item in archive:
                    _require(item.isdir() or item.isfile(),"Archive links and special objects prohibited")
                    _require(not getattr(item,"sparse",None),"Sparse archive object prohibited")
                    normalized=check(item.name,item.size,item.isfile(),item.mode)
                    if normalized in required_hashes and item.isfile():
                        with archive.extractfile(item) as source:
                            _read_hash(source,None,item.size,required_hashes[normalized])
                        verified_hashes.add(normalized)
        _require(bool(regular),"Archive contains no regular files")
        for path_name in seen:
            parts=path_name.split("/")
            _require(not any("/".join(parts[:i]) in regular for i in range(1,len(parts))),"Archive has a file/directory path conflict")
        if wanted:
            _require(wanted in regular,"Manifest entrypoint not found in archive")
        _require(set(required_hashes)==verified_hashes,"Reviewed installer files not verified in archive")
    except (tarfile.TarError,zipfile.BadZipFile, EOFError, OSError, RuntimeError) as exc:
        if isinstance(exc,PackageError):
            raise
        raise PackageError("Invalid or corrupt application archive") from exc


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class PackageRecord:
    manifest: dict
    directory: Path

    @property
    def id(self): return self.manifest["id"]

    @property
    def kind(self): return self.manifest["kind"]

    def as_dict(self):
        return json.loads(json.dumps(self.manifest))


def verify_signature(manifest,signature):
    """Ed25519 over normalized, sorted, compact UTF-8 manifest JSON."""
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        if not isinstance(signature,dict) or set(signature)!={"key_id","signature"}:raise ValueError()
        keys=json.loads(os.environ.get("NEXA_QA_TRUSTED_KEYS","{}"))
        key=Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[signature["key_id"]],validate=True))
        key.verify(base64.b64decode(signature["signature"],validate=True),json.dumps(validate_manifest(manifest),sort_keys=True,separators=(",",":"),ensure_ascii=False).encode("utf-8"))
    except Exception:raise PackageError("Package signature is missing, invalid, or not trusted") from None
    return True

def require_signed(record):
    try:
        path=record.directory/"signature.json"
        if path.is_symlink() or path.stat().st_size>8192:raise ValueError()
        signature=json.loads(path.read_text(encoding="utf-8"))
    except Exception:raise PackageError("Signed manifest required for advanced deployment") from None
    return verify_signature(record.manifest,signature)

class PackageCatalog:
    """Immutable local packages imported from a confined inbox or pinned HTTPS."""
    def __init__(self,root:Path, *, inbox:Path|None=None, approved_download_hosts=()):
        self.root = Path(root).resolve()
        self.inbox = Path(inbox or self.root.parent/"package-inbox").resolve()
        self.root.mkdir(parents=True,exist_ok=True)
        self.inbox.mkdir(parents=True,exist_ok=True)
        self.approved_download_hosts = {str(host).lower().strip() for host in approved_download_hosts if str(host).strip()}

    def list(self):
        output=[]
        for directory in sorted(self.root.iterdir()):
            if directory.is_dir() and not directory.is_symlink() and ID.fullmatch(directory.name):
                try:
                    record=self.load(directory.name, verify=False)
                    item=record.as_dict()
                    try:item["signature_verified"]=require_signed(record)
                    except PackageError:item["signature_verified"]=False
                    output.append(item)
                except PackageError:
                    continue
        return output

    def load(self,package_id,*,verify=True):
        pid=_str(package_id,"package ID",ID,80)
        _require(not _reserved_name(pid),"Invalid package ID")
        directory=self.root/pid
        _require(directory.is_dir() and not directory.is_symlink(),"Package not found")
        p=directory/"manifest.json"
        _require(p.is_file() and not p.is_symlink(),"Missing immutable package manifest")
        try:
            _require(p.stat().st_size<=128*1024,"Package manifest exceeds size limit")
            manifest=validate_manifest(json.loads(p.read_text(encoding="utf-8")))
        except (OSError,ValueError,TypeError) as exc:
            raise PackageError("Invalid local package manifest") from exc
        _require(manifest["id"]==pid,"Stored package identity mismatch")
        record=PackageRecord(manifest,directory)
        if verify:
            verify_record(record)
        return record

    def _import(self,manifest,reader,signature=None):
        m=validate_manifest(manifest)
        if signature is not None:verify_signature(m,signature)
        path=self.root/m["id"]
        if path.exists():
            prior=self.load(m["id"])
            _require(prior.manifest==m,"Package ID is immutable; choose a new package ID for different artifacts")
            if signature is not None:require_signed(prior)
            return prior
        stage=Path(tempfile.mkdtemp(prefix=".import-",dir=self.root))
        try:
            for artifact in m["artifacts"]:
                local=stage/artifact["name"]
                with local.open("xb") as destination:
                    reader(artifact,destination)
                    destination.flush()
                    os.fsync(destination.fileno())
                if m["kind"]=="application_bundle":
                    _validate_archive(local,m)
            (stage/"manifest.json").write_text(json.dumps(m,indent=2,sort_keys=True),encoding="utf-8")
            if signature is not None:(stage/"signature.json").write_text(json.dumps(signature),encoding="utf-8")
            try:
                stage.rename(path)
            except OSError as exc:
                # Never overwrite existing or raced catalogue ID.
                if path.exists():
                    prior=self.load(m["id"])
                    _require(prior.manifest==m,"Package ID already exists with different artifacts")
                    if signature is not None:require_signed(prior)
                    return prior
                raise PackageError("Unable to commit immutable package") from exc
            return self.load(m["id"],verify=False)
        finally:
            if stage.exists():
                shutil.rmtree(stage)

    def _confined_source(self,source_dir):
        raw=str(source_dir)
        _require(not ("\\" in raw or ":" in raw), "Source folder must be relative to the trusted package inbox")
        folder=Path(source_dir)
        _require(not folder.is_absolute() and ".." not in folder.parts,"Source folder must be relative to the trusted package inbox")
        # Reject symlink segments including the final source folder.
        current=self.inbox
        for part in folder.parts:
            if part in {".",""}:continue
            current=current/part
            _require(not current.is_symlink(),"Symlink source folders are prohibited")
        final=current.resolve()
        _require(final.is_relative_to(self.inbox) and final.is_dir(),"Source folder is not inside the trusted package inbox")
        return final

    def import_manifest(self,manifest,source_dir=".",signature=None):
        folder=self._confined_source(source_dir)
        def reader(artifact,destination):
            p=folder/artifact["name"]
            _require(p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(folder),"Artifact not found in trusted source folder")
            try:
                fd=os.open(p,os.O_RDONLY|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_BINARY",0))
                with os.fdopen(fd,"rb") as source:
                    _require(stat.S_ISREG(os.fstat(source.fileno()).st_mode),"Artifact must be a regular file")
                    _read_hash(source,destination,artifact["size"],artifact["sha256"])
            except OSError as exc:
                raise PackageError("Unable to read local artifact") from exc
        return self._import(manifest,reader,signature)

    def fetch_manifest(self,manifest,signature=None):
        def reader(artifact,destination):
            url=artifact.get("url")
            _require(isinstance(url,str),"Each fetched artifact requires explicit HTTPS URL")
            parsed=_safe_url(url)
            _require(parsed.hostname.lower() in self.approved_download_hosts,
                     "Artifact host is not in the administrator approved download host list")
            opener=urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=ssl.create_default_context()),
                _NoRedirect(),
            )
            req=urllib.request.Request(url,headers={"Accept-Encoding":"identity","User-Agent":"Nexa-QA-Artifact/1"})
            auth_host=os.getenv("NEXA_QA_PACKAGE_AUTH_HOST","").strip().lower()
            if auth_host and parsed.hostname.lower()==auth_host and parsed.port in (None,443):
                token=os.getenv("NEXA_QA_PACKAGE_TOKEN","")
                _require(bool(token) and signature is not None,"Authenticated downloads require a token and trusted signed manifest")
                req.add_header("Authorization","Bearer "+token)
            try:
                with opener.open(req,timeout=45) as response:
                    _require(response.getcode()==200 and response.geturl()==url,"Redirects and non-200 artifacts prohibited")
                    length=response.headers.get("Content-Length")
                    if length is not None:
                        _require(length.isdecimal() and int(length)==artifact["size"],"Remote byte size differs from manifest")
                    _read_hash(response,destination,artifact["size"],artifact["sha256"])
            except (urllib.error.URLError,OSError,TimeoutError) as exc:
                raise PackageError("Pinned HTTPS download failed; redirects are not permitted") from exc
        return self._import(manifest,reader,signature)


def verify_record(record):
    m=validate_manifest(record.manifest)
    _require(Path(record.directory).is_dir() and not Path(record.directory).is_symlink(),"Invalid local package directory")
    for artifact in m["artifacts"]:
        path=Path(record.directory)/artifact["name"]
        _require(path.is_file() and not path.is_symlink(),"Local artifact missing")
        try:
            with path.open("rb") as source:
                _read_hash(source,None,artifact["size"],artifact["sha256"])
        except OSError as exc:
            raise PackageError("Cannot verify local package artifact") from exc
        if m["kind"]=="application_bundle":
            _validate_archive(path,m)
    return m


def _parse_os_release(text):
    answer={}
    for line in text.splitlines():
        key,sep,value=line.partition("=")
        if sep and key in {"ID","VERSION_ID"}:
            try:
                parts=shlex.split(value)
            except ValueError:
                raise PackageError("Invalid target OS-release response") from None
            _require(len(parts)==1,"Invalid target OS-release field")
            answer[key]=parts[0]
    _require(set(answer)=={"ID","VERSION_ID"},"Target OS/release not verified")
    return answer


def _target_value(info,*names):
    for name in names:
        if info.get(name) not in (None,""):
            return str(info[name])
    return ""


def _q(value): return shlex.quote(str(value))


def _run(transport, command, timeout=30):
    out=transport.run(command,timeout=timeout)
    _require(isinstance(out,str),"Unexpected SSH command output")
    return out.strip()


def _stage_path(transport):
    stage=_run(transport,"mktemp -d /var/tmp/nexa-qa-XXXXXXXXXXXX")
    _require(REMOTE_STAGE.fullmatch(stage),"Target returned an invalid unique staging directory")
    _run(transport,"chmod 700 -- "+_q(stage))
    return stage


def _remote_hash(transport,remote,artifact):
    response=_run(transport,"sha256sum -- "+_q(remote),timeout=120)
    digest=response.split(maxsplit=1)[0] if response else ""
    _require(digest==artifact["sha256"],"Controller artifact SHA-256 mismatch")
    size=_run(transport,"stat -c %s -- "+_q(remote))
    _require(size.isdigit() and int(size)==artifact["size"],"Controller artifact size mismatch")


def _managed_identity(transport):
    service="nexa-web.service"
    work=_run(transport,"systemctl show --property=WorkingDirectory --value "+service)
    _require(work in MANAGED_APP_DIRS,"NX400 service is not using a reviewed managed application directory")
    real=_run(transport,"readlink -f -- "+_q(work))
    _require(real==work,"Managed application directory identity differs from reviewed path")
    source=work+"/package.json"
    code="import json,sys; print(json.load(open(sys.argv[1],encoding='utf-8'))['version'])"
    version=_run(transport,"python3 -c "+_q(code)+" "+_q(source))
    state=_run(transport,"systemctl show --property=ActiveState --value "+service)
    _require(state=="active","Managed Nexa application service is not active")
    return {"working_directory":work,"version":version,"service":service,"service_state":state}


def _prepare_managed_594(transport,artifact,manifest,stage):
    # Archive paths and the two executable entry files were validated locally.
    # Target bytes are pinned, then the two entry files are independently
    # hashed again following extraction.
    bundle=stage+"/bundle"
    _run(transport,"mkdir -m 700 -- "+_q(bundle))
    remote=artifact["remote"]
    if artifact["name"].lower().endswith(".zip"):
        _run(transport,"unzip -q "+_q(remote)+" -d "+_q(bundle),timeout=240)
    else:
        _run(transport,"tar --extract --file "+_q(remote)+" --directory "+_q(bundle)+
             " --no-same-owner --no-same-permissions",timeout=240)
    entry=manifest["entrypoint"]
    wrapper=bundle+"/"+entry
    implementation=wrapper.rsplit("/",1)[0]+"/upgrade-v5.9.4.py"
    for target,expected in ((wrapper,MANAGED_594_WRAPPER_SHA),(implementation,MANAGED_594_IMPL_SHA)):
        real=_run(transport,"readlink -f -- "+_q(target))
        _require(real==target,"Extracted managed installer path is not canonical")
        digest=_run(transport,"sha256sum -- "+_q(target),timeout=60).split(maxsplit=1)[0]
        _require(digest==expected,"Extracted managed installer checksum differs from reviewed source")
    relative_parts=entry.split("/")
    root=bundle+("/"+relative_parts[0] if len(relative_parts)==3 else "")
    # The only supported application command is the reviewed 5.9.4 upgrade
    # wrapper. Manifest fields never supply command arguments.
    return "cd "+_q(root)+" && /bin/bash ./deploy/upgrade-v5.9.4.sh"


def install_package(record,transport,target_info:dict,*,progress=None,cancelled=None,stage_only=False,
                    operator_approved=False)->dict:
    """Stage or install one reviewed package using an authenticated SSH transport.

    Cancellation is honored between commands, not by interrupting dpkg. Failed or
    interrupted installations leave the staging path for authorized reconciliation.
    No apt, curl-to-shell, reboot, network enrollment, or arbitrary script invocation.
    """
    stage=None
    result={"package_id":record.id,"component":record.manifest.get("component"),
            "status":"Blocked","staging_path":None,"verified":False,"install_started":False,"evidence":{}}
    install_started=False
    def log(phase,detail):
        if progress:
            progress(phase,detail)
    def check_cancel():
        if cancelled and cancelled():
            raise InstallCancelled("Operator cancellation requested at a safe boundary")
    try:
        _require(operator_approved is True,"Explicit operator approval required for artifact transfer")
        m=verify_record(record)
        _require(isinstance(target_info,dict),"Verified factory target identity required")
        _require(target_info.get("factory_authorized") is True and target_info.get("commissioned") is False,
                 "Target must be explicitly factory-authorized and uncommissioned")
        check_cancel()
        log("preflight","Checking target OS release and Debian architecture")
        target_arch=_run(transport,"dpkg --print-architecture")
        target_os=_parse_os_release(_run(transport,"cat /etc/os-release"))
        declared_arch=_target_value(target_info,"architecture","arch")
        declared_arch=ARCH_ALIASES.get(declared_arch,declared_arch)
        declared_os=_target_value(target_info,"os_id","os")
        declared_version=_target_value(target_info,"os_version","version_id","os_release")
        _require(declared_arch==target_arch and declared_os==target_os["ID"] and declared_version==target_os["VERSION_ID"],
                 "Connected target differs from registered hardware identity")
        _require(target_arch==m["architecture"] and target_os["ID"]==m["os_id"]
                 and target_os["VERSION_ID"] in m["os_versions"],"Manifest OS or architecture does not match connected target")
        result["evidence"]["target"]={"architecture":target_arch,"os_id":target_os["ID"],"os_version":target_os["VERSION_ID"]}
        check_cancel()
        stage=_stage_path(transport)
        result["staging_path"]=stage
        artifacts=[]
        for artifact in m["artifacts"]:
            check_cancel()
            path=Path(record.directory)/artifact["name"]
            remote=f"{stage}/{artifact['name']}"
            log("upload",f"Transferring pinned artifact {artifact['name']}")
            transport.upload(path,remote)
            _remote_hash(transport,remote,artifact)
            artifacts.append(dict(artifact,remote=remote))
        result["evidence"]["artifacts"]=[{k:v for k,v in a.items() if k!="url"} for a in artifacts]
        log("verified","All uploaded artifact SHA-256 hashes and byte sizes match")
        check_cancel()
        if m["kind"]=="application_bundle":
            if stage_only or m.get("installer")!="managed_594":
                result["status"]="Staged"
                result["detail"]="Verified application bundle staged; no installer executed. Fresh installation remains blocked pending a reviewed contract."
                return result
            _require(_run(transport,"id -u")=="0","Root SSH session required for reviewed managed upgrade")
            before=_managed_identity(transport)
            result["evidence"]["before"]=before
            _require(before["version"]=="5.9.3","Managed 5.9.4 upgrade requires active 5.9.3 application")
            check_cancel()
            log("prepare","Extracting validated archive and checking both reviewed installer hashes")
            command=_prepare_managed_594(transport,artifacts[0],m,stage)
            check_cancel()
            log("preview","Executing the reviewed managed upgrade wrapper in preview mode")
            _run(transport,command,timeout=300)
            result["evidence"]["preview_completed"]=True
            check_cancel()
            log("install","Executing the explicitly approved managed 5.9.3 to 5.9.4 upgrade; cancellation deferred")
            install_started=True
            result["install_started"]=True
            _run(transport,command+" --apply --confirm UPGRADE-NEXA-594",timeout=1800)
            after=_managed_identity(transport)
            result["evidence"]["after"]=after
            _require(after["version"]=="5.9.4" and after["working_directory"]==before["working_directory"],
                     "Managed upgrade outcome not independently verified")
            result["status"]="Installed"
            result["verified"]=True
            result["detail"]="Reviewed managed upgrade completed; 5.9.4 version and active nexa-web.service independently verified."
            if cancelled and cancelled():
                result["cancellation_note"]="Cancellation requested during upgrade; transaction completed and evidence collected."
            return result
        log("metadata","Verifying Debian package names, versions and architectures")
        for artifact in artifacts:
            remote=artifact["remote"]
            for field,key in (("Package","package"),("Version","version"),("Architecture","architecture")):
                actual=_run(transport,"dpkg-deb --field "+_q(remote)+" "+field,timeout=90)
                _require(actual==artifact[key],f"Debian artifact metadata mismatch: {field}")
        if stage_only:
            result["status"]="Staged"
            result["detail"]="Debian artifacts uploaded and verified; installation not requested"
            return result
        check_cancel()
        _require(_run(transport,"id -u")=="0","Root SSH session required for approved offline package installation")
        audit=_run(transport,"dpkg --audit",timeout=60)
        _require(not audit.strip(),"Existing package-manager transaction requires reconciliation")
        log("install","Installing reviewed local Debian artifacts; cancellation deferred during dpkg")
        # dpkg performs only a local package transaction; maintainer scripts are
        # privileged and must be reviewed/trusted before operator approval.
        command="DEBIAN_FRONTEND=noninteractive dpkg --install "+" ".join(_q(a["remote"]) for a in artifacts)
        install_started=True
        result["install_started"]=True
        _run(transport,command,timeout=900)
        log("postcheck","Verifying installed versions and service status without enrollment or reboot")
        evidence=[]
        for artifact in artifacts:
            package=artifact["package"]
            actual=_run(transport,"dpkg-query -W -f='${Status}\t${Version}\t${Architecture}\\n' -- "+_q(package),timeout=60)
            # shlex/SSH preserve literal dollar variables inside single quotes.
            parts=actual.split("\t")
            _require(len(parts)==3 and parts[0]=="install ok installed" and parts[1]==artifact["version"]
                     and parts[2]==artifact["architecture"],"Installed package status/version differs from manifest")
            evidence.append({"package":package,"version":parts[1],"architecture":parts[2],"status":parts[0]})
        result["evidence"]["installed"]=evidence
        services={}
        for service in m.get("services",[]):
            # systemctl show property returns reliably even for inactive services.
            state=_run(transport,"systemctl show --property=ActiveState --value -- "+_q(service),timeout=30)
            services[service]=state
        result["evidence"]["services"]=services
        _require(not _run(transport,"dpkg --audit",timeout=60).strip(),"Package transaction remains incomplete")
        if any(state!="active" for state in services.values()):
            result["status"]="Needs review"
            result["detail"]="Packages installed at expected versions; one or more required services are not active. No automatic enrollment or restart."
        else:
            result["status"]="Installed"
            result["verified"]=True
            result["detail"]="Offline package transaction, installed versions and required services verified. No enrollment or reboot performed."
        if cancelled and cancelled():
            result["cancellation_note"]="Cancellation was requested during the package transaction; the command completed and evidence was collected."
        return result
    except InstallCancelled:
        result["status"]="Cancelled"
        result["detail"]="Cancelled at a safe checkpoint; staged artifacts (if any) retained for operator review."
        return result
    except PackageError as exc:
        result["status"]="Needs review" if install_started else "Blocked"
        result["detail"]=str(exc)
        return result
    except Exception:
        result["status"]="Needs review" if install_started else "Failed"
        result["detail"]=("SSH/package transaction interrupted; current target package state is uncertain. "
                          "Reconcile manually before retry." if install_started else
                          "SSH transfer or target preflight failed; no installer was started.")
        return result

def already_installed(record,t):
    """Re-verify a prior install checkpoint, never trust its journal alone."""
    try:
        m=verify_record(record)
        if m["kind"]=="application_bundle":
            if m.get("installer")!="managed_594" or _managed_identity(t)["version"]!=m["version"]:return False
        else:
            for a in m["artifacts"]:
                actual=_run(t,"dpkg-query -W -f='${Status}\t${Version}\t${Architecture}\\n' -- "+_q(a["package"]))
                if actual.split("\t")!=["install ok installed",a["version"],a["architecture"]]:return False
        return not _run(t,"dpkg --audit").strip() and all(_run(t,"systemctl show --property=ActiveState --value -- "+_q(s))=="active" for s in m["services"])
    except Exception:return False
