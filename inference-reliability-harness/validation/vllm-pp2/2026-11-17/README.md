# vLLM PP=2 环境验收 · 2026-11-17

`airr20` 上的验收容器 `reliability-vllm-6587` 从镜像 ID `sha256:3e44addd82f4ce2aed736470da163232e7fd060c73cca9557eb048fa8bcc0cd9` 直接创建，验收时的本机标签为 `reliability/vllm-6587:pp2`。Harness `eb501f2` 依次启动修复前、后的 vLLM，共用只读的 Meta-Llama-3-8B 权重、同一套 CUDA 扩展、Ray、PP=2、TP=1、FP16 和物理 GPU 1、2（NVIDIA H20）。

对提示词 `Count 1, 2, 3,` 调用 `POST /v1/chat/completions`，四次均返回 HTTP 200、模型名 `meta-llama/Meta-Llama-3-8B`、正文 `Count 1,`、`usage.completion_tokens=4` 和 `finish_reason="length"`。表中 PGID 为容器内进程组 ID。

| vLLM 提交 | 首次推理 | 重启后推理 | 两次释放 |
|---|---|---|---|
| `7bd82002`（修复前） | [PGID 763](results/before/01-smoke.json) | [PGID 21794](results/before/02-smoke-restart.json) | [两次 remaining=0](results/before/session.json) |
| `3f8d42c8`（修复后） | [PGID 42814](results/after/01-smoke.json) | [PGID 63999](results/after/02-smoke-restart.json) | [两次 remaining=0](results/after/session.json) |

[镜像、容器和源码清单](environment-manifest.json)记录实际导入目录、两个修复文件与两份共享扩展的 SHA-256。实测构建以 `core.autocrlf=true` 导出两个 Git 提交，使用[构建记录](build.log)中的固定基础镜像；运行依赖见[容器包清单](packages.json)。[模型清单](model.json)记录这次从只读挂载核对的文件大小及 SHA-256；[设备采样](gpu-active.json)按宿主机 PID 将 GPU 进程匹配到该容器。[会话结束后的独立采样](postflight.json)只见容器主进程 `sleep`，端口 6357 无监听，GPU 1、2 均回到 17 MiB。

这组记录验证两份部署可启动、推理、重启并释放。#6586 的两波流式断连负载和 Benchmark C3-04 均不在本次测量中。

## 在 airr20 复跑

通过 SSH 登录 `airr20` 后执行以下命令。工作目录及模型挂载在该服务器的 `/tmp` 下，适用于这次部署；在其他机器重建见[部署说明](../../../deploy/images/vllm-pp2/README.md)。

```sh
cd /tmp/vllm-6587-live-j5ol8bTv/final-f5l7FzYE
export PYTHONPATH="$PWD/harness/src"
/data2/iws/tasks/reliability-harness-20261116/release-cpu-nvZw2pVe/venv/bin/python \
  vllm-pp2/verify_environment.py --output-dir "runs/$(date +%Y%m%d-%H%M%S)"
```

两份[原始模板](vllm-pp2)、[首次推理用例](vllm-pp2/smoke.yaml)及[重启用例](results/smoke-restart.yaml)随记录保存。已安装 Harness 的机器可以用 `reliability-harness replay <结果 JSON>` 离线复算单次请求。
