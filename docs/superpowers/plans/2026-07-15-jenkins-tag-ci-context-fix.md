# Jenkins Tag 与 CI 构建上下文修复实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 Jenkins Tag 子任务被错误切换到 `v1.0.0`，并让 CI 镜像实际包含需要执行的后端测试。

**Architecture:** Jenkinsfile 将当前 SCM Tag 与参数化 Tag 分开解析：SCM Tag 复用默认 Checkout，参数化 Tag 才执行自定义 Checkout。测试镜像使用 `Dockerfile.ci.dockerignore` 覆盖根 `.dockerignore`，仅在 CI 构建上下文中包含 `backend/tests`。

**Tech Stack:** Jenkins Declarative Pipeline、Git Parameter Plugin、Docker BuildKit、pytest 静态部署契约测试。

## Global Constraints

- 在用户明确指定的当前分支 `wzx/test-jenkins-pollscm` 实施。
- 使用 `backend/.venv/bin/python` 执行所有 Python 和 pytest 命令，单次超时最多 60 秒。
- 根 `.dockerignore` 必须继续排除 `backend/tests`、`backend/scripts` 和 `backend/app/test`。
- Jenkins 布尔参数 `RUN_TESTS` 默认值必须为 `false`，关闭时跳过整个 Test Stage。
- 不添加版本排序回退、模拟成功、测试跳过或静默降级。
- 不修改构建、迁移、后台进程启动和 API 切换顺序。
- 不自动 commit、push、merge 或创建 PR。

---

### Task 1: 增加 Jenkins 流水线回归契约

**Files:**
- Modify: `backend/tests/test_deployment_contract.py`
- Verify: `Jenkinsfile`
- Verify: `.dockerignore`

**Interfaces:**
- Consumes: 仓库根目录中的 Jenkinsfile 与 `.dockerignore` 文本。
- Produces: `test_jenkins_uses_scm_tag_without_latest_tag_fallback()` 与 `test_jenkins_ci_context_includes_tests_without_weakening_production_context()`。

- [ ] **Step 1: 写入失败契约测试**

```python
import re


def test_jenkins_uses_scm_tag_without_latest_tag_fallback():
    jenkinsfile = read_root_file("Jenkinsfile")

    assert "env.TAG_NAME?.trim()" in jenkinsfile
    assert "env.BRANCH_NAME?.trim()" in jenkinsfile
    assert "git show-ref --verify --quiet" in jenkinsfile
    assert "params.TAG?.trim()" in jenkinsfile
    assert "git tag --sort=-version:refname" not in jenkinsfile
    assert "if (checkoutRequired)" in jenkinsfile


def test_jenkins_ci_context_includes_tests_without_weakening_production_context():
    jenkinsfile = read_root_file("Jenkinsfile")
    production_ignore = read_root_file(".dockerignore")
    match = re.search(
        r"writeFile file: 'Dockerfile\.ci\.dockerignore', text: \"\"\"(.*?)\"\"\"",
        jenkinsfile,
        re.DOTALL,
    )

    assert match is not None
    ci_entries = {
        line.strip()
        for line in match.group(1).splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "backend/tests" not in ci_entries
    assert "backend/app/test" in ci_entries
    assert "backend/scripts" in ci_entries
    assert "backend/tests" in production_ignore.splitlines()
    assert "rm -f Dockerfile.ci Dockerfile.ci.dockerignore" in jenkinsfile
```

- [ ] **Step 2: 运行测试并确认 RED**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py -k 'jenkins'`

Expected: 两个测试因缺少 SCM Tag 解析与 `Dockerfile.ci.dockerignore` 而失败。

---

### Task 2: 修复 Tag 来源与 Checkout 条件

**Files:**
- Modify: `Jenkinsfile:71-98`
- Test: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Consumes: `env.TAG_NAME`、`env.BRANCH_NAME`、`params.TAG` 与本地 Git Tag refs。
- Produces: `env.SELECTED_TAG`、Tag 来源日志以及布尔变量 `checkoutRequired`。

- [ ] **Step 1: 实现最小 Tag 解析逻辑**

```groovy
def tag = env.TAG_NAME?.trim()
def tagSource = tag ? 'TAG_NAME' : null
def branchName = env.BRANCH_NAME?.trim()

