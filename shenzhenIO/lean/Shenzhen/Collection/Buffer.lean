import Shenzhen.Symmetry

namespace Shenzhen

section RemovedSupports

/-- Deleting other cards cannot make a surviving ready card unready. -/
theorem autoReady_of_card_subset {s t : State} {card : Card} (mode : t.live = s.live)
    (subset : ∀ c ∈ t.cards, c ∈ s.cards)
    (present : card ∈ t.cards) (ready : autoReady s card = true) :
    autoReady t card = true := by
  have lowest_le (suit : Suit) : lowest s suit ≤ lowest t suit := by
    apply (le_lowestIn_iff _ suit _ (lowestIn_le_ten suit _)).mpr
    intro rank mem
    exact lowest_le_of_mem (subset _ mem)
  cases card with
  | flower => simpa only [autoReady, mode] using ready
  | dragon d => contradiction
  | num suit rank =>
    have limits : minLowest s ≤ minLowest t := by
      have red := lowest_le .r
      have green := lowest_le .g
      have blue := lowest_le .b
      unfold minLowest
      omega
    have same := lowest_le suit
    have upper := lowest_le_of_mem present
    simp only [autoReady, autoLimit, mode, Bool.and_eq_true, decide_eq_true_eq] at ready ⊢
    have originallyReady := of_decide_eq_true ready.2
    exact ⟨by omega, by omega⟩

/-- If a smaller card still exists, the only numeric card ready above it
    has rank two under live rules, and its prospective incoming card is an ace. -/
theorem autoReady_stack_source_is_ace {s : State} {incoming support : Card}
    (ready : autoReady s support = true) (fits : canStack incoming support = true)
    (present : incoming ∈ s.cards) :
    s.live = true ∧ ∃ suit, incoming = .num suit 0 := by
  cases incoming with
  | dragon d => simp [canStack] at fits
  | flower => simp [canStack] at fits
  | num suit rank =>
    cases support with
    | dragon d => simp [canStack] at fits
    | flower => simp [canStack] at fits
    | num supportSuit supportRank =>
      have low := minLowest_le_card present
      simp only [canStack, decide_eq_true_eq] at fits
      simp only [autoReady, Bool.and_eq_true, decide_eq_true_eq, autoLimit] at ready
      have live : s.live = true := by
        cases h : s.live <;> simp [h] at ready ⊢
        omega
      have at_most_two : points supportRank ≤ 2 := by
        have limit := of_decide_eq_true ready.2
        simp only [live, ↓reduceIte] at limit
        omega
      have ace : rank = 0 := by
        apply Fin.ext
        unfold points at at_most_two fits
        change rank.val = 0
        omega
      exact ⟨live, suit, congrArg (Card.num suit) ace⟩

theorem ace_ready_of_present {s : State} {suit : Suit} (live : s.live = true)
    (present : Card.num suit 0 ∈ s.cards) : autoReady s (.num suit 0) = true := by
  have upper := lowest_le_of_mem present
  have one : points (0 : Rank) = 1 := rfl
  have lower : 1 ≤ lowest s suit := by
    apply (le_lowestIn_iff 1 suit s.cards (by decide)).mpr
    intro rank _
    unfold points
    omega
  unfold autoReady autoLimit
  rw [live]
  simp only [Bool.and_eq_true, decide_eq_true_eq, ↓reduceIte]
  constructor
  · omega
  · exact Nat.le_trans (by decide : points (0 : Rank) ≤ 2) (Nat.le_max_left _ _)

/-- A removed ready card cannot be a destination for a future exposed
    card: the only possible incoming card is itself automatically ready. -/
theorem autoReady_never_stack_target {earlier later : State} {support incoming : Card} {p : Place}
    (ready : autoReady earlier support = true) (stable : Stable later)
    (mode : later.live = earlier.live) (prior : incoming ∈ earlier.cards)
    (exposed : later.top p = some incoming) : canStack incoming support = false := by
  apply Bool.eq_false_iff.mpr
  intro fits
  obtain ⟨live, suit, eq⟩ := autoReady_stack_source_is_ace ready fits prior
  have ace := ace_ready_of_present (mode.trans live) (eq ▸ top_mem_cards exposed)
  have unexpectedly_ready : readyAt later p = true := by
    simp [readyAt, exposed, eq, ace]
  rw [stable p] at unexpectedly_ready
  contradiction

