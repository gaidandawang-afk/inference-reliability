# load 模块

`load.py` 封装固定输入源、请求调度和流式响应读取。用例通过 `inference.load.start` 启动一个后台负载，用现有流程在负载运行期间采样资源，再用 `inference.load.collect` 取得逐请求事实。吞吐、延迟、趋势计算与通过阈值由用例及其数据运算负责。

模块使用现有 `Target`、操作注册表和 `HandleTable`。SGLang 与 vLLM 绑定同一份操作契约，分别请求 `/generate` 与 `/v1/completions`。连接使用 `net.open_response`，沿用受管服务的连接归属检查；解析分别复用 `streaming.GenerationStream` 与 `vllm.CompletionStream`。已有 `stream.*` 操作的行为保持不变。

## 输入源与调度

`source` 选择组件内生成的小样本。所有请求带有 `Workload {index}:` 前缀，`index` 从零开始；同一输入源与序号得到相同文本。

| `source` | 请求文本 |
|---|---|
| `small_text` | 前缀后接 ` Continue counting integers: 1, 2, 3,`。 |
| `long_text` | 前缀后重复 1,200 次 ` section{index}`，再接 ` Continue.`。 |
| `mixed_text` | 偶数序号使用 `small_text`；奇数序号在前缀后接 ` Continue the alphabet: A, B, C,`。 |

这些输入源在内存生成，不需要下载数据集。两种引擎均发送 `temperature=0`、`ignore_eos=true`，输出预算取自 `max_new_tokens`。

| `pattern` | 调度规则 |
|---|---|
| `burst` | `request_count` 个请求的 `scheduled_at` 均为 `started_at`，依次创建后台请求任务。 |
| `constant_rate` | 计划请求数为 `ceil(duration_seconds * requests_per_second)`；第 `index` 个请求的 `scheduled_at = started_at + index / requests_per_second`。发送区间结束于 `started_at + duration_seconds`。 |

`concurrency` 是客户端在途请求上限。在计划发送点达到上限时，该请求保留在结果中，`sent_at=null`、`not_sent_reason="concurrency_limit"`，不会排队改写到达计划。希望一批请求全部发出的 `burst` 调用应设置 `concurrency >= request_count`。例如 16 个并发请求使用 `request_count=16`、`concurrency=16`。

## 操作契约

### `inference.load.start`

| 参数 | 类型与约束 |
|---|---|
| `source` | 必填，`small_text`、`long_text` 或 `mixed_text`。 |
| `pattern` | 必填，`burst` 或 `constant_rate`。 |
| `max_new_tokens` | 必填，正整数。 |
| `concurrency` | 必填，正整数。 |
| `request_count` | 正整数；`burst` 必填。 |
| `duration_seconds` | 正数；`constant_rate` 必填。 |
| `requests_per_second` | 正数；`constant_rate` 必填。 |
| `request_timeout_seconds` | 正数，可选，默认 90；约束每个已发送请求的完整连接及读取时间。 |

操作完成点是后台负载已创建且句柄已登记，随后返回 `{handle_id, started_at, end_at, planned_count}`。返回不等待第一条请求或第一段输出。vLLM 在启动负载前通过 `/v1/models` 确定唯一模型；发现失败产生操作错误。`started_at` 在模型发现之后记录。`end_at` 在 `constant_rate` 下为计划发送区间终点，在 `burst` 下为 `null`。

```yaml
operation_id: inference.load.start
arguments:
  source: long_text
  pattern: burst
  request_count: 16
  concurrency: 16
  max_new_tokens: 512
  request_timeout_seconds: 90
```

### `inference.load.status`

输入 `{handle_id}`，立即返回当前快照，不停止活动。

| 字段 | 含义 |
|---|---|
| `handle_id`、`started_at`、`end_at`、`planned_count` | 与启动结果一致。 |
| `now` | 取得快照时的客户端单调时钟。 |
| `sent_count` | 已开始客户端请求调用的数量。 |
| `completed_count` | 已发送且客户端处理已经结束的数量，包括错误和超时。 |
| `inflight` | 已发送且客户端处理尚未结束的数量。 |
| `oldest_age_seconds` | 当前最早在途请求距 `sent_at` 的时长；没有在途请求时为 0。 |
| `sending_done` | 调度循环已经结束；请求可能仍在执行。 |
| `finished` | 调度和已发送请求均已结束。 |
| `stopped` | 是否调用过 `inference.load.stop`。 |

### `inference.load.stop`

输入 `{handle_id}`，设置停止发送标记后返回 `{handle_id}`。后台调度不再发送新请求，剩余计划请求记录为 `not_sent_reason="stopped"`。已经发送的请求继续读取，直至响应结束或各自超时。

### `inference.load.collect`

