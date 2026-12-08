import Lean

namespace Shenzhen

inductive Suit where
  | r | g | b
  deriving DecidableEq, Repr

abbrev Rank := Fin 9
def points (r : Rank) : Nat := r.val + 1

inductive Dragon where
  | bai | fa | zh
  deriving DecidableEq, Repr

inductive Card where
  | num (s : Suit) (rank : Rank)
  | dragon (d : Dragon)
  | flower
  deriving DecidableEq, Repr

inductive FreeCell where
  | empty
  | hold (card : Card)
  | locked
  deriving DecidableEq, Repr

abbrev Col := Fin 8
abbrev Slot := Fin 3

inductive Place where
  | col (i : Col)
  | free (i : Slot)
  deriving DecidableEq, Repr

def places : List Place :=
  (List.finRange 8).map Place.col ++ (List.finRange 3).map Place.free

theorem mem_places (p : Place) : p ∈ places := by
  cases p with
  | col i => exact List.mem_append_left _ (List.mem_map_of_mem (List.mem_finRange i))
  | free i => exact List.mem_append_right _ (List.mem_map_of_mem (List.mem_finRange i))

structure State where
  /-- Each column is written top first. -/
  cols : Col → List Card
  free : Slot → FreeCell
  live : Bool

def FreeCell.cards : FreeCell → List Card
  | .hold c => [c]
  | _ => []

def State.at (s : State) : Place → List Card
  | .col i => s.cols i
  | .free j => (s.free j).cards

def State.cards (s : State) : List Card := places.flatMap s.at
def State.top (s : State) (p : Place) : Option Card := (s.at p).head?

def ValidState (s : State) : Prop :=
  (∀ suit rank, s.cards.count (.num suit rank) ≤ 1) ∧
  s.cards.count .flower ≤ 1 ∧
  (∀ d, s.cards.count (.dragon d) ≤ 4) ∧
  (∀ j, s.free j ≠ .hold .flower)

def isGoal (s : State) : Prop := s.cards = []

def State.setCol (s : State) (i : Col) (cards : List Card) : State :=
  { s with cols := fun j => if j = i then cards else s.cols j }

def State.setFree (s : State) (i : Slot) (cell : FreeCell) : State :=
  { s with free := fun j => if j = i then cell else s.free j }

def State.pop (s : State) : Place → State
  | .col i => s.setCol i (s.cols i).tail
  | .free j => s.setFree j (if s.free j = .locked then .locked else .empty)

@[simp] theorem pop_live (s : State) (p : Place) : (s.pop p).live = s.live := by
  cases p with
  | col i => rfl
  | free i => rfl

theorem pop_at_same (s : State) (p : Place) : (s.pop p).at p = (s.at p).tail := by
  cases p with
  | col i => simp [State.pop, State.at, State.setCol]
  | free i => cases h : s.free i <;> simp [State.pop, State.at, State.setFree, FreeCell.cards, h]

theorem pop_at_other (s : State) (p q : Place) (h : q ≠ p) : (s.pop p).at q = s.at q := by
  cases p with
  | col i => cases q <;> simp_all [State.pop, State.at, State.setCol]
  | free i => cases q <;> simp_all [State.pop, State.at, State.setFree]

theorem pop_comm (s : State) (p q : Place) (h : p ≠ q) :
    (s.pop p).pop q = (s.pop q).pop p := by
  cases p <;> cases q <;>
    simp only [State.pop, State.setCol, State.setFree, Place.col.injEq, Place.free.injEq,
      ne_eq] at *
  all_goals try rfl
  all_goals have reverse := Ne.symm h
  all_goals simp only [h, reverse, ite_false, State.mk.injEq, and_true, true_and]
  all_goals funext j
  all_goals split <;> split <;> simp_all

theorem flatMap_sublist {xs : List Place} {f g : Place → List Card}
    (h : ∀ p, List.Sublist (f p) (g p)) : List.Sublist (xs.flatMap f) (xs.flatMap g) := by
  induction xs with
  | nil => simp
  | cons p rest ih => exact (h p).append ih

