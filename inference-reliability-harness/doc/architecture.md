# 推理引擎可靠性 Harness 软件架构

Harness 在 Python 会话内构建并执行 v1 用例，从当次记录计算判定。Linux 适配器支持连接已有端点，也支持在宿主机或借用的容器内管理 SGLang、vLLM 服务进程组。[模块详细设计](modules.md) · [工程设计目录](README.md)

## 1 引言与目标

### 1.1 系统任务

一个可靠性用例可以改变推理引擎的状态，再通过后续请求或系统观测判断引擎表现。Benchmark 决定施加哪些操作、何时观察以及怎样判定。部署方为一次作业选择被测对象。相同 `operation_id` 的实现须遵守同一完成条件。Harness 校验输入输出结构，在记录中保留实际绑定、观察值与失败原因，使每个结果都能定位到对应的调用。故障分类、负载规模与通过阈值由 Benchmark 定义。完整行为需求见[软件需求规格](requirements.md)。

### 1.2 驱动架构的质量目标

| 关切 | 可以独立核对的结果 | 它要求怎样组织系统 |
|---|---|---|
| 错误用例对目标的影响 | 用例要求重启但引用了未知操作，目标侧观测到零次重启和零次操作调用。V01。 | 构建所需的信息必须在环境变更前可取得。构建器从 `Registry` 读取操作定义和绑定。 |
| 更换后端后用例的含义 | 同一用例分别绑定两种实现，输入字段、返回结构、完成条件一致，记录可识别本次使用的实现。V03、V09。 | 把操作定义与目标相关的实现分开，把实现的来源带入记录。 |
| 并发执行后的判定可复核 | 互换两个独立分支的实际完成顺序，仍能定位声明的那次观测。关闭引擎后可从归档复算原判定。V05、V07。 | 为实际调度保存流程位置，记录判定所读的值和判据。运行中使用的客户端句柄留在本例上下文。 |

### 1.3 设计面向的读者

Benchmark 作者需要在编写用例前查到可用函数的参数、返回和完成时刻。引擎接入开发者需要知道哪些行为由后端实现、如何让 Harness 区分实测与 mock。Harness 开发者需要能根据调用轨迹判断错误发生在构建、环境准备、任务执行还是判据求值。

## 2 架构约束

| 约束 | 对实现的具体影响 |
|---|---|
| 每次 `Harness.run(case_yaml)` 提交一份普通 YAML。 | 已渲染的文件须独立表达一次完整用例。运行期间依据前序结果选择分支和结束循环的语义位于 `Plan.flow`。 |
| 一次测评采用同一套启动配置。 | 部署方选择一份模板。`Environment` 保存其中的启动参数与探测设置。各例可通过 `engine_policy` 请求复用、重启或独占实例，整个会话中的重启沿用同一份配置。 |
| 测试对象为容器或 Linux 宿主机上的推理引擎进程。 | 需要控制进程或资源时，后端应进入该对象实际所在的进程或资源作用域。Linux 部署在目标宿主机运行调度进程，见 §7。 |
| Harness 禁止读取目标引擎及其容器的日志。 | 就绪探测和用例观测使用公开服务接口、客户端响应或系统资源状态。引擎内部行为只有具备公开观测时才能写入判据。[用例与实现准则](GOD.md) |
| Python 负责从用例构造计划并调度。操作可以来自 SDK 或内核，每个操作具有固定行为。 | `Task` 选定函数并配置一次调用。条件、依赖、循环、失败后是否继续均由上层处理。`Registry.add(..., kind="mock")` 可以登记遵守同一契约的测试实现。 |

## 3 上下文与范围

### 3.1 业务上下文

| 与 Harness 交互的一方 | 交给 Harness | 从 Harness 得到 |
|---|---|---|
| Benchmark | 本次要执行的用例文件，含任务、流程、判据及环境策略。 | 本次 `record` 和 `verdict`，可以检查哪次操作得到了判据使用的观察值。 |
| 推理引擎及其运行环境 | 就绪探测结果、请求响应、系统操作的返回和失败原因。 | 会话所需的启停与探测，以及用例声明的操作调用。 |

