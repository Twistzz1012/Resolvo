# Resolvo

**基于 MCP 的有状态多智能体零售客服系统。**  
Python 3.12 · FastAPI · Pydantic v2 · SQLite · MCP (stdio) · OpenAI 兼容接口

> 对外名称使用 Resolvo；Python 包名、CLI 与部分内部标识沿用历史代号 `orderweave`。

用户说一句“耳机左耳没声音了，用了三天，我想退货”，系统会完成：识别意图 → 分诊到退货办理角色 → 通过 MCP 查询订单和售后政策 → 校验资格、生成退款报价 → 用户确认 → 幂等提交售后单。取消订单、改地址、排障、政策问答和人工升级也走同一套机制。

![待确认的取消订单草案](docs/screenshots/03-confirm-card.png)

## 已实现的能力

- **四类专职 Agent**：接待、技术支持、退货办理、人工升级；同一时刻一个角色拥有会话，通过结构化 `handoff_to_agent` 交接，最多 3 次。
- **受预算约束的 Agent Loop**：每个角色内层手写 tool-use 循环——模型返回 `tool_calls` → 编排层经 MCP 执行 → 把 `tool` 结果回填上下文 → 再次推理，直至模型给出最终回复；外层按 handoff 切换角色。分诊与角色共享每轮 8 次模型调用预算，预算耗尽、交接超限或模型异常均确定性回退人工。
- **真实 MCP 工具链**：4 个独立的 stdio MCP Server（订单、知识、售后、工单），共 17 个工具，FastAPI 和 CLI 通过 MCP 客户端调用它们。
- **身份与工具边界**：`trusted_actor_id` / `trusted_session_id` 只由网关从已核验会话注入，模型看不到也传不进；每个角色有工具白名单，`commit_*` / `void_*` 永远不暴露给模型。
- **上下文管理**：历史按最近 30 条 + 12000 字符双预算截断，较早对话压缩成有界、带角色标识的摘要；单条工具结果回填前最多保留 6000 字符；交接时把结构化原因和上一角色最近 6 次工具调用的事实带给下一角色，避免重复查询和上下文无限增长。
- **确定性路由保护**：明确的“转人工/人工服务”等指令走规则前置直达 `escalation`，不耗分诊模型调用；“人工客服电话”类咨询和“不要转人工”否定句不会误触发。命中 `needs_clarification` 且主意图置信度低于 0.5 时先澄清，不进入业务角色；多意图全部识别但只执行主意图，次要意图写入 `deferred_intents` 供下一轮分诊参考，并在本轮角色上下文中可见。
- **先确认后写入**：所有取消、改地址、退货、换货先调用 `prepare_*` 生成待确认草案，再由编排层在用户确认后执行。草案 15 分钟过期，只能由本人确认；重复确认用同一个派生 `operation_id` 幂等。
- **可恢复与并发安全**：会话状态乐观锁 CAS；`operations` 唯一约束把“幂等记录 + 业务状态 + 草案状态”放在一个 SQLite `BEGIN IMMEDIATE` 事务里；模拟了“已提交但状态没保存”的恢复。
- **异常恢复**：模型在 `prepare_*` 之后失败时，系统先以原子操作作废尚未展示的孤儿草案，再创建人工工单，修复了人工结束后旧草案仍阻塞新办理的问题；人工结束工单与用户轮次共用会话锁，CAS 冲突返回结构化 409 而非 500。
- **人工坐席闭环**：转人工后 AI 暂停，工单进入 `/agent` 坐席台；坐席认领、人工回复、结束工单后 AI 恢复。
- **意图评测**：153 条 dev + 106 条不参与调优的 locked test；六类业务意图 + `other`，支持多意图、上下文依赖、澄清和槽位。
- **单 Agent vs 多 Agent 公平对比**：19 个端到端场景，同一模型、同一 MCP 工具、同一判分器；确定性检查最终数据库状态、工具轨迹、关键回复事实。
- **两种模型模式**：配置 DeepSeek / Qwen 等 OpenAI 兼容接口即可真实运行；没有 API Key 时使用明确标注的 `offline-rules` 规则演示，不能冒充真实模型结果。

## 快速开始

环境要求：Python 3.12+，支持 Windows / macOS / Linux。以下以 Windows PowerShell 为例。

```powershell
# 在仓库根目录：首次使用先创建虚拟环境并安装依赖
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 可选：复制配置模板；不配置密钥时自动进入 offline-rules 演示
Copy-Item .env.example .env

# 启动
.\.venv\Scripts\python.exe -m orderweave.cli serve --port 8000
```

