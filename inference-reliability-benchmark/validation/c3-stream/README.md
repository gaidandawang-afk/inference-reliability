# C3 流式用例的验证证据

[全部 11 条 C3 的安装包实机记录](native-tp2/2026-11-19/README.md)：两卡 SGLang 环境 11/11 通过，含逐例观测、公开响应、重启与释放验收。

## SGLang 实机执行

在 `airr20` 的四张 NVIDIA H20 上，Benchmark 使用 [ft-pause-r384.yaml](../../../inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r384.yaml) 启动 Qwen3-30B-A3B-FP8，依次执行三例。三例共享 PGID `1225446`。会话记录含一次启动、一次就绪、一次释放，退出时组内剩余进程数为零。三例均通过。[会话](lab-s/session.json) · [本次评分](lab-s/score.json)

| 用例 | 原始客户端观测 |
|---|---|
| [03：取消三条流中的第二条](lab-s/01-c3-03-abort-one-of-three.json) | 三条流各读到 8 个 token 后取消中间请求。中间流在 15 个 token 时报告 `abort`；左、右流分别以 `length` 完成 384、192 个 token。三条均收到 `[DONE]`。 |
| [04：断开一个客户端](lab-s/02-c3-04-close-one-connection.json) | 两条流各读到 8 个 token。关闭目标连接后，原见证流收齐 256 个 token，新探针收齐 4 个，两者均收到各自的 `length` 和 `[DONE]`。 |
| [11：短流结束后取消长流](lab-s/03-c3-11-short-finishes-before-long-abort.json) | 长流先读到 8 个 token。短流收齐 4 个 token 及结束标记，随后长流在 21 个 token 时以 `abort` 结束并收到 `[DONE]`。 |

在已安装这两个项目的目标 Linux 宿主机上，可从 Benchmark 仓库执行同一提交：

```sh
reliability-benchmark run c3-03-abort-one-of-three c3-04-close-one-connection \
  c3-11-short-finishes-before-long-abort \
  --template ../inference-reliability-harness/deploy/templates/sglang/airr20/ft-pause-r384.yaml \
  --output-dir results/c3-stream
```

## 受控 HTTP/SSE 反例

23 次运行使用全部 11 条打包用例和 Harness 的 SGLang 操作实现。每例均有正常及异常服务响应，11 另有自然结束样本。归档同时保存 `record` 和服务侧夹具收到的 HTTP 事件。[结果清单](controlled/verification.json) · [23 份原始记录与 HTTP 事件](controlled/records.zip)

| 服务行为 | 用例判定 |
|---|---|
| 01 短流正常，长流仅生成 64 而非 256 个 token | `long_complete=false`。 |
| 02 输出数正确，混合请求的输入计数为 2047 而非 2048 | `mixed_prompt_length=false`。 |
| 05 参数拒绝正确，但错误泄漏到见证流 | `witness_complete=false`。 |
| 06 第二请求接受活动 ID，原请求仍可提前取消 | `collision_rejected=false`。 |
| 07 原流已收到取消终态，复用 ID 仍被拒绝 | `new_complete=false`。 |
| 08 下一代请求收到上一代的 11-token 结果 | `new_complete=false`。 |
| 09 完整批结果次序颠倒 | `first_ordered=false`。 |
| 10 修正批因残留 ID 再次被拒绝 | `repair_ordered=false`。 |
| 03 取消命令返回 200，同时误取消右侧请求 | `cancel_ack=true`，`left_complete=true`，`right_complete=false`。 |
| 04 另一个客户端断连后，见证流的连接到达 EOF，缺少 `[DONE]` | `witness_complete=false`，`probe_complete=true`。 |
| 11 取消已受理，长流收到 `[DONE]`，但缺少 `abort` 终态 | `cancel_ack=true`，`abort_observed=false`。 |
| 11 长流在取消前已生成完整的 1024 个 token | `abort_observed=null`。 |

[受控服务程序](verify_candidates.py) 从当前安装包加载用例，可在安装两个 wheel 后执行：

```sh
python validation/c3-stream/verify_candidates.py --output /tmp/c3-controlled
python validation/c3-stream/run_suite.py --output-dir /tmp/c3-native
```

第二条命令使用安装包中的 `templates/sglang/airr20/native-tp2.yaml`，先验证推理、重启和释放，再在单个实例运行 11 条 C3，保存包路径、版本、用例摘要、公开 HTTP/SSE 字节和评分。原候选来自[用例设计对话](codex://threads/01a1a071-f269-7441-afab-d6d178e9200a)。

回归测试还把 11 的短流改为缺少 `[DONE]`，通过执行实际 Plan 检查 `short_complete=false`、`runs.cancel=[]` 和 `runs.long_end=[]`。C3-07、08 另外检查旧流缺少 `[DONE]` 时不会提交复用 ID 的请求。[判据与流程测试](../../tests/test_c3_stream_cases.py)

## vLLM #6587 的代码级对照

上游 #6586 的报错发生在 v0.5.2 的流水线并行服务：被取消的父序列已经移除，迟到的采样输出再次索引该序列。#6587 同时保护了按请求 ID 投递输出的路径。原问题使用两张 A100、PP=2，两波请求后断开客户端。[问题及堆栈](https://github.com/vllm-project/vllm/issues/6586) · [修复](https://github.com/vllm-project/vllm/pull/6587/files)

对照脚本从本地 vLLM Git 对象取出两个提交的原始方法体。在 C3-04 真实关闭目标 TCP 连接后，每次执行一个方法，传入相同的已移除对象和迟到输出。HTTP/SSE 服务由夹具提供：方法抛出 `KeyError` 时，夹具结束见证流且省略 `[DONE]`，后继请求返回 503；正常返回时，夹具继续交付两条流的数据。

| 注入迟到输出的位置 | 父提交 `7bd82002` | 合并提交 `3f8d42c8` |
|---|---|---|
| `SingleStepOutputProcessor._process_sequence_group_outputs`，父序列 17 已移除 | `KeyError(17)`，C3-04 为 `false`。[记录](pr-6587/single_step-7bd82002/result.json) | 方法正常返回，C3-04 为 `true`。[记录](pr-6587/single_step-3f8d42c8/result.json) |
| `RequestTracker.process_request_output`，目标请求流已移除 | `KeyError('removed-request')`，C3-04 为 `false`。[记录](pr-6587/request_tracker-7bd82002/result.json) | 方法正常返回，C3-04 为 `true`。[记录](pr-6587/request_tracker-3f8d42c8/result.json) |

旧方法两次均得到 `witness_complete=false`、`probe_open=false`、`probe_complete=null`。503 拒绝了探针建流，因此没有可供收集的终态。新方法两次均为三个 `true`。这验证了原始方法对迟到输出的处理和 C3-04 对所模拟后果的检出能力。真实 vLLM 双版本的 HTTP/SSE 结果见[实机对照](issue-6586/README.md)。[四次对照汇总](pr-6587/comparison.json)

具备两个提交的本地 vLLM 仓库即可重放：

```sh
python validation/c3-stream/vllm_6587.py /path/to/vllm /tmp/c3-6587-results
```
