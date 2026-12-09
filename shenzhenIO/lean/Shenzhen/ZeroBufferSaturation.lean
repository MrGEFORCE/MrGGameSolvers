import Shenzhen.ZeroBufferCheck

namespace Shenzhen.ZeroBuffer

private theorem fold_max_le (xs : List Nat) (test : Nat → Bool) (seed : Nat) :
    let best := xs.foldl (fun best n => if test n then max best n else best) seed
    seed ≤ best ∧ ∀ n ∈ xs, test n = true → n ≤ best := by
  induction xs generalizing seed with
  | nil => simp
  | cons n xs ih =>
    simp only [List.foldl_cons]
    let next := if test n then max seed n else seed
    obtain ⟨after, rest⟩ := ih next
    have before : seed ≤ next := by simp [next]; split <;> omega
    refine ⟨Nat.le_trans before after, ?_⟩
    intro k mem yes
    rcases List.mem_cons.mp mem with rfl | later
    · exact Nat.le_trans (by simpa [next, yes] using Nat.le_max_right seed k) after
    · exact rest k later yes

private theorem fold_max_origin (xs : List Nat) (test : Nat → Bool) (seed : Nat) :
    let best := xs.foldl (fun best n => if test n then max best n else best) seed
    best = seed ∨ (best ∈ xs ∧ test best = true) := by
  induction xs generalizing seed with
  | nil => exact .inl rfl
  | cons n xs ih =>
    simp only [List.foldl_cons]
    split
    · rename_i yes
      rcases ih (max seed n) with same | ⟨mem, legal⟩
      · rw [same]
        by_cases larger : seed ≤ n
        · rw [Nat.max_eq_right larger]
          exact .inr ⟨List.mem_cons_self, yes⟩
        · exact .inl (Nat.max_eq_left (by omega))
      · exact .inr ⟨List.mem_cons_of_mem n mem, legal⟩
    · rcases ih seed with same | ⟨mem, legal⟩
      · exact .inl same
      · exact .inr ⟨List.mem_cons_of_mem n mem, legal⟩

private theorem topTrim_le (b : Barrier) (ready : Dragon → Bool) (cards : List Card) :
    topTrim b ready cards ≤ trimCount b ready cards :=
  (fold_max_le _ _ _).1

private theorem trimRun_le {b : Barrier} {ready : Dragon → Bool} {cards : List Card} {n : Nat}
    (length : n ≤ cards.length) (legal : canTrimRun b (cards.take n) = true) :
    n ≤ trimCount b ready cards :=
  (fold_max_le _ _ _).2 n (List.mem_range.mpr (Nat.lt_succ_of_le length)) legal

private theorem no_dragon_in_movable_run {b : Barrier} {cards : List Card}
    (allows : canTrimRun b cards = true) (d : Dragon) : .dragon d ∉ cards := by
  cases last : cards.getLast? with
  | none => simp [canTrimRun, last] at allows
  | some bottom =>
    simp only [canTrimRun, last, Option.any_some, Bool.and_eq_true_iff] at allows
    have run := allows.1
    have blocked : noStackCheck b (.dragon d) = true := by
      unfold noStackCheck
      apply List.all_eq_true.mpr
      intro target _
      cases target <;> simp [canStack]
    induction cards with
    | nil => simp
    | cons c rest ih =>
      cases rest with
      | nil =>
        simp at last
        subst bottom
        intro mem
        have same : c = .dragon d := by simpa [eq_comm] using mem
        subst c
        simp [blocked] at allows
      | cons a tail =>
        simp only [isRun, Bool.and_eq_true_iff] at run
        intro mem
        rcases List.mem_cons.mp mem with eq | mem
        · subst c
          cases a <;> simp [canStack] at run
        · have same : (a :: tail).getLast? = some bottom := by simpa using last
          exact ih same ⟨run.2, allows.2⟩ run.2 mem

