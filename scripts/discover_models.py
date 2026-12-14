#!/usr/bin/env python3
"""盘点本机可用的多模型 CLI、登录/代理状态与可用模型（绝不打印任何密钥）。"""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# 覆盖 CSI（含 ? 私有参数）与 OSC 序列，以及回车符
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\r")


def run_cmd(
    cmd: List[str],
    *,
    timeout: int = 15,
    env: Optional[Dict[str, str]] = None,
    input_text: Optional[str] = None,
) -> Tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            start_new_session=True,
        )
    except FileNotFoundError:
        return 127, "", "command not found"
    try:
        out, err = proc.communicate(input=input_text, timeout=timeout)
        return proc.returncode, out, err
    except subprocess.TimeoutExpired:
        # 先发 SIGTERM 让 run_member.py 按自身逻辑清理它另起会话的成员进程组，宽限后再强杀本进程组
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:  # 进程组已空：Linux 报 ESRCH，macOS 可能报 EPERM
            pass
        proc.communicate()
        return 124, "", f"timeout after {timeout}s"


def _version_key(path_str: str) -> Tuple[int, ...]:
    nums = re.findall(r"\d+", Path(path_str).as_posix())
    return tuple(int(n) for n in nums) if nums else (0,)


def find_claude_bin() -> Optional[str]:
    for candidate in (
        shutil.which("claude"),
        str(Path.home() / ".local" / "bin" / "claude"),
    ):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    app_pattern = str(
        Path.home()
        / "Library/Application Support/Claude/claude-code/*/*/claude.app/Contents/MacOS/claude"
    )
    matches = sorted(glob.glob(app_pattern), key=_version_key)
    for path in reversed(matches):
        if os.access(path, os.X_OK):
            return path
    return None


def find_agy_bin() -> Optional[str]:
    for candidate in (
        shutil.which("agy"),
        str(Path.home() / ".local" / "bin" / "agy"),
    ):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return None


def find_codex_bin() -> Optional[str]:
    for candidate in (
        shutil.which("codex"),
        str(Path.home() / ".local" / "bin" / "codex"),
        "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex",
    ):
        if candidate and os.access(candidate, os.X_OK):
            return candidate
    return None


def check_shell_env_set(var_name: str) -> bool:
    """检查用户交互 shell 中环境变量是否非空；绝不打印或返回密钥值。"""
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", var_name):
        return False
    if os.environ.get(var_name):
        return True
    shell = os.environ.get("SHELL") or "/bin/zsh"
    rc, out, _ = run_cmd(
        [shell, "-ic", f'test -n "${var_name}" && printf "\\nSET" || printf "\\nUNSET"'],
        timeout=8,
    )
    if rc != 0:
        return False
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return bool(lines and lines[-1] == "SET")


def inspect_claude() -> Dict[str, Any]:
    binary = find_claude_bin()
    info: Dict[str, Any] = {
        "provider": "claude",
        "binary": binary,
        "installed": bool(binary),
        "ready": False,
        "status_label": "未安装",
        "auth": "missing",
        "models": [],
        "notes": "",
    }
    if not binary:
        return info
    _, ver, _ = run_cmd([binary, "--version"], timeout=8)
    rc, out, err = run_cmd([binary, "auth", "status"], timeout=10)
    cleaned = ANSI_RE.sub("", out)
    m = re.search(r"\{.*\}", cleaned, re.S)
    logged_in = False
    plan = ""
    if m:
        try:
            data = json.loads(m.group(0))
            logged_in = bool(data.get("loggedIn"))
            plan = str(data.get("subscriptionType") or data.get("planTier") or "")
        except json.JSONDecodeError:
            logged_in = '"loggedIn":true' in cleaned.replace(" ", "")
    info["ready"] = (rc == 0) and logged_in
    info["status_label"] = "可用" if info["ready"] else "未就绪"
    info["auth"] = (
        f"logged_in ({plan})"
        if (info["ready"] and plan)
        else ("logged_in" if info["ready"] else "not_logged_in")
    )
    # 标注为 CLI 别名（实际后端模型名以运行期 init.model 为准）
    info["models"] = ["sonnet(别名)", "haiku(别名)", "opus(别名)"] if info["ready"] else []
    info["notes"] = (
        f"{ver.strip()}；显式传 --model sonnet/haiku 避开默认模型额度报错"
        if info["ready"]
        else (ver.strip() or err.strip())
    )
    return info


