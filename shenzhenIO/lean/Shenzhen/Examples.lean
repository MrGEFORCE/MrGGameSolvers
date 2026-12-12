import Shenzhen.GraphSearchTT
import Shenzhen.DeadlockBound
import Shenzhen.SafeCollection
import Shenzhen.ZeroBufferCheck
import Shenzhen.ZeroBufferNative
import Shenzhen.PartialOrder

namespace Shenzhen

namespace TwoIndependentRings

/-- A low-rank two-column ring and a disjoint mixed ring, written top first. -/
def board : State :=
  ⟨fun i =>
    if i = 0 then [.num .g 1, .num .r 0]
    else if i = 1 then [.num .r 1, .num .g 0]
    else if i = 2 then [.num .b 2, .dragon .bai]
    else if i = 3 then [.dragon .bai, .num .b 1]
    else if i = 4 || i = 5 then [.dragon .bai]
    else [], fun j => if j = 0 then .empty else .locked, true⟩

theorem board_valid : ValidState board := by
  refine ⟨?_, by decide, ?_, by decide⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide

theorem accumulates_two : baseLowerBound board = 1 ∧ extraDeadlockBound board = 2 ∧
    fastLowerBound_plus board = 3 := by decide +kernel

theorem exact_pack_value : maxRingPackBound board = 3 := by decide +kernel

theorem route_wins :
    (CollectionReplay.play board [.colToCol 0 6 1, .colToCol 2 6 1, .collect .bai 0]).map
      State.cards = some [] := by decide +kernel

theorem no_shorter {n : Nat} (win : WinsIn board n) : 3 ≤ n := by
  rw [← accumulates_two.2.2]
  exact fastLowerBound_plus_admissible board_valid win

def withSeparateMark : State := board.setCol 7 [.num .b 3, .num .r 2]

theorem outside_mark_is_additive : baseLowerBound withSeparateMark = 2 ∧
    extraDeadlockBound withSeparateMark = 2 ∧ fastLowerBound_plus withSeparateMark = 4 := by
  decide +kernel

theorem exact_pack_keeps_outside_run : maxRingPackBound withSeparateMark = 4 := by
  decide +kernel

end TwoIndependentRings

namespace ThreeIndependentRings

def board : State :=
  ⟨fun i =>
    if i = 0 then [.num .r 2, .dragon .bai]
    else if i = 1 then [.dragon .bai, .num .r 1]
    else if i = 2 then [.num .g 2, .dragon .fa]
    else if i = 3 then [.dragon .fa, .num .g 1]
    else if i = 4 then [.num .b 2, .dragon .zh]
    else if i = 5 then [.dragon .zh, .num .b 1]
    else [.dragon .bai, .dragon .fa, .dragon .zh], fun _ => .empty, true⟩

theorem accumulates_three : baseLowerBound board = 3 ∧ extraDeadlockBound board = 3 ∧
    fastLowerBound_plus board = 6 := by decide +kernel

theorem exact_pack_value : maxRingPackBound board = 6 := by decide +kernel

def route : List Action := [
  .colToFree 0 0, .collect .bai 1,
  .colToCol 2 0 1, .collect .fa 2,
  .colToCol 5 1 1, .collect .zh 0]

theorem six_step_route :
    (CollectionReplay.play board route).map State.cards = some [] := by decide +kernel

theorem board_valid : ValidState board := by
  refine ⟨?_, by decide, ?_, by decide⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide

theorem optimal_length : WinsIn board 6 ∧ ∀ n, WinsIn board n → 6 ≤ n := by
  refine ⟨CollectionReplay.winsIn_of_play board route six_step_route, ?_⟩
  intro n win
  rw [← accumulates_three.2.2]
  exact fastLowerBound_plus_admissible board_valid win

end ThreeIndependentRings

namespace OverlappingRings

/-- The zh ring uses columns 0 and 1. Taking it excludes both the bai ring
    on 1 and 2 and the fa ring on 0 and 3, which can be taken together. -/
