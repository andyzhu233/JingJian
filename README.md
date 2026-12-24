# 镜间 JingJian V2

面向校园人像制作的 AI 照相馆后端：证件照、虚拟试穿与多风格写真。

`FastAPI` · `SQLite` · `HivisionIDPhotos` · `FASHN VTON v1.5` · `Qwen-Image 3.0` · `Native Windows`

## 核心功能

| 功能 | 能力 |
|---|---|
| 标准证件照 | CPU 离线抠图、换底与裁剪；一寸、二寸、自定义尺寸 / DPI、JPEG 字节上限、透明 PNG、六寸排版 |
| 虚拟试穿 | GPU 本地上装试穿；支持平铺服装图、模特着装图与内置服装模板 |
| AI 写真 | 百炼云端多风格生成；支持自定义提示词，内置 4 套「人像 + 风格参考图」双图模板 |
| 业务联动 | 账号、照片库、任务与作品库；作品可另存为照片继续制作；提供模板、用量、失败任务、写真开关与健康管理接口 |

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

## 快速开始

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

首次运行时复制配置模板：

```powershell
Copy-Item .env.example .env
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


## Windows 本机演示版

已配置好模型、Python 虚拟环境和根目录 .env 后，双击 Start-JingJian.cmd。浏览器会打开 http://127.0.0.1:8767/ 。请将这个地址加入 ALLOWED_ORIGINS。演示版使用 data/test-runtime/backend-venv 或 backend/.venv 以及 workers/fashn/.venv，试穿服务使用本机 8002 端口。重复启动会复用已启动的服务。启动日志位于 data/launcher-logs。与默认 8000 端口的脚本分开使用，避免同时启动两个调度器。

如需登录 Windows 后自动运行，双击 Login-Startup.cmd，按提示输入 Y。再次运行并确认可关闭。登录自启仅在当前用户下生效，不自动弹出浏览器。

点击右上角账号可编辑昵称、头像和密码，查看个人和全站今日 API 估算。预算按 UTC 日切换，计入已预留的费用，实际扣款请核对服务商账单。更换人像或修改写真参数后需重新授权。管理员可在个人中心查看服务状态、切换写真、管理账号和模板、取消尚未开始的任务。

点击单张照片或成片可删除。删除只移除当前库中的条目，仍被任务等引用的文件会保留。对比功能要求原照片仍在本人照片库内。试穿步数来自本地模型回调，页面轮询可能跳步，其他任务只显示可确认的阶段。

backend/tests/fixtures/glasses.jpg 是 AI 生成的虚构戴眼镜人物，用于离线人像回归测试。


## 百炼账单与预算

个人中心每 5 秒刷新可见页面，切回标签页时立即刷新。点击「消费明细与趋势」查看近 7 天的每日合计与分页明细。个人预估按当前用户的任务计算。站内预算按任务提交时刻归属北京时间自然日，00:00 自动切换，预留和已结算预估都会占用当天额度。跨日完成的任务仍计入提交日。

管理员可查看绑定阿里云账号的百炼日账单。请在 RAM 为专用身份仅授权 bssapi:DescribeInstanceBill，在根目录 .env 填入 ALIBABA_CLOUD_ACCESS_KEY_ID 和 ALIBABA_CLOUD_ACCESS_KEY_SECRET。如使用 STS 临时凭据还需 ALIBABA_CLOUD_SECURITY_TOKEN。使用 Start-JingJian.cmd 启动时，保存后在管理员账单页自动重读配置。不要将密钥发到聊天、前端或提交到 Git。DASHSCOPE_API_KEY 只用于调用模型。

官方数据为中国站人民币账单中按日汇总的应付金额 PretaxAmount，含同一账号下其他应用，不能归到某一个站内用户，也不等于已支付现金。接口按日翻页，默认从返回数据中匹配百炼产品名称或代码，其他产品行不展示。可将 BSS_PRODUCT_CODE 设为费用中心对应的精确产品代码，缩小查询范围。未匹配到记录显示暂无数据。官方出账通常延迟 2–10 分钟，最终以费用中心为准。今日查询短暂缓存，昨日缓存 5 分钟，更早日期缓存 1 小时，失败后等待 30 秒重试。

- [阿里云账单查询与成本管理](https://help.aliyun.com/zh/model-studio/bill-query-and-cost-management)
- [DescribeInstanceBill 接口与 RAM 权限](https://help.aliyun.com/zh/user-center/developer-reference/api-bssopenapi-2017-12-14-describeinstancebill/)
