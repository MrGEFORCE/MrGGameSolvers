import Shenzhen.Collection.Buffer

namespace Shenzhen.CollectionReplay

def keepCard (d : Dragon) (card : Card) : Bool := decide (card ≠ .dragon d)

def eraseDragonCell (d : Dragon) (cell : FreeCell) : FreeCell :=
  if cell = .hold (.dragon d) then .empty else cell

theorem eraseDragonCell_cards (d : Dragon) (cell : FreeCell) :
    (eraseDragonCell d cell).cards = cell.cards.filter (keepCard d) := by
  cases cell with
  | empty | locked => rfl
  | hold card =>
    by_cases same : card = .dragon d <;> simp [eraseDragonCell, FreeCell.cards, List.filter, keepCard, same]

/-- Anticipate the original route's final lock. The original contents of
    that slot are displaced to the singleton dragon's current location. -/
def project (original : State) (d : Dragon) (final : Slot) (anchor : Place) : State :=
  { cols := fun i => if anchor = .col i then (eraseDragonCell d (original.free final)).cards
      else (original.cols i).filter (keepCard d)
    free := fun j => if j = final then .locked else
      eraseDragonCell d (original.free (if anchor = .free j then final else j))
    live := original.live }

def bufferPlace (final : Slot) (anchor p : Place) : Place :=
  if p = .free final then anchor else p

@[simp] theorem project_locked (original : State) (d : Dragon) (final : Slot) (anchor : Place) :
    (project original d final anchor).free final = .locked := by simp [project]

theorem project_at {original : State} {d : Dragon} {final : Slot} {anchor p : Place}
    (not_anchor : p ≠ anchor) :
    (project original d final anchor).at (bufferPlace final anchor p) =
      (original.at p).filter (keepCard d) := by
  have reverse := Ne.symm not_anchor
  cases p with
  | col i => simp [project, bufferPlace, State.at, reverse]
  | free j =>
    by_cases same : j = final
    · subst j
      cases anchor with
      | col i => simp [project, bufferPlace, State.at, eraseDragonCell_cards]
      | free k =>
        have diff : k ≠ final := fun eq => not_anchor (congrArg Place.free eq.symm)
        simp [project, bufferPlace, State.at, diff, eraseDragonCell_cards]
    · simp [project, bufferPlace, State.at, same, reverse, eraseDragonCell_cards]

theorem project_at_swapped {original : State} {d : Dragon} {final : Slot} {anchor : Place}
    (singleton : original.at anchor = [.dragon d]) (p : Place) :
    (project original d final anchor).at (swapIndex anchor (.free final) p) =
      (original.at p).filter (keepCard d) := by
  by_cases same : p = anchor
  · subst p
    rw [singleton]
    simp [swapIndex, State.at, FreeCell.cards, keepCard]
  · simpa only [swapIndex, ite_eq_right same, bufferPlace] using
      (project_at (final := final) (d := d) (original := original) same)

theorem places_map_swap_perm (i j : Place) :
    (places.map (swapIndex i j)).Perm places := by
  have unique : places.Nodup := by decide
  let perm := Permutation.swap i j
  have mapped_unique : (places.map perm.forward).Nodup := by
    apply List.pairwise_map.mpr
    exact unique.imp (fun different equal => different ((perm.forward_eq_iff _ _).mp equal))
  apply (List.perm_ext_iff_of_nodup mapped_unique unique).mpr
  intro p
  exact ⟨fun _ => mem_places p, fun _ =>
    List.mem_map.mpr ⟨perm.backward p, mem_places _, perm.forward_backward p⟩⟩

theorem project_cards_perm {s : State} {d : Dragon} {anchor : Place} (final : Slot)
    (singleton : s.at anchor = [.dragon d]) :
    (project s d final anchor).cards.Perm (s.cards.filter (keepCard d)) := by
  have same := (places_map_swap_perm anchor (.free final)).symm.flatMap_right
    (project s d final anchor).at
  simp only [List.flatMap_map, project_at_swapped singleton] at same
  simpa only [State.cards, List.filter_flatMap] using same

theorem project_dragonLimit {s : State} {d : Dragon} {anchor : Place} (final : Slot)
    (singleton : s.at anchor = [.dragon d]) (limit : DragonLimit s) :
    DragonLimit (project s d final anchor) := by
  intro color
  rw [(project_cards_perm final singleton).count_eq]
  exact Nat.le_trans ((List.filter_sublist (l := s.cards)).count_le _) (limit color)

