import Shenzhen.ZeroBufferNativeTop

namespace Shenzhen.ZeroBuffer.Native

private theorem tag_expose_fold (b : Scan) (cols : List Col) (bits : Masks) (s : Suit) (r : Rank) :
    tag (cols.foldl (fun current i => (b.top i).elim current (insert current)) bits) (.num s r) =
      (tag bits (.num s r) || (cols.filterMap b.top).contains (.num s r)) := by
  induction cols generalizing bits with
  | nil => simp
  | cons i rest ih =>
    simp only [List.foldl_cons, ih, List.filterMap_cons]
    cases h : b.top i with
    | none => simp
    | some c =>
      simp only [Option.elim_some, tag_insert, Bool.or_assoc]
      by_cases eq : c = .num s r <;> simp [eq, eq_comm]

private theorem expose_represents {b : Scan} {model : Barrier} (related : Represents b model) :
    Represents b.expose (addSupport model (exposedColumns model)) := by
  refine ⟨related.core, related.validCore, related.inBounds, related.remaining, ?_⟩
  intro suit rank
  have top (i : Col) : b.top i = (model.cols i).head? :=
    (top_refines (related.inBounds i)).trans (congrArg (fun s : State => (s.cols i).head?) related.core)
  simp only [Scan.expose, addSupport, tag_expose_fold, related.support, exposedColumns]
  have exposed : b.top = fun i => (model.cols i).head? := funext top
  rw [exposed]

private theorem held_refines {b : Scan} {model : Barrier} (related : Represents b model) (d : Dragon) :
    countHeld b d = (List.finRange 3).countP (fun j => decide (model.free j = .fixed (.dragon d))) := by
  unfold countHeld
  apply List.countP_congr
  intro j _
  have slot : b.cells j = (model.free j).core := congrArg (fun s : State => s.free j) related.core
  rw [slot]
  cases model.free j <;> simp [Cell.core]

private theorem exposed_refines {b : Scan} {model : Barrier} (related : Represents b model) (d : Dragon) :
    countExposed b d = exposedCount model.core (.dragon d) := by
  rw [← related.core]
  simp only [countExposed, exposedCount, places, List.countP_append, List.countP_map, Function.comp_def]
  congr 1
  · apply List.countP_congr
    intro i _
    rw [top_refines (related.inBounds i)]
    rfl
  · apply List.countP_congr
    intro j _
    cases slot : b.cells j <;> simp [State.top, State.at, Scan.core, FreeCell.cards, slot]

private theorem ready_refines {b : Scan} {model : Barrier} (related : Represents b model) :
    b.ready = readyCollection model := by
  funext d
  unfold Scan.ready readyCollection
  rw [exposed_refines related, held_refines related]
  congr 1
  apply Bool.eq_iff_iff.mpr
  simp [List.any_eq_true]

private theorem canOpen_refines {b : Scan} {model : Barrier} (related : Represents b model) (j : Slot) :
    b.canOpen j = canOpenSlot model j := by
  have slot : b.cells j = (model.free j).core := congrArg (fun s : State => s.free j) related.core
  unfold Scan.canOpen canOpenSlot
  rw [slot]
  cases h : model.free j with
  | locked | reserved => rfl
  | fixed c =>
    cases c with
    | dragon d => simp only [Cell.core, ready_refines related, held_refines related]
    | flower =>
      have bad := related.validCore.2.2.2 j
      exact False.elim (bad (by simp [Barrier.core, h, Cell.core]))
    | num s r =>
      have top : model.core.top (.free j) = some (.num s r) := by
        simp [Barrier.core, h, Cell.core, State.top, State.at, FreeCell.cards]
      change (home b.remaining (.num s r) || fits b.support (.num s r)) = _
      rw [home_refines (related.remaining s) (top_mem_cards top), fits_matches_check related]

