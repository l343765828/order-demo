# 订单助手线程池验收

2026-12-02（Asia/Shanghai）。实施依据为[订单助手线程池统一管理方案](../.scratch/managed-executors/spec.md)。

## 正常 CLI 入口

启动已初始化的 MySQL 与 MCP 服务后，在项目目录运行 `py -3 cli.py` 或 `py -3 cli.py --message "查一下 DEMO-1001"`。可在交互入口连续输入查单和长期顺序要求。`--history --session <会话编号>` 和 `--init-checkpoints` 不需要记忆池。

- CLI 红灯先复现交互与 `--message` 在缺少 `executors.memory` 时仍尝试连接 MySQL。修正后，两条入口均报告字段并以非零状态退出，MySQL 调用次数为零。随后补验无效类型、负等待容量、缺失字段、未知字段、Mem0 启动失败和线程池启动失败。
- 容量用例以事件和屏障控制开始、释放和关闭，覆盖零等待、异步异常回收、原生拒绝回收、不同池名隔离和提交与关闭交错。关闭的标准错误流也不会改变任务受理或执行结果。
- 通过 CLI 的依赖夹具占满队列。登记最新授权后立即得到拒绝事件，答复正常输出。当前值保留原生效记录或继续显示未设置。较早任务无法发布，队列腾空后较新任务没有被补做。发布失败后，同一交互会话仍可继续查看和发布。
- 交互 EOF 与单条消息都在答复后等待已受理任务，再关闭 HTTP、Mem0、业务连接和检查点。在隔离子进程让两个消费者各提交一项任务，一项提取中、一项等待中，于发布前强制终止。重启后从新会话分别查看，两人的先前生效值仍可读，进程没有重新提交任务。该样本用真实进程和持久化夹具控制终止时点。

## 发布容量

在独立 MySQL 8.0.46 库、独立 Milvus 3.0.2 集合和 MCP 进程中，使用 Mem0 OSS 2.2.1、Qwen/Qwen3-14B 和 BAAI/bge-m3。每个容量用同一对连续对话验证。第一组在查单后连续发出三次长期要求，再查看偏好。第二组让两次长期要求之间穿插查单。每次收到上一轮完成事件后继续发送，末轮后关闭标准输入，记录进程正常退出时间。隔离库和集合均已清理。[原始测量](managed-executors-capacity.json)

| 等待容量 | 第一组受理／拒绝 | 第二组受理／拒绝 | 任务耗时范围（秒） | 最长排队（秒） | 正常退出（秒，两组） |
| --- | --- | --- | --- | --- | --- |
| 0 | 1／2 | 2／0 | 6.21–7.42 | 0.001 | 0.46／7.41 |
| 1 | 2／1 | 2／0 | 5.79–7.21 | 4.15 | 0.47／7.20 |
| 2 | 3／0 | 2／0 | 5.90–7.21 | 7.02 | 6.08／7.44 |

发布配置使用 `max_workers=1`、`queue_capacity=2`。这是此次比较中让两组对话的所有授权都获得受理的最小容量。第一组在容量 0 和 1 时都拒绝了最后一次授权，这两次运行的旧任务均未生效。容量 2 时最后一次授权成功生效。表中耗时来自这组样本，尚未验证更高负载或多工作线程。

## 运行命令

```powershell
$python = '.venv/Scripts/python.exe'
$developmentConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
$env:OPENBLAS_NUM_THREADS = '1'
& $python -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
& $python -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs config implementations interfaces model mcp_service repositories utils workflows cli.py manage.py publish_policy.py
& $python -X utf8 -m compileall -q config implementations interfaces model mcp_service repositories utils workflows test cli.py manage.py publish_policy.py
& $python -X utf8 -m pip check
& $python -B -u -X utf8 test/verify_managed_executor_capacity.py --config $developmentConfig --capacities 0 1 2 --evidence evidence/managed-executors-capacity.json
& $python -B -u -X utf8 test/verify_order_preference_activation.py --config $developmentConfig --configured --evidence evidence/managed-executors-configured-cli.json
& $python -B -u -X utf8 test/verify_order_cli.py --config $developmentConfig
& $python -B -u -X utf8 test/verify_model_config_restart.py --config $developmentConfig
& $python -B -u -X utf8 test/verify_refund_submission.py --config $developmentConfig --group qualification --smoke --evidence evidence/managed-executors-refund-smoke.jsonl
```

完整 pytest 回归 367 项通过。mypy 检查 100 个应用源文件通过。编译、依赖、独立加载和 Git 差异检查通过。

实际配置的 CLI 偏好联验 10 项通过，覆盖启动失败、召回降级、直接授权、确认、删除和跨进程读取。真实查单联验覆盖交互、恢复历史、权限拒绝、查单服务故障与原消息留存。配置重启联验确认旧进程沿用原模型地址，新进程读取更新后的地址，两条路径各执行了 8 次请求。[实际配置联验](managed-executors-configured-cli.json)

真实退款资格烟测退出码为 0，覆盖正常查单、只读资格补号、模拟退款成功、重复请求使用原回执、无本轮授权、越权订单、政策后端不可用和事务内重新核验。隔离库与记忆集合均已清理。[退款烟测](managed-executors-refund-smoke.jsonl)

## 仓库规范审查

双代理审查以开工时 `main` 的 `514f6c4` 及工作区差异为准。规范复核推动把客户端创建移到 `utils/`、补全中文处理区域，并将日志写入移出容量更新锁。标准错误流断开或已关闭时，任务受理和执行可继续。日志仍通过标准错误输出，接收方停止读取时可能阻塞输出。

## 功能规格审查

规格复核推动补齐 Milvus 建表和索引取时间戳的实际 RPC 时限、Mem0 部分初始化失败时的回收，以及两位消费者共用池时的终止验收。旧的真实 CLI 验证入口改为显式组装独立记忆配置和资源，故障场景的 MCP 配置仍可单独使用。

尚未覆盖真实后端写入期间的强制终止、高于两组样本的持续负载、多工作线程，以及旧政策联验脚本的全部真实后端场景。
