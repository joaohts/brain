"""claude_login tool. Fakes only: no tmux, no claude, no real sleeping.

    .venv/bin/python -m unittest discover tests
"""

import unittest

from brain import tools


class Result:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class FakeLogin:
    """A scripted `claude auth login` in a fake tmux: it shows `screens` one
    per capture, takes typed text, and ends when the right code is entered."""

    def __init__(self, screens, good_code="GOOD#code", logged_in=False):
        self.screens, self.good_code, self.logged_in = list(screens), good_code, logged_in
        self.running, self.calls, self.typed, self.captures = False, [], [], 0

    def tmux(self, *args, timeout=15):
        self.calls.append(args)
        if args[0] == "new-session":
            self.running, self.captures = True, 0
            self.command = args[-1]
            return Result()
        if args[0] == "kill-session":
            self.running = False
            return Result()
        if not self.running:
            return Result(1, stderr="can't find session")
        if args[0] == "capture-pane":
            screen = self.screens[min(self.captures, len(self.screens) - 1)]
            self.captures += 1
            return Result(stdout=screen)
        if args[0] == "send-keys":
            if "-l" in args:
                self.typed.append(args[-1])
            elif args[-1] == "Enter" and self.typed and self.typed[-1] == self.good_code:
                self.running, self.logged_in = False, True
            else:
                self.typed.append("<" + args[-1] + ">")
            return Result()
        return Result(1)

    def status(self):
        return (0, "Logged in") if self.logged_in else (1, "Not logged in")


LINK = "https://claude.example/oauth/authorize?code=true&client_id=abc&state=xyz"


class ClaudeLogin(unittest.TestCase):
    def use(self, fake):
        old = dict(tools._login)
        tools._login.update(tmux=fake.tmux, status=fake.status, sleep=lambda s: None)
        self.addCleanup(lambda: tools._login.update(old))
        return fake

    def call(self, **args):
        return tools.t_claude_login({"tier": "owner"}, args, {}, None)

    def test_start_returns_the_link_and_code_finishes_the_login(self):
        fake = self.use(FakeLogin(["Opening browser…\n", f"Browser didn't open? Use the url below\n\n{LINK}\n\nPaste code here if prompted >"]))
        out = self.call(action="start")
        self.assertIn(LINK, out)
        self.assertIn("claude auth login", fake.command)
        self.assertTrue(fake.running)
        out = self.call(action="code", text="  GOOD#code \n")
        self.assertIn("DONE", out)
        self.assertNotIn("GOOD#code", out)          # the code is never echoed
        self.assertEqual(fake.typed, ["GOOD#code"])
        self.assertFalse(fake.running)

    def test_wrong_code_is_reported_and_the_login_stays_open(self):
        fake = self.use(FakeLogin([f"{LINK}\nPaste code here >", "Invalid code. Paste code here >"]))
        self.call(action="start")
        out = self.call(action="code", text="nope")
        self.assertIn("NOT confirmed", out)
        self.assertIn("Invalid code", out)
        self.assertTrue(fake.running)

    def test_code_needs_a_waiting_login_and_a_clean_value(self):
        fake = self.use(FakeLogin([f"{LINK}\n>"]))
        self.assertIn("no login is waiting", self.call(action="code", text="x"))
        self.call(action="start")
        for bad in ("", "two words", "line\nbreak"):
            self.assertIn("code alone", self.call(action="code", text=bad))
        self.assertEqual(fake.typed, [])

    def test_a_login_that_asks_first_can_be_answered(self):
        fake = self.use(FakeLogin(["Select login method:\n > 1. Subscription\n   2. Console\n"] * 21
                                  + [f"{LINK}\nPaste code >"]))
        out = self.call(action="start")
        self.assertIn("shows no link yet", out)
        self.assertIn("Select login method", out)
        self.assertIn("must be", self.call(action="key", text="rm -rf"))
        out = self.call(action="key", text="Enter")
        self.assertIn(LINK, out)
        self.assertEqual(fake.typed, ["<Enter>"])

    def test_start_replaces_an_abandoned_login_and_cancel_ends_it(self):
        fake = self.use(FakeLogin([f"{LINK}\n>"]))
        self.call(action="start")
        self.call(action="start")
        self.assertEqual([c[0] for c in fake.calls if c[0] in ("new-session", "kill-session")],
                         ["kill-session", "new-session", "kill-session", "new-session"])
        self.assertIn("cancelled", self.call(action="cancel"))
        self.assertFalse(fake.running)
        self.assertIn("Not logged in", self.call(action="status"))

    def test_login_that_ends_at_once_reports_the_status(self):
        fake = self.use(FakeLogin(["x"], logged_in=True))
        fake.tmux = lambda *a, timeout=15: Result() if a[0] in ("new-session", "kill-session") else Result(1)
        tools._login["tmux"] = fake.tmux
        self.assertIn("ended before showing a link", self.call(action="start"))

    def test_only_the_owner_gets_the_tool(self):
        tool = next(t for t in tools.TOOLS if t["name"] == "claude_login")
        self.assertTrue(tools.allowed(tool, "owner"))
        for tier in ("family", "unknown", tools.AGENT):
            self.assertFalse(tools.allowed(tool, tier))
        self.assertIn("must be start", self.call(action="oops"))


if __name__ == "__main__":
    unittest.main()