一个会话可以运行多份用例。启动模板在该会话内复用，每次调用 `run` 时传入一份用例。

### 3.2 技术上下文

| 交互位置 | 具体边界 | 谁解释数据 |
|---|---|---|
| `reliability-harness run` | 重复 `--case` 保留顺序。`--template` 选择整次运行使用的部署，省略时使用随包的 SGLang 本机默认模板。 | `batch.prepare_cases` 构建有序计划。CLI 在第一个 Task 派发前初始化一个 `Harness` 会话。 |
| `Harness.start(engine_template)` | Python 入口读入部署模板，按 `operation_adapter` 装配操作，实现范围由 `adapter`、`launch` 和 `ready` 指定。 | `Environment` 用模板启动并探测引擎，将同一组启动参数用于本会话的每次重启。 |
| `Harness.run(case_yaml)` | 从指定 YAML 文件读取用例，返回 JSON 兼容的 `{record, verdict}`。 | `planning` 解释用例结构。Benchmark 可直接消费结果，也可保存后复算。 |
| 推理引擎的服务接口 | 具体函数按自身契约向 `target` 对应服务发出请求、接收响应。 | 操作实现解释引擎协议，输出契约规定的值。 |
| Linux 宿主机或容器接口 | 对服务进程的查询和控制都位于 `target` 指定的 PID 命名空间和进程组。 | 环境实现处理目标生命周期。操作实现处理用例显式调用的系统操作。两者共享本次部署的目标标识。 |

`registry`、`Plan`、`bindings`、`RunContext` 均在 Harness 内部流转。Benchmark 编写时了解操作定义，执行时只携带 `operation_id`。操作定义、注册方式与模块间的数据交接见[接口与数据设计](interface-design.md)。

## 4 解决方案策略

| 设计驱动 | 选用的机制及代价 | 落点 |
|---|---|---|
| 在故障操作前发现静态错误，且操作始终落在本例的实际引擎上 | 构建时解析 `operation_id`，得到函数及其契约。环境准备完成后再向该函数传入 `ctx.target`。一次重启可以使 PID 或连接变化，处理函数须在调用时获取实际对象。 | `planning`、`operations`、`environment` |
| 用例应表达运行结果驱动的选择 | 保留结构化 `Plan.flow`。局部 `parallel` 使用声明的 `needs`，`if` 和 `repeat.until` 使用运行时条件，`for_each` 遍历当次观测的数组。用例可按实际成员和行为选择分支，循环内同一 `Task` 对应多个执行实例。 | `planning`、`execution` |
| 结束测试后仍能判断为什么通过或失败 | 保存操作输出、错误、逐次尝试、流程位置及判据快照。`evaluation` 对这些数据求值。每例归档量随实际调用及被保存的输出增加。 | `execution`、`evaluation` |

v1 对 `tasks` 的全部声明做静态校验并绑定，包括未被 `flow` 引用的项。这样未知操作总能在环境改变前报告。见 [planning 模块设计](modules/planning.md)。

## 5 构建块视图

### 5.1 一级白盒 · Harness

下图按职责列出 `reliability_harness` 的入口、构建、环境、操作、执行与判定。注册表定义在 `operations.py`，引擎操作契约由 `engine_operations.py` 与 `load.declare` 发布。实现位于 `operations.py`、`net.py`、`sglang.py`、`vllm.py`、`streaming.py`、`load.py` 和 `observability.py`。箭头由接口使用方指向提供方。

`planning` 只需要用例和注册表，`execution` 需要活的目标和本例的状态，`evaluation` 只需要可序列化数据。`environment` 持有跨用例资源，`operations` 提供注册表与操作契约，`api` 把这些模块接到公开入口。

![Harness 一级构建块与接口依赖](harness-modules.svg)

