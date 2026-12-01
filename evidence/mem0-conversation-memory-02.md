# 02 打通明确长期请求到跨会话查单

验收日期为 2026-12-01（Asia/Shanghai）。工单 01 的四项验收通过，首次开工基线为 287 项测试全部通过。工单 02 通过隔离入口注入 Mem0 后端。两条偏好设置路径在确认和生命周期验收完成后一起启用。[工单 02](../.scratch/mem0-conversation-memory/issues/02-activate-explicit-order-preferences.md) · [前置验收](mem0-conversation-memory-01.md)

## 续做后的验证

从当前工作区复跑原错例。Qwen/Qwen3-14B 和 BAAI/bge-m3 均返回 HTTP 200，Embedding 返回 1024 维。Milvus 实测 `3.0.2`。MySQL 连接后首条显式查询执行 `SELECT VERSION()`，返回 `8.0.46`。隔离 Python 环境使用 Mem0 OSS `2.2.1`，`pip check` 通过。第六轮版本真实 CLI 再现原始授权 `always/always`，原生候选保留了条件及位置，程序在授权检查处停止发布。

| 轮次 | 单轮变更 | 真实模型结果 |
| --- | --- | --- |
| 7 | 用成对完整示例说明「P 时」只对满足 P 的订单生效 | 原话和原生候选均为 `always/never`，独立新会话顺序正确。真实 CLI 的混合和指代场景在 `same_position` 被误拒，口语同义句重放也复现。 |
| 8 | 分别从授权和候选读出订单号与下一项，按事实含义比较 | 混合、指代、口语三个正例通过，漏位置拒绝。改写边界复测发现含糊条件被误当成未发货，发布被错误放行。 |
| 9 | 让范围分类摘录当前文本中的未发货条件，程序验证出处 | 含糊条件及内嵌指令拦截，合法引号内状态保留。两种仓库积压样本复现额外条件被吞并并误发布。 |
| 10 | 将能由发货状态证明的条件与额外原因或例外分开判断 | 21 项范围及 20 项发布断言符合预期。仓库积压、冷链等待和跨境例外均拦截。实付金额等价候选仍能发布。 |
| 11 | 从候选抽取订单号后第一项，程序检查首批支持的事实项 | 最终 23 项范围和发布断言均通过，另有 6 项走真实识别的含糊、引用、合法引号和正常对照通过。实付金额候选三项等价判断为真，因抽取项为 `paid_amount_fen` 被明确拒绝。颠倒次序误判 `same_scenario`，错误锚点误填候选展示项，两例均因 `same_position=false` 正确拒绝。补测两组授权和候选都紧接支付状态的表达，抽取项分别为空及 `payment_status`，均未发布。同批正常正例通过。 |

按项目约定由 Astra `max` 每轮确定假设并复核结果，Sol `xhigh` 在隔离副本用真实模型复测。记录了提示词、实际模型配置、请求输入、原始结构化响应和发布结果。两个代码审查子代理交付了规范和规格初审，最后一次补充审查因工具权限中断，修订由主会话复核。[续做实测日志](mem0-conversation-memory-02-resume-prompt.json)

定向测试 **55 项通过**，全量回归 **293 项通过**，mypy **17 个源文件通过**。CLI Host 测试先复现新增契约缺失导致拒绝正常授权，再验证正常授权、模型提供非原文依据以及范围外事实项的发布结果。适配器测试覆盖生效回执丢失后的权威记录读取，以及权威读取也超时时的未知提交状态。

最终复用 `test/verify_order_preference_activation.py`，退出码为 `0`，**34 轮真实 CLI、43 项具名断言**全部通过。Mem0 候选集合和生效集合实测为强一致。隔离数据库和集合在退出时释放。[CLI 原始输出和存储快照](mem0-conversation-memory-02-resume-cli.json)

