# 持续负载判据校准实测

本报告记录 2026 年 11 月 23 日经 `lab-s` 在 `airr20` 执行的校准实验：相同输入持续运行 600 秒、完整资源采样开关对照、三档请求压力，以及 vLLM 的 CPU 配额对照。它提供用例冻结前的观测依据和判据覆盖边界；正式安装包验证及评分由本目录的主报告记录。

## 部署、输入与采样对象

SGLang 使用 GPU 4、5，Qwen3-30B-A3B-FP8、TP=2，启动参数为 `--max-running-requests 8`；vLLM 使用 GPU 6、7，Llama 3 8B、PP=2，启动参数为 `--max-num-seqs 8`。实际提交、启动参数、容器和输入分别归档在 [SGLang 部署](calibration/sglang/deployment.yaml)、[vLLM 部署](calibration/vllm/deployment.yaml)及各自的 [SGLang manifest](calibration/sglang/manifest.json)、[vLLM manifest](calibration/vllm/manifest.json)。负载使用 `small_text`，由 `inference.load.start` 按 `constant_rate` 组织请求。

600 秒固定负载为 1 请求/秒、每请求 64 token、客户端并发上限 16。两个引擎均计划、发出并完整交付 600 个请求。服务公开指标没有观察到等待队列；这组输入用于低负载持续运行观察。随后 `sampler-off`、`sampler-on` 各运行 60 秒，保持相同请求参数；只有完整资源采样的开关不同，公开服务指标与客户端请求仍正常采集。

CPU 同时保留两个范围：

| 对象 | 来源与计算 |
|---|---|
| 受管服务进程组 | 按 `pid/start_time` 对应身份，对各进程 `utime + stime` 的实际读取时间作差，再积分到 10 秒窗口并求和。 |
| 整个专属容器 cgroup | 对 `cpu.stat.usage_usec` 及实际读取时间作差，积分到相同窗口。包含容器辅助进程和在容器内启动的采样进程。 |
| `other_cpu_cores` | 同窗 cgroup CPU 减目标进程 CPU。它是范围差值，没有将其中所有消耗归因给某个辅助组件。 |

