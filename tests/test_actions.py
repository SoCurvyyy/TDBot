"""Offline tests for Phase 2: python -m unittest tests.test_actions"""

import asyncio
import base64
import hashlib
import json
import unittest

import httpx

from bot import actions as A
from bot.roblox import STORE_SETTINGS, Roblox, RobloxError, VersionConflict

ME, TARGET, MY_ACCOUNT = 111, 999, 555


class FakeRoblox:
    """In-memory Settings store with entry versions, like Open Cloud."""

    def __init__(self):
        self.data = {}          # key -> value
        self.version = {}       # key -> int
        self.conflicts = 0      # make the next N writes lose a race
        self.lose_reply = 0     # make the next N writes land but raise as if the reply was lost
        self.writes = 0
        self.pings = []
        self.bans = []
        self.ranks = {}
        self.cases = {}
        self.on_queue = None    # callback(cmd) to simulate a lobby server

    async def get_entry_versioned(self, store, key):
        assert store == STORE_SETTINGS
        if key not in self.data:
            return None, None
        return json.loads(json.dumps(self.data[key])), str(self.version[key])

    async def get_entry(self, store, key):
        return (await self.get_entry_versioned(store, key))[0]

    async def set_entry(self, store, key, value, *, match_version):
        self.writes += 1
        if self.conflicts:
            self.conflicts -= 1
            self.version[key] = self.version.get(key, 0) + 1  # someone else wrote
            self.data.setdefault(key, [])
            raise VersionConflict("HTTP 412")
        current = self.version.get(key)
        if (match_version is None and current is not None) or (match_version is not None and str(current) != match_version):
            raise VersionConflict("HTTP 412")
        self.data[key] = value
        self.version[key] = (current or 0) + 1
        if self.lose_reply:
            self.lose_reply -= 1
            raise VersionConflict("reply lost, next read sees our write")

    async def publish(self, message):
        self.pings.append(message)
        if self.on_queue:
            for cmd in self.data.get("BotQueue", []):
                self.on_queue(cmd)

    async def ban_user(self, user_id, *, seconds, display_reason, private_reason):
        self.bans.append((user_id, seconds, display_reason, private_reason))

    async def group_rank(self, user_id, group_id):
        assert group_id == A.GROUP_ID
        return self.ranks.get(user_id, 0)

    async def get_case(self, uid):
        return self.cases.get(uid)

    def link(self, discord_id=ME, user_id=MY_ACCOUNT):
        self.data["DiscordLinks"] = {str(discord_id): {"UserId": user_id, "Name": "StaffAcct", "DiscordName": "me", "At": 1}}
        self.version["DiscordLinks"] = 1

    def answer(self, ok=True, message="Done."):
        """Simulate a lobby server writing BotResults for every queued command."""
        def handler(cmd):
            rows = self.data.setdefault("BotResults", [])
            self.version["BotResults"] = self.version.get("BotResults", 0) + 1
            if not any(r["Id"] == cmd["Id"] for r in rows):
                rows.append({"Id": cmd["Id"], "At": 1, "Action": cmd["Action"], "Ok": ok, "Message": message})
        self.on_queue = handler


