from __future__ import annotations
MODULES=[
 ("modbus_rtu","Modbus RTU","mandatory"),("modbus_tcp","Modbus TCP","mandatory"),
 ("bacnet","BACnet/IP","mandatory"),("mqtt","MQTT","optional"),("rest_api","REST API","mandatory"),
 ("web","Web interface","optional"),("database","Database storage","mandatory"),
 ("network","Network interfaces","mandatory"),("cellular","SIM & cellular","optional"),
 ("wifi","Wi-Fi","optional"),("usb","USB","optional"),("cpu","CPU","mandatory"),
 ("ram","RAM","mandatory"),("storage","Storage","mandatory"),("licensing","Licensing","mandatory"),
 ("services","Service health","mandatory"),("reboot","Reboot & recovery","optional"),
 ("buffering","Data buffering","optional"),("real_hardware","Real hardware validation","optional"),
 ("cleanup","Test data cleanup","mandatory"),("mbus","M-Bus","disabled")]
PROFILES=[
 ("quick","Quick diagnostic",300,10),("factory","Standard factory acceptance",1800,50),
 ("extended","Extended reliability",7200,100),("regression","Firmware regression",3600,50),
 ("stress","Long-duration stress",86400,200),("custom","Custom",60,10)]
TEMPLATES=[
 ("electricity","Electricity","kWh, power, phase voltage/current, frequency"),
 ("btu","BTU / chilled water","Thermal energy, flow, temperatures and delta-T"),
 ("water","Water","Volume and flow with consumption and leakage patterns"),
 ("gas","Gas","Volume and variable flow"),
 ("ahu","AHU","Air temperatures, fan, damper, cooling valve and alarms"),
 ("fcu","FCU","Temperature, fan speed and operating mode"),
 ("chiller","Chiller","Chilled-water temperatures, flow, energy and alarms"),
 ("environment","Environmental sensors","Temperature, humidity, CO₂ and occupancy"),
 ("tank","Water tank","Level, inflow, outflow and pump alarms"),
 ("equipment","Lighting / pumps / equipment","Status, speed, runtime and faults")]
SCENARIOS=[
 ("normal","Normal operation","Repeatable variable demand"),("peak","Peak demand","Higher consumption"),
 ("overnight","Overnight","Reduced demand"),("rapid","Rapid changes","Variable demand"),
 ("constant","Constant readings","Unchanged values"),("reset","Meter reset","Counter reset"),
 ("rollover","Meter rollover","Counter rollover"),("timeout","Communication timeout","No response"),
 ("delay","Delayed response","Increased response delay"),("malformed","Malformed response","Protocol fault"),
 ("wrong_register","Incorrect mapping","Register-map fault"),("offline","Offline meter","No response"),
 ("reconnect","Reconnection","Recovery after offline period"),("leakage","Water leakage","Persistent flow"),
 ("low_delta_t","Low delta-T","Reduced temperature difference"),("alarm","Equipment alarm","BMS alarm scenario")]
def catalog():
    return {"modules":[{"id":i,"label":l,"default":d} for i,l,d in MODULES],
            "profiles":[{"id":i,"label":l,"duration_seconds":d,"count":n} for i,l,d,n in PROFILES],
            "templates":[{"id":i,"label":l,"description":d} for i,l,d in TEMPLATES],
            "scenarios":[{"id":i,"label":l,"description":d} for i,l,d in SCENARIOS]}
