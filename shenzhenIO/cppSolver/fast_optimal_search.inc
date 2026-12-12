// High-throughput CPU optimal-route prover:
//   - Pure POD FastState transitions (fast_state.inc)
//   - 16-byte/slot sharded flat open-addressing depth table (121-bit hash + 7-bit depth)
//   - Fast POD Stage-1 upper-bound search
//   - Persistent thread-pool (f, g)-Bucketed Level-Synchronous A* with consistent lower bound

#include "fast_state.inc"

namespace fast_solver {

class SpinLock {
    atomic<uint8_t> flag{0};

public:
    inline void lock() {
        int spins = 0;
        while (true) {
            if (flag.exchange(1, memory_order_acquire) == 0) return;
            while (flag.load(memory_order_relaxed) != 0) {
                if (++spins < 64) {
#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
                    _mm_pause();
#elif defined(__x86_64__) || defined(__i386__)
                    __builtin_ia32_pause();
#endif
                } else {
                    this_thread::yield();
                }
            }
        }
    }

    inline void unlock() {
        flag.store(0, memory_order_release);
    }
};

struct SpinGuard {
    SpinLock& lk;
    explicit inline SpinGuard(SpinLock& l) : lk(l) { lk.lock(); }
    inline ~SpinGuard() { lk.unlock(); }
    SpinGuard(const SpinGuard&) = delete;
    SpinGuard& operator=(const SpinGuard&) = delete;
};

class FlatDepthTable {
    static constexpr size_t NUM_SHARDS = 1024;
    static constexpr size_t SHARD_SHIFT = 10;
    static constexpr size_t SHARD_MASK = NUM_SHARDS - 1;
    static constexpr uint64_t DEPTH_MASK = 0x7Full;
    static constexpr uint64_t HASH2_MASK = ~DEPTH_MASK;

    struct Slot {
        uint64_t h1;
        uint64_t h2_depth; // bottom 7 bits: depth + 1 (0 = empty, 1..127 = depth 0..126)
    };

    struct alignas(64) Shard {
        SpinLock lock;
        vector<Slot> slots;
        size_t count = 0;

        void grow() {
            const size_t next_cap = slots.empty() ? 16 : slots.size() * 2;
            vector<Slot> next(next_cap, Slot{0, 0});
            const size_t mask = next_cap - 1;
            for (const auto& s : slots) {
                if (s.h2_depth == 0) continue;
                size_t idx = (s.h1 >> SHARD_SHIFT) & mask;
                while (next[idx].h2_depth != 0) idx = (idx + 1) & mask;
                next[idx] = s;
            }
            slots.swap(next);
        }
    };

    array<Shard, NUM_SHARDS> shards;

    static uint64_t encode_depth(int depth) {
        if (depth < 0) return 1;
        if (depth >= 126) return 127;
        return static_cast<uint64_t>(depth + 1);
    }

public:
    bool admit(Hash128 h, int depth) {
        auto& shard = shards[h.h1 & SHARD_MASK];
        const uint64_t h2_key = h.h2 & HASH2_MASK;
        const uint64_t enc = encode_depth(depth);
        SpinGuard guard(shard.lock);
        if (shard.count * 10 >= shard.slots.size() * 7) {
            shard.grow();
        }
        const size_t mask = shard.slots.size() - 1;
        size_t idx = (h.h1 >> SHARD_SHIFT) & mask;
        while (true) {
            auto& slot = shard.slots[idx];
            if (slot.h2_depth == 0) {
                slot.h1 = h.h1;
                slot.h2_depth = h2_key | enc;
                ++shard.count;
                return true;
            }
            if (slot.h1 == h.h1 && (slot.h2_depth & HASH2_MASK) == h2_key) {
                const uint64_t prev = slot.h2_depth & DEPTH_MASK;
                if (prev <= enc) return false;
                slot.h2_depth = h2_key | enc;
                return true;
            }
            idx = (idx + 1) & mask;
        }
    }

    bool is_current(Hash128 h, int depth) {
        auto& shard = shards[h.h1 & SHARD_MASK];
        const uint64_t h2_key = h.h2 & HASH2_MASK;
        const uint64_t enc = encode_depth(depth);
        SpinGuard guard(shard.lock);
        if (shard.slots.empty()) return false;
        const size_t mask = shard.slots.size() - 1;
        size_t idx = (h.h1 >> SHARD_SHIFT) & mask;
        while (true) {
            const auto& slot = shard.slots[idx];
            if (slot.h2_depth == 0) return false;
            if (slot.h1 == h.h1 && (slot.h2_depth & HASH2_MASK) == h2_key) {
                return (slot.h2_depth & DEPTH_MASK) == enc;
            }
            idx = (idx + 1) & mask;
        }
    }

    uint64_t size() {
        uint64_t total = 0;
        for (auto& shard : shards) {
            SpinGuard guard(shard.lock);
            total += shard.count;
        }
        return total;
    }

    vector<HandoffHashEntry> handoff_entries() {
        vector<HandoffHashEntry> entries;
        entries.reserve(size());
        for (const auto& shard : shards) {
            for (const auto& slot : shard.slots) {
                if (slot.h2_depth) entries.push_back({slot.h1, slot.h2_depth});
            }
        }
        return entries;
    }

