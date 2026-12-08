import Shenzhen.Collection.Drag

namespace Shenzhen.CollectionReplay

private theorem project_at_physical (s : State) (d : Dragon) (final : Slot) (anchor p : Place) :
    (project s d final anchor).at p =
      if p = .free final then [] else
        (s.at (if p = anchor then .free final else p)).filter (keepCard d) := by
  cases p with
  | col i =>
    by_cases same : anchor = .col i
    · subst anchor
      simp [project, State.at, eraseDragonCell_cards]
    · simp [project, State.at, same, Ne.symm same]
  | free j =>
    by_cases locked : j = final
    · subst j
      simp [State.at, FreeCell.cards]
    · by_cases same : anchor = .free j
      · subst anchor
        simp [project, State.at, locked, eraseDragonCell_cards]
      · simp [project, State.at, locked, same, Ne.symm same, eraseDragonCell_cards]

private theorem project_locks (s : State) (d : Dragon) (final : Slot) (anchor : Place) (j : Slot) :
    (project s d final anchor).free j = .locked ↔
      j = final ∨ s.free (if anchor = .free j then final else j) = .locked := by
  have erase_locks (c : FreeCell) : eraseDragonCell d c = .locked ↔ c = .locked := by
    by_cases erased : c = .hold (.dragon d) <;> simp [eraseDragonCell, erased]
  by_cases same : j = final <;> simp [project, same, erase_locks]

private theorem buffer_swap {final : Slot} {anchor p : Place} (different : p ≠ anchor) :
    swapIndex anchor (.free final) p = bufferPlace final anchor p := by
  simp [swapIndex, bufferPlace, different]

private theorem buffer_not_final {final : Slot} {anchor p : Place} (different : p ≠ anchor) :
    bufferPlace final anchor p ≠ .free final := by
  rw [← buffer_swap different]
  intro same
  have mapped_anchor : swapIndex anchor (.free final) anchor = .free final :=
    by simp [swapIndex]
  exact different ((Permutation.swap anchor (.free final)).forward_eq_iff p anchor |>.mp
    (same.trans mapped_anchor.symm))

private theorem mapped_hop {src dst anchor : Place} {final : Slot} (hop : BufferHop src dst)
    (source : src ≠ anchor) (target : dst ≠ anchor) :
    Nonempty (BufferHop (bufferPlace final anchor src) (bufferPlace final anchor dst)) := by
  cases hop with
  | colToCol different => exact ⟨by simpa [bufferPlace] using BufferHop.colToCol different⟩
  | colToFree i j =>
    by_cases same : j = final
    · subst j
      cases anchor with
      | col k =>
        have diff : i ≠ k := fun eq => source (congrArg Place.col eq)
        exact ⟨by simpa [bufferPlace] using BufferHop.colToCol diff⟩
      | free k => exact ⟨by simpa [bufferPlace] using BufferHop.colToFree i k⟩
    · exact ⟨by simpa [bufferPlace, same] using BufferHop.colToFree i j⟩
  | freeToCol j i =>
    by_cases same : j = final
    · subst j
      cases anchor with
      | col k =>
        have diff : k ≠ i := fun eq => target (congrArg Place.col eq.symm)
        exact ⟨by simpa [bufferPlace] using BufferHop.colToCol diff⟩
      | free k => exact ⟨by simpa [bufferPlace] using BufferHop.freeToCol k i⟩
    · exact ⟨by simpa [bufferPlace, same] using BufferHop.freeToCol j i⟩

private theorem drop_forbids_dragon_support {s : State} {dst : Place} {moving : List Card}
    (drop : canDrop s dst moving) (d : Dragon) : s.at dst ≠ [.dragon d] := by
  intro single
  cases dst with
  | col i =>
    obtain ⟨bottom, _, acceptsCard⟩ := drop
    change s.cols i = [.dragon d] at single
    rw [single] at acceptsCard
    cases bottom <;> contradiction
  | free j =>
    obtain ⟨_, empty⟩ := drop
    simp [State.at, empty, FreeCell.cards] at single

private theorem run_with_dragon_is_singleton {moving : List Card} {d : Dragon}
    (run : isRun moving = true) (mem : .dragon d ∈ moving) : moving = [.dragon d] := by
  induction moving with
  | nil => simp at mem
  | cons a rest ih =>
    cases rest with
    | nil => simpa [eq_comm] using mem
    | cons b tail =>
      have moves := Bool.and_eq_true_iff.mp run
      rcases List.mem_cons.mp mem with same | below
      · subst a
        contradiction
      · have head := (List.cons.inj (ih moves.2 below)).1
        subst b
        cases a <;> contradiction

