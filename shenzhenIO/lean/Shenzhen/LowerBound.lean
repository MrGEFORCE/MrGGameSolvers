import Shenzhen.AutoReduce

namespace Shenzhen

def fastLowerBound (s : State) : Nat :=
  if s.cards = [] then 0 else max 1 (baseLowerBound s)

theorem fastLowerBound_goal_zero {s : State} (goal : isGoal s) : fastLowerBound s = 0 := by
  simp [isGoal] at goal
  simp [fastLowerBound, goal]

theorem baseLowerBound_goal_zero {s : State} (goal : isGoal s) : baseLowerBound s = 0 := by
  have col_empty : ∀ i, s.cols i = [] := by
    intro i
    cases eq : s.cols i with
    | nil => rfl
    | cons card rest =>
      have head : s.top (.col i) = some card := by simp [State.top, State.at, eq]
      have mem := top_mem_cards head
      simp [isGoal] at goal
      simp [goal] at mem
  simp [isGoal] at goal
  simp [baseLowerBound, dragonGroups, goal, col_empty, forcedRuns] <;> decide

/-- To prove consistency it is enough to bound the raw manual action.
    Automatic reductions keep both ingredients of the bound. -/
theorem fastLowerBound_step_of_raw {s next : State} {action : Action}
    (success : step s action = some next)
    (manual : ∀ raw, applyAction s action = some raw → baseLowerBound s ≤ baseLowerBound raw + 1) :
    fastLowerBound s ≤ fastLowerBound next + 1 := by
  cases raw : applyAction s action with
  | none => simp [step, raw] at success
  | some state =>
    have eq : autoReduce state = next := by simpa [step, raw] using success
    have raw_le := manual state raw
    rw [← autoReduce_keeps_base_bound state, eq] at raw_le
    by_cases first : isGoal s
    · rw [fastLowerBound_goal_zero first]
      exact Nat.zero_le _
    · change s.cards ≠ [] at first
      by_cases last : isGoal next
      · have zero := baseLowerBound_goal_zero last
        rw [fastLowerBound_goal_zero last]
        simp only [fastLowerBound, ite_eq_right first]
        omega
      · change next.cards ≠ [] at last
        simp only [fastLowerBound, ite_eq_right first, ite_eq_right last]
        omega

section ManualBound

def sumAt (xs : List α) (f : α → Nat) : Nat := (xs.map f).sum

theorem sumAt_mono {xs : List α} {f g : α → Nat}
    (le : ∀ x ∈ xs, f x ≤ g x) : sumAt xs f ≤ sumAt xs g := by
  induction xs with
  | nil => exact Nat.le_refl _
  | cons x xs ih =>
    exact Nat.add_le_add (le x (List.mem_cons_self)) (ih (fun y hy => le y (List.mem_cons_of_mem x hy)))

theorem sumAt_split [BEq α] [LawfulBEq α] {xs : List α} {p : α}
    (mem : p ∈ xs) (f : α → Nat) : sumAt xs f = f p + sumAt (xs.erase p) f :=
  ((List.perm_cons_erase mem).map f).sum_nat

theorem sumAt_le_one {xs : List α} [BEq α] [LawfulBEq α] (unique : xs.Nodup)
    {f g : α → Nat} {p : α} (mem : p ∈ xs)
    (here : f p ≤ g p + 1) (elsewhere : ∀ q, q ≠ p → f q ≤ g q) :
    sumAt xs f ≤ sumAt xs g + 1 := by
  rw [sumAt_split mem f, sumAt_split mem g]
  have rest := sumAt_mono (xs := xs.erase p) (f := f) (g := g) (by
    intro q hq
    apply elsewhere
    intro eq
    subst q
    exact (List.Nodup.not_mem_erase unique) hq)
  omega

def colBound (s : State) (i : Col) : Nat :=
  (forcedRuns (if s.live then 2 else 0) (s.cols i)).2

theorem base_eq (s : State) :
    baseLowerBound s = dragonGroups s + sumAt (List.finRange 8) (colBound s) := rfl

