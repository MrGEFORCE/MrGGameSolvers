import Shenzhen.Collection.Drag
import Shenzhen.Collection.HomeReplay

namespace Shenzhen.ZeroBuffer

open CollectionReplay

/-- A held card that the relaxation collected may still be present in its
    original slot. Either way, the slot cannot provide an empty buffer. -/
inductive Cell where
  | locked
  | fixed (card : Card)
  | reserved (dragon : Dragon)
  deriving DecidableEq

def Cell.core : Cell → FreeCell
  | .locked | .reserved _ => .locked
  | .fixed card => .hold card

def Cell.matches : Cell → FreeCell → Prop
  | .locked, actual => actual = .locked
  | .fixed card, actual => actual = .hold card
  | .reserved d, actual => actual = .hold (.dragon d) ∨ actual = .locked

/-- The retained column suffixes, the fixed free cells, and the accumulated
    stack targets at saturation of the relaxation. -/
structure Barrier where
  cols : Col → List Card
  free : Slot → Cell
  support : Card → Bool

def Barrier.core (b : Barrier) : State := ⟨b.cols, fun j => (b.free j).core, true⟩

def Barrier.relaxed (b : Barrier) (d : Dragon) : Prop := ∃ j, b.free j = .reserved d

def Barrier.loose (b : Barrier) : Card → Prop
  | .flower => True
  | .dragon d => b.relaxed d
  | .num suit rank => b.support (.num suit rank) = true

def Barrier.noHome (b : Barrier) : Card → Prop
  | .flower => False
  | .dragon _ => True
  | .num suit rank => lowest b.core suit < points rank

def Barrier.noStack (b : Barrier) (card : Card) : Prop :=
  ∀ target, b.support target = true → canStack card target = false

structure Closed (b : Barrier) : Prop where
  nonempty : ∀ i, b.cols i ≠ []
  exposedSupport : ∀ i suit rank, (b.cols i).head? = some (.num suit rank) →
    b.support (.num suit rank) = true
  columnNoHome : ∀ i card, (b.cols i).head? = some card → b.noHome card
  columnNoStack : ∀ i (run : List Card) bottom,
    run.IsPrefix (b.cols i) → isRun run = true → run.getLast? = some bottom → b.noStack bottom
  cellNoHome : ∀ j card, b.free j = .fixed card → b.noHome card
  cellNoStack : ∀ j card, b.free j = .fixed card → b.noStack card
  reservedUnique : ∀ j k d, b.free j = .reserved d → b.free k = .reserved d → j = k
  relaxedAbsent : ∀ d, b.relaxed d → Card.dragon d ∉ b.core.cards
  fixedCannotCollect : ∀ j d, b.free j = .fixed (.dragon d) →
    exposedCount b.core (.dragon d) < 4

/-- Actual states may retain or move loose cards above the barrier.
    Fixed cells and frozen suffixes stay in place. -/
structure Covers (b : Barrier) (s : State) : Prop where
  cols : ∀ i, ∃ front, s.cols i = front ++ b.cols i ∧ ∀ card ∈ front, b.loose card
  free : ∀ j, (b.free j).matches (s.free j)

private theorem member_at (s : State) (p : Place) {c : Card} (h : c ∈ s.at p) : c ∈ s.cards :=
  List.mem_flatMap_of_mem (mem_places p) h

theorem core_cards_sublist {b : Barrier} {s : State} (state : Covers b s) :
    b.core.cards.Sublist s.cards := by
  apply flatMap_sublist
  intro p
  cases p with
  | col i =>
    obtain ⟨front, shape, _⟩ := state.cols i
    change (b.cols i).Sublist (s.cols i)
    rw [shape]
    exact List.sublist_append_right _ _
  | free j =>
    have matched := state.free j
    cases cell : b.free j with
    | locked | reserved => simp [Barrier.core, State.at, cell, Cell.core, FreeCell.cards]
    | fixed c =>
      have actual : s.free j = .hold c := by simpa [cell, Cell.matches] using matched
      simp [Barrier.core, State.at, actual, cell, Cell.core]

private theorem core_subset {b : Barrier} {s : State} (state : Covers b s) :
    ∀ card ∈ b.core.cards, card ∈ s.cards :=
  fun _ mem => (core_cards_sublist state).subset mem

private theorem column_nonempty {b : Barrier} {s : State} (closed : Closed b) (state : Covers b s) (i : Col) :
    s.cols i ≠ [] := by
  obtain ⟨front, shape, _⟩ := state.cols i
  simp [shape, closed.nonempty i]

