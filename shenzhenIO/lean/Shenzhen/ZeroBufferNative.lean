import Shenzhen.ZeroBufferLoop

namespace Shenzhen.ZeroBuffer.Native

abbrev Word := BitVec 16
abbrev Masks := Suit → Word

def rankBit (r : Rank) : Word := 1#16 <<< r.val

theorem rankBit_test (r : Rank) (i : Nat) : (rankBit r).getLsbD i = decide (i = r.val) := by
  have bound := r.isLt
  apply Bool.eq_iff_iff.mpr
  simp only [rankBit, BitVec.getLsbD_shiftLeft, BitVec.getLsbD_one, Bool.and_eq_true_iff,
    Bool.not_eq_true', decide_eq_true_eq, decide_eq_false_iff_not]
  omega

def setRank (m : Masks) (s : Suit) (r : Rank) : Masks :=
  fun t => if t = s then m t ||| rankBit r else m t

def clearRank (m : Masks) (s : Suit) (r : Rank) : Masks :=
  fun t => if t = s then m t &&& ~~~rankBit r else m t

def insert (m : Masks) : Card → Masks
  | .num s r => setRank m s r
  | _ => m

def erase (m : Masks) : Card → Masks
  | .num s r => clearRank m s r
  | _ => m

def tag (m : Masks) : Card → Bool
  | .num s r => (m s).getLsbD r.val
  | _ => false

theorem tag_insert (m : Masks) (c : Card) (s : Suit) (r : Rank) :
    tag (insert m c) (.num s r) = (tag m (.num s r) || decide (c = .num s r)) := by
  cases c with
  | dragon | flower => simp [insert]
  | num t k =>
    by_cases suit : s = t
    · subst t
      simp [tag, insert, setRank, rankBit_test, Fin.val_inj, eq_comm]
    · simp [tag, insert, setRank, suit, Ne.symm suit]

theorem tag_erase (m : Masks) (c : Card) (s : Suit) (r : Rank) :
    tag (erase m c) (.num s r) = (tag m (.num s r) && decide (c ≠ .num s r)) := by
  cases c with
  | dragon | flower => simp [erase]
  | num t k =>
    by_cases suit : s = t
    · subst t
      simp only [tag, erase, clearRank, ↓reduceIte, BitVec.getLsbD_and, BitVec.getLsbD_not,
        rankBit_test, Fin.val_inj, Card.num.injEq, true_and, show r.val < 16 by omega,
        decide_true, Bool.true_and, decide_not, eq_comm]
    · simp [tag, erase, clearRank, suit, Ne.symm suit]

def remainingMasks (cards : List Card) : Masks := cards.foldr (fun c m => insert m c) (fun _ => 0)

theorem tag_remainingMasks (cards : List Card) (s : Suit) (r : Rank) :
    tag (remainingMasks cards) (.num s r) = cards.contains (.num s r) := by
  induction cards with
  | nil => simp [remainingMasks, tag]
  | cons c rest ih =>
    change tag (insert (remainingMasks rest) c) (.num s r) = (c :: rest).contains (.num s r)
    rw [tag_insert, ih]
    by_cases eq : c = .num s r <;> simp [eq, eq_comm]

def trimMasks (support remaining : Masks) (removed : List Card) : Masks × Masks :=
  removed.foldl (fun (seen, left) c => (insert seen c, erase left c)) (support, remaining)

theorem trimMasks_support (support remaining : Masks) (removed : List Card) (s : Suit) (r : Rank) :
    tag (trimMasks support remaining removed).1 (.num s r) =
      (tag support (.num s r) || removed.contains (.num s r)) := by
  induction removed generalizing support remaining with
  | nil => simp [trimMasks]
  | cons c rest ih =>
    change tag (trimMasks (insert support c) (erase remaining c) rest).1 (.num s r) = _
    rw [ih, tag_insert]
    by_cases eq : c = .num s r <;> simp [eq, eq_comm]

/-- Clearing a rank bit represents list removal because valid inputs have
    no second physical copy of that number in the retained tableau. -/
theorem trimMasks_remaining (support remaining : Masks) (removed kept : List Card)
    (s : Suit) (r : Rank)
    (init : tag remaining (.num s r) = (removed ++ kept).contains (.num s r))
    (unique : (removed ++ kept).count (.num s r) ≤ 1) :
    tag (trimMasks support remaining removed).2 (.num s r) = kept.contains (.num s r) := by
  induction removed generalizing support remaining with
  | nil => exact init
  | cons c rest ih =>
    change tag (trimMasks (insert support c) (erase remaining c) rest).2 (.num s r) = _
    apply ih
    · rw [tag_erase, init]
      by_cases eq : c = .num s r
      · subst c
        have absent : Card.num s r ∉ rest ++ kept := by
          intro mem
          have count := List.count_pos_iff.mpr mem
          change (Card.num s r :: (rest ++ kept)).count (.num s r) ≤ 1 at unique
          rw [List.count_cons_self] at unique
          omega
        simp [absent]
      · simp [List.cons_append, eq, eq_comm]
    · exact Nat.le_trans ((List.sublist_cons_self c _).count_le _) unique

/-- A backing array is in native bottom-first order. Only the first
    `height` entries are retained. -/
def retained (storage : Array Card) (height : Nat) : List Card :=
  (storage.toList.take height).reverse

theorem retained_trim (storage : Array Card) {height n : Nat} (inBounds : height ≤ storage.size)
    (trim : n ≤ height) :
    retained storage (height - n) = (retained storage height).drop n := by
  simp only [retained, List.reverse_take, List.drop_drop]
  congr 1
  simp only [Array.length_toList] at *
  omega

def home (remaining : Masks) : Card → Bool
  | .num s r => decide ((remaining s &&& (rankBit r - 1)) = 0#16)
  | _ => false

private theorem lower_bit_finite (r : Rank) (i : Fin 16) :
    (rankBit r - 1).getLsbD i.val = decide (i.val < r.val) := by
  revert r i
  decide +kernel

private theorem home_iff (m : Masks) (s : Suit) (r : Rank) :
    home m (.num s r) = true ↔ ∀ k : Rank, k.val < r.val → tag m (.num s k) = false := by
  simp only [home, decide_eq_true_eq, BitVec.eq_of_getLsbD_eq_iff,
    BitVec.getLsbD_and, BitVec.getLsbD_zero]
  constructor
  · intro none k lt
    have hk : k.val < 16 := by omega
    specialize none k.val hk
    rw [show (rankBit r - 1).getLsbD k.val = true from
      (lower_bit_finite r ⟨k.val, hk⟩).trans (decide_eq_true lt), Bool.and_true] at none
    exact none
  · intro none i bound
    rw [lower_bit_finite r ⟨i, bound⟩]
    by_cases lt : i < r.val
    · have value := none ⟨i, by omega⟩ lt
      simpa [tag, lt] using value
    · simp [lt]

/-- The native test assumes that its argument is present. This is satisfied
    at the tableau top and at an occupied numeric slot. -/
theorem home_refines {b : Barrier} {m : Masks} {s : Suit} {r : Rank}
    (mask : ∀ k : Rank, tag m (.num s k) = b.core.cards.contains (.num s k))
    (present : Card.num s r ∈ b.core.cards) :
    home m (.num s r) = ZeroBuffer.home b (.num s r) := by
  apply Bool.eq_iff_iff.mpr
  rw [home_iff]
  simp only [ZeroBuffer.home, decide_eq_true_eq, mask]
  constructor
  · intro forbidden
    apply Nat.le_antisymm _ (lowest_le_of_mem present)
    have rmax : points r ≤ 10 := by simp [points]
    apply (le_lowestIn_iff _ _ _ rmax).mpr
    intro k mem
    exact Nat.le_of_not_gt (fun lower =>
      Bool.noConfusion ((forbidden k (by simp [points] at lower; omega)).symm.trans
        (List.contains_iff_mem.mpr mem)))
  · intro low k lt
    apply Bool.eq_false_iff.mpr
    intro hit
    have mem := List.contains_iff_mem.mp hit
    have bound := lowest_le_of_mem mem
    rw [← low] at bound
    simp [points] at bound
    omega

def otherSuits (m : Masks) : Suit → Word
  | .r => m .g ||| m .b
  | .g => m .r ||| m .b
  | .b => m .r ||| m .g

def fits (support : Masks) : Card → Bool
  | .num s r => r.val != 8 && decide ((otherSuits support s &&& (rankBit r <<< 1)) ≠ 0#16)
  | _ => false

private theorem next_bit (r : Rank) (i : Nat) :
    ((rankBit r : Word) <<< 1).getLsbD i = decide (i = r.val + 1) := by
  have bound := r.isLt
  apply Bool.eq_iff_iff.mpr
  simp only [BitVec.getLsbD_shiftLeft, rankBit_test,
    Bool.and_eq_true_iff, decide_eq_true_eq, Bool.not_eq_true', decide_eq_false_iff_not]
  omega

private theorem intersects_next (m : Word) (r : Rank) :
    (m &&& (rankBit r <<< 1)) ≠ 0#16 ↔ m.getLsbD (r.val + 1) = true := by
  simp only [ne_eq, BitVec.eq_of_getLsbD_eq_iff, BitVec.getLsbD_and, BitVec.getLsbD_zero, next_bit]
  constructor
  · intro noZero
    apply Bool.eq_true_of_ne_false
    intro absent
    apply noZero
    intro i _
    by_cases eq : i = r.val + 1 <;> simp_all
  · intro yes zero
    have val := zero (r.val + 1) (by omega)
    simp [yes] at val

theorem fits_refines (support : Masks) {c : Card} : fits support c = true ↔
    ∃ d : Card, tag support d = true ∧ canStack c d = true := by
  cases c with
  | dragon | flower => simp [fits, canStack]
  | num s r =>
    simp only [fits, Bool.and_eq_true_iff, bne_iff_ne, decide_eq_true_eq, intersects_next]
    constructor
    · rintro ⟨belowNine, bits⟩
      let rank : Rank := ⟨r.val + 1, by omega⟩
      have lift (t : Suit) (apart : s ≠ t) (hit : (support t).getLsbD (r.val + 1) = true) :
          ∃ d : Card, tag support d = true ∧ canStack (.num s r) d = true := by
        exact ⟨.num t rank, hit, by simp [canStack, points, rank, apart]⟩
      cases s <;> simp only [otherSuits, BitVec.getLsbD_or, Bool.or_eq_true_iff] at bits
      · exact bits.elim (lift .g (by decide)) (lift .b (by decide))
      · exact bits.elim (lift .r (by decide)) (lift .b (by decide))
      · exact bits.elim (lift .r (by decide)) (lift .g (by decide))
    · rintro ⟨d, hit, stacks⟩
      cases d with
      | dragon | flower => simp [canStack] at stacks
      | num t k =>
        change decide (s ≠ t ∧ points r + 1 = points k) = true at stacks
        obtain ⟨apart, eq⟩ : s ≠ t ∧ points r + 1 = points k := of_decide_eq_true stacks
        have ranks : r.val + 1 = k.val := by simp [points] at eq; omega
        refine ⟨by omega, ?_⟩
        rw [ranks]
        cases s <;> cases t <;> simp_all [otherSuits, tag, BitVec.getLsbD_or]

/-- The backing columns never change. `height` plays the role of the C++
    height array. All values are at most 40 on valid Phase 2 inputs. -/
structure Scan where
  storage : Col → Array Card
  height : Col → Nat
  cells : Slot → FreeCell
  remaining : Masks
  support : Masks

def Scan.column (b : Scan) (i : Col) : List Card := retained (b.storage i) (b.height i)

def Scan.top (b : Scan) (i : Col) : Option Card :=
  if b.height i = 0 then none else (b.storage i)[b.height i - 1]?

theorem top_refines {b : Scan} {i : Col} (bounded : b.height i ≤ (b.storage i).size) :
    b.top i = (b.column i).head? := by
  unfold Scan.top Scan.column retained
  split
  · rename_i empty
    simp [empty]
  · rename_i positive
    rw [List.head?_eq_getElem?, List.getElem?_reverse' (j := b.height i - 1)]
    · rw [List.getElem?_take]
      simp [show b.height i - 1 < b.height i by omega]
    · simp [List.length_take, Nat.min_eq_left bounded]
      omega

def Scan.core (b : Scan) : State := ⟨b.column, b.cells, true⟩

def initialScan (s : State) : Scan :=
  ⟨fun i => (s.cols i).reverse.toArray, fun i => (s.cols i).length, s.free,
    remainingMasks s.cards, fun _ => 0⟩

theorem initialize_core (s : State) : (initialScan s).core = {s with live := true} := by
  cases s with
  | mk cols free live =>
    apply congrArg (fun cs => State.mk cs free true)
    funext i
    simp [initialScan, Scan.column, retained, List.reverse_take]

def countHeld (b : Scan) (d : Dragon) : Nat :=
  (List.finRange 3).countP (fun j => b.cells j == .hold (.dragon d))

def countExposed (b : Scan) (d : Dragon) : Nat :=
  (List.finRange 8).countP (fun i => b.top i == some (.dragon d)) + countHeld b d

/-- Scan from the physical top toward index zero, stopping at the first
    mismatched adjacency, exactly as in the native `j` loop. -/
def scanKeep (cards : Array Card) (fitsBottom : Card → Bool) : Nat → Nat → Nat → Nat
  | 0, _, keep => keep
  | j + 1, top, keep =>
    match cards[j]? with
    | none => keep
    | some bottom =>
      if j + 1 < top && !(cards[j + 1]?.any (fun upper => canStack upper bottom)) then keep
      else scanKeep cards fitsBottom j top (if fitsBottom bottom then j else keep)

def Scan.removableTop (b : Scan) (collect : Dragon → Bool) (i : Col) : Bool :=
  (b.top i).any fun c =>
    match c with
    | .flower => true
    | .dragon d => collect d
    | .num .. => home b.remaining c

def Scan.keepHeight (b : Scan) (collect : Dragon → Bool) (i : Col) : Nat :=
  let h := b.height i
  scanKeep (b.storage i) (fits b.support) h h (if b.removableTop collect i then h - 1 else h)

def Scan.trim (b : Scan) (i : Col) (keep : Nat) : Scan :=
  let cards := (b.column i).take (b.height i - keep)
  let (seen, left) := trimMasks b.support b.remaining cards
  { b with height := fun j => if j = i then keep else b.height j, support := seen, remaining := left }

def Scan.expose (b : Scan) : Scan :=
  { b with support := (List.finRange 8).foldl (fun bits i => (b.top i).elim bits (insert bits)) b.support }

def Scan.ready (b : Scan) (d : Dragon) : Bool := countExposed b d == 4 && countHeld b d != 0

def Scan.canOpen (b : Scan) (j : Slot) : Bool :=
  match b.cells j with
  | .hold (.dragon d) => b.ready d && decide (1 < countHeld b d)
  | .hold c => home b.remaining c || fits b.support c
  | _ => false

def Scan.reserve (b : Scan) (ready : Dragon → Bool) : Scan :=
  { b with cells := fun j =>
      match b.cells j with
      | .hold (.dragon d) => if ready d then .locked else b.cells j
      | _ => b.cells j }

def Scan.trimOne (ready : Dragon → Bool) (entry : Scan × Bool) (i : Col) : Option (Scan × Bool) :=
  let (b, changed) := entry
  let keep := b.keepHeight ready i
  if keep = 0 then none else some (b.trim i keep, changed || keep != b.height i)

def Scan.round (b : Scan) : Option (Scan × Bool) :=
  let exposed := b.expose
  if (List.finRange 3).any exposed.canOpen then none else
    (List.finRange 8).foldlM (Scan.trimOne exposed.ready) (exposed.reserve exposed.ready, false)

def Scan.saturate : Nat → Scan → Bool
  | 0, _ => false
  | fuel + 1, b =>
    match b.round with
    | none => false
    | some (next, changed) => if changed then Scan.saturate fuel next else true

def blocked (s : State) : Bool :=
  if !s.live || hasEmptySlot s || (List.finRange 8).any (fun i => (s.cols i).isEmpty) then false
  else (initialScan s).saturate (s.cards.length + 1)

/-- The reference barrier records which dragon reserved each used slot.
    The executable scan only keeps the slot's native locked marker. -/
structure Represents (native : Scan) (model : Barrier) : Prop where
  core : native.core = model.core
  validCore : ValidState model.core
  inBounds : ∀ i, native.height i ≤ (native.storage i).size
  remaining : ∀ suit rank, tag native.remaining (.num suit rank) =
    model.core.cards.contains (.num suit rank)
  support : ∀ suit rank, tag native.support (.num suit rank) = model.support (.num suit rank)

theorem initial_represents {s : State} (valid : ValidState s) (noEmpty : hasEmptySlot s = false) :
    Represents (initialScan s) (initialBarrier s) := by
  have cells j : ((initialBarrier s).free j).core = s.free j := by
    cases h : s.free j with
    | empty =>
      have opens : hasEmptySlot s = true :=
        List.any_eq_true.mpr ⟨j, List.mem_finRange j, decide_eq_true h⟩
      simp [noEmpty] at opens
    | locked | hold => simp [initialBarrier, h, Cell.core]
  have core : (initialBarrier s).core = {s with live := true} := by
    cases s
    exact congrArg (fun fs => State.mk _ fs true) (funext cells)
  refine ⟨(initialize_core s).trans core.symm, ?_, ?_, ?_, ?_⟩
  · rw [core]
    cases s
    exact valid
  · intro i
    simp [initialScan]
  · intro suit rank
    simpa [initialScan, core, State.cards, State.at] using tag_remainingMasks s.cards suit rank
  · intro suit rank
    simp [initialScan, initialBarrier, tag]

theorem trim_core_refines {b : Scan} {model : Barrier} (related : Represents b model)
    (i : Col) {keep : Nat} (le : keep ≤ b.height i) :
    (b.trim i keep).core = (trimColumn model i (b.height i - keep)).core := by
  have cols j : b.column j = model.cols j := congrArg (fun s : State => s.cols j) related.core
  have slots j : b.cells j = (model.free j).core := congrArg (fun s : State => s.free j) related.core
  simp only [Scan.core, Barrier.core, State.mk.injEq]
  refine ⟨?_, funext slots, trivial⟩
  funext j
  change retained (b.storage j) (if j = i then keep else b.height j) =
    (if j = i then (model.cols i).drop (b.height i - keep) else model.cols j)
  by_cases equal : j = i
  · subst j
    simp only [↓reduceIte]
    rw [← cols i]
    have n := retained_trim (b.storage i) (related.inBounds i) (n := b.height i - keep) (by omega)
    have height : b.height i - (b.height i - keep) = keep := by omega
    rw [height] at n
    exact n
  · simpa [equal, Scan.column] using cols j

theorem trim_support_refines {b : Scan} {model : Barrier} (related : Represents b model)
    (i : Col) (keep : Nat) (s : Suit) (r : Rank) :
    tag (b.trim i keep).support (.num s r) =
      (trimColumn model i (b.height i - keep)).support (.num s r) := by
  have cols : b.column i = model.cols i := congrArg (fun t : State => t.cols i) related.core
  simp only [Scan.trim, trimMasks_support, cols, related.support, trimColumn, addSupport]

private theorem trim_partitions (model : Barrier) (i : Col) (n : Nat) :
    model.core.cards.Perm ((model.cols i).take n ++ (trimColumn model i n).core.cards) := by
  let p : Place := .col i
  let rest := places.erase p
  let after := trimColumn model i n
  have order : places.Perm (p :: rest) := List.perm_cons_erase (mem_places p)
  have rest_same : rest.flatMap model.core.at = rest.flatMap after.core.at := by
    simp only [List.flatMap]
    congr 1
    apply List.map_congr_left
    intro q mem
    have unique : places.Nodup := by decide
    have apart : q ≠ p := fun eq => unique.not_mem_erase (eq ▸ mem)
    cases q with
    | col j =>
      have ne : j ≠ i := fun eq => apart (congrArg Place.col eq)
      simp [after, trimColumn, addSupport, Barrier.core, State.at, ne]
    | free j => rfl
  have first := order.flatMap_right model.core.at
  have second := (order.flatMap_right after.core.at).append_left ((model.cols i).take n)
  simp only [List.flatMap_cons] at first second
  rw [rest_same] at first
  have split : model.core.at p ++ rest.flatMap after.core.at =
      (model.cols i).take n ++ (after.core.at p ++ rest.flatMap after.core.at) := by
    have col : after.core.at p = (model.cols i).drop n := by
      simp [after, p, trimColumn, addSupport, Barrier.core, State.at]
    rw [col]
    change model.cols i ++ _ = _
    rw [← List.append_assoc, List.take_append_drop]
  rw [split] at first
  exact first.trans second.symm

theorem trim_represents {b : Scan} {model : Barrier} (related : Represents b model)
    (i : Col) {keep : Nat} (le : keep ≤ b.height i) :
    Represents (b.trim i keep) (trimColumn model i (b.height i - keep)) := by
  let n := b.height i - keep
  let after := trimColumn model i n
  have perm := trim_partitions model i n
  have count_le (c : Card) : after.core.cards.count c ≤ model.core.cards.count c := by
    change (trimColumn model i n).core.cards.count c ≤ model.core.cards.count c
    rw [perm.count_eq, List.count_append]
    omega
  refine ⟨trim_core_refines related i le,
    ⟨fun s r => Nat.le_trans (count_le _) (related.validCore.1 s r),
      Nat.le_trans (count_le _) related.validCore.2.1,
      fun d => Nat.le_trans (count_le _) (related.validCore.2.2.1 d), related.validCore.2.2.2⟩,
    ?_, ?_, trim_support_refines related i keep⟩
  · intro j
    by_cases equal : j = i
    · subst j
      simpa [Scan.trim] using Nat.le_trans le (related.inBounds i)
    · simpa [Scan.trim, equal] using related.inBounds j
  · intro s r
    have cols : b.column i = model.cols i := congrArg (fun t : State => t.cols i) related.core
    change tag (trimMasks b.support b.remaining ((b.column i).take n)).2 (.num s r) = _
    rw [cols]
    apply trimMasks_remaining
    · rw [related.remaining, perm.contains_eq]
    · rw [← perm.count_eq]
      exact related.validCore.1 s r

/-- The proof obligation for the inner, height-indexed scan. Only successful
    rounds need to simulate, since any native early exit returns false. -/
def RoundRefines : Prop :=
  ∀ {b next : Scan} {model : Barrier} {changed : Bool}, Represents b model →
    b.round = some (next, changed) →
    ∃ after, relaxRound model = some (after, changed) ∧ Represents next after

private theorem saturate_refines (rounds : RoundRefines) {b : Scan} {model : Barrier}
    (related : Represents b model) (fuel : Nat) (yes : b.saturate fuel = true) :
    ∃ after, ZeroBuffer.saturate fuel model = some after := by
  induction fuel generalizing b model with
  | zero => simp [Scan.saturate] at yes
  | succ fuel ih =>
    cases h : b.round with
    | none => simp [Scan.saturate, h] at yes
    | some pair =>
      obtain ⟨next, changed⟩ := pair
      obtain ⟨after, step, related'⟩ := rounds related h
      cases changed with
      | false => exact ⟨after, by simp [ZeroBuffer.saturate, step]⟩
      | true =>
        obtain ⟨final, found⟩ := ih related' (by simpa [Scan.saturate, h] using yes)
        exact ⟨final, by simpa [ZeroBuffer.saturate, step] using found⟩

theorem blocked_sound_of_round_refines (rounds : RoundRefines) {s : State}
    (valid : ValidState s) (yes : blocked s = true) (n : Nat) : ¬ WinsIn s n := by
  unfold blocked at yes
  split at yes
  · contradiction
  · rename_i kept
    have noEmpty : hasEmptySlot s = false := by
      apply Bool.eq_false_iff.mpr
      intro h
      simp [h] at kept
    obtain ⟨after, cert⟩ := saturate_refines rounds (initial_represents valid noEmpty) _ yes
    exact saturate_no_win valid noEmpty cert n

end Shenzhen.ZeroBuffer.Native