private theorem count_eq_sum (s : State) (card : Card) :
    s.cards.count card = sumAt places (fun p => (s.at p).count card) := by
  simp [State.cards, sumAt, List.count_flatMap, Function.comp_def]

theorem count_conserved_by_transfer {s t : State} {src dst : Place} (different : src ≠ dst)
    (moving : List Card) (remain : List Card)
    (splitSrc : s.at src = moving ++ remain) (leave : t.at src = remain)
    (arrive : t.at dst = moving ++ s.at dst)
    (other : ∀ p, p ≠ src → p ≠ dst → t.at p = s.at p) (card : Card) :
    t.cards.count card = s.cards.count card := by
  have unique : places.Nodup := by decide
  have dst_mem : dst ∈ places.erase src := (List.mem_erase_of_ne different.symm).mpr (mem_places dst)
  rw [count_eq_sum, count_eq_sum, sumAt_split (mem_places src), sumAt_split (mem_places src),
    sumAt_split dst_mem, sumAt_split dst_mem]
  have rest : sumAt ((places.erase src).erase dst) (fun p => (t.at p).count card) =
      sumAt ((places.erase src).erase dst) (fun p => (s.at p).count card) := by
    unfold sumAt
    congr 1
    apply List.map_congr_left
    intro p h
    have hsrc : p ≠ src := by
      intro eq
      subst p
      exact unique.not_mem_erase (List.mem_of_mem_erase h)
    have hdst : p ≠ dst := by
      intro eq
      subst p
      exact (unique.erase src).not_mem_erase h
    rw [other p hsrc hdst]
  simp only [leave, arrive, splitSrc, List.count_append, rest]
  omega

theorem groups_eq_of_count_eq {s t : State}
    (counts : ∀ d, t.cards.count (.dragon d) = s.cards.count (.dragon d)) :
    dragonGroups t = dragonGroups s := by
  unfold dragonGroups
  apply List.countP_congr
  intro d _
  simp only [List.contains_iff_mem, ← List.count_pos_iff, counts d]

theorem forcedRuns_append_mono (floor : Nat) (moving cards : List Card) :
    (forcedRuns floor cards).2 ≤ (forcedRuns floor (moving ++ cards)).2 := by
  induction moving with
  | nil => exact Nat.le_refl _
  | cons c tail ih => exact Nat.le_trans ih (forcedRuns_prepend_non_decreasing _ _ _)

private theorem bound_of_transfer {s t : State} (live : t.live = s.live) {src dst : Place}
    (different : src ≠ dst) (moving remain : List Card) (run : isRun moving = true)
    (splitSrc : s.at src = moving ++ remain) (leave : t.at src = remain)
    (arrive : t.at dst = moving ++ s.at dst)
    (other : ∀ p, p ≠ src → p ≠ dst → t.at p = s.at p) :
    baseLowerBound s ≤ baseLowerBound t + 1 := by
  have groups := groups_eq_of_count_eq (fun d =>
    count_conserved_by_transfer different moving remain splitSrc leave arrive other (.dragon d))
  have equal_or_add : ∀ i, Place.col i ≠ src → colBound s i ≤ colBound t i := by
    intro i neq
    unfold colBound
    rw [live]
    by_cases eq : Place.col i = dst
    · have move_in := show t.cols i = moving ++ s.cols i from by
        simpa only [← eq, State.at] using arrive
      rw [move_in]
      exact forcedRuns_append_mono _ _ _
    · have same := other (.col i) neq eq
      change t.cols i = s.cols i at same
      rw [same]
      exact Nat.le_refl _
  simp only [base_eq, groups]
  cases src with
  | free j =>
    have le := sumAt_mono (xs := List.finRange 8) (fun i _ => equal_or_add i (by simp))
    omega
  | col i =>
    have at_src : colBound s i ≤ colBound t i + 1 := by
      unfold colBound
      rw [live]
      change s.cols i = moving ++ remain at splitSrc
      change t.cols i = remain at leave
      rw [splitSrc, leave]
      exact forcedRuns_remove_run _ _ _ run
    have le := sumAt_le_one (List.nodup_finRange 8) (List.mem_finRange i) at_src
      (fun j neq => equal_or_add j (by simpa using neq))
    omega

