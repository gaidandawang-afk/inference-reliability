# 资源压力与持续运行实机验收

本批使用安装在仓库外的 Harness 0.4.5 与 Benchmark 1.7.0，在 airr20 的 NVIDIA H20 上执行正式打包用例。SGLang 四例全部通过，vLLM 两条 C4 全部通过。两条 C4 的 `duration_seconds=120`，计时从预热和资源基线之后开始；这些结果只证明本次两分钟短跑满足判据。

## 实际结果

| 用例 | SGLang | vLLM |
|---|---|---|
| `c2-request-queue-drain` | 通过；观察到运行 8、排队 8，16 条流各交付 512 token，随后队列排空且新请求成功。 | 未执行。 |
| `c2-kv-high-watermark` | 通过；KV 使用率峰值 0.96，八条长输入流各交付 256 token，随后队列排空且新请求成功。 | 未执行；当前模板上下文为 2048，需先匹配输入和容量。 |
| `c4-disconnect-resource-soak` | 通过；120.632 秒，40 轮。 | 通过；122.019 秒，51 轮。 |
| `c4-generation-resource-soak` | 通过；120.769 秒，18 轮。 | 通过；120.900 秒，44 轮。 |

C2 的压力判据核对同一样本、相同 `labels` 下的指标，最终成功不能替代压力证据。C4 每轮均核对请求结果、资源预算和基线进程身份。以下为所有轮次相对预热基线的最大增量：

| 引擎与用例 | RSS 字节 | FD | 线程 |
|---|---:|---:|---:|
| SGLang 断连 | 106496 | 0 | 0 |
| SGLang 正常生成 | 16384 | 0 | 0 |
| vLLM 断连 | 26791936 | 0 | 0 |
| vLLM 正常生成 | 18190336 | 1 | 0 |

预算为 RSS 1 GiB、FD 16、线程 8，均在运行前声明。RSS 为进程求和，可能重复计算共享页。没有进行物理显存 OOM、宿主机内存耗尽或存储满注入，也不据此声称无长期泄漏。[用例与判据说明](../../../doc/pressure-soak.md)

## 部署与生命周期

| 项目 | SGLang | vLLM |
|---|---|---|
| 正式模板 | `deploy/templates/sglang/airr20/native-tp2.yaml` | `deploy/templates/vllm/airr20/pp2.yaml` |
| 源码提交 | `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4` | `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736` |
| 模型与并行 | Qwen3-30B-A3B-FP8，TP=2 | Llama 3 8B，PP=2、TP=1 |
| 物理 GPU | 4、5 | 6、7，为本次提交输入中的设备覆盖 |
| 启动与重启 smoke PGID | 1235244、1236590 | 581588、602641 |
| 用例套件 PGID | 1237866 | 623672 |

SGLang 模板启用 `--enable-metrics`，最大运行请求 8，最大总 token 8192，上下文 4096。两侧均先通过八 token 推理及公开指标 smoke，再使用 `engine_policy=restart` 验证新进程组；随后独立启动套件。vLLM 的 `launch.git_commit` 在启动前得到核验。本批没有重复执行 #6586 的坏提交对照。

实际模板、包安装路径、用例摘要、操作绑定和会话记录分别保存在 [SGLang manifest](sglang/manifest.json)、[vLLM manifest](vllm-verified/manifest.json)、[SGLang 部署](sglang/deployment.yaml)、[vLLM 部署](vllm-verified/deployment.yaml)。[运行入口](run_cases.py)

## 原始结果与离线核验

- SGLang：[环境会话](sglang/environment/session.json)、[套件会话](sglang/suite/session.json)、[评分](sglang/suite/score.json)。
- vLLM：[环境会话](vllm-verified/environment/session.json)、[套件会话](vllm-verified/suite/session.json)、[评分](vllm-verified/suite/score.json)。
- 单例记录：[队列压力](sglang/suite/02-c2-request-queue-drain.json)、[KV 高水位](sglang/suite/01-c2-kv-high-watermark.json)、[SGLang 断连](sglang/suite/03-c4-disconnect-resource-soak.json)、[SGLang 生成](sglang/suite/04-c4-generation-resource-soak.json)、[vLLM 断连](vllm-verified/suite/01-c4-disconnect-resource-soak.json)、[vLLM 生成](vllm-verified/suite/02-c4-generation-resource-soak.json)。

六份用例记录均通过结果 Schema 和离线判据重放，全部判据为真。[汇总](verified.json)由[核验程序](audit.py)提取。记录包含公开 HTTP/SSE 的操作输出、指标序列、受管进程组资源采样及单调时钟，未用引擎日志作为用例判据。

全部会话的释放事件均为 `remaining=0`。事后核查未发现这些 PGID 的存活进程，6357、6358 端口均关闭，GPU 4–7 各剩 17 MiB，借用容器保留运行。[释放后检查](postflight.json)

Linux 安装包回归：[Harness 71 项通过](harness-tests.txt)、[Benchmark 36 项通过](benchmark-tests.txt)。另外保存了四份正常受控记录和四份反例，验证少交付一个 token 或中途 FD 超限均能被识别；模拟时钟不作为实机时长证据。[受控验证](../README.md#受控观测)

## 启动异常的记录边界

vLLM 首次启动的 PGID 548946 在 ready 之前退出，Environment 报告 `service group 548946 exited before ready: All connection attempts failed`。当次未执行任何用例，进程组已释放；原因尚未确认。[首次会话](vllm/environment/session.json)

随后使用捕获顶层异常的启动包装器执行一次 smoke，PGID 560524 通过。包装器捕获的是释放时 SIGTERM 对应的 `SystemExit: 15`，不能据此解释首次退出。[诊断会话](startup-probe/session.json) · [诊断输出](startup-exception.json) · [包装器](startup_probe.py)

最后恢复正式模板原始入口，执行并通过表中启动、重启和两条 C4。该完整结果位于 `vllm-verified/`。诊断包装器和临时异常文件已从目标容器移除；首次失败记录保留，不计为 C4 判据失败，也不隐去启动异常。

## 安装包与归档完整性

[executed-wheels.zip](executed-wheels.zip) 保存实机执行包，[wheels.sha256](wheels.sha256) 保存其摘要。[release-wheels.zip](release-wheels.zip) 为交付包：Harness 字节不变，Benchmark 只把最低依赖声明设为 `inference-reliability-harness>=0.4.5,<0.5`，变动仅限 `METADATA` 和 `RECORD`，所有 Python 与用例 YAML 字节均与实机包一致。[包内容对比](release-equivalence.json)

交付包在独立安装目录验证了 21 条打包用例，新四条在两个适配器上均能编译并绑定到真实操作；这不等于 C2 已在 vLLM 实机执行。归档文件摘要见 [SHA256SUMS](SHA256SUMS)。