输入 `{handle_id}`，等待发送区间及所有已发送请求结束，返回 `{handle_id, started_at, end_at, ended_at, planned_count, sent_count, stopped, requests}`，然后移除句柄。`ended_at` 是后台负载结束时间。调用 `stop` 后，`collect` 无须等待原定发送区间终点，但仍等待已经发送的请求。用例应使 `collect` 任务的超时覆盖所需剩余运行时长与请求超时。

`requests` 按计划序号排列，每个计划请求始终占一项，包含以下字段：

| 字段 | 含义 |
|---|---|
| `index` | 从零开始的计划序号。 |
| `scheduled_at` | 原定发送时间。 |
| `sent_at` | 客户端开始调用请求的时间，包含后续连接建立等待；未发送为 `null`。 |
| `first_output_at` | 首次观测到累计输出 token 数增长的时间；未观测到为 `null`。 |
| `end_at` | 客户端对该请求的处理结束时间，包括正常结束、错误或超时；未发送为 `null`。 |
| `budget` | 请求的 `max_new_tokens`。 |
| `rid` | SGLang 请求生成的 ID，或 vLLM 首个事件返回的 ID；尚未取得时为 `null`。 |
| `status_code` | 实际 HTTP 状态码；尚未收到响应时为 `null`。 |
| `prompt_tokens` | 最近一次事件报告的整数输入 token 数；缺失为 `null`。 |
| `completion_tokens` | 最近一次解析所得累计输出 token 数，初始为 0。 |
| `rid_consistent` | 已解析事件的 ID 是否与该流 ID 一致，初始为 `true`。 |
| `done` | 是否收到 `[DONE]`。 |
| `ended` | 是否读到 EOF、`[DONE]`，或完整读取非流式/错误 HTTP 响应。读取超时不设置为 `true`。 |
| `finish_type` | 最近解析的引擎结束原因；尚未收到为 `null`。 |
| `error` | 引擎返回的错误对象，或 `{type, message}` 格式的客户端错误；没有错误为 `null`。 |
| `output_events` | 只记录累计 token 数增长的事件，每项为 `{at, completion_tokens}`；`at` 为客户端读到完整 SSE 事件的时间。 |
| `not_sent_reason` | 已发送请求为 `null`；未发送原因是 `concurrency_limit` 或 `stopped`。 |

时间值均使用 Harness 进程的单调时钟，可以与 `kernel.clock` 的返回值直接相减。HTTP 错误、少量输出、连接异常和超时属于逐请求观测，保留在结果中；这些值不在负载组件内转换为用例判分。

## Python 实现与生命周期

| 实际接口 | 职责 |
|---|---|
| `sample_text(source, index)` | 生成一个请求的确定性文本。 |
| `request_record(index, scheduled_at, budget)` | 构造完整的初始请求记录。 |
| `async receive(target, engine, model, text, record, timeout)` | 打开一次流式 HTTP 请求，持续解析响应并更新该请求记录。 |
| `Load(target, engine, model, args)` | 保存输入、请求记录、停止事件与后台任务，启动 `run()`。 |
| `async Load.wait_until(when)` | 等待计划时间，可被停止事件提前唤醒。 |
| `async Load.request(row)` | 执行单个请求，应用整请求超时并保存结束时间。 |
| `async Load.run()` | 按绝对计划时间安排请求，维护并发上限并等待在途请求结束。 |
| `Load.status()` | 生成当前状态快照。 |
| `async Load.close()` | 停止发送、取消并等待调度任务与在途请求任务，关闭它们的连接。 |
| `async stop(args, ctx)`、`async status(args, ctx)`、`async collect(args, ctx)` | 通过 `ctx.handles` 取得本例活动，完成相应操作。 |
| `declare(registry)` | 发布四个操作的输入、输出与完成条件。 |
| `bind(registry, engine)` | 创建 `async start(args, ctx)` 并绑定四个操作；`engine` 为 `sglang` 或 `vllm`。 |

每条响应从发出后即由独立后台任务持续读取，不依赖用例是否已经调用 `collect`。后台任务只持有 `Target`、输入和内存记录，不持有启动任务的 `RunContext` 或已失效的句柄租约。

请求记录、输出事件和计数保存在 `Load` 内存中。`collect` 返回普通 JSON 数据后，由现有执行器写入任务结果；负载组件不自行归档或逐事件落盘。如果用例中止且句柄尚未收集，现有 `HandleTable` 清理调用 `Load.close()`。`stop` 只控制新发请求，句柄清理则取消所有剩余客户端活动并等待资源释放。

[源码](../../src/reliability_harness/load.py) · [协议与并发测试](../../tests/test_load.py) · [操作装配](operations.md) · [执行器与句柄](execution.md)
