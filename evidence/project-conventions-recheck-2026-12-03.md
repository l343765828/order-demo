# 全仓规范复查与本地验收

2026 年 12 月 3 日。以 `D:\agent-order-demo` 开始时的工作区为基线。仓库内只有根目录 `AGENTS.md`。已读 `docs/agents/domain.md`、`GLOSSARY.md`、ADR-0003 至 ADR-0015，以及引用到的现有规格和工单。开始时已存在上一轮整改的暂存区、未暂存源码差异和验收文件 `project-conventions-audit-2026-12-03.md`。

## 一、规则与模块核对

### 实际检查范围

盘点包括 102 个应用 Python 文件、54 个测试及验收 Python 文件、35 个 SQL 文件、依赖清单、运行配置、根 README 和起始 202 份跟踪验收资料。源码检查包含此前未修改的文件。AST 和 Python 注释标记对全量文件定位定义、区域、复合条件及模型字段。SDK 核对以 `.venv` 内实际安装的版本和调用实现为依据。已有验收记录用于追踪设计和历史行为，本轮测试结果单独记录。

| 规则 | 状态 | 检查范围与依据 |
| --- | --- | --- |
| 修改范围、项目文档 | 符合 | 基线取当前工作区。适用规范为根 `AGENTS.md`。领域术语、架构及关联需求均从仓库读取。 |
| README 与测试目录 | 符合 | 唯一跟踪 README 的标题、正文及操作说明为简体中文，18 个相对链接均可解析。54 个 Python 测试和验证脚本均位于 `test/`。 |
| 工单拆分、分诊、开发功能开关设计 | 不适用 | 本轮属于已有能力的规范整改和本地复验。 |
| 接口及显式实现 | 符合 | `interfaces/orders`、`interfaces/policy`、`interfaces/refund` 的 9 个 `Protocol` 在对应业务模块定义。生产实现共 9 个，均显式列出接口基类。 |
| 模块职责和依赖方向 | 符合 | CLI、独立 MCP 与维护命令负责组装。`workflows/refund*.py` 管节点与路由。订单、政策、退款及偏好实现位于各业务目录。26 个配置、Repository 和公共工具模块逐个以独立 Python 进程导入，无应用编排或入口被加载。 |
| MySQL Service 事务与公共客户端 | 符合（本地） | 查看业务 Service 的 Engine/Connection 生命周期、Repository SQL 调用和 DDL/checkpoint 特例。CLI、MCP 和独立发布命令在入口组装资源。本地替身与实际 SDK 协议测试核对释放行为。 |
| 具名模型、枚举、边界字典及图状态 | 符合（已核对路径） | `model/{orders,policy,refund}` 覆盖业务输入、持久化、协议和流程状态。核对 MCP 解码、SQL 投影、Milvus 记录、流程的完整重置和局部写入。退款图使用 `OrderFlowNode`、`START`/`END`，状态写入保留显式清空与已有 checkpoint 格式。 |
| 运行配置、必填项、兼容与启动失败 | 符合（本地路径） | 读取一份 JSON，内网发布配置被跟踪。对话、管理命令、政策发布及 MCP 初始化的配置条件沿入口和依赖调用核对。旧配置的省略规则、错误提示和降级已在 `.scratch/model-config-refactor/spec.md:23` 记录并复验本地路径。 |
| 防御性校验、默认值、鉴权和幂等 | 符合（已核对路径） | 按调用查看身份来源、可空载荷和 checkpoint，核对预授权、独立读写权限、订单归属、会话锁、幂等记录及原回执关系。空候选、可省略发货事实和历史恢复分别按既有契约处理。 |
| 异常处理和第三方 SDK | 符合（本地路径）；真实故障未验证 | 核对 MCP 2.3.0 的分页与单次调用、Mem0 2.2.1 的提取请求和回执解析、PyMilvus 2.6.17 的索引返回、PyMySQL 1.2.4 的 socket 读取和 SQLAlchemy 2.0.58 的连接失效。Pydantic 2.14.3 用具名模型解释读取路径。真实后端故障及竞争未执行。 |
| 固定常量、不可达逻辑及状态分派 | 符合（已核对路径） | 对照 `config/limits.py`、业务枚举、节点注册、事件调用及 DDL。`order_reply` 改为 `match/case`。已证明不可达的分支及重复判断见整改表。受支持的旧回执和 checkpoint 仍可能读取含历史原因值的记录。 |
| 确定性规则、权威来源与模型调用 | 不符合；实模未验证 | 退款资格、金额和授权由程序及可信回执确定。政策条款通过发布目录和快照读取。普通查单仍为已知订单生成固定单步模型计划，详见待处理表。其余相关模型职责按本地代码和既有历史证据核对。 |
| Agent 提示词审查与调试 | 未验证（当前实模）；调试迭代不适用 | 使用 `agent-prompt-engineering` 技能核对调用目的、原始输入、结构化约束和程序采纳条件。本轮未修改提示词，集群未启动。已有订单号偏差及接受范围见订单号提取工单。 |
| 中文注释、模型字段及函数折叠区域 | 符合（静态）；部分业务语义未验证 | 全量检查 203 个类、301 个函数、114 个语句级复合条件、267 个模型字段和 199 个模型枚举成员。检查中文说明的存在、区域覆盖与配对、缩进和间距、复合条件的前置说明及每项独立行。业务分支的真实运行依赖相应外部服务。 |
| 验收材料、暂存和脱敏 | 符合（已核对范围） | 保留起始暂存。起始 202 份跟踪验收材料以当前发布配置中 3 个非空凭据值查找，零匹配。历史凭据和个人标识的来源无完整可比对清单，全面脱敏为未验证。 |

