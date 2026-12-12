// Pure-POD, allocation-free game state and transition engine.
// Designed for high-throughput CPU optimal proofs and direct reuse in CUDA kernels.

#ifdef __CUDACC__
#define SHENZHEN_HD __host__ __device__
#else
#define SHENZHEN_HD
#endif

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

#ifdef __CUDACC__
struct DeviceRuleTables {
    uint8_t suit[33]{};
    uint8_t rank[33]{};
    uint16_t rank_bit[33]{};
    uint32_t stack[33]{};

    constexpr DeviceRuleTables() {
        for (int i = 0; i < 33; ++i) {
            suit[i] = CARD_SUIT[i];
            rank[i] = CARD_RANK[i];
            rank_bit[i] = CARD_RANK_BIT[i];
            stack[i] = CAN_STACK_ON_MASK[i];
        }
    }
};
static __device__ __constant__ DeviceRuleTables device_rules{};
#endif

#ifdef __CUDA_ARCH__
#define CARD_SUIT device_rules.suit
#define CARD_RANK device_rules.rank
#define CARD_RANK_BIT device_rules.rank_bit
#define CAN_STACK_ON_MASK device_rules.stack
#endif

SHENZHEN_HD inline int bit_ctz(unsigned mask) {
#ifdef __CUDA_ARCH__
    return __ffs(static_cast<int>(mask)) - 1;
#elif defined(_MSC_VER)
    unsigned long index;
    _BitScanForward(&index, mask);
    return static_cast<int>(index);
#else
    return __builtin_ctz(mask);
#endif
}

SHENZHEN_HD inline int bit_popcount(unsigned mask) {
#ifdef __CUDA_ARCH__
    return __popc(mask);
#elif defined(_MSC_VER)
    return static_cast<int>(__popcnt(mask));
#else
    return __builtin_popcount(mask);
#endif
}

SHENZHEN_HD inline bool is_number(uint8_t c) { return c >= 1 && c <= 27; }
SHENZHEN_HD inline bool is_word(uint8_t c) { return c >= CARD_WORD_FIRST && c <= CARD_WORD_LAST; }

SHENZHEN_HD inline bool can_stack(uint8_t card, uint8_t below) {
    return card <= 27 && ((CAN_STACK_ON_MASK[below] >> card) & 1u) != 0;
}

