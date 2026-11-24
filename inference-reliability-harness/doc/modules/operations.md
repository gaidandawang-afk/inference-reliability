# operations 模块设计

用例作者运行 `reliability-harness operations --template deploy/templates/sglang/airr20/ft-pause-r128.yaml > operations.json`，即可在本机导出当前构建的操作目录。JSON 顶层是数组，每项包含 `operation_id`、`input_schema`、`output_schema`、`completion` 和 `implementation`。任务在 `arguments` 里传入输入对象，在 `record.runs[task_id][i].output` 取得符合输出定义的 JSON 值。使用与执行环境相同的包可以核对所选实现。[完整用例](../rank-status.case.yaml) · [用例协议](../case-protocol.md)

## 持续时间、进程资源与引擎指标

| 操作 | 完成点与返回值 |
|---|---|
| `kernel.clock` | 无实参，读取 Harness 进程的单调时钟，返回 `monotonic_seconds`。同次运行的差值用于持续时间，离线重放使用记录中的数值。 |
| `harness.process.sample` | 无实参，在受管目标的 PID 命名空间中按所属进程组读取 `/proc`。返回 `pgid`、采样时钟、逐进程 `pid`/`start_time`/`rss_bytes`/`fds`/`threads` 以及后三项的组内合计。RSS 合计可能重复计算共享页，不代表物理内存或 GPU 显存。进程在采样中消失、身份变化或字段不可读时，操作失败，不补零。 |
| `inference.metrics` | 无实参，通过已经验证归属的服务端点读取 `/metrics`。返回 `monotonic_seconds` 及 `running`、`waiting`、`kv_used_ratio` 三组序列，每个序列元素保留 `labels` 原文和数值 `value`。不合并不同 rank，不将缺失序列写成零。HTTP 失败或非有限值产生操作错误。 |

`inference.metrics` 的 SGLang 绑定分别读取 `sglang:num_running_reqs`、`sglang:num_queue_reqs`、`sglang:token_usage`，部署须启用 `--enable-metrics`。vLLM 绑定读取 `vllm:num_requests_running`、`vllm:num_requests_waiting`、`vllm:gpu_cache_usage_perc`。KV 比率遵循对应引擎的池使用率定义，不可解释为物理显存占用。指标由引擎定期发布；采集时钟标记客户端读取时间，不能证明每条服务端指标都在此时更新，也不能用聚合空队列证明特定请求 ID 已被销毁。

用例声明持续时间、负载和资源增量预算，再对每轮观测逐项判定。内核函数与采样函数不包含通过阈值。资源增长超预算与内存泄漏归因是不同结论。[实现](../../src/reliability_harness/observability.py) · [作用域与指标反例测试](../../tests/test_observability.py)

## 一次 HTTP 请求与 SGLang 拓扑观测

`Environment.ensure` 交付本例的 `Target`。`net.http_request(target, method, path, …)` 读取 `target.endpoint`，经 `net.open_response` 建立连接。受管服务的连接在发出 HTTP 请求前通过 `target.scope("owns_connection", ...)` 核验归属。SSE 使用同一连接入口，连接随本例句柄保持到流关闭。用例要检查响应本身时可选择 `harness.net.http_request`。下例检查 SGLang 状态端点能否返回版本 1 的拓扑，并且条目数与 `total_engines` 一致。

```yaml
schema_version: 1
id: topology-response-shape
engine_policy: require_ready
tasks:
  status_reply:
    operation_id: harness.net.http_request
    arguments: {method: GET, path: /v1/fault_tolerance/status}
flow: status_reply
criteria:
  http_ok: {eq: [{ref: /runs/status_reply/0/output/status_code}, 200]}
  version: {eq: [{ref: /runs/status_reply/0/output/body/schema_version}, 1]}
  complete_list:
    eq:
      - {count: {ref: /runs/status_reply/0/output/body/engines}}
      - {ref: /runs/status_reply/0/output/body/total_engines}
```

用例提交前可用固定响应检验这三项判据。状态码为 200、版本为 1、`total_engines` 与返回的 `engines` 长度相等时，三项应均为真。

若端点返回 HTTP 200，正文报告 `total_engines: 4` 却只列出三个条目，调用成功，`complete_list` 和整体 `verdict` 均为 `false`。若端点返回 HTTP 503 和 JSON 错误正文，`status_reply` 仍取得状态码与正文，`http_ok` 为 `false`。未能读完响应或连接归属核验失败时，本次尝试记录操作错误。