private theorem cannot_stack_on_ace (card : Card) (suit : Suit) :
    canStack card (.num suit 0) = false := by
  cases card with
  | num s rank =>
    simp only [canStack, decide_eq_false_iff_not]
    intro fits
    have step := fits.2
    unfold points at step
    omega
  | dragon d => rfl
  | flower => rfl

private theorem run_ending_in_ace {cards : List Card} {suit : Suit}
    (run : isRun cards = true) (bottom : cards.getLast? = some (.num suit 0)) :
    cards = [.num suit 0] := by
  induction cards with
  | nil => simp at bottom
  | cons first rest ih =>
    cases rest with
    | nil => simpa using bottom
    | cons next tail =>
      simp only [isRun, Bool.and_eq_true] at run
      have rest := ih run.2 (by simpa using bottom)
      have eq : next = .num suit 0 := (List.cons.inj rest).1
      rw [eq, cannot_stack_on_ace] at run
      exact False.elim (Bool.false_ne_true run.1)

/-- Before normalization the only whole run that can be placed on a ready
    card is a single exposed ace, which is also ready. -/
theorem run_stacked_on_ready_is_ace {s : State} {cards : List Card} {bottom support : Card}
    (ready : autoReady s support = true) (fits : canStack bottom support = true)
    (present : bottom ∈ s.cards) (run : isRun cards = true)
    (last : cards.getLast? = some bottom) :
    s.live = true ∧ ∃ suit, cards = [.num suit 0] := by
  obtain ⟨live, suit, same⟩ := autoReady_stack_source_is_ace ready fits present
  rw [same] at last
  exact ⟨live, suit, run_ending_in_ace run last⟩

/-- The same obstruction applies to moving a whole run. A run ending
    in an ace must be that single exposed ace. -/
theorem autoReady_never_run_target {earlier later : State} {support incoming : Card}
    {src : Col} {count : Nat}
    (ready : autoReady earlier support = true) (stable : Stable later)
    (mode : later.live = earlier.live) (prior : incoming ∈ earlier.cards)
    (run : isRun ((later.cols src).take count) = true)
    (bottom : ((later.cols src).take count).getLast? = some incoming) :
    canStack incoming support = false := by
  apply Bool.eq_false_iff.mpr
  intro fits
  obtain ⟨_, suit, eq⟩ := autoReady_stack_source_is_ace ready fits prior
  obtain rfl := eq
  have single := run_ending_in_ace run bottom
  have exposed : later.top (.col src) = some (.num suit 0) := by
    have initial : ((later.cols src).take count).IsPrefix (later.cols src) :=
      List.take_prefix _ _
    rw [single] at initial
    obtain ⟨rest, shape⟩ := initial
    simp [State.top, State.at, ← shape]
  have no_fit := autoReady_never_stack_target ready stable mode prior exposed
  simp [no_fit] at fits

end RemovedSupports

section CollectionBuffer

/-- Moving an unburied dragon can carry the displaced buffer contents along
    the same edge. There is no free-cell-to-free-cell drag in the rules. -/
inductive BufferHop : Place → Place → Type where
  | colToCol {src dst : Col} (different : src ≠ dst) : BufferHop (.col src) (.col dst)
  | colToFree (src : Col) (dst : Slot) : BufferHop (.col src) (.free dst)
  | freeToCol (src : Slot) (dst : Col) : BufferHop (.free src) (.col dst)

def BufferHop.action : BufferHop src dst → Action
  | .colToCol (src := src) (dst := dst) _ => .colToCol src dst 1
  | .colToFree src dst => .colToFree src dst
  | .freeToCol src dst => .freeToCol src dst

def BufferEmpty (s : State) : Place → Prop
  | .col i => s.cols i = []
  | .free j => s.free j = .empty

/-- A singleton in the old buffer can be rehomed with one legal drag.
    The raw state records the transfer before any automatic removals. -/
