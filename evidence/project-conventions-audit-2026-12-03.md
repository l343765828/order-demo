# 全仓规范检查与本地验收

2026 年 12 月 3 日。依据工作区最新的 AGENTS.md。起始工作区为 main，已有 AGENTS.md 和 README.md 两处用户修改。仓库内适用的 AGENTS.md 位于根目录。

## 检查范围

- 阅读领域文档约定、GLOSSARY.md、ADR-0003 至 ADR-0015，以及与当前调用路径有关的退款、模型配置、MySQL、订单号提取、Mem0 和线程池规格。
- 盘点三个应用命令、独立 MCP 服务、退款工作流、订单查询、退款提交和核对、政策发布与检索、会话和偏好、接口及实现、业务模型、Repository 和 SQL、公共工具、运行配置及依赖清单。
- 检查 test/ 下的测试和联验脚本、仓库 README.md 及原有的 201 份验收记录。凭据检查按内网部署约定核对跟踪范围，并用当前配置中的实际凭据值、常见凭据字段和独立个人标识格式筛查验收资料。记录只保留检查方法和结果。
- 核对已安装的 MCP 2.3.0、Pydantic 2.14.3、LangGraph 1.2.22、SQLAlchemy 2.0.58、PyMySQL 1.2.4、PyMilvus 2.6.17、Mem0 2.2.1、LangChain OpenAI 1.8.0、OpenAI 3.55.1 和 HTTPX 客户端实现。验证工具回执、默认代理、环境凭据、数据库错误码和连接释放所依据的调用契约。

## 整改记录

