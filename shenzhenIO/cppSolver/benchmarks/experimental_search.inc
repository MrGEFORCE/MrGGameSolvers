// Experimental search variants for the offline benchmark executable.
namespace {

enum class Experiment {
    compact, dependency, closure, combined, compact_adaptive, closure_adaptive, combined_adaptive
};

SearchResult experimental_search(State initial, Experiment mode, int cores, Clock::time_point start,
                                 const SearchControl& control, int switch_ms) {
    const bool combined = mode == Experiment::combined || mode == Experiment::combined_adaptive;
    const bool dependency = combined || mode == Experiment::dependency;
    const bool closure = combined || mode == Experiment::closure || mode == Experiment::closure_adaptive;
    const bool adaptive = mode == Experiment::compact_adaptive || mode == Experiment::closure_adaptive ||
                          mode == Experiment::combined_adaptive;
    CompactSearchPolicy policy;
    if (dependency) policy.ordering_penalty = legacy_short_route_policy.ordering_penalty;
    if (closure) policy.blocked = short_route_policy.blocked;
    return compact_search(std::move(initial), adaptive ? cores : 1, start, control, switch_ms, policy);
}

} // namespace
