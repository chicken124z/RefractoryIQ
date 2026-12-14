# RefractoryIQ · 项目总结、技术架构、测试集与使用说明

> 面向工业耐火材料跨境 B2B 出口场景的多智能体询盘处理、合规护栏校验与 HITL（Human-in-the-Loop）人工协同报价工作台。

---

## 一、项目目的与业务背景（Purpose）

工业耐火材料跨境 B2B 询盘（如高铝砖、抗剥落砖、轻质保温砖、浇注料、陶瓷纤维毯等）在实际外贸业务中存在四类高频高风险痛点：

1. **多 SKU 参数张冠李戴**：客户常在同一封邮件中对比多个型号（如 `RB-001` vs `RB-002` vs `RC-101`），通用 RAG 容易混用最高使用温度、氧化铝含量或包装规格。
2. **知识缺口幻觉脑补**：对于规格书刻意留白的批次级指标（如 `RB-003` 的 `SiO₂` / `Al₂O₃` 确切百分比需随炉批 COA 确认），LLM 极易用相似牌号参数捏造答复。
3. **高温安全红线失控**：例如 `IF-201` 陶瓷纤维毯**严禁直接接触熔融金属、钢水或强侵蚀液态熔渣**，一旦漏报安全提示或直接给出正式报价，将带来重大工程责任风险。
4. **外发英文邮件视角与审批边界不清**：报价单价、交期、有效期必须由外贸业务员人工确认拍板；若直接由单阶段 AI 生成，常出现擅自编造单价或输出「待我们正式报价时再确认」等半成品漏底话术。

**RefractoryIQ 的核心目标**：
- 在技术侧：**先检索受控知识库证据，再生成带原文引用锚点 `[[cite:n]]` 的技术分析与建议**，经确定性 Python 护栏逐字核验与有界自修复；不通过则进入 `blocked_escalation` 并给出可执行的中文核实清单，补充核实信息并通过校验后自动解锁。
- 在商务与发信侧：保留人工对单价、交期、有效期的最终决策权；通过「判断目的 AI → 生成草稿 AI（终稿视角 + `[INSERT ...]` 人工待填槽位）→ 独立审核 AI」三阶段流水线生成英文外发邮件草稿，发送前强校验占位符替换并支持模拟发送回传客户视角。

---

## 二、整体系统架构（Architecture）

### 2.1 系统总览流程图

```mermaid
flowchart TB
    subgraph UI["双页面前端（Vanilla ES Modules + HTML5 + CSS3）"]
        WB["业务用户工作台 /\nindex.html · app.js\n文件夹分组 · 多轮对话 · 草稿生成与发信"]
        SIM["模拟客户发消息 /console\nconsole.html · console.js\n新客户询盘 · 多轮追问 · 邮件投递查看"]
    end

    subgraph API["FastAPI + Uvicorn HTTP / SSE 服务层（api.py）"]
        REST["REST 接口\n/api/inquiries · /followup · /draft-email\n/send-email · /review · /folders · /knowledge · /evals/latest"]
        SSE["SSE 流式端点\nPOST /api/inquiries/stream"]
    end

    subgraph WF["LangGraph & 业务编排引擎（workflow.py）"]
        Graph["LangGraph StateGraph\nextract → retrieve → generate → verify → interrupt/block"]
        Checkpointer["SqliteSaver\ncheckpoints.sqlite 断点持久化"]
        EmailPipeline["三段式外发邮件草稿流水线\nStage 1 意图 AI → Stage 2 草稿 AI → Stage 3 审核 AI"]
        AutoUnlock["blocked 询盘补充核实自动解锁\n_resolve_followup_outcome"]
    end

    subgraph RAG["受控知识库与校验层"]
        KB["SKU 感知混合检索（knowledge_base.py）\nChromaDB + multilingual-MiniLM-L12-v2"]
        Guard["确定性 Python 护栏（guardrails.py）\nverify_reply_draft 9 类错误码校验"]
        Docs["7 份受控 Markdown 语料（knowledge/）"]
    end

    DB[("SQLite 持久化\nworkbench.sqlite\ninquiries · folders")]

    WB <--> REST
    SIM <--> REST
    WB -.->|"SSE 实时节点事件"| SSE
    REST --> Graph
    SSE --> Graph
    REST --> EmailPipeline
    REST --> AutoUnlock
    Graph <--> Checkpointer
    Graph --> KB
    Graph --> Guard
    EmailPipeline --> KB
    AutoUnlock --> KB
    AutoUnlock --> Guard
    Docs -->|"scripts/build_index.py"| KB
    Graph --> DB
    REST --> DB
```

