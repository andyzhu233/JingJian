# 镜间 · 校园 AI 照相馆

镜间是一个基于 Flask、SQLite 和 ONNX Runtime 的软件工程课程项目。照片处理和模型推理都在本机运行。

| 功能 | 输出 |
| --- | --- |
| 证件照 | 人像抠图、换底、裁剪及按字节上限导出 JPEG。RVM 抠图保留发梢和发际线细节。 |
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
- `imaging.py` 使用预训练 YuNet 做人脸检测，证件照和棚拍照使用 RVM 在本机估计前景颜色和透明度，再合成背景，保留发丝边缘的细节。两个写真风格使用项目原有 Candy 和 Mosaic 权重。
- `app.py` 用 Flask 提供本机页面和接口，SQLite 保存账号、任务和作品。后台任务标识 `cloud` 沿用已有数据库的编号，实际执行本机棚拍流程。
- `static/` 存放浏览器页面、交互脚本和演示素材。

## 模型与素材来源

- 预训练 YuNet 来自 [OpenCV Zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet)。
- RVM 使用上游 [v1.0.0](https://github.com/PeterL1n/RobustVideoMatting/releases/tag/v1.0.0) 发布的 `rvm_mobilenetv3_fp32.onnx`，对应[模型实现与导出源码](https://github.com/PeterL1n/RobustVideoMatting/tree/v1.0.0)。
- Candy 和 Mosaic 权重来自 [ONNX Model Zoo Fast Neural Style Transfer](https://github.com/onnx/models/tree/main/validated/vision/style_transfer/fast_neural_style)。
- 演示人像为 scikit-image 归档的 NASA 宇航员 Eileen Collins 样本。相关第三方许可证位于 `licenses/`。