打开：

- 用户聊天页：<http://127.0.0.1:8000/>
- 人工坐席台：<http://127.0.0.1:8000/agent>
- FastAPI 文档：<http://127.0.0.1:8000/docs>

### 配置真实模型（DeepSeek / Qwen 等）

编辑 `.env`（不要把密钥提交或发到聊天里）：

```dotenv
ORDERWEAVE_LLM_PROVIDER=openai
ORDERWEAVE_OPENAI_API_KEY=你的密钥
ORDERWEAVE_OPENAI_BASE_URL=https://api.deepseek.com
ORDERWEAVE_OPENAI_MODEL=deepseek-chat
ORDERWEAVE_OPENAI_TEMPERATURE=0
ORDERWEAVE_OPENAI_MAX_TOKENS=900
```

Qwen 可使用 DashScope 的 OpenAI 兼容地址（以服务商当前文档为准）：

```dotenv
ORDERWEAVE_OPENAI_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
ORDERWEAVE_OPENAI_MODEL=qwen-plus
```

如果 `ORDERWEAVE_LLM_PROVIDER=auto`，填了 key 就使用 OpenAI 兼容模型，否则使用离线规则。也可以通过 `DEEPSEEK_API_KEY` / `OPENAI_API_KEY` 提供密钥。重启服务后，侧栏会显示当前模型。

### CLI

```powershell
.\.venv\Scripts\python.exe -m orderweave.cli chat --customer C1001 --mode multi
.\.venv\Scripts\python.exe -m orderweave.cli chat --customer C1001 --mode single
```

### 演示账号与可试话术

演示验证码统一为 `123456`。数据是本地生成的虚构样例。

| 客户 | 手机号 | 可用场景 |
|---|---|---|
| 林晓 C1001 | 13800001001 | 取消待发货订单、耳机质量问题退货、键盘超期退回、转人工 |
| 陈默 C1002 | 13800001002 | 咖啡机漏水排障、改地址、已发货取消/改地址被拒、投诉升级 |
| 周宁 C1003 | 13800001003 | 耳机换货、洁面巾不适用七天无理由 |

可点击聊天页的快捷话术，也可以输入：

```text
帮我查一下我的订单
把订单 OW20260309001 取消
确认
我的耳机左耳没声音，用了三天，我想退货
退货运费谁出
我的咖啡机漏水了，怎么排查
转人工
```

订单签收时间相对建库时刻生成，所以“刚用三天”“超过十五天”等政策分支始终成立。

## 架构

```text
用户 Web / CLI / HTTP
        │
        ▼
FastAPI（api.py）── /agent 人工坐席台
        │
        ▼
OrderWeaveOrchestrator（orchestrator.py）
  ├─ 意图分诊：显式人工规则前置 + LLM 结构化输出（无 Key 时 offline-rules）
  ├─ 路由：reception / tech / returns / escalation / generalist
  ├─ 任务记录 · handoff 队列 · 预算控制 · 超限回退人工
  ├─ 上下文：历史双预算摘要 · 工具结果截断 · 交接事实摘要
  ├─ 写入闸门：prepare → 展示草案 → 用户确认 → system 执行
  └─ 状态机：active → awaiting_confirmation → active
                     └→ waiting_human → active
        │  每个角色只看到自己的工具白名单
        ▼
MCPGateway（mcp_gateway.py，stdio 持久连接 + trusted context 注入）
  ├─ orders MCP：get_orders / get_order / prepare_cancel_order / prepare_address_change / commit_* / void_*
  ├─ knowledge MCP：search_knowledge / search_products / get_product / get_troubleshooting_guide
  ├─ aftersales MCP：prepare_return / prepare_exchange / get_aftersale_status / commit_* / void_*
  └─ tickets MCP：create_escalation_ticket / get_ticket
        │
        ▼
SQLite：订单/商品/政策/售后/工单 + session_state + messages + events + tool_calls + operations
```

四个角色：

| 角色 | 负责 | 代表性工具 |
|---|---|---|
| 接待 reception | 订单、物流、取消、改地址、政策 FAQ、商品咨询 | `get_orders`、`search_knowledge`、`prepare_cancel_order`、`prepare_address_change` |
| 技术支持 tech | 官方排障步骤、保修/使用问题 | `get_troubleshooting_guide`、`get_order`、`search_knowledge` |
| 退货办理 returns | 退货/换货资格、退款试算、提交售后 | `prepare_return`、`prepare_exchange`、`get_aftersale_status` |
| 人工升级 escalation | 投诉/人工请求/技术未解决/政策例外 → 工单、交接摘要、暂停 AI | `create_escalation_ticket`、`get_order` |

