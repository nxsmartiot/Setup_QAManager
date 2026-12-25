# Nexa QA Manager
**Original QA version 0.1.0 — software-validated engineering preview**

A standalone local factory QA workstation for Nexa NX400. It is not the NX400 firmware and not the Device Manager. The package contains the React/TypeScript dashboard, FastAPI backend, Modbus simulators, SQLite history, reporting, audit and approval gates, integration contracts, automated tests, and Windows install scripts.

## Quick start — HP ZBook, Windows 10/11
1. Install **Python 3.12 (64-bit)** from your approved distribution source. This ZIP includes the built UI; Node.js is required only to rebuild it.
2. Extract the entire archive to a local folder, e.g. `C:\Nexa\nexa-qa-manager`.
3. Open PowerShell in that folder. Run:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-Windows.ps1
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Windows.ps1
   ```
   The policy switch is scoped to the launched process, not a persistent security change.
4. Open **http://127.0.0.1:8765**. On the first launch, create a unique local admin account using a password of at least 12 characters. No default account/password.
5. If testing without a controller, register a lab-only record, e.g. serial `LAB-001`. In **Test Execution**, choose **Software loopback**, **Custom**, 10 virtual meters and 10 seconds; enable Modbus TCP and cleanup. Start. A report shows software evidence only.
6. Download the detailed PDF/Excel/JSON from Reports & Certificates after the run completes. A software run cannot generate a customer certificate.
7. Stop via Ctrl+C in the server terminal. Active tests will be cancelled and scoped resources closed.

The first dependency installation requires internet access unless a matching offline wheelhouse is provided. Normal application operation does not need internet. For installation on an offline machine, use `scripts\Package-Windows.ps1 -IncludeWheelhouse` on a connected Windows workstation with matching Python version/architecture; then use `Install-Windows.ps1 -Offline`.

## Design

```
Local React dashboard (127.0.0.1) ── FastAPI / Bearer auth + RBAC
                                         │
                                 SQLite / session journal / audit
                                         │
                         Async execution / COM and controller reservations
                             │                 │               │
                       Modbus simulators   NX400 contract   PDF/XLSX/JSON
                         TCP / RTU          (blocked until     │
                         BMS models         factory bridge)    └─ Device Manager queue