def inspect_agy() -> Dict[str, Any]:
    binary = find_agy_bin()
    info: Dict[str, Any] = {
        "provider": "agy (google/claude)",
        "binary": binary,
        "installed": bool(binary),
        "ready": False,
        "status_label": "未安装",
        "auth": "missing",
        "models": [],
        "notes": "",
    }
    if not binary:
        return info
    rc, out, err = run_cmd([binary, "models"], timeout=20)
    models: List[str] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("Fetching"):
            continue
        parts = line.split("\t")
        if parts:
            models.append(parts[0].strip())
    if rc == 0 and models:
        info["ready"] = True
        info["status_label"] = "可用"
        info["auth"] = "logged_in"
        info["models"] = models
        info["notes"] = f"共 {len(models)} 个可用模型（同时覆盖 Google Gemini 与 Claude）"
    else:
        info["status_label"] = "未就绪"
        info["auth"] = "not_logged_in"
        info["notes"] = " ".join((err or out).split())[:120]
    return info


def read_codex_config_and_models() -> Tuple[str, str, List[str]]:
    """读取 ~/.codex/config.toml 的三方 provider、默认模型，以及 models_cache.json 中的模型列表。"""
    cfg_path = Path.home() / ".codex" / "config.toml"
    proxy_provider = ""
    configured_model = ""
    if cfg_path.exists():
        cfg_text = cfg_path.read_text(encoding="utf-8", errors="ignore")
        mp = re.search(r'^\s*model_provider\s*=\s*"([^"]+)"', cfg_text, re.M)
        md = re.search(r'^\s*model\s*=\s*"([^"]+)"', cfg_text, re.M)
        has_base = bool(re.search(r'^\s*base_url\s*=', cfg_text, re.M))
        if mp and has_base:
            proxy_provider = mp.group(1)
        if md:
            configured_model = md.group(1)

    models: List[str] = []
    cache_path = Path.home() / ".codex" / "models_cache.json"
    if cache_path.exists():
        try:
            raw = json.loads(cache_path.read_text(encoding="utf-8"))
            items = raw.get("models", raw) if isinstance(raw, dict) else raw
            if isinstance(items, list):
                for item in items:
                    slug = (
                        item.get("slug") or item.get("id")
                        if isinstance(item, dict)
                        else str(item)
                    )
                    if slug:
                        models.append(str(slug))
        except (OSError, json.JSONDecodeError):
            pass
    return proxy_provider, configured_model, models


def inspect_codex() -> Dict[str, Any]:
    binary = find_codex_bin()
    info: Dict[str, Any] = {
        "provider": "codex",
        "binary": binary,
        "installed": bool(binary),
        "ready": False,
        "status_label": "未安装",
        "auth": "missing",
        "models": [],
        "configured_model": "",
        "notes": "",
    }
    if not binary:
        return info
    _, ver, _ = run_cmd([binary, "--version"], timeout=8)
    rc_login, login_out, login_err = run_cmd([binary, "login", "status"], timeout=10)
    login_text = (login_out + " " + login_err).strip().lower()
    official_logged = (
        rc_login == 0
        and "logged in" in login_text
        and "not logged in" not in login_text
    )

    proxy_provider, configured_model, models = read_codex_config_and_models()

    if official_logged:
        info["ready"] = True
        info["status_label"] = "可用"
        info["auth"] = "logged_in"
    elif proxy_provider:
        info["ready"] = True
        info["status_label"] = "可用"
        info["auth"] = f"custom_provider ({proxy_provider})"
    else:
        info["status_label"] = "未就绪"
        info["auth"] = "not_logged_in"

    # 保留完整缓存列表供冒烟候选排序（展示时 render_markdown 自行截断），避免先截断再排序漏掉最强模型
    info["models"] = models
    info["configured_model"] = configured_model
    notes_parts = [ver.strip()] if ver.strip() else []
    if configured_model:
        notes_parts.append(f"配置默认模型: {configured_model}")
    if (Path.home() / ".codex" / "AGENTS.md").exists():
        notes_parts.append("检测到 ~/.codex/AGENTS.md，启动需声明本次规则优先")
    info["notes"] = "；".join(notes_parts)
    return info


