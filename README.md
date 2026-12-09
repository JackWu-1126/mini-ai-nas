# mini-ai-nas

在 Linux（WSL Ubuntu 24.04）上跑一個背景服務：監看照片資料夾，用支援中文的 CLIP 在本機建索引，網頁上用一句中文找照片。展示「裝置端 Linux 服務＋本機 AI 推論＋網頁介面」。照片、索引和模型都只留在本機，服務執行期間不連任何外部網路。

## 架構

- 一個 Python 行程（FastAPI＋uvicorn，只綁 `127.0.0.1:18650`）：背景執行緒每秒輪詢照片資料夾，以檔案內容 SHA-256 判斷要不要重算向量。
- 模型：`OFA-Sys/chinese-clip-vit-base-patch16`（透過 transformers 載入），照片與搜尋文字轉成 512 維向量；SQLite 存路徑、雜湊與向量，記憶體裡用 numpy 暴力內積搜尋。
- 前端：React＋Vite＋TypeScript，build 成靜態檔由同一個服務提供。
- 部署：systemd 系統服務，以一般使用者（`User=`）執行；`IPAddressDeny=any` 加 `IPAddressAllow=localhost` 在系統層擋掉對外連線。

## 安裝

需求：WSL Ubuntu 24.04、`~/.local/bin` 裡有 `uv`、`node`、`npm`。安裝會下載約 3.5～4.5 GB（torch 與 CUDA 函式庫約 2～3 GB、模型 753 MB、其他數百 MB），並用 sudo 安裝 systemd 服務。

```
bash scripts/install.sh
```

每一步都會先說明、再問 y/N：建 venv（uv）、安裝套件、下載模型、下載範例圖庫（先 `--plan` 再 `--yes`）、部署程式碼、寫設定檔、安裝並啟用服務。

只重新部署程式碼（改了程式之後）：

```
bash scripts/install.sh --deploy-only
```

服務跑的是部署到 Linux 檔案系統的副本，只包含已 commit 的內容（`git archive HEAD`），前端在部署目錄裡建置。測試部署流程又不想動到正式部署時：`NAS_APP_ROOT="$(mktemp -d)" bash scripts/install.sh --deploy-only`（此模式不碰 systemd、不寫 config.env）。

## 展示步驟

1. **保持一個 WSL 視窗開著**。關掉所有 WSL 視窗後約 20 秒 WSL 會關機，服務跟著停。
2. 確認服務在跑：`systemctl status mini-ai-nas`，日誌：`journalctl -u mini-ai-nas`。
3. 在 Windows 瀏覽器開 `http://localhost:18650`。
4. 在搜尋框輸入中文，例如「海邊」、「雪山」、「貓」。
5. 把新照片複製進照片資料夾，約幾秒後會自動被索引並可搜尋。

WSL 啟動時 systemd 會自動啟動服務。

不裝 systemd 服務、直接在 WSL 前景啟動（開發或臨時展示用，需要先有開發 venv、模型和已 build 的 `web/dist`）：

```
HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HOME=~/.local/share/mini-ai-nas/hf \
  ~/.venvs/mini-ai-nas-dev/bin/python -m nas
```

## 資料位置

| 東西 | 位置 | 設定 |
|---|---|---|
| 照片資料夾 | `~/nas/photos` | `NAS_PHOTO_DIR` |
| 示範用照片 | `~/nas/demo-photos` | 腳本參數 |
| 出處清單 | `~/nas/credits.csv` | `NAS_CREDITS_FILE` |
| 服務狀態根目錄 | `~/.local/share/mini-ai-nas/` | `NAS_DATA_DIR` |
| 索引 | `<DATA>/index.sqlite3` | — |
| 縮圖快取 | `<DATA>/thumbs/` | — |
| 模型（專案專屬） | `<DATA>/models/chinese-clip-vit-base-patch16/`，快取 `<DATA>/hf`、`<DATA>/torch` | `NAS_MODEL_DIR` |
| Open Images 中繼資料 | `<DATA>/openimages-meta/` | — |
| 程式碼與 venv | `~/.local/lib/mini-ai-nas/app`、`.../venv` | `NAS_APP_ROOT` |
| 開發用 venv | `~/.venvs/mini-ai-nas-dev` | `NAS_DEV_VENV` |
| 設定檔 | `~/.config/mini-ai-nas/config.env` | — |
| 日誌 | `journalctl -u mini-ai-nas` | — |

