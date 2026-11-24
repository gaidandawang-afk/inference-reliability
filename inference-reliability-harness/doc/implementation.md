# Harness 实现导读

阅读顺序是入口与模板、用例构建、执行器、操作实现、结果判定。下面追踪复用负载组件的持续运行、临时资源限制，以及带故障控制的缩容用例。这些流程共用同一个执行器和记录结构。

## 源码入口与职责

| 源码 | 阅读重点 |
|---|---|
| [cli.py](../src/reliability_harness/cli.py)、[batch.py](../src/reliability_harness/batch.py)、[api.py](../src/reliability_harness/api.py) | CLI 先构建全部用例，再初始化一个会话。`Harness._run_plan` 连接环境、执行与判定，CLI 最后保存 JSON。 |
| [environment.py](../src/reliability_harness/environment.py)、[_linux_scope.py](../src/reliability_harness/_linux_scope.py) | 从部署模板解析容器、提交和启动命令；在目标命名空间内核验 PGID 与进程启动身份。 |
| [planning.py](../src/reliability_harness/planning.py)、[formats.py](../src/reliability_harness/formats.py) | 校验输入、绑定 operation、保留运行时引用。 |
| [execution.py](../src/reliability_harness/execution.py) | Task、attempt、分支可见性、流程推进和 `HandleTable` 活动对象的生命周期。 |
| [operations.py](../src/reliability_harness/operations.py)、[engine_operations.py](../src/reliability_harness/engine_operations.py) | `Registry`、内核纯数据函数、统一引擎契约。 |
| [load.py](../src/reliability_harness/load.py)、[streaming.py](../src/reliability_harness/streaming.py)、[vllm.py](../src/reliability_harness/vllm.py)、[net.py](../src/reliability_harness/net.py) | 小样本来源、发送时序、SSE 解析、协议字段以及连接归属。 |
| [observability.py](../src/reliability_harness/observability.py) | 公开引擎指标与 Linux 资源采样入口，输出字段不包含预算或评分。 |
| [resource_control.py](../src/reliability_harness/resource_control.py)、[_resource_backend.py](../src/reliability_harness/_resource_backend.py) | 通用资源读取、限制与恢复；原始设置、实际作用域、Linux 控制接口以及现有句柄生命周期。 |
| [evaluation.py](../src/reliability_harness/evaluation.py) | 引用求值、jq、各项判据及离线复算。 |

[可检索的当前模块与签名](class-diagrams.html) · [真实调用路径](sequence-diagrams.html) · [结果字段](interface-design.md)

## 持续运行用例如何调用负载组件

[sustained-load-stability.yaml](../../inference-reliability-benchmark/src/reliability_benchmark/cases/sustained-load-stability.yaml) 调用 `inference.load.start`，传入 `source: small_text`、`pattern: constant_rate`、`requests_per_second: 1`、`concurrency: 16`、`max_new_tokens: 64`。YAML 只选择负载行为和参数。

1. `api.default_registry` 调用 `engine_operations.declare` 发布契约，由 `sglang.register` 或 `vllm.register` 调用 `load.bind` 装配实现。
2. `load.bind` 中的 `start` 创建 `Load`，把对象及 `close` 登记到 `ctx.handles`，返回 `handle_id`。后台任务直接持有 `Load` 与 `target`，不会在该次调用结束后使用已失效的 `ctx.handles`。
3. `Load.run` 为每个已计划请求安排调用，`sample_text` 产生内容，`receive` 从 `net.open_response` 取得连接并持续读取 SSE。`GenerationStream.consume` 或 `CompletionStream.consume` 校验请求 ID 与累计 token 数。`output_events` 记录客户端收到有效新增输出的时间和累计 token 数。
4. 用例循环调用 `harness.resources.sample` 和 `inference.load.status`，后台负载继续发送并读取请求。`inference.load.collect` 等待负载收束，返回每条请求的完成事实。请求失败仍保留对应行。
5. 用例计算资源与请求时间窗口，并按自身声明检查完整交付、持续表现与排空。组件不替用例判定这些条件。

## 持续负载如何采样、计算和判分

[sustained-load-stability.yaml](../../inference-reliability-benchmark/src/reliability_benchmark/cases/sustained-load-stability.yaml) 启动一次固定速率负载，依次覆盖 30 秒预热、60 秒基线和 120 秒计分阶段，停止发送后留 30 秒收束。`repeat` 依次执行 `sample`、`status`、`checkpoint` 和 `spacing`；负载的发送和读流继续由同一个 `Load` 对象执行。阶段边界、采样间隔、窗口长度和预算属于用例。

`harness.resources.sample` 经 `Target.scope("resource_details", ...)` 读取目标资源。`processes` 保留逐进程身份与值，`metrics` 保存有单位约定的观测，`sources` 和 `errors` 说明实际计量范围及缺值。存储目录、专属 GPU、容器资源范围由调用参数声明。[资源采样的字段与作用域](modules/resources.md)

