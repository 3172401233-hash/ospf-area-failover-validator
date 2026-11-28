"""离线测试拓扑与 LSA 构造辅助（全部为静态离线数据）。

区域 0（骨干）：R1 -- R2（p2p），R1 -- R2 经广播网 N0（Network-LSA）。
区域 1：R3 -- R1，R3 携带末梢 P3=10.3.0.0/16。
区域 2：R4 -- R2，R4 携带末梢 P4=10.4.0.0/16。
R1/R2 为 ABR，互相转发 Type-3 Summary-LSA。
"""

from ospf_replay.lsa import (
    INITIAL_SEQUENCE,
    LSAEvent,
    network_lsa,
    router_lsa,
    summary_lsa,
)

AREA0 = "0"
AREA1 = "1"
AREA2 = "2"

P3 = "10.3.0.0/16"
P4 = "10.4.0.0/16"
P1 = "10.0.1.0/24"
P2 = "10.0.2.0/24"


def base_lsas(seq=INITIAL_SEQUENCE, age=0):
    r1 = router_lsa("R1", AREA0, [
        {"type": "p2p", "interface": "eth0", "neighbor_router": "R2", "metric": 5},
        {"type": "transit", "interface": "eth1", "network_lsa_id": "N0", "metric": 2},
        {"type": "stub", "interface": "lo0", "prefix": P1, "metric": 1},
    ], seq, age)
    r2 = router_lsa("R2", AREA0, [
        {"type": "p2p", "interface": "eth0", "neighbor_router": "R1", "metric": 5},
        {"type": "transit", "interface": "eth1", "network_lsa_id": "N0", "metric": 2},
        {"type": "stub", "interface": "lo0", "prefix": P2, "metric": 1},
    ], seq, age)
    n0 = network_lsa("N0", "R1", AREA0, ["R1", "R2"], "10.0.0.0/24",
                     {"R1": "eth1", "R2": "eth1"}, seq, age)

    r1_a1 = router_lsa("R1", AREA1, [
        {"type": "p2p", "interface": "a1eth", "neighbor_router": "R3", "metric": 10},
    ], seq, age)
    r3 = router_lsa("R3", AREA1, [
        {"type": "p2p", "interface": "eth0", "neighbor_router": "R1", "metric": 10},
        {"type": "stub", "interface": "lo0", "prefix": P3, "metric": 3},
    ], seq, age)

    r2_a2 = router_lsa("R2", AREA2, [
        {"type": "p2p", "interface": "a2eth", "neighbor_router": "R4", "metric": 10},
    ], seq, age)
    r4 = router_lsa("R4", AREA2, [
        {"type": "p2p", "interface": "eth0", "neighbor_router": "R2", "metric": 10},
        {"type": "stub", "interface": "lo0", "prefix": P4, "metric": 3},
    ], seq, age)

    # Type-3 Summary-LSA：ABR 把对端区域前缀注入本区域。
    summaries = [
        summary_lsa(P3, "R1", AREA0, 13, seq, age),
        summary_lsa(P4, "R2", AREA0, 13, seq, age),
        summary_lsa(P4, "R1", AREA1, 28, seq, age),
        summary_lsa(P3, "R2", AREA2, 28, seq, age),
        summary_lsa(P1, "R2", AREA2, 6, seq, age),
        summary_lsa(P2, "R1", AREA1, 6, seq, age),
    ]
    return [r1, r2, n0, r1_a1, r3, r2_a2, r4] + summaries


def seed_all(replayer, lsas):
    for lsa in lsas:
        replayer.seed(lsa)


def lsa_event(tick, lsa):
    return LSAEvent(tick, lsa)
