import Shenzhen.Collection.HomeReplay
import Shenzhen.Collection.OtherCollection
import Shenzhen.Collection.DragReplay

namespace Shenzhen

section SafeCollection

private theorem collect_cleared_eligible (s : State) (d : Dragon) (slot : Slot)
    (eligible : collectionSlot s d slot = true) :
    (if s.free slot = .hold (.dragon d) then FreeCell.empty else s.free slot) = .empty := by
  simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at eligible
  rcases eligible with h | h <;> simp [h]

/-- Eligible choices differ only in which of two cleared cells becomes locked. -/
theorem collect_slots_reindex (s : State) (d : Dragon) (i j : Slot)
    (hi : collectionSlot s d i = true) (hj : collectionSlot s d j = true) :
    (collectDragons s d i).reindex (Permutation.identity Col) (Permutation.swap i j) =
      collectDragons s d j := by
  simp only [State.reindex, collectDragons, Permutation.identity, Permutation.swap,
    State.mk.injEq, id_eq, true_and, and_true]
  funext k
  by_cases ij : i = j
  · subst j
    by_cases at_i : k = i <;> simp [swapIndex, at_i]
  · have ji := Ne.symm ij
    by_cases at_i : k = i
    · subst k
      simp [swapIndex, ij, ji, collect_cleared_eligible s d i hi, collect_cleared_eligible s d j hj]
    · by_cases at_j : k = j
      · subst k
        simp [swapIndex, ji]
      · simp [swapIndex, at_i, at_j]

theorem collect_steps_same_distance {s : State} {d : Dragon} {i j : Slot} {t u : State}
    (hi : collectionSlot s d i = true) (hj : collectionSlot s d j = true)
    (first : step s (.collect d i) = some t) (second : step s (.collect d j) = some u) (n : Nat) :
    WinsIn t n ↔ WinsIn u n := by
  by_cases ready : (exposedCount s (.dragon d) == 4) = true
  · have ti : autoReduce (collectDragons s d i) = t := by simpa [step, applyAction, ready, hi] using first
    have uj : autoReduce (collectDragons s d j) = u := by simpa [step, applyAction, ready, hj] using second
    rw [← ti, ← uj, ← collect_slots_reindex s d i j hi hj, autoReduce_reindex, winsIn_reindex_iff]
  · simp [step, applyAction, ready] at first

theorem occupied_collection_keeps_eligible_slots (s : State) (d : Dragon) (slot : Slot)
    (occupied : s.free slot = .hold (.dragon d)) (other : Dragon) (ne : other ≠ d)
    (i : Slot) (was_eligible : collectionSlot s other i = true) :
    collectionSlot (collectDragons s d slot) other i = true := by
  simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at was_eligible ⊢
  have diff : i ≠ slot := by
    intro eq
    subst i
    rw [occupied] at was_eligible
    rcases was_eligible with bad | bad
    · contradiction
    · exact ne ((Card.dragon.inj (FreeCell.hold.inj bad)).symm)
  rcases was_eligible with empty | holds
  · left
    simp [collectDragons, diff, empty]
  · right
    simp [collectDragons, diff, holds, ne]

