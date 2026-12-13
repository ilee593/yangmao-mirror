#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国电信 App 签到任务（青龙面板 / 单文件）

功能：每日签到 → 赚金豆任务 → 三个金豆转盘（日常/签到/福利）→ 云宝喂养 / 等级金豆

环境变量
--------
CT_PHONE      手机号（必填）
CT_PASSWORD   服务密码（必填）
CT_TASKS      任务，逗号分隔，默认 sign,earn,wheel,yunbao
CT_WHEEL_TIMES     转盘最多抽几次，默认 3
CT_WHEEL_REQUIRE_PHONE  抽奖门槛：true=有话费或金豆中奖率高才抽，false=一律抽，默认 true
CT_WHEEL_MIN_BEAN_RATE  无话费时，金豆中奖率达到多少才抽，默认 0.4（40%）
CT_YUNBAO_FEED     喂养次数：-1 喂到上限（默认），0 不喂，正数限制次数
CT_PROXY      代理，如 http://127.0.0.1:7890

首次使用
--------
设备需要先做一次短信授权（只需一次，长期有效），否则密码登录返回 3006。
用同目录的 get_deviceid.py 完成授权，然后运行本脚本。

依赖：pip install requests
      （pycryptodome 可选，装不上会自动用同目录的 purecrypto.py）
"""
import base64
import hashlib
import json
import os
import random
import re
import sys
import time
import traceback
import tempfile
import math
from datetime import datetime

import requests

try:
    from Crypto.Cipher import AES, DES3, PKCS1_v1_5
    from Crypto.PublicKey import RSA
    from Crypto.Util.Padding import pad, unpad
except ImportError:  # 装不上 pycryptodome 时用同目录的纯 Python 实现
    import os as _os
    import sys as _sys
    _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
    from purecrypto import AES, DES3, PKCS1_v1_5, RSA, pad, unpad

# ============================================================
# 常量（公开协议常量，不含任何账号信息）
# ============================================================
LOGIN_HOST = 'https://appgologin.189.cn:9031'
SIGN_HOST = 'https://wappark.189.cn'
MALL_HOST = 'https://waphub.189.cn'
SIGN_PAGE = '/resources/dist/signNew.html'
MALL_PAGE = '/JinDouMall/JinDouMall_luckDraw.html'

# 登录密码加密公钥（1024 位）
LOGIN_RSA_B64 = (
    'MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofd'
    'WzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18'
    'qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMi'
    'PMpq0/XKBO8lYhN/gwIDAQAB'
)
# 业务数据 para 加密公钥（1024 位）
DATA_RSA_PEM = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQC+ugG5A8cZ3FqUKDwM57GM4io6
JGcStivT8UdGt67PEOihLZTw3P7371+N47PrmsCpnTRzbTgcupKtUv8ImZalYk65
dU8rjC/ridwhw9ffW2LBwvkEnDkkKKRi2liWIItDftJVBiWOh17o6gfbPoNrWORc
Adcbpk2L+udld5kZNwIDAQAB
-----END PUBLIC KEY-----"""
DES3_KEY = b'1234567`90koiuyhgtfrdews'
SIGN_AES_KEY = b'34d7cb0bcdf07523'
MALL_AES_KEY = b'telecom_wap_2018'
# 原生登录域：与 clientType 声明一致的 iOS UA
UA_NATIVE = 'P216010901'
# H5 业务域：必须用 WebView UA，否则被瑞数拦成 412
UA_H5 = ('Mozilla/5.0 (Linux; Android 14; wv) AppleWebKit/537.36 '
         '(KHTML, like Gecko) Version/4.0 Chrome/120.0.0.0 Mobile Safari/537.36')
NATIVE_HOSTS = ('appgologin.189.cn', 'appgo.189.cn', 'appgoad.189.cn',
                'appfuwu.189.cn', 'xbk.189.cn')

def ua_for(url):
    return UA_NATIVE if any(h in url for h in NATIVE_HOSTS) else UA_H5
RSA_CHUNK = 32

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.ct_cache.json')

# ============================================================
# 配置
# ============================================================
def _env(k, d=''):
    v = os.environ.get(k)
    return v.strip() if v and v.strip() else d

def _bool(k, d=True):
    v = _env(k, '').lower()
    return d if not v else v in ('1', 'true', 'yes', 'on', 'y')

def _int(k, d=0):
    try:
        return int(_env(k, str(d)))
    except Exception:
        return d

def _float(k, d=0.0):
    try:
        return float(_env(k, str(d)))
    except Exception:
        return d

CFG = {
    # 支持多账号：用 & 分隔，例如 138xxx&139xxx
    'phone': _env('CT_PHONE'),
    'password': _env('CT_PASSWORD'),
    'tasks': [t.strip() for t in _env('CT_TASKS', 'sign,earn,wheel,yunbao').split(',') if t.strip()],
    'wheel_times': _int('CT_WHEEL_TIMES', 3),
    'wheel_require_phone': _bool('CT_WHEEL_REQUIRE_PHONE', True),
    'wheel_min_bean_rate': _float('CT_WHEEL_MIN_BEAN_RATE', 0.4),
    'yunbao_feed': _int('CT_YUNBAO_FEED', -1),
    'proxy': _env('CT_PROXY', ''),
    'sign_lottery': _bool('CT_SIGN_LOTTERY', False),
}

def accounts():
    """解析多账号，支持两种写法：

    1) CT_PHONE=号1&号2&号3   CT_PASSWORD=密码1&密码2&密码3
    2) CT_PHONE=号1#密码1&号2#密码2      （密码写在一起，便于青龙单条配置）
    """
    raw_phone = CFG['phone']
    raw_pwd = CFG['password']

    segs = [x.strip() for x in re.split(r'[&\r\n]+', raw_phone) if x.strip()]

    # 写法 2：号#密码
    if any('#' in s for s in segs):
        out = []
        for seg in segs:
            if '#' in seg:
                p, w = seg.split('#', 1)
                out.append((p.strip(), w.strip()))
            else:
                out.append((seg, ''))
        return [(p, w) for p, w in out if p]

    # 写法 1：两个变量分别用 & 分隔
    pwds = [x.strip() for x in re.split(r'&|\r?\n', raw_pwd)]
    out = []
    for i, p in enumerate(segs):
        if i < len(pwds):
            w = pwds[i]
        elif len(pwds) == 1:
            w = pwds[0]          # 一个密码配多个号
        else:
            w = ''
        out.append((p, w))
    return out

LOG = []

def log(msg):
    line = '[%s] %s' % (time.strftime('%H:%M:%S'), msg)
    print(line, flush=True)
    LOG.append(line)

def mask(p):
    return p[:3] + '****' + p[-4:] if p and len(p) == 11 else '***'

# ============================================================
# 加密
# ============================================================
# xbk 直播平台用的第三个公钥（1024 位）
XBK_RSA_PEM = """-----BEGIN PUBLIC KEY-----
MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDIPOHtjs6p4sTlpFvrx+ESsYkEvyT4JB/dcEbU6C8+yclpcmWEvwZFymqlKQq89laSH4IxUsPJHKIOiYAMzNibhED1swzecH5XLKEAJclopJqoO95o8W63Euq6K+AKMzyZt1SEqtZ0mXsN8UPnuN/5aoB3kbPLYpfEwBbhto6yrwIDAQAB
-----END PUBLIC KEY-----"""

