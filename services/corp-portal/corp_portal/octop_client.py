"""HTTP client talking to Octop's native REST API with user JWT passthrough."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import HTTPException


@dataclass(frozen=True)
class OctopUser:
    id: int
    username: str
    is_admin: bool


def _extract_error_detail(res: httpx.Response) -> str:
    try:
        data = res.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            for key in ("detail", "message"):
                if data.get(key):
                    return str(data[key])
    except Exception:
        pass
    return f"Octop upstream HTTP {res.status_code}"


class OctopClient:
    """Thin async client for Octop internal HTTP endpoints."""

    def __init__(self, *, base_url: str, timeout: float = 15.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def _headers(self, auth_header: str, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": auth_header}
        if extra:
            for k, v in extra.items():
                if v:
                    headers[k] = v
        return headers

    async def get_me(self, auth_header: str) -> OctopUser:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                res = await client.get(
                    f"{self._base_url}/api/auth/me",
                    headers=self._headers(auth_header),
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=502, detail=f"Cannot reach Octop auth service: {exc}"
                ) from exc
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail=_extract_error_detail(res))
        payload = res.json()
        role = str(payload.get("role") or "").lower()
        is_admin = bool(payload.get("is_admin") or role == "admin")
        return OctopUser(
            id=int(payload["id"]),
            username=str(payload.get("username") or ""),
            is_admin=is_admin,
        )

    async def get_custom_mcp_servers(self, auth_header: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                res = await client.get(
                    f"{self._base_url}/api/connectors/custom-mcp",
                    headers=self._headers(auth_header),
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=502, detail=f"Cannot reach Octop connectors API: {exc}"
                ) from exc
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail=_extract_error_detail(res))
        servers = res.json().get("servers")
        return dict(servers) if isinstance(servers, dict) else {}

    async def put_custom_mcp_servers(
        self, auth_header: str, servers: dict[str, Any]
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                res = await client.put(
                    f"{self._base_url}/api/connectors/custom-mcp",
                    headers=self._headers(auth_header),
                    json={"servers": servers},
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=502, detail=f"Cannot reach Octop connectors API: {exc}"
                ) from exc
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail=_extract_error_detail(res))
        saved = res.json().get("servers")
        return dict(saved) if isinstance(saved, dict) else {}

    async def start_custom_mcp_oauth(
        self,
        auth_header: str,
        *,
        server_name: str,
        redirect_after: str,
        forwarded_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                res = await client.post(
                    f"{self._base_url}/api/connectors/oauth/start",
                    headers=self._headers(auth_header, forwarded_headers),
                    json={
                        "target": {"type": "custom_mcp", "server_name": server_name},
                        "redirect_after": redirect_after,
                    },
                )
            except httpx.HTTPError as exc:
                raise HTTPException(
                    status_code=502, detail=f"Cannot reach Octop OAuth API: {exc}"
                ) from exc
        if res.status_code != 200:
            raise HTTPException(status_code=res.status_code, detail=_extract_error_detail(res))
        data = res.json()
        return data if isinstance(data, dict) else {}
