// High-throughput CPU optimal-route prover:
//   - Pure POD FastState transitions (fast_state.inc)
//   - 16-byte/slot sharded flat open-addressing depth table (121-bit hash + 7-bit depth)
//   - Fast POD Stage-1 upper-bound search
//   - Persistent thread-pool (f, g)-Bucketed Level-Synchronous A* with consistent lower bound

#include "fast_state.inc"

namespace fast_solver {

class FlatDepthTable {
    static constexpr size_t NUM_SHARDS = 512;
    static constexpr size_t SHARD_MASK = NUM_SHARDS - 1;
    static constexpr uint64_t DEPTH_MASK = 0x7Full;
    static constexpr uint64_t HASH2_MASK = ~DEPTH_MASK;

    struct Slot {
        uint64_t h1;
        uint64_t h2_depth; // bottom 7 bits: depth + 1 (0 = empty, 1..127 = depth 0..126)
    };

    struct alignas(64) Shard {
        mutex lock;
        vector<Slot> slots;
        size_t count = 0;

        void grow() {
            const size_t next_cap = slots.empty() ? 64 : slots.size() * 2;
            vector<Slot> next(next_cap, Slot{0, 0});
            const size_t mask = next_cap - 1;
            for (const auto& s : slots) {
                if (s.h2_depth == 0) continue;
                size_t idx = (s.h1 >> 9) & mask;
                while (next[idx].h2_depth != 0) idx = (idx + 1) & mask;
                next[idx] = s;
            }
            slots.swap(next);
        }
    };

