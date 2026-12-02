# Developer Guide: Semantic Router Integration in `pkg/plugins/gateway`

This document details the exact modifications and verification steps needed inside `pkg/plugins/gateway` for Phase 2 of your Final Year Project (FYP).

---

## Step 1: Define Protocol Headers in `types.go`

Add the semantic routing header definitions in `types.go`:

```go
// Semantic Router Headers
HeaderVSRSelectedModel  = "x-vsr-selected-model"
HeaderAIBrixTargetModel = "x-aibrix-target-model"
HeaderAIBrixRoutingIntent = "x-aibrix-routing-intent"
HeaderEffectiveModel    = "x-aibrix-effective-model"
```

---

## Step 2: Intercept Headers in `gateway_req_headers.go`

In `HandleRequestHeaders()`:

1. Scan incoming headers for `HeaderVSRSelectedModel`, `HeaderAIBrixTargetModel`, and `HeaderAIBrixRoutingIntent`.
2. Normalize and trim values.
3. Store them in `routingCtx.ReqHeaders` (or dedicated fields on `RoutingContext` in `pkg/types`).

Example hook in `HandleRequestHeaders`:

```go
case HeaderVSRSelectedModel, HeaderAIBrixTargetModel:
    reqHeaders[HeaderAIBrixTargetModel] = strings.TrimSpace(string(n.RawValue))
case HeaderAIBrixRoutingIntent:
    reqHeaders[HeaderAIBrixRoutingIntent] = strings.TrimSpace(string(n.RawValue))
```

---

## Step 3: Implement Model Override in `gateway_req_body.go`

In `HandleRequestBody()`:

1. Parse the request body as usual to obtain `model, message, prefixText, stream, errRes`.
2. Check if a semantic override model is present in `routingCtx.ReqHeaders[HeaderAIBrixTargetModel]`:
   - If present: check if `s.cache.HasModel(overrideModel)` is true.
   - If model is available: set `model = overrideModel` and update `routingCtx.Model = overrideModel`.
   - If model is not found in cache: log a warning and fall back to the original body model (or reject with 404 if configured strictly).
3. Ensure `validateModelAvailability(requestID, model)` validates the effective target model.
4. Pass the effective model to `s.selectTargetPod`.

---

## Step 4: Expose Diagnostics in `gateway_rsp_headers.go`

In `HandleResponseHeaders()`:

- If a semantic override occurred, optionally append diagnostic response headers:
  ```go
  if routerCtx != nil && routerCtx.Model != "" {
      headers = buildEnvoyProxyHeaders(headers, HeaderEffectiveModel, routerCtx.Model)
  }
  ```

---

## Step 5: Unit Testing & Verification

Write focused test cases in `gateway_req_body_test.go` and `gateway_req_headers_test.go`:

1. **TestSemanticHeader_Extraction**:
   - Feed an ext_proc `RequestHeaders` request with `x-vsr-selected-model: qwen-math`.
   - Assert `routingCtx.ReqHeaders[HeaderAIBrixTargetModel] == "qwen-math"`.
2. **TestSemanticHeader_ModelOverrideSuccess**:
   - Request body specifies `"model": "general-router"`.
   - Header specifies `x-vsr-selected-model: qwen-math`.
   - Cache contains pods for `qwen-math`.
   - Assert request routes to a `qwen-math` pod with prefix-cache or least-request algorithm.
3. **TestSemanticHeader_FallbackOnUnknownModel**:
   - Header specifies non-existent model `ghost-model`.
   - Verify fallback to body model `general-router` without crashing.

Run tests:

```bash
go test -v -run "TestSemanticHeader" ./...
```

---

