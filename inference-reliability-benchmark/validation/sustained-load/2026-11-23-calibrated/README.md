# 持续负载评分 Linux/GPU 验收

2026 年 11 月 23 日，通过 `lab-s` 在 `airr20` 安装 Harness 0.4.9 和 Benchmark 1.11.0，执行两条普通资源压力用例及一条改名、未登记 ID 的十八项计分用例。**SGLang 为 20/20，vLLM 为 19/20。** 执行、声明归档、评分、CLI replay、表达式重执行、独立复算及资源释放均完成。vLLM 唯一未得分项为 `host_memory`：其匿名内存基线未满足冻结的允许变化条件，结果为 `null`；没有将其记作正式评分阶段幅度超限。

## 安装包、部署与冻结输入

| 安装包 | SHA-256 |
|---|---|
| [Harness 0.4.9](wheels/inference_reliability_harness-0.4.9-py3-none-any.whl) | `626da395d31f9fe8828d96e445518091155ab8dda8fe302971d5e3d0eef71f77` |
| [Benchmark 1.11.0](wheels/inference_reliability_benchmark-1.11.0-py3-none-any.whl) | `44e713a0c192403459c4bf5e1e948245c71d4f635ac36ad56037373c92f0a9e0` |

Linux 验收使用独立 venv 中安装的 wheel，测试没有通过可编辑安装导入工作区源码。47 个交付 `.py`、`.yaml` 源文件与 wheel 内容逐字节一致，见 [source-wheel-match.json](source-wheel-match.json)。完整测试输入保存在 [linux-input.zip](linux-input.zip)。

| 引擎 | 模型与并行 | GPU | CPU 条件 | 正式部署 |
|---|---|---|---|---|
| SGLang | Qwen3-30B-A3B-FP8，TP=2 | 4、5 | 无有限 quota，effective cpuset 为 0–191 | [deployment.yaml](sglang/deployment.yaml) |
| vLLM | Llama 3 8B，PP=2 | 6、7 | `cpu.max = 800000 100000`，8 核配额 | [deployment.yaml](vllm/deployment.yaml) |

模板保留实际 `launch.git_commit`、启动参数和容器信息。正式资源目录为容器内 `/tmp/reliability-calibrated-20261123`，远端归档目录为 `/tmp/harness-calibration-IKlhzxsk/validation`。原始输入分别保存在 [SGLang inputs](sglang/inputs)、[vLLM inputs](vllm/inputs)，各自的 `manifest.json` 保存包版本和输入摘要。

正式运行之前完成了 600 秒固定负载观察、完整资源采样开关对照、三档高负载以及 vLLM 的 8→2→8 核配额对照。具体时间序列和覆盖边界见 [校准实测](calibration.md)。vLLM 持续上涨的匿名内存段没有作为正常波动样本校准。参数、用例 SHA-256 和冻结依据保存在 [rule-freeze.json](rule-freeze.json)，正式评分没有再调整规则。

本次用例预热 30 秒、采集基线 60 秒、正式计分 120 秒，停止发送后等待 30 秒收束；固定输入为 1 请求/秒、每请求预算 64 token。资源积累要求趋势与幅度同时满足，消耗速率及服务表现使用本次基线派生阈值，完整交付逐请求检查。CPU 按受管组每个 PID 的实际读点积分，backlog 从全部请求时间线计算。可执行公式和十八项反例见 [用例与评分说明](../../../doc/pressure-soak.md)。

## 正式得分

| 用例 | SGLang | vLLM |
|---|---:|---:|
| `c2-request-queue-drain` | 1/1 | 1/1 |
| `c2-kv-high-watermark` | 1/1 | 1/1 |
| `authored-sustained-stability` | 18/18 | 17/18 |
| 合计 | **20/20** | **19/20** |
| `failed` / `undetermined` | 0 / 0 | 0 / 1 |

三个用例均以外部 YAML 路径提交给正式 Benchmark CLI。`authored-sustained-stability` 来自包内持续负载用例，改名后没有登记到 Python 或套件清单。分母和逐项分数完全来自归档的 `metadata.scoring.criteria`。六份执行结果的 `record.error` 均为空。

