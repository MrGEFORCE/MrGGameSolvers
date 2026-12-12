#ifdef _WIN32
#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <psapi.h>
#endif
#include <cuda_runtime.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <cstring>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <deque>
#include <map>
#include <memory>
#include <mutex>
#include <vector>
#ifdef _MSC_VER
#include <intrin.h>
#endif

#include "single_prover_api.h"

using PackedBoard = std::array<uint8_t, 51>;
#define SHENZHEN_DEVICE_ONLY
#include "../fast_state.inc"
#include "single_prover_kernels.cuh"

namespace {

using Clock = std::chrono::steady_clock;
constexpr size_t MiB = size_t{1} << 20;
constexpr size_t pool_cap = 5632 * MiB;
constexpr size_t vram_reserve = 384 * MiB;
constexpr unsigned stage_capacity = 1u << 21;
constexpr unsigned max_parent_slice = 65536;
constexpr unsigned parent_threads = 128;
constexpr unsigned max_spans = max_parent_slice; // A partially filled page can have one parent.
constexpr unsigned import_count = 1u << 16;
constexpr unsigned node_staging_count = 1u << 17;
constexpr unsigned scatter_page_capacity = stage_capacity / PAGE_SIZE + 2 * SINGLE_BINS;
constexpr float kernel_limit_ms = 55;
constexpr float severe_stall_ms = 1000;
static_assert(sizeof(DevNode) == sizeof(HandoffNode));
static_assert(offsetof(DevNode, trace) == offsetof(HandoffNode, trace));

void check(cudaError_t status) {
    if (status != cudaSuccess) throw status;
}

int device_for(ShenzhenCudaInfo& info) {
    int count = 0;
    if (cudaGetDeviceCount(&count) != cudaSuccess || count < 1) {
        std::snprintf(info.reason, sizeof(info.reason), "No CUDA device available.");
        return -1;
    }
    for (int device = 0; device < count; ++device) {
        cudaDeviceProp prop{};
        if (cudaGetDeviceProperties(&prop, device) != cudaSuccess) continue;
        // This binary ships sm_120 SASS and compute_120 PTX.
        if (prop.major < 12 || cudaSetDevice(device) != cudaSuccess) continue;
        size_t free = 0, total = 0;
        if (cudaMemGetInfo(&free, &total) != cudaSuccess || free < 1536 * MiB) continue;
        info.available = 1;
        info.compute_major = prop.major;
        info.compute_minor = prop.minor;
        info.total_vram_bytes = total;
        info.free_vram_bytes = free;
        std::snprintf(info.device_name, sizeof(info.device_name), "%s", prop.name);
        return device;
    }
    std::snprintf(info.reason, sizeof(info.reason), "Requires an sm_120-compatible GPU and 1.5 GiB available VRAM.");
    return -1;
}

enum WindowIndex { Expand, Filter, Scatter, ImportFirst, ImportSecond, Extract, WindowCount };

struct DeviceMetadata {
    SlotDeviceStats stats;
    unsigned stage_used, trace_used, saturated;
    unsigned long long best_goal;
    unsigned histogram[SINGLE_BINS];
    KernelWindow windows[WindowCount];
};

struct ScatterPacket {
    uint16_t offsets[SINGLE_BINS];
    uint32_t list_start[SINGLE_BINS];
    uint32_t pages[scatter_page_capacity];
};

struct ProcessFootprint {
    uint64_t commit = 0;
    uint64_t working_set = 0;
};

ProcessFootprint process_footprint() noexcept {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS_EX data{};
    if (GetProcessMemoryInfo(GetCurrentProcess(), reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&data), sizeof(data))) {
        return {data.PrivateUsage, data.WorkingSetSize};
    }
#endif
    return {};
}

std::atomic<uint64_t> pool_commit{0};
std::atomic<uint64_t> retained_driver_commit{0};
bool measured_context = false;

int select_device(ShenzhenCudaInfo& info) {
    if (measured_context) return device_for(info);
    const auto before = process_footprint();
    const auto device = device_for(info);
    const auto after = process_footprint();
    const auto resident = after.working_set > before.working_set ? after.working_set - before.working_set : 0;
    if (before.commit && after.commit > before.commit + resident) {
        retained_driver_commit.fetch_add(after.commit - before.commit - resident, std::memory_order_release);
    }
    measured_context = device >= 0;
    return device;
}

