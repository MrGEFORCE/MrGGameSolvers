// Compact graph search shared by the DLL and offline benchmark.

// 40 cards, eight column terminators, and three free-cell entries. Locked
// cells take the place of collected cards, so they fit in the same encoding.
using PackedBoard = array<uint8_t, 51>;

uint8_t card_code(const Card& card) {
    if (card.empty()) return 0;
    if (is_number_card(card)) {
        return static_cast<uint8_t>(9 * suits.find(get_suit(card)) + get_value(card));
    }
    if (card == "hua") return 31;
    if (card == "USED") return 32;
    return static_cast<uint8_t>(28 + (find(word_cards.begin(), word_cards.end(), card) - word_cards.begin()));
}

const Card& unpack_card(uint8_t code) {
    static const auto cards = [] {
        array<Card, 33> result;
        for (size_t suit = 0; suit < suits.size(); ++suit) {
            for (int rank = 1; rank <= 9; ++rank) {
                result[suit * 9 + rank] = string(1, suits[suit]) + char('0' + rank);
            }
        }
        copy(word_cards.begin(), word_cards.end(), result.begin() + 28);
        result[31] = "hua";
        result[32] = "USED";
        return result;
    }();
    return cards[code];
}

PackedBoard pack_board(const State& state, bool canonical) {
    array<const vector<Card>*, 8> columns;
    for (size_t i = 0; i < columns.size(); ++i) columns[i] = &state.cols[i];
    if (canonical) {
        sort(columns.begin(), columns.end(), [](const auto* a, const auto* b) { return *a < *b; });
    }
    PackedBoard packed{};
    auto out = packed.begin();
    for (const auto* column : columns) {
        out = transform(column->begin(), column->end(), out, card_code);
        *out++ = 0;
    }
    transform(state.free.begin(), state.free.end(), out, card_code);
    if (canonical) sort(out, out + 3);
    return packed;
}

State unpack_board(const PackedBoard& packed, bool live) {
    State state;
    state.live = live;
    auto in = packed.begin();
    for (auto& column : state.cols) {
        while (*in) column.push_back(unpack_card(*in++));
        ++in;
    }
    for (auto& card : state.free) card = unpack_card(*in++);
    return state;
}

struct PackedBoardHash {
    size_t operator()(const PackedBoard& board) const {
        return hash<string_view>{}(string_view(reinterpret_cast<const char*>(board.data()), board.size()));
    }
};

struct PackedAction {
    // Columns 0–7, free cells 8–10, foundations 11–13, dragon colors 14–16.
    uint8_t from = 0;
    uint8_t to = 0;
    uint8_t count = 0;

    static uint8_t encode(const string& name) {
        if (name.compare(0, 3, "col") == 0) return name[3] - '0';
        if (name.compare(0, 4, "free") == 0) return 8 + name[4] - '0';
        if (name.compare(0, 4, "home") == 0) return static_cast<uint8_t>(11 + suits.find(name[4]));
        return static_cast<uint8_t>(14 + (find(word_cards.begin(), word_cards.end(), name) - word_cards.begin()));
    }

    static string decode(uint8_t id) {
        if (id < 8) return "col" + to_string(id);
        if (id < 11) return "free" + to_string(id - 8);
        if (id < 14) return "home" + string(1, suits[id - 11]);
        return word_cards[id - 14];
    }

    Move move() const {
        return Move(decode(from), decode(to), count, from >= 14 ? MoveType::Collect : MoveType::Transfer);
    }
};

// The low bits identify the worker that owns the trace buffer. Trace buffers
// are read for reconstruction only after all workers have stopped writing.
constexpr int trace_worker_bits = 32;
constexpr uint64_t trace_worker_mask = (uint64_t{1} << trace_worker_bits) - 1;

struct SearchTrace {
    uint64_t parent;
    PackedAction action;
};

struct PackedNode {
    PackedBoard board;
    int priority;
    int depth;
    uint64_t trace;

    bool operator<(const PackedNode& other) const {
        if (priority != other.priority) return priority > other.priority;
        return trace > other.trace;
    }
};

using PackedVisited = unordered_set<PackedBoard, PackedBoardHash>;
using PackedFrontier = priority_queue<PackedNode>;

