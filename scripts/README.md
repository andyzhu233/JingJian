# 验证与 Windows 部署脚本

四个运维脚本兼容 Windows PowerShell 5.1，保存为 UTF-8 BOM；可从任意工作目录调用。已完成原生 Windows 真实双进程启停、doctor 体检与退出清理验证。脚本不执行 Git 命令，不下载模型，也不生成假密钥。业务边界见 [V1.1 基线](../docs/baseline-v1.1.md)，配置、Mock 联调及 E2E 复测见 [开发指南](../docs/development.md)。

## 使用顺序

在仓库根目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
# 仅在尚无 .env 时，手动复制并编辑，不能覆盖已有配置：
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
# 填写 APP_SECRET_KEY、INTERNAL_WORKER_TOKEN 等真实配置后：
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

`-ExecutionPolicy Bypass` 仅作用于本次 PowerShell 进程，不修改系统执行策略。`start.ps1` 默认最多等待 120 秒，可用 `-TimeoutSeconds 180` 调整。

## 脚本职责

| 脚本 | 实际行为 |
|---|---|
| `setup.ps1` | 从 PATH、用户 `.local/bin` 或项目虚拟环境定位 uv；依次对 backend 和 workers/fashn 执行 `uv sync --locked --python 3.11`；逐文件核验清单中的 8 份权重 SHA-256；提示缺失的 `.env`；存在 `backend/alembic.ini` 时从仓库根运行 `alembic upgrade head` |
| `start.ps1` | 读取根目录 `.env`，检查 PID 记录及端口；启动主后端 `127.0.0.1:8000` 和 GPU Worker `127.0.0.1:8002`；均为一个 Uvicorn worker、无 reload；写 PID 和进程创建时间，等待两个健康端点 |
| `stop.ps1` | 只按记录的两个 PID 停止进程，并核对创建时间防止 PID 复用；已退出进程会明确提示，结束后删除 PID 记录；身份不匹配时保留记录并报错，不按进程名或端口结束其他程序 |
| `doctor.ps1` | 只读检查两个虚拟环境、nvidia-smi、8 份权重、`.env` 必需配置和两个 HTTP 健康端点；仅显示配置名称及是否填写，不显示值；收集检查异常后以退出码 1 结束，全通过返回 0 |

setup 会同步依赖，可能访问依赖源；锁文件过期或同步失败时直接退出，不自动重新锁定或调整 CUDA 版本。权重需事先人工准备，缺失或哈希不符直接报错。

## 进程、日志与配置

- 主后端执行 `backend/.venv/Scripts/python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1`。
- GPU Worker 执行 `workers/fashn/.venv/Scripts/python.exe -m uvicorn server:app --app-dir workers/fashn --host 127.0.0.1 --port 8002 --workers 1`。
- 工作目录固定为仓库根。两个环境通过继承的子进程环境读取同一 `.env`；解析支持空行、整行 `#` 注释、等号及包裹值的单 / 双引号，不做变量展开或行尾注释解析。
- `data/logs/backend.log` 与 `data/logs/fashn.log` 分别追加该进程的 stdout 和 stderr。启动脚本内的短命 Python 启动代码只负责传递日志句柄并立即退出，不是第三个常驻服务；两个 Uvicorn 进程均隐藏窗口。
- `data/runtime/pids.json` 保存 `backend_pid`、`fashn_pid`、UTC `started_at`，以及用于核对进程身份的两个创建时间 ticks。Windows venv 的启动器会派生实际 Python 进程，start 通过 CIM 查询子进程身份，记录实际 Uvicorn PID；stop 结束该 PID 后，venv 启动器随之退出。若旧记录中的 PID 仍存在，拒绝重复启动；端口已占用时也拒绝启动，不自动清场。
- `/health/live` 无需鉴权；`/internal/health` 使用 `.env` 的 `INTERNAL_WORKER_TOKEN` 作为 Bearer Token。启动超时或子进程提前退出会终止本次启动的进程、移除本次 PID 记录并抛出错误，详情保留在日志中。
- APP_SECRET_KEY 与 INTERNAL_WORKER_TOKEN 必须填写；doctor 也检查 DATA_DIR、GPU_WORKER_URL 和两项预算配置。云写真配置未填写时给出提示，不能据此声称云端可用。

doctor 不加载模型、不执行推理、不启动或停止服务，也不访问外部模型 API。服务未启动、`.env` 缺失或鉴权失败均会报告异常。

## 已完成的实际验证

- 原生 Windows 双进程验收期间，start 启动两个服务，doctor 验证双环境、GPU、8/8 权重和两个健康端点，stop 完成进程退出与 PID 清理。
- `data/e2e_test/outputs/e2e_summary.json` 留档 131 次真实 HTTP 校验、7 张真实成片、0 次付费云提交；cleanup 确认无残留服务 PID、8000/8002 监听或 PID 文件。
- `data/m0/qwen_smoke_out/summary.json` 另记录云写真真实付费冒烟使用的 start / doctor / stop 闭环，未将其混入原 E2E 统计。
- 四个脚本均已通过 Windows PowerShell 5.1 AST 语法检查；最新源码测试数量与复测准备步骤统一维护在开发指南。

无 GPU 的前端 Mock 模式只启动主后端，不使用本页的双进程 start / doctor 流程，命令见开发指南。

## 已有 M0 冒烟入口

已有 `smoke_hivision.py`、`smoke_fashn.py` 和 `smoke_formal_id.py` 分别用于 CPU 制证、GPU 试穿与正装串联；`e2e_live_test.py` 执行真实双进程 HTTP 验收。用户照片、生成图片、原始日志和私密配置保留在被忽略的本地目录，公开记录需脱敏；每类测试的前置条件与证据口径见开发指南。
