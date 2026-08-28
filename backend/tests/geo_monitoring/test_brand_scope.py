"""品牌比较范围与 Run 级匹配别名快照领域契约测试。"""

import pytest
from sqlalchemy.exc import IntegrityError

from app.geo_monitoring.models import Brand, BrandAlias, MonitorRun, PromptSet
from app.geo_monitoring.observation_models import RunBrandScope
from app.geo_monitoring.services.brand_scope import (
    BrandComparisonScope,
    BrandScopeMember,
    build_match_aliases_snapshot,
    configured_metric_key,
    parse_brand_comparison_scope,
    parse_match_aliases_snapshot,
    resolve_current_brand_comparison_scope,
    serialize_brand_comparison_scope,
)


def _member(
    *,
    brand_id=100,
    generation=1,
    name="品牌",
    role="target",
) -> BrandScopeMember:
    return BrandScopeMember(
        brand_id=brand_id,
        activation_generation=generation,
        display_name=name,
        brand_role=role,
    )


def _scope(
    *,
    target=None,
    competitors=(),
) -> BrandComparisonScope:
    from app.geo_monitoring.services.brand_scope import (
        build_brand_comparison_scope,
    )

    return build_brand_comparison_scope(
        target=target or _member(),
        competitors=tuple(competitors),
    )


class TestMatchAliasesSnapshot:
    def _brand(self, db, project_id, name="竞品A") -> Brand:
        brand = Brand(
            project_id=project_id,
            brand_name=name,
            brand_type="competitor",
            status="active",
        )
        db.add(brand)
        db.flush()
        return brand

    def test_canonical_name_is_contains_with_empty_context(self, db, project_id):
        brand = self._brand(db, project_id)
        snapshot = build_match_aliases_snapshot(brand, ())

        assert snapshot["schema_version"] == 1
        items = snapshot["items"]
        assert len(items) == 1
        assert items[0]["source"] == "canonical"
        assert items[0]["match_mode"] == "contains"
        assert items[0]["context_keywords"] == []
        assert items[0]["normalized_context_keys"] == []
        assert items[0]["is_ambiguous"] is False
        assert items[0]["normalized_key"] == "竞品a"

    def test_configured_alias_keeps_full_semantics(self, db, project_id):
        brand = Brand(
            project_id=project_id,
            brand_name="竞品A",
            brand_type="competitor",
        )
        db.add(brand)
        db.flush()
        aliases = [
            BrandAlias(
                brand_id=brand.id,
                alias_name="Comp A",
                match_mode="context",
                context_keywords=["演出"],
                is_ambiguous=True,
            ),
            BrandAlias(
                brand_id=brand.id, alias_name="精确词", match_mode="exact"
            ),
            BrandAlias(
                brand_id=brand.id, alias_name="禁用词", match_mode="contains",
                enabled=False,
            ),
            BrandAlias(
                brand_id=brand.id, alias_name="删除词", match_mode="contains",
                is_deleted=True,
            ),
        ]
        for alias in aliases:
            db.add(alias)
        db.flush()

        snapshot = build_match_aliases_snapshot(brand, aliases)
        items = snapshot["items"]

        # 只收录 canonical + 当时启用、未删除的配置别名
        assert [item["raw_name"] for item in items] == ["竞品A", "Comp A", "精确词"]
        comp = items[1]
        assert comp["source"] == "configured_alias"
        assert comp["match_mode"] == "context"
        assert comp["context_keywords"] == ["演出"]
        assert comp["normalized_context_keys"] == ["演出"]
        assert comp["is_ambiguous"] is True
        exact = items[2]
        assert exact["match_mode"] == "exact"
        assert exact["is_ambiguous"] is False

    def test_parse_null_returns_none_without_db(self):
        assert parse_match_aliases_snapshot(None) is None

    def test_parse_roundtrip(self, db, project_id):
        brand = self._brand(db, project_id)
        alias = BrandAlias(
            brand_id=brand.id,
            alias_name="上下文词",
            match_mode="context",
            context_keywords=["演出", "门票"],
        )
        db.add(alias)
        db.flush()

        parsed = parse_match_aliases_snapshot(
            build_match_aliases_snapshot(brand, (alias,))
        )

        assert parsed is not None
        assert len(parsed) == 2
        alias_item = parsed[1]
        assert alias_item.raw_name == "上下文词"
        assert alias_item.normalized_key == "上下文词"
        assert alias_item.source == "configured_alias"
        assert alias_item.match_mode == "context"
        assert alias_item.context_keywords == ("演出", "门票")
        assert alias_item.normalized_context_keys == ("演出", "门票")
        assert alias_item.is_ambiguous is False

    def test_parse_rejects_unknown_schema_version(self):
        with pytest.raises(ValueError):
            parse_match_aliases_snapshot(
                {"schema_version": 99, "items": []}
            )


