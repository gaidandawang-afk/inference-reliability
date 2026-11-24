# 11 条 C3 用例的安装包实机验证

从 wheel 安装 Harness 0.4.4 和 Benchmark 1.6.0，在仓库外运行全部 11 条 C3。部署使用安装包内的 `templates/sglang/airr20/native-tp2.yaml`：airr20、GPU 4 和 5、两张 H20、Qwen3-30B-A3B-FP8、TP=2、上下文 4096，SGLang 提交 `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4`。首次推理与重启后推理均通过；正式用例随后在一个新实例内依次执行，共用 PGID `1232683`。

**11/11 通过，全部判据为 `true`。** 11 份结果均通过 Schema 校验，离线 `replay` 得到相同判据值。[评分](suite/score.json) · [会话与生命周期](suite/session.json) · [逐例复算摘要](verified.json)

| 用例与原始记录 | 本次实际观测 |
|---|---|
| [C3-01](suite/01-c3-01-short-exits-during-decode.json) | 短流完成 4、长流完成 256 个 token，ID、`length` 和 `[DONE]` 全部正确。 |
| [C3-02](suite/02-c3-02-long-input-short-output.json) | 混合请求和单独重放均为 2048 入、8 出；原长流完成 256。混合请求 `cached_tokens=0`，单独重放为 2047。 |
| [C3-03](suite/03-c3-03-abort-one-of-three.json) | 中间流在 12 个 token 时 `abort`，左右两流分别完成 384、192。 |
| [C3-04](suite/04-c3-04-close-one-connection.json) | 关闭目标连接后，见证流完成 256，新探针完成 4。 |
| [C3-05](suite/05-c3-05-invalid-sampling-isolation.json) | 非法温度返回 400 和对应说明；修正请求完成 4，见证流完成 256。 |
| [C3-06](suite/06-c3-06-live-rid-collision.json) | 活动 ID 碰撞返回 400；原请求仍可在 13 个 token 时 `abort`。 |
| [C3-07](suite/07-c3-07-rid-reuse-after-abort.json) | 原流在 11 个 token 时 `abort`；收到 `[DONE]` 后复用该 ID，新请求完成 7。 |
| [C3-08](suite/08-c3-08-rid-reuse-after-length.json) | 原流完成 11；同 ID 的下一代只交付自己的 3 个 token。 |
| [C3-09](suite/09-c3-09-batch-result-order.json) | 两批按输入位置分别返回 `[43,3]`、`[3,43]`，每项 ID 和终态均对应。 |
| [C3-10](suite/10-c3-10-repair-rejected-batch.json) | `[x,x]` 返回重复 ID 错误；仅修正第二个 ID 后，`[x,y]` 两项各完成 4。 |
| [C3-11](suite/11-c3-11-short-finishes-before-long-abort.json) | 短流完整生成 4 后才取消长流；长流在 18 个 token 时 `abort`。 |

各流的完整结束同时要求自己的请求 ID、无错误、正确终态和 `[DONE]`，不能用 HTTP 200 或 token 计数单独替代。显式取消目标均在预算前终止，本轮没有自然完成导致的未决项。测试依据是公开响应和客户端实际收到的字节。[原始 HTTP/SSE](http-sse.zip) · [操作目录](operations.json)

## 环境与重跑

[部署输入](deployment.yaml)与安装包原件字节一致。[manifest.json](manifest.json) 保存实际安装路径、版本、模板摘要和逐例 YAML 摘要。[本次 wheel](tested-wheels.zip) · [推理、重启和释放验收](../../../../../inference-reliability-harness/validation/sglang-native-tp2/2026-11-19/README.md)

在已准备同一容器、模型和设备的宿主机安装 wheel，然后从 Benchmark 仓库执行：

```sh
python validation/c3-stream/run_suite.py --output-dir /tmp/c3-native-new
python validation/c3-stream/verify_candidates.py --output /tmp/c3-controlled-new
```

`run_suite.py` 从安装包读取正式模板及用例，先完成环境验收，再执行套件并保存 HTTP/SSE 字节。第二条命令执行 11 个正常响应、11 个只改变关键行为的反例，以及 C3-11 自然完成竞态，共 23 次。[正反例清单](../../controlled/verification.json) · [受控服务完整记录](../../controlled/records.zip)

同一安装构建通过 [Harness 67 项](harness-tests.txt)和 [Benchmark 32 项](benchmark-tests.txt)回归检查。退出时本次全部受管进程均已结束，两个借用容器保持运行，6357 和 6358 均无监听；GPU 4、5 各为 17 MiB。其他 GPU 仍有外部作业。[退出后结构化检查](postflight.json)
