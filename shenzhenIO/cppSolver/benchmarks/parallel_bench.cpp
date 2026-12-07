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

RouteFeatures benchmark_route_weights{};
RouteProgressWeights benchmark_progress_weights{};
FoundationGateWeights benchmark_gate_weights{};

int benchmark_route_score(const State& state) {
    return weighted_route_score(route_features(state), benchmark_route_weights);
}

int benchmark_dynamic_route_score(const State& state) {
    return dynamic_route_score(state, benchmark_progress_weights);
}

int benchmark_gate_route_score(const State& state) {
    return foundation_gate_route_score(state, benchmark_gate_weights);
}

template<size_t size>
void write_features(const array<int, size>& features) {
    cout << '[';
    for (size_t i = 0; i < features.size(); ++i) {
        if (i) cout << ',';
        cout << features[i];
    }
    cout << ']';
}

void measure_route_ranks(State state, istream& input, bool include_features, bool include_progress, bool include_gate) {
    auto_reduce(state);
    const CompactSearchRules first{state.live, {}};
    const CompactSearchRules refinement{state.live, include_features ? legacy_short_route_policy : short_route_policy};
    cout << "{\"steps\":[";
    unsigned depth = 0;
    for (string expected; getline(input, expected);) {
        if (!expected.empty() && expected.back() == '\r') expected.pop_back();
        if (expected.empty()) continue;
        if (depth++) cout << ',';
        cout << "{\"chosen\":" << quoted(expected);
        if (include_progress || include_gate) {
            RouteProgress progress;
            const auto features = route_features<true, true>(state, &progress);
            cout << ",\"locked\":" << features[locked_cells] << ",\"foundations\":";
            write_features(progress.foundations);
        }
        cout << ",\"candidates\":[";
        bool comma = false;
        optional<State> next;
        for (const auto& action : generate_moves(state)) {
            const auto line = move_text(action);
            auto child = apply_move(state, action);
            if (comma) cout << ',';
            comma = true;
            const int score = refinement.score(child, depth);
            cout << "{\"move\":" << quoted(line) << ",\"first_score\":" << first.score(child, depth)
                 << ",\"refinement_score\":" << score;
            if (include_features) {
                RouteProgress progress;
                FoundationGateWeights gate;
                const auto features = include_progress ? route_features<true, true>(child, &progress)
                                     : include_gate ? route_features<true, false, true>(child, nullptr, &gate)
                                                       : route_features(child);
                if (score != static_cast<int>(depth) + weighted_route_score(features, legacy_route_weights)
                                                        * (state.live ? 2 : 1)
                    || legacy_route_score(child) != weighted_route_score(features, legacy_route_weights)) {
                    throw runtime_error("Route features changed the legacy score.");
                }
                cout << ",\"features\":";
                write_features(features);
                if (include_progress) {
                    cout << ",\"progress\":";
                    write_features(progress.features);
                } else if (include_gate) {
                    cout << ",\"progress\":";
                    write_features(gate);
                }
            }
            cout << '}';
            if (line == expected) next = std::move(child);
        }
        if (!next) throw invalid_argument("Route contains a move the solver would not generate: " + expected);
        state = std::move(*next);
        cout << "]}";
    }
    if (!is_goal(state)) throw invalid_argument("Route does not reach the goal.");
    cout << "]}\n";
}

void measure_refinement_space(const State& board, int cores, int timeout, int delay, uint64_t memory_limit,
                              bool total_budget, CompactSearchPolicy policy) {
    const auto start = Clock::now();
    const auto budget = chrono::milliseconds(timeout);
    const auto deadline = start + budget;
    const SearchControl first_control{total_budget ? deadline : start + chrono::seconds(20),
                                      nullptr, nullptr, memory_limit};
    ShenzhenFoundSolution first{};
    SearchResult result;
    try {
        result = compact_search(board, cores, start, first_control, delay, {}, &first);
    } catch (const bad_alloc&) {
        result.status = SHENZHEN_MEMORY_LIMIT;
    }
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
        const SearchControl limit{total_budget ? deadline : refinement_start + budget,
                                  nullptr, nullptr, memory_limit};
        try {
            refinement_status = limit.interrupt();
            if (refinement_status == SHENZHEN_SOLVED) {
                refinement_status = refine_short_route(board, cores, limit, result.path, details,
                                                      &hash_entries, &timeline, &work, policy);
            }
        } catch (const bad_alloc&) {
            refinement_status = SHENZHEN_MEMORY_LIMIT;
        }
        refinement_ms = chrono::duration<double, milli>(Clock::now() - refinement_start).count();
    }
    const double search_ms = chrono::duration<double, milli>(Clock::now() - start).count();
    const auto peak = process_memory();
    if (result.status == SHENZHEN_SOLVED) verify_solution(board, result.path);
    cout << "{\"first_status\":" << result.status << ",\"refinement_status\":" << refinement_status
         << ",\"first_steps\":" << first_steps << ",\"best_steps\":" << result.path.size()
         << ",\"first_solution_ms\":" << first.elapsed_ms << ",\"refinement_ms\":" << refinement_ms
         << ",\"search_ms\":" << search_ms << ",\"first_workers\":" << result.workers
         << ",\"switched_ms\":" << result.switched_ms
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

