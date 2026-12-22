"""策略包：联网更新活动登记表，改活动地址、开放日期、适用地区、开关不用重新发 exe。

内置的登记表（region.ACTIVITIES）是默认值；策略包只是在它上面「改字段」：

  · 只认数据，不认代码。包里只有活动开关、起止日期、适用省市、少量登记过的参数
    （比如翻卡活动页地址），绝不执行包里的任何东西。全新逻辑的活动照旧要发新版。
  · 包只能「关」不能越权「开」：enabled=false 停掉活动；enabled=true 只是不停，
    开发中的功能（features.py，CMCC_ENABLE_WIP）照旧要本机显式开启。
  · 必须带签名。exe 里写死作者的 Ed25519 公钥（PUBLIC_KEYS），没签名、签名不对、
    格式不对、版本比本地旧的包一律拒收，继续用上一份好的；一份好的都没有就用内置登记表。
  · 断网照跑。联网只在 run_all 开头做（每 REFRESH_HOURS 小时最多一次），
    拉不到就用上次存下的；子脚本只读本地那份，从不联网。
  · 参数只能落在登记过的域名上：就算私钥泄露，包也没法把账号的票据引到别的网站。

发包流程见 tools/strategy_pack.py（生成密钥、签名、校验）和 docs/strategy.md。
PUBLIC_KEYS 为空时整个功能不生效（不联网、不读包），行为和以前完全一样。
"""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

# ---------------------------------------------------------------- 发布者配置
#
# key_id -> Ed25519 公钥（原始 32 字节的 base64）。
# 用 `python tools/strategy_pack.py keygen --install` 生成并写进来；私钥绝不进仓库。
# 换钥匙时先把新公钥加进来发一版 exe，等大家都升级了再删旧的。
PUBLIC_KEYS: dict[str, str] = {
    "bdd0473db60b": "JE9PMSDH/iQZ43pGkgP77PSeDXrgmBimLav0Ai9NoUo=",
}

# 按顺序尝试；镜像返回的包同样要验签，所以镜像不可信也没关系。
PACK_URLS = (
    "https://raw.githubusercontent.com/yuriyoung997/cmcc-auto-signin/main/strategy/pack.json",
    "https://cdn.jsdelivr.net/gh/yuriyoung997/cmcc-auto-signin@main/strategy/pack.json",
)

FORMAT = "cmcc-strategy/1"
SCHEMA = 1                      # 本程序认识的包结构版本；更高的包拒收，等升级 exe
SIGN_CONTEXT = b"cmcc-strategy/1\n"   # 签名前缀，避免这把钥匙签的别的东西被当成策略包
REFRESH_HOURS = 6               # 成功后多久再查
RETRY_HOURS = 1                 # 失败后多久再试
MAX_BYTES = 256 * 1024
TIMEOUT = (4, 8)                # 连接 / 读取超时（秒）
CN_TZ = _dt.timezone(_dt.timedelta(hours=8))   # 活动日期一律按北京时间

PACK_FILE = "strategy_pack.json"
STATE_FILE = "strategy_state.json"


class PackError(ValueError):
    """包不能用：签名、格式或版本有问题。消息直接给用户看。"""


# ---------------------------------------------------------------- 参数校验
#
# 每个活动能被包改的参数登记在这里；没登记的参数名一律拒收。
# 地址类参数只允许 https、指定主机、指定路径前缀：票据会发到这个地址上。

_CTRL = re.compile(r"[\x00-\x20\x7f]")         # 地址里不许有空白和控制字符
_LINE_CTRL = re.compile(r"[\x00-\x1f\x7f]")    # 文字里不许换行和控制字符


