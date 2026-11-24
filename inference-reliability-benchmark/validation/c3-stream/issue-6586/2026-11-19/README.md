# 安装包 C3-04 与 vLLM 双提交实机对照

在 airr20 的 GPU 4、5（H20）上，从仓库外目录安装 Harness 0.4.3 和 Benchmark 1.5.0 的 wheel。部署输入来自 Harness 安装包中的 `templates/vllm/airr20/pp2.yaml`，现场统一覆盖设备为 `4,5`；两份输入仅 `launch.git_commit` 不同。容器、镜像、Llama 3 8B 模型、PP=2、TP=1 和服务参数相同。运行前完成两侧各自的推理、重启再推理、释放验收。[环境记录](../../../../../inference-reliability-harness/validation/vllm-pp2/2026-11-19/README.md)

| 提交 | 独立冷启动结果 | 客户端观测 |
|---|---|---|
| 问题提交 `7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a` | `true, true, false`，首次失败后停止 | 第三轮关闭目标连接后，见证流停在 9 个 token，出现 `RemoteProtocolError`，缺少终态和 `[DONE]`。 |
| 修复提交 `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736` | 五轮均 `true` | 每轮见证流完成 256、新探针完成 4 个 token，均有 `length` 和 `[DONE]`。 |

问题版本失败轮中，两条流在断连前均已收到 8 个 token，ID 一致、无错误且无终态。断连动作关闭了指定连接。新探针拿到 HTTP 200 SSE 响应头，但正文截断，`rid=null`、`handle_id=null`。因此 `witness_complete=false`，`probe_open=true`，`probe_complete=null`；总判定为 `false`。判据来自客户端事实，不读取引擎日志。两侧八次运行均完成释放，`remaining=0`，借用容器保持运行。

[失败轮完整记录](c3-before/round-03/01-c3-04-close-one-connection.json) · [失败轮会话与提交](c3-before/round-03/session.json) · [修复第五轮](c3-after/round-05/01-c3-04-close-one-connection.json) · [实际 HTTP/SSE 字节](http-sse.zip)

此结果表明 C3-04 可以检出该问题在真实服务上的后果；问题提交有两轮通过，单次通过不代表该竞态不存在。五轮修复版本通过也不构成对所有调度交错的证明。

## 重跑

安装[本次 wheel](tested-wheels.zip)，准备已记录的容器、模型和 GPU 分配，再执行同目录上一级的 `run_c3.py`。输出目录须为新路径。

```sh
python run_c3.py before.yaml /tmp/c3-before --rounds 5
python run_c3.py after.yaml /tmp/c3-after --rounds 5
```

`run_c3.py` 通过安装的 Benchmark CLI 执行同一份 C3-04；每轮独立启动，问题版本在首次未通过时停止。[问题输入](before.yaml) · [修复输入](after.yaml) · [包路径、摘要、实际 vLLM 导入位置与提交](provenance.json)

Harness 0.4.4 相对本次 0.4.3 的包内容只增加 SGLang 两卡模板；Benchmark 1.6.0 相对本次 1.5.0 只增加其余八条 C3 YAML。执行代码、vLLM 模板与 C3-04 字节均相同。[wheel 内容差异](wheel-payload-diff.json) · [Harness 67 项检查](harness-tests.txt) · [Benchmark 32 项检查](benchmark-tests.txt)
