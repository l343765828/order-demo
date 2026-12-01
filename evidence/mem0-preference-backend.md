# Mem0 偏好后端隔离验证

验收日期为 2026-11-30（Asia/Shanghai）。验证内嵌 Mem0 OSS SDK 能否复用项目配置中的 Milvus 和 BGE-M3 Embedding 服务。所有偏好值和消费者编号均为合成数据。每轮创建随机命名的隔离集合与临时 SQLite 历史文件，关闭 SDK 遥测。读写各用一个 SDK 实例。

## 复测命令

在仓库根目录执行，使用独立虚拟环境安装 Mem0 基础包和项目锁定的 Milvus 驱动。

```powershell
$probeDir = Join-Path ([System.IO.Path]::GetTempPath()) ('order-demo-mem0-' + [guid]::NewGuid().ToString('N'))
py -3.11 -m venv $probeDir
$probePython = Join-Path $probeDir 'Scripts/python.exe'
& $probePython -m pip install -c requirements-protocol.txt 'mem0ai==2.2.1' 'pymilvus==2.6.17'
& $probePython -m pip check
& $probePython -B -u -X utf8 test/verify_mem0_preference_backend.py
& $probePython -B -u -X utf8 test/verify_mem0_preference_backend.py --strong-consistency
```

脚本默认读取项目配置，也可用 `--config` 传入现有环境的配置文件。默认一致性是对照组，复现立即读取旧值时会以退出码 1 结束。

## 实测结果

| 检查 | 结果 |
| --- | --- |
| Python 依赖 | `mem0ai 2.2.1`、`pymilvus 2.6.17`、`openai 3.55.1`、`pydantic 2.14.3` 同时安装，`pip check` 通过。 |
| 现有服务 | Milvus 服务端返回 `3.0.2`。Embedding 启动后，项目配置地址直连返回 HTTP 200 和 1024 个有限浮点数。SDK 用同一服务完成写入所需的向量化。 |
| 默认一致性 | 集合一致性为 `2`（Bounded）。把同一条偏好从 `brief` 改成 `detailed` 后，独立读取实例立即读到 `["brief"]`，脚本退出码为 1。该现象在服务恢复后可重复。 |
| 强一致性 | 集合一致性为 `0`（Strong）。同一操作立即读到 `["detailed"]`，删除后立即读到 `[]`。按消费者和偏好键过滤时，另一消费者及另一偏好键的合成记录均可正常读取。脚本退出码为 0，连续两次通过。 |
| 并发新增 | 对同一消费者和偏好键并发调用两次原始 `add(infer=False)`，写入不同的详略值。强一致读取确认得到两个不同记录 ID。接入必须处理该并发场景，确保只有一个当前值。 |
| 隔离资源 | 脚本逐次确认本轮创建的集合已清理，临时 SQLite 目录随本轮结束释放。诊断期间的两个本地 K8S 转发均已关闭。 |

## 通过范围

现有两项基础设施可用于内嵌 SDK 的偏好读写。实际应用中的并发唯一、故障后的重试和 CLI 联验留待接入实现。本次验证只操作隔离集合，应用的偏好后端、配置和目标开发数据未改动。