if (!tag && branchName) {
    def branchIsTag = withEnv(["TAG_CANDIDATE=${branchName}"]) {
        sh(
            script: 'git show-ref --verify --quiet "refs/tags/$TAG_CANDIDATE"',
            returnStatus: true
        ) == 0
    }
    if (branchIsTag) {
        tag = branchName
        tagSource = 'BRANCH_NAME'
    }
}

def checkoutRequired = false
if (!tag) {
    tag = params.TAG?.trim()
    tagSource = tag ? '构建参数 TAG' : null
    checkoutRequired = tag != null
}
```

- [ ] **Step 2: 删除排序回退并明确无 Tag 错误**

```groovy
if (!tag) {
    error '''无法确定要构建的 Git Tag。
请从 Jenkins Tag 子任务触发构建，或者在参数化任务中选择 TAG 后重试。'''
}

env.SELECTED_TAG = tag
echo "构建版本 Tag：${env.SELECTED_TAG}（来源：${tagSource}）"
```

- [ ] **Step 3: 只为参数 Tag 执行 Checkout**

```groovy
if (checkoutRequired) {
    checkout([
        $class: 'GitSCM',
        branches: [[name: "refs/tags/${env.SELECTED_TAG}"]],
        userRemoteConfigs: scm.userRemoteConfigs,
        extensions: [[$class: 'CleanCheckout']]
    ])
} else {
    echo "当前 SCM 已检出 Tag ${env.SELECTED_TAG}，跳过重复 Checkout"
}
```

- [ ] **Step 4: 运行 Tag 契约并确认 GREEN**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py -k 'jenkins_uses_scm_tag'`

Expected: `1 passed`。

---

### Task 3: 为 CI 镜像提供独立构建上下文

**Files:**
- Modify: `Jenkinsfile:103-119`
- Test: `backend/tests/test_deployment_contract.py`

**Interfaces:**
- Consumes: Docker 的 `<Dockerfile>.dockerignore` 选择规则。
- Produces: 临时 `Dockerfile.ci.dockerignore`；其内容包含生产无关文件排除项，但不包含 `backend/tests`。

- [ ] **Step 1: 在构建前生成 CI 专属 ignore 文件**

```groovy
writeFile file: 'Dockerfile.ci.dockerignore', text: """.git
.agents
.codex
.cursor
.pytest_cache
.vscode
.codegraph
backend/.venv
backend/.pytest_cache
backend/**/__pycache__
backend/**/*.pyc
backend/tests/_tmp_reports
backend/app/test
backend/scripts
frontend/node_modules
frontend/.next
frontend/dist
frontend/build
data/
docs/
scripts/
.pytest-tmp
pytest-tmp
.env
*.log
"""
```

- [ ] **Step 2: 清理两个 CI 临时文件**

```groovy
sh 'rm -f Dockerfile.ci Dockerfile.ci.dockerignore'
```

- [ ] **Step 3: 运行 CI 上下文契约并确认 GREEN**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py -k 'jenkins_ci_context'`

Expected: `1 passed`。

---

### Task 4: 增加临时测试开关

**Files:**
- Modify: `backend/tests/test_deployment_contract.py`
- Modify: `Jenkinsfile:49-64,126-170,206-217`

**Interfaces:**
- Consumes: Jenkins 布尔参数 `params.RUN_TESTS`。
- Produces: 默认关闭的 `RUN_TESTS` 参数、受控的 Test Stage 和条件 CI 清理。

- [ ] **Step 1: 写入失败契约测试**

```python
def test_jenkins_test_stage_is_disabled_by_default_and_controls_cleanup():
    jenkinsfile = read_root_file("Jenkinsfile")
    test_stage = jenkinsfile.split("stage('Test')", 1)[1].split("stage('Build')", 1)[0]
    post_actions = jenkinsfile.split("post {", 1)[1]

    assert re.search(
        r"booleanParam\(\s*name: 'RUN_TESTS',\s*defaultValue: false,",
        jenkinsfile,
    )
    assert "expression { return params.RUN_TESTS }" in test_stage
    assert "if (params.RUN_TESTS)" in post_actions
    assert 'docker rmi "$CI_IMAGE"' in post_actions
    assert "rm -f Dockerfile.ci Dockerfile.ci.dockerignore" in post_actions