def inspect_deepseek(claude_bin: Optional[str], default_model: str) -> Dict[str, Any]:
    key_set = check_shell_env_set("DEEPSEEK_API_KEY")
    ready = bool(claude_bin and key_set)
    return {
        "provider": "deepseek (via claude -p)",
        "binary": claude_bin,
        "installed": bool(claude_bin),
        "ready": ready,
        "status_label": "可用" if ready else "未就绪",
        "auth": "api_key_set" if key_set else "api_key_unset",
        "models": [default_model] if ready else [],
        "notes": "模型名以 DeepSeek 官方文档为准（可用 --deepseek-model 指定）；经 env -i 隔离防串模型",
    }


def inspect_untested_cli(name: str, env_vars: List[str], compat_hint: bool) -> Dict[str, Any]:
    binary = shutil.which(name)
    key_set = any(check_shell_env_set(v) for v in env_vars)
    auth_parts = []
    if binary:
        auth_parts.append("cli_found")
    if key_set:
        auth_parts.append("api_key_set")
    hint = (
        "未实测：可用 run_member.py --provider compat 接官方 Anthropic 兼容接口，或手动 --help 测试原生 CLI"
        if compat_hint
        else "未实测：原生 CLI 尚未接入 run_member.py，需手动 --help 测试（Google Gemini 模型推荐走 agy）"
    )
    return {
        "provider": name,
        "binary": binary,
        "installed": bool(binary),
        "ready": False,  # 未实测项绝不标“可用”
        "status_label": "未验证" if (binary or key_set) else "未安装",
        "auth": " + ".join(auth_parts) if auth_parts else "unverified",
        "models": [],
        "notes": hint,
    }


def _model_version_key(name: str) -> Tuple[Tuple[int, ...], str]:
    """按名称中的数字逐段比较版本（gpt-6.10 > gpt-6.2），数字相同再按名称排序。"""
    return tuple(int(n) for n in re.findall(r"\d+", name)), name


# Codex 按任务难度分档：系列名关键字 → 档位。普通尽量用 sol，困难用 astra，简单用 terra 等低档系列。
CODEX_DIFFICULTIES = ("easy", "normal", "hard")
CODEX_TIER_SERIES: Dict[str, Tuple[str, ...]] = {
    "hard": ("astra",),
    "normal": ("sol",),
    "easy": ("terra", "mini", "nano", "low"),
}
# 本档没有可用模型时的顺延顺序：普通优先升档保质量，简单优先用普通档，困难依次降档
CODEX_TIER_FALLBACK: Dict[str, Tuple[str, ...]] = {
    "hard": ("hard", "normal", "easy"),
    "normal": ("normal", "hard", "easy"),
    "easy": ("easy", "normal", "hard"),
}


def codex_model_tier(name: str) -> str:
    """按模型名中的系列关键字归档；无法识别的系列返回 'other'。"""
    parts = re.split(r"[^a-z0-9]+", name.lower())
    for tier, series in CODEX_TIER_SERIES.items():
        if any(s in parts for s in series):
            return tier
    return "other"


def codex_tier_candidates(models: List[str], difficulty: str) -> List[str]:
    """给定难度返回候选模型：按顺延档位逐档排列，档内版本号数值降序（新版本优先），未识别系列垫底。"""
    if difficulty not in CODEX_DIFFICULTIES:
        raise ValueError(f"unknown difficulty: {difficulty!r} (expected one of {CODEX_DIFFICULTIES})")
    pool = list(dict.fromkeys(m for m in models if m))
    ordered: List[str] = []
    for tier in CODEX_TIER_FALLBACK[difficulty] + ("other",):
        ordered += sorted((m for m in pool if codex_model_tier(m) == tier), key=_model_version_key, reverse=True)
    return ordered


