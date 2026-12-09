import Shenzhen.Symmetry

namespace Shenzhen

section StaticDeadlocks

theorem static_ring_pack_admissible {s : State} {n : Nat} {rings : List ClosedRing}
    (valid : ValidState s) (pack : RingPack s rings) (win : WinsIn s n) :
    dragonGroups s + outsideRunBound s rings + rings.length ≤ n := by
  have limit : DragonLimit s := valid.2.2.1
  clear valid
  induction win generalizing rings with
  | @done s goal =>
    have empty : s.cards = [] := goal
    have no_rings : rings = [] := by
      cases rings with
      | nil => rfl
      | cons ring more =>
        have here := pack.1 ring List.mem_cons_self
        cases h : ring.covers with
        | nil => exact False.elim (ring.nonempty h)
        | cons e rest =>
          have mem := cover_lower_mem (here e (by simp [h]))
          simp [empty] at mem
    have base := baseLowerBound_goal_zero goal
    rw [base_eq] at base
    have outside : outsideRunBound s [] = sumAt (List.finRange 8) (colBound s) := by
      simp [outsideRunBound, reservedColumn]
    rw [no_rings, outside]
    simpa using Nat.le_of_eq base
  | move edge _ ih =>
    obtain ⟨left, _, retained, charge⟩ := step_keeps_pack_or_pays limit pack edge
    exact Nat.le_trans charge (Nat.add_le_add_right (ih retained (limit_step limit edge)) 1)

def ringPackValue (s : State) (rings : List ClosedRing) : Nat :=
  dragonGroups s + outsideRunBound s rings + rings.length

/-- The successor bound only needs to dominate the packs retained from the source. -/
theorem ringPack_consistent_of_dominates_sublist {s t : State} {action : Action}
    {before : List ClosedRing}
    (valid : ValidState s) (cert : RingPack s before) (edge : step s action = some t)
    (bound : Nat) (dominates : ∀ rings, rings.Sublist before → RingPack t rings →
      ringPackValue t rings ≤ bound) :
    ringPackValue s before ≤ bound + 1 := by
  obtain ⟨after, sub, retained, paid⟩ := step_keeps_pack_or_pays valid.2.2.1 cert edge
  exact Nat.le_trans paid (Nat.add_le_add_right (dominates after sub retained) 1)

theorem ringPack_consistent_of_dominates {s t : State} {action : Action} {before : List ClosedRing}
    (valid : ValidState s) (cert : RingPack s before) (edge : step s action = some t)
    (bound : Nat) (dominates : ∀ rings, RingPack t rings → ringPackValue t rings ≤ bound) :
    ringPackValue s before ≤ bound + 1 :=
  ringPack_consistent_of_dominates_sublist valid cert edge bound (fun rings _ => dominates rings)

private def columnCovers (i : Col) : List Card → List Cover
  | a :: b :: rest => ⟨i, a, b⟩ :: columnCovers i (b :: rest)
  | _ => []

private theorem columnCovers_adjacent (i : Col) (cards : List Card) (e : Cover)
    (mem : e ∈ columnCovers i cards) :
    e.column = i ∧ ∃ above below, cards = above ++ e.upper :: e.lower :: below := by
  induction cards with
  | nil => simp [columnCovers] at mem
  | cons a rest ih =>
    cases rest with
    | nil => simp [columnCovers] at mem
    | cons b tail =>
      rcases List.mem_cons.mp mem with first | later
      · subst e
        exact ⟨rfl, [], tail, rfl⟩
      · obtain ⟨eq, above, below, shape⟩ := ih later
        exact ⟨eq, a :: above, below, congrArg (List.cons a) shape⟩

private def coversOn (s : State) : List Cover :=
  (List.finRange 8).flatMap (fun i => columnCovers i (s.cols i))

private theorem coversOn_present {s : State} {e : Cover} (mem : e ∈ coversOn s) : e.present s := by
  obtain ⟨i, _, placed⟩ := List.mem_flatMap.mp mem
  obtain ⟨eq, above, below, shape⟩ := columnCovers_adjacent i (s.cols i) e placed
  exact ⟨above, below, eq.symm ▸ shape⟩

