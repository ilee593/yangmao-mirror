#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""策略包发布工具：生成密钥、从内置登记表生成源文件、签名、校验。

一次性准备（只做一次）：
    python tools/strategy_pack.py keygen --install
        生成 Ed25519 密钥对。私钥默认存到仓库外的 ~/.cmcc-strategy/ 下，
        公钥写进 strategy.py 的 PUBLIC_KEYS。之后照常提交并发一版 exe，
        从这一版起程序才会认你签的包。私钥千万别提交、别发给别人。

每次改活动（不用发 exe）：
    1. 改 strategy/pack.src.json（开关 enabled、起止 start / end、地区 provinces / cities、参数 params）
    2. python tools/strategy_pack.py sign --bump
        校验内容、版本号自动 +1、用私钥签好写到 strategy/pack.json
    3. git add strategy/ && git commit && git push
       各台机器的程序下次运行（最多 6 小时内）会自己拉到。

其它：
    python tools/strategy_pack.py init          从内置登记表重新生成 pack.src.json（会覆盖）
    python tools/strategy_pack.py verify        用程序里的公钥校验 strategy/pack.json
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import strategy  # noqa: E402

SRC = ROOT / "strategy" / "pack.src.json"
OUT = ROOT / "strategy" / "pack.json"
KEY_DIR = Path.home() / ".cmcc-strategy"


def _ed():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519
    return ed25519, serialization


def _inside_repo(path: Path) -> bool:
    try:
        path.resolve().relative_to(ROOT)
        return True
    except ValueError:
        return False


def install_public_key(key_id: str, public_b64: str, module: Path = ROOT / "strategy.py") -> None:
    """把公钥写进 strategy.py 的 PUBLIC_KEYS（已有的钥匙保留）。"""
    text = module.read_text(encoding="utf-8")
    m = re.search(r"^PUBLIC_KEYS: dict\[str, str\] = \{(.*?)\}\n", text, re.S | re.M)
    if not m:
        raise SystemExit("strategy.py 里找不到 PUBLIC_KEYS，没法自动写入，请手动加上")
    keys = dict(re.findall(r'"([0-9a-f]+)":\s*"([A-Za-z0-9+/=]+)"', m.group(1)))
    keys[key_id] = public_b64
    body = "".join(f'\n    "{k}": "{v}",' for k, v in keys.items())
    text = text[:m.start()] + f"PUBLIC_KEYS: dict[str, str] = {{{body}\n}}\n" + text[m.end():]
    module.write_text(text, encoding="utf-8")


def cmd_keygen(args) -> int:
    ed25519, serialization = _ed()
    priv = ed25519.Ed25519PrivateKey.generate()
    pub_raw = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    kid = strategy.key_id_of(pub_raw)
    out = Path(args.out).expanduser() if args.out else KEY_DIR / f"strategy-{kid}.pem"
    if _inside_repo(out):
        print("私钥不能放在仓库目录里（会被误提交），换个位置。")
        return 2
    if out.exists():
        print(f"{out} 已存在，不覆盖。")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    pem = priv.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(pem)
    pub_b64 = base64.b64encode(pub_raw).decode("ascii")
    print(f"私钥：{out}（自己备份好；丢了就只能换钥匙再发一版 exe）")
    print(f"公钥：\"{kid}\": \"{pub_b64}\"")
    if args.install:
        install_public_key(kid, pub_b64)
        print("已写进 strategy.py 的 PUBLIC_KEYS。提交后发一版 exe，之后改活动只发策略包。")
    else:
        print("把上面这行加进 strategy.py 的 PUBLIC_KEYS（或加 --install 自动写入）。")
    return 0


def default_source() -> dict:
    """按内置登记表生成源文件内容：每个活动的名字、开关、地区、起止日期。"""
    import region
    acts = {}
    for aid, act in region.ACTIVITIES.items():
        spec = {"name": act["name"], "enabled": True}
        if act.get("provinces"):
            spec["provinces"] = sorted(act["provinces"])
        if act.get("cities"):
            spec["cities"] = sorted(act["cities"])
        for k in ("starts", "ends"):
            if act.get(k):
                spec[k] = act[k]
        acts[aid] = spec
    return {"schema": strategy.SCHEMA, "version": 1, "issued_at": "", "note": "", "activities": acts}