SHENZHEN_HD inline int lowest_from_mask(uint16_t mask) {
    return mask ? (bit_ctz(static_cast<unsigned>(mask)) + 1) : 10;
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

#ifndef SHENZHEN_DEVICE_ONLY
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

#endif

SHENZHEN_HD inline PackedBoard fast_pack_raw(const FastState& s) {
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

SHENZHEN_HD inline void fast_unpack(const PackedBoard& packed, bool live, FastState& s) {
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

SHENZHEN_HD inline bool fast_is_goal(const FastState& s) {
    for (int c = 0; c < 8; ++c) {
        if (s.len[c] != 0) return false;
    }
    for (int j = 0; j < 3; ++j) {
        if (s.free[j] != CARD_EMPTY && s.free[j] != CARD_USED) return false;
    }
    return true;
}

SHENZHEN_HD inline void fast_auto_reduce_with_mask(FastState& s, uint16_t suit_mask[3], uint8_t& dirty_cols) {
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
                    dirty_cols |= static_cast<uint8_t>(1u << c);
                    changed = true;
                    continue;
                }
                if (is_number(top)) {
                    const uint8_t su = CARD_SUIT[top];
                    const uint8_t rk = CARD_RANK[top];
                    if (rk <= limit && rk == lowest[su]) {
                        --s.len[c];
                        dirty_cols |= static_cast<uint8_t>(1u << c);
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

SHENZHEN_HD inline void fast_auto_reduce(FastState& s) {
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
    uint8_t dummy_dirty = 0;
    fast_auto_reduce_with_mask(s, suit_mask, dummy_dirty);
}

SHENZHEN_HD inline int fast_movable_run_length(const FastState& s, int col) {
    const int l = s.len[col];
    if (l == 0) return 0;
    int first = l - 1;
    while (first > 0 && can_stack(s.cols[col][first], s.cols[col][first - 1])) {
        --first;
    }
    return l - first;
}

SHENZHEN_HD inline int fast_collection_slot(const FastState& s, uint8_t word) {
    for (int j = 0; j < 3; ++j) {
        if (s.free[j] == CARD_EMPTY || s.free[j] == word) return j;
    }
    return -1;
}

// Generate all canonical-unique legal moves into `out` and return the count.
// Eliminates only exact canonical symmetries (interchangeable empty columns/cells,
// identical duplicate cards in free cells, and moving an entire column into an empty column).
SHENZHEN_HD inline int fast_generate_moves(const FastState& s, FastAction* out, const uint16_t* known_suit_mask = nullptr) {
    int count = 0;

    // 1. Dragon collection
    uint8_t exposed_words[3] = {0, 0, 0};
    uint16_t suit_mask[3] = {
        known_suit_mask ? known_suit_mask[0] : static_cast<uint16_t>(0),
        known_suit_mask ? known_suit_mask[1] : static_cast<uint16_t>(0),
        known_suit_mask ? known_suit_mask[2] : static_cast<uint16_t>(0)
    };
    const bool scan_suits = s.live && (known_suit_mask == nullptr);
    int first_empty_col = -1;

    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        if (l == 0) {
            if (first_empty_col < 0) first_empty_col = c;
            continue;
        }
        const uint8_t top = s.cols[c][l - 1];
        if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
        if (scan_suits) {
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
        } else if (scan_suits && is_number(card)) {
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

SHENZHEN_HD inline void fast_apply_move(const FastState& src, const FastAction& act, FastState& dst) {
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

// Incremental version of fast_reduce_optimal reusing a maintained suit_mask and recording
// all columns modified by auto_reduce or B1 commits in `dirty_cols`.
SHENZHEN_HD inline int fast_reduce_optimal_b1_only(FastState& s, FastAction* committed,
                                       uint16_t suit_mask[3], uint8_t& dirty_cols) {
    int n_committed = 0;
    while (true) {
        int word_slot[3] = {-1, -1, -1};
        bool any_free_word = false;
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_word(card)) {
                const uint8_t w = static_cast<uint8_t>(card - CARD_WORD_FIRST);
                if (word_slot[w] < 0) word_slot[w] = j;
                any_free_word = true;
            }
        }
        if (!any_free_word) break;

        uint8_t exposed_words[3] = {0, 0, 0};
        for (int c = 0; c < 8; ++c) {
            const uint8_t l = s.len[c];
            if (l > 0) {
                const uint8_t top = s.cols[c][l - 1];
                if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
            }
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_word(card)) ++exposed_words[card - CARD_WORD_FIRST];
        }

        bool did_commit = false;
        for (uint8_t w = 0; w < 3; ++w) {
            if (word_slot[w] >= 0 && exposed_words[w] == 4) {
                const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + w);
                const int slot = fast_collection_slot(s, word);
                if (slot < 0) continue;
                committed[n_committed++] = {static_cast<uint8_t>(14 + w), static_cast<uint8_t>(8 + slot), 0};
                for (int c = 0; c < 8; ++c) {
                    if (s.len[c] > 0 && s.cols[c][s.len[c] - 1] == word) {
                        --s.len[c];
                        dirty_cols |= static_cast<uint8_t>(1u << c);
                    }
                }
                for (int j = 0; j < 3; ++j) {
                    if (s.free[j] == word) s.free[j] = CARD_EMPTY;
                }
                s.free[slot] = CARD_USED;
                fast_auto_reduce_with_mask(s, suit_mask, dirty_cols);
                did_commit = true;
                break;
            }
        }
        if (!did_commit) break;
    }
    return n_committed;
}

SHENZHEN_HD inline int fast_reduce_optimal_inc(FastState& s, FastAction* committed,
                                   uint16_t suit_mask[3], uint8_t& dirty_cols) {
    fast_auto_reduce_with_mask(s, suit_mask, dirty_cols);
    return fast_reduce_optimal_b1_only(s, committed, suit_mask, dirty_cols);
}

// Assumes `src` is already reduced by `fast_reduce_optimal` (stable + no pending B1 commit)
// and `parent_lowest` / `parent_limit` match `src`'s `suit_mask`.
SHENZHEN_HD inline int fast_apply_move_optimal_inc(const FastState& src, const FastAction& act, FastState& dst,
                                       FastAction* committed, uint16_t suit_mask[3], uint8_t& dirty_cols,
                                       const int parent_lowest[3], int parent_limit) {
    dst = src;
    dirty_cols = 0;
    if (act.from >= 14) {
        const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + (act.from - 14));
        for (int c = 0; c < 8; ++c) {
            if (dst.len[c] > 0 && dst.cols[c][dst.len[c] - 1] == word) {
                --dst.len[c];
                dirty_cols |= static_cast<uint8_t>(1u << c);
            }
        }
        for (int j = 0; j < 3; ++j) {
            if (dst.free[j] == word) dst.free[j] = CARD_EMPTY;
        }
        dst.free[act.to - 8] = CARD_USED;
        return fast_reduce_optimal_inc(dst, committed, suit_mask, dirty_cols);
    } else if (act.to >= 11) {
        uint8_t removed = 0;
        if (act.from < 8) {
            removed = dst.cols[act.from][--dst.len[act.from]];
            dirty_cols |= static_cast<uint8_t>(1u << act.from);
        } else {
            removed = dst.free[act.from - 8];
            dst.free[act.from - 8] = CARD_EMPTY;
        }
        if (is_number(removed)) suit_mask[CARD_SUIT[removed]] &= ~CARD_RANK_BIT[removed];
        return fast_reduce_optimal_inc(dst, committed, suit_mask, dirty_cols);
    } else if (act.from < 8) {
        bool moved_word_to_free = false;
        if (act.to < 8) {
            const uint8_t src_len = dst.len[act.from];
            const uint8_t start = static_cast<uint8_t>(src_len - act.count);
            uint8_t dst_len = dst.len[act.to];
            for (uint8_t i = 0; i < act.count; ++i) dst.cols[act.to][dst_len++] = dst.cols[act.from][start + i];
            dst.len[act.to] = dst_len;
            dst.len[act.from] = start;
            dirty_cols |= static_cast<uint8_t>((1u << act.from) | (1u << act.to));
        } else {
            const uint8_t moved = dst.cols[act.from][--dst.len[act.from]];
            dst.free[act.to - 8] = moved;
            moved_word_to_free = is_word(moved);
            dirty_cols |= static_cast<uint8_t>(1u << act.from);
        }
        // `suit_mask`, `lowest`, and `limit` are unchanged. Only the newly exposed card at
        // `act.from` can possibly be autoReady or expose a 4th dragon for B1.
        const uint8_t rem_len = dst.len[act.from];
        if (rem_len > 0) {
            const uint8_t nt = dst.cols[act.from][rem_len - 1];
            if ((dst.live && nt == CARD_HUA) ||
                (is_number(nt) && CARD_RANK[nt] <= parent_limit &&
                 CARD_RANK[nt] == parent_lowest[CARD_SUIT[nt]])) {
                return fast_reduce_optimal_inc(dst, committed, suit_mask, dirty_cols);
            }
            if (is_word(nt) || moved_word_to_free) {
                return fast_reduce_optimal_b1_only(dst, committed, suit_mask, dirty_cols);
            }
            return 0;
        }
        if (moved_word_to_free) {
            return fast_reduce_optimal_b1_only(dst, committed, suit_mask, dirty_cols);
        }
        return 0;
    } else {
        // Free -> Column: moves an already-exposed non-autoReady card onto a column without
        // uncovering any card or adding a dragon to free cells -> guaranteed stable & B1-free.
        const uint8_t card = dst.free[act.from - 8];
        dst.free[act.from - 8] = CARD_EMPTY;
        dst.cols[act.to][dst.len[act.to]++] = card;
        dirty_cols |= static_cast<uint8_t>(1u << act.to);
        return 0;
    }
}

// Lean-certified optimality-preserving reduction for Phase-2 optimal proving:
//   1. Standard 0-cost fast_auto_reduce(s).
//   2. B1 Safe Dragon Collect (shenzhenIO/lean/Shenzhen/SafeCollection.lean: `b1_optimal`):
//      whenever a stable state has >= 1 copy of dragon `w` in a free cell `slot`
//      and all 4 copies of `w` are exposed, collecting `w` into `slot` preserves
//      the exact optimal manual action count: d*(s) = 1 + d*(step(s, collect(w, slot))).
// Returns the number of committed B1 actions (at most 3).
SHENZHEN_HD inline int fast_reduce_optimal(FastState& s, FastAction* committed) {
    fast_auto_reduce(s);
    int n_committed = 0;
    while (true) {
        int word_slot[3] = {-1, -1, -1};
        bool any_free_word = false;
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_word(card)) {
                const uint8_t w = static_cast<uint8_t>(card - CARD_WORD_FIRST);
                if (word_slot[w] < 0) word_slot[w] = j;
                any_free_word = true;
            }
        }
        if (!any_free_word) break;

        uint8_t exposed_words[3] = {0, 0, 0};
        for (int c = 0; c < 8; ++c) {
            const uint8_t l = s.len[c];
            if (l > 0) {
                const uint8_t top = s.cols[c][l - 1];
                if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
            }
        }
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_word(card)) ++exposed_words[card - CARD_WORD_FIRST];
        }

        bool did_commit = false;
        for (uint8_t w = 0; w < 3; ++w) {
            if (word_slot[w] >= 0 && exposed_words[w] == 4) {
                const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + w);
                // Use canonical fast_collection_slot to match generate_moves & GUI action encoding
                // (proven isomorphic to word_slot[w] by Lean `collect_slots_reindex`).
                const int slot = fast_collection_slot(s, word);
                if (slot < 0) continue;
                committed[n_committed++] = {static_cast<uint8_t>(14 + w), static_cast<uint8_t>(8 + slot), 0};
                for (int c = 0; c < 8; ++c) {
                    if (s.len[c] > 0 && s.cols[c][s.len[c] - 1] == word) --s.len[c];
                }
                for (int j = 0; j < 3; ++j) {
                    if (s.free[j] == word) s.free[j] = CARD_EMPTY;
                }
                s.free[slot] = CARD_USED;
                fast_auto_reduce(s);
                did_commit = true;
                break;
            }
        }
        if (!did_commit) break;
    }
    return n_committed;
}

SHENZHEN_HD inline int fast_apply_move_optimal(const FastState& src, const FastAction& act, FastState& dst, FastAction* committed) {
    dst = src;
    if (act.from >= 14) {
        const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + (act.from - 14));
        for (int c = 0; c < 8; ++c) {
            if (dst.len[c] > 0 && dst.cols[c][dst.len[c] - 1] == word) --dst.len[c];
        }
        for (int j = 0; j < 3; ++j) {
            if (dst.free[j] == word) dst.free[j] = CARD_EMPTY;
        }
        dst.free[act.to - 8] = CARD_USED;
    } else if (act.to >= 11) {
        if (act.from < 8) --dst.len[act.from];
        else dst.free[act.from - 8] = CARD_EMPTY;
    } else if (act.from < 8) {
        if (act.to < 8) {
            const uint8_t src_len = dst.len[act.from];
            const uint8_t start = static_cast<uint8_t>(src_len - act.count);
            uint8_t dst_len = dst.len[act.to];
            for (uint8_t i = 0; i < act.count; ++i) dst.cols[act.to][dst_len++] = dst.cols[act.from][start + i];
            dst.len[act.to] = dst_len;
            dst.len[act.from] = start;
        } else {
            dst.free[act.to - 8] = dst.cols[act.from][--dst.len[act.from]];
        }
    } else {
        const uint8_t card = dst.free[act.from - 8];
        dst.free[act.from - 8] = CARD_EMPTY;
        dst.cols[act.to][dst.len[act.to]++] = card;
    }
    return fast_reduce_optimal(dst, committed);
}

