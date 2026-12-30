# CBALL 175 工作站架構

## 主機與網路

| 項目 | 說明 | 範圍 |
| --- | --- | --- |
| 運算 | RTX 5090，服務以 Docker Compose 管理。 | 可分享 |
| 對外入口 | https://cball.computing.ncku.edu.tw 經路由器 TCP 80、443 轉到 Nginx。 | 可分享 |
| 轉送目標 | @@host@@ | 站內 |

## 服務與部署位置

| 服務 | Compose 專案 | 說明 | 部署位置 | 範圍 |
| --- | --- | --- | --- | --- |
| 正式站 | cball-live-175 | Nginx 分流 /transcribe/ 到 NeuroAI，/lexilight/ 到 LexiLight。舊版 Whisper 與 Gemma 停用，保留供回復。 | /data/infrastructure/standby-20261215/live.json | 可分享 |
| 模型平台 | cball-selfhost | /selfhost/ 提供管理工作台，/selfhost/v1 為專案 API。以 GET /models 核對能力、版本和 ready。 | /data/infrastructure/selfhost/compose.json | 可分享 |
| AD System | ad_system | /ad_system/ | @@ad_path@@ | 可分享 |
| AD Village | ad_village | 獨立部署 | @@village_path@@ | 可分享 |
| AI Dialogue | ai-dialogue | 獨立部署，目錄與儲存庫待確認。 | - | 可分享 |
| AD Experiment | - | 獨立部署，現況待確認。 | - | 可分享 |
| 整合測試 | cball-trial-175 | 隔離的合成驗收環境 | /data/backup-staging/migration-20261215/trial | 站內 |
| 預同步資料庫 | cball-standby-175 | 用於備份，不接收正式寫入。 | - | 站內 |

## 程式庫與部署目錄

| 系統 | GitHub | 分支 | 說明 | 部署目錄 | 範圍 |
| --- | --- | --- | --- | --- | --- |
| 模型平台 | momonong/selfhost-models | cball | 模型 API、推論服務、管理工作台及主機版本監控。工作台程式在 deploy/cball/workstation。 | /data/infrastructure/selfhost | 可分享 |
| NeuroAI | @@neuroai_repo@@ | main | Backend、Core、前端和 PostgreSQL 負責個案、媒體、排程、DER、校稿與匯出。經 Docker 私網使用 Selfhost 的 All19 轉錄與單段重辨識。Gemma 已接入，自動文字校稿維持關閉。 | /data/infrastructure/standby-20261215/live.json | 可分享 |
| AD System | @@ad_repo@@ | - | 分支待確認 | @@ad_path@@ | 站內 |
| LexiLight | - | - | 部署映像 momonong/lexilight，原始碼儲存庫待確認。 | - | 可分享 |

## 資料與維運目錄

| 用途 | 目錄 | 說明 | 範圍 |
| --- | --- | --- | --- |
| 部署 | /data/infrastructure | 入口、各服務部署設定與版本快照 | 可分享 |
| 入口 | /data/infrastructure/nginx | 正式站與憑證續期設定 | 站內 |
| 服務 | /data/services | 依服務區分執行狀態與資料 | 可分享 |
| 轉錄資料 | /data/services/neuroai/live-20261215/data | 影音、稿件與工作排程 | 站內 |
| 資料庫 | /data/services/neuroai/pg-live-20261215 | PostgreSQL 正式叢集 | 站內 |
| LexiLight | /data/services/lexilight/live-20261215 | 圖譜及 PDF | 站內 |
| Selfhost | /data/services/selfhost | 工作台狀態、權限及執行目錄 | 站內 |
| 模型 | /data/models | Selfhost 的 All19 與 Gemma 唯讀權重 | 可分享 |
| 快取 | /data/cache | 模型快取 | 可分享 |
| 轉錄快取 | /data/cache/neuroai | 轉錄模型快取 | 站內 |
| 備份 | /data/backup-staging | 受限備份與仍在使用的部署檔，請勿清理。 | 可分享 |
| Docker | /var/lib/docker | 主機容器儲存區 | 站內 |

## 變更紀錄

| 日期 | 維護組 | 變更 | 驗證 |
| --- | --- | --- | --- |
| 2026-12-20 | NeuroAI / Selfhost | 轉錄與單段建議改走共用 All19，舊推論容器保留供回復。 | 依 175 切換紀錄整理。首次導入前請核對其餘服務及目錄。 |
