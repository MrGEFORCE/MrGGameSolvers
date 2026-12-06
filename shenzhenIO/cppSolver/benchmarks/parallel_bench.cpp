// Experimental search modes. This target is separate from the production DLL.
#ifndef NOMINMAX
#define NOMINMAX
#endif
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <psapi.h>

#define SHENZHEN_SEARCH_BENCHMARK
#include "../solver.cpp"
#include "experimental_search.inc"

#include <atomic>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <mutex>
#include <optional>
#include <thread>

namespace {

DWORD_PTR limit_cpu(int cores) {
    HANDLE process = GetCurrentProcess();
    if (!SetPriorityClass(process, BELOW_NORMAL_PRIORITY_CLASS)) {
        throw runtime_error("Could not lower the benchmark priority.");
    }
    if (cores == 0) return 0;
    DWORD_PTR available, system;
    if (!GetProcessAffinityMask(process, &available, &system)) throw runtime_error("GetProcessAffinityMask failed.");
    DWORD_PTR chosen = 0;
    // Keep low-numbered logical processors available for foreground work.
    for (int bit = int(sizeof(DWORD_PTR) * 8) - 1; bit >= 0 && cores > 0; --bit) {
        const auto mask = DWORD_PTR{1} << bit;
        if (available & mask) {
            chosen |= mask;
            --cores;
        }
    }
    if (cores || !SetProcessAffinityMask(process, chosen)) {
        throw runtime_error("Could not enforce the requested CPU affinity.");
    }
    return chosen;
}

void verify_solution(State state, const vector<Move>& path) {
    auto_reduce(state);
    for (const auto& action : path) {
        const auto legal = generate_moves(state);
        if (none_of(legal.begin(), legal.end(), [&](const Move& move) {
            return action.from == move.from && action.to == move.to &&
                   action.count == move.count && action.type == move.type;
        })) throw runtime_error("Benchmark produced an illegal action.");
        state = apply_move(state, action);
    }
    if (!is_goal(state)) throw runtime_error("Benchmark path did not reach the goal.");
}

string move_text(const Move& action) {
    ostringstream line;
    write_move(line, action);
    return line.str();
}

void measure_route_ranks(State state, istream& input) {
    auto_reduce(state);
    const CompactSearchRules first{state.live, {}};
    const CompactSearchRules refinement{state.live, short_route_policy};
    cout << "{\"steps\":[";
    unsigned depth = 0;
    for (string expected; getline(input, expected);) {
        if (!expected.empty() && expected.back() == '\r') expected.pop_back();
        if (expected.empty()) continue;
        if (depth++) cout << ',';
        cout << "{\"chosen\":" << quoted(expected) << ",\"candidates\":[";
        bool comma = false;
        optional<State> next;
        for (const auto& action : generate_moves(state)) {
            const auto line = move_text(action);
            auto child = apply_move(state, action);
            if (comma) cout << ',';
            comma = true;
            cout << "{\"move\":" << quoted(line) << ",\"first_score\":" << first.score(child, depth)
                 << ",\"refinement_score\":" << refinement.score(child, depth) << '}';
            if (line == expected) next = std::move(child);
        }
        if (!next) throw invalid_argument("Route contains a move the solver would not generate: " + expected);
        state = std::move(*next);
        cout << "]}";
    }
    if (!is_goal(state)) throw invalid_argument("Route does not reach the goal.");
    cout << "]}\n";
}

void measure_refinement_space(const State& board, int cores, int timeout, int delay, uint64_t memory_limit) {
    const auto start = Clock::now();
    const SearchControl first_control{start + chrono::seconds(20), nullptr, nullptr, memory_limit};
    ShenzhenFoundSolution first{};
    auto result = compact_search(board, cores, start, first_control, delay, {}, &first);
    const auto refinement_start = Clock::now();
    const auto first_peak = process_memory().peak_committed;
    const auto first_steps = result.path.size();
    ShenzhenSearchDetails details{};
    Counters work;
    uint64_t hash_entries = 0;
    SolutionTrace timeline{start, result.hash_entries, {}};
    int refinement_status = result.status;
    double refinement_ms = 0;
    if (result.status == SHENZHEN_SOLVED) {
        const SearchControl limit{refinement_start + chrono::milliseconds(timeout), nullptr, nullptr, memory_limit};
        try {
            refinement_status = refine_short_route(board, cores, limit, result.path, details, &hash_entries, &timeline, &work);
        } catch (const bad_alloc&) {
            refinement_status = SHENZHEN_MEMORY_LIMIT;
        }
        refinement_ms = chrono::duration<double, milli>(Clock::now() - refinement_start).count();
    }
    const auto peak = process_memory();
    if (result.status == SHENZHEN_SOLVED) verify_solution(board, result.path);
    cout << "{\"first_status\":" << result.status << ",\"refinement_status\":" << refinement_status
         << ",\"first_steps\":" << first_steps << ",\"best_steps\":" << result.path.size()
         << ",\"first_solution_ms\":" << first.elapsed_ms << ",\"refinement_ms\":" << refinement_ms
         << ",\"first_hash_entries\":" << result.hash_entries
         << ",\"hash_entries\":" << hash_entries << ",\"expanded\":" << work.expanded
         << ",\"generated\":" << work.generated << ",\"hash_hits\":" << work.hits
         << ",\"max_depth\":" << details.refinement_max_depth << ",\"first_peak_bytes\":" << first_peak
         << ",\"peak_commit_bytes\":" << peak.peak_committed << ",\"peak_rss_bytes\":" << peak.peak_working_set
         << ",\"memory_budget_bytes\":" << memory_limit << ",\"workers\":" << cores << ",\"improvements\":[";
    for (size_t i = 0; i < timeline.solutions.size(); ++i) {
        const auto& solution = timeline.solutions[i];
        if (i) cout << ',';
        cout << "{\"steps\":" << solution.steps << ",\"elapsed_ms\":" << solution.elapsed_ms
             << ",\"hash_entries\":" << solution.hash_entries
             << ",\"peak_memory_bytes\":" << solution.peak_memory_bytes << '}';
    }
    cout << "],\"path\":[";
    for (size_t i = 0; i < result.path.size(); ++i) {
        if (i) cout << ',';
        cout << quoted(move_text(result.path[i]));
    }
    cout << "]}\n";
}

} // namespace