| 构建块 | 接口 | 由该块负责的变化 |
|---|---|---|
| `api` | 批量入口 `cli._run`、`batch.prepare_cases`，Python 入口 `Harness.start`、`Harness.run` | 同一会话中顺序执行编译好的用例。每次运行产生自己的记录。 |
| `planning` | `build(case_yaml, registry) → (plan, bindings)` | 解析、校验、构造计划并绑定函数。静态可判定的错误在此返回，运行时引用保留在计划中。 |
| `environment` | `Environment(template)`、`initialize()`、`ensure(policy) → target` | 校验模板，探测当前实例，管理服务进程组和借用容器的标识。 |
| `operations` | `registry.resolve(operation_id) → Operation`、`await op.handler(arguments, ctx)` | 注册并提供固定行为的函数。SDK 函数和允许 Task 使用的内核函数经同一入口绑定。 |
| `execution` | `execute(plan, bindings, target) → record` | 按流程选择任务，解析实参，应用调用策略，保存每次实际调度的结果。 |
| `evaluation` | `test(expression, values) → bool`、`evaluate(criteria, record) → verdict` | 解释条件和最终判据。向流程调用方返回布尔值或求值错误。在最终判定时同时给出每项判据的计算结果。 |

`api.default_registry` 登记内置操作，再从已安装包的 `reliability_harness.operations` 入口点装配扩展操作。Benchmark 可据此发布自己的纯数据函数，用初始观测计算本例角色和预期值。部署模板的 `operation_adapter` 选择引擎操作实现；外部后端通过 `reliability_harness.adapters` 入口点提供绑定。注册表冻结后，`planning.build` 才按本例引用的 ID 绑定函数。[操作库装配](modules/operations.md) · [六个模块的详细设计](modules.md)

### 5.2 二级构建块

#### 5.2.1 execution 的内部结构

三种数据的生命周期决定了这里的拆分。`Plan` 中的任务定义在整例中复用，一次调度有一个 `TaskRun`，一次重试只新增一个 attempt。

![执行器、调用尝试及分支可见数据的职责](execution-structure.svg)

| 子构建块 | 职责与交接 |
|---|---|
| `_Executor.task`、`_Executor.attempt` | 前者为每次调度分配 `execution_id`、解析实参，应用重试配置并发布记录。后者在一次尝试的期限内调用 `op.handler` 并校验返回值。 |
| `_Scope` | 保存本分支可见的任务实例和轮次槽，提供 `current`、`runs`、`rounds` 及 `for_each` 轮内的 `item`，在并发汇合时合并前驱的结果。 |
| `RunContext`、`HandleTable` | handler 从 `ctx.target` 访问目标，从 `ctx.handles` 管理本例活动对象。尝试结束后句柄访问失效。本例实际的客户端、关闭方法和待取消任务由 `HandleTable` 持有。 |

#### 5.2.2 environment 的内部边界

`Environment` 持有 `launch`、`ready`、`target`、`owned` 与 `observations`。借用容器的模板用 Docker 解析当前容器 ID，再在该命名空间内启动和检查进程。服务进程组在启动后立即记入 `owned`。通过 `net.http_request` 完成就绪探测后才发布 `target`。只绑定已有 HTTP 端点时可执行就绪探测，进程管理需要 `launch.argv`。字段及具体部署见[适配器设计](modules/environment.md)和[启动模板](../deploy/templates/sglang/airr20/ft-pause-r128.yaml)。

发布新 `target` 前要完成就绪检查。释放环境时，`stop` 在受管组内核验启动标识后投递信号，`group_alive` 检查组内活进程是否已经清零。借用容器保留运行。用例中施加及撤回系统故障的步骤由 `Plan.flow` 安排。启动中途失败及整个会话退出的责任见[接口与数据设计 §2](interface-design.md)。

#### 5.2.3 操作库中的负载与资源采样

