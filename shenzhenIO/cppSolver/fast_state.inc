// Pure-POD, allocation-free game state and transition engine.
// Designed for high-throughput CPU optimal proofs and direct reuse in CUDA kernels.

namespace fast_solver {

// Card encoding (0..32), identical to compact_search.inc:
//   0: empty / terminator
//   1..9:   r1..r9 (suit 0)
//   10..18: g1..g9 (suit 1)
//   19..27: b1..b9 (suit 2)
//   28..30: bai, fa, zh (dragons)
//   31:     hua (flower)
//   32:     USED (locked free cell)
constexpr uint8_t CARD_EMPTY = 0;
constexpr uint8_t CARD_WORD_FIRST = 28;
constexpr uint8_t CARD_WORD_LAST = 30;
constexpr uint8_t CARD_HUA = 31;
constexpr uint8_t CARD_USED = 32;

constexpr uint8_t CARD_SUIT[33] = {
    3,
    0, 0, 0, 0, 0, 0, 0, 0, 0,
    1, 1, 1, 1, 1, 1, 1, 1, 1,
    2, 2, 2, 2, 2, 2, 2, 2, 2,
    3, 3, 3, 3, 3
};

constexpr uint8_t CARD_RANK[33] = {
    0,
    1, 2, 3, 4, 5, 6, 7, 8, 9,
    1, 2, 3, 4, 5, 6, 7, 8, 9,
    1, 2, 3, 4, 5, 6, 7, 8, 9,
    0, 0, 0, 0, 0
};

constexpr uint16_t CARD_RANK_BIT[33] = {
    0,
    1u << 0, 1u << 1, 1u << 2, 1u << 3, 1u << 4, 1u << 5, 1u << 6, 1u << 7, 1u << 8,
    1u << 0, 1u << 1, 1u << 2, 1u << 3, 1u << 4, 1u << 5, 1u << 6, 1u << 7, 1u << 8,
    1u << 0, 1u << 1, 1u << 2, 1u << 3, 1u << 4, 1u << 5, 1u << 6, 1u << 7, 1u << 8,
    0, 0, 0, 0, 0
};

// Bitmask of cards c (1..27) that can legally stack ON TOP OF `below`.
constexpr uint32_t build_stack_mask(uint8_t below) {
    if (below < 1 || below > 27) return 0;
    const uint8_t bsuit = CARD_SUIT[below];
    const uint8_t brank = CARD_RANK[below];
    if (brank <= 1) return 0;
    uint32_t mask = 0;
    for (uint8_t s = 0; s < 3; ++s) {
        if (s == bsuit) continue;
        const uint8_t c = static_cast<uint8_t>(s * 9 + (brank - 1));
        mask |= (1u << c);
    }
    return mask;
}

constexpr uint32_t CAN_STACK_ON_MASK[33] = {
    build_stack_mask(0),  build_stack_mask(1),  build_stack_mask(2),  build_stack_mask(3),
    build_stack_mask(4),  build_stack_mask(5),  build_stack_mask(6),  build_stack_mask(7),
    build_stack_mask(8),  build_stack_mask(9),  build_stack_mask(10), build_stack_mask(11),
    build_stack_mask(12), build_stack_mask(13), build_stack_mask(14), build_stack_mask(15),
    build_stack_mask(16), build_stack_mask(17), build_stack_mask(18), build_stack_mask(19),
    build_stack_mask(20), build_stack_mask(21), build_stack_mask(22), build_stack_mask(23),
    build_stack_mask(24), build_stack_mask(25), build_stack_mask(26), build_stack_mask(27),
    build_stack_mask(28), build_stack_mask(29), build_stack_mask(30), build_stack_mask(31),
    build_stack_mask(32)
};

inline bool is_number(uint8_t c) { return c >= 1 && c <= 27; }
inline bool is_word(uint8_t c) { return c >= CARD_WORD_FIRST && c <= CARD_WORD_LAST; }

inline bool can_stack(uint8_t card, uint8_t below) {
    return card <= 27 && ((CAN_STACK_ON_MASK[below] >> card) & 1u) != 0;
}

inline int lowest_from_mask(uint16_t mask) {
    return mask ? (__builtin_ctz(static_cast<unsigned>(mask)) + 1) : 10;
}

struct FastState {
    uint8_t cols[8][40];
    uint8_t len[8];
    uint8_t free[3];
    uint8_t live;
};

struct FastAction {
    // Same encoding as PackedAction:
    //   0..7:   col0..col7
    //   8..10:  free0..free2
    //   11..13: homer, homeg, homeb
    //   14..16: bai, fa, zh (Collect)
    uint8_t from;
    uint8_t to;
    uint8_t count;
};

struct Hash128 {
    uint64_t h1;
    uint64_t h2;
};

inline FastState to_fast_state(const State& state) {
    FastState s{};
    s.live = state.live ? 1 : 0;
    for (int c = 0; c < 8; ++c) {
        const auto& col = state.cols[c];
        s.len[c] = static_cast<uint8_t>(col.size());
        for (size_t i = 0; i < col.size(); ++i) {
            s.cols[c][i] = card_code(col[i]);
        }
    }
    for (int j = 0; j < 3; ++j) {
        s.free[j] = card_code(state.free[j]);
    }
    return s;
}

inline PackedBoard fast_pack_raw(const FastState& s) {
    PackedBoard packed{};
    int idx = 0;
    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        for (uint8_t i = 0; i < l; ++i) packed[idx++] = s.cols[c][i];
        packed[idx++] = 0;
    }
    packed[idx++] = s.free[0];
    packed[idx++] = s.free[1];
    packed[idx++] = s.free[2];
    return packed;
}