private theorem removed_dragon_ready {b : Barrier} {ready : Dragon → Bool} {cards : List Card}
    {d : Dragon} (mem : .dragon d ∈ cards.take (trimCount b ready cards)) : ready d = true := by
  rcases fold_max_origin (List.range (cards.length + 1))
      (fun n => canTrimRun b (cards.take n)) (topTrim b ready cards) with zeroOrTop | ⟨_, movable⟩
  · change trimCount b ready cards = topTrim b ready cards at zeroOrTop
    rw [zeroOrTop] at mem
    cases cards with
    | nil => simp at mem
    | cons card rest =>
      have trim : topTrim b ready (card :: rest) = 0 ∨ topTrim b ready (card :: rest) = 1 := by
        cases card <;> simp [topTrim] <;> split <;> simp
      rcases trim with empty | one
      · simp [empty] at mem
      · have same : card = .dragon d := by simpa [one, eq_comm] using mem
        subst card
        cases flag : ready d <;> simp [topTrim, flag] at one ⊢
  · exact False.elim (no_dragon_in_movable_run movable d mem)

private theorem support_extends (b : Barrier) (cards : List Card) {c : Card}
    (old : b.support c = true) : (addSupport b cards).support c = true := by
  simp [addSupport, old]

private theorem covers_addSupport {b : Barrier} {s : State} (covered : Covers b s) (cards : List Card) :
    Covers (addSupport b cards) s := by
  refine ⟨?_, covered.free⟩
  intro i
  obtain ⟨front, eq, loose⟩ := covered.cols i
  refine ⟨front, eq, ?_⟩
  intro c mem
  have before := loose c mem
  cases c with
  | flower | dragon => exact before
  | num suit rank => exact support_extends b cards before

private theorem reserve_cases (b : Barrier) (ready : Dragon → Bool) (j : Slot) :
    (reserveReady b ready).free j = b.free j ∨
      ∃ d, (reserveReady b ready).free j = .reserved d ∧ b.free j = .fixed (.dragon d) ∧ ready d = true := by
  cases old : b.free j with
  | locked | reserved => exact .inl (by simp [reserveReady, old])
  | fixed card =>
    cases card with
    | num | flower => exact .inl (by simp [reserveReady, old])
    | dragon d =>
      cases active : ready d
      · exact .inl (by simp [reserveReady, old, active])
      · exact .inr ⟨d, by simp [reserveReady, old, active], rfl, active⟩

private theorem reserved_stays {b : Barrier} {ready : Dragon → Bool} {j : Slot} {d : Dragon}
    (old : b.free j = .reserved d) : (reserveReady b ready).free j = .reserved d := by
  simp [reserveReady, old]

private theorem covers_reserve {b : Barrier} {s : State} (covered : Covers b s) (ready : Dragon → Bool) :
    Covers (reserveReady b ready) s := by
  constructor
  · intro i
    obtain ⟨front, shape, loose⟩ := covered.cols i
    refine ⟨front, shape, ?_⟩
    intro c mem
    have old := loose c mem
    cases c with
    | flower | num => exact old
    | dragon d =>
      obtain ⟨j, reserved⟩ := old
      exact ⟨j, reserved_stays reserved⟩
  · intro j
    rcases reserve_cases b ready j with same | ⟨d, next, old, _⟩
    · rw [same]
      exact covered.free j
    · rw [next]
      have real := covered.free j
      rw [old] at real
      exact .inl real

private theorem covers_trim {b : Barrier} {s : State} (covered : Covers b s)
    (ready : Dragon → Bool) (hasSlot : ∀ d, ready d = true → b.relaxed d) (i : Col) :
    Covers (trimColumn b i (trimCount b ready (b.cols i))) s := by
  let n := trimCount b ready (b.cols i)
  have extended := covers_addSupport covered ((b.cols i).take n)
  refine ⟨?_, covered.free⟩
  intro j
  by_cases here : j = i
  · subst j
    obtain ⟨old, shape, loose⟩ := extended.cols i
    refine ⟨old ++ (b.cols i).take n, ?_, ?_⟩
    · simpa [trimColumn, addSupport, n, List.append_assoc] using shape
    · intro c mem
      rcases List.mem_append.mp mem with earlier | removed
      · exact loose c earlier
      · cases c with
        | flower => trivial
        | num suit rank => simp [Barrier.loose, trimColumn, addSupport, show .num suit rank ∈
            (b.cols i).take (trimCount b ready (b.cols i)) from removed]
        | dragon d => exact hasSlot d (removed_dragon_ready removed)
  · obtain ⟨front, shape, loose⟩ := extended.cols j
    exact ⟨front, by simpa [trimColumn, addSupport, here, n] using shape, loose⟩