/-- B1 in the endgame with one dragon group and all four copies exposed. -/
theorem b1_only_group_optimal {s t : State} {d : Dragon} {slot : Slot} {n : Nat}
    (valid : ValidState s) (only : ∀ c ∈ s.cards, c = .dragon d)
    (collected : step s (.collect d slot) = some t) (win : WinsIn s n) :
    ∃ m, m ≤ n ∧ 1 ≤ m ∧ WinsIn t (m - 1) := by
  have guard : exposedCount s (.dragon d) = 4 ∧ collectionSlot s d slot = true := by
    simp only [step, applyAction] at collected
    split at collected
    · rename_i h
      simpa only [Bool.and_eq_true, beq_iff_eq] using h
    · contradiction
  have goal : isGoal (collectDragons s d slot) := by
    unfold isGoal
    apply List.eq_nil_iff_forall_not_mem.mpr
    intro c h
    have hd := only c ((collected_cards_sublist s d slot guard.2).subset h)
    subst c
    exact collected_dragon_absent s d slot (valid.2.2.1 d) guard.1 guard.2 h
  have goal_t : isGoal t := by
    have eq : autoReduce (collectDragons s d slot) = t := by
      simpa [step, applyAction, guard.1, guard.2] using collected
    rw [← eq, autoReduce_of_stable]
    · exact goal
    · intro p
      have empty : (collectDragons s d slot).at p = [] := by
        cases shape : (collectDragons s d slot).at p with
        | nil => rfl
        | cons c rest =>
          have hm : c ∈ (collectDragons s d slot).cards :=
            List.mem_flatMap_of_mem (mem_places p) (show c ∈ (collectDragons s d slot).at p by simp [shape])
          simp [isGoal] at goal
          rw [goal] at hm
          cases hm
      simp [readyAt, State.top, empty]
  refine ⟨1, ?_, Nat.le_refl _, WinsIn.done goal_t⟩
  cases win with
  | move _ _ => omega
  | done done =>
    simp [isGoal] at done
    have no_top : ∀ p, s.top p ≠ some (.dragon d) := by
      intro p top
      have hm := top_mem_cards top
      simp [done] at hm
    have zero : exposedCount s (.dragon d) = 0 := by
      unfold exposedCount
      rw [show (fun p => s.top p == some (.dragon d)) = (fun _ => false) by
        funext p
        simp [no_top p]]
      decide
    omega

end SafeCollection

section CollectionBuffer

theorem dragons_survive_autoSteps {s t : State} (path : AutoSteps s t) (d : Dragon)
    (present : Card.dragon d ∈ s.cards) : Card.dragon d ∈ t.cards := by
  induction path with
  | refl => exact present
  | step edge _ ih =>
    cases edge with
    | pop p ready =>
      refine ih (mem_pop_of_other_card _ p (.dragon d) ?_ present)
      intro top
      simp [readyAt, top, autoReady] at ready

/-- If a step removes the last copy of the tracked color, its raw effect
    is collection. A replay can charge early collection to this effect. -/
theorem dragon_survives_or_collected {s t : State} {a : Action} {d : Dragon}
    (edge : step s a = some t) (present : Card.dragon d ∈ s.cards) :
    Card.dragon d ∈ t.cards ∨ ∃ slot, step s (.collect d slot) = some t := by
  cases raw : applyAction s a with
  | none => simp [step, raw] at edge
  | some u =>
    have eq : autoReduce u = t := by simpa [step, raw] using edge
    rw [← eq]
    cases applyAction_effect raw with
    | home p suit rank top =>
      exact .inl (dragons_survive_autoSteps (autoReduce_spec _).1 d
        (mem_pop_of_other_card s p (.dragon d) (by simp [top]) present))
    | collect color j exposed legal =>
      by_cases same : d = color
      · subst color
        exact .inr ⟨j, by simp [step, applyAction, exposed, legal]⟩
      · exact .inl (dragons_survive_autoSteps (autoReduce_spec _).1 d
          ((collected_keeps_other s color d j same legal).mpr present))
    | transfer _ src dst diff moving rest _ splitSrc leave arrive frame =>
      apply Or.inl
      apply dragons_survive_autoSteps (autoReduce_spec _).1 d
      apply List.count_pos_iff.mp
      rw [count_conserved_by_transfer diff moving rest splitSrc leave arrive frame]
      exact List.count_pos_iff.mpr present

/-- The one-action case of B1 needs no replay: the winning action must
    already have the effect of collecting this color. -/
