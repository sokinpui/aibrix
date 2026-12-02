import argparse
import json
from pathlib import Path
import re
import statistics
import sys

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    print("matplotlib is required for plotting. Install it with: pip install matplotlib", file=sys.stderr)
    raise SystemExit(1)


BENCH_RE = re.compile(
    r"^(?P<name>Benchmark\S+?)(?:-\d+)?\s+"
    r"(?P<iters>\d+)\s+"
    r"(?P<ns_per_op>[\d.]+)\s+ns/op"
    r"(?:\s+(?P<mb_per_s>[\d.]+)\s+MB/s)?"
    r"(?:\s+(?P<b_per_op>\d+)\s+B/op)?"
    r"(?:\s+(?P<allocs_per_op>\d+)\s+allocs/op)?"
)

METHOD_ORDER = ["stdlib_map_any", "sonic_map_any", "pr_top_level_patch"]
METHOD_META = {
    "stdlib_map_any": {"label": "encoding/json (map[string]any)", "color": "#d95f02"},
    "sonic_map_any": {"label": "sonic (map[string]any)", "color": "#7570b3"},
    "pr_top_level_patch": {"label": "PR rewriteBodyModel (top-level patch)", "color": "#1b9e77"},
}


def parse_go_benchmark(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"benchmark file not found: {path}")

    samples: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for raw in f:
            match = BENCH_RE.match(raw.strip())
            if not match:
                continue
            samples.append(
                {
                    "name": match.group("name"),
                    "iters": int(match.group("iters")),
                    "ns_per_op": float(match.group("ns_per_op")),
                    "mb_per_s": float(match.group("mb_per_s")) if match.group("mb_per_s") else None,
                    "b_per_op": int(match.group("b_per_op")) if match.group("b_per_op") else None,
                    "allocs_per_op": int(match.group("allocs_per_op")) if match.group("allocs_per_op") else None,
                }
            )
    return samples


def aggregate_rewrite_benchmarks(samples: list[dict]) -> dict[int, dict[str, dict]]:
    grouped: dict[tuple[int, str], list[dict]] = {}
    for row in samples:
        parts = row["name"].split("/")
        if len(parts) != 3 or parts[0] != "BenchmarkRewriteBodyModel":
            continue
        size_token = parts[1]
        method = parts[2]
        if not size_token.endswith("K_tokens"):
            continue
        size_k = int(size_token.removesuffix("K_tokens"))
        grouped.setdefault((size_k, method), []).append(row)

    summary: dict[int, dict[str, dict]] = {}
    for (size_k, method), rows in grouped.items():
        ns_vals = [r["ns_per_op"] for r in rows]
        b_vals = [r["b_per_op"] for r in rows if r["b_per_op"] is not None]
        alloc_vals = [r["allocs_per_op"] for r in rows if r["allocs_per_op"] is not None]
        summary.setdefault(size_k, {})[method] = {
            "runs": len(rows),
            "ns_median": statistics.median(ns_vals),
            "ns_min": min(ns_vals),
            "ns_max": max(ns_vals),
            "b_median": statistics.median(b_vals) if b_vals else 0.0,
            "allocs_median": statistics.median(alloc_vals) if alloc_vals else 0.0,
        }
    return summary


def _format_latency_label(us: float) -> str:
    if us >= 1000.0:
        ms = us / 1000.0
        return f"{ms:.1f}ms" if ms < 100.0 else f"{ms:.0f}ms"
    return f"{us:.0f}µs"


def _format_bytes_label(kb: float) -> str:
    if kb >= 1024.0:
        mb = kb / 1024.0
        return f"{mb:.1f}MB" if mb < 100.0 else f"{mb:.0f}MB"
    return f"{kb:.0f}KB"


def _format_allocs_label(allocs: float) -> str:
    if allocs >= 1000.0:
        return f"{allocs / 1000.0:.1f}k"
    return f"{allocs:.0f}"


def _should_use_log(values: list[float], scale_mode: str) -> bool:
    if scale_mode == "log":
        return True
    if scale_mode == "linear":
        return False
    positives = [v for v in values if v > 0]
    if len(positives) < 2:
        return False
    return (max(positives) / min(positives)) >= 25.0


