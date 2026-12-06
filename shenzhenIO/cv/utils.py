import cv2
import os
from collections import Counter, defaultdict

from . import const

templates = []


def load_templates(directory=const.template_dir):
    for filename in os.listdir(directory):
        path = os.path.join(directory, filename)
        img = cv2.imread(path)
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

        name = os.path.splitext(filename)[0]
        templates.append((name, gray))

    print(f"加载模板数量: {len(templates)}")


def match_tile(tile):
    best_name = "??"
    best_score = -1

    for name, tpl in templates:
        # 尺寸对齐（防止不一致）
        if tile.shape != tpl.shape:
            tpl_resized = cv2.resize(tpl, (tile.shape[1], tile.shape[0]))
        else:
            tpl_resized = tpl

        res = cv2.matchTemplate(tile, tpl_resized, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)

        if max_val > best_score:
            best_score = max_val
            best_name = name

    if best_score < const.threshold:
        return const.EMPTY
    return best_name


def check_valid(results):
    flat = [x for row in results for x in row if x not in (const.EMPTY, "---")]

    count = Counter(flat)

    suits = {
        "r": [],  # red
        "g": [],  # green
        "b": []  # black
    }

    honors = ["bai", "fa", "zh"]

    honor_count = {h: 0 for h in honors}

    for tile in flat:
        # 字牌
        if tile in honors:
            honor_count[tile] += 1
            continue

        # 花牌（忽略）
        if tile == "hua":
            continue

        # 数字牌
        try:
            num = int(tile[-1])
            suit = tile[0]
        except:
            return False, f"非法牌: {tile}"

        if suit not in suits:
            return False, f"非法花色: {tile}"

        suits[suit].append(num)

    # =========================
    # 4. 数字牌检查
    # =========================
    for suit, nums in suits.items():
        if not nums:
            continue

        # 去重检查（最多1次）
        if len(nums) != len(set(nums)):
            return False, f"{suit} 存在重复牌: {nums}"

        nums_sorted = sorted(nums)

        # 必须连续
        for i in range(len(nums_sorted)):
            if nums_sorted[i] != i + nums_sorted[0]:
                return False, f"{suit} 不连续: {nums_sorted}"

    # =========================
    # 5. 字牌检查
    # =========================
    for h, c in honor_count.items():
        if c > 4:
            return False, f"{h} 超过4张: {c}"

    # =========================
    # 6. 总牌数检查（可选）
    # =========================
    if len(flat) > 40:
        return False, "牌数量异常"

    return True, "合法"
