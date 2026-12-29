# 镜间 JingJian V2 · 校园 AI 照相馆

镜间把证件照制作、虚拟试穿和多风格写真放在同一个网页创作台。学生可以调整照片、预览效果、下载成片，也可以在个人中心查看制作记录和消费明细。管理员可以管理账号、模板版本和任务，查看服务状态与操作日志。

| 制作入口 | 处理方式 | 使用场景 |
| --- | --- | --- |
| 智能证件照 | 本机 CPU | 调整底色和构图、合成正装、导出报名照与六寸打印页 |
| 虚拟试穿 | 本机 GPU，需部署 FASHN 服务 | 从服装库选择上装或上传服装图，预览试穿效果 |
| 多风格写真 | 阿里云百炼，需配置密钥并授权 | 选择风格模板生成写真，提交前核对预计费用 |

初次使用可从[网页体验](#先试网页)开始。新环境请先看[完整部署](#完整部署)。Windows 演示环境配置好后，运行 `Start-JingJian.cmd` 打开 V2（端口 8767）。根目录的 `start.cmd` 启动的是 [Flask 本地版](docs/local-studio.md)（端口 8766）。

## 本次更新 · 证件照预览与打印

- **六寸打印**　优先按原尺寸排多张。若连一张都放不下，打印页会将一张照片等比缩小并居中。单张成片的像素尺寸和 DPI 保持不变。需要精确实物尺寸时，请先核对打印比例。
- **尺寸校验**　智能构图在网页和服务端统一限制宽度为 100～1200 像素、高度为 100～1600 像素。关闭智能构图后恢复标准模式的尺寸范围。
- **预览确认**　更换照片或调整构图后，等最新预览显示再点击「开始制作」，避免按旧画面提交。
- **模型检查**　分别检查人脸定位、抠图、人像分割模型和两套正装素材。正装缺失时可保留原衣，智能构图模型缺失时可切换到标准模式。
- **超时重试**　预览请求超过 20 秒时，点击「重新预览」即可重试，无需再次上传照片。

## V2 智能构图

在证件照页面勾选「智能扶正与头肩构图」，选择保留原衣、领带西装或敞领西装，调节补光和位置后可自动预览。预览仅读取当前账号照片，不产生任务或云端调用。选择「开始制作」才会保存作品。智能构图支持宽 100～1200、高 100～1600 像素，输入图片不超过 2400 万像素且单边不超过 8000。标准模式继续支持透明 PNG。两种模式均可设置 JPEG 上限和六寸排版。

启动 V2 时请保留仓库根目录的 imaging.py、id_*.py、models 下的 YuNet、RVM 和人像分割模型及 static/suits 下的正装素材。新上传的照片和新作品保留 7 天。原有未设置期限的记录不会被补设过期时间。

## 先试网页

1. 用下方命令启动后打开 [镜间首页](http://127.0.0.1:8000/)。使用 Windows 演示启动器时打开 [演示首页](http://127.0.0.1:8767/)。单击「登录 / 注册」创建账号。
2. 从「创作台」进入「智能证件照」。上传正面单人照，选择尺寸和底色，按需勾选透明底或排版，再单击「开始制作」。
3. 在「我的作品」查看作品库、照片库和制作记录。新照片和作品保留 7 天。点开预览可以查看到期时间、下载或提前删除。删除作品不会删除已另存到照片库的副本。

仓库已包含智能构图使用的 YuNet、RVM、人像分割模型和正装素材。Hivision 资源、FASHN 试穿权重及 Python 环境需要单独准备。用户照片、账号数据库和个人密钥不随仓库分发。已有 Python 3.11 后端环境与本地 Hivision 资源时，可直接在项目根目录使用该环境运行以下命令。

```powershell
python -B -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

只运行网页和本地证件照时，无需启动试穿服务或填写云端密钥。缺少 GPU 服务或百炼配置时，相应页面允许预览模板并说明原因。完整安装脚本会联网获取体积较大的依赖和模型，请先确认网络与资源需求。

`FastAPI` · `SQLite` · `HivisionIDPhotos` · `FASHN VTON v1.5` · `Qwen-Image 3.0` · `Native Windows`

## 管理后台

管理员登录后，点击右上角账号，选择「管理员后台」。若首次启动时未设置 `ADMIN_INIT_PASSWORD`，请在数据目录的 `secrets/admin-init.txt` 查看初始凭据。请勿随源码分发该文件。

在「系统状态」查看运行情况并控制接单。在「用户」搜索账号或昵称，停用或启用普通账号。在「模板」编辑参考图、发布和恢复历史版本。在「任务」查看进度、取消排队。管理员不能浏览其他用户的私人照片。

登录安全、账号处置、模板版本与并发测试的验收方法见 [四项功能演示指南](docs/admin-acceptance.md)。点击「数据与清理」可查看统计、清理记录和操作日志。右上角的「压测报告」显示本次 [N01 本机实测结果](docs/n01/report.html)。浏览报告不会触发新的测试。使用前请按 [后台手册](docs/admin-console.md) 备份旧数据库及媒体目录。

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


## Windows 本机演示版

已配置好模型、Python 虚拟环境和根目录 .env 后，双击 Start-JingJian.cmd。浏览器会打开 http://127.0.0.1:8767/ 。请将这个地址加入 ALLOWED_ORIGINS。演示版使用 data/test-runtime/backend-venv 或 backend/.venv 以及 workers/fashn/.venv，试穿服务使用本机 8002 端口。重复启动会复用已启动的服务。启动日志位于 data/launcher-logs。与默认 8000 端口的脚本分开使用，避免同时启动两个调度器。

如需登录 Windows 后自动运行，双击 Login-Startup.cmd，按提示输入 Y。再次运行并确认可关闭。登录自启仅在当前用户下生效，不自动弹出浏览器。

点击右上角账号可编辑昵称、头像和密码，查看个人和全站今日 API 估算。预算按北京时间每日 00:00 切换，计入已预留的费用，实际扣款请核对服务商账单。更换人像或修改写真参数后需重新授权。管理员可在个人中心查看服务状态、切换写真、管理账号和模板、取消尚未开始的任务。

点击单张照片或成片可删除。删除只移除当前库中的条目，仍被任务等引用的文件会保留。对比功能要求原照片仍在本人照片库内。试穿步数来自本地模型回调，页面轮询可能跳步，其他任务只显示可确认的阶段。

backend/tests/fixtures/glasses.jpg 是 AI 生成的虚构戴眼镜人物，用于离线人像回归测试。


## 百炼账单与预算

个人中心每 5 秒刷新可见页面，切回标签页时立即刷新。点击「消费明细与趋势」查看近 7 天的每日合计与分页明细。个人预估按当前用户的任务计算。站内预算按任务提交时刻归属北京时间自然日，00:00 自动切换，预留和已结算预估都会占用当天额度。跨日完成的任务仍计入提交日。

管理员可查看绑定阿里云账号的百炼日账单。请在 RAM 为专用身份仅授权 bssapi:DescribeInstanceBill，在根目录 .env 填入 ALIBABA_CLOUD_ACCESS_KEY_ID 和 ALIBABA_CLOUD_ACCESS_KEY_SECRET。如使用 STS 临时凭据还需 ALIBABA_CLOUD_SECURITY_TOKEN。使用 Start-JingJian.cmd 启动时，保存后在管理员账单页自动重读配置。不要将密钥发到聊天、前端或提交到 Git。DASHSCOPE_API_KEY 只用于调用模型。

官方数据为中国站人民币账单中按日汇总的应付金额 PretaxAmount，含同一账号下其他应用，不能归到某一个站内用户，也不等于已支付现金。接口按日翻页，默认从返回数据中匹配百炼产品名称或代码，其他产品行不展示。可将 BSS_PRODUCT_CODE 设为费用中心对应的精确产品代码，缩小查询范围。未匹配到记录显示暂无数据。官方出账通常延迟 2–10 分钟，最终以费用中心为准。今日查询短暂缓存，昨日缓存 5 分钟，更早日期缓存 1 小时，失败后等待 30 秒重试。

- [阿里云账单查询与成本管理](https://help.aliyun.com/zh/model-studio/bill-query-and-cost-management)
- [DescribeInstanceBill 接口与 RAM 权限](https://help.aliyun.com/zh/user-center/developer-reference/api-bssopenapi-2017-12-14-describeinstancebill/)
