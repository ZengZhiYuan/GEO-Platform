-- PostgreSQL，只读核对最近两个上海自然内容周；执行前 SET TRANSACTION READ ONLY。
-- 不读取正文/JSON，不按 created_at 归属，不推算历史应出数量。
WITH weeks AS (
    SELECT i,
        (date_trunc('week', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai')
            - i * interval '1 week') AT TIME ZONE 'Asia/Shanghai' AS content_start,
        (date_trunc('week', CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Shanghai')
            - (i - 1) * interval '1 week') AT TIME ZONE 'Asia/Shanghai' AS content_end
    FROM generate_series(1, 2) AS i
), ranked AS (
    SELECT w.i, w.content_start, w.content_end, r.id, r.status,
        r.schedule_execution_log_id,
        row_number() OVER (
            PARTITION BY w.i, r.project_id, r.report_type, r.period_start,
                r.period_end, r.template_code
            ORDER BY r.generation_no DESC, r.id DESC
        ) AS version_rank,
        count(r.id) OVER (PARTITION BY w.i) AS version_rows
    FROM weeks w LEFT JOIN geo_report r
        ON r.period_start = w.content_start AND r.period_end = w.content_end
        AND r.report_type = 'weekly' AND r.template_code = 'competitive_periodic_v2'
        AND NOT r.is_deleted
)
SELECT CASE i WHEN 1 THEN 'last_week' ELSE 'week_before_last' END AS content_week,
    content_start, content_end, max(version_rows) AS version_rows,
    count(id) AS latest_reports,
    count(id) FILTER (WHERE status = 'completed') AS completed,
    count(id) FILTER (WHERE status = 'pending') AS pending,
    count(id) FILTER (WHERE status = 'generating') AS generating,
    count(id) FILTER (WHERE status = 'failed') AS failed,
    count(id) FILTER (WHERE schedule_execution_log_id IS NULL) AS unlinked
FROM ranked WHERE version_rank = 1
GROUP BY i, content_start, content_end ORDER BY i;
