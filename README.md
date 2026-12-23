# Discord Guild Agent v2

私人自架的 Discord 治理程式。**模型判斷該怎麼處理，程式負責權限、交付、驗證和到期複查。** 一般成員可以提出管理申請，Agent 在授權範圍內自主裁決，不需要每案人工批准。Discord 的實際擁有者、角色層級、權限與平台規則仍然有效。

這是 **2.0.0a1 離線驗證版**，不是正式環境驗收。沒有沿用 v1 的自動啟動行為；`python -m src.main` 不帶參數只顯示用法，不會偷偷登入舊 bot。v2 不讀取舊設定、不自動匯入真實資料，也不會以另一個模型替代失效的供應商。

## 最快試跑（不需要任何帳號或憑證）

在專案目錄使用 Python 3.12 或 3.13。以下為 Windows PowerShell 範例；其他系統將直譯器路徑換成 `.venv-v2/bin/python`。

```powershell
py -3.13 -m venv .venv-v2
$py = ".\.venv-v2\Scripts\python.exe"
& $py -m pip install ".[dev,web]"
& $py -m src.dga check --config config.v2.example.yaml
& $py -m src.dga demo
& $py -m src.dga replay
& $py -m src.dga replay --independent
```

如果使用 uv 建立了不含 pip 的環境，改用 `uv pip install --python $py ".[dev,web]"`。正式套件只包含 v2 與相容入口；`dev` 額外提供舊版特徵測試所需套件，`web` 是本機管理介面，`media` 是選用圖片驗證。安裝後亦可用 `dga` 取代 `python -m src.dga`。

`demo` 在暫存目錄開啟 SQLite，使用合成申請、腳本模型與模擬 Discord。遠端身分組變更後故意中斷工作，重開執行環境並將時鐘推進七天。預期 `role_dispatches` 為 `1`，重啟後狀態 `verified`，無人聊天時仍完成複查並得到 `retained`。另有子程序硬中止測試。`replay` 的供應商耗時是合成的，不能當作線上服務的延遲保證。

## 運作方式

| 輸入 | 路徑 |
|---|---|
| 一般對話與模糊事件 | 在相容的閱覽範圍內合併，Decision Model 只能選擇路由，沒有變更工具 |
| 直接提及、回覆、私密請求、申請或檢舉 | 持久化後直接交給主流程，無須等五則訊息。受理不等於同意 |
| 已承諾的喚醒、監看或複查 | 資料庫排程推動，與聊天流量無關；重新評估與保證喚醒是不同操作 |
| 角色、版面、發言等外部變更 | 綁定執行身分與目標，保存意圖；查驗實際狀態，未知結果不盲目重送 |
| 操作員停止／恢復 | 不經模型。停止新操作；已送出的請求可能完成，須另行查核 |

`/admin options`、`/admin apply`、`/report`、`/case status`、`/case amend`、`/case withdraw`、`/ask`、`/tasks` 提供私密互動。申請人看到的內容和內部審議分開；案件核准、實際授權、通知也各有狀態。角色原先就有或來源不明時，不自動收回。

## 管理介面

僅在設定明確啟用後綁定本機。所有資料、控制和下載都要驗證；不在網址、localStorage 或檔案裡保存操作員憑證。預覽為實際前端搭配**合成資料**，不代表正式伺服器狀態。

![桌面版治理中心](docs/images/dashboard.png)

[手機版畫面](docs/images/dashboard-mobile.png) · [設定範例](config.v2.example.yaml) · [遷移、急停與復原手冊](docs/operations.md)

## 開發與驗收

```powershell
& $py -B -m pytest -q
& $py -m ruff check src/dga src/main.py tests scripts
& $py -m ruff format --check src/dga src/main.py tests scripts
& $py -m mypy --explicit-package-bases src/dga src/main.py
& $py -m scripts.evaluate_attention
```

最後一個指令只跑「永遠觀察」基準；沒有實際模型分數。選用瀏覽器驗收：安裝 `preview` extra 與本機 Chrome，執行 `python -m scripts.preview_dashboard --channel chrome`。測試透過 ASGI 攔截，不開外部服務，會覆寫 `docs/images` 內兩張預覽圖；可指定 `--output`。

開發者文件：

- [架構決策、基準與 v1 反例](docs/implementation.md)
- [工具對照表與縮限內容](docs/tools.md)
- [驗收情境、量測與未驗證事項](docs/acceptance.md)
- [執行手冊與安全切換](docs/operations.md)

**不要以預設設定直接上線。** 真正的模型品質、外部資料處理條款、實際 Gateway intents、Discord 權限與生產資料庫都必須另行驗證。
