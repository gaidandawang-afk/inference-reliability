# 负载组件与持续运行实机验收

2026-11-22，通过 `lab-s` 连接 airr20，安装 Harness 0.4.6、Benchmark 1.8.0 的 wheel，在两组独立 GPU 上执行同一组用例。两条压力用例各计一分，`sustained-load-stability` 的十八个判据分别计分。保留既定判据及实际未通过项。

| 引擎 | 请求队列压力 | KV 高水位 | 持续负载 | 合计 |
|---|---|---|---|---|
| SGLang | 通过 | 通过 | 18/18 | **20/20** |
| vLLM | 通过 | 通过 | 17/18，`storage_io` 为零分 | **19/20** |

[独立复算摘要](verified.json) · [SGLang 分数](gpu/sglang/suite/score.json) · [vLLM 分数](gpu/vllm/suite/score.json)

## 输入与实际观测

两场持续负载都按每秒一条、每条 64 token 发送 120 秒，计划、实际发送、完整交付均为 120 条。SGLang 收束全部请求用时 124.36 秒，取得 68 次资源样本；vLLM 用时 120.09 秒，取得 70 次资源样本。全部请求及采样首先保存在内存，结果在用例结束后归档。

| 实测量 | SGLang | vLLM |
|---|---:|---:|
| 队列压力负载完整交付 | 16/16，每条 512 token | 16/16，每条 512 token |
| 队列压力采样的运行请求峰值 / 等待请求峰值 | 8 / 8 | 16 / 6 |
| KV 压力负载完整交付 | 8/8，每条 256 token | 8/8，每条 256 token |
| KV 压力样本最高 `kv_used_ratio` | 0.97 | 0.9222222222 |

压力是否成立仍由原始 `pressure_observed` 判据核对同一样本及标签，表中的独立峰值仅方便查阅。

vLLM 的 `storage_io` 使用同一专属 cgroup 的累计写入字节计算区间速率。窗口基线为 **3927.41 B/s**，120% 阈值为 **4712.89 B/s**。20–60 秒的四个窗口依次为 **5552.64、16695.28、5209.96、5114.61 B/s**，满足连续三窗超限条件，因此本项为 `false`。计数、时间和计算均可复算，没有修改阈值使其通过。其余十七项通过，`output_gap` 的连续超限窗数为零，最大输出间隔为 37.29 ms。

## 原始结果

| 内容 | SGLang | vLLM |
|---|---|---|
| 部署及现场输入 | [deployment.yaml](gpu/sglang/deployment.yaml)、[inputs](gpu/sglang/inputs) | [deployment.yaml](gpu/vllm/deployment.yaml)、[inputs](gpu/vllm/inputs) |
| 包版本、输入摘要、操作契约 | [manifest.json](gpu/sglang/manifest.json)、[operations.json](gpu/sglang/operations.json) | [manifest.json](gpu/vllm/manifest.json)、[operations.json](gpu/vllm/operations.json) |
| 请求队列压力 | [原始结果](gpu/sglang/suite/01-c2-request-queue-drain.json) | [原始结果](gpu/vllm/suite/01-c2-request-queue-drain.json) |
| KV 高水位 | [原始结果](gpu/sglang/suite/02-c2-kv-high-watermark.json) | [原始结果](gpu/vllm/suite/02-c2-kv-high-watermark.json) |
| 持续负载十八项 | [原始结果](gpu/sglang/suite/03-sustained-load-stability.json) | [原始结果](gpu/vllm/suite/03-sustained-load-stability.json) |
| 生命周期 | [session.json](gpu/sglang/suite/session.json) | [session.json](gpu/vllm/suite/session.json) |

`record.runs.load_end[0].output.requests` 是逐请求事实；`record.runs.sample` 是资源采样；`resource_values`、`service_values` 保存用例表达式的计算值；`record.criterion_results` 是评分输入。`checkpoint` 只接收当前状态、当前采样、基线身份和结束时刻，循环直接引用其布尔结果。统计全部历史发生在负载收束后。

## 部署与释放

SGLang 使用 GPU 4、5，Qwen3-30B-A3B-FP8、TP=2，源码提交 `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4`。从 Harness 包中的 `sglang/airr20/native-tp2.yaml` 派生现场输入。

vLLM 使用 GPU 6、7，Llama 3 8B、PP=2、TP=1，源码提交 `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736`。从 `vllm/airr20/pp2.yaml` 派生输入，设置上下文 4096、`--max-num-seqs 8`、`--num-gpu-blocks-override 360`，使给定长输入能够触达 KV 高水位。其专用容器为 `reliability-vllm-load-20261122`，使用 bridge 网络、private IPC、8 GiB shm 和 8 CPU 配额。原 host-network 容器不用于网络资源判分。

