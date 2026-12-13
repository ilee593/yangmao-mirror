"""OS scheduling adapters. All task identifiers are selected from a fixed catalogue."""
import abc
import json
import os
import sys
import shutil
from cmcc_platform.paths import data_dir
import plistlib
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from cmcc_platform.process import NO_WINDOW

REPEAT_DAYS = 3650


def valid_hhmm(value):
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or "").strip())
    return bool(m and int(m[1]) <= 23 and int(m[2]) <= 59)


def sched_start(t):
    try:
        hh, mm = (int(x) for x in str(t).split(":"))
    except Exception:
        return t
    now = datetime.now()
    at = now.replace(hour=hh % 24, minute=mm % 60, second=0, microsecond=0)
    if at <= now:
        at = now + timedelta(minutes=2)
    return at.strftime("%H:%M")


def _check(definitions, kind, t=None):
    if kind not in definitions:
        raise ValueError("未知任务类型")
    if t is not None and not valid_hhmm(t):
        raise ValueError("时间格式应为 HH:MM（00:00~23:59）")


def _ps_quote(value):
    return str(value).replace("'", "''")


class Scheduler(abc.ABC):
    def __init__(self, definitions, base, python):
        self.definitions, self.base, self.python = definitions, Path(base), str(python)

    @abc.abstractmethod
    def query(self):
        """Return registered tasks or raise on query failure."""

    @abc.abstractmethod
    def register(self, kind, time):
        """Register a predefined task at time."""

    @abc.abstractmethod
    def unregister(self, kind):
        """Unregister one predefined task."""

    def unregister_all(self):
        for kind in self.definitions:
            self.unregister(kind)


class WindowsScheduler(Scheduler):
    def register_script(self, kind, t, launcher=None, start=None):
        _check(self.definitions, kind, t)
        name, bat, trig, note = self.definitions[kind]
        d = _ps_quote(self.base)
        pyw = _ps_quote(self.python)
        launcher = _ps_quote(launcher or self.base / 'run_hidden.py')
        if trig == 'daily':
            trg = f"$tr=New-ScheduledTaskTrigger -Daily -At '{t}';"
        else:
            start = (start or sched_start)(t)
            iv = {'hourly': '(New-TimeSpan -Hours 1)', '90m': '(New-TimeSpan -Minutes 90)', '15m': '(New-TimeSpan -Minutes 15)', '10m': '(New-TimeSpan -Minutes 10)'}.get(trig, '(New-TimeSpan -Minutes 2)')
            trg = (f"$tr=New-ScheduledTaskTrigger -Once -At '{start}' "
                   f"-RepetitionInterval {iv} -RepetitionDuration (New-TimeSpan -Days {REPEAT_DAYS});")
        ps = (f"$a=New-ScheduledTaskAction -Execute '{pyw}' "
              f"-Argument '\"{launcher}\" \"{d}\\{_ps_quote(bat)}\"' -WorkingDirectory '{d}';"
              + trg + "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries "
              "-DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew;"
              f"Register-ScheduledTask -TaskName '{_ps_quote(name)}' -Action $a -Trigger $tr -Settings $s -Force | Out-Null;"
              f"Write-Host '{_ps_quote(name)} 已注册，" + _ps_quote(note.format(t=t)) + "'")
        return name, ps

    def query_script(self):
        names = ','.join("'" + _ps_quote(v[0]) + "'" for v in self.definitions.values())
        return ("foreach($n in @(" + names + ")){"
                "$t=Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
                "if($t){$i=Get-ScheduledTaskInfo -TaskName $n;"
                "Write-Host ($n+'  状态='+$t.State+'  下次='+$i.NextRunTime+'  上次结果='+$i.LastTaskResult)}"
                "else{Write-Host ($n+'  未注册')}}")

    def state_script(self):
        names = ','.join("'" + _ps_quote(v[0]) + "'" for v in self.definitions.values())
        return ("$o=@();foreach($n in @(" + names + ")){"
                "$t=Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue;"
                "if($t){$i=Get-ScheduledTaskInfo -TaskName $n;"
                "$nx='';if($i.NextRunTime){$nx=$i.NextRunTime.ToString('MM-dd HH:mm')};"
                "$ls='';if($i.LastRunTime){$ls=$i.LastRunTime.ToString('MM-dd HH:mm')};"
                "$o+=[PSCustomObject]@{name=$n;state=[string]$t.State;"
                "at=[string]$t.Triggers[0].StartBoundary;next=$nx;last=$ls;"
                "code=[int]$i.LastTaskResult}}};ConvertTo-Json @($o) -Compress")

    def unregister_script(self, kind):
        _check(self.definitions, kind)
        name = _ps_quote(self.definitions[kind][0])
        return f"Unregister-ScheduledTask -TaskName '{name}' -Confirm:$false; Write-Host '{name} 已注销'"

    def unregister_all_script(self):
        names = ','.join("'" + _ps_quote(v[0]) + "'" for v in self.definitions.values())
        return (f"foreach($n in @({names})){{Unregister-ScheduledTask -TaskName $n -Confirm:$false -ErrorAction SilentlyContinue}};"
                "Write-Host '全部计划任务已注销'")

    @staticmethod
    def command(script, interactive=True):
        return ['powershell', '-NoProfile'] + ([] if interactive else ['-NonInteractive']) + ['-Command', script]

    def query(self):
        p = subprocess.run(self.command(self.state_script(), False), capture_output=True, timeout=12, creationflags=NO_WINDOW, check=True)
        data = json.loads(p.stdout.decode('utf-8', errors='replace').strip())
        return [data] if isinstance(data, dict) else data

    def register(self, kind, time):
        subprocess.run(self.command(self.register_script(kind, time)[1]), check=True, creationflags=NO_WINDOW)

    def unregister(self, kind):
        subprocess.run(self.command(self.unregister_script(kind)), check=True, creationflags=NO_WINDOW)


