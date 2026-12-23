# DGA v2 操作、切換與復原

適用於單機、單一寫入者、少量自有伺服器的 **2.0.0a1**。本文提供給操作員審核；不是部署指令授權。**離線測試不需要任何 bot 或模型憑證。**

## 1. 保存現況，不就地覆蓋

1. 記錄現有部署版本、啟動方式、安裝相依性及**已去識別的資料庫類型**。不要把連線字串、真實對話、憑證或原始設定放入工單或版控。此專案的 v1 有四份 SQLite 遷移，PostgreSQL 工廠所引用的實作並不存在。不能由此推斷實際部署是 SQLite。若使用其他後端，先停在這一步，另做相容性與轉換驗證。
2. 使用資料庫支援的備份方式，將 v1 狀態、必要附件及設定分別保存到受限、加密的位置。在獨立位置試還原。執行中有 WAL 時，不能只複製主資料庫檔。請保留 v1 的原始版本與設定；**不要從新版程序啟動舊寫入者**。
3. `dga legacy-inventory --source <離線副本.db>` 僅讀取已知表的筆數與待處理數，不傳送、不列印內容。所有待處理工作先隔離，尤其是依賴遺失的記憶體 batch、未知角色授予、已發訊息及已刪資源。這不是資料轉換器。只在查明現況後，以新且有明確來源的任務承接必要義務。
4. **不自動匯入**舊聊天、摘要、工具參數、Webhook 結果與不明閱覽範圍的記憶。原始資料、ID 與歷史保留在 v1 備份。手動帶回仍需要的公開事實時，必須確認來源、刪除要求、保留期限和舊版 `/clear` 截點。歷史聊天絕不是保護規則。

## 2. 三種互相隔離的環境

從 `config.v2.example.yaml` 另製 v2 YAML。**不要使用舊版設定檔**。角色、伺服器、成員、頻道 ID 都是加引號的十進位字串。每個環境使用不同 DB、不同專用空白檔案根目錄；相對路徑以程序的工作目錄為準。服務帳號不得給予一般成員主機讀寫權。

| `deployment` | 適用範圍 |
|---|---|
| `simulation` | 內建 `demo` 和 `replay` 另用暫存資料。一般 `serve` 可提供本機檢視，不會假裝有模型 |
| `shadow` | 從明確提供的去識別 JSONL 重播，不連 Gateway、不註冊指令、不寫 Discord；預設不呼叫模型 |
| `live` | 必須另有正式啟動授權和切換確認。設定的 `armed_guilds` 要和命令列逐項相符，且每個 ID 都在 `guilds` 中 |

```powershell
# 以下只使用你另製的非正式 v2 設定，且 DB 路徑必須是全新的。
dga check --config config.v2.yaml
dga init --config config.v2.yaml
dga migrate --config config.v2.yaml
```

`check` 只驗證結構，不嘗試登入、確認金鑰或保證權限正常。`init` 拒絕覆寫。`migrate` 只接受已初始化的 v2 資料庫；版本及 SQL 校驗碼與結構改變在同一筆本地交易內提交。**所有開啟 v2 寫入儲存的命令都可能套用新遷移**，升級前先用原版本離線備份。異常的 schema、後端或部署模式應停止，不可另建空庫掩蓋問題。

### 離線影子重播

以新檔案將 `deployment` 設成 `shadow`，資料庫另選 `data/shadow.db`，保留 `armed_guilds: []`。在要處理合成文字的頻道上設 `content: true`。一個輸入範例（以下為合成資料）：

```json
{"scope":{"guild":"1001","channel":"3001","agent":"Steward"},"kind":"message.created","source_key":"test-1","actor":"2002","message_id":"9001","text":"有誰知道新人說明在哪裡？","direct":false}
```

```powershell
dga mirror --config shadow.yaml --source synthetic.jsonl
dga serve --config shadow.yaml
```

`mirror` 與 `serve` 不同時開同一庫。非正式 `serve` 需啟用 Dashboard。若要用**已核准且不轉發資料**的本機模型，另設 `local_shadow_inference: true`，每個模型 endpoint 都必須是 `127.0.0.1` 或 `::1`，明列允許的 `data` 類別，關閉 Web。程式不會代你查證本機代理是否轉發。沒有模型時狀態為 `offline_no_provider`，不是模型判斷的成功案例。不要把影子庫直接轉為正式庫。

## 3. 身分、能力與資料政策

