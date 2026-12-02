# AIBrix Gateway Plugin - Semantic Router Integration Agent Guide

This document guides AI coding agents working on the native invocation chain integration between **vLLM Semantic Router (vSR)** and **AIBrix Gateway Plugin** in `pkg/plugins/gateway`.

---

## 1. Project & Architectural Context

- **Directory**: `pkg/plugins/gateway`
- **Role**: High-performance Envoy `ext_proc` (External Processor) gRPC server that makes model-aware and replica-level routing decisions for LLM workloads.
- **FYP Mission**: Implement a two-stage routing pipeline:
  1. **Stage 1 (Semantic Router)**: Analyzes semantic intent / domain (e.g., math, code, general) and injects decision headers (`x-vsr-selected-model`, `x-aibrix-target-model`, `x-aibrix-routing-intent`) into the Envoy filter chain without buffering/rewriting large bodies.
  2. **Stage 2 (AIBrix Gateway Plugin)**: Intercepts the semantic headers, overrides the target model dynamically, validates model readiness across available Kubernetes pods, and invokes replica-level algorithms (e.g., prefix cache aware, load balance) to pick the exact backend pod IP.

---

## 2. Invariants & Rules

1. **Header Protocol Precedence**:
   - `x-vsr-selected-model` (standard vSR output) or `x-aibrix-target-model` takes precedence over the `"model"` field declared in the JSON request body.
   - If the override header is empty, absent, or specifies an unroutable model (and fallback is configured), gracefully fallback to the request body's original model.
2. **Authoritative Routing Policy**:
   - Check `AuthoritativeRoutingPolicy` in model config profile (`configprofiles.ModelConfigProfiles`). If authoritative mode is enforced, client-supplied routing headers must be stripped or ignored as per existing gateway conventions.
3. **No Unnecessary JSON Re-serialization**:
   - Do not re-marshal nested chat messages or tools. Use top-level editing (`sjson`/`gjson`) if request body mutation is required.
4. **Preserve Streaming & Context**:
   - Never break SSE / chunked streaming.
   - Ensure `RoutingContext` holds all decision attributes for OTel tracing and Prometheus metric labeling.
5. **Fail-Safe & Observability**:
   - Any model override must emit relevant logs (`klog.V(4)`) with `request_id`, `original_model`, `selected_model`, and `intent`.
   - Record Prometheus metrics for semantic routing hit/miss and model redirection.

---

## 3. Key Anchors in `pkg/plugins/gateway`

- `types.go`: Define semantic header constants.
- `gateway_req_headers.go`: `HandleRequestHeaders` extracts headers from `extProcPb.ProcessingRequest_RequestHeaders` and populates `RoutingContext`.
- `gateway_req_body.go`: `HandleRequestBody` inspects `RoutingContext` for model overrides before calling `validateModelAvailability` and `selectTargetPod`.
- `gateway_rsp_headers.go`: `HandleResponseHeaders` exposes sanitized routing headers (`x-aibrix-effective-model`, `x-aibrix-routing-intent`) to downstream responses.
