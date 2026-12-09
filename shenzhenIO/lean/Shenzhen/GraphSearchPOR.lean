import Shenzhen.GraphSearchTT

/-!
# Weighted macro edges for graph-search partial-order reduction

This module concerns the real Shenzhen `step`. A search vertex is reached *after*
automatic moves and charged B1 commits. The edge label is the initiating manual
action, not the last forced collection. A locally omitted edge needs an
equal-cost two-edge replacement into the very same state (or exact orbit key)
with a strictly larger final label rank. Equal-rank pairs are never suppressed.

The cheap concrete test below is deliberately conservative: neither order may
force a B1 commit in its middle. Commits at the join need not be excluded.
The theorem does not assume that a hash fingerprint implies board equality.
-/

namespace Shenzhen.GraphSearchPOR

/-- A certified B1 step. The chosen destination need not be the occupied
    slot: the C++ collector chooses a canonical eligible slot. -/
structure B1Commit (s t : State) : Prop where
  witness : ∃ d held chosen, ValidState s ∧ Stable s ∧
    s.free held = .hold (.dragon d) ∧ step s (.collect d chosen) = some t

theorem B1Commit.shrink {s t : State} {n : Nat} (commit : B1Commit s t)
    (win : WinsIn s n) : ∃ k, 1 + k ≤ n ∧ WinsIn t k := by
  obtain ⟨d, held, chosen, valid, stable, occupied, edge⟩ := commit.witness
  have guard : exposedCount s (.dragon d) = 4 ∧ collectionSlot s d chosen = true := by
    simp only [step, applyAction] at edge
    split at edge
    · rename_i h
      simpa using h
    · contradiction
  have allowed : collectionSlot s d held = true := by simp [collectionSlot, occupied]
  let early := autoReduce (collectDragons s d held)
  have earlyEdge : step s (.collect d held) = some early := by
    simp [step, applyAction, guard.1, allowed, early]
  obtain ⟨m, bound, pos, wins⟩ := b1_optimal valid stable occupied earlyEdge win
  exact ⟨m-1, by omega, (collect_steps_same_distance allowed guard.2 earlyEdge edge _).mp wins⟩

theorem B1Commit.replay {s t : State} {n : Nat} (commit : B1Commit s t)
    (win : WinsIn t n) : WinsIn s (n+1) := by
  obtain ⟨_, _, _, _, _, _, edge⟩ := commit.witness
  exact .move edge win

/-- Never count the initial auto-reduce as manual work. One constructor for
    each committed collection, exactly as in `child_g = g + 1 + n_comm`. -/
inductive B1Chain : State → State → Nat → Prop where
  | stop (s) : B1Chain s s 0
  | next {s t u k} : B1Commit s t → B1Chain t u k → B1Chain s u (k+1)

theorem B1Chain.zero {s t : State} (h : B1Chain s t 0) : s = t := by cases h; rfl

theorem B1Chain.shrink {s t : State} {k n : Nat} (h : B1Chain s t k)
    (win : WinsIn s n) : ∃ m, k + m ≤ n ∧ WinsIn t m := by
  induction h generalizing n with
  | stop => exact ⟨n, by omega, win⟩
  | next first _ ih =>
    obtain ⟨m, le, tail⟩ := first.shrink win
    obtain ⟨r, le', done⟩ := ih tail
    exact ⟨r, by omega, done⟩

theorem B1Chain.replay {s t : State} {k n : Nat} (h : B1Chain s t k)
    (win : WinsIn t n) : WinsIn s (k+n) := by
  induction h with
  | stop => simpa using win
  | next first rest ih =>
    exact (by simpa [Nat.succ_add, Nat.add_assoc, Nat.add_comm, Nat.add_left_comm] using
      first.replay (ih win))

/-- Interface for a deterministic reducer. Each returned chain must be
    justified by the actual legal occupied-dragon group and cost. Completeness
    even allows stopping before the fixpoint; it is not necessary to assume
    that every such choice coincides with an oracle for optimal actions. -/
