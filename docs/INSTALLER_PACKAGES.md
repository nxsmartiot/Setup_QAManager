# Reviewed package installation and staging

The setup manager has a separate immutable, local package catalogue. Package files are
**not** included in this repository. Use independently reviewed vendor artifacts, your
authorized Git release exports or your own approved release server. Never commit private
controller code, package archives, repository tokens, or production credentials.

## Sources and prerequisites

- **Offline / private Git release:** a release engineer exports a previously approved
  release artifact using the authorized existing Git workflow, and places it in the
  workstation's configured package inbox. This application does not clone private
  repositories or acquire Git credentials.
- **Local folder:** place reviewed artifacts below the configured package inbox
  (by default, `package-inbox` inside the QA workstation's data folder). The import
  request accepts a relative subfolder such as `release-594`, not an absolute
  filesystem path. Symlink files/folders and parent traversal are rejected.
- **HTTPS artifact server:** the workstation administrator must configure exact
  allowed artifact hosts before startup (the application integration uses
  `NEXA_APPROVED_PACKAGE_HOSTS`). Each manifest artifact requires the exact
  HTTPS URL, byte size, and SHA-256. Redirects, URL credentials, signed-query
  URLs, proxies, and certificate bypasses are prohibited. When a private server
  requires credentials, retrieve the reviewed artifact separately through the
  organization's authorized workflow and import local bytes. No external
  connection is made during offline package installation.
- All artifact bytes must have been reviewed independently. A SHA-256 **pins**
  content, but does not establish a publisher's identity or prove software is safe.
  Obtain expected hashes through a trusted release process, check publisher
  signatures independently when available, and review Debian maintainer scripts
  and the complete application bundle before import/approval.

Use a factory-authorized, uncommissioned NX400 only. The transport must already
have authenticated and verified the controller identity. The package installer
rechecks the connected Debian architecture (`dpkg --print-architecture`) and
`/etc/os-release` against both the target inventory and manifest. Incorrect
hardware, release, identity or commissioning state blocks a transaction.

## Manifest version 1

Example (illustrative fields: replace the byte size, version and placeholder
SHA-256 with verified values; this is not a real vendor artifact):

```json
{
  "schema_version": 1,
  "id": "tailscale-reviewed-arm64-example",
  "name": "Tailscale reviewed offline package",
  "version": "REPLACE-WITH-REVIEWED-VERSION",
  "kind": "debian",
  "component": "tailscale",
  "architecture": "arm64",
  "os_id": "ubuntu",
  "os_versions": ["22.04"],
  "services": ["tailscaled.service"],
  "artifacts": [
    {
      "name": "tailscale_reviewed_arm64.deb",
      "sha256": "REPLACE-WITH-TRUSTED-64-LOWERCASE-HEX-SHA256",
      "size": 12345,
      "package": "tailscale",
      "version": "REPLACE-WITH-REVIEWED-DEB-VERSION",
      "architecture": "arm64"
    }
  ]
}
```

On Windows, calculate the local byte size and hash with PowerShell for
comparison against the independently trusted release record:

```powershell
(Get-Item .\tailscale_reviewed_arm64.deb).Length
(Get-FileHash .\tailscale_reviewed_arm64.deb -Algorithm SHA256).Hash.ToLowerInvariant()
```

For a Debian package, use the actual metadata from the approved release.
`dpkg-deb --field FILE Package`, `Version` and `Architecture` are
checked again on the target before installation.

Manifest rules:

- `schema_version` is exactly 1. Each `id` is unique and permanent. The
  catalogue refuses to replace an existing ID with different metadata or
  artifacts. Create a new ID for a new reviewed release.
- `kind`: `debian` or `application_bundle`.
- `component`: `tailscale`, `zerotier`, `dependency`, or
  `nexa_application`.
- `architecture` is the exact expected Debian architecture; individual
  Debian artifacts must match this architecture or be architecture `all`.
- Require explicit OS ID/release, artifact size, 64-character lowercase
  SHA-256 and safe basename. Up to 32 artifacts per package; maximum one
  GiB per file and two GiB combined. The bundle archive also has an expanded
  size and member-count limit.
- `services` is a list of expected systemd service names. Tailscale
  requires the `tailscale` package and `tailscaled.service`; ZeroTier
  requires `zerotier-one` and `zerotier-one.service`.
- `url` is optional per artifact for approved pinned HTTPS retrieval.
  It must not contain a secret or query string.
- No executable commands, arbitrary environment strings, password,
  Git token, remote shell script URL, or unreviewed command fields.
- Application archive types: `.tar`, `.tar.gz`, `.tgz`, `.tar.xz`,
  `.txz`, `.tar.bz2`, and `.zip`. Archive links, path traversal,
  special files, privileged mode bits, duplicate paths, encrypted ZIP members
  and file/directory conflicts are rejected. Archive extraction occurs only
  for the explicitly supported managed upgrade.

## Installing reviewed Debian releases

The factory operator explicitly approves staging/installation. The app:

1. Re-verifies the local immutable catalogue manifest and artifact size/hash.
2. Verifies the connected target OS ID, version and architecture.
3. Creates a unique owner-only `/var/tmp/nexa-qa-XXXXXXXXXXXX` directory.
4. Transfers the artifact by SFTP, then verifies target SHA-256 and byte size.
5. Checks every Debian package's name, version and architecture using
   `dpkg-deb` on the target.
6. If stage-only is selected, stops without executing an installer.
7. For an explicitly approved install, requires root SSH access and a clean
   `dpkg --audit`. Executes only a local, noninteractive
   `dpkg --install` command over the reviewed set, not an apt upgrade,
   auto-fetch or remote shell pipeline.
8. Verifies package status and exact version/architecture using `dpkg-query`,
   verifies expected service states using `systemctl show`, and checks
   `dpkg --audit` again.

Debian packages can contain privileged maintainer scripts and can start or restart
services. The application does not sandbox those package scripts; trust/review
the full artifact, including maintainer scripts. Missing dependencies or package
manager errors require operator reconciliation, not automatic internet
installation. Prepare a reviewed offline dependency set in advance.

Tailscale and ZeroTier installation does **not** enroll or authenticate the
controller into a VPN. No `tailscale up`, auth key, ZeroTier network join,
device reboot, or automatic OS upgrade is performed. An active service proves a
process state, not successful VPN enrollment or field communication.

## Nexa application releases

### Managed 5.9.3 → 5.9.4 only

From the reviewed Edge Controller source, the known managed upgrade is
`deploy/upgrade-v5.9.4.sh` with `deploy/upgrade-v5.9.4.py`. The native
wrapper defaults to preview and accepts only the documented explicit apply
confirmation. This specific workflow targets an existing managed 5.9.3
installation, not a fresh controller. The reviewed upgrade reuses installed
dependencies and native executables and preserves existing persistent
configuration.

Use a single approved release archive, with manifest:

- `kind: "application_bundle"`, `component: "nexa_application"`,
  `version: "5.9.4"`, and `installer: "managed_594"`.
- `entrypoint: "deploy/upgrade-v5.9.4.sh"` (or exactly one archive root
  directory followed by that path).
- `entrypoint_sha256: "1f2268c5f12018e140fe25bc7f57b9ccecdb4cc908889b40b622d22ed2e3498d"`.
- Full archive SHA-256 and size from the trusted release record.
- The adjacent Python implementation must have SHA-256
  `0f0c2a681b6e1e2c84db73ef33bd81bd42066a7f32be2f41df2f262b7d1aec52`.
  Both source hashes are fixed in the application; changing the manifest
  cannot substitute a different wrapper or Python implementation.

The controller must report an active `nexa-web.service`, a canonical known
managed working directory (`/data/Nexa` or `/data/EdgeController/Nexa`) and
package version exactly 5.9.3. After SFTP, target hashes are rechecked;
the validated archive is extracted into the private staging directory and
both reviewed entry files are rehashed. It first calls the wrapper without
apply arguments. Only after successful preview, explicit operator approval,
and a cancellation checkpoint may it call the fixed command:

```
/bin/bash ./deploy/upgrade-v5.9.4.sh --apply --confirm UPGRADE-NEXA-594
```

The application validates actual version 5.9.4, active nexa-web.service
and the same managed directory afterward. This does **not** prove protocol
functionality, successful field commissioning or QA approval. Those require
the separate test run and evidence.

### Fresh / other application install

If the package declares `installer: "stage_only"`, omits `installer`, or
represents a fresh install without the reviewed managed 5.9.3-to-5.9.4
contract, the application only validates and stages it. **No installation
command is inferred from an archive's readme, script names or manifest
entrypoint.** The result is `Staged`, not `Installed`. A new reviewed
factory/fresh setup contract must be implemented and authorized before
executing it.

## Result interpretation and recovery

- **Installed:** installation transaction returned successfully, actual
  versions/status and required service state verified. No automatic VPN
  enrollment, QA approval or device delivery authorization.
- **Staged:** verified artifact uploaded, but no installation performed.
- **Blocked / Failed:** approval, identity, input, policy or SSH prerequisite
  did not complete. No installer started unless stated otherwise.
- **Cancelled:** stopped at a safe checkpoint before starting installation.
  Cancellation during a package-manager or managed upgrade action is deferred;
  the tool never intentionally kills dpkg midway.
- **Needs review:** an installation began but confirmation failed, or service
  state is not active. A timeout/disconnection may leave the target
  transaction running or partially complete. Reconcile target state and
  backups manually before retrying. Never mark blocked/unknown states as
  passed.

The unique target staging directory is retained for audit and reconciliation.
Review it against the exact run ID and remove only that run's staging files
after operator confirmation, once the target's release and backup state are
known. There is no broad recursive cleanup, maintenance erase, automatic
reboot, or retry over an uncertain package transaction.

## Validation status

All development tests use an in-process mock SSH transport and fixture
bytes. No live NX400, official package or production release has been
installed by the development environment. Test on an isolated factory
controller before operational use.