# These argument lists correspond to the project's three Windows batch launchers.
def task_arguments(kind, python, base, data=None):
    base = Path(base)
    log = Path(data or base) / 'logs'
    tasks = {
        'morning': [python, str(base / 'run_all.py'), '--xxl', '--xxl-times', '5', '--games', '--doumi', '--voucher', '--wed', '--seckill', '--seckill-at', '11:59:50', '--log', str(log / 'morning.log')],
        'daily': [python, str(base / 'run_all.py'), '--daily-only', '--log', str(log / 'daily_reward.log')],
        'mail': [python, str(base / 'mail_watch.py'), '--once', '--log', str(log / 'mail_watch.log')],
        'keepalive': [python, str(base / 'run_all.py'), '--app-keepalive', '--log', str(log / 'app_keepalive.log')],
    }
    if kind not in tasks:
        raise ValueError('未知任务类型')
    args = tasks[kind]
    if getattr(sys, 'frozen', False):
        args = [sys.executable, '--run-script', args[1]] + args[2:]
    return args


def _daily_minutes(trigger, t):
    interval = {'hourly': 60, '90m': 90, '15m': 15, '10m': 10, '2m': 2}[trigger]
    hour, minute = map(int, t.split(':'))
    offset = (hour * 60 + minute) % interval
    return range(offset, 24 * 60, interval)


