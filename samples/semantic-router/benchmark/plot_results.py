import argparse
import json
from pathlib import Path
import statistics
import sys

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
except ImportError:
    print("matplotlib is required for plotting. Install it with: pip install matplotlib", file=sys.stderr)
    raise SystemExit(1)


COLOR_A = "#d95f02"
COLOR_B = "#1b9e77"


def load_ok_records(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"result file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return [r for r in rows if r.get("status_code") == 200 and not r.get("error")]


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    rank = (pct / 100.0) * (len(s) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (rank - lo) * (s[hi] - s[lo])


def _cdf_xy(values: list[float]) -> tuple[list[float], list[float]]:
    s = sorted(values)
    n = len(s)
    if n == 0:
        return [], []
    ys = [(i + 1) / n for i in range(n)]
    return s, ys


def plot_ttft_cdf(
    records_a: list[dict],
    records_b: list[dict],
    label_a: str,
    label_b: str,
    out_path: Path,
) -> None:
    ttft_a = [r["ttft_ms"] for r in records_a if r.get("ttft_ms") is not None]
    ttft_b = [r["ttft_ms"] for r in records_b if r.get("ttft_ms") is not None]

    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    xa, ya = _cdf_xy(ttft_a)
    xb, yb = _cdf_xy(ttft_b)

    if xa:
        ax.plot(xa, ya, label=f"{label_a} (p50={percentile(ttft_a, 50):.1f}ms, p95={percentile(ttft_a, 95):.1f}ms)", color=COLOR_A, linewidth=2.2)
    if xb:
        ax.plot(xb, yb, label=f"{label_b} (p50={percentile(ttft_b, 50):.1f}ms, p95={percentile(ttft_b, 95):.1f}ms)", color=COLOR_B, linewidth=2.2)

    ax.set_title("Time To First Token (TTFT) CDF", fontsize=13, fontweight="bold")
    ax.set_xlabel("TTFT (ms)")
    ax.set_ylabel("Cumulative Probability")
    ax.set_ylim(0, 1.02)
    ax.grid(True, linestyle="--", alpha=0.35)
    ax.legend(loc="lower right", fontsize=9)
    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_ttft_by_length(
    records_a: list[dict],
    records_b: list[dict],
    label_a: str,
    label_b: str,
    out_path: Path,
) -> None:
    lengths = sorted({r["target_tokens"] for r in records_a + records_b if r.get("target_tokens") is not None})
    if not lengths:
        return

    p50_a, p95_a, p50_b, p95_b = [], [], [], []
    for length in lengths:
        va = [r["ttft_ms"] for r in records_a if r.get("target_tokens") == length and r.get("ttft_ms") is not None]
        vb = [r["ttft_ms"] for r in records_b if r.get("target_tokens") == length and r.get("ttft_ms") is not None]
        p50_a.append(percentile(va, 50))
        p95_a.append(percentile(va, 95))
        p50_b.append(percentile(vb, 50))
        p95_b.append(percentile(vb, 95))

    x = list(range(len(lengths)))
    w = 0.36

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.5), sharey=False)
    for ax, vals_a, vals_b, title in [
        (ax1, p50_a, p50_b, "P50 TTFT by Prompt Length"),
        (ax2, p95_a, p95_b, "P95 TTFT by Prompt Length"),
    ]:
        bars_a = ax.bar([i - w / 2 for i in x], vals_a, width=w, label=label_a, color=COLOR_A, alpha=0.9)
        bars_b = ax.bar([i + w / 2 for i in x], vals_b, width=w, label=label_b, color=COLOR_B, alpha=0.9)
        ax.set_title(title, fontsize=11, fontweight="bold")
        ax.set_xticks(x)
        ax.set_xticklabels([f"{l} tok" for l in lengths])
        ax.set_ylabel("TTFT (ms)")
        ax.grid(True, axis="y", linestyle="--", alpha=0.35)
        ax.bar_label(bars_a, fmt="%.0f", padding=2, fontsize=8)
        ax.bar_label(bars_b, fmt="%.0f", padding=2, fontsize=8)
        ax.legend(fontsize=8.5)

    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_prefix_cache_hit_rate(
    records_a: list[dict],
    records_b: list[dict],
    label_a: str,
    label_b: str,
    out_path: Path,
) -> None:
    lengths = sorted({r["target_tokens"] for r in records_a + records_b if r.get("target_tokens") is not None})
    if not lengths:
        return

    req_hit_a, req_hit_b, tok_hit_a, tok_hit_b = [], [], [], []
    for length in lengths:
        ra = [r for r in records_a if r.get("target_tokens") == length]
        rb = [r for r in records_b if r.get("target_tokens") == length]
        ha = [r["x_mock_prefix_hit_ratio"] * 100.0 for r in ra if r.get("x_mock_prefix_hit_ratio") is not None]
        hb = [r["x_mock_prefix_hit_ratio"] * 100.0 for r in rb if r.get("x_mock_prefix_hit_ratio") is not None]
        req_hit_a.append(statistics.mean(ha) if ha else 0.0)
        req_hit_b.append(statistics.mean(hb) if hb else 0.0)

        ca = sum(r.get("x_mock_cached_tokens") or 0 for r in ra)
        ta = ca + sum(r.get("x_mock_uncached_tokens") or 0 for r in ra)
        cb = sum(r.get("x_mock_cached_tokens") or 0 for r in rb)
        tb = cb + sum(r.get("x_mock_uncached_tokens") or 0 for r in rb)
        tok_hit_a.append((ca / ta) * 100.0 if ta else 0.0)
        tok_hit_b.append((cb / tb) * 100.0 if tb else 0.0)

    x = list(range(len(lengths)))
    w = 0.36

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(11, 4.5), sharey=True)
    for ax, vals_a, vals_b, title in [
        (ax1, req_hit_a, req_hit_b, "Mean Prefix-Cache Hit Ratio (%)"),
        (ax2, tok_hit_a, tok_hit_b, "Cached Input Token Ratio (%)"),
    ]:
        bars_a = ax.bar([i - w / 2 for i in x], vals_a, width=w, label=label_a, color=COLOR_A, alpha=0.9)
        bars_b = ax.bar([i + w / 2 for i in x], vals_b, width=w, label=label_b, color=COLOR_B, alpha=0.9)
        ax.set_title(title, fontsize=11, fontweight="bold")
        ax.set_xticks(x)
        ax.set_xticklabels([f"{l} tok" for l in lengths])
        ax.set_ylim(0, 112)
        ax.set_ylabel("Hit Rate (%)")
        ax.grid(True, axis="y", linestyle="--", alpha=0.35)
        ax.bar_label(bars_a, fmt="%.1f%%", padding=2, fontsize=8)
        ax.bar_label(bars_b, fmt="%.1f%%", padding=2, fontsize=8)
        ax.legend(fontsize=8.5)

    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def plot_overhead_and_pod_affinity(
    records_a: list[dict],
    records_b: list[dict],
    label_a: str,
    label_b: str,
    out_path: Path,
) -> None:
    lengths = sorted({r["target_tokens"] for r in records_a + records_b if r.get("target_tokens") is not None})
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12, 4.6))

    if lengths:
        vsr_a, vsr_b = [], []
        for length in lengths:
            la = [r["x_vsr_routing_latency_ms"] for r in records_a if r.get("target_tokens") == length and r.get("x_vsr_routing_latency_ms") is not None]
            lb = [r["x_vsr_routing_latency_ms"] for r in records_b if r.get("target_tokens") == length and r.get("x_vsr_routing_latency_ms") is not None]
            vsr_a.append(statistics.mean(la) if la else 0.0)
            vsr_b.append(statistics.mean(lb) if lb else 0.0)

        x = list(range(len(lengths)))
        w = 0.36
        ba = ax1.bar([i - w / 2 for i in x], vsr_a, width=w, label=label_a, color=COLOR_A, alpha=0.9)
        bb = ax1.bar([i + w / 2 for i in x], vsr_b, width=w, label=label_b, color=COLOR_B, alpha=0.9)
        ax1.set_xticks(x)
        ax1.set_xticklabels([f"{l} tok" for l in lengths])
        ax1.bar_label(ba, fmt="%.1f", padding=2, fontsize=8)
        ax1.bar_label(bb, fmt="%.1f", padding=2, fontsize=8)
        ax1.legend(fontsize=8.5)
    ax1.set_title("Mean vSR Filter Routing Latency (ms)", fontsize=11, fontweight="bold")
    ax1.set_ylabel("Latency (ms)")
    ax1.grid(True, axis="y", linestyle="--", alpha=0.35)

    def dominant_pod_share(records: list[dict]) -> float:
        by_prefix: dict[str, dict[str, int]] = {}
        for r in records:
            pid = r.get("prefix_id") or "unknown"
            pod = r.get("x_mock_pod") or r.get("target_pod") or "unknown"
            counts = by_prefix.setdefault(pid, {})
            counts[pod] = counts.get(pod, 0) + 1
        if not by_prefix:
            return 0.0
        shares = [max(c.values()) / sum(c.values()) * 100.0 for c in by_prefix.values()]
        return statistics.mean(shares)

    share_a = dominant_pod_share(records_a)
    share_b = dominant_pod_share(records_b)
    bars = ax2.bar([label_a, label_b], [share_a, share_b], color=[COLOR_A, COLOR_B], width=0.45, alpha=0.9)
    ax2.set_title("Per-Prefix Dominant Pod Stickiness (%)", fontsize=11, fontweight="bold")
    ax2.set_ylabel("Requests Routed to Primary Pod (%)")
    ax2.set_ylim(0, 115)
    ax2.grid(True, axis="y", linestyle="--", alpha=0.35)
    ax2.bar_label(bars, fmt="%.1f%%", padding=3, fontsize=9)

    fig.tight_layout()
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Plot Phase 4 Group A vs Group B Benchmark Results")
    parser.add_argument("--group-a", type=Path, required=True, help="JSONL output from Group A")
    parser.add_argument("--group-b", type=Path, required=True, help="JSONL output from Group B")
    parser.add_argument("--label-a", type=str, default="Group A (PR #2120 Baseline)")
    parser.add_argument("--label-b", type=str, default="Group B (Native Chain + Prefix-Cache)")
    parser.add_argument("--output-dir", type=Path, default=Path("samples/semantic-router/benchmark/figures"))
    parser.add_argument("--format", type=str, choices=["png", "pdf", "svg"], default="png")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    records_a = load_ok_records(args.group_a)
    records_b = load_ok_records(args.group_b)
    if not records_a or not records_b:
        raise ValueError("both Group A and Group B must contain at least one HTTP 200 record")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    ext = args.format

    outputs = [
        ("ttft_cdf", plot_ttft_cdf),
        ("ttft_by_length", plot_ttft_by_length),
        ("prefix_cache_hit_rate", plot_prefix_cache_hit_rate),
        ("overhead_and_pod_affinity", plot_overhead_and_pod_affinity),
    ]
    for stem, fn in outputs:
        out_path = args.output_dir / f"{stem}.{ext}"
        fn(records_a, records_b, args.label_a, args.label_b, out_path)
        print(f"Saved {out_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
