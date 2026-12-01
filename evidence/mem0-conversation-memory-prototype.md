# Mem0 原生提取与跨会话应用原型实测

2026-11-30（Asia/Shanghai）。使用 Mem0 OSS `mem0ai==2.2.1`、项目配置的 `Qwen/Qwen3-8B` 和 `BAAI/bge-m3`，以及 Milvus 3.0.2。每次运行创建随机命名的强一致集合和临时 SQLite 历史。全部消息、消费者和物流事实均为合成数据。

## 上下文窗口

Mem0 默认提取提示词配上一条短请求时，Qwen 实测输入占 8012 token。项目配置允许生成 512 token，Qwen 因超过 8192 token 上下文窗口返回 HTTP 400。实测命令仅为原型把生成上限改为 128，保留 SDK 默认提示词，使用温度 0、关闭思考输出。接入前仍需按生产输入长度验证窗口余量，尤其是 SDK 附加近期消息和已有记忆的情况。

## 原生提取

| 场景 | 实际提交 | 原生提取结果 |
| --- | --- | --- |
| 明确的长期请求 | 用户「以后遇到物流延误都先讲原因。」 | 两次都保存一条英文候选，完整保留长期意愿、物流延误条件和原因优先。 |
| 同会话确认 | 助手「以后遇到物流延误，也先讲原因吗？」和用户「是。」 | 模型返回空列表。两条输入仍保存到 SQLite。 |
| 带用户最初表达的确认 | 用户「遇到物流延误时，我平时更关心原因。」、助手确认问题和用户「是。」 | 提取出两条候选。一条只保留用户关心原因，遗漏了先讲这一顺序。另一条把未来先讲原因表述成用户的动作。原型未启用这两条。 |
| 通用规则含例外 | 用户「以后查物流先讲结果，但延误时先讲原因。」 | 保存一条英文候选，保留默认先讲结果和延误先讲原因。 |
| 单轮要求对照 | 用户「这次先讲原因。」。原型直接提交以观察 SDK 行为，拟议生产流程会跳过提交。 | 模型返回空列表。输入仍保存到 SQLite。 |

日志包含实际提交的角色和内容、SDK 渲染给模型的用户提示、模型原始输出、候选 ID 和历史记录。本组样本每次使用独立的合成作用域，读取历史和已有记忆的两段提示为空。试验覆盖新候选的原生提取，历史串入场景需要单独验证。[实测原始记录](mem0-conversation-memory-prototype.json)

## 新会话回读与条件判断

在单独一次明确长期请求的复测中，将通过人工语义核对的候选文本作为原型夹具。原型只在提取文本和夹具完全匹配时，把本次真实写入的候选 ID 记为生效。另一个 SDK 实例使用独立 SQLite 文件，按同一消费者从 Milvus 回读，后续答复仅使用生效 ID。异消费者读取为空。

| 模拟物流事实 | 新会话答复 |
| --- | --- |
| 已延误，原因是天气影响 | 延误原因：天气影响。包裹目前延误。 |
| 未延误 | 包裹目前正常运输。 |
| 已延误，原因未知 | 延误原因：暂未查到。包裹目前延误。 |

本原型用人工核对和进程内生效状态验证行为。生产版的自动语义核对、生效状态持久化、答复完成事件和真实物流接入仍待验证。原型页回放实测结果，提供自由试用和按场景演示。[交互原型](../.scratch/mem0-conversation-memory/prototype.html)

## 复测

从仓库根目录执行。脚本复用项目配置，外部服务需要可达。运行结束逐个确认原型集合已删除，临时 SQLite 目录已释放。

```powershell
$probeDir = Join-Path ([System.IO.Path]::GetTempPath()) ('order-demo-mem0-' + [guid]::NewGuid().ToString('N'))
py -3.11 -m venv $probeDir
$probePython = Join-Path $probeDir 'Scripts/python.exe'
& $probePython -m pip install -c requirements-protocol.txt 'mem0ai==2.2.1' 'pymilvus==2.6.17'
$probeOutput = Join-Path $probeDir 'native-extraction.json'
& $probePython -B -u -X utf8 test/prototype_mem0_conversation_memory.py --max-tokens 128 --output $probeOutput
$activationOutput = Join-Path $probeDir 'activation.json'
& $probePython -B -u -X utf8 test/prototype_mem0_conversation_memory.py --max-tokens 128 --case explicit --review evidence/mem0-conversation-memory-prototype.json --output $activationOutput
```
