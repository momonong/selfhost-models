# 家用模型 API

桌機的 RTX 4090 執行 Qwen4。DGX Spark 專門執行 MiniMax H3 影片工作。共用入口將每個文字請求交給指定模型，影片則回傳可追蹤的工作編號。這個部署使用獨立的設定與監聽位址，原有的 modelctl、static Compose 和 managed scheduler 各自沿用原契約。

| API 模型 | 執行端 | 輸出 |
| --- | --- | --- |
| `qwen4-35b-a3b` | 桌機 llama.cpp b12973，單一推論槽 | 文字 |
| `minimax-h3` | Spark FL2VA 或 Ref2VA，獨佔影片工作槽 | MP4，含 AAC 音軌 |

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

工作台登入後由網頁服務在私有路徑查詢 `GET /v1/workbench/state`。僅授權帶成員身分的 `web-portal`。4090 狀態取自不喚醒權重的 `GET /props`；Spark 影片服務依工作狀態回報 `video_idle` 或 `video`。狀態只回傳列舉值；網頁查詢不觸發載入或推論。共用層另外標出正在處理文字請求與未確認狀態。

每個程式有自己的 bearer，瀏覽器登入由網頁入口處理。選用網頁入口時，在 clients 配置保留名稱 `web-portal` 的獨立憑證。只有這個身分能在私有 `/v1` 路徑用 `X-Selfhost-Member` 提供已驗證、經 UTF-8 百分比編碼的成員代號。網頁無法取得該憑證。正式網站既有機器路徑以 `/selfhost/v1` 開頭。每項新的推論或影片工作使用自己的 `Idempotency-Key`。收到了 `503 model_loading`、`dispatched: false` 和 `Retry-After` 才依該時間有界重試原請求。結果不明時保留原請求識別，不自動重送或改用其他模型。

```json
{"model":"qwen4-35b-a3b","messages":[{"role":"user","content":"請用一句話解釋什麼是潮汐。"}],"stream":true}
```

文字工作台支援 1–8 則訊息、合計 8,000 字元，非串流須指定 1–512 個輸出 token。串流可省略 `max_tokens`，每段最多 8,192 個 token，實際可用長度受模型上下文限制。讀取 SSE 的 `choices[0].delta.content`，收到 `finish_reason` 和 `[DONE]` 後才算該段結束。`length` 表示尚未完成，網頁會另起一個請求接續。私有 `/v1/chat/completions` 另接受 Qwen worker 的原生名稱及 `max_completion_tokens`（1–1024），用於既有 OpenAI 相容 client。兩種 token 欄位擇一。Notes 可把同機的 loopback 入口設為 base URL，以自己的服務憑證呼叫；業務資料和提示詞仍由 Notes 管理。

已驗證的 `notes` 身分從 HP 私有 `/v1/chat/completions` 呼叫時，允許 1–8 則訊息，所有 `content` 合計最多 24,000 字元。整份 UTF-8 JSON 請求上限 128 KiB，包含模型、角色、欄位和跳脫字元。公開 `/selfhost/v1/chat/completions` 及一般文字用戶端維持 8,000 字元和 32 KiB。`notes-chapters`、Knowledge Hub 和既有模型授權各自沿用原契約。Qwen4 推論視窗仍為 32,768 tokens。

## 影片引導素材

工作台可搭配圖片、短片或音訊，單檔上限分別為 32、128、96 MiB，須可由瀏覽器解碼。圖片預設保留全圖並用模糊背景補滿 16:9，也可選擇置中裁切。瀏覽器直接從預覽畫布讀取送出的像素。短片置中裁切後取開頭 22 幀，音訊可選保留原曲或參考聲音生成。網頁會移除完整 MP3 的首尾 ID3 標籤，其他素材送出解碼後的取樣或畫面。

四種圖片模式需要工作台、API 與 Spark 同版支援。僅圖片接受 `guide.mode`。省略時沿用 `first`。

| mode | data 的作用 | 其他欄位 |
| --- | --- | --- |
| `first` | 起始畫面 | 無 |
| `last` | 結束畫面 | 無 |
| `pair` | 起始畫面 | 必填 `last_data` 作為末圖，與首圖同格式 |
| `reference` | Ref2VA 外觀參考，不指定首尾位置 | 可在提示詞中用 `<Picture 1>` 指出要參考的部分 |

首末圖用於引導模型，細節可能改變。輸出時會保留模型生成的首尾畫格。參考模式需另備 [Ref2VA 權重](../deploy/home-inference/spark/h3-runtime.md)。

服務使用同一個 `POST /v1/videos`。省略 `guide` 時只使用文字。提供素材時，`guide` 含 `kind` 和 `data`，data 為標準 Base64 字串，整筆 UTF-8 JSON 最大 16 MiB。

