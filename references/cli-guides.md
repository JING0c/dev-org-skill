# 多模型 CLI 与 Worktree 执行参考

本文件供 `dev-org` 在启动各厂家非交互 CLI 成员、核对日志、恢复会话及管理小组 `git worktree` 时查阅。

- **已实测**：`claude -p`、`agy -p`、`codex exec`（codex-cli 0.171）、DeepSeek（经 Claude Code 2.1.330/2.1.332，模型名以官方文档与账号实测为准，曾实测 `deepseek-flash` / `deepseek-chat`）。
- **未实测**：`gemini`、`kimi`、`glm` 原生 CLI 及其兼容接口，开工前务必先按“其他模型 CLI”一节做 `--help` 检查与只读冒烟测试。

---

## 1. 通用 CLI 盘点与运行规范

- **开工前实际盘点**：逐个检查候选 CLI 的可执行路径（含非 PATH 的桌面 App 内置路径）、登录状态或 API key、实际可用模型列表。所有结果写入团队名单，不凭记忆填模型名或参数。
- **日志与会话 ID**：每个后台进程把 `stdout` 和 `stderr` 写进独立日志文件（建议放在**仓库外目录**，如 `../.dev-org-logs/<仓库名>-<大功能简称>/`，绝不污染目标仓库 `git status`），启动后第一时间记录日志路径与会话 ID（`session_id` / `conversation_id` / `thread_id`）。进程疑似卡住时，先读日志再决定是否终止。
- **返工与恢复会话**：同一任务返工时恢复原会话，不从头交代；恢复时**必须重新显式带上首次启动的模型、权限/沙箱、输出格式和隔离环境变量**（它们通常不随会话保存）。换新小功能或重新独立审查时，新开会话。
- **复用角色定义**：目标项目若有同名自定义 agent（`.agents/agents/` 或 `.claude/agents/`），以项目版本优先；否则直接使用本包内置的 `references/roles.md` 对应角色定义并入启动提示词。
- **权限红线**：严禁使用跳过全部权限检查的参数（如 `--dangerously-skip-permissions`、`--yolo`、`--sandbox danger-full-access`），除非用户明确同意。测试审核员在只读沙箱/权限下无法安全运行测试时，统一由本组**三级员工**在小组 worktree 运行测试并收集输出，审核员基于真实 diff 与测试输出做只读审核。
- **进程与目录**：非交互进程需在目标工作目录（小组 worktree 目录，降级模式为仓库根目录）下启动。启动失败先读报错：若因宿主沙箱、网络限制或嵌套启动被拒，先报告用户并取得同意后再放开。

---

## 2. Claude Code（`claude -p`）

- **查找命令**：不一定在 PATH 中（可能在 `~/.local/bin/claude` 或桌面 App 内置路径 `~/Library/Application Support/Claude/claude-code/<版本>/<编号>/claude.app/Contents/MacOS/claude`，取最新版）。
- **登录与显式指定模型**：用 `claude auth status` 检查登录（输出可能含 `\r` 等控制字符，解析时先清洗）。**必须显式传 `--model`**（如 `sonnet`、`haiku`），不要依赖默认模型——实测 Pro 订阅下默认模型（如 `claude-fable-5-2`）可能报 `requires usage credits`，指定 `sonnet` / `haiku` 即可正常运行。
- **确认参数**：先运行 `claude --help`，确认 `--model`、`--resume`、`--allowedTools`、`--disallowedTools`、`--permission-mode`、`--output-format`、`--verbose` 及 agent 指定参数的当前写法。
- **流式输出**：用 `--output-format stream-json` 边跑边落盘（开头即带 `session_id`；按 `--help` 确认是否须搭配 `--verbose`）；**不要用 `json`**（它等进程结束才输出，卡住时日志为空）。
- **提示词位置**：提示词须写在 `--allowedTools`、`--disallowedTools` 之前，否则后面的非选项参数会被解析为工具名。
- **权限控制**：非交互下未放行的工具直接被拒。注意 `--allowedTools` 只是**追加**放行，用户/项目 `settings.json` 的 allow 规则与已放行 MCP 工具会并入成员权限；因此所有角色统一加 `--restricted --strict-mcp-config`（忽略 user/project/local settings 与全部 MCP，Claude Code 2.1.332 实测），并用 `--tools` 精确限定内置工具全集。实测 `--restricted` 下 dev 仍可经 `Bash(git add/commit)` 正常提交。
  - **开发者**：`--tools Read,Grep,Glob,Edit,Write,Bash`，用 `--allowedTools` 放行只读/测试/git 命令（worktree 模式下可放行 `git add`、`git commit`、`git checkout -b`；共用目录降级模式下禁止写 git 状态）。
  - **LLM 测试员（仅在需要临场判断时使用，默认改用 `run_tests.py`）**：`--tools Read,Grep,Glob,Bash`，仅放行明确的测试与版本查询命令前缀；复合命令（`;`、`&&`、`$?`）会触发审批被拒，要求只跑单条命令。
  - **测试审核员 / 方案讨论 / 开源调研（只读角色）**：`--tools Read,Grep,Glob`（Bash、编辑工具、WebFetch 与 MCP 均不可用），完整差异由 Leader 嵌入提示词传入。
