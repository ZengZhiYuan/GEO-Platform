# 作品引用数据上传调整设计

## 目标

调整作品引用 XLS/XLSX 上传接口 POST /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import：

1. 文件内按既有 URL 规范化匹配规则去重，保留首次出现的记录。
2. 当前项目中已存在的有效作品 URL（包含 submitted、redirect、canonical 别名）不再使上传失败，而是跳过并在成功响应中说明。
3. 文章标题保留非空要求，移除 255 字符的应用层和数据库层限制。
4. 文件与业务校验失败的响应必须提供稳定 reason 和可展示的 message。

手工批量接口 POST /works/batch 保持重复 URL 返回 HTTP 409 / 40944 的现有语义；标题限制因复用输入 Schema 同时取消。

## 处理规则

上传首先执行既有的格式、安全、工作表和表头检查。非空数据行保留原始 Excel 行号。

随后使用 build_citation_url_match_key 的 version、sha256、normalized_url 作为文件内去重键：

- 同一键的首次记录进入待创建集合；
- 后续记录不校验标题内容，不写库，作为 duplicate_in_file 返回；
- 空 URL 或不能构造匹配键的 URL 不能去重，按 invalid_url 失败；
- 首次保留记录的标题去首尾空白后必须非空；不再设置字符数上限。

文件内去重完成后，一次查询当前项目未软删除的 TrackedWorkUrlAlias。匹配到的候选记录不写库，作为 duplicate_in_project 返回，并携带 existing_work_id。保留 URL 别名查询是为了让原 URL、重定向 URL、canonical URL 的重复判断与引用匹配语义一致。

剩余记录继续复用现有的 create_works 持久化、链接检查和作品投影调度逻辑，在单一事务中创建。跳过记录不会创建作品、别名、投影状态，也不会投递链接检查。

唯一索引仍是并发保护的最终边界。若预检与提交之间被并发请求插入相同 URL，回滚本次创建、重新查询冲突项、将其转为 duplicate_in_project，再对剩余项重试；重试次数不超过本次候选数加一。非重复的校验错误仍保持原子失败，不写入任何候选作品。

## 接口契约

导入成功仍返回 HTTP 200 和 code=0。即使所有记录都被跳过，上传也成功，created_count 为 0。

~~~json
{
  "code": 0,
  "message": "success",
  "data": {
    "file_name": "works.xlsx",
    "parsed_row_count": 5,
    "unique_row_count": 4,
    "created_count": 3,
    "skipped_count": 2,
    "items": [],
    "skipped_items": [
      {
        "row_no": 4,
        "title": "重复文章",
        "url": "https://example.com/a",
        "reason": "duplicate_in_file",
        "message": "作品链接与文件第 2 行重复，已跳过",
        "duplicate_of_row_no": 2,
        "existing_work_id": null
      },
      {
        "row_no": 6,
        "title": "已追踪文章",
        "url": "https://example.com/b",
        "reason": "duplicate_in_project",
        "message": "作品链接已在当前项目追踪，未重复创建",
        "duplicate_of_row_no": null,
        "existing_work_id": 123
      }
    ],
    "link_check_queued": true,
    "projection_pending_count": 3
  }
}
~~~

parsed_row_count 是所有非空数据行数量；unique_row_count 是文件内去重后的数量；skipped_count 等于 skipped_items 的数量。skipped_items.row_no 使用原始 Excel 物理行号，表头占第 1 行。

非重复的导入错误继续使用 42215。每个 data.errors 项均返回 field、reason、message；能定位到数据行时还返回 row_no。基础设施失败使用安全的 persist_failed 和“导入保存失败，请稍后重试”，不得返回 SQL 或内部异常文本。

## 数据与兼容性

TrackedWorkCreateInput.title 移除 max_length=255；TrackedWork.title 从 VARCHAR(255) 迁移为 TEXT。迁移不修改现有数据，不新增表或索引。XLS/XLSX 文件格式自己的单元格容量限制不属于服务端标题长度限制。

功能分支更新作品引用前端对接接口文档和独立 change-note；不直接更新两份监测侧总文档。前端将跳过项作为上传完成反馈展示，而非失败 toast。

