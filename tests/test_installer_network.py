import copy
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from nexa_qa import installer_network as n

KEY="SHA256:"+"a"*43
MID="1"*32
DIGEST="b"*64


def make_inv():
    interfaces=[]
    for i in range(4):
        interfaces.append({"name":f"eth{i}","mac":f"02:aa:bb:cc:dd:{i:02x}",
                           "physical":True,"ethernet":True,"wireless":False,"kind":"ether","master":None,
                           "network_file":f"/run/systemd/network/10-netplan-eth{i}.network" if i==0 else "",
                           "network_state":"routable (configured)" if i==0 else "off (unmanaged)",
                           "addresses":[{"family":"inet","local":"192.168.1.1","prefixlen":24}] if i==0 else []})
    serials={"dmi":"FACTORY001"}
    return {"host":"192.168.1.1","port":22,"fingerprint":KEY,"hostname":"nx400",
            "root":True,"os":{"ID":"ubuntu"},"machine_id":MID,"serials":serials,"serial":"FACTORY001",
            "interfaces":interfaces,"routes":[{"dst":"192.168.1.0/24","dev":"eth0"},{"dst":"default","dev":"eth0"}],
            "routes6":[],"manager":"systemd-networkd","rollback_supported":True,
            "network_files":["10-netplan-eth0.network"],"config_digest":DIGEST,
            "inventory_complete":True,"ssh_server_ip":"192.168.1.1","identity":n._identity(MID,serials,interfaces)}

class FakeSSH:
    def __init__(self,host="192.168.1.1"):
        self.host=host;self.port=22;self.fingerprint=KEY;self.username="root";self.commands=[]
        self.fail=False;self.response="ROLLBACK_ARMED_APPLY_QUEUED"
    def run(self,command,timeout=30):
        self.commands.append((command,None))
        return {"id -u":"0\n","hostnamectl --static":"old-host\n"}.get(command,"")
    def run_stdin(self,command,input,timeout=30):
        self.commands.append((command,input))
        if self.fail:raise n.SSHCommandError()
        return self.response

