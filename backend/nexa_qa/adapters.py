"""Explicit, fail-closed integration adapters.

No live endpoints are assumed. Map only reviewed, authenticated controller APIs
using INTEGRATION.md. The adapter's response format is an integration contract,
not a statement about an installed NX400 release.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx


class AdapterBlocked(RuntimeError):
    """Operation cannot safely be executed."""


def _is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class ExplicitAdapter:
    def __init__(self, config: dict | None = None, *, client=None):
        self.config = dict(config or {})
        self._owns_client = client is None
        self._client = client
        self._base_url = self.config.get("base_url", "")
        self._endpoints = self.config.get("endpoints") or {}

    def _validated_base(self) -> str:
        try:
            parts = urlsplit(self._base_url)
            if (
                parts.scheme not in {"https", "http"}
                or not parts.hostname
                or parts.username
                or parts.password
                or parts.query
                or parts.fragment
                or "\\" in self._base_url
            ):
                raise ValueError
            if parts.scheme != "https" and not (
                self.config.get("allow_loopback_http") and _is_loopback(parts.hostname)
            ):
                raise AdapterBlocked("TLS required; HTTP permitted only for explicit loopback fixtures")
            return self._base_url.rstrip("/")
        except (ValueError, TypeError):
            raise AdapterBlocked("Missing or invalid integration base URL") from None

    def _endpoint(self, operation: str, default_method: str) -> tuple[str, str]:
        entry = self._endpoints.get(operation)
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict):
            raise AdapterBlocked(f"No reviewed endpoint mapped for {operation}")
        path = entry.get("path", "")
        method = str(entry.get("method", default_method)).upper()
        if not isinstance(path, str):
            raise AdapterBlocked(f"Invalid mapped path for {operation}")
        parts = urlsplit(path)
        if (
            not path.startswith("/")
            or path.startswith("//")
            or "\\" in path
            or "%" in path
            or any(part in (".", "..") for part in parts.path.split("/"))
            or parts.scheme
            or parts.netloc
            or parts.query
            or parts.fragment
            or method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}
        ):
            raise AdapterBlocked(f"Invalid mapped path or method for {operation}")
        if default_method == "GET" and method != "GET":
            raise AdapterBlocked(f"Read-only operation {operation} must use GET")
        if default_method != "GET" and method == "GET":
            raise AdapterBlocked(f"Mutation {operation} must not use GET")
        return method, path

    def _headers(self) -> dict:
        token_env = self.config.get("token_env")
        if (
            not isinstance(token_env, str)
            or not re.fullmatch(r"NEXA_[A-Z0-9_]+_QA_TOKEN", token_env)
            or not os.getenv(token_env)
        ):
            raise AdapterBlocked(
                "Authenticated QA token unavailable; use a dedicated NEXA_<NAME>_QA_TOKEN environment variable"
            )
        token = os.environ[token_env]
        if any(c in token for c in "\r\n"):
            raise AdapterBlocked("Invalid token")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    async def _request(self, operation: str, payload=None, *, default_method="GET", extra_headers=None):
        method, path = self._endpoint(operation, default_method)
        url = self._validated_base() + path
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=20.0,
                follow_redirects=False,
                verify=True,
                trust_env=False,
            )
        kwargs = {"headers": headers, "follow_redirects": False}
        if payload is not None:
            if method == "GET":
                kwargs["params"] = payload
            else:
                kwargs["json"] = payload
        try:
            response = await self._client.request(method, url, **kwargs)
            response.raise_for_status()
            result = response.json()
        except httpx.HTTPStatusError as exc:
            # Do not include remote response bodies or credentials in logs.
            raise AdapterBlocked(f"{operation}: HTTP {exc.response.status_code}") from None
        except (httpx.HTTPError, ValueError):
            raise AdapterBlocked(f"{operation}: API unavailable or invalid response") from None
        if not isinstance(result, dict):
            raise AdapterBlocked(f"{operation}: expected a JSON object")
        return result

    async def close(self):
        if self._owns_client and self._client is not None:
            await self._client.aclose()
            self._client = None


def _session_id(session_id: str) -> str:
    if not isinstance(session_id, str) or not session_id or len(session_id) > 128:
        raise AdapterBlocked("A valid QA session identifier is required")
    if not all(c.isalnum() or c in "-_" for c in session_id):
        raise AdapterBlocked("Invalid QA session identifier")
    return session_id


class NX400Adapter(ExplicitAdapter):
    """Contract adapter. Every mutating call is identity checked and QA scoped."""

    def __init__(self, config=None, expected_serial="", *, client=None):
        super().__init__(config, client=client)
        self.expected_serial = str(expected_serial or "").strip()
        self._backups: dict[str, str] = {}
        self._previews: dict[str, str] = {}

    async def identity(self):
        data = await self._request("identity")
        if not self.expected_serial:
            raise AdapterBlocked("Registered serial number missing")
        serial = str(data.get("serial") or "").strip()
        if not serial or serial != self.expected_serial:
            raise AdapterBlocked("Authenticated controller identity does not match registered serial")
        return data

    async def _factory_guard(self):
        if self.config.get("factory_authorized") is not True:
            raise AdapterBlocked("Factory-test authorization is not configured")
        identity = await self.identity()
        if identity.get("commissioned") is not False:
            raise AdapterBlocked("Controller must explicitly report commissioned=false")
        return identity

    @staticmethod
    def _assert_scoped(data: dict, session_id: str, *, extra=None):
        if data.get("session_id") != session_id:
            raise AdapterBlocked("Controller response is missing matching QA session scope")
        if extra is not None and not extra(data):
            raise AdapterBlocked("Controller did not confirm the requested safe operation")

    async def backup(self, session_id):
        sid = _session_id(session_id)
        await self._factory_guard()
        data = await self._request("backup", {"session_id": sid}, default_method="POST")
        self._assert_scoped(data, sid, extra=lambda d: bool(d.get("backup_id")))
        self._backups[sid] = str(data["backup_id"])
        return data

    async def configure(self, session_id, devices):
        sid = _session_id(session_id)
        await self._factory_guard()
        backup_id = self._backups.get(sid)
        if not backup_id:
            raise AdapterBlocked("Verified QA-session backup is required before configuration")
        if not isinstance(devices, list) or not devices:
            raise AdapterBlocked("No temporary QA devices supplied")
        data = await self._request(
            "configure",
            {"session_id": sid, "backup_id": backup_id, "devices": devices},
            default_method="POST",
        )
        self._assert_scoped(data, sid, extra=lambda d: d.get("configured") is True)
        return data

    async def readings(self, session_id):
        sid = _session_id(session_id)
        await self.identity()
        data = await self._request("readings", {"session_id": sid})
        self._assert_scoped(data, sid, extra=lambda d: isinstance(d.get("readings"), list))
        return data

    async def metrics(self):
        await self.identity()
        return await self._request("metrics")

    async def cleanup_preview(self, session_id):
        sid = _session_id(session_id)
        await self._factory_guard()
        if sid not in self._backups:
            raise AdapterBlocked("Cannot preview cleanup without the verified session backup")
        data = await self._request("cleanup_preview", {"session_id": sid, "backup_id": self._backups[sid]})
        self._assert_scoped(
            data,
            sid,
            extra=lambda d: d.get("session_only") is True
            and bool(d.get("preview_id"))
            and isinstance(d.get("resources"), list),
        )
        self._previews[sid] = str(data["preview_id"])
        return data

    async def cleanup(self, session_id):
        sid = _session_id(session_id)
        await self._factory_guard()
        backup_id, preview_id = self._backups.get(sid), self._previews.get(sid)
        if not backup_id or not preview_id:
            raise AdapterBlocked("A verified session backup and cleanup preview are required")
        data = await self._request(
            "cleanup",
            {"session_id": sid, "backup_id": backup_id, "preview_id": preview_id, "session_only": True},
            default_method="POST",
        )
        self._assert_scoped(data, sid, extra=lambda d: d.get("cleaned") is True)
        return data

    async def verify_cleanup(self, session_id):
        sid = _session_id(session_id)
        await self.identity()
        if sid not in self._backups:
            raise AdapterBlocked("No verified backup available to compare cleanup")
        data = await self._request(
            "verify_cleanup", {"session_id": sid, "backup_id": self._backups[sid]}
        )
        self._assert_scoped(
            data,
            sid,
            extra=lambda d: d.get("temporary_resources_remaining") == 0
            and d.get("configuration_restored") is True
            and d.get("identity_unchanged") is True,
        )
        return data

    async def call(self, operation, payload=None):
        """Explicit allowlist for supplemental, read-only evidence operations.

        Unknown operations (especially destructive or configuration endpoints)
        are not exposed by this helper.
        """
        if operation not in {
            "service_health", "logs", "network", "cellular", "wifi", "storage",
            "license", "usb", "hardware", "mqtt", "database", "web", "api",
            "performance", "serial_ports", "buffering", "time_sync", "reboot_status",
        }:
            raise AdapterBlocked(f"Unsupported supplemental observation: {operation}")
        await self.identity()
        return await self._request(operation, payload)

    def recover_backup(self, session_id, backup_id):
        """Reattach a backup identifier from persisted, trusted local run evidence.

        Does not perform a mutation. A new preview and identity check are required.
        """
        sid = _session_id(session_id)
        if not isinstance(backup_id, str) or not backup_id:
            raise AdapterBlocked("Recovery needs a persisted backup reference")
        self._backups[sid] = backup_id


class DeviceManagerAdapter(ExplicitAdapter):
    """Authenticated, retryable idempotent synchronization contract."""

    async def sync(self, session, paths=()):
        sid = _session_id(session.get("id", ""))
        if session.get("state", "").lower() not in {"completed", "failed", "cancelled", "interrupted"}:
            raise AdapterBlocked("Only completed historical sessions may be synchronized")
        controller = session.get("controller") or {}
        if not controller.get("serial"):
            raise AdapterBlocked("Device serial required")
        if not self.config.get("enabled"):
            raise AdapterBlocked("Device Manager synchronization is disabled")
        attachments = []
        entries = paths.values() if isinstance(paths, dict) else paths
        for entry in entries:
            path = Path(entry)
            if not path.is_file():
                raise AdapterBlocked("Completed report file not found")
            with path.open("rb") as file:
                raw = file.read(10 * 1024 * 1024 + 1)
            if len(raw) > 10 * 1024 * 1024:
                raise AdapterBlocked("Report exceeds 10 MiB integration limit")
            attachments.append({
                "filename": path.name,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "content_base64": base64.b64encode(raw).decode("ascii"),
            })
        approval = session.get("approval") or {}
        mandatory = [
            item for item in session.get("results", [])
            if str(item.get("classification", "")).lower() == "mandatory"
        ]
        passed = bool(mandatory) and all(
            str(item.get("status", "")).lower() == "passed" for item in mandatory
        )
        run_state = str(session.get("state", "")).lower()
        if run_state != "completed":
            outcome = run_state
        elif not passed or session.get("cleanup_verified") is not True:
            outcome = "failed_or_incomplete"
        elif session.get("hardware_verified") is not True or session.get("mode") == "software":
            outcome = "non_factory_evidence"
        else:
            outcome = "passed"
        payload = {
            "session_id": sid,
            "serial": controller["serial"],
            "device_number": controller.get("device_number"),
            "firmware": controller.get("firmware"),
            "application_version": controller.get("version"),
            "test_date": session.get("finished_at"),
            "result": outcome,
            "run_state": run_state,
            "test_mode": session.get("mode"),
            "hardware_verified": session.get("hardware_verified") is True,
            "cleanup_verified": session.get("cleanup_verified") is True,
            "approval_status": approval.get("status"),
            "qa_engineer": approval.get("engineer"),
            "report_reference": sid,
            "reports": attachments,
        }
        # A retry of the same run+approval revision uses exactly the same key.
        # A later approval revision is distinct; remote contract must preserve history.
        revision = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]
        key = f"nexa-qa-{sid}-{revision}"
        data = await self._request(
            "sync", payload, default_method="POST", extra_headers={"Idempotency-Key": key}
        )
        if data.get("session_id") != sid or data.get("accepted") is not True:
            raise AdapterBlocked("Device Manager did not acknowledge this QA session")
        return data