theorem collected_at (s : State) (d : Dragon) (slot : Slot)
    (legal : collectionSlot s d slot = true) (p : Place) :
    (collectDragons s d slot).at p =
      if s.top p = some (.dragon d) then (s.at p).tail else s.at p := by
  cases p with
  | col i => simp [collectDragons, State.at]
  | free j =>
    by_cases eq : j = slot
    · subst j
      simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at legal
      rcases legal with h | h <;> simp [collectDragons, State.top, State.at, FreeCell.cards, h]
    · cases h : s.free j with
      | empty => simp [collectDragons, State.top, State.at, FreeCell.cards, eq, h]
      | locked => simp [collectDragons, State.top, State.at, FreeCell.cards, eq, h]
      | hold c => by_cases same : c = .dragon d <;>
          simp [collectDragons, State.top, State.at, FreeCell.cards, eq, h, same]

theorem collected_cards_sublist (s : State) (d : Dragon) (slot : Slot)
    (legal : collectionSlot s d slot = true) :
    List.Sublist (collectDragons s d slot).cards s.cards := by
  apply flatMap_sublist
  intro p
  rw [collected_at s d slot legal p]
  split
  · exact List.tail_sublist _
  · exact List.Sublist.refl _

private theorem countP_sumAt (xs : List α) (p : α → Bool) :
    xs.countP p = sumAt xs (fun x => if p x then 1 else 0) := by
  induction xs with
  | nil => rfl
  | cons x xs ih => simp [sumAt, List.countP_cons, ih, Nat.add_comm]

private theorem count_split_top (s : State) (p : Place) (c : Card) :
    (s.at p).count c = (if s.top p == some c then 1 else 0) + (s.at p).tail.count c := by
  cases h : s.at p <;> simp [State.top, h, List.count_cons, Nat.add_comm]

theorem exposedCount_le_count (s : State) (c : Card) : exposedCount s c ≤ s.cards.count c := by
  rw [exposedCount, countP_sumAt, count_eq_sum]
  apply sumAt_mono
  intro p _
  rw [count_split_top]
  exact Nat.le_add_right _ _

private theorem sumAt_add (xs : List α) (f g : α → Nat) :
    sumAt xs (fun x => f x + g x) = sumAt xs f + sumAt xs g := by
  induction xs with
  | nil => rfl
  | cons x xs ih =>
    change f x + g x + sumAt xs (fun x => f x + g x) =
      f x + sumAt xs f + (g x + sumAt xs g)
    rw [ih]
    omega

theorem buried_zero (s : State) (d : Dragon) (bound : s.cards.count (.dragon d) ≤ 4)
    (exposed : exposedCount s (.dragon d) = 4) (p : Place) :
    (s.at p).tail.count (.dragon d) = 0 := by
  rw [count_eq_sum] at bound
  have eq : sumAt places (fun q => (s.at q).count (.dragon d)) =
      exposedCount s (.dragon d) + sumAt places (fun q => (s.at q).tail.count (.dragon d)) := by
    unfold exposedCount
    rw [countP_sumAt, ← sumAt_add]
    unfold sumAt
    congr 1
    exact List.map_congr_left (fun q _ => count_split_top s q (.dragon d))
  rw [eq, exposed, sumAt_split (mem_places p)] at bound
  omega