private theorem exposes_removed {b : Barrier} {ready : Dragon → Bool} {i : Col} {d : Dragon}
    (top : (b.cols i).head? = some (.dragon d)) (active : ready d = true) :
    1 ≤ trimCount b ready (b.cols i) := by
  have bound := topTrim_le b ready (b.cols i)
  simpa [topTrim, top, active] using bound

private theorem trimColumn_here (b : Barrier) (i : Col) (n : Nat) :
    (trimColumn b i n).cols i = (b.cols i).drop n := by simp [trimColumn]

private theorem trimColumn_other (b : Barrier) (i j : Col) (n : Nat) (different : j ≠ i) :
    (trimColumn b i n).cols j = b.cols j := by simp [trimColumn, different]

private theorem trimColumn_zero (b : Barrier) (i : Col) : trimColumn b i 0 = b := by
  cases b
  simp [trimColumn, addSupport]
  funext k
  by_cases same : k = i <;> simp_all

private theorem scan_result {todo : List Col} {ready : Dragon → Bool} {b next : Barrier}
    {first last : Bool} (nodup : todo.Nodup)
    (scan : todo.foldlM (trimOne ready) (b, first) = some (next, last)) :
    next.free = b.free ∧ (∀ i, i ∉ todo → next.cols i = b.cols i) ∧
      ∀ i ∈ todo, ∃ n,
        next.cols i = (b.cols i).drop n ∧ next.cols i ≠ [] ∧
        ∀ d, (b.cols i).head? = some (.dragon d) → ready d = true → 1 ≤ n := by
  induction todo generalizing b first with
  | nil =>
    simp [List.foldlM] at scan
    obtain ⟨rfl, _⟩ := scan
    simp
  | cons head rest ih =>
    obtain ⟨fresh, unique⟩ := List.nodup_cons.mp nodup
    let n := trimCount b ready (b.cols head)
    let mid := trimColumn b head n
    by_cases nonempty : (b.cols head).drop n = []
    · simp [trimOne, n, nonempty] at scan
    · have tail : rest.foldlM (trimOne ready) (mid, first || n != 0) = some (next, last) := by
        simpa [trimOne, mid, n, nonempty] using scan
      obtain ⟨free, outside, inside⟩ := ih unique tail
      refine ⟨free, ?_, ?_⟩
      · intro j missed
        simp only [List.mem_cons, not_or] at missed
        exact (outside j missed.2).trans (trimColumn_other b head j n missed.1)
      · intro j mem
        rcases List.mem_cons.mp mem with rfl | later
        · have unchanged := outside j fresh
          refine ⟨n, unchanged.trans (trimColumn_here b j n), ?_, fun _ top active => exposes_removed top active⟩
          rw [unchanged, trimColumn_here]
          exact nonempty
        · have other : j ≠ head := fun eq => fresh (eq ▸ later)
          simpa only [mid, trimColumn_other b head j n other] using inside j later

private theorem scan_covers {todo : List Col} {ready : Dragon → Bool} {b next : Barrier} {s : State}
    {first last : Bool} (covered : Covers b s) (reservation : ∀ d, ready d = true → b.relaxed d)
    (scan : todo.foldlM (trimOne ready) (b, first) = some (next, last)) : Covers next s := by
  induction todo generalizing b first with
  | nil =>
    simp [List.foldlM] at scan
    exact scan.1 ▸ covered
  | cons i rest ih =>
    let n := trimCount b ready (b.cols i)
    by_cases empty : (b.cols i).drop n = []
    · simp [trimOne, n, empty] at scan
    · have tail : rest.foldlM (trimOne ready) (trimColumn b i n, first || n != 0) =
          some (next, last) := by simpa [trimOne, n, empty] using scan
      exact ih (covers_trim covered ready reservation i) reservation tail

