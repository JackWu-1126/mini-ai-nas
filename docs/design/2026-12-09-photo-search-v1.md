# 相片搜尋第一版：文字搜照片＋新照片自動索引 技術設計

規格：docs/specs/2026-12-09-photo-search-v1.md
狀態：已確認（2026-12-09，第 2 輪架構審核後修正，使用者決定不再加審）
修正紀錄：第 2 輪修正 .gitignore 移到 T-V、換內容時舊 blob 標孤兒、每批提交並重建矩陣、Git Bash 呼叫 wsl.exe 的方式、npm ci --prefer-offline 與 check-verify.sh 在 WSL 跑、`NAS_APP_ROOT`、照片資料夾建立與隱藏檔／符號連結測試、schema 版本不符、T1 拆成 T1a／T1b。第 1 輪修正：model_id 換掉時一起清 paths、部署時建置前端、批次內同內容去重、縮圖快取版本、牆上時鐘、壞檔連 -wal/-shm 一起改名、blobs.format、執行緒與鎖、verify.sh 的 PATH 與分段、fetch_model 延遲 import、allow_patterns、解除安裝清理。

## 做法摘要

一個 Python 行程（FastAPI＋uvicorn，只綁 127.0.0.1:18650）同時負責三件事：背景執行緒每秒輪詢掃描照片資料夾，用檔案內容的 SHA-256 判斷要不要重算向量；本機 Chinese-CLIP（`OFA-Sys/chinese-clip-vit-base-patch16`，透過 transformers 載入）把照片和搜尋文字轉成 512 維向量；SQLite 存路徑、雜湊和向量，記憶體裡用 numpy 矩陣做暴力內積搜尋（幾百到幾千張不需要向量資料庫）。React＋Vite＋TypeScript 前端 build 成靜態檔，由同一個服務提供。systemd 系統服務以一般使用者（`User=`）執行，`IPAddressDeny=any` 在系統層擋掉對外連線。範例圖庫由一支只用標準函式庫的腳本從 Open Images validation 分割挑選下載，出處清單以內容雜湊對應作者。

## 2026-12-09 已實測的環境事實

| 項目 | 結果 | 影響 |
|---|---|---|
| WSL 發行版、Python | Ubuntu 24.04.4、Python 3.12.3 | 用 3.12 |
| `python3-venv`、`pip` | **沒有安裝**（`ensurepip` 不存在） | 不用 apt：改用已安裝的 `~/.local/bin/uv`（0.11.7）建 venv，不必動系統套件 |
| Node.js | `~/.local/bin/node` v22.22.2、npm 11.16.0 已存在 | 前端建置**不需要另外安裝 Node.js** |
| 網路模式 | `wslinfo --networking-mode` = nat；無 `.wslconfig` | — |
| Windows → WSL localhost | 主要 chat 實測：WSL 用 `python3 -m http.server --bind 127.0.0.1` 起服務，Windows 端 `Invoke-WebRequest http://localhost:<port>` 回 200，`ss -ltn` 只綁 127.0.0.1。架構師另用埠 18650 以 `curl` 重測，`localhost` 和 `127.0.0.1` 都回 200 | 規格未決問題「綁 127.0.0.1 時 Windows 連得到嗎」：**連得到，不用改任何設定**。18650 目前沒人用。瀏覽器實際開啟仍由 AC-7 手動確認 |
| WSL 閒置關機 | 主要 chat 實測：沒有任何 WSL 工作階段時，Ubuntu 在 20 秒內停止（`wsl -l --running` 每 20 秒看一次，看了 4 分鐘），systemd 服務跟著停 | 依使用者決定：README 寫明**展示時保持一個 WSL 視窗開著**；不改 `.wslconfig`。AC-12 的「重新開啟 WSL」就是開一個視窗，服務在該視窗開著期間持續執行 |
| CPU | i5-13600KF | CPU 模式（AC-9）效能參考 |
| systemd、cgroup | systemd 255；cgroup2；核心 `CONFIG_CGROUP_BPF=y` | 可用 `IPAddressDeny=` 在 systemd 層封鎖對外連線（AC-8） |
| 使用者 linger | `Linger=yes` | 不影響本設計（用系統服務） |
| GPU | RTX 3070 8 GB，驅動 610.88（支援 CUDA 13） | PyPI 上 torch 2.15.0 Linux wheel 綁 CUDA 13.2，驅動夠新 |
| 磁碟、記憶體 | `/` 剩 934 GB；RAM 15 GB；20 核 | 下載量不是空間問題 |
| 專案位置 | 在 Windows 檔案系統（WSL 看到的是 `/mnt/c/...`） | venv、模型、執行中的程式不能放 `/mnt/c`（9P 很慢，`import torch` 可能就超過 AC-12 的 60 秒）→ 見「資料位置」 |
| T0 套件安裝 | 主要 chat 實測：`uv pip install` 57 秒；dev venv `~/.venvs/mini-ai-nas-dev` 佔 **5.4 GB**（torch 2.15.0+cu132 和 CUDA 13 套件）。實際版本 fastapi 0.165.2、uvicorn 0.56.0、numpy 2.5.5、pillow 13.0.0、httpx 0.29.0、torch 2.15.0、transformers 5.27.0、huggingface-hub 2.6.0 | 版本釘在 `requirements.txt`、`requirements-ml.txt` |
| T0 GPU | `torch.cuda.is_available()` = True，`RTX 3070` | AC-9 GPU 路徑可驗 |
| T0 模型檔 | revision `36e679e…` 只有 `config.json`、`preprocessor_config.json`、`vocab.txt`、`pytorch_model.bin` 四個在清單內；**沒有** `tokenizer_config.json`、`special_tokens_map.json`、`tokenizer.json` | 清單保留（不存在的檔名不出錯），四個檔就夠離線載入 |
| T0 離線載入 | 用 `unshare -rn`（無網路的命名空間，確認連 huggingface.co 失敗）＋`HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1`：processor（`BertTokenizer`）和 model 都載入成功，0.2 秒；transformers 5.27 能載 `.bin` | 不必降版 |
| T0 **API 變化** | transformers 5.27 的 `get_image_features`／`get_text_features` **回傳 `BaseModelOutputWithPooling`，不是 tensor**；投影後的 512 維向量在 `.pooler_output` | `ClipEmbedder` 要取 `.pooler_output`（是 tensor 時直接用），再做 L2 正規化 |
| T0 速度 | 單張影像推論：GPU 7.1 ms、CPU 105 ms（不含解碼和前處理） | AC-10「300 張 3 分鐘內」在 CPU 也有餘裕 |
| T-V verify 轉送 | 主要 chat 實測：在 `C:\Users\owner\Desktop\Jack研究室\mini-ai-nas` 從 Git Bash 跑 `bash scripts/verify.sh`，轉到 WSL 用 dev venv 跑 unittest，印 PASS；照「`check-verify.sh` 在 WSL 裡跑」的指令跑，WSL 端 `pwd` 是 `/mnt/c/Users/owner/Desktop/Jack研究室/mini-ai-nas`，`git status` 和 Windows 端一致（沒有行尾差異），`PASS: all 1 mutation(s) caught` | 中文路徑沒有編碼問題 |
| T6 實機驗收 | 2026-12-09，300 張 Open Images CC BY 2.0 照片：GPU 從零索引 10.3 秒、CPU 32.3 秒；新照片 2.0 秒可搜、刪除 1.0 秒消失；重啟重算 0 張；搜尋 6～15 ms；海邊／貓／披薩／雪山／夜晚的城市前 5 名皆 5／5。使用者執行 install.sh 裝成 systemd 服務：執行帳號 `owner`、只聽 127.0.0.1:18650、Windows 經 localhost 回 200（`IPAddressDeny` 不影響轉送）；`wsl --shutdown` 後重開，服務 2 秒啟動、約 8 秒模型可用；`systemd-run -p IPAddressDeny=any -p IPAddressAllow=localhost curl https://example.com` 失敗（Could not resolve host），不加限制回 200 | AC-7、8、9、10、11、12、16 手動部分通過；低分門檻依實測改為 0.40 |
| T0 分數 | 純色圖（紅、藍、綠）對顏色詞：對的那格最高（例如「紅色」對紅 0.417、對藍 0.389）；繁體和簡體分數幾乎相同（紅色 0.417／红色 0.401）；「一隻貓」對純色圖約 0.37 | 分數集中在 0.36～0.43，差距小：**低分門檻 0.30 很可能太低**（無關的圖也超過），T6 用真照片調整；繁體查詢初步看不需要繁轉簡 |

## 選定的模型

- `OFA-Sys/chinese-clip-vit-base-patch16`，固定 revision `36e679e65c2a2fead755ae21162091293ad37834`。ViT-B/16 影像編碼器＋RoBERTa-wwm-base 中文文字編碼器，向量 512 維。transformers 內建 `ChineseCLIPModel`／`ChineseCLIPProcessor`，不需要額外套件。
- 只下載 `allow_patterns = ["config.json", "preprocessor_config.json", "tokenizer_config.json", "special_tokens_map.json", "tokenizer.json", "vocab.txt", "pytorch_model.bin"]`（權重 753 MB，其他都是幾 KB 的設定檔）。清單裡 repo 沒有的檔名不會出錯，只是不下載；tokenizer 相關設定檔有就要一起帶，否則離線時 `ChineseCLIPProcessor` 可能用錯預設值（例如 `do_lower_case`、特殊 token）或因為找不到檔案而想連網。同一個 repo 裡的 `clip_cn_vit-b-16.pt`（另一份 753 MB 的原始格式權重）不下載。**T0 要實測離線載入**：只用這份清單下載後，在 `HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1` 且用 `systemd-run -p IPAddressDeny=any -p IPAddressAllow=localhost` 擋住網路的情況下，從 `NAS_MODEL_DIR` 載入 model 和 processor、算一張圖和一句中文的向量；失敗就把缺的檔名補進清單。
- 授權：**HF 模型卡沒有標授權；由官方 GitHub repo `OFA-Sys/Chinese-CLIP` 的 MIT 推定**（GitHub API 2026-12-09 查得），這是推定，不是模型卡明文，列在「需要使用者決定」等使用者確認。README 照實寫「HF 模型卡未標授權，依官方 GitHub repo 推定為 MIT」。
- 沒選：`chinese-clip-vit-large-patch14`（1.6 GB，品質較好但下載多一倍、CPU 慢 3～4 倍；AC-11 base 不過時再換，只改設定和重算向量）；`jina-clip-v2`（CC BY-NC，非商用授權不採用）；多語 `clip-ViT-B-32-multilingual-v1`（要 sentence-transformers，中文品質不如中文專門模型）。