inline void fast_unpack(const PackedBoard& packed, bool live, FastState& s) {
    s.live = live ? 1 : 0;
    int idx = 0;
    for (int c = 0; c < 8; ++c) {
        uint8_t l = 0;
        uint8_t v;
        while ((v = packed[idx++]) != 0) {
            s.cols[c][l++] = v;
        }
        s.len[c] = l;
    }
    s.free[0] = packed[idx++];
    s.free[1] = packed[idx++];
    s.free[2] = packed[idx++];
}

inline bool fast_is_goal(const FastState& s) {
    for (int c = 0; c < 8; ++c) {
        if (s.len[c] != 0) return false;
    }
    for (int j = 0; j < 3; ++j) {
        if (s.free[j] != CARD_EMPTY && s.free[j] != CARD_USED) return false;
    }
    return true;
}

inline void fast_auto_reduce(FastState& s) {
    uint16_t suit_mask[3] = {0, 0, 0};
    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        for (uint8_t i = 0; i < l; ++i) {
            const uint8_t card = s.cols[c][i];
            if (is_number(card)) suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
        }
    }
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (is_number(card)) suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
    }

    int lowest[3] = {
        lowest_from_mask(suit_mask[0]),
        lowest_from_mask(suit_mask[1]),
        lowest_from_mask(suit_mask[2])
    };
    const int floor_limit = s.live ? 2 : 0;
    auto current_limit = [&]() {
        int m = lowest[0] < lowest[1] ? lowest[0] : lowest[1];
        if (lowest[2] < m) m = lowest[2];
        return m > floor_limit ? m : floor_limit;
    };

    int limit = current_limit();
    bool changed;
    do {
        changed = false;
        for (int c = 0; c < 8; ++c) {
            while (s.len[c] > 0) {
                const uint8_t top = s.cols[c][s.len[c] - 1];
                if (s.live && top == CARD_HUA) {
                    --s.len[c];
                    changed = true;
                    continue;
                }
                if (is_number(top)) {
                    const uint8_t su = CARD_SUIT[top];
                    const uint8_t rk = CARD_RANK[top];
                    if (rk <= limit && rk == lowest[su]) {
                        --s.len[c];
                        suit_mask[su] &= ~CARD_RANK_BIT[top];
                        lowest[su] = lowest_from_mask(suit_mask[su]);
                        limit = current_limit();
                        changed = true;
                        continue;
                    }
                }
                break;
            }
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (s.live && card == CARD_HUA) {
                s.free[j] = CARD_EMPTY;
                changed = true;
            } else if (is_number(card)) {
                const uint8_t su = CARD_SUIT[card];
                const uint8_t rk = CARD_RANK[card];
                if (rk <= limit && rk == lowest[su]) {
                    s.free[j] = CARD_EMPTY;
                    suit_mask[su] &= ~CARD_RANK_BIT[card];
                    lowest[su] = lowest_from_mask(suit_mask[su]);
                    limit = current_limit();
                    changed = true;
                }
            }
        }
    } while (changed);
}

