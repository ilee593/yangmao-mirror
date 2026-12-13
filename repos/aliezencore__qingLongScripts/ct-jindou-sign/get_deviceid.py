#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中国电信 DeviceId 一次性授权（本地网页版）

为什么需要这一步
---------------
电信密码登陆会校验设备信任。新设备（新 IP / 新环境）直接密码登陆返回：
    resultCode = 3006  设备未信任
需要先做一次「滑块 + 短信验证」，服务端才会把这个设备登记为受信任。
之后密码登陆长期免验证码（本脚本只需跑一次）。

DeviceId 取值
-------------
    md5("CT_IOS_11_" + 手机号)
与 App 内部算法一致，本脚本在短信登陆成功后直接显示并写入 .ct_cache.json（若存在）。

用法
----
python get_deviceid.py                  # 启动并自动打开浏览器
python get_deviceid.py --port 8765      # 指定端口
python get_deviceid.py --no-browser     # 只启动服务，不自动开浏览器
python get_deviceid.py --host 0.0.0.0   # 局域网内用手机操作

流程
----
1. 浏览器打开 http://127.0.0.1:8765/
2. 输入手机号 → 点「获取滑块」
3. 拖动滑块，小图跟着走，对准缺口 → 点「发送短信」
4. 填入 6 位验证码 → 提交
5. 页面显示 DeviceId，可复制；填服务密码还能验证是否已生效

依赖：pip install requests   （pycryptodome 可选）
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import requests

try:
    from Crypto.Cipher import AES, PKCS1_v1_5
    from Crypto.PublicKey import RSA
    from Crypto.Util.Padding import pad
except ImportError:  # 装不上 pycryptodome 时用同目录的纯 Python 实现
    _here = os.path.dirname(os.path.abspath(__file__))
    if _here not in sys.path:
        sys.path.insert(0, _here)
    from purecrypto import AES, PKCS1_v1_5, RSA, pad

# ---------------- 常量 ----------------
LOGIN_HOST = 'https://appgologin.189.cn:9031'
SVC_HOST = 'https://appgologinsz.189.cn'

RSA_B64 = (
    'MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDBkLT15ThVgz6/NOl6s8GNPofd'
    'WzWbCkWnkaAm7O2LjkM1H7dMvzkiqdxU02jamGRHLX/ZNMCXHnPcW/sDhiFCBN18'
    'qFvy8g6VYb9QtroI09e176s+ZCtiv7hbin2cCTj99iUpnEloZm19lwHyo69u5UMi'
    'PMpq0/XKBO8lYhN/gwIDAQAB'
)

HEADERS = {
    'Accept': 'application/json',
    'Content-Type': 'application/json; charset=UTF-8',
    'Connection': 'Keep-Alive',
    'user-agent': 'P216010901',
}

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.ct_cache.json')

# ---------------- 加密 ----------------
def shift(s, n=2):
    return ''.join(chr((ord(c) + n) & 0xFFFF) for c in s)

def rsa_b64(text):
    key = RSA.import_key(base64.b64decode(RSA_B64))
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(text.encode())).decode()

def aes_ecb_b64(text, key):
    c = AES.new(key, AES.MODE_ECB)
    return base64.b64encode(c.encrypt(pad(text.encode(), 16))).decode()

def mask(p):
    return p[:3] + '****' + p[-4:] if len(p) >= 7 else '***'