def board : State :=
  ⟨fun i =>
    if i = 0 then [.dragon .fa, .num .b 2, .num .r 3, .dragon .zh]
    else if i = 1 then [.dragon .zh, .num .r 2, .num .g 3, .dragon .bai]
    else if i = 2 then [.dragon .bai, .num .g 2]
    else if i = 3 then [.num .b 3, .dragon .fa]
    else if i = 4 then [.dragon .bai]
    else if i = 5 then [.dragon .fa]
    else if i = 6 then [.dragon .zh]
    else [], fun j => if j = 0 then .hold (.dragon .bai)
      else if j = 1 then .hold (.dragon .fa) else .hold (.dragon .zh), true⟩

theorem board_valid : ValidState board := by
  refine ⟨?_, by decide, ?_, ?_⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide
  · decide

theorem exact_prefers_two_disjoint_rings : baseLowerBound board = 3 ∧
    (allStaticRings board).length = 3 ∧ (maxRingPack board).length = 2 ∧
    maxRingPackBound board = 5 := by decide +kernel

end OverlappingRings

namespace PureDragonCycles

def two : State :=
  ⟨fun i =>
    if i = 0 then [.dragon .bai, .dragon .fa]
    else if i = 1 then [.dragon .fa, .dragon .bai]
    else if i = 2 || i = 3 then [.dragon .bai]
    else if i = 4 || i = 5 then [.dragon .fa]
    else [], fun _ => .empty, true⟩

def three : State :=
  ⟨fun i =>
    if i = 0 then [.dragon .bai, .dragon .fa]
    else if i = 1 then [.dragon .fa, .dragon .zh]
    else if i = 2 then [.dragon .zh, .dragon .bai]
    else if i = 3 then [.dragon .bai]
    else if i = 4 then [.dragon .fa]
    else if i = 5 then [.dragon .zh]
    else [], fun j => .hold (.dragon (if j = 0 then .bai else if j = 1 then .fa else .zh)), true⟩

theorem two_tight : ValidState two ∧ baseLowerBound two = 2 ∧ maxRingPackBound two = 3 := by
  refine ⟨⟨?_, by decide, ?_, by decide⟩, by decide +kernel⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide

theorem three_tight : ValidState three ∧ baseLowerBound three = 3 ∧ maxRingPackBound three = 4 := by
  refine ⟨⟨?_, by decide, ?_, by decide⟩, by decide +kernel⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide

theorem two_optimal : WinsIn two 3 ∧ ∀ n, WinsIn two n → 3 ≤ n := by
  refine ⟨CollectionReplay.winsIn_of_play two [.colToCol 0 6 1, .collect .fa 0, .collect .bai 1]
    (by decide +kernel), fun n win => ?_⟩
  rw [← two_tight.2.2]
  exact maxRingPackBound_admissible two_tight.1 win

theorem three_optimal : WinsIn three 4 ∧ ∀ n, WinsIn three n → 4 ≤ n := by
  refine ⟨CollectionReplay.winsIn_of_play three
    [.colToCol 0 6 1, .collect .fa 1, .collect .zh 2, .collect .bai 0]
    (by decide +kernel), fun n win => ?_⟩
  rw [← three_tight.2.2]
  exact maxRingPackBound_admissible three_tight.1 win

end PureDragonCycles

namespace AlreadyChargedMixedRing

/-- The dragon above red 2 also covers another copy of itself. Moving
    that dragon both pays the marked run and breaks the mixed ring. -/
def board : State :=
  ⟨fun i =>
    if i = 0 then [.num .r 2, .dragon .bai]
    else if i = 1 then [.dragon .bai, .num .r 1, .dragon .bai]
    else if i = 2 then [.dragon .bai]
    else [], fun j => if j = 0 then .empty else .locked, true⟩

theorem no_double_charge : baseLowerBound board = 2 ∧ extraDeadlockBound board = 0 := by
  decide +kernel

theorem exact_pack_has_no_double_charge : maxRingPackBound board = 2 := by decide +kernel

theorem beats_unfiltered_ring_count :
    (CollectionReplay.play board [.colToFree 1 0, .collect .bai 0]).map State.cards = some [] := by
  decide +kernel