private theorem scan_unchanged {todo : List Col} {ready : Dragon → Bool} {b next : Barrier}
    {first : Bool} (scan : todo.foldlM (trimOne ready) (b, first) = some (next, false)) :
    first = false ∧ next = b ∧ ∀ i ∈ todo,
      trimCount b ready (b.cols i) = 0 ∧ b.cols i ≠ [] := by
  induction todo generalizing b first with
  | nil =>
    simp [List.foldlM] at scan
    simp [scan.1, scan.2]
  | cons i rest ih =>
    let n := trimCount b ready (b.cols i)
    by_cases empty : (b.cols i).drop n = []
    · simp [trimOne, n, empty] at scan
    · have tail : rest.foldlM (trimOne ready) (trimColumn b i n, first || n != 0) =
          some (next, false) := by simpa [trimOne, n, empty] using scan
      obtain ⟨flag, shape, rest_zero⟩ := ih tail
      have initZero : first = false ∧ n = 0 := by simpa using flag
      rw [initZero.2, trimColumn_zero] at shape rest_zero
      rw [initZero.2] at empty
      refine ⟨initZero.1, shape, ?_⟩
      intro j mem
      rcases List.mem_cons.mp mem with rfl | later
      · exact ⟨initZero.2, by simpa using empty⟩
      · exact rest_zero j later

private theorem ready_parts {b : Barrier} {d : Dragon} (ready : readyCollection b d = true) :
    exposedCount b.core (.dragon d) = 4 ∧ ∃ j, b.free j = .fixed (.dragon d) := by
  obtain ⟨count, hasSlot⟩ := Bool.and_eq_true_iff.mp ready
  obtain ⟨j, _, fixed⟩ := List.any_eq_true.mp hasSlot
  exact ⟨beq_iff_eq.mp count, j, of_decide_eq_true fixed⟩

private theorem reserve_is_relaxed {b : Barrier} {d : Dragon} (ready : readyCollection b d = true) :
    (reserveReady b (readyCollection b)).relaxed d := by
  obtain ⟨_, j, fixed⟩ := ready_parts ready
  exact ⟨j, by simp [reserveReady, fixed, ready]⟩

private theorem no_escape {b : Barrier} (shut : (List.finRange 3).any (canOpenSlot b) = false)
    (j : Slot) : canOpenSlot b j = false := by
  apply Bool.eq_false_iff.mpr
  intro opened
  have opposed := List.any_eq_true.mpr ⟨j, List.mem_finRange j, opened⟩
  simp [shut] at opposed

private theorem ready_unique {b : Barrier} {d : Dragon} {j k : Slot}
    (shut : (List.finRange 3).any (canOpenSlot b) = false) (ready : readyCollection b d = true)
    (left : b.free j = .fixed (.dragon d)) (right : b.free k = .fixed (.dragon d)) : j = k := by
  by_cases equal : j = k
  · exact equal
  · have lower : 2 ≤ (List.finRange 3).countP (fun p => decide (b.free p = .fixed (.dragon d))) := by
      rw [List.countP_eq_length_filter]
      apply List.Nodup.length_le_of_subset (l₁ := [j, k]) (by simp [equal])
      intro p mem
      rcases List.mem_cons.mp mem with rfl | tail
      · simp [List.mem_finRange, left]
      · have same : p = k := by simpa using tail
        subst p
        simp [List.mem_finRange, right]
    have denied := no_escape shut j
    simp only [canOpenSlot, left, ready, Bool.true_and, decide_eq_false_iff_not] at denied
    omega

private theorem fixed_dragon_in_core {b : Barrier} {d : Dragon} {j : Slot}
    (fixed : b.free j = .fixed (.dragon d)) : .dragon d ∈ b.core.cards := by
  apply List.mem_flatMap_of_mem (mem_places (.free j))
  simp [Barrier.core, State.at, fixed, Cell.core, FreeCell.cards]

