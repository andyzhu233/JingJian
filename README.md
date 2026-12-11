# 镜间 JingJian V2

单台原生 Windows 主机上的校园 AI 照相馆后端：标准证件照、本地上装试穿、百炼异步写真，以及账号、照片库、任务、作品库和五项管理接口。

后端、独立 GPU Worker、Windows 运维脚本已实现，并完成本机真实双进程验收：**133 项测试通过（后端 88 + Worker 45）、131 次真实 HTTP 校验通过、7 张真实成片、8/8 权重 SHA-256 匹配，付费 API 提交为 0**。云写真适配与恢复逻辑已通过 MockTransport 和集成测试，真实付费生成仍待配置与授权后验证。

- [离线图文设计与交付报告](docs/design-report.html)：单文件自包含，可直接双击浏览；含真实对比图、架构、安全、接口与性能证据。
- [OpenAPI 接口快照](docs/openapi.json)：20 个路径、23 个 HTTP 操作，供前端联调。
- [V1.1 精简执行基线](docs/baseline-v1.1.md)：功能边界与验收规则；实际完成情况以报告及验收记录为准。
- [Windows 脚本说明](scripts/README.md) · [模型来源、SHA-256 与许可](models/manifest.json)。

## 双进程、双环境

| 进程 | 独立环境 | 监听 | 职责 |
|---|---|---|---|
| 主后端 | `backend/.venv` | `127.0.0.1:8000` | FastAPI、SQLite WAL、会话、文件归属、任务调度与预算；Hivision CPU 证件照；百炼异步客户端 |
| GPU Worker | `workers/fashn/.venv` | `127.0.0.1:8002` | FASHN VTON v1.5、BF16、单并发推理；内部 Bearer 鉴权，不操作 SQLite |

依赖由两个 `uv.lock` 固定，使用 Python 3.11。主后端不加载 CUDA；每个进程仅一个 Uvicorn worker，关闭 reload。双方共享同一个 `DATA_DIR`，结果按 `job_id/attempt_id` 隔离。本机实测设备为 RTX 4080 Laptop；不要将本次结果视作基线中 RTX 4060 连续稳定性或 30 组画质评分的完成证据。

## Windows 启动步骤

准备 Windows、Python 3.11 / uv、兼容的 NVIDIA 驱动，并按 `models/manifest.json` 人工放置权重和 Hivision 源码。脚本不下载模型，也不生成默认密钥。以下命令均从仓库根目录运行：

```powershell
# 按锁文件同步两个环境、核验权重并执行数据库迁移
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1

# 仅在 .env 不存在时复制，随后手工编辑；不要覆盖已有配置
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
```

在 `.env` 填好独立随机的 `APP_SECRET_KEY`、`INTERNAL_WORKER_TOKEN`，确认 `DATA_DIR=./data`、`GPU_WORKER_URL=http://127.0.0.1:8002`。两个秘密应分别生成，例如分别执行一次 `python -c "import secrets; print(secrets.token_urlsafe(32))"`。离线演示可保持两项 API 预算为 0、百炼配置为空；`MOCK_JOB_TYPES` 不应配置为本次要验收的真实任务类型。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1
# 使用完毕
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

`-ExecutionPolicy Bypass` 仅作用于这一次 PowerShell 进程。启动默认等待 120 秒，可加 `-TimeoutSeconds 180`。首次启动会初始化数据库及模板；未配置 `ADMIN_INIT_PASSWORD` 时，管理员初始化凭据写入 `DATA_DIR/secrets/admin-init.txt`，请在本机查看并妥善保管。

启动后访问 `http://127.0.0.1:8000/docs` 查看在线接口文档。`GET /health/live` 只表示主后端存活；完整健康详情需登录管理员后请求 `/api/v1/admin/health`，区分调度器、数据库、GPU 模型与云端配置状态。进程日志位于 `data/logs/backend.log`、`data/logs/fashn.log`，PID 记录位于 `data/runtime/pids.json`。

前端建议代理同主机名的 `/api`。先 `GET /api/v1/auth/session` 获取 Cookie 和 CSRF Token；写请求携带允许的 `Origin`、`X-CSRF-Token`，浏览器使用 `credentials: include`。注册/登录后使用新返回的 Token。提交任务还需 `Idempotency-Key`，首次 202、同键同内容 200、内容冲突 409、已删除原任务 410。

## 测试与真实 HTTP 复测

从仓库根目录使用各自环境执行：

```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend\tests -q
.\workers\fashn\.venv\Scripts\python.exe -m pytest workers\fashn\tests -q
```