private theorem present_mem_coversOn {s : State} {e : Cover} (present : e.present s) :
    e ∈ coversOn s := by
  obtain ⟨above, below, shape⟩ := present
  apply List.mem_flatMap_of_mem (List.mem_finRange e.column)
  rw [shape]
  clear shape
  rcases e with ⟨i, a, b⟩
  induction above with
  | nil => exact List.mem_cons_self
  | cons head rest ih =>
    cases rest with
    | nil => exact List.mem_cons_of_mem _ ih
    | cons next more => exact List.mem_cons_of_mem _ ih

private def lowCover (e : Cover) : Bool :=
  match e.upper, e.lower with
  | .num _ hi, .num _ lo => hi == 1 && lo == 0
  | _, _ => false

private def numericOver (d : Dragon) (e : Cover) : Bool :=
  match e.upper with
  | .num _ _ => e.lower == .dragon d
  | _ => false

private def dragonOver (d : Dragon) (e : Cover) : Bool :=
  match e.lower with
  | .num _ _ => e.upper == .dragon d
  | _ => false

private def dragonOverDragon (e : Cover) : Bool :=
  match e.upper, e.lower with
  | .dragon _, .dragon _ => true
  | _, _ => false

private def pairLists (as bs : List Cover) : List (List Cover) :=
  as.flatMap fun a => bs.map fun b => [a, b]

private def tripleLists (xs : List Cover) : List (List Cover) :=
  xs.flatMap fun a => xs.flatMap fun b => xs.map fun c => [a, b, c]

private def pairsAndTriples (xs : List Cover) : List (List Cover) :=
  pairLists xs xs ++ tripleLists xs

private def candidatesForRings (all : List Cover) : List (List Cover) :=
  pairsAndTriples (all.filter lowCover) ++ pairsAndTriples (all.filter dragonOverDragon) ++
    [Dragon.bai, .fa, .zh].flatMap fun d =>
      pairLists (all.filter (numericOver d)) (all.filter (dragonOver d))

private theorem from_pairLists {as bs xs : List Cover} (h : xs ∈ pairLists as bs) {e : Cover}
    (mem : e ∈ xs) : e ∈ as ∨ e ∈ bs := by
  obtain ⟨a, ha, right⟩ := List.mem_flatMap.mp h
  obtain ⟨b, hb, rfl⟩ := List.mem_map.mp right
  simp at mem
  rcases mem with rfl | rfl
  · exact .inl ha
  · exact .inr hb

private theorem from_pairsAndTriples {pool xs : List Cover} (h : xs ∈ pairsAndTriples pool)
    {e : Cover} (mem : e ∈ xs) : e ∈ pool := by
  rcases List.mem_append.mp h with pair | triple
  · exact (from_pairLists pair mem).elim id id
  · obtain ⟨a, ha, rest⟩ := List.mem_flatMap.mp triple
    obtain ⟨b, hb, rest⟩ := List.mem_flatMap.mp rest
    obtain ⟨c, hc, rfl⟩ := List.mem_map.mp rest
    simp at mem
    rcases mem with rfl | rfl | rfl <;> assumption

private theorem ring_candidate_covers {all xs : List Cover} (h : xs ∈ candidatesForRings all)
    {e : Cover} (mem : e ∈ xs) : e ∈ all := by
  have from_filter : ∀ (p : Cover → Bool), e ∈ all.filter p → e ∈ all :=
    fun _ placed => (List.mem_filter.mp placed).1
  simp only [candidatesForRings, List.mem_append] at h
  rcases h with (low | dragons) | mixed
  · exact from_filter _ (from_pairsAndTriples low mem)
  · exact from_filter _ (from_pairsAndTriples dragons mem)
  · obtain ⟨d, _, pairs⟩ := List.mem_flatMap.mp mixed
    rcases from_pairLists pairs mem with left | right
    · exact from_filter _ left
    · exact from_filter _ right

