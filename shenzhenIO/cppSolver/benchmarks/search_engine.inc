// Original search retained as an offline benchmark baseline.

enum class Mode { serial, independent, shared, adaptive };

// A*节点结构
struct Node {
    int f;          // f = g + h
    int g;          // 实际步数
    long long id;   // 唯一递增id
    State state;    // 当前状态
    vector<Move> path;  // 路径
    
    Node(int g_val, int h_val, long long id_val, const State& s, const vector<Move>& p) 
        : f(g_val + h_val * (s.live ? 2 : 1)), g(g_val), id(id_val), state(s), path(p) {}
    
    // 优先队列使用，f值小的优先
    bool operator<(const Node& other) const {
        if (f != other.f) return f > other.f;
        return id > other.id;
    }
};

// 序列化状态为字符串
string serialize(const State& state) {
    stringstream ss;
    
    // The search key ignores column permutations; actions keep the real indices.
    array<const vector<Card>*, 8> columns;
    for (size_t i = 0; i < columns.size(); ++i) columns[i] = &state.cols[i];
    sort(columns.begin(), columns.end(), [](const auto* a, const auto* b) { return *a < *b; });
    for (const auto* ptr : columns) {
        const auto& col = *ptr;
        ss << col.size() << ":";
        for (const auto& card : col) {
            ss << card << ",";
        }
        ss << ";";
    }
    
    // 序列化free（排序以避免free cell顺序影响状态唯一性）
    vector<string> free_cards;
    for (const auto& card : state.free) {
        free_cards.push_back(card);
    }
    sort(free_cards.begin(), free_cards.end()); // 排序以确保相同牌的不同free cell排列被视为相同状态
    
    for (const auto& card : free_cards) {
        ss << card << ",";
    }
    
    return ss.str();
}

using Frontier = priority_queue<Node>;
using Visited = unordered_set<string>;

class SharedVisited {
    struct Bucket {
        mutex lock;
        Visited keys;
    };
    array<Bucket, 64> buckets;

public:
    bool insert(string key) {
        auto& bucket = buckets[hash<string>{}(key) % buckets.size()];
        lock_guard guard(bucket.lock);
        return bucket.keys.insert(std::move(key)).second;
    }

    uint64_t size() const {
        uint64_t total = 0;
        for (const auto& bucket : buckets) total += bucket.keys.size();
        return total;
    }
};

struct WorkerFrontier {
    mutex lock;
    Frontier nodes;
};

