# JingJian V2 开发与联调指南

本文按提交 `98eb3e0` 的代码、模板清单及本地验收记录整理。入口见 [README](../README.md)，范围见 [V1.1 基线](baseline-v1.1.md)，接口定义见 [OpenAPI 快照](openapi.json)。

## 环境与配置

所有命令从仓库根目录执行。Python 3.11 的两套环境分别同步：

```powershell
uv sync --project backend --locked --python 3.11
uv sync --project workers/fashn --locked --python 3.11
```

主后端使用 CPU ONNX Runtime、Hivision-MODNet + MTCNN；Worker 使用 PyTorch CUDA、BF16、FASHN、DWPose 和 Human Parser。版本以各自 `uv.lock` 为准，不混装环境。迁移目录为 `backend/migrations/`，配置为 `backend/alembic.ini`。

现有性能记录来自 RTX 4080 Laptop GPU，使用 Python 3.11.9、PyTorch 2.7.1+cu126 / CUDA 12.6 和 GPU ONNX Runtime 1.22.0；这些单次记录不能替代 RTX 4060 的稳定性验收。

主后端先读取根目录 `.env`，再用进程环境覆盖同名值；`start.ps1` 加载该文件供两个子进程继承。

| 配置 | 用途 |
|---|---|
| `APP_SECRET_KEY` | 启动脚本要求填写的独立随机秘密 |
| `DATA_DIR` | 数据目录，相对仓库根解析，默认 `./data` |
| `GPU_WORKER_URL` | 默认 `http://127.0.0.1:8002` |
| `INTERNAL_WORKER_TOKEN` | 内部 Bearer Token，与其他秘密分别生成 |
| `DASHSCOPE_API_KEY` / `DASHSCOPE_API_HOST` | 百炼 Key 与北京工作空间地址 |
| `PORTRAIT_MODEL` | `qwen-image-3.0` |
| `API_DAILY_BUDGET_MICROYUAN` / `API_JOB_BUDGET_MICROYUAN` | 当日总预算 / 单任务上限，整数微元；0 拒绝新的真实付费提交 |
| `ALLOWED_ORIGINS` | 可选，逗号分隔；默认允许 localhost / 127.0.0.1 的 5173、3000、8000 端口 |
| `MOCK_JOB_TYPES` | 可选，逗号分隔的任务类型；留空走真实执行路径 |
| `ADMIN_INIT_PASSWORD` | 可选，仅首次初始化使用；留空则生成凭据文件 |
| `COOKIE_SECURE` | HTTPS 使用 1，本机 HTTP 使用默认 0 |

随机秘密可分别执行一次 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成。管理员用户名为 `admin`；未提供初始化密码时凭据写入 `DATA_DIR/secrets/admin-init.txt`，已有管理员不会因修改初始化配置而重置密码。

完整部署命令和日志见 [脚本说明](../scripts/README.md)。正式演示一个主后端实例、一个 Uvicorn worker，无 reload。`/health/live` 仅表示存活；管理员 `/api/v1/admin/health` 区分调度器、数据库、GPU 与云配置状态。

## 自动化测试

当前源码共 **137 项：后端 92 + Worker 45**，分别执行：

```powershell
.\backend\.venv\Scripts\python.exe -m pytest backend\tests -q
.\workers\fashn\.venv\Scripts\python.exe -m pytest workers\fashn\tests -q
```

后端包含真实 Hivision、业务核心和百炼 MockTransport 测试。Hivision 测试需要本地模型、源码及 `data/m0/inputs/person.jpg`；Worker 单元测试不代表真实 GPU 推理验收，百炼单元测试不产生真实付费请求。

原 E2E 摘要的 133 项（88 + 45）属于较早快照；当前 137 为源码收集数，完整通过状态以当前测试输出为准，不回写历史数字。

## 真实双进程 HTTP E2E

