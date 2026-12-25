# Engineering architecture

- `nexa_qa/store.py`: SQLite schema/version, auth, sessions, audit, local settings, persistent profiles.
- `nexa_qa/main.py`: FastAPI, role checks, input validation, reports, WebSocket, persistent synchronization queue.
- `nexa_qa/engine.py`: resource reservations, async lifecycle, Modbus local and contract-based physical verification, cleanup gate.
- `nexa_qa/simulation.py`: protocol wire servers, RTU CRC, encoding, meter data and scenarios.
- `nexa_qa/sim_bacnet.py`: BMS models and optional BACpypes3 server.
- `nexa_qa/adapters.py`: explicit factory/test integration contract and idempotent ingestion.
- `nexa_qa/reports.py`: detailed PDF, Excel, JSON and guarded factory certificate.
- `frontend`: React/Vite/TypeScript UI.

Session states are pending → running → completed/failed/cancelled; previous incomplete runs become interrupted on restart. A session result is independent of its run state: completed means execution ended, not that the checks passed. Only enabled tests are executed; skipped/blocked are not passed.

Security: do not expose port 8765 outside loopback; use dedicated test VLAN, operator account permissions, and a reviewed TLS-protected QA bridge. This local application does not provide a multi-host lock service or cryptographic audit immutability. Never persist credentials in exported reports. Review backup/restore and host access controls before production deployment.
