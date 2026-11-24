# Linux 实机验收

## 资源读取、限制与恢复

[2026-11-23 外部资源约束验收](../../inference-reliability-benchmark/validation/external-resource/2026-11-23/README.md)：安装 Harness 0.4.10 与 Benchmark 1.12.0，经 `lab-s` 在 SGLang 和 vLLM 上执行 CPU 配额、memory.high、全卡降频、单卡降频和网络限速五例。SGLang 5/5，vLLM 4/5；vLLM 唯一零分是 CPU 用例的基线进程连续性条件不满足。十次执行均完成归档、CLI replay、表达式与评分复算、独立控制恢复及服务释放。Linux 回归 Harness 127 项、Benchmark 81 项全部通过、零跳过。

## 负载组件与持续资源采样

[2026-11-22 打包产物实机验收](../../inference-reliability-benchmark/validation/sustained-load/2026-11-22/README.md)：Harness 0.4.6 的 `inference.load.*`、`harness.resources.sample` 和 `kernel.transform` 通过 `lab-s` 在 SGLang 与 vLLM 上执行。两条压力用例及共享持续负载分别产生二十个评分项；SGLang 20/20，vLLM 19/20，保留实际越界的 `storage_io` 零分。归档包含 92 项 Harness 测试、50 项 Benchmark 测试及二十二份受控反例结果。

## 公开指标与进程资源采样

[两分钟压力与持续运行验收](../../inference-reliability-benchmark/validation/pressure-soak/2026-11-20/README.md)：Harness 0.4.5 的 `inference.metrics`、`harness.process.sample`、`kernel.clock` 在 SGLang 和 vLLM 的安装包部署中实际执行。启用公开指标的 `native-tp2.yaml` 与 vLLM PP=2 模板均通过启动、重启和释放；Benchmark 保存 SGLang 四例及 vLLM 两条 C4 的原始观测、安装包和首次 vLLM 启动失败记录。

## SGLang 两卡原生请求环境

[两张 H20 上的推理、重启和释放](sglang-native-tp2/2026-11-19/README.md)：安装包中的 `native-tp2.yaml` 使用 TP=2 和 4096 上下文，为原生请求 ID、批处理和 C3 长输入场景提供真实服务。

## vLLM 双版本容器

[安装包与规范模板实机验收](vllm-pp2/2026-11-19/README.md)：从 wheel 模板派生两份 commit 输入，首次推理和重启推理全部通过。

[两张 H20 上的 PP=2 验收与复跑命令](vllm-pp2/2026-11-17/README.md)：同一发布镜像中的 #6587 父提交和合并提交各执行首次推理与重启推理，四次请求均返回 HTTP 200 和四个输出 token，四个进程组均成功释放。

## 同一个单故障用例在四路和八路上执行

Harness `46749a1`（0.4.0）和 Benchmark `d276ae5`（1.3.0）在同一台 H20 宿主机上分别启动四路和八路 SGLang。两次提交安装相同的 wheel，执行同一份 `fault-kill-pause-scale-down.yaml`。设备、并行度和引擎启动参数见[四路模板](rank-topology/46749a1/dp4.yaml)和[八路模板](rank-topology/46749a1/dp8.yaml)。[实测用例原件](rank-topology/46749a1/fault-kill-pause-scale-down.yaml) · [输入 SHA-256](rank-topology/46749a1/inputs.json)

| 实测目标 | 故障前取得十个 token 的逻辑 rank | 实际移除 | 恢复后与本路基线逐个 token 一致的逻辑 rank | 判据 |
|---|---|---|---|---|
| [四路原始记录](rank-topology/46749a1/four/results/01-fault-kill-pause-scale-down.json) | 0、1、2、3 | 1 | 0、2、3 | 9/9 |
| [八路原始记录](rank-topology/46749a1/eight/results/01-fault-kill-pause-scale-down.json) | 0、1、2、3、4、5、6、7 | 1 | 0、2、3、4、5、6、7 | 9/9 |

暂停期间的推理返回 `503/paused`，恢复后发给已移除路由的推理返回 `503/inactive_rank`。两次运行各自的缩容回执和终态均匹配本次 `request_id`。独立进程采样覆盖注入前、注入后和释放后的进程集。验证程序核对了安装包、逐路原始响应、进程记录和离线复算；在含归档依赖的 Python 环境执行 `python validation/rank-topology/46749a1/verify_gpu.py` 可重做这些核对。[两次运行摘要](rank-topology/46749a1/verified.json) · [验证程序](rank-topology/46749a1/verify_gpu.py)

同一对 wheel 在 Linux 上通过 63 项 Harness 测试与 29 项 Benchmark 测试。稀疏编号、一个逻辑 rank 下多个 worker、连续缩至只剩一个 rank 及缺失观测的判定均使用受控输入验证。[Harness 测试输出](rank-topology/46749a1/harness-tests.txt) · [Benchmark 测试输出](rank-topology/46749a1/benchmark-tests.txt)

## 一次提交使用一份部署模板

