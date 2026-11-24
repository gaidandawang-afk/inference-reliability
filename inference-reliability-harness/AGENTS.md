# Harness 项目协作约定

设计、实现或评审 Harness 变更前，必须先读 [Harness 设计准则](doc/design-rules.md)。涉及部署模板、引擎版本选择、镜像、环境生命周期、验收资产或安装包时，还必须先读[环境管理规范](doc/environment-management.md)，并查阅[现有模板目录](deploy/README.md)。新增文件前按规范确定归属，移动入口时核对 CLI、Python API、wheel 与 Benchmark 调用示例。

设计、实现或评审 Benchmark 用例、判据、operation、引擎适配器和 Harness 执行行为前，先读 [doc/GOD.md](doc/GOD.md)。验收新用例时，将一个“调用正常返回、目标行为却没有发生”的具体结果代入判据，报告它被哪一项识别。

当前设计、用例协议、Schema、示例和验证规格的统一入口是 [doc/README.md](doc/README.md)。设计变更随对应实现维护在本仓库的 `doc/`。

正式文档直接描述交付的接口、职责和行为，程序标识符与源码一致。接口或实现改变时，替换失效的正文、图示和示例，核对链接与调用路径。修订经过留在 Git 提交中。