`load.py` 实现可复用负载组件，以 `inference.load.start/status/stop/collect` 暴露固定行为。`sample_text` 生成小样本，`Load.run` 按 `burst` 或 `constant_rate` 发送，`receive` 使用引擎协议解析器连续读取 SSE。`Load` 持有请求事实与后台任务，登记到已有 `HandleTable`；组件不持有已结束调用的句柄访问租约。`collect` 等待发送区间和在途请求结束，返回 JSON 后移除句柄。本例中断时由现有句柄清理路径关闭活动。[负载组件](modules/load.md)

`observability.resources_sample` 通过 `Target.scope` 取得进程、资源及驱动计数。字段保留实际作用域、采样时间和缺失原因；采样器不判断增长是否合格。`process_cpu_seconds` 始终对应受管进程组，`cpu_seconds` 可以来自整个专属 cgroup；两者不混作同一个对象。逐 PID 的 `cpu_sampled_at` 支持按真实读时计算 CPU 速率，`cpu_capacity_cores` 只描述运行限制。`kernel.transform` 接收任意 JSON 与 jq 表达式，返回一个 JSON 值。Benchmark 用它计算窗口值、基线和趋势，在 `criteria` 中声明通过要求。[资源采样](modules/resources.md)

这三部分属于 `operations` 构建块。`planning`、`execution` 和 `evaluation` 继续处理普通 Task、流程及判据；无负载专用调度器或评分类别。一次持续活动可同时被采样，任务记录与请求事实均在内存中，结束后由 CLI 保存现有结果格式。

## 6 运行时视图

构建和绑定完成后，`Harness.run` 才调用 `environment.ensure`。目标就绪后，`execution.execute` 解释 `flow` 并发布各次调用的记录。

### 6.1 从 Harness 启动到一次用例返回

![Harness 启动与 run 的时序，含构建失败和环境准备失败的返回点](runtime-case.svg)

1. Python 的 `Harness.start(engine_template)` 读入指定模板、装配 `registry` 并初始化 `environment`。CLI 在整批用例预检成功后构造一个 `Harness(environment, registry)`。
2. `Harness.run(case_yaml)` 首先调用 `planning.build`。每个 `registry.resolve(operation_id)` 返回一份 `Operation`，构建器将它存入 `bindings[operation_id]`，供后续调用校验使用。本步失败就返回 `record.error.stage = "planning"` 和 `verdict = null`，本次用例尚未申请调整环境。
3. `environment.ensure` 按策略交付目标。`require_ready` 探测可复用目标，`restart` 从新的受管实例开始，`isolated` 独占新的受管实例。会话刚初始化的服务可直接交给首例。准备失败时本例返回 `stage = "environment"`、零次任务调用和 `verdict = null`。
4. `execution.execute` 为返回的 `target` 建立本例上下文。每个绑定函数在调用时通过 `ctx.target` 取得当前实例。流程收束时交付 `record` 并处理本例活动句柄。关闭失败时由 `api` 保留原句柄表，在下次 `ensure` 前再次尝试收束。关闭错误随本例记录返回，见接口与数据设计 §4。
5. `evaluation.evaluate` 根据结束阶段和 `plan.criteria` 计算 `verdict`，填入 `record.criterion_results`。`api` 返回 `{record, verdict}`。求值以归档事实为输入，不占用引擎。

### 6.2 一次 Task 的调度与记录

![执行器的任务调度时序，含实参解析、逐次尝试、记录提交与失败传播](runtime-task.svg)

| 推进位置 | 执行规则 | 留下的事实 |
|---|---|---|
| 进入流程节点 | 顺序列表等待前项结束。并发块在局部 `needs` 全部满足时放行对应分支，所有分支收束后返回。条件只进入命中的分支。循环在协议指定的位置检查轮次或退出条件。 | `flow_path` 确定本次调度的逻辑位置，独立分支的实际完成顺序可以不同。 |
| 选中任务 | 分配 `execution_id` 并解析本次可见的实参。解析失败直接生成本次的错误记录。 | 每次调度都有 `TaskRun`。尚未调用实现时，`attempts` 为空。 |
| 调用实现 | `_Executor.attempt` 用已解析实参发起调用。成功则校验并保留输出。失败或超时时按 `retries` 重试。 | 尝试均进入同一 `TaskRun.attempts`。正常返回的 `false` 是有效输出。 |
| 决定后继 | `_Executor.task` 先提交本次 `TaskRun`。成功或 `on_error: continue` 时，按流程依赖推进。`stop` 关闭新任务派发，收束已发出的调用，保留已发生的结果。 | 后继可以引用已提交且在当前作用域可见的记录。未处理的执行错误保存在 `record.error`。 |

