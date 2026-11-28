"""区域内与区域间路由计算。

区域内路由来自 Router-LSA 的 stub 链路；区域间路由来自 Type-3 Summary-LSA，
其通告者必须是本区域内 SPF 可达的 ABR，否则不安装，避免临时黑洞。
"""

from dataclasses import dataclass
from typing import Dict, List, Optional

from .lsa import SUMMARY_LSA
from .spf import dijkstra
from .topology import Topology, stub_node

INTRA_AREA = "intra-area"
INTER_AREA = "inter-area"


@dataclass(frozen=True)
class RouteEntry:
    prefix: str
    route_type: str
    cost: int
    next_hop: Optional[str]
    abr: Optional[str]
    area_id: str


def compute_routes(topo: Topology,
                   summary_lsas: List) -> Dict[str, List[RouteEntry]]:
    """计算区域内每个路由器的路由表（离线数据，不做真实转发）。"""
    tables: Dict[str, List[RouteEntry]] = {}
    summaries = [lsa for lsa in summary_lsas
                 if lsa.lsa_type == SUMMARY_LSA and lsa.area_id == topo.area_id]

    for router in sorted(topo.routers):
        distances, next_hop = dijkstra(topo, router)
        entries: List[RouteEntry] = []

        # 区域内 stub 前缀。
        for owner, prefixes in topo.stub_prefixes.items():
            if owner not in distances:
                continue
            for prefix, stub_metric in prefixes:
                node = stub_node(prefix)
                if node not in distances:
                    continue
                entries.append(RouteEntry(
                    prefix=prefix,
                    route_type=INTRA_AREA,
                    cost=distances[node],
                    next_hop=(None if owner == router else next_hop.get(node)),
                    abr=None,
                    area_id=topo.area_id,
                ))

        # 区域间前缀：只采用本区域可达 ABR 通告的 Type-3 LSA。
        best: Dict[str, RouteEntry] = {}
        for lsa in summaries:
            abr = lsa.adv_router
            if abr not in topo.abrs or abr not in distances:
                continue
            prefix = lsa.payload["prefix"]
            cost = distances[abr] + int(lsa.payload["metric"])
            hop = None if abr == router else next_hop.get(abr, abr)
            candidate = RouteEntry(prefix, INTER_AREA, cost, hop, abr, topo.area_id)
            current = best.get(prefix)
            if (current is None
                    or (candidate.cost, candidate.abr) < (current.cost, current.abr)):
                best[prefix] = candidate
        entries.extend(best.values())
        tables[router] = entries
    return tables