- 消费者原话、Mem0 原生提取、语义核对、保存和新进程查单贯通。等价改写和带指代授权也分别保存并读回。混合消息本轮先报实付金额，后台只收到长期分句。普通查单、重复临时要求、引用、转述、举例和验收用敏感信息未触发提取。
- 漏条件在候选范围核对处拦截，漏位置由比较结果 `same_position=false` 拦截。带原因或跨境例外的原话在授权范围处停止，候选保留或删掉例外均不能放行。只有模糊状态的授权即使配有明确的未发货候选，也未发布。首批范围外的实付金额候选经核对后由展示项门槛拒绝。
- 空提取、含糊候选、提取超时、待确认向量写入后历史保存失败及生效标记前超时均未发布。失败前后的生效记录一致，保留两条不可召回的待确认记录，另一会话继续按原偏好答复。
- 直接查单和包含编号的自然续问使用偏好。只有口语指代时按既有查单契约追问编号，补号后实际召回偏好。已发货、缺少发货状态、召回异常和无效排序沿用默认展示。退款资格保留结论、依据和「模拟」，另一消费者无法召回该偏好，退款提交为零。

规范复核通过 Mem0 SDK 回执的具名模型读取归属及发布状态，公共函数释放已打开的实体 Milvus 客户端，排序输入由模型序列化。提示词中的业务枚举引用现有定义，四份模板渲染文本和 Mem0 系统提示词与实测版本逐字一致。

发布前已确认的失败保留当前生效记录。更新生效标记后若只丢回执，程序读取 Mem0 权威标记核对。若该读取也超时，会记录内部「发布结果待核对」事件。恢复读取后，召回以实际写入的权威标记为准，已有记录不受影响。

## 前六轮记录

### 验证命令

```powershell
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_order_preference_activation.py --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test/test_order_flow.py test/test_order_preference_activation.py test/test_refund_submission.py --tb=short
.venv/Scripts/python.exe -X utf8 -m pytest -q test --tb=short -o faulthandler_timeout=30
.venv/Scripts/python.exe -X utf8 -m mypy --no-incremental --ignore-missing-imports --check-untyped-defs cli.py config/limits.py implementations/orders/reply.py implementations/refund/host.py implementations/refund/intent.py implementations/refund/investigation.py implementations/refund/execution.py implementations/refund/order_preferences.py implementations/refund/order_preference_prompts.py implementations/refund/mem0_order_preferences.py interfaces/refund/order_preference.py model/orders/query.py model/orders/presentation.py model/refund/order_preference.py utils/mem0_client.py workflows/refund.py workflows/refund_nodes.py
```

隔离环境安装并联验：

```powershell
$orderPreferenceRuntime = Join-Path ([System.IO.Path]::GetTempPath()) ('order-preference-02-' + [guid]::NewGuid().ToString('N'))
.venv/Scripts/python.exe -m venv $orderPreferenceRuntime
$orderPreferencePython = Join-Path $orderPreferenceRuntime 'Scripts/python.exe'
& $orderPreferencePython -m pip install -r requirements-protocol.txt 'mem0ai==2.2.1'
& $orderPreferencePython -m pip check
$preferenceConfig = Join-Path $env:LOCALAPPDATA 'agent-order-demo/development.json'
& $orderPreferencePython -B -X utf8 test/verify_order_preference_activation.py --config $preferenceConfig --evidence evidence/mem0-conversation-memory-02-cli.json
```

验收配置从开发配置取 MySQL 连接信息，从 `config/local.json` 取真实模型和向量服务配置。连接 MySQL 后首条语句为 `SELECT VERSION()`，实测 **8.0.46**。隔离服务使用 `Qwen/Qwen3-14B`、`BAAI/bge-m3`、Mem0 OSS 2.2.1 和 Milvus 3.0.2，候选和已生效记录使用独立集合，集合一致性实测为 Strong。

### 测试先行与排障