private theorem candidates_transport {as bs xs : List Cover} (mem : xs ∈ candidatesForRings as)
    (kept : ∀ e ∈ xs, e ∈ bs) : xs ∈ candidatesForRings bs := by
  have filter_kept : ∀ {e : Cover} {test : Cover → Bool},
      e ∈ xs → e ∈ as.filter test → e ∈ bs.filter test :=
    fun here old => List.mem_filter.mpr ⟨kept _ here, (List.mem_filter.mp old).2⟩
  have pair_kept : ∀ {p q : Cover → Bool}, xs ∈ pairLists (as.filter p) (as.filter q) →
      xs ∈ pairLists (bs.filter p) (bs.filter q) := by
    intro p q h
    obtain ⟨a, ha, tail⟩ := List.mem_flatMap.mp h
    obtain ⟨b, hb, rfl⟩ := List.mem_map.mp tail
    exact List.mem_flatMap.mpr ⟨a, filter_kept (by simp) ha,
      List.mem_map.mpr ⟨b, filter_kept (by simp) hb, rfl⟩⟩
  have same_pool_kept : ∀ {test : Cover → Bool}, xs ∈ pairsAndTriples (as.filter test) →
      xs ∈ pairsAndTriples (bs.filter test) := by
    intro test h
    apply List.mem_append.mpr
    rcases List.mem_append.mp h with two | three
    · exact .inl (pair_kept two)
    · obtain ⟨a, ha, tail⟩ := List.mem_flatMap.mp three
      obtain ⟨b, hb, tail⟩ := List.mem_flatMap.mp tail
      obtain ⟨c, hc, rfl⟩ := List.mem_map.mp tail
      exact .inr (List.mem_flatMap.mpr ⟨a, filter_kept (by simp) ha,
        List.mem_flatMap.mpr ⟨b, filter_kept (by simp) hb,
          List.mem_map.mpr ⟨c, filter_kept (by simp) hc, rfl⟩⟩⟩)
  simp only [candidatesForRings, List.mem_append] at mem ⊢
  rcases mem with (low | dragons) | mixed
  · exact .inl (.inl (same_pool_kept low))
  · exact .inl (.inr (same_pool_kept dragons))
  · obtain ⟨d, hd, pairs⟩ := List.mem_flatMap.mp mixed
    exact .inr (List.mem_flatMap.mpr ⟨d, hd, pair_kept pairs⟩)

private def blocksReadyCheck (upper lower : Card) : Bool :=
  match upper, lower with
  | .num x a, .num y b =>
    decide (x = y ∧ points b < points a) || decide (max 2 (points b) < points a)
  | .dragon d, .dragon e => d == e
  | _, _ => false

private theorem blocksReadyCheck_iff (a b : Card) :
    blocksReadyCheck a b = true ↔ Cover.blocksReady a b := by
  cases a <;> cases b <;> simp [blocksReadyCheck, Cover.blocksReady]

private def checkedRing (covers : List Cover) : Option ClosedRing :=
  if empty : covers = [] then none
  else if ¬ (covers.map Cover.column).Nodup then none
  else if checked : covers.all (fun e => covers.any (fun f => blocksReadyCheck e.upper f.lower)) then
    some ⟨covers, empty, fun e mem => by
      obtain ⟨f, hf, blocked⟩ := List.any_eq_true.mp (List.all_eq_true.mp checked e mem)
      exact ⟨f, hf, (blocksReadyCheck_iff _ _).mp blocked⟩⟩
  else none

private theorem checkedRing_covers {xs : List Cover} {ring : ClosedRing}
    (checked : checkedRing xs = some ring) : ring.covers = xs := by
  unfold checkedRing at checked
  split at checked
  · contradiction
  · split at checked
    · contradiction
    · split at checked
      · cases checked
        rfl
      · contradiction

private def uniqueRings : List ClosedRing → List ClosedRing
  | [] => []
  | ring :: rest =>
    let seen := uniqueRings rest
    if ring ∈ seen then seen else ring :: seen

