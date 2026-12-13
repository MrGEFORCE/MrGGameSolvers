"""Tametsi 数据源无关的无猜求解接口。"""

from .deduction import STRATEGIES, STRATEGY_COMPLETE, STRATEGY_LEGACY, solve_round
from .evidence import build_evidence, constraint_catalog, verify_evidence
from .model import Action, ActionKind, BoardTopology, Observation, RoundResult, RoundStatus
from .replay import AdapterError, BoardAdapter, ReplayResult, RoundEvent, run_replay

__all__ = [
    "Action", "ActionKind", "AdapterError", "BoardAdapter", "BoardTopology", "Observation",
    "ReplayResult", "RoundEvent", "RoundResult", "RoundStatus", "STRATEGIES",
    "STRATEGY_COMPLETE", "STRATEGY_LEGACY", "build_evidence", "constraint_catalog",
    "run_replay", "solve_round", "verify_evidence",
]
