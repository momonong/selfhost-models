# CBALL 工作站 175

正式入口為 [Selfhost](https://cball.computing.ncku.edu.tw/selfhost/)。管理員可以測試模型、編輯模型標籤及管理專案的 API Key。「工作站架構」提供服務、映像、目錄與資源的唯讀盤點，啟用後可另行登記架構異動。管理頁無法瀏覽主機檔案或操作容器。

## 工作站架構維護

**誰調整架構，誰更新現況並追加一筆變更紀錄。** 請先看[成員填寫規則及套用步驟](architecture-guide.md)和[Markdown 範本](architecture.example.md)。正式文件是 175 上的 `/data/infrastructure/selfhost/architecture.local.md`。首次導入需一併更新盤點程式與工作台，日後修改文件即可。

「工作站架構」頁首分別標示文件日期、版號與主機盤點時間。「變更紀錄與填寫方式」可查看驗證歷史。「複製架構給 AI」與「接入 175 → 工作站架構」只提供標為「可分享」的指定欄位和部署版本。只在使用者按下複製時寫入剪貼簿。

### 啟用網頁登記

以下供獲得部署授權的維護者使用。既有站點保留 `architecture.local.md`、帳戶、登錄檔、版本基準及排程，不重跑初始安裝。

1. 備份現有 Compose 設定、工作台頁面、portal、盤點程式、架構文件及版本基準。確認 `/data` 掛載正確、盤點每分鐘正常執行，且 `versions/versions.json` 已納管工作台和 `/portal/portal.py`。由盤點帳號建立專用目錄 `/data/services/selfhost/architecture-inbox`，權限 0700。不可用連結或與其他服務共用。
2. 只在既有 Compose 的 `services.portal.volumes` 附加下列掛載。維持一個 portal process，容器須能在此目錄寫入及原子替換檔案。容器與排程帳號可能不同，送件檔在私有目錄內採 0644 供排程讀取。若使用 UID 映射，先在隔離環境核對兩端權限，勿開放目錄。保留 `/status` 與程式的唯讀掛載，正式文件、主機鎖與版本基準都不掛入容器。

   ```json
   {"type":"bind","source":"/data/services/selfhost/architecture-inbox","target":"/station-edits","read_only":false,"bind":{"create_host_path":false}}
   ```

3. 從同一個已核對的 `cball` 提交取得 `inventory.py`、`portal.py` 原始位元組，依站點設定重建 `workspace.html`。核對 Compose 展開結果，只更換盤點程式、portal 程式與頁面，僅重建 portal。既有登入會失效。缺掛載、未啟用排程或盤點過期時網站維持唯讀。
4. 等到新盤點，確認未登入無法送件，登入可預覽差異並取消。先在隔離環境用 `scripts/check_cball.py` 驗證實際送件，不在正式文件寫測試資料。正式站有真實變更要登記時，再核對寫入後的版號、歷史及兩處分享。依[部署驗收](#部署完成後自動登記)用 `--workspace` 加 `--portal` 登記此次發布。

登入後的 `POST /selfhost/inventory` 限同源管理頁、JSON 及 16 KiB。202 表示收件，409 表示另一筆待處理或版號不符。只保留最新一筆 `request.json`，下一筆會取代它。主機持有 `versions/monitor.lock` 時檢查欄位、原版號與舊紀錄，寫入後保存 `versions/architecture-result.json`。網站以 `GET /selfhost/inventory` 同時讀回盤點與結果。版本刷新不會處理新送件。不要手改送件檔、回條或正式文件。

回復前先暫停網頁受理、核對是否有待寫入的申請。保留正式文件、送件目錄及回條，成對還原先前的 Compose、程式、網頁與版本基準，再核對下一輪盤點。再次啟用前須核對未處理的申請，以免意外套用。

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

1. 從本目錄複製 `site.example.json` 為 `site.local.json`，填入站點顯示名稱、兩個 repo 路徑與本機應用目錄。範例採示意值。設定只用於初次產生架構文件與版本核對連結，不填帳密。正式架構文件已存在時不可重新初始化。專案及使用者標籤在管理頁維護，新登錄檔預設為空，升級時保留既有登錄檔。
2. Windows 的設定腳本預設讀取 OpenSSH 別名 `cball-175`。若使用其他目標，在腳本旁的 `ssh-target.local` 寫一行既有 SSH 別名或 `user@host`。先依實驗室流程核對主機指紋。兩個本機設定檔及產生的 `workspace.html` 已由本目錄的 Git 忽略規則排除。
3. 在 repo 根目錄執行 `uv run --locked python -B deploy/cball/workstation/build.py selfhost_models/cball_ui.html`。只將建置出的 `workspace.html` 用於登入後的工作台。若更新單檔掛載，需比對容器內實際內容。請保留帳戶、憑證、金鑰登錄檔及模型執行狀態。
4. 執行下方的[更新前測試](#更新前測試)，包含代理驗收。驗證既有環境時，另確認登入前沒有管理權限、停用的舊模型不會自動啟動、標籤不會改變金鑰範圍。請勿對正式資料執行初始化腳本。
5. 此次工作站驗收使用隔離資料庫與合成語音，經真模型完成上傳、辨識、單段建議、校稿、儲存、重開和匯出。自動校稿開啟與關閉均驗過。管理頁的帳密、金鑰與標籤操作另用隔離帳號驗證。未測長時間多人併發。

## 接入服務

1. 在「API Key 管理」選「建立 API Key」，填寫服務名稱並勾選允許使用的模型。金鑰只顯示一次，用安全管道交給專案負責人，存入服務端唯讀檔案。用 `CBALL_API_KEY_FILE` 指向此檔案。輪替或撤銷後，舊金鑰立即失效。「權限」可調整模型範圍。
2. 在「接入 175」選擇接入、新增模型、使用模型或工作站架構的說明，按「複製給 AI」。分享版不含憑證、工作站帳號或模型歸屬。請勿將金鑰貼入 AI 工具。
3. 後端使用 `https://cball.computing.ncku.edu.tw/selfhost/v1` 和專案 Bearer。先驗證 `GET /models` 的可用性、能力、ID、版本及執行環境，再用合成輸入驗證推論與回傳身分。契約見 [CBALL API](../../../docs/cball.md)。
4. 在「模型標籤」搜尋模型名稱、類型、完整或部分 ID、量化規格、版本號、專案或使用者。用「已登錄」與「尚未部署」篩選。按鈕旁的數字以模型 ID 計算，卡片只列出符合條件的選項。登錄狀態不代表模型已就緒。
   - 按「新增標籤」或卡片右上角的「編輯」，在「模型類型」選自動判斷或指定文字生成、語音辨識、語音合成、視覺辨識、多模態、向量嵌入、圖像生成、其他。可單獨儲存類型。設定跟隨完整 ID，切換版本時，圖示、配色與類型名稱一起更新。
   - 自動判斷優先看同一 ID 在工作台 API 目錄的 `capabilities`。例如 `chat` 對應文字生成，`transcription` 對應語音辨識，同時宣告 `chat` 和 `vision` 對應多模態。缺少目錄資料時沿用 Whisper 和 Gemma 的名稱提示，無法判斷時顯示「其他」。切回「自動判斷」再儲存可移除手動設定。若只想維持通用樣式，請選「其他」。
   - 卡片按預設顯示的完整模型 ID 由 A 到 Z 排列。不同量化規格各有一張卡，例如 `gemma-3-12b-it-q4` 和 `gemma-3-12b-it-q8`。量化標記來自 ID，管理頁不讀取權重。
   - 同一模型、同一量化規格有多個版本時，下拉選單只列版本號。例如 `gemma-3-12b-it-q4-v1.0` 和 `gemma-3-12b-it-q4-v1.2` 共用一張 Q4 卡片。只有一個版本時直接顯示。沒有版本號或版本號重複的 ID 各自列卡，避免編輯錯誤。
   - 重新進入「模型標籤」或按「更新模型」會選取目前篩選結果的最高版本號。`v2.10` 排在 `v2.9` 前，同版號依序為正式版、rc、beta、alpha。其他自訂名稱排在數字版號之後，按文字與數字自然順序遞減。這個順序與部署時間無關。手動選取舊版後，編輯、儲存和篩選會保留該選擇。
   - 在「新增標籤」或「編輯標籤」填寫「版本號（選填）」，例如 `v1.2.0` 或 `2026.12`。每個完整 ID 各有一個版本號，最多 32 字，所有專案共用。可單獨儲存版本號。手填值優先，留白或清空時，畫面沿用 ID 中明確的版本尾碼，例如 `-v2.1`。兩者皆無時不顯示版本。若要移除尚未部署的 ID，請將類型切回「自動判斷」，清空手填版本號並移除所有標籤後儲存。
   - 類型與版本號只供管理頁顯示與搜尋。選擇類型不會上傳權重、部署模型、變更 API 權限或開啟新的推論功能。串接仍須核對 `GET /models` 回傳的 `model_version` 與 `runtime_id`。
   - 核對卡片上的完整 ID，再按卡片右上角的「編輯」。按鈕下方會顯示「已登錄」或「尚未部署」。也可以按「新增標籤」預先登記尚未部署的 ID。每個 ID 分開儲存，最多 32 組。每列是一組專案與使用者，也可以只填其中一項。
   - 卡片與編輯視窗預設收合備註。點使用者旁的備註圖示，只會開啟該組的全文和模型 ID。按右上角叉號、Esc 或點擊外側即可關閉。
   - 在「編輯標籤」中展開「新增備註」或「編輯備註」，同時只會展開一組。每筆最多 300 字，整次儲存上限為 16 KiB。清空後儲存即可刪除備註。
   - 備註供登入管理頁的成員查看。收合只影響畫面。四份「複製給 AI」、架構摘要和模型 API 都不包含手動指定的類型、手填版本號與備註，請勿填入金鑰、個案或其他敏感內容。
   - 標籤只記錄歸屬，不會啟動模型或授權。新增模型需另行部署及驗收。

## 設定管理員

在已設定實驗室 SSH 與主機指紋的 Windows 電腦雙擊 `Set-CBALL-Account.cmd`。使用 Windows OpenSSH 連至 SSH 別名 `cball-175`，在遠端互動終端輸入管理員名稱與兩次密碼。帳號為 3 至 48 個英數字或 . _ -，密碼為 10 至 256 字元，建議使用密碼管理器產生獨立密碼。輸入密碼不回顯。SSH 若另要求私鑰解鎖，與網頁登入密碼用途不同。

第一次執行建立唯一管理員。重跑須輸入 YES 才會替換帳號並使既有登入失效。登入工作階段最長八小時，登出或 portal 重啟後失效。沒有預設密碼。未建立帳戶前只能看到登入頁。任何具備該主機 cball 帳號與 Docker 管理權的人都能重設管理員。不要把這份 SSH 權限提供給一般使用者。

## 部署與版本

本目錄是 selfhost-models 的 cball@d44783f 上新增的站點設定。程式部署至 /data/infrastructure/selfhost，帳戶雜湊、模型授權與執行狀態在 /data/services/selfhost，禁止提交或整份分享。原管理台由 build.py 從固定版本的 selfhost_models/cball_ui.html 加入本站導覽與登入。workspace.html 為產物。主機每分鐘執行 inventory.py，讀取架構文件、已登記 Compose 群組的容器數、指定服務的映像 ID、SSD 和 GPU 用量，輸出固定欄位供管理頁唯讀掛載。文件不改變受監控映像、健康檢查或版本基準。

正式 Nginx 的 maintenance.conf 已加入 location.conf，由現有 front 網路轉送至 cball-console-175。獨立 Compose 專案 cball-selfhost 使用 cball-gateway、asr、llm、llama、portal、proxy 六個服務，不發布主機埠。網頁經 /selfhost/studio/ 取得伺服端授權。專案 API、網頁測試和 NeuroAI 私網入口分別由 proxy 指定通道，憑證不互通。私網入口為 `http://cball-gateway:8000/selfhost/v1`，僅限專屬容器網路與服務憑證。管理頁無權發放內部憑證。

portal 是唯一可寫入 `/registry` 的服務，gateway 唯讀掛載。登錄檔保留專案金鑰摘要、權限及歸屬，須限制存取。重建畫面時從 repo 根目錄執行 `python -B deploy/cball/workstation/build.py selfhost_models/cball_ui.html`。變更須另行部署才會生效。

管理員帳號與 NeuroAI 帳號獨立。NeuroAI 的 Backend 和 Core 經專屬 caller 連至 `http://cball-gateway:8000/selfhost/v1`。轉錄與單段建議使用 All19，Gemma 自動文字校稿保持停用。舊版 Whisper 與 Gemma 保留供回復，預設不啟動。Gemma 工作台使用 16 層 GPU 和 6 個 CPU 執行緒以預留正式轉錄資源。未做兩站同時滿載測試。一般 Whisper 暫未登錄。

## 工作站版本核對

登入工作台，在「工作站架構 → 部署版本」分別查看 NeuroAI Backend、Frontend、Core 和 Selfhost。點提交編號開啟 GitHub。在「複製架構給 AI」和「接入 175 → 工作站架構」取得同一份核對結果。分享版只帶驗證過格式的版本號、時間和固定狀態，未驗收的映像標記會另外註明。

| 核對結果 | 如何處理 |
| --- | --- |
| 核對一致 | 容器和驗收紀錄相符，最近核對的 GitHub 版本也相同。 |
| 相關檔案一致 | 分支往前推進，這個服務的比對目錄沒有變更。 |
| 有新版可更新 | 已確認分支往前推進。NeuroAI 另確認比對目錄有異動。點「查看差異」檢閱整個提交範圍，若只改到 `shared/` 會額外提示。這個狀態不會觸發部署。 |
| 部署內容異動 | 映像 ID、NeuroAI 映像版本標記或受管的程式掛載與驗收紀錄不符。查明來源並驗收，避免直接將未知變更登記為正常。 |
| 版本紀錄過期 | 上次成功核對已超過期限。檢查主機排程、網路和讀取權限，服務本身仍可能正常。 |
| 工作站資料過期、服務未就緒、待核對 | 依序核對主機排程、容器狀態、GitHub 可達性與本機 Git 歷史。資料不足或分支分岔時不推斷有新版。 |

主機每分鐘核對容器和掛載。工作站資料超過 150 秒視為過期。「更新狀態」會重讀盤點。Selfhost 公開分支每 10 分鐘核對，超過 20 分鐘標記過期。只有在提交不同時才查詢公開 GitHub 比較結果。NeuroAI 啟用自動核對時採用相同的 10 分鐘週期及 20 分鐘期限。尚未啟用的站點沿用維護端的 24 小時紀錄。Backend 比對 `backend/`、`core/`、`shared/`，Frontend 比對 `frontend/`，Core 比對 `core/`、`shared/`、`configs/`。目錄比較是更新提示，無法判斷每個呼叫路徑的相容性。

### 主機自動核對 NeuroAI

這個選項只讀取 GitHub 的 `main` 並更新顯示，不會更新部署、重啟容器或改寫驗收基準。啟用後不需要每天從維護端刷新。

1. 沿用主機每分鐘執行的 `inventory.py`。以排程帳號核對 GitHub SSH 主機指紋，確認已登記在該帳號的 `known_hosts`。使用支援部分複製的 Git。先確認 `versions/versions.json` 中的 `neuroai.repo`、版本和容器清單來自已驗收的部署。
2. 取得授權後，在主機為這一個 repo 建立專用的 [唯讀 Deploy Key](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys#deploy-keys)。私鑰放在 `inventory.py` 同層的 `versions/neuroai-readonly`，由排程帳號持有，目錄權限 0700、檔案 0600，禁止連結或容器掛載。只將公鑰加入對應 repo，不啟用寫入。即使僅核對版本，該權限仍可讀取整個 repo。
3. 以排程帳號在主機執行 `python3 -B /data/infrastructure/selfhost/inventory.py --neuroai-auto on`。程式持有 `monitor.lock` 排他鎖，使用專用身分即時查詢 `refs/heads/main`。只有成功後才會在原基準中啟用 `neuroai.auto`，不變更驗收版本。等下一輪排程後，核對工作台顯示自動模式、成功時間與 GitHub 提交，並在下一次 10 分鐘週期確認時間有更新。不要將私鑰放進網站設定、容器或 Git。
4. 查詢失敗時保留上次成功時間，顯示待核對或過期，下一分鐘重試。執行 `python3 -B /data/infrastructure/selfhost/inventory.py --neuroai-auto off` 可停用並恢復維護端紀錄。若不再使用，從對應 repo 撤銷專用金鑰並依主機程序清理。

主機僅在新提交需要比對時，於暫存裸庫取得最多 128 層歷史的提交與頂層目錄樹（`--filter=tree:1`）。不簽出原始碼。若讀取期間分支已變動，保留前次結果並重試。不能確認祖先關係時顯示「版本差異待核對」，可用維護端較完整的 Git 歷史另行核對。`versions/private.json` 是僅供主機的查詢快取，與 `versions.json` 分開，工作台只讀取盤點結果。

### 手動更新 GitHub 紀錄

在持有既有 GitHub、SSH 權限的維護端，從 Selfhost repo 根目錄執行。下例適用 Git Bash，將 `NEUROAI` 指向包含相應 Git 歷史的 NeuroAI checkout。SSH 預設使用已核對指紋的 `cball-175`，如需指定其他已核對的目標可在子命令前加 `--target`。維護端核對本機 origin 與站點登記的 GitHub 專案，刷新時只送出所需的版本、時間和比較結果。維護者個人的 GitHub 憑證留在本機。

```bash
NEUROAI=../neuroai
uv run --locked python scripts/cball_versions.py --neuroai "$NEUROAI" refresh
```

這取代舊站點的 `Refresh-NeuroAI.cmd`。只刷新分支資訊，不切換 checkout、不重啟容器、不變更驗收基準。缺少提交物件時，先在維護端依一般流程同步 Git 歷史再刷新。

### 部署完成後自動登記

將部署流程最後的驗收命令交給 `release` 執行。部署和驗收若在同一支腳本，也可直接傳入該腳本。使用本次預期的 Docker **映像 ID**（`sha256:` 加 64 位小寫十六進位，取自已驗證的建置產物），逐項指定要登記的服務。映像的 `org.opencontainers.image.revision` 必須是當時私有 `main` 的完整提交。只更新工作台時，指定以當前 `cball` 建置且和容器逐位元組相同的網頁。主機盤點程式必須與該提交的原始檔逐位元組相同。範例中的變數由各部署流程提供，驗收程式必須在服務失敗時回傳非零值。

```bash
# Backend 和 Frontend 的版本一起驗收，Core 保留原紀錄
uv run --locked python scripts/cball_versions.py --neuroai "$NEUROAI" release   --backend "$BACKEND_IMAGE_ID" --frontend "$FRONTEND_IMAGE_ID" -- python "$NEUROAI_ACCEPTANCE"

# 只有 Selfhost 工作台換版
uv run --locked python scripts/cball_versions.py --neuroai "$NEUROAI" release   --workspace "$DEPLOYED_HTML" -- python "$WORKSTATION_ACCEPTANCE"
```

可合併旗標，也可單獨傳入 `--core "$CORE_IMAGE_ID"`。驗收命令成功後，工具重新查詢 GitHub。主機在同一把鎖內檢查計畫是否已變更、受影響的容器是否就緒，以及預期映像、版本標記和唯讀掛載檔案摘要。驗收失敗、基準已被他人修改或實際部署不符時，舊紀錄保留。正常盤點不會自行採認未知變更。工具不負責復原應用，部署腳本仍須保留上一版產物並處理回復。若回覆中斷，先重讀管理頁和部署紀錄確認結果。

### 主機端維護

- 主機執行 `/data/infrastructure/selfhost/inventory.py`，版本基準在同層的 `versions/versions.json`。工作台只唯讀掛載 `/data/services/selfhost/status/` 中的盤點結果，不提供 Docker socket 或寫入版本的網頁 API。
- 初次導入需從已驗收的發布資料建立基準。保留原有的 Selfhost 六個容器、映像 ID 與唯讀掛載檔案摘要。NeuroAI 在 `neuroai.repo` 指定與站點設定相符的 GitHub owner/repo，`containers` 分別記錄三個容器的 `name`、`image`、`revision`、`files`，`ref` 存放私有分支最近一次核對。基準與 `monitor.lock`、`public.json` 僅供主機維護者使用，請勿提交到 Git。
- `--workspace` 只採認工作台頁面和該次 Selfhost 提交。若同步更新 portal，在 `--workspace "$DEPLOYED_HTML"` 後、`--` 之前加 `--portal`，會額外核對該提交的 `portal.py` 與已納管的唯讀掛載。其他 Selfhost 容器或掛載若要更換，需在其部署流程另行核對建置清單，保留可回復基準。切勿用即時盤點覆蓋整份基準。回復時成對還原盤點程式、版本紀錄和原先網頁，再核對下一次排程。

## 健康檢查與問題回報

登入 [Selfhost](https://cball.computing.ncku.edu.tw/selfhost/) 後選「健康檢查」。開啟頁籤不會自動推論。

- **基本檢查**共八項。確認管理員登入、專案 API 拒絕匿名請求、目錄連線、錄音上傳、六個 Selfhost 容器、GPU 與磁碟用量，以及 All19、Gemma 的版本和就緒狀態。權限這項只測匿名拒絕。專案金鑰的授權範圍、輪替和撤銷在隔離測試驗證。
- **完整檢查（使用 GPU）**會先重跑基本檢查。八項全通過才依序執行 All19 逐句轉錄、從第 100 秒開始的單段重辨識、Gemma 固定短句，合計十一項。任何推論出錯就停止後續操作。這是服務功能檢查，無法衡量辨識準確率或多人同時使用的效能。
- **複製報告給 AI**可分享檢查結果。工作台的模型呼叫失敗時，結果區另提供「複製診斷資訊給 AI」。內容僅使用時間、已知模型和動作、HTTP 與登入驗證狀態、請求編號及固定提示。排除原始錯誤、使用者輸入、錄音、金鑰和模型回覆。若派送狀態未確認，請先查明執行狀態，避免重複送出。

`check.wav` 是由本機語音合成產生的固定測試句「大家好，今天天氣很好，我們來做語音測試。」建置時會核對檔案摘要並嵌入工作台。請勿以個案音檔取代。更換核准模型時，同步核對 `health.js` 的版本、runtime 與測試預期。`private.conf` 的工作台路徑回傳 `X-Cball-Auth-Status` 及 `X-Cball-Request-Id`。編號只供對照這次回應，不另保存請求內容。

部署時先驗證兩個檔案的掛載來源，保留舊版設定和網頁，再更新代理、驗證 `nginx -t` 並平滑重載，最後更新工作台。確認容器所見檔案摘要，重新整理頁面後執行兩種檢查。部署後依[工作站版本核對](#工作站版本核對)登記這次通過驗收的項目。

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

腳本以 `site.example.json` 重建頁面，使用離線攔截的模擬 API、模擬麥克風和隔離剪貼簿，驗證實際瀏覽器的錄音、WAV 轉檔、表單、顯示、失敗提示及四種視窗寬度。模型卡另外測試七種寬度、八種類型、目錄延遲載入、分版本切換、手動分類與還原。瀏覽器測試不連線正式站。另以隔離的真實 Nginx 測試 HTTP。缺少測試工具會失敗，日常不需要這些工具可執行 `--fast`。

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