theorem b1_one_step_optimal {s t : State} {d : Dragon} {slot : Slot}
    (occupied : s.free slot = .hold (.dragon d))
    (early : step s (.collect d slot) = some t) (win : WinsIn s 1) : WinsIn t 0 := by
  have present : Card.dragon d ∈ s.cards := by
    apply top_mem_cards (p := .free slot)
    simp [State.top, State.at, occupied, FreeCell.cards]
  have eligible {j : Slot} {u : State} (edge : step s (.collect d j) = some u) :
      collectionSlot s d j = true := by
    simp only [step, applyAction] at edge
    split at edge
    · exact (Bool.and_eq_true_iff.mp ‹_ = true›).2
    · contradiction
  cases win with
  | move edge suffix =>
    cases suffix with
    | done goal =>
      rcases dragon_survives_or_collected edge present with remains | ⟨j, collected⟩
      · simp [isGoal] at goal
        simp [goal] at remains
      · exact (collect_steps_same_distance (eligible early) (eligible collected) early collected 0).mpr
          (.done goal)

end CollectionBuffer

namespace CollectionReplay

def play (s : State) : List Action → Option State
  | [] => some s
  | a :: rest => (step s a).bind (fun t => play t rest)

theorem winsIn_of_play (s : State) (route : List Action)
    (win : (play s route).map State.cards = some []) : WinsIn s route.length := by
  induction route generalizing s with
  | nil =>
    exact .done (by simpa [play, isGoal] using win)
  | cons action rest ih =>
    cases edge : step s action with
    | none => simp [play, edge] at win
    | some next =>
      exact .move edge (ih next (by simpa [play, edge] using win))

/-- Split a winning route into its prefix, the collection effect, and its
    suffix. The collection effect uses exactly one manual action. -/
theorem split_at_collection {s : State} {d : Dragon} {n : Nat}
    (present : Card.dragon d ∈ s.cards) (win : WinsIn s n) :
    ∃ initial : List Action, ∃ before after : State, ∃ slot : Slot, ∃ remaining : Nat,
      play s initial = some before ∧ step before (.collect d slot) = some after ∧
      WinsIn after remaining ∧ initial.length + 1 + remaining = n := by
  induction win with
  | done goal =>
    unfold isGoal at goal
    rw [goal] at present
    cases present
  | @move origin next action remaining edge suffix ih =>
    rcases dragon_survives_or_collected edge present with survives | ⟨slot, collected⟩
    · obtain ⟨initial, before, after, slot, rest, played, collect, wins, length⟩ := ih survives
      exact ⟨action :: initial, before, after, slot, rest, by simp [play, edge, played],
        collect, wins, by simp only [List.length_cons]; omega⟩
    · exact ⟨[], origin, next, slot, remaining, rfl, collected, suffix, by simp; omega⟩

private theorem pop_keeps_lock {s : State} {j : Slot} (locked : s.free j = .locked) (p : Place) :
    (s.pop p).free j = .locked := by
  cases p with
  | col i => exact locked
  | free k =>
    by_cases same : j = k
    · subst k
      simp [State.pop, State.setFree, locked]
    · simp [State.pop, State.setFree, same, locked]

private theorem autoSteps_keep_lock {s t : State} {j : Slot} (path : AutoSteps s t)
    (locked : s.free j = .locked) : t.free j = .locked := by
  induction path with
  | refl => exact locked
  | step edge _ ih =>
    cases edge with
    | pop p ready => exact ih (pop_keeps_lock locked p)

private theorem manual_keeps_lock {s raw : State} {a : Action} {j : Slot}
    (edge : applyAction s a = some raw) (locked : s.free j = .locked) :
    raw.free j = .locked := by
  cases a with
  | collect d slot =>
    simp only [applyAction] at edge
    split at edge
    · cases edge
      by_cases same : j = slot
      · simp [collectDragons, same]
      · simp [collectDragons, same, locked]
    · contradiction
  | toHomeCol i =>
    obtain ⟨_, _, _, _, _, rfl⟩ := home_shape edge
    exact pop_keeps_lock locked (.col i)
  | toHomeFree i =>
    obtain ⟨_, _, _, _, _, rfl⟩ := home_shape edge
    exact pop_keeps_lock locked (.free i)
  | colToCol src dst n =>
    cases last : ((s.cols src).take n).getLast? with
    | none => simp [applyAction, last] at edge
    | some bottom =>
      simp only [applyAction, last, bind, Option.bind] at edge
      split at edge
      · cases edge
        exact locked
      · contradiction
  | colToFree src dst =>
    cases top : s.top (.col src) with
    | none => simp [applyAction, top] at edge
    | some card =>
      simp only [applyAction, top, bind, Option.bind] at edge
      split at edge
      · rename_i empty
        cases edge
        have different : j ≠ dst := by
          intro eq
          subst dst
          simp [locked] at empty
        simp [State.setFree, different, State.pop, State.setCol, locked]
      · contradiction
  | freeToCol src dst =>
    cases top : s.top (.free src) with
    | none => simp [applyAction, top] at edge
    | some card =>
      simp only [applyAction, top, bind, Option.bind] at edge
      split at edge
      · cases edge
        exact pop_keeps_lock locked (.free src)
      · contradiction