class Pool {
    std::vector<void*> device_allocations, pinned_allocations;
public:
    unsigned table_count = 0, page_count = 0, trace_count = 0, generation = 0;
    int device = -1;
    size_t bytes = 0;
    DepthEntry* table = nullptr;
    DevNode* pages = nullptr;
    DevTrace* traces = nullptr;
    ParentSpan* spans = nullptr;
    StagedChild* stage = nullptr;
    HandoffHashEntry* imports = nullptr;
    DeviceMetadata* meta = nullptr;
    HandoffResult* route = nullptr;
    uint16_t* bin = nullptr;
    uint32_t* position = nullptr;
    ScatterPacket* scatter = nullptr;
    ParentSpan* host_spans = nullptr;
    DeviceMetadata* host_meta = nullptr;
    ScatterPacket* host_scatter = nullptr;
    HandoffResult* host_route = nullptr;
    HandoffHashEntry* host_imports[2]{};
    HandoffNode* host_nodes = nullptr;
    cudaStream_t stream = nullptr;

    Pool() {
        device_allocations.reserve(16);
        pinned_allocations.reserve(8);
    }
    Pool(const Pool&) = delete;
    Pool& operator=(const Pool&) = delete;
    ~Pool() {
        if (device >= 0) cudaSetDevice(device);
        if (stream) cudaStreamSynchronize(stream);
        const auto before = process_footprint().commit;
        for (auto* ptr : device_allocations) cudaFree(ptr);
        const auto after = process_footprint().commit;
        const auto released = before > after && after ? before - after : 0;
        const auto tracked = pool_commit.exchange(0, std::memory_order_acq_rel) +
                             retained_driver_commit.load(std::memory_order_relaxed);
        // The primary context can keep kernel-local backing after cudaFree.
        // Keep its observed charge separate from the destroyed pool's baseline.
        retained_driver_commit.store(tracked > released ? tracked - released : 0, std::memory_order_release);
        for (auto* ptr : pinned_allocations) cudaFreeHost(ptr);
        if (stream) cudaStreamDestroy(stream);
    }

    template<class T>
    void allocate(T*& ptr, size_t count = 1) {
        check(cudaMalloc(&ptr, sizeof(T) * count));
        device_allocations.push_back(ptr);
        bytes += sizeof(T) * count;
    }

    template<class T>
    void pin(T*& ptr, size_t count = 1) {
        check(cudaMallocHost(&ptr, sizeof(T) * count));
        pinned_allocations.push_back(ptr);
    }

    void initialize(int index, size_t budget) {
        device = index;
        table_count = budget >= 3584 * MiB ? 1u << 27 : budget >= 2048 * MiB ? 1u << 26 : 1u << 25;
        constexpr size_t fixed = sizeof(ParentSpan) * max_spans + sizeof(HandoffHashEntry) * import_count +
            sizeof(DeviceMetadata) + sizeof(HandoffResult) + sizeof(ScatterPacket) +
            stage_capacity * (sizeof(StagedChild) + sizeof(uint16_t) + sizeof(uint32_t));
        const size_t reserved = table_count * sizeof(DepthEntry) + fixed;
        if (budget <= reserved) throw SHENZHEN_CUDA_FALLBACK;
        const size_t flex = budget - reserved;
        page_count = static_cast<unsigned>(std::min<size_t>(96000, flex * 7 / 10 / (PAGE_SIZE * sizeof(DevNode))));
        trace_count = static_cast<unsigned>(std::min<size_t>(1u << 27, flex * 3 / 10 / sizeof(DevTrace)));
        check(cudaStreamCreateWithFlags(&stream, cudaStreamNonBlocking));
        const uint64_t before = process_footprint().commit;
        allocate(table, table_count);
        allocate(pages, static_cast<size_t>(PAGE_SIZE) * page_count);
        allocate(traces, trace_count);
        allocate(spans, max_spans);
        allocate(stage, stage_capacity);
        allocate(imports, import_count);
        allocate(meta);
        allocate(route);
        allocate(bin, stage_capacity);
        allocate(position, stage_capacity);
        allocate(scatter);
        clear_table();
        warm_kernels();
        const uint64_t after = process_footprint().commit;
        // Only device allocations are inside this interval. Pinned system RAM counts
        // towards host usage, as do the CPU search table and route prefix.
        if (before && after > before) pool_commit.store(after - before, std::memory_order_release);
        pin(host_spans, max_spans);
        pin(host_meta);
        pin(host_scatter);
        pin(host_route);
        for (auto& imported : host_imports) pin(imported, import_count);
        pin(host_nodes, node_staging_count);
    }

