# Production Tag Alignment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ensure each `Jenkinsfile.prod` release checks out the same selected Git Tag on the production server before it runs Docker Compose.

**Architecture:** The Jenkins agent continues to build and transfer `geo-platform-backend:${SELECTED_TAG}`. Inside the remote `REMOTE_DEPLOY` heredoc, the production directory validates the Tag, refuses tracked working-tree modifications, fetches just that Gitee tag, checks it out detached, and verifies that `HEAD` resolves to the tag commit before Compose validation, task guarding, migration, and service restart.

**Tech Stack:** Jenkins Declarative Pipeline/Groovy, Bash, Git, Docker Compose, pytest.

## Global Constraints

- The production server must use `refs/tags/${SELECTED_TAG}`, never `origin/test` or `origin/main`, for release source files.
- Do not use `git reset --hard` or `git clean` in the production deployment directory.
- `.env`, report data, and other untracked operational files must not be deleted by the release flow.
- The remote `admin` account needs only read access to Gitee `origin`; no credential value may be logged.
- Tag alignment must finish before `docker compose config --quiet`.

---

### Task 1: Align the production deployment source with the selected Tag

**Files:**
- Modify: `backend/tests/test_deployment_contract.py:388-434`
- Modify: `Jenkinsfile.prod:362-371`
- Modify: `README.md:389-410`
- Modify: `docs/geo-monitor/AI应用监测平台操作手册.md:212-221`

**Interfaces:**
- Consumes: Jenkins environment variable `SELECTED_TAG` and the existing Gitee remote named `origin` in `PROD_DEPLOY_PATH`.
- Produces: A detached remote worktree whose `HEAD` equals `${SELECTED_TAG}^{commit}` before Docker Compose begins.

- [ ] **Step 1: Write the failing deployment contract test**

Add a `test_prod_jenkins_syncs_deploy_path_to_selected_tag_before_compose_config` test that extracts `REMOTE_DEPLOY` from `Jenkinsfile.prod` and asserts all of the following:

```python
assert 'git status --porcelain --untracked-files=no' in remote_deploy
assert 'refs/tags/${SELECTED_TAG}:refs/tags/${SELECTED_TAG}' in remote_deploy
assert 'git checkout --detach "refs/tags/${SELECTED_TAG}"' in remote_deploy
assert 'TAG_COMMIT="$(git rev-parse "${SELECTED_TAG}^{commit}")"' in remote_deploy
assert 'git reset --hard' not in remote_deploy
assert 'git clean' not in remote_deploy
assert remote_deploy.index('git checkout --detach') < remote_deploy.index('docker compose config --quiet')
```

- [ ] **Step 2: Run the focused test to confirm it fails**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py -k prod_jenkins_syncs_deploy_path_to_selected_tag_before_compose_config
```

Expected: failure because the current production heredoc has no Tag fetch or detached checkout.

- [ ] **Step 3: Implement the remote Tag alignment block**

Immediately after `cd "$PROD_DEPLOY_PATH"`, add Bash that validates the Tag against `^v[0-9A-Za-z._-]+$`, checks the repository and tracked clean state, fetches the exact tag with `git fetch --no-tags origin`, detached-checks out `refs/tags/${SELECTED_TAG}`, compares `HEAD_COMMIT` and `TAG_COMMIT`, and only then continues to `export APP_IMAGE_TAG` and Compose.

- [ ] **Step 4: Update operations documentation to present the alignment as automated behavior**

Keep the manual command block as a recovery/verification path, but replace statements that say the Jenkinsfile change is pending. State that the production pipeline performs the same Tag alignment automatically and that failure to fetch or validate the Tag terminates the release before Compose.

- [ ] **Step 5: Run focused and deployment regression tests**

Run:

```powershell
backend\.venv\Scripts\python.exe -m pytest -q backend\tests\test_deployment_contract.py
docker compose config --services
git diff --check
```

Expected: all deployment contract tests pass, Compose lists every restart service, and the diff has no whitespace errors.

- [ ] **Step 6: Commit**

Do not commit unless the user explicitly requests it. If requested, stage the four implementation files and this plan, then use:

```text
fix(deploy): align production source with selected tag
```