def launchd_plist(label, argv, base, trigger, t):
    if not valid_hhmm(t):
        raise ValueError('invalid time')
    result = {'Label': label, 'ProgramArguments': list(argv), 'WorkingDirectory': str(base), 'StandardOutPath': str(Path(base) / 'logs' / (label + '.out.log')), 'StandardErrorPath': str(Path(base) / 'logs' / (label + '.err.log')), 'EnvironmentVariables': {'CMCC_DATA_DIR': str(base)}}
    if trigger == 'daily':
        hour, minute = map(int, t.split(':'))
        result['StartCalendarInterval'] = {'Hour': hour, 'Minute': minute}
    else:
        result['StartCalendarInterval'] = [{'Hour': minute // 60, 'Minute': minute % 60} for minute in _daily_minutes(trigger, t)]
    return plistlib.dumps(result)


def _unit_quote(value):
    # systemd specifier expansion is active even inside quotes.
    value = str(value)
    if any(c in value for c in '\n\r\0'):
        raise ValueError('invalid unit argument')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$') + '"'


def systemd_units(argv, base, trigger, t):
    if not valid_hhmm(t):
        raise ValueError('invalid time')
    service = '[Unit]\nDescription=CMCC scheduled task\n[Service]\nType=oneshot\nTimeoutStartSec=12h\nWorkingDirectory=' + _unit_quote(base) + '\nEnvironment=' + _unit_quote('CMCC_DATA_DIR=' + str(base)) + '\nExecStart=' + ' '.join(map(_unit_quote, argv)) + '\n'
    if trigger == 'daily':
        hour, minute = map(int, t.split(':'))
        timing = f'OnCalendar=*-*-* {hour:02d}:{minute:02d}:00\nPersistent=true\n'
    else:
        timing = ''.join(f'OnCalendar=*-*-* {minute // 60:02d}:{minute % 60:02d}:00\n' for minute in _daily_minutes(trigger, t)) + 'Persistent=false\n'
    timer = '[Unit]\nDescription=CMCC schedule\n[Timer]\n' + timing + '[Install]\nWantedBy=timers.target\n'
    return service, timer

class UnixScheduler(Scheduler):
    prefix = 'cmcc.'

    def _name(self, kind):
        _check(self.definitions, kind)
        # Fixed allowlist avoids path traversal and uncontrolled deletion.
        if kind not in ('morning', 'daily', 'mail', 'keepalive'):
            raise ValueError('未知任务类型')
        return self.prefix + kind

    def _args(self, kind, time):
        _check(self.definitions, kind, time)
        return task_arguments(kind, self.python or shutil.which('python3') or 'python3', self.base, data_dir())

    def query(self):
        result = []
        for kind, definition in self.definitions.items():
            item = self._query_one(kind)
            if item is not None:
                item['name'] = definition[0]
                result.append(item)
        return result


class LaunchdScheduler(UnixScheduler):
    @property
    def directory(self):
        return Path.home() / 'Library' / 'LaunchAgents'

    def _path(self, kind):
        return self.directory / (self._name(kind) + '.plist')

    def register(self, kind, time):
        args = self._args(kind, time)
        path = self._path(kind)
        self.directory.mkdir(parents=True, exist_ok=True)
        (data_dir() / 'logs').mkdir(parents=True, exist_ok=True)
        trigger = self.definitions[kind][2]
        content = launchd_plist(self._name(kind), args, data_dir(), trigger, time if trigger == 'daily' else sched_start(time))
        if path.exists():
            subprocess.run(['launchctl', 'bootout', 'gui/' + str(__import__('os').getuid()), str(path)], capture_output=True)
        path.write_bytes(content)
        subprocess.run(['launchctl', 'bootstrap', 'gui/' + str(__import__('os').getuid()), str(path)], check=True)

    def unregister(self, kind):
        path = self._path(kind)
        if path.exists():
            subprocess.run(['launchctl', 'bootout', 'gui/' + str(__import__('os').getuid()), str(path)], capture_output=True)
            path.unlink()

    def _query_one(self, kind):
        path = self._path(kind)
        if not path.exists():
            return None
        with path.open('rb') as f:
            data = plistlib.load(f)
        p = subprocess.run(['launchctl', 'print', 'gui/' + str(__import__('os').getuid()) + '/' + self._name(kind)], capture_output=True)
        at = data.get('StartCalendarInterval', {})
        at = at[0] if isinstance(at, list) and at else at
        t = f"{at['Hour']:02d}:{at['Minute']:02d}" if isinstance(at, dict) and 'Hour' in at and 'Minute' in at else ''
        output = p.stdout.decode('utf-8', errors='replace') if isinstance(p.stdout, bytes) else (p.stdout if isinstance(p.stdout, str) else '')
        match = re.search(r'^\s*last exit code = (-?\d+)', output, re.MULTILINE)
        return {'state': 'Ready' if p.returncode == 0 else 'Disabled', 'at': t, 'next': None, 'last': None, 'code': int(match.group(1)) if match else None}


class SystemdScheduler(UnixScheduler):
    @property
    def directory(self):
        return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config').expanduser() / 'systemd' / 'user'

    def _path(self, kind, suffix):
        return self.directory / (self._name(kind) + suffix)

    def register(self, kind, time):
        args = self._args(kind, time)
        trigger = self.definitions[kind][2]
        service, timer = systemd_units(args, data_dir(), trigger, time if trigger == 'daily' else sched_start(time))
        self.directory.mkdir(parents=True, exist_ok=True)
        (data_dir() / 'logs').mkdir(parents=True, exist_ok=True)
        self._path(kind, '.service').write_text(service, encoding='utf-8')
        self._path(kind, '.timer').write_text(timer, encoding='utf-8')
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
        subprocess.run(['systemctl', '--user', 'enable', '--now', self._name(kind) + '.timer'], check=True)
        subprocess.run(['systemctl', '--user', 'restart', self._name(kind) + '.timer'], check=True)

    def unregister(self, kind):
        timer = self._path(kind, '.timer')
        service = self._path(kind, '.service')
        if timer.exists():
            subprocess.run(['systemctl', '--user', 'disable', '--now', self._name(kind) + '.timer'], check=True)
            timer.unlink()
        if service.exists():
            service.unlink()
        subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)

    def _query_one(self, kind):
        path = self._path(kind, '.timer')
        if not path.exists():
            return None
        p = subprocess.run(['systemctl', '--user', 'is-active', self._name(kind) + '.timer'], capture_output=True, text=True)
        def properties(unit, names):
            try:
                result = subprocess.run(['systemctl', '--user', 'show', unit] + ['--property=' + n for n in names], capture_output=True, text=True, timeout=12)
                if result.returncode != 0:
                    return {}
                if not isinstance(result.stdout, str):
                    return {}
                return dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
            except (OSError, subprocess.SubprocessError):
                return {}
        timer = properties(self._name(kind) + '.timer', ['NextElapseUSecRealtime', 'LastTriggerUSec'])
        service = properties(self._name(kind) + '.service', ['ExecMainStatus', 'ExecMainStartTimestamp'])
        def value(v):
            return None if not v or v in ('n/a', '0') else v
        raw_code = service.get('ExecMainStatus')
        code = int(raw_code) if value(service.get('ExecMainStartTimestamp')) and raw_code and raw_code.lstrip('-').isdigit() else None
        return {'state': 'Ready' if p.returncode == 0 else 'Disabled', 'at': '', 'next': value(timer.get('NextElapseUSecRealtime')), 'last': value(timer.get('LastTriggerUSec')), 'code': code}


def _cli():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('operation', choices=['query', 'register', 'unregister', 'unregister_all'])
    parser.add_argument('--base', required=True)
    parser.add_argument('--python', required=True)
    parser.add_argument('--plan', default='[]')
    args = parser.parse_args()
    definitions = {
        'morning': ('MobileMorning', 'run_morning.bat', 'daily', ''),
        'daily': ('MobileDailyReward', 'run_daily_reward.bat', 'hourly', ''),
        'mail': ('MobileMailWatch', 'run_mail_watch.bat', '10m', ''),
        'keepalive': ('MobileAppKeepalive', 'run_app_keepalive.bat', '15m', ''),
    }
    from cmcc_platform import current
    scheduler = current(definitions, args.base, args.python)
    plan = json.loads(args.plan)
    if args.operation == 'query':
        print(json.dumps(scheduler.query(), ensure_ascii=False))
    elif args.operation == 'register':
        for kind, time in plan:
            scheduler.register(kind, time)
    elif args.operation == 'unregister':
        for kind in plan:
            scheduler.unregister(kind)
    else:
        scheduler.unregister_all()


if __name__ == '__main__':
    _cli()
