"""M0 实测、M2 接入 FASHN VTON v1.5 BF16、DWPose 与 Human Parser。

只执行冻结参数的 tops 推理，记录模型、参数、seed、设备和耗时；
依赖与权重按 M0 清单锁定，不在模块导入时下载或加载模型。
"""