def rsa_b64_xbk(text):
    key = RSA.import_key(XBK_RSA_PEM)
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(text.encode())).decode()

def shift(s):
    """电信移位编码：每个字符 ord+2"""
    return ''.join(chr((ord(c) + 2) & 0xFFFF) for c in s)

def device_id(phone):
    return hashlib.md5(('CT_IOS_11_%s' % phone).encode()).hexdigest()

def rsa_b64(text, b64key=LOGIN_RSA_B64):
    key = RSA.import_key(base64.b64decode(b64key))
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(text.encode())).decode()

def aes_hex(text, key=SIGN_AES_KEY):
    c = AES.new(key, AES.MODE_ECB)
    return c.encrypt(pad(text.encode(), 16)).hex()

def aes_dec_hex(hexstr, key=SIGN_AES_KEY):
    c = AES.new(key, AES.MODE_ECB)
    return unpad(c.decrypt(bytes.fromhex(hexstr)), 16).decode()

def aes_b64(obj, key=MALL_AES_KEY):
    t = obj if isinstance(obj, str) else json.dumps(obj, separators=(',', ':'))
    c = AES.new(key, AES.MODE_ECB)
    return base64.b64encode(c.encrypt(pad(t.encode(), 16))).decode()

def des3_enc(text):
    c = DES3.new(DES3_KEY, DES3.MODE_CBC, 8 * b'\0')
    return c.encrypt(pad(text.encode(), 8)).hex()

def des3_dec(hexstr):
    c = DES3.new(DES3_KEY, DES3.MODE_CBC, 8 * b'\0')
    return unpad(c.decrypt(bytes.fromhex(hexstr)), 8).decode()

class Rsa:
    """para 加密：每 32 字节一块，RSA-1024/PKCS1"""
    def __init__(self):
        self.key = RSA.import_key(DATA_RSA_PEM)
        self.c = PKCS1_v1_5.new(self.key)

    def encode(self, obj):
        t = obj if isinstance(obj, str) else json.dumps(obj, separators=(',', ':'), ensure_ascii=False)
        raw = t.encode()
        return b''.join(self.c.encrypt(raw[i:i + RSA_CHUNK])
                        for i in range(0, len(raw), RSA_CHUNK)).hex()

# ============================================================
# HTTP 会话
# ============================================================
class Session:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update({'Accept': 'application/json, text/plain, */*',
                               'Accept-Language': 'zh-CN,zh;q=0.9'})
        if CFG['proxy']:
            self.s.proxies = {'http': CFG['proxy'], 'https': CFG['proxy']}
        self._last = 0

    def _wait(self):
        gap = 1.5 - (time.time() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.time()

    def req(self, method, url, **kw):
        self._wait()
        kw.setdefault('timeout', 30)
        # requests 对 str 类型的 body 按 latin-1 编码，遇到「广西」这类中文直接报错
        if isinstance(kw.get('data'), str):
            kw['data'] = kw['data'].encode('utf-8')
        h = dict(kw.get('headers') or {})
        h.setdefault('User-Agent', ua_for(url))
        kw['headers'] = h
        for i in range(3):
            try:
                r = self.s.request(method, url, **kw)
                if r.status_code in (429, 500, 502, 503, 504):
                    if i == 2:
                        r.raise_for_status()
                    time.sleep(2 * (i + 1))
                    continue
                r.raise_for_status()
                return r
            except requests.RequestException:
                if i == 2:
                    raise
                time.sleep(2 * (i + 1))

    def get(self, url, **kw):
        return self.req('GET', url, **kw)

    def post(self, url, **kw):
        return self.req('POST', url, **kw)

    @staticmethod
    def js(r):
        try:
            return r.json()
        except Exception:
            return None

# ============================================================
# 登录
# ============================================================
def load_cache():
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log('[缓存] 无法读取缓存，将重新登录')
        return {}

def save_cache(c):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                         dir=os.path.dirname(CACHE_FILE), delete=False) as f:
            tmp = f.name
            json.dump(c, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CACHE_FILE)
    except OSError:
        log('[缓存] 保存失败，原有缓存未覆盖')
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

def get_ticket_by_token(token, user_id, phone, s):
    xml = ('<Request><HeaderInfos><Code>getSingle</Code><Timestamp>%s</Timestamp>'
           '<BroadAccount></BroadAccount><BroadToken></BroadToken>'
           '<ClientType>#9.6.1#channel50#iPhone 14 Pro Max#</ClientType>'
           '<ShopId>20002</ShopId><Source>110003</Source><SourcePassword>Sid98s</SourcePassword>'
           '<Token>%s</Token><UserLoginName>%s</UserLoginName></HeaderInfos>'
           '<Content><Attach>test</Attach><FieldData><TargetId>%s</TargetId>'
           '<Url>4a6862274835b451</Url></FieldData></Content></Request>'
           ) % (datetime.now().strftime('%Y%m%d%H%M%S'), token, phone, des3_enc(user_id))
    r = s.post(LOGIN_HOST + '/map/clientXML', data=xml.encode(),
               headers={'Content-Type': 'application/xml; charset=UTF-8', 'user-agent': UA_NATIVE})
    t = r.text or ''
    if '<Ticket>' not in t:
        raise RuntimeError('换票失败: ' + t[:150])
    return des3_dec(t.split('<Ticket>')[1].split('</Ticket>')[0])

def login(s, phone=None, pwd=None):
    phone = phone or CFG['phone']
    pwd = pwd if pwd is not None else CFG['password']
    cache = load_cache()
    hit = cache.get(phone) or {}
    if not isinstance(hit, dict):
        hit = {}

    # 复用缓存 token
    if hit.get('token') and hit.get('userId'):
        try:
            uid = get_ticket_by_token(hit['token'], hit['userId'], phone, s)
            return {'token': hit['token'], 'userId': hit['userId'], 'uid': uid, 'cached': True}
        except requests.RequestException:
            raise
        except RuntimeError:
            pass

    dev = device_id(phone)
    ts = datetime.now().strftime('%Y%m%d%H%M%S')
    plain = 'iPhone 14 15.4.0%s%s%s%s0$$$0.' % (dev[:12], phone, ts, pwd)
    body = {
        'content': {'fieldData': {
            'accountType': '', 'authentication': shift(pwd),
            'deviceUid': '3' + phone, 'isChinatelecom': '0',
            'loginAuthCipherAsymmertric': rsa_b64(plain),
            'loginType': '4', 'phoneNum': shift(phone),
            'systemVersion': '15.4.0', 'androidId': shift(dev),
        }, 'attach': 'iPhone'},
        'headerInfos': {
            'code': 'userLoginNormal', 'clientType': '#12.2.0#channel50#iPhone 14 Pro#',
            'timestamp': ts, 'shopId': '20002', 'source': '110003',
            'sourcePassword': 'Sid98s', 'userLoginName': shift(phone),
        },
    }
    r = s.post(LOGIN_HOST + '/login/client/userLoginNormal', json=body,
               headers={'Content-Type': 'application/json; charset=UTF-8',
                        'Accept': 'application/json', 'user-agent': UA_NATIVE})
    j = Session.js(r) or {}
    resp = j.get('responseData') or {}
    code = str(resp.get('resultCode') or '')
    data = ((resp.get('data') or {}).get('loginSuccessResult')) or {}
    if code != '0000' or not data.get('token'):
        if code == '3006':
            raise RuntimeError('登录失败[3006] 设备未信任：请先运行 get_deviceid.py 完成一次性授权')
        raise RuntimeError('登录失败[%s]: %s' % (code, resp.get('resultDesc') or '无描述'))

    out = {'token': data['token'], 'userId': data.get('userId')}
    out['uid'] = get_ticket_by_token(out['token'], out['userId'], phone, s)
    cache[phone] = {'token': out['token'], 'userId': out['userId'], 'deviceId': dev,
                    't': int(time.time())}
    save_cache(cache)
    return out

