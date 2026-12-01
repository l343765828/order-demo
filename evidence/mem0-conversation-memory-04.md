# 工单 04 已生效偏好生命周期验收

验收日期 2026-12-01（Asia/Shanghai）。工单 02 的明确长期请求和工单 03 的同会话确认已在实际 CLI 通过。本工单开工时全量回归 294 项通过，没有已有失败。首次增加生命周期测试时，原存储接口不能接收授权顺序，测试按预期失败。[工单 02 验收](mem0-conversation-memory-02.md) · [工单 03 验收](mem0-conversation-memory-03.md)

## 数据职责

Mem0 的独立生效集合保存本人唯一的当前值、已生效授权顺序和最近受理的授权顺序。删除保存无当前值的标记。最近受理的请求即便提取或发布失败，也会阻止更早的任务发布。MySQL 提供已保存用户原文的时间和跨进程消费者命名锁。业务回复发出后才登记授权和提取候选。

## 隔离复测命令

```powershell
.venv/Scripts/python.exe -m pip check
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_order_preference_activation.py test/test_order_flow.py test/test_order_id_extraction.py test/test_preferences.py test/test_refund_submission.py --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs cli.py config/__init__.py config/limits.py implementations/orders/reply.py implementations/refund/conversations.py implementations/refund/host.py implementations/refund/intent.py implementations/refund/investigation.py implementations/refund/execution.py implementations/refund/order_preferences.py implementations/refund/order_preference_prompts.py implementations/refund/mem0_order_preferences.py interfaces/refund/order_preference.py model/orders/query.py model/orders/presentation.py model/refund/flow.py model/refund/intent.py model/refund/order_preference.py repositories/conversation_repository.py utils/mem0_client.py workflows/refund.py workflows/refund_nodes.py
$preferenceConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
.venv/Scripts/python.exe -B -u -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --lifecycle --evidence evidence/mem0-conversation-memory-04-cli.json
.venv/Scripts/python.exe -B -u -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --configured --evidence evidence/mem0-conversation-memory-04-configured-cli.json
.venv/Scripts/python.exe -B -u -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --evidence evidence/mem0-conversation-memory-04-direct-regression.json
```

隔离验收连接 MySQL 后执行的第一条语句为 `SELECT VERSION()`，实测 MySQL **8.0.46**。使用 Qwen/Qwen3-14B、BAAI/bge-m3、Mem0 OSS 2.2.1 和 Milvus 3.0.2。所有输入均为合成消费者、隔离订单和独立会话。Milvus 强一致读回验证跨进程的当前状态。

最终源码隔离生命周期联验 25 轮 CLI、23 项断言全部通过。以实际运行配置进入 CLI 的联验为 9 轮、8 项断言，明确长期请求和同会话确认均生效，带指代的明确请求也成功保存。两次隔离数据库与集合均已释放。本地定向 127 项、全量 295 项及 23 个文件的 mypy 检查通过。`pip check` 显示依赖一致。[生命周期结果](mem0-conversation-memory-04-cli.json) · [正常配置结果](mem0-conversation-memory-04-configured-cli.json)

04 初次直接授权联验复现了紧接确认问题时，新的指代请求无法通过独立授权核对。按已验证的指代契约将授权范围核对限定在消费者本轮及相关的先前原话，修复后用发布源码完整重跑直接授权路径，34 轮 CLI、43 项断言通过，隔离库和集合均已释放。[直接授权回归](mem0-conversation-memory-04-direct-regression.json)

- 在存在真实候选但核对未完成时，查看只显示此前的当前值。另一消费者查看显示未设置，删除操作也不会影响本人的值。更新后的权威值跨会话和进程立即可见。
- 重放同一发布事件，或让较早提取在更正、删除后才完成，结果仍保持唯一。较新请求保存失败后，较早任务同样无法发布。打开旧会话以及存在旧摘要的恢复场景均未重新触发提取。
- 发布前故障保留原值，后续重试成功。实际向量写入后历史回执失败时，从 Mem0 权威记录读回并核对发布顺序。删除后查单用默认顺序，新的授权可再次生效。

## 仓库规范审查

规范审查检查了新增模块和配置能独立加载。将启动事件加入现有枚举，将 Mem0 元数据改为具名模型，补齐中文分支注释，并将同一消费者的加锁要求收敛到一个入口。用于核对原文入库时间的 SQL 已纳入版本控制。

## 工单规格审查

规格审查检查了过期删除回执、自然删除措辞、较新请求与较早任务交错，以及权威写入后丢失回执。过期删除会报告已有更新操作，较新的授权在提取之前登记，有效值仍以已核验的持久化结果为准。读取历史和已有摘要不会触发偏好提取。

已有 `manage.py reset` 的事务范围为 MySQL。把新的 Mem0 集合清理合并到通用重置需要另行确定跨后端的失败恢复规则。本次切换的清理范围为指定开发库里的旧会话、消息、摘要、详略设置和检查点。

## 开发环境切换

2026-12-01，隔离验收通过后连接已确认的开发库 `order_demo`，首条语句 `SELECT VERSION()` 返回 **8.0.46**。确认目标 MCP 未监听、目标库没有其他连接及退款提交记录，并在 Milvus 检查本次专用集合尚未存在。

在一个 MySQL 事务中核对旧 `response_detail` 记录，然后按下列顺序清理。事务内回查旧表均为零，原有 5 笔订单与 1 笔种子模拟退款数量一致。

```sql
DELETE FROM checkpoint_writes;
DELETE FROM checkpoint_blobs;
DELETE FROM checkpoints;
DELETE FROM conversation_summaries;
DELETE FROM conversation_preference_follow_ups;
DELETE FROM conversation_messages;
DELETE FROM conversation_sessions;
DELETE FROM consumer_preferences WHERE preference_key = 'response_detail';
```

发布配置及目标开发配置共享 `order_preference_collection_prefix=order_demo_order_response_v1`，目标开发模型从旧 8B 配置切换为已验收的 `Qwen/Qwen3-14B`。在实际本地 MCP 上用下列入口验证旧会话不可访问、新会话查看无偏好、查单按默认顺序完整展示。切换后强一致读回确认两个专用集合均为空。

```powershell
.venv/Scripts/python.exe -B -X utf8 -m cli --session <原会话> --history
.venv/Scripts/python.exe -B -X utf8 -m cli --message '查看我的查单顺序偏好。'
.venv/Scripts/python.exe -B -X utf8 -m cli --message '查一下 DEMO-1001'
```

旧会话返回退出码 2。新会话查看和查单返回退出码 0。查单记录了偏好召回事件和全部五项业务事实。[切换前后行数与实际答复](mem0-conversation-memory-04-cutover.json)
