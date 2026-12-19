# MiniMax H3 在 DGX Spark 的本機執行環境

此作業在 `spark-server` 的 `morris` 帳號下執行。模型適用範圍及作品使用條件依照 MiniMax H3 Community License。安裝與生成使用同一台 ARM64 Ubuntu 主機及 NVIDIA GB10。[官方授權](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/12253298adb81e36757eabebb81d2ba1c0cc70cc/LICENSE)

- ComfyUI 固定於 `ed3df0df89c03f5e3b94059277983993ba68a7f6`，套件使用 ComfyUI 的 requirements 與 PyTorch `2.14.1+cu130`、TorchVision `0.29.1+cu130`。實際安裝清單在 Spark 專用 venv 旁的 `requirements-installed.txt`。[ComfyUI 原始碼](https://github.com/Comfy-Org/ComfyUI/tree/ed3df0df89c03f5e3b94059277983993ba68a7f6)
- 權重限定 `Comfy-Org/MiniMax-H3` 的 `4b53a35191437de05370da548e59aeabe2a5a09a`。四檔沿用官方 ComfyUI FL2VA 文字到影音模板，為 int8-convrot pruned FL2VA、NVFP4 文字編碼器、int8 視訊 VAE 以及 fp32 音訊 VAE。檔案大小與 SHA-256 固定在 `h3-fetch.py`，快取沿用 Spark 的 Hugging Face hub。[模型版本](https://huggingface.co/Comfy-Org/MiniMax-H3/tree/4b53a35191437de05370da548e59aeabe2a5a09a) [官方模板](https://github.com/Comfy-Org/workflow_templates/blob/122c445307a8af3e48d1e62e95e75b7bfa521ece/templates/video_minimax_h3_t2v.json)

在 Spark 專用目錄備妥 `h3-fetch.py`、`fetch-weights.py`、`h3-install-runtime.sh`、`h3-install-headers.sh` 、`h3_media.py` 與 `h3-render.py` 後，可以執行本機預檢。

```bash
timeout --kill-after=30s 90m python3 -B h3-fetch.py --hub /home/morris/.cache/huggingface/hub
timeout --kill-after=30s 25m bash h3-install-runtime.sh
bash h3-install-headers.sh
python3 -B h3-render.py --check
```

安裝程式也接受同一固定版本的官方 codeload 封包與其已核對的 SHA-256 作參數。若主機缺少 Triton 編譯需要的 Python 開發標頭，標頭程式只從已驗證的 Ubuntu 套件來源擷取現役 Python 的同版本標頭到私有目錄。`--check` 使用 CPU 驗證權重及完整 ComfyUI 圖。生成器部署於 `/home/morris/.local/share/momonong-selfhost/h3-render`，每次由 stdin 接收 `prompt` 及選填 `duration_seconds` 的 JSON，透過 `--output` 將影音寫入新的絕對 MP4 路徑。服務呼叫前須持有 Spark 推論資源的獨佔鎖。每次啟動獨立的 loopback ComfyUI，啟用離線模式、停用自訂節點及提示詞中繼資料，結束後關閉程序。輸出為 512×288、24 fps、H.264 視訊及 AAC 音訊。

## 引導素材

將 `h3_media.py` 與 renderer、worker 一起安裝至私有服務目錄。圖片可用原生 FL2VA 的 `first_frame`、`last_frame` 或同時設定兩者。末幀和雙圖模式在 17k + 5 幀的原始序列上等比取樣，保留首尾並同步調整音訊速度。沒有直接貼回使用者的照片。

如需外觀參考，先在同一帳號執行 `python3 -B h3-fetch.py --reference --hub "$HOME/.cache/huggingface/hub"`。這只下載同一版本的 Ref2VA（20,970,379,616 bytes），與 FL2VA 共用編碼器和 VAE。`h3-render.py --check` 會驗證基本與雙圖工作流程，偵測到 Ref2VA 時一併驗證參考模式。缺少參考權重時該模式無法生成，不會改用首幀。

短片由 `MiniMaxH3AddGuide` 在第 0 幀接入 22 幀連續畫面，音訊由同一節點和 audio VAE 接入。素材先解碼為固定大小的 RGB24 或有界 PCM，再進入私有暫存目錄，工作結束時一併清理。傳輸欄位見[家用模型 API](../../../docs/home-inference.md)。服務帳號保留 `selfhost-h3.service`，HP 使用影片 tunnel。

## 2026-12-19 片長與配樂

同一工作接受 2–300 秒，預設 10 秒。15 秒以內一次完成，超過時先均分為最多 20 段。沿用同一個 GPU 鎖和私有 ComfyUI 程序。後續各段以不同種子、前一段末幀和原始描述接續，最後一段才使用指定末圖。參考圖由第一段的 Ref2VA 建立外觀，接續用 FL2VA。模型可能在切換時改變細節。所有分段都通過檢查才合成，整支影片上限仍為 64 MiB，沿用 24 小時保留期。最長工作逾時為 6 小時。

參考音訊按時間切段，配樂模式則在合成時替換聲軌。MP3 使用限定管線輸入、指定解碼器和有界時長的 FFmpeg 轉成暫存 WAV。部署前須確認 Spark 有 MP3 解碼器、兩種權重、足夠工作空間且無進行中的影片。

隔離 Spark API 實測兩段 8 秒生成耗時約 295 秒。成片有 384 幀和 16 秒 44.1 kHz 雙聲道 AAC，換段前後的測試音分別約 440 和 880 Hz。另以合成畫面與 320 kbps 測試音跑過 20 段，得 7,200 幀及 300 秒音軌。五分鐘全程推論耗時仍為估計。

## 2026-12-12 自訂片長（歷史）

`duration_seconds` 預設 10 秒，限 2–15 秒的整數。2–3 秒為本機短預覽。H3 節點使用 17k + 5 幀的內部長度。產生器將需求向上對齊，用 FFmpeg 依模式取樣或裁切影音並核對影格數與音軌長度，全程維持 24 fps。10 秒成品有 240 幀，15 秒有 360 幀。Spark 候選版分別實測約 193 和 314 秒，兩者皆通過影音軌檢查。換模耗時另受當時記憶體與服務狀態影響。

H3 worker 的 `video_metrics` 只保存工作編號、影格數與耗時，隨原工作清理。耗時從背景生成開始到檔案通過檢查，包含必要的模型卸載、載入和編碼，不含瀏覽器查詢或下載。舊工作仍能查詢，沒有計量資料時省略 `metrics`。

## 2026-12-10 Spark 本機驗證

四個模型檔共 40,073,842,159 bytes，逐檔通過 SHA-256。ComfyUI 官方原始碼封包 SHA-256 為 `f26be605dbab3433a7986a0bd16d3dba5ffa95a1dcd414cb431323e31917c8ce`，Python 相依通過 `pip check`。首次 GPU 工作在 Triton 編譯時找不到 `Python.h`。由 Ubuntu `libpython3.12-dev` ARM64 `3.12.3-1ubuntu0.18` 擷取的相符標頭通過 GCC 測試，修正後的正式 runner SHA-256 為 `7c360da1ab1406798bdbd99eae08c316bba110f54e2dba1e69851e4f5232a56b`。

合成紅紙船提示在 Spark 獨佔鎖內實際生成 2.333333 秒的 MP4，視訊為 512×288 H.264、24 fps、56 幀，音訊為 32 kHz AAC 立體聲。解碼第 0、27、55 幀，各幀 SHA-256 均不同，鄰近抽樣幀的平均 RGB 差異為 21.47 與 24.12，合成音軌的 RMS 為 −42.94 dBFS。剪輯 SHA-256 為 `1d30572ba490933defebe2fe4e0ba4d8d54b02d6307c994892c1eeebe9ff5017`，保留於 Spark 私有目錄。以上是本機 GPU 與編解碼驗證，正式瀏覽器流程及人工影音品質另行核對。

## 2026-12-16 圖片模式候選驗證

在 Spark 的隔離 API 與 worker 透過原有的 GPU 鎖循序執行。以 `--check` 驗證基本、雙圖及 Ref2VA 工作流程，並使用已授權的測試素材檢查各模式。正式服務未切換。下表為各一次的生成時間，包含載入與影音輸出，無法用於同條件的速度排名。

| 圖片用途 | 長度 | 影格 | 生成耗時 |
| --- | ---: | ---: | ---: |
| 首幀 | 5 秒 | 120 | 99.6 秒 |
| 末幀 | 10 秒 | 240 | 205.9 秒 |
| 首尾雙圖 | 5 秒 | 120 | 103.5 秒 |
| 參考素材 | 5 秒 | 120 | 101.4 秒 |

四支影片均透過 `POST /v1/videos` 建立，按原工作編號查詢並從 `/content` 下載。以 FFprobe 核對 H.264、AAC、影格數與影音長度。另以首尾有色、中間黑色的測試序列逐一檢查 2–15 秒的取樣，確認包含第一和最後一幀。這項檢查只能保證不會裁掉模型的最後一幀，無法保證生成畫面逐像素重現輸入照片。
