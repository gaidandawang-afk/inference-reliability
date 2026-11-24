# Harness 的 Linux 部署

Harness 运行在目标 Linux 宿主机。Windows 工作站经 SSH 启动作业并取回结果。容器部署中，Harness 从容器外发送请求，在借用容器的 PID 命名空间内启动和管理一个服务进程组。宿主进程部署省略 `launch.container`，其余会话和用例接口相同。[模板字段与实机参数](../deploy/README.md)

## 启动作业、访问目标和归档

![Linux 宿主机上的 Harness 与借用引擎容器之间的通信和资源访问](deployment.svg)

| 路径 | 谁执行、在哪个范围生效 |
|---|---|
| 提交与归档 | 工作站把用例和选定的部署模板放在 Linux 可访问的位置，经 SSH 启动 CLI。`--output-dir` 指定宿主机上的新目录，各例结果和 `session.json` 保存在此处。[模板选择与运行](../deploy/README.md) |
| 环境与故障 | `Environment` 用 `docker inspect` 解析运行中的借用容器，在目标 PID 命名空间启动 `launch.argv`。容器目标由 `docker exec` 执行作用域命令。查询、按 rank 发送信号和释放都在当前服务进程组内进行；重启会建立新的进程组。[作用域实现](../src/reliability_harness/_linux_scope.py) · [Docker exec](https://docs.docker.com/reference/cli/docker/container/exec/) |
| 请求与观测 | 宿主机 HTTP 客户端访问选定模板的端点。对受管目标，请求发出前核对 TCP 连接的服务端归属。流式连接由本例持有。独立进程观测可在作业期间从目标容器读取服务启动参数与 scheduler 清单。[操作目录](modules/operations.md) · [进程采样工具](../tools/observe_suite.py) |

Linux 作业可采用下面的 Python 调用方式。调用方已安装 Harness，并为本次作业设置独立的宿主机工作目录。两项形参都是 Linux 上的文件路径。离开 `with` 时会话释放自有资源。

```python
import json
from pathlib import Path

from reliability_harness import Harness


def run_job(engine_template: Path, case_yaml: Path) -> None:
    with Harness.start(engine_template) as harness:
        result = harness.run(case_yaml)
        with Path("result.json").open("x", encoding="utf-8") as archive:
            json.dump(result, archive, ensure_ascii=False, indent=2)
```

在同一 Python 会话或一次 CLI 提交中，各例共用选定的启动参数。下面的作业从容器内的四路服务开始，随后按用例的实际要求复用或重启它。

```sh
reliability-benchmark run healthy-scale-down-rejection fault-kill-pause-continuous-scale-down healthy-scale-down-rejection --template deploy/templates/sglang/airr20/ft-pause-r384.yaml --output-dir runs/r384-01
```

`runs/r384-01/session.json` 保存模板路径和原始文件的 SHA-256。相同的 HTTP 地址可能先后服务多个进程组。区分两次实例启动时，用 `runs[].pgid` 对照 `environment[]` 的 `start`、`release` 事件。[运行顺序与错误行为](modules/api.md)

## 适用范围与部署依据

调度与结果归档放在被测容器外，因此用例可以停止、重启服务并核对其进程组。独立 SSH 作业有各自的会话锁，共用服务时由提交方错开运行。同宿主客户端、采样进程与服务共享宿主 CPU 和网络，从该客户端计时会包含这段路径。整台宿主机失联时，调度和宿主采样也会中断。

请求来源和故障作用域是两个不同的部署条件。MLPerf BERT 的 LoadGen/SUT 示例和 vLLM 的服务端基准都将请求发起位置与服务端地址分别配置。Pumba 在目标网络命名空间内执行网络故障，说明核对故障效果要定位操作实际生效的位置。Jepsen 将调度放在独立控制机，适用于观察目标节点整体失联。Harness 的单宿主部署面向引擎服务和进程组故障，在当前目标的 PID 命名空间内核对归属并操作进程。[MLPerf BERT 运行模式](https://github.com/mlcommons/inference/blob/dcd0c3eadb6189051ba0efe0a1f251a995fe8895/language/bert/run.py#L175-L200) · [vLLM 请求地址](https://github.com/vllm-project/vllm/blob/4fd9d6a85c00ac0186aa9abbeff73fc2ac6c721e/vllm/benchmarks/serve.py#L1333-L1340) · [Pumba 的目标网络栈](https://github.com/alexei-led/pumba/blob/d34ff3dc675f137979c31a73772fbac0576fc798/pkg/container/docker_client.go#L585-L597) · [Jepsen 执行模型](https://github.com/jepsen-io/jepsen/blob/c2529f8955d5db2f89211413f6ac8abc6e7726ad/README.md#L20-L36)

## SGLang 部署验收

实验机的三个模板在 `airr20` 的借用容器中启动 Qwen3-30B-A3B-FP8，使用 `TP=DP=EP=4` 和 `CUDA_VISIBLE_DEVICES=1,2,3,4`。一次作业可选择关闭 FT，也可选择带 `pause` 策略的任一份模板。实际的模型、设备范围和后端开关以该作业的模板内容和独立观测为准。[部署参数](../deploy/README.md)

先从 Linux 的进程与 cgroup 核实 Harness 位于被测作用域外。重拉引擎后，核实原实例退出、替代实例就绪、同一 Harness 会话仍在运行，并核对实际接收操作的是替代实例。端点地址可能复用，可结合容器身份、服务进程组或引擎的实例标识区分两次启动。按选定操作的完成条件核对独立观测，归档时注明设备、版本、资源范围和负载发起位置。例如某项操作只承诺已投递信号，便核对投递对象及结果。若用例还要判定进程退出，则需另取进程状态证据。

完整的注入前提、预期回执、恢复观测和判据见[真机验收 V09](verification.md)。
