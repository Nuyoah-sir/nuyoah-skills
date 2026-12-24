#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""计算维度分（G1/G2/S1 的定稿来源）：按《Coding Agent 人评表格作业标准 V2.1》（2026-10-22 更新版）§3.3 出数。

    原始分   = 通过权重 ÷ 总权重 × 4
    分档分   = 原始分向下取到最近的 0.5（不四舍五入）
    维度分   = 分档分 − 该维度 Baseline 出错条数 × 1（下限 0）

口径（1022 版 §3.1 / §3.3）：
- 只吃 rubrics-{X}.json 里已确认的 score，0/1 二值，不给部分分；
- weight 取 0.5 / 1，缺省按 1；Must have、Nice to have、Beyond expectations 均参与计算；
- 条目按各自的 dimension 字段归类，多选时逐维度各计一次；
- Baseline 条目（由 --baseline 指定的 baseline_rubrics.json 列出）不计入总权重与通过权重，
  判 0 的每条在其标注的每个维度上扣 1 分，扣到 0 为止；判 1 不扣；缺 score 列为待判定、不扣；
- 没标 dimension 的条目只登记不计分；没有 score 的条目列为未判定缺口，不按 0 计；
- 视觉审美允许经题目协调群说明后人工调整，本表只给公式值；
- 本结果是 **G1/G2/S1 的定稿依据**；G3 与总体印象分不在本表范围内。

用法（Windows 用 py 启动器）：
    py formula_dimension_scores.py rubrics-*.json [--baseline baseline_rubrics.json] [--out 维度分-公式.md] [--json 维度分-公式.json]

每个输入文件视为一个模型，模型名取文件名去掉 `rubrics-` 前缀与扩展名。
"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from math import floor
from pathlib import Path

DIMENSION_ORDER = ["指令遵循", "功能完整性", "视觉审美"]
STANDARD_WEIGHTS = {Fraction(1, 2), Fraction(1)}


def pick(item: dict, *names):
    """按名称取值，兼容大小写两种字段写法（score/Score、dimension/Dimension）。"""
    for name in names:
        if name in item:
            return item[name]
    lowered = {key.lower(): value for key, value in item.items()}
    for name in names:
        if name.lower() in lowered:
            return lowered[name.lower()]
    return None


def as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [str(value).strip()]


def is_pass(score) -> bool:
    if score is True:
        return True
    if isinstance(score, (int, float)):
        return score == 1
    if isinstance(score, str):
        return score.strip() in ("1", "true", "True", "通过")
    return False


def floor_to_half(value: Fraction) -> Fraction:
    return Fraction(floor(value * 2), 2)


def fmt(value) -> str:
    if value is None:
        return "—"
    number = float(value)
    return f"{number:.1f}" if number * 2 == int(number * 2) else f"{number:.2f}"


def parse_weight(raw, label, path: Path) -> Fraction:
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return Fraction(1)
    try:
        weight = Fraction(str(raw).strip())
    except (ValueError, ZeroDivisionError):
        raise SystemExit(f"{path}: 条目 {label} 的 weight={raw!r} 不是数字，请先修正 rubric")
    if weight <= 0:
        raise SystemExit(f"{path}: 条目 {label} 的 weight={raw!r} 必须大于 0")
    return weight


def model_name(path: Path) -> str:
    stem = path.stem
    prefix = "rubrics-"
    return stem[len(prefix):] if stem.startswith(prefix) else stem


def read_items(path: Path) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        for key in ("rubrics", "criterions", "criteria", "items", "data"):
            if isinstance(data.get(key), list):
                return data[key]
        raise SystemExit(f"{path}: 找不到 rubric 列表")
    if not isinstance(data, list):
        raise SystemExit(f"{path}: 顶层既不是列表也不是含 rubric 列表的对象")
    return data


def item_label(item: dict, index: int):
    return item.get("item_id") or item.get("id") or index


def read_baseline(path: Path) -> dict[str, list[str]]:
    """返回 {item_id: baseline 文件里标注的 dimension 列表}。条目可以是对象或纯字符串 id。"""
    entries = read_items(path)
    baseline: dict[str, list[str]] = {}
    for index, entry in enumerate(entries, 1):
        if isinstance(entry, str):
            item_id, dims = entry.strip(), []
        elif isinstance(entry, dict):
            item_id = str(entry.get("item_id") or entry.get("id") or "").strip()
            dims = as_list(pick(entry, "dimension", "Dimension"))
        else:
            item_id, dims = "", []
        if not item_id:
            raise SystemExit(f"{path}: 第 {index} 条缺 item_id，无法对到完整 rubrics")
        baseline[item_id] = dims
    return baseline