## 要改的地方

| 檔案或模組 | 改什麼 | 對應 AC |
|---|---|---|
| `nas/config.py`（新） | 讀環境變數成 `Settings` dataclass，見「設定項」。監聽位址寫死 `127.0.0.1`，不提供設定 | AC-7、AC-9、AC-22、AC-23 |
| `nas/store.py`（新） | SQLite（WAL）存 `blobs`／`paths`／`meta`；開檔時 `PRAGMA quick_check` 和 schema 版本檢查，壞掉就把 `index.sqlite3` 連同 `-wal`、`-shm` 改名成 `*.corrupt-<時間>` 並重建；`model_id` 不同時在同一個交易清空 `paths` 和 `blobs`；每個執行緒自己的連線 | AC-6、AC-2、AC-18、邊界「索引檔損壞」 |
| `nas/imaging.py`（新） | 檔名過濾（副檔名、隱藏檔、符號連結、`:Zone.Identifier`）、大小和像素上限、用 Pillow 驗證真實格式、EXIF 轉正、產生 320px 縮圖 | AC-3、AC-23 |
| `nas/embedder.py`（新） | `Embedder` 介面；`FakeEmbedder`（測試用，不 import torch，`model_id` 可指定）；`ClipEmbedder`（延遲 import torch／transformers，選裝置，GPU 失敗改 CPU 重試；所有模型呼叫在同一把 `threading.Lock` 內） | AC-8、AC-9、AC-20 |
| `nas/indexer.py`（新） | 掃描與調和（啟動補掃和執行中監看共用同一段程式）、檔案穩定判斷、雜湊、呼叫 embedder、孤兒向量回收、記憶體索引交換、計數器 | AC-1、AC-2、AC-3、AC-6、AC-14、AC-18、AC-23 |
| `nas/search.py`（新） | 查詢流程：檢查 `q`、`embed_text`、呼叫 `VectorIndex` 取前 20、低分判斷、附上出處 | AC-4、AC-5、AC-11、AC-22 |
| `nas/credits.py`（新） | 讀出處清單 CSV，以 SHA-256 查作者、授權；檔案 mtime 變了就重讀 | AC-13、AC-19 |
| `nas/api.py`（新） | FastAPI app：API 端點、`TrustedHostMiddleware`、不加 CORS、靜態前端 | AC-4、AC-5、AC-15、AC-17、AC-20、AC-21 |
| `nas/__main__.py`（新） | 進入點：設定日誌（stdout → journald）、啟動模型載入執行緒和索引執行緒、`uvicorn.run(host="127.0.0.1", port=..., server_header=False, proxy_headers=False)`；模型最終載入失敗時以結束碼 1 結束 | AC-7、AC-9、邊界「模型載入失敗」 |
| `nas/tools/fetch_model.py`（新） | 用 `huggingface_hub.snapshot_download`（transformers 的相依）下載固定 revision、`allow_patterns` 內的檔到專案專屬目錄；只在安裝時用。`huggingface_hub` 只在 `download()` 函式裡 import（模組最上層不 import），dev venv 沒裝也能 import 這個模組 | 行為 1 |
| `scripts/fetch_sample_photos.py`（新） | Open Images 範例圖庫下載，只用標準函式庫；`--plan`（只下載中繼資料並印出各類可用張數和預估下載量）、`--yes`（實際下載） | AC-13、行為 2 |
| `web/`（新） | React＋Vite＋TypeScript 前端與 vitest 測試 | AC-5、AC-14、AC-17、AC-20、AC-22、AC-13 |
| `deploy/mini-ai-nas.service.in`（新） | systemd 單元範本 | AC-8、AC-12、AC-16 |
| `scripts/install.sh`、`scripts/uninstall.sh`（新） | 每一步先印說明、問 y/N 再做；部署步驟在部署目錄裡建置前端並檢查 `web/dist/index.html` 存在；解除安裝移除單元檔、`daemon-reload`、刪 `~/.config/mini-ai-nas` | 行為 1、10、解除安裝 |
| `requirements.txt`、`requirements-ml.txt`（新） | 釘選版本；測試只需要前者 | AC-8（測試不碰 torch） |
| `README.md`（新） | 安裝、展示步驟、資料位置、解除安裝、授權（照片 CC BY 2.0；模型「HF 模型卡未標授權，依官方 GitHub repo 推定為 MIT」） | 行為 1、10、AC-13 |
| `scripts/verify.sh`、`scripts/mutations.txt`（改） | 先由 T-V 改成分段骨架（在 WSL 執行、明確設定 PATH、後端段和前端段分開），T1a、T1b 依序填後端段、T2 只填前端段，見「驗證方式」和「任務拆分」 | 完成的定義 |
| `tests/`（新增多個檔） | 見「驗證方式」 | 全部自動 AC |
| `.gitignore`（改，**只由 T-V 改**） | 加 `web/node_modules/`、`web/dist/`，和 verify.sh 骨架一起併入，T1a／T1b／T2 都不碰 | — |
| `nas/vector_index.py`（新） | 記憶體矩陣、id／sha256 陣列、鎖內替換、內積取前 k；indexer 寫、search 讀 | AC-1、AC-4 |

## 資料模型與遷移

全新專案，沒有既有資料，不需要遷移。

### 資料位置（README 要列出）

| 東西 | 位置 | 設定 |
|---|---|---|
| 照片資料夾 | `~/nas/photos` | `NAS_PHOTO_DIR` |
| 示範用照片 | `~/nas/demo-photos`（腳本會拒絕放在照片資料夾裡面） | 腳本參數 |
| 出處清單 | `~/nas/credits.csv` | `NAS_CREDITS_FILE` |
| 服務狀態根目錄 | `~/.local/share/mini-ai-nas/` | `NAS_DATA_DIR` |
| 索引 | `<DATA>/index.sqlite3` | — |
| 縮圖快取 | `<DATA>/thumbs/<sha前2碼>/<sha256>.jpg` | — |
| 模型快取（專案專屬） | `<DATA>/models/chinese-clip-vit-base-patch16/`；服務和腳本都設 `HF_HOME=<DATA>/hf`、`TORCH_HOME=<DATA>/torch`，不碰 `~/.cache/huggingface`、`~/.cache/torch` | — |
| Open Images 中繼資料 | `<DATA>/openimages-meta/` | — |
| 執行用程式碼與 venv | `~/.local/lib/mini-ai-nas/app`（`git archive HEAD` 解開，再在裡面建置 `web/dist`，見下）、`~/.local/lib/mini-ai-nas/venv` | install.sh 決定 |
| 開發用 venv（跑測試） | `~/.venvs/mini-ai-nas-dev`（Linux 檔案系統） | `NAS_DEV_VENV` |
| 設定檔 | `~/.config/mini-ai-nas/config.env` | — |
| 日誌 | journald：`journalctl -u mini-ai-nas` | — |

服務跑的是部署到 Linux 檔案系統的副本，不是 `/mnt/c` 上的工作目錄；改了程式要重跑 `install.sh` 的「部署程式碼」一步。原因見「已實測的環境事實」最後一列。

### 部署程式碼（install.sh 的一步，也可以單獨執行 `install.sh --deploy-only`）

部署根目錄由環境變數 **`NAS_APP_ROOT`** 決定，預設 `~/.local/lib/mini-ai-nas`；下面的 `app`、`app.new`、`app.old`、`venv` 都在它底下。`NAS_APP_ROOT` 不是預設值時，install.sh **不會**安裝或重啟 systemd 服務、不寫 config.env，只做部署，並在開頭印出目標路徑。T5 手動測試用 `NAS_APP_ROOT="$(mktemp -d)" bash scripts/install.sh --deploy-only`，不會蓋掉正式部署。

`web/dist` 在 `.gitignore` 裡，`git archive HEAD` 不會帶到。所以部署步驟自己建置前端，不從工作目錄複製（工作目錄的 dist 可能和 HEAD 不一致）：

1. `STAGE="$NAS_APP_ROOT/app.new"`，先刪掉舊的 `app.new`，`git archive HEAD | tar -x -C "$STAGE"`。
2. 在 `$STAGE/web` 裡用絕對路徑的 Node（見「驗證方式」的 PATH 規則）跑 `npm ci` 和 `npm run build`，產生 `$STAGE/web/dist`；之後刪 `$STAGE/web/node_modules`（約 100 MB，服務用不到）。
3. **檢查** `$STAGE/web/dist/index.html` 存在、`$STAGE/web/dist/assets/` 至少有一個 `.js`；不符合就印 FAIL、非零結束，**不替換**現在的 `app`。
4. 把 `app` 改名成 `app.old`、`app.new` 改名成 `app`、刪 `app.old`；`NAS_APP_ROOT` 是預設值且有安裝服務時，問 y/N 後 `sudo systemctl restart mini-ai-nas`。

服務端：`web/dist` 不存在時 `GET /` 回 **503** 和一行文字「前端尚未建置」，並在啟動時記一行 WARNING，所以 `curl -f` 會失敗，不會被當成正常。T6 的部署驗收用 `curl -fsS http://127.0.0.1:18650/ | grep -q 'id="root"'` 和抓一個 `/assets/*.js` 回 200 確認（見「驗證方式」）。