```

- One process with asynchronous independent sessions and connection handlers. No fixed two-controller limit. A single host owns the COM reservations; do not run multiple backend processes against the same data folder.
- Each Modbus endpoint supports 1–247 unit addresses. TCP can allocate more listeners when 247 is exceeded. RTU requires actual independent COM channels; two controllers with six ports each need 12 channels to test all simultaneously.
- Generic electricity, BTU, water, gas and BMS profiles; configurable Modbus register JSON with all eight requested data formats, scaling, byte/word order, FC3/4 and selected writable FC6/16.
- User roles: admin, engineer, viewer. Admin registers controllers and configures integrations. Local passwords are salted scrypt hashes; bearer sessions expire after 12 hours. Use Windows account and filesystem protections for audit/report files. This release has no enterprise identity provider.
- Approval is fail-closed: hardware evidence, mandatory passes, verified cleanup, terminal state, and an authorized engineer are required. The approval stamp is an internal QA designation, not a digital signature.
- Report files use content-derived names and are not overwritten. Retesting creates a separate session. SQLite history/audit is local, not independently tamper-proof.
- Controller/API credentials are only resolved from dedicated `NEXA_<NAME>_QA_TOKEN` environment variables, not stored in code or settings. The dashboard is loopback-only by default.

## Validation and important limits

| Area | Status |
|---|---|
| Dashboard / registration / local accounts and role gates | Software implemented |
| Concurrent run orchestration / resource conflicts / cancellation | Software tested |
| Modbus TCP simulator and independent local wire reads | Software tested |
| 600 virtual meters over 3 TCP endpoints | Software test read all 600 once; not a sustained Windows/NX400 benchmark |
| RTU frame encoding, CRC validation | Software tested; actual USB-to-RS485 communication not tested |
| Meter physics / generic BMS model behavior / custom Modbus maps | Software tested |
| BACpypes3 BACnet/IP adapter | Optional experimental code; wire exchange not validated and not connected to session orchestration |
| Real/hybrid mode, native M-Bus, MQTT, cellular route, reboot, full hardware and web regression | UI/catalog or contract only; test drivers not complete and report Blocked |
| Digital approval and certificate PDF | Verified with controlled fixture; no real customer certificate generated |
| NX400 automated provisioning and scoped cleanup | Client contract implemented, requires approved factory-only bridge and physical validation |
| Device Manager upload | Persistent queue and idempotent contract tested against fixture; dedicated ingestion API required |
| Windows | Install/start/package scripts provided; target hardware execution not verified |
| Retention | Configuration recorded; no automatic deletion (intentional until retention policy is approved) |
| Barcode, automatic LAN scanning, manufacturer verification | Manual serial registration including barcode keyboard-wedge input; discovery and verified manufacturer profiles not implemented |
| Recovery | Interruption marked blocked, controller quarantined from physical runs after uncertain cleanup; manual reconciliation required, no unsafe automatic destructive retry |

The application is **not yet a production factory acceptance release**. No physical NX400 or Waveshare converter was attached. The default physical session intentionally refuses unknown or unsafe integrations. A blocked module remains blocked; a disabled module remains skipped. Software mode cannot approve a customer delivery. Generic profiles are not manufacturer-specific certifications.

## Source/API review
The existing NX400 Edge Controller source (`Nexa Edge Controller source`, release 5.9.4) and the saved Device Manager v1.0.0 source were reviewed. The current interfaces are session/CSRF based, and a dedicated session-scoped QA provisioning/cleanup or immutable QA-report ingestion API was not found. This archive does not modify either existing system. See [docs/INTEGRATION.md](docs/INTEGRATION.md) for concrete current paths and the proposed fail-closed API contracts.

## Developer setup

```bash
python -m venv .venv
# Activate the environment using the appropriate OS command
python -m pip install -r requirements.txt
cd frontend && npm ci && npm run build && cd ..
PYTHONPATH=backend python -m nexa_qa
```

API schema: http://127.0.0.1:8765/docs (the authenticated API still requires the bearer token). `/api/live` is an authenticated WebSocket; first client frame is the bearer token. UI uses authenticated WebSocket updates with periodic polling fallback.

Tests:
```bash
PYTHONPATH=backend python -m unittest discover -s tests -v
cd frontend && npm run build
```
On PowerShell use `$env:PYTHONPATH = "backend"`. Browser smoke test instructions are in the frontend's Playwright configuration; run against a clean isolated test data dir.

The database is created/migrated automatically using idempotent schema initialization; Windows default data directory is `%LOCALAPPDATA%\Nexa\QAManager`. Set `NEXA_QA_DATA` before launch to use another location. Make local backups while the server is stopped (copy the complete data folder, including database and reports). Do not copy live WAL databases unsafely. Restore by stopping the server and validating the backup in a separate data directory.

To prepare the initial Git repository:
```bash
git init -b main
git add .
git commit -m "Initial Nexa QA Manager engineering preview"
# Create an empty private repository named nexa-qa-manager in your GitHub account.
git remote add origin https://github.com/YOUR-ACCOUNT/nexa-qa-manager.git
git push -u origin main
```
A GitHub Actions Windows software-check workflow is included. The combined project now resides in Setup_QAManager.

## Next physical validation
See [docs/FACTORY_VALIDATION.md](docs/FACTORY_VALIDATION.md). Confirm NX400 revision and port inventory before touching devices. Begin with one uncommissioned controller and one USB-to-RS485 adapter. Expand only after measuring real polling latency, reliability, USB hardware capacity, and controller/host load. Do not connect commissioned customer controllers to the QA network.
