# Modbus RTU bench — NX400 is the master, laptop is the virtual meter server

The Waveshare USB TO 4CH RS485 converter is a bidirectional serial interface. Its USB connection exposes four independent serial channels to Windows. It is not a Modbus master or slave by itself: the software chooses the role. Use the converter's actual manufacturer documentation and the NX400 wiring specification to match terminals; never connect mains, meter supply voltage or 400 V to RS485.

## Wiring and role

Laptop USB → Waveshare adapter → RS485 channel A/B/reference → one NX400 RS485 port. Connect like signal polarities according to both manuals (labeling conventions vary). Use an appropriate twisted pair and signal reference as specified; enable termination only at the two physical bus ends if required. Do not join independent channels together or connect the bench to commissioned production buses.

Two four-channel adapters provide eight independent channels if all eight are enumerated by Windows. Disconnect other serial terminal applications that might hold the COM handles. Record the COM mapping from Device Manager; numbering is assigned by Windows and can change when moving USB devices.

## Test with 100 virtual electricity meters

1. Open **Modbus RTU Bench** in the QA Manager. Select an available COM port, e.g. COM5.
2. Select **100** meters (virtual unit IDs 1–100), electricity, nominal line-line voltage **400 V**, 50 Hz, and match the NX400's baud, parity and stop bits (example 9600, 8N1; configure both ends identically).
3. Confirm the isolated bus and click Start RTU responder. No data is sent until a controller request arrives.
4. On the NX400, configure its connected RS485 port as the Modbus RTU master/client. Create a generic meter at unit ID 1 or 100 with FC03, zero-based address 120, two registers, IEEE Float32, big-endian word and byte order, scale 1. If the controller uses one-based addresses, use its corresponding address convention. The expected voltage is exactly 400 V. The three individual phase-voltage points are approximately 230.94 V by default; the generic energy register increments with simulated load.
5. Ask the NX400 to poll the meter. The bench displays received CRC-valid requests, responses written/flushed to the adapter, distinct replied unit IDs, CRC/error counters and recent RX/TX hex frames. Compare the NX400's displayed/stored value independently. Identical readings are okay for a fixed voltage; energy data varies over simulated time.
6. Use the register map table to add other registers. This is a generic test map, not a verified manufacturer-specific meter. Voltage at address 120 belongs to this bench profile only.
7. Start additional channels separately, each with a distinct detected COM port; use matching settings on each NX400 bus. Up to 247 logical unit addresses per RTU bus, not 247 physical devices. Actual polling throughput depends on baud rate, register count and the NX400's timing. Eight converter channels can address eight distinct buses; the laptop does not need one converter per virtual meter.
8. Stop the responder when finished; the selected duration also stops it. COM reservations are shared with the main QA engine so a bench and a QA session cannot open the same port. This manual mode does not configure, back up or clean up NX400, so the operator must remove any temporary meter definitions before returning the device to service.

## Evidence and limits

The bench can run without an NX400 REST integration because it only listens on a locally selected serial port and transmits protocol responses to requests. It does not issue certificates or set any formal QA pass. A response accepted by the serial driver is not proof that the NX400 decoded, stored or published the data. Formal testing still requires a verified controller-side readback and session-scoped cleanup through the existing integration contract.

Software tests exercise the serial reader/writer with a mocked transport: CRC-valid requests, fragmented input, virtual unit 100, 400 V Float32 response, CRC, unknown-unit silence, protocol exceptions, two simultaneous COM fixtures, exclusive port reservation and cleanup. No physical converter or NX400 is attached to the development environment.
