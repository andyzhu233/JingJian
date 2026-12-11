"""工程骨架：仅提供存活探针，不检查数据库、模型或外部服务。"""

from fastapi import FastAPI

app = FastAPI(title="JingJian V2 Backend")


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "ok"}