struct CompactSearchPolicy {
    int (*ordering_penalty)(const State&) = nullptr;
    bool (*blocked)(const State&) = nullptr;
    int (*ordering_heuristic)(const State&) = nullptr;
};

struct CompactSearchRules {
    bool live;
    CompactSearchPolicy policy;

    int score(const State& state, int depth) const {
        const int penalty = policy.ordering_penalty ? policy.ordering_penalty(state) : 0;
        const int estimate = policy.ordering_heuristic ? policy.ordering_heuristic(state) : heuristic(state);
        return depth + (estimate + penalty) * (live ? 2 : 1);
    }

    template <typename Insert, typename Enqueue>
    void expand(const State& state, const PackedNode& current, int owner, vector<SearchTrace>& traces,
                Counters& work, Insert insert, Enqueue enqueue) const {
        ++work.expanded;
        for (const auto& action : generate_moves(state)) {
            ++work.generated;
            const auto child = apply_move(state, action);
            if (!insert(pack_board(child, true))) {
                ++work.hits;
                continue;
            }
            const auto trace = (static_cast<uint64_t>(traces.size()) << trace_worker_bits) | owner;
            traces.push_back({current.trace, {PackedAction::encode(action.from), PackedAction::encode(action.to),
                                              static_cast<uint8_t>(action.count)}});
            const int depth = current.depth + 1;
            enqueue(PackedNode{pack_board(child, false), score(child, depth), depth, trace});
        }
    }
};

void build_path(uint64_t trace, const vector<vector<SearchTrace>>& traces, vector<Move>& path) {
    while (trace) {
        const auto& entry = traces[trace & trace_worker_mask][trace >> trace_worker_bits];
        path.push_back(entry.action.move());
        trace = entry.parent;
    }
    reverse(path.begin(), path.end());
}

struct PackedWorker {
    mutex lock;
    PackedFrontier queue;
    Counters work;
};

struct PackedShard {
    mutex lock;
    PackedVisited visited;
};

void parallel_compact_search(PackedFrontier& frontier, const PackedVisited& seed_seen, int cores,
                         const CompactSearchRules& rules, const SearchControl& control, Clock::time_point start,
                         vector<vector<SearchTrace>>& traces, SearchResult& result, ShenzhenFoundSolution* first_solution) {
    array<PackedShard, 64> shared;
    vector<PackedWorker> workers(cores);
    const size_t pending = frontier.size();
    for (size_t i = 0; !frontier.empty(); ++i) {
        workers[i % cores].queue.push(frontier.top());
        frontier.pop();
    }
    frontier = PackedFrontier();
    atomic<size_t> outstanding{pending};
    atomic<uint64_t> shared_entries{0};
    atomic<int> status{-1};
    uint64_t winning_trace = 0;
    exception_ptr failure;
    mutex failure_lock;

    auto insert = [&](PackedBoard key) {
        if (seed_seen.find(key) != seed_seen.end()) return false;
        auto& shard = shared[PackedBoardHash{}(key) % shared.size()];
        lock_guard lock(shard.lock);
        const bool inserted = shard.visited.insert(std::move(key)).second;
        if (inserted && first_solution) shared_entries.fetch_add(1, memory_order_relaxed);
        return inserted;
    };
    auto finish = [&](int outcome) {
        int expected = -1;
        return status.compare_exchange_strong(expected, outcome);
    };
    auto run = [&](int owner) {
        try {
            auto& worker = workers[owner];
            vector<PackedNode> children;
            uint64_t examined = 0;
            while (status.load(memory_order_relaxed) < 0) {
                // Only the calling thread may invoke a C ABI cancellation callback.
                const int interruption = control.interrupt(owner == 0);
                if (interruption != SHENZHEN_SOLVED) {
                    finish(interruption);
                    break;
                }
                optional<PackedNode> current;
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
                    if (outstanding.load() == 0) {
                        finish(SHENZHEN_NO_SOLUTION);
                        break;
                    }
                    this_thread::sleep_for(chrono::microseconds(100));
                    continue;
                }
                if ((++examined & 127) == 0 && control.memory_exceeded()) {
                    finish(SHENZHEN_MEMORY_LIMIT);
                    break;
                }
                worker.work.max_depth = max(worker.work.max_depth, static_cast<uint32_t>(current->depth));
                const auto state = unpack_board(current->board, rules.live);
                if (is_goal(state)) {
                    if (finish(SHENZHEN_SOLVED)) {
                        winning_trace = current->trace;
                        if (first_solution) {
                            *first_solution = measure_solution(start, seed_seen.size() + shared_entries.load(memory_order_relaxed),
                                                               current->depth);
                        }
                    }
                    break;
                }
                if (rules.policy.blocked && rules.policy.blocked(state)) {
                    ++worker.work.pruned;
                } else {
                    children.clear();
                    rules.expand(state, *current, owner + 1, traces[owner + 1], worker.work,
                                 insert, [&](PackedNode child) { children.push_back(child); });
                    if (!children.empty()) {
                        outstanding.fetch_add(children.size());
                        lock_guard lock(worker.lock);
                        for (const auto& child : children) worker.queue.push(child);
                    }
                }
                outstanding.fetch_sub(1);
            }
        } catch (const bad_alloc&) {
            finish(SHENZHEN_MEMORY_LIMIT);
        } catch (...) {
            lock_guard lock(failure_lock);
            if (!failure) failure = current_exception();
            finish(SHENZHEN_ERROR);
        }
    };

    vector<thread> threads;
    try {
        for (int i = 1; i < cores; ++i) threads.emplace_back(run, i);
        run(0);
    } catch (...) {
        finish(SHENZHEN_ERROR);
        for (auto& worker : threads) worker.join();
        throw;
    }
    for (auto& worker : threads) worker.join();
    if (failure) rethrow_exception(failure);

    result.workers = cores;
    result.status = status.load();
    if (result.status == SHENZHEN_SOLVED) build_path(winning_trace, traces, result.path);
    for (const auto& worker : workers) result.work += worker.work;
    result.hash_entries = seed_seen.size();
    for (const auto& shard : shared) result.hash_entries += shard.visited.size();
}