- **返工**：`claude -p "$(cat <返工说明文件>)" --resume <会话 ID>`，重带首次启动时的 `--model`、输出格式及全部权限参数。

---

## 3. Antigravity CLI（`agy -p`）

- **启动前**：运行 `agy --help`、`agy models`、`agy agents` 确认参数、可用模型与内置角色。需先在交互模式登录一次；报 `authentication required` 时请用户自行登录。
- **调用方式**：在目标工作目录下后台运行。提示词先写文件，再用 `agy -p "$(cat <提示词文件>)"` 传入，不把多行提示词直接塞进命令行引号；必带参数：
  - `--model <模型>`
  - `--disable-slash-commands`
  - `--output-format stream-json`
  - `--print-timeout <时长>`（**必设**，默认不限时，卡住会一直挂着；含联网调研或 High 思考档的审查建议设为 `240s`–`300s`，否则 `150s` 容易触发 `print_timeout` 退出码 3；只读代码审查推荐把完整 `git show <SHA>` 差异直接嵌入提示词，避免多轮读文件超时）
  - 从 `init` 或 `result` 事件记下 `conversation_id`。
- **角色定义**：用 `agy agents` 查看内置角色；目标项目 `.agents/agents/` 有同名自定义定义时加 `--agent <名称>`，否则直接并入本包内置的 `references/roles.md` 对应章节。
- **权限控制**：用 `--settings '<JSON>'` 仅对本次运行生效（外层 `permissions`，下分 `allow` 和 `deny`），不修改全局 `~/.gemini/antigravity-cli/settings.json`；**开工前将放行规则清单列给用户确认一次**。放行规则按命令开头词前缀匹配（如 `command(git diff)`、`command(npm run test)`），前置全局参数（如 `git -c ... diff`）或用 `&&`、`|` 拼接会匹配失败，需在提示词中要求成员只跑单条简单命令。
  - **开发成员**：显式加 `--mode accept-edits`（不依赖默认模式）；`--settings` 放行只读命令、测试命令及（worktree 模式下的）必要 git 分支/提交命令。
  - **LLM 测试员（默认改用 `run_tests.py`）**：不加 `--mode`（实测默认模式下已放行命令可正常运行），deny `write_file(*)`，只放行测试与版本查询命令；`run_command` 输出中的 `Command exited with code N` 即真实退出码，`run_member.py` 据此记录 `command_failures`。
  - **只读角色（测试审核员、方案讨论、调研）**：**不要用 `--mode plan`，也不加 `--mode`**（默认 request-review，未放行操作直接拒绝）；在 `permissions.deny` 中加 `write_file(*)`（同时拦编辑与新建）与 `command(*)`（实测拦截 `run_command` 的全部命令），不放行任何命令，可加 `--sandbox`。注意 `step_update` 里的工具名可能与 `init.tools` 不同（实测读文件为 `read_file`），`run_member.py` 按副作用工具名模式（写/改/删/执行/浏览器/MCP/子代理等）判违规，未归类工具记警告供人工核对。**审核员不放行测试命令**（防其带参数借命令写文件，`deny` 拦不住命令写文件）：测试改由本组三级员工运行，启动提示词中附上真实测试命令与输出（不测试的注明未运行），并说明不必自己跑测试。
- **只读兜底核对**：
  - 审查员结束后，检查其 `stream-json` 日志有无写文件工具调用（共用目录时不凭 `git status` 归责）。确认改了文件时本次审查作废、告知用户，先由对应负责成员核对撤回（或由用户决定恢复），处理完前不提交也不拿它跑测试，再新开审查员重审。
  - 阶段一/二调研与方案讨论尚无人改代码，讨论前后各记一次 `git status --porcelain`（必要时 `git diff`）对比；出现新改动告知用户决定恢复方式，未处理完不进入下一阶段。