class TestBrandComparisonScope:
    def _seed_target(self, db, project_id) -> Brand:
        target = Brand(
            project_id=project_id,
            brand_name="目标品牌",
            brand_type="target",
            status="active",
        )
        db.add(target)
        db.flush()
        return target

    def test_scope_members_sorted_by_brand_id_with_fingerprint(self, db, project_id):
        self._seed_target(db, project_id)
        later = Brand(
            project_id=project_id, brand_name="竞品B", brand_type="competitor"
        )
        earlier = Brand(
            project_id=project_id, brand_name="竞品A", brand_type="competitor"
        )
        db.add_all([later, earlier])
        db.flush()

        scope = resolve_current_brand_comparison_scope(db, project_id)

        assert scope.target.brand_id is not None
        assert [m.brand_id for m in scope.competitors] == sorted(
            m.brand_id for m in scope.competitors
        )
        assert scope.target.brand_role == "target"
        assert all(m.brand_role == "competitor" for m in scope.competitors)

    def test_scope_excludes_disabled_and_deleted_competitors(self, db, project_id):
        self._seed_target(db, project_id)
        active = Brand(
            project_id=project_id, brand_name="在册竞品", brand_type="competitor"
        )
        disabled = Brand(
            project_id=project_id,
            brand_name="停用竞品",
            brand_type="competitor",
            status="disabled",
        )
        deleted = Brand(
            project_id=project_id, brand_name="删除竞品", brand_type="competitor"
        )
        deleted.is_deleted = True
        db.add_all([active, disabled, deleted])
        db.flush()

        scope = resolve_current_brand_comparison_scope(db, project_id)

        names = [m.display_name for m in scope.competitors]
        assert names == ["在册竞品"]

    def test_scope_excludes_non_competitor_brands(self, db, project_id):
        self._seed_target(db, project_id)
        candidate = Brand(
            project_id=project_id, brand_name="候选品牌", brand_type="candidate"
        )
        kb = Brand(
            project_id=project_id, brand_name="知识库竞品", brand_type="kb_competitor"
        )
        db.add_all([candidate, kb])
        db.flush()

        scope = resolve_current_brand_comparison_scope(db, project_id)

        assert scope.competitors == ()

    def test_fingerprint_changes_on_generation_and_name(self):
        baseline = _scope(
            competitors=(_member(brand_id=2, role="competitor", name="竞品A"),)
        )
        renamed = _scope(
            competitors=(_member(brand_id=2, role="competitor", name="新名称"),)
        )
        regenerated = _scope(
            competitors=(
                _member(brand_id=2, role="competitor", name="竞品A", generation=2),
            )
        )

        assert baseline.fingerprint == _scope(
            competitors=(_member(brand_id=2, role="competitor", name="竞品A"),)
        ).fingerprint
        assert baseline.fingerprint != renamed.fingerprint
        assert baseline.fingerprint != regenerated.fingerprint

    def test_fingerprint_ignores_competitor_ordering(self):
        first = _scope(
            competitors=(
                _member(brand_id=2, role="competitor"),
                _member(brand_id=3, role="competitor", name="竞品B"),
            )
        )
        second = _scope(
            competitors=(
                _member(brand_id=3, role="competitor", name="竞品B"),
                _member(brand_id=2, role="competitor"),
            )
        )

        assert first.fingerprint == second.fingerprint

    def test_serialize_parse_roundtrip(self):
        scope = _scope(
            competitors=(
                _member(brand_id=2, role="competitor", name="竞品A"),
                _member(brand_id=3, role="competitor", name="竞品B", generation=2),
            )
        )

        payload = serialize_brand_comparison_scope(scope)
        parsed = parse_brand_comparison_scope(payload)

        assert parsed == scope

    def test_parse_validates_payload_shape(self):
        scope = _scope(competitors=(_member(brand_id=2, role="competitor"),))
        payload = serialize_brand_comparison_scope(scope)

        # 缺少 target
        with pytest.raises(ValueError):
            parse_brand_comparison_scope({"competitors": payload["competitors"]})

        # 非法角色
        bad_role = dict(payload)
        bad_role["target"] = {**payload["target"], "brand_role": "provider_only"}
        with pytest.raises(ValueError):
            parse_brand_comparison_scope(bad_role)

        # 非正整数代次
        bad_generation = dict(payload)
        bad_generation["target"] = {**payload["target"], "activation_generation": 0}
        with pytest.raises(ValueError):
            parse_brand_comparison_scope(bad_generation)

        # 重复 brand_id
        duplicate = dict(payload)
        duplicate["competitors"] = [
            payload["target"],
            *payload["competitors"],
        ]
        with pytest.raises(ValueError):
            parse_brand_comparison_scope(duplicate)

        # 指纹不一致
        tampered = dict(payload)
        tampered["fingerprint"] = "0" * 64
        with pytest.raises(ValueError):
            parse_brand_comparison_scope(tampered)