theorem BufferHop.relocate {s : State} {src dst : Place} (hop : BufferHop src dst) (card : Card)
    (stored : s.at src = [card]) (empty : BufferEmpty s dst) :
    ∃ raw, applyAction s hop.action = some raw ∧ raw.at src = [] ∧ raw.at dst = [card] ∧
      raw.live = s.live ∧ (∀ p, p ≠ src → p ≠ dst → raw.at p = s.at p) ∧
      ∀ j, raw.free j = .locked ↔ s.free j = .locked := by
  cases hop with
  | colToCol different =>
    rename_i i j
    change s.cols i = [card] at stored
    change s.cols j = [] at empty
    refine ⟨(s.setCol i []).setCol j [card], ?_, ?_, ?_, rfl, ?_, fun _ => Iff.rfl⟩
    · simp [BufferHop.action, applyAction, stored, empty, isRun, accepts, different]
    · simp [State.at, State.setCol, different]
    · simp [State.at, State.setCol]
    · rintro (k | k) hs hd
      · simp [State.at, State.setCol, show k ≠ i from fun eq => hs (by simp [eq]),
          show k ≠ j from fun eq => hd (by simp [eq])]
      · rfl
  | colToFree i j =>
    change s.cols i = [card] at stored
    change s.free j = .empty at empty
    refine ⟨(s.pop (.col i)).setFree j (.hold card), ?_, ?_, ?_, rfl, ?_, ?_⟩
    · simp [BufferHop.action, applyAction, State.top, State.at, stored, empty]
    · simp [State.at, State.setFree, State.pop, State.setCol, stored]
    · simp [State.at, State.setFree, FreeCell.cards]
    · rintro (k | k) hs hd
      · exact pop_at_other s (.col i) (.col k) hs
      · simp [State.at, State.setFree, State.pop, State.setCol,
          show k ≠ j from fun eq => hd (by simp [eq])]
    · intro k
      by_cases at_dst : k = j
      · subst k
        simp [State.setFree, empty]
      · simp [State.setFree, State.pop, State.setCol, at_dst]
  | freeToCol i j =>
    change s.cols j = [] at empty
    refine ⟨(s.pop (.free i)).setCol j [card], ?_, ?_, ?_, rfl, ?_, ?_⟩
    · simp [BufferHop.action, applyAction, State.top, stored, empty, accepts]
    · exact (pop_at_same s (.free i)).trans (by simp [stored])
    · simp [State.at, State.setCol]
    · rintro (k | k) hs hd
      · simp [State.at, State.setCol, State.pop, State.setFree,
          show k ≠ j from fun eq => hd (by simp [eq])]
      · exact pop_at_other s (.free i) (.free k) hs
    · intro k
      simp [State.setCol, State.pop, State.setFree]
      by_cases at_src : k = i
      · subst k
        simp [State.at, FreeCell.cards] at stored
        cases held : s.free i <;> simp_all
      · simp [at_src]

/-- An empty buffer needs no drag. A buffer with one card uses the same kind
    of move as the original relocation. -/
theorem BufferHop.replay {s : State} {src dst : Place} (hop : BufferHop src dst)
    (capacity : (s.at src).length ≤ 1) (empty : BufferEmpty s dst) :
    ∃ raw, raw.at src = [] ∧ raw.at dst = s.at src ∧
      (if s.at src = [] then raw = s else applyAction s hop.action = some raw) ∧
      raw.live = s.live ∧ (∀ p, p ≠ src → p ≠ dst → raw.at p = s.at p) ∧
      ∀ j, raw.free j = .locked ↔ s.free j = .locked := by
  cases contents : s.at src with
  | nil =>
    have dst_empty : s.at dst = [] := by
      cases dst <;> simp_all [BufferEmpty, State.at, FreeCell.cards]
    exact ⟨s, contents, dst_empty, by simp, rfl, fun _ _ _ => rfl, fun _ => Iff.rfl⟩
  | cons card rest =>
    have singleton : rest = [] := by
      cases rest <;> simp_all
    subst rest
    obtain ⟨raw, applied, left, arrived, mode, frame, locks⟩ := hop.relocate card contents empty
    exact ⟨raw, left, arrived, by simpa using applied, mode, frame, locks⟩

/-- The original dragon reserves a physical place. After early collection,
    that place serves as the buffer for the now-locked logical slot. The
    shadow may have already sent the buffered card home automatically. -/
structure CollectionBuffer (d : Dragon) (slot : Slot) (anchor : Place)
    (original shadow : State) : Prop where
  anchor_dragon : original.at anchor = [.dragon d]
  locked : shadow.free slot = .locked
  contents : (shadow.at anchor).Sublist
    ((original.at (.free slot)).filter (fun card => card != .dragon d))