- **结果核对（三项必查）**：`status` 为 `SUCCESS` 不代表真成功（命令被拒时 agy 可能直接结束且回复为空）。必须同时检查：`result.denied_actions` 为空、stderr 无拒绝提示、回复非空。任一项异常视为未完成（注意：被 `deny` 拦住的写操作不在 `denied_actions` 里，只在工具错误日志可见；只读角色尝试写文件或非只读命令被拦属预期，不要补放行——回复完整则照常采用，回复空则保持只读返工；漏放行的只读命令先问用户再补规则后返工）。
- **返工**：把返工说明写文件，用 `agy -p "$(cat <返工说明文件>)" --conversation <conversation_id>`（`--resume`、`-r` 同义）恢复，重带全部首次参数（`--model`、`--mode`、`--settings`、`--sandbox`、`--agent`、`--output-format`、`--print-timeout`、`--disable-slash-commands`）。

---

## 4. Codex CLI（`codex exec`，codex-cli 0.171 实测）

- **查找命令**：不一定在 PATH 中；macOS 上 ChatGPT App 自带一份：`/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`。先跑 `codex exec --help` 和 `codex exec resume --help` 确认参数。
- **登录与模型（含三方代理实测）**：先查 `codex login status`；若返回 `Not logged in`，不要直接判不可用——检查 `~/.codex/config.toml` 是否配置了自定义 `model_provider`（如三方代理 `base_url` + `experimental_bearer_token`），并通过一次极简只读冒烟测试确认实际可用性。未登录且无三方配置时请用户自行 `codex login`，不替用户登录，不把 API key 写入命令/提示词/日志。可用模型名查 `~/.codex/models_cache.json`，每次显式 `-m <模型>`（若账号不支持某模型如 `sol`，会报 `not supported when using Codex with a ChatGPT account`，按优先级退回当前可用最强模型并在团队名单注明）。模型按系列分三档：`astra`=困难（hard）、`sol`=普通（normal）、`terra`/`mini`/`nano`/`low`=简单（easy），档内版本号数值降序（如 `gpt-6.3-astra` 先于 `gpt-6.2-astra`）。`discover_models.py --smoke` 逐档冒烟并在 JSON 的 `tier_models` 记下各档通过模型；`run_member.py --provider codex --model auto --difficulty <档>` 自动选型，无需改全局 `config.toml` 的默认模型。
- **全局说明冲突与 Token 控制**：Codex 会自动加载仓库 `AGENTS.md`、全局 `~/.codex/AGENTS.md` 及已装 skill/插件（首轮输入可达约 18 万 token）。因此：
  1. 读得到这两份 `AGENTS.md` 时先看一遍，排查与本 skill 冲突的规则（如自动改进度台账）。
  2. 每次启动提示词写明：**本次任务规则优先**，不调用无关 skill/插件，不执行冲突规则（降级共用目录时写明不改 git 状态）。
  3. 同一成员连续无外部依赖的小任务尽量合并在一个进程内，返工用 `resume`，避免为细碎任务频繁冷启动。
- **调用方式**：在目标工作目录下后台运行：
  ```bash
  codex exec -m <模型> --sandbox <模式> --json - < <提示词文件>
  ```
  `--json` 输出逐行 JSON 事件，从首个 `thread.started` 记下 `thread_id`。`codex exec` 无内置超时参数，需自行记录启动时间，超时先查日志确认卡住再终止。
- **沙箱权限**：用 `--sandbox` 控制，不改全局 `~/.codex/config.toml`。
  - **不可作 LLM 测试员**：`workspace-write` 下无法限制命令与写入，`run_member.py` 直接拒绝 `--provider codex --role tester`；测试用 `run_tests.py`。实测 Codex 曾在未执行测试命令的情况下回答“Exit code: 3”，**任何 LLM 转述的测试结果都不能作为证据**。
  - **开发成员**：显式加 `--sandbox workspace-write`。默认不联网；若测试/装依赖需联网失败，先问用户，同意后按 `--help` 用 `-c sandbox_workspace_write.network_access=true` 临时放开，或改由三级员工/Leader 在沙箱外执行。**worktree 提交实测注意**：`workspace-write` 沙箱即使加上 `--add-dir <主仓库/.git>`，仍会将 `.git` 目录（含 worktree 的 `index.lock`）保护为只读导致 `git add/commit` 失败；此时让 Codex 完成文件修改与本地测试后留工作区，由一级员工/Leader 在该 worktree 分支代为按文件精准提交。
  - **只读角色（测试审核员、方案讨论、调研）**：显式加 `--sandbox read-only`（`git log`/`git status`/读文件可用，写文件报 `Operation not permitted`）。测试需写缓存跑不了时，由三级员工跑测试并附上输出。方案讨论前后对比 `git status --porcelain`。
