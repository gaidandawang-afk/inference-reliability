# Harness 接口与数据设计

CLI 为有序用例创建一个会话。部署方选取的模板在整个会话内生效，CLI 向新输出目录交付逐例结果和 `session.json`。Python 边界采用 `Harness.start(engine_template)` 与 `Harness.run(case_yaml) → {record, verdict}`。[用例协议](case-protocol.md)

![计划、操作定义与执行记录的 UML 类图，含组合、标识符引用与多重性](plan-record.svg)

`Task.operation_id` 在构建时绑定到具体函数。图中 `Plan`、`Task` 和 `TaskRun` 表示协议的数据结构，Python 实现用字典承载它们。同一 `Task` 在执行时可被流程选中多次，每次生成一个 `TaskRun`，其中保存该次调度实际发起的所有尝试。

## 1　操作登记与调用

每个 `operation_id` 标识一个行为固定的 SDK 或内核函数。`Task` 选择函数并提供参数，`Plan.flow` 调度调用，`criteria` 解释执行结果。

| 接口 | 提供方 | 调用约定 |
|---|---|---|
| `registry.declare(operation_id, input_schema, output_schema, completion)` | `operations` | 发布通用操作契约。在本后端尚无实现时，`implementation.kind` 为 `unavailable`。 |
| `registry.bind(operation_id, handler, *, implementation_id, kind="real")` | `operations` | 为已声明的操作安装一次实现，保留契约的 Schema 和完成语义。 |
| `registry.add(operation_id, input_schema, output_schema, completion, handler, *, implementation_id=None, kind="real")` | `operations` | 一次登记定义和实现，用于公共网络、内核及已安装扩展提供的操作。重复 ID 或在冻结后追加绑定会报错。 |
| `registry.resolve(operation_id) → Operation` | `operations` | `bindings[operation_id]` 保存带独立 Schema 和实现标识的绑定副本，handler 与登记时相同。未知 ID 导致构建失败。 |
| `registry.definitions()` | `operations` | 导出可序列化的定义数组。命令 `reliability-harness operations` 输出同一数据。 |
| `await op.handler(arguments, ctx)` | 选定的实现 | 接收本次尝试的实参副本。`ctx.target` 指向已就绪实例，`ctx.handles` 供 handler 操作本例的活动对象。返回值通过输出校验后归档。 |

`Operation` 持有 `operation_id`、`input_schema`、`output_schema`、`completion`、`handler` 和 `implementation`。导出目录保留除可调用对象 `handler` 外的五个字段。每次调度记录绑定的 `implementation = {id, kind}`，其中 `kind` 为 `real`、`mock` 或 `unavailable`。已知操作缺少后端实现时，调用留下可识别的错误记录。Benchmark 作者可按完成条件判断下一步应读取回执、状态还是生成响应。[操作目录及使用样例](modules/operations.md)

## 2　启动模板与目标生命周期

`Environment.from_file(path)` 读取一次 UTF-8 模板，校验 `adapter`、`operation_adapter`、`launch` 和 `ready`，按读入的字节计算 SHA-256。CLI 用 `prepare_cases` 完成整套计划的校验和绑定，再初始化一个 `Harness` 会话。Python 的 `Harness.start` 在返回前初始化指定模板。`environment.ensure(policy)` 按本例策略交付就绪 `Target`。[会话接口](modules/api.md) · [部署模板](../deploy/README.md)

| 操作或事件 | 对当前 `target` 与资源的处理 |
|---|---|
| `initialize` | 配置 `launch.argv` 时，启动服务进程组，将其 `Target` 存入 `Environment.owned`。就绪探测通过后赋给 `Environment.target`。 |
| `ensure("require_ready")` | 探测当前可共享实例。上一个目标属于隔离用例时，使用新的实例。 |
| `ensure("restart")`、`ensure("isolated")` | 要求 `launch.argv`。若目标是本会话启动后尚未交付的新实例，本例复核就绪后使用它；已使用的目标先释放再重启。`isolated` 还独占本次实例。 |
| 启动中途失败 | 进程组启动后若就绪探测失败，`Environment._start` 调用 `release()`。`Harness.start` 向调用者抛出异常。CLI 在 `--output-dir` 中保存启动错误，释放也失败时由 `diagnostic` 保留异常链。 |
| 一次用例结束 | 收束客户端，记录关闭错误。下一例按自己的 `engine_policy` 取得目标。上一例声明了 `isolated` 时，交付新实例前先释放该例的受管组。用例内所设的系统故障由实际执行的显式步骤恢复。 |
| 整个 Harness 会话结束 | Python 调用方退出 `with Harness.start(engine_template)` 结束会话，触发内部 `environment.release()`，仅在能确认组内有成员属于本会话时向进程组发信号。`group_alive` 确认零个活成员后，释放记录写入 `remaining: 0`。使用借用容器时还记录其运行状态。调用方对返回值落盘，部署示意见部署设计。 |

