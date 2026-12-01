# 工单 03 同会话确认验收

2026-12-01（Asia/Shanghai）。工单 02 的六项验收均已记录为通过。变更前工作区的全量回归为 293 项通过，基线类型检查覆盖 5 个相关文件，无已有失败。[工单 02 验收记录](mem0-conversation-memory-02.md)

## 测试先行

现有 Host 入口用例先复现独立习惯只返回普通业务提示、没有具体确认问题。接入后同会话肯定答复获得已生效偏好，另一会话按该顺序查单。同一入口也核对拒绝、改问、跨会话肯定和带附加条件的肯定不启动提取。补号用例先复现另起查单误恢复旧偏好问题，再验证原业务和偏好待办分别接续。

## 提示词对照

首轮增加包含完整条件和位置的对照示例，第二轮明确区分「习惯已表达清楚」与「已经同意长期沿用」。两项改动都未纠正完整习惯被误判为待澄清。第三轮让模型分别摘录条件和位置的原话，程序检查两个片段能否在本人习惯中回查。完整习惯、缺条件、缺位置、补充澄清及同轮查单五组对照符合预期。

补号对照中，短改查「改查 DEMO-1001 的状态。」仍被误判为补号。第四轮纠正短改查，却把礼貌和纯编号补号识别为新请求。第五轮保留两种补号并纠正较长的改查和换单表达，原短改查仍失败。第六轮将非确定性补号的语义任务限制为本轮原话和一个布尔判断，13 项真实模型探针全部通过。已有编号格式能确定补号时由程序直接处理。

扩大的真实 CLI 回归发现，将直接授权和会话习惯合并识别会误提取临时要求并破坏混合、指代场景。恢复了工单 02 已验收的直接授权识别和核对提示词、契约及输入，原话识别通过的直接请求沿用原入口。新识别处理会话习惯和紧邻确认，授权处理仍以程序核对的来源为准。模型调用使用实际 Qwen、温度 0、512 个输出 token、禁用思考模式及严格 JSON Schema。[提示词对照实测](mem0-conversation-memory-03-prompt.json)

## 真实 CLI

隔离联验使用 `Qwen/Qwen3-14B`、`BAAI/bge-m3`、Mem0 OSS 2.2.1、Milvus 3.0.2，以及连接后的首条语句 `SELECT VERSION()` 确认的 MySQL 8.0.46。候选和生效集合使用强一致读取。每轮使用合成输入、独立会话、独立进程和隔离订单，退出时核对隔离数据库及集合已释放。

固定源码联验的 29 轮 CLI、28 项具名断言全部通过，退出码为 0。[CLI 原始结果](mem0-conversation-memory-03-cli.json)

- 未说明发货条件或展示位置时先问清范围。明确习惯或补充完整条件后，确认问题包含「未发货」和「订单号后第一项展示发货状态」。这两步均无提取及新增生效记录。
- 当轮含查单时先显示真实订单答复。状态查询及退款资格咨询缺号时先问编号，按各自规则补号后再提出偏好问题。资格答复保留资格原值和「本轮仅解释资格」。
- 程序在会话锁内查验会话归属、紧邻助手原文与相应确认待办。已完成答复后提交 `assistant` 确认问题和 `user` 的「是」，没有附带前面的习惯、澄清或业务答复。原生提取返回保留适用条件和位置的候选。语义核对和权威存储均通过。
- 同会话拒绝、另起查单、带跨境限定的答复、跨会话或没有有效待办时单说「是」均没有触发提取或增加生效记录。另起会话查到未发货订单后，原值「未发货」紧接订单号，已发货保持默认顺序。

## 审查

### Standards

双轴审查中的规范审查要求为持久化待办使用具名的完整行模型，并补齐分支区域和条件注释。已按该要求修改。隔离导入检查确认会话适配器和仓库独立加载时不会加载 Host、订单偏好编排、LangGraph 工作流或 CLI。对来自程序生成确认问题的受控范围直接采用程序结论，候选的非结构化语义仍由模型核对。

### Spec

规格审查实际复现了例外被忽略、短答被截成肯定，以及另起查单恢复此前待办。程序核对整条答复、消息角色及阶段。业务补号与新查询从各自的实际测试入口复测。工单的启用条件沿用 02、03 和 04 全部通过后一起启用。

## 复测命令

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_order_flow.py test/test_order_preference_activation.py test/test_refund_submission.py test/test_preferences.py test/test_order_id_extraction.py --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs cli.py config/limits.py implementations/orders/reply.py implementations/refund/conversations.py implementations/refund/host.py implementations/refund/intent.py implementations/refund/investigation.py implementations/refund/execution.py implementations/refund/order_preferences.py implementations/refund/order_preference_prompts.py implementations/refund/mem0_order_preferences.py interfaces/refund/order_preference.py model/orders/query.py model/orders/presentation.py model/refund/flow.py model/refund/intent.py model/refund/order_preference.py repositories/conversation_repository.py utils/mem0_client.py workflows/refund.py workflows/refund_nodes.py
$preferenceConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
& $orderPreferencePython -B -u -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --confirmation --evidence evidence/mem0-conversation-memory-03-cli.json
& $orderPreferencePython -B -u -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --evidence evidence/mem0-conversation-memory-03-direct-regression.json
```

本地定向 126 项、全量 294 项和 21 个文件的类型检查通过。`$orderPreferencePython` 沿用工单 02 验收已安装 Mem0 OSS 的独立 Python 环境。[安装方法](mem0-conversation-memory-02.md#验证命令)

直接授权专项回归 34 轮 CLI、43 项断言通过。另用 `--confirmation-answer-check` 验证自然肯定和只限海外件的反例，5 轮 CLI、6 项断言通过。自然肯定提交完整原话，范围改变的答复没有触发提取。独立的整句核对提示词在实际 Qwen 上通过 10 条正反用例。[直接授权回归](mem0-conversation-memory-03-direct-regression.json) · [自然肯定 CLI](mem0-conversation-memory-03-natural-answer-cli.json)