- 受保護的 `operators` 是復原人員的 Discord 使用者 ID，非角色名稱或 Administrator 位元。保留 `recovery_channel`，不得同時出現在 `channels` 或 `managed_channels`。實際伺服器擁有者、bot、受保護角色持有者與層級不符者不得被代理任意處理。復原途徑另需作業系統管理權。
- `primary` 處理一般對話，具備 `bot_id` 和 `bot_token_env` 的角色才會開實體 bot。未綁定實體帳號的其他角色可作唯讀諮詢。不可把同一個 bot ID 配給兩個角色。`council` 需要獨立指定模型；投票以完整選民過半數、`quorum` 及必要投票者為準，不把未回應當作同意。一次諮詢、禁止遞迴，普通規則必須另由原任務採納。
- `channels` 是輸入白名單。`audience` 應符合 `@everyone` 實際可見性。`content`、`attachments`、`publish`、`operations` 和 `research` 分別控制原文、附件、發言、管理及研究。直接提及不會繞過資料開關。收集角色／成員／稽核等事件需要私密 `operations` 頻道且明列 `events`。僅第一個相符的管理頻道接收該類事件。角色與頻道只保存必要投影；重連重建快取不代表能取回斷線期間所有訊息。
- 於 Discord 開發者設定逐項驗證必要的 Gateway intents。訊息內容及附件可觸發 Message Content 需求；成員事件、私密查核或管理申請可能需要 Members；稽核、語音、發言及身分組操作仍須有實際的相應權限。使用 bot 帳號，不能自動化一般帳號。不要為方便直接授予全域 Administrator。
- 在 `tools` 指定允許的外部操作名稱。基本檢索、注意力和私人狀態功能由內建規則另行控管。需要管理的目標頻道必須預列於 `managed_channels`；版面藍圖只更新自己曾經成功綁定的資源。公開名稱、主題、暱稱及伺服器版面等操作需來自明確可公開、可發言的管理範圍，不能將私密證據變成公開中繼資料。不可逆操作還必須列於 `destructive`，且先留下有成功條件的計畫。預設不允許破壞性操作。
- `roles` 將可申請選項對應到固定角色、資格要求、`permission_ceiling` 和 `review_seconds`。`permission_ceiling` 是核准的權限位元上限，不是要寫入的權限。驗證現有角色、層級、覆寫前後差異及復原邊界。`cosmetic_roles` 只能管理明列、沒有權限及額外有效權限差異的角色。`allow_administrator` 不是越過上限或保護規則的捷徑。請使用精確、最小權限的試任角色。
- `mode: autonomous` 在切換後容許授權內的自主行動。`plan_only` 允許分析與本地記錄但不送出 Discord 效果；`observe_only` 另限制可用工具。兩者**都不是外部模型的資料授權**，也不是被動影子模式。不要把正式實例當作影子使用。
- `objectives` 可設定有限期任務，例如 `{key: review, channel_id: "3002", purpose: "Review open operational commitments", every_seconds: 86400, expires_at: "2027-02-01T00:00:00Z", occurrences: 7}`。日期僅為範例，須改成適當的未來期限。第一次符合條件時可立即觸發；選填 `event` 則改為事件驅動。不可藉此製造聊天流量。試任複查有獨立的必要義務檢查，不倚賴一般排程工具。

## 4. 模型與網路

各角色使用 OpenAI-compatible Chat Completions，`endpoint` 是已審核的 API 基底（非完整的聊天路徑），傳輸附加 `/chat/completions`。非本機要求 HTTPS。設定精確 `name`、`window`、`output`、`timeout`、`concurrency`、`retries`。必要時設 `output_parameter: max_completion_tokens`，預設 `max_tokens`。僅在服務支援時設 `json_mode: true`。不會偷偷換提供者、切 API 或重試另一模型。回報名稱不符時阻擋；核對固定別名後可明列 `accepted_aliases`。可用 `require_reported_model: true` 拒絕未回報名稱的相容服務。

`api_key_env`、`bot_token_env` 和 `dashboard.token_env` **只填環境變數名稱**。從受信任的服務管理器或秘密儲存注入；不在 YAML、命令列、瀏覽器網址、提示、紀錄或聊天貼入秘密。此版不自動搜尋或展開本機憑證檔，不接受未解析的插值符號。只有正式使用該路徑時才檢查憑證是否可用。

每個模型分別核准 `data: [public]`、`[private]` 或 `[case]` 的必要組合；沒有核准就不得傳送。實際使用前核對 Discord 的開發者條款、服務提供者協議、保留政策、告知及刪除程序。不拿 Discord 訊息訓練模型或進行人物評分。啟用 `vision` 時另核准圖片處理與 `image_reserve`；僅授權附件的單張受限 PNG/JPEG，拒絕額外敏感中繼資料、動畫與不支援格式。

Web 預設關閉。啟用須設定 `web.enabled`、公共頻道 `research`，搜尋需選定啟用 JSON 的 SearXNG `/search` 端點。此服務地址由操作員固定，不是模型傳入。查詢詞需來自當前公共證據或 `web.topics`；取回網址來自該簡報或搜尋結果。`domains` 可縮小範圍。查詢結果只是線索；`cite_sources` 區別已讀與未查證。每次重新導向都需經公網位址檢查，禁止代理、認證、自動解壓、私網與網站登入。網路過濾仍建議搭配主機防火牆。

