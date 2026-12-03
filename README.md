# 投放通 · 回收点在线搜索与样本回流

纱河片区再生网络的 7 人调度组维护回收点接收清单。过去每次开放时间和接收物变化都要重发一份表，查询服务降级时仍可能把居民引到停收点。复盘查找失败反馈时，运营从最新表调出的条件也会覆盖搜索当时使用的条件。

投放通用有效版本和现场开放窗口提供在线检索，在 Redis 故障或运营手动切换时使用复核清单。服务保存实际展示过的站点版本。运营对这份曝光登记反馈并可追记更正；异步样本任务使用曝光时的原始特征和指定截点的反馈。站点、调度名单和事件均为合成数据。

## 启动与权限

```sh
cp .env.example .env
docker compose up -d --build --wait
docker compose exec -T backend python -m scripts.seed_demo
curl http://localhost:18397/health
```

网关为 `http://localhost:18397`，后端直连为 `http://localhost:19397`，数据库端口为 `17897`。接口描述位于 `/openapi.json`。用 `POST /auth/login` 提交用户名、口令获取 JWT，业务请求带 `Authorization: Bearer <token>`。

| 账号 | 演示口令 | 操作 |
| --- | --- | --- |
| viewer | viewer-wangxu-demo | 查看有效版本、流量策略、曝光、反馈与离线样本 |
| operator | operator-wangxu-demo | 发起在线检索、记录及更正反馈、提交样本任务 |
| admin | admin-wangxu-demo | 运营权限、发布接收规则版本、切换检索策略、查看审计 |

## 调度剧本

1. 2026-12-06 10:00，运营从网格 (10,10) 咨询玻璃投放，发送 `POST /searches` 和 `{"event_at":"2026-12-06T10:00:00+08:00","material":"glass","grid_x":10,"grid_y":10,"max_results":2}`。
2. 主链路返回河埠分类角和运河再生亭，首次为 `cache_miss`。相同查询在 45 秒内可复用 Redis 缓存。使用 `GET /searches/{id}` 读取该次实际曝光及其版本。
3. 10:05 回访先记为未接收，经 `POST /searches/{id}/feedback` 提交 `point_code`、曝光中的 `revision_id`、`observed_at`、`outcome=declined` 和反馈说明。
4. 调度通知更换接收窗口，管理员在 `POST /points/RIVER/revisions` 发布 09:30 生效的补记。新查询可读到该版本，原曝光保留旧版。
5. 10:12 管理员在 `POST /serving-policy` 填写 `{"mode":"fallback","rationale":"切换预审玻璃回收站清单"}`。再次检索使用运河再生亭和环桥代收站，仍审查开放时间与接收条件。
6. 10:20 运营核对回访后把结果更正为 `accepted`。向同一反馈入口提交原曝光版本和原反馈 ID `supersedes`。反馈历史会留下两条记录。
7. 调度分别生成标签截点为 10:10 和 10:30 的样本。提交 `POST /sample-runs`，带 `starts_at`、`ends_at`、`label_cutoff`，由 `/jobs/{id}` 返回样本任务结果，之后读 `/sample-runs/{run_id}`。
8. 对照两批样本均使用曝光时 81 分的接收状态。只有晚一批采用更正后的反馈。

## 规则口径

- 查询按网格曼哈顿距离排序，距离相同按接收评分降序及编号升序。时段在 UTC+8 下按“含开启、不含关闭”判定。规则版本按查询事件时间筛选，距离超限、凭证关闭、物料不接收的点均不输出。
- 主链路缓存 45 秒。缓存键含精确事件时刻、查询参数和版本表世代计数。查询事务以一致快照选择版本。Redis 连接、读取或写入失败时进入同一复核清单，日志区分 `cache_failure` 和人工 `policy_override`。
- 允许在同一投放点追加生效时间不同的修订。已经记录的曝光与原版主键绑定。标签必须匹配实际呈现点、原版和反馈发生时间；更正须引用最新反馈。
- 训练窗口按搜索事件时间取左闭右开区间。标签事件不晚于截值，同一曝光选截值前最新一条。样本关联曝光版的物料、时刻和接待分，避免用后来补录的版本覆盖特征。窗口最大 31 天，标签基于 worker 计算时已录入的记录。
- 样本 JSON 支持 `limit` 与 `offset` 分页。演示没有训练模型和个人身份数据。