theorem step_keeps_lock {s t : State} {a : Action} {j : Slot}
    (edge : step s a = some t) (locked : s.free j = .locked) : t.free j = .locked := by
  cases raw : applyAction s a with
  | none => simp [step, raw] at edge
  | some u =>
    have result : t = autoReduce u := by simpa [step, raw] using edge.symm
    rw [result]
    exact autoSteps_keep_lock (autoReduce_spec u).1 (manual_keeps_lock raw locked)

theorem play_keeps_lock {s t : State} {route : List Action} {j : Slot}
    (played : play s route = some t) (locked : s.free j = .locked) : t.free j = .locked := by
  induction route generalizing s with
  | nil =>
    have eq := Option.some.inj played
    exact eq ▸ locked
  | cons a rest ih =>
    cases edge : step s a with
    | none => simp [play, edge] at played
    | some next => exact ih (by simpa [play, edge] using played) (step_keeps_lock edge locked)

/-- Replay a manual action using at most one shadow action while the
    original route's future lock is usable. -/
def StepReplay (allowed : Action → Prop) (d : Dragon) (final : Slot) : Prop :=
    ∀ {s t shadow : State} {anchor : Place} {a : Action}, allowed a → DragonLimit s → Stable s →
      Sim d final anchor s shadow → step s a = some t → t.free final ≠ .locked →
      ∃ next nextAnchor, (next = shadow ∨ ∃ move, step shadow move = some next) ∧
        Sim d final nextAnchor t next

theorem Sim.replay_prefix {allowed : Action → Prop} {d : Dragon} {final : Slot}
    {s before shadow : State} {anchor : Place} {initial : List Action} {remaining : Nat}
    (replay : StepReplay allowed d final) (limit : DragonLimit s) (stable : Stable s)
    (coupled : Sim d final anchor s shadow) (permit : ∀ a ∈ initial, allowed a)
    (played : play s initial = some before) (open_final : before.free final ≠ .locked)
    (suffix : ∀ {coupledShadow : State} {endAnchor : Place}, DragonLimit before →
      Sim d final endAnchor before coupledShadow → WinsIn coupledShadow remaining) :
    ∃ manual, manual ≤ initial.length + remaining ∧ WinsIn shadow manual := by
  induction initial generalizing s shadow anchor with
  | nil =>
    have eq := Option.some.inj played
    subst before
    exact ⟨remaining, by simp, suffix limit coupled⟩
  | cons a rest ih =>
    cases edge : step s a with
    | none => simp [play, edge] at played
    | some next =>
      have tail : play next rest = some before := by simpa [play, edge] using played
      have next_open : next.free final ≠ .locked := fun locked => open_final (play_keeps_lock tail locked)
      have next_stable : Stable next := by
        cases raw : applyAction s a with
        | none => simp [step, raw] at edge
        | some t =>
          have outcome : autoReduce t = next := by simpa [step, raw] using edge
          rw [← outcome]
          exact (autoReduce_spec t).2
      obtain ⟨nextShadow, nextAnchor, action, coupledNext⟩ :=
        replay (permit a List.mem_cons_self) limit stable coupled edge next_open
      obtain ⟨used, bound, win⟩ :=
        ih (limit_step limit edge) next_stable coupledNext
          (fun b mem => permit b (List.mem_cons_of_mem a mem)) tail
      rcases action with same | ⟨action, moved⟩
      · exact ⟨used, by simp only [List.length_cons]; omega, same ▸ win⟩
      · exact ⟨used + 1, by simp only [List.length_cons]; omega, .move moved win⟩