### 6.3 同一部署上的连续用例

下面给出受管目标的一条可验收的运行轨迹。两份普通用例先后在 P1 上执行，破坏性用例要求 `isolated`，后续用例需要从故障前的启动配置获得就绪服务。图中的 P1、P2、P3 表示三次服务实例，每次都来自同一份模板。

![同一模板下三个进程组的启动、用例结果与释放时序](runtime-suite.svg)

第三例的判据即使为假，它的结果也进入归档。第四例依然按策略取得干净的 P3。若部署方只提供了已启动的 HTTP 端点，`isolated` 无法取得新的受管实例，第三例得到本例的环境错误，第四例仍可按自己的策略探测原端点。[批次与会话接口](modules/api.md)

## 7 部署视图

在被测 Linux 宿主机上启动一个独立 Python 进程，承载 `api`、`planning`、`environment`、`operations`、`execution`、`evaluation`。引擎进程使用自己的容器或宿主进程组与资源作用域。Windows 工作站编辑用例、经 SSH 发起 Linux 作业、取回结果。一次作业可在同一会话内运行多例。图示给出目标为容器时的部署。

![Linux 宿主机和借用容器的部署图，标明 Windows、Linux 宿主、Harness 进程、目标容器及三种访问路径](deployment.svg)

| 通信或资源 | 执行位置与影响 |
|---|---|
| 输入、会话、结果 | Linux 读取选定模板和用例。`session.json.deployment` 记录模板绝对路径及 SHA-256，`runs[]` 按提交顺序关联 `run_id`、`pgid` 与逐例归档。Windows 可经 SSH 取回复算。 |
| 引擎请求 | HTTP 从该 Linux 宿主发往模板给出的端点。请求与采样共享宿主 CPU 和网络，因此此处测得的是从该宿主发起请求时的表现。 |
| 环境与故障操作 | Linux 适配器用 Docker CLI 查验借用容器，并用 `docker exec` 在同一 PID 命名空间启动服务、查询活进程及发送信号。SGLang handler 从组成员中识别指定 rank 的 scheduler，Linux 作用域在投递信号前核对进程身份和归属。 |

单宿主部署使故障操作和引擎进程共享可核验的 PID 命名空间，归档保存在引擎容器外。整台宿主机失联时，本地调度和独立采样也会中断。[部署边界与依据](deployment.md)

## 8 横切概念

### 8.1 操作定义、实现绑定与当前目标

基本 HTTP 操作 `harness.net.http_request` 返回状态码与响应正文。SGLang 操作调用同一个 `net.http_request`，在此基础上解释具体协议。例如 `ft.status` 读取 `/v1/fault_tolerance/status` 并按 ID 返回一个 rank 的状态。普通响应与 SSE 连接都通过 `net.open_response` 建立。后者从 `target` 取得端点和进程作用域，有受管进程组时在发请求前核验连接的监听方。用例可以分别调度基本 HTTP 操作和引擎操作，调用策略与记录结构相同。[操作 SDK](modules/operations.md)

同一个 `operation_id` 有两个生效时刻。构建时，`planning` 从注册表取得带有 Schema 和 handler 的 `Operation`，检查输入形状，并把绑定交给 `execution`。准备环境后，`environment` 提供本例的 `target`，`_Executor.attempt` 为本次调用构造含有 `target` 的 `RunContext`。因此一个声明 `restart` 的用例可以在环境改变前查出未知操作，同时允许同一个绑定在新启动的服务上工作。函数若要操作某个进程，应从本次调用的目标作用域取得当前 PID。

