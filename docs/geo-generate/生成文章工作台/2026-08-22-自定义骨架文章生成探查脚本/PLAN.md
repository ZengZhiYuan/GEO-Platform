# 自定义骨架文章生成探查脚本 — 实施计划

> 状态：全部完成（2026-08-22）  
> 规格：见同目录 `SPEC.md`

## Step 1：Red — 锁定 CLI 与文件行为

- [x] 新增 `backend/tests/geo_generate/test_article_gen_probe.py`。
- [x] 验证 `--skeleton-md` 可解析、UTF-8 非空文件可读取。
- [x] 验证自定义骨架覆盖数据库骨架，且进入生产 Prompt 构建器。
- [x] 验证自定义模式不依赖数据库成功骨架。
- [x] 验证缺失、目录、非 UTF-8 与空白文件受控失败。
- [x] 验证默认输出按 `article_id`、一级类型和二级类型编码指向仓库根目录 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`，无二级类型时省略二级段。
- [x] 验证 Stage C 骨架文件名 `一级类型__二级类型.md` 优先决定默认输出目录类型，普通文件名回退文章配置。

## Step 2：Green — 最小实现

- [x] 为 `article_gen_probe.py` 新增 `--skeleton-md Path`。
- [x] 实现 UTF-8 非空 Markdown 读取与受控错误。
- [x] 为探查上下文加入可选骨架覆盖；自定义模式跳过数据库骨架查询。
- [x] 将默认输出目录改为基于仓库根目录的绝对路径。
- [x] 在启动摘要中显示骨架来源，不输出凭据。

## Step 3：文档与回归

- [x] 更新 `docs/geo-generate/FEATURE_CHANGES.md`。
- [x] 运行新增脚本专项测试，单次超时 60 秒。
- [x] 运行文章生成 Prompt / Context / Agent 相关回归。
- [x] 运行 Ruff、`py_compile`、`git diff --check`。
- [x] 执行 `codegraph status`、`codegraph sync`、`codegraph status`。
- [x] 检查工作树无无关改动与敏感信息。
