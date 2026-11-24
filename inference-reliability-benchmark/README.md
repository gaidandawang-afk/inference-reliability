# 推理引擎可靠性 Benchmark

本套件在用户选择的一份引擎部署上执行二十五个可靠性场景，共四十二个评分项：二十四个普通用例各一分，`sustained-load-stability` 声明十八个独立评分项。部署模板交给 Harness，决定启动命令、运行位置及服务端点。Benchmark 提交用例、检查观测并汇总分数。一次提交期间，所有用例共享同一份启动配置。破坏性用例可以通过 `engine_policy: isolated` 取得独立实例。

## 编写用例

在本仓库中打开 Codex，输入 `$reliability-author` 并描述要验证的行为。助手会根据当前操作目录生成 YAML，用 Benchmark 校验评分声明并通过 Harness 编译。临时用例保存在产品仓库外，可直接执行和计分；明确要求正式收录后，用例才会加入默认套件。[用例编写 skill](.agents/skills/reliability-author/SKILL.md)

```sh
reliability-benchmark validate --template /path/to/deployment.yaml /path/to/case.yaml
reliability-benchmark run /path/to/case.yaml --template /path/to/deployment.yaml \
  --output-dir results/authored-case
```

## 执行整套 Benchmark

在目标 Linux 宿主机上，从包含两个项目的 `rasbot/` 目录安装并运行：

```sh
python -m pip install ./inference-reliability-harness ./inference-reliability-benchmark
reliability-benchmark list
reliability-benchmark run --template inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r384.yaml \
  --output-dir results/suite-r384
```

`run` 省略用例时按 ID 排序运行全部打包用例。显式指定时接受包内 ID 或外部 YAML 路径，按命令行顺序逐次执行，重复提交每次独立计入结果。省略 `--template` 时，Harness 使用随包的 SGLang 本机默认模板。测量另一种部署时，使用另一份模板重新提交整套用例。[部署模板](../inference-reliability-harness/deploy/README.md)

```sh
reliability-benchmark show fault-kill-pause-continuous-scale-down
reliability-benchmark run healthy-scale-down-rejection fault-kill-noft-native-inflight \
  healthy-scale-down-rejection --template inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r128.yaml \
  --output-dir results/ordered
reliability-harness replay results/ordered/02-fault-kill-noft-native-inflight.json
```

## 分数和记录

`--output-dir` 指向新的结果目录。每个编号文件保存单次 `record` 和 `verdict`。`session.json` 记录本次部署、用例顺序、进程组和环境事件。Benchmark 在完整提交归档后生成 `score.json`。

