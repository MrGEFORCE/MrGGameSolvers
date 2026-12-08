import Shenzhen.LowerBound

namespace Shenzhen

def Action.rename (c : Permutation Col) (f : Permutation Slot) : Action → Action
  | .collect d slot => .collect d (f.forward slot)
  | .toHomeCol src => .toHomeCol (c.forward src)
  | .toHomeFree src => .toHomeFree (f.forward src)
  | .colToCol src dst n => .colToCol (c.forward src) (c.forward dst) n
  | .colToFree src dst => .colToFree (c.forward src) (f.forward dst)
  | .freeToCol src dst => .freeToCol (f.forward src) (c.forward dst)

private theorem places_rename_perm (c : Permutation Col) (f : Permutation Slot) :
    List.Perm (places.map (Place.rename c f)) places := by
  have no_duplicates : places.Nodup := by decide
  apply (List.perm_ext_iff_of_nodup _ no_duplicates).mpr
  · intro p
    constructor
    · intro _
      exact mem_places p
    · intro _
      obtain ⟨q, eq⟩ := exists_renamed c f p
      exact List.mem_map.mpr ⟨q, mem_places q, eq⟩
  · rw [List.Nodup, List.pairwise_map]
    apply no_duplicates.imp
    intro a b different
    cases a <;> cases b <;> simp_all [Place.rename, Permutation.forward_eq_iff]

@[simp] theorem top_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (p : Place) :
    (s.reindex c f).top p = s.top (p.rename c f) :=
  congrArg List.head? (at_reindex s c f p)

theorem exposedCount_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (card : Card) :
    exposedCount (s.reindex c f) card = exposedCount s card := by
  unfold exposedCount
  rw [← (places_rename_perm c f).countP_eq (fun p => s.top p == some card)]
  simp [List.countP_map, Function.comp_def]

theorem collectDragons_reindex (s : State) (c : Permutation Col) (f : Permutation Slot)
    (d : Dragon) (slot : Slot) :
    collectDragons (s.reindex c f) d slot = (collectDragons s d (f.forward slot)).reindex c f := by
  simp [collectDragons, Permutation.forward_eq_iff, State.reindex] <;> rfl

theorem setCol_reindex (s : State) (c : Permutation Col) (f : Permutation Slot)
    (i : Col) (cards : List Card) :
    (s.reindex c f).setCol i cards = (s.setCol (c.forward i) cards).reindex c f := by
  simp [State.setCol, State.reindex, Permutation.forward_eq_iff] <;> rfl

theorem setFree_reindex (s : State) (c : Permutation Col) (f : Permutation Slot)
    (j : Slot) (cell : FreeCell) :
    (s.reindex c f).setFree j cell = (s.setFree (f.forward j) cell).reindex c f := by
  simp [State.setFree, State.reindex, Permutation.forward_eq_iff] <;> rfl

theorem applyHome_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (p : Place) :
    applyHome (s.reindex c f) p =
      (applyHome s (p.rename c f)).map (fun t => t.reindex c f) := by
  unfold applyHome
  rw [top_reindex]
  cases h : s.top (p.rename c f) with
  | none => rfl
  | some card =>
    cases card with
    | num suit rank =>
      simp only [lowest_reindex, reindex_live]
      split <;> simp [pop_reindex, *]
    | dragon d => rfl
    | flower => rfl

