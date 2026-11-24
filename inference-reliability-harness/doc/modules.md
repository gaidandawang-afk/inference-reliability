# Harness 模块详细设计

`cli` 为整次作业读入一个目标，`batch.prepare_cases` 编译有序用例。`api` 为它们提供一个 `Harness` 会话，`environment` 在这个会话中管理服务进程。`execution` 执行每份计划，`evaluation` 从记录求值。操作签名及其后端绑定通过 `operations` 提供。

| 模块 | 模块所处理的问题 | 详细规格 |
|---|---|---|
| `api` | 同一会话如何向每份用例交付目标、等待前例结束并归档结果？ | [批次、会话状态与关闭](modules/api.md) |
| `planning` | 怎样从 YAML 得到 `plan` 和 `bindings`？哪些错误现在就能发现，哪些必须等数据产生？ | [解析与诊断、局部依赖图、参数静态校验与绑定](modules/planning.md) |
| `environment` | 谁持有启动模板和当前目标？如何在借用的容器内启动和释放自有服务？新服务启动失败时哪个目标还能使用？ | [资源原语、服务控制、目标发布与所有权](modules/environment.md) |
| `operations` | 当前有哪些可调用的函数？HTTP 请求、SGLang 拓扑处理与受管进程操作分别由谁执行？ | [操作 SDK、注册、绑定和一次函数调用](modules/operations.md) |
| `execution` | 并发分支何时变成可执行？循环中的同名任务、单次任务重试、失败后停止派发如何记录？ | [就绪分支调度、实例可见性、尝试和错误收束](modules/execution.md) |
| `evaluation` | 有输出 `false`、合法的 `null`、缺失输出时怎样分别求值？离线复算依赖哪些字段？ | [表达式求值、逐项判定和离线复算](modules/evaluation.md) |

## 模块间的数据交接

`operations` 中的可复用组件另有详细规格：[持续负载](modules/load.md)、[资源采样](modules/resources.md)。它们通过普通 operation 接入现有执行器。纯数据计算由 `kernel.transform` 承担，表达式来自用例。

| 交接的数据 | 生产方 → 消费方 | 消费方可依赖的事实 |
|---|---|---|
| `list[PreparedCase]` | `batch.prepare_cases` → `cli._run` | 按提交顺序持有各例的 `path`、`plan` 和 `bindings`。CLI 创建一个会话执行整批。 |
| `(plan, bindings)` | `planning` → `api`、`execution` | 流程引用的任务和实现已确定，动态参数保留引用。绑定持有定义和函数；目标替换无须重新绑定函数。 |
| `target` | `environment` → `execution` → `handler` | 目标准备在本次调用前已通过，访问范围属于所选部署。某项调用后引擎是否仍可用，以该时刻实际观测为准。 |
| `TaskRun` | `_Executor.task` → `_Scope.publish` | 每次选中任务对应一个实例。可以分辨尚未调用、调用出错和调用成功返回空值。 |
| `record` | `execution` → `api`、`evaluation` | 从已提交的实例产生可序列化记录，句柄关闭错误另存于可选的 `handle_errors`。构建、准备失败时，由 `api` 在相同外层结构写入阶段错误。 |
| `{record, verdict}` | `api` → Benchmark | 可按 `record_version` 读取记录，仅依赖其中的事实和判据复算。 |

完整用例输入见[用例协议](case-protocol.md)，共享字段见[接口与数据设计](interface-design.md)，软件边界与模块的部署位置见[总体架构](architecture.md)。[执行数据 UML 类图](plan-record.svg)
