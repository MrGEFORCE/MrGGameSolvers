import Shenzhen.Basic

namespace Shenzhen

theorem autoLimit_pop_ge (s : State) (p : Place) : autoLimit s ≤ autoLimit (s.pop p) := by
  unfold autoLimit minLowest
  rw [pop_live]
  have hr := lowest_pop_ge s p .r
  have hg := lowest_pop_ge s p .g
  have hb := lowest_pop_ge s p .b
  omega
theorem readyAt_pop_other (s : State) (p q : Place) (hne : q ≠ p)
    (h : readyAt s q = true) : readyAt (s.pop p) q = true := by
  have top_same : (s.pop p).top q = s.top q := congrArg List.head? (pop_at_other s p q hne)
  unfold readyAt at *
  rw [top_same]
  cases ht : s.top q with
  | none => simp [ht] at h
  | some c =>
    cases c with
    | flower => simpa [ht, autoReady] using h
    | dragon d => simp [ht, autoReady] at h
    | num suit rank =>
      have upper := lowest_le_of_mem (top_mem_cards (top_same.trans ht))
      have lower := lowest_pop_ge s p suit
      have limit := autoLimit_pop_ge s p
      simp only [ht, Option.any_some, autoReady, Bool.and_eq_true, decide_eq_true_eq] at h ⊢
      exact ⟨by omega, by omega⟩
theorem autoStep_wf : WellFounded (fun t s => AutoStep s t) := by
  apply Subrelation.wf (r := (measure fun s : State => s.cards.length).rel) _ (measure _).wf
  intro t s edge
  cases edge with
  | pop p ready => exact ready_length_lt s p ready
theorem stable_of_find_none (s : State) (h : places.find? (readyAt s) = none) : Stable s := by
  intro p
  have impossible := List.find?_eq_none.mp h p (mem_places p)
  simpa using impossible

theorem autoReduce_spec (s : State) : AutoSteps s (autoReduce s) ∧ Stable (autoReduce s) := by
  rw [autoReduce]
  cases h : places.find? (readyAt s) with
  | none => exact ⟨.refl s, stable_of_find_none s h⟩
  | some p =>
    have hp := List.find?_some h
    have reduced := autoReduce_spec (s.pop p)
    exact ⟨.step (.pop s p hp) reduced.1, reduced.2⟩
termination_by s.cards.length
decreasing_by exact ready_length_lt s p hp

theorem autoReduce_pop_eq (s : State) (p : Place) (hp : readyAt s p = true) :
    autoReduce s = autoReduce (s.pop p) := by
  conv => lhs; rw [autoReduce]
  cases h : places.find? (readyAt s) with
  | none => simp [stable_of_find_none s h p] at hp
  | some q =>
    have hq := List.find?_some h
    by_cases eq : p = q
    · subst q
      rfl
    · calc
        autoReduce (s.pop q) = autoReduce ((s.pop q).pop p) :=
          autoReduce_pop_eq (s.pop q) p (readyAt_pop_other s q p eq hp)
        _ = autoReduce ((s.pop p).pop q) := congrArg autoReduce (pop_comm s q p (Ne.symm eq))
        _ = autoReduce (s.pop p) :=
          (autoReduce_pop_eq (s.pop p) q (readyAt_pop_other s p q (Ne.symm eq) hq)).symm
termination_by s.cards.length
decreasing_by
  · exact ready_length_lt s q hq
  · exact ready_length_lt s p hp

theorem autoReduce_eq_of_steps {s t : State} (path : AutoSteps s t) :
    autoReduce s = autoReduce t := by
  induction path with
  | refl => rfl
  | step edge _ ih =>
    cases edge with
    | pop p ready => exact (autoReduce_pop_eq _ p ready).trans ih

theorem autoReduce_of_stable {s : State} (stable : Stable s) : autoReduce s = s := by
  have find_none : places.find? (readyAt s) = none := by
    apply List.find?_eq_none.mpr
    intro p _
    simp [stable p]
  rw [autoReduce, find_none]

theorem autoReduce_unique {s t : State} (path : AutoSteps s t) (stable : Stable t) :
    autoReduce s = t := (autoReduce_eq_of_steps path).trans (autoReduce_of_stable stable)

