#include "solver_api.h"

#ifdef _WIN32
#ifndef NOMINMAX
#define NOMINMAX
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <psapi.h>
#endif

#include <cstdlib>
#include <cstdint>
#include <cstring>
#include <functional>
#include <array>
#include <vector>
#include <string>
#include <queue>
#include <unordered_set>
#include <unordered_map>
#include <algorithm>
#include <sstream>
#include <chrono>
#include <condition_variable>
#include <string_view>
#include <stdexcept>
#include <atomic>
#include <mutex>
#include <optional>
#include <thread>
#ifdef _MSC_VER
#include <intrin.h>
#endif

#include "cuda/hybrid_loader.inc" // Load the companion only when requested.

namespace {

using namespace std;

// 牌的类型
typedef string Card;

// 状态结构
struct State {
    vector<vector<Card>> cols;  // 8列牌，每列从下往上存储
    vector<Card> free;          // 3个free cell，可为empty/普通牌/"USED"
    bool live = false;
    
    State() : cols(8), free(3, "") {}
};

// 移动操作
enum class MoveType { Transfer, Collect };

struct Move {
    string from;
    string to;
    int count;
    MoveType type;

    Move(const string& from, const string& to, int count = 1, MoveType type = MoveType::Transfer)
        : from(from), to(to), count(count), type(type) {}
};

void write_move(ostream& out, const Move& move) {
    if (move.type == MoveType::Collect) {
        out << "collect " << move.from << " -> " << move.to;
    } else {
        out << "move " << move.from << " -> " << move.to;
        if (move.count > 1) {
            out << " x" << move.count;
        }
    }
}

// 读取输入
bool is_empty_token(string_view token) {
    return token == "--" || token == "---";
}

State read_input(istream& fin) {
    State state;
    
    int cols, rows;
    if (!(fin >> cols >> rows) || cols != 8 || rows < 0 || rows > 40) {
        throw invalid_argument("Invalid board header.");
    }
    
    for (int r = 0; r < rows; r++) {
        for (int c = 0; c < cols; c++) {
            string card;
            if (!(fin >> card)) {
                throw invalid_argument("Incomplete board.");
            }
            if (!is_empty_token(card)) {
                state.cols[c].push_back(card);
            }
        }
    }
    
    string section;
    if (fin >> section) {
        if (section != "free") {
            throw invalid_argument("Expected a free-cell row.");
        }
        state.live = true;
        for (auto& card : state.free) {
            if (!(fin >> card)) {
                throw invalid_argument("Incomplete free-cell row.");
            }
            if (is_empty_token(card)) card.clear();
        }
    } else {
        // Legacy screenshot inputs omit the live-state free-cell row.
        for (auto& col : state.cols) {
            col.erase(remove(col.begin(), col.end(), "hua"), col.end());
        }
    }
    return state;
}

// 检查是否是数字牌
bool is_number_card(const Card& card) {
    return card.size() == 2 && card[1] >= '1' && card[1] <= '9' && (card[0] == 'r' || card[0] == 'g' || card[0] == 'b');
}

// 检查是否是字牌
bool is_word_card(const Card& card) {
    return card == "bai" || card == "fa" || card == "zh";
}

// 获取数字牌的花色
char get_suit(const Card& card) {
    return card[0];
}

// 获取数字牌的数值
int get_value(const Card& card) {
    return card[1] - '0';
}

bool can_stack_on(const Card& card, const Card& below) {
    return is_number_card(card) && is_number_card(below)
        && get_suit(card) != get_suit(below)
        && get_value(card) + 1 == get_value(below);
}

int movable_run_length(const vector<Card>& col) {
    if (col.empty()) return 0;

    int first = static_cast<int>(col.size()) - 1;
    while (first > 0 && can_stack_on(col[first], col[first - 1])) {
        --first;
    }
    return static_cast<int>(col.size()) - first;
}

const array<Card, 3> word_cards = {"bai", "fa", "zh"};

int collection_slot(const State& state, const Card& word) {
    for (int i = 0; i < static_cast<int>(state.free.size()); ++i) {
        if (state.free[i].empty() || state.free[i] == word) {
            return i;
        }
    }
    return -1;
}

int exposed_word_count(const State& state, const Card& word) {
    int count = 0;
    for (const auto& col : state.cols) {
        count += !col.empty() && col.back() == word;
    }
    return count + static_cast<int>(std::count(state.free.begin(), state.free.end(), word));
}

const string suits = "rgb";

array<int, 3> next_ranks(const State& state) {
    array<int, 3> lowest{10, 10, 10};
    auto inspect = [&](const Card& card) {
        if (is_number_card(card)) {
            int& value = lowest[suits.find(get_suit(card))];
            value = min(value, get_value(card));
        }
    };
    for (const auto& col : state.cols) {
        for (const auto& card : col) inspect(card);
    }
    for (const auto& card : state.free) inspect(card);
    return lowest;
}

// 数字牌自动流转。字牌需要点击对应的收集按钮。
void auto_reduce(State& state) {
    if (state.live) {
        // The game can send a suit's 1 or 2 home before the other suits.
        bool changed;
        do {
            const auto lowest = next_ranks(state);
            int limit = max(2, *min_element(lowest.begin(), lowest.end()));
            auto ready = [&](const Card& card) {
                return card == "hua" || (is_number_card(card) && get_value(card) <= limit
                    && get_value(card) == lowest[suits.find(get_suit(card))]);
            };

            changed = false;
            for (auto& col : state.cols) {
                if (!col.empty() && ready(col.back())) {
                    col.pop_back();
                    changed = true;
                }
            }
            for (auto& card : state.free) {
                if (ready(card)) {
                    card.clear();
                    changed = true;
                }
            }
        } while (changed);
        return;
    }

    bool changed;
    do {
        changed = false;
        
        // 1. 处理最小牌的移动
        // 首先找到所有牌中的最小数字
        int min_value = 10;
        vector<Card> min_cards; // 可能有多个不同花色的最小牌
        
        // 遍历所有列的所有牌
        for (const auto& col : state.cols) {
            for (const auto& card : col) {
                if (is_number_card(card)) {
                    int value = get_value(card);
                    if (value < min_value) {
                        min_value = value;
                        min_cards.clear();
                        min_cards.push_back(card);
                    } else if (value == min_value) {
                        min_cards.push_back(card);
                    }
                }
            }
        }
        
        // 检查free cell中的牌
        for (const auto& card : state.free) {
            if (!card.empty() && card != "USED" && is_number_card(card)) {
                int value = get_value(card);
                if (value < min_value) {
                    min_value = value;
                    min_cards.clear();
                    min_cards.push_back(card);
                } else if (value == min_value) {
                    min_cards.push_back(card);
                }
            }
        }
        
        // 筛选出在可移动位置的最小牌
        vector<Card> movable_min_cards;
        
        // 检查列顶
        for (const auto& col : state.cols) {
            if (!col.empty()) {
                const Card& top_card = col.back();
                for (const auto& min_card : min_cards) {
                    if (top_card == min_card) {
                        movable_min_cards.push_back(min_card);
                        break;
                    }
                }
            }
        }
        
        // 检查free cell
        for (const auto& free_card : state.free) {
            if (!free_card.empty() && free_card != "USED") {
                for (const auto& min_card : min_cards) {
                    if (free_card == min_card) {
                        movable_min_cards.push_back(min_card);
                        break;
                    }
                }
            }
        }
        
        // 移动所有可移动位置的最小牌到完成区
        for (const auto& min_card : movable_min_cards) {
            // cout << "自动流转: 移到完成区 -> " << min_card << " (全局最小牌，可移动)" << endl;
            
            // 从列顶移除
            for (auto& col : state.cols) {
                if (!col.empty() && col.back() == min_card) {
                    col.pop_back();
                    changed = true;
                    break;
                }
            }
            
            // 从free cell移除
            for (auto& free_card : state.free) {
                if (free_card == min_card) {
                    free_card = "";
                    changed = true;
                    break;
                }
            }
            
            // 打印当前状态
            // print_state(state);
            
            // 等待用户输入
            // cout << "按Enter键继续..." << endl;
            // cin.ignore(numeric_limits<streamsize>::max(), '\n');
        }
        
    } while (changed);
}

// 生成所有合法移动
vector<Move> generate_moves(const State& state) {
    vector<Move> moves;

    for (const auto& word : word_cards) {
        int slot = collection_slot(state, word);
        if (slot >= 0 && exposed_word_count(state, word) == 4) {
            moves.emplace_back(word, "free" + to_string(slot), 0, MoveType::Collect);
        }
    }

    if (state.live) {
        const auto lowest = next_ranks(state);
        auto add_home_move = [&](const Card& card, const string& source) {
            if (is_number_card(card) && get_value(card) == lowest[suits.find(get_suit(card))]) {
                moves.emplace_back(source, "home" + string(1, get_suit(card)));
            }
        };
        for (int i = 0; i < 8; ++i) {
            if (!state.cols[i].empty()) add_home_move(state.cols[i].back(), "col" + to_string(i));
        }
        for (int i = 0; i < 3; ++i) {
            add_home_move(state.free[i], "free" + to_string(i));
        }
    }

    // 先尝试整段，也保留每个合法的较短牌组。
    for (int from = 0; from < 8; ++from) {
        const auto& source = state.cols[from];
        for (int count = movable_run_length(source); count > 0; --count) {
            const Card& first = source[source.size() - count];
            for (int to = 0; to < 8; ++to) {
                if (from == to) continue;
                const auto& target = state.cols[to];
                if (target.empty() || can_stack_on(first, target.back())) {
                    moves.emplace_back("col" + to_string(from), "col" + to_string(to), count);
                }
            }
        }
    }

    for (int from = 0; from < 8; ++from) {
        if (state.cols[from].empty()) continue;
        for (int to = 0; to < 3; ++to) {
            if (state.free[to].empty()) {
                moves.emplace_back("col" + to_string(from), "free" + to_string(to));
            }
        }
    }

    for (int from = 0; from < 3; ++from) {
        const Card& card = state.free[from];
        if (card.empty() || card == "USED") continue;
        for (int to = 0; to < 8; ++to) {
            const auto& target = state.cols[to];
            if (target.empty() || can_stack_on(card, target.back())) {
                moves.emplace_back("free" + to_string(from), "col" + to_string(to));
            }
        }
    }

    return moves;
}

// 应用移动
State apply_move(const State& state, const Move& move) {
    State new_state = state;

    if (move.type == MoveType::Collect) {
        // 只收集操作开始时已露出的四张同种字牌。
        for (auto& col : new_state.cols) {
            if (!col.empty() && col.back() == move.from) {
                col.pop_back();
            }
        }
        for (auto& card : new_state.free) {
            if (card == move.from) {
                card.clear();
            }
        }
        new_state.free[stoi(move.to.substr(4))] = "USED";
    } else if (move.to.compare(0, 4, "home") == 0) {
        if (move.from.compare(0, 3, "col") == 0) {
            new_state.cols[stoi(move.from.substr(3))].pop_back();
        } else {
            new_state.free[stoi(move.from.substr(4))].clear();
        }
    } else if (move.from.compare(0, 3, "col") == 0) {
        auto& source = new_state.cols[stoi(move.from.substr(3))];
        if (move.to.compare(0, 3, "col") == 0) {
            auto& target = new_state.cols[stoi(move.to.substr(3))];
            auto first = source.end() - move.count;
            target.insert(target.end(), first, source.end());
            source.erase(first, source.end());
        } else {
            new_state.free[stoi(move.to.substr(4))] = source.back();
            source.pop_back();
        }
    } else {
        auto& source = new_state.free[stoi(move.from.substr(4))];
        new_state.cols[stoi(move.to.substr(3))].push_back(source);
        source.clear();
    }

    auto_reduce(new_state);
    return new_state;
}

// 检查是否达到目标状态
bool is_goal(const State& state) {
    for (const auto& col : state.cols) {
        if (!col.empty()) {
            return false;
        }
    }
    return all_of(state.free.begin(), state.free.end(), [](const Card& card) {
        return card.empty() || card == "USED";
    });
}

// 启发式函数
int heuristic(const State& state) {
    int h = 0;
    
    // 所有列中剩余牌数
    for (const auto& col : state.cols) {
        h += static_cast<int>(col.size()) * 2;
    }
    
    // 临时占用格子有成本，已收集的字牌组算作进度。
    for (const auto& card : state.free) {
        if (card == "USED") {
            h -= 20;
        } else if (!card.empty()) {
            h += 3;
        }
    }

    // 鼓励露出同种字牌，并优先处理可立即收集的组。
    unordered_map<string, int> word_counts;
    for (const auto& col : state.cols) {
        if (!col.empty() && is_word_card(col.back())) {
            word_counts[col.back()]++;
        }
    }
    for (const auto& card : state.free) {
        if (is_word_card(card)) {
            word_counts[card]++;
        }
    }
    
    for (const auto& [word, count] : word_counts) {
        h -= count * 3;
        if (count == 4 && collection_slot(state, word) >= 0) {
            h -= 2;
        }
    }

    // 找到全局最小数字。
    int min_value = 10;
    vector<Card> all_number_cards;
    
    // 收集所有数字牌（包括被压住的）
    for (const auto& col : state.cols) {
        for (const auto& card : col) {
            if (is_number_card(card)) {
                int value = get_value(card);
                if (value < min_value) {
                    min_value = value;
                }
                all_number_cards.push_back(card);
            }
        }
    }
    
    // 检查free cell中的数字牌
    for (const auto& card : state.free) {
        if (!card.empty() && card != "USED" && is_number_card(card)) {
            int value = get_value(card);
            if (value < min_value) {
                min_value = value;
            }
            all_number_cards.push_back(card);
        }
    }
    
    // 计算有多少全局最小数字已经暴露（可移动）
    int exposed_min_count = 0;
    for (const auto& col : state.cols) {
        if (!col.empty() && is_number_card(col.back())) {
            if (get_value(col.back()) == min_value) {
                exposed_min_count++;
            }
        }
    }
    
    for (const auto& card : state.free) {
        if (!card.empty() && card != "USED" && is_number_card(card)) {
            if (get_value(card) == min_value) {
                exposed_min_count++;
            }
        }
    }
    
    // 计算全局最小数字总数
    int total_min_count = 0;
    for (const auto& card : all_number_cards) {
        if (get_value(card) == min_value) {
            total_min_count++;
        }
    }
    
    // 对于暴露的全局最小数字给予奖励，对隐藏的最小数字给予惩罚
    if (min_value < 10) {
        h -= exposed_min_count * 15; // 更强的奖励，鼓励暴露最小数字
        h += (total_min_count - exposed_min_count) * 5; // 惩罚隐藏的最小数字
    }
    
    // 一个连续牌组可以整段移开，因此按压在小牌上方的牌组数评估阻塞。
    for (const auto& col : state.cols) {
        int run_length = movable_run_length(col);
        if (run_length == 0) continue;
        h -= (run_length - 1) * 2;

        int blocking_groups = 0;
        for (int i = static_cast<int>(col.size()) - 1; i >= 0; --i) {
            if (is_number_card(col[i]) && get_value(col[i]) == min_value) {
                h += blocking_groups * 4;
            }
            if (i == 0 || !can_stack_on(col[i], col[i - 1])) {
                ++blocking_groups;
            }
        }
    }

    return h;
}

using Clock = chrono::steady_clock;

uint64_t physical_memory_budget() {
#ifdef _WIN32
    static const uint64_t budget = []() -> uint64_t {
        MEMORYSTATUSEX memory{};
        memory.dwLength = sizeof(memory);
        if (!GlobalMemoryStatusEx(&memory)) throw runtime_error("Could not read physical memory.");
        return memory.ullTotalPhys / 4;
    }();
    return budget;
#else
    return 0;
#endif
}

struct ProcessMemory {
    uint64_t committed = 0;
    uint64_t peak_committed = 0;
    uint64_t peak_working_set = 0;
    uint64_t working_set = 0;