CPU 时间除以实际经过时间的单位是平均消耗的逻辑 CPU 核数。`top` 的 Irix 模式中，约 200% 对应约两个逻辑 CPU 的执行时间；它不表示超过某个服务预算 100%。`cpu.max` 限制组内每周期可用 CPU 时间，`cpuset` 限制可执行 CPU 集合；容量上限 `cpu_capacity_cores` 不等于固定请求流的正常消耗量。[top 手册](https://www.man7.org/linux/man-pages/man1/top.1.html) · [cgroup v2 CPU 接口](https://docs.kernel.org/admin-guide/cgroup-v2.html#cpu-interface-files)

Harness 的容器采样使用 `docker exec` 启动 Python，并调用显存及 NVLink 查询。这些辅助进程在容器 cgroup 内，但不在服务 PGID 内。本次独立 `HostObserver` 在宿主机 cgroup 中读取容器 cgroup 和 `/proc`，按 `NSpgid` 对应服务组；它不执行 GPU 查询，不进入目标 cgroup，不读取引擎、容器或宿主机外部日志。CPU 精确对照来自该 observer 保留的逐 PID 时间戳。

这批校准运行的 Harness 原始进程行尚无 `cpu_sampled_at`。对该批 **Harness 自身**记录复算 CPU 时使用 `metric_times.fd_count` 的组采样时间，并在分析输出中明确标注；它不冒充逐 PID 时间。交付采样接口另行保留 `process_cpu_seconds`、逐 PID `cpu_sampled_at` 与 `cpu_tick_seconds`，使后续用例直接选择目标组范围。进程退出会使其累计值从组总和中消失，因此计算持续使用量时必须同时保持进程身份连续。

## 采样开关的实测影响

下表使用两个 60 秒阶段中完全位于中间区间的 10 秒 CPU 窗口，即第 20–40 秒。单位均为逻辑 CPU 核数；`off` 仍采集公开服务指标和客户端请求。

| 引擎 | 阶段 | 目标组 CPU 均值 | cgroup CPU 均值 | `other_cpu_cores` 均值 |
|---|---|---:|---:|---:|
| SGLang | `sampler-off` | 2.04999 | 2.16989 | 0.11990 |
| SGLang | `sampler-on` | 2.04027 | 2.29881 | 0.25855 |
| vLLM | `sampler-off` | 1.97569 | 2.08372 | 0.10802 |
| vLLM | `sampler-on` | 1.96900 | 2.21238 | 0.24338 |

开启完整采样后，cgroup 均值分别增加约 0.12892、0.12867 核，目标组均值分别变化 −0.00972、−0.00669 核。这个顺序对照说明必须区分两种计量范围；服务状态和其他辅助活动也随时间变化，差值不能全部记作采样器的因果开销。

原始记录为 [SGLang off](calibration/sglang/02-sampler-off-host.json)、[SGLang on](calibration/sglang/03-sampler-on-host.json)、[vLLM off](calibration/vllm/02-sampler-off-host.json)、[vLLM on](calibration/vllm/03-sampler-on-host.json)。完整计算摘要见 [CPU 与负载分析](calibration-analysis/cpu-load-summary.jsonl)。

## 600 秒固定负载的资源序列

下表直接使用 `harness.resources.sample` 自身的 `metric_times.anonymous_memory_bytes` 重建 10 秒均值窗。每行包含六个窗口；净变化是第六窗减第一窗，邻差 MAD 是五个相邻差值相对其差值中位数的绝对偏差中位数。单位为 MiB。

| 引擎 | 时间段（秒） | 窗口中位数 | 窗口极差 | 净变化 | 邻差 MAD |
|---|---|---:|---:|---:|---:|
| SGLang | 30–90 | 6040.032 | 1.009 | −0.445 | 0.323 |
| SGLang | 120–180 | 6040.743 | 0.220 | +0.220 | 0.008 |
| SGLang | 420–480 | 6041.288 | 1.202 | +0.048 | 0.086 |
| SGLang | 480–540 | 6041.388 | 2.898 | −1.356 | 1.400 |
| SGLang | 540–600 | 6041.413 | 1.072 | +0.374 | 0.361 |
| vLLM | 30–90 | 4522.837 | 13.497 | +13.497 | 0.469 |
| vLLM | 120–180 | 4547.047 | 11.166 | +11.166 | 0.171 |
| vLLM | 420–480 | 4613.024 | 14.125 | +14.125 | 0.699 |
| vLLM | 480–540 | 4623.858 | 10.767 | +10.767 | 0.872 |
| vLLM | 540–600 | 4636.223 | 13.593 | +13.593 | 0.323 |

SGLang 后段围绕平台回摆，仍有小幅变化；vLLM 的五个指定区段均为单向上升，600 秒内没有观察到平台。独立 host observer 中，vLLM 最后 180 秒的 10 秒均值窗净增约 40.86 MiB；在关闭完整资源采样的 60 秒阶段，匿名内存首尾仍增加约 10.51 MiB。上述增长未作为正常波动样本纳入阈值依据；这里不解释引擎内部原因。

存储与速率也呈现不同形态。SGLang 声明目录在 120 秒后保持 593920 B；vLLM 声明目录在五个指定区段内分别增加 114688、131072、98304、130252.8、110592 B。磁盘写速率在 30–90 秒的窗口极差分别为 SGLang 9830.4 B/s、vLLM 10649.6 B/s，表现为间歇峰值；这些速率不能套用匿名内存的波动比例。

独立 host observer 的最后 180 秒 CPU 结果如下。其读取范围与上述内存的 Harness 固定采样时点不同，分别保留，不混合成同一条噪声序列。

| 引擎 | 目标组 CPU 范围（核） | 均值（核） | 窗口极差/中位数 | 相邻窗绝对差中位/中位数 |
|---|---:|---:|---:|---:|
| SGLang | 2.03585–2.05033 | 2.04405 | 0.7085% | 0.1643% |
| vLLM | 1.95159–2.00424 | 1.97281 | 2.6691% | 0.5940% |

原始数据：[SGLang 固定负载](calibration/sglang/01-fixed-low.json)、[SGLang host observer](calibration/sglang/01-fixed-low-host.json)、[vLLM 固定负载](calibration/vllm/01-fixed-low.json)、[vLLM host observer](calibration/vllm/01-fixed-low-host.json)。全部 60 个窗口和指定区段的 median、range、MAD、正负对数及净变化见 [Harness 窗口分析](calibration-analysis/harness-windows.jsonl)；它同时保留 FD、目录、内核内存、IO、网络及请求时序。

## 冻结配置与实际稳定性边界

[rule-freeze.json](rule-freeze.json) 在 2026-11-23 16:19:44（UTC+8）冻结配置，保留完整参数、用例 SHA-256 和校准依据。正式测量使用 30 秒预热、60 秒基线、120 秒计分、30 秒收束；六个 10 秒基线窗在计分前冻结，不用计分阶段的上升值更新基线。

| 参数 | 冻结值与用途 |
|---|---|
| 资源占用 `margin` | 0.05，表示本用例声明的累计增长灵敏度。实际幅度增量还取基线窗口极差的三倍，两者取大。 |
| CPU `margin` | 0.1，使用目标组实测 CPU 基线；本次两个引擎的尾段相对极差为约 0.71%、2.67%。 |
| 其他消耗速率 `margin` | 1.0；实际增量同时考虑三倍基线窗口极差，以容纳本次观察到的间歇 IO。 |
| `service_margin` / `request_margin` | 0.2 / 0.5，按同次运行的窗口表现与逐请求基线确定要求，不预设跨模型通用的秒数。 |
| 占用类 `baseline_stability_fraction` | 0.001，即 0.1%；SGLang 指定匿名内存段的净变化约 −0.02244% 至 +0.00620% 是其观测依据。vLLM 的持续增长段明确排除。 |
| `noise_multiplier` / `trend_tau` | 3 / 0.8；趋势计算使用相邻差 MAD 的三倍作为 deadband。 |

这些数值是本用例的灵敏度选择，不是引擎、模型或硬件的通用资源预算。资源累计增长仍要求趋势与幅度同时越线；一次扩容后保持稳定由趋势与扣除最大单次上升的累计量共同处理。判据的可执行定义在用例 YAML 中，Harness 仅执行采样、负载和计算操作。

稳定性检查实际计算 `baseline_tau`：两窗差大于 `3 × jitter` 记 +1，小于其相反数记 −1，否则记 0，再除以全部窗对数。它与完全不加 deadband 的原始 τ 不同。基线累计幅度 `baseline_amplitude` 也不是简单首尾差，它从正向累计变化中扣除最大一次上升，并受首尾净变化约束。基线在 `baseline_tau < 0.8` 或累计幅度不超过稳定性容差时视为稳定。

在五个指定区段上，SGLang 已观测的 120 个“指标 × 区段”稳定性检查均通过。vLLM 匿名内存的实际结果如下；这张表仅检查基线能否采用，不是正式分数。

| 时间段（秒） | 原始 τ | `baseline_tau` | `baseline_amplitude`（MiB） | 稳定性容差（MiB） | `baseline_stable` |
|---|---:|---:|---:|---:|---|
| 30–90 | 1.000 | 0.933 | 9.537 | 4.523 | `false` |
| 120–180 | 1.000 | 1.000 | 8.431 | 4.547 | `false` |
| 420–480 | 1.000 | 0.800 | 5.640 | 4.613 | `false` |
| 480–540 | 1.000 | 0.733 | 7.310 | 4.624 | `true` |
| 540–600 | 1.000 | 1.000 | 9.837 | 4.636 | `false` |

因此冻结的稳定性检查拒绝了四个匿名内存增长段，并未拒绝全部五段。vLLM 目录占用五段的原始 τ 均约 0.933，但加入 deadband 后均为 0.6，`baseline_stable` 均为 `true`。它们仍按原始事实保留为持续增长序列，不被重新标记为正常校准样本；稳定性检查的这个覆盖边界保留在报告中。

独立 Python 与冻结 YAML 的 jq 对同一组窗口计算 `baseline`、`noise`、`jitter`、`trend_deadband`、`baseline_tau`、`baseline_amplitude`、`baseline_stable` 和 `delta`，结果逐项一致。见 [稳定性摘要](calibration-analysis/frozen-baseline-summary.json)与[完整核对](calibration-analysis/frozen-baseline-verification.json)。

## 高负载、真实吞吐与排队

三档各计划发送 60 秒，每请求 512 token，客户端并发上限 64，请求期限 120 秒。吞吐按每个 `output_events[].completion_tokens` 累计计数的相邻增量计算，并归入事件真实到达时刻；没有把一条请求的全部 token 归入其完成窗口。

下表吞吐与排队均采用发送阶段第 15–45 秒。等待量是公开 waiting gauge 在该段的时间加权均值；六档 waiting 为正的覆盖时间比例均为 100%。完整数针对实际发出的请求，不包括被客户端并发上限拒绝发送的请求。

| 引擎 | 计划速率（请求/秒） | 计划数 | 实发数 | 完整数 | 未发数 | 真实 token/s | waiting 均值 |
|---|---:|---:|---:|---:|---:|---:|---:|
| SGLang | 2 | 120 | 72 | 24 | 48 | 99.20 | 43.01 |
| SGLang | 4 | 240 | 72 | 24 | 168 | 99.47 | 54.95 |
| SGLang | 8 | 480 | 72 | 16 | 408 | 100.37 | 55.86 |
| vLLM | 2 | 120 | 120 | 120 | 0 | 746.50 | 12.75 |
| vLLM | 4 | 240 | 138 | 138 | 102 | 712.13 | 46.01 |
| vLLM | 8 | 480 | 138 | 138 | 342 | 703.07 | 48.59 |

未发请求均记录 `concurrency_limit`。SGLang 三档另有 48、48、56 个已发请求发生 `TimeoutError`。因此这些饱和实验没有全部请求成功；vLLM 的完整数也不代表完成了全部计划输入。

增加计划输入后，输出保持平台附近、等待持续存在，说明这组服务配置已处于饱和区间。客户端并发限制使实际接纳速率下降，第 15–45 秒实发速率分别为 SGLang 1.367、0.400、0.267 请求/秒和 vLLM 2.000、1.833、1.300 请求/秒；不能把计划的 4/8 请求每秒写成实际发入速率。这个判断使用真实输出和持续排队，未将单个 `max_running=8` 样本作为饱和证据。

CPU 使用第 20–40 秒的两个完整 10 秒窗，其范围与均值如下。这个 CPU 统计区间与上表的 30 秒事件区间分别明确保留。

| 引擎 | 计划速率 | 目标组 CPU 范围（核） | 目标组均值（核） | cgroup CPU 范围（核） | cgroup 均值（核） |
|---|---:|---:|---:|---:|---:|
| SGLang | 2 | 2.04709–2.05061 | 2.04885 | 2.27163–2.38130 | 2.32646 |
| SGLang | 4 | 2.04583–2.05115 | 2.04849 | 2.23834–2.24157 | 2.23995 |
| SGLang | 8 | 2.05118–2.05219 | 2.05169 | 2.24802–2.25063 | 2.24932 |
| vLLM | 2 | 1.39994–1.40221 | 1.40107 | 1.70278–1.71061 | 1.70670 |
| vLLM | 4 | 1.39049–1.39277 | 1.39163 | 1.65739–1.67537 | 1.66638 |
| vLLM | 8 | 1.39388–1.39552 | 1.39470 | 1.66496–1.67414 | 1.66955 |

CPU 在改变请求长度、接纳量和批处理状态后可以变化；高负载 CPU 不等于按固定输入运行时 CPU 异常上升。校准没有把高负载与低负载两种输入的 CPU 差直接当作故障。

六阶段原始请求与公开指标见 [SGLang 2 档](calibration/sglang/04-saturation-2.json)、[4 档](calibration/sglang/05-saturation-4.json)、[8 档](calibration/sglang/06-saturation-8.json)，以及 [vLLM 2 档](calibration/vllm/04-saturation-2.json)、[4 档](calibration/vllm/05-saturation-4.json)、[8 档](calibration/vllm/06-saturation-8.json)。同名 `-host.json` 文件保留 CPU 原始计数；[汇总 JSON](calibration-analysis/cpu-load-summary.jsonl)保留事件校验、排队覆盖时间、请求错误和收束耗时。

## CPU 配额 8→2→8 对照

vLLM 在同一服务实例上顺序使用 8、2、8 核有效配额。每档保持 2 请求/秒、512 token、60 秒发送、并发上限 64，并关闭完整资源采样。每档 120 个计划请求全部发出并完整结束。CPU 均值与限流使用第 20–40 秒；token 吞吐使用第 15–45 秒。

| 配额 | 目标组 CPU 均值（核） | cgroup CPU 均值（核） | token/s | 限流周期占比 | `throttled_usec` 增量换算秒/实际秒 |
|---|---:|---:|---:|---:|---:|
| 8，前段 | 1.39118 | 1.55647 | 749.13 | 0% | 0 |
| 2 | 1.38001 | 1.54759 | 745.07 | 9.707% | 0.014748 |
| 8，后段 | 1.38632 | 1.54767 | 750.90 | 0% | 0 |

限流周期占比使用 `Δnr_throttled / Δnr_periods`。2 核阶段的平均 CPU 用量低于容量，仍可在部分周期发生限流；该现象不要求平均值贴住 2 核。吞吐在三档间接近，本实验没有据此断言配额变化造成显著性能下降，也没有把配额本身代入正常消耗预算。

原始记录：[8 核前段](calibration/vllm-quota/02-quota-eight-before.json)、[2 核](calibration/vllm-quota/03-quota-two.json)、[8 核后段](calibration/vllm-quota/04-quota-eight-after.json)及各自同名 `-host.json`；[quota-control.json](calibration/vllm-quota/quota-control.json)保存每次应用和恢复后的 Docker 配置及 `cpu.max`。最终恢复确认 `NanoCpus=8000000000`、`cpu.max="800000 100000"`、`restored=true`。三个校准会话的 [SGLang session](calibration/sglang/session.json)、[vLLM session](calibration/vllm/session.json)、[配额 session](calibration/vllm-quota/session.json)均记录受管进程释放 `remaining=0`。

## 复算入口

分析脚本放在 `calibration-analysis/`，使用原始 JSON 和其单调时间，不读取外部日志。CPU、事件和配额分析只需要 Python 标准库；冻结规则核对另外需要与安装包相同环境中的 `jq`、`PyYAML`。

```sh
python calibration-analysis/analyze_cpu_calibration.py calibration/sglang --output sglang-cpu-analysis.json
python calibration-analysis/analyze_cpu_calibration.py calibration/vllm --output vllm-cpu-analysis.json
python calibration-analysis/analyze_cpu_calibration.py calibration/vllm-quota --output quota-cpu-analysis.json
python calibration-analysis/analyze_harness_windows.py calibration
python calibration-analysis/verify_frozen_baselines.py --output baseline-recalculated.json
```

`verify_frozen_baselines.py` 核对输入用例的 SHA-256 与冻结记录一致；如果当前仓库用例已变化，使用 `--case` 指定对应冻结构建的用例原件。原始校准记录、冻结配置和独立正式测量分别保存，以便复算时确认所用输入。
