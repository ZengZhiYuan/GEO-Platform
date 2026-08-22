# 作品上传模板新增发稿时间与作者

## 变更摘要

- 作品导入模板新增「发稿时间」「作者」两列（可选）；旧两列模板仍可导入。
- 发稿时间接受 `yyyy-MM-dd HH:mm` / `yyyy-MM-dd HH:mm:ss`，naive 按上海时区
  解释并转 UTC 写入 `geo_tracked_work.published_at`，来源为 `article_record`
  （链接检查不降级覆盖）；非法格式行级 42215 报错。
- 手工添加接口（`POST /works/batch`）同步支持 `author`、`published_at`。
- `geo_tracked_work` 新增 `author VARCHAR(255) NULL`（迁移 geo_monitoring_0047）。
- 作品列表/详情接口新增 `author` 字段；导出「作品汇总」新增「作者」列。

## 契约变化

- `TrackedWorkRead` 新增可空 `author`。
- `TrackedWorkCreateInput` 新增可空 `author`、`published_at`（非法格式 422）。
- 导入模板四列表头；未知表头列仍拒绝。

## 原型影响

- 导入模板与导出列变更，前端下载模板展示无需改交互逻辑。

## 测试

- 解析器单测（格式/时区/非法值）；导入四列与旧模板兼容、行级错误；
  手工添加入库与 422；列表/详情/导出 author；链接检查保留 article_record。

## 生命周期 / README / 配置 / 部署影响

- 无；仅数据库新增可空列，迁移可安全回滚。
