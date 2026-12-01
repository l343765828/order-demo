# 01 下线订单状态答复详略

验收日期为 2026-11-30（Asia/Shanghai）。[施工工单](../.scratch/mem0-conversation-memory/issues/01-retire-order-response-detail.md)标记为 `ready-for-agent`，没有前置工单。原详略功能已按旧规格验收，本次沿用原查单、会话及资格补号场景。[原详略验收记录](order-response-preferences-02.md)

## 测试基线与本地回归

- 开工时全量测试 312 项通过，mypy 检查 5 个源文件通过。原有暂存内容与工作区改动已单独核对。
- 先加入两个 Host 入口用例。旧代码把附带详略要求的查单排成分行格式，并为旧偏好命令返回操作回执，两个用例均按预期失败。
- 审查复现了补号和混合办理附政策依据的路由问题。保留旧措辞中的独立业务内容并修正状态补号后，定向测试 85 项、全量回归 287 项通过。退役了旧详略执行路径的专属测试。mypy 检查 17 个源文件通过。配置、流程数据契约、会话适配器及会话和偏好仓储分别在独立进程中加载，未加载业务编排、工作流或 CLI。

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_preferences.py -k retired_detail --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_preferences.py test/test_order_flow.py test/test_order_id_extraction.py --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs cli.py config/limits.py implementations/orders/reply.py implementations/refund/conversations.py implementations/refund/host.py implementations/refund/intent.py implementations/refund/intent_prompt.py implementations/refund/preference_intent.py implementations/refund/preferences.py model/refund/conversation.py model/refund/flow.py model/refund/intent.py model/refund/preference.py model/refund/status.py repositories/conversation_repository.py workflows/refund.py workflows/refund_nodes.py
git diff --check
git diff --cached --check
```

## 实际 CLI 与会话验证

会话联验使用开发配置，连接 MySQL 后首先执行 `SELECT VERSION()`，实测 **8.0.46**。隔离库中的会话归属、会话锁竞争和释放、连接丢弃、消息事务回滚、Host 中断后仍保留用户消息均通过，隔离库已清除。

首次 CLI 隔离验收使用开发配置的 `Qwen/Qwen3-8B`，其意图接口返回 HTTP 400。使用同一输入和结构化契约复测，改动前和本次提示词均收到 HTTP 400。仓库运行配置指定的 `Qwen/Qwen3-14B` 对改动前后的同一输入均正常返回订单状态查询、`DEMO-1001` 和本轮原文依据。后续只在临时隔离配置中组合开发 MySQL 配置与仓库 Qwen 配置。

14B 首次联验中，消费者在刚查完 `DEMO-1001` 后只说「能退吗？」，模型从历史摘取了编号。基线和本次提示词在相同历史、同一输入上都返回 `order_id=DEMO-1001`、`order_id_status=extracted`、`order_id_evidence=能退吗？`。这是已有订单号来源偏差。最终联验在会话尚无订单号时发起资格咨询，验证追问、自然补号及随后正常查单。

```powershell
$preferenceConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
.venv/Scripts/python.exe -X utf8 test/verify_conversation_mysql.py --config $preferenceConfig
.venv/Scripts/python.exe -X utf8 cli.py --help
.venv/Scripts/python.exe -X utf8 test/verify_preferences_cli.py --config $retireDetailConfig --evidence evidence/mem0-conversation-memory-01-cli.json
```

`$retireDetailConfig` 为工作区外临时 JSON，内容来自开发配置，`qwen` 配置块取自仓库运行配置。联验脚本为实际进程生成随机库名和临时 MCP 读凭据。外层临时配置与联验隔离资源在退出时释放。意图提示词的文件 SHA-256 为 `23ca6b90bc2b5a026d225a134dc57abd1e656306d3d803656d491b184116e444`。

最终联验退出码为 0。16 轮 CLI 覆盖默认五项事实、单次和长期旧指令、旧保存值、历史确认、旧 checkpoint、状态补号和退款资格补号。通过 `--history` 核对 36 条原文和实际答复，历史读取未推进 checkpoint。采集的 10 条模型响应均通过结构化契约验证，MCP 读取订单 8 次，退款写入 0 次。旧详略记录、旧待办和业务记录与隔离夹具快照一致，隔离库已删除。[逐轮 CLI 记录](mem0-conversation-memory-01-cli.json)

## 仓库规范审查

移除会话和仓储中无调用方的旧确认待办读写，保留历史表和重置机制。验收捕获事件统一使用具名枚举。会话长度限制先于旧分句处理。通过隔离启动器采集提示词对应的真实模型输出。

## 工单规格审查

保留同一句业务原文中的独立退款办理与政策依据请求，补号分支继续使用实际等待的业务目标。普通查单和附有旧详略措辞的查单使用同一状态补号逻辑。注入转问失败后，下一轮「是」按新一轮意图处理。定向和全量回归均覆盖修正后的业务入口。

本次仅验收旧详略下线。开发库的旧记录清理按后续正式切换的约定执行。
