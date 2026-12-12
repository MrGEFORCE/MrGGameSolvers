import Shenzhen.DeadlockBound

namespace Shenzhen

/-- The maximal matching prefix, written top first like the Lean tableau. -/
def topRun : List Card → List Card
  | [] => []
  | [c] => [c]
  | c :: d :: rest => if canStack c d then c :: topRun (d :: rest) else [c]

def staticCanReduce (s : State) : Bool :=
  [Dragon.bai, .fa, .zh].any (fun d => exposedCount s (.dragon d) == 4 &&
    (List.finRange 3).any (collectionSlot s d)) ||
  (List.finRange 8).any fun i =>
    let cards := s.cols i
    let run := topRun cards
    (forcedRuns (if s.live then 2 else 0) cards).1 &&
      run.getLast?.any fun bottom =>
        (List.finRange 8).any (fun j => (s.cols j).isEmpty) ||
        (run.length == 1 && ((List.finRange 3).any (fun j => s.free j == .empty) ||
          match bottom with
          | .num suit rank => s.live && decide (points rank = lowest s suit)
          | _ => false)) ||
        (List.finRange 8).any fun j => (s.cols j).head?.any (canStack bottom)

private theorem mark_down (live : Bool) {c d : Card} {rest : List Card}
    (fits : canStack c d = true)
    (mark : marked (if live then 2 else 0) c (d :: rest) = true) :
    marked (if live then 2 else 0) d rest = true := by
  cases c <;> cases d <;> simp [canStack] at fits
  rename_i p r q k
  have positive (suit : Suit) : 1 ≤ lowestIn suit rest :=
    (le_lowestIn_iff 1 suit rest (by decide)).mpr (fun i _ => by simp [points])
  have red := positive .r
  have green := positive .g
  have blue := positive .b
  have min_pos : 1 ≤ min (lowestIn .r rest) (min (lowestIn .g rest) (lowestIn .b rest)) :=
    Nat.le_min.mpr ⟨red, Nat.le_min.mpr ⟨green, blue⟩⟩
  have below_min : min (lowestIn .r (.num q k :: rest))
      (min (lowestIn .g (.num q k :: rest)) (lowestIn .b (.num q k :: rest))) =
      min (points k) (min (lowestIn .r rest) (min (lowestIn .g rest) (lowestIn .b rest))) := by
    cases q <;> simp only [lowestIn, reduceCtorEq, ↓reduceIte] <;> ac_rfl
  have same : lowestIn p (.num q k :: rest) = lowestIn p rest := by simp [lowestIn, fits.1]
  simp only [marked, same, below_min, Bool.or_eq_true_iff, decide_eq_true_eq] at mark ⊢
  right
  have inf : min (lowestIn .r rest) (min (lowestIn .g rest) (lowestIn .b rest)) ≤ lowestIn p rest := by
    cases p <;> omega
  cases live <;> simp at mark ⊢ <;> rcases mark with lower | lower <;> omega

private theorem prefix_never_pays_before_join (live : Bool) {front rest : List Card}
    {bottom next : Card} (run : isRun front = true) (last : front.getLast? = some bottom)
    (head : rest.head? = some next) (fits : canStack bottom next = true) :
    forcedRuns (if live then 2 else 0) (front ++ rest) =
      forcedRuns (if live then 2 else 0) rest := by
  induction front with
  | nil => simp at last
  | cons c front ih =>
    cases front with
    | nil =>
      simp only [List.getLast?_singleton, Option.some.injEq] at last
      subst bottom
      cases rest with
      | nil => simp at head
      | cons d tail =>
        have eq : d = next := Option.some.inj head
        subst next
        by_cases flag : marked (if live then 2 else 0) c (d :: tail) = true
        · have lower := mark_down live fits flag
          have opened : (forcedRuns (if live then 2 else 0) (d :: tail)).1 = true := by
            simp [forcedRuns_cons_eq, extendRuns, lower]
          rw [List.singleton_append, forcedRuns_cons_eq]
          cases h : forcedRuns (if live then 2 else 0) (d :: tail) with
          | mk b n => simp_all [extendRuns]
        · have no : marked (if live then 2 else 0) c (d :: tail) = false := Bool.eq_false_iff.mpr flag
          rw [List.singleton_append, forcedRuns_cons_eq]
          cases forcedRuns (if live then 2 else 0) (d :: tail) <;> simp [extendRuns, fits, no]
    | cons x xs =>
      simp only [isRun, Bool.and_eq_true] at run
      have b := ih run.2 (by simpa using last)
      by_cases flag : marked (if live then 2 else 0) c ((x :: xs) ++ rest) = true
      · have lower := mark_down live (d := x) (rest := xs ++ rest) run.1 flag
        have opened : (forcedRuns (if live then 2 else 0) ((x :: xs) ++ rest)).1 = true := by
          simp [forcedRuns_cons_eq, extendRuns, lower]
        rw [List.cons_append, forcedRuns_cons_eq, ← b]
        cases h : forcedRuns (if live then 2 else 0) ((x :: xs) ++ rest) <;>
          simp_all [extendRuns, List.cons_append]
      · have no : marked (if live then 2 else 0) c ((x :: xs) ++ rest) = false := Bool.eq_false_iff.mpr flag
        rw [List.cons_append, forcedRuns_cons_eq, ← b]
        change marked (if live then 2 else 0) c (x :: (xs ++ rest)) = false at no
        cases forcedRuns (if live then 2 else 0) ((x :: xs) ++ rest) <;>
          simp [extendRuns, run.1, no]