### 2.2 LangGraph 核心状态机流程

```mermaid
flowchart TD
    Start(["新客户询盘"]) --> Extract["extract_inquiry\n确定性正则 + LLM 结构化提取\nSKU / 温度 / 数量 / 术语 / 安全红线"]
    Extract --> Retrieve["retrieve_evidence\nSKU 过滤向量召回 + 关键词 + 贸易主题重排"]
    Retrieve --> Generate["generate_reply\n生成中文技术分析与 [[cite:n]] 引用"]
    Generate --> Verify["verify_evidence\nverify_reply_draft 确定性护栏校验"]
    Verify --> Passed{"校验是否通过?"}
    Passed -->|"是"| Human["human_approval\ninterrupt() 持久化挂起 → pending_review"]
    Passed -->|"否"| Budget{"retry_count < 1?"}
    Budget -->|"是（最多自修复 1 次）"| Generate
    Budget -->|"否（预算耗尽）"| Block["blocked_escalation\nstatus=blocked · 生成中文核查建议清单"]
    Human -->|"POST /review\nCommand(resume=...)"| Approved["approved / rejected\n签发正式报价函"]
    Block -->|"底部追问补充核实信息\n且通过护栏校验"| Unlock["自动解锁为 pending_review\n可生成草稿并模拟发信"]
```

### 2.3 目录结构与核心文件说明

| 路径 | 职责说明 |
| --- | --- |
| `main.py` | Uvicorn 启动入口，监听 `127.0.0.1:8000` |
| `start.ps1` | Windows PowerShell 一键启动脚本，自动定位虚拟环境 |
| `pyproject.toml` | 项目元信息与依赖清单（Python >= 3.12） |
| `.env.example` | 环境变量模板（OpenAI 兼容接口地址、模型名、API Key） |
| `src/fde_agent/config.py` | 路径配置、`KNOWN_SKUS`、嵌入模型名及 `.env` 读取 |
| `src/fde_agent/schemas.py` | Pydantic 数据契约（询盘、轮次、引用、护栏、邮件草稿、文件夹） |
| `src/fde_agent/knowledge_base.py` | Markdown 章节分块、Chroma 索引构建与 SKU 感知混合检索 |
| `src/fde_agent/guardrails.py` | 确定性引用与安全红线校验引擎 `verify_reply_draft` |
| `src/fde_agent/workflow.py` | LangGraph 工作流、多轮追问、`blocked` 自动解锁、三段式邮件草稿生成与 SQLite 持久化 |
| `src/fde_agent/presets.py` | 5 个标准演示预设与 6 条开箱即用种子询盘（含已签发、待处理、已拦截场景） |
| `src/fde_agent/api.py` | FastAPI 路由注册与异常状态码映射（400/404/409/422/503） |
| `static/index.html`、`static/css/workbench.css`、`static/js/app.js` | 业务工作台 UI（左侧文件夹分组、轮次导航轨道、引用高亮侧卡、三段式草稿抽屉、加速滚动回到底部按钮） |
| `static/console.html`、`static/css/console.css`、`static/js/console.js` | 模拟客户发消息端（以新/老客户身份发送询盘与多轮追问，实时查看已发邮件） |
| `static/js/api.js`、`static/js/components.js` | 前端 API 请求封装与共享 DOM / 高亮 / 评测渲染组件 |
| `knowledge/` | 7 份受控 Markdown 业务知识库（5 款产品规格书 + 产品总目录 + 跨境贸易合规 SOP） |
| `scripts/build_index.py` | 离线重建 Chroma 向量库脚本 |
| `scripts/run_evals.py` | 离线量化评测脚本（50 条检索用例 + 30 条异常输出护栏用例） |
| `data/latest_eval_report.json` | 最新离线量化评测基线报告 |
| `tests/` | 单元测试与 FastAPI 集成测试套件（共 42 个测试用例） |

