"""Factory-only SSH inventory and reversible systemd-networkd provisioning.

No credentials are persisted; no discovery scans are performed. Key inspection
is unauthenticated and is NOT trust: an operator must verify the fingerprint
before the authenticated connection. No live NX400 was used to validate this
module. A physical isolated bench/cable and model-specific port mapping remain
required; unfamiliar Linux network managers/topologies are refused.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import time
from typing import Any
import uuid


_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]{43}=?$")
_IFACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}$")
_MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")
_MACHINE_ID = re.compile(r"[0-9a-f]{32}$")
_PRIVATE = tuple(ipaddress.ip_network(x) for x in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))
_TXID = re.compile(r"[a-f0-9]{32}$")
_BASE = "/var/lib/nexa-qa"
_FILE_PREFIX = "00-000-nexa-qa-"
_BRIDGE = "br-qa"
_MAX_OUTPUT = 4 * 1024 * 1024
_DIGEST_COMMAND = r"""set -o pipefail
for d in /etc/systemd/network /run/systemd/network /usr/lib/systemd/network /lib/systemd/network; do
 if test -d "$d"; then find "$d" -maxdepth 2 \( -type f -o -type l \) \( -name '*.network' -o -name '*.netdev' -o -name '*.conf' \) -print0; fi
done | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum | cut -d' ' -f1"""


class SSHCommandError(RuntimeError):
    """The exception intentionally excludes the command and remote output."""
    def __init__(self, status: int | None = None):
        self.status = status
        super().__init__("Remote command failed" + (f" (exit {status})" if status is not None else ""))


def validate_target(host: str, *, allow_non_private: bool = False) -> str:
    """Only explicit unicast IPv4 targets. Public addresses need explicit opt-in.

    The caller must require a physical direct-cable/isolated bench attestation
    before opting in to a non-private *factory* address. Never pass arbitrary
    Internet addresses, and never scan a subnet.
    """
    try:
        addr = ipaddress.IPv4Address(str(host))
    except ValueError:
        raise ValueError("Enter an explicit IPv4 address, not a hostname or subnet") from None
    if addr.is_multicast or addr.is_loopback or addr.is_unspecified or addr.is_reserved or addr.is_link_local:
        raise ValueError("This address is not an eligible factory IPv4 target")
    if not any(addr in network for network in _PRIVATE) and not allow_non_private:
        raise ValueError("Non-private factory address requires direct-cable confirmation and explicit opt-in")
    return str(addr)


def _validate_port(port: int) -> int:
    if isinstance(port,bool) or not isinstance(port,int) or not 1<=port<=65535:
        raise ValueError("Invalid SSH port")
    return port


def _fingerprint(key: Any) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")


def normalize_fingerprint(value: str) -> str:
    if not isinstance(value,str) or not _FINGERPRINT.fullmatch(value.strip()):
        raise ValueError("An explicitly verified SHA256 SSH host-key fingerprint is required")
    return value.strip().rstrip("=")


def _new_session(host: str,port: int,timeout: float):
    try:
        import paramiko
    except ImportError as exc:
        raise RuntimeError("SSH provisioning requires a compatible Paramiko installation") from exc
    raw = None
    transport = None
    try:
        raw=socket.create_connection((host,port),timeout=timeout)
        transport=paramiko.Transport(raw)
        transport.banner_timeout=timeout
        transport.auth_timeout=timeout
        transport.start_client(timeout=timeout)
        key=transport.get_remote_server_key()
        return transport, key
    except Exception as exc:
        if transport is not None: transport.close()
        elif raw is not None: raw.close()
        raise RuntimeError("Unable to establish the SSH transport or inspect its key") from None


def inspect_host_key(host: str,port: int=22,timeout: float=5,*,allow_non_private: bool=False) -> dict:
    host=validate_target(host,allow_non_private=allow_non_private);port=_validate_port(port)
    t,key=_new_session(host,port,timeout)
    try:
        return {"host":host,"port":port,"algorithm":key.get_name(),"fingerprint":_fingerprint(key),
                "authenticated":False,"warning":"Unverified key. Confirm through an independent trusted channel."}
    finally:t.close()


class SSHTransport:
    """Synchronous password-authenticated transport with pre-auth key pinning."""
    def __init__(self,host,port,username,fingerprint,session):
        self.host=host;self.port=port;self.username=username
        self.fingerprint=fingerprint;self._session=session

    @classmethod
    def connect(cls,host:str,username:str,password:str,fingerprint:str,port:int=22,
                timeout:float=8,*,allow_non_private:bool=False) -> "SSHTransport":
        host=validate_target(host,allow_non_private=allow_non_private);port=_validate_port(port)
        fingerprint=normalize_fingerprint(fingerprint)
        if not isinstance(username,str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}",username):
            raise ValueError("Invalid SSH username")
        if not isinstance(password,str) or not password or len(password)>4096:
            raise ValueError("Enter an SSH password")
        session,key=_new_session(host,port,timeout)
        try:
            if _fingerprint(key) != fingerprint:
                raise ValueError("SSH host-key mismatch; no credentials sent")
            try:
                session.auth_password(username,password,fallback=False)
            except Exception:
                raise RuntimeError("SSH password authentication failed") from None
            if not session.is_authenticated():
                raise RuntimeError("SSH authentication did not complete")
            return cls(host,port,username,fingerprint,session)
        except Exception:
            session.close()
            raise

    def run(self,command:str,timeout:float=30) -> str:
        return self._exec(command,None,timeout)

    def run_stdin(self,command:str,input:str|bytes,timeout:float=30) -> str:
        return self._exec(command,input.encode() if isinstance(input,str) else input,timeout)

    def _exec(self,command,stdin,timeout):
        if not isinstance(command,str) or not command or "\0" in command or not 0<timeout<=1800:
            raise ValueError("Invalid remote execution request")
        if stdin is not None and len(stdin)>8*1024*1024:
            raise ValueError("Remote input is too large")
        channel=None
        try:
            channel=self._session.open_session(timeout=timeout)
            channel.settimeout(min(timeout,10));channel.exec_command(command)
            if stdin is not None:channel.sendall(stdin)
            channel.shutdown_write()
            stdout=bytearray();drained=0;deadline=time.monotonic()+timeout
            while True:
                if channel.recv_ready():stdout.extend(channel.recv(65536))
                if channel.recv_stderr_ready():drained+=len(channel.recv_stderr(65536))
                if len(stdout)+drained>_MAX_OUTPUT:raise SSHCommandError()
                if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():break
                if time.monotonic()>=deadline:raise SSHCommandError()
                time.sleep(.015)
            status=channel.recv_exit_status()
            if status:raise SSHCommandError(status)
            return stdout.decode("utf-8","replace")
        except SSHCommandError:raise
        except Exception:
            raise SSHCommandError() from None
        finally:
            if channel is not None:channel.close()

    def upload(self,local_path:str|Path,remote_path:str) -> None:
        if not str(remote_path).startswith("/") or "\0" in str(remote_path):
            raise ValueError("Absolute remote upload path required")
        try:
            import paramiko
            sftp=paramiko.SFTPClient.from_transport(self._session)
            try:
                sftp.put(str(local_path),remote_path,confirm=True)
            finally:sftp.close()
        except Exception:raise RuntimeError("SFTP upload failed") from None

    def close(self):
        self._session.close()


def _read_json(transport,command):
    out=transport.run(command)
    try:return json.loads(out)
    except ValueError:raise RuntimeError("Required remote inventory did not return valid JSON") from None


def _optional(transport,command):
    try:return transport.run(command).strip()
    except SSHCommandError:return ""


def _os_release(raw):
    out={}
    for line in raw.splitlines():
        if "=" not in line or line.startswith("#"):continue
        name,value=line.split("=",1)
        if re.fullmatch("[A-Z0-9_]+",name):
            try: parsed=shlex.split(value)
            except ValueError:continue
            out[name]=parsed[0] if parsed else ""
    return out


def parse_networkctl(raw:str)->dict:
    out={}
    for line in raw.splitlines():
        if ":" not in line:continue
        name,val=line.strip().split(":",1)
        if name in ("State","Network File","Link File","Type","Driver"):
            out[name]=val.strip()
    return out


def _path_is_network_file(path: str)->bool:
    return bool(re.fullmatch(r"/(?:etc|run|usr/lib|lib)/systemd/network/[A-Za-z0-9_.-]+\.network",path))


def _non_loopback_address(addresses):
    return any(a.get("family")=="inet" or (a.get("family")=="inet6" and a.get("scope") not in ("link","host"))
               for a in addresses)


def _identity(machine_id:str,serials:dict,interfaces:list)->str:
    identity={"machine_id":machine_id,"serials":serials,
              "hardware_macs":sorted({i["mac"] for i in interfaces if i.get("physical") and i.get("mac")})}
    return hashlib.sha256(json.dumps(identity,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def inventory(transport) -> dict:
    """Read-only exact target inventory. Unsupported/malformed mandatory output fails closed."""
    root=transport.run("id -u").strip()=="0"
    os_release=_os_release(transport.run("cat /etc/os-release"))
    machine_id=transport.run("cat /etc/machine-id").strip().lower()
    if not _MACHINE_ID.fullmatch(machine_id):raise RuntimeError("Remote machine identity is missing or invalid")
    hostname=transport.run("hostname").strip()
    serials={}
    for name,path in (("dmi","/sys/class/dmi/id/product_serial"),("device_tree","/sys/firmware/devicetree/base/serial-number"),
                      ("proc_device_tree","/proc/device-tree/serial-number")):
        value=_optional(transport,f"if test -r {path}; then tr -d '\\000\\r\\n' < {path}; fi")
        if value and value.lower() not in {"none","unknown","default string","to be filled by o.e.m.","not specified"}:
            serials[name]=value[:256]
    links=_read_json(transport,"ip -j -details link show")
    addr=_read_json(transport,"ip -j addr show")
    routes=_read_json(transport,"ip -j -4 route show table all")
    routes6=_read_json(transport,"ip -j -6 route show table all")
    for rows in (links,addr,routes,routes6):
        if not isinstance(rows,list) or any(not isinstance(r,dict) for r in rows):
            raise RuntimeError("Required remote network inventory is incomplete")
    if not links or not addr:raise RuntimeError("Required remote link/address inventory is empty")
    byaddr={a.get("ifname"):a for a in addr}
    ifindex={x.get("ifindex"):x.get("ifname") for x in links}
    interfaces=[]
    for link in links:
        name=link.get("ifname")
        if not isinstance(name,str) or not _IFACE.fullmatch(name):continue
        q=shlex.quote(name)
        raw=transport.run(f"if test -e /sys/class/net/{q}/device; then printf 'physical\\n'; fi; "
                          f"if test -e /sys/class/net/{q}/wireless || test -e /sys/class/net/{q}/phy80211; then printf 'wireless\\n'; fi; "
                          f"cat /sys/class/net/{q}/type").strip().splitlines()
        physical="physical" in raw;wifi="wireless" in raw
        ethernet=physical and not wifi and raw[-1:] == ["1"] and link.get("link_type")=="ether"
        master=link.get("master")
        if isinstance(master,int):master=ifindex.get(master) or f"unknown:{master}"
        status=parse_networkctl(_optional(transport,f"networkctl --no-pager status {q}"))
        addresses=byaddr.get(name,{}).get("addr_info",[])
        if not isinstance(addresses,list):raise RuntimeError("Malformed interface addresses")
        mac=str(link.get("address","")).lower()
        interfaces.append({"name":name,"mac":mac if _MAC.fullmatch(mac) else "",
                           "physical":physical,"ethernet":ethernet,"wireless":wifi,
                           "kind":link.get("linkinfo",{}).get("info_kind") or link.get("link_type"),
                           "master":master,"state":link.get("operstate","UNKNOWN"),
                           "network_file":status.get("Network File",""),
                           "network_state":status.get("State",""),
                           "addresses":addresses})
    manager_states={}
    for service in ("systemd-networkd.service","NetworkManager.service","networking.service",
                    "connman.service","wicd.service","dhcpcd.service"):
        manager_states[service]=transport.run(f"systemctl is-active {service} 2>/dev/null || true").strip()
    others=[name for name,state in manager_states.items()
            if name!="systemd-networkd.service" and state not in ("inactive","failed","unknown")]
    manager="systemd-networkd" if manager_states["systemd-networkd.service"]=="active" and not others else "unknown"
    rollback_supported=transport.run("command -v systemd-run >/dev/null && command -v flock >/dev/null && command -v networkctl >/dev/null && printf yes || printf no").strip()=="yes"
    network_files=transport.run("for d in /etc/systemd/network /run/systemd/network /usr/lib/systemd/network /lib/systemd/network; do if test -d \"$d\"; then find \"$d\" -maxdepth 1 -name '*.network' -printf '%f\\n'; fi; done | LC_ALL=C sort -u").splitlines()
    config_digest=transport.run("bash -c "+shlex.quote(_DIGEST_COMMAND)).strip()
    if not re.fullmatch(r"[0-9a-f]{64}",config_digest):raise RuntimeError("Network configuration inventory is incomplete")
    disks=_read_json(transport,"lsblk -J -b -o NAME,TYPE,SIZE,FSTYPE,MOUNTPOINT,SERIAL,MODEL")
    filesystems=_optional(transport,"df -P")
    ssh_conn=_optional(transport,"printf '%s' \"$SSH_CONNECTION\"").split()
    host_ip=ssh_conn[2] if len(ssh_conn)==4 else None
    architecture=_optional(transport,"dpkg --print-architecture")
    kernel=_optional(transport,"uname -r")
    cpu={};memory={}
    try:
        cpu_info=json.loads(_optional(transport,"lscpu -J") or "{}")
        fields={"Architecture:","CPU(s):","Model name:","Core(s) per socket:","Socket(s):"}
        cpu={r["field"].rstrip(":"):str(r.get("data",""))[:100] for r in cpu_info.get("lscpu",[]) if isinstance(r,dict) and r.get("field") in fields}
    except (ValueError,TypeError,AttributeError):pass
    mem=_optional(transport,"grep '^MemTotal:' /proc/meminfo").split()
    if len(mem)>=3 and mem[1].isdigit() and mem[2]=="kB":memory={"total_bytes":int(mem[1])*1024}

    # Explicitly expose observed systemd state, never infer unknown service names.
    service_rows=[]
    for line in _optional(transport,"systemctl list-units --type=service --all --no-pager --no-legend --plain").splitlines():
        fields=line.split(None,4)
        if len(fields)>=4 and any(x in fields[0].lower() for x in ("nexa","tailscale","zerotier","networkd","modemmanager","ssh")):
            service_rows.append({"unit":fields[0],"load":fields[1],"active":fields[2],"sub":fields[3]})
    vpn={}
    ts=_optional(transport,"if command -v tailscale >/dev/null; then tailscale status --json 2>/dev/null || true; fi")
    if ts:
        try:
            parsed=json.loads(ts)
            vpn["tailscale"]={"backend_state":parsed.get("BackendState","unknown"),
                              "addresses":parsed.get("Self",{}).get("TailscaleIPs",[]) if isinstance(parsed.get("Self"),dict) else []}
        except (ValueError,TypeError,AttributeError):vpn["tailscale"]={"backend_state":"unverified"}
    zt=_optional(transport,"if command -v zerotier-cli >/dev/null; then zerotier-cli info 2>/dev/null || true; fi")
    if zt:
        fields=zt.split()
        vpn["zerotier"]={"state":fields[-1] if len(fields)>=5 and fields[-1] in ("ONLINE","OFFLINE","TUNNELED") else "unverified"}
    return {"host":transport.host,"port":transport.port,"fingerprint":transport.fingerprint,
            "hostname":hostname,"root":root,"os":os_release,"machine_id":machine_id,
            "serials":serials,"serial":next(iter(serials.values()),None),
            "interfaces":interfaces,"routes":routes,"routes6":routes6,"manager":manager,
            "manager_states":manager_states,"network_files":network_files,
            "config_digest":config_digest,"rollback_supported":rollback_supported,
            "disks":disks,"filesystems":filesystems,"ssh_server_ip":host_ip,
            "architecture":architecture,"kernel":kernel,"cpu":cpu,"memory":memory,"services":service_rows,"vpn_status":vpn,
            "inventory_complete":True,"identity":_identity(machine_id,serials,interfaces)}


def _service_cidr(value):
    try:addr=ipaddress.IPv4Interface(value)
    except ValueError:raise ValueError("Invalid service IPv4 CIDR") from None
    if addr.network.prefixlen!=24 or not any(addr.ip in r for r in _PRIVATE) or addr.ip in (addr.network.network_address,addr.network.broadcast_address):
        raise ValueError("Service address must be a usable private /24 host address")
    return addr


def _iface_name(value):
    if not isinstance(value,str) or not _IFACE.fullmatch(value):raise ValueError("Invalid exact Linux interface name")
    return value


def _ensure_inventory(inv):
    if not inv.get("inventory_complete") or not inv.get("root"):
        raise ValueError("Complete authenticated root inventory required")
    if inv.get("os",{}).get("ID") not in ("ubuntu","debian"):
        raise ValueError("Only proven Ubuntu/Debian networkd layouts are supported")
    if inv.get("manager")!="systemd-networkd" or not inv.get("rollback_supported"):
        raise ValueError("Verified systemd-networkd, systemd-run and flock are required; other managers are unsupported")
    if not isinstance(inv.get("routes"),list) or not isinstance(inv.get("routes6"),list) or not isinstance(inv.get("interfaces"),list):
        raise ValueError("Complete interface and route inventory required")
    if not _MACHINE_ID.fullmatch(str(inv.get("machine_id",""))) or not inv.get("identity") or not re.fullmatch(r"[0-9a-f]{64}",str(inv.get("config_digest",""))):
        raise ValueError("Verified machine identity and configuration hash required")
    normalize_fingerprint(inv.get("fingerprint",""))
    if not isinstance(inv.get("network_files"),list) or inv.get("ssh_server_ip")!=inv.get("host"):
        raise ValueError("Direct SSH destination or network-file inventory is not verified")


def create_network_plan(inv:dict,service_iface:str,bridge_ifaces=(),service_cidr:str="10.250.250.1/24",rollback_seconds:int=180) -> dict:
    _ensure_inventory(inv)
    service_iface=_iface_name(service_iface);bridge_ifaces=[_iface_name(x) for x in bridge_ifaces]
    if len(bridge_ifaces)>3 or len(set([service_iface]+bridge_ifaces))!=len(bridge_ifaces)+1:
        raise ValueError("Choose one service interface and up to three distinct bridge ports")
    if isinstance(rollback_seconds,bool) or not isinstance(rollback_seconds,int) or not 90<=rollback_seconds<=600:
        raise ValueError("Rollback window must be 90–600 seconds")
    cidr=_service_cidr(service_cidr)
    names=[service_iface]+bridge_ifaces
    byname={row["name"]:row for row in inv["interfaces"]}
    if len(byname)!=len(inv["interfaces"]):raise ValueError("Ambiguous interface inventory")
    if bridge_ifaces and _BRIDGE in byname:raise ValueError("Existing bridge collision; no bridge may be reused automatically")
    selected={}
    for name in names:
        row=byname.get(name,{})
        if not row.get("physical") or not row.get("ethernet") or row.get("wireless") or not _MAC.fullmatch(str(row.get("mac",""))):
            raise ValueError(f"Interface {name} is not a verified physical Ethernet port")
        if row.get("master") or row.get("kind") not in (None,"ether"):
            raise ValueError(f"Interface {name} has an existing bridge/bond/VLAN or unknown topology; reconcile manually")
        file=row.get("network_file","")
        has_routes=any(r.get("dev")==name for r in inv["routes"]+inv["routes6"])
        if not _path_is_network_file(file):
            # Unused physical ports are eligible only if explicitly reported as
            # unmanaged and have no routed address or route. Unknown isn't unused.
            if "unmanaged" not in row.get("network_state","") or _non_loopback_address(row.get("addresses",[])) or has_routes:
                raise ValueError(f"Interface {name} is not proven networkd-managed or safely unused")
        elif os.path.basename(file)<=_FILE_PREFIX:
            raise ValueError(f"Interface {name} has a higher-priority networkd profile")
        selected[name]={"mac":row["mac"],"network_file":file,"addresses":row.get("addresses",[])}
    if len({r["mac"] for r in selected.values()})!=len(selected):
        raise ValueError("Selected physical ports have duplicate MAC addresses")
    for row in inv["interfaces"]:
        if row["name"] in names:continue
        for address in row.get("addresses",[]):
            if address.get("family")=="inet" and address.get("local"):
                try: subnet=ipaddress.IPv4Interface(f"{address['local']}/{address['prefixlen']}").network
                except (ValueError,KeyError):raise ValueError("Unrecognized IPv4 inventory")
                if cidr.network.overlaps(subnet) and row["name"]!="lo":
                    raise ValueError(f"Service subnet overlaps retained interface {row['name']}")
    for route in inv["routes"]:
        if not isinstance(route,dict) or route.get("nexthops") or route.get("nhid"):
            raise ValueError("Complex or unknown routing requires manual reconciliation")
        dev=route.get("dev")
        dst=route.get("dst","default")
        if not isinstance(dst,str):raise ValueError("Unrecognized IPv4 route inventory")
        if dst=="default" or dev in names or route.get("table")=="local":continue
        try:subnet=ipaddress.IPv4Network(dst,strict=False)
        except ValueError:raise ValueError("Unrecognized IPv4 route inventory")
        if cidr.network.overlaps(subnet):
            raise ValueError("Service subnet overlaps retained route")
    # Fail closed if a higher-priority file could win over our exact matches.
    # Unrelated generic early files are deliberately not parsed/guessed.
    if any(name < _FILE_PREFIX for name in inv.get("network_files",[])):
        raise ValueError("Earlier networkd match file found; cannot prove precedence safely")
    if any(name.startswith(_FILE_PREFIX) for name in inv.get("network_files",[])):
        raise ValueError("Existing Nexa network profile found; reconcile or roll back previous setup")
    warnings=["Perform only on an isolated factory bench; this changes connectivity.",
              "The service interface will be static without a default gateway; verify exact physical port and cable.",
              "No DHCP server is configured. A detached rollback timer and boot recovery service remove only transaction-created network files."]
    if bridge_ifaces:
        warnings.append("Bridge ports must be cabled to an isolated segment without loops; bridge uses upstream DHCP-provided gateway and DNS; connect only one upstream path and avoid loops (STP enabled). Lease must not overlap the service subnet.")
    if any(r.get("dst","default")=="default" and r.get("dev") in names for r in inv["routes"]):
        warnings.append("An existing default route on a selected port will be intentionally replaced; expect SSH disconnection.")
    plan={"service_iface":service_iface,"bridge_ifaces":bridge_ifaces,"bridge_name":_BRIDGE if bridge_ifaces else None,
          "service_cidr":str(cidr),"service_ip":str(cidr.ip),"rollback_seconds":rollback_seconds,
          "host":inv["host"],"port":inv["port"],"fingerprint":normalize_fingerprint(inv["fingerprint"]),
          "machine_id":inv["machine_id"],"identity":inv["identity"],"config_digest":inv["config_digest"],
          "selected":selected,"before_routes":inv["routes"],"before_routes6":inv["routes6"],
          "confirmation_required":True,"warnings":warnings}
    plan["files_preview"]=_network_files(plan,"<transaction>")
    return plan


def _network_files(plan,txid):
    base=_FILE_PREFIX+txid
    def match(name):
        return f"[Match]\nName={name}\nMACAddress={plan['selected'][name]['mac']}\nType=ether\n\n"
    # RA/link-local disabled explicitly: only the service IPv4 address.
    out={f"{base}-service.network":match(plan["service_iface"])+
      f"[Network]\nAddress={plan['service_cidr']}\nDHCP=no\nIPv6AcceptRA=no\nLinkLocalAddressing=no\nDHCPServer=no\n"}
    if plan["bridge_ifaces"]:
        out[f"{base}-bridge.netdev"]=f"[NetDev]\nName={_BRIDGE}\nKind=bridge\n\n[Bridge]\nSTP=true\n"
        out[f"{base}-bridge.network"]=f"[Match]\nName={_BRIDGE}\n\n[Network]\nDHCP=ipv4\nIPv6AcceptRA=no\nLinkLocalAddressing=no\nDHCPServer=no\n\n[DHCPv4]\nUseRoutes=true\nUseGateway=true\nUseDNS=true\nRouteMetric=200\n"
        for n,name in enumerate(plan["bridge_ifaces"]):
            out[f"{base}-port-{n}.network"]=match(name)+f"[Network]\nBridge={_BRIDGE}\nDHCP=no\nIPv6AcceptRA=no\nLinkLocalAddressing=no\n"
    return out


def _q(v):return shlex.quote(str(v))


def _verify_identity(inv,plan):
    if inv.get("machine_id")!=plan["machine_id"] or inv.get("identity")!=plan["identity"] or inv.get("fingerprint")!=plan["fingerprint"]:
        raise ValueError("The controller identity or pinned SSH host key changed")
    byname={row["name"]:row for row in inv["interfaces"]}
    for name,selected in plan["selected"].items():
        if byname.get(name,{}).get("mac")!=selected["mac"]:
            raise ValueError("Exact physical interface mapping changed")


def _build_scripts(plan,txid):
    tx=f"{_BASE}/network-transactions/{txid}";marker=f"{_BASE}/network-active"
    unit=f"nexa-qa-net-rollback-{txid}";apply=f"nexa-qa-net-apply-{txid}"
    recover=f"nexa-qa-net-recover-{txid}.service";recover_path=f"/etc/systemd/system/{recover}"
    recovery_unit=f"""[Unit]
