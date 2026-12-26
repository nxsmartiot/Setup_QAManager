"""Advanced factory profile, evidence gates and immutable report projection."""
from __future__ import annotations
import io, json, re, shlex
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .store import now

COMPONENTS=("os_updates","nexa_application","database","mqtt","tailscale","zerotier","device_agent","security")
CHECKS={
 "storage":"Verify existing data filesystem and available capacity",
 "internet":"Verify DHCP uplink and HTTPS internet access",
 "identity_registration":"Verify controller identity registration",
 "license":"Verify centralized license activation",
 "vpn":"Verify selected VPN is enrolled and other VPN inactive",
 "startup":"Verify selected service startup and package health",
 "reboot":"Restart and verify boot identity and service health",
}

class DeploymentProfile(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name:str=Field(default="NX400 factory installation",min_length=1,max_length=80)
    device_id:str=Field(default="",max_length=80)
    release:str=Field(default="",max_length=80)
    mode:str=Field(default="online",pattern="^(online|offline)$")
    vpn:str=Field(default="none",pattern="^(none|tailscale|zerotier)$")
    required_components:list[str]=Field(default_factory=lambda:["os_updates","nexa_application","database","mqtt","device_agent","security"],max_length=7)
    data_min_gib:int=Field(default=1,ge=1,le=1000)
    auto_reconnect:bool=True
    require_registration:bool=True
    require_license:bool=True
    reboot:bool=True
    @field_validator("required_components")
    @classmethod
    def valid_components(cls,v):
        if len(set(v))!=len(v) or any(x not in COMPONENTS for x in v):raise ValueError("Invalid component selection")
        return v
    @field_validator("device_id","release")
    @classmethod
    def safe_label(cls,v):
        if v and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+:-]{0,79}",v):raise ValueError("Use an identifier or version, not free text")
        return v

def steps(profile,records):
    out=[{"id":"storage","label":CHECKS["storage"]},{"id":"internet","label":CHECKS["internet"]}]
    required=set(profile["required_components"])
    if profile["vpn"]!="none":required.add(profile["vpn"])
    for c in COMPONENTS:
        if c in required:out.append({"id":"component:"+c,"label":"Verify "+c.replace("_"," ")})
    for k in ("identity_registration","license","vpn","startup","reboot"):
        out.append({"id":k,"label":CHECKS[k]})
    return out

def package_component_ok(component,profile,records,results):
    selected=[r for r in records if r.manifest["component"]==component]
    if not selected:return False
    if component=="nexa_application" and not any(r.manifest["version"]==profile["release"] for r in selected):return False
    return all(results.get(r.id,{}).get("verified") is True and results[r.id].get("status","").lower()=="installed" for r in selected)

def verify_storage(t,min_gib):
    # Never resize or format a filesystem; a mount must already exist.
    t.run("mountpoint -q /data")
    row=t.run("df -PB1 /data").strip().splitlines()[-1].split()
    if len(row)<6 or row[-1]!="/data" or int(row[3])<min_gib*1024**3:
        raise ValueError("Existing /data mount does not meet configured free-space requirement; storage provisioning requires an approved hardware-specific procedure")
    return "Existing /data mount and minimum free space verified; no partition changes"

def verify_internet(t,net):
    if not net or not net.get("bridge_ifaces"):raise ValueError("Online profile requires a verified DHCP uplink bridge")
    route=json.loads(t.run("ip -4 -j route show default"))
    from .installer_network import _BRIDGE
    if not any(r.get("dev")==_BRIDGE for r in route):raise ValueError("Uplink default route missing. Connect the router cable and retry.")
    # Explicit HTTPS probe; no downloads or execution, interface restricted.
    t.run("curl --fail --silent --show-error --output /dev/null --connect-timeout 8 --max-time 15 --interface "+shlex.quote(_BRIDGE)+" https://www.example.com/")
    return "HTTPS connectivity verified via DHCP uplink"

def verify_startup(t,records):
    if t.run("dpkg --audit").strip():raise ValueError("Package manager audit is not clean")
    services=sorted({s for r in records for s in r.manifest["services"]})
    if not services:raise ValueError("No approved service declarations in selected packages")
    for s in services:
        q=shlex.quote(s)
        if t.run("systemctl show --property=ActiveState --value -- "+q).strip()!="active":raise ValueError("Required service is inactive: "+s)
        if t.run("systemctl is-enabled -- "+q).strip()!="enabled":raise ValueError("Required service is not enabled: "+s)
    return "Package audit and active/enabled services verified ("+str(len(services))+")"