private theorem full_top_run {front below : List Card} {bottom : Card}
    (run : isRun front = true) (last : front.getLast? = some bottom)
    (stopped : below.head?.any (canStack bottom) = false) : topRun (front ++ below) = front := by
  induction front with
  | nil => simp at last
  | cons c tail ih =>
    cases tail with
    | nil =>
      have eq : c = bottom := Option.some.inj last
      subst bottom
      cases below <;> simp_all [topRun]
    | cons d rest =>
      simp only [isRun, Bool.and_eq_true] at run
      have same := ih run.2 (by simpa using last)
      simpa [topRun, run.1] using congrArg (List.cons c) same

private theorem pays_top {s : State} {i : Col} {front below : List Card} {bottom : Card}
    (shape : s.cols i = front ++ below) (run : isRun front = true)
    (last : front.getLast? = some bottom)
    (decreases : (forcedRuns (if s.live then 2 else 0) below).2 < colBound s i) :
    (forcedRuns (if s.live then 2 else 0) (s.cols i)).1 = true ∧ topRun (s.cols i) = front := by
  constructor
  · apply Classical.byContradiction
    intro no
    have unmarked := Bool.eq_false_iff.mpr no
    have credit := forcedRuns_add_run_credit (if s.live then 2 else 0) front below run
    rw [← shape, unmarked] at credit
    exact (Nat.not_le_of_lt decreases) (by simpa [colBound] using credit)
  · rw [shape]
    apply full_top_run run last
    cases h : below.head? with
    | none => rfl
    | some next =>
      simp only [Option.any_some]
      apply Bool.eq_false_iff.mpr
      intro fits
      have same := prefix_never_pays_before_join s.live run last h fits
      rw [colBound, shape, same] at decreases
      exact Nat.lt_irrefl _ decreases

private theorem transfer_source_pays {s raw : State} {src dst : Place}
    (live : raw.live = s.live) (different : src ≠ dst) (front below : List Card)
    (shape : s.at src = front ++ below) (leave : raw.at src = below)
    (arrive : raw.at dst = front ++ s.at dst)
    (other : ∀ p, p ≠ src → p ≠ dst → raw.at p = s.at p)
    (paid : baseLowerBound raw < baseLowerBound s) :
    ∃ i, src = .col i ∧ (forcedRuns (if s.live then 2 else 0) below).2 < colBound s i := by
  apply Classical.byContradiction
  intro absent
  have groups := groups_eq_of_count_eq (fun d =>
    count_conserved_by_transfer different front below shape leave arrive other (.dragon d))
  have perCol (i : Col) : colBound s i ≤ colBound raw i := by
    unfold colBound at *
    rw [live]
    by_cases hs : src = .col i
    · have eq : raw.cols i = below := by simpa [hs, State.at] using leave
      rw [eq]
      exact Nat.le_of_not_gt (fun h => absent ⟨i, hs, h⟩)
    · by_cases hd : dst = .col i
      · have eq : raw.cols i = front ++ s.cols i := by simpa [hd, State.at] using arrive
        rw [eq]
        exact forcedRuns_append_mono _ _ _
      · have eq : raw.cols i = s.cols i := other (.col i) (Ne.symm hs) (Ne.symm hd)
        simp [eq]
  have sum := sumAt_mono (xs := List.finRange 8) (fun i _ => perCol i)
  rw [base_eq, base_eq, groups] at paid
  omega