@[simp] theorem autoReduce_idem (s : State) : autoReduce (autoReduce s) = autoReduce s :=
  autoReduce_of_stable (autoReduce_spec s).2

theorem valid_pop (s : State) (p : Place) (valid : ValidState s) : ValidState (s.pop p) := by
  have sub := pop_cards_sublist s p
  refine ⟨fun suit rank => Nat.le_trans (sub.count_le _) (valid.1 suit rank),
    Nat.le_trans (sub.count_le _) valid.2.1, fun d => Nat.le_trans (sub.count_le _) (valid.2.2.1 d), ?_⟩
  intro j
  cases p with
  | col i => exact valid.2.2.2 j
  | free i =>
    by_cases eq : j = i
    · subst j
      simp only [State.pop, State.setFree, ↓reduceIte]
      split <;> simp
    · simpa [State.pop, State.setFree, eq] using valid.2.2.2 j

theorem valid_autoSteps {s t : State} (path : AutoSteps s t) (valid : ValidState s) : ValidState t := by
  induction path with
  | refl => assumption
  | step edge _ ih =>
    cases edge with
    | pop p _ => exact ih (valid_pop _ p valid)

theorem valid_autoReduce (s : State) (valid : ValidState s) : ValidState (autoReduce s) :=
  valid_autoSteps (autoReduce_spec s).1 valid

structure Permutation (α : Type) where
  forward : α → α
  backward : α → α
  backward_forward : ∀ i, backward (forward i) = i
  forward_backward : ∀ i, forward (backward i) = i

theorem Permutation.forward_eq_iff {α : Type} (perm : Permutation α) (i j : α) :
    perm.forward i = perm.forward j ↔ i = j := by
  constructor
  · intro eq
    simpa only [perm.backward_forward] using congrArg perm.backward eq
  · exact congrArg perm.forward

def Permutation.identity (α : Type) : Permutation α :=
  ⟨id, id, fun _ => rfl, fun _ => rfl⟩

def swapIndex {α : Type} [DecidableEq α] (i j x : α) : α :=
  if x = i then j else if x = j then i else x

def Permutation.swap {α : Type} [DecidableEq α] (i j : α) : Permutation α := by
  have involution : ∀ x, swapIndex i j (swapIndex i j x) = x := by
    intro x
    by_cases eq : i = j
    · subst j
      by_cases h : x = i <;> simp [swapIndex, h]
    · by_cases hi : x = i
      · simp [swapIndex, hi, Ne.symm eq]
      · by_cases hj : x = j <;> simp [swapIndex, hi, hj]
  exact ⟨swapIndex i j, swapIndex i j, involution, involution⟩

def State.reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) : State :=
  ⟨fun i => s.cols (col.forward i), fun j => s.free (slot.forward j), s.live⟩

@[simp] theorem reindex_live (s : State) (col : Permutation Col) (slot : Permutation Slot) :
    (s.reindex col slot).live = s.live := rfl

@[simp] theorem reindex_cols (s : State) (col : Permutation Col) (slot : Permutation Slot) (i : Col) :
    (s.reindex col slot).cols i = s.cols (col.forward i) := rfl

@[simp] theorem reindex_free (s : State) (col : Permutation Col) (slot : Permutation Slot) (i : Slot) :
    (s.reindex col slot).free i = s.free (slot.forward i) := rfl

def Place.rename (col : Permutation Col) (slot : Permutation Slot) : Place → Place
  | .col i => .col (col.forward i)
  | .free j => .free (slot.forward j)

theorem exists_renamed (col : Permutation Col) (slot : Permutation Slot) (p : Place) :
    ∃ q : Place, q.rename col slot = p := by
  cases p with
  | col i => exact ⟨.col (col.backward i), by simp [Place.rename, col.forward_backward]⟩
  | free i => exact ⟨.free (slot.backward i), by simp [Place.rename, slot.forward_backward]⟩

theorem at_reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) (p : Place) :
    (s.reindex col slot).at p = s.at (p.rename col slot) := by
  cases p <;> rfl

