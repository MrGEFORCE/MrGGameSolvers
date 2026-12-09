import Shenzhen.PartialOrder

/-! State-keyed transposition dominance for predecessor-sensitive POR.
The vertices below are already quotient (canonical) *macro* states.
The rank belongs to the edge, not to the numbered column. -/
namespace Shenzhen.GraphSearchTT
universe u
variable {V : Type u}

/-- A labeled edge: source, destination, positive manual cost, invariant rank. -/
abbrev Edge (V : Type u) := V → V → Nat → Nat → Prop

/-- Histories are deliberately absent from `V`. Costs count original manual steps. -/
inductive Path (E : Edge V) (start : V) : V → Nat → Prop
  | nil : Path E start start 0
  | snoc {s t d w r} : Path E start s d → E s t w r → Path E start t (d + w)

/-- A vertex is represented at a cost no higher than this bound. -/
def Covered (A : V → Nat → Prop) (v : V) (n : Nat) : Prop :=
  ∃ d, A v d ∧ d ≤ n

/-- If the winner of an equal-g collision suppresses an edge, it must exhibit
an alternative *actual macro path*, ending in a strictly better-ranked edge. -/
def Superior (E : Edge V) (start t : V) (budget rank : Nat) : Prop :=
  ∃ x g c k, Path E start x g ∧ E x t c k ∧ g + c ≤ budget ∧ rank < k

/-- Local obligation for a completed/settled search within its budget. If an
admissible bound cuts nodes beyond the budget, this is needed only for relevant
edges within that budget, not for all reachable states. -/
def Expansion (E : Edge V) (start : V) (A : V → Nat → Prop) (bound : Nat) : Prop :=
  ∀ {s t g w r}, A s g → E s t w r → g + w ≤ bound →
    Covered A t (g + w) ∨ Superior E start t (g + w) r

/-- Local way to supply the `Superior` certificate: let the concrete stored
predecessor have cost `g` followed by macro edge `a` of cost `u`. After the
swap, BOTH alternative legs must be real quotient macro edges; the final rank
must increase and the combined cost must not increase. No state is required to
remember the rejected history in its TT key. -/
theorem superior_of_square {E : Edge V} {start p mid t : V}
    {g u w r c₁ c₂ k₁ k₂ : Nat}
    (pre : Path E start p g) (first : E p mid c₁ k₁) (last : E mid t c₂ k₂)
    (same : c₁ + c₂ ≤ u + w) (larger : r < k₂) :
    Superior E start t ((g + u) + w) r :=
  ⟨mid, g + c₁, c₂, k₂, .snoc pre first, last, by omega, larger⟩

private theorem close_last {E : Edge V} {start : V} {A : V → Nat → Prop}
    {bound cap : Nat}
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : Expansion E start A bound)
    (n : Nat) (inBound : n ≤ bound)
    (smaller : ∀ {v d}, d < n → Path E start v d → Covered A v d) :
    ∀ {v t d w r}, Path E start v d → E v t w r → d + w ≤ n → Covered A t n := by
  have aux (k : Nat) : ∀ {v t d w r}, cap - r = k → Path E start v d →
      E v t w r → d + w ≤ n → Covered A t n := by
    induction k using Nat.strongRecOn with
    | ind k ih =>
      intro v t d w r hk pre edge cost
      have pos := positive edge
      obtain ⟨g, active, cheap⟩ := smaller (v := v) (d := d) (by omega) pre
      rcases expand active edge (by omega) with ⟨f, got, le⟩ | alt
      · exact ⟨f, got, by omega⟩
      · obtain ⟨x, g', c, k', hist, last, total, greater⟩ := alt
        have hi := bounded last
        exact ih (cap-k') (by omega) rfl hist last (by omega)
  intro v t d w r pre edge cost
  exact aux (cap-r) rfl pre edge cost

/-- Every state reachable within the cost budget is represented no later
than its unpruned cost, even under arbitrary equal-cost TT tie winners.
Proof: induction on total cost; amongst equal budgets the rank of the
incoming final edge can increase only a bounded number of times.
A path of admitted moves need not be globally lexicographically sorted. -/
theorem covers_all_paths {E : Edge V} {start : V} {A : V → Nat → Prop}
    {bound cap : Nat} (initial : Covered A start 0)
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : Expansion E start A bound) :
    ∀ {v n}, Path E start v n → n ≤ bound → Covered A v n := by
  intro v n
  induction n using Nat.strongRecOn generalizing v with
  | ind n ih =>
    intro route within
    cases route with
    | nil => exact initial
    | @snoc s t d w r pre edge =>
      apply close_last positive bounded expand (d+w) within _ pre edge (Nat.le_refl _)
      intro x j h path
      exact ih j h path (by omega)

