/*
Copyright 2026 The Aibrix Team.

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
*/

package gateway

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"testing"

	"github.com/bytedance/sonic"
	configPb "github.com/envoyproxy/go-control-plane/envoy/config/core/v3"
	extProcPb "github.com/envoyproxy/go-control-plane/envoy/service/ext_proc/v3"
	"go.opentelemetry.io/otel/trace"
)

var benchByteSink []byte

type benchMessage struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

func buildBenchmarkChatPayload(targetTokens int) []byte {
	targetBytes := targetTokens * 4
	turns := targetTokens / 2000
	if turns < 20 {
		turns = 20
	}
	if turns > 320 {
		turns = 320
	}
	perTurnBytes := targetBytes / turns
	if perTurnBytes < 128 {
		perTurnBytes = 128
	}

	unitText := "Analyze the asymptotic complexity, cache locality, and numerical stability of this matrix decomposition step by step. "
	repeatCount := (perTurnBytes / len(unitText)) + 1
	turnContent := strings.Repeat(unitText, repeatCount)[:perTurnBytes]

	messages := make([]benchMessage, 0, turns+1)
	messages = append(messages, benchMessage{
		Role:    "system",
		Content: "You are a helpful mathematical and computer science assistant.",
	})
	for i := 0; i < turns; i++ {
		role := "user"
		if i%2 == 1 {
			role = "assistant"
		}
		messages = append(messages, benchMessage{
			Role:    role,
			Content: fmt.Sprintf("[turn %d] %s", i, turnContent),
		})
	}

	tools := []map[string]any{
		{
			"type": "function",
			"function": map[string]any{
				"name":        "calculate",
				"description": "Evaluate a symbolic or numerical mathematical expression",
				"parameters": map[string]any{
					"type":     "object",
					"required": []string{"expression"},
					"properties": map[string]any{
						"expression": map[string]any{"type": "string", "description": "Expression to evaluate"},
						"precision":  map[string]any{"type": "integer", "default": 16},
					},
				},
			},
		},
		{
			"type": "function",
			"function": map[string]any{
				"name":        "search_web",
				"description": "Search technical documentation and academic references",
				"parameters": map[string]any{
					"type":     "object",
					"required": []string{"query"},
					"properties": map[string]any{
						"query":       map[string]any{"type": "string"},
						"num_results": map[string]any{"type": "integer", "default": 5},
					},
				},
			},
		},
		{
			"type": "function",
			"function": map[string]any{
				"name":        "get_weather",
				"description": "Retrieve current meteorological observations for a city",
				"parameters": map[string]any{
					"type":     "object",
					"required": []string{"location"},
					"properties": map[string]any{
						"location": map[string]any{"type": "string"},
						"unit":     map[string]any{"type": "string", "enum": []string{"celsius", "fahrenheit"}},
					},
				},
			},
		},
	}

	payload := map[string]any{
		"model":       "vllm-sr/auto",
		"messages":    messages,
		"tools":       tools,
		"temperature": 0.7,
		"max_tokens":  512,
		"stream":      true,
	}

	encoded, err := json.Marshal(payload)
	if err != nil {
		panic(err)
	}
	return encoded
}

func rewriteBodyModelStdlibMapAny(body []byte, newModel string) []byte {
	if len(body) == 0 {
		return body
	}
	var raw map[string]any
	if err := json.Unmarshal(body, &raw); err != nil {
		return body
	}
	raw["model"] = newModel
	mutated, err := json.Marshal(raw)
	if err != nil {
		return body
	}
	return mutated
}

func rewriteBodyModelSonicMapAny(body []byte, newModel string) []byte {
	if len(body) == 0 {
		return body
	}
	var raw map[string]any
	if err := sonic.Unmarshal(body, &raw); err != nil {
		return body
	}
	raw["model"] = newModel
	mutated, err := sonic.Marshal(raw)
	if err != nil {
		return body
	}
	return mutated
}

func BenchmarkRewriteBodyModel(b *testing.B) {
	tokenSizes := []int{1000, 4000, 16000, 64000, 160000, 320000, 640000}
	const targetModel = "qwen3-8b"

	for _, tokens := range tokenSizes {
		payload := buildBenchmarkChatPayload(tokens)
		sizeLabel := fmt.Sprintf("%dK_tokens", tokens/1000)

		b.Run(sizeLabel, func(b *testing.B) {
			b.Run("stdlib_map_any", func(b *testing.B) {
				b.ReportAllocs()
				b.SetBytes(int64(len(payload)))
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					benchByteSink = rewriteBodyModelStdlibMapAny(payload, targetModel)
				}
			})

			b.Run("sonic_map_any", func(b *testing.B) {
				b.ReportAllocs()
				b.SetBytes(int64(len(payload)))
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					benchByteSink = rewriteBodyModelSonicMapAny(payload, targetModel)
				}
			})

			b.Run("pr_top_level_patch", func(b *testing.B) {
				b.ReportAllocs()
				b.SetBytes(int64(len(payload)))
				b.ResetTimer()
				for i := 0; i < b.N; i++ {
					benchByteSink = rewriteBodyModel(payload, targetModel)
				}
			})
		})
	}
}

func BenchmarkHandleRequestHeaders_SemanticExtraction(b *testing.B) {
	server := &Server{}
	rootSpan := trace.SpanFromContext(context.Background())

	baselineReq := &extProcPb.ProcessingRequest{
		Request: &extProcPb.ProcessingRequest_RequestHeaders{
			RequestHeaders: &extProcPb.HttpHeaders{
				Headers: &configPb.HeaderMap{Headers: []*configPb.HeaderValue{
					{Key: pathKey, RawValue: []byte(PathChatCompletions)},
					{Key: methodKey, RawValue: []byte("POST")},
					{Key: contentTypeKey, RawValue: []byte("application/json")},
					{Key: HeaderRoutingStrategy, RawValue: []byte("prefix-cache")},
				}},
			},
		},
	}

	semanticReq := &extProcPb.ProcessingRequest{
		Request: &extProcPb.ProcessingRequest_RequestHeaders{
			RequestHeaders: &extProcPb.HttpHeaders{
				Headers: &configPb.HeaderMap{Headers: []*configPb.HeaderValue{
					{Key: pathKey, RawValue: []byte(PathChatCompletions)},
					{Key: methodKey, RawValue: []byte("POST")},
					{Key: contentTypeKey, RawValue: []byte("application/json")},
					{Key: HeaderRoutingStrategy, RawValue: []byte("prefix-cache")},
					{Key: HeaderVSRSelectedModel, RawValue: []byte("qwen3-8b")},
					{Key: HeaderAIBrixRoutingIntent, RawValue: []byte("math")},
				}},
			},
		},
	}

	b.Run("without_semantic_headers", func(b *testing.B) {
		b.ReportAllocs()
		b.ResetTimer()
		for i := 0; i < b.N; i++ {
			resp, _, _, _, _ := server.HandleRequestHeaders(context.Background(), "bench-req-id", rootSpan, baselineReq)
			if resp == nil {
				b.Fatal("expected non-nil response")
			}
		}
	})

	b.Run("with_semantic_headers", func(b *testing.B) {
		b.ReportAllocs()
		b.ResetTimer()
		for i := 0; i < b.N; i++ {
			resp, _, _, _, _ := server.HandleRequestHeaders(context.Background(), "bench-req-id", rootSpan, semanticReq)
			if resp == nil {
				b.Fatal("expected non-nil response")
			}
		}
	})
}
