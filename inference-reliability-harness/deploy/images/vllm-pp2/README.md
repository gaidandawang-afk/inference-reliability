# vLLM PP=2 对照环境

镜像包含 vLLM 父提交 `7bd82002ae0e7ee8c4e5da0d43cfe0fd85372b4a` 和 #6587 合并提交 `3f8d42c81fe8d3842a9e05c9f5d98290b7f79736`。二者分别位于 `/opt/vllm-before`、`/opt/vllm-after`。CUDA 扩展从父提交编译，两个提交共用相同扩展。[PP=2 模板](../../templates/vllm/airr20/pp2.yaml)默认选用修复提交。将 `launch.git_commit` 设为镜像中任一完整提交号，Harness 会展开 `launch.cwd` 和 `launch.env.PYTHONPATH` 中的 `{git_commit}`，在创建进程前核对所选目录的 `.harness-git-commit`，并在 `start` 事件中保存实际目录和提交号。

构建基于固定摘要的 vLLM v0.5.2 镜像及 CUDA 12.1.1 编译工具，使用该镜像的 Python 3.10、PyTorch 2.3.1。CUTLASS 固定提交 `7d49e6c7e2f8896c47f586706e67e1fb215529dc`。CMake 配置使用预先下载的 CUTLASS，构建器只为 Hopper 的 `sm90` 编译扩展。

## 构建和创建容器

在具备 Python 3.10+、Docker、NVIDIA Container Toolkit 和 Git 的目标 Linux 宿主机运行。vLLM 检出目录须含两个指定提交。模型目录须含完整的 Llama 3 8B 权重及 tokenizer 文件；[模型清单](../../../validation/vllm-pp2/2026-11-17/model.json)列出实测文件的来源、修订、大小及 SHA-256。镜像为两份源码统一安装 `nvidia-cublas-cu12==12.4.5.8`，用于 H20 上的 FP16 推理。

```sh
python3 deploy/images/vllm-pp2/build.py --vllm-repo /path/to/vllm \
  --work-dir /tmp/vllm-pp2-build --image reliability/vllm-6587:pp2

docker run -d --name reliability-vllm-6587 --gpus all \
  --network host --ipc host --ulimit memlock=-1 --ulimit stack=67108864 \
  -v /path/to/Meta-Llama-3-8B:/model:ro \
  "$(python3 -c 'import json; print(json.load(open("/tmp/vllm-pp2-build/build.json"))["image_id"])')"
```

`--work-dir` 须为新目录。构建器输出 `build.json`，保存提交、输入归档摘要及镜像 ID。离线持有 CUTLASS 归档时可传 `--cutlass-archive PATH`。模型路径由创建容器时的挂载指定，容器内统一使用 `/model`。模板使用 GPU 1、2、HTTP 6357、`PP=2`、`TP=1`、Ray 分布式执行器、FP16 和 2048 上下文长度。按实际站点修改设备、容器和端点配置。

基础模型使用显式 ChatML 模板接收 OpenAI chat 请求，API 模型名固定为 `meta-llama/Meta-Llama-3-8B`。实机使用的硬件及权重来源随验证记录归档。

## Environment 接口

`Environment.from_file()` 读取选定部署的 YAML。`initialize()` 在上述容器里启动受管 API 进程组，并通过 `GET /health` 及 TCP 连接归属检查确认就绪。执行过一个用例后，下一例的 `engine_policy: restart` 会释放原进程组，再按原模板启动新组。`release()` 停止受管组并保留容器，随后可以在同一容器中启动另一份模板。

在安装了 Harness wheel 的宿主机 Python 环境中执行。第一条命令从安装包中的同一份模板派生 `before.yaml`、`after.yaml` 到输出目录，只替换提交号，分别完成首次推理、重启推理和释放，输出目录须为新路径。可用 `--devices 4,5` 同时覆盖两份输入的现场设备分配。后两条命令用于检查绑定和单独运行一个目标。

```sh
python3 validation/vllm-pp2/verify_environment.py --output-dir runs/vllm-pp2-smoke
reliability-harness operations --template runs/vllm-pp2-smoke/before.yaml
reliability-harness run --template runs/vllm-pp2-smoke/before.yaml \
  --case validation/vllm-pp2/smoke.yaml --output-dir results/vllm-before
```

[smoke.yaml](../../../validation/vllm-pp2/smoke.yaml) 向 `/v1/chat/completions` 发起非流式请求。四项判据分别检查 HTTP 200、服务返回的模型名、`usage.completion_tokens == 4` 和 `finish_reason == "length"`。[airr20 实机验收记录与复跑命令](../../../validation/vllm-pp2/2026-11-17/README.md)

`operation_adapter: vllm` 绑定 `stream.start`、`stream.await_tokens`、`stream.collect`、`stream.close`。在安装 Benchmark 的宿主机运行 `reliability-benchmark run c3-04-close-one-connection --template runs/vllm-pp2-smoke/before.yaml --output-dir runs/c3-before`，换用 `runs/vllm-pp2-smoke/after.yaml` 和新输出目录即可对照修复提交。

需要回收容器时，先结束使用它的 Harness 会话，再执行：

```sh
docker rm -f reliability-vllm-6587
```
