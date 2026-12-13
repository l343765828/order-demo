# 全仓合规检查与本地整改

检查日期为 2026 年 12 月 5 日。依据当前工作区磁盘上的完整 `AGENTS.md`。本项目为订单查询、退款政策咨询和模拟退款演示，验收使用本地或隔离资源。

## 一、范围与基线

- 初始 Git 分支为 `main`。`git status --short --branch --untracked-files=all` 报告 22 个已修改文件。`git diff --cached --name-status` 无输出。此次在现有工作区核查，保留用户改动。
- 探索应用代码前，阅读 `docs/agents/domain.md`、`GLOSSARY.md` 和 ADR-0003 至 ADR-0015。阅读需求和工单前核对 `docs/agents/issue-tracker.md`。本轮未设置工单状态。搜寻子目录的 `AGENTS.md` 和 `CLAUDE.md` 只发现根级 `AGENTS.md`。
- `git ls-files` 基线盘点 484 个跟踪文件，含 102 个应用 Python 文件、`test/` 内 54 个 Python 文件和 3 个 TSV、33 份 Repository 查询 SQL、2 份 DDL、204 份既有验收记录，以及配置、README、规范、需求、ADR 和政策原件。对未改文件执行相同的静态扫描。人工契约核对聚焦当前入口、调用链和下表列出的路径。
- 排除 Git 元数据、IDE 本地配置、字节码和工具缓存。`.venv` 仅检查安装依赖及其实际 SDK 契约。历史文档与验收资料纳入引用、术语、敏感值和实施范围检查。外部链接的当前内容与历史报告中的全部实测原始数据为未验证。

## 二、规则与状态