// Single-pass fused auto_reduce + Winnability-Preserving Type-1 Commit Dominance
// (for Phase-1 solvability judgment ONLY; reuses suit_mask/lowest with zero extra board scan):
//   1. Standard auto_reduce (0-cost automatic moves).
//   2. Blake & Gent (2026) Theorem 1 / Corollary 3(4) Safe Foundation Commit (WB = false,
//      different-suit): when s.live && min_low >= 2, any exposed card with
//      rank == lowest[suit] && rank <= min_low + 1 is committed immediately.
//   3. Safe Dragon Collect: when >= 1 copy of dragon `w` is already in a free cell and
//      all 4 copies are exposed, commit Collect(w) immediately (never reduces empty free cells).
SHENZHEN_HD inline int fast_reduce_winnable(FastState& s, FastAction* committed) {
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
    auto calc_min_low = [&]() {
        int m = lowest[0] < lowest[1] ? lowest[0] : lowest[1];
        if (lowest[2] < m) m = lowest[2];
        return m;
    };

    int min_low = calc_min_low();
    int limit = min_low > floor_limit ? min_low : floor_limit;
    int n_committed = 0;
    bool changed;

    do {
        changed = false;

        // 1. Standard 0-cost auto_reduce
        bool auto_changed;
        do {
            auto_changed = false;
            for (int c = 0; c < 8; ++c) {
                while (s.len[c] > 0) {
                    const uint8_t top = s.cols[c][s.len[c] - 1];
                    if (s.live && top == CARD_HUA) {
                        --s.len[c];
                        auto_changed = true;
                        continue;
                    }
                    if (is_number(top)) {
                        const uint8_t su = CARD_SUIT[top];
                        const uint8_t rk = CARD_RANK[top];
                        if (rk <= limit && rk == lowest[su]) {
                            --s.len[c];
                            suit_mask[su] &= ~CARD_RANK_BIT[top];
                            lowest[su] = lowest_from_mask(suit_mask[su]);
                            min_low = calc_min_low();
                            limit = min_low > floor_limit ? min_low : floor_limit;
                            auto_changed = true;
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
                    auto_changed = true;
                } else if (is_number(card)) {
                    const uint8_t su = CARD_SUIT[card];
                    const uint8_t rk = CARD_RANK[card];
                    if (rk <= limit && rk == lowest[su]) {
                        s.free[j] = CARD_EMPTY;
                        suit_mask[su] &= ~CARD_RANK_BIT[card];
                        lowest[su] = lowest_from_mask(suit_mask[su]);
                        min_low = calc_min_low();
                        limit = min_low > floor_limit ? min_low : floor_limit;
                        auto_changed = true;
                    }
                }
            }
        } while (auto_changed);

        // 2. Fast-path check: Safe Dragon Collect (only if at least one dragon sits in a free cell)
        uint8_t free_word_mask = 0;
        for (int j = 0; j < 3; ++j) {
            const uint8_t card = s.free[j];
            if (is_word(card)) free_word_mask |= static_cast<uint8_t>(1u << (card - CARD_WORD_FIRST));
        }
        if (free_word_mask) {
            uint8_t exposed_words[3] = {0, 0, 0};
            for (int c = 0; c < 8; ++c) {
                if (s.len[c] > 0) {
                    const uint8_t top = s.cols[c][s.len[c] - 1];
                    if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];
                }
            }
            for (int j = 0; j < 3; ++j) {
                const uint8_t card = s.free[j];
                if (is_word(card)) ++exposed_words[card - CARD_WORD_FIRST];
            }
            for (uint8_t w = 0; w < 3; ++w) {
                if ((free_word_mask & (1u << w)) && exposed_words[w] == 4) {
                    const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + w);
                    const int slot = fast_collection_slot(s, word);
                    if (slot >= 0) {
                        committed[n_committed++] = {static_cast<uint8_t>(14 + w), static_cast<uint8_t>(8 + slot), 0};
                        for (int c = 0; c < 8; ++c) {
                            if (s.len[c] > 0 && s.cols[c][s.len[c] - 1] == word) --s.len[c];
                        }
                        for (int j = 0; j < 3; ++j) {
                            if (s.free[j] == word) s.free[j] = CARD_EMPTY;
                        }
                        s.free[slot] = CARD_USED;
                        changed = true;
                        break;
                    }
                }
            }
            if (changed) continue;
        }

        // 3. Blake & Gent Theorem 1 Safe Foundation Commit (can only fire when live && min_low >= 2)
        if (s.live && min_low >= 2 && min_low < 10) {
            const int safe_limit = min_low + 1;
            for (int c = 0; c < 8; ++c) {
                if (s.len[c] == 0) continue;
                const uint8_t top = s.cols[c][s.len[c] - 1];
                if (is_number(top)) {
                    const uint8_t su = CARD_SUIT[top];
                    const int rk = CARD_RANK[top];
                    if (rk == lowest[su] && rk <= safe_limit) {
                        committed[n_committed++] = {static_cast<uint8_t>(c), static_cast<uint8_t>(11 + su), 1};
                        --s.len[c];
                        suit_mask[su] &= ~CARD_RANK_BIT[top];
                        lowest[su] = lowest_from_mask(suit_mask[su]);
                        min_low = calc_min_low();
                        limit = min_low > floor_limit ? min_low : floor_limit;
                        changed = true;
                        break;
                    }
                }
            }
            if (changed) continue;
            for (int j = 0; j < 3; ++j) {
                const uint8_t card = s.free[j];
                if (is_number(card)) {
                    const uint8_t su = CARD_SUIT[card];
                    const int rk = CARD_RANK[card];
                    if (rk == lowest[su] && rk <= safe_limit) {
                        committed[n_committed++] = {static_cast<uint8_t>(8 + j), static_cast<uint8_t>(11 + su), 1};
                        s.free[j] = CARD_EMPTY;
                        suit_mask[su] &= ~CARD_RANK_BIT[card];
                        lowest[su] = lowest_from_mask(suit_mask[su]);
                        min_low = calc_min_low();
                        limit = min_low > floor_limit ? min_low : floor_limit;
                        changed = true;
                        break;
                    }
                }
            }
        }
    } while (changed);

    return n_committed;
}

SHENZHEN_HD inline int fast_apply_move_winnable(const FastState& src, const FastAction& act, FastState& dst, FastAction* committed) {
    dst = src;
    if (act.from >= 14) {
        const uint8_t word = static_cast<uint8_t>(CARD_WORD_FIRST + (act.from - 14));
        for (int c = 0; c < 8; ++c) {
            if (dst.len[c] > 0 && dst.cols[c][dst.len[c] - 1] == word) --dst.len[c];
        }
        for (int j = 0; j < 3; ++j) {
            if (dst.free[j] == word) dst.free[j] = CARD_EMPTY;
        }
        dst.free[act.to - 8] = CARD_USED;
    } else if (act.to >= 11) {
        if (act.from < 8) --dst.len[act.from];
        else dst.free[act.from - 8] = CARD_EMPTY;
    } else if (act.from < 8) {
        if (act.to < 8) {
            const uint8_t src_len = dst.len[act.from];
            const uint8_t start = static_cast<uint8_t>(src_len - act.count);
            uint8_t dst_len = dst.len[act.to];
            for (uint8_t i = 0; i < act.count; ++i) dst.cols[act.to][dst_len++] = dst.cols[act.from][start + i];
            dst.len[act.to] = dst_len;
            dst.len[act.from] = start;
        } else {
            dst.free[act.to - 8] = dst.cols[act.from][--dst.len[act.from]];
        }
    } else {
        const uint8_t card = dst.free[act.from - 8];
        dst.free[act.from - 8] = CARD_EMPTY;
        dst.cols[act.to][dst.len[act.to]++] = card;
    }
    return fast_reduce_winnable(dst, committed);
}