/-- Renaming columns and free cells preserves every successful move, with its full cost. -/
theorem applyAction_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (a : Action) :
    applyAction (s.reindex c f) a =
      (applyAction s (a.rename c f)).map (fun t => t.reindex c f) := by
  cases a with
  | collect d slot =>
    simp only [applyAction, Action.rename, exposedCount_reindex]
    have slot_eq : collectionSlot (s.reindex c f) d slot = collectionSlot s d (f.forward slot) := rfl
    rw [slot_eq]
    split <;> simp [collectDragons_reindex]
  | toHomeCol src => exact applyHome_reindex s c f (.col src)
  | toHomeFree src => exact applyHome_reindex s c f (.free src)
  | colToCol src dst n =>
    simp only [applyAction, Action.rename]
    change (do
      let bottom ← ((s.cols (c.forward src)).take n).getLast?
      if src != dst && ((s.cols (c.forward src)).take n).length == n &&
          isRun ((s.cols (c.forward src)).take n) && accepts bottom (s.cols (c.forward dst))
      then some (((s.reindex c f).setCol src ((s.cols (c.forward src)).drop n)).setCol dst
        ((s.cols (c.forward src)).take n ++ s.cols (c.forward dst)))
      else none) = _
    cases ((s.cols (c.forward src)).take n).getLast? <;>
      simp [bne_iff_ne, Permutation.forward_eq_iff, setCol_reindex]
  | colToFree src dst =>
    simp only [applyAction, Action.rename, top_reindex, Place.rename]
    cases s.top (.col (c.forward src)) <;>
      simp [pop_reindex, setFree_reindex, Place.rename]
  | freeToCol src dst =>
    simp only [applyAction, Action.rename, top_reindex, Place.rename]
    cases s.top (.free (f.forward src)) <;>
      simp [pop_reindex, setCol_reindex, Place.rename]

theorem step_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) (a : Action) :
    step (s.reindex c f) a = (step s (a.rename c f)).map (fun t => t.reindex c f) := by
  simp only [step, applyAction_reindex, Option.map_map]
  congr 1
  funext t
  exact autoReduce_reindex t c f

def Permutation.inverse {α : Type} (p : Permutation α) : Permutation α :=
  ⟨p.backward, p.forward, p.forward_backward, p.backward_forward⟩

@[simp] theorem rename_inverse {c : Permutation Col} {f : Permutation Slot} (a : Action) :
    (a.rename c.inverse f.inverse).rename c f = a := by
  cases a <;> simp [Action.rename, Permutation.inverse, Permutation.forward_backward]

@[simp] theorem reindex_inverse (s : State) (c : Permutation Col) (f : Permutation Slot) :
    (s.reindex c f).reindex c.inverse f.inverse = s := by
  cases s
  simp [State.reindex, Permutation.inverse, Permutation.forward_backward]

theorem goal_reindex (s : State) (c : Permutation Col) (f : Permutation Slot) :
    isGoal (s.reindex c f) ↔ isGoal s := by
  unfold isGoal
  simp only [List.eq_nil_iff_forall_not_mem, mem_reindex_cards]
theorem winsIn_reindex {s : State} {n : Nat} (path : WinsIn s n) (c : Permutation Col)
    (f : Permutation Slot) : WinsIn (s.reindex c f) n := by
  induction path with
  | done goal => exact .done ((goal_reindex _ c f).mpr goal)
  | @move s t a n edge _ ih =>
    apply WinsIn.move (a := a.rename c.inverse f.inverse) _ ih
    simp [step_reindex, edge]

theorem winsIn_reindex_iff (s : State) (n : Nat) (c : Permutation Col) (f : Permutation Slot) :
    WinsIn (s.reindex c f) n ↔ WinsIn s n :=
  ⟨fun path => by simpa using winsIn_reindex path c.inverse f.inverse,
    fun path => winsIn_reindex path c f⟩

private theorem swapIndex_preserves {α β : Type} [DecidableEq α] (f : α → β) (i j : α)
    (equal : f i = f j) (k : α) : f (swapIndex i j k) = f k := by
  by_cases from_i : k = i
  · subst k
    simpa [swapIndex] using equal.symm
  · by_cases from_j : k = j
    · subst k
      simpa [swapIndex, from_i] using equal
    · simp [swapIndex, from_i, from_j]

theorem reindex_equal_columns (s : State) (i j : Col) (equal : s.cols i = s.cols j) :
    s.reindex (Permutation.swap i j) (Permutation.identity Slot) = s := by
  cases s
  simp only [State.reindex, Permutation.swap, Permutation.identity, State.mk.injEq, id_eq,
    and_self, and_true]
  funext k
  exact swapIndex_preserves _ i j equal k