private theorem cell_not_empty {b : Barrier} {s : State} (state : Covers b s) (j : Slot) :
    s.free j ≠ .empty := by
  have matched := state.free j
  cases cell : b.free j <;> simp only [cell, Cell.matches] at matched
  · simp [matched]
  · simp [matched]
  · rcases matched with h | h <;> simp [h]

private theorem canStack_target_num {a target : Card} (fits : canStack a target = true) :
    ∃ suit rank, target = .num suit rank := by
  cases a <;> cases target <;> try contradiction
  exact ⟨_, _, rfl⟩

private theorem support_of_top {b : Barrier} {s : State} (closed : Closed b) (state : Covers b s)
    {i : Col} {a target : Card} (top : (s.cols i).head? = some target) (fits : canStack a target = true) :
    b.support target = true := by
  obtain ⟨suit, rank, rfl⟩ := canStack_target_num fits
  obtain ⟨front, shape, loose⟩ := state.cols i
  cases front with
  | nil => exact closed.exposedSupport i suit rank (by simpa [shape] using top)
  | cons head rest =>
    have same : head = .num suit rank := by simpa [shape] using top
    exact loose (.num suit rank) (by simp [same])

private theorem stack_target {b : Barrier} {s : State} (closed : Closed b) (state : Covers b s)
    {i : Col} {card : Card} (accepted : accepts card (s.cols i) = true) :
    ∃ target, b.support target = true ∧ canStack card target = true := by
  cases shape : s.cols i with
  | nil => exact False.elim (column_nonempty closed state i shape)
  | cons target rest =>
    have fits : canStack card target = true := by simpa [shape, accepts] using accepted
    have top : (s.cols i).head? = some target := by simp [shape]
    exact ⟨target, support_of_top closed state top fits, fits⟩

private def homeCandidate (s : State) : Card → Prop
  | .flower => True
  | .dragon _ => False
  | .num suit rank => points rank = lowest s suit

private theorem blocked_home {b : Barrier} {s : State} (state : Covers b s) {card : Card}
    (blocked : b.noHome card) (home : homeCandidate s card) : False := by
  cases card with
  | flower => exact blocked
  | dragon => exact home
  | num suit rank =>
    have low : lowest s suit ≤ lowest b.core suit :=
      (le_lowestIn_iff _ suit _ (lowestIn_le_ten _ _)).mpr
        (fun _ present => lowest_le_of_mem (core_subset state _ present))
    change lowest b.core suit < points rank at blocked
    change points rank = lowest s suit at home
    omega

private theorem covers_pop {b : Barrier} {s : State} (closed : Closed b) (state : Covers b s)
    {p : Place} {card : Card} (top : s.top p = some card) (home : homeCandidate s card) :
    Covers b (s.pop p) := by
  cases p with
  | free j =>
    have matched := state.free j
    cases cell : b.free j <;> simp only [cell, Cell.matches] at matched
    · simp [State.top, State.at, FreeCell.cards, matched] at top
    · rename_i c
      have same : c = card := by simpa [State.top, State.at, FreeCell.cards, matched] using top
      subst c
      exact False.elim (blocked_home state (closed.cellNoHome j card cell) home)
    · rename_i d
      rcases matched with held | locked
      · have same : Card.dragon d = card := by simpa [State.top, State.at, FreeCell.cards, held] using top
        subst card
        exact False.elim home
      · simp [State.top, State.at, FreeCell.cards, locked] at top
  | col i =>
    refine ⟨?_, state.free⟩
    intro j
    by_cases same : j = i
    · subst j
      obtain ⟨front, shape, loose⟩ := state.cols i
      cases front with
      | nil =>
        have fixed_top : (b.cols i).head? = some card := by simpa [State.top, State.at, shape] using top
        exact False.elim (blocked_home state (closed.columnNoHome i card fixed_top) home)
      | cons head rest =>
        exact ⟨rest, by simp [State.pop, State.setCol, shape],
          fun c mem => loose c (List.mem_cons_of_mem head mem)⟩
    · simpa [State.pop, State.setCol, same] using state.cols j

private theorem covers_auto {b : Barrier} {s t : State} (closed : Closed b) (state : Covers b s)
    (auto : AutoStep s t) : Covers b t := by
  cases auto with
  | pop p ready =>
    cases top : s.top p with
    | none => simp [readyAt, top] at ready
    | some c =>
      apply covers_pop closed state top
      cases c with
      | flower => trivial
      | dragon => simp [readyAt, top, autoReady] at ready
      | num suit rank =>
        simpa [homeCandidate] using
          (show points rank = lowest s suit from by
            simp [readyAt, top, autoReady] at ready
            exact ready.1)