| 位置 | 对应条款 | 原行为与确认依据 | 整改后的行为和本地结果 |
| --- | --- | --- | --- |
| config/__init__.py:32、:212，config/local.json:14、:32，README.md:33、:89 | 配置、固定常量、必填配置和默认值 | 发布 JSON 省略主库、目录库和集合名，由 Python 默认值补全。原加载器只检查 MCP 地址非空，非法地址可到达 MySQL 建连。非法端口和资源名也可能只给通用错误或延迟到后端。 | 发布配置显式指定现用资源。已有 JSON 省略时沿用文档说明的取值。具名配置校验在建连前报告无效字段，覆盖空白主机、非法 URL 和端口、超长库名、目录库名末尾空格和非法集合名。旧 `qwen.api_key` 的拒绝行为与专题规格对齐。 |
| utils/qwen_client.py:21、:31、:66，utils/mem0_client.py:67、:177 | 公共工具、配置、SDK | LangChain 1.8.0 默认加载 `OPENAI_PROXY`，提供项目 HTTP 客户端时会在构造阶段冲突。Mem0 2.2.1 在存在 `OPENROUTER_API_KEY` 时选择 OpenRouter 构造路径。OpenAI 编码客户端还会向完整 Embedding 地址追加默认路径。以上均通过本地 SDK 调用复现。 | Qwen 同步和异步调用沿用 JSON 地址和超时。Mem0 两条 SDK 构造路径使用配置中的 Qwen 地址，编码使用完整 URL。模型传输禁用代理环境回退，去掉 SDK 注入的鉴权及租户请求头。替身 HTTP 回执验证地址、超时和请求头，原生提取的提示词正文与请求组装继续沿用已有契约。 |
| utils/mcp_client.py:68，model/orders/query.py:47，model/refund/submission.py:75、:126 | 具名模型、内部调用与数据校验、MCP 协议 | MCP 2.3.0 仅按工具声明的输出 Schema 校验。`get_order` 沿用无输出 Schema 的协议格式，退款回执的跨字段约束也无法由 JSON Schema 表达。原解码用 `model_construct()`，`found` 无订单、成功退款无原单等组合能进入内部。 | 客户端要求结构化载荷并按共享模型解码。合法的未找到结果和可空字段继续解析。隔离状态查单仍可展示缺少发货状态的订单，其余调查拒绝不完整事实。原有 MCP 工具名称、字段、枚举字符串及独立写权限通过协议测试。 |
| implementations/policy/search.py:13，mcp_service/server.py:211、:286 | 模块归属、依赖方向、故障隔离 | 政策快照读取、编码、召回与重排由传输层目录中的用例负责。执行或后端初始化失败返回 `failed`，异常类型被丢弃。配置省略政策块时仍分配额外目录连接池。 | 检索用例移到政策模块，MCP 注入目录和后端。故障保留可关联的事件标识和异常类型，用户回执沿用 `failed`、空候选及空修订。精简配置使用业务连接池。测试覆盖正常检索、合法空候选、未知修订、后端启动失败和连接释放。 |
| model/policy/inference.py:9、:51，implementations/policy/backend.py:65、:104，utils/http_client.py:8，utils/milvus.py:7，utils/vectors.py:7，config/limits.py:116、:149 | 具名模型、SDK、公共工具、固定常量 | 政策客户端按字典索引读取模型回执，布尔值可作为向量元素和候选索引。用原始模长平方和处理合法的极小非零向量会下溢。索引字段、度量和强一致标识在多处重复。 | 用具名模型生成请求并严格解码数值及索引，向量先缩放再归一化。统一 HTTP 和 Milvus 客户端构造，复用固定索引参数。本地回放覆盖不同地址、正常和极小向量、错误类型、索引范围、HTTP 错误及空召回跳过重排。 |
| model/refund/order_preference.py:218，implementations/refund/mem0_order_preferences.py:37、:160、:275 | 外部输入校验、快速失败、鉴权及并发 | Mem0 的 `get_all` 和 `search` 传入消费者、当前值或生效状态过滤。原实现仍会静默丢弃不满足这些约束的回执。已有当前标记却缺少状态的记录会被当成空存储，从而尝试新增权威记录。 | 权威记录使用要求归属、状态及当前标记的读契约。异常回执明确作为存储失败，召回时继续核对生效状态。缺状态的回归用例验证没有新增写入。合法空存储、覆盖、删除、旧授权重放及默认顺序降级均通过测试。 |
| implementations/refund/dispatches.py:31，repositories/order_repository.py:57，utils/database.py:13，implementations/refund/execution.py:79、:133 | 防御性编程、MySQL 事务边界、SDK | 提交保存将所有 `IntegrityError` 当成竞争。PyMySQL 通过异常码区分唯一键与外键失败。退款复核重复检查由查单模型保证的详情存在性，部分 MCP 异常也缺少分类记录。 | 只将重复键视为竞争，其他完整性故障回滚后交给调用边界。退款复核按枚举分派结果，继续核对发货事实和本次授权的订单，安全记录受控工具失败。测试覆盖重复键与外键故障、只读核对、退款拒绝、幂等及未决拦截。 |
| config/limits.py:83，model/schema.sql:1，implementations/refund/demo_data.py:25，implementations/policy/catalog.py:29，utils/mysql.py:41 | 持久化固定名称、公共工具、事务归属 | refund DDL 和 Repository 各自声明物理表名，初始化脚本也重复实现 SQL 语句执行。修改集中表名时，建表和外键仍指向原名称。 | DDL、读写及重置从同一组固定表名取值。初始化入口使用共用的 DDL 执行工具。管理命令测试核对生成的表与外键，退款 8 条及政策 3 条展开后的语句逐条与整改前等同。 |
| workflows/refund_nodes.py:255、:341、:374，workflows/refund.py:73，implementations/refund/host.py:27 | 状态更新、确定性逻辑、内部调用与数据校验 | 成功政策回执已通过模型修订校验，观察节点仍重复查空。补查追加函数只有从单步订单计划抵达的调用路径，原有多步分支会静默沿用计划。Host 对已匹配调查步骤的回执类型重复过滤。 | 依赖回执契约并保留本轮、版本、范围和订单关系校验。为单步订单计划追加一次政策步骤。Host 通过有区分的调用类型传递回执。旧检查点读回、整轮状态重置、显式空值、局部更新及政策补查回归通过。 |
| model/refund/status.py:59、:95，model/policy/status.py:32，implementations/refund/investigation.py:57，utils/events.py:13 | 固定常量、调用边界、不可达代码 | 调查节点、工具预算、委派和政策事件多处直接写字符串或数字。旧版政策事件持久化工具在 ADR-0012 实施后已无调用方。 | 过程事件、调查身份、拒绝原因和预算引用集中定义。删除无调用方的旧事件写入函数。历史配置仍可读取事件目录，旧日志标识继续用于验收追溯。完整测试核对事件值、工具目录与动作次数。 |
| implementations/policy/publish.py:42，implementations/refund/intent.py:433、:468，implementations/refund/host.py:382，implementations/refund/order_preferences.py:450，model/refund/submission.py:101，workflows/refund_nodes.py:624 | 中文注释、复合条件、函数区域 | 折叠区域存在未配对、结束缩进不符及缺少空行的问题。用 Python AST 和注释标记逐项定位并核对实际函数阶段。 | 配对并对齐区域，补齐相关间距和业务注释。静态检查覆盖 102 个应用 Python 文件、301 个函数、120 个复合条件及模型字段和枚举说明。原有决策的求值顺序由相关回归覆盖。 |