### SQLite schema（`meta.schema_version = 1`）

```sql
CREATE TABLE meta  (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- 存 schema_version、model_id（含 revision）。model_id 和設定不同時清空 paths 和 blobs 重算（見下）。
CREATE TABLE blobs (
  sha256      TEXT PRIMARY KEY,
  embedding   BLOB NOT NULL,      -- float32 * dim，已 L2 正規化
  format      TEXT NOT NULL,      -- Pillow 驗證出的格式：'JPEG' | 'PNG' | 'WEBP'
  width       INTEGER, height INTEGER,
  orphaned_at REAL                -- 沒有任何路徑參照時記 time.time()（Unix 秒，牆上時鐘）；有參照時 NULL
);
CREATE TABLE paths (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,   -- 對外的照片 ID
  relpath  TEXT NOT NULL UNIQUE,                -- 相對照片資料夾，POSIX 分隔
  sha256   TEXT NOT NULL REFERENCES blobs(sha256),
  size INTEGER, mtime_ns INTEGER, ctime_ns INTEGER, ino INTEGER
);
```

- 照片 ID 是 `paths.id`：每個路徑一個 ID。改名後新路徑拿到新 ID（舊 ID 失效，回 404），這是可以接受的，規格沒有要求 ID 跨改名不變。
- 同一份內容在兩個路徑：兩列 `paths` 共用一列 `blobs` 和一張縮圖；已索引張數 = `COUNT(*) FROM paths`（規格第 6 條）。
- 孤兒回收：路徑刪掉後，blob 沒有參照時只標 `orphaned_at`，**不立刻刪**。等待佇列為空、且孤兒超過 120 秒，才刪 blob 和縮圖。這讓「搬移」（舊路徑先消失、新路徑還在等穩定）和「停機期間改名」都能重用向量，不會重算。規格要求「保留直到最後一個路徑被移除」，晚一點刪不違反。
  - **存進資料庫的時間一律用 `time.time()`**（重開機後仍可比較）；`time.monotonic()` 只用在記憶體裡的「檔案穩定判斷」。`Indexer` 因此有兩個可注入的時鐘：`clock`（monotonic，穩定判斷）和 `wall_clock`（`time.time`，`orphaned_at`）。回收條件是 `wall_clock() - orphaned_at >= 120`；差值是負的（系統時間被調回去）就把 `orphaned_at` 重設成現在，不刪。
  - 回收用 `DELETE FROM blobs WHERE orphaned_at IS NOT NULL AND orphaned_at <= ? AND NOT EXISTS (SELECT 1 FROM paths WHERE paths.sha256 = blobs.sha256)`，刪成功的才刪縮圖檔。
- **何時標孤兒**：任何讓某個 sha256 少一個參照的寫入都要檢查——刪 `paths` 列（AC-2），以及**同一路徑換內容時把 `paths.sha256` 從舊值改成新值（AC-18）**。寫入後在同一個交易裡對舊 sha256 執行 `UPDATE blobs SET orphaned_at = ? WHERE sha256 = ? AND orphaned_at IS NULL AND NOT EXISTS (SELECT 1 FROM paths WHERE sha256 = ?)`。少了換內容這一條，舊 blob 和舊縮圖永遠不會被回收。
- **外鍵與寫入順序**：每條連線開啟後都設 `PRAGMA foreign_keys = ON`（SQLite 預設是關的，而且是每條連線各自設定）。因此所有寫入照「先 blobs 後 paths、先刪 paths 後刪 blobs」的順序：新內容先 `INSERT` blob 再寫／更新 `paths.sha256`（AC-18 換內容也一樣）；刪除時先刪 `paths` 列，blob 只會在沒有參照時才刪。
- **model_id 換掉時（換模型、換 revision、測試換 FakeEmbedder 的 model_id）**：`Store.open(path, model_id)` 讀 `meta.model_id`，和傳入值不同（或沒有）時，在**同一個交易**裡依序 `DELETE FROM paths`、`DELETE FROM blobs`、寫入新的 `meta.model_id`，記一行 INFO「模型已變更，重建全部向量」。順序先 paths 後 blobs，所以外鍵開著也不會衝突。只清 blobs 是錯的：paths 的 `stat_key` 沒變就永遠不會重算，而記憶體矩陣是 `paths JOIN blobs`，會整個變空。清掉 paths 後，下一次掃描每個檔都是「新路徑」，走正常的穩定判斷、雜湊、算向量流程。縮圖以內容雜湊命名、和模型無關，保留重用。
  - `model_id` 由設定決定、不必等模型載入：`ClipEmbedder.model_id = f"{repo}@{revision}"`，`__main__` 啟動時就用同一個字串開 Store。這樣「重用既有向量」的路徑在模型載入前也不會拿到舊模型的向量。
  - 規格沒有說換模型時要保留什麼；全部重算等於第一次建索引，照片本身不動。
- 索引檔損壞：`sqlite3.DatabaseError` 或 `quick_check` 不是 `ok` → 記錯誤、關閉連線，把 `index.sqlite3`、`index.sqlite3-wal`、`index.sqlite3-shm`（存在的才改）用**同一個時間後綴**改名成 `*.corrupt-<時間>` 保留，再建新檔，照片從頭重算。**`meta.schema_version` 不等於程式的版本（或沒有 `meta` 表）也照同樣流程處理**：記一行 WARNING「索引格式版本 <舊> 和程式 <新> 不符，已改名保留並重建」，三個檔改名成 `*.schema-v<舊版本>-<時間>`，再建新檔。第一版不寫遷移程式，重建只是重算向量、不動照片。只改主檔不改 `-wal`，新建的資料庫開啟時會把舊的 WAL 套進來，可能再壞一次或混進舊資料。照片本身不動。縮圖快取以雜湊命名，可以直接重用。

### 執行緒與連線

- 三種執行緒會碰資料庫：索引執行緒（唯一的寫入者）、模型載入執行緒（不碰資料庫）、uvicorn 的工作執行緒（FastAPI 的同步端點跑在執行緒池，只讀）。
- **每個執行緒自己開 SQLite 連線**，不共用：索引執行緒在 `run_forever` 開始時開一條；API 用 `threading.local()` 每個工作執行緒第一次用到時開一條唯讀連線。每條連線都設 `journal_mode=WAL`（只需設一次，但重設無害）、`foreign_keys=ON`、`busy_timeout=5000`。WAL 下讀不擋寫。
- 搜尋不讀資料庫，讀的是記憶體矩陣；矩陣在 `threading.Lock` 內一次替換參照（見演算法第 4 步）。
- **模型呼叫加鎖**：`ClipEmbedder` 有一把 `threading.Lock`，`embed_images` 和 `embed_text` 都在鎖內執行。原因：HF 的 fast tokenizer（Rust）不能同時被兩個執行緒使用，會丟 `RuntimeError: Already borrowed`；GPU 上同時跑兩個推論也只會搶記憶體。代價是索引批次進行中的搜尋要等這批跑完：GPU 16 張約 0.5 秒；CPU 模式把批次降到 4 張（約 2～4 秒），讓搜尋等待不超過幾秒。`FakeEmbedder` 也用同樣的鎖，測試才測得到這段行為。

### 出處清單 `~/nas/credits.csv`（UTF-8，有表頭）

`sha256,image_id,set,filename,title,author,author_profile_url,license,license_url,source_url`

- `set` 是 `main` 或 `demo`；`license` 固定 `CC BY 2.0`，`license_url` 是 `https://creativecommons.org/licenses/by/2.0/`；`source_url` 用 Open Images 的 `OriginalLandingURL`（Flickr 頁面）。
- 服務以 `sha256` 查表，所以改名、搬移後作者仍然正確（AC-19）；查不到就回 `author: null`，網頁顯示「未提供」。

## 介面與外部服務

### 服務執行期間：沒有外部服務

不連網、不收費。systemd 單元設 `IPAddressDeny=any`＋`IPAddressAllow=localhost`，由核心擋掉所有非本機連線；另外服務環境設 `HF_HUB_OFFLINE=1`、`TRANSFORMERS_OFFLINE=1`，`from_pretrained` 指向本機目錄。

### HTTP API（全部只在 127.0.0.1:18650）

共通：`TrustedHostMiddleware(allowed_hosts=["localhost", "127.0.0.1"])`，它會先去掉埠號再比對，其他 Host 一律 400。不掛 `CORSMiddleware`，所以不會有任何 `Access-Control-Allow-*` 標頭（AC-21）。

| 方法與路徑 | 回應 |
|---|---|
| `POST /api/search`，body `{"q": "..."}` | 見下 |
| `GET /api/status` | `{"indexed": int, "pending": int, "model_ready": bool, "device": "cuda"\|"cpu"\|null, "embedded_since_start": int}` |
| `GET /api/photos` | `[{"id": int, "path": str, "sha256": str}]`，依 path 排序 |
| `GET /api/photos/{id}` | `{"id","path","sha256","width","height","author","author_profile_url","license","license_url","source_url","title"}`，沒有出處時作者相關欄位都是 `null` |
| `GET /api/photos/{id}/thumb?v=<sha256>` | 縮圖 JPEG，快取規則見下 |
| `GET /api/photos/{id}/full?v=<sha256>` | 原檔，`Content-Type` 依 `blobs.format` 對應：`JPEG`→`image/jpeg`、`PNG`→`image/png`、`WEBP`→`image/webp`（不看副檔名）；快取規則見下 |
| `GET /`、`/assets/*` | `web/dist` 靜態檔；dist 不存在時 `/` 回 **503** 和一行文字「前端尚未建置」 |