`sglang.read_topology` 调用同一个 `net.http_request` 读取此端点。它要求 HTTP 200、版本 1 的拓扑、与 `total_engines` 一致的条目数及互异的整数 rank ID，并生成按 ID 索引的 `states`。`ft.status` 返回所选 rank 的条目。`ft.wait_topology` 重复读取拓扑，核对整组状态和可选的请求 ID。收到上述 503 时，拓扑读取报错。执行器每调用一次 `ft.wait_topology` 的 handler，`TaskRun.attempts` 增加一项。内部轮询直接调用 Python 网络函数。测试注册表把 `harness.net.http_request` 绑定到 mock 时，该绑定只作用于显式选择这个 ID 的任务。[网络操作](../../src/reliability_harness/net.py) · [SGLang 操作](../../src/reliability_harness/sglang.py)

进程操作通过 `Target.scope` 在受管引擎的 PID 命名空间执行。`sglang._scheduler_processes` 调用 `target.scope("members")`，按 SGLang 进程标题识别 scheduler。仅 `sglang::scheduler_DP<n>` 开头且数字后为 `_` 或标题结束时才取得路由 `dp_rank`，仅带 `MOE_DP` 的条目其 `dp_rank` 为 `null`。`sglang.kill_rank` 选择唯一匹配项，把成员快照和 `SIGKILL` 传给 `target.scope("signal_process", ...)`。Linux 作用域在投递前复核快照中的 `pid`、`pgid`、`title`、`start_time` 及环境中的归属标识。[目标作用域](environment.md) · [Linux 实现](../../src/reliability_harness/_linux_scope.py)

## 已登记的操作

持续请求使用 [负载组件](load.md) 的 `inference.load.start/status/stop/collect`，逐请求生成、发送与即时读流封装在组件内。资源读取使用 [harness.resources.sample](resources.md)，返回作用域明确的观测。`kernel.transform` 接收 `{value, jq}` 并返回恰好一个 JSON 值；统计公式、测试预算和判分继续由用例提供。

以下给出核心操作及 SGLang 实现的完成条件。完整签名由 `reliability-harness operations --template PATH` 导出。