// Native-integer version of blocked_without_buffer (exact same relaxation semantics).
SHENZHEN_HD inline bool fast_blocked_without_buffer(const FastState& s) {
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

// Exact maximum matching on an undirected graph over <= 8 columns (iterative, zero stack recursion for GPU).
SHENZHEN_HD inline int fast_max_matching_8(uint8_t init_mask, const uint8_t adj[8]) {
    uint8_t stk_m[32];
    uint8_t stk_s[32];
    int sp = 0;
    stk_m[sp] = init_mask;
    stk_s[sp] = 0;
    ++sp;
    int best = 0;
    while (sp > 0) {
        --sp;
        uint8_t mask = stk_m[sp];
        const uint8_t sc = stk_s[sp];
        if (sc > best) best = sc;
        while (mask) {
            const int pc = bit_popcount(static_cast<unsigned>(mask));
            if (sc + (pc >> 1) <= best) break;
            const int v = bit_ctz(static_cast<unsigned>(mask));
            const uint8_t vbit = static_cast<uint8_t>(1u << v);
            const uint8_t nbrs = static_cast<uint8_t>(adj[v] & mask);
            if (!nbrs) {
                mask = static_cast<uint8_t>(mask & ~vbit);
                continue;
            }
            if (pc <= 3) {
                if (sc + 1 > best) best = sc + 1;
                break;
            }
            if (nbrs & static_cast<uint8_t>(nbrs - 1u)) {
                stk_m[sp] = static_cast<uint8_t>(mask & ~vbit);
                stk_s[sp] = sc;
                ++sp;
            }
            for (uint8_t u_iter = nbrs; u_iter; u_iter &= static_cast<uint8_t>(u_iter - 1u)) {
                const int u = bit_ctz(static_cast<unsigned>(u_iter));
                stk_m[sp] = static_cast<uint8_t>(mask & ~vbit & ~(1u << u));
                stk_s[sp] = static_cast<uint8_t>(sc + 1);
                ++sp;
            }
            break;
        }
    }
    return best;
}

// Exact maximum disjoint packing of 2-column edges and 3-column triples over <= 8 columns (iterative for GPU).
SHENZHEN_HD inline int fast_max_ring_pack_8(uint8_t init_mask, const uint8_t adj[8], const uint8_t* tris, int n_tris) {
    uint8_t stk_m[64];
    uint8_t stk_s[64];
    int sp = 0;
    stk_m[sp] = init_mask;
    stk_s[sp] = 0;
    ++sp;
    int best = 0;
    while (sp > 0) {
        --sp;
        const uint8_t mask = stk_m[sp];
        const uint8_t sc = stk_s[sp];
        if (sc > best) best = sc;
        const int pc = bit_popcount(static_cast<unsigned>(mask));
        if (pc < 2 || sc + (pc >> 1) <= best) continue;
        const int v = bit_ctz(static_cast<unsigned>(mask));
        const uint8_t vbit = static_cast<uint8_t>(1u << v);
        const uint8_t without_v = static_cast<uint8_t>(mask & ~vbit);
        stk_m[sp] = without_v;
        stk_s[sp] = sc;
        ++sp;
        for (uint8_t u_iter = static_cast<uint8_t>(adj[v] & without_v); u_iter;
             u_iter &= static_cast<uint8_t>(u_iter - 1u)) {
            const int u = bit_ctz(static_cast<unsigned>(u_iter));
            stk_m[sp] = static_cast<uint8_t>(without_v & ~(1u << u));
            stk_s[sp] = static_cast<uint8_t>(sc + 1);
            ++sp;
        }
        for (int i = 0; i < n_tris; ++i) {
            const uint8_t tm = tris[i];
            if ((tm & vbit) && (tm & mask) == tm) {
                stk_m[sp] = static_cast<uint8_t>(mask & ~tm);
                stk_s[sp] = static_cast<uint8_t>(sc + 1);
                ++sp;
            }
        }
    }
    return best;
}

// Exact computation of (maxRingPackBound(s) - baseLowerBound(s)) as formally proven
// admissible and consistent in Lean 4 (shenzhenIO/lean/Shenzhen/DeadlockBound.lean):
//   maxRingPackBound_consistent, maxRingPackBound_admissible.
// Covers all 3 certified ring families:
//   1. Low-rank (1/2) 2-column & 3-column cycles (lowCover)
//   2. Pure-dragon 2-column & 3-column cycles (dragonOverDragon)
//   3. Mixed numeric/dragon 2-column cycles (numericOver d + dragonOver d)
// Identity: any ring touching a column with colBound[c] >= 1 has net gain <= 0 over
// omitting it, so maxRingPackBound(s) === baseLowerBound(s) + max disjoint pack of
// certified rings supported on columns with colBound[c] == 0.
SHENZHEN_HD inline int fast_extra_ring_pack_from_masks(const FastState& s,
                                           const uint8_t low_mask[3][3],
                                           const uint8_t dd_mask[3][3],
                                           const uint8_t num_over_d[3],
                                           const uint8_t drag_over_d[3]) {
    const bool has_low01 = (low_mask[0][1] && low_mask[1][0] && ((low_mask[0][1] | low_mask[1][0]) & ((low_mask[0][1] | low_mask[1][0]) - 1)));
    const bool has_low02 = (low_mask[0][2] && low_mask[2][0] && ((low_mask[0][2] | low_mask[2][0]) & ((low_mask[0][2] | low_mask[2][0]) - 1)));
    const bool has_low12 = (low_mask[1][2] && low_mask[2][1] && ((low_mask[1][2] | low_mask[2][1]) & ((low_mask[1][2] | low_mask[2][1]) - 1)));
    const bool has_low_cw = low_mask[0][1] && low_mask[1][2] && low_mask[2][0];
    const bool has_low_ccw = low_mask[0][2] && low_mask[2][1] && low_mask[1][0];

    const bool has_dd01 = (dd_mask[0][1] && dd_mask[1][0] && ((dd_mask[0][1] | dd_mask[1][0]) & ((dd_mask[0][1] | dd_mask[1][0]) - 1)));
    const bool has_dd02 = (dd_mask[0][2] && dd_mask[2][0] && ((dd_mask[0][2] | dd_mask[2][0]) & ((dd_mask[0][2] | dd_mask[2][0]) - 1)));
    const bool has_dd12 = (dd_mask[1][2] && dd_mask[2][1] && ((dd_mask[1][2] | dd_mask[2][1]) & ((dd_mask[1][2] | dd_mask[2][1]) - 1)));
    const bool has_dd_cw = dd_mask[0][1] && dd_mask[1][2] && dd_mask[2][0];
    const bool has_dd_ccw = dd_mask[0][2] && dd_mask[2][1] && dd_mask[1][0];

    uint8_t active_dragons = 0;
    for (int d = 0; d < 3; ++d) {
        const uint8_t m1 = num_over_d[d];
        const uint8_t m2 = drag_over_d[d];
        if (m1 && m2) {
            const uint8_t u = static_cast<uint8_t>(m1 | m2);
            if (u & static_cast<uint8_t>(u - 1u)) {
                active_dragons |= static_cast<uint8_t>(1u << d);
            }
        }
    }

    if (!active_dragons &&
        !has_low01 && !has_low02 && !has_low12 && !has_low_cw && !has_low_ccw &&
        !has_dd01 && !has_dd02 && !has_dd12 && !has_dd_cw && !has_dd_ccw) {
        return 0;
    }

    uint8_t adj[8] = {};
    auto add_bipartite = [&](uint8_t m1, uint8_t m2) {
        for (uint8_t a_it = m1; a_it; a_it &= static_cast<uint8_t>(a_it - 1u)) {
            const int a = bit_ctz(static_cast<unsigned>(a_it));
            const uint8_t partners = static_cast<uint8_t>(m2 & ~(1u << a));
            if (partners) {
                adj[a] |= partners;
                for (uint8_t b_it = partners; b_it; b_it &= static_cast<uint8_t>(b_it - 1u)) {
                    const int b = bit_ctz(static_cast<unsigned>(b_it));
                    adj[b] |= static_cast<uint8_t>(1u << a);
                }
            }
        }
    };

    if (has_low01) add_bipartite(low_mask[0][1], low_mask[1][0]);
    if (has_low02) add_bipartite(low_mask[0][2], low_mask[2][0]);
    if (has_low12) add_bipartite(low_mask[1][2], low_mask[2][1]);
    if (has_dd01) add_bipartite(dd_mask[0][1], dd_mask[1][0]);
    if (has_dd02) add_bipartite(dd_mask[0][2], dd_mask[2][0]);
    if (has_dd12) add_bipartite(dd_mask[1][2], dd_mask[2][1]);

    if (active_dragons) {
        for (int d = 0; d < 3; ++d) {
            if (!(active_dragons & (1u << d))) continue;
            const uint8_t dc = static_cast<uint8_t>(CARD_WORD_FIRST + d);
            const uint8_t m1 = num_over_d[d];
            const uint8_t m2 = drag_over_d[d];
            uint8_t max_above[8][3] = {};
            uint8_t max_above_any[8] = {};
            for (uint8_t a_it = m1; a_it; a_it &= static_cast<uint8_t>(a_it - 1u)) {
                const int a = bit_ctz(static_cast<unsigned>(a_it));
                const uint8_t l = s.len[a];
                for (uint8_t i = 1; i < l; ++i) {
                    if (s.cols[a][i - 1] == dc && is_number(s.cols[a][i])) {
                        const uint8_t card = s.cols[a][i];
                        const uint8_t su = CARD_SUIT[card];
                        const uint8_t rk = CARD_RANK[card];
                        if (rk > max_above[a][su]) max_above[a][su] = rk;
                        if (rk > max_above_any[a]) max_above_any[a] = rk;
                    }
                }
            }
            uint8_t inv_below[8][3] = {};
            uint8_t inv_below_any[8] = {};
            for (uint8_t b_it = m2; b_it; b_it &= static_cast<uint8_t>(b_it - 1u)) {
                const int b = bit_ctz(static_cast<unsigned>(b_it));
                const uint8_t l = s.len[b];
                for (uint8_t i = 1; i < l; ++i) {
                    if (s.cols[b][i] == dc && is_number(s.cols[b][i - 1])) {
                        const uint8_t card = s.cols[b][i - 1];
                        const uint8_t su = CARD_SUIT[card];
                        const uint8_t inv = static_cast<uint8_t>(10u - CARD_RANK[card]);
                        if (inv > inv_below[b][su]) inv_below[b][su] = inv;
                        if (inv > inv_below_any[b]) inv_below_any[b] = inv;
                    }
                }
            }
            for (uint8_t a_it = m1; a_it; a_it &= static_cast<uint8_t>(a_it - 1u)) {
                const int a = bit_ctz(static_cast<unsigned>(a_it));
                const uint8_t ma_any = max_above_any[a];
                const uint8_t ma0 = max_above[a][0];
                const uint8_t ma1 = max_above[a][1];
                const uint8_t ma2 = max_above[a][2];
                for (uint8_t b_it = static_cast<uint8_t>(m2 & ~(1u << a)); b_it;
                     b_it &= static_cast<uint8_t>(b_it - 1u)) {
                    const int b = bit_ctz(static_cast<unsigned>(b_it));
                    if (adj[a] & (1u << b)) continue;
                    if ((ma_any > 2 && ma_any + inv_below_any[b] > 10) ||
                        (ma0 + inv_below[b][0] > 10) ||
                        (ma1 + inv_below[b][1] > 10) ||
                        (ma2 + inv_below[b][2] > 10)) {
                        adj[a] |= static_cast<uint8_t>(1u << b);
                        adj[b] |= static_cast<uint8_t>(1u << a);
                    }
                }
            }
        }
    }

    uint8_t active_mask = 0;
    for (int c = 0; c < 8; ++c) {
        if (adj[c]) active_mask |= static_cast<uint8_t>(1u << c);
    }

    if (!has_low_cw && !has_low_ccw && !has_dd_cw && !has_dd_ccw) {
        if (!active_mask) return 0;
        if (bit_popcount(static_cast<unsigned>(active_mask)) <= 3) return 1;
        return fast_max_matching_8(active_mask, adj);
    }

    uint8_t tris[56];
    int n_tris = 0;
    uint8_t tri_union = 0;
    auto add_triples = [&](uint8_t m0, uint8_t m1, uint8_t m2) {
        for (uint8_t a_it = m0; a_it; a_it &= static_cast<uint8_t>(a_it - 1u)) {
            const int a = bit_ctz(static_cast<unsigned>(a_it));
            const uint8_t abit = static_cast<uint8_t>(1u << a);
            for (uint8_t b_it = static_cast<uint8_t>(m1 & ~abit); b_it;
                 b_it &= static_cast<uint8_t>(b_it - 1u)) {
                const int b = bit_ctz(static_cast<unsigned>(b_it));
                const uint8_t bbit = static_cast<uint8_t>(1u << b);
                const uint8_t ab = static_cast<uint8_t>(abit | bbit);
                for (uint8_t c_it = static_cast<uint8_t>(m2 & ~ab); c_it;
                     c_it &= static_cast<uint8_t>(c_it - 1u)) {
                    const int c = bit_ctz(static_cast<unsigned>(c_it));
                    const uint8_t cbit = static_cast<uint8_t>(1u << c);
                    if ((adj[a] & (bbit | cbit)) || (adj[b] & cbit)) continue;
                    const uint8_t tm = static_cast<uint8_t>(ab | cbit);
                    bool dup = false;
                    for (int k = 0; k < n_tris; ++k) {
                        if (tris[k] == tm) { dup = true; break; }
                    }
                    if (!dup) {
                        tris[n_tris++] = tm;
                        tri_union |= tm;
                    }
                }
            }
        }
    };
    if (has_low_cw) add_triples(low_mask[0][1], low_mask[1][2], low_mask[2][0]);
    if (has_low_ccw) add_triples(low_mask[0][2], low_mask[2][1], low_mask[1][0]);
    if (has_dd_cw) add_triples(dd_mask[0][1], dd_mask[1][2], dd_mask[2][0]);
    if (has_dd_ccw) add_triples(dd_mask[0][2], dd_mask[2][1], dd_mask[1][0]);

    const uint8_t full_mask = static_cast<uint8_t>(active_mask | tri_union);
    if (!full_mask) return 0;
    if (n_tris == 0) {
        if (bit_popcount(static_cast<unsigned>(active_mask)) <= 3) return 1;
        return fast_max_matching_8(active_mask, adj);
    }
    return fast_max_ring_pack_8(full_mask, adj, tris, n_tris);
}

SHENZHEN_HD inline int fast_extra_ring_pack_bound(const FastState& s, uint8_t uncharged_mask) {
    uint8_t low_mask[3][3] = {};
    uint8_t dd_mask[3][3] = {};
    uint8_t num_over_d[3] = {};
    uint8_t drag_over_d[3] = {};

    for (uint8_t m = uncharged_mask; m; m &= static_cast<uint8_t>(m - 1u)) {
        const int c = bit_ctz(static_cast<unsigned>(m));
        const uint8_t bit = static_cast<uint8_t>(1u << c);
        const uint8_t l = s.len[c];
        for (uint8_t i = 1; i < l; ++i) {
            const uint8_t lo = s.cols[c][i - 1];
            const uint8_t hi = s.cols[c][i];
            if (is_number(hi)) {
                if (is_number(lo)) {
                    if (CARD_RANK[hi] == 2 && CARD_RANK[lo] == 1) {
                        const uint8_t su_hi = CARD_SUIT[hi];
                        const uint8_t su_lo = CARD_SUIT[lo];
                        if (su_hi != su_lo) low_mask[su_hi][su_lo] |= bit;
                    }
                } else if (is_word(lo)) {
                    num_over_d[lo - CARD_WORD_FIRST] |= bit;
                }
            } else if (is_word(hi)) {
                if (is_number(lo)) {
                    drag_over_d[hi - CARD_WORD_FIRST] |= bit;
                } else if (is_word(lo) && hi != lo) {
                    dd_mask[hi - CARD_WORD_FIRST][lo - CARD_WORD_FIRST] |= bit;
                }
            }
        }
    }
    return fast_extra_ring_pack_from_masks(s, low_mask, dd_mask, num_over_d, drag_over_d);
}

// Provably admissible AND consistent lower bound h_lb(s) <= d*(s),
// formally verified in Lean 4 (shenzhenIO/lean/Shenzhen/DeadlockBound.lean):
//   - fastLowerBound_with_fallback_consistent & fastLowerBound_with_fallback_admissible:
//     max(maxRingPackBound(s), base(s) + static_no_reducing_move(s)).
// If `base >= cutoff`, returns `base` immediately (caller already prunes at `>= cutoff`).
SHENZHEN_HD inline int fast_lower_bound(const FastState& s, int cutoff = 1000) {
    int total = 0;
    uint8_t dragon_present = 0;
    uint8_t exposed_words[3] = {0, 0, 0};
    uint16_t suit_mask[3] = {0, 0, 0};
    uint8_t col_tops[8] = {};
    uint8_t flagged_top_bot[8] = {};
    uint8_t flagged_top_len[8] = {};
    int n_flagged_tops = 0;
    uint8_t uncharged_ge2_mask = 0;
    bool has_empty_col = false;
    bool has_empty_free = false;
    uint8_t free_word_mask = 0;
    const int floor_limit = s.live ? 2 : 0;
    bool has_cards = false;

    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        if (l == 0) {
            has_empty_col = true;
            continue;
        }
        has_cards = true;
        const uint8_t top = s.cols[c][l - 1];
        col_tops[c] = top;
        if (is_word(top)) ++exposed_words[top - CARD_WORD_FIRST];

        int col_runs = 0;
        int lowest_suit[3] = {10, 10, 10};
        int lowest_any = 10;
        uint8_t dragon_below = 0;
        bool must_move = false;
        uint8_t run_start = 0;

        for (uint8_t i = 0; i < l; ++i) {
            const uint8_t card = s.cols[c][i];
            if (i > 0 && !can_stack(card, s.cols[c][i - 1])) {
                col_runs += must_move;
                must_move = false;
                run_start = i;
            }
            if (is_number(card)) {
                const uint8_t su = CARD_SUIT[card];
                const int rk = CARD_RANK[card];
                suit_mask[su] |= CARD_RANK_BIT[card];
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
        if (must_move) {
            ++col_runs;
            flagged_top_bot[n_flagged_tops] = s.cols[c][run_start];
            flagged_top_len[n_flagged_tops] = static_cast<uint8_t>(l - run_start);
            ++n_flagged_tops;
        }
        total += col_runs;
        if (col_runs == 0 && l >= 2) {
            uncharged_ge2_mask |= static_cast<uint8_t>(1u << c);
        }
    }

    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card == CARD_EMPTY) {
            has_empty_free = true;
        } else if (card != CARD_USED) {
            has_cards = true;
            if (is_word(card)) {
                const uint8_t w = static_cast<uint8_t>(card - CARD_WORD_FIRST);
                const uint8_t bit = static_cast<uint8_t>(1u << w);
                dragon_present |= bit;
                free_word_mask |= bit;
                ++exposed_words[w];
            } else if (is_number(card)) {
                suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
            }
        }
    }

    if (!has_cards) return 0;

    total += bit_popcount(static_cast<unsigned>(dragon_present));
    if (total >= cutoff) return total;

    // Exact column-disjoint ring packing over uncharged columns (certified consistent in Lean).
    if (uncharged_ge2_mask & static_cast<uint8_t>(uncharged_ge2_mask - 1u)) {
        const int extra_rings = fast_extra_ring_pack_bound(s, uncharged_ge2_mask);
        if (extra_rings > 0) {
            return total + extra_rings;
        }
    }

    // Fallback (+1): check if ANY legal manual action could possibly reduce `total`.
    // 1. A ready dragon collection reduces dragon_present by 1.
    bool can_reduce = false;
    for (int w = 0; w < 3; ++w) {
        if (exposed_words[w] == 4 && (has_empty_free || (free_word_mask & (1u << w)))) {
            can_reduce = true;
            break;
        }
    }
    // 2. A flagged topmost run can only reduce R(s) if its bottom card can legally leave its column.
    if (!can_reduce && n_flagged_tops > 0) {
        if (has_empty_col) {
            can_reduce = true;
        } else {
            int lowest[3] = {0, 0, 0};
            bool lowest_ready = false;
            for (int k = 0; k < n_flagged_tops && !can_reduce; ++k) {
                const uint8_t bot = flagged_top_bot[k];
                const uint8_t rlen = flagged_top_len[k];
                if (rlen == 1) {
                    if (has_empty_free) {
                        can_reduce = true;
                        break;
                    }
                    if (s.live && is_number(bot)) {
                        if (!lowest_ready) {
                            lowest[0] = lowest_from_mask(suit_mask[0]);
                            lowest[1] = lowest_from_mask(suit_mask[1]);
                            lowest[2] = lowest_from_mask(suit_mask[2]);
                            lowest_ready = true;
                        }
                        if (CARD_RANK[bot] == lowest[CARD_SUIT[bot]]) {
                            can_reduce = true;
                            break;
                        }
                    }
                }
                // Check if `bot` can stack onto any column top (cannot stack on its own col top).
                if (is_number(bot)) {
                    for (int c = 0; c < 8; ++c) {
                        if (col_tops[c] != 0 && can_stack(bot, col_tops[c])) {
                            can_reduce = true;
                            break;
                        }
                    }
                }
            }
        }
    }

    if (!can_reduce) ++total;
    return total;
}

