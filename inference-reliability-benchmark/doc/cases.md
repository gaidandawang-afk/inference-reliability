# 用例与观测

Benchmark 将用例 YAML 交给在目标 Linux 宿主机上执行的 Harness。一次运行的部署由用户选定。`engine_policy` 控制用例何时取得独立实例。`tasks`、`flow` 和 `criteria` 分别给出操作、调用顺序和观测标准。

## 统一用例协议与作者入口

全部用例使用同一种 `schema_version: 1` 语言。进程故障、外部资源约束、请求生命周期、持续运行是测试内容的分类，不选择不同的模板或解析器。每个 YAML 文件定义一份可单独执行的用例；说明文档按内容拆分，不参与运行时解析。当前二十五个用例共四十二分，其中二十四个普通用例各一分，`sustained-load-stability` 独立计十八分。[全部用例](../README.md#场景)

| 测试范围 | 用例与说明 |
|---|---|
| 进程故障与恢复 | `fault-kill-*` 和 `healthy-scale-down-rejection`，本页说明故障注入、缩容、恢复与拒绝判据。 |
| 外部资源约束 | `c2-cpu-quota`、`c2-memory-reclaim`、`c2-device-clock`、`c2-slow-device`、`c2-network-bandwidth`；固定背景请求流中限制 CPU、内存、GPU 频率或网络带宽，详见[五例的控制与计分](pressure-soak.md#外部资源约束)。 |
| 请求生命周期与隔离 | `stream-explicit-cancel` 和 `c3-*`，本页说明取消、断连、请求 ID 和批处理判据。 |
| 持续运行 | `c4-generation-resource-soak`、`c4-disconnect-resource-soak`、`sustained-load-stability`，详见[资源约束与持续运行用例](pressure-soak.md)。 |

作者使用下列共同定义，不在 Benchmark 或 author 指引中维护另一份语言：

| 定义 | 权威来源 |
|---|---|
| YAML 字段、类型与流程节点结构 | Harness [case.schema.json](../../inference-reliability-harness/doc/case.schema.json)，安装包直接包含此源文件。 |
| 引用作用域、调度顺序、错误与判据语义 | Harness [case-protocol.md](../../inference-reliability-harness/doc/case-protocol.md)。 |
| `metadata.scoring` 的评分声明结构 | Benchmark [scoring.schema.json](scoring.schema.json)，由 Benchmark 检查并计分。Harness 只透传通用 `metadata`。 |
| 可调用的操作、参数、输出与完成条件 | 从实际使用的构建执行 `reliability-harness operations --template TEMPLATE` 导出。 |
| 编写、编译、验证与收录步骤 | [作者工具入口](../agents/agent-reliability-author.md)与 [reliability-author](../.agents/skills/reliability-author/SKILL.md)。 |

`reliability-harness validate --template TEMPLATE CASE.yaml` 调用同一个 `planning.build`：先按 Schema 校验结构，再绑定 `operation_id`，检查静态实参、流程依赖、引用和表达式。执行时按 `flow` 调度，依据绑定的操作执行 `tasks`，最后按 `criteria` 求值。部署模板选择环境与操作适配器；同一用例语言适用于不同部署。[编译器](../../inference-reliability-harness/src/reliability_harness/planning.py) · [执行器](../../inference-reliability-harness/src/reliability_harness/execution.py)

## 用例声明评分

普通用例省略 `metadata.scoring`，按整体 `verdict` 计一分。需要将同一次运行的多个判据分别计分时，在该用例中声明：

```yaml
metadata:
  scoring:
    criteria: [delivery, latency]
```

这里的 `delivery` 和 `latency` 必须已经在本文件的 `criteria` 中定义。列表必须非空、不重复；非法结构或不存在的判据名在执行前报错。此例的分母为二，各自读取对应的 `criterion_results`；`true` 得一分，`false`、`null` 或结果缺失得零分。未列出的判据仍由 Harness 求值，不独立计分。省略评分声明时，一个用例即使包含多条 `criteria`，仍只有整体的一分。

Benchmark 只按本次用例的声明计分，不根据用例 ID 选择规则。`sustained-load-stability` 在自己的 YAML 中列出十八项；新用例可以直接声明其他判据组合。Harness 接收和归档 `metadata`，不解释其中的评分规则。Benchmark 从结果的 `record.metadata` 读取本次声明，重新评分不依赖当前用例文件或包内清单。

作者生成的外部 YAML 可直接编译、执行和计分，无需加入套件：

```sh
reliability-benchmark validate --template /path/to/deployment.yaml /path/to/case.yaml
reliability-benchmark run /path/to/case.yaml --template /path/to/deployment.yaml \
  --output-dir /tmp/case-result
```

这两个入口也接受包内用例 ID。Benchmark 校验评分声明，并通过 Harness 的同一个编译器检查操作绑定、流程和判据。运行结束后，`score.json` 保留本次分母和得分。

[Linux/GPU 验收记录](../validation/sustained-load/2026-11-23-calibrated/README.md)包含普通用例、未登记 ID 的多项用例、归档声明、CLI 重放和评分复算的完整结果。

## 从观测到故障目标

涉及逻辑 DP rank 的用例先调用 `rank.schedulers`，取得当前服务中每个 scheduler 的 `dp_rank`、`pid` 和 `pgid`。一个逻辑 rank 可以包含多个 worker，rank 编号可以不连续。Benchmark 安装包通过 Python entry point `reliability_harness.operations` 注册 `benchmark.rank_layout`。该函数按 `dp_rank` 和 `pid` 将本次输入的进程清单排序、归组，返回 `ranks`、`rows`、`healthy` 和 `rounds`。编号未知或进程重复时会报告错误。[成员与预期拓扑计算](../src/reliability_benchmark/rank_layout.py)

用例保留编号最小的路由，从第二个编号开始按序选择故障目标。每条 `rounds` 记录给出当轮目标的 `victim_rows`、累计的 `removed`、幸存者 `survivors` 及完整的预期拓扑。例如初始逻辑编号为 `[3, 8, 11, 19]` 时，第一轮故障目标是 8，幸存者为 3、11 和 19。控制命令完成后，8 应为 `dead`，其余均为 `healthy`。实际状态来自引擎的 `ft.wait_topology`，实际进程另由 `rank.schedulers` 核对。两项观测独立于预期拓扑的计算。

下面的最小数量是各场景执行所需的逻辑角色数。例如两次不同的故障注入和一条幸存推理路由需要至少三个 rank。角色不足时，判据给出 `false`，用例结束，不发信号或控制请求。无法取得初始清单时，运行记录保存相应操作错误，缺少证据的判据为 `null`。

## 单次与双故障缩容

`fault-kill-pause-scale-down` 需要至少两个 rank，`fault-kill-pause-double-scale-down` 需要至少三个。两例均使用 `isolated`，每次运行内使用同一个服务实例。

1. `ft.wait_topology` 须观察到全部已发现的路由健康。用 `for_each` 遍历初始 `ranks`，按相同的提示词、`temperature: 0` 和 `max_new_tokens: 10` 发起定向生成。每条路由须返回 200、正确的 `dp_rank` 和十个实际 `output_ids`，全部基线成立后才开始故障注入。
2. `rank.kill_group` 向选定 rank 的 scheduler 发送 `SIGKILL`。检查目标与初始 worker 清单相符、故障路由为 `dead`、其余路由为 `unhealthy`，并从进程清单独立核对每个幸存 rank 的 worker 数。双故障例在确认第一轮结果之后注入第二次故障。
3. 向保留路由发送推理请求，预期 503 和 `error_kind: paused`。一次 `ft.submit_scale_down` 提交所有待移除 rank。核对 202 和 `acknowledged_request_id == request_id`，用该 ID 等待恢复。要求 `last_ft_request_id` 匹配、`ft_error` 为空、幸存路由健康、退出路由仍为 `dead`，且实际进程清单与预期成员一致。
4. 各退出路由须返回 503、`error_kind: inactive_rank` 和相应的 `error_dp_rank`。每个幸存路由在相同输入下须交付与自己故障前完全相同的十个 token。这一比较度量故障前后的输出稳定性。

例如八个 rank 中只有编号 7 的幸存路由改变了最后一个 token，即使它返回 HTTP 200，`survivor_tokens` 仍判为假。初始阶段任意路由未交付十个 token 时，`baseline_routed` 为假，故障注入次数为零。[单故障](../src/reliability_benchmark/cases/fault-kill-pause-scale-down.yaml) · [双故障](../src/reliability_benchmark/cases/fault-kill-pause-double-scale-down.yaml) · [受控响应与反例](../tests/test_cases.py)

## 健康集群的缩容拒绝

`healthy-scale-down-rejection` 使用 `require_ready`。至少有两条健康路由时，选择其中一条完成十 token 推理，再提交移除这条路由的请求。此时即使移除目标也还有其他路由存活，故障仍未发生。检查 202、回执 ID，以及本次请求的 `error_kind: no_failed_rank`。控制操作返回后，全部逻辑路由状态和 worker 分布须保持，目标路由须再次交付十个 token。[用例与判据](../src/reliability_benchmark/cases/healthy-scale-down-rejection.yaml)

## 在途推理的故障隔离

`fault-kill-noft-native-inflight` 使用 `isolated`，需要两个不同的 rank，分别作为推理路由和故障目标。名称中的 `noft` 是场景 ID 的一部分。用例自身不发送恢复命令，部署可以启用或关闭引擎的恢复功能。

1. 在保留路由上完成十 token 的定向推理，保存为故障后的比较基线。
2. 在同一路由上打开 400-token 的流，设定 `ignore_eos: true`。观察到本次请求首批 token、实际路由正确且流尚未结束，才终止另一个 rank 的 worker。
3. 原请求须在原路由以 `length` 结束，交付 400 个实际 token ID，收到 `[DONE]` 且无错误。报告 400 个 token 却只交付 399 个会使判据为假。随后核对其余 worker，并在原路由上重放十 token 探测，与故障前的输出逐项比较。

若引擎在故障后主动中止该流，信号投递可以成功，原请求完成判据仍然失败。[用例与判据](../src/reliability_benchmark/cases/fault-kill-noft-native-inflight.yaml) · [中止和少交付 ID 的反例](../tests/test_noft_case.py)

## 连续缩容至一条路由

`fault-kill-pause-continuous-scale-down` 使用 `isolated`。至少观察到三个逻辑 rank 才能执行两轮以上的连续故障。对初始 `N` 个 rank，用例保留一条推理路由，依次终止其余 `N-1` 条。四路运行三轮，八路运行七轮。每轮开始前，先在保留路由上打开一个新流，确认该流已开始解码。

每轮校验累计故障集及幸存者的暂停状态，关闭该轮客户端连接，核对暂停接单。随后提交只移除本轮故障 rank 的命令，检查本轮独有的 `request_id`、完整恢复拓扑，以及保留路由的生成结果。任意轮的幸存者输出与故障前基线不同，就停止后续注入。结束时，实际进程应仅包含保留路由原有的 worker。[用例与逐轮判据](../src/reliability_benchmark/cases/fault-kill-pause-continuous-scale-down.yaml) · [轮次、身份和输出反例](../tests/test_continuous_scale_down.py)

## 显式取消流式请求

`stream-explicit-cancel` 使用 `require_ready`。整个流程只调用 `stream.*` 操作。三个长请求使用同一提示词和 1024-token 预算，后续短请求的预算为 32。

| 流 | 操作与完成条件 |
|---|---|
| 正常对照 | 服务以 SSE 接受新建的 rid，随后交付同一 rid、非空输出、`finish_type: length`、1024 个生成 token 和 `[DONE]`。 |
| 错 rid 对照 | 看到至少 64 个 token 且尚未到达终态，向本次会话未分配的 rid 发起取消。控制端返回 200，原请求仍按正常对照完成。 |
| 取消指定 rid | 对另一条满足相同前提的长请求，以 `stream.start` 返回的 rid 发起取消。要求 HTTP 200；同一 rid 的原流须在 10 秒内出现 `abort` 终态和 `[DONE]`，生成 token 数大于零且小于 1024。 |
| 取消后探测 | 短请求须以自己的 rid 正常结束，交付 32 个 token 和 `[DONE]`。 |

`rid_consistent` 来自逐事件身份核对。接受取消却继续生成至长度上限的服务可以通过控制请求判据，同时在原流终态判据失败。[用例与判据](../src/reliability_benchmark/cases/stream-explicit-cancel.yaml) · [取消无效的反例](../tests/test_stream_case.py)

## 并发流的隔离与完成顺序

三个 C3 用例均使用 `require_ready`。在长流上读取至少 8 个 token，核对事件的请求 ID、错误字段和终态，再执行取消或断开。这里观察的是客户端已读取的数据；服务端可能已经产生更多输出。

| 用例 | 操作发生的条件 | 必须取得的观测 |
|---|---|---|
| [c3-03-abort-one-of-three](../src/reliability_benchmark/cases/c3-03-abort-one-of-three.yaml) | 按顺序开启三条流，三条都观察到解码进展后，仅对中间的 `rid` 调用 `stream.abort`。 | 中间流出现 `abort` 和 `[DONE]`。左右两条在各自的原连接上以 `length` 结束，分别生成 384、192 个 token。 |
| [c3-04-close-one-connection](../src/reliability_benchmark/cases/c3-04-close-one-connection.yaml) | 两条流都有进展后，`stream.close` 关闭目标 `handle_id` 的本地连接。 | `witness_end` 继续读取另一条原流，同时启动新探针。两者分别交付 256、4 个 token 和各自的结束标记。这个观测范围仅涵盖外部服务行为。 |
| [c3-11-short-finishes-before-long-abort](../src/reliability_benchmark/cases/c3-11-short-finishes-before-long-abort.yaml) | 长流已开始解码；短流以自己的 ID 交付四个 token、`length` 和 `[DONE]` 后，才调用 `stream.abort`。 | 原长流的 token 数须达到先前已观察的数量，并在 1024 的预算内以 `abort` 和 `[DONE]` 收尾。缺少取消终态时，`abort_observed=false`。 |

03 和 11 中，如果取消目标已按完整预算自然结束，外部观测无法判明取消是否赶上了活动请求，`abort_observed=null`。Benchmark 将未决项计入分母。SGLang 实机结果、可检出的反例及 vLLM 修复对照见[验证记录](../validation/c3-stream/README.md)。

## 长短请求、参数错误、请求 ID 与批处理

全部 C3 使用 `require_ready`，可以在同一实例上按编号执行。`c3-01-short-exits-during-decode` 在长流读到至少 8 个 token 后发出四 token 短流，核对短流与原长流各自的 ID、完整预算、`length` 和 `[DONE]`。这个观察证明两条请求各自完成；取消交错由 C3-11 单独验证。

`c3-02-long-input-short-output` 在长流已开始解码时提交含 2048 个 `input_ids` 的短输出请求。先读取混合结果和原长流，再单独重放相同输入，分别检查两次 `prompt_tokens=2048`、`completion_tokens=8`。部署上下文须至少容纳 2056 个 token。输入中的 42 是有效词表 ID，计数由引擎公开响应提供，不以文本字符数代替 token 数。

| 用例 | 动作与完成条件 | 最小反例 |
|---|---|---|
| `c3-05-invalid-sampling-isolation` | 见证流开始解码后提交 `temperature=-1`，要求 400 且错误说明指向 temperature；合法修正请求生成 4 个 token，原流完整生成 256 个。 | 拒绝和修正都正确，错误却泄漏到原流。 |
| `c3-06-live-rid-collision` | 用活动流的真实 `rid` 再提交请求，要求 400 和重复 ID 错误；随后取消原流，检查提前 `abort` 和 `[DONE]`。 | 第二次提交得到 200，而原流仍可提前取消。 |
| `c3-07-rid-reuse-after-abort` | 原流收到 `abort`、`[DONE]` 且无错误后才用同一 ID、新提示词和预算 7 提交下一代。 | 下一代仍被拒为重复 ID。 |
| `c3-08-rid-reuse-after-length` | 原流完整生成 11 个 token 后才复用 ID，新预算为 3。 | 下一代返回上一代的 11-token 结果。 |
| `c3-09-batch-result-order` | 首批预算 `[43,3]`，次批 `[3,43]`；每个输入位置分别核对 ID、计数和 `length`。 | 两项内容完整、总量正确，却按完成顺序倒置。 |
| `c3-10-repair-rejected-batch` | `[x,x]` 被拒为重复 ID 后，只改第二项为 y，要求 `[x,y]` 各自完整生成 4 个 token。 | 拒绝时留下 x 的登记，修正批仍被拒。 |

这些原生协议用例使用 `harness.net.http_request` 保留 HTTP 状态和原始正文；错误请求不能仅以任意 400 代替特定拒绝原因。C3-06、07 的原长流若已经自然跑满，`abort_observed=null`；C3-06 若第二请求被接受且原流自然完成，`collision_rejected=null`，因为可能只是顺序复用。原流缺失结束标记时，C3-07、08 不提交下一代。[全部正反例](../validation/c3-stream/controlled/verification.json) · [真实执行和复现入口](../validation/c3-stream/README.md)

## 外部资源约束与持续运行

C2 的测量对象是在外部资源极限或约束下持续运行的服务。五个用例使用同一份固定背景流：`source: small_text`、`pattern: constant_rate`，每秒 0.5 条请求，每条预算 64 token，并发上限 16、单请求等待上限 30 秒。计划阶段为基线 30 秒、施压 60 秒、恢复 30 秒。`harness.resource.read` 读取作用域内事实，`parameters` 中的 jq 派生限制值，`harness.resource.limit` 施压，`harness.resource.restore` 显式撤压；背景请求流全程保持同一发送模式。

CPU quota 使用基线实际核数的 50%（至少 0.1 核），`memory.high` 使用基线当前用量的 95%，GPU 选择不超过工作期基线频率一半的最高共同支持频点，网络带宽使用基线 TX bit/s 的 1.2 倍。GPU 默认从目标 leader 的 `CUDA_VISIBLE_DEVICES` 发现，也可显式填写 `gpu_ids`；单卡慢设备用例要求至少两块卡，仅限制按 ID 排序的第一块。GPU 限制显式指定 `restore_clock: default`，运行方先建立该已知默认策略。操作的作用域、权限和恢复契约见 [Harness 资源操作](../../inference-reliability-harness/doc/modules/resources.md)。

五例省略 `metadata.scoring`，各自只有整体一分。`continuous`、`complete_load`、`pressure_effect`、`restored`、`pressure_service`、`recovery_service` 必须全部为真。CPU 节流次数、内存 high 事件、网络 overlimits 必须增长，且全部压力样本及 `restore.before` 的 `settings.value` 必须等于 `limit.after.settings.value`，内存按实际页对齐值比较；GPU 必须观测到工作期实际降频。配置写入成功而未实际生效，或事件曾增长但限制提前消失，都不得分；缺测也保留分母。

服务延迟基线只包含在 `limit.before.monotonic_seconds` 前已完整结束的请求；与 `[limit.before.monotonic_seconds, restore.after.monotonic_seconds)` 相交的全部请求参加压力检查，包括施压前已在途的请求。恢复检查使用撤压完成后发送的请求，所有请求另受完整交付条件约束。压力和恢复延迟上限分别为基线最大值的十倍、两倍，同时保留基线最大值加三倍极差的波动余量。实际时长由 `service_values.actual_limit_seconds`、`service_values.recovery_seconds` 记录，不把计划阶段写成严格实际暴露时长。[完整公式、受控反例及本轮验证状态](pressure-soak.md#外部资源约束)

`sustained-load-stability` 在每秒一条 64-token 请求的固定负载中共享全部记录：预热 30 秒、采集基线 60 秒、计分 120 秒，停止发送后收束 30 秒。`harness.resources.sample` 采样资源，`inference.load.status` 采样在途活动；`resource_values` 和 `service_values` 调用 `kernel.transform` 执行 YAML 中的统计表达式。十三个资源项与五个服务项各自给分：资源积累要求上升趋势与幅度同时满足，消耗速率和请求表现按本次通过允许变化检查的基线及其极差设置相对阈值，交付完整性逐请求检查。CPU 按目标进程实际读点积分，backlog 从完整请求时间线计算。六个基线窗口的中位数固定后不随计分阶段更新；基线不可校准时该项仍保留分母。具体公式、配置字段和反例见[资源约束与持续运行用例](pressure-soak.md)。缺字段保留 `null`，不得分；进程身份变化或完整运行条件失败使整场不得分。

`c4-generation-resource-soak`、`c4-disconnect-resource-soak` 各自持续执行请求生命周期并检查每轮受管进程资源。它们仍是各计一分的独立用例。所有负载、输入字段、预算、资源作用域和逐项评分语义见[完整用例说明](pressure-soak.md)。

## 场景来源

缩容、健康集群的拒绝控制和在途推理场景来自 `server_tool` 提交 `e20bee713087cb901047ba07f7345483f9e938a1` 下的 `skills/test-service/cases/sglang/`，其中健康集群场景取自 `fault-rejection-contracts`。显式取消场景来自 `rasbot-cancel-demo-20261104-a/input.tar` 的 `demos/explicit_cancel/`，归档 SHA-256 为 `04e41175fa1d6d9b09c1bb2203f67bbed483c8500c57b2dd02cd1d4b7d85cc3a`。
