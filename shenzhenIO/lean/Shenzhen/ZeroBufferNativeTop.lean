import Shenzhen.ZeroBufferNative

namespace Shenzhen.ZeroBuffer.Native

private theorem retained_get {cards : Array Card} {h k : Nat}
    (bound : h ≤ cards.size) (live : k < h) : (retained cards h)[k]? = cards[h - 1 - k]? := by
  unfold retained
  rw [List.getElem?_reverse' (j := h - 1 - k)]
  · rw [List.getElem?_take]
    simp [show h - 1 - k < h by omega]
  · simp [List.length_take, Nat.min_eq_left bound]
    omega

/-- The descending native scan expressed as a walk along the top-first run. -/
def keepList (fitsBottom : Card → Bool) : List Card → Option Card → Nat → Nat
  | [], _, keep => keep
  | card :: tail, previous, keep =>
    if previous.any (fun upper => !canStack upper card) then keep
    else keepList fitsBottom tail (some card) (if fitsBottom card then tail.length else keep)

theorem scanKeep_refines (cards : Array Card) (fitsBottom : Card → Bool) {h : Nat}
    (bound : h ≤ cards.size) (j keep : Nat) (inside : j ≤ h) :
    scanKeep cards fitsBottom j h keep = keepList fitsBottom (retained cards j)
      (if j < h then cards[j]? else none) keep := by
  induction j generalizing keep with
  | zero => rfl
  | succ j ih =>
    have nextIn : j + 1 ≤ cards.size := Nat.le_trans inside bound
    cases shape : retained cards (j + 1) with
    | nil =>
      have len : (retained cards (j + 1)).length = j + 1 := by
        simp [retained, Nat.min_eq_left nextIn]
      simp [shape] at len
    | cons card tail =>
      have hit : cards[j]? = some card := by
        have atTop := retained_get (cards := cards) (h := j + 1) (k := 0) nextIn (by omega)
        simpa [shape] using atTop.symm
      have below : retained cards j = tail := by
        have cut := retained_trim cards nextIn (n := 1) (by omega)
        simpa [shape] using cut
      have len : tail.length = j := by
        rw [← below]
        simp [retained, Nat.min_eq_left (show j ≤ cards.size by omega)]
      have reduced := ih (if fitsBottom card then j else keep) (by omega)
      have middle : (if j < h then cards[j]? else none) = some card := by simp [hit, show j < h by omega]
      rw [middle, below] at reduced
      rw [scanKeep, hit, keepList, len, ← reduced]
      by_cases deeper : j + 1 < h
      · have next : j + 1 < cards.size := by omega
        simp [deeper, Array.getElem?_eq_getElem next]
      · simp [deeper]

private def prefixFits (fitsBottom : Card → Bool) : List Card → Option Card → Nat → Bool
  | card :: _, previous, 1 => !(previous.any fun upper => !canStack upper card) && fitsBottom card
  | card :: tail, previous, n + 2 =>
    !(previous.any fun upper => !canStack upper card) && prefixFits fitsBottom tail (some card) (n + 1)
  | _, _, _ => false

private theorem prefixFits_eq (F : Card → Bool) {cards : List Card} {n : Nat}
    (bound : n ≤ cards.length) (previous : Option Card) :
    prefixFits F cards previous n =
      (!(cards.head?.any fun card => previous.any fun upper => !canStack upper card) &&
        (cards.take n).getLast?.any (fun bottom => isRun (cards.take n) && F bottom)) := by
  induction cards generalizing n previous with
  | nil =>
    have zero : n = 0 := by simpa using bound
    subst n
    rfl
  | cons c tail ih =>
    cases n with
    | zero => simp [prefixFits]
    | succ n =>
      cases n with
      | zero => simp [prefixFits, isRun]
      | succ n =>
        have within : n + 1 ≤ tail.length := by simpa using bound
        cases tail with
        | nil => simp at within
        | cons d rest =>
          rw [prefixFits, ih within (some c)]
          simp only [List.head?_cons, Option.any_some, Bool.not_not, List.take_succ_cons,
            List.getLast?_cons_cons, isRun]
          cases last : (d :: rest.take n).getLast? <;> simp [Bool.and_assoc]

private theorem keepList_spec (F : Card → Bool) (cards : List Card) (previous : Option Card)
    (seed : Nat) (seedBound : cards.length ≤ seed + 1) :
    let out := keepList F cards previous seed
    (out = seed ∨ ∃ n ≤ cards.length, prefixFits F cards previous n = true ∧ out = cards.length - n) ∧
    out ≤ seed ∧ ∀ n ≤ cards.length, prefixFits F cards previous n = true → out ≤ cards.length - n := by
  induction cards generalizing previous seed with
  | nil =>
    refine ⟨.inl rfl, Nat.le_refl _, ?_⟩
    intro n bound
    have zero : n = 0 := by simpa using bound
    simp [zero, prefixFits]
  | cons c tail ih =>
    by_cases reject : previous.any (fun upper => !canStack upper c) = true
    · simp only [keepList, reject, ↓reduceIte]
      refine ⟨.inl trivial, Nat.le_refl _, ?_⟩
      intro n _ fits
      cases n with
      | zero => simp [prefixFits] at fits
      | succ n => cases n <;> simp [prefixFits, reject] at fits
    · have accepts : previous.any (fun upper => !canStack upper c) = false := Bool.eq_false_iff.mpr reject
      let next := if F c then tail.length else seed
      have short : tail.length ≤ seed := by simp only [List.length_cons] at seedBound; omega
      have short' : tail.length ≤ next := by unfold next; split <;> omega
      have le : next ≤ seed := by unfold next; split <;> omega
      obtain ⟨origin, desc, all⟩ := ih (some c) next (by omega)
      have eq : keepList F (c :: tail) previous seed = keepList F tail (some c) next := by
        simp [keepList, accepts, next]
      rw [eq]
      refine ⟨?_, Nat.le_trans desc le, ?_⟩
      · rcases origin with same | ⟨n, bound, fits, same⟩
        · by_cases yes : F c = true
          · exact .inr ⟨1, by simp, by simp [prefixFits, accepts, yes], by simpa [next, yes] using same⟩
          · exact .inl (by simpa [next, yes] using same)
        · cases n with
          | zero => cases tail <;> simp [prefixFits] at fits
          | succ n =>
            exact .inr ⟨n + 2, by simp only [List.length_cons]; omega,
              by simp [prefixFits, accepts, fits], by simpa using same⟩
      · intro n bound fits
        cases n with
        | zero => simp [prefixFits] at fits
        | succ n =>
          cases n with
          | zero =>
            have yes : F c = true := by simpa [prefixFits, accepts] using fits
            simpa [next, yes] using desc
          | succ n =>
            have bound' : n + 1 ≤ tail.length := by simpa using bound
            simpa using all (n + 1) bound' (by simpa [prefixFits, accepts] using fits)

theorem fits_matches_check {b : Scan} {model : Barrier} (related : Represents b model) (c : Card) :
    fits b.support c = !noStackCheck model c := by
  apply Bool.eq_iff_iff.mpr
  rw [fits_refines]
  simp only [Bool.not_eq_true']
  constructor
  · rintro ⟨target, hit, stack⟩
    apply Bool.eq_false_iff.mpr
    intro no
    cases target with
    | dragon | flower => simp [tag] at hit
    | num suit rank =>
      have supported : model.support (.num suit rank) = true := (related.support suit rank).symm.trans hit
      have bad := noStackCheck_sound no _ supported
      simp [stack] at bad
  · intro no
    unfold noStackCheck at no
    obtain ⟨target, _, both⟩ := List.all_eq_false.mp no
    have yes : model.support target = true ∧ canStack c target = true := by simpa using both
    cases target with
    | dragon | flower => cases c <;> simp [canStack] at yes
    | num suit rank => exact ⟨.num suit rank, (related.support suit rank).trans yes.1, yes.2⟩

theorem height_eq_length {b : Scan} {model : Barrier} (related : Represents b model) (i : Col) :
    b.height i = (model.cols i).length := by
  have cols := congrArg (fun s : State => s.cols i) related.core
  change retained (b.storage i) (b.height i) = model.cols i at cols
  rw [← cols]
  simp [retained, Nat.min_eq_left (related.inBounds i)]

theorem trimCount_le_length (model : Barrier) (ready : Dragon → Bool) (cards : List Card) :
    trimCount model ready cards ≤ cards.length := by
  rcases fold_max_origin (List.range (cards.length + 1)) (fun n => canTrimRun model (cards.take n))
      (topTrim model ready cards) with origin | ⟨mem, _⟩
  · change trimCount model ready cards = _ at origin
    rw [origin]
    cases cards with
    | nil => exact Nat.le_refl _
    | cons c tail => cases c <;> simp [topTrim] <;> split <;> simp
  · exact Nat.le_of_lt_succ (List.mem_range.mp mem)

private theorem keepList_trimCount {b : Scan} {model : Barrier} (related : Represents b model)
    (ready : Dragon → Bool) (cards : List Card) :
    keepList (fits b.support) cards none (cards.length - topTrim model ready cards) =
      cards.length - trimCount model ready cards := by
  have top_le : topTrim model ready cards ≤ cards.length := by
    cases cards with
    | nil => exact Nat.le_refl _
    | cons c tail => cases c <;> simp [topTrim] <;> split <;> simp
  have top_small : topTrim model ready cards ≤ 1 := by
    cases cards with
    | nil => simp [topTrim]
    | cons c tail => cases c <;> simp [topTrim] <;> split <;> decide
  have fit (n : Nat) (h : n ≤ cards.length) :
      prefixFits (fits b.support) cards none n = canTrimRun model (cards.take n) := by
    rw [prefixFits_eq _ h]
    cases cards.head? <;> simp [canTrimRun, fits_matches_check related]
  let seed := topTrim model ready cards
  let out := keepList (fits b.support) cards none (cards.length - seed)
  let best := trimCount model ready cards
  obtain ⟨origin, seed_le, every⟩ := keepList_spec (fits b.support) cards none
    (cards.length - seed) (by change seed ≤ 1 at top_small; omega)
  obtain ⟨base, lower⟩ := fold_max_le (List.range (cards.length + 1))
    (fun n => canTrimRun model (cards.take n)) seed
  change seed ≤ best at base
  change out = cards.length - best
  apply Nat.le_antisymm
  · rcases fold_max_origin (List.range (cards.length + 1))
      (fun n => canTrimRun model (cards.take n)) seed with same | ⟨mem, found⟩
    · change best = seed at same
      rw [same]
      exact seed_le
    · have within := Nat.le_of_lt_succ (List.mem_range.mp mem)
      exact every best within ((fit best within).trans found)
  · rcases origin with same | ⟨n, within, found, same⟩
    · change out = cards.length - seed at same
      omega
    · change out = cards.length - n at same
      have le : n ≤ best := lower n (List.mem_range.mpr (by omega)) ((fit n within).symm.trans found)
      omega

theorem keepHeight_refines {b : Scan} {model : Barrier} (related : Represents b model)
    (ready : Dragon → Bool) (i : Col) :
    b.keepHeight ready i = b.height i - trimCount model ready (model.cols i) := by
  have col : b.column i = model.cols i := congrArg (fun s : State => s.cols i) related.core
  have h := height_eq_length related i
  have head := top_refines (related.inBounds i)
  have base : (if b.removableTop ready i then b.height i - 1 else b.height i) =
      b.height i - topTrim model ready (model.cols i) := by
    unfold Scan.removableTop
    rw [head, col]
    cases card : (model.cols i).head? with
    | none => simp [topTrim, card]
    | some c =>
      cases c with
      | flower => simp [topTrim, card]
      | dragon d => simp [topTrim, card]; split <;> simp_all
      | num suit rank =>
        have present : Card.num suit rank ∈ model.core.cards :=
          top_mem_cards (p := .col i) card
        simp only [card, Option.any_some, topTrim, home_refines (related.remaining suit) present]
        split <;> simp_all
  unfold Scan.keepHeight
  dsimp only
  rw [base, scanKeep_refines _ _ (related.inBounds i) _ _ (Nat.le_refl _)]
  simp only [Nat.lt_irrefl, ↓reduceIte]
  change keepList (fits b.support) (b.column i) none _ = _
  rw [col, h, keepList_trimCount related]

theorem keepHeight_bounds {b : Scan} {model : Barrier} (related : Represents b model)
    (ready : Dragon → Bool) (i : Col) :
    b.keepHeight ready i ≤ b.height i ∧
      (b.keepHeight ready i = 0 ↔ ((model.cols i).drop (trimCount model ready (model.cols i))).isEmpty = true) := by
  rw [keepHeight_refines related]
  refine ⟨Nat.sub_le .., ?_⟩
  rw [height_eq_length related, List.isEmpty_iff, ← List.length_eq_zero_iff, List.length_drop]

end Shenzhen.ZeroBuffer.Native
