# 验证与 Windows 部署脚本

四个运维脚本兼容 Windows PowerShell 5.1，可从任意工作目录调用。setup 支持引导 uv、探测驱动、安装依赖、下载模型及首次生成随机密钥；已有 `.env` 不改写、不输出密钥，迁移照常读取配置。脚本不执行 Git 命令。业务边界见 [V1.1 基线](../docs/baseline-v1.1.md)，Mock 联调见 [开发指南](../docs/development.md)。

## 使用顺序

在仓库根目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
# 安装通过后顺势启动并诊断（可替代上面的命令）：
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Start
# 已完成安装时也可单独启停：
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

`-ExecutionPolicy Bypass` 仅作用于本次 PowerShell 进程，不修改系统执行策略。`start.ps1` 默认最多等待 120 秒，可用 `-TimeoutSeconds 180` 调整。

## 脚本职责

| 脚本 | 实际行为 |
|---|---|
| `setup.ps1` | 查找 uv，缺失时执行官方 Windows 安装器；解析 `nvidia-smi` 驱动支持的 CUDA；同步 CPU 环境并选择 GPU wheel；调用模型准备脚本；仅首次创建 `.env`；迁移数据库；验证 Hivision 导入及真实 CUDA/BF16/ORT session；`-Start` 时调用 start、doctor，失败则调用 stop 后原样报错 |
| `start.ps1` | 读取根目录 `.env`，检查 PID 记录及端口；启动主后端 `127.0.0.1:8000` 和 GPU Worker `127.0.0.1:8002`；均为一个 Uvicorn worker、无 reload；写 PID 和进程创建时间，等待两个健康端点 |
| `stop.ps1` | 只按记录的两个 PID 停止进程，并核对创建时间防止 PID 复用；已退出进程会明确提示，结束后删除 PID 记录；身份不匹配时保留记录并报错，不按进程名或端口结束其他程序 |
| `doctor.ps1` | 只读检查两个虚拟环境、nvidia-smi、8 份权重、`.env` 必需配置和两个 HTTP 健康端点；仅显示配置名称及是否填写，不显示值；收集检查异常后以退出码 1 结束，全通过返回 0 |

setup 会访问依赖源和缺失模型的下载源；锁文件、下载、哈希、迁移或硬件自检失败会直接退出，不静默降级到 CPU。只有无 `.env` 时才从示例生成两个独立随机密钥，云端 Key 留空、预算为零；已有文件不改写。Alembic 按已有配置选用数据目录，安装不会提交云端任务。

## CUDA 安装选择

`nvidia-smi` 的 CUDA Version 是驱动支持上限，不是本机 Toolkit。全部配置使用 Python 3.11；仓库 `uv.lock` 不改写。

| 驱动支持版本 | Torch / torchvision | 安装方式 |
|---|---|---|
| ≥12.6 | 2.7.1+cu126 / 0.22.1+cu126 | 完整 `uv sync --locked`，保持本机验证组合 |
| ≥12.4、<12.6 | 2.6.0+cu124 / 0.21.0+cu124 | 同步锁定非 Torch 依赖，再从官方 cu124 索引安装 |
| ≥12.1、<12.4 | 2.5.1+cu121 / 0.20.1+cu121 | 同上，使用 cu121 |
| ≥11.8、<12.1 | 2.7.1+cu118 / 0.22.1+cu118 | 同上，使用 cu118；见下方限制 |
| <11.8 或无 NVIDIA GPU | 不安装 GPU 环境 | 明确报错，Mock 方式见开发指南 |

较低版本分支是明确选用的运行环境覆盖，不等于 cu126 锁文件组合；Torch 自身依赖可能随对应 wheel 调整。以后直接运行完整 `uv sync` 会恢复 cu126。

**cu118 限制：**现有 Worker 固定调用 ORT 1.22 的 `preload_dlls()`，该 ORT 使用 CUDA 12 / cuDNN 9。只装 cu118 Torch 无法让 CUDA 11.8 驱动支持完整 Worker。脚本会按要求安装 cu118，但实际 ORT CUDA session 不能初始化时明确报错，需升级驱动；不宣称 cu118 完整推理已受支持。cu124/cu121 同样以本机真实自检为准，未在本机较旧驱动上验收。

## 模型准备与校验