def _url(hosts: set[str], prefix: str) -> Callable[[Any], str]:
    def check(value: Any) -> str:
        if not isinstance(value, str) or not value or len(value) > 512 or _CTRL.search(value):
            raise PackError("地址必须是不含空白的字符串（不超过 512 字）")
        try:
            u = urlsplit(value)
            port = u.port
        except ValueError:
            raise PackError(f"地址格式不对：{value}") from None
        if u.scheme != "https":
            raise PackError(f"地址必须是 https：{value}")
        if u.username or u.password or port not in (None, 443):
            raise PackError(f"地址不能带账号或端口：{value}")
        if (u.hostname or "") not in hosts or u.netloc.lower() not in hosts | {h + ":443" for h in hosts}:
            raise PackError(f"地址的主机只能是 {'、'.join(sorted(hosts))}：{value}")
        if not u.path.startswith(prefix) or ".." in u.path:
            raise PackError(f"地址路径必须以 {prefix} 开头：{value}")
        return value
    return check


def _channels(value: Any) -> dict[str, str]:
    """灵犀福利官的卡片频道映射：卡片 topText → channelName。"""
    if not isinstance(value, dict) or len(value) > 64:
        raise PackError("channels 必须是对象（最多 64 项）")
    out: dict[str, str] = {}
    for k, v in value.items():
        if not isinstance(k, str) or not k.strip() or len(k) > 40 or _LINE_CTRL.search(k):
            raise PackError("channels 的键必须是 1~40 字的单行文字")
        if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,40}", v):
            raise PackError(f"channels[{k!r}] 的值只能是字母、数字、下划线（1~40 字）")
        out[k] = v
    return out


PARAMS: dict[str, dict[str, Callable[[Any], Any]]] = {
    # 漳州翻卡：活动页地址（activityId / A_C_CODE / channelId 都在里面），换期只改这一行
    "zhangzhou": {"url": _url({"wx.10086.cn"}, "/qwhdhub/flipcard/")},
    # 灵犀福利官：卡片 topText → channelName；新活动日在这里补一行即可
    "lingxi": {"channels": _channels},
}