def cmd(action="Clear", **arg):
    return A.make_command(action, {"UserId": TARGET, **arg}, discord_id=ME, discord_name="Mod One", role="Mod")


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- queue append and retry
class QueueAppendTest(unittest.TestCase):
    def test_first_write_uses_exclusive_create(self):
        rbx = FakeRoblox()
        c = cmd()
        run(A.append(rbx, c))
        self.assertEqual(rbx.data["BotQueue"], [c])
        self.assertEqual(rbx.writes, 1)

    def test_appends_after_existing_commands(self):
        rbx = FakeRoblox()
        first, second = cmd(), cmd("Confirm")
        run(A.append(rbx, first))
        run(A.append(rbx, second))
        self.assertEqual([x["Id"] for x in rbx.data["BotQueue"]], [first["Id"], second["Id"]])

    def test_retries_on_conflict_then_succeeds(self):
        rbx = FakeRoblox()
        rbx.conflicts = 3
        c = cmd()
        run(A.append(rbx, c))
        self.assertEqual(rbx.data["BotQueue"], [c])
        self.assertEqual(rbx.writes, 4)

    def test_gives_up_after_five_conflicts(self):
        rbx = FakeRoblox()
        rbx.conflicts = 5
        with self.assertRaises(RobloxError):
            run(A.append(rbx, cmd()))
        self.assertEqual(rbx.writes, 5)

    def test_lost_reply_does_not_append_twice(self):
        rbx = FakeRoblox()
        rbx.lose_reply = 1
        c = cmd()
        run(A.append(rbx, c))
        self.assertEqual(rbx.data["BotQueue"], [c])

    def test_queue_cleared_by_game_is_not_resurrected(self):
        rbx = FakeRoblox()
        old = cmd()
        run(A.append(rbx, old))
        rbx.data["BotQueue"] = []  # a lobby claimed it
        rbx.version["BotQueue"] += 1
        new = cmd("Confirm")
        run(A.append(rbx, new))
        self.assertEqual(rbx.data["BotQueue"], [new])

    def test_command_shape_and_reason_cleaning(self):
        c = A.make_command("TempBan", {"UserId": 5, "Days": 3, "Reason": "bad\x00\nstuff" + "x" * 300, "Index": None},
                           discord_id=123456789012345678, discord_name="Name\x07", role="SeniorMod")
        self.assertEqual(set(c), {"Id", "At", "Action", "Arg", "By"})
        self.assertNotIn("Index", c["Arg"])
        self.assertLessEqual(len(c["Arg"]["Reason"]), 200)
        self.assertNotRegex(c["Arg"]["Reason"], r"[\x00-\x1f]")
        self.assertEqual(c["By"], {"DiscordId": "123456789012345678", "DiscordName": "Name ", "Role": "SeniorMod"})

    def test_link_codes(self):
        for _ in range(200):
            code = A.link_code()
            self.assertEqual(len(code), 6)
            self.assertRegex(code, r"^[A-Z2-9]+$")
            self.assertFalse(set(code) & set("0O1I"))


class WireFormatTest(unittest.TestCase):
    """The real Roblox client against a mock transport: matchVersion / exclusiveCreate, content-md5, 412."""

    def make(self, handler):
        rbx = Roblox("test-key", 42)
        rbx._oc = httpx.AsyncClient(base_url="https://apis.roblox.com", transport=httpx.MockTransport(handler),
                                    headers={"x-api-key": "test-key"})
        return rbx

    def test_set_entry_headers_and_params(self):
        seen = {}

        def handler(req):
            seen["params"] = dict(req.url.params)
            seen["md5"] = req.headers["content-md5"]
            seen["body"] = req.content
            return httpx.Response(200, json={"version": "2"})

        rbx = self.make(handler)
        run(rbx.set_entry(STORE_SETTINGS, "BotQueue", [{"Id": "a"}], match_version="7"))
        self.assertEqual(seen["params"]["matchVersion"], "7")
        self.assertNotIn("exclusiveCreate", seen["params"])
        self.assertEqual(seen["md5"], base64.b64encode(hashlib.md5(seen["body"]).digest()).decode())
        self.assertEqual(json.loads(seen["body"]), [{"Id": "a"}])

        run(rbx.set_entry(STORE_SETTINGS, "BotQueue", [], match_version=None))
        self.assertEqual(seen["params"]["exclusiveCreate"], "true")

    def test_412_and_409_raise_version_conflict(self):
        for status in (409, 412):
            rbx = self.make(lambda req, s=status: httpx.Response(s))
            with self.assertRaises(VersionConflict):
                run(rbx.set_entry(STORE_SETTINGS, "BotQueue", [], match_version="1"))

    def test_get_returns_version_header(self):
        rbx = self.make(lambda req: httpx.Response(200, json=[1], headers={"roblox-entry-version": "08DC"}))
        self.assertEqual(run(rbx.get_entry_versioned(STORE_SETTINGS, "BotQueue")), ([1], "08DC"))
        rbx = self.make(lambda req: httpx.Response(404))
        self.assertEqual(run(rbx.get_entry_versioned(STORE_SETTINGS, "BotQueue")), (None, None))

    def test_ping_and_ban_requests(self):
        seen = []
        rbx = self.make(lambda req: (seen.append(req), httpx.Response(200, json={}))[1])
        run(rbx.publish({"Kind": "BotQueue"}))
        self.assertEqual(seen[0].url.path, "/messaging-service/v1/universes/42/topics/AUTDSecurity")
        self.assertEqual(json.loads(seen[0].content), {"message": '{"Kind":"BotQueue"}'})
        run(rbx.ban_user(9, seconds=3 * 86400, display_reason="d", private_reason="p"))
        self.assertEqual(seen[1].method, "PATCH")
        self.assertEqual(seen[1].url.path, "/cloud/v2/universes/42/user-restrictions/9")
        self.assertEqual(seen[1].url.params["updateMask"], "gameJoinRestriction")
        body = json.loads(seen[1].content)["gameJoinRestriction"]
        self.assertEqual(body, {"active": True, "displayReason": "d", "privateReason": "p",
                                "excludeAltAccounts": False, "duration": "259200s"})
        run(rbx.ban_user(9, seconds=None, display_reason="d", private_reason="p"))
        self.assertNotIn("duration", json.loads(seen[2].content)["gameJoinRestriction"])