    void wait() { check(cudaStreamSynchronize(stream)); }

    void warm_kernels() {
        // Force CUDA's lazy module and local-memory allocations before measuring
        // the WDDM device charge or starting any timed solve.
        check(cudaMemsetAsync(spans, 0, sizeof(ParentSpan), stream));
        check(cudaMemsetAsync(meta, 0, sizeof(DeviceMetadata), stream));
        gpu_expand_dedup<false><<<1, parent_threads, 0, stream>>>(
            spans, pages, table, table_count, traces, trace_count,
            &meta->trace_used, &meta->best_goal, &meta->saturated, &meta->stats, stage, &meta->stage_used, stage_capacity);
        gpu_expand_dedup<true><<<1, parent_threads, 0, stream>>>(
            spans, pages, table, table_count, traces, trace_count,
            &meta->trace_used, &meta->best_goal, &meta->saturated, &meta->stats, stage, &meta->stage_used, stage_capacity);
        gpu_finish_single_stage<<<1, 128, 0, stream>>>(
            stage, &meta->stage_used, stage_capacity, &meta->best_goal, &meta->saturated, meta->histogram, bin, position);
        gpu_scatter_pages<<<1, 256, 0, stream>>>(
            stage, bin, position, 0, scatter->offsets, scatter->list_start, scatter->pages, pages);
        gpu_import_hashes<<<1, 256, 0, stream>>>(imports, 0, table, table_count - 1, 1, &meta->saturated, &meta->stats);
        gpu_extract_handoff_path<<<1, 1, 0, stream>>>(traces, 0, trace_count, route);
        check(cudaGetLastError());
        wait();
    }

    void clear_table() {
        constexpr size_t chunk = 64 * MiB / sizeof(DepthEntry);
        for (size_t start = 0; start < table_count; start += chunk) {
            const auto count = std::min(chunk, table_count - start);
            check(cudaMemsetAsync(table + start, 0, count * sizeof(DepthEntry), stream));
        }
        wait();
    }

    void next_generation() {
        if (generation == GEN_MASK) {
            clear_table();
            generation = 0;
        }
        ++generation;
    }

    void reset_windows(WindowIndex first, unsigned count = 1) {
        check(cudaMemsetAsync(meta->windows + first, 0, count * sizeof(KernelWindow), stream));
    }

    void read_metadata() {
        download(host_meta, meta, sizeof(DeviceMetadata));
        wait();
    }

    void upload(void* dest, const void* src, size_t size) {
        check(cudaMemcpyAsync(dest, src, size, cudaMemcpyHostToDevice, stream));
    }

    void download(void* dest, const void* src, size_t size) {
        check(cudaMemcpyAsync(dest, src, size, cudaMemcpyDeviceToHost, stream));
    }
};

std::timed_mutex pool_mutex;
// Explicit shutdown from the owning process. CUDA APIs cannot run from DllMain.
Pool* resident_pool = nullptr;

Pool& ensure_pool() {
    if (!resident_pool) {
        ShenzhenCudaInfo info{};
        const auto device = select_device(info);
        if (device < 0) throw cudaErrorNoDevice;
        auto candidate = std::make_unique<Pool>();
        const size_t usable = info.free_vram_bytes > vram_reserve ? info.free_vram_bytes - vram_reserve : 0;
        candidate->initialize(device, std::min<size_t>(pool_cap, usable));
        resident_pool = candidate.release();
    }
    check(cudaSetDevice(resident_pool->device));
    return *resident_pool;
}