资源调用显式声明专属 cgroup、网络命名空间、GPU 及 `/tmp/reliability-load-20261122` 目录。容器辅助进程包含在聚合计数内。完整镜像、设备和挂载信息见 [environment.json](gpu/environment.json)。两场会话均记录 `remaining: 0`；独立进程检查只剩容器初始进程，GPU 4–7 回到各 17 MiB 的空闲读数。[释放检查及 Python 依赖](gpu/release-check.json)

## 实现验证

Harness **92 项** Linux 测试全部通过；Benchmark **50 项** Linux 测试全部通过。[Harness 输出](gpu/unittest-harness.log) · [Benchmark 输出](gpu/unittest-benchmark.log)。Harness 测试输出来自同一 SHA-256 的最终 wheel；后续只修改 Benchmark 循环控制，未重复执行未变更的 Harness 测试。

[二十二份受控结果](controlled/records.zip)和[检查摘要](controlled/verification.json)覆盖正常 18/18、十八个各自只使目标项失败的 17/18 反例、超时、重启和缺失字段。重启为 0/18，字段缺失对应项不给分。每份记录都经过 Schema 和离线 `replay` 检查。两条压力用例的正常及错误观测见[受控记录](controlled-pressure/records.zip)及[摘要](controlled-pressure/verification.json)。这些受控数据与 GPU 原始结果分开保存。

六份最终实机结果全部通过 Schema、输入 SHA-256、逐项 `replay` 和分数复算检查。复算程序位于 [verify_gpu.py](../verify_gpu.py)，受控数据的生成程序位于 [verify_controlled.py](../verify_controlled.py)。

## 诊断记录

首次运行保留在 [initial-evidence.tar.gz](prior/initial-evidence.tar.gz)：vLLM 的 512-block 配置未触达 80% 高水位；资源采样还因 Ray 改变进程标题误判身份。新采样改为只核对 `pid/pgid/start_time`，进程复用仍会被拒绝。

[第二次运行](prior/round2-evidence.tar.gz)保留了 vLLM `storage_io` 和 `output_gap` 两项失败。对该真实归档的事件循环探针显示：70 轮时，Linux 上完整作用域的 jq 转换中位耗时为 45.22 ms，只传当前数据为 1.43 ms。两者执行同一个判断表达式。持续负载用例因此采用当前数据的 `checkpoint`，避免历史增长干扰后台读流；判据和预算保持一致。[Linux 测量](gpu/event-loop-probe-linux.json) · [Windows 测量](measurements/event-loop-probe-real.json) · [探针源码](measurements/event-loop-probe.py)

## 安装包与复跑

[Harness wheel](gpu/inference_reliability_harness-0.4.6-py3-none-any.whl) · [Benchmark wheel](gpu/inference_reliability_benchmark-1.8.0-py3-none-any.whl) · [源码与包摘要](package-manifest.json)。当前工作树中 46 份 Python 源码及用例文件与 wheel 内容逐字节一致；清单保留 Git 基准提交及每份文件的 SHA-256。

在 airr20 的 Linux 环境安装两个 wheel，准备规范模板所需模型和镜像。vLLM 专属容器可按下列命令创建，已存在并符合归档配置时复用：

```sh
docker run -d --name reliability-vllm-load-20261122 --gpus all \
  --network bridge --ipc private --shm-size 8g --cpus 8 \
  --ulimit memlock=-1 --ulimit stack=67108864 \
  -v /tmp/vllm-6587-live-j5ol8bTv/model:/model:ro \
  sha256:96689c1f29b9f069d6a8c26ecf558b951eed56d48447ede6a812ba9c52edc673
docker exec reliability-vllm-load-20261122 mkdir -p /tmp/reliability-load-20261122
docker exec sglang-ssh-nightly-cu13-20261010 mkdir -p /tmp/reliability-load-20261122
```

从 Benchmark 仓库根目录执行，输出目录须为新目录。运行器导出操作契约、校验计划、调用安装包的 Harness CLI 并使用 Benchmark 评分函数。退出码 2 表示有评分项未通过，实际分数仍完整归档。

```sh
python validation/sustained-load/run_cases.py --engine sglang --output-dir /tmp/load-sglang
python validation/sustained-load/run_cases.py --engine vllm --output-dir /tmp/load-vllm
python validation/sustained-load/verify_gpu.py validation/sustained-load/2026-11-22/gpu
```

持续运行的输入、各项预算与字段定义见[用例实现文档](../../../doc/pressure-soak.md)；Harness 内部调用路径见[实现导读](../../../../inference-reliability-harness/doc/implementation.md)。
