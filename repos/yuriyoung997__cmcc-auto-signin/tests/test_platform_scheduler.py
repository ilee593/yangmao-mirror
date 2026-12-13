import plistlib
from unittest import mock

import pytest

import dashboard
from cmcc_platform import current
from cmcc_platform.scheduler import (LaunchdScheduler, SystemdScheduler,
                                     WindowsScheduler, launchd_plist,
                                     systemd_units, valid_hhmm)


@pytest.mark.parametrize('time', ['24:00', '12:60', '1:2', "10:00';evil", ''])
def test_reject_bad_times(time):
    assert not valid_hhmm(time)
    with pytest.raises(ValueError):
        WindowsScheduler(dashboard.SCHED_DEF, 'C:/project', 'pythonw').register_script('morning', time)


def test_windows_registration_preserves_prior_script():
    scheduler = WindowsScheduler(dashboard.SCHED_DEF, r'C:\project', r'C:\py\pythonw.exe')
    name, script = scheduler.register_script('daily', '06:00', r'C:\project\run_hidden.py', lambda _: '06:03')
    assert name == 'MobileDailyReward'
    assert script == ("$a=New-ScheduledTaskAction -Execute 'C:\\py\\pythonw.exe' "
                      "-Argument '\"C:\\project\\run_hidden.py\" \"C:\\project\\run_daily_reward.bat\"' -WorkingDirectory 'C:\\project';"
                      "$tr=New-ScheduledTaskTrigger -Once -At '06:03' -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650);"
                      "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew;"
                      "Register-ScheduledTask -TaskName 'MobileDailyReward' -Action $a -Trigger $tr -Settings $s -Force | Out-Null;"
                      "Write-Host 'MobileDailyReward 已注册，每小时一次（长期运行，BASS 三档间隔 60 分钟，必须分开领）'")


def test_windows_escapes_paths():
    _, script = WindowsScheduler(dashboard.SCHED_DEF, "C:/O'Brien", "C:/O'Brien/pythonw.exe").register_script('morning', '11:40')
    assert "O''Brien" in script


def test_launchd_plist_program_and_schedules():
    args = ['/tmp/a b/python', '/tmp/a b/run.py', '--one']
    data = plistlib.loads(launchd_plist('cmcc.morning', args, '/tmp/a b', 'daily', '1:05'))
    assert data['ProgramArguments'] == args
    assert data['StartCalendarInterval'] == {'Hour': 1, 'Minute': 5}
    data = plistlib.loads(launchd_plist('cmcc.mail', args, '/tmp', '10m', '00:00'))
    assert len(data['StartCalendarInterval']) == 144
    assert data['StartCalendarInterval'][1] == {'Hour': 0, 'Minute': 10}


def test_systemd_unit_escaping_and_timers():
    service, timer = systemd_units(['/tmp/a b/py', 'a%$"b'], '/tmp/a b', 'daily', '1:05')
    assert 'WorkingDirectory="/tmp/a b"' in service
    assert '"a%%$$\\"b"' in service
    assert 'OnCalendar=*-*-* 01:05:00' in timer
    assert 'Persistent=true' in timer
    assert 'OnCalendar=*-*-* 00:10:00' in systemd_units(['python'], '/tmp', '10m', '00:00')[1]
    with pytest.raises(ValueError):
        systemd_units(['python\nExecStart=bad'], '/tmp', 'daily', '00:00')


def test_15m_trigger_maps_to_quarter_hour_on_every_backend(tmp_path):
    """会话续期用 15m：Windows / launchd / systemd 都必须真的是每 15 分钟。"""
    scheduler = WindowsScheduler(dashboard.SCHED_DEF, 'C:/project', 'pythonw')
    _, script = scheduler.register_script('keepalive', '00:00', 'C:/project/run_hidden.py',
                                          lambda _: '00:00')
    assert '-RepetitionInterval (New-TimeSpan -Minutes 15)' in script

    plist = plistlib.loads(launchd_plist('cmcc.keepalive', ['python3'], tmp_path, '15m', '00:00'))
    entries = plist['StartCalendarInterval']
    assert len(entries) == 96
    assert entries[1] == {'Hour': 0, 'Minute': 15}

    timer = systemd_units(['python3'], tmp_path, '15m', '00:00')[1]
    assert 'OnCalendar=*-*-* 00:15:00' in timer
    assert 'OnCalendar=*-*-* 00:30:00' in timer


def test_platform_factory():
    with mock.patch('sys.platform', 'darwin'):
        assert isinstance(current(dashboard.SCHED_DEF, '/tmp', 'python'), LaunchdScheduler)
    with mock.patch('sys.platform', 'linux'):
        assert isinstance(current(dashboard.SCHED_DEF, '/tmp', 'python'), SystemdScheduler)


def test_systemd_registration_commands_and_files(tmp_path):
    scheduler = SystemdScheduler(dashboard.SCHED_DEF, tmp_path, '/usr/bin/python3')
    with mock.patch.object(SystemdScheduler, 'directory', new_callable=mock.PropertyMock, return_value=tmp_path / 'units'), mock.patch('subprocess.run') as run:
        scheduler.register('mail', '00:00')
        assert 'mail_watch.py' in (tmp_path / 'units' / 'cmcc.mail.service').read_text(encoding='utf8')
        assert run.call_args_list[-1].args[0] == ['systemctl', '--user', 'restart', 'cmcc.mail.timer']
        with pytest.raises(ValueError):
            scheduler.unregister('../bad')