Our naive plan(? I don't know if this is true or not, but hope this is in the correct direction)

````
这份 **Implementation Plan（实施计划）** 专为你选定的路线量身定制：**基于 Envoy Invocation Chain 的“语义决策 + 缓存/负载联合调度”数据面原生集成**。

整个计划分为 **5 个阶段**，步步为营，兼顾开源代码贡献与你的 FYP（毕设）论文产出。

---

### Phase 1：环境搭设与代码锚点定位（Week 1 - 2）

**目标**：在本地或开发集群把 PR #2120 的 Baseline 跑起来，并定位 AIBrix 的核心修改代码点。

1. **复现 PR #2120 Baseline（作为你毕设的对照组）**：
   - 按照 `samples/semantic-router/README.md` 的步骤，在本地测试集群（Kind 或 Minikube）部署：
     - Envoy Gateway (`aibrix-eg`)
     - `semantic-router`
     - 两个 mock/轻量后端模型 Pod（如果本地无多卡 GPU，可用 Mock Server 或小尺寸 CPU 模型如 TinyLlama 替代）
   - 用 `curl` 验证数学题打向 Qwen、闲聊打向 Llama。记录此时的基线链路。
2. **勘探 AIBrix 源码锚点（Source Code Anchoring）**：
   - 在你的 Mac Studio 终端打开 AIBrix 源码：
     ```bash
     cd ~/projects/fyp/aibrix/main
     ```
   - 重点精读两个核心文件：
     - `pkg/plugins/gateway/gateway_req_headers.go`：这是 AIBrix 处理 Envoy `ext_proc` 请求头的入口。
     - `pkg/plugins/gateway/gateway_req_body.go`：观察它目前是在哪里反序列化 JSON 并读取 `"model"` 字段的，以及它如何调用 `selectTargetPod`。
     - `pkg/plugins/gateway/algorithms/prefix_cache.go`：观察 AIBrix 调度器挑选 Pod 的输入参数（模型名称、Prompt、缓存索引）。

---

### Phase 2：AIBrix 原生语义感知代码开发（Week 3 - 4）

**目标**：在 AIBrix 中写代码，让它能“读懂”语义路由器传过来的 Header，并联动调度算法。

1. **定义通信 Header 规范（Protocol Contract）**：
   - 约定标准 Header，例如：
     - `x-aibrix-target-model` 或 Semantic Router 官方的 `x-vsr-selected-model`（表示逻辑目标模型名）
     - （可选扩展）`x-aibrix-routing-intent`（表示识别出的分类意图，如 `math`, `code`, `chat`，用于可观测性 metrics）。
2. **在 AIBrix 中实现逻辑接管**：
   - **在 `gateway_req_headers.go` 或请求生命周期中**：
     - 新增逻辑：提取上述特定的 Header。
     - 如果检测到该 Header，将其注入到当前请求的上下文（`RequestContext`）中，设置 `OverrideTargetModel`。
   - **在 `gateway_req_body.go` / `selectTargetPod` 中**：
     - 拦截原本从 JSON Body 硬解析出的 Model 名字。
     - 优先采用 `OverrideTargetModel`（即 Semantic Router 的裁决结果）。
     - 将该模型名称传给后续的 AIBrix 路由算法（如 `prefix_cache_aware`）。
3. **单元测试编写**：
   - 在 `pkg/plugins/gateway/` 下编写对应的 Go 单元测试（`_test.go`）：
     - Case 1：普通请求（无语义 Header），走原默认流程；
     - Case 2：带语义 Header 请求，验证模型被成功覆盖，且正确挑选了对应模型的 Pod；
     - Case 3：容错测试（Header 传了不存在的模型名时的 fallback 策略）。

---

### Phase 3：调用链（Invocation Chain）串接与轻量化改造（Week 5 - 6）

**目标**：打通 Envoy 流水线，消除全量 Body 重写带来的性能瓶颈。

1. **配置 Envoy HTTP Filter Chain**：
   - 编写 Envoy 配置（通过 EnvoyPatchPolicy 或 Gateway API）：
     - **Filter 1**：`semantic-router-extproc`
     - **Filter 2**：`aibrix-gateway-plugins`
     - **Filter 3**：`envoy.router`
2. **调整 Semantic Router 端配置**：
   - 查阅 `semantic-router` 的决策配置，使其在识别到匹配规则后，**注入 Response/Request Mutation Headers**（向下游传递 `x-vsr-selected-model: qwen3-8b`）。
   - 关闭对 Request Body 的暴力重写（避免长文本二次缓冲与重新编码）。
3. **联调验证**：
   - 发送带有虚拟模型名（如 `"model": "MoM"`）和微积分 Prompt 的请求。
   - 观察 Envoy 日志与 AIBrix Gateway Plugins 日志：
     - 确认 Semantic Router 成功注入了 Header；
     - 确认 AIBrix 成功读到了 Header，并根据自己的算法计算出具体某一个 Pod 的 IP；
     - 确认请求成功抵达目标 Pod 并正常返回。

---

### Phase 4：对比实验设计与性能评测（Week 7 - 8，毕设核心亮点）

**目标**：用真实数据证明你的 Native 方案远优于 PR #2120 的 Naive 方案。

1. **实验组设计**：
   - **Group A (PR #2120 Naive 方案)**：双 ext_proc + 全量 Body 重写 + K8s Service 随机轮询。
   - **Group B (Your Native 方案)**：Invocation Chain Header 协议打通 + AIBrix Prefix-Cache 感知 Pod 调度。
2. **评测核心指标（Metrics）**：
   - **TTFT (Time To First Token / 首字延迟)**：特别是在 **长 Prompt（4K~32K tokens）** 下的对比，证明你的 Header 通信比 PR 2120 的全量 Body 缓冲传输快了多少毫秒。
   - **Gateway Processing Overhead（网关额外开销）**：单独测量请求在网关 Filter 链中停留的时间。
   - **Prefix-Cache 命中率**：多次发送类似领域的长文本请求，展示 Group B 能够精准打到有缓存的 Pod，而 Group A 由于 K8s 随机轮询导致 Cache 命中率低下。
3. **可视化图表**：绘制延迟 CDF 图（累计分布函数）和 Cache 命中率对比柱状图，这些将直接放入你的毕设论文。

---

### Phase 5：社区开源 PR 与毕业论文交付（Week 9 - 10）

1. **社区交付（Upstream Contribution）**：
   - 重新去 GitHub Issue #1613 留言，或者新开一个 Issue/PR：
     > *"Refactor/Feat: Native Invocation Chain Integration with Semantic Router (Header-based Routing & Prefix-Cache Coordination)"*
   - 将你修改的 AIBrix 代码提 PR 给社区。有 Maintainer（Jeffwan）之前的定调，你的 PR 会极具吸引力。
2. **毕业论文（FYP Report）结构建议**：
   - **Chapter 1: Introduction**：大模型多样化趋势与语义路由（MoM）背景，当前网关层调度的痛点。
   - **Chapter 2: Related Work & Analysis**：分析 Envoy ext_proc、AIBrix 架构与 PR #2120（Naive 做法）的局限性。
   - **Chapter 3: System Design**：详细阐述你的“两阶段联合调度架构（Two-Stage Semantic & Cache-Aware Pipeline）”与 Header 协议设计。
   - **Chapter 4: Implementation**：AIBrix 内部 Filter 改造细节与 Envoy 链路编排。
   - **Chapter 5: Evaluation**：长短文本下的 TTFT、网关吞吐量、KV-Cache 命中率对比数据。
   - **Chapter 6: Conclusion**。

---

### 当前你可以立即动手的第一小步：
打开终端，运行：
```bash
git checkout -b feat/semantic-routing-chain
```
然后找到 `pkg/plugins/gateway/gateway_req_headers.go`，看看它是怎么处理传入的 HTTP Headers 的。迈出这一步，你的毕设就正式启动了！
````
