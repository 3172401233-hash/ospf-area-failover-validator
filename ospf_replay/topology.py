"""把离线 LSDB 快照编译为单区域有向加权拓扑。

节点 id 约定：
- 物理路由器直接使用 Router ID；
- 广播网伪节点使用 "DR:<network_lsa_id>"；
- 末梢前缀使用 "STUB:<prefix>"。
接口 down、路由器重启期间的链路不进入拓扑。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .lsa import LSA, NETWORK_LSA, ROUTER_LSA

Edge = Tuple[str, str, int, str]


def pseudo_node(network_lsa_id: str) -> str:
    return "DR:" + network_lsa_id


def stub_node(prefix: str) -> str:
    return "STUB:" + prefix


@dataclass
class Topology:
    area_id: str
    routers: Set[str] = field(default_factory=set)
    abrs: Set[str] = field(default_factory=set)
    edges: List[Edge] = field(default_factory=list)
    stub_prefixes: Dict[str, List[Tuple[str, int]]] = field(default_factory=dict)

    def adjacency(self) -> Dict[str, List[Tuple[str, int, str]]]:
        graph: Dict[str, List[Tuple[str, int, str]]] = {}
        for src, dst, cost, interface in self.edges:
            graph.setdefault(src, []).append((dst, cost, interface))
            graph.setdefault(dst, [])
        return graph


def _interface_active(interface_states: Dict[Tuple[str, str, str], str],
                      router_id: str, area_id: str, interface: Optional[str]) -> bool:
    if not interface:
        return True
    if (router_id, interface) in interface_states:
        return interface_states[(router_id, interface)] == "up"
    return interface_states.get((router_id, area_id, interface), "up") == "up"


def build_topology(area_id: str,
                   lsas: List[LSA],
                   interface_states: Dict[Tuple[str, str, str], str],
                   restarting: Set[str],
                   known_abrs: Set[str] = None,
                   all_area_members: Dict[str, Set[str]] = None) -> Topology:
    topo = Topology(area_id=area_id)
    known_abrs = set(known_abrs or ())
    all_area_members = all_area_members or {}

    router_lsas = [lsa for lsa in lsas
                   if lsa.lsa_type == ROUTER_LSA and lsa.area_id == area_id]
    network_lsas = [lsa for lsa in lsas
                    if lsa.lsa_type == NETWORK_LSA and lsa.area_id == area_id]

    # 收集广播网成员，伪节点链路只在双方 Router-LSA 仍声明时保留。
    transit_members: Dict[str, Set[str]] = {}
    for lsa in network_lsas:
        attached = set(lsa.payload.get("attached_routers", []))
        transit_members[lsa.ls_id] = attached

    router_transit: Dict[str, Set[str]] = {}
    for lsa in router_lsas:
        links = lsa.payload.get("links", [])
        networks = {link["network_lsa_id"] for link in links
                    if link.get("type") == "transit"}
        router_transit[lsa.adv_router] = networks

    p2p_neighbors: Dict[str, Set[str]] = {}
    for lsa in router_lsas:
        peers = {link["neighbor_router"] for link in lsa.payload.get("links", [])
                 if link.get("type") == "p2p"}
        p2p_neighbors[lsa.adv_router] = peers

    for lsa in router_lsas:
        router_id = lsa.adv_router
        if router_id not in restarting:
            topo.routers.add(router_id)
        if router_id not in restarting and (
                router_id in known_abrs or len(all_area_members.get(router_id, ())) > 1):
            topo.abrs.add(router_id)
        if router_id in restarting:
            continue
        for link in lsa.payload.get("links", []):
            interface = link.get("interface")
            if not _interface_active(interface_states, router_id, area_id, interface):
                continue
            metric = int(link["metric"])
            link_type = link.get("type")
            if link_type == "p2p":
                neighbor = link["neighbor_router"]
                if neighbor in restarting:
                    continue
                # 邻接必须双向声明，单边不产生可达性。
                if router_id not in p2p_neighbors.get(neighbor, set()):
                    continue
                neighbor_lsa = next((item for item in router_lsas
                                     if item.adv_router == neighbor), None)
                neighbor_interface = None
                if neighbor_lsa is not None:
                    for peer_link in neighbor_lsa.payload.get("links", []):
                        if peer_link.get("type") == "p2p" \
                                and peer_link.get("neighbor_router") == router_id:
                            neighbor_interface = peer_link.get("interface")
                if not _interface_active(interface_states, neighbor, area_id,
                                         neighbor_interface):
                    continue
                topo.routers.add(neighbor)
                topo.edges.append((router_id, neighbor, metric, interface or ""))
            elif link_type == "transit":
                network_id = link["network_lsa_id"]
                members = transit_members.get(network_id, set())
                if router_id not in members or network_id not in router_transit.get(router_id, set()):
                    continue
                dr = next((n.payload.get("designated_router", n.adv_router)
                           for n in network_lsas if n.ls_id == network_id), None)
                if dr in restarting:
                    continue
                node = pseudo_node(network_id)
                topo.edges.append((router_id, node, metric, interface or ""))
            elif link_type == "stub":
                prefix = link["prefix"]
                topo.stub_prefixes.setdefault(router_id, []).append((prefix, metric))
                node = stub_node(prefix)
                topo.edges.append((router_id, node, metric, interface or ""))

    for lsa in network_lsas:
        dr_router = lsa.payload.get("designated_router", lsa.adv_router)
        if dr_router in restarting:
            continue
        node = pseudo_node(lsa.ls_id)
        interface_map = lsa.payload.get("interfaces", {})
        for member in lsa.payload.get("attached_routers", []):
            if member in restarting:
                continue
            if lsa.ls_id not in router_transit.get(member, set()):
                continue
            interface = interface_map.get(member)
            if not _interface_active(interface_states, member, area_id, interface):
                continue
            # 伪节点到成员的出口代价取成员自身 transit 链路声明的代价。
            member_lsa = next((r for r in router_lsas if r.adv_router == member), None)
            cost = 0
            if member_lsa is not None:
                for link in member_lsa.payload.get("links", []):
                    if link.get("type") == "transit" and link.get("network_lsa_id") == lsa.ls_id:
                        cost = int(link["metric"])
                        break
            topo.edges.append((node, member, cost, interface or ""))

    return topo
