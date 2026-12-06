"""Hexologic 求解器：从游戏截图识别变量/约束，再交给 solver.py 求解。

识别的东西
    - 六边形格子（任意朝向的点顶/平顶六边形都按格心+格距处理）
    - 彩色描边格 -> 链接格：同一颜色描边的格子取值相同，合成一个变量
    - 灰色格 + 白点 -> 固定格：白点个数就是它的值，作为常数，不占变量
    - 白点外的纯灰格（灰色内芯 + 彩色描边）是链接格的重复格，不算固定格
    - 橙色符号格：= 、< 、> 及旋转后的 V/∧，比较所在直线两侧格段之和
      尖角指向的一侧为较小侧（"=" 是两侧相等）
    - 白底/棋盘横幅上的目标数字（OCR，支持多位数）
    - 数字挂在直线端点外侧，沿“数字->格心”的反方向逐格行走得到整条直线
    - 60-x 里还有“洞”（格子大小的装饰，内芯是彩色而不是灰/橙，中心大片纯白），
      不是格子，识别时会剔除

约束语义
    - 直线：线上所有格（变量 + 固定常数）之和 = 目标数字
    - 符号格：所在直线上，符号格两侧连续格段之和的比较
    - 生成后的约束用 solver 的 eq / ge 格式化，只把变量数 N 与 CONSTRAINTS 传给 solver

用法
    python hexologic.py 图.png
    python hexologic.py 图.png --json out.json --overlay solved.png
    python hexologic.py 图.png --annotate     # 识别标注图 -> <图目录>/out/<图名>_annotated.png
    python hexologic.py 图.png --no-solve
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys

import numpy as np
import cv2
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import solver as S  # noqa: E402  solver.py 保持原样，只调用它的公开接口

# 白色（格子缝隙/横幅底色）。用 V 区分：缝隙/底色 V≈255，而灰色格 V≈180~215、
# 彩色格 S 远大于 60；所以白 = V 很高且 S 不高。白点/符号笔画另用更严格的纯白阈值。
WHITE_S_MAX, WHITE_V_MIN = 60, 235
PURE_S_MAX, PURE_V_MIN = 25, 235

TEMPLATE_FILE = os.path.join(HERE, "digit_templates.npz")

# 数字模板库（32x32 字形灰度图 + 标签 ASCII）
_TEMPLATES = None


def _templates():
    global _TEMPLATES
    if _TEMPLATES is None:
        data = np.load(TEMPLATE_FILE)
        imgs = data["imgs"].reshape(len(data["imgs"]), -1).astype(np.float32)
        imgs -= imgs.mean(axis=1, keepdims=True)
        imgs /= np.linalg.norm(imgs, axis=1, keepdims=True) + 1e-9
        labels = data["labels"]
        _TEMPLATES = (imgs, labels)
    return _TEMPLATES


# ---------------------------------------------------------------------------
# 图像与掩码
# ---------------------------------------------------------------------------
def load_bgr(path: str) -> np.ndarray:
    """读图（PIL 负责中文路径），转成 cv2 的 BGR。"""
    with Image.open(path) as im:
        rgb = np.array(im.convert("RGB"))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def white_mask(bgr, s_max=WHITE_S_MAX, v_min=WHITE_V_MIN):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return ((hsv[:, :, 1] < s_max) & (hsv[:, :, 2] > v_min)).astype(np.uint8)


def pure_white_mask(bgr):
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return ((hsv[:, :, 1] < PURE_S_MAX) & (hsv[:, :, 2] > PURE_V_MIN)).astype(np.uint8)


def nonwhite_mask(bgr, s_max=WHITE_S_MAX, v_min=WHITE_V_MIN):
    """非白像素：格子本体（填充+彩色描边）都算，白色缝隙/描边/白点算白。

    每格都被白色缝隙包住，所以“不碰画面边界的非白连通域”就是一个格子；
    背景虽然也有颜色，但一定连着画面边界，会一起被丢掉。
    """
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    return (1 - (((hsv[:, :, 1] < s_max) & (hsv[:, :, 2] > v_min)).astype(np.uint8))).astype(np.uint8)


def _hsv(color_bgr):
    px = np.uint8([[color_bgr]])
    h, s, v = cv2.cvtColor(px, cv2.COLOR_BGR2HSV)[0, 0]
    return int(h), int(s), int(v)


def _hue_dist(a, b):
    d = abs(a - b) % 180
    return min(d, 180 - d)


# ---------------------------------------------------------------------------
# 1. 格子检测（含碎片合并）
# ---------------------------------------------------------------------------
def _cell_geometry(comps):
    """从“不碰边界的非白连通域”里估计单格面积与宽高。

    面积取最密集的一档（合并块、数字笔画、装饰都是离群值）；
    宽高只统计面积接近这一档的块，免得被合并块拉偏。
    """
    best_a, best_n = comps[0]["a"], -1
    for c in comps:
        cnt = sum(1 for d in comps if 0.85 * c["a"] <= d["a"] <= 1.18 * c["a"])
        if cnt > best_n:
            best_a, best_n = c["a"], cnt
    cell_a = float(best_a)
    near = [c for c in comps if 0.70 * cell_a <= c["a"] <= 1.35 * cell_a
            and 0.68 <= c["w"] / max(c["h"], 1) <= 1.06]
    mw = float(np.median([c["w"] for c in near]))
    mh = float(np.median([c["h"] for c in near]))
    return cell_a, mw, mh


def _hex_poly(cx, cy, mw, mh):
    """尖顶正六边形的 6 个顶点（宽 mw、高 mh）。"""
    R, W = mh / 2.0, mw / 2.0
    return np.array([[cx, cy - R], [cx + W, cy - R / 2], [cx + W, cy + R / 2],
                     [cx, cy + R], [cx - W, cy + R / 2], [cx - W, cy - R / 2]], np.float32)


def _hex_mask(cx, cy, mw, mh):
    pts = _hex_poly(cx, cy, mw, mh)
    x0, x1 = int(math.floor(pts[:, 0].min())), int(math.ceil(pts[:, 0].max())) + 1
    y0, y1 = int(math.floor(pts[:, 1].min())), int(math.ceil(pts[:, 1].max())) + 1
    m = np.zeros((y1 - y0, x1 - x0), np.uint8)
    cv2.fillPoly(m, [np.round(pts - [x0, y0]).astype(np.int32)], 1)
    return m, x0, y0, x1, y1


def _lattice_basis(axes):
    """从三条轴里取一对夹角 60° 的单位向量，作为点阵基底。

    u 取最接近水平、v 取其 60° 方向（且 y 分量为正），这样枚举范围不会退化。
    """
    axes = [np.asarray(a, float) / (np.linalg.norm(a) + 1e-9) for a in axes]
    if len(axes) < 2:
        raise RuntimeError("可用轴不足，无法建立点阵")
    u = max(axes, key=lambda a: abs(a[0]))
    if u[0] < 0:
        u = -u
    rest = [a for a in axes if abs(float(np.dot(a, u))) < 0.99] or axes
    v = max(rest, key=lambda a: float(np.dot(a, u)))
    if float(np.dot(u, v)) < 0:
        v = -v
    if v[1] < 0:
        v = -v
    return u, v


def _background_peaks(bgr, band=14, top=3, min_frac=0.05):
    """画面最外一圈的主导饱和色 = 关卡背景色（棋盘空洞里露出来的就是它）。"""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h, w = hsv.shape[:2]
    m = np.zeros((h, w), bool)
    m[:band] = m[-band:] = True
    m[:, :band] = m[:, -band:] = True
    px = hsv[m]
    px = px[px[:, 1] >= 60]
    if len(px) < 100:
        return []
    hist = np.bincount(px[:, 0].astype(np.int32), minlength=180).astype(float)
    hist = np.convolve(np.r_[hist[-3:], hist, hist[:3]], np.ones(9) / 9, mode="same")[3:-3]
    out = []
    for _ in range(top):
        k = int(np.argmax(hist))
        if hist[k] <= 0:
            break
        sel = np.abs(((px[:, 0] - k + 90) % 180) - 90) <= 8
        if sel.mean() >= min_frac:
            med = np.median(px[sel], axis=0)
            out.append(np.array([int(med[0]), int(med[1]), int(med[2])], float))
        for d in range(-16, 17):
            hist[(k + d) % 180] = 0
    return out


def _bg_like(color_hsv, peaks, dh=8, ds=45, dv=60):
    """颜色是否像画面背景。

    dv 给到 60（而不是 50）：背景是一整幅插画，亮度会随位置变化，画面最外一圈
    只取到偏暗的部分；hs1_2 中央空洞里露出的背景比边框亮一档（V 148 vs 92），
    卡 50 会漏判，于是空洞被当成格子。色相仍卡 8，饱和度 45，其它关卡不受影响。
    """
    col = np.asarray(color_hsv, float)
    for p in peaks:
        if _hue_dist(col[0], p[0]) <= dh and abs(col[1] - p[1]) <= ds and abs(col[2] - p[2]) <= dv:
            return True
    return False


def _background_components(bgr, lab, comps, cell_a):
    """找出“面积有好几格、颜色又和画面背景一致”的连通域（棋盘空洞）。"""
    peaks = _background_peaks(bgr)
    out = set()
    if not peaks:
        return out
    for c in comps:
        if c["a"] < 1.6 * cell_a:
            continue
        sub = lab[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]]
        px = bgr[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]][sub == c["i"]]
        if len(px) < 50:
            continue
        if _bg_like(_hsv(np.median(px, axis=0)), peaks):
            out.add(c["i"])
    return out


def _fit_pitch(seeds, u, v, pitch0, span=0.10, step=0.2):
    """精修格距：让尽量多的种子格心落在同一套整数格点上。

    格心用质心时会被数字横幅/描边吃掉一角而微微内缩，最近邻距离的中位数
    就会系统性偏小（h81 偏到 191.6，真值约 195），沿点阵走几格后偏差累计
    到十几像素，格子就会被漏检。真正的格距是让所有种子都贴近整数格点的那个。
    """
    M = np.column_stack([u, v])
    Mi = np.linalg.inv(M)
    p0 = np.array([seeds[0]["cx"], seeds[0]["cy"]], float)

    def score(p):
        s = np.array([Mi @ (np.array([c["cx"], c["cy"]], float) - p0) / p for c in seeds])
        f = s - np.round(s)
        med = np.median(f, axis=0)
        return float(np.abs(((f - med + 0.5) % 1.0) - 0.5).mean())

    best_p, best_s = pitch0, score(pitch0)
    for p in np.arange(pitch0 * (1 - span), pitch0 * (1 + span), step):
        s = score(p)
        if s < best_s:
            best_p, best_s = p, s
    return best_p


def detect_cells(bgr):
    """返回 cell 列表：{cx, cy, w, h, a, mask, solidity}

    两步：
    1) 非白连通域里“单独成块”的格子先给出点阵（格距、三轴、相位）；
    2) 沿点阵每个格位取一个六边形，若某个闭合连通域覆盖它 ≥72%，就算一格。
    这样即使相邻格子之间没有白色缝隙（整片黏成一块）也能逐格还原；
    背景连通域连着画面边界，本来就被排除了，所以彩色渐变背景不会被误检。
    """
    h, w = bgr.shape[:2]
    non = nonwhite_mask(bgr)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(non, 8)

    comps = []
    for i in range(1, n):
        x, y, cw, ch, a = (int(t) for t in stats[i])
        if x <= 2 or y <= 2 or x + cw >= w - 2 or y + ch >= h - 2:
            continue            # 连着画面边界 -> 背景
        if a < 0.0002 * w * h:
            continue            # 数字笔画等小碎片，后面单独捡
        # 格心用面积质心而不是 bbox 中心：数字横幅/描边会吃掉格子一角，
        # bbox 中心会偏好几像素，质心仍落在格子中心
        comps.append(dict(i=i, x=x, y=y, w=cw, h=ch, a=a,
                          cx=float(cent[i][0]), cy=float(cent[i][1])))

    if not comps:
        raise RuntimeError("没找到任何闭合的非白连通域，检查图片或白色阈值")
    comp_a = {c["i"]: c["a"] for c in comps}

    cell_a, mw, mh = _cell_geometry(comps)

    # 单独成块的格子：面积/尺寸都在格子量级 -> 一定是完整一格
    seeds = [c for c in comps if 0.42 * cell_a <= c["a"] <= 1.35 * cell_a
             and 0.85 * mw <= c["w"] <= 1.18 * mw and 0.85 * mh <= c["h"] <= 1.18 * mh]
    if len(seeds) < 3:
        raise RuntimeError("单独成块的格子太少，无法估计点阵")
    pitch, axes = geometry(seeds)
    u, v = _lattice_basis(axes)
    pitch = _fit_pitch(seeds, u, v, pitch)

    # 相位：把各格心投到 (u,v) 基里，取小数部分的中位数作为原点修正
    p0 = np.array([seeds[0]["cx"], seeds[0]["cy"]], float)
    M = np.column_stack([u, v])
    ds = []
    for c in seeds:
        s = np.linalg.inv(M) @ (np.array([c["cx"], c["cy"]], float) - p0) / pitch
        ds.append(s - np.round(s))
    origin = p0 + pitch * (M @ np.median(np.array(ds), axis=0))

    enclosed = {c["i"] for c in comps}
    # 棋盘中央被格子围住的空洞会露出关卡背景：这类连通域面积有好几格、颜色
    # 又和画面最外一圈的背景色一致，整块都不是格子（不能按单格切片）
    bg_cc = _background_components(bgr, lab, comps, cell_a)
    # 枚举范围只覆盖所有连通域所在的格位（整幅大图按对角线枚举会非常慢）
    sall = np.array([np.linalg.inv(M) @ (np.array([c["cx"], c["cy"]], float) - origin) / pitch
                     for c in comps])
    amin, amax = int(math.floor(sall[:, 0].min())) - 2, int(math.ceil(sall[:, 0].max())) + 2
    bmin, bmax = int(math.floor(sall[:, 1].min())) - 2, int(math.ceil(sall[:, 1].max())) + 2
    lim = 60
    cells = []
    for aa in range(max(-lim, amin), min(lim, amax) + 1):
        for bb in range(max(-lim, bmin), min(lim, bmax) + 1):
            p = origin + pitch * (aa * u + bb * v)
            cx, cy = float(p[0]), float(p[1])
            if not (mw / 2 < cx < w - mw / 2 and mh / 2 < cy < h - mh / 2):
                continue
            hm, x0, y0, x1, y1 = _hex_mask(cx, cy, mw, mh)
            x0c, x1c = max(0, x0), min(w, x1)
            y0c, y1c = max(0, y0), min(h, y1)
            hm = hm[y0c - y0:y1c - y0, x0c - x0:x1c - x0]
            x0, y0, x1, y1 = x0c, y0c, x1c, y1c
            inside = hm > 0
            total = int(inside.sum())
            sub = lab[y0:y1, x0:x1]
            best_id, best_cov = 0, 0.0
            for i in np.unique(sub[inside]):
                i = int(i)
                if i == 0 or i not in enclosed:
                    continue
                cov = float(((sub == i) & inside).sum()) / total
                if cov > best_cov:
                    best_id, best_cov = i, cov
            if best_id in bg_cc:
                continue            # 格位落在背景空洞上，不是格子
            # 数字横幅/描边会吃掉格子一角，让覆盖率掉到 0.7 以下；只要这个连通域
            # 面积仍是一格量级，就放宽到 0.62（合并块仍走 0.72）
            area_of_cc = comp_a[best_id] if best_id in comp_a else 0
            thr = 0.62 if 0.45 * cell_a <= area_of_cc <= 1.35 * cell_a else 0.72
            if best_cov < thr:
                continue            # 格位落在背景/装饰上，不是格子
            mask = ((sub == best_id) & inside).astype(np.uint8)
            cell = dict(mask=mask, x=x0, y=y0, w=x1 - x0, h=y1 - y0)
            cell["a"] = int(mask.sum())
            cell["cx"], cell["cy"] = cx, cy
            pts = np.column_stack(np.nonzero(mask)).astype(np.int32).reshape(-1, 1, 2)
            ha = cv2.contourArea(cv2.convexHull(pts)) if len(pts) >= 3 else 0.0
            cell["solidity"] = float(mask.sum() / ha) if ha > 0 else 0.0
            cells.append(cell)

    cells = _dedupe(cells, tol=0.30)
    cells.sort(key=lambda z: (round(z["cy"] / (mh * 0.50)), z["cx"]))
    for i, c in enumerate(cells):
        c["idx"] = i
    return cells, (mw, mh), cell_a


def _dedupe(cells, tol=0.45):
    """两个几乎同心的候选（碎片没并干净）只留面积大的那个。"""
    out = []
    for c in sorted(cells, key=lambda z: -z["a"]):
        if any(math.hypot(c["cx"] - o["cx"], c["cy"] - o["cy"]) < tol * min(c["w"], o["w"]) for o in out):
            continue
        out.append(c)
    return out


# ---------------------------------------------------------------------------
# 2. 格子特征分类
# ---------------------------------------------------------------------------
def _cell_patch(bgr, cell):
    """格子的像素块与掩码（按图像边界裁齐，避免 1px 越界）。"""
    m = cell["mask"]
    y0, x0 = max(0, cell["y"]), max(0, cell["x"])
    hh = min(m.shape[0], bgr.shape[0] - y0)
    ww = min(m.shape[1], bgr.shape[1] - x0)
    m = m[:hh, :ww]
    return bgr[y0:y0 + hh, x0:x0 + ww], m


def _rim_color(bgr, cell):
    """格子最外一圈（去掉白边后）的中位颜色。

    描边可能是“填色外面再套一圈”，也可能压在填色内侧，所以只要外圈里
    高饱和像素占到三成半以上（整圈描边才会这么大占比，局部花纹不会），
    就认定这些像素是描边色，避免取到内芯的浅色。
    """
    patch, m = _cell_patch(bgr, cell)
    if m.size == 0:
        return np.array([0, 0, 0], dtype=float)
    k = max(2, int(0.07 * min(m.shape)))
    er = cv2.erode(m, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * k + 1, 2 * k + 1)))
    band = (m - er) > 0
    px = patch[band]
    if len(px) == 0:
        px = patch[m > 0]
    hsv = cv2.cvtColor(px.reshape(-1, 1, 3), cv2.COLOR_BGR2HSV).reshape(-1, 3)
    vivid = hsv[:, 1] >= 150
    if vivid.sum() >= 0.35 * len(px):
        px = px[vivid]
    return np.median(px, axis=0)


def _core_patch(bgr, cell):
    cx, cy = int(round(cell["cx"])), int(round(cell["cy"]))
    r = max(3, int(0.30 * min(cell["w"], cell["h"])))
    x0, x1 = max(0, cx - r), min(bgr.shape[1], cx + r)
    y0, y1 = max(0, cy - r), min(bgr.shape[0], cy + r)
    return bgr[y0:y1, x0:x1], (cx, cy, r)


def _white_blobs(cell, pure, cell_a):
    """格子内部的纯白小块（白点/符号笔画）。"""
    cx, cy = int(round(cell["cx"])), int(round(cell["cy"]))
    r = int(0.42 * min(cell["w"], cell["h"]))
    y0, y1 = max(0, cy - r), min(pure.shape[0], cy + r + 1)
    x0, x1 = max(0, cx - r), min(pure.shape[1], cx + r + 1)
    sub = pure[y0:y1, x0:x1].copy()
    yy, xx = np.mgrid[y0:y1, x0:x1]
    sub[(xx - cx) ** 2 + (yy - cy) ** 2 > r * r] = 0
    n, lab, stats, cent = cv2.connectedComponentsWithStats(sub, 8)
    blobs = []
    for i in range(1, n):
        a = stats[i, 4]
        if a < 0.0025 * cell_a:
            continue
        bx, by, bw, bh = stats[i, 0], stats[i, 1], stats[i, 2], stats[i, 3]
        d = math.hypot(cent[i][0] - cx, cent[i][1] - cy)
        blobs.append(dict(area=int(a), w=int(bw), h=int(bh), d=d,
                          x=int(bx + x0), y=int(by + y0)))
    return blobs


def _core_clusters(bgr, cell):
    """格子内芯圆盘里高饱和像素的色相峰，返回 [{hsv, frac}, ...]（按占比降序）。

    双色格（上一种颜色、下一种颜色）在这里会出现两个占比接近的峰；
    普通格/链接格/实心格内芯只有一种颜色，只会有一个峰。
    """
    patch, (cx, cy, r) = _core_patch(bgr, cell)
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    yy, xx = np.mgrid[0:patch.shape[0], 0:patch.shape[1]]
    disc = ((xx - r) ** 2 + (yy - r) ** 2) <= (r - 1) ** 2
    sat = (hsv[:, :, 1] >= 100) & disc
    tot = int(sat.sum())
    if tot < 0.01 * cell.get("a", 1):
        return []                       # 内芯不饱和（如米色默认填充），无需细分
    hues = hsv[:, :, 0][sat].astype(np.int32)
    hist = np.bincount(hues, minlength=180).astype(float)
    sm = np.convolve(np.r_[hist[-3:], hist, hist[:3]], np.ones(7) / 7, mode="same")[3:-3]
    peaks = []
    for _ in range(3):
        k = int(np.argmax(sm))
        if sm[k] <= 0:
            break
        peaks.append(k)
        # 抑制窗口只收 ±8：橙(H≈12) 与黄(H≈23) 只差 11，±20 会把第二个峰一起抹平，
        # 双色格就退化成单色（h89 #4）
        for d in range(-8, 9):
            sm[(k + d) % 180] = 0
    if not peaks:
        return []
    # 按“最近峰”归属像素，而不是按峰 ±12 的固定窗口：两个相近峰的统计窗口会重叠，
    # 导致各峰 frac 之和大于 1，颜色占比失真
    dist = np.array([np.abs(((hues - k + 90) % 180) - 90) for k in peaks])
    lab = np.argmin(dist, axis=0)
    out = []
    for j, k in enumerate(peaks):
        sel = lab == j
        if not sel.sum():
            continue
        med = np.median(patch[sat][sel], axis=0)
        out.append(dict(hsv=_hsv(med), frac=float(sel.sum()) / tot))
    return sorted(out, key=lambda z: -z["frac"])


def _near(c1, c2, dh=8, ds=70, dv=90):
    return (_hue_dist(c1[0], c2[0]) <= dh and abs(c1[1] - c2[1]) <= ds
            and abs(c1[2] - c2[2]) <= dv)


def _grayish(hsv, s_max=45, v_min=135, v_max=230):
    """低饱和、中等亮度 = 灰色。"""
    return hsv[1] < s_max and v_min <= hsv[2] <= v_max


def _color_groups(colors, dh=8):
    """按色相把颜色聚成若干组，返回 (组代表色, 每项组号)。"""
    reps, ids = [], []
    for col in colors:
        gi = next((k for k, g in enumerate(reps) if _hue_dist(col[0], g[0]) <= dh), None)
        if gi is None:
            reps.append(col)
            gi = len(reps) - 1
        ids.append(gi)
    return reps, ids


def _group_of(color, reps, dh=12):
    """同一颜色组里最接近的一个；超出容差返回 None。"""
    if not reps:
        return None
    k = min(range(len(reps)), key=lambda i: _hue_dist(color[0], reps[i][0]))
    return k if _hue_dist(color[0], reps[k][0]) <= dh else None


def classify_cells(bgr, pure, cells, cell_a):
    """按 描边色 / 内芯色 / 白点 / 轮廓凹凸 判断每格类型。

    default  默认填充色（多数派）：每格一个独立变量
    solid    彩色描边 + 同色实心内芯：该颜色组的成员，每格一个独立变量
    dual     彩色描边 + 另一种彩色内芯：同时属于两种颜色，独立变量
    linked   彩色描边 + 默认色内芯：同一描边色共用同一个变量
    sum      彩色描边 + 灰色内芯：求和格，贡献 = 该颜色所有成员之和，自身无变量
    fixed    灰色描边 + 灰色内芯 + 白点：固定值 = 白点数，作为常数
    symbol   实心 + 大片白笔画：= / < 比较格
    hole     凹形或空心装饰，丢弃
    """
    for c in cells:
        patch, (cx, cy, _r) = _core_patch(bgr, c)
        c["core_hsv"] = _hsv(np.median(patch.reshape(-1, 3), axis=0))
        c["rim_hsv"] = _hsv(_rim_color(bgr, c))
        c["clusters"] = _core_clusters(bgr, c)
        c["blobs"] = _white_blobs(c, pure, cell_a)
        # 白点尺寸固定（约 0.03 格面积，圆且清晰）；太小的多半是数字横幅/
        # 描边留下的碎白片，不能当成“固定点”
        c["dots"] = len([b for b in c["blobs"] if 0.018 * cell_a <= b["area"] <= 0.05 * cell_a])
        c["big"] = [b for b in c["blobs"] if b["area"] >= 0.04 * cell_a]
        r = max(3, int(0.30 * min(c["w"], c["h"])))
        yy, xx = np.mgrid[-r:r + 1, -r:r + 1]
        disc = (xx * xx + yy * yy) <= (r - 1) ** 2
        wp = pure[cy - r:cy + r + 1, cx - r:cx + r + 1] * disc
        c["white_frac"] = float((wp[disc] > 0).mean()) if disc.sum() else 0.0

    # 默认填充色 = 数量最多的“描边≈内芯”实心色
    plain = [c for c in cells if c.get("solidity", 1.0) >= 0.72
             and _near(c["rim_hsv"], c["core_hsv"]) and c["core_hsv"][1] >= 20]
    if not plain:
        raise RuntimeError("找不到实心格，无法确定默认填充色")
    reps, ids = _color_groups([[float(x) for x in c["rim_hsv"]] for c in plain])
    best = max(range(len(reps)), key=lambda k: ids.count(k))
    default = [float(np.median([c["rim_hsv"][j] for c, k in zip(plain, ids) if k == best]))
               for j in range(3)]

    # 其余实心色 = 各个“颜色组”（求和格按描边色归到这些组）
    solid = [c for c, k in zip(plain, ids) if k != best]
    creps, _ = _color_groups([[float(x) for x in c["rim_hsv"]] for c in solid])

    for c in cells:
        rim, core = c["rim_hsv"], c["core_hsv"]
        # 内芯里两片面积相当、色相明显不同、且都不是默认色的色块 -> 双色格
        # （色相差阈值只取 10：橙/黄这一对相邻色只差 11，30 会漏判 h89 #4；
        #  面积阈值 0.30 已足以排除装饰格上零碎的渐变/杂边）
        strong = [z for z in c.get("clusters", []) if z["frac"] >= 0.30
                  and _hue_dist(z["hsv"][0], default[0]) > 12]
        is_dual = (len(strong) >= 2 and rim[1] >= 100      # 双色格的描边一定是鲜艳色
                   and _hue_dist(strong[0]["hsv"][0], strong[1]["hsv"][0]) >= 10)
        dark = min(rim[2], core[2]) < 150     # 格子填充都很亮，暗色只能是背景/棋盘空洞
        # 被数字横幅/相邻空洞的白边啃掉一角的格子形状会变形（solidity 掉到 0.7），
        # 但它的填色仍是标准浅黄，这种情况不能当空洞
        defaultish = (_near(rim, default, dh=12, ds=50, dv=60)
                      and _near(core, default, dh=12, ds=50, dv=60))
        if (c.get("solidity", 1.0) < 0.72 and not defaultish) or dark:
            c["kind"] = "hole"          # 凹陷/空心装饰（如两格之间的紫色蝴蝶结）
        elif c["big"] and rim[1] >= 150 and not _grayish(core):
            c["kind"] = "symbol"        # 实心高饱和底色 + 大片白笔画
            c["sym"] = _symbol_of(c["big"])
        elif _grayish(core):
            if c["dots"] > 0 and _grayish(rim, s_max=70):
                c["kind"] = "fixed"     # 灰底白点：常数
                c["value"] = c["dots"]
            elif _grayish(rim, s_max=70):
                c["kind"] = "hole"
            else:
                g = _group_of(rim, creps)
                if g is None:
                    creps.append([float(x) for x in rim])
                    g = len(creps) - 1
                c["kind"] = "sum"       # 灰芯彩边：该颜色组的求和格
                c["color"] = g
        elif is_dual:
            cols = []
            for z in strong[:2]:        # 彩边 + 两种彩色内芯：两种颜色都算
                g = _group_of(z["hsv"], creps)
                if g is None:
                    creps.append([float(x) for x in z["hsv"]])
                    g = len(creps) - 1
                cols.append(g)
            c["kind"] = "dual"
            c["color"] = tuple(cols)
        elif _near(rim, core):
            if _near(rim, default, dh=12):
                c["kind"] = "default"
            elif rim[1] < 150:
                c["kind"] = "hole"      # 底色不饱和且不是默认色：背景透出来的“洞”
            else:
                c["kind"] = "solid"     # 高饱和实心色：颜色组成员
                c["color"] = _group_of(rim, creps)
        else:
            if _near(core, default, dh=12):
                c["kind"] = "linked"    # 彩边 + 默认色内芯：同色描边共享变量
            elif rim[1] >= 100:
                c["kind"] = "dual"      # 彩边 + 另一种彩色内芯：两种颜色都算
                c["color"] = (_group_of(rim, creps), _group_of(core, creps))
            else:
                c["kind"] = "hole"      # 低饱和度装饰（如 90-x 的深红花纹）
    for c in cells:
        c.setdefault("color", None)
    return [c for c in cells if c["kind"] != "hole"]


def _symbol_of(big_blobs):
    """符号种类：两段平行白条 = "="；单个白条/折线 = "<"（带朝向）。"""
    if len(big_blobs) >= 2:
        b1, b2 = big_blobs[0], big_blobs[1]
        if abs(b1["area"] - b2["area"]) <= 0.35 * max(b1["area"], b2["area"]):
            return dict(kind="eq")
    return dict(kind="lt")


# -------------------------------------------------------------------
# 4. 几何：格距、三条轴
# -------------------------------------------------------------------
def geometry(cells):
    n = len(cells)
    pts = np.array([[c["cx"], c["cy"]] for c in cells], dtype=float)
    nn = []
    for i in range(n):
        d = [float(np.hypot(*(pts[i] - pts[j]))) for j in range(n) if j != i]
        if d:
            nn.append(min(d))
    pitch = float(np.median(nn))          # 最近邻距离的中位数，比最小值稳
    pairs = []
    for i in range(n):
        for j in range(i + 1, n):
            v = pts[j] - pts[i]
            d = float(np.hypot(*v))
            if 0.85 * pitch <= d <= 1.18 * pitch:
                ang = math.degrees(math.atan2(v[1], v[0])) % 180.0
                pairs.append((ang, v / d))
    # 角度直方图（±2° 平滑）-> 3 条轴
    hist = np.zeros(360, dtype=float)
    for ang, _u in pairs:
        for k in range(-2, 3):
            hist[(int(round(ang)) + k) % 180] += 1
    angles = []
    for a in np.argsort(-hist):
        if hist[a] <= 0:
            continue
        if all(_hue_dist(int(a), int(b)) > 25 for b in angles):
            angles.append(int(a))
        if len(angles) == 3:
            break
    # 只有一排/两排列对齐的棋盘（hs40_1）时，所有近邻向量都落在同一条轴上，
    # 直方图只会给出 1 条轴。六边形点阵的三条轴互成 60°，另外两条直接补出来。
    if len(angles) == 1:
        a0 = angles[0]
        for d in (60, -60):
            b = (a0 + d) % 180
            if all(_hue_dist(b, x) > 25 for x in angles):
                angles.append(b)
    axes = []
    for a in angles:
        # 0° 与 180° 是同一条轴的两端：先把各向量归到同一端（相对 a 的 ±90° 内），
        # 再取中位角，避免反平行向量相消、也避免个别离群把方向拉歪
        ds = [((ang - a + 90.0) % 180.0) - 90.0
              for ang, _u in pairs if _hue_dist(ang, a) <= 12]
        if ds:
            t = math.radians(a + float(np.median(ds)))
        else:
            t = math.radians(a)          # 补出来的轴没有近邻向量，用理论角度
        axes.append(np.array([math.cos(t), math.sin(t)]))
    return pitch, axes


def walk_line(start_idx, direction, cells, pitch, used=None, holes=None, stop=None):
    """从 start_idx 沿 direction 逐格走，返回经过的格下标列表（不含 start）。

    棋盘上的“洞”（被其他格子围住的空格）不是格子，但直线会穿过它继续，
    所以遇到洞时步进到洞的位置再接着走。
    符号格的一侧到另一个符号格就为止（stop="symbol"），数字直线则不加限制。
    """
    pts = np.array([[c["cx"], c["cy"]] for c in cells], dtype=float)
    used = set() if used is None else set(used)
    hole_pts = np.array([[h["cx"], h["cy"]] for h in (holes or [])], dtype=float)
    cur = pts[start_idx]
    out = []
    for _ in range(40):
        target = cur + direction * pitch
        d = np.hypot(pts[:, 0] - target[0], pts[:, 1] - target[1])
        j = int(np.argmin(d))
        if d[j] <= 0.30 * pitch:
            if j in used or j in out:
                break
            if stop and cells[j].get("kind") == stop:
                break
            out.append(j)
            used.add(j)
            cur = pts[j]
            continue
        if len(hole_pts) and np.min(np.hypot(hole_pts[:, 0] - target[0],
                                             hole_pts[:, 1] - target[1])) <= 0.30 * pitch:
            cur = target       # 穿过洞继续
            continue
        break
    return out


def nearest_cell(point, cells):
    pts = np.array([[c["cx"], c["cy"]] for c in cells], dtype=float)
    d = np.hypot(pts[:, 0] - point[0], pts[:, 1] - point[1])
    j = int(np.argmin(d))
    return j, float(d[j])


# -------------------------------------------------------------------
# 5. 目标数字：检测 + OCR
# -------------------------------------------------------------------
def _norm_glyph(gray_mask):
    """字形掩码 -> 32x32 白底黑字（与模板同构）。"""
    ys, xs = np.nonzero(gray_mask)
    if len(ys) == 0:
        return None
    g = gray_mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = g.shape
    canvas = np.full((32, 32), 255, np.uint8)
    sc = min(28.0 / w, 28.0 / h)
    rw, rh = max(1, int(round(w * sc))), max(1, int(round(h * sc)))
    sm = cv2.resize((g * 255).astype(np.uint8), (rw, rh), interpolation=cv2.INTER_AREA)
    ox, oy = (32 - rw) // 2, (32 - rh) // 2
    canvas[oy:oy + rh, ox:ox + rw] = 255 - sm
    return canvas


def _ocr(canvas):
    """kNN + 归一化互相关投票。返回 (digit_char, score)。"""
    X, Y = _templates()
    f = canvas.reshape(-1).astype(np.float32)
    f -= f.mean()
    f /= np.linalg.norm(f) + 1e-9
    sim = X @ f
    top = np.argsort(-sim)[:9]
    votes = {}
    for j in top:
        w = max(float(sim[j]), 0.0) ** 8
        votes[chr(int(Y[j]))] = votes.get(chr(int(Y[j])), 0.0) + w
    if not votes:
        return "?", 0.0
    best = max(votes.items(), key=lambda kv: kv[1])[0]
    return best, float(max(sim))


def detect_numbers(bgr, white, cells, mw, mh, cell_a, debug=False):
    """找出所有目标数字（含多位数），返回 [{text, cx, cy, score}]。"""
    h, w = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    # 两种掩码各取一遍候选：
    #   1) 非白像素（白色缝隙/白点之外的格子与笔画都算），
    #   2) 只留深色高饱和笔画——数字是同一款深紫红，而格子填充都是很亮的 V=255，
    #      这样即使数字所在的横幅偏灰、被黏进整片格子（60-3 就是这样），也能单独取出字形。
    masks = [(white == 0).astype(np.uint8),
             ((hsv[:, :, 1] >= 140) & (hsv[:, :, 2] <= 235) & (hsv[:, :, 2] >= 90)).astype(np.uint8)]

    cand = []
    for mk in masks:
        n, lab, stats, cent = cv2.connectedComponentsWithStats(mk, 8)
        for i in range(1, n):
            x, y, cw, ch, a = stats[i]
            if a < 0.0035 * cell_a or a > 0.16 * cell_a:
                continue
            if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
                continue
            if not (0.06 * mh <= ch <= 0.40 * mh and 0.03 * mw <= cw <= 0.34 * mw):
                continue
            # 数字一定在格子外面（挂在横幅尖端）
            j, d = nearest_cell((x + cw / 2, y + ch / 2), cells)
            if d < 0.46 * min(cells[j]["w"], cells[j]["h"]):
                if debug:
                    print(f"    [num-rej] too-close ({x + cw / 2:.0f},{y + ch / 2:.0f}) "
                          f"d={d:.0f} a={int(a)} {cw}x{ch}")
                continue
            # 数字坐在纯白横幅上：周边白占比很高；手写标注在彩色背景上则很低
            g = max(4, int(0.13 * mh))
            x0, y0 = max(0, x - g), max(0, y - g)
            x1, y1 = min(w, x + cw + g), min(h, y + ch + g)
            win = white[y0:y1, x0:x1]
            glyph = (lab[y0:y1, x0:x1] == i)
            ring = ~glyph
            if ring.sum() == 0 or float((win[ring] > 0).mean()) < 0.30:
                if debug:
                    print(f"    [num-rej] ring ({x + cw / 2:.0f},{y + ch / 2:.0f}) "
                          f"white={float((win[ring] > 0).mean()) if ring.sum() else 0:.2f} a={int(a)}")
                continue
            cand.append(dict(i=i, lab=lab, x=x, y=y, w=cw, h=ch, a=int(a),
                             cx=float(cent[i][0]), cy=float(cent[i][1])))

    # 两种掩码可能给出同一个字形（中心几乎重合），只留一个
    # 半径要明显小于多位数两个字符的间距（约 0.13*mh），否则会把 "10" 的 1 吃掉
    cand.sort(key=lambda c: -c["a"])
    uniq = []
    for c in cand:
        if any(math.hypot(c["cx"] - o["cx"], c["cy"] - o["cy"]) < 0.06 * mh for o in uniq):
            continue
        uniq.append(c)
    cand = uniq

    # 同色过滤：取笔画本身颜色的中位数，去掉明显异色的笔画（手写标注等）。
    # 注意不能用质心像素——像 "0"、"4" 这类字形，质心可能落在笔画内部的空白处。
    if cand:
        cols = []
        for c in cand:
            m = (c["lab"][c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]] == c["i"])
            px = bgr[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]][m]
            cols.append(np.median(px, axis=0))
        med = np.median(np.array(cols), axis=0)
        keep = []
        for c, col in zip(cand, cols):
            if np.linalg.norm(col.astype(float) - med) < 95:
                keep.append(c)
            elif debug:
                print(f"    [num-rej] color ({c['cx']:.0f},{c['cy']:.0f}) col={col.astype(int)} med={med.astype(int)}")
        cand = keep

    # 单字形 -> 数字
    glyphs = []
    for c in cand:
        m = (c["lab"][c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]] == c["i"]).astype(np.uint8)
        canvas = _norm_glyph(m)
        if canvas is None:
            continue
        ch_, score = _ocr(canvas)
        if score < 0.65:                    # 识别把握太低的多半是背景花纹
            continue
        glyphs.append(dict(ch=ch_, score=score, x=c["x"], y=c["y"], w=c["w"], h=c["h"],
                           cx=c["cx"], cy=c["cy"]))
    if debug:
        for g in glyphs:
            print(f"    glyph {g['ch']} score={g['score']:.2f} at ({g['cx']:.0f},{g['cy']:.0f})")

    # 水平合并多位数
    glyphs.sort(key=lambda z: (z["cy"], z["cx"]))
    used = [False] * len(glyphs)
    numbers = []
    for i, g in enumerate(glyphs):
        if used[i]:
            continue
        used[i] = True
        group = [g]
        changed = True
        while changed:
            changed = False
            for j, o in enumerate(glyphs):
                if used[j]:
                    continue
                dy = abs(o["cy"] - group[-1]["cy"])
                hh = max(o["h"], group[-1]["h"])
                if dy > 0.38 * max(group[-1]["h"], o["h"]):
                    continue
                if abs(o["h"] - group[-1]["h"]) > 0.30 * hh:
                    continue
                gap = o["x"] - (group[-1]["x"] + group[-1]["w"])
                if group[-1]["x"] > o["x"]:
                    gap = group[-1]["x"] - (o["x"] + o["w"])
                if gap <= 0.55 * hh:
                    group.append(o)
                    used[j] = True
                    changed = True
        if any(x["ch"] in "?cCX" for x in group):
            continue
        group.sort(key=lambda z: z["x"])      # 按横坐标拼接，避免 "17" 变成 "71"
        text = "".join(x["ch"] for x in group)
        if not text.isdigit():
            continue
        xs = min(x["x"] for x in group)
        xe = max(x["x"] + x["w"] for x in group)
        ys = min(x["y"] for x in group)
        ye = max(x["y"] + x["h"] for x in group)
        numbers.append(dict(text=text, value=int(text), cx=(xs + xe) / 2, cy=(ys + ye) / 2,
                            score=float(np.mean([x["score"] for x in group]))))
    return numbers


# -------------------------------------------------------------------
# 6. 由数字/符号得到约束
# -------------------------------------------------------------------
def _nearest_axis(vec, axes):
    best, bi, bs = None, -1, -1
    for i, u in enumerate(axes):
        for s in (1.0, -1.0):
            c = float(np.dot(vec, u * s)) / (np.linalg.norm(vec) * np.linalg.norm(u) + 1e-9)
            if c > bs:
                best, bi, bs = u * s, i, c
    return best, bi, bs


def lines_from_numbers(numbers, cells, axes, pitch, holes=None):
    out = []
    for num in numbers:
        j, d = nearest_cell((num["cx"], num["cy"]), cells)
        off = np.array([num["cx"] - cells[j]["cx"], num["cy"] - cells[j]["cy"]])
        outward, _axis_i, cos = _nearest_axis(off, axes)  # 数字在格子外侧，方向 = 由格心指向数字
        if cos < 0.86:
            num.setdefault("warn", []).append(f"数字方向不贴轴 cos={cos:.2f}")
        line = [j] + walk_line(j, -outward, cells, pitch, used=set(), holes=holes)
        out.append(dict(number=num, cells=line, anchor=j))
    # 同一组格子（同一条线）只保留一个数字；数值不同则提示
    uniq = []
    for ln in out:
        s = frozenset(ln["cells"])
        for u in uniq:
            if frozenset(u["cells"]) == s:
                if u["number"]["value"] != ln["number"]["value"]:
                    u.setdefault("conflict", []).append(
                        (ln["number"]["value"], ln["number"]["cx"], ln["number"]["cy"]))
                break
        else:
            uniq.append(ln)
    return uniq


def lines_from_symbols(cells, axes, pitch, holes=None):
    out = []
    for c in cells:
        if c["kind"] != "symbol":
            continue
        g = c.get("_glyph")
        if g is None:
            continue
        u, point = g["axis"], g.get("point")
        side_p = walk_line(c["idx"], u, cells, pitch, holes=holes, stop="symbol")
        side_n = walk_line(c["idx"], -u, cells, pitch, holes=holes, stop="symbol")
        if not side_p and not side_n:
            continue
        if g["kind"] == "eq":
            out.append(dict(cell=c, plus=side_p, minus=side_n, sense="eq"))
        else:
            # 尖角指向的一侧较小
            if point is not None and float(np.dot(point, u)) < 0:
                small, large = side_n, side_p
            else:
                small, large = side_p, side_n
            out.append(dict(cell=c, plus=small, minus=large, sense="lt"))
    return out


def _attach_symbol_glyphs(bgr, pure, cells, cell_a):
    """从符号格取白色笔画，算主方向（PCA 主轴）和尖角方向。"""
    for c in cells:
        if c.get("kind") != "symbol":
            continue
        blobs = [b for b in c["blobs"] if b["area"] >= 0.035 * cell_a]
        m = np.zeros((bgr.shape[0], bgr.shape[1]), np.uint8)
        for b in blobs:
            m[b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]] |= pure[
                b["y"]:b["y"] + b["h"], b["x"]:b["x"] + b["w"]]
        ys, xs = np.nonzero(m)
        pts = np.column_stack([xs, ys]).astype(float)
        mu = pts.mean(axis=0)
        q = pts - mu
        cov = q.T @ q / max(len(q), 1)
        evals, evecs = np.linalg.eigh(cov)
        u = evecs[:, int(np.argmax(evals))]
        t = q @ u
        p = q @ np.array([-u[1], u[0]])
        span = float(t.max() - t.min())
        lo = t < t.min() + 0.25 * span
        hi = t > t.max() - 0.25 * span
        slo = float(p[lo].std()) if lo.any() else 0.0
        shi = float(p[hi].std()) if hi.any() else 0.0
        point = (-u if shi > slo else u)  # 尖角方向 = 开口的反方向
        c["_glyph"] = dict(axis=u, point=point if c["sym"]["kind"] == "lt" else None,
                           kind=c["sym"]["kind"])


# -------------------------------------------------------------------
# 7. 汇总成变量与约束
# -------------------------------------------------------------------
def build_model(cells, numbers, sym_lines, axes, pitch, debug=False):
    # --- 变量编号（按格序）：独立格各占一个；链接格把同色描边合成一个 ---
    var_of = {}
    nvar = 0
    linked_reps, linked_vars = [], []
    for c in cells:
        kind = c["kind"]
        if kind in ("default", "solid", "dual"):
            nvar += 1
            var_of[c["idx"]] = nvar
        elif kind == "linked":
            rim = [float(x) for x in c["rim_hsv"]]
            gi = next((i for i, r in enumerate(linked_reps) if _hue_dist(rim[0], r[0]) <= 10), None)
            if gi is None:
                linked_reps.append(rim)
                nvar += 1
                linked_vars.append(nvar)
                gi = len(linked_reps) - 1
            var_of[c["idx"]] = linked_vars[gi]
    for c in cells:
        if c["idx"] in var_of:
            c["var"] = var_of[c["idx"]]

    # --- 每个颜色组的“成员和”（求和格贡献的就是它）---
    group_sum = {}

    def _add(d, v, k=1):
        d[v] = d.get(v, 0) + k

    for c in cells:
        if c["kind"] == "solid":
            group_sum.setdefault(c["color"], {})
            _add(group_sum[c["color"]], var_of[c["idx"]])
        elif c["kind"] == "dual":
            for g in c["color"]:
                if g is None:
                    continue
                group_sum.setdefault(g, {})
                _add(group_sum[g], var_of[c["idx"]])

    constraints = []
    info = []

    def _terms(cell_idxs):
        d, const = {}, 0
        for k in cell_idxs:
            cc = cells[k]
            kind = cc["kind"]
            if kind == "fixed":
                const += cc.get("value", 0)
            elif kind == "sum":
                for v, w in group_sum.get(cc["color"], {}).items():
                    _add(d, v, w)
            elif kind in ("default", "solid", "dual", "linked"):
                v = var_of.get(cc["idx"])
                if v:
                    _add(d, v)
            # symbol 格不在填数直线上，贡献 0
        return d, const

    for ln in numbers:
        d, const = _terms(ln["cells"])
        rhs = ln["number"]["value"] - const
        if not d:
            if rhs != 0:
                info.append(f"[警告] 常数直线 {ln['number']['value']} 与固定格之和 {const} 不符")
            continue
        constraints.append(S.eq(d, rhs))
        info.append(f"eq {_fmt(d)} = {rhs}    (数字 {ln['number']['value']}, {len(ln['cells'])} 格)")

    for sl in sym_lines:
        dp, cp = _terms(sl["plus"])
        dm, cm = _terms(sl["minus"])
        if sl["sense"] == "eq":
            d = {k: dp.get(k, 0) - dm.get(k, 0) for k in set(dp) | set(dm)}
            d = {k: v for k, v in d.items() if v}
            rhs = cm - cp
            if not d:
                if rhs != 0:
                    info.append(f"[警告] 符号 = 两侧常数不等 {cp} vs {cm}")
                continue
            constraints.append(S.eq(d, rhs))
            info.append(f"eq {_fmt(d)} = {rhs}    (符号 =)")
        else:
            # small < large（严格）：large - small >= cp_small - cp_large + 1
            d = {k: dm.get(k, 0) - dp.get(k, 0) for k in set(dp) | set(dm)}
            d = {k: v for k, v in d.items() if v}
            rhs = cp - cm + 1
            if not d:
                if rhs > 0:
                    info.append(f"[警告] 符号 < 常数不满足 {cp} < {cm}")
                continue
            constraints.append(S.ge(d, rhs))
            info.append(f"ge {_fmt(d)} >= {rhs}    (符号 <)")
    return nvar, constraints, info, var_of, group_sum


def _fmt(d):
    parts = []
    for k in sorted(d):
        c = d[k]
        if c == 1:
            parts.append(f"x{k}")
        elif c == -1:
            parts.append(f"-x{k}")
        else:
            parts.append(f"{c}*x{k}")
    s = " + ".join(parts).replace("+ -", "- ")
    return s if s else "0"


# -------------------------------------------------------------------
# 8. 渲染
# -------------------------------------------------------------------
def render(bgr, cells, sol, out_path):
    img = bgr.copy()
    for c in cells:
        if c["kind"] == "fixed":
            v = c.get("value", 0)
        elif c.get("var") and sol:
            v = sol[c["var"] - 1]
        else:
            continue
        cx, cy = c["cx"], c["cy"]
        r = max(2, int(0.055 * min(c["w"], c["h"])))
        layout = {
            1: [(0, 0)],
            2: [(-1, 0), (1, 0)],
            3: [(-1, -0.6), (1, -0.6), (0, 1)],
            4: [(-1, -1), (1, -1), (-1, 1), (1, 1)],
            5: [(-1, -1), (1, -1), (-1, 1), (1, 1), (0, 0)],
            6: [(-1, -1), (1, -1), (0, -1), (-1, 1), (1, 1), (0, 1)],
        }.get(v, [(0, 0)])
        for ox, oy in layout:
            cv2.circle(img, (int(round(cx + ox * 1.9 * r)), int(round(cy + oy * 1.7 * r))),
                       r, (255, 255, 255), -1, lineType=cv2.LINE_AA)
    cv2.imwrite(out_path, img)


# -------------------------------------------------------------------
# 9. CLI
# -------------------------------------------------------------------
def annotate(res, out_path):
    """把识别结果画回原图，方便人工逐格核对（与求解无关）。

    格子：六边形轮廓 + 格子编号 #idx + 变量名 x#（固定格标 =值）
    数字：红色十字标出检测到的数字中心，并写识别值
    直线：用半透明彩色折线把该数字所属的格子串起来
    """
    img = res["bgr"].copy()
    mw, mh = res["mw"], res["mh"]
    sc = max(0.45, min(1.1, mw / 240.0))
    kind_col = {
        "default": (110, 200, 110),
        "linked": (255, 130, 255),
        "solid": (0, 190, 255),
        "sum": (255, 160, 60),
        "dual": (210, 120, 255),
        "fixed": (235, 235, 235),
        "symbol": (60, 60, 255),
    }

    def _txt(s, x, y, col, scale=None, thick=2, center=False):
        fs = sc * 0.8 if scale is None else scale
        (tw, th), _ = cv2.getTextSize(str(s), cv2.FONT_HERSHEY_SIMPLEX, fs, thick)
        x = int(x - tw / 2) if center else int(x)
        y = int(y)
        cv2.putText(img, str(s), (x + 2, y + 2), cv2.FONT_HERSHEY_SIMPLEX, fs, (0, 0, 0),
                    thick + 2, cv2.LINE_AA)
        cv2.putText(img, str(s), (x, y), cv2.FONT_HERSHEY_SIMPLEX,
                    fs, col, thick, cv2.LINE_AA)

    # 直线：同一条直线上的格子中心用半透明线连起来
    line_cols = [(60, 60, 255), (0, 160, 255), (0, 220, 120), (255, 160, 0),
                 (200, 0, 255), (255, 0, 160), (120, 255, 0), (0, 100, 255)]
    over = img.copy()
    for k, ln in enumerate(res["lines"]):
        pts = np.array([[res["cells"][i]["cx"], res["cells"][i]["cy"]] for i in ln["cells"]], np.int32)
        cv2.polylines(over, [pts.reshape(-1, 1, 2)], False, line_cols[k % len(line_cols)], 3, cv2.LINE_AA)
    cv2.addWeighted(over, 0.55, img, 0.45, 0, img)

    for c in res["cells"]:
        col = kind_col.get(c["kind"], (200, 200, 200))
        pts = np.round(_hex_poly(c["cx"], c["cy"], mw, mh)).astype(np.int32)
        cv2.polylines(img, [pts.reshape(-1, 1, 2)], True, col, 3, cv2.LINE_AA)
        lab = f"#{c['idx']}"
        if c.get("var"):
            lab += f"=x{c['var']}"
        if c["kind"] == "fixed":
            lab += f"={c.get('value')}"
        _txt(lab, c["cx"], c["cy"] - mh * 0.08, (255, 255, 255), center=True)
        _txt(c["kind"], c["cx"], c["cy"] + mh * 0.24, col, scale=sc * 0.7, thick=1, center=True)

    for n in res["numbers"]:
        ncy = n["cy"] + mh * 0.35     # 数字中心常在格子外侧，标注往外挪一点避免压住格子
        cv2.drawMarker(img, (int(n["cx"]), int(n["cy"] + mh * 0.22)), (0, 0, 255),
                       cv2.MARKER_CROSS, int(0.30 * mh), 2)
        _txt(f"{n['value']}", n["cx"], ncy, (0, 0, 255), scale=sc * 0.9)

    cv2.imwrite(out_path, img)


def extract(path, debug=False):
    bgr = load_bgr(path)
    white = white_mask(bgr)
    pure = pure_white_mask(bgr)
    cells, (mw, mh), cell_a = detect_cells(bgr)
    cells = classify_cells(bgr, pure, cells, cell_a)
    holes = [c for c in cells if c["kind"] == "hole"]
    cells = [c for c in cells if c["kind"] != "hole"]
    for i, c in enumerate(cells):   # 丢弃装饰后重新编号，保证 idx == 列表下标
        c["idx"] = i
    if debug:
        print(f"[cells] {len(cells)}")
        for c in cells:
            print(f"  #{c['idx']:2d} ({c['cx']:.0f},{c['cy']:.0f}) kind={c['kind']}"
                  f" rim={c['rim_hsv']} core={c['core_hsv']} wf={c['white_frac']:.2f}"
                  + (f" value={c.get('value')}" if c['kind'] == 'fixed' else "")
                  + (f" dots={len([b for b in c['blobs'] if 0.018*cell_a <= b['area'] <= 0.05*cell_a])}"
                     if c['kind'] != 'symbol' else ""))

    pitch, axes = geometry(cells)
    if debug:
        print(f"[geom] 格距={pitch:.1f} 轴={[tuple(round(x,2) for x in u) for u in axes]}")

    numbers = detect_numbers(bgr, white, cells, mw, mh, cell_a, debug=debug)
    if debug:
        print(f"[numbers] {len(numbers)}")
        for n in numbers:
            print(f"  {n['text']:>3} at ({n['cx']:.0f},{n['cy']:.0f}) score={n['score']:.2f}")

    lines = lines_from_numbers(numbers, cells, axes, pitch, holes=holes)
    if debug:
        print(f"[lines] {len(lines)}")
        for ln in lines:
            print(f"  {ln['number']['value']:>3} : " + " ".join(f"#{k}" for k in ln["cells"]))
    _attach_symbol_glyphs(bgr, pure, cells, cell_a)
    sym_lines = lines_from_symbols(cells, axes, pitch, holes=holes)
    if debug:
        print(f"[symbols] {len(sym_lines)}")
        for sl in sym_lines:
            print(f"  {sl['sense']} #{sl['cell']['idx']}: "
                  + " ".join(f"#{k}" for k in sl["plus"]) + "  |  " + " ".join(f"#{k}" for k in sl["minus"]))

    nvar, constraints, info, var_of, group_sum = build_model(cells, lines, sym_lines, axes, pitch, debug)
    return dict(bgr=bgr, cells=cells, numbers=numbers, lines=lines, sym_lines=sym_lines,
                n=nvar, constraints=constraints, info=info, pitch=pitch, axes=axes,
                mw=mw, mh=mh)


def _auto_out(image, suffix):
    """识别/求解的中间产物都落在图旁边的 out/ 目录，方便人工对照原图。"""
    d = os.path.join(os.path.dirname(os.path.abspath(image)), "out")
    os.makedirs(d, exist_ok=True)
    stem = os.path.splitext(os.path.basename(image))[0]
    return os.path.join(d, stem + suffix)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Hexologic 截图识别 + 整数规划求解")
    ap.add_argument("image", help="游戏截图路径")
    ap.add_argument("--json", nargs="?", const="-", default=None, help="输出识别结果 JSON（默认 stdout）")
    ap.add_argument("--overlay", nargs="?", const="", default=None,
                    help="把解渲染回图片；不写路径则存到 <图目录>/out/<图名>_solved.png")
    ap.add_argument("--annotate", nargs="?", const="", default=None,
                    help="把识别结果标注回图片；不写路径则存到 <图目录>/out/<图名>_annotated.png")
    ap.add_argument("--no-solve", action="store_true", help="只识别、生成约束，不求解")
    ap.add_argument("--objective", choices=["zero", "sum"], default="zero")
    ap.add_argument("--debug", action="store_true", help="打印格子/数字/直线细节")
    ap.add_argument("--verbose", action="store_true", help="求解器 verbose")
    args = ap.parse_args(argv)

    res = extract(args.image, debug=args.debug)
    print(f"[识别] 变量数 N={res['n']}，约束 {len(res['constraints'])} 条")
    for line in res["info"]:
        print("  " + line)

    if args.annotate is not None:
        path = args.annotate or _auto_out(args.image, "_annotated.png")
        annotate(res, path)
        print("标注:", path)

    sol = None
    if not args.no_solve:
        sol = S.solve(res["constraints"], n=res["n"], objective=args.objective, verbose=args.verbose)
        if sol is not None:
            print("解:", ", ".join(f"x{i}={v}" for i, v in enumerate(sol, 1)))
            S.verify(res["constraints"], sol, n=res["n"])
            if args.overlay is not None:
                path = args.overlay or _auto_out(args.image, "_solved.png")
                render(res["bgr"], res["cells"], sol, path)
                print("渲染:", path)

    if args.json:
        payload = dict(
            n=res["n"], constraints=[dict(left=d, sense=sd, rhs=r) for d, sd, r in res["constraints"]],
            info=res["info"],
            cells=[dict(idx=c["idx"], cx=c["cx"], cy=c["cy"], kind=c["kind"],
                        value=c.get("value"), var=c.get("var"), rim=list(c["rim_hsv"]))
                   for c in res["cells"]],
            numbers=[dict(text=n["text"], cx=n["cx"], cy=n["cy"], score=n["score"]) for n in res["numbers"]],
            lines=[dict(value=ln["number"]["value"], cells=ln["cells"]) for ln in res["lines"]],
            solution=sol,
        )
        s = json.dumps(payload, ensure_ascii=False, indent=2, default=lambda o: o.item()
                       if hasattr(o, "item") else str(o))
        if args.json == "-":
            print(s)
        else:
            with open(args.json, "w", encoding="utf-8") as f:
                f.write(s)
            print("JSON:", args.json)
    return sol


if __name__ == "__main__":
    main()