private theorem reserved_origin {b : Barrier} {ready : Dragon → Bool} {j : Slot} {d : Dragon}
    (reserved : (reserveReady b ready).free j = .reserved d) :
    b.free j = .reserved d ∨ (b.free j = .fixed (.dragon d) ∧ ready d = true) := by
  rcases reserve_cases b ready j with same | ⟨color, next, old, active⟩
  · exact .inl (same.symm.trans reserved)
  · have sameColor : color = d := Cell.reserved.inj (next.symm.trans reserved)
    subst color
    exact .inr ⟨old, active⟩

private structure ScanInvariant (s : State) (b : Barrier) : Prop where
  covered : Covers b s
  unique : ∀ j k d, b.free j = .reserved d → b.free k = .reserved d → j = k
  absent : ∀ d, b.relaxed d → Card.dragon d ∉ b.core.cards

private theorem core_limit {s : State} {b : Barrier} (valid : ValidState s) (covered : Covers b s) :
    DragonLimit b.core :=
  fun d => Nat.le_trans ((core_cards_sublist covered).count_le (.dragon d)) (valid.2.2.1 d)

private theorem invariant_support {s : State} {b : Barrier} (inv : ScanInvariant s b) (cards : List Card) :
    ScanInvariant s (addSupport b cards) :=
  ⟨covers_addSupport inv.covered cards, inv.unique, inv.absent⟩

private theorem scan_active_empty {b next : Barrier} {last : Bool} {d : Dragon}
    (limit : DragonLimit b.core) (ready : readyCollection b d = true)
    (scan : (List.finRange 8).foldlM (trimOne (readyCollection b))
      (reserveReady b (readyCollection b), false) = some (next, last)) :
    .dragon d ∉ next.core.cards := by
  obtain ⟨free, _, trimmed⟩ := scan_result (List.nodup_finRange 8) scan
  obtain ⟨count, _⟩ := ready_parts ready
  intro present
  obtain ⟨p, _, here⟩ := List.mem_flatMap.mp present
  cases p with
  | free j =>
    change .dragon d ∈ (next.free j).core.cards at here
    rw [show next.free j = (reserveReady b (readyCollection b)).free j from congrFun free j] at here
    cases h : b.free j with
    | locked | reserved => simp [reserveReady, h, Cell.core, FreeCell.cards] at here
    | fixed card =>
      cases card with
      | flower | num => simp [reserveReady, h, Cell.core, FreeCell.cards] at here
      | dragon e =>
        by_cases eq : d = e
        · subst e
          simp [reserveReady, h, ready, Cell.core, FreeCell.cards] at here
        · cases chosen : readyCollection b e <;>
            simp [reserveReady, h, chosen, Cell.core, FreeCell.cards, eq] at here
  | col i =>
    obtain ⟨n, shape, _, removes⟩ := trimmed i (List.mem_finRange i)
    change .dragon d ∈ next.cols i at here
    rw [show next.cols i = (b.cols i).drop n from shape] at here
    have buried : .dragon d ∉ (b.cols i).tail :=
      List.count_eq_zero.mp (buried_zero b.core d (limit d) count (.col i))
    have old := (List.drop_sublist n (b.cols i)).subset here
    cases column : b.cols i with
    | nil => simp [column] at old
    | cons card tail =>
      simp only [column, List.mem_cons] at old
      rcases old with same | deeper
      · subst card
        have positive := removes d (by simp [reserveReady, column]) ready
        cases n with
        | zero => omega
        | succ k =>
          have mem := (List.drop_sublist k tail).subset (by simpa [column] using here)
          exact buried (by simpa [column] using mem)
      · exact buried (by simpa [column] using deeper)

private theorem scan_core_sublist {b next : Barrier} {last : Bool}
    (scan : (List.finRange 8).foldlM (trimOne (readyCollection b))
      (reserveReady b (readyCollection b), false) = some (next, last)) :
    next.core.cards.Sublist b.core.cards := by
  obtain ⟨free, _, trimmed⟩ := scan_result (List.nodup_finRange 8) scan
  apply flatMap_sublist
  intro p
  cases p with
  | col i =>
    obtain ⟨n, shape, _, _⟩ := trimmed i (List.mem_finRange i)
    change (next.cols i).Sublist (b.cols i)
    rw [show next.cols i = (b.cols i).drop n from shape]
    exact List.drop_sublist _ _
  | free j =>
    change (next.free j).core.cards.Sublist (b.free j).core.cards
    rw [show next.free j = (reserveReady b (readyCollection b)).free j from congrFun free j]
    rcases reserve_cases b (readyCollection b) j with same | ⟨d, reserved, _, _⟩
    · rw [same]
      exact List.Sublist.refl _
    · simp [reserved, Cell.core, FreeCell.cards]

