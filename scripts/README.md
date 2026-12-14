# 本地辅助脚本

`python -m scripts.watch_repository_worker` 监督本机仓库队列进程。异常退出时从同一个目录恢复，启动配置错误时退出。运行与停止见[持续处理仓库任务](../docs/architecture/cli-sandbox.md#持续处理仓库任务)。

[diagnostics](diagnostics/README.md) 用于隔离的公开上下文对照，保存实际 HTTP 请求正文和原始响应；默认仅准备，显式执行时每条至多一次调用，不接管工作流业务逻辑。

开源运行时调整只验证受影响路径，见 `docs/architecture/open-source-runtime-2026-10-26.md`。已撤回的框架迁移及当时的对照脚本存于本地 `.dataforge/oss-migration/withdrawn-langgraph/`，不作为当前实现或验收结果。

`replay_reasoning_environment.py --output <目录>` 仅回放 `tests/fixtures/reasoning_agent/environment_sessions.json`，输出完整问答、推理、工具回执和新旧对照 HTML/JSON。脚本禁止网络连接，不创建模型客户端；新协议字段投影明确标记，不能将它的程序检查通过率当作真实模型正确率。验证见 `tests/test_reasoning_environment.py`。

`launch_console.py`、`launch_desktop.py` 启动产品；`import_rollout.py` 导入轨迹；`make_gui_fixture.py` 准备受控展示数据；`real_spike.py` 用于真实场景验证。

`env_redirect.sh` 可由 POSIX shell `source` 后使用当前用户的缓存目录，遵守已有的 `PIP_CACHE_DIR`、`HF_HOME`、`HUGGINGFACE_HUB_CACHE`，否则使用 `XDG_CACHE_HOME` 或 `~/.cache`。它只设置当前 shell 的环境变量，不移动或删除已有缓存。

[promo](promo/README.md) 是宣传片工具，[assets](assets/README.md) 是脚本使用的本地资产。产品业务规则不能放进这些脚本再由页面反向导入。

[release](release/README.md) 从固定 Git 版本构建 Windows x64 预览安装器，记录运行时、依赖与文件校验，不承接产品业务逻辑。

[training](training/README.md) 提供 Qwen3.5 训练加载预览，以及显式启动的本地训练验证入口。预览只读 JSONL；`validate_local.py` 在独立训练环境中运行固定的三组对照。

真实任务可能访问外部服务，执行前核对脚本配置和本次授权。日志、密钥、用户资料与模型权重不得提交。Windows 后台启动保持隐藏窗口，并明确进程所有权。