SHENZHEN_HD inline uint64_t wy_mix(uint64_t a, uint64_t b) {
#ifdef __CUDA_ARCH__
    return (a * b) ^ __umul64hi(a, b);
#elif defined(_MSC_VER)
    unsigned __int64 high;
    const auto low = _umul128(a, b, &high);
    return low ^ high;
#else
    __uint128_t r = static_cast<__uint128_t>(a) * static_cast<__uint128_t>(b);
    return static_cast<uint64_t>(r) ^ static_cast<uint64_t>(r >> 64);
#endif
}

// Independent 128-bit hash of a single column. Empty column maps to (0, 0).
// Columns are stored inside uint8_t[40], so 8-byte masked loads for len <= 8 are always in-bounds.
SHENZHEN_HD inline Hash128 fast_col_hash(const uint8_t* col, uint8_t l) {
    if (l == 0) return {0, 0};
    constexpr uint64_t K1 = 0xa0761d6478bd642full;
    constexpr uint64_t K2 = 0xe7037ed1a0b428dbull;
    constexpr uint64_t K3 = 0x8ebc6af09c88c6e3ull;
    constexpr uint64_t K4 = 0x589965cc75374cc3ull;

    if (l <= 8) {
        uint64_t v;
        memcpy(&v, col, 8);
        v &= (~0ull >> ((8u - l) * 8u));
        const uint64_t a = wy_mix(v ^ (K1 + l), K3);
        const uint64_t b = wy_mix(v ^ (K2 + static_cast<uint64_t>(l) * 0x9e3779b97f4a7c15ull), K4);
        return {wy_mix(a, b ^ K1), wy_mix(b, a ^ K2)};
    }

    uint64_t a = K1 ^ l;
    uint64_t b = K2 ^ (static_cast<uint64_t>(l) * K3);
    uint8_t i = 0;
    while (i + 8 <= l) {
        uint64_t v;
        memcpy(&v, col + i, 8);
        a = wy_mix(a ^ v, K3);
        b = wy_mix(b ^ v, K4);
        i = static_cast<uint8_t>(i + 8);
    }
    if (i < l) {
        uint64_t tail = 0;
        memcpy(&tail, col + i, l - i);
        a = wy_mix(a ^ tail, K1);
        b = wy_mix(b ^ tail, K2);
    }
    return {wy_mix(a, b ^ K3), wy_mix(b, a ^ K4)};
}