private theorem invariant_scan {s : State} {b next : Barrier} {last : Bool}
    (valid : ValidState s) (inv : ScanInvariant s b)
    (shut : (List.finRange 3).any (canOpenSlot b) = false)
    (scan : (List.finRange 8).foldlM (trimOne (readyCollection b))
      (reserveReady b (readyCollection b), false) = some (next, last)) : ScanInvariant s next := by
  obtain ⟨free, _, _⟩ := scan_result (List.nodup_finRange 8) scan
  have origin {j d} (h : next.free j = .reserved d) :=
    reserved_origin ((congrFun free j).symm.trans h)
  refine ⟨scan_covers (covers_reserve inv.covered _) (fun _ => reserve_is_relaxed) scan, ?_, ?_⟩
  · intro j k d h₁ h₂
    rcases origin h₁ with old₁ | ⟨new₁, active⟩ <;>
      rcases origin h₂ with old₂ | ⟨new₂, _⟩
    · exact inv.unique j k d old₁ old₂
    · exact False.elim (inv.absent d ⟨j, old₁⟩ (fixed_dragon_in_core new₂))
    · exact False.elim (inv.absent d ⟨k, old₂⟩ (fixed_dragon_in_core new₁))
    · exact ready_unique shut active new₁ new₂
  · rintro d ⟨j, reserved⟩
    rcases origin reserved with old | ⟨_, ready⟩
    · exact fun mem => inv.absent d ⟨j, old⟩ ((scan_core_sublist scan).subset mem)
    · exact scan_active_empty (core_limit valid inv.covered) ready scan

private theorem ready_has_column {b : Barrier} {d : Dragon} (ready : readyCollection b d = true) :
    ∃ i, (b.cols i).head? = some (.dragon d) := by
  obtain ⟨count, _⟩ := ready_parts ready
  apply Classical.byContradiction
  intro none
  have col_zero : ((List.finRange 8).map Place.col).countP
      (fun p => b.core.top p == some (.dragon d)) = 0 := by
    apply List.countP_eq_zero.mpr
    intro p mem positive
    obtain ⟨i, _, rfl⟩ := List.mem_map.mp mem
    exact none ⟨i, beq_iff_eq.mp positive⟩
  unfold exposedCount places at count
  rw [List.countP_append, col_zero, Nat.zero_add] at count
  have upper := List.countP_le_length (p := fun p => b.core.top p == some (.dragon d))
    (l := (List.finRange 3).map Place.free)
  simp [count] at upper

private theorem support_in_round (b : Barrier) (i : Col) {card : Card}
    (top : (b.cols i).head? = some card) : (addSupport b (exposedColumns b)).support card = true := by
  have mem : card ∈ exposedColumns b :=
    List.mem_filterMap.mpr ⟨i, List.mem_finRange i, top⟩
  simp [addSupport, mem]

private theorem no_home_number {b : Barrier} {suit : Suit} {rank : Rank}
    (member : Card.num suit rank ∈ b.core.cards) (blocked : home b (.num suit rank) = false) :
    b.noHome (.num suit rank) := by
  have low := lowest_le_of_mem member
  simp only [home, decide_eq_false_iff_not] at blocked
  change lowest b.core suit < points rank
  omega

