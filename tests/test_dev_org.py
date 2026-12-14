#!/usr/bin/env python3
"""dev-org 脚本的离线回归测试：不调用任何真实模型，用伪造的 CLI 日志 / 伪造的 CLI 可执行文件 / 临时 git 仓库覆盖关键行为。

运行：python3 -m unittest discover -s tests -v   （在包根目录执行）
本目录不在 install.sh 的发布清单内，不会被安装到目标项目。
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
PKG = Path(__file__).resolve().parent.parent
SCRIPTS = PKG / "scripts"
sys.path.insert(0, str(SCRIPTS))

import discover_models as dm  # noqa: E402
import run_member as rm  # noqa: E402

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
}


def write_jsonl(path: Path, events) -> Path:
    path.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    return path


def make_exe(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=GIT_ENV, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    ).stdout.strip()


class TmpCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="devorg-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)


# ---------------------------------------------------------------- 日志解析
class TestClaudeParser(TmpCase):
    def test_bash_failure_exit_code_and_permission_filter(self):
        log = write_jsonl(
            self.tmp / "c.log",
            [
                {"type": "system", "subtype": "init", "session_id": "s1", "model": "m", "apiKeySource": "none"},
                {"type": "assistant", "message": {"content": [
                    {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest"}},
                    {"type": "tool_use", "id": "t2", "name": "Bash", "input": {"command": "rm x"}},
                ]}},
                {"type": "user", "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "t1", "is_error": True, "content": "Exit code 3\nFAILED"},
                    {"type": "tool_result", "tool_use_id": "t2", "is_error": True,
                     "content": "This command requires approval"},
                ]}},
                {"type": "result", "is_error": False, "result": "done", "permission_denials": [], "modelUsage": {"m": {}}},
            ],
        )
        out = rm.parse_claude_log(log, role="tester")
        self.assertEqual(out["session_id"], "s1")
        self.assertEqual(len(out["command_failures"]), 1)
        self.assertEqual(out["command_failures"][0]["command"], "pytest")
        self.assertEqual(out["command_failures"][0]["exit_code"], 3)

    def test_compat_model_mismatch_is_error(self):
        log = write_jsonl(
            self.tmp / "c.log",
            [
                {"type": "system", "subtype": "init", "session_id": "s", "model": "claude-x", "apiKeySource": "none"},
                {"type": "result", "result": "ok", "modelUsage": {"claude-x": {}}},
            ],
        )
        out = rm.parse_claude_log(log, role="readonly", expected_compat_model="deepseek-chat")
        self.assertTrue(any("model mismatch" in e for e in out["errors"]))
        self.assertTrue(any("unexpected modelUsage" in e for e in out["errors"]))


class TestAgyParser(TmpCase):
    def _log(self, steps, result):
        events = [{"event": "init", "conversation_id": "c1", "init": {"model": "g"}}]
        events += [{"event": "step_update", "step_update": s} for s in steps]
        events.append({"event": "result", "result": result})
        log = write_jsonl(self.tmp / "a.log", events)
        err = self.tmp / "a.err"
        err.write_text("", encoding="utf-8")
        return log, err

    def test_readonly_read_ok_denied_command_is_warning(self):
        log, err = self._log(
            [
                {"tool_name": "read_file", "state": "DONE", "tool_info": {}},
                {"tool_name": "run_command", "state": "ERROR", "tool_info": {
                    "parameters": {"CommandLine": "touch x"},
                    "error": {"message": "permission check failed: Permission denied for command(touch)"}}},
            ],
            {"status": "SUCCESS", "response": "report", "denied_actions": ["x"]},
        )
        out = rm.parse_agy_log(log, err, readonly=True)
        self.assertEqual(out["errors"], [])
        self.assertEqual(out["command_failures"], [])
        self.assertTrue(any("expected for readonly" in w for w in out["warnings"]))

    def test_readonly_successful_write_is_violation(self):
        log, err = self._log(
            [{"tool_name": "write_to_file", "state": "DONE", "tool_info": {}}],
            {"status": "SUCCESS", "response": "r"},
        )
        out = rm.parse_agy_log(log, err, readonly=True)
        self.assertTrue(any("READONLY VIOLATION" in e for e in out["errors"]))

    def test_unknown_tool_is_warning_not_error(self):
        log, err = self._log(
            [{"tool_name": "some_new_reader", "state": "DONE", "tool_info": {}}],
            {"status": "SUCCESS", "response": "r"},
        )
        out = rm.parse_agy_log(log, err, readonly=True)
        self.assertEqual(out["errors"], [])
        self.assertTrue(any("unclassified" in w for w in out["warnings"]))

    def test_command_exit_code_parsed(self):
        log, err = self._log(
            [{"tool_name": "run_command", "state": "DONE", "tool_info": {
                "parameters": {"CommandLine": "false"}, "output": "Command exited with code 1.\n"}}],
            {"status": "SUCCESS", "response": "r"},
        )
        out = rm.parse_agy_log(log, err, readonly=False)
        self.assertEqual(out["command_failures"][0]["exit_code"], 1)

    def test_denied_actions_with_empty_response_is_error(self):
        log, err = self._log([], {"status": "SUCCESS", "response": "", "denied_actions": ["x"]})
        out = rm.parse_agy_log(log, err, readonly=True)
        self.assertTrue(any("denied_actions" in e for e in out["errors"]))


class TestCodexParser(TmpCase):
    def test_failed_command_recorded(self):
        log = write_jsonl(
            self.tmp / "x.log",
            [
                {"type": "thread.started", "thread_id": "th"},
                {"type": "item.completed", "item": {"type": "command_execution", "command": "false",
                                                    "exit_code": 1, "status": "failed", "aggregated_output": ""}},
                {"type": "item.completed", "item": {"type": "command_execution", "command": "ls",
                                                    "exit_code": 0, "status": "completed"}},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "Exit code: 1"}},
                {"type": "turn.completed"},
            ],
        )
        out = rm.parse_codex_log(log)
        self.assertEqual(out["session_id"], "th")
        self.assertEqual([f["command"] for f in out["command_failures"]], ["false"])
        self.assertEqual(out["errors"], [])

    def test_missing_turn_completed_is_error(self):
        log = write_jsonl(self.tmp / "x.log", [{"type": "thread.started", "thread_id": "th"}])
        out = rm.parse_codex_log(log)
        self.assertTrue(any("turn.completed" in e for e in out["errors"]))


# ---------------------------------------------------------------- 命令构造与参数校验
def ns(**kw):
    base = dict(role="readonly", model="m", resume="", allow_cmd=[], git_mode="worktree", agent="", add_dir=[],
                timeout=300, cwd=".")
    base.update(kw)
    return type("NS", (), base)()


class TestCommandBuilders(unittest.TestCase):
    def test_claude_isolation_flags_all_roles(self):
        for role, tools in rm.CLAUDE_ROLE_TOOLS.items():
            cmd = rm.build_claude_cmd("claude", ns(role=role))
            self.assertIn("--restricted", cmd)
            self.assertIn("--strict-mcp-config", cmd)
            self.assertEqual(cmd[cmd.index("--tools") + 1], tools)
        self.assertNotIn("Bash", rm.CLAUDE_ROLE_TOOLS["readonly"])

    def test_agy_readonly_denies_commands_and_prompt_not_in_argv(self):
        cmd = rm.build_agy_cmd("agy", ns(role="readonly", add_dir=["/d"]))
        settings = json.loads(cmd[cmd.index("--settings") + 1])
        self.assertIn("command(*)", settings["permissions"]["deny"])
        self.assertEqual(settings["permissions"]["allow"], [])
        self.assertIn("-p=", cmd)
        self.assertEqual(cmd[cmd.index("--input-format") + 1], "stream-json")
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], "/d")
        msg = json.loads(rm.build_agy_stdin("hi"))
        self.assertEqual(msg, {"event": "user", "message": {"role": "user", "content": "hi"}})

    def test_agy_tester_has_no_accept_edits(self):
        cmd = rm.build_agy_cmd("agy", ns(role="tester", allow_cmd=["pytest"]))
        self.assertNotIn("--mode", cmd)

    def test_codex_sandbox_before_resume(self):
        with mock.patch.object(rm, "_is_git_repo", return_value=True):
            cmd = rm.build_codex_cmd("codex", ns(role="dev", resume="th1"))
        self.assertLess(cmd.index("--sandbox"), cmd.index("resume"))
        self.assertEqual(cmd[cmd.index("--sandbox") + 1], "workspace-write")


class TestRunMemberMain(TmpCase):
    def _main(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            rc = rm.main(list(argv))
        return rc, json.loads(buf.getvalue())

    def _common(self, prompt="hi"):
        pf = self.tmp / "p.txt"
        pf.write_text(prompt, encoding="utf-8")
        return ["--cwd", str(self.tmp), "--prompt-file", str(pf), "--log-dir", str(self.tmp / "logs")]

    def test_codex_tester_rejected(self):
        rc, out = self._main("--provider", "codex", "--role", "tester", "--model", "m", *self._common())
        self.assertEqual(rc, 1)
        self.assertIsNone(out["exit_code"])
        self.assertTrue(any("run_tests.py" in e for e in out["errors"]))

    def test_codex_auto_model_resolves_by_difficulty(self):
        pool = ("OpenAI", "gpt-6.2-sol", ["gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"])
        for difficulty, expected in (("hard", "gpt-6.3-astra"), ("easy", "gpt-6.1-terra"), ("", "gpt-6.2-sol")):
            extra = ("--difficulty", difficulty) if difficulty else ()
            with mock.patch.object(rm, "read_codex_config_and_models", return_value=pool), \
                    mock.patch.object(rm, "find_codex_bin", return_value=None):
                rc, out = self._main("--provider", "codex", "--role", "readonly", "--model", "auto",
                                     *extra, *self._common())
            self.assertEqual(rc, 1)
            self.assertEqual(out["model"], expected, difficulty)
            self.assertIn("codex binary not found", out["errors"])

    def test_auto_model_argument_guards(self):
        cases = [
            ("--provider", "claude", "--role", "readonly", "--model", "auto"),
            ("--provider", "codex", "--role", "readonly", "--model", "gpt-6.2-sol", "--difficulty", "hard"),
            ("--provider", "codex", "--role", "dev", "--model", "auto", "--resume", "abc"),
        ]
        for argv in cases:
            rc, out = self._main(*argv, *self._common())
            self.assertEqual(rc, 1, argv)
            self.assertIsNone(out["exit_code"])

    def test_readonly_allow_cmd_rejected(self):
        rc, out = self._main("--provider", "claude", "--role", "readonly", "--model", "m",
                             "--allow-cmd", "ls", *self._common())
        self.assertEqual(rc, 1)

    def test_agy_oversize_prompt_rejected(self):
        with mock.patch.object(rm, "find_agy_bin", return_value="/bin/echo"):
            rc, out = self._main("--provider", "agy", "--role", "readonly", "--model", "m",
                                 *self._common("x" * (rm.AGY_MAX_PROMPT_BYTES + 1)))
        self.assertEqual(rc, 1)
        self.assertTrue(any("truncates" in e for e in out["errors"]))

    def test_fake_claude_tester_failure_makes_ok_false(self):
        events = [
            {"type": "system", "subtype": "init", "session_id": "s", "model": "m"},
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "pytest"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "t", "is_error": True, "content": "Exit code 1"}]}},
            {"type": "result", "result": "tests passed!", "permission_denials": []},
        ]
        data = self.tmp / "events.jsonl"
        write_jsonl(data, events)
        fake = make_exe(self.tmp / "claude", f'cat > /dev/null\ncat "{data}"\n')
        with mock.patch.object(rm, "find_claude_bin", return_value=str(fake)):
            rc, out = self._main("--provider", "claude", "--role", "tester", "--model", "m",
                                 "--allow-cmd", "pytest", *self._common())
        self.assertFalse(out["ok"])
        self.assertEqual(rc, 1)
        self.assertEqual(out["command_failures"][0]["exit_code"], 1)

    def test_timeout_kills_process_group_without_orphans(self):
        marker = f"devorg-orphan-{os.getpid()}-{time.time_ns()}"
        fake = make_exe(self.tmp / "claude", f'sh -c "sleep 30; echo {marker}" &\nsleep 30\n')
        with mock.patch.object(rm, "find_claude_bin", return_value=str(fake)), \
                mock.patch.object(rm, "OUTER_GRACE_SECONDS", 0):
            start = time.monotonic()
            rc, out = self._main("--provider", "claude", "--role", "readonly", "--model", "m",
                                 "--timeout", "1", *self._common())
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(out["exit_code"], 124)
        time.sleep(0.5)
        ps = subprocess.run(["pgrep", "-f", marker], stdout=subprocess.PIPE, text=True)
        self.assertEqual(ps.stdout.strip(), "", "orphan process survived")

    def test_secret_sentinel_ignores_banner(self):
        sh = make_exe(self.tmp / "fakesh", 'printf "BANNER-NO-NEWLINE"\nexec /bin/sh "$@"\n')
        env = {k: v for k, v in os.environ.items() if k != "DEVORG_TEST_KEY"}
        env["SHELL"] = str(sh)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(rm.load_secret_from_shell("DEVORG_TEST_KEY"), "")


# ---------------------------------------------------------------- run_tests.py
class TestRunTests(TmpCase):
    def run_tests(self, *args):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "run_tests.py"), "--cwd", str(self.repo), "--log-dir",
             str(self.tmp / "logs"), *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        return proc.returncode, json.loads(proc.stdout)

    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "init")

    def test_failure_stops_and_records_exit_code(self):
        rc, out = self.run_tests("--cmd", "true", "--cmd", "sh -c 'exit 3'", "--cmd", "true",
                                 "--version-cmd", "python3 --version")
        self.assertEqual(rc, 1)
        self.assertFalse(out["ok"])
        self.assertEqual([r["exit_code"] for r in out["results"]], [0, 3])
        self.assertEqual(out["head_sha"], git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(out["environment"]["versions"][0]["exit_code"], 0)

    def test_success(self):
        rc, out = self.run_tests("--cmd", "true")
        self.assertEqual((rc, out["ok"]), (0, True))

    def test_timeout(self):
        rc, out = self.run_tests("--cmd", "sleep 5", "--timeout", "1")
        self.assertTrue(out["results"][0]["timed_out"])
        self.assertEqual(out["results"][0]["exit_code"], 124)

    def test_shell_operators_rejected(self):
        rc, out = self.run_tests("--cmd", "true && rm -rf x")
        self.assertEqual(rc, 1)
        self.assertIn("split into separate", out["errors"][0])

    def test_worktree_write_warning(self):
        rc, out = self.run_tests("--cmd", "touch new.txt")
        self.assertTrue(out["ok"])
        self.assertTrue(out["warnings"])


# ---------------------------------------------------------------- discover_models.py
class TestDiscover(unittest.TestCase):
    def test_exact_ok(self):
        for good in ("OK", "ok.", "`OK`", '"OK"'):
            self.assertTrue(dm._is_exact_ok(good), good)
        for bad in ("NOT OK", "OK, done", ""):
            self.assertFalse(dm._is_exact_ok(bad), bad)

    CODEX_POOL = [
        "gpt-5.6-sol", "gpt-5.6-terra", "gpt-6-astra", "gpt-6-sol", "gpt-6.1-sol",
        "gpt-6.1-terra", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-6.3-astra", "gpt-5.9",
    ]

    def test_codex_tier_classification(self):
        self.assertEqual(dm.codex_model_tier("gpt-6.3-astra"), "hard")
        self.assertEqual(dm.codex_model_tier("gpt-6.2-sol"), "normal")
        self.assertEqual(dm.codex_model_tier("gpt-6.1-terra"), "easy")
        self.assertEqual(dm.codex_model_tier("gpt-7-mini"), "easy")
        self.assertEqual(dm.codex_model_tier("gpt-5.9"), "other")
        self.assertEqual(dm.codex_model_tier("gpt-6-solar"), "other")  # 按分段匹配，不误判子串

    def test_codex_tier_candidates_by_difficulty(self):
        self.assertEqual(dm.codex_tier_candidates(self.CODEX_POOL, "hard")[:3],
                         ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra"])
        self.assertEqual(dm.codex_tier_candidates(self.CODEX_POOL, "normal")[:2], ["gpt-6.2-sol", "gpt-6.1-sol"])
        self.assertEqual(dm.codex_tier_candidates(self.CODEX_POOL, "easy")[:2], ["gpt-6.1-terra", "gpt-5.6-terra"])
        # 未识别系列垫底
        self.assertEqual(dm.codex_tier_candidates(self.CODEX_POOL, "normal")[-1], "gpt-5.9")

    def test_codex_tier_numeric_version_sort(self):
        got = dm.codex_tier_candidates(["gpt-6.2-sol", "gpt-6.10-sol"], "normal")
        self.assertEqual(got, ["gpt-6.10-sol", "gpt-6.2-sol"])

    def test_codex_tier_fallback_when_tier_empty(self):
        only_sol_astra = ["gpt-6.2-sol", "gpt-6.3-astra"]
        self.assertEqual(dm.codex_tier_candidates(only_sol_astra, "easy"), ["gpt-6.2-sol", "gpt-6.3-astra"])
        self.assertEqual(dm.codex_tier_candidates(["gpt-6.1-terra", "gpt-6.3-astra"], "normal"),
                         ["gpt-6.3-astra", "gpt-6.1-terra"])
        with self.assertRaises(ValueError):
            dm.codex_tier_candidates(only_sol_astra, "extreme")

    def test_smoke_codex_tiers_records_each_tier_and_dedups(self):
        calls = []

        def fake_smoke(prov, model):
            calls.append(model)
            return ("", "not supported") if model == "gpt-6.3-astra" else (model, "")

        item = {"configured_model": "", "models": self.CODEX_POOL, "ready": True}
        dm._smoke_codex_tiers(item, fake_smoke)
        self.assertEqual(item["tier_models"],
                         {"hard": "gpt-6.2-astra", "normal": "gpt-6.2-sol", "easy": "gpt-6.1-terra"})
        self.assertEqual(len(calls), len(set(calls)))
        self.assertTrue(item["smoke"].startswith("PASS (easy=gpt-6.1-terra"))

    def test_agy_candidates_prefer_low_tier_not_gemini_substring(self):
        got = dm._agy_smoke_candidates({"models": ["gemini-4-neon-high", "gemini-4-neon-low", "x-flash"]})
        self.assertEqual(got, ["gemini-4-neon-low", "x-flash"])

    def test_markdown_cell_escaping(self):
        row = dm.render_markdown([{"provider": "p", "status_label": "s", "auth": "a", "models": [],
                                   "notes": "n|1\nn2", "smoke": "FAIL: a|b"}], True).splitlines()[-1]
        self.assertIn("FAIL: a\\|b", row)
        self.assertIn("n\\|1 n2", row)

    def test_run_cmd_timeout_no_orphans(self):
        marker = f"devorg-dm-{os.getpid()}-{time.time_ns()}"
        rc, _, err = dm.run_cmd(["sh", "-c", f'sh -c "sleep 30; echo {marker}" & sleep 30'], timeout=1)
        self.assertEqual(rc, 124)
        time.sleep(0.5)
        ps = subprocess.run(["pgrep", "-f", marker], stdout=subprocess.PIPE, text=True)
        self.assertEqual(ps.stdout.strip(), "")


# ---------------------------------------------------------------- worktree.sh
class TestWorktree(TmpCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "r"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        (self.repo / ".gitignore").write_text("build/\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "init")
        self.base = self.tmp / ".worktrees" / "r-demo"

    def wt(self, *args):
        return subprocess.run(["/bin/bash", str(SCRIPTS / "worktree.sh"), *args], cwd=self.repo, env=GIT_ENV,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_merge_requires_matching_sha(self):
        self.assertEqual(self.wt("init", "demo").returncode, 0)
        self.assertEqual(self.wt("add", "demo", "ga", "T1").returncode, 0)
        g = self.base / "ga"
        (g / "f").write_text("x")
        git(g, "add", "f")
        git(g, "commit", "-qm", "t1")
        sha = git(g, "rev-parse", "HEAD")
        self.assertEqual(self.wt("merge", "demo", "T1").returncode, 2)
        self.assertEqual(self.wt("merge", "demo", "T1", "--expected-sha", "").returncode, 2)
        self.assertEqual(self.wt("merge", "demo", "T1", "--expected-sha", "feature/demo-T1").returncode, 2)
        # 同名 tag 指向其他提交时仍按 refs/heads 解析分支
        git(self.repo, "tag", "feature/demo-T1", "HEAD")
        wrong = git(self.repo, "rev-parse", "HEAD")
        self.assertEqual(self.wt("merge", "demo", "T1", "--expected-sha", wrong).returncode, 1)
        ok = self.wt("merge", "demo", "T1", "--expected-sha", sha[:10])
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_cleanup_preflight_blocks_then_succeeds(self):
        self.wt("init", "demo")
        self.wt("add", "demo", "ga", "T1")
        self.wt("add", "demo", "gb", "T2")
        (self.base / "ga" / "build").mkdir()
        (self.base / "ga" / "build" / "o").write_text("o")
        (self.base / "gb" / "dirty.txt").write_text("d")
        git(self.base / "gb", "checkout", "-q", "--detach")
        git(self.base / "gb", "commit", "-q", "--allow-empty", "-m", "orphan")
        res = self.wt("cleanup", "demo")
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stderr.count("BLOCK:"), 2)
        self.assertTrue((self.base / "ga").exists(), "nothing may be removed when preflight fails")
        (self.base / "gb" / "dirty.txt").unlink()
        git(self.base / "gb", "branch", "keep-orphan")
        res = self.wt("cleanup", "demo")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("INFO:", res.stdout)
        self.assertFalse(self.base.exists())
        self.assertIn("feature/demo-T2", git(self.repo, "branch"))


# ---------------------------------------------------------------- install.sh
class TestInstall(TmpCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "src"
        shutil.copytree(PKG, self.src, ignore=shutil.ignore_patterns("__pycache__"))
        (self.src / ".env").write_text("SECRET=1")
        (self.src / "logs").mkdir(exist_ok=True)

    def install(self, *args):
        return subprocess.run(["/bin/bash", str(self.src / "scripts" / "install.sh"), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=GIT_ENV)

    def test_manifest_only(self):
        proj = self.tmp / "p"
        self.assertEqual(self.install(str(proj)).returncode, 0)
        dest = proj / ".claude" / "skills" / "dev-org"
        files = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
        self.assertIn("SKILL.md", files)
        self.assertIn("scripts/run_tests.py", files)
        self.assertFalse(any(f.startswith(("tests", "logs", ".env")) for f in files), files)

    def test_rollback_keeps_old_version_and_no_lock(self):
        proj = self.tmp / "p"
        self.install(str(proj))
        dest = proj / ".claude" / "skills" / "dev-org"
        (dest / "MARK").write_text("old")
        bad = self.src / "references" / "zz-unreadable.md"
        bad.write_text("x")
        bad.chmod(0)
        self.addCleanup(bad.chmod, 0o644)
        res = self.install(str(proj), "--force")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual((dest / "MARK").read_text(), "old")
        leftovers = [p.name for p in dest.parent.iterdir() if p.name != "dev-org"]
        self.assertEqual(leftovers, [])

    def test_symlink_escape_rejected(self):
        proj = self.tmp / "p"
        outside = self.tmp / "outside"
        proj.mkdir()
        outside.mkdir()
        (proj / ".claude").symlink_to(outside)
        res = self.install(str(proj))
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