| criterion | SGLang | vLLM |
|---|---|---|
| `host_memory` | `true`，1 | `null`，0 |
| `cpu` | `true`，1 | `true`，1 |
| `descriptors` | `true`，1 | `true`，1 |
| `tasks` | `true`，1 | `true`，1 |
| `storage` | `true`，1 | `true`，1 |
| `storage_io` | `true`，1 | `true`，1 |
| `network` | `true`，1 | `true`，1 |
| `device_memory` | `true`，1 | `true`，1 |
| `shared_memory` | `true`，1 | `true`，1 |
| `mappings` | `true`，1 | `true`，1 |
| `kernel_memory` | `true`，1 | `true`，1 |
| `conntrack` | `true`，1 | `true`，1 |
| `device_transfer` | `true`，1 | `true`，1 |
| `ttft` | `true`，1 | `true`，1 |
| `latency` | `true`，1 | `true`，1 |
| `output_gap` | `true`，1 | `true`，1 |
| `delivery` | `true`，1 | `true`，1 |
| `backlog` | `true`，1 | `true`，1 |

两场均计划、发送并完整交付 210 个请求。`load.ended_at - load.started_at` 分别为 SGLang 214.300088711 秒、vLLM 210.107273031 秒；后续收束采样另行记录。正式计分覆盖各自的 120 秒评分阶段。

### vLLM 的 `host_memory` 为何是零分

原始计算来自 [vLLM 持续负载记录](vllm/suite/03-authored-sustained-stability.json) 的 `record.runs.resource_values[0].output.host_memory`。单位为字节；下表小数作显示舍入，归档保留计算值。

| 字段或计算 | vLLM |
|---|---:|
| 六窗中位数 `baseline` | 4,767,646,037.333333 |
| `baseline_tau` | 1 |
| `baseline_amplitude` | 10,820,539.733333 |
| `baseline_stability_fraction` | 0.001 |
| 基线允许幅度 `abs(baseline) × baseline_stability_fraction` | 4,767,646.037333 |
| `baseline_stable` / `calibration_reason` | `false` / `baseline_unstable` |
| 最后评分窗口的累计 `amplitude` | 25,675,093.333333 |
| 正式增长阈值 `delta` | 238,382,301.866667 |
| 正式增长 `trigger` | `false` |

基线的趋势条件成立，累计幅度又超过约 4.77 MB 的允许值，因此本次未取得符合声明的基线：`available=false`，该 criterion 为 `null`，计零分且保留在分母中。正式累计幅度约 25.68 MB，小于约 238.38 MB 的正式增长阈值，不能把这个零分解释成正式幅度超限。该判定也没有给出内部内存泄漏的根因结论。

SGLang 对应 `baseline=6,333,281,962.667`、`baseline_tau=0`、`baseline_amplitude=461,482.667`，满足基线允许变化条件，正式阶段也未触发增长规则。见 [SGLang 持续负载记录](sglang/suite/03-authored-sustained-stability.json)。

### 目标进程 CPU

CPU 使用逐 PID 的 `cpu_seconds` 和 `cpu_sampled_at`，按实际时间积分到十秒窗口后求和。它不含容器内不属于服务 PGID 的采样辅助进程，也不使用容量上限作为正常消耗阈值。

| 引擎 | `baseline`（核） | 评分窗口最大值（核） | `threshold`（核） | 最长连续超限 |
|---|---:|---:|---:|---:|
| SGLang | 2.033319766 | 2.040584338 | 2.236651743 | 0 |
| vLLM | 1.977003011 | 2.004150178 | 2.174703312 | 0 |

## 测试、归档与复算