    uint64_t host_committed() const {
        const auto device_commit = cuda_wddm_commit_bytes();
        return committed > device_commit ? committed - device_commit : working_set;
    }
};

ProcessMemory process_memory() {
#ifdef _WIN32
    PROCESS_MEMORY_COUNTERS_EX memory{};
    memory.cb = sizeof(memory);
    if (!GetProcessMemoryInfo(GetCurrentProcess(),
                              reinterpret_cast<PROCESS_MEMORY_COUNTERS*>(&memory), sizeof(memory))) {
        throw runtime_error("Could not read solver memory usage.");
    }
    return {memory.PrivateUsage, memory.PeakPagefileUsage, memory.PeakWorkingSetSize, memory.WorkingSetSize};
#else
    return {};
#endif
}

struct PhaseMemory {
    atomic<uint64_t> peak{0};

    void observe(uint64_t bytes) {
        auto previous = peak.load(memory_order_relaxed);
        while (bytes > previous && !peak.compare_exchange_weak(previous, bytes, memory_order_relaxed)) {}
    }
};

struct SearchControl {
    Clock::time_point deadline;
    ShenzhenCancel cancel;
    void* context;
    uint64_t memory_budget;
    PhaseMemory* phase_memory = nullptr;

    int interrupt(bool check_cancel = true) const {
        if (check_cancel && cancel && cancel(context)) return SHENZHEN_CANCELLED;
        return Clock::now() >= deadline ? SHENZHEN_TIMED_OUT : SHENZHEN_SOLVED;
    }