private theorem free_empty_of_no_cards {s : State} {j : Slot}
    (cards : s.at (.free j) = []) (open_slot : s.free j ≠ .locked) : s.free j = .empty := by
  cases h : s.free j <;> simp_all [State.at, FreeCell.cards]

private theorem mapped_open {s : State} {d : Dragon} {final j : Slot} {anchor p : Place}
    (not_anchor : p ≠ anchor) (mapped : bufferPlace final anchor p = .free j)
    (open_source : ∀ k, p = .free k → s.free k ≠ .locked) :
    (project s d final anchor).free j ≠ .locked := by
  have not_final : j ≠ final := fun eq => buffer_not_final not_anchor (mapped.trans (congrArg Place.free eq))
  simp only [ne_eq, project_locks]
  by_cases logical : p = .free final
  · subst p
    rw [show anchor = .free j by simpa [bufferPlace] using mapped,
      ite_eq_left (rfl : Place.free j = .free j)]
    exact fun h => h.elim not_final (open_source final rfl)
  · have physical : p = .free j := by simpa [bufferPlace, logical] using mapped
    rw [ite_eq_right (fun eq => not_anchor (physical.trans eq.symm))]
    exact fun h => h.elim not_final (open_source j physical)

private theorem mapped_drop {s : State} {d : Dragon} {dst anchor : Place} {final : Slot}
    {moving : List Card} (not_anchor : dst ≠ anchor) (drop : canDrop s dst moving) :
    canDrop (project s d final anchor) (bufferPlace final anchor dst) moving := by
  cases dst with
  | col i =>
    obtain ⟨bottom, last, legal⟩ := drop
    rw [show bufferPlace final anchor (.col i) = .col i by simp [bufferPlace]]
    refine ⟨bottom, last, ?_⟩
    cases column : s.cols i with
    | nil =>
      have empty := project_at (original := s) (d := d) (final := final) not_anchor
      simp [bufferPlace, State.at, column] at empty
      simp [empty, accepts]
    | cons support below =>
      have support_ne : support ≠ .dragon d := by
        intro eq
        subst support
        rw [column] at legal
        cases bottom <;> contradiction
      have top : s.top (.col i) = some support := by simp [State.top, State.at, column]
      have supported := project_top (final := final) top support_ne not_anchor
      simp only [bufferPlace, ite_eq_right (show Place.col i ≠ .free final from by simp)] at supported
      have projected := top_tail supported
      change (project s d final anchor).cols i = support :: _ at projected
      rw [projected]
      rw [column] at legal
      exact legal
  | free j =>
    obtain ⟨len, empty⟩ := drop
    have original_at : s.at (.free j) = [] := by simp [State.at, empty, FreeCell.cards]
    have shadow_at := project_at (original := s) (d := d) (final := final) not_anchor
    rw [original_at] at shadow_at
    cases mapped : bufferPlace final anchor (.free j) with
    | col i =>
      rw [mapped] at shadow_at
      have clear : (project s d final anchor).cols i = [] := shadow_at
      obtain ⟨card, rfl⟩ := List.length_eq_one_iff.mp len
      exact ⟨card, rfl, by simp [clear, accepts]⟩
    | free k =>
      rw [mapped] at shadow_at
      refine ⟨len, free_empty_of_no_cards shadow_at ?_⟩
      exact mapped_open not_anchor mapped (by intro i eq; cases eq; simp [empty])

private def DragReplay (s t : State) : Prop :=
  t = s ∨ ∃ src dst, ∃ hop : BufferHop src dst, ∃ n,
    applyAction s (dragAction hop n) = some t

private theorem filter_keeps_run {moving : List Card} {d : Dragon} (absent : .dragon d ∉ moving) :
    moving.filter (keepCard d) = moving := by
  apply List.filter_eq_self.mpr
  intro card mem
  have other : card ≠ .dragon d := fun eq => absent (eq ▸ mem)
  simp [keepCard, other]

private theorem swap_contents_eq {s t : State} {anchor : Place} {final : Slot}
    (live : s.live = t.live)
    (contents : ∀ p, s.at (swapIndex anchor (.free final) p) = t.at (swapIndex anchor (.free final) p))
    (locks : ∀ j, s.free j = .locked ↔ t.free j = .locked) : s = t := by
  refine state_eq_of_at_and_locks live (fun p => ?_) locks
  let swap := Permutation.swap anchor (.free final)
  have out := contents (swap.backward p)
  change s.at (swap.forward (swap.backward p)) = t.at (swap.forward (swap.backward p)) at out
  simpa only [swap.forward_backward] using out