int parallel_search(Frontier& frontier, const Visited& seed_seen, const SearchControl& control,
                    int allowed_workers, bool share, SearchResult& answer) {
    const int workers = min(allowed_workers, static_cast<int>(frontier.size()));
    answer.workers = workers;
    vector<WorkerFrontier> queues(workers);
    vector<Counters> counters(workers);
    vector<uint64_t> local_entries(workers);
    unsigned long long next_id = 0;
    while (!frontier.empty()) {
        queues[next_id++ % workers].nodes.push(frontier.top());
        frontier.pop();
    }
    atomic<uint64_t> outstanding{next_id};
    atomic<int> ended{-1};
    SharedVisited shared;
    exception_ptr exception;
    mutex exception_lock;

    auto worker = [&](int index) {
        try {
            Visited local;
            auto& work = counters[index];
            long long serial = static_cast<long long>(next_id);
            while (ended.load(memory_order_relaxed) < 0) {
                // Preserve the C ABI guarantee that callbacks run on the calling thread.
                const int interruption = control.interrupt(index == 0);
                if (interruption != SHENZHEN_SOLVED) {
                    int pending = -1;
                    ended.compare_exchange_strong(pending, interruption);
                    break;
                }
                optional<Node> ready;
                for (int offset = 0; offset < workers; ++offset) {
                    auto& queue = queues[(index + offset) % workers];
                    if (offset == 0) {
                        lock_guard guard(queue.lock);
                        if (!queue.nodes.empty()) {
                            ready.emplace(queue.nodes.top());
                            queue.nodes.pop();
                        }
                    } else {
                        unique_lock guard(queue.lock, try_to_lock);
                        if (guard.owns_lock() && queue.nodes.size() > 1) {
                            ready.emplace(queue.nodes.top());
                            queue.nodes.pop();
                        }
                    }
                    if (ready) break;
                }
                if (!ready) {
                    if (outstanding.load() == 0) {
                        int pending = -1;
                        ended.compare_exchange_strong(pending, SHENZHEN_NO_SOLUTION);
                        break;
                    }
                    this_thread::sleep_for(chrono::microseconds(100));
                    continue;
                }
                auto& current = *ready;
                work.max_depth = max(work.max_depth, static_cast<uint32_t>(current.g));
                if (is_goal(current.state)) {
                    int pending = -1;
                    if (ended.compare_exchange_strong(pending, SHENZHEN_SOLVED)) {
                        answer.path = std::move(current.path);
                    }
                    break;
                }
                if ((++work.expanded & 127) == 0 && control.memory_exceeded()) {
                    int pending = -1;
                    ended.compare_exchange_strong(pending, SHENZHEN_MEMORY_LIMIT);
                    break;
                }
                vector<Node> children;
                for (const auto& move : generate_moves(current.state)) {
                    ++work.generated;
                    State child = apply_move(current.state, move);
                    string key = serialize(child);
                    if (seed_seen.find(key) != seed_seen.end() ||
                        !(share ? shared.insert(std::move(key)) : local.insert(std::move(key)).second)) {
                        ++work.hits;
                        continue;
                    }
                    vector<Move> path = current.path;
                    path.push_back(move);
                    children.emplace_back(current.g + 1, heuristic(child), serial++, child, path);
                }
                if (!children.empty()) {
                    outstanding.fetch_add(children.size());
                    auto& queue = queues[index];
                    lock_guard guard(queue.lock);
                    for (auto& child : children) queue.nodes.push(std::move(child));
                }
                outstanding.fetch_sub(1);
            }
            local_entries[index] = local.size();
        } catch (const bad_alloc&) {
            int pending = -1;
            ended.compare_exchange_strong(pending, SHENZHEN_MEMORY_LIMIT);
        } catch (...) {
            lock_guard guard(exception_lock);
            if (!exception) exception = current_exception();
            int pending = -1;
            ended.compare_exchange_strong(pending, SHENZHEN_ERROR);
        }
    };

    vector<thread> threads;
    try {
        for (int i = 1; i < workers; ++i) threads.emplace_back(worker, i);
        worker(0);
    } catch (...) {
        ended.store(SHENZHEN_ERROR);
        for (auto& t : threads) t.join();
        throw;
    }
    for (auto& t : threads) t.join();
    if (exception) rethrow_exception(exception);
    for (const auto& counter : counters) answer.work += counter;
    answer.hash_entries = seed_seen.size();
    if (share) answer.hash_entries += shared.size();
    else for (auto entries : local_entries) answer.hash_entries += entries;
    return ended.load();
}

SearchResult search(State initial, Mode mode, int cores, Clock::time_point start,
                    const SearchControl& control, int switch_ms) {
    const auto threshold = start + chrono::milliseconds(switch_ms);
    auto_reduce(initial);
    SearchResult result;
    if (control.memory_exceeded()) {
        result.status = SHENZHEN_MEMORY_LIMIT;
        return result;
    }
    Frontier frontier;
    Visited seen;
    long long next_id = 0;
    seen.insert(serialize(initial));
    frontier.emplace(0, heuristic(initial), next_id++, initial, vector<Move>());
    while (!frontier.empty()) {
        const auto now = Clock::now();
        const int interruption = control.interrupt();
        if (interruption != SHENZHEN_SOLVED) {
            result.status = interruption;
            break;
        }
        const bool immediate = mode == Mode::independent || mode == Mode::shared;
        const bool delayed = mode == Mode::adaptive && now >= threshold;
        if (frontier.size() >= static_cast<size_t>(cores) && (immediate || delayed)) {
            result.switched_ms = chrono::duration<double, milli>(now - start).count();
            result.status = parallel_search(frontier, seen, control, cores, mode != Mode::independent, result);
            return result;
        }
        Node current = frontier.top();
        frontier.pop();
        result.work.max_depth = max(result.work.max_depth, static_cast<uint32_t>(current.g));
        if (is_goal(current.state)) {
            result.status = SHENZHEN_SOLVED;
            result.path = std::move(current.path);
            break;
        }
        if ((++result.work.expanded & 127) == 0 && control.memory_exceeded()) {
            result.status = SHENZHEN_MEMORY_LIMIT;
            break;
        }
        for (const auto& move : generate_moves(current.state)) {
            ++result.work.generated;
            State child = apply_move(current.state, move);
            if (seen.insert(serialize(child)).second) {
                vector<Move> path = current.path;
                path.push_back(move);
                frontier.emplace(current.g + 1, heuristic(child), next_id++, child, path);
            } else {
                ++result.work.hits;
            }
        }
    }
    result.hash_entries = seen.size();
    return result;
}