inline int fast_movable_run_length(const FastState& s, int col) {
    const int l = s.len[col];
    if (l == 0) return 0;
    int first = l - 1;
    while (first > 0 && can_stack(s.cols[col][first], s.cols[col][first - 1])) {
        --first;
    }
    return l - first;
}

inline int fast_collection_slot(const FastState& s, uint8_t word) {
    for (int j = 0; j < 3; ++j) {
        if (s.free[j] == CARD_EMPTY || s.free[j] == word) return j;
    }
    return -1;
}

// Generate all canonical-unique legal moves into `out` and return the count.
// Eliminates only exact canonical symmetries (interchangeable empty columns/cells,
// identical duplicate cards in free cells, and moving an entire column into an empty column).
inline int fast_generate_moves(const FastState& s, FastAction* out) {
    int count = 0;

    // 1. Dragon collection
    uint8_t exposed_words[3] = {0, 0, 0};
    uint16_t suit_mask[3] = {0, 0, 0};
    int first_empty_col = -1;

    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        if (l == 0) {
            if (first_empty_col < 0) first_empty_col = c;
            continue;
        }
        const uint8_t top = s.cols[c][l - 1];
        if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
        if (s.live) {
            for (uint8_t i = 0; i < l; ++i) {
                const uint8_t card = s.cols[c][i];
                if (is_number(card)) suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
            }
        }
    }
    int first_empty_free = -1;
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card == CARD_EMPTY) {
            if (first_empty_free < 0) first_empty_free = j;
        } else if (is_word(card)) {
            ++exposed_words[card - CARD_WORD_FIRST];
        } else if (s.live && is_number(card)) {
            suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
        }
    }

    for (uint8_t w = 0; w < 3; ++w) {
        if (exposed_words[w] == 4) {
            const uint8_t word_code = static_cast<uint8_t>(CARD_WORD_FIRST + w);
            const int slot = fast_collection_slot(s, word_code);
            if (slot >= 0) {
                out[count++] = {static_cast<uint8_t>(14 + w), static_cast<uint8_t>(8 + slot), 0};
            }
        }
    }

    // 2. Manual home moves (live rules)
    if (s.live) {
        const int lowest[3] = {
            lowest_from_mask(suit_mask[0]),
            lowest_from_mask(suit_mask[1]),
            lowest_from_mask(suit_mask[2])
        };
        for (int c = 0; c < 8; ++c) {
            if (s.len[c] == 0) continue;
            const uint8_t top = s.cols[c][s.len[c] - 1];
            if (is_number(top)) {
                const uint8_t su = CARD_SUIT[top];
                if (CARD_RANK[top] == lowest[su]) {
                    out[count++] = {static_cast<uint8_t>(c), static_cast<uint8_t>(11 + su), 1};
                }
            }
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_number(card)) {
                const uint8_t su = CARD_SUIT[card];
                if (CARD_RANK[card] == lowest[su]) {
                    out[count++] = {static_cast<uint8_t>(8 + j), static_cast<uint8_t>(11 + su), 1};
                }
            }
        }
    }

    // 3. Column -> Column (whole run and partial runs)
    for (int from = 0; from < 8; ++from) {
        const int src_len = s.len[from];
        if (src_len == 0) continue;
        const int run_len = fast_movable_run_length(s, from);
        for (int cnt = run_len; cnt > 0; --cnt) {
            const uint8_t first = s.cols[from][src_len - cnt];
            for (int to = 0; to < 8; ++to) {
                if (from == to) continue;
                const int dst_len = s.len[to];
                if (dst_len == 0) {
                    // Only target the first empty column, and skip moving the entire column (canonical no-op).
                    if (to == first_empty_col && cnt < src_len) {
                        out[count++] = {static_cast<uint8_t>(from), static_cast<uint8_t>(to), static_cast<uint8_t>(cnt)};
                    }
                } else if (can_stack(first, s.cols[to][dst_len - 1])) {
                    out[count++] = {static_cast<uint8_t>(from), static_cast<uint8_t>(to), static_cast<uint8_t>(cnt)};
                }
            }
        }
    }

    // 4. Column -> Free cell (only first empty free cell)
    if (first_empty_free >= 0) {
        const uint8_t dst = static_cast<uint8_t>(8 + first_empty_free);
        for (int from = 0; from < 8; ++from) {
            if (s.len[from] > 0) {
                out[count++] = {static_cast<uint8_t>(from), dst, 1};
            }
        }
    }

    // 5. Free cell -> Column (skip duplicate identical cards in free cells; only first empty col)
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card == CARD_EMPTY || card == CARD_USED) continue;
        bool duplicate = false;
        for (int k = 0; k < j; ++k) {
            if (s.free[k] == card) { duplicate = true; break; }
        }
        if (duplicate) continue;
        for (int to = 0; to < 8; ++to) {
            const int dst_len = s.len[to];
            if (dst_len == 0) {
                if (to == first_empty_col) {
                    out[count++] = {static_cast<uint8_t>(8 + j), static_cast<uint8_t>(to), 1};
                }
            } else if (can_stack(card, s.cols[to][dst_len - 1])) {
                out[count++] = {static_cast<uint8_t>(8 + j), static_cast<uint8_t>(to), 1};
            }
        }
    }

    return count;
}

