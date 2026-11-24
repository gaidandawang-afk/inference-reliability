# vLLM #6586 双提交实测

[2026-11-19 安装包与整理后模板的实机复测](2026-11-19/README.md)：问题版本第三次冷启动失败，修复版本五轮通过，含逐轮记录与原始 HTTP/SSE 字节。

在 `airr20` 的两张 H20 上运行 Meta-Llama-3-8B，使用 Ray、PP=2、TP=1 和相同 CUDA 扩展。修复前后的部署模板仅 `launch.git_commit` 一项不同。每次启动前 Harness 核对镜像中源码目录的提交号，运行记录保存提交号、模板 SHA-256 和进程组。上游报告使用两张 A100。[上游问题](https://github.com/vllm-project/vllm/issues/6586) · [修复](https://github.com/vllm-project/vllm/pull/6587/files) · [本次镜像、实际源码和用例摘要](records/manifest.json)

| 负载与停止条件 | 父提交 `7bd82002` | 修复提交 `3f8d42c8` |
|---|---|---|
| 两波各四条 chat 流，间隔 0.5 秒，第二波后 0.5 秒断开客户端。在同一服务上最多 10 轮，后继推理失败即停止。 | 预检正常。第 1 轮断连后，新请求返回 HTTP 500。[逐请求记录](records/wave-before/traffic/result.json) | 预检正常，10 轮后继推理均返回 HTTP 200 和 4 个 token。[逐请求记录](records/wave-after/traffic/result.json) |
| Benchmark 原件 `c3-04-close-one-connection`，每轮重新启动服务，最多 5 轮，判据首次不通过即停止。 | 第 1 轮 `true`，第 2 轮 `false`。检出项为 `witness_complete`。[第 2 轮结果](records/final-before/round-02/01-c3-04-close-one-connection.json) | 5 次冷启动均为 `true`，每次 9 项判据均通过。[逐轮记录](records/final-after) · [第 5 轮响应](records/final-after/round-05/01-c3-04-close-one-connection.json) |

C3-04 使用同一份 YAML。两条流分别达到 8 个 token 后，客户端关闭其中一条。问题提交第 2 轮的见证流已经返回 HTTP 200，随后只交付 9 个 token，连接在分块响应传完之前关闭。见证流的 `finish_type=null`、`done=false`，`error.type=RemoteProtocolError`。后继探针也收到 HTTP 200 的 SSE 响应头，但正文为零字节，未取得请求 ID，`probe_complete=null`。修复提交正常轮次的见证流和探针分别交付 256 和 4 个 token，两者均以 `length` 和 `[DONE]` 结束。结果直接来自客户端，各轮保留请求、响应头及客户端实际读到的字节。[原始 HTTP/SSE 包](records/http-sse.tar.gz)

上游脚本使用 `/v1/chat/completions`。C3-04 的输入是文本，`operation_adapter: vllm` 使用 `/v1/completions`，从响应的 `id` 和连续 `usage.completion_tokens` 取值。上游负载关闭八个客户端，C3-04 保留一条见证流。问题提交在两种负载上均出现外部可见故障，同一份 C3-04 在问题提交上也有通过的轮次。

## 复跑

在安装了本次 Harness、Benchmark 的 Linux 宿主机执行，提供运行中的 `reliability-vllm-6587` 容器。直连登录 `airr20` 后运行下列命令。实测目录中已安装本次 Harness 0.4.2 与 Benchmark 1.5.0 的 wheel，输出使用新目录。[安装包摘要](records/wheels.sha256)

```sh
cd /tmp/vllm-6586-ab-x2o36Cyv
export PYTHONPATH="$PWD/packages"
py=/data2/iws/tasks/reliability-harness-20261116/release-cpu-nvZw2pVe/venv/bin/python
for side in before after; do
  template="harness/deploy/vllm-pp2/$side.yaml"
  "$py" run_waves.py "$template" "rerun-waves-$side"
  "$py" run_c3.py "$template" "rerun-c3-$side" --rounds 5
done
```

`run_c3.py` 调用 Benchmark 的正常入口并旁录 HTTP 响应。也可直接运行 `reliability-benchmark run c3-04-close-one-connection --template "$template" --output-dir NEW_DIR`。离线复算可用 `reliability-harness replay records/final-before/round-02/01-c3-04-close-one-connection.json`。