theorem collected_keeps_other (s : State) (d other : Dragon) (slot : Slot)
    (ne : other ≠ d) (legal : collectionSlot s d slot = true) :
    Card.dragon other ∈ (collectDragons s d slot).cards ↔ Card.dragon other ∈ s.cards := by
  constructor
  · intro h
    exact (collected_cards_sublist s d slot legal).subset h
  · intro h
    obtain ⟨p, hp, present⟩ := List.mem_flatMap.mp h
    apply List.mem_flatMap_of_mem (f := (collectDragons s d slot).at) hp
    rw [collected_at s d slot legal p]
    split
    · rename_i top
      have eq := top_tail top
      rw [eq] at present
      rcases List.mem_cons.mp present with impossible | remains
      · exact False.elim (ne (Card.dragon.inj impossible))
      · exact remains
    · exact present

theorem collected_dragon_absent (s : State) (d : Dragon) (slot : Slot)
    (bound : s.cards.count (.dragon d) ≤ 4) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) :
    Card.dragon d ∉ (collectDragons s d slot).cards := by
  intro h
  obtain ⟨p, _, present⟩ := List.mem_flatMap.mp h
  have zero := buried_zero s d bound exposed p
  have absent : Card.dragon d ∉ (s.at p).tail := by
    intro mem
    have pos := List.count_pos_iff.mpr mem
    omega
  rw [collected_at s d slot legal p] at present
  by_cases top : s.top p = some (.dragon d)
  · exact absent (by simpa [top] using present)
  · have mem : Card.dragon d ∈ s.at p := by simpa [top] using present
    cases eq : s.at p with
    | nil => simp [eq] at mem
    | cons c rest =>
      rw [eq] at mem
      rcases List.mem_cons.mp mem with same | tail
      · exact top (by simp [State.top, eq, same])
      · exact absent (by simpa [eq] using tail)

theorem collect_drops_one_dragon_group (s : State) (d : Dragon) (slot : Slot)
    (bound : s.cards.count (.dragon d) ≤ 4) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) :
    dragonGroups (collectDragons s d slot) + 1 = dragonGroups s := by
  have before : Card.dragon d ∈ s.cards := by
    have nonzero : 0 < places.countP (fun p => s.top p == some (.dragon d)) := by
      change 0 < exposedCount s (.dragon d)
      rw [exposed]
      decide
    obtain ⟨p, _, top⟩ := List.countP_pos_iff.mp nonzero
    exact top_mem_cards (beq_iff_eq.mp top)
  have after := collected_dragon_absent s d slot bound exposed legal
  let dragons := [Dragon.bai, .fa, .zh]
  have member : d ∈ dragons := by cases d <;> decide
  have unique : dragons.Nodup := by decide
  change dragons.countP _ + 1 = dragons.countP _
  simp only [countP_sumAt]
  rw [sumAt_split member, sumAt_split member]
  have rest : sumAt (dragons.erase d) (fun x =>
      if (collectDragons s d slot).cards.contains (.dragon x) then 1 else 0) =
      sumAt (dragons.erase d) (fun x => if s.cards.contains (.dragon x) then 1 else 0) := by
    unfold sumAt
    congr 1
    apply List.map_congr_left
    intro x hx
    have ne : x ≠ d := by
      intro eq
      subst x
      exact unique.not_mem_erase hx
    simp [collected_keeps_other s d x slot ne legal]
  simp only [List.contains_iff_mem] at rest
  simp only [List.contains_iff_mem, before, after, ↓reduceIte, Nat.zero_add, rest]
  omega