end AlreadyChargedMixedRing
namespace MixedCycle

/-- Red 3 covers one dragon; another dragon covers red 2. -/
def board : State :=
  ⟨fun i =>
    if i = 0 then [.num .r 2, .dragon .bai]
    else if i = 1 then [.dragon .bai, .num .r 1]
    else if i = 2 || i = 3 then [.dragon .bai]
    else [], fun j => if j = 0 then .empty else .locked, true⟩

theorem bound_increases : fastLowerBound board = 1 ∧ fastLowerBound_lookahead board = 2 := by
  decide +kernel

theorem two_actions_win :
    ((step board (.colToCol 0 4 1)).bind (fun s => step s (.collect .bai 0))).map State.cards =
      some [] := by decide +kernel

theorem board_valid : ValidState board := by
  refine ⟨?_, by decide, ?_, ?_⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide
  · decide

theorem optimal_length : WinsIn board 2 ∧ ∀ n, WinsIn board n → 2 ≤ n := by
  constructor
  · have evidence := two_actions_win
    cases first : step board (.colToCol 0 4 1) with
    | none => simp [first] at evidence
    | some middle =>
      cases second : step middle (.collect .bai 0) with
      | none => simp [first, second] at evidence
      | some finish =>
        have goal : isGoal finish := by simpa [first, second, isGoal] using evidence
        exact .move first (.move second (.done goal))
  · intro n win
    rw [← bound_increases.2]
    exact fastLowerBound_lookahead_admissible board_valid win

end MixedCycle
namespace HomeCounterexample

def r3 : Card := .num .r 2
def b3 : Card := .num .b 2
def g2 : Card := .num .g 1

/-- Top-first columns [r3] and [b3, g2]; all dragons are already collected. -/
def board : State :=
  ⟨fun i => if i = 0 then [r3] else if i = 1 then [b3, g2] else [], fun _ => .locked, true⟩

theorem board_stable : Stable board := by
  apply stable_of_find_none
  decide

theorem board_valid : ValidState board := by
  refine ⟨?_, by decide, ?_, by intro j; simp [board]⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide

theorem not_already_won : ¬ isGoal board := by unfold isGoal; decide

theorem safe_home_condition : points (2 : Rank) = lowest board .r ∧
    points (2 : Rank) ≤ minLowest board + 1 := by decide

theorem wins_by_moving_blue : (step board (.toHomeCol 1)).map State.cards = some [] := by
  decide +kernel

theorem red_does_not_win_in_one : (step board (.toHomeCol 0)).map State.cards = some [b3, g2] := by
  decide +kernel

end HomeCounterexample

namespace LowRankCycle

/-- The exposed twos block the aces of the opposite suits. -/
def board : State :=
  ⟨fun i =>
    if i = 0 then [.num .g 1, .num .r 0]
    else if i = 1 then [.num .r 1, .num .g 0]
    else [], fun _ => .locked, true⟩

theorem board_stable : Stable board := by
  apply stable_of_find_none
  decide

theorem raw_bound_is_zero : baseLowerBound board = 0 := by decide

theorem base_bound_is_one : fastLowerBound board = 1 := by decide

theorem one_transfer_wins : (step board (.colToCol 0 2 1)).map State.cards = some [] := by
  decide +kernel

end LowRankCycle

namespace CollectionReplay

/-- A legal winning route may first park the dragon in a column and use its old slot. -/
def board : State :=
  ⟨fun i =>
    if i = 0 || i = 1 || i = 2 then [.dragon .bai]
    else if i = 3 then [.num .b 2]
    else if i = 4 then [.num .g 2, .num .r 0]
    else [], fun j => if j = 0 then .hold (.dragon .bai) else .locked, true⟩

theorem stable : Stable board := by
  apply stable_of_find_none
  decide

theorem valid : ValidState board := by
  refine ⟨?_, by decide, ?_, ?_⟩
  · intro suit
    cases suit <;> decide
  · intro d
    cases d <;> decide
  · decide

theorem delayed_collection_route_wins :
    (play board [.freeToCol 0 5, .colToFree 3 0, .toHomeCol 4, .collect .bai 0]).map
      State.cards = some [] := by decide +kernel

