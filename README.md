# selfhost-models

`cball` 是實驗室的長期分支。模型供應端、管理工作台、合成驗收及新增部署方式見 [CBALL 接入契約](docs/cball.md)。實驗室配置在本分支維護。

[工作站 175 管理與接入](deploy/cball/workstation/README.md) 說明共用推論、帳號設定、專案金鑰、標籤、管理頁建置和驗收。

**誰調整 175 架構，誰負責登記。** 工作台啟用「工作站架構 → 登記變更」後，可直接核對差異與填寫驗證結果。詳見[工作站架構維護規則](deploy/cball/workstation/architecture-guide.md)及[表格範本](deploy/cball/workstation/architecture.example.md)。工作台和兩處架構分享共用主機每分鐘讀取的同一份紀錄。

修改 Selfhost 時，在專案根目錄執行 `uv run --locked python scripts/check_cball.py --fast`。更新工作台前，移除 `--fast` 一併驗證離線瀏覽器錄音、Nginx 登入與上傳。登入 175 後可執行[健康檢查](deploy/cball/workstation/README.md#健康檢查與問題回報)。部署完成後，依[工作站版本核對](deploy/cball/workstation/README.md#工作站版本核對)自動登記已驗收的服務。詳見[測試環境與結果判讀](deploy/cball/workstation/README.md#更新前測試)。

來源與 Python package 版本為 **0.3.0rc4**，國網文件入口已對齊新版 Codex instructions，見 [rc4 版本紀錄](docs/releases/0.3.0rc4.md)。[rc3 跨專案指南紀錄](docs/releases/0.3.0rc3.md)、[rc2 歷史紀錄](docs/releases/0.3.0rc2.md) 與既有控制端／多 worker 候選 images 的 [0.3.0rc1 發布紀錄](docs/releases/0.3.0rc1.md) 保留；本輪不發布或重標 images，既有 0.2.0／latest 保持不變。

共用模型推論與 Docker 部署管理。提供固定 HF revision 的模型管理、vLLM 與 Transformers serving，業務 prompt、工具執行與產品規則留在各產品。

桌機 Qwen4 與 DGX Spark 文字／影片服務的選模、API 與部署入口見[家用模型 API](docs/home-inference.md)。

## 國網個人操作

在其他研究 repo 開 Codex，先看 [跨專案國網參考指南與可貼指示詞](docs/nchc-codex.md)：本 repo 唯讀參考，研究程式／job／收據留在研究 repo，先完成離線準備，再分段授權真機 preflight、短研究 smoke 與訓練。實驗室更新方式亦見該指南；文件不依賴本機 Python／uv 或聊天歷史。

已載入含國網路由的新版 Codex instructions 時，提出國網訓練需求即可依 `service-integration` 讀上述指南，不需每次貼長指示詞；參考 commit 與全文讀取方式見 [來源契約](docs/nchc-codex.md#來源與參考版本)。

先看 [我的國網操作筆記](docs/nchc-personal.md)：以本機終端／CLI 與手動實測為主，Ubuntu、macOS、Windows 具備 `ssh`／`sftp` 客戶端即可登入與下載；樣本建立及提交命令在已登入 Nano5 的遠端 Bash 終端執行，本機不需要 Python／uv 或安裝這個 repo。從 [55 最小測試](examples/nchc-smoke/README.md) 開始，再依研究需求準備 Slurm job。研究程式留在原研究 repo。2026-10-03 使用者完成 Nano5 手動流程 smoke：Job 369175 成功、結果 55 並下載核對，見 [測試紀錄與證據來源](docs/nchc-personal.md#nano5-手動測試紀錄)。GPU 運算、研究環境、所有 OS 實機與 UI 真實提交仍未驗收。

### Nano5 離線 UI 原型（保留，停止擴充）

既有專案與 job 導向介面見 [Nano5 工作管理](docs/nano5-batch.md)，功能、資料與驗證證據保留。完整程式專案設定一次，再選專案建立工作；環境與國網資料位置可重用，每個工作保存不可變版本快照。首頁管理工作與結果，離線示範另列；**國網連線與提交硬性停用**。小型程式快照上限 16 MiB／100 檔，大型 dataset／checkpoint 尚不支援搬運。獨立工具不需要 Docker/GPU，不改既有推論 API。日常操作依上方個人筆記，以下命令僅供查看離線原型。

```bash
uv sync --locked
uv run --locked nano5-batch --state .state/nano5-batch --port 18771
```

瀏覽器開啟 `http://127.0.0.1:18771`。實際 CPU、瀏覽器、wheel 證據與真機未驗證邊界見 [v2 驗證與備份](evidence/2026-10-02-nano5-v2/README.md)。

## 開始使用

Linux 桌機請從 [桌機交接入口](docs/deployment.md#linux-桌機交接入口) 開始，接著執行 [桌機驗收](docs/acceptance.md#linux-桌機實機驗收待執行)。影片版 0.2.0 提供固定 images 與 `modelctl serve --no-build`；亦可從原始碼建置。

筆電日常啟動、直接對話與 backend 切換，請看 [本機使用指南](docs/local-use.md)；Linux 原生 Docker 的部署與操作見 [部署文件](docs/deployment.md#linux-桌機交接入口)。其他專案接入請看 [Client 接入指南](docs/client-integration.md)。

uv 0.11.21–0.12.x、Docker Compose、可用的 NVIDIA GPU container 環境。Python 預設 3.12（支援 3.11–3.13），由 uv 管理：

首次安裝 uv 與依賴更新方式見 [套件管理](docs/deployment.md#uv-套件管理)。

```bash
uv sync --locked
uv run --locked modelctl doctor
uv run --locked modelctl register Qwen/Qwen3.5-4B --path D:/hf_models/Qwen3.5-4B
uv run --locked modelctl inspect Qwen/Qwen3.5-4B
uv run --locked modelctl serve Qwen/Qwen3.5-4B
```

Transformers 文字推論使用 `uv run --locked modelctl serve Qwen/Qwen3.5-4B --backend transformers --max-inflight 1`。
切換前先停止前一個部署；兩種 backend 使用獨立 image，不同時啟動、不自動 fallback。Transformers 固定 PyTorch 2.13.0／CUDA 13.0／Transformers 5.16.1，支援範圍及驗收結果見下列文件。

路徑依 host 調整。Linux MODEL_ROOT 預設 `/srv/selfhost-models/models`，Windows 為 `D:/hf_models`。先完成 register 或獨立 fetch；serve 不下載權重。

API 在 `http://127.0.0.1:18080`；待 `/health/ready` 回 200，再以 `.state/api-key` 的 Bearer token 呼叫 `/v1/models`、`/v1/chat/completions`。支援一般與 SSE、嚴格輸入限制、有界 admission 與可追蹤的取消／逾時。

## 文件與驗證

單機持久排程開發版：見 [模型管理與 durable jobs](docs/scheduler.md)。此為明確 opt-in
模式；原生 Linux managed GPU 工程驗收見 [桌機紀錄](evidence/2026-09-23-linux-managed/README.md)，
不會自動遷移或停止現役 static 服務。
控制端／執行端分離的範圍與驗證狀態見 [分離協定](docs/split-execution-plane.md)。
最新目標、設計、已確認證據與待辦見 [main2 交接入口](docs/handoff-main2.md)。

影片以 `--video --context 8192` 明確啟用，只支援固定 Qwen3.5-4B／vLLM。接受 1–60 秒 inline H.264 MP4（≤16 MiB、CFR、≤720p60），有界解碼後約 2fps／最多 120 幀、256²，音軌不處理；Transformers 不支援影片。這是通用影片輸入能力，桌球精彩程度與快速攻防品質尚未驗收。使用方式見 [API](docs/api.md)、[可行性與取捨](docs/video-feasibility.md)、[可重跑驗收](docs/acceptance.md)。

- [架構與生命週期](docs/architecture.md)
- [其他專案 Client 接入指南](docs/client-integration.md)
- [API 支援範圍與限制](docs/api.md)
- [資產管理、Windows／Linux 部署](docs/deployment.md)
- [可重跑驗收與證據](docs/acceptance.md)
- [Backend 契約與 Transformers 執行路徑](docs/backend.md)
- [模型候選與 GPU 盤點](docs/model-selection.md)

已整合 Transformers backend 與 Ubuntu WSL2 驗收成果。Windows／WSL CPU 契約各 **84 項通過**；Windows Docker Desktop WSL2／RTX 5090 Laptop 上，兩 backend 依序完成一般／SSE、實際文字輸出後的 deadline／disconnect、runtime／API／worker 來源比對與正常停機。Transformers 為文字、單請求、queue 0；vLLM 保留圖片與工具能力。來源分支的完整超載／重啟回歸與首次失敗紀錄也保留。

上述整合驗收使用獨立 state 與 port 18082／18083，結束後正常停機並清理 WSL worktree。後續筆電交付新增 UTF-8 對話 client，Windows CPU 測試 **87 項通過**，兩 backend 再次依序通過一般／SSE 與 smoke；交付時 vLLM／API 保持在 `127.0.0.1:18080` ready，使用 `.state`。目前即時狀態請以 `modelctl status` 與 `/health/ready` 為準。

Linux 原生 Docker 已完成固定 0.2.0 images 的 vLLM 文字／圖片／工具／影片、Transformers 文字與故障恢復驗收，CPU 契約 117 項通過；HF 固定 revision 下載與權重 SHA256 核對通過。發布 images 與 Linux checkout 的來源僅 CRLF／LF 差異，換行正規化後一致。驗收範圍與可重跑程序見 [驗收文件](docs/acceptance.md)，固定 images 見 [部署文件](docs/deployment.md#docker-hub-images)。

```bash
uv run --locked pytest -q
uv run --locked python scripts/acceptance.py --faults
```

第二個指令需要已 ready 的真實服務，會對本專案容器作受控 pause/restart。契約測試不取代 GPU 驗收。

多執行端registry、持久維護、等待原因與安全GC見 [操作與契約](docs/multi-executor-operations.md)；CPU多程序驗證與實際GPU驗收分開回報。