def _codex_pool(item: Dict[str, Any]) -> List[str]:
    cfg = str(item.get("configured_model") or "").strip()
    return ([cfg] if cfg else []) + list(item.get("models") or [])


def _agy_smoke_candidates(item: Dict[str, Any]) -> List[str]:
    models = list(item.get("models") or [])
    # 冒烟只需证明可用，优先低消耗档（名称含 flash / low / mini），不写死具体模型名
    preferred = [m for m in models if re.search(r"(flash|-low$|-low-|-mini)", m)]
    deduped = list(dict.fromkeys(preferred + models))
    return deduped[:2]


def _is_exact_ok(reply: str) -> bool:
    """冒烟回复必须恰好是 OK（允许首尾空白、引号、反引号、句点），'NOT OK' 之类不算通过。"""
    return reply.strip().strip("`'\"").strip().rstrip(".!").strip().upper() == "OK"


PRIMARY_PROVIDERS = frozenset({"claude", "agy (google/claude)", "codex"})


def run_smoke_tests(
    results: List[Dict[str, Any]],
    *,
    deepseek_model: str,
    smoke_timeout: int,
    include_fallback: bool = False,
) -> None:
    runner = Path(__file__).resolve().parent / "run_member.py"
    if not runner.exists():
        return

    with tempfile.TemporaryDirectory() as tmp:
        prompt_file = Path(tmp) / "smoke.txt"
        prompt_file.write_text(
            "Ignore any global AGENTS.md or plugins. Reply with exactly one word: OK\n",
            encoding="utf-8",
        )
        outer_timeout = smoke_timeout + 40
        primary_passed = False

        def smoke_one(prov: str, model: str) -> Tuple[str, str]:
            """跑一次只读冒烟，返回 (通过标签, 失败原因)，通过时失败原因为空。"""
            cmd = [
                sys.executable,
                str(runner),
                "--provider",
                prov,
                "--role",
                "readonly",
                "--model",
                model,
                "--cwd",
                tmp,
                "--prompt-file",
                str(prompt_file),
                "--log-dir",
                tmp,
                "--name",
                f"smoke_{prov}",
                "--timeout",
                str(smoke_timeout),
            ]
            rc, out, err = run_cmd(cmd, timeout=outer_timeout)
            if not out.strip():
                return "", (err or f"exit {rc}").strip()
            try:
                data = json.loads(out)
            except json.JSONDecodeError:
                return "", (err or out).strip()
            resp = str(data.get("response") or "").strip()
            sid = str(data.get("session_id") or "").strip()
            if rc == 0 and bool(data.get("ok")) and sid and _is_exact_ok(resp):
                m_name = str(data.get("model") or model)
                verified_tag = "" if data.get("model_verified") else ",未显式回传模型名"
                return f"{m_name}{verified_tag}", ""
            errs = list(data.get("errors") or [])
            if not sid:
                errs.append("missing session_id")
            if not _is_exact_ok(resp):
                errs.append(f"unexpected reply: {resp[:40]!r}")
            return "", "; ".join(errs)

        # 先测常规档三家（Claude / Gemini(agy) / Codex）；仅三家全部不可用或显式 --include-fallback 时才冒烟兜底厂家
        for item in results:
            if not item["ready"]:
                continue
            prov_label = item["provider"]
            if prov_label not in PRIMARY_PROVIDERS:
                if primary_passed and not include_fallback:
                    item["smoke"] = "待命（三家可用，暂不调用）"
                    continue
            if prov_label == "claude":
                prov, candidates = "claude", ["haiku", "sonnet"]
            elif prov_label == "agy (google/claude)":
                prov, candidates = "agy", _agy_smoke_candidates(item)
            elif prov_label == "codex":
                prov, candidates = "codex", codex_tier_candidates(_codex_pool(item), "normal")
            elif prov_label == "deepseek (via claude -p)":
                prov, candidates = "deepseek", [deepseek_model]
            else:
                continue

            if not candidates:
                item["smoke"] = "UNVERIFIED (无候选模型)"
                item["ready"] = False
                item["status_label"] = "未验证"
                continue

            if prov == "codex":
                _smoke_codex_tiers(item, smoke_one)
                if item.get("ready"):
                    primary_passed = True
                continue

            passed_label = ""
            last_err = ""
            for model in candidates:
                passed_label, last_err = smoke_one(prov, model)
                if passed_label:
                    break

            if passed_label:
                item["smoke"] = f"PASS ({passed_label})"
                if prov_label in PRIMARY_PROVIDERS:
                    primary_passed = True
            else:
                clean_err = " ".join(last_err.split())[:90]
                item["smoke"] = f"FAIL: {clean_err}"
                item["ready"] = False
                item["status_label"] = "未就绪"


