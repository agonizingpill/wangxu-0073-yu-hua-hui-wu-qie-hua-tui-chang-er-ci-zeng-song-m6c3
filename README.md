# 余花 · 会务切花退场二次赠送

松台会务组与社区前厅合作领走完会的花束。库员以往只看拆场时间，来自不同厅的同品种花束会混在一起，仍可陈列样本常被按失败处理，领用窗口和展示承诺没有连到现场交接。余花关联原厅退场、逐束标记、接收人时间承诺和现场扫码领取。

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://127.0.0.1:18652/health
```

网关 18652、API 19652、数据库 18152。查 `GET /openapi.json`，用 `POST /auth/login` 获取 Bearer token。主管 `admin/admin-wangxu-demo` 核准保留及核台账。值班 `operator/operator-wangxu-demo` 登花束外观、接收承诺与领走见证。审核 `viewer/viewer-wangxu-demo` 查模型、出库链和实际收据。

1. 12 月 1 日 11:00 UTC，`LOT-SUN` 从 Sun Hall 退场，记录扶郎花低温存放。Rain Room 退场花束另有来源封号。
2. 12:00 同一来源 10 枝与 6 枝留作接收，两束分别确认外观。失去展示外观、混厅或超接收花架容量不入提案。
3. 前厅 `SHELTER-REC` 承诺 14:00 领取、19:00 结束陈列。登记精确花束，而不是按总枝数任选。
4. worker 用 18 个同类型样本拟合 Weibull，其中六个观察终止时仍可陈列，计作右删失；求从最早视觉确认至承诺终点的条件可陈列概率。
5. 管理员仅可预留概率至少 .75 的提案。延到未来三天的计划被拒。保留后不能同时承诺同一物理花束。
6. 14:12 收件人在承诺时间内扫码领取整组。换接收人、漏一束、半小时后才到都不能签收。

Weibull 用两参数生存函数，失效样本以密度入似然，仍可陈列的观察以生存项入似然。对模拟外观使用，不用于食品、检疫或健康声明。

五服务使用 Python 3.11/FastAPI、PostgreSQL、Redis、worker、Nginx。业务代码在 `backend/domain`，约束在 `backend/migrations`，幂等种子在 `backend/scripts/seed_demo.py`。角色见登录种子与路由，花种、存放型和状态见 `flower_inventory.py`、`010_flower_handover.sql`、`020_allocation_and_pickup.sql`。可安装 `backend/requirements.txt`，配置数据库、Redis、JWT，在 `backend` 运行 `uvicorn main:app` 和 `python -m core.queue_worker`。许可证见 [LICENSE](LICENSE)。

## 多馆候选单同批配花

多家场馆看中同一批余花时，主管把候选单放在一起配花：每馆最多一单、整单预留、逐束标记且一束只归一家；撑到闭馆的条件可陈列概率低于 `0.75` 的馆直接排除（与 `collection_desk.reserve` 的 `probability < .75` 一致，等于 `.75` 保留）。选优先最大化获配馆数，再在最大馆数方案中最大化获配馆的最低概率，并枚举 Pareto 前沿——若另一配法在“馆数、最低概率”两头都不吃亏且一头更好，当前配法即被淘汰。

- 选优与并发账本：`backend/domain/venue_allocation.py`（纯标准库位掩码精确枚举；`BundleLedger` 原子占束、同批重试幂等、`residual_orders` 余花重配、`simulate_two_shifts` 两班演练）。
- 概率锚定同一模型：`backend/domain/venue_scenario.py` 复用 `domain/seed.py` 的 18 条样本（6 条右删失）与 `weibull_appearance.remaining`，按各馆闭馆时刻实算概率。
- 持久化硬约束：`backend/migrations/030_venue_batch_allocation.sql`（`venue_batches`、`venue_batch_orders`、`venue_batch_allocations`、`venue_bundle_claims.bundle` 跨批主键唯一）。
- API：`POST /venue-batches/plan`（只算不占）、`POST /venue-batches`（登记原批）、`GET /venue-batches/{code}`、`POST /venue-batches/{code}/reserve`（admin，幂等）、`POST /venue-batches/{code}/reallocate`（争束后按余花重配）。
- 离线测试：`cd backend && python -m pytest tests/`（22 项，无需数据库）；任意原始名单可 `python -m domain.venue_allocation --roster roster.json --out result.json`。
- 本任务内置场景的完整答复见仓库根 `ALLOCATION_RESULT.md` 与 `venue_allocation_result.json`。

内置场景（`LOT-SUN`，2026-12-01 11:00 退场、12:00 确认）结论：`VEN-DUTY`（p=0.7368）与 `VEN-ARTS`（p=0.6318）低于门槛排除；候选束构成冲突环，最多配 2 馆，数量优先加最低概率最优为 **社区前厅 SHELTER-REC（p=0.9933，`FL-01`/`FL-02`）与松台社区卫生站（p=0.9461，`FL-03`/`FL-04`）**，最低概率 0.9461。两班并发时早班先落账上述四束；晚班原方案争抢 `FL-02`/`FL-03` 落空，按余花重配获 **松台亲子角 `VEN-PM-KIDS`（p=0.8807，`FL-05`/`FL-07`）**；两班原批重试均幂等返回原名单答复、不重复占花。

## 目录结构

```text
├── backend/                       FastAPI 应用、业务处理和后台任务
│   ├── main.py                    应用入口，注册 API 路由并在启动时执行数据库迁移
│   ├── Dockerfile                 构建 API 和 worker 共用的 Python 镜像
│   ├── requirements.txt           Python 依赖清单
│   ├── core/                      运行配置、权限、数据库、审计与任务队列
│   │   ├── config.py              读取数据库、Redis 和应用运行配置
│   │   ├── auth_routes.py         登录和身份查询接口
│   │   ├── jobs.py                后台任务入队与状态查询
│   │   └── queue_worker.py        从 PostgreSQL 取任务，执行后记录结果并更新 Redis 心跳
│   ├── domain/                    退场花束、陈列时效、赠送约定与扫码领取
│   │   ├── routes.py              业务 API 的路由入口
│   │   ├── flower_inventory.py    登记原场地及实际退场花束
│   │   ├── weibull_appearance.py  用 Weibull 模型估计花束可陈列时长
│   │   ├── recipient_promises.py  记录接收方的领取和陈列时窗承诺
│   │   ├── collection_desk.py     依据现场扫描核对领用和交付
│   │   ├── tasks.py               为 worker 注册本项目的异步任务
│   │   └── seed.py                准备业务演示数据
│   ├── migrations/                按编号执行的 PostgreSQL 迁移，覆盖退场花束、分配规则和领取记录
│   │   └── 001_core.sql           创建账号、审计事件和任务队列表
│   └── scripts/                   演示环境初始化命令
│       └── seed_demo.py           初始化演示账号并导入业务样例
├── gateway/                       Nginx 网关配置
│   └── default.conf               转发 HTTP 请求到 API，并限制登录频率
├── .env.example                   本地启动所需的环境变量示例
└── docker-compose.yml             编排网关、API、worker、PostgreSQL 与 Redis
```
