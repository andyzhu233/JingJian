"""Beijing-day accounting. BSS account charges never replace task reservations."""
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from .api import Page
from .api.auth import admin_id, user_id
from .config import Settings
from .db import paginate
from .models import api_usage, utc

BJ = timezone(timedelta(hours=8))
DAY = timedelta(days=1)
router = APIRouter(prefix="/billing")


def day_window(instant=None):
    now = datetime.fromisoformat(instant) if instant else datetime.now(UTC)
    start = now.astimezone(BJ).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.date().isoformat(), utc(start.astimezone(UTC)), utc((start + DAY).astimezone(UTC))


def week():
    today = datetime.now(BJ).date()
    return [(today - n * DAY).isoformat() for n in range(6, -1, -1)]


@router.get("/personal")
def personal(request: Request, page: Page = 1, uid: str = Depends(user_id)):
    days = week()
    c = api_usage.c
    start = utc(datetime.fromisoformat(days[0]).replace(tzinfo=BJ).astimezone(UTC))
    local_day = func.date(c.created_at, "+8 hours")
    scope = (c.user_id == uid, c.created_at >= start)
    with request.app.state.engine.connect() as conn:
        totals = dict(conn.execute(select(local_day, func.sum(c.settled_microyuan))
                                   .where(*scope).group_by(local_day)).all())
        rows = paginate(conn, select(
            c.created_at, c.model, c.state, c.job_id,
            c.settled_microyuan.label("amount"), c.reserved_microyuan.label("held")
        ).where(*scope).order_by(c.created_at.desc(), c.id), page, 10)
    return dict(rows, days=[dict(day=d, amount=totals.get(d, 0)) for d in days])


def matches(row, product):
    if product:
        return row.product_code == product
    name = f"{row.product_name or ''} {row.product_detail or ''}".lower()
    return (any(word in name for word in ("百炼", "model studio", "dashscope"))
            or (row.product_code or "").lower() in {"bailian", "dashscope"})


def read_day(client, day, product):
    from alibabacloud_bssopenapi20171214.models import DescribeInstanceBillRequest

    token = None
    items = []
    for _ in range(100):
        body = client.describe_instance_bill(DescribeInstanceBillRequest(
            billing_cycle=day[:7], billing_date=day, granularity="DAILY",
            product_code=product or None, is_billing_item=True,
            max_results=300, next_token=token,
        )).body
        if not body.success or body.data is None:
            raise ValueError("BSS response unavailable")
        for row in body.data.items or []:
            if not matches(row, product):
                continue
            if row.currency != "CNY" or row.billing_date != day or row.pretax_amount is None:
                raise ValueError("Incompatible statement")
            amount = int(round(Decimal(str(row.pretax_amount)) * 1_000_000))
            items.append(dict(day=day, amount=amount, model=row.billing_item or row.product_detail
                              or row.product_name or row.product_code, unit=row.usage_unit, usage=row.usage))
        token = body.data.next_token
        if not token:
            return dict(day=day, amount=sum(i["amount"] for i in items) if items else None,
                        items=items, synced=utc())
    raise ValueError("Incomplete statement")


class Bills:
    def __init__(self, cfg, reload_env=False):
        self.reload_env = reload_env
        self.cfg = cfg
        self.cache = {}
        self.lock = Lock()
        self.client = None
        self.retry = 0

    def connect(self):
        from alibabacloud_bssopenapi20171214.client import Client
        from alibabacloud_tea_openapi.models import Config

        return Client(Config(access_key_id=self.cfg.billing_id,
                             access_key_secret=self.cfg.billing_secret,
                             security_token=self.cfg.billing_token or None,
                             endpoint="business.aliyuncs.com", region_id="cn-hangzhou",
                             connect_timeout=3000, read_timeout=5000))

    def report(self, history, page):
        with self.lock:
            if self.reload_env:
                try:
                    cfg = Settings.load()
                except (OSError, ValueError):
                    return dict(status="error", days=[], items=[], total=0, page=page)
                if cfg != self.cfg:
                    self.cfg = cfg
                    self.cache.clear()
                    self.client = None
                    self.retry = 0
            if not (self.cfg.billing_id and self.cfg.billing_secret):
                return dict(status="missing")
            calendar = week()
            dates = calendar if history else calendar[-1:]
            if monotonic() >= self.retry:
                try:
                    self.client = self.client or self.connect()
                    for d in reversed(dates):
                        if self.cache.get(d, (0,))[0] > monotonic():
                            continue
                        data = read_day(self.client, d, self.cfg.billing_product)
                        ttl = 4.5 if d == dates[-1] else 300 if d == calendar[-2] else 3600
                        self.cache[d] = (monotonic() + ttl, data)
                    self.retry = 0
                except Exception:
                    # Provider exceptions can contain sensitive request information.
                    self.retry = monotonic() + 30
            self.cache = {d: v for d, v in self.cache.items() if d in calendar}
            days, items = [], []
            for d in reversed(dates):
                data = self.cache.get(d, (0, {}))[1]
                days.append(dict(day=d, amount=data.get("amount"), synced=data.get("synced")))
                items.extend(data.get("items", []))
            return dict(status="error" if self.retry else "ok", days=days[::-1],
                        items=items[(page-1)*10:page*10], total=len(items), page=page)


@router.get("/official", dependencies=[Depends(admin_id)])
def official(request: Request, history: bool = False, page: Page = 1):
    return request.app.state.bills.report(history, page)
