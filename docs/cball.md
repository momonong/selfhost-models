# CBALL 模型供應端

本分支從 `main@98c49ef` 建立。供應端沿用 home gateway 的 loopback listener、並行上限、Bearer 驗證、限時 HTTP transport 與回應格式。CBALL 有獨立的 CLI profile、模型清單、使用者授權與 worker。NeuroAI 保管個案、校稿與排程。

## 實驗室工作站

[工作站 175 的管理與接入](../deploy/cball/workstation/README.md) 說明正式環境、驗收紀錄和本機設定檔。NeuroAI 已經由專用私網共用 All19 和 Gemma。一般專案在工作台申請各自的 API Key，標籤只記錄歸屬。先查詢授權目錄，再核對選用模型的能力、版本、runtime 和 ready。

## 用合成資料核對

在 repo 根目錄執行快速測試。它會收集 `tests/test_cball_*.py`，涵蓋音訊格式、說話者分段、單段時間、四條 API 路由、工作台建置、標籤與金鑰。HTTP 測試使用臨時的 loopback gateway、worker、憑證及合成引擎。

```sh
uv run --locked python scripts/check_cball.py --fast
```

改動工作台、登入、上傳或代理時，執行 `uv run --locked python scripts/check_cball.py`。這會用離線 Chromium 測試模擬麥克風、檔案、畫面結果、診斷及健康檢查，再測 Nginx 收到錄音後的登入驗證、轉錄與單段重辨識。需 Node、Playwright、Chromium 與本機 Docker。一般 pytest 不啟動瀏覽器或 Docker。詳見[更新前測試](../deploy/cball/workstation/README.md#更新前測試)。

已有 NeuroAI 消費端 checkout 時，把 `CBALL_NEUROAI_CLIENT` 指向該 checkout 的 `shared/cball.py`，執行同一命令可讓實際 client 經 HTTP 呼叫四條路由。測試資料見 [共用 fixture](../tests/fixtures/cball-contract-v1.json)。完整 Linux 契約測試使用 `uv run --locked pytest -q`。

## 使用模型

5090 Laptop 的手機工作台、Docker 映像與實際推論引擎見[筆電測試配置](../deploy/cball/laptop-preview/README.md)。工作台可選「匯入音檔」或「現場錄音」，錄好可試聽並切換 Whisper 模型比較。「文件＆使用方法」的「模型使用」會複製全目錄與其他系統使用專屬 caller 金鑰的程式範例；「新增模型」提供管理端登錄流程。

所有機器請求帶 `Authorization: Bearer <專案憑證>`。獨立測試工作台由使用者輸入憑證，僅當頁保存。175 的 `/selfhost/` 使用管理員登入與網站工作階段，瀏覽器不接收工作台服務憑證。工作站代理分別指定 public、studio、private 通道，閘道依通道核對權限。一般專案的金鑰不授予管理頁登入或私網存取。

| 路由 | 契約 |
|---|---|
| `GET /selfhost/v1/models` | `data[]` 每列含 `id,model_version,runtime_id,backend,capabilities,ready`。只列 caller 獲准的模型。每次查詢向實際 worker 確認綁定與執行槽。斷線、身分不符或有未完成租約時回 `ready:false`。 |
| `POST /selfhost/v1/chat/completions` | JSON 含 `model,model_version,messages`。支援 `max_tokens,temperature,top_p` 與 `response_format={"type":"json_object"}`。取得 `choices[0].message.content`，應用端依 `finish_reason` 處理截斷。 |
| `POST /selfhost/v1/audio/transcriptions` | multipart 欄位 `file,model,model_version,expected_runtime_id,response_format=verbose_json`。原版 Whisper 回逐段 `start,end,text`。All19 另傳 DER `segments` JSON，含 `start,end,speaker`。一般模式每個 DER span 回一列；傳 `segment_mode=native_sentences` 回原生零至多句及相同的 mode，保留逐句時間、角色及校稿欄位。 |
| `POST /selfhost/v1/audio/segment-suggestions` | 同樣傳 multipart 音檔與身分，加 `start_sec,end_sec,audio_offset_sec`。以原檔時間減 offset 計算送入引擎的時間，成功回原始起訖與 `text`。此路由只提供建議。 |

檔案用中性名稱 `audio.wav`，以含 Content-Length 的 multipart 傳送 canonical PCM16 單聲道 16 kHz WAV。ASR 目錄公告 `max_audio_seconds=1800`（含上限，至少一個 sample）、All19 的 `max_der_spans=512`、普通 Whisper 的 `max_der_spans=0`。超出音訊上限回 413，超出 DER 上限回 422。每次成功回應的 `model,model_version,runtime_id` 取自該次工作所用 worker 的綁定。呼叫端應在傳送前取得相符且就緒的模型，並核對回應身分。GET 與 POST 之間仍可能失去名額。

Gateway 以最多 64 KiB 為單位讀取音訊，寫入 `TMPDIR` 下私有暫存檔，再將有界 JSON metadata 和原始 WAV 串流至 worker。worker 在執行槽檔旁的專用目錄建立 `audio.wav`，供引擎讀取。外部請求不傳音檔路徑；每個 DER 區間以原本時間一次交給模型。單一 gateway 有兩個上傳名額，每個 worker 最多兩個暫存檔，各端每個音檔最多 57,600,044 bytes。部署請使用有容量限制的私有磁碟。暫存檔在請求結束時清除；worker 異常退出時，殘留目錄持續占用對應槽，管理者應在核實舊執行已停止後處理。公開及私有傳輸各有 90 秒上傳期限，原推論期限及中斷後的執行槽規則繼續適用。模型實際解碼的記憶體、速度與辨識品質需以真模型量測。

60 秒與 240 秒合成案例使用相同測試入口。有設定 `CBALL_NEUROAI_CLIENT` 時，實際產品 client 也會上傳這兩種長度，核對跨越第 30 秒的原生句列及帶原檔 offset 的單段建議。新版 gateway 須配同版語音 worker，交接前請核對 catalog 的兩個上限及 readiness。

## 私有 Docker network 範例

[Compose 範例](../deploy/cball/compose.private.example.yaml) 對接 NeuroAI overlay 使用的外部專用 network。Core 與 Backend 在該網路呼叫 `http://cball-gateway:8000/selfhost/v1`。Gateway JSON 設定 `port: 18080`。範例中的 Caddy 與 gateway 共用網路命名空間，在容器網路的 8000 埠收件並轉送至同一命名空間的 `127.0.0.1:18080`。語音及文字 worker 也須與 gateway 共用該命名空間（同一 Compose 中使用 `network_mode: service:cball-gateway`），各自監聽不同 loopback port；位於另一個容器或主機命名空間的 loopback 無法由此範例存取。

設定經核准的兩個 image digest、私有 network 名稱、設定／憑證／磁碟暫存目錄後，可用 `docker compose -f deploy/cball/compose.private.example.yaml config` 靜態檢查。gateway 的執行 UID 要能寫入 spool 並依原契約讀取私有憑證。範例沒有主機 port 映射；外部 network 必須由部署者確認為受控私網。這只描述容器拓樸，未在正式網路啟動。

錯誤 body 包含 `error.code` 與 `error.dispatched`。401 為未通過認證，403 為模型未授權，404 為版本不存在，409 為派送前 runtime 不符，422 為無效音訊或區間。429 或 503 可能是部署忙碌或不可用。502 的執行身分錯誤會扣住結果；斷線、504 或派送結果不明時由呼叫端保留狀態，避免重送。

## 新增已核准的模型

1. 在專用 worker 環境準備已核准的唯讀模型目錄、不可變 runtime 與獨立服務憑證。普通 Whisper 使用本機 CTranslate2 權重及 `faster_whisper`；All19 使用已核准 NeuroAI runtime 中的 `services.whisper.all19_asr.All19ASRRuntime` 及其相依模組；Gemma GGUF 使用已支援該模型的 `llama_cpp` runtime。API 端只需本 repo 的依賴。
2. 在資產目錄外放置 UTF-8 JSON manifest。`model` 是公開 ID，`backend` 是上列 backend 名稱，`files` 將每個相對檔名映到檔案 SHA-256，`packages` 是執行套件到確切已批准版本的映射。Gemma 另需 `entrypoint`（列入 files 的 GGUF 檔）與 `context_length`。worker 要求 Gemma 至少釘選 `llama-cpp-python`，All19 至少 `transformers,torch,safetensors`，普通 Whisper 至少 `faster-whisper,ctranslate2`。All19 adapter 程式版本由受控 worker image 固定。整份 manifest **原始 bytes** 的 SHA-256 是 `model_version`；部署管理者給每種模型、runtime image 與配置組合獨立的 `runtime_id`。
3. Gateway JSON 設定以下結構。`binding` 在 registry 和 worker 設定須完全一致。每個服務或 caller 各用獨立的 Linux 私有 Bearer 檔。下列位置與身分為格式範例。

```json
{
  "port": 8000,
  "clients": {"neuroai": {"token_file": "/run/secrets/neuroai", "models": ["lab-all19"]}},
  "deployments": [{
    "binding": {"model": "lab-all19", "model_version": "<manifest sha256>", "runtime_id": "<approved deployment>", "backend": "all19_hf"},
    "port": 18091,
    "token_file": "/run/secrets/all19-worker"
  }]
}
```

4. Worker JSON 包含該 deployment 的 `port,token_file,binding`，再加絕對路徑 `assets`（唯讀目錄）、`manifest` 及 `active_file`（持久化執行槽檔）。本機已配置的服務共用同一 loopback 網路空間。競用相同運算槽的 worker 應指向同一個位於本機檔案系統的 active file，並由部署管理者核對模型常駐記憶體容量。worker 在載入前核對全部檔案和套件版本，完成載入後才開始接收請求。
5. 經部署授權後，gateway 的程式入口為 `uv run --locked modelctl cball-api --config <gateway.json>`；worker 的入口為 `python -m worker.cball_worker <worker.json>`，在含本 repo worker 原始碼和指定引擎的獨立環境解析。專案權限及模型目錄由服務設定維護。工作台的「新增模型」提供複製說明，註冊只接受管理端設定。

POST 在 worker 端原子取得執行槽。底層引擎回傳終態後才釋放；用戶端提前斷線不會取消執行。引擎失敗或 worker 中斷會留下 active file，重新啟動時拒絕載入。此時需由管理者核對對應執行端及 GPU 已終止，再處理該槽檔。登錄的 runtime ID 是管理端配置與 worker 觀測值，正式 image digest、硬體容量和推論品質需在各部署另外驗收。