structure Normalizer where
  run : State → State × Nat
  certified : ∀ s, B1Chain s (run s).1 (run s).2

theorem Normalizer.zero_eq (N : Normalizer) {s : State} (z : (N.run s).2 = 0) :
    (N.run s).1 = s :=
  (B1Chain.zero (z ▸ N.certified s)).symm

/-- Input state is already auto-reduced, e.g. an initial stable state or the
    result of `step`. Accounts for B1 commits at the root as well. -/
theorem Normalizer.budget_iff (N : Normalizer) (s : State) (budget : Nat) :
    (∃ n ≤ budget, WinsIn s n) ↔
      ∃ k, (N.run s).2 + k ≤ budget ∧ WinsIn (N.run s).1 k := by
  constructor
  · rintro ⟨n, le, win⟩
    obtain ⟨k, bound, tail⟩ := (N.certified s).shrink win
    exact ⟨k, Nat.le_trans bound le, tail⟩
  · rintro ⟨k, bound, tail⟩
    exact ⟨_, bound, (N.certified s).replay tail⟩

/-- The full graph tests all legal manual actions. For a reduced *native*
    generator, its own completeness modulo board symmetry is a separate
    contract. `swapGate` checks the native alternate actions are generated. -/
def Edge (N : Normalizer) (emit : State → Action → Bool)
    (s : State) (a : Action) (t : State) (cost : Nat) : Prop :=
  ∃ u, emit s a = true ∧ step s a = some u ∧ (N.run u).1 = t ∧ cost = 1 + (N.run u).2

theorem Edge.positive {N emit s a t cost} (h : Edge N emit s a t cost) : 0 < cost := by
  obtain ⟨_, _, _, _, rfl⟩ := h
  omega

theorem Edge.replay {N emit s a t cost n} (h : Edge N emit s a t cost) (w : WinsIn t n) :
    WinsIn s (cost+n) := by
  obtain ⟨u, _, st, rfl, rfl⟩ := h
  simpa [Nat.add_assoc, Nat.add_comm, Nat.add_left_comm] using
    WinsIn.move st ((N.certified u).replay w)

inductive MacroWin (N : Normalizer) (emit : State → Action → Bool) : State → Nat → Prop where
  | done {s} : isGoal s → MacroWin N emit s 0
  | move {s t a cost n} : Edge N emit s a t cost → MacroWin N emit t n → MacroWin N emit s (cost+n)

theorem MacroWin.replay {N emit s n} (h : MacroWin N emit s n) : WinsIn s n := by
  induction h with
  | done goal => exact .done goal
  | move edge _ ih => exact edge.replay ih

/-- Every ordinary solution has a legal macro solution of no greater cost.
    The reverse inclusion is exact-cost. Thus both have the same optimum. -/
theorem macro_complete (N : Normalizer) {s : State} {n : Nat} (win : WinsIn s n) :
    ∃ k ≤ n, MacroWin N (fun _ _ => true) s k := by
  induction n using Nat.strongRecOn generalizing s with
  | ind n ih =>
    cases win with
    | done h => exact ⟨0, by omega, .done h⟩
    | @move _ u a n st tail =>
      obtain ⟨m, bound, tail'⟩ := (N.certified u).shrink tail
      obtain ⟨k, le, path⟩ := ih m (by omega) tail'
      refine ⟨_, ?_, .move (a := a) (t := (N.run u).1) (cost := 1+(N.run u).2)
        ⟨u, rfl, st, rfl, rfl⟩ path⟩
      omega

def FullWithin (N : Normalizer) (s : State) (n : Nat) : Prop :=
  ∃ k ≤ n, MacroWin N (fun _ _ => true) s k