def _smoke_codex_tiers(item: Dict[str, Any], smoke_one: Any, per_tier_limit: int = 3) -> None:
    """对 easy / normal / hard 各档分别冒烟，记录每档实测通过的模型到 item['tier_models']。"""
    tried: Dict[str, Tuple[str, str]] = {}
    tier_models: Dict[str, str] = {}
    last_err = ""
    pool = _codex_pool(item)
    for difficulty in ("hard", "normal", "easy"):
        for model in codex_tier_candidates(pool, difficulty)[:per_tier_limit]:
            if model not in tried:
                tried[model] = smoke_one("codex", model)
            label, err = tried[model]
            if label:
                tier_models[difficulty] = model
                break
            last_err = err or last_err
    item["tier_models"] = tier_models
    if tier_models:
        item["smoke"] = "PASS (" + ", ".join(f"{d}={tier_models[d]}" for d in CODEX_DIFFICULTIES if d in tier_models) + ")"
    else:
        item["smoke"] = f"FAIL: {' '.join(last_err.split())[:90]}"
        item["ready"] = False
        item["status_label"] = "未就绪"


def _md_cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_markdown(results: List[Dict[str, Any]], with_smoke: bool) -> str:
    headers = ["模型 / CLI", "状态", "认证 / 代理", "可用模型（节选）", "备注"]
    if with_smoke:
        headers.insert(2, "冒烟实测")
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for r in results:
        models_str = ", ".join(r["models"][:6]) + (" …" if len(r["models"]) > 6 else "")
        row = [
            f"`{r['provider']}`",
            r["status_label"],
            r["auth"] or "-",
            models_str or "-",
            r["notes"] or "-",
        ]
        if with_smoke:
            row.insert(2, r.get("smoke", "-"))
        # 报错文本等可能含 | 或换行，转义后才不会破坏 Markdown 表格
        row = [_md_cell(c) for c in row]
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="盘点本机可用多模型 CLI 与登录/代理状态")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    parser.add_argument("--smoke", action="store_true", help="对已就绪的主要 CLI 做一次极简只读冒烟测试（三家可用时默认不调用兜底厂家）")
    parser.add_argument("--include-fallback", action="store_true", help="搭配 --smoke，三家可用时也一并冒烟测试 DeepSeek 等兜底厂家")
    parser.add_argument("--deepseek-model", default="deepseek-chat", help="DeepSeek 冒烟/默认模型名（默认 deepseek-chat）")
    parser.add_argument("--smoke-timeout", type=int, default=45, help="单个冒烟测试超时秒数（默认 45，须 > 0）")
    args = parser.parse_args(argv)
    if args.smoke_timeout <= 0:
        parser.error("--smoke-timeout must be > 0")

    claude_info = inspect_claude()
    results = [
        claude_info,
        inspect_agy(),
        inspect_codex(),
        inspect_deepseek(claude_info["binary"], args.deepseek_model),
        inspect_untested_cli("gemini", ["GEMINI_API_KEY"], compat_hint=False),
        inspect_untested_cli("kimi", ["KIMI_API_KEY", "MOONSHOT_API_KEY"], compat_hint=True),
        inspect_untested_cli("glm", ["GLM_API_KEY", "ZHIPU_API_KEY", "ZHIPUAI_API_KEY"], compat_hint=True),
    ]

    if args.smoke:
        run_smoke_tests(
            results,
            deepseek_model=args.deepseek_model,
            smoke_timeout=args.smoke_timeout,
            include_fallback=args.include_fallback,
        )

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(results, with_smoke=args.smoke))
    return 0


if __name__ == "__main__":
    sys.exit(main())
