# NX400 and Device Manager integration boundaries

## Current code review

The integration review uses the accessible **Nexa Edge Controller** source (reported version 5.9.4) and the saved **Nexa Device Manager v1.0.0** project source. Neither repository is modified by this delivery, and no device is connected to the development environment.

### NX400 Edge Controller

Observed endpoints include:

- Session-based authentication with CSRF protection: `POST /api/auth/login`.
- Public health/liveness endpoints.
- Read endpoints: `GET /api/system/version`, `/api/about`, `/api/monitoring`, `/api/options`, `/api/ports`, `/api/licensing`, `/api/cellular/status`, `/api/network/status`.
- Device CRUD under `/api/devices`.
- Device import preview/apply under `/api/devices-import/preview` and its apply endpoint.
- Backup creation `POST /api/backups`, with protected backup access.
- Configuration transfer into an empty target.

The existing generic CRUD and import APIs are **not** sufficient evidence of a session-scoped factory QA transaction. The review did not establish an authenticated serial-checked, atomic QA namespace, cleanup preview, and verified restore contract. **Do not map generic device delete, direct database operations, or maintenance erase actions to QA cleanup.** A minimal factory-only bridge or new EC integration endpoints need review, authorization, and physical testing. The EC uses session / CSRF authentication, while the adapter below intentionally targets a proposed narrow bearer-authenticated contract; it is not a drop-in wrapper for current EC APIs.

### Nexa Device Manager

Observed `server/app.js` includes `POST /api/login` (session auth and CSRF), `/api/bootstrap`, device creation/update at `POST/PATCH /api/devices`, device import/export, and lifecycle/command/release/deployment/user functionality. The current schema does not expose a dedicated immutable QA session/report history ingestion API. Do not use arbitrary device PATCH to upload a test or overwrite historical delivery evidence.

A QA history endpoint, dedicated service authentication, and append-only revision storage are proposed. Neither the NX400 nor Device Manager adapter can be assumed connected until these contracts have been implemented, reviewed, and explicitly configured.

## Proposed QA integration contract

`backend/nexa_qa/adapters.py` is a default-blocked, HTTP JSON adapter. It only uses explicitly mapped relative endpoint paths. It accepts TLS endpoints with normal certificate verification; plain HTTP is allowed only for an explicitly enabled loopback test fixture. No credentials are embedded in the code, URL, or configuration. An independently configured dedicated environment variable of the form `NEXA_<NAME>_QA_TOKEN` provides the bearer token, and redirects are disabled to prevent accidental forwarding of credentials.

The following configuration is illustrative. **These paths are proposed handles, not existing EC endpoints.** Configure only after the bridge is implemented.

```json
{
  "base_url": "https://nx400-factory-bridge.example.invalid",
  "token_env": "NEXA_NX400_QA_TOKEN",
  "factory_authorized": false,
  "endpoints": {
    "identity": {"path": "/qa/identity", "method": "GET"},
    "backup": {"path": "/qa/backup", "method": "POST"},
    "configure": {"path": "/qa/configuration", "method": "POST"},
    "readings": {"path": "/qa/readings", "method": "GET"},
    "metrics": {"path": "/qa/metrics", "method": "GET"},
    "cleanup_preview": {"path": "/qa/cleanup-preview", "method": "GET"},
    "cleanup": {"path": "/qa/cleanup", "method": "POST"},
    "verify_cleanup": {"path": "/qa/verify-cleanup", "method": "GET"}
  }
}
```

Each mapping may also be a path string (safe default method). Build a dedicated bridge on the factory workstation or a narrow factory-auth service on the controller. Require a factory authorization flag and ensure the device itself reports `commissioned: false` and exact registered serial. The remote service must enforce this condition too, atomically with mutations; client verification alone is not sufficient.