### 2.4 受控知识库语料（7 份文档 · 25 个分块）

| 文档 | 内容与工程约束 |
| --- | --- |
| `00_product_catalog.md` | 全系列 SKU 总表、工作衬/背衬定位区分与装柜计划原则 |
| `RB-001.md` | SK-36 高铝砖（1550°C 最高使用温度、230×114×65 mm、MOQ 20 吨、ISPM-15 托盘） |
| `RB-002.md` | SK-38 抗剥落高铝砖（1600°C、水泥回转窑过渡带、1100°C 水冷 ≥ 25 次热震） |
| `RB-003.md` | LZ-65 轻质保温砖（0.28 W/(m·K)、0.85 g/cm³、1300°C；**刻意省略 SiO₂/Al₂O₃ 数值，要求按炉批 COA 核实**） |
| `RC-101.md` | 低水泥高铝浇注料（1600°C、拌合水 5.5–6.5%、4 阶段烘炉曲线、1000kg/25kg 包装与 6 个月保质期） |
| `IF-201.md` | 硅酸铝陶瓷纤维毯 1260STD/1430HZ（**强制安全红线：严禁直接接触熔融金属/钢水/液态熔渣**） |
| `trade_compliance_sop.md` | FOB/CIF/DDP 贸易术语、ISPM-15 熏蒸、COA/SGS 检验、人工商务审批（HITL）与工程升级 SOP |

### 2.5 API 端点清单

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/` | 销售工作台页面 |
| `GET` | `/console` | 模拟客户发消息页面 |
| `GET` | `/api/health` | 健康检查（文档/分块/询盘数、LLM 配置状态） |
| `GET` | `/api/presets` | 获取 5 个预设询盘场景 |
| `GET` | `/api/inquiries` | 获取询盘列表（支持 `status` 过滤） |
| `GET` | `/api/inquiries/{thread_id}` | 获取单条询盘详情及完整轮次/邮件历史 |
| `POST` | `/api/inquiries` | 创建新询盘（支持 `async_process` 同步/异步运行） |
| `POST` | `/api/inquiries/stream` | SSE 流式执行询盘分析与自修复节点轨迹 |
| `POST` | `/api/inquiries/{thread_id}/followup` | 追加客户/销售跟进消息（通过校验可自动解锁 `blocked` 询盘） |
| `POST` | `/api/inquiries/{thread_id}/draft-email` | 触发「意图判断 → 草稿生成 → AI 审核」三段式英文外发邮件草稿生成（审核全拒返回 `422`） |
| `POST` | `/api/inquiries/{thread_id}/send-email` | 发送模拟外发邮件（`blocked`/`rejected` 状态拒绝并返回 `400`） |
| `POST` | `/api/inquiries/{thread_id}/review` | 提交 HITL 人工商务审批并用 `Command(resume=...)` 恢复 LangGraph 线程 |
| `GET` | `/api/folders` | 列出左侧自定义文件夹 |
| `POST` | `/api/folders` | 新建文件夹（含重名与长度校验） |
| `PATCH` | `/api/folders/{folder_id}` | 重命名文件夹 |
| `DELETE` | `/api/folders/{folder_id}` | 删除文件夹（关联对话安全恢复为未分组） |
| `PATCH` | `/api/inquiries/{thread_id}/folder` | 将询盘移入或移出指定文件夹（保持原 `updated_at` 排序稳定） |
| `GET` | `/api/knowledge/docs` | 列出受控知识库文档摘要 |
| `GET` | `/api/knowledge/docs/{doc_id}` | 读取知识库原文与分块（供右侧高亮卡片使用） |
| `GET` | `/api/evals/latest` | 读取最新离线量化评测 JSON 报告 |

---

## 三、核心技术原理（Principles）

### 3.1 确定性分块与 SKU 感知混合检索（`knowledge_base.py`）
1. **确定性切分**：严格按文件名确定 `doc_id` 与 `sku` 元数据，按 `#` / `##` 标题和固定窗口（`_CHUNK_SIZE = 900`, `_CHUNK_OVERLAP = 120`）生成稳定 `chunk_id`（如 `RB-001#c01`）。
2. **混合召回 + 显式兜底**：
   - 先用 `paraphrase-multilingual-MiniLM-L12-v2` 做全局向量召回（支持中英文跨语言查询）。
   - 提取/传入 `target_skus` 后，对每个目标 SKU 执行 `filter={"sku": sku}` 专项检索，并从原文档补齐向量漏召回的分块，确保多 SKU 询盘不会因 top-k 截断而丢失任何产品。
   - 结合关键词重合度、规格/包装需求偏置（`wants_specs` / `wants_packing`）以及 4 类贸易子主题覆盖重排（`incoterms` / `customs_docs` / `coa_inspection` / `commercial_review`），同时防止无关未请求 SKU 污染上下文。