    bool memory_exceeded() const {
        if (!memory_budget && !phase_memory) return false;
        const auto bytes = process_memory().host_committed();
        if (phase_memory) phase_memory->observe(bytes);
        return memory_budget && bytes >= memory_budget;
    }

    void sample_memory() const noexcept {
        if (!phase_memory) return;
        try {
            phase_memory->observe(process_memory().host_committed());
        } catch (...) {
            // Sampling also runs from the companion's C callback.
        }
    }
};

int solver_worker_count() {
    const auto logical_cpus = thread::hardware_concurrency();
    return static_cast<int>(logical_cpus > 2 ? logical_cpus - 2 : 1);
}

constexpr int first_solution_parallel_switch_ms = 10;

struct Counters {
    uint64_t expanded = 0;
    uint64_t generated = 0;
    uint64_t hits = 0;
    uint64_t pruned = 0;
    uint32_t max_depth = 0;

    Counters& operator+=(const Counters& other) {
        expanded += other.expanded;
        generated += other.generated;
        hits += other.hits;
        pruned += other.pruned;
        max_depth = max(max_depth, other.max_depth);
        return *this;
    }
};

struct SearchResult {
    vector<Move> path;
    Counters work;
    int status = SHENZHEN_NO_SOLUTION;
    int workers = 1;
    uint64_t hash_entries = 0;
    double switched_ms = -1;
};

struct SolutionTrace {
    Clock::time_point start;
    uint64_t first_hash_entries = 0;
    vector<ShenzhenFoundSolution> solutions;
};

ShenzhenFoundSolution measure_solution(Clock::time_point start, uint64_t hash_entries, size_t steps,
                                      PhaseMemory* phase_memory = nullptr) {
    const auto elapsed = chrono::duration<double, milli>(Clock::now() - start).count();
    const auto memory = process_memory();
    if (phase_memory) phase_memory->observe(memory.host_committed());
    return {hash_entries, phase_memory ? phase_memory->peak.load(memory_order_relaxed) : memory.peak_committed,
            elapsed, static_cast<uint32_t>(steps)};
}

#include "compact_search.inc"
#include "fast_optimal_search.inc"

#ifdef SHENZHEN_SEARCH_BENCHMARK
#include "short_route_search.inc"
#include "benchmarks/search_engine.inc"
#endif

constexpr auto production_refinement_cap = chrono::milliseconds(2000);

int set_result(int status, string_view text, ShenzhenResult& result) {
    auto* buffer = static_cast<char*>(malloc(text.size() + 1));
    if (!buffer) return SHENZHEN_ERROR;
    memcpy(buffer, text.data(), text.size());
    buffer[text.size()] = '\0';
    result.text = buffer;
    return status;
}

void validate_cards(const State& state) {
    unordered_map<Card, int> counts;
    auto add = [&](const Card& card) {
        if (card.empty() || card == "USED") return;
        if (!is_number_card(card) && !is_word_card(card) && card != "hua") {
            throw invalid_argument("Unknown card: " + card);
        }
        if (++counts[card] > (is_word_card(card) ? 4 : 1)) {
            throw invalid_argument("Too many copies of " + card);
        }
    };

    for (const auto& col : state.cols) {
        for (const auto& card : col) {
            if (card == "USED") throw invalid_argument("A column cannot contain a locked cell.");
            add(card);
        }
    }
    for (const auto& card : state.free) {
        if (card == "hua") throw invalid_argument("The flower cannot be held in a free cell.");
        add(card);
    }
}

} // namespace

