#!/usr/bin/env bash
# GEO-Platform 一键启动脚本（macOS / Linux）
#
# 功能：
#   1. 环境检查与自动初始化（uv 虚拟环境、后端依赖、前端依赖、构建产物）
#   2. 同终端同时启动前后端，关闭终端/中断时统一清理所有子进程
#
# 用法：
#   ./start.sh              # 默认 dev 模式（后端 --reload，前端 vite dev）
#   ./start.sh --build      # 先构建再启动（前端用 vite preview 跑静态产物）

set -euo pipefail

# ---------------------------------------------------------------------------
# 基本变量
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$SCRIPT_DIR"
BACKEND_DIR="$PROJECT_ROOT/backend"
FRONTEND_DIR="$PROJECT_ROOT/frontend"
BACKEND_VENV="$BACKEND_DIR/.venv"

# 后端服务参数
BACKEND_HOST="${BACKEND_HOST:-0.0.0.0}"
BACKEND_PORT="${BACKEND_PORT:-8000}"
BACKEND_MODULE="app.main:app"

# 前端服务参数
FRONTEND_PORT="${FRONTEND_PORT:-5173}"

# 模式：dev=开发服务器；build=先构建前端再 preview 静态产物
MODE="dev"
if [[ "${1:-}" == "--build" ]]; then
  MODE="build"
fi

# 颜色输出
if [[ -t 1 ]]; then
  C_RESET=$'\033[0m'
  C_GREEN=$'\033[32m'
  C_YELLOW=$'\033[33m'
  C_RED=$'\033[31m'
  C_CYAN=$'\033[36m'
  C_BOLD=$'\033[1m'
else
  C_RESET=""; C_GREEN=""; C_YELLOW=""; C_RED=""; C_CYAN=""; C_BOLD=""
fi

log()  { printf '%s\n' "${C_CYAN}[$(date +%H:%M:%S)]${C_RESET} $*"; }
ok()   { printf '%s\n' "${C_GREEN}✅ $*${C_RESET}"; }
warn() { printf '%s\n' "${C_YELLOW}⚠️  $*${C_RESET}"; }
err()  { printf '%s\n' "${C_RED}❌ $*${C_RESET} >&2"; }

# 子进程 PID 收集
BACKEND_PID=""
FRONTEND_PID=""

# ---------------------------------------------------------------------------
# 清理函数：退出时杀掉所有子进程
# ---------------------------------------------------------------------------
cleanup() {
  log "正在停止所有服务..."
  for pid in $FRONTEND_PID $BACKEND_PID; do
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      # 先发 TERM，再发 KILL（照顾 vite/uvicorn 的优雅退出）
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      kill -9 "$pid" 2>/dev/null || true
    fi
  done
  # 兜底：杀掉可能遗留的子进程组
  if [[ -n "${CHILD_PGID:-}" ]] && kill -0 "$CHILD_PGID" 2>/dev/null; then
    kill -- "-$CHILD_PGID" 2>/dev/null || true
    sleep 0.3
    kill -9 -- "-$CHILD_PGID" 2>/dev/null || true
  fi
  ok "已停止全部服务。"
}
trap cleanup EXIT INT TERM

# ---------------------------------------------------------------------------
# 命令存在性检查
# ---------------------------------------------------------------------------
require_cmd() {
  local cmd="$1"
  if ! command -v "$cmd" >/dev/null 2>&1; then
    err "未找到命令：${cmd}，请先安装后再运行本脚本。"
    exit 1
  fi
}

require_cmd uv
require_cmd npm
require_cmd node

# ---------------------------------------------------------------------------
# 1. 后端环境检查与初始化
# ---------------------------------------------------------------------------
log "========== 后端环境检查 =========="

# 1.1 虚拟环境
if [[ -d "$BACKEND_VENV" && -x "$BACKEND_VENV/bin/python" ]]; then
  ok "后端虚拟环境已存在：${BACKEND_VENV}"
else
  warn "后端虚拟环境不存在，使用 'uv venv' 创建..."
  (cd "$BACKEND_DIR" && uv venv)
  if [[ ! -x "$BACKEND_VENV/bin/python" ]]; then
    err "虚拟环境创建失败。"
    exit 1
  fi
  ok "虚拟环境创建完成。"
