"""Read-only Roblox access: Open Cloud data stores and the public users API.

Phase 1 is read-only by design: this module only issues GET requests to Open Cloud.
The API key travels in a request header and is never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
from typing import Any

import httpx

log = logging.getLogger("autd.roblox")

OC = "https://apis.roblox.com"
USERS = "https://users.roblox.com"
SCOPE = "global"

STORE_CASES = "AUTD_Security_Cases_v1"
STORE_OPEN = "AUTD_Security_Open_v1"
STORE_SETTINGS = "AUTD_Security_Settings_v1"
STORE_RUNS = "AUTD_Security_Runs_v1"


class RobloxError(Exception):
    """A request failed after retries. The message never contains the API key."""


class Roblox:
    def __init__(self, api_key: str, universe_id: int):
        self._uid = universe_id
        self._oc = httpx.AsyncClient(
            base_url=OC,
            headers={"x-api-key": api_key, "User-Agent": "autd-bot"},
            timeout=httpx.Timeout(20.0),
        )
        self._pub = httpx.AsyncClient(
            base_url=USERS, headers={"User-Agent": "autd-bot"}, timeout=httpx.Timeout(15.0)
        )

    async def close(self) -> None:
        await self._oc.aclose()
        await self._pub.aclose()

    async def _request(self, client: httpx.AsyncClient, method: str, url: str, **kw) -> httpx.Response | None:
        """Send with backoff on 429 / 5xx / network errors. Returns None on 404."""
        delay = 1.0
        last = ""
        for attempt in range(5):
            try:
                r = await client.request(method, url, **kw)
            except httpx.HTTPError as e:
                last = type(e).__name__
            else:
                if r.status_code == 404:
                    return None
                if r.status_code < 400:
                    return r
                last = f"HTTP {r.status_code}"
                if r.status_code == 429 or r.status_code >= 500:
                    retry_after = r.headers.get("retry-after")
                    if retry_after and retry_after.isdigit():
                        delay = max(delay, float(retry_after))
                else:
                    # 400/401/403: retrying will not help. Body text from Roblox holds no secrets.
                    raise RobloxError(f"{method} {url.split('?')[0]} -> {last}: {r.text[:200]}")
            if attempt < 4:
                await asyncio.sleep(delay + random.uniform(0, 0.5))
                delay = min(delay * 2, 30)
        raise RobloxError(f"{method} {url.split('?')[0]} failed after retries ({last})")

    # ---------------------------------------------------------------- data stores (GET only)
    async def get_entry(self, store: str, key: str) -> Any | None:
        """Standard data store entry, decoded from JSON. None if the key does not exist."""
        r = await self._request(
            self._oc,
            "GET",
            f"/datastores/v1/universes/{self._uid}/standard-datastores/datastore/entries/entry",
            params={"datastoreName": store, "entryKey": key, "scope": SCOPE},
        )
        if r is None:
            return None
        try:
            return r.json()
        except json.JSONDecodeError:
            return r.text

    async def list_ordered(self, store: str, max_entries: int = 100) -> list[tuple[str, int]]:
        """Ordered store entries, highest value first, as (key, value)."""
        out: list[tuple[str, int]] = []
        token = None
        while len(out) < max_entries:
            params = {"max_page_size": min(100, max_entries - len(out)), "order_by": "desc"}
            if token:
                params["page_token"] = token
            r = await self._request(
                self._oc,
                "GET",
                f"/ordered-data-stores/v1/universes/{self._uid}/orderedDataStores/{store}/scopes/{SCOPE}/entries",
                params=params,
            )
            if r is None:
                break
            body = r.json()
            for e in body.get("entries", []):
                try:
                    out.append((str(e["id"]), int(e["value"])))
                except (KeyError, TypeError, ValueError):
                    continue
            token = body.get("nextPageToken")
            if not token:
                break
        return out

    async def get_case(self, user_id: int) -> dict | None:
        v = await self.get_entry(STORE_CASES, f"U{user_id}")
        return v if isinstance(v, dict) else None

    async def get_settings(self) -> dict:
        v = await self.get_entry(STORE_SETTINGS, "Global")
        return v if isinstance(v, dict) else {}

    async def get_audit(self) -> list[dict]:
        v = await self.get_entry(STORE_SETTINGS, "Audit")
        if isinstance(v, dict):  # tolerate a wrapped shape
            v = v.get("Entries") or v.get("List") or []
        return [e for e in v if isinstance(e, dict)] if isinstance(v, list) else []

    async def get_stage(self, mode: str, world: str, stage: str, difficulty: str) -> dict | None:
        v = await self.get_entry(STORE_RUNS, f"H:{mode}:{world}:{stage}:{difficulty}")
        return v if isinstance(v, dict) else None

    # ---------------------------------------------------------------- users (public API)
    async def resolve_user(self, query: str) -> tuple[int, str] | None:
        """Username or numeric ID -> (userId, name)."""
        q = query.strip().lstrip("@")
        if q.isdigit():
            uid = int(q)
            r = await self._request(self._pub, "GET", f"/v1/users/{uid}")
            name = r.json().get("name", f"User {uid}") if r else f"User {uid}"
            return uid, name
        if not (3 <= len(q) <= 20) or not q.replace("_", "").isalnum():
            return None
        r = await self._request(
            self._pub, "POST", "/v1/usernames/users", json={"usernames": [q], "excludeBannedUsers": False}
        )
        data = (r.json().get("data") if r else None) or []
        if not data:
            return None
        return int(data[0]["id"]), str(data[0]["name"])
