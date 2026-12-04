# 模型服务配置集中化重构

## 目标与范围

将 Qwen、Embedding 和 Reranker 的连接参数集中到 `config/local.json`。Embedding 和 Reranker 各自使用完整的 HTTP API 地址，可以部署在不同服务上。以现有运行值为迁移基线，保留模型协议、正常请求和故障降级行为。

本次范围包括配置加载、模型客户端的配置传递、现有验证脚本迁移和 README 更新。回归以现有 LangGraph 流程和 checkpoint、MCP 工具契约、退款业务规则、政策版本快照、MySQL 表结构以及 Milvus 集合与索引为准。向量维度、召回和重排数量等固定约束继续使用现有常量。[Host 与 MCP 边界](../../docs/adr/0006-refund-agent-mcp-service-boundary.md) · [政策发布与检索](../../docs/adr/0010-refund-policy-publication-and-evidence.md)

## 配置契约

| 顶层配置 | 字段 | 现有运行值 |
| --- | --- | --- |
| `qwen` | `base_url`、`model`、`max_completion_tokens`、`timeout` | `http://192.168.18.53:30080/qwen3/v1`、`Qwen/Qwen3-8B`、512 token、90 秒 |
| `embedding` | `url`、`model`、`timeout` | `http://192.168.18.53:30080/bge/v1/embeddings`、`BAAI/bge-m3`、30 秒 |
| `reranker` | `url`、`model`、`timeout` | `http://192.168.18.53:30080/reranker/v1/rerank`、`BAAI/bge-reranker-v2-m3`、30 秒 |

- 三个模型配置使用现有的 Pydantic `StrictModel`，保留根配置 `AppConfig` 和其他配置类。模型配置块内的字段均显式填写。地址须为有效 HTTP 或 HTTPS URL，模型名去掉首尾空白后须有内容，模型请求超时和 Qwen 最大生成 token 数须为正整数。
- 模型配置块拒绝未知字段。旧 `qwen.api_key` 会报告配置错误。Qwen 请求沿用现有免鉴权行为，配置加载错误保持脱敏。
- 仅提供订单查询的独立 MCP 部署和 CLI 维护入口可使用精简配置，保留 `mysql`、`mcp` 和 `qwen`，省略 `policy`、`embedding` 和 `reranker`。提供 `policy` 时，`embedding` 和 `reranker` 均必填。凡提供模型配置块，均按相同规则校验。交互对话和 `--message` 还要求对话偏好存储、集合前缀和记忆线程池配置，按[线程池规格](../managed-executors/spec.md)验收。
- 删除并拒收旧 `policy.model_base`，同时移除 Python 中的模型地址、名称和请求超时默认值及废弃常量。随应用发布的 `config/local.json` 配齐三种模型，沿用现有文件路径和 Git 管理方式。使用旧结构的独立配置随代码迁移。
- 同一套政策发布目录和 Milvus 集合使用同一份部署配置。现有向量继续由原 Embedding 模型查询，将来更换向量模型时另行安排重编码和索引迁移。

## 已有部署兼容与故障行为

新部署显式填写地址和实际资源名。沿用仓库原资源命名的已有部署可使用下面的省略约定。独立开发库、政策目录或隔离验收集合填写各自的资源名。

| 字段 | 兼容省略时的行为 | 正常入口验收 |
| --- | --- | --- |
| `mysql.database` | 访问原主库 `order_demo`。 | 管理命令、CLI 和 MCP 共用配置给出的主库；已有 JSON 省略该字段时使用原主库。 |
| `policy.catalog_database` | 访问原政策目录库 `order_demo`，与 `mysql.database` 的取值独立。 | 政策发布和 MCP 使用相同目录库；业务库单独配置时，MCP 分别管理两个连接池。 |
| `policy.milvus_collection` | 访问原政策集合 `order_demo_refund_policy`。 | 政策发布和检索读到同一个集合名；使用隔离配置时访问显式指定的集合。 |
| `mcp.host` | 监听本机 `127.0.0.1`。 | 启动 MCP 时核对绑定地址；远程部署显式设置监听地址。 |
| `mcp.write_token` | MCP 保持只读，Host 不提交新的模拟退款。 | 只读工具照常可用，执行身份不可用时拒绝写入。 |
| `refund_policy_events_dir` | 旧政策事件目录没有配置值。当前运行流程不写入该目录。 | 旧配置带该字段可启动。切换时仅用该字段定位需要处理的历史事件文件。 |