theorem project_card_subset (original : State) (d : Dragon) (final : Slot) (anchor : Place) :
    ∀ c ∈ (project original d final anchor).cards, c ∈ original.cards := by
  intro card mem
  obtain ⟨p, _, placed⟩ := List.mem_flatMap.mp mem
  cases p with
  | col i =>
    simp only [project, State.at] at placed
    split at placed
    · apply List.mem_flatMap_of_mem (mem_places (.free final))
      rw [eraseDragonCell_cards] at placed
      exact (List.mem_filter.mp placed).1
    · exact List.mem_flatMap_of_mem (mem_places (.col i)) (List.mem_filter.mp placed).1
  | free j =>
    by_cases same : j = final
    · subst j
      simp [State.at, FreeCell.cards] at placed
    · let src := if anchor = .free j then final else j
      have there : card ∈ (eraseDragonCell d (original.free src)).cards := by
        simpa only [project, State.at, ite_eq_right same] using placed
      rw [eraseDragonCell_cards] at there
      exact List.mem_flatMap_of_mem (mem_places (.free src)) (List.mem_filter.mp there).1

private theorem eraseDragonTail_eq {s : State} {d : Dragon} (limit : DragonLimit s)
    (exposed : exposedCount s (.dragon d) = 4) (p : Place) :
    ((s.at p).tail.filter (keepCard d)) = (s.at p).tail := by
  apply List.filter_eq_self.mpr
  intro card mem
  have absent := List.count_eq_zero.mp (buried_zero s d (limit d) exposed p)
  have other : card ≠ .dragon d := fun eq => absent (eq ▸ mem)
  simp [keepCard, other]

theorem filter_eq_collectColumn {s : State} {d : Dragon} (limit : DragonLimit s)
    (exposed : exposedCount s (.dragon d) = 4) (final : Slot) (i : Col) :
    (s.cols i).filter (keepCard d) = (collectDragons s d final).cols i := by
  have tail := eraseDragonTail_eq limit exposed (.col i)
  change (s.cols i).tail.filter (keepCard d) = (s.cols i).tail at tail
  cases shape : s.cols i with
  | nil => simp [collectDragons, State.top, State.at, shape]
  | cons card rest =>
    by_cases same : card = .dragon d <;>
      simp [collectDragons, State.top, State.at, shape, keepCard, same] at tail ⊢ <;>
      simpa only [tail]

theorem initial_project {s : State} {d : Dragon} {held : Slot}
    (limit : DragonLimit s)
    (exposed : exposedCount s (.dragon d) = 4) (final : Slot) :
    project s d final (.free held) =
      (collectDragons s d held).reindex (Permutation.identity Col) (Permutation.swap held final) := by
  simp only [project, State.reindex, Permutation.identity, Permutation.swap, id_eq,
    State.mk.injEq]
  refine ⟨funext (fun i => by simpa using filter_eq_collectColumn limit exposed held i), ?_, rfl⟩
  funext k
  by_cases same : held = final
  · subst final
    by_cases at_held : k = held
    · subst k
      simp [swapIndex, collectDragons]
    · simp [swapIndex, collectDragons, eraseDragonCell, at_held, Ne.symm at_held]
  · have reverse := Ne.symm same
    by_cases at_final : k = final
    · subst k
      simp [swapIndex, collectDragons, reverse]
    · by_cases at_held : k = held
      · subst k
        simp [swapIndex, collectDragons, eraseDragonCell, same, reverse]
      · simp [swapIndex, collectDragons, eraseDragonCell, at_final, at_held, Ne.symm at_held]

