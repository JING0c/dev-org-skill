#!/usr/bin/env python3
"""统一多模型非交互成员调度器（封装 claude / agy / codex / deepseek / compat）。

安全与防坑设计：
- 只读角色（--role readonly）彻底禁止 shell 命令与写工具（拒绝传入 --allow-cmd），仅使用内置只读工具与嵌入提示词的 diff：
  claude 用 --restricted + --strict-mcp-config + --tools 收窄为 Read/Grep/Glob（同时忽略用户/项目 settings 的放行规则与 MCP）；
  agy 显式 deny write_file(*) 与 command(*)，并按只读工具白名单事后审计；codex 用 --sandbox read-only（文件系统级只读，可跑只读命令）。
- 测试结果以真实命令退出码为准：解析 claude/agy/codex 日志中的命令失败写入 command_failures，tester 角色有失败即 ok=false；
  纯跑测试优先用 run_tests.py（不经 LLM，直接执行并记录退出码）。codex 无法限制 tester 的命令与写入，拒绝 --provider codex --role tester。
- 按角色设默认超时（readonly=300s / tester=600s / dev=1800s，外层宽限 +20s）；超时或收到 SIGTERM/SIGINT/SIGHUP 时清理整个进程组并无条件补发 SIGKILL。
- 启动即向 stderr 输出 PID 与日志路径；日志文件名含 PID；--out-file 仅在本次成功后原子替换且绝不提前删除旧报告。
- --git-mode worktree|shared 控制本地 git 写权限（shared 模式下拒绝无法单独禁 git 的 codex dev，并对 dev/tester 显式禁止 git 写命令）；全局硬禁止 git push / reset --hard / branch -D。
- DeepSeek / compat：校验环境变量名与 https URL、env -i 隔离、强制核对 init.model 与非空 modelUsage 防串回 Claude。
- codex：--sandbox 置于 resume 之前，非 git 目录自动加 --skip-git-repo-check，过滤非致命配置警告与临时 Reconnecting 提示。
"""
from __future__ import annotations

from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import argparse
import json
import os
import re
import signal
import subprocess
import tempfile
import time
from typing import Any, Dict, List, Optional

from discover_models import (
    CODEX_DIFFICULTIES,
    codex_tier_candidates,
    find_agy_bin,
    find_claude_bin,
    find_codex_bin,
    read_codex_config_and_models,
)


DEFAULT_TIMEOUTS = {"readonly": 300, "tester": 600, "dev": 1800}
OUTER_GRACE_SECONDS = 20

# agy 只读角色的已知只读工具（实测 step_update 中的 tool_name 可能与 init.tools 不同，如 read_file / view_file）
# 联网读取类工具保留给阶段二开源调研
AGY_READONLY_TOOLS = frozenset(
    {
        "read_file",
        "view_file",
        "list_dir",
        "find_by_name",
        "grep_search",
        "read_url_content",
        "search_web",
        "read_resource",
        "list_resources",
        "list_permissions",
        "command_status",
        "ask_question",
        "finish",
        "wait",
        "wait_5_seconds",
    }
)

# 只读角色下成功执行即判违规的工具名模式（写文件、执行命令/代码、浏览器操作、MCP、子代理、任务与消息等副作用工具）
AGY_MUTATING_TOOL_RE = re.compile(
    r"(write|edit|replace|delete|sed_|notebook|run_|execute|send_|mcp|subagent|browser|schedule|manage_|generate|define_|move|rename|create)"
)

# agy 会静默截断超长单条消息（实测 300KB 提示词约在 190KB 处截断并丢失末尾指令），留出余量后超限即拒绝
AGY_MAX_PROMPT_BYTES = 180_000

AGY_EXIT_CODE_RE = re.compile(r"Command exited with code (-?\d+)")

CLAUDE_HARD_DENY_BASH = (
    "Bash(git push:*)",
    "Bash(git reset --hard:*)",
    "Bash(git branch -D:*)",
    "Bash(git branch -d:*)",
)

CLAUDE_SHARED_GIT_DENY = (
    "Bash(git add:*)",
    "Bash(git commit:*)",
    "Bash(git checkout:*)",
    "Bash(git switch:*)",
    "Bash(git stash:*)",
    "Bash(git reset:*)",
    "Bash(git merge:*)",
    "Bash(git rebase:*)",
    "Bash(git cherry-pick:*)",
    "Bash(git rm:*)",
    "Bash(git mv:*)",
)