theorem reindex_equal_slots (s : State) (i j : Slot) (equal : s.free i = s.free j) :
    s.reindex (Permutation.identity Col) (Permutation.swap i j) = s := by
  cases s
  simp only [State.reindex, Permutation.swap, Permutation.identity, State.mk.injEq, id_eq,
    and_true, true_and]
  funext k
  exact swapIndex_preserves _ i j equal k

theorem step_equivalent_column_targets (s : State) (src i j : Col) (k : Nat)
    (equal : s.cols i = s.cols j) (src_ne_i : src ≠ i) (src_ne_j : src ≠ j) :
    step s (.colToCol src i k) = (step s (.colToCol src j k)).map
      (fun next => next.reindex (Permutation.swap i j) (Permutation.identity Slot)) := by
  have relabel := step_reindex s (Permutation.swap i j) (Permutation.identity Slot) (.colToCol src i k)
  rw [reindex_equal_columns s i j equal] at relabel
  simpa [Action.rename, Permutation.swap, swapIndex, src_ne_i, src_ne_j] using relabel

theorem step_equivalent_free_to_column_targets (s : State) (src : Slot) (i j : Col)
    (equal : s.cols i = s.cols j) :
    step s (.freeToCol src i) = (step s (.freeToCol src j)).map
      (fun next => next.reindex (Permutation.swap i j) (Permutation.identity Slot)) := by
  have relabel := step_reindex s (Permutation.swap i j) (Permutation.identity Slot) (.freeToCol src i)
  rw [reindex_equal_columns s i j equal] at relabel
  simpa [Action.rename, Permutation.swap, swapIndex, Permutation.identity] using relabel

theorem step_equivalent_free_targets (s : State) (src : Col) (i j : Slot)
    (equal : s.free i = s.free j) :
    step s (.colToFree src i) = (step s (.colToFree src j)).map
      (fun next => next.reindex (Permutation.identity Col) (Permutation.swap i j)) := by
  have relabel := step_reindex s (Permutation.identity Col) (Permutation.swap i j) (.colToFree src i)
  rw [reindex_equal_slots s i j equal] at relabel
  simpa [Action.rename, Permutation.swap, swapIndex, Permutation.identity] using relabel

theorem step_equivalent_free_sources (s : State) (i j : Slot) (dst : Col)
    (equal : s.free i = s.free j) :
    step s (.freeToCol i dst) = (step s (.freeToCol j dst)).map
      (fun next => next.reindex (Permutation.identity Col) (Permutation.swap i j)) := by
  have relabel := step_reindex s (Permutation.identity Col) (Permutation.swap i j) (.freeToCol i dst)
  rw [reindex_equal_slots s i j equal] at relabel
  simpa [Action.rename, Permutation.swap, swapIndex, Permutation.identity] using relabel

theorem reindex_move_whole_column (s : State) (src dst : Col) (different : src ≠ dst)
    (empty : s.cols dst = []) :
    (s.setCol src []).setCol dst (s.cols src) =
      s.reindex (Permutation.swap src dst) (Permutation.identity Slot) := by
  simp only [State.setCol, State.reindex, State.mk.injEq, Permutation.swap, Permutation.identity,
    id_eq, and_self, and_true]
  funext i
  by_cases from_src : i = src
  · subst i
    simp [swapIndex, different, empty]
  · by_cases at_dst : i = dst
    · subst i
      simp [swapIndex, from_src]
    · simp [swapIndex, from_src, at_dst]

/-- The successful whole-column move has exactly the normalized state of a column swap. -/
theorem step_whole_column_to_empty {s next : State} (src dst : Col) (different : src ≠ dst)
    (empty : s.cols dst = []) (success : step s (.colToCol src dst (s.cols src).length) = some next) :
    next = (autoReduce s).reindex (Permutation.swap src dst) (Permutation.identity Slot) := by
  unfold step applyAction at success
  cases bottom : (s.cols src).getLast? with
  | none => simp [bottom] at success
  | some card =>
    by_cases run : isRun (s.cols src) = true
    · simp [different, empty, bottom, run, accepts] at success
      rw [← success, reindex_move_whole_column s src dst different empty, autoReduce_reindex]
    · simp [empty, bottom, run, accepts] at success

