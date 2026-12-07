// Ordering features. These weights do not supply lower bounds for pruning.
enum RouteFeature {
    tableau_cards, occupied_cells, locked_cells, exposed_dragons, ready_dragons,
    exposed_global_min, buried_global_min, global_min_blockers, top_run_links,
    relocations, empty_columns, tableau_runs, suit_min_blockers,
    exposed_suit_min, dragon_pairs, route_feature_count
};

using RouteFeatures = array<int, route_feature_count>;

enum ProgressFeature {
    foundation_total, foundation_spread, advanced_suit_blockers, following_rank_blockers,
    occupied_locked, no_buffer, run_progress, dragon_progress, progress_feature_count
};

using RouteProgressWeights = array<int, progress_feature_count>;

struct RouteProgress {
    array<int, 3> foundations{};
    RouteProgressWeights features{};
};

enum FoundationGateFeature {
    gate_runs, waiting_above_gate, gate_runs_delta, gate_wait_pressure, foundation_gate_feature_count
};

using FoundationGateWeights = array<int, foundation_gate_feature_count>;

// Count the union of the blocking runs in each column above cards needed
// to raise the automatic-home limit. This is an ordering estimate.
FoundationGateWeights foundation_gate_features(const State& state, int slowest, int old_blockers) {
    if (slowest >= 10) return {};
    const int limit = state.live ? max(2, slowest) : slowest;
    auto at_gate = [&](const Card& card) {
        return is_number_card(card) && get_value(card) <= limit;
    };
    auto waiting = [&](const Card& card) {
        return is_number_card(card) && get_value(card) == limit + 1;
    };
    int runs = 0, waiting_count = 0;
    for (const auto& column : state.cols) {
        if (column.empty()) continue;
        waiting_count += waiting(column.back());
        array<bool, 3> one_below{};
        auto deepest = find_if(column.begin(), column.end(), at_gate);
        if (deepest == column.end()) continue;
        if (get_value(*deepest) == 1) one_below[suits.find(get_suit(*deepest))] = true;
        bool previous_blocked = false;
        for (auto card = next(deepest); card != column.end(); ++card) {
            bool blocked = !at_gate(*card);
            if (!blocked) {
                const auto suit = suits.find(get_suit(*card));
                if (get_value(*card) == 1) one_below[suit] = true;
                else if (limit == 2) blocked = one_below[suit];
            }
            runs += blocked && (!previous_blocked || !can_stack_on(*card, *prev(card)));
            previous_blocked = blocked;
        }
    }
    for (const auto& card : state.free) waiting_count += waiting(card);
    return {runs, waiting_count, runs - old_blockers, runs * waiting_count};
}

