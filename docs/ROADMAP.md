# Roadmap

美股研究 Agent：用 SEC 財報、股價和新聞回答美股研究問題的 LLM agent。

法說會訊號（切片 9 起）的目標：在半導體、軟體和觀察中的新興產業的法說會裡，找出新的警訊並附逐字原文；再誠實檢驗這些警訊有沒有比公開數字多說出什麼。這是研究工具，不用來交易，也不是投資建議。怎樣算成功見 [README](../README.md#what-counts-as-success)。

- 展示：本機 Compose；API image 推上 GHCR；雲端部署延後
- 主力 LLM：Gemini（AI Studio 免費層）；Claude 為選配比較組

### 資源原則

- **本機是開發用，要輕**：服務按需啟動，平常只開 Postgres；Airflow 等較重的服務放在 compose profile 裡，用到才開。
- **雲端只用免費方案，做作品展示**：不必完整，但技能清單上的每項技能都要有地方展示；跑不進免費方案的（例如 Airflow）留在本機，用 README 截圖和 demo 說明呈現。

---

## 技能清單

| 工具 | 角色 | 重點 |
|---|---|---|
| Pydantic AI | Agent 框架 | deps 注入、結構化輸出、多 agent、`TestModel` 測試 |
| MCP | 資料查詢 server | tools / resources / prompts、stdio 與 Streamable HTTP、tool 設計 |
| Langfuse | 觀測與 prompt 管理（Langfuse Cloud 免費方案，不自架） | OTel tracing、prompt 版本、datasets、experiments |
| LLM Evaluation | 品質把關 | golden dataset、分層 eval、judge 校準、CI gate |
| Docker | 本機與部署環境 | multi-stage、compose 多服務與 profile |
| GitHub Actions | CI/CD | PR 檢查、service container、eval gate、image 發佈 |
| Gemini | 主力 LLM 與 embedding | AI Studio 免費層 |
| Postgres + pgvector | 唯一資料庫 | hybrid search（向量 + 全文） |
| Airflow | 本機 ingestion（只在本機） | 排程與重跑、dynamic task mapping |
| FastAPI、Pytest、uv、ruff | API 與工程基礎 | |
| SEC EDGAR、Tiingo、Alpha Vantage、Finnhub | 資料來源 | 財報、股價、法說會逐字稿與 EPS、新聞 |
| React | 本機網頁 | 由 API 提供，用 HTTP 呼叫 API；2026-12-30 取代 Streamlit |
| GHCR | API image | 只從 `main` 推 |
| Render、Neon | 雲端部署（免費，延後） | |

---

## 切片（草案）

每一片都是從頭到尾打通、可以 demo 的 tracer bullet。內容會在每片開始時用 `/grill-with-docs` 和 `/to-tickets` 定案。

| 切片 | 內容 | 主要技能 | 狀態 |
|---|---|---|---|
| 1 | 寫死一筆財報數字 → MCP tool → Pydantic AI agent → CLI 回答；pytest 與 CI | MCP、Pydantic AI、Pytest、GitHub Actions | ✅ |
| 2 | 換成真實 SEC 財報資料，存進 Docker 裡的 Postgres | Docker、Postgres、SEC EDGAR | ✅ |
| 3 | 每次對話都有 trace；prompt 版本管理 | Langfuse | ✅ |
| 4 | 第一批 eval 題目，在 CI 中把關 | LLM Evaluation、GitHub Actions | ✅ |
| 5 | 10-K 文字的 RAG（hybrid search） | pgvector、Gemini embedding | ✅ |
| 6 | 股價資料：Tiingo → Postgres → MCP tools → 回答；合成股價進 eval | Tiingo | ✅ |
| 7 | 排程 ingestion：SEC 與股價的 ingestion 搬進 Airflow（只在本機，compose profile） | Airflow、Docker | ✅ |
| 8 | API 與網頁：FastAPI 包住 agent，Streamlit 頁面用 HTTP 呼叫它；image 在 CI build，API image 推上 GHCR；README 架構圖與截圖 | FastAPI、Streamlit、Docker、GHCR | ✅ |
| 9 | 法說會訊號：另一個套件 `earnings_signals` 讀法說會逐字稿，抓出管理層的五種警訊並附原文；驗證頁誠實呈現加入訊號後有沒有比公開數字更好（[ADR 0008](adr/0008-earnings-signals-count-only-after-the-models-cutoff.md)） | LLM 結構化輸出、LLM Evaluation、回測、Airflow | ✅ |
| 10 | 看得到每一場的驗證：逐筆報酬與同業、訊號當時是否來得及、每檔估算的交易成本；訊號旁邊附上 EPS、股價反應與下修前的展望（[#76](https://github.com/jojowither/us-stock-research-agent/issues/76)） | 回測、LLM 結構化輸出 | ✅ |
| 11 | 來得及的判讀：列出每家公司最新公布的法說會與判讀期限，一個指令 `signals-update` 完成抓取與判讀，驗證旁邊多三項更嚴格的檢查，CSV 與成本補齊（[#78](https://github.com/jojowither/us-stock-research-agent/issues/78)） | 回測、資料排程與額度管理 | ✅ |
| 12 | 資料備份：一個指令 `stock-backup` 把整個資料庫和手動標註存成一個檔案，每份都先試還原再留下；`signals-update` 每天自動備份，還原時不會蓋掉現有資料（[#80](https://github.com/jojowither/us-stock-research-agent/issues/80)） | Postgres 備份與還原、Docker | ✅ |
| 13 | 法說會訊號的新網頁：財經雜誌風格的深色頁面，最新的警訊當頭條，用逐字稿畫出整場法說會的聲波並標出警訊位置；列表可篩選、可分享網址、可下載 CSV，由 API 直接提供（[#81](https://github.com/jojowither/us-stock-research-agent/issues/81)） | React、TypeScript、Vite、OpenAPI 產生型別 | ✅ |
| 14 | 先看哪一場、能不能信：首頁固定列出最近的警訊，每筆判讀標明是否及時；另一次小的判讀從財報新聞稿抓出展望與 EPS，每個數字都要對得上原文；逐字稿兩季一起抓、越新越先；驗證多兩項檢查（[#84](https://github.com/jojowither/us-stock-research-agent/issues/84) 第一部分） | LLM 結構化輸出、防止幻覺、回測 | ✅ |
| 15 | 合成一個網頁：驗證頁與問答頁搬進新網頁，移除 Streamlit（[#84](https://github.com/jojowither/us-stock-research-agent/issues/84) 第二部分）。全部在 port 8000，8501 不再使用 | React、FastAPI | ✅ |
| 16 | 開盤前的準備與可信的紀錄：新頁面列出兩週內預計公布的公司，附上一場的警訊、當時給的展望與過去的股價反應；每次判讀都留下、不再覆蓋；驗證改量「訊號多抓到什麼」，並事先定好何時停用（[#85](https://github.com/jojowither/us-stock-research-agent/issues/85)，排在 15 之前做） | React、回測、實驗設計、Postgres | ✅ |
| 17 | 別人也能驗算的證據：使用者先作答、鎖定後才看模型答案的核對表；公司上一季的展望對照這一季的結果；驗證結果可匯出重算，報告不能改；公布前寫下自己的看法，之後對照（[#89](https://github.com/jojowither/us-stock-research-agent/issues/89)，排在 15 之前做） | LLM Evaluation、可重現的研究 | 功能已合併；人工核對還沒做 |
| 18 | 錯的來源資料進不了分數：逐字稿太短、放錯季或放錯公司就扣住並說明原因；來源改過的每個值都留下；股價少了天數就保留舊的，可疑股價不列入驗證；補回漏抓的財報新聞稿；頁面標出資料有多新（[#90](https://github.com/jojowither/us-stock-research-agent/issues/90)，排在 15 之前做） | 資料品質、Postgres trigger | ✅ |
| 19 | 一月財報季的準備：每日更新到 2027-03-26，判讀上限提高到 40，1/4 起每天兩次；1/5 起凍結判讀指示與模型；唯讀報告 `scripts/transcript_delay.py` 量出逐字稿比公布晚多久；寫明目標與成功標準（[#103](https://github.com/jojowither/us-stock-research-agent/issues/103)） | 資料排程與額度管理、實驗設計 | 進行中 |

## 之後再排

- **雲端部署**：Render + Neon。網頁由 API 提供，不用另外部署。2026-12-22 決定延後，先在本機展示。開始前要決定資料怎麼進 Neon，以及能公開展示的股價來源（見 ADR 0006）。
- **多輪對話**：目前一次 `stock-agent` 呼叫只回答一個問題。之後改成可以追問的 chatbot，把現有的問答頁改成對話介面。每一輪是一條 trace，同一段對話用 `session_id`（加進 `propagate_attributes`）串起來，在 Langfuse 的 Sessions 頁面看整段對話。（切片 3 決定先做單輪）
