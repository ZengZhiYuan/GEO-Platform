# 平台展示名：百度文心

## 变更类型

- 修改：模力指数 `molizhishu_baiduai_web` / `base_platform=baiduai` 展示名口径

## 字段 / 口径

| 项 | 旧值 | 新值 |
| --- | --- | --- |
| `platform-endpoints` 分组 `base_platform_label`（`baiduai`） | 百度 AI+ | 百度文心 |
| `geo_ai_platform.platform_name`（`molizhishu_baiduai_web`）种子 / 默认映射 | 百度 AI+ | 百度文心 |
| 项目列表 `platform_endpoints[].platform_name`、数据大盘 `platforms[].platform_name` | 跟随展示名解析 | 统一为「百度文心」 |

`platform_code` / `base_platform` / 模力指数 provider 标识仍为 `baiduai`，仅中文展示名变更。

## API 文档需同步位置

- `docs/API接口文档.md` 模力指数平台对照表中 `molizhishu_baiduai_web` 展示名列：`百度 AI+` → `百度文心`

## 自动化测试

- `backend/tests/geo_monitoring/test_metadata_api.py`
- `backend/tests/geo_monitoring/test_project_overview_api.py`
- `backend/tests/geo_monitoring/test_dashboard_api.py`
- 未新增独立测试文件

## 其他文档

- `docs/geo-platform_schema.sql`、`docs/PostgreSQL远程建表操作文档_无需部署代码.md` 已同步
- 已落地库可执行：`UPDATE geo_ai_platform SET platform_name = '百度文心' WHERE platform_code = 'molizhishu_baiduai_web';`
