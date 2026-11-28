"""单区域 SPF（Dijkstra）最短路径计算。"""

import heapq
from typing import Dict, List, Optional, Tuple

from .topology import Topology


def dijkstra(topo: Topology, root: str) -> Tuple[Dict[str, int], Dict[str, str]]:
    """返回 root 到各节点的最小代价与下一跳。

    代价相同按邻居节点 id 字典序打破平局，保证回放结果确定、可测试。
    """
    graph = topo.adjacency()
    distances: Dict[str, int] = {root: 0}
    next_hop: Dict[str, str] = {}
    queue: List[Tuple[int, str]] = [(0, root)]
    visited = set()

    while queue:
        distance, node = heapq.heappop(queue)
        if node in visited:
            continue
        visited.add(node)
        for neighbor, cost, _interface in sorted(graph.get(node, []), key=lambda item: item[0]):
            if neighbor in visited:
                continue
            candidate = distance + cost
            current = distances.get(neighbor)
            if current is None or candidate < current:
                distances[neighbor] = candidate
                # 直连邻居的下一跳是邻居自身；远端节点沿用当前节点的下一跳。
                next_hop[neighbor] = neighbor if node == root else next_hop[node]
                heapq.heappush(queue, (candidate, neighbor))
            elif current is not None and candidate == current:
                existing_hop = next_hop.get(neighbor, neighbor)
                new_hop = neighbor if node == root else next_hop[node]
                if new_hop < existing_hop:
                    next_hop[neighbor] = new_hop
    return distances, next_hop


def next_hop_of(next_hop: Dict[str, str], node: str, root: str) -> Optional[str]:
    if node == root:
        return None
    return next_hop.get(node)


def run_area_spf(topo: Topology) -> Dict[str, Tuple[Dict[str, int], Dict[str, str]]]:
    """对区域内每个物理路由器各跑一次 SPF。"""
    return {router: dijkstra(topo, router) for router in sorted(topo.routers)}
