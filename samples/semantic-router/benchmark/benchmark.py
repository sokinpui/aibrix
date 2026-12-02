import argparse
import concurrent.futures
from dataclasses import asdict, dataclass
import http.client
import json
from pathlib import Path
import random
import statistics
import sys
import time
import urllib.parse


DOMAIN_PROFILES = [
    {
        "name": "math_thinking",
        "expected_model": "qwen3-8b",
        "lead": "Walk me through the step by step mathematical derivation and proof for the following analytical problem.",
        "filler_sentences": [
            "Consider a differentiable multivariable function defined over a compact manifold with smooth boundary conditions.",
            "Apply integration by parts and the fundamental theorem of calculus to simplify each intermediate integral term.",
            "Verify convergence bounds using Cauchy sequences, Taylor remainder estimates, and eigenvalue decomposition.",
            "Track all partial derivatives, Jacobian determinants, and boundary constraints carefully across each algebraic step.",
        ],
        "question_template": "Evaluate the step by step derivative and asymptotic bound for trial {idx} with parameter k={param}.",
    },
    {
        "name": "physics_thinking",
        "expected_model": "qwen3-8b",
        "lead": "Reason through the step by step equations of motion and conservation laws for the following physical system.",
        "filler_sentences": [
            "Formulate the Lagrangian density in generalized coordinates and derive the corresponding Euler-Lagrange equations.",
            "Account for coupled harmonic modes, damping coefficients, and boundary flux across the control volume.",
            "Express the Hamiltonian evolution using canonical commutation relations and dimensionless scaling variables.",
            "Validate dimensional consistency across momentum transfer, energy dissipation, and wave propagation terms.",
        ],
        "question_template": "Compute the step by step trajectory and steady-state energy for trial {idx} with coupling c={param}.",
    },
    {
        "name": "cs_thinking",
        "expected_model": "qwen3-8b",
        "lead": "Show your work step by step to analyze the time complexity, memory layout, and correctness invariant of this algorithm.",
        "filler_sentences": [
            "Maintain a balanced segment tree augmented with lazy propagation tags across concurrent range update queries.",
            "Prove the loop invariant holds at initialization, maintenance, and termination under worst-case adversarial inputs.",
            "Minimize cache misses by aligning contiguous node arrays to L1 cache line boundaries and avoiding pointer chasing.",
            "Compare amortized potential functions against strict worst-case bounds for dynamic array resizing and union-find.",
        ],
        "question_template": "Derive the step by step amortized bound and recurrence solution for trial {idx} with input n={param}.",
    },
    {
        "name": "business_strategy",
        "expected_model": "llama3-8b-instruct",
        "lead": "Analyze the corporate strategy, market entry economics, and competitive positioning for the following enterprise case.",
        "filler_sentences": [
            "Evaluate customer acquisition cost payback periods alongside net dollar retention across mid-market and enterprise segments.",
            "Assess supplier bargaining power, switching costs, and channel partner incentives in the regional distribution network.",
            "Balance capital allocation between organic product engineering, strategic M&A, and working capital efficiency.",
            "Monitor operating margin sensitivity under shifting customer churn, pricing tiers, and enterprise sales cycle length.",
        ],
        "question_template": "Recommend a market expansion and pricing roadmap for business scenario {idx} with target quarter q={param}.",
    },
    {
        "name": "economics_finance",
        "expected_model": "llama3-8b-instruct",
        "lead": "Provide an economic and financial market assessment of monetary policy transmission and credit liquidity conditions.",
        "filler_sentences": [
            "Examine yield curve steepening, real interest rate expectations, and sovereign debt refinancing schedules over five years.",
            "Measure pass-through effects from central bank policy rates to corporate bond spreads and household mortgage demand.",
            "Analyze fiscal multiplier magnitudes under constrained supply capacity, labor market tightness, and trade deficits.",
            "Compare currency hedging costs, cross-border capital flows, and inflation expectations across major trading blocs.",
        ],
        "question_template": "Assess the macroeconomic liquidity impact for policy case {idx} under rate shock r={param} bps.",
    },
    {
        "name": "legal_compliance",
        "expected_model": "llama3-8b-instruct",
        "lead": "Examine the statutory interpretation, contractual liability allocation, and regulatory compliance obligations in this matter.",
        "filler_sentences": [
            "Review indemnification clauses, limitation of liability caps, and force majeure carve-outs across master service agreements.",
            "Evaluate cross-border data transfer safeguards, statutory retention schedules, and breach notification timelines.",
            "Analyze precedent governing fiduciary duty, implied covenants of good faith, and material adverse change provisions.",
            "Document evidentiary standards, burden of proof thresholds, and administrative enforcement remedies under applicable statutes.",
        ],
        "question_template": "Outline the contractual risk and compliance obligations for legal case {idx} reference id={param}.",
    },
]