void measure_fast_optimal_space(const State& board, int cores, int timeout, int delay, uint64_t memory_limit) {
    const auto start = Clock::now();
    const auto budget = chrono::milliseconds(timeout);
    const auto deadline = start + budget;
    const SearchControl first_control{deadline, nullptr, nullptr, memory_limit};
    ShenzhenFoundSolution first{};
    SearchResult result;
    try {
        result = fast_solver::fast_first_search(board, cores, start, first_control, delay, &first);
    } catch (const bad_alloc&) {
        result.status = SHENZHEN_MEMORY_LIMIT;
    }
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
        const SearchControl limit{deadline, nullptr, nullptr, memory_limit};
        try {
            refinement_status = limit.interrupt();
            if (refinement_status == SHENZHEN_SOLVED) {
                refinement_status = fast_solver::fast_prove_optimal(
                    board, cores, limit, result.path, details, &hash_entries, &timeline, &work);
            }
        } catch (const bad_alloc&) {
            refinement_status = SHENZHEN_MEMORY_LIMIT;
        }
        refinement_ms = chrono::duration<double, milli>(Clock::now() - refinement_start).count();
    }
    const double search_ms = chrono::duration<double, milli>(Clock::now() - start).count();
    const auto peak = process_memory();
    if (result.status == SHENZHEN_SOLVED) verify_solution(board, result.path);
    cout << "{\"first_status\":" << result.status << ",\"refinement_status\":" << refinement_status
         << ",\"first_steps\":" << first_steps << ",\"best_steps\":" << result.path.size()
         << ",\"first_solution_ms\":" << first.elapsed_ms << ",\"refinement_ms\":" << refinement_ms
         << ",\"search_ms\":" << search_ms << ",\"first_workers\":" << result.workers
         << ",\"switched_ms\":" << result.switched_ms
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
        const bool include_progress = mode_arg == "route-progress";
        const bool include_gate = mode_arg == "route-gates";
        const bool route_replay = mode_arg == "route-ranks" || mode_arg == "route-features" || include_progress || include_gate;
        const bool weighted = mode_arg == "shortest-route-weights";
        const bool dynamic = mode_arg == "shortest-route-dynamic";
        const bool foundation_gate = mode_arg == "shortest-route-gate";
        const bool fast_legacy = mode_arg == "shortest-route-fast-legacy";
        const bool legacy = mode_arg == "shortest-route-legacy";
        const bool refinement_shortest = mode_arg == "shortest-route-refinement";
        const bool fast_shortest = mode_arg == "shortest-route";
        const bool shortest = fast_shortest || refinement_shortest || weighted || dynamic || foundation_gate || fast_legacy || legacy;
        if (mode_arg != "refinement-space" && !shortest && !route_replay &&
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
        if (route_replay) {
            measure_route_ranks(board, cin, mode_arg != "route-ranks", include_progress, include_gate);
            return 0;
        }
        if (fast_shortest) {
            measure_fast_optimal_space(board, cores, timeout, delay, memory_limit);
            return 0;
        }
        if (mode_arg == "refinement-space" || shortest) {
            auto policy = short_route_policy;
            if (weighted) {
                for (auto& weight : benchmark_route_weights) {
                    if (!(cin >> weight) || weight < -1000 || weight > 1000) {
                        throw invalid_argument("Expected one bounded integer weight per route feature.");
                    }
                }
                policy = {nullptr, blocked_without_buffer, benchmark_route_score};
            } else if (dynamic) {
                for (auto& weight : benchmark_progress_weights) {
                    if (!(cin >> weight) || weight < -1000 || weight > 1000) {
                        throw invalid_argument("Expected one bounded integer weight per progress feature.");
                    }
                }
                policy = {nullptr, blocked_without_buffer, benchmark_dynamic_route_score};
            } else if (foundation_gate) {
                for (auto& weight : benchmark_gate_weights) {
                    if (!(cin >> weight) || weight < -1000 || weight > 1000) {
                        throw invalid_argument("Expected one bounded integer weight per foundation-gate feature.");
                    }
                }
                policy = {nullptr, blocked_without_buffer, benchmark_gate_route_score};
            } else if (fast_legacy) {
                policy = {nullptr, blocked_without_buffer, legacy_route_score};
            } else if (legacy) {
                policy = legacy_short_route_policy;
            }
            measure_refinement_space(board, cores, timeout, delay, memory_limit, shortest, policy);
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
