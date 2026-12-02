# Phase 4 Benchmark & Plotting Guide

## 1. Generate Shared-Prefix Workload

```bash
python3 samples/semantic-router/benchmark/benchmark.py generate \
  --output samples/semantic-router/benchmark/dataset.jsonl \
  --lengths 1000,4000,8000 \
  --num-prefixes 6 \
  --samples-per-prefix 6
```

## 2. Run Group A (PR #2120 Baseline)

Reset mock caches first so warmup state is clean:

```bash
kubectl apply -f samples/semantic-router/semantic-router-configmap.yaml
kubectl rollout restart deployment/semantic-router -n vllm-semantic-router-system
kubectl rollout restart deployment/qwen3-8b -n default
kubectl rollout restart deployment/llama3-8b-instruct -n default
kubectl rollout restart deployment/aibrix-gateway-plugins -n aibrix-system

kubectl rollout status deployment/semantic-router -n vllm-semantic-router-system --timeout=180s
kubectl rollout status deployment/qwen3-8b -n default --timeout=120s
kubectl rollout status deployment/llama3-8b-instruct -n default --timeout=120s
kubectl rollout status deployment/aibrix-gateway-plugins -n aibrix-system --timeout=120s
```

Run Group A without `routing-strategy`:

```bash
python3 samples/semantic-router/benchmark/benchmark.py run \
  --dataset samples/semantic-router/benchmark/dataset.jsonl \
  --output samples/semantic-router/benchmark/results_group_a.jsonl \
  --group group_a \
  --concurrency 4
```

## 3. Run Group B (Native Header + AIBrix `prefix-cache`)

Keep the exact same `semantic-router-configmap.yaml` for a fair comparison, and reset only the backend and AIBrix prefix-cache state before running Group B:

```bash
kubectl rollout restart deployment/qwen3-8b -n default
kubectl rollout restart deployment/llama3-8b-instruct -n default
kubectl rollout restart deployment/aibrix-gateway-plugins -n aibrix-system

kubectl rollout status deployment/qwen3-8b -n default --timeout=120s
kubectl rollout status deployment/llama3-8b-instruct -n default --timeout=120s
kubectl rollout status deployment/aibrix-gateway-plugins -n aibrix-system --timeout=120s
```

Run Group B with `--routing-strategy prefix-cache`:

```bash
python3 samples/semantic-router/benchmark/benchmark.py run \
  --dataset samples/semantic-router/benchmark/dataset.jsonl \
  --output samples/semantic-router/benchmark/results_group_b.jsonl \
  --group group_b \
  --routing-strategy prefix-cache \
  --concurrency 4
```

## 4. Plot Comparison Figures

```bash
pip install matplotlib
python3 samples/semantic-router/benchmark/plot_results.py \
  --group-a samples/semantic-router/benchmark/results_group_a.jsonl \
  --group-b samples/semantic-router/benchmark/results_group_b.jsonl \
  --output-dir samples/semantic-router/benchmark/figures
```

## 5. Go Microbenchmark (`rewriteBodyModel` & Header Extraction)

Compare top-level JSON `"model"` span patching (`rewriteBodyModel`) against full `map[string]any` unmarshal/marshal across `1K`–`640K` token payloads:

```bash
go test -run=^$ -bench='Benchmark(RewriteBodyModel|HandleRequestHeaders_SemanticExtraction)' \
  -benchmem -count=5 ./pkg/plugins/gateway/ | tee samples/semantic-router/benchmark/go_bench.txt

python3 samples/semantic-router/benchmark/plot_go_bench.py \
  --input samples/semantic-router/benchmark/go_bench.txt \
  --json-out samples/semantic-router/benchmark/go_bench.json \
  --output-dir samples/semantic-router/benchmark/figures
```
