"""Summarise a de-identified 30-case virtual try-on scorecard. No image access."""

import argparse
import csv
import json
from pathlib import Path


def evaluate(path):
    expected = {f"C{idx:03d}" for idx in range(1, 31)}
    pairs = []
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        if next(reader, None) != ["case_id", "identity", "garment"]:
            raise ValueError("列名必须是 case_id,identity,garment")
        for n, row in enumerate(reader, 2):
            if len(row) != 3 or row[0] not in expected:
                raise ValueError(f"第 {n} 行编号重复、编号无效或有多余字段。请保留原始编号。")
            expected.remove(row[0])
            if row[1:] == ["", ""]:
                continue
            if not all(x in ("1", "2", "3", "4", "5") for x in row[1:]):
                raise ValueError(f"第 {n} 行请同时填写两个 1 到 5 的整数，或同时留空。")
            pairs.append((int(row[1]), int(row[2])))
    if expected:
        raise ValueError("编号不完整，请保留全部 30 行。")
    total = len(pairs)
    means = [sum(pair[i] for pair in pairs) / total for i in (0, 1)] if total else [None, None]
    status = "incomplete"
    if total == 30:
        status = "meets_both" if min(means) >= 3.5 else "below_threshold"
    return {
        "rated": total,
        "remaining": 30 - total,
        "identity_mean": round(means[0], 3) if total else None,
        "garment_mean": round(means[1], 3) if total else None,
        "status": status,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只读取匿名评分表，按列分别计算均值。")
    parser.add_argument("scores", type=Path)
    try:
        print(json.dumps(evaluate(parser.parse_args().scores), indent=2))
    except (OSError, ValueError, csv.Error) as exc:
        parser.error(str(exc))