`scripts/e2e_live_test.py` 已有留档为 **131 次真实 HTTP 校验、7 张成片、0 次付费云提交**，覆盖认证、CSRF、证件照三类导出、二寸 50 KB、两种试穿、作品另存照片后再制证、跨账号 404 和五项管理接口。

### 准备

1. 停止原服务并保留原配置，测试单独设置 `DATA_DIR=./data/e2e_run`。
2. 填写独立随机秘密；两项 API 预算为 0，`DASHSCOPE_API_KEY`、`DASHSCOPE_API_HOST`、`MOCK_JOB_TYPES` 和 `ADMIN_INIT_PASSWORD` 留空；允许 Origin 包含 `http://127.0.0.1:8000`。脚本会校验云端 `configured=false`，因此仅清零预算仍不足以满足这套本地 E2E 的前置条件。
3. 在 `data/e2e_test/inputs/` 准备六张授权图片：`id_person_1.jpg`、`id_person_2.jpg`、`tryon_person_1.jpg`、`tryon_garment_1.jpg`、`tryon_person_2.jpg`、`tryon_garment_2.jpg`，来源记录为同目录 `sources.json`。
4. 首次启动生成 `data/e2e_run/secrets/admin-init.txt`，脚本从中读取管理员；已有测试库需保留匹配的凭据文件。