库名与集合名的核对依据为 [MySQL 标识符规范](https://dev.mysql.com/doc/refman/8.0/en/identifiers.html)、[MySQL 标识符长度](https://dev.mysql.com/doc/refman/8.0/en/identifier-length.html) 和 [Milvus 集合命名约定](https://milvus.io/docs/limitations.md)。

## 本地验证

- 整改前完整测试 367 项通过。补充的回归用例在整改前复现了 MCP 回执绕过校验、MySQL 外键错误误归类、启动配置漏检、政策模型数值与故障处理、Mem0 回执和环境路由、DDL 固定名称的问题。
- 最终运行 `.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short`，387 项通过。覆盖 CLI、独立 MCP 应用、管理命令、政策发布用例、模拟退款与旧 checkpoint 的本地路径。
- 运行 `.venv/Scripts/python.exe -X utf8 test/verify_mcp_protocol.py`，在本机独立进程验证 Streamable HTTP 工具发现、结构化调用及连接释放。
- 独立 Python 进程导入配置、公共工具和 Repository，验证初始化无应用入口、业务编排或 workflow 的传递导入。核对策略和退款 DDL 的展开结果，检查工作区及暂存区的 Git 差异。
- `config/local.json` 是唯一跟踪的运行 JSON，保留内网发布所需配置。原验收记录中没有匹配当前配置完整凭据值或筛查格式且可证实的个人标识。本记录不含凭据、消费者原话或真实业务记录。

## 待定与未验证

- 只读订单查询采用模型选定编号的行为已有工单约定。实测曾观测到来自历史或截断的编号，用户当时接受该偏差。工单明确要求新增本轮原文或完整格式校验前确认。见[订单号提取规格](../.scratch/order-id-extraction/spec.md)和[实测验收结论](../.scratch/order-id-extraction/issues/02-verify-qwen-extraction-live.md)。
- 普通查单的模型单步规划可由程序确定。模型规划、非法计划拒绝与 DeepAgent 委派同时属于现有教学验收路径，是否调整该路径需要确认教学目标。见[本人订单查询工单](../.scratch/refund-agent-all-tech-demo/issues/04-read-own-order-end-to-end.md)。
- 会话摘要表目前只用于建表、重置和验证夹具。真实模型摘要、维护关闭未决退款提交及恢复分别有独立设计验收项，当前入口尚无对应能力的实施证据。见[会话压缩决策](../docs/adr/0005-refund-conversation-compression-owner.md)和[未决退款关闭工单](../.scratch/refund-agent-all-tech-demo/issues/10-close-dispatch-and-resume-refund.md)。
- 集群本次未开启。内网依赖的 TCP 探测超时，单次真实 Qwen 意图调用在 15 秒预算内未取得响应。MySQL 与 Milvus 的真实与并发联验、实际模型和完整退款链路留待可运行环境。按用户要求，本地测试通过后暂停。
