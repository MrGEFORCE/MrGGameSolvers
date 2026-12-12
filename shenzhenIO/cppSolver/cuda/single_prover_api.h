#pragma once
#include "../solver_api.h"

#ifdef _WIN32
#define SCUDA_EXPORT __declspec(dllexport)
#else
#define SCUDA_EXPORT
#endif

constexpr uint32_t CPU_TRACE_BIT = 0x80000000u;
constexpr int SHENZHEN_CUDA_FALLBACK = 7;

struct HandoffHashEntry {
    uint64_t h1, h2_depth;
};

struct alignas(8) HandoffNode {
    uint8_t board[51], pad;
    uint32_t trace;
};

struct HandoffBucket {
    uint32_t f, g, offset, count;
};

struct HandoffAction {
    uint8_t from, to, count;
};

struct HandoffRequest {
    const HandoffHashEntry* hashes;
    const HandoffNode* nodes;
    const HandoffBucket* buckets;
    uint32_t hash_count, node_count, bucket_count;
    uint32_t upper, live, memory_preset;
    ShenzhenCancel interrupt;
    void (SHENZHEN_CALL *release_cpu)(void*);
    void* context;
};

struct HandoffResult {
    uint32_t prefix, length, upper;
    HandoffAction suffix[126]; // Forward order, excluding the CPU prefix.
    uint64_t expanded;
    double max_kernel_ms;
};

extern "C" {
SCUDA_EXPORT int SHENZHEN_CALL scuda_probe(ShenzhenCudaInfo*);
SCUDA_EXPORT int SHENZHEN_CALL scuda_warmup();
SCUDA_EXPORT int SHENZHEN_CALL scuda_prove_from_handoff(
    const HandoffRequest*, HandoffResult*, ShenzhenHybridStats*);
SCUDA_EXPORT void SHENZHEN_CALL scuda_shutdown();
SCUDA_EXPORT uint64_t SHENZHEN_CALL scuda_pool_commit_bytes();
}