### 运行

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\start.ps1
try {
    New-Item -ItemType Directory -Path .\data\e2e_test\outputs -Force | Out-Null
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\doctor.ps1 |
        Out-File -FilePath .\data\e2e_test\outputs\doctor.log -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw 'doctor 检查未通过' }
    .\backend\.venv\Scripts\python.exe scripts\e2e_live_test.py
    if ($LASTEXITCODE -ne 0) { throw 'HTTP E2E 未通过' }
} finally {
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\stop.ps1
}
```

脚本要求两个服务已启动，并读取包含「诊断通过」的 UTF-8 `doctor.log`。它会创建测试账号、关闭写真总开关，刷新 `data/e2e_test/outputs/e2e_summary.json`、成片及 `docs/openapi.json`。停止后再恢复原配置。测试素材、凭据与 `data/` 中的记录不随仓库交付。

既有摘要的 doctor 通过；cleanup 确认服务 PID 已退出、8000/8002 已释放、PID 文件已移除。云端付费冒烟另行统计，不加入原 131 次校验。

## 前端联调契约

### 同主机名代理、Cookie 与 CSRF

前端代理同主机名 `/api` 到主后端，例如 Vite：

```javascript
export default {
  server: {
    proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } }
  }
}
```

浏览器地址统一 localhost 或 127.0.0.1；真实前端 Origin 加入 `ALLOWED_ORIGINS`。浏览器自动发送 Origin，不手工设置该受限请求头；命令行客户端显式发送允许的 Origin。

1. `GET /api/v1/auth/session`：取得 HttpOnly Cookie 和 `csrf_token`，未登录也可获取匿名会话。
2. 注册 / 登录 JSON 使用 `username`、`password`，携带 Cookie、`Origin` 和 `X-CSRF-Token`。
3. 注册、登录、退出会轮换会话，前端更新保存的 CSRF Token。
4. 后续写请求均发送 `X-CSRF-Token`；浏览器 fetch 使用 `credentials: 'include'`。

```javascript
const session = await fetch('/api/v1/auth/session', {
  credentials: 'include'
}).then(r => r.json())
const login = await fetch('/api/v1/auth/login', {
  method: 'POST', credentials: 'include',
  headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': session.csrf_token },
  body: JSON.stringify({ username: 'student', password: '<password>' })
}).then(r => r.json())
// 后续写请求使用 login.csrf_token。
```

### 上传、幂等、分页与轮询

体验次数、重试记账、离线清理和旧记录处理见[体验额度与停机恢复](trial-recovery.md)。

- 先通过 `POST /api/v1/photos` 的 multipart `file` 上传，取得 `photo_id`；任务引用照片库 ID，不提交客户端路径。
- 用户照片上传上限 10 MB / 4000 万像素，纠正 EXIF 方向并移除元数据。默认 `role=person`，宽高均至少 600 像素，需正好检测到一张清晰人脸。服装、风格参考图分别使用 `?role=garment` 和 `?role=style`。人物输入在任务提交时再次核验。管理员独立模板素材入口沿用 20 MB。
- `GET /api/v1/photos/{id}/quality` 校验已有照片。YuNet 定位人脸后，以 192×192 灰度脸部区域的拉普拉斯方差检测明显模糊。当前低于 35 提示重传。该值为经验阈值，不能替代正式证件审核。
- 写真从首次开始执行起计时，目标 120 秒，180 秒到期。超时后 `step=timeout`。若提交或轮询期间无法确认费用，保留 `status=unknown` 及预留额。已经结算但下载失败的任务不再开放付费重试。计时覆盖预处理、提交、轮询和下载，重启不会重新获得完整时限。
- 运行 `backend/tests/test_core.py` 中的 `test_bounded_portrait_wait_and_no_paid_retry` 可复测超时边界。默认用缩短的时限，设置环境变量 `JJ_REAL_TIMEOUT_TEST=1` 后轮询用例使用真实 180 秒。两种方式均使用模拟供应商，检查超时记录、费用状态及禁止重复付费。
- 任务详情的 `started_at` 为首次开始执行的 UTC 时间，排队时用当前时间减去 `created_at`，开始执行后用 `started_at` 减去 `created_at`。旧任务没有起始记录时不推算。
- `POST /api/v1/jobs/{id}/retry` 仅允许明确失败的原任务重试一次。提交 JSON 对象，本地任务传 `{}`，付费写真需要重新确认 `consent_version`。界面使用 `retryable` 和 `retry_cost`（微元）展示入口。重复调用返回同一重试任务，耗尽预算会被拒绝。
- `POST /api/v1/jobs` 需要 `Idempotency-Key`：首次 202；同键同内容 200 返回原任务；内容冲突 409；原任务已删 410。重试同一提交沿用原键，新任务使用新键。
- 列表为 `{"items":[],"total":0,"page":1,"page_size":20}`，page_size 上限 100；模板列表另带 `capabilities`。
- 错误为 `{"error":{"code":"INVALID_PARAMS","message":"…","field":"params.width"}}`，field 可省略；跨账号资源访问返回 404。
- 时间为 ISO-8601 UTC。前 30 秒建议每 2 秒查询 `GET /api/v1/jobs/{id}`，之后每 5 秒；`succeeded/failed/cancelled/unknown` 停止轮询。
- `unknown` 表示付费受理结果不确定，需核对供应商，不自动换键重发。完成后按 `works[].id` 调用 `GET /api/v1/works/{id}/file`。
- `POST /api/v1/works/{id}/save-as-photo` 将作品加入照片库，返回新照片，可继续制证或提交任务。

### 三类任务最小样例

以下均为 `POST /api/v1/jobs`，共用 Cookie、`Origin`、`X-CSRF-Token`、`Content-Type: application/json` 和每个任务独立的 `Idempotency-Key`。`<...>` 替换为实际 ID；响应是字段节选。

**证件照**：HTTP 参数 background 使用 `#RRGGBB`，默认额外导出透明 PNG。

```json
{
  "type": "id_photo",
  "inputs": [{"role": "person", "photo_id": "<person_photo_id>"}],
  "params": {"width": 295, "height": 413, "background": "#438EDB"}
}
```

```json
{"id":"<job_id>","type":"id_photo","status":"queued","mock":false,"requested_count":2,"output_count":0,"works":[]}
```

**上装试穿**：人物和衣服均先上传；只开放 tops，服装图类型可为 flat-lay 或 model。

