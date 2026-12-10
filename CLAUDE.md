# mini-ai-nas

迷你 AI NAS 相片搜尋：在 Linux（WSL Ubuntu 24.04）上跑一個背景服務，監看照片資料夾、用支援中文的 CLIP 在本機建索引，網頁上用一句中文找照片。用來展示「裝置端 Linux 服務＋本機 AI 推論＋網頁介面」。目前在規劃階段。

## 驗證

改完後執行，並用 `verify-project` skill 回報結果：

```
bash scripts/verify.sh
```

## 什麼算完成

- `scripts/verify.sh` 印出 `PASS`。
- 回報時分開講「已驗證」和「未驗證」。
- 產品要在 WSL 的 Linux 環境裡實際跑起來；只在 Windows 通過測試不算完成。

## 寫程式的規則

- 照片、索引和模型都只留在本機，任何程式都不可以把照片或搜尋內容送到外部服務。
- 測試不可以下載模型或連網；需要模型的地方用假的向量產生器替代，真模型另外手動驗證。

## 必須先問使用者

- commit 到主分支、merge 和 push。
- 新增相依套件。
- 下載大型檔案（模型、資料集），以及要用哪個資料集和它的授權。
- 改動 WSL 系統設定（安裝系統套件、建立或啟用 systemd 服務）。
- 刪除使用者的檔案或資料夾。

## 分工

依改動類型決定，不用等使用者要求：

| 改動 | 做法 |
|---|---|
| 小修正：文案、單一錯誤、只動測試或破壞項目 | 主對話直接做 |
| 新功能、改產品行為（開工前） | 先用 `product-manager` skill 訪談使用者、寫規格到 `docs/specs/`，派 `product-architect` 對照產品藍圖 `docs/product-map.md`、派新的 `plan-reviewer` 審核，使用者確認規格後，派 `system-architect` 寫技術設計到 `docs/design/`、派新的 `architecture-reviewer` 審核，才寫程式。規格的驗收標準就是下一列的完成標準 |
| 新功能、改產品行為，或改到外部 API、計費、資料、遷移、權限、安全 | 開工作分支，可以自己實作或交給 `implementer`。`verify.sh` 通過後，**併入主分支前一定要派新的 `reviewer`**，只給任務目標、完成標準和分支名稱，不給實作說明。高風險問題修完要再派新的 `reviewer`，最多來回 2 次，之後問使用者。審查和修正都結束後，才跑完整的 `check-verify.sh`，通過才併入。它很慢，和審查同時跑，常常會因為要修正而白跑 |
| 2 項以上互不相干的任務 | 用 `/delegate`，`implementer` 用 worktree 平行做 |

- 使用者明確說這次不用審查，才可以略過 `reviewer`，回報時要寫「未經 reviewer 審查」。規劃也一樣：使用者說不用規劃才略過，回報時寫「未經規劃審核」。
- 拿不準算哪一類時，當成需要審查。
- 細節見 `ai-team-template/TEAM.md`。
- 開工時看一下 `.claude/upgrade-candidates.md`：沒標「已回顧」的有 3 筆以上，或最舊的超過 14 天，就用一句話提醒使用者可以跑 `/review-project`。不要自己跑。
