# 固定负载评分 Linux/GPU 验收

通过 `lab-s` 在 airr20 的 Linux `7.0.0-38-generic`、Python 3.12.3 上安装 Harness 0.4.8 与 Benchmark 1.10.0，执行普通用例和未登记 ID 的十八项评分用例。SGLang、vLLM 均为 **20/20**。执行、声明归档、逐项评分、CLI 重放、统计复算与进程释放均通过。

本次用例采用预热 30 秒、基线 60 秒、计分 120 秒、停发后收束 30 秒。六个基线窗口取中位数；占用增长要求连续三窗，异常消耗使用 `G(k,D)`，绝对预算和逐请求时限按各自声明检查。[十八项问题、判据与反例](../../../doc/pressure-soak.md)

旧规则结果保留在其原目录。[旧记录采样与统计诊断](../../declared-scoring/resource-audit-2026-11-23/README.md)仍使用前两窗、20%、连续三窗：SGLang 的等权速率平均导致误判；vLLM 写入按时间重算仍触发旧规则；旧 socket 混合计数不足以确定真实字节超限。本次分数属于本次输入，未覆盖或重标旧分数。

## 安装包与执行范围

| 安装包 | SHA-256 |
|---|---|
| [Harness 0.4.8](wheels/inference_reliability_harness-0.4.8-py3-none-any.whl) | `0c3d4b8ebcc3846d9846b000a90361ab3e4acce600859d76463f56b5e15b0db4` |
| [Benchmark 1.10.0](wheels/inference_reliability_benchmark-1.10.0-py3-none-any.whl) | `fa460ce93c583b3a1655baa2f2715dde2ab70a1190ead7d4b9a7a7a31af29644` |

使用独立 venv 从 wheel 安装，未使用源码可编辑安装。安装后的 Harness 30 个文件、Benchmark 28 个文件逐字节匹配安装包。[安装内容核对](installed-files.json) · [Python 与依赖](environment.json) · [最终测试输入包](linux-input.zip)

| 引擎 | 模型与并行 | GPU | 实测 CPU 有效容量 | 部署 |
|---|---|---|---:|---|
| SGLang | Qwen3-30B-A3B-FP8，TP=2 | 4、5 | 192 核，无有限 quota，effective cpuset 为 0–191 | [deployment.yaml](sglang/deployment.yaml) |
| vLLM | Llama 3 8B，PP=2 | 6、7 | 8 核，`cpu.max=800000 100000` | [deployment.yaml](vllm/deployment.yaml) |

模板从安装包的正式站点模板派生，保留 `launch.git_commit`。现场只填写本次设备、隔离容器、服务目录和压力负载所需的服务容量。资源目录为容器内 `/tmp/reliability-load-20261123`，声明专属 cgroup 与网络命名空间。两容器的 monotonic 时钟偏移均为零。[环境预检](preflight.json) · [时钟、配额与释放检查](release-check.json)

## Linux 测试

Harness 完整执行 **99/99**，零跳过，包括原来受 Windows 限制的十一项。[原始日志](unittest-harness.log)

Benchmark 的 **70 项**均已取得通过记录，零跳过。首次完整运行中 67 项通过，三项 C3 测试因测试输入包遗漏 `validation/c3-stream/controlled/records.zip` 产生四处 `FileNotFoundError`；补齐原夹具后定向重跑三项，全部通过。安装包和测试代码没有因此改变，其余已通过项未重复执行。[首次完整日志](unittest-benchmark.log) · [三项重跑日志](unittest-benchmark-repair.log) · [首轮状态](initial-status.json) · [完整执行状态](status.json)

最终 [input-manifest.json](input-manifest.json) 包含补齐后的夹具，`linux-input.zip` 可用于从头复跑。首轮遗漏输入另存为 [initial-input-manifest.json](initial-input-manifest.json) 和 [initial-linux-input.zip](initial-linux-input.zip)，不隐藏失败经过。

## GPU 结果

| 用例 | SGLang | vLLM |
|---|---:|---:|
| `c2-request-queue-drain` | 1/1 | 1/1 |
| `c2-kv-high-watermark` | 1/1 | 1/1 |
| `authored-sustained-stability` | 18/18 | 18/18 |
| 总分 | **20/20** | **20/20** |

三个用例都通过外部文件路径交给正式 Benchmark CLI。持续负载来自包内 `sustained-load-stability`，现场改名为清单中不存在的 `authored-sustained-stability`，没有在 Python 中登记 ID。分母和逐项得分由归档的 `metadata.scoring.criteria` 决定。全部六份结果的 `record.error` 为 `null`，所有评分项均为确定布尔值。

| 运行事实 | SGLang | vLLM |
|---|---:|---:|
| 计划／实发／完整交付 | 210／210／210 | 210／210／210 |
| 固定发送阶段 | 210 s | 210 s |
| 最后请求收束相对负载起点 | 214.260 s | 210.126 s |
| 最后空闲观测相对负载起点 | 244.359 s | 243.919 s |
| 循环资源采样次数 | 123 | 124 |
| 空闲前、末尾收口、空闲后三次采样 | 3 | 3 |