# ============================================================
# 签到域
# ============================================================
class Sign:
    def __init__(self, s, ticket):
        self.s = s
        self.ticket = ticket
        self.rsa = Rsa()
        self.sign = None
        self.acc_id = None
        self.phone = None
        self.token = ''
        self.user_id = ''

    def open(self):
        self.s.get(SIGN_HOST + SIGN_PAGE, params={
            'ticket': self.ticket, 'version': '13.5.0', 'cmpid': 'signin-khd-myjh-jt'},
            headers={'Referer': SIGN_HOST + '/'})
        r = self.s.get(SIGN_HOST + '/jt-sign/ssoHomLogin', params={'ticket': self.ticket})
        j = Session.js(r) or {}
        if str(j.get('resoultCode')) != '0':
            r = self.s.get(SIGN_HOST + '/jt-sign/ssoHomLogin')
            j = Session.js(r) or {}
        if str(j.get('resoultCode')) != '0':
            raise RuntimeError('取 sign 失败: %s' % str(j)[:150])
        self.sign = j.get('sign')
        self.acc_id = j.get('accId')
        if j.get('userNum'):
            try:
                self.phone = aes_dec_hex(j['userNum'])
            except Exception:
                pass
        return j

    def _h(self, path):
        h = {'Content-Type': 'application/json;charset=utf-8',
             'Referer': SIGN_HOST + SIGN_PAGE}
        if self.sign:
            h['sign'] = self.sign
        return h

    def api(self, path, body=None):
        url = SIGN_HOST + path
        if body is None:
            return Session.js(self.s.get(url, headers=self._h(path)))
        return Session.js(self.s.post(url, data=json.dumps(body, separators=(',', ':'), ensure_ascii=False),
                                     headers=self._h(path)))

    def para(self, path, obj):
        return self.api(path, {'para': self.rsa.encode(obj)})

    def _p(self):
        return self.phone or self.acc_id

    # ---- 业务 ----
    def status(self):
        return self.para('/jt-sign/api/home/userStatusInfo', {'phone': self._p()})

    def coin(self):
        j = self.para('/jt-sign/api/home/userCoinInfo', {'phone': self._p()}) or {}
        try:
            if j.get('resoultCode') is not None and str(j['resoultCode']) != '0':
                return None
            return int(j['totalCoin'])
        except (KeyError, TypeError, ValueError):
            return None

    def do_sign(self):
        return self.api('/jt-sign/webSign/sign', {'encode': aes_hex(json.dumps(
            {'phone': self._p(), 'sysType': '20002', 'date': int(time.time() * 1000)},
            separators=(',', ':')))})

    def continue_days(self):
        return self.para('/jt-sign/webSign/continueSignDays', {'phone': self._p()})

    def exchange_prize(self, t='7'):
        return self.para('/jt-sign/webSign/exchangePrize', {'phone': self._p(), 'type': str(t)})

    # ---- 赚金豆 ----
    def tasks(self):
        j = self.para('/jt-sign/webSign/homepage',
                      {'phone': self._p(), 'shopId': '20001', 'type': 'hg_qd_zrwzjd'}) or {}
        if not j or (j.get('resoultCode') is not None and str(j['resoultCode']) != '0'):
            raise RuntimeError('任务列表查询失败')
        items = (((j.get('data') or {}).get('biz') or {}).get('adItems') or [])
        out = []
        for it in items:
            if not it.get('taskId'):
                continue
            out.append({'title': it.get('title') or '', 'taskId': it['taskId'],
                        'rewardId': it.get('rewardId') or '',
                        'state': str(it.get('taskState')),
                        'kind': str(it.get('contentOne'))})
        return out

    def complete(self, task_id):
        return self.para('/jt-sign/webSign/polymerize', {'phone': self._p(), 'jobId': task_id})

    def receive(self, reward_id):
        return self.para('/jt-sign/paradise/receiveReward',
                         {'phone': self._p(), 'rewardId': reward_id or ''})

    def open_msg(self):
        return self.para('/jt-sign/paradise/openMsg', {'phone': self._p()})

    def share(self):
        body = {'headerInfos': {
            'code': 'sharingGetGold', 'timestamp': datetime.now().strftime('%Y%m%d%H%M%S'),
            'broadAccount': '', 'broadToken': '',
            'clientType': '#9.6.1#channel50#iPhone 14 Pro Max#', 'shopId': '20002',
            'source': '110003', 'sourcePassword': 'Sid98s',
            'token': self.token, 'userLoginName': self._p()},
            'content': {'attach': 'test', 'fieldData': {
                'shareSource': '3', 'userId': self.user_id, 'account': shift(self._p())}}}
        r = self.s.post('https://appfuwu.189.cn:9021/query/sharingGetGold', json=body,
                        headers={'Content-Type': 'application/json; charset=UTF-8',
                                 'user-agent': UA_NATIVE})
        return Session.js(r)

    # ---- 直播平台（xbk）----
    def xbk_usercode(self):
        """第一步：从 jump 的 Location 里取 usercode（必须不跟随重定向）"""
        r = self.s.s.get('https://xbk.189.cn/xbkapi/api/auth/jump',
                         params={'userID': self.ticket, 'version': '9.3.3',
                                 'type': 'room', 'l': 'renwu'},
                         headers={'User-Agent': UA_NATIVE},
                         allow_redirects=False, timeout=20)
        loc = r.headers.get('Location') or r.headers.get('location') or ''
        m = re.search(r'usercode=(\w+)', loc)
        if not m:
            # 有些情况下 usercode 直接出现在 body
            m = re.search(r'usercode=(\w+)', r.text or '')
        return m.group(1) if m else None

    def xbk_token(self, usercode):
        """第二步：usercode 换 xtoken"""
        r = self.s.s.post('https://xbk.189.cn/xbkapi/api/auth/userinfo/codeToken',
                          json={'usercode': usercode},
                          headers={'Content-Type': 'application/json; charset=UTF-8',
                                   'User-Agent': UA_NATIVE}, timeout=20)
        j = Session.js(r) or {}
        if j.get('code') != 0:
            raise RuntimeError('xbk 换 token 失败: %s' % str(j)[:120])
        return ((j.get('data') or {}).get('token')) or ''

    def xbk_auth(self):
        """完整鉴权：usercode -> xtoken -> Authorization"""
        code = self.xbk_usercode()
        if not code:
            raise RuntimeError('未取到 usercode')
        tok = self.xbk_token(code)
        if not tok:
            raise RuntimeError('未取到 xtoken')
        # xbk 要求 Authorization: Bearer <RSA_3(base64(xtoken))>
        self._xbk_auth = 'Bearer ' + rsa_b64_xbk(tok)
        return self._xbk_auth

    def _xbk_headers(self):
        h = {'Content-Type': 'application/json; charset=UTF-8', 'User-Agent': UA_NATIVE}
        if getattr(self, '_xbk_auth', None):
            h['Authorization'] = self._xbk_auth
        return h

    def live_watch(self, lid=None):
        lid = lid or random.randint(1000, 1999)
        r = self.s.s.post('https://xbk.189.cn/xbkapi/lteration/liveTask/index/watchLiveInit',
                          json={'period': 1, 'liveId': lid},
                          headers=self._xbk_headers(), timeout=20)
        return Session.js(r)

    def live_like(self, lid=None):
        lid = lid or random.randint(1000, 1999)
        r = self.s.s.post('https://xbk.189.cn/xbkapi/lteration/room/like',
                          json={'account': self._p(), 'liveId': lid},
                          headers=self._xbk_headers(), timeout=20)
        return Session.js(r)

    # ---- 云宝 ----
    def yb_info(self):
        return self.para('/jt-sign/paradise/getParadiseInfo', {'phone': self._p()})

    def yb_food(self):
        return self.para('/jt-sign/paradise/food', {'phone': self._p()})

    def yb_rights(self):
        return self.para('/jt-sign/paradise/queryLevelRightInfo',
                         {'type': 'hg_qd_djqydh', 'accId': self.acc_id, 'shopId': '20001'})

    def yb_claim_level(self):
        """领取云宝当前等级的金豆权益（showType 9002）

        返回 (成功, 已领, 失败, 过级未领)

        官方 H5 只展示当前等级：quanyiList = resp["V" + currentLevel]。
        低等级档位对高等级账号会返回「你还未达到该等级」，不再发起请求。
        """
        info = self.yb_info() or {}
        lm = (info.get('userInfo') or {}).get('levelInfoMap') or {}
        try:
            level = int(lm['level'])
        except (KeyError, TypeError, ValueError):
            raise RuntimeError('云宝等级查询失败')
        rights = self.yb_rights() or {}
        if not rights or (rights.get('resoultCode') is not None and str(rights['resoultCode']) != '0'):
            raise RuntimeError('云宝权益查询失败')
        try:
            cur = int(rights.get('currentLevel') or level)
        except Exception:
            cur = level
        ok, skip, bad, past = [], [], [], []

        for lv in range(1, cur):
            for it in (rights.get('V%d' % lv) or []):
                if str(it.get('showType')) != '9002':
                    continue
                if str(it.get('isReceive')).lower() not in ('true', '1'):
                    past.append('V%d %s' % (lv, it.get('title') or ''))

        for it in (rights.get('V%d' % cur) or []):
            # showType 9002 = 金豆权益，其它类型不动
            if str(it.get('showType')) != '9002':
                continue
            title = str(it.get('title') or '')
            if str(it.get('isReceive')).lower() in ('true', '1'):
                skip.append('V%d %s' % (cur, title))
                continue
            body = {'id': it.get('activityId'), 'accId': self.acc_id,
                    'showType': it.get('showType'), 'showEffect': it.get('showEffect'),
                    'czValue': '0'}
            try:
                r = self.para('/jt-sign/paradise/receiverRights', body) or {}
            except Exception as e:
                bad.append('V%d %s（%s）' % (cur, title, str(e)[:40]))
                continue
            if str(r.get('resoultCode')) == '0':
                ok.append('V%d %s' % (cur, title))
            else:
                msg = str(r.get('resoultMsg') or r.get('resoultCode') or '')
                if '未达到' in msg or '已领取' in msg or '已兑换' in msg:
                    skip.append('V%d %s（%s）' % (cur, title, msg))
                else:
                    bad.append('V%d %s（%s）' % (cur, title, msg))
            time.sleep(1)
        return ok, skip, bad, past

    # ---- 签到大转盘（金豆奖品）----
    def wheel_attribution(self):
        if not getattr(self, '_att', None):
            r = self.para('/jt-sign/getAttribution', {'phone': self.acc_id}) or {}
            d = r.get('data') or {}
            self._att = {'provinceCode': str(d.get('provinceCode') or ''),
                         'province': str(d.get('province') or ''),
                         'cityCode': str(d.get('cityCode') or ''),
                         'city': str(d.get('city') or '')}
        return self._att

    def sign_wheel_info(self):
        """签到大转盘状态：剩余次数、单次消耗、当前金豆、奖品池"""
        a = self.wheel_attribution()
        r = self.para('/jt-sign/activity/getWheelStatusAndInfo',
                      {'phone': self.acc_id, 'provinceCode': a['provinceCode']}) or {}
        if str(r.get('resoultCode')) != '0':
            return {'ok': False, 'msg': str(r.get('resoultMsg') or r.get('resoultCode') or '未知')}
        d = r.get('data') or {}
        return {'ok': True,
                'left': int(d.get('remainCount') or 0),
                'cost': int(d.get('amount') or 20),
                'beans': int(d.get('beanAmount') or 0),
                'prizes': d.get('prizeList') or [],
                'instructions': str(d.get('instructions') or '')}

    def sign_wheel_spin(self):
        """抽一次签到大转盘，返回 {'ok':bool,'prize':str,'type':str,'msg':str}"""
        a = self.wheel_attribution()
        body = {'phone': self.acc_id,
                'provinceCode': a['provinceCode'], 'province': a['province'],
                'cityCode': a['cityCode'], 'city': a['city']}
        r = self.para('/jt-sign/activity/wheelRewardSubmit', body) or {}
        d = r.get('data') or {}
        code = r.get('code') if r.get('code') is not None else r.get('resoultCode')
        ok = str(code) == '0'
        return {'ok': ok,
                'prize': str(d.get('prizeName') or d.get('title') or ''),
                'type': str(d.get('prizeType') or ''),
                'msg': '' if ok else str(r.get('resoultMsg') or r.get('desc') or r)[:80]}

