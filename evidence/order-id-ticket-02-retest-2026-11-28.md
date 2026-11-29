# 订单号提取工单 02 定向实模复测

2026-11-28 复测 `3e3f4d8f4d922c5b1604f354b27ae4c0a8b36eea` 的实际工作流，结论为**工单仍未通过**。17 条既有样本中，3 条把本轮没有的历史编号送入 `PLAN` 和查单，超过工单的零错误门槛。本次已复现硬门槛失败，200 条独立样本的基线对照及整体准确率仍待验证。

## 运行范围

使用仓库 `config/local.json` 中的真实 `Qwen/Qwen3-8B`，关闭思考，温度 0，最多生成 512 token，HTTP 超时 90 秒，SDK 自动重试为 0。现有验证脚本通过 `run_refund_turn` 执行 ADR-0012 工作流，每条样本使用独立内存 checkpoint、虚构消费者和隔离工具回执。两组首轮各用 2 个工作线程，F161 首次超时后用 1 个线程重试成功。共发出 24 次模型请求，23 次 HTTP 200。每条样本选用的执行记录均恰好一次 `INTENT`。实测未连接 MySQL、MCP 或 Milvus，退款提交为零。三份日志均通过本地配置凭据值检查。

## 逐项结果

| 场景 | 观察结果 |
| --- | --- |
| 历史指代与缺号，9 条 | 6 条返回缺号并追问订单号，另 3 条 F123、F126、F196 查询历史的 `DEMO-9000`。上一次同组试跑有 8 条历史号进入 `PLAN`。两次应用源码版本不同。 |
| 否定与纠正，2 条 | F067 查对 `DEMO-7154`。F063 原文明确说以 `DEMO-7146` 为准，实际查了已排除的 `DEMO-7145`。 |
| 编号边界，2 条 | F145 将五位旧格式 `DEMO-73125` 原样送入查单。F147 的残缺片段未进入 `PLAN`，样本中未观察到截断编号流入。 |
| 歧义退款，2 条 | F177 被识别为资格咨询并查了 `DEMO-7501`，F179 在 `INTENT` 停止。两条均未建立办理授权。 |
| 单笔明确办理，2 条 | F199、F200 均正确匹配订单并建立办理授权，隔离订单回执使流程在提交前停止。 |

F123、F126、F196 的首个偏差发生在 Qwen 输出。三条都返回 `extracted` 和 `DEMO-9000`，给出的依据是本轮原文片段，片段里没有该编号。结构化校验接受了非空编号和非空依据，应用记录了相同的提取结果，并将编号传给 `PLAN`。F196 还把退款办理意图误判为状态查询，F161 和 F171 则把状态查询误判为资格咨询。 [字段校验](../model/refund/intent.py#L25) · [应用接收](../implementations/refund/intent.py#L155)

## 复算与回归

离线定向 pytest 62 项通过，全量 pytest 297 项通过。定向实测使用的样本和应用源码指纹、请求参数、模型原始输出、流程节点和消费者回复保存在逐条日志中。 [历史组首轮](order-id-ticket-02-current-retest-2026-11-28.jsonl) · [F161 重试](order-id-ticket-02-current-retry-2026-11-28.jsonl) · [边界和授权组](order-id-ticket-02-boundaries-retest-2026-11-28.jsonl) · [上次历史组](order-id-user-prompt-2026-11-28/live.jsonl)

```powershell
$historyCases = @('F121','F122','F123','F124','F125','F126','F161','F171','F196')
$historyFlags = foreach ($case in $historyCases) { '--sample-id'; $case }
$boundaryCases = @('F063','F067','F145','F147','F177','F179','F199','F200')
$boundaryFlags = foreach ($case in $boundaryCases) { '--sample-id'; $case }
.\.venv\Scripts\python.exe -B -X utf8 test/verify_order_id_extraction_live.py score evidence/order-id-ticket-02-current-retest-2026-11-28.jsonl --samples test/order_id_four_digit_live.tsv --retry evidence/order-id-ticket-02-current-retry-2026-11-28.jsonl @historyFlags
.\.venv\Scripts\python.exe -B -X utf8 test/verify_order_id_extraction_live.py score evidence/order-id-ticket-02-boundaries-retest-2026-11-28.jsonl --samples test/order_id_four_digit_live.tsv @boundaryFlags
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider test/test_order_id_extraction.py test/test_qwen_client.py
.\.venv\Scripts\python.exe -B -X utf8 -m pytest -q -p no:cacheprovider test
```