section RingCertificateTransport

theorem ring_collect {s : State} {ring : ClosedRing} (present : ring.present s)
    (limit : DragonLimit s) (d : Dragon) (slot : Slot)
    (exposed : exposedCount s (.dragon d) = 4) (legal : collectionSlot s d slot = true) :
    ring.present (collectDragons s d slot) := by
  intro e he
  obtain ⟨above, below, h⟩ := present e he
  have changed := collected_at s d slot legal (.col e.column)
  change (collectDragons s d slot).cols e.column = _ at changed
  by_cases top : s.top (.col e.column) = some (.dragon d)
  · rw [ite_eq_left top] at changed
    cases above with
    | cons a rest => exact ⟨rest, below, by rw [changed]; change (s.cols e.column).tail = _; rw [h]; rfl⟩
    | nil =>
      have head : e.upper = .dragon d := by simpa [State.top, State.at, h] using top
      obtain ⟨f, hf, blocks⟩ := ring.closed e he
      have lower : f.lower = .dragon d := by
        rw [head] at blocks
        cases type : f.lower <;> simp_all [Cover.blocksReady] <;> (first | rfl | congr 1; omega)
      have buried := cover_lower_buried (present f hf)
      rw [lower] at buried
      have positive := List.count_pos_iff.mpr buried
      have zero := buried_zero s d (limit d) exposed (.col f.column)
      omega
  · rw [ite_eq_right top] at changed
    exact ⟨above, below, changed.trans h⟩

def RingPack (s : State) (rings : List ClosedRing) : Prop :=
  (∀ ring ∈ rings, ring.present s) ∧
    rings.Pairwise (fun a b => ∀ i, a.uses i → ¬ b.uses i)

def avoidsSource (p : Place) (ring : ClosedRing) : Bool :=
  match p with
  | .free _ => true
  | .col i => !ring.covers.any (fun e => e.column == i)

theorem avoidsSource_col (i : Col) (ring : ClosedRing) :
    avoidsSource (.col i) ring = true ↔ ¬ ring.uses i := by
  simp [avoidsSource, ClosedRing.uses, ← Bool.not_eq_true]

private theorem retained_avoids {ring : ClosedRing} {p : Place} (safe : avoidsSource p ring = true)
    {e : Cover} (mem : e ∈ ring.covers) : Place.col e.column ≠ p := by
  intro eq
  subst p
  exact (avoidsSource_col e.column ring).mp safe ⟨e, mem, rfl⟩

private theorem filtered_length (rings : List ClosedRing) (p : Place)
    (disjoint : rings.Pairwise (fun a b => ∀ i, a.uses i → ¬ b.uses i)) :
    rings.length ≤ (rings.filter (avoidsSource p)).length + 1 := by
  cases p with
  | free j =>
    rw [show rings.filter (avoidsSource (.free j)) = rings from List.filter_eq_self.mpr (by
      intro a _
      rfl)]
    omega
  | col i =>
    induction rings with
    | nil => simp
    | cons head rest ih =>
      have separated := List.pairwise_cons.mp disjoint
      by_cases keep : avoidsSource (.col i) head = true
      · simp only [List.filter_cons_of_pos keep, List.length_cons]
        have len := ih separated.2
        omega
      · have used : head.uses i := by
          exact Classical.byContradiction (fun hn => keep ((avoidsSource_col i head).mpr hn))
        have all_other : rest.filter (avoidsSource (.col i)) = rest := by
          apply List.filter_eq_self.mpr
          intro r hr
          exact (avoidsSource_col i r).mpr (separated.1 r hr i used)
        rw [List.filter_cons_of_neg keep, all_other]
        exact Nat.le_refl _

private theorem retained_pop {s : State} {ring : ClosedRing} {p : Place}
    (present : ring.present s) (safe : avoidsSource p ring = true) : ring.present (s.pop p) := by
  intro e he
  obtain ⟨a,b,shape⟩ := present e he
  have eq : (s.pop p).cols e.column = s.cols e.column :=
    pop_at_other s p (.col e.column) (retained_avoids safe he)
  exact ⟨a,b,eq.trans shape⟩

