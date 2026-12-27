# Nexa Setup & QA Manager

**Version 0.3.1 — advanced installation workflow, software-validated factory workstation preview.**

One Windows laptop application for **NX400 commissioning, authorized software installation, and quality assurance**. The original QA application is retained. Installation history and QA history share the same local authenticated workstation and SQLite database.

> No physical NX400 was connected during development. Do not treat simulated/mocked installation or QA tests as production acceptance. The guarded installer will refuse unsupported network managers, pre-existing ambiguous bridge configurations, wrong identity, package mismatch and incomplete recovery.

## Windows installation

1. Install Python 3.12 (64-bit). Install Node.js 22+ if building the frontend from GitHub source instead of the prebuilt ZIP.
2. Extract the Windows package, or clone the repository into your local folder:
   ```powershell
   git clone https://github.com/nxsmartiot/Setup_QAManager.git
   cd Setup_QAManager
   ```
3. From the project folder:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Install-Windows.ps1
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Start-Windows.ps1
   ```
4. Open **http://127.0.0.1:8765**, create a local administrator (12+ character password), and select **Device Setup**. The app binds loopback only; every privileged setup operation requires the local admin role.

First installation may need internet for Python/Node dependencies. Use Package-Windows.ps1 -IncludeWheelhouse on a compatible connected machine to prepare an offline Python package cache. Normal setup/QA can operate offline using staged, locally supplied release files.

## Upgrade an existing workstation

Stop the running app and back up its complete local data directory. From the same checked-out folder, pull the approved release, rerun `Install-Windows.ps1 -RebuildFrontend` (if installing directly from Git source) and `Start-Windows.ps1`. An offline prebuilt ZIP must already include the matching current frontend/dist. Use the same Windows user/data directory. The additive SQLite migration preserves the existing controller, installer, QA and report history. No database reset is required.

Select **Advanced one-click factory installation** in Device Setup. Prepare the dedicated laptop Ethernet adapter, select a reusable profile, inspect the actual factory device, select the mapped ports and signed package requirements, enter the new password, and review the plan. The advanced launch rotates the password, stages and verifies network changes, automatically attempts reconnection, verifies storage/internet, applies signed cached packages, checks registration/license via explicit mapped APIs, verifies the selected VPN and service startup, and (when enabled) reboots and verifies a new boot identity. Missing mandatory prerequisites block launch; failed checks block QA handoff. Existing guided installation remains available.

Read [Advanced one-click installation](docs/ADVANCED_INSTALLATION.md) for wiring, signed software preparation, exact Device Manager contract, recovery, and outstanding physical validation.

## Factory defaults and physical network

| Function | Default / approach |
|---|---|
| Factory controller | 192.168.1.1, SSH port 22, root username |
| Hostname | nexa-400 (valid Linux DNS label) |
| Service interface | 10.250.250.1/24, static, isolated, no default gateway or DHCP server |
| Laptop service access | Configure a different unused IP, e.g. 10.250.250.2/24, without a gateway on that test-only NIC |
| Other three Ethernet interfaces | Explicit operator physical mapping, bridge with DHCP client, upstream route/DNS, STP; never assumes interface names |
| DHCP | Upstream router may lease an address to the bridge; bridge passes local Ethernet traffic between ports |
| Internet | Via a verified upstream link; no guarantee until a DHCP lease, route and actual internet connectivity are tested |
| Credentials | Enter current root password at runtime. Mandatory individual password rotation before network changes in advanced mode; optional late rotation in legacy mode. Never committed or saved in application history. |

Do not connect multiple controllers sharing the factory/service IP to the same Ethernet segment simultaneously. For parallel installation use isolated network segments or distinct service addresses and verify physical cabling. Never rely on an interface name as a printed chassis-port label.

## Legacy guided installation workflow

1. Connect one uncommissioned NX400 to an isolated factory bench; confirm the physical label and factory IP.
2. Inspect the SSH host-key fingerprint, verify it independently, then enter the current password. The authenticated connection uses the pinned key; a mismatch never sends credentials.
3. Read-only inventory: physical interfaces and MACs, OS, systemd network manager, current routes, storage, installed architecture, selected service and VPN state. Identify the printed service-port label and corresponding Linux interface; do not guess.
4. Select hostname, network configuration, three LAN bridge ports, optional deployment packages, and root password rotation. Preview all changes, then confirm the exact physical serial and factory-only operation.
5. Apply hostname, stage the network transaction with controller-side rollback *before* changing settings, and reconnect at 10.250.250.1. The application waits for an explicit confirmation, after checking the same host key, identity, static IP and bridge. If not confirmed, controller-side rollback is expected. Recovery must be independently verified.
6. Upload locally approved and checksum-pinned packages. Offline Debian packages are checked against controller OS/architecture and observed installed versions/services. Supply all necessary dependencies together. No automatic internet package upgrade, reboot or VPN enrollment.
7. Install recognized managed application updates only when their reviewed prerequisites match. Generic/fresh application bundles are safely staged, not blindly run. See [package workflow](docs/INSTALLER_PACKAGES.md).
8. Optionally rotate the root password using SSH stdin; verify a fresh login with the new credential. Store the password in your own secure vault, not the application.
9. Review final inventory and installation evidence, then hand off a successfully completed setup to the QA module. Installation and QA approval remain separate.
10. Use Setup History to inspect progress, actual stage status, stored timestamps, errors and recovery. Read-only refresh requires fresh credentials. Uncertain operations quarantine the controller until manual recovery is explicitly reconciled and authenticated.

The service/IP/port changes are deliberately conservative: supported systemd-networkd configurations only, strict physical-port detection, matching network file and route checks, temporary rollback timer and persistent boot recovery service. Existing bridge/bond/VLAN membership or ambiguous network managers require a model-specific migration plan. Linux network behavior, rollback after actual physical interruption, and reboot recovery remain to be validated on a real controller.

## Software sources

- **Local folder**: put authorized release files inside the package inbox shown in Software Packages, import a manifest of exact files and SHA-256/size/OS/architecture/version. The catalog stores immutable verified copies.
- **Authorized HTTPS**: configure approved hosts via NEXA_APPROVED_PACKAGE_HOSTS when starting the local service. Explicit artifact URL, size and pinned SHA-256 required; no redirects or source credentials in manifests; exact-host bearer authentication via runtime environment is supported for signed packages. Use trusted independently supplied digest values.
- **Private Git release**: authenticate an approved GitHub CLI account separately; download a specific release tag and explicitly named assets into the local inbox (see scripts/Fetch-Release.ps1). Import the manifest from those assets. The manager does not pull an unpinned branch, execute arbitrary repo code as root, or retain Git credentials.
- **Tailscale / ZeroTier**: use approved Debian artifacts and dependencies matching controller architecture/OS. Verify installed packages and required services. VPN network enrollment and account authorization are separate manual operations; no API keys embedded.
- **Application release**: the reviewed managed 5.9.3→5.9.4 upgrade contract is supported only with exact trusted archive and reviewed script checksums, managed directory and existing version, default-preview followed by explicitly approved apply. Fresh bare-device app installation is not assumed; supply a reviewed factory installer specification/package.

## Manual Modbus RTU bench

Open **Modbus RTU Bench** to simulate virtual meters on each Waveshare COM channel independently, even before a dedicated NX400 QA API is deployed. The NX400 sends real Modbus requests and the PC responds with encoded readings and CRC. A generic electricity profile includes an exact configurable line-line voltage (default 400 V) at zero-based FC03 register 120 (Float32, 2 words, big-endian). Live counters show received requests and responses sent to the adapter; these are not official QA approval results. See [RTU bench wiring and procedure](docs/RTU_BENCH.md).

## QA workflow retained

The same app includes all original software QA modules: local Modbus TCP with 600 virtual-device software coverage, RTU frame and optional physical serial tests, generic meter/BMS profiles, scenario simulation, independent concurrent runs, controller management, performance monitoring, PDF/Excel/JSON reports, approval gates, and Device Manager synchronization contract.

Factory hardware approval requires independently verified physical controller evidence, all mandatory passing checks and verified cleanup. Installation completion is not certification. Existing Edge Controller and Device Manager APIs still need their dedicated scoped QA bridge and history ingestion endpoint; real/hybrid and BACnet physical verification are pending. Read [QA workflow](docs/QA_WORKFLOW.md), [integration contract](docs/INTEGRATION.md) and [factory validation checklist](docs/FACTORY_VALIDATION.md).

## Security and limitations

- Run one local instance, on a trusted QA workstation. Restrict filesystem access to its data directory and release inbox. Do not expose the dashboard to the LAN or internet.
- Never commit factory/device credentials, VPN tokens, production data, signed/customer releases, key material or live logs. The repository is sanitized source only.
- Network changes and package maintainer scripts have privileged effects; use reviewed artifacts and a factory-only isolated bench. No blind interface migration, OS upgrade, disk repartition, flash, reset or customer device modification. Advanced reboot is an explicitly selected and verified step.
- Supporting package artifacts and credentials are supplied by the operator. Unknown application bundles and failed/blocked modules cannot count as installed/approved.
- Advanced progress represents completed/not-applicable checks; legacy progress represents terminal stage counts and individual evidence, not synthetic percentages or fabricated hardware success. Stop/cancel is honored at safe boundaries, not during dpkg; partial state must be reconciled before retesting.
- Test fixtures use mocked SSH and no hardware. See [validation](docs/VALIDATION.md).

## Development

```bash
python -m venv .venv
# Activate the environment for your OS, then:
pip install -r requirements-dev.txt
cd frontend && npm ci && npm run build && cd ..
PYTHONPATH=backend python -m nexa_qa
PYTHONPATH=backend python -m pytest -q
```

Use `$env:PYTHONPATH = "backend"` in Windows PowerShell. Local API documentation: http://127.0.0.1:8765/docs. Default data: %LOCALAPPDATA%\Nexa\QAManager (existing QA database and history preserved with a schema migration). Stop the server before taking a full data-folder backup. No credentials, runtime database or downloaded artifacts are included in source control.

A GitHub Actions workflow verifies software on Windows. Browser tests use Playwright; the installer wizard test uses explicit mocked API responses and is not physical acceptance.
