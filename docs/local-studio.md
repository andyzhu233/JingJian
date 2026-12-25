# 镜间 · 校园 AI 照相馆

镜间是一个基于 Flask、SQLite 和 ONNX Runtime 的软件工程课程项目。照片处理和模型推理都在本机运行。

| 功能 | 输出 |
| --- | --- |
| 证件照 | 自动校平轻微歪头、按需补光、居中裁剪、换底，可选领带西装、敞领西装或保留原衣，按字节上限导出 JPEG。 |
| 双风格对照 | 同一张人像的 Candy 和 Mosaic 两种写真。 |
| 本地 AI 棚拍照 | 自训练调光模型校正曝光、偏色和侧光，合成蓝底或白底，导出 450 × 630 像素胸像及 295 × 413 像素一寸照。 |

## Windows 启动

安装 Git 和 64 位 Python 3.12，然后在 PowerShell 运行以下命令。已经下载项目时，从创建虚拟环境的命令开始。

```powershell
git clone https://github.com/andyzhu233/JingJian.git
cd JingJian
py -3.12 -m venv .venv
& ./.venv/Scripts/python.exe -m pip install -r requirements.txt
& ./.venv/Scripts/python.exe launch.py
```

安装依赖后可断网使用。启动器会打开 [镜间照相馆](http://127.0.0.1:8766/)。注册账号后，点击「使用演示人像」，选择任一制作模式并提交。`start.cmd` 也可以启动已安装依赖的项目。

管理员登录信息在首次启动时生成，保存在 `data/管理员登录.txt`。账号、任务、作品和会话密钥都存放在本机的 `data/` 目录。使用 `PHOTO_DATA` 可指定数据目录，使用 `PHOTO_PORT` 可配置本机端口。

## 制作正装证件照

1. 在本地版「制作台」选择「证件照」，上传双眼清晰、头顶留白、颈部可见的单人正面照。
2. 选择服装、底色和光线校正方式。默认使用领带西装和「自动补光」。需要保留拍摄时的衣服时，选择「保留原衣」。
3. 确认照片使用授权后，点击「预览补光」。左边显示原光，右边随滑块变化。预览仅显示脸部，不创建任务或作品。选好强度后点击「制作证件照」生成完整成片。
4. 制作后检查头发、下巴与领口的衔接。可展开「西装微调」调节领口高度和西装大小，再次制作即可查看变化。高领、围巾或头发遮挡颈部时，换用露出颈部的照片通常更自然。

补光强度每次调节 5%。0% 保留原光，100% 使用默认自动校正，最高可调至 200%。点击「恢复默认」回到 100%。强度表示校正力度，实际亮度变化取决于照片的明暗分布。光线均匀的照片在 100% 以内可能没有明显变化。

「自动补光」会比较额头和两颊的亮度，按需提亮阴影、控制高光。程序在合成背景和西装前调整原照片的亮度，保留五官和皮肤纹理。选择「保留原光」可以关闭亮度调整。若画面很暗且首次检测不到人脸，预览和正式制作都会用提亮的副本再定位一次，副本仅用于定位五官。

严重过曝或暗部丢失细节时，成片下方可能出现重拍建议，仍可下载。补光无法找回已经丢失的细节，也无法消除遮住眼睛的镜片反光。建议面向柔和的光源拍摄，避开背后的亮窗。

程序使用双眼连线校正平面倾斜，保留拍摄时的五官，不补画侧脸。人脸偏转明显时会提示重拍。默认构图会把头发计入头部轮廓，发顶到下巴约占画面高度的一半，头顶约留 8% 的空间。蓬松发型会多留一些横向空间。需要不同构图时可在「裁剪与文件大小」中调节放大和位置。

「保留原衣」会连同双肩一起旋转，近景照可能会延展下方衣料。照片只拍到下巴时，请换用拍到双肩的照片或选择西装。正装模式采用本地模板合成，肩宽和领口分别适配，在原衣遮挡处延展颈部颜色。若原图头部贴边，成片下方会提示检查裁边，仍可下载。已被原图裁掉的发丝无法恢复。正式报名时请先检查接收方对构图和合成服装的要求。

这些选项属于端口 8766 的 Flask 本地版。V2 虚拟试穿使用独立的模型与接口。

### 回归检查

在项目根目录运行 `python -m unittest discover -s tests -v`。已安装 Playwright 和 Chrome 时，还可运行 `node verify.cjs`，使用临时数据库验证三种选项和导出。通过 `PHOTO_PYTHON` 指定装有项目依赖的 Python 解释器。

## 从头复现训练

```powershell
& ./.venv/Scripts/python.exe train_relight.py --steps 600 --seed 24050327
```

CPU 即可训练。脚本在本机生成成对的正常光照色块和扰动色块，构造曝光、偏色、横向和纵向光照变化。每批提取亮度分位数、颜色分布和二维光照变化特征，使用 Adam 更新一个含 48 个隐藏单元的 MLP。网络输出曝光、红蓝偏色和两个方向上的光照斜率，共 5 个参数。训练更新 1301 个参数。

包中 `models/studio-relight.npz` 是已训练的权重，`models/studio-relight.json` 是测量结果。初版用 4200 个合成样本训练 600 步，另留 800 个独立合成样本评估。加入实际推理用的强度限制后，0–1 范围 RGB 平均绝对误差从约 0.1275 降到 0.0741，下降约 41.9%。这项指标适用于该合成留出集。

## 用自己的照片继续微调

把至少 5 张有训练授权、光照已经符合你目标的清晰正面单人照，放到自己选定的本地目录，如 `references`。尽量选不同人和不同肤色。程序先按原始照片分开训练和留出集，再局部裁出人脸并合成光照扰动。用初版权重开始，并保存到一个新位置，便于比较：

```powershell
& ./.venv/Scripts/python.exe train_relight.py --references ./references --warm-start ./models/studio-relight.npz --steps 250 --output ./models/studio-relight-tuned.npz
```

查看同名 JSON，并实际检查肤色、亮暗过渡、头发边缘和成片像素。确认满意后，把新权重部署为 `models/studio-relight.npz`，重启应用加载。参考照片及账号数据始终保存在本机。已经训练好的权重也可以直接离线使用。

## 项目组成

- `train_relight.py` 负责生成训练样本、训练、评估及输出权重。
- `studio_relight.py` 负责调光模型的加载和推理。
- `local_studio.py` 负责合成棚拍背景及裁剪。
- `imaging.py` 使用预训练 YuNet 做人脸检测，证件照和棚拍照用 RVM 抠图。两个写真风格使用项目原有 Candy 和 Mosaic 权重。
- `id_pose.py` 校验五官位置和估计倾角。`id_light.py` 根据人像遮罩和五官位置估计局部亮度并补光，无需额外权重。`id_layout.py` 负责构图和服装合成。只有选择正装时才加载 `id_parts.py` 使用的分区模型。
- `app.py` 用 Flask 提供本机页面和接口，SQLite 保存账号、任务和作品。后台任务标识 `cloud` 沿用已有数据库的编号，实际执行本机棚拍流程。
- `static/` 存放浏览器页面、交互脚本和演示素材。

## 模型与素材来源

- 预训练 YuNet 来自 [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet)。
- 人像分区使用 [MediaPipe Selfie Multiclass 的 ONNX 转换版](https://huggingface.co/senty-au/selfie_multiclass_256x256-ONNX/tree/6db8421a7150ac20558f2c24675078eb3a1a04d0)。模型来源、校验值及许可见 [NOTICE](../licenses/MediaPipe-Selfie-Multiclass-NOTICE.txt)。
- 两套透明服装模板由内置 imagegen 生成，见[模板生成记录](suit-templates.md)。用户照片不会发送给图像生成服务。
- RVM 使用上游 [v1.0.0](https://github.com/PeterL1n/RobustVideoMatting/releases/tag/v1.0.0) 发布的 `rvm_mobilenetv3_fp32.onnx`，对应[模型实现与导出源码](https://github.com/PeterL1n/RobustVideoMatting/tree/v1.0.0)。
- Candy 和 Mosaic 权重来自 [ONNX Model Zoo Fast Neural Style Transfer](https://github.com/onnx/models/tree/main/validated/vision/style_transfer/fast_neural_style)。
- 演示人像为 scikit-image 归档的 NASA 宇航员 Eileen Collins 样本。相关第三方许可证位于 `licenses/`。
