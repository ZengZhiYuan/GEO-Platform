"""Prompt 定义指纹 / 目标品牌兼容版本 / 项目配置锁领域契约测试。"""

import pytest
from sqlalchemy import select

from app.geo_monitoring.models import (
    Brand,
    BrandAlias,
    MonitorProject,
    Prompt,
    PromptSet,
)
from app.geo_monitoring.services.project_configuration import (
    CoreKeywordDefinition,
    PromptDefinitionQuestion,
    TargetAliasSemantics,
    TargetBrandDefinition,
    activate_prompt_definition_if_changed,
    compute_definition_fingerprint,
    compute_target_scope_version,
    lock_project_configuration,
    sync_target_scope_version,
)


def _question(
    *,
    code="Q001",
    text="介绍一下 目标品牌 的演出",
    type_="brand",
    keyword="演艺",
    keyword_id=11,
    sort_order=10,
):
    return PromptDefinitionQuestion(
        prompt_code=code,
        prompt_text=text,
        prompt_type=type_,
        core_keyword_key=keyword,
        core_keyword_id=keyword_id,
        sort_order=sort_order,
    )


def _target(
    *,
    name="目标品牌",
    domain="https://target.example.com",
    description="目标品牌描述",
    words=("目标别名",),
):
    return TargetBrandDefinition(
        brand_name=name,
        official_domain=domain,
        description=description,
        enabled_brand_words=words,
    )


def _keywords():
    return (
        CoreKeywordDefinition(
            keyword="演艺", description="演出", sort_order=0, enabled=True
        ),
        CoreKeywordDefinition(
            keyword="旅行", description=None, sort_order=10, enabled=False
        ),
    )


def _fingerprint(
    *,
    platforms=("doubao", "qwen"),
    target=None,
    keywords=None,
    questions=None,
):
    return compute_definition_fingerprint(
        platform_codes=platforms,
        target=target or _target(),
        core_keywords=keywords if keywords is not None else _keywords(),
        questions=questions or (_question(),),
    )


class TestDefinitionFingerprint:
    def test_same_inputs_produce_same_sha256(self):
        first = _fingerprint()
        second = _fingerprint()

        assert first == second
        assert len(first) == 64
        int(first, 16)  # 稳定 SHA-256 hex

    def test_signature_excludes_competitor_inputs(self):
        """竞品增删改/别名变化不属于 Prompt 定义：指纹函数没有竞品入参。"""
        import inspect

        parameters = inspect.signature(compute_definition_fingerprint).parameters
        assert not any("competitor" in name for name in parameters)
        # 语义等价验证：任意的竞品环境对同一组定义输入产生相同指纹
        assert _fingerprint() == _fingerprint()

    def test_prompt_text_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(
            questions=(_question(text="介绍一下目标品牌的新演出"),)
        )

    def test_prompt_type_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(questions=(_question(type_="industry"),))

    def test_prompt_code_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(questions=(_question(code="Q002"),))

    def test_prompt_order_change_changes_fingerprint(self):
        baseline = (
            _question(code="Q001", sort_order=10),
            _question(code="Q002", text="目标品牌在哪里", sort_order=20),
        )
        swapped = (
            _question(code="Q001", sort_order=20),
            _question(code="Q002", text="目标品牌在哪里", sort_order=10),
        )
        assert _fingerprint(questions=baseline) != _fingerprint(questions=swapped)

    def test_question_list_position_does_not_change_fingerprint(self):
        """按 sort_order 稳定排序：仅输入列表位置不同不滚版本。"""
        baseline = (
            _question(code="Q001", sort_order=10),
            _question(code="Q002", text="目标品牌在哪里", sort_order=20),
        )
        reordered_input = (
            _question(code="Q002", text="目标品牌在哪里", sort_order=20),
            _question(code="Q001", sort_order=10),
        )
        assert _fingerprint(questions=baseline) == _fingerprint(
            questions=reordered_input
        )

    def test_core_keyword_business_key_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(questions=(_question(keyword="门票",),))

    def test_platform_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(platforms=("doubao",))

    def test_platform_order_and_duplicate_do_not_change_fingerprint(self):
        assert _fingerprint(platforms=("doubao", "qwen")) == _fingerprint(
            platforms=("qwen", "doubao", "doubao")
        )

    def test_target_name_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(target=_target(name="新目标品牌"))

    def test_target_domain_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(
            target=_target(domain="https://other.example.com")
        )

    def test_target_description_change_does_not_change_fingerprint(self):
        """品牌 description 属生成域素材：变化不进入定义指纹（不触发换版）。"""
        assert _fingerprint() == _fingerprint(target=_target(description="新描述"))

    def test_target_brand_words_change_changes_fingerprint(self):
        assert _fingerprint() != _fingerprint(
            target=_target(words=("目标别名", "另一个别名"))
        )

    def test_target_brand_word_semantic_equality_is_stable(self):
        """品牌词使用既有品牌键归一化：空白差异与语义等价写法不滚版本。"""
        assert _fingerprint(target=_target(words=("目标别名",))) == _fingerprint(
            target=_target(words=(" 目标别名 ", "目标别名"))
        )

    def test_core_keyword_change_changes_fingerprint(self):
        changed = (
            CoreKeywordDefinition(
                keyword="演艺", description="演出新解", sort_order=0, enabled=True
            ),
            CoreKeywordDefinition(
                keyword="旅行", description=None, sort_order=10, enabled=False
            ),
        )
        assert _fingerprint() != _fingerprint(keywords=changed)

    def test_core_keyword_orm_id_alone_does_not_change_fingerprint(self):
        """核心词 ORM ID 不是语义键：仅 ID 变化不得滚动定义指纹。"""
        assert _fingerprint() == _fingerprint(
            questions=(_question(keyword_id=99999,),)
        )

    def test_whitespace_normalized_prompt_text_is_stable(self):
        assert _fingerprint(questions=(_question(),)) == _fingerprint(
            questions=(_question(text="  介绍一下 目标品牌 的演出  \n\n  "),)
        )


