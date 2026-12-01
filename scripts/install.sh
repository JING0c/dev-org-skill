#!/usr/bin/env bash
# 一键安装完整的 dev-org 自包含 Skill 包到目标项目
set -euo pipefail

usage() {
  cat << 'EOF'
用法：
  install.sh <目标项目路径> [--target claude|agy|codex|all] [--force] [--exclude-local]

说明：
  - --target claude : 安装到 <项目>/.claude/skills/dev-org/（默认）
  - --target agy    : 安装到 <项目>/.agents/skills/dev-org/（Antigravity CLI）
  - --target codex  : 安装到 <项目>/.agents/skills/dev-org/（与 agy 共用目录）
  - --target all    : 同时安装到 .claude/skills/dev-org/ 与 .agents/skills/dev-org/
  - --force         : 安全替换目标目录中已有的旧版 dev-org（带锁防并发、失败自动回滚、绝不自删源目录）
  - --exclude-local : 若目标位于 git 仓库内，按相对仓库根目录的路径写入 .git/info/exclude（即使目标已存在跳过复制也会补写）
EOF
}

TARGET_PROJ=""
MODE="claude"
FORCE=0
EXCLUDE_LOCAL=0

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --target)
      if [ $# -lt 2 ] || [[ "${2:-}" == -* ]]; then
        echo "ERROR: --target 缺少取值（可选 claude|agy|codex|all）" >&2
        exit 2
      fi
      MODE="$2"
      shift 2
      ;;
    --force)
      FORCE=1
      shift
      ;;
    --exclude-local)
      EXCLUDE_LOCAL=1
      shift
      ;;
    -*)
      echo "ERROR: 未知参数: $1" >&2
      usage
      exit 2
      ;;
    *)
      if [ -n "${TARGET_PROJ}" ]; then
        echo "ERROR: 多余的位置参数: $1" >&2
        usage
        exit 2
      fi
      TARGET_PROJ="$1"
      shift
      ;;
  esac
done

if [ -z "${TARGET_PROJ}" ]; then
  usage
  exit 2
fi

case "${MODE}" in
  claude|agy|codex|all) ;;
  *)
    echo "ERROR: 不支持的 --target 值: ${MODE}（可选 claude|agy|codex|all）" >&2
    exit 2
    ;;
esac

SKILL_SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
if [ ! -f "${SKILL_SRC}/SKILL.md" ]; then
  echo "ERROR: 未找到 SKILL.md: ${SKILL_SRC}" >&2
  exit 1
fi

mkdir -p "${TARGET_PROJ}"
TARGET_PROJ="$(cd "${TARGET_PROJ}" && pwd -P)"

# 发布清单：只安装 skill 运行所需文件，绝不连带复制 .git、日志、测试、缓存或其他临时文件
MANIFEST_GLOBS=("SKILL.md" "README.md" "references/*.md" "scripts/*.py" "scripts/*.sh")

