# api 模块设计

一套用例共用一个 `Harness`、一个 `Environment` 和一套操作绑定。部署的选择发生在套件启动时；用例通过 `engine_policy` 控制实例的生命周期。

## 批量提交与归档

1. `reliability-benchmark run` 按参数顺序从安装包取出 YAML，用重复的 `--case` 转交 `reliability-harness run`。`--template PATH` 指定整次运行的部署。[模板字段与默认值](../../deploy/README.md)
2. `Environment.from_file` 读取模板并保存原始字节的 SHA-256。CLI 由 `default_registry` 装配内核和网络操作、引擎操作契约、已安装的操作扩展，并按 `operation_adapter` 绑定本次后端实现。`prepare_cases(case_paths, registry)` 对每份 YAML 调用 `planning.build`，得到有序的 `list[PreparedCase]`。每项包含 `path`、`plan`、`bindings`。用例引用了未知操作 ID 时在这里报错，目标启动次数为零。[批次构建](../../src/reliability_harness/batch.py)
3. CLI 构造一个 `Harness`。环境按 `launch` 准备目标，`ready` 探测通过后才向第一例交付实例。受管模板上的初始实例可以满足首例的 `restart` 或 `isolated`。后续需要新实例时先释放旧服务，再用内存中的同一模板启动。
4. CLI 为每例写入独立结果，按提交顺序处理下一例。某例无法重启借用的端点时，记录 `record.error.stage = "environment"` 和 `verdict = null`。已知操作在当前后端缺少实现时，调用该操作会留下 `implementation.kind = "unavailable"` 和操作错误。两类结果都保留供 Benchmark 计分。会话首次启动、归档或最终释放失败时，CLI 将错误记入 `session.json.error`。[归档实现](../../src/reliability_harness/cli.py)
5. `session.json.deployment` 和文件驱动的 `record.deployment` 记录同一个 `{template, sha256}`。`runs[]` 记录每次提交的 `case`、`result`、`run_id`、`verdict`、`pgid`。用 `pgid` 将逐例记录与 `environment[]` 中的 `start`、`ready`、`release` 对应。仅绑定已有端点时，`pgid` 可为 `null`。

比较两种启动方式时，将相同的用例序列分别交给两个独立的作业。每个作业都保存自己的部署摘要和完整结果。

## Python 单模板会话

`Harness.start(engine_template=None)` 可显式指定一份 UTF-8 启动模板 YAML，缺省时使用随包的 SGLang 本机默认模板，返回已就绪的 Harness 会话。同一会话持有一份 `registry` 和一个 `environment`。调用方用 Python 的 `with` 管理会话，每次 `run` 提交一份 UTF-8 用例 YAML 的路径。

```python
from reliability_harness import Harness

with Harness.start(engine_template) as harness:
    first = harness.run(first_case_path)
    second = harness.run(second_case_path)
```

`Harness.start` 用 `Environment.from_file` 读取并校验模板，装配该目标的操作实现。构造 `Harness` 时，`environment.initialize()` 启动或连接目标，通过就绪检查后返回。若受管服务未能就绪，`Environment._start` 释放自有进程组。Python 调用方在 `start` 处收到启动异常。

会话内的 `registry` 用于解析固定的定义与实现。当前引擎端点、进程作用域及其所有权都由 `environment` 持有。每次调用 `run` 单独生成 `run_id`，因此失败提交也可以与该用例的其他执行区分开。

## 单次调用的交接

| 当前动作 | 成功后向下一步提供什么 | 本步失败时由谁处理 |
|---|---|---|
| `planning.build(case_yaml, registry)` | Python `run` 构建单例。CLI 交入批次准备阶段已绑定的计划。 | Python API 返回带 `planning` 阶段错误的记录。CLI 批量预检中的语法、引用和未知操作错误发生在会话启动前。 |
| 确认前例的客户端已收束，再调用 `environment.ensure(plan["engine_policy"])` | 本例可以使用的 `target`。 | 收束或目标准备失败时，`api` 生成带 `environment` 阶段错误的记录。已有的用例元数据可保留，本例任务调用次数为零。 |
| `execution.execute(plan, bindings, target, handles=self._handles, run_id=run_id)` | `record` 中的任务执行事实及可能存在的 `execution` 阶段错误。 | 任务异常、流程错误、超时与停止派发均由 `execution` 处理并交付记录，已完成的实例仍可追溯。 |
| `evaluation.evaluate(plan["criteria"], record)` | 填入 `record.criterion_results`，返回 `verdict`。 | 缺失观察值和表达式类型错误由 `evaluation` 按求值规则处理，原因随对应判据保存。 |

`api` 将预先分配的 `run_id` 写入最终记录。构建或目标准备失败时直接返回 `{record, verdict: null}`，逐项判定为空。已进入执行的路径总是把记录交给 `evaluation`，包括执行因错误而中止的路径。这使在线和离线共用相同的结束阶段和判据规则。普通布尔输出 `false` 沿任务记录传递。最终值由判据解释。[共享记录格式](../interface-design.md)

## 同一目标的使用方式

并发提交到同一会话的 `run` 可以各自构建。构建成功后排队取得目标使用权，才可进入 `environment.ensure`。上一例已派发的调用收束、活动客户端关闭后，下一例才能对目标执行就绪检查或重启。最终判据只读记录，可以在归还目标后求值。同一例内的并发由 `Plan.flow` 安排。两个独立作业若绑定同一个借用服务，由提交方错开运行。

关闭客户端失败时，`execution` 将错误归入产生该客户端的用例。若无法确认本地工作已终止，会话在本机保留原用例的 `HandleTable` 和待关闭句柄。下一例取得目标使用权后，先按客户端的关闭契约再次收束。成功后才调用 `environment.ensure`。若仍失败，本次返回 `record.error.stage = "environment"` 和 `verdict = null`，任务调用次数为零。会话保留待关闭的客户端，供后续提交再次尝试。验收时让第一例的负载暂时无法结束，再提交要求重启的第二例。在夹具确认负载终止前，第二例的重启次数应为零。

## 会话结束

退出 `with` 时，会话停止受理新的 `run`。它等待已受理的调用返回，包括正在构建、等待目标及执行中的调用，收束仍在活动的本地客户端，然后调用 `environment.release()`。客户端收束或服务释放失败时，`close()` 抛出异常并保留会话，调用方可再次调用 `close()`。若 `with` 体内已有异常，CLI 的 `diagnostic` 将异常链写入诊断。

验证启动、错误路由及释放时，分别观测环境实现的 `initialize/ensure/release` 调用、测试函数的调用次数，以及两次提交获得的 `run_id`。已在环境中启动自有服务但借用容器时，退出会话后应能从环境外观察到服务已停止、容器仍可用。[架构运行时视图](../architecture.md) · [V01、V02、V07、V08、V09](../verification.md)