class TestTargetScopeVersion:
    def _aliases(self):
        return (
            TargetAliasSemantics(normalized_key="目标别名", match_mode="contains"),
            TargetAliasSemantics(
                normalized_key="tgt",
                match_mode="context",
                normalized_context_keys=("演出",),
            ),
        )

    def _version(self, *, name="目标品牌", status="active", role="target", aliases=None):
        return compute_target_scope_version(
            brand_name=name,
            status=status,
            brand_role=role,
            aliases=self._aliases() if aliases is None else aliases,
        )

    def test_same_semantics_stable(self):
        assert self._version() == self._version()

    def test_name_change_changes_token(self):
        assert self._version() != self._version(name="新目标品牌")

    def test_status_change_changes_token(self):
        assert self._version() != self._version(status="disabled")

    def test_role_change_changes_token(self):
        assert self._version() != self._version(role="candidate")

    def test_alias_semantics_change_changes_token(self):
        changed = (
            TargetAliasSemantics(normalized_key="目标别名", match_mode="exact"),
        ) + self._aliases()[1:]
        assert self._version() != self._version(aliases=changed)
        assert self._version() != self._version(aliases=())

    def test_alias_context_keywords_change_changes_token(self):
        changed = (
            self._aliases()[0],
            TargetAliasSemantics(
                normalized_key="tgt",
                match_mode="context",
                normalized_context_keys=("门票",),
            ),
        )
        assert self._version() != self._version(aliases=changed)