private theorem isRun_suffix {front tail : List Card} (nonempty : tail ≠ [])
    (run : isRun (front ++ tail) = true) : isRun tail = true := by
  induction front with
  | nil => exact run
  | cons a rest ih =>
    have hne : rest ++ tail ≠ [] := by simp [nonempty]
    cases h : rest ++ tail with
    | nil => contradiction
    | cons c cs =>
      apply ih
      simp only [List.cons_append, h, isRun, Bool.and_eq_true_iff] at run
      simpa only [h] using run.2

private theorem split_before_barrier {b : Barrier} {i : Col} {front moving remaining : List Card}
    {bottom target : Card} (closed : Closed b) (shape : front ++ b.cols i = moving ++ remaining)
    (run : isRun moving = true) (last : moving.getLast? = some bottom)
    (support : b.support target = true) (fits : canStack bottom target = true) :
    ∃ rest, front = moving ++ rest ∧ remaining = rest ++ b.cols i := by
  have front_prefix : front.IsPrefix (front ++ b.cols i) := ⟨_, rfl⟩
  have moving_prefix : moving.IsPrefix (front ++ b.cols i) := ⟨_, shape.symm⟩
  rcases List.prefix_or_prefix_of_prefix moving_prefix front_prefix with shorter | longer
  · obtain ⟨rest, eq⟩ := shorter
    refine ⟨rest, eq.symm, ?_⟩
    rw [← eq, List.append_assoc] at shape
    exact (List.append_cancel_left shape).symm
  · obtain ⟨segment, eq⟩ := longer
    have tailEq : b.cols i = segment ++ remaining := by
      rw [← eq, List.append_assoc] at shape
      exact List.append_cancel_left shape
    by_cases empty : segment = []
    · subst segment
      simp at eq tailEq
      exact ⟨[], by simpa using eq, by simpa using tailEq.symm⟩
    · have remaining_run : isRun segment = true := isRun_suffix empty (eq.symm ▸ run)
      have bottom_eq : segment.getLast? = some bottom := by
        have hasLast := List.getLast?_eq_some_getLast (l := segment) empty
        rw [← eq, List.getLast?_append, hasLast] at last
        exact hasLast.trans last
      have blocked := closed.columnNoStack i segment bottom ⟨_, tailEq.symm⟩ remaining_run bottom_eq target support
      exact False.elim (Bool.false_ne_true (blocked.symm.trans fits))

private theorem covers_drag {b : Barrier} {s raw : State} {src dst : Place}
    (closed : Closed b) (state : Covers b s) (hop : BufferHop src dst) (n : Nat)
    (edge : applyAction s (dragAction hop n) = some raw) : Covers b raw := by
  obtain ⟨moving, remain, shape, run, drop, rfl, resized⟩ := drag_decompose hop n edge
  clear edge resized
  have nonempty : moving ≠ [] := by intro h; simp [h, isRun] at run
  cases hop with
  | colToFree i j => exact False.elim (cell_not_empty state j drop.2)
  | freeToCol j i =>
    obtain ⟨bottom, last, legal⟩ := drop
    obtain ⟨target, support, fits⟩ := stack_target closed state legal
    have matched := state.free j
    have held : s.free j = .hold bottom := by
      cases cell : s.free j with
      | empty | locked =>
        have empty : moving = [] ∧ remain = [] := by simpa [State.at, cell, FreeCell.cards] using shape
        exact False.elim (nonempty empty.1)
      | hold card =>
        cases moving with
        | nil => contradiction
        | cons a rest =>
          have parts : card = a ∧ [] = rest ++ remain := by
            simpa only [State.at, cell, FreeCell.cards, List.cons_append, List.cons.injEq] using shape
          have rest_empty := (List.append_eq_nil_iff.mp parts.2.symm).1
          simp [rest_empty, ← parts.1] at last
          simp [last]
    cases cell : b.free j with
    | locked => simp [cell, Cell.matches, held] at matched
    | fixed c =>
      have same : bottom = c := by simpa [cell, Cell.matches, held] using matched
      symm at same
      subst c
      have noStack := closed.cellNoStack j bottom cell target support
      exact False.elim (Bool.false_ne_true (noStack.symm.trans fits))
    | reserved d =>
      have same : bottom = .dragon d := by simpa [cell, Cell.matches, held] using matched
      simp [same] at fits
      cases target <;> contradiction
  | colToCol diff =>
    rename_i i j
    have hop : BufferHop (.col i) (.col j) := .colToCol diff
    obtain ⟨bottom, last, legal⟩ := drop
    obtain ⟨target, support, fits⟩ := stack_target closed state legal
    obtain ⟨front, front_shape, loose⟩ := state.cols i
    have full_shape : front ++ b.cols i = moving ++ remain := front_shape.symm.trans shape
    obtain ⟨rest, cutting, tail⟩ := split_before_barrier closed full_shape run last support fits
    have moved_loose : ∀ c ∈ moving, b.loose c := by
      intro c mem
      exact loose c (cutting ▸ List.mem_append_left rest mem)
    refine ⟨?_, state.free⟩
    intro k
    by_cases source : k = i
    · subst k
      have after : (dragRaw s (.col i) (.col j) moving remain).cols i = remain :=
        drag_at_src hop shape nonempty
      exact ⟨rest, after.trans tail, fun c mem => loose c (cutting ▸ List.mem_append_right moving mem)⟩
    · by_cases destination : k = j
      · subst k
        obtain ⟨old, old_shape, old_loose⟩ := state.cols j
        have after : (dragRaw s (.col i) (.col j) moving remain).cols j = moving ++ s.cols j :=
          drag_at_dst hop ⟨bottom, last, legal⟩
        refine ⟨moving ++ old, by rw [after, old_shape, List.append_assoc], ?_⟩
        intro c mem
        exact (List.mem_append.mp mem).elim (moved_loose c) (old_loose c)
      · obtain ⟨old, old_shape, old_loose⟩ := state.cols k
        have after : (dragRaw s (.col i) (.col j) moving remain).cols k = s.cols k :=
          drag_at_other s (.col i) (.col j) (.col k) moving remain (by simp [source])
            (by simp [destination])
        exact ⟨old, after.trans old_shape, old_loose⟩