### 模块覆盖与未验证项

| 模块 | 核对范围 |
| --- | --- |
| 入口和流程 | `cli.py`、`mcp_service/server.py`、`publish_policy.py`、`manage.py`、退款工作流的组装、权限、节点状态、日志、退出清理及故障响应。 |
| 查单、退款、会话 | `implementations/orders`、`implementations/refund` 的目标识别、查询显示、资格计算、办理授权、提交、核对、会话原文和偏好。 |
| 政策发布与检索 | `implementations/policy` 的原件读取、发布锁、失败恢复、目录快照、向量模型、重排、正式范围、引用及冲突处理。 |
| 数据访问 | 订单、会话、退款、提交、偏好、发布目录、种子与重置的 Repository、查询 SQL、DDL 及具名模型。 |
| 公共设施 | `config`、`utils` 的加载、SQLAlchemy/PyMySQL、LangGraph checkpoint、HTTP/MCP、模型客户端、Milvus/Mem0 和线程池。 |
| 真实集群和模型 | 未验证。用户确认集群及服务未开启，先做本地测试。当前配置的 MCP 连接被拒绝，其余 MySQL、Milvus、Qwen、Embedding 和 Reranker 的一次 4 秒 TCP 探测超时。真实事务、并发、checkpoint、Mem0、政策发布和模型端到端行为均未复跑。 |

### 复合条件与调用契约举证

- `utils/mcp_client.py:105` 的两个条件独立。游标存在表示目录不完整，匹配数量不为一时即使完整也不能绑定。SDK 的分页判断使用 `is None`，因此空字符串游标仍属于有值。工具错误与缺少结构化载荷保留各自的失败语义。
- `utils/mem0_client.py:157` 的 `and messages` 在当前 SDK 调用路径重复。`mem0/memory/main.py` 的 `_add_to_vector_store` 固定构造系统消息和用户消息后调用 `generate_response`，中间无筛除。仍需分别判断是否原生提取及是否提供了自定义提示词。合法 `memory: []` 和缺失 `memory` 是两种不同结果。
- `model/orders/query.py:51` 仅在隔离状态查询中补齐省略的发货字段。必须先有订单对象，且该字段确实省略。退款调查仍分别核对模式、是否查到订单及是否缺少发货状态。`model/refund/intent.py:33` 的编号和依据均来自模型且可单独缺失，两项均有必要。
- `mcp_service/server.py:169` 保留独立写凭据配置、可信 HTTP 上下文、凭据比对。`mcp_service/server.py:258` 的授权头数量限制既避免空列表访问，又拒绝重复认证头。发送和核对分别保留回执订单、事件和授权关联。
- `workflows/refund_nodes.py:180` 的执行入口只在成功生成单步计划后触发，可直接索引。`workflows/refund.py:95` 的恢复路径可以读取只有已准备提交的旧状态，缺少计划仍是合法分支。两者分别通过新轮与恢复测试核对。
- `implementations/policy/evidence.py:15` 的证据状态、首次成功检索存在性与目录修订匹配分别影响核验。充分性模型保证引用非空，成功检索模型保证修订非空。条款类型、出处和逐字引文仍需逐项核对。
- `utils/mysql_lock.py:43` 只有实际取得锁且当前连接仍有效才发出释放。MySQL 明确返回 `0` 表示等待未取得，返回 `NULL` 表示故障。继续以原连接执行释放，无法核实释放结果时丢弃该物理连接。