| `operation_id` | 输入与返回时已发生的动作 |
|---|---|
| `kernel.value`、`kernel.sleep` | 前者原样返回 `value`，可在用例中保存参考数据。后者按 `seconds` 等待后返回 JSON `null`。 |
| `harness.net.http_request` | 必填 `method`、`path`，可选 JSON `body`。省略时无请求正文，显式 `body: null` 发送 JSON `null`。`method` 为 HTTP 方法标记，`path` 以单个 `/` 开头，可带查询串，禁止片段、反斜杠及空白或控制字符。拼接时保留 `target.endpoint` 的路径前缀，例如端点带 `/tenant` 时，`/../other` 会越出前缀，在请求发出前被拒绝。读取整个响应后返回 `{status_code, body}`。空正文为 `null`。可解码且数字有限的 JSON 按原类型返回。其他正文按文本返回。例如 `{"value":NaN}` 和 `{"value":1e9999}` 均保留整个响应文本。HTTP 错误状态按原值返回。 |
| `ft.status`、`ft.wait_status` | 前者按 `dp_rank` 读取一次公开拓扑。后者还接收 `until_status` 和 `wait_seconds`。两者返回 `{id, status}`。轮询到期返回最后一次有效观测，从未取得观测则报错。用例比较返回的 `status`。 |
| `ft.wait_topology` | 输入 `states`、`wait_seconds` 和可选的 `request_id`，返回 `states`、`last_ft_request_id`、`ft_error`、`error_kind`、`body` 和 `matched`。指定请求 ID 时等待 ID 相符，有关联的非空错误令 `matched` 为假，未匹配即到期时返回最后观测。若服务明确因没有待处理的 rank 故障而拒绝缩容，适配器将其归为 `error_kind=no_failed_rank`，其余情形为 `null`。SGLang 从原始 `ft_error=scale_down_requires_unresolved_expected_dp_fault` 识别这项拒绝。原始值仍保留在 `ft_error`。 |
| `ft.submit_scale_down` | `removed_dp_ranks` 是至少一个互异的非负整数。操作发送一次缩容请求，分别保存提交的 `request_id` 和服务回显的 `acknowledged_request_id`，并保留 `status_code` 和 `body`。用例可以独立核对受理和完成。 |
| `rank.schedulers`、`rank.kill` | 前者不需要实参，返回受管进程组的 `count` 和 `rows`。每行含 `pid`、`pgid`、`dp_rank`、`title`，行按 `dp_rank`、`pid` 升序排列，无法从进程名识别 DP 标识的行其 `dp_rank` 为 `null`，排在已识别的行后。后者按 `dp_rank` 唯一定位并复核 scheduler，投递信号后返回该行及 `signal: SIGKILL`。确认退出需要再次查询进程。两者都要求目标有 Harness 启动的进程组。 |
| `rank.kill_group` | 按 `dp_rank` 选择同一逻辑路由下的全部受管 scheduler，逐个复核并投递 `SIGKILL`。`rows` 按 PID 顺序记录选择时的成员，`signalled_pids` 仅列实际投递成功的 PID。成员在投递前自行退出时仍保留在 `rows` 中。找不到成员、没有任何成功投递，或活进程的身份或归属校验失败，均产生操作错误。后续用 `rank.schedulers` 独立核对存活集合。 |
| `inference.generate` | 输入 `dp_rank`、`text`、`max_new_tokens`、`temperature`，返回 `status_code`、`body` 和从实际响应取得的 `dp_rank`、`completion_tokens`、`output_ids`。`error_kind` 可为 `paused`、`inactive_rank` 或 `null`，`error_dp_rank` 保留响应中指明的被移除 rank，`error_reason` 保留原始原因。未观测到的值为 `null`。 |
| `stream.start`、`stream.await_tokens` | 以 `text`、`max_new_tokens` 和可选的 `dp_rank`、`ignore_eos` 打开流。`ignore_eos` 默认为 `true`。HTTP 200 且媒体类型为 `text/event-stream` 时保存连接，返回 `rid`、`handle_id`、`status_code`、`content_type`、`error_body`。按 `handle_id`、`min_tokens` 读至阈值、终态、[DONE] 或 EOF。`dp_rank` 取自最近解析的 SSE 事件中的 `meta_info.dp_rank`，缺失时为 `null`。用例可以在注入故障前同时核对实际路由、正的 `completion_tokens` 和尚未结束的流。 |
| `stream.abort`、`stream.collect` | 前者按 `rid` 向控制端提交 `abort_all=false`，返回 HTTP 回执。后者按 `handle_id` 读取至 [DONE] 或 EOF 并关闭连接，返回 `rid_consistent`、`finish_type`、`terminal_meta`、`terminal_output_ids`、`done`、`ended`、`error` 等观测。`terminal_output_ids` 是终态事件的实际 `output_ids`，缺失时为 `null`。取消成功由对应请求的终态证明。 |
| `stream.close` | 传入本例的 `handle_id`，关闭本地 SSE 连接、移除句柄后返回 `{handle_id}`。其完成点是本地连接已关闭；需要验证显式取消时，用例另行调用 `stream.abort` 并检查终态。 |

`body` 保存后端原始正文。跨引擎用例使用 operation 契约给出的观察字段；直接检查原生协议时须把结论范围限定到该协议。用 `reliability-harness validate doc/rank-status.case.yaml` 可核对引用的任务、绑定和已知参数。要验证某条判据确实读到了所需的值，还需用相应引擎的响应检查路径，并用一份目标行为失败的观测复算。[用例与实现准则](../GOD.md)

缩容用例把 `submit.output.request_id` 引用为 `final.arguments.request_id`。`acknowledged_request_id` 用于核对收到的受理回执，`last_ft_request_id` 和 `matched` 用于核对本次控制的终态。即使故障时的临时拒绝和移除后的持续拒绝都返回 503，也可由 `inference.generate` 的 `error_kind` 分别核对 `paused` 和 `inactive_rank`，再用 `error_dp_rank` 查明被拒绝的目标。

在途推理用 `stream.start` 和 `stream.await_tokens` 建立可观察的请求前提，故障后可按同一 `handle_id` 收集后续输出。例如，在途推理用例以 `ignore_eos: true` 请求 400 个 token。故障后应在原请求上观察到 `rid_consistent=true`、`finish_type=length`、400 个实际 token ID 和结束标记。只需放弃本地连接时调用 `stream.close`；需要证明显式取消生效时调用 `stream.abort` 并从原流收集终态。

## 登记与绑定