private theorem held_dragon_kind {b : Barrier} {s : State} (state : Covers b s) {j : Slot} {d : Dragon}
    (held : s.free j = .hold (.dragon d)) :
    b.free j = .fixed (.dragon d) ∨ b.free j = .reserved d := by
  have matched := state.free j
  cases cell : b.free j <;> simp_all [Cell.matches]

private theorem no_fixed_relaxed {b : Barrier} (closed : Closed b) {d : Dragon} (relaxed : b.relaxed d)
    {j : Slot} (fixed : b.free j = .fixed (.dragon d)) : False := by
  apply closed.relaxedAbsent d relaxed
  apply member_at b.core (.free j)
  simp [Barrier.core, State.at, fixed, Cell.core, FreeCell.cards]

private theorem exposed_nonrelaxed {b : Barrier} {s : State} (state : Covers b s)
    {d : Dragon} (fixed : ¬ b.relaxed d) {p : Place} (top : s.top p = some (.dragon d)) :
    b.core.top p = some (.dragon d) := by
  cases p with
  | col i =>
    obtain ⟨front, shape, loose⟩ := state.cols i
    cases front with
    | nil => simpa [State.top, State.at, Barrier.core, shape] using top
    | cons c rest =>
      have same : c = .dragon d := by simpa [State.top, State.at, shape] using top
      exact False.elim (fixed (loose (.dragon d) (by simp [same])))
  | free j =>
    have held : s.free j = .hold (.dragon d) := by
      cases cell : s.free j <;> simp_all [State.top, State.at, FreeCell.cards]
    rcases held_dragon_kind state held with regular | reserved
    · simp [Barrier.core, State.top, State.at, regular, Cell.core, FreeCell.cards]
    · exact False.elim (fixed ⟨j, reserved⟩)

private theorem countP_le_of_imp {α : Type} {a b : α → Bool} (xs : List α)
    (implies : ∀ x, a x = true → b x = true) : xs.countP a ≤ xs.countP b := by
  induction xs with
  | nil => simp
  | cons x rest ih =>
    cases h : a x
    · cases other : b x <;> simp [h, other] <;> omega
    · simp [h, implies x h, ih]