class NetworkTests(unittest.TestCase):
    def test_explicit_target_only(self):
        self.assertEqual(n.validate_target("192.168.1.1"),"192.168.1.1")
        with self.assertRaises(ValueError):n.validate_target("182.168.1.1")
        self.assertEqual(n.validate_target("182.168.1.1",allow_non_private=True),"182.168.1.1")
        for invalid in ("example.org","192.168.1.0/24","127.0.0.1","224.5.0.3","0.0.0.0"):
            with self.assertRaises(ValueError):n.validate_target(invalid,allow_non_private=True)

    def test_key_mismatch_before_auth(self):
        session=Mock();key=Mock();key.asbytes.return_value=b"mock-key"
        with patch.object(n,"_new_session",return_value=(session,key)):
            with self.assertRaisesRegex(ValueError,"mismatch"):
                n.SSHTransport.connect("192.168.1.1","root","secret123",KEY)
        session.auth_password.assert_not_called();session.close.assert_called_once()

    def test_authenticated_matching_pin(self):
        session=Mock();key=Mock();key.asbytes.return_value=b"mock-key"
        session.is_authenticated.return_value=True
        pin=n._fingerprint(key)
        with patch.object(n,"_new_session",return_value=(session,key)):
            trans=n.SSHTransport.connect("192.168.1.1","root","secret123",pin)
        self.assertEqual(trans.fingerprint,pin)
        session.auth_password.assert_called_once_with("root","secret123",fallback=False)

    def test_plan_and_preview(self):
        p=n.create_network_plan(make_inv(),"eth0",["eth1","eth2","eth3"])
        self.assertEqual(p["service_ip"],"10.250.250.1")
        files="\n".join(p["files_preview"].values())
        self.assertIn("Name=eth0",files);self.assertIn("Address=10.250.250.1/24",files)
        self.assertIn("Kind=bridge",files);self.assertIn("DHCP=ipv4",files)
        self.assertNotIn("DHCPServer=yes",files);self.assertNotIn("Gateway=",files.replace("UseGateway=",""))
        self.assertIn("UseRoutes=true",files)
        self.assertTrue(any("default route" in w for w in p["warnings"]))

    def test_plan_rejects_ambiguous_and_conflicting_topologies(self):
        for update in ({"manager":"unknown"},{"root":False},{"inventory_complete":False},
                       {"ssh_server_ip":None},{"rollback_supported":False},
                       {"network_files":["00-00.network"]}):
            inv=make_inv();inv.update(update)
            with self.assertRaises(ValueError):n.create_network_plan(inv,"eth0")
        inv=make_inv();inv["interfaces"][0]["master"]="br-lan"
        with self.assertRaisesRegex(ValueError,"bridge"):n.create_network_plan(inv,"eth0")
        inv=make_inv();inv["interfaces"][1]["ethernet"]=False
        with self.assertRaises(ValueError):n.create_network_plan(inv,"eth0",["eth1"])
        inv=make_inv();inv["interfaces"][2]["addresses"]=[{"family":"inet","local":"10.250.250.7","prefixlen":24}]
        with self.assertRaisesRegex(ValueError,"overlap"):n.create_network_plan(inv,"eth0")
        inv=make_inv();inv["routes"].append({"dst":"10.250.0.0/16","dev":"eth2"})
        with self.assertRaisesRegex(ValueError,"overlap"):n.create_network_plan(inv,"eth0")
        with self.assertRaises(ValueError):n.create_network_plan(make_inv(),"eth0",["eth0"])
        with self.assertRaises(ValueError):n.create_network_plan(make_inv(),"eth0",rollback_seconds=5)

    def test_scripts_syntax_backup_timer_before_apply_and_targeted_rollback(self):
        p=n.create_network_plan(make_inv(),"eth0",["eth1","eth2"])
        s=n._build_scripts(p,"f"*32)
        for key in ("stage","rollback","apply"):
            self.assertEqual(subprocess.run(["bash","-n"],input=s[key],text=True,capture_output=True).returncode,0)
        stage=s["stage"]
        self.assertLess(stage.index("cp -a"),stage.index("--on-active"))
        self.assertLess(stage.index("--on-active"),stage.index("--no-block"))
        self.assertIn("systemctl is-active --quiet",stage)
        self.assertIn("cmp -s",s["rollback"])
        self.assertNotIn("rm -rf",s["rollback"])
        self.assertIn("networkctl reconfigure eth0",s["apply"])
        self.assertIn("CURRENT_DIGEST",s["apply"])

    def test_stage_requires_explicit_confirmation_and_fresh_identity(self):
        inv=make_inv();plan=n.create_network_plan(inv,"eth0")
        ssh=FakeSSH()
        with patch.object(n,"inventory",return_value=inv):
            with self.assertRaises(ValueError):n.stage_network(ssh,plan)
            self.assertEqual(ssh.commands,[])
            tx=n.stage_network(ssh,plan,confirmed=True)
        self.assertEqual(tx["state"],"rollback_armed_apply_queued")
        self.assertEqual(ssh.commands[0][0],"bash -s")
        self.assertIn("ROLLBACK_ARMED_APPLY_QUEUED",ssh.commands[0][1])
        bad=copy.deepcopy(inv);bad["config_digest"]="c"*64
        ssh=FakeSSH()
        with patch.object(n,"inventory",return_value=bad):
            with self.assertRaises(ValueError):n.stage_network(ssh,plan,confirmed=True)
        self.assertEqual(ssh.commands,[])

    def test_disconnect_while_staging_is_unknown_not_success(self):
        inv=make_inv();plan=n.create_network_plan(inv,"eth0")
        ssh=FakeSSH();ssh.fail=True
        with patch.object(n,"inventory",return_value=inv):
            tx=n.stage_network(ssh,plan,confirmed=True)
        self.assertEqual(tx["state"],"unknown")
        self.assertEqual(len(tx["transaction_id"]),32)

    def test_confirmation_requires_new_service_endpoint_and_identity(self):
        inv=make_inv();plan=n.create_network_plan(inv,"eth0")
        tx={"transaction_id":"f"*32,"service_ip":plan["service_ip"],"identity":plan["identity"]}
        with self.assertRaises(ValueError):n.confirm_network(FakeSSH(),plan,tx)
        updated=copy.deepcopy(inv);updated["host"]=updated["ssh_server_ip"]=plan["service_ip"]
        updated["interfaces"][0]["addresses"]=[{"family":"inet","local":plan["service_ip"],"prefixlen":24}]
        updated["interfaces"][0]["network_file"]=f"/etc/systemd/network/{n._FILE_PREFIX}{tx['transaction_id']}-service.network"
        updated["routes"]=[{"dst":"10.250.250.0/24","dev":"eth0"}]
        ssh=FakeSSH(plan["service_ip"]);ssh.response="CONFIRMED"
        with patch.object(n,"inventory",return_value=updated):
            result=n.confirm_network(ssh,plan,tx)
        self.assertTrue(result["verified"])
        self.assertIn('test -f "$TX/applied"',ssh.commands[0][1])
        self.assertLess(ssh.commands[0][1].index('rm -- "$TX/armed"'),ssh.commands[0][1].index("systemctl stop"))
        ssh=FakeSSH(plan["service_ip"]);updated["identity"]="different"
        with patch.object(n,"inventory",return_value=updated):
            with self.assertRaises(ValueError):n.confirm_network(ssh,plan,tx)
        self.assertEqual(ssh.commands,[])

    def test_bridge_lease_observed_and_overlap_rejected(self):
        inv=make_inv();plan=n.create_network_plan(inv,"eth0",["eth1","eth2"])
        tx={"transaction_id":"f"*32,"service_ip":plan["service_ip"],"identity":plan["identity"]}
        updated=copy.deepcopy(inv);updated["host"]=updated["ssh_server_ip"]=plan["service_ip"]
        updated["interfaces"][0]["addresses"]=[{"family":"inet","local":plan["service_ip"],"prefixlen":24}]
        updated["interfaces"][0]["network_file"]=f"/etc/systemd/network/{n._FILE_PREFIX}{tx['transaction_id']}-service.network"
        for iface in updated["interfaces"][1:3]:iface["master"]="br-qa"
        bridge={"name":"br-qa","kind":"bridge","physical":False,"addresses":[{"family":"inet","local":"192.168.2.10","prefixlen":24}]}
        updated["interfaces"].append(bridge)
        updated["routes"]=[{"dst":"10.250.250.0/24","dev":"eth0"},{"dst":"default","dev":"br-qa","gateway":"192.168.2.1"}]
        ssh=FakeSSH(plan["service_ip"]);ssh.response="CONFIRMED"
        with patch.object(n,"inventory",return_value=updated):
            result=n.confirm_network(ssh,plan,tx)
        self.assertTrue(result["bridge_ipv4_lease_observed"]);self.assertTrue(result["bridge_default_route_observed"])
        bridge["addresses"][0]["local"]="10.250.250.8"
        ssh=FakeSSH(plan["service_ip"])
        with patch.object(n,"inventory",return_value=updated):
            with self.assertRaisesRegex(ValueError,"overlaps"):n.confirm_network(ssh,plan,tx)
        self.assertEqual(ssh.commands,[])

    def test_inventory_is_read_only_and_parses_exact_interfaces(self):
        class InventorySSH(FakeSSH):
            def run(self,c,timeout=30):
                self.commands.append((c,None))
                if c=="id -u":return "0"
                if c=="cat /etc/os-release":return 'ID=ubuntu\nNAME="Ubuntu"'
                if c=="cat /etc/machine-id":return MID
                if c=="hostname":return "lab-controller"
                if c.startswith("if test -r /sys/class/dmi"):return "FACTORY-001"
                if c.startswith("if test -r "):return ""
                if c=="ip -j -details link show":return json.dumps([
                    {"ifname":"eth0","ifindex":2,"link_type":"ether","address":"02:11:22:33:44:55","operstate":"UP"},
                    {"ifname":"wlan0","ifindex":3,"link_type":"ether","address":"02:11:22:33:44:66"}])
                if c=="ip -j addr show":return json.dumps([
                    {"ifname":"eth0","addr_info":[{"family":"inet","local":self.host,"prefixlen":24}]},
                    {"ifname":"wlan0","addr_info":[]}])
                if c=="ip -j -4 route show table all":return json.dumps([{"dst":"192.168.1.0/24","dev":"eth0"}])
                if c=="ip -j -6 route show table all":return "[]"
                if c.startswith("if test -e /sys/class/net/eth0"):return "physical\n1"
                if c.startswith("if test -e /sys/class/net/wlan0"):return "physical\nwireless\n1"
                if c=="networkctl --no-pager status eth0":return "State: routable (configured)\nNetwork File: /run/systemd/network/10-netplan-eth0.network"
                if c.startswith("networkctl --no-pager status "):return "State: off (unmanaged)"
                if c.startswith("systemctl is-active "):return "active" if "systemd-networkd" in c else "inactive"
                if c.startswith("command -v systemd-run"):return "yes"
                if c.startswith("for d in /etc/systemd/network"):return "10-netplan-eth0.network"
                if c.startswith("bash -c "):return DIGEST
                if c.startswith("lsblk -J"):return '{"blockdevices":[]}'
                if c.startswith("printf"):return f"192.168.1.10 5555 {self.host} 22"
                if c=="dpkg --print-architecture":return "arm64"
                if c=="uname -r":return "5.10.160"
                if c.startswith("systemctl list-units"):return "tailscaled.service loaded active running Tailscale"
                if "tailscale status --json" in c:return '{"BackendState":"Running","Self":{"TailscaleIPs":["100.64.1.1"]}}'
                return ""
        ssh=InventorySSH();inv=n.inventory(ssh)
        self.assertEqual(inv["architecture"],"arm64");self.assertEqual(inv["manager"],"systemd-networkd")
        self.assertEqual(inv["serial"],"FACTORY-001");self.assertTrue(inv["interfaces"][0]["ethernet"])
        self.assertFalse(inv["interfaces"][1]["ethernet"]);self.assertEqual(inv["vpn_status"]["tailscale"]["backend_state"],"Running")
        self.assertTrue(n.create_network_plan(inv,"eth0"))
        self.assertFalse(any("systemctl stop" in c or "chpasswd" in c or "systemd-run --" in c for c,_ in ssh.commands))

    def test_password_stdin_and_hostname(self):
        ssh=FakeSSH()
        with self.assertRaises(ValueError):n.change_root_password(ssh,"bad\nsecret")
        result=n.change_root_password(ssh,"strong-password-test")
        self.assertTrue(result["reauthentication_required"])
        self.assertEqual(ssh.commands[-1][0],"chpasswd")
        self.assertEqual(ssh.commands[-1][1],"root:strong-password-test\n")
        self.assertNotIn("strong-password",str(result))
        ssh.response="VERIFIED"
        result=n.set_hostname(ssh,"NX400-QA-001")
        self.assertEqual(result["hostname"],"nx400-qa-001")
        self.assertIn("cp -a",ssh.commands[-1][1])
        with self.assertRaises(ValueError):n.set_hostname(ssh,"foo;touch-pwn")

    def test_parsing(self):
        self.assertEqual(n._os_release('ID=ubuntu\nNAME="Ubuntu Linux"\n# comment\n')["NAME"],"Ubuntu Linux")
        parsed=n.parse_networkctl("State: routable (configured)\nNetwork File: /run/systemd/network/10-netplan-eth0.network")
        self.assertEqual(parsed["State"],"routable (configured)")
        self.assertTrue(n._path_is_network_file(parsed["Network File"]))

if __name__=="__main__":unittest.main()