private theorem home_source_pays {s : State} {p : Place} {suit : Suit} {rank : Rank}
    (top : s.top p = some (.num suit rank)) (paid : baseLowerBound (s.pop p) < baseLowerBound s) :
    ∃ i, p = .col i ∧ (forcedRuns (if s.live then 2 else 0) (s.cols i).tail).2 < colBound s i := by
  apply Classical.byContradiction
  intro absent
  have groups : dragonGroups (s.pop p) = dragonGroups s := by
    unfold dragonGroups
    apply List.countP_congr
    intro d _
    simp only [List.contains_iff_mem]
    exact ⟨fun h => (pop_cards_sublist s p).subset h,
      mem_pop_of_other_card s p _ (by simp [top])⟩
  have sum := sumAt_mono (xs := List.finRange 8) (f := colBound s) (g := colBound (s.pop p)) (by
    intro i _
    by_cases eq : p = .col i
    · have here : (s.pop p).cols i = (s.cols i).tail := by subst p; exact pop_at_same s (.col i)
      simpa [colBound, here] using Nat.le_of_not_gt (fun h => absent ⟨i, eq, h⟩)
    · have other : (s.pop p).cols i = s.cols i := pop_at_other s p (.col i) (Ne.symm eq)
      simp [colBound, other])
  rw [base_eq, base_eq, groups] at paid
  omega

private theorem applyHome_shape {s raw : State} {p : Place} (ok : applyHome s p = some raw) :
    ∃ suit rank, s.top p = some (.num suit rank) ∧ s.live = true ∧
      points rank = lowest s suit ∧ raw = s.pop p := by
  unfold applyHome at ok
  split at ok
  · rename_i suit rank top
    split at ok
    · rename_i h
      exact ⟨suit, rank, top, (Bool.and_eq_true_iff.mp h).1,
        of_decide_eq_true (Bool.and_eq_true_iff.mp h).2, (Option.some.inj ok).symm⟩
    · contradiction
  · contradiction

private theorem static_collect {s : State} {d : Dragon} {j : Slot}
    (count : exposedCount s (.dragon d) = 4) (legal : collectionSlot s d j = true) :
    staticCanReduce s = true := by
  apply Bool.or_eq_true_iff.mpr
  left
  exact List.any_eq_true.mpr ⟨d, by cases d <;> simp,
    Bool.and_eq_true_iff.mpr ⟨beq_iff_eq.mpr count,
      List.any_eq_true.mpr ⟨j, List.mem_finRange j, legal⟩⟩⟩

private theorem static_movable {s : State} {i : Col} {front below : List Card} {bottom : Card}
    (shape : s.cols i = front ++ below) (run : isRun front = true)
    (last : front.getLast? = some bottom)
    (paid : (forcedRuns (if s.live then 2 else 0) below).2 < colBound s i)
    (movable : (∃ j : Col, s.cols j = []) ∨
      (front.length = 1 ∧ ((∃ j : Slot, s.free j = .empty) ∨
        ∃ suit rank, bottom = .num suit rank ∧ s.live = true ∧ points rank = lowest s suit)) ∨
      (∃ j : Col, (s.cols j).head?.any (canStack bottom) = true)) :
    staticCanReduce s = true := by
  obtain ⟨mark, top⟩ := pays_top shape run last paid
  apply Bool.or_eq_true_iff.mpr
  right
  apply List.any_eq_true.mpr
  refine ⟨i, List.mem_finRange i, ?_⟩
  simp only [top, mark, last, Bool.true_and, Option.any_some, Bool.or_eq_true_iff,
    Bool.and_eq_true_iff, List.any_eq_true, List.mem_finRange, true_and, List.isEmpty_iff, beq_iff_eq]
  rcases movable with empty | single | onto
  · exact .inl (.inl empty)
  · obtain ⟨one, slot | home⟩ := single
    · exact .inl (.inr ⟨one, .inl slot⟩)
    · obtain ⟨suit, rank, rfl, live, low⟩ := home
      exact .inl (.inr ⟨one, .inr (by simp [live, low])⟩)
  · exact .inr onto

private theorem home_requires_static {s raw : State} {p : Place}
    (ok : applyHome s p = some raw) (paid : baseLowerBound raw < baseLowerBound s) :
    staticCanReduce s = true := by
  obtain ⟨suit, rank, top, live, low, rfl⟩ := applyHome_shape ok
  obtain ⟨i, rfl, decreases⟩ := home_source_pays top paid
  have shape : s.cols i = [.num suit rank] ++ (s.cols i).tail := top_tail top
  exact static_movable shape rfl rfl decreases (.inr (.inl ⟨rfl, .inr ⟨suit, rank, rfl, live, low⟩⟩))

