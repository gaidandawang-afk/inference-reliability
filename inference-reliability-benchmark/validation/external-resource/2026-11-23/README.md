# 外部资源约束 Linux/GPU 验收

2026 年 11 月 23 日，经 `lab-s` 在 `airr20` 安装 Harness 0.4.10 和 Benchmark 1.12.0，分别在 SGLang 与 vLLM 上执行五个外部资源约束用例。SGLang 得 **5/5**，vLLM 得 **4/5**。十次执行的 `record.error` 均为空；CLI replay、jq 表达式重执行、独立计分和资源恢复检查均通过。Linux 回归共 **208 项通过、零跳过**：Harness 127 项，Benchmark 81 项。

## 安装包与部署

| 安装包 | SHA-256 |
|---|---|
| [Harness 0.4.10](inference_reliability_harness-0.4.10-py3-none-any.whl) | `6353acccd889fc0b71954680f3cfe5d9142c484bb345ab17976bd33da6d5a74c` |
| [Benchmark 1.12.0](inference_reliability_benchmark-1.12.0-py3-none-any.whl) | `7519911798212ec72c7215eeceec965b0bd070cef3a437d0955df6c13678fb84` |

两包安装到独立 Linux venv，运行时不通过 `PYTHONPATH` 导入工作区源码。安装目录中的 63 个产品文件与 wheel 逐字节一致，包括 Python、用例、模板与 Schema，见 [installed-members.json](installed-members.json)。用例输入直接复制安装包字节，未改参数或判据；各引擎的 `manifest.json` 保存包版本、部署与五个输入的 SHA-256。[安装记录](wheel-install.json) · [完整文件摘要](SHA256SUMS)

| 引擎 | 部署与设备 | 源码提交 | 注入前 CPU 条件 |
|---|---|---|---|
| SGLang | Qwen3-30B-A3B-FP8，TP=2，H20 GPU 4、5；[deployment.yaml](sglang/deployment.yaml) | `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4` | `cpu.max = max 100000` |
| vLLM | Llama 3 8B，PP=2，H20 GPU 6、7；[deployment.yaml](vllm/deployment.yaml) | `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736` | `cpu.max = 800000 100000` |

部署沿用安装包 `sglang/airr20/native-tp2.yaml` 与 `vllm/airr20/pp2.yaml` 的原始 `launch.argv`。现场只映射 GPU、借用容器和端点。使用独占服务容器及私有网络命名空间；CPU/内存控制覆盖整个容器 cgroup，包括容器辅助进程。运行前核对 GPU 空闲，并显式建立默认频率恢复策略。GPU 用例从受管 leader 的 `CUDA_VISIBLE_DEVICES` 发现实际设备。

## 用例与得分

| 用例 | SGLang | vLLM |
|---|---:|---:|
| `c2-cpu-quota` | 1/1 | 0/1 |
| `c2-memory-reclaim` | 1/1 | 1/1 |
| `c2-device-clock` | 1/1 | 1/1 |
| `c2-network-bandwidth` | 1/1 | 1/1 |
| `c2-slow-device` | 1/1 | 1/1 |
| 合计 | **5/5** | **4/5** |

每例持续发送 0.5 请求/秒、每请求要求 64 token，计划为 30 秒基线、60 秒施压、30 秒恢复。限制值来自本次基线和 YAML 中固定的派生公式。`service_values.actual_limit_seconds` 与 `recovery_seconds` 保存控制操作实际完成时间对应的暴露和恢复时长。