Harness `759b9c9`（0.3.0）和 Benchmark `8e75b2a`（1.2.0）在 `airr20` 上使用相同的安装包和用例文件。两次独立提交均使用物理 GPU 1、2、3、4（NVIDIA H20）、Qwen3-30B-A3B-FP8 和 SGLang `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4`。两份部署模板含有各自的完整启动参数。[安装包、模板和原始记录](fixed-deployment/759b9c9)

| 提交 | 实际结果 |
|---|---|
| [关闭 FT，默认执行整套六例](fixed-deployment/759b9c9/noft/command.json) | `passed=2`、`failed=0`、`undetermined=4`，得分 2/6。在途请求和显式取消通过。其余四例实际调用 FT 状态接口，均收到 HTTP 503 和 `fault_tolerance_disabled`。对应任务产生 `operation_error`，判据缺少输出，各例均计入分母。[整套评分](fixed-deployment/759b9c9/noft/results/score.json) · [连续缩容记录](fixed-deployment/759b9c9/noft/results/02-fault-kill-pause-continuous-scale-down.json) |
| [FT pause，指定两例](fixed-deployment/759b9c9/pause/command.json) | 在途请求例观察到原请求以 `abort` 结束，判为 `false`。其后的健康集群缩容拒绝例核对了匹配本次请求 ID 的 `error_kind=no_failed_rank`，判为 `true`。本次只对提交的两例评分。[两例评分](fixed-deployment/759b9c9/pause/results/score.json) · [缩容拒绝记录](fixed-deployment/759b9c9/pause/results/02-healthy-scale-down-rejection.json) |

两次提交的第一例均在 DP0 已开始产生 token 时终止 DP1。关闭 FT 的部署交付 400 个输出 token，终态为 `length`。FT pause 部署交付 4 个输出 token，终态为 `abort`。同一份用例按观测判定，两次均未发送恢复命令。[关闭 FT 的原请求](fixed-deployment/759b9c9/noft/results/01-fault-kill-noft-native-inflight.json) · [FT pause 的原请求](fixed-deployment/759b9c9/pause/results/01-fault-kill-noft-native-inflight.json)

关闭 FT 的套件启动了五个进程组，最后两例共用一个就绪实例。FT pause 的两例分别使用一个进程组。七个进程组均在释放后报告 `remaining=0`，借用容器继续运行。容器进程表分别产生 35、16 份变化采样，每份至多观察到一个该端口的服务组，观察到的启动命令逐项符合相应模板的 `launch.argv`。八份结果均通过离线重放，`record.deployment.sha256` 与对应归档模板的原始字节一致。[关闭 FT 的会话](fixed-deployment/759b9c9/noft/results/session.json) · [进程采样](fixed-deployment/759b9c9/noft/processes.jsonl) · [FT pause 的会话](fixed-deployment/759b9c9/pause/results/session.json) · [进程采样](fixed-deployment/759b9c9/pause/processes.jsonl)

Linux 上对同一组已安装的 wheel 执行了 56 项 Harness 测试和 18 项 Benchmark 测试，全部通过。[Harness 测试输出](fixed-deployment/759b9c9/harness-tests.txt) · [Benchmark 测试输出](fixed-deployment/759b9c9/benchmark-tests.txt)

## 多个用例顺序切换启动配置

Harness `72aaebc`（0.2.0）和 Benchmark `128a001`（1.1.0）在 Linux 宿主机 `airr20` 上由同一条 `reliability-benchmark run` 提交六种用例、十次执行。三个配置共用容器、端口和四张 NVIDIA H20（物理编号 1、2、3、4）。服务是 Qwen3-30B-A3B-FP8，模型配置实读 128 个逻辑专家。每次提交有独立的 `run_id` 和结果文件。十次执行的 **126 项判据全部为真**。[命令原文](profile-sequence/72aaebc/command.json) · [实际部署与模型](profile-sequence/72aaebc/deployment.json) · [按顺序排列的会话记录](profile-sequence/72aaebc/results/session.json)

