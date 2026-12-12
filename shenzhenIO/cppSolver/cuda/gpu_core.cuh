#pragma once

namespace {

using namespace fast_solver;

constexpr unsigned PAGE_SIZE = 512;
constexpr unsigned PAGE_SHIFT = 9;
constexpr unsigned PAGE_MASK = PAGE_SIZE - 1;
constexpr unsigned MAX_DF = 32;
constexpr unsigned BINS_PER_SLOT = MAX_DF * 4;
constexpr uint16_t INVALID_BIN = 0xFFFFu;
constexpr unsigned MAX_PROBES = 128;
constexpr unsigned long long DEPTH_MASK = 127ULL;
constexpr unsigned long long GEN_SHIFT = 7ULL;
constexpr unsigned long long GEN_MASK = 511ULL;
constexpr unsigned long long META_MASK = 0xFFFFULL; // low 16 bits: 9-bit gen + 7-bit depth
constexpr unsigned long long NO_GOAL_SENTINEL = 0xFFFFULL << 32;

struct alignas(16) DepthEntry {
    unsigned long long lo;
    unsigned long long hi;
};

// 56-byte GPU-resident frontier node (never copied across PCIe during search!)
struct alignas(8) DevNode {
    PackedBoard board; // 51 bytes
    uint8_t pad;       // 1 byte
    uint32_t trace;    // 4 bytes
};

// 8-byte GPU-resident parent trace link
struct alignas(8) DevTrace {
    uint32_t parent;
    uint8_t from;
    uint8_t to;
    uint8_t count;
    uint8_t pad;
};

// 16-byte span descriptor uploaded from Host -> Device (1 block processes 1 span of <= 512 nodes)
struct alignas(16) ParentSpan {
    uint32_t page_id;
    uint16_t start;
    uint16_t count;
    uint16_t slot;
    uint16_t gen;
    uint8_t f_cur;
    uint8_t g_cur;
    uint8_t cap;
    uint8_t flags; // bit 0 = live, bit 1 = root
};

// Compact surviving unique child staged between Kernel 1 (expand+dedup) and Kernel 2/3 (LB+scatter)
struct alignas(8) StagedChild {
    DevNode node;      // 56 bytes
    uint16_t slot;     // 2 bytes
    uint8_t f_cur;     // 1 byte
    uint8_t g;         // 1 byte
    uint8_t parent_g;  // 1 byte
    uint8_t cap;       // 1 byte
    uint8_t live;      // 1 byte
    uint8_t pad;       // 1 byte
};

struct alignas(16) SlotDeviceStats {
    unsigned expanded;
    unsigned generated;
    unsigned inserted;
    unsigned hits;
};

__device__ __forceinline__ DepthEntry read_entry(DepthEntry* entry) {
    const DepthEntry empty{};
    return atomicCAS(entry, empty, empty);
}

__device__ __forceinline__ bool same_hash(DepthEntry entry, Hash128 hash) {
    return entry.lo == hash.h1 && (entry.hi & ~META_MASK) == (hash.h2 & ~META_MASK);
}

enum class Admission : uint8_t { duplicate, inserted, improved, saturated };

__device__ inline Admission admit_gen(DepthEntry* entries, unsigned mask, unsigned gen,
                                      Hash128 hash, unsigned depth) {
    const unsigned long long encoded = (static_cast<unsigned long long>(gen) << GEN_SHIFT) | (depth + 1ULL);
    const DepthEntry replacement{hash.h1, (hash.h2 & ~META_MASK) | encoded};
    unsigned index = static_cast<unsigned>(hash.h1) & mask;
    for (unsigned probe = 0; probe < MAX_PROBES; ++probe) {
        auto* entry = entries + index;
        const auto previous = read_entry(entry);
        const unsigned prev_gen = static_cast<unsigned>((previous.hi >> GEN_SHIFT) & GEN_MASK);
        if (prev_gen == gen) {
            if (!same_hash(previous, hash)) {
                index = (index + 1) & mask;
                continue;
            }
            if ((previous.hi & DEPTH_MASK) <= (depth + 1ULL)) return Admission::duplicate;
        }
        const auto observed = atomicCAS(entry, previous, replacement);
        if (observed.hi == previous.hi && observed.lo == previous.lo) {
            return (prev_gen == gen) ? Admission::improved : Admission::inserted;
        }
        // Another thread modified this slot concurrently; re-read the same slot.
    }
    return Admission::saturated;
}

__device__ inline bool is_current_gen(DepthEntry* entries, unsigned mask, unsigned gen,
                                      Hash128 hash, unsigned depth) {
    unsigned index = static_cast<unsigned>(hash.h1) & mask;
    for (unsigned probe = 0; probe < MAX_PROBES; ++probe) {
        const auto entry = read_entry(entries + index);
        const unsigned prev_gen = static_cast<unsigned>((entry.hi >> GEN_SHIFT) & GEN_MASK);
        if (prev_gen != gen) return false;
        if (same_hash(entry, hash)) return (entry.hi & DEPTH_MASK) == (depth + 1ULL);
        index = (index + 1) & mask;
    }
    return false;
}

// Warp-aggregated atomicAdd for reserving output slots (32x fewer global atomics)
__device__ __forceinline__ unsigned warp_alloc_one(unsigned* counter) {
    const unsigned active = __activemask();
    const unsigned lane = threadIdx.x & 31u;
    const unsigned leader = __ffs(active) - 1u;
    const unsigned count = __popc(active);
    const unsigned rank = __popc(active & ((1u << lane) - 1u));
    unsigned base = 0;
    if (lane == leader) base = atomicAdd(counter, count);
    base = __shfl_sync(active, base, leader);
    return base + rank;
}

struct KernelWindow {
    unsigned long long inverted_start, end;
};

__device__ __forceinline__ unsigned long long device_nanoseconds() {
    unsigned long long stamp;
    asm volatile("mov.u64 %0, %%globaltimer;" : "=l"(stamp));
    return stamp;
}

__device__ __forceinline__ void begin_kernel_window(KernelWindow* window) {
    if (window && threadIdx.x == 0) atomicMax(&window->inverted_start, ~device_nanoseconds());
}

__device__ __forceinline__ void end_kernel_window(KernelWindow* window) {
    if (!window) return;
    __syncthreads();
    if (threadIdx.x == 0) atomicMax(&window->end, device_nanoseconds());
}

// Kernel 1: Expand parents directly from GPU-resident pages, dedup via generation-tagged hash table,
// and emit ONLY unique surviving children into VRAM staging buffer (zero ring-packing / 0-buffer here!).
template<bool LowMemory = false>
__global__ void gpu_expand_dedup(
    const ParentSpan* __restrict__ spans,
    const DevNode* __restrict__ dev_pages,
    DepthEntry* __restrict__ tables,
    unsigned entries_per_slot,
    DevTrace* __restrict__ dev_traces,
    unsigned traces_per_slot,
    unsigned* __restrict__ slot_trace_used,
    unsigned long long* __restrict__ slot_best_goal,
    unsigned* __restrict__ slot_saturated,
    SlotDeviceStats* __restrict__ slot_stats,
    StagedChild* __restrict__ stage,
    unsigned* __restrict__ stage_used,
    unsigned stage_capacity, KernelWindow* window = nullptr) {

    begin_kernel_window(window);
    const ParentSpan span = spans[blockIdx.x];
    const unsigned slot = span.slot;
    const unsigned gen = span.gen;
    const unsigned mask = entries_per_slot - 1u;
    DepthEntry* table = tables + static_cast<size_t>(slot) * entries_per_slot;
    DevTrace* trace_pool = dev_traces + static_cast<size_t>(slot) * traces_per_slot;
    const DevNode* page_base = dev_pages + static_cast<size_t>(span.page_id) * PAGE_SIZE + span.start;
    const bool live = (span.flags & 1u) != 0;
    const bool is_root = (span.flags & 2u) != 0;

    unsigned loc_exp = 0, loc_gen = 0, loc_ins = 0, loc_hits = 0;

    FastState state;
    FastState child;
    ParentCache pc;
    FastAction actions[256];
    FastAction comm[4];

    for (unsigned idx = threadIdx.x; idx < span.count; idx += blockDim.x) {
        if (slot_saturated[slot]) break;
        const unsigned cur_goal_g = static_cast<unsigned>(slot_best_goal[slot] >> 32);
        const unsigned cur_cap = (span.cap < cur_goal_g) ? span.cap : cur_goal_g;
        if (span.f_cur >= cur_cap) break;

        const DevNode node = page_base[idx];
        fast_unpack(node.board, live, state);
        const Hash128 parent_hash = fast_prepare_parent_hash(state, pc);
        if (is_root) {
            const auto adm = admit_gen(table, mask, gen, parent_hash, span.g_cur);
            if (adm == Admission::saturated) {
                atomicOr(&slot_saturated[slot], 1u);
                break;
            }
            if (adm == Admission::inserted) ++loc_ins;
        }
        if (!is_current_gen(table, mask, gen, parent_hash, span.g_cur)) continue;

        fast_prepare_parent_lb(state, pc);
        const int n_moves = fast_generate_moves(state, actions, pc.suit_mask);
        ++loc_exp;
        loc_gen += static_cast<unsigned>(n_moves);

        [[maybe_unused]] unsigned defer_f = cur_cap;
        for (int m = 0; m < n_moves; ++m) {
            uint16_t suits[3] = {pc.suit_mask[0], pc.suit_mask[1], pc.suit_mask[2]};
            uint8_t dirty = 0;
            const int commits = fast_apply_move_optimal_inc(
                state, actions[m], child, comm, suits, dirty, pc.lowest, pc.limit);
            const unsigned g = span.g_cur + 1u + static_cast<unsigned>(commits);
            const unsigned goal_g_now = static_cast<unsigned>(slot_best_goal[slot] >> 32);
            const unsigned cap_now = (span.cap < goal_g_now) ? span.cap : goal_g_now;
            if (g >= cap_now) continue;

            if (fast_is_goal(child)) {
                const unsigned n_act = 1u + static_cast<unsigned>(commits);
                const unsigned tbase = atomicAdd(&slot_trace_used[slot], n_act);
                if (tbase + n_act > traces_per_slot) {
                    atomicOr(&slot_saturated[slot], 2u); // trace pool limit
                    break;
                }
                uint32_t cur_t = node.trace;
                trace_pool[tbase] = {cur_t, actions[m].from, actions[m].to, actions[m].count, 0};
                cur_t = tbase;
                for (int k = 0; k < commits; ++k) {
                    trace_pool[tbase + 1 + k] = {cur_t, comm[k].from, comm[k].to, comm[k].count, 0};
                    cur_t = tbase + 1 + k;
                }
                const unsigned long long packed = (static_cast<unsigned long long>(g) << 32) | cur_t;
                atomicMin(&slot_best_goal[slot], packed);
                continue;
            }

            if (g + 1u >= cap_now) continue;
            ChildLBState clb;
            const int h_base = fast_base_lower_bound_inc(child, pc, dirty, clb);
            if (g + static_cast<unsigned>(h_base) >= cap_now) continue;

            if constexpr (LowMemory) {
                const unsigned base_f = g + static_cast<unsigned>(h_base);
                if (base_f > span.f_cur) {
                    if (base_f < defer_f) defer_f = base_f;
                    continue;
                }
            }
            const Hash128 key = fast_canonical_hash_inc(child, pc, dirty);
            const auto admitted = admit_gen(table, mask, gen, key, g);
            if (admitted == Admission::saturated) {
                atomicOr(&slot_saturated[slot], 1u); // probe limit
                break;
            }
            if (admitted == Admission::duplicate) {
                ++loc_hits;
                continue;
            }
            if (admitted == Admission::inserted) ++loc_ins;

            // Reserve trace entries in VRAM for this unique child
            const unsigned n_act = 1u + static_cast<unsigned>(commits);
            const unsigned tbase = atomicAdd(&slot_trace_used[slot], n_act);
            if (tbase + n_act > traces_per_slot) {
                atomicOr(&slot_saturated[slot], 2u);
                break;
            }
            uint32_t cur_t = node.trace;
            trace_pool[tbase] = {cur_t, actions[m].from, actions[m].to, actions[m].count, 0};
            cur_t = tbase;
            for (int k = 0; k < commits; ++k) {
                trace_pool[tbase + 1 + k] = {cur_t, comm[k].from, comm[k].to, comm[k].count, 0};
                cur_t = tbase + 1 + k;
            }

            const unsigned dst = warp_alloc_one(stage_used);
            if (dst >= stage_capacity) {
                atomicOr(&slot_saturated[slot], 4u); // stage overflow
                break;
            }
            StagedChild sc{};
            sc.node.board = fast_pack_raw(child);
            sc.node.pad = 0;
            sc.node.trace = cur_t;
            sc.slot = static_cast<uint16_t>(slot);
            sc.f_cur = span.f_cur;
            sc.g = static_cast<uint8_t>(g);
            sc.parent_g = span.g_cur;
            sc.cap = static_cast<uint8_t>(cap_now);
            sc.live = live ? 1u : 0u;
            stage[dst] = sc;
        }
        if constexpr (LowMemory) {
            if (defer_f < cur_cap) {
                const unsigned dst = warp_alloc_one(stage_used);
                if (dst >= stage_capacity) {
                    atomicOr(&slot_saturated[slot], 4u);
                    break;
                }
                stage[dst] = {node, static_cast<uint16_t>(slot), span.f_cur,
                              span.g_cur, span.g_cur, static_cast<uint8_t>(cur_cap),
                              static_cast<uint8_t>(live), static_cast<uint8_t>(defer_f)};
            }
        }
    }

    // Warp + block reduction of stats (4 atomics per block instead of per thread)
    for (int off = 16; off > 0; off >>= 1) {
        loc_exp += __shfl_down_sync(0xffffffffu, loc_exp, off);
        loc_gen += __shfl_down_sync(0xffffffffu, loc_gen, off);
        loc_ins += __shfl_down_sync(0xffffffffu, loc_ins, off);
        loc_hits += __shfl_down_sync(0xffffffffu, loc_hits, off);
    }
    if ((threadIdx.x & 31u) == 0) {
        if (loc_exp) atomicAdd(&slot_stats[slot].expanded, loc_exp);
        if (loc_gen) atomicAdd(&slot_stats[slot].generated, loc_gen);
        if (loc_ins) atomicAdd(&slot_stats[slot].inserted, loc_ins);
        if (loc_hits) atomicAdd(&slot_stats[slot].hits, loc_hits);
    }
    end_kernel_window(window);
}

// Kernel 2: Compacted post-dedup filter (0-buffer + exact non-recursive ring-packing LB + bin histogram).
// Runs ONLY on surviving unique children (0 wasted work on ~75% duplicates!).
template<bool Single>
__device__ inline void gpu_finish_child(
    unsigned idx,
    const StagedChild* __restrict__ stage,
    const unsigned long long* __restrict__ slot_best_goal,
    unsigned* __restrict__ slot_saturated,
    unsigned* __restrict__ bin_counts,
    uint16_t* __restrict__ stage_bin,
    uint32_t* __restrict__ stage_pos) {

    const StagedChild sc = stage[idx];
    const unsigned slot = sc.slot;
    if (slot_saturated[slot]) {
        stage_bin[idx] = INVALID_BIN;
        return;
    }
    const unsigned goal_g_now = static_cast<unsigned>(slot_best_goal[slot] >> 32);
    const unsigned cur_cap = (sc.cap < goal_g_now) ? sc.cap : goal_g_now;
    if (sc.g + 1u >= cur_cap) {
        stage_bin[idx] = INVALID_BIN;
        return;
    }

    unsigned f = 0;
    if constexpr (Single) f = sc.pad; // Nonzero only for a deferred parent.
    if (f == 0) {
        FastState child;
        fast_unpack(sc.node.board, sc.live != 0, child);
        if (fast_blocked_without_buffer(child)) {
            stage_bin[idx] = INVALID_BIN;
            return;
        }
        f = sc.g + static_cast<unsigned>(fast_lower_bound(child, static_cast<int>(cur_cap - sc.g)));
    }
    if (f >= cur_cap) {
        stage_bin[idx] = INVALID_BIN;
        return;
    }

    const unsigned df = (f >= sc.f_cur) ? (f - sc.f_cur) : 0u;
    const unsigned dg = sc.g - sc.parent_g; // 1..4
    if (df >= (Single ? 128u : MAX_DF) || (!Single && dg < 1u) || dg > 4u) {
        atomicOr(&slot_saturated[slot], 8u);
        stage_bin[idx] = INVALID_BIN;
        return;
    }

    const uint16_t bin = static_cast<uint16_t>(Single ? df * 5u + dg : slot * BINS_PER_SLOT + df * 4u + dg - 1u);
    stage_bin[idx] = bin;
    if constexpr (Single) {
        const unsigned lanes = __match_any_sync(__activemask(), static_cast<unsigned>(bin));
        const unsigned leader = __ffs(lanes) - 1;
        const unsigned lane = threadIdx.x & 31u;
        unsigned base = 0;
        if (lane == leader) base = atomicAdd(&bin_counts[bin], __popc(lanes));
        base = __shfl_sync(lanes, base, leader);
        stage_pos[idx] = base + __popc(lanes & ((1u << lane) - 1u));
    } else {
        stage_pos[idx] = atomicAdd(&bin_counts[bin], 1u);
    }
}

template<bool Single = false>
__global__ void gpu_finish_lb_hist(
    const StagedChild* __restrict__ stage, unsigned n_stage,
    const unsigned long long* __restrict__ slot_best_goal, unsigned* __restrict__ slot_saturated,
    unsigned* __restrict__ bin_counts, uint16_t* __restrict__ stage_bin, uint32_t* __restrict__ stage_pos) {
    const unsigned idx = blockIdx.x * blockDim.x + threadIdx.x;
    if (idx < n_stage) {
        gpu_finish_child<Single>(idx, stage, slot_best_goal, slot_saturated, bin_counts, stage_bin, stage_pos);
    }
}

// Kernel 3: 100% GPU-resident lock-free scatter into device frontier pages (zero PCIe PackedBoard traffic!)
__global__ void gpu_scatter_pages(
    const StagedChild* __restrict__ stage,
    const uint16_t* __restrict__ stage_bin,
    const uint32_t* __restrict__ stage_pos,
    unsigned n_stage,
    const uint16_t* __restrict__ bin_start_offset,
    const uint32_t* __restrict__ bin_page_list_start,
    const uint32_t* __restrict__ scatter_pages,
    DevNode* __restrict__ dev_pages,
    KernelWindow* window = nullptr) {

    begin_kernel_window(window);
    const unsigned idx = blockIdx.x * blockDim.x + threadIdx.x;
    if (idx < n_stage) {
        const uint16_t bin = stage_bin[idx];
        if (bin != INVALID_BIN) {
            const uint32_t plist = bin_page_list_start[bin];
            if (plist != UINT32_MAX) {
                const uint32_t pos = static_cast<uint32_t>(bin_start_offset[bin]) + stage_pos[idx];
                const uint32_t page_id = scatter_pages[plist + (pos >> PAGE_SHIFT)];
                dev_pages[static_cast<size_t>(page_id) * PAGE_SIZE + (pos & PAGE_MASK)] = stage[idx].node;
            }
        }
    }
    end_kernel_window(window);
}

} // namespace