@dataclass
class RequestRecord:
    group: str
    request_seq: int
    prefix_id: str
    domain: str
    expected_model: str
    target_tokens: int
    status_code: int
    ttft_ms: float | None
    first_sse_ms: float | None
    e2e_ms: float
    chunk_count: int
    output_model: str
    x_mock_pod: str
    x_mock_prefix_hit_ratio: float | None
    x_mock_cached_tokens: int | None
    x_mock_uncached_tokens: int | None
    x_vsr_selected_decision: str
    x_vsr_selected_model: str
    x_vsr_routing_latency_ms: float | None
    x_vsr_selected_algorithm: str
    routing_strategy: str
    target_pod: str
    target_pod_ip: str
    request_id: str
    x_went_into_req_headers: str
    error: str = ""


def _build_text_to_word_budget(lead: str, sentences: list[str], word_budget: int, rng: random.Random) -> str:
    words = lead.split()
    pool = list(sentences)
    while len(words) < word_budget:
        sentence = pool[rng.randrange(len(pool))]
        words.extend(sentence.split())
    return " ".join(words[:word_budget])


def generate_dataset(
    output_path: Path,
    lengths: list[int],
    num_prefixes: int,
    samples_per_prefix: int,
    shared_ratio: float,
    seed: int,
    shuffle: bool,
) -> list[dict]:
    if not 0.1 <= shared_ratio <= 0.98:
        raise ValueError("shared_ratio must be between 0.1 and 0.98")
    if num_prefixes < 1:
        raise ValueError("num_prefixes must be >= 1")
    if samples_per_prefix < 1:
        raise ValueError("samples_per_prefix must be >= 1")

    rng = random.Random(seed)
    items: list[dict] = []

    for target_tokens in lengths:
        approx_words = max(int(target_tokens * 0.75), 32)
        shared_words = max(int(approx_words * shared_ratio), 24)
        suffix_words = max(approx_words - shared_words, 8)

        for p_idx in range(num_prefixes):
            profile = DOMAIN_PROFILES[p_idx % len(DOMAIN_PROFILES)]
            prefix_id = f"p{p_idx}_{profile['name']}_{target_tokens}"
            shared_prefix = _build_text_to_word_budget(
                profile["lead"],
                profile["filler_sentences"],
                shared_words,
                rng,
            )

            for s_idx in range(samples_per_prefix):
                question = profile["question_template"].format(
                    idx=s_idx + 1,
                    param=rng.randint(100, 9999),
                )
                suffix = _build_text_to_word_budget(
                    question,
                    profile["filler_sentences"],
                    suffix_words,
                    rng,
                )
                items.append(
                    {
                        "prefix_id": prefix_id,
                        "domain": profile["name"],
                        "expected_model": profile["expected_model"],
                        "target_tokens": target_tokens,
                        "turn_index": s_idx,
                        "prompt": f"{shared_prefix} {suffix}",
                    }
                )

    if shuffle:
        rng.shuffle(items)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")

    return items


def _parse_float(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value)
    except ValueError:
        return None


