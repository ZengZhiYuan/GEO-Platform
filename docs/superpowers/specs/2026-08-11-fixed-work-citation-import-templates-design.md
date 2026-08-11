# 作品引用追踪固定导入模板设计

## 背景

作品引用追踪当前通过下载接口在请求期间分别使用 `xlwt` 和 `openpyxl` 动态生成 `.xls`、`.xlsx` 导入模板。模板内容虽然固定，但每个实例仍重复执行生成逻辑，模板本身也无法作为独立制品参与代码审查和版本追踪。

本次将两种格式改为仓库内固定资源文件，随应用代码和 Docker 镜像发布。各实例读取相同字节，避免模板内容因运行环境或依赖版本不同而漂移。

## 目标

- 在仓库中维护一份固定 `.xls` 模板和一份固定 `.xlsx` 模板。
- 下载接口直接返回固定文件字节，不在请求期间创建 Workbook。
- 保持既有接口路径、查询参数、媒体类型和下载文件名不变。
- 保证固定文件是真实 Excel 格式，并能通过现有作品导入链路重新导入。

## 非目标

- 不把模板迁移到 OSS、Nacos 或外部可配置目录。
- 不改变模板列定义、导入校验规则或作品数据结构。
- 不新增模板管理、在线编辑或模板版本查询接口。
- 不修改前端下载交互。

## 资源与发布

固定资源存放在监测域内部：

- `backend/app/geo_monitoring/assets/works-import-template.xls`
- `backend/app/geo_monitoring/assets/works-import-template.xlsx`

两个文件均使用单个 `Sheet1` 工作表，只有“文章链接”“文章标题”两列表头，不包含演示数据。Docker 构建会复制整个 `backend` 目录，因此资源文件随应用镜像发布，无需新增挂载或部署配置。

模板内容变更必须直接替换仓库文件并进入正常代码评审，使模板字节与应用版本一一对应。

## 下载数据流

1. 客户端继续调用 `GET /api/geo-monitoring/projects/{project_id}/citation-tracking/works/import-template`。
2. 后端继续校验项目和租户访问权限。
3. `format=xls` 时选择固定 `.xls` 文件；缺失或使用默认值时选择固定 `.xlsx` 文件。接口现有参数校验仍只接受 `xls | xlsx`。
4. 文件服务从基于当前模块定位的固定 `assets` 目录读取字节。
5. API 使用既有媒体类型和 `Content-Disposition` 返回附件。

接口保持以下下载文件名：

- `works-import-template.xls`
- `works-import-template.xlsx`

## 错误处理

固定资源缺失或不可读属于构建、打包或部署缺陷。系统不得回退为动态生成，否则不同实例可能返回不同内容。错误应直接暴露并进入服务端错误监控，由发布流程修复资源完整性。

## 兼容性

- API 路径和 `format` 参数不变。
- `.xls` 响应仍使用 `application/vnd.ms-excel`。
- `.xlsx` 响应仍使用 `application/vnd.openxmlformats-officedocument.spreadsheetml.sheet`。
- 前端仍按 Blob 处理响应，并可继续从 `Content-Disposition` 读取文件名。
- 上传导入仍由 `xlrd` 解析 `.xls`，由 `openpyxl` 解析 `.xlsx`；本次只改变模板下载来源。

## 验证

- 分别断言 `build_import_template("xls")` 和 `build_import_template("xlsx")` 返回的字节与仓库资源完全一致。
- 阻止测试期间调用 Workbook 创建方法，证明下载路径不再动态生成模板。
- 通过既有下载接口验证文件签名、媒体类型和下载文件名。
- 使用下载得到的两个模板走现有导入解析，确认均为真实格式且可重新导入。
- 检查 Docker 构建契约仍会复制 `backend` 目录，从而包含固定资源。

## 验收标准

- 任意实例在同一应用版本下返回完全相同的模板字节。
- 下载接口不执行 `xlwt.Workbook()` 或 `openpyxl.Workbook()`。
- 两种格式均可由 Excel 打开，并满足现有导入器的格式与表头校验。
- 不引入数据库迁移、配置项或外部存储依赖。
