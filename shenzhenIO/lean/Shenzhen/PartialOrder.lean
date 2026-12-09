import Shenzhen.SafeCollection

namespace Shenzhen.PartialOrder

open CollectionReplay

structure DisjointEndpoints (src₁ dst₁ src₂ dst₂ : Place) : Prop where
  sources : src₁ ≠ src₂
  firstSource : src₁ ≠ dst₂
  secondSource : dst₁ ≠ src₂
  destinations : dst₁ ≠ dst₂

theorem DisjointEndpoints.symm {src₁ dst₁ src₂ dst₂ : Place}
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂) : DisjointEndpoints src₂ dst₂ src₁ dst₁ :=
  ⟨apart.sources.symm, apart.secondSource.symm, apart.firstSource.symm, apart.destinations.symm⟩

private theorem drop_after_drag {s : State} {src dst other : Place} {run remain moving : List Card}
    (drop : canDrop s other moving) (not_src : other ≠ src) (not_dst : other ≠ dst) :
    canDrop (dragRaw s src dst run remain) other moving := by
  have contents := drag_at_other s src dst other run remain not_src not_dst
  cases other with
  | col i =>
    change (dragRaw s src dst run remain).cols i = s.cols i at contents
    simpa only [canDrop, contents] using drop
  | free j =>
    obtain ⟨length, empty⟩ := drop
    refine ⟨length, ?_⟩
    have left : (dragRaw s src dst run remain).free j ≠ .locked := by
      intro lock
      have trueBefore := (drag_locks s src dst run remain j).mp lock
      simp [empty] at trueBefore
    cases result : (dragRaw s src dst run remain).free j <;>
      simp_all [State.at, FreeCell.cards]

