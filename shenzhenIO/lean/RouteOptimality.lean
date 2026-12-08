import Lean

namespace ShenzhenRoute

variable {State Action : Type}

/-- Each call to `step` makes one manual move and resolves its automatic moves. -/
def replay (step : State → Action → Option State) :
    State → List Action → Option State
  | state, [] => some state
  | state, action :: rest =>
    match step state action with
    | none => none
    | some next => replay step next rest

def Wins (step : State → Action → Option State) (goal : State → Prop)
    (start : State) (route : List Action) : Prop :=
  ∃ finish, replay step start route = some finish ∧ goal finish

def Optimal (step : State → Action → Option State) (goal : State → Prop)
    (start : State) (route : List Action) : Prop :=
  Wins step goal start route ∧
    ∀ other, Wins step goal start other → route.length ≤ other.length

theorem lowerBound_le_length
    (step : State → Action → Option State) (goal : State → Prop)
    (lowerBound : State → Nat)
    (goal_zero : ∀ state, goal state → lowerBound state = 0)
    (step_bound : ∀ state action next, step state action = some next →
      lowerBound state ≤ lowerBound next + 1)
    (route : List Action) (start : State) (wins : Wins step goal start route) :
    lowerBound start ≤ route.length := by
  induction route generalizing start with
  | nil =>
    obtain ⟨finish, hr, hg⟩ := wins
    have heq : start = finish := by simpa [replay] using hr
    subst finish
    calc
      lowerBound start = 0 := goal_zero start hg
      _ ≤ ([] : List Action).length := Nat.zero_le _
  | cons action rest ih =>
    obtain ⟨finish, hr, hg⟩ := wins
    cases hs : step start action with
    | none => simp [replay, hs] at hr
    | some next =>
      have tail_wins : Wins step goal next rest :=
        ⟨finish, by simpa [replay, hs] using hr, hg⟩
      have tail_bound := ih next tail_wins
      simpa only [List.length_cons] using
        Nat.le_trans (step_bound start action next hs) (Nat.succ_le_succ tail_bound)

/-- A winning route that attains a certified lower bound is shortest. -/
theorem optimal_of_tight_lowerBound
    (step : State → Action → Option State) (goal : State → Prop)
    (lowerBound : State → Nat)
    (goal_zero : ∀ state, goal state → lowerBound state = 0)
    (step_bound : ∀ state action next, step state action = some next →
      lowerBound state ≤ lowerBound next + 1)
    (start : State) (route : List Action) (wins : Wins step goal start route)
    (tight : lowerBound start = route.length) : Optimal step goal start route := by
  refine ⟨wins, ?_⟩
  intro other other_wins
  rw [← tight]
  exact lowerBound_le_length step goal lowerBound goal_zero step_bound other start other_wins

namespace DragonEndgame

/-- In an endgame with only dragons left, the abstraction tracks the number of groups. -/
inductive Move where
  | relocate
  | collect

/-- Relocations leave the count alone. One collection can remove one group. -/
def step : Nat → Move → Option Nat
  | groups, .relocate => some groups
  | 0, .collect => none
  | n + 1, .collect => some n

def cleared (groups : Nat) : Prop := groups = 0

theorem step_bound (groups : Nat) (move : Move) (next : Nat)
    (h : step groups move = some next) : groups ≤ next + 1 := by
  cases move with
  | relocate =>
    have heq : groups = next := by simpa [step] using h
    omega
  | collect =>
    cases groups with
    | zero => exact Nat.zero_le _
    | succ n =>
      have heq : n = next := by simpa [step] using h
      omega

/-- With two exposed groups and two free cells, both collections are available. -/
theorem two_collections_are_optimal :
    Optimal step cleared 2 [Move.collect, Move.collect] := by
  apply optimal_of_tight_lowerBound step cleared id
  · intro groups h
    exact h
  · exact step_bound
  · exact ⟨0, rfl, rfl⟩
  · rfl

end DragonEndgame
end ShenzhenRoute