| 规则 | 状态 | 实际范围与依据 |
| --- | --- | --- |
| 修改范围和已有改动保留，`AGENTS.md:1` | 符合 | 检查索引、工作区和跟踪清单。对照工作区初始 AST，156 个 Python 文件的可执行 AST 一致。规则说明按用户修改后的全文核查。 |
| 领域文档、工单文档与术语，`AGENTS.md:7` | 符合 | 阅读领域约定、术语表、13 份 ADR 和工单约定。检查仓库 Markdown 本地文件链接，修复历史调研中 2 处失效链接。本轮所改文字与代码标识逐项核对。 |
| 当前配置规格与启动、单次故障约定，`AGENTS.md:14` | 不符合 | 模型配置规格第 17–19、38 和 51 行，线程池规格第 38、44–47 和 73 行，与当前完整配置入口和固定配置规则冲突。见待确认项 1。 |
| 标准功能接入及已声明的运行条件，`AGENTS.md:16` | 符合 | 按 `cli.py:64` 后的命令模式追查依赖组装。仅对话打开 Mem0 和线程池。MCP 写权限由已经公开约定的独立执行凭据决定。 |
| 拆单、设置工单状态，`AGENTS.md:22` | 不适用 | 核对 `.scratch/` 的现存工单、实施顺序及重点规格。此次无拆单和状态变更。 |
| README 简体中文，`AGENTS.md:29` | 符合 | 仓库仅根级 `README.md` 受此条款约束。检查标题、正文和运行命令，技术标识保留原文。 |
| 新建文件与 Git 暂存，`AGENTS.md:35` | 符合 | 本次唯一新文件为可提交的脱敏验收记录。按单个路径暂存。既有工作区改动保持未暂存。未执行提交或推送。 |
| 测试文件位置，`AGENTS.md:41` | 符合 | 54 个跟踪的测试与验证 Python 文件和 3 个 TSV 均位于 `test/`，应用目录无测试入口。验证资料存于 `evidence/`。 |
| 接口定义、实现目录和显式继承，`AGENTS.md:45` | 符合 | 检索 9 个 `Protocol`，按订单、政策、退款定位 `interfaces/` 声明与 `implementations/` 中的实现和导入。包括 `QwenDecider(Decide)`、`PolicyBackend(PolicySearchBackend)` 和 `BackgroundOrderPreferenceScheduler(OrderPreferenceScheduler)`。 |
| 业务目录、流转职责与依赖注入，`AGENTS.md:51` | 符合 | 核对入口、订单、政策、退款以及工作流的用例调用和依赖注入。MCP 传输入口引用订单、政策及退款 Service。退款节点注册、连线和流转位于 `workflows/`。 |
| 直接与间接导入，`AGENTS.md:57` | 符合 | 从 102 个应用 Python 文件解析项目导入边，遍历 `config/`、`utils/`、`repositories/` 的递归导入路径。26 个模块各在新进程加载，均未加载入口、工作流或用例编排。 |
| 具名实体、Pydantic 模型和边界投影，`AGENTS.md:64` | 符合 | 对照 2 份 DDL 和 Repository 查询路径，检查订单、退款、授权提交、会话、跟进、偏好、政策目录实体，以及 Milvus 政策和 Mem0 偏好记录。核对 MCP 回执与存储投影的独立模型。真实后端读写见下方未验证路径。 |
| 更新语义、枚举与 checkpoint 序列化，`AGENTS.md:68` | 符合 | 检查 `workflows/refund.py:58` 的顶层显式字段序列化、意图节点完整重置、`OrderFlowNode`、`START` 和 `END`。本地验证部分更新、可空字段、旧同轮状态保护与恢复后禁止重放写入。 |
| 历史数据与真实 checkpoint，`AGENTS.md:69` | 未验证 | 本地测试覆盖当前格式和明确退出支持的旧格式；本轮未打开真实历史库或 MySQL checkpoint。旧退款格式的受支持边界见 ADR-0012。 |
| 内部判断、固定字段与快速失败，`AGENTS.md:77`、`:89` | 不符合 | 发布入口、政策后端及 MCP 组装残留对固定 `policy` 的判断。另有验证脚本重复断言完整配置字段非空。旧规格承诺精简部署，审批拒绝了移除补丁。见待确认项 1。 |
| 外部数据校验、默认值和必要保护，`AGENTS.md:89`、`:100` | 符合 | 本地测试核对模型结构化结果、MCP 回执、查单可空发货字段、退款资格、写身份、会话归属、授权与幂等。检查 `mcp_service/server.py` 的 SDK 入参构造及 `utils/mcp_client.py` 的解码边界。 |
| 失败隔离、可定位原因与脱敏，`AGENTS.md:108` | 不符合 | `manage.py:77` 将参数转换、MySQL 和 SQLAlchemy 异常统一为同一通用错误，常规输出无异常类别或失败阶段。用户可见诊断的改动待确认，见待确认项 3。现有连接释放、事务回滚、偏好和政策降级由本地测试覆盖。 |
| SDK 版本和被用契约，`AGENTS.md:118` | 符合 | 三份 requirements 的 19 个固定版本均与安装环境一致。`pip check` 通过。读取 MCP 2.3.0、Mem0 2.2.1、PyMilvus 2.6.17 的调用位置并核对现有测试覆盖。 |
| 第三方实际调用及并发，`AGENTS.md:118` | 未验证 | 本地覆盖 HTTP、SDK 协议及替身回执，实际 Qwen、MySQL、Milvus 和 Mem0 见下方未验证路径。 |
| 固定标识、限额及配置值来源，`AGENTS.md:125` | 符合 | 核对本地工作流、订单状态、工具名、事件、表名、连接超时、模型地址、数据库名与集合名。状态和工具名使用 `StrEnum`，固定限额集中于 `config/limits.py`，部署值从 JSON 读取。源代码全部可能字面量的语义归属见下一行。 |
| 其他字面量与可达性，`AGENTS.md:125`、`:133` | 未验证 | 已定位固定配置的重复判断及查单计划冲突。对所有依赖 SDK 和跨轮状态的分支，仅核查静态调用和本地回归可覆盖的路径。其余合法部署取值以及所有固定字面量语义未穷举。 |
| 确定性决策与政策权威来源，`AGENTS.md:142` | 不符合 | 普通查单的唯一订单和无依赖步骤已经由业务约束确定，`workflows/refund_nodes.py:152` 仍交给模型产出。资格与授权由程序决定，政策解释使用发布目录和本轮 MCP 回执，本地覆盖版本一致和政策故障。见待确认项 2。 |
| Agent 提示词开发及调试，`AGENTS.md:148`、`:153` | 未验证 | 按 `agent-prompt-engineering` 核查订单号提取、查单规划、子 Agent 工具、政策依据和偏好模型调用的职责、输入与输出 Schema。审查参考既有实测证据。本轮仅本地测试，无提示词和实际消息变更，真实模型表现未重测。 |
| 提示词迭代与子代理分工，`AGENTS.md:153` | 不适用 | 本地没有新复现且指向提示词的错误。未进入候选提示词分析、修改与真实模型迭代。 |
| 类、函数、区域及模型字段说明，`AGENTS.md:186` | 符合 | 102 个应用文件有 203 个类、304 个函数及方法。检查中文定义说明、区域配对与归属及字段注释，排除 Pydantic 的 `model_config` 类配置。 |
| 复合条件、数据来源与准确性，`AGENTS.md:215`、`:242` | 符合 | 108 个语句级复合判断接受 AST 与注释结构检查。修复 51 处表达式内部注释和 44 处需要补明逻辑关系的注释。核对改动范围内的字段来源、判断效果和区域标题。其余全仓注释逐句语义为未验证。 |
| 验收记录与脱敏，`AGENTS.md:269` | 符合 | 对 204 个既有验收文件扫描当前配置的 3 个不同凭据值，零匹配。新报告仅保留命令、范围和汇总状态。既有验收是否包含与当前配置无关的历史敏感信息为未验证。 |
| 公共客户端、连接和事务，`AGENTS.md:273` | 符合 | 核对 HTTP、MCP、MySQL、Milvus 的公共构造、关闭与所有权。Service 管理业务事务，Repository 使用调用方的连接。检查初始化、回滚和在线程池排空后释放共享资源的本地用例。 |
| 配置来源与版本控制，`AGENTS.md:280` | 符合 | `config/local.json` 已跟踪且为唯一发布 JSON。应用无 `os.environ`、`os.getenv` 读取。加载器每次解析一份指定 JSON。 |
| 固定配置字段、构造和兼容，`AGENTS.md:285`、`:293` | 不符合 | `load_config()` 直接索引完整必填块，当前 README 与本地用例按完整配置接入。模型配置和记忆池的旧规格、消费层可选分支及旧版验证口径有冲突。见待确认项 1。 |
| 配置错误与入口验收，`AGENTS.md:304`、`:312` | 符合 | 本地替身验证 CLI 启动故障、维护模式、MCP 单池及双池、管理命令和发布入口。检查实际 JSON 选择和配置读用。未调整配置或执行逻辑。 |
| 配置变更的真实入口和全部分支，`AGENTS.md:312` | 未验证 | 初始工作区已有配置相关应用改动。本轮只运行本地，真实集群路径见下方。 |