```json
{
  "type": "virtual_tryon",
  "inputs": [
    {"role": "person", "photo_id": "<person_photo_id>"},
    {"role": "garment", "photo_id": "<garment_photo_id>"}
  ],
  "params": {"category": "tops", "garment_photo_type": "flat-lay", "seed": 42}
}
```

```json
{"id":"<job_id>","type":"virtual_tryon","status":"queued","mock":false,"requested_count":1,"output_count":0,"works":[]}
```

使用内置服装模板时，只传人物输入并指定服装 template_id，后端自动加入服装素材。

**双图风格写真**：下例自动追加内置风格图，只上传人物；提交前展示外发告知、费用并获得授权。

```json
{
  "type": "portrait",
  "inputs": [{"role": "person", "photo_id": "<person_photo_id>"}],
  "template_id": "4ca523c2-1c89-45c0-bbd3-7bcc1a331010",
  "params": {"n": 1},
  "consent_version": "bailian-beijing-v1"
}
```

```json
{"id":"<job_id>","type":"portrait","status":"queued","mock":false,"requested_count":1,"output_count":0,"works":[]}
```

不选模板时在 params.prompt 填自定义提示词，可自行追加 style 角色照片。模板提示词与用户补充提示词合并。人物和风格图合计最多 3 张，模板追加的图也计数、计费，不要重复提交同一内置参考图。

终态 works 包含作品 ID、kind、position；同时检查 requested_count、output_count、warnings 以处理部分成功。Mock 返回 `mock:true`、`mock_preview` 作品和开发提示，不保证真实成片数量、尺寸或画质。

参数补充（完整校验规则以当前 API 实现为准）：

| 任务 | params 字段 |
|---|---|
| id_photo | width=295、height=413、dpi=300、background=#438EDB；max_file_kb 默认 null，export_transparent 默认 true，generate_print_layout 默认 false |
| virtual_tryon | category 固定 tops；garment_photo_type 默认 flat-lay；seed 默认 42；num_timesteps 固定 30 |
| portrait | 自定义时 prompt 必填，模板可提供；negative_prompt 默认空，size 默认 1024*1024，n 默认 1、范围 1–6，seed 可选 |

证件照 max_file_kb 约束每份 JPEG，包含选中的六寸排版；透明 PNG 不按 JPEG 质量压缩。无法满足指定规格时返回任务失败及明确错误。

### 无 GPU 的前端组员：只启动主后端

只同步 backend 环境，使用独立数据目录和三种任务的 Mock，不运行同时启动 Worker 的 start.ps1：

```powershell
uv sync --project backend --locked --python 3.11
$env:DATA_DIR = './data/frontend_mock'
$env:MOCK_JOB_TYPES = 'id_photo,virtual_tryon,portrait'
.\backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000 --workers 1
```

无需 CUDA、GPU Worker 或模型权重，不发送付费请求。会话、上传、任务状态和下载仍走真实业务接口；`/docs` 用于查阅契约，写请求按上文 Cookie / CSRF 示例或前端代理联调，Ctrl+C 停止。手动启动的进程不写双进程 PID 记录，不通过 `stop.ps1` 停止。

前端读取模板响应的 `capabilities`：Mock 类型带 `available:true`、`execution:"local"`、`mock:true`（写真仍受总开关控制）。Mock 只替换执行阶段，仍校验输入角色、所有权和参数；结果是人物原图的 `mock_preview`，不模拟真实制证或换装画质。

写真 Mock 仍遵守总开关：新数据目录默认开启；若曾关闭，管理员向 `PUT /api/v1/admin/portrait-switch` 提交 `{"enabled":true}`。此模式不以完整双进程 doctor 作为通过条件。恢复真实模式时清空 MOCK_JOB_TYPES 并重启主后端。

### 五项管理接口

管理员使用相同的 Cookie / CSRF 流程，普通用户访问返回 403。

