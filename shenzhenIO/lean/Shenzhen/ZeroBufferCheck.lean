import Shenzhen.ZeroBuffer

namespace Shenzhen.ZeroBuffer

private def allCards : List Card :=
  [.r, .g, .b].flatMap (fun suit => (List.finRange 9).map (Card.num suit)) ++
    [.dragon .bai, .dragon .fa, .dragon .zh, .flower]

private theorem mem_allCards (card : Card) : card ∈ allCards := by
  cases card with
  | num suit rank => cases suit <;> simp [allCards, List.mem_finRange]
  | dragon d => cases d <;> simp [allCards]
  | flower => simp [allCards]

private def noHomeCheck (b : Barrier) : Card → Bool
  | .flower => false
  | .dragon _ => true
  | .num suit rank => decide (lowest b.core suit < points rank)

private theorem noHomeCheck_sound {b : Barrier} {c : Card} (yes : noHomeCheck b c = true) :
    b.noHome c := by
  cases c <;> simp_all [noHomeCheck, Barrier.noHome]

def noStackCheck (b : Barrier) (card : Card) : Bool :=
  allCards.all (fun target => !(b.support target && canStack card target))

theorem noStackCheck_sound {b : Barrier} {card : Card} (yes : noStackCheck b card = true) :
    b.noStack card := by
  intro target support
  have blocked := List.all_eq_true.mp yes target (mem_allCards target)
  simpa [support] using blocked

private def topSupportCheck (b : Barrier) : Card → Bool
  | .num suit rank => b.support (.num suit rank)
  | _ => true

private def runCheck (b : Barrier) (run : List Card) : Bool :=
  match run.getLast? with
  | none => true
  | some bottom => !isRun run || noStackCheck b bottom

private def columnCheck (b : Barrier) (i : Col) : Bool :=
  match (b.cols i).head? with
  | none => false
  | some top =>
    topSupportCheck b top && noHomeCheck b top &&
      (List.range ((b.cols i).length + 1)).all (fun n => runCheck b ((b.cols i).take n))

private theorem columnCheck_parts {b : Barrier} {i : Col} {top : Card}
    (head : (b.cols i).head? = some top) (yes : columnCheck b i = true) :
    topSupportCheck b top = true ∧ noHomeCheck b top = true ∧
      ∀ run : List Card, run.IsPrefix (b.cols i) → runCheck b run = true := by
  simp only [columnCheck, head, Bool.and_eq_true_iff] at yes
  refine ⟨yes.1.1, yes.1.2, ?_⟩
  intro run initial
  obtain ⟨rest, shape⟩ := initial
  have length : run.length ∈ List.range ((b.cols i).length + 1) := by
    rw [← shape]
    simp only [List.mem_range, List.length_append]
    omega
  have verified := List.all_eq_true.mp yes.2 run.length length
  simpa [← shape] using verified

private def cellCheck (b : Barrier) (j : Slot) : Bool :=
  match b.free j with
  | .locked => true
  | .fixed card =>
    noHomeCheck b card && noStackCheck b card &&
      match card with
      | .dragon d => decide (exposedCount b.core (.dragon d) < 4)
      | _ => true
  | .reserved d =>
    !(b.core.cards.contains (.dragon d)) &&
      (List.finRange 3).all fun k => decide (b.free k = .reserved d → j = k)

private def closedCheck (b : Barrier) : Bool :=
  (List.finRange 8).all (columnCheck b) && (List.finRange 3).all (cellCheck b)