SHENZHEN_HD inline Hash128 fast_canonical_hash_from_sums(uint64_t sum1, uint64_t sum2, const uint8_t free_cells[3]) {
    uint8_t f0 = free_cells[0], f1 = free_cells[1], f2 = free_cells[2];
    if (f0 > f1) { uint8_t t = f0; f0 = f1; f1 = t; }
    if (f1 > f2) { uint8_t t = f1; f1 = f2; f2 = t; }
    if (f0 > f1) { uint8_t t = f0; f0 = f1; f1 = t; }
    const uint64_t free_key = static_cast<uint64_t>(f0) |
                              (static_cast<uint64_t>(f1) << 8) |
                              (static_cast<uint64_t>(f2) << 16);
    constexpr uint64_t S0 = 0xa0761d6478bd642full;
    constexpr uint64_t S1 = 0xe7037ed1a0b428dbull;
    constexpr uint64_t S2 = 0x8ebc6af09c88c6e3ull;
    const uint64_t h1 = wy_mix(sum1 ^ (free_key * S0), sum2 ^ S1);
    const uint64_t h2 = wy_mix(sum2 ^ (free_key + S2), h1 ^ S0);
    return {h1, h2};
}

// Permutation-invariant 128-bit multiset hash: commutative sum mod 2^64 over all 8 column
// hashes (preserving identical-column multiplicities without sorting or memcmp) combined
// with sorted free cells.
SHENZHEN_HD inline Hash128 fast_canonical_hash(const FastState& s) {
    uint64_t sum1 = 0, sum2 = 0;
    for (int c = 0; c < 8; ++c) {
        const Hash128 ch = fast_col_hash(s.cols[c], s.len[c]);
        sum1 += ch.h1;
        sum2 += ch.h2;
    }
    return fast_canonical_hash_from_sums(sum1, sum2, s.free);
}