private theorem collect_bound (s : State) (d : Dragon) (slot : Slot)
    (bound : s.cards.count (.dragon d) ≤ 4)
    (exposed : exposedCount s (.dragon d) = 4) (legal : collectionSlot s d slot = true) :
    baseLowerBound s ≤ baseLowerBound (collectDragons s d slot) + 1 := by
  have same : ∀ i, colBound (collectDragons s d slot) i = colBound s i := by
    intro i
    unfold colBound
    change (forcedRuns _ ((collectDragons s d slot).at (.col i))).2 = _
    rw [collected_at s d slot legal (.col i)]
    change (forcedRuns (if s.live then 2 else 0) _).2 = _
    by_cases h : s.top (.col i) = some (.dragon d)
    · simp only [h, ↓reduceIte]
      have eq := top_tail h
      have zero := buried_zero s d bound exposed (.col i)
      change s.cols i = Card.dragon d :: (s.cols i).tail at eq
      change (s.cols i).tail.count (.dragon d) = 0 at zero
      have no_dragon : marked (if s.live then 2 else 0) (.dragon d) (s.cols i).tail = false := by
        unfold marked
        apply Bool.eq_false_iff.mpr
        intro yes
        have positive := List.count_pos_iff.mpr (List.contains_iff_mem.mp yes)
        omega
      have kept := forcedRuns_unmarked_top _ _ _ no_dragon
      rw [← eq] at kept
      exact kept.symm
    · simp only [h, ↓reduceIte, State.at]
  simp only [base_eq, congrArg (sumAt (List.finRange 8)) (funext same)]
  have drop := collect_drops_one_dragon_group s d slot bound exposed legal
  omega

private theorem home_bound (s : State) (p : Place) (suit : Suit) (rank : Rank)
    (top : s.top p = some (.num suit rank)) : baseLowerBound s ≤ baseLowerBound (s.pop p) + 1 := by
  have groups : dragonGroups (s.pop p) = dragonGroups s := by
    unfold dragonGroups
    apply List.countP_congr
    intro d _
    simp only [List.contains_iff_mem]
    have other : s.top p ≠ some (.dragon d) := by simp [top]
    exact ⟨fun h => (pop_cards_sublist s p).subset h, mem_pop_of_other_card s p _ other⟩
  simp only [base_eq, groups]
  cases p with
  | col i =>
    have here : colBound s i ≤ colBound (s.pop (.col i)) i + 1 := by
      unfold colBound
      rw [pop_live]
      have remain : (s.pop (.col i)).cols i = (s.cols i).tail := pop_at_same s (.col i)
      rw [remain]
      have shape : s.cols i = Card.num suit rank :: (s.cols i).tail := top_tail top
      have loss := forcedRuns_remove_run (if s.live then 2 else 0)
        [.num suit rank] (s.cols i).tail rfl
      change (forcedRuns _ (Card.num suit rank :: (s.cols i).tail)).2 ≤ _ at loss
      rwa [← shape] at loss
    have le := sumAt_le_one (List.nodup_finRange 8) (List.mem_finRange i) here (by
      intro j ne
      have same : (s.pop (.col i)).cols j = s.cols j :=
        pop_at_other s (.col i) (.col j) (by simpa using ne)
      simp [colBound, same])
    omega
  | free j =>
    have le := sumAt_mono (xs := List.finRange 8) (f := colBound s) (g := colBound (s.pop (.free j))) (by
      intro i _
      have same : (s.pop (.free j)).cols i = s.cols i := pop_at_other s (.free j) (.col i) (by simp)
      simp [colBound, same])
    omega

def DragonLimit (s : State) : Prop := ∀ d, s.cards.count (.dragon d) ≤ 4

theorem raw_bound_of_limit {s t : State} {action : Action} (limit : DragonLimit s)
    (h : applyAction s action = some t) : baseLowerBound s ≤ baseLowerBound t + 1 := by
  cases applyAction_effect h with
  | home p suit rank top => exact home_bound _ p suit rank top
  | collect d slot exposed legal => exact collect_bound _ d slot (limit d) exposed legal
  | transfer live src dst different moving remain run splitSrc leave arrive other =>
    exact bound_of_transfer live different moving remain run splitSrc leave arrive other

theorem baseLowerBound_applyAction {s raw : State} {action : Action} (valid : ValidState s)
    (h : applyAction s action = some raw) : baseLowerBound s ≤ baseLowerBound raw + 1 :=
  raw_bound_of_limit valid.2.2.1 h