## 三、已修复与复验

| 整改 | 发现与改动 | 复验 |
| --- | --- | --- |
| 复合条件注释 | 95 处原始位置见附录。将表达式内的拆散说明集中到判断上方，共 51 处。明确其余 44 处的全部、任一或组合条件、来源与执行结果。 | 156 个 Python 文件 AST 一致。108 个语句级复合判断的说明结构全量扫描零标记。 |
| 管理命令区域标题 | `manage.py:37` 附近原称报告具体缺失或无效字段。调用实际报告配置文件和异常类型。标题改为读取完整 JSON 并报告配置加载失败。 | AST 一致，现有管理入口用例通过。 |
| 历史材料失效引用 | `.scratch/refund-agent-all-tech-demo/order-id-extraction-research.md:22` 的两个链接引用已移动的路径。引用改为可复核的 2026 年 11 月 20 日历史提交和现行项目规格。 | `git ls-tree -r 73d54c5 -- order_flow.py mcp_service/orders/query.py` 返回两个历史路径。遍历跟踪 Markdown 中的相对文件链接，零失效。 |

| 实际执行命令或入口 | 覆盖路径与预期 | 实际 |
| --- | --- | --- |
| `.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short` | 配置、交互和单条消息模式、Mem0／线程池初始化故障、排队和正常退出、`--history`、`--init-checkpoints`、管理命令、MCP、政策、退款和 checkpoint 本地契约。预期全绿。 | 整改前 311 项通过，耗时 52.51 秒。注释批次 311 项通过，耗时 51.66 秒。最终复验 311 项通过，耗时 51.36 秒。 |
| `.venv/Scripts/python.exe -X utf8 test/verify_mcp_protocol.py` | 本机独立探针、Streamable HTTP、结构化回执以及会话和 HTTP 客户端退出。 | 退出码 0，`structured_result=valid`、`client_context_exited`。 |
| `.venv/Scripts/python.exe -X utf8 test/launch_with_config.py mcp_service.server <临时完整配置>` | 使用本机临时端口启动正常 MCP 入口。未认证返回 HTTP 401，认证后能发现 `McpToolName` 的四个工具。 | 全部断言通过。没有调用外部服务或执行写入工具。 |
| `publish_policy.main()`，传入 `--config <临时完整配置> --source policy/refund-policy-1.1.md --version 1.1 --publisher local-test --qualification unchanged` | 通过本地 Python 标准输入脚本调用命令入口。使用临时目录库名和实际政策原件，替身目录返回已生效修订 3。应沿用实际发布处理，跳过向量写入并释放连接。 | 使用指定库名，返回 `already_activated` 和修订 3，未打开向量后端，连接池释放一次。 |
| `.venv/Scripts/python.exe -X utf8 -m compileall -q cli.py manage.py publish_policy.py config implementations interfaces mcp_service model repositories test utils workflows` | 语法编译。 | 退出码 0。 |
| `.venv/Scripts/python.exe -m pip check` | 已安装依赖一致性。 | 退出码 0，无损坏依赖项。 |
| `git diff --check`、`git diff --cached --check` | 工作区和索引差异的空白错误。 | 检查均通过。 |