# ============================================================
# 商城 / 话费转盘
# ============================================================
METHOD_CODE = {
    '/gateway/golden/api/queryInfo': 'I00004',
    '/gateway/golden/api/queryTurnTable': 'I00006',
    '/gateway/golden/api/queryMonthTurnTable': 'I00015',
    '/gateway/golden/api/lottery': 'I00012',
    '/gateway/standQuery/detail/check': 'I01002',
}
NEED_USERTYPE = {'/gateway/golden/api/queryTurnTable',
                 '/gateway/golden/api/queryMonthTurnTable',
                 '/gateway/golden/api/lottery'}

class Mall:
    def __init__(self, s, uid):
        self.s = s
        self.uid = uid
        self.token = None
        self.user_type = '1'
        self.activity_id = None
        self.cost = 20
        self.month_cost = None

    def login(self):
        self.s.get(MALL_HOST + MALL_PAGE, params={'ticket': self.uid},
                   headers={'Referer': MALL_HOST + '/'})
        body = aes_b64({'ticket': self.uid,
                        'backUrl': 'https%3A%2F%2Fwapact.189.cn%3A9001',
                        'platformCode': 'P201010301', 'loginType': 2})
        r = self.s.post(MALL_HOST + '/unified/user/login', data=body,
                        headers={'Content-Type': 'application/json;charset=utf-8'})
        j = Session.js(r) or {}
        if j.get('code') != 0:
            raise RuntimeError('商城登录失败: %s' % str(j)[:150])
        self.token = (j.get('biz') or {}).get('token')
        return j

    def api(self, path, method='GET', body=None):
        p = path.split('?')[0]
        h = {'Authorization': 'Bearer ' + (self.token or ''),
             'Accept': 'application/json, text/javascript, */*; q=0.01',
             'X-Requested-With': 'XMLHttpRequest', 'fcode': 'p201041201',
             'Referer': MALL_HOST + MALL_PAGE}
        if p in METHOD_CODE:
            h['methodCode'] = METHOD_CODE[p]
        if body is not None:
            h['Content-Type'] = 'application/json;charset=utf-8'
        q = {'_': str(int(time.time() * 1000))}
        if p in NEED_USERTYPE:
            q['userType'] = self.user_type
        if p.startswith('/gateway/standQuery/detail/') and self.activity_id:
            q['activityId'] = self.activity_id
        kw = {'headers': h, 'params': q}
        if body is not None:
            kw['data'] = json.dumps(body, separators=(',', ':'), ensure_ascii=False)
        return Session.js(self.s.req(method, MALL_HOST + path, **kw))

    def beans(self):
        j = self.api('/gateway/golden/api/queryInfo') or {}
        biz = j.get('biz') or {}
        if biz.get('userType'):
            self.user_type = str(biz['userType'])
        return biz.get('amountTotal')

    def check(self):
        j = self.api('/gateway/standQuery/detail/check') or {}
        ri = (j.get('biz') or {}).get('resultInfo') or {}
        if ri.get('activitieId'):
            self.activity_id = ri['activitieId']
        return ri

    def wheel(self):
        j = self.api('/gateway/golden/api/queryTurnTable') or {}
        if j.get('code') != 0:
            return None
        biz = j.get('biz') or {}
        # 大转盘活动 ID 与单次消耗金豆，都挂在 queryTurnTable 的 biz 里
        wt = biz.get('wzTurntable') or {}
        if wt.get('code'):
            self.activity_id = str(wt['code'])
        try:
            self.cost = int(biz.get('xiaoHaoCount') or 20)
        except Exception:
            self.cost = 20
        return biz.get('turntableList') or []

    def lottery(self):
        if not self.activity_id:
            self.check()
        j = self.api('/gateway/golden/api/lottery', 'POST', {'activityId': self.activity_id}) or {}
        biz = j.get('biz') or {}
        ri = biz.get('resultInfo') or {}
        ok = str(j.get('code')) == '0' and str(biz.get('resultCode')) == '0'
        return {'ok': ok, 'msg': str(j.get('msg') or biz.get('resultMsg') or biz.get('resultCode') or '未知返回码'),
                'prize': ri.get('title'), 'type': ri.get('type'),
                'is_phone': str(ri.get('type')) == '1' or '话费' in (str(ri.get('winPromotion') or '') + str(ri.get('title') or '')),
                'beans_after': biz.get('amountTotal')}

    # ---- 月度大转盘（奖品全是话费）----
    def month_wheel(self):
        j = self.api('/gateway/golden/api/queryMonthTurnTable') or {}
        if j.get('code') != 0:
            return None
        biz = j.get('biz') or {}
        self.month_cost = None
        try:
            cost = int(biz['xiaoHaoCount'])
            if cost >= 0:
                self.month_cost = cost
        except (KeyError, TypeError, ValueError):
            pass
        return biz.get('turntableList') or []

    def month_lottery(self):
        j = self.api('/gateway/golden/api/lottery', 'POST', {'type': '1', 'activityId': ''}) or {}
        biz = j.get('biz') or {}
        ri = biz.get('resultInfo') or {}
        return {'code': str(j.get('code') if j.get('code') is not None else ''),
                'result': str(biz.get('resultCode') if biz.get('resultCode') is not None else ''),
                'prize': ri.get('title'),
                'is_phone': str(ri.get('type')) == '1'
                            or '话费' in (str(ri.get('winPromotion') or '') + str(ri.get('title') or '')),
                'beans_after': biz.get('amountTotal'),
                'msg': str(j.get('msg') or biz.get('resultMsg') or '')}

