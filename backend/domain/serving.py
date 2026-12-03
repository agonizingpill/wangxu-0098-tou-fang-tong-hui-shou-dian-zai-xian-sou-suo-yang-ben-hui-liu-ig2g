"""Serve searches and expose their immutable exposure records.

普通检索按曼哈顿距离、接收评分和编号确定性排序；试投检索保留前面的常规席位，
末位从其余合格点中等概率抽取一处。咨询号（inquiry_no）保证同一咨询的并发提交
或重试只产生一次曝光，并原样返回原榜与当时的抽中概率。
"""

import random
from datetime import timedelta, timezone
from json import JSONDecodeError

from psycopg.errors import UniqueViolation
from redis.exceptions import RedisError

from core.db import transaction
from core.errors import DomainError
from domain.catalog import effective_points
from domain.contracts import Route
from domain.policies import current, fallback_sites
from domain.route_cache import cache, primary_results

LOCAL_ZONE = timezone(timedelta(hours=8))

SEARCH_HEADER_COLUMNS = (
    "id,event_at,material,grid_x,grid_y,max_results,maximum_distance,"
    "policy_id,route,route_reason,trial,inquiry_no"
)


def eligible(conn, query):
    local = query.event_at.astimezone(LOCAL_ZONE)
    minute = local.hour * 60 + local.minute
    candidates = {}
    for point in effective_points(conn, query.event_at):
        if not point["active"] or query.material.value not in point["materials"]:
            continue
        if not point["opens"] <= minute < point["closes"]:
            continue
        distance = abs(point["grid_x"] - query.grid_x) + abs(point["grid_y"] - query.grid_y)
        if distance <= query.maximum_distance:
            candidates[point["code"]] = {
                "point_code": point["code"], "name": point["name"], "district": point["district"],
                "revision_id": point["revision_id"], "distance": distance, "intake_score": point["intake_score"],
            }
    return candidates


def rank_key(point):
    return point["distance"], -point["intake_score"], point["point_code"]


def ordered_eligible(conn, query):
    return sorted(eligible(conn, query).values(), key=rank_key)


def primary(conn, query):
    return ordered_eligible(conn, query)[:query.max_results]


def fallback(conn, query):
    candidates = eligible(conn, query)
    return [
        candidates[code] for code in fallback_sites(conn, query.material.value) if code in candidates
    ][:query.max_results]


def draw_last_seat(ranked, max_results):
    """保留前 ``max_results-1`` 个常规席位，末位从剩余合格点等概率抽一处。

    返回 ``(selected, draw)``；剩余候选为空时不产生抽签记录（draw 为 None）。
    概率与权重在抽签瞬间冻结：每个剩余候选的抽中概率均为 1/池大小，权重为其倒数。
    """
    regular = ranked[: max_results - 1]
    pool = ranked[max_results - 1 :]
    if not pool:
        return list(ranked[:max_results]), None
    drawn = random.choice(pool)
    pool_size = len(pool)
    probability = 1.0 / pool_size
    draw = {
        "rank": len(regular) + 1,
        "point_code": drawn["point_code"],
        "revision_id": drawn["revision_id"],
        "distance": drawn["distance"],
        "pool_size": pool_size,
        "draw_probability": probability,
        "probability": probability,
        "weight": float(pool_size),
    }
    selected = list(regular) + [drawn]
    for rank, point in enumerate(selected, start=1):
        point["rank"] = rank
        if point["point_code"] == drawn["point_code"]:
            point["draw_probability"] = probability
            point["weight"] = float(pool_size)
    return selected, draw


def get_search_payload(conn, search_id):
    """重建某次搜索的原榜、试投标记与抽签概率（重试/查询共用）。"""
    header = conn.execute(
        f"SELECT {SEARCH_HEADER_COLUMNS} FROM drop_searches WHERE id=%s",
        (search_id,),
    ).fetchone()
    if header is None:
        return None
    exposures = conn.execute(
        """SELECT e.point_code,p.name,p.district,e.revision_id,e.rank,e.distance,r.intake_score,
                  e.draw_probability,
                  d.pool_size AS draw_pool_size,d.weight
           FROM drop_exposures e
                JOIN drop_points p ON p.code=e.point_code
                JOIN drop_revisions r ON r.id=e.revision_id
                LEFT JOIN drop_trial_draws d
                       ON d.search_id=e.search_id AND d.point_code=e.point_code
           WHERE e.search_id=%s ORDER BY e.rank""",
        (search_id,),
    ).fetchall()
    draw = None
    for row in exposures:
        if row["draw_probability"] is not None:
            row["probability"] = row["draw_probability"]
            row["is_draw_slot"] = True
            if draw is None:
                draw = {
                    "rank": row["rank"],
                    "point_code": row["point_code"],
                    "pool_size": row["draw_pool_size"],
                    "draw_probability": row["draw_probability"],
                    "probability": row["draw_probability"],
                    "weight": row["weight"],
                }
        else:
            row["is_draw_slot"] = False
    payload = {
        "search": header,
        "exposures": exposures,
        "trial": bool(header["trial"]),
        "draw": draw,
    }
    if draw is not None:
        # 顶层再放一份，方便调用方直接核对抽中概率与权重
        payload["draw_probability"] = draw["draw_probability"]
        payload["weight"] = draw["weight"]
    return payload