# ---------------------------------------------------------------- role gating
class RoleGatingTest(unittest.TestCase):
    CONFIGURED = {"OWNER": {1, 2, 3}, "ADMIN": {4, 5}, "SENIORMOD": {6}, "MOD": {7}, "TRIALMOD": {8}}

    def test_highest_role_wins(self):
        self.assertEqual(A.member_role([7, 6], self.CONFIGURED), "SeniorMod")
        self.assertEqual(A.member_role([8, 2], self.CONFIGURED), "Owner")
        self.assertEqual(A.member_role([5], self.CONFIGURED), "Admin")
        self.assertEqual(A.member_role([8], self.CONFIGURED), "TrialMod")
        self.assertIsNone(A.member_role([42], self.CONFIGURED))

    def test_permission_table_matches_spec(self):
        table = {
            "TrialMod": set(),
            "Mod": {"LinkStart", "Unlink", "Clear"},
            "SeniorMod": {"LinkStart", "Unlink", "Clear", "Confirm", "Hold", "TempBan"},
            "Admin": {"LinkStart", "Unlink", "Clear", "Confirm", "Hold", "TempBan", "PermBan", "Unban", "Restore"},
            "Owner": set(A.ACTION_MIN_ROLE),
        }
        for role, expected in table.items():
            got = {a for a in A.ACTION_MIN_ROLE if A.allowed(role, a)}
            self.assertEqual(got, expected, role)
        self.assertFalse(A.allowed(None, "Clear"))

    def test_case_view_shows_only_allowed_buttons(self):
        open_case = {"UserId": 9, "Status": "Open", "HeldRewards": [{"At": 1}]}
        self.assertEqual(A.visible_buttons(open_case, "TrialMod"), [])
        self.assertEqual(A.visible_buttons(open_case, "Mod"), ["Clear"])
        self.assertEqual(A.visible_buttons(open_case, "SeniorMod"), ["Clear", "Confirm", "HoldOn", "TempBan"])
        self.assertEqual(A.visible_buttons(open_case, "Admin"), ["Clear", "Confirm", "HoldOn", "TempBan", "PermBan", "Restore"])
        banned = {"UserId": 9, "Status": "Banned", "Hold": True}
        self.assertEqual(A.visible_buttons(banned, "Admin"), ["Clear", "Confirm", "HoldOff", "Unban"])

    def test_refusal_messages(self):
        self.assertEqual(A.denied_message("PermBan"), "Administrators and above can use PermBan.")
        self.assertEqual(A.denied_message("Clear"), "Trial Moderators cannot send actions.")