### 3.2 确定性 Python 护栏（`guardrails.py`）
相比纯 LLM-as-Judge 的不可复现性，`verify_reply_draft` 通过硬代码规则检查每一条技术草稿，输出精确错误码：
- `EMPTY_ANSWER`：技术答复正文为空
- `NO_CITATIONS`：未附带任何引用依据
- `INVALID_CHUNK_ID`：引用了本轮未召回或不存在的 `chunk_id`
- `CROSS_SKU_CONTAMINATION`：引用块与声明 `sku` 不一致，或引用 `GENERAL` 文档时文中未出现该 `sku`
- `QUOTE_TOO_SHORT`：归一化后引文少于 6 个字符
- `QUOTE_NOT_FOUND`：空白归一化后的引文在对应分块原文中不存在（抓出数字篡改/幻觉）
- `MISSING_SKU_COVERAGE`：客户询盘涉及且知识库存在的目标 SKU 未被有效引用覆盖
- `MISSING_SAFETY_REDLINE`：命中高风险安全标记（如 `IF-201` 熔融接触）但未输出非空安全警示
- `INVALID_INLINE_CITATION`：正文中的 `[[cite:n]]` 标记越界或格式无效

### 3.3 有界自修复与 `blocked` 询盘自动解锁闭环（`workflow.py`）
- 初始流程护栏失败时仅重试 1 次（`max_verification_retries = 1`），防止死循环与掩盖真实语料缺口；仍失败则进入 `blocked_escalation`，生成包含 **「核查结论：」**、**「需进一步核实的信息：」** 与已验证文档引用的中文核查指导草稿（`draft_mode="blocked_guidance"`），同时禁止外发邮件与草稿生成。
- 业务员完成线下核实后，在页面底部输入框提交补充信息；一旦新一轮跟进回复通过护栏校验，`_resolve_followup_outcome()` 自动将该询盘从 `blocked` 解锁为 `pending_review`，清空升级拦截原因，右侧蓝色 **「AI生成邮件草稿」** 按钮随即启用。

### 3.4 三段式上下文隔离外发邮件流水线（`draft_outbound_email`）
点击 **「AI生成邮件草稿」** 后执行三步流水线（结果按对话与知识库内容 SHA-256 指纹缓存）：
1. **Stage 1 · 意图判断 AI（`_CustomerIntentAnalysis`）**：**严格无状态且上下文最小化**——仅传入按时间正序排列的双边真实往来邮件（客户来信 + 已发送邮件），屏蔽内部技术分析、销售备注、知识库及历史意图判断，精准判断最新一封邮件是否真正在索要报价，区分「报价 SKU」与「仅技术对比 SKU」。
2. **Stage 2 · 草稿生成 AI（`_GeneratedEmailDraft`）**：传入本次 Stage 1 意图、双边邮件、销售内部备注与检索到的受控知识库分块；强制 **「终稿视角（Final-Send Perspective）」** 与 `[INSERT UNIT PRICE, e.g. USD/MT]` / `[INSERT LEAD TIME, ...]` / `[INSERT VALIDITY, ...]` 人工待填槽位规范，禁止出现 `"in our formal quotation"`、`"internal sign-off"` 等半成品泄露话术。
3. **Stage 3 · 独立审核 AI（`_EmailDraftReview`）**：与 Stage 2 共享完全相同的不可变基础上下文，但**严格隔离历史审核意见、历史草稿和重试次数**（只审查当前候选主题和正文）。若驳回则将意见传给 Stage 2 定向重写，最多 3 轮；仅当审核通过才返回给前端展示，3 次仍未过审则返回 HTTP `422` 拒绝展示未过审草稿。前端提交发送前再次校验是否仍残留 `[INSERT ...]` 占位符并自动高亮定位。