## 二、本轮整改与复验

| 位置 | 规则 | 原问题、改动与证据 |
| --- | --- | --- |
| `utils/mcp_client.py:96`，`test/test_mcp_protocol.py:114` | SDK、边界校验 | MCP 2.3.0 的 `PaginatedResult.next_cursor` 是不透明 `str \| None`，`Client.list_tools` 仅用 `is None` 认定目录完整。原代码用真假值，空游标落入工具绑定。改为检查游标是否存在。回归先复现空游标错误，改后两种游标均被拒绝，本地 MCP 协议测试 11 项通过。 |
| `model/refund/conversation.py:36`，`config/limits.py:103`，`test/verify_mysql.py:208` | 持久化实体 | 摘要表已有 DDL，缺少具名契约。补齐会话、版本、覆盖原文序号、摘要、生成事件、时间及无符号列边界。联验脚本按模型解码隔离库的摘要表行。本地验证 1 条合法记录及 7 条非法记录，实际 MySQL 读取未验证。 |
| `model/policy/search.py:88` | 删除冗余校验 | 有限元素通过首轮检查后，平方和只有有限非负数或正无穷。正无穷必超过归一化误差。删除冗余模长有限性判断，保留元素和归一化校验。 |
| `cli.py:44`、`:131`，`model/orders/query.py:51`，`model/refund/flow.py:150`，`model/refund/intent.py:27`，`model/policy/evidence.py:79`，`publish_policy.py:36` | 中文业务注释及区域、内部契约 | 说明条件组合的业务含义并补齐失败处理区域。CLI 的存储在对话模式中来自已注入实例或成功初始化结果，类型标注反映该不变量。查单来源、空值兼容、政策证据和订单详情关系统一按原有契约验收。 |
| `config/__init__.py:184`，`manage.py:36`，`utils/mysql.py:15`，`.scratch/model-config-refactor/spec.md:23` | 显式配置、启动失败和兼容 | 原配置接受 SDK 会重新解释的带空白或反斜杠网络地址，管理命令掩盖字段错误，连接选项工具可隐式读默认 JSON。网络地址在加载边界拒绝无效字符，管理命令直接报告字段错误，连接工具显式接收配置。补充旧部署省略字段的来源和正常入口验收。存储相关 179 项本地测试通过。 |
| `utils/mysql_lock.py:17`，`implementations/refund/conversations.py:58` | 故障隔离、事务及接口返回 | 命名锁的 SQL `NULL` 与正常争用原来都按未取得处理。显式报告服务故障，并使有不确定锁状态的连接失效。会话待办只返回业务阶段和详情，持久化字段由 Repository 读取契约保留。并发、拒绝和本地归属回归通过。 |
| `utils/mem0_client.py:157`，`model/refund/order_preference.py:260` | SDK、原始模型输出校验、冗余判断 | 删除消息列表的重复非空判断。SDK 将非法 JSON 或缺少 `memory` 的载荷解释为空，在 SDK 处理前按具名模型验证必填数组和候选文本。保留 SDK 的 JSON 包装处理及合法空候选。畸形回执回归先失败、改后通过。 |
| `implementations/refund/order_preferences.py:687` | 确定性模型调用 | 已发货订单按规格采用默认顺序，原先仍要求模型提出顺序。现在保留偏好召回及日志，按可信发货事实决定是否请求排序提议。已发货与未发货路径本地验证通过。 |
| `implementations/policy/backend.py:125`，`implementations/policy/source.py:41`，`implementations/policy/evidence.py:9` | SDK、权威来源、内部校验 | 索引不存在可返回 `None`，集合和索引探测应遵守现有超时。由后端适配器报告缺索引并限制探测时长。解析使用权威原件标题和身份，去除仅测试调用的默认内置标题。充分证据沿用模型校验。政策与偏好相关 118 项测试通过。 |
| `workflows/refund_nodes.py:70`、`:180`、`:370`，`workflows/refund.py:95`，`implementations/refund/host.py:133` | 工作流契约与快速失败 | 删除由本轮意图、步骤、观察结果及会话锁保证的重复判断。授权来源、消费者操作和旧 checkpoint 路由仍按各自入口核对。工作流与 MCP 相关 93 项测试通过。 |
| `implementations/orders/reply.py:15`，`implementations/refund/reply.py:35`，`mcp_service/server.py:98` | 枚举分派、内部契约及 SDK | 订单回复以 `match/case` 区分查单状态。合法的查单与退款回执可直接读取模型保证的详情或失败原因。MCP 2.3.0 已将工具异常包裹为带原始原因的 SDK 错误，去除不可达的无原因兼容特例。现有订单回复、退款及写权限回归通过。 |
| `implementations/policy/{answer,backend,catalog,eligibility,publish,source}.py`，`implementations/refund/{demo_data,execution,intent,investigation,mem0_order_preferences,order_preferences,transactions}.py`，`utils/{mysql_lock,qwen_client,vectors}.py` | 中文复合条件说明 | 原先部分说明分散在表达式内部。明确每个条件组合实际判断的业务结果，将中文说明放在相应判断前，保留子条件的分组、顺序及短路行为。应用源码全量 AST 和区域检查零标记。 |

