"""好感度模型单元测试。"""

from __future__ import annotations

import pytest

from tomatocat.affection import (
    DAILY_GAIN_CAP,
    MOOD_BASELINE,
    AffectionModel,
    configure,
    relationship_now,
    stage_of,
)

DAY = 86400.0
NOW = 1_700_000_000.0  # 固定时间戳，避免测试受当前时间影响


def _model(tmp_path) -> AffectionModel:
    return AffectionModel.open(tmp_path / "affection.json")


def test_fresh_state_defaults(tmp_path):
    model = _model(tmp_path)
    assert model.relationship == 0.0
    assert model.mood == 70.0
    assert model.stage == "陌生"
    assert model.loaded_existing is False


def test_event_gain_has_diminishing_returns(tmp_path):
    model = _model(tmp_path)
    first = model.apply_event(3, now=NOW)
    second = model.apply_event(3, now=NOW + 1)
    third = model.apply_event(3, now=NOW + 2)

    assert first.gain == pytest.approx(3.0)
    assert second.gain < first.gain
    assert third.gain < second.gain


def test_daily_gain_cap(tmp_path):
    model = _model(tmp_path)
    for i in range(20):
        model.apply_event(3, now=NOW + i)
    assert model.relationship == pytest.approx(DAILY_GAIN_CAP, abs=1e-6)


def test_event_capped_flag(tmp_path):
    model = _model(tmp_path)
    model.apply_event(DAILY_GAIN_CAP, now=NOW)
    result = model.apply_event(3, now=NOW + 1)
    assert result.capped is True
    assert result.gain == pytest.approx(0.0, abs=1e-9)


def test_relationship_decays_after_idle_days(tmp_path):
    model = _model(tmp_path)
    model.apply_event(10, now=NOW)
    before = model.relationship
    mood_before = model.mood

    model.decay(NOW + 30 * DAY)

    assert model.relationship < before
    # 心情向基线回归，距离基线更近
    assert abs(model.mood - MOOD_BASELINE) < abs(mood_before - MOOD_BASELINE)


def test_decay_ignores_fractional_day(tmp_path):
    model = _model(tmp_path)
    model.apply_event(10, now=NOW)
    before = model.relationship
    model.decay(NOW + 0.5 * DAY)
    assert model.relationship == pytest.approx(before)


def test_stage_thresholds():
    assert stage_of(0) == "陌生"
    assert stage_of(19.9) == "陌生"
    assert stage_of(20) == "眼熟"
    assert stage_of(40) == "亲近"
    assert stage_of(60) == "熟络"
    assert stage_of(80) == "默契"
    assert stage_of(95) == "心灵相通"
    assert stage_of(120) == "心灵相通"


def test_memory_weight_range(tmp_path):
    model = _model(tmp_path)
    assert model.memory_weight == pytest.approx(0.85)
    model.apply_event(DAILY_GAIN_CAP, now=NOW)
    assert 0.85 < model.memory_weight < 1.15


def test_state_persists_across_reload(tmp_path):
    path = tmp_path / "affection.json"
    first = AffectionModel.open(path)
    first.apply_event(5, now=NOW)

    second = AffectionModel.open(path)
    assert second.loaded_existing is True
    assert second.relationship == pytest.approx(first.relationship)
    assert second.mood == pytest.approx(first.mood)


def test_configure_exposes_shared_state(tmp_path):
    path = tmp_path / "affection.json"
    model = AffectionModel.open(path)
    model.apply_event(6, now=NOW)

    configure(path)
    assert relationship_now() == pytest.approx(model.relationship)