/-- Deleting the initial dragon relocation is insufficient: the next
    original move still tries to use the permanently locked slot. -/
theorem same_slot_replay_fails :
    (play board [.collect .bai 0, .colToFree 3 0]).isNone = true := by decide +kernel

theorem incoming_card_still_present :
    (play board [.collect .bai 0]).map (fun s => s.top (.col 3)) =
      some (some (.num .b 2)) := by decide +kernel

/-- The omitted dragon relocation leaves a spare column. This witness
    redirects the original free-cell move to that column. -/
theorem redirected_route_wins :
    (play board [.collect .bai 0, .colToCol 3 5 1, .toHomeCol 4]).map State.cards =
      some [] := by decide +kernel

def withSpareSlot : State := board.setFree 1 .empty

theorem original_buffer_round_trip :
    (play withSpareSlot [.freeToCol 0 5, .colToFree 3 0, .colToCol 5 6 1,
      .colToFree 6 1, .toHomeCol 4, .collect .bai 1]).map State.cards = some [] := by
  decide +kernel

/-- The replacement buffer follows the dragon through two different columns
    and into a spare free cell before the blue card goes home. -/
theorem redirected_buffer_round_trip :
    (play withSpareSlot [.collect .bai 0, .colToCol 3 5 1, .colToCol 5 6 1,
      .colToFree 6 1, .toHomeCol 4]).map State.cards = some [] := by
  decide +kernel

/-- The delayed route chooses slot 1 only after moving its blue card.
    Early collection must keep that card available in the displaced buffer. -/
def withOccupiedFutureSlot : State := (board.setCol 3 []).setFree 1 (.hold (.num .b 2))

theorem occupied_future_slot_replays :
    (play withOccupiedFutureSlot [.freeToCol 0 5, .freeToCol 1 3, .toHomeCol 4,
      .collect .bai 1]).map State.cards = some [] ∧
    (play withOccupiedFutureSlot [.collect .bai 0, .freeToCol 1 5, .colToCol 5 3 1,
      .toHomeCol 4]).map State.cards = some [] := by
  decide +kernel

end CollectionReplay

namespace ZeroBufferExamples

private def blockedColumns (i : Col) : List Card :=
  let suit := if i.val < 4 then Suit.r else .g
  let rank : Rank := ⟨2 + 2 * (i.val % 4), by omega⟩
  if i = 0 || i = 4 then [.num suit rank, .num suit 0] else [.num suit rank]

/-- Every exposed number is above a buried ace in its suit. Exposed
    ranks are odd, so the available supports cannot accept any move. -/
def frozen : State := ⟨blockedColumns, fun _ => .locked, true⟩

def reservedDragon : State :=
  ⟨fun i => if i.val < 3 then .dragon .bai :: blockedColumns i else blockedColumns i,
    fun j => if j = 0 then .hold (.dragon .bai) else .locked, true⟩

def escapesByHome : State :=
  ⟨fun i =>
    if i = 0 then [.num .r 2, .num .g 1]
    else if h : i.val < 7 then [.num .r ⟨i.val + 2, by omega⟩]
    else [.num .g 2], fun _ => .locked, true⟩

theorem frozen_refuted (n : Nat) : ¬ WinsIn frozen n :=
  ZeroBuffer.blockedWithoutBuffer_sound (by decide +kernel) n

theorem reserved_dragon_refuted (n : Nat) : ¬ WinsIn reservedDragon n :=
  ZeroBuffer.blockedWithoutBuffer_sound (by decide +kernel) n

theorem home_opens_buffer : ZeroBuffer.blockedWithoutBuffer escapesByHome = false ∧
    WinsIn escapesByHome 1 := by
  exact ⟨by decide +kernel, CollectionReplay.winsIn_of_play escapesByHome [.toHomeCol 0] (by decide +kernel)⟩

/-- Reserving the only empty slot as if it were locked makes this board
    satisfy the zero-buffer certificate, but the real slot can be reused. -/
def oneFreeSlot : State := frozen.setFree 0 .empty

