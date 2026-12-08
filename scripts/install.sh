#!/usr/bin/env bash
# mini-ai-nas 安裝腳本。每一步先印說明、問 y/N 再做。
# 用法：
#   bash scripts/install.sh               完整安裝
#   bash scripts/install.sh --deploy-only 只做「部署程式碼」一步
# 環境變數 NAS_APP_ROOT：部署根目錄，預設 ~/.local/lib/mini-ai-nas。
#   不是預設值時只部署程式碼，不碰 systemd、不寫 config.env。
set -euo pipefail

export PATH="$HOME/.local/bin:$PATH:/usr/local/bin:/usr/bin:/bin"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_ROOT="$HOME/.local/lib/mini-ai-nas"
NAS_APP_ROOT="${NAS_APP_ROOT:-$DEFAULT_ROOT}"
# 正規化後才和預設值比較（去掉結尾的 /、解析 . 和 ..、符號連結）
DEFAULT_ROOT="$(realpath -m -- "$DEFAULT_ROOT")"
NAS_APP_ROOT="$(realpath -m -- "$NAS_APP_ROOT")"
DATA_DIR="${NAS_DATA_DIR:-$HOME/.local/share/mini-ai-nas}"
PHOTO_DIR="${NAS_PHOTO_DIR:-$HOME/nas/photos}"
DEMO_DIR="${NAS_DEMO_DIR:-$HOME/nas/demo-photos}"
CREDITS_FILE="${NAS_CREDITS_FILE:-$HOME/nas/credits.csv}"
MODEL_DIR="${NAS_MODEL_DIR:-$DATA_DIR/models/chinese-clip-vit-base-patch16}"
CONFIG_DIR="$HOME/.config/mini-ai-nas"
UNIT_DST="${NAS_UNIT_DST:-/etc/systemd/system/mini-ai-nas.service}"
VENV="$NAS_APP_ROOT/venv"
APP="$NAS_APP_ROOT/app"

DEPLOY_ONLY=0
for arg in "$@"; do
  case "$arg" in
    --deploy-only) DEPLOY_ONLY=1 ;;
    -h|--help) sed -n '2,7p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "未知參數：$arg" >&2; exit 2 ;;
  esac
done

FULL=1
if [ "$DEPLOY_ONLY" -eq 1 ] || [ "$NAS_APP_ROOT" != "$DEFAULT_ROOT" ]; then
  FULL=0
fi

ask() {
  # ask "說明" ：印說明，問 y/N，預設 N
  printf '\n%s\n' "$1"
  local reply=""
  read -r -p "要執行嗎？[y/N] " reply || true
  case "$reply" in y|Y|yes|YES) return 0 ;; *) echo "略過。"; return 1 ;; esac
}