其他設定項（`config.env`）：`NAS_PORT`（預設 18650，監聽位址固定 127.0.0.1）、`NAS_DEVICE`（`auto`／`cpu`／`cuda`）、`NAS_LOW_SCORE_THRESHOLD`、`NAS_MAX_FILE_MB`、`NAS_MAX_PIXELS`、`NAS_POLL_SECONDS`。

## 實測數字

2026-12-09 在 i5-13600KF、RTX 3070 8 GB、WSL Ubuntu 24.04 上用 300 張範例照片實測：

| 項目 | 結果 |
|---|---|
| 從零建索引 300 張（GPU） | 模型載入 3.7 秒＋索引 6.6 秒，共 10.3 秒 |
| 從零建索引 300 張（CPU，`NAS_DEVICE=cpu`） | 模型載入 3.2 秒＋索引 29.1 秒，共 32.3 秒 |
| 重啟後 | 300 張全部沿用既有向量，重算 0 張 |
| 新照片放進資料夾到可搜尋 | 2.0 秒 |
| 刪除照片到從索引消失 | 1.0 秒 |
| 搜尋延遲 | 約 6～15 毫秒（第一次約 130 毫秒） |
| 中文搜尋品質 | 海邊、貓、披薩、雪山、夜晚的城市、狗、花、汽車：前 5 名都是 5／5 正確 |
| 低分門檻 `NAS_LOW_SCORE_THRESHOLD` | 預設 0.40：相關查詢第一名 0.419～0.468，明顯無關的（太空人、鍵盤、足球、鋼琴）0.365～0.389 |

## 授權與出處

- **模型**：`OFA-Sys/chinese-clip-vit-base-patch16`。HF 模型卡未標授權，依官方 GitHub repo 推定為 MIT（OFA-Sys/Chinese-CLIP）。這是推定，不是模型卡明文。
- **範例照片**：來自 Open Images（validation 分割），僅使用授權為 CC BY 2.0 的照片。每張照片的作者與來源列在 `~/nas/credits.csv`，網頁搜尋結果會顯示作者；散布或展示時請保留 CC BY 2.0 標示（https://creativecommons.org/licenses/by/2.0/）。

## 開發

跑完整驗證：

```
bash scripts/verify.sh
```

check-verify（破壞測試，很慢）要直接在 WSL 裡跑，暫存副本才會落在 Linux 的 `/tmp`；從 Git Bash 執行：

```
MSYS_NO_PATHCONV=1 wsl.exe --cd "$(cygpath -w "$PWD")" -e bash -c 'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"; bash scripts/check-verify.sh'
```

開發 venv：`uv venv ~/.venvs/mini-ai-nas-dev --python 3.12 && uv pip install --python ~/.venvs/mini-ai-nas-dev/bin/python -r requirements.txt`。測試不下載模型、不連網。

## 解除安裝

```
bash scripts/uninstall.sh
```

每步先說明再問：停用並刪除服務（`disable --now`、刪單元檔、`daemon-reload`、`reset-failed`）、刪程式與 venv、刪狀態資料、刪 `~/.config/mini-ai-nas/`。你的照片、示範照片、出處清單預設不刪，逐項詢問。

不會處理的項目（需要時手動刪）：開發用 venv `rm -rf ~/.venvs/mini-ai-nas-dev`，以及 `~/.local/bin/uv`、`~/.local/bin/node`。