def sort_key(dimension: str):
    if dimension in DIMENSION_ORDER:
        return (0, DIMENSION_ORDER.index(dimension), dimension)
    return (1, 0, dimension)


def analyse(path: Path, baseline: dict[str, list[str]]) -> dict:
    items = read_items(path)
    per_dim: dict[str, dict] = {}
    no_dimension: list = []
    undecided: list = []
    pending_per_dim: dict[str, int] = {}
    nonstandard_weights: list = []
    baseline_errors: dict[str, list] = {}
    baseline_pending: list = []
    baseline_passed: list = []
    baseline_no_dimension: list = []
    seen_baseline: set[str] = set()

    def bucket(dimension: str) -> dict:
        return per_dim.setdefault(
            dimension, {"n": 0, "k": 0, "total_weight": Fraction(0), "pass_weight": Fraction(0)}
        )

    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        label = item_label(item, index)
        score = pick(item, "score", "Score")
        dimensions = as_list(pick(item, "dimension", "Dimension"))

        if str(label) in baseline:
            seen_baseline.add(str(label))
            dims = dimensions or baseline[str(label)]
            if score is None:
                baseline_pending.append(label)
            elif not dims:
                baseline_no_dimension.append(label)
            elif is_pass(score):
                baseline_passed.append(label)
            else:
                for dimension in dims:
                    baseline_errors.setdefault(dimension, []).append(label)
            continue

        weight = parse_weight(pick(item, "weight", "Weight"), label, path)
        if weight not in STANDARD_WEIGHTS:
            nonstandard_weights.append(f"{label}={fmt(weight)}")

        if score is None:
            # 未判定 ≠ 0 分：既不进分子也不进分母，只登记缺口
            undecided.append(label)
            for dimension in dimensions:
                pending_per_dim[dimension] = pending_per_dim.get(dimension, 0) + 1
            if not dimensions:
                no_dimension.append(label)
            continue

        if not dimensions:
            no_dimension.append(label)
            continue
        for dimension in dimensions:
            entry = bucket(dimension)
            entry["n"] += 1
            entry["total_weight"] += weight
            if is_pass(score):
                entry["k"] += 1
                entry["pass_weight"] += weight

    missing = sorted(set(baseline) - seen_baseline)
    if missing:
        raise SystemExit(
            f"{path}: baseline_rubrics.json 里的 item_id 在该文件中找不到：{', '.join(missing)}（先对账，不猜）"
        )

    rows = []
    for dimension in sorted(set(per_dim) | set(baseline_errors), key=sort_key):
        entry = per_dim.get(dimension)
        errors = baseline_errors.get(dimension, [])
        if entry and entry["total_weight"] > 0:
            raw = entry["pass_weight"] / entry["total_weight"] * 4
            banded = floor_to_half(raw)
            final = max(Fraction(0), banded - len(errors))
        else:
            raw = banded = final = None
        rows.append(
            {
                "dimension": dimension,
                "n": entry["n"] if entry else 0,
                "k": entry["k"] if entry else 0,
                "total_weight": float(entry["total_weight"]) if entry else 0.0,
                "pass_weight": float(entry["pass_weight"]) if entry else 0.0,
                "raw": float(raw) if raw is not None else None,
                "banded": float(banded) if banded is not None else None,
                "baseline_deduction": len(errors),
                "baseline_error_ids": errors,
                "score": float(final) if final is not None else None,
            }
        )
    return {
        "model": model_name(path),
        "path": str(path),
        "total": len(items),
        "rows": rows,
        "no_dimension": no_dimension,
        "undecided": undecided,
        "pending_per_dim": pending_per_dim,
        "nonstandard_weights": nonstandard_weights,
        "baseline_passed": baseline_passed,
        "baseline_pending": baseline_pending,
        "baseline_no_dimension": baseline_no_dimension,
    }


