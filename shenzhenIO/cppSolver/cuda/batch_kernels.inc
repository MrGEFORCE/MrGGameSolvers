#include "gpu_core.cuh"

namespace {

// Tiny 1-thread helper to reconstruct winning path in VRAM (downloads only ~25 actions = 100 bytes!)
__global__ void gpu_extract_path(
    const DevTrace* __restrict__ trace_pool,
    uint32_t goal_trace,
    FastAction* __restrict__ out_actions,
    unsigned* __restrict__ out_len) {

    unsigned len = 0;
    uint32_t cur = goal_trace;
    while (cur != 0 && len < 128u) {
        const DevTrace t = trace_pool[cur];
        out_actions[len++] = {t.from, t.to, t.count};
        cur = t.parent;
    }
    *out_len = len;
}

} // namespace