| Operation | Required response/evidence |
|---|---|
| identity (GET) | `{"serial":"...","commissioned":false}` plus hardware/software identity and authenticated identity provenance. |
| backup (POST) | Accept `session_id`; return matching `session_id` and immutable `backup_id`. Backup must exclude plaintext secrets from ordinary QA evidence and be protected at rest. |
| configure (POST) | Accept `session_id`, `backup_id`, `devices`; return same session ID and `configured:true`. Store resources in a dedicated QA namespace; return server-tracked resource IDs. Refuse conflicts with non-QA resources. |
| readings (GET) | Accept session ID; return matching `session_id` and a `readings` array from **controller outputs**, not simulator outputs. Include device/field identifiers, values, units, controller timestamps and quality. |
| metrics (GET) | Authenticated device metrics with units, timestamps, and provenance. |
| cleanup_preview (GET) | Matching session ID and backup, `session_only:true`, immutable `preview_id` and `resources` array. Do not include production resources. |
| cleanup (POST) | Accept exact session/backup/preview IDs and `session_only:true`; clean only authorized QA resources, restore exact original configuration; return matching ID and `cleaned:true`. |
| verify_cleanup (GET) | Return session ID, `temporary_resources_remaining:0`, `configuration_restored:true`, `identity_unchanged:true`. Requires independent configuration comparison. |

The adapter rejects mutation without a verified backup and cleanup without a verified preview. The process must persist backup/preview identifiers in trusted local run evidence (never rely on browser/operator input) and re-check identity during recovery. A process crash is **not** proof of cleanup.

Supplemental read-only observation methods can be explicitly mapped using operations such as `service_health`, `logs`, `network`, `cellular`, `wifi`, `storage`, `license`, `usb`, `hardware`, `mqtt`, `database`, `web`, `api`, `performance`, `serial_ports`, `buffering`, `time_sync` and `reboot_status`. These never perform control actions. For mutation scenarios such as a reboot or disconnection, a dedicated, separately authorized QA contract is required.

The controller must collect physical readings and prove freshness and values independently. Merely accepting a register map, emitting a protocol response, or returning a service health status is not independent reading evidence.

### Device Manager ingestion (proposed)

```json
{
  "enabled": false,
  "base_url": "https://device-manager.example.invalid",
  "token_env": "NEXA_DM_QA_TOKEN",
  "endpoints": {
    "sync": {"path": "/qa/session-ingest", "method": "POST"}
  }
}
```

A completed historical session should be accepted by the ingestion service with fields:

- Session ID, serial and internal device number.
- Firmware and application version; completed test date, run state, evidence scope, and result. Incomplete/blocked sessions remain incomplete; unverified results are non-factory evidence.
- Approval state and authenticated engineer.
- Report reference; attachments with filename, SHA-256 and base64 content.
- Stable `Idempotency-Key` header for exact run/approval revision retries.

Response must include matching `session_id` and `accepted:true`. The server must verify attachment checksums, enforce an attachment size policy, authorize the service against inventory permissions, and use a unique idempotency key. A later approval revision receives a distinct key and should create a new historical record rather than overwrite prior evidence. The QA Manager keeps original local reports; synchronization must not silently drop history or transform rejected/blocked checks to passing outcomes. Retry only failed queued attempts with the same immutable payload.

## Physical acceptance

After the contracts are reviewed and deployed, use one factory-only NX400 on an isolated lab network. Validate authenticated identity, then backup, create a small temporary profile, read actual controller data, preview cleanup, restore and independently compare the before/after configuration. Do not use a commissioned customer device. Confirm that mismatched identity, a missing backup, mismatched session scope, expired credentials and failed cleanup are blocked. Then validate the Windows COM port mapping, electrical settings, bus termination, real adapter channel capacity, and controller-specific serial polling intervals before increasing load.

No customer certificate may be generated from a software-only run, a blocked mandatory test, missing independent controller evidence, unsuccessful cleanup, or absent authorized approval. A certificate is an internal QA indication, not a third-party regulatory certification or digitally signed document.