已有验收摘要记录后端 88 项、Worker 45 项，共 133 项通过；后端含真实 Hivision 16 项、百炼 Provider 58 项及业务核心测试。Hivision 测试需本地模型与 M0 输入，Worker 单元测试不等同于真实 GPU 推理验收。

真实 HTTP 脚本 `scripts/e2e_live_test.py` 假定两个服务已经启动，固定使用 `data/e2e_test/inputs/` 的 6 张素材，并从 `data/e2e_run/secrets/admin-init.txt` 读取测试管理员。因此复测应在停机后保留原配置，单独配置 `.env` 的 `DATA_DIR=./data/e2e_run`，填写独立随机秘密，保持付费预算为 0。隔离配置不设置 `ADMIN_INIT_PASSWORD`，以便首次启动生成脚本所需的管理员凭据文件；运行前确认该文件存在。不要将日常用户数据目录用作该脚本的测试目录。

```powershell
# 使用上述隔离配置启动两个服务
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
try {
    New-Item -ItemType Directory -Path .\data\e2e_test\outputs -Force | Out-Null
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1 |
        Out-File -FilePath .\data\e2e_test\outputs\doctor.log -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw 'doctor 检查未通过' }
    .\backend\.venv\Scripts\python.exe scripts\e2e_live_test.py
    if ($LASTEXITCODE -ne 0) { throw '真实 HTTP 验收未通过' }
}
finally {
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
}
```

复测会创建测试账号、刷新 `data/e2e_test/outputs/e2e_summary.json`、真实成片及 `docs/openapi.json`；切换回原配置前先停止服务。当前留档验证了登录与 CSRF、证件照三类导出、二寸 50 KB 上限、两种试穿、`save-as-photo` 串联、跨账号 404 隔离和五项管理接口。

## 启用百炼云端写真

在被忽略的本地 `.env` 中填写：

```dotenv
DASHSCOPE_API_KEY=<你的真实百炼 API Key>
DASHSCOPE_API_HOST=https://<WorkspaceId>.cn-beijing.maas.aliyuncs.com
PORTRAIT_MODEL=qwen-image-3.0
```

同时把 `API_DAILY_BUDGET_MICROYUAN`、`API_JOB_BUDGET_MICROYUAN` 设置为你批准的正整数额度（1 元 = 1,000,000 微元），重启主后端加载配置，并以管理员身份通过 `PUT /api/v1/admin/portrait-switch` 提交 `{"enabled":true}`。末次 E2E 关闭了写真总开关；仅填 Key 不会绕过开关与零预算。用管理员 health 确认 `configured` 和 `enabled` 均为 true。

前端提交 `portrait` 任务前必须告知参考图将外发至阿里云、展示费用并获取授权，携带 `consent_version=bailian-beijing-v1`；人物与风格图合计 1–3 张，输出 1–6 张。客户端异步提交、轮询、下载与预算结算已实现；有外部任务 ID 时续查，提交受理未知且无 ID 时进入 `unknown`、保留预留额，不自动重发。当前代码中的计费参数属于仓库快照，首次付费使用前应核对工作空间和供应商实际资费。

## 目录、证据与许可

- `backend/app/`、`backend/alembic/`：业务接口、数据库迁移、CPU 适配、云写真 Provider 和调度器。
- `workers/fashn/`：GPU 服务、模型适配、锁文件与测试。
- `assets/manifest.json`：版本化模板与素材清单。
- `models/manifest.json`：8 份已核验本地权重的固定来源、哈希和许可；仓库不携带权重。
- `data/e2e_test/outputs/e2e_summary.json`：本机 131 次真实 HTTP 校验及 7 张成片的验收证据。
- `data/e2e_test/inputs/sources.json`：6 张 Pexels 测试图片的作者、来源与许可。
- `data/m0/fashn_out/metrics.json`、`data/m0/formal_id_out/run_summary.json`：本机 M0 推理、显存和男士正装对照记录。

`data/`、日志、数据库、权重、密钥及虚拟环境均被忽略，不应入库。本报告内嵌的公开授权素材与处理结果可离线浏览；仍须尊重肖像、来源许可和生成式内容的使用边界，不能暗示被摄者为产品背书。

标准证件照和当前本地试穿不外发图片；云写真会向阿里云发送用户授权参考图，删除本地文件不代表删除供应商副本。FASHN 主模型的 Apache-2.0 不能覆盖 Human Parser 所继承的 NVIDIA SegFormer 非商业研究/评估限制；模型许可须逐项遵守，商业用途需另行解决。Hivision release 权重没有独立列明许可的边界也已保留在清单中。