縮圖和原圖的快取（AC-18 換內容後不能顯示舊圖）：
- 照片 ID 是路徑，同一路徑換內容時 ID 不變，所以網址要帶內容版本。前端一律用 `?v=<sha256>` 組網址（`/api/photos`、`/api/photos/{id}`、搜尋結果都回 `sha256`）。
- 兩個端點都回 `ETag: "<目前的 sha256>"`。`v` 等於目前的 sha256 → `Cache-Control: private, max-age=86400, immutable`；沒帶 `v` 或 `v` 不同（舊網址）→ 回目前的內容，`Cache-Control: no-cache`。帶 `If-None-Match` 且等於目前 ETag → 304。
- 結果：內容換了，前端拿到新的 sha256、組出新網址，瀏覽器不會用舊快取；舊網址也只會拿到新內容。

搜尋：
- `q` 先 `strip()`。空字串 → 400 `{"error": "請輸入要找的內容"}`；`len(q) > 200`（以 Unicode 字元計，strip 後）→ 400 `{"error": "搜尋文字不可超過 200 字"}`，不呼叫模型（AC-5）。
- 模型還沒載入 → **200** `{"state": "loading", "message": "模型載入中", "results": []}`（AC-20，不是 5xx）。
- 正常 → 200 `{"state": "ok", "results": [{"id","path","sha256","score","author","license"}], "low_match": bool, "threshold": float}`。`score` 是餘弦相似度取 4 位小數；最多 20 筆、由高到低；索引空時 `results: []`、`low_match: false`（AC-4、AC-22）。
- 日誌不記 `q`（規格隱私要求）。

讀照片（AC-15）：
- 路徑參數宣告為 `int`，`../x`、`/etc/passwd` 之類的值在型別轉換就被拒（422）；不存在的 ID → 404。
- 取得 `relpath` 後仍再檢查：`os.path.realpath(root/relpath)` 必須在 `realpath(root)` 底下、`lstat` 不是符號連結、是一般檔案，否則 404。用 `os.open(..., O_RDONLY | O_NOFOLLOW)` 開檔。

### 函式介面（實作者之間的契約）

```python
class Embedder(Protocol):
    model_id: str            # 例 "OFA-Sys/chinese-clip-vit-base-patch16@36e679e6"
    dim: int                 # 512
    device: str              # "cuda" 或 "cpu"
    def embed_images(self, images: list[PIL.Image.Image]) -> np.ndarray: ...  # (n, dim) float32，已正規化
    def embed_text(self, text: str) -> np.ndarray: ...                         # (dim,) float32，已正規化
```

- `FakeEmbedder(model_id="fake-rgb", permute=None)`：影像向量 = 正規化的平均 RGB（3 維）；文字向量查表（例如「紅」→[1,0,0]、「綠」、「藍」），查不到回固定向量。`permute` 可以給一個軸的排列（例如 `(1,2,0)`），模擬「換了模型、向量不同」。內部有和 `ClipEmbedder` 一樣的鎖，並記錄 `embed_images` 被呼叫時收到的圖片總數（`images_embedded`）。測試用純色圖片就能驗證排序和低分提示，不需要 torch。
- `Store.open(db_path, model_id) -> Store`：開檔、檢查、必要時重建（見「資料模型」）。
- `Indexer(settings, store, embedder_provider, clock=time.monotonic, wall_clock=time.time)`：`poll_once()` 做一次掃描調和（測試直接呼叫，不靠真實計時）；`run_forever(stop_event)` 每 `NAS_POLL_SECONDS`（預設 1.0）呼叫一次。計數器 `embedded_since_start` **只在 blob 真的新寫入時**（`INSERT OR IGNORE` 的 `rowcount == 1`）加 1。

### 掃描與調和演算法（`indexer.poll_once`）

1. `os.scandir` 遞迴走訪照片資料夾，跳過名稱以 `.` 開頭的檔案和資料夾、符號連結（`is_symlink()` 或 `follow_symlinks=False`）、名稱含 `:Zone.Identifier` 的附屬檔（DEBUG 等級，不當成錯誤）。副檔名不是 `.jpg/.jpeg/.png/.webp`（不分大小寫）→ 記一行 INFO「略過：不支援的格式」。每個檔得到 `stat_key = (size, mtime_ns, ctime_ns, ino)`。
2. 和 `paths` 比對：
   - `stat_key` 和資料庫一樣 → 不動，不算雜湊。
   - 新路徑或 `stat_key` 變了 → 進「候選」並記下首次看到的 key 和時間；**連續兩次掃描 key 相同且距上次變動 ≥ 1 秒**才算寫完（處理「複製到一半」）。
   - 資料庫有、磁碟沒有 → 刪 `paths` 列，blob 沒參照就標孤兒（AC-2）。
3. 穩定的候選依序處理：檔案大小 > `NAS_MAX_FILE_MB` → 略過並記錄；串流算 SHA-256；
   - 雜湊已在 `blobs`（含孤兒）→ 只寫／更新 `paths` 列，清掉孤兒標記，**不重算向量**（改名、搬移、複製、AC-6）。
   - 否則用 Pillow 開檔：`Image.open` 後檢查 `format in {JPEG, PNG, WEBP}`（副檔名是 .jpg 但內容不是圖 → 略過）、`width*height ≤ NAS_MAX_PIXELS`（**在 `load()` 之前**判斷，並把 `Image.MAX_IMAGE_PIXELS` 設成同值），`load()` 失敗（損壞）→ 略過。成功就 EXIF 轉正、轉 RGB、產生縮圖、算向量、寫 `blobs`（含 `format`）＋`paths`。批次一起送模型：GPU 最多 16 張、CPU 最多 4 張。
   - **批次內同內容去重**：同一次掃描裡兩個新路徑內容相同（例如一次複製兩份），雜湊算完後依 sha256 分組，每個 sha256 只開檔、算一次向量；同組其他路徑等這個 blob 寫入後，走「雜湊已在 blobs」的路，只寫 `paths`。寫 blob 一律用 `INSERT OR IGNORE INTO blobs`（萬一還是撞到同一個雜湊也不會丟例外、不會讓那個路徑被當成壞檔永久略過），`embedded_since_start` 只在 `rowcount == 1` 時加 1，不會重複計算。
   - 任何單檔例外都只記一行 WARNING「略過 <relpath>：<原因>」，記下 `stat_key` 讓同一個壞檔不會每秒重記；檔案再變動才重試（AC-3、AC-23）。
4. 有寫入（含開檔時因 model_id 變更而清空）就重建記憶體索引（`paths` join `blobs` → 新 numpy 矩陣、id 陣列和 sha256 陣列），在鎖內一次替換參照；搜尋讀舊或新矩陣都安全。
5. 佇列空時回收超過 120 秒的孤兒 blob 和縮圖。
6. `pending` = 候選數＋等待雜湊／向量的數量（不含已略過的壞檔）。

**批次節奏（每次 `poll_once()` 最多送模型一批）：**
- 一次 `poll_once()` 依序做：掃描與比對（第 1、2 步，含刪除；刪除每次都處理，不受批次限制）→ 不需要模型的工作（雜湊、重用既有 blob 的改名／搬移／複製）→ **最多一批**需要算向量的檔（GPU 16 張、CPU 4 張；`Indexer(..., batch_size=None)` 可覆寫，測試用）→ 這一批連同本次所有 `paths` 變更在**一個交易**裡 commit → commit 後立刻重建並替換記憶體索引 → 回收孤兒（佇列空時）。剩下需要算向量的檔留在佇列，下一次 `poll_once()` 處理。
- `run_forever`：佇列還有待算向量的檔時，不等 `NAS_POLL_SECONDS`，馬上跑下一次 `poll_once()`；佇列空了才照間隔等待。所以第一次建索引時速度不變，但每批之間都會重新掃描，刪除、改名在一批的時間內（GPU 約 0.5 秒、CPU 數秒）就反映。
- 一批 commit 之後，這批照片就搜得到。`/api/status` 的 `indexed` 取**目前記憶體索引的列數**（不是另外查 `COUNT(*)`），所以「已索引 N 張」和實際搜得到的張數永遠一致；`paths` 和記憶體索引在同一個執行緒裡先 commit 再替換，兩者只會差在替換前的一瞬間。

時間預算（AC-1、AC-2、AC-18 的 10 秒）：輪詢 1 秒＋穩定判斷約 1～2 秒＋單張 GPU 推論約 0.1 秒（CPU 約 0.5～1 秒），合計約 3 秒。

模型等待：掃描、雜湊不需要模型，先做；需要算向量的檔案排隊等模型載入完成。「重用向量」的路徑不必等模型。

### 模型載入（`ClipEmbedder`）

- `NAS_DEVICE=auto`：`torch.cuda.is_available()` 就用 `cuda`，否則 `cpu`；`cpu` 強制用 CPU；`cuda` 強制用 GPU（失敗照樣退 CPU）。日誌一行 `inference device: cuda (NVIDIA GeForce RTX 3070)` 或 `inference device: cpu`（AC-9）。
- 在背景執行緒載入，API 先起來（AC-20、AC-12）。GPU 載入或第一次推論失敗（含 CUDA OOM）→ 記原因、改 CPU 再試一次；仍失敗 → 記錯誤，`os._exit(1)` 交給 systemd（`RestartSec=15`、10 分鐘內最多 5 次，避免快速重啟）。
- fp32、`torch.inference_mode()`。

### systemd 單元（`deploy/mini-ai-nas.service.in`，install.sh 填入使用者和路徑）

```ini
[Unit]
Description=mini-ai-nas local photo search
StartLimitIntervalSec=600
StartLimitBurst=5

[Service]
Type=simple
User=@USER@
Group=@GROUP@
EnvironmentFile=@HOME@/.config/mini-ai-nas/config.env
Environment=HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HOME=@DATA@/hf TORCH_HOME=@DATA@/torch PYTHONUNBUFFERED=1
WorkingDirectory=@APP@
ExecStart=@VENV@/bin/python -m nas
Restart=on-failure
RestartSec=15
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=full
IPAddressDeny=any
IPAddressAllow=localhost

[Install]
WantedBy=multi-user.target
```