### 原失败维度的本次实测值

下列速率单位为 B/s，使用原始 `metric_times` 与累计计数，按相邻区间和十秒窗口的交集积分计算。

| 引擎与量 | 六窗基线 | 评分窗口最大值 | 本次阈值 | 最长连续超限 |
|---|---:|---:|---:|---:|
| SGLang NVLink TX | 81,447,539.42 | 81,943,918.65 | 1,155,189,363.42 | 0 |
| SGLang NVLink RX | 100,949,202.82 | 101,542,107.74 | 1,174,691,026.82 | 0 |
| vLLM 写入速率 | 4,710.40 | 22,528.00 | 10,490,470.40 | 0 |
| vLLM 非回环发送速率 | 24,675.98 | 24,893.48 | 1,073,251.98 | 0 |
| vLLM 非回环接收速率 | 5,217.44 | 5,275.06 | 1,053,793.44 | 0 |

vLLM 写入操作速率基线为 0.3 次/s，评分窗最大 3 次/s，阈值 1000.3 次/s。其 TCP 队列采样峰值为 24,191 字节，停发后的读数回到零；UDP 队列内存为零。SGLang TCP 队列峰值为 2,564 字节，停发后比初始空闲值多 48 字节。两场均没有超过 4 MiB 持续三十秒或收束后增加 1 MiB 的情况。[独立计算明细](independent-observations.json)

采样器把 TCP LISTEN 连接数、TCP 数据队列字节和 UDP 记账内存字节分别保存。安装包的真实 Linux 最小验证中，三条未 accept 连接记为 `connections`，不进入字节和；七字节 UDP payload 的 960 字节内核记账量明确记为 `memory_bytes`。[现场反例](socket_probe.json) · [复现脚本](socket_probe.py)

## 归档与独立复算

| 内容 | SGLang | vLLM |
|---|---|---|
| 原始用例与摘要 | [inputs](sglang/inputs)、[manifest.json](sglang/manifest.json) | [inputs](vllm/inputs)、[manifest.json](vllm/manifest.json) |
| 十八项原始记录 | [03-authored-sustained-stability.json](sglang/suite/03-authored-sustained-stability.json) | [03-authored-sustained-stability.json](vllm/suite/03-authored-sustained-stability.json) |
| 会话与评分 | [session.json](sglang/suite/session.json)、[score.json](sglang/suite/score.json) | [session.json](vllm/suite/session.json)、[score.json](vllm/suite/score.json) |
| CLI 重放 | [replayed](sglang/replayed) | [replayed](vllm/replayed) |
| 表达式复算 | [transform-recalculation.json](sglang/transform-recalculation.json) | [transform-recalculation.json](vllm/transform-recalculation.json) |
| 执行与归档检查 | [verified.json](sglang/verified.json) | [verified.json](vllm/verified.json) |

六份结果均通过 Schema 校验，metadata 与输入一致。真实 `reliability-harness replay` CLI 的结果与原文件一致，Benchmark 从归档重新计分也一致。另从归档实参重新执行 SGLang 125 次、vLLM 126 次 `kernel.transform`，逐条匹配输出。

[verify_observations.py](../verify_observations.py) 不调用生产 jq、replay 或 scoring，用 Python 标准库独立积分每场十一条累计速率序列，核对窗口、六窗中位数、阈值和连续超限次数，并核对队列持续时长、收束增量及声明式分数。两场均无差异。

受控 [verification.json](controlled/verification.json) 和 [records.zip](controlled/records.zip) 保存 22 份完整证据：正常 18/18，十八个单项反例各 17/18，请求无输出超时 15/18，进程身份改变 0/18，单项显存观测缺失 17/18。还有独立测试覆盖一窗／两窗增长通过、三窗增长失败、绝对预算单点越界、不等间隔速率、跨窗积分、逐进程／GPU 抵消和缺失项保留分母。

两次会话的 `release.remaining` 均为零。独立检查确认 GPU 4–7 回到各 17 MiB，SGLang 容器只剩初始 `sshd`，vLLM 容器只剩初始 `sleep`。[释放记录](release-check.json) · [65 个远端证据文件的摘要](evidence-manifest.json)

## 复跑

在 Linux 中安装本目录的两个 wheel，准备归档部署对应的容器、模型和空闲 GPU，并创建专属目录后执行：

```sh
python validation/declared-scoring/run_gpu.py --engine sglang \
  --resource-dir /tmp/reliability-load-20261123 --output-dir /tmp/stability-new/sglang
python validation/declared-scoring/run_gpu.py --engine vllm \
  --resource-dir /tmp/reliability-load-20261123 --output-dir /tmp/stability-new/vllm
python validation/sustained-load/verify_observations.py --root /tmp/stability-new
```

输出目录须不存在。安装包、最终输入、首次夹具遗漏及修复记录均保留。整场流程命令见 [run_linux.py](run_linux.py)、[resume_after_fixture.py](resume_after_fixture.py) 和 [status.json](status.json)。本次取回的 65 个远端文件均已逐一核对 SHA-256。