## 四、未验证的真实入口

使用 `.venv/Scripts/python.exe -X utf8 -` 加载发布配置，对端口各尝试一次 TCP 连接，预算 3 秒。MySQL、Qwen、Embedding、Reranker、Milvus 均超时，MCP 返回本机连接拒绝。随后按用户指示仅执行本地测试。

| 真实路径 | 状态及剩余验收 |
| --- | --- |
| CLI 对话、单条消息、查单、资格补号、政策咨询、模拟退款及结果核对 | 未验证。集群下需走完整 Qwen、MCP、MySQL 链路。 |
| `--history`、`--init-checkpoints`、管理 `init`／`seed`／`reset` | 未验证。需隔离 MySQL，复验完整配置读取、依赖初始化、正常结果与资源释放。 |
| 政策发布、独立 MCP 检索及故障降级 | 未验证。需实际目录库、Embedding、Reranker、Milvus，并使用隔离库和集合。 |
| Mem0 候选提取、核对、生效和跨进程召回 | 未验证。需真实 Qwen、MySQL、Milvus 与隔离前缀，按顺序复验本轮答复和后续生效。 |
| 自动会话压缩、维护关闭旧提交与办理恢复 | 未验证。ADR-0005 和 ADR-0007 分别定义了处理约定。当前 CLI 和 `manage.py` 未提供完整的正常入口验收证据。见待确认项 4。 |