def print_summary_table(summary: dict[int, dict[str, dict]]) -> None:
    print("\n=== Go RewriteBodyModel Benchmark Summary (Medians) ===")
    for size_k in sorted(summary):
        methods = summary[size_k]
        pr_ns = methods.get("pr_top_level_patch", {}).get("ns_median")
        print(f"\n[{size_k}K tokens]")
        for method in METHOD_ORDER:
            if method not in methods:
                continue
            m = methods[method]
            speedup = (m["ns_median"] / pr_ns) if pr_ns and method != "pr_top_level_patch" else 1.0
            suffix = f" ({speedup:.2f}x slower than PR)" if method != "pr_top_level_patch" and pr_ns else ""
            print(
                f"  {method:22s}: {_format_latency_label(m['ns_median']/1000.0):>8s}/op | "
                f"{_format_bytes_label(m['b_median']/1024.0):>8s}/op | {m['allocs_median']:6.0f} allocs/op{suffix}"
            )


def plot_latency_comparison(summary: dict[int, dict[str, dict]], out_path: Path, scale_mode: str) -> None:
    sizes = sorted(summary)
    methods = [m for m in METHOD_ORDER if any(m in summary[s] for s in sizes)]
    if not sizes or not methods:
        return

    x = list(range(len(sizes)))
    width = 0.25 if len(methods) == 3 else 0.35
    all_vals: list[float] = []
    max_y = 0.0
    min_y = float("inf")

    fig, ax = plt.subplots(figsize=(12.5, 5.6))
    offsets = [(idx - (len(methods) - 1) / 2.0) * width for idx in range(len(methods))]

    for offset, method in zip(offsets, methods):
        medians_us = [summary[s][method]["ns_median"] / 1000.0 if method in summary[s] else 0.0 for s in sizes]
        err_low = [
            (summary[s][method]["ns_median"] - summary[s][method]["ns_min"]) / 1000.0 if method in summary[s] else 0.0
            for s in sizes
        ]
        err_high = [
            (summary[s][method]["ns_max"] - summary[s][method]["ns_median"]) / 1000.0 if method in summary[s] else 0.0
            for s in sizes
        ]
        for m_val, lo_val, hi_val in zip(medians_us, err_low, err_high):
            if m_val > 0:
                all_vals.append(m_val)
                min_y = min(min_y, max(m_val - lo_val, 0.1))
            max_y = max(max_y, m_val + hi_val)

        meta = METHOD_META.get(method, {"label": method, "color": "#555555"})
        bars = ax.bar(
            [i + offset for i in x],
            medians_us,
            width=width,
            yerr=[err_low, err_high],
            capsize=3,
            label=meta["label"],
            color=meta["color"],
            alpha=0.9,
        )
        labels = [_format_latency_label(v) for v in medians_us]
        ax.bar_label(bars, labels=labels, padding=3, fontsize=7)

    use_log = _should_use_log(all_vals, scale_mode)
    if use_log and max_y > 0:
        ax.set_yscale("log")
        ax.set_ylim(max(min_y * 0.5, 0.5), max_y * 2.5)
    elif max_y > 0:
        ax.set_ylim(0, max_y * 1.15)

    ax.set_title(
        "Model Field Rewrite Latency Across Prompt Sizes (Go Microbenchmark)",
        fontsize=12,
        fontweight="bold",
        pad=30,
    )
    ax.set_xticks(x)
    ax.set_xticklabels([f"{s}K tokens" for s in sizes])
    ylabel_scale = "log scale, " if use_log else ""
    ax.set_ylabel(f"Latency (us/op, {ylabel_scale}lower is better)")
    ax.grid(True, axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=len(methods), fontsize=8.5, frameon=True)
    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def _plot_memory_metric(
    summary: dict[int, dict[str, dict]],
    metric_key: str,
    scale: float,
    title: str,
    ylabel: str,
    out_path: Path,
    formatter,
    scale_mode: str,
) -> None:
    sizes = sorted(summary)
    methods = [m for m in METHOD_ORDER if any(m in summary[s] for s in sizes)]
    if not sizes or not methods:
        return

    x = list(range(len(sizes)))
    width = 0.25 if len(methods) == 3 else 0.35
    offsets = [(idx - (len(methods) - 1) / 2.0) * width for idx in range(len(methods))]
    all_vals: list[float] = []
    max_y = 0.0
    min_y = float("inf")

    fig, ax = plt.subplots(figsize=(12.5, 5.6))

    for offset, method in zip(offsets, methods):
        vals = [summary[s][method][metric_key] / scale if method in summary[s] else 0.0 for s in sizes]
        if vals:
            max_y = max(max_y, max(vals))
            positives = [v for v in vals if v > 0]
            if positives:
                all_vals.extend(positives)
                min_y = min(min_y, min(positives))
        meta = METHOD_META.get(method, {"label": method, "color": "#555555"})
        bars = ax.bar([i + offset for i in x], vals, width=width, label=meta["label"], color=meta["color"], alpha=0.9)
        ax.bar_label(bars, labels=[formatter(v) for v in vals], padding=3, fontsize=7)

    use_log = _should_use_log(all_vals, scale_mode)
    if use_log and max_y > 0:
        ax.set_yscale("log")
        ax.set_ylim(max(min_y * 0.5, 0.5), max_y * 2.5)
    elif max_y > 0:
        ax.set_ylim(0, max_y * 1.15)

    ax.set_title(title, fontsize=12, fontweight="bold", pad=30)
    ax.set_xticks(x)
    ax.set_xticklabels([f"{s}K tokens" for s in sizes])
    ylabel_scale = "log scale, " if use_log else ""
    ax.set_ylabel(f"{ylabel} ({ylabel_scale}lower is better)")
    ax.grid(True, axis="y", linestyle="--", alpha=0.35)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, 1.01), ncol=len(methods), fontsize=8.5, frameon=True)

    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_memory_bytes_comparison(summary: dict[int, dict[str, dict]], out_path: Path, scale_mode: str) -> None:
    _plot_memory_metric(
        summary,
        metric_key="b_median",
        scale=1024.0,
        title="Memory Allocated per Rewrite (KB/op)",
        ylabel="KB / op",
        out_path=out_path,
        formatter=_format_bytes_label,
        scale_mode=scale_mode,
    )