private theorem reserved_at (model : Barrier) (ready : Dragon → Bool) (p : Place) :
    (reserveReady model ready).core.at p = model.core.at p ∨
      ∃ d, (reserveReady model ready).core.at p = [] ∧ model.core.at p = [.dragon d] := by
  cases p with
  | col i => exact .inl rfl
  | free j =>
    cases h : model.free j with
    | locked | reserved => left; simp [reserveReady, Barrier.core, State.at, h]
    | fixed c =>
      cases c with
      | num | flower => left; simp [reserveReady, Barrier.core, State.at, h]
      | dragon d =>
        cases enabled : ready d with
        | false => left; simp [reserveReady, Barrier.core, State.at, h, enabled]
        | true => right; exact ⟨d, by simp [reserveReady, Barrier.core, State.at, Cell.core, FreeCell.cards, h, enabled]⟩

private theorem reserve_represents {b : Scan} {model : Barrier} (related : Represents b model)
    (collect : Dragon → Bool) : Represents (b.reserve collect) (reserveReady model collect) := by
  let after := reserveReady model collect
  have slots (j : Slot) : (b.reserve collect).cells j = (after.free j).core := by
    have slot : b.cells j = (model.free j).core := congrArg (fun s : State => s.free j) related.core
    simp only [Scan.reserve, after, reserveReady, slot]
    cases model.free j with
    | locked | reserved => rfl
    | fixed c => cases c <;> simp [Cell.core] <;> split <;> rfl
  have cols : b.column = model.cols := congrArg State.cols related.core
  have cores : (b.reserve collect).core = after.core := by
    simp only [Scan.core, Barrier.core, State.mk.injEq]
    exact ⟨cols, funext slots, trivial⟩
  have less (c : Card) : after.core.cards.count c ≤ model.core.cards.count c := by
    simp only [State.cards, List.count_flatMap]
    apply sumAt_mono
    intro p _
    rcases reserved_at model collect p with same | ⟨d, empty, gone⟩
    · simp [after, same]
    · simp [after, empty, gone]
  refine ⟨cores, ⟨fun s r => Nat.le_trans (less _) (related.validCore.1 s r),
    Nat.le_trans (less _) related.validCore.2.1, fun d => Nat.le_trans (less _) (related.validCore.2.2.1 d), ?_⟩,
    related.inBounds, ?_, related.support⟩
  · intro j held
    change after.core.free j = .hold .flower at held
    rcases reserved_at model collect (.free j) with same | ⟨d, empty, _⟩
    · have before : model.core.free j = .hold .flower := by
        have one : (model.core.free j).cards = [.flower] := by
          change (after.core.free j).cards = (model.core.free j).cards at same
          rw [← same]
          simp [held, FreeCell.cards]
        cases h : model.core.free j <;> simp_all [FreeCell.cards]
      exact related.validCore.2.2.2 j before
    · change (after.core.free j).cards = [] at empty
      simp [held, FreeCell.cards] at empty
  · intro suit rank
    change tag b.remaining (.num suit rank) = after.core.cards.contains (.num suit rank)
    rw [related.remaining]
    have same : model.core.cards.count (.num suit rank) = after.core.cards.count (.num suit rank) := by
      simp only [State.cards, List.count_flatMap]
      congr 1
      apply List.map_congr_left
      intro p _
      rcases reserved_at model collect p with eq | ⟨d, empty, gone⟩
      · simp [after, eq]
      · simp [after, empty, gone]
    apply Bool.eq_iff_iff.mpr
    simp only [List.contains_iff_mem, ← List.count_pos_iff, same]

private theorem trimOne_refines {b next : Scan} {model : Barrier} {changed mark : Bool}
    (related : Represents b model) (ready : Dragon → Bool) (i : Col)
    (step : Scan.trimOne ready (b, changed) i = some (next, mark)) :
    ∃ after, trimOne ready (model, changed) i = some (after, mark) ∧ Represents next after := by
  let keep := b.keepHeight ready i
  let n := trimCount model ready (model.cols i)
  have height : keep = b.height i - n := keepHeight_refines related ready i
  have le : n ≤ b.height i := by rw [height_eq_length related]; exact trimCount_le_length ..
  have cut : b.height i - keep = n := by omega
  have moving : (keep != b.height i) = (n != 0) := by
    apply Bool.eq_iff_iff.mpr
    simp only [bne_iff_ne]
    omega
  have bounds := keepHeight_bounds related ready i
  change (if keep = 0 then none else some (b.trim i keep, changed || keep != b.height i)) = _ at step
  by_cases zero : keep = 0
  · simp [zero] at step
  · have nonempty : ((model.cols i).drop n).isEmpty = false :=
      Bool.eq_false_iff.mpr (fun e => zero (bounds.2.mpr e))
    simp only [zero, ↓reduceIte, Option.some.injEq, Prod.mk.injEq, moving] at step
    obtain ⟨rfl, rfl⟩ := step
    refine ⟨trimColumn model i n, by simp [trimOne, n, nonempty], ?_⟩
    have kept : keep ≤ b.height i := bounds.1
    simpa only [cut] using trim_represents related i kept