fi

# 1.2 依赖检查（用关键包 fastapi 是否可导入判断）
NEED_INSTALL=0
if ! "$BACKEND_VENV/bin/python" -c "import fastapi, uvicorn, sqlalchemy, httpx" >/dev/null 2>&1; then
  NEED_INSTALL=1
fi

if [[ $NEED_INSTALL -eq 1 ]]; then
  warn "后端依赖未完整安装，开始安装..."
  if [[ -f "$BACKEND_DIR/requirements.txt" ]]; then
    (cd "$BACKEND_DIR" && uv pip install -r requirements.txt)
    if [[ -f "$BACKEND_DIR/requirements-dev.txt" ]]; then
      (cd "$BACKEND_DIR" && uv pip install -r requirements-dev.txt)
    fi
  else
    err "未找到 backend/requirements.txt，无法安装依赖。"
    exit 1
  fi
  ok "后端依赖安装完成。"
else
  ok "后端依赖已安装。"
fi

# 1.3 .env 检查（后端从 backend/.env 读取配置）
if [[ ! -f "$BACKEND_DIR/.env" ]]; then
  warn "backend/.env 不存在。如果需要本地配置，请参考 .env.example 创建。"
else
  ok "backend/.env 已存在。"
fi

# ---------------------------------------------------------------------------
# 2. 前端环境检查与初始化
# ---------------------------------------------------------------------------
log "========== 前端环境检查 =========="

if [[ ! -f "$FRONTEND_DIR/package.json" ]]; then
  err "未找到 frontend/package.json，请确认前端目录结构。"
  exit 1
fi

# 2.1 node_modules
if [[ -d "$FRONTEND_DIR/node_modules" ]]; then
  ok "前端依赖已安装：${FRONTEND_DIR}/node_modules"
else
  warn "前端 node_modules 不存在，运行 'npm install'..."
  (cd "$FRONTEND_DIR" && npm install)
  ok "前端依赖安装完成。"
fi

# 2.2 构建产物（仅 --build 模式需要）
if [[ "$MODE" == "build" ]]; then
  if [[ -d "$FRONTEND_DIR/dist" ]]; then
    ok "前端构建产物已存在：${FRONTEND_DIR}/dist"
  else
    warn "前端未构建，运行 'npm run build'..."
    (cd "$FRONTEND_DIR" && npm run build)
    ok "前端构建完成。"
  fi
fi

# ---------------------------------------------------------------------------
# 3. 启动服务
# ---------------------------------------------------------------------------
ok "环境检查通过，准备启动服务（模式：${MODE}）。"

# 把自身放进新进程组，便于退出时统一清理子进程组
CHILD_PGID=$$
log "服务进程组 PGID=$CHILD_PGID"

# 3.1 启动后端
log "🚀 启动后端 (uvicorn $BACKEND_MODULE)  http://localhost:$BACKEND_PORT ..."
(
  cd "$BACKEND_DIR"
  exec "$BACKEND_VENV/bin/python" -m uvicorn "$BACKEND_MODULE" \
    --reload --host "$BACKEND_HOST" --port "$BACKEND_PORT"
) &
BACKEND_PID=$!
ok "后端 PID=$BACKEND_PID"

# 3.2 启动前端
if [[ "$MODE" == "build" ]]; then
  log "🚀 启动前端 (vite preview)  http://localhost:$FRONTEND_PORT ..."
  ( cd "$FRONTEND_DIR" && exec npm run preview -- --port "$FRONTEND_PORT" ) &
  FRONTEND_PID=$!
else
  log "🚀 启动前端 (vite)  http://localhost:$FRONTEND_PORT ..."
  ( cd "$FRONTEND_DIR" && exec npm run dev -- --port "$FRONTEND_PORT" ) &
  FRONTEND_PID=$!
fi
ok "前端 PID=$FRONTEND_PID"

# ---------------------------------------------------------------------------
# 4. 等待子进程（关闭终端 / Ctrl-C 时 trap 会触发 cleanup）
# ---------------------------------------------------------------------------
log "服务已启动，按 Ctrl-C 或关闭终端停止全部服务。"
log "  后端: http://localhost:$BACKEND_PORT"
log "  前端: http://localhost:$FRONTEND_PORT"
echo ""

wait