real_path() {
  python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

add_local_exclude() {
  local dest_abs="$1"
  if git -C "${TARGET_PROJ}" rev-parse --git-dir >/dev/null 2>&1; then
    local git_top exclude_file rel_path
    git_top="$(git -C "${TARGET_PROJ}" rev-parse --show-toplevel)"
    git_top="$(real_path "${git_top}")"
    local dest_real
    dest_real="$(real_path "${dest_abs}")"
    rel_path="$(python3 -c 'import os, sys; p=os.path.relpath(sys.argv[1], sys.argv[2]); print(p.replace(os.sep, "/") + "/")' "${dest_real}" "${git_top}")"
    if [[ "${rel_path}" == ../* ]]; then
      return 0
    fi
    # 以 / 锚定到仓库根，并转义 gitignore 元字符，避免路径被当作通配模式
    rel_path="/$(printf '%s' "${rel_path}" | sed 's/[][*?!#\\]/\\&/g')"
    exclude_file="$(git -C "${TARGET_PROJ}" rev-parse --path-format=absolute --git-path info/exclude)"
    mkdir -p "$(dirname "${exclude_file}")"
    touch "${exclude_file}"
    if ! grep -qxF "${rel_path}" "${exclude_file}"; then
      printf "\n%s\n" "${rel_path}" >> "${exclude_file}"
      echo "EXCLUDED (local): ${rel_path} -> ${exclude_file}"
    fi
  fi
}

# 安装状态放在脚本级，确保 set -e 出错退出或收到信号时 EXIT trap 也能回滚与清锁
# （函数级 RETURN trap 在 errexit/信号退出时不会执行）
CUR_DEST=""
CUR_LOCK=""
CUR_TMP=""
CUR_BACKUP=""
CUR_PUBLISHED=0

cleanup_install() {
  local rc=$?
  if [ -n "${CUR_TMP}" ] && [ -d "${CUR_TMP}" ]; then
    rm -rf "${CUR_TMP}"
  fi
  if [ -n "${CUR_BACKUP}" ] && [ -d "${CUR_BACKUP}" ]; then
    if [ "${CUR_PUBLISHED}" -eq 1 ]; then
      rm -rf "${CUR_BACKUP}"
    elif [ ! -e "${CUR_DEST}" ]; then
      mv "${CUR_BACKUP}" "${CUR_DEST}" && echo "ROLLBACK: 已恢复旧版 ${CUR_DEST}" >&2
    else
      echo "WARN: 新旧目录同时存在，旧版保留在 ${CUR_BACKUP}，请人工核对" >&2
    fi
  fi
  if [ -n "${CUR_LOCK}" ]; then
    rmdir "${CUR_LOCK}" 2>/dev/null || true
  fi
  CUR_DEST=""; CUR_LOCK=""; CUR_TMP=""; CUR_BACKUP=""; CUR_PUBLISHED=0
  return "${rc}"
}
trap cleanup_install EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

install_one() {
  local dest="$1"
  local src_real dest_real
  src_real="$(real_path "${SKILL_SRC}")"
  dest_real="$(real_path "${dest}")"

  if [ "${src_real}" = "${dest_real}" ] || [[ "${dest_real}" == "${src_real}"/* ]] || [[ "${src_real}" == "${dest_real}"/* ]]; then
    echo "ERROR: 目标目录与源目录相同或互相包含，拒绝操作以防删毁源包: ${dest_real}" >&2
    exit 1
  fi

  if [ -d "${dest}" ] && [ "${FORCE}" -ne 1 ]; then
    echo "SKIP: 已存在 ${dest}（如需覆盖升级请加 --force）"
    if [ "${EXCLUDE_LOCAL}" -eq 1 ]; then
      add_local_exclude "${dest}"
    fi
    return 0
  fi

  local parent_dir
  parent_dir="$(dirname "${dest}")"
  # 防符号链接把安装写操作带出目标项目（如 .claude 被链接到其他目录）；在创建任何目录之前检查
  local parent_real
  parent_real="$(real_path "${parent_dir}")"
  if [[ "${parent_real}" != "${TARGET_PROJ}"/* ]]; then
    echo "ERROR: 安装目录解析后位于目标项目之外（${parent_real}），可能经符号链接跳出，拒绝写入。" >&2
    exit 1
  fi
  mkdir -p "${parent_dir}"

  # 目录级轻量锁，防止同一目标并发 --force 竞争；取得锁后立即登记，由 EXIT trap 负责释放
  if ! mkdir "${dest}.install.lock" 2>/dev/null; then
    echo "ERROR: 另一安装进程正在操作 ${dest}（锁目录存在: ${dest}.install.lock；确认无安装进程后可手动删除）" >&2
    exit 1
  fi
  CUR_DEST="${dest}"
  CUR_LOCK="${dest}.install.lock"

  CUR_TMP="$(mktemp -d "${parent_dir}/.dev-org.install.XXXXXX")"
  local pattern rel copied=0
  for pattern in "${MANIFEST_GLOBS[@]}"; do
    for rel in $(cd "${SKILL_SRC}" && compgen -G "${pattern}" || true); do
      if [ -L "${SKILL_SRC}/${rel}" ] || [ ! -f "${SKILL_SRC}/${rel}" ]; then
        echo "ERROR: 清单文件不是普通文件（可能是符号链接）: ${rel}" >&2
        exit 1
      fi
      mkdir -p "${CUR_TMP}/$(dirname "${rel}")"
      cp -p "${SKILL_SRC}/${rel}" "${CUR_TMP}/${rel}"
      copied=$((copied + 1))
    done
  done
  if [ ! -f "${CUR_TMP}/SKILL.md" ] || [ "${copied}" -lt 2 ]; then
    echo "ERROR: 发布清单不完整（仅复制 ${copied} 个文件）" >&2
    exit 1
  fi
  chmod +x "${CUR_TMP}"/scripts/*.py "${CUR_TMP}"/scripts/*.sh 2>/dev/null || true

  if [ -d "${dest}" ]; then
    CUR_BACKUP="$(mktemp -d "${parent_dir}/.dev-org.bak.XXXXXX")"
    rmdir "${CUR_BACKUP}"
    mv "${dest}" "${CUR_BACKUP}"
  fi
  mv "${CUR_TMP}" "${dest}"
  CUR_TMP=""
  CUR_PUBLISHED=1
  cleanup_install
  echo "INSTALLED: ${dest}"

  if [ "${EXCLUDE_LOCAL}" -eq 1 ]; then
    add_local_exclude "${dest}"
  fi
}

case "${MODE}" in
  claude)
    install_one "${TARGET_PROJ}/.claude/skills/dev-org"
    ;;
  agy|codex)
    install_one "${TARGET_PROJ}/.agents/skills/dev-org"
    ;;
  all)
    install_one "${TARGET_PROJ}/.claude/skills/dev-org"
    install_one "${TARGET_PROJ}/.agents/skills/dev-org"
    ;;
esac

if [ "${EXCLUDE_LOCAL}" -ne 1 ] && git -C "${TARGET_PROJ}" rev-parse --git-dir >/dev/null 2>&1; then
  echo "提示：若不想把 skill 提交到仓库，请加 --exclude-local，或先提交该目录，以免未跟踪文件导致 worktree.sh init 拦截。"
fi
echo "完成：重开会话即可加载完整的 dev-org skill 包。"