操作从 `ctx.target.endpoint` 取得本例地址。`net.http_request` 与流式操作共用 `net.open_response`。对受管服务，网络函数在目标作用域内核验实际 TCP 连接的监听方属于 `target.pgid`，通过后才发送 HTTP 请求。只绑定端点时使用配置的地址。[HTTP 接口](modules/operations.md) · [连接归属](modules/environment.md)

本机适配器可以在宿主机或一个已运行的容器内启动 `launch.argv`。只给出服务端点时可探测已有服务，`restart` 和 `isolated` 要求可由 Harness 启动的实例。进程组归属支持投递信号和读取 scheduler 清单。

**跨用例调用。** 对共享一个 `target` 的 Harness 会话，将从 `environment.ensure` 到本例已确认本地活动收束的区间串行化。这样，下一例要求重启时，上一例已完成对该实例的调用。每例内部的并发由 `Plan.flow` 决定。

## 3　执行、超时与并发

执行器为每次实际调度分配一个 `execution_id` 并解析实参。执行器只对这一份实参执行尝试。前一次尝试成功后立即返回。失败或超时按用例配置重试，额外次数上限为 `Task.retries`。实参无法解析时记一次 `TaskRun`，`attempts` 为空。流程中重复调度同一任务会获得新的 `execution_id`。

并发块中，各分支只读取入口及其前驱允许读取的结果。执行器在汇合时按用例协议规定的流程位置整理记录。`on_error: stop` 停止发起新的调度，收束已经开始的调用，再提交最终记录。`on_error: continue` 允许后继继续。正在使用的句柄保持到本例结束，具体操作实现负责该句柄所支持的并发访问。

每次尝试按事件循环的单调时钟计算期限。超时使本次句柄访问失效，并向异步任务请求取消，迟到的输出无法改写该次 `timeout`。已发送的命令可能生效，重试可以再次发出命令。取消后仍在运行的任务由 `HandleTable.close_all()` 检查，收束失败写入 `record.handle_errors`。[执行模块](modules/execution.md)

## 4　执行记录与重判

`record_version = 1` 的机器可读结构见 [result.schema.json](result.schema.json)。表中同时规定 Schema 无法独立检查的语义。`HandleTable` 持有活动对象。`record` 保留可序列化的执行事实和判定依据。

