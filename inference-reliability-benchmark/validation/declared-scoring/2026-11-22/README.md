# 声明式评分 Linux/GPU 验收

通过 `lab-s` 的跳板连接在 airr20 上安装 Harness 0.4.7、Benchmark 1.9.0 的 wheel，使用独立 Python 3.12.3 环境执行测试与 GPU 用例。安装包 SHA-256 与交付件一致，安装后的 30 个 Harness 文件、28 个 Benchmark 文件逐字节匹配 wheel。[包内容核对](installed-files.json) · [依赖版本](installed-packages.json)

本页分数保留安装包当时的原始输出。[资源计分口径诊断](../resource-audit-2026-11-23/README.md)确认窗口速率等权聚合和 socket 混合计数存在问题；执行及复算成功不等同于这些指标的测量口径正确。SGLang `device_transfer` 的失败受速率聚合错误影响，vLLM `storage_io` 按时长重算仍超限，`network` 须修正采样后复测。

## Linux 测试

| 套件 | 结果 | 跳过 |
|---|---:|---:|
| Harness | 94/94 | 0 |
| Benchmark | 56/56 | 0 |

Windows 下跳过的十一项均已在 Linux 执行通过，包括八项 `LinuxOwnershipTests`、进程资源作用域采样、资源与硬链接计数，以及部署复用、重启和隔离测试。原始输出保存每个测试的完整名称及结果。[Harness 测试记录](unittest-harness.log) · [Benchmark 测试记录](unittest-benchmark.log)

## GPU 用例与真实分数

SGLang 使用 GPU 4、5，Qwen3-30B-A3B-FP8、TP=2；vLLM 使用 GPU 6、7，Llama 3 8B、PP=2。部署由安装包中的正式模板派生，模型、代码提交、启动参数与资源范围保存在各自的 `deployment.yaml` 和 `inputs/`。

| 引擎 | `c2-request-queue-drain` | `c2-kv-high-watermark` | 多项计分 | 总分 | 未通过项 |
|---|---:|---:|---:|---:|---|
| SGLang | 1/1 | 1/1 | 17/18 | **19/20** | `device_transfer` |
| vLLM | 1/1 | 1/1 | 16/18 | **18/20** | `storage_io`、`network` |

多项用例使用 `sustained-load-stability` 的负载与判据，按 120 秒配置运行。现场仅填写资源作用域，并将 ID 改为安装包清单中不存在的 `authored-sustained-stability`。十八个评分项来自 YAML 的 `metadata.scoring.criteria`。三个用例均通过文件路径直接提交，未登记新 ID 或修改评分代码。评分阈值保持不变，未通过项按实际观测计零分。

两场持续负载的计划、实发和完整交付均为 120 条。SGLang 收束用时 124.34 秒，取得 69 次资源样本；vLLM 收束用时 120.11 秒，取得 71 次资源样本。所有评分项都有确定的布尔结果，无未决项。

未通过项的原始计数经用例表达式计算为下列窗口统计，均触发既定的“连续三窗增长超过 20%”规则：

| 引擎与评分项 | 统计字段 | 基线 | 120% 阈值 | 最长连续超限窗数 |
|---|---|---:|---:|---:|
| SGLang `device_transfer` | `device_transfer`，发送速率 B/s | 67,643,600.16 | 81,172,320.19 | 8 |
| SGLang `device_transfer` | `device_receive`，接收速率 B/s | 83,845,726.08 | 100,614,871.29 | 8 |
| vLLM `storage_io` | `storage_io`，写入速率 B/s | 3,811.00 | 4,573.20 | 5 |
| vLLM `network` | `network_buffer`，`socket_bytes` 的窗口均值 | 1,895.83 | 2,275.00 | 5 |

统计位于各原始结果的 `record.runs.resource_values[0].output`，逐次计数与时间位于 `record.runs.sample`。上表保留各项实际判分，不据此改动预算。

[独立核验](independent-verification.json)逐一确认原十一项 Linux 测试通过，并直接按六份 JSON 的声明计分，未调用生产评分函数；每个引擎的十九项资源统计也从原始采样重新计算，窗口、基线、峰值、增量和连续超限窗数均与归档一致。[统计表达式复算](transform-recalculation.json)使用归档实参重新执行 `resource_values`、`service_values` 的 jq 表达式，结果与运行时输出完全一致。

## 执行、归档与复算

每个引擎都使用安装包的真实命令完成以下检查：

1. `reliability-harness operations` 导出本次部署的操作契约，`reliability-benchmark validate` 校验外部 YAML。
2. `reliability-benchmark run` 顺序执行三条用例，每场保存三份用例结果、`session.json` 和 `score.json`。两场共六份记录的 `record.error` 均为 `null`。
3. 结果通过 Schema 校验，`record.metadata` 与该次输入的声明一致。普通用例各计一分，改名后的多项用例仍计十八分。
4. Python `replay` 与真实 `reliability-harness replay` CLI 均从归档复算，输出与原结果完全一致。Benchmark 从归档 `record.metadata` 重新计算的分数与 `score.json` 一致。
5. 两次会话均释放全部受管进程，`remaining: 0`。独立检查确认两个借用容器分别只剩初始 `sshd` 和 `sleep`，GPU 4–7 回到各 17 MiB。[释放检查](release-check.json)

| 内容 | SGLang | vLLM |
|---|---|---|
| 部署与输入 | [deployment.yaml](sglang/deployment.yaml)、[inputs](sglang/inputs) | [deployment.yaml](vllm/deployment.yaml)、[inputs](vllm/inputs) |
| 包版本与输入摘要 | [manifest.json](sglang/manifest.json) | [manifest.json](vllm/manifest.json) |
| 运行与评分 | [session.json](sglang/suite/session.json)、[score.json](sglang/suite/score.json) | [session.json](vllm/suite/session.json)、[score.json](vllm/suite/score.json) |
| 多项用例原始记录 | [03-authored-sustained-stability.json](sglang/suite/03-authored-sustained-stability.json) | [03-authored-sustained-stability.json](vllm/suite/03-authored-sustained-stability.json) |
| CLI 重放结果 | [replayed](sglang/replayed) | [replayed](vllm/replayed) |
| 链路检查 | [verified.json](sglang/verified.json) | [verified.json](vllm/verified.json) |

## 复跑入口

安装 [wheels](wheels) 中的两个包，准备归档部署所用的容器、模型和空闲 GPU。现场命令见 [driver-sglang.log](driver-sglang.log)、[driver-vllm.log](driver-vllm.log)，验收程序为 [run_gpu.py](../run_gpu.py)：

```sh
python validation/declared-scoring/run_gpu.py --engine sglang --output-dir /tmp/scoring-sglang-new
python validation/declared-scoring/run_gpu.py --engine vllm --output-dir /tmp/scoring-vllm-new
```

输出目录须不存在。程序在执行、归档、复算或释放不符合约定时失败；指标未通过仍保存真实分数。完整测试输入和 wheel 保存在 [linux-input.zip](linux-input.zip)，测试与 GPU 作业命令记录于 [status.json](status.json)。[环境预检](preflight.json) · [原始文件摘要](evidence-manifest.json)