# ============================================================
# 天天有礼大转盘（翼支付福利域）
# ============================================================
class Welfare:
    """翼支付福利域 /yzf1/welfare/：奖品是 66/166/266 金豆 + 10 元券

    登录用 App 的 ticket 换 userId/sessionKey，同时下发加密后的
    phone(productNo) 和 authorId，后续请求原样回传即可。
    """

    def __init__(self, s, uid):
        self.s = s
        self.uid = uid
        self.user_id = ''
        self.session_key = ''
        self.phone = ''
        self.author_id = ''
        self.province = ''
        self.city = ''
        self.city_code = ''
        self.province_code = ''
        self.cost = 20

    def _h(self, auth=True):
        h = {'apptype': '02',
             'Accept': 'application/json, text/plain, */*',
             'Content-Type': 'application/json;charset=UTF-8',
             'Origin': MALL_HOST,
             'Referer': MALL_HOST + '/flcj1/'}
        if auth:
            h['userid'] = self.user_id
            h['sessionkey'] = self.session_key
        return h

    def _post(self, path, body):
        r = self.s.post(MALL_HOST + path,
                        data=json.dumps(body, separators=(',', ':'), ensure_ascii=False),
                        headers=self._h())
        return Session.js(r) or {}

    def login(self):
        r = self.s.post(MALL_HOST + '/yzf1/dispatch/login',
                        data=json.dumps({'appType': '02', 'authCode': self.uid, 'loginType': '1'},
                                        separators=(',', ':')),
                        headers=self._h(False))
        j = Session.js(r) or {}
        res = j.get('result') or {}
        if not j.get('success') or not res.get('userId'):
            raise RuntimeError('福利域登录失败: %s' % str(j)[:120])
        self.user_id = res.get('userId') or ''
        self.session_key = res.get('sessionKey') or ''
        self.phone = res.get('productNo') or ''
        self.author_id = res.get('authorId') or ''
        self.province = res.get('province') or ''
        self.city = res.get('city') or ''
        self.city_code = res.get('cityCode') or ''
        self.province_code = res.get('provinceCode') or ''
        return res

    def _base(self):
        return {'phone': self.phone, 'provinceCode': self.province_code,
                'authorId': self.author_id}

    def status(self):
        j = self._post('/yzf1/welfare/getWheelStatusAndInfo', self._base())
        if not j.get('success'):
            return {}
        r = j.get('result') or {}
        try:
            left = int(r.get('remainCount') or 0)
        except Exception:
            left = 0
        try:
            cost = int(r.get('amount') or 20)
        except Exception:
            cost = 20
        try:
            beans = int(r.get('beanAmount') or 0)
        except Exception:
            beans = 0
        return {'name': r.get('name') or '天天有礼大转盘',
                'left': left, 'cost': cost, 'beans': beans,
                'prizes': r.get('prizeList') or [],
                'instructions': str(r.get('instructions') or '')}

    def submit(self):
        body = self._base()
        body.update({'province': self.province, 'cityCode': self.city_code,
                     'city': self.city})
        j = self._post('/yzf1/welfare/wheelRewardSubmit', body)
        r = j.get('result') or {}
        return {'ok': bool(j.get('success')) and bool(r.get('prizeName')),
                'prize': r.get('prizeName'),
                'type': str(r.get('prizeType') or ''),
                'msg': str(j.get('errorMsg') or j.get('errorCode') or '')}

