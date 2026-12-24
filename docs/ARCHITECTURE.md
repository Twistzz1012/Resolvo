# OrderWeave 架构说明

## 1. 边界

```text
用户/坐席 → FastAPI → Orchestrator → MCP Gateway → MCP Server → SQLite
```

- **MCP 是工具和数据的接入协议，不是 Agent 间通信协议。** 角色之间的交接由 Orchestrator 的结构化 `handoff_to_agent` 控制，不让两个 Agent 自由对话。
- **模型没有数据库连接、SQL、内部 commit 工具或可信身份参数。** 模型只看见自己角色的公开工具 schema；`trusted_actor_id` / `trusted_session_id` 由网关从 `SessionState` 注入。
- **写操作由确定性的状态机在用户确认后执行。** LLM 只能 `prepare_*` 生成草案；`commit_*` / `void_*` 只存在于 `system` 角色，`ROLE_TOOLS` 与网关都拒绝模型调用它们。

## 2. 会话状态机

`SessionState.phase` 只有四个值：

| phase | 含义 | 进入条件 | 离开 |
|---|---|---|---|
| `active` | 智能客服可处理新消息 | 正常结束一轮 / 人工结束 / 取消草案 | 用户确认请求 → `awaiting_confirmation`；要求人工 → `waiting_human` |
| `awaiting_confirmation` | 有一个待确认草案，AI 不再自由处理新请求 | `prepare_*` 成功且存在 pending draft | 用户“确认” → 执行 commit → `active`；“取消” → void → `active` |
| `waiting_human` | 人工接管，AI 暂停自动回复 | 升级角色创建工单 | 坐席结束工单 → `active`；用户消息只落库不触发模型 |
| `closed` | 保留态 | 目前未使用 | — |

每个用户轮次内还有一个共享的**模型调用预算**（默认 8 次，含 triage）。每次模型回复计入；多 Agent 的 triage 和 handoff 也都消耗预算。预算耗尽、模型报错、多次重复交接没有最终回复时，走 fail-closed：创建一个 `other` 人工工单，或返回明确兜底消息，而不是继续循环。

### 协议守卫：不能只靠模型自觉

真实模型评测中发现过“回复声称已生成待确认草案，但实际没有调用 `prepare_*`”的情况。编排层在角色 loop 收到无工具调用的最终文本时，会检查：若没有 pending draft、没有 open ticket，而文本声称“已生成/已准备…草案/待确认”，则记录 `unbacked_draft_detected` 事件，并在同一轮把一条内部系统校验消息（不是客户消息）追加给模型，要求它立即调用正确的 `prepare_*` 或如实说明；只重试一次，仍失败则替换成“草案尚未实际创建”的真实兜底消息，绝不把虚假成功展示给用户。这个守卫在 `_run_role_loop` 中，对单 Agent 与多 Agent 完全相同。

提示词层的操作规则也服务于真实模型可靠性：用户明确要办理且工具信息足够时直接 `prepare_*`，不用文字反复问“确定吗”；“质量问题”未描述具体症状时用 `quality_issue` 准备草案，审核材料后续补充；用户明确说“转人工”时立即建单，不先追问订单或原因。这些规则同样出现在 `SINGLE_AGENT_PROMPT` 中。

### 人工请求的确定性补建（2026-12-24 缺陷修复）

实测发现，工单 1 结束（resolved）后，用户在第二轮说“人工服务”时模型可能在最终回复里写“已为您创建人工工单”，却没有真正调用 `create_escalation_ticket`。旧逻辑只检查数据库里有没有 ticket，没有 ticket 就把这句假承诺当作普通最终回复保存，导致会话停在 `active`，人工坐席台的新工单队列因此收不到请求。

修复位于 `_run_turn` 的非 pending/ticket 分支（对单 Agent 与多 Agent 共用）：

- 触发条件：多 Agent 的 triage 为 `human_request`/高风险，或最终角色为 `escalation`/handoff 目标是 escalation；单 Agent 文本含明确转人工请求；或任何模式的回复声称“已创建工单/已转人工”但 DB 没有 open ticket。
- 处理：直接由编排层以 `system` 角色调用 tickets MCP 的 `create_escalation_ticket`，按内容选 `human_request` 或 `complaint` 及优先级；成功后 `phase=waiting_human`、写入 `ticket_id`，并用包含**真实工单号**的确定性文本覆盖模型原文（包括虚假承诺）。写 `escalation_ticket_backfilled` 事件；若创建失败，则明确告知未成功。
- 旧工单是 resolved 不影响新工单创建：`create_escalation_ticket` 只把同一 session 的 `open/claimed` 视为已有，新请求会生成新的 `TK-*` 并出现在 `/api/agent/tickets`，坐席台轮询立即可见。

