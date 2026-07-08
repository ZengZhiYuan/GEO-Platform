"""``pdf_style.register_fonts`` 的字体容错测试。

覆盖容器内 ReportLab fallback 崩溃的回归：

- ``NotoSansCJK-Regular.ttc`` 等 TTC 字体在 Debian 上使用 PostScript (CFF) 轮廓，
  ``reportlab.pdfbase.ttfonts.TTFont`` 只支持 TrueType 轮廓，注册时会抛
  ``TTFError: postscript outlines are not supported``。
- 修复前该异常直接传播，导致 Chromium 失败后的 ReportLab fallback 整体崩溃，
  PDF 生成双重失败。修复后应：跳过不兼容候选并继续尝试下一个；全部不可用时
  回退到 CID 字体 ``STSong-Light``，绝不向上抛 ``TTFError``。

通过 monkeypatch 替换 ``TTFont`` 复现 PostScript 轮廓 TTC 的注册失败，不依赖真实字体文件。
"""

from __future__ import annotations

import logging

import pytest
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError

import app.geo_monitoring.reports.pdf_style as pdf_style
from app.geo_monitoring.reports.pdf_style import register_fonts

_TTF_NAME = pdf_style._TTF_FONT_NAME
_CID_NAME = pdf_style._FALLBACK_FONT_NAME


def _purge_registered() -> None:
    """从 reportlab 注册表移除本测试关心的字体名，保证用例相互独立。

    reportlab 4.x 没有公开的 ``unregisterFont``，这里直接操作内部 ``_fonts`` dict。
    """
    fonts = getattr(pdfmetrics, "_fonts", None)
    if isinstance(fonts, dict):
        for name in (_TTF_NAME, _CID_NAME):
            fonts.pop(name, None)


@pytest.fixture(autouse=True)
def _isolate_font_state():
    """每个用例重置 register_fonts 的全局缓存与已注册字体。

    清理时把 ``_ACTIVE_FONT_NAME`` 置 None（而不是恢复旧值）：旧值对应的字体已被
    ``_purge_registered`` 从 reportlab 注册表中移除，若恢复旧名会让后续
    ``register_fonts`` 命中缓存短路、不再重新注册，导致其它用例构建 PDF 时
    ``KeyError``。置 None 可保证下一次调用真正重新注册字体。
    """
    _purge_registered()
    pdf_style._ACTIVE_FONT_NAME = None
    yield
    _purge_registered()
    pdf_style._ACTIVE_FONT_NAME = None


def test_register_fonts_falls_back_to_cid_when_ttf_registration_raises(
    monkeypatch, tmp_path, caplog
):
    """候选字体存在但 TTFont 抛 TTFError（如 PostScript 轮廓 TTC）时，应回退 STSong-Light，不抛异常。"""
    bad_font = tmp_path / "NotoSansCJK-Regular.ttc"
    bad_font.write_bytes(b"<not-a-real-ttf>")
    monkeypatch.setattr(pdf_style, "_FONT_CANDIDATES", (str(bad_font),))

    def fake_ttfont(name, path, subfontIndex=0):
        raise TTFError("postscript outlines are not supported")

    monkeypatch.setattr(pdf_style, "TTFont", fake_ttfont)

    with caplog.at_level(logging.WARNING, logger="app.geo_monitoring.reports.pdf_style"):
        result = register_fonts()

    assert result == _CID_NAME
    assert _CID_NAME in pdfmetrics.getRegisteredFontNames()
    assert any("字体注册失败" in rec.getMessage() for rec in caplog.records)


def test_register_fonts_tries_every_candidate_before_cid_fallback(monkeypatch, tmp_path):
    """任一候选失败都不应中断遍历：所有候选都试过后才回退 CID。"""
    a = tmp_path / "a.ttc"
    a.write_bytes(b"x")
    b = tmp_path / "b.ttc"
    b.write_bytes(b"x")
    c = tmp_path / "c.ttc"
    c.write_bytes(b"x")
    monkeypatch.setattr(pdf_style, "_FONT_CANDIDATES", (str(a), str(b), str(c)))

    tried: list[str] = []

    def fake_ttfont(name, path, subfontIndex=0):
        tried.append(path)
        raise TTFError("postscript outlines are not supported")

    monkeypatch.setattr(pdf_style, "TTFont", fake_ttfont)

    result = register_fonts()

    assert result == _CID_NAME
    # 三个候选都被尝试过，证明首候选失败后没有中断遍历
    assert tried == [str(a), str(b), str(c)]


def test_register_fonts_treats_oserror_as_incompatible_too(monkeypatch, tmp_path):
    """文件存在但无法读取（OSError）同样应跳过，而非崩溃。"""
    bad_font = tmp_path / "unreadable.ttc"
    bad_font.write_bytes(b"x")
    monkeypatch.setattr(pdf_style, "_FONT_CANDIDATES", (str(bad_font),))

    def fake_ttfont(name, path, subfontIndex=0):
        raise OSError("cannot read font")

    monkeypatch.setattr(pdf_style, "TTFont", fake_ttfont)

    assert register_fonts() == _CID_NAME