private theorem retained_transfer {s t : State} {ring : ClosedRing} {src dst : Place}
    (present : ring.present s) (safe : avoidsSource src ring = true) (moving : List Card)
    (arrive : t.at dst = moving ++ s.at dst)
    (other : ∀ p, p ≠ src → p ≠ dst → t.at p = s.at p) : ring.present t := by
  intro e he
  obtain ⟨above, below, shape⟩ := present e he
  by_cases into : Place.col e.column = dst
  · have eq : t.cols e.column = moving ++ s.cols e.column := by
      simpa only [← into, State.at] using arrive
    exact ⟨moving ++ above, below, by rw [eq, shape, List.append_assoc]⟩
  · have eq : t.cols e.column = s.cols e.column :=
      other (.col e.column) (retained_avoids safe he) into
    exact ⟨above, below, eq.trans shape⟩

private theorem pack_filter {s t : State} {rings : List ClosedRing} {p : Place}
    (pack : RingPack s rings)
    (kept : ∀ ring, ring.present s → avoidsSource p ring = true → ring.present t) :
    RingPack t (rings.filter (avoidsSource p)) := by
  refine ⟨?_, pack.2.sublist List.filter_sublist⟩
  intro ring h
  obtain ⟨mem, safe⟩ := List.mem_filter.mp h
  exact kept ring (pack.1 ring mem) safe

private theorem groups_of_numeric_pop {s : State} {p : Place} {suit : Suit} {rank : Rank}
    (top : s.top p = some (.num suit rank)) : dragonGroups (s.pop p) = dragonGroups s := by
  unfold dragonGroups
  apply List.countP_congr
  intro d _
  simp only [List.contains_iff_mem]
  have other : s.top p ≠ some (.dragon d) := by simp [top]
  exact ⟨fun h => (pop_cards_sublist s p).subset h, mem_pop_of_other_card s p _ other⟩

def reservedColumn (rings : List ClosedRing) (i : Col) : Bool :=
  rings.any (fun ring => !avoidsSource (.col i) ring)

def outsideRunBound (s : State) (rings : List ClosedRing) : Nat :=
  sumAt (List.finRange 8) (fun i => if reservedColumn rings i then 0 else colBound s i)

private theorem reserved_after_filter {rings : List ClosedRing} {p : Place} {i : Col}
    (used : reservedColumn (rings.filter (avoidsSource p)) i = true) :
    reservedColumn rings i = true := by
  obtain ⟨ring, hr, hit⟩ := List.any_eq_true.mp used
  exact List.any_eq_true.mpr ⟨ring, (List.mem_filter.mp hr).1, hit⟩