# ---------------- 协议 ----------------
class Auth:
    def __init__(self, phone):
        self.phone = phone
        self.uid = hashlib.md5(('CT_IOS_11_%s' % phone).encode()).hexdigest()
        self.key = ''
        self.isct = '0'
        self.slider = None
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        if os.environ.get('CT_PROXY'):
            p = os.environ['CT_PROXY']
            self.s.proxies = {'http': p, 'https': p}

    def _call(self, host, code, field_data, header_extra=None):
        hdr = {
            'broadAccount': '', 'broadToken': '',
            'fixedLineAccount': '', 'fixedLineToken': '',
            'provinceCode': '', 'code': code,
            'source': '120002', 'sourcePassword': 'TiqmIZ',
            'userLoginName': '',
            'clientType': '#13.4.0#channel50#iPhone 11 Pro Max#',
            'token': '', 'timestamp': datetime.now().strftime('%Y%m%d%H%M%S'),
            'shopId': '20004',
        }
        if header_extra:
            hdr.update(header_extra)
        body = {'headerInfos': hdr,
                'content': {'attach': 'iPhone', 'fieldData': field_data}}
        r = self.s.post('%s/login/client/%s' % (host, code), json=body, timeout=25)
        j = r.json()
        resp = j.get('responseData') or {}
        return resp, (resp.get('data') or {})

    def challenge(self):
        """取随机码 + 滑块图，不发短信"""
        rf = {'deviceUid': self.uid, 'imsi': '', 'key': self.key, 'payType': '',
              'phoneNum': shift(self.phone), 'salesProdId': '', 'scene': '55',
              'signatureString': '', 'validationCode': ''}
        rf2 = dict(rf)
        rf2.pop('signatureString')
        rf2['signSignatureString'] = ''
        try:
            _, d = self._call(SVC_HOST, 'getLoginRandomCode', rf)
        except Exception:
            _, d = self._call(SVC_HOST, 'getLoginRandomCode', rf2)
        if d.get('key'):
            self.key = d['key']
        if d.get('isChinatelecom') is not None:
            self.isct = str(d['isChinatelecom'])

        sf = {'account': shift(self.phone), 'clientType': '1',
              'deviceUid': shift(self.uid), 'scene': '1'}
        _, sl = self._call(SVC_HOST, 'getSliderVerificationPicture', sf)
        bg = sl.get('backgroundImg') or sl.get('bigImg')
        piece = sl.get('sliderImg') or sl.get('smallImg')
        if not bg or not piece or not sl.get('key') or not sl.get('extra'):
            raise RuntimeError('滑块数据不完整: %s' % str(sl)[:150])
        self.slider = {'key': sl['key'], 'extra': sl['extra']}
        return {
            'background': bg, 'piece': piece,
            'bg_w': sl.get('backgroundWidth'), 'bg_h': sl.get('backgroundHeight'),
            'piece_w': sl.get('sliderWidth'), 'piece_h': sl.get('sliderHeight'),
        }

    def send_sms(self, distance, track, start, end):
        """提交滑动结果并触发短信"""
        if not self.slider:
            raise RuntimeError('请先获取滑块')
        key = base64.b64decode(self.slider['extra'])
        f = {'account': shift(self.phone), 'clientType': '1',
             'deviceUid': shift(self.uid),
             'distance': aes_ecb_b64('%.4f' % distance, key),
             'startTime': aes_ecb_b64(str(start), key),
             'endTime': aes_ecb_b64(str(end), key),
             'key': self.slider['key'], 'scene': '1', 'shopId': '20002',
             'slidingTrack': aes_ecb_b64(track, key)}
        _, v = self._call(SVC_HOST, 'verificationSliderPicture', f)
        sig = v.get('signSignatureString')
        if not sig:
            raise RuntimeError('滑块校验未通过，请重拖或换一张')

        f2 = {'deviceUid': self.uid, 'imsi': '', 'key': self.key, 'payType': '',
              'phoneNum': shift(self.phone), 'salesProdId': '', 'scene': '55',
              'signSignatureString': sig, 'validationCode': ''}
        resp, d = self._call(SVC_HOST, 'getLoginRandomCode', f2)
        if d.get('key'):
            self.key = d['key']
        code = str(resp.get('resultCode') or '')
        desc = str(resp.get('resultDesc') or '')
        if code not in ('0', '0000') and not any(x in desc for x in ('成功', '60s', '重复')):
            raise RuntimeError('发送短信失败[%s]: %s' % (code, desc))
        return True

    def submit_sms(self, sms):
        """短信登陆，成功后设备即被信任"""
        ts = datetime.now().strftime('%Y%m%d%H%M%S')

        def pad_to(v, n):
            return (v or '')[:n].ljust(n, '$')

        plain = ('iPhone 11'.ljust(10, ' ') + '16.1.' + self.uid[:12] + self.phone[:11]
                 + ts[:14] + pad_to(sms, 6) + pad_to('0', 4) + pad_to('0.000000', 2))
        f = {'accountType': '',
             'authentication': base64.b64encode(shift(sms).encode()).decode(),
             'clientType': '1', 'deviceUid': self.uid,
             'isChinatelecom': self.isct or '1',
             'loginAuthCipherAsymmertric': rsa_b64(plain),
             'loginType': '2', 'phoneNum': shift(self.phone),
             'signatureString': '', 'systemVersion': '16.1.1'}
        resp, d = self._call(SVC_HOST, 'userLoginNormal', f,
                             {'userLoginName': shift(self.phone), 'timestamp': ts})
        lr = d.get('loginSuccessResult') or {}
        if not lr.get('token'):
            fail = d.get('loginFailResult') or {}
            raise RuntimeError('短信登陆失败: %s' % (fail.get('resultDesc') or fail.get('resultCode')
                                                  or str(resp)[:120]))
        return lr

    def verify_password(self, pwd):
        """用服务密码确认 DeviceId 是否已生效"""
        ts = datetime.now().strftime('%Y%m%d%H%M00')
        plain = 'iPhone 14 15.4.0%s%s%s%s0$$$0.' % (self.uid[:12], self.phone, ts, pwd)
        f = {'accountType': '', 'authentication': shift(pwd),
             'deviceUid': '3' + self.phone, 'isChinatelecom': '0',
             'loginAuthCipherAsymmertric': rsa_b64(plain),
             'loginType': '4', 'phoneNum': shift(self.phone),
             'systemVersion': '15.4.0', 'androidId': shift(self.uid)}
        body = {'content': {'fieldData': f, 'attach': 'iPhone'},
                'headerInfos': {'code': 'userLoginNormal',
                                'clientType': '#12.2.0#channel50#iPhone 14 Pro#',
                                'timestamp': ts, 'shopId': '20002', 'source': '110003',
                                'sourcePassword': 'Sid98s', 'userLoginName': shift(self.phone)}}
        r = self.s.post(LOGIN_HOST + '/login/client/userLoginNormal', json=body, timeout=25)
        resp = (r.json().get('responseData') or {})
        return str(resp.get('resultCode') or ''), str(resp.get('resultDesc') or '')