---

## 四、测试集与评测说明（Evaluation & Testing）

### 4.1 离线量化评测集（`scripts/run_evals.py`）

离线评测脚本同时覆盖 **50 条「评测集内型号检索」** 与 **30 条「异常输出」护栏拦截**，报告自动写入 `data/latest_eval_report.json` 并供 `GET /api/evals/latest` 读取：

| 评测维度 | 规模与覆盖分布 | 基线通过率 |
| --- | --- | --- |
| **评测集内型号检索（Retrieval Eval）** | **共 50 条**（全中/英/双语提问）：<br>- `RB-001`、`RB-002`、`RB-003`、`RC-101`、`IF-201` 各 7 条（规格、化学成分、MOQ/交期、包装、施工/烘炉、安全红线等）<br>- 多型号对比与跨文档联合检索 8 条<br>- 贸易合规 SOP 与产品总目录（`GENERAL`）7 条 | **50 / 50 (100%)** |
| **异常输出拦截（Guardrail Eval）** | **共 30 条**（全部断言 `passed=False` 且错误码严格一致）：<br>- 空白回答 / 无引用 / 复合缺失（3 条）<br>- 伪造或未召回 `chunk_id`（4 条）<br>- 跨型号 SKU 串台及 `GENERAL` 文档串台（5 条）<br>- 过短引文（2 条）<br>- 捏造温度 / `RB-003` 氧化物百分比 / 热震 / 加水量 / 密度（6 条）<br>- 多 SKU 漏覆盖（3 条）<br>- 遗漏 `IF-201` 熔融接触安全红线（3 条）<br>- 非法 `[[cite:n]]` 内联引用编号（2 条）<br>- 多重并发异常组合（2 条） | **30 / 30 (100%)** |

### 4.2 自动化单元与 API 集成测试集（`tests/` · 共 42 项）

| 测试文件 | 用例数 | 验证范围 |
| --- | --- | --- |
| `tests/test_guardrails.py` | 12 | 护栏正例（空白归一化、多 SKU）与 9 类异常拦截错误码精确匹配 |
| `tests/test_retrieval.py` | 8 | 7 份文档数量、确定性分块、`RB-003` 无数值氧化物、红线召回、多 SKU 包装与贸易文档多子主题召回 |
| `tests/test_workflow_api.py` | 22 | SSE 事件流、故障注入 1 次自修复、HITL `interrupt/resume` 批准与拒绝、同步/异步追问锁释放、`blocked` 核查指导与补充核实自动解锁、三段式邮件草稿上下文严格隔离与 3 次拒审拦截、`[INSERT ...]` 终稿视角、左侧文件夹 CRUD 与拖拽归属 |

### 4.3 运行验证命令

在 `fde-agent-demo` 目录下执行（Windows PowerShell 示例，假设 `.venv` 或共享虚拟环境已就绪）：

```powershell
# 1. 重建本地 Chroma 向量索引（首次运行或修改 knowledge/*.md 后执行）
python scripts\build_index.py

# 2. 运行离线量化评测（50 条型号检索 + 30 条异常输出护栏）
python scripts\run_evals.py

# 3. 运行全量单元与 API 集成测试（42 项）
python -m unittest discover -s tests -v

# 4. 可选：前端 JS 语法检查（需本地安装 Node.js）
node --check static\js\api.js
node --check static\js\app.js
```