private theorem fixed_round_closed {s : State} {b next : Barrier} (valid : ValidState s)
    (inv : ScanInvariant s b)
    (tracked : ∀ i c, (b.cols i).head? = some c → b.support c = true)
    (shut : (List.finRange 3).any (canOpenSlot b) = false)
    (scan : (List.finRange 8).foldlM (trimOne (readyCollection b))
      (reserveReady b (readyCollection b), false) = some (next, false)) :
    Closed next := by
  obtain ⟨_, fixed, trimmed⟩ := scan_unchanged scan
  have inactive (d : Dragon) : readyCollection b d = false := by
    apply Bool.eq_false_iff.mpr
    intro active
    obtain ⟨i, top⟩ := ready_has_column active
    have positive := exposes_removed
      (b := reserveReady b (readyCollection b)) (i := i) top active
    rw [(trimmed i (List.mem_finRange i)).1] at positive
    omega
  have same : reserveReady b (readyCollection b) = b := by
    cases b with
    | mk cols free support =>
      simp only [reserveReady, Barrier.mk.injEq, true_and, and_true]
      funext j
      cases old : free j with
      | locked | reserved => rfl
      | fixed card => cases card <;> simp [inactive]
  rw [same] at fixed trimmed
  subst next
  have trimmed_at (i : Col) := trimmed i (List.mem_finRange i)
  constructor
  · exact fun i => (trimmed_at i).2
  · exact fun i suit rank => tracked i (.num suit rank)
  · intro i c top
    have zero : topTrim b (readyCollection b) (b.cols i) = 0 :=
      Nat.eq_zero_of_le_zero ((trimmed_at i).1 ▸ topTrim_le b (readyCollection b) (b.cols i))
    cases c with
    | flower => simp [topTrim, top] at zero
    | dragon => trivial
    | num suit rank =>
      have mem : Card.num suit rank ∈ b.core.cards := top_mem_cards (s := b.core) (p := .col i) top
      apply no_home_number mem
      cases h : home b (.num suit rank) <;> simp [topTrim, top, h] at zero ⊢
  · intro i run bottom initial legal last
    apply noStackCheck_sound
    apply Bool.eq_true_of_ne_false
    intro denied
    obtain ⟨rest, append⟩ := initial
    have length : run.length ≤ (b.cols i).length := by rw [← append, List.length_append]; omega
    have take : (b.cols i).take run.length = run := by simp [← append]
    have positive : run.length ≤ trimCount b (readyCollection b) (b.cols i) :=
      trimRun_le length (by simp [take, canTrimRun, last, legal, denied])
    rw [(trimmed_at i).1] at positive
    have empty : run = [] := by simpa using positive
    simp [empty] at last
  · intro j c held
    have noOpen := no_escape shut j
    cases c with
    | dragon => trivial
    | flower =>
      have actual := inv.covered.free j
      rw [held] at actual
      exact (valid.2.2.2 j) actual
    | num suit rank =>
      have top : b.core.top (.free j) = some (.num suit rank) := by
        simp [State.top, State.at, Barrier.core, held, Cell.core, FreeCell.cards]
      simp only [canOpenSlot, held, Bool.or_eq_false_iff] at noOpen
      exact no_home_number (top_mem_cards top) noOpen.1
  · intro j c held
    have noOpen := no_escape shut j
    cases c with
    | dragon | flower => intro target _; cases target <;> rfl
    | num suit rank =>
      simp only [canOpenSlot, held, Bool.or_eq_false_iff] at noOpen
      exact noStackCheck_sound (by simpa using noOpen.2)
  · exact inv.unique
  · exact inv.absent
  · intro j d held
    have count := Nat.le_trans (exposedCount_le_count b.core (.dragon d)) (core_limit valid inv.covered d)
    have notFour : exposedCount b.core (.dragon d) ≠ 4 := by
      intro four
      have fixedSlot : (List.finRange 3).any (fun slot => decide (b.free slot = .fixed (.dragon d))) = true :=
        List.any_eq_true.mpr ⟨j, List.mem_finRange j, decide_eq_true held⟩
      have none := inactive d
      simp [readyCollection, four, fixedSlot] at none
    omega

private theorem initial_invariant {s : State} (noEmpty : hasEmptySlot s = false) :
    ScanInvariant s (initialBarrier s) := by
  have noReserved (j : Slot) (d : Dragon) : (initialBarrier s).free j ≠ .reserved d := by
    cases cell : s.free j <;> simp [initialBarrier, cell]
  refine ⟨⟨fun i => ⟨[], rfl, by simp⟩, ?_⟩,
    fun j _ d held _ => False.elim (noReserved j d held), ?_⟩
  · intro j
    cases cell : s.free j with
    | empty =>
      have conflict : hasEmptySlot s = true :=
        List.any_eq_true.mpr ⟨j, List.mem_finRange j, decide_eq_true cell⟩
      simp [noEmpty] at conflict
    | locked | hold => simp [initialBarrier, cell, Cell.matches]
  · rintro d ⟨j, held⟩
    exact False.elim (noReserved j d held)

