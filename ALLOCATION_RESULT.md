# 余花同批配花 · 预留结果

模型：仓库自带 18 条 gerbera/cool 样本 Weibull（6 条右删失），shape=3.0508、scale=41.3008 h；概率门槛 p ≥ 0.75（低于即排除）。

## 一、原批候选单合并配花（主管汇总名单 BATCH-AM）

| 场馆 | 概率（撑到闭馆） | 预留整单花束 |
| --- | --- | --- |
| 松台社区卫生站（`VEN-CLINIC`） | 0.9461 | `FL-03`, `FL-04` |
| 社区前厅 SHELTER-REC（`VEN-SHELTER`） | 0.9933 | `FL-01`, `FL-02` |

**获配馆数：2；获配馆最低概率：0.9461。**

被门槛排除的场馆：
- 松台夜班值班室（`VEN-DUTY`）p=0.7368 < 0.75，排除
- 松台艺术工坊（`VEN-ARTS`）p=0.6318 < 0.75，排除

Pareto 前沿（数量 vs 最低概率，均为非支配配法）：
- 2 馆、最低 p=0.9461：VEN-SHELTER, VEN-CLINIC
- 1 馆、最低 p=0.9933：VEN-SHELTER

## 二、两班并发争束与余花重配

- 早班 `BATCH-AM-20261201` 先原子落账，原方案获配：`VEN-SHELTER`、`VEN-CLINIC`。
- 晚班 `BATCH-PM-20261201` 原最优方案与早班争抢 `FL-02`, `FL-03`；整批原子失败、不占花，随即按余花重配。
- 晚班余花重配结果：松台亲子角（`VEN-PM-KIDS`, p=0.8807）。

最终花束归属（一束一家）：
- `FL-01` → `BATCH-AM-20261201`
- `FL-02` → `BATCH-AM-20261201`
- `FL-03` → `BATCH-AM-20261201`
- `FL-04` → `BATCH-AM-20261201`
- `FL-05` → `BATCH-PM-20261201`
- `FL-07` → `BATCH-PM-20261201`
未被预留：`FL-06`, `FL-08`

## 三、原批重试幂等

- 早班重试：replayed=True，答复仍为 `VEN-SHELTER`、`VEN-CLINIC`，占花不变。
- 晚班重试原批：replayed=True，同一记录返回 `VEN-PM-KIDS`，未按最初冲突方案重复占花（same_record=True）。

算法与离线测试：`backend/domain/venue_allocation.py`、`backend/tests/test_venue_allocation.py`；更换候选名单可用 `python -m domain.venue_allocation --roster roster.json`。
