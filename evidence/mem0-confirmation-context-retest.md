# Mem0 同会话确认与上下文复测

2026-11-30（Asia/Shanghai）。服务的健康检查与真实聊天请求均返回 HTTP 200，模型名均为 `Qwen/Qwen3-14B`。仓库的 `config/local.json` 仍填写 `Qwen/Qwen3-8B`，本轮使用临时配置指定 14B。部署通过超长请求返回了 8192 token 的上下文上限。

## 提取结果

在 Qwen3-14B 上复用第九轮系统提示词，SHA-256 为 `8cdc74b1faf1401f56d1b83538038cc536d013f3d7cdeee612e98101b3543c3f`。继续通过 Mem0 OSS 2.2.1 的 `Memory.add(infer=True)` 完成消息组装、提取和落库。模型先区分直接设置、同会话确认、拒绝和其他表达。直接设置需要逐字引用用户最新一句中明确要求未来采用某种答复方式的原文。同会话确认保留被明确接受的答复方式及其适用条件。

| 场景 | 用例数 | 原始输出与实际写入 |
| --- | ---: | --- |
| 直接长期请求 | 2 | 直接设置均带有准确的用户原话。物流延误条件完整，通用规则与延误例外保存在同一条候选。 |
| 同会话肯定 | 4 | 只传确认问答、附习惯原话、无条件答复、账单场景均正确识别为确认。每例写入一条保留场景和答复顺序的偏好。 |
| 拒绝 | 2 | 物流和账单的拒绝均返回空候选。 |
| 其他表达 | 4 | 转问、未经确认的习惯、单次要求和单独一句「是」均返回空候选。 |

12 个样本均正常结束，模型原始候选与独立 SDK 实例回读的候选一致。第九轮在 8B 的同组回归中通过 9 个样本，剩余三处均是确认或原话字段的误判。切换到 14B 后使用同一版提示词，12 个样本全部通过。完整提示词、早期尝试和模型原始响应见记录。 [实测记录](mem0-confirmation-context-retest.json)

## 跨会话生效

原型对明确请求、确认问答、附习惯原话的确认分别重跑一次。人工核对后按实际写入的候选 ID 设置进程内生效状态，由使用另一 SQLite 历史文件的 SDK 实例按消费者回读。3 个场景均通过，异消费者读不到候选。模拟物流数据下，已延误且原因已知时先讲原因，未延误时按默认顺序，已延误但原因缺失时先说明原因暂未查到。

## 上下文余量

固定本轮确认问答，由 Mem0 读取隔离 SQLite 的近期消息和隔离 Milvus 的已有记忆。表中 14B 计数来自实际推理响应。5 组请求均预留 512 个输出 token，返回 HTTP 200 且完整结束，确认字段和提取结果均正确。默认提示词对照来自此前 8B 服务的实测。

| 近期消息 | 已有记忆 | 默认提示词输入 token（8B） | 最终提示词输入 token（14B） | 14B 扣除 512 个输出 token 后的余量 |
| ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 8018 | 683 | 6997 |
| 4 | 0 | 8090 | 755 | 6925 |
| 0 | 3 | 8091 | 756 | 6924 |
| 4 | 3 | 8163 | 828 | 6852 |
| 10 | 10 | 8437 | 1102 | 6578 |

余量适用于这组合成历史。生产接入仍需明确允许的输入长度、自动核对规则和生效状态的持久化。当前原型在进程内覆盖固定版本 SDK 的提取系统提示词，以人工语义核对和模拟物流事实验证跨会话行为。

## 复测

沿用[隔离环境安装步骤](mem0-conversation-memory-prototype.md#复测)。在仓库根目录执行，`$probeDir` 和 `$probePython` 沿用安装步骤。临时配置随命令结束删除，运行结束检查随机命名的 Milvus 集合和临时 SQLite 文件。

```powershell
$evidencePath = 'evidence/mem0-confirmation-context-retest.json'
$record = Get-Content -Raw -LiteralPath $evidencePath -Encoding UTF8 | ConvertFrom-Json
$probeSystem = Join-Path $probeDir 'mem0-system-prompt.txt'
$probeConfig = Join-Path $probeDir 'mem0-config-14b.json'
[IO.File]::WriteAllText($probeSystem, $record.final.system_prompt, [Text.UTF8Encoding]::new($false))
$settings = Get-Content -Raw -LiteralPath 'config/local.json' -Encoding UTF8 | ConvertFrom-Json
$settings.qwen.model = $record.final.deployment_probe.service_model
[IO.File]::WriteAllText($probeConfig, ($settings | ConvertTo-Json -Depth 20), [Text.UTF8Encoding]::new($false))
try {
    $caseArgs = foreach ($name in $record.final.regression.probes.case) { '--case'; $name }
    $regressionOutput = Join-Path $probeDir 'mem0-regression-14b.json'
    & $probePython -B -u -X utf8 test/prototype_mem0_conversation_memory.py --config $probeConfig --max-tokens 128 --system-prompt $probeSystem --output $regressionOutput @caseArgs
    if ($LASTEXITCODE -ne 0) { throw '提取回归失败' }
    $activationOutput = Join-Path $probeDir 'mem0-activation-14b.json'
    & $probePython -B -u -X utf8 test/prototype_mem0_conversation_memory.py --config $probeConfig --max-tokens 128 --system-prompt $probeSystem --case explicit --case confirmed --case confirmed_with_habit --review $evidencePath --output $activationOutput
    if ($LASTEXITCODE -ne 0) { throw '跨会话试跑失败' }
    $contextOutput = Join-Path $probeDir 'mem0-context-14b.json'
    & $probePython -B -u -X utf8 test/prototype_mem0_conversation_memory.py --config $probeConfig --max-tokens 512 --measure-context --system-prompt $probeSystem --output $contextOutput
    if ($LASTEXITCODE -ne 0) { throw '上下文测量失败' }
} finally {
    Remove-Item -LiteralPath $probeConfig
}
```