| 实际 Python 接口 | 结果与错误 |
|---|---|
| `registry.declare(operation_id, input_schema, output_schema, completion)` | 发布通用契约，初始 `handler=None`、`implementation.kind="unavailable"`。 |
| `registry.bind(operation_id, handler, *, implementation_id, kind="real")` | 为已发布的契约绑定真实或 mock 的 handler，重复绑定会报错。 |
| `registry.add(operation_id, input_schema, output_schema, completion, handler, *, implementation_id=None, kind="real")` | 一次登记定义和实现，例如 `kernel.sleep`。重复的 ID 或在冻结后登记会报错。 |
| `registry.resolve(operation_id) → Operation` | 返回绑定副本，保留原 handler，独立复制输入输出 Schema 与实现标识。它包含 `operation_id`、`input_schema`、`output_schema`、`completion`、`handler`、`implementation`。未知 ID 抛出 `ValueError`，构建器在诊断中补充用例位置。 |
| `registry.definitions()` | 返回可直接写入 JSON 的目录。每项携带 `implementation = {id, kind}`。导出的 Schema 和实现标识是副本，修改目录不会改变会话绑定。异步 `handler` 留在 Harness 进程里。 |

`api.default_registry(operation_adapter=...)` 先登记内核与网络操作，由 `engine_operations.declare` 发布引擎操作契约。已安装扩展可在 Python entry point 组 `reliability_harness.operations` 提供登记函数。装配时依次调用这些函数，跨后端的数据运算通过 `registry.add` 登记定义和实现。例如可执行 Benchmark 安装包用这一入口登记 `benchmark.rank_layout`，该函数根据用例传入的初始观测计算角色与预期成员。Harness 可独立装配自身的操作库。`sglang` 绑定其原生实现，`http` 提供内核与网络实现。`vllm` 支持单模型端点的 `stream.start`、`stream.await_tokens`、`stream.collect` 和 `stream.close`。该实现从 `/v1/models` 获取模型，通过 `/v1/completions` 请求连续 usage 统计，从 SSE 读取请求 `id`、累计 `usage.completion_tokens`、`finish_reason` 和 `[DONE]`。`dp_rank` 和 `terminal_output_ids` 均为 `null`。其他名称由 Python 安装包通过 `reliability_harness.adapters` 提供同名入口，其 `register(registry)` 用 `registry.bind` 绑定支持的操作。注册表冻结后，一个会话使用一套绑定。导出的 `implementation.kind` 与调用记录分辨 `real`、`mock` 和 `unavailable`。未知 ID 在构建时出错；已知但缺少实现的 ID 在实际调用时留下 `operation_error`。[统一契约](../../src/reliability_harness/engine_operations.py) · [注册表](../../src/reliability_harness/operations.py) · [装配入口](../../src/reliability_harness/api.py)

## 一次调用如何工作

1. `planning.build` 校验常量实参与 `input_schema`，保留需要在执行中解析的引用，生成以 `operation_id` 索引的 `bindings`。
2. 执行器在本次 `TaskRun` 的作用域解析实参。完整实参与 `input_schema` 匹配后，执行器才调用绑定的异步 handler。静态和运行时检查读取同一份定义。
3. `handler` 从 `ctx.target` 取得当前目标。如果需要继续已有的客户端活动，按实参标识从 `ctx.handles` 取出本例的活动对象。函数在定义承诺的完成点返回，操作错误保留原因。
4. 执行器对成功返回值应用 `output_schema`。类型不符计入失败尝试。合法的 `false` 或 `null` 原样保留。重试、流程后继与最终判据分别由调用策略、`Plan.flow` 和 `evaluation` 决定。

实参引用解析失败时，handler 的调用次数为零。后端对目标执行命令后等待响应超时时，外部效果可能已经发生。`Task.timeout` 到期后执行器取消 handler，使本次 `ctx.handles` 失效。`Task.retries` 决定是否重新调用。[execution 的调用与尝试](execution.md)

## 观测与完成条件

`ft.submit_scale_down` 读完控制端响应即返回，用例以返回的 `request_id` 调用 `ft.wait_topology`，再检查 `matched`、`ft_error` 和完整拓扑。`stream.start` 在取得成功的 SSE 响应并登记句柄后返回；`stream.collect` 收到 [DONE] 或 EOF 后关闭流。用例根据观测目的分别检查回执、终态与后续推理。相同输入下，mock 与实际实现遵守相同的完成条件，真实故障效果由公开端点、客户端或所属进程作用域的独立观测核对。Harness 禁止读取或解析引擎和容器日志。[用例与实现准则](../GOD.md) · [V03、V09](../verification.md)
