"""Offline loopback performance client for JingJian V2. No uploads, cloud jobs or downloads."""

import argparse
import csv
import getpass
import json
import math
import sys
import time
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from uuid import UUID, uuid4

if __package__:
    from .win_counters import FIELDS, Sampler
else:
    from win_counters import FIELDS, Sampler

MODES = ("id_photo", "virtual_tryon")
HOST = "127.0.0.1"
LIMIT = 1024 * 1024


class Stop(RuntimeError):
    """Only fixed messages are allowed in terminal output."""


def percentile(values, q):
    if not values:
        return None
    return sorted(values)[math.ceil(len(values) * q / 100) - 1]


def stats(rows, mode, mock):
    warm = [r["seconds"] for r in rows[1:] if r["status"] == "succeeded"]
    p95 = percentile(warm, 95)
    completed = sum(r["status"] == "succeeded" for r in rows)
    if mock:
        band = "mock_only"
    elif completed != len(rows):
        band = "interrupted"
    elif len(rows) < 20:
        band = "incomplete"
    elif mode == "id_photo":
        band = "within_10s" if p95 <= 10 else "over_10s"
    elif p95 <= 60:
        band = "within_60s"
    else:
        band = "60_to_90s" if p95 <= 90 else "over_90s"
    return {
        "attempts": len(rows),
        "succeeded": completed,
        "warm_successes": len(warm),
        "first_s": rows[0]["seconds"] if rows else None,
        "warm_p50_s": percentile(warm, 50),
        "warm_p95_s": p95,
        "slowest_s": max((r["seconds"] for r in rows), default=None),
        "latency_band": band,
    }


def options(argv=None):
    p = argparse.ArgumentParser(
        description="只连接本机，复用本账号已有照片编号。默认不创建任务。", allow_abbrev=False
    )
    p.add_argument("--probe", action="store_true", help="只检查 Windows 采样，不接触网站")
    p.add_argument("--mode", choices=MODES)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--username")
    p.add_argument("--person-id", type=UUID)
    p.add_argument("--garment-id", type=UUID)
    p.add_argument("--garment-type", choices=("flat-lay", "model"), default="flat-lay")
    p.add_argument("--runs", type=int, default=20, help="总张数含首张，1 到 100")
    p.add_argument("--timeout", type=float, default=300)
    p.add_argument("--poll", type=float, default=0.5)
    p.add_argument("--allow-mock", "--mock-only", action="store_true", help="只允许模拟模式，拒绝真模型")
    p.add_argument("--ack-create-jobs", action="store_true", help="确认生成指定数量的本地任务并保存作品")
    p.add_argument("--cold-start", action="store_true", help="手动声明已重启模型进程，首张为冷启动")
    p.add_argument("--out", type=Path, help="一个尚不存在的结果目录")
    args = p.parse_args(argv)
    if args.probe:
        return args
    if not args.ack_create_jobs or not args.mode or not args.username or not args.person_id:
        p.error("必须给出 --mode、--username、--person-id 和 --ack-create-jobs")
    if (args.mode == "virtual_tryon") != bool(args.garment_id) or args.garment_id == args.person_id:
        p.error("仅试穿需要独立的 --garment-id")
    if not 1 <= args.runs <= 100 or not 1 <= args.port <= 65535:
        p.error("任务数或端口不在范围内")
    if not 0.05 <= args.poll <= 10 or not 1 <= args.timeout <= 3600:
        p.error("轮询间隔或单次超时不在范围内")
    return args


class Session:
    def __init__(self, port):
        self.port = port
        self.cookies = {}
        self.csrf = ""

    def request(self, route, body=None, *, key=None, timeout=10):
        # HTTPConnection neither follows redirects nor consults system proxy settings.
        connection = HTTPConnection(HOST, self.port, timeout=timeout)
        headers = {
            "Origin": f"http://{HOST}:{self.port}",
            "Accept": "application/json",
            "Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items()),
        }
        data = None
        if body is not None:
            headers.update({"Content-Type": "application/json", "X-CSRF-Token": self.csrf})
            data = json.dumps(body).encode()
        if key:
            headers["Idempotency-Key"] = key
        try:
            connection.request("GET" if body is None else "POST", "/api/v1/" + route, data, headers)
            reply = connection.getresponse()
            if not 200 <= reply.status < 300:
                raise Stop(f"本地接口返回 HTTP {reply.status}")
            if reply.headers.get_content_type() != "application/json":
                raise Stop("接口未返回 JSON")
            for field in reply.headers.get_all("Set-Cookie", []):
                for name, item in SimpleCookie(field).items():
                    self.cookies[name] = item.coded_value
            raw = reply.read(LIMIT + 1)
            if len(raw) > LIMIT:
                raise Stop("接口响应过大")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise Stop("接口数据格式不符")
            if route.startswith("auth/"):
                token = result.get("csrf_token")
                if not isinstance(token, str) or not token or not self.cookies:
                    raise Stop("会话校验失败")
                self.csrf = token
            return result
        except TimeoutError as exc:
            raise Stop("timeout") from exc
        except (OSError, HTTPException, CookieError, ValueError) as exc:
            raise Stop("本机服务未响应或数据异常") from exc
        finally:
            connection.close()