    array<Shard, NUM_SHARDS> shards;
    atomic<uint64_t> entries{0};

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
        lock_guard guard(shard.lock);
        if (shard.count * 10 >= shard.slots.size() * 7) {
            shard.grow();
        }
        const size_t mask = shard.slots.size() - 1;
        size_t idx = (h.h1 >> 9) & mask;
        while (true) {
            auto& slot = shard.slots[idx];
            if (slot.h2_depth == 0) {
                slot.h1 = h.h1;
                slot.h2_depth = h2_key | enc;
                ++shard.count;
                entries.fetch_add(1, memory_order_relaxed);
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
        lock_guard guard(shard.lock);
        if (shard.slots.empty()) return false;
        const size_t mask = shard.slots.size() - 1;
        size_t idx = (h.h1 >> 9) & mask;
        while (true) {
            const auto& slot = shard.slots[idx];
            if (slot.h2_depth == 0) return false;
            if (slot.h1 == h.h1 && (slot.h2_depth & HASH2_MASK) == h2_key) {
                return (slot.h2_depth & DEPTH_MASK) == enc;
            }
            idx = (idx + 1) & mask;
        }
    }

    uint64_t size() const {
        return entries.load(memory_order_relaxed);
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

// Fast POD Stage-1 search: finds an initial upper bound or proves NO_SOLUTION.
inline SearchResult fast_first_search(const State& initial_state, int cores, Clock::time_point start,
                                      const SearchControl& control, int switch_ms,
                                      ShenzhenFoundSolution* first_solution = nullptr) {
    FastState initial = to_fast_state(initial_state);
    fast_auto_reduce(initial);
    const bool live = initial.live != 0;

    SearchResult result;
    if (control.memory_exceeded()) {
        result.status = SHENZHEN_MEMORY_LIMIT;
        return result;
    }

    FlatDepthTable seen;
    priority_queue<FastPriorityNode> frontier;
    const bool adaptive = cores > 1;
    vector<vector<SearchTrace>> traces(adaptive ? cores + 1 : 1);
    traces.front().push_back({});

    seen.admit(fast_canonical_hash(initial), 0);
    frontier.push({fast_pack_raw(initial), fast_first_score(initial, 0), 0, 0});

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

                // Parallel work-stealing Stage-1 search using the shared FlatDepthTable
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
                            if (fast_is_goal(wstate)) {
                                if (finish(SHENZHEN_SOLVED)) {
                                    winning_trace = current->trace;
                                    if (first_solution) {
                                        *first_solution = measure_solution(start, seen.size(), current->depth);
                                    }
                                }
                                break;
                            }
                            if (fast_blocked_without_buffer(wstate)) {
                                ++worker.work.pruned;
                            } else {
                                children.clear();
                                ++worker.work.expanded;
                                const int n_moves = fast_generate_moves(wstate, wactions);
                                for (int i = 0; i < n_moves; ++i) {
                                    ++worker.work.generated;
                                    fast_apply_move(wstate, wactions[i], wchild);
                                    if (!seen.admit(fast_canonical_hash(wchild), 0)) {
                                        ++worker.work.hits;
                                        continue;
                                    }
                                    const uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | (owner + 1);
                                    my_traces.push_back({current->trace, {wactions[i].from, wactions[i].to, wactions[i].count}});
                                    const int next_depth = current->depth + 1;
                                    children.push_back({fast_pack_raw(wchild), fast_first_score(wchild, next_depth), next_depth, tid});
                                }
                                if (!children.empty()) {
                                    outstanding.fetch_add(children.size(), memory_order_relaxed);
                                    lock_guard lock(worker.lock);
                                    for (const auto& c : children) worker.queue.push(c);
                                }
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
        if (fast_is_goal(state)) {
            if (first_solution) *first_solution = measure_solution(start, seen.size(), current.depth);
            result.status = SHENZHEN_SOLVED;
            build_path(current.trace, traces, result.path);
            break;
        }
        if (fast_blocked_without_buffer(state)) {
            ++result.work.pruned;
            continue;
        }
        ++result.work.expanded;
        const int n_moves = fast_generate_moves(state, actions);
        for (int i = 0; i < n_moves; ++i) {
            ++result.work.generated;
            fast_apply_move(state, actions[i], child);
            if (!seen.admit(fast_canonical_hash(child), 0)) {
                ++result.work.hits;
                continue;
            }
            const uint64_t tid = static_cast<uint64_t>(traces.front().size()) << trace_worker_bits;
            traces.front().push_back({current.trace, {actions[i].from, actions[i].to, actions[i].count}});
            const int next_depth = current.depth + 1;
            frontier.push({fast_pack_raw(child), fast_first_score(child, next_depth), next_depth, tid});
        }
    }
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
                              uint64_t* hash_entries, SolutionTrace* timeline, Counters* stats = nullptr) {
    FastState initial = to_fast_state(initial_state);
    fast_auto_reduce(initial);
    const bool live = initial.live != 0;

    if (control.memory_exceeded()) return SHENZHEN_MEMORY_LIMIT;

    const int init_h = fast_lower_bound(initial);
    const size_t init_best = best_path.size();
    if (init_best == 0 || static_cast<size_t>(init_h) >= init_best || fast_blocked_without_buffer(initial)) {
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

    struct alignas(64) WorkerState {
        Counters work;
        vector<vector<FrontierNode>> out_by_f;
    };
    vector<WorkerState> worker_states(worker_slots);
    for (auto& ws : worker_states) ws.out_by_f.resize(max_f);

    seen.admit(fast_canonical_hash(initial), 0);
    if (init_h < max_f) {
        bucket_at(init_h, 0).push_back({fast_pack_raw(initial), 0});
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

    try {
        for (int f_cur = init_h; f_cur < static_cast<int>(best_length.load(memory_order_relaxed)); ++f_cur) {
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
                const int next_g = g_cur + 1;
                atomic<size_t> next_idx{0};
                constexpr size_t CHUNK = 64;

                auto expand_range = [&](int owner, size_t start_i, size_t end_i) {
                    auto& ws = worker_states[owner];
                    auto& work = ws.work;
                    auto& my_traces = traces[owner];
                    auto& out_by_f = ws.out_by_f;
                    FastState state, child;
                    FastAction actions[256];

                    for (size_t idx = start_i; idx < end_i; ++idx) {
                        if (abort_status.load(memory_order_relaxed) >= 0 ||
                            found_optimal_in_f.load(memory_order_relaxed)) {
                            return;
                        }
                        const size_t cur_best = best_length.load(memory_order_relaxed);
                        if (static_cast<size_t>(f_cur) >= cur_best) return;

                        const auto& node = frontier[idx];
                        fast_unpack(node.board, live, state);

                        // Skip stale entries if a strictly shorter path to this board was found earlier.
                        if (!seen.is_current(fast_canonical_hash(state), g_cur)) continue;

                        if (static_cast<uint32_t>(g_cur) > work.max_depth) {
                            work.max_depth = static_cast<uint32_t>(g_cur);
                        }

                        ++work.expanded;
                        const int n_moves = fast_generate_moves(state, actions);
                        for (int m = 0; m < n_moves; ++m) {
                            ++work.generated;
                            fast_apply_move(state, actions[m], child);

                            if (fast_is_goal(child)) {
                                const uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                                my_traces.push_back({node.trace, {actions[m].from, actions[m].to, actions[m].count}});
                                lock_guard guard(best_lock);
                                if (static_cast<size_t>(next_g) < best_length.load(memory_order_relaxed)) {
                                    best_trace = tid;
                                    best_length.store(static_cast<size_t>(next_g), memory_order_relaxed);
                                    ++details.refinement_solutions;
                                    if (timeline) {
                                        timeline->solutions.push_back(measure_solution(
                                            timeline->start, timeline->first_hash_entries + seen.size(),
                                            static_cast<size_t>(next_g)));
                                    }
                                    if (next_g <= f_cur) {
                                        found_optimal_in_f.store(true, memory_order_relaxed);
                                        return;
                                    }
                                }
                                continue;
                            }

                            const size_t bound = best_length.load(memory_order_relaxed);
                            const int h = fast_lower_bound(child);
                            const int next_f = next_g + h;
                            if (static_cast<size_t>(next_f) >= bound || next_f >= max_f) continue;

                            if (!seen.admit(fast_canonical_hash(child), next_g)) {
                                ++work.hits;
                                continue;
                            }
                            if (fast_blocked_without_buffer(child)) {
                                ++work.pruned;
                                continue;
                            }

                            const uint64_t tid = (static_cast<uint64_t>(my_traces.size()) << trace_worker_bits) | owner;
                            my_traces.push_back({node.trace, {actions[m].from, actions[m].to, actions[m].count}});
                            out_by_f[next_f].push_back({fast_pack_raw(child), tid});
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

                // Free the expanded layer immediately.
                vector<FrontierNode>().swap(frontier);

                const int cur_upper = static_cast<int>(min<size_t>(best_length.load(memory_order_relaxed), max_f));
                if (cur_upper < known_upper) {
                    release_pruned_buckets(cur_upper, known_upper);
                    known_upper = cur_upper;
                }

                // Merge thread-local outputs into global buckets for next_g.
                const int active_workers = (n_nodes < 128 || cores <= 1) ? 1 : pool.worker_count();
                for (int w = 0; w < active_workers; ++w) {
                    auto& out_by_f = worker_states[w].out_by_f;
                    for (int f = f_cur; f < known_upper; ++f) {
                        auto& src = out_by_f[f];
                        if (src.empty()) continue;
                        if (next_g <= f) {
                            auto& dst = bucket_at(f, next_g);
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
                        if (!out_by_f[f].empty()) vector<FrontierNode>().swap(out_by_f[f]);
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

    pool.stop();

    Counters total_work;
    for (const auto& ws : worker_states) total_work += ws.work;
    details.refinement_max_depth = total_work.max_depth;
    if (stats) *stats = total_work;
    if (hash_entries) *hash_entries = seen.size();

    if (best_trace && final_status != SHENZHEN_CANCELLED) {
        vector<Move> shorter;
        build_path(*best_trace, traces, shorter);
        best_path.swap(shorter);
    }
    return final_status;
}

} // namespace fast_solver
