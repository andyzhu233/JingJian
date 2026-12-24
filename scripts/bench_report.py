"""Dependency-free report for the locally measured N01 workload."""

from html import escape


def html(summary, jobs):
    s = summary

    def sec(n):
        return "—" if n is None else f"{n / 1000:.3f} 秒"

    def verdict(ok):
        return '<em class="pass">达标</em>' if ok else '<em class="fail">待处理</em>'

    def metric(name, value, limit, check):
        return f"<div><small>{name}</small><strong>{value}</strong><span>{limit}</span> {verdict(s['checks'][check])}</div>"

    headers = "".join(
        [
            metric(
                "非推理查询 P95",
                sec(s["non_inference"]["p95_ms"]),
                "≤ 2 秒",
                "non_inference_p95_within_2s",
            ),
            metric(
                "任务号返回最慢", sec(s["by_route"]["submit"]["max_ms"]), "≤ 3 秒", "ids_within_3s"
            ),
            metric(
                "制证执行最慢",
                sec(s["job_ms"]["run_ms"]["max_ms"]),
                "≤ 10 秒",
                "processing_within_10s",
            ),
            metric(
                "提交至完成最慢",
                sec(s["job_ms"]["finish_ms"]["max_ms"]),
                "≤ 10 秒",
                "end_to_end_within_10s",
            ),
        ]
    )
    scale = max(1, max(j["queue_ms"] + j["run_ms"] for j in jobs))
    bars = "".join(
        f"""<tr><th scope="row">{j["client"]:02}</th>
        <td><div class="track" aria-hidden="true"><i style="width:{100 * j["queue_ms"] / scale:.3f}%"></i>
        <b style="width:{100 * j["run_ms"] / scale:.3f}%"></b></div></td>
        <td>{sec(j["submit_ms"])}</td><td>{sec(j["queue_ms"])}</td><td>{sec(j["run_ms"])}</td>
        <td>{sec(j["finish_ms"]) if j["valid"] else "未通过"}</td></tr>"""
        for j in sorted(jobs, key=lambda x: x["finish_ms"])
    )
    names = {
        "jobs": "制作记录",
        "auth/session": "登录会话",
        "photos": "照片库",
        "templates": "模板列表",
        "works": "作品库",
        "submit": "提交任务",
        "download": "读取成片",
        "poll": "查询进度",
    }
    times = "".join(
        f"<tr><th>{names.get(k, escape(k))}</th><td>{v['count']}</td><td>{v['p50_ms']:.2f}</td><td>{v['p95_ms']:.2f}</td><td>{v['max_ms']:.2f}</td></tr>"
        for k, v in s["by_route"].items()
    )
    css = """
    *{box-sizing:border-box}body{background:#f3f7f5;color:#183b37;font:15px/1.6 'Microsoft YaHei',sans-serif;margin:0}
    main{max-width:1100px;margin:auto;padding:30px 24px}
    header{background:#114e49;padding:24px 30px;color:#fff;border-radius:20px}
    header>div{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap}
    h1{font:700 30px 'SimSun',serif;margin:8px 0}h2{font-size:19px;margin:0 0 10px}p{margin:8px 0;color:#536b67}
    header p{color:#d8ebe3}.cards,section{padding:20px 24px;border:1px solid #d8e5df;background:white;border-radius:16px;margin:16px 0}
    .cards{display:grid;grid-template-columns:repeat(4,1fr);gap:16px}.cards strong{display:block;font:600 25px 'Segoe UI',sans-serif;margin:5px 0}
    em{padding:3px 10px;font-style:normal;font-size:13px;border-radius:18px;white-space:nowrap}.pass{color:#096252;background:#d8f5e5}.fail{color:#97391b;background:#fff1d9}
    .scroller{overflow:auto}table{width:100%;border-collapse:collapse;white-space:nowrap;font-variant-numeric:tabular-nums;text-align:right}
    td,th{padding:7px 9px;border-bottom:1px solid #e0ebe6;font-size:14px}th:first-child{text-align:left}
    .graph td:nth-child(2),.graph th:nth-child(2){width:40%;min-width:165px;text-align:left}
    .track{background:#edf3f0;height:14px;display:flex;overflow:hidden;border-radius:5px}
    .track i,.queue{background:#97cabd}.track b,.exec{background:#06675e}.queue,.exec{width:12px;height:12px;display:inline-block;border-radius:3px}
    small{font-size:13px}span{color:#536b67}footer{color:#5c726f}
    @media(max-width:800px){main{padding:12px}.cards{grid-template-columns:1fr 1fr}section,.cards,header{padding:15px}h1{font-size:24px}.cards strong{font-size:21px}}
    @media print{body{background:white}main{padding:0}section{break-inside:avoid}*{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
    """
    note = "本轮各项指标达标" if s["pass"] else "本轮有未达标项目"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
    <title>镜间 N01 并发实测报告</title><style>{css}</style><main>
    <header><div><small>镜间　N01 性能验收</small><small>测试时间（UTC） {escape(s["created_at"][:19].replace("T", " "))}</small></div>
    <div><h1>{s["clients"]} 人在线，{s["concurrent_submissions"]} 人同时制证</h1>{verdict(s["pass"])}</div>
    <p>{note}。返回 {s["distinct_ids"]} 个不同的任务号，验证 {s["verified_images"]} 张成片。共计 {s["http_requests"]} 次 HTTP 请求，异常 {s["http_errors"]} 次，吞吐量 {s["requests_per_second"]} 次/秒。</p></header>
    <div class="cards">{headers}</div>
    <section><h2>每项任务花了多长时间</h2><p><i class="queue"></i> 等待调度　<i class="exec"></i> 执行制证　按客户端观察到的完成时长排序。</p>
    <div class="scroller"><table class="graph"><thead><tr><th>序号</th><th>服务端用时</th><th>返回编号</th><th>排队</th><th>执行</th><th>提交至完成</th></tr></thead><tbody>{bars}</tbody></table></div>
    <p>10 次提交的发起时间跨度为 {s["dispatch_span_ms"]} 毫秒。服务端用时按任务状态时间戳计算，执行含写入结果。客户端每 0.2 秒轮询，提交至完成包括排队和轮询等待，下载另计。</p></section>
    <section><h2>接口响应时间（毫秒）</h2><div class="scroller"><table><thead><tr><th>接口</th><th>请求数</th><th>P50</th><th>P95</th><th>最大值</th></tr></thead><tbody>{times}</tbody></table></div>
    <p>非推理查询按会话、模板、照片、作品和任务列表的 {s["non_inference"]["count"]} 次请求统计。P95 采用升序第 ⌈0.95 × 样本数⌉ 项。含提交、轮询和读取成片的全部请求 P95 为 {s["all_http"]["p95_ms"]:.2f} 毫秒。</p></section>
    <footer>{escape(s["engine"])}　{escape(s["system"])}　Python {s["python"]}　SQLite {s["sqlite"]}<p>在本机回环地址启动独立服务。50 个独立账号完成注册和登录后，10 人使用同一张获授权的样本分别提交制证，另外 40 人查询数据，再执行 5 轮同步查询。成片逐张核验 JPEG、295 × 413 像素和 300 DPI。</p>
    <p>注册、上传和一次预热不计入正式结果。首次预热提交至完成为 {sec(s["warmup"]["finish_ms"])}。结果仅反映本机本轮实测，不代表云写真、GPU 试穿或公网访问性能。</p></footer></main></html>"""
