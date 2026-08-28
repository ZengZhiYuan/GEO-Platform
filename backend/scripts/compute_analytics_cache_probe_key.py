"""计算 analytics 页面缓存探测键（只读：不连接 Redis、不写数据库）。

发布 smoke 专用（见 docs/change-notes/competitor-lifecycle-metric-scope.md
§6.1 发布前探针 / §6.2 上线后 smoke）：在旧版本与新版本上以完全相同的
项目 / 端点 / 参数计算精确缓存键，供 redis-cli 对该精确键检查与清理；
禁止对生产 Redis 全库扫描。

键与运行时 ``cache_aside_get_or_build`` 同源：

- ``observation_readers.resolve_reader_scope``：公共 cohort + 品牌比较范围解析；
- ``_observation_canonical_window_days``：标准 7 / 30 天窗口判定；
- ``is_canonical_endpoint_params``：canonical 参数判定（非 canonical 不缓存）；
- ``build_analytics_cache_key``：namespace + data/scope 双指纹 + endpoint + params hash。

用法示例（与发布前探针步骤一致）：

    NACOS_ENABLED=false DATABASE_URL=... python backend/scripts/compute_analytics_cache_probe_key.py \
        --project-id 42 --endpoint dashboard_overview \
        --start-at 2026-08-01T00:00:00 --end-at 2026-08-31T00:00:00

输出 JSON 记录精确键、namespace、双指纹与窗口；退出码 2/3 表示参数不构成
可缓存请求（非标准窗口或非 canonical 参数），探针不应产生键。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Ensure ``backend/`` is importable when invoked as a script path.
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(_BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(_BACKEND_ROOT))

from app.core.config import get_settings  # noqa: E402
from app.core.database import SessionLocal  # noqa: E402
from app.geo_monitoring.services import observation_readers  # noqa: E402
from app.geo_monitoring.services.analytics_cache import (  # noqa: E402
    _CANONICAL_ENDPOINT_PARAMS,
    _CACHE_KEY_PREFIX,
    _observation_canonical_window_days,
    build_analytics_cache_key,
    is_canonical_endpoint_params,
    standard_window_bounds,
)


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-id", type=int, required=True)
    parser.add_argument(
        "--endpoint",
        required=True,
        choices=sorted(_CANONICAL_ENDPOINT_PARAMS),
        help="canonical 缓存端点（与页面服务一致）",
    )
    parser.add_argument(
        "--window-days",
        type=int,
        choices=(7, 30),
        default=7,
        help="标准缓存窗口（7/30 天）；自动按项目时区取整日边界",
    )
    parser.add_argument(
        "--start-at",
        type=_parse_iso,
        help="ISO 时间（需与 standard_window_bounds 完全一致，含微秒）；默认按 --window-days 计算",
    )
    parser.add_argument(
        "--end-at",
        type=_parse_iso,
        help="ISO 时间（需与 standard_window_bounds 完全一致，含微秒）；默认按 --window-days 计算",
    )
    parser.add_argument(
        "--prompt-ids",
        type=lambda raw: tuple(sorted(int(item) for item in raw.split(",") if item)),
        default=None,
        help="逗号分隔问题 ID（仅 dashboard_overview 允许参与键）",
    )
    parser.add_argument(
        "--platform-codes",
        type=lambda raw: tuple(sorted({item for item in raw.split(",") if item})),
        default=None,
        help="逗号分隔平台编码（仅 dashboard_overview 允许参与键）",
    )
    parser.add_argument(
        "--params-json",
        default=None,
        help="精确 params JSON（覆盖默认 canonical 参数；用于非默认端点排查）",
    )
    args = parser.parse_args()

    cfg = get_settings()
    if not cfg.ANALYTICS_CACHE_ENABLED:
        print(
            json.dumps(
                {
                    "ok": False,
                    "reason": "ANALYTICS_CACHE_ENABLED=false：运行时不写缓存，无键可探",
                },
                ensure_ascii=False,
            )
        )
        return 1

    params = json.loads(args.params_json) if args.params_json else None
    if params is None:
        params = dict(_CANONICAL_ENDPOINT_PARAMS[args.endpoint])
        if args.prompt_ids:
            params["prompt_ids"] = list(args.prompt_ids)
        if args.platform_codes:
            params["platform_codes"] = list(args.platform_codes)

    if not is_canonical_endpoint_params(args.endpoint, params):
        print(
            json.dumps(
                {
                    "ok": False,
                    "reason": "non-canonical params：运行时不缓存该请求，探针无键",
                    "endpoint": args.endpoint,
                    "params": params,
                },
                ensure_ascii=False,
            )
        )
        return 3

    db = SessionLocal()
    try:
        project, scope, _data_scope = observation_readers.resolve_reader_scope(
            db,
            project_id=args.project_id,
            start_at=args.start_at,
            end_at=args.end_at,
            prompt_ids=args.prompt_ids,
            platform_codes=args.platform_codes,
        )
    finally:
        db.close()

    now = datetime.now(ZoneInfo(project.timezone))
    start_at = args.start_at
    end_at = args.end_at
    if start_at is None or end_at is None:
        start_at, end_at = standard_window_bounds(
            project.timezone, args.window_days, now=now
        )
    window = _observation_canonical_window_days(
        timezone_name=project.timezone,
        start_at=start_at,
        end_at=end_at,
        now=now,
    )
    if window is None:
        print(
            json.dumps(
                {
                    "ok": False,
                    "reason": "non-canonical window：需标准 7/30 天完整窗口"
                    "（与 standard_window_bounds 完全一致，含微秒）",
                    "start_at": str(start_at),
                    "end_at": str(end_at),
                },
                ensure_ascii=False,
            )
        )
        return 2

    data_fp = scope.data_fingerprint
    meta_fp = scope.scope_meta_fingerprint
    key = build_analytics_cache_key(
        project=project,
        window_days=window,
        revision=f"{data_fp}:{meta_fp}",
        endpoint=args.endpoint,
        params=params,
        data_fingerprint=data_fp,
        scope_meta_fingerprint=meta_fp,
    )
    print(
        json.dumps(
            {
                "ok": True,
                "namespace": _CACHE_KEY_PREFIX,
                "tenant_id": project.tenant_id if project.tenant_id is not None else 0,
                "project_id": project.id,
                "window_days": window,
                "endpoint": args.endpoint,
                "params": params,
                "data_fingerprint": data_fp,
                "scope_meta_fingerprint": meta_fp,
                "key": key,
                "computed_at": datetime.now(timezone.utc).isoformat(),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