def verify_vpn(t,selected):
    # Never enroll a VPN or overwrite a network identity from guessed tokens.
    for name,unit in (("tailscale","tailscaled.service"),("zerotier","zerotier-one.service")):
        if name!=selected:
            state=t.run("systemctl show --property=ActiveState --value -- "+unit).strip()
            if state in ("active","activating","reloading"):raise ValueError("Unselected VPN service remains active: "+name)
    if selected=="none":return "Both optional VPN services inactive"
    if selected=="tailscale":
        data=json.loads(t.run("tailscale status --json"))
        if data.get("BackendState")!="Running" or not data.get("TailscaleIPs"):raise ValueError("Tailscale enrollment not verified")
    else:
        data=json.loads(t.run("zerotier-cli -j listnetworks"))
        if not any(n.get("status")=="OK" and n.get("assignedAddresses") for n in data):raise ValueError("ZeroTier enrollment not verified")
    return "Selected VPN enrolled; unselected VPN inactive"

def report_data(job):
    # Explicit projection: not the remote configuration, secrets, or raw log response.
    return {"report_type":"Installation report","reference":"INSTALL-"+job["id"],"serial":job["serial"],
      "hostname":job["hostname"],"device_id":job.get("plan",{}).get("deployment",{}).get("device_id",""),
      "state":job["state"],"started_at":job.get("created_at"),"finished_at":job.get("finished_at"),
      "engineer":job.get("created_by"),"service_ip":job.get("service_ip"),"identity":job.get("identity"),
      "software_version":job.get("inventory",{}).get("application_version"),
      "target_release":job.get("plan",{}).get("deployment",{}).get("release",""),
      "steps":[{k:s.get(k) for k in ("label","status","detail","started_at","finished_at")} for s in job["steps"]],
      "attempts":job.get("attempts",[]),"recovery_required":job.get("recovery_required",False),"approval":"Installation complete; QA not approved" if job["state"]=="completed" else "Not eligible for QA handoff"}

def report_pdf(job):
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib import colors
    from xml.sax.saxutils import escape
    data=report_data(job); out=io.BytesIO(); styles=getSampleStyleSheet()
    p=lambda s:Paragraph(escape(str(s or "—")),styles["BodyText"])
    story=[Paragraph("NEXA | Factory installation report",styles["Title"]),p(data["reference"]),Spacer(1,12)]
    for k in ("serial","device_id","hostname","target_release","software_version","state","started_at","finished_at","engineer","approval"):
        story.append(p(k.replace("_"," ").title()+": "+str(data[k] or "—")))
    story.append(Spacer(1,12))
    rows=[[p("Installation check"),p("Result"),p("Evidence")]]+[[p(s["label"]),p(s["status"]),p(s["detail"])] for s in data["steps"]]
    table=Table(rows,colWidths=[150,80,260],repeatRows=1)
    table.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),colors.HexColor("#cde4d9")),("VALIGN",(0,0),(-1,-1),"TOP"),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,colors.HexColor("#f1f5f3")]),("BOTTOMPADDING",(0,0),(-1,-1),7)]))
    story.append(table);SimpleDocTemplate(out).build(story);return out.getvalue()

async def central_check(config,job,operation):
    """Explicit Device Manager contract; success requires separate readback.
    The deployed agent must acknowledge the applied controller-side state.
    """
    from .adapters import ExplicitAdapter, AdapterBlocked
    if not config.get("enabled"):raise ValueError("Device Manager integration is disabled")
    profile=job["plan"]["deployment"]
    payload={"serial":job["serial"],"device_number":profile["device_id"],"installation_id":job["id"],"software_version":profile["release"],"identity":job["identity"]}
    a=ExplicitAdapter(config)
    try:
        if a._endpoint(operation,"POST")[0]!="POST":raise ValueError("Central commissioning mutation must use the reviewed POST contract")
        result=await a._request(operation,payload,default_method="POST",extra_headers={"Idempotency-Key":"nexa-install-"+job["id"]+"-"+operation})
        if result.get("accepted") is not True:raise ValueError("Device Manager did not accept "+operation)
        observed=await a._request(operation+"_status",{"serial":job["serial"],"installation_id":job["id"]},default_method="GET")
        if any(observed.get(k)!=payload[k] for k in ("serial","device_number","installation_id")) or observed.get("controller_acknowledged") is not True:raise ValueError("Independent controller acknowledgment missing for "+operation)
        status="registered" if operation=="identity_registration" else "active"
        if observed.get("status")!=status:raise ValueError("Required central status not verified: "+status)
        return "Device Manager and controller acknowledgment verified: "+status
    except AdapterBlocked as e:
        raise ValueError(str(e)) from None
    finally:await a.close()