`_process_resources` 读取每个 PID 的 `stat` 后立即记录 `cpu_sampled_at`，用 `cpu_tick_seconds` 将 CPU ticks 转成秒。`process_cpu_seconds` 汇总受管进程组，随后读取的 cgroup `cpu_seconds` 保留容器辅助进程的消耗；两份计数分别返回。按 PID 与 `start_time` 对齐前后样本，才能区分 CPU 增量与进程成员变化。采样器不将 `cpu_capacity_cores` 转成通过阈值，也不在缺值时填入零。

`checkpoint` 是用例中的普通 `kernel.transform` 任务。它只接收当前 `status`、`sample`、`baseline_processes` 和 `end_at`，用负载状态、计划终点与进程身份计算是否结束循环，返回一个布尔值。`repeat.until` 直接引用 `/current/checkpoint/output`。执行器和后台读流运行于同一事件循环；测量期间的循环判断使用这些当前输入，避免每轮把不断增长的全部 `runs`、`rounds` 转换为 jq 输入而阻塞响应读取。采样历史仍完整保存在原有记录中。

负载收束后，`kernel.transform` 接收 `value` 与 `jq`。`operations._transform` 复用 `evaluation.compile_filter`，只允许恰好一个 JSON 输出。用例自己的 jq 计算窗口、基线、增幅、连续超限次数以及逐请求交付结果。数据写入普通 `record.runs.resource_values` 和 `record.runs.service_values`，无需另一个结果协议。

最终 `criteria` 引用这些结果。Benchmark 的 [scoring.score](../../inference-reliability-benchmark/src/reliability_benchmark/scoring.py) 读取本次用例归档的 `metadata.scoring.criteria`，为声明的每项分别计分，只有 `true` 得 1 分。Harness 返回事实和三值判定，不包含这些名称或评分规则。

请求事实、采样与计算结果都先在内存。`cli.save_json` 在用例结束后保存 `{record, verdict}`，`evaluation.replay` 使用归档判据和记录复算。可从 `record.runs` 追到每次参数、操作绑定、尝试和返回值。

## 临时资源限制如何恢复