def _insert_impression(conn, query, actor, policy, route, reason, trial_flag, inquiry_no):
    return conn.execute(
        """INSERT INTO drop_searches(event_at,material,grid_x,grid_y,max_results,maximum_distance,
                   policy_id,route,route_reason,requested_by,trial,inquiry_no)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
           RETURNING id""",
        (
            query.event_at, query.material.value, query.grid_x, query.grid_y, query.max_results,
            query.maximum_distance, policy["id"], route.value, reason, actor,
            trial_flag, inquiry_no,
        ),
    ).fetchone()["id"]


def _persist_result(conn, query, actor, policy, route, reason, selected, draw, inquiry_no):
    """在保存点内写入搜索、曝光与抽签记录；咨询号冲突时交由上层回放原榜。"""
    trial_flag = query.trial and route == Route.PRIMARY
    try:
        with conn.transaction():
            search_id = _insert_impression(
                conn, query, actor, policy, route, reason, trial_flag, inquiry_no,
            )
            for rank, point in enumerate(selected, start=1):
                conn.execute(
                    """INSERT INTO drop_exposures(search_id,point_code,revision_id,rank,distance,
                                                  draw_probability)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    (
                        search_id, point["point_code"], point["revision_id"], rank,
                        point["distance"], point.get("draw_probability"),
                    ),
                )
            if draw is not None:
                conn.execute(
                    """INSERT INTO drop_trial_draws
                           (search_id,point_code,revision_id,rank,pool_size,probability,weight)
                       VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        search_id, draw["point_code"], draw["revision_id"], draw["rank"],
                        draw["pool_size"], draw["draw_probability"], draw["weight"],
                    ),
                )
    except UniqueViolation:
        if inquiry_no is None:
            raise
        # 并发同一咨询号：获胜方此刻已提交（唯一索引冲突只会在其提交后抛出）。
        # 用全新的只读连接读取，避免本事务 RR 快照早于获胜方提交而看不到原榜。
        with transaction() as fresh:
            existing = fresh.execute(
                "SELECT id FROM drop_searches WHERE inquiry_no=%s", (inquiry_no,),
            ).fetchone()
            if existing is None:
                raise
            return get_search_payload(fresh, existing["id"])
    return get_search_payload(conn, search_id)


def search(conn, query, actor):
    inquiry_no = (query.inquiry_no or "").strip() or None

    # 同一咨询号的并发或重试：直接拿回原榜与抽中概率，不新增曝光
    if inquiry_no is not None:
        existing = conn.execute(
            "SELECT id FROM drop_searches WHERE inquiry_no=%s", (inquiry_no,),
        ).fetchone()
        if existing is not None:
            return get_search_payload(conn, existing["id"])

    policy = current(conn)
    if policy is None:
        raise DomainError(503, "尚未配置查询策略")

    draw = None
    if policy["mode"] == Route.FALLBACK.value:
        # 人工切换策略：照常给复核清单，不收作试投
        selected, route, reason = fallback(conn, query), Route.FALLBACK, "policy_override"
    elif query.trial:
        try:
            # 试投属于主链路：Redis 故障时与常规检索一样进入复核清单降级，
            # 降级结果不收作试投（不写抽签记录）
            cache.ping()
        except RedisError:
            selected, route, reason = fallback(conn, query), Route.FALLBACK, "cache_failure"
        else:
            # 末位抽签只依赖曝光版合格点快照，结果不进 45 秒缓存，保证各自抽签
            selected, draw = draw_last_seat(ordered_eligible(conn, query), query.max_results)
            route = Route.PRIMARY
            reason = "trial_draw" if draw is not None else "cache_miss"
    else:
        try:
            selected, reason = primary_results(conn, query, lambda: primary(conn, query))
            route = Route.PRIMARY
        except (RedisError, JSONDecodeError):
            # Redis 故障降级：照常给点，但不收作试投
            selected, route, reason = fallback(conn, query), Route.FALLBACK, "cache_failure"

    return _persist_result(
        conn, query, actor, policy, route, reason, selected, draw, inquiry_no,
    )
