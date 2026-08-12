# 新作品链接状态默认正常设计

## 背景

作品引用追踪当前将新建作品的 `link_status` 初始化为 `checking`，接口展示为“待检查”。在暂未提供受控出网代理、无法执行自动链接检查的环境中，新增作品会长期停留在该状态。

本次需求明确将**新作品**的默认链接状态调整为 `normal`；既有、从未实际检查的 `checking` 记录通过接口有效状态归一为 `normal`，同时禁止修改任何既有远程数据库记录。

## 目标

- 手工批量添加和文件导入创建的新作品默认写入 `link_status=normal`。
- 新作品列表和详情返回 `link_status_label=正常`。
- 既有 `link_status=checking` 且 `last_checked_at=null` 的作品，由接口统一返回并筛选为 `normal/正常`。
- 数据库列的 ORM 默认值和服务端默认值同步调整为 `normal`，避免不同写入路径产生不同默认状态。
- 既有 `checking`、`unknown`、`normal`、`invalid` 记录保持原值。
- 自动链接检查及其后续状态转换逻辑保持不变。

## 状态语义

接口有效状态 `normal` 将同时包含三类记录：

1. 已完成链接检查且最近结果可访问的作品：`last_checked_at` 非空；
2. 本次变更后新建、尚未执行链接检查的作品：`last_checked_at` 为空。
3. 变更前创建、数据库仍为 `checking` 且从未执行检查的作品：`last_checked_at` 为空。

因此，调用方不能再仅依据 `link_status=normal` 判断链接已经完成检查；需要结合 `last_checked_at`。本次不新增额外公开字段，也不修改筛选参数。

接口有效状态按以下规则确定：

```text
stored_link_status=checking AND last_checked_at=null → normal
其他状态 → stored_link_status
```

`checking` 且已有检查时间的记录、以及所有 `unknown` 记录均不归一为 `normal`，避免掩盖真实检查异常。

## 设计

### 创建路径

- `TrackedWork.link_status` 的 ORM 默认值改为 `normal`。
- 作品批量创建服务的显式初始值改为 `normal`；文件导入继续复用该创建服务。
- 创建响应、作品列表和作品详情使用统一有效状态函数；新作品及既有未检查 `checking` 作品返回 `normal/正常`。

### 数据库迁移

- 新增 Alembic revision `geo_monitoring_0044`，下接当前 `geo_monitoring_0043`。
- upgrade 仅把 `geo_tracked_work.link_status` 的数据库默认值改为 `normal`。
- downgrade 仅把数据库默认值恢复为 `checking`。
- migration 中不得出现对既有行的 `UPDATE`、回填或状态重写。

### 自动检查

- `work_tracking` Actor、调度扫描、受控代理要求和链接检查状态转换不改。
- 后续实际检查仍可把新作品更新为 `normal`、`invalid` 或 `unknown`。
- `WORK_TRACKING_LINK_CHECK_ENABLED=false` 时，新作品维持默认 `normal`，且 `last_checked_at` 保持为空。

### API与筛选

- `link_status` 完整枚举仍为 `checking|normal|invalid|unknown`。
- 列表和导出筛选仍只接受 `normal|invalid`。
- `normal` 筛选在数据库查询层匹配 `link_status=normal`，以及 `link_status=checking AND last_checked_at IS NULL`。
- `invalid` 筛选仍只匹配 `link_status=invalid`。
- 详情、列表、导出和筛选必须使用同一有效状态规则，避免展示与筛选不一致。
- 不批量修改既有 `checking/unknown`；已有检查时间的 `checking` 和全部 `unknown` 仍可能显示“待检查”。

## 测试

按 Red-Green TDD 实施：

1. 修改作品创建API测试，先断言新作品返回 `link_status=normal`、`link_status_label=正常`、`last_checked_at=null`，验证现有实现失败。
2. 为既有 `checking + last_checked_at=null` 记录增加失败测试，断言列表和详情返回 `normal/正常`，且 `normal` 筛选可以命中。
3. 增加反例测试：`checking + last_checked_at非空` 与 `unknown` 不得归一为 `normal`，也不得被 `normal` 筛选命中。
4. 增加或调整模型默认值测试，锁定 ORM 默认语义。
5. 增加迁移契约测试，断言新 revision 只修改 server default，且不存在历史数据 `UPDATE`。
6. 运行作品引用追踪API、模型、链接检查及迁移专项测试，确认检查后的状态转换未回归。

## 文档

- 新增监测侧 change-note `docs/change-notes/work-citation-default-normal.md`，记录状态语义、API影响、迁移和验证方式。
- 同步更新作品引用追踪前端对接真源，明确 `normal` 的有效状态归一规则及 `last_checked_at` 的判断方式。
- 不直接修改监测总API文档和原型映射；由集成分支依据 change-note 统一同步。

## 非目标

- 不修改远程测试数据库或生产数据库中的既有作品状态；既有记录只做读路径有效状态归一。
- 不执行 Alembic upgrade、URL哈希回填或任何远程数据库写入。
- 不删除 `checking` 或 `unknown` 枚举。
- 不绕过受控代理安全要求。
- 不修改前端页面。

## 验收标准

- 新作品默认返回“正常”，且 `last_checked_at=null`。
- 既有 `checking + last_checked_at=null` 返回并筛选为“正常”，数据库原值不变。
- 已有检查时间的 `checking` 和全部 `unknown` 不被错误归一。
- 既有状态数据不受迁移影响，migration不包含历史状态更新。
- 数据库、ORM和创建服务默认值一致为 `normal`。
- 自动链接检查行为及四态枚举保持兼容。
- 相关专项测试通过，diff不包含远程凭据、无关改动或乱码。