[`harness.resource.read`、`harness.resource.limit`、`harness.resource.restore`](modules/resources.md#资源控制契约) 是 `api.default_registry` 注册的通用操作。调用者选择 `resource`、目标选择参数和 `value`；后端不读取用例 ID、负载速率或评分标准。

1. `resource_control._controller` 构造绑定当前 `Target` 的 `ResourceController`。`read` 在 Linux 后端解析实际 cgroup、物理 GPU 或私有容器网络接口，返回设置、计数、设备与进程身份。
2. `limit` 先读原状态，构造 `_Lease` 并将其 `close` 登记到当前 `HandleTable`，随后执行修改。`requested` 保存原始实参，`before`、`after` 保存控制前后事实。CPU/内存写入后回读；GPU 的命令接受值与设备实际工作频率分别保留。
3. 用例继续运行负载并读取资源，以自身判据检查实际控制效果。写入成功不代表 CPU 已节流、内存已回收或 GPU 已在工作期降频。
4. `restore` 取得原句柄，恢复保存的 cgroup 设置或显式声明的 GPU 策略；网络仅删除该句柄自己的 TBF。恢复成功后移除句柄，失败时保留供既有清理流程重试。修改和恢复串行；超时取消等待正在进行的修改结束，避免恢复与迟到写入互相覆盖。

所有调用仍生成普通 TaskRun，参数派生和服务判定使用现有 `kernel.transform` 与 `criteria`。GPU 默认策略、私有 netns、cgroup 写权限及一次性 helper 的具体条件见[资源操作与资源口径](modules/resources.md)；控制操作的受控生命周期验证见 [`test_resource_control.py`](../tests/test_resource_control.py) 和 [`test_resource_backend.py`](../tests/test_resource_backend.py)。

## 带故障控制的缩容用例

`fault-kill-pause-scale-down` 要求从全新实例开始。相同的 YAML 可以在不同作业中使用。下表追踪它如何取得各 rank 的基线、终止一个逻辑路由的全部 scheduler、等到控制请求完成，并将每个幸存 rank 的实际输出与本次基线对应起来。[完整用例](../../inference-reliability-benchmark/src/reliability_benchmark/cases/fault-kill-pause-scale-down.yaml)

## 从命令到操作调用

| Python 入口 | 输入与实际工作 | 交给下一步的数据 |
|---|---|---|
| `reliability_benchmark.cli.main` | 用 `importlib.resources.as_file` 按提交顺序取出各份打包用例，调用一次 Harness CLI。 | 有序的 `--case` 列表、可选 `--template`、新输出目录。[Benchmark 入口](../../inference-reliability-benchmark/src/reliability_benchmark/cli.py) |
| `batch.prepare_cases`、`planning.build` | CLI 读入部署模板并装配操作注册表。构建器解析每份 YAML、校验 Schema 和局部依赖，用 `Registry.resolve` 绑定操作。 | 按提交顺序排列的 `PreparedCase` 列表，每项包含 `path`、`plan` 和 `bindings`。[批次](../src/reliability_harness/batch.py) · [构建](../src/reliability_harness/planning.py) · [绑定](../src/reliability_harness/operations.py) |
| `cli._run`、`Harness.__init__` | 为整次运行创建一个会话。`environment.initialize` 按模板解析端点，在受管部署中启动 `launch.argv`、记录 PGID，并按 `ready` 探测服务。 | 已就绪的单模板会话。[CLI](../src/reliability_harness/cli.py) · [环境启动](../src/reliability_harness/environment.py) |
| `Harness._run_plan`、`Environment.ensure`、`_Executor.walk` | 用例声明 `isolated`。首例可使用初始化时启动的服务，其他位置需取得同模板的新实例。`walk` 在该实例中执行故障、缩容和验证。 | 当前 `target`、任务及可见的前序结果。[目标交付](../src/reliability_harness/api.py) · [环境策略](../src/reliability_harness/environment.py) · [调度](../src/reliability_harness/execution.py) |
| `_Executor.task`、`_Executor.attempt` | 解析本次参数并再次校验，执行 `await op.handler(arguments, ctx)`，按任务声明处理超时和重试，校验返回值。每次进入同一任务都会分配新的 `execution_id`。 | `record.runs[task_id]` 中的调用实例含实际参数、绑定实现、尝试结果及输出或错误。 [任务调度与尝试](../src/reliability_harness/execution.py) |
| `evaluation.evaluate`、`cli._run` | 对 `criteria` 求值，校验并写出本例结果，顺序执行下一例。会话结束时释放受管进程组。 | `NN-fault-kill-pause-scale-down.json` 与 `session.json`；用部署摘要、`run_id` 及 `pgid` 核对本例运行的目标。[判定](../src/reliability_harness/evaluation.py) · [归档](../src/reliability_harness/cli.py) |

## 从本次控制请求到逐路判定

1. `count_before` 用 `rank.schedulers` 取得当前服务组的实际 worker。一个逻辑 DP rank 可以占多行。`layout` 调用 Benchmark 包登记的 `benchmark.rank_layout`，将这些行按逻辑路由分组，计算 `ranks`、初始 `healthy` 状态和各轮故障后应有的成员。对单次缩容，用例需要至少两个逻辑路由。用例保留排序后的第一个作为幸存路由，从第二个开始选择注入对象。举例说，初始 ID 为 3、8、12 时，被移除的是 8。[Benchmark 的数据函数](../../inference-reliability-benchmark/src/reliability_benchmark/rank_layout.py)
2. `initial` 以实际成员核对完整健康拓扑。随后 `for_each.in` 引用 `/runs/layout/0/output/ranks`，每轮把 `/item` 传给同一任务 `baseline` 的 `dp_rank`。`baseline_routed` 用 jq 比较覆盖的路由与预期列表，并核对每路响应为 200、交付十个 token。只要有一个路由的数据不满足基线要求，流程就无法进入 `kill1`。[用例流程与判据](../../inference-reliability-benchmark/src/reliability_benchmark/cases/fault-kill-pause-scale-down.yaml)
3. `kill1` 用 `rank.kill_group` 定位所选路由当时的所有 worker，复核各成员身份并投递 `SIGKILL`。`rows` 给出选中时的成员，`signalled_pids` 给出实际成功投递的 PID。`fault1` 等待受害路由为 `dead`、其他路由为 `unhealthy`；`count_fault1` 独立读取当前进程组。`paused` 向幸存路由发请求，要求 503 和 `error_kind=paused`。[SGLang 处理函数](../src/reliability_harness/sglang.py) · [Linux 进程归属核验](../src/reliability_harness/_linux_scope.py)
4. `submit` 将本轮的 `removed` 作为 `removed_dp_ranks` 提交缩容。`control_accepted` 要求 202 且 `acknowledged_request_id == request_id`。`final` 将本次回执的 `request_id` 与 `layout` 推导的恢复拓扑传给 `ft.wait_topology`。`control_completed` 检查请求关联、终态、`ft_error`，并将 `count_final` 的 worker 数量和逐行 `dp_rank` 与 `remaining_rows` 对照。[拓扑与缩容操作](modules/operations.md)
5. 恢复后，两个 `for_each` 分别遍历 `removed` 和 `survivors`。`removed_routes` 核对每个被移除路由的 503、`inactive_rank` 及被拒绝的 ID。`survivor_tokens` 以 `dp_rank` 将每次 `survivor` 的返回与本次 `baseline` 对应起来，比较每个幸存路由的完整 `output_ids`。即使第八个路由仍然返回 HTTP 200，仅改变最后一个 token 也应使判据为假。[判据与复算](modules/evaluation.md)

每份结果保留本例的 `record.criteria`、`record.runs`、`record.criterion_results` 和 `record.deployment`。用 `run_id` 关联会话中的实际 PGID，用 `reliability-harness replay RESULT.json` 复算全部判据。[归档格式](interface-design.md) · [实测证据索引](../validation/README.md)
