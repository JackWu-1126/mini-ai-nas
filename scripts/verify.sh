#!/usr/bin/env bash
# 專案的驗證入口。只有最後印出 PASS 才算通過。
# 平行的 worktree 會同時跑這支腳本：建置輸出請放在專案內或用 mktemp，不要用固定的共用路徑。
#
# 一律在 WSL（Linux）裡跑：從 Windows 的 Git Bash 執行時，會自動轉到 WSL 跑同一支腳本。
# check-verify.sh 要直接在 WSL 裡跑，暫存副本才會落在 Linux 的 /tmp（從 Git Bash 執行）：
#   MSYS_NO_PATHCONV=1 wsl.exe --cd "$(cygpath -w "$PWD")" -e bash -c 'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"; bash scripts/check-verify.sh'
# Windows 建的 git worktree，WSL 的 git 讀不懂它的 .git 檔（裡面是 Windows 路徑），check-verify.sh 會印
# "not a git repository"。驗分支時改在 WSL 裡 clone 再跑：
#   git clone -b <branch> "/mnt/c/Users/owner/Desktop/Jack研究室/mini-ai-nas" "$(mktemp -d)" 後在該目錄跑 check-verify.sh
set -u
cd "$(dirname "$0")/.."

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*)
    WIN_ROOT="$(cygpath -w "$PWD")"
    export WSLENV="VERIFY_SOURCE_ROOT/p:NAS_DEV_VENV${WSLENV:+:$WSLENV}"
    MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' \
      exec wsl.exe --cd "$WIN_ROOT" -e bash scripts/verify.sh "$@"
    ;;
esac

# Non-login shell under wsl.exe: do not rely on ~/.profile for PATH.
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"

DEV_VENV="${NAS_DEV_VENV:-$HOME/.venvs/mini-ai-nas-dev}"
DEV_PY="$DEV_VENV/bin/python"
if [ ! -x "$DEV_PY" ]; then
  echo "FAIL: dev venv not found at $DEV_VENV"
  echo "  create it: uv venv $DEV_VENV --python 3.12 && uv pip install --python $DEV_PY -r requirements.txt"
  exit 1
fi

# 每項一行，格式：名稱|指令。
# ---- backend checks (T1a, then T1b) ----
BACKEND_CHECKS=(
  "python unit tests|$DEV_PY -m unittest discover -s tests -t . -v"
)
# ---- end backend checks ----

# ---- frontend checks (T2 owns this block) ----
FRONTEND_CHECKS=(
  "frontend npm ci|h=\$(sha256sum web/package-lock.json | cut -d' ' -f1); if [ -d web/node_modules ] && [ \"\$(cat web/node_modules/.lock-sha 2>/dev/null)\" = \"\$h\" ]; then echo 'package-lock.json unchanged, skip npm ci'; else npm --prefix web ci --prefer-offline --no-audit --no-fund && echo \"\$h\" > web/node_modules/.lock-sha; fi"
  "frontend typecheck|npm --prefix web run typecheck"
  "frontend vitest|npm --prefix web test -- --run"
  "frontend build|npm --prefix web run build"
)
# ---- end frontend checks ----

if [ "${#FRONTEND_CHECKS[@]}" -gt 0 ]; then
  for tool in node npm; do
    command -v "$tool" >/dev/null 2>&1 || { echo "FAIL: node/npm not found in ~/.local/bin"; exit 1; }
  done
fi

CHECKS=("${BACKEND_CHECKS[@]}" "${FRONTEND_CHECKS[@]}")

if [ "${#CHECKS[@]}" -eq 0 ]; then
  echo "FAIL: no checks configured, edit CHECKS in scripts/verify.sh"
  exit 1
fi

for check in "${CHECKS[@]}"; do
  name="${check%%|*}"
  command="${check#*|}"
  echo "== $name"
  if ! bash -c "$command"; then
    echo "FAIL: $name"
    exit 1
  fi
done

echo "PASS"