`TaskRun.implementation` 保存本次绑定的来源，`TaskRun.arguments` 和 `TaskRun.output` 保存这次实际得到的值。配置 mock 的后端遵从同一项函数定义，另一个人可以从归档识别哪一项观测来自 mock。活连接和客户端句柄由本例的 `HandleTable` 持有，记录只保存能供后续核对的 JSON 数据和句柄标识。详见[接口与数据设计](interface-design.md)。

### 8.2 同一任务定义在执行与判定中的身份

`planning` 保存可重复引用的 `task_id`。每当流程真正选中该定义，`execution` 才分配一个 `execution_id` 和描述分支、轮次的 `flow_path`，生成一个 `TaskRun`。触发重试的函数已经调用过，故同一调度的 `attempts` 会增加。实参引用失败时还没有发起调用，故本次 `attempts` 为空。被条件跳过的任务连本次调度也没有，故不产生 `TaskRun`。三种情形对排查“这个操作究竟执行过几次”给出了不同答案。

执行期间的 `current` 由流程依赖决定。并发分支只能读取块入口及自身前驱已完成的结果。无依赖的兄弟分支即使先完成，也不会改变本分支的实参。`runs[task_id]` 按已发生实例的流程位置排序。已执行集合相同时，交换独立分支的完成顺序不会改变下标。跳过分支或提前中止可能改变下标，具体见 §9.3。详见[用例协议](case-protocol.md)与[执行模块设计](modules/execution.md)。

### 8.3 从模块错误到用例结果

| 事实在哪一层发生 | 下游看见的边界 | 归档可以回答的问题 |
|---|---|---|
| `planning.build` 或 `environment.ensure` 失败 | `api` 返回对应的 `record.error.stage`、零次任务调用和 `verdict = null`。 | 用例在哪一步停止，是否已经开始执行操作？ |
| 某一函数失败并用尽重试 | 执行器生成完整的 `TaskRun`，先保存实例，再按 `on_error` 推进或停止派发。 | 一共调用了几次，最后失败发生在什么操作？ |
| 已进入执行且活动调用已收束 | `evaluation` 从 `record.rounds` 和 `record.runs` 读取判据指定的值，并给每项判据写入 `value` 和必要的 `reason`。 | 哪项判据未满足，哪些判据因观测缺失无法决定？ |

运行时比较与归档后重算使用同一套表达式语义。正常返回的 JSON `false`、正常返回的 JSON `null` 和缺失的 `output` 分别保留。当用例用 `eq` 将输出与 JSON 空值比较时，显式返回空值则比较成立，缺少 `output` 时结果未决。中止后的判据仍按现有记录求值，Benchmark 负责样本统计，见 §9.2。记录格式与判定规则应一起版本化，使同一份归档在关闭引擎后仍能复算。详见[判定模块设计](modules/evaluation.md)。

### 8.4 一次持续负载的执行与计算

用例先调用 `inference.load.start`，再用 `repeat` 安排 `harness.resources.sample`、`inference.load.status`、当前状态的 `kernel.transform` 和 `kernel.sleep`。循环条件引用当前计算的布尔值，测量期间不反复转换全量历史。发送活动在操作返回后继续，采样间隔和停止条件由 `Plan.flow` 决定。`stop` 只停止新请求，`collect` 收束已发送请求；请求拒绝、超时、少 token、提前断流作为逐请求事实保留。

随后 `kernel.transform` 读取负载结果和 `/runs/sample`，计算用例要求的统计值。公式与阈值都在 Benchmark YAML 中，`evaluation.evaluate` 只执行声明的判据。`record.criterion_results` 可供 Benchmark 分项计分，Harness 不解释评分项目的业务含义。离线 `replay` 用同一归档和判据重新判定，不再次访问服务。

## 9 架构决策

### 9.1 流程与调用的边界

`Task` 选择一个固定行为的函数。`Plan.flow` 决定先后、并行、条件和重复。`_Executor.walk` 解释流程。同一任务在并发分支或循环轮次中可执行多次，`_Scope` 按分支和轮次保存可见记录，`_Executor.task` 为每次调度分配 `execution_id`。