struct ColLBInfo {
    uint32_t ring_bits; // bits 0..5: low(hi,lo), 6..11: dd(hi,lo), 12..14: num_over_d, 15..17: drag_over_d
    uint8_t runs;
    uint8_t dragon_mask;
    uint8_t flagged_top_bot;
    uint8_t flagged_top_len;
    uint8_t top_card;
};

static SHENZHEN_HD inline uint32_t ring_pair_bit(uint8_t a, uint8_t b) {
    return 1u << (static_cast<unsigned>(a) * 2u + (b > a ? static_cast<unsigned>(b - 1u) : static_cast<unsigned>(b)));
}

SHENZHEN_HD inline ColLBInfo fast_eval_col_lb(const uint8_t* col, uint8_t l, int floor_limit) {
    if (l == 0) return {0, 0, 0, 0, 0, 0};
    int col_runs = 0;
    int lowest_suit[3] = {10, 10, 10};
    int lowest_any = 10;
    uint8_t dragon_below = 0;
    bool must_move = false;
    uint8_t run_start = 0;
    uint32_t rbits = 0;
    uint8_t prev = 0;
    for (uint8_t i = 0; i < l; ++i) {
        const uint8_t card = col[i];
        if (i > 0) {
            if (!can_stack(card, prev)) {
                col_runs += must_move;
                must_move = false;
                run_start = i;
            }
            if (is_number(card)) {
                if (is_number(prev)) {
                    if (CARD_RANK[card] == 2 && CARD_RANK[prev] == 1) {
                        const uint8_t su_hi = CARD_SUIT[card];
                        const uint8_t su_lo = CARD_SUIT[prev];
                        if (su_hi != su_lo) rbits |= ring_pair_bit(su_hi, su_lo);
                    }
                } else if (is_word(prev)) {
                    rbits |= (1u << (12u + (prev - CARD_WORD_FIRST)));
                }
            } else if (is_word(card)) {
                if (is_number(prev)) {
                    rbits |= (1u << (15u + (card - CARD_WORD_FIRST)));
                } else if (is_word(prev) && card != prev) {
                    rbits |= (ring_pair_bit(card - CARD_WORD_FIRST, prev - CARD_WORD_FIRST) << 6u);
                }
            }
        }
        prev = card;
        if (is_number(card)) {
            const uint8_t su = CARD_SUIT[card];
            const int rk = CARD_RANK[card];
            const int any_thresh = lowest_any > floor_limit ? lowest_any : floor_limit;
            if (rk > lowest_suit[su] || rk > any_thresh) must_move = true;
            if (rk < lowest_suit[su]) lowest_suit[su] = rk;
            if (rk < lowest_any) lowest_any = rk;
        } else if (is_word(card)) {
            const uint8_t bit = static_cast<uint8_t>(1u << (card - CARD_WORD_FIRST));
            if (dragon_below & bit) must_move = true;
            dragon_below |= bit;
        }
    }
    uint8_t fbot = 0, flen = 0;
    if (must_move) {
        ++col_runs;
        fbot = col[run_start];
        flen = static_cast<uint8_t>(l - run_start);
    }
    return {rbits, static_cast<uint8_t>(col_runs), dragon_below, fbot, flen, prev};
}

struct ParentCache {
    Hash128 col_hash[8];
    uint64_t sum1;
    uint64_t sum2;
    ColLBInfo col_lb[8];
    int total_runs;
    uint8_t uncharged_ge2_mask;
    uint16_t suit_mask[3];
    int lowest[3];
    int limit;
};

SHENZHEN_HD inline Hash128 fast_prepare_parent_hash(const FastState& s, ParentCache& pc) {
    uint64_t sum1 = 0, sum2 = 0;
    for (int c = 0; c < 8; ++c) {
        const Hash128 ch = fast_col_hash(s.cols[c], s.len[c]);
        pc.col_hash[c] = ch;
        sum1 += ch.h1;
        sum2 += ch.h2;
    }
    pc.sum1 = sum1;
    pc.sum2 = sum2;
    return fast_canonical_hash_from_sums(sum1, sum2, s.free);
}

SHENZHEN_HD inline void fast_prepare_parent_lb(const FastState& s, ParentCache& pc) {
    const int floor_limit = s.live ? 2 : 0;
    pc.total_runs = 0;
    pc.uncharged_ge2_mask = 0;
    pc.suit_mask[0] = pc.suit_mask[1] = pc.suit_mask[2] = 0;
    for (int c = 0; c < 8; ++c) {
        const uint8_t l = s.len[c];
        const ColLBInfo info = fast_eval_col_lb(s.cols[c], l, floor_limit);
        pc.col_lb[c] = info;
        pc.total_runs += info.runs;
        if (info.runs == 0 && l >= 2) {
            pc.uncharged_ge2_mask |= static_cast<uint8_t>(1u << c);
        }
        for (uint8_t i = 0; i < l; ++i) {
            const uint8_t card = s.cols[c][i];
            if (is_number(card)) pc.suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
        }
    }
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (is_number(card)) pc.suit_mask[CARD_SUIT[card]] |= CARD_RANK_BIT[card];
    }
    pc.lowest[0] = lowest_from_mask(pc.suit_mask[0]);
    pc.lowest[1] = lowest_from_mask(pc.suit_mask[1]);
    pc.lowest[2] = lowest_from_mask(pc.suit_mask[2]);
    int m = pc.lowest[0] < pc.lowest[1] ? pc.lowest[0] : pc.lowest[1];
    if (pc.lowest[2] < m) m = pc.lowest[2];
    pc.limit = m > floor_limit ? m : floor_limit;
}

