import sys
import cv2
import copy
import heapq
import itertools

from collections import defaultdict, Counter

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from cv import const, utils
from storage.data_paths import DATA_ROOT


def can_stack(a, b):
    # a 放到 b 上

    if not a or not b:
        return False

    if a in ["bai", "fa", "zh"] or b in ["bai", "fa", "zh"]:
        return False

    # 你的格式：r1 g7
    suit_a, num_a = a[0], int(a[1])
    suit_b, num_b = b[0], int(b[1])

    return (num_a + 1 == num_b) and (suit_a != suit_b)


def get_movable_block(col):
    block = [col[-1]]

    for i in range(len(col) - 2, -1, -1):
        if can_stack(col[i], block[0]):
            block.insert(0, col[i])
        else:
            break

    return block


def generate_moves(state):
    moves = []

    # col -> col
    for i in range(8):
        if not state["cols"][i]:
            continue

        block = get_movable_block(state["cols"][i])

        for j in range(8):
            if i == j:
                continue

            if not state["cols"][j]:
                # 可以移动到空列
                new_state = copy.deepcopy(state)
                new_state["cols"][j].extend(block)
                new_state["cols"][i] = new_state["cols"][i][:-len(block)]
                moves.append(new_state)

            else:
                if can_stack(block[0], state["cols"][j][-1]):
                    new_state = copy.deepcopy(state)
                    new_state["cols"][j].extend(block)
                    new_state["cols"][i] = new_state["cols"][i][:-len(block)]
                    moves.append(new_state)

    # col -> free
    for i in range(8):
        if not state["cols"][i]:
            continue

        if None in state["free"]:
            idx = state["free"].index(None)

            new_state = copy.deepcopy(state)
            new_state["free"][idx] = new_state["cols"][i].pop()
            moves.append(new_state)

    # free -> col
    for i in range(3):
        if state["free"][i] is None or state["free"][i] == "USED":
            continue

        for j in range(8):
            if not state["cols"][j]:
                new_state = copy.deepcopy(state)
                new_state["cols"][j].append(new_state["free"][i])
                new_state["free"][i] = None
                moves.append(new_state)
            else:
                if can_stack(state["free"][i], state["cols"][j][-1]):
                    new_state = copy.deepcopy(state)
                    new_state["cols"][j].append(new_state["free"][i])
                    new_state["free"][i] = None
                    moves.append(new_state)

    return moves


def auto_reduce(state):
    while True:
        changed = False

        # =========================
        # 1️⃣ 收集“可见牌”（关键！）
        # =========================
        visible = []

        # 每列最底
        for col in state["cols"]:
            if col:
                visible.append(col[-1])

        # free cell
        for f in state["free"]:
            if f and f != "USED":
                visible.append(f)

        # =========================
        # 2️⃣ 数字牌自动消除
        # =========================
        suits = defaultdict(list)

        for t in visible:
            if len(t) >= 2 and t[1].isdigit():
                suit = t[0]
                num = int(t[1])
                suits[suit].append(num)

        remove_set = set()

        for suit, nums in suits.items():
            nums = sorted(set(nums))

            k = 0
            for i, n in enumerate(nums):
                if n == i + 1:
                    k += 1
                else:
                    break

            for i in range(1, k + 1):
                remove_set.add(f"{suit}{i}")

        if remove_set:
            changed = True

            # 只删除“顶层匹配”的
            for col in state["cols"]:
                if col and col[-1] in remove_set:
                    col.pop()

            for i in range(3):
                if state["free"][i] in remove_set:
                    state["free"][i] = None

        # =========================
        # 3️⃣ 字牌自动消除
        # =========================
        counter = Counter(visible)

        for h in ["bai", "fa", "zh"]:
            if counter[h] >= 4:
                # 必须有空free
                if None not in state["free"]:
                    continue

                changed = True

                need = 4

                # 从列顶删除
                for col in state["cols"]:
                    if col and col[-1] == h and need > 0:
                        col.pop()
                        need -= 1

                # 从free删除
                for i in range(3):
                    if state["free"][i] == h and need > 0:
                        state["free"][i] = None
                        need -= 1

                # 占一个free
                idx = state["free"].index(None)
                state["free"][idx] = "USED"

        # =========================
        # 结束条件（防死循环）
        # =========================
        if not changed:
            return state


