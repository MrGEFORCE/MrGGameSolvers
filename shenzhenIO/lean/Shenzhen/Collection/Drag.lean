import Shenzhen.Collection.Projection

namespace Shenzhen.CollectionReplay

def writeAt (s : State) (p : Place) (cards : List Card) : State :=
  match p with
  | .col i => s.setCol i cards
  | .free j => s.setFree j (if s.free j = .locked then .locked else
      match cards.head? with
      | none => .empty
      | some card => .hold card)

@[simp] theorem writeAt_live (s : State) (p : Place) (cards : List Card) :
    (writeAt s p cards).live = s.live := by cases p <;> rfl

theorem writeAt_lock (s : State) (p : Place) (cards : List Card) (j : Slot) :
    (writeAt s p cards).free j = .locked ↔ s.free j = .locked := by
  cases p with
  | col => rfl
  | free i =>
    by_cases same : j = i
    · subst i
      by_cases locked : s.free j = .locked
      · simp [writeAt, State.setFree, locked]
      · cases cards <;> simp [writeAt, State.setFree, locked]
    · simp [writeAt, State.setFree, same]

theorem writeAt_other (s : State) (p q : Place) (cards : List Card) (diff : q ≠ p) :
    (writeAt s p cards).at q = s.at q := by
  cases p <;> cases q <;> simp_all [writeAt, State.at, State.setFree, State.setCol]

theorem writeAt_same (s : State) (p : Place) (cards : List Card)
    (fits : ∀ j, p = .free j → cards.length ≤ 1 ∧ s.free j ≠ .locked) :
    (writeAt s p cards).at p = cards := by
  cases p with
  | col i => simp [writeAt, State.at, State.setCol]
  | free j =>
    obtain ⟨size, unlocked⟩ := fits j rfl
    cases cards with
    | nil => simp [writeAt, State.at, State.setFree, FreeCell.cards, unlocked]
    | cons a rest =>
      have empty : rest = [] := by cases rest <;> simp_all
      simp [empty, writeAt, State.at, State.setFree, FreeCell.cards, unlocked]

theorem state_eq_of_at_and_locks {s t : State} (live : s.live = t.live)
    (contents : ∀ p, s.at p = t.at p) (locks : ∀ j, s.free j = .locked ↔ t.free j = .locked) :
    s = t := by
  cases s with
  | mk sc sf sl =>
    cases t with
    | mk tc tf tl =>
      congr
      · exact funext (fun i => contents (.col i))
      · funext j
        have cards := contents (.free j)
        have lock := locks j
        change (sf j).cards = (tf j).cards at cards
        change _ ↔ _ at lock
        cases left : sf j <;> cases right : tf j <;> simp_all [FreeCell.cards]

theorem pop_eq_writeAt (s : State) (p : Place) :
    s.pop p = writeAt s p (s.at p).tail := by
  cases p with
  | col => rfl
  | free j =>
    have empty : (s.at (.free j)).tail = [] := by cases h : s.free j <;>
      simp [State.at, FreeCell.cards, h]
    rw [empty]
    rfl

def canDrop (s : State) (dst : Place) (moving : List Card) : Prop :=
  match dst with
  | .col i => ∃ bottom, moving.getLast? = some bottom ∧ accepts bottom (s.cols i) = true
  | .free j => moving.length = 1 ∧ s.free j = .empty

def dragAction : BufferHop src dst → Nat → Action
  | .colToCol (src := src) (dst := dst) _, n => .colToCol src dst n
  | .colToFree src dst, _ => .colToFree src dst
  | .freeToCol src dst, _ => .freeToCol src dst

def dragRaw (s : State) (src dst : Place) (moving remain : List Card) : State :=
  writeAt (writeAt s src remain) dst (moving ++ s.at dst)

theorem hop_ne {src dst : Place} (hop : BufferHop src dst) : src ≠ dst := by
  cases hop <;> simp_all