fail() { echo "FAIL: $*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || fail "不可以用 root 執行（服務會變成 User=root）；請用一般使用者執行，需要時腳本會自己呼叫 sudo"

echo "部署目標：$NAS_APP_ROOT"
if [ "$NAS_APP_ROOT" != "$DEFAULT_ROOT" ]; then
  echo "模式：NAS_APP_ROOT 不是預設值，只部署程式碼（不碰 systemd、不寫 config.env）"
elif [ "$DEPLOY_ONLY" -eq 1 ]; then
  echo "模式：只部署程式碼（不寫 config.env；若服務已安裝，結束前會問是否重啟）"
fi

# ---- 步驟：建 venv ----
step_venv() {
  ask "[建立 Python 環境] 用 uv 在 $VENV 建立 Python 3.12 虛擬環境（不需要 apt 套件）。" || return 0
  command -v uv >/dev/null 2>&1 || fail "找不到 uv（預期在 ~/.local/bin/uv）"
  mkdir -p "$NAS_APP_ROOT"
  uv venv "$VENV" --python 3.12
}

# ---- 步驟：安裝套件 ----
step_packages() {
  ask "[安裝套件] 依 requirements-ml.txt 安裝 fastapi、torch、transformers 等到 $VENV。
會下載約 2～4 GB（torch 附帶 CUDA 函式庫），需要網路。" || return 0
  [ -x "$VENV/bin/python" ] || fail "找不到 $VENV，請先執行「建立 Python 環境」"
  uv pip install --python "$VENV/bin/python" -r "$REPO/requirements-ml.txt"
}

# ---- 步驟：下載模型 ----
step_model() {
  ask "[下載模型] 下載 OFA-Sys/chinese-clip-vit-base-patch16（固定 revision，約 753 MB）到 $MODEL_DIR。
只在安裝時連網；服務執行期間不連網。" || return 0
  [ -x "$VENV/bin/python" ] || fail "找不到 $VENV，請先執行「建立 Python 環境」"
  (
    cd "$REPO"
    NAS_DATA_DIR="$DATA_DIR" NAS_MODEL_DIR="$MODEL_DIR" \
      HF_HOME="$DATA_DIR/hf" TORCH_HOME="$DATA_DIR/torch" \
      "$VENV/bin/python" -m nas.tools.fetch_model
  )
}

# ---- 步驟：下載範例圖庫 ----
step_samples() {
  ask "[範例圖庫：先看計畫] 下載 Open Images 中繼資料（約 44 MB）並印出各類可用張數與預估下載量，還不下載照片。" || return 0
  local py="$VENV/bin/python"
  [ -x "$py" ] || py="$(command -v python3)"
  local args=(--photo-dir "$PHOTO_DIR" --demo-dir "$DEMO_DIR" --credits "$CREDITS_FILE" --meta-dir "$DATA_DIR/openimages-meta")
  ( cd "$REPO" && "$py" scripts/fetch_sample_photos.py --plan "${args[@]}" ) \
    || fail "範例圖庫計畫失敗（某類張數不足或下載錯誤），不降低標準，請回報"
  if ask "[範例圖庫：下載照片] 依上面的計畫下載約 300 張照片（約 50～80 MB，CC BY 2.0）到 $PHOTO_DIR 和 $DEMO_DIR，並寫出處清單 $CREDITS_FILE。"; then
    ( cd "$REPO" && "$py" scripts/fetch_sample_photos.py --yes "${args[@]}" )
  fi
}

# ---- 步驟：部署程式碼 ----
step_deploy() {
  ask "[部署程式碼] 把目前 git HEAD 解開到 $APP（不是 /mnt/c 上的工作目錄），
在裡面執行 npm ci 與 npm run build 產生 web/dist；檢查通過才替換現有的 app。
注意：只會部署已 commit 的內容（git archive HEAD）。" || return 0
  command -v node >/dev/null 2>&1 && command -v npm >/dev/null 2>&1 \
    || fail "找不到 node/npm（預期在 ~/.local/bin）"
  mkdir -p "$NAS_APP_ROOT"
  local stage="$NAS_APP_ROOT/app.new"
  rm -rf "$stage"
  mkdir -p "$stage"
  git -C "$REPO" archive HEAD | tar -x -C "$stage"
  (
    cd "$stage/web" && npm ci --prefer-offline && npm run build
  ) || { rm -rf "$stage"; fail "前端建置失敗，沒有替換現有的 app"; }
  rm -rf "$stage/web/node_modules"
  if [ ! -f "$stage/web/dist/index.html" ]; then
    rm -rf "$stage"; fail "web/dist/index.html 不存在，沒有替換現有的 app"
  fi
  if ! find "$stage/web/dist/assets" -maxdepth 1 -name '*.js' 2>/dev/null | grep -q .; then
    rm -rf "$stage"; fail "web/dist/assets 沒有 .js 檔，沒有替換現有的 app"
  fi
  rm -rf "$NAS_APP_ROOT/app.old"
  if [ -d "$APP" ]; then mv "$APP" "$NAS_APP_ROOT/app.old"; fi
  mv "$stage" "$APP"
  rm -rf "$NAS_APP_ROOT/app.old"
  echo "已部署：$APP"
  if [ "$NAS_APP_ROOT" = "$DEFAULT_ROOT" ] && [ -f "$UNIT_DST" ]; then
    if ask "[重啟服務] 用 sudo systemctl restart mini-ai-nas 讓新程式生效。"; then
      sudo systemctl restart mini-ai-nas
    fi
  fi
}

# ---- 步驟：寫 config.env ----
step_config() {
  ask "[寫設定檔] 建立 $CONFIG_DIR/config.env（已存在則不覆蓋）。內容只有預設路徑與埠，可日後自行修改。" || return 0
  mkdir -p "$CONFIG_DIR"
  if [ -e "$CONFIG_DIR/config.env" ]; then
    echo "已存在，保留不動：$CONFIG_DIR/config.env"
    return 0
  fi
  cat > "$CONFIG_DIR/config.env" <<CFG
NAS_PHOTO_DIR=$PHOTO_DIR
NAS_DATA_DIR=$DATA_DIR
NAS_CREDITS_FILE=$CREDITS_FILE
NAS_MODEL_DIR=$MODEL_DIR
NAS_PORT=18650
NAS_DEVICE=auto
CFG
  echo "已寫入：$CONFIG_DIR/config.env"
}

# ---- 步驟：安裝並啟用服務 ----
step_service() {
  ask "[安裝並啟用服務] 這會修改 WSL 系統設定，需要 sudo：
  1. 把單元檔寫到 $UNIT_DST（User=$(id -un)，IPAddressDeny=any 只允許 localhost）
  2. sudo systemctl daemon-reload
  3. sudo systemctl enable --now mini-ai-nas" || return 0
  [ -f "$CONFIG_DIR/config.env" ] || fail "找不到 $CONFIG_DIR/config.env，請先執行「寫設定檔」"
  [ -d "$APP" ] || fail "找不到 $APP，請先執行「部署程式碼」"
  local tmp
  tmp="$(mktemp)"
  sed -e "s|@USER@|$(id -un)|g" -e "s|@GROUP@|$(id -gn)|g" -e "s|@HOME@|$HOME|g" \
      -e "s|@DATA@|$DATA_DIR|g" -e "s|@APP@|$APP|g" -e "s|@VENV@|$VENV|g" \
      "$REPO/deploy/mini-ai-nas.service.in" > "$tmp"
  sudo install -m 0644 "$tmp" "$UNIT_DST"
  rm -f "$tmp"
  sudo systemctl daemon-reload
  sudo systemctl enable --now mini-ai-nas
  systemctl status mini-ai-nas --no-pager || true
}

if [ "$DEPLOY_ONLY" -eq 1 ]; then
  step_deploy
elif [ "$FULL" -eq 0 ]; then
  step_deploy
else
  step_venv
  step_packages
  step_model
  step_samples
  step_deploy
  step_config
  step_service
fi
echo
echo "完成。"
