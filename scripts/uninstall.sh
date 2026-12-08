#!/usr/bin/env bash
# mini-ai-nas 解除安裝。每一步先印說明、問 y/N；使用者的照片與資料預設不刪。
set -u

APP_ROOT="${NAS_APP_ROOT:-$HOME/.local/lib/mini-ai-nas}"
DATA_DIR="${NAS_DATA_DIR:-$HOME/.local/share/mini-ai-nas}"
CONFIG_DIR="$HOME/.config/mini-ai-nas"
UNIT_DST="${NAS_UNIT_DST:-/etc/systemd/system/mini-ai-nas.service}"

ask() {
  # 第二個參數 default：y 或 n（預設 n，使用者資料一律 n）
  local default="${2:-n}" reply="" prompt="[Y/n]"
  [ "$default" = n ] && prompt="[y/N]"
  printf '\n%s\n' "$1"
  read -r -p "要執行嗎？$prompt " reply || true
  if [ -z "$reply" ]; then reply="$default"; fi
  case "$reply" in y|Y|yes|YES) return 0 ;; *) echo "略過。"; return 1 ;; esac
}

if ask "[服務] 停止並停用 mini-ai-nas，刪除 $UNIT_DST，daemon-reload，reset-failed（需要 sudo）。" n; then
  sudo systemctl disable --now mini-ai-nas
  sudo rm -f "$UNIT_DST"
  sudo systemctl daemon-reload
  sudo systemctl reset-failed mini-ai-nas 2>/dev/null || true
fi

if ask "[程式與 venv] 刪除 $APP_ROOT（含 app、app.new、app.old、venv）。" n; then
  rm -rf "$APP_ROOT"
fi

if ask "[狀態資料] 刪除 $DATA_DIR（索引、縮圖、模型、hf/torch 快取、Open Images 中繼資料、*.corrupt-*）。" n; then
  rm -rf "$DATA_DIR"
fi

if ask "[設定] 刪除 $CONFIG_DIR（config.env）。" n; then
  rm -rf "$CONFIG_DIR"
fi

echo
echo "以下是你自己的照片與資料，預設不刪，逐項詢問。"
for item in "$HOME/nas/photos" "$HOME/nas/demo-photos" "$HOME/nas/credits.csv"; do
  if [ -e "$item" ]; then
    if ask "[使用者資料] 刪除 $item ？（預設不刪）" n; then
      rm -rf "$item"
    fi
  fi
done

echo
echo "不會處理：開發用 venv ~/.venvs/mini-ai-nas-dev（手動 rm -rf）、~/.local/bin/uv、~/.local/bin/node。"
echo "還留著的項目："
for item in "$UNIT_DST" "$APP_ROOT" "$DATA_DIR" "$CONFIG_DIR" "$HOME/nas/photos" "$HOME/nas/demo-photos" "$HOME/nas/credits.csv" "$HOME/.venvs/mini-ai-nas-dev"; do
  [ -e "$item" ] && echo "  $item"
done
echo "確認單元已不存在："
systemctl list-unit-files mini-ai-nas.service --no-pager 2>/dev/null || true