/-- In particular, the table contains an *equal* cost label on any shortest
path's endpoint (not just an arbitrary smaller number). No hashes or C++ code
are trusted by this theorem: `witness` demands genuine histories for labels. -/
theorem exact_at_optimum {E : Edge V} {start target : V} {A : V → Nat → Prop}
    {n bound cap : Nat} (initial : Covered A start 0)
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : Expansion E start A bound)
    (witness : ∀ {v g}, A v g → Path E start v g)
    (win : Path E start target n) (within : n ≤ bound)
    (minimum : ∀ d, Path E start target d → n ≤ d) : A target n := by
  obtain ⟨g, seen, h⟩ := covers_all_paths initial positive bounded expand win within
  have lower := minimum g (witness seen)
  have eq : g = n := by omega
  simpa [eq] using seen

end Shenzhen.GraphSearchTT

namespace Shenzhen.GraphSearchTT
universe u
variable {V : Type u}

/-- The budget-relevant states are exactly the prefixes of feasible routes
to the requested goal predicate. A timeout or RAM stop is not an exhaustive
search and is intentionally not modeled as a certificate. -/
def Relevant (E : Edge V) (Goal : V → Prop) (B : Nat) (s : V) (g : Nat) : Prop :=
  ∃ t k, Goal t ∧ Path E s t k ∧ g + k ≤ B

theorem Relevant.cheaper {E : Edge V} {Goal : V → Prop} {B g d s}
    (ok : Relevant E Goal B s d) (le : g ≤ d) : Relevant E Goal B s g := by
  obtain ⟨t,k,goal,rest,cost⟩ := ok
  exact ⟨t,k,goal,rest,by omega⟩

theorem Path.join {E : Edge V} {u v w : V} {a b : Nat}
    (first : Path E u v a) (second : Path E v w b) : Path E u w (a+b) := by
  induction second with
  | nil => simpa using first
  | snoc _ edge ih => simpa only [Nat.add_assoc] using ih.snoc edge

theorem Relevant.before {E : Edge V} {Goal : V → Prop} {B g w r s t}
    (ok : Relevant E Goal B t (g+w)) (edge : E s t w r) :
    Relevant E Goal B s g := by
  obtain ⟨v,k,goal,rest,cost⟩ := ok
  have one : Path E s t w := by simpa using (Path.nil (E := E) (start := s)).snoc edge
  exact ⟨v,w+k,goal,one.join rest,by omega⟩

/-- An actual completed bounded A* need not settle states with no winning
completion in budget. This weaker contract asks the local obligation only on
useful extensions. Any admissible `h` gives `g+h ≤ B` on those states. -/
def GoalExpansion (E : Edge V) (start : V) (Goal : V → Prop)
    (A : V → Nat → Prop) (bound : Nat) : Prop :=
  ∀ {s t g w r}, A s g → E s t w r → Relevant E Goal bound t (g+w) →
    Covered A t (g+w) ∨ Superior E start t (g+w) r

theorem relevant_not_cut {E : Edge V} {Goal : V → Prop} {h : V → Nat} {B g s}
    (admissible : ∀ {s t d}, Goal t → Path E s t d → h s ≤ d)
    (ok : Relevant E Goal B s g) : g + h s ≤ B := by
  obtain ⟨t,d,goal,rest,cost⟩ := ok
  have lower := admissible goal rest
  omega

private theorem close_relevant_last {E : Edge V} {start : V} {A : V → Nat → Prop}
    {bound cap : Nat} {Goal : V → Prop}
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : GoalExpansion E start Goal A bound) (n : Nat)
    (smaller : ∀ {v d}, d < n → Path E start v d → Relevant E Goal bound v d →
        Covered A v d) :
    ∀ {v t d w r}, Path E start v d → E v t w r → d+w ≤ n →
      Relevant E Goal bound t n → Covered A t n := by
  have aux (k : Nat) : ∀ {v t d w r}, cap-r = k → Path E start v d →
      E v t w r → d+w ≤ n → Relevant E Goal bound t n → Covered A t n := by
    induction k using Nat.strongRecOn with
    | ind k ih =>
      intro v t d w r hk pre edge cost useful
      have pos := positive edge
      obtain ⟨g,active,cheap⟩ :=
        smaller (by omega) pre ((useful.cheaper cost).before edge)
      rcases expand active edge (useful.cheaper (by omega)) with ⟨f,got,le⟩ | alt
      · exact ⟨f,got,by omega⟩
      · obtain ⟨x,g',c,k',hist,last,total,greater⟩ := alt
        have hi := bounded last
        exact ih (cap-k') (by omega) rfl hist last (by omega) useful
  intro v t d w r pre edge cost useful
  exact aux (cap-r) rfl pre edge cost useful

/-- Maximal-last-edge argument with admissible A* stopping/branch-and-bound:
every prefix of a winning route in budget is covered. In particular, set
`bound = incumbent-1` when proving no strictly shorter solution exists. -/
theorem covers_winning_prefix {E : Edge V} {start : V} {A : V → Nat → Prop}
    {bound cap : Nat} {Goal : V → Prop} (initial : Covered A start 0)
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : GoalExpansion E start Goal A bound) :
    ∀ {v n}, Path E start v n → Relevant E Goal bound v n → Covered A v n := by
  intro v n
  induction n using Nat.strongRecOn generalizing v with
  | ind n ih =>
    intro route ok
    cases route with
    | nil => exact initial
    | @snoc s t d w r pre edge =>
      apply close_relevant_last positive bounded expand (d+w) _ pre edge (Nat.le_refl _) ok
      intro x j h path useful
      exact ih j h path useful

