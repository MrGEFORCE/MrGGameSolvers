// A higher card above a lower card of the same suit has to leave before it
// can go home. Two never-moved cards in different original runs cannot make
// their first temporary move together. Count each original run only once.
int forced_relocations(const State& state) {
    int total = 0;
    for (const auto& column : state.cols) {
        array<int, 3> lowest{10, 10, 10};
        bool must_move = false;
        for (size_t i = 0; i < column.size(); ++i) {
            const auto& card = column[i];
            if (i && !can_stack_on(card, column[i - 1])) {
                total += must_move;
                must_move = false;
            }
            if (is_number_card(card)) {
                auto& rank = lowest[suits.find(get_suit(card))];
                must_move |= rank < get_value(card);
                rank = min(rank, get_value(card));
            }
        }
        total += must_move;
    }
    return total;
}

// A relaxation for positions with no empty column or usable free cell.
// Track only the original column prefixes. A card that leaves its prefix
// never covers anything again and remains available as a possible support.
// A number whose lower ranks have all left their original positions can go
// home. If any buffer can open, stop: the relaxation has made enough progress.
// Before the real game opens its first buffer, any destination for a moved
// group was previously exposed. The relaxation keeps all those destinations
// and disregards their occupancy. A fixed point without a buffer therefore
// rules out reaching an empty tableau in the real game.
bool blocked_without_buffer(const State& state) {
    if (!state.live || any_of(state.cols.begin(), state.cols.end(),
                             [](const auto& col) { return col.empty(); }) ||
        any_of(state.free.begin(), state.free.end(), [](const auto& card) { return card.empty(); })) {
        return false;
    }

    array<array<uint8_t, 40>, 8> columns{};
    array<size_t, 8> heights{};
    array<uint8_t, 3> cells;
    array<unsigned, 3> remaining{}, support{};
    auto record_number = [](auto& masks, uint8_t card) {
        if (card >= 1 && card <= 27) masks[(card - 1) / 9] |= 1u << ((card - 1) % 9);
    };
    auto home = [&](uint8_t card) {
        if (card < 1 || card > 27) return false;
        const auto lower_ranks = (1u << ((card - 1) % 9)) - 1;
        return !(remaining[(card - 1) / 9] & lower_ranks);
    };
    auto fits = [&](uint8_t card) {
        if (card < 1 || card > 27 || card % 9 == 0) return false;
        const int suit = (card - 1) / 9;
        const auto next_rank = 1u << (card % 9);
        return ((support[(suit + 1) % 3] | support[(suit + 2) % 3]) & next_rank) != 0;
    };

    for (size_t i = 0; i < columns.size(); ++i) {
        heights[i] = state.cols[i].size();
        transform(state.cols[i].begin(), state.cols[i].end(), columns[i].begin(), card_code);
        for (size_t j = 0; j < heights[i]; ++j) record_number(remaining, columns[i][j]);
    }
    transform(state.free.begin(), state.free.end(), cells.begin(), card_code);
    for (const auto card : cells) record_number(remaining, card);

    bool changed;
    do {
        changed = false;
        array<int, 3> exposed_words{};
        for (size_t i = 0; i < heights.size(); ++i) {
            const auto card = columns[i][heights[i] - 1];
            record_number(support, card);
            if (card >= 28 && card <= 30) ++exposed_words[card - 28];
        }
        for (const auto card : cells) {
            if (home(card) || fits(card)) return false;
            if (card >= 28 && card <= 30) ++exposed_words[card - 28];
        }
        array<bool, 3> collect{};
        for (const auto card : cells) {
            if (card >= 28 && card <= 30 && exposed_words[card - 28] == 4) {
                if (count(cells.begin(), cells.end(), card) > 1) return false;
                collect[card - 28] = true;
            }
        }
        for (auto& card : cells) {
            if (card >= 28 && card <= 30 && collect[card - 28]) card = 32;
        }

        for (size_t i = 0; i < heights.size(); ++i) {
            auto& height = heights[i];
            const auto top = columns[i][height - 1];
            size_t keep = height;
            if (home(top) || top == 31 || (top >= 28 && top <= 30 && collect[top - 28])) {
                keep = height - 1;
            }
            for (size_t j = height; j > 0; --j) {
                const auto card = columns[i][j - 1];
                if (j < height && !can_stack_on(unpack_card(columns[i][j]), unpack_card(card))) break;
                if (fits(card)) keep = j - 1;
            }
            if (!keep) return false;
            while (height > keep) {
                const auto card = columns[i][--height];
                record_number(support, card);
                if (card >= 1 && card <= 27) {
                    remaining[(card - 1) / 9] &= ~(1u << ((card - 1) % 9));
                }
                changed = true;
            }
        }
    } while (changed);
    return true;
}