    void release() {
        for (auto& shard : shards) {
            vector<Slot>().swap(shard.slots);
            shard.count = 0;
        }
    }
};

struct FrontierNode {
    PackedBoard board;
    uint64_t trace;
};

struct FastPriorityNode {
    PackedBoard board;
    int priority;
    int depth;
    uint64_t trace;

    bool operator<(const FastPriorityNode& other) const {
        if (priority != other.priority) return priority > other.priority;
        return trace > other.trace;
    }
};

// Persistent worker pool for low-overhead parallel layer execution.
class LayerThreadPool {
    int num_workers = 1;
    vector<thread> threads;
    mutex lock;
    condition_variable cv_work;
    condition_variable cv_done;
    function<void(int)> current_task;
    uint64_t generation = 0;
    int remaining = 0;
    bool stopping = false;
    exception_ptr worker_error;

public:
    explicit LayerThreadPool(int cores) : num_workers(cores > 1 ? cores : 1) {}

    ~LayerThreadPool() {
        stop();
    }

    void ensure_started() {
        if (num_workers <= 1 || !threads.empty()) return;
        threads.reserve(num_workers - 1);
        for (int id = 1; id < num_workers; ++id) {
            try {
                threads.emplace_back([this, id] { worker_loop(id); });
            } catch (const system_error&) {
                break;
            } catch (const bad_alloc&) {
                break;
            }
        }
        num_workers = static_cast<int>(threads.size()) + 1;
    }

    int worker_count() const { return num_workers; }

    void run(const function<void(int)>& fn) {
        ensure_started();
        if (threads.empty()) {
            fn(0);
            return;
        }
        {
            lock_guard guard(lock);
            current_task = fn;
            worker_error = nullptr;
            remaining = static_cast<int>(threads.size());
            ++generation;
        }
        cv_work.notify_all();
        exception_ptr main_error;
        try {
            fn(0);
        } catch (...) {
            main_error = current_exception();
        }
        {
            unique_lock guard(lock);
            cv_done.wait(guard, [&] { return remaining == 0; });
            if (!main_error && worker_error) main_error = worker_error;
        }
        if (main_error) rethrow_exception(main_error);
    }

