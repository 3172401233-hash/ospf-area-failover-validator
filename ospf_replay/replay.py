"""LSDB 时间片回放器。

每个时间片依次执行：LSA 老化 -> 接口/重启/LSA 事件 -> 受影响区域拓扑重建
-> SPF 重算 -> 路由安装 -> 失踪路由与黑洞校验。输出每片的完整快照。
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .lsa import (
    LSA,
    LSAEvent,
    InterfaceEvent,
    RestartEvent,
    ROUTER_LSA,
    SUMMARY_LSA,
)
from .lsdb import LSDB
from .routes import RouteEntry, compute_routes, INTRA_AREA, INTER_AREA
from .spf import dijkstra
from .topology import build_topology


@dataclass(frozen=True)
class RecomputeScope:
    area_id: str
    roots: Tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class MissingRoute:
    router_id: str
    prefix: str
    route_type: str
    area_id: str
    reason: str


@dataclass(frozen=True)
class BlackholeViolation:
    router_id: str
    prefix: str
    next_hop: str
    area_id: str


@dataclass
class TickResult:
    tick: int
    routes: Dict[str, List[RouteEntry]]
    spf_scopes: List[RecomputeScope]
    missing: List[MissingRoute]
    violations: List[BlackholeViolation]
    rejected_lsas: List[LSA]
    restarting: Tuple[str, ...]

    def route(self, router_id: str, prefix: str) -> Optional[RouteEntry]:
        for entry in self.routes.get(router_id, []):
            if entry.prefix == prefix:
                return entry
        return None


@dataclass
class _AreaState:
    dirty: bool = True
    spf: Dict[str, Tuple[Dict[str, int], Dict[str, str]]] = field(default_factory=dict)
    routes: Dict[str, List[RouteEntry]] = field(default_factory=dict)


class Replayer:
    """按时间片回放离线链路状态，输出 SPF 与区域间路由收敛过程。"""

    def __init__(self,
                 area_ids: List[str],
                 age_step: int = 1,
                 expected_inter_area: Dict[str, Set[str]] = None) -> None:
        self.area_ids = list(area_ids)
        self.lsdb = LSDB(area_ids)
        self.age_step = age_step
        self.expected_inter_area = {router: set(prefixes)
                                    for router, prefixes in (expected_inter_area or {}).items()}
        self.interface_states: Dict[Tuple[str, str, str], str] = {}
        self._lsa_events: Dict[int, List[LSAEvent]] = {}
        self._interface_events: Dict[int, List[InterfaceEvent]] = {}
        self._restart_events: Dict[int, List[RestartEvent]] = {}
        self._restart_until: Dict[str, int] = {}
        self._max_tick = 0

    # ---- 输入装载 ------------------------------------------------------
    def seed(self, lsa: LSA) -> None:
        self.lsdb.update(lsa)

    def add_lsa_event(self, event: LSAEvent) -> None:
        self._lsa_events.setdefault(event.tick, []).append(event)
        self._max_tick = max(self._max_tick, event.tick)

    def add_interface_event(self, event: InterfaceEvent) -> None:
        self._interface_events.setdefault(event.tick, []).append(event)
        self._max_tick = max(self._max_tick, event.tick)

    def add_restart_event(self, event: RestartEvent) -> None:
        if event.restart_until <= event.tick:
            raise ValueError("restart_until 必须晚于重启 tick")
        self._restart_events.setdefault(event.tick, []).append(event)
        self._max_tick = max(self._max_tick, event.restart_until)

    @property
    def max_tick(self) -> int:
        return self._max_tick

    def restarting_at(self, tick: int) -> Set[str]:
        return {router for router, until in self._restart_until.items() if tick < until}

    # ---- 回放 ----------------------------------------------------------
    def run(self) -> List[TickResult]:
        self.interface_states = {}
        self._restart_until = {}
        results: List[TickResult] = []
        states = {area: _AreaState(dirty=True) for area in self.area_ids}
        for tick in range(self._max_tick + 1):
            results.append(self._tick(tick, states))
        return results

    def _tick(self, tick: int, states: Dict[str, _AreaState]) -> TickResult:
        # 1. LSA 老化：MaxAge 撤销会污染所属区域。
        for flushed in self.lsdb.age_by(self.age_step):
            states[flushed.area_id].dirty = True

        rejected: List[LSA] = []
        dirty_areas: Set[str] = set()

        # 2. 重启事件。
        for event in self._restart_events.get(tick, []):
            self._restart_until[event.router_id] = event.restart_until
            dirty_areas.update(self.area_ids)

        # 重启窗口结束的当片也要重算。
        for router, until in self._restart_until.items():
            if tick == until:
                dirty_areas.update(self.area_ids)

        # 3. 接口事件。
        for event in self._interface_events.get(tick, []):
            if event.state not in ("up", "down"):
                raise ValueError("未知接口状态 %s" % event.state)
            self.interface_states[(event.router_id, event.interface)] = event.state
            dirty_areas.add(event.area_id)

        # 4. LSA 事件：旧序列不能覆盖新实例，晚到旧 LSA 被拒绝。
        for event in sorted(self._lsa_events.get(tick, []),
                            key=lambda item: (item.lsa.sequence, item.lsa.age)):
            outcome = self.lsdb.update(event.lsa)
            if outcome.accepted:
                dirty_areas.add(event.lsa.area_id)
            else:
                rejected.append(event.lsa)

        restarting = self.restarting_at(tick)
        for area in dirty_areas:
            states[area].dirty = True

        # 5. 推断 ABR：同一路由器出现在多个区域，或被显式标记。
        area_membership = self._area_membership()
        inferred_abrs = {router for router, areas in area_membership.items() if len(areas) > 1}

        # 6. 重建脏区域并运行 SPF。
        scopes: List[RecomputeScope] = []
        for area in self.area_ids:
            state = states[area]
            if not state.dirty:
                continue
            topo = build_topology(
                area,
                self.lsdb.area(area).all_lsas(),
                self.interface_states,
                restarting,
                known_abrs=inferred_abrs,
                all_area_members=area_membership,
            )
            state.spf = {router: dijkstra(topo, router)
                         for router in sorted(topo.routers)}
            state.routes = compute_routes(topo, self.lsdb.area(area).by_type(SUMMARY_LSA))
            reason = self._scope_reason(tick, area, dirty_areas)
            scopes.append(RecomputeScope(area, tuple(sorted(topo.routers)), reason))
            state.dirty = False

        # 7. 汇总每个路由器跨区域路由（区域内优先于区域间）。
        routes = self._aggregate_routes(states)
        missing = self._find_missing(routes, states, restarting)
        violations = self._find_blackholes(states, routes, restarting)
        return TickResult(tick, routes, scopes, missing, violations,
                          tuple(rejected), tuple(sorted(restarting)))

    def _scope_reason(self, tick: int, area: str, dirty_areas: Set[str]) -> str:
        reasons = []
        if any(event.area_id == area for event in self._interface_events.get(tick, [])):
            reasons.append("interface")
        if any(event.lsa.area_id == area for event in self._lsa_events.get(tick, [])):
            reasons.append("lsa")
        if self._restart_events.get(tick) or any(
                tick == until for until in self._restart_until.values()):
            reasons.append("restart")
        if not reasons:
            reasons.append("lsa-aging")
        return "+".join(reasons)

    def _area_membership(self) -> Dict[str, Set[str]]:
        membership: Dict[str, Set[str]] = {}
        for area in self.area_ids:
            for lsa in self.lsdb.area(area).by_type(ROUTER_LSA):
                membership.setdefault(lsa.adv_router, set()).add(area)
        return membership

    def _aggregate_routes(self,
                          states: Dict[str, _AreaState]) -> Dict[str, List[RouteEntry]]:
        combined: Dict[str, Dict[str, RouteEntry]] = {}
        for area in self.area_ids:
            for router, entries in states[area].routes.items():
                bucket = combined.setdefault(router, {})
                for entry in entries:
                    current = bucket.get(entry.prefix)
                    if current is None:
                        bucket[entry.prefix] = entry
                    else:
                        rank = {INTRA_AREA: 0, INTER_AREA: 1}
                        if (rank[entry.route_type], entry.cost, entry.abr or "") < \
                                (rank[current.route_type], current.cost, current.abr or ""):
                            bucket[entry.prefix] = entry
        return {router: sorted(bucket.values(), key=lambda entry: entry.prefix)
                for router, bucket in combined.items()}

    def _find_missing(self,
                      routes: Dict[str, List[RouteEntry]],
                      states: Dict[str, _AreaState],
                      restarting: Set[str]) -> List[MissingRoute]:
        installed: Dict[str, Set[str]] = {
            router: {entry.prefix for entry in entries}
            for router, entries in routes.items()
        }
        missing: List[MissingRoute] = []

        # 区域内 stub 前缀全集：从 LSDB 的 Router-LSA 声明推导，即使路由器
        # 当前不可达也保留为期望，从而能报出真正的失踪路由。
        for area in self.area_ids:
            expected_intra: Set[str] = set()
            for lsa in self.lsdb.area(area).by_type(ROUTER_LSA):
                for link in lsa.payload.get("links", []):
                    if link.get("type") == "stub":
                        expected_intra.add(link["prefix"])
            for router in sorted(states[area].spf):
                if router in restarting:
                    continue
                for prefix in sorted(expected_intra):
                    if prefix not in installed.get(router, set()):
                        missing.append(MissingRoute(
                            router, prefix, INTRA_AREA, area, "intra-area-path-lost"))

        # 期望的区域间前缀：某区域 LSDB 中存在 Summary-LSA，则该区域所有
        # 成员路由器都期望得到该前缀（ABR 不可达时即为失踪）。
        expected_summary: Dict[str, Set[str]] = {}
        for area in self.area_ids:
            for lsa in self.lsdb.area(area).by_type(SUMMARY_LSA):
                prefix = lsa.payload["prefix"]
                for router in states[area].spf:
                    expected_summary.setdefault(router, set()).add(prefix)
        for router, prefixes in self.expected_inter_area.items():
            expected_summary.setdefault(router, set()).update(prefixes)

        for router, prefixes in sorted(expected_summary.items()):
            if router in restarting or router not in installed:
                continue
            for prefix in sorted(prefixes):
                if prefix not in installed.get(router, set()):
                    missing.append(MissingRoute(
                        router, prefix, INTER_AREA,
                        self._prefix_origin_area(prefix),
                        "no-reachable-abr-summary"))
        return missing

    def _prefix_origin_area(self, prefix: str) -> str:
        for area in self.area_ids:
            for lsa in self.lsdb.area(area).all_lsas():
                if lsa.payload.get("prefix") == prefix:
                    return area
        return ""

    def _find_blackholes(self,
                         states: Dict[str, _AreaState],
                         routes: Dict[str, List[RouteEntry]],
                         restarting: Set[str]) -> List[BlackholeViolation]:
        violations: List[BlackholeViolation] = []
        for router, entries in sorted(routes.items()):
            if router in restarting:
                continue
            for entry in entries:
                if entry.next_hop is None:
                    continue
                spf = states[entry.area_id].spf.get(router)
                if spf is None:
                    continue
                distances, _ = spf
                if entry.next_hop not in distances:
                    violations.append(BlackholeViolation(
                        router, entry.prefix, entry.next_hop, entry.area_id))
        return violations