theorem CollectionBuffer.initial (s : State) (d : Dragon) (slot : Slot)
    (occupied : s.free slot = .hold (.dragon d)) :
    CollectionBuffer d slot (.free slot) s (collectDragons s d slot) := by
  refine ⟨by simp [State.at, occupied, FreeCell.cards], by simp [collectDragons], ?_⟩
  simp [State.at, occupied, collectDragons, FreeCell.cards]

/-- The first relocation frees the logical slot in the original route.
    The corresponding column in the shadow already serves as an empty
    buffer, so the replay can save this manual action. -/
theorem CollectionBuffer.release {d : Dragon} {slot : Slot} {original shadow : State}
    (coupled : CollectionBuffer d slot (.free slot) original shadow) (dst : Col)
    (original_empty : BufferEmpty original (.col dst)) (shadow_empty : BufferEmpty shadow (.col dst)) :
    ∃ raw, applyAction original (.freeToCol slot dst) = some raw ∧
      CollectionBuffer d slot (.col dst) raw shadow := by
  obtain ⟨raw, moved, left, arrived, _, _, _⟩ :=
    (BufferHop.freeToCol slot dst).relocate (.dragon d) coupled.anchor_dragon original_empty
  exact ⟨raw, moved, arrived, coupled.locked,
    by simp [left, show shadow.at (.col dst) = [] from shadow_empty]⟩

/-- Once released, the buffer can follow a dragon around columns and free
    cells with at most one manual move per dragon relocation. -/
theorem CollectionBuffer.follow {d : Dragon} {slot : Slot} {src dst : Place}
    {original shadow : State} (coupled : CollectionBuffer d slot src original shadow)
    (hop : BufferHop src dst) (src_ne : src ≠ .free slot) (dst_ne : dst ≠ .free slot)
    (original_empty : BufferEmpty original dst) (shadow_empty : BufferEmpty shadow dst) :
    ∃ raw simulated, applyAction original hop.action = some raw ∧
      (if shadow.at src = [] then simulated = shadow else applyAction shadow hop.action = some simulated) ∧
      CollectionBuffer d slot dst raw simulated := by
  obtain ⟨raw, moved, _, arrived, _, frame, _⟩ :=
    hop.relocate (.dragon d) coupled.anchor_dragon original_empty
  have capacity : (shadow.at src).length ≤ 1 := by
    refine Nat.le_trans coupled.contents.length_le (Nat.le_trans (List.length_filter_le _ _) ?_)
    cases held : original.free slot <;> simp [State.at, FreeCell.cards, held]
  obtain ⟨simulated, _, buffer, replayed, _, _, locks⟩ := hop.replay capacity shadow_empty
  refine ⟨raw, simulated, moved, replayed, arrived, (locks slot).mpr coupled.locked, ?_⟩
  rw [buffer, frame (.free slot) (Ne.symm src_ne) (Ne.symm dst_ne)]
  exact coupled.contents

/-- Returning the anchor to the logical slot requires that slot to be empty.
    The shadow buffer is then empty already and needs no manual move. -/
theorem CollectionBuffer.return_to_slot {d : Dragon} {slot : Slot} {src : Col}
    {original shadow : State} (coupled : CollectionBuffer d slot (.col src) original shadow)
    (empty : BufferEmpty original (.free slot)) :
    ∃ raw, applyAction original (.colToFree src slot) = some raw ∧
      shadow.at (.col src) = [] ∧ CollectionBuffer d slot (.free slot) raw shadow := by
  obtain ⟨raw, moved, _, arrived, _, _, _⟩ :=
    (BufferHop.colToFree src slot).relocate (.dragon d) coupled.anchor_dragon empty
  have original_empty : original.at (.free slot) = [] := by
    change original.free slot = .empty at empty
    simp [State.at, empty, FreeCell.cards]
  have shadow_empty := coupled.contents
  rw [original_empty] at shadow_empty
  exact ⟨raw, moved, by simpa using shadow_empty, arrived, coupled.locked,
    by simp [State.at, coupled.locked, FreeCell.cards]⟩