- **结果核对**：检查退出码、日志中有无 `turn.failed` 或顶层 `error` 事件、最后回复是否非空。注意：`item.completed` 中可能出现非致命的 `type: "error"` 配置提示（如 `ignoring unrecognized configuration settings`），只要随后 `turn.completed` 正常且最后 `agent_message` 完整即属成功。首轮因模型不可用或启动报错且未开工时，换模型重跑原提示词；已有进展则用 `resume` 返工。沙箱内 git 可能输出 xcrun 缓存目录警告（`couldn't create cache file`），不影响结果。只读角色写文件被拦属预期，不放宽沙箱。
- **返工**：
  ```bash
  codex exec --sandbox <模式> resume <thread_id> -m <模型> --json - < <返工说明文件>
  ```
  **注意**：`resume` 本身无 `--sandbox` 参数，`--sandbox`（及必要时的 `-C`）**必须写在 `resume` 之前**，且每次恢复都显式重带 `--sandbox` 和 `-m`。

---

## 5. DeepSeek（经 `claude -p` 接入，Claude Code 2.1.330 实测）

DeepSeek 无官方编码代理 CLI，官方推荐经 `claude -p` 接入。权限、日志、只读限制沿用第 2 节 `claude -p` 规范，额外注意：

- **查官方文档**：查阅 `api-docs.deepseek.com` 的 Agent Integrations，确认当前接口地址、所需环境变量与模型名，不凭记忆写。
- **安全读取 API Key**：绝不让用户把 key 发进对话，也不写入命令/提示词/日志/项目文件。请用户在自己的终端把 `export DEEPSEEK_API_KEY=...` 写入 shell 配置（如 `~/.zshrc`）。每次启动前在同一命令里通过用户 shell 重新读取并只取最后一行（避免启动横幅混入），且只用 `test -n` 检查非空，**严禁用 `env`/`printenv`/`echo` 打印值**：
  ```bash
  k=$("${SHELL:-/bin/zsh}" -ic 'printf "\n%s" "$DEEPSEEK_API_KEY"' 2>/dev/null | tail -n 1)
  [ -n "$k" ] && DEEPSEEK_API_KEY=$k
  unset k
  test -n "$DEEPSEEK_API_KEY"
  ```
- **干净环境隔离（`env -i`）**：宿主 Claude Code 会话会遗留 `ANTHROPIC_BASE_URL`、`ANTHROPIC_API_KEY`、`CLAUDECODE`、`CLAUDE_CODE_SESSION_ID` 等变量。必须用 `env -i` 仅保留基础变量加 DeepSeek 变量，**绝不写入全局配置**：
  ```bash
  env -i HOME="$HOME" PATH="$PATH" TERM="$TERM" LANG=en_US.UTF-8 \
    ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic \
    ANTHROPIC_AUTH_TOKEN="$DEEPSEEK_API_KEY" \
    ANTHROPIC_MODEL=<模型> \
    ANTHROPIC_DEFAULT_OPUS_MODEL=<模型> \
    ANTHROPIC_DEFAULT_SONNET_MODEL=<模型> \
    ANTHROPIC_DEFAULT_HAIKU_MODEL=<模型> \
    CLAUDE_CODE_SUBAGENT_MODEL=<模型> \
    claude -p "$(cat <提示词文件>)" --model <模型> \
    --output-format stream-json --verbose \
    --allowedTools ... < /dev/null
  ```
  按官方文档补全其他变量；提示词务必在 `--allowedTools` / `--disallowedTools` 之前。