theorem one_buffer_cannot_be_treated_as_locked :
    ZeroBuffer.blockedWithoutBuffer (oneFreeSlot.setFree 0 .locked) = true ∧ WinsIn oneFreeSlot 3 := by
  exact ⟨by decide +kernel, CollectionReplay.winsIn_of_play oneFreeSlot
    [.colToFree 0 0, .toHomeFree 0, .colToFree 4 0] (by decide +kernel)⟩

theorem native_scan_examples : ZeroBuffer.Native.blocked frozen = true ∧
    ZeroBuffer.Native.blocked reservedDragon = true ∧ ZeroBuffer.Native.blocked escapesByHome = false ∧
    ZeroBuffer.Native.blocked oneFreeSlot = false := by decide +kernel

end ZeroBufferExamples

namespace PartialOrderExamples

open PartialOrder CollectionReplay

private def a : Action := .colToCol 0 2 1
private def b : Action := .colToCol 1 3 1

private def board (other : Card) : State :=
  ⟨fun i =>
    if i = 0 then [.dragon .bai, .num .r 0]
    else if i = 1 then [other]
    else [], fun _ => .empty, true⟩

/-- Moving the dragon exposes the red ace and sends the red three home.
    The drags have disjoint endpoints, but moving the red three second is illegal. -/
theorem disjoint_endpoints_do_not_suffice :
    (play (board (.num .r 2)) [a, b]).isNone = true ∧
    (play (board (.num .r 2)) [b, a]).isSome = true ∧
    canSwapDrags (board (.num .r 2)) a b = false := by decide +kernel

/-- Automatic pops outside the opposing drag's endpoints still permit a swap. -/
theorem unrelated_auto_preserves_diamond : Diamond (board (.dragon .fa)) a b :=
  canSwapDrags_sound (by decide +kernel)

end PartialOrderExamples

end Shenzhen


namespace Shenzhen.ParentPriorityExample
open PartialOrder CollectionReplay GraphSearchTT.FiniteAudit

private def red (n : Rank) : Card := .num .r n
private def green (n : Rank) : Card := .num .g n
/-- Top-first: R7 R6 R9 R8 | G8 G9. The three cells are already locked.
The two red blockers have to be displaced in that order. -/
def start : State :=
  ⟨fun i => if i = 0 then [red 6, red 5, red 8, red 7]
            else if i = 1 then [green 7, green 8] else [], fun _ => .locked, true⟩
def middle : State :=
  ⟨fun i => if i = 0 then [red 8, red 7] else if i = 1 then [green 8] else [],
    fun _ => .locked, true⟩
def bad : Action := .colToCol 0 1 1
def good : Action := .colToCol 0 2 1
def finish : Action := .colToCol 0 2 1

theorem two_distinct_parents_one_literal_board :
    step start bad = some middle ∧ step start good = some middle :=
  ⟨same_step (by decide +kernel), same_step (by decide +kernel)⟩

theorem valid : ValidState start := by
  refine ⟨?_, by decide, ?_, by intro j; simp [start]⟩
  · intro suit; cases suit <;> decide
  · intro d; cases d <;> decide

theorem stable : Stable start := by apply stable_of_find_none; decide

theorem optimal_two : WinsIn start 2 ∧ ∀ n, WinsIn start n → 2 ≤ n := by
  refine ⟨winsIn_of_play start [good, finish] (by decide +kernel), ?_⟩
  intro n win
  have b : fastLowerBound start = 2 := by decide +kernel
  simpa [b] using fastLowerBound_admissible valid win

/-- Index-free ranking by action type and actual endpoint card identities.
Only a drag of R7 onto G8 gets the higher priority key 1. -/
def rank (s : State) : Action → Nat
  | .colToCol i j _ => if s.top (.col i) = some (red 6) ∧ s.top (.col j) = some (green 7)
                        then 1 else 0
  | _ => 0

/-- The deliberately UNSAFE guard exempts non-drags but forgets to ask
whether the two drags supported a diamond in the actual predecessor. -/
def allowed (parentRank : Nat) (s : State) (a : Action) : Bool :=
  match a with
  | .colToCol .. | .colToFree .. | .freeToCol .. => decide (parentRank ≤ rank s a)
  | _ => true