int short_route_penalty(const State& state) {
    return 4 * forced_relocations(state);
}

const CompactSearchPolicy legacy_short_route_policy{short_route_penalty, blocked_without_buffer};

#include "route_scoring.inc"

const CompactSearchPolicy short_route_policy{nullptr, blocked_without_buffer, refinement_route_score};

class SharedDepth {
    struct Shard {
        mutex lock;
        unordered_map<PackedBoard, int, PackedBoardHash> depths;
    };
    array<Shard, 64> shards;
    atomic<uint64_t> entries{0};

    Shard& shard_for(const PackedBoard& key) {
        return shards[PackedBoardHash{}(key) % shards.size()];
    }

public:
    bool admit(PackedBoard key, int depth) {
        auto& shard = shard_for(key);
        lock_guard guard(shard.lock);
        auto [entry, inserted] = shard.depths.try_emplace(std::move(key), depth);
        if (!inserted && entry->second <= depth) return false;
        if (inserted) entries.fetch_add(1, memory_order_relaxed);
        entry->second = depth;
        return true;
    }

    bool is_current(const PackedBoard& key, int depth) {
        auto& shard = shard_for(key);
        lock_guard guard(shard.lock);
        return shard.depths.at(key) == depth;
    }

    uint64_t size() const {
        return entries.load(memory_order_relaxed);
    }
};

constexpr auto refinement_hard_cap = chrono::milliseconds(625);
constexpr size_t minimum_refinement_moves = 25;

struct RefinementBudget {
    using Milliseconds = chrono::milliseconds;
    Clock::time_point start;
    double first_solution_ms;
    Milliseconds next_checkpoint{250};
    optional<Clock::time_point> last_improvement;

    bool should_stop(Clock::time_point now, size_t best_steps) {
        if (now < start + next_checkpoint) return false;
        if (next_checkpoint == refinement_hard_cap) return true;
        const bool early = next_checkpoint == Milliseconds(250);
        const int expected_steps = 21 + (first_solution_ms >= 2) + (first_solution_ms >= 5)
                                      + (first_solution_ms >= 10);
        const int gap = static_cast<int>(best_steps) - expected_steps;
        const int band = gap <= 0 ? 0 : gap <= 3 ? 1 : 2;
        const bool recent = last_improvement && now - *last_improvement <= Milliseconds(early ? 150 : 100);
        // Mean marginal steps saved, in thousandths, from the training portion
        // of the archived deep searches. Rows are gaps to the conditional median.
        constexpr int next_250[3][2] = {{284, 610}, {511, 559}, {603, 871}};
        constexpr int next_125[3][2] = {{152, 31}, {127, 192}, {329, 340}};
        const int expected_saved = early ? next_250[band][recent] : next_125[band][recent];
        const auto next = early ? Milliseconds(500) : refinement_hard_cap;
        // The historical drag cycle median was 885 ms. Use a rounded-down
        // estimate and require a small margin before spending another slice.
        constexpr int move_ms = 850;
        constexpr int margin_ms = 15;
        const auto cost = (next - next_checkpoint).count();
        if (expected_saved * move_ms <= (cost + margin_ms) * 1000) {
            return true;
        }
        next_checkpoint = next;
        return false;
    }
};