def serialize(state):
    return str(state)


def is_goal(state):
    return all(len(col) == 0 for col in state["cols"])


def heuristic(state):
    score = 0

    # 1️⃣ 剩余牌数量（越少越好）
    for col in state["cols"]:
        score += len(col)

    # 2️⃣ 字牌未成组惩罚
    visible = []

    for col in state["cols"]:
        if col:
            visible.append(col[-1])

    for f in state["free"]:
        if f and f != "USED":
            visible.append(f)

    from collections import Counter
    c = Counter(visible)

    for h in ["bai", "fa", "zh"]:
        if c[h] > 0:
            score += (4 - c[h]) * 2  # 越接近4越好

    # free cell占用惩罚
    score += sum(1 for x in state["free"] if x is not None) * 3

    return score


def astar(initial_state):
    pq = []
    visited = set()

    counter = itertools.count()  # ⭐ 关键！

    h0 = heuristic(initial_state)

    heapq.heappush(pq, (
        h0,  # f
        0,  # g
        next(counter),  # ⭐ 防比较冲突
        initial_state,
        []
    ))

    while pq:
        f, g, _, state, path = heapq.heappop(pq)

        key = serialize(state)
        if key in visited:
            continue
        visited.add(key)

        state = auto_reduce(state)

        if is_goal(state):
            return path

        for nxt in generate_moves(state):
            nxt = auto_reduce(nxt)

            new_g = g + 1
            new_h = heuristic(nxt)

            heapq.heappush(pq, (
                new_g + new_h,
                new_g,
                next(counter),  # ⭐ 这里也要加
                nxt,
                path + [nxt]
            ))

    return None


def save_input(results, path="input.txt"):
    rows = len(results)
    cols = len(results[0])

    with open(path, "w") as f:
        f.write(f"{cols} {rows}\n")
        for r in range(rows):
            f.write(" ".join(results[r]) + "\n")


if __name__ == "__main__":
    utils.load_templates()
    img = cv2.imread(str(DATA_ROOT / "test-images/20260413-231632-qq.png"))
    img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

    results = []

    for r in range(const.rows):
        row_result = []
        for c in range(const.cols):
            x = const.start_x + c * (const.size + const.gap_x)
            y = const.start_y + r * (const.size + const.gap_y)
            tile = img_gray[y:y + const.size, x:x + const.size]
            name = utils.match_tile(tile)
            row_result.append(name)
        results.append(row_result)

    print("\n识别结果：\n")
    for row in results:
        print("\t".join(row))

    status, discr = utils.check_valid(results)
    print(discr)

    save_input(results)

    if not const.RUN_PY_SOLVER:
        sys.exit(0)


    # =========================
    # 转换为 state
    # =========================
    def convert(results):
        cols = [[] for _ in range(8)]

        for c in range(8):
            for r in range(5):
                tile = results[r][c]

                if tile in (const.EMPTY, "---"):
                    continue
                if tile == "hua":
                    continue  # 花牌忽略

                cols[c].append(tile)

        return {
            "cols": cols,
            "free": [None, None, None]
        }


    state = convert(results)

    print("初始状态：")
    print(state)

    # =========================
    # 自动流转到稳定态
    # =========================
    state = auto_reduce(state)

    print("\n自动整理后：")
    print(state)

    # =========================
    # 开始搜索
    # =========================
    print("\n开始搜索...")

    path = astar(state)

    if path:
        print(f"\n找到解！步数: {len(path)}")

        for i, s in enumerate(path):
            print(f"\nStep {i + 1}:")
            print(s)
    else:
        print("\n未找到解（可能深度不够）")
