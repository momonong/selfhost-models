# CBALL 5090 Laptop 測試配置

此目錄保存通過手機工作台驗收的配置與轉接程式。瀏覽器頁面由私人 ChatGPT Site 提供；文字和音訊直接經 ngrok HTTPS、筆電 NGINX、CBALL gateway 送到本機模型。Sites Worker 只提供 HTML 和五分鐘工作階段票證。瀏覽器在送出語音前轉為單聲道、16 kHz、PCM16 WAV。

## 實際執行環境

筆電透過 Docker Desktop 的 Linux engine 運行三個容器。三者共用網路命名空間，主機僅將 `127.0.0.1:18761` 映射至入口。下列 image ID 前綴可用於核對該次實驗的本機映像。

| 容器 | 映像與 ID 前綴 | 角色 |
|---|---|---|
| cball-preview-ingress | NeuroAI frontend RC 的 NGINX，`261a94bdb342` | 驗證工作台請求並轉送到 loopback gateway。使用自訂 nginx.conf。 |
| cball-preview-5090 | NeuroAI Whisper RC，`312f9164e1ed` | Python gateway、獨立 worker 程序、語音 GPU 推論與票證驗證器。 |
| cball-preview-gemma | `ghcr.io/ggml-org/llama.cpp:server-cuda`，`39f4f2c5fd45` | 載入唯讀 Gemma 3 12B IT Q4_0 GGUF，使用 llama-server 的 CUDA backend。 |

Whisper Small 使用 faster-whisper 與 CTranslate2，以 CUDA FP16 推論。微調 All19 使用 NeuroAI 的 All19ASRRuntime，呼叫 Hugging Face Transformers 與 PyTorch，以 CUDA FP16 推論。Gemma 由 `serve.py` 的轉接器經 loopback 呼叫 llama-server；這和標準 CBALL worker 的 llama-cpp-python 載入路徑分開。共用的 `gpu.active` 執行槽使同一時間只有一個模型執行請求。權重唯讀掛載，三個模型可以同時常駐。

## 筆電端配置

- 使用上述映像與已核准的本機權重。將本目錄的 Python 程式唯讀掛在 `/preview`，分別將 repo 的 `selfhost_models/` 與 `worker/` 唯讀掛在 `/preview/src/selfhost_models` 和 `/preview/src/worker`。設定 `PYTHONPATH=/preview/src:/app` 與離線模型環境。NeuroAI 映像需內含對應的 All19 adapter。
- 權重掛載位置為 `/assets/whisper`（CTranslate2 Small）、`/assets/all19`（微調權重）及 `/assets/gemma/model.gguf`（單一 GGUF）。啟動時 `python /preview/boot.py` 執行 `prepare.py`，對該次已核准的資產計算 manifest，將版本、設定、憑證及執行槽放在專用的 `/run/cball`，再啟動 gateway 與 worker。此初始化只適用於全新、私有的狀態目錄。異常退出後需先核對工作是否終止，再處理執行槽。
- Gemma 以 `-m /assets/model.gguf --alias gemma-3-12b-it-q4 --host 127.0.0.1 --port 18109 -ngl 30 -c 2048 -np 1 --no-webui --log-disable` 執行。健康探針應查同一命名空間的 `http://127.0.0.1:18109/health`。gateway 的 `GET /selfhost/v1/models` 另核對 worker 身分與模型就緒狀態。
- 筆電 gateway 監聽 18760，三個 worker 使用 18101–18103。用部署設定中的私人 Site HTTPS origin 取代 `nginx.conf.in` 的 `__CBALL_SITE_ORIGIN__`，以該檔啟動 NGINX。ngrok 的上游是 `http://127.0.0.1:18761`，本次使用關閉流量檢視的 HTTP 隧道。

## 私人 Site 與系統接入

1. 沿用既有的 owner-only Site。在 Site 來源庫建置時設定 `CBALL_SITE_ORIGIN` 和 `CBALL_GATEWAY_ORIGIN`（各自的 HTTPS origin），執行 `node /path/to/site/build.mjs`。產物寫入目前目錄的 `dist/server/index.js`。Sites 自己的 hosting manifest 保留原 project ID，使用 Worker 部署。
2. 用秘密設定將同一份隨機 32-byte 簽章密鑰配對至 Site 的 `CBALL_STUDIO_SIGNING` 與筆電的 `/run/cball/studio-ticket.key`，以 64 個十六進位字元表示。筆電檔案權限為 0600，於初始化完成後放入。啟動 `python /preview/studio_session.py`；它只在 loopback 18764 驗證票證，提供 NGINX 內部子請求使用。保持 Site 存取限本人，此處的簽發端依賴平台先完成存取控制。
3. 人員登入 Site 後使用工作台的 `/studio/v1/` 路徑。另一套系統向管理者取得自己的 caller 憑證與授權清單，使用 `/selfhost/v1/`。完整的 gateway / worker 規格及私網配置見 [CBALL 供應端文件](../../../docs/cball.md)。

本配置重用筆電的既有映像。Git 只保存原始碼與配置模板；模型權重、憑證、執行狀態、私人錄音與外網隧道位址由各部署保管。
