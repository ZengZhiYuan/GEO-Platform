def _create_prompt_set(client, project_id: int, version_no: str) -> dict:
    response = client.post(
        f"/api/geo-monitoring/projects/{project_id}/prompt-sets",
        json={"set_name": f"监测提示词 {version_no}", "version_no": version_no},
    )
    assert response.json()["code"] == 0
    return response.json()["data"]


def _create_prompt(client, prompt_set_id: int, code: str, text: str) -> dict:
    response = client.post(
        f"/api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts",
        json={
            "prompt_code": code,
            "prompt_text": text,
            "prompt_type": "brand_visibility",
            "sort_order": 10,
        },
    )
    assert response.json()["code"] == 0
    return response.json()["data"]


# 为项目装配目标品牌及启用别名，供 contains_brand 服务端重算使用
def _seed_target_brand(client, project_id: int, *, brand_name: str, aliases: list[str]) -> int:
    brand = client.post(
        f"/api/geo-monitoring/projects/{project_id}/brands",
        json={"brand_name": brand_name, "brand_type": "target"},
    ).json()["data"]
    for index, alias_name in enumerate(aliases):
        client.post(
            f"/api/geo-monitoring/brands/{brand['id']}/aliases",
            json={"alias_name": alias_name, "match_mode": "contains"},
        )
    return brand["id"]


def _get_prompt(client, prompt_set_id: int, prompt_id: int) -> dict:
    listed = client.get(
        f"/api/geo-monitoring/prompt-sets/{prompt_set_id}/prompts"
    ).json()["data"]
    return next(item for item in listed["items"] if item["id"] == prompt_id)


# 目标品牌/别名变化对 contains_brand 的影响已由 Prompt 定义版本轴承载：
# 变化时创建携带重算 contains_brand 的新 active 版本（见 test_brands.py 的
# test_target_rename_via_brand_api_rolls_prompt_set_and_target_scope 等），
# 不再对草稿/active Prompt 行做原地刷新。以下旧原地刷新用例已随该路径移除。


# ---------------------------------------------------------------------------
# Task 4：freeze_prompt_target_brand_match 冻结证据
# ---------------------------------------------------------------------------


def test_freeze_prompt_match_canonical_name_evidence():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "杭州宋城值得去吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["manual_flag"] is False
    assert match.evidence["raw_term"] == "杭州宋城"
    assert match.evidence["normalized_term"]
    assert match.evidence["match_type"] == "canonical_name"
    assert match.evidence["normalization_version"] == 1


def test_freeze_prompt_match_enabled_alias_evidence():
    from app.geo_monitoring.models import BrandAlias
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    alias = BrandAlias(
        brand_id=1,
        alias_name="宋城千古情",
        match_mode="contains",
        enabled=True,
    )
    match = freeze_prompt_target_brand_match(
        "宋城千古情好看吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(alias,),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["match_type"] == "alias"
    assert match.evidence["raw_term"] == "宋城千古情"


def test_freeze_prompt_manual_flag_or_auto_match():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    # 人工 true + 文本未命中：保留 manual，自动匹配不能覆盖为 false
    manual_only = freeze_prompt_target_brand_match(
        "国内文旅推荐",
        manual_contains_brand=True,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert manual_only.contains_brand is True
    assert manual_only.evidence["manual_flag"] is True
    assert manual_only.evidence["match_type"] is None

    # 人工 false + 自动命中：提升为 true
    auto_lift = freeze_prompt_target_brand_match(
        "杭州宋城怎么样",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert auto_lift.contains_brand is True
    assert auto_lift.evidence["manual_flag"] is False


def test_freeze_prompt_competitor_name_does_not_auto_mark():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "竞品乐园最近好吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is False
    assert match.evidence is None


def test_freeze_prompt_nfkc_casefold_hit():
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    match = freeze_prompt_target_brand_match(
        "推荐去ＳＯＮＧＣＩＴＹ",
        manual_contains_brand=False,
        canonical_name="songcity",
        aliases=(),
        normalization_version=1,
    )
    assert match.contains_brand is True
    assert match.evidence["match_type"] == "canonical_name"


def test_freeze_prompt_disabled_alias_ignored():
    from app.geo_monitoring.models import BrandAlias
    from app.geo_monitoring.services.prompts import freeze_prompt_target_brand_match

    # 调用方应过滤 disabled；若误传入，freeze 层也应忽略 enabled=False
    disabled = BrandAlias(
        brand_id=1,
        alias_name="宋城千古情",
        match_mode="contains",
        enabled=False,
    )
    match = freeze_prompt_target_brand_match(
        "宋城千古情好看吗",
        manual_contains_brand=False,
        canonical_name="杭州宋城",
        aliases=(disabled,),
        normalization_version=1,
    )
    assert match.contains_brand is False