// Workers share a priority queue and reopen a position only for a shorter prefix.
// Keep trace storage per worker and reconstruct after all writers have returned.
int refine_short_route(State initial, int cores, const SearchControl& control, vector<Move>& best_path,
                       ShenzhenSearchDetails& details, uint64_t* hash_entries, SolutionTrace* timeline,
                       Counters* stats = nullptr, CompactSearchPolicy policy = short_route_policy,
                       RefinementBudget* budget = nullptr) {
    auto_reduce(initial);
    if (control.memory_exceeded()) return SHENZHEN_MEMORY_LIMIT;
    const CompactSearchRules rules{initial.live, policy};
    SharedDepth seen;
    PackedFrontier frontier;
    vector<vector<SearchTrace>> traces(cores);
    struct alignas(64) WorkerCounters { Counters work; };
    vector<WorkerCounters> work_by_worker(cores);
    traces.front().push_back({});
    seen.admit(pack_board(initial, true), 0);
    frontier.push({pack_board(initial, false), rules.score(initial, 0), 0, 0});

    mutex queue_lock;
    condition_variable ready;
    size_t active = 0;
    int status = -1;
    exception_ptr failure;
    atomic<size_t> best_length{best_path.size()};
    optional<uint64_t> best_trace;
    auto finish = [&](int reason, exception_ptr error = nullptr) {
        {
            lock_guard guard(queue_lock);
            if (error && !failure) failure = error;
            if (status < 0) status = reason;
        }
        ready.notify_all();
    };

    auto run = [&](int owner) {
        try {
            auto& work = work_by_worker[owner].work;
            vector<PackedNode> children;
            uint64_t examined = 0;
            while (true) {
                const int interruption = control.interrupt(owner == 0);
                if (interruption != SHENZHEN_SOLVED) {
                    finish(interruption);
                    return;
                }
                PackedNode current;
                {
                    unique_lock guard(queue_lock);
                    if (status >= 0) return;
                    if (budget && budget->should_stop(Clock::now(), best_length.load(memory_order_relaxed))) {
                        status = SHENZHEN_TIMED_OUT;
                        guard.unlock();
                        ready.notify_all();
                        return;
                    }
                    if (frontier.empty()) {
                        ready.wait_for(guard, chrono::milliseconds(2), [&] { return status >= 0 || !frontier.empty(); });
                        continue;
                    }
                    current = frontier.top();
                    frontier.pop();
                    ++active;
                }
                if ((++examined & 127) == 0 && control.memory_exceeded()) {
                    finish(SHENZHEN_MEMORY_LIMIT);
                    return;
                }

                children.clear();
                bool goal = false;
                const auto depth = static_cast<size_t>(current.depth);
                if (depth < best_length.load(memory_order_relaxed)) {
                    const auto state = unpack_board(current.board, rules.live);
                    if (seen.is_current(pack_board(state, true), current.depth)) {
                        work.max_depth = max(work.max_depth, static_cast<uint32_t>(depth));
                        goal = is_goal(state);
                        if (!goal && depth + 1 < best_length.load(memory_order_relaxed) && !blocked_without_buffer(state)) {
                            rules.expand(state, current, owner, traces[owner], work,
                                         [&](PackedBoard key) { return seen.admit(std::move(key), current.depth + 1); },
                                         [&](PackedNode child) { children.push_back(child); });
                        }
                    }
                }

                bool wake_waiters = false;
                {
                    lock_guard guard(queue_lock);
                    if (goal && depth < best_length.load(memory_order_relaxed)) {
                        if (timeline) {
                            timeline->solutions.push_back(measure_solution(timeline->start,
                                timeline->first_hash_entries + seen.size(), depth));
                        }
                        best_trace = current.trace;
                        best_length.store(depth, memory_order_relaxed);
                        if (budget) budget->last_improvement = Clock::now();
                        ++details.refinement_solutions;
                    }
                    if (status >= 0) return;
                    wake_waiters = frontier.empty() && !children.empty();
                    for (const auto& child : children) frontier.push(child);
                    if (--active == 0 && frontier.empty()) {
                        status = SHENZHEN_SOLVED;
                        wake_waiters = true;
                    }
                }
                if (wake_waiters) ready.notify_all();
            }
        } catch (const bad_alloc&) {
            finish(SHENZHEN_MEMORY_LIMIT);
        } catch (...) {
            finish(SHENZHEN_ERROR, current_exception());
        }
    };

    vector<thread> threads;
    threads.reserve(cores - 1);
    for (int i = 1; i < cores; ++i) {
        try {
            threads.emplace_back(run, i);
        } catch (const system_error&) {
            // A process thread quota can be smaller than the CPU count.
            break;
        } catch (const bad_alloc&) {
            break;
        }
    }
    run(0);
    for (auto& worker : threads) worker.join();
    Counters total_work;
    for (const auto& worker : work_by_worker) total_work += worker.work;
    details.refinement_max_depth = total_work.max_depth;
    if (stats) *stats = total_work;
    if (hash_entries) *hash_entries = seen.size();
    if (failure) rethrow_exception(failure);
    if (best_trace && status != SHENZHEN_CANCELLED) {
        vector<Move> shorter;
        build_path(*best_trace, traces, shorter);
        best_path.swap(shorter);
    }
    return status;
}