def test_terminate_unix_waits_then_kills():
    from subprocess import TimeoutExpired
    from cmcc_platform.process import terminate
    proc = mock.Mock()
    proc.wait.side_effect = [TimeoutExpired('child', 5), 0]
    terminate(proc, windows=False)
    proc.terminate.assert_called_once()
    proc.kill.assert_called_once()
    assert proc.wait.call_count == 2


def test_dashboard_routes_windows_operations_without_shell():
    with mock.patch.object(dashboard, 'IS_WIN', True), mock.patch.object(dashboard, '_start', return_value={'ok': True}) as start:
        dashboard._act_sched_unreg({'name': 'MobileMailWatch'}, [])
    command = start.call_args.args[1]
    assert command[:3] == ['powershell', '-NoProfile', '-Command']
    assert "-TaskName 'MobileMailWatch'" in command[3]


def test_repeating_launchd_query_handles_calendar_list(tmp_path, monkeypatch):
    scheduler = LaunchdScheduler(dashboard.SCHED_DEF, tmp_path, 'python3')
    monkeypatch.setattr(LaunchdScheduler, 'directory', property(lambda self: tmp_path))
    scheduler._path('daily').write_bytes(launchd_plist('cmcc.daily', ['python3'], tmp_path, 'hourly', '06:00'))
    monkeypatch.setattr('os.getuid', lambda: 1000, raising=False)
    with mock.patch('cmcc_platform.scheduler.subprocess.run', return_value=mock.Mock(returncode=0)):
        assert scheduler._query_one('daily')['at'] == '00:00'


def test_unix_units_use_data_logs_and_no_repeated_catchup(tmp_path, monkeypatch):
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path))
    scheduler = SystemdScheduler(dashboard.SCHED_DEF, tmp_path, 'python3')
    assert scheduler.directory == tmp_path / 'systemd' / 'user'
    service, timer = systemd_units(['python3'], tmp_path, '10m', '06:00')
    assert 'TimeoutStartSec=12h' in service
    assert 'Persistent=false' in timer
    plist = plistlib.loads(launchd_plist('cmcc.mail', ['python3'], tmp_path, '10m', '06:00'))
    assert plist['StandardOutPath'].endswith('cmcc.mail.out.log')
    assert plist['StandardErrorPath'].endswith('cmcc.mail.err.log')



def test_frozen_scheduler_uses_existing_dispatcher(monkeypatch):
    monkeypatch.setattr(dashboard.sys, 'frozen', True, raising=False)
    monkeypatch.setattr(dashboard, '_pythonw', lambda: '')
    monkeypatch.setattr(dashboard, 'IS_WIN', False)
    monkeypatch.setattr(dashboard, '_start', lambda label, cmd, **kw: {'ok': True, 'cmd': cmd})
    result = dashboard._act_sched_reg({'kind': 'mail', 'time': '00:00'}, [])
    assert result['ok']
    assert result['cmd'][1] == '--run-script'
    assert result['cmd'][2].endswith('run_all.py')
    assert result['cmd'][3:5] == ['--scheduler-cli', 'register']


def test_launchd_bootout_failure_does_not_interrupt(tmp_path, monkeypatch):
    scheduler = LaunchdScheduler(dashboard.SCHED_DEF, tmp_path, 'python3')
    monkeypatch.setattr(LaunchdScheduler, 'directory', property(lambda self: tmp_path))
    monkeypatch.setattr('os.getuid', lambda: 1000, raising=False)
    for kind in dashboard.SCHED_DEF:
        scheduler._path(kind).write_text('x')
    with mock.patch('subprocess.run', return_value=mock.Mock(returncode=1)):
        scheduler.unregister_all()
    assert not list(tmp_path.glob('*.plist'))


def test_systemd_query_parses_runtime_properties(tmp_path, monkeypatch):
    scheduler = SystemdScheduler(dashboard.SCHED_DEF, tmp_path, 'python3')
    monkeypatch.setattr(SystemdScheduler, 'directory', property(lambda self: tmp_path))
    scheduler._path('mail', '.timer').write_text('timer')
    def run(cmd, **kwargs):
        if 'is-active' in cmd:
            return mock.Mock(returncode=0)
        if 'cmcc.mail.timer' in cmd:
            return mock.Mock(returncode=0, stdout='NextElapseUSecRealtime=tomorrow\nLastTriggerUSec=today\n')
        return mock.Mock(returncode=0, stdout='ExecMainStatus=3\nExecMainStartTimestamp=today\n')
    monkeypatch.setattr('subprocess.run', run)
    state = scheduler._query_one('mail')
    assert (state['next'], state['last'], state['code']) == ('tomorrow', 'today', 3)


def test_launchd_query_parses_exit_code(tmp_path, monkeypatch):
    scheduler = LaunchdScheduler(dashboard.SCHED_DEF, tmp_path, 'python3')
    monkeypatch.setattr(LaunchdScheduler, 'directory', property(lambda self: tmp_path))
    monkeypatch.setattr('os.getuid', lambda: 1000, raising=False)
    scheduler._path('morning').write_bytes(launchd_plist('cmcc.morning', ['python'], tmp_path, 'daily', '06:00'))
    monkeypatch.setattr('subprocess.run', lambda *args, **kwargs: mock.Mock(returncode=0, stdout=b'last exit code = 7\n'))
    state = scheduler._query_one('morning')
    assert (state['next'], state['last'], state['code']) == (None, None, 7)