theorem different_permissions :
    allowed (rank start good) middle finish = true ∧
    allowed (rank start bad) middle finish = false ∧
    canSwapDrags start bad finish = false := by decide +kernel

/-- If the equal-g TT retained the `bad` arrival to `middle`, that recorded
rank is used on expansion, independently of which discarded arrival one tests.
All other first-step boards even get rank zero (the most permissive case).
Thus the test is an over-approximation of the bad search, not a restricted
list of hand-picked second moves. -/
private def afterTie (x : State) : Nat := if same x middle then rank start bad else 0

set_option maxRecDepth 6000 in
set_option maxHeartbeats 6000000 in
private theorem audit : noTwo start (fun x b => allowed (afterTie x) x b) = true := by decide +kernel

/-- A state-only equal-g TT retaining the R7→G8 representative misses the
true optimum under the rank-only rule. The permitted tree branch R7→empty
would win in 2. The collision is literal equality before column or slot
canonicalization. No B1 macro fires (no dragons). This shows minimum possible
*solution horizon*, not minimum number of cards: no depth-one winning move
can be blocked by a parent at the root. It is NOT a counterexample to checked
macro diamonds with a strict final-rank improvement. -/
theorem unsafe_tie_loses_every_two_move_win {a b : Action} {x y : State}
    (first : step start a = some x) (second : step x b = some y) (won : isGoal y) :
    allowed (afterTie x) x b = false :=
  two_guard_rejected (start := start) (x := x) (y := y) (a := a) (b := b)
    (permit := fun q m => allowed (afterTie q) q m) audit first second won

/-- A one-step winner always survives when the root has no predecessor.
Thus the witness is minimal in optimal depth for this class of root guards. -/
def historyAllowed (prev : Option Nat) (s : State) (a : Action) : Bool :=
  prev.elim true (fun k => allowed k s a)

theorem one_edge_not_pruned (s : State) (a : Action) :
    historyAllowed none s a = true := rfl

end Shenzhen.ParentPriorityExample

namespace Shenzhen.B1DiamondExample
open PartialOrder CollectionReplay
/-- The fourth white dragon is covered by R3. B4 accepts that card.
The held white dragon can independently move to an empty column. -/
def start : State := ⟨fun i =>
  if i = 0 then [.num .r 2, .dragon .bai]
  else if i = 1 then [.dragon .bai, .num .r 0]
  else if i = 2 then [.dragon .bai]
  else if i = 3 then [.num .b 3] else [],
  fun j => if j = 0 then .hold (.dragon .bai) else .locked, true⟩
def a : Action := .freeToCol 0 4
def b : Action := .colToCol 0 3 1
def collectB1 : Action := .collect .bai 0
private def b1Ready (s : State) :=
  (List.finRange 3).any fun j => match s.free j with
    | .hold (.dragon d) => (step s (.collect d j)).isSome
    | _ => false

theorem valid : ValidState start := by
  refine ⟨?_, by decide, ?_, ?_⟩
  · intro suit; cases suit <;> decide
  · intro d; cases d <;> decide
  · decide

theorem stable : Stable start := by apply stable_of_find_none; decide

/-- A raw diamond (even with the preexisting auto-aware guard) is not a
two-edge B1 macro diamond. After b first, B1 forcibly consumes the held
dragon, so a cannot be replayed. This disproves the *diamond certificate*
only; it does not claim loss of the optimal solution under all tie orders. -/
theorem raw_square_not_a_b1_square :
    canSwapDrags start a b = true ∧ b1Ready start = false ∧
    (step start a).map b1Ready = some false ∧
    (play start [a,b]).map b1Ready = some false ∧
    (step start b).map (fun t => (b1Ready t,t.free 0)) =
      some (true,.hold (.dragon .bai)) ∧
    (play start [b,collectB1]).isSome = true ∧
    (play start [b,collectB1,a]).isNone = true := by decide +kernel
end Shenzhen.B1DiamondExample