private theorem dragRaw_comm {s : State} {src₁ dst₁ src₂ dst₂ : Place}
    (hop₁ : BufferHop src₁ dst₁) (hop₂ : BufferHop src₂ dst₂)
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂)
    {moving₁ moving₂ remain₁ remain₂ : List Card}
    (shape₁ : s.at src₁ = moving₁ ++ remain₁) (shape₂ : s.at src₂ = moving₂ ++ remain₂)
    (nonempty₁ : moving₁ ≠ []) (nonempty₂ : moving₂ ≠ [])
    (drop₁ : canDrop s dst₁ moving₁) (drop₂ : canDrop s dst₂ moving₂) :
    dragRaw (dragRaw s src₁ dst₁ moving₁ remain₁) src₂ dst₂ moving₂ remain₂ =
      dragRaw (dragRaw s src₂ dst₂ moving₂ remain₂) src₁ dst₁ moving₁ remain₁ := by
  let after₁ := dragRaw s src₁ dst₁ moving₁ remain₁
  let after₂ := dragRaw s src₂ dst₂ moving₂ remain₂
  have shape₂' : after₁.at src₂ = moving₂ ++ remain₂ :=
    (drag_at_other s src₁ dst₁ src₂ moving₁ remain₁ apart.sources.symm apart.secondSource.symm).trans shape₂
  have shape₁' : after₂.at src₁ = moving₁ ++ remain₁ :=
    (drag_at_other s src₂ dst₂ src₁ moving₂ remain₂ apart.sources apart.firstSource).trans shape₁
  have drop₂' : canDrop after₁ dst₂ moving₂ :=
    drop_after_drag drop₂ apart.firstSource.symm apart.destinations.symm
  have drop₁' : canDrop after₂ dst₁ moving₁ :=
    drop_after_drag drop₁ apart.secondSource apart.destinations
  change dragRaw after₁ src₂ dst₂ moving₂ remain₂ = dragRaw after₂ src₁ dst₁ moving₁ remain₁
  apply state_eq_of_at_and_locks
  · simp [after₁, after₂, dragRaw]
  · intro p
    by_cases first_src : p = src₁
    · subst p
      rw [drag_at_other _ _ _ _ _ _ apart.sources apart.firstSource,
        drag_at_src hop₁ shape₁' nonempty₁]
      exact drag_at_src hop₁ shape₁ nonempty₁
    · by_cases first_dst : p = dst₁
      · subst p
        rw [drag_at_other _ _ _ _ _ _ apart.secondSource apart.destinations,
          drag_at_dst hop₁ drop₁']
        change (dragRaw s src₁ dst₁ moving₁ remain₁).at dst₁ =
          moving₁ ++ (dragRaw s src₂ dst₂ moving₂ remain₂).at dst₁
        rw [drag_at_dst hop₁ drop₁, drag_at_other _ _ _ _ _ _ apart.secondSource apart.destinations]
      · by_cases second_src : p = src₂
        · subst p
          rw [drag_at_other _ _ _ _ _ _ apart.sources.symm apart.secondSource.symm,
            drag_at_src hop₂ shape₂' nonempty₂]
          exact (drag_at_src hop₂ shape₂ nonempty₂).symm
        · by_cases second_dst : p = dst₂
          · subst p
            rw [drag_at_other _ _ _ _ _ _ apart.firstSource.symm apart.destinations.symm,
              drag_at_dst hop₂ drop₂']
            change moving₂ ++ (dragRaw s src₁ dst₁ moving₁ remain₁).at dst₂ =
              (dragRaw s src₂ dst₂ moving₂ remain₂).at dst₂
            rw [drag_at_dst hop₂ drop₂,
              drag_at_other _ _ _ _ _ _ apart.firstSource.symm apart.destinations.symm]
          · simp only [after₁, after₂,
              drag_at_other _ src₁ dst₁ p _ _ first_src first_dst,
              drag_at_other _ src₂ dst₂ p _ _ second_src second_dst]
  · intro j
    simp only [after₁, after₂, drag_locks]

/-- Disjoint drags preserve each other's raw legality and commute. -/
theorem disjoint_drags_apply {s first second : State} {src₁ dst₁ src₂ dst₂ : Place}
    (hop₁ : BufferHop src₁ dst₁) (hop₂ : BufferHop src₂ dst₂)
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂) (n₁ n₂ : Nat)
    (a : applyAction s (dragAction hop₁ n₁) = some first)
    (b : applyAction s (dragAction hop₂ n₂) = some second) :
    ∃ common, applyAction first (dragAction hop₂ n₂) = some common ∧
      applyAction second (dragAction hop₁ n₁) = some common := by
  obtain ⟨moving₁, remain₁, shape₁, run₁, drop₁, rfl, size₁⟩ := drag_decompose hop₁ n₁ a
  obtain ⟨moving₂, remain₂, shape₂, run₂, drop₂, rfl, size₂⟩ := drag_decompose hop₂ n₂ b
  have nonempty₁ : moving₁ ≠ [] := by intro empty; simp [empty, isRun] at run₁
  have nonempty₂ : moving₂ ≠ [] := by intro empty; simp [empty, isRun] at run₂
  have first := drag_apply hop₂
    ((drag_at_other s src₁ dst₁ src₂ moving₁ remain₁ apart.sources.symm apart.secondSource.symm).trans shape₂)
    run₂ (drop_after_drag drop₂ apart.firstSource.symm apart.destinations.symm)
  have second := drag_apply hop₁
    ((drag_at_other s src₂ dst₂ src₁ moving₂ remain₂ apart.sources apart.firstSource).trans shape₁)
    run₁ (drop_after_drag drop₁ apart.secondSource apart.destinations)
  rw [← size₂] at first
  rw [← size₁, ← dragRaw_comm hop₁ hop₂ apart shape₁ shape₂ nonempty₁ nonempty₂ drop₁ drop₂] at second
  exact ⟨_, first, second⟩

/-- Both first edges are already stable. The final raw board therefore
    normalizes to the same state regardless of the order of the drags. -/
theorem disjoint_drags_step {s first second : State} {src₁ dst₁ src₂ dst₂ : Place}
    (hop₁ : BufferHop src₁ dst₁) (hop₂ : BufferHop src₂ dst₂)
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂) (n₁ n₂ : Nat)
    (a : applyAction s (dragAction hop₁ n₁) = some first)
    (b : applyAction s (dragAction hop₂ n₂) = some second)
    (stableA : Stable first) (stableB : Stable second) :
    step s (dragAction hop₁ n₁) = some first ∧ step s (dragAction hop₂ n₂) = some second ∧
      ∃ common, step first (dragAction hop₂ n₂) = some common ∧
        step second (dragAction hop₁ n₁) = some common := by
  obtain ⟨raw, ab, ba⟩ := disjoint_drags_apply hop₁ hop₂ apart n₁ n₂ a b
  exact ⟨by simp [step, a, autoReduce_of_stable stableA],
    by simp [step, b, autoReduce_of_stable stableB], autoReduce raw,
    by simp [step, ab], by simp [step, ba]⟩

/-- A local diamond with the same endpoint and the same manual cost. -/
def Diamond (s : State) (a b : Action) : Prop :=
  ∃ first second common, step s a = some first ∧ step s b = some second ∧
    step first b = some common ∧ step second a = some common

theorem disjoint_drags_diamond_with_autos {s first second : State} {src₁ dst₁ src₂ dst₂ : Place}
    (hop₁ : BufferHop src₁ dst₁) (hop₂ : BufferHop src₂ dst₂)
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂) (n₁ n₂ : Nat)
    (a : applyAction s (dragAction hop₁ n₁) = some first)
    (b : applyAction s (dragAction hop₂ n₂) = some second)
    (autosA : AutoOutside src₂ dst₂ first (autoReduce first))
    (autosB : AutoOutside src₁ dst₁ second (autoReduce second)) :
    Diamond s (dragAction hop₁ n₁) (dragAction hop₂ n₂) := by
  obtain ⟨common, ab, ba⟩ := disjoint_drags_apply hop₁ hop₂ apart n₁ n₂ a b
  obtain ⟨nextA, ab', finalA⟩ := drag_replays_outside hop₂ n₂ autosA ab
  obtain ⟨nextB, ba', finalB⟩ := drag_replays_outside hop₁ n₁ autosB ba
  exact ⟨autoReduce first, autoReduce second, autoReduce common, by simp [step, a],
    by simp [step, b], by simp [step, ab', finalA], by simp [step, ba', finalB]⟩

theorem disjoint_drags_diamond {s first second : State} {src₁ dst₁ src₂ dst₂ : Place}
    (hop₁ : BufferHop src₁ dst₁) (hop₂ : BufferHop src₂ dst₂)
    (apart : DisjointEndpoints src₁ dst₁ src₂ dst₂) (n₁ n₂ : Nat)
    (a : applyAction s (dragAction hop₁ n₁) = some first)
    (b : applyAction s (dragAction hop₂ n₂) = some second)
    (stableA : Stable first) (stableB : Stable second) :
    Diamond s (dragAction hop₁ n₁) (dragAction hop₂ n₂) :=
  ⟨first, second, by
    obtain ⟨a', b', common, ab, ba⟩ := disjoint_drags_step hop₁ hop₂ apart n₁ n₂ a b stableA stableB
    exact ⟨common, a', b', ab, ba⟩⟩

/-- The length at any place can only decrease along an automatic trace. -/
private theorem auto_at_sublist {s t : State} (path : AutoSteps s t) (p : Place) :
    (t.at p).Sublist (s.at p) := by
  induction path with
  | refl => exact List.Sublist.refl _
  | step edge _ ih =>
    cases edge with
    | pop q _ =>
      by_cases same : p = q
      · subst q
        rw [pop_at_same] at ih
        exact ih.trans (List.tail_sublist _)
      · simpa only [pop_at_other _ _ _ same] using ih

/-- Comparing before and after lengths certifies that the automatic trace
    did not touch either endpoint. No auto trace logging is needed. -/
theorem autoOutside_of_lengths {s t : State} {src dst : Place} (path : AutoSteps s t)
    (source : (t.at src).length = (s.at src).length)
    (target : (t.at dst).length = (s.at dst).length) : AutoOutside src dst s t := by
  induction path with
  | refl => exact .refl _
  | @step s u t edge rest ih =>
    cases edge with
    | pop p ready =>
      have unchanged {q : Place} (sameLength : (t.at q).length = (s.at q).length) : p ≠ q := by
        intro same
        subst q
        have le := (auto_at_sublist rest p).length_le
        rw [pop_at_same, List.length_tail, sameLength] at le
        have nonempty : s.at p ≠ [] := by
          intro h
          simp [readyAt, State.top, h] at ready
        have positive := List.length_pos_iff.mpr nonempty
        omega
      have src_ne := unchanged source
      have dst_ne := unchanged target
      exact .pop p ready src_ne dst_ne (ih
        (by simpa only [pop_at_other _ _ _ src_ne.symm] using source)
        (by simpa only [pop_at_other _ _ _ dst_ne.symm] using target))

private def dragEnds : Action → Option (Place × Place)
  | .colToCol i j _ => some (.col i, .col j)
  | .colToFree i j => some (.col i, .free j)
  | .freeToCol j i => some (.free j, .col i)
  | _ => none

private theorem dragEnds_shape {s raw : State} {a : Action} {src dst : Place}
    (ends : dragEnds a = some (src, dst)) (legal : applyAction s a = some raw) :
    ∃ hop : BufferHop src dst, ∃ n, a = dragAction hop n := by
  cases a with
  | colToCol i j n =>
    have diff : i ≠ j := by
      intro same
      subst j
      cases last : ((s.cols i).take n).getLast? <;> simp [applyAction, last] at legal
    change some (.col i, .col j) = some (src, dst) at ends
    cases ends
    exact ⟨.colToCol diff, n, rfl⟩
  | colToFree i j =>
    change some (.col i, .free j) = some (src, dst) at ends
    cases ends
    exact ⟨.colToFree i j, 1, rfl⟩
  | freeToCol j i =>
    change some (.free j, .col i) = some (src, dst) at ends
    cases ends
    exact ⟨.freeToCol j i, 1, rfl⟩
  | collect | toHomeCol | toHomeFree => contradiction

private def unchangedEnds (raw stable : State) (ends : Place × Place) : Bool :=
  decide ((raw.at ends.1).length = (stable.at ends.1).length ∧
    (raw.at ends.2).length = (stable.at ends.2).length)

/-- Executable sufficient condition for swapping two adjacent drags.
    Implementations can reuse already computed raw and normalized children. -/
def canSwapDrags (s : State) (a b : Action) : Bool :=
  match dragEnds a, dragEnds b, applyAction s a, applyAction s b with
  | some endpointsA, some endpointsB, some rawA, some rawB =>
    let (srcA, dstA) := endpointsA
    let (srcB, dstB) := endpointsB
    decide (srcA ≠ srcB ∧ srcA ≠ dstB ∧ dstA ≠ srcB ∧ dstA ≠ dstB) &&
      unchangedEnds rawA (autoReduce rawA) endpointsB && unchangedEnds rawB (autoReduce rawB) endpointsA
  | _, _, _, _ => false

theorem canSwapDrags_sound {s : State} {a b : Action} (yes : canSwapDrags s a b = true) :
    Diamond s a b := by
  unfold canSwapDrags at yes
  split at yes
  · rename_i endsA endsB rawA rawB firstEnds secondEnds firstAction secondAction
    obtain ⟨srcA, dstA⟩ := endsA
    obtain ⟨srcB, dstB⟩ := endsB
    simp only [unchangedEnds, Bool.and_eq_true_iff, decide_eq_true_eq] at yes
    obtain ⟨⟨⟨srcs, first, second, dsts⟩, lenA⟩, lenB⟩ := yes
    obtain ⟨hopA, nA, rfl⟩ := dragEnds_shape firstEnds firstAction
    obtain ⟨hopB, nB, rfl⟩ := dragEnds_shape secondEnds secondAction
    exact disjoint_drags_diamond_with_autos hopA hopB ⟨srcs, first, second, dsts⟩ nA nB
      firstAction secondAction (autoOutside_of_lengths (autoReduce_spec rawA).1 lenA.1.symm lenA.2.symm)
      (autoOutside_of_lengths (autoReduce_spec rawB).1 lenB.1.symm lenB.2.symm)
  · contradiction

def Ordered (priority : Action → Nat) (swap : State → Action → Action → Bool)
    (s : State) : List Action → Prop
  | [] => True
  | a :: rest =>
    (∀ b tail, rest = b :: tail → priority b < priority a → swap s a b = false) ∧
      ∃ next, step s a = some next ∧ Ordered priority swap next rest

private def inversions (priority : Action → Nat) : List Action → Nat
  | [] => 0
  | a :: rest => rest.countP (fun b => decide (priority b < priority a)) + inversions priority rest

private theorem swap_fewer {priority : Action → Nat} {a b : Action} {tail : List Action}
    (descending : priority b < priority a) :
    inversions priority (b :: a :: tail) < inversions priority (a :: b :: tail) := by
  have ascent : ¬ priority a < priority b := by omega
  simp [inversions, descending, ascent] <;> omega

private theorem find_swap {priority : Action → Nat} {swap : State → Action → Action → Bool}
    (sound : ∀ {s a b}, swap s a b = true → Diamond s a b)
    {s finish : State} {route : List Action} (played : play s route = some finish) :
    Ordered priority swap s route ∨
      ∃ reordered, reordered.Perm route ∧ play s reordered = some finish ∧
        inversions priority reordered < inversions priority route := by
  induction route generalizing s with
  | nil => exact .inl trivial
  | cons a rest ih =>
    cases edge : step s a with
    | none => simp [play, edge] at played
    | some next =>
      have suffix : play next rest = some finish := by simpa [play, edge] using played
      by_cases blocked : ∀ b tail, rest = b :: tail → priority b < priority a → swap s a b = false
      · rcases ih suffix with ordered | ⟨route', perm, played', smaller⟩
        · exact .inl ⟨blocked, next, edge, ordered⟩
        · refine .inr ⟨a :: route', perm.cons a, by simp [play, edge, played'], ?_⟩
          simp only [inversions, perm.countP_eq]
          omega
      · classical
        simp only [Classical.not_forall] at blocked
        obtain ⟨b, tail, rfl, descending, yes⟩ := blocked
        obtain ⟨otherA, otherB, join, sa, sb, ab, ba⟩ :=
          sound (Bool.eq_true_of_ne_false yes)
        have same : next = otherA := Option.some.inj (edge.symm.trans sa)
        subst otherA
        have final : play join tail = some finish := by simpa [play, ab] using suffix
        exact .inr ⟨b :: a :: tail, .swap a b tail, by simp [play, sb, ba, final], swap_fewer descending⟩

