# Apifox 导入（GEO 生成域）

## 导入文件

- [`geo-generate.openapi.json`](./geo-generate.openapi.json)：OpenAPI 3.x，含全部 `/api/geo-generate` 接口（当前 **38** 个 operation）。

## 导入步骤

1. 打开 Apifox 目标项目。
2. **项目设置 → 导入数据 → 选择「OpenAPI / Swagger」**（不要选「Apifox」格式，否则预览会空白）。
3. 选择 `geo-generate.openapi.json`。
4. 建议勾选「覆盖已有接口」或按需合并；导入后检查服务器地址为 `http://127.0.0.1:8000`。

导入后应按 **tags**（`一级/二级`）分成两级目录：

### 知识库

| 目录 | 接口数 | 覆盖 |
| --- | --- | --- |
| 知识库/素材库 | 5 | materials |
| 知识库/品牌形象 | 2 | profile |
| 知识库/品牌知识 | 3 | knowledge-items、ai-summaries |
| 知识库/图片分组 | 3 | image-groups |
| 知识库/图片库 | 4 | images |
| 知识库/链接 | 3 | links |
| 知识库/竞品 | 7 | competitors（含 sync、generate-aliases） |
| 知识库/处理任务 | 2 | kb-tasks |

### 生成工作台

| 目录 | 接口数 | 覆盖 |
| --- | --- | --- |
| 生成工作台/待优化问题 | 1 | optimization-issues |
| 生成工作台/优化分析 | 1 | optimization-analysis-runs |
| 生成工作台/骨架分析 | 1 | skeleton-analysis-runs（同步 Stage A，分类/组合异步） |
| 生成工作台/文章管理 | 4 | articles 列表 / 详情 / 保存 / 软删 |
| 生成工作台/文章生成 | 2 | article-config-candidates、generate-articles |

本地鉴权默认关闭（`API_AUTH_ENABLED=false`）时可直接调试；开启鉴权后在 Apifox 环境变量配置 `Authorization: Bearer <token>`。

## 重新导出

API 变更后，先启动后端，再执行：

```bash
# 仓库根目录
backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py \
  --from-url http://127.0.0.1:8000/openapi.json
```

或进程内导出（无需服务已监听）：

```bash
backend/.venv/bin/python docs/geo-generate/apifox/export_openapi.py --from-app
```

## 相关文档

- 接口说明：[`../API接口文档.md`](../API接口文档.md)
- 品牌知识库规格：[`../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`](../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md)
- 生成文章工作台：[`../生成文章工作台/`](../生成文章工作台/)
