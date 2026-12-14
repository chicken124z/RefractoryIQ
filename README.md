# RefractoryIQ · 工业耐材跨境 B2B 询盘与智能报价工作台

RefractoryIQ 是面向工业耐火材料跨境 B2B 外贸场景的 Multi-Agent 询盘处理与人工协同报价工作台。系统围绕工业现场的真实痛点设计：**多 SKU 参数归属防混用、产品资料缺口诚实披露、高温熔融接触安全红线硬阻断、人工商业核价权责边界控制，以及上下文严格隔离的三段式外发邮件草稿生成与审核**。

> 完整项目总结（目的、架构、原理解析、50+30 评测集与 42 项测试明细、完整使用手册）请参阅 **[PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)**；演示讲稿与深度架构问答见 **[INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md)**。

## 双页面工作台 · Dual-Page Architecture

- **销售工作台（`/` — [index.html](static/index.html)）**：
  - **左侧文件夹与队列管理**：支持新建/重命名/删除文件夹、拖拽分组与悬浮菜单快捷移入、折叠状态持久化、状态筛选与时间排序。
  - **非对称对话流与原文溯源**：进入对话默认滑至最新消息，向上浏览时显示 Antigravity 风格加速「回到底部」悬浮按钮；右侧悬停轨道快速跳转轮次；点击蓝色引用标记在右侧弹出受控规格书高亮原文卡片。
  - **受控核查与自动解锁**：护栏拦截的 `blocked` 询盘展示中文「需进一步核实的信息」，销售在底部补充核实结论并通过护栏校验后自动解锁。
  - **三段式 AI 外发邮件草稿**：点击「✦ AI生成邮件草稿」触发 **意图判断 AI（仅双边邮件）→ 草稿生成 AI（终稿视角 + `[INSERT ...]` 商业待填位）→ 独立审核 AI（严格隔离历史审核意见，最多 3 轮）**，通过审核后展示并在发送前强校验占位符替换。
- **模拟客户发消息（`/console` — [console.html](static/console.html)）**：支持以新客户身份快速触发 5 个标准预设或自定义询盘，也支持选择既有线程以客户身份多轮回复，并实时接收销售模拟发出的外发邮件。

## 系统架构 · System Architecture

```mermaid
flowchart LR
    Sales["销售工作台 (/)"] -->|"多轮跟进 · 草稿生成 · 发信 · 文件夹"| API["FastAPI / Uvicorn"]
    Customer["模拟客户 (/console)"] -->|"新询盘 · 多轮追问 · 收信"| API
    API -->|"LangGraph SSE / REST"| Graph["LangGraph StateGraph"]
    Graph <-->|"Thread Checkpoints"| Checkpoints["SQLite / SqliteSaver"]
    Graph --> Retrieval["SKU 感知混合检索"]
    API --> EmailPipe["三段式外发邮件草稿流水线"]
    EmailPipe --> Retrieval
    Retrieval --> Chroma["ChromaDB + Multilingual MiniLM"]
    Docs["7 份受控 Markdown 文档"] -->|"scripts/build_index.py"| Chroma
    Graph --> Guard["确定性 Python 护栏 (verify_reply_draft)"]
    API --> Store["SQLite (inquiries + folders)"]
```

## LangGraph 状态机 · 自修复、拦截解锁与 HITL

```mermaid
flowchart TD
    Start(["Start Inquiry"]) --> Extract["extract_inquiry"]
    Extract --> Retrieve["retrieve_evidence"]
    Retrieve --> Generate["generate_reply"]
    Generate --> Verify["verify_evidence"]
    Verify --> Valid{"Verification passed?"}
    Valid -->|Yes| Human["human_approval: interrupt() -> pending_review"]
    Valid -->|No| Budget{"retry_count < 1?"}
    Budget -->|"Yes"| Generate
    Budget -->|"No"| Block["blocked_escalation -> blocked_guidance"]
    Block -->|"补充核实信息并通过护栏"| Human
    Human -->|"POST /review 或 AI生成草稿并模拟发信"| End(["Completed"])
```

