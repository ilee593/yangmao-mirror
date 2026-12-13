# -*- coding: utf-8 -*-
"""coc_crypto.py —— COC 加密：纯 Python aurora（AES-ECB + RSA）与 wasm roto() 桥。

由 cmcc_coc.py 拆出，行为不变；cmcc_coc 重新导出这些名字，旧调用方无需改动。
"""
from __future__ import annotations

import base64
import json
import secrets
import subprocess
import tempfile
from pathlib import Path

import requests

# 页面 index-C54Bzrew.js 里 yl() 硬编码的 RSA-2048 公钥（DER SubjectPublicKeyInfo）
RSA_PUBLIC_KEY_B64 = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA0a66eNBd/ioaGnEM2AV+ctQX8VYt6dszz"
    "I8zOv26Kc1A7ex/cu/txmbB6WrU5ARoTeS0gk3KS21e/xP1BR1FUqL/+YJ4v8gpFY21/2gWuEPVB"
    "oHEd34FMpDRuiQkpmrvuuRF+QJQIg5ASEBpwz4n15ltl7Fd4E+NLp/JRJxzNR55ZeVLLFaucWYe8F"
    "IvX5BKx8i+sJWZYDoxTbjrBTy2CZDZObT+PxhOBXsCkolsG8Ux+tIAoU+UAVSQ0qT62z/sHPVPngH"
    "AqmLP/sF3IM6Mrub7BqhwJe3rvddqrw+Q2Jg8upZ/oUlZvXtQZCxJXtg0eJVdKTmnE6hD+/M99ukE"
    "oQIDAQAB")

WASM_JS_URL = ("https://res.coc.10086.cn/res/cdn/coc1-online/fixedPath/coc1/"
               "ageFeeRevision/wheel.js")
WASM_BIN_URL = ("https://res.coc.10086.cn/res/cdn/coc1-online/fixedPath/coc1/"
                "ageFeeRevision/wheel_bg.wasm")


# ---------------------------------------------------------------- 纯 Python aurora

def _rsa_encrypt(text: str) -> str:
    """用硬编码公钥加密 16 字符 AES key → base64（对应页面 yl()）。"""
    from Crypto.Cipher import PKCS1_v1_5
    from Crypto.PublicKey import RSA
    key = RSA.import_key(base64.b64decode(RSA_PUBLIC_KEY_B64))
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(text.encode("utf-8"))).decode("ascii")


def aurora_encrypt(obj, *, key: str | None = None) -> tuple[str, str, str]:
    """复刻页面 aurora.request()：返回 (cocEnContent, coc-aurora, AES key)。

    密钥为 16 位 hex 字符串当 UTF-8 用（AES-128），body = AES-ECB/PKCS7 + base64。
    """
    from Crypto.Cipher import AES
    k = key or secrets.token_hex(8)
    plain = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) if not isinstance(obj, str) else obj
    pad = 16 - (len(plain.encode("utf-8")) % 16)
    ct = AES.new(k.encode("utf-8"), AES.MODE_ECB).encrypt(plain.encode("utf-8") + bytes([pad]) * pad)
    return base64.b64encode(ct).decode("ascii"), _rsa_encrypt(k), k


def aurora_decrypt(coc_en_content: str, key: str):
    """用已知 key 解密 aurora 密文（离线测试/自查用）。"""
    from Crypto.Cipher import AES
    ct = base64.b64decode(coc_en_content)
    pt = AES.new(key.encode("utf-8"), AES.MODE_ECB).decrypt(ct)
    pt = pt[:-pt[-1]]
    text = pt.decode("utf-8")
    try:
        return json.loads(text)
    except ValueError:
        return text


# ---------------------------------------------------------------- wasm 桥（clockIn）