SHENZHEN_HD inline int fast_extra_ring_pack_bound_cached(const FastState& s, uint8_t uncharged_mask,
                                             const ColLBInfo col_lb[8]) {
    uint8_t low_mask[3][3] = {};
    uint8_t dd_mask[3][3] = {};
    uint8_t num_over_d[3] = {};
    uint8_t drag_over_d[3] = {};
    uint32_t any_bits = 0;

    for (uint8_t m = uncharged_mask; m; m &= static_cast<uint8_t>(m - 1u)) {
        const int c = bit_ctz(static_cast<unsigned>(m));
        const uint32_t rb = col_lb[c].ring_bits;
        if (!rb) continue;
        any_bits |= rb;
        const uint8_t bit = static_cast<uint8_t>(1u << c);
        if (rb & 0x3Fu) {
            if (rb & (1u << 0)) low_mask[0][1] |= bit;
            if (rb & (1u << 1)) low_mask[0][2] |= bit;
            if (rb & (1u << 2)) low_mask[1][0] |= bit;
            if (rb & (1u << 3)) low_mask[1][2] |= bit;
            if (rb & (1u << 4)) low_mask[2][0] |= bit;
            if (rb & (1u << 5)) low_mask[2][1] |= bit;
        }
        if (rb & 0xFC0u) {
            if (rb & (1u << 6)) dd_mask[0][1] |= bit;
            if (rb & (1u << 7)) dd_mask[0][2] |= bit;
            if (rb & (1u << 8)) dd_mask[1][0] |= bit;
            if (rb & (1u << 9)) dd_mask[1][2] |= bit;
            if (rb & (1u << 10)) dd_mask[2][0] |= bit;
            if (rb & (1u << 11)) dd_mask[2][1] |= bit;
        }
        if (rb & 0x3F000u) {
            if (rb & (1u << 12)) num_over_d[0] |= bit;
            if (rb & (1u << 13)) num_over_d[1] |= bit;
            if (rb & (1u << 14)) num_over_d[2] |= bit;
            if (rb & (1u << 15)) drag_over_d[0] |= bit;
            if (rb & (1u << 16)) drag_over_d[1] |= bit;
            if (rb & (1u << 17)) drag_over_d[2] |= bit;
        }
    }
    if (!any_bits) return 0;
    return fast_extra_ring_pack_from_masks(s, low_mask, dd_mask, num_over_d, drag_over_d);
}

struct ChildLBState {
    ColLBInfo col_lb[8];
    int base;
    uint8_t uncharged_ge2_mask;
    uint8_t exposed_words[3];
    uint8_t free_word_mask;
    bool has_empty_free;
};

// Stage A of incremental lower bound: computes exact baseLowerBound(child) = D(child) + R(child)
// by re-evaluating ONLY columns in `dirty_cols` (typically 1..2 columns).
SHENZHEN_HD inline int fast_base_lower_bound_inc(const FastState& s, const ParentCache& pc,
                                     uint8_t dirty_cols, ChildLBState& out) {
    const int floor_limit = s.live ? 2 : 0;
    int total = pc.total_runs;
    uint8_t uncharged_ge2_mask = pc.uncharged_ge2_mask;
    uint8_t dragon_present = 0;

    for (int c = 0; c < 8; ++c) {
        if (dirty_cols & (1u << c)) {
            const ColLBInfo nl = fast_eval_col_lb(s.cols[c], s.len[c], floor_limit);
            out.col_lb[c] = nl;
            total += static_cast<int>(nl.runs) - static_cast<int>(pc.col_lb[c].runs);
            const uint8_t bit = static_cast<uint8_t>(1u << c);
            if (nl.runs == 0 && s.len[c] >= 2) uncharged_ge2_mask |= bit;
            else uncharged_ge2_mask = static_cast<uint8_t>(uncharged_ge2_mask & ~bit);
        } else {
            out.col_lb[c] = pc.col_lb[c];
        }
        dragon_present |= out.col_lb[c].dragon_mask;
    }

    out.exposed_words[0] = out.exposed_words[1] = out.exposed_words[2] = 0;
    out.has_empty_free = false;
    out.free_word_mask = 0;
    for (int j = 0; j < 3; ++j) {
        const uint8_t card = s.free[j];
        if (card == CARD_EMPTY) {
            out.has_empty_free = true;
        } else if (is_word(card)) {
            const uint8_t w = static_cast<uint8_t>(card - CARD_WORD_FIRST);
            const uint8_t bit = static_cast<uint8_t>(1u << w);
            dragon_present |= bit;
            out.free_word_mask |= bit;
            ++out.exposed_words[w];
        }
    }

    total += bit_popcount(static_cast<unsigned>(dragon_present));
    out.base = total;
    out.uncharged_ge2_mask = uncharged_ge2_mask;
    return total;
}

// Stage B of incremental lower bound (called ONLY on non-duplicate admitted children):
// adds cached exact ring packing or static +1 fallback, returning exact fast_lower_bound(child).
SHENZHEN_HD inline int fast_finish_lower_bound_inc(const FastState& s, const ChildLBState& clb,
                                       const uint16_t suit_mask[3]) {
    int total = clb.base;
    if (clb.uncharged_ge2_mask & static_cast<uint8_t>(clb.uncharged_ge2_mask - 1u)) {
        const int extra_rings = fast_extra_ring_pack_bound_cached(s, clb.uncharged_ge2_mask, clb.col_lb);
        if (extra_rings > 0) {
            return total + extra_rings;
        }
    }

    // Fallback (+1): static check whether ANY legal manual action can reduce base `total`.
    bool has_empty_col = false;
    uint8_t exposed_words[3] = {clb.exposed_words[0], clb.exposed_words[1], clb.exposed_words[2]};
    for (int c = 0; c < 8; ++c) {
        const uint8_t top = clb.col_lb[c].top_card;
        if (top == 0) {
            has_empty_col = true;
        } else if (is_word(top)) {
            ++exposed_words[top - CARD_WORD_FIRST];
        }
    }

    bool can_reduce = false;
    for (int w = 0; w < 3; ++w) {
        if (exposed_words[w] == 4 && (clb.has_empty_free || (clb.free_word_mask & (1u << w)))) {
            can_reduce = true;
            break;
        }
    }
    if (!can_reduce) {
        int lowest[3] = {0, 0, 0};
        bool lowest_ready = false;
        for (int c = 0; c < 8 && !can_reduce; ++c) {
            const uint8_t bot = clb.col_lb[c].flagged_top_bot;
            if (bot == 0) continue;
            if (has_empty_col) {
                can_reduce = true;
                break;
            }
            if (clb.col_lb[c].flagged_top_len == 1) {
                if (clb.has_empty_free) {
                    can_reduce = true;
                    break;
                }
                if (s.live && is_number(bot)) {
                    if (!lowest_ready) {
                        lowest[0] = lowest_from_mask(suit_mask[0]);
                        lowest[1] = lowest_from_mask(suit_mask[1]);
                        lowest[2] = lowest_from_mask(suit_mask[2]);
                        lowest_ready = true;
                    }
                    if (CARD_RANK[bot] == lowest[CARD_SUIT[bot]]) {
                        can_reduce = true;
                        break;
                    }
                }
            }
            if (is_number(bot)) {
                for (int dst = 0; dst < 8; ++dst) {
                    const uint8_t dtop = clb.col_lb[dst].top_card;
                    if (dtop != 0 && can_stack(bot, dtop)) {
                        can_reduce = true;
                        break;
                    }
                }
            }
        }
    }

    if (!can_reduce) ++total;
    return total;
}

// Convenience wrapper matching previous single-call signature.
SHENZHEN_HD inline int fast_lower_bound_inc(const FastState& s, const ParentCache& pc,
                                const uint16_t suit_mask[3], uint8_t dirty_cols, int cutoff) {
    ChildLBState clb;
    const int base = fast_base_lower_bound_inc(s, pc, dirty_cols, clb);
    if (base >= cutoff) return base;
    return fast_finish_lower_bound_inc(s, clb, suit_mask);
}

SHENZHEN_HD inline Hash128 fast_canonical_hash_inc(const FastState& child, const ParentCache& pc, uint8_t dirty_cols) {
    uint64_t sum1 = pc.sum1;
    uint64_t sum2 = pc.sum2;
    for (uint8_t dm = dirty_cols; dm; dm &= static_cast<uint8_t>(dm - 1u)) {
        const int c = bit_ctz(static_cast<unsigned>(dm));
        const Hash128 nh = fast_col_hash(child.cols[c], child.len[c]);
        sum1 += nh.h1 - pc.col_hash[c].h1;
        sum2 += nh.h2 - pc.col_hash[c].h2;
    }
    return fast_canonical_hash_from_sums(sum1, sum2, child.free);
}

// Fast POD version of the Stage-1 ordering heuristic (mirrors solver.cpp::heuristic).
SHENZHEN_HD inline int fast_first_heuristic(const FastState& s) {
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

#ifdef __CUDA_ARCH__
#undef CARD_SUIT
#undef CARD_RANK
#undef CARD_RANK_BIT
#undef CAN_STACK_ON_MASK
#endif
#undef SHENZHEN_HD
