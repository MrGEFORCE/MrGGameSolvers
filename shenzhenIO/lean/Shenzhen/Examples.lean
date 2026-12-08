import Shenzhen.DeadlockBound
import Shenzhen.SafeCollection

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

end Shenzhen