private theorem mem_uniqueRings {ring : ClosedRing} {rings : List ClosedRing} :
    ring ∈ uniqueRings rings ↔ ring ∈ rings := by
  induction rings generalizing ring with
  | nil => rfl
  | cons head tail ih =>
    simp only [uniqueRings]
    split
    · rename_i present
      rw [ih, List.mem_cons]
      exact ⟨Or.inr, fun h => h.elim (fun eq => eq ▸ ih.mp present) id⟩
    · simp only [List.mem_cons, ih]

private theorem uniqueRings_nodup (rings : List ClosedRing) : (uniqueRings rings).Nodup := by
  induction rings with
  | nil => exact List.nodup_nil
  | cons head tail ih =>
    simp only [uniqueRings]
    split
    · exact ih
    · exact List.nodup_cons.mpr ⟨by assumption, ih⟩

/-- All certified adjacent-cover candidates, including those on a column with a
    charged run. The pack score accounts for the runs outside the selected columns. -/
def allStaticRings (s : State) : List ClosedRing :=
  uniqueRings ((candidatesForRings (coversOn s)).filterMap checkedRing)

theorem allStaticRings_present {s : State} {ring : ClosedRing} (mem : ring ∈ allStaticRings s) :
    ring.present s := by
  obtain ⟨xs, candidate, checked⟩ := List.mem_filterMap.mp (mem_uniqueRings.mp mem)
  intro e he
  rw [checkedRing_covers checked] at he
  exact coversOn_present (ring_candidate_covers candidate he)

theorem retained_mem_candidates {s t : State} {ring : ClosedRing}
    (mem : ring ∈ allStaticRings s) (kept : ring.present t) : ring ∈ allStaticRings t := by
  obtain ⟨xs, candidate, checked⟩ := List.mem_filterMap.mp (mem_uniqueRings.mp mem)
  apply mem_uniqueRings.mpr
  refine List.mem_filterMap.mpr ⟨xs, candidates_transport candidate ?_, checked⟩
  intro e he
  rw [← checkedRing_covers checked] at he
  exact present_mem_coversOn (kept e he)

private def ringsDisjoint (a b : ClosedRing) : Bool :=
  a.covers.all (fun e => avoidsSource (.col e.column) b)

private theorem ring_disjoint_check {a b : ClosedRing} (h : ringsDisjoint a b = true) :
    ∀ i, a.uses i → ¬ b.uses i := by
  rintro i ⟨e, mem, rfl⟩
  exact (avoidsSource_col e.column b).mp (List.all_eq_true.mp h e mem)

private theorem ring_disjoint_complete {a b : ClosedRing} (h : ∀ i, a.uses i → ¬ b.uses i) :
    ringsDisjoint a b = true :=
  List.all_eq_true.mpr (fun e he => (avoidsSource_col e.column b).mpr (h _ ⟨e, he, rfl⟩))

/-- Generate only the pairwise column-disjoint sublists. -/
private def packChoices : List ClosedRing → List (List ClosedRing)
  | [] => [[]]
  | head :: tail =>
    let rest := packChoices tail
    rest ++ (rest.filter (fun rings => rings.all (ringsDisjoint head))).map (head :: ·)

private theorem packChoices_spec {candidates rings : List ClosedRing} :
    rings ∈ packChoices candidates ↔ rings.Sublist candidates ∧
      rings.Pairwise (fun a b => ∀ i, a.uses i → ¬ b.uses i) := by
  induction candidates generalizing rings with
  | nil => cases rings <;> simp [packChoices]
  | cons head tail ih =>
    simp only [packChoices, List.mem_append, List.mem_map, List.mem_filter]
    constructor
    · rintro (skip | ⟨remaining, ⟨mem, free⟩, rfl⟩)
      · have spec := ih.mp skip
        exact ⟨spec.1.cons head, spec.2⟩
      · have spec := ih.mp mem
        exact ⟨spec.1.cons_cons head, List.pairwise_cons.mpr
          ⟨fun r hr => ring_disjoint_check (List.all_eq_true.mp free r hr), spec.2⟩⟩
    · rintro ⟨sub, pairwise⟩
      cases sub with
      | cons _ inside => exact .inl (ih.mpr ⟨inside, pairwise⟩)
      | cons_cons _ inside =>
        obtain ⟨free, rest⟩ := List.pairwise_cons.mp pairwise
        exact .inr ⟨_, ⟨ih.mpr ⟨inside, rest⟩,
          List.all_eq_true.mpr (fun r hr => ring_disjoint_complete (free r hr))⟩, rfl⟩

