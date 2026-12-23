# R2 驗收對照

**範圍：Windows 本機離線測試，不是 Discord 正式伺服器、第三方 API 或模型品質的驗收。**
表中每一列都有可執行的測試或對照。`tests/test_<模組>.py` 為對應檔案，情境號碼與 R2 一致。測試包含失敗、拒絕、降級與未知結果；通過不代表每個操作都應該被允許。

### 本次驗證紀錄（2026-12-23）

- Python 3.12.15：254 passed、0 skipped。discord.py 匯入 `audioop` 時有一則上游棄用警告。
- Python 3.13.5：254 passed、0 skipped。這是同一組測試在不同環境重跑，非 508 個獨立案例。
- Ruff 檢查與格式通過，mypy strict 檢查 45 個 v2 和入口來源檔。已加入 Windows、Ubuntu 的 CI 設定，未聲稱遠端 CI 已執行。
- Chrome 無頭實測：1410 px 與 390 px 寬度，各切換八個工作區；查看任務詳情、全域停止及恢復。另以臨時 loopback 服務驗證未驗證請求拒絕、已驗證查詢、停止、恢復及關閉。所有輸入都是合成資料。
- 以獨立 Python 子程序在模擬 Discord 已變更身分組、SQLite 尚未記錄回應時硬中止。下個程序讀回身分組、未再發出授權，七天後完成複查。
- 可安裝 wheel 在乾淨環境中以 `dga demo` 驗證，包含 11 份遷移及 3 份靜態介面檔。發布內容採白名單，不包含 v1 正式設定。

## 主要情境

| ID | 驗證重點 | 測試模組 |
|---|---|---|
| T01 | 單一提及會在短視窗結束後直接進主流程 | attention |
| T02 | 同一發話者的後續碎句合併，已領取的批次不再改變 | attention |
| T03 | 大量普通事件有界，超量另計；合成重播檢查每個事件恰被涵蓋一次 | attention、process_recovery |
| T04 | 主模型透過工具設定喚醒。假時鐘到期，即使沒有訊息也直接執行 | attention、governance |
| T05 | 過期租約、重複輪詢、真實子程序硬中止後的效果與複查復原 | durable、process_recovery |
| T06 | 判斷模型輸出無效、無法使用時直接請求仍受理，普通事件有限次重試 | attention |
| T07 | 兩個 guild 同時工作；上下文、效果、私人檔案隔離 | durable、files |
| T08 | 同一 session 不可重複領取；工具結果完整配對 | durable、context |
| T09 | 重讀相同資源；已達目標不再寫入，過時的相衝計畫受阻 | fences |
| T10 | 工具不存在、JSON 損壞或越權欄位都有配對的結構化結果 | durable、context、fences |
| T11 | 模擬伺服器已收到訊息但客戶端逾時。以 nonce 或已知 ID 查核，不另發 fallback | discord_http、durable、fences |
| T12 | 耗盡回合、token 或牆鐘時間，任務受阻而不是假完成 | durable、fences |
| T13 | 原子呼叫群組、schema 費用、執行中壓縮、目標與計畫保留 | context |
| T14 | 不可信控制指令無法變更保護範圍；檔案與網頁都是證據，不是執行指令 | fences、attention、web、files |
| T15 | 實際註冊的 `/admin apply` 回呼，以普通成員身分送件；補件、拒絕及申覆 | gateway、discord_http、governance |
| T16 | Chat Completions 與 Discord HTTP 雙重替身：受理、批准、實際請求形狀、讀回、七天後複查 | discord_http、governance |
| T17 | 不准未列名、被保護、權限或層級不符的角色 | governance、routes |
| T18 | 模型進行中停止、停止跨重啟保存、已派出效果仍查核 | durable、maintenance |
| T19 | 真正的 `nsfw` 欄位、文字與論壇建立／編輯、標籤和無法驗證的失敗分支 | layout、routes、discord_http |
| T20 | 多 bot 及回流訊息不會引發接力回覆；保留已驗證的會話連續性 | gateway、attention、provenance |
| T21 | 期限、無有效多數、平手、棄權、未達法定人數 | council |
| T22 | 監看過期、冷卻、取消及已排入但尚未開始的舊世代 | attention、durable |
| T23 | SearXNG 參數、結果去重、來源 ID、摘錄、引用、過期及未設定時明確不可用 | web |
| T24 | 檢查每次重新導向、DNS 混合答案、公網 IP、所選 socket 目的地、內容上限 | web |
| T25 | 路徑、裝置名、替身 symlink、偽造 MIME、非文字及未授權附件 | files |
| T26 | Markdown 寫入、編輯、查詢、舊版、限時匯出、授權下載 | files、dashboard |
| T27 | 不同 guild、頻道、根任務拿不到私有檔案；禁止私密轉共享 | files、dashboard |
| T28 | HTTP 429、回應時間、模型暫停、平台單次嘗試、不在 SDK 裡隱式重送 | discord_http、attention、durable |
| T29 | 指令與人格、工具註冊、不同的作用域／角色簽章、舊規則對照 | baseline、gateway、registry、routes、media_notices |
| T30 | 既有授權伺服器的多分類藍圖，父子依賴、真實欄位比對及逐項結果 | layout |