theorem pop_cards_sublist (s : State) (p : Place) : List.Sublist (s.pop p).cards s.cards := by
  apply flatMap_sublist
  intro q
  by_cases h : q = p
  · subst q
    rw [pop_at_same]
    exact List.tail_sublist _
  · rw [pop_at_other s p q h]
    exact List.Sublist.refl _

private theorem flatMap_length_le {xs : List Place} {f g : Place → List Card}
    (h : ∀ q, (f q).length ≤ (g q).length) :
    (xs.flatMap f).length ≤ (xs.flatMap g).length := by
  induction xs with
  | nil => simp
  | cons a as ih =>
    simp only [List.flatMap_cons, List.length_append]
    exact Nat.add_le_add (h a) ih

private theorem flatMap_length_lt {xs : List Place} {f g : Place → List Card} {p : Place}
    (h : ∀ q, (f q).length ≤ (g q).length)
    (hp : p ∈ xs) (strict : (f p).length < (g p).length) :
    (xs.flatMap f).length < (xs.flatMap g).length := by
  induction xs with
  | nil => simp at hp
  | cons q rest ih =>
    simp only [List.flatMap_cons, List.length_append]
    rcases List.mem_cons.mp hp with eq | mem
    · subst q
      have hr := flatMap_length_le (xs := rest) h
      omega
    · have := ih mem
      have := h q
      omega

theorem pop_length_lt (s : State) (p : Place) (nonempty : s.at p ≠ []) :
    (s.pop p).cards.length < s.cards.length := by
  refine flatMap_length_lt (p := p) ?_ (mem_places p) ?_
  · intro q
    by_cases eq : q = p
    · subst q
      rw [pop_at_same]
      exact (List.tail_sublist _).length_le
    · rw [pop_at_other s p q eq]
      exact Nat.le_refl _
  · rw [pop_at_same]
    cases h : s.at p <;> simp_all

def canStack : Card → Card → Bool
  | .num suit top, .num lower below =>
    decide (suit ≠ lower ∧ points top + 1 = points below)
  | _, _ => false

def isRun : List Card → Bool
  | [] => false
  | [_] => true
  | a :: b :: rest => canStack a b && isRun (b :: rest)

def lowestIn (suit : Suit) : List Card → Nat
  | [] => 10
  | .num other rank :: rest =>
    if suit = other then min (points rank) (lowestIn suit rest) else lowestIn suit rest
  | _ :: rest => lowestIn suit rest

def lowest (s : State) (suit : Suit) : Nat := lowestIn suit s.cards

theorem le_lowestIn_iff (n : Nat) (suit : Suit) (cards : List Card) (bound : n ≤ 10) :
    n ≤ lowestIn suit cards ↔ ∀ rank, Card.num suit rank ∈ cards → n ≤ points rank := by
  induction cards with
  | nil => simp [lowestIn, bound]
  | cons c rest ih =>
    cases c with
    | num other rank =>
      by_cases eq : suit = other
      · subst other
        simp only [lowestIn, ↓reduceIte, Nat.le_min, ih, List.mem_cons, Card.num.injEq,
          true_and]
        constructor
        · intro h r hr
          rcases hr with rfl | hm
          · exact h.1
          · exact h.2 _ hm
        · intro h
          exact ⟨h _ (.inl rfl), fun r hr => h r (.inr hr)⟩
      · simp [lowestIn, eq, ih]
    | dragon d => simp [lowestIn, ih]
    | flower => simp [lowestIn, ih]

theorem lowestIn_le_ten (suit : Suit) (cards : List Card) : lowestIn suit cards ≤ 10 := by
  induction cards with
  | nil => simp [lowestIn]
  | cons c rest ih =>
    cases c <;> simp [lowestIn, ih]
    split <;> omega