/-- Every raw action that actually decreases the base count passes the C++
    static gate. The converse need not hold if the destination gains a mark. -/
theorem raw_pays_implies_static {s raw : State} {a : Action}
    (ok : applyAction s a = some raw) (paid : baseLowerBound raw < baseLowerBound s) :
    staticCanReduce s = true := by
  cases a with
  | collect d j =>
    simp only [applyAction] at ok
    split at ok
    · rename_i ready
      obtain ⟨count, legal⟩ := Bool.and_eq_true_iff.mp ready
      exact static_collect (beq_iff_eq.mp count) legal
    · contradiction
  | toHomeCol i => exact home_requires_static (p := .col i) ok paid
  | toHomeFree j => exact home_requires_static (p := .free j) ok paid
  | freeToCol src dst =>
    simp only [applyAction] at ok
    cases h : s.top (.free src) with
    | none => simp [h] at ok
    | some card =>
      simp only [h, bind, Option.bind] at ok
      split at ok
      · cases ok
        have different : Place.free src ≠ .col dst := by simp
        have leave : (((s.pop (.free src)).setCol dst (card :: s.cols dst)).at (.free src)) =
            (s.at (.free src)).tail := pop_at_same s (.free src)
        obtain ⟨i, impossible, _⟩ := transfer_source_pays (s := s)
          (raw := (s.pop (.free src)).setCol dst (card :: s.cols dst)) rfl different [card]
          ((s.at (.free src)).tail) (top_tail h) leave (by simp [State.at, State.setCol]) (by
            intro p not_src not_dst
            cases p with
            | col k => simp [State.at, State.setCol, State.pop, State.setFree,
                show k ≠ dst from fun e => not_dst (congrArg Place.col e)]
            | free k => simp_all [State.at, State.setCol, State.pop, State.setFree]) paid
        contradiction
      · contradiction
  | colToFree src dst =>
    simp only [applyAction] at ok
    cases h : s.top (.col src) with
    | none => simp [h] at ok
    | some card =>
      simp only [h, bind, Option.bind] at ok
      split at ok
      · rename_i empty
        have slot : s.free dst = .empty := beq_iff_eq.mp empty
        cases ok
        have shape : s.cols src = [card] ++ (s.cols src).tail := top_tail h
        obtain ⟨i, eq, loss⟩ := transfer_source_pays (s := s)
          (raw := (s.pop (.col src)).setFree dst (.hold card)) rfl (show Place.col src ≠ .free dst by simp)
          [card] (s.cols src).tail shape (by simp [State.at, State.setFree, State.pop, State.setCol])
          (by simp [State.at, State.setFree, FreeCell.cards, slot]) (by
            intro p not_src not_dst
            cases p with
            | col k => simpa only [State.at, State.setFree] using pop_at_other s (.col src) (.col k) not_src
            | free k => simp [State.at, State.setFree, State.pop, State.setCol, show k ≠ dst from fun e => not_dst (congrArg Place.free e)]) paid
        cases eq
        exact static_movable shape rfl rfl loss (.inr (.inl ⟨rfl, .inl ⟨dst, slot⟩⟩))
      · contradiction
  | colToCol src dst n =>
    let front := (s.cols src).take n
    let below := (s.cols src).drop n
    simp only [applyAction] at ok
    change (front.getLast?.bind fun bottom =>
      if src != dst && front.length == n && isRun front && accepts bottom (s.cols dst)
      then some ((s.setCol src below).setCol dst (front ++ s.cols dst)) else none) = some raw at ok
    cases h : front.getLast? with
    | none => simp [h] at ok
    | some bottom =>
      simp only [h, Option.bind] at ok
      split at ok
      · rename_i legal
        simp only [Bool.and_eq_true, bne_iff_ne, beq_iff_eq] at legal
        obtain ⟨⟨⟨apart, _⟩, run⟩, dest⟩ := legal
        cases ok
        have shape : s.cols src = front ++ below := (List.take_append_drop n (s.cols src)).symm
        obtain ⟨i, eq, loss⟩ := transfer_source_pays (s := s)
          (raw := (s.setCol src below).setCol dst (front ++ s.cols dst)) rfl
          (show Place.col src ≠ .col dst by simpa using apart) front below shape
          (by simp [State.at, State.setCol, apart]) (by simp [State.at, State.setCol]) (by
            intro p not_src not_dst
            cases p with
            | col k => simp [State.at, State.setCol, show k ≠ src from fun e => not_src (congrArg Place.col e),
                show k ≠ dst from fun e => not_dst (congrArg Place.col e)]
            | free k => rfl) paid
        cases eq
        apply static_movable shape run h loss
        cases ds : s.cols dst with
        | nil => exact .inl ⟨dst, ds⟩
        | cons d rest => exact .inr (.inr ⟨dst, by simpa [accepts, ds] using dest⟩)
      · contradiction

