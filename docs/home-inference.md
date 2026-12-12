# 家用模型 API

桌機的 RTX 4090 執行 Qwen4。DGX Spark 執行 DeepSeek V4 Flash 與 MiniMax H3。共用入口將每個文字請求交給指定模型，影片則回傳可追蹤的工作編號。這個部署使用獨立的設定與監聽位址，原有的 modelctl、static Compose 和 managed scheduler 各自沿用原契約。

| API 模型 | 執行端 | 輸出 |
| --- | --- | --- |
| `qwen4-35b-a3b` | 桌機 llama.cpp b12973，單一推論槽 | 文字 |
| `deepseek-v4-flash` | Spark llama.cpp b13099，與 H3 輪流載入 | 文字 |
| `minimax-h3` | Spark FL2VA，與文字共用 GPU | MP4，含 AAC 音軌 |

## 啟動與串接

以[設定範例](../deploy/home-inference/config.example.json)填寫既有 loopback 轉送、各服務的私有 bearer 檔和 H3 擁有者金鑰檔。執行帳號必須能安全讀取各檔。一般 bearer 檔權限為 0400 或 0600。H3 金鑰的目錄由執行帳號持有且權限 0700。移轉既有部署時沿用原本的金鑰、呼叫端名稱與影片資料庫，使原工作仍可查詢。

```sh
uv run --locked modelctl home-api --config /path/to/home-api.json
```

這個入口供 Linux 主機執行，只監聽 IPv4 loopback。HP 的機器 API 由模型程序直接回應。網頁登入在另一個程序，驗證 session 後使用專屬憑證，將成員身分和請求送到模型 API。重啟網頁不影響機器 API 或 Spark 上已接受的影片工作。所有文字與影片皆通過同一模型服務與派送鎖。桌機 Qwen 可容一個待送請求，等待最久為設定中的 control timeout。等候位置已滿或超時會回 429。

| HTTP | 用途 |
| --- | --- |
| `GET /v1/models` | 列出呼叫端可選的文字模型，已獲授權的冷模型也在清單內 |
| `POST /v1/chat/completions` | 用 `model` 指定文字模型，傳入 `messages`，可用 `stream: true` 串流 |
| `POST /v1/videos` | 用 `model: minimax-h3`、`prompt` 和 `accept_h3_license: true` 建立影片，成功回 202 |
| `GET /v1/videos/{id}` | 用提交者身分查工作狀態 |
| `GET /v1/videos/{id}/content` | 讀取完成的 MP4，支援單一 Range 段 |

工作台登入後由網頁服務在私有路徑查詢 `GET /v1/workbench/state`。僅授權帶成員身分的 `web-portal`。4090 狀態取自不喚醒權重的 `GET /props`；Spark 影片服務查詢是否有執行中的工作，否則讀取 router 的 `GET /models`。狀態只回傳列舉值；網頁查詢不觸發載入或推論。共用層另外標出正在處理文字請求、章節借用與未確認狀態。

每個程式有自己的 bearer，瀏覽器登入由網頁入口處理。選用網頁入口時，在 clients 配置保留名稱 `web-portal` 的獨立憑證。只有這個身分能在私有 `/v1` 路徑用 `X-Selfhost-Member` 提供已驗證、經 UTF-8 百分比編碼的成員代號。網頁無法取得該憑證。正式網站既有機器路徑以 `/selfhost/v1` 開頭。比較兩份答案時，對同一個提示各送一個指定模型的請求，每個請求用不同的 `Idempotency-Key`。收到了 `503 model_loading`、`dispatched: false` 和 `Retry-After` 才依該時間有界重試原請求。結果不明時保留原請求識別，不自動重送或改用其他模型。

```json
{"model":"deepseek-v4-flash","messages":[{"role":"user","content":"請用一句話解釋什麼是潮汐。"}],"stream":true}
```

文字工作台支援 1–8 則訊息、合計 8,000 字元，非串流須指定 1–512 個輸出 token。串流可省略 `max_tokens`，每段最多 8,192 個 token，實際可用長度受模型上下文限制。讀取 SSE 的 `choices[0].delta.content`，收到 `finish_reason` 和 `[DONE]` 後才算該段結束。`length` 表示尚未完成，網頁會另起一個請求接續。私有 `/v1/chat/completions` 另接受 Qwen worker 的原生名稱及 `max_completion_tokens`（1–1024），用於既有 OpenAI 相容 client。兩種 token 欄位擇一。Notes 可把同機的 loopback 入口設為 base URL，以自己的服務憑證呼叫；業務資料和提示詞仍由 Notes 管理。

