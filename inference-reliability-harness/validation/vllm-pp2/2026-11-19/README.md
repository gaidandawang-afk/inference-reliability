# vLLM PP=2 安装包实机验收

在 airr20 两张 H20（GPU 4、5）上，安装 `inference-reliability-harness 0.4.3`，从安装包中的 `templates/vllm/airr20/pp2.yaml` 派生两份部署输入。两份输入使用相同设备、镜像、模型、端口和参数，仅 `launch.git_commit` 不同。现场设备覆盖通过验证器的 `--devices 4,5` 传入。源码目录由 `{git_commit}` 展开，启动前校验提交标记；实际导入的 `vllm.__file__` 和 `vllm.commit_id.__commit__` 另行核对。

| 提交 | 首次推理 PGID | 重启推理 PGID | 结果 |
|---|---:|---:|---|
| `7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a` | 296069 | 317098 | 两次均 HTTP 200、正确模型、4 个生成 token、`length`。 |
| `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736` | 338122 | 359157 | 两次均 HTTP 200、正确模型、4 个生成 token、`length`。 |

两侧均记录 `start → ready → release` 两次。每次释放的 `remaining=0`，`borrowed_container_running=true`。四个进程组均运行在同一容器 `8a1ef5cb1c65…`、同一镜像 `sha256:96689c1f29b9…` 中。模型挂载只读。宿主机上的其他 GPU 作业不属于本次会话。

[问题版本会话](environment/before/session.json) · [修复版本会话](environment/after/session.json) · [问题版本输入](environment/before.yaml) · [修复版本输入](environment/after.yaml) · [包版本、wheel 摘要、导入来源、镜像和挂载](provenance.json)

在安装 wheel 的目标宿主机执行：

```sh
python validation/vllm-pp2/verify_environment.py --devices 4,5 --output-dir /tmp/vllm-environment
```

验证器旁须有 `smoke.yaml`。验证器只从已安装的 Harness 读取部署模板。C3-04 的独立冷启动对照见 [Benchmark 实机记录](../../../../inference-reliability-benchmark/validation/c3-stream/issue-6586/2026-11-19/README.md)。
