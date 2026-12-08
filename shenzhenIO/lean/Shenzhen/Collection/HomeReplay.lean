import Shenzhen.Collection.Projection

namespace Shenzhen.CollectionReplay

theorem home_shape {s raw : State} {p : Place} (moved : applyHome s p = some raw) :
    ∃ suit rank, s.top p = some (.num suit rank) ∧ s.live = true ∧
      points rank = lowest s suit ∧ raw = s.pop p := by
  unfold applyHome at moved
  cases top : s.top p with
  | none => simp [top] at moved
  | some card =>
    cases card with
    | dragon | flower => simp [top] at moved
    | num suit rank =>
      simp only [top] at moved
      split at moved
      · rename_i guard
        obtain ⟨live, lowest⟩ : s.live = true ∧ points rank = lowest s suit := by
          simpa only [Bool.and_eq_true_iff, decide_eq_true_eq] using guard
        exact ⟨suit, rank, rfl, live, lowest, (Option.some.inj moved).symm⟩
      · contradiction

private theorem home_of_subset {s t : State} {q : Place} {suit : Suit} {rank : Rank}
    (live : s.live = true) (mode : t.live = s.live) (lowest : points rank = lowest s suit)
    (subset : ∀ c ∈ t.cards, c ∈ s.cards) (top : t.top q = some (.num suit rank)) :
    applyHome t q = some (t.pop q) := by
  have before : Shenzhen.lowest s suit ≤ Shenzhen.lowest t suit := by
    apply (le_lowestIn_iff _ suit _ (lowestIn_le_ten suit _)).mpr
    intro r present
    exact lowest_le_of_mem (subset _ present)
  have present := lowest_le_of_mem (top_mem_cards top)
  have new_lowest : points rank = Shenzhen.lowest t suit := by omega
  simp [applyHome, top, mode, live, new_lowest]

/-- An explicit foundation move can still be made after an unrelated
    automatic pop. If that pop is the foundation card, the move is saved. -/
private theorem home_along_autoSteps {s t raw : State} {p : Place}
    (trace : AutoSteps s t) (home : applyHome s p = some raw) :
    autoReduce t = autoReduce raw ∨
      ∃ result, applyHome t p = some result ∧ autoReduce result = autoReduce raw := by
  induction trace generalizing raw with
  | refl => exact .inr ⟨raw, home, rfl⟩
  | @step origin mid last edge remaining ih =>
    cases edge with
    | pop changed ready =>
      obtain ⟨suit, rank, top, live, low, rfl⟩ := home_shape home
      by_cases same : p = changed
      · subst changed
        exact .inl (autoReduce_eq_of_steps remaining).symm
      · have other_top : (origin.pop changed).top p = origin.top p :=
          congrArg List.head? (pop_at_other origin changed p same)
        have next_home := home_of_subset live (pop_live origin changed) low
          (fun _ mem => (pop_cards_sublist origin changed).subset mem) (other_top.trans top)
        have same_normal : autoReduce ((origin.pop changed).pop p) = autoReduce (origin.pop p) := by
          rw [pop_comm origin changed p (Ne.symm same)]
          exact (autoReduce_pop_eq _ changed
            (readyAt_pop_other origin p changed (Ne.symm same) ready)).symm
        rcases ih next_home with skipped | ⟨result, next_move, reduced⟩
        · exact .inl (skipped.trans same_normal)
        · exact .inr ⟨result, next_move, reduced.trans same_normal⟩

def homeAction : Place → Action
  | .col i => .toHomeCol i
  | .free j => .toHomeFree j

private theorem step_homeAction (s : State) (p : Place) :
    step s (homeAction p) = (applyHome s p).map autoReduce := by
  cases p <;> rfl

theorem Sim.replay_home {d : Dragon} {final : Slot} {anchor p : Place} {s t shadow : State}
    (coupled : Sim d final anchor s shadow) (home : step s (homeAction p) = some t) :
    ∃ next, (next = shadow ∨ ∃ a, step shadow a = some next) ∧ Sim d final anchor t next := by
  rw [step_homeAction] at home
  cases raw : applyHome s p with
  | none => simp [raw] at home
  | some intermediate =>
    have normalized : t = autoReduce intermediate := by simpa [raw] using home.symm
    obtain ⟨suit, rank, top, live, low, rfl⟩ := home_shape raw
    have not_anchor : p ≠ anchor := by
      intro same
      subst p
      simp [State.top, coupled.singleton] at top
    have not_dragon : Card.num suit rank ≠ .dragon d := by simp
    let projected := project s d final anchor
    let source := bufferPlace final anchor p
    have projected_move : applyHome projected source =
        some (project (s.pop p) d final anchor) := by
      rw [project_pop top not_dragon not_anchor]
      exact home_of_subset live rfl low (project_card_subset s d final anchor)
        (project_top top not_dragon not_anchor)
    have still := (pop_at_other s p anchor (Ne.symm not_anchor)).trans coupled.singleton
    rw [normalized]
    obtain ⟨remaining, autos⟩ := project_autoSteps (final := final) still (autoReduce_spec _).1
    have same_normal := autoReduce_eq_of_steps autos
    rcases home_along_autoSteps (autoReduce_spec projected).1 projected_move with
      skipped | ⟨result, applied, reduced⟩
    · exact ⟨shadow, .inl rfl, remaining, coupled.projected.trans (by
        simpa only [autoReduce_idem] using skipped.trans same_normal)⟩
    · refine ⟨autoReduce result, .inr ⟨homeAction source, ?_⟩, remaining, reduced.trans same_normal⟩
      rw [coupled.projected, step_homeAction, applied]
      rfl

end Shenzhen.CollectionReplay
