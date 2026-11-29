# 02 支持自然表达和同会话的长期偏好确认

验收日期为 2026-11-30（Asia/Shanghai）。前置工单 01 的五项验收均有实测记录。本次以包含 01 实现的工作区为基线，保留原有工作区改动及 Git 暂存内容。[工单 01 验收记录](order-response-preferences-01.md)

## 测试先行与本地验证

- 开工基线为全量测试 297 项通过，mypy 检查 11 个相关源文件通过。
- 初次定向测试有 4 项按预期失败。旧入口对普通习惯只返回功能提示，固定规则也无法直接保存「以后查单都简短些」。
- 最终定向测试 110 项通过，全量回归 312 项通过，mypy 检查 11 个相关源文件通过。独立加载配置、会话仓储和服务及偏好契约时，未间接加载 Host、意图编排、退款图或 CLI。两种 Git 差异的空白检查通过。

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_preferences.py test/test_order_flow.py test/test_order_id_extraction.py --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs config/limits.py implementations/refund/host.py implementations/refund/intent.py implementations/refund/preference_intent.py implementations/refund/conversations.py model/refund/preference.py model/refund/conversation.py model/refund/flow.py model/refund/intent.py repositories/conversation_repository.py workflows/refund_nodes.py
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
git diff --check
git diff --cached --check
```

## 仓库规范审查

缺号和确认状态改为具名字段，移除基于回复文案的路由。补号待办分别保存本次答复详略和待确认的习惯详略。待办和实际助手回复同事务保存，读取时由会话服务按已验证归属及消息序号取得契约，删除消息时级联删除待办。固定规则可以排除的转述或举例直接处理。已补全相关中文分支和区域注释。

## 工单规格审查

修正独立查单问句影响后续设置、自然确认和带前缀补号未接续、模型候选吞掉查单、截断条件或转述后导致意外保存，以及候选覆盖较晚直接删除的问题。补号后如有不同的本轮要求与习惯，按本轮要求答复并询问是否保存习惯。以上错例均有本地独立复现及定向回归结果。

## 实际 CLI 验收

CLI 使用配置中的 `Qwen/Qwen3-8B` 与独立 Streamable HTTP MCP 进程。模型温度为 0，最大生成 512 token，超时 90 秒，关闭思考输出并使用严格 Schema。识别提示词 SHA-256 为 `67062779e3966d866df07e51100b2450133123005f61e6f172067fe3eae2815b`。仅在隔离联验入口采集模型原始输出。

```powershell
$preferenceConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
.venv/Scripts/python.exe -X utf8 test/verify_preferences_cli.py --natural --config $preferenceConfig --evidence evidence/order-response-preferences-02-cli.json
```

验证进程连接 MySQL 后首先运行 `SELECT VERSION()`，实测 **8.0.46**。使用随机命名的隔离库、独立 MCP 和合成消息验证。

首次完整跑过功能场景时，已核对 28 轮 CLI、四条偏好识别原始输出和 56 条原文及回复。随后切换演练的摘要夹具少写了必填的 `created_at`，插入时返回 MySQL 1136。该次隔离库已删除。已补齐时间戳并复跑。

- 最终复跑退出码为 0。17 个 CLI 会话共 31 轮，演练切换前通过 CLI 与 MySQL 核对 56 条原文及回复。固定和自然长期设置均可跨会话读到，连续两次本轮简短和模型识别的临时要求均保留原有长期值。引用由固定规则排除，无关退款请求的模型结果为 `none`。
- 实际模型的四条原始输出分别识别自然长期设置、单轮简短、阅读习惯及无关退款请求。真实持久化验证了立即确认、拒绝、转问及跨会话隔离。补号端先只问编号，期间回复「是」也只重问编号，取得订单状态后才开始等待保存确认。
- 隔离演练清空各类会话数据及三张检查点表，保留订单和退款业务记录。新会话从未设置开始，可重新设置并查单。独立 MCP 共读取订单 7 次、写入退款 0 次，隔离库最终已删除。逐轮报告同时包含目标库切换记录，已核对其中没有配置凭据。[真实 CLI 逐轮记录](order-response-preferences-02-cli.json)

## 目标开发环境切换

使用开发配置只读连接 `order_demo`，第一条语句 `SELECT VERSION()` 实测 **8.0.46**。查询对应表行数及 `information_schema.REFERENTIAL_CONSTRAINTS`，用提交、消息及退款记录的连接查询核对引用关系。库内有 6 个会话、14 条消息、0 条摘要、0 条消费者偏好，以及 52 条检查点、72 条检查点通道数据和 234 条检查点写入。

```sql
SELECT VERSION();
SELECT d.status, COUNT(*), COUNT(m.sequence), COUNT(r.refund_id)
FROM refund_dispatches d
LEFT JOIN conversation_messages m
  ON (m.session_id, m.sequence) = (d.session_id, d.source_message_sequence)
LEFT JOIN refunds r ON r.idempotency_key = d.idempotency_key
GROUP BY d.status;
SELECT DELETE_RULE FROM information_schema.REFERENTIAL_CONSTRAINTS
WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'fk_dispatch_message';
```

一笔 `succeeded` 模拟退款提交通过 `fk_dispatch_message` 引用一条旧消费者授权原文，并关联一笔模拟退款。该外键限制删除。经用户明确授权，按现有演示重置入口清理目标库的模拟退款业务数据。

切换前确认目标配置指向 `order_demo`，核对现行表结构、目标回环 MCP 端口无监听、MySQL 中可见的其他目标库连接为零、`pending` 或 `unconfirmed` 退款提交为零。重新连接目标库后，第一条语句仍为 `SELECT VERSION()`，实测 MySQL 8.0.46。

```powershell
.venv/Scripts/python.exe -X utf8 manage.py --config $preferenceConfig init
.venv/Scripts/python.exe -X utf8 manage.py --config $preferenceConfig reset
```

两条命令均以退出码 0 完成。`init` 补齐新版偏好待办表，`reset` 按既有事务清理并重建该演示库的种子业务数据。

- 重置后，会话、消息、摘要、消费者偏好、偏好待办及三张检查点表的行数均为零。演示业务剩 5 笔种子订单、1 笔种子模拟退款、0 笔退款提交。目标库现有政策目录记录逐行核对一致。
- 用临时配置保留目标库与真实模型，指向独立本地 MCP。旧会话使用 `--history` 返回退出码 2 和「会话不可用」。新会话首次查看长期偏好显示「当前没有已保存的长期偏好。」，随后从 CLI 保存「简短」，查单紧凑显示支付、发货、模拟退款状态及实付金额。MySQL 核对当前偏好为 `brief`，重开会话读取到 6 条原文及回复和新检查点，退款提交仍为零。

```powershell
.venv/Scripts/python.exe -X utf8 test/launch_with_config.py cli $preferenceSmokeConfig --session $oldSession --history
.venv/Scripts/python.exe -X utf8 test/launch_with_config.py cli $preferenceSmokeConfig --message "查看我的长期偏好"
.venv/Scripts/python.exe -X utf8 test/launch_with_config.py cli $preferenceSmokeConfig --session $newSession --message "以后查单都简短些"
.venv/Scripts/python.exe -X utf8 test/launch_with_config.py cli $preferenceSmokeConfig --session $newSession --message "查一下 DEMO-1001"
.venv/Scripts/python.exe -X utf8 test/launch_with_config.py cli $preferenceSmokeConfig --session $newSession --history
```