inline void fast_apply_move(const FastState& src, const FastAction& act, FastState& dst) {
    dst = src;
    if (act.from >= 14) {
        // Collect dragon
        const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + (act.from - 14));
        for (int c = 0; c < 8; ++c) {
            if (dst.len[c] > 0 && dst.cols[c][dst.len[c] - 1] == word) {
                --dst.len[c];
            }
        }
        for (int j = 0; j < 3; ++j) {
            if (dst.free[j] == word) dst.free[j] = CARD_EMPTY;
        }
        dst.free[act.to - 8] = CARD_USED;
    } else if (act.to >= 11) {
        // Move to home
        if (act.from < 8) {
            --dst.len[act.from];
        } else {
            dst.free[act.from - 8] = CARD_EMPTY;
        }
    } else if (act.from < 8) {
        if (act.to < 8) {
            // Column -> Column
            const uint8_t src_len = dst.len[act.from];
            const uint8_t start = static_cast<uint8_t>(src_len - act.count);
            uint8_t dst_len = dst.len[act.to];
            for (uint8_t i = 0; i < act.count; ++i) {
                dst.cols[act.to][dst_len++] = dst.cols[act.from][start + i];
            }
            dst.len[act.to] = dst_len;
            dst.len[act.from] = start;
        } else {
            // Column -> Free
            dst.free[act.to - 8] = dst.cols[act.from][--dst.len[act.from]];
        }
    } else {
        // Free -> Column
        const uint8_t card = dst.free[act.from - 8];
        dst.free[act.from - 8] = CARD_EMPTY;
        dst.cols[act.to][dst.len[act.to]++] = card;
    }
    fast_auto_reduce(dst);
}

