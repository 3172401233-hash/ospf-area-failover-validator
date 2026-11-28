"""LSA 晚到/乱序场景：旧序列不能覆盖新实例，MaxAge 撤销不可被复活。"""

import unittest

from ospf_replay.lsa import (
    INITIAL_SEQUENCE,
    LSAEvent,
    MAX_AGE,
    summary_lsa,
)
from ospf_replay.lsdb import ACCEPTED, FLUSHED, REJECTED_OLDER
from ospf_replay.replay import Replayer

from .scenario import AREA0, AREA1, AREA2, P4, base_lsas, seed_all


class LateLSATest(unittest.TestCase):
    def test_older_summary_cannot_replace_newer(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        newer = summary_lsa(P4, "R1", AREA1, 20, INITIAL_SEQUENCE + 2)
        older = summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE + 1)
        replayer.add_lsa_event(LSAEvent(1, newer))
        replayer.add_lsa_event(LSAEvent(2, older))

        results = replayer.run()
        self.assertEqual(results[2].rejected_lsas, (older,))
        route = results[2].route("R3", P4)
        self.assertEqual(route.cost, 10 + 20)

    def test_maxage_flush_blocks_late_revival(self):
        replayer = Replayer([AREA0, AREA1, AREA2],
                            expected_inter_area={"R3": {P4}})
        seed_all(replayer, base_lsas())
        flush = summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE, age=MAX_AGE)
        late = summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE, age=100)
        replayer.add_lsa_event(LSAEvent(1, flush))
        replayer.add_lsa_event(LSAEvent(2, late))

        results = replayer.run()
        # 晚到的同序 LSA 被拒绝，撤销状态保持，路由不会重新出现。
        self.assertEqual(results[2].rejected_lsas, (late,))
        self.assertIsNone(results[2].route("R3", P4))
        self.assertTrue(any(
            item.router_id == "R3" and item.prefix == P4
            for item in results[2].missing))

        # 只有严格更大的序列号才能重新安装。
        refreshed = summary_lsa(P4, "R1", AREA1, 25, INITIAL_SEQUENCE + 1)
        replayer.add_lsa_event(LSAEvent(3, refreshed))
        results = replayer.run()
        self.assertIsNotNone(results[3].route("R3", P4))
        self.assertEqual(results[3].route("R3", P4).cost, 10 + 25)

    def test_lsdb_direct_update_outcomes(self):
        replayer = Replayer([AREA1])
        first = summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE)
        older = summary_lsa(P4, "R1", AREA1, 28, INITIAL_SEQUENCE)
        newer = summary_lsa(P4, "R1", AREA1, 25, INITIAL_SEQUENCE + 1)
        flush = summary_lsa(P4, "R1", AREA1, 25, INITIAL_SEQUENCE + 1, age=MAX_AGE)

        self.assertEqual(replayer.lsdb.update(first).reason, ACCEPTED)
        self.assertEqual(replayer.lsdb.update(older).reason, REJECTED_OLDER)
        self.assertEqual(replayer.lsdb.update(newer).reason, ACCEPTED)
        self.assertEqual(replayer.lsdb.update(flush).reason, FLUSHED)
        # tombstone 阻止同序复活，但接受更高序列。
        self.assertEqual(replayer.lsdb.update(newer).reason, REJECTED_OLDER)
        revived = summary_lsa(P4, "R1", AREA1, 25, INITIAL_SEQUENCE + 2)
        self.assertEqual(replayer.lsdb.update(revived).reason, ACCEPTED)

    def test_aging_flushes_maxage_lsa(self):
        replayer = Replayer([AREA0, AREA1, AREA2], age_step=1,
                            expected_inter_area={"R3": {P4}})
        for lsa in base_lsas():
            if lsa.ls_id == P4 and lsa.adv_router == "R1" and lsa.area_id == AREA1:
                lsa = summary_lsa(P4, "R1", AREA1, 28,
                                  INITIAL_SEQUENCE, age=MAX_AGE - 1)
            replayer.seed(lsa)
        replayer.add_lsa_event(LSAEvent(1, summary_lsa(
            P4, "R1", AREA1, 28, INITIAL_SEQUENCE + 1, age=0)))
        results = replayer.run()
        # tick 0 老化到达 MaxAge，Summary-LSA 被撤销且不会产生黑洞路由。
        self.assertIsNone(results[0].route("R3", P4))
        self.assertEqual(results[0].violations, [])
        # tick 1 序列号严格更大的新实例重新安装。
        self.assertIsNotNone(results[1].route("R3", P4))
        self.assertEqual(results[1].route("R3", P4).cost, 10 + 28)


if __name__ == "__main__":
    unittest.main()