```

- [ ] **Step 2: 运行测试并确认 RED**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py -k 'jenkins_test_stage'`

Expected: 因 Jenkinsfile 尚未声明 `RUN_TESTS` 而失败。

- [ ] **Step 3: 增加默认关闭的布尔参数**

```groovy
booleanParam(
    name: 'RUN_TESTS',
    defaultValue: false,
    description: '是否运行后端监测域回归测试；临时默认关闭。'
)
```

- [ ] **Step 4: 在 `stage('Test')` 的 `steps` 之前插入参数条件**

```groovy
when {
    expression { return params.RUN_TESTS }
}
```

- [ ] **Step 5: 仅在启用测试时清理 CI 资源**

```groovy
always {
    script {
        if (params.RUN_TESTS) {
            sh 'docker rmi "$CI_IMAGE" 2>/dev/null || true'
            sh 'rm -f Dockerfile.ci Dockerfile.ci.dockerignore'
        }
    }
}
```

- [ ] **Step 6: 运行测试并确认 GREEN**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py -k 'jenkins_test_stage'`

Expected: `1 passed`。

---

### Task 5: 回归验证与差异审查

**Files:**
- Verify: `Jenkinsfile`
- Verify: `.dockerignore`
- Verify: `backend/tests/test_deployment_contract.py`
- Verify: `docs/superpowers/specs/2026-07-15-jenkins-tag-ci-context-design.md`
- Verify: `docs/superpowers/plans/2026-07-15-jenkins-tag-ci-context-fix.md`

**Interfaces:**
- Consumes: Tasks 1-3 的全部修改。
- Produces: 测试结果、Jenkinsfile 文本检查、Git diff 与 CodeGraph 状态。

- [ ] **Step 1: 运行部署契约回归**

Run: `backend/.venv/bin/python -m pytest -q backend/tests/test_deployment_contract.py backend/tests/test_docker_build_contract.py`

Expected: 全部通过，无失败或错误。

- [ ] **Step 2: 检查 Jenkinsfile 关键行为**

Run: `rg -n "TAG_NAME|BRANCH_NAME|params.TAG|checkoutRequired|Dockerfile.ci.dockerignore|git tag --sort" Jenkinsfile`

Expected: 存在前三类 Tag 来源、条件 Checkout 与 CI 专属 ignore；不存在 `git tag --sort`。

- [ ] **Step 3: 检查修改范围**

Run: `git diff --check && git status --short && git diff -- Jenkinsfile backend/tests/test_deployment_contract.py docs/superpowers/specs/2026-07-15-jenkins-tag-ci-context-design.md docs/superpowers/plans/2026-07-15-jenkins-tag-ci-context-fix.md`

Expected: 无空白错误；只有本任务文件发生变化；部署顺序未改变。

- [ ] **Step 4: 同步已有 CodeGraph 索引**

Run: `codegraph status && codegraph sync && codegraph status`

Expected: 命令完成；若索引同步失败，记录实际错误但不覆盖测试结论。

## 自审结论

- 设计中的 Tag 来源、Checkout 条件、明确失败、CI/生产隔离、测试开关和条件清理均有对应步骤。
- 未包含 TBD、TODO、模糊错误处理或未定义接口。
- 变量名 `tag`、`tagSource`、`branchName` 与 `checkoutRequired` 在各步骤保持一致。
- 未安排 Git commit、push、merge 或子代理执行。