更细的设计见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)：状态模型、身份与权限、事务一致性、恢复流程和单 Agent 基线口径。

## 单 Agent vs 多 Agent

`/api/auth/login` 或 UI 的“运行模式”可以选择 `multi` / `single`。

| | 多 Agent | 单 Agent 基线 |
|---|---|---|
| 角色 | 四类专职角色 + 结构化 handoff | 一个 generalist |
| 提示词 | 每角色只拿自己的 SOP | 一份合并的全量 SOP |
| 工具 | 每角色只暴露白名单工具 | 暴露全部公开工具，无 handoff；内部 commit/void 仍不可见 |
| 分诊 | LLM triage 占一次模型调用 | 没有独立 triage |
| 写入确认 | 相同：先草案后确认，由同一编排层执行 | 相同 |
| 上限 | 每轮模型调用总预算含 triage | 同样调用预算，不额外送 triage |

评测同时报告任务成功率、P0 成功率、模型调用次数、token、延迟、禁止工具违规，并逐场景展示失败原因。真实模型对比命令：

```powershell
.\.venv\Scripts\python.exe scripts\run_eval.py all --provider openai --split locked
```

### 真实模型结果（deepseek-chat，2026-12-24；路由与上下文改造后重跑）

| 指标 | 多 Agent（四角色） | 单 Agent（公平对照） | 多 − 单 |
|---|---:|---:|---:|
| 端到端任务成功率 | 100.0%（19/19） | 94.7%（18/19） | +5.3 pp |
| P0 成功率 | 100.0%（13/13） | 92.3%（12/13） | +7.7 pp |
| 平均模型调用次数 | 3.47 | 2.74 | +0.73 |
| 平均 prompt tokens | 6310.9 | 8037.3 | −1726.4 |
| 平均 total tokens | 6592.7 | 8268.2 | −1675.5 |
| 平均延迟 | 2408.8 ms | 2114.1 ms | +294.7 ms |
| 禁止工具调用违规 | 0 | 0 | — |

意图 locked test（106 条，未参与调优）：Macro-F1（六类业务）**0.9825**，Exact-set-match **0.9717**，路由准确率 **0.9806**，106 次模型调用共 86,528 tokens（含 1 次输出解析失败）。

本轮单 Agent 失败的 1 个场景：`return_quality_happy`（先用文字追问订单，用户的“确认”被用作回答，第二轮才生成草案，因此未完成提交）。本轮 `complaint_priority` 通过，多 Agent 19 个均通过。

**必须一起读的口径**：这 19 个端到端场景是**开发集**，用于定位过问题。历史三轮 pilot 的结果是 16/19 vs 17/19、15/19 vs 17/19、17/19 vs 17/19；上一轮（提示词加强后）为 19/19 vs 17/19。上表是代码加入规则前置人工路由、低置信度澄清、上下文预算/交接摘要和孤儿草案恢复后的**又一次完整单次重跑**，不是独立留出集，也不是多次平均；DeepSeek 在 temperature=0 下仍有波动（上一轮单 Agent 17/19，本轮 18/19 也说明了这一点）。完整说明和失败分析见 [docs/REPORT.md](docs/REPORT.md) 与 [docs/EVALUATION.md](docs/EVALUATION.md)。离线规则的 19/19 自检只用于验证管道，仍明确标注为非模型结果。

## 测试

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

当前 52 个测试全部通过，覆盖：

- 退货 7/15 天窗口、非无理由限制、换货限制、跨账号订单隔离；
- 取消/改地址/退货/换货草案 → 确认 → 提交，重复 operation 回放，不同 operation 不重复提交；
- 草案被新草案覆盖、过期、被作废、确认前订单状态被改动；
- 真实 stdio MCP 调用、模型伪造 `trusted_actor_id` 被拒绝、角色工具白名单、内部绑定工具对模型不可见；
- 人工接管暂停 AI → 认领 → 回复 → 结束 → AI 恢复；
- 并发重复确认只写一次、提交成功但 checkpoint 丢失后的恢复；
- “未调用 `prepare_*` 却声称已生成草案”的检测，同一轮一次修复重试；合法澄清不误判；
- 显式转人工规则前置命中时跳过分诊模型调用，且“人工客服电话”类咨询、“不要转人工”否定句不误触发；
- 低置信度主意图带澄清问题时先问清再路由；多意图的 `deferred_intents` 进入下一轮分诊上下文；
- 历史消息按条数/字符预算压缩并保留最新用户消息；角色与分诊都能看到早期摘要；超大工具结果回填前截断；
- 结构化交接把原因与上一角色 `get_orders` 的订单事实传递给下一角色；
- 模型在 `prepare_*` 之后中断时孤儿草案被事务性作废，人工处理结束后可以重新发起申请；
- “声称已创建人工工单但库里没有”的回归：显式转人工/人工服务即使模型漏调工具也会确定性补建工单；工单结束后再次转人工会生成新的 open 工单并出现在坐席台；
- 模型不可用时 fail-closed 创建人工工单；
- FastAPI 登录、聊天、确认、坐席 API、结构化错误码与静态资源；
- 评测集标签完整性、意图评测指标、场景对比评测 smoke。