### 9.2 执行中止、判据和统计的职责

`on_error: stop` 关闭新任务派发。已经入场的调用收束后，`execution` 将已取得的观测和中止原因写入 `record`。只要用例已经进入执行阶段，`evaluation` 都在这份记录上计算每个命名判据：需要的输出缺失、且表达式不能由其余操作数决定时，该项为 `null` 并附原因。仍能确定的真、假值照常保留。整体 `verdict` 按相同的三值合取规则得出。构建或准备失败时没有进入执行，逐项结果为空，整体为 `null`。

例如末项抛错时，唯一判据若依赖该项未产生的输出，其值和整体均为 `null`；若另有判据已观测到超过阈值而为假，整体为 `false`，中止原因仍在记录中。Benchmark 取得这些事实后决定样本如何分类、是否进入分母及如何计算通过率。

### 9.3 动态流程中的结果寻址

v1 在进入每一轮时为本轮的任务输出保留位置，成功取得值后回填。判据从 `record.rounds` 直接按轮次读取，跳过、失败或中止留下的 `null` 不会改变后续轮次的下标。嵌套循环按外层、内层逐级索引。每次真正发起的调用另记在 `TaskRun.attempts`，便于核对空值原因与重试次数。[用例协议](case-protocol.md)

### 9.4 目标独占的范围

同一会话按顺序向各例交付目标。需要全新初态时使用 `restart`，破坏性用例需要独立于前后例时使用 `isolated`。普通请求和进程查询由用例的 `flow` 调度。独立 SSH 作业各有自己的会话，共用借用服务时由提交方安排先后。[批次与会话](modules/api.md)

## 10 质量要求

| 质量场景 | 可观察的验收依据 |
|---|---|
| 声明 `restart` 的用例含有无效任务引用 | 环境侧重启次数和操作调用次数均为零，返回错误能定位输入。对应 V01。 |
| 重复调度同一任务，且并发分支的完成顺序互换 | 按同一流程位置仍能找到同一轮观测，重试只增加该调度的 `attempts`。对应 V05。 |
| 关闭引擎后复算判定 | 仅使用归档判据和执行事实即可复算同一结论，不产生新的引擎调用。对应 V07。 |

完整前置布置、独立观察手段和预期结果见[验证与验收设计](verification.md)。

## 11 部署与调用的限制

| 边界 | 对用例或部署的影响 |
|---|---|
| `rank.kill` 要求路由唯一匹配一个 scheduler；`rank.kill_group` 按同一逻辑 DP rank 选中多个 worker | 运行模板应使进程名中的 DP 标识和进程环境中的归属标识可读。实机模板使用 `SPT_NOENV=1`。[部署配置](../deploy/README.md) |
| 异步取消发生时，引擎可能已经接收命令 | `Task.timeout` 限制本地尝试的等待时间。重试可能再次发出同一操作。需要确认远端结果时，由用例读取回执和相应状态。[超时与收束](modules/execution.md) |

## 12 术语

| 标识符 | 本系统中的含义 |
|---|---|
| `Operation` | 固定操作的标识、输入输出 Schema、完成条件、异步 handler 与实现标识。 |
| `Task` / `TaskRun` | 前者是用例中的调用配置，后者是该配置在一次实际调度中的记录。 |
| `Plan` / `bindings` | 前者承载用例意图和控制流程，后者把本例引用的操作绑定到具体实现。 |
| `target` / `RunContext` | 前者提供对当前引擎实例的访问，后者向一次 handler 调用提供该目标和本次尝试的句柄访问接口。 |
| `record` / `verdict` | 前者保存执行事实和派生的逐项判定，后者是本例的整体判定。 |

章节组织依据 [arc42 官方模板](https://arc42.org/overview/)。静态分解及运行交互的写法分别依据 [Building Block View](https://docs.arc42.org/section-5/) 和 [Runtime View](https://docs.arc42.org/section-6/)。
