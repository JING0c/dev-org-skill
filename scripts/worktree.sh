#!/usr/bin/env bash
# 小组级 git worktree 管理器（自动使用 feature/<大功能>-<编号> 防 Git ref 路径冲突）
set -euo pipefail

usage() {
  cat << 'EOF'
用法（可在目标仓库或其任意 worktree 内运行，或通过 REPO_DIR 指定仓库）：
  worktree.sh init    <feature-slug>
  worktree.sh add     <feature-slug> <group-name> <task-id>
  worktree.sh next    <feature-slug> <group-name> <task-id>
  worktree.sh merge   <feature-slug> <task-id> [commit-message] --expected-sha <已审核提交SHA>
  worktree.sh status  <feature-slug>
  worktree.sh cleanup <feature-slug>

安全保证：
- 校验标识符必须以字母或数字开头（仅允许字母/数字/._-，禁止 .. 或点开头名称）。
- 从 git worktree list --porcelain 定位主工作区，兼容链接 worktree 与独立 gitdir。
- init/next/merge 检查 git status 退出码与输出；merge 必须传 --expected-sha（7–64 位十六进制提交 ID）绑定已审核提交，
  全程用 refs/heads/ 全限定名解析分支，防同名 tag 歧义，并只合并该提交对象。
- cleanup 先对全部目标做预检（未提交/未跟踪改动、detached HEAD 上无分支引用的提交即拒绝，并报告将被删除的
  忽略文件与未合入集成分支的任务分支），全部通过才逐个移除；任务分支一律保留；绝不合并回 main，绝不 git push。
EOF
}

