"""SPF 与拓扑编译：广播网伪节点、平局打破、接口 down 双向剔除。"""

import unittest

from ospf_replay.lsa import InterfaceEvent, router_lsa
from ospf_replay.replay import Replayer
from ospf_replay.spf import dijkstra
from ospf_replay.topology import build_topology, pseudo_node

from .scenario import AREA0, base_lsas, seed_all


class SpfTopologyTest(unittest.TestCase):
    def test_transit_network_pseudo_node_path(self):
        replayer = Replayer([AREA0])
        seed_all(replayer, [lsa for lsa in base_lsas() if lsa.area_id == AREA0])
        topo = build_topology(AREA0, replayer.lsdb.area(AREA0).all_lsas(),
                              {}, set())
        distances, next_hop = dijkstra(topo, "R1")
        # R1 与 R2 同时存在 p2p(代价5) 与 transit(代价2+2) 两条路径，取更短。
        self.assertEqual(distances["R2"], 4)
        self.assertEqual(next_hop["R2"], pseudo_node("N0"))

    def test_deterministic_tie_break(self):
        r1 = router_lsa("R1", AREA0, [
            {"type": "p2p", "interface": "a", "neighbor_router": "R2", "metric": 5},
            {"type": "p2p", "interface": "b", "neighbor_router": "R3", "metric": 5},
        ])
        r2 = router_lsa("R2", AREA0, [
            {"type": "p2p", "interface": "a", "neighbor_router": "R1", "metric": 5},
        ])
        r3 = router_lsa("R3", AREA0, [
            {"type": "p2p", "interface": "b", "neighbor_router": "R1", "metric": 5},
        ])
        replayer = Replayer([AREA0])
        for lsa in (r1, r2, r3):
            replayer.seed(lsa)
        topo = build_topology(AREA0, replayer.lsdb.area(AREA0).all_lsas(),
                              {}, set())
        _, next_hop = dijkstra(topo, "R1")
        self.assertEqual(next_hop["R2"], "R2")
        self.assertEqual(next_hop["R3"], "R3")

    def test_interface_down_removes_both_directions(self):
        replayer = Replayer([AREA0])
        seed_all(replayer, [lsa for lsa in base_lsas() if lsa.area_id == AREA0])
        replayer.add_interface_event(InterfaceEvent(1, "R1", AREA0, "eth1", "down"))
        results = replayer.run()
        topo = build_topology(AREA0, replayer.lsdb.area(AREA0).all_lsas(),
                              replayer.interface_states, set())
        transit_edges = [edge for edge in topo.edges if pseudo_node("N0") in edge[:2]]
        # R1 侧 transit 链路被剔除，R2 侧保留，伪节点不再连通 R1。
        self.assertTrue(all("R1" not in edge[:2] for edge in transit_edges))
        self.assertTrue(any(edge[0] == "R2" for edge in transit_edges))
        # p2p 链路仍在，R2 仍可达，但只剩代价 5 的路径。
        distances, _ = dijkstra(topo, "R1")
        self.assertEqual(distances["R2"], 5)
        self.assertEqual(results[1].violations, [])


if __name__ == "__main__":
    unittest.main()