theorem covers_goal {E : Edge V} {start target : V} {A : V → Nat → Prop}
    {bound cap n : Nat} {Goal : V → Prop} (initial : Covered A start 0)
    (positive : ∀ {s t w r}, E s t w r → 0 < w)
    (bounded : ∀ {s t w r}, E s t w r → r ≤ cap)
    (expand : GoalExpansion E start Goal A bound)
    (p : Path E start target n) (done : Goal target) (within : n ≤ bound) :
    Covered A target n :=
  covers_winning_prefix initial positive bounded expand p ⟨target,0,done,.nil,by omega⟩

end Shenzhen.GraphSearchTT

namespace Shenzhen.GraphSearchTT.FiniteAudit

def same (s t : State) : Bool :=
  decide ((∀ i, s.cols i = t.cols i) ∧ (∀ j, s.free j = t.free j) ∧ s.live = t.live)

theorem eq_of_same {s t : State} (h : same s t = true) : s = t := by
  simp only [same, decide_eq_true_eq] at h
  obtain ⟨hc, hf, hl⟩ := h
  cases s; cases t
  cases funext hc; cases funext hf; cases hl
  rfl

theorem same_step {s t : State} {a : Action}
    (h : (step s a).any (same t) = true) : step s a = some t := by
  cases e : step s a with
  | none => simp [e] at h
  | some x =>
    simp only [e, Option.any_some] at h
    rw [eq_of_same h]

def allMoves (s : State) : List Action :=
  let cs := List.finRange 8
  let js := List.finRange 3
  (cs.map .toHomeCol) ++ (js.map .toHomeFree) ++
  ([Dragon.bai, .fa, .zh].flatMap fun d => js.map (.collect d)) ++
  (cs.flatMap fun i => js.map (.colToFree i)) ++
  (js.flatMap fun j => cs.map (.freeToCol j)) ++
  (cs.flatMap fun i => cs.flatMap fun j =>
    (List.range ((s.cols i).length + 1)).map (.colToCol i j))

theorem legal_listed {s t : State} {a : Action} (legal : step s a = some t) :
    a ∈ allMoves s := by
  cases a with
  | collect d j => cases d <;> simp [allMoves]
  | toHomeCol i => simp [allMoves]
  | toHomeFree j => simp [allMoves]
  | colToFree i j => simp [allMoves]
  | freeToCol j i => simp [allMoves]
  | colToCol i j n =>
    have size : n ≤ (s.cols i).length := by
      apply Classical.byContradiction
      intro notLe
      have big : (s.cols i).length < n := by omega
      have neq : (s.cols i).length ≠ n := by omega
      cases last : ((s.cols i).take n).getLast? <;>
        simp [step, applyAction, last, Nat.min_eq_right (Nat.le_of_lt big), neq] at legal
    simp [allMoves]
    exact ⟨i,j,n,by omega,rfl,rfl,rfl⟩


/-- A finite, complete two-ply audit for a chosen equal-depth tie policy.
The caller supplies the first-arrival permission predicate. The result covers
all legal second moves, including manual home, dragon collection and each
legal run length; quotienting equal columns or slots can only remove edges. -/
def noTwo (start : State) (permit : State → Action → Bool) : Bool :=
  (allMoves start).all fun a => match step start a with
    | none => true
    | some x => (allMoves x).all fun b =>
        !(permit x b && (step x b).any (fun y => y.cards.isEmpty))

theorem two_guard_rejected {start x y : State} {a b : Action} {permit : State → Action → Bool}
    (audit : noTwo start permit = true)
    (first : step start a = some x) (second : step x b = some y) (won : isGoal y) :
    permit x b = false := by
  have checked := List.all_eq_true.mp audit a (legal_listed first)
  simp only [first] at checked
  have h := List.all_eq_true.mp checked b (legal_listed second)
  simpa [second, show y.cards = [] from won] using h
end Shenzhen.GraphSearchTT.FiniteAudit