private theorem singleton_source {s : State} {j : Slot} {moving remain : List Card}
    (split : s.at (.free j) = moving ++ remain) (nonempty : moving ≠ []) :
    ∃ card, s.free j = .hold card ∧ moving = [card] ∧ remain = [] := by
  cases cell : s.free j with
  | empty | locked =>
    have empty : moving = [] ∧ remain = [] := by simpa [State.at, cell, FreeCell.cards] using split
    exact False.elim (nonempty empty.1)
  | hold card =>
    cases moving with
    | nil => contradiction
    | cons a tail =>
      have shape : [card] = a :: (tail ++ remain) := by
        simpa [State.at, cell, FreeCell.cards] using split
      obtain ⟨same, empty⟩ := List.cons.inj shape
      obtain ⟨empty_tail, empty_remain⟩ := List.append_eq_nil_iff.mp empty.symm
      subst a tail remain
      exact ⟨card, rfl, rfl, rfl⟩

theorem drag_apply {s : State} {src dst : Place} (hop : BufferHop src dst) {moving remain : List Card}
    (shape : s.at src = moving ++ remain) (run : isRun moving = true)
    (drop : canDrop s dst moving) :
    applyAction s (dragAction hop moving.length) = some (dragRaw s src dst moving remain) := by
  cases hop with
  | colToCol different =>
    rename_i i j
    change s.cols i = moving ++ remain at shape
    obtain ⟨bottom, last, fits⟩ := drop
    have take : (s.cols i).take moving.length = moving := by simp [shape]
    have left : (s.cols i).drop moving.length = remain := by simp [shape]
    simp [dragAction, dragRaw, writeAt, State.at, applyAction, take, left, last, run, fits, different]
  | colToFree i j =>
    change s.cols i = moving ++ remain at shape
    obtain ⟨size, empty⟩ := drop
    cases moving with
    | nil => simp at size
    | cons card rest =>
      have rest_empty : rest = [] := by simpa using size
      subst rest
      simp [dragAction, dragRaw, writeAt, applyAction, State.top, State.at, State.pop, State.setCol,
        FreeCell.cards, shape, empty]
  | freeToCol j i =>
    have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
    obtain ⟨card, held, rfl, rfl⟩ := singleton_source shape nonempty
    obtain ⟨bottom, last, fits⟩ := drop
    have same : bottom = card := by simpa using last.symm
    subst bottom
    simp [dragAction, dragRaw, writeAt, applyAction, State.top, State.at, State.pop,
      FreeCell.cards, held, fits]

theorem drag_decompose {s raw : State} {src dst : Place} (hop : BufferHop src dst)
    (n : Nat) (moved : applyAction s (dragAction hop n) = some raw) :
    ∃ moving remain, s.at src = moving ++ remain ∧ isRun moving = true ∧
      canDrop s dst moving ∧ raw = dragRaw s src dst moving remain ∧
      dragAction hop n = dragAction hop moving.length := by
  cases hop with
  | colToCol different =>
    rename_i i j
    simp only [dragAction, applyAction] at moved
    cases last : ((s.cols i).take n).getLast? with
    | none => simp [last] at moved
    | some bottom =>
      simp only [last, bind, Option.bind] at moved
      split at moved
      · rename_i guard
        simp only [Bool.and_eq_true, beq_iff_eq, bne_iff_ne] at guard
        cases moved
        exact ⟨_, _, (List.take_append_drop n (s.cols i)).symm, guard.1.2,
          ⟨bottom, last, guard.2⟩, rfl, by simp [dragAction, guard.1.1.2]⟩
      · contradiction
  | colToFree i j =>
    simp only [dragAction, applyAction] at moved
    cases top : s.top (.col i) with
    | none => simp [top] at moved
    | some card =>
      simp only [top, bind, Option.bind] at moved
      split at moved
      · rename_i empty
        have empty_cell : s.free j = .empty := beq_iff_eq.mp empty
        cases moved
        exact ⟨[card], (s.cols i).tail, top_tail top, rfl, ⟨rfl, empty_cell⟩,
          by simp [dragRaw, writeAt, State.at, State.setCol, empty_cell, FreeCell.cards, State.pop],
          rfl⟩
      · contradiction
  | freeToCol j i =>
    simp only [dragAction, applyAction] at moved
    cases top : s.top (.free j) with
    | none => simp [top] at moved
    | some card =>
      simp only [top, bind, Option.bind] at moved
      split at moved
      · rename_i fits
        cases moved
        exact ⟨[card], (s.at (.free j)).tail, top_tail top, rfl, ⟨card, rfl, fits⟩,
          by rw [pop_eq_writeAt]; rfl, rfl⟩
      · contradiction