普通用例省略 `metadata.scoring`，按整体 `verdict` 计一分。多项计分在同一用例的 `metadata.scoring.criteria` 中列出已有判据名，每项各一分。例如 `criteria: [delivery, latency]` 声明两个评分项。列表必须非空、不重复，名称须存在于用例的 `criteria`；Benchmark 在启动目标前检查声明。评分读取本次归档的 `record.metadata`，不依赖硬编码用例 ID 或当前包中的用例内容。[评分声明与完整示例](doc/cases.md#用例声明评分) · [评分 Schema](doc/scoring.schema.json)

| 字段 | 定义 |
|---|---|
| `total` | 本次提交的评分项数，含重复项。普通用例每次一项；声明独立计分的用例按 `metadata.scoring.criteria` 的项数计算。 |
| `passed`、`failed`、`undetermined` | 评分值分别为 `true`、`false`、`null` 的项数。普通用例使用 `verdict`，独立评分项使用声明的命名 `criterion_results`；缺失项保留在分母中，按 `null` 计零分。 |
| `score` | `passed / total`。例如六例中四例通过、一例为假、一例缺少输出，得分为 4/6。 |
| `items` | 含独立评分项时，记录其每项的 `case`、`criterion`、`value` 和 `points`。只有 `true` 得一分。 |

某个部署无法完成缩容、故障后的流式解码或显式取消时，相应用例保留在分母中。命令退出码 0 表示本次提交及评分已完成。提交中断时可查看已落盘的记录。

## 场景

| 用例 ID | 最少逻辑 DP rank 数 | 测量的行为 |
|---|---:|---|
| `fault-kill-pause-scale-down` | 2 | 终止一个 rank 的 scheduler，缩容后检查退出路由和全部幸存路由的推理。 |
| `fault-kill-pause-double-scale-down` | 3 | 先后使两个 rank 发生故障，一次提交移除两者，检查每条退出和幸存路由。 |
| `fault-kill-noft-native-inflight` | 2 | 一条路由已经开始解码时终止另一路，检查原请求交付的 400 个 token 和后续推理。 |
| `fault-kill-pause-continuous-scale-down` | 3 | 在同一实例上每轮移除一个 rank，直至剩余一条路由，逐轮验证请求、拓扑与生成结果。 |
| `healthy-scale-down-rejection` | 2 | 健康集群收到移除一个 rank 的请求，须以本次请求 ID 报告具体拒绝原因，并继续向该路由提供推理。 |
| `stream-explicit-cancel` | 无 | 分别观察正常请求、取消错误请求 ID、取消活动请求 ID，以及取消后的短请求。 |
| `c2-cpu-quota` | 无 | 按基线实际 CPU 消耗设置 quota，观察节流后能否持续交付，撤压后能否恢复。 |
| `c2-memory-reclaim` | 无 | 将 `memory.high` 设为基线当前用量的 95%，核对 high 事件及施压、恢复期间的服务表现。 |
| `c2-device-clock` | 无 | 对目标全部 GPU 设置由工作期基线派生的支持频点，核对实际降频及持续服务。 |
| `c2-slow-device` | 无 | 至少两块目标 GPU 中只限制一块的频率，检查设备不均衡下的持续服务及恢复。 |
| `c2-network-bandwidth` | 无 | 按基线 TX 速率设置接口带宽，核对实际限速事件及持续服务。 |
| `c4-generation-resource-soak` | 无 | 默认持续 120 秒，每轮并发长短生成，检查全程结果及每轮进程资源预算。 |
| `c4-disconnect-resource-soak` | 无 | 默认持续 120 秒，重复开长流、观察进展、断连、新请求及资源采样。 |
| `sustained-load-stability` | 无 | 固定速率负载预热 30 秒、采集基线 60 秒、计分 120 秒，停止发送后收束 30 秒；十三项资源指标和五项服务指标分别计分。 |
| `c3-01-short-exits-during-decode` | 无 | 短流生成 4 个 token 后，原长流仍完整生成 256 个 token。 |
| `c3-02-long-input-short-output` | 无 | 长流解码期间插入 2048-token 输入，混合与单跑均须交付 8 个输出 token；上下文至少容纳 2056 个 token。 |
| `c3-03-abort-one-of-three` | 无 | 只取消三条活动流中的第二条，分别核对第一条和第三条的完整输出长度及终态。 |
| `c3-04-close-one-connection` | 无 | 客户端断开一条 SSE 连接，分别核对另一条原流和断连后新建的探针流。 |
| `c3-05-invalid-sampling-isolation` | 无 | 非法温度只影响该请求，修正请求和原见证流都正常结束。 |
| `c3-06-live-rid-collision` | 无 | 使用活动请求的真实 ID 提交第二次请求，须拒绝碰撞，原请求仍可取消。 |
| `c3-07-rid-reuse-after-abort` | 无 | 收到取消终态和结束标记后，原 ID 可用于新提示词和 7-token 预算。 |
| `c3-08-rid-reuse-after-length` | 无 | 原 ID 自然生成 11 个 token 后复用，新请求只交付自己的 3 个 token。 |
| `c3-09-batch-result-order` | 无 | 两批交换长短预算，逐位置核对返回 ID、长度和终态。 |
| `c3-10-repair-rejected-batch` | 无 | 拒绝批内重复 ID 后，只修正第二个 ID 即可重新提交。 |
| `c3-11-short-finishes-before-long-abort` | 无 | 收齐短流的四个 token、终态和结束标记后才取消长流。 |

C3-02、05—10 使用 SGLang 原生 `/generate` 的输入、请求 ID 和批处理协议；03、07、11 还依赖显式取消。可用 [native-tp2.yaml](../inference-reliability-harness/deploy/templates/sglang/airr20/native-tp2.yaml) 运行全部 11 条 C3。01、04 仅使用统一的流式操作。

C2 指外部资源约束达到极限时持续提供服务的工况。五个 C2 用例已纳入套件，各按整体判定计一分：连续发送 0.5 请求/秒、每请求 64 token，计划依次运行 30 秒基线、60 秒施压、30 秒恢复；限制值由本次资源基线派生，压力必须实际生效。请求延迟基线只采用施压前已完整结束的请求，跨入压力区间的在途请求也接受压力判定。`service_values.actual_limit_seconds` 和 `service_values.recovery_seconds` 报告实际控制时间对应的时长，计划 60 秒不等于严格维持限制 60 秒。GPU 默认从目标 leader 的 `CUDA_VISIBLE_DEVICES` 发现，限制操作显式声明 `restore_clock: default`。五例已通过受控正反例验证；[本轮 Linux/GPU 实机验收](validation/external-resource/2026-11-23/README.md)为 SGLang 5/5、vLLM 4/5，vLLM 唯一零分是 CPU 用例的基线进程连续性不满足。执行、归档、评分复算和资源恢复均完成。[执行、判据与验证范围](doc/pressure-soak.md#外部资源约束)

持续运行的负载、持续时间、资源作用域及十八项评分见[资源约束与持续运行用例](doc/pressure-soak.md)。持续负载的默认计分阶段为 120 秒，预热、基线与收束另计。持续负载的资源积累同时检查趋势和幅度，速率及服务表现相对本次通过允许变化检查的基线判定；基线缺测或不可校准的选中项计零分并保留分母。持续负载通过 `inference.load.*` 调用可复用的发生器，计算使用通用 `kernel.transform`，评分只由 Benchmark 定义。

需要操作 rank 的用例先从当前目标读取 scheduler 清单。Benchmark 提供的 `benchmark.rank_layout` 按实际 `dp_rank` 对进程分组，对逻辑编号排序。需要保留推理路由时选最小编号，移除目标从下一编号按序选择。例如观察到 `[3, 8, 11, 19]`，双故障用例保留 3，依次终止 8 和 11，恢复后分别核对 3 和 19 的输出。一个 rank 下的多个 worker 共同构成该路由的故障目标。实际路由数低于表中下限时，用例记录条件为假，并计入本次评分。[用例文件](src/reliability_benchmark/cases) · [各阶段的输入和判据](doc/cases.md)

用例使用已注册的 `operation_id` 及其返回字段。在本项目根目录使用同一份部署模板可检查操作签名与用例绑定。

```sh
reliability-harness operations --template ../inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r384.yaml
reliability-benchmark validate --template ../inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r384.yaml src/reliability_benchmark/cases/*.yaml
python -m unittest discover -s tests -v
```