int main(int argc, char** argv) {
    try {
        if (argc < 5 || argc > 6) {
            throw invalid_argument("Usage: parallel_bench MODE CORES TIMEOUT_MS SWITCH_MS [MEMORY_MIB] < board.txt");
        }
        const string mode_arg = argv[1];
        const int requested_cores = stoi(argv[2]), timeout = stoi(argv[3]);
        const int delay = string_view(argv[4]) == "default" ? first_solution_parallel_switch_ms : stoi(argv[4]);
        if (requested_cores < 0 || timeout < 1 || delay < 0) throw invalid_argument("Invalid benchmark limits.");
        const int cores = requested_cores ? requested_cores : solver_worker_count();
        const unordered_map<string, Mode> modes{
            {"serial", Mode::serial}, {"independent", Mode::independent},
            {"shared", Mode::shared}, {"adaptive", Mode::adaptive}
        };
        const unordered_map<string, Experiment> experiments{
            {"compact", Experiment::compact}, {"dependency", Experiment::dependency},
            {"closure", Experiment::closure}, {"combined", Experiment::combined},
            {"compact-adaptive", Experiment::compact_adaptive}, {"closure-adaptive", Experiment::closure_adaptive},
            {"combined-adaptive", Experiment::combined_adaptive}
        };
        const auto experiment = experiments.find(mode_arg);
        if (mode_arg != "refinement-space" && mode_arg != "route-ranks" &&
            experiment == experiments.end() && modes.find(mode_arg) == modes.end()) {
            throw invalid_argument("Unknown benchmark mode: " + mode_arg);
        }
        const int memory_mib = argc == 6 ? stoi(argv[5]) : 0;
        if (argc == 6 && memory_mib <= 0) throw invalid_argument("Memory limit must be positive.");
        const uint64_t memory_limit = memory_mib ? static_cast<uint64_t>(memory_mib) * 1024 * 1024
                                                : physical_memory_budget();
        const auto affinity = limit_cpu(requested_cores);
        const State board = read_input(cin);
        validate_cards(board);
        if (mode_arg == "route-ranks") {
            measure_route_ranks(board, cin);
            return 0;
        }
        if (mode_arg == "refinement-space") {
            measure_refinement_space(board, cores, timeout, delay, memory_limit);
            return 0;
        }
        const auto start = Clock::now();
        const SearchControl control{start + chrono::milliseconds(timeout), nullptr, nullptr, memory_limit};
        SearchResult result;
        try {
            if (experiment == experiments.end()) {
                result = search(board, modes.at(mode_arg), cores, start, control, delay);
            } else {
                result = experimental_search(board, experiment->second, cores, start, control, delay);
            }
        } catch (const bad_alloc&) {
            result.status = SHENZHEN_MEMORY_LIMIT;
        }
        const double elapsed = chrono::duration<double, milli>(Clock::now() - start).count();
        const auto peak = process_memory();
        if (result.status == SHENZHEN_SOLVED) verify_solution(board, result.path);

        cout << "{\"status\":" << result.status << ",\"search_ms\":" << elapsed
             << ",\"expanded\":" << result.work.expanded << ",\"generated\":" << result.work.generated
             << ",\"hits\":" << result.work.hits << ",\"workers\":" << result.workers
             << ",\"hash_entries\":" << result.hash_entries << ",\"max_depth\":" << result.work.max_depth
             << ",\"pruned\":" << result.work.pruned << ",\"memory_budget_bytes\":" << memory_limit
             << ",\"switched_ms\":" << result.switched_ms << ",\"moves\":" << result.path.size()
             << ",\"peak_rss_bytes\":" << peak.peak_working_set
             << ",\"peak_commit_bytes\":" << peak.peak_committed
             << ",\"affinity\":" << affinity << ",\"cpu_budget\":" << cores << "}\n";
        if (result.status == SHENZHEN_SOLVED) {
            for (const auto& move : result.path) {
                write_move(cout, move);
                cout << '\n';
            }
        }
        return 0;
    } catch (const exception& error) {
        cerr << error.what() << '\n';
        return 2;
    }
}