private theorem closedCheck_sound {b : Barrier} (yes : closedCheck b = true) : Closed b := by
  obtain ⟨cols, cells⟩ := Bool.and_eq_true_iff.mp yes
  have col_ok (i : Col) := List.all_eq_true.mp cols i (List.mem_finRange i)
  have cell_ok (j : Slot) := List.all_eq_true.mp cells j (List.mem_finRange j)
  constructor
  · intro i empty
    have yes := col_ok i
    simp [columnCheck, empty] at yes
  · intro i suit rank head
    exact (columnCheck_parts head (col_ok i)).1
  · intro i card head
    exact noHomeCheck_sound (columnCheck_parts head (col_ok i)).2.1
  · intro i run bottom contained legal last
    cases head : (b.cols i).head? with
    | none =>
      have yes := col_ok i
      simp [columnCheck, head] at yes
    | some top =>
      have blocked := (columnCheck_parts head (col_ok i)).2.2 run contained
      apply noStackCheck_sound
      simpa [runCheck, last, legal] using blocked
  · intro j card fixed
    have yes := cell_ok j
    simp only [cellCheck, fixed, Bool.and_eq_true_iff] at yes
    exact noHomeCheck_sound yes.1.1
  · intro j card fixed
    have yes := cell_ok j
    simp only [cellCheck, fixed, Bool.and_eq_true_iff] at yes
    exact noStackCheck_sound yes.1.2
  · intro j k d reserved another
    have yes := cell_ok j
    simp only [cellCheck, reserved, Bool.and_eq_true_iff] at yes
    exact (of_decide_eq_true (List.all_eq_true.mp yes.2 k (List.mem_finRange k))) another
  · rintro d ⟨j, reserved⟩
    have yes := cell_ok j
    simp only [cellCheck, reserved, Bool.and_eq_true_iff] at yes
    simpa using yes.1
  · intro j d fixed
    have yes := cell_ok j
    simp only [cellCheck, fixed, Bool.and_eq_true_iff, decide_eq_true_eq] at yes
    exact yes.2

private def looseCheck (b : Barrier) : Card → Bool
  | .flower => true
  | .dragon d => (List.finRange 3).any fun j => decide (b.free j = .reserved d)
  | .num suit rank => b.support (.num suit rank)

private theorem looseCheck_sound {b : Barrier} {card : Card} (yes : looseCheck b card = true) :
    b.loose card := by
  cases card with
  | flower => trivial
  | dragon d =>
    obtain ⟨j, _, reserved⟩ := List.any_eq_true.mp yes
    exact ⟨j, of_decide_eq_true reserved⟩
  | num suit rank => exact yes

private def matchesCheck : Cell → FreeCell → Bool
  | .locked, actual => decide (actual = .locked)
  | .fixed card, actual => decide (actual = .hold card)
  | .reserved d, actual => decide (actual = .hold (.dragon d) ∨ actual = .locked)

private theorem matchesCheck_sound {cell : Cell} {actual : FreeCell}
    (yes : matchesCheck cell actual = true) : cell.matches actual := by
  cases cell <;> unfold Cell.matches <;> exact of_decide_eq_true yes

private def coversCheck (b : Barrier) (s : State) : Bool :=
  (List.finRange 8).all (fun i =>
    let n := (s.cols i).length - (b.cols i).length
    decide ((s.cols i).drop n = b.cols i) && ((s.cols i).take n).all (looseCheck b)) &&
  (List.finRange 3).all (fun j => matchesCheck (b.free j) (s.free j))

private theorem coversCheck_sound {b : Barrier} {s : State} (yes : coversCheck b s = true) : Covers b s := by
  obtain ⟨cols, slots⟩ := Bool.and_eq_true_iff.mp yes
  refine ⟨?_, fun j => matchesCheck_sound (List.all_eq_true.mp slots j (List.mem_finRange j))⟩
  intro i
  let n := (s.cols i).length - (b.cols i).length
  have opts : (decide ((s.cols i).drop n = b.cols i) && ((s.cols i).take n).all (looseCheck b)) =
      true := List.all_eq_true.mp cols i (List.mem_finRange i)
  obtain ⟨tail, loose⟩ := Bool.and_eq_true_iff.mp opts
  refine ⟨(s.cols i).take n, ?_, fun card mem => looseCheck_sound (List.all_eq_true.mp loose card mem)⟩
  rw [← of_decide_eq_true tail, List.take_append_drop]

/-- A checker for a proposed saturation witness, independent of the procedure
    or representation used to find the witness. -/
def verify (s : State) (b : Barrier) : Bool := closedCheck b && coversCheck b s

theorem verify_sound {s : State} {b : Barrier} (yes : verify s b = true) (n : Nat) : ¬ WinsIn s n :=
  no_win_of_closed_barrier (closedCheck_sound (Bool.and_eq_true_iff.mp yes).1)
    (coversCheck_sound (Bool.and_eq_true_iff.mp yes).2)

