# ospf-area-failover-validator

OSPF 区域边界链路故障的 **LSDB 回放器** 与 **SPF 恢复规划器**（Python 3.8.2 兼容）。

## 离线数据声明

本工具处理的 **所有链路状态均为离线数据**：Router-LSA、Network-LSA、
Summary-LSA、区域编号、序列号、age、接口状态与重启事件全部来自调用方提供的
静态快照或事件列表。程序不会连接任何真实路由器、网络设备或 OSPF 协议栈，
不发送协议报文，也不会对生产网络执行任何变更。`RecoveryPlanner` 输出的恢复
动作只是离线规划结果，需由人工或外部系统审核后执行。

## 功能

- **LSDB 回放**：按时间片推进 LSA age，处理 LSA 到达、接口 up/down、路由器重启事件。
- **序列号规则**：旧 Type-3 Summary-LSA 不能覆盖序列号更高的实例；MaxAge 撤销
  记录为 tombstone，晚到的同序/更旧 LSA 无法复活已撤销路由，只有严格更高序列可重装。
- **SPF 重算**：每个受影响区域独立运行 Dijkstra，输出最短路径、下一跳与重算范围
  （只重算脏区域，重启路由器与 down 接口不参与拓扑）。
- **区域间路由**：Type-3 前缀只在通告 ABR 经本区域 SPF 可达时安装，天然避免
  下一跳不可达的临时黑洞。
- **恢复规划**：按 `接口/重启恢复 -> 邻接同步 -> LSA 刷新 -> 骨干优先 SPF ->
  路由安装 -> 撤销旧下一跳` 的依赖顺序输出步骤，并对 make-before-break 切换做
  可达性校验，新下一跳不可达时阻塞切换。
- **输出**：每个时间片的路由表、SPF 重算范围、失踪路由、黑洞违例与被拒绝的旧 LSA。

## 数据模型

`ospf_replay/lsa.py` 定义三类 LSA 与三类事件：

| 类型 | 关键字段 |
| --- | --- |
| Router-LSA (1) | p2p / transit / stub 链路、interface、metric |
| Network-LSA (2) | DR、attached 路由器、接口映射、前缀 |
| Summary-LSA (3) | 前缀、metric、序列号、age |
| LSAEvent | tick + LSA（age=3600 表示 MaxAge 撤销） |
| InterfaceEvent | tick、路由器、区域、接口、up/down |
| RestartEvent | 重启起始 tick 与恢复 tick |

## 快速开始

```python
from ospf_replay import Replayer, InterfaceEvent

replayer = Replayer(area_ids=["0", "1", "2"],
                    expected_inter_area={"R3": {"10.4.0.0/16"}})
for lsa in offline_snapshots:      # 离线 LSA 快照
    replayer.seed(lsa)
replayer.add_interface_event(InterfaceEvent(1, "R1", "1", "a1eth", "down"))

for result in replayer.run():
    print(result.tick, result.spf_scopes, result.missing, result.violations)
```

恢复规划：

```python
from ospf_replay import RecoveryPlanner

planner = RecoveryPlanner(replayer)
for step in planner.plan(failure_tick=1, results=replayer.run()):
    print(step.order, step.action, step.target, "blocked=" + str(step.blocked))
```

## 模块结构

- `ospf_replay/lsa.py`：LSA 与事件数据模型。
- `ospf_replay/lsdb.py`：分区域 LSDB、序列号/MaxAge/tombstone 更新规则。
- `ospf_replay/topology.py`：把 LSA 快照与接口/重启状态编译为有向加权拓扑。
- `ospf_replay/spf.py`：Dijkstra 最短路径与确定性平局打破。
- `ospf_replay/routes.py`：区域内 stub 路由与 Type-3 区域间路由安装。
- `ospf_replay/replay.py`：时间片回放器，汇总失踪路由、重算范围与黑洞校验。
- `ospf_replay/recovery.py`：make-before-break 恢复顺序规划器。
- `tests/`：ABR 故障、LSA 晚到、区域恢复与 SPF 拓扑场景。

## 运行测试

```bash
python -m unittest
```

测试覆盖：

- ABR 重启/接口故障下的路由撤销、SPF 重算范围与恢复。
- 旧序列号 LSA 拒绝、MaxAge tombstone、晚到 LSA 与老化撤销。
- 区域隔离后的骨干优先恢复顺序与 make-before-break 黑洞阻塞。

## 建模边界

- 离线模型不模拟 Hello/DD 报文定时器、DR 选举过程与真实泛洪时延，只消费给定事件。
- 同序列号 LSA 在无 checksum 的离线数据上按 age 更小者更新，详见 `lsdb.py`。
- 恢复步骤是规划建议，不代表真实设备的原子提交能力。
