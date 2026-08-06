# 移除 `/conversation-questions` 的 `platformCodes` 入参别名

日期：2026-08-05

## 契约变化

- `GET /projects/{project_id}/conversation-questions` 移除 camelCase 兼容入参
  `platformCodes`，仅保留 snake_case `platform_codes`（语义不变：平台端编码，
  可重复 query）。
- 同文件其他接口（`.../answers`、`.../evaluation-tags`、`.../export`）的
  `platformCodes` 别名本次未动，保持现状。

## 影响

- API 文档从未记录过 `platformCodes`（文档只写 `platform_codes`），前端代码
  无 `platformCodes` 调用方；已确认测试与文档无引用，属纯别名清理，无迁移。
- 若存在外部调用方使用 `platformCodes`，需改用 `platform_codes`。

## 测试

- `backend/tests/geo_monitoring/test_conversations_api.py` 全量通过
  （13 passed, 27 skipped），无测试依赖该别名。

## 文档与集成影响

- 无需改 `docs/API接口文档.md`（未记录该别名）。