### 待处理和未验证

| 位置 | 状态 | 影响和原因 |
| --- | --- | --- |
| `workflows/refund_nodes.py:148` | 不符合 | 普通查单的目标和唯一无依赖步骤已确定，仍调用模型生成计划。目前 `.scratch/refund-agent-all-tech-demo/issues/04-read-own-order-end-to-end.md` 的验收包括模型非法计划拒绝，后续退款流程规格保留这条路径的模型依赖验收。调整涉及已验收教学路径，真实模型未运行。 |
| `config/limits.py:51`、`:58`，`utils/database.py:36`，`implementations/refund/conversations.py:137` | 未验证 | 偏好会话 MySQL 命名锁的等待上限为 15 秒，池内 PyMySQL socket 读取超时为 5 秒。争用时可能先断连接，无法在本环境确认服务器返回或真实等待时长。保留现行等待契约。 |
| `implementations/refund/intent.py:91`，`workflows/refund_nodes.py:148`，`implementations/refund/investigation.py:220` | 未验证 | 普通只读查单的订单号来源偏差有历史实测和接受范围。本轮无真实模型来验收实际选单、计划、DeepAgent/ReAct 工具调度或提取表现。本地测试覆盖结构化输出和失败分支。 |
| `model/schema.sql:21` 和退款维护、恢复入口 | 未验证 | 已有摘要表和清理机制。自动会话压缩、维护关闭未决提交及恢复的设计和实施范围各自独立，当前入口没有对应的完整验收证据。参见 ADR-0005、ADR-0007 及工单 10。 |

### 最终本地结果

| 检查 | 结果 |
| --- | --- |
| `.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short` | 基线 387 项通过。整改后 403 项通过，耗时 52.84 秒。覆盖正常 CLI、隔离 MCP、管理命令、退款资格与办理、待补号、偏好、政策及本地 checkpoint 契约。 |
| `.venv/Scripts/python.exe -X utf8 test/verify_mcp_protocol.py` | 通过。监听本机的独立进程、Streamable HTTP 工具发现、结构化回执与客户端退出。 |
| `.venv/Scripts/python.exe -X utf8 -m mypy --follow-imports=silent --ignore-missing-imports` 加应用源码路径 | 102 个应用 Python 文件无诊断。当前依赖中缺少的外部类型桩不作为本轮应用类型检查的输入。 |
| `compileall`、`pip check`、`git diff --check` 和 `git diff --cached --check` | 应用和测试源码编译通过，安装依赖无冲突，暂存及未暂存差异的空白检查通过。 |
| AST、注释与独立导入 | 102 个应用文件的定义、区域、语句级复合条件和业务模型说明检查零标记。26 个公共工具、配置和 Repository 独立导入全部通过。对照起始工作区核对实际修改，起始已暂存的内容保留。 |