| 操作 | 方法与路径 | 请求或返回 |
|---|---|---|
| 模板上下架 | PATCH /api/v1/admin/templates/{id}/availability | `{"available":true}` |
| 失败任务 | GET /api/v1/admin/jobs/failed | 分页列表，含 failed 和 unknown |
| API 用量与费用 | GET /api/v1/admin/usage | 分页记录及 reserved_microyuan / settled_microyuan 汇总 |
| 写真总开关 | PUT /api/v1/admin/portrait-switch | `{"enabled":true}`，重启后保留 |
| 系统健康 | GET /api/v1/admin/health | 后端、SQLite、GPU Worker 与写真配置状态 |

## 内置模板与费用

当前清单共 8 套，启动时初始化。前端通过 `GET /api/v1/templates?type=...` 读取实际可用项；类型为 id_photo、garment、portrait_style。

| 模板 ID | 名称 | 类型 / 默认输入 |
|---|---|---|
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331001` | 一寸证件照 · 蓝底 | id_photo，人物 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331002` | 二寸证件照 · 白底 | id_photo，人物 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331003` | 藏青衬衫 · 平铺示意图 | garment，人物 + 内置服装 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331004` | 柔光棚拍写真 | portrait_style，人物 + 提示词 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331010` | 商务精英 · 高层落地窗 | portrait_style，人物 + 内置风格图 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331011` | 复古胶片 · 暖阳咖啡馆 | portrait_style，人物 + 内置风格图 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331012` | 时尚杂志 · 伦勃朗黑白 | portrait_style，人物 + 内置风格图 |
| `4ca523c2-1c89-45c0-bbd3-7bcc1a331013` | 新中式 · 古典园林 | portrait_style，人物 + 内置风格图 |

后四套新增模板默认 `768*1024`、输出 1 张 PNG；参考图在 `assets/materials/`，完整提示词和素材归属见 [素材清单](../assets/manifest.json)。

当前代码和留档 usage 使用以下费用口径，输入数包括模板素材：

```text
预估费用（元） = 0.02 × 输入图片数 + 0.18 × 输出图片数
预留微元       = 20,000 × 输入图片数 + 180,000 × 输出图片数
1 元           = 1,000,000 微元
```

1 入 1 出 ¥0.20，2 入 1 出 ¥0.22，3 入 1 出 ¥0.24。资格检查和预留同事务执行，按实际 usage 结算释放差额。每日预算按 UTC 日期汇总全站的已结算额与剩余预留额，`unknown` 任务继续占用预留。此为当前快照和本机记录的计费口径，其他工作空间或未来资费以实际账单为准。

## 启用百炼云端写真

在本地 .env 填写：

```dotenv
DASHSCOPE_API_KEY=<真实 API Key>
DASHSCOPE_API_HOST=https://<WorkspaceId>.cn-beijing.maas.aliyuncs.com
PORTRAIT_MODEL=qwen-image-3.0
API_DAILY_BUDGET_MICROYUAN=<批准的每日微元额度>
API_JOB_BUDGET_MICROYUAN=<批准的单任务微元额度>
```

重启主后端，清空真实写真对应的 Mock 类型。管理员通过 `PUT /api/v1/admin/portrait-switch` 设置 `{"enabled":true}`。开关保存于 `DATA_DIR/portrait-switch.json`，E2E 会关闭它；管理员 health 的 portrait.configured、portrait.enabled 和模板 capabilities 用于确认状态及预算可用性。

提交带 `consent_version=bailian-beijing-v1`，参考图合计 1–3 张，params.n 为 1–6。外发前逐图纠正方向、移除元数据，压至最大边 2048 的 JPEG。尺寸写为 `宽*高`，默认 1024*1024，新增四套模板为 768*1024。

主后端异步提交 `/api/v1/services/aigc/image-generation/generation`，使用 `X-DashScope-Async: enable`，查询 `/api/v1/tasks/{task_id}`，将 URL 结果下载到本地作品库。前端只查询本地后端，不持有供应商 Key。

已有外部任务 ID 就续查；下载失败只重试下载。受理未知且无外部 ID 时进入 unknown、保留预留额、不自动重复付费。日志和共享截图不包含 Key、内部 Token 或带签名的结果 URL。

### 并发与真实付费记录

当前主后端写真槽位为 **2**。本机该工作空间四风格首轮并发曾出现两次 429，后续串行补齐；2 是该环境实测与当前代码限制，不代表所有百炼账号的统一额度。

| 场景 | 已验证结果 | 费用与记录 |
|---|---|---|
| 最小真实单图 | 1 入 1 出，1024×1024 PNG；任务 36.066 秒，生成提交 1 次 | ¥0.20；`data/m0/qwen_smoke_out/summary.json` |
| 四风格单图 | 4 个受理任务，各 768×1024；另保留 2 次被拒的 429 历史，后两套串行补齐 | 合计 ¥0.80；`data/m0/qwen_styles_out/summary.json` |
| 双图风格 | 商务、复古各 1 张，均 2 入 1 出、768×1024；生成分别 53.605 / 49.674 秒，串行提交 2 次 | 每张 ¥0.22，合计 ¥0.44；`data/m0/qwen_styles_out/dualref_summary.json` |

四套双图模板均已入库，真实双图记录覆盖前两套；黑白和新中式的单图成功不能标为双图实测通过。入库记录为 `data/m0/qwen_styles_out/assets_installation_report.json`。

以上为既有留档，不是单元测试自动触发的付费步骤。图文报告保留生成时快照，后续单图 / 双图补充以本节摘要为准。3 张参考图付费、30 组画质及 RTX 4060 连续稳定性仍需独立验收证据。

## 新机器模型与数据准备

- **清单**：[models/manifest.json](../models/manifest.json) 固定 8 份权重的来源、版本 / revision、字节数与 SHA-256。权重、环境、数据库和私有输入不入库；先放置模型，再运行 setup 核验。
- **Hivision**：`models/hivision/` 下放 hivision_modnet.onnx、pnet.onnx、rnet.onnx、onet.onnx；源码在 `models/hivision/source/hivision/`，提交 `5c191e2577f14755a69d9df6db415fab23aca484`。保留 LICENSE、UPSTREAM_REVISION 和 LOCAL_CHANGES.txt；当前副本移除了 Gradio 演示导入，不能用未核对源码替换。
- **FASHN**：`models/fashn-vton/model.safetensors` 和 `dwpose/yolox_l.onnx`、`dwpose/dw-ll_ucoco_384.onnx`。Python 包代码提交由锁文件固定，权重提交见模型清单，二者不是同一 revision。
- **Human Parser**：保留 `models/fashn-vton/hf-cache/hub/models--fashn-ai--fashn-human-parser/` 缓存结构。快照 `1f80c34dbab321c5730dda5c3fea279fd3e97498` 中还需要 `config.json`、`preprocessor_config.json`；迁移缓存时保留 refs、blobs 和快照文件 / 链接的可读性，不只复制 model.safetensors。
- **模板素材**：保留已跟踪的 `assets/manifest.json` 和 `assets/materials/` 四张图片；初始化导入新增素材和模板，已有同 ID 数据不会自动覆盖。
- **本地数据**：首次启动自动迁移并初始化管理员；复测需另行准备 `data/m0/inputs/` 和 E2E 素材。数据库、会话、秘密不作为公开样例分发。

Human Parser 继承 NVIDIA SegFormer 非商业研究 / 评估限制，不能套用 FASHN 主模型的 Apache-2.0。Pexels 归属见素材清单及测试 sources.json，不能暗示人物背书。标准证件照和本地试穿不外发图片；云写真发送获授权参考图，删除本地文件不等于删除供应商副本。