private theorem relax_round_sound {s : State} {b next : Barrier} {flag : Bool}
    (valid : ValidState s) (inv : ScanInvariant s b) (round : relaxRound b = some (next, flag)) :
    ScanInvariant s next ∧ (flag = false → Closed next) := by
  unfold relaxRound at round
  dsimp only at round
  split at round
  · contradiction
  · rename_i denied
    let exposed := addSupport b (exposedColumns b)
    have shut : (List.finRange 3).any (canOpenSlot exposed) = false := Bool.eq_false_iff.mpr denied
    have exposedInv := invariant_support inv (exposedColumns b)
    have current := invariant_scan valid exposedInv shut round
    refine ⟨current, ?_⟩
    intro fixed
    subst flag
    exact fixed_round_closed valid exposedInv (fun i _ top => support_in_round b i top) shut round

private theorem saturate_invariant {s : State} {b next : Barrier} {fuel : Nat} (valid : ValidState s)
    (inv : ScanInvariant s b) (result : saturate fuel b = some next) :
    Closed next ∧ Covers next s := by
  induction fuel generalizing b with
  | zero => simp [saturate] at result
  | succ fuel ih =>
    cases round : relaxRound b with
    | none => simp [saturate, round] at result
    | some step =>
      obtain ⟨mid, flag⟩ := step
      obtain ⟨nextInv, fixed⟩ := relax_round_sound valid inv round
      cases flag with
      | false =>
        have equal : mid = next := by simpa [saturate, round] using result
        subst next
        exact ⟨fixed rfl, nextInv.covered⟩
      | true =>
        exact ih nextInv (by simpa [saturate, round] using result)

/-- On a valid input with no empty slot, saturation itself establishes both
    certificate conditions. The verifier is independent of this proof. -/
theorem saturate_closed_covers {s : State} {next : Barrier} {fuel : Nat}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : saturate fuel (initialBarrier s) = some next) : Closed next ∧ Covers next s :=
  saturate_invariant valid (initial_invariant noEmpty) result

theorem saturate_no_win {s : State} {next : Barrier} {fuel : Nat}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : saturate fuel (initialBarrier s) = some next) (n : Nat) : ¬ WinsIn s n := by
  obtain ⟨closed, covers⟩ := saturate_closed_covers valid noEmpty result
  exact no_win_of_closed_barrier closed covers

/-- Successful unbounded executions of the modeled do-while scan.
    Escape rounds have no derivation. -/
inductive Saturates : Barrier → Barrier → Prop where
  | stalled {b next} : relaxRound b = some (next, false) → Saturates b next
  | advances {b mid next} : relaxRound b = some (mid, true) → Saturates mid next → Saturates b next

private theorem saturates_invariant {s : State} {b next : Barrier} (valid : ValidState s)
    (inv : ScanInvariant s b) (result : Saturates b next) : Closed next ∧ Covers next s := by
  induction result with
  | stalled round =>
    obtain ⟨state, closed⟩ := relax_round_sound valid inv round
    exact ⟨closed rfl, state.covered⟩
  | advances round _ ih => exact ih (relax_round_sound valid inv round).1

theorem saturates_closed_covers {s : State} {next : Barrier}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : Saturates (initialBarrier s) next) : Closed next ∧ Covers next s :=
  saturates_invariant valid (initial_invariant noEmpty) result

theorem saturates_no_win {s : State} {next : Barrier}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : Saturates (initialBarrier s) next) (n : Nat) : ¬ WinsIn s n := by
  obtain ⟨closed, covers⟩ := saturates_closed_covers valid noEmpty result
  exact no_win_of_closed_barrier closed covers

end Shenzhen.ZeroBuffer