Description=Nexa factory network rollback after reboot ({txid})
After=systemd-networkd.service
Wants=systemd-networkd.service
ConditionPathExists={tx}/armed

[Service]
Type=oneshot
TimeoutStartSec=120
ExecStart=/bin/bash {tx}/rollback.sh

[Install]
WantedBy=multi-user.target
"""
    files=_network_files(plan,txid)
    filepaths=[f"/etc/systemd/network/{f}" for f in files]
    head=f"""set -Eeuo pipefail
umask 077
TX={_q(tx)}
MARKER={_q(marker)}
"""
    guard="""exec 9>"$TX/guard"
flock -x 9
test -f "$TX/armed" || exit 0
"""
    manager_guard="""test "$(id -u)" = 0
systemctl is-active --quiet systemd-networkd.service
for SVC in NetworkManager.service networking.service connman.service wicd.service dhcpcd.service; do
 if systemctl is-active --quiet "$SVC"; then exit 1; fi
done
"""
    machine_guard=f"test \"$(cat /etc/machine-id)\" = {_q(plan['machine_id'])}\n"
    identity_guards="".join(f"test \"$(cat /sys/class/net/{_q(n)}/address)\" = {_q(r['mac'])}\n"
                            for n,r in plan["selected"].items())
    # No glob deletion. Rollback only removes unique paths created by this transaction.
    rollback=head+guard+"""test "$(cat "$MARKER/transaction")" = """+_q(txid)+"\n"+machine_guard
    rollback+="".join(f"if test -e {_q(p)}; then cmp -s {_q(p)} \"$TX/files/{os.path.basename(p)}\" || exit 1; rm -- {_q(p)}; fi\n" for p in filepaths)
    rollback+="networkctl reload\n"
    if plan["bridge_ifaces"]:
        allowed="|".join(plan["bridge_ifaces"])
        rollback+=f"""if test -f "$TX/bridge_owned" && ip link show dev {_BRIDGE} >/dev/null 2>&1; then
 for MEMBER in /sys/class/net/{_BRIDGE}/brif/*; do
  test -e "$MEMBER" || continue
  case "$(basename "$MEMBER")" in {allowed}) ;; *) exit 1 ;; esac
 done
 ip link delete dev {_BRIDGE} type bridge
fi
"""
    for name in plan["selected"]:rollback+=f"networkctl reconfigure {_q(name)}\n"
    rollback+=f"""if test -e {_q(recover_path)}; then
 cmp -s {_q(recover_path)} "$TX/recovery.service"
 systemctl disable {_q(recover)}
 rm -- {_q(recover_path)}
 systemctl daemon-reload
fi
touch "$TX/rolled_back"
rm -- "$TX/armed"
rm -- "$MARKER/transaction"
rmdir -- "$MARKER"
"""
    digest_guard=f"CURRENT_DIGEST=$(bash -c {_q(_DIGEST_COMMAND)})\ntest \"$CURRENT_DIGEST\" = {_q(plan['config_digest'])}\n"
    applyscript=head+guard+manager_guard+machine_guard+identity_guards+digest_guard
    applyscript+="".join(f"test ! -e {_q(p)}\n" for p in filepaths)
    if plan["bridge_ifaces"]:applyscript+=f"if ip link show dev {_BRIDGE} >/dev/null 2>&1; then exit 1; fi\n"
    # cp writes only unique files, exclusive checks above; own files prepared
    # before scheduling. Any failure leaves timer armed.
    applyscript+="install -d -m 0755 /etc/systemd/network\n"
    applyscript+="".join(f"install -m 0644 -- \"$TX/files/{f}\" {_q(p)}\n" for f,p in zip(files,filepaths))
    if plan["bridge_ifaces"]:applyscript+='touch "$TX/bridge_owned"\n'
    applyscript+="networkctl reload\n"
    for name in plan["selected"]:applyscript+=f"networkctl reconfigure {_q(name)}\n"
    if plan["bridge_ifaces"]:
        applyscript+=f"for i in $(seq 1 20); do ip link show dev {_BRIDGE} >/dev/null 2>&1 && break; sleep 1; done\nnetworkctl reconfigure {_BRIDGE}\n"
    applyscript+='touch "$TX/applied"\n'
    # Create transaction and backup; timer must be active before detached apply.
    stage=head+manager_guard+machine_guard+identity_guards+digest_guard
    stage+=f"""command -v systemd-run >/dev/null
command -v flock >/dev/null
install -d -m 0700 {_q(_BASE)} {_q(_BASE+'/network-transactions')}
mkdir -m 0700 -- "$MARKER"
mkdir -m 0700 -- "$TX"
printf '%s' {_q(txid)} > "$MARKER/transaction"
mkdir -m 0700 -- "$TX/files"
test ! -e /etc/systemd/network || cp -a -- /etc/systemd/network "$TX/network-backup"
ip -j -details link show > "$TX/links.json"
ip -j addr show > "$TX/addresses.json"
ip -j -4 route show table all > "$TX/routes.json"
ip -j -6 route show table all > "$TX/routes6.json"
"""
    # Single-quoted shell literal prevents expansion and delimiter collisions.
    for name,contents in files.items():stage+=f"printf '%s' {_q(contents)} > \"$TX/files/{name}\"\n"
    stage+=f"printf '%s' {_q(rollback)} > \"$TX/rollback.sh\"\nprintf '%s' {_q(applyscript)} > \"$TX/apply.sh\"\nprintf '%s' {_q(recovery_unit)} > \"$TX/recovery.service\"\n"
    stage+=f"""chmod 0700 "$TX/rollback.sh" "$TX/apply.sh"
test ! -e {_q(recover_path)}
install -m 0644 -- "$TX/recovery.service" {_q(recover_path)}
systemctl daemon-reload
systemctl enable {_q(recover)}
systemctl is-enabled --quiet {_q(recover)}
touch "$TX/armed"
systemd-run --quiet --unit={_q(unit)} --on-active={plan['rollback_seconds']}s --timer-property=AccuracySec=1s /bin/bash "$TX/rollback.sh"
systemctl is-active --quiet {_q(unit+'.timer')}
systemd-run --quiet --no-block --unit={_q(apply)} /bin/bash "$TX/apply.sh"
printf '%s\\n' 'ROLLBACK_ARMED_APPLY_QUEUED'
"""
    return {"stage":stage,"rollback":rollback,"apply":applyscript,
            "unit":unit,"apply_unit":apply,"tx":tx,"files":files,"marker":marker,"recovery_unit":recover,"recovery_path":recover_path}


def stage_network(transport,plan:dict,*,confirmed:bool=False) -> dict:
    if confirmed is not True:raise ValueError("Explicit operator approval required before arming a network change")
    inv=inventory(transport);_verify_identity(inv,plan)
    if inv["host"]!=plan["host"] or inv["port"]!=plan["port"]:
        raise ValueError("Stage on the reviewed original SSH endpoint")
    if inv["config_digest"]!=plan["config_digest"]:
        raise ValueError("Network configuration changed after review; generate a fresh plan")
    # Regenerate all configuration, never trust client-provided script contents.
    fresh=create_network_plan(inv,plan["service_iface"],plan["bridge_ifaces"],plan["service_cidr"],plan["rollback_seconds"])
    if fresh["selected"]!=plan["selected"] or fresh["before_routes"]!=plan["before_routes"] or fresh["before_routes6"]!=plan["before_routes6"]:
        raise ValueError("Live routing or interface state changed after plan review; re-inspect")
    txid=uuid.uuid4().hex;scripts=_build_scripts(fresh,txid)
    # Return the transaction identifier even for SSH interruption so callers can
    # reconcile; do not assume command failure means nothing was changed.
    result={"transaction_id":txid,"service_ip":fresh["service_ip"],"rollback_unit":scripts["unit"],
            "rollback_seconds":fresh["rollback_seconds"],"state":"unknown","identity":fresh["identity"],
            "boot_recovery_unit":scripts["recovery_unit"]}
    try:
        response=transport.run_stdin("bash -s",scripts["stage"],timeout=45)
        if "ROLLBACK_ARMED_APPLY_QUEUED" in response:
            result["state"]="rollback_armed_apply_queued"
    except SSHCommandError:
        result["state"]="unknown"
    return result


def _transaction(plan,transaction):
    txid=transaction.get("transaction_id","")
    if not _TXID.fullmatch(txid) or transaction.get("service_ip")!=plan["service_ip"] or transaction.get("identity")!=plan["identity"]:
        raise ValueError("Transaction does not match the reviewed controller and plan")
    return _build_scripts(plan,txid)


def confirm_network(transport,plan:dict,transaction:dict) -> dict:
    """Commit only after a *fresh* pinned SSH session at the reviewed service IP."""
    scripts=_transaction(plan,transaction)
    if transport.host!=plan["service_ip"] or transport.fingerprint!=plan["fingerprint"]:
        raise ValueError("Re-connect at the new static service IP with the same pinned key")
    inv=inventory(transport);_ensure_inventory(inv);_verify_identity(inv,plan)
    byname={r["name"]:r for r in inv["interfaces"]};service=byname[plan["service_iface"]]
    addr=ipaddress.IPv4Interface(plan["service_cidr"])
    ipv4={(a.get("local"),a.get("prefixlen")) for a in service.get("addresses",[]) if a.get("family")=="inet"}
    if ipv4!={(str(addr.ip),addr.network.prefixlen)} or inv.get("ssh_server_ip")!=plan["service_ip"]:
        raise ValueError("The static service interface and SSH destination are not verified")
    service_file=f"/etc/systemd/network/{_FILE_PREFIX}{transaction['transaction_id']}-service.network"
    if service.get("network_file")!=service_file or service.get("master"):
        raise ValueError("The reviewed service profile is not the active networkd match")
    if any(r.get("dst","default")=="default" and r.get("dev")==plan["service_iface"] for r in inv["routes"]):
        raise ValueError("Unexpected default route on isolated service interface")
    bridge_lease=False;bridge_default_route=False
    if plan["bridge_ifaces"]:
        bridge=byname.get(_BRIDGE,{})
        if bridge.get("kind")!="bridge" or any(byname[n].get("master")!=_BRIDGE for n in plan["bridge_ifaces"]):
            raise ValueError("The intended bridge and its exact member ports are not verified")
        for leased in bridge.get("addresses",[]):
            if leased.get("family")!="inet":continue
            try:leased_subnet=ipaddress.IPv4Interface(f"{leased['local']}/{leased['prefixlen']}").network
            except (KeyError,ValueError):raise ValueError("Unknown bridge IPv4 lease")
            if addr.network.overlaps(leased_subnet):
                raise ValueError("Bridge DHCP lease overlaps the isolated service subnet; leave rollback armed")
            bridge_lease=True
        bridge_default_route=any(r.get("dst","default")=="default" and r.get("dev")==_BRIDGE for r in inv["routes"])
    tx=scripts["tx"];marker=scripts["marker"];unit=scripts["unit"]
    script=f"""set -Eeuo pipefail
TX={_q(tx)}
MARKER={_q(marker)}
exec 9>"$TX/guard"
flock -x 9
test -f "$TX/armed"
test -f "$TX/applied"
test "$(cat "$MARKER/transaction")" = {_q(transaction['transaction_id'])}
systemctl is-active --quiet {_q(unit+'.timer')}
"""
    for filename in scripts["files"]:
        script+=f"cmp -s {_q('/etc/systemd/network/'+filename)} \"$TX/files/{filename}\"\n"
    script+=f"""cmp -s {_q(scripts['recovery_path'])} "$TX/recovery.service"
systemctl is-enabled --quiet {_q(scripts['recovery_unit'])}
# Removing armed is the transaction commit point. A racing timer or boot
# recovery checks armed under the same guard lock and then becomes a no-op.
rm -- "$TX/armed"
touch "$TX/confirmed"
systemctl stop {_q(unit+'.timer')}
systemctl disable {_q(scripts['recovery_unit'])}
rm -- {_q(scripts['recovery_path'])}
systemctl daemon-reload
rm -- "$MARKER/transaction"
rmdir -- "$MARKER"
printf '%s\\n' 'CONFIRMED'
"""
    confirmation=transport.run_stdin("bash -s",script,timeout=30).strip()
    if confirmation!="CONFIRMED":raise RuntimeError("Network commit state is unresolved")
    return {**transaction,"state":"confirmed","verified":True,"bridge_ipv4_lease_observed":bridge_lease,"bridge_default_route_observed":bridge_default_route}


def rollback_network(transport,plan:dict,transaction:dict,*,confirmed:bool=False):
    if not confirmed:raise ValueError("Explicit rollback approval required")
    scripts=_transaction(plan,transaction)
    inv=inventory(transport);_verify_identity(inv,plan)
    if transport.host not in (plan["host"],plan["service_ip"]):raise ValueError("Unexpected rollback endpoint")
    # Detached, since restoring can also disconnect SSH.
    transport.run(f"systemd-run --quiet --no-block --unit={_q('nexa-qa-net-manual-'+transaction['transaction_id'])} /bin/bash {_q(scripts['tx']+'/rollback.sh')}")
    return {**transaction,"state":"rollback_queued","verified":False}


def change_root_password(transport,new_password:str):
    if not isinstance(new_password,str) or not 12<=len(new_password)<=512 or any(c in new_password for c in ("\n","\r","\0",":")):
        raise ValueError("Use a password of 12–512 characters without colon, NUL or line breaks")
    if transport.run("id -u").strip()!="0":raise ValueError("Root authentication is required")
    # Never interpolate a password into shell commands, results, arguments or logs.
    transport.run_stdin("chpasswd",f"root:{new_password}\n",timeout=20)
    return {"changed":True,"reauthentication_required":True}


def set_hostname(transport,hostname:str):
    if not isinstance(hostname,str) or not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?",hostname):
        raise ValueError("Use a valid 1–63 character hostname label")
    hostname=hostname.lower()
    if transport.run("id -u").strip()!="0":raise ValueError("Root authentication is required")
    old=transport.run("hostnamectl --static").strip()
    if old==hostname:return {"hostname":hostname,"previous":old,"changed":False,"verified":True}
    if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?",old):
        raise ValueError("Existing hostname is not safely understood")
    backup=f"{_BASE}/hostname-backups/{uuid.uuid4().hex}"
    script=f"""set -Eeuo pipefail
umask 077
install -d -m 0700 {_q(backup)}
if test -f /etc/hostname; then cp -a -- /etc/hostname {_q(backup+'/hostname')}; fi
if ! hostnamectl set-hostname {_q(hostname)} || test "$(hostnamectl --static)" != {_q(hostname)}; then
 hostnamectl set-hostname {_q(old)}
 exit 1
fi
printf '%s\\n' 'VERIFIED'
"""
    if transport.run_stdin("bash -s",script).strip()!="VERIFIED":
        raise RuntimeError("Hostname change was not verified")
    return {"hostname":hostname,"previous":old,"changed":True,"verified":True,"backup":backup}