## 5. 治理中心及資料保護

安裝 `web` extra，設定 `dashboard.enabled: true`。從程序環境注入至少 32 個無空白 ASCII 字元的隨機操作員憑證。預設 `http://127.0.0.1:8790/`，僅限本機，沒有跨來源授權。登入憑證只留在分頁記憶體。資料 API 要求 Bearer；變更另要求相符的 Origin、JSON 與 `X-DGA-Control: 1`。不要對網際網路公開這個端點。

附件工具只使用專用、未共用的 `files.root`。`txt/md/json/csv` 支援版本、限額、樂觀鎖定及受驗證的操作員下載；不接受任意主機路徑。檔案工具預設限於同一根任務；`allow_shared` 只開放明確建立的公共共享文件，不能把私密草稿複製成共享文件。Dashboard 匯出是版本固定、限時一小時的下載，CSV 另處理試算表公式。沒有公開下載連結，未實作 PDF、Office 或壓縮檔解析。

資料庫、歷史版本、備份與設定都應置於**受限且已啟用靜態加密**的磁碟或容器。應用程式本身不提供資料庫加密。將檔案權限限於專用服務帳號。`retention_days` 預設 30 天；到期清理內容、快取、終結工作及舊檔案版本。未完成的案件、未確定操作、必要證據與不含全文的稽核資料有不同保留需求，請定期人工審核。快取與歷史版本的清理有延遲，孤立檔案有一小時寬限。`dga cleanup --config <v2.yaml>` 在離線維護時執行；`/clear` 是當前對話截點，不等於刪除全部資料。被撤回或刪除的來源會使有關聯的後續工作失去授權。離線期間未收到的刪除請求需另行處理，包括舊備份。

## 6. 切換、急停、還原

**只在另有許可的隔離測試伺服器驗證成功後**才考慮切換。先停止 v1、核對舊請求狀態與備份、確認 v2 儲存及獨立復原途徑，再手動指定 `deployment: live`、`armed_guilds` 和 CLI 的 `--arm-guild`（每個伺服器一次）。不要留下兩個寫入者。v2 在同一服務帳號下另鎖定各伺服器；這不能封鎖另一台主機、另一帳號或 v1。

| 操作 | 命令或路徑 |
|---|---|
| 正式啟動語法，**本次未執行** | `dga serve --config <v2.yaml> --arm-guild <id>` |
| 首次安裝指令 | 只有經授權才附加 `--sync-commands`，僅註冊已指定 guild；若存在非本程式的命令則不覆寫。重連不自動同步 |
| 全域急停 | Dashboard，或本機 `dga stop --config <v2.yaml>`。不需模型或 Discord 正常 |
| 個別範圍停止 | Dashboard 的伺服器或 Agent 控制；`/stop` 限指定身分在復原頻道使用，作用於該 guild |
| 排空 | 停止新領取，讓現有工作結束；不等於急停 |
| 恢復 | 先查核未確定的操作，於對應層級恢復。`/resume` 不能解除更高層的停止。程式已停止時可用 `dga resume-offline --config <v2.yaml> --reviewed` 解除全域停止 |
| 離線備份 | `dga backup --config <v2.yaml> --destination <全新目錄>` |
| 隔離還原 | 使用同模式、全新 DB 和專用空白路徑的新設定：`dga restore --config <新設定> --source <備份目錄>` |
| 確認還原 | 查核變更、待辦、角色實況、後續刪除要求後，執行 `dga review-restore --config <新設定> --reconciled`。**仍保持全域停止**，舊工作隔離，匯出失效，來源不明的舊授權不自動撤銷 |

急停或取消不撤銷已送出的請求。對 `unknown`，先查實際資源、發送者與稽核證據，再重啟原工作以便唯讀比對。不可僅靠同名物件確認；無法確定時保留受阻狀態，不要清空效果紀錄或直接重跑整批。若要撤回版本，先停止 v2，保存離線副本與待查清單，對照 Discord 實況後才以舊版程式及**舊版專用資料庫**恢復。刪除過的訊息、頻道、原始 ID 及歷史不能靠回退資料庫復原。

## 7. 既有指令與移除計畫

`/tasks` 限本人；`/memory`、`/summary` 僅操作員可看當前範圍索引。`/logs`、`/verbose` 顯示精簡代碼，不再把內部步驟逐條發到頻道。`/max-tool-calling-rounds` 只能下調至設定上限以內。`/reload-config` 不再是假成功的熱更新，改為人工檢查、排空及重啟。開發樹中 `src/dga` 以外的 v1 模組是**棄用的參照程式**，不在 v2 發布套件及啟動鏈裡。等隔離測試伺服器、還原及舊功能對照經操作員接受後，再另行移除這些來源與相應的 v1 特徵測試。必要時回到原始提交 `d340def` 另取 v1，不在 v2 中重開舊 runtime。