    void stop() {
        if (threads.empty()) return;
        {
            lock_guard guard(lock);
            stopping = true;
            ++generation;
        }
        cv_work.notify_all();
        for (auto& t : threads) {
            if (t.joinable()) t.join();
        }
        threads.clear();
    }

private:
    void worker_loop(int id) {
        uint64_t seen_gen = 0;
        while (true) {
            function<void(int)> task;
            {
                unique_lock guard(lock);
                cv_work.wait(guard, [&] { return stopping || generation != seen_gen; });
                if (stopping) return;
                seen_gen = generation;
                task = current_task;
            }
            exception_ptr err;
            try {
                task(id);
            } catch (...) {
                err = current_exception();
            }
            {
                lock_guard guard(lock);
                if (err && !worker_error) worker_error = err;
                if (--remaining == 0) cv_done.notify_one();
            }
        }
    }
};

inline int fast_first_score(const FastState& s, int depth) {
    return depth + fast_first_heuristic(s) * (s.live ? 2 : 1);
}

// Fast POD Phase-1 solvability judge (Winnability-Preserving Search):
// Uses Blake & Gent (2026) Type-1 safe commits (fast_winnability_commit) and
// immediate dead-end pruning (fast_blocked_without_buffer) to decide solvability
// as fast as possible. On solvable deals it also returns a legal fallback path
// and upper bound U for Phase-2 optimal proving; on unsolvable deals it proves
// NO_SOLUTION without entering Phase 2.
inline SearchResult fast_first_search(const State& initial_state, int cores, Clock::time_point start,
                                      const SearchControl& control, int switch_ms,
                                      ShenzhenFoundSolution* first_solution = nullptr) {
    FastState initial = to_fast_state(initial_state);
    const bool live = initial.live != 0;

    SearchResult result;
    if (control.memory_exceeded()) {
        result.status = SHENZHEN_MEMORY_LIMIT;
        return result;
    }

    const bool adaptive = cores > 1;
    vector<vector<SearchTrace>> traces(adaptive ? cores + 1 : 1);
    traces.front().push_back({});

    FastAction committed[48];
    const int init_commits = fast_reduce_winnable(initial, committed);
    uint64_t root_trace = 0;
    for (int k = 0; k < init_commits; ++k) {
        const uint64_t next_tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
        traces.front().push_back({root_trace, {committed[k].from, committed[k].to, committed[k].count}});
        root_trace = next_tid;
    }

    if (fast_is_goal(initial)) {
        result.status = SHENZHEN_SOLVED;
        result.hash_entries = 1;
        build_path(root_trace, traces, result.path);
        if (first_solution) *first_solution = measure_solution(start, 1, result.path.size(), control.phase_memory);
        return result;
    }
    if (fast_blocked_without_buffer(initial)) {
        result.status = SHENZHEN_NO_SOLUTION;
        result.hash_entries = 1;
        result.work.pruned = 1;
        return result;
    }

    FlatDepthTable seen;
    priority_queue<FastPriorityNode> frontier;
    seen.admit(fast_canonical_hash(initial), 0);
    frontier.push({fast_pack_raw(initial), fast_first_score(initial, init_commits), init_commits, root_trace});

    const auto threshold = start + chrono::milliseconds(switch_ms);
    FastState state, child;
    FastAction actions[256];
    uint64_t examined = 0;

    while (!frontier.empty()) {
        if ((examined & 511) == 0) {
            const int interruption = control.interrupt();
            if (interruption != SHENZHEN_SOLVED) {
                result.status = interruption;
                break;
            }
            if (control.memory_exceeded()) {
                result.status = SHENZHEN_MEMORY_LIMIT;
                break;
            }
            if (adaptive && frontier.size() >= static_cast<size_t>(cores) && Clock::now() >= threshold) {
                result.switched_ms = chrono::duration<double, milli>(Clock::now() - start).count();

                // Parallel work-stealing solvability judge using the shared FlatDepthTable
                struct alignas(64) FastWorker {
                    mutex lock;
                    priority_queue<FastPriorityNode> queue;
                    Counters work;
                };
                vector<FastWorker> workers(cores);
                const size_t pending = frontier.size();
                for (size_t i = 0; !frontier.empty(); ++i) {
                    workers[i % cores].queue.push(frontier.top());
                    frontier.pop();
                }
                atomic<size_t> outstanding{pending};
                atomic<int> status{-1};
                uint64_t winning_trace = 0;
                exception_ptr failure;
                mutex failure_lock;

                auto finish = [&](int outcome) {
                    int expected = -1;
                    return status.compare_exchange_strong(expected, outcome);
                };

                auto run_worker = [&](int owner) {
                    try {
                        auto& worker = workers[owner];
                        auto& my_traces = traces[owner + 1];
                        vector<FastPriorityNode> children;
                        children.reserve(32);
                        FastState wstate, wchild;
                        FastAction wactions[256];
                        FastAction wcommitted[48];
                        uint64_t wexamined = 0;

                        while (status.load(memory_order_relaxed) < 0) {
                            if ((wexamined & 511) == 0) {
                                const int inter = control.interrupt(owner == 0);
                                if (inter != SHENZHEN_SOLVED) {
                                    finish(inter);
                                    break;
                                }
                                if (owner == 0 && control.memory_exceeded()) {
                                    finish(SHENZHEN_MEMORY_LIMIT);
                                    break;
                                }
                            }
                            optional<FastPriorityNode> current;
                            for (int offset = 0; offset < cores && !current; ++offset) {
                                auto& source = workers[(owner + offset) % cores];
                                unique_lock lock(source.lock, defer_lock);
                                if (!offset) lock.lock();
                                else if (!lock.try_lock()) continue;
                                if (source.queue.size() > static_cast<size_t>(offset != 0)) {
                                    current = source.queue.top();
                                    source.queue.pop();
                                }
                            }
                            if (!current) {
                                if (outstanding.load(memory_order_acquire) == 0) {
                                    finish(SHENZHEN_NO_SOLUTION);
                                    break;
                                }
                                this_thread::sleep_for(chrono::microseconds(100));
                                continue;
                            }
                            ++wexamined;
                            worker.work.max_depth = max(worker.work.max_depth, static_cast<uint32_t>(current->depth));
                            fast_unpack(current->board, live, wstate);

                            children.clear();
                            ++worker.work.expanded;
                            const int n_moves = fast_generate_moves(wstate, wactions);
                            for (int i = 0; i < n_moves; ++i) {
                                if (status.load(memory_order_relaxed) >= 0) break;
                                ++worker.work.generated;
                                const int n_comm = fast_apply_move_winnable(wstate, wactions[i], wchild, wcommitted);
                                const int next_depth = current->depth + 1 + n_comm;

                                if (fast_is_goal(wchild)) {
                                    uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | (owner + 1);
                                    my_traces.push_back({current->trace, {wactions[i].from, wactions[i].to, wactions[i].count}});
                                    for (int k = 0; k < n_comm; ++k) {
                                        const uint64_t next_tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | (owner + 1);
                                        my_traces.push_back({tid, {wcommitted[k].from, wcommitted[k].to, wcommitted[k].count}});
                                        tid = next_tid;
                                    }
                                    if (finish(SHENZHEN_SOLVED)) {
                                        winning_trace = tid;
                                        if (first_solution) {
                                            *first_solution = measure_solution(start, seen.size(), next_depth, control.phase_memory);
                                        }
                                    }
                                    break;
                                }
                                if (!seen.admit(fast_canonical_hash(wchild), 0)) {
                                    ++worker.work.hits;
                                    continue;
                                }
                                if (fast_blocked_without_buffer(wchild)) {
                                    ++worker.work.pruned;
                                    continue;
                                }
                                uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | (owner + 1);
                                my_traces.push_back({current->trace, {wactions[i].from, wactions[i].to, wactions[i].count}});
                                for (int k = 0; k < n_comm; ++k) {
                                    const uint64_t next_tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | (owner + 1);
                                    my_traces.push_back({tid, {wcommitted[k].from, wcommitted[k].to, wcommitted[k].count}});
                                    tid = next_tid;
                                }
                                children.push_back({fast_pack_raw(wchild), fast_first_score(wchild, next_depth), next_depth, tid});
                            }
                            if (!children.empty() && status.load(memory_order_relaxed) < 0) {
                                outstanding.fetch_add(children.size(), memory_order_relaxed);
                                lock_guard lock(worker.lock);
                                for (const auto& c : children) worker.queue.push(c);
                            }
                            outstanding.fetch_sub(1, memory_order_release);
                        }
                    } catch (const bad_alloc&) {
                        finish(SHENZHEN_MEMORY_LIMIT);
                    } catch (...) {
                        lock_guard lock(failure_lock);
                        if (!failure) failure = current_exception();
                        finish(SHENZHEN_ERROR);
                    }
                };

                vector<thread> wthreads;
                try {
                    for (int i = 1; i < cores; ++i) wthreads.emplace_back(run_worker, i);
                    run_worker(0);
                } catch (...) {
                    finish(SHENZHEN_ERROR);
                    for (auto& t : wthreads) t.join();
                    throw;
                }
                for (auto& t : wthreads) t.join();
                control.sample_memory();
                if (failure) rethrow_exception(failure);

                result.workers = cores;
                result.status = status.load();
                if (result.status == SHENZHEN_SOLVED) build_path(winning_trace, traces, result.path);
                for (const auto& w : workers) result.work += w.work;
                result.hash_entries = seen.size();
                return result;
            }
        }
        ++examined;

        const auto current = frontier.top();
        frontier.pop();
        result.work.max_depth = max(result.work.max_depth, static_cast<uint32_t>(current.depth));
        fast_unpack(current.board, live, state);

        ++result.work.expanded;
        const int n_moves = fast_generate_moves(state, actions);
        bool solved_here = false;
        for (int i = 0; i < n_moves; ++i) {
            ++result.work.generated;
            const int n_comm = fast_apply_move_winnable(state, actions[i], child, committed);
            const int next_depth = current.depth + 1 + n_comm;

            if (fast_is_goal(child)) {
                uint64_t tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
                traces.front().push_back({current.trace, {actions[i].from, actions[i].to, actions[i].count}});
                for (int k = 0; k < n_comm; ++k) {
                    const uint64_t next_tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
                    traces.front().push_back({tid, {committed[k].from, committed[k].to, committed[k].count}});
                    tid = next_tid;
                }
                if (first_solution) *first_solution = measure_solution(start, seen.size(), next_depth, control.phase_memory);
                result.status = SHENZHEN_SOLVED;
                build_path(tid, traces, result.path);
                solved_here = true;
                break;
            }
            if (!seen.admit(fast_canonical_hash(child), 0)) {
                ++result.work.hits;
                continue;
            }
            if (fast_blocked_without_buffer(child)) {
                ++result.work.pruned;
                continue;
            }
            uint64_t tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
            traces.front().push_back({current.trace, {actions[i].from, actions[i].to, actions[i].count}});
            for (int k = 0; k < n_comm; ++k) {
                const uint64_t next_tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
                traces.front().push_back({tid, {committed[k].from, committed[k].to, committed[k].count}});
                tid = next_tid;
            }
            frontier.push({fast_pack_raw(child), fast_first_score(child, next_depth), next_depth, tid});
        }
        if (solved_here) break;
    }
    control.sample_memory();
    result.hash_entries = seen.size();
    return result;
}

// Fast Bucketed Level-Synchronous A* optimal prover.
// Expands states in increasing order of f = g + h_lb(s), and within each f by g = 0..f.
// Because h_lb(s) is provably admissible and consistent:
//   - No state with f > L* is ever expanded.
//   - The first goal generated while expanding f_cur has g == f_cur == L*, proving optimality immediately.
//   - Every (f, g) layer is a flat array expanded in parallel with zero queue locks.
inline int fast_prove_optimal(const State& initial_state, int cores, const SearchControl& control,
                              vector<Move>& best_path, ShenzhenSearchDetails& details,
                              uint64_t* hash_entries, SolutionTrace* timeline, Counters* stats = nullptr,
                              const ShenzhenSolveOptions* options = nullptr, ShenzhenHybridStats* hybrid = nullptr) {
    const auto proof_start = Clock::now();
    constexpr uint32_t default_handoff_frontier = 24576;
    constexpr uint32_t default_handoff_expanded = 160000;
    const bool low = options && options->memory_preset == SHENZHEN_MEM_LOW;
    FastState initial = to_fast_state(initial_state);
    FastAction init_committed[4];
    const int init_commits = fast_reduce_optimal(initial, init_committed);
    const bool live = initial.live != 0;

    if (control.memory_exceeded()) return SHENZHEN_MEMORY_LIMIT;

    const size_t init_best = best_path.size();
    if (fast_is_goal(initial)) {
        if (static_cast<size_t>(init_commits) < init_best) {
            vector<vector<SearchTrace>> init_traces(1);
            init_traces.front().push_back({});
            uint64_t tid = 0;
            for (int k = 0; k < init_commits; ++k) {
                const uint64_t next_tid = static_cast<uint64_t>(init_traces.front().size()) << trace_worker_bits;
                init_traces.front().push_back({tid, {init_committed[k].from, init_committed[k].to, init_committed[k].count}});
                tid = next_tid;
            }
            vector<Move> shorter;
            build_path(tid, init_traces, shorter);
            best_path.swap(shorter);
            ++details.refinement_solutions;
            if (timeline) {
                timeline->solutions.push_back(measure_solution(
                    timeline->start, timeline->first_hash_entries + 1, static_cast<size_t>(init_commits), control.phase_memory));
            }
        }
        if (hash_entries) *hash_entries = 1;
        return SHENZHEN_SOLVED;
    }

    const int init_h = fast_lower_bound(initial);
    const int init_f = init_commits + init_h;
    if (init_best == 0 || static_cast<size_t>(init_f) >= init_best || fast_blocked_without_buffer(initial)) {
        if (hash_entries) *hash_entries = 1;
        return SHENZHEN_SOLVED;
    }
    if (init_best > 126) {
        return SHENZHEN_TIMED_OUT;
    }

    const int max_f = static_cast<int>(init_best);
    FlatDepthTable seen;
    vector<vector<FrontierNode>> global_buckets(static_cast<size_t>(max_f) * max_f);
    auto bucket_at = [&](int f, int g) -> vector<FrontierNode>& {
        return global_buckets[static_cast<size_t>(f) * max_f + g];
    };

    LayerThreadPool pool(cores);
    const int worker_slots = cores > 1 ? cores : 1;
    vector<vector<SearchTrace>> traces(worker_slots);
    traces.front().push_back({});
    uint64_t root_trace = 0;
    for (int k = 0; k < init_commits; ++k) {
        const uint64_t next_tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
        traces.front().push_back({root_trace, {init_committed[k].from, init_committed[k].to, init_committed[k].count}});
        root_trace = next_tid;
    }

    struct alignas(64) WorkerState {
        Counters work;
        // Indexed by [delta g (0 for deferred parents, 1..4 for children)][next f].
        array<vector<vector<FrontierNode>>, 5> out_by_dg;
    };
    vector<WorkerState> worker_states(worker_slots);
    for (auto& ws : worker_states) {
        for (int k = low ? 0 : 1; k <= 4; ++k) ws.out_by_dg[k].resize(max_f);
    }

    seen.admit(fast_canonical_hash(initial), init_commits);
    if (init_f < max_f) {
        bucket_at(init_f, init_commits).push_back({fast_pack_raw(initial), root_trace});
    }

    atomic<size_t> best_length{init_best};
    atomic<int> abort_status{-1}; // -1 = running, >= 0 = status code
    atomic<bool> found_optimal_in_f{false};
    mutex best_lock;
    optional<uint64_t> best_trace;

    auto release_pruned_buckets = [&](int from_f, int to_f_excl) {
        for (int f = from_f; f < to_f_excl; ++f) {
            for (int g = 0; g <= f; ++g) {
                vector<FrontierNode>().swap(bucket_at(f, g));
            }
        }
    };

    int known_upper = max_f;
    int final_status = SHENZHEN_SOLVED;
    bool handoff_attempted = !options || options->backend != SHENZHEN_BACKEND_CUDA_HYBRID;
    bool transferred = false;
    bool restart_cpu = false;
    uint64_t transferred_hashes = 0;
    uint64_t gpu_expanded = 0;
    ShenzhenHybridStats local_hybrid{};
    if (!hybrid) hybrid = &local_hybrid;

    try {
        for (int f_cur = init_f; f_cur < static_cast<int>(best_length.load(memory_order_relaxed)); ++f_cur) {
            if (abort_status.load(memory_order_relaxed) >= 0) break;

            for (int g_cur = 0; g_cur <= f_cur; ++g_cur) {
                if (abort_status.load(memory_order_relaxed) >= 0 || found_optimal_in_f.load(memory_order_relaxed)) {
                    break;
                }
                if (f_cur >= static_cast<int>(best_length.load(memory_order_relaxed))) break;

                auto& frontier = bucket_at(f_cur, g_cur);
                if (frontier.empty()) continue;

                const int inter = control.interrupt(true);
                if (inter != SHENZHEN_SOLVED) {
                    abort_status.store(inter, memory_order_relaxed);
                    break;
                }
                if (control.memory_exceeded()) {
                    abort_status.store(SHENZHEN_MEMORY_LIMIT, memory_order_relaxed);
                    break;
                }

                const size_t n_nodes = frontier.size();
                if (!handoff_attempted && n_nodes >= min<uint32_t>(
                        1024, options->handoff_frontier ? options->handoff_frontier : default_handoff_frontier) &&
                    control.deadline - Clock::now() >= chrono::milliseconds(120)) {
                    uint64_t expanded = 0;
                    for (const auto& ws : worker_states) expanded += ws.work.expanded;
                    const auto width = options->handoff_frontier ? options->handoff_frontier : default_handoff_frontier;
                    const auto volume = options->handoff_expanded ? options->handoff_expanded : default_handoff_expanded;
                    if (n_nodes >= width || (n_nodes >= 1024 && expanded >= volume)) {
                        handoff_attempted = true;
                        if (const auto prove = cuda_companion().prove) {
                            auto hashes = seen.handoff_entries();
                            vector<HandoffNode> nodes;
                            vector<HandoffBucket> buckets;
                            vector<uint64_t> prefix_ids;
                            const auto upper = static_cast<int>(best_length.load(memory_order_relaxed));
                            for (int f = f_cur; f < upper; ++f) {
                                for (int g = f == f_cur ? g_cur : 0; g <= f; ++g) {
                                    const auto& queued = bucket_at(f, g);
                                    if (queued.empty()) continue;
                                    if (queued.size() >= CPU_TRACE_BIT - nodes.size()) throw bad_alloc();
                                    buckets.push_back({static_cast<uint32_t>(f), static_cast<uint32_t>(g),
                                                       static_cast<uint32_t>(nodes.size()),
                                                       static_cast<uint32_t>(queued.size())});
                                    for (const auto& entry : queued) {
                                        HandoffNode wire{};
                                        memcpy(wire.board, entry.board.data(), sizeof(wire.board));
                                        wire.trace = CPU_TRACE_BIT | static_cast<uint32_t>(prefix_ids.size());
                                        prefix_ids.push_back(entry.trace);
                                        nodes.push_back(wire);
                                    }
                                }
                            }
                            struct TransferContext {
                                const SearchControl& control;
                                FlatDepthTable& seen;
                                vector<vector<FrontierNode>>& buckets;
                                vector<HandoffHashEntry>& hashes;
                                vector<HandoffNode>& nodes;
                                vector<HandoffBucket>& descriptors;
                                bool& transferred;
                            } ctx{control, seen, global_buckets, hashes, nodes, buckets, transferred};
                            transferred_hashes = hashes.size();
                            HandoffRequest request{
                                hashes.data(), nodes.data(), buckets.data(), static_cast<uint32_t>(hashes.size()),
                                static_cast<uint32_t>(nodes.size()), static_cast<uint32_t>(buckets.size()),
                                static_cast<uint32_t>(upper), live, options->memory_preset,
                                [](void* p) { return static_cast<TransferContext*>(p)->control.interrupt(true); },
                                [](void* p) {
                                    auto& c = *static_cast<TransferContext*>(p);
                                    c.control.sample_memory();
                                    c.seen.release();
                                    vector<vector<FrontierNode>>().swap(c.buckets);
                                    vector<HandoffHashEntry>().swap(c.hashes);
                                    vector<HandoffNode>().swap(c.nodes);
                                    vector<HandoffBucket>().swap(c.descriptors);
                                    c.transferred = true;
                                }, &ctx};
                            HandoffResult decoded{};
                            hybrid->cpu_pre_handoff_ms = chrono::duration<double, milli>(Clock::now() - proof_start).count();
                            const int status = prove(&request, &decoded, hybrid);
                            hybrid->gpu_max_kernel_ms = decoded.max_kernel_ms;
                            gpu_expanded = decoded.expanded;
                            control.sample_memory();
                            if (transferred) {
                                if (best_trace && status != SHENZHEN_CANCELLED) {
                                    vector<Move> shorter;
                                    build_path(*best_trace, traces, shorter);
                                    best_path.swap(shorter);
                                }
                                best_trace.reset();
                                if (decoded.length && status != SHENZHEN_CANCELLED) {
                                    const auto prefix = decoded.prefix & ~CPU_TRACE_BIT;
                                    vector<Move> joined;
                                    if ((decoded.prefix & CPU_TRACE_BIT) && prefix < prefix_ids.size() &&
                                        decoded.length <= size(decoded.suffix)) {
                                        build_path(prefix_ids[prefix], traces, joined);
                                    }
                                    if (!(decoded.prefix & CPU_TRACE_BIT) || prefix >= prefix_ids.size() ||
                                        joined.size() + decoded.length != decoded.upper ||
                                        decoded.upper >= best_path.size()) {
                                        restart_cpu = true;
                                    } else {
                                        for (unsigned i = 0; i < decoded.length; ++i) {
                                            const auto& action = decoded.suffix[i];
                                            joined.push_back(PackedAction{action.from, action.to, action.count}.move());
                                        }
                                        best_path.swap(joined);
                                        ++details.refinement_solutions;
                                        if (timeline) {
                                            timeline->solutions.push_back(measure_solution(
                                                timeline->start, timeline->first_hash_entries + hybrid->gpu_hash_entries,
                                                best_path.size(), control.phase_memory));
                                        }
                                    }
                                }
                                restart_cpu = restart_cpu || status == SHENZHEN_CUDA_FALLBACK;
                                abort_status.store(restart_cpu ? SHENZHEN_MEMORY_LIMIT : status, memory_order_relaxed);
                                break;
                            }
                            if (status == SHENZHEN_TIMED_OUT || status == SHENZHEN_CANCELLED) {
                                abort_status.store(status, memory_order_relaxed);
                                break;
                            }
                        }
                    }
                }
                atomic<size_t> next_idx{0};
                constexpr size_t CHUNK = 64;

                auto expand_range = [&](int owner, size_t start_i, size_t end_i) {
                    auto& ws = worker_states[owner];
                    auto& work = ws.work;
                    auto& my_traces = traces[owner];
                    auto& out_by_dg = ws.out_by_dg;
                    FastState state, child;
                    FastAction actions[256];
                    FastAction committed[4];
                    ParentCache pc;

                    for (size_t idx = start_i; idx < end_i; ++idx) {
                        if (abort_status.load(memory_order_relaxed) >= 0 ||
                            found_optimal_in_f.load(memory_order_relaxed)) {
                            return;
                        }
                        const size_t cur_best = best_length.load(memory_order_relaxed);
                        if (static_cast<size_t>(f_cur) >= cur_best) return;

                        const auto& node = frontier[idx];
                        fast_unpack(node.board, live, state);

                        // Compute per-column hashes once for parent; skip stale entries immediately.
                        const Hash128 parent_hash = fast_prepare_parent_hash(state, pc);
                        if (!seen.is_current(parent_hash, g_cur)) continue;

                        if (static_cast<uint32_t>(g_cur) > work.max_depth) {
                            work.max_depth = static_cast<uint32_t>(g_cur);
                        }

                        // Cache per-column lower bounds & suit_mask once for all children.
                        fast_prepare_parent_lb(state, pc);

                        ++work.expanded;
                        const int n_moves = fast_generate_moves(state, actions, pc.suit_mask);
                        int defer_f = max_f;
                        for (int m = 0; m < n_moves; ++m) {
                            ++work.generated;
                            uint16_t csuit[3] = {pc.suit_mask[0], pc.suit_mask[1], pc.suit_mask[2]};
                            uint8_t dirty_cols = 0;
                            const int n_comm = fast_apply_move_optimal_inc(
                                state, actions[m], child, committed, csuit, dirty_cols, pc.lowest, pc.limit);
                            const int child_g = g_cur + 1 + n_comm;

                            if (fast_is_goal(child)) {
                                uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                                my_traces.push_back({node.trace, {actions[m].from, actions[m].to, actions[m].count}});
                                for (int k = 0; k < n_comm; ++k) {
                                    const uint64_t next_tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                                    my_traces.push_back({tid, {committed[k].from, committed[k].to, committed[k].count}});
                                    tid = next_tid;
                                }
                                lock_guard guard(best_lock);
                                if (static_cast<size_t>(child_g) < best_length.load(memory_order_relaxed)) {
                                    best_trace = tid;
                                    best_length.store(static_cast<size_t>(child_g), memory_order_relaxed);
                                    ++details.refinement_solutions;
                                    if (timeline) {
                                        timeline->solutions.push_back(measure_solution(
                                            timeline->start, timeline->first_hash_entries + seen.size(),
                                            static_cast<size_t>(child_g), control.phase_memory));
                                    }
                                    if (child_g <= f_cur) {
                                        found_optimal_in_f.store(true, memory_order_relaxed);
                                        return;
                                    }
                                }
                                continue;
                            }

                            const size_t bound = best_length.load(memory_order_relaxed);
                            const int f_cap = static_cast<int>(min<size_t>(bound, static_cast<size_t>(max_f)));
                            if (child_g + 1 >= f_cap) continue;

                            // Stage A: O(1) incremental base lower bound (only dirty columns).
                            ChildLBState clb;
                            const int h_base = fast_base_lower_bound_inc(child, pc, dirty_cols, clb);
                            const int base_f = child_g + h_base;
                            if (base_f >= f_cap) continue;
                            if (low && base_f > f_cur) {
                                // A base-LB floor avoids the full bound until this child could fit.
                                defer_f = min(defer_f, base_f);
                                continue;
                            }

                            int next_f = 0;
                            if (low) {
                                next_f = child_g + fast_finish_lower_bound_inc(child, clb, csuit);
                                if (next_f >= f_cap) continue;
                                if (next_f > f_cur) {
                                    defer_f = min(defer_f, next_f);
                                    continue;
                                }
                            }

                            // Duplicate-first: reject ~70% duplicate children before expensive
                            // dead-end relaxation, ring packing, or static +1 fallback.
                            const Hash128 chash = fast_canonical_hash_inc(child, pc, dirty_cols);
                            if (!seen.admit(chash, child_g)) {
                                ++work.hits;
                                continue;
                            }
                            if (fast_blocked_without_buffer(child)) {
                                ++work.pruned;
                                continue;
                            }

                            // Stage B: cached exact ring packing + static +1 fallback (only on admitted states).
                            if (!low) next_f = child_g + fast_finish_lower_bound_inc(child, clb, csuit);
                            next_f = max(next_f, f_cur);
                            if (next_f >= f_cap) continue;

                            uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                            my_traces.push_back({node.trace, {actions[m].from, actions[m].to, actions[m].count}});
                            for (int k = 0; k < n_comm; ++k) {
                                const uint64_t next_tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                                my_traces.push_back({tid, {committed[k].from, committed[k].to, committed[k].count}});
                                tid = next_tid;
                            }
                            out_by_dg[1 + n_comm][next_f].push_back({fast_pack_raw(child), tid});
                        }
                        if (low && defer_f < static_cast<int>(best_length.load(memory_order_relaxed))) {
                            out_by_dg[0][defer_f].push_back(node);
                        }
                    }
                };

                if (n_nodes < 128 || cores <= 1) {
                    size_t pos = 0;
                    while (pos < n_nodes) {
                        const size_t end = min(pos + 256, n_nodes);
                        expand_range(0, pos, end);
                        pos = end;
                        if (abort_status.load(memory_order_relaxed) >= 0 ||
                            found_optimal_in_f.load(memory_order_relaxed)) {
                            break;
                        }
                        if ((pos & 2047) == 0) {
                            const int ci = control.interrupt(true);
                            if (ci != SHENZHEN_SOLVED) {
                                abort_status.store(ci, memory_order_relaxed);
                                break;
                            }
                            if (control.memory_exceeded()) {
                                abort_status.store(SHENZHEN_MEMORY_LIMIT, memory_order_relaxed);
                                break;
                            }
                        }
                    }
                } else {
                    pool.run([&](int owner) {
                        uint64_t chunks_done = 0;
                        while (true) {
                            if (abort_status.load(memory_order_relaxed) >= 0 ||
                                found_optimal_in_f.load(memory_order_relaxed)) {
                                return;
                            }
                            if ((chunks_done & 15) == 0) {
                                const int ci = control.interrupt(owner == 0);
                                if (ci != SHENZHEN_SOLVED) {
                                    abort_status.store(ci, memory_order_relaxed);
                                    return;
                                }
                                if (owner == 0 && control.memory_exceeded()) {
                                    abort_status.store(SHENZHEN_MEMORY_LIMIT, memory_order_relaxed);
                                    return;
                                }
                            }
                            const size_t begin = next_idx.fetch_add(CHUNK, memory_order_relaxed);
                            if (begin >= n_nodes) return;
                            const size_t end = min(begin + CHUNK, n_nodes);
                            expand_range(owner, begin, end);
                            ++chunks_done;
                        }
                    });
                }

                if (n_nodes >= 128) control.sample_memory();
                // Free the expanded layer immediately.
                vector<FrontierNode>().swap(frontier);

                const int cur_upper = static_cast<int>(min<size_t>(best_length.load(memory_order_relaxed), max_f));
                if (cur_upper < known_upper) {
                    release_pruned_buckets(cur_upper, known_upper);
                    known_upper = cur_upper;
                }

                // Merge thread-local outputs into global buckets for g_cur + 1 + k.
                const int active_workers = (n_nodes < 128 || cores <= 1) ? 1 : pool.worker_count();
                for (int w = 0; w < active_workers; ++w) {
                    auto& out_by_dg = worker_states[w].out_by_dg;
                    for (int k = low ? 0 : 1; k <= 4; ++k) {
                        const int target_g = g_cur + k;
                        for (int f = f_cur; f < known_upper; ++f) {
                            auto& src = out_by_dg[k][f];
                            if (src.empty()) continue;
                            if (target_g <= f) {
                                auto& dst = bucket_at(f, target_g);
                                if (dst.empty()) {
                                    dst.swap(src);
                                } else {
                                    dst.insert(dst.end(), src.begin(), src.end());
                                    src.clear();
                                }
                            } else {
                                src.clear();
                            }
                        }
                        for (int f = known_upper; f < max_f; ++f) {
                            if (!out_by_dg[k][f].empty()) vector<FrontierNode>().swap(out_by_dg[k][f]);
                        }
                    }
                }
            }

            if (found_optimal_in_f.load(memory_order_relaxed)) break;
        }
        const int aborted = abort_status.load(memory_order_relaxed);
        final_status = aborted >= 0 ? aborted : SHENZHEN_SOLVED;
    } catch (const bad_alloc&) {
        final_status = SHENZHEN_MEMORY_LIMIT;
    }

    control.sample_memory();
    pool.stop();

    Counters total_work;
    for (const auto& ws : worker_states) total_work += ws.work;
    total_work.expanded += gpu_expanded;
    details.refinement_max_depth = total_work.max_depth;
    if (stats) *stats = total_work;
    if (hash_entries) *hash_entries = transferred ? max(transferred_hashes, hybrid->gpu_hash_entries) : seen.size();

    if (best_trace && final_status != SHENZHEN_CANCELLED) {
        vector<Move> shorter;
        build_path(*best_trace, traces, shorter);
        best_path.swap(shorter);
    }
    if (restart_cpu && final_status != SHENZHEN_CANCELLED) {
        hybrid->gpu_fallback = 1;
        vector<vector<SearchTrace>>().swap(traces);
        vector<WorkerState>().swap(worker_states);
        const int interrupt = control.interrupt(true);
        if (interrupt != SHENZHEN_SOLVED) return interrupt;
        ShenzhenSolveOptions cpu = *options;
        cpu.backend = SHENZHEN_BACKEND_CPU;
        return fast_prove_optimal(initial_state, cores, control, best_path, details,
                                  hash_entries, timeline, stats, &cpu, hybrid);
    }
    return final_status;
}

} // namespace fast_solver
