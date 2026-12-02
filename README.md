**简体中文** | [English](README.en.md)

# dev-org：让 Claude、Codex、Gemini 组队开发的 Skill

`dev-org` 把一个较大的开发需求交给**多模型编码团队**完成：当前会话当 Leader（项目负责人），调度 Claude Code、Codex、Antigravity（agy，承载 Gemini 和 Claude 模型）等 CLI 作为团队成员，按"需求 → 调研与方案 → 分组开发 → 集成验收"四个阶段推进。

核心原则只有三条：

- **写代码的和审代码的不是同一个模型**：例如 Codex 写、Gemini 或 Claude 审。
- **测试结果只认脚本真实跑出来的退出码**：不信模型自己说的"测试通过"。
- **只合并审过的那个提交**：合并时绑定审查过的 SHA，审完之后又改了就合不进去。

整个包自包含、零第三方 Python 依赖，复制或一键安装到任何项目都能用。

## 能做什么

| 场景 | 说法示例 | dev-org 会做的事 |
| --- | --- | --- |
| 开发一个较大的新功能 | "组个团队做导出报表功能" | 访谈确认需求 → 拆成多个小功能 → 分组在独立分支并行开发 → 异模型审查 → 合入集成分支 → 全量测试 |
| 中小改动但要严格把关 | "这个小功能也按组织架构做，要交叉审查" | 走**轻量模式**：跳过调研和方案评审，但保留独立分支、真实测试、异模型审查和绑定 SHA 合并 |
| 新项目或大型重构的设计 | "先按领域拆一下架构再开发" | 调用内置的领域架构师（只读）出领域划分与渐进迁移计划，确认后再开发 |
| 选型前看看开源方案 | "先调研下有没有现成的开源实现" | 安排不同模型分头调研 2–4 个候选项目，核对许可证（闭源商用排除 GPL/AGPL 代码）、活跃度和改动成本 |
| 开发中卡在疑难 Bug | 同一问题连续修 3 次没过时自动触发 | 引入疑难排查专家，先列候选原因再深入定位，区分"已证实"和"推测" |
| 交付前做发版检查 | "合并前做一次治理巡检" | 治理与发版巡检员逐项核对文档、测试、构建可复现、可回退等，给出能否发布的结论 |
| 看看本机有哪些模型能用 | "盘点一下可用模型" | 运行 `discover_models.py --smoke`，逐个实际调用冒烟，输出可用模型表 |

**不适合**：单个代理就能做完的小改动或问答；只想多开几个 Codex 并行跑任务、不需要分层审查的场合；单纯的代码审查。

## 工作流程一览

```text
阶段零  盘点      检查仓库是否干净 → 实测本机可用模型 → 判定轻量/标准模式
阶段一  需求      两个不同模型独立读仓库分析 → 向你提问澄清 → 定稿需求表（你确认）
阶段二  方案      开源调研 + 许可证把关 → 方案交叉评审 → 功能表与文件所有权（你确认）
阶段三  开发      每个小功能一个 git worktree 分支 → 开发者实现 → run_tests.py 真实测试
                 → 异模型只读审查 → 不通过就恢复原会话返工（最多 3 轮再上报）
                 → 一级员工批准 → 绑定已审 SHA 合入集成分支
阶段四  验收      集成分支全量测试 → 清理临时 worktree 与后台进程 → 输出交付报告
```

需要你拍板的只有几处：需求表、功能表、业务取舍、新增权限或联网、循环达到上限。其他报错、超时、单个模型额度用完等情况由 Leader 自行排查或切换模型。

**最后交给你的**：一个集成分支 `feature/<大功能简称>`（不会合并到主分支，也不会推送远程，由你决定），以及一份交付报告，内容包括：

- 全量测试的命令、环境版本和退出码
- 每个小功能的分支、改动模块、参与模型和返工记录
- 开源参考和许可证结论
- 需要你亲自上手确认的交互点

## 团队怎么组成

| 层级 | 谁来担任 | 做什么 |
| --- | --- | --- |
| Leader | 当前会话 | 盘点、访谈、定方案、拆功能、调度成员、合并与验收；不直接写业务代码 |
| 一级员工 | 强模型，每个并行小组一名 | 需求与方案评审、小组内决策、终审本组改动（只读，只给批准或驳回） |
| 二级员工 | 每组 2 名，必须是不同模型 | 开发者写代码和测试；测试审核员判断测试级别、只读审查代码 |
| 三级员工 | 每组 1 名，消耗最低的模型 | 用 `run_tests.py` 跑测试、整理日志等明确指令 |

模型分配优先在 **Claude、Codex、Gemini（含 agy）** 三家之间交叉配对。只有这三家都不可用或额度耗尽时，才用 GLM、Kimi、DeepSeek 兜底。具体模型名全部取自本次实测盘点结果，不凭记忆填写。

## 安全与可靠性保障

- **审查员真正只读**：
  - Claude 以 `--restricted --tools Read,Grep,Glob` 运行，忽略你本地的放行规则和 MCP。
  - agy 禁止写文件和执行命令，事后还会审计日志里有没有调用过有副作用的工具。
  - Codex 在 `read-only` 沙箱里运行。