- **核对结果（额外防串模型检查）**：除 `claude -p` 常规检查外，必须确认：`init.model` 为 DeepSeek 模型名、`apiKeySource` 为 `none`、`result.modelUsage` 中**只有** DeepSeek 模型名。一旦出现 Claude 模型名说明环境变量未生效，本次结果作废。stderr 的 `unrecognized_model` 警告无害；`total_cost_usd` 按 Claude 单价估算非真实费用。不支持 MCP、提示缓存等功能时，对应任务改派他员。
- **返工**：先重新读取 `DEEPSEEK_API_KEY`，再重带完整 `env -i`、全部环境变量、`--resume <会话 ID>`、`--model`、输出格式、权限参数及 `< /dev/null`。
- **Codex 接 DeepSeek**：因需修改全局 `~/.codex/config.toml`，仅在用户明确同意时使用。

---

## 6. 其他模型 CLI（`gemini`、`kimi`、`glm` — 未在本仓库实测）

对于 `gemini`（Google Gemini CLI）、`kimi`（Moonshot Kimi CLI）、`glm`（智谱 GLM CLI）等尚未实测的模型：

1. **优先探查原生 CLI**：检查命令是否存在，运行 `<cli> --help` 确认非交互模式参数、模型参数、输出格式、会话恢复参数与只读/沙箱参数，核对登录态或对应 API key（API key 同样按第 5 节方式从用户 shell 配置读取，绝不发对话或落盘）。
2. **Anthropic 兼容接口路径（适合 Kimi / GLM 等）**：若无原生非交互 CLI，或原生 CLI 缺乏可靠的权限/只读控制，查阅对应厂商官方文档的 Claude Code 兼容接入地址，按第 5 节 `env -i` + `claude -p` 隔离写法接入（替换 `ANTHROPIC_BASE_URL`、厂商 key 与模型名），同样核对 `init.model` 与 `modelUsage` 确认未串回 Claude。
3. **开工前冒烟测试**：正式派发任务前，对每个未实测的模型做一次极简只读测试（如读取仓库 `README.md` 输出一句摘要），确认模型生效、权限受控、日志可解析且能取到会话 ID 后再正式投入使用；若验证失败则按优先级表顺延退回下一个可用模型并注明。

---

## 7. Git Worktree 与降级提交参考

### 首选：小组级 `git worktree` 隔离

1. **创建集成分支**（确认主工作区干净后）：
   ```bash
   git checkout -b feature/<大功能简称>
   ```
2. **为每个小组创建独立 worktree**（建议放在仓库外临时目录，如 `../.worktrees/<仓库名>-<大功能简称>/<小组名>`，避免污染仓库目录树；**小功能分支用连字符 `-<编号>` 而非 `/<编号>`**，否则会与已存在的集成分支 ref `feature/<大功能简称>` 冲突报错）：
   ```bash
   git worktree add ../.worktrees/<仓库名>-<大功能简称>/<小组名> -b feature/<大功能简称>-<首个小功能编号> feature/<大功能简称>
   ```
3. **同组切换下一个小功能**（在小组 worktree 内基于最新集成分支切新分支）：
   ```bash
   git checkout -b feature/<大功能简称>-<新编号> feature/<大功能简称>
   ```
4. **一级员工审核通过后合并回集成分支**：优先用 `worktree.sh merge <大功能简称> <编号> "<提交信息>" --expected-sha <已审核SHA>`（强制绑定审核提交、用 `refs/heads/` 全限定名防同名 tag 歧义）。手工合并时同样只合并已审核的提交对象而非分支名：
   ```bash
   test "$(git rev-parse --verify refs/heads/feature/<大功能简称>-<编号>)" = "<已审核完整SHA>"
   git merge --no-ff <已审核完整SHA> -m "feat(<大功能简称>): 合并 <编号> <小功能简述>"
   ```
5. **集成验收通过后清理临时 worktree**（保留集成分支，不推送、不合并主分支）：
   ```bash
   git worktree remove <worktree 路径>
   git worktree prune
   ```

### 自动降级：共用工作目录

当环境不支持 worktree、或单小组极简任务时：
- 所有二/三级成员严禁执行任何改变 git 状态的命令，仅用 `git status`、`git diff`、`git show`、`git log`。
- 每次改动后由一级员工或 Leader 按该成员负责的文件精准提交：`git add <具体文件列表> && git commit -m "<小功能编号>: <改动内容>"`，严禁 `git add -A` 或 `git commit -a`。
- 审查范围写成该小功能的具体提交列表，由审核员逐个 `git show <提交>` 检查，避免混入其他小功能改动。
