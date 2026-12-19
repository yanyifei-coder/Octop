"""Environment-driven settings for standalone corp-portal."""

from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass

from cryptography.fernet import Fernet


def build_fernet(raw_secret: str) -> Fernet:
    """Build a Fernet instance from either a valid Fernet key or an arbitrary passphrase."""
    cleaned = raw_secret.strip()
    if not cleaned:
        raise ValueError("CORP_SECRET_KEY must be set")
    try:
        return Fernet(cleaned.encode("utf-8"))
    except Exception:
        digest = hashlib.sha256(cleaned.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))


@dataclass(frozen=True)
class PortalSettings:
    octop_internal_url: str
    database_url: str
    secret_key: str
    request_timeout_sec: float = 15.0
    public_base_url: str = ""
    oidc_client_id: str = "octop-oidc"
    oidc_client_secret: str = "octop-oidc-secret"
    dingtalk_client_id: str = ""
    dingtalk_client_secret: str = ""

    @classmethod
    def from_env(cls) -> PortalSettings:
        octop_url = os.environ.get("OCTOP_INTERNAL_URL", "http://octop:8088").strip().rstrip("/")
        db_url = os.environ.get("DATABASE_URL", "sqlite:///./corp_portal.db").strip()
        secret = os.environ.get("CORP_SECRET_KEY", "dev-insecure-corp-portal-key").strip()
        timeout = float(os.environ.get("OCTOP_REQUEST_TIMEOUT", "15"))
        public_base = os.environ.get("CORP_PUBLIC_BASE_URL", "").strip().rstrip("/")
        oidc_cid = os.environ.get("CORP_OIDC_CLIENT_ID", "octop-oidc").strip()
        oidc_csec = os.environ.get("CORP_OIDC_CLIENT_SECRET", "octop-oidc-secret").strip()
        dt_cid = os.environ.get("DINGTALK_CLIENT_ID", "").strip()
        dt_csec = os.environ.get("DINGTALK_CLIENT_SECRET", "").strip()
        return cls(
            octop_internal_url=octop_url,
            database_url=db_url,
            secret_key=secret,
            request_timeout_sec=timeout,
            public_base_url=public_base,
            oidc_client_id=oidc_cid,
            oidc_client_secret=oidc_csec,
            dingtalk_client_id=dt_cid,
            dingtalk_client_secret=dt_csec,
        )