extern "C" int SHENZHEN_CALL shenzhen_solve(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result) {
    return shenzhen_solve_with_metrics(board, timeout_ms, cancel, context, result, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_metrics(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics) {
    return shenzhen_solve_with_plan_metrics(board, timeout_ms, cancel, context, result, metrics, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_plan_metrics(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics) {
    return shenzhen_solve_with_search_details(board, timeout_ms, cancel, context, result, metrics, plan_metrics, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_search_details(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details) {
    return shenzhen_solve_with_refinement_hash(board, timeout_ms, cancel, context, result, metrics,
                                               plan_metrics, details, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_refinement_hash(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details, uint64_t* refinement_hash_entries) {
    return shenzhen_solve_with_trace(board, timeout_ms, cancel, context, result, metrics,
                                     plan_metrics, details, refinement_hash_entries, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_trace(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel,
    void* context, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries, ShenzhenSearchTrace* trace) {
    return shenzhen_solve_with_options(board, timeout_ms, cancel, context, nullptr, result, metrics,
                                      plan_metrics, details, refinement_hash_entries, trace, nullptr);
}

extern "C" int SHENZHEN_CALL shenzhen_cuda_probe(ShenzhenCudaInfo* info) {
    if (!info) return SHENZHEN_INVALID_INPUT;
    *info = {};
    try {
        if (const auto probe = cuda_companion().probe) return probe(info);
    } catch (...) {
    }
    strcpy(info->reason, "CUDA companion DLL unavailable.");
    return SHENZHEN_SOLVED;
}

extern "C" int SHENZHEN_CALL shenzhen_cuda_warmup() {
    try {
        if (const auto warmup = cuda_companion().warmup) return warmup();
    } catch (...) {
    }
    return SHENZHEN_CUDA_FALLBACK;
}

extern "C" void SHENZHEN_CALL shenzhen_cuda_shutdown() {
    try {
        if (const auto shutdown = cuda_companion().shutdown) shutdown();
    } catch (...) {
    }
}

extern "C" int SHENZHEN_CALL shenzhen_solve_with_options(
    const char* board, uint32_t timeout_ms, ShenzhenCancel cancel, void* context,
    const ShenzhenSolveOptions* options, ShenzhenResult* result, ShenzhenMetrics* metrics,
    ShenzhenPlanMetrics* plan_metrics, ShenzhenSearchDetails* details,
    uint64_t* refinement_hash_entries, ShenzhenSearchTrace* trace, ShenzhenHybridStats* hybrid_stats) {
    if (metrics) *metrics = {};
    if (plan_metrics) *plan_metrics = {-1, -1, 0};
    if (details) *details = {};
    if (refinement_hash_entries) *refinement_hash_entries = 0;
    if (trace) *trace = {};
    if (hybrid_stats) *hybrid_stats = {};
    if (!result) return SHENZHEN_INVALID_INPUT;
    *result = {};
    if (!board) return set_result(SHENZHEN_INVALID_INPUT, "Missing board text.", *result);
    if (options && (options->struct_size != sizeof(*options) ||
                    options->backend > SHENZHEN_BACKEND_CUDA_HYBRID ||
                    options->memory_preset > SHENZHEN_MEM_LOW)) {
        return set_result(SHENZHEN_INVALID_INPUT, "Invalid solve options.", *result);
    }

    PhaseMemory first_memory, refinement_memory;
    optional<Clock::time_point> search_started;
    try {
        istringstream input(board);
        State state = read_input(input);
        string extra;
        if (input >> extra) throw invalid_argument("Unexpected data after the board.");
        validate_cards(state);

        const uint64_t budget = physical_memory_budget();
        if (metrics) metrics->memory_budget_bytes = budget;
        const int cores = solver_worker_count();
        const auto start = Clock::now();
        search_started = start;
        SearchControl control{timeout_ms ? start + chrono::milliseconds(timeout_ms)
                                         : Clock::time_point::max(), cancel, context, budget, &first_memory};
        ShenzhenFoundSolution first_solution{};
        auto solution = fast_solver::fast_first_search(
            state, cores, start, control, first_solution_parallel_switch_ms, &first_solution);
        const auto first_end = Clock::now();
        ShenzhenSearchDetails phases{};
        phases.first_peak_memory_bytes = first_memory.peak.load(memory_order_relaxed);
        SolutionTrace timeline{start, solution.hash_entries, {}};
        if (trace && solution.status == SHENZHEN_NO_SOLUTION) trace->exhausted_phase = SHENZHEN_EXHAUSTED_FIRST;
        if (solution.status == SHENZHEN_SOLVED) {
            ShenzhenPlanMetrics progress{first_solution.elapsed_ms, -1, 0};
            if (trace) timeline.solutions.push_back(first_solution);
            if (first_end < control.deadline) {
                const auto first_steps = solution.path.size();
                const uint32_t cap_ms = options ? options->refinement_cap_ms : 0;
                auto refinement_deadline = control.deadline;
                if (cap_ms != UINT32_MAX) {
                    const auto cap = cap_ms ? chrono::milliseconds(cap_ms) : production_refinement_cap;
                    refinement_deadline = min(refinement_deadline, first_end + cap);
                }
                const SearchControl refinement{
                    refinement_deadline, cancel, context, budget, &refinement_memory
                };
                try {
                    const int refinement_status = fast_solver::fast_prove_optimal(
                        state, cores, refinement, solution.path, phases, refinement_hash_entries,
                        trace ? &timeline : nullptr, nullptr, options, hybrid_stats);
                    if (refinement_status == SHENZHEN_CANCELLED) {
                        solution.status = SHENZHEN_CANCELLED;
                    } else if (trace && refinement_status == SHENZHEN_SOLVED) {
                        trace->exhausted_phase = SHENZHEN_EXHAUSTED_REFINEMENT;
                    }
                } catch (const bad_alloc&) {
                    // Keep the best path already found if refinement cannot allocate more memory.
                }
                progress.saved_moves = static_cast<uint32_t>(first_steps - solution.path.size());
                progress.refinement_ms = chrono::duration<double, milli>(Clock::now() - first_end).count();
                phases.refinement_peak_memory_bytes = refinement_memory.peak.load(memory_order_relaxed);
            }
            if (plan_metrics) *plan_metrics = progress;
        }
        const int status = solution.status;
        result->elapsed_ms = chrono::duration<double, milli>(Clock::now() - start).count();
        if (details) *details = phases;
        if (metrics) {
            const auto peak = max(phases.first_peak_memory_bytes, phases.refinement_peak_memory_bytes);
            *metrics = {solution.hash_entries, peak, budget,
                        solution.work.max_depth, static_cast<uint32_t>(solution.workers)};
        }

        if (trace && !timeline.solutions.empty()) {
            const size_t bytes = timeline.solutions.size() * sizeof(ShenzhenFoundSolution);
            trace->solutions = static_cast<ShenzhenFoundSolution*>(malloc(bytes));
            if (trace->solutions) {
                memcpy(trace->solutions, timeline.solutions.data(), bytes);
                trace->count = static_cast<uint32_t>(timeline.solutions.size());
            }
        }

        if (status == SHENZHEN_SOLVED) {
            ostringstream output;
            output << "FOUND " << solution.path.size() << '\n';
            for (const auto& move : solution.path) {
                write_move(output, move);
                output << '\n';
            }
            return set_result(status, output.str(), *result);
        }
        if (status == SHENZHEN_TIMED_OUT) return set_result(status, "TIMEOUT\n", *result);
        if (status == SHENZHEN_MEMORY_LIMIT) return set_result(status, "MEMORY_LIMIT\n", *result);
        if (status == SHENZHEN_CANCELLED) return set_result(status, "CANCELLED\n", *result);
        return set_result(status, "NO_SOLUTION\n", *result);
    } catch (const bad_alloc&) {
        if (search_started) result->elapsed_ms = chrono::duration<double, milli>(Clock::now() - *search_started).count();
        if (metrics) metrics->peak_memory_bytes = max(first_memory.peak.load(), refinement_memory.peak.load());
        return set_result(SHENZHEN_MEMORY_LIMIT, "MEMORY_LIMIT\n", *result);
    } catch (const invalid_argument& error) {
        return set_result(SHENZHEN_INVALID_INPUT, error.what(), *result);
    } catch (const exception& error) {
        return set_result(SHENZHEN_ERROR, error.what(), *result);
    } catch (...) {
        return set_result(SHENZHEN_ERROR, "Unknown solver error.", *result);
    }
}

extern "C" uint32_t SHENZHEN_CALL shenzhen_refinement_cap_ms() {
    return static_cast<uint32_t>(production_refinement_cap.count());
}

extern "C" void SHENZHEN_CALL shenzhen_free(char* text) {
    free(text);
}