- **测试证据可追溯**：每次测试都由 `run_tests.py` 直接执行，记录被测提交 SHA、环境版本、每条命令的真实退出码和完整日志。
- **防止合错版本**：`worktree.sh merge` 必须传 `--expected-sha`，分支头和审查时的 SHA 不一致就拒绝合并。
- **不留烂摊子**：
  - 每个成员在独立进程组里运行，超时会清理整个进程组，不留孤儿进程。
  - 清理 worktree 前先整体预检，发现未提交的改动或游离的提交就一个都不删。
- **不动你的主分支**：不会合并主分支、不会推送远程，工作区有未提交改动时会先问你。

## 包内文件

```text
dev-org-skill/                    # 源目录名任意；安装后统一为 dev-org/
├── README.md                     # 本说明（中文）
├── README.en.md                  # 英文版说明（仓库展示用，不会被安装）
├── SKILL.md                      # Skill 总入口（name: dev-org）：四层组织架构 + 四阶段流程 + 规则与自检
├── scripts/
│   ├── discover_models.py        # 盘点本机模型并冒烟测试（三家可用时不调用兜底厂家）
│   ├── run_member.py             # 统一调度各家 CLI 成员：只读隔离、超时清理、命令失败识别、防串模型
│   ├── run_tests.py              # 不经 LLM 直接执行测试并记录真实退出码
│   ├── worktree.sh               # 小组级 git worktree 生命周期管理（init/add/next/merge/status/cleanup）
│   └── install.sh                # 一键安装到目标项目（claude / agy / codex / all）
├── references/
│   ├── governance.md             # 长期项目治理规则
│   ├── roles.md                  # 四层职责 + 4 位只读专家（代码审查 / 领域架构 / 疑难排查 / 治理巡检）
│   ├── cli-guides.md             # 各厂家 CLI 实测参数、避坑与未实测模型接入参考
│   └── templates.md              # 需求表、调研表、功能表、成员启动提示词与交付报告模板
└── tests/
    └── test_dev_org.py           # 离线回归测试（仅开发用，不会被 install.sh 安装）
```

脚本也可以脱离整套流程单独使用，例如：

```bash
# 看看本机哪些模型 CLI 真正能调通
python3 scripts/discover_models.py --smoke

# 在某个目录里真实执行测试，输出带 SHA 和退出码的 JSON 证据
python3 scripts/run_tests.py --cwd <仓库路径> --cmd "npm test" --version-cmd "node --version" \
  --log-dir ../.test-logs --name check --json-out ../.test-logs/check.json
```

## 安装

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

### 方式二：直接复制

将本包按发布清单（`SKILL.md`、`README.md`、`references/*.md`、`scripts/*.py`、`scripts/*.sh`）复制到下列目录并命名为 `dev-org`（推荐直接用方式一，它只复制清单内文件，不会带入 `.git`、日志或测试）：
- **项目级**：`<项目>/.claude/skills/dev-org/`（Claude Code）或 `<项目>/.agents/skills/dev-org/`（Antigravity / Codex）
- **全局级（所有项目共用）**：`~/.claude/skills/dev-org/` 或 `~/.agents/skills/dev-org/`

复制后确保脚本有执行权限：`chmod +x <目标>/scripts/*.py <目标>/scripts/*.sh`。

## 怎么用

新开会话后，输入 `/dev-org`，或直接说"组个团队做这个功能""按组织架构开发""让 Claude 和 Codex 组队开发并交叉审查"。

开工前 Leader 会向你确认：要做的大功能、谁用和价值、约束与许可要求（是否闭源商用）、测试命令。仓库里能查到的会先自己查好，再请你确认。

**流程规模**：
- **轻量模式**：只需 1 个小组、不超过 3 个小功能、不引入新依赖或架构变化。跳过双模型需求分析、开源调研和方案互评，由 Leader 兼任终审。
- **标准模式**：其余情况，走完整四阶段。

两种模式都保留独立分支、`run_tests.py` 真实测试证据、异模型只读审查和绑定 SHA 合并。

## 环境要求

零第三方 Python 依赖，不写死项目路径。目标机器需要：

| 依赖 | 要求 | 说明 |
| --- | --- | --- |
| 操作系统 | macOS / Linux | 依赖 POSIX 进程组与信号；未在 Windows 原生环境验证（WSL 未验证） |
| `bash` | 3.2+ | 脚本已在 macOS 自带 bash 3.2.57 下实测 |
| `python3` | 3.9+ | 已在 3.9.6 下实测 |
| `git` | 2.31+ | `install.sh --exclude-local` 用到 `git rev-parse --path-format=absolute`（2.31 引入）；已在 2.54 实测 |
| 模型 CLI | 至少一家已登录或配好代理 | 已实测：Claude Code 2.1.332、codex-cli 0.171、agy（2026-11 版本）；其余见 `references/cli-guides.md` |

CLI 查找顺序为 `PATH` → `~/.local/bin` → 平台特定候选路径（目前仅 macOS 桌面 App 内置路径，如 ChatGPT.app 自带的 `codex`、Claude 桌面版自带的 `claude`）。找不到时，请把 CLI 加入 `PATH`。

## 开发与测试

修改脚本后，在本包根目录运行离线回归测试（不调用任何真实模型，约 10 秒）：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```