# ---------------- 页面 ----------------
PAGE = r'''<!DOCTYPE html><html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light">
<title>电信 DeviceId 授权</title>
<style>
:root{--blue:#1a73e8;--blue-d:#1667d0;--line:#e6eaf0;--ink:#1f2733;--muted:#8b95a5}
*{box-sizing:border-box}
html,body{margin:0}
body{display:flex;justify-content:center;padding:26px 14px 30px;
  font:14px/1.55 -apple-system,"Segoe UI",system-ui,sans-serif;color:var(--ink);
  background:linear-gradient(180deg,#f4f7fb,#e9eff7);min-height:100%}
.wrap{width:100%;max-width:420px}
h1{font-size:17px;font-weight:650;margin:0 0 3px}
.sub{color:var(--muted);font-size:12.5px;margin:0 0 14px}
.card{background:#fff;border:1px solid var(--line);border-radius:14px;padding:13px 14px;
  box-shadow:0 6px 18px rgba(31,39,51,.06);margin-bottom:10px}
.card[hidden]{display:none}
.step{display:flex;align-items:center;gap:8px;margin-bottom:9px}
.n{width:20px;height:20px;flex:0 0 20px;border-radius:50%;background:#eaf2ff;color:var(--blue);
  font-size:11.5px;font-weight:700;display:flex;align-items:center;justify-content:center}
.lbl{font-weight:600;font-size:13.5px}
.tip{color:var(--muted);font-size:12px;margin-left:auto}
input:not([type=range]){font-size:14px;padding:9px 11px;border-radius:9px;border:1px solid var(--line);
  background:#fbfcfe;color:var(--ink);width:100%;outline:none;transition:.15s}
input:not([type=range]):focus{border-color:var(--blue);background:#fff;box-shadow:0 0 0 3px rgba(26,115,232,.12)}
button{font:600 14px/1.2 inherit;padding:10px 16px;border-radius:9px;border:0;
  background:var(--blue);color:#fff;cursor:pointer;white-space:nowrap;transition:.15s}
button:hover:not(:disabled){background:var(--blue-d)}
button:disabled{background:#c6d8f6;cursor:not-allowed}
button.ghost{background:#f2f5fa;color:#48586e;border:1px solid var(--line)}
button.ghost:hover:not(:disabled){background:#e9eef6}
.row{display:flex;gap:8px;align-items:center}
.row>input{flex:1;min-width:0}
.pic{position:relative;line-height:0;border-radius:10px;overflow:hidden;
  background:#e9edf3;border:1px solid var(--line)}
.pic img{width:100%;display:block}
.pic img.piece{position:absolute;left:0;top:0;width:auto;pointer-events:none;
  filter:drop-shadow(0 0 1.5px rgba(255,255,255,.95)) drop-shadow(0 3px 7px rgba(0,0,0,.45))}
.sliderbar{margin-top:10px;display:flex;gap:8px;align-items:center}
.rng{flex:1;-webkit-appearance:none;appearance:none;height:40px;background:transparent;
  margin:0;padding:0;border:0}
.rng::-webkit-slider-runnable-track{height:40px;border-radius:10px;border:1px solid var(--line);
  background:linear-gradient(90deg,#cfe1ff 0 var(--p,0%),#f1f4f9 var(--p,0%) 100%)}
.rng::-webkit-slider-thumb{-webkit-appearance:none;width:40px;height:40px;margin-top:-1px;
  border-radius:10px;background:linear-gradient(180deg,#4f97f7,#1a73e8);
  box-shadow:0 2px 6px rgba(26,115,232,.4);cursor:grab}
.rng:active::-webkit-slider-thumb{cursor:grabbing}
.rng::-moz-range-track{height:40px;border-radius:10px;border:1px solid var(--line);background:#f1f4f9}
.rng::-moz-range-progress{height:40px;border-radius:10px;background:#cfe1ff}
.rng::-moz-range-thumb{width:40px;height:40px;border:0;border-radius:10px;background:#1a73e8;cursor:grab}
.rng:disabled::-webkit-slider-thumb{background:#c6d8f6;box-shadow:none}
.did{display:flex;gap:8px;align-items:center}
.did code{flex:1;min-width:0;font:12.5px/1.45 ui-monospace,Consolas,monospace;color:#2b3a4d;
  background:#f6f8fb;border:1px solid var(--line);border-radius:9px;padding:9px 10px;
  word-break:break-all;user-select:all}
hr{border:0;border-top:1px solid var(--line);margin:11px 0}
#msg{margin-top:2px;font-size:12.5px;color:#6b7787;min-height:18px;white-space:pre-wrap}
#msg.ok{color:#1a7f4b}
#msg.bad{color:#c0392b}
</style></head><body><div class="wrap">

<h1>中国电信 DeviceId 授权</h1>
<p class="sub">一次性完成。授权后密码登陆长期免验证码，青龙直接可用。</p>

<div class="card">
  <div class="step"><span class="n">1</span><span class="lbl">手机号</span><span class="tip">11 位电信手机号</span></div>
  <div class="row">
    <input id="phone" placeholder="请输入手机号" inputmode="numeric" autocomplete="off" maxlength="11">
    <button id="btn1">获取滑块</button>
  </div>
</div>

<div class="card" id="c2" hidden>
  <div class="step"><span class="n">2</span><span class="lbl">拖动滑块对准缺口</span><span class="tip">对齐后发短信</span></div>
  <div class="pic"><img id="bg" alt=""><img id="piece" class="piece" alt=""></div>
  <div class="sliderbar">
    <input class="rng" type="range" id="rng" min="0" max="100" value="0" step="1" disabled>
    <button id="btnFresh" class="ghost" disabled>换一张</button>
  </div>
  <button id="btn2" style="width:100%;margin-top:9px" disabled>发送短信</button>
</div>

<div class="card" id="c3" hidden>
  <div class="step"><span class="n">3</span><span class="lbl">短信验证码</span><span class="tip">60 秒内有效</span></div>
  <div class="row">
    <input id="sms" placeholder="6 位验证码" inputmode="numeric" autocomplete="one-time-code" maxlength="6">
    <button id="btn3">提交</button>
  </div>
</div>

<div class="card" id="c4" hidden>
  <div class="step"><span class="n">&#10003;</span><span class="lbl">授权成功</span><span class="tip">每个号只需一次</span></div>
  <div class="did"><code id="did"></code><button id="btnCopy" class="ghost">复制</button></div>
  <hr>
  <div class="row">
    <input id="pwd" type="password" placeholder="服务密码（可选，验证用）" autocomplete="off">
    <button id="btn4" class="ghost">验证</button>
  </div>
</div>

<div id="msg"></div>
</div>
<script>
let geo=null, dragStart=null, dragTrack=[], dragEnd=null, dev=null, busy=false;
const $=id=>document.getElementById(id);
function say(t,k){ const m=$('msg'); m.textContent=t||''; m.className=k||''; }

async function api(path,payload){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify(payload||{}),cache:'no-store'});
  let j={};
  try{ j=await r.json(); }catch(e){ throw new Error('HTTP '+r.status); }
  if(!r.ok||j.error) throw new Error(j.error||('HTTP '+r.status));
  return j;
}

function opaqueBounds(img){
  const c=document.createElement('canvas');
  c.width=img.naturalWidth; c.height=img.naturalHeight;
  const x=c.getContext('2d');
  x.drawImage(img,0,0);
  const d=x.getImageData(0,0,c.width,c.height).data;
  let l=c.width,t=c.height,r=-1,b=-1;
  for(let y=0;y<c.height;y++)for(let i=0;i<c.width;i++){
    if(d[(y*c.width+i)*4+3]>128){ if(i<l)l=i; if(i>r)r=i; if(y<t)t=y; if(y>b)b=y; }
  }
  if(r<l||b<t) return {x:0,width:c.width};
  return {x:l,width:r-l+1};
}

function movePiece(){
  if(!geo) return;
  const v=Number($('rng').value);
  $('rng').style.setProperty('--p',(v/geo.travel*100)+'%');
  const scale=$('bg').clientWidth/geo.bgW;
  $('piece').style.width=(geo.pieceW*scale)+'px';
  $('piece').style.left=((v-geo.x)*scale)+'px';
}

async function loadChallenge(){
  dev=null; geo=null;
  $('c2').hidden=true; $('c3').hidden=true; $('c4').hidden=true;
  $('sms').value=''; $('pwd').value=''; $('did').textContent='';
  $('btn3').disabled=false; $('btn2').disabled=true;
  $('rng').disabled=true; $('btnFresh').disabled=true;
  const j=await api('/api/challenge',{phone:$('phone').value.trim()});
  $('bg').src='data:image/png;base64,'+j.background;
  $('piece').src='data:image/png;base64,'+j.piece;
  await Promise.all([$('bg').decode(),$('piece').decode()]);
  const b=opaqueBounds($('piece'));
  const travel=$('bg').naturalWidth-b.width;
  if(!(travel>0)) throw new Error('滑块图尺寸异常');
  geo={bgW:$('bg').naturalWidth,pieceW:$('piece').naturalWidth,x:b.x,travel:travel};
  $('rng').max=String(travel);
  $('rng').value='0';
  $('rng').disabled=false;
  $('btnFresh').disabled=false;
  $('btn2').disabled=true;
  dragStart=null; dragTrack=[]; dragEnd=null;
  $('c2').hidden=false;
  movePiece();
}

$('btn1').onclick=async()=>{
  const phone=$('phone').value.trim();
  if(!/^1\d{10}$/.test(phone)) return say('请输入 11 位手机号','bad');
  if(busy) return;
  busy=true; $('btn1').disabled=true; say('正在获取滑块…');
  try{ await loadChallenge(); say('左右拖动滑块，小图对准缺口后发短信'); }
  catch(e){ say('失败：'+e.message,'bad'); }
  finally{ busy=false; $('btn1').disabled=false; }
};

$('btnFresh').onclick=async()=>{
  if(busy) return;
  busy=true; say('正在换一张…');
  try{ await loadChallenge(); say('已换新滑块，请重新拖动'); }
  catch(e){ say('失败：'+e.message,'bad'); }
  finally{ busy=false; }
};

$('rng').addEventListener('input',()=>{
  if(dragStart===null){ dragStart=Date.now(); dragTrack=[]; }
  movePiece();
  dragTrack.push((Number($('rng').value)/geo.travel).toFixed(3)+'#0.000#'+Date.now());
  dragEnd=Date.now();
  $('btn2').disabled=false;
});
window.addEventListener('resize',movePiece);

$('btn2').onclick=async()=>{
  if(busy||!geo) return;
  if(dragStart===null||!dragTrack.length) return say('请先拖动滑块','bad');
  busy=true; $('btn2').disabled=true; say('校验滑块并发送短信…');
  try{
    await api('/api/sms',{distance:Number($('rng').value)/geo.travel,
      track:dragTrack.join('%'), start:dragStart, end:dragEnd});
    $('c3').hidden=false; $('sms').focus();
    say('短信已发送，请输入验证码','ok');
  }catch(e){
    say('失败：'+e.message+'（可点「换一张」重拖）','bad');
    $('btn2').disabled=false;
  }finally{ busy=false; $('btn3').disabled=false; }
};

$('btn3').onclick=async()=>{
  const code=$('sms').value.trim();
  if(code.length<4) return say('请输入验证码','bad');
  if(busy) return;
  busy=true; $('btn3').disabled=true; say('提交中…');
  try{
    const j=await api('/api/submit',{code:code});
    dev=j.deviceId;
    $('did').textContent=dev;
    $('c2').hidden=true; $('c3').hidden=true; $('c4').hidden=false;
    say('设备已登记，DeviceId 可直接复制。青龙无需填它。','ok');
  }catch(e){
    say('失败：'+e.message,'bad');
    $('btn3').disabled=false;
  }finally{ busy=false; $('btn3').disabled=false; }
};

$('btnCopy').onclick=async()=>{
  if(!dev) return;
  try{
    if(navigator.clipboard&&window.isSecureContext){ await navigator.clipboard.writeText(dev); }
    else{
      const r=document.createRange(); r.selectNodeContents($('did'));
      const s=window.getSelection(); s.removeAllRanges(); s.addRange(r);
      if(!document.execCommand('copy')) throw new Error('copy');
    }
    say('已复制到剪贴板','ok');
  }catch(e){ say('复制失败，请手动选中复制','bad'); }
};

$('btn4').onclick=async()=>{
  const pwd=$('pwd').value.trim();
  if(!pwd) return say('请输入服务密码','bad');
  if(busy) return;
  busy=true; $('btn4').disabled=true; say('验证中…');
  try{
    const j=await api('/api/verify',{password:pwd});
    if(j.resultCode==='0000') say('验证通过，DeviceId 已生效，可以去跑脚本了','ok');
    else if(j.resultCode==='3006') say('仍是 3006 设备未信任，建议重新授权','bad');
    else say('返回 ['+j.resultCode+'] '+(j.resultDesc||''),'bad');
  }catch(e){ say('失败：'+e.message,'bad'); }
  finally{ busy=false; $('btn4').disabled=false; }
};

$('phone').addEventListener('keydown',e=>{ if(e.key==='Enter') $('btn1').click(); });
$('sms').addEventListener('keydown',e=>{ if(e.key==='Enter') $('btn3').click(); });
$('pwd').addEventListener('keydown',e=>{ if(e.key==='Enter') $('btn4').click(); });
</script></body></html>
'''

