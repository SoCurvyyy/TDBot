"""Offline tests: python -m unittest discover -s tests"""

import asyncio
import json
import tempfile
import time
import unittest

from bot import rules as R
from bot.commands import hist_stats
from bot.poller import Poller
from bot.store import Store

NOW = int(time.time())


def inc(rule, group, at=NOW, tier=None, **kw):
    return {"Rule": rule, "Tier": tier or R.RULES[rule]["tier"], "At": at, "Group": group,
            "Place": 1, "Job": "j", "Evidence": json.dumps({"x": 1}), **kw}


class FakeRoblox:
    def __init__(self):
        self.index, self.cases, self.audit = {}, {}, []
        self.index_error = None  # set to a RobloxError to make the Open index read fail

    async def list_ordered(self, store, n):
        if self.index_error:
            raise self.index_error
        return sorted(((str(k), v) for k, v in self.index.items()), key=lambda kv: -kv[1])[:n]

    async def get_case(self, uid):
        return json.loads(json.dumps(self.cases.get(uid))) if uid in self.cases else None

    async def get_audit(self):
        return list(self.audit)


class PollerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rbx = FakeRoblox()
        self.sent = []

        async def send(key, embed, view=None):
            self.sent.append((key, embed.title))

        self.p = Poller(self.rbx, Store(self.tmp.name), send)

    def tearDown(self):
        self.p.store.db.close()
        self.tmp.cleanup()

    def poll(self):
        return asyncio.run(self.p.poll())

    def put(self, uid, status="Open", incidents=(), t=None, **kw):
        t = t or NOW
        self.rbx.cases[uid] = {"V": 1, "UserId": uid, "Name": f"P{uid}", "CaseNumber": 1, "Status": status,
                               "Created": t, "Updated": t, "Incidents": list(incidents), **kw}
        self.rbx.index[uid] = t

    def test_first_poll_seeds_silently_then_posts_new_only_once(self):
        self.put(1, incidents=[inc("Remote.Malformed", "g1")])
        self.rbx.audit = [{"At": NOW, "By": 9, "ByName": "Mod", "Action": "Clear", "Detail": "x"}]
        self.poll()
        self.assertEqual(self.sent, [])

        self.put(1, incidents=[inc("Remote.Malformed", "g1"), inc("Summon.Location", "g2")], t=NOW + 5)
        self.rbx.audit.append({"At": NOW + 5, "By": 9, "ByName": "Mod", "Action": "Confirm", "Detail": "y"})
        self.poll()
        self.assertEqual(self.sent, [("cases", "New incident: Summon.Location"), ("audit", "Staff action: Confirm")])

        self.sent.clear()
        self.poll()
        self.poll()
        self.assertEqual(self.sent, [], "nothing may be posted twice")

    def test_ban_then_unban_after_leaving_index(self):
        self.poll()  # seed empty
        self.put(2, incidents=[inc("Arrival.ForgedHandoff", "a"), inc("Arrival.ForgedHandoff", "b")])
        self.poll()
        self.rbx.cases[2]["Status"] = "Banned"
        self.rbx.cases[2]["Ban"] = {"At": NOW, "By": "Auto", "Rule": "Arrival.ForgedHandoff", "Tier": "Critical", "Count": 2, "CaseId": "AC-2-1"}
        self.rbx.index[2] = NOW + 10
        self.sent.clear()
        self.poll()
        self.assertEqual(self.sent, [("bans", "Banned: P2")])

        # Unban removes the case from the Open index in the game.
        self.rbx.cases[2].update(Status="Unbanned", Ban=None,
                                 Actions=[{"At": NOW + 20, "By": 7, "ByName": "Admin", "Action": "Unban", "Detail": "appeal"}])
        del self.rbx.index[2]
        self.sent.clear()
        self.poll()
        self.assertEqual(self.sent, [("bans", "Unbanned: P2")])
        self.sent.clear()
        self.poll()
        self.assertEqual(self.sent, [])

    def test_index_read_fails_audit_still_posts_after_its_own_first_poll(self):
        from bot.roblox import RobloxError

        self.rbx.index_error = RobloxError("HTTP 403: required scope <universe.ordered-data-store.scope.entry:read> is missing")
        self.rbx.audit = [{"At": NOW, "By": 9, "ByName": "Mod", "Action": "Clear", "Detail": "old"}]
        self.put(7, incidents=[inc("Remote.Malformed", "g1")])

        with self.assertLogs("autd.poller", "WARNING") as logs:
            r = self.poll()  # audit's first read: seeds silently; cases cannot be read
        self.assertEqual(self.sent, [])
        self.assertTrue(any("open index" in f for f in r.failures))
        self.assertTrue(any("NOT being posted" in line for line in logs.output))
        self.assertTrue(self.p.store.is_seeded("audit"))
        self.assertFalse(self.p.store.is_seeded("cases"))

        self.rbx.audit.append({"At": NOW + 1, "By": 9, "ByName": "Mod", "Action": "LinkStart", "Detail": "new"})
        with self.assertLogs("autd.poller", "WARNING"):  # warns again every poll
            self.poll()
        self.assertEqual(self.sent, [("audit", "Staff action: LinkStart")])

        # Index comes back: its own first read seeds silently, then new incidents post.
        self.rbx.index_error = None
        self.sent.clear()
        self.poll()
        self.assertEqual(self.sent, [])
        self.assertTrue(self.p.store.is_seeded("cases"))
        self.put(7, incidents=[inc("Remote.Malformed", "g1"), inc("Summon.Location", "g2")], t=NOW + 5)
        self.poll()
        self.assertEqual(self.sent, [("cases", "New incident: Summon.Location")])

    def test_audit_post_refused_by_discord_does_not_abort_poll_and_retries(self):
        self.poll()  # seed both
        self.rbx.audit = [{"At": NOW, "By": 9, "ByName": "Mod", "Action": "Pause", "Detail": "x"}]
        self.put(8, incidents=[inc("Remote.WrongDirection", "g")])
        orig = self.p.send

        async def no_audit_access(key, embed, view=None):
            if key == "audit":
                raise RuntimeError("403 Forbidden (error code: 50001): Missing Access")
            await orig(key, embed, view)

        self.p.send = no_audit_access
        r = self.poll()  # must not raise
        self.assertTrue(any("CH_AUDIT" in f for f in r.failures))
        self.assertEqual(self.sent, [("cases", "New incident: Remote.WrongDirection")])
        self.p.send = orig
        self.poll()
        self.assertEqual(self.sent[-1], ("audit", "Staff action: Pause"))

    def test_old_single_seeded_flag_still_counts(self):
        self.p.store.set_meta("seeded", "1")
        self.assertTrue(self.p.store.is_seeded("cases") and self.p.store.is_seeded("audit"))

    def test_failed_send_is_retried_not_lost(self):
        self.poll()
        self.put(3, incidents=[inc("Remote.WrongDirection", "g")])
        calls = {"n": 0}
        orig = self.p.send

        async def flaky(key, embed, view=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("discord down")
            await orig(key, embed, view)

        self.p.send = flaky
        r = self.poll()
        self.assertEqual(len(r.failures), 1)
        self.poll()
        self.assertEqual(self.sent, [("cases", "New incident: Remote.WrongDirection")])

    def test_independent_count_matches_game(self):
        rec = {"Incidents": [
            inc("Remote.Malformed", "g1"), inc("Summon.Location", "g1"),  # same group counts once
            inc("Lobby.FastStart", "g2"),
            inc("Lobby.FastStart", "g3", Shadow=True),
            inc("Lobby.FastStart", "g4", Cleared=True),
            inc("Lobby.FastStart", "g5", at=NOW - 31 * 86400),
        ]}
        self.assertEqual(R.independent(rec, "Medium"), 2)

    def test_stage_stats_match_game(self):
        # 100 samples: 1 in bucket 9 (<=45s), 99 in bucket 12 (<=120s). Target = 1 -> p1 = edge below bucket 9 = 30.
        h = {"N": 100, "Sum": 100 * 100, "Counts": {"9": 1, "12": 99}}
        s = hist_stats(h)
        self.assertEqual((s["N"], s["Average"], s["P1"]), (100, 100.0, 30))
        self.assertEqual(hist_stats(None), {"N": 0})

    def test_rule_modes(self):
        s = {"Rules": {"Remote.Flood": {"Off": True}, "Remote.Malformed": {"Shadow": False}}}
        self.assertEqual(R.rule_mode(s, "Remote.Flood"), "Off")
        self.assertEqual(R.rule_mode(s, "Remote.Malformed"), "Enforce")
        self.assertEqual(R.rule_mode(s, "Battle.FastClear"), "Shadow")


class ConfigTest(unittest.TestCase):
    def test_several_role_ids_per_level(self):
        import os
        from unittest import mock

        from bot import config

        env = {"DISCORD_TOKEN": "t", "ROBLOX_API_KEY": "k", "UNIVERSE_ID": "1", "GUILD_ID": "2",
               "CH_CASES": "3", "CH_BANS": "4", "CH_AUDIT": "5",
               "ROLE_OWNER": "11,12, 13", "ROLE_ADMIN": "21 | 22", "ROLE_MOD": "31", "ROLE_TRIALMOD": ""}
        with mock.patch.dict(os.environ, env, clear=True):
            cfg = config.load()
        self.assertEqual(cfg.roles["OWNER"], {11, 12, 13})
        self.assertEqual(cfg.roles["ADMIN"], {21, 22})
        self.assertEqual(cfg.roles["TRIALMOD"], set())
        self.assertEqual(cfg.staff_role_ids, {11, 12, 13, 21, 22, 31})
        self.assertNotIn("discord_token", repr(cfg))


if __name__ == "__main__":
    unittest.main()
