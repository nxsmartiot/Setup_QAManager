import React,{useEffect,useState} from "react";
import {Any,api,asArray,post} from "./api";

export function RTUBenchPage({user,notify}:{user:Any,notify:(message:string)=>void}){
 const [buses,setBuses]=useState<Any[]>([]),[ports,setPorts]=useState<Any[]>([]),[error,setError]=useState(""),[busy,setBusy]=useState(false);
 const [cfg,setCfg]=useState<Any>({port:"",meter_count:100,baudrate:9600,parity:"N",stopbits:1,profile:"electricity",voltage_ll:400,frequency:50,minutes:30,isolated:false});
 const change=(key:string,value:any)=>setCfg(c=>({...c,[key]:value}));
 const canWrite=["admin","engineer"].includes(user.role);
 const refresh=async()=>{try{const [a,b]=await Promise.all([api("/rtu-bench"),api("/ports")]);setBuses(asArray(a.buses));setPorts(asArray(b.ports))}catch(e){setError(String(e))}};
 useEffect(()=>{refresh();const timer=setInterval(refresh,1500);return()=>clearInterval(timer)},[]);
 const start=async(e:React.FormEvent)=>{e.preventDefault();setBusy(true);setError("");try{await post("/rtu-bench",cfg);notify("RTU responder listening; waiting for actual NX400 requests.");await refresh()}catch(e){setError(String(e))}finally{setBusy(false)}};
 const stop=async(id:string)=>{setBusy(true);try{await post("/rtu-bench/"+encodeURIComponent(id)+"/stop",{});await refresh()}catch(e){setError(String(e))}finally{setBusy(false)}};
 const active=buses.filter(b=>b.state==="Listening");
 return <div className="stack">
  <div className="page-head"><div><h1>Modbus RTU Bench</h1><p className="subtle">Direct request–response testing through your Windows USB-to-RS485 converters. No NX400 API or automated controller configuration required.</p></div><button className="btn" onClick={refresh}>Refresh COM ports</button></div>
  <div className="notice">Connect the NX400 RS485 port to one converter channel (A/B and signal reference according to the manuals). Configure the NX400 as Modbus RTU master/client. Nexa QA acts as virtual slave/server and waits for real requests. 400 V is a simulated register value only — never connect mains voltage to RS485.</div>
  {error&&<div role="alert" className="notice error">{error}</div>}
  <div className="grid3">{[["Listening channels",active.length],["Received requests",active.reduce((n,b)=>n+b.rx_frames,0)],["Responses sent",active.reduce((n,b)=>n+b.tx_frames,0)]].map(([label,value])=><section className="card" key={label}><div className="subtle">{label}</div><h2>{value}</h2></section>)}</div>
  <section className="card"><h2>Start an independent RTU channel</h2>
   <form className="form" onSubmit={start}>
    <div className="form-grid" style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(180px,1fr))",gap:12}}>
     <label>COM port<select required value={cfg.port} onChange={e=>change("port",e.target.value)}><option value="">Select converter channel</option>{ports.map(p=><option key={p.device} value={p.device} disabled={p.reserved}>{p.device} — {p.description}{p.reserved?" (reserved)":""}</option>)}</select></label>
     <label>Virtual meter count (1–247)<input type="number" min={1} max={247} required value={cfg.meter_count} onChange={e=>change("meter_count",Number(e.target.value))}/></label>
     <label>Baud rate<select value={cfg.baudrate} onChange={e=>change("baudrate",Number(e.target.value))}>{[1200,2400,4800,9600,19200,38400,57600,115200].map(v=><option key={v}>{v}</option>)}</select></label>
     <label>Parity<select value={cfg.parity} onChange={e=>change("parity",e.target.value)}><option value="N">None</option><option value="E">Even</option><option value="O">Odd</option></select></label>
     <label>Stop bits<select value={cfg.stopbits} onChange={e=>change("stopbits",Number(e.target.value))}><option value={1}>1</option><option value={2}>2</option></select></label>
     <label>Meter profile<select value={cfg.profile} onChange={e=>change("profile",e.target.value)}>{["electricity","btu","water","gas"].map(v=><option key={v}>{v}</option>)}</select></label>
     {cfg.profile==="electricity"&&<><label>Simulated line-line voltage (V)<input required type="number" min={100} max={1000} value={cfg.voltage_ll} onChange={e=>change("voltage_ll",Number(e.target.value))}/></label><label>Frequency (Hz)<select value={cfg.frequency} onChange={e=>change("frequency",Number(e.target.value))}><option>50</option><option>60</option></select></label></>}
     <label>Duration (minutes)<input type="number" min={1} max={1440} required value={cfg.minutes} onChange={e=>change("minutes",Number(e.target.value))}/></label>
    </div>
    <label className="check"><input type="checkbox" checked={cfg.isolated} onChange={e=>change("isolated",e.target.checked)}/>I have confirmed an isolated factory RS485 bus and matched the controller serial settings. No customer or production bus.</label>
    <div className="row"><button type="submit" className="btn primary" disabled={busy||!canWrite||!cfg.port||!cfg.isolated||!ports.some(p=>p.device===cfg.port&&!p.reserved)}>Start RTU responder</button><span className="subtle">Start additional channels independently, each on a different COM port.</span></div>
   </form>
  </section>
  {buses.length===0&&<section className="card"><h2>No channels started</h2><p>Choose a detected COM port and start the responder. Counters stay at zero until the NX400 sends a valid request.</p></section>}
  {buses.map(b=><section className="card" key={b.id}>
    <div className="row" style={{justifyContent:"space-between"}}><h2>{b.config.port} — {b.config.meter_count} virtual meters</h2><div className="row"><strong>{b.state}</strong>{b.state==="Listening"&&<button className="btn" disabled={busy||!canWrite} onClick={()=>stop(b.id)}>Stop channel</button>}</div></div>
    <p className="subtle">Unit IDs 1–{b.config.meter_count} • {b.config.baudrate} baud / 8{b.config.parity}{b.config.stopbits} • {b.config.profile} • {b.state==="Listening"?Math.ceil(b.seconds_remaining/60)+" min remaining":b.reason}</p>
    <div className="grid3">{[["Valid requests received",b.rx_frames],["Responses sent to adapter",b.tx_frames],["Distinct units replied",b.units_replied?.length],["CRC errors",b.crc_errors],["Protocol errors",b.protocol_errors]].map(([label,value])=><div key={label}><span className="subtle">{label}</span><h3>{value??0}</h3></div>)}</div>
    <details open><summary><strong>Latest wire exchanges</strong></summary><div className="table-wrap"><table><thead><tr><th>Time</th><th>Unit / FC</th><th>Request (RX)</th><th>Response (TX)</th><th>Result</th></tr></thead><tbody>{asArray(b.events).slice().reverse().map((ev,i)=><tr key={i}><td>{new Date(ev.timestamp).toLocaleTimeString()}</td><td>{ev.unit_id} / {ev.function}</td><td><code>{ev.request_hex}</code></td><td><code>{ev.response_hex||"—"}</code></td><td>{ev.status}</td></tr>)}</tbody></table></div>{!b.events?.length&&<p className="subtle">Waiting for an NX400 request. Verify the wiring, unit ID, function and serial settings.</p>}</details>
    <details><summary><strong>Register map and simulated values (unit 1)</strong></summary><p className="subtle">Zero-based addresses; match the NX400's addressing convention. These are generic test registers, not a manufacturer's verified map.</p><div className="table-wrap"><table><thead><tr><th>Point</th><th>FC</th><th>Address</th><th>Registers</th><th>Format</th><th>Simulated value</th></tr></thead><tbody>{asArray(b.registers).map(r=><tr key={r.name}><td>{r.name}</td><td>{r.function}</td><td>{r.address}</td><td>{r.width}</td><td>{r.data_type} • {r.word_order}/{r.byte_order}</td><td>{typeof r.example==="number"?Number(r.example.toFixed(3)):r.example} {r.unit}</td></tr>)}</tbody></table></div></details>
   </section>)}
  <div className="notice">Bench evidence is diagnostic: transmitted response bytes do not establish that the NX400 decoded, stored or published them correctly. Compare the NX400 reading separately; formal QA approval still requires the existing authenticated integration and cleanup checks.</div>
 </div>
}