theorem extraLookaheadBound_eq_one_of_static_false (s : State)
    (none : staticCanReduce s = false) : extraLookaheadBound s = 1 := by
  unfold extraLookaheadBound
  suffices all : (candidateActions s).all (keepsBase s) = true by simp [all]
  apply List.all_eq_true.mpr
  intro a _
  cases h : applyAction s a with
  | none => simp [keepsBase, h]
  | some raw =>
    simp only [keepsBase, h, decide_eq_true_eq]
    exact Nat.le_of_not_gt (fun paid => by simpa [none] using raw_pays_implies_static h paid)

def staticFallbackBound (s : State) : Nat :=
  if s.cards = [] then 0 else max 1 (baseLowerBound s + if staticCanReduce s then 0 else 1)

private theorem staticFallback_of_limit {s t : State} {a : Action}
    (limit : DragonLimit s) (edge : step s a = some t) :
    staticFallbackBound s ≤ staticFallbackBound t + 1 := by
  cases h : applyAction s a with
  | none => simp [step, h] at edge
  | some raw =>
    have outcome : autoReduce raw = t := by simpa [step, h] using edge
    have bounds : baseLowerBound s + (if staticCanReduce s then 0 else 1) ≤ baseLowerBound raw + 1 := by
      cases flag : staticCanReduce s with
      | true => simpa [flag] using raw_bound_of_limit limit h
      | false =>
        have le : baseLowerBound s ≤ baseLowerBound raw := Nat.le_of_not_gt (fun paid => by
          simpa [flag] using raw_pays_implies_static h paid)
        simpa [flag] using Nat.add_le_add_right le 1
    rw [← autoReduce_keeps_base_bound raw, outcome] at bounds
    by_cases first : s.cards = []
    · simp [staticFallbackBound, first]
    · by_cases last : t.cards = []
      · have zero := baseLowerBound_goal_zero last
        simp only [staticFallbackBound, first, last, ↓reduceIte]
        omega
      · simp only [staticFallbackBound, first, last, ↓reduceIte]
        omega

theorem staticFallbackBound_consistent {s t : State} {a : Action}
    (valid : ValidState s) (edge : step s a = some t) :
    staticFallbackBound s ≤ staticFallbackBound t + 1 :=
  staticFallback_of_limit valid.2.2.1 edge

theorem staticFallbackBound_admissible {s : State} {n : Nat}
    (valid : ValidState s) (win : WinsIn s n) : staticFallbackBound s ≤ n := by
  have limit : DragonLimit s := valid.2.2.1
  clear valid
  induction win with
  | @done board goal => simp [staticFallbackBound, show board.cards = [] from goal]
  | move edge _ ih =>
    exact Nat.le_trans (staticFallback_of_limit limit edge) (Nat.add_le_add_right (ih (limit_step limit edge)) 1)

def fastLowerBound_with_staticFallback (s : State) : Nat :=
  max (maxRingPackBound s) (staticFallbackBound s)

theorem fastLowerBound_with_staticFallback_consistent {s t : State} {a : Action}
    (valid : ValidState s) (edge : step s a = some t) :
    fastLowerBound_with_staticFallback s ≤ fastLowerBound_with_staticFallback t + 1 :=
  Nat.max_le.mpr ⟨Nat.le_trans (maxRingPackBound_consistent valid edge)
    (Nat.add_le_add_right (Nat.le_max_left ..) 1), Nat.le_trans (staticFallbackBound_consistent valid edge)
    (Nat.add_le_add_right (Nat.le_max_right ..) 1)⟩

theorem fastLowerBound_with_staticFallback_admissible {s : State} {n : Nat}
    (valid : ValidState s) (win : WinsIn s n) : fastLowerBound_with_staticFallback s ≤ n :=
  Nat.max_le.mpr ⟨maxRingPackBound_admissible valid win, staticFallbackBound_admissible valid win⟩

end Shenzhen