def _parse_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _open_connection(parsed: urllib.parse.ParseResult, timeout: float) -> http.client.HTTPConnection:
    host = parsed.hostname or "localhost"
    if parsed.scheme == "https":
        port = parsed.port or 443
        return http.client.HTTPSConnection(host, port, timeout=timeout)
    port = parsed.port or 80
    return http.client.HTTPConnection(host, port, timeout=timeout)


def execute_single_request(
    seq: int,
    item: dict,
    parsed_url: urllib.parse.ParseResult,
    request_path: str,
    group: str,
    api_key: str,
    model: str,
    routing_strategy: str | None,
    max_tokens: int,
    timeout: float,
) -> RequestRecord:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if routing_strategy:
        headers["routing-strategy"] = routing_strategy

    payload = json.dumps(
        {
            "model": model,
            "stream": True,
            "messages": [{"role": "user", "content": item["prompt"]}],
            "max_tokens": max_tokens,
        }
    ).encode("utf-8")

    conn = _open_connection(parsed_url, timeout)
    start = time.perf_counter()
    first_sse_ms: float | None = None
    ttft_ms: float | None = None
    chunk_count = 0
    output_model = ""
    status_code = 0

    try:
        conn.request("POST", request_path, body=payload, headers=headers)
        resp = conn.getresponse()
        status_code = resp.status

        if status_code != 200:
            err_body = resp.read().decode("utf-8", errors="replace")[:500]
            e2e_ms = (time.perf_counter() - start) * 1000.0
            return _build_record(
                group=group,
                seq=seq,
                item=item,
                resp=resp,
                status_code=status_code,
                ttft_ms=None,
                first_sse_ms=None,
                e2e_ms=e2e_ms,
                chunk_count=0,
                output_model="",
                error=err_body,
            )

        while True:
            raw_line = resp.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break

            now_ms = (time.perf_counter() - start) * 1000.0
            if first_sse_ms is None:
                first_sse_ms = now_ms

            try:
                event = json.loads(data_str)
            except json.JSONDecodeError:
                continue

            if not output_model and isinstance(event.get("model"), str):
                output_model = event["model"]

            choices = event.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            content = delta.get("content")
            if isinstance(content, str) and content != "":
                chunk_count += 1
                if ttft_ms is None:
                    ttft_ms = now_ms

        e2e_ms = (time.perf_counter() - start) * 1000.0
        return _build_record(
            group=group,
            seq=seq,
            item=item,
            resp=resp,
            status_code=status_code,
            ttft_ms=ttft_ms if ttft_ms is not None else first_sse_ms,
            first_sse_ms=first_sse_ms,
            e2e_ms=e2e_ms,
            chunk_count=chunk_count,
            output_model=output_model,
        )
    except Exception as exc:
        e2e_ms = (time.perf_counter() - start) * 1000.0
        return RequestRecord(
            group=group,
            request_seq=seq,
            prefix_id=item["prefix_id"],
            domain=item["domain"],
            expected_model=item["expected_model"],
            target_tokens=item["target_tokens"],
            status_code=status_code,
            ttft_ms=ttft_ms,
            first_sse_ms=first_sse_ms,
            e2e_ms=e2e_ms,
            chunk_count=chunk_count,
            output_model=output_model,
            x_mock_pod="",
            x_mock_prefix_hit_ratio=None,
            x_mock_cached_tokens=None,
            x_mock_uncached_tokens=None,
            x_vsr_selected_decision="",
            x_vsr_selected_model="",
            x_vsr_routing_latency_ms=None,
            x_vsr_selected_algorithm="",
            routing_strategy="",
            target_pod="",
            target_pod_ip="",
            request_id="",
            x_went_into_req_headers="",
            error=str(exc),
        )
    finally:
        conn.close()