`verify_evidence` 调用确定性 `verify_reply_draft`，检查 `chunk_id` 存在性、SKU 归属、空白归一化原文引文与安全红线覆盖情况（`INVALID_CHUNK_ID`、`CROSS_SKU_CONTAMINATION`、`QUOTE_TOO_SHORT`、`QUOTE_NOT_FOUND`、`MISSING_SKU_COVERAGE`、`MISSING_SAFETY_REDLINE`、`INVALID_INLINE_CITATION`、`EMPTY_ANSWER`、`NO_CITATIONS`）。

## 受控知识库 · Controlled Corpus

| `knowledge/` 文档 | 说明 |
| --- | --- |
| `00_product_catalog.md` | 产品总目录、SKU 定位与装柜包装指导 |
| `RB-001.md` | SK-36 高铝耐火砖（1550°C、230×114×65 mm、MOQ 20 吨、ISPM-15 出口包装） |
| `RB-002.md` | SK-38 高铝抗剥落耐火砖（1600°C、水泥回转窑过渡带、热震循环） |
| `RB-003.md` | LZ-65 保温轻质砖（刻意不列 SiO₂ / Al₂O₃ 具体数值，要求炉批实验室 COA 确认） |
| `RC-101.md` | 低水泥高铝耐火浇注料（1600°C、加水量、养护、四阶段烘炉曲线与储运包装） |
| `IF-201.md` | 硅酸铝陶瓷纤维毯（含严禁直接接触熔融金属/钢水/液态熔渣的强制安全红线） |
| `trade_compliance_sop.md` | 跨境 B2B 贸易条款（FOB/CIF/DDP）、ISPM-15 熏蒸、COA/SGS 与 HITL 审批规范 |

## 快速启动 · Quickstart

1. 复制 `.env.example` 为 `.env` 并填入 API Key（未配置时自动以离线确定性模式运行）。
2. 启动服务：

```powershell
.\start.ps1
```

访问：
- 销售工作台：`http://127.0.0.1:8000/`
- 模拟客户发消息：`http://127.0.0.1:8000/console`

重建索引、运行离线评测与全量测试：

```powershell
python scripts\build_index.py
python scripts\run_evals.py
python -m unittest discover -s tests -v
```

## API 端点总览

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/`、`/console` | 销售工作台页面 / 模拟客户发消息页面 |
| `GET` | `/api/health`、`GET /api/presets` | 服务健康状态与 5 个标准预设 |
| `GET` / `POST` | `/api/inquiries`、`/api/inquiries/stream` | 查询/创建询盘与 SSE 实时节点流 |
| `GET` | `/api/inquiries/{thread_id}` | 获取询盘详情、多轮记录与已发邮件 |
| `POST` | `/api/inquiries/{thread_id}/followup` | 追加跟进消息（通过护栏自动解锁 `blocked`） |
| `POST` | `/api/inquiries/{thread_id}/draft-email` | 三段式外发邮件草稿生成与独立 AI 审核 |
| `POST` | `/api/inquiries/{thread_id}/send-email` | 模拟发送外发邮件 |
| `POST` | `/api/inquiries/{thread_id}/review` | 提交 HITL 人工核价并通过 `Command(resume=...)` 恢复 |
| `GET` / `POST` / `PATCH` / `DELETE` | `/api/folders`、`/api/folders/{folder_id}`、`/api/inquiries/{thread_id}/folder` | 左侧文件夹分类管理与对话归属 |
| `GET` | `/api/knowledge/docs`、`/api/knowledge/docs/{doc_id}` | 受控知识库文档列表与原文详情 |
| `GET` | `/api/evals/latest` | 获取最新离线量化评测报告 |

## 评估与测试基线 · Evaluation

| 验证项 | 基线结果 |
| --- | --- |
| Retrieval Eval（评测集内型号检索） | **50/50 (100%)** |
| Guardrail Eval（异常输出拦截） | **30/30 (100%)** |
| 单元与 API 集成测试（`unittest discover`） | **42/42 (100%)**，覆盖护栏、检索、SSE、自修复、自动解锁、三段式草稿、文件夹与 HITL |

更多原理细节与测试说明请见 **[PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)** 与 **[INTERVIEW_GUIDE.md](INTERVIEW_GUIDE.md)**。
