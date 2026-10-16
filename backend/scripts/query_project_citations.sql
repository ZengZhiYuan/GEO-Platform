-- =====================================================================
-- 项目近一周引用文章查询（只读，纯 SQL，任何客户端可执行）
--
-- 支持客户端：psql / DBeaver / Navicat / pgAdmin 等均可直接运行，
-- 不再依赖 psql 专属的 \set 变量。
--
-- 参数（改这里即可）：
--   项目 ID = 196（宋城千古情），近 7 个上海自然日（含今天）
--   如需改项目/天数，把下方所有 196 / 7 替换为新值即可（共 4 处）
--
-- 使用方式：
--   1) 阿里云生产库（songcheng-new，schema sc_geo,sc_cloud）：
--        直接执行本文件全部语句
--   2) 开发库（schema 为 public，如 geo-platform）：
--        删除下方 SET search_path 那一行后执行
--   3) 时间列输出为 UTC（collected_at 存储为 UTC）；
--      如需上海时间展示，把 min(o.collected_at) 改为
--      min(o.collected_at AT TIME ZONE 'Asia/Shanghai')
--
-- 口径：
--   - 近一周 = 过去 7 个上海自然日（含今天），按 observation.collected_at 过滤
--   - 引用次数 = 同一篇文章（按规范化 URL 分组）被多少个成功问答（observation）引用，
--     同一问答内重复出现不重复计数
--   - 模力指数 referenceList 全部入库（is_citation=false），因此不按 is_citation 过滤
-- =====================================================================

-- 会话 schema（阿里云生产库 songcheng-new；连 public schema 的开发库请删除本行）
SET search_path TO sc_geo, sc_cloud;

-- ① 窗口起点（UTC）：上海当天 00:00 往前推 6 天。仅用于核对，可不执行。
SELECT (date_trunc('day', NOW() AT TIME ZONE 'Asia/Shanghai')
        - (7 - 1) * INTERVAL '1 day') AT TIME ZONE 'Asia/Shanghai' AS window_start_utc;

-- ② 窗口内命中的 run（核对覆盖情况）
SELECT DISTINCT o.run_id, r.run_no, r.completed_at
FROM geo_observation o
JOIN geo_monitor_run r ON r.id = o.run_id
WHERE o.project_id = 196
  AND o.collected_at >= (date_trunc('day', NOW() AT TIME ZONE 'Asia/Shanghai')
        - (7 - 1) * INTERVAL '1 day') AT TIME ZONE 'Asia/Shanghai'
ORDER BY o.run_id;

-- ③ 主查询：近一周引用文章聚合（按规范化 URL 去重，引用次数降序）
SELECT
    min(c.site_name)                                       AS site_name,   -- 信源平台
    min(COALESCE(c.normalized_domain, c.domain))           AS domain,      -- 域名
    min(c.title)                                           AS title,       -- 标题
    min(c.url)                                             AS url,         -- URL
    count(DISTINCT o.id)                                   AS citation_count, -- 引用次数
    array_to_string(array_agg(DISTINCT o.platform_code), ', ') AS platforms,  -- 出现采集平台
    min(o.collected_at)                                    AS first_cited_at, -- 首次引用时间(UTC)
    max(o.collected_at)                                    AS last_cited_at,  -- 最后引用时间(UTC)
    min(c.source_type)                                     AS source_type,    -- 来源类型
    COALESCE(c.normalized_url, c.url)                      AS group_url       -- 去重键(规范化URL)
FROM geo_observation o
JOIN geo_observation_citation c ON c.observation_id = o.id
WHERE o.project_id = 196
  AND o.status = 'success'
  AND o.collected_at >= (date_trunc('day', NOW() AT TIME ZONE 'Asia/Shanghai')
        - (7 - 1) * INTERVAL '1 day') AT TIME ZONE 'Asia/Shanghai'
  AND COALESCE(c.normalized_url, c.url) IS NOT NULL
GROUP BY COALESCE(c.normalized_url, c.url)
ORDER BY citation_count DESC;