_ACT_KEYS = {"name", "enabled", "provinces", "cities", "starts", "ends", "params"}
_TOP_KEYS = {"schema", "version", "issued_at", "note", "activities"}
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _text(value: Any, what: str, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or _LINE_CTRL.search(value):
        raise PackError(f"{what}必须是不超过 {limit} 字的单行文字")
    return value


def _date(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _DATE.fullmatch(value):
        raise PackError(f"{what}必须写成 YYYY-MM-DD")
    try:
        _dt.date.fromisoformat(value)
    except ValueError:
        raise PackError(f"{what}不是有效日期：{value}") from None
    return value


def _codes(value: Any, what: str, pattern: re.Pattern) -> frozenset:
    if not isinstance(value, list) or len(value) > 64:
        raise PackError(f"{what}必须是列表")
    out = set()
    for v in value:
        if not isinstance(v, str) or not pattern.fullmatch(v):
            raise PackError(f"{what}里有格式不对的编码：{v!r}")
        out.add(v)
    return frozenset(out)


def _no_dupes(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise PackError(f"包里有重复的字段：{k}")
        out[k] = v
    return out


def validate_payload(obj: Any) -> "Pack":
    """严格校验包内容，返回 Pack；有一处不对就整包拒收。"""
    import region

    if not isinstance(obj, dict):
        raise PackError("包内容必须是对象")
    extra = set(obj) - _TOP_KEYS
    if extra:
        raise PackError(f"包里有不认识的字段：{'、'.join(sorted(extra))}")
    schema = obj.get("schema")
    if type(schema) is not int:
        raise PackError("缺少 schema")
    if schema > SCHEMA:
        raise PackError(f"包结构版本 {schema} 比本程序新（支持到 {SCHEMA}），请升级程序")
    if schema < 1:
        raise PackError("schema 不对")
    version = obj.get("version")
    if type(version) is not int or not 0 < version < 2 ** 31:
        raise PackError("version 必须是正整数")
    issued = obj.get("issued_at", "")
    issued = _text(issued, "issued_at ", 40) if issued else ""
    note = obj.get("note", "")
    note = _text(note, "note ", 200) if note else ""
    acts_in = obj.get("activities")
    if not isinstance(acts_in, dict):
        raise PackError("activities 必须是对象")

    acts, ignored = {}, []
    for aid, spec in acts_in.items():
        if aid not in region.ACTIVITIES:
            ignored.append(aid)     # 给新版程序准备的活动，老程序不认识就不管
            continue
        if not isinstance(spec, dict):
            raise PackError(f"活动 {aid} 必须是对象")
        extra = set(spec) - _ACT_KEYS
        if extra:
            raise PackError(f"活动 {aid} 有不认识的字段：{'、'.join(sorted(extra))}")
        out: dict[str, Any] = {}
        if "name" in spec:
            out["name"] = _text(spec["name"], f"活动 {aid} 的 name ", 40)
            if not out["name"].strip():
                raise PackError(f"活动 {aid} 的 name 不能为空")
        if "enabled" in spec:
            if type(spec["enabled"]) is not bool:
                raise PackError(f"活动 {aid} 的 enabled 必须是 true / false")
            out["enabled"] = spec["enabled"]
        if "provinces" in spec:
            out["provinces"] = _codes(spec["provinces"], f"活动 {aid} 的 provinces ", region.PROV_RE)
        if "cities" in spec:
            out["cities"] = _codes(spec["cities"], f"活动 {aid} 的 cities ", region.CITY_RE)
        for k in ("starts", "ends"):
            if k in spec:
                out[k] = _date(spec[k], f"活动 {aid} 的 {k} ")
        if out.get("starts") and out.get("ends") and out["starts"] > out["ends"]:
            raise PackError(f"活动 {aid} 的 starts 晚于 ends")
        if "params" in spec:
            params = spec["params"]
            if not isinstance(params, dict):
                raise PackError(f"活动 {aid} 的 params 必须是对象")
            allowed = PARAMS.get(aid, {})
            bad = set(params) - set(allowed)
            if bad:
                raise PackError(f"活动 {aid} 不支持参数：{'、'.join(sorted(bad))}")
            out["params"] = {k: allowed[k](v) for k, v in params.items()}
        acts[aid] = out
    return Pack(version=version, schema=schema, issued_at=issued, note=note,
                activities=acts, ignored=tuple(sorted(ignored)))


@dataclass(frozen=True)
class Pack:
    version: int
    schema: int = SCHEMA
    issued_at: str = ""
    note: str = ""
    activities: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    ignored: tuple = ()
    key_id: str = ""


# ---------------------------------------------------------------- 签名

def key_id_of(public_raw: bytes) -> str:
    return hashlib.sha256(public_raw).hexdigest()[:12]


def _b64(value: Any, what: str) -> bytes:
    if not isinstance(value, str):
        raise PackError(f"{what}必须是字符串")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise PackError(f"{what}不是合法的 base64") from None


def _ed25519():
    try:
        from cryptography.hazmat.primitives.asymmetric import ed25519
    except ImportError:     # pragma: no cover - 打包漏了 cryptography 才会走到
        raise PackError("缺少 cryptography，无法校验策略包签名") from None
    return ed25519


def verify(raw: bytes, keys: Mapping[str, str] | None = None) -> Pack:
    """校验信封 + 签名 + 内容，返回 Pack。任何一步不对都抛 PackError。"""
    keys = PUBLIC_KEYS if keys is None else keys
    if not keys:
        raise PackError("程序里没有配置策略包公钥")
    if len(raw) > MAX_BYTES:
        raise PackError("包太大")
    try:
        env = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dupes)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PackError("包不是合法的 JSON") from None
    if not isinstance(env, dict) or set(env) != {"format", "key_id", "payload", "signature"}:
        raise PackError("包的外层格式不对")
    if env["format"] != FORMAT:
        raise PackError(f"不认识的包格式：{env['format']!r}")
    kid = env["key_id"]
    if not isinstance(kid, str) or kid not in keys:
        raise PackError("包不是用受信任的钥匙签的")
    payload = _b64(env["payload"], "payload ")
    sig = _b64(env["signature"], "signature ")
    ed = _ed25519()
    try:
        pub = ed.Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[kid]))
        pub.verify(sig, SIGN_CONTEXT + payload)
    except Exception:
        raise PackError("签名校验失败") from None
    try:
        obj = json.loads(payload.decode("utf-8"), object_pairs_hook=_no_dupes)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PackError("包内容不是合法的 JSON") from None
    pack = validate_payload(obj)
    return Pack(**{**pack.__dict__, "key_id": kid})


