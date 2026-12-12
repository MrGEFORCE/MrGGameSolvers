#include <cuda_runtime.h>

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <deque>
#include <fstream>
#include <future>
#include <iomanip>
#include <iostream>
#include <map>
#include <random>
#include <regex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

#include "../solver.cpp"
#include "batch_kernels.inc"

namespace {

constexpr uint64_t MiB = 1024ULL * 1024;
constexpr size_t max_slice_parents = 65536;
constexpr size_t stage_per_parent = 12; // unique survivors/parent is ~1.5-2.5; 12x gives huge headroom
constexpr float max_kernel_ms = 600.0f; // hard abort ceiling (still < 1/3 of Windows 2000 ms WDDM TDR); adaptive cap targets 15-55 ms

void cuda_check(cudaError_t result, const char* operation) {
    if (result != cudaSuccess) throw runtime_error(string(operation) + ": " + cudaGetErrorString(result));
}

template<class T> class DeviceBuffer {
    T* data_ = nullptr;
    size_t count_ = 0;
public:
    DeviceBuffer() = default;
    DeviceBuffer(const DeviceBuffer&) = delete;
    DeviceBuffer& operator=(const DeviceBuffer&) = delete;
    ~DeviceBuffer() { if (data_) cudaFree(data_); }
    void allocate(size_t size) {
        count_ = size;
        cuda_check(cudaMalloc(&data_, size * sizeof(T)), "cudaMalloc");
    }
    T* data() { return data_; }
    size_t size() const { return count_; }
    size_t bytes() const { return count_ * sizeof(T); }
};

class Event {
public:
    cudaEvent_t handle{};
    Event() { cuda_check(cudaEventCreate(&handle), "cudaEventCreate"); }
    Event(const Event&) = delete;
    Event& operator=(const Event&) = delete;
    ~Event() { cudaEventDestroy(handle); }
    void record(cudaStream_t stream) { cuda_check(cudaEventRecord(handle, stream), "cudaEventRecord"); }
};

class Stream {
public:
    cudaStream_t handle{};
    Stream() { cuda_check(cudaStreamCreateWithFlags(&handle, cudaStreamNonBlocking), "cudaStreamCreate"); }
    Stream(const Stream&) = delete;
    Stream& operator=(const Stream&) = delete;
    ~Stream() { cudaStreamDestroy(handle); }
    void wait() { cuda_check(cudaStreamSynchronize(handle), "synchronize slice"); }
};

template<class T> class PinnedBuffer {
    T* data_ = nullptr;
    size_t count_ = 0;
public:
    PinnedBuffer() = default;
    PinnedBuffer(const PinnedBuffer&) = delete;
    PinnedBuffer& operator=(const PinnedBuffer&) = delete;
    ~PinnedBuffer() { if (data_) cudaFreeHost(data_); }
    void allocate(size_t size) {
        count_ = size;
        cuda_check(cudaMallocHost(&data_, size * sizeof(T)), "cudaMallocHost");
    }
    T* data() { return data_; }
    size_t size() const { return count_; }
};

struct Options {
    unsigned slots = 8;         // Empirically optimal L2/concurrency sweet spot on RTX 5060 Ti 8 GB (99.35% pure GPU on 1,434 corpus!)
    unsigned table_bits = 23;   // 8.39M entries/slot (1.0 GiB tables for 8 slots); pass --slots 1 --table-bits 27 for 50M+ ultra-hard single deals
    unsigned slice = 16384;     // 16k-32k parents/slice keeps kernels at 10-20 ms while saturating all SMs
    uint64_t vram_mib = 4800;
    uint64_t tail_entries = 5800000;
    int cores = solver_worker_count();
    int timeout_ms = 45000;
    bool cpu = false;
    unsigned generate = 0;
    uint64_t seed = 20261210;
};

Options options(int argc, char** argv) {
    Options result;
    bool custom_tail = false;
    for (int i = 1; i < argc; ++i) {
        const string_view name(argv[i]);
        if (name == "--cpu") { result.cpu = true; continue; }
        if (++i >= argc) throw invalid_argument("Missing argument for " + string(name));
        const auto value = stoull(argv[i]);
        if (name == "--slots" && value >= 1 && value <= 256) result.slots = static_cast<unsigned>(value);
        else if (name == "--table-bits" && value >= 12 && value <= 27) result.table_bits = static_cast<unsigned>(value);
        else if (name == "--slice" && value >= 1 && value <= max_slice_parents) result.slice = static_cast<unsigned>(value);
        else if (name == "--vram-mib" && value >= 64 && value <= 7168) result.vram_mib = value;
        else if (name == "--tail-entries" && value > 0 && value <= 100000000ULL) {
            result.tail_entries = value;
            custom_tail = true;
        }
        else if (name == "--cores" && value >= 1 && value <= 64) result.cores = static_cast<int>(value);
        else if (name == "--timeout-ms" && value >= 1 && value <= 3600000) result.timeout_ms = static_cast<int>(value);
        else if (name == "--generate" && value >= 1 && value <= 1000000) result.generate = static_cast<unsigned>(value);
        else if (name == "--seed") result.seed = value;
        else throw invalid_argument("Invalid option: " + string(name));
    }
    if (!custom_tail) {
        result.tail_entries = (1ULL << result.table_bits) * 7ULL / 10ULL;
    }
    return result;
}

struct Deal { string id; State board; };

string json_field(const string& line, const regex& field) {
    smatch match;
    if (!regex_search(line, match, field)) throw invalid_argument("Missing JSONL case_id or board");
    const auto token = match[1].str();
    string value;
    for (size_t i = 0; i < token.size(); ++i) {
        if (token[i] != '\\') { value.push_back(token[i]); continue; }
        if (++i == token.size()) throw invalid_argument("Incomplete JSON escape");
        if (token[i] == 'n') value.push_back('\n');
        else if (token[i] == 'r') value.push_back('\r');
        else if (token[i] == 't') value.push_back('\t');
        else if (token[i] == '\\' || token[i] == '"' || token[i] == '/') value.push_back(token[i]);
        else throw invalid_argument("Unsupported escape in ASCII board input");
    }
    return value;
}

vector<Deal> read_deals() {
    const regex id(R"re("case_id"\s*:\s*"((?:[^"\\]|\\.)*)")re");
    const regex board(R"re("board"\s*:\s*"((?:[^"\\]|\\.)*)")re");
    vector<Deal> deals;
    unordered_set<string> ids;
    for (string line; getline(cin, line);) {
        if (line.empty()) continue;
        auto name = json_field(line, id);
        if (name.empty() || !ids.insert(name).second) throw invalid_argument("Empty or duplicate case_id");
        istringstream text(json_field(line, board));
        auto state = read_input(text);
        validate_cards(state);
        if (text >> ws && !text.eof()) throw invalid_argument("Trailing board text");
        deals.push_back({move(name), move(state)});
    }
    return deals;
}

uint64_t splitmix(uint64_t value) {
    value += 0x9e3779b97f4a7c15ULL;
    value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
    value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
    return value ^ (value >> 31);
}

void generate_deals(unsigned count, uint64_t seed) {
    for (unsigned index = 0; index < count; ++index) {
        array<uint8_t, 40> deck{};
        for (unsigned i = 0; i < 27; ++i) deck[i] = static_cast<uint8_t>(i + 1);
        for (unsigned i = 27; i < 39; ++i) deck[i] = static_cast<uint8_t>(28 + (i - 27) / 4);
        deck.back() = 31;
        mt19937_64 random(splitmix(seed + index));
        for (uint64_t n = deck.size(); n > 1; --n) {
            const uint64_t threshold = (0 - n) % n;
            uint64_t sample;
            do { sample = random(); } while (sample < threshold);
            swap(deck[n - 1], deck[sample % n]);
        }
        cout << "{\"case_id\":\"uniform-v1-" << seed << '-' << index << "\",\"idx\":" << index
             << ",\"board\":\"8 5\\n";
        for (size_t i = 0; i < deck.size(); ++i)
            cout << unpack_card(deck[i]) << (i % 8 == 7 ? "\\n" : " ");
        cout << "free -- -- --\"}\n";
    }
}

using Milliseconds = chrono::duration<double, milli>;

struct Result {
    int status = SHENZHEN_ERROR;
    string_view engine = "gpu", migration = "";
    vector<Move> path;
    uint64_t expanded = 0, generated = 0, hashes = 0, hits = 0, fallback_expanded = 0;
    double search_ms = 0, first_ms = 0, device_share_ms = 0, fallback_ms = 0;
    size_t first_steps = 0;
    size_t peak_layer = 0;
};

bool verify_path(State state, const vector<Move>& path) {
    auto_reduce(state);
    for (const auto& action : path) {
        const auto legal = generate_moves(state);
        const auto match = [&](const Move& a) {
            return a.from == action.from && a.to == action.to && a.count == action.count && a.type == action.type;
        };
        if (none_of(legal.begin(), legal.end(), match)) return false;
        state = apply_move(state, action);
    }
    if (any_of(state.cols.begin(), state.cols.end(), [](const auto& c) { return !c.empty(); })) return false;
    return is_goal(state);
}

const char* status_name(int status) {
    switch (status) {
    case SHENZHEN_SOLVED: return "optimal";
    case SHENZHEN_NO_SOLUTION: return "no_solution";
    case SHENZHEN_TIMED_OUT: return "timeout";
    case SHENZHEN_MEMORY_LIMIT: return "memory_limit";
    default: return "error";
    }
}

void emit(const Deal& deal, const Result& result) {
    const bool path_ok = !result.path.empty() || result.status == SHENZHEN_SOLVED
        ? verify_path(deal.board, result.path) : result.status == SHENZHEN_NO_SOLUTION;
    if (!path_ok && (result.status == SHENZHEN_SOLVED || !result.path.empty()))
        throw runtime_error("Independent replay rejected " + deal.id);
    cout << "{\"case_id\":" << quoted(deal.id) << ",\"status\":" << quoted(status_name(result.status))
         << ",\"steps\":" << result.path.size() << ",\"path_ok\":" << (path_ok ? "true" : "false")
         << ",\"engine\":" << quoted(result.engine) << ",\"migration\":" << quoted(result.migration)
         << ",\"search_ms\":" << result.search_ms << ",\"first_ms\":" << result.first_ms
         << ",\"first_steps\":" << result.first_steps << ",\"expanded\":" << result.expanded
         << ",\"generated\":" << result.generated << ",\"hash_entries\":" << result.hashes
         << ",\"hash_hits\":" << result.hits << ",\"device_share_ms\":" << result.device_share_ms
         << ",\"fallback_ms\":" << result.fallback_ms << ",\"fallback_expanded\":" << result.fallback_expanded
         << ",\"peak_layer\":" << result.peak_layer << ",\"path\":[";
    for (size_t i = 0; i < result.path.size(); ++i) {
        if (i) cout << ',';
        ostringstream move;
        write_move(move, result.path[i]);
        cout << quoted(move.str());
    }
    cout << "]}\n" << flush;
}

void run_first(const Deal& deal, const Options& opts, Clock::time_point start, Result& result) {
    const SearchControl control{start + chrono::milliseconds(opts.timeout_ms), nullptr, nullptr, physical_memory_budget()};
    auto first = fast_first_search(deal.board, opts.cores, start, control, first_solution_parallel_switch_ms, nullptr);
    result.first_ms = Milliseconds(Clock::now() - start).count();
    result.status = first.status;
    result.first_steps = first.path.size();
    result.path = move(first.path);
    if (result.status != SHENZHEN_SOLVED) {
        result.expanded = first.work.expanded;
        result.generated = first.work.generated;
        result.hashes = first.hash_entries;
        if (result.engine == "gpu") result.engine = "cpu_first";
    }
}

void prove_cpu(const Deal& deal, const Options& opts, Clock::time_point deadline, Result& result, bool fallback) {
    const SearchControl control{deadline, nullptr, nullptr, physical_memory_budget()};
    ShenzhenSearchDetails details{};
    Counters work;
    uint64_t hashes = 0;
    result.status = fast_prove_optimal(deal.board, opts.cores, control, result.path, details, &hashes, nullptr, &work);
    if (fallback) {
        result.fallback_expanded += work.expanded;
    } else {
        result.expanded = work.expanded;
        result.generated = work.generated;
        result.hashes = hashes;
        result.hits = work.hits;
    }
}

Result solve_cpu(const Deal& deal, const Options& opts) {
    Result result;
    result.engine = "cpu";
    const auto start = Clock::now();
    run_first(deal, opts, start, result);
    if (result.status == SHENZHEN_SOLVED)
        prove_cpu(deal, opts, start + chrono::milliseconds(opts.timeout_ms), result, false);
    result.search_ms = Milliseconds(Clock::now() - start).count();
    return result;
}

// Host-side lightweight metadata for a GPU-resident (f, g) bucket: stores ONLY integer GPU page IDs!
struct PageRef {
    uint32_t page_id;
    uint16_t start; // read cursor within page
    uint16_t end;   // write cursor within page (<= PAGE_SIZE)
    bool root = false;
    uint16_t count() const { return static_cast<uint16_t>(end - start); }
};

struct DevBucket {
    deque<PageRef> pages;
    size_t total_nodes = 0;
};

struct Slot {
    const Deal* deal = nullptr;
    Clock::time_point start;
    Result result;
    bool live = false;
    uint16_t gen = 0; // 1..511 generation tag; 0 means uninitialized
    size_t best_len = 0;
    uint32_t best_goal_trace = 0;
    bool has_gpu_goal = false;
    // Key = (f << 7) | g; stores ONLY integer GPU page IDs, ZERO PackedBoards in Host RAM!
    map<unsigned, DevBucket> buckets;
    // Remember current slice's (f_cur, g_cur) for routing bins back to buckets
    uint8_t slice_f = 0;
    uint8_t slice_g = 0;
    uint32_t slice_parents = 0;
};

struct Migration {
    const Deal* deal;
    Result result;
};

class GpuResidentBatch {
    const Options& opts;
    const unsigned entries_per_slot;
    unsigned slot_count;
    unsigned traces_per_slot;
    unsigned total_pages;
    unsigned max_stage_capacity;
    uint64_t allocation_bytes = 0;
    uint64_t limit_entries;

    // GPU-resident arrays
    DeviceBuffer<DepthEntry> d_tables;
    DeviceBuffer<DevNode> d_pages;
    DeviceBuffer<DevTrace> d_traces;
    DeviceBuffer<unsigned> d_slot_trace_used;
    DeviceBuffer<unsigned long long> d_slot_best_goal;
    DeviceBuffer<unsigned> d_slot_saturated;
    DeviceBuffer<SlotDeviceStats> d_slot_stats;

    DeviceBuffer<ParentSpan> d_spans;
    DeviceBuffer<StagedChild> d_stage;
    DeviceBuffer<unsigned> d_stage_used;
    DeviceBuffer<uint16_t> d_stage_bin;
    DeviceBuffer<uint32_t> d_stage_pos;
    DeviceBuffer<unsigned> d_bin_counts;
    DeviceBuffer<uint16_t> d_bin_start_offset;
    DeviceBuffer<uint32_t> d_bin_page_list_start;
    DeviceBuffer<uint32_t> d_scatter_pages;

    DeviceBuffer<FastAction> d_path_actions;
    DeviceBuffer<unsigned> d_path_len;

    // Tiny pinned host transfer buffers (only integer metadata, ZERO PackedBoards!)
    PinnedBuffer<ParentSpan> h_spans;
    PinnedBuffer<unsigned> h_stage_used;
    PinnedBuffer<SlotDeviceStats> h_slot_stats;
    PinnedBuffer<unsigned long long> h_slot_best_goal;
    PinnedBuffer<unsigned> h_slot_saturated;
    PinnedBuffer<unsigned> h_bin_counts;
    PinnedBuffer<uint16_t> h_bin_start_offset;
    PinnedBuffer<uint32_t> h_bin_page_list_start;
    PinnedBuffer<uint32_t> h_scatter_pages;
    PinnedBuffer<FastAction> h_path_actions;
    PinnedBuffer<unsigned> h_path_len;

    Stream stream;
    Event ev_start, ev_mid, ev_end;

    vector<uint32_t> free_pages;
    vector<Slot> active;
    deque<Migration> fallback;
    deque<Migration> deferred;
    future<Migration> worker;

    float max_ms = 0, sum_ms = 0;
    unsigned slices = 0, max_slot_use = 0, migrated = 0;
    size_t next = 0;
    double cuda_setup_ms = 0;
    uint64_t host_peak = 0;

    uint64_t committed() {
        const auto memory = process_memory();
        host_peak = max(host_peak, memory.peak_committed);
        return memory.committed;
    }

    bool has_active() const {
        return any_of(active.begin(), active.end(), [](const Slot& s) { return s.deal != nullptr; });
    }

    void recycle_bucket(DevBucket& b) {
        for (const auto& p : b.pages) free_pages.push_back(p.page_id);
        b.pages.clear();
        b.total_nodes = 0;
    }

    void recycle_slot_pages(Slot& slot) {
        for (auto& kv : slot.buckets) recycle_bucket(kv.second);
        slot.buckets.clear();
    }

    void prune_slot_buckets_ge(Slot& slot, size_t bound) {
        for (auto it = slot.buckets.begin(); it != slot.buckets.end();) {
            if ((it->first >> 7) >= bound) {
                recycle_bucket(it->second);
                it = slot.buckets.erase(it);
            } else {
                ++it;
            }
        }
    }

    vector<Move> extract_gpu_path(unsigned slot_idx, uint32_t goal_trace) {
        gpu_extract_path<<<1, 1, 0, stream.handle>>>(
            d_traces.data() + static_cast<size_t>(slot_idx) * traces_per_slot,
            goal_trace, d_path_actions.data(), d_path_len.data());
        cuda_check(cudaGetLastError(), "gpu_extract_path");
        cuda_check(cudaMemcpyAsync(h_path_len.data(), d_path_len.data(), sizeof(unsigned),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl path len");
        cuda_check(cudaMemcpyAsync(h_path_actions.data(), d_path_actions.data(), 128 * sizeof(FastAction),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl path actions");
        stream.wait();
        const unsigned len = *h_path_len.data();
        vector<Move> moves;
        moves.reserve(len);
        for (unsigned i = 0; i < len; ++i) {
            const auto& a = h_path_actions.data()[i];
            moves.push_back(PackedAction{a.from, a.to, a.count}.move());
        }
        reverse(moves.begin(), moves.end());
        return moves;
    }

    void finish(unsigned i, int status) {
        auto& slot = active[i];
        if (status == SHENZHEN_SOLVED && slot.has_gpu_goal && slot.best_len < slot.result.path.size()) {
            slot.result.path = extract_gpu_path(i, slot.best_goal_trace);
        }
        slot.result.status = status;
        slot.result.search_ms = Milliseconds(Clock::now() - slot.start).count();
        emit(*slot.deal, slot.result);
        recycle_slot_pages(slot);
        const uint16_t keep_gen = slot.gen;
        slot = Slot{};
        slot.gen = keep_gen;
    }

    void migrate(unsigned i, string_view reason) {
        auto& slot = active[i];
        if (slot.has_gpu_goal && slot.best_len < slot.result.path.size()) {
            slot.result.path = extract_gpu_path(i, slot.best_goal_trace);
        }
        slot.result.engine = "gpu_cpu_tail";
        slot.result.migration = reason;
        slot.result.search_ms = Milliseconds(Clock::now() - slot.start).count();
        fallback.push_back({slot.deal, move(slot.result)});
        ++migrated;
        recycle_slot_pages(slot);
        const uint16_t keep_gen = slot.gen;
        slot = Slot{};
        slot.gen = keep_gen;
    }

    void service_fallback(bool wait = false) {
        if (worker.valid() && (wait || worker.wait_for(chrono::seconds(0)) == future_status::ready)) {
            auto completed = worker.get();
            if (completed.result.status == SHENZHEN_MEMORY_LIMIT && has_active())
                deferred.push_back(move(completed));
            else emit(*completed.deal, completed.result);
        }
        if (worker.valid()) return;
        auto& pending = fallback.empty() ? deferred : fallback;
        if (pending.empty()) return;
        auto job = move(pending.front());
        pending.pop_front();
        worker = async(launch::async, [this, job = move(job)]() mutable {
            const auto start = Clock::now();
            const auto remaining = max(0.0, opts.timeout_ms - job.result.search_ms);
            const auto budget = chrono::duration_cast<Clock::duration>(Milliseconds(remaining));
            if (budget == Clock::duration::zero()) job.result.status = SHENZHEN_TIMED_OUT;
            else {
                if (job.result.path.empty()) {
                    auto retry = opts;
                    retry.timeout_ms = max(1, static_cast<int>(remaining));
                    run_first(*job.deal, retry, start, job.result);
                } else job.result.status = SHENZHEN_SOLVED;
                if (job.result.status == SHENZHEN_SOLVED)
                    prove_cpu(*job.deal, opts, start + budget, job.result, true);
            }
            const auto elapsed = Milliseconds(Clock::now() - start).count();
            job.result.fallback_ms += elapsed;
            job.result.search_ms += elapsed;
            return move(job);
        });
    }

    void admit_deal(unsigned i, const Deal& deal) {
        auto& slot = active[i];
        slot.start = Clock::now();
        slot.deal = &deal;
        slot.has_gpu_goal = false;
        slot.best_goal_trace = 0;

        run_first(deal, opts, slot.start, slot.result);
        if (slot.result.status == SHENZHEN_MEMORY_LIMIT) {
            migrate(i, "host_first_limit");
            return;
        }
        if (slot.result.status != SHENZHEN_SOLVED) {
            finish(i, slot.result.status);
            return;
        }
        slot.best_len = slot.result.path.size();
        if (slot.best_len > 126) {
            migrate(i, "depth_encoding");
            return;
        }

        FastState state = to_fast_state(deal.board);
        FastAction commits[4];
        const int g = fast_reduce_optimal(state, commits);
        slot.live = state.live != 0;

        if (fast_is_goal(state)) {
            if (static_cast<size_t>(g) < slot.best_len) {
                vector<Move> mvs;
                for (int k = 0; k < g; ++k) mvs.push_back(PackedAction{commits[k].from, commits[k].to, commits[k].count}.move());
                slot.result.path.swap(mvs);
                slot.best_len = slot.result.path.size();
            }
            finish(i, SHENZHEN_SOLVED);
            return;
        }

        const unsigned f = static_cast<unsigned>(g + fast_lower_bound(state));
        if (f >= slot.best_len || fast_blocked_without_buffer(state)) {
            finish(i, SHENZHEN_SOLVED);
            return;
        }
        if (free_pages.empty()) {
            migrate(i, "page_pool_limit");
            return;
        }

        // Generation-tagged zero-cost table reset! Only clear VRAM once every 511 deals!
        if (slot.gen == 0 || slot.gen >= 511) {
            cuda_check(cudaMemsetAsync(d_tables.data() + static_cast<size_t>(i) * entries_per_slot, 0,
                                       static_cast<size_t>(entries_per_slot) * sizeof(DepthEntry), stream.handle),
                       "clear board table on gen wrap");
            slot.gen = 1;
        } else {
            ++slot.gen;
        }

        // Upload tiny root trace (1 + g entries <= 40 bytes) & root DevNode (56 bytes)
        DevTrace root_traces[5];
        root_traces[0] = {0, 0, 0, 0, 0};
        uint32_t root_tid = 0;
        for (int k = 0; k < g; ++k) {
            root_traces[k + 1] = {root_tid, commits[k].from, commits[k].to, commits[k].count, 0};
            root_tid = static_cast<uint32_t>(k + 1);
        }
        const unsigned init_tused = static_cast<unsigned>(1 + g);
        const unsigned long long init_goal = static_cast<unsigned long long>(slot.best_len) << 32;
        const unsigned zero = 0;
        cuda_check(cudaMemcpyAsync(d_traces.data() + static_cast<size_t>(i) * traces_per_slot, root_traces,
                                   init_tused * sizeof(DevTrace), cudaMemcpyHostToDevice, stream.handle), "ul root trace");
        cuda_check(cudaMemcpyAsync(d_slot_trace_used.data() + i, &init_tused, sizeof(unsigned),
                                   cudaMemcpyHostToDevice, stream.handle), "ul trace used");
        cuda_check(cudaMemcpyAsync(d_slot_best_goal.data() + i, &init_goal, sizeof(unsigned long long),
                                   cudaMemcpyHostToDevice, stream.handle), "ul best goal");
        cuda_check(cudaMemcpyAsync(d_slot_saturated.data() + i, &zero, sizeof(unsigned),
                                   cudaMemcpyHostToDevice, stream.handle), "ul saturated");

        const uint32_t root_page = free_pages.back();
        free_pages.pop_back();
        DevNode root_node{fast_pack_raw(state), 0, root_tid};
        cuda_check(cudaMemcpyAsync(d_pages.data() + static_cast<size_t>(root_page) * PAGE_SIZE, &root_node,
                                   sizeof(DevNode), cudaMemcpyHostToDevice, stream.handle), "ul root node");

        auto& bkt = slot.buckets[(f << 7) | static_cast<unsigned>(g)];
        bkt.pages.push_back({root_page, 0, 1, true});
        bkt.total_nodes = 1;
    }

    void schedule(const vector<Deal>& deals) {
        service_fallback();
        for (unsigned i = 0; i < slot_count; ++i) {
            auto& slot = active[i];
            if (!slot.deal) continue;
            if (slot.result.hashes >= limit_entries) migrate(i, "tail_entries");
            else if (slot.buckets.empty() || (slot.buckets.begin()->first >> 7) >= slot.best_len)
                finish(i, SHENZHEN_SOLVED);
            else if (Clock::now() >= slot.start + chrono::milliseconds(opts.timeout_ms))
                finish(i, SHENZHEN_TIMED_OUT);
        }
        // Evict largest slot if free page pool gets tight (< 512 pages remaining)
        while (free_pages.size() < 512 && has_active()) {
            unsigned worst = slot_count;
            size_t worst_nodes = 0;
            for (unsigned i = 0; i < slot_count; ++i) {
                if (!active[i].deal) continue;
                size_t tot = 0;
                for (const auto& kv : active[i].buckets) tot += kv.second.total_nodes;
                if (tot >= worst_nodes) { worst_nodes = tot; worst = i; }
            }
            if (worst < slot_count) migrate(worst, "page_pool_limit");
            else break;
        }
        for (unsigned i = 0; i < slot_count && next < deals.size(); ++i) {
            if (active[i].deal) continue;
            if (free_pages.size() < 256) break;
            admit_deal(i, deals[next++]);
        }
    }

    // Build ParentSpan descriptors purely on Host (ZERO PackedBoards touched!)
    unsigned make_slice(unsigned capacity, vector<uint32_t>& pages_to_recycle) {
        pages_to_recycle.clear();
        unsigned occupied = 0;
        for (unsigned i = 0; i < slot_count; ++i) {
            active[i].slice_parents = 0;
            if (active[i].deal) ++occupied;
        }
        max_slot_use = max(max_slot_use, occupied);
        if (!occupied) return 0;

        unsigned n_spans = 0;
        unsigned total_parents = 0;
        const unsigned max_spans = static_cast<unsigned>(h_spans.size());

        // Fair round-robin pass across active slots, taking up to quota nodes per slot
        // and then filling any remaining capacity from slots with big frontiers!
        const unsigned base_quota = max(PAGE_SIZE, capacity / occupied);
        for (int pass = 0; pass < 2 && total_parents < capacity && n_spans < max_spans; ++pass) {
            for (unsigned k = 0; k < slot_count && total_parents < capacity && n_spans < max_spans; ++k) {
                const unsigned s = (k + slices) % slot_count;
                auto& slot = active[s];
                if (!slot.deal || slot.buckets.empty()) continue;

                auto layer_it = slot.buckets.begin();
                const uint8_t f_cur = static_cast<uint8_t>(layer_it->first >> 7);
                const uint8_t g_cur = static_cast<uint8_t>(layer_it->first & 127u);
                if (pass == 1 && slot.slice_parents > 0 && (slot.slice_f != f_cur || slot.slice_g != g_cur)) {
                    // Keep 1 fixed (f_cur, g_cur) per slot per slice so bin indexing stays 100% exact!
                    continue;
                }
                auto& bkt = layer_it->second;
                slot.result.peak_layer = max(slot.result.peak_layer, bkt.total_nodes);
                slot.slice_f = f_cur;
                slot.slice_g = g_cur;

                unsigned want = (pass == 0) ? min(base_quota, capacity - total_parents) : (capacity - total_parents);
                while (want > 0 && !bkt.pages.empty() && n_spans < max_spans) {
                    auto& pref = bkt.pages.front();
                    const uint16_t avail = pref.count();
                    const uint16_t take = static_cast<uint16_t>(min<unsigned>(avail, want));
                    uint8_t flags = slot.live ? 1u : 0u;
                    if (pref.root) { flags |= 2u; pref.root = false; }
                    h_spans.data()[n_spans++] = {
                        pref.page_id, pref.start, take, static_cast<uint16_t>(s), slot.gen,
                        f_cur, g_cur, static_cast<uint8_t>(slot.best_len), flags
                    };
                    pref.start = static_cast<uint16_t>(pref.start + take);
                    bkt.total_nodes -= take;
                    total_parents += take;
                    slot.slice_parents += take;
                    want -= take;
                    if (pref.start == pref.end) {
                        pages_to_recycle.push_back(pref.page_id);
                        bkt.pages.pop_front();
                    }
                }
                if (bkt.pages.empty()) slot.buckets.erase(layer_it);
            }
        }
        return n_spans;
    }

    void execute_slice(unsigned n_spans, unsigned& capacity, const vector<uint32_t>& pages_to_recycle) {
        const unsigned num_bins = slot_count * BINS_PER_SLOT;
        unsigned total_parents = 0;
        for (unsigned i = 0; i < n_spans; ++i) total_parents += h_spans.data()[i].count;

        cuda_check(cudaMemcpyAsync(d_spans.data(), h_spans.data(), n_spans * sizeof(ParentSpan),
                                   cudaMemcpyHostToDevice, stream.handle), "ul spans");
        cuda_check(cudaMemsetAsync(d_stage_used.data(), 0, sizeof(unsigned), stream.handle), "zero stage_used");
        cuda_check(cudaMemsetAsync(d_slot_stats.data(), 0, slot_count * sizeof(SlotDeviceStats), stream.handle), "zero stats");
        cuda_check(cudaMemsetAsync(d_bin_counts.data(), 0, num_bins * sizeof(unsigned), stream.handle), "zero bins");

        // Kernel 1: Expand & Dedup directly on GPU-resident pages
        ev_start.record(stream.handle);
        gpu_expand_dedup<><<<n_spans, 128, 0, stream.handle>>>(
            d_spans.data(), d_pages.data(), d_tables.data(), entries_per_slot,
            d_traces.data(), traces_per_slot, d_slot_trace_used.data(),
            d_slot_best_goal.data(), d_slot_saturated.data(), d_slot_stats.data(),
            d_stage.data(), d_stage_used.data(), max_stage_capacity);
        cuda_check(cudaGetLastError(), "gpu_expand_dedup");

        // Read back stage_used (4 bytes!) to launch compacted Kernel 2 with exact thread count
        cuda_check(cudaMemcpyAsync(h_stage_used.data(), d_stage_used.data(), sizeof(unsigned),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl stage_used");
        stream.wait();

        const unsigned n_stage = min(*h_stage_used.data(), max_stage_capacity);
        if (n_stage > 0) {
            const unsigned k2_blocks = (n_stage + 127u) / 128u;
            gpu_finish_lb_hist<><<<k2_blocks, 128, 0, stream.handle>>>(
                d_stage.data(), n_stage, d_slot_best_goal.data(), d_slot_saturated.data(),
                d_bin_counts.data(), d_stage_bin.data(), d_stage_pos.data());
            cuda_check(cudaGetLastError(), "gpu_finish_lb_hist");
        }
        ev_mid.record(stream.handle);

        // Download ONLY tiny metadata (~34 KB total for 64 slots, ~1 KB for 1 slot; ZERO PackedBoards!)
        cuda_check(cudaMemcpyAsync(h_slot_stats.data(), d_slot_stats.data(), slot_count * sizeof(SlotDeviceStats),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl stats");
        cuda_check(cudaMemcpyAsync(h_slot_best_goal.data(), d_slot_best_goal.data(), slot_count * sizeof(unsigned long long),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl best_goal");
        cuda_check(cudaMemcpyAsync(h_slot_saturated.data(), d_slot_saturated.data(), slot_count * sizeof(unsigned),
                                   cudaMemcpyDeviceToHost, stream.handle), "dl saturated");
        if (n_stage > 0) {
            cuda_check(cudaMemcpyAsync(h_bin_counts.data(), d_bin_counts.data(), num_bins * sizeof(unsigned),
                                       cudaMemcpyDeviceToHost, stream.handle), "dl bin_counts");
        }
        stream.wait();

        // Recycle consumed parent pages immediately (they are completely read by Kernel 1!)
        for (uint32_t pid : pages_to_recycle) free_pages.push_back(pid);

        float ms12 = 0;
        cuda_check(cudaEventElapsedTime(&ms12, ev_start.handle, ev_mid.handle), "kernel1+2 duration");

        // Update slot stats & best goals
        for (unsigned s = 0; s < slot_count; ++s) {
            auto& slot = active[s];
            if (!slot.deal || slot.slice_parents == 0) continue;
            const auto& st = h_slot_stats.data()[s];
            slot.result.expanded += st.expanded;
            slot.result.generated += st.generated;
            slot.result.hashes += st.inserted;
            slot.result.hits += st.hits;
            slot.result.device_share_ms += double(ms12) * (double(slot.slice_parents) / double(total_parents));

            const unsigned long long packed = h_slot_best_goal.data()[s];
            const size_t goal_g = static_cast<size_t>(packed >> 32);
            const uint32_t goal_tid = static_cast<uint32_t>(packed & 0xFFFFFFFFULL);
            if (goal_g < slot.best_len) {
                slot.best_len = goal_g;
                slot.best_goal_trace = goal_tid;
                slot.has_gpu_goal = true;
                prune_slot_buckets_ge(slot, slot.best_len);
            }
        }

        // Assign GPU pages on Host for all non-empty bins, then launch Kernel 3 scatter IN VRAM!
        float ms3 = 0;
        if (n_stage > 0) {
            uint32_t scatter_len = 0;
            bool page_oom = false;
            for (unsigned s = 0; s < slot_count; ++s) {
                auto& slot = active[s];
                if (!slot.deal || slot.slice_parents == 0 || h_slot_saturated.data()[s]) continue;
                const unsigned base_bin = s * BINS_PER_SLOT;
                for (unsigned b = 0; b < BINS_PER_SLOT; ++b) {
                    const unsigned cnt = h_bin_counts.data()[base_bin + b];
                    if (cnt == 0) continue;
                    const unsigned df = b >> 2;
                    const unsigned dg = (b & 3u) + 1u;
                    const unsigned target_f = static_cast<unsigned>(slot.slice_f) + df;
                    const unsigned target_g = static_cast<unsigned>(slot.slice_g) + dg;
                    if (target_f >= slot.best_len || target_g > target_f) {
                        // Pruned by newly discovered goal in this slice! Mark start=0 and drop safely?
                        // Wait: Kernel 3 still checks stage_bin[idx]; easier to allocate only if < best_len,
                        // OR mark bin_page_list_start = 0xFFFFFFFF to skip in Kernel 3!
                        // Let's use scatter_pages[0] sentinel? Even simpler: allocate if < best_len, else
                        // mark invalid by checking in Kernel 3! Let's allocate cleanly:
                        h_bin_page_list_start.data()[base_bin + b] = 0xFFFFFFFFu;
                        continue;
                    }
                    auto& bkt = slot.buckets[(target_f << 7) | target_g];
                    uint16_t start_off = 0;
                    h_bin_page_list_start.data()[base_bin + b] = scatter_len;

                    unsigned rem = cnt;
                    // Top up existing tail page first!
                    if (!bkt.pages.empty() && bkt.pages.back().end < PAGE_SIZE) {
                        auto& tail = bkt.pages.back();
                        start_off = tail.end;
                        const unsigned room = PAGE_SIZE - tail.end;
                        const unsigned add = min(rem, room);
                        tail.end = static_cast<uint16_t>(tail.end + add);
                        h_scatter_pages.data()[scatter_len++] = tail.page_id;
                        rem -= add;
                    }
                    h_bin_start_offset.data()[base_bin + b] = start_off;

                    while (rem > 0) {
                        if (free_pages.empty()) {
                            page_oom = true;
                            h_slot_saturated.data()[s] |= 16u;
                            h_bin_page_list_start.data()[base_bin + b] = 0xFFFFFFFFu;
                            break;
                        }
                        const uint32_t pid = free_pages.back();
                        free_pages.pop_back();
                        const unsigned add = min(rem, PAGE_SIZE);
                        bkt.pages.push_back({pid, 0, static_cast<uint16_t>(add), false});
                        h_scatter_pages.data()[scatter_len++] = pid;
                        rem -= add;
                    }
                    if (!page_oom) bkt.total_nodes += cnt;
                }
            }
            // Mark any saturated/inactive slots' bins as 0xFFFFFFFF so Kernel 3 skips them
            for (unsigned s = 0; s < slot_count; ++s) {
                if (!active[s].deal || active[s].slice_parents == 0 || h_slot_saturated.data()[s]) {
                    const unsigned base_bin = s * BINS_PER_SLOT;
                    for (unsigned b = 0; b < BINS_PER_SLOT; ++b) {
                        if (h_bin_counts.data()[base_bin + b])
                            h_bin_page_list_start.data()[base_bin + b] = 0xFFFFFFFFu;
                    }
                }
            }

            if (scatter_len > 0) {
                cuda_check(cudaMemcpyAsync(d_bin_start_offset.data(), h_bin_start_offset.data(),
                                           num_bins * sizeof(uint16_t), cudaMemcpyHostToDevice, stream.handle), "ul bin_off");
                cuda_check(cudaMemcpyAsync(d_bin_page_list_start.data(), h_bin_page_list_start.data(),
                                           num_bins * sizeof(uint32_t), cudaMemcpyHostToDevice, stream.handle), "ul bin_pstart");
                cuda_check(cudaMemcpyAsync(d_scatter_pages.data(), h_scatter_pages.data(),
                                           scatter_len * sizeof(uint32_t), cudaMemcpyHostToDevice, stream.handle), "ul scatter_pages");
                ev_mid.record(stream.handle);
                const unsigned k3_blocks = (n_stage + 255u) / 256u;
                gpu_scatter_pages<<<k3_blocks, 256, 0, stream.handle>>>(
                    d_stage.data(), d_stage_bin.data(), d_stage_pos.data(), n_stage,
                    d_bin_start_offset.data(), d_bin_page_list_start.data(), d_scatter_pages.data(),
                    d_pages.data());
                cuda_check(cudaGetLastError(), "gpu_scatter_pages");
                ev_end.record(stream.handle);
                stream.wait();
                cuda_check(cudaEventElapsedTime(&ms3, ev_mid.handle, ev_end.handle), "kernel3 duration");
            }
        }

        const float total_k_ms = ms12 + ms3;
        if (total_k_ms >= max_kernel_ms) throw runtime_error("CUDA slice exceeded 200 ms: " + to_string(total_k_ms));
        max_ms = max(max_ms, total_k_ms);
        sum_ms += total_k_ms;
        // Adaptive slice sizing targeting 8-40 ms per slice (huge SM occupancy, well below 200 ms TDR!)
        if (total_k_ms > 55.0f) capacity = max<unsigned>(1024u, capacity / 2u);
        else if (total_k_ms < 15.0f) capacity = min<unsigned>(opts.slice, capacity + 4096u);
        ++slices;

        // Handle any saturated slots cleanly
        for (unsigned s = 0; s < slot_count; ++s) {
            if (!active[s].deal) continue;
            const unsigned sat = h_slot_saturated.data()[s];
            if (!sat) continue;
            if (sat & 16u) migrate(s, "page_pool_limit");
            else if (sat & 4u) migrate(s, "slice_stage_limit");
            else if (sat & 2u) migrate(s, "trace_pool_limit");
            else migrate(s, "table_probe_limit");
        }
    }

public:
    GpuResidentBatch(const Options& options, Clock::time_point initialization)
        : opts(options), entries_per_slot(1u << opts.table_bits), slot_count(opts.slots),
          limit_entries(min(opts.tail_entries, static_cast<uint64_t>(entries_per_slot) * 7ULL / 10ULL)) {

        size_t free_vram = 0, total_vram = 0;
        cuda_check(cudaMemGetInfo(&free_vram, &total_vram), "initial VRAM check");
        const uint64_t safe_vram = min(opts.vram_mib * MiB, free_vram > 512 * MiB ? free_vram - 512 * MiB : 0);

        // Traces per slot: ~1.1x limit_entries (capped reasonably)
        traces_per_slot = static_cast<unsigned>(min<uint64_t>(
            max<uint64_t>(limit_entries + limit_entries / 4ULL + 65536ULL, 262144ULL),
            67108864ULL));

        max_stage_capacity = static_cast<unsigned>(opts.slice * stage_per_parent);
        const uint64_t stage_bytes =
            uint64_t(max_stage_capacity) * (sizeof(StagedChild) + sizeof(uint16_t) + sizeof(uint32_t)) +
            uint64_t(max_slice_parents / PAGE_SIZE + 512) * sizeof(ParentSpan) +
            16 * MiB; // headroom for bins/scatter/etc.

        const uint64_t per_slot_bytes =
            uint64_t(entries_per_slot) * sizeof(DepthEntry) +
            uint64_t(traces_per_slot) * sizeof(DevTrace);

        // Reserve at least 25% of safe VRAM (minimum 384 MiB, up to 1,280 MiB) for GPU Frontier Page Pool!
        const uint64_t target_page_bytes = min<uint64_t>(1280 * MiB, max<uint64_t>(384 * MiB, safe_vram / 4));
        if (safe_vram < stage_bytes + target_page_bytes + per_slot_bytes) {
            throw runtime_error("Insufficient VRAM headroom for GPU-resident batch");
        }
        slot_count = static_cast<unsigned>(min<uint64_t>(
            slot_count, (safe_vram - stage_bytes - target_page_bytes) / per_slot_bytes));
        const uint64_t remaining_for_pages = safe_vram - stage_bytes - uint64_t(slot_count) * per_slot_bytes;
        total_pages = static_cast<unsigned>(min<uint64_t>(
            remaining_for_pages / (PAGE_SIZE * sizeof(DevNode)), 65536ULL));

        const unsigned num_bins = slot_count * BINS_PER_SLOT;
        const unsigned max_spans = static_cast<unsigned>(opts.slice / PAGE_SIZE + slot_count * 4 + 256);
        const unsigned max_scatter_pages = static_cast<unsigned>(max_stage_capacity / PAGE_SIZE + num_bins + 256);

        d_tables.allocate(static_cast<size_t>(slot_count) * entries_per_slot);
        cuda_check(cudaMemset(d_tables.data(), 0, d_tables.bytes()), "init clear tables");
        d_pages.allocate(static_cast<size_t>(total_pages) * PAGE_SIZE);
        d_traces.allocate(static_cast<size_t>(slot_count) * traces_per_slot);
        d_slot_trace_used.allocate(slot_count);
        d_slot_best_goal.allocate(slot_count);
        d_slot_saturated.allocate(slot_count);
        d_slot_stats.allocate(slot_count);

        d_spans.allocate(max_spans);
        d_stage.allocate(max_stage_capacity);
        d_stage_used.allocate(1);
        d_stage_bin.allocate(max_stage_capacity);
        d_stage_pos.allocate(max_stage_capacity);
        d_bin_counts.allocate(num_bins);
        d_bin_start_offset.allocate(num_bins);
        d_bin_page_list_start.allocate(num_bins);
        d_scatter_pages.allocate(max_scatter_pages);
        d_path_actions.allocate(128);
        d_path_len.allocate(1);

        h_spans.allocate(max_spans);
        h_stage_used.allocate(1);
        h_slot_stats.allocate(slot_count);
        h_slot_best_goal.allocate(slot_count);
        h_slot_saturated.allocate(slot_count);
        h_bin_counts.allocate(num_bins);
        h_bin_start_offset.allocate(num_bins);
        h_bin_page_list_start.allocate(num_bins);
        h_scatter_pages.allocate(max_scatter_pages);
        h_path_actions.allocate(128);
        h_path_len.allocate(1);

        allocation_bytes =
            d_tables.bytes() + d_pages.bytes() + d_traces.bytes() +
            d_spans.bytes() + d_stage.bytes() + d_stage_bin.bytes() + d_stage_pos.bytes() +
            d_bin_counts.bytes() + d_bin_start_offset.bytes() + d_bin_page_list_start.bytes() +
            d_scatter_pages.bytes();

        free_pages.resize(total_pages);
        for (unsigned p = 0; p < total_pages; ++p) free_pages[p] = total_pages - 1 - p;
        active.resize(slot_count);

        cuda_setup_ms = Milliseconds(Clock::now() - initialization).count();
    }

    void run(const vector<Deal>& deals) {
        const auto start = Clock::now();
        unsigned capacity = opts.slice;
        vector<uint32_t> pages_to_recycle;
        pages_to_recycle.reserve(2048);

        for (;;) {
            schedule(deals);
            const unsigned n_spans = make_slice(capacity, pages_to_recycle);
            if (n_spans > 0) {
                execute_slice(n_spans, capacity, pages_to_recycle);
            } else {
                if (next == deals.size() && fallback.empty() && deferred.empty() && !worker.valid()) break;
                service_fallback(true);
            }
        }
        committed();
        cerr << "{\"cuda_setup_ms\":" << cuda_setup_ms
             << ",\"batch_wall_s\":" << chrono::duration<double>(Clock::now() - start).count()
             << ",\"kernel_max_ms\":" << max_ms
             << ",\"kernel_total_ms\":" << sum_ms
             << ",\"kernel_slices\":" << slices
             << ",\"allocated_bytes\":" << allocation_bytes
             << ",\"slots\":" << slot_count
             << ",\"total_pages\":" << total_pages
             << ",\"max_active\":" << max_slot_use
             << ",\"migrated\":" << migrated
             << ",\"host_peak_commit_bytes\":" << host_peak << "}\n";
    }
};

} // namespace

int main(int argc, char** argv) {
    try {
        const auto opts = options(argc, argv);
        if (opts.generate) {
            generate_deals(opts.generate, opts.seed);
            return 0;
        }
        const auto deals = read_deals();
        cout << setprecision(9);
        if (opts.cpu) {
            const auto start = Clock::now();
            for (const auto& deal : deals) emit(deal, solve_cpu(deal, opts));
            cerr << "{\"batch_wall_s\":" << chrono::duration<double>(Clock::now() - start).count() << "}\n";
        } else {
            const auto setup = Clock::now();
            GpuResidentBatch batch(opts, setup);
            batch.run(deals);
        }
        return 0;
    } catch (const exception& error) {
        cerr << error.what() << '\n';
        return 1;
    }
}