private theorem project_fixed_locks {s raw : State} {d : Dragon} {final : Slot} {anchor : Place}
    (same_locks : ∀ j, raw.free j = .locked ↔ s.free j = .locked) (j : Slot) :
    (project raw d final anchor).free j = .locked ↔ (project s d final anchor).free j = .locked := by
  simp only [project_locks, same_locks]

private theorem drag_without_anchor {s : State} {d : Dragon} {final : Slot} {anchor src dst : Place}
    (hop : BufferHop src dst) {moving remain : List Card}
    (singleton : s.at anchor = [.dragon d]) (source : src ≠ anchor)
    (shape : s.at src = moving ++ remain) (run : isRun moving = true) (drop : canDrop s dst moving) :
    let raw := dragRaw s src dst moving remain
    raw.at anchor = [.dragon d] ∧ DragReplay (project s d final anchor) (project raw d final anchor) := by
  let raw := dragRaw s src dst moving remain
  have target : dst ≠ anchor := by
    intro eq
    exact drop_forbids_dragon_support drop d (eq.symm ▸ singleton)
  have retained : raw.at anchor = [.dragon d] :=
    (drag_at_other _ _ _ _ _ _ (Ne.symm source) (Ne.symm target)).trans singleton
  have original_locks := drag_locks s src dst moving remain
  have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
  refine ⟨retained, ?_⟩
  by_cases dropped : .dragon d ∈ moving
  · have only_dragon := run_with_dragon_is_singleton run dropped
    apply Or.inl
    apply swap_contents_eq (anchor := anchor) (final := final) (by simp [project, dragRaw])
    · intro p
      rw [project_at_swapped retained, project_at_swapped singleton]
      by_cases at_src : p = src
      · subst p
        rw [drag_at_src hop shape nonempty, shape, List.filter_append, only_dragon]
        simp [keepCard]
      · by_cases into : p = dst
        · subst p
          rw [drag_at_dst hop drop, List.filter_append, only_dragon]
          simp [keepCard]
        · rw [drag_at_other _ _ _ _ _ _ at_src into]
    · exact project_fixed_locks original_locks
  · let ps := bufferPlace final anchor src
    let pd := bufferPlace final anchor dst
    let shadow := project s d final anchor
    obtain ⟨replayed⟩ := mapped_hop (final := final) hop source target
    have shadow_shape : shadow.at ps = moving ++ remain.filter (keepCard d) := by
      rw [project_at source, shape, List.filter_append, filter_keeps_run dropped]
    have shadow_drop : canDrop shadow pd moving := mapped_drop target drop
    let replayRaw := dragRaw shadow ps pd moving (remain.filter (keepCard d))
    have identical : project raw d final anchor = replayRaw := by
      apply swap_contents_eq (anchor := anchor) (final := final)
        (by simp [project, raw, replayRaw, dragRaw, shadow])
      · intro p
        rw [project_at_swapped retained]
        by_cases at_src : p = src
        · subst p
          rw [drag_at_src hop shape nonempty, buffer_swap source, drag_at_src replayed shadow_shape nonempty]
        · by_cases into : p = dst
          · subst p
            rw [drag_at_dst hop drop, List.filter_append, filter_keeps_run dropped, buffer_swap target,
              drag_at_dst replayed shadow_drop, project_at target]
          · have mapped_from : swapIndex anchor (.free final) p ≠ ps := by
              change _ ≠ bufferPlace final anchor src
              rw [← buffer_swap source]
              exact fun eq => at_src ((Permutation.swap anchor (.free final)).forward_eq_iff p src |>.mp eq)
            have mapped_into : swapIndex anchor (.free final) p ≠ pd := by
              change _ ≠ bufferPlace final anchor dst
              rw [← buffer_swap target]
              exact fun eq => into ((Permutation.swap anchor (.free final)).forward_eq_iff p dst |>.mp eq)
            rw [drag_at_other _ _ _ _ _ _ at_src into,
              drag_at_other _ _ _ _ _ _ mapped_from mapped_into, project_at_swapped singleton]
      · intro j
        exact (project_fixed_locks original_locks j).trans (drag_locks _ _ _ _ _ _).symm
    exact .inr ⟨ps, pd, replayed, moving.length, identical ▸ drag_apply replayed shadow_shape run shadow_drop⟩