/-- Any successful route has an equally long ordered route to the same
    state. The argument uses adjacent diamonds at their actual prefix states. -/
theorem ordered_replay {priority : Action → Nat} {swap : State → Action → Action → Bool}
    (sound : ∀ {s a b}, swap s a b = true → Diamond s a b)
    {s finish : State} {route : List Action} (played : play s route = some finish) :
    ∃ reordered, reordered.Perm route ∧ play s reordered = some finish ∧ Ordered priority swap s reordered := by
  let result (budget : Nat) := ∀ route, inversions priority route = budget →
    play s route = some finish → ∃ reordered, reordered.Perm route ∧
      play s reordered = some finish ∧ Ordered priority swap s reordered
  have proof : ∀ n, result n := by
    intro n
    induction n using Nat.strongRecOn with
    | ind n ih =>
      intro route cost played
      rcases find_swap sound played with done | ⟨reordered, perm, carried, smaller⟩
      · exact ⟨route, List.Perm.refl _, played, done⟩
      · have smaller' : inversions priority reordered < n := cost ▸ smaller
        obtain ⟨final, composed, fit, ordered⟩ :=
          ih (inversions priority reordered) smaller' reordered rfl carried
        exact ⟨final, composed.trans perm, fit, ordered⟩
  exact proof (inversions priority route) route rfl played

theorem ordered_winning_route {s : State} {n : Nat} (priority : Action → Nat)
    (win : WinsIn s n) :
    ∃ route, route.length = n ∧ (play s route).map State.cards = some [] ∧
      Ordered priority canSwapDrags s route := by
  have played : ∃ route finish, route.length = n ∧ play s route = some finish ∧ isGoal finish := by
    induction win with
    | done goal => exact ⟨[], _, rfl, rfl, goal⟩
    | @move s t a n edge _ ih =>
      obtain ⟨rest, finish, length, played, goal⟩ := ih
      exact ⟨a :: rest, finish, by simp [length], by simp [play, edge, played], goal⟩
  obtain ⟨route, finish, length, played, goal⟩ := played
  obtain ⟨ordered, perm, same, canonical⟩ :=
    ordered_replay (priority := priority) (fun yes => canSwapDrags_sound yes) played
  exact ⟨ordered, perm.length_eq.trans length, by simp [same, show finish.cards = [] from goal], canonical⟩

end Shenzhen.PartialOrder
