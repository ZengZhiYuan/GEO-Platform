# Apifox 导入（GEO 生成域）

## 导入文件

- [`geo-generate.openapi.json`](./geo-generate.openapi.json)：OpenAPI 3.x，仅含 `/api/geo-generate` 共 **38** 个接口。

## 导入步骤

1. 打开 Apifox 目标项目。
2. **项目设置 → 导入数据 → 选择「OpenAPI / Swagger」**（不要选「Apifox」格式，否则预览会空白）。
3. 选择 `geo-generate.openapi.json`。
4. 建议勾选「覆盖已有接口」或按需合并；导入后检查服务器地址为 `http://127.0.0.1:8000`。

导入后应按 **tags** 分成以下目录（对应页面模块）：

| 目录 | 接口数 | 覆盖 |
| --- | --- | --- |
| 素材库 | 5 | materials |
| 品牌形象 | 2 | profile |
| 品牌知识 | 3 | knowledge-items、ai-summaries |
| 图片分组 | 3 | image-groups |
| 图片库 | 4 | images |
| 链接 | 3 | links |
| 竞品 | 7 | competitors |
| 处理任务 | 2 | kb-tasks |
| 作品引用追踪 | 9 | citation-tracking |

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
- 规格：[`../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md`](../品牌知识库/2026-08-05-品牌知识库API设计/SPEC.md)
- 作品引用追踪规格：[`../作品引用追踪/2026-08-07-作品引用追踪/SPEC.md`](../作品引用追踪/2026-08-07-作品引用追踪/SPEC.md)