theorem mem_reindex_cards (s : State) (col : Permutation Col) (slot : Permutation Slot) (c : Card) :
    c ∈ (s.reindex col slot).cards ↔ c ∈ s.cards := by
  simp only [State.cards, List.mem_flatMap, at_reindex]
  constructor
  · rintro ⟨p, _, mem⟩
    exact ⟨_, mem_places _, mem⟩
  · rintro ⟨p, _, mem⟩
    obtain ⟨q, eq⟩ := exists_renamed col slot p
    exact ⟨q, mem_places q, eq.symm ▸ mem⟩

theorem lowest_reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) (suit : Suit) :
    lowest (s.reindex col slot) suit = lowest s suit := by
  apply Nat.le_antisymm
  · apply (le_lowestIn_iff _ suit _ (lowestIn_le_ten suit _)).mpr
    intro rank mem
    exact lowest_le_of_mem ((mem_reindex_cards s col slot _).mpr mem)
  · apply (le_lowestIn_iff _ suit _ (lowestIn_le_ten suit _)).mpr
    intro rank mem
    exact lowest_le_of_mem ((mem_reindex_cards s col slot _).mp mem)

theorem readyAt_reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) (p : Place) :
    readyAt (s.reindex col slot) p = readyAt s (p.rename col slot) := by
  unfold readyAt State.top
  rw [at_reindex]
  apply congrArg (fun check => ((s.at (p.rename col slot)).head?).any check)
  funext c
  cases c <;> simp [autoReady, autoLimit, minLowest, lowest_reindex] <;> rfl

theorem pop_reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) (p : Place) :
    (s.reindex col slot).pop p = (s.pop (p.rename col slot)).reindex col slot := by
  cases p <;> simp [State.pop, Place.rename, State.reindex, State.setCol, State.setFree,
    Permutation.forward_eq_iff] <;> rfl

theorem autoSteps_reindex {s t : State} (path : AutoSteps s t)
    (col : Permutation Col) (slot : Permutation Slot) :
    AutoSteps (s.reindex col slot) (t.reindex col slot) := by
  induction path with
  | refl => exact .refl _
  | step edge _ ih =>
    cases edge with
    | pop p hp =>
      obtain ⟨q, eq⟩ := exists_renamed col slot p
      apply AutoSteps.step _ ih
      rw [← eq, ← pop_reindex]
      exact AutoStep.pop _ q (by rw [readyAt_reindex, eq]; exact hp)

theorem autoReduce_reindex (s : State) (col : Permutation Col) (slot : Permutation Slot) :
    autoReduce (s.reindex col slot) = (autoReduce s).reindex col slot := by
  apply autoReduce_unique (autoSteps_reindex (autoReduce_spec s).1 col slot)
  intro p
  rw [readyAt_reindex]
  exact (autoReduce_spec s).2 _

def marked (floor : Nat) (card : Card) (below : List Card) : Bool :=
  match card with
  | .num suit rank =>
    decide (points rank > lowestIn suit below) ||
      decide (points rank > max floor (min (lowestIn .r below) (min (lowestIn .g below) (lowestIn .b below))))
  | .dragon d => below.contains (.dragon d)
  | .flower => false

def extendRuns (fits blocked : Bool) (below : Bool × Nat) : Bool × Nat :=
  let joinedMarked := fits && below.1
  (joinedMarked || blocked, below.2 + (if blocked && !joinedMarked then 1 else 0))

/-- Track whether the highest run is marked, together with the count of marked runs. -/
def forcedRuns (floor : Nat) : List Card → Bool × Nat
  | [] => (false, 0)
  | card :: below =>
    extendRuns (below.head?.any (canStack card)) (marked floor card below) (forcedRuns floor below)

def dragonGroups (s : State) : Nat :=
  [Dragon.bai, .fa, .zh].countP fun d => s.cards.contains (.dragon d)

def baseLowerBound (s : State) : Nat :=
  let floor := if s.live then 2 else 0
  let runs := ((List.finRange 8).map fun i => (forcedRuns floor (s.cols i)).2).sum
  dragonGroups s + runs

private theorem lowestIn_ge_of_subset (s : State) (below : List Card)
    (subset : ∀ c ∈ below, c ∈ s.cards) (suit : Suit) :
    lowest s suit ≤ lowestIn suit below := by
  apply (le_lowestIn_iff _ suit below (lowestIn_le_ten suit s.cards)).mpr
  intro rank h
  exact lowest_le_of_mem (subset _ h)