theorem b1_of_prefix_replay {s early before after : State} {d : Dragon} {held final : Slot}
    {initial : List Action} {remaining : Nat} {allowed : Action → Prop}
    (valid : ValidState s) (stable : Stable s) (occupied : s.free held = .hold (.dragon d))
    (first : step s (.collect d held) = some early) (played : play s initial = some before)
    (collect : step before (.collect d final) = some after) (win : WinsIn after remaining)
    (permit : ∀ a ∈ initial, allowed a) (replay : StepReplay allowed d final) :
    ∃ m ≤ initial.length + 1 + remaining, 1 ≤ m ∧ WinsIn early (m - 1) := by
  have open_final : before.free final ≠ .locked := by
    intro locked
    simp [step, applyAction, collectionSlot, locked] at collect
  obtain ⟨manual, bound, result⟩ := (Sim.initial occupied valid first final).replay_prefix
    replay valid.2.2.1 stable permit played open_final
    (fun limit sim => sim.settle limit collect ▸ win)
  refine ⟨manual + 1, by omega, by omega, ?_⟩
  exact (winsIn_reindex_iff _ _ _ _).mp result

private theorem autoSteps_cards_subset {s t : State} (path : AutoSteps s t) :
    ∀ c ∈ t.cards, c ∈ s.cards := by
  induction path with
  | refl => exact fun _ mem => mem
  | step edge _ ih =>
    cases edge with
    | pop p _ => exact fun c mem => (pop_cards_sublist _ p).subset (ih c mem)

private theorem collect_step_effect {s t : State} {d : Dragon} {slot : Slot}
    (edge : step s (.collect d slot) = some t) :
    exposedCount s (.dragon d) = 4 ∧ collectionSlot s d slot = true ∧
      t = autoReduce (collectDragons s d slot) := by
  simp only [step, applyAction] at edge
  split at edge
  · rename_i guard
    obtain ⟨exposed, legal⟩ := Bool.and_eq_true_iff.mp guard
    exact ⟨beq_iff_eq.mp exposed, legal, by simpa using edge.symm⟩
  · contradiction

private theorem collect_step_removes_dragon {s t : State} {d : Dragon} {slot : Slot}
    (limit : DragonLimit s) (edge : step s (.collect d slot) = some t) : .dragon d ∉ t.cards := by
  obtain ⟨exposed, legal, rfl⟩ := collect_step_effect edge
  exact fun mem => collected_dragon_absent s d slot (limit d) exposed legal
    (autoSteps_cards_subset (autoReduce_spec _).1 _ mem)

theorem split_at_first_collection {s : State} {d : Dragon} {n : Nat} (limit : DragonLimit s)
    (present : Card.dragon d ∈ s.cards) (win : WinsIn s n) :
    ∃ initial : List Action, ∃ before after : State, ∃ slot : Slot, ∃ remaining : Nat,
      play s initial = some before ∧ step before (.collect d slot) = some after ∧
      WinsIn after remaining ∧ initial.length + 1 + remaining = n ∧
      ∀ a ∈ initial, ∀ j, a ≠ .collect d j := by
  induction win with
  | done goal =>
    unfold isGoal at goal
    rw [goal] at present
    cases present
  | @move origin next action remaining edge suffix ih =>
    rcases dragon_survives_or_collected edge present with survives | ⟨slot, collected⟩
    · have other : ∀ j, action ≠ .collect d j := by
        intro j eq
        subst action
        exact collect_step_removes_dragon limit edge survives
      obtain ⟨initial, before, after, slot, rest, played, collect, wins, length, avoids⟩ :=
        ih (limit_step limit edge) survives
      refine ⟨action :: initial, before, after, slot, rest, by simp [play, edge, played],
        collect, wins, by simp only [List.length_cons]; omega, ?_⟩
      intro a mem
      rcases List.mem_cons.mp mem with rfl | tail
      · exact other
      · exact avoids a tail
    · exact ⟨[], origin, next, slot, remaining, rfl, collected, suffix, by simp; omega, by simp⟩