def addSupport (b : Barrier) (cards : List Card) : Barrier :=
  { b with support := fun c => b.support c || cards.contains c }

def exposedColumns (b : Barrier) : List Card :=
  (List.finRange 8).filterMap fun i => (b.cols i).head?

def home (b : Barrier) : Card → Bool
  | .num suit rank => decide (points rank = lowest b.core suit)
  | _ => false

def readyCollection (b : Barrier) (d : Dragon) : Bool :=
  (exposedCount b.core (.dragon d) == 4) &&
    (List.finRange 3).any (fun j => decide (b.free j = .fixed (.dragon d)))

def canOpenSlot (b : Barrier) (j : Slot) : Bool :=
  match b.free j with
  | .fixed (.dragon d) =>
    readyCollection b d &&
      decide (1 < (List.finRange 3).countP fun k => decide (b.free k = .fixed (.dragon d)))
  | .fixed card => home b card || !noStackCheck b card
  | _ => false

def topTrim (b : Barrier) (ready : Dragon → Bool) (cards : List Card) : Nat :=
  match cards.head? with
    | none => 0
    | some (.dragon d) => if ready d then 1 else 0
    | some .flower => 1
    | some card => if home b card then 1 else 0

def canTrimRun (b : Barrier) (run : List Card) : Bool :=
  run.getLast?.any (fun bottom => isRun run && !noStackCheck b bottom)

def trimCount (b : Barrier) (ready : Dragon → Bool) (cards : List Card) : Nat :=
  (List.range (cards.length + 1)).foldl
    (fun best n => if canTrimRun b (cards.take n) then max best n else best) (topTrim b ready cards)

def reserveReady (b : Barrier) (ready : Dragon → Bool) : Barrier :=
  { b with free := fun j =>
      match b.free j with
      | .fixed (.dragon d) => if ready d then .reserved d else b.free j
      | cell => cell }

def trimColumn (b : Barrier) (i : Col) (n : Nat) : Barrier :=
  { addSupport b ((b.cols i).take n) with cols :=
      fun k => if k = i then (b.cols i).drop n else b.cols k }

def trimOne (ready : Dragon → Bool) (entry : Barrier × Bool) (i : Col) :
    Option (Barrier × Bool) :=
  let (b, changed) := entry
  let n := trimCount b ready (b.cols i)
  if ((b.cols i).drop n).isEmpty then none else
    some (trimColumn b i n, changed || n != 0)

/-- One relaxation pass. Its support set includes every exposed or removed
    numeric card, even when the actual move making it available is impossible. -/
def relaxRound (b : Barrier) : Option (Barrier × Bool) := do
  let exposed := addSupport b (exposedColumns b)
  if (List.finRange 3).any (canOpenSlot exposed) then none else
    let collect := readyCollection exposed
    (List.finRange 8).foldlM (trimOne collect) (reserveReady exposed collect, false)

def saturate : Nat → Barrier → Option Barrier
  | 0, _ => none
  | fuel + 1, b => do
    let (next, changed) ← relaxRound b
    if changed then saturate fuel next else some next

def initialBarrier (s : State) : Barrier :=
  ⟨s.cols, fun j =>
      match s.free j with
      | .hold card => .fixed card
      | _ => .locked, fun _ => false⟩

def hasEmptySlot (s : State) : Bool :=
  (List.finRange 3).any (fun j => decide (s.free j = .empty))

/-- Reference implementation of the zero-buffer relaxation. A positive
    answer requires the resulting fixed-point certificate to pass verification. -/
def blockedWithoutBuffer (s : State) : Bool :=
  if !s.live || (List.finRange 8).any (fun i => (s.cols i).isEmpty) ||
      hasEmptySlot s then false
  else
    match saturate (s.cards.length + 1) (initialBarrier s) with
    | none => false
    | some b => verify s b

theorem blockedWithoutBuffer_sound {s : State} (blocked : blockedWithoutBuffer s = true)
    (n : Nat) : ¬ WinsIn s n := by
  unfold blockedWithoutBuffer at blocked
  split at blocked
  · contradiction
  · split at blocked
    · contradiction
    · exact verify_sound blocked n

end Shenzhen.ZeroBuffer
