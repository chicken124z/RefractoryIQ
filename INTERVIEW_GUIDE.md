# RefractoryIQ 面试演示指南

RefractoryIQ 采用**双页面架构**：业务用户工作台（`/`）面向真实外贸报价场景，工程测试与监控台（`/console`）集中展示系统原理、故障注入自修复、量化评测与底层证据分块。

## 3–5 分钟现场演示动线

提前启动 `.\start.ps1`，建议用浏览器打开两个标签页：`http://127.0.0.1:8000/`（用户工作台）和 `http://127.0.0.1:8000/console`（测试监控台）。全程约 4 分钟。

| 时间 | 页面 | 操作 | 要指出的关键工程点 |
| --- | --- | --- | --- |
| 0:00–0:25 | `/` | 展示纯用户工作台界面。 | 左侧只有询盘队列与新建入口，中间“客户左、AI 右”对比清晰，完全屏蔽底层技术噪音。 |
| 0:25–1:05 | `/` | 选中待核价询盘，点击 AI 回复下的引用胶囊（如 `📄 RB-001 产品规格书`）。 | 右侧弹出 Codex 风格原文卡片并以 `<mark>` 自动高亮与滚动定位依据原文，不点击则不占空间。 |
| 1:05–1:45 | `/` | 在底部追问框发送一轮客户追加消息（例如追问 `RB-002` 热震或 `CIF Rotterdam`），随后演示左侧悬浮齿轮切换轮次。 | 支持同一询盘多轮追问，左侧滚轮齿轮同步旋转并快速定位任意轮次或报价单位置。 |
| 1:45–2:15 | `/` | 在内联「商务核价与报价签发」表单填入单价/条款并提交批准。 | AI 只生成技术草稿与依据，最终单价与条款由人拍板，通过 `/review` 恢复持久化线程并签发正式报价函。 |
| 2:15–2:45 | `/console` | 切换到测试监控台，指出顶部健康指标与右侧 `50/50 Retrieval · 30/30 Guardrail` 评测结果。 | 工程测试与业务页面解耦，后端健康状态、Chroma 分块与离线评测回归一目了然。 |
| 2:45–3:20 | `/console` | 依次点击预设 `missing_param_rb003` 与 `safety_redline_if201`。 | `RB-003` 诚实披露 SiO₂/Al₂O₃ 数据缺口并要求炉批 COA；`IF-201` 触发严禁接触钢水/熔渣硬红线拦截。 |
| 3:20–4:10 | `/console` | 点击 `fault_injection_self_repair`（或打开 `护栏故障注入` 开关）观察实时 SSE 轨迹。 | 展示 `Attempt 1 FAIL`（Python 护栏捕获 `INVALID_CHUNK_ID`）→ `Self-Repair Loop` → `Attempt 2 PASS` 的有界自修复闭环。 |

## 八个工程深挖问答

### 1. 为什么用确定性 Python Guardrail，而不是纯 LLM-as-Judge？

引用核验本质上是确定性不变量问题：`verify_reply_draft` 直接核对 `chunk_id` 是否属于本轮召回集合、SKU 归属是否错位、引文长度与空白归一化原文是否精确匹配，以及请求 SKU 和安全红线是否全部覆盖。确定性规则给出可复现的错误码（如 `CROSS_SKU_CONTAMINATION`、`QUOTE_NOT_FOUND`），既能精准驱动自修复提示，也能做回归断言；LLM-as-Judge 适合补充评估语气与可读性，不应取代硬校验。

### 2. 服务重启以后，LangGraph 如何恢复人工批准？

工作流通过 `thread_id` 标识会话，`SqliteSaver` 将状态快照持久化写入 `checkpoints.sqlite`。到达 `human_approval` 节点时调用 `interrupt()` 暂停；哪怕服务重启，只要加载同一个持久化库与图定义，人工提交 `POST /api/inquiries/{thread_id}/review` 时就能用 `Command(resume=...)` 从暂停点精准恢复并签发报价函。

### 3. 为什么只允许一次自修复重试（`max_retries=1`），什么时候升级人工？

一次重试足以纠正偶发生成错误（如漏引用 SKU 或引文不完整）；若二次校验仍不通过，继续死循环只会增加延迟与成本并可能掩盖知识库本身缺失。因此预算耗尽后明确进入 `blocked_escalation`，在 `/` 对业务用户展示“需技术人员人工复核”，在 `/console` 暴露完整失败原因与错误码。

### 4. 语料如何分块，混合检索如何防止跨 SKU 污染？

按单个受控产品文档及 `##` 标题做确定性切分，生成稳定 `chunk_id`（如 `RB-001#c01`）并绑定 `sku` 元数据。检索阶段结合多语言向量召回与显式 SKU 过滤/兜底，确保多产品对比询盘不会漏掉任一 SKU；生成与校验阶段再通过 `CROSS_SKU_CONTAMINATION` 和 `MISSING_SKU_COVERAGE` 双向兜底。

### 5. 如何区分处理 RB-003 的知识缺口与 IF-201 的安全红线？

`RB-003` 的 SiO₂/Al₂O₃ 百分比缺失属于“资料待核实缺口”，系统严格禁止用相近牌号数值脑补，必须提示需依据炉批实验室 COA 确认；`IF-201` 严禁直接接触熔融金属/钢水/液态熔渣属于“不可妥协的安全红线”，一旦检测到相关工况但回复未包含安全警示，护栏直接返回 `MISSING_SAFETY_REDLINE` 拦截。

### 6. 离线 HuggingFace 缓存与 Windows 下 Chroma 的常见问题如何解决？

`KnowledgeBaseService` 会自动检测本地 `~/.cache/huggingface/hub` 下是否已存在 `paraphrase-multilingual-MiniLM-L12-v2`，命中缓存时自动设置 `HF_HUB_OFFLINE=1` 与 `local_files_only=True`，确保离线稳定运行；针对 Windows 下 ChromaDB 内存映射文件锁导致重建或测试清理报错的问题，重建索引使用 Chroma API 删改 ID 而不硬删目录，单元测试采用 `TemporaryDirectory(ignore_cleanup_errors=True)`。

### 7. 前端的业务解耦（`/` 与 `/console` 分离）和多轮对话是如何设计的？

业务侧不需要也不应看到 `thread_id`、`chunk_id`、护栏错误码或故障注入开关，因此 `/` 仅保留左-客户/右-AI 对话、左侧齿轮轮次切换、多轮追问、内联核价与点击弹出的 Codex 式原文卡片；全部测试开关、SSE 节点轨迹与评测面板都收拢到 `/console`，既便于平时业务演示，又能随时给技术面试官深挖底层实现。

### 8. 如何验证检索、护栏与工作流没有发生回归？

通过 `python scripts/run_evals.py` 运行 50 条评测集内型号检索用例与 30 条异常输出护栏用例生成基线报告（`50/50` 与 `30/30`），再运行 `python -m unittest discover -s tests -p "test_*.py" -v` 对护栏规则、检索分块、SSE 流、多轮追问、故障注入自修复及 HITL 批准/拒绝路径做端到端集成验证。