| 顺序 | 用例和完整记录 | 实际配置 | PGID | 通过判据 | 验证的衔接行为 |
|---:|---|---|---:|---:|---|
| 01 | [healthy-scale-down-rejection](profile-sequence/72aaebc/results/01-healthy-scale-down-rejection.json) | `sglang-ft-pause-r128` | 1112704 | 6 | 四路健康，缩容请求被引擎明确拒绝。 |
| 02 | [healthy-scale-down-rejection](profile-sequence/72aaebc/results/02-healthy-scale-down-rejection.json) | `sglang-ft-pause-r128` | 1112704 | 6 | 同一实例再次验证健康集群拒绝，两个控制请求使用不同的 ID。 |
| 03 | [fault-kill-noft-native-inflight](profile-sequence/72aaebc/results/03-fault-kill-noft-native-inflight.json) | `sglang-noft` | 1116448 | 9 | 关闭 FT 后，DP1 退出，DP0 已开始的流生成 400 个输出 ID 并正常结束。 |
| 04 | [fault-kill-pause-continuous-scale-down](profile-sequence/72aaebc/results/04-fault-kill-pause-continuous-scale-down.json) | `sglang-ft-pause-r384` | 1120574 | 22 | 第一趟 4→3→2→1。 |
| 05 | [fault-kill-pause-continuous-scale-down](profile-sequence/72aaebc/results/05-fault-kill-pause-continuous-scale-down.json) | `sglang-ft-pause-r384` | 1125602 | 22 | 第二次独立冷启动，再次从四路缩到一路。 |
| 06 | [fault-kill-pause-continuous-scale-down](profile-sequence/72aaebc/results/06-fault-kill-pause-continuous-scale-down.json) | `sglang-ft-pause-r384` | 1130621 | 22 | 第三次独立冷启动，再次从四路缩到一路。 |
| 07 | [fault-kill-pause-scale-down](profile-sequence/72aaebc/results/07-fault-kill-pause-scale-down.json) | `sglang-ft-pause-r128` | 1135668 | 10 | 切回 r128，在完整四路上移除 DP1。 |
| 08 | [fault-kill-pause-double-scale-down](profile-sequence/72aaebc/results/08-fault-kill-pause-double-scale-down.json) | `sglang-ft-pause-r128` | 1139843 | 11 | 从新的四路实例开始，先杀两路再提交一次缩容。 |
| 09 | [stream-explicit-cancel](profile-sequence/72aaebc/results/09-stream-explicit-cancel.json) | `sglang-ft-pause-r128` | 1144403 | 12 | 在新的四路实例上验证正常完成、错 rid 和显式取消。 |
| 10 | [healthy-scale-down-rejection](profile-sequence/72aaebc/results/10-healthy-scale-down-rejection.json) | `sglang-ft-pause-r128` | 1144403 | 6 | 复用上一个实例，验证流式取消之后仍可执行健康集群控制用例。 |

`session.json.environment` 记录了八组按先后顺序完成的 `start`、`ready`、`release`。每次释放均报告 `remaining=0`、`borrowed_container_running=true`。独立观察程序从容器进程表读取启动参数、PGID 以及每个 scheduler 的 PID，按状态变化保存样本。三次连续缩容分别登记三个不同的 `request_id`，各自在本次冷启动的原 DP0 上完成精度核对。[独立进程表采样](profile-sequence/72aaebc/processes.jsonl) · [观察程序](profile-sequence/72aaebc/observe_profile_sequence.py) · [服务参数映射](profile-sequence/72aaebc/deploy/lab-s-profiles.yaml)

**错配预检。** 向同一条命令提交健康集群和 noFT 两个用例，却只传 r128 的 FT 模板，CLI 返回 1 并点名第二例需要 `sglang-noft`。会话记录中的 `runs` 和 `environment` 都为空。[命令与退出码](profile-sequence/72aaebc/mismatched-template/invocation.json) · [会话记录](profile-sequence/72aaebc/mismatched-template/session.json)

## 离线核验

在 Harness Git 根目录用安装了本项目的 Python 执行。第一条复算单次连续缩容，第二条核对整条序列的原始输入、实参和判据、实际操作绑定、复用与释放顺序，以及独立采样的 PID。两只实机 wheel、六份 YAML、三份模板和操作目录随[本次归档](profile-sequence/72aaebc)提供。

```sh
reliability-harness replay validation/profile-sequence/72aaebc/results/04-fault-kill-pause-continuous-scale-down.json
python validation/check_profile_sequence.py validation/profile-sequence/72aaebc
python validation/check_archives.py
```

同一安装包在 Linux 上通过 53 项 Harness 测试和 14 项 Benchmark 测试。测试包括晚出现的配置错配、释放失败禁止后续启动、独占用例返回 `false` 或 `null` 后的隔离、第二轮精度错误阻止第三次故障，以及流终态少交付一个 token。[实机逐项输出](profile-sequence/72aaebc/cpu-tests.txt) · [故障与反例](regression-cases.md)

## 单例和公开 HTTP 操作的独立观测

[独立会话的数据集](lab-s/c7e9b33)使用 Harness `c7e9b33` 和 Benchmark `91a64aa`，逐例启动和释放进程，对单路与双路缩容、健康拒绝和显式取消保留了独立拓扑采样。在[达到上下文上限的 SSE 样本](lab-s/initial/stream-explicit-cancel/result.json)中，HTTP 200 与错误正文并存，`normal_terminal=false`。以上记录由 `check_archives.py` 按各批次保存的输入和绑定复算。

[操作文档](../doc/modules/operations.md)中的 `topology-response-shape` 另有一次借用服务的实机样本。`harness.net.http_request` 返回 HTTP 200、拓扑版本 1 和四个条目，三个判据均为真。会话只观测到 `ready`，`pgid` 和 `release` 都是 `null`。[样例 YAML](sdk-topology/c7e9b33/case.yaml) · [原始结果](sdk-topology/c7e9b33/result.json) · [会话记录](sdk-topology/c7e9b33/session.json)
