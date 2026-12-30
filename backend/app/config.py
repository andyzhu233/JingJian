import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONSENT_VERSION = "bailian-beijing-v1"
COOKIE = "jingjian_session"


def studio_status():
    """Check the local files required by each framing option."""
    def present(name):
        path = ROOT / name
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    ready = present("models/yunet.onnx") and present("models/rvm_mobilenetv3_fp32.onnx")
    parts = ready and present("models/selfie_multiclass_256x256.onnx")
    return {
        "original": ready,
        "tie": parts and present("static/suits/tie.png"),
        "blazer": parts and present("static/suits/blazer.png"),
    }


def id_photo_ready():
    directory = ROOT / "models/hivision"
    return all(
        (directory / name).is_file()
        for name in (
            "source/hivision/__init__.py",
            "hivision_modnet.onnx",
            "pnet.onnx",
            "rnet.onnx",
            "onet.onnx",
        )
    )


@dataclass(frozen=True)
class Settings:
    data: Path
    origins: frozenset[str]
    api_host: str
    api_key: str
    model: str
    gpu_url: str
    worker_token: str
    daily_budget: int
    job_budget: int
    admin_password: str
    secure_cookie: bool
    mock_types: frozenset[str]
    poll_seconds: float = 2.0
    billing_id: str = field(default="", repr=False)
    billing_secret: str = field(default="", repr=False)
    billing_token: str = field(default="", repr=False)
    billing_product: str = ""
    daily_trials: int = 0

    @classmethod
    def load(cls):
        values = {}
        env_file = ROOT / ".env"
        if env_file.is_file():
            for line in env_file.read_text(encoding="utf-8-sig").splitlines():
                if line.strip() and not line.lstrip().startswith("#"):
                    key, value = line.split("=", 1)
                    values[key.strip()] = value.strip().strip("\"'")
        values.update(os.environ)
        get = values.get
        defaults = ",".join(
            f"http://{host}:{port}" for host in ("localhost", "127.0.0.1") for port in (5173, 3000, 8000)
        )
        return cls(
            (ROOT / get("DATA_DIR", "data")).resolve(),
            frozenset(origin.strip() for origin in get("ALLOWED_ORIGINS", defaults).split(",")),
            get("DASHSCOPE_API_HOST", "").rstrip("/"),
            get("DASHSCOPE_API_KEY", ""),
            get("PORTRAIT_MODEL", "qwen-image-3.0"),
            get("GPU_WORKER_URL", "http://127.0.0.1:8002").rstrip("/"),
            get("INTERNAL_WORKER_TOKEN", ""),
            int(get("API_DAILY_BUDGET_MICROYUAN", 0)),
            int(get("API_JOB_BUDGET_MICROYUAN", 0)),
            get("ADMIN_INIT_PASSWORD", ""),
            get("COOKIE_SECURE", "0") == "1",
            frozenset(filter(None, get("MOCK_JOB_TYPES", "").split(","))),
            billing_id=get("ALIBABA_CLOUD_ACCESS_KEY_ID", "").strip(),
            billing_secret=get("ALIBABA_CLOUD_ACCESS_KEY_SECRET", "").strip(),
            billing_token=get("ALIBABA_CLOUD_SECURITY_TOKEN", "").strip(),
            billing_product=get("BSS_PRODUCT_CODE", "").strip(),
            daily_trials=max(0, int(get("TRIAL_DAILY_LIMIT", "0") or "0")),
        )

    def portrait_enabled(self):
        return json.loads((self.data / "portrait-switch.json").read_text("utf-8"))["enabled"]

    def set_portrait_enabled(self, enabled):
        target = self.data / "portrait-switch.json"
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enabled": enabled}), encoding="utf-8")
        tmp.replace(target)
