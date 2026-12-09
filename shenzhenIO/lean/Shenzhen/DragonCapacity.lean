import Shenzhen.Collection.Drag
import Shenzhen.Collection.HomeReplay

namespace Shenzhen

open CollectionReplay

def lockedSlots (s : State) : Nat :=
  sumAt (List.finRange 3) (fun j => if s.free j = .locked then 1 else 0)

def dragonCapacity (s : State) : Nat := dragonGroups s + lockedSlots s

private theorem lockedSlots_congr {s t : State} (same : ∀ j, t.free j = .locked ↔ s.free j = .locked) :
    lockedSlots t = lockedSlots s := by
  unfold lockedSlots sumAt
  congr 1
  apply List.map_congr_left
  intro j _
  by_cases locked : s.free j = .locked
  · simp [locked, (same j).mpr locked]
  · have after : t.free j ≠ .locked := fun h => locked ((same j).mp h)
    simp [locked, after]

private theorem lockedSlots_pop (s : State) (p : Place) : lockedSlots (s.pop p) = lockedSlots s := by
  rw [pop_eq_writeAt]
  exact lockedSlots_congr (writeAt_lock _ _ _)

private theorem lockedSlots_collect (s : State) (d : Dragon) (slot : Slot)
    (legal : collectionSlot s d slot = true) : lockedSlots (collectDragons s d slot) = lockedSlots s + 1 := by
  have wasOpen : s.free slot ≠ .locked := by
    intro h
    simp [collectionSlot, h] at legal
  have rest : ∀ j, j ≠ slot →
      ((collectDragons s d slot).free j = .locked ↔ s.free j = .locked) := by
    intro j other
    by_cases h : s.free j = .hold (.dragon d) <;> simp [collectDragons, h, other]
  unfold lockedSlots
  rw [sumAt_split (List.mem_finRange slot), sumAt_split (List.mem_finRange slot)]
  have unchanged : (sumAt ((List.finRange 3).erase slot) fun j =>
      if (collectDragons s d slot).free j = .locked then 1 else 0) =
      sumAt ((List.finRange 3).erase slot) (fun j => if s.free j = .locked then 1 else 0) := by
    unfold sumAt
    congr 1
    apply List.map_congr_left
    intro j hj
    have other : j ≠ slot := fun eq => (List.nodup_finRange 3).not_mem_erase (eq ▸ hj)
    by_cases locked : s.free j = .locked
    · simp [locked, (rest j other).mpr locked]
    · have after : (collectDragons s d slot).free j ≠ .locked := fun h => locked ((rest j other).mp h)
      simp [locked, after]
  have locked : (collectDragons s d slot).free slot = .locked := by simp [collectDragons]
  rw [unchanged]
  simp [locked, wasOpen, Nat.add_comm]

private theorem groups_pop_number {s : State} {p : Place} {suit : Suit} {rank : Rank}
    (top : s.top p = some (.num suit rank)) : dragonGroups (s.pop p) = dragonGroups s := by
  unfold dragonGroups
  apply List.countP_congr
  intro d _
  simp only [List.contains_iff_mem]
  exact ⟨fun mem => (pop_cards_sublist s p).subset mem,
    mem_pop_of_other_card s p (.dragon d) (by simp [top])⟩

private theorem capacity_drag {s raw : State} {src dst : Place} (hop : BufferHop src dst)
    (n : Nat) (edge : applyAction s (dragAction hop n) = some raw) :
    dragonCapacity raw = dragonCapacity s := by
  obtain ⟨moving, remain, shape, run, drop, rfl, _⟩ := drag_decompose hop n edge
  have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
  have groups := groups_eq_of_count_eq (fun d => drag_count_eq hop shape nonempty drop (.dragon d))
  simp only [dragonCapacity, groups, lockedSlots_congr (drag_locks s src dst moving remain)]

private theorem capacity_manual {s raw : State} {a : Action} (limit : DragonLimit s)
    (edge : applyAction s a = some raw) : dragonCapacity raw = dragonCapacity s := by
  cases a with
  | collect d slot =>
    simp only [applyAction] at edge
    split at edge
    · rename_i guard
      cases edge
      obtain ⟨exposed, legal⟩ := Bool.and_eq_true_iff.mp guard
      have groups := collect_drops_one_dragon_group s d slot (limit d) (beq_iff_eq.mp exposed) legal
      simp only [dragonCapacity, lockedSlots_collect _ _ _ legal]
      omega
    · contradiction
  | toHomeCol i =>
    obtain ⟨_, _, top, _, _, rfl⟩ := home_shape edge
    simp only [dragonCapacity, groups_pop_number top, lockedSlots_pop]
  | toHomeFree j =>
    obtain ⟨_, _, top, _, _, rfl⟩ := home_shape edge
    simp only [dragonCapacity, groups_pop_number top, lockedSlots_pop]
  | colToCol i j n =>
    have distinct : i ≠ j := by
      intro same
      subst j
      cases last : ((s.cols i).take n).getLast? <;> simp [applyAction, last] at edge
    exact capacity_drag (.colToCol distinct) n edge
  | colToFree i j => exact capacity_drag (.colToFree i j) 1 edge
  | freeToCol j i => exact capacity_drag (.freeToCol j i) 1 edge

private theorem capacity_autoSteps {s t : State} (trace : AutoSteps s t) :
    dragonCapacity t = dragonCapacity s := by
  induction trace with
  | refl => rfl
  | step edge _ ih =>
    rw [ih]
    cases edge with
    | pop p ready => simp only [dragonCapacity, auto_pop_keeps_dragon_groups _ _ ready, lockedSlots_pop]

/-- Only a collection changes the two counts, using exactly one slot to
    remove exactly one dragon group. -/
theorem dragonCapacity_step {s t : State} {a : Action} (limit : DragonLimit s)
    (edge : step s a = some t) : dragonCapacity t = dragonCapacity s := by
  cases manual : applyAction s a with
  | none => simp [step, manual] at edge
  | some raw =>
    have outcome : autoReduce raw = t := by simpa [step, manual] using edge
    rw [← outcome, capacity_autoSteps (autoReduce_spec raw).1]
    exact capacity_manual limit manual

theorem dragonCapacity_le_slots_of_win {s : State} {n : Nat}
    (limit : DragonLimit s) (win : WinsIn s n) : dragonCapacity s ≤ 3 := by
  induction win with
  | @done s goal =>
    have groups : dragonGroups s = 0 := by simp [dragonGroups, show s.cards = [] from goal] <;> decide
    rw [dragonCapacity, groups, Nat.zero_add]
    have atMost := sumAt_mono (xs := List.finRange 3)
      (f := fun i => if s.free i = .locked then 1 else 0) (g := fun _ => 1)
      (fun i _ => by split <;> decide)
    exact atMost
  | move edge _ ih =>
    rw [← dragonCapacity_step limit edge]
    exact ih (limit_step limit edge)

theorem no_win_of_dragon_capacity {s : State} {n : Nat} (valid : ValidState s)
    (over : 3 < dragonCapacity s) : ¬ WinsIn s n :=
  fun win => Nat.not_lt_of_ge (dragonCapacity_le_slots_of_win valid.2.2.1 win) over

end Shenzhen