theorem drag_at_src {s : State} {src dst : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (shape : s.at src = moving ++ remain) (nonempty : moving ≠ []) :
    (dragRaw s src dst moving remain).at src = remain := by
  rw [dragRaw, writeAt_other _ _ _ _ (hop_ne hop)]
  apply writeAt_same
  intro j h
  subst src
  obtain ⟨card, held, _, rfl⟩ := singleton_source shape nonempty
  simp [held]

theorem drag_at_dst {s : State} {src dst : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (drop : canDrop s dst moving) :
    (dragRaw s src dst moving remain).at dst = moving ++ s.at dst := by
  apply writeAt_same
  intro j h
  subst dst
  obtain ⟨len, empty⟩ := drop
  exact ⟨by simp [State.at, empty, FreeCell.cards, len],
    fun locked => FreeCell.noConfusion ((writeAt_lock s src remain j).mp locked ▸ empty)⟩

theorem drag_at_other (s : State) (src dst p : Place) (moving remain : List Card)
    (not_src : p ≠ src) (not_dst : p ≠ dst) :
    (dragRaw s src dst moving remain).at p = s.at p := by
  rw [dragRaw, writeAt_other _ _ _ _ not_dst, writeAt_other _ _ _ _ not_src]

theorem drag_locks (s : State) (src dst : Place) (moving remain : List Card) (j : Slot) :
    (dragRaw s src dst moving remain).free j = .locked ↔ s.free j = .locked :=
  (writeAt_lock _ _ _ _).trans (writeAt_lock _ _ _ _)

theorem drag_count_eq {s : State} {src dst : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (shape : s.at src = moving ++ remain) (nonempty : moving ≠ [])
    (drop : canDrop s dst moving) (card : Card) :
    (dragRaw s src dst moving remain).cards.count card = s.cards.count card :=
  count_conserved_by_transfer (hop_ne hop) moving remain shape (drag_at_src hop shape nonempty)
    (drag_at_dst hop drop) (fun p => drag_at_other s src dst p moving remain) card

private theorem drag_preserves_ready {s : State} {src dst p q : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (shape : s.at src = moving ++ remain) (nonempty : moving ≠ [])
    (drop : canDrop s dst moving) (top : (dragRaw s src dst moving remain).top q = s.top p)
    (ready : readyAt s p = true) : readyAt (dragRaw s src dst moving remain) q = true := by
  cases h : s.top p with
  | none => simp [readyAt, h] at ready
  | some card =>
    rw [h] at top
    have subset : ∀ c ∈ (dragRaw s src dst moving remain).cards, c ∈ s.cards := by
      intro c mem
      have count := List.count_pos_iff.mpr mem
      rw [drag_count_eq hop shape nonempty drop] at count
      exact List.count_pos_iff.mp count
    have originally : autoReady s card = true := by simpa [readyAt, h] using ready
    have afterward := autoReady_of_card_subset (s := s) (t := dragRaw s src dst moving remain)
      (by simp [dragRaw]) subset (top_mem_cards top) originally
    simp [readyAt, top, afterward]

private theorem pop_free_lock (s : State) (p : Place) (j : Slot) :
    (s.pop p).free j = .locked ↔ s.free j = .locked := by
  rw [pop_eq_writeAt]
  exact writeAt_lock _ _ _ _

private theorem drop_other_pop {s : State} {dst p : Place} {moving : List Card}
    (drop : canDrop s dst moving) (other : dst ≠ p) : canDrop (s.pop p) dst moving := by
  cases dst with
  | col i =>
    have same : (s.pop p).cols i = s.cols i := pop_at_other s p (.col i) other
    simpa only [canDrop, same] using drop
  | free j =>
    cases p with
    | col i => exact drop
    | free k =>
      have diff : j ≠ k := fun eq => other (congrArg Place.free eq)
      simpa [canDrop, State.pop, State.setFree, diff] using drop

private theorem drag_pop_elsewhere {s : State} {src dst p : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (shape : s.at src = moving ++ remain) (nonempty : moving ≠ [])
    (drop : canDrop s dst moving) (not_src : p ≠ src) (not_dst : p ≠ dst) :
    dragRaw (s.pop p) src dst moving remain = (dragRaw s src dst moving remain).pop p := by
  have shape' := (pop_at_other s p src (Ne.symm not_src)).trans shape
  apply state_eq_of_at_and_locks
  · simp [dragRaw]
  · intro q
    by_cases source : q = src
    · subst q
      rw [drag_at_src hop shape' nonempty, pop_at_other _ _ _ (Ne.symm not_src), drag_at_src hop shape nonempty]
    · by_cases destination : q = dst
      · subst q
        simp only [drag_at_dst hop (drop_other_pop drop (Ne.symm not_dst)),
          pop_at_other _ _ _ (Ne.symm not_dst), drag_at_dst hop drop]
      · rw [drag_at_other _ _ _ _ _ _ source destination]
        by_cases same : q = p
        · subst q
          rw [pop_at_same, pop_at_same, drag_at_other _ _ _ _ _ _ not_src not_dst]
        · rw [pop_at_other _ _ _ same, pop_at_other _ _ _ same,
            drag_at_other _ _ _ _ _ _ source destination]
  · intro j
    rw [drag_locks, pop_free_lock, pop_free_lock, drag_locks]

private theorem drag_ready_head {s : State} {src dst : Place} (hop : BufferHop src dst)
    {head : Card} {tail remain : List Card} (shape : s.at src = (head :: tail) ++ remain)
    (drop : canDrop s dst (head :: tail)) (ready : readyAt s src = true) :
    readyAt (dragRaw s src dst (head :: tail) remain) dst = true := by
  apply drag_preserves_ready hop shape (by simp) drop _ ready
  simp [State.top, drag_at_dst hop drop, shape]

private theorem drag_pop_source_head {s : State} {src dst : Place} (hop : BufferHop src dst)
    {head : Card} {tail remain : List Card} (shape : s.at src = (head :: tail) ++ remain)
    (drop : canDrop s dst (head :: tail)) (nonempty : tail ≠ []) (drop' : canDrop (s.pop src) dst tail) :
    dragRaw (s.pop src) src dst tail remain = (dragRaw s src dst (head :: tail) remain).pop dst := by
  have shape' : (s.pop src).at src = tail ++ remain := by simp [pop_at_same, shape]
  apply state_eq_of_at_and_locks
  · simp [dragRaw]
  · intro q
    by_cases source : q = src
    · subst q
      rw [drag_at_src hop shape' nonempty, pop_at_other _ _ _ (hop_ne hop),
        drag_at_src hop shape (by simp)]
    · by_cases destination : q = dst
      · subst q
        rw [drag_at_dst hop drop', pop_at_other _ _ _ (Ne.symm (hop_ne hop)),
          pop_at_same, drag_at_dst hop drop]
        rfl
      · rw [drag_at_other _ _ _ _ _ _ source destination, pop_at_other _ _ _ source,
          pop_at_other _ _ _ destination, drag_at_other _ _ _ _ _ _ source destination]
  · intro j
    rw [drag_locks, pop_free_lock, pop_free_lock, drag_locks]

private theorem drag_pop_singleton {s : State} {src dst : Place} (hop : BufferHop src dst)
    {card : Card} {remain : List Card} (shape : s.at src = [card] ++ remain)
    (drop : canDrop s dst [card]) :
    (dragRaw s src dst [card] remain).pop dst = s.pop src := by
  apply state_eq_of_at_and_locks
  · simp [dragRaw]
  · intro q
    by_cases source : q = src
    · subst q
      rw [pop_at_other _ _ _ (hop_ne hop), drag_at_src hop shape (by simp), pop_at_same, shape]
      rfl
    · by_cases destination : q = dst
      · subst q
        rw [pop_at_same, drag_at_dst hop drop, pop_at_other _ _ _ (Ne.symm (hop_ne hop))]
        rfl
      · rw [pop_at_other _ _ _ destination, pop_at_other _ _ _ source,
          drag_at_other _ _ _ _ _ _ source destination]
  · intro j
    rw [pop_free_lock, drag_locks, pop_free_lock]

private theorem ready_destination_skip {s : State} {src dst : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (shape : s.at src = moving ++ remain)
    (run : isRun moving = true) (drop : canDrop s dst moving) (ready : readyAt s dst = true) :
    autoReduce s = autoReduce (dragRaw s src dst moving remain) := by
  cases dst with
  | free j =>
    obtain ⟨_, empty⟩ := drop
    simp [readyAt, State.top, State.at, empty, FreeCell.cards] at ready
  | col i =>
    obtain ⟨bottom, last, fits⟩ := drop
    cases top : s.top (.col i) with
    | none => simp [readyAt, top] at ready
    | some support =>
      have exposed : s.cols i = support :: (s.cols i).tail := top_tail top
      rw [exposed] at fits
      have present : bottom ∈ s.cards :=
        List.mem_flatMap_of_mem (mem_places src) (by
          rw [shape]
          exact List.mem_append_left _ (List.mem_of_getLast? last))
      have auto_support : autoReady s support = true := by simpa [readyAt, top] using ready
      obtain ⟨live, suit, single⟩ := run_stacked_on_ready_is_ace auto_support fits present run last
      subst moving
      have ace : readyAt s src = true := by
        have top_ace : s.top src = some (.num suit 0) := by simp [State.top, shape]
        simp [readyAt, top_ace, ace_ready_of_present live (top_mem_cards top_ace)]
      have drop : canDrop s (.col i) [.num suit 0] :=
        ⟨bottom, last, by rw [exposed]; exact fits⟩
      rw [autoReduce_pop_eq s src ace, autoReduce_pop_eq _ _ (drag_ready_head hop shape drop ace),
        drag_pop_singleton hop shape drop]

private theorem tail_run_drop {s : State} {src dst : Place} (hop : BufferHop src dst)
    {head : Card} {tail : List Card} (nonempty : tail ≠ [])
    (run : isRun (head :: tail) = true) (drop : canDrop s dst (head :: tail)) :
    isRun tail = true ∧ canDrop (s.pop src) dst tail := by
  cases tail with
  | nil => contradiction
  | cons a rest =>
    refine ⟨(Bool.and_eq_true_iff.mp run).2, ?_⟩
    cases dst with
    | free j =>
      obtain ⟨len, _⟩ := drop
      simp at len
    | col i =>
      obtain ⟨bottom, last, fits⟩ := drop
      have keeps : canDrop s (.col i) (a :: rest) :=
        ⟨bottom, by simpa using last, fits⟩
      exact drop_other_pop keeps (Ne.symm (hop_ne hop))

/-- Any raw drag can be replayed after already applying a trace of
    automatic moves. An erased source shortens the moving run, and a
    ready destination makes the original drag redundant. -/
theorem drag_along_autoSteps {s t : State} {src dst : Place} (hop : BufferHop src dst)
    {moving remain : List Card} (trace : AutoSteps s t) (shape : s.at src = moving ++ remain)
    (run : isRun moving = true) (drop : canDrop s dst moving) :
    autoReduce t = autoReduce (dragRaw s src dst moving remain) ∨
      ∃ a raw, applyAction t a = some raw ∧ autoReduce raw = autoReduce (dragRaw s src dst moving remain) := by
  induction trace generalizing moving remain with
  | refl => exact .inr ⟨_, _, drag_apply hop shape run drop, rfl⟩
  | @step origin mid last edge trace ih =>
    cases edge with
    | pop p ready =>
      have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
      by_cases at_src : p = src
      · subst p
        cases moving with
        | nil => contradiction
        | cons head tail =>
          have raw_ready := drag_ready_head hop shape drop ready
          by_cases one : tail = []
          · subst tail
            exact .inl ((autoReduce_eq_of_steps trace).symm.trans (by
              rw [autoReduce_pop_eq _ _ raw_ready, drag_pop_singleton hop shape drop]))
          · obtain ⟨tail_run, tail_drop⟩ := tail_run_drop hop one run drop
            have shortened : (origin.pop src).at src = tail ++ remain := by
              simp [pop_at_same, shape]
            have same := drag_pop_source_head hop shape drop one tail_drop
            have reduced := autoReduce_pop_eq _ _ raw_ready
            rw [← same] at reduced
            rcases ih shortened tail_run tail_drop with skipped | ⟨a, raw, applied, result⟩
            · exact .inl (skipped.trans reduced.symm)
            · exact .inr ⟨a, raw, applied, result.trans reduced.symm⟩
      · by_cases at_dst : p = dst
        · subst p
          exact .inl ((autoReduce_eq_of_steps (.step (.pop origin dst ready) trace)).symm.trans
            (ready_destination_skip hop shape run drop ready))
        · have shape' := (pop_at_other origin p src (Ne.symm at_src)).trans shape
          have drop' := drop_other_pop drop (Ne.symm at_dst)
          have raw_ready := drag_preserves_ready hop shape nonempty drop
            (congrArg List.head? (drag_at_other origin src dst p moving remain at_src at_dst)) ready
          have same := drag_pop_elsewhere hop shape nonempty drop at_src at_dst
          have reduced := autoReduce_pop_eq _ _ raw_ready
          rw [← same] at reduced
          rcases ih shape' run drop' with skipped | ⟨a, raw, applied, result⟩
          · exact .inl (skipped.trans reduced.symm)
          · exact .inr ⟨a, raw, applied, result.trans reduced.symm⟩

theorem normalize_drag {s raw : State} {src dst : Place} (hop : BufferHop src dst)
    (n : Nat) (move : applyAction s (dragAction hop n) = some raw) :
    autoReduce s = autoReduce raw ∨ ∃ a, step (autoReduce s) a = some (autoReduce raw) := by
  obtain ⟨moving, remain, shape, run, drop, rfl, _⟩ := drag_decompose hop n move
  rcases drag_along_autoSteps hop (autoReduce_spec s).1 shape run drop with skip | ⟨a, result, applied, eq⟩
  · exact .inl (by simpa only [autoReduce_idem] using skip)
  · exact .inr ⟨a, by simp [step, applied, eq]⟩

/-- An automatic trace that keeps both endpoints of a pending drag intact. -/
inductive AutoOutside (src dst : Place) : State → State → Prop where
  | refl (s : State) : AutoOutside src dst s s
  | pop {s t : State} (p : Place) (ready : readyAt s p = true)
      (not_src : p ≠ src) (not_dst : p ≠ dst)
      (rest : AutoOutside src dst (s.pop p) t) : AutoOutside src dst s t

/-- When earlier automatic pops miss the drag endpoints, the same action
    can be replayed and has the same normal form. -/
theorem drag_replays_outside {s t raw : State} {src dst : Place} (hop : BufferHop src dst)
    (n : Nat) (trace : AutoOutside src dst s t)
    (move : applyAction s (dragAction hop n) = some raw) :
    ∃ next, applyAction t (dragAction hop n) = some next ∧ autoReduce next = autoReduce raw := by
  induction trace generalizing raw with
  | refl => exact ⟨raw, move, rfl⟩
  | @pop s t p ready not_src not_dst rest ih =>
    obtain ⟨moving, remain, shape, run, drop, rfl, length⟩ := drag_decompose hop n move
    have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
    have shape' := (pop_at_other s p src (Ne.symm not_src)).trans shape
    have drop' := drop_other_pop drop (Ne.symm not_dst)
    have raw_ready := drag_preserves_ready hop shape nonempty drop
      (congrArg List.head? (drag_at_other s src dst p moving remain not_src not_dst)) ready
    have carried := drag_apply hop shape' run drop'
    rw [← length] at carried
    obtain ⟨next, applied, reduced⟩ := ih carried
    have same := drag_pop_elsewhere hop shape nonempty drop not_src not_dst
    exact ⟨next, applied, reduced.trans ((congrArg autoReduce same).trans
      (autoReduce_pop_eq _ _ raw_ready).symm)⟩

end Shenzhen.CollectionReplay
