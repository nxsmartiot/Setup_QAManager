# Factory validation worksheet — to be completed on the bench

This is a physical acceptance plan, not evidence that any test was run. Do not issue a certificate based on the software fixture.

## Workstation and bench
- Windows HP ZBook, Core i7, 32 GB RAM; record actual Windows/Python versions and available host capacity.
- One NX400 factory-only unit. Record actual hardware revision, serial, firmware, application and network interface inventory.
- One Waveshare USB to RS485 converter initially. Verify Windows driver, assigned COM port, RS485 A/B labeling, baud/parity/stop bits, common reference when applicable, and termination per hardware documentation.
- Keep a separate isolated QA LAN and a known test router; use a non-loopback workstation address for NX400 TCP simulation.
- Keep M-Bus disabled unless the actual external master/converter and protocol are verified. Level converter alone does not translate Modbus to M-Bus.

## Sequence
1. Confirm serial, internal device number, factory status, license, current software, and time synchronization.
2. Authorize and validate a dedicated factory-only integration contract (see INTEGRATION.md). Verify negative tests: incorrect serial, commissioned state, missing backups, unauthorized credentials and cleanup mismatch.
3. Record configuration baseline and backup reference. Confirm the bridge's scoped recovery mechanism before any configuration change.
4. On TCP, start with 1–10 virtual meters; compare all expected vs independently collected NX400 data, timestamps, units, scaling, continuity and stored records.
5. Test each RS485 channel. With one host channel, connect one NX400 port at a time. Record which hardware port and COM assignment were tested. Later add multi-channel USB converters and test ports concurrently. A loopback software frame test is not RS485 acceptance.
6. Verify BACnet/IP independently with appropriate IP/UDP endpoints and a BACnet client. Confirm Who-Is/I-Am, ReadProperty and collected output. Mark blocked if unavailable.
7. Test real meters with correct manufacturer maps. Stable readings are acceptable when retrieved freshly. Verify data provenance.
8. Test cellular connectivity using an interface-bound observation/route verification, not a browser ping alone. Record Ethernet/Wi-Fi separation and restore normal settings. Verify network configuration persistence, power/reboot recovery, USB and storage without destructive tests.
9. Validate actual MQTT publishing and database/queue buffering with dedicated lab services and independent messages.
10. Capture CPU, RAM, storage, polling cycle and latency. Calibrate realistic thresholds based on actual load and poll intervals.
11. Verify scoped cleanup preview and exact restoration. If cleanup is blocked, quarantine the controller and require manual reconciliation; never clear unrelated data, identity, licensing or calibration.
12. Only after all mandatory checks passed and physical evidence/cleanup are independently verified may an authorized engineer approve. Keep the technical report immutable. Generate customer certificate from the approved session.

## Scaling plan
- Stage 1: one controller, one physical serial channel, 10–50 virtual devices.
- Stage 2: one controller, six physical serial channels, 50–100 virtual devices.
- Stage 3: two controllers, 12 channels, varied device counts (200+ total).
- Stage 4: 3–4+ controllers, 18–24+ channels and 500+ logical devices; test duration and concurrency tuned to measured host and serial polling capacity.
- Software size test of 600 local TCP unit addresses is not evidence of sustained throughput, RS485 physical capacity, or controller capacity.
