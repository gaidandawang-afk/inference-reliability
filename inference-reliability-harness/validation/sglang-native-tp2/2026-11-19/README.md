# SGLang 两卡原生服务验收

从安装的 Harness 0.4.4 wheel 读取 `templates/sglang/airr20/native-tp2.yaml`，在 airr20 的 GPU 4、5 上运行 Qwen3-30B-A3B-FP8。使用 SGLang 提交 `a1a4aa91fac68cb1cf557ea4c7f0cc18f58611f4`，TP=2、上下文 4096、HTTP 6358、通信端口 16358。工作目录 Git HEAD 与模板提交号在启动前核对；现场源码无未提交变更。

首次启动 PGID `1228372`，重启后为 `1231354`。两次 `/generate` 均返回 200、请求 ID `native-smoke`、4 个生成 token 和 `length` 终态。两次都记录 `start → ready → release`，释放时 `remaining=0`，借用容器保持运行。首次启动完成了设备内核的即时编译。

[会话与生命周期](environment/session.json) · [首次推理](environment/01-smoke.json) · [重启后推理](environment/02-smoke-restart.json) · [本次模板](deployment.yaml) · [安装路径、版本及摘要](manifest.json)

安装 Harness 和 Benchmark 的 wheel 后运行配套 Benchmark 的 `validation/c3-stream/run_suite.py --output-dir NEW_DIR`，即可完成本环境验收和全部 11 条 C3。验收程序从安装包加载正式模板，不从工作目录寻找历史部署文件。

[11 条 C3 的逐例实测与复算记录](../../../../inference-reliability-benchmark/validation/c3-stream/native-tp2/2026-11-19/README.md)