/-- A ready card cannot contribute either of the two numeric blocking marks. -/
theorem ready_not_marked (s : State) (card : Card) (below : List Card)
    (subset : ∀ c ∈ below, c ∈ s.cards) (h : autoReady s card = true) :
    marked (if s.live then 2 else 0) card below = false := by
  cases card with
  | flower => rfl
  | dragon d => simp [autoReady] at h
  | num suit rank =>
    have same := lowestIn_ge_of_subset s below subset suit
    have red := lowestIn_ge_of_subset s below subset .r
    have green := lowestIn_ge_of_subset s below subset .g
    have blue := lowestIn_ge_of_subset s below subset .b
    simp only [autoReady, Bool.and_eq_true, decide_eq_true_eq, autoLimit, minLowest] at h
    simp only [marked, Bool.or_eq_false_iff, decide_eq_false_iff_not, gt_iff_lt]
    refine ⟨by omega, ?_⟩
    rw [Nat.not_lt]
    by_cases floor : points rank ≤ (if s.live then 2 else 0)
    · exact Nat.le_trans floor (Nat.le_max_left _ _)
    · have lows : points rank ≤ min (lowest s .r) (min (lowest s .g) (lowest s .b)) := by
        have bound := of_decide_eq_true h.2
        by_cases higher : (if s.live then 2 else 0) ≤ min (lowest s .r) (min (lowest s .g) (lowest s .b))
        · simpa only [Nat.max_eq_right higher] using bound
        · have le := Nat.le_of_lt (Nat.lt_of_not_ge higher)
          exact False.elim (floor (by simpa only [Nat.max_eq_left le] using bound))
      rcases Nat.le_min.mp lows with ⟨r, gb⟩
      rcases Nat.le_min.mp gb with ⟨g, b⟩
      apply Nat.le_trans _ (Nat.le_max_right _ _)
      exact Nat.le_min.mpr ⟨Nat.le_trans r red, Nat.le_min.mpr ⟨Nat.le_trans g green, Nat.le_trans b blue⟩⟩

theorem forcedRuns_unmarked_top (floor : Nat) (card : Card) (below : List Card)
    (h : marked floor card below = false) :
    (forcedRuns floor (card :: below)).2 = (forcedRuns floor below).2 := by
  simp [forcedRuns, extendRuns, h]

theorem forcedRuns_prepend_non_decreasing (floor : Nat) (card : Card) (below : List Card) :
    (forcedRuns floor below).2 ≤ (forcedRuns floor (card :: below)).2 := by
  cases h : forcedRuns floor below
  simp only [forcedRuns, extendRuns, h]
  omega

private theorem extendRuns_credit (base : Nat) (fits blocked : Bool) (tail : Bool × Nat)
    (credit : tail.2 ≤ base + (if fits && tail.1 then 1 else 0)) :
    (extendRuns fits blocked tail).2 ≤ base + (if (extendRuns fits blocked tail).1 then 1 else 0) := by
  rcases tail with ⟨flag, count⟩
  cases fits <;> cases blocked <;> cases flag <;> simp [extendRuns] at credit ⊢ <;> omega

theorem forcedRuns_cons_eq (floor : Nat) (card : Card) (below : List Card) :
    forcedRuns floor (card :: below) =
      extendRuns (below.head?.any (canStack card)) (marked floor card below) (forcedRuns floor below) := rfl

/-- On a contiguous run, once adding one card raises the count, the open run
    is marked and no further card in that run can raise it again. -/
private theorem forcedRuns_add_run_credit (floor : Nat) (front back : List Card)
    (run : isRun front = true) :
    (forcedRuns floor (front ++ back)).2 ≤
      (forcedRuns floor back).2 + (if (forcedRuns floor (front ++ back)).1 then 1 else 0) := by
  induction front with
  | nil => simp [isRun] at run
  | cons card rest ih =>
    cases rest with
    | nil =>
      simp only [List.cons_append, List.nil_append, forcedRuns_cons_eq]
      apply extendRuns_credit
      omega
    | cons next rest =>
      simp only [isRun, Bool.and_eq_true] at run
      have credit := ih run.2
      rw [List.cons_append, forcedRuns_cons_eq]
      have fits : (((next :: rest) ++ back).head?).any (canStack card) = true := run.1
      rw [fits]
      exact extendRuns_credit _ _ _ _ (by simpa using credit)

