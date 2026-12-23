# 镜间 JingJian V2

镜间提供证件照、虚拟试穿与多风格写真。本地联调版合入了 `feat/jingjian-studio-ui@af0043ba` 的网页与 `feature@e5885f0c` 的照片生命周期管理。

## 先试网页

1. 启动后端后，打开 [镜间首页](http://127.0.0.1:8000/)，单击「登录 / 注册」创建账号。
2. 从「创作台」进入「智能证件照」。上传正面单人照，选择尺寸和底色，按需勾选透明底或排版，再单击「开始制作」。
3. 在「我的作品」查看作品库、照片库和制作记录。新照片和作品保留 7 天。点开预览可以查看到期时间、下载或提前删除。删除作品不会删除已另存到照片库的副本。

源码包不含模型、运行环境、个人照片或账号。已有 Python 3.11 后端环境与本地 Hivision 资源时，可直接在项目根目录使用该环境运行以下命令。

```powershell
python -B -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

只运行网页和本地证件照时，无需启动试穿服务或填写云端密钥。缺少 GPU 服务或百炼配置时，相应页面允许预览模板并说明原因。完整安装脚本会联网获取体积较大的依赖和模型，请先确认网络与资源需求。

`FastAPI` · `SQLite` · `HivisionIDPhotos` · `FASHN VTON v1.5` · `Qwen-Image 3.0` · `Native Windows`

## 管理后台

管理员登录后，从右上角个人中心进入「管理后台」或打开 [管理后台](http://127.0.0.1:8000/#admin)。若首次启动时未设置 `ADMIN_INIT_PASSWORD`，请在数据目录的 `secrets/admin-init.txt` 查看初始凭据。请勿随源码分发该文件。

五个页面提供制作统计、用户查询、到期清理、服务开关与日志筛选。管理员不能通过后台浏览其他用户的私人照片。操作方法和统计口径见 [管理后台手册](docs/admin-console.md)。

## 核心功能

| 功能 | 能力 |
|---|---|
| 标准证件照 | CPU 离线抠图、换底与裁剪；一寸、二寸、自定义尺寸 / DPI、JPEG 字节上限、透明 PNG、六寸排版 |
| 虚拟试穿 | GPU 本地上装试穿；支持平铺服装图、模特着装图与内置服装模板 |
| AI 写真 | 百炼云端多风格生成；支持自定义提示词，内置 4 套「人像 + 风格参考图」双图模板 |
| 业务联动 | 账号、照片库、任务与作品库；作品可另存为照片继续制作；提供模板、用量、失败任务、写真开关与健康管理接口 |
| 照片保留与审计 | 新照片和作品保留 7 天，到期停止访问。管理员可查看登录、模板与开关操作记录，以及文件清理进度 |

网页位于 `frontend/`，由 FastAPI 同源提供，无需构建。主后端启动后访问 [镜间首页](http://127.0.0.1:8000/)，接口文档保留在 `/docs`。自定义端口时，请将完整访问来源加入 `ALLOWED_ORIGINS`。页面根据登录后的模板接口显示各功能的实际可用状态，模拟任务只用于演示流程。

## 架构概览

```mermaid
flowchart LR
    Client[浏览器 / API 客户端] --> Backend[主后端 :8000]
    Backend --> Storage[SQLite + 本地文件]
    Backend --> CPU[Hivision CPU 证件照]
    Backend --> Worker[GPU Worker :8002]
    Worker --> FASHN[FASHN VTON v1.5]
    Backend --> Cloud[百炼 Qwen-Image 3.0]
```

- **主后端**：`backend/.venv`，负责业务、调度、CPU 制证与云端写真。
- **GPU Worker**：`workers/fashn/.venv`，负责单并发试穿，通过回环 HTTP 与主后端通信。
- 两套依赖分别由 `uv.lock` 固定；每个服务使用一个 Uvicorn worker。

## A04 离线验收

已有后端环境的组员可以先看[本机验收步骤](docs/privacy-a04.md)。验证清理和审计只需要后端环境。连续制作证件照另需本机的 Hivision 资源，无需安装试穿服务或配置云端密钥。

**流量提醒**　下方完整部署的 `setup.ps1` 可能下载数 GB 的模型和依赖。仅做 A04 验收时跳过该脚本。正式接入前请备份现有数据库与照片目录。
## 完整部署

准备原生 Windows、Python 3.11、uv，以及兼容的 NVIDIA GPU / 驱动。从仓库根目录执行以下步骤。

### 1. 准备模型

按 [模型清单](models/manifest.json) 放置本地权重及 Hivision 源码。
[新机器准备说明](docs/development.md#新机器模型与数据准备) 列出了目录和缓存要求。

### 2. 安装依赖

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

脚本同步两个环境、核验权重，并执行数据库迁移。

### 3. 配置环境

检查配置文件。缺少 `.env` 时才从模板创建，已有配置保持不变。

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
```

填写独立随机的 `APP_SECRET_KEY` 和 `INTERNAL_WORKER_TOKEN`，确认数据目录与 Worker 地址。
云写真配置见 [开发指南](docs/development.md#启用百炼云端写真)；本地功能可独立使用。

### 4. 启动服务

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

打开 [Swagger UI](http://127.0.0.1:8000/docs) 浏览接口。
首次生成的管理员凭据位于 `data/secrets/admin-init.txt`（默认数据目录）。
体检、停止与日志位置见 [脚本说明](scripts/README.md)。

## 目录结构

```text
backend/
  app/             主后端与模型适配
  migrations/      Alembic 数据库迁移
  tests/           后端测试
workers/fashn/     GPU Worker、独立环境与测试
assets/            内置模板与参考素材
models/            权重来源与校验清单
scripts/           部署、诊断与验收脚本
docs/              开发文档、设计报告与接口快照
data/              本地数据与运行产物，不入库
```

## 文档导航

| 文档 | 内容 |
|---|---|
| [A04 验收手册](docs/privacy-a04.md) | 离线实测、中文目录修复、照片有效期、管理员接口与验收标准 |
| [开发指南](docs/development.md) | 环境配置、自动化测试、前端 Mock 联调、云写真接入 |
| [图文设计报告](docs/design-report.html) | 可离线浏览的架构、真实成片与验收记录 |
| [OpenAPI 快照](docs/openapi.json) | 前端对接使用的接口定义 |
| [V1.1 实施基线](docs/baseline-v1.1.md) | 课程范围、阶段任务与验收标准 |
| [模型清单](models/manifest.json) | 来源、版本、SHA-256 与逐模型许可 |
| [Windows 脚本说明](scripts/README.md) | 安装、启动、停止与诊断 |

## 开源致谢与许可

- 感谢 HivisionIDPhotos、MTCNN、FASHN VTON、DWPose 等项目；具体权重授权见模型清单。
- FASHN 主模型的 Apache-2.0 不覆盖 Human Parser 继承的 NVIDIA SegFormer **非商业研究 / 评估限制**。
- 云写真使用阿里云百炼商业托管 API，按实际调用计费，并在提交前取得图片外发授权。
- 内置参考素材来自 Pexels，作者、来源与许可记录于 [素材清单](assets/manifest.json)；素材不代表人物为本项目背书。