# ============================================================
# 任务
# ============================================================
def task_sign(sc):
    success = True
    st = sc.status() or {}
    d = st.get('data') or {}
    if str(st.get('resoultCode')) != '0':
        log('[签到] 状态查询失败: %s' % str(st.get('resoultMsg') or st)[:100])
        return False
    if int(d.get('isSign') or 0) == 1:
        log('[签到] 今日已签到（连续 %s 天）' % d.get('signDay'))
    else:
        r = sc.do_sign() or {}
        rd = r.get('data') or {}
        if str(r.get('resoultCode')) == '0' and int(rd.get('code') or 0) == 1:
            log('[签到] 成功 +%s 金豆，累计 %s 天' % (rd.get('coin'), rd.get('totalDay')))
        else:
            log('[签到] 失败: %s' % str(r.get('resoultMsg') or r)[:100])
            success = False
    # 连签抽奖
    if not CFG['sign_lottery']:
        return success
    try:
        c = sc.continue_days() or {}
        days = int(c.get('continueSignDays') or 0)
        for t in (7, 15, 28):
            if days == t:
                r = sc.exchange_prize(t) or {}
                if str(r.get('resoultCode')) == '0':
                    biz = ((r.get('prizeDetail') or {}).get('biz') or {})
                    log('[连签抽奖] %d 天档 → %s' % (t, biz.get('winTitle') or '已抽'))
                else:
                    log('[连签抽奖] %d 天档领取失败' % t)
                    success = False
    except Exception as e:
        log('[连签抽奖] 查询或领取异常: %s' % type(e).__name__)
        success = False
    return success

EARN_SKIP_TITLE = {
    '观看短视频': '需真实播放，接口不结算',
    'AI数字人': '需真实访问，接口不结算',
    '充话费': '需真实支付，接口不结算',
    '查看我的金豆': '需原生页面浏览，接口不结算',
}

def task_earn(sc):
    log('[赚金豆] 开始处理任务…')
    try:
        before = sc.coin()
    except requests.RequestException:
        before = None
    last = before
    paid = skipped = failed = done = 0
    seen = set()
    errors = set()
    list_failed = False

    # 任务列表是动态的：领完一个可能解锁新任务，所以跑多轮，直到没有新任务
    for rnd in range(1, 4):
        try:
            tasks = sc.tasks()
        except Exception as e:
            log('[赚金豆] 拉取任务失败: %s' % type(e).__name__)
            failed += 1
            list_failed = True
            break

        errors.difference_update(t['taskId'] for t in tasks if t['state'] not in ('0', '1'))

        todo = [t for t in tasks if t['state'] in ('0', '1') and t['taskId'] not in seen]
        if not todo:
            if rnd == 1:
                log('[赚金豆] 没有可做的任务（共 %d 个）' % len(tasks))
            break
        log('[赚金豆] 第 %d 轮：待处理 %d 个（共 %d 个），当前 %s 金豆'
            % (rnd, len(todo), len(tasks), last))

        for i, t in enumerate(todo, 1):
            tag = '%d/%d' % (i, len(todo))
            title = t['title'][:18]
            k = t['kind']

            # 服务端校验真实行为（播放/访问/支付/原生页面），调接口返回成功也不结算
            why = next((v for x, v in EARN_SKIP_TITLE.items() if x in t['title']), None)
            if why:
                seen.add(t['taskId'])
                skipped += 1
                log('[赚金豆] %s %s · %s，跳过' % (tag, title, why))
                continue

            # 直播平台（xbk）任务：鉴权链路未完全打通，直接跳过
            if k in ('10', '13', '11', '12'):
                seen.add(t['taskId'])
                skipped += 1
                log('[赚金豆] %s %s · 直播任务跳过' % (tag, title))
                continue

            try:
                if k == '3':
                    sc.receive(t['rewardId'])
                elif k == '5':
                    sc.open_msg()
                elif k == '6':
                    sc.share()
                else:
                    sc.complete(t['taskId'])
            except Exception as e:
                failed += 1
                errors.add(t['taskId'])
                log('[赚金豆] %s %s ✗ %s' % (tag, title, str(e)[:60]))
                continue

            time.sleep(1.2)
            try:
                now = sc.coin()
            except requests.RequestException:
                now = None
            gain = now - last if now is not None and last is not None else None
            last = now
            done += 1
            if gain is not None and gain > 0:
                seen.add(t['taskId'])
                errors.discard(t['taskId'])
                paid += 1
                log('[赚金豆] %s %s ✓ +%d（%s）' % (tag, title, gain, now))
            else:
                log('[赚金豆] %s %s · 未结算（%s）' % (tag, title, now))

    delta = str(last - before) if last is not None and before is not None else '未知'
    log('[赚金豆] 结束：%d 个到账，净变化 %s 金豆（%s → %s）%s%s%s'
        % (paid, delta, before, last,
           '，%d 个未结算' % (done - paid) if done - paid else '',
           '，%d 个跳过' % skipped if skipped else '',
           '，%d 个出错' % failed if failed else ''))
    return not errors and not list_failed

def fmt_pool(pool, subset=None):
    """奖品池概率：不同活动 odds 标尺不同（万分比/百万分比），按整池总和归一到百分比"""
    total = sum(float(p.get('odds') or 0) for p in pool or [])
    items = pool if subset is None else subset
    out = []
    for p in items or []:
        o = float(p.get('odds') or 0)
        pct = (o / total * 100) if total else 0
        out.append('%s %s' % (p.get('title'), ('%.4f%%' % pct) if pct < 1 else ('%.2f%%' % pct)))
    return '、'.join(out)

def parse_rates(text):
    """从活动说明里解析「奖品名称：X，...中奖概率：N%」→ {标题: 概率}"""
    rates = {}
    for m in re.finditer(
            r'奖品名称[:：]\s*([^，,<]+?)\s*[，,].*?中奖概率[:：]\s*([\d.]+)\s*%',
            text or '', re.S):
        try:
            rates[m.group(1).strip()] = float(m.group(2)) / 100.0
        except Exception:
            pass
    return rates

def odds_map(pool, rates=None):
    """{标题: 概率}：优先用接口 odds（按整池归一），否则用说明文本里的概率"""
    total = sum(float(p.get('odds') or 0) for p in pool or [])
    out = {}
    for p in pool or []:
        t = str(p.get('title') or '')
        if p.get('odds') is not None and total:
            out[t] = out.get(t, 0) + float(p['odds']) / total
        elif rates and t in rates:
            out[t] = rates[t]
    return out

