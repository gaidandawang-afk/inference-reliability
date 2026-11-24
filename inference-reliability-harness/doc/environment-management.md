# 环境管理规范

部署模板描述一次 Harness 会话使用的服务。部署方准备运行条件，提交方通过 `--template PATH` 或 `Harness.start(path)` 选择模板。`Environment.from_file()` 读取原始字节、计算 SHA-256 并校验字段。省略路径时使用随包的 SGLang 本机默认模板。一次会话中的重启继续使用首次读入的配置。[模板目录](../deploy/README.md) · [生命周期接口](modules/environment.md)

| 要维护的内容 | 位置与命名 |
|---|---|
| 可运行模板 | `deploy/templates/<engine>/<site>/<configuration>.yaml`。引擎名用 `sglang`、`vllm`；通用本机部署用 `local`，专用部署用实际主机名，如 `airr20`。文件名写影响选择的运行差异，如 `ft-pause-r384.yaml`。SSH 别名只用于连接说明。 |
| 可复建镜像 | `deploy/images/<image>/`。固定基础镜像和源码，构建脚本与 Dockerfile 同目录；README 给出模型挂载、设备、镜像标识和对应模板。 |
| 环境验收 | `validation/<environment>/` 放可重跑的冒烟用例和验证程序。实机记录放其下按运行日期或已测构建命名的子目录。Benchmark 故障场景与评分归 Benchmark 仓库。 |

**复用与新建。** 先从目录选择已有的引擎、站点和并行配置。需要长期并列使用的服务形态可以有单独模板，例如四卡 FT 开启和关闭。比较源码版本时，从同一份模板派生本次运行的 YAML，只改 `launch.git_commit`，写入运行输出目录。原件仍是一个。改变 SSH 路线、轮次或用例 ID 都不改变部署定义。

**准备与执行。** 在目标 Linux 主机核对 GPU、模型、端口及借用容器。源码对照填写完整提交号，确认镜像里有该源码和兼容的扩展。`Environment` 负责受管服务的启动、就绪检查、重启和释放。模板字段及资源归属见[部署目录](../deploy/README.md)和[部署模型](deployment.md)。

**收录与验收。** 将模板登记到部署目录，用 `reliability-harness operations --template PATH` 检查绑定，再用 `validate --template PATH CASE` 检查用例。发布前从安装好的 wheel 加载模板。新增引擎或改启动参数须在真实部署上走一次推理、重启再推理、释放，归档原始响应、模板摘要、进程组和释放结果。例如 `GET /health` 成功只能证明就绪探测通过，实际生成的 token 数需从推理响应读取。已有部署仅移动路径时，核对模板字节、入口和安装包即可。[vLLM 环境验收](../validation/vllm-pp2/2026-11-17/README.md)
