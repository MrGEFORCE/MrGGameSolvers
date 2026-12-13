"""把解析后的关卡渲染成单文件离线 HTML 调试图。"""

from __future__ import annotations

import html
import json
import math
from pathlib import Path

from .parser import Puzzle, load_puzzle

# 与游戏一致的 9 种颜色提示，深色变体用于 IS_DARK。
_PALETTE: dict[str, tuple[str, str]] = {
    "RED": ("#e53935", "#8e1b18"),
    "ORANGE": ("#fb8c00", "#a35300"),
    "YELLOW": ("#fdd835", "#8f7c00"),
    "GREEN": ("#43a047", "#1b5e20"),
    "BLUE": ("#1e88e5", "#0d47a1"),
    "INDIGO": ("#3949ab", "#1a237e"),
    "VIOLET": ("#8e24aa", "#4a148c"),
    "PINK": ("#d81b60", "#880e4f"),
    "GREY": ("#9e9e9e", "#000000"),
}
_GREY_FILL = ("#4a4f5a", "#24262c")


def _fill_for(color: str, is_dark: bool) -> str:
    palette = _PALETTE.get(color.upper())
    if palette is None:
        return _GREY_FILL[1] if is_dark else _GREY_FILL[0]
    return palette[1] if is_dark else palette[0]


def _text_color(fill: str) -> str:
    red, green, blue = (int(fill[index : index + 2], 16) for index in (1, 3, 5))
    luminance = 0.2126 * red + 0.7152 * green + 0.0722 * blue
    return "#10131a" if luminance > 140 else "#f5f7fb"


def _rotation_degrees(value: float) -> float:
    """真实文件里的 TEXT_ROTATION 以弧度存储（如 0.5236 = 30°）。

    格式文档写的是“角度”，这里按数值自适应：超过 2π 视为角度，否则视为弧度。
    """
    if abs(value) > 2.0 * math.pi + 1e-9:
        return value
    return math.degrees(value)


def _build_payload(puzzle: Puzzle, *, show_answers: bool) -> dict:
    known = puzzle.tiles_by_id
    group_of: dict[str, int] = {}
    groups = []
    for index, group in enumerate(puzzle.color_groups):
        fill = _fill_for(group.color, group.is_dark)
        for tile_id in group.covered_ids:
            group_of.setdefault(tile_id, index)
        groups.append(
            {
                "color": group.color,
                "isDark": group.is_dark,
                "fill": fill,
                "text": _text_color(fill),
                "count": puzzle.mine_count(group.covered_ids),
                "ids": list(group.covered_ids),
            }
        )

    ungrouped = [tile.id for tile in puzzle.tiles if tile.id not in group_of]
    if ungrouped:
        fill = _GREY_FILL[0]
        groups.append(
            {
                "color": "GREY",
                "isDark": False,
                "fill": fill,
                "text": _text_color(fill),
                "count": puzzle.mine_count(ungrouped),
                "ids": ungrouped,
                "implicit": True,
            }
        )
        for tile_id in ungrouped:
            group_of[tile_id] = len(groups) - 1

    tiles = []
    for tile in puzzle.tiles:
        group_index = group_of.get(tile.id, -1)
        fill = groups[group_index]["fill"] if group_index >= 0 else _GREY_FILL[0]
        entry = {
            "id": tile.id,
            "edges": list(tile.edges),
            "pos": list(tile.pos),
            "local": [[x, y] for x, y in tile.local_polygon],
            "poly": [[x, y] for x, y in tile.board_polygon],
            "group": group_index,
            "fill": fill,
            "text": _text_color(fill),
            "revealed": tile.revealed,
            "secret": tile.secret,
            "small": tile.small_tile,
            "clue": puzzle.opening_hint(tile.id),
        }
        if show_answers:
            entry["mine"] = tile.has_mine
        tiles.append(entry)

    min_x, min_y, max_x, max_y = puzzle.geometry.bounds
    unit = min(
        (min(tile.size) for tile in puzzle.tiles),
        default=min(max_x - min_x, max_y - min_y),
    )

    lines = [
        {
            "index": index,
            "ids": list(line.covered_ids),
            "count": puzzle.mine_count(line.covered_ids),
            "x": line.text_location[0],
            "y": line.text_location[1],
            "rotation": _rotation_degrees(line.text_rotation),
            "size": line.text_size_factor,
            "bent": line.bent,
        }
        for index, line in enumerate(puzzle.clue_lines)
    ]

    # 视图包围盒 = 棋盘 + 线索标签（标签可能落在棋盘外的留白处）。
    view_min_x, view_min_y, view_max_x, view_max_y = min_x, min_y, max_x, max_y
    for line in lines:
        radius = unit * 0.9 * line["size"] * puzzle.font_factor * 0.9
        view_min_x = min(view_min_x, line["x"] - radius)
        view_max_x = max(view_max_x, line["x"] + radius)
        view_min_y = min(view_min_y, line["y"] - radius)
        view_max_y = max(view_max_y, line["y"] + radius)

    payload = {
        "puzzle": {
            "id": puzzle.id,
            "title": puzzle.title,
            "tileText": puzzle.tile_text,
            "fontFactor": puzzle.font_factor,
            "source": puzzle.source,
            "tileCount": len(puzzle.tiles),
        },
        "bounds": [view_min_x, view_min_y, view_max_x, view_max_y],
        "boardBounds": [min_x, min_y, max_x, max_y],
        "unit": unit,
        "answers": show_answers,
        "tiles": tiles,
        "groups": groups,
        "lines": lines,
        "emptyEdges": sum(1 for tile in puzzle.tiles if not tile.edges),
    }
    if show_answers:
        payload["totalMines"] = sum(1 for tile in puzzle.tiles if tile.has_mine)
    return payload


_PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>Tametsi 调试视图 - __TITLE__</title>
<style>
  :root {
    --bg: #0f1116;
    --panel: #171a21;
    --line: #262b36;
    --text: #e6e9f0;
    --muted: #8a93a6;
    --accent: #ffd54f;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    background: var(--bg);
    color: var(--text);
    font: 13px/1.55 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    display: flex;
    flex-direction: column;
  }
  header {
    display: flex;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
    padding: 10px 14px;
    border-bottom: 1px solid var(--line);
    background: #12151c;
  }
  header h1 { font-size: 14px; margin: 0; font-weight: 600; }
  header .tag {
    padding: 1px 7px;
    border: 1px solid var(--line);
    border-radius: 999px;
    color: var(--muted);
    font-size: 11px;
  }
  header .tag.on { color: #ffb74d; border-color: #6b4a16; }
  #app { flex: 1; display: grid; grid-template-columns: minmax(0, 1fr) 360px; min-height: 0; }
  #stage { position: relative; overflow: hidden; background: radial-gradient(circle at 50% 40%, #171b24 0%, #0d0f14 70%); }
  #board { width: 100%; height: 100%; display: block; }
  #status {
    position: absolute; left: 12px; bottom: 12px;
    background: rgba(12, 14, 19, 0.86);
    border: 1px solid var(--line);
    border-radius: 8px;
    padding: 7px 10px;
    color: var(--muted);
    font-size: 12px;
    white-space: pre;
    pointer-events: none;
  }
  #status b { color: var(--text); font-weight: 600; }
  aside {
    border-left: 1px solid var(--line);
    background: var(--panel);
    overflow: auto;
    padding: 12px 14px 40px;
  }
  aside section + section { margin-top: 18px; }
  aside h2 {
    font-size: 11px; letter-spacing: .12em; text-transform: uppercase;
    color: var(--muted); margin: 0 0 6px; font-weight: 600;
  }
  .hint { color: var(--muted); font-size: 11.5px; }
  #transform-info { white-space: pre-line; }
  label.row { display: flex; align-items: center; gap: 8px; padding: 3px 0; cursor: pointer; }
  label.row input { accent-color: #ffd54f; }
  .rowbtn {
    display: flex; align-items: center; gap: 8px; width: 100%;
    padding: 5px 7px; border-radius: 6px; border: 1px solid transparent;
    background: #1d212b; color: var(--text); cursor: pointer; text-align: left;
    font: inherit;
  }
  .rowbtn:hover { border-color: #3b4252; }
  .rowbtn.active { border-color: #ffd54f; background: #2a2617; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; flex: none; border: 1px solid rgba(255,255,255,.25); }
  .grow { flex: 1; }
  .num { color: var(--accent); font-variant-numeric: tabular-nums; }
  .badge {
    font-size: 10px; padding: 0 4px; border-radius: 4px;
    border: 1px solid #5a46a8; color: #c5b3ff;
  }
  #details { font-size: 12px; }
  #details .kv { display: grid; grid-template-columns: 92px 1fr; gap: 2px 8px; }
  #details .kv span:nth-child(odd) { color: var(--muted); }
  #details pre {
    margin: 6px 0 0; padding: 6px; max-height: 130px; overflow: auto;
    background: #12151c; border: 1px solid var(--line); border-radius: 6px; font-size: 11px;
  }
  .chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 4px; }
  .chip {
    border: 1px solid #34405a; background: #1b2333; color: #9fc6ff;
    border-radius: 4px; padding: 0 5px; cursor: pointer; font: inherit; font-size: 11px;
  }
  .chip:hover { border-color: #6f9be0; }
  .legend-note { color: var(--muted); font-size: 11px; margin-top: 6px; }

  /* 图层开关 */
  #layer-ids, #layer-vertices, #layer-mines { display: none; }
  body.show-ids #layer-ids,
  body.show-vertices #layer-vertices,
  body.show-answers #layer-mines { display: inline; }
  .tile { cursor: pointer; }
  .tile.selected { stroke: #ffffff; }
  .overlay { pointer-events: none; }
  #anchor { display: none; }
  #anchor.on { display: inline; }
  @media (max-width: 980px) {
    #app { grid-template-columns: 1fr; grid-template-rows: minmax(320px, 55vh) 1fr; }
    aside { border-left: none; border-top: 1px solid var(--line); }
  }
</style>
</head>
<body>
<header>
  <h1 id="h-title">Tametsi 调试视图</h1>
  <span class="tag" id="h-id"></span>
  <span class="tag" id="h-tiles"></span>
  <span class="tag" id="h-coord">源坐标 → 视口统一缩放+平移</span>
  <span class="tag" id="h-answers">答案层未生成</span>
</header>
<div id="app">
  <div id="stage">
    <svg id="board" xmlns="http://www.w3.org/2000/svg">
      <g id="viewport">
        <g id="layer-tiles"></g>
        <g id="layer-overlay"></g>
        <g id="layer-numbers"></g>
        <g id="layer-ids"></g>
        <g id="layer-labels"></g>
        <g id="layer-mines"></g>
        <g id="layer-vertices"></g>
        <g id="layer-anchor"></g>
      </g>
    </svg>
    <div id="status"></div>
  </div>
  <aside>
    <section>
      <h2>视图</h2>
      <label class="row"><input type="checkbox" id="opt-ids"> 显示全部格子 ID</label>
      <label class="row"><input type="checkbox" id="opt-vertices"> 显示棋盘顶点（原始坐标）</label>
      <label class="row"><input type="checkbox" id="opt-answers"> 答案层（雷位）</label>
      <div class="hint" id="transform-info"></div>
    </section>
    <section>
      <h2>选中格子</h2>
      <div id="details" class="hint">点击任意多边形查看 ID、源坐标、顶点与 EDGES 邻居。</div>
    </section>
    <section>
      <h2>颜色组（颜色计数）</h2>
      <div id="groups"></div>
      <div class="legend-note">数字为该颜色组覆盖格子里的雷数；未分组格并入 GREY。</div>
    </section>
    <section>
      <h2>线索线</h2>
      <div id="lines"></div>
      <div class="legend-note">覆盖格以 IDS 为准，与邻接无关；BENT 线索同样只高亮覆盖格。</div>
    </section>
  </aside>
</div>
<script>
const payload = __PAYLOAD__;
const SVG_NS = 'http://www.w3.org/2000/svg';
const $ = (id) => document.getElementById(id);
const esc = (value) => String(value).replace(/[&<>"']/g, (ch) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));

const viewport = $('viewport');
const board = $('board');
const layers = {
  tiles: $('layer-tiles'), overlay: $('layer-overlay'), numbers: $('layer-numbers'),
  ids: $('layer-ids'), labels: $('layer-labels'), mines: $('layer-mines'),
  vertices: $('layer-vertices'), anchor: $('layer-anchor'),
};

const byId = new Map();
const geometry = [];
let transform = { scale: 1, tx: 0, ty: 0 };
let selectedRow = null;

function make(tag, attrs, parent) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const key in attrs) node.setAttribute(key, attrs[key]);
  if (parent) parent.appendChild(node);
  return node;
}

function bboxOf(points) {
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const [x, y] of points) {
    if (x < minX) minX = x;
    if (x > maxX) maxX = x;
    if (y < minY) minY = y;
    if (y > maxY) maxY = y;
  }
  return { minX, minY, maxX, maxY, width: maxX - minX, height: maxY - minY };
}

function centroidOf(points) {
  let area = 0, cx = 0, cy = 0;
  for (let i = 0; i < points.length; i += 1) {
    const [x1, y1] = points[i];
    const [x2, y2] = points[(i + 1) % points.length];
    const cross = x1 * y2 - x2 * y1;
    area += cross;
    cx += (x1 + x2) * cross;
    cy += (y1 + y2) * cross;
  }
  if (Math.abs(area) < 1e-12) {
    const box = bboxOf(points);
    return [(box.minX + box.maxX) / 2, (box.minY + box.maxY) / 2];
  }
  area *= 0.5;
  return [cx / (6 * area), cy / (6 * area)];
}

function pointInPolygon(px, py, points) {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i, i += 1) {
    const [xi, yi] = points[i];
    const [xj, yj] = points[j];
    if ((yi > py) !== (yj > py) && px < ((xj - xi) * (py - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

function hitTest(x, y) {
  for (const item of geometry) {
    if (x < item.box.minX || x > item.box.maxX || y < item.box.minY || y > item.box.maxY) continue;
    if (pointInPolygon(x, y, item.poly)) return item;
  }
  return null;
}

// ---- 构建图元 -----------------------------------------------------------

for (const tile of payload.tiles) {
  const poly = tile.poly;
  const points = poly.map(([x, y]) => `${x},${y}`).join(' ');
  const box = bboxOf(poly);
  const shape = make('polygon', {
    points,
    class: 'tile',
    'data-tile': tile.id,
    fill: tile.revealed ? 'rgba(0,0,0,0)' : tile.fill,
    stroke: 'rgba(190, 200, 220, .38)',
  }, layers.tiles);

  make('polygon', { points, class: 'overlay', 'data-overlay': tile.id, display: 'none' }, layers.overlay);

  const center = centroidOf(poly);
  if (tile.clue !== null && tile.clue > 0) {
    const label = make('text', {
      x: center[0], y: center[1],
      'text-anchor': 'middle', 'dominant-baseline': 'central',
      fill: tile.text, 'font-size': Math.min(box.width, box.height) * 0.42,
      'pointer-events': 'none',
    }, layers.numbers);
    label.textContent = String(tile.clue);
  } else if (tile.revealed && tile.secret) {
    const label = make('text', {
      x: center[0], y: center[1],
      'text-anchor': 'middle', 'dominant-baseline': 'central',
      fill: '#cfd8ea', 'font-size': Math.min(box.width, box.height) * 0.42,
      'pointer-events': 'none',
    }, layers.numbers);
    label.textContent = '?';
  }

  const idLabel = make('text', {
    x: center[0], y: center[1],
    'text-anchor': 'middle', 'dominant-baseline': 'central',
    fill: '#7fd1ff', 'font-size': Math.min(box.width, box.height) * 0.2,
    'pointer-events': 'none',
  }, layers.ids);
  idLabel.textContent = tile.id;

  const mine = make('g', { class: 'mine' }, layers.mines);
  if (tile.mine) {
    const radius = Math.max(Math.min(box.width, box.height) * 0.16, payload.unit * 0.05);
    make('circle', {
      cx: center[0], cy: center[1], r: radius,
      fill: '#ff5252', stroke: '#ffe0e0', 'stroke-width': radius * 0.16,
    }, mine);
  }

  const item = {
    id: tile.id, data: tile, poly, box, center,
    shape,
    overlay: layers.overlay.querySelector(`[data-overlay="${CSS.escape(tile.id)}"]`),
    vertexNodes: [],
  };
  byId.set(tile.id, item);
  geometry.push(item);

  for (const [x, y] of poly) {
    const dot = make('circle', { cx: x, cy: y, r: 1.4, fill: '#6ee7ff' }, layers.vertices);
    item.vertexNodes.push(dot);
  }
}

// 线索标签
for (const line of payload.lines) {
  const label = make('text', {
    x: line.x, y: line.y,
    'text-anchor': 'middle', 'dominant-baseline': 'central',
    fill: '#ffd54f', 'font-size': payload.unit * 0.9 * line.size * payload.puzzle.fontFactor,
    'data-line': line.index,
    class: 'clue-label',
  }, layers.labels);
  label.textContent = String(line.count);
  if (line.rotation) label.setAttribute('transform', `rotate(${line.rotation} ${line.x} ${line.y})`);
}

const anchor = make('g', { id: 'anchor' }, layers.anchor);
make('line', { x1: -7, y1: 0, x2: 7, y2: 0, stroke: '#ff6ec7', 'stroke-width': 1.4 }, anchor);
make('line', { x1: 0, y1: -7, x2: 0, y2: 7, stroke: '#ff6ec7', 'stroke-width': 1.4 }, anchor);

// ---- 适应视口 -----------------------------------------------------------

function fit() {
  const width = board.clientWidth || 800;
  const height = board.clientHeight || 600;
  const [minX, minY, maxX, maxY] = payload.bounds;
  const pad = 28;
  const scale = Math.min((width - pad * 2) / (maxX - minX), (height - pad * 2) / (maxY - minY));
  const tx = (width - (maxX - minX) * scale) / 2 - minX * scale;
  const ty = (height - (maxY - minY) * scale) / 2 - minY * scale;
  transform = { scale, tx, ty };
  viewport.setAttribute('transform', `translate(${tx} ${ty}) scale(${scale})`);
  $('transform-info').textContent =
    `统一变换: scale=${scale.toFixed(4)}, translate=(${tx.toFixed(1)}, ${ty.toFixed(1)}) px\n` +
    `棋盘源坐标包围盒: (${payload.boardBounds.map((v) => v.toFixed(1)).join(', ')})`;
  // 让线宽、顶点半径在屏幕上保持固定像素观感。
  for (const item of geometry) {
    item.shape.style.strokeWidth = `${1.1 / scale}px`;
    for (const dot of item.vertexNodes) dot.setAttribute('r', (1.6 / scale).toFixed(3));
  }
  for (const overlay of layers.overlay.children) overlay.style.strokeWidth = `${2.2 / scale}px`;
  anchor.querySelectorAll('line').forEach((line) => {
    line.style.strokeWidth = `${1.6 / scale}px`;
    line.setAttribute('x1', -7 / scale); line.setAttribute('x2', 7 / scale);
    line.setAttribute('y1', -7 / scale); line.setAttribute('y2', 7 / scale);
  });
}

new ResizeObserver(fit).observe(board);

// ---- 高亮与选择 ---------------------------------------------------------

const HIGHLIGHT_STYLES = {
  neighbor: { stroke: '#ffd54f', fill: 'rgba(255, 213, 79, 0.18)' },
  clue: { stroke: '#ff6ec7', fill: 'rgba(255, 110, 199, 0.22)' },
  group: { stroke: '#6ee7ff', fill: 'rgba(110, 231, 255, 0.15)' },
};

function clearHighlight() {
  for (const item of geometry) {
    item.overlay.classList.remove('neighbor', 'clue', 'group');
    item.overlay.setAttribute('display', 'none');
    item.shape.classList.remove('selected');
  }
  $('anchor').classList.remove('on');
  document.querySelectorAll('.rowbtn.active').forEach((node) => node.classList.remove('active'));
}

function highlight(ids, kind) {
  const style = HIGHLIGHT_STYLES[kind];
  for (const id of ids) {
    const item = byId.get(id);
    if (!item) continue;
    item.overlay.classList.add(kind);
    item.overlay.setAttribute('display', 'inline');
    item.overlay.setAttribute('stroke', style.stroke);
    item.overlay.setAttribute('fill', style.fill);
    item.overlay.setAttribute('stroke-width', 2.2 / transform.scale);
  }
}

function selectTile(id) {
  clearHighlight();
  const item = byId.get(id);
  if (!item) { selectedRow = null; $('details').textContent = ''; return; }
  selectedRow = null;
  item.shape.classList.add('selected');
  const neighbors = item.data.edges.filter((edge) => byId.has(edge));
  highlight(neighbors, 'neighbor');
  renderDetails(item, neighbors);
}

function selectLine(index) {
  clearHighlight();
  const line = payload.lines[index];
  selectedRow = `line-${index}`;
  highlight(line.ids, 'clue');
  $('anchor').classList.add('on');
  $('anchor').setAttribute('transform', `translate(${line.x} ${line.y})`);
  const row = $(selectedRow);
  if (row) row.classList.add('active');
  $('details').innerHTML =
    `<div class="kv"><span>线索线</span><span>#${index}</span>` +
    `<span>雷数</span><span class="num">${line.count}</span>` +
    `<span>覆盖格</span><span>${line.ids.length} 个</span>` +
    `<span>锚点</span><span>${line.x.toFixed(2)}, ${line.y.toFixed(2)}</span>` +
    `<span>旋转</span><span>${line.rotation.toFixed(2)}°</span>` +
    `<span>BENT</span><span>${line.bent ? '是' : '否'}</span></div>` +
    `<div class="chips">${line.ids.map((id) => `<button class="chip" data-tile="${esc(id)}">${esc(id)}</button>`).join('')}</div>`;
}

function selectGroup(index) {
  clearHighlight();
  const group = payload.groups[index];
  selectedRow = `group-${index}`;
  highlight(group.ids, 'group');
  const row = $(selectedRow);
  if (row) row.classList.add('active');
  $('details').innerHTML =
    `<div class="kv"><span>颜色组</span><span>${esc(group.color)}${group.isDark ? ' (dark)' : ''}</span>` +
    `<span>雷数</span><span class="num">${group.count}</span>` +
    `<span>覆盖格</span><span>${group.ids.length} 个</span></div>` +
    `<div class="chips">${group.ids.map((id) => `<button class="chip" data-tile="${esc(id)}">${esc(id)}</button>`).join('')}</div>`;
}

function renderDetails(item, neighbors) {
  const tile = item.data;
  const group = tile.group >= 0 ? payload.groups[tile.group] : null;
  const lines = payload.lines.filter((line) => line.ids.includes(tile.id));
  const vertices = tile.poly.map(([x, y]) => `(${x.toFixed(3)}, ${y.toFixed(3)})`).join('\n');
  $('details').innerHTML =
    `<div class="kv">` +
    `<span>格子 ID</span><span>${esc(tile.id)}</span>` +
    `<span>源 POS</span><span>${tile.pos[0].toFixed(3)}, ${tile.pos[1].toFixed(3)}</span>` +
    `<span>局部顶点</span><span>${tile.local.length} 个</span>` +
    `<span>棋盘顶点</span><span>${tile.poly.length} 个</span>` +
    `<span>颜色组</span><span>${group ? esc(group.color) + (group.isDark ? ' (dark)' : '') : '未分组'}</span>` +
    `<span>状态</span><span>${tile.revealed ? 'REVEALED' : '未翻开'}${tile.secret ? ' / SECRET' : ''}${tile.small ? ' / SMALL_TILE' : ''}</span>` +
    `<span>开局线索</span><span>${tile.clue === null ? '—' : tile.clue}</span>` +
    `<span>线索线</span><span>${lines.length ? lines.map((line) => `#${line.index}`).join(', ') : '无'}</span>` +
    `</div>` +
    `<div>EDGES 邻居 (${neighbors.length})</div>` +
    `<div class="chips">${neighbors.length ? neighbors.map((id) => `<button class="chip" data-tile="${esc(id)}">${esc(id)}</button>`).join('') : '<span class="hint">无</span>'}</div>` +
    `<pre>${esc(vertices)}</pre>`;
}

// ---- 事件 ---------------------------------------------------------------

function sourcePoint(event) {
  const point = new DOMPoint(event.clientX, event.clientY);
  const local = point.matrixTransform(viewport.getScreenCTM().inverse());
  return { x: local.x, y: local.y };
}

board.addEventListener('mousemove', (event) => {
  const { x, y } = sourcePoint(event);
  const hit = hitTest(x, y);
  const renderedX = transform.tx + transform.scale * x;
  const renderedY = transform.ty + transform.scale * y;
  $('status').innerHTML =
    `<b>源坐标 (文件)</b>  x=${x.toFixed(2)}  y=${y.toFixed(2)}\n` +
    `<b>渲染坐标 (px)</b>  x=${renderedX.toFixed(1)}  y=${renderedY.toFixed(1)}\n` +
    `<b>命中</b>  ${hit ? '格子 ' + esc(hit.id) : '格间空隙（无命中）'}`;
});

board.addEventListener('click', (event) => {
  const target = event.target.closest('[data-tile]');
  if (target) {
    selectTile(target.getAttribute('data-tile'));
  } else {
    clearHighlight();
    selectedRow = null;
    $('details').innerHTML = '点击任意多边形查看 ID、源坐标、顶点与 EDGES 邻居。';
  }
});

document.addEventListener('click', (event) => {
  const chip = event.target.closest('.chip');
  if (chip) selectTile(chip.getAttribute('data-tile'));
});

document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    clearHighlight();
    $('details').textContent = '';
  }
});

$('opt-ids').addEventListener('change', (event) => document.body.classList.toggle('show-ids', event.target.checked));
$('opt-vertices').addEventListener('change', (event) => document.body.classList.toggle('show-vertices', event.target.checked));
$('opt-answers').addEventListener('change', (event) => {
  document.body.classList.toggle('show-answers', event.target.checked);
  $('h-answers').textContent = event.target.checked ? '答案层已开启' : '答案层可用（默认关闭）';
  $('h-answers').classList.toggle('on', event.target.checked);
});

// ---- 侧栏列表 -----------------------------------------------------------

(function buildSidebar() {
  $('h-title').textContent = payload.puzzle.title || '(无标题)';
  $('h-id').textContent = `ID ${payload.puzzle.id}`;
  $('h-tiles').textContent = `${payload.puzzle.tileCount} 格`;
  if (!payload.answers) $('h-answers').textContent = '未生成答案层';
  else $('h-answers').textContent = '答案层可用（默认关闭）';
  if (payload.totalMines !== undefined) {
    $('h-tiles').textContent += ` · 总雷数 ${payload.totalMines}`;
  }
  const answers = $('opt-answers');
  if (!payload.answers) {
    answers.disabled = true;
    answers.parentElement.classList.add('hint');
  }

  const groups = $('groups');
  payload.groups.forEach((group, index) => {
    const button = document.createElement('button');
    button.className = 'rowbtn';
    button.id = `group-${index}`;
    button.innerHTML =
      `<span class="swatch" style="background:${group.fill}"></span>` +
      `<span class="grow">${esc(group.color)}${group.isDark ? ' · dark' : ''}${group.implicit ? ' · 未分组' : ''}</span>` +
      `<span class="hint">${group.ids.length} 格</span>` +
      `<span class="num">${group.count}</span>`;
    button.addEventListener('click', () => selectGroup(index));
    groups.appendChild(button);
  });
  if (!payload.groups.length) groups.innerHTML = '<div class="hint">该关卡没有颜色组。</div>';

  const lines = $('lines');
  payload.lines.forEach((line, index) => {
    const button = document.createElement('button');
    button.className = 'rowbtn';
    button.id = `line-${index}`;
    button.innerHTML =
      `<span class="grow">线 #${index} · ${line.ids.length} 格</span>` +
      (line.bent ? '<span class="badge">BENT</span>' : '') +
      `<span class="num">${line.count}</span>`;
    button.addEventListener('click', () => selectLine(index));
    lines.appendChild(button);
  });
  if (!payload.lines.length) lines.innerHTML = '<div class="hint">该关卡没有线索线。</div>';
})();

fit();
</script>
</body>
</html>
"""


def render_html(puzzle: Puzzle, *, show_answers: bool = False) -> str:
    """生成完整 HTML 文本（单文件，无外部依赖）。"""
    payload = _build_payload(puzzle, show_answers=show_answers)
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return _PAGE.replace("__TITLE__", html.escape(puzzle.title)).replace("__PAYLOAD__", data)


def render_file(
    puzzle_path: str | Path,
    out_path: str | Path | None = None,
    *,
    show_answers: bool = False,
    puzzle: Puzzle | None = None,
) -> Path:
    """解析 ``puzzle_path`` 并写出 HTML，返回输出路径。"""
    if puzzle is None:
        puzzle = load_puzzle(puzzle_path)
    source = Path(puzzle_path)
    if out_path is None:
        suffix = ".answers.html" if show_answers else ".html"
        out_path = Path(__file__).with_name("output") / (source.stem + suffix)
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_html(puzzle, show_answers=show_answers), encoding="utf-8")
    return out_path


__all__ = ["render_file", "render_html"]