theorem CollectionBuffer.normalize_shadow {d : Dragon} {slot : Slot} {anchor : Place}
    {original shadow next : State} (coupled : CollectionBuffer d slot anchor original shadow)
    (path : AutoSteps shadow next) : CollectionBuffer d slot anchor original next := by
  induction path with
  | refl => exact coupled
  | step edge _ ih =>
    cases edge with
    | pop p _ =>
      apply ih
      refine ⟨coupled.anchor_dragon, ?_, ?_⟩
      · cases p with
        | col i => exact coupled.locked
        | free j =>
          by_cases same : slot = j
          · subst j
            simp [State.pop, State.setFree, coupled.locked]
          · simp [State.pop, State.setFree, same, coupled.locked]
      · by_cases same : anchor = p
        · subst p
          rw [pop_at_same]
          exact (List.tail_sublist _).trans coupled.contents
        · rw [pop_at_other _ _ _ same]
          exact coupled.contents

theorem CollectionBuffer.initial_step {s t : State} {d : Dragon} {slot : Slot}
    (occupied : s.free slot = .hold (.dragon d)) (early : step s (.collect d slot) = some t) :
    CollectionBuffer d slot (.free slot) s t := by
  simp only [step, applyAction] at early
  split at early
  · have result : autoReduce (collectDragons s d slot) = t := by simpa using early
    rw [← result]
    exact (CollectionBuffer.initial s d slot occupied).normalize_shadow (autoReduce_spec _).1
  · contradiction

/-- If normalization empties the logical slot, its displaced contents also
    leave the shadow buffer. A missing copy has already been sent home. -/
theorem CollectionBuffer.replay_auto {d : Dragon} {slot : Slot} {anchor : Place}
    {original shadow next : State} (coupled : CollectionBuffer d slot anchor original shadow)
    (edge : AutoStep original next) (mode : shadow.live = original.live)
    (subset : ∀ c ∈ shadow.cards, c ∈ original.cards) :
    ∃ simulated, AutoSteps shadow simulated ∧ CollectionBuffer d slot anchor next simulated := by
  cases edge with
  | pop p ready =>
    have anchor_ne : anchor ≠ p := by
      intro same
      subst p
      simp [readyAt, State.top, coupled.anchor_dragon, autoReady] at ready
    have retained := (pop_at_other original p anchor anchor_ne).trans coupled.anchor_dragon
    by_cases logical : Place.free slot = p
    · subst p
      cases cell : original.free slot with
      | empty | locked => simp [readyAt, State.top, State.at, cell, FreeCell.cards] at ready
      | hold card =>
        have orig_ready : autoReady original card = true := by
          simpa [readyAt, State.top, State.at, cell, FreeCell.cards] using ready
        have logical_empty : (original.pop (.free slot)).at (.free slot) = [] := by
          rw [pop_at_same]
          simp [State.at, cell, FreeCell.cards]
        have not_dragon : card ≠ .dragon d := by
          intro same
          simp [same, autoReady] at orig_ready
        have buffer_subset : (shadow.at anchor).Sublist [card] := by
          simpa [State.at, cell, FreeCell.cards, not_dragon] using coupled.contents
        cases buffer : shadow.at anchor with
        | nil =>
          exact ⟨shadow, .refl _, retained, coupled.locked, by simp [buffer, logical_empty]⟩
        | cons first rest =>
          have count := buffer_subset.length_le
          have shape : rest = [] := by cases rest <;> simp_all
          have same : first = card := by
            have mem := buffer_subset.subset (by simp [buffer] : first ∈ shadow.at anchor)
            simpa using mem
          have buffer_single : shadow.at anchor = [card] := by simpa [same, shape] using buffer
          have top : shadow.top anchor = some card := by simp [State.top, buffer_single]
          have auto_edge : AutoStep shadow (shadow.pop anchor) := .pop shadow anchor (by
            simp [readyAt, top, autoReady_of_card_subset mode subset (top_mem_cards top) orig_ready])
          have trace : AutoSteps shadow (shadow.pop anchor) := .step auto_edge (.refl _)
          exact ⟨shadow.pop anchor, trace, retained, (coupled.normalize_shadow trace).locked,
            by simp [pop_at_same, buffer_single, logical_empty]⟩
    · exact ⟨shadow, .refl _, retained, coupled.locked,
        by simpa only [pop_at_other original p (.free slot) logical] using coupled.contents⟩

end CollectionBuffer

end Shenzhen