def _build_record(
    *,
    group: str,
    seq: int,
    item: dict,
    resp: http.client.HTTPResponse,
    status_code: int,
    ttft_ms: float | None,
    first_sse_ms: float | None,
    e2e_ms: float,
    chunk_count: int,
    output_model: str,
    error: str = "",
) -> RequestRecord:
    return RequestRecord(
        group=group,
        request_seq=seq,
        prefix_id=item["prefix_id"],
        domain=item["domain"],
        expected_model=item["expected_model"],
        target_tokens=item["target_tokens"],
        status_code=status_code,
        ttft_ms=ttft_ms,
        first_sse_ms=first_sse_ms,
        e2e_ms=e2e_ms,
        chunk_count=chunk_count,
        output_model=output_model,
        x_mock_pod=resp.getheader("x-mock-pod") or "",
        x_mock_prefix_hit_ratio=_parse_float(resp.getheader("x-mock-prefix-hit-ratio")),
        x_mock_cached_tokens=_parse_int(resp.getheader("x-mock-cached-tokens")),
        x_mock_uncached_tokens=_parse_int(resp.getheader("x-mock-uncached-tokens")),
        x_vsr_selected_decision=resp.getheader("x-vsr-selected-decision") or "",
        x_vsr_selected_model=resp.getheader("x-vsr-selected-model") or "",
        x_vsr_routing_latency_ms=_parse_float(resp.getheader("x-vsr-routing-latency-ms")),
        x_vsr_selected_algorithm=resp.getheader("x-vsr-selected-algorithm") or "",
        routing_strategy=resp.getheader("routing-strategy") or "",
        target_pod=resp.getheader("target-pod") or "",
        target_pod_ip=resp.getheader("target-pod-ip") or "",
        request_id=resp.getheader("request-id") or "",
        x_went_into_req_headers=resp.getheader("x-went-into-req-headers") or "",
        error=error,
    )


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return sorted_vals[lo] + frac * (sorted_vals[hi] - sorted_vals[lo])