theorem lowest_le_of_mem {s : State} {suit : Suit} {rank : Rank}
    (h : Card.num suit rank ∈ s.cards) : lowest s suit ≤ points rank :=
  (le_lowestIn_iff (lowest s suit) suit s.cards (lowestIn_le_ten suit s.cards)).mp
    (Nat.le_refl _) rank h

theorem lowest_pop_ge (s : State) (p : Place) (suit : Suit) :
    lowest s suit ≤ lowest (s.pop p) suit := by
  apply (le_lowestIn_iff _ suit _ (lowestIn_le_ten suit s.cards)).mpr
  intro rank hm
  exact lowest_le_of_mem ((pop_cards_sublist s p).subset hm)

def minLowest (s : State) : Nat := min (lowest s .r) (min (lowest s .g) (lowest s .b))

def autoLimit (s : State) : Nat := max (if s.live then 2 else 0) (minLowest s)

def autoReady (s : State) : Card → Bool
  | .flower => s.live
  | .num suit rank => decide (points rank = lowest s suit) && decide (points rank ≤ autoLimit s)
  | .dragon _ => false

def readyAt (s : State) (p : Place) : Bool :=
  (s.top p).any (autoReady s)
theorem top_mem_cards {s : State} {p : Place} {c : Card}
    (h : s.top p = some c) : c ∈ s.cards := by
  apply List.mem_flatMap_of_mem (mem_places p)
  cases hs : s.at p with
  | nil => simp [State.top, hs] at h
  | cons a rest =>
    have eq : a = c := by simpa [State.top, hs] using h
    subst c
    exact List.mem_cons_self
inductive AutoStep : State → State → Prop where
  | pop (s : State) (p : Place) (ready : readyAt s p = true) : AutoStep s (s.pop p)

inductive AutoSteps : State → State → Prop where
  | refl (s : State) : AutoSteps s s
  | step : AutoStep s t → AutoSteps t u → AutoSteps s u

def Stable (s : State) : Prop := ∀ p, readyAt s p = false

theorem ready_length_lt (s : State) (p : Place) (ready : readyAt s p = true) :
    (s.pop p).cards.length < s.cards.length := by
  apply pop_length_lt
  intro empty
  simp [readyAt, State.top, empty] at ready
/-- Pick the first ready location. Confluence below makes the choice immaterial. -/
def autoReduce (s : State) : State :=
  match _h : places.find? (readyAt s) with
  | none => s
  | some p => autoReduce (s.pop p)
termination_by s.cards.length
decreasing_by exact ready_length_lt s p (List.find?_some _h)
inductive Action where
  | collect (d : Dragon) (slot : Slot)
  | toHomeCol (src : Col)
  | toHomeFree (src : Slot)
  | colToCol (src dst : Col) (count : Nat)
  | colToFree (src : Col) (dst : Slot)
  | freeToCol (src : Slot) (dst : Col)
  deriving DecidableEq, Repr

def accepts (bottom : Card) : List Card → Bool
  | [] => true
  | top :: _ => canStack bottom top

def exposedCount (s : State) (c : Card) : Nat :=
  places.countP fun p => s.top p == some c

def collectionSlot (s : State) (d : Dragon) (j : Slot) : Bool :=
  s.free j == .empty || s.free j == .hold (.dragon d)

def collectDragons (s : State) (d : Dragon) (slot : Slot) : State :=
  { s with
    cols := fun i => if s.top (.col i) == some (.dragon d) then (s.cols i).tail else s.cols i
    free := fun j =>
      if j = slot then .locked
      else if s.free j == .hold (.dragon d) then .empty else s.free j }

def applyHome (s : State) (p : Place) : Option State :=
  match s.top p with
  | some (.num suit rank) =>
    if s.live && decide (points rank = lowest s suit) then some (s.pop p) else none
  | _ => none