Playwright 浏览器 smoke 走通了登录 → 取消订单 → 退货 → 转人工 → 坐席回复/结束 → AI 恢复的完整页面流程，截图在 [docs/screenshots](docs/screenshots)。脚本见 [scripts/ui_smoke.py](scripts/ui_smoke.py)。

## 目录结构

```text
orderweave/
  api.py               FastAPI 与静态页面
  orchestrator.py      显式状态机 / 路由 / 预算 / 恢复 / 确认
  model.py             OpenAI 兼容模型适配 + 结构化分诊解析
  offline.py           无 API Key 时的规则演示（不是 LLM）
  prompts.py           分诊与各角色系统提示
  roles.py             角色标签、意图映射、工具白名单
  domain.py            业务规则与单事务幂等操作
  store.py             会话状态 CAS / 消息 / 事件 / 工具审计 / 人工坐席
  context.py           历史双预算压缩摘要、工具结果截断、交接事实摘要
  mcp_gateway.py       stdio MCP 客户端池、参数校验、可信上下文注入
  mcp_servers/         4 个业务域 MCP Server
  evaluation/          意图评测、场景断言、单 vs 多对比与报告
  static/              免构建 HTML/CSS/JS：用户聊天页 + 人工坐席台
  seed.py              演示客户、商品、订单、政策、排障指南
eval/
  taxonomy.yaml        意图体系、易混规则
  intent/              dev.jsonl（153）/ test_locked.jsonl（106）
  scenarios.jsonl      19 个端到端断言场景
  results/             离线自检、真实模型结果（openai）与 pilot1–3 迭代归档
scripts/
  build_eval_data.py   可复现地生成意图评测集
  run_eval.py          评测入口
  render_report.py     从真实运行 JSON 生成 docs/REPORT.md
  ui_smoke.py          Playwright + 本机 Edge 的页面冒烟脚本
tests/                 52 个 pytest 测试
docs/                  架构、评测说明、真实报告与截图
```

## 设计边界与已知限制

- **离线规则不是 LLM**。`offline-rules` 是为了无 Key 时能演示/测试；所有 UI 与报告都标注了这一点。真实模型对比跑完后才有模型结论。
- **演示鉴权**：`123456` 固定验证码 + session id 是本地演示机制，不是生产认证方案。生产需要真实渠道登录/OIDC、会话令牌、RBAC。
- **本地 stdio MCP**：适合单机演示。生产应使用 Streamable HTTP MCP、每请求鉴权、服务发现与多实例；SQLite 需换 PostgreSQL，并为多进程部署加分布式锁/作业队列。
- **不是分布式事务**：MCP 写入与其幂等表在同一 SQLite 事务中解决重复与丢失回包；如果未来接外部 OMS/WMS/支付，需要 outbox/inbox + 业务操作号 + 对账，而不是依赖 LLM 重试。
- **多意图**：triage 会列出全部意图，但同一轮只执行主意图；其余记录在 `state.deferred_intents`，没有并行写入。这避免一个用户句子里多个写操作互相干扰。
- **没有实现真实流式输出**：前端是请求/响应 + 等待人工时的轮询；模型侧是完整的 tool-use loop。HTTP SSE 很容易在现有 `events` 基础上加。
- **没有接真实电商后端**：订单、商品、政策、物流都是本地虚构数据；MCP 服务边界与事务机制是真实的。
- **评测样本仍是小规模人工构造集**：意图 locked test 没有参与调优，但 19 个端到端场景是开发集且已多轮迭代并做过本轮改造后的重跑；本轮差距只来自 1 个场景，不能宣称统计显著或泛化优势。下一步应扩充独立的端到端留出集、做多次重复。locked test 不要用于调参。
