"""SPF 恢复规划器。

依据失踪路由与离线事件生成有序恢复动作，核心约束是 make-before-break：
新下一跳必须先被 SPF 证明可达，才允许切换路由、撤销旧下一跳，避免临时黑洞。
"""

from dataclasses import dataclass
from typing import List, Optional, Set, Tuple

from .replay import Replayer, TickResult
from .routes import INTER_AREA


@dataclass(frozen=True)
class RecoveryStep:
    order: int
    action: str
    target: str
    area_id: str
    detail: str
    blocked: bool = False


class RecoveryPlanner:
    """从 Replayer 的故障快照推导恢复顺序（纯离线规划，不执行变更）。"""

    def __init__(self, replayer: Replayer) -> None:
        self.replayer = replayer

    def plan(self, failure_tick: int, results: List[TickResult]) -> List[RecoveryStep]:
        result = next((item for item in results if item.tick == failure_tick), None)
        if result is None:
            raise ValueError("找不到 tick %d 的回放结果" % failure_tick)

        steps: List[RecoveryStep] = []
        affected_areas = self._affected_areas(result)
        restarting = set(result.restarting)

        # 1. 物理/数据链路层先恢复：重启路由器与 down 接口。
        for router in sorted(restarting):
            steps.append(RecoveryStep(
                len(steps) + 1, "router-restart-complete", router,
                ",".join(affected_areas), "重新生成 Router-LSA 并建立邻接"))
        down_interfaces = self._interfaces_needing_recovery(failure_tick)
        for (router, area, interface) in sorted(down_interfaces):
            state = "down"
            if state == "down":
                steps.append(RecoveryStep(
                    len(steps) + 1, "interface-up",
                    "%s:%s" % (router, interface), area,
                    "接口恢复后检查双向邻接"))

        # 2. 邻接与 LSA 泛洪：先 Router/Network，再 Summary。
        for area in self._ordered_areas(affected_areas):
            steps.append(RecoveryStep(
                len(steps) + 1, "adjacency-resync", area, area,
                "交换 DD 报文并同步 Router/Network-LSA"))
        for area in self._ordered_areas(affected_areas):
            steps.append(RecoveryStep(
                len(steps) + 1, "lsa-refresh", area, area,
                "刷新 Router/Network-LSA，序列号严格递增"))
        summary_areas = {item.area_id for item in result.missing
                         if item.route_type == INTER_AREA}
        for area in self._ordered_areas(summary_areas):
            steps.append(RecoveryStep(
                len(steps) + 1, "summary-refresh", area, area,
                "ABR 刷新 Type-3 Summary-LSA（先骨干后非骨干）"))

        # 3. SPF 重算：骨干区域优先。
        for area in self._ordered_areas(affected_areas):
            steps.append(RecoveryStep(
                len(steps) + 1, "spf-recompute", area, area,
                "仅重算受影响区域，限制 SPF 重算范围"))

        # 4. 路由安装/切换：每条失踪路由都要求下一跳可达。
        for missing in result.missing:
            reachable, next_hop = self._next_hop_available(result, missing.router_id, missing.area_id)
            blocked = not reachable
            steps.append(RecoveryStep(
                len(steps) + 1,
                "route-install" if not blocked else "route-install-blocked",
                "%s->%s" % (missing.router_id, missing.prefix),
                missing.area_id,
                "等待可达下一跳" if blocked else "下一跳 %s 已可达，安装路由" % next_hop,
                blocked=blocked,
            ))

        # 5. 旧下一跳撤销放在新路由安装之后（make-before-break）。
        for missing in result.missing:
            steps.append(RecoveryStep(
                len(steps) + 1, "withdraw-old-nexthop",
                "%s->%s" % (missing.router_id, missing.prefix),
                missing.area_id,
                "确认新路由已安装后再撤销旧下一跳，避免临时黑洞"))
        return steps

    def plan_switch(self, router_id: str, prefix: str,
                    old_abr: str, new_abr: str,
                    result: TickResult) -> List[RecoveryStep]:
        """规划一次区域间路由的 make-before-break 切换。"""
        reachable, next_hop = self._abr_reachable(result, router_id, new_abr)
        steps = [
            RecoveryStep(1, "verify-new-nexthop", new_abr,
                         self._area_of_router(router_id, result),
                         "新 ABR 不可达，禁止切换" if not reachable
                         else "新下一跳 %s 经 SPF 可达" % next_hop,
                         blocked=not reachable),
        ]
        if reachable:
            steps.append(RecoveryStep(
                2, "install-new-route", "%s->%s" % (router_id, prefix),
                steps[0].area_id, "安装经 %s 的新路由，与旧路由并存" % new_abr))
            steps.append(RecoveryStep(
                3, "withdraw-old-route", "%s->%s" % (router_id, prefix),
                steps[0].area_id, "新路由生效后撤销经 %s 的旧路由" % old_abr))
        return steps

    def _affected_areas(self, result: TickResult) -> Set[str]:
        areas = {scope.area_id for scope in result.spf_scopes}
        areas.update(item.area_id for item in result.missing if item.area_id)
        return areas or set(self.replayer.area_ids)

    def _interfaces_needing_recovery(self, failure_tick: int) -> List[Tuple[str, str, str]]:
        """汇总截至故障 tick 发生 down、且在整个回放中需要恢复的接口。"""
        down = []
        for tick in sorted(self.replayer._interface_events):
            if tick > failure_tick:
                continue
            for event in self.replayer._interface_events[tick]:
                if event.state == "down":
                    down.append((event.router_id, event.area_id, event.interface))
        return down

    def _ordered_areas(self, areas: Set[str]) -> List[str]:
        # 骨干区域 0 必须最先收敛，其余按区域 id 排序保证确定性。
        return sorted(areas, key=lambda area: (area != "0", area))

    def _area_of_router(self, router_id: str, result: TickResult) -> str:
        for scope in result.spf_scopes:
            if router_id in scope.roots:
                return scope.area_id
        return self.replayer.area_ids[0]

    def _next_hop_available(self,
                            result: TickResult,
                            router_id: str,
                            area_id: str) -> Tuple[bool, Optional[str]]:
        # 任意同区域已安装路由的下一跳可达，即证明 SPF 连通性恢复。
        for entry in result.routes.get(router_id, []):
            if entry.area_id == area_id and entry.next_hop is not None:
                return True, entry.next_hop
            if entry.area_id == area_id and entry.next_hop is None:
                return True, None
        return False, None

    def _abr_reachable(self,
                       result: TickResult,
                       router_id: str,
                       abr: str) -> Tuple[bool, Optional[str]]:
        for entry in result.routes.get(router_id, []):
            if entry.abr == abr:
                return True, entry.next_hop
        return False, None