private def highestPack (score : List ClosedRing → Nat) : List (List ClosedRing) → List ClosedRing
  | [] => []
  | head :: tail =>
    let best := highestPack score tail
    if score best ≤ score head then head else best

private theorem highestPack_mem {score : List ClosedRing → Nat} {packs : List (List ClosedRing)}
    (empty : [] ∈ packs) : highestPack score packs ∈ packs := by
  have selected : highestPack score packs = [] ∨ highestPack score packs ∈ packs := by
    clear empty
    induction packs with
    | nil => exact .inl rfl
    | cons head tail ih =>
      simp only [highestPack]
      split
      · exact .inr List.mem_cons_self
      · exact ih.imp id (List.mem_cons_of_mem head)
  exact selected.elim (fun eq => eq ▸ empty) id

private theorem highestPack_dominates {score : List ClosedRing → Nat} {packs : List (List ClosedRing)}
    {rings : List ClosedRing} (mem : rings ∈ packs) :
    score rings ≤ score (highestPack score packs) := by
  induction packs with
  | nil => simp at mem
  | cons head tail ih =>
    simp only [highestPack]
    rcases List.mem_cons.mp mem with rfl | within
    · split <;> omega
    · have below := ih within
      split <;> omega

private theorem ringPack_nodup {s : State} {rings : List ClosedRing} (pack : RingPack s rings) :
    rings.Nodup := by
  apply pack.2.imp
  intro a b apart eq
  subst b
  obtain ⟨e, mem⟩ := List.exists_mem_of_ne_nil a.covers a.nonempty
  have used : a.uses e.column := ⟨e, mem, rfl⟩
  exact apart e.column used used

private theorem ringPackValue_perm {s : State} {a b : List ClosedRing} (order : a.Perm b) :
    ringPackValue s a = ringPackValue s b := by
  have same (i : Col) : reservedColumn a i = reservedColumn b i := by
    apply Bool.eq_iff_iff.mpr
    simp only [reservedColumn, List.any_eq_true, order.mem_iff]
  simp only [ringPackValue, outsideRunBound, order.length_eq, same]

def maxRingPack (s : State) : List ClosedRing :=
  highestPack (ringPackValue s) (packChoices (allStaticRings s))

def maxRingPackBound (s : State) : Nat := ringPackValue s (maxRingPack s)

private theorem maxRingPack_spec (s : State) :
    (maxRingPack s).Sublist (allStaticRings s) ∧ RingPack s (maxRingPack s) := by
  have empty : [] ∈ packChoices (allStaticRings s) := packChoices_spec.mpr (by simp)
  obtain ⟨sub, pairwise⟩ := packChoices_spec.mp (highestPack_mem (score := ringPackValue s) empty)
  exact ⟨sub, fun _ mem => allStaticRings_present (sub.subset mem), pairwise⟩

theorem maxRingPackBound_dominates {s : State} {rings : List ClosedRing} (pack : RingPack s rings)
    (candidates : ∀ r ∈ rings, r ∈ allStaticRings s) : ringPackValue s rings ≤ maxRingPackBound s := by
  let ordered := (allStaticRings s).filter (fun r => decide (r ∈ rings))
  have sub : ordered.Sublist (allStaticRings s) := List.filter_sublist
  have order : rings.Perm ordered := by
    apply (List.perm_ext_iff_of_nodup (ringPack_nodup pack) (sub.nodup (uniqueRings_nodup _))).mpr
    intro r
    simp only [ordered, List.mem_filter, decide_eq_true_eq]
    exact ⟨fun mem => ⟨candidates r mem, mem⟩, And.right⟩
  have apart := pack.2.perm order (fun h i right left => h i left right)
  rw [ringPackValue_perm order]
  exact highestPack_dominates (packChoices_spec.mpr ⟨sub, apart⟩)

