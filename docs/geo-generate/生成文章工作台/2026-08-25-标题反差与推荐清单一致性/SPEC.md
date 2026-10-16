# SPEC：标题反差与推荐清单一致性

## 目标

标题/开头当反差点名的地标，正文只能当行程搭配，不能进推荐清单当独立条目。

## 范围

- 文章生成 system prompt
- 骨架 synthesize system prompt（`SKELETON_SYNTHESIZE_PROMPT_VERSION` 7→8）

## 非目标

- 生成后自动校验重试
- 改竞品名单或知识大纲注入
- 自动重跑已落库骨架（需运营/探查重跑后生效）