private theorem covers_collect {b : Barrier} {s : State} (closed : Closed b) (state : Covers b s)
    (d : Dragon) (slot : Slot) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) : Covers b (collectDragons s d slot) := by
  have held : s.free slot = .hold (.dragon d) := by
    simp only [collectionSlot, Bool.or_eq_true, beq_iff_eq] at legal
    exact legal.resolve_left (cell_not_empty state slot)
  have relaxed : b.relaxed d := by
    apply Classical.byContradiction
    intro not_relaxed
    rcases held_dragon_kind state held with fixed | reserved
    · have count : exposedCount s (.dragon d) ≤ exposedCount b.core (.dragon d) := by
        apply countP_le_of_imp
        exact fun _ top => beq_iff_eq.mpr (exposed_nonrelaxed state not_relaxed (beq_iff_eq.mp top))
      have fewer := closed.fixedCannotCollect slot d fixed
      omega
    · exact not_relaxed ⟨slot, reserved⟩
  have reserved : b.free slot = .reserved d :=
    (held_dragon_kind state held).resolve_left (no_fixed_relaxed closed relaxed)
  refine ⟨?_, ?_⟩
  · intro i
    obtain ⟨front, shape, loose⟩ := state.cols i
    change ∃ front, (collectDragons s d slot).at (.col i) = front ++ b.cols i ∧
      ∀ card ∈ front, b.loose card
    rw [collected_at s d slot legal (.col i)]
    by_cases top : s.top (.col i) = some (.dragon d)
    · rw [ite_eq_left top]
      cases front with
      | nil =>
        exfalso
        apply closed.relaxedAbsent d relaxed
        apply top_mem_cards (s := b.core) (p := .col i)
        simpa [State.top, State.at, Barrier.core, shape] using top
      | cons c rest =>
        exact ⟨rest, by simp [State.at, shape], fun a mem => loose a (List.mem_cons_of_mem c mem)⟩
    · exact ⟨front, by simpa [top, State.at] using shape, loose⟩
  · intro j
    by_cases same : j = slot
    · subst j
      simp [reserved, collectDragons, Cell.matches]
    · have other : s.free j ≠ .hold (.dragon d) := by
        intro also
        rcases held_dragon_kind state also with fixed | another
        · exact no_fixed_relaxed closed relaxed fixed
        · exact same (closed.reservedUnique j slot d another reserved)
      simpa [collectDragons, same, other] using state.free j

private theorem covers_manual {b : Barrier} {s raw : State} {a : Action}
    (closed : Closed b) (state : Covers b s) (edge : applyAction s a = some raw) : Covers b raw := by
  cases a with
  | collect d slot =>
    simp only [applyAction] at edge
    split at edge
    · rename_i guard
      cases edge
      obtain ⟨exposed, legal⟩ := Bool.and_eq_true_iff.mp guard
      exact covers_collect closed state d slot (beq_iff_eq.mp exposed) legal
    · contradiction
  | toHomeCol i =>
    obtain ⟨_, _, top, _, low, rfl⟩ := home_shape edge
    exact covers_pop closed state top low
  | toHomeFree j =>
    obtain ⟨_, _, top, _, low, rfl⟩ := home_shape edge
    exact covers_pop closed state top low
  | colToCol i j n =>
    have different : i ≠ j := by
      intro same
      subst j
      cases last : ((s.cols i).take n).getLast? <;> simp [applyAction, last] at edge
    exact covers_drag closed state (.colToCol different) n edge
  | colToFree i j => exact covers_drag closed state (.colToFree i j) 1 edge
  | freeToCol j i => exact covers_drag closed state (.freeToCol j i) 1 edge

private theorem covers_autoSteps {b : Barrier} {s t : State} (closed : Closed b) (state : Covers b s)
    (trace : AutoSteps s t) : Covers b t := by
  induction trace with
  | refl => exact state
  | step edge _ ih => exact ih (covers_auto closed state edge)

theorem covers_step {b : Barrier} {s t : State} {a : Action}
    (closed : Closed b) (state : Covers b s) (edge : step s a = some t) : Covers b t := by
  cases applied : applyAction s a with
  | none => simp [step, applied] at edge
  | some raw =>
    have same : autoReduce raw = t := by simpa [step, applied] using edge
    rw [← same]
    exact covers_autoSteps closed (covers_manual closed state applied) (autoReduce_spec raw).1

/-- A closed zero-buffer barrier is preserved along every legal route, so
    each column retains at least one card and the goal is unreachable. -/
theorem no_win_of_closed_barrier {b : Barrier} {s : State}
    (closed : Closed b) (state : Covers b s) {n : Nat} : ¬ WinsIn s n := by
  intro win
  induction win with
  | @done s goal =>
    have nonempty := column_nonempty closed state 0
    cases col : s.cols 0 with
    | nil => exact nonempty col
    | cons c rest =>
      have present : c ∈ s.cards := member_at s (.col 0) (by simp [State.at, col])
      simp [show s.cards = [] from goal] at present
  | move edge _ ih => exact ih (covers_step closed state edge)

end Shenzhen.ZeroBuffer