theorem forcedRuns_remove_run (floor : Nat) (front back : List Card) (run : isRun front = true) :
    (forcedRuns floor (front ++ back)).2 ≤ (forcedRuns floor back).2 + 1 := by
  have credit := forcedRuns_add_run_credit floor front back run
  split at credit <;> omega

theorem auto_pop_keeps_column_runs (s : State) (p : Place) (ready : readyAt s p = true) (i : Col) :
    (forcedRuns (if (s.pop p).live then 2 else 0) ((s.pop p).cols i)).2 =
      (forcedRuns (if s.live then 2 else 0) (s.cols i)).2 := by
  rw [pop_live]
  by_cases eq : Place.col i = p
  · subst p
    cases h : s.cols i with
    | nil => simp [readyAt, State.top, State.at, h] at ready
    | cons card below =>
      have in_board : ∀ c ∈ below, c ∈ s.cards := by
        intro c hc
        apply List.mem_flatMap_of_mem (mem_places (.col i))
        simp [State.at, h, hc]
      have ready_card : autoReady s card = true := by simpa [readyAt, State.top, State.at, h] using ready
      have unmarked := ready_not_marked s card below in_board ready_card
      simpa [State.pop, State.setCol, h] using (forcedRuns_unmarked_top _ _ _ unmarked).symm
  · exact congrArg (fun cards => (forcedRuns (if s.live then 2 else 0) cards).2)
      (pop_at_other s p (.col i) eq)

theorem mem_pop_of_other_card (s : State) (p : Place) (card : Card)
    (other : s.top p ≠ some card) (mem : card ∈ s.cards) : card ∈ (s.pop p).cards := by
  obtain ⟨q, hq, present⟩ := List.mem_flatMap.mp mem
  apply List.mem_flatMap_of_mem (f := (s.pop p).at) hq
  by_cases eq : q = p
  · subst q
    rw [pop_at_same]
    cases contents : s.at p with
    | nil => simp [contents] at present
    | cons top rest =>
      simp only [contents, List.mem_cons] at present
      simp only [List.tail_cons]
      rcases present with rfl | in_rest
      · exact False.elim (other (by simp [State.top, contents]))
      · exact in_rest
  · simpa only [pop_at_other s p q eq] using present

theorem auto_pop_keeps_dragon_groups (s : State) (p : Place) (ready : readyAt s p = true) :
    dragonGroups (s.pop p) = dragonGroups s := by
  unfold dragonGroups
  congr 1
  funext d
  have other : s.top p ≠ some (.dragon d) := by
    intro eq
    simp [readyAt, eq, autoReady] at ready
  have equiv : Card.dragon d ∈ (s.pop p).cards ↔ Card.dragon d ∈ s.cards :=
    ⟨fun h => (pop_cards_sublist s p).subset h, mem_pop_of_other_card s p _ other⟩
  exact Bool.eq_iff_iff.mpr (List.contains_iff_mem.trans (equiv.trans List.contains_iff_mem.symm))

theorem autoSteps_keep_base_bound {s t : State} (path : AutoSteps s t) :
    baseLowerBound t = baseLowerBound s := by
  induction path with
  | refl => rfl
  | step edge _ ih =>
    rw [ih]
    cases edge with
    | pop p ready =>
      unfold baseLowerBound
      rw [auto_pop_keeps_dragon_groups _ p ready]
      simp only [auto_pop_keeps_column_runs _ p ready]

theorem autoReduce_keeps_base_bound (s : State) : baseLowerBound (autoReduce s) = baseLowerBound s :=
  autoSteps_keep_base_bound (autoReduce_spec s).1

theorem minLowest_le_card {s : State} {suit : Suit} {rank : Rank}
    (mem : Card.num suit rank ∈ s.cards) : minLowest s ≤ points rank := by
  have low := lowest_le_of_mem mem
  cases suit <;> unfold minLowest <;> omega