template<bool extra = true, bool dynamic = false, bool gate = false>
RouteFeatures route_features(const State& state, RouteProgress* progress = nullptr,
                             FoundationGateWeights* foundation_gate = nullptr) {
    static_assert(!(dynamic || gate) || extra);
    RouteFeatures features{};
    array<int, 10> rank_counts{}, rank_exposed{}, rank_blockers{};
    array<int, 3> dragon_counts{}, suit_ranks{10, 10, 10}, suit_blockers{}, suit_exposed{};
    array<array<int, 10>, dynamic ? 3 : 0> suit_rank_blockers{};
    int lowest_rank = 10;
    auto observe_number = [&](const Card& card, bool exposed, int blockers) {
        const int rank = get_value(card);
        lowest_rank = min(lowest_rank, rank);
        ++rank_counts[rank];
        rank_exposed[rank] += exposed;
        rank_blockers[rank] += blockers;
        if constexpr (extra) {
            const auto suit = suits.find(get_suit(card));
            if constexpr (dynamic) suit_rank_blockers[suit][rank] = blockers;
            if (rank < suit_ranks[suit]) {
                suit_ranks[suit] = rank;
                suit_blockers[suit] = blockers;
                suit_exposed[suit] = exposed;
            }
        }
    };
    auto expose_dragon = [&](const Card& card) {
        const auto dragon = find(word_cards.begin(), word_cards.end(), card);
        if (dragon != word_cards.end()) ++dragon_counts[dragon - word_cards.begin()];
    };

    for (const auto& column : state.cols) {
        if (column.empty()) {
            if constexpr (extra) ++features[empty_columns];
            continue;
        }
        features[tableau_cards] += static_cast<int>(column.size());
        expose_dragon(column.back());
        int blockers = 0;
        for (size_t i = column.size(); i > 0; --i) {
            const auto& card = column[i - 1];
            if (is_number_card(card)) observe_number(card, i == column.size(), blockers);
            if (i == 1 || !can_stack_on(card, column[i - 2])) {
                ++blockers;
            } else if (!blockers) {
                ++features[top_run_links];
            }
        }
        if constexpr (extra) features[tableau_runs] += blockers;
    }
    for (const auto& card : state.free) {
        if (card == "USED") {
            ++features[locked_cells];
        } else if (!card.empty()) {
            ++features[occupied_cells];
            if (is_number_card(card)) observe_number(card, true, 0);
            else expose_dragon(card);
        }
    }
    for (size_t i = 0; i < dragon_counts.size(); ++i) {
        const int count = dragon_counts[i];
        features[exposed_dragons] += count;
        features[ready_dragons] += count == 4 && collection_slot(state, word_cards[i]) >= 0;
        if constexpr (extra) features[dragon_pairs] += count * (count - 1) / 2;
    }
    if (lowest_rank < 10) {
        features[exposed_global_min] = rank_exposed[lowest_rank];
        features[buried_global_min] = rank_counts[lowest_rank] - rank_exposed[lowest_rank];
        features[global_min_blockers] = rank_blockers[lowest_rank];
    }
    features[relocations] = forced_relocations(state);
    if constexpr (extra) {
        for (size_t i = 0; i < suit_ranks.size(); ++i) {
            features[suit_min_blockers] += suit_blockers[i];
            features[exposed_suit_min] += suit_exposed[i];
        }
    }
    if constexpr (dynamic) {
        auto& context = progress->features;
        const int slowest = *min_element(suit_ranks.begin(), suit_ranks.end());
        for (size_t i = 0; i < suit_ranks.size(); ++i) {
            const int next = suit_ranks[i];
            progress->foundations[i] = next - 1;
            context[foundation_total] += next - 1;
            context[advanced_suit_blockers] += (next - slowest) * suit_blockers[i];
            if (next < 9) context[following_rank_blockers] += suit_rank_blockers[i][next + 1];
        }
        context[foundation_spread] = context[foundation_total] - 3 * (slowest - 1);
        context[occupied_locked] = features[occupied_cells] * features[locked_cells];
        context[no_buffer] = features[empty_columns] == 0 && features[occupied_cells] + features[locked_cells] == 3;
        context[run_progress] = context[foundation_total] * features[tableau_runs] / 6;
        context[dragon_progress] = context[foundation_total] * features[dragon_pairs] / 6;
    }
    if constexpr (gate) {
        *foundation_gate = foundation_gate_features(state, lowest_rank, features[global_min_blockers]);
    }
    return features;
}

constexpr RouteFeatures legacy_route_weights{2, 3, -20, -3, -2, -15, 5, 4, -2, 4};

int weighted_route_score(const RouteFeatures& features, const RouteFeatures& weights) {
    int score = 0;
    for (size_t i = 0; i < features.size(); ++i) score += features[i] * weights[i];
    return score;
}

int legacy_route_score(const State& state) {
    return weighted_route_score(route_features<false>(state), legacy_route_weights);
}

// Rounded, scaled blend of the original and learned weights. The lower
// magnitude leaves more influence to the number of moves already played.
constexpr RouteFeatures refinement_route_weights{1, 8, -14, 0, -9, -3, -1, 3, -1, 5, 0, 3, 1, -1, -1};

int refinement_route_score(const State& state) {
    return weighted_route_score(route_features(state), refinement_route_weights);
}

template<size_t size>
int weighted_adjustment(const array<int, size>& features, const array<int, size>& weights) {
    int adjustment = 0;
    for (size_t i = 0; i < weights.size(); ++i) adjustment += features[i] * weights[i];
    // The experimental weights are stored in eighths of a score point.
    return (adjustment + (adjustment < 0 ? -4 : 4)) / 8;
}

int dynamic_route_score(const State& state, const RouteProgressWeights& weights) {
    RouteProgress progress;
    const int base = weighted_route_score(route_features<true, true>(state, &progress), refinement_route_weights);
    return base + weighted_adjustment(progress.features, weights);
}

int foundation_gate_route_score(const State& state, const FoundationGateWeights& weights) {
    FoundationGateWeights features;
    const int base = weighted_route_score(route_features<true, false, true>(state, nullptr, &features),
                                           refinement_route_weights);
    return base + weighted_adjustment(features, weights);
}