def applyAction (s : State) : Action → Option State
  | .collect d slot =>
    if exposedCount s (.dragon d) == 4 && collectionSlot s d slot
    then some (collectDragons s d slot) else none
  | .toHomeCol src => applyHome s (.col src)
  | .toHomeFree src => applyHome s (.free src)
  | .colToCol src dst count => do
    let moving := (s.cols src).take count
    let bottom ← moving.getLast?
    if src != dst && moving.length == count && isRun moving && accepts bottom (s.cols dst)
    then some ((s.setCol src ((s.cols src).drop count)).setCol dst (moving ++ s.cols dst))
    else none
  | .colToFree src dst => do
    let card ← s.top (.col src)
    if s.free dst == .empty then some ((s.pop (.col src)).setFree dst (.hold card)) else none
  | .freeToCol src dst => do
    let card ← s.top (.free src)
    if accepts card (s.cols dst) then some ((s.pop (.free src)).setCol dst (card :: s.cols dst))
    else none

def step (s : State) (action : Action) : Option State :=
  (applyAction s action).map autoReduce
inductive WinsIn : State → Nat → Prop where
  | done {s} : isGoal s → WinsIn s 0
  | move {s t a n} : step s a = some t → WinsIn t n → WinsIn s (n + 1)

theorem top_tail {s : State} {p : Place} {c : Card} (h : s.top p = some c) :
    s.at p = c :: (s.at p).tail := by
  cases eq : s.at p with
  | nil => simp [State.top, eq] at h
  | cons a rest =>
    have equal : a = c := by simpa [State.top, eq] using h
    subst a
    rfl

private theorem at_setCol (s : State) (i : Col) (cards : List Card) (p : Place) :
    (s.setCol i cards).at p = if p = .col i then cards else s.at p := by
  cases p <;> simp [State.at, State.setCol]

private theorem at_setFree (s : State) (i : Slot) (cell : FreeCell) (p : Place) :
    (s.setFree i cell).at p = if p = .free i then cell.cards else s.at p := by
  cases p <;> simp [State.at, State.setFree]
  split <;> rfl

inductive ManualEffect : State → State → Prop where
  | home {s} (p : Place) (suit : Suit) (rank : Rank) (top : s.top p = some (.num suit rank)) :
      ManualEffect s (s.pop p)
  | collect {s} (d : Dragon) (slot : Slot) (exposed : exposedCount s (.dragon d) = 4)
      (legal : collectionSlot s d slot = true) : ManualEffect s (collectDragons s d slot)
  | transfer {s t} (live : t.live = s.live) (src dst : Place) (different : src ≠ dst)
      (moving remain : List Card) (run : isRun moving = true)
      (splitSrc : s.at src = moving ++ remain) (leave : t.at src = remain)
      (arrive : t.at dst = moving ++ s.at dst)
      (other : ∀ p, p ≠ src → p ≠ dst → t.at p = s.at p) : ManualEffect s t

private theorem home_effect {s t : State} (p : Place) (h : applyHome s p = some t) :
    ManualEffect s t := by
  unfold applyHome at h
  cases top : s.top p with
  | none => simp [top] at h
  | some card =>
    cases card with
    | num suit rank =>
      simp only [top] at h
      split at h
      · cases h
        exact .home p suit rank top
      · contradiction
    | dragon d => simp [top] at h
    | flower => simp [top] at h

