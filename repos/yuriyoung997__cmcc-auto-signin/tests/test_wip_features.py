import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
import features
import run_all


@pytest.mark.parametrize("script,args,feature", [
    ("cmcc_cut.py", [], "cut"),
    ("cmcc_fj_clock.py", [], "fjclock"), ("cmcc_coc.py", [], "coc"),
    ("cmcc_coc.py", ["--lucky3"], "coclucky"), ("cmcc_qqt.py", [], "qqt"),
    ("cmcc_satisfaction.py", [], "satisfaction"),
])
def test_direct_entry_blocks_without_credentials(script, args, feature):
    env = os.environ.copy()
    env.pop("CMCC_ENABLE_WIP", None)
    proc = subprocess.run([sys.executable, script, *args], env=env,
                          capture_output=True, text=True, encoding="utf-8", timeout=20)
    assert proc.returncode == 0
    assert "开发中" in proc.stdout
    assert "CMCC_ENABLE_WIP=" + feature in proc.stdout


def test_explicit_opt_in_is_selective_and_dynamic(monkeypatch, capsys):
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    assert features.is_wip("coc") and features.blocked("coc")
    monkeypatch.setenv("CMCC_ENABLE_WIP", " coclucky, cut ")
    assert not features.blocked("coclucky")
    assert features.blocked("coc")
    monkeypatch.setenv("CMCC_ENABLE_WIP", "*")
    assert all(not features.blocked(key) for key in features.WIP_FEATURES)
    assert not features.is_wip("qwhd")


def test_run_all_skips_wip_and_runs_stable(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CMCC_ENABLE_WIP", raising=False)
    config = tmp_path / "config"
    config.mkdir()
    (config / "test.json").write_text("{}", encoding="utf-8")
    for key in ("qwhd", "bass", "qqt", "zhangzhou"):
        monkeypatch.setitem(run_all.PLATFORMS, key, {**run_all.PLATFORMS[key], "dir": config})
    monkeypatch.setattr(run_all, "load_policy", lambda: {})
    monkeypatch.setattr(sys, "argv", ["run_all.py", "--platform", "all", "--qqt", "--luck", "--dry-run"])
    called = []
    def fake_platform(key, *args, **kwargs):
        called.append(key)
        return [(key, "test", True, 0)]
    monkeypatch.setattr(run_all, "run_platform", fake_platform)
    monkeypatch.setattr(run_all, "run_script", mock.Mock(side_effect=AssertionError("unexpected process")))
    monkeypatch.setattr(run_all, "run_luck", lambda *a, **k: called.append("luck") or [])
    run_all.main()
    # 漳州翻卡已放开并进 all，但这个号没识别出地区，地市活动不盲试、不起子进程
    # 平台/活动现在并发执行，顺序不再固定；集合一致且都被调用到即可
    assert sorted(called) == ["bass", "luck", "qwhd"]
    out = capsys.readouterr().out
    assert "全球通" in out and "优惠专区抽奖" not in out and out.count("开发中") == 1
    assert "地市活动" in out and "漳州" in out


def test_platform_enable_reaches_runner(monkeypatch):
    monkeypatch.setenv("CMCC_ENABLE_WIP", "qqt")
    runner = mock.Mock(return_value=("test", True, 0, ""))
    monkeypatch.setattr(run_all, "run_one", runner)
    run_all.run_platform("qqt", [Path("test.json")], True, [])
    runner.assert_called_once()


@pytest.mark.parametrize('feature', ['coclucky', 'cut', 'fjclock', 'coc', 'qqt', 'satisfaction'])
def test_dashboard_wip_platform_is_gated(monkeypatch, feature):
    import dashboard
    monkeypatch.delenv('CMCC_ENABLE_WIP', raising=False)
    monkeypatch.setattr(dashboard, '_start', mock.Mock(return_value={'ok': True}))
    result = dashboard._act_run_all({'platform': feature}, [])
    assert not result['ok'] and '开发中' in result['err']
    dashboard._start.assert_not_called()
    monkeypatch.setenv('CMCC_ENABLE_WIP', feature)
    result = dashboard._act_run_all({'platform': feature}, [])
    if feature == 'satisfaction':
        assert not result['ok'] and '尚未接入' in result['err']
    else:
        assert result['ok']


def test_dashboard_luck_is_enabled_by_default(monkeypatch):
    import dashboard
    monkeypatch.delenv('CMCC_ENABLE_WIP', raising=False)
    monkeypatch.setattr(dashboard, '_start', mock.Mock(return_value={'ok': True}))
    assert dashboard._act_luck_run({}, [])['ok']
    result = dashboard._act_run_all({'platform': 'all', 'luck': True}, [])
    assert result['ok'] and '已跳过' not in result.get('msg', '')
    assert '--luck' in dashboard._start.call_args.args[1]
    assert dashboard._act_run_all({'platform': 'all', 'xunbao': False}, [])['ok']


def test_dashboard_state_wip_ids_and_enable(monkeypatch):
    import dashboard
    monkeypatch.setenv('CMCC_ENABLE_WIP', 'cut')
    monkeypatch.setattr(dashboard, 'scan_accounts', lambda: [])
    monkeypatch.setattr(dashboard, '_sched_state', lambda: [])
    state = dashboard.build_state()
    features_by_id = {item['id']: item for item in state['wip_features']}
    assert set(features_by_id) == {'coclucky', 'cut', 'fjclock', 'coc', 'qqt', 'satisfaction'}
    assert features_by_id['cut']['enabled']
    assert not features_by_id['coc']['enabled']