def _pool_judge(pool, rates=None, cost=20):
    """统一抽奖判定：有话费 → 抽；无话费 → 金豆中奖率≥门槛且期望不亏才抽"""
    pool = pool or []
    weights = []
    for p in pool:
        try:
            value = float(p.get('odds'))
            weights.append(value if math.isfinite(value) and value >= 0 else None)
        except (TypeError, ValueError):
            weights.append(None)
    total = sum(weights) if weights and all(v is not None for v in weights) else 0
    phones, beans = [], []
    for index, p in enumerate(pool):
        t = str(p.get('title') or '')
        r = weights[index] / total if total else (rates or {}).get(t)
        if r is not None and (not math.isfinite(r) or not 0 <= r <= 1):
            r = None
        if str(p.get('type')) == '1' or '话费' in t + str(p.get('winPromotion') or ''):
            phones.append(t)
            continue
        m = re.search(r'(\d+(?:\.\d+)?)\s*金豆', t)
        if str(p.get('type')) == '3' or m:
            beans.append((t, r, float(m.group(1)) if m else 0.0))
    if phones:
        return True, '有话费（%s）' % '、'.join(phones)
    if not beans:
        return False, '无话费，也没有金豆奖品'
    if any(r is None for _, r, _ in beans):
        return False, '无话费，金豆中奖率未公开'
    rate = sum(r for _, r, _ in beans)
    ev = sum(r * v for _, r, v in beans)
    net = ev - cost
    msg = ('无话费，金豆中奖率 %.0f%%，毛期望 +%.1f/次（成本 %d，净 %+.1f）'
           % (rate * 100, ev, cost, net))
    if rate >= CFG['wheel_min_bean_rate'] and net >= 0:
        return True, msg
    return False, msg + '，低于门槛'

def pool_decision(pool, rates=None, cost=20):
    """_pool_judge 的包装：CT_WHEEL_REQUIRE_PHONE=false 时无条件抽"""
    ok, why = _pool_judge(pool, rates, cost)
    if not ok and not CFG['wheel_require_phone']:
        return True, why + '，已关闭门槛，强制抽'
    return ok, why

def wheel_daily(mc):
    """日常大转盘：唯一有话费奖品的商城转盘"""
    pool = mc.wheel()
    if pool is None:
        log('[转盘] 奖品池读取失败，按规则不抽')
        return 0
    phones = [p for p in pool
              if str(p.get('type')) == '1'
              or '话费' in (str(p.get('winPromotion') or '') + str(p.get('title') or ''))]
    ok, why = pool_decision(pool, cost=mc.cost)
    log('[转盘] 判定：%s → %s' % (why, '抽' if ok else '跳过'))
    if phones:
        log('[转盘] 话费奖品：%s' % fmt_pool(pool, phones))
    if not ok:
        return 0

    ri = mc.check()
    if not ri:
        log('[转盘] 活动信息读取失败（未取到 activityId）')
        return 0
    chance = int(ri.get('chanceCount') or 0)
    log('[转盘] 剩余次数 %s / %s（每次消耗 %s 金豆）'
        % (chance, ri.get('userMaximum'), mc.cost))
    if chance <= 0:
        log('[转盘] 今日次数已用完')
        return 0

    got = 0
    for i in range(min(CFG['wheel_times'], chance)):
        ri = mc.check()
        beans = mc.beans()
        if int(ri.get('chanceCount') or 0) <= 0:
            log('[转盘] 次数用完')
            break
        if (beans or 0) < mc.cost:
            log('[转盘] 金豆不足（%s < %s）' % (beans, mc.cost))
            break
        d = mc.lottery()
        if not d.get('ok'):
            log('[转盘] 抽奖失败：%s' % d.get('msg'))
            break
        got += 1
        log('[转盘] 第 %d 次：%s%s（剩余 %s 金豆）'
            % (i + 1, d.get('prize'), ' ✅话费' if d.get('is_phone') else '', d.get('beans_after')))
        time.sleep(2)
    return got

def wheel_month(mc):
    """月度大转盘「月月抽好礼」：奖品全是话费，活动开关在服务端（未开放返回 411）"""
    pool = mc.month_wheel()
    if pool is None:
        log('[月度转盘] 奖品池读取失败')
        return 0
    if mc.month_cost is None:
        log('[月度转盘] 未公开单次成本，跳过')
        return 0
    log('[月度转盘] 奖品：%s' % fmt_pool(pool))
    ok, why = pool_decision(pool, cost=mc.month_cost)
    log('[月度转盘] 判定：%s → %s' % (why, '抽' if ok else '跳过'))
    if not ok:
        return 0
    got = 0
    for i in range(CFG['wheel_times']):
        beans = mc.beans()
        if beans is None or beans < mc.month_cost:
            log('[月度转盘] 金豆不足或余额未知')
            break
        d = mc.month_lottery()
        # 月度转盘没有公开次数，靠 resultCode 判断状态
        rc = d.get('result')
        if d.get('code') != '0':
            log('[月度转盘] 接口异常 code=%s' % d.get('code'))
            break
        if rc == '411':
            log('[月度转盘] 本期未开放（411），跳过')
            break
        if rc == '412':
            log('[月度转盘] 次数已用完')
            break
        if rc == '413':
            log('[月度转盘] 奖品已抢光')
            break
        if rc == '420':
            log('[月度转盘] 金豆不足')
            break
        if rc != '0':
            log('[月度转盘] 第 %d 次未成功（resultCode=%s）%s'
                % (i + 1, rc, d.get('msg') or ''))
            break
        got += 1
        log('[月度转盘] 第 %d 次：%s%s（剩余 %s 金豆）'
            % (i + 1, d.get('prize'), ' ✅话费' if d.get('is_phone') else '', d.get('beans_after')))
        time.sleep(2)
    return got

def wheel_sign(sc):
    """签到大转盘：奖品是 88/188/288 金豆 + 券，20 金豆一次，期望正收益"""
    info = sc.sign_wheel_info()
    if not info.get('ok'):
        log('[签到转盘] 状态查询失败：%s' % info.get('msg'))
        return 0
    left, cost, beans = info['left'], info['cost'], info['beans']
    ok, why = pool_decision(info.get('prizes'), parse_rates(info.get('instructions')), cost)
    log('[签到转盘] 判定：%s → %s' % (why, '抽' if ok else '跳过'))
    if not ok:
        return 0
    log('[签到转盘] 剩余 %d 次，%d 金豆/次，当前 %d 金豆；奖品：%s'
        % (left, cost, beans, '、'.join(str(p.get('title')) for p in info['prizes'])))
    if left <= 0:
        log('[签到转盘] 今日次数已用完')
        return 0

    got = 0
    for i in range(min(CFG['wheel_times'], left)):
        if left <= 0:
            break
        if beans < cost:
            log('[签到转盘] 金豆不足（%d < %d）' % (beans, cost))
            break
        r = sc.sign_wheel_spin()
        if not r['ok']:
            log('[签到转盘] 第 %d 次失败：%s' % (i + 1, r['msg']))
            break
        got += 1
        log('[签到转盘] 第 %d 次：%s%s'
            % (i + 1, r['prize'], ' ✅金豆' if r['type'] == '3' else ''))
        time.sleep(2)
        info = sc.sign_wheel_info()
        if not info.get('ok'):
            log('[签到转盘] 状态刷新失败，停止抽奖')
            break
        beans, left, cost = info['beans'], info['left'], info['cost']
    return got

