"""M0 验证、M3 接入百炼北京工作空间 qwen-image-3.0 异步图生图。

用异步 httpx 提交、轮询、下载并保留 usage；已有外部 ID 续查，
受理未知且无 ID 时交由 jobs 标为 unknown，不自动重新付费提交。
"""
