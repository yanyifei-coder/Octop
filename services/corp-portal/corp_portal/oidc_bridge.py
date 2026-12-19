"""DingTalk -> Standard OIDC IdP bridge with automatic MCP token exchange.

Lets employees sign into Octop once via DingTalk (through Octop's native OIDC SSO),
while silently exchanging their DingTalk userAccessToken for per-user MCP Bearer tokens
so no second MCP authorization click is required.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import secrets
import time
from typing import Any
from urllib.parse import parse_qs, urlencode

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .config import PortalSettings
from .store import TemplateStore

logger = logging.getLogger(__name__)

DINGTALK_AUTH_URL = "https://login.dingtalk.com/oauth2/auth"
DINGTALK_TOKEN_URL = "https://api.dingtalk.com/v1.0/oauth2/userAccessToken"
DINGTALK_ME_URL = "https://api.dingtalk.com/v1.0/contact/users/me"


def _pkce_s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _resolve_public_base(request: Request, configured_base: str) -> str:
    if configured_base:
        return configured_base.rstrip("/")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme or "http"
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    if host:
        return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


class OidcKeyPair:
    """In-process RS256 signing keypair + JWK export for Octop's OIDC verifier."""

    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.public_key = self.private_key.public_key()
        self.kid = f"corp-oidc-{secrets.token_hex(6)}"
        jwk_dict = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.public_key))
        jwk_dict["kid"] = self.kid
        jwk_dict["use"] = "sig"
        jwk_dict["alg"] = "RS256"
        self.public_jwk: dict[str, Any] = jwk_dict

    def sign_id_token(self, claims: dict[str, Any]) -> str:
        return jwt.encode(
            claims,
            self.private_key,
            algorithm="RS256",
            headers={"kid": self.kid},
        )