def plot_memory_allocs_comparison(summary: dict[int, dict[str, dict]], out_path: Path, scale_mode: str) -> None:
    _plot_memory_metric(
        summary,
        metric_key="allocs_median",
        scale=1.0,
        title="Heap Allocations per Rewrite (allocs/op)",
        ylabel="allocs / op",
        out_path=out_path,
        formatter=_format_allocs_label,
        scale_mode=scale_mode,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Parse Go benchmark output, optionally save JSON, and plot charts")
    parser.add_argument("--input", type=Path, required=True, help="Raw output file from `go test -bench -benchmem`")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional path to save parsed JSON summary")
    parser.add_argument("--output-dir", type=Path, default=Path("samples/semantic-router/benchmark/figures"))
    parser.add_argument("--format", type=str, choices=["png", "pdf", "svg"], default="png")
    parser.add_argument("--scale", type=str, choices=["auto", "linear", "log"], default="auto")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    samples = parse_go_benchmark(args.input)
    if not samples:
        raise ValueError(f"no Go benchmark lines found in {args.input}")

    summary = aggregate_rewrite_benchmarks(samples)
    if not summary:
        raise ValueError("no BenchmarkRewriteBodyModel entries found in input")

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"raw_samples": samples, "rewrite_summary": summary}
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"Saved JSON -> {args.json_out}")

    print_summary_table(summary)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    lat_path = args.output_dir / f"rewrite_latency_comparison.{args.format}"
    mem_bytes_path = args.output_dir / f"rewrite_memory_bytes_comparison.{args.format}"
    mem_allocs_path = args.output_dir / f"rewrite_memory_allocs_comparison.{args.format}"
    plot_latency_comparison(summary, lat_path, args.scale)
    plot_memory_bytes_comparison(summary, mem_bytes_path, args.scale)
    plot_memory_allocs_comparison(summary, mem_allocs_path, args.scale)
    print(f"Saved {lat_path}")
    print(f"Saved {mem_bytes_path}")
    print(f"Saved {mem_allocs_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
