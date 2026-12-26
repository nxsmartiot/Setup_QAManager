# Validation — 25 December 2026

**Software preview only; no physically connected NX400, no official release package installation and no live VPN enrollment.**

## Results
- Python unittest suite: **56 passed, 0 failed** (development environment, Python 3.12).
- Installer network tests: pinned SSH key check before authentication, inventory parsing, explicit port mapping, uncertain/unsupported topology refusal, service isolation, DHCP bridge route/overlap checks, generated Bash syntax, staged apply, rollback and confirmation guards. Mocked SSH, not physical.
- Package tests: 11 checks including immutable catalog, local path confinement, checksum/size verification, constrained HTTPS downloads and redirect refusal, safe archive validation, remote rehash, OS/architecture metadata, approved offline Debian commands, service postchecks, and recognized managed upgrade prereq/preview/apply with fixed reviewed hashes. No actual controller package installed.
- Combined application backend fixture: controller authentication, explicit confirmation, staged network reconnection, password rotation without persistence, progress, handoff, cancellation/quarantine, public target block and validation redaction.
- Existing QA tests: 600 local virtual Modbus TCP unit reads across 3 endpoints, register/data formats, RTU frame/CRC, generic data physics, scenarios, concurrent test sessions and certificate refusal. Not physical hardware throughput or acceptance.
- Production React/TypeScript/Vite build: passed.
- Playwright: **2 passed**. Installation wizard used intercepted API fixtures to exercise consent, mapping, progress, network confirmation and QA handoff. Actual local QA test used the running FastAPI backend, registered a lab record, ran local Modbus TCP software simulation, and downloaded a genuine detailed PDF. No physical test approval.

## Bench checks still required
1. Windows setup installation and actual Paramiko connection to the factory IP.
2. Confirm the NX400 revision and exact printed Ethernet-port mapping. Test only an isolated uncommissioned unit.
3. Verify network manager compatibility and actual version-specific configuration. Test service-IP reconnect, bridge DHCP route/DNS, cable-disconnect rollback and controlled power-cycle recovery.
4. Supply trusted matched offline Debian files and all dependencies; test actual Tailscale/ZeroTier package/service verification. No automatic enrollment.
5. Validate existing managed application upgrade on a 5.9.3 lab device and verify rollback. Fresh factory application installation requires a vetted installer contract.
6. Validate real USB/RS485, BACnet/IP, physical controller data, dedicated QA API, device-manager ingestion and customer certificate gating.
7. Calibrate multi-controller and serial-channel capacity on the actual workstation.

## 26 December 2026 — v0.3.0 in-place upgrade

- Python/Pytest: **63 passed; 0 failed** (3 unittest subtests passed). This includes the previous 56 tests, plus 7 advanced checks: Ed25519 signed import/cache/tampering, strict profile fields, installation PDF/report projection, mandatory-package preflight block before remote mutation, automatic pinned reconnect after password rotation, profile credential rejection/device-ID removal, and resumed package checkpoint verification without repeating device mutations. All controller actions use mock fixtures; two dependency deprecation warnings do not represent failed tests.
- React/TypeScript/Vite production build: passed.
- Playwright: **2 passed**, using a temporary Chromium executable in the development environment. Existing installer consent/map/handoff and local QA software simulation/PDF export passed. No real controller, Windows adapter, physical RS485 or VPN/cloud endpoint was accessed.
- New SQLite table is additive; existing data paths and controller/session/job structures remain compatible.
- Advanced real-device commissioning remains unqualified pending the checklist and deployment inputs in [ADVANCED_INSTALLATION.md](ADVANCED_INSTALLATION.md). In particular, Windows adapter commands, actual reboot recovery, signed release installation, registration/license acknowledgments, security policy, VPN enrollment, and partition requirements must be checked on the physical bench.
