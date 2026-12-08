import Shenzhen.Collection.Projection

namespace Shenzhen.CollectionReplay

private theorem no_buried_dragon {s : State} {d : Dragon} (limit : DragonLimit s)
    (exposed : exposedCount s (.dragon d) = 4) (p : Place) :
    .dragon d ∉ (s.at p).tail :=
  List.count_eq_zero.mp (buried_zero s d (limit d) exposed p)

private theorem top_survives_filter {cards : List Card} {d e : Dragon} (different : e ≠ d)
    (buried : .dragon e ∉ cards.tail) :
    (cards.filter (keepCard d)).head? = some (.dragon e) ↔ cards.head? = some (.dragon e) := by
  cases cards with
  | nil => simp
  | cons a rest =>
    by_cases same : a = .dragon d
    · subst a
      have absent : (rest.filter (keepCard d)).head? ≠ some (.dragon e) := by
        intro top
        exact buried ((List.mem_filter.mp (List.mem_of_head? top)).1)
      have filtered : (List.cons (.dragon d) rest).filter (keepCard d) =
          rest.filter (keepCard d) := by simp [keepCard, List.filter]
      rw [filtered]
      simp only [absent, List.head?_cons, Option.some.injEq, Card.dragon.injEq,
        Ne.symm different]
    · simp [keepCard, List.filter, same]