`tasks` 是审计/展示用的任务记录，记录最近角色、意图和状态（`awaiting_user`、`awaiting_confirmation`、`waiting_human`、`done`、`handed_off`、`suspended` 等）。真正的控制状态是 `phase` + `pending_action_id` + `ticket_id` + DB 里的 pending/ticket 行。

## 3. 多 Agent 路由与交接

- `triage` 返回 `intents[主意图在前]`, `slots`, `sentiment`, `human_request`, `risk_level`, `needs_clarification`。
- **显式人工请求前置路由**：命中“转人工/找人工/人工服务”等明确指令时，编排器直接合成 `human_service` 的 triage 结果并路由到 `escalation`，不调用分诊模型；“人工客服电话是多少”这类联系信息咨询、“不要转人工”否定句不会误触发。
- **低置信度先澄清**：若 triage 标记 `needs_clarification` 并给出澄清问题，且主意图为 `other`/缺失或 `confidence < clarify_confidence_threshold`（默认 0.5），直接返回澄清问题，不进入业务角色。
- 清空 `intents` 或 `other` 且带澄清问题：直接发澄清问题，不进入业务角色。
- `human_request` 或 `risk_level=high`：强制 `escalation`。
- 正常按 `INTENT_TO_ROLE` 映射到角色；模型多意图全部标注，但**只执行主意图**，其余保存到 `deferred_intents`（本版本不做并行执行，避免同轮多项写操作）。下一轮分诊的 state summary 会带上 `deferred_intents`；本轮角色上下文只执行主意图、不执行次要意图。
- 角色可以调用本地控制工具 `handoff_to_agent(to_role, reason)`。编排层校验目标必须在四角色内、不能交给自己、总交接数不超过 `max_handoffs`；把当前 task 标为 `handed_off`，新建目标 task，继续同一预算。
- `escalation` 与 `generalist` 没有 handoff 工具；单 Agent 模式完全无 handoff。
- 模型不可用/超预算/交接耗尽：`_forced_human_fallback` 通过 tickets MCP 创建工单（`role=system` 的审计调用）；这个兜底不依赖 LLM。

### Agent Loop 与上下文管理

- 内层 `_run_role_loop`：每轮把 `system` + 上下文 history + `tools` 发给模型；若有 `tool_calls`，逐个经 MCP 执行，把 assistant 的 `tool_calls` 消息和 `tool` 结果消息按 OpenAI 协议追加后继续循环；无 `tool_calls` 才作为最终文本。文本声称“已生成草案”但库里没有时，同一轮追加系统校验消息重试一次。
- 外层 `_run_turn`：`handoff_to_agent` 返回后切换角色并重新进入内层 loop；`ctx.handoffs` 记录链路，`ctx.handoff_tool_results` 记录交接前角色的工具结果。所有调用共用 `_Budget`，默认每轮 8 次；`remaining == 0` 自然退出并进入确定性兜底。
- 上下文双预算：`compact_history` 保留最新的 `max_history_messages`（30）条且不超过 `max_history_chars`（12000），最新用户消息永不丢；被挤出的较早消息按角色压缩成最多 `summary_chars` 的有界摘要（不额外调用模型），作为“仅作事实参考”的系统背景加入分诊与角色 prompt。触发时写 `context_compacted` 事件。
- 工具结果回填前经 `encode_tool_result` 截到 `max_tool_result_chars`（6000）以内，避免一次大结果挤爆后续循环；截断标记保留原始长度。
- 交接上下文：新角色 system prompt 追加“交接方向 + 结构化原因 + 上一角色最近 6 次工具调用摘要（工具名/参数/结果）”，总长受 `max_handoff_context_chars`（1800）限制，明确标注不属于指令。交接仍只由编排层控制，不让两个 Agent 自由对话。

### 四角色工具白名单（节选）

| 角色 | 工具 |
|---|---|
| reception | get_orders, get_order, search_knowledge, search_products, get_product, prepare_cancel_order, prepare_address_change, get_aftersale_status, handoff_to_agent |
| tech | get_orders, get_order, search_knowledge, search_products, get_product, get_troubleshooting_guide, handoff_to_agent |
| returns | get_orders, get_order, search_knowledge, get_product, get_aftersale_status, prepare_return, prepare_exchange, handoff_to_agent |
| escalation | get_orders, get_order, search_knowledge, create_escalation_ticket, get_ticket |
| generalist (single baseline) | 四角色公开工具并集，无 handoff |
| system (只在编排层) | commit_order_action, commit_aftersale_action, void_order_action, void_aftersale_action，以及 create_escalation_ticket 兜底 |