class TestConfiguredMetricKey:
    def test_key_format(self):
        assert configured_metric_key(123) == "configured:123"
        assert configured_metric_key(1) != configured_metric_key(2)


class TestOrmContract:
    def test_brand_activation_generation_defaults_to_one(self, db, project_id):
        brand = Brand(
            project_id=project_id, brand_name="默认代次品牌", brand_type="competitor"
        )
        db.add(brand)
        db.flush()

        assert brand.activation_generation == 1

    def test_brand_activation_generation_must_be_positive(self, db, project_id):
        brand = Brand(
            project_id=project_id,
            brand_name="零代次品牌",
            brand_type="competitor",
            activation_generation=0,
        )
        db.add(brand)
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()

    def test_run_brand_scope_new_fields_roundtrip(self, db, project_id):
        from app.geo_monitoring.models import MonitorProject
        from app.core.id_generator_runtime import next_segment_id

        project = db.get(MonitorProject, project_id)
        prompt_set = PromptSet(
            project_id=project.id, set_name="问题集", version_no="v1", status="active"
        )
        db.add(prompt_set)
        db.flush()
        run = MonitorRun(
            run_no=f"RUN-{next_segment_id()}",
            project_id=project.id,
            prompt_set_id=prompt_set.id,
            prompt_set_version="v1",
            target_scope_version="tsv_test",
        )
        db.add(run)
        db.flush()
        snapshot = {
            "schema_version": 1,
            "items": [
                {
                    "raw_name": "竞品A",
                    "normalized_key": "竞品a",
                    "source": "canonical",
                    "match_mode": "contains",
                    "context_keywords": [],
                    "normalized_context_keys": [],
                    "is_ambiguous": False,
                }
            ],
        }
        scope_row = RunBrandScope(
            id=next_segment_id(),
            run_id=run.id,
            brand_identity_id=next_segment_id(),
            configured_brand_id_snapshot=55,
            brand_key_snapshot="竞品a",
            display_name_snapshot="竞品A",
            brand_role="competitor",
            is_configured=True,
            is_active=True,
            activation_generation_snapshot=2,
            match_aliases_snapshot=snapshot,
        )
        db.add(scope_row)
        db.flush()
        db.refresh(scope_row)

        assert scope_row.activation_generation_snapshot == 2
        assert scope_row.match_aliases_snapshot == snapshot
        db.refresh(run)
        assert run.target_scope_version == "tsv_test"

    def test_project_target_scope_version_field_roundtrip(self, db, project_id):
        from app.geo_monitoring.models import MonitorProject

        project = db.get(MonitorProject, project_id)
        project.target_scope_version = "tsv_roundtrip"
        db.flush()

        db.refresh(project)
        assert project.target_scope_version == "tsv_roundtrip"
