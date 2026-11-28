"""OSPF LSDB 离线回放器与 SPF 恢复规划器。

本包只处理离线链路状态快照，不与任何真实路由器、网络或协议栈通信。
"""

from .lsa import LSA, LSAEvent, InterfaceEvent, RestartEvent, MAX_AGE, ROUTER_LSA, NETWORK_LSA, SUMMARY_LSA
from .lsdb import LSDB, UpdateOutcome
from .topology import build_topology, Topology
from .spf import dijkstra, next_hop_of
from .routes import RouteEntry, compute_routes
from .replay import Replayer, TickResult, MissingRoute, RecomputeScope, BlackholeViolation
from .recovery import RecoveryPlanner, RecoveryStep

__all__ = [
    "LSA",
    "LSAEvent",
    "InterfaceEvent",
    "RestartEvent",
    "MAX_AGE",
    "ROUTER_LSA",
    "NETWORK_LSA",
    "SUMMARY_LSA",
    "LSDB",
    "UpdateOutcome",
    "build_topology",
    "Topology",
    "dijkstra",
    "next_hop_of",
    "RouteEntry",
    "compute_routes",
    "Replayer",
    "TickResult",
    "MissingRoute",
    "RecomputeScope",
    "BlackholeViolation",
    "RecoveryPlanner",
    "RecoveryStep",
]