double elapsed(Clock::time_point start) {
    return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

struct Page {
    uint32_t id;
    uint16_t start, end;
};

class SingleSearch {
    Pool& pool;
    const HandoffRequest& request;
    HandoffResult& result;
    ShenzhenHybridStats& stats;
    const ShenzhenCancel interrupt = request.interrupt;
    void* const context = request.context;
    std::map<unsigned, std::deque<Page>> buckets;
    std::vector<uint32_t> free_pages;
    DeviceMetadata host_meta{};
    unsigned upper = request.upper;
    unsigned parent_limit = 16384;
    bool scatter_pending = false;
    size_t peak_pages_used = 0;
    size_t peak_stage_used = 0;
    const bool live = request.live != 0;
    const bool low = request.memory_preset == SHENZHEN_MEM_LOW;

    static unsigned key(unsigned f, unsigned g) { return f * 128 + g; }

    uint32_t take_page() {
        if (free_pages.empty()) throw SHENZHEN_CUDA_FALLBACK;
        const auto id = free_pages.back();
        free_pages.pop_back();
        peak_pages_used = std::max(peak_pages_used, size_t(pool.page_count) - free_pages.size());
        return id;
    }

    void check_interrupt() const {
        const int status = interrupt ? interrupt(context) : int(SHENZHEN_SOLVED);
        if (status != SHENZHEN_SOLVED) throw status;
    }

    float check_kernel(const KernelWindow& window) {
        // CUDA event pairs can span dispatch gaps on WDDM. Measure from the
        // earliest running block to the last completed block instead.
        const auto start = ~window.inverted_start;
        if (!window.inverted_start || window.end < start) throw SHENZHEN_CUDA_FALLBACK;
        const float ms = static_cast<float>(window.end - start) / 1'000'000.0f;
        result.max_kernel_ms = std::max(result.max_kernel_ms, double(ms));
        return ms;
    }

    void import() {
        const auto start = Clock::now();
        check_interrupt();
        pool.next_generation();
        *pool.host_meta = {};
        pool.host_meta->trace_used = 1;
        pool.host_meta->best_goal = NO_GOAL_SENTINEL;
        pool.upload(pool.meta, pool.host_meta, sizeof(DeviceMetadata));
        if (request.hash_count >= pool.table_count * uint64_t{7} / 10 ||
            request.node_count > static_cast<uint64_t>(pool.page_count) * PAGE_SIZE) {
            throw SHENZHEN_CUDA_FALLBACK;
        }
        unsigned offset = 0, import_limit = import_count, slow_batches = 0;
        while (offset < request.hash_count) {
            check_interrupt();
            unsigned batches = 0;
            pool.reset_windows(ImportFirst, 2);
            for (; batches < 2 && offset < request.hash_count; ++batches) {
                const auto count = std::min(import_limit, request.hash_count - offset);
                auto* pinned = pool.host_imports[batches];
                std::memcpy(pinned, request.hashes + offset, count * sizeof(*pinned));
                pool.upload(pool.imports, pinned, count * sizeof(*pinned));
                gpu_import_hashes<<<(count + 255) / 256, 256, 0, pool.stream>>>(pool.imports, count, pool.table,
                    pool.table_count - 1, pool.generation, &pool.meta->saturated, &pool.meta->stats,
                    pool.meta->windows + ImportFirst + batches);
                check(cudaGetLastError());
                offset += count;
            }
            pool.read_metadata();
            if (pool.host_meta->saturated) throw SHENZHEN_CUDA_FALLBACK;
            float slowest = 0;
            for (unsigned i = 0; i < batches; ++i) {
                slowest = std::max(slowest, check_kernel(pool.host_meta->windows[ImportFirst + i]));
            }
            if (slowest >= kernel_limit_ms && offset < request.hash_count) {
                import_limit = std::max(1024u, import_limit / 2);
                if (++slow_batches >= 2 || slowest >= severe_stall_ms) throw SHENZHEN_CUDA_FALLBACK;
            }
        }
        unsigned staging_offset = 0;
        for (unsigned i = 0; i < request.bucket_count; ++i) {
            const auto& b = request.buckets[i];
            auto& pages = buckets[key(b.f, b.g)];
            for (unsigned offset = 0; offset < b.count;) {
                check_interrupt();
                const auto first = free_pages.empty() ? UINT32_MAX : free_pages.back();
                const auto count = std::min(node_staging_count / 2, b.count - offset);
                if (staging_offset + count > node_staging_count) {
                    pool.wait();
                    staging_offset = 0;
                }
                for (unsigned skip = 0; skip < count; skip += PAGE_SIZE) {
                    const auto page = take_page();
                    pages.push_back({page, 0, static_cast<uint16_t>(std::min(PAGE_SIZE, count - skip))});
                }
                auto* pinned = pool.host_nodes + staging_offset;
                std::memcpy(pinned, request.nodes + b.offset + offset, count * sizeof(DevNode));
                pool.upload(pool.pages + size_t(first) * PAGE_SIZE, pinned, count * sizeof(DevNode));
                staging_offset += count;
                offset += count;
            }
        }
        pool.read_metadata();
        host_meta = *pool.host_meta;
        if (host_meta.saturated) throw SHENZHEN_CUDA_FALLBACK;
        check_interrupt();
        stats.handoff_transfer_ms = elapsed(start);
        stats.used_gpu = 1;
        request.release_cpu(context);
    }

    void save_goal() {
        const unsigned goal_upper = static_cast<unsigned>(host_meta.best_goal >> 32);
        if (goal_upper >= request.upper) return;
        const auto trace = static_cast<uint32_t>(host_meta.best_goal);
        pool.reset_windows(Extract);
        gpu_extract_handoff_path<<<1, 1, 0, pool.stream>>>(
            pool.traces, trace, pool.trace_count, pool.route, pool.meta->windows + Extract);
        check(cudaGetLastError());
        pool.download(pool.host_route, pool.route, sizeof(HandoffResult));
        pool.read_metadata();
        const auto& decoded = *pool.host_route;
        if (!(decoded.prefix & CPU_TRACE_BIT) || decoded.length > goal_upper || decoded.length == 0) {
            throw SHENZHEN_CUDA_FALLBACK;
        }
        result.prefix = decoded.prefix;
        result.length = decoded.length;
        result.upper = goal_upper;
        std::copy_n(decoded.suffix, decoded.length, result.suffix);
        check_kernel(pool.host_meta->windows[Extract]);
    }

    void recycle_pruned() {
        const auto first = buckets.lower_bound(key(upper, 0));
        for (auto it = first; it != buckets.end(); ++it) {
            for (const auto& page : it->second) free_pages.push_back(page.id);
        }
        buckets.erase(first, buckets.end());
    }

    void scatter_stage(unsigned f, unsigned g) {
        auto& packet = *pool.host_scatter;
        std::fill_n(packet.offsets, SINGLE_BINS, 0);
        std::fill_n(packet.list_start, SINGLE_BINS, UINT32_MAX);
        unsigned page_count = 0;
        for (unsigned bin = 0; bin < SINGLE_BINS; ++bin) {
            auto left = host_meta.histogram[bin];
            if (!left) continue;
            const unsigned next_f = f + bin / 5;
            const unsigned next_g = g + bin % 5;
            if (next_f >= upper || next_g > next_f) continue;
            if (key(next_f, next_g) <= key(f, g)) throw SHENZHEN_CUDA_FALLBACK;
            auto& dest = buckets[key(next_f, next_g)];
            packet.list_start[bin] = page_count;
            if (!dest.empty() && dest.back().end < PAGE_SIZE) {
                auto& tail = dest.back();
                packet.offsets[bin] = tail.end;
                const auto amount = std::min<unsigned>(left, PAGE_SIZE - tail.end);
                tail.end += static_cast<uint16_t>(amount);
                left -= amount;
                packet.pages[page_count++] = tail.id;
            }
            while (left) {
                const auto page = take_page();
                const auto amount = std::min(PAGE_SIZE, left);
                packet.pages[page_count++] = page;
                dest.push_back({page, 0, static_cast<uint16_t>(amount)});
                left -= amount;
            }
        }
        if (!page_count) return;
        pool.upload(pool.scatter, &packet, offsetof(ScatterPacket, pages) + page_count * sizeof(uint32_t));
        constexpr unsigned threads = 256;
        pool.reset_windows(Scatter);
        gpu_scatter_pages<<<(host_meta.stage_used + threads - 1) / threads, threads, 0, pool.stream>>>(
            pool.stage, pool.bin, pool.position, host_meta.stage_used,
            pool.scatter->offsets, pool.scatter->list_start, pool.scatter->pages, pool.pages,
            pool.meta->windows + Scatter);
        check(cudaGetLastError());
        scatter_pending = true;
    }

    float finish_scatter() {
        if (!scatter_pending) return 0;
        scatter_pending = false;
        return check_kernel(pool.host_meta->windows[Scatter]);
    }

    void expand() {
        unsigned slow_slices = 0;
        while (!buckets.empty()) {
            check_interrupt();
            auto current = buckets.begin();
            const unsigned f = current->first / 128, g = current->first % 128;
            if (f >= upper) break;
            auto& pages = current->second;
            unsigned remaining = parent_limit, span_count = 0;
            while (!pages.empty() && remaining) {
                auto& front = pages.front();
                const auto available = static_cast<unsigned>(front.end - front.start);
                const auto count = std::min({remaining, available, parent_threads});
                pool.host_spans[span_count++] = {front.id, front.start, static_cast<uint16_t>(count), 0,
                    static_cast<uint16_t>(pool.generation), static_cast<uint8_t>(f),
                    static_cast<uint8_t>(g), static_cast<uint8_t>(upper), static_cast<uint8_t>(live)};
                front.start += static_cast<uint16_t>(count);
                remaining -= count;
                if (front.start == front.end) {
                    free_pages.push_back(front.id);
                    pages.pop_front();
                }
            }
            if (pages.empty()) buckets.erase(current);
            const auto stream = pool.stream;
            check(cudaMemsetAsync(&pool.meta->stage_used, 0, sizeof(unsigned), stream));
            check(cudaMemsetAsync(pool.meta->histogram, 0, sizeof(host_meta.histogram), stream));
            pool.upload(pool.spans, pool.host_spans, span_count * sizeof(ParentSpan));
            pool.reset_windows(Expand, 2);
            if (low) {
                gpu_expand_dedup<true><<<span_count, parent_threads, 0, stream>>>(
                    pool.spans, pool.pages, pool.table, pool.table_count, pool.traces, pool.trace_count,
                    &pool.meta->trace_used, &pool.meta->best_goal, &pool.meta->saturated, &pool.meta->stats,
                    pool.stage, &pool.meta->stage_used, stage_capacity, pool.meta->windows + Expand);
            } else {
                gpu_expand_dedup<false><<<span_count, parent_threads, 0, stream>>>(
                    pool.spans, pool.pages, pool.table, pool.table_count, pool.traces, pool.trace_count,
                    &pool.meta->trace_used, &pool.meta->best_goal, &pool.meta->saturated, &pool.meta->stats,
                    pool.stage, &pool.meta->stage_used, stage_capacity, pool.meta->windows + Expand);
            }
            check(cudaGetLastError());
            const unsigned count = parent_limit - remaining;
            constexpr unsigned filter_threads = 128;
            const auto filter_blocks = std::min(2048u, (3 * count + filter_threads - 1) / filter_threads);
            gpu_finish_single_stage<<<filter_blocks, filter_threads, 0, stream>>>(
                pool.stage, &pool.meta->stage_used, stage_capacity, &pool.meta->best_goal, &pool.meta->saturated,
                pool.meta->histogram, pool.bin, pool.position, pool.meta->windows + Filter);
            check(cudaGetLastError());
            pool.read_metadata();
            host_meta = *pool.host_meta;
            peak_stage_used = std::max<size_t>(peak_stage_used, std::min(host_meta.stage_used, stage_capacity));
            const auto scatter_ms = finish_scatter();
            const auto expand_ms = check_kernel(host_meta.windows[Expand]);
            const auto filter_ms = check_kernel(host_meta.windows[Filter]);
            if (host_meta.saturated || host_meta.stage_used > stage_capacity) throw SHENZHEN_CUDA_FALLBACK;
            const auto goal = static_cast<unsigned>(host_meta.best_goal >> 32);
            const bool improved = goal < upper;
            if (improved) upper = goal;
            if (f >= upper) break;
            if (improved) recycle_pruned();
            check_interrupt();
            const auto slowest = std::max({expand_ms, filter_ms, scatter_ms});
            if (slowest >= kernel_limit_ms) {
                // A completed kernel can be delayed while WDDM schedules other work.
                // Keep the valid frontier and try the next slice at a much lower width.
                parent_limit = std::max(1024u, std::min(2048u, parent_limit / 2));
                if (++slow_slices >= 2 || slowest >= severe_stall_ms) throw SHENZHEN_CUDA_FALLBACK;
            }
            if (slowest < kernel_limit_ms &&
                (slowest > 22 || host_meta.stage_used > stage_capacity * 3 / 4)) {
                parent_limit = std::max(1024u, parent_limit / 2);
            } else if (slowest < 12 && !remaining && host_meta.stage_used < stage_capacity / 3) {
                parent_limit = std::min(max_parent_slice, parent_limit * 2);
            }
            if (host_meta.stage_used) scatter_stage(f, g);
        }
    }

public:
    SingleSearch(Pool& p, const HandoffRequest& in, HandoffResult& out, ShenzhenHybridStats& telemetry)
        : pool(p), request(in), result(out), stats(telemetry) {}

    int run() {
        int status = SHENZHEN_SOLVED;
        auto search_start = Clock::now();
        try {
            free_pages.reserve(pool.page_count);
            for (uint32_t i = pool.page_count; i; --i) free_pages.push_back(i - 1);
            import();
            search_start = Clock::now();
            expand();
        } catch (int error) {
            status = error;
        } catch (...) {
            status = SHENZHEN_CUDA_FALLBACK;
        }
        try {
            if (scatter_pending) pool.read_metadata();
            else pool.wait();
            finish_scatter();
            if (stats.used_gpu && status != SHENZHEN_CANCELLED) save_goal();
        } catch (...) {
            status = SHENZHEN_CUDA_FALLBACK;
        }
        if (stats.used_gpu) {
            stats.gpu_search_ms = elapsed(search_start);
            const uint64_t pages_bytes = uint64_t(peak_pages_used) * PAGE_SIZE * sizeof(DevNode);
            const uint64_t trace_bytes = uint64_t(std::min(host_meta.trace_used, pool.trace_count)) * sizeof(DevTrace);
            const uint64_t hash_bytes = uint64_t(host_meta.stats.inserted) * sizeof(DepthEntry);
            const uint64_t stage_bytes = uint64_t(peak_stage_used) * (sizeof(StagedChild) + sizeof(uint16_t) + sizeof(uint32_t));
            stats.gpu_vram_bytes = std::min<uint64_t>(pool.bytes, pages_bytes + trace_bytes + hash_bytes + stage_bytes);
        }
        stats.gpu_fallback = status == SHENZHEN_CUDA_FALLBACK;
        stats.gpu_hash_entries = host_meta.stats.inserted;
        result.expanded = host_meta.stats.expanded;
        return status;
    }
};

} // namespace