```powershell
& .\backend\.venv\Scripts\python.exe -B .\scripts\download_models.py
& .\backend\.venv\Scripts\python.exe -B .\scripts\download_models.py --check-only
# 临时根目录仅准备小资源，不重下 2 GB 主模型：
& .\backend\.venv\Scripts\python.exe -B .\scripts\download_models.py --target-root $env:TEMP\jj-model-check --only hivision-mtcnn human-parser-metadata hivision-source
```

目标根目录采用仓库布局（其下生成 `models/`），清单始终读取本仓库 `models/manifest.json`。默认准备全部资源；`--only` 仅用于定向安装验证。`--check-only` 不联网、不建目录、不改文件，缺失或哈希不符直接失败。

- 已有文件 SHA-256 匹配则跳过；网络下载写 `.part`，支持 Range 续传，校验后 `os.replace`。HF 优先 hf-mirror，网络失败会显式报告并尝试官方源；哈希失败不切源、不发布损坏文件。
- MTCNN 三份 ONNX 从当前 backend 环境安装包复制并核验，不重复下载 wheel。
- Hivision 使用清单固定提交 ZIP、实算归档哈希及 38 个补丁后文件哈希；自动去除两处 Gradio 演示导入，保留 LICENSE、UPSTREAM_REVISION、LOCAL_CHANGES。现有完整副本核验通过则不改写。
- Human Parser 同时准备权重、两个配置和固定 `refs/main`。当前运行加载器仍按仓库名查找，准备缓存不等于修改上游加载器的版本选择；本轮不改 Worker 加载代码。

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

- 本轮升级后的 `setup.ps1` 通过 Windows PowerShell 5.1.22621.4391 AST 检查，并在本机驱动支持 CUDA 12.6 的环境真实运行通过，首次耗时 139.55 秒、缓存后复跑 8.98 秒（均未传 `-Start`）：CPU/GPU 锁定同步、全部模型幂等校验、Alembic 迁移、Hivision 导入、Torch CUDA/BF16 及 ORT CUDA session 均成功。实际版本为 Torch 2.7.1+cu126、ORT 1.22.0；原有 `.env` 与两个 `uv.lock` 的前后 SHA-256 一致。
- 隔离临时目录真实复制 MTCNN 三份权重，下载固定 Hivision 归档并生成 38 个补丁后源码/记录文件，下载 Human Parser 两个配置并写入固定 ref。重复执行时 45 个文件的哈希与修改时间全部不变；配置文件从 100 字节 `.part` 成功续传并核验。`--check-only` 缺失资源时失败且不创建目标目录；全新源码可导入 Hivision。另在临时目录验证首次随机密钥生成，未显示密钥值。
- 本轮未启动服务、未调用付费云端 API；临时目录已清理，8000/8002 无监听且无 Uvicorn 残留。实测日志与摘要保存在 `data/deploy_test/`。uv 首次安装分支、较低 CUDA 驱动分支和本轮新增的 `setup -Start` 串联分支未在这次本机验收中执行。
- 原生 Windows 双进程验收期间，start 启动两个服务，doctor 验证双环境、GPU、8/8 权重和两个健康端点，stop 完成进程退出与 PID 清理。
- `data/e2e_test/outputs/e2e_summary.json` 留档 131 次真实 HTTP 校验、7 张真实成片、0 次付费云提交；cleanup 确认无残留服务 PID、8000/8002 监听或 PID 文件。
- `data/m0/qwen_smoke_out/summary.json` 另记录云写真真实付费冒烟使用的 start / doctor / stop 闭环，未将其混入原 E2E 统计。
- 四个脚本均已通过 Windows PowerShell 5.1 AST 语法检查；最新源码测试数量与复测准备步骤统一维护在开发指南。

无 GPU 的前端 Mock 模式只启动主后端，不使用本页的双进程 start / doctor 流程，命令见开发指南。

## 已有 M0 冒烟入口

已有 `smoke_hivision.py`、`smoke_fashn.py` 和 `smoke_formal_id.py` 分别用于 CPU 制证、GPU 试穿与正装串联；`e2e_live_test.py` 执行真实双进程 HTTP 验收。用户照片、生成图片、原始日志和私密配置保留在被忽略的本地目录，公开记录需脱敏；每类测试的前置条件与证据口径见开发指南。