def sign(payload_obj: Mapping[str, Any], private_key, key_id: str) -> bytes:
    """发布端用：把内容签成信封（tools/strategy_pack.py 调这个）。先校验再签。"""
    validate_payload(dict(payload_obj))
    payload = json.dumps(payload_obj, ensure_ascii=False, separators=(",", ":"),
                         sort_keys=True).encode("utf-8")
    sig = private_key.sign(SIGN_CONTEXT + payload)
    env = {"format": FORMAT, "key_id": key_id,
           "payload": base64.b64encode(payload).decode("ascii"),
           "signature": base64.b64encode(sig).decode("ascii")}
    return (json.dumps(env, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


# ---------------------------------------------------------------- 本地存储

def _dir() -> Path:
    override = os.environ.get("CMCC_STRATEGY_DIR")
    if override:
        return Path(override)
    from common import app_base
    return app_base() / "gui_data"


_CACHE: dict[str, Any] = {}


def reset_cache() -> None:
    _CACHE.clear()


def current() -> Pack | None:
    """本地那份已验签的包（每个进程读一次）；没有、坏了或没配公钥都返回 None。"""
    if not PUBLIC_KEYS:
        return None
    path = _dir() / PACK_FILE
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return None
    if _CACHE.get("stamp") == stamp:
        return _CACHE.get("pack")
    try:
        pack = verify(path.read_bytes())
    except (OSError, PackError):
        pack = None
    _CACHE.update(stamp=stamp, pack=pack)
    return pack


def _read_state() -> dict:
    try:
        obj = json.loads((_dir() / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _write_state(state: dict) -> None:
    from common import atomic_write_json
    _dir().mkdir(parents=True, exist_ok=True)
    atomic_write_json(_dir() / STATE_FILE, state)


# ---------------------------------------------------------------- 给登记表用

def activity(aid: str, base: Mapping[str, Any]) -> dict:
    """内置登记 + 包里的覆盖 = 生效的登记（region 调用）。"""
    pack = current()
    over = (pack.activities.get(aid) if pack else None) or {}
    merged = dict(base)
    for k, v in over.items():
        if k == "params":
            merged["params"] = {**(base.get("params") or {}), **v}
        else:
            merged[k] = v
    return merged


def param(aid: str, name: str, default: Any) -> Any:
    """活动脚本取可被包改的参数，如 strategy.param("zhangzhou", "url", FLIPCARD_URL)。"""
    pack = current()
    over = (pack.activities.get(aid) or {}).get("params") if pack else None
    return (over or {}).get(name, default)


def today_cn() -> _dt.date:
    return _dt.datetime.now(CN_TZ).date()


# ---------------------------------------------------------------- 联网更新

def _fetch(url: str, get=None) -> bytes:
    if get is not None:
        return get(url)
    import requests
    from common import VERSION
    headers = {"User-Agent": f"cmcc-auto-signin/{VERSION}", "Cache-Control": "no-cache"}
    with requests.get(url, headers=headers, timeout=TIMEOUT, stream=True) as r:
        if r.status_code != 200:
            raise PackError(f"HTTP {r.status_code}")
        buf = b""
        for chunk in r.iter_content(16384):
            buf += chunk
            if len(buf) > MAX_BYTES:
                raise PackError("包太大")
        return buf


def _install(raw: bytes) -> None:
    from common import atomic_write_text, file_lock
    d = _dir()
    d.mkdir(parents=True, exist_ok=True)
    with file_lock(d / (PACK_FILE + ".lock")):
        # 锁内再比一次版本：两个进程同时拉到不同的包时，旧的不能盖掉新的
        local = current()
        new = verify(raw)
        if local and new.version <= local.version:
            return
        atomic_write_text(d / PACK_FILE, raw.decode("utf-8"))
    reset_cache()


def refresh(urls=None, get=None, now: float | None = None) -> dict:
    """联网拉一次包。拉到更新的就验签后替换本地那份；否则保留本地的。返回状态说明。"""
    now = time.time() if now is None else now
    local = current()
    have = local.version if local else 0
    errors, result = [], None
    for url in urls or PACK_URLS:
        try:
            raw = _fetch(url, get)
            pack = verify(raw)
        except Exception as e:  # noqa: BLE001  网络、HTTP、签名错都只记下来换下一个地址
            errors.append(f"{urlsplit(url).hostname}: {e}")
            continue
        if pack.version > have:
            _install(raw)
            result = {"ok": True, "changed": True, "version": pack.version,
                      "msg": f"策略包已更新到 v{pack.version}（原来 v{have}）"}
            break
        if pack.version == have:
            result = {"ok": True, "changed": False, "version": have, "msg": f"策略包已是最新 v{have}"}
            break
        errors.append(f"{urlsplit(url).hostname}: 版本 v{pack.version} 比本地 v{have} 旧，不用")
    if result is None:
        result = {"ok": False, "changed": False, "version": have,
                  "msg": (f"策略包没更新成功，继续用{'本地 v' + str(have) if have else '内置登记表'}；"
                          + "；".join(errors or ["没有可用地址"]))}
    state = _read_state()
    state.update(checked_at=now, ok=result["ok"], version=result["version"], msg=result["msg"])
    if result["ok"]:
        state["ok_at"] = now
    _write_state(state)
    return result


def auto_refresh(now: float | None = None, **kw) -> dict | None:
    """run_all 开头调：没配公钥或刚查过就什么都不做，返回 None。"""
    if not PUBLIC_KEYS or os.environ.get("CMCC_STRATEGY_OFFLINE") == "1":
        return None
    now = time.time() if now is None else now
    state = _read_state()
    last = state.get("checked_at") or 0
    wait = (REFRESH_HOURS if state.get("ok") else RETRY_HOURS) * 3600
    if isinstance(last, (int, float)) and 0 <= now - last < wait:
        return None
    return refresh(now=now, **kw)


def status() -> dict:
    pack = current()
    state = _read_state()
    return {
        "configured": bool(PUBLIC_KEYS),
        "version": pack.version if pack else 0,
        "issued_at": pack.issued_at if pack else "",
        "note": pack.note if pack else "",
        "ignored": list(pack.ignored) if pack else [],
        "checked_at": state.get("checked_at"),
        "last_msg": state.get("msg", ""),
    }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="策略包：查看本地版本 / 立即联网更新")
    ap.add_argument("--update", action="store_true", help="立即联网检查一次")
    args = ap.parse_args(argv)
    if not PUBLIC_KEYS:
        print("程序里没有配置策略包公钥，策略包功能未启用，使用内置登记表。")
        return 0
    if args.update:
        print(refresh()["msg"])
    st = status()
    print(f"本地策略包：{'v' + str(st['version']) if st['version'] else '无（用内置登记表）'}"
          f"{'，' + st['issued_at'] if st['issued_at'] else ''}{'，' + st['note'] if st['note'] else ''}")
    if st["ignored"]:
        print(f"本版程序不认识、已忽略的活动：{'、'.join(st['ignored'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
