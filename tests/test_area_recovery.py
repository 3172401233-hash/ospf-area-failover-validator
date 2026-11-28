"""区域恢复场景：区域隔离后的恢复顺序与 make-before-break 切换。"""

import unittest

from ospf_replay.lsa import (
    INITIAL_SEQUENCE,
    InterfaceEvent,
    LSAEvent,
    router_lsa,
    summary_lsa,
)
from ospf_replay.replay import Replayer
from ospf_replay.recovery import RecoveryPlanner

from .scenario import AREA0, AREA1, AREA2, P4, base_lsas, seed_all


class AreaRecoveryTest(unittest.TestCase):
    def test_area_isolation_and_recovery_sequence(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        # R1 的区域 1 接口 down，区域 1 被隔离。
        replayer.add_interface_event(
            InterfaceEvent(1, "R1", AREA1, "a1eth", "down"))
        # tick 3 接口恢复并刷新 LSA。
        replayer.add_interface_event(
            InterfaceEvent(3, "R1", AREA1, "a1eth", "up"))
        replayer.add_lsa_event(LSAEvent(
            3, router_lsa("R1", AREA1, [
                {"type": "p2p", "interface": "a1eth",
                 "neighbor_router": "R3", "metric": 10},
            ], INITIAL_SEQUENCE + 1)))
        replayer.add_lsa_event(LSAEvent(
            3, summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE + 1)))

        results = replayer.run()
        by_tick = {item.tick: item for item in results}
        self.assertIsNone(by_tick[2].route("R3", P4))
        self.assertEqual(by_tick[2].violations, [])

        recovered = by_tick[3]
        self.assertIsNotNone(recovered.route("R3", P4))
        self.assertEqual(recovered.violations, [])
        for item in results:
            self.assertEqual(item.violations, [])

        planner = RecoveryPlanner(replayer)
        steps = planner.plan(2, results)
        actions = [step.action for step in steps]
        self.assertLess(actions.index("interface-up"),
                        actions.index("adjacency-resync"))
        self.assertLess(actions.index("adjacency-resync"),
                        actions.index("lsa-refresh"))
        self.assertLess(actions.index("lsa-refresh"),
                        actions.index("spf-recompute"))
        self.assertLess(actions.index("spf-recompute"),
                        actions.index("withdraw-old-nexthop"))

    def test_backbone_recomputed_before_non_backbone(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        replayer.add_interface_event(
            InterfaceEvent(1, "R1", AREA1, "a1eth", "down"))
        results = replayer.run()
        planner = RecoveryPlanner(replayer)
        steps = planner.plan(1, results)
        spf_areas = [step.target for step in steps if step.action == "spf-recompute"]
        self.assertEqual(spf_areas[0], AREA0 if AREA0 in spf_areas else spf_areas[0])
        self.assertEqual(spf_areas, sorted(spf_areas, key=lambda area: (area != "0", area)))

    def test_make_before_break_blocks_blackhole_switch(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        replayer.add_interface_event(
            InterfaceEvent(1, "R1", AREA1, "a1eth", "down"))
        results = replayer.run()
        planner = RecoveryPlanner(replayer)

        # R3 在隔离状态下没有任何可达 ABR，切换必须被阻塞。
        blocked = planner.plan_switch("R3", P4, "R1", "R2", results[1])
        self.assertTrue(blocked[0].blocked)
        self.assertEqual([step.action for step in blocked], ["verify-new-nexthop"])

        # 恢复后经 R1 的新下一跳可达，才允许安装新路由再撤销旧路由。
        safe = planner.plan_switch("R3", P4, "R2", "R1", results[0])
        self.assertFalse(safe[0].blocked)
        self.assertEqual([step.action for step in safe],
                         ["verify-new-nexthop", "install-new-route", "withdraw-old-route"])

    def test_no_tick_installs_unreachable_nexthop(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        replayer.add_interface_event(
            InterfaceEvent(1, "R1", AREA1, "a1eth", "down"))
        replayer.add_interface_event(
            InterfaceEvent(2, "R1", AREA1, "a1eth", "up"))
        results = replayer.run()
        for item in results:
            for entry in item.routes.get("R3", []):
                if entry.next_hop is not None:
                    self.assertEqual(entry.next_hop, "R1")
            self.assertEqual(item.violations, [])


if __name__ == "__main__":
    unittest.main()