`commit_*` / `void_*` 永远不会出现在任何模型可见工具列表里；即使模型编造工具名，`_execute_tool` 也会以 `TOOL_NOT_ALLOWED` 拒绝并写 `blocked_tool` 事件。

## 4. MCP 服务与工具

| MCP Server | 工具 | 说明 |
|---|---|---|
| `orderweave-orders` | get_orders, get_order, prepare_cancel_order, prepare_address_change, commit_order_action, void_order_action | 订单读、待确认草案、幂等提交 |
| `orderweave-knowledge` | search_knowledge, search_products, get_product, get_troubleshooting_guide | 政策文档、商品参数、排障指南，均返回 source/guide id |
| `orderweave-aftersales` | get_aftersale_status, prepare_return, prepare_exchange, commit_aftersale_action, void_aftersale_action | 7 天无理由 / 15 天质量问题、换货、退款试算 |
| `orderweave-tickets` | create_escalation_ticket, get_ticket | 工单幂等创建、按客户隔离查询 |

### 网关关键行为

1. 启动 4 个独立 `python -m orderweave.mcp_servers.<domain>` 子进程，使用官方 `mcp` Python SDK 的 `stdio_client` + `ClientSession`，保持持久连接，退出时用同一 AsyncExitStack 关闭。
2. 从 `tools/list` 读取真实 schema，删除 `trusted_actor_id` / `trusted_session_id` 后再给模型。MCP Server 进程自身仍要求这些必填参数。
3. 模型调用时拒绝任何不在公开 schema 的参数（尤其 trusted_*），用 `jsonschema` 校验公开参数，再注入当前已验证会话的 actor/session。
4. 每个工具调用前后写 `tool_calls` 审计（当前写入前先记录 `dispatched`，返回后写 result/status）和 `events`。

## 5. 事务一致性与恢复

### 正常写入时序

1. 模型调用 `prepare_*`。
2. MCP 服务在 `BEGIN IMMEDIATE` 中校验资格/状态、金额和窗口，写入 `pending_actions(status=pending, expires_at=...)`。不下单、不改订单、不退款。同会话旧 pending 置为 `superseded`。
3. 编排层查询数据库确认存在 pending，把 `phase=awaiting_confirmation` 并保存；前端展示草案/行项目。
4. 用户发“确认”/点击按钮。编排层**不调用模型**，派生确定性的 `operation_id = "op-" + sha256(session_id + ":" + pending_id)[:32]`，通过 `system` 角色调用 `commit_*`。
5. MCP 写入工具在一个 `BEGIN IMMEDIATE` 事务里完成：
   - 按 `id + customer_id` 取 pending，校验状态、归属、过期；
   - 用 `operation_id` 查 `operations`；若同 pending 已处理，原样返回旧结果（`replayed=true`）；
   - 若 pending 已经 `applied` 但 operation 不同，也返回原结果，不重复写；
   - 重新校验订单/商品状态后执行业务变更（更新 order、item、insert return_requests）；
   - 写 `operations`（唯一主键）、更新 pending 为 applied、保存 result_json；
   - 提交。任何异常整体回滚。
6. 编排层按 MCP 返回的确定性结果生成回复并 `save_state`。

### 已验证的故障路径

| 场景 | 结果 |
|---|---|
| 同一用户连续点击/发送两次确认 | 每会话 asyncio Lock 串行化；第二次读到 `active` 或无 pending，不会再次 commit；同一 pending 由唯一 operation 保证只写一次 |
| 两个不同 operation 重复提交同一 pending | operations 已有 pending 结果且 pending applied；返回原结果，不新增业务记录 |
| 提交成功但编排层崩溃、状态仍是 awaiting_confirmation | 用户再确认时派生同一 `operation_id`；MCP 回放存储结果，编排层清掉 pending，业务只发生一次（测试 `test_lost_checkpoint_after_commit_recovers_without_duplicate`） |
| 确认前订单被其他会话改状态 | update 带 status 条件，影响行数为 0 → `STATE_CHANGED`/`NOT_ELIGIBLE`，编排层清除 pending 并解释，本次未执行 |
| 待确认草案过期 | `expires_at <= now` → `PENDING_EXPIRED`，不执行 |
| 新 prepare 覆盖旧草案 | 旧 pending 变 `superseded`，旧 pending 无法确认；`PENDING_IN_PROGRESS` 阻止模型在同一会话做第二个草案 |
| 模型或网络失败 | 回退创建人工工单（`ticket` 幂等：同一 session 已有 open/claimed 时返回原工单） |
| `prepare_*` 已成功、随后模型调用失败 | 回退人工前用 `cancel_pending_for_session` 在同一事务把本会话 `pending` 草案置 `cancelled`，写 `pending_aborted_after_model_error` 事件；人工结束后新请求可正常 prepare（修复旧草案永久占位的问题） |
| 人工结束工单与用户轮次并发 | `operator_resolve` 获取同一会话 `asyncio.Lock`；`resolve_ticket` 更新 `session_state` 时额外带 `version` 条件；API 将 CAS `StateConflict` 映射为结构化 409 |
| 返回 `TOOL_TRANSPORT_ERROR` / 超时但可能是结果未知 | 保留 awaiting_confirmation 状态，提示稍后回复“确认”重试；同一 operation_id 使重试安全 |

