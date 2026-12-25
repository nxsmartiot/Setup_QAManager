import { test, expect } from "@playwright/test";

// Frontend contract fixture, NOT a physical controller test.
// Intercept every API request; no SSH connection, package transfer or network changes.
test("installer wizard enforces consent, interface mapping and QA handoff",async({page})=>{
 const fakeSerial="FIXTURE-NX400-001",fingerprint="SHA256:reviewed-fixture-key",expires_at=new Date(Date.now()+600000).toISOString();
 const interfaces=[0,1,2,3].map(n=>({name:"eth"+n,physical:true,ethernet:true,wireless:false,mac:"02:00:00:00:00:0"+n,addresses:n===0?[{local:"192.168.1.1",prefixlen:24}]:[],state:"UP"}));
 const inventory={hostname:"factory-controller",serial:fakeSerial,machine_id:"fixture-machine",manager:"systemd-networkd",arch:"arm64",os:{ID:"ubuntu",VERSION_ID:"22.04"},interfaces};
 const steps=[{id:"identity",label:"Verify controller identity",status:"passed"},{id:"hostname",label:"Set and verify hostname",status:"passed"},{id:"network",label:"Stage service port",status:"passed"},{id:"network_confirm",label:"Reconnect and confirm network",status:"pending"},{id:"password",label:"Rotate root password",status:"pending"},{id:"verify",label:"Verify final inventory",status:"pending"}];
 let job:Record<string,any>={id:"job-fixture",serial:fakeSerial,hostname:"nexa-400",state:"awaiting_network_confirmation",progress:50,service_ip:"10.250.250.1",original_host:"192.168.1.1",rollback_deadline:new Date(Date.now()+180000).toISOString(),steps,logs:[],inventory,created_at:new Date().toISOString(),updated_at:new Date().toISOString()};
 let handed=false,jobCreated=false,planBody:any=null,inspectBody:any=null,startBody:any=null,confirmBody:any=null;
 const errors:string[]=[];page.on("pageerror",e=>errors.push(e.message));
 await page.route("**/api/**",async route=>{
  const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
  let result:any={};
  if(path==="/api/auth/status")result={setup_required:false};
  else if(path==="/api/auth/login")result={token:"fixture-token",username:"admin",role:"admin"};
  else if(path==="/api/me")result={username:"admin",role:"admin"};
  else if(path==="/api/dashboard")result={controllers:handed?[{id:"qa-fixture",name:"nexa-400",serial:fakeSerial}]:[],sessions:[],host:{},ports:[]};
  else if(path==="/api/profiles")result={profiles:[{id:"custom",label:"Custom",duration_seconds:15,count:10}],modules:[],templates:[],scenarios:[]};
  else if(path==="/api/meter-profiles")result={profiles:[]};
  else if(path==="/api/installer/jobs"&&method==="GET")result={jobs:jobCreated?[job]:[]};
  else if(path==="/api/installer/host-key") {expect(request.postDataJSON()).toEqual({host:"192.168.1.1",port:22,allow_non_private:false});result={host:"192.168.1.1",port:22,algorithm:"ssh-ed25519",fingerprint};}
  else if(path==="/api/installer/inspect"){inspectBody=request.postDataJSON();result={inspection_id:"inspection-fixture",inventory,fingerprint,expires_at};}
  else if(path==="/api/installer/packages")result={packages:[],import_root:"fixture-inbox"};
  else if(path==="/api/installer/plan"){planBody=request.postDataJSON();result={plan_id:"plan-fixture",expires_at,plan:{identity_confirmation:fakeSerial,steps,warnings:["Fixture plan only"],network:{service_iface:"eth0",bridge_ifaces:["eth1","eth2","eth3"]}}};}
  else if(path==="/api/installer/jobs"&&method==="POST"){startBody=request.postDataJSON();jobCreated=true;result=job;}
  else if(path==="/api/installer/jobs/job-fixture")result=job;
  else if(path.endsWith("/confirm-network")){confirmBody=request.postDataJSON();job={...job,state:"completed",progress:100,rollback_deadline:null,steps:steps.map(s=>({...s,status:"passed"}))};result=job;}
  else if(path.endsWith("/handoff")){handed=true;job={...job,controller_id:"qa-fixture"};result={controller_id:"qa-fixture",job};}
  await route.fulfill({status:200,contentType:"application/json",body:JSON.stringify(result)});
 });
 await page.goto("/");
 await page.getByLabel("Username").fill("admin");await page.getByLabel("Password").fill("fixture-credentials");await page.getByRole("button",{name:"Sign in",exact:true}).click();
 await expect(page.getByRole("heading",{name:"Nexa Setup & QA Manager"})).toBeVisible();
 await page.getByRole("navigation").getByRole("button",{name:"New installation",exact:true}).click();
 await expect(page.getByLabel("Factory host / IP address")).toHaveValue("192.168.1.1");
 await page.getByRole("button",{name:"Retrieve SSH fingerprint"}).click();
 await expect(page.getByText(fingerprint,{exact:true}).first()).toBeVisible();
 await expect(page.getByRole("button",{name:"Connect and inspect device"})).toBeDisabled();
 await page.getByText("I independently verified this fingerprint", {exact:false}).click();
 await page.getByLabel("Current SSH password").fill("fixture-only-current-password");
 await page.getByRole("button",{name:"Connect and inspect device"}).click();
 expect(inspectBody.fingerprint).toBe(fingerprint);
 await expect(page.getByRole("heading",{name:"Review authenticated inventory"})).toBeVisible();
 await expect(page.getByLabel("Physical device serial number")).toHaveValue(fakeSerial);
 await expect(page.getByRole("button",{name:"Continue",exact:true})).toBeDisabled();
 await page.getByText("I have checked the physical serial",{exact:false}).click();
 await page.getByRole("button",{name:"Continue",exact:true}).click();
 await expect(page.getByLabel("Target hostname")).toHaveValue("nexa-400");
 await expect(page.getByLabel("Service IP address / prefix")).toHaveValue("10.250.250.1/24");
 await expect(page.getByRole("button",{name:"Continue",exact:true})).toBeDisabled();
 await page.getByLabel("Physical service interface").selectOption("eth0");
 await page.getByText("Create a separate three-port LAN bridge",{exact:false}).click();
 await page.getByLabel("Bridge eth1").check();await page.getByLabel("Bridge eth2").check();
 await page.getByText("I have verified the physical port-to-interface mapping",{exact:false}).click();
 await expect(page.getByRole("button",{name:"Continue",exact:true})).toBeDisabled();
 await page.getByLabel("Bridge eth3").check();
 await page.getByText("I have verified the physical port-to-interface mapping",{exact:false}).click();
 await page.getByRole("button",{name:"Continue",exact:true}).click();
 await expect(page.getByRole("heading",{name:"Select reviewed installation software"})).toBeVisible();
 await page.getByRole("button",{name:"Continue",exact:true}).click();
 await page.getByText("Change the controller root password during installation",{exact:false}).click();
 await page.getByLabel("New root password",{exact:true}).fill("fixture-new-password-123");
 await page.getByLabel("Confirm new root password").fill("fixture-new-password-123");
 await page.getByRole("button",{name:"Generate installation preview"}).click();
 expect(planBody.bridge_ifaces).toEqual(["eth1","eth2","eth3"]);expect(planBody.service_iface).toBe("eth0");
 expect(planBody.change_password).toBe(true);expect(JSON.stringify(planBody)).not.toContain("fixture-new-password");
 await expect(page.getByRole("heading",{name:"Review and authorize installation"})).toBeVisible();
 const start=page.getByRole("button",{name:"Authorize and start installation"});
 await expect(start).toBeDisabled();
 await page.getByLabel("Type the exact physical serial confirmation").fill("WRONG");
 await page.getByText("I approve these changes for the specified uncommissioned device",{exact:false}).click();
 await expect(start).toBeDisabled();
 await page.getByLabel("Type the exact physical serial confirmation").fill(fakeSerial);
 await expect(start).toBeEnabled();await start.click();
 expect(startBody.identity_confirmation).toBe(fakeSerial);expect(startBody.new_password).toBe("fixture-new-password-123");
 await expect(page.getByRole("heading",{name:"Confirm network change"})).toBeVisible();
 await expect(page.getByRole("button",{name:"Verify and confirm network"})).toBeDisabled();
 await page.getByText("I have physically reconnected to the intended service port",{exact:false}).click();
 await page.getByRole("button",{name:"Verify and confirm network"}).click();
 expect(confirmBody.confirm).toBe(true);
 await expect(page.getByRole("button",{name:"Handoff to QA"})).toBeVisible();
 await page.getByRole("button",{name:"Handoff to QA"}).click();
 await expect(page.getByRole("heading",{name:"Test Execution",exact:true})).toBeVisible();
 await expect(page.getByRole("combobox",{name:"Controller",exact:true})).toHaveValue("qa-fixture");
 const clientStorage=await page.evaluate(()=>JSON.stringify({session:{...sessionStorage},local:{...localStorage}}));
 expect(clientStorage).not.toContain("fixture-only-current-password");expect(clientStorage).not.toContain("fixture-new-password-123");
 expect(errors).toEqual([]);
});