- 用系統服務＋`User=`，不用 user service：AC-16 的 `systemctl show -p User` 直接看得到；AC-12 的 `systemctl status` 不用加 `--user`。
- 不可以加 `PrivateDevices=yes`：WSL 的 GPU 透過 `/dev/dxg`，加了會讓 GPU 消失。
- 安裝單元檔、`enable --now` 要 sudo，屬於「改 WSL 系統設定」，install.sh 執行前會問。
- 單元檔裝在 `/etc/systemd/system/mini-ai-nas.service`。

### 解除安裝（`scripts/uninstall.sh`，每步印說明＋y/N）

1. 服務：`sudo systemctl disable --now mini-ai-nas`、`sudo rm -f /etc/systemd/system/mini-ai-nas.service`、**`sudo systemctl daemon-reload`**、`sudo systemctl reset-failed mini-ai-nas`（沒有失敗紀錄時忽略錯誤）。
2. 程式與 venv：刪 `~/.local/lib/mini-ai-nas`（含 `app`、`app.new`、`app.old`、`venv`）。
3. 狀態資料：刪 `~/.local/share/mini-ai-nas`（索引、縮圖、模型、`hf`／`torch` 快取、Open Images 中繼資料、`*.corrupt-*`）。
4. 設定：刪 **`~/.config/mini-ai-nas/`**（`config.env`）。
5. 使用者資料（預設 N，個別問）：`~/nas/photos`、`~/nas/demo-photos`、`~/nas/credits.csv`。
6. 不碰：dev venv `~/.venvs/mini-ai-nas-dev`（開發用，README 寫手動刪法）、`~/.local/bin/uv`、`~/.local/bin/node`。
7. 最後印出還留著的項目清單，並用 `systemctl list-unit-files mini-ai-nas.service` 確認單元已不存在。

### 設定項（`~/.config/mini-ai-nas/config.env`，環境變數）

| 變數 | 預設 | 說明 |
|---|---|---|
| `NAS_PHOTO_DIR` | `~/nas/photos` | 不存在時啟動會建立（`mkdir(parents=True, exist_ok=True)`）並記一行 INFO；由 `Indexer` 建構時呼叫。執行中資料夾消失時，`poll_once()` 記一次 WARNING 並略過這次掃描（不刪索引、不重建資料夾、不丟例外），資料夾回來後照常調和 |
| `NAS_PORT` | `18650` | 監聽位址固定 127.0.0.1，不可設定 |
| `NAS_DEVICE` | `auto` | `auto`／`cpu`／`cuda` |
| `NAS_DATA_DIR` | `~/.local/share/mini-ai-nas` | |
| `NAS_CREDITS_FILE` | `~/nas/credits.csv` | |
| `NAS_MODEL_DIR` | `<DATA>/models/chinese-clip-vit-base-patch16` | |
| `NAS_LOW_SCORE_THRESHOLD` | `0.30`（暫定，任務 T6 實測後改） | AC-22 |
| `NAS_MAX_FILE_MB` | `50` | AC-23 |
| `NAS_MAX_PIXELS` | `50000000` | AC-23 |
| `NAS_POLL_SECONDS` | `1.0` | |

### Open Images 範例圖庫（`scripts/fetch_sample_photos.py`）

- 中繼資料（全部來自 validation 分割，2026-12-09 用 HEAD 查得大小）：
  - `https://storage.googleapis.com/openimages/v7/oidv7-val-annotations-human-imagelabels.csv`：28.4 MB
  - `https://storage.googleapis.com/openimages/v7/oidv7-class-descriptions.csv`：0.5 MB
  - `https://storage.googleapis.com/openimages/2018_04/validation/validation-images-with-rotation.csv`：15.2 MB（含 `License`、`Author`、`AuthorProfileURL`、`OriginalLandingURL`、`Title`、`Rotation`）
  - 合計約 **44 MB**，遠低於 500 MB 門檻，不用另外問。
- 照片來源：`https://open-images-dataset.s3.amazonaws.com/validation/<ImageID>.jpg`（公開，不需要帳號或 boto3）。抽查 3 張是 87～228 KB，320 張估計約 **50～80 MB**。
- 挑選規則：
  - 只用人工標註且 `Confidence == 1` 的標籤；`License` 必須正好是 `https://creativecommons.org/licenses/by/2.0/`；`Rotation` 不是空白或 0 的跳過（避免顯示時轉向錯誤）。
  - 類別名稱在執行時用 class-descriptions 的 `DisplayName` 查 MID，不在程式寫死 MID。
  - 五個主類：海灘或海岸＝`Beach` 或 `Coast`；貓＝`Cat`；披薩＝`Pizza`；雪山＝`Mountain`（或 `Mountain range`）且 `Snow`；城市夜景＝`Night` 且（`City`、`Skyline`、`Cityscape`、`Building` 任一）。每類主圖庫 20 張、示範 2 張。
  - 其他類：`Dog`、`Flower`、`Car`、`Food`（排除有 Pizza 的）、`Building`（排除有 Night 的），補滿主圖庫到 300 張、示範 2 張／類，合計示範 20 張。
  - 一張照片只屬於一類；用 `sha1(seed + ImageID)` 排序後取前 N，結果可重現。
- `--plan`：只下載中繼資料，印出每類可用張數、預計下載張數和大小；任何主類少於 12 張（10 主圖庫＋2 示範）就以非零結束並列出，**不降低標準**，由主要 chat 回報使用者。
- `--yes`：下載照片（逾時 30 秒，重試 3 次，失敗的換下一張候選），檢查 JPEG 開頭，存成 `<ImageID>.jpg`，算 SHA-256，寫 `credits.csv`（主圖庫和示範用都列）。示範資料夾和照片資料夾用 `realpath` 檢查，示範資料夾在照片資料夾裡面（或相同）就拒絕。
- 只用標準函式庫（`urllib`、`csv`、`hashlib`），不需要新套件。

## 相依套件

以下全部是新增，**安裝前要問使用者**（專案 `CLAUDE.md`「新增相依套件」「下載大型檔案」）。版本是 2026-12-09 PyPI 最新版，T0 實測後在 requirements 檔釘選確切版本。

| 套件 | 版本 | 授權 | 原因 | 放在 |
|---|---|---|---|---|
| fastapi | 0.165.x | MIT | HTTP API、`TrustedHostMiddleware`、靜態檔 | requirements.txt |
| uvicorn | 0.56.x | BSD-3 | ASGI 伺服器 | requirements.txt |
| numpy | 2.5.x | BSD | 向量運算 | requirements.txt |
| pillow | 13.0.x | MIT-CMU | 驗證、解碼、縮圖 | requirements.txt |
| httpx | 最新 | BSD-3 | FastAPI `TestClient` 需要（只有測試用） | requirements.txt |
| torch | 2.15.0（PyPI 預設 Linux wheel，CUDA 13.2） | BSD-3 | 推論 | requirements-ml.txt |
| transformers | 5.27.x | Apache-2.0 | `ChineseCLIPModel`；附帶 huggingface_hub、tokenizers、safetensors | requirements-ml.txt |
| 前端 npm：react、react-dom、vite、@vitejs/plugin-react、typescript | 最新穩定版 | MIT | 規格指定 | web/package.json |
| 前端測試 npm：vitest、jsdom、@testing-library/react、@testing-library/user-event | 最新穩定版 | MIT | 前端 AC 自動測試 | web/package.json devDependencies |

不需要的：Node.js（已裝）、apt 套件（用 uv，不用 python3-venv）、watchdog、FAISS／向量資料庫、Open Images 官方下載工具或 boto3。

**下載量估計（要給使用者看）：** torch 主 wheel 539 MB＋CUDA 13 相關 nvidia 套件（cuDNN、cuBLAS、NCCL 等）估計約 2～3 GB；模型 753 MB；transformers 等約 50 MB；npm 約 100 MB；Open Images 中繼資料 44 MB；照片約 50～80 MB。**合計約 3.5～4.5 GB，超過規格寫的「1～3 GB」**，主要是新版 torch 綁的 CUDA 13 函式庫變大。T0 會用 `uv pip install --dry-run` 或實際安裝前的解析結果給出準確數字。

## 風險與替代方案