| 检查 | 结果 | 证据 |
|---|---|---|
| Linux 安装包 Harness 测试 | 100 项，18.850 秒，全部通过、零跳过；包含此前 Windows 跳过的 11 项 | [unittest-harness.log](unittest-harness.log) |
| Linux 安装包 Benchmark 测试 | 74 项，212.933 秒，全部通过、零跳过 | [unittest-benchmark.log](unittest-benchmark.log) |
| 持续负载源码专项测试 | 31 项，203.227 秒，全部通过 | [测试定义](../../../tests/test_stability_contract.py)、[完整用例及反例](../../../tests/test_sustained_load.py) |
| 六份正式记录 | Schema 校验、metadata 与输入一致、CLI replay 一致、从归档重新评分一致 | [SGLang verified](sglang/verified.json)、[vLLM verified](vllm/verified.json) |
| `kernel.transform` 重执行 | 全部归档实参重新执行，输出逐条一致 | [SGLang](sglang/transform-recalculation.json)、[vLLM](vllm/transform-recalculation.json) |
| 标准库独立数学复算 | 资源窗口、基线与规则、逐请求计时、请求区间 backlog、声明式分数均与正式归档一致 | [independent-observations.json](independent-observations.json)、[verify_observations.py](verify_observations.py) |
| 受控完整记录 | 22 份：正常 18/18；十八个单事实反例各 17/18；另含超时、身份变化、单项缺测 | [verification.json](controlled/verification.json)、[records.zip](controlled/records.zip) |
| 受控记录独立数学复算 | 22/22 一致 | [independent-math.json](controlled/independent-math.json) |

受控验证覆盖正常抖动、一次扩容后稳定、只满足趋势、只满足幅度、趋势与幅度同时满足、阶跃后微小抖动、缓慢累计增长、逐 PID/GPU 抵消、实际计数时间、基线不可用、逐请求缺测和固定分母。正常 HTTP 状态下少交付一个 token 的反例只使 `delivery` 失分，已经观测到的计时仍保持独立。

首轮受控独立 checker 在超时记录中，把一个缺值视为整个窗口不可用；实际用例保留满足最少样本数的可计算 p95，并通过逐请求检查保留该请求的缺测和等待下界。修正独立 checker 后 22 份记录全部一致。安装包、用例与冻结规则没有因此修改。[首轮检查](controlled/independent-math-first.json)和最终检查均保留。

| 归档内容 | SGLang | vLLM |
|---|---|---|
| 实际输入与摘要 | [inputs](sglang/inputs)、[manifest.json](sglang/manifest.json) | [inputs](vllm/inputs)、[manifest.json](vllm/manifest.json) |
| 会话与分数 | [session.json](sglang/suite/session.json)、[score.json](sglang/suite/score.json) | [session.json](vllm/suite/session.json)、[score.json](vllm/suite/score.json) |
| CLI 重放记录 | [replayed](sglang/replayed) | [replayed](vllm/replayed) |

执行状态见 [status.json](status.json)。173 个远端证据文件已逐个核对 SHA-256，47 个交付源文件与安装包一致，旧 `2026-11-23` 归档的 69 个文件保持不变，见 [archive-verification.json](archive-verification.json)。[remote-evidence-manifest.json](remote-evidence-manifest.json) 保存远端原路径和摘要；[artifact-manifest.json](artifact-manifest.json) 按本目录的相对路径列出完整交付文件及摘要。

## 资源释放与复跑

两个正式会话均记录 `release.remaining=0`。独立检查确认 GPU 4–7 各回到 17 MiB，SGLang 容器只剩初始 `sshd`，vLLM 容器只剩初始 `sleep`。vLLM 的 CPU 配额已恢复并核对为 8 核。见 [release-check.json](release-check.json)；配额实验的应用和恢复原件见 [quota-control.json](calibration/vllm-quota/quota-control.json)。

在 Linux 上安装本目录两个 wheel，准备归档部署指定的容器、模型、服务专属目录及空闲 GPU，从本目录执行：

```sh
python -m pip install wheels/*.whl
reliability-benchmark run vllm/inputs/c2-request-queue-drain.yaml \
  vllm/inputs/c2-kv-high-watermark.yaml \
  vllm/inputs/authored-sustained-stability.yaml \
  --template vllm/deployment.yaml --output-dir /tmp/reliability-vllm-recheck
reliability-harness replay vllm/suite/03-authored-sustained-stability.json \
  --output /tmp/replayed-vllm-stability.json
python verify_observations.py --root .
```

SGLang 使用对应的 `sglang/` 输入与部署。重复运行会重新取得本次基线，分数由新观测计算，不要求重现同一数值。

[2026-11-23 原归档](../2026-11-23/README.md)、2026-11-22 的输入与结果保留不变。[20% 规则的采样与统计诊断](../../declared-scoring/resource-audit-2026-11-23/README.md)继续对应其原始规则和记录；本报告的分数对应本目录冻结的输入和安装包。