private theorem hop_action_eq {src dst : Place} (hop : BufferHop src dst) :
    hop.action = dragAction hop 1 := by cases hop <;> rfl

private theorem move_anchor {s : State} {d : Dragon} {final : Slot} {src dst : Place} (hop : BufferHop src dst)
    (singleton : s.at src = [.dragon d]) (drop : canDrop s dst [.dragon d])
    (open_final : s.free final ≠ .locked) :
    let raw := dragRaw s src dst [.dragon d] []
    raw.at dst = [.dragon d] ∧ DragReplay (project s d final src) (project raw d final dst) := by
  let raw := dragRaw s src dst [.dragon d] []
  have shape : s.at src = [.dragon d] ++ [] := singleton
  have originally_empty : BufferEmpty s dst := by
    cases dst with
    | col i =>
      obtain ⟨bottom, last, legal⟩ := drop
      have same : bottom = .dragon d := by simpa using last.symm
      subst bottom
      cases h : s.cols i with
      | nil => exact h
      | cons card tail => simp [h, accepts, canStack] at legal
    | free j => exact drop.2
  have empty_at : s.at dst = [] := by cases dst <;> simp_all [BufferEmpty, State.at, FreeCell.cards]
  have raw_dst : raw.at dst = [.dragon d] := by
    rw [drag_at_dst hop drop, empty_at]
    rfl
  have raw_src : raw.at src = [] := drag_at_src hop shape (by simp)
  have still_open : raw.free final ≠ .locked := fun h => open_final ((drag_locks _ _ _ _ _ _).mp h)
  let shadow := project s d final src
  have same_buffer : (raw.at (.free final)).filter (keepCard d) = shadow.at src := by
    rw [project_at_physical]
    by_cases at_src : src = .free final
    · rw [← at_src, raw_src, ite_eq_left rfl]
      rfl
    · rw [ite_eq_right at_src, ite_eq_left rfl]
      by_cases at_dst : dst = .free final
      · rw [← at_dst, raw_dst, empty_at]
        simp [keepCard]
      · rw [drag_at_other _ _ _ _ _ _ (Ne.symm at_src) (Ne.symm at_dst)]
  have shadow_empty_dst : shadow.at dst = [] := by
    rw [project_at_physical, ite_eq_right (Ne.symm (hop_ne hop)), empty_at]
    split <;> rfl
  have shadow_size : (shadow.at src).length ≤ 1 := by
    rw [project_at_physical]
    by_cases same : src = .free final
    · simp [same]
    · simp only [ite_eq_right same]
      refine Nat.le_trans (List.length_filter_le _ _) ?_
      cases h : s.free final <;> simp [State.at, h, FreeCell.cards]
  have simulated : ∃ u, DragReplay shadow u ∧ u.at src = [] ∧ u.at dst = shadow.at src ∧
      u.live = shadow.live ∧ (∀ p, p ≠ src → p ≠ dst → u.at p = shadow.at p) ∧
      ∀ j, u.free j = .locked ↔ shadow.free j = .locked := by
    by_cases into_final : dst = .free final
    · have empty_src : shadow.at src = [] := by rw [← same_buffer, ← into_final, raw_dst]; simp [keepCard]
      exact ⟨shadow, .inl rfl, empty_src, shadow_empty_dst.trans empty_src.symm,
        rfl, fun _ _ _ => rfl, fun _ => Iff.rfl⟩
    · have projected_empty : BufferEmpty shadow dst := by
        cases dst with
        | col i => exact shadow_empty_dst
        | free j =>
          apply free_empty_of_no_cards shadow_empty_dst
          have neq : j ≠ final := fun eq => into_final (congrArg Place.free eq)
          have empty : s.free j = .empty := originally_empty
          simp [shadow, project_locks, neq, hop_ne hop, empty]
      obtain ⟨u, left, arrived, replayed, mode, frame, locks⟩ := hop.replay shadow_size projected_empty
      refine ⟨u, ?_, left, arrived, mode, frame, locks⟩
      by_cases empty : shadow.at src = []
      · exact .inl (by simpa [empty] using replayed)
      · exact .inr ⟨src, dst, hop, 1, by simpa [empty, ← hop_action_eq] using replayed⟩
  obtain ⟨u, replay, left, arrived, mode, frame, locks⟩ := simulated
  have raw_shadow_locks (j : Slot) :
      (project raw d final dst).free j = .locked ↔ shadow.free j = .locked := by
    simp only [shadow, project_locks]
    by_cases source : src = .free j
    · have occupied : s.free j ≠ .locked := by
        intro h
        rw [source] at singleton
        simp [State.at, h, FreeCell.cards] at singleton
      have after_open : raw.free j ≠ .locked := fun h => occupied ((drag_locks _ _ _ _ _ _).mp h)
      have target : dst ≠ .free j := fun eq => hop_ne hop (source.trans eq.symm)
      simp [source, target, open_final, after_open]
    · by_cases target : dst = .free j
      · have before_empty : s.free j = .empty := by rw [target] at originally_empty; exact originally_empty
        simp [source, target, still_open, before_empty]
      · simp only [ite_eq_right source, ite_eq_right target, raw, drag_locks]
  have eq : project raw d final dst = u := by
    apply state_eq_of_at_and_locks
    · simpa [project, raw, dragRaw, shadow] using mode.symm
    · intro p
      rw [project_at_physical]
      by_cases final_slot : p = .free final
      · subst p
        have locked : u.free final = .locked := (locks final).mpr (project_locked _ _ _ _)
        simp [State.at, FreeCell.cards, locked]
      · rw [ite_eq_right final_slot]
        by_cases at_src : p = src
        · subst p
          rw [ite_eq_right (hop_ne hop), raw_src, left]
          rfl
        · by_cases into : p = dst
          · subst p
            rw [ite_eq_left rfl, arrived, same_buffer]
          · rw [ite_eq_right into, frame _ at_src into, project_at_physical, ite_eq_right final_slot,
              ite_eq_right at_src, drag_at_other _ _ _ _ _ _ at_src into]
    · exact fun j => (raw_shadow_locks j).trans (locks j).symm
  exact ⟨raw_dst, eq.symm ▸ replay⟩