// Native-integer version of blocked_without_buffer (exact same relaxation semantics).
inline bool fast_blocked_without_buffer(const FastState& s) {
    if (!s.live) return false;
    if (s.free[0] == CARD_EMPTY || s.free[1] == CARD_EMPTY || s.free[2] == CARD_EMPTY) return false;
    for (int c = 0; c < 8; ++c) {
        if (s.len[c] == 0) return false;
    }

    uint8_t heights[8];
    uint8_t cells[3] = {s.free[0], s.free[1], s.free[2]};
    uint16_t remaining[3] = {0, 0, 0};
    uint16_t support[3] = {0, 0, 0};

    for (int c = 0; c < 8; ++c) {
        heights[c] = s.len[c];
        for (uint8_t i = 0; i < heights[c]; ++i) {
            const uint8_t card = s.cols[c][i];
            if (is_number(card)) remaining[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
        }
    }
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = cells[j];
        if (is_number(card)) remaining[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
    }

    auto home = [&](uint8_t card) {
        if (!is_number(card)) return false;
        const uint16_t lower_ranks = static_cast<uint16_t>(CARD_RANK_BIT[card] - 1u);
        return (remaining[CARD_SUIT[card]] & lower_ranks) == 0;
    };
    auto fits = [&](uint8_t card) {
        if (!is_number(card) || CARD_RANK[card] == 9) return false;
        const uint8_t su = CARD_SUIT[card];
        const uint16_t next_rank = static_cast<uint16_t>(CARD_RANK_BIT[card] << 1);
        const uint16_t other = static_cast<uint16_t>(
            support[su == 0 ? 1 : 0] | support[su == 2 ? 1 : 2]
        );
        return (other & next_rank) != 0;
    };

    bool changed;
    do {
        changed = false;
        uint8_t exposed_words[3] = {0, 0, 0};
        for (int c = 0; c < 8; ++c) {
            const uint8_t card = s.cols[c][heights[c] - 1];
            if (is_number(card)) support[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
            else if (is_word(card)) ++exposed_words[card - CARD_WORD_FIRST];
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = cells[j];
            if (home(card) || fits(card)) return false;
            if (is_word(card)) ++exposed_words[card - CARD_WORD_FIRST];
        }

        bool collect[3] = {false, false, false};
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = cells[j];
            if (is_word(card) && exposed_words[card - CARD_WORD_FIRST] == 4) {
                int copies = (cells[0] == card) + (cells[1] == card) + (cells[2] == card);
                if (copies > 1) return false;
                collect[card - CARD_WORD_FIRST] = true;
            }
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = cells[j];
            if (is_word(card) && collect[card - CARD_WORD_FIRST]) cells[j] = CARD_USED;
        }

        for (int c = 0; c < 8; ++c) {
            uint8_t h = heights[c];
            const uint8_t top = s.cols[c][h - 1];
            uint8_t keep = h;
            if (home(top) || top == CARD_HUA || (is_word(top) && collect[top - CARD_WORD_FIRST])) {
                keep = static_cast<uint8_t>(h - 1);
            }
            for (uint8_t j = h; j > 0; --j) {
                const uint8_t card = s.cols[c][j - 1];
                if (j < h && !can_stack(s.cols[c][j], card)) break;
                if (fits(card)) keep = static_cast<uint8_t>(j - 1);
            }
            if (keep == 0) return false;
            while (h > keep) {
                const uint8_t card = s.cols[c][--h];
                if (is_number(card)) {
                    const uint8_t su = CARD_SUIT[card];
                    const uint16_t bit = CARD_RANK_BIT[card];
                    support[su] |= bit;
                    remaining[su] &= ~bit;
                }
                changed = true;
            }
            heights[c] = h;
        }
    } while (changed);
    return true;
}

// Provably admissible AND consistent lower bound h_lb(s) <= d*(s).
// Proof sketch:
//   1. Each uncollected dragon suit still on the board requires 1 Collect action.
//   2. A number card `x` in column `c` above a lower same-suit card OR above any
//      number card `y` with rank(x) > max(floor_limit, rank(y)) can NEVER leave
//      column `c` via auto_reduce while `y` stays below it; thus `x` must leave
//      via a manual Transfer.
//   3. A dragon card `w` above another copy of the same dragon `w` in the same
//      column cannot be collected while the lower copy is covered, and never stacks
//      with any other card; thus it must leave via a manual Transfer.
//   4. Distinct maximal stackable runs cannot share the first departure Transfer
//      of their flagged cards, and Transfer actions are disjoint from Collect actions.
//   5. Any single action decreases this count by at most 1 (consistent).
inline int fast_lower_bound(const FastState& s) {
    int total = 0;
    uint8_t dragon_present = 0;
    const int floor_limit = s.live ? 2 : 0;
    bool has_cards = false;

    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        if (l == 0) continue;
        has_cards = true;
        int lowest_suit[3] = {10, 10, 10};
        int lowest_any = 10;
        uint8_t dragon_below = 0;
        bool must_move = false;

        for (uint8_t i = 0; i < l; ++i) {
            const uint8_t card = s.cols[c][i];
            if (i > 0 && !can_stack(card, s.cols[c][i - 1])) {
                total += must_move;
                must_move = false;
            }
            if (is_number(card)) {
                const uint8_t su = CARD_SUIT[card];
                const int rk = CARD_RANK[card];
                const int any_thresh = lowest_any > floor_limit ? lowest_any : floor_limit;
                if (rk > lowest_suit[su] || rk > any_thresh) {
                    must_move = true;
                }
                if (rk < lowest_suit[su]) lowest_suit[su] = rk;
                if (rk < lowest_any) lowest_any = rk;
            } else if (is_word(card)) {
                const uint8_t bit = static_cast<uint8_t>(1u << (card - CARD_WORD_FIRST));
                dragon_present |= bit;
                if (dragon_below & bit) {
                    must_move = true;
                }
                dragon_below |= bit;
            }
        }
        total += must_move;
    }

    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card != CARD_EMPTY && card != CARD_USED) {
            has_cards = true;
            if (is_word(card)) {
                dragon_present |= static_cast<uint8_t>(1u << (card - CARD_WORD_FIRST));
            }
        }
    }

    total += __builtin_popcount(static_cast<unsigned>(dragon_present));
    if (total == 0 && has_cards) total = 1;
    return total;
}