## 資源與用量

RTX 4090 上的 Qwen4 使用 39 層 GPU 運算、32,768 token 上下文及單一推論槽。多個本機呼叫者共用這個槽，閒置 120 秒可休眠。DGX Spark 上的 DeepSeek 與 H3 共用記憶體，一次只能執行一個模型。

文字串流可加上 `"stream_options":{"include_usage":true}`。消費端可從最後一個空 choices 事件讀取 token 數和 `timings`。讀題與生成時間可相加，模型載入與排隊不計入。H3 接受 2–15 的整數 `duration_seconds`，預設 10 秒。完成後從影片工作的 `metrics` 取得輸出幀數、幀率和生成時間。

私有的 `knowledge-hub` 身分必須在 `client_models` 明列唯一授權 `qwen4-35b-a3b`。它可從私有 `/v1` 傳送最高 256 KiB、128 則訊息、4,096 個輸出 token 的文字串流，支援 JSON Schema、JSON 物件與用量統計。模型本身的上下文上限仍適用。

## 執行端與分階段切換

- [桌機 Qwen4 unit](../deploy/home-inference/desktop/selfhost-qwen4.service) 保留 b12973、同一個固定 revision 的 GGUF、32,768 context、單槽、原生模型名與 `127.0.0.1:18591`。部署前從既有的 b12973 CUDA 12.8 發行包備妥兩個 runtime 目錄，放到 unit 指定的模型平台目錄。runtime 封包 SHA-256 為 `82b3f9079add7d141315bb194bd8b2e875b8c00f1960f9e16227be2a38733f36`，配套 cudart 封包為 `3e17b4e70e317ae2074fa100e1483526e9666b557eea2b7ec156a0f5d231738b`。兩份現行 client 金鑰由管理者私下配置到 unit 指定的不同檔案。使用模型既有快取。
- 現行 Notes 的反向 tunnel 依賴 `notes-qwen4.service`。在核准切換時先核對 4090 的 GPU 程序與既有 modelctl 部署，排空請求，保存舊 unit、drop-in、enable 狀態及 tunnel 設定，停止舊 worker。將舊同名 unit 與其含 ExecStart 的 drop-in 移出 systemd 搜尋路徑，再安裝並 enable 新 unit。其 `Alias=notes-qwen4.service` 讓舊相依指向同一實例。為仍使用舊連線的 Notes 將 `notes-model-tunnel.service` 設為啟動目標的 wants 並啟動，取代舊 worker 的 Upholds。檢查 tunnel 的實際遠端埠、兩個 client 及匿名拒絕後，再調整 Notes 的 URL。需回復時停止新 worker，移除新 alias，恢復原 unit、drop-in、啟動關係及先前的 client 設定。
- [Spark](../deploy/home-inference/spark/) 包含權重校驗、路由器 preset、user unit、私有連線與 [H3 安裝／渲染方式](../deploy/home-inference/spark/h3-runtime.md)。在已配置的 Spark 上沿用 runtime、快取、文字與影片共用的 `accelerator.lock`、工作目錄及兩個現役 unit。H3 取得獨佔權、卸載 DeepSeek 才開始渲染。下一次使用 DeepSeek 時要等重新載入，實測約 92 秒。H3 沿用適用地區及授權確認。
- HP 網站 repo 管首頁、Caddy、SSH 轉送、網頁帳密與 cookie。發布前先排空文字與影片，保留原 H3 owner key、session DB、worker 資料及可回復的 HP 版本。基於同一組 worker 的新舊入口不可並行派送。部署驗收分別檢查 Notes、Qwen4 與 DeepSeek 文字比較、既有工作可見性與跨使用者隔離、Range 播放，以及切回文字的結果。

```sh
uv run --locked pytest -q tests/test_home_api.py tests/test_home_video_worker.py
```

這組測試以暫用 loopback worker 和合成影音驗證契約。正式 GPU 與應用的量測記錄於部署端。