## 试投搜索（末位等概率抽签）

固定排在前头的常规席位不做扰动：`POST /searches` 携带 `"trial": true`（或直接调用 `POST /searches/trial`、`POST /searches/trial-search`）时，前 `max_results-1` 席仍按距离、评分、编号的常规口径确定，末位从**其余全部合格点**中等概率抽一处；候选池大小为 N 时，每个剩余点当时的抽中概率为 `1/N`，权重为其倒数 `N`。抽签只依赖查询事务内的合格点快照，结果不写入 45 秒结果缓存；条件相同但咨询号不同的新咨询（或不带咨询号的并发提交）各自独立抽签。

- 请求可带业务咨询号 `inquiry_no`（也接受 `inquiry_id`、`consult_no`、`idempotency_key` 等别名字段，或 `Idempotency-Key`、`X-Inquiry-No` 等请求头）。`drop_searches.inquiry_no` 上有部分唯一索引：同一咨询号的并发提交或重试只产生一个曝光批次，后续请求原样拿回原榜、原抽签位与当时概率，不新增曝光。
- 响应与 `GET /searches/{id}` 在原有 `search`、`exposures` 之外返回 `trial` 与 `draw`（`rank`、`point_code`、`pool_size`、`draw_probability`、`weight`），抽签位曝光行带 `draw_probability`；顶层同时给出 `draw_probability`、`weight` 便于核对。
- 管理员人工切换到 `fallback`（`policy_override`）或主链路 Redis 故障进入复核清单（`cache_failure`）时照常返回清单点位，但该批次 `trial=false`、不写抽签记录，**不收作试投**。
- 样本任务沿用曝光版特征与标签截点：试投搜索只收录**有反馈的抽签位**（同批次常规席位的反馈不进入样本），概率与权重冻结在抽签当时并回写 `drop_samples.draw_probability`、`drop_samples.weight` 及 `features.draw_probability`、`features.weight`，`GET /sample-runs/{run_id}` 可直接核对。`POST /sample-runs` 可选 `"trial_only": true`（或 `"scope": "trial"`）让整批只含抽签位；缺省口径保持不变，普通检索的反馈样本照常收录且权重为空。
- 持久化由迁移 `013_trial_search.sql` 增加：`drop_searches.trial/inquiry_no` 与咨询号唯一索引、`drop_exposures.draw_probability`、`drop_trial_draws` 抽签记录、`sample_runs.trial_only` 与 `drop_samples.draw_probability/weight`；`route_reason` 新增 `trial_draw` 取值。

## 技术与运维

| 模块 | 实现 |
| --- | --- |
| Web、JWT 和错误处理 | Python 3.11.2、FastAPI，`backend/main.py` 与 `backend/core/` |
| 策略、开放窗口和曝光 | `backend/domain/serving.py`、`route_cache.py`、`policies.py`，PostgreSQL 快照及 Redis |
| 反馈和特征 | `backend/domain/feedback.py`、`samples.py`，业务 SQL 位于 `backend/migrations/` |
| 网关 | Nginx 转发 API |

枚举 `Material`、`Route`、`Outcome` 在 `backend/domain/contracts.py` 维护，迁移 `010_collection_network.sql`、`011_exposure_history.sql`、`012_learning_samples.sql`、`013_trial_search.sql` 提供持久化限制。五个容器均可用 `docker compose ps` 查看，排查时用 `docker compose logs backend worker`。本地开发从 `backend/` 装载 `requirements.txt` 后用 `uvicorn main:app --reload`，提供 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`。Compose 端口通过 `GATEWAY_PORT`、`BACKEND_PORT`、`DB_PORT` 配置，`SEED_DEMO` 控制自动导入。共享环境应更换演示口令和密钥。用 `docker compose down -v` 清理本地演示。

MIT 许可。详见 [LICENSE](LICENSE)。