**最近一次实测验证结果**：
- `python scripts/run_evals.py`：退出码 `0`，`retrieval: 50/50 (100%)`、`guardrail: 30/30 (100%)`、`overall_passed: true`。
- `python -m unittest discover -s tests -v`：**42/42 全部通过（OK）**。

---

## 五、安装、配置与使用说明（User Manual）

### 5.1 环境准备与安装

1. 确保本地已安装 **Python 3.12+**。
2. 创建或激活虚拟环境并安装依赖（参考 `pyproject.toml`）：
   ```powershell
   uv sync
   # 或 pip install fastapi uvicorn langgraph langgraph-checkpoint-sqlite langchain-chroma langchain-huggingface langchain-openai sentence-transformers pydantic python-dotenv httpx
   ```
3. 复制环境变量模板 `.env.example` 为 `.env`，填入实际 API Key（支持 DeepSeek 或任意 OpenAI 兼容端点）：
   ```ini
   OPENAI_API_KEY=your_api_key_here
   OPENAI_BASE_URL=https://api.deepseek.com
   OPENAI_MODEL=deepseek-chat
   ```
   > **离线降级说明**：若未配置有效 `OPENAI_API_KEY`，系统自动回退到基于知识库与规则的确定性回复与草稿模板，全流程依然可完整运行和演示。
   > **离线嵌入缓存提示**：若本机 HuggingFace 缓存已存在 `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`，`KnowledgeBaseService` 会自动启用 `HF_HUB_OFFLINE=1` 与 `local_files_only=True`，断网亦可正常启动。

### 5.2 启动服务

```powershell
# 方式一：一键脚本启动（自动优先匹配本目录 .venv 或上级共享环境）
.\start.ps1

# 方式二：直接用当前环境的 Python 启动
python main.py
```

启动成功后访问：
- **销售工作台（主界面）**：`http://127.0.0.1:8000/`
- **模拟客户发消息**：`http://127.0.0.1:8000/console`

### 5.3 核心使用流程

1. **查看与分类询盘（左侧栏）**：
   - 通过顶部 **筛选抽屉**（全部 / 待处理 / 已签发 / 需人工复核 / 已拒绝）与 **时间正倒序切换** 筛选队列。
   - 点击 **新建文件夹** 图标创建客户/产品分类文件夹，可**直接拖拽对话卡片**或点击卡片右上角文件夹图标移动分组；支持文件夹折叠、内联重命名与二次确认删除。
2. **阅读 AI 技术分析与原文溯源（中间对话区）**：
   - 点击左侧任意对话会自动滚动至底部最新消息；向上翻阅历史消息后，底部居中会浮现 Antigravity 风格圆形向下箭头按钮，点击可平滑加速滑回最底部。
   - 点击蓝色引用链接（如 `RB-001 规格参数`），右侧弹出规格书原文卡片并自动 `<mark>` 高亮对应段落。
3. **处理被拦截（`blocked`）询盘**：
   - 查看助手给出的「核查结论」与「需进一步核实的信息」，完成线下核实后在底部输入框发送补充结论；通过护栏校验后将**自动解锁**为 `pending_review`。
4. **多轮追问与模拟客户联调（`/console`）**：
   - 点击左下角「模拟客户发消息 →」进入 `/console`，可使用 5 个预设快速发起新客户询盘，或选定已有对话继续以客户身份回信，工作台侧边栏会自动出现未读蓝点提醒。
5. **AI 生成、人工编辑并模拟发送外发邮件**：
   - 在底部操作栏点击蓝色 **「✦ AI生成邮件草稿」**，系统自动执行「判断客户目的 → 生成终稿视角草稿 → 独立 AI 审核」并在通过后展开编辑抽屉。
   - 若为报价邮件，将正文中的 `[INSERT UNIT PRICE, ...]`、`[INSERT LEAD TIME, ...]`、`[INSERT VALIDITY, ...]` 替换为实际商务数字（未替换前点击发送会阻止并高亮提示定位），随后点击 **「模拟发送邮件 ↗」**，邮件卡片将记录在对话时间线并同步到客户模拟邮箱视图。