def run_benchmark(
    dataset_path: Path,
    output_path: Path,
    url: str,
    group: str,
    api_key: str,
    model: str,
    routing_strategy: str | None,
    concurrency: int,
    max_tokens: int,
    timeout: float,
) -> list[RequestRecord]:
    if not dataset_path.exists():
        raise FileNotFoundError(f"dataset not found: {dataset_path}")

    with dataset_path.open("r", encoding="utf-8") as f:
        items = [json.loads(line) for line in f if line.strip()]

    if not items:
        raise ValueError(f"dataset is empty: {dataset_path}")

    parsed = urllib.parse.urlparse(url)
    request_path = parsed.path or "/"
    if parsed.query:
        request_path = f"{request_path}?{parsed.query}"

    records: list[RequestRecord | None] = [None] * len(items)
    wall_start = time.perf_counter()

    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {
            executor.submit(
                execute_single_request,
                idx,
                item,
                parsed,
                request_path,
                group,
                api_key,
                model,
                routing_strategy,
                max_tokens,
                timeout,
            ): idx
            for idx, item in enumerate(items)
        }
        completed = 0
        for future in concurrent.futures.as_completed(futures):
            idx = futures[future]
            records[idx] = future.result()
            completed += 1
            if completed % max(1, len(items) // 10) == 0 or completed == len(items):
                print(f"[{group}] progress: {completed}/{len(items)}", file=sys.stderr)

    wall_s = time.perf_counter() - wall_start
    finalized = [r for r in records if r is not None]

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        for rec in finalized:
            f.write(json.dumps(asdict(rec), ensure_ascii=False) + "\n")

    _print_summary(group, finalized, wall_s)
    return finalized


def _print_summary(group: str, records: list[RequestRecord], wall_s: float) -> None:
    ok = [r for r in records if r.status_code == 200 and not r.error]
    failed = len(records) - len(ok)
    ttfts = sorted(r.ttft_ms for r in ok if r.ttft_ms is not None)
    e2es = sorted(r.e2e_ms for r in ok)
    hits = [r.x_mock_prefix_hit_ratio for r in ok if r.x_mock_prefix_hit_ratio is not None]
    vsr_lats = sorted(r.x_vsr_routing_latency_ms for r in ok if r.x_vsr_routing_latency_ms is not None)
    cached_sum = sum(r.x_mock_cached_tokens or 0 for r in ok)
    uncached_sum = sum(r.x_mock_uncached_tokens or 0 for r in ok)

    print(f"\n=== Summary: {group} ===")
    print(f"Requests: {len(records)} total | {len(ok)} ok | {failed} failed | {wall_s:.2f}s wall")
    if ttfts:
        print(
            f"TTFT (ms):   p50={_percentile(ttfts, 50):.2f}  p90={_percentile(ttfts, 90):.2f}  "
            f"p95={_percentile(ttfts, 95):.2f}  p99={_percentile(ttfts, 99):.2f}"
        )
    if e2es:
        print(
            f"E2E  (ms):   p50={_percentile(e2es, 50):.2f}  p90={_percentile(e2es, 90):.2f}  "
            f"p95={_percentile(e2es, 95):.2f}  p99={_percentile(e2es, 99):.2f}"
        )
    if vsr_lats:
        print(
            f"vSR  (ms):   mean={statistics.mean(vsr_lats):.2f}  p95={_percentile(vsr_lats, 95):.2f}"
        )
    if hits:
        total_toks = cached_sum + uncached_sum
        tok_hit = (cached_sum / total_toks) if total_toks else 0.0
        print(
            f"Prefix Hit:  mean_ratio={statistics.mean(hits):.4f}  "
            f"token_hit={tok_hit:.4f} ({cached_sum}/{total_toks} tokens cached)"
        )

    pod_counts: dict[str, int] = {}
    for r in ok:
        pod = r.x_mock_pod or r.target_pod or "unknown"
        pod_counts[pod] = pod_counts.get(pod, 0) + 1
    if pod_counts:
        dist = ", ".join(f"{k}={v}" for k, v in sorted(pod_counts.items()))
        print(f"Pod Dist:    {dist}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Semantic Router + AIBrix Phase 4 Benchmark Runner")
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="Generate shared-prefix multi-domain workload JSONL")
    gen.add_argument("--output", type=Path, default=Path("samples/semantic-router/benchmark/dataset.jsonl"))
    gen.add_argument("--lengths", type=str, default="1000,4000,8000", help="Comma-separated target prompt token sizes")
    gen.add_argument("--num-prefixes", type=int, default=6)
    gen.add_argument("--samples-per-prefix", type=int, default=6)
    gen.add_argument("--shared-ratio", type=float, default=0.90)
    gen.add_argument("--seed", type=int, default=42)
    gen.add_argument("--no-shuffle", action="store_true")

    run = sub.add_parser("run", help="Replay workload JSONL against Envoy Gateway SSE endpoint")
    run.add_argument("--dataset", type=Path, default=Path("samples/semantic-router/benchmark/dataset.jsonl"))
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--group", type=str, required=True)
    run.add_argument("--url", type=str, default="http://localhost:8080/v1/chat/completions")
    run.add_argument("--api-key", type=str, default="token-abc")
    run.add_argument("--model", type=str, default="vllm-sr/auto")
    run.add_argument("--routing-strategy", type=str, default=None)
    run.add_argument("--concurrency", type=int, default=4)
    run.add_argument("--max-tokens", type=int, default=50)
    run.add_argument("--timeout", type=float, default=120.0)

    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.command == "generate":
        lengths = [int(x.strip()) for x in args.lengths.split(",") if x.strip()]
        items = generate_dataset(
            output_path=args.output,
            lengths=lengths,
            num_prefixes=args.num_prefixes,
            samples_per_prefix=args.samples_per_prefix,
            shared_ratio=args.shared_ratio,
            seed=args.seed,
            shuffle=not args.no_shuffle,
        )
        print(f"Generated {len(items)} requests -> {args.output}")
        return 0

    if args.command == "run":
        run_benchmark(
            dataset_path=args.dataset,
            output_path=args.output,
            url=args.url,
            group=args.group,
            api_key=args.api_key,
            model=args.model,
            routing_strategy=args.routing_strategy,
            concurrency=args.concurrency,
            max_tokens=args.max_tokens,
            timeout=args.timeout,
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