def render(results: list[dict], baseline_path: str | None) -> str:
    lines = [
        "# 维度分（公式）",
        "",
        "> **G1/G2/S1 的定稿依据**：由 `rubrics-{X}.json` 的 0/1 判定与 weight 直接算出，"
        "不参与 Rank、总体印象分与 G3。视觉审美允许经题目协调群说明后人工调整，本表只给公式值。",
        "",
        "口径：《Coding Agent 人评表格作业标准 V2.1》（2026-10-22 更新版）§3.3——"
        "`原始分 = 通过权重 ÷ 总权重 × 4`、`分档分 = 向下取到最近的 0.5`、"
        "`维度分 = 分档分 − Baseline 出错条数`（下限 0）；weight 缺省按 1；"
        "条目按 `dimension` 归类，多选逐维度各计一次；Baseline 不计入总权重与通过权重。",
        "",
        f"Baseline 清单：`{baseline_path}`" if baseline_path else "Baseline 清单：未提供（本表不做 Baseline 扣分）",
        "",
    ]

    for result in results:
        lines.append(f"## {result['model']}")
        lines.append("")
        if not result["rows"]:
            lines.append("- 该文件没有可计分的维度（条目未标 dimension 或无判定）。")
            lines.append("")
        else:
            lines.append("| 维度 | Rubrics（通过数 / 总数） | 通过权重 / 总权重 | 原始分 | 分档分 | Baseline 扣分 | 维度分 |")
            lines.append("| --- | --- | --- | --- | --- | --- | --- |")
            for row in result["rows"]:
                deduction = str(row["baseline_deduction"])
                if row["baseline_error_ids"]:
                    deduction += f"（{', '.join(str(x) for x in row['baseline_error_ids'])}）"
                raw = f"{row['raw']:.2f}" if row["raw"] is not None else "—"
                lines.append(
                    f"| {row['dimension']} | {row['k']} / {row['n']} | "
                    f"{fmt(row['pass_weight'])} / {fmt(row['total_weight'])} | {raw} | "
                    f"{fmt(row['banded'])} | {deduction} | {fmt(row['score'])} |"
                )
            lines.append("")
        if result["nonstandard_weights"]:
            lines.append(f"- weight 不在 0.5 / 1 内的条目（已按原值计算，需与质检、产品确认）：{', '.join(result['nonstandard_weights'])}")
        if result["no_dimension"]:
            lines.append(f"- 未标 dimension、不计分的条目：{', '.join(str(x) for x in result['no_dimension'])}")
        if result["undecided"]:
            lines.append(
                f"- 缺 score、未判定的条目（未计入通过权重与总权重）：{', '.join(str(x) for x in result['undecided'])}"
            )
        if result["pending_per_dim"]:
            detail = "、".join(f"{dim} {count} 条" for dim, count in sorted(result["pending_per_dim"].items()))
            lines.append(f"- 未判定条目的维度分布：{detail}")
        if baseline_path:
            lines.append(
                f"- Baseline 通过：{', '.join(str(x) for x in result['baseline_passed']) or '无'}"
            )
            if result["baseline_pending"]:
                lines.append(
                    f"- Baseline 缺 score、待判定（暂未扣分，维度分为暂定值）：{', '.join(str(x) for x in result['baseline_pending'])}"
                )
            if result["baseline_no_dimension"]:
                lines.append(
                    f"- Baseline 判 0 但未标 dimension、无法扣分：{', '.join(str(x) for x in result['baseline_no_dimension'])}"
                )
        lines.append("")

    if len(results) > 1:
        dimensions = sorted({row["dimension"] for result in results for row in result["rows"]}, key=sort_key)
        lines.append("## 横向对照（维度分）")
        lines.append("")
        lines.append("| 模型 | " + " | ".join(dimensions) + " |")
        lines.append("| --- | " + " | ".join("---" for _ in dimensions) + " |")
        for result in results:
            lookup = {row["dimension"]: row["score"] for row in result["rows"]}
            cells = [fmt(lookup.get(dim)) for dim in dimensions]
            lines.append(f"| {result['model']} | " + " | ".join(cells) + " |")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="计算维度分（G1/G2/S1 定稿来源）：1022 版 §3.3，通过权重/总权重×4，向下取 0.5，再扣 Baseline"
    )
    parser.add_argument("files", nargs="+", help="rubrics-{X}.json（每个文件一个模型）")
    parser.add_argument("--baseline", help="baseline_rubrics.json（列出 Baseline 条目的 item_id）")
    parser.add_argument("--out", help="写出 Markdown 表格")
    parser.add_argument("--json", help="写出机器可读结果")
    args = parser.parse_args()

    baseline = read_baseline(Path(args.baseline)) if args.baseline else {}
    results = [analyse(Path(name), baseline) for name in args.files]
    markdown = render(results, args.baseline)

    if args.out:
        Path(args.out).write_text(markdown, encoding="utf-8", newline="")
        print(f"wrote {args.out}")
    if args.json:
        Path(args.json).write_text(
            json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline=""
        )
        print(f"wrote {args.json}")
    if not args.out and not args.json:
        print(markdown)

    for result in results:
        summary = "、".join(f"{row['dimension']} {fmt(row['score'])}" for row in result["rows"]) or "无可计分维度"
        print(f"{result['model']}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