- **下載量超過規格估計**（上一節）。替代：用 CPU 版 torch（約 200 MB，但 AC-9 的 GPU 路徑和 AC-10 的效能就驗不到）；或改用 ONNX Runtime GPU（要自己匯出模型、前後處理，複雜度高很多）。建議接受較大的下載量，需要使用者決定。
- **繁體中文查詢品質**：Chinese-CLIP 訓練資料以簡體為主；詞表（BERT 中文 vocab）含繁體字，但「貓／猫」「邊／边」「薩／萨」這類字的向量品質可能較差，AC-11 有風險。T6 實測五個繁體詞；不過時第一步先試同一模型直接輸入簡體詞比較，如果簡體明顯較好，再問使用者要不要加繁轉簡套件（例如 `opencc-python-reimplemented`，純 Python）或換 large 模型。
- **transformers 5.x 載入 `.bin` 權重**：這個模型 repo 沒有 safetensors，只有 `pytorch_model.bin`；新版 transformers 載入 `.bin` 需要 torch ≥ 2.6（我們是 2.15）。T0 先實測載入；不行就固定在能載入的 transformers 版本。
- **輪詢 vs inotify**：選每秒輪詢（`os.scandir` 掃 300～幾千個檔案只要幾毫秒），因為啟動補掃和執行中監看共用同一段程式，測試可以直接呼叫 `poll_once()`，而且「等檔案寫完」本來就要比對兩次 stat。沒選 watchdog（inotify）：多一個相依，仍要另外寫穩定判斷和啟動補掃，事件在大量搬移時容易漏或重複。之後照片量到數萬張再換。
- **SQLite＋numpy vs 向量資料庫**：幾百到幾千張，暴力內積不到 1 毫秒；FAISS、Chroma 只增加相依。
- **系統服務 vs user service**：選系統服務＋`User=`，AC-16、AC-12 的檢查指令能照規格原文執行；代價是安裝要 sudo 一次。
- **程式放 `/mnt/c` 執行太慢**：已用「部署到 `~/.local/lib/mini-ai-nas`」避開；代價是改程式後要重新部署，README 寫明。
- **`IPAddressDeny` 在 WSL 失效**：核心有 `CONFIG_CGROUP_BPF=y`，應該可用；T5 用 `systemd-run -p IPAddressDeny=any -p IPAddressAllow=localhost curl https://example.com` 確認真的被擋（預期失敗），再確認服務在同樣限制下能完成索引和搜尋。
- **WSL 閒置關機**：已實測，沒有工作階段時 20 秒內關機、服務跟著停。不另做保活機制（例如背景 `sleep infinity` 的 Windows 排程），因為使用者選擇「展示時開著一個 WSL 視窗」且不改 Windows 設定；README 寫在展示步驟第一步。
- **門檻值**：Chinese-CLIP 的餘弦相似度範圍窄（常見 0.2～0.5），0.30 只是暫定，T6 用「飛機」「貓」實測後調整。
- **網頁大圖直接送原檔**：最大 50 MB，本機傳輸可以接受；不另外做中等尺寸版本。

## 驗證方式

自動測試全部用 `FakeEmbedder` 和程式產生的小圖片，不連網、不 import torch（AC-8 的測試部分）。另加一個測試掃 `nas/` 底下除 `embedder.py` 的 `ClipEmbedder` 區段外沒有 `import torch`、`requests`、`urllib.request`、`huggingface_hub`；唯一例外是 `nas/tools/fetch_model.py` 的下載函式內可以 import `huggingface_hub`（安裝時才用，服務不會 import `nas.tools`）。

T1 拆成 T1a／T1b（見「任務拆分」），所以 `test_indexer.py`、`test_store.py`（T1a）**不經過 API**：下表在這兩個檔裡寫到 `/api/photos`、`/api/status`、「搜尋」的地方，改用 `store.list_photos()`、`indexer.status()`、`VectorIndex.query(embedder.embed_text(...))` 斷言。T1b 在 `test_api.py` 另加一個端對端測試，用 API 重跑 AC-1、AC-2、AC-6、AC-18 的主要斷言。

| AC | 怎麼驗證 |
|---|---|
| AC-1 | `tests/test_indexer.py`：放入新圖，呼叫 `poll_once()` 兩次（假時鐘前進 1 秒），`/api/photos` 出現、`/api/status.indexed` +1、用對應文字搜尋在前 20。另一個實際計時測試：真執行緒 `NAS_POLL_SECONDS=0.2`，10 秒內出現。手動：T6 拖示範照片並計時 |
| AC-2 | 同上，刪檔後清單消失、搜尋結果沒有、張數 -1 |
| AC-3 | `tests/test_imaging.py`＋`test_indexer.py`：`.txt`、截斷的 JPEG、內容是文字的 `.jpg`、`.gif` 各一個，`assertLogs` 各有一行原因，其他正常圖片照樣被索引，`poll_once()` 不丟例外；同一壞檔第二次掃描不重複記錄 |
| AC-4 | `tests/test_api.py`：25 張純色圖 → 回 20 筆、分數遞減、每筆有 id／path／score／author／license；3 張 → 3 筆；空索引 → `[]` 且 200 |
| AC-5 | API：空白、只有空格 → 400；201 字 → 400 且 embedder 的 `embed_text` 沒被呼叫；200 字 → 200。前端 vitest：空白時不呼叫 fetch、顯示「請輸入要找的內容」 |
| AC-6 | `test_indexer.py`：建好索引 → 關閉 → 新增 2、刪 1、改名 1 → 用新的 `Indexer` 執行啟動調和 → 清單正確、改名的以新路徑出現、`embedded_since_start == 2` |
| AC-6（換模型） | `test_indexer.py::test_model_id_change_rebuilds`：用 `FakeEmbedder(model_id="fake-a")` 建好 3 張紅綠藍的索引 → 關閉 → 用 `FakeEmbedder(model_id="fake-b", permute=(1,2,0))` 重新 `Store.open`＋新 `Indexer`，`poll_once()` 兩次（假時鐘前進）→ `/api/photos` 仍是 3 張、`embedded_since_start == 3`、`images_embedded == 3`、用 fake-b 的向量搜尋「紅」排第一的是紅色圖（證明向量是新模型算的，而且記憶體矩陣不是空的）。另一個 `test_store.py` 測試：`foreign_keys=ON` 下 model_id 變更不丟例外，`paths`、`blobs` 都清空、`meta.model_id` 更新 |
| 索引檔損壞 | `test_store.py`：寫入垃圾內容到 `index.sqlite3` 並放一個 `-wal`、`-shm` → `Store.open` 成功、三個檔都被改成同一個 `.corrupt-<時間>` 後綴、新庫是空的 |
| schema 版本不符 | `test_store.py`：建一個 `meta.schema_version = 0` 的庫 → `Store.open` 成功、`assertLogs` 有 WARNING、舊檔被改成 `.schema-v0-<時間>`、新庫 `schema_version` 是目前版本且是空的 |
| 批次節奏 | `test_indexer.py::test_searchable_after_first_batch`：`batch_size=4`，放 10 張圖 → 穩定後第一次處理的 `poll_once()` 結束時：`VectorIndex` 有 4 列且搜得到、`indexed == 4`、`pending == 6`；這時刪掉一張已索引的、改名另一張已索引的 → 下一次 `poll_once()` 就反映（不必等 10 張都算完）；之後再兩次 `poll_once()` 全部完成，`indexed == 9`（10 張刪 1） |
| 照片資料夾 | `test_indexer.py`：`NAS_PHOTO_DIR` 指向不存在的路徑 → 建構 `Indexer` 後資料夾存在、有一行 INFO；執行中把資料夾改名移走 → `poll_once()` 不丟例外、索引不變、只記一次 WARNING |
| 隱藏檔與符號連結 | `test_indexer.py`：照片資料夾裡放 `.hidden.png`、`.thumbs/x.png`（隱藏資料夾）、指向資料夾內圖片的檔案符號連結、指向資料夾外圖片的檔案符號連結、指向外部資料夾的目錄符號連結（裡面有圖）→ `poll_once()` 後只有一般檔案被索引，以上都不在清單；`a.png:Zone.Identifier` 不產生 WARNING。無法建立符號連結的環境用 `skipUnless` 標明（WSL ext4 可以） |
| 孤兒時間 | `test_indexer.py`：注入 `wall_clock`，刪檔後 `orphaned_at` 是牆上時間；關閉後用新的 `Indexer`（monotonic 時鐘歸零）、`wall_clock` 前進 121 秒 → 孤兒 blob 和縮圖被刪；只前進 60 秒 → 還在 |
| 批次內同內容 | `test_indexer.py::test_duplicate_content_in_one_batch`：一次放入 `a.png`、`b.png` 內容完全相同 → `poll_once()` 後兩個路徑都在 `/api/photos`、`images_embedded == 1`、`embedded_since_start == 1`、沒有 WARNING 記錄；再改 `b.png` 的 mtime 不改內容 → 不會被當壞檔略過 |
| 執行緒 | `test_store.py`：從另一個執行緒用 API 的連線讀取不丟 `ProgrammingError`。`test_embedder.py`：兩個執行緒同時呼叫 `FakeEmbedder.embed_text`／`embed_images`，用鎖內的計數確認沒有同時進入 |
| AC-7 | 自動：`nas/__main__.py` 傳給 uvicorn 的 host 是 `127.0.0.1`（mock `uvicorn.run`）。手動：`ss -ltn` 和 Windows 瀏覽器開 `http://localhost:18650` |
| AC-8 | 自動：上述 import 檢查。手動（T5）：服務在 `IPAddressDeny=any` 下重啟，確認載入模型、索引、搜尋都成功；`systemd-run` 確認封鎖生效 |
| AC-9 | 自動：`ClipEmbedder` 的裝置選擇函式抽成純函式 `choose_device(setting, cuda_available)` 測試。手動：預設啟動看日誌 `cuda`；`NAS_DEVICE=cpu` 重啟看日誌 `cpu` 並完成索引、搜尋 |
| AC-10 | 手動（T6）：清空索引重啟，`journalctl` 看首次索引耗時；`curl -w %{time_total}` 量搜尋 10 次；記進 README |
| AC-11 | 手動（T6）：五個詞各看前 5 張，記錄結果 |
| AC-12 | 手動（T6）：`wsl --shutdown`，重開 WSL 計時，`systemctl status mini-ai-nas`、瀏覽器開網頁 |
| 部署帶到前端 | 自動：`test_api.py`：`web/dist` 不存在時 `GET /` 回 503；存在時（測試用暫存 dist 放一個 `index.html`）回 200。install.sh 部署步驟本身在 `web/dist/index.html` 不存在時非零結束、不替換 `app`。手動（T5、T6）：部署後 `test -f ~/.local/lib/mini-ai-nas/app/web/dist/index.html`；服務起來後 `curl -fsS http://127.0.0.1:18650/ \| grep -q 'id="root"'`，再從該頁抓一個 `/assets/*.js` 回 200 |
| AC-13 | 自動：`tests/test_fetch_samples.py` 用小型假 CSV 驗證挑選規則（授權過濾、交集、不重複、示範與主圖庫不重疊、出處清單欄位完整、示範資料夾在照片資料夾內時拒絕）；`test_api.py` 驗證查得到／查不到出處時的欄位。前端 vitest：author 是 null 時顯示「未提供」。手動：T6 檢查 `credits.csv` 行數 = 照片數 |
| AC-14 | 前端 vitest（假計時器）：每 3 秒呼叫 `/api/status`、顯示「已索引 N 張」、`pending > 0` 時顯示「處理中」、數字更新不重新整理。API 計數一致由 AC-1 測試涵蓋。手動：T6 新增一張看 15 秒內更新 |
| AC-15 | `test_api.py`：不存在的 ID → 404；`/api/photos/..%2F..%2Fetc%2Fpasswd/full`、`/api/photos/%2Fetc%2Fpasswd/full` → 4xx 且內容不是該檔；資料庫裡被手動塞入 `../outside.jpg` 的 relpath、或照片被換成指向外部的符號連結 → 404 |
| AC-16 | 手動（T6）：`systemctl show -p User mini-ai-nas`、`ps -o user= -C python` |
| AC-17 | 前端 vitest：格狀 20 張、分數文字、最高分長條寬 100%、其他依比例；點縮圖開大圖顯示檔名、作者、授權；關閉回到結果。手動：T6 實機看 |
| AC-18 | `test_indexer.py`：同一路徑換成不同內容（不同顏色），`poll_once()` 後向量更新、用新顏色文字搜尋排第一、`embedded_since_start` +1。`test_indexer.py::test_content_change_orphans_old_blob`：換內容後舊 sha256 的 blob `orphaned_at` 有值；`wall_clock` 前進 121 秒、佇列空時 `poll_once()` → 舊 blob 和舊縮圖檔被刪，新的還在；另一路徑也參照舊內容時，舊 blob 不標孤兒。`test_api.py`：換內容後 `/api/photos/{id}` 的 `sha256` 變了；`thumb?v=<新sha>` 回 `max-age=86400` 和新 ETag，`thumb?v=<舊sha>` 回新內容且 `Cache-Control: no-cache`；`If-None-Match` 等於目前 ETag → 304。`/full` 的 `Content-Type` 依 `blobs.format`（把 PNG 內容存成 `.jpg` 檔名 → `image/png`）。前端 vitest：縮圖和大圖的 `src` 含 `?v=<sha256>`，sha256 變了 `src` 跟著變 |
| AC-19 | `test_indexer.py`＋`test_api.py`：出處清單有某雜湊，檔案改名後 `/api/photos/{新id}` 作者正確。手動：T6 拖示範照片並改名 |
| AC-20 | `test_api.py`：embedder 尚未就緒時搜尋回 200、`state == "loading"`。前端 vitest：顯示「模型載入中」 |
| AC-21 | `test_api.py`：帶 `Origin: http://evil.example` 的請求，回應沒有 `Access-Control-Allow-Origin`；`Host: evil.example`、`Host: 192.168.1.5:18650` → 400；`Host: localhost:18650`、`Host: 127.0.0.1:18650` → 200 |
| AC-22 | `test_search.py`：最高分低於門檻 → `low_match: true`；高於 → false。前端 vitest：`low_match` 時顯示「沒有很符合的照片，以下是最接近的」。手動：T6 用「飛機」「貓」實測並設定門檻 |
| AC-23 | `test_indexer.py`：測試設定 `NAS_MAX_PIXELS=10000`、`NAS_MAX_FILE_MB` 小值，超過的圖被略過並記一行原因，其他照常；確認大圖沒被 `load()`（mock 或用像素上限前就擋下的檔頭檢查） |