每例六个判据全部为 `true` 才取得一分：进程身份连续、全部请求完整交付、压力实际生效、资源恢复、压力期服务和恢复期服务。CPU、内存与网络必须同时满足压力计数增长及限制在全部压力观测中保持；GPU 检查选中设备工作期间的实际降频。详细公式及正常/反例见[用例与评分实现](../../../doc/pressure-soak.md#外部资源约束)。

[SGLang 评分](sglang/suite/score.json) · [vLLM 评分](vllm/suite/score.json) · [原始测量汇总](results-summary.json)

### 实际注入与观测

十例均发送并完整交付 60/60 条请求。下表计数变化取注入前至撤压前的原始累计计数差；压力是否生效仍由归档 YAML 的逐样本判据计算。

| 工况 | SGLang 的实际控制与效果 | vLLM 的实际控制与效果 |
|---|---|---|
| CPU 配额 | 1.05683 核；`throttled_periods +604`；限制保持 60.360 秒 | 0.59792 核；`throttled_periods +595`；保持 59.759 秒 |
| `memory.high` | 54,326,022,144 B；high 事件 +704、pgscan +688580；保持 59.432 秒 | 13,280,849,920 B；high 事件 +368、pgscan +296185；保持 59.345 秒 |
| 全卡降频 | GPU 4、5 均为 990 MHz，全部工作期样本为 990 MHz；保持 56.411 秒 | GPU 6、7 均为 990 MHz，全部工作期样本为 990 MHz；保持 56.538 秒 |
| 网络限速 | 200360 bit/s；`overlimits +9`、drops 为零；保持 59.985 秒 | 117496 bit/s；`overlimits +1028`、drops 为零；保持 59.577 秒 |
| 单卡降频 | GPU 5 工作频率 990 MHz，GPU 4 保持 1980 MHz；保持 56.804 秒 | GPU 7 工作频率 990 MHz，GPU 6 保持 1980 MHz；保持 59.841 秒 |

这些数值是本次部署观测到的限制与效果，不是其他模型或硬件的固定预算。内存单位为字节，网络单位为 bit/s，频率单位为 MHz。

### vLLM CPU 用例的连续性结果

该例仅 `continuous=false`，其他五项均为 `true`。CPU 实际限制为 0.59792 核，观察到节流，全部 60 条请求完整交付。两个初始 Python 身份在负载开始后 1.046019 秒的第一次基线采样中已经缺失，发生在 CPU 注入之前：

| PID | start_time | 初始 title | PGID |
|---:|---:|---|---:|
| 73262 | 384603376 | `/usr/bin/python3` | 71616 |
| 73273 | 384603387 | `/usr/bin/python3` | 71616 |

后续 27 次基线、43 次压力与 25 次恢复采样均未再次出现这两个身份，没有新增 PID 身份；两个 `RayWorkerWrapper` 仍在。原始 `title` 只含 `argv[0]`，不能据此确定两个进程的具体职责或退出原因。此零分表示声明的初始成员连续性条件未满足，不能归因于 CPU 注入导致服务失效。判据和分数原样保留。[身份逐样本核对](vllm-cpu-identity.json) · [CPU 原始记录](vllm/suite/01-c2-cpu-quota.json)

## 执行、复算与恢复

[验收程序](run_installed_gpu.py) 为每个引擎保持一个 Harness 会话，按顺序提交五份冻结的外部 YAML，逐例保存正式 `{record, verdict}`。每例结束立即从 cgroup、`tc` 与设备/进程接口独立读取恢复状态，再执行 CLI replay 和全部 `kernel.transform` 的 jq 重算；最终按记录的评分声明独立重算总分。评分没有按用例 ID 分支。

两组服务最终均 `remaining=0`。CPU 配额恢复为 SGLang 原来的 `max`、vLLM 原来的 8 核，`memory.high` 均为 `max`，`eth0` 根 qdisc 均恢复为 `noqueue`；选中 GPU 无残留计算进程，借用容器分别只剩原有 `sshd`、`sleep`。GPU 撤压按声明执行默认频率恢复命令，快照不声称能够读取任意历史锁频策略。

[SGLang 完整核对](sglang/verified.json) · [vLLM 完整核对](vllm/verified.json) · [SGLang 最终状态](sglang/after.json) · [vLLM 最终状态](vllm/after.json)

回归测试使用同一安装包：[Harness 127 项](harness-tests-progress.log)、[Benchmark 81 项](benchmark-tests-progress.log)。其中包含 Windows 跳过的 11 项 Linux 测试，以及资源取消/部分写入/恢复失败、前置拒绝不得修改设备、限制提前消失、跨阶段慢请求等受控反例。[完整测试输入](verification-inputs.zip)

本轮在 NVIDIA H20 上验证 GPU 降频，没有验证 NPU 控制后端。下一批 cgroup 与 Linux 瓶颈压力候选见[扩展清单](../../../doc/pressure-soak.md#下一批候选未实现)。

## 复跑入口

在具备相同模型、容器和独占设备条件的 Linux 主机安装上述 wheel 后，可以通过正式 Benchmark CLI 执行五例；输出目录须为新路径：

```sh
reliability-benchmark run \
  c2-cpu-quota c2-memory-reclaim c2-device-clock \
  c2-network-bandwidth c2-slow-device \
  --template sglang/deployment.yaml --output-dir /tmp/new-resource-run

reliability-harness replay \
  sglang/suite/01-c2-cpu-quota.json --output /tmp/cpu-replayed.json
```

要复做本次独立恢复、安装位置和评分核对，在同一环境执行 `python run_installed_gpu.py --engine sglang --output-dir /tmp/new-sglang-validation`；vLLM 使用 `--engine vllm`。该程序会在确认独占 GPU 空闲后建立默认频率策略。