theorem maxRingPackBound_consistent {s t : State} {a : Action} (valid : ValidState s)
    (edge : step s a = some t) : maxRingPackBound s ≤ maxRingPackBound t + 1 := by
  obtain ⟨sub, cert⟩ := maxRingPack_spec s
  apply ringPack_consistent_of_dominates_sublist valid cert edge
  intro after retained pack
  exact maxRingPackBound_dominates pack (fun r mem =>
    retained_mem_candidates (sub.subset (retained.subset mem)) (pack.1 r mem))

theorem maxRingPackBound_admissible {s : State} {n : Nat} (valid : ValidState s)
    (win : WinsIn s n) : maxRingPackBound s ≤ n :=
  static_ring_pack_admissible valid (maxRingPack_spec s).2 win

private def unchargedColumns (flags : Vector Bool 8) (ring : ClosedRing) : Bool :=
  ring.covers.all (fun e => flags[e.column.val])

private def unchargedRings (s : State) : List ClosedRing :=
  (allStaticRings s).filter (unchargedColumns (unmarkedFlags s))

def staticRings (s : State) : List ClosedRing :=
  highestPack List.length (packChoices (unchargedRings s))

private theorem staticRings_spec (s : State) : (staticRings s).Sublist (unchargedRings s) ∧
    (staticRings s).Pairwise (fun a b => ∀ i, a.uses i → ¬ b.uses i) :=
  packChoices_spec.mp (highestPack_mem (packChoices_spec.mpr (by simp)))

theorem staticRings_pack (s : State) : RingPack s (staticRings s) := by
  obtain ⟨sub, disjoint⟩ := staticRings_spec s
  exact ⟨fun _ mem => allStaticRings_present (List.mem_filter.mp (sub.subset mem)).1, disjoint⟩

private theorem staticRings_outside_full (s : State) :
    outsideRunBound s (staticRings s) = sumAt (List.finRange 8) (colBound s) := by
  unfold outsideRunBound sumAt
  congr 1
  apply List.map_congr_left
  intro i _
  split
  · rename_i used
    obtain ⟨ring, mem, positive⟩ := List.any_eq_true.mp used
    have uses : ring.uses i := Classical.byContradiction (fun hn => by
      simp [(avoidsSource_col i ring).mpr hn] at positive)
    obtain ⟨e, he, eq⟩ := uses
    have unmarked := (List.mem_filter.mp ((staticRings_spec s).1.subset mem)).2
    have flag := List.all_eq_true.mp unmarked e he
    rw [unmarkedFlags_eq] at flag
    have value := beq_iff_eq.mp flag
    rw [← eq]
    exact value.symm
  · rfl

/-- One step for each selected ring. The selected columns are disjoint
    from one another and from every charged run. -/
def extraDeadlockBound (s : State) : Nat :=
  (staticRings s).length

def fastLowerBound_plus (s : State) : Nat :=
  if s.cards = [] then 0 else max 1 (scannedBaseLowerBound s + extraDeadlockBound s)

theorem fastLowerBound_plus_admissible {s : State} {n : Nat}
    (valid : ValidState s) (win : WinsIn s n) : fastLowerBound_plus s ≤ n := by
  have ordinary := fastLowerBound_admissible valid win
  have static := static_ring_pack_admissible valid (staticRings_pack s) win
  rw [staticRings_outside_full] at static
  change baseLowerBound s + (staticRings s).length ≤ n at static
  by_cases empty : s.cards = []
  · simp [fastLowerBound_plus, empty]
  · simp only [fastLowerBound_plus, fastLowerBound, scannedBaseLowerBound_eq, extraDeadlockBound,
      ite_eq_right empty] at ordinary ⊢
    omega
end StaticDeadlocks
section BoundedLookahead

def keepsBase (s : State) (action : Action) : Bool :=
  match applyAction s action with
  | none => true
  | some raw => decide (baseLowerBound s ≤ baseLowerBound raw)

/-- One certified extra move if no legal manual action can pay an existing
    obligation. Only the raw action must be evaluated: normalization preserves
    the base count. This test does not add separate charges for multiple rings. -/