private theorem drag_columns_distinct {s t : State} {src dst : Col} {n : Nat}
    (edge : step s (.colToCol src dst n) = some t) : src ≠ dst := by
  intro same
  subst dst
  cases last : ((s.cols src).take n).getLast? <;> simp [step, applyAction, last] at edge

theorem replay_before_collection (d : Dragon) (final : Slot) :
    StepReplay (fun a => ∀ j, a ≠ .collect d j) d final := by
  intro s t shadow anchor a allowed limit _ coupled edge open_after
  have open_before : s.free final ≠ .locked := fun locked => open_after (step_keeps_lock edge locked)
  cases a with
  | collect e slot =>
    have different : e ≠ d := by
      intro eq
      subst e
      exact allowed slot rfl
    have other_slot : slot ≠ final := by
      intro eq
      subst slot
      obtain ⟨_, _, outcome⟩ := collect_step_effect edge
      apply open_after
      rw [outcome]
      exact autoSteps_keep_lock (autoReduce_spec _).1 (by simp [collectDragons])
    obtain ⟨next, performed, related⟩ := coupled.replay_other_collect limit different other_slot edge
    exact ⟨next, anchor, .inr ⟨_, performed⟩, related⟩
  | toHomeCol i =>
    obtain ⟨next, moved, related⟩ := coupled.replay_home (p := .col i) edge
    exact ⟨next, anchor, moved, related⟩
  | toHomeFree j =>
    obtain ⟨next, moved, related⟩ := coupled.replay_home (p := .free j) edge
    exact ⟨next, anchor, moved, related⟩
  | colToCol src dst n =>
    exact coupled.replay_drag (.colToCol (drag_columns_distinct edge)) n open_before edge
  | colToFree src dst =>
    exact coupled.replay_drag (.colToFree src dst) 1 open_before edge
  | freeToCol src dst =>
    exact coupled.replay_drag (.freeToCol src dst) 1 open_before edge

end CollectionReplay

/-- Collecting a fully exposed dragon group into a slot already holding
    that dragon preserves the optimal number of manual actions. -/
theorem b1_optimal {s t : State} {d : Dragon} {slot : Slot} {n : Nat}
    (valid : ValidState s) (stable : Stable s) (occupied : s.free slot = .hold (.dragon d))
    (collected : step s (.collect d slot) = some t) (win : WinsIn s n) :
    ∃ m ≤ n, 1 ≤ m ∧ WinsIn t (m - 1) := by
  have present : Card.dragon d ∈ s.cards := by
    apply top_mem_cards (p := .free slot)
    simp [State.top, State.at, occupied, FreeCell.cards]
  obtain ⟨initial, before, after, final, remaining, prefix_play, collect, suffix, cost, avoids⟩ :=
    CollectionReplay.split_at_first_collection valid.2.2.1 present win
  rw [← cost]
  exact CollectionReplay.b1_of_prefix_replay valid stable occupied collected prefix_play collect suffix
    avoids (CollectionReplay.replay_before_collection d final)

theorem b1_winnable {s t : State} {d : Dragon} {slot : Slot}
    (valid : ValidState s) (stable : Stable s) (occupied : s.free slot = .hold (.dragon d))
    (collected : step s (.collect d slot) = some t) (win : ∃ n, WinsIn s n) :
    ∃ m, WinsIn t m := by
  obtain ⟨n, route⟩ := win
  obtain ⟨m, _, _, shortened⟩ := b1_optimal valid stable occupied collected route
  exact ⟨m - 1, shortened⟩

end Shenzhen
