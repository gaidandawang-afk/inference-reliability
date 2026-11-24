# environment 模块设计

`Environment(template)` 校验启动模板并持有会话目标。`adapter: linux` 支持在 Linux 宿主机或借用的运行中容器里管理一个服务进程组，也可以只连接已有端点。Benchmark 在每份用例中用 `engine_policy` 决定是否替换实例。[模板字段与实机配置](../../deploy/README.md) · [实现](../../src/reliability_harness/environment.py)

## 会话与目标

| 成员 | 实际内容 |
|---|---|
| `Environment.launch`、`Environment.ready` | 保存初始化时读入的启动参数和就绪探测。每次启动沿用这些值。`Harness` 区分首例取得的全新目标，`Environment._replace_before_case` 表明下次交付前必须完成实例替换。 |
| `Environment.target`、`Environment.owned` | 前者是已通过就绪探测的 `Target`。后者标识本次会话取得的服务进程组，服务启动后立即登记。仅连接端点时 `owned` 为 `None`。 |
| `Target.endpoint`、`Target.container`、`Target.pgid`、`Target.token` | HTTP(S) 端点、已解析的容器 ID、当前进程组 ID 以及启动时写入受管进程环境的归属标识。宿主机运行时 `container` 为 `None`。 |
| `Environment.observations` | 记录 `start`、`ready`、`release` 事件。CLI 使用 `--output-dir` 时写入 `session.json` 的 `environment`。 |

`Target` 向操作提供 `endpoint` 和进程作用域。`Environment._wait_ready` 通过 `net.http_request` 向 `ready.path` 发送 GET。普通 HTTP 和 SSE 都在 `net.open_response` 中建立连接。若 `target.pgid` 有值，网络函数在发送 HTTP 请求前调用 `target.scope("owns_connection", ...)`，核对实际连接及其监听套接字属于受管组。只绑定既有端点时，连接目标由 `target.endpoint` 确定。[网络操作](operations.md)

`Target.scope(action, **fields)` 在当前 PID 命名空间执行受限操作，容器目标使用 `docker exec`。`members` 从 Linux `/proc` 读取当前进程组的活成员，返回 `pid`、`pgid`、`title` 和 `start_time`。`sglang._scheduler_processes` 从这些成员识别 scheduler 与 `dp_rank`。`signal_process` 在定向投递前复核成员快照及 `Target.token`。[进程身份复核](../../src/reliability_harness/_linux_scope.py#L44)

释放服务时，`stop` 仅在至少一个活成员的进程环境中读到本会话的 `RELIABILITY_HARNESS_GROUP` 标识时向全组投递信号。`group_alive` 按 PGID 检查是否仍有活成员。[组存活与发信条件](../../src/reliability_harness/_linux_scope.py#L140) · [Environment.release](../../src/reliability_harness/environment.py)

## 发布、替换和释放

| 异步方法 | 行为与完成点 |
|---|---|
| `environment.initialize()` | 解析借用容器的身份。配置 `launch.argv` 时，在所选作用域启动独立进程组。按 `ready.path` 请求端点，取得期望状态码后发布目标。等待受管服务时也检查组内仍有活进程。启动后的探测失败则调用 `release()`。 |
| `environment.ensure("require_ready")` | 对已发布的可共享实例再次探测。上一例使用了 `isolated`，或先前请求的替换尚未成功时，先完成释放，再用原参数取得新实例。已有可共享实例的普通探测失败时，只记录本例环境错误。 |
| `environment.ensure("restart")` | 要求 `launch.argv`。刚初始化、从未交付的实例经过复核即可使用；若已运行过用例，先释放旧组，再用同一模板启动并探测新组。 |
| `environment.ensure("isolated")` | 取得与 `restart` 相同的全新受管实例，登记本例独占该实例。下次 `ensure` 会替换目标；若为末例，则由会话关闭时释放。 |
| `environment.release()` | 撤销当前目标。对 `owned` 先尝试 `SIGTERM`，最多等待 12 秒，仍有活成员时再尝试 `SIGKILL`，最多等待 8 秒。每次发信号都核验归属，每轮以 `group_alive` 返回假作为释放完成条件。组持续存活则抛出错误并保留 `owned`。成功时记录 `pgid` 和 `remaining: 0`，借用容器时另以 `docker inspect` 读取 `borrowed_container_running`。只连接已有端点时直接返回。 |

需要容器的部署由操作者提前提供运行中的容器。模板支持 `launch.container`，创建容器和拉取镜像均不属于该适配器的接口。只连接外部端点时可运行仅依赖 HTTP 的操作；进程故障用例需提供 `launch.argv` 以便 Harness 界定归属。就绪探测检查配置的 HTTP 状态码，受管服务还须通过连接归属检查。用例若要求故障前所有路由可推理，应在 `flow` 中检查各路实际响应后再进入注入步骤。[验证规格](../verification.md)

## vLLM 容器部署

[vLLM PP=2 部署](../../deploy/images/vllm-pp2/README.md)提供固定提交的镜像构建器和 PP=2 模板。部署方预建容器后，`Environment` 用 `launch.container` 解析容器 ID，通过 `launch.git_commit` 选择预置源码，将 `{git_commit}` 替换为该 SHA 后，以 `launch.cwd`、`launch.argv` 和 `launch.env` 启动 API 服务。每次 `spawn` 在目标命名空间内先检验目录的提交。`record.deployment.git_commit` 保存请求值，`start.git_commit` 和 `start.cwd` 保存核验结果。[双版本实机验收](../../validation/vllm-pp2/2026-11-17/README.md)给出同一容器中两份模板首次及重启后的推理响应、服务组替换和释放记录。