validate_ident() {
  local label="$1" val="$2"
  if [ -z "${val}" ] || [[ ! "${val}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || [[ "${val}" == *".."* ]]; then
    echo "ERROR: 非法 ${label}: '${val}'（须以字母或数字开头，仅允许字母、数字、.、_、- 且不能含 ..）" >&2
    exit 2
  fi
}

if [ $# -lt 2 ]; then
  usage
  exit 2
fi

CMD="$1"
FEAT="$2"
validate_ident "feature-slug" "${FEAT}"

# 从 git worktree list --porcelain 第一项精确获取主工作区路径
START_DIR="${REPO_DIR:-$(pwd)}"
REPO="$(git -C "${START_DIR}" worktree list --porcelain | awk '/^worktree /{print substr($0, 10); exit}')"
if [ -z "${REPO}" ] || [ ! -d "${REPO}" ]; then
  echo "ERROR: 无法定位 Git 主工作区: ${START_DIR}" >&2
  exit 1
fi
REPO="$(cd "${REPO}" && pwd -P)"
if [ "$(git -C "${REPO}" rev-parse --is-bare-repository 2>/dev/null)" = "true" ]; then
  echo "ERROR: 不支持裸仓库作为主工作区: ${REPO}（请在带工作区的仓库中运行）" >&2
  exit 1
fi

REPO_NAME="$(basename "${REPO}")"
WT_BASE="$(dirname "${REPO}")/.worktrees/${REPO_NAME}-${FEAT}"
INT_BRANCH="feature/${FEAT}"

cd "${REPO}"

require_clean() {
  local dir="$1" label="$2"
  local status_out
  if ! status_out="$(git -C "${dir}" status --porcelain)"; then
    echo "ERROR: 检查 ${label} 状态失败 (${dir})" >&2
    exit 1
  fi
  if [ -n "${status_out}" ]; then
    echo "ERROR: ${label}存在未提交改动 (${dir})，请先请用户或负责成员处理，禁止擅自 stash/丢弃。" >&2
    git -C "${dir}" status --short >&2 || true
    exit 1
  fi
}

is_registered_worktree() {
  local target_real
  target_real="$(cd "$1" 2>/dev/null && pwd -P)" || return 1
  while IFS= read -r wt_line; do
    if [[ "${wt_line}" == worktree\ * ]]; then
      local cur="${wt_line#worktree }"
      local cur_real
      cur_real="$(cd "${cur}" 2>/dev/null && pwd -P)" || continue
      if [ "${cur_real}" = "${target_real}" ]; then
        return 0
      fi
    fi
  done < <(git worktree list --porcelain)
  return 1
}

case "${CMD}" in
  init)
    require_clean "${REPO}" "主工作区"
    git worktree prune
    BASE_DESC="$(git rev-parse --abbrev-ref HEAD) @ $(git rev-parse --short HEAD)"
    if git show-ref --verify --quiet "refs/heads/${INT_BRANCH}"; then
      git checkout "${INT_BRANCH}"
      BASE_DESC="已存在，沿用 $(git rev-parse --short HEAD)"
    else
      git checkout -b "${INT_BRANCH}"
    fi
    mkdir -p "${WT_BASE}"
    # 注意：主工作区已切换到集成分支；集成分支基于执行 init 时的当前 HEAD 创建
    echo "READY: integration_branch=${INT_BRANCH} base=(${BASE_DESC}) worktree_base=${WT_BASE}"
    ;;

  add)
    if [ $# -lt 4 ]; then usage; exit 2; fi
    GROUP="$3"
    TASK_ID="$4"
    validate_ident "group-name" "${GROUP}"
    validate_ident "task-id" "${TASK_ID}"
    WT_DIR="${WT_BASE}/${GROUP}"
    TASK_BRANCH="${INT_BRANCH}-${TASK_ID}"
    mkdir -p "${WT_BASE}"
    git worktree add "${WT_DIR}" -b "${TASK_BRANCH}" "${INT_BRANCH}"
    echo "CREATED: group=${GROUP} branch=${TASK_BRANCH} path=${WT_DIR}"
    ;;

  next)
    if [ $# -lt 4 ]; then usage; exit 2; fi
    GROUP="$3"
    TASK_ID="$4"
    validate_ident "group-name" "${GROUP}"
    validate_ident "task-id" "${TASK_ID}"
    WT_DIR="${WT_BASE}/${GROUP}"
    TASK_BRANCH="${INT_BRANCH}-${TASK_ID}"
    if [ ! -d "${WT_DIR}" ] || ! is_registered_worktree "${WT_DIR}"; then
      echo "ERROR: 已注册的小组 worktree 不存在: ${WT_DIR}（请先执行 add）" >&2
      exit 1
    fi
    require_clean "${WT_DIR}" "小组 worktree (${GROUP})"
    git -C "${WT_DIR}" checkout -b "${TASK_BRANCH}" "${INT_BRANCH}"
    echo "SWITCHED: group=${GROUP} branch=${TASK_BRANCH} path=${WT_DIR}"
    ;;

  merge)
    if [ $# -lt 3 ]; then usage; exit 2; fi
    TASK_ID="$3"
    validate_ident "task-id" "${TASK_ID}"
    shift 3
    MSG="feat(${FEAT}): 合并 ${TASK_ID}"
    EXPECTED_SHA=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --expected-sha)
          if [ $# -lt 2 ]; then echo "ERROR: --expected-sha 缺少参数" >&2; exit 2; fi
          EXPECTED_SHA="$2"
          if [[ ! "${EXPECTED_SHA}" =~ ^[0-9a-fA-F]{7,64}$ ]]; then
            echo "ERROR: --expected-sha 必须是 7–64 位十六进制提交 ID（不接受分支名、tag 或空值）: '${EXPECTED_SHA}'" >&2
            exit 2
          fi
          shift 2
          ;;
        -*)
          echo "ERROR: merge 未知参数: $1" >&2
          exit 2
          ;;
        *)
          MSG="$1"
          shift
          ;;
      esac
    done
    TASK_BRANCH="${INT_BRANCH}-${TASK_ID}"
    TASK_REF="refs/heads/${TASK_BRANCH}"
    INT_REF="refs/heads/${INT_BRANCH}"

    if [ -z "${EXPECTED_SHA}" ]; then
      echo "ERROR: merge 必须传 --expected-sha <已审核提交SHA>，绑定审查结论，防止合入未经审查的提交。" >&2
      exit 2
    fi

    require_clean "${REPO}" "主工作区"
    if ! git show-ref --verify --quiet "${TASK_REF}"; then
      echo "ERROR: 分支不存在: ${TASK_BRANCH}" >&2
      exit 1
    fi
    if ! git show-ref --verify --quiet "${INT_REF}"; then
      echo "ERROR: 集成分支不存在: ${INT_BRANCH}（请先执行 init）" >&2
      exit 1
    fi
    cur_wt=""
    while IFS= read -r wt_line; do
      if [[ "${wt_line}" == worktree\ * ]]; then
        cur_wt="${wt_line#worktree }"
      elif [[ "${wt_line}" == "branch refs/heads/${TASK_BRANCH}" ]] && [ -n "${cur_wt}" ]; then
        require_clean "${cur_wt}" "分支 ${TASK_BRANCH} 所在 worktree"
      fi
    done < <(git worktree list --porcelain)

    ACTUAL_SHA="$(git rev-parse --verify "${TASK_REF}^{commit}")"
    EXPECTED_FULL="$(git rev-parse --verify --quiet "${EXPECTED_SHA}^{commit}" 2>/dev/null || true)"
    if [ -z "${EXPECTED_FULL}" ] || [ "${ACTUAL_SHA}" != "${EXPECTED_FULL}" ]; then
      echo "ERROR: 分支 ${TASK_BRANCH} 当前头 (${ACTUAL_SHA}) 与已审核 SHA (${EXPECTED_SHA}) 不一致，拒绝合并。" >&2
      exit 1
    fi

    AHEAD="$(git rev-list --count "${INT_REF}..${ACTUAL_SHA}")"
    if [ "${AHEAD}" -eq 0 ]; then
      echo "ERROR: 分支 ${TASK_BRANCH} 相对 ${INT_BRANCH} 没有任何新提交（可能尚未提交改动），拒绝空合并。" >&2
      exit 1
    fi

    git checkout "${INT_BRANCH}"
    if ! git merge --no-ff "${ACTUAL_SHA}" -m "${MSG}"; then
      echo "ERROR: 合并 ${TASK_BRANCH} (${ACTUAL_SHA}) -> ${INT_BRANCH} 发生冲突！冲突文件：" >&2
      git diff --name-only --diff-filter=U >&2 || true
      echo "请由一级员工/Leader 裁决后手动解决冲突并 git commit，或运行 git merge --abort 取消本次合并。" >&2
      exit 1
    fi
    echo "MERGED: ${TASK_BRANCH} (${ACTUAL_SHA:0:7}) -> ${INT_BRANCH} (+${AHEAD} commit(s), HEAD=$(git rev-parse --short HEAD))"
    ;;

  status)
    echo "=== Worktrees ==="
    git worktree list
    echo "=== Branches (${INT_BRANCH}*) ==="
    git branch --list "${INT_BRANCH}*" -v
    ;;

  cleanup)
    if [ ! -d "${WT_BASE}" ]; then
      echo "ERROR: 未找到该功能的 worktree 目录: ${WT_BASE}（请核对 feature-slug 是否拼写正确）" >&2
      exit 1
    fi
    WT_BASE_REAL="$(cd "${WT_BASE}" && pwd -P)"

    # 第一遍：收集目标（仅基目录下一级的已注册 worktree）
    TARGETS=()
    TARGET_HEADS=()
    TARGET_BRANCHES=()
    cur_real=""; cur_head=""; cur_branch=""
    flush_target() {
      if [ -n "${cur_real}" ] && [[ "${cur_real}" == "${WT_BASE_REAL}/"* ]] && [[ "${cur_real#"${WT_BASE_REAL}/"}" != */* ]]; then
        TARGETS+=("${cur_real}")
        TARGET_HEADS+=("${cur_head}")
        TARGET_BRANCHES+=("${cur_branch}")
      fi
      cur_real=""; cur_head=""; cur_branch=""
    }
    while IFS= read -r wt_line; do
      case "${wt_line}" in
        "worktree "*)
          flush_target
          cur_real="$(cd "${wt_line#worktree }" 2>/dev/null && pwd -P)" || cur_real=""
          ;;
        "HEAD "*) cur_head="${wt_line#HEAD }" ;;
        "branch "*) cur_branch="${wt_line#branch refs/heads/}" ;;
        "detached") cur_branch="" ;;
      esac
    done < <(git worktree list --porcelain)
    flush_target

    # 第二遍：预检，任一阻断项即整体拒绝、不移除任何工作树
    BLOCKERS=0
    i=0
    while [ "${i}" -lt "${#TARGETS[@]}" ]; do
      t="${TARGETS[$i]}"; h="${TARGET_HEADS[$i]}"; b="${TARGET_BRANCHES[$i]}"
      if [ -n "$(git -C "${t}" status --porcelain)" ]; then
        echo "BLOCK: ${t} 有未提交或未跟踪的改动：" >&2
        git -C "${t}" status --short >&2 || true
        BLOCKERS=$((BLOCKERS + 1))
      fi
      if [ -z "${b}" ] && [ -n "${h}" ] && [ -z "$(git for-each-ref --contains "${h}" --format='%(refname)' refs/heads refs/tags)" ]; then
        echo "BLOCK: ${t} 处于 detached HEAD (${h:0:7})，该提交不在任何分支/tag 上，移除后将难以找回。" >&2
        BLOCKERS=$((BLOCKERS + 1))
      fi
      ignored_count="$(git -C "${t}" status --porcelain --ignored | grep -c '^!! ' || true)"
      if [ "${ignored_count}" -gt 0 ]; then
        echo "INFO: ${t} 有 ${ignored_count} 项被忽略的文件/目录（如构建产物、依赖目录），将随工作树一起删除。"
      fi
      if [ -n "${b}" ] && ! git merge-base --is-ancestor "refs/heads/${b}" "refs/heads/${INT_BRANCH}" 2>/dev/null; then
        echo "INFO: 分支 ${b} 尚未合入 ${INT_BRANCH}；工作树移除后该分支仍保留，可随时重新检出。"
      fi
      i=$((i + 1))
    done
    if [ "${BLOCKERS}" -gt 0 ]; then
      echo "ERROR: 预检发现 ${BLOCKERS} 个阻断项，未移除任何工作树。请先请负责成员或用户处理后重试。" >&2
      exit 1
    fi

    REMOVED=0
    for t in ${TARGETS[@]+"${TARGETS[@]}"}; do
      git worktree remove "${t}"
      REMOVED=$((REMOVED + 1))
    done
    rmdir "${WT_BASE}" 2>/dev/null || true
    git worktree prune
    echo "CLEANED: 已清理 ${REMOVED} 个已注册小组 worktree (${WT_BASE})，集成分支 ${INT_BRANCH} 已保留（未合并主分支、未推送远程）。"
    ;;

  *)
    usage
    exit 2
    ;;
esac