def _job(args):
    if args.mode not in MODES:
        raise Stop("只支持证件照和试穿")
    inputs = [{"role": "person", "photo_id": str(args.person_id)}]
    params = {"width": 295, "height": 413, "export_transparent": False, "generate_print_layout": False}
    if args.mode == "virtual_tryon":
        inputs.append({"role": "garment", "photo_id": str(args.garment_id)})
        params = {
            "category": "tops",
            "garment_photo_type": args.garment_type,
            "seed": 42,
            "num_timesteps": 30,
        }
    return {"type": args.mode, "inputs": inputs, "params": params}


def _one(session, args):
    deadline = time.monotonic() + args.timeout
    record = session.request("jobs", _job(args), key=str(uuid4()), timeout=min(args.timeout, 30))
    try:
        job_id = str(UUID(str(record.get("id"))))
    except ValueError:
        return "bad_response"
    while True:
        if (
            record.get("id") != job_id
            or record.get("type") != args.mode
            or record.get("mock") is not args.allow_mock
        ):
            return "mode_changed"
        state = record.get("status")
        if state == "succeeded":
            return (
                "succeeded"
                if record.get("output_count") == 1 and len(record.get("works") or []) == 1
                else "empty"
            )
        if state in ("failed", "unknown", "cancelled"):
            why = str(record.get("error")).lower()
            if any(term in why for term in ("out of memory", "oom", "显存不足")):
                return "oom"
            return state
        if state not in ("queued", "running"):
            return "bad_response"
        time.sleep(max(0, min(args.poll, deadline - time.monotonic())))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout"
        record = session.request("jobs/" + job_id, timeout=min(remaining, 10))


def run(args, password, *, sampler=None, progress=None):
    client = Session(args.port)
    client.request("auth/session")
    client.request("auth/login", {"username": args.username, "password": password})
    rows = []
    resources = {}
    try:
        caps = client.request("templates").get("capabilities", {})
        capability = caps.get(args.mode, {})
        if capability.get("available") is not True or capability.get("execution") != "local":
            raise Stop("当前能力未就绪或不在本地，停止创建任务。")
        if capability.get("mock", False) is not args.allow_mock:
            raise Stop("模拟与真实模式不匹配，停止创建任务。")
        with sampler if sampler is not None else Sampler() as meter:
            for idx in range(1, args.runs + 1):
                if meter:
                    meter.reset()
                start = time.perf_counter()
                try:
                    status = _one(client, args)
                except Stop as exc:
                    status = "timeout" if str(exc) == "timeout" else "request_error"
                elapsed = round(time.perf_counter() - start, 4)
                row = {"run": idx, "status": status, "seconds": elapsed}
                if meter:
                    row.update(meter.snapshot())
                rows.append(row)
                if progress:
                    progress(idx, status, elapsed)
                if status != "succeeded":
                    break
            resources = meter.summary() if meter else {}
    finally:
        try:
            client.request("auth/logout", {})
        except Stop:
            print("会话退出未确认，请检查本机服务。", file=sys.stderr)
    return {
        "mode": args.mode,
        "mock": args.allow_mock,
        "requested_runs": args.runs,
        "first_kind": "cold_declared" if args.cold_start and not args.allow_mock else "first_observed",
        "poll_s": args.poll,
        "completed_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "summary": stats(rows, args.mode, args.allow_mock),
        "resources": resources,
        "runs": rows,
    }


def save(report, target):
    target.mkdir(parents=True, exist_ok=False)
    with (target / "summary.json").open("x", encoding="utf-8") as out:
        json.dump({k: v for k, v in report.items() if k != "runs"}, out, ensure_ascii=False, indent=2)
    with (target / "runs.csv").open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=["run", "status", "seconds", *FIELDS])
        writer.writeheader()
        writer.writerows(report["runs"])


def main():
    args = options()
    if args.probe:
        with Sampler() as meter:
            time.sleep(1.1)
            print(json.dumps(meter.summary(), indent=2))
        return 0
    target = args.out or Path("benchmark-" + datetime.now(UTC).strftime("%Y%m%d-%H%M%SZ"))
    if target.exists():
        print("结果目录已存在，未创建任务。请指定未使用的 --out 目录。", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("请在本机交互终端输入密码。", file=sys.stderr)
        return 2
    try:
        report = run(
            args,
            getpass.getpass("本地测试账号密码（不回显） "),
            progress=lambda i, s, t: print(f"{i}/{args.runs}  {s}  {t:.2f} s", flush=True),
        )
        save(report, target)
    except (Stop, OSError, EOFError, KeyboardInterrupt) as exc:
        print(str(exc) if isinstance(exc, Stop) else "测试中止或报告写入失败。", file=sys.stderr)
        return 2
    print("结果目录", target.resolve())
    print(json.dumps(report["summary"], indent=2))
    return 0 if report["summary"]["succeeded"] == args.runs else 1


if __name__ == "__main__":
    raise SystemExit(main())