# ---------------- 服务 ----------------
AUTH = None
AUTH_LOCK = threading.Lock()

def cache_put(phone, dev):
    """顺手写进同目录 .ct_cache.json（若已存在），方便 main.py 直接复用"""
    if not os.path.exists(CACHE_FILE):
        return False
    try:
        with open(CACHE_FILE, encoding='utf-8') as f:
            cache = json.load(f)
        if not isinstance(cache, dict):
            return False
    except (OSError, ValueError):
        return False
    if not isinstance(cache.get(phone), dict):
        cache[phone] = {}
    cache[phone]['deviceId'] = dev
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=os.path.dirname(CACHE_FILE), delete=False) as f:
            tmp = f.name
            json.dump(cache, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CACHE_FILE)
        return True
    except OSError:
        return False
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)

class H(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype='application/json; charset=utf-8'):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ('/', '/index.html'):
            return self._send(200, PAGE, 'text/html; charset=utf-8')
        if path == '/favicon.ico':
            return self._send(204, '')
        self._send(404, 'not found')

    def do_POST(self):
        # 并发响应页面加载，但串行处理共享的授权流程。
        if not AUTH_LOCK.acquire(blocking=False):
            return self._send(409, json.dumps({'error': '上一个授权请求仍在处理中，请稍后再试'}))
        try:
            self._post()
        finally:
            AUTH_LOCK.release()

    def _post(self):
        global AUTH
        path = urlparse(self.path).path
        n = int(self.headers.get('Content-Length') or 0)
        try:
            data = json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            data = {}
        try:
            if path == '/api/challenge':
                phone = str(data.get('phone') or '').strip()
                if not (len(phone) == 11 and phone.isdigit()):
                    return self._send(400, json.dumps({'error': '手机号格式不对'}))
                AUTH = Auth(phone)
                return self._send(200, json.dumps(AUTH.challenge()))
            if path == '/api/sms':
                if not AUTH:
                    return self._send(400, json.dumps({'error': '请先获取滑块'}))
                AUTH.send_sms(float(data.get('distance') or 0), str(data.get('track') or '[]'),
                              int(data.get('start') or 0), int(data.get('end') or 0))
                return self._send(200, json.dumps({'ok': True}))
            if path == '/api/submit':
                if not AUTH:
                    return self._send(400, json.dumps({'error': '请先获取滑块'}))
                AUTH.submit_sms(str(data.get('code') or '').strip())
                dev = AUTH.uid
                wrote = cache_put(AUTH.phone, dev)
                print('[授权成功] %s -> DeviceId %s%s'
                      % (mask(AUTH.phone), dev, '' if wrote else '（未写缓存）'), flush=True)
                return self._send(200, json.dumps({'deviceId': dev}))
            if path == '/api/verify':
                if not AUTH:
                    return self._send(400, json.dumps({'error': '请先完成短信授权'}))
                rc, desc = AUTH.verify_password(str(data.get('password') or '').strip())
                print('[验证] %s -> %s %s' % (mask(AUTH.phone), rc, desc), flush=True)
                return self._send(200, json.dumps({'resultCode': rc, 'resultDesc': desc},
                                                  ensure_ascii=False))
        except Exception as e:
            return self._send(500, json.dumps({'error': str(e)[:200]}, ensure_ascii=False))
        self._send(404, 'not found')

def main():
    port, host, open_browser = 8765, '127.0.0.1', True
    args = sys.argv[1:]
    for i, a in enumerate(args):
        if a == '--port' and i + 1 < len(args):
            port = int(args[i + 1])
        elif a == '--host' and i + 1 < len(args):
            host = args[i + 1]
        elif a == '--no-browser':
            open_browser = False

    srv = ThreadingHTTPServer((host, port), H)
    url = 'http://127.0.0.1:%d/' % port if host in ('127.0.0.1', '0.0.0.0') else 'http://%s:%d/' % (host, port)
    print('页面地址: %s' % url, flush=True)
    if host == '0.0.0.0':
        try:
            import socket
            ip = socket.gethostbyname(socket.gethostname())
            print('局域网可用: http://%s:%d/' % (ip, port), flush=True)
        except Exception:
            pass
    print('每个号授权一次即可，之后密码登陆长期免验证码。Ctrl+C 退出。', flush=True)

    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print('\n已停止', flush=True)
    finally:
        srv.server_close()

if __name__ == '__main__':
    main()