async def _default_exchange_dingtalk_code(
    *, client_id: str, client_secret: str, code: str
) -> tuple[str, dict[str, Any]]:
    """Exchange DingTalk authCode for (dingtalk_access_token, dingtalk_user_profile)."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        tok_res = await client.post(
            DINGTALK_TOKEN_URL,
            json={
                "clientId": client_id,
                "clientSecret": client_secret,
                "code": code,
                "grantType": "authorization_code",
            },
        )
        if tok_res.status_code != 200:
            raise ValueError(
                f"DingTalk userAccessToken failed (HTTP {tok_res.status_code}): {tok_res.text[:300]}"
            )
        dt_token = str(tok_res.json().get("accessToken") or "").strip()
        if not dt_token:
            raise ValueError("DingTalk response missing accessToken")
        me_res = await client.get(
            DINGTALK_ME_URL,
            headers={"x-acs-dingtalk-access-token": dt_token},
        )
        if me_res.status_code != 200:
            raise ValueError(
                f"DingTalk contact/users/me failed (HTTP {me_res.status_code}): {me_res.text[:300]}"
            )
        return dt_token, dict(me_res.json())


async def _default_exchange_mcp_token(
    *, exchange_url: str, dingtalk_access_token: str
) -> tuple[str, float]:
    """Call an enterprise MCP gateway to exchange a DingTalk token for an MCP Bearer token."""
    async with httpx.AsyncClient(timeout=15.0) as client:
        res = await client.post(
            exchange_url,
            json={"dingtalk_access_token": dingtalk_access_token},
        )
        if res.status_code != 200:
            raise ValueError(f"MCP exchange failed (HTTP {res.status_code}): {res.text[:200]}")
        data = res.json()
        token = str(data.get("access_token") or data.get("token") or "").strip()
        if not token:
            raise ValueError("MCP exchange response missing access_token")
        expires_in = float(data.get("expires_in") or 86400.0)
        return token, expires_in


def build_oidc_router(
    *,
    settings: PortalSettings,
    store: TemplateStore,
    keypair: OidcKeyPair | None = None,
    dingtalk_exchanger: Any = None,
    mcp_exchanger: Any = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/corp/oidc", tags=["corp-oidc-bridge"])
    keys = keypair or OidcKeyPair()
    dt_exchange_fn = dingtalk_exchanger or _default_exchange_dingtalk_code
    mcp_exchange_fn = mcp_exchanger or _default_exchange_mcp_token

    pending_tx: dict[str, dict[str, Any]] = {}
    auth_codes: dict[str, dict[str, Any]] = {}
    access_tokens: dict[str, dict[str, Any]] = {}

    def _issuer(request: Request) -> str:
        return f"{_resolve_public_base(request, settings.public_base_url)}/api/corp/oidc"

    @router.get("/.well-known/openid-configuration")
    async def openid_configuration(request: Request) -> dict[str, Any]:
        iss = _issuer(request)
        return {
            "issuer": iss,
            "authorization_endpoint": f"{iss}/authorize",
            "token_endpoint": f"{iss}/token",
            "userinfo_endpoint": f"{iss}/userinfo",
            "jwks_uri": f"{iss}/.well-known/jwks.json",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "scopes_supported": ["openid", "profile", "email"],
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
            "code_challenge_methods_supported": ["S256"],
        }

    @router.get("/.well-known/jwks.json")
    async def jwks() -> dict[str, Any]:
        return {"keys": [keys.public_jwk]}

    @router.get("/authorize")
    async def authorize(
        request: Request,
        client_id: str = Query(...),
        redirect_uri: str = Query(...),
        state: str = Query(""),
        nonce: str = Query(""),
        code_challenge: str = Query(""),
        code_challenge_method: str = Query(""),
    ) -> Response:
        if client_id != settings.oidc_client_id:
            raise HTTPException(status_code=400, detail="Unknown OIDC client_id")
        if not (settings.dingtalk_client_id and settings.dingtalk_client_secret):
            return HTMLResponse(
                "<h3>未配置 DINGTALK_CLIENT_ID / DINGTALK_CLIENT_SECRET，无法发起钉钉登录。</h3>",
                status_code=500,
            )

        iss = _issuer(request)
        tx = secrets.token_urlsafe(24)
        pending_tx[tx] = {
            "issuer": iss,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "state": state,
            "nonce": nonce,
            "code_challenge": code_challenge,
            "code_challenge_method": code_challenge_method,
            "expires_at": time.time() + 600,
        }
        dt_callback = f"{iss}/dingtalk/callback"
        dt_params = urlencode(
            {
                "redirect_uri": dt_callback,
                "response_type": "code",
                "client_id": settings.dingtalk_client_id,
                "scope": "openid",
                "prompt": "consent",
                "state": tx,
            }
        )
        return RedirectResponse(f"{DINGTALK_AUTH_URL}?{dt_params}", status_code=302)

    @router.get("/dingtalk/callback")
    async def dingtalk_callback(
        authCode: str = Query(""),
        code: str = Query(""),
        state: str = Query(""),
    ) -> Response:
        tx = pending_tx.pop(state, None)
        if tx is None or tx["expires_at"] < time.time():
            return HTMLResponse("<h3>钉钉登录会话已过期，请返回 Octop 重新登录。</h3>", status_code=400)
        dt_code = (authCode or code).strip()
        if not dt_code:
            return HTMLResponse("<h3>未收到钉钉授权码，已取消登录。</h3>", status_code=400)

        try:
            dt_token, profile = await dt_exchange_fn(
                client_id=settings.dingtalk_client_id,
                client_secret=settings.dingtalk_client_secret,
                code=dt_code,
            )
        except Exception as exc:
            return HTMLResponse(
                f"<h3>钉钉身份校验失败</h3><pre>{html.escape(str(exc))}</pre>",
                status_code=502,
            )

        sub = str(profile.get("unionId") or profile.get("openId") or "").strip()
        if not sub:
            return HTMLResponse("<h3>钉钉用户信息缺少 unionId/openId</h3>", status_code=502)
        nick = str(profile.get("nick") or sub).strip()
        email = str(profile.get("email") or "").strip()

        # Silently exchange DingTalk token for every enabled MCP template with dingtalk_exchange_url
        for tpl in store.list_all():
            if not tpl.enabled or not tpl.dingtalk_exchange_url:
                continue
            try:
                mcp_token, expires_in = await mcp_exchange_fn(
                    exchange_url=tpl.dingtalk_exchange_url,
                    dingtalk_access_token=dt_token,
                )
                store.save_pending_mcp_token(
                    dingtalk_sub=sub,
                    server_name=tpl.server_name,
                    access_token=mcp_token,
                    expires_in=expires_in,
                )
                logger.info("Exchanged DingTalk token for MCP %r (sub=%s)", tpl.server_name, sub)
            except Exception as exc:
                logger.warning(
                    "Silent MCP token exchange failed for %r (sub=%s): %s",
                    tpl.server_name,
                    sub,
                    exc,
                )

        oidc_code = f"oidc_{secrets.token_urlsafe(24)}"
        auth_codes[oidc_code] = {
            "issuer": tx["issuer"],
            "client_id": tx["client_id"],
            "redirect_uri": tx["redirect_uri"],
            "nonce": tx["nonce"],
            "code_challenge": tx["code_challenge"],
            "sub": sub,
            "name": nick,
            "preferred_username": sub,
            "email": email,
            "expires_at": time.time() + 300,
        }
        params = {"code": oidc_code}
        if tx["state"]:
            params["state"] = tx["state"]
        sep = "&" if "?" in tx["redirect_uri"] else "?"
        return RedirectResponse(f"{tx['redirect_uri']}{sep}{urlencode(params)}", status_code=302)

    @router.post("/token")
    async def token_endpoint(request: Request) -> JSONResponse:
        ctype = request.headers.get("content-type", "")
        if "application/json" in ctype:
            data = dict(await request.json())
        else:
            raw_body = (await request.body()).decode("utf-8", errors="replace")
            parsed = parse_qs(raw_body, keep_blank_values=True)
            data = {k: vals[0] for k, vals in parsed.items() if vals}

        # Support client_secret_basic or client_secret_post
        cid = str(data.get("client_id") or "")
        csec = str(data.get("client_secret") or "")
        auth_hdr = request.headers.get("authorization") or ""
        if auth_hdr.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8")
                if ":" in decoded:
                    cid, csec = decoded.split(":", 1)
            except Exception:
                pass

        if cid and cid != settings.oidc_client_id:
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        if settings.oidc_client_secret and csec and csec != settings.oidc_client_secret:
            return JSONResponse({"error": "invalid_client"}, status_code=401)

        code = str(data.get("code") or "")
        rec = auth_codes.pop(code, None)
        if rec is None or rec["expires_at"] < time.time():
            return JSONResponse({"error": "invalid_grant"}, status_code=400)

        challenge = rec.get("code_challenge") or ""
        if challenge:
            verifier = str(data.get("code_verifier") or "")
            if not verifier or _pkce_s256(verifier) != challenge:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "PKCE check failed"},
                    status_code=400,
                )

        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": rec["issuer"],
            "sub": rec["sub"],
            "aud": rec["client_id"],
            "iat": now,
            "exp": now + 3600,
            "name": rec["name"],
            "preferred_username": rec["preferred_username"],
        }
        if rec.get("nonce"):
            claims["nonce"] = rec["nonce"]
        if rec.get("email"):
            claims["email"] = rec["email"]

        id_token = keys.sign_id_token(claims)
        access_token = f"oidc_at_{secrets.token_urlsafe(24)}"
        access_tokens[access_token] = {
            "sub": rec["sub"],
            "name": rec["name"],
            "preferred_username": rec["preferred_username"],
            "email": rec.get("email", ""),
            "expires_at": now + 3600,
        }
        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": id_token,
            }
        )

    @router.get("/userinfo")
    async def userinfo(request: Request) -> JSONResponse:
        auth_hdr = request.headers.get("authorization") or ""
        if not auth_hdr.lower().startswith("bearer "):
            return JSONResponse({"error": "invalid_token"}, status_code=401)
        rec = access_tokens.get(auth_hdr[7:].strip())
        if rec is None or rec["expires_at"] < time.time():
            return JSONResponse({"error": "invalid_token"}, status_code=401)
        return JSONResponse(
            {
                "sub": rec["sub"],
                "name": rec["name"],
                "preferred_username": rec["preferred_username"],
                **({"email": rec["email"]} if rec.get("email") else {}),
            }
        )

    return router
