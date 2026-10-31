# 自定义骨架文章生成探查脚本

> 状态：已实施（2026-08-22）

## 1. 背景与目标

现有 `backend/scripts/geo_generate/article_gen_probe.py` 已复用生产文章生成核心链路：实时上下文物化、文章生成 Prompt、ChatModel、知识库 RAG 与 `run_article_agent`，但骨架只能从数据库当前成功指南读取。

本次为该只读探查脚本增加自定义 Markdown 骨架注入，用于在不改动数据库骨架和文章状态的前提下，验证指定骨架在真实文章生成链路中的效果。

## 2. 已确认决策

| # | 决策 |
| --- | --- |
| D1 | 复用现有 `article_gen_probe.py`，不新建平行的文章生成实现 |
| D2 | 新增可选 `--skeleton-md <path>`；传入时以 UTF-8 读取并优先使用自定义骨架 |
| D3 | 自定义骨架模式不要求数据库存在当前成功骨架；其他文章、品牌、选题、发布配置、知识、链接与竞品上下文仍从 `article_id` 对应的实时数据读取 |
| D4 | 未传 `--skeleton-md` 时保持原行为，仍从数据库精确匹配当前成功骨架 |
| D5 | 继续调用生产 `build_article_generation_prompts`、`build_article_chat_model`、`HttpKnowledgeBaseClient` 和 `run_article_agent` |
| D6 | 脚本只读：不认领或改写文章状态，不写数据库，不投递 broker / Worker |
| D7 | 未传 `--out` 时，默认输出目录按 `article_id`、一级类型和二级类型编码命名为仓库根目录 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`；无二级类型时省略二级段，不受启动时工作目录影响 |
| D10 | `--skeleton-md` 文件名符合 `一级类型__二级类型.md` 时，输出目录优先使用文件名中的类型；无法解析时回退文章配置 |
| D8 | 自定义文件不存在、不是普通文件、非 UTF-8 或内容为空时，必须在 LLM / 知识库调用前失败 |
| D9 | 数据库与 LLM 凭据只从环境变量或现有 Settings 读取，不写入仓库和输出文件 |

## 3. CLI 契约

```bash
APP_TIMEZONE=UTC \
GEO_PROBE_DB_URL='postgresql+psycopg2://<user>:<password>@<host>:5432/<db>' \
backend/.venv/bin/python backend/scripts/geo_generate/article_gen_probe.py \
  --article-id 123 \
  --skeleton-md /absolute/path/to/custom-skeleton.md
```

可继续使用 `--out`、`--max-steps`、`--no-trace` 与 `--verbose`。`--out` 未传时按 `article_id`、一级类型和二级类型编码输出到仓库根目录 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`；无二级类型时省略二级段。传入 Stage C 生成的 `form_howto__guide_destination.md` 时，目录类型取文件名中的 `form_howto` / `guide_destination`。

## 4. 处理流程

```text
article_id + 只读数据库上下文 + 可选 skeleton.md
                         ↓
        自定义骨架优先，否则读数据库当前骨架
                         ↓
          build_article_generation_prompts
                         ↓
       run_article_agent + search_knowledge RAG
                         ↓
      .tmp/article_<article_id>_<article_type_code>_<article_subtype_code>/文章、Prompt、可选轨迹
```

## 5. 输出

- `<article_id>.md`：生成文章 Markdown。
- `<article_id>_prompts.md`：实际使用的 System / User Prompt，用于核对自定义骨架注入。
- `article_<article_id>_<timestamp>.txt`：未传 `--no-trace` 时的 Agent 运行轨迹。

## 6. 测试接缝与验收

通过脚本 CLI 及其输出文件观测行为，外部 LLM、知识库和数据库适配器在自动化测试中替换，不产生真实网络请求。

1. `--skeleton-md` 内容原样进入文章生成 Prompt，数据库骨架不再出现。
2. 数据库没有可用骨架时，提供合法自定义骨架仍能构建上下文。
3. 缺失、目录、非 UTF-8 或空白 Markdown 在外部调用前返回非零状态。
4. 不传 `--skeleton-md` 时原数据库骨架流程保持不变。
5. 从仓库根目录或 `backend/` 启动时，默认输出均指向仓库根目录 `.tmp/article_<article_id>_<article_type_code>_<article_subtype_code>`；无二级类型时省略二级段。
6. 传入 `form_howto__guide_destination.md` 等标准 Stage C 骨架文件时，默认输出目录使用文件名中的一级/二级类型。