## R2 反例

| ID | 驗證重點 | 測試模組 |
|---|---|---|
| T31 | 派送 callback 出錯、插入決策前注入 SQL 故障；交易回滾且只產生一個後續工作 | durable、attention |
| T32 | 缺 batch、缺 handler、空模型結果不能完成 | durable |
| T33 | 同一訊息指定兩個收件人；各自保留觀察、只允許一個主要回應 | attention、gateway |
| T34 | 同服跨頻道隔離，來源刪除／權限變更、判斷後撤銷、衍生檔案與回覆失效 | context、provenance、discord_http、fences |
| T35 | Webhook 測試標記不進結果或稽核；Dashboard 不回傳憑證、提示或全文 | discord_http、dashboard |
| T36 | 先私密 defer，提交失敗不假受理；越過互動期限後仍可由本人查詢 | durable、gateway、discord_http |
| T37 | 角色權限／覆寫／委任變更、授權中撤回、原本持有、外部撤銷與來源不明 | governance、process_recovery、discord_http |
| T38 | `do not approve` 加供應商失敗不是贊成；拒絕重複或過期投票 | council |
| T39 | 過期工作不可再派送；已送出仍查核。影子環境不能寫入或同步指令 | durable、gateway、fences、discord_http |
| T40 | 持續流量、分流退避、有界重評估、直接請求獨立通道 | attention、process_recovery |
| T41 | 部分成功不重作已驗證項目，藍圖回應遺失、外部漂移、相同計畫零寫入 | layout |
| T42 | 遷移中斷、首裝中斷、模式隔離、完整備份與還原、停寫、失效舊匯出 | maintenance、durable |

## 量測與界限

`python -m src.dga replay` 使用實際 Journal、SQLite 與 Attention 工作領取程式，每兩秒在 12 個範圍各送一筆普通活動，從第 0 秒到第 58 秒，共 360 個事件。腳本模型總是回 `OBSERVE`，四個並行名額每個模擬秒各服務一批。`--independent` 將批次上限縮成一筆。此處的等待時間是**合成時鐘**從可處理到領取的時間，並非網路延遲或 SLA。

| 排程模式 | 事件 | 呼叫 | 第 60 秒待處理 | 等待 p95 | 最長等待 | 排空時間 |
|---|---:|---:|---:|---:|---:|---:|
| 獨立排隊 | 360 | 360 | 120 | 29 秒 | 31 秒 | 第 90 秒 |
| 領取前合併 | 360 | 244 | 4 | 2 秒 | 2 秒 | 第 61 秒 |

`python -m scripts.evaluate_attention` 使用 `tests/fixtures/judgment.json` 的十二段合成繁中情境，逐題建立獨立儲存。**永遠觀察的固定基準**符合 8/12 題，但漏掉所有 4 個應喚醒案例，這說明為什麼模型判斷和排程可靠性需要分開評估。這不是模型評分，也不是統計顯著的樣本。日後有另行核准的本機端點時，以 `--local-config <影子設定> --permit-local-model` 明確啟用合成輸入，記錄模型、樣本集摘要、重複試驗、誤喚醒、漏接與延遲。不得讓模型看標籤；不可把測試集直接拿去調提示。

## 尚未驗證

- 未使用正式供應商或任何真實 Discord guild；沒有真實模型品質、實際平台權限與部署負載的結論。測試中的 HTTP 傳輸為程式內替身，並非對外 API 測試。Gateway 事件缺失或平台狀態延遲不可能被模擬完全覆蓋。
- 正式資料庫後端、備份、靜態加密、資料提供者條款與實際成員授權範圍均待操作員確認。還原試驗使用獨立合成資料，只有單機 SQLite 路徑。
- 工具對照表是**名稱和契約**對照，不是舊參數完全相容或已逐個在正式環境執行的宣稱。`prune_members` 刻意停止整批刪人；保留預覽和逐一受限處理。
- 不保證遠端 exactly-once。無法還原來源的寫入可能必須人工查核。已派出的不可逆操作及歷史刪除不會因停止程序或還原資料庫而復原。