def extraLookaheadBound (s : State) : Nat :=
  if (candidateActions s).all (keepsBase s) then 1 else 0

def fastLowerBound_lookahead (s : State) : Nat :=
  if s.cards = [] then 0 else max 1 (baseLowerBound s + extraLookaheadBound s)

theorem fastLowerBound_le_lookahead (s : State) : fastLowerBound s ≤ fastLowerBound_lookahead s := by
  by_cases empty : s.cards = []
  · simp [fastLowerBound, fastLowerBound_lookahead, empty]
  · simp only [fastLowerBound, fastLowerBound_lookahead, ite_eq_right empty]
    omega

private theorem plus_base_of_action {s raw : State} {a : Action}
    (limit : DragonLimit s) (success : applyAction s a = some raw) :
    baseLowerBound s + extraLookaheadBound s ≤ baseLowerBound raw + 1 := by
  unfold extraLookaheadBound
  split
  · rename_i check
    have head := List.all_eq_true.mp check a (successful_action_is_candidate success)
    have bound : baseLowerBound s ≤ baseLowerBound raw := by
      simpa [keepsBase, success] using head
    omega
  · have bound := raw_bound_of_limit limit success
    omega

private theorem lookahead_of_limit {s t : State} {a : Action}
    (limit : DragonLimit s) (success : step s a = some t) :
    fastLowerBound_lookahead s ≤ fastLowerBound_lookahead t + 1 := by
  cases found : applyAction s a with
  | none => simp [step, found] at success
  | some raw =>
    have exact_state : autoReduce raw = t := by simpa [step, found] using success
    have bound := plus_base_of_action limit found
    rw [← autoReduce_keeps_base_bound raw, exact_state] at bound
    by_cases start_empty : s.cards = []
    · simp [fastLowerBound_lookahead, start_empty]
    · by_cases end_empty : t.cards = []
      · have zero := baseLowerBound_goal_zero end_empty
        simp only [fastLowerBound_lookahead, ite_eq_right start_empty, end_empty, ↓reduceIte]
        omega
      · simp only [fastLowerBound_lookahead, ite_eq_right start_empty, ite_eq_right end_empty]
        omega

theorem fastLowerBound_lookahead_consistent {s t : State} {a : Action}
    (valid : ValidState s) (success : step s a = some t) :
    fastLowerBound_lookahead s ≤ fastLowerBound_lookahead t + 1 :=
  lookahead_of_limit valid.2.2.1 success

theorem fastLowerBound_lookahead_admissible {s : State} {n : Nat}
    (valid : ValidState s) (win : WinsIn s n) : fastLowerBound_lookahead s ≤ n := by
  have limit : DragonLimit s := valid.2.2.1
  clear valid
  induction win with
  | @done board goal => simp [fastLowerBound_lookahead, show board.cards = [] from goal]
  | move edge _ ih =>
    exact Nat.le_trans (lookahead_of_limit limit edge) (Nat.add_le_add_right (ih (limit_step limit edge)) 1)
end BoundedLookahead

def fastLowerBound_with_fallback (s : State) : Nat :=
  max (maxRingPackBound s) (fastLowerBound_lookahead s)

theorem fastLowerBound_with_fallback_consistent {s t : State} {a : Action}
    (valid : ValidState s) (edge : step s a = some t) :
    fastLowerBound_with_fallback s ≤ fastLowerBound_with_fallback t + 1 := by
  apply Nat.max_le.mpr
  exact ⟨Nat.le_trans (maxRingPackBound_consistent valid edge)
      (Nat.add_le_add_right (Nat.le_max_left ..) 1),
    Nat.le_trans (fastLowerBound_lookahead_consistent valid edge)
      (Nat.add_le_add_right (Nat.le_max_right ..) 1)⟩

theorem fastLowerBound_with_fallback_admissible {s : State} {n : Nat}
    (valid : ValidState s) (win : WinsIn s n) : fastLowerBound_with_fallback s ≤ n :=
  Nat.max_le.mpr ⟨maxRingPackBound_admissible valid win, fastLowerBound_lookahead_admissible valid win⟩

end Shenzhen