inline uint64_t wy_mix(uint64_t a, uint64_t b) {
    __uint128_t r = static_cast<__uint128_t>(a) * static_cast<__uint128_t>(b);
    return static_cast<uint64_t>(r) ^ static_cast<uint64_t>(r >> 64);
}

// Permutation-invariant 128-bit hash of the canonicalized board (columns sorted by
// (len, content), free cells sorted ascending).
inline Hash128 fast_canonical_hash(const FastState& s) {
    uint8_t order[8] = {0, 1, 2, 3, 4, 5, 6, 7};
    auto col_less = [&](uint8_t a, uint8_t b) {
        if (s.len[a] != s.len[b]) return s.len[a] < s.len[b];
        const uint8_t l = s.len[a];
        if (l == 0) return false;
        return memcmp(s.cols[a], s.cols[b], l) < 0;
    };
    for (int i = 1; i < 8; ++i) {
        const uint8_t key = order[i];
        int j = i - 1;
        while (j >= 0 && col_less(key, order[j])) {
            order[j + 1] = order[j];
            --j;
        }
        order[j + 1] = key;
    }

    uint8_t f0 = s.free[0], f1 = s.free[1], f2 = s.free[2];
    if (f0 > f1) { uint8_t t = f0; f0 = f1; f1 = t; }
    if (f1 > f2) { uint8_t t = f1; f1 = f2; f2 = t; }
    if (f0 > f1) { uint8_t t = f0; f0 = f1; f1 = t; }

    alignas(8) uint8_t raw[56] = {};
    int idx = 0;
    for (int k = 0; k < 8; ++k) {
        const uint8_t c = order[k];
        const uint8_t l = s.len[c];
        if (l > 0) {
            memcpy(raw + idx, s.cols[c], l);
            idx += l;
        }
        raw[idx++] = 0;
    }
    raw[idx++] = f0;
    raw[idx++] = f1;
    raw[idx++] = f2;

    uint64_t w[7];
    memcpy(w, raw, 56);

    constexpr uint64_t S0 = 0xa0761d6478bd642full;
    constexpr uint64_t S1 = 0xe7037ed1a0b428dbull;
    constexpr uint64_t S2 = 0x8ebc6af09c88c6e3ull;
    constexpr uint64_t S3 = 0x589965cc75374cc3ull;

    uint64_t a = S0 ^ wy_mix(w[0] ^ S1, w[1] ^ S2);
    uint64_t b = S3 ^ wy_mix(w[2] ^ S2, w[3] ^ S1);
    a = wy_mix(a ^ w[4], b ^ S0);
    b = wy_mix(b ^ w[5], a ^ S3);
    const uint64_t h1 = wy_mix(a ^ w[6], b ^ S1);
    const uint64_t h2 = wy_mix(b ^ (w[6] + S2), h1 ^ S0);
    return {h1, h2};
}