private theorem outside_filter_charge {s t : State} {rings : List ClosedRing} {p : Place}
    (pairwise : rings.Pairwise (fun a b => ∀ i, a.uses i → ¬ b.uses i))
    (elsewhere : ∀ i, Place.col i ≠ p → colBound s i ≤ colBound t i)
    (at_source : ∀ i, Place.col i = p → colBound s i ≤ colBound t i + 1) :
    outsideRunBound s rings + rings.length ≤
      outsideRunBound t (rings.filter (avoidsSource p)) + (rings.filter (avoidsSource p)).length + 1 := by
  have elsewhere_bound : ∀ i, Place.col i ≠ p →
      (if reservedColumn rings i then 0 else colBound s i) ≤
        (if reservedColumn (rings.filter (avoidsSource p)) i then 0 else colBound t i) := by
    intro i other
    cases pre : reservedColumn rings i
    · have post : reservedColumn (rings.filter (avoidsSource p)) i = false := by
        apply Bool.eq_false_iff.mpr
        intro used
        exact Bool.false_ne_true (pre.symm.trans (reserved_after_filter used))
      simpa [pre, post] using elsewhere i other
    · simp
  cases p with
  | free j =>
    have le := sumAt_mono (xs := List.finRange 8) (fun i _ => elsewhere_bound i (by simp))
    have loss := filtered_length rings (.free j) pairwise
    unfold outsideRunBound
    omega
  | col src =>
    by_cases used : reservedColumn rings src = true
    · have le : outsideRunBound s rings ≤ outsideRunBound t (rings.filter (avoidsSource (.col src))) := by
        apply sumAt_mono
        intro i _
        by_cases eq : i = src
        · subst i
          simp [used]
        · exact elsewhere_bound i (by simpa using eq)
      have loss := filtered_length rings (.col src) pairwise
      unfold outsideRunBound at le ⊢
      omega
    · have keep_all : rings.filter (avoidsSource (.col src)) = rings := by
        apply List.filter_eq_self.mpr
        intro ring mem
        by_cases keep : avoidsSource (.col src) ring = true
        · exact keep
        · exfalso
          apply used
          exact List.any_eq_true.mpr ⟨ring, mem, by simpa using keep⟩
      rw [keep_all]
      have one : outsideRunBound s rings ≤ outsideRunBound t rings + 1 := by
        unfold outsideRunBound
        apply sumAt_le_one (List.nodup_finRange 8) (List.mem_finRange src)
        · simpa [used] using at_source src rfl
        · intro j ne
          have le := elsewhere_bound j (by simpa using ne)
          rwa [keep_all] at le
      omega

private theorem pop_col_other (s : State) (p : Place) (i : Col) (different : Place.col i ≠ p) :
    colBound s i = colBound (s.pop p) i := by
  have eq : (s.pop p).cols i = s.cols i := pop_at_other s p (.col i) different
  simp [colBound, eq]

private theorem pop_col_loss (s : State) (i : Col) (card : Card)
    (top : s.top (.col i) = some card) : colBound s i ≤ colBound (s.pop (.col i)) i + 1 := by
  have tail : (s.pop (.col i)).cols i = (s.cols i).tail := pop_at_same s (.col i)
  have shape : s.cols i = card :: (s.cols i).tail := top_tail top
  have loss := forcedRuns_remove_run (if s.live then 2 else 0) [card] (s.cols i).tail rfl
  change (forcedRuns _ (card :: (s.cols i).tail)).2 ≤ _ at loss
  rw [← shape] at loss
  simpa [colBound, tail] using loss

private theorem collect_col_keeps (s : State) (d : Dragon) (slot : Slot)
    (limit : DragonLimit s) (exposed : exposedCount s (.dragon d) = 4)
    (legal : collectionSlot s d slot = true) (i : Col) :
    colBound (collectDragons s d slot) i = colBound s i := by
  have changed := collected_at s d slot legal (.col i)
  change (collectDragons s d slot).cols i = _ at changed
  unfold colBound
  rw [changed]
  by_cases top : s.top (.col i) = some (.dragon d)
  · rw [ite_eq_left top]
    have shape : s.cols i = Card.dragon d :: (s.cols i).tail := top_tail top
    have no_dragon : marked (if s.live then 2 else 0) (.dragon d) (s.cols i).tail = false := by
      have zero := buried_zero s d (limit d) exposed (.col i)
      unfold marked
      apply Bool.eq_false_iff.mpr
      intro yes
      have pos := List.count_pos_iff.mpr (List.contains_iff_mem.mp yes)
      exact Nat.ne_of_gt pos zero
    have kept := forcedRuns_unmarked_top _ _ _ no_dragon
    rw [← shape] at kept
    exact kept.symm
  · rw [ite_eq_right top]
    rfl

private theorem transfer_col_other {s t : State} {src dst : Place} (live : t.live = s.live)
    (moving : List Card) (arrive : t.at dst = moving ++ s.at dst)
    (other : ∀ p, p ≠ src → p ≠ dst → t.at p = s.at p)
    (i : Col) (different : Place.col i ≠ src) : colBound s i ≤ colBound t i := by
  unfold colBound
  rw [live]
  by_cases hit : Place.col i = dst
  · have eq : t.cols i = moving ++ s.cols i := by simpa only [← hit, State.at] using arrive
    rw [eq]
    exact forcedRuns_append_mono _ _ _
  · have eq : t.cols i = s.cols i := other (.col i) different hit
    rw [eq]
    exact Nat.le_refl _

