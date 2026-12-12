#pragma once

#include "gpu_core.cuh"

namespace {

constexpr unsigned SINGLE_BINS = 128 * 5;

__global__ void gpu_finish_single_stage(
    const StagedChild* stage, const unsigned* stage_used, unsigned capacity,
    const unsigned long long* best_goal, unsigned* saturated,
    unsigned* counts, uint16_t* bin, uint32_t* position, KernelWindow* window = nullptr) {
    begin_kernel_window(window);
    const unsigned used = min(*stage_used, capacity);
    if (!*saturated) {
        for (unsigned idx = blockIdx.x * blockDim.x + threadIdx.x; idx < used; idx += gridDim.x * blockDim.x) {
            gpu_finish_child<true>(idx, stage, best_goal, saturated, counts, bin, position);
        }
    }
    end_kernel_window(window);
}

__global__ void gpu_import_hashes(const HandoffHashEntry* entries, unsigned count,
                                  DepthEntry* table, unsigned mask, unsigned gen,
                                  unsigned* saturated, SlotDeviceStats* stats, KernelWindow* window = nullptr) {
    begin_kernel_window(window);
    const unsigned index = blockIdx.x * blockDim.x + threadIdx.x;
    bool inserted = false;
    if (index < count) {
        const auto entry = entries[index];
        const auto depth = static_cast<unsigned>(entry.h2_depth & DEPTH_MASK) - 1;
        const auto result = admit_gen(table, mask, gen, {entry.h1, entry.h2_depth}, depth);
        if (result == Admission::saturated) atomicOr(saturated, 1u);
        inserted = result == Admission::inserted;
    }
    const auto n = __popc(__ballot_sync(0xffffffffu, inserted));
    if ((threadIdx.x & 31u) == 0 && n) atomicAdd(&stats->inserted, n);
    end_kernel_window(window);
}

__global__ void gpu_extract_handoff_path(const DevTrace* traces, uint32_t trace,
                                        unsigned limit, HandoffResult* result, KernelWindow* window = nullptr) {
    begin_kernel_window(window);
    HandoffResult decoded{};
    HandoffAction reverse[126];
    while (trace && !(trace & CPU_TRACE_BIT) && decoded.length < 126 && trace < limit) {
        const auto link = traces[trace];
        reverse[decoded.length++] = {link.from, link.to, link.count};
        trace = link.parent;
    }
    decoded.prefix = trace;
    for (unsigned i = 0; i < decoded.length; ++i) {
        decoded.suffix[i] = reverse[decoded.length - i - 1];
    }
    *result = decoded;
    end_kernel_window(window);
}

} // namespace