| kind | Base64 前的資料 |
| --- | --- |
| `image` | 一幀 512×288 RGB24，逐列排列 |
| `video` | 22 幀 160×90 RGB24，依 24 fps 順序串接，共 950,400 bytes |
| `audio` | 16 kHz 單聲道 PCM signed 16-bit little endian，至少半秒，至多所選成片長度 |

音訊的 `usage` 為 `reference` 時（省略的預設），以 PCM 參考聲音分段引導。選 `soundtrack` 會直接用音樂取代成片聲軌，可傳同格式 PCM 或另指定 `encoding: "mp3"`，提交去除 ID3 的 MPEG Layer III 音框（最多 12,400,000 bytes，標準 Base64）。音樂自開頭播放，超出成片長度會截短，不足補靜音，最終輸出 AAC。網頁預設保留原曲，可按「配合音訊長度」設定片長。

超過 15 秒時，同一工作會均分為最多 20 段，每段以之前的末幀接續。首幀、參考圖與引導短片作用在第一段，末幀在最後一段。畫面或音效可能有接縫。用原工作 ID 查詢 `progress.completed_segments` 與 `progress.total_segments`。段數相等後還需合成，請等 `status` 為 `completed` 才下載。不要因長時間生成重送。以每 15 秒約需 314 秒推算，300 秒約需 105 分鐘。

素材只供這一次生成使用。工作編號、擁有者隔離、下載與保留時間沿用既有契約。[正式 API 文件](https://momonong.me/selfhost/#reference)

## 資源與用量

RTX 4090 上的 Qwen4 使用 39 層 GPU 運算、32,768 token 上下文及單一推論槽。多個本機呼叫者共用這個槽，閒置 120 秒可休眠。Spark 一次生成一支影片，忙碌時回應 503、`video_busy` 與 Retry-After。Notes 新的本機章節精修使用私有 `notes-chapters` 身分明確指定 Qwen4。

文字串流可加上 `"stream_options":{"include_usage":true}`。消費端可從最後一個空 choices 事件讀取 token 數和 `timings`。讀題與生成時間可相加，模型載入與排隊不計入。H3 影片服務接受 2–300 的整數 `duration_seconds`，預設 10 秒。完成後從影片工作的 `metrics` 取得輸出幀數、幀率和生成時間。

私有的 `knowledge-hub` 身分必須在 `client_models` 明列唯一授權 `qwen4-35b-a3b`。它可從私有 `/v1` 傳送最高 256 KiB、128 則訊息、4,096 個輸出 token 的文字串流，支援 JSON Schema、JSON 物件與用量統計。模型本身的上下文上限仍適用。

## 執行端與分階段切換

- [桌機 Qwen4 unit](../deploy/home-inference/desktop/selfhost-qwen4.service) 保留 b12973、同一個固定 revision 的 GGUF、32,768 context、單槽、原生模型名與 `127.0.0.1:18591`。部署前從既有的 b12973 CUDA 12.8 發行包備妥兩個 runtime 目錄，放到 unit 指定的模型平台目錄。runtime 封包 SHA-256 為 `82b3f9079add7d141315bb194bd8b2e875b8c00f1960f9e16227be2a38733f36`，配套 cudart 封包為 `3e17b4e70e317ae2074fa100e1483526e9666b557eea2b7ec156a0f5d231738b`。兩份現行 client 金鑰由管理者私下配置到 unit 指定的不同檔案。使用模型既有快取。
- 現行 Notes 的反向 tunnel 依賴 `notes-qwen4.service`。在核准切換時先核對 4090 的 GPU 程序與既有 modelctl 部署，排空請求，保存舊 unit、drop-in、enable 狀態及 tunnel 設定，停止舊 worker。將舊同名 unit 與其含 ExecStart 的 drop-in 移出 systemd 搜尋路徑，再安裝並 enable 新 unit。其 `Alias=notes-qwen4.service` 讓舊相依指向同一實例。為仍使用舊連線的 Notes 將 `notes-model-tunnel.service` 設為啟動目標的 wants 並啟動，取代舊 worker 的 Upholds。檢查 tunnel 的實際遠端埠、兩個 client 及匿名拒絕後，再調整 Notes 的 URL。需回復時停止新 worker，移除新 alias，恢復原 unit、drop-in、啟動關係及先前的 client 設定。
- [Spark 影音執行端](../deploy/home-inference/spark/h3-runtime.md) 依圖片模式選擇 FL2VA 或 Ref2VA，兩者共用文字編碼器及兩組 VAE，保留 `accelerator.lock`、原工作目錄、H3 owner key 與工作資料庫。文字 router 和章節借用已退役。
- HP 網站 repo 管 Caddy、SSH 轉送、網頁帳密與 cookie。發布前應排空推論與影片，保留可回復版本。驗收分別核對 Notes 合成章節、Qwen4 文字回答，以及每種素材的 H3 成品。

```sh
uv run --locked pytest -q tests/test_home_api.py tests/test_home_video_worker.py
```

這組測試以暫用 loopback worker 和合成影音驗證契約。正式 GPU 與應用的量測記錄於部署端。