private theorem limit_raw {s t : State} {action : Action} (limit : DragonLimit s)
    (h : applyAction s action = some t) : DragonLimit t := by
  cases applyAction_effect h with
  | home p _ _ _ => exact fun d => Nat.le_trans ((pop_cards_sublist _ p).count_le _) (limit d)
  | collect d slot _ legal =>
    exact fun other => Nat.le_trans ((collected_cards_sublist _ d slot legal).count_le _) (limit other)
  | transfer _ _ _ different moving remain _ splitSrc leave arrive other =>
    intro d
    rw [count_conserved_by_transfer different moving remain splitSrc leave arrive other]
    exact limit d

private theorem limit_auto {s t : State} (path : AutoSteps s t) (limit : DragonLimit s) :
    DragonLimit t := by
  induction path with
  | refl => exact limit
  | step edge _ ih =>
    cases edge with
    | pop p _ => exact ih (fun d => Nat.le_trans ((pop_cards_sublist _ p).count_le _) (limit d))

theorem limit_step {s t : State} {action : Action} (limit : DragonLimit s)
    (h : step s action = some t) : DragonLimit t := by
  cases raw : applyAction s action with
  | none => simp [step, raw] at h
  | some next =>
    have eq : autoReduce next = t := by simpa [step, raw] using h
    rw [← eq]
    exact limit_auto (autoReduce_spec next).1 (limit_raw limit raw)

theorem fastLowerBound_step_consistent {s next : State} {action : Action} (valid : ValidState s)
    (h : step s action = some next) : fastLowerBound s ≤ fastLowerBound next + 1 :=
  fastLowerBound_step_of_raw h (fun _ => baseLowerBound_applyAction valid)

theorem fastLowerBound_admissible {s : State} {n : Nat} (valid : ValidState s) (win : WinsIn s n) :
    fastLowerBound s ≤ n := by
  have limit : DragonLimit s := valid.2.2.1
  clear valid
  induction win with
  | done goal =>
    rw [fastLowerBound_goal_zero goal]
    exact Nat.le_refl _
  | move edge _ ih =>
    exact Nat.le_trans (fastLowerBound_step_of_raw edge (fun _ => raw_bound_of_limit limit))
      (Nat.add_le_add_right (ih (limit_step limit edge)) 1)

end ManualBound
theorem step_count_le {s t : State} {a : Action} (edge : step s a = some t) (c : Card) :
    t.cards.count c ≤ s.cards.count c := by
  cases before : applyAction s a with
  | none => simp [step, before] at edge
  | some raw =>
    have outcome : autoReduce raw = t := by simpa [step, before] using edge
    have raw_bound : raw.cards.count c ≤ s.cards.count c := by
      cases applyAction_effect before with
      | home p _ _ _ => exact (pop_cards_sublist _ p).count_le c
      | collect d i _ legal => exact (collected_cards_sublist _ d i legal).count_le c
      | transfer _ _ _ diff moving rest _ splitSrc leave arrive other =>
        rw [count_conserved_by_transfer diff moving rest splitSrc leave arrive other c]
        exact Nat.le_refl _
    have auto_bound : ∀ {start finish : State}, AutoSteps start finish →
        finish.cards.count c ≤ start.cards.count c := by
      intro start finish trace
      induction trace with
      | refl => exact Nat.le_refl _
      | step act _ ih =>
        cases act with
        | pop p _ => exact Nat.le_trans ih ((pop_cards_sublist _ p).count_le c)
    rw [← outcome]
    exact Nat.le_trans (auto_bound (autoReduce_spec raw).1) raw_bound

theorem step_mem_subset {s t : State} {a : Action} (edge : step s a = some t)
    {c : Card} (present : c ∈ t.cards) : c ∈ s.cards :=
  List.count_pos_iff.mp (Nat.lt_of_lt_of_le (List.count_pos_iff.mpr present) (step_count_le edge c))
private structure ColumnScan where
  red : Nat := 10
  green : Nat := 10
  blue : Nat := 10
  bai : Bool := false
  fa : Bool := false
  zh : Bool := false
  runs : Bool × Nat := (false, 0)

private def ColumnScan.low (s : ColumnScan) : Suit → Nat
  | .r => s.red
  | .g => s.green
  | .b => s.blue