theorem project_exposed_other {s : State} {d e : Dragon} {final : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (different : e ≠ d)
    (limit : DragonLimit s) (exposed : exposedCount s (.dragon e) = 4) :
    exposedCount (project s d final anchor) (.dragon e) = 4 := by
  unfold exposedCount at exposed ⊢
  rw [← (places_map_swap_perm anchor (.free final)).countP_eq, List.countP_map]
  rw [← exposed]
  apply List.countP_congr
  intro p _
  simp only [Function.comp_apply, State.top]
  rw [project_at_swapped singleton]
  exact beq_iff_eq.trans
    ((top_survives_filter different (no_buried_dragon limit exposed p)).trans beq_iff_eq.symm)

theorem projected_collection_slot {s : State} {d e : Dragon} {final slot : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (different : e ≠ d) (other_slot : slot ≠ final)
    (legal : collectionSlot s e slot = true) :
    anchor ≠ .free slot ∧ collectionSlot (project s d final anchor) e slot = true := by
  have slot_not_anchor : anchor ≠ .free slot := by
    intro same
    subst anchor
    simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at legal
    rcases legal with h | h <;> simp_all [State.at, FreeCell.cards]
  refine ⟨slot_not_anchor, ?_⟩
  simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at legal ⊢
  rcases legal with empty | holds
  · exact .inl (by simp [project, other_slot, slot_not_anchor, eraseDragonCell, empty])
  · exact .inr (by simp [project, other_slot, slot_not_anchor, eraseDragonCell, holds, different])

theorem project_collect_other {s : State} {d e : Dragon} {final slot : Slot} {anchor : Place}
    (singleton : s.at anchor = [.dragon d]) (different : e ≠ d) (other_slot : slot ≠ final)
    (limit : DragonLimit s) (exposed : exposedCount s (.dragon e) = 4)
    (legal : collectionSlot s e slot = true) :
    (collectDragons s e slot).at anchor = [.dragon d] ∧
      project (collectDragons s e slot) d final anchor =
        collectDragons (project s d final anchor) e slot := by
  obtain ⟨not_anchor, _⟩ := projected_collection_slot singleton different other_slot legal
  have projected_limit := project_dragonLimit final singleton limit
  have projected_exposed := project_exposed_other (final := final) singleton different limit exposed
  constructor
  · rw [collected_at _ _ _ legal, show s.top anchor = some (.dragon d) by simp [State.top, singleton]]
    simp [singleton, Ne.symm different]
  · simp only [project, collectDragons, State.mk.injEq, and_true]
    constructor
    · funext i
      have original_filter := filter_eq_collectColumn limit exposed slot i
      have shadow_filter := filter_eq_collectColumn projected_limit projected_exposed slot i
      change _ = (collectDragons (project s d final anchor) e slot).cols i
      rw [← shadow_filter]
      by_cases is_anchor : anchor = .col i
      · have original_buf : (collectDragons s e slot).free final = eraseDragonCell e (s.free final) :=
          by simp [collectDragons, eraseDragonCell, Ne.symm other_slot]
        change (if anchor = .col i then (eraseDragonCell d ((collectDragons s e slot).free final)).cards
          else ((collectDragons s e slot).cols i).filter (keepCard d)) =
          ((project s d final anchor).cols i).filter (keepCard e)
        simp [project, is_anchor, original_buf, eraseDragonCell_cards, Bool.and_comm]
      · change (if anchor = .col i then (eraseDragonCell d ((collectDragons s e slot).free final)).cards
          else ((collectDragons s e slot).cols i).filter (keepCard d)) =
          ((project s d final anchor).cols i).filter (keepCard e)
        simp [project, is_anchor, ← original_filter, Bool.and_comm]
    · funext j
      by_cases is_final : j = final
      · subst j
        simp [Ne.symm other_slot]
      · by_cases is_slot : j = slot
        · subst j
          simp [other_slot, not_anchor, eraseDragonCell]
        · by_cases is_anchor : anchor = .free j
          · by_cases is_d : s.free final = .hold (.dragon d) <;>
              by_cases is_e : s.free final = .hold (.dragon e) <;>
              simp [is_final, is_slot, is_anchor, Ne.symm other_slot, eraseDragonCell, is_d, is_e]
          · by_cases is_d : s.free j = .hold (.dragon d) <;>
              by_cases is_e : s.free j = .hold (.dragon e) <;>
              simp [is_final, is_slot, is_anchor, eraseDragonCell, is_d, is_e]

private theorem pop_keeps_collection {s : State} {d : Dragon} {slot : Slot} {p : Place}
    (limit : DragonLimit s) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) (ready : readyAt s p = true) :
    DragonLimit (s.pop p) ∧ exposedCount (s.pop p) (.dragon d) = 4 ∧
      collectionSlot (s.pop p) d slot = true ∧
      AutoStep (collectDragons s d slot) (collectDragons (s.pop p) d slot) := by
  have not_top : s.top p ≠ some (.dragon d) := by
    intro h
    simp [readyAt, h, autoReady] at ready
  have not_slot : p ≠ .free slot := by
    intro same
    subst p
    simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at legal
    rcases legal with h | h <;> simp [readyAt, State.top, State.at, h, FreeCell.cards, autoReady] at ready
  have limit_after : DragonLimit (s.pop p) := fun e =>
    Nat.le_trans ((pop_cards_sublist s p).count_le _) (limit e)
  have exposed_after : exposedCount (s.pop p) (.dragon d) = 4 := by
    unfold exposedCount at exposed ⊢
    rw [← exposed]
    apply List.countP_congr
    intro q _
    by_cases same : q = p
    · subst q
      have absent : (s.pop p).top p ≠ some (.dragon d) := by
        intro h
        have present := List.mem_of_head? h
        change .dragon d ∈ (s.pop p).at p at present
        rw [pop_at_same] at present
        exact no_buried_dragon limit exposed p present
      simp [absent, not_top]
    · simp only [State.top, pop_at_other s p q same]
  have legal_after : collectionSlot (s.pop p) d slot = true := by
    cases p with
    | col i => exact legal
    | free j =>
      have diff : slot ≠ j := fun h => not_slot (congrArg Place.free h.symm)
      simpa [collectionSlot, State.pop, State.setFree, diff] using legal
  refine ⟨limit_after, exposed_after, legal_after, ?_⟩
  cases top : s.top p with
  | none => simp [readyAt, top] at ready
  | some card =>
    have other : card ≠ .dragon d := fun h => not_top (h ▸ top)
    have top_after : (collectDragons s d slot).top p = some card := by
      unfold State.top
      rw [collected_at s d slot legal p, ite_eq_right not_top]
      exact top
    have commutes : collectDragons (s.pop p) d slot = (collectDragons s d slot).pop p := by
      have fullCollect {u : State} (l : DragonLimit u) (e : exposedCount u (.dragon d) = 4) :
          project u d slot (.free slot) = collectDragons u d slot := by
        simp only [project, collectDragons, State.mk.injEq, and_true]
        constructor
        · funext i
          simpa [collectDragons] using filter_eq_collectColumn l e slot i
        · funext j
          by_cases same : j = slot
          · simp [same]
          · simp [same, Ne.symm same, eraseDragonCell, beq_iff_eq]
      simpa only [fullCollect limit exposed, fullCollect limit_after exposed_after,
        bufferPlace, ite_eq_right not_slot] using
        (project_pop (final := slot) top other not_slot)
    rw [commutes]
    have readied : autoReady s card = true := by simpa [readyAt, top] using ready
    exact .pop _ _ (by simp [readyAt, top_after,
      autoReady_of_card_subset (s := s) (t := collectDragons s d slot) rfl
        (fun _ mem => (collected_cards_sublist s d slot legal).subset mem)
        (top_mem_cards top_after) readied])

theorem collection_along_autoSteps {s t : State} {d : Dragon} {slot : Slot} (path : AutoSteps s t)
    (limit : DragonLimit s) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) :
    exposedCount t (.dragon d) = 4 ∧ collectionSlot t d slot = true ∧
      AutoSteps (collectDragons s d slot) (collectDragons t d slot) := by
  induction path with
  | refl => exact ⟨exposed, legal, .refl _⟩
  | step edge _ ih =>
    cases edge with
    | pop p ready =>
      obtain ⟨limit_after, exposed_after, legal_after, pop⟩ := pop_keeps_collection limit exposed legal ready
      obtain ⟨out_exposed, out_legal, rest⟩ := ih limit_after exposed_after legal_after
      exact ⟨out_exposed, out_legal, .step pop rest⟩