def cmd_init(args) -> int:
    out = Path(args.src)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(default_source(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已写入 {out}")
    return 0


def _load_private(path: Path):
    ed25519, serialization = _ed()
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise SystemExit(f"{path} 不是 Ed25519 私钥")
    pub_raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return key, strategy.key_id_of(pub_raw), base64.b64encode(pub_raw).decode("ascii")


def _find_key(arg: str | None) -> Path:
    if arg:
        return Path(arg).expanduser()
    env = os.environ.get("CMCC_STRATEGY_KEY")
    if env:
        return Path(env).expanduser()
    cands = sorted(KEY_DIR.glob("strategy-*.pem")) if KEY_DIR.exists() else []
    known = [c for c in cands if c.stem.removeprefix("strategy-") in strategy.PUBLIC_KEYS]
    if len(known) == 1:
        return known[0]
    raise SystemExit("找不到私钥：用 --key 指定，或设置 CMCC_STRATEGY_KEY")


def cmd_sign(args) -> int:
    src = Path(args.src)
    obj = json.loads(src.read_text(encoding="utf-8"))
    out = Path(args.out)
    prev = 0
    if out.exists():
        try:
            prev = strategy.verify(out.read_bytes()).version
        except strategy.PackError as e:
            print(f"注意：现有的 {out.name} 校验不过（{e}），按没有旧版本处理")
    if args.bump:
        obj["version"] = max(int(obj.get("version") or 0), prev) + 1
    if not isinstance(obj.get("version"), int) or obj["version"] <= prev:
        print(f"version 必须大于已发布的 v{prev}（加 --bump 自动 +1）")
        return 2
    key, kid, pub = _load_private(_find_key(args.key))
    if strategy.PUBLIC_KEYS.get(kid) != pub:
        print(f"这把私钥（{kid}）的公钥不在 strategy.py 的 PUBLIC_KEYS 里，签了程序也不认")
        return 2
    try:
        raw = strategy.sign(obj, key, kid)
        pack = strategy.verify(raw)
    except strategy.PackError as e:
        print(f"内容不合格：{e}")
        return 2
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(raw)
    if args.bump:
        src.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已签好 {out}：v{pack.version}，{len(pack.activities)} 个活动"
          + (f"，本版程序不认识、会忽略：{'、'.join(pack.ignored)}" if pack.ignored else ""))
    return 0


def cmd_verify(args) -> int:
    try:
        pack = strategy.verify(Path(args.file).read_bytes())
    except (OSError, strategy.PackError) as e:
        print(f"校验不通过：{e}")
        return 1
    print(f"校验通过：v{pack.version}，钥匙 {pack.key_id}，{len(pack.activities)} 个活动")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="生成签名密钥对")
    k.add_argument("--out", help="私钥保存位置（默认 ~/.cmcc-strategy/）")
    k.add_argument("--install", action="store_true", help="把公钥写进 strategy.py")
    i = sub.add_parser("init", help="从内置登记表生成源文件")
    i.add_argument("--src", default=str(SRC))
    s = sub.add_parser("sign", help="校验并签名")
    s.add_argument("--src", default=str(SRC))
    s.add_argument("--out", default=str(OUT))
    s.add_argument("--key", help="私钥文件（默认找 ~/.cmcc-strategy/ 下唯一那把）")
    s.add_argument("--bump", action="store_true", help="版本号自动 +1")
    v = sub.add_parser("verify", help="校验已签好的包")
    v.add_argument("file", nargs="?", default=str(OUT))
    args = ap.parse_args(argv)
    return {"keygen": cmd_keygen, "init": cmd_init, "sign": cmd_sign, "verify": cmd_verify}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