| 数据位置 | 形状与含义 |
|---|---|
| `result` | `{record, verdict}`。其中 `verdict` 为 `true`、`false` 或 `null`。 |
| `record` | `{record_version, run_id, case_id, criteria, rounds, runs, error, criterion_results}`。`run_id` 标识本次用例执行。`case_id` 取用例的 `id`，`criteria` 是实际采用的判据快照。构建失败时 `case_id`、`criteria` 可为 `null`。用例进入环境准备后两者来自已构建的计划。 |
| `record.metadata` | 用例声明 `metadata` 时保留的 JSON 对象。Harness 不解释其内容；已构建用例的环境准备失败和离线重放也保留该值。 |
| `record.deployment` | 文件驱动的环境写入 `{template, sha256}`，内容与 `session.json.deployment` 相同，摘要按模板文件原始字节计算。离线复算只使用用例判据和执行事实。 |
| `record.rounds` | 按循环轮次对齐的任务输出列。每进入一轮即留位，缺值保留 JSON `null`。重试只回填原位。列定位与嵌套规则见[用例协议](case-protocol.md)。无循环任务或准备失败时为 `{}`。 |
| `record.runs[task_id]` | `TaskRun[]`。按流程位置排序。同一任务的多个尝试属于数组的同一项。进入执行后，未调度的已声明任务对应空数组。尚未进入执行时 `runs = {}`。 |
| `TaskRun` | `{execution_id, task_id, flow_path, operation_id, implementation, arguments, attempts}`，另含 `output` 或 `error`。`arguments` 仅在实参解析完成时存在。`flow_path` 保存从 `Plan.flow` 根到本次调用的位置及轮次。 |
| `TaskRun.attempts[]` | 按调用顺序记录 `status`，取 `ok`、`error` 或 `timeout`。失败项带 `error = {code, message}`。成功时将有效输出写入 `TaskRun.output`，最终失败写入 `TaskRun.error`。合法的 JSON `null` 以存在的 `output: null` 表示。 |
| `record.error` | 正常结束时为 `null`。构建、准备或执行中止时为 `{stage, code, message}`。`stage` 取 `planning`、`environment` 或 `execution`，由特定任务导致时附其 `execution_id`。流程条件未决或循环达上限时附出错控制节点的 `flow_path`，使用与任务位置相同的路径编码，根为 `[]`。 |
| `record.handle_errors` | 仅在句柄关闭失败或超时协程尚未退出时存在，为非空数组 `[{handle_id, code, message}]`。保留原任务或流程错误；若此前无主错误，设 `record.error.stage = "execution"`、`code = "handle_close_failed"`。按已取得的事实计算判据。 |
| `record.criterion_results[name]` | 派生值 `{value, reason?}`。缺少观测时 `value` 为 `null` 并说明原因。只有在构建或环境准备失败、用例尚未进入执行时取空映射。 |

用于跨后端断言的稳定字段是 `TaskRun.error.code` 及失败尝试的 `error.code`。v1 采用下面的固定值。人类可读的 `message` 由实现给出。

| `code` | 触发条件 |
|---|---|
| `reference_missing` / `reference_ambiguous` | 实参引用路径不存在或无法继续取值 / 分支汇合后的 `current` 有多个无序候选。两者均尚未发起调用。 |
| `invalid_arguments` | 引用已经解析，完整参数未通过输入 Schema。 |
| `operation_error` | handler 调用报错。 |
| `invalid_output` | handler 返回不可序列化的值或输出与定义不符。 |
| `timeout` | 本次调用达到 Task 的尝试期限。 |

流程控制节点自身失败时，条件求值失败使用 `condition_unresolved`，达到循环上限使用 `repeat_limit`，`for_each.in` 缺少可遍历数组时使用 `iteration_unresolved`。Task 触发 `stop` 时，`record.error` 保留引发它的 Task 的错误码。

`run_id` 与 `execution_id` 使用不透明字符串，后者在本例内唯一。`flow_path` 用有序数组编码。顺序节点追加 `["sequence", index]`，并发分支追加 `["parallel", branch_id]`，循环追加 `["repeat", iteration]` 或 `["for_each", iteration]`，条件分支追加 `["if", "then"]` 或 `["if", "else"]`。`index` 与 `iteration` 均从零计数。直接作为流程根的任务使用空数组。这样归档可在并发完成顺序变化时识别同一个逻辑位置。

| 结束路径 | `record` 与 `verdict` |
|---|---|
| `planning` 或 `environment` 阶段失败 | `record.error` 记录该阶段，任务记录为空，`verdict = null`。 |
| 已开始的执行因未处理的错误而中止 | 保留已发生的调用，设置 `record.error.stage = "execution"`。对全部判据按已有事实求值，未取得必需输出且无法决定的判据为 `null`，整体按与正常结束相同的合取规则产生。 |
| 流程完成，含按 `on_error: continue` 处理的任务错误 | 被处理的错误在各自的 `TaskRun` 内。`evaluation` 按 `criteria` 逐项读取 `rounds` 和 `runs`。命名判据按用例协议的三值布尔规则合并。 |

`evaluation.evaluate(criteria, record)` 在当前结果对象中填入 `criterion_results`，返回整体 `verdict`。离线复算先识别 `record_version`，在归档副本上检查 `error`，再以保存的 `criteria`、`rounds` 和 `runs` 重新求值。复算只依赖执行事实和判据，原归档保留。布尔比较与缺失值语义见[用例协议](case-protocol.md)，验收依据见[验证与验收设计](verification.md)。