theorem Sim.replay_other_collect {d e : Dragon} {s t shadow : State} {final slot : Slot} {anchor : Place}
    (coupled : Sim d final anchor s shadow) (limit : DragonLimit s)
    (different : e ≠ d) (other_slot : slot ≠ final) (edge : step s (.collect e slot) = some t) :
    ∃ next, step shadow (.collect e slot) = some next ∧ Sim d final anchor t next := by
  simp only [step, applyAction] at edge
  split at edge
  · rename_i guard
    obtain ⟨exposed, legal⟩ := Bool.and_eq_true_iff.mp guard
    have outcome : t = autoReduce (collectDragons s e slot) := by simpa using edge.symm
    have source_exposed := project_exposed_other (final := final) coupled.singleton different limit
      (beq_iff_eq.mp exposed)
    have source_legal := (projected_collection_slot coupled.singleton different other_slot legal).2
    obtain ⟨retained, raw⟩ :=
      project_collect_other coupled.singleton different other_slot limit (beq_iff_eq.mp exposed) legal
    obtain ⟨after_exposed, after_legal, autos⟩ := collection_along_autoSteps
      (autoReduce_spec (project s d final anchor)).1
      (project_dragonLimit final coupled.singleton limit) source_exposed source_legal
    obtain ⟨still, projected_autos⟩ :=
      project_autoSteps (final := final) retained (autoReduce_spec (collectDragons s e slot)).1
    refine ⟨autoReduce (collectDragons shadow e slot), ?_, ?_⟩
    · simp [step, applyAction, coupled.projected, after_exposed, after_legal]
    · rw [outcome, coupled.projected]
      exact ⟨still, (autoReduce_eq_of_steps autos).symm.trans
        (raw ▸ autoReduce_eq_of_steps projected_autos)⟩
  · contradiction

end Shenzhen.CollectionReplay