private theorem project_raw_drag {s raw : State} {d : Dragon} {final : Slot} {anchor src dst : Place}
    (hop : BufferHop src dst) (n : Nat) (singleton : s.at anchor = [.dragon d])
    (open_final : s.free final ≠ .locked) (edge : applyAction s (dragAction hop n) = some raw) :
    ∃ nextAnchor, raw.at nextAnchor = [.dragon d] ∧
      DragReplay (project s d final anchor) (project raw d final nextAnchor) := by
  obtain ⟨moving, remain, shape, run, drop, rfl, _⟩ := drag_decompose hop n edge
  by_cases source : src = anchor
  · subst anchor
    cases moving with
    | nil => simp [isRun] at run
    | cons first rest =>
      rw [singleton, List.cons_append] at shape
      obtain ⟨first_eq, empty⟩ := List.cons.inj shape
      obtain ⟨rfl, rfl⟩ := List.append_eq_nil_iff.mp empty.symm
      subst first
      exact ⟨dst, move_anchor hop singleton drop open_final⟩
  · exact ⟨anchor, drag_without_anchor hop singleton source shape run drop⟩

theorem Sim.replay_drag {d : Dragon} {final : Slot} {anchor src dst : Place} {s t shadow : State}
    (coupled : Sim d final anchor s shadow) (hop : BufferHop src dst) (n : Nat)
    (open_final : s.free final ≠ .locked) (edge : step s (dragAction hop n) = some t) :
    ∃ next nextAnchor, (next = shadow ∨ ∃ a, step shadow a = some next) ∧
      Sim d final nextAnchor t next := by
  cases raw : applyAction s (dragAction hop n) with
  | none => simp [step, raw] at edge
  | some u =>
    have outcome : autoReduce u = t := by simpa [step, raw] using edge
    obtain ⟨nextAnchor, retained, replay⟩ := project_raw_drag hop n coupled.singleton open_final raw
    obtain ⟨still, autos⟩ := project_autoSteps (final := final) retained (autoReduce_spec u).1
    rw [outcome] at still autos
    let next := autoReduce (project u d final nextAnchor)
    have related : Sim d final nextAnchor t next := ⟨still, autoReduce_eq_of_steps autos⟩
    refine ⟨next, nextAnchor, ?_, related⟩
    rw [coupled.projected]
    rcases replay with identical | ⟨fromPlace, toPlace, replayHop, length, move⟩
    · exact .inl (congrArg autoReduce identical)
    · rcases normalize_drag replayHop length move with skipped | moved
      · exact .inl skipped.symm
      · exact .inr moved

end Shenzhen.CollectionReplay
