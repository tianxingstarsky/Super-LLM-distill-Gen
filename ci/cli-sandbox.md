# CLI 跨平台验收

流程定义见 [cli-sandbox.yml.inactive](cli-sandbox.yml.inactive)。当仓库已将该文件安装为 `.github/workflows/cli-sandbox.yml` 时，可在 Actions 中手动运行 **CLI sandbox exercises**。每次启动三个独立的标准托管任务，运行仓库内固定的故障样本、错误补丁、修复和经代码审阅的模型输出。每题的日志列出执行结果与源文件摘要。

流程只读检出，不使用模型账号，不接受命令、轨迹或仓库输入。仅 Linux 容器支持在本地运行时让模型自由编写目标模块。操作说明见 [CLI 沙箱](../docs/architecture/cli-sandbox.md)。
