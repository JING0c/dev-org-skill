#!/usr/bin/env python3
"""不经 LLM、直接执行已批准测试命令并留存真实证据的测试执行器。

为什么需要：LLM 成员汇报的“测试通过/退出码”可能并未真实执行（实测出现过未跑命令却回答退出码的情况），
且 codex 无法在 workspace-write 下限制测试员的命令与写入。因此测试默认由 Leader（或一级员工）用本脚本执行：
- 每条 --cmd 用 shlex 拆成 argv 直接执行（不经 shell），拒绝 && / | / ; 等拼接，需拆成多条 --cmd。
- 每条命令独立进程组 + 超时，超时清理整个进程组（复用 run_member 的清理逻辑）。
- 记录被测提交（HEAD SHA / 分支）、运行环境版本、每条命令的退出码、耗时与完整输出日志路径。
- 前后对比 git status --porcelain，测试改动了工作区时给出警告（测试不应写跟踪文件）。
输出 JSON 汇总；全部命令退出码为 0 且未超时才 ok=true，进程退出码 0，否则为 1。
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse
import json
import os
import platform
import re
import shlex
import signal
import subprocess
import time
from typing import Any, Dict, List, Optional

from run_member import _atomic_write_text, _terminate_pg

SHELL_OPERATORS = frozenset({"&&", "||", "|", ";", ">", ">>", "<", "&"})
DEFAULT_TIMEOUT = 600
OUTPUT_TAIL_CHARS = 2000


def _git(cwd: str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", cwd, *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _run_one(argv: List[str], *, cwd: str, log_path: Path, timeout: int) -> Dict[str, Any]:
    start = time.monotonic()
    timed_out = False
    with log_path.open("w", encoding="utf-8") as fout:
        try:
            proc = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=fout,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            fout.write(f"[run_tests] failed to launch: {exc}\n")
            return {"exit_code": 127, "timed_out": False, "duration_s": 0.0}
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            _terminate_pg(proc.pid, proc)
        else:
            # 正常退出后也清理可能残留的后台子进程（如测试拉起的服务）
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:  # 进程组已空：Linux 报 ESRCH，macOS 可能报 EPERM
                pass
    return {
        "exit_code": 124 if timed_out else proc.returncode,
        "timed_out": timed_out,
        "duration_s": round(time.monotonic() - start, 2),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="直接执行测试命令并记录真实退出码与输出（不经 LLM）")
    parser.add_argument("--cwd", required=True, help="测试运行目录（小组 worktree 或集成分支目录）")
    parser.add_argument("--cmd", action="append", required=True, help="测试命令（可重复，按顺序执行，不经 shell）")
    parser.add_argument("--version-cmd", action="append", default=[], help="环境版本查询命令（可重复，如 'python3 --version'）")
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help=f"单条命令超时秒数（默认 {DEFAULT_TIMEOUT}）")
    parser.add_argument("--log-dir", required=True, help="日志目录（建议放在仓库外）")
    parser.add_argument("--name", default="tests", help="本次测试标识，用于日志命名")
    parser.add_argument("--keep-going", action="store_true", help="某条命令失败后继续执行后续命令（默认失败即停）")
    parser.add_argument("--json-out", default="", help="把 JSON 汇总原子写入该文件")
    args = parser.parse_args(argv)

    errors: List[str] = []
    if not Path(args.cwd).is_dir():
        errors.append(f"--cwd does not exist or is not a directory: {args.cwd}")
    if args.timeout <= 0:
        errors.append("--timeout must be > 0")
    parsed_cmds: List[List[str]] = []
    for raw in args.cmd + args.version_cmd:
        try:
            tokens = shlex.split(raw)
        except ValueError as exc:
            errors.append(f"cannot parse command {raw!r}: {exc}")
            continue
        if not tokens:
            errors.append("empty --cmd/--version-cmd")
            continue
        bad = [t for t in tokens if t in SHELL_OPERATORS]
        if bad:
            errors.append(f"shell operators {bad} are not supported in {raw!r}; split into separate --cmd entries")
        parsed_cmds.append(tokens)
    if errors:
        print(json.dumps({"ok": False, "errors": errors}, ensure_ascii=False, indent=2))
        return 1

    cwd = str(Path(args.cwd).resolve())
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", args.name) or "tests"
    stamp = f"{int(time.time())}_{os.getpid()}"

    head_sha = _git(cwd, "rev-parse", "HEAD")
    branch = _git(cwd, "rev-parse", "--abbrev-ref", "HEAD")
    status_before = _git(cwd, "status", "--porcelain")

    environment: Dict[str, Any] = {"platform": platform.platform(), "runner_python": sys.version.split()[0]}
    versions: List[Dict[str, Any]] = []
    for raw in args.version_cmd:
        tokens = shlex.split(raw)
        try:
            proc = subprocess.run(tokens, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
            versions.append({"command": raw, "exit_code": proc.returncode, "output": proc.stdout.strip()[:500]})
        except (OSError, subprocess.TimeoutExpired) as exc:
            versions.append({"command": raw, "exit_code": None, "output": str(exc)})
    environment["versions"] = versions

    results: List[Dict[str, Any]] = []
    all_ok = True
    for i, raw in enumerate(args.cmd):
        tokens = shlex.split(raw)
        log_path = log_dir / f"{safe_name}_{stamp}_cmd{i + 1}.log"
        print(f"[run_tests] running ({i + 1}/{len(args.cmd)}): {raw}  log={log_path}", file=sys.stderr, flush=True)
        res = _run_one(tokens, cwd=cwd, log_path=log_path, timeout=args.timeout)
        text = log_path.read_text(encoding="utf-8", errors="replace")
        res.update({"command": raw, "argv": tokens, "log_path": str(log_path), "output_tail": text[-OUTPUT_TAIL_CHARS:]})
        results.append(res)
        if res["exit_code"] != 0:
            all_ok = False
            if not args.keep_going:
                break

    status_after = _git(cwd, "status", "--porcelain")
    head_after = _git(cwd, "rev-parse", "HEAD")
    warnings: List[str] = []
    if status_after != status_before:
        warnings.append("git status changed during tests (tests wrote to the working tree); inspect before committing")
    if head_after != head_sha:
        errors.append(f"HEAD moved during tests ({head_sha} -> {head_after}); results do not bind to one commit")
    skipped = [c for c in args.cmd[len(results):]]
    if skipped:
        errors.append(f"skipped after failure: {skipped}")

    summary = {
        "ok": all_ok and not errors,
        "cwd": cwd,
        "head_sha": head_sha,
        "branch": branch,
        "environment": environment,
        "results": results,
        "errors": errors,
        "warnings": warnings,
    }
    out = json.dumps(summary, ensure_ascii=False, indent=2)
    if args.json_out:
        _atomic_write_text(Path(args.json_out), out)
    print(out)
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
