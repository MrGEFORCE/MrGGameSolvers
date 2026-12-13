"""阶段 2C：把单步求解时记下的来源整理成界面依据。

求解器在 ``solve_round(explain=True)`` 里已经把**本次实际使用**的原始约束、传播规则、
整数模型行与强制变量记进 ``RoundResult.explain``。这里只做格式转换：

- 不重新求解、不做假设回溯、不最小化、不调用 ``verify_with_puzzle``；
- 不读取隐藏答案；所有格子、原值与剩余数都来自冻结观察；
- 同轮其他动作共用同一份记录，切换动作只换目标与高亮。

返回结构与 :func:`tametsi.live.evidence.build_evidence` 兼容（``constraints`` /
``highlight`` / ``mode`` / ``action``），因此侧栏、点选高亮和截图逻辑可以直接复用。
"""

from __future__ import annotations

from ..pos_det import Puzzle
from ..solver.model import Action, Observation

#: 浏览依据的调用计数：转换本身必须为 0 次求解、0 次复证。
BROWSE_SOLVES = 0
BROWSE_VERIFIES = 0


def recorded_view(
    puzzle: Puzzle | None,
    observation: Observation,
    action: Action,
    explanation: dict,
    *,
    action_id: str | None = None,
    batch_id: str | None = None,
    proof_id: str | None = None,
    hud: dict | None = None,
) -> dict:
    """把一份 ``RoundResult.explain`` 转成某个动作的依据视图。"""
    hud = hud or {}
    constraints = []
    for record in explanation.get("constraints") or ():
        item = dict(record)
        raw_hud = hud.get(item["id"])
        # 原始线索（观察里的数）与 HUD 原始读数分开：HUD 只覆盖 total/color 行。
        item["visible"] = None if raw_hud is None else int(raw_hud)
        constraints.append(item)
    by_id = {item["id"]: item for item in constraints}
    rounds = list((explanation.get("propagation") or {}).get("rounds") or ())
    derivation = (explanation.get("propagation") or {}).get("derivation") or {}
    model = explanation.get("model")
    target = action.tile_id
    target_state = "safe" if action.kind.proves_safe else "mine"

    chain = []
    if target in derivation:
        # 按实际被扣除的格子追踪来源，不能把求解顺序靠前的独立规则当成前提。
        needed = {int(derivation[target])}
        for index in range(max(needed), -1, -1):
            if index in needed:
                for tile in rounds[index]["known_removed"]:
                    if tile in derivation and int(derivation[tile]) < index:
                        needed.add(int(derivation[tile]))
        chain = [rounds[i] for i in sorted(needed)]
        rows = chain
        model = None
        source_label = f"第 {chain[-1]['round']} 轮 · 传播（{chain[-1]['rule']}）"
    elif model:
        rows = model.get("rows") or ()
        source_label = f"整数模型（{len(model.get('variables') or ())} 个变量，{len(model.get('rows') or ())} 行）"
    else:
        rows = ()
        source_label = "没有可用记录"

    # 展示规则触发时或整数模型输入时的等式，不能把结论再扣作已知条件。
    used = {cid: row for row in rows for cid in row.get("constraint_ids", ())}
    used_ids = list(used)
    constraints = [by_id[cid] for cid in used_ids if cid in by_id]
    for item in constraints:
        row = used[item["id"]]
        variables = set(row["scope"])
        item["unknown"] = sorted(variables)
        item["known_mines"] = sorted(set(item["known_mines"]) - variables)
        safe = set(item["known_safe"]) - variables
        item["known_safe"] = sorted(safe)
        item["opened"] = sorted(safe.intersection(observation.open_clues))
        item["inferred_safe"] = sorted(safe.difference(observation.open_clues))
        item["remaining"] = row["count"]
    inference = sorted({tile for row in rows for tile in row["scope"]})
    premises = sorted({tile for item in constraints
                       for tile in item["known_safe"] + item["known_mines"]})

    numbers = [
        {
            "constraint_id": constraint_id,
            "tile_id": by_id[constraint_id]["id"].split(":", 1)[1],
            "value": by_id[constraint_id].get("original"),
        }
        for constraint_id in used_ids
        if constraint_id in by_id and by_id[constraint_id].get("kind") == "number"
    ]
    clues = [
        {
            "constraint_id": constraint_id,
            "kind": by_id[constraint_id].get("kind"),
            "label": by_id[constraint_id].get("label"),
        }
        for constraint_id in used_ids
        if constraint_id in by_id and by_id[constraint_id].get("kind") != "number"
    ]

    known_mines = set(observation.confirmed_mines)
    known_safe = set(observation.open_clues)
    for entry in chain:
        for item in entry.get("assigned") or ():
            if item["state"] == "mine":
                known_mines.add(item["tile_id"])
            else:
                known_safe.add(item["tile_id"])
    for item in explanation.get("exact") or ():
        if item.get("state") == "mine":
            known_mines.add(item["tile_id"])
        else:
            known_safe.add(item["tile_id"])

    covered = []
    for tile in sorted(set(inference) | set(premises) | {target}):
        if tile == target:
            role = "target"
        elif tile in known_mines:
            role = "known-mine"
        elif tile in known_safe:
            role = "known-safe"
        else:
            role = "unknown"
        covered.append({"tile_id": tile, "role": role})

    return {
        "version": 1,
        "source": "solve",
        "mode": "recorded",
        "action": {"kind": action.kind.value, "tile_id": target},
        "target_state": target_state,
        "action_id": action_id,
        "batch_id": batch_id,
        "proof_id": proof_id,
        "source_label": source_label,
        "steps": chain,
        "model": model,
        "constraints": constraints,
        "recorded": explanation,
        "highlight": {
            "target": {"tile_id": target},
            "number_tiles": numbers,
            "clues": clues,
            "covered": covered,
            "inference": inference,
            "premises": premises,
            "reference": [],
        },
        "verification": None,
    }