`scripts/verify.sh` 的結構（T-V 先寫好骨架，見「任務拆分」）：
1. 在 Windows（Git Bash，`uname -s` 是 `MINGW*`／`MSYS*`）執行時轉到 WSL 裡跑同一支腳本。寫法固定如下，不要自己拼 `/mnt/c/...` 路徑：
   ```bash
   WIN_ROOT="$(cygpath -w "$PWD")"          # 例 C:\Users\owner\Desktop\Jack研究室\mini-ai-nas
   export WSLENV="VERIFY_SOURCE_ROOT/p:NAS_DEV_VENV${WSLENV:+:$WSLENV}"
   MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*' \
     exec wsl.exe --cd "$WIN_ROOT" -e bash scripts/verify.sh "$@"
   ```
   - `MSYS_NO_PATHCONV=1`／`MSYS2_ARG_CONV_EXCL='*'`：不讓 Git Bash 把參數裡像路徑的字串（`scripts/verify.sh`、`/p`）改寫成 Windows 路徑。
   - `--cd` 接 Windows 路徑，由 WSL 自己轉成 `/mnt/c/...`，不經過 `wslpath`，避開中文路徑在兩邊編碼轉換的問題。`VERIFY_SOURCE_ROOT` 用 `WSLENV` 的 `/p` 旗標讓 WSL 轉換路徑。
   - WSL 端（`uname -s` 是 `Linux`）直接往下執行，不再轉送。
   - **T-V 必須在實際的專案路徑（含「Jack研究室」中文資料夾）從 Git Bash 跑一次** `bash scripts/verify.sh` 和 `bash scripts/check-verify.sh`，確認 WSL 端的 `pwd` 正確、能讀到 `tests/`、最後印出 PASS；結果寫進本設計「已實測」表。
2. **PATH 不靠登入 shell**：`wsl.exe -e bash` 是非登入、非互動 shell，不會讀 `~/.profile`／`~/.bashrc`，`~/.local/bin` 不在 PATH。WSL 端一進腳本就 `export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"`（npm 的 shebang 是 `#!/usr/bin/env node`，所以必須靠 PATH 找到 node，不能只寫 npm 的絕對路徑）；接著用 `command -v node`、`command -v npm` 確認，找不到就印 `FAIL: node/npm not found in ~/.local/bin` 並結束。Python 一律用 venv 的絕對路徑 `${NAS_DEV_VENV:-$HOME/.venvs/mini-ai-nas-dev}/bin/python`。
3. 檢查清單分兩個陣列，最後合併執行：
   ```bash
   # ---- backend checks (T1a, then T1b) ----
   BACKEND_CHECKS=(
     "python unit tests|$DEV_PY -m unittest discover -s tests -t . -v"
   )
   # ---- end backend checks ----

   # ---- frontend checks (T2 owns this block) ----
   FRONTEND_CHECKS=(
   )
   # ---- end frontend checks ----

   CHECKS=("${BACKEND_CHECKS[@]}" "${FRONTEND_CHECKS[@]}")
   ```
   - 後端：dev venv 不存在就印 FAIL 並提示安裝步驟（不自動安裝）。
   - 前端（T2 填）：`npm --prefix web ci --prefer-offline --no-audit --no-fund`（優先用 WSL 的 npm 快取，`check-verify.sh` 每個破壞項目的副本才不會每次重新下載；`node_modules` 已存在且 `package-lock.json` 的雜湊和上次相同就略過，雜湊存在 `web/node_modules/.lock-sha`）、`npm --prefix web run typecheck`、`npm --prefix web test -- --run`、`npm --prefix web run build`。build 輸出在 `web/dist`（專案內，平行 worktree 互不干擾）。

**`check-verify.sh` 在 WSL 裡跑**：`check-verify.sh` 是範本檔，不改它；它用 `mktemp -d` 建副本並在副本裡跑 `verify.sh`。從 Git Bash 直接跑時 `mktemp` 會落在 Windows 暫存資料夾，副本裡的 verify.sh 再轉送 WSL 就變成在 `/mnt/c` 上 `npm ci`、跑測試，很慢。所以規定執行方式是：
```bash
MSYS_NO_PATHCONV=1 wsl.exe --cd "$(cygpath -w "$PWD")" -e bash -c 'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"; bash scripts/check-verify.sh'
```
這樣 `mktemp` 落在 Linux 的 `/tmp`，副本裡的 verify.sh 偵測到自己已經在 Linux 就直接跑。T-V 把這行寫在 `verify.sh` 開頭的註解裡並實測一次（README 歸 T5，T5 在 README 的「開發」一節照抄這行）；也要確認 WSL 裡的 `git status` 在這個 repo 是乾淨的（行尾設定和 Windows 端一致，否則 check-verify 的副本會有差異）。

`scripts/mutations.txt` 也分兩段（`# ---- backend (T1a, T1b) ----`、`# ---- frontend (T2) ----`，中間隔一行空白註解），各任務只在自己的段落加行（T1a、T1b 共用 backend 段，所以兩者依序做）。至少要有：
- 後端 T1a：改名時不查既有雜湊（一律重算）；model_id 變更時只清 blobs 不清 paths；`INSERT OR IGNORE` 改成 `INSERT`；換內容時不標舊 blob 孤兒；每批後不重建記憶體索引（改成全部做完才重建）；不跳過符號連結
- 後端 T1b：監聽位址改 `0.0.0.0`（`nas/__main__.py`）；搜尋結果上限 20 改 21；拿掉 200 字檢查；不檢查 realpath 在照片資料夾內；`allowed_hosts` 加 `"*"`；縮圖 `v` 不符時仍回 `max-age`
- 前端（T2）：長條寬度不除以最高分；狀態輪詢間隔改成 30 秒；出處查不到時不顯示「未提供」；縮圖網址不帶 `?v=`

## 任務拆分

每項任務都在自己的工作分支；「可以改的檔案」以外不要動。