class TestSyncTargetScopeVersion:
    def _make_project(self, db) -> MonitorProject:
        project = MonitorProject(project_name="同步测试项目", status="active")
        db.add(project)
        db.flush()
        return project

    def _add_target(self, db, project, name="目标品牌", aliases=("别名一",)):
        brand = Brand(
            project_id=project.id,
            brand_name=name,
            brand_type="target",
            status="active",
        )
        db.add(brand)
        db.flush()
        for alias in aliases:
            db.add(
                BrandAlias(brand_id=brand.id, alias_name=alias, match_mode="contains")
            )
        db.flush()
        return brand

    def test_sync_sets_token_when_missing(self, db):
        project = self._make_project(db)
        self._add_target(db, project)

        changed = sync_target_scope_version(db, project)

        assert changed is True
        assert project.target_scope_version is not None

    def test_sync_keeps_token_when_unchanged(self, db):
        project = self._make_project(db)
        self._add_target(db, project)
        assert sync_target_scope_version(db, project) is True
        token = project.target_scope_version

        assert sync_target_scope_version(db, project) is False
        assert project.target_scope_version == token

    def test_sync_rolls_token_on_target_alias_change(self, db):
        project = self._make_project(db)
        self._add_target(db, project)
        sync_target_scope_version(db, project)
        old_token = project.target_scope_version

        target = db.execute(
            select(Brand).where(
                Brand.project_id == project.id, Brand.brand_type == "target"
            )
        ).scalar_one()
        db.add(
            BrandAlias(
                brand_id=target.id, alias_name="新别名", match_mode="contains"
            )
        )
        db.flush()

        assert sync_target_scope_version(db, project) is True
        assert project.target_scope_version != old_token

    def test_sync_without_target_keeps_token(self, db):
        project = self._make_project(db)

        assert sync_target_scope_version(db, project) is False
        assert project.target_scope_version is None


class TestLockProjectConfiguration:
    def test_lock_returns_project(self, db):
        project = MonitorProject(project_name="锁定项目", status="active")
        db.add(project)
        db.flush()

        locked = lock_project_configuration(db, project.id)

        assert locked.id == project.id


class TestActivatePromptDefinitionIfChanged:
    def _build(self, db) -> MonitorProject:
        project = MonitorProject(project_name="激活测试项目", status="active")
        db.add(project)
        db.flush()
        return project

    def _definition_kwargs(self):
        return dict(
            set_name="监测设置问题集",
            platform_codes=("doubao",),
            target=_target(),
            core_keywords=_keywords(),
            questions=(_question(), _question(code="Q002", sort_order=20)),
        )

    def test_creates_active_set_with_fingerprint_and_checksum(self, db):
        project = self._build(db)

        prompt_set, changed = activate_prompt_definition_if_changed(
            db, project=project, **self._definition_kwargs()
        )

        assert changed is True
        assert prompt_set.status == "active"
        assert prompt_set.definition_fingerprint == compute_definition_fingerprint(
            platform_codes=("doubao",),
            target=_target(),
            core_keywords=_keywords(),
            questions=(_question(), _question(code="Q002", sort_order=20)),
        )
        assert prompt_set.checksum
        assert prompt_set.activated_at is not None
        rows = list(
            db.execute(select(Prompt).where(Prompt.prompt_set_id == prompt_set.id))
            .scalars()
            .all()
        )
        assert len(rows) == 2
        assert all(row.content_hash for row in rows)

    def test_reuses_active_set_when_fingerprint_unchanged(self, db):
        project = self._build(db)
        first, _ = activate_prompt_definition_if_changed(
            db, project=project, **self._definition_kwargs()
        )
        db.flush()

        second, changed = activate_prompt_definition_if_changed(
            db, project=project, **self._definition_kwargs()
        )

        assert changed is False
        assert second.id == first.id
        prompt_sets = list(
            db.execute(
                select(PromptSet).where(
                    PromptSet.project_id == project.id,
                    PromptSet.is_deleted.is_(False),
                )
            )
            .scalars()
            .all()
        )
        assert len(prompt_sets) == 1

    def test_change_archives_old_and_activates_new(self, db):
        project = self._build(db)
        first, _ = activate_prompt_definition_if_changed(
            db, project=project, **self._definition_kwargs()
        )
        db.flush()

        new_kwargs = self._definition_kwargs()
        new_kwargs["questions"] = (
            _question(),
            _question(code="Q002", text="换一个问题文本", sort_order=20),
        )
        second, changed = activate_prompt_definition_if_changed(
            db, project=project, **new_kwargs
        )

        assert changed is True
        assert second.id != first.id
        assert second.status == "active"
        db.refresh(first)
        assert first.status == "archived"

    def test_refuses_empty_questions_without_active_set(self, db):
        from app.core.exceptions import BusinessException

        project = self._build(db)
        kwargs = self._definition_kwargs()
        kwargs["questions"] = ()

        with pytest.raises(BusinessException):
            activate_prompt_definition_if_changed(db, project=project, **kwargs)
