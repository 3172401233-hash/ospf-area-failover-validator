"""ABR 故障与重启场景：失踪路由、SPF 重算范围、黑洞不变量。"""

import unittest

from ospf_replay.lsa import (
    INITIAL_SEQUENCE,
    LSAEvent,
    InterfaceEvent,
    RestartEvent,
    router_lsa,
    summary_lsa,
)
from ospf_replay.replay import Replayer
from ospf_replay.recovery import RecoveryPlanner
from ospf_replay.routes import INTER_AREA

from .scenario import (
    AREA0,
    AREA1,
    AREA2,
    P1,
    P3,
    P4,
    base_lsas,
    seed_all,
)


def build_replayer():
    replayer = Replayer([AREA0, AREA1, AREA2],
                        expected_inter_area={"R3": {P4}, "R4": {P3, P1}})
    seed_all(replayer, base_lsas())
    return replayer


class ABRFailureTest(unittest.TestCase):
    def test_initial_topology_converges_without_blackhole(self):
        replayer = build_replayer()
        results = replayer.run()
        first = results[0]
        self.assertEqual(first.violations, [])
        route = first.route("R3", P4)
        self.assertIsNotNone(route)
        self.assertEqual(route.route_type, INTER_AREA)
        self.assertEqual(route.abr, "R1")
        # R3 -> R1 (10) + R1 -> R4 方向骨干/区域代价由 Summary metric 叠加。
        self.assertEqual(route.cost, 10 + 28)
        self.assertEqual(first.route("R4", P3).abr, "R2")

    def test_abr_restart_withdraws_and_restores_routes(self):
        replayer = build_replayer()
        # tick 1：R1 重启，tick 3 恢复；期间 R1 所有链路不可用。
        replayer.add_restart_event(RestartEvent(1, "R1", 3))
        # tick 2：R3 重新通告自身 Router-LSA，但 R1 仍在重启窗口。
        replayer.add_lsa_event(LSAEvent(
            2, router_lsa("R3", AREA1, [
                {"type": "p2p", "interface": "eth0", "neighbor_router": "R1", "metric": 10},
                {"type": "stub", "interface": "lo0", "prefix": P3, "metric": 3},
            ], INITIAL_SEQUENCE + 1)))
        # tick 3：R1 恢复并刷新区域 1 的 Router-LSA 与 Summary-LSA。
        replayer.add_lsa_event(LSAEvent(
            3, router_lsa("R1", AREA1, [
                {"type": "p2p", "interface": "a1eth", "neighbor_router": "R3", "metric": 10},
            ], INITIAL_SEQUENCE + 1)))
        replayer.add_lsa_event(LSAEvent(
            3, summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE + 1)))

        results = replayer.run()
        by_tick = {item.tick: item for item in results}

        # 重启窗口内 R3 失去经 R1 的区域间路由，且 R1 不参与 SPF。
        failure = by_tick[2]
        self.assertIn("R1", failure.restarting)
        missing_prefixes = {(item.router_id, item.prefix) for item in failure.missing}
        self.assertIn(("R3", P4), missing_prefixes)
        self.assertNotIn(("R1", P3), missing_prefixes)
        for scope in failure.spf_scopes:
            self.assertNotIn("R1", scope.roots)
        self.assertEqual(failure.violations, [])

        # 恢复后路由重新安装，全程无黑洞。
        recovered = by_tick[3]
        self.assertEqual(recovered.route("R3", P4).abr, "R1")
        for item in results:
            self.assertEqual(item.violations, [], "tick %d 出现下一跳不可达" % item.tick)

    def test_interface_down_limits_spf_scope_to_affected_area(self):
        replayer = build_replayer()
        replayer.add_interface_event(
            InterfaceEvent(1, "R1", AREA1, "a1eth", "down"))
        results = replayer.run()
        failure = results[1]
        recomputed = {scope.area_id for scope in failure.spf_scopes}
        self.assertEqual(recomputed, {AREA1})
        self.assertTrue(any(
            item.router_id == "R3" and item.prefix == P4 for item in failure.missing))
        # 区域 0/2 的路由不受影响。
        self.assertIsNotNone(failure.route("R4", P3))
        self.assertEqual(failure.violations, [])

    def test_recovery_plan_ordering_and_blocked_install(self):
        replayer = build_replayer()
        replayer.add_restart_event(RestartEvent(1, "R1", 3))
        results = replayer.run()
        planner = RecoveryPlanner(replayer)
        steps = planner.plan(2, results)
        actions = [step.action for step in steps]

        self.assertIn("router-restart-complete", actions)
        self.assertLess(actions.index("router-restart-complete"),
                        actions.index("spf-recompute"))
        self.assertLess(actions.index("spf-recompute"),
                        actions.index("withdraw-old-nexthop"))
        # 故障当片 R1 不可达，依赖它的路由安装必须被阻塞而非制造黑洞。
        blocked = [step for step in steps if step.blocked]
        self.assertTrue(blocked)
        for step in blocked:
            self.assertEqual(step.action, "route-install-blocked")


if __name__ == "__main__":
    unittest.main()