theorem fullWithin_iff (N : Normalizer) (s : State) (n : Nat) :
    FullWithin N s n ↔ ∃ k ≤ n, WinsIn s k := by
  constructor
  · rintro ⟨k, le, w⟩; exact ⟨k, le, w.replay⟩
  · rintro ⟨k, le, w⟩
    obtain ⟨m, less, path⟩ := macro_complete N w
    exact ⟨m, Nat.le_trans less le, path⟩

/-- Orbit equality means actual relabelings, not a 128-bit hash match. -/
def SameBoard (s t : State) : Prop :=
  ∃ c : Permutation Col, ∃ f : Permutation Slot, t = s.reindex c f

theorem sameBoard_suffix {s t n} (same : SameBoard s t) : WinsIn s n ↔ WinsIn t n := by
  obtain ⟨c, f, rfl⟩ := same
  exact (winsIn_reindex_iff s n c f).symm

/-- Min-g dominance for unrestricted (history-independent) full macro
    suffixes, without assuming a particular slot tie-break commutes exactly
    with every relabeling. NOT itself a license for arbitrary parent pruning. -/
theorem cheaper_rep_dominates (N : Normalizer) {s t : State} {g g' n : Nat}
    (same : SameBoard s t) (cheaper : g' ≤ g) (suffix : FullWithin N s n) :
    ∃ k, MacroWin N (fun _ _ => true) t k ∧ g'+k ≤ g+n := by
  obtain ⟨k, le, path⟩ := (fullWithin_iff N s n).mp suffix
  obtain ⟨r, less, alt⟩ := macro_complete N (sameBoard_suffix same |>.mp path)
  exact ⟨r, alt, by omega⟩

private def suitTag : Suit → Nat | .r => 0 | .g => 1 | .b => 2
private def dragonTag : Dragon → Nat | .bai => 0 | .fa => 1 | .zh => 2

private def faceCode : Option Card → Nat
  | none => 0
  | some (.num s r) => 1 + 9 * suitTag s + r.val
  | some (.dragon d) => 28 + dragonTag d
  | some .flower => 31

/-- Ties are intentional. No slot/column index, including a secondary
    tie-break, may be used to turn a rank tie into a suppression. -/
def priority (s : State) : Action → Nat
  | .collect d _ => dragonTag d
  | .toHomeCol i => 32 + faceCode (s.top (.col i))
  | .toHomeFree j => 64 + faceCode (s.top (.free j))
  | .colToCol i _ _ => 96 + faceCode (s.top (.col i))
  | .colToFree i _ => 128 + faceCode (s.top (.col i))
  | .freeToCol j _ => 160 + faceCode (s.top (.free j))

private theorem faceCode_le (face : Option Card) : faceCode face ≤ 31 := by
  cases face with
  | none => decide
  | some card =>
    cases card with
    | flower => decide
    | dragon d => cases d <;> decide
    | num s r =>
      have hr := r.isLt
      cases s <;> simp [faceCode, suitTag] <;> omega

theorem priority_bound (s : State) (a : Action) : priority s a ≤ 191 := by
  cases a with
  | collect d j => cases d <;> simp [priority, dragonTag]
  | _ => simp only [priority]; apply Nat.le_trans (Nat.add_le_add_left (faceCode_le _) _) <;> decide

theorem priority_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (a : Action) :
    priority (s.reindex c f) a = priority s (a.rename c f) := by
  cases a <;> simp [priority, Action.rename, Place.rename]

/-- On the library's deterministic `step`, a diamond determines the result
    of the actual four edges, not only some possible favorable outcome. -/
private theorem swap_raw {s u v common : State} {a b : Action}
    (flag : PartialOrder.canSwapDrags s a b = true)
    (first : step s a = some u) (alt : step s b = some v) (second : step u b = some common) :
    step v a = some common := by
  obtain ⟨x, y, z, hx, hy, hxy, hyx⟩ := PartialOrder.canSwapDrags_sound flag
  cases Option.some.inj (hx.symm.trans first)
  cases Option.some.inj (hy.symm.trans alt)
  cases Option.some.inj (hxy.symm.trans second)
  exact hyx

/-- The real entry `s` and its first legal successor `u` are known to the
    expansion. Passing the target's priority, without recording/verifying the
    parent state or an equivalent diamond witness, is insufficient. This test
    keeps all moves when a symmetry filter omits either alternate concrete
    action. B1 chains after the second step may be nonempty in both orders. -/
def swapGate (N : Normalizer) (emit : State → Action → Bool) (s u : State) (a b : Action) : Bool :=
  match step s b with
  | none => false
  | some v =>
    PartialOrder.canSwapDrags s a b &&
      decide ((N.run u).2 = 0 ∧ (N.run v).2 = 0) &&
      emit s b && emit v a && decide (priority u b < priority v a)

/-- If `a;b` is an actual two-edge contiguous segment out of the stored
    representative, suppression certifies an available macrograph segment of
    equal cost into the SAME raw endpoint, with strictly higher final rank. -/
theorem positive_diamond {N emit s u t a b w₁ w₂}
    (first : Edge N emit s a u w₁) (second : Edge N emit u b t w₂)
    (noCommit : w₁ = 1) (flag : swapGate N emit s u a b = true) :
    ∃ v, Edge N emit s b v 1 ∧ Edge N emit v a t w₂ ∧ priority u b < priority v a := by
  obtain ⟨raw, _, sa, link, wt⟩ := first
  have zero : (N.run raw).2 = 0 := by omega
  have eq : raw = u := (N.zero_eq zero).symm.trans link
  subst raw
  obtain ⟨common, _, ub, target, cost⟩ := second
  unfold swapGate at flag
  split at flag
  · contradiction
  · rename_i v sv
    simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at flag
    obtain ⟨⟨⟨⟨swappable, _, zv⟩, sb⟩, va⟩, rank⟩ := flag
    have vu := swap_raw swappable sa sv ub
    exact ⟨v, ⟨v, sb, sv, N.zero_eq zv, by omega⟩,
      ⟨common, va, vu, target, cost⟩, rank⟩

/-- Turn a real move into an edge on exact orbit keys. Cost and rank stay
    attached to the edge even when two different moves give the same key.
    The concrete search must generate the survivor's relevant outgoing
    orbit edges, not merely the union over inaccessible representatives. -/
def KeyEdge {K : Type} (key : State → K) (N : Normalizer) (emit : State → Action → Bool)
    (source target : K) (cost rank : Nat) : Prop :=
  ∃ s a t, key s = source ∧ key t = target ∧ Edge N emit s a t cost ∧ priority s a = rank

theorem keyEdge_positive {K : Type} {key : State → K} {N emit x g r y}
    (e : KeyEdge key N emit x y g r) : g > 0 := by
  obtain ⟨_, _, _, _, _, edge, _⟩ := e
  exact edge.positive

theorem keyEdge_rank_bound {K : Type} {key : State → K} {N emit x g r y}
    (e : KeyEdge key N emit x y g r) : r ≤ 191 := by
  obtain ⟨s, a, _, _, _, _, rfl⟩ := e
  exact priority_bound s a

theorem key_positive_diamond {K : Type} (key : State → K) {N emit s u t a b w₁ w₂}
    (first : Edge N emit s a u w₁) (second : Edge N emit u b t w₂)
    (noCommit : w₁ = 1) (flag : swapGate N emit s u a b = true) :
    ∃ v rank, KeyEdge key N emit (key s) (key v) 1 (priority s b) ∧
      KeyEdge key N emit (key v) (key t) w₂ rank ∧ priority u b < rank := by
  obtain ⟨v, fst, snd, larger⟩ := positive_diamond first second noCommit flag
  exact ⟨v, _, ⟨s, b, v, rfl, rfl, fst, rfl⟩, ⟨v, a, t, rfl, rfl, snd, rfl⟩, larger⟩


/-- Composes the concrete game-level guard with graph completeness. `history`
    belongs to the *actual admitted* parent of the current representative.
    The certificate is stated about the candidate not taken, not a fictitious
    predecessor that lost a table race. -/
theorem certified_suppression {K : Type} (key : State → K) {N emit s u t a b w₁ w₂}
    {start : K} {g : Nat}
    (history : GraphSearchTT.Path (KeyEdge key N emit) start (key s) g)
    (first : Edge N emit s a u w₁) (second : Edge N emit u b t w₂)
    (noCommit : w₁ = 1) (flag : swapGate N emit s u a b = true) :
    GraphSearchTT.Superior (KeyEdge key N emit) start (key t) ((g+w₁)+w₂) (priority u b) := by
  obtain ⟨_, _, fst, snd, larger⟩ := key_positive_diamond key first second noCommit flag
  exact GraphSearchTT.superior_of_square history fst snd (by omega) larger

/-- A game-level witness projects to a path in the weighted orbit graph. -/
theorem MacroWin.project {K : Type} (key : State → K) {N emit s n}
    (win : MacroWin N emit s n) {start g}
    (pre : GraphSearchTT.Path (KeyEdge key N emit) start (key s) g) :
    ∃ t, isGoal t ∧ GraphSearchTT.Path (KeyEdge key N emit) start (key t) (g+n) := by
  induction win generalizing g with
  | done goal => exact ⟨_, goal, by simpa using pre⟩
  | @move s t a cost n edge tail ih =>
    have directed : KeyEdge key N emit (key s) (key t) cost (priority s a) :=
      ⟨_, _, _, rfl, rfl, edge, rfl⟩
    obtain ⟨t, endGoal, path⟩ := ih (.snoc pre directed)
    exact ⟨t, endGoal, by simpa [Nat.add_assoc] using path⟩

/-- End-to-end *mathematical* result for this graph model and a completed
    budget-limited search. For an A* frontier with f-based cuts, supply the
    corresponding coverage guarantee restricted to viable paths rather than
    claiming it expanded every board with small g.

    `genComplete` concerns generator restrictions predating POR. It holds
    directly for all legal actions (`macro_complete`). The retained-label
    contract `expand` requires actual alternative edges out of actual
    representatives; `certified_suppression` is its concrete omitted case.
    `trace` enforces replay of returned solutions at their charged cost.
    Goal records count even when reported without ever entering the TT. -/
theorem optimal_goal_record {K : Type} (key : State → K) (N : Normalizer)
    (emit : State → Action → Bool) (A : K → Nat → Prop) {s : State} {n budget : Nat}
    (win : WinsIn s n) (optimal : ∀ m, WinsIn s m → n ≤ m)
    (genComplete : ∀ k, WinsIn s k → ∃ j ≤ k, MacroWin N emit s j)
    (within : n ≤ budget) (initial : GraphSearchTT.Covered A (key s) 0)
    (expand : GraphSearchTT.Expansion (KeyEdge key N emit) (key s) A budget)
    (trace : ∀ t g, isGoal t → A (key t) g → WinsIn s g) :
    ∃ t, isGoal t ∧ A (key t) n := by
  obtain ⟨j, le, route⟩ := genComplete n win
  obtain ⟨t, goal, path⟩ := route.project key
    (GraphSearchTT.Path.nil (E := KeyEdge key N emit) (start := key s))
  obtain ⟨g, admitted, upper⟩ := GraphSearchTT.covers_all_paths initial
    (fun e => keyEdge_positive e) (fun e => keyEdge_rank_bound e) expand path (by omega)
  have lower := optimal g (trace t g goal admitted)
  exact ⟨t, goal, by simpa [show g = n by omega] using admitted⟩


/-! ### Canonical representatives: a constructive integration option

For native generators whose first-empty tie choices depend on array indices,
canonicalize before expansion, and run the alternate move generator on the
actual alternate representative. This gives one deterministic set of outgoing
edges per vertex. No equivariance of tie-breaking is assumed. `repr` can be a
verified sort/reindex of column and slot vectors; apart from choosing a genuine
permutation, no property of sorting is used for distance preservation.
-/

structure Representatives where
  repr : State → State
  same : ∀ s, SameBoard s (repr s)

def canonicalMove (R : Representatives) (N : Normalizer) (emit : State → Action → Bool)
    (s : State) (a : Action) : Option (State × Nat) := do
  if !emit s a then none else
    let u ← step s a
    let (t, k) := N.run u
    return (R.repr t, 1+k)

def CanonEdge (R : Representatives) (N : Normalizer) (emit : State → Action → Bool) :
    GraphSearchTT.Edge State := fun s t w r =>
  ∃ a, canonicalMove R N emit s a = some (t,w) ∧ priority s a = r

private theorem canonicalMove_spec {R N emit s a t w} :
    canonicalMove R N emit s a = some (t,w) ↔
    ∃ v, Edge N emit s a v w ∧ R.repr v = t := by
  unfold canonicalMove
  cases yes : emit s a <;> cases st : step s a <;>
    simp [Edge, yes, st, and_comm, eq_comm]
  constructor
  · rintro ⟨hw, ht⟩; exact ⟨_, ht, rfl, hw⟩
  · rintro ⟨_, ht, rfl, hw⟩; exact ⟨hw, ht⟩

theorem canon_cost {R N emit s t w r} (e : CanonEdge R N emit s t w r) : 0 < w := by
  obtain ⟨_, action, _⟩ := e
  obtain ⟨_, edge, _⟩ := canonicalMove_spec.mp action
  exact edge.positive

theorem canon_rank {R N emit s t w r} (e : CanonEdge R N emit s t w r) : r ≤ 191 := by
  obtain ⟨a, _, rfl⟩ := e
  exact priority_bound s a

theorem canon_replay {R N emit start t g n}
    (path : GraphSearchTT.Path (CanonEdge R N emit) start t g) (suffix : WinsIn t n) :
    WinsIn start (g+n) := by
  induction path generalizing n with
  | nil => simpa using suffix
  | snoc _ edge ih =>
    obtain ⟨_, action, _⟩ := edge
    obtain ⟨v, real, rfl⟩ := canonicalMove_spec.mp action
    have win := real.replay ((sameBoard_suffix (R.same v)).mpr suffix)
    simpa [Nat.add_assoc] using ih win

/-- On canonical representatives, all manual moves are a sufficient baseline:
    no native generator-completeness assumption is needed for this variant. -/
theorem canon_complete (R : Representatives) (N : Normalizer) {s n} (win : WinsIn s n)
    {start d} (pre : GraphSearchTT.Path (CanonEdge R N (fun _ _ => true)) start s d) :
    ∃ t k, k ≤ n ∧ isGoal t ∧ GraphSearchTT.Path (CanonEdge R N (fun _ _ => true)) start t (d+k) := by
  induction n using Nat.strongRecOn generalizing s d with
  | ind n ih =>
    cases win with
    | done goal => exact ⟨_, 0, by omega, goal, by simpa using pre⟩
    | @move _ u a n st tail =>
      obtain ⟨m, le, rem⟩ := (N.certified u).shrink tail
      let u' := (N.run u).1
      let w := 1+(N.run u).2
      have first : Edge N (fun _ _ => true) _ a u' w := ⟨u, rfl, st, rfl, rfl⟩
      have legal : CanonEdge R N (fun _ _ => true) _ (R.repr u') w _ :=
        ⟨a, canonicalMove_spec.mpr ⟨u', first, rfl⟩, rfl⟩
      obtain ⟨t, k, bound, goal, path⟩ :=
        ih m (by omega) ((sameBoard_suffix (R.same u')).mp rem) (.snoc pre legal)
      exact ⟨t, w+k, by dsimp [w]; omega, goal, by simpa [Nat.add_assoc] using path⟩

private def boardEq (s t : State) : Bool :=
  s.live == t.live &&
  (List.finRange 8).all (fun i => s.cols i == t.cols i) &&
  (List.finRange 3).all (fun j => s.free j == t.free j)

private theorem boardEq_sound {s t : State} (yes : boardEq s t = true) : s = t := by
  simp only [boardEq, Bool.and_eq_true_iff, beq_iff_eq, List.all_eq_true] at yes
  obtain ⟨⟨l, c⟩, f⟩ := yes
  have cols : s.cols = t.cols := funext fun i => c i (List.mem_finRange i)
  have slots : s.free = t.free := funext fun j => f j (List.mem_finRange j)
  cases s; cases t; simp_all

/-- General fallback. `otherFirst, otherLast` are action indices expressed in
    the *proper local coordinate system on each leg*. A same-index guess is
    harmless if the test fails. Reuse the already computed normal child `t`.
    All four moves include the full B1 accounting. This is more expensive
    than the no-middle-commit fast path, but does not depend on commutation of
    a native slot selector or on fixing physical array order across macros. -/
def checkedAlternate (R : Representatives) (N : Normalizer) (emit : State → Action → Bool)
    (p t : State) (origCost origRank : Nat) (otherFirst otherLast : Action) : Bool :=
  match canonicalMove R N emit p otherFirst with
  | none => false
  | some (v,c₁) =>
    match canonicalMove R N emit v otherLast with
    | none => false
    | some (z,c₂) => boardEq z t &&
        decide (c₁+c₂ ≤ origCost ∧ origRank < priority v otherLast)

theorem checkedAlternate_superior {R N emit start p t g u w r a b}
    (pre : GraphSearchTT.Path (CanonEdge R N emit) start p g)
    (yes : checkedAlternate R N emit p t (u+w) r a b = true) :
    GraphSearchTT.Superior (CanonEdge R N emit) start t ((g+u)+w) r := by
  unfold checkedAlternate at yes
  split at yes
  · contradiction
  · rename_i v c₁ fst
    split at yes
    · contradiction
    · rename_i z c₂ snd
      simp only [Bool.and_eq_true_iff, decide_eq_true_eq] at yes
      obtain ⟨eq, cost, rank⟩ := yes
      cases boardEq_sound eq
      exact GraphSearchTT.superior_of_square pre
        (show CanonEdge R N emit p v c₁ (priority p a) from ⟨a, fst, rfl⟩)
        (show CanonEdge R N emit v t c₂ (priority v b) from ⟨b, snd, rfl⟩) cost rank

/-- From an optimal game solution to an optimal recorded goal. Here the only
    search obligation is the settled-frontier/relaxation invariant; every
    returned label is witnessed by a real canonical macro path. -/
theorem canonical_shortest (R : Representatives) (N : Normalizer) {s n budget}
    (win : WinsIn s n) (optimal : ∀ m, WinsIn s m → n ≤ m)
    (A : State → Nat → Prop) (le : n ≤ budget) (root : GraphSearchTT.Covered A s 0)
    (expand : GraphSearchTT.Expansion (CanonEdge R N (fun _ _ => true)) s A budget)
    (witness : ∀ {v g}, A v g → GraphSearchTT.Path (CanonEdge R N (fun _ _ => true)) s v g) :
    ∃ t, isGoal t ∧ A t n := by
  obtain ⟨t, k, bound, goal, path⟩ := canon_complete R N win (.nil (start := s))
  obtain ⟨g, accepted, cheap⟩ := GraphSearchTT.covers_all_paths root
    (fun e => canon_cost e) (fun e => canon_rank e) expand path (by omega)
  have actual : WinsIn s g := by simpa using canon_replay (witness accepted) (.done goal)
  have lower := optimal g actual
  exact ⟨t, goal, by simpa [show g = n by omega] using accepted⟩

end Shenzhen.GraphSearchPOR