| 阶段 | 正常入口可观察结果 |
| --- | --- |
| 缺少必填项或配置无效 | CLI、MCP 启动、管理命令和政策发布均在打开依赖前报告配置错误。政策发布要求提供 `policy`，仅提供查单的 MCP 部署可以省略。 |
| 启动依赖初始化失败 | CLI 提示 MySQL、检查点、Mem0 或记忆线程池初始化故障并退出。政策发布初始化失败时退出且不报告新版本生效。MCP 启动时组装连接池，数据库和政策后端在对应工具调用时接入。 |
| 运行时单次调用失败 | 查单返回查询失败提示，模型识别或规划失败按当前步骤返回降级答复。政策检索失败返回 `failed`，候选为空且没有版本修订；偏好召回失败时查单使用默认顺序。 |

## 施工顺序

1. **锁定配置行为。** 在 `test/test_config.py` 覆盖完整配置、只查单精简配置、启用政策时缺少任一模型块、非法或缺失字段、未知字段、旧字段迁移和错误脱敏。更新 `config/__init__.py` 和 `config/local.json`，让新契约通过这些测试。迁移直接构造 Qwen 配置或生成旧 JSON 的现有测试夹具。
2. **接入启动时读取的配置。** Host 主模型和调查子 Agent 共用启动时读取的 Qwen 配置。MCP 服务和 `publish_policy.py` 各自从入口将已读配置传给 `PolicyBackend`，沿用 `publish_policy.py --config`。两个政策模型按各自配置发起请求。沿用 HTTP 和 Milvus 客户端的创建、释放及代理设置，以现有请求字段、响应校验和降级结果作为回归基线。
3. **迁移依赖和文档。** 检查全仓旧字段、共享地址拼接、旧超时常量及直接构造后端的调用方。更新 `test/verify_policy_faults.py`、`test/verify_policy_cli.py` 和 `test/verify_refund_submission.py` 等现有验证入口，让代理按模型转发至各自的完整地址，保留超时、无效向量、HTTP 失败等原有断言。更新简体中文 README，写明完整与精简配置、旧文件迁移和重启生效规则。

## 验收

- 本地配置与调用测试使用两个不同的假服务地址，核对完整 URL、模型名、超时和请求体。验证向量维度错误及重排索引错误沿用现有处理，空候选跳过重排，政策后端故障返回既有结果。
- 验证进程启动后修改 JSON 时，现有入口仍使用启动时读到的模型配置，重新启动后使用新值。同时验证精简配置可以启动独立 MCP 并查单。验证已有部署省略兼容字段时在正常入口使用原资源，显式指定资源时使用配置值。
- 从项目根目录运行配置、Qwen 客户端和启动相关回归，再运行完整测试套件。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider test/test_config.py test/test_qwen_client.py test/test_mysql_core.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider test
```

- 内网可用时，用隔离的 MySQL 库和 Milvus 集合验证政策发布、向量写入、召回、重排、通用退款政策咨询、指定订单资格咨询、政策补查及失败降级。沿用现有脚本和选项，将实际验收记录放入 `evidence/`。

```powershell
.\.venv\Scripts\python.exe -X utf8 test/verify_policy_catalog.py --config "<验收配置路径>" --evidence evidence/model-config-policy-catalog.jsonl
.\.venv\Scripts\python.exe -X utf8 test/verify_policy_cli.py --config "<验收配置路径>"
.\.venv\Scripts\python.exe -X utf8 test/verify_policy_faults.py --config "<验收配置路径>"
```

- 实施交付时列出变更文件、最终 JSON 结构和配置类、旧字段及硬编码移除范围、调用入口检查结果、测试命令与结果。逐项标记因环境不可用而未执行的集成验证。部署时配套更新代码与运行 JSON，再重启相应进程。
