# Apifox 导入（生成文章工作台查询与编辑）

本主题独立维护 OpenAPI，**不写入** `docs/geo-generate/apifox/geo-generate.openapi.json`。

## 导入文件

- [`article-workbench.openapi.json`](./article-workbench.openapi.json)：OpenAPI 3.0.3，仅含本主题 **4** 个接口。

## 导入步骤

1. 打开 Apifox 目标项目。
2. **项目设置 → 导入数据 → 选择「OpenAPI / Swagger」**（不要选「Apifox」格式，否则预览会空白）。
3. 选择 `article-workbench.openapi.json`。
4. 建议勾选「覆盖已有接口」或按需合并；导入后检查服务器地址为 `http://127.0.0.1:8000`。

导入后应按 **tags** 分成以下目录：

| 目录 | 接口数 | 覆盖 |
| --- | --- | --- |
| 待优化问题 | 1 | `GET .../optimization-issues` |
| 生成文章 | 3 | `GET/PUT .../articles` |

本地鉴权默认关闭（`API_AUTH_ENABLED=false`）时可直接调试；开启鉴权后在 Apifox 环境变量配置 `Authorization: Bearer <token>`。

## 重新导出

API 变更后，先启动后端，再执行（仓库根目录）：

```bash
backend/.venv/bin/python \
  docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \
  --from-url http://127.0.0.1:8000/openapi.json
```

或进程内导出（无需服务已监听）：

```bash
backend/.venv/bin/python \
  docs/geo-generate/生成文章工作台/2026-08-08-生成文章工作台查询与编辑API/export_openapi.py \
  --from-app
```

## 相关文档

- 接口说明：[`API接口文档.md`](./API接口文档.md)
- 规格：[`SPEC.md`](./SPEC.md)
- 计划：[`PLAN.md`](./PLAN.md)