# ---------------------------------------------------------------- full action flow
class RunTest(unittest.TestCase):
    def go(self, rbx, actor, action, arg, wait=0.3):
        async def main():
            results = A.Results(rbx, interval=0.05)
            out = await A.run(rbx, results, actor, action, arg, wait=wait, case_lookup=rbx.get_case)
            return out
        return run(main())

    def test_trial_mod_cannot_act_and_nothing_is_queued(self):
        rbx = FakeRoblox()
        rbx.link()
        out = self.go(rbx, A.Actor(ME, "t", "TrialMod"), "Clear", {"UserId": TARGET})
        self.assertFalse(out.ok)
        self.assertNotIn("BotQueue", rbx.data)

    def test_unlinked_member_is_told_to_link(self):
        rbx = FakeRoblox()
        out = self.go(rbx, A.Actor(ME, "m", "Mod"), "Clear", {"UserId": TARGET})
        self.assertEqual((out.ok, out.message), (False, A.LINK_FIRST))
        self.assertNotIn("BotQueue", rbx.data)

    def test_ban_needs_a_reason(self):
        rbx = FakeRoblox()
        rbx.link()
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "PermBan", {"UserId": TARGET, "Reason": "  "})
        self.assertEqual(out.message, "Write a reason first.")

    def test_result_is_returned_and_ping_sent(self):
        rbx = FakeRoblox()
        rbx.link()
        rbx.answer(ok=False, message="Administrators and above can give permanent bans.")
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "PermBan", {"UserId": TARGET, "Reason": "aimbot"})
        self.assertEqual((out.ok, out.message), (False, "Administrators and above can give permanent bans."))
        self.assertEqual(rbx.pings, [{"Kind": "BotQueue"}])
        self.assertEqual(rbx.bans, [])

    def test_no_server_reply_for_non_ban(self):
        rbx = FakeRoblox()
        rbx.link()
        out = self.go(rbx, A.Actor(ME, "m", "Mod"), "Clear", {"UserId": TARGET})
        self.assertIsNone(out.ok)
        self.assertEqual(out.message, A.NO_SERVER)
        self.assertIsNotNone(out.late)
        self.assertEqual(rbx.bans, [])

    def test_ban_fallback_bans_then_queues_already_banned(self):
        rbx = FakeRoblox()
        rbx.link()
        rbx.ranks = {MY_ACCOUNT: 251}
        rbx.cases[TARGET] = {"UserId": TARGET, "CaseNumber": 3}
        out = self.go(rbx, A.Actor(ME, "Senior", "SeniorMod"), "TempBan", {"UserId": TARGET, "Days": 3, "Reason": "fly"})
        self.assertTrue(out.ok)
        uid, seconds, display, private = rbx.bans[0]
        self.assertEqual((uid, seconds), (TARGET, 3 * 86400))
        self.assertEqual(display, f"Banned for exploiting. Case AC-{TARGET}-3. Appeal in our Discord: {A.APPEAL} (3 days)")
        self.assertEqual(private, f"AC-{TARGET}-3 | TempBan by Discord:Senior: fly")
        queued = rbx.data["BotQueue"]
        self.assertEqual(len(queued), 2)
        self.assertNotEqual(queued[0]["Id"], queued[1]["Id"])
        self.assertNotIn("AlreadyBanned", queued[0]["Arg"])
        self.assertIs(queued[1]["Arg"]["AlreadyBanned"], True)

    def test_fallback_uses_lower_of_discord_and_group_role(self):
        rbx = FakeRoblox()
        rbx.link()
        rbx.ranks = {MY_ACCOUNT: 251}  # SeniorMod in the group, Admin in Discord
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "PermBan", {"UserId": TARGET, "Reason": "x"})
        self.assertFalse(out.ok)
        self.assertEqual(out.message, "Administrators and above can use PermBan.")
        self.assertEqual(rbx.bans, [])

    def test_fallback_refuses_own_case_and_higher_staff(self):
        rbx = FakeRoblox()
        rbx.link()
        rbx.ranks = {MY_ACCOUNT: 252, TARGET: 252}
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "PermBan", {"UserId": TARGET, "Reason": "x"})
        self.assertEqual(out.message, "That player is staff of your rank or higher.")
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "PermBan", {"UserId": MY_ACCOUNT, "Reason": "x"})
        self.assertEqual(out.message, "You cannot act on your own case.")
        self.assertEqual(rbx.bans, [])

    def test_fallback_refuses_when_linked_account_is_not_staff(self):
        rbx = FakeRoblox()
        rbx.link()
        out = self.go(rbx, A.Actor(ME, "a", "Admin"), "TempBan", {"UserId": TARGET, "Days": 1, "Reason": "x"})
        self.assertFalse(out.ok)
        self.assertIn("not AUTD staff", out.message)
        self.assertEqual(rbx.bans, [])

    def test_link_start_and_unlink_skip_the_link_check(self):
        rbx = FakeRoblox()
        rbx.answer(message="Discord account unlinked.")
        out = self.go(rbx, A.Actor(ME, "m", "Mod"), "Unlink", {})
        self.assertEqual((out.ok, out.message), (True, "Discord account unlinked."))


if __name__ == "__main__":
    unittest.main()
