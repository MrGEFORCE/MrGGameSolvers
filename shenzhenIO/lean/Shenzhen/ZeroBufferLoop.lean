import Shenzhen.ZeroBufferSaturation

namespace Shenzhen.ZeroBuffer

private def columnSize (b : Barrier) : Nat :=
  ((List.finRange 8).map fun i => (b.cols i).length).sum

private theorem sum_le_at {before after : Col → Nat} (cols : List Col)
    (le : ∀ i, after i ≤ before i) : (cols.map after).sum ≤ (cols.map before).sum := by
  induction cols with
  | nil => simp
  | cons i rest ih =>
    simpa using Nat.add_le_add (le i) ih

private theorem sum_lt_at {before after : Col → Nat} {cols : List Col} {i : Col}
    (le : ∀ j, after j ≤ before j) (mem : i ∈ cols) (lt : after i < before i) :
    (cols.map after).sum < (cols.map before).sum := by
  obtain ⟨left, right, rfl⟩ := List.append_of_mem mem
  have first := sum_le_at left le
  have last := sum_le_at right le
  simp only [List.map_append, List.map_cons, List.sum_append_nat, List.sum_cons]
  omega

private theorem trim_size (b : Barrier) (i : Col) (n : Nat) :
    columnSize (trimColumn b i n) ≤ columnSize b ∧
      (n ≠ 0 → (b.cols i).drop n ≠ [] → columnSize (trimColumn b i n) < columnSize b) := by
  have le (j : Col) : ((trimColumn b i n).cols j).length ≤ (b.cols j).length := by
    by_cases same : j = i <;> simp [trimColumn, same]
  refine ⟨sum_le_at (List.finRange 8) le, ?_⟩
  intro positive remaining
  apply sum_lt_at le (List.mem_finRange i)
  have length := List.length_pos_iff.mpr remaining
  simp only [List.length_drop] at length
  simp only [trimColumn, ↓reduceIte, List.length_drop]
  omega

private theorem scan_size {todo : List Col} {ready : Dragon → Bool} {b next : Barrier}
    {first last : Bool} (scan : todo.foldlM (trimOne ready) (b, first) = some (next, last)) :
    columnSize next ≤ columnSize b ∧
      (last = true → first = true ∨ columnSize next < columnSize b) := by
  induction todo generalizing b first with
  | nil =>
    simp [List.foldlM] at scan
    simp [scan.1, scan.2]
  | cons i rest ih =>
    let n := trimCount b ready (b.cols i)
    by_cases empty : (b.cols i).drop n = []
    · simp [trimOne, n, empty] at scan
    · have tail : rest.foldlM (trimOne ready) (trimColumn b i n, first || n != 0) =
          some (next, last) := by simpa [trimOne, n, empty] using scan
      obtain ⟨tail_le, tail_lt⟩ := ih tail
      obtain ⟨trim_le, trim_lt⟩ := trim_size b i n
      refine ⟨Nat.le_trans tail_le trim_le, ?_⟩
      intro changed
      rcases tail_lt changed with marked | decreased
      · rcases Bool.or_eq_true_iff.mp marked with first_marked | trimmed
        · exact .inl first_marked
        · exact .inr (Nat.lt_of_le_of_lt tail_le (trim_lt (by simpa using trimmed) empty))
      · exact .inr (Nat.lt_of_lt_of_le decreased trim_le)

private theorem round_decreases {b next : Barrier} (round : relaxRound b = some (next, true)) :
    columnSize next < columnSize b := by
  unfold relaxRound at round
  dsimp only at round
  split at round
  · contradiction
  · have progress := (scan_size round).2 rfl
    exact progress.resolve_left (by decide)

/-- The do-while scan needs no fuel or certificate check. A marked pass
    strictly shortens the remaining tableau. -/
def saturateUntilStop (b : Barrier) : Option Barrier :=
  match _h : relaxRound b with
  | none => none
  | some (next, false) => some next
  | some (next, true) => saturateUntilStop next
termination_by columnSize b
decreasing_by exact round_decreases _h

theorem saturateUntilStop_spec {b next : Barrier} (result : saturateUntilStop b = some next) :
    Saturates b next := by
  rw [saturateUntilStop] at result
  split at result
  · contradiction
  · rename_i fixed round
    have same : fixed = next := Option.some.inj result
    subst fixed
    exact .stalled round
  · rename_i mid round
    exact .advances round (saturateUntilStop_spec result)
termination_by columnSize b
decreasing_by
  apply round_decreases
  assumption

theorem saturateUntilStop_closed_covers {s : State} {next : Barrier}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : saturateUntilStop (initialBarrier s) = some next) : Closed next ∧ Covers next s :=
  saturates_closed_covers valid noEmpty (saturateUntilStop_spec result)

theorem saturateUntilStop_no_win {s : State} {next : Barrier}
    (valid : ValidState s) (noEmpty : hasEmptySlot s = false)
    (result : saturateUntilStop (initialBarrier s) = some next) (n : Nat) : ¬ WinsIn s n := by
  obtain ⟨closed, covers⟩ := saturateUntilStop_closed_covers valid noEmpty result
  exact no_win_of_closed_barrier closed covers

end Shenzhen.ZeroBuffer
