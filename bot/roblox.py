"""Roblox access: Open Cloud data stores, MessagingService, user restrictions and public user/group APIs.

Writes are limited to what SPEC section 5 allows: the Settings/BotQueue key (append only, done in
actions.py), one MessagingService ping topic, and the ban fallback. Case records are never written.
The API key travels in a request header and is never logged.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
from typing import Any

import httpx

log = logging.getLogger("autd.roblox")

OC = "https://apis.roblox.com"
USERS = "https://users.roblox.com"
GROUPS = "https://groups.roblox.com"
SCOPE = "global"
TOPIC = "AUTDSecurity"

STORE_CASES = "AUTD_Security_Cases_v1"
STORE_OPEN = "AUTD_Security_Open_v1"
STORE_SETTINGS = "AUTD_Security_Settings_v1"
STORE_RUNS = "AUTD_Security_Runs_v1"


class RobloxError(Exception):
    """A request failed after retries. The message never contains the API key."""


class VersionConflict(Exception):
    """A conditional data store write lost a race (HTTP 409 or 412)."""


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
        self._groups = httpx.AsyncClient(
            base_url=GROUPS, headers={"User-Agent": "autd-bot"}, timeout=httpx.Timeout(15.0)
        )

    @property
    def universe_id(self) -> int:
        return self._uid

    async def close(self) -> None:
        await self._oc.aclose()
        await self._pub.aclose()
        await self._groups.aclose()

    async def _request(self, client: httpx.AsyncClient, method: str, url: str, **kw) -> httpx.Response | None:
        """Send with backoff on 429 / 5xx / network errors. Returns None on 404.
        Raises VersionConflict on 409 / 412 (conditional writes)."""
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
                if r.status_code in (409, 412):
                    raise VersionConflict(f"HTTP {r.status_code}")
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

    # ---------------------------------------------------------------- data stores
    async def get_entry_versioned(self, store: str, key: str) -> tuple[Any | None, str | None]:
        """(value, roblox-entry-version). (None, None) when the key does not exist."""
        r = await self._request(
            self._oc,
            "GET",
            f"/datastores/v1/universes/{self._uid}/standard-datastores/datastore/entries/entry",
            params={"datastoreName": store, "entryKey": key, "scope": SCOPE},
        )
        if r is None:
            return None, None
        return r.json(), r.headers.get("roblox-entry-version")

    async def set_entry(self, store: str, key: str, value: Any, *, match_version: str | None) -> None:
        """Conditional write: matchVersion when the key exists, exclusiveCreate when it does not.
        Raises VersionConflict if another writer got there first."""
        body = json.dumps(value, separators=(",", ":")).encode()
        params = {"datastoreName": store, "entryKey": key, "scope": SCOPE}
        if match_version:
            params["matchVersion"] = match_version
        else:
            params["exclusiveCreate"] = "true"
        await self._request(
            self._oc,
            "POST",
            f"/datastores/v1/universes/{self._uid}/standard-datastores/datastore/entries/entry",
            params=params,
            content=body,
            headers={
                "content-type": "application/json",
                "content-md5": base64.b64encode(hashlib.md5(body).digest()).decode(),
            },
        )

    async def publish(self, message: dict) -> None:
        """MessagingService ping on the AUTDSecurity topic. The message is JSON text."""
        await self._request(
            self._oc,
            "POST",
            f"/messaging-service/v1/universes/{self._uid}/topics/{TOPIC}",
            json={"message": json.dumps(message, separators=(",", ":"))},
        )

    async def ban_user(self, user_id: int, *, seconds: int | None, display_reason: str, private_reason: str) -> None:
        """Ban fallback (SPEC 5): game join restriction through the User Restrictions API. Never used to unban."""
        restriction = {
            "active": True,
            "displayReason": display_reason[:400],
            "privateReason": private_reason[:1000],
            "excludeAltAccounts": False,
        }
        if seconds:
            restriction["duration"] = f"{int(seconds)}s"
        await self._request(
            self._oc,
            "PATCH",
            f"/cloud/v2/universes/{self._uid}/user-restrictions/{user_id}",
            params={"updateMask": "gameJoinRestriction"},
            json={"gameJoinRestriction": restriction},
        )

    async def group_rank(self, user_id: int, group_id: int) -> int:
        """AUTD group rank of a user (0 if not in the group), from the public groups API."""
        r = await self._request(self._groups, "GET", f"/v2/users/{user_id}/groups/roles")
        for g in (r.json().get("data") if r else None) or []:
            if (g.get("group") or {}).get("id") == group_id:
                return int((g.get("role") or {}).get("rank") or 0)
        return 0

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
