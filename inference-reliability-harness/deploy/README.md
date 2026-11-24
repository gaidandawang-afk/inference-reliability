# 部署模板目录

提交一份 YAML 即选择本次会话的部署。`--template PATH` 指定模板，省略时使用随包的 SGLang 本机默认模板。模板按引擎和运行地点归档；镜像配方在 `images/`。[环境管理规范](../doc/environment-management.md)

## 选择目标

| 文件 | 运行位置与实际配置 |
|---|---|
| [templates/sglang/local/default.yaml](templates/sglang/local/default.yaml) | 本机 Linux 进程，`python3 -m sglang.launch_server` 在 `127.0.0.1:30000` 提供服务，模型目录为命令工作目录中的 `./model`。使用该 SGLang 安装的默认并行与设备设置。 |
| [templates/vllm/local/baseline.yaml](templates/vllm/local/baseline.yaml) | 本机 Linux 进程，`vllm serve ./model` 在 `127.0.0.1:8000` 提供服务。`operation_adapter: http` 提供 HTTP 和内核操作。引擎专用操作在此绑定上缺少实现，调用会记录 `operation_error`。 |
| [templates/vllm/airr20/pp2.yaml](templates/vllm/airr20/pp2.yaml) | 两张 H20、Llama 3 8B、Ray、PP=2。用 `launch.git_commit` 指定镜像提供的源码版本。 |
| [templates/sglang/airr20/native-tp2.yaml](templates/sglang/airr20/native-tp2.yaml) | 两张 H20、Qwen3-30B-A3B-FP8、TP=2、上下文 4096，原生请求生命周期与批处理，启用公开指标。GPU 4、5，HTTP 6358，通信端口 16358。 |
| [templates/sglang/airr20/ft-pause-r128.yaml](templates/sglang/airr20/ft-pause-r128.yaml) | 借用实验机的 SGLang 容器，四卡 Qwen3-30B-A3B-FP8，FT `pause`，128 个冗余专家，`--mem-fraction-static 0.75`。 |
| [templates/sglang/airr20/ft-pause-r128-port6342.yaml](templates/sglang/airr20/ft-pause-r128-port6342.yaml) | 同一容器内第二套四路 FT `pause` 服务。使用 GPU 0、5、6、7，HTTP 端口 6342，`--dist-init-addr 127.0.0.1:16342`。第一套服务使用 GPU 1、2、3、4 和 HTTP 6341。 |
| [templates/sglang/airr20/ft-pause-r384.yaml](templates/sglang/airr20/ft-pause-r384.yaml) | 同一实验机与模型，FT `pause`，384 个冗余专家，`--mem-fraction-static 0.45`。 |
| [templates/sglang/airr20/noft-r128.yaml](templates/sglang/airr20/noft-r128.yaml) | 同一实验机与模型，原生 Mooncake 通信，关闭 FT，128 个冗余专家。 |

使用默认模板前，确认 `python3` 能导入 SGLang，宿主机有兼容的设备和驱动，`./model` 含可加载的模型权重，且 30000 端口可用。使用 vLLM 模板时，准备能从 `PATH` 运行的 `vllm`、兼容设备、`./model` 和空闲的 8000 端口。vLLM 的启动命令和探测见[服务 CLI](https://docs.vllm.ai/en/stable/cli/serve/) 与[健康检查接口](https://docs.vllm.ai/en/stable/api/vllm/entrypoints/serve/instrumentator/health/)。站点自定义文件通过 `--template PATH` 提交。在实验机以外使用容器模板时，将容器、模型路径、设备、库路径和端口设为本次部署的实际值。

实验机模板借用运行中的 `sglang-ssh-nightly-cu13-20261010`，使用 SGLang 提交 `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4`、sglang-kernel 0.4.10、Mooncake 0.3.12.post1 和 flashinfer-python 0.7.3。FT 和 noft-r128 模板的四个逻辑 DP rank 使用 `launch.env.CUDA_VISIBLE_DEVICES` 指定的物理设备，`TP=DP=EP=4`。部署方可用 `docker inspect` 核对容器与网络，用 `nvidia-smi` 核对设备。

PP=2 的 vLLM 对照环境提供固定源码的 Docker 镜像构建器及一份启动模板。构建、模型挂载、容器创建和 Environment 的调用方法见 [vLLM PP=2 环境](images/vllm-pp2/README.md)。

## 模板字段

| 字段 | 作用 |
|---|---|
| `adapter` | `linux` 管理 Linux 宿主机进程或已有容器中的服务进程。 |
| `operation_adapter` | 选择操作实现，默认 `sglang`。`http` 提供通用 HTTP 和内核操作。`vllm` 额外提供对 OpenAI 兼容 completions 流的打开、观察、收集和关闭。第三方可将有名称的 `register(registry)` 注册为 `reliability_harness.adapters` 的 Python entry point，通过 `registry.bind` 绑定已发布的契约。 |
| `launch.git_commit` | 可选，40 位小写 Git SHA。配置 `launch.argv` 和 `launch.cwd` 时可选取预置源码。在 `cwd`、`argv` 元素与 `env` 值中使用 `{git_commit}` 引用它。启动和重启前核对目标工作目录的 Git HEAD 或镜像构建时写入的 `.harness-git-commit`。不匹配时启动失败。 |
| `launch.container` | 可选。会话解析运行中的容器 ID，在其 PID 命名空间执行进程操作。省略时使用宿主机。 |
| `launch.endpoint` | 从 Harness 所在的 Linux 宿主机发请求的 HTTP(S) 地址。单网络容器可用 `{container_ip}` 代入运行中的地址。 |
| `launch.argv`、`launch.cwd`、`launch.env` | 启动一个受管进程组的命令数组、工作目录和环境变量。重启仍使用这组值。省略 `argv` 时只探测人工预先启动的端点，要求重启或隔离的用例会取得环境错误。 |
| `ready.path`、`ready.status_code`、`ready.timeout` | HTTP 就绪探测路径、期望状态码和等待秒数。 |

SGLang 进程操作使用 Linux `/proc`。模板设置 `SPT_NOENV=1`，供 Harness 在 scheduler 更改进程名后复核自有进程组的归属。对新引擎或新设备，启动命令和设备可见性写在模板中；定向发请求、查询 rank 或发信号等操作要由选定的后端实现其契约。仅更改文件名不会改变运行结果。

## 提交与核对

在安装好 Harness 和 Benchmark 的 Linux 环境执行以下两条命令。每次作业测量一个部署。不列用例 ID 时，Benchmark 按 ID 顺序提交套件全部用例。

```sh
reliability-benchmark run --template deploy/templates/sglang/airr20/ft-pause-r128.yaml --output-dir runs/ft-on-01
reliability-benchmark run --template deploy/templates/sglang/airr20/noft-r128.yaml --output-dir runs/ft-off-01
```

`session.json.deployment` 保存模板的绝对路径与文件内容的 SHA-256。用 `runs[].run_id` 关联每份用例结果，用 `runs[].pgid` 对应 `environment[]` 中的启动与释放。某个模板上的测量结果可能为 `false`，也可能因所需观察值缺失而得到 `null`。Benchmark 将两次作业分别汇总为各自的 `score.json`。

实验机主机名为 `airr20`。本机 WLAN 地址为 `7.249.13.106` 时已验证可直连：`ssh -i ~/.ssh/id_ed25519_lab -p 6122 l00851262@123.60.231.86`。`ssh lab-s` 使用 SSH 配置中的跳板。SSH 只负责提交作业和取回归档。Harness 在目标 Linux 宿主机访问部署指定的端点。[部署位置与资源归属](../doc/deployment.md)