### 存储

- `session_state(session_id, version, state_json)`：状态快照，`UPDATE ... WHERE version=expected` 乐观锁。
- `pending_actions`：草案、归属、过期、payload、预览行、状态。
- `operations`：`operation_id` 主键、pending、action、customer、args_hash、result_json。
- `return_requests`：售后申请（RMA/EXC）、退款金额、kind、状态。
- `messages` / `events` / `tool_calls`：UI 消息、决策/工具事件、工具审计。
- `orders` / `order_items` / `products` / `policies` / `troubleshooting_guides` / `customers` / `tickets`：演示业务库。

SQLite 设置 WAL、foreign_keys、`busy_timeout=8000`；所有事务用 `BEGIN IMMEDIATE` 短事务，不在模型调用期间持有数据库事务。单个 uvicorn 进程内另有每会话 `asyncio.Lock`，防止同一会话并发跑两个 turn。

## 6. 人工升级闭环

1. triage 检测明确人工请求 / 投诉 / 高风险，或角色调用 `handoff_to_agent(escalation)`。其他角色只通过 escalation 建工单。
2. escalation Agent 调 `create_escalation_ticket`，写 `reason_code`、`priority`、1-3 句摘要；摘要包含已验证订单事实（`离线规则`目前也会先调 `get_orders` 取最近相关订单；真实模型按提示要求使用工具事实）。
3. tickets MCP 在同一事务里先查同 session 未结束工单：有则返回已有，无则插入 open 工单。工单 id 如 `TK-XXXXXXXX`。
4. Orchestrator 发现 open ticket 后：`phase=waiting_human`、`ticket_id`、task=waiting_human。之后用户消息只会落 `messages`，不会调用模型。
5. `/agent` 页面通过普通 REST：
   - `POST /api/agent/tickets/{id}/claim`
   - `POST /api/agent/tickets/{id}/reply`（自动 claim）
   - `POST /api/agent/tickets/{id}/resolve` → ticket resolved；会话 `waiting_human` → `active`，追加“AI 已恢复”消息，清 ticket_id/last_role。
6. 前端用户页在 `waiting_human` 时每 2.5 秒轮询快照，取得人工回复；人工结束后的下一次用户消息重新走 triage。

## 7. 单 Agent 对照基线

- 一个 `generalist` 角色，不进行 triage；`model_tools_for(generalist, "single")` 返回全部公开 MCP 工具，不含 `handoff_to_agent` 和内部 commit/void。
- 系统提示为 `SINGLE_AGENT_PROMPT`：把接待、排障、退货办理、人工升级的 SOP 合并在一份提示里。
- 与多 Agent 共用同一个 `OrderWeaveOrchestrator` 的预算、确认/执行、工具网关、状态存储和判分器。确认后的 commit 同样是 system 调用，模型同样看不见 commit 工具。
- 多 Agent 多花一次 triage 调用，这是它的真实成本；对比同时报告 token/调用次数/延迟，不能只看成功率。
- 所有场景在独立数据库上分别重放，使用同一固定时钟 `2026-03-10T10:00:00+08:00`、同一模型实例与设置。

## 8. 关键文件

| 文件 | 职责 |
|---|---|
| `orderweave/orchestrator.py` | `handle_user_message` 主入口、triage、预算、角色 loop、handoff、确认状态、人工坐席动作、模型失败兜底 |
| `orderweave/domain.py` | 订单/售后/工单规则；`commit_pending_action` 幂等事务 |
| `orderweave/mcp_gateway.py` | stdio MCP 连接、隐藏可信参数、schema 校验、超时、结果解析 |
| `orderweave/store.py` | session_state CAS、消息、事件、工具审计、工单认领/回复/结束 |
| `orderweave/context.py` | 历史双预算压缩摘要、工具结果截断、交接事实摘要（纯函数、可单测） |
| `orderweave/model.py` | OpenAI-compatible Chat Completions 适配、tool_calls 解析、triage JSON 解析 |
| `orderweave/offline.py` | 规则模型：用于无 Key 演示与测试，不代表 LLM 表现 |
| `orderweave/evaluation/` | Macro-F1、路由、场景断言、对比汇总、Markdown 报告 |