private theorem raw_keeps_pack_or_pays {s raw : State} {action : Action} {rings : List ClosedRing}
    (limit : DragonLimit s) (pack : RingPack s rings) (edge : applyAction s action = some raw) :
    ∃ left : List ClosedRing, left.Sublist rings ∧ RingPack raw left ∧
      dragonGroups s + outsideRunBound s rings + rings.length ≤
        dragonGroups raw + outsideRunBound raw left + left.length + 1 := by
  cases applyAction_effect edge with
  | home p suit rank top =>
    refine ⟨_, List.filter_sublist, pack_filter pack (fun _ held safe => retained_pop held safe), ?_⟩
    rw [groups_of_numeric_pop top]
    have paid := outside_filter_charge (s := s) (t := s.pop p) (p := p) pack.2
      (fun i ne => Nat.le_of_eq (pop_col_other s p i ne)) (by
        intro i eq
        subst p
        exact pop_col_loss s i (.num suit rank) top)
    omega
  | collect d slot exposed legal =>
    refine ⟨rings, List.Sublist.refl _,
      ⟨fun ring mem => ring_collect (pack.1 ring mem) limit d slot exposed legal, pack.2⟩, ?_⟩
    have paid := collect_drops_one_dragon_group _ d slot (limit d) exposed legal
    simp only [outsideRunBound, collect_col_keeps _ d slot limit exposed legal]
    omega
  | transfer live src dst different moving remain run splitSrc leave arrive other =>
    refine ⟨_, List.filter_sublist,
      pack_filter pack (fun _ held safe => retained_transfer held safe moving arrive other), ?_⟩
    have groups := groups_eq_of_count_eq (fun d =>
      count_conserved_by_transfer different moving remain splitSrc leave arrive other (.dragon d))
    rw [groups]
    have paid := outside_filter_charge (p := src) pack.2
      (transfer_col_other live moving arrive other) (by
        intro i eq
        subst src
        unfold colBound
        rw [live]
        change s.cols i = moving ++ remain at splitSrc
        change raw.cols i = remain at leave
        rw [splitSrc, leave]
        exact forcedRuns_remove_run _ _ _ run)
    omega

private theorem auto_keeps_groups {s t : State} (path : AutoSteps s t) : dragonGroups t = dragonGroups s := by
  induction path with
  | refl => rfl
  | step edge _ ih =>
    rw [ih]
    cases edge with
    | pop p ready => exact auto_pop_keeps_dragon_groups _ p ready

private theorem auto_keeps_columns {s t : State} (path : AutoSteps s t) (i : Col) :
    colBound t i = colBound s i := by
  induction path with
  | refl => rfl
  | step edge _ ih =>
    rw [ih]
    cases edge with
    | pop p ready => exact auto_pop_keeps_column_runs _ p ready i

theorem step_keeps_pack_or_pays {s t : State} {action : Action} {rings : List ClosedRing}
    (limit : DragonLimit s) (pack : RingPack s rings) (edge : step s action = some t) :
    ∃ left : List ClosedRing, left.Sublist rings ∧ RingPack t left ∧
      dragonGroups s + outsideRunBound s rings + rings.length ≤
        dragonGroups t + outsideRunBound t left + left.length + 1 := by
  cases h : applyAction s action with
  | none => simp [step, h] at edge
  | some raw =>
    have eq : autoReduce raw = t := by simpa [step, h] using edge
    have trace := (autoReduce_spec raw).1
    obtain ⟨left, sub, kept, paid⟩ := raw_keeps_pack_or_pays limit pack h
    rw [← eq, auto_keeps_groups trace]
    simp only [outsideRunBound, auto_keeps_columns trace]
    exact ⟨left, sub, ⟨fun ring mem => ring_autoSteps (kept.1 ring mem) trace, kept.2⟩, paid⟩

end RingCertificateTransport

end Shenzhen