theorem finish_project {s : State} {d : Dragon} {final : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (limit : DragonLimit s)
    (exposed : exposedCount s (.dragon d) = 4) (eligible : collectionSlot s d final = true) :
    project s d final anchor = collectDragons s d final := by
  have empty : eraseDragonCell d (s.free final) = .empty := by
    simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at eligible
    rcases eligible with h | h <;> simp [eraseDragonCell, h]
  simp only [State.mk.injEq, project, collectDragons, and_true]
  constructor
  · funext i
    have filtered := filter_eq_collectColumn limit exposed final i
    change (s.cols i).filter (keepCard d) =
      (if (s.top (.col i) == some (.dragon d)) then (s.cols i).tail else s.cols i) at filtered
    by_cases here : anchor = .col i
    · subst anchor
      change s.cols i = [.dragon d] at singleton
      simp [empty, FreeCell.cards, State.top, State.at, singleton]
    · simpa only [ite_eq_right here] using filtered
  · funext j
    by_cases locked : j = final
    · simp [locked]
    · simp only [ite_eq_right locked]
      by_cases here : anchor = .free j
      · subst anchor
        have held : s.free j = .hold (.dragon d) := by
          cases h : s.free j <;> simp_all [State.at, FreeCell.cards]
        simp [empty, held]
      · simp [here, eraseDragonCell, beq_iff_eq]

/-- Canonical whole-board coupling after normalization. The tracked dragon
    stands alone in the original board, and its place carries the designated
    slot's remaining contents in the projected board. -/
structure Sim (d : Dragon) (final : Slot) (anchor : Place) (original shadow : State) : Prop where
  singleton : original.at anchor = [.dragon d]
  projected : shadow = autoReduce (project original d final anchor)

theorem Sim.buffer {d : Dragon} {final : Slot} {anchor : Place} {s shadow : State}
    (coupled : Sim d final anchor s shadow) : CollectionBuffer d final anchor s shadow := by
  rw [coupled.projected]
  apply CollectionBuffer.normalize_shadow _ (autoReduce_spec _).1
  refine ⟨coupled.singleton, project_locked _ _ _ _, ?_⟩
  by_cases same : anchor = .free final
  · subst anchor
    simp [State.at, FreeCell.cards]
  · have contents := project_at (d := d) (original := s) (final := final) (Ne.symm same)
    simp [bufferPlace] at contents
    have test_eq : keepCard d = (fun card => card != .dragon d) := by
      funext card
      apply Bool.eq_iff_iff.mpr
      simp [keepCard]
    rw [contents, test_eq]
    exact List.Sublist.refl _

theorem Sim.initial {s t : State} {d : Dragon} {held : Slot}
    (occupied : s.free held = .hold (.dragon d)) (valid : ValidState s)
    (early : step s (.collect d held) = some t) (final : Slot) :
    Sim d final (.free held) s
      (t.reindex (Permutation.identity Col) (Permutation.swap held final)) := by
  simp only [step, applyAction] at early
  split at early
  · rename_i guard
    have exposed : exposedCount s (.dragon d) = 4 := by
      simpa only [beq_iff_eq] using (Bool.and_eq_true_iff.mp guard).1
    have outcome : autoReduce (collectDragons s d held) = t := by simpa using early
    refine ⟨by simp [State.at, occupied, FreeCell.cards], ?_⟩
    rw [initial_project valid.2.2.1 exposed final, autoReduce_reindex, outcome]
  · contradiction

/-- The original collection consumes the displaced contents. The shadow
    equals the original successor after the fixed slot reindexing. -/
theorem Sim.settle {s t shadow : State} {d : Dragon} {final : Slot} {anchor : Place}
    (coupled : Sim d final anchor s shadow) (limit : DragonLimit s)
    (collect : step s (.collect d final) = some t) : shadow = t := by
  simp only [step, applyAction] at collect
  split at collect
  · rename_i guard
    have guard := Bool.and_eq_true_iff.mp guard
    have exposed : exposedCount s (.dragon d) = 4 := by simpa only [beq_iff_eq] using guard.1
    have result : autoReduce (collectDragons s d final) = t := by simpa using collect
    rw [coupled.projected, finish_project coupled.singleton limit exposed guard.2, result]
  · contradiction

private theorem free_of_top {s : State} {j : Slot} {card : Card}
    (top : s.top (.free j) = some card) : s.free j = .hold card := by
  cases h : s.free j <;> simp_all [State.top, State.at, FreeCell.cards]

private theorem filtered_pop_column {s : State} {d : Dragon} {i : Col} {card : Card}
    (top : s.top (.col i) = some card) (other : card ≠ .dragon d) :
    (s.cols i).tail.filter (keepCard d) = ((s.cols i).filter (keepCard d)).tail := by
  have shape := top_tail top
  change s.cols i = card :: (s.cols i).tail at shape
  conv => rhs; rw [shape]
  simp [List.filter, keepCard, other]

/-- Popping a card that survives dragon erasure commutes with the whole-board
    projection, including the displaced contents of the future lock. -/
theorem project_pop {s : State} {d : Dragon} {final : Slot} {anchor p : Place} {card : Card}
    (top : s.top p = some card) (other : card ≠ .dragon d) (not_anchor : p ≠ anchor) :
    project (s.pop p) d final anchor =
      (project s d final anchor).pop (bufferPlace final anchor p) := by
  cases p with
  | col i =>
    have filtered := filtered_pop_column top other
    rw [show bufferPlace final anchor (.col i) = .col i by simp [bufferPlace]]
    simp only [project, State.pop, State.setCol, State.mk.injEq, and_true]
    funext j
    by_cases same : j = i
    · subst j
      simp [Ne.symm not_anchor, filtered]
    · simp [same]
  | free i =>
    have held : s.free i = .hold card := free_of_top top
    by_cases logical : i = final
    · subst i
      cases anchor with
      | col a =>
        simp only [bufferPlace, ite_true, project, State.pop, State.setFree, State.setCol,
          State.mk.injEq, and_true]
        constructor
        · funext j
          by_cases at_anchor : j = a
          · subst j
            simp [held, eraseDragonCell, FreeCell.cards, other]
          · simp [at_anchor, Ne.symm at_anchor]
        · funext j
          by_cases same : j = final
          · simp [same]
          · simp [same]
      | free a =>
        have distinct : a ≠ final := fun eq => not_anchor (congrArg Place.free eq.symm)
        simp only [bufferPlace, ite_true, project, State.pop, State.setFree, State.mk.injEq,
          and_true]
        constructor
        · funext j
          simp
        · funext j
          by_cases at_final : j = final
          · subst j
            simp [Ne.symm distinct]
          · by_cases at_anchor : j = a
            · subst j
              simp [distinct, held, eraseDragonCell, other]
            · simp [at_final, at_anchor, Ne.symm at_anchor]
    · simp only [bufferPlace, Place.free.injEq, ite_eq_right logical, project, State.pop,
        State.setFree, State.mk.injEq, and_true]
      constructor
      · funext j
        simp [Ne.symm logical]
      · funext j
        by_cases at_pop : j = i
        · subst j
          simp [logical, Ne.symm not_anchor, held, eraseDragonCell, other]
        · by_cases at_final : j = final
          · subst j
            simp [at_pop]
          · by_cases at_anchor : anchor = .free j
            · simp [at_pop, at_final, at_anchor, Ne.symm logical]
            · simp [at_pop, at_final, at_anchor]

theorem project_top {s : State} {d : Dragon} {final : Slot} {anchor p : Place} {card : Card}
    (top : s.top p = some card) (other : card ≠ .dragon d) (not_anchor : p ≠ anchor) :
    (project s d final anchor).top (bufferPlace final anchor p) = some card := by
  unfold State.top
  rw [project_at not_anchor, top_tail top]
  simp [List.filter, keepCard, other]

theorem project_auto {s t : State} {d : Dragon} {final : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (edge : AutoStep s t) :
    AutoStep (project s d final anchor) (project t d final anchor) := by
  cases edge with
  | pop p ready =>
    cases top : s.top p with
    | none => simp [readyAt, top] at ready
    | some card =>
      have ready_card : autoReady s card = true := by simpa [readyAt, top] using ready
      have other : card ≠ .dragon d := by
        intro same
        simp [same, autoReady] at ready_card
      have not_anchor : p ≠ anchor := by
        intro eq
        subst p
        have same : card = .dragon d := by simpa [State.top, singleton] using top.symm
        exact other same
      have shadow_top := project_top (final := final) top other not_anchor
      rw [project_pop top other not_anchor]
      exact .pop _ _ (by simp [readyAt, shadow_top,
        autoReady_of_card_subset (s := s) (t := project s d final anchor) rfl
          (project_card_subset s d final anchor)
          (top_mem_cards shadow_top) ready_card])

theorem project_autoSteps {s t : State} {d : Dragon} {final : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (path : AutoSteps s t) :
    t.at anchor = [.dragon d] ∧
      AutoSteps (project s d final anchor) (project t d final anchor) := by
  induction path with
  | refl => exact ⟨singleton, .refl _⟩
  | @step origin mid last edge _ ih =>
    have simulated := project_auto (final := final) singleton edge
    cases edge with
    | pop p ready =>
      have remains : (origin.pop p).at anchor = [.dragon d] := by
        apply (pop_at_other origin p anchor ?_).trans singleton
        intro eq
        subst p
        simp [readyAt, State.top, singleton, autoReady] at ready
      obtain ⟨still, rest⟩ := ih remains
      exact ⟨still, .step simulated rest⟩

end Shenzhen.CollectionReplay
