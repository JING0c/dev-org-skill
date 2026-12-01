# `dev-org` 自包含 Skill 包

将长期项目治理、架构设计、代码审查、疑难排查、治理巡检、开源调研、多模型四层组织架构与自动化脚本整合为**唯一一个可整包迁移的 Skill**。拷贝这个目录或一键安装到任意项目即可使用，不依赖任何外部文件。

```text
dev-org-skill/                    # 源目录名任意；安装后统一为 dev-org/
├── README.md                     # 本说明（给人看）
├── SKILL.md                      # Skill 总入口（name: dev-org）：四层组织架构 + 四阶段流程 + 规则与自检
├── scripts/
│   ├── discover_models.py        # 盘点本机模型（三家可用时不调用兜底厂家）
│   ├── run_member.py             # 统一多模型非交互调度与只读/防串模型审计
│   ├── run_tests.py              # 不经 LLM 直接执行测试并记录真实退出码
│   ├── worktree.sh               # 小组级 git worktree 生命周期管理
│   └── install.sh                # 一键安装到目标项目（claude / agy / codex / all）
├── references/
│   ├── governance.md             # 内置长期项目治理规则
│   ├── roles.md                  # 内置四层职责 + 4 位只读专家（审查/架构/排查/巡检）
│   ├── cli-guides.md             # 各厂家实测参数、避坑与未实测模型接入参考
│   └── templates.md              # 需求表、调研表、功能表、启动提示词与交付报告模板
└── tests/
    └── test_dev_org.py           # 离线回归测试（仅开发用，不会被 install.sh 安装）
```

修改脚本后在本包根目录运行离线回归测试（不调用任何真实模型，约 10 秒）：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

## 直接转移 / 安装

### 方式一：一键脚本安装（推荐）

在本包根目录（即本 README 所在目录）下执行，将 `<项目路径>` 换成目标项目（安装后目标目录名为 `dev-org`，与 `SKILL.md` 中的 `name: dev-org` 一致）：

```bash
# 安装到 Claude Code（.claude/skills/dev-org/）
./scripts/install.sh <项目路径> --target claude

# 安装到 Antigravity / Codex（.agents/skills/dev-org/）
./scripts/install.sh <项目路径> --target agy

# 同时安装到 Claude Code 与 Antigravity（不想提交进 git 时加 --exclude-local）
./scripts/install.sh <项目路径> --target all --exclude-local
```

已有旧版时默认跳过，覆盖升级加 `--force`。装好后重开会话即可加载。

### 方式二：直接整包复制

将本包按发布清单（`SKILL.md`、`README.md`、`references/*.md`、`scripts/*.py`、`scripts/*.sh`）复制到下列目录并命名为 `dev-org`（推荐直接用方式一，它只复制清单内文件，不会带入 `.git`、日志或测试）：
- **项目级**：`<项目>/.claude/skills/dev-org/`（Claude Code）或 `<项目>/.agents/skills/dev-org/`（Antigravity / Codex）
- **全局级（所有项目共用）**：`~/.claude/skills/dev-org/` 或 `~/.agents/skills/dev-org/`

复制后确保脚本有执行权限：`chmod +x <目标>/scripts/*.py <目标>/scripts/*.sh`。

## 怎么用

新开会话后，输入 `/dev-org` 或直接说“组个团队做这个功能”“按组织架构开发”。

- **流程规模**：单组、不超过 3 个小功能、无新依赖/架构变化时走**轻量模式**（跳过双模型需求分析、开源调研与方案互评，Leader 兼任一级终审）；其余走完整的**标准模式**。两种模式都保留独立分支、`run_tests.py` 真实测试证据、异模型只读审查和绑定 SHA 合并。

- **模型策略**：开工前自动运行 `scripts/discover_models.py --smoke` 实测盘点。只要 **Claude、Codex、Gemini（含 `agy`）** 三家可用，全层级（含三级低消耗员工）尽量只在这三家内部交叉配对；DeepSeek、Kimi、GLM 等其他厂家常规不启用，仅在三家均不可用或额度耗尽时兜底补位。
- **执行流程**：阶段一（双模型需求分析 + 访谈定稿需求表）→ 阶段二（开源调研含许可证红线 + 方案交叉评审 + 功能表）→ 阶段三（小组级 `git worktree` 独立分支 `feature/<大功能>-<编号>` 并行开发、三级跑测试、异模型无 shell 只读审查、一级终审绑定 `--expected-sha` 合并）→ 阶段四（全量集成测试与清理临时 worktree，不合并主分支、不推送远程）。
- **迁移前提**：零第三方 Python 依赖、不写死项目路径。目标机器需要：
  | 依赖 | 要求 | 说明 |
  | --- | --- | --- |
  | 操作系统 | macOS / Linux | 依赖 POSIX 进程组与信号；未在 Windows 原生环境验证（WSL 未验证） |
  | `bash` | 3.2+ | 脚本已在 macOS 自带 bash 3.2.57 下实测 |
  | `python3` | 3.9+ | 已在 3.9.6 下实测 |
  | `git` | 2.31+ | `install.sh --exclude-local` 用到 `git rev-parse --path-format=absolute`（2.31 引入）；已在 2.54 实测 |
  | 模型 CLI | 已登录或配好代理 | 已实测：Claude Code 2.1.332、codex-cli 0.171、agy（2026-11 版本）；其余见 `references/cli-guides.md` |

  CLI 查找顺序为 `PATH` → `~/.local/bin` → 平台特定候选路径（目前仅 macOS 桌面 App 内置路径，如 ChatGPT.app 自带的 `codex`、Claude 桌面版自带的 `claude`），找不到时请把 CLI 加入 `PATH`。
