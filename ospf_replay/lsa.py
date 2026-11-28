"""OSPF LSA 数据模型与外部输入事件。

仅对离线快照建模，字段为标准 OSPF LSA 头部（type / ls_id / adv_router /
sequence / age）加一个与协议细节无关的最小 payload。
"""

from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple

ROUTER_LSA = 1
NETWORK_LSA = 2
SUMMARY_LSA = 3

MAX_AGE = 3600
INITIAL_SEQUENCE = 0x80000001

LsaKey = Tuple[int, str, str]


@dataclass(frozen=True)
class LSA:
    """一条离线 LSA 快照。

    payload 约定：
    - Router-LSA: {"links": [{"type": "p2p|transit|stub", "interface": str,
      "neighbor_router": str, "network_lsa_id": str, "prefix": str,
      "metric": int}]}
    - Network-LSA: {"designated_router": str, "attached_routers": [str],
      "prefix": str, "interfaces": {router_id: interface}}
    - Summary-LSA: {"prefix": str, "metric": int}
    """

    lsa_type: int
    ls_id: str
    adv_router: str
    sequence: int
    age: int
    area_id: str
    payload: Dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> LsaKey:
        return (self.lsa_type, self.ls_id, self.adv_router)

    def is_maxage(self) -> bool:
        return self.age >= MAX_AGE


@dataclass(frozen=True)
class LSAEvent:
    """某个时间片到达的离线 LSA 通告（含 MaxAge 撤销）。"""

    tick: int
    lsa: LSA


@dataclass(frozen=True)
class InterfaceEvent:
    """离线接口状态变化。state 取值为 "up" 或 "down"。"""

    tick: int
    router_id: str
    area_id: str
    interface: str
    state: str


@dataclass(frozen=True)
class RestartEvent:
    """路由器重启：从 tick 起进入重启，restart_until（不含）恢复。"""

    tick: int
    router_id: str
    restart_until: int


def router_lsa(router_id: str, area_id: str, links: List[Dict[str, Any]],
               sequence: int = INITIAL_SEQUENCE, age: int = 0) -> LSA:
    return LSA(ROUTER_LSA, router_id, router_id, sequence, age, area_id,
               {"links": links})


def network_lsa(ls_id: str, dr_router: str, area_id: str,
                attached_routers: List[str], prefix: str,
                interfaces: Dict[str, str] = None,
                sequence: int = INITIAL_SEQUENCE, age: int = 0) -> LSA:
    return LSA(NETWORK_LSA, ls_id, dr_router, sequence, age, area_id,
               {"designated_router": dr_router,
                "attached_routers": list(attached_routers),
                "prefix": prefix,
                "interfaces": interfaces or {}})


def summary_lsa(prefix: str, adv_router: str, area_id: str, metric: int,
                sequence: int = INITIAL_SEQUENCE, age: int = 0) -> LSA:
    return LSA(SUMMARY_LSA, prefix, adv_router, sequence, age, area_id,
               {"prefix": prefix, "metric": metric})