| 任務 | 目標 | 可以改的檔案 | 對應 AC | 先決 |
|---|---|---|---|---|
| **T0 環境與模型實測**（主要 chat，需使用者同意） | 問使用者後：用 uv 建 dev venv 和部署 venv、安裝 Python 套件（給出實際下載量）、用「選定的模型」的 `allow_patterns` 下載模型、實測 transformers 能否載入 `.bin`、**在擋網路＋`HF_HUB_OFFLINE=1` 下離線載入 model 和 processor 並算一次向量**（缺檔就補進 `allow_patterns`，並通知 T4）、繁簡中文各一組詞的分數、GPU／CPU 單張推論時間；把確切版本寫進 requirements | `requirements.txt`、`requirements-ml.txt`、本設計檔「已實測」表和 `allow_patterns` | AC-8、AC-9、AC-10、AC-11 的前置 | 使用者同意相依套件和下載 |
| **T-V verify.sh 骨架**（主要 chat，T1a、T2 開分支**之前**併入） | 把 `scripts/verify.sh` 改成「驗證方式」寫的結構：Git Bash → WSL 轉送（`MSYS_NO_PATHCONV=1`＋`wsl.exe --cd`）、明確 PATH、`DEV_PY` 絕對路徑、`BACKEND_CHECKS`（先放現有的 unittest 一行）和空的 `FRONTEND_CHECKS` 兩段；`mutations.txt` 加兩段標題，保留現有一行；**`.gitignore` 加 `web/node_modules/`、`web/dist/`**（三個檔同一個 commit 併入）。在含「Jack研究室」的實際路徑從 Git Bash 跑 `verify.sh`，並照「`check-verify.sh` 在 WSL 裡跑」的指令跑 `check-verify.sh`，兩者都 PASS，結果記進「已實測」表 | `scripts/verify.sh`、`scripts/mutations.txt`、`.gitignore`、本設計檔「已實測」表 | 完成的定義 | dev venv 已建（T0） |
| **T1a 索引核心** | config、store、imaging、embedder（含 Fake）、vector_index、indexer 和對應測試；mutations.txt backend 段加 T1a 的破壞項目 | `nas/__init__.py`、`nas/{config,store,imaging,embedder,vector_index,indexer}.py`、`tests/test_{config,store,imaging,embedder,vector_index,indexer}.py`、`scripts/verify.sh` 的 backend 段（需要的話）、`scripts/mutations.txt` 的 backend 段 | AC-1～AC-3、AC-6、AC-8（Fake）、AC-9（`choose_device`）、AC-18、AC-23 | T-V；T0 的 requirements.txt（只需要輕量套件，可以和 T0 的模型下載同時做） |
| **T1b 搜尋與 API** | search、credits、api、`__main__` 和對應測試（含 `test_api.py` 的端對端測試、`test_no_network.py`）；mutations.txt backend 段加 T1b 的破壞項目 | `nas/{search,credits,api,__main__}.py`、`tests/test_{search,credits,api,main,no_network}.py`、`scripts/verify.sh` 的 backend 段（需要的話）、`scripts/mutations.txt` 的 backend 段 | AC-4、AC-5、AC-7、AC-8（import 檢查）、AC-13（API）、AC-15、AC-18（快取標頭）、AC-19～AC-22 | **T1a 併入主分支後**才從主分支開分支（和 T1a 共用 backend 段，不能平行） |
| **T2 前端** | `web/` React＋Vite＋TS，照上面 API 契約（縮圖、大圖網址帶 `?v=<sha256>`）；vitest 測試；`package.json` 有 `typecheck`、`test`、`build`；Vite dev 代理到 18650；**在自己的分支把前端四行填進 verify.sh 的 frontend 段、前端破壞項目填進 mutations.txt 的 frontend 段**，所以併入前 T2 分支的 `verify.sh` 就會真的跑 typecheck／vitest／build | `web/**`、`scripts/verify.sh` 的 frontend 段、`scripts/mutations.txt` 的 frontend 段 | AC-5、AC-13（顯示）、AC-14、AC-17、AC-18（快取網址）、AC-20、AC-22 | T-V；API 契約 |
| **T3 範例圖庫腳本** | `scripts/fetch_sample_photos.py`（`--plan`、`--yes`）和假 CSV 測試 | `scripts/fetch_sample_photos.py`、`tests/test_fetch_samples.py`、`tests/fixtures/openimages/**` | AC-13、行為 2 | 無 |
| **T4 模型下載工具** | `nas/tools/fetch_model.py`：固定 revision、用「選定的模型」的 `allow_patterns`、寫到 `NAS_MODEL_DIR`；設 `HF_HOME` 避免寫共用快取。**`huggingface_hub` 只在下載函式裡 import**；測試用 `unittest.mock.patch.dict(sys.modules, {"huggingface_hub": 假模組})` 注入假的 `snapshot_download`，檢查 repo、revision、allow_patterns、local_dir，不連網、dev venv 沒裝 huggingface_hub 也能跑；另一個測試確認 `import nas.tools.fetch_model` 不會把 `huggingface_hub` 放進 `sys.modules` | `nas/tools/**`、`tests/test_fetch_model.py` | 行為 1、AC-8 | 無 |
| **T5 部署與 README** | systemd 單元範本、`install.sh`（每步說明＋y/N：建 venv、裝套件、下載模型、`--plan` 再 `--yes` 下載圖庫、部署程式碼（照「部署程式碼」一節：在部署目錄裡 `npm ci`＋build、檢查 `web/dist/index.html`、才替換）、寫 config.env、sudo 安裝並啟用服務）、`uninstall.sh`（照「解除安裝」一節，含刪單元檔、`daemon-reload`、刪 `~/.config/mini-ai-nas/`）、README（展示步驟第一步寫「保持一個 WSL 視窗開著，關掉後約 20 秒 WSL 會關機、服務跟著停」；模型授權照實寫推定）；install.sh 支援 `NAS_APP_ROOT`（見「部署程式碼」）；手動測 `IPAddressDeny`，以及 `NAS_APP_ROOT="$(mktemp -d)" bash scripts/install.sh --deploy-only` 看 dist 有帶到、正式的 `~/.local/lib/mini-ai-nas` 沒被動到；README「開發」一節照抄 verify.sh 開頭的 check-verify 執行指令 | `deploy/**`、`scripts/install.sh`、`scripts/uninstall.sh`、`README.md` | AC-8、AC-12、AC-16、行為 1、10、解除安裝 | 介面以本設計為準，可平行寫；實際安裝要等 T1a、T1b、T2～T4 併入 |
| **T6 實機驗收**（主要 chat＋使用者） | 經使用者同意執行 install.sh；手動驗 AC-7、8、9、10、11、12、16、19、22 和「部署帶到前端」；設定 `NAS_LOW_SCORE_THRESHOLD` 預設值；實測數字記進 README；最後試跑 uninstall.sh 確認單元檔、config 都清掉 | `nas/config.py` 的門檻預設值、`README.md` | 手動 AC 全部 | T1a、T1b、T2～T5 併入 |

相依關係：

```
T0 ─→ T-V ─┬─→ T1a ─→ T1b ─┐
           ├─→ T2 ─────────┤
           ├─→ T3 ─────────┼─→ T6
           ├─→ T4 ─────────┤
           └─→ T5 ─────────┘
```

- T-V 併入後，**T1a、T2、T3、T4、T5 可以用 `/delegate` 同時派 `implementer`**；T1b 要等 T1a 併入主分支，再從主分支開分支。除了 `verify.sh`／`mutations.txt` 的分段，檔案範圍互不重疊；`.gitignore` 只有 T-V 改。
- T2、T5 只依賴本設計的 API 契約，不用等 T1b。T5 的實際安裝要等全部併入（在 T6 做）。

`verify.sh`／`mutations.txt` 怎麼避免衝突：
- T-V 先把兩個檔切成 backend 段和 frontend 段，兩段之間隔著不會被改的標記行（`# ---- end backend checks ----`、空行、`# ---- frontend checks ... ----`）。T1a、T1b 只能改 backend 段裡的行，T2 只能改 frontend 段裡的行，兩段以外（WSL 轉送、PATH、執行迴圈）任何任務都不能動；要改就回報主要 chat。
- T1a 和 T1b 都改 backend 段，所以依序做：T1b 從已含 T1a 的主分支開分支，不會衝突。
- backend 和 frontend 的分支改的是不相鄰的行，git 會自動合併。併入時如果還是衝突，主要 chat 保留兩邊的段落內容即可（兩段互不相干），併入後重跑 `verify.sh`。
- T3、T4 的測試放在 `tests/`，會被 backend 段的 `unittest discover` 自動跑到，不用改 verify.sh。

## 需要使用者決定

> **使用者決定（2026-12-09，主要 chat 詢問）**：第 1 項選 GPU 版 torch、接受約 3.5～4.5 GB 下載量，並同意全部相依套件（含 `huggingface_hub`）；第 2、5 項同意下載；第 3 項接受「依 GitHub repo 推定 MIT」，用這個模型；第 4 項同意用 sudo 安裝並啟用 systemd 服務（實際執行前仍會先告知）。第 6 項使用者已接受（2026-12-09）。

1. **新增相依套件**（「相依套件」一節的 Python 和 npm 清單），以及**下載量約 3.5～4.5 GB**，超過規格寫的 1～3 GB（主要是 torch 綁的 CUDA 13 函式庫）。替代方案是 CPU 版 torch，見「風險與替代方案」。
2. **下載模型** `OFA-Sys/chinese-clip-vit-base-patch16`（約 753 MB）。
3. **模型授權待確認：HF 模型卡沒有標授權；由官方 GitHub repo `OFA-Sys/Chinese-CLIP` 的 MIT 推定。** 這不是模型卡明文，請使用者確認接受這個推定（README 照實寫「推定」），或要求改選有明確授權的模型。
4. **改 WSL 系統設定**：install.sh 會用 sudo 安裝並啟用 systemd 系統服務（T6 執行時逐步問）；uninstall.sh 同樣用 sudo 移除。
5. **範例圖庫**：Open Images validation 分割、CC BY 2.0 照片約 320 張（50～80 MB）＋中繼資料 44 MB。
6. **換模型時全部重算**：`model_id` 變了就清空索引裡的路徑和向量、從頭建（照片和縮圖不動）。規格沒寫這個情況；這是唯一不會留下舊模型向量的簡單做法，列出來讓使用者知道。