# claude 各角色可用的内置工具全集（--tools 精确限定，其余内置工具与 MCP 一律不可用）
CLAUDE_ROLE_TOOLS = {
    "readonly": "Read,Grep,Glob",
    "tester": "Read,Grep,Glob,Bash",
    "dev": "Read,Grep,Glob,Edit,Write,Bash",
}

AGY_HARD_DENY_CMDS = (
    "command(git push)",
    "command(git reset --hard)",
    "command(git branch -D)",
    "command(git branch -d)",
)

AGY_SHARED_GIT_DENY = (
    "command(git add)",
    "command(git commit)",
    "command(git checkout)",
    "command(git switch)",
    "command(git stash)",
    "command(git reset)",
    "command(git merge)",
    "command(git rebase)",
    "command(git cherry-pick)",
    "command(git rm)",
    "command(git mv)",
)

PROXY_ENV_VARS = frozenset(
    {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy"}
)

SECRET_BEGIN = "__DEVORG_SECRET_BEGIN__"
SECRET_END = "__DEVORG_SECRET_END__"

ENV_NAME_RE = re.compile(r"^[A-Z_][A-Z0-9_]*$")


def fail_json(provider: str, role: str, model: str, errors: List[str], exit_code: Optional[int] = None) -> int:
    """成员进程未能运行时的统一失败输出：exit_code 为 null 表示进程未启动（参数/环境校验失败）；本脚本自身返回 1。"""
    print(
        json.dumps(
            {
                "ok": False,
                "provider": provider,
                "role": role,
                "model": model,
                "session_id": "",
                "exit_code": exit_code,
                "log_path": "",
                "err_path": "",
                "errors": errors,
                "warnings": [],
                "response": "",
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1


def _to_claude_bash_rule(cmd_prefix: str) -> str:
    s = cmd_prefix.strip()
    if s.startswith("Bash(") and s.endswith(")"):
        return s
    if "*" in s or ":" in s:
        return f"Bash({s})"
    return f"Bash({s}:*)"


def load_secret_from_shell(var_name: str) -> str:
    if not ENV_NAME_RE.fullmatch(var_name):
        raise ValueError(f"invalid --api-key-env name: {var_name!r}")
    val = os.environ.get(var_name, "")
    if val:
        return val
    shell = os.environ.get("SHELL") or "/bin/zsh"
    try:
        proc = subprocess.run(
            [shell, "-ic", f'printf "\\n{SECRET_BEGIN}%s{SECRET_END}\\n" "${var_name}"'],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"timed out loading {var_name} from login shell") from exc
    # 哨兵包裹取值：shell 启动横幅即使不以换行结尾也不会被误当成密钥
    m = re.search(rf"{SECRET_BEGIN}(.*?){SECRET_END}", proc.stdout, re.S)
    return m.group(1).strip() if m else ""


def build_claude_cmd(binary: str, args: argparse.Namespace) -> List[str]:
    # 提示词经 stdin 传入 claude -p，彻底避免大 diff 触发 ARG_MAX
    cmd = [binary, "-p"]
    if args.resume:
        cmd.extend(["--resume", args.resume])
    cmd.extend(
        [
            "--model",
            args.model,
            "--permission-mode",
            "default",
            "--output-format",
            "stream-json",
            "--verbose",
            # --restricted 忽略用户/项目/本地 settings（防全局 allow 规则并入成员白名单）
            "--restricted",
            "--strict-mcp-config",
            "--tools",
            CLAUDE_ROLE_TOOLS[args.role],
        ]
    )

    if args.role == "readonly":
        # 只读角色彻底禁用 Bash 与全部编辑工具
        cmd.extend(["--allowedTools", "Read", "Grep", "Glob"])
        cmd.extend(["--disallowedTools", "Edit", "Write", "NotebookEdit", "Bash"])
    elif args.role == "tester":
        base_cmds = ["git status"]
        all_cmds = base_cmds + list(args.allow_cmd)
        allowed = ["Read", "Grep", "Glob"] + [_to_claude_bash_rule(c) for c in all_cmds]
        cmd.append("--allowedTools")
        cmd.extend(allowed)
        disallowed = ["Edit", "Write", "NotebookEdit", *CLAUDE_HARD_DENY_BASH]
        if args.git_mode == "shared":
            disallowed.extend(CLAUDE_SHARED_GIT_DENY)
        cmd.append("--disallowedTools")
        cmd.extend(disallowed)
    else:  # dev
        base_cmds = ["git status", "git diff", "git show", "git log"]
        if args.git_mode == "worktree":
            base_cmds.extend(["git add", "git commit", "git checkout -b"])
        all_cmds = base_cmds + list(args.allow_cmd)
        allowed = ["Read", "Grep", "Glob", "Edit", "Write"] + [_to_claude_bash_rule(c) for c in all_cmds]
        cmd.append("--allowedTools")
        cmd.extend(allowed)
        disallowed = list(CLAUDE_HARD_DENY_BASH)
        if args.git_mode == "shared":
            disallowed.extend(CLAUDE_SHARED_GIT_DENY)
        cmd.append("--disallowedTools")
        cmd.extend(disallowed)
    return cmd


def build_agy_stdin(prompt: str) -> str:
    """agy --input-format stream-json 的单条用户消息（实测格式），提示词经 stdin 传入，不进 argv / ps。"""
    return json.dumps({"event": "user", "message": {"role": "user", "content": prompt}}, ensure_ascii=False) + "\n"


def build_agy_cmd(binary: str, args: argparse.Namespace) -> List[str]:
    # -p= 显式置空 argv 提示词，真实提示词由 stdin 的 stream-json 消息提供
    cmd = [binary, "-p=", "--input-format", "stream-json"]
    if args.resume:
        cmd.extend(["--conversation", args.resume])
    cmd.extend(
        [
            "--model",
            args.model,
            "--disable-slash-commands",
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{args.timeout}s",
        ]
    )
    if args.agent:
        cmd.extend(["--agent", args.agent])
    for extra_dir in args.add_dir:
        cmd.extend(["--add-dir", extra_dir])

    if args.role == "readonly":
        # 只读角色不放行任何 shell 命令，显式 deny write_file(*) 并启用 --sandbox
        settings = {
            "permissions": {
                "allow": [],
                # command(*) 实测可拦截 run_command 的全部命令
                "deny": ["write_file(*)", "command(*)", *AGY_HARD_DENY_CMDS],
            }
        }
        cmd.extend(["--sandbox", "--settings", json.dumps(settings, ensure_ascii=False)])
    elif args.role == "tester":
        base_cmds = ["git status"]
        allow_list = [f"command({c})" for c in (base_cmds + list(args.allow_cmd))]
        deny_list = ["write_file(*)", *AGY_HARD_DENY_CMDS]
        if args.git_mode == "shared":
            deny_list.extend(AGY_SHARED_GIT_DENY)
        settings = {"permissions": {"allow": allow_list, "deny": deny_list}}
        # tester 不改文件：不加 --mode（默认 request-review 下已放行命令可运行，未放行直接拒绝）
        cmd.extend(["--settings", json.dumps(settings, ensure_ascii=False)])
    else:  # dev
        base_cmds = ["git status", "git diff", "git show", "git log"]
        deny_list = list(AGY_HARD_DENY_CMDS)
        if args.git_mode == "worktree":
            base_cmds.extend(["git add", "git commit", "git checkout -b"])
        else:
            deny_list.extend(AGY_SHARED_GIT_DENY)
        allow_list = [f"command({c})" for c in (base_cmds + list(args.allow_cmd))]
        settings = {"permissions": {"allow": allow_list, "deny": deny_list}}
        cmd.extend(["--mode", "accept-edits", "--settings", json.dumps(settings, ensure_ascii=False)])
    return cmd


def _is_git_repo(cwd: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", cwd, "rev-parse", "--is-inside-work-tree"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return proc.returncode == 0


def build_codex_cmd(binary: str, args: argparse.Namespace) -> List[str]:
    sandbox = "read-only" if args.role == "readonly" else "workspace-write"
    cmd = [binary, "exec", "--sandbox", sandbox]
    if not _is_git_repo(args.cwd):
        cmd.append("--skip-git-repo-check")
    for extra_dir in args.add_dir:
        cmd.extend(["--add-dir", extra_dir])
    if args.resume:
        cmd.extend(["resume", args.resume, "-m", args.model, "--json", "-"])
    else:
        cmd.extend(["-m", args.model, "--json", "-"])
    return cmd


def parse_claude_log(
    log_path: Path,
    *,
    role: str,
    expected_compat_model: Optional[str] = None,
) -> Dict[str, Any]:
    session_id = ""
    init_model = ""
    api_key_source = ""
    response = ""
    is_error = False
    denials: List[Any] = []
    usage_models: List[str] = []
    errors: List[str] = []
    warnings: List[str] = []
    bash_cmds: Dict[str, str] = {}
    command_failures: List[Dict[str, Any]] = []

    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ = obj.get("type")
        if typ in ("assistant", "user"):
            content = (obj.get("message") or {}).get("content")
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_use" and block.get("name") == "Bash":
                        bash_cmds[str(block.get("id"))] = str((block.get("input") or {}).get("command") or "")
                    elif block.get("type") == "tool_result" and block.get("is_error"):
                        tid = str(block.get("tool_use_id"))
                        if tid in bash_cmds:
                            text = block.get("content")
                            if isinstance(text, list):
                                text = " ".join(str(c.get("text", "")) for c in text if isinstance(c, dict))
                            text = str(text or "")
                            # 权限拒绝不算命令失败（已由 permission_denials 处理）
                            low = text.lower()
                            if ("permission" in low and "denied" in low) or "requested permissions" in low or "requires approval" in low:
                                continue
                            m = re.search(r"exit code (-?\d+)", text, re.I)
                            command_failures.append(
                                {"command": bash_cmds[tid], "exit_code": int(m.group(1)) if m else None, "output_tail": text[-300:]}
                            )
        if typ == "system" and obj.get("subtype") == "init":
            session_id = str(obj.get("session_id") or "")
            init_model = str(obj.get("model") or "")
            api_key_source = str(obj.get("apiKeySource") or "")
        elif typ == "result":
            is_error = bool(obj.get("is_error"))
            response = str(obj.get("result") or "")
            denials = list(obj.get("permission_denials") or [])
            usage_models = list((obj.get("modelUsage") or {}).keys())

    if is_error:
        errors.append(f"claude returned is_error=True: {response[:200]}")
    if not response.strip():
        errors.append("empty response")
    if denials:
        if role in ("dev", "tester"):
            errors.append(f"{len(denials)} permission denial(s) blocked {role} action")
        else:
            warnings.append(f"{len(denials)} permission denial(s) recorded (expected for readonly)")

    if expected_compat_model:
        if init_model != expected_compat_model:
            errors.append(
                f"model mismatch: init.model={init_model!r} != {expected_compat_model!r} (possible fallback to Claude)"
            )
        if api_key_source != "none":
            errors.append(f"apiKeySource={api_key_source!r} != 'none'")
        if not usage_models:
            errors.append("modelUsage is empty; cannot verify target compat model was billed")
        else:
            unexpected = [m for m in usage_models if m != expected_compat_model]
            if unexpected:
                errors.append(f"unexpected modelUsage detected: {unexpected} (result invalid)")

    return {
        "session_id": session_id,
        "actual_model": init_model,
        "usage_models": usage_models,
        "response": response,
        "errors": errors,
        "warnings": warnings,
        "command_failures": command_failures,
    }


def parse_agy_log(log_path: Path, err_path: Path, *, readonly: bool) -> Dict[str, Any]:
    conv_id = ""
    actual_model = ""
    status = ""
    response = ""
    denied_actions: Any = None
    readonly_violations: List[str] = []
    blocked_attempts: List[str] = []
    unknown_tools: List[str] = []
    command_failures: List[Dict[str, Any]] = []
    errors: List[str] = []
    warnings: List[str] = []

    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        ev = obj.get("event")
        if ev == "init":
            conv_id = str(obj.get("conversation_id") or "")
            actual_model = str((obj.get("init") or {}).get("model") or "")
        elif ev == "step_update":
            su = obj.get("step_update") or {}
            tn = str(su.get("tool_name") or "").lower()
            state = str(su.get("state") or "")
            tool_info = su.get("tool_info") or {}
            if not tn:
                continue
            failed = state == "ERROR" or bool(tool_info.get("error"))
            if readonly and tn not in AGY_READONLY_TOOLS:
                if AGY_MUTATING_TOOL_RE.search(tn):
                    if state == "DONE" and not failed:
                        readonly_violations.append(tn)
                    elif failed:
                        blocked_attempts.append(tn)
                elif state == "DONE" and tn not in unknown_tools:
                    unknown_tools.append(tn)
            if tn == "run_command" and state in ("DONE", "ERROR"):
                cmdline = str((tool_info.get("parameters") or {}).get("CommandLine") or "")
                err_msg = str((tool_info.get("error") or {}).get("message") or "") if isinstance(tool_info.get("error"), dict) else ""
                if err_msg and "permission" in err_msg.lower():
                    continue  # 被权限规则拦截，不算命令执行失败
                m = AGY_EXIT_CODE_RE.search(str(tool_info.get("output") or ""))
                code = int(m.group(1)) if m else None
                if (code is not None and code != 0) or (code is None and failed):
                    command_failures.append(
                        {"command": cmdline, "exit_code": code, "output_tail": (str(tool_info.get("output") or "") or err_msg)[-300:]}
                    )
        elif ev == "result":
            res = obj.get("result") or {}
            conv_id = str(res.get("conversation_id") or conv_id)
            status = str(res.get("status") or "")
            response = str(res.get("response") or "")
            denied_actions = res.get("denied_actions")
            if res.get("error"):
                errors.append(str(res["error"]))

    stderr_text = err_path.read_text(encoding="utf-8", errors="replace")
    if status != "SUCCESS":
        errors.append(f"agy status={status!r}")
    if denied_actions:
        # 只读角色被拦属预期（见 cli-guides.md）：回复完整则照常采用，仅记警告
        if readonly and response.strip():
            warnings.append(f"denied_actions (expected for readonly): {denied_actions}")
        else:
            errors.append(f"denied_actions non-empty: {denied_actions}")
    if not response.strip():
        errors.append("empty response")
    if readonly and readonly_violations:
        errors.append(f"READONLY VIOLATION: non-readonly tool calls succeeded: {readonly_violations}")
    if readonly and unknown_tools:
        warnings.append(f"unclassified tools used by readonly member (verify they are read-only): {unknown_tools}")
    if readonly and blocked_attempts:
        warnings.append(f"blocked non-readonly attempts (expected under deny): {blocked_attempts}")
    if "authentication required" in stderr_text.lower():
        errors.append("agy authentication required")
    elif "denied" in stderr_text.lower():
        warnings.append(stderr_text.strip()[:200])

    return {
        "session_id": conv_id,
        "actual_model": actual_model,
        "response": response,
        "errors": errors,
        "warnings": warnings,
        "command_failures": command_failures,
    }


def parse_codex_log(log_path: Path) -> Dict[str, Any]:
    thread_id = ""
    messages: List[str] = []
    errors: List[str] = []
    warnings: List[str] = []
    command_failures: List[Dict[str, Any]] = []
    turn_completed = False

    for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ = obj.get("type")
        if typ == "thread.started":
            thread_id = str(obj.get("thread_id") or "")
        elif typ == "turn.completed":
            turn_completed = True
        elif typ == "turn.failed":
            errors.append(f"turn.failed: {obj}")
        elif typ == "error":
            msg = str(obj.get("message") or obj)
            if msg.startswith("Reconnecting..."):
                warnings.append(msg)
            else:
                errors.append(f"codex error: {msg}")
        elif typ == "item.completed":
            item = obj.get("item") or {}
            itype = item.get("type")
            if itype == "command_execution":
                code = item.get("exit_code")
                if (isinstance(code, int) and code != 0) or item.get("status") == "failed":
                    command_failures.append(
                        {
                            "command": str(item.get("command") or ""),
                            "exit_code": code if isinstance(code, int) else None,
                            "output_tail": str(item.get("aggregated_output") or "")[-300:],
                        }
                    )
            elif itype == "agent_message":
                txt = str(item.get("text") or "").strip()
                if txt:
                    messages.append(txt)
            elif itype == "error":
                msg = str(item.get("message") or "")
                if "ignoring" in msg.lower() and "unrecognized configuration" in msg.lower():
                    warnings.append(msg.splitlines()[0])
                else:
                    errors.append(msg)

    response = messages[-1] if messages else ""
    if not turn_completed:
        errors.append("codex turn did not reach turn.completed")
    if not response.strip():
        errors.append("empty response")

    return {
        "session_id": thread_id,
        "actual_model": "",
        "response": response,
        "errors": errors,
        "warnings": warnings,
        "command_failures": command_failures,
    }


def _terminate_pg(pgid: int, proc: subprocess.Popen[str]) -> None:
    """优雅终止整个进程组，并在宽限期后无条件补发 SIGKILL 以防孤儿孙进程存活。"""
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:  # 进程组已空：Linux 报 ESRCH，macOS 可能报 EPERM
        return
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    # 无条件再向整个进程组补发 SIGKILL（即使主进程已退出，忽略 SIGTERM 的孙进程也会被清理）
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:  # 进程组已空：Linux 报 ESRCH，macOS 可能报 EPERM
        pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


def _run_process_group(
    cmd: List[str],
    *,
    cwd: str,
    stdin_data: Optional[str],
    log_path: Path,
    err_path: Path,
    timeout: int,
    env: Optional[Dict[str, str]],
) -> int:
    cancelled = {"sig": 0}
    holder: Dict[str, Any] = {"proc": None}

    def _handle_signal(signum: int, _frame: Any) -> None:
        # 先于 Popen 注册：启动窗口内收到信号也会被记录，并在进程创建后立即清理
        cancelled["sig"] = signum
        if holder["proc"] is not None:
            _terminate_pg(holder["proc"].pid, holder["proc"])

    prev_handlers = {}
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        prev_handlers[sig] = signal.getsignal(sig)
        signal.signal(sig, _handle_signal)
    try:
        return _run_with_handlers(cmd, cwd, stdin_data, log_path, err_path, timeout, env, cancelled, holder)
    finally:
        for sig, handler in prev_handlers.items():
            signal.signal(sig, handler)


def _run_with_handlers(
    cmd: List[str],
    cwd: str,
    stdin_data: Optional[str],
    log_path: Path,
    err_path: Path,
    timeout: int,
    env: Optional[Dict[str, str]],
    cancelled: Dict[str, int],
    holder: Dict[str, Any],
) -> int:
    with log_path.open("w", encoding="utf-8") as fout, err_path.open("w", encoding="utf-8") as ferr:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            stdin=subprocess.PIPE if stdin_data is not None else subprocess.DEVNULL,
            stdout=fout,
            stderr=ferr,
            text=True,
            env=env,
            start_new_session=True,
        )
        holder["proc"] = proc
        pgid = proc.pid
        if cancelled["sig"]:
            _terminate_pg(pgid, proc)
            return 128 + cancelled["sig"]

        print(
            f"[run_member] started pid={proc.pid} log={log_path} err={err_path}",
            file=sys.stderr,
            flush=True,
        )
        try:
            proc.communicate(input=stdin_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            _terminate_pg(pgid, proc)
            return 124
        # 主进程正常退出后，清理其遗留在同一进程组的后台孙进程
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:  # 进程组已空：Linux 报 ESRCH，macOS 可能报 EPERM
            pass
        if cancelled["sig"]:
            return 128 + cancelled["sig"]
        return proc.returncode


def _atomic_write_text(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".out.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(str(tmp_path), str(dest))
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="统一执行多模型非交互成员并自动核对日志")
    parser.add_argument("--provider", required=True, choices=("claude", "agy", "codex", "deepseek", "compat"))
    parser.add_argument("--role", required=True, choices=("readonly", "dev", "tester"))
    parser.add_argument(
        "--model",
        required=True,
        help="显式指定模型名；codex 可传 auto，按 --difficulty 自动选型（普通 sol / 困难 astra / 简单 terra 等低档）",
    )
    parser.add_argument(
        "--difficulty",
        default="",
        choices=("",) + CODEX_DIFFICULTIES,
        help="仅搭配 --provider codex --model auto：easy / normal / hard（默认 normal）",
    )
    parser.add_argument("--cwd", required=True, help="成员工作目录（小组 worktree 或仓库根目录）")
    parser.add_argument("--prompt-file", required=True, help="启动/返工提示词文件路径")
    parser.add_argument("--log-dir", required=True, help="日志保存目录（建议放在仓库外避免污染 git status）")
    parser.add_argument("--name", default="member", help="成员标识，用于日志命名")
    parser.add_argument("--resume", default="", help="恢复已有会话的 session_id / conversation_id / thread_id")
    parser.add_argument(
        "--timeout",
        type=int,
        default=0,
        help="超时秒数（0 表示按角色自动取默认值：readonly=300, tester=600, dev=1800；外层进程组等待额外加 20s 宽限）",
    )
    parser.add_argument(
        "--git-mode",
        default="worktree",
        choices=("worktree", "shared"),
        help="git 权限模式：worktree 放行 dev 本地 add/commit；shared 禁改 git 状态（默认 worktree）",
    )
    parser.add_argument("--agent", default="", help="仅 agy 支持：内置 agent 名")
    parser.add_argument(
        "--allow-cmd",
        action="append",
        default=[],
        help="向 dev/tester 默认命令列表追加放行前缀（readonly 与 codex 不允许传入）",
    )
    parser.add_argument(
        "--add-dir",
        action="append",
        default=[],
        help="仅 codex / agy 支持：额外可访问目录（如放大 diff 文件的仓库外目录，供只读审查员读取）",
    )
    parser.add_argument("--base-url", default="", help="仅 compat 支持：https 开头的 ANTHROPIC_BASE_URL")
    parser.add_argument("--api-key-env", default="", help="仅 compat 支持：密钥环境变量名（^[A-Z_][A-Z0-9_]*$）")
    parser.add_argument("--out-file", default="", help="仅在成功时将纯文本回复原子写入此文件（不可与 --prompt-file 重合）")
    args = parser.parse_args(argv)

    arg_errors: List[str] = []
    if args.timeout < 0:
        arg_errors.append("--timeout must be >= 0 (0 means role default)")
    elif args.timeout == 0:
        args.timeout = DEFAULT_TIMEOUTS[args.role]

    auto_model = args.model == "auto"
    if auto_model and args.provider != "codex":
        arg_errors.append("--model auto is only supported with --provider codex")
    if args.difficulty and not auto_model:
        arg_errors.append("--difficulty is only valid with --model auto")
    if auto_model and args.resume:
        arg_errors.append("--model auto cannot be used with --resume; pass the model reported by the first run")
    if args.agent and args.provider != "agy":
        arg_errors.append("--agent is only supported with --provider agy")
    if args.add_dir and args.provider not in ("codex", "agy"):
        arg_errors.append("--add-dir is only supported with --provider codex or agy")
    if args.allow_cmd and args.provider == "codex":
        arg_errors.append("--allow-cmd is not supported with --provider codex (controlled by --sandbox)")
    if args.allow_cmd and args.role == "readonly":
        arg_errors.append("--allow-cmd is forbidden for --role readonly (readonly runs without shell tools)")
    if args.provider == "codex" and args.role == "tester":
        arg_errors.append(
            "codex cannot restrict tester commands or file writes (workspace-write); "
            "run tests with run_tests.py, or use --provider claude/agy for an LLM tester"
        )
    if args.provider == "codex" and args.role == "dev" and args.git_mode == "shared":
        arg_errors.append(
            "codex cannot enforce --git-mode shared inside workspace-write sandbox; use worktree mode or claude/agy"
        )
    if (args.base_url or args.api_key_env) and args.provider != "compat":
        arg_errors.append("--base-url and --api-key-env are only supported with --provider compat")
    if not Path(args.cwd).is_dir():
        arg_errors.append(f"--cwd does not exist or is not a directory: {args.cwd}")
    if not Path(args.prompt_file).is_file():
        arg_errors.append(f"--prompt-file does not exist: {args.prompt_file}")
    if args.out_file and Path(args.prompt_file).is_file():
        if os.path.realpath(args.out_file) == os.path.realpath(args.prompt_file):
            arg_errors.append("--out-file must not point to --prompt-file")
    if arg_errors:
        return fail_json(args.provider, args.role, args.model, arg_errors)

    model_candidates: List[str] = []
    if auto_model:
        args.difficulty = args.difficulty or "normal"
        _, configured_model, cached_models = read_codex_config_and_models()
        model_candidates = codex_tier_candidates([configured_model] + cached_models, args.difficulty)
        if not model_candidates:
            return fail_json(
                args.provider, args.role, args.model, ["--model auto: no codex models found in ~/.codex/models_cache.json"]
            )
        args.model = model_candidates[0]

    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    log_dir = Path(args.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", args.name) or "member"
    log_path = log_dir / f"{safe_name}_{args.provider}_{ts}_{os.getpid()}.log"
    err_path = log_dir / f"{safe_name}_{args.provider}_{ts}_{os.getpid()}.err"
    out_file_path: Optional[Path] = Path(args.out_file) if args.out_file else None

    env: Optional[Dict[str, str]] = None
    stdin_data: Optional[str] = None
    compat_model: Optional[str] = None

    if args.provider in ("claude", "deepseek", "compat"):
        binary = find_claude_bin()
        if not binary:
            return fail_json(args.provider, args.role, args.model, ["claude binary not found"])
        cmd = build_claude_cmd(binary, args)
        stdin_data = prompt  # 通过 stdin 传入，防大 diff 触发 ARG_MAX
        if args.provider in ("deepseek", "compat"):
            base_url = "https://api.deepseek.com/anthropic" if args.provider == "deepseek" else args.base_url
            key_var = "DEEPSEEK_API_KEY" if args.provider == "deepseek" else args.api_key_env
            if not base_url or not key_var:
                return fail_json(args.provider, args.role, args.model, ["compat requires --base-url and --api-key-env"])
            if not base_url.startswith("https://"):
                return fail_json(args.provider, args.role, args.model, ["--base-url must start with https://"])
            try:
                api_key = load_secret_from_shell(key_var)
            except (ValueError, RuntimeError) as exc:
                return fail_json(args.provider, args.role, args.model, [str(exc)])
            if not api_key:
                return fail_json(args.provider, args.role, args.model, [f"{key_var} is unset in shell"])
            compat_model = args.model
            env = {
                "HOME": os.environ.get("HOME", ""),
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "TERM": os.environ.get("TERM", "xterm-256color"),
                "LANG": "en_US.UTF-8",
                # 保留用户的网络代理设置（env -i 隔离只为防串模型，不应切断代理）
                **{k: v for k, v in os.environ.items() if k in PROXY_ENV_VARS},
                "ANTHROPIC_BASE_URL": base_url,
                "ANTHROPIC_AUTH_TOKEN": api_key,
                "ANTHROPIC_MODEL": args.model,
                "ANTHROPIC_DEFAULT_OPUS_MODEL": args.model,
                "ANTHROPIC_DEFAULT_SONNET_MODEL": args.model,
                "ANTHROPIC_DEFAULT_HAIKU_MODEL": args.model,
                "CLAUDE_CODE_SUBAGENT_MODEL": args.model,
            }
    elif args.provider == "agy":
        binary = find_agy_bin()
        if not binary:
            return fail_json(args.provider, args.role, args.model, ["agy binary not found"])
        prompt_bytes = len(prompt.encode("utf-8"))
        if prompt_bytes > AGY_MAX_PROMPT_BYTES:
            return fail_json(
                args.provider,
                args.role,
                args.model,
                [
                    f"prompt is {prompt_bytes} bytes > {AGY_MAX_PROMPT_BYTES}; agy silently truncates long messages. "
                    "Write the diff to a file outside the repo, pass its directory via --add-dir, "
                    "and reference the file path in a short prompt"
                ],
            )
        cmd = build_agy_cmd(binary, args)
        stdin_data = build_agy_stdin(prompt)
    else:  # codex
        binary = find_codex_bin()
        if not binary:
            return fail_json(args.provider, args.role, args.model, ["codex binary not found"])
        cmd = build_codex_cmd(binary, args)
        stdin_data = prompt

    try:
        rc = _run_process_group(
            cmd,
            cwd=args.cwd,
            stdin_data=stdin_data,
            log_path=log_path,
            err_path=err_path,
            timeout=args.timeout + OUTER_GRACE_SECONDS,
            env=env,
        )
    except OSError as exc:
        return fail_json(
            args.provider,
            args.role,
            args.model,
            [f"failed to launch {args.provider} process (prompt may exceed OS ARG_MAX): {exc}"],
            exit_code=126,
        )

    if args.provider in ("claude", "deepseek", "compat"):
        parsed = parse_claude_log(log_path, role=args.role, expected_compat_model=compat_model)
    elif args.provider == "agy":
        parsed = parse_agy_log(log_path, err_path, readonly=(args.role == "readonly"))
    else:
        parsed = parse_codex_log(log_path)

    if rc != 0:
        parsed["errors"].insert(0, f"process exited with code {rc}")
    failures = parsed.get("command_failures", [])
    if failures:
        msg = f"{len(failures)} shell command(s) exited non-zero (see command_failures)"
        if args.role == "tester":
            # 测试员的命令失败即测试未通过，绝不让 ok=true 被误读为测试通过
            parsed["errors"].append(msg)
        else:
            parsed["warnings"].append(msg)

    ok = (rc == 0) and (len(parsed["errors"]) == 0)
    if out_file_path and ok and parsed.get("response"):
        _atomic_write_text(out_file_path, parsed["response"])

    summary = {
        "ok": ok,
        "provider": args.provider,
        "role": args.role,
        "model": parsed.get("actual_model") or args.model,
        "model_verified": bool(parsed.get("actual_model")),
        "difficulty": args.difficulty or None,
        "fallback_models": model_candidates[1:4],
        "session_id": parsed.get("session_id", ""),
        "exit_code": rc,
        "log_path": str(log_path),
        "err_path": str(err_path),
        "errors": parsed.get("errors", []),
        "warnings": parsed.get("warnings", []),
        "command_failures": failures,
        "response": parsed.get("response", ""),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