extern "C" int SHENZHEN_CALL scuda_probe(ShenzhenCudaInfo* info) {
    if (!info) return SHENZHEN_INVALID_INPUT;
    *info = {};
    std::lock_guard lock(pool_mutex);
    select_device(*info);
    return SHENZHEN_SOLVED;
}

extern "C" int SHENZHEN_CALL scuda_warmup() {
    try {
        std::lock_guard lock(pool_mutex);
        ensure_pool();
        return SHENZHEN_SOLVED;
    } catch (...) {
        return SHENZHEN_CUDA_FALLBACK;
    }
}

extern "C" int SHENZHEN_CALL scuda_prove_from_handoff(
    const HandoffRequest* request, HandoffResult* result, ShenzhenHybridStats* stats) {
    if (!request || !result || !stats || !request->release_cpu) return SHENZHEN_CUDA_FALLBACK;
    *result = {};
    try {
        std::unique_lock lock(pool_mutex, std::defer_lock);
        while (!lock.try_lock_for(std::chrono::milliseconds(10))) {
            const int status = request->interrupt ? request->interrupt(request->context) : int(SHENZHEN_SOLVED);
            if (status != SHENZHEN_SOLVED) return status;
        }
        const int status = SingleSearch(ensure_pool(), *request, *result, *stats).run();
        if (status == SHENZHEN_CUDA_FALLBACK) {
            // WDDM charges device allocations to process commit. Return the pool before
            // the CPU resumes so that its memory quota remains available for proof.
            delete resident_pool;
            resident_pool = nullptr;
        }
        return status;
    } catch (...) {
        stats->gpu_fallback = 1;
        return SHENZHEN_CUDA_FALLBACK;
    }
}

extern "C" void SHENZHEN_CALL scuda_shutdown() {
    std::lock_guard lock(pool_mutex);
    delete resident_pool;
    resident_pool = nullptr;
}

extern "C" uint64_t SHENZHEN_CALL scuda_pool_commit_bytes() {
    return pool_commit.load(std::memory_order_acquire) +
           retained_driver_commit.load(std::memory_order_acquire);
}
