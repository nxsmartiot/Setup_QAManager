"""Explicit Windows bench-interface preparation. No changes to Wi-Fi/default route."""
import ipaddress, json, os, subprocess

def _ps(script):
    if os.name!="nt":raise ValueError("Automatic Ethernet configuration is available only on Windows")
    r=subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command","$ErrorActionPreference='Stop'; "+script],capture_output=True,timeout=40,text=True)
    if r.returncode:raise ValueError("Windows Ethernet command failed. Run as administrator and verify the dedicated adapter.")
    return r.stdout.strip()

def adapters():
    output=_ps("Get-NetAdapter -Physical | Select-Object ifIndex,Name,MacAddress,Status,PhysicalMediaType | ConvertTo-Json -Compress")
    data=json.loads(output or "[]")
    return data if isinstance(data,list) else [data]

def prepare(index,mac,factory,service,confirmed):
    if not confirmed:raise ValueError("Confirm a dedicated, isolated Ethernet adapter and disconnect the controller uplink")
    index=int(index)
    if not 1<=index<=2147483647:raise ValueError("Invalid Ethernet interface")
    n=next((a for a in adapters() if a["ifIndex"]==index and a["MacAddress"].lower()==mac.lower()),None)
    if not n or str(n.get("PhysicalMediaType")) not in ("802.3","14"):raise ValueError("Selected adapter is not a verified physical Ethernet interface")
    f=ipaddress.IPv4Interface(factory+"/24")
    s=ipaddress.IPv4Interface(service)
    if not f.ip.is_private or not s.ip.is_private or f.network.overlaps(s.network):raise ValueError("Factory and service networks must be distinct private IPv4 networks")
    pairs=[]
    for iface in (f,s):
        host=next((h for h in iface.network.hosts() if h!=iface.ip),None)
        if host is None:raise ValueError("No available workstation address in subnet")
        # Prefer .2 on /24, avoid controller address.
        if iface.network.prefixlen==24 and iface.ip!=iface.network.network_address+2:host=iface.network.network_address+2
        pairs.append((str(host),iface.network.prefixlen,str(iface.ip)))
    # Require statically configured, gateway-free adapter. Never disable DHCP or
    # remove another connection. A /32 route disambiguates the factory address.
    check=f"""$i={index}; if ((Get-NetIPInterface -InterfaceIndex $i -AddressFamily IPv4).Dhcp -ne 'Disabled') {{ throw 'DHCP enabled' }}; if (Get-NetRoute -InterfaceIndex $i -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue) {{ throw 'Default route present' }};"""
    _ps(check)
    for addr,prefix,target in pairs:
        _ps(check+f"""
$a=Get-NetIPAddress -AddressFamily IPv4 -IPAddress '{addr}' -ErrorAction SilentlyContinue
if ($a -and (@($a).Count -ne 1 -or $a.InterfaceIndex -ne $i -or $a.PrefixLength -ne {prefix})) {{ throw 'Address collision' }}
$r=Get-NetRoute -DestinationPrefix '{target}/32' -ErrorAction SilentlyContinue
if ($r -and (@($r).Count -ne 1 -or $r.InterfaceIndex -ne $i -or $r.NextHop -ne '0.0.0.0')) {{ throw 'Host route collision' }}
$made=$false
try {{
 if (!$a) {{ New-NetIPAddress -InterfaceIndex $i -IPAddress '{addr}' -PrefixLength {prefix} -PolicyStore ActiveStore | Out-Null; $made=$true }}
 if (!$r) {{ New-NetRoute -InterfaceIndex $i -DestinationPrefix '{target}/32' -NextHop '0.0.0.0' -RouteMetric 1 -PolicyStore ActiveStore | Out-Null }}
}} catch {{ if ($made) {{ Remove-NetIPAddress -InterfaceIndex $i -IPAddress '{addr}' -Confirm:$false -ErrorAction SilentlyContinue }}; throw }}
""")
    return {"interface_index":index,"addresses":[a for a,_,_ in pairs],"targets":[t for _,_,t in pairs],"note":"Temporary ActiveStore aliases and host routes; reboot removes them. Keep factory devices isolated; one factory address at a time."}