private def ColumnScan.seen (s : ColumnScan) : Dragon → Bool
  | .bai => s.bai
  | .fa => s.fa
  | .zh => s.zh

private def ColumnScan.insert (s : ColumnScan) : Card → ColumnScan
  | .num .r n => { s with red := min (points n) s.red }
  | .num .g n => { s with green := min (points n) s.green }
  | .num .b n => { s with blue := min (points n) s.blue }
  | .dragon .bai => { s with bai := true }
  | .dragon .fa => { s with fa := true }
  | .dragon .zh => { s with zh := true }
  | .flower => s

private def ColumnScan.blocked (scan : ColumnScan) (floor : Nat) : Card → Bool
  | .num suit rank =>
    decide (points rank > scan.low suit) ||
      decide (points rank > max floor (min (scan.low .r) (min (scan.low .g) (scan.low .b))))
  | .dragon d => scan.seen d
  | .flower => false

/-- Scan bottom to top, updating minima, dragon flags and runs once per card. -/
private def scanColumn (floor : Nat) : List Card → ColumnScan
  | [] => {}
  | c :: rest =>
    let previous := scanColumn floor rest
    { previous.insert c with
      runs := extendRuns (rest.head?.any (canStack c)) (previous.blocked floor c) previous.runs }

private theorem scanColumn_low (floor : Nat) (suit : Suit) (cards : List Card) :
    (scanColumn floor cards).low suit = lowestIn suit cards := by
  induction cards with
  | nil => cases suit <;> rfl
  | cons c rest ih =>
    cases c with
    | num other rank => cases suit <;> cases other <;>
        simp_all [scanColumn, ColumnScan.low, ColumnScan.insert, lowestIn]
    | dragon d => cases suit <;> cases d <;>
        simp_all [scanColumn, ColumnScan.low, ColumnScan.insert, lowestIn]
    | flower => cases suit <;> simp_all [scanColumn, ColumnScan.low, ColumnScan.insert, lowestIn]

private theorem scanColumn_seen (floor : Nat) (d : Dragon) (cards : List Card) :
    (scanColumn floor cards).seen d = cards.contains (.dragon d) := by
  induction cards with
  | nil => cases d <;> rfl
  | cons c rest ih =>
    cases c with
    | num suit rank => cases suit <;> cases d <;>
        simp_all [scanColumn, ColumnScan.seen, ColumnScan.insert]
    | dragon w => cases d <;> cases w <;>
        simp_all [scanColumn, ColumnScan.seen, ColumnScan.insert]
    | flower => cases d <;>
        simp_all [scanColumn, ColumnScan.seen, ColumnScan.insert]

private theorem scanColumn_runs (floor : Nat) (cards : List Card) :
    (scanColumn floor cards).runs = forcedRuns floor cards := by
  induction cards with
  | nil => rfl
  | cons c rest ih =>
    simp only [scanColumn, forcedRuns_cons_eq, ih]
    congr 1
    cases c <;> simp [ColumnScan.blocked, marked, scanColumn_low, scanColumn_seen]

def unmarkedFlags (s : State) : Vector Bool 8 :=
  Vector.ofFn fun i => (scanColumn (if s.live then 2 else 0) (s.cols i)).runs.2 == 0

theorem unmarkedFlags_eq (s : State) (i : Col) :
    (unmarkedFlags s)[i.val] = (colBound s i == 0) := by
  simp [unmarkedFlags, colBound, scanColumn_runs]

def scannedBaseLowerBound (s : State) : Nat :=
  dragonGroups s + sumAt (List.finRange 8) (fun i =>
    (scanColumn (if s.live then 2 else 0) (s.cols i)).runs.2)

theorem scannedBaseLowerBound_eq (s : State) : scannedBaseLowerBound s = baseLowerBound s := by
  simp only [scannedBaseLowerBound, scanColumn_runs, base_eq]
  rfl

end Shenzhen
