import io
import json
import os
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills" / "signalbox" / "scripts"))

from signalbox import cli, hosts, pools, routing, state  # noqa: E402
from signalbox.pools import Reading, Window  # noqa: E402


def iso(hours_from_now: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours_from_now)).isoformat()


class Sandbox(unittest.TestCase):
    """Fake home, state, and config dirs, and an empty PATH plus fake CLIs."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.env = mock.patch.dict(os.environ, {
            "SIGNALBOX_HOME": str(self.tmp / "home"),
            "SIGNALBOX_STATE_DIR": str(self.tmp / "state"),
            "SIGNALBOX_CONFIG": str(self.tmp / "routing.toml"),
            "PATH": str(self.bin),
        })
        self.env.start()
        self.cfg = routing.load_config()

    def tearDown(self):
        self.env.stop()

    def fake_cli(self, name: str, script: str = "exit 0") -> None:
        p = self.bin / name
        p.write_text(f"#!/bin/sh\n{script}\n")
        p.chmod(0o755)


class ParseTests(unittest.TestCase):
    def test_claude(self):
        r = pools.parse_claude({
            "five_hour": {"utilization": 40.0, "resets_at": iso(2)},
            "seven_day": {"utilization": 10.0, "resets_at": iso(100)},
            "extra_usage": {"is_enabled": True},
        })
        self.assertTrue(r.ok and r.overage)
        self.assertEqual([w.label for w in r.windows], ["5h", "7d"])
        # 3 of 5 hours elapsed → 60% of the window; 40% used is 20 points under pace.
        self.assertAlmostEqual(r.windows[0].ahead_of_pace, -20, delta=1)

    def test_cursor(self):
        auto, api = pools.parse_cursor({
            "billingCycleEnd": iso(24 * 10),
            "individualUsage": {"plan": {"autoPercentUsed": 84, "apiPercentUsed": 100}, "onDemand": {"enabled": False}},
        })
        self.assertEqual((auto.pool, auto.windows[0].used_pct), ("cursor-auto", 84))
        self.assertEqual((api.pool, api.windows[0].used_pct), ("cursor-api", 100))

    def test_codex_token_count_event(self):
        line = json.dumps({"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {
            "primary": {"used_percent": 30.0, "window_minutes": 300, "resets_in_seconds": 3600},
            "secondary": {"used_percent": 55.0, "window_minutes": 10080, "resets_at": time.time() + 86400},
        }}})
        r = pools.parse_codex_line(line, time.time())
        self.assertEqual([(w.label, w.used_pct) for w in r.windows], [("5h", 30.0), ("7d", 55.0)])
        self.assertIsNotNone(r.windows[0].resets_at)

    def test_codex_ignores_other_lines(self):
        self.assertIsNone(pools.parse_codex_line("not json", 0))
        self.assertIsNone(pools.parse_codex_line(json.dumps({"payload": {"type": "agent_message"}}), 0))


class CodexReaderTests(Sandbox):
    def test_reads_latest_session(self):
        d = self.tmp / "home" / ".codex" / "sessions" / "2026" / "11" / "26"
        d.mkdir(parents=True)
        event = {"payload": {"type": "token_count", "rate_limits": {"primary": {"used_percent": 12, "window_minutes": 300}}}}
        (d / "rollout-a.jsonl").write_text(json.dumps({"payload": {"type": "x"}}) + "\n" + json.dumps(event) + "\n")
        r = pools.read_codex()
        self.assertTrue(r.ok)
        self.assertEqual(r.windows[0].used_pct, 12)

    def test_no_logs(self):
        self.assertFalse(pools.read_codex().ok)


class StatusTests(Sandbox):
    def status(self, pool, reading, mark=None):
        return routing.pool_status(pool, reading, self.cfg, mark)[0]

    def test_thresholds(self):
        mk = lambda pct, **kw: Reading("claude", True, [Window("7d", pct, iso(84), 168)], **kw)  # half the window gone
        self.assertEqual(self.status("claude", mk(20)), "ok")
        self.assertEqual(self.status("claude", mk(80)), "tight")
        self.assertEqual(self.status("claude", mk(95)), "out")
        self.assertEqual(self.status("claude", mk(95, overage=True)), "tight")

    def test_pace_makes_tight(self):
        # 70% used with 10% of the window gone is 60 points ahead of pace.
        r = Reading("claude", True, [Window("7d", 70, iso(151), 168)])
        self.assertEqual(self.status("claude", r), "tight")

    def test_unknown_policy_and_marks(self):
        self.assertEqual(self.status("claude", Reading("claude", False, error="x")), "tight")
        self.assertEqual(self.status("cursor-auto", Reading("cursor-auto", False, error="x")), "ok")
        self.assertEqual(self.status("cursor-auto", Reading("cursor-auto", True), mark=time.time() + 60), "out")

    def test_missing_cli(self):
        self.fake_cli("claude")
        st = routing.statuses({"claude": Reading("claude", True)}, self.cfg, {})
        self.assertEqual(st["claude"][0], "ok")
        self.assertEqual(st["codex"][0], "missing")
        st = routing.statuses({}, self.cfg, {}, check_hosts=False)
        self.assertNotEqual(st["codex"][0], "missing")


class ChooseTests(Sandbox):
    def st(self, **kw):
        base = {p: ("ok", "") for p in routing.pool_hosts(self.cfg)}
        base.update({k.replace("_", "-"): (v, "") for k, v in kw.items()})
        return base

    def test_first_ok_wins(self):
        c = routing.choose("implement", "claude-frugal", self.st(), self.cfg)
        self.assertEqual(c.pick.route, "composer")

    def test_skips_out_and_prefers_ok_over_tight(self):
        c = routing.choose("review-m", "claude-frugal", self.st(cursor_api="out", codex="tight"), self.cfg)
        self.assertEqual(c.pick.route, "sonnet")
        c = routing.choose("review-m", "claude-frugal", self.st(cursor_api="out", codex="tight", claude="out"), self.cfg)
        self.assertEqual((c.pick.route, c.pick.effort), ("codex", "high"))

    def test_family_rule(self):
        c = routing.choose("review-m", "claude-frugal", self.st(cursor_api="out"), self.cfg, not_family={"openai"})
        self.assertEqual(c.pick.route, "sonnet")
        self.assertEqual(c.ladder[1].status, "skipped")

    def test_nothing_usable(self):
        st = {p: ("out", "") for p in routing.pool_hosts(self.cfg)}
        self.assertIsNone(routing.choose("implement", "claude-off", st, self.cfg).pick)

    def test_self(self):
        self.assertEqual(routing.choose("plan-m", "claude-frugal", self.st(), self.cfg).pick.route, "self")

    def test_auto_mode(self):
        self.assertEqual(routing.auto_mode(self.st(), self.cfg), "claude-frugal")
        self.assertEqual(routing.auto_mode(self.st(claude="out"), self.cfg), "claude-off")
        self.assertEqual(routing.auto_mode(self.st(cursor_auto="missing"), self.cfg), "cursor-frugal")
        self.assertEqual(routing.auto_mode(self.st(cursor_auto="out", claude="tight", codex="missing"), self.cfg), "survival")

    def test_every_ladder_names_real_routes(self):
        routes = set(self.cfg["routes"]) | {"self"}
        for mode, m in self.cfg["modes"].items():
            for phase in routing.PHASES:
                self.assertIn(phase, m, f"{mode} lacks {phase}")
                for ref in m[phase]:
                    self.assertIn(routing.parse_ref(ref)[0], routes, f"{mode}.{phase}: {ref}")

    def test_user_config_overrides_one_table(self):
        Path(os.environ["SIGNALBOX_CONFIG"]).write_text('[routes.codex]\nhost = "codex"\nmodel = "gpt-x"\npool = "codex"\n')
        cfg = routing.load_config()
        self.assertEqual(cfg["routes"]["codex"]["model"], "gpt-x")
        self.assertIn("sonnet", cfg["routes"])


class CommandTests(unittest.TestCase):
    def test_claude(self):
        argv, stdin, _ = hosts.build_command("claude", "claude-sonnet-5-5", "high", "/r", True, "brief")
        self.assertEqual(argv[1:], ["-p", "--output-format", "text", "--permission-mode", "plan",
                                    "--model", "claude-sonnet-5-5", "--effort", "high"])
        self.assertEqual(stdin, "brief")

    def test_codex(self):
        argv, stdin, notes = hosts.build_command("codex", "", "max", "/r", False, "brief")
        self.assertIn("workspace-write", argv)
        self.assertNotIn("-m", argv)
        self.assertIn('model_reasoning_effort="xhigh"', argv)
        self.assertEqual(stdin, "brief")
        self.assertTrue(any("xhigh" in n for n in notes))

    def test_cursor_and_opencode(self):
        argv, stdin, notes = hosts.build_command("cursor", "composer-2.5", "high", "/r", False, "brief")
        self.assertEqual((argv[-1], stdin), ("brief", None))
        self.assertIn("--force", argv)
        self.assertTrue(any("no effort" in n for n in notes))
        argv, _, _ = hosts.build_command("opencode", "m", None, "/r", True, "brief")
        self.assertTrue(argv[-1].startswith(hosts.READ_ONLY_PREFIX))

    def test_usage_limit_pattern(self):
        for s in ["Error: usage limit reached", "429 Too Many Requests", "You've hit your rate limit", "quota exceeded"]:
            self.assertTrue(hosts.USAGE_LIMIT.search(s), s)
        self.assertFalse(hosts.USAGE_LIMIT.search("TypeError: x is undefined"))


class CacheTests(Sandbox):
    def test_backoff_and_stale_fallback(self):
        calls = []

        def ok():
            calls.append("ok")
            return Reading("codex", True, [Window("5h", 10)])

        def fail():
            calls.append("fail")
            return Reading("codex", False, error="HTTP 429")

        with mock.patch.dict(state.READERS, {"codex": ok}):
            self.assertTrue(state.read_source("codex")[0].ok)
            state.read_source("codex")  # cached
        self.assertEqual(calls, ["ok"])
        with mock.patch.dict(state.READERS, {"codex": fail}):
            r = state.read_source("codex", fresh=True)[0]
            self.assertTrue(r.ok)
            self.assertIn("HTTP 429", r.stale)
            state.read_source("codex")  # inside the backoff: no new call
        self.assertEqual(calls, ["ok", "fail"])

    def test_ignores_foreign_cache_format(self):
        d = Path(os.environ["SIGNALBOX_STATE_DIR"])
        d.mkdir(parents=True)
        (d / "cache-v2-codex.json").write_text('{"ok": true, "_at": 9999999999}')
        with mock.patch.dict(state.READERS, {"codex": lambda: Reading("codex", True)}):
            self.assertTrue(state.read_source("codex")[0].ok)

    def test_marks(self):
        state.mark_out("claude", 1)
        self.assertIn("claude", state.marks())
        state.clear_mark("claude")
        self.assertNotIn("claude", state.marks())


class DelegateTests(Sandbox):
    def run_cli(self, *args, stdin="do the thing"):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(stdin)), redirect_stdout(out), redirect_stderr(err), \
                mock.patch.object(state, "READERS", {}):
            code = cli.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def test_usage_limit_marks_pool_out(self):
        self.fake_cli("codex", 'while read -r l; do :; done; echo "Error: You have hit your usage limit"; exit 1')
        code, out, _ = self.run_cli("delegate", "--route", "codex", "--brief", "-", "--cwd", str(self.tmp))
        self.assertEqual(code, cli.EX_USAGE_LIMIT)
        self.assertTrue(json.loads(out.strip().splitlines()[-1])["usage_limit"])
        self.assertIn("codex", state.marks())
        # The router now skips it.
        code, _, err = self.run_cli("delegate", "--route", "codex", "--brief", "-")
        self.assertEqual(code, cli.EX_USAGE_LIMIT)
        self.assertIn("is out", err)

    def test_success_passes_brief_on_stdin(self):
        self.fake_cli("codex", 'while IFS= read -r l || [ -n "$l" ]; do echo "$l"; done; exit 0')
        code, out, _ = self.run_cli("delegate", "--route", "codex@low", "--brief", "-", "--cwd", str(self.tmp),
                                    stdin="BRIEF-TEXT")
        self.assertEqual(code, 0)
        self.assertIn("BRIEF-TEXT", out)
        self.assertNotIn("codex", state.marks())

    def test_task_failure_is_not_a_usage_limit(self):
        self.fake_cli("codex", 'while read -r l; do :; done; echo "tests failed"; exit 3')
        code, _, _ = self.run_cli("delegate", "--route", "codex", "--brief", "-", "--cwd", str(self.tmp))
        self.assertEqual(code, 3)
        self.assertNotIn("codex", state.marks())


class InstallTests(Sandbox):
    def test_copies_self_contained_skill(self):
        with redirect_stdout(io.StringIO()):
            code = cli.main(["install", "--host", "claude,agents"])
        self.assertEqual(code, 0)
        for d in (".claude/skills/signalbox", ".agents/skills/signalbox"):
            root = self.tmp / "home" / d
            self.assertTrue((root / "SKILL.md").exists())
            self.assertTrue((root / "scripts" / "signalbox" / "routing.toml").exists())
            self.assertFalse(any(root.rglob("__pycache__")))


if __name__ == "__main__":
    unittest.main()