structure Cover where
  column : Col
  upper : Card
  lower : Card
  deriving DecidableEq

def Cover.present (s : State) (e : Cover) : Prop :=
  ∃ above below, s.cols e.column = above ++ e.upper :: e.lower :: below

def Cover.blocksReady (upper lower : Card) : Prop :=
  match upper, lower with
  | .num x a, .num y b => (x = y ∧ points b < points a) ∨ max 2 (points b) < points a
  | .dragon d, .dragon w => d = w
  | _, _ => False

/-- Each covering card is prevented from disappearing for free by one
    of the covered cards. A covered dragon also rules out collecting
    a covering dragon of that color. -/
structure ClosedRing where
  covers : List Cover
  nonempty : covers ≠ []
  closed : ∀ e ∈ covers, ∃ f ∈ covers, Cover.blocksReady e.upper f.lower
  deriving DecidableEq

def ClosedRing.present (s : State) (ring : ClosedRing) : Prop :=
  ∀ e ∈ ring.covers, e.present s

def ClosedRing.uses (ring : ClosedRing) (i : Col) : Prop :=
  ∃ e ∈ ring.covers, e.column = i

private theorem col_card_mem (s : State) (i : Col) {c : Card} (mem : c ∈ s.cols i) :
    c ∈ s.cards := List.mem_flatMap_of_mem (mem_places (.col i)) mem

private theorem blocked_by_present {s : State} {upper lower : Card}
    (blocked : Cover.blocksReady upper lower) (mem : lower ∈ s.cards) :
    autoReady s upper = false := by
  cases upper <;> cases lower <;> simp only [Cover.blocksReady] at blocked <;> try contradiction
  case dragon.dragon => rfl
  case num.num x a y b =>
    have low := lowest_le_of_mem mem
    have global := minLowest_le_card mem
    apply Bool.eq_false_iff.mpr
    intro ready
    have guard : points a = lowest s x ∧ points a ≤ autoLimit s := by
      simpa only [autoReady, Bool.and_eq_true, decide_eq_true_eq] using ready
    rcases blocked with ⟨same, less⟩ | across
    · subst y
      omega
    · have ceiling := guard.2
      unfold autoLimit at ceiling
      by_cases live : s.live = true
      · simp only [ite_eq_left live] at ceiling
        omega
      · simp only [ite_eq_right live] at ceiling
        omega

theorem cover_lower_mem {s : State} {e : Cover} (present : e.present s) :
    e.lower ∈ s.cards := by
  obtain ⟨a, b, h⟩ := present
  apply col_card_mem s e.column
  simp [h]

theorem cover_lower_buried {s : State} {e : Cover} (present : e.present s) :
    e.lower ∈ (s.at (.col e.column)).tail := by
  obtain ⟨above, below, h⟩ := present
  change e.lower ∈ (s.cols e.column).tail
  cases above <;> simp [h]

private theorem ring_pop {s : State} {ring : ClosedRing} (present : ring.present s) (p : Place)
    (ready : readyAt s p = true) : ring.present (s.pop p) := by
  intro e he
  obtain ⟨above, below, h⟩ := present e he
  by_cases eq : Place.col e.column = p
  · subst p
    have changed : (s.pop (.col e.column)).cols e.column = (s.cols e.column).tail :=
      pop_at_same s (.col e.column)
    cases above with
    | nil =>
      obtain ⟨f, hf, blocks⟩ := ring.closed e he
      have forbidden := blocked_by_present blocks (cover_lower_mem (present f hf))
      simp [readyAt, State.top, State.at, h, forbidden] at ready
    | cons top rest =>
      exact ⟨rest, below, by rw [changed, h]; rfl⟩
  · have unchanged : (s.pop p).cols e.column = s.cols e.column := pop_at_other s p (.col e.column) eq
    exact ⟨above, below, unchanged.trans h⟩

theorem ring_autoSteps {s t : State} {ring : ClosedRing}
    (present : ring.present s) (path : AutoSteps s t) : ring.present t := by
  induction path with
  | refl => exact present
  | step edge _ ih =>
    cases edge with
    | pop p ready => exact ih (ring_pop present p ready)

end Shenzhen