// Fast POD version of the Stage-1 ordering heuristic (mirrors solver.cpp::heuristic).
inline int fast_first_heuristic(const FastState& s) {
    int h = 0;
    uint8_t exposed_words[3] = {0, 0, 0};
    int min_value = 10;
    int rank_total[10] = {};
    int rank_exposed[10] = {};

    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        h += static_cast<int>(l) * 2;
        if (l == 0) continue;
        const uint8_t top = s.cols[c][l - 1];
        if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
        else if (is_number(top)) ++rank_exposed[CARD_RANK[top]];
        for (uint8_t i = 0; i < l; ++i) {
            const uint8_t card = s.cols[c][i];
            if (is_number(card)) {
                const int rk = CARD_RANK[card];
                if (rk < min_value) min_value = rk;
                ++rank_total[rk];
            }
        }
    }

    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card == CARD_USED) {
            h -= 20;
        } else if (card != CARD_EMPTY) {
            h += 3;
            if (is_word(card)) {
                ++exposed_words[card - CARD_WORD_FIRST];
            } else if (is_number(card)) {
                const int rk = CARD_RANK[card];
                if (rk < min_value) min_value = rk;
                ++rank_total[rk];
                ++rank_exposed[rk];
            }
        }
    }

    for (int w = 0; w < 3; ++w) {
        if (exposed_words[w] > 0) {
            h -= static_cast<int>(exposed_words[w]) * 3;
            if (exposed_words[w] == 4 && fast_collection_slot(s, static_cast<uint8_t>(CARD_WORD_FIRST + w)) >= 0) {
                h -= 2;
            }
        }
    }

    if (min_value < 10) {
        const int exp_cnt = rank_exposed[min_value];
        const int tot_cnt = rank_total[min_value];
        h -= exp_cnt * 15;
        h += (tot_cnt - exp_cnt) * 5;
    }

    for (int c = 0; c < 8; ++c) {
        const int l = s.len[c];
        if (l == 0) continue;
        const int run_len = fast_movable_run_length(s, c);
        h -= (run_len - 1) * 2;
        int blocking_groups = 0;
        for (int i = l - 1; i >= 0; --i) {
            const uint8_t card = s.cols[c][i];
            if (is_number(card) && CARD_RANK[card] == min_value) {
                h += blocking_groups * 4;
            }
            if (i == 0 || !can_stack(card, s.cols[c][i - 1])) {
                ++blocking_groups;
            }
        }
    }
    return h;
}

} // namespace fast_solver
