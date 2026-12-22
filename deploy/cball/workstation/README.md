# CBALL 工作站 175

正式入口為 [Selfhost](https://cball.computing.ncku.edu.tw/selfhost/)。管理員可以測試模型、編輯模型標籤及管理專案的 API Key。「工作站架構」提供服務、映像、目錄與資源的唯讀盤點。管理頁無法瀏覽主機檔案或操作容器。

## 175 的共用推論

2026-12-20 完成轉錄系統切換。NeuroAI 保管個案、影音、排程、說話者分離、人工稿與匯出，Backend 和 Core 經 Docker 私網呼叫同一組 Selfhost worker。正式站以 `whisper-all19` 轉錄及提供單段建議。已接入 `gemma-3-12b-it`，轉錄預設維持人工校稿。原有兩個推論容器停用並保留供回復，狀態頁將它們與執行中的異常服務分開顯示。

| 用途 | 入口 | 使用方式 |
| --- | --- | --- |
| 人工測試與管理 | [工作台](https://cball.computing.ncku.edu.tw/selfhost/) | 管理員登入。工作台用網頁工作階段呼叫 studio，由反向代理代送憑證。 |
| 一般專案後端 | `https://cball.computing.ncku.edu.tw/selfhost/v1` | 由管理員建立有模型範圍的專案金鑰。呼叫端只在後端送出 Bearer。 |
| 經核准的 NeuroAI 服務 | `http://cball-gateway:8000/selfhost/v1` | 只限私網和專屬服務憑證。管理頁建立的一般專案金鑰不能用於此入口。 |

登入後的六個頁面涵蓋模型試用、多組專案及使用者標籤、金鑰管理、接入文件、工作站清單與健康檢查。編輯視窗可用右上角叉號、Esc 或點擊視窗外側關閉，送出中的操作須等候完成。複製架構與接入說明前請核對分享範圍，避免把正式金鑰或私人資料交給 AI 工具。

## 第一次接入

只想測試文字或語音時，請到「模型測試」。要把模型接進自己的程式，請打開「接入 175」。

1. 向管理員說明專案、用途與模型需求。將取得的 API Key 存在後端，環境變數 `CBALL_API_KEY_FILE` 只填檔案路徑。
2. 按「複製網址」取得 `CBALL_BASE_URL`。展開「用 Python 查詢模型清單」，安裝 requests 後即可在後端執行範例。這一步只查詢，不送出推論。
3. 以專案清單確認能力、版本與就緒狀態，再選「文字對話」、「整段轉錄」或「單段重辨識」查看路由和範例。先用合成資料驗證回應的模型身分與內容。

要交給 AI 工具時，選「接入 175」取得完整串接要求與 Python 範例。也可只複製「模型使用」、「工作站架構」或「新增模型」。閱讀文件不寫入剪貼簿。若瀏覽器禁止複製，畫面會選取內容供手動複製。任何時候都不要把實際金鑰貼進對話。

## 重建及驗收

1. 從本目錄複製 `site.example.json` 為 `site.local.json`，填入站點顯示名稱、兩個 repo 路徑與本機應用目錄。範例採示意值。僅用於管理頁文字與連結，不填帳密。專案及使用者標籤在管理頁維護，新登錄檔預設為空，升級時保留既有登錄檔。
2. Windows 的設定腳本預設讀取 OpenSSH 別名 `cball-175`。若使用其他目標，在腳本旁的 `ssh-target.local` 寫一行既有 SSH 別名或 `user@host`。先依實驗室流程核對主機指紋。兩個本機設定檔及產生的 `workspace.html` 已由本目錄的 Git 忽略規則排除。
3. 在 repo 根目錄執行 `uv run --locked python -B deploy/cball/workstation/build.py selfhost_models/cball_ui.html`。只將建置出的 `workspace.html` 用於登入後的工作台。若更新單檔掛載，需比對容器內實際內容。請保留帳戶、憑證、金鑰登錄檔及模型執行狀態。
4. 執行下方的[更新前測試](#更新前測試)，包含代理驗收。驗證既有環境時，另確認登入前沒有管理權限、停用的舊模型不會自動啟動、標籤不會改變金鑰範圍。請勿對正式資料執行初始化腳本。
5. 此次工作站驗收使用隔離資料庫與合成語音，經真模型完成上傳、辨識、單段建議、校稿、儲存、重開和匯出。自動校稿開啟與關閉均驗過。管理頁的帳密、金鑰與標籤操作另用隔離帳號驗證。未測長時間多人併發。

## 接入服務

1. 在「API Key 管理」選「建立 API Key」，填寫服務名稱並勾選允許使用的模型。金鑰只顯示一次，用安全管道交給專案負責人，存入服務端唯讀檔案。用 `CBALL_API_KEY_FILE` 指向此檔案。輪替或撤銷後，舊金鑰立即失效。「權限」可調整模型範圍。
2. 在「接入 175」選擇接入、新增模型、使用模型或工作站架構的說明，按「複製給 AI」。分享版不含憑證、工作站帳號或模型歸屬。請勿將金鑰貼入 AI 工具。
3. 後端使用 `https://cball.computing.ncku.edu.tw/selfhost/v1` 和專案 Bearer。先驗證 `GET /models` 的可用性、能力、ID、版本及執行環境，再用合成輸入驗證推論與回傳身分。契約見 [CBALL API](../../../docs/cball.md)。
4. 「模型標籤」可按模型 ID 預先登記，或對現有模型按「編輯標籤」。每列保留一組專案與使用者，也可以只填其中一項。每個模型最多 32 組。標籤只記錄歸屬，不會啟動模型或授權。新增模型需另行部署及驗收。

## 設定管理員

在已設定實驗室 SSH 與主機指紋的 Windows 電腦雙擊 `Set-CBALL-Account.cmd`。使用 Windows OpenSSH 連至 SSH 別名 `cball-175`，在遠端互動終端輸入管理員名稱與兩次密碼。帳號為 3 至 48 個英數字或 . _ -，密碼為 10 至 256 字元，建議使用密碼管理器產生獨立密碼。輸入密碼不回顯。SSH 若另要求私鑰解鎖，與網頁登入密碼用途不同。

第一次執行建立唯一管理員。重跑須輸入 YES 才會替換帳號並使既有登入失效。登入工作階段最長八小時，登出或 portal 重啟後失效。沒有預設密碼。未建立帳戶前只能看到登入頁。任何具備該主機 cball 帳號與 Docker 管理權的人都能重設管理員。不要把這份 SSH 權限提供給一般使用者。

## 部署與版本

本目錄是 selfhost-models 的 cball@d44783f 上新增的站點設定。程式部署至 /data/infrastructure/selfhost，帳戶雜湊、模型授權與執行狀態在 /data/services/selfhost，禁止提交或整份分享。原管理台由 build.py 從固定版本的 selfhost_models/cball_ui.html 加入本站導覽與登入。workspace.html 為產物。主機每分鐘執行 inventory.py，讀取指定 Compose 群組、映像 ID、SSD 和 GPU 用量，輸出固定欄位供管理頁唯讀掛載。

正式 Nginx 的 maintenance.conf 已加入 location.conf，由現有 front 網路轉送至 cball-console-175。獨立 Compose 專案 cball-selfhost 使用 cball-gateway、asr、llm、llama、portal、proxy 六個服務，不發布主機埠。網頁經 /selfhost/studio/ 取得伺服端授權。專案 API、網頁測試和 NeuroAI 私網入口分別由 proxy 指定通道，憑證不互通。私網入口為 `http://cball-gateway:8000/selfhost/v1`，僅限專屬容器網路與服務憑證。管理頁無權發放內部憑證。

portal 是唯一可寫入 `/registry` 的服務，gateway 唯讀掛載。登錄檔保留專案金鑰摘要、權限及歸屬，須限制存取。重建畫面時從 repo 根目錄執行 `python -B deploy/cball/workstation/build.py selfhost_models/cball_ui.html`。變更須另行部署才會生效。

管理員帳號與 NeuroAI 帳號獨立。NeuroAI 10509b9 的 Backend 和 Core 經專屬 caller 連至 `http://cball-gateway:8000/selfhost/v1`。轉錄與單段建議使用 All19，Gemma 自動文字校稿保持停用。舊版 Whisper 與 Gemma 保留供回復，預設不啟動。Gemma 工作台使用 16 層 GPU 和 6 個 CPU 執行緒以預留正式轉錄資源。未做兩站同時滿載測試。一般 Whisper 暫未登錄。

## 健康檢查與問題回報

登入 [Selfhost](https://cball.computing.ncku.edu.tw/selfhost/) 後選「健康檢查」。開啟頁籤不會自動推論。

- **基本檢查**共八項。確認管理員登入、專案 API 拒絕匿名請求、目錄連線、錄音上傳、六個 Selfhost 容器、GPU 與磁碟用量，以及 All19、Gemma 的版本和就緒狀態。權限這項只測匿名拒絕。專案金鑰的授權範圍、輪替和撤銷在隔離測試驗證。
- **完整檢查（使用 GPU）**會先重跑基本檢查。八項全通過才依序執行 All19 逐句轉錄、從第 100 秒開始的單段重辨識、Gemma 固定短句，合計十一項。任何推論出錯就停止後續操作。這是服務功能檢查，無法衡量辨識準確率或多人同時使用的效能。
- **複製報告給 AI**可分享檢查結果。工作台的模型呼叫失敗時，結果區另提供「複製診斷資訊給 AI」。內容僅使用時間、已知模型和動作、HTTP 與登入驗證狀態、請求編號及固定提示。排除原始錯誤、使用者輸入、錄音、金鑰和模型回覆。若派送狀態未確認，請先查明執行狀態，避免重複送出。

`check.wav` 是由本機語音合成產生的固定測試句「大家好，今天天氣很好，我們來做語音測試。」建置時會核對檔案摘要並嵌入工作台。請勿以個案音檔取代。更換核准模型時，同步核對 `health.js` 的版本、runtime 與測試預期。`private.conf` 的工作台路徑回傳 `X-Cball-Auth-Status` 及 `X-Cball-Request-Id`。編號只供對照這次回應，不另保存請求內容。

部署時先驗證兩個檔案的掛載來源，保留舊版設定和網頁，再更新代理、驗證 `nginx -t` 並平滑重載，最後更新工作台。確認容器所見檔案摘要，重新整理頁面後執行兩種檢查。「工作站架構」的程式版本核對和 NeuroAI 狀態仍需另看。

## 更新前測試

在 `selfhost-models` 根目錄執行，無須設定站點、帳密或 API Key。

| 目的 | 指令 | 範圍 |
| --- | --- | --- |
| 只改音訊驗證 | `uv run --locked pytest -q tests/test_cball_audio.py` | 記憶體內測試 WAV、表單、分段和時間邊界 |
| 日常開發 | `uv run --locked python scripts/check_cball.py --fast` | 全部 CBALL 測試檔，包含本機 HTTP 與工作台建置，無須 Docker |
| 工作台更新前 | `uv run --locked python scripts/check_cball.py` | 先跑快速版、離線 Chromium，再透過真實 Nginx、portal、gateway 和 worker 測試錄音與權限 |

若另有 NeuroAI 的 checkout，可先將 `CBALL_NEUROAI_CLIENT` 設為該專案 `shared/cball.py` 的絕對路徑，再執行同一指令。未設定時，pytest 會列出跳過的跨專案測試。所有模式都使用合成資料及模擬推論，不連正式站、不需要 GPU。完整 Linux 契約另跑 `uv run --locked pytest -q`。

### 第一次跑瀏覽器測試

完整指令使用 Node.js 22 以上、Playwright 和 Chromium。驗收使用 Node.js 24、Playwright 1.62.1 與本機 Chrome。可沿用既有測試環境。若 Playwright 裝在專案以外，將 `NODE_PATH` 指向該環境的 `node_modules`。使用已安裝的 Chrome 或 Edge 時，將 `CBALL_TEST_BROWSER` 設為瀏覽器執行檔絕對路徑。未指定時採用 Playwright 的 Chromium。

腳本以 `site.example.json` 重建頁面，使用離線攔截的模擬 API、模擬麥克風和隔離剪貼簿，驗證實際瀏覽器的錄音、WAV 轉檔、表單、顯示、失敗提示及四種視窗寬度。瀏覽器測試不連線正式站。另以隔離的真實 Nginx 測試 HTTP。缺少測試工具會失敗，日常不需要這些工具可執行 `--fast`。

### 第一次跑代理測試

使用本機 Linux Docker 引擎，Windows 可用 Docker Desktop 的 Linux 容器。預設使用[測試腳本](../../../scripts/check_cball.py)固定的本機 Nginx 與 Python 映像。後者只提供 Python 相依套件，不啟動 NeuroAI。若本機沒有預設映像，可指定已核准且已載入的替代版本。以 Git Bash 為例，將下列佔位字換成本機映像名稱或 digest。

```sh
export CBALL_TEST_NGINX_IMAGE='<含 http_auth_request 模組的 Nginx 映像>'
export CBALL_TEST_PYTHON_IMAGE='<含 python、FastAPI、Uvicorn、argon2-cffi 的工作台映像>'
uv run --locked python scripts/check_cball.py
```

測試會將指定的程式和 `private.conf` 唯讀掛入兩個臨時容器。兩者共用隔離的 loopback，帳號與金鑰只寫到空白記憶體檔案系統。測試不拉取映像、不發布連接埠，結束時只停止這次建立的容器。部署前比對映像版本時，請指定與目標環境相同的映像。

完整指令須結束碼為 0 且最後顯示 `PASS studio`。缺少 Docker、映像或代理檢查失敗都會回傳非零值。看到 `Fast checks only` 表示尚未驗證瀏覽器及代理。若 4,097 bytes 的請求回 500，先查下面的 `/authorize` 設定。

## 維護

工作台錄音若在 4 KiB 左右開始回 HTTP 500，先核對 `private.conf`。Nginx 會以原請求長度檢查驗證子請求，`/authorize` 與 `/selfhost/studio/` 都需允許 60 MiB。`/authorize` 只限內部使用，不轉送錄音。登入仍限 4 KiB，管理入口限 16 KiB。

`verify_admin.py` 對未登入的工作台宣告 60 MiB 請求長度應回 401，超過一個 byte 應回 413。這兩項只測標頭。登入後實際送出 4,096 和 4,097 bytes 的有效 multipart 錄音都應回 200。未登入、跨來源或已登出時上傳一秒 WAV 應回 401。登入後，尚未啟動測試 worker 時應回 503，部署身分不符時應回 409。啟動測試 worker 後，30 秒轉錄和單段重辨識都應回 200。正式更新前後另核對容器內的設定摘要、登入保護及已授權的短合成語音推論。

驗收也涵蓋跨通道拒絕、權限限制、舊版本編輯衝突、金鑰輪替、撤銷和登出。`prepare_service.py` 只記錄 2026-12-19 首次升級所用的設定轉換，依賴當時的路徑、初始化狀態和映像，不能在已升級的主機重跑。

在 .175 的 /data/infrastructure/selfhost 下執行 `docker compose -f compose.json ps`。新建時 provision.py 依賴本機既有遷移測試部署定義與固定映像，reserve_gpu.py 調整工作台執行身分。兩者都是一次性步驟，不可在現有部署上重跑。不要清理仍在使用的模型目錄或交易中的 active 檔案。check.py 只限隔離容器和空白 tmpfs 測試，禁止掛載正式帳戶。變更或回復入口應先核對現行 Nginx 設定和其他服務，僅調整 /selfhost/ 區塊，驗證後再平滑重載。