_NODE_BRIDGE = r'''
// 由 cmcc_coc.py 写到临时目录执行：下载来的 wheel.js + wheel_bg.wasm + 浏览器桩。
const gdtResp = { code: "0", message: "成功", data: "0", success: true };
const c2d = new Proxy({}, { get(t, p) {
  if (['fillText','fillRect','strokeText','beginPath','arc','fill','stroke','moveTo','lineTo',
       'closePath','save','restore','scale','translate','clearRect','setTransform'].includes(p)) return () => {};
  if (p === 'measureText') return () => ({ width: 100 });
  if (p === 'createLinearGradient' || p === 'createRadialGradient') return () => ({ addColorStop() {} });
  if (p === 'getImageData') return () => ({ data: new Uint8ClampedArray(40000) });
  if (p === 'canvas') return { width: 300, height: 150 };
  return undefined;
}, set(){ return true; } });
const gl = new Proxy({}, { get(t, p) {
  if (p === 'getExtension') return () => new Proxy({}, { get(){ return 0x1234; } });
  if (p === 'getSupportedExtensions') return () => ['WEBGL_debug_renderer_info'];
  if (p === 'getParameter') return () => 'WebKit WebGL';
  if (p === 'getShaderPrecisionFormat') return () => ({ precision: 23, rangeMin: 127, rangeMax: 127 });
  if (/^[A-Z_0-9]+$/.test(String(p))) return 0x1234;
  return () => {};
}, set(){ return true; } });
function canvas() { return { width:300, height:150,
  getContext(t){ return t === '2d' ? c2d : gl; },
  toDataURL(){ return 'data:image/png;base64,iVBORw0KGgo='; }, addEventListener(){} }; }
const doc = { cookie: '', createElement(t){ return t === 'canvas' ? canvas() : { style:{}, setAttribute(){}, appendChild(){} }; },
  documentElement:{ style:{}, clientWidth:412, clientHeight:915 },
  body:{ appendChild(){}, removeChild(){} }, addEventListener(){},
  getElementsByTagName(){ return [{ innerHTML:'' }]; }, querySelector(){ return null; },
  referrer:'https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/', visibilityState:'visible' };
const nav = { userAgent:'Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148/wkwebview leadeon/12.5.8/CMCCIT',
  language:'zh-CN', languages:['zh-CN','zh'], hardwareConcurrency:8, deviceMemory:8,
  platform:'iPhone', vendor:'Apple Inc.', maxTouchPoints:5, webdriver:false, cookieEnabled:true,
  plugins:{ length:0 }, mimeTypes:{ length:0 }, connection:{ effectiveType:'4g', rtt:50, downlink:10 } };
const store = new Map();
const ls = { getItem(k){ return store.has(k)?store.get(k):null; }, setItem(k,v){ store.set(k,String(v)); },
  removeItem(k){ store.delete(k); }, key(i){ return [...store.keys()][i] ?? null; }, get length(){ return store.size; } };
const ss = { getItem(){ return null; }, setItem(){}, removeItem(){}, key(){ return null; }, length:0 };
globalThis.window = { location:{ href:'https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/?pageId=2090341662452445184&channelId=P00000005743',
    origin:'https://dev.coc.10086.cn', hostname:'dev.coc.10086.cn', protocol:'https:', pathname:'/coc/web6/dailyLoginEvent/',
    search:'?pageId=2090341662452445184&channelId=P00000005743' },
  navigator:nav, document:doc, localStorage:ls, sessionStorage:ss, crypto:globalThis.crypto,
  innerWidth:412, innerHeight:915, devicePixelRatio:3, colorDepth:24, isSecureContext:true,
  screen:{ width:412, height:915, colorDepth:24, availWidth:412, availHeight:915 },
  addEventListener(){}, removeEventListener(){}, setTimeout, clearTimeout,
  fetch: async () => new Response(JSON.stringify(gdtResp), { status:200, headers:{'Content-Type':'application/json'} }) };
globalThis.document = doc;
globalThis.location = globalThis.window.location;
globalThis.localStorage = ls; globalThis.sessionStorage = ss;
globalThis.fetch = globalThis.window.fetch;
globalThis.Response = Response;
globalThis.HtmlCanvasElement = function(){}; globalThis.WebGlRenderingContext = function(){};
globalThis.CanvasRenderingContext2d = function(){};
try { Object.defineProperty(globalThis, 'navigator', { value:nav, configurable:true, writable:true }); } catch(e) {}
const [wasmPath, params] = process.argv.slice(2);
try {
  const mod = await import('./wheel.mjs');
  const fs = await import('node:fs');
  await mod.default(fs.readFileSync(wasmPath));
  const wheel = mod.Wheel.create_wheel();
  try { await wheel.g_dt(); } catch(e) {}
  const out = wheel.roto(params);
  if (!Array.isArray(out) || out.length < 2) throw new Error('roto 返回格式异常');
  process.stdout.write('@@RESULT@@' + JSON.stringify(out));
} catch (e) {
  process.stdout.write('@@ERROR@@' + String(e && e.message || e));
}
'''

_bridge_cache: dict | None = None


def _ensure_bridge() -> dict:
    """下载 CDN 上的 wheel.js/wasm 到临时目录并写 Node 桥；进程内缓存。"""
    global _bridge_cache
    if _bridge_cache is not None:
        return _bridge_cache
    d = Path(tempfile.mkdtemp(prefix="coc_wasm_"))
    s = requests.Session()
    s.trust_env = False
    js = s.get(WASM_JS_URL, timeout=30)
    js.raise_for_status()
    wasm = s.get(WASM_BIN_URL, timeout=30)
    wasm.raise_for_status()
    if not wasm.content.startswith(b"\x00asm"):
        raise RuntimeError("下载的 wasm 文件头无效")
    (d / "wheel.mjs").write_bytes(js.content)
    (d / "wheel_bg.wasm").write_bytes(wasm.content)
    (d / "bridge.mjs").write_text(_NODE_BRIDGE, encoding="utf-8")
    _bridge_cache = {"dir": d, "bridge": str(d / "bridge.mjs"), "wasm": str(d / "wheel_bg.wasm")}
    return _bridge_cache


def wasm_roto(plain_obj: dict) -> tuple[str, str]:
    """调用 wasm roto() 生成 (coc-aurora, cocEnContent)。"""
    br = _ensure_bridge()
    params = json.dumps(plain_obj, ensure_ascii=False, separators=(",", ":"))
    try:
        p = subprocess.run(["node", br["bridge"], br["wasm"], params],
                           capture_output=True, text=True, timeout=90, cwd=str(br["dir"]))
    except FileNotFoundError:
        raise RuntimeError("未找到 node，clockIn 需要 Node.js 执行 COC wasm") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("wasm 加密超时") from None
    out = p.stdout or ""
    marker = "@@RESULT@@"
    if marker not in out:
        err = out.split("@@ERROR@@")[-1].strip()[:200] if "@@ERROR@@" in out else (p.stderr or "")[:200]
        raise RuntimeError(f"wasm 加密失败：{err}")
    try:
        arr = json.loads(out.split(marker, 1)[1].strip())
    except ValueError:
        raise RuntimeError("wasm 加密结果解析失败") from None
    if not isinstance(arr, list) or len(arr) < 2 or not all(isinstance(x, str) for x in arr[:2]):
        raise RuntimeError("wasm 加密结果格式异常")
    return arr[0], arr[1]
