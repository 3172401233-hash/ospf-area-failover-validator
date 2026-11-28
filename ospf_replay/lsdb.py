"""链路状态数据库（LSDB）的离线回放实现。

更新判定遵循 OSPF（RFC 2328 §13）的实例比较规则：
1. 序列号越大越新，旧实例不能覆盖更新的实例；
2. 序列号相同但 age 到达 MaxAge 的实例用于撤销；
3. 被 MaxAge 撤销的 LSA 保留为 tombstone，晚到的同序/更旧 LSA 不能复活它，
   只有序列号严格更大的新实例才能重新安装。
"""

from dataclasses import dataclass, replace
from typing import Dict, Iterable, List, Optional

from .lsa import LSA, LsaKey, MAX_AGE

ACCEPTED = "accepted"
REJECTED_OLDER = "rejected_older"
FLUSHED = "flushed"


@dataclass(frozen=True)
class UpdateOutcome:
    accepted: bool
    reason: str
    key: LsaKey
    installed: Optional[LSA]


class AreaLSDB:
    """单个区域内的 LSA 集合及该区域的 tombstone 表。"""

    def __init__(self, area_id: str) -> None:
        self.area_id = area_id
        self._lsa: Dict[LsaKey, LSA] = {}
        self._tombstone: Dict[LsaKey, int] = {}

    def get(self, key: LsaKey) -> Optional[LSA]:
        return self._lsa.get(key)

    def all_lsas(self) -> List[LSA]:
        return list(self._lsa.values())

    def by_type(self, lsa_type: int) -> List[LSA]:
        return [lsa for lsa in self._lsa.values() if lsa.lsa_type == lsa_type]

    def tombstone_sequence(self, key: LsaKey) -> Optional[int]:
        return self._tombstone.get(key)

    def update(self, incoming: LSA) -> UpdateOutcome:
        """写入一条离线 LSA，返回判定结果。"""
        if incoming.area_id != self.area_id:
            raise ValueError("LSA 区域 %s 与 LSDB 区域 %s 不一致"
                             % (incoming.area_id, self.area_id))
        key = incoming.key
        current = self._lsa.get(key)
        tombstone_seq = self._tombstone.get(key)

        if current is not None:
            if incoming.sequence < current.sequence:
                return UpdateOutcome(False, REJECTED_OLDER, key, current)
            if incoming.sequence == current.sequence and not incoming.is_maxage():
                # 同序列实例：离线数据无 checksum，采用 age 更小（更新）的副本；
                # age 相同或更旧的副本不覆盖当前实例。
                if incoming.age >= current.age:
                    return UpdateOutcome(False, REJECTED_OLDER, key, current)
        elif tombstone_seq is not None and incoming.sequence <= tombstone_seq:
            # 已撤销的 LSA：晚到的旧实例不允许重新安装。
            return UpdateOutcome(False, REJECTED_OLDER, key, None)

        if incoming.is_maxage():
            self._lsa.pop(key, None)
            flushed_seq = max(incoming.sequence, tombstone_seq or incoming.sequence)
            self._tombstone[key] = flushed_seq
            return UpdateOutcome(True, FLUSHED, key, None)

        self._lsa[key] = incoming
        self._tombstone.pop(key, None)
        return UpdateOutcome(True, ACCEPTED, key, incoming)

    def age_by(self, seconds: int) -> List[LSA]:
        """推进所有 LSA 的 age，到达 MaxAge 的自动撤销，返回被撤销列表。"""
        flushed: List[LSA] = []
        for key, lsa in list(self._lsa.items()):
            aged = replace(lsa, age=min(MAX_AGE, lsa.age + seconds))
            if aged.is_maxage():
                self._lsa.pop(key, None)
                self._tombstone[key] = aged.sequence
                flushed.append(aged)
            else:
                self._lsa[key] = aged
        return flushed


class LSDB:
    """按区域组织的整体链路状态数据库。"""

    def __init__(self, area_ids: Iterable[str]) -> None:
        self._areas: Dict[str, AreaLSDB] = {area: AreaLSDB(area) for area in area_ids}

    def area(self, area_id: str) -> AreaLSDB:
        if area_id not in self._areas:
            raise KeyError("未知区域 %s" % area_id)
        return self._areas[area_id]

    @property
    def area_ids(self) -> List[str]:
        return sorted(self._areas)

    def update(self, lsa: LSA) -> UpdateOutcome:
        return self.area(lsa.area_id).update(lsa)

    def age_by(self, seconds: int) -> List[LSA]:
        flushed: List[LSA] = []
        for area_db in self._areas.values():
            flushed.extend(area_db.age_by(seconds))
        return flushed

    def all_lsas(self) -> List[LSA]:
        result: List[LSA] = []
        for area_db in self._areas.values():
            result.extend(area_db.all_lsas())
        return result