## 五、待确认的契约

1. **完整配置与旧部署。** `AGENTS.md:285` 和 `config/__init__.py:137` 起要求完整配置。`.scratch/model-config-refactor/spec.md:17` 起仍承诺精简部署和逐项字段验证，`.scratch/managed-executors/spec.md:44` 起仍允许维护入口省略记忆池。`publish_policy.py:35`、`implementations/policy/backend.py:39`、`mcp_service/server.py:309` 还有针对旧形状的判断或资源回退。自动审批拒绝了删除补丁，原因是该改动涉及配置契约、失败表现和 MCP 目录库选择。请选择以当前完整配置为准并同步旧规格及消费层，或明确仍须支持的旧部署、允许省略或显式 `null` 的字段和默认值、故障行为。分别从 CLI 四种模式、MCP、管理和发布入口验收，覆盖同库／独立目录以及只读／写入配置。
2. **普通查单计划。** `workflows/refund_nodes.py:152` 仍调用模型生成唯一查单步骤并校验返回。`.scratch/refund-agent-all-tech-demo/issues/04-read-own-order-end-to-end.md:22` 及第 24 行把实际计划和拒绝非法模型计划纳入教学验收。请选择由程序直接构造计划并调整验收，或保留模型规划作为明确的教学例外。验收同一订单、同一工具权限、结果不变、零退款写入，并核对模型调用次数、计划事件和 checkpoint 路由。
3. **管理命令故障提示。** `manage.py:75` 附近对 `init`、`seed`、`reset` 只返回统一失败文案。请选择保留通用用户文案并补安全日志，或在文案中增加命令阶段和异常类型。注入初始化、SQL 和回滚失败，检查退出码、诊断脱敏与事务行为。
4. **规划中的会话和退款维护能力。** 请明确 ADR-0005 的自动摘要，以及 ADR-0007 原提交关闭后的恢复，哪些仍属于本次要补齐的交付行为，哪些继续作为独立工单。涉及会话压缩、历史记录及退款持久状态时，分别用隔离的长会话、未决提交、迟到请求和重启场景验收。

## 附录　复合条件原始位置

行号以本次开始检查时的工作区为准。这些文件的执行语义均由 AST 对照复验。

| 文件 | 原始行号 |
| --- | --- |
| `implementations/policy/answer.py` | 59、85 |
| `implementations/policy/backend.py` | 116、136、163 |
| `implementations/policy/catalog.py` | 53 |
| `implementations/policy/eligibility.py` | 66、137、161、168、347、386、396、410 |
| `implementations/policy/evidence.py` | 16、34、42 |
| `implementations/policy/publish.py` | 55、62、72、91、103 |
| `implementations/policy/source.py` | 25 |
| `implementations/refund/demo_data.py` | 102 |
| `implementations/refund/execution.py` | 60、70、104、123、217 |
| `implementations/refund/intent.py` | 120、155、207、263、290、382、404、416 |
| `implementations/refund/investigation.py` | 172、180、213、256 |
| `implementations/refund/mem0_order_preferences.py` | 145、200、257 |
| `implementations/refund/order_preferences.py` | 79、98、174、194、206、238、256、271、290、349、373、494、529、590、688、714 |
| `implementations/refund/transactions.py` | 34、67 |
| `manage.py` | 23 |
| `mcp_service/server.py` | 101、170、259 |
| `model/orders/query.py` | 55、67 |
| `model/policy/evidence.py` | 83 |
| `model/refund/flow.py` | 160 |
| `model/refund/intent.py` | 35、50、65 |
| `utils/mcp_client.py` | 106 |
| `utils/mysql_lock.py` | 44 |
| `utils/qwen_client.py` | 45 |
| `utils/vectors.py` | 11 |
| `workflows/refund_nodes.py` | 73、85、132、155、243、257、290、419、482、493、561、601、612、626、671、703、729 |
| `workflows/refund.py` | 124 |