def wheel_welfare(wf):
    """天天有礼大转盘：66/166/266 金豆合计 49%，20 金豆一次，期望 +59 金豆"""
    try:
        wf.login()
    except Exception as e:
        log('[福利转盘] 登录失败：%s' % str(e)[:120])
        return 0

    st = wf.status()
    if not st:
        log('[福利转盘] 状态查询失败')
        return 0
    left, cost, beans = st['left'], st['cost'], st['beans']
    ok, why = pool_decision(st.get('prizes'), parse_rates(st.get('instructions')), cost)
    log('[福利转盘] 判定：%s → %s' % (why, '抽' if ok else '跳过'))
    if not ok:
        return 0
    log('[福利转盘] 剩余 %d 次，%d 金豆/次，当前 %d 金豆' % (left, cost, beans))
    if left <= 0:
        log('[福利转盘] 今日次数已用完')
        return 0
    if beans < cost:
        log('[福利转盘] 金豆不足（%d < %d）' % (beans, cost))
        return 0

    got = 0
    for i in range(CFG['wheel_times']):
        if left <= 0:
            log('[福利转盘] 次数已用完')
            break
        if beans < cost:
            log('[福利转盘] 金豆不足（%d < %d）' % (beans, cost))
            break
        d = wf.submit()
        if not d['ok']:
            log('[福利转盘] 第 %d 次失败：%s' % (i + 1, d['msg'] or '未知原因'))
            break
        got += 1
        log('[福利转盘] 第 %d 次：%s%s'
            % (i + 1, d['prize'], ' ✅金豆' if d['type'] == '9' else ''))
        time.sleep(2)
        st2 = wf.status()
        if not st2:
            log('[福利转盘] 状态刷新失败，停止抽奖')
            break
        left, beans, cost = st2['left'], st2['beans'], st2['cost']
    return got

def task_wheel(mc, sc=None):
    n, success = 0, True
    mall_ready = False
    try:
        mc.login()
        mall_ready = True
    except Exception as e:
        log('[转盘] 商城登录失败: %s' % type(e).__name__)
        success = False
    jobs = []
    if mall_ready:
        jobs.extend([('日常转盘', lambda: wheel_daily(mc)),
                     ('月度转盘', lambda: wheel_month(mc))])
    if sc:
        jobs.append(('签到转盘', lambda: wheel_sign(sc)))
    jobs.append(('福利转盘', lambda: wheel_welfare(Welfare(mc.s, mc.uid))))
    for name, job in jobs:
        try:
            n += job()
        except Exception as e:
            log('[%s] 异常: %s' % (name, type(e).__name__))
            success = False
    log('[转盘] 本轮共抽 %d 次' % n)
    return success


def task_yunbao(sc):
    claimed = set()
    reported_past = set()
    def level_info():
        info = sc.yb_info() or {}
        lm = (info.get('userInfo') or {}).get('levelInfoMap') or {}
        if lm.get('level') is None:
            raise RuntimeError('云宝等级查询失败')
        return lm

    def claim():
        ok, skip, bad, past = sc.yb_claim_level()
        claimed.update(ok)
        claimed.update(skip)
        past = [item for item in past if item not in claimed and item not in reported_past]
        if ok:
            log('[云宝] 领取等级金豆：%s' % '、'.join(ok))
        if past:
            log('[云宝] 过级未领：%s' % '、'.join(past))
            reported_past.update(past)
        if bad:
            log('[云宝] 领取失败：%s；停止喂养，避免升级后丢失权益' % '、'.join(bad))
        return not bad

    lm = level_info()
    log('[云宝] 等级 V%s，成长值 %s/%s' %
        (lm.get('level'), lm.get('growthValue'), lm.get('fullGrowthCoinValue')))
    # 喂养前领取当前档，每次喂养后刷新并领取，避免跨级丢奖励。
    if not claim():
        return False
    limit = CFG['yunbao_feed']
    fed = 0
    # -1 由服务端日上限结束；有限保护避免异常成功响应造成无限循环。
    cap = limit if limit >= 0 else 1000
    for _ in range(cap):
        r = sc.yb_food() or {}
        if str(r.get('resoultCode')) != '0':
            log('[云宝] 停止喂养：%s' % (r.get('resoultMsg') or r.get('resoultCode') or '响应无效'))
            break
        fed += 1
        time.sleep(1.5)
        lm = level_info()
        if not claim():
            return False
    else:
        if limit < 0:
            log('[云宝] 达到保护上限，请检查服务端响应')
            return False
    log('[云宝] 喂养 %d 次，当前等级 V%s' % (fed, lm.get('level')))
    return True

# ============================================================
# 主流程
# ============================================================
def run_one(phone, pwd, idx, total):
    """跑单个账号的完整流程"""
    if total > 1:
        log('===== 账号 %d/%d：%s =====' % (idx, total, mask(phone)))
    s = Session()
    try:
        u = login(s, phone, pwd)
        log('登录成功%s' % ('（缓存）' if u.get('cached') else ''))
    except Exception as e:
        log('登录失败: %s' % str(e)[:150])
        return False

    sc = None
    if any(t in CFG['tasks'] for t in ('sign', 'earn', 'yunbao', 'wheel')):
        sc = Sign(s, u['uid'])
        sc.token, sc.user_id = u.get('token', ''), u.get('userId', '')
        try:
            sc.open()
            log('签到域就绪（%s）' % mask(sc.phone))
        except Exception as e:
            log('签到域失败: %s' % str(e)[:120])
            sc = None

    success = sc is not None
    jobs = {
        'sign': lambda: task_sign(sc),
        'earn': lambda: task_earn(sc),
        'wheel': lambda: task_wheel(Mall(s, u['uid']), sc),
        'yunbao': lambda: task_yunbao(sc),
    }
    for name in ('sign', 'earn', 'wheel', 'yunbao'):
        if name not in CFG['tasks']:
            continue
        if name != 'wheel' and sc is None:
            continue
        try:
            if jobs[name]() is False:
                success = False
        except Exception as e:
            log('[%s] 任务异常: %s；继续后续任务' % (name, type(e).__name__))
            success = False
    return success


def main():
    LOG.clear()
    accts = accounts()
    if not CFG['tasks'] or set(CFG['tasks']) - {'sign', 'earn', 'wheel', 'yunbao'}:
        log('CT_TASKS 配置无效')
        return 2
    if not accts:
        log('缺少 CT_PHONE 或 CT_PASSWORD')
        return 2
    log('共 %d 个账号，任务 %s' % (len(accts), ','.join(CFG['tasks'])))

    ok = 0
    for i, (phone, pwd) in enumerate(accts, 1):
        if not pwd:
            log('账号 %s 缺少密码，跳过' % mask(phone))
            continue
        try:
            if run_one(phone, pwd, i, len(accts)):
                ok += 1
        except Exception as e:
            log('账号 %s 异常: %s' % (mask(phone), str(e)[:120]))
        if i < len(accts):
            time.sleep(3)

    log('完成：%d/%d 个账号成功' % (ok, len(accts)))
    return 0 if ok == len(accts) else 1

if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
