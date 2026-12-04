"""Open Cloud poller: Open index -> case records -> alerts; Settings/Audit -> audit log.

Never writes to Roblox. Every alert is recorded in SQLite only after Discord accepted it,
so a failed send is retried next poll and a sent one is never repeated.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable

import discord

from . import embeds, views
from . import rules as R
from .roblox import STORE_OPEN, Roblox, RobloxError
from .store import Store

log = logging.getLogger("autd.poller")

INDEX_MAX = 500          # entries read from the Open index per poll (SPEC asks for at least 100)
OVERLAP = 120            # seconds re-checked behind the last-seen time; the cache makes this safe
MAX_PER_CASE = 10        # incident alerts per case per poll before summarising
MAX_AUDIT = 20           # audit alerts per poll before summarising
INDEXED = {"Open", "Review", "Confirmed", "Banned"}

Send = Callable[..., Awaitable[None]]  # (channel key, embed, view=None)


@dataclass
class PollResult:
    index_entries: int = 0
    cases_checked: int = 0
    posted: int = 0
    failures: list[str] = field(default_factory=list)


def audit_hash(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, default=str).encode()).hexdigest()[:32]


class Poller:
    def __init__(self, roblox: Roblox, store: Store, send: Send):
        self.rbx = roblox
        self.store = store
        self.send = send
        self._lock = asyncio.Lock()

    async def poll(self) -> PollResult:
        async with self._lock:
            res = PollResult()
            # Cases and audit are seeded separately, each only after its own read succeeds,
            # so a failing Open index never keeps the audit log in silent seeding mode.
            seeding = not self.store.is_seeded("cases")
            try:
                await self._cases(res, seeding)
            except RobloxError as e:  # e.g. missing scope; still read the audit log
                res.failures.append(f"open index: {e}")
                log.warning("Open index cannot be read, so new cases and bans are NOT being posted: %s", e)
            else:
                if seeding:
                    self.store.set_seeded("cases")
                    log.info("First case read: %d open case(s) recorded without posting. New case activity will be posted from now on.", res.index_entries)

            seeding = not self.store.is_seeded("audit")
            read = await self._audit(res, seeding)
            if seeding and read is not None:
                self.store.set_seeded("audit")
                log.info("First audit read: %d existing entr(ies) recorded without posting. New staff actions will be posted from now on.", read)
            return res

    # ---------------------------------------------------------------- cases
    async def _cases(self, res: PollResult, seeding: bool) -> None:
        entries = await self.rbx.list_ordered(STORE_OPEN, INDEX_MAX)
        res.index_entries = len(entries)
        last_seen = int(self.store.get_meta("last_seen", "0") or 0)
        in_index = {}
        for key, value in entries:
            if key.isdigit():
                in_index[int(key)] = value

        todo: dict[int, int] = {}
        for uid, value in in_index.items():
            if seeding or value >= last_seen - OVERLAP:
                todo[uid] = value
        # Unban / clear removes a case from the index, so re-read cases that dropped out.
        truncated = len(entries) >= INDEX_MAX
        floor = min(in_index.values()) if in_index else 0
        for uid, updated in self.store.indexed_users().items():
            if uid not in in_index and (not truncated or updated >= floor):
                todo.setdefault(uid, 0)

        sem = asyncio.Semaphore(4)
        failed_values: list[int] = []

        async def one(uid: int, value: int) -> None:
            async with sem:
                try:
                    record = await self.rbx.get_case(uid)
                    await self._diff(uid, record, uid in in_index, seeding, res)
                    res.cases_checked += 1
                except Exception as e:  # one bad case must not stop the rest
                    res.failures.append(f"case {uid}: {e}")
                    if value:
                        failed_values.append(value)

        await asyncio.gather(*(one(u, v) for u, v in todo.items()))

        if in_index:
            # On failure, step back so the failed cases are read again next poll.
            new_last = min(failed_values) - 1 if failed_values else max(in_index.values())
            self.store.set_meta("last_seen", new_last)

    async def _diff(self, uid: int, record: dict | None, indexed: bool, seeding: bool, res: PollResult) -> None:
        if record is None:
            self.store.save_case(uid, None, False)
            return
        old_status = self.store.get_status(uid)
        known = self.store.known_incidents(uid)
        new = [i for i in record.get("Incidents") or [] if isinstance(i, dict) and R.incident_key(i) not in known]

        if seeding:
            for inc in new:
                self.store.add_incident(uid, R.incident_key(inc))
            self.store.save_case(uid, record, indexed)
            return

        for n, inc in enumerate(new):
            if n < MAX_PER_CASE:
                await self.send("cases", embeds.incident(record, inc), view=views.alert_view(record))
                res.posted += 1
            self.store.add_incident(uid, R.incident_key(inc))
        if len(new) > MAX_PER_CASE:
            await self.send(
                "cases",
                discord.Embed(
                    title=f"Case {R.case_id(record)}: {len(new) - MAX_PER_CASE} more new incident(s)",
                    description=f"Use /case {uid} to see them all.",
                    color=R.COLOR_STATUS,
                ),
            )
            res.posted += 1

        status = record.get("Status")
        if status != old_status:
            if status == "Banned":
                await self.send("bans", embeds.ban(record), view=views.alert_view(record))
                res.posted += 1
            elif status == "Unbanned" and old_status is not None:
                await self.send("bans", embeds.unban(record))
                res.posted += 1
            elif old_status is not None and not (new and status in ("Open", "Review")):
                # Other changes (Confirmed, Cleared, Review...). Skipped when the change is
                # just a case reopening because of the incident alert posted above.
                await self.send("cases", embeds.status_change(record, old_status), view=views.alert_view(record))
                res.posted += 1
        self.store.save_case(uid, record, indexed)

    # ---------------------------------------------------------------- audit
    async def _audit(self, res: PollResult, seeding: bool) -> int | None:
        """Post new audit entries. Returns how many entries were read, or None if the read failed."""
        try:
            entries = await self.rbx.get_audit()
        except Exception as e:
            res.failures.append(f"audit: {e}")
            return None
        fresh = []
        for entry in entries:  # stored oldest first
            h = audit_hash(entry)
            if not self.store.audit_seen(h):
                fresh.append((h, entry))
        if seeding:
            for h, entry in fresh:
                self.store.add_audit(h, int(entry.get("At") or 0))
            return len(fresh)
        skipped = max(0, len(fresh) - MAX_AUDIT)
        try:
            if skipped:
                await self.send(
                    "audit",
                    discord.Embed(
                        title=f"{skipped} older staff action(s) not shown",
                        description="Too many new entries at once. The newest are below.",
                        color=R.COLOR_AUDIT,
                    ),
                )
                for h, entry in fresh[:skipped]:
                    self.store.add_audit(h, int(entry.get("At") or 0))
                res.posted += 1
            for h, entry in fresh[skipped:]:
                await self.send("audit", embeds.audit(entry))
                self.store.add_audit(h, int(entry.get("At") or 0))
                res.posted += 1
        except Exception as e:  # e.g. Discord 403: stop here, keep order, retry next poll
            res.failures.append(f"posting to CH_AUDIT: {e}")
        return len(entries)


async def run_forever(poller: Poller, seconds: int, ready: asyncio.Event) -> None:
    await ready.wait()
    while True:
        started = time.monotonic()
        try:
            r = await poller.poll()
            msg = f"Poll done: {r.index_entries} open, {r.cases_checked} case(s) checked, {r.posted} alert(s) posted"
            if r.failures:
                log.warning("%s, %d error(s): %s", msg, len(r.failures), "; ".join(r.failures[:5]))
            else:
                log.info(msg)
        except Exception:
            log.exception("Poll failed; will retry next interval")
        await asyncio.sleep(max(5, seconds - (time.monotonic() - started)))