SearchResult compact_search(State initial, int cores, Clock::time_point start,
                            const SearchControl& control, int switch_ms, CompactSearchPolicy policy = {},
                            ShenzhenFoundSolution* first_solution = nullptr) {
    auto_reduce(initial);
    const CompactSearchRules rules{initial.live, policy};
    const bool adaptive = cores > 1;
    const auto threshold = start + chrono::milliseconds(switch_ms);

    SearchResult result;
    PackedVisited seen;
    PackedFrontier frontier;
    vector<vector<SearchTrace>> traces(adaptive ? cores + 1 : 1);
    traces.front().push_back({});
    seen.insert(pack_board(initial, true));
    frontier.push({pack_board(initial, false), rules.score(initial, 0), 0, 0});
    uint64_t examined = 0;
    while (!frontier.empty()) {
        const int interruption = control.interrupt();
        if (interruption != SHENZHEN_SOLVED) {
            result.status = interruption;
            break;
        }
        if ((examined++ & 127) == 0 && control.memory_exceeded()) {
            result.status = SHENZHEN_MEMORY_LIMIT;
            break;
        }
        const auto now = Clock::now();
        if (adaptive && frontier.size() >= static_cast<size_t>(cores) && now >= threshold) {
            result.switched_ms = chrono::duration<double, milli>(now - start).count();
            parallel_compact_search(frontier, seen, cores, rules, control, start, traces, result, first_solution);
            return result;
        }
        const auto current = frontier.top();
        frontier.pop();
        result.work.max_depth = max(result.work.max_depth, static_cast<uint32_t>(current.depth));
        const auto state = unpack_board(current.board, initial.live);
        if (is_goal(state)) {
            if (first_solution) *first_solution = measure_solution(start, seen.size(), current.depth);
            result.status = SHENZHEN_SOLVED;
            build_path(current.trace, traces, result.path);
            break;
        }
        if (policy.blocked && policy.blocked(state)) {
            ++result.work.pruned;
            continue;
        }
        rules.expand(state, current, 0, traces.front(), result.work,
                     [&](PackedBoard key) { return seen.insert(std::move(key)).second; },
                     [&](PackedNode child) { frontier.push(child); });
    }
    result.hash_entries = seen.size();
    return result;
}
