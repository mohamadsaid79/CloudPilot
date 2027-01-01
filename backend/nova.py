"""Read-only Nova inventory for the configured project."""
import logging
import os
from threading import local
from time import monotonic

from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/openstack", tags=["OpenStack"])


# One SDK session per worker thread reuses Keystone tokens and service discovery.
_worker = local()
_log = logging.getLogger(__name__)


def connect(url, key, secret):
    from keystoneauth1 import session
    from keystoneauth1.identity import v3
    from openstack.connection import Connection

    auth = v3.ApplicationCredential(
        auth_url=url, application_credential_id=key,
        application_credential_secret=secret,
    )
    return Connection(force_ipv4=True, session=session.Session(auth=auth, timeout=5))


def read_inventory(url, key, secret):
    settings = (url, key, secret)
    if getattr(_worker, "settings", None) != settings:
        if getattr(_worker, "conn", None) is not None:
            _worker.conn.close()
        _worker.settings = None
        _worker.conn = connect(*settings)
        _worker.settings = settings
    conn = _worker.conn
    try:
        return [describe(s) for s in conn.compute.servers(details=True)]
    except Exception:
        _worker.settings = None
        _worker.conn = None
        conn.close()
        raise


def describe(server):
    addresses = server.addresses or {}
    ips = [a["addr"] for group in addresses.values() for a in group
           if str(a.get("version")) == "4" and a.get("addr")]
    flavor = server.flavor or {}
    return {
        "id": server.id, "name": server.name, "status": server.status,
        "created": server.created_at, "ipv4": ips,
        "vcpus": flavor.get("vcpus"), "ram_mb": flavor.get("ram"),
        "disk_gb": flavor.get("disk"),
    }


@router.get("/servers")
def servers():
    url = os.getenv("OS_AUTH_URL")
    key = os.getenv("OS_APPLICATION_CREDENTIAL_ID")
    secret = os.getenv("OS_APPLICATION_CREDENTIAL_SECRET")
    if not (url and key and secret):
        raise HTTPException(503, "OpenStack credentials not configured")
    try:
        items = read_inventory(url, key, secret)
    except Exception as exc:
        # Do not return upstream response bodies, tokens or credentials.
        code = getattr(exc, "http_status", None) or getattr(exc, "status_code", None)
        # Keep diagnostics useful without publishing SDK exception text (which
        # may contain private endpoints, credential details or response bodies).
        now = monotonic()
        last = getattr(_worker, "last_failure_log", None)
        if last is None or now - last >= 60:
            _worker.last_failure_log = now
            _log.warning("Nova inventory request failed: %s (HTTP %s)",
                         type(exc).__name__, code if isinstance(code, int) else "unknown")
        if code in (401, 403):
            raise HTTPException(502, "OpenStack rejected the application credential") from None
        raise HTTPException(503, "Nova inventory unavailable") from None
    _worker.last_failure_log = None
    return {"total": len(items), "servers": items}