private theorem trim_scan_refines {todo : List Col} {b next : Scan} {model : Barrier}
    {changed mark : Bool} (ready : Dragon → Bool) (related : Represents b model)
    (scan : todo.foldlM (Scan.trimOne ready) (b, changed) = some (next, mark)) :
    ∃ after, todo.foldlM (trimOne ready) (model, changed) = some (after, mark) ∧ Represents next after := by
  induction todo generalizing b model changed with
  | nil =>
    simp only [List.foldlM_nil, pure, Option.some.injEq, Prod.mk.injEq] at scan
    obtain ⟨rfl, rfl⟩ := scan
    exact ⟨model, rfl, related⟩
  | cons i rest ih =>
    cases first : Scan.trimOne ready (b, changed) i with
    | none => simp [List.foldlM, first] at scan
    | some pair =>
      obtain ⟨mid, progress⟩ := pair
      obtain ⟨midModel, edge, related'⟩ := trimOne_refines related ready i first
      obtain ⟨after, tail, lifted⟩ := ih related' (by simpa [List.foldlM, first] using scan)
      exact ⟨after, by simp [List.foldlM, edge, tail], lifted⟩

theorem round_refines : RoundRefines := by
  intro b next model changed related scan
  let exposed := addSupport model (exposedColumns model)
  have h : Represents b.expose exposed := expose_represents related
  have opens : b.expose.canOpen = canOpenSlot exposed := funext (canOpen_refines h)
  have ready := ready_refines h
  let collect := readyCollection exposed
  have reserved := reserve_represents h collect
  unfold Scan.round at scan
  dsimp only at scan
  rw [opens, ready] at scan
  by_cases escape : (List.finRange 3).any (canOpenSlot exposed) = true
  · simp [escape] at scan
  · have passes : (List.finRange 8).foldlM (Scan.trimOne collect) (b.expose.reserve collect, false) =
        some (next, changed) := by simpa [escape, collect] using scan
    obtain ⟨after, edge, last⟩ := trim_scan_refines collect reserved passes
    exact ⟨after, by simpa [relaxRound, exposed, escape, collect] using edge, last⟩

theorem blocked_sound {s : State} (valid : ValidState s) (yes : blocked s = true) (n : Nat) :
    ¬ WinsIn s n :=
  blocked_sound_of_round_refines round_refines valid yes n

/-- Successful executions of the native `do/while` without a fuel counter. -/
inductive SuccessfulRun : Scan → Prop where
  | stopped {b next : Scan} : b.round = some (next, false) → SuccessfulRun b
  | changed {b mid : Scan} : b.round = some (mid, true) → SuccessfulRun mid → SuccessfulRun b

private theorem successfulRun_refines {b : Scan} {model : Barrier} (related : Represents b model)
    (run : SuccessfulRun b) : ∃ after, ZeroBuffer.Saturates model after := by
  induction run generalizing model with
  | stopped scan =>
    obtain ⟨after, edge, _⟩ := round_refines related scan
    exact ⟨after, .stalled edge⟩
  | changed scan _ ih =>
    obtain ⟨mid, edge, carried⟩ := round_refines related scan
    obtain ⟨after, suffix⟩ := ih carried
    exact ⟨after, .advances edge suffix⟩

theorem successfulRun_blocked_sound {s : State} (valid : ValidState s)
    (noEmpty : hasEmptySlot s = false) (run : SuccessfulRun (initialScan s)) (n : Nat) :
    ¬ WinsIn s n := by
  obtain ⟨_, certificate⟩ := successfulRun_refines (initial_represents valid noEmpty) run
  exact saturates_no_win valid noEmpty certificate n

end Shenzhen.ZeroBuffer.Native