- 起初，Host 入口用例因尚无偏好存储接入参数而失败。接入后，用例核对答复先保存并输出，随后提取候选，新会话能按已核对并保存的顺序答复。订单状态缺失用例先在 MCP 解码入口失败，修正后保留已取得的事实。资格和办理继续要求完整事实。
- 真实 14B 的独立长期请求曾被既有业务意图识别为政策咨询。已校验的长期原话覆盖本轮完整消息时，由 Host 直接应答。局部原话仍交给正常业务入口。
- Mem0 原生系统提示词在模型线程和主线程均复现 HTTP 400，服务错误指向上下文与输出预留长度。隔离入口沿用已有原型的精简系统提示词方法，仍通过 `add(infer=True)` 提取和持久化候选。
- 认定临时优先项的首轮候选修正了只有长期要求时误填临时字段的偏差，但对同轮双期限漏填临时项。第二轮补充不同事实项的完整双期限示例。实测发现带引号的引用及明确转述前缀可以被模型误认，程序核对原话所在语境后阻止提取。
- 第三轮重放两次临时调整后的同一会话历史。原提示词误将过去的 `paid_amount_fen` 用于本轮自然续问，候选修正该字段。真实 CLI 续问观察到召回并恢复发货优先。同一会话当前明确要求先报模拟退款状态时，模型也能识别当轮字段。
- 第四轮的候选文本对照修复漏位置，也保留了等价改写的通过结果。漏条件、未发货原因和跨境例外仍被错误批准。第五轮追加分来源证据后，程序通过字面出处拦截了模型凭空补回的候选例外，但模型仍将「查单时」认成适用条件，也漏报仓库积压和跨境例外需要的事实。
- 第六轮分别对授权原话与候选做独立的适用范围分类。仓库条件及跨境例外的隔离模型对照被拦截。真实 CLI 的有效原话「以后查到订单未发货时，把发货状态放在订单号后第一项。」被 14B 返回 `when_unshipped=always`、`when_shipped=always`。程序按首批范围拦截，没有发布记录。正例失败后，最终联验退出码为 1，隔离 MySQL 和 Milvus 资源已清除。工作区保留这一拒绝发布的版本，避免恢复会放过失真候选的版本。[六轮原始结果](mem0-conversation-memory-02-prompt.json) · [最终真实 CLI](mem0-conversation-memory-02-cli.json)

### 当时的验收结果与解除条件

- 最终代码的全量回归 **289 项通过**，mypy **17 个源文件通过**。隔离方案中已跑通真实 CLI 到 Mem0 原生提取、持久化及新进程查单的主路径。第六轮因有效授权被拒，最终版本的端到端正例未通过。
- 第四轮逐项实测运行了 26 轮真实 CLI。普通、引用、转述、举例、敏感内容不进入提取。连续临时要求各自生效，自然续问恢复已生效顺序，同轮临时与长期只提交长期原话。直接查单、已发货、缺发货状态、召回失败、非法排序及退款资格相关场景通过。另一消费者无法召回该偏好，退款提交为零。该轮仍出现漏条件和依赖仓库积压的候选生效，已有生效记录集合被污染，因此故障组不能整项验收通过。
- 未通过项目为最终版本的有效授权与等价候选贯通、缺条件和外部事实用例的独立核对，以及故障后已生效记录集合保持。继续实施需要在相同 14B 环境下确保有效未发货规则得到 `always/never`，无条件规则或依赖不可用事实的规则被拒绝。随后重跑完整 CLI 联验，以本轮的 26 轮场景和范围对照作为基线。工单 03 等待工单 02 实测通过。

### 仓库规范审查

按文档要求分别核对会话长度、模型和存储边界、固定标识与独立导入。会话超长时跳过偏好模型，校验 Mem0 的原始字段与消费主体。在展示和资格路径使用具名业务字段。隔离适配器可以独立加载，无需载入业务编排、工作流或 CLI。

### 工单规格审查

订单状态缺失验证从真实 MCP 回执解码处移除发货字段。独立原话的引用与字段名称内嵌引号分别处理。拟发布的记录先处于不可召回状态，确认基础写入后才标为生效。常规 CLI 启用、目标开发环境切换和旧数据清理留待已约定的正式切换。