theorem applyAction_effect {s t : State} {action : Action}
    (h : applyAction s action = some t) : ManualEffect s t := by
  cases action with
  | collect d slot =>
    simp only [applyAction] at h
    split at h
    · rename_i guard
      cases h
      simp only [Bool.and_eq_true, beq_iff_eq] at guard
      exact .collect d slot guard.1 guard.2
    · contradiction
  | toHomeCol src => exact home_effect (.col src) h
  | toHomeFree src => exact home_effect (.free src) h
  | colToCol src dst size =>
    simp only [applyAction] at h
    cases last : ((s.cols src).take size).getLast? with
    | none => simp [last] at h
    | some bottom =>
      simp only [last] at h
      dsimp only [bind, Option.bind] at h
      split at h
      · rename_i guard
        cases h
        simp only [Bool.and_eq_true, bne_iff_ne, beq_iff_eq] at guard
        obtain ⟨⟨⟨diff, _⟩, run⟩, _⟩ := guard
        refine .transfer rfl (.col src) (.col dst) (by simp [diff]) _ _ run
          (List.take_append_drop size (s.cols src)).symm ?_ ?_ ?_
        · simp [at_setCol, diff]
        · rw [at_setCol]
          simp [State.at]
        · intro p hs hd
          simp [at_setCol, hs, hd]
      · contradiction
  | colToFree src dst =>
    simp only [applyAction] at h
    cases top : s.top (.col src) with
    | none => simp [top] at h
    | some card =>
      simp only [top] at h
      dsimp only [bind, Option.bind] at h
      split at h
      · rename_i empty
        cases h
        simp only [beq_iff_eq] at empty
        refine .transfer rfl (.col src) (.free dst) (by simp) [card] (s.cols src).tail rfl
          (top_tail top) ?_ ?_ ?_
        · rw [at_setFree]
          rw [ite_eq_right (show Place.col src ≠ .free dst by simp)]
          exact pop_at_same s (.col src)
        · rw [at_setFree]
          simp [State.at, FreeCell.cards, empty]
        · intro p hs hd
          simp [at_setFree, hd, pop_at_other s _ p hs]
      · contradiction
  | freeToCol src dst =>
    simp only [applyAction] at h
    cases top : s.top (.free src) with
    | none => simp [top] at h
    | some card =>
      simp only [top] at h
      dsimp only [bind, Option.bind] at h
      split at h
      · cases h
        refine .transfer rfl (.free src) (.col dst) (by simp) [card] ((s.at (.free src)).tail) rfl
          (top_tail top) ?_ ?_ ?_
        · simp [at_setCol, pop_at_same]
        · rw [at_setCol]
          simp [State.at]
        · intro p hs hd
          simp [at_setCol, hd, pop_at_other s _ p hs]
      · contradiction

def candidateActions (s : State) : List Action :=
  let cols := List.finRange 8
  let slots := List.finRange 3
  [Dragon.bai, .fa, .zh].flatMap (fun d => slots.map (.collect d)) ++
    cols.map Action.toHomeCol ++ slots.map Action.toHomeFree ++
    cols.flatMap (fun src => cols.flatMap (fun dst =>
      (List.range ((s.cols src).length + 1)).map (.colToCol src dst))) ++
    cols.flatMap (fun src => slots.map (.colToFree src)) ++
    slots.flatMap (fun src => cols.map (.freeToCol src))

theorem successful_action_is_candidate {s raw : State} {action : Action}
    (success : applyAction s action = some raw) : action ∈ candidateActions s := by
  cases action with
  | collect d slot =>
    cases d <;> simp [candidateActions, List.mem_finRange]
  | toHomeCol src => simp [candidateActions, List.mem_finRange]
  | toHomeFree src => simp [candidateActions, List.mem_finRange]
  | colToFree src dst =>
    simp [candidateActions, List.mem_finRange]
  | freeToCol src dst =>
    simp [candidateActions, List.mem_finRange]
  | colToCol src dst size =>
    have fits : size ≤ (s.cols src).length := by
      unfold applyAction at success
      cases last : ((s.cols src).take size).getLast? with
      | none => simp [last] at success
      | some bottom =>
        simp only [last] at success
        dsimp only [bind, Option.bind] at success
        split at success
        · rename_i guard
          simp only [Bool.and_eq_true, beq_iff_eq] at guard
          have len := guard.1.1.2
          rw [List.length_take] at len
          omega
        · contradiction
    simp [candidateActions, List.mem_finRange]
    exact ⟨src, dst, size, Nat.lt_succ_of_le fits, rfl, rfl, rfl⟩

end Shenzhen
