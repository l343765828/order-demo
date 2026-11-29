# 01 将订单状态答复偏好管理移到 Host

验收日期为 2026-11-29。工单没有前置依赖。开工时 `main` 指向 `3e3f4d8f4d922c5b1604f354b27ae4c0a8b36eea`。基线在原工作区运行，`pytest -q test` 通过 297 项，相关 11 个源文件通过 mypy。

## 测试先行

- 纯偏好查看用例在旧实现中观察到四个退款图检查点。迁移后，新会话直接保存原文和 Host 回复，退款图检查点数量为零。
- 混合请求的故障用例在旧实现中观察到业务识别先于偏好写入。迁移后，识别开始前偏好写入已返回，本轮回复和历史均包括实际回执。
- 审查后增加断言，复现普通政策问题额外读取偏好、资格咨询没有订单详情时误取详略，以及混合政策问题识别失败时收到查单提示。修订后，隐式读取仅发生在生成含本人订单事实的状态答复时，混合识别失败时准确说明业务结果。最终定向回归 95 项通过。

## 验证命令

从仓库根目录执行。`$preferenceConfig` 指向已授权的运行配置。真实联验自行创建隔离库、临时配置和独立 MCP 进程，补充业务联验还创建隔离政策集合。

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_preferences.py test/test_order_flow.py test/test_order_id_extraction.py --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --show-traceback --ignore-missing-imports --check-untyped-defs model/refund/preference.py model/refund/flow.py implementations/refund/preferences.py implementations/refund/preference_intent.py implementations/refund/intent.py implementations/refund/decision.py interfaces/refund/preference.py workflows/refund.py workflows/refund_nodes.py implementations/refund/host.py implementations/orders/reply.py
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 test/verify_preferences_cli.py --config $preferenceConfig --evidence evidence/order-response-preferences-01-cli.json
.venv/Scripts/python.exe -X utf8 test/verify_refund_submission.py --config $preferenceConfig --group business --smoke --evidence $preferenceAuthReport
.venv/Scripts/python.exe -X utf8 test/verify_refund_submission.py --config $preferenceConfig --group explicit-policy --smoke --evidence $preferencePolicyReport
.venv/Scripts/python.exe -m compileall -q implementations/refund interfaces/refund model/refund workflows test
.venv/Scripts/python.exe -X utf8 -m pip check
git diff --check
git diff --cached --check
```

补充业务报告路径可设为工作区外的临时文件。独立进程分别导入了偏好适配器、仓储、接口、模型与配置，均未间接加载 Host、业务意图编排、退款图或 CLI。

## 本地回归

- 最终全量测试 297 项通过，mypy 检查 11 个相关源文件通过。编译、依赖和独立导入检查通过。
- 并发运行联验时，Windows 曾报告内存分配失败，导致 MCP 探针启动超时，另一次 mypy 增量运行产生工具内部错误。错开验证后，全量测试通过，mypy 关闭增量缓存复跑通过。

## 真实 CLI 联验

- 每个隔离验收进程连接 MySQL 后首先执行 `SELECT VERSION()`，实测 **8.0.46**。偏好联验通过真实 Qwen 和独立 Streamable HTTP MCP 服务调用 CLI。纯偏好操作由 Host 直接回执，首次操作不创建退款图检查点，已有检查点保持原编号。
- 跨会话查看、设置、更正和删除均从 MySQL 核对。本人同键始终至多一行，其他消费者的隔离夹具保持原值，他人会话无法通过 `--history` 查看。简短、详细和默认格式全部显示支付、发货、模拟退款状态和实付 19900 分。单轮详细覆盖后的下一次查单仍用保存的简短值。
- 混合更正成功时，订单立即采用新值，并附保存回执。本机故障端点拒绝混合请求的模型识别时，MySQL 已确认的写入仍有回执。隔离表的写入拒绝触发器让保存、更正、删除报告无法确认，混合查单仍使用可读的原值。临时重命名偏好表验证显式查看失败和查单默认格式。
- 退款资格待补号期间执行查看、设置和更正。新进程的 `--history` 只记录 `session_loaded` 事件，恢复前后检查点编号和偏好记录相同。之后补入 `DEMO-1001`，按原资格问题继续，只解释资格。
- 最终偏好联验退出码为 0。25 轮覆盖 4 个新版会话，其中 14 轮由 Host 直接答复。逐条核对 CLI `--history` 与 MySQL 中的 50 条原文及实际回复。独立 MCP 读取订单 9 次，退款写入 0 次，订单、退款和退款提交记录逐行一致。脚本确认隔离库已清除。[逐轮结果](order-response-preferences-01-cli.json)
- 隔离退款和显式政策冒烟均以退出码 0 完成，并确认各自的隔离库和 Milvus 集合已删除。退款联验以含本轮明确订单号的指令成功办理一笔 ¥199.00 模拟退款，核对办理授权指向本轮消费者原文。政策联验核对了资格条件 RF-003 和到账说明 RF-008 的出处，拒绝从缺号或历史订单生成办理授权，收到后续明确办理指令后才提交。
- 显式政策冒烟的一次并发运行曾出现 Windows 进程退出码 `0xC000012D`，在减少并发后完整复跑通过。LangGraph 读取检查点时提示未注册的消息类型在未来版本可能受限，当前版本成功恢复了所有联验会话。
- 旧版会话、原文、回复、摘要、偏好和检查点的清理按规格在整体完工切换时执行。本工单只验证和清理自己创建的隔离数据。

## 代码审查

- 仓库规范审查要求补齐中文条件区域和 `business_text` 的来源说明，并建议减少重复组装。已补齐说明和区域，通过输入契约的空字符串覆盖上一轮分离后的业务文字，移除了重复构造 `OrderTurn`。
- 工单规格审查发现隐式读取扩大到政策等非订单状态请求，以及混合业务识别失败提示不准确。复审也复现了缺少订单事实时仍会请求详略。均已修正并从失败用例复测通过。Host 仅为当前活跃轮次含本人订单事实的状态答复提供详略，退款图和检查点没有偏好命令或写入入口。
