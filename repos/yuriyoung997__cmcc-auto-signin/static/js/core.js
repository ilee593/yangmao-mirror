export const store={
  state:null,
  logSeq:0,
  activePage:'workspace',
  lastRunning:false,
  pendingSchedRefresh:false,
};

export const hooks={
  pullLogs:async()=>{},
  pullState:async()=>{},
  kickPoll:()=>{},
  navTo:()=>{},
  renderNavBadges:()=>{},
  refreshSched:async()=>{},
  closeDrawer:()=>{},
};

export function registerHooks(h){Object.assign(hooks,h);}

export const $=id=>document.getElementById(id);
export const V=id=>$(id).value.trim();

export function setHidden(el,hide){
  const node=typeof el==='string'?$(el):el;
  if(node)node.classList.toggle('is-hidden',!!hide);
}

const _TONE_CLS=['tone-ok','tone-warn','tone-bad','tone-inherit'];
export function setTone(el,tone){
  const node=typeof el==='string'?$(el):el;
  if(!node)return;
  node.classList.remove(..._TONE_CLS);
  if(tone)node.classList.add('tone-'+tone);
}

export const TITLES={workspace:'工作台',activities:'活动中心',insights:'收益与日志',settings:'自动化与设置'};
export const PLAT_CN={qwhdhub:'全国签到',BASS:'福建活动'};
// 实测 appToken 寿命 90~135 分钟；超过窗口未验证不能再当现时有效展示。BASS 按天走给足余量。
export const TOKEN_TTL_MIN={qwhdhub:135,BASS:1560};

export function numVal(id,defVal){
  const el=$(id); if(!el)return defVal;
  const rawVal=String(el.value||'').trim();
  if(rawVal==='')return defVal;
  const n=Number(rawVal);
  return Number.isFinite(n)?n:defVal;
}

export function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
const _HTML_BRAND=Symbol('cmcc.html');
export class SafeHtml{
  constructor(s){this[_HTML_BRAND]=String(s==null?'':s);}
  toString(){return this[_HTML_BRAND];}
}
export function raw(s){return s instanceof SafeHtml?s:new SafeHtml(s);}
function _renderHtmlVal(v){
  if(v==null||v===false)return '';
  if(v instanceof SafeHtml)return v[_HTML_BRAND];
  if(Array.isArray(v))return v.map(_renderHtmlVal).join('');
  return esc(v);
}
export function html(strings,...vals){
  let out=strings[0];
  for(let i=0;i<vals.length;i++)out+=_renderHtmlVal(vals[i])+strings[i+1];
  return new SafeHtml(out);
}
export function joinHtml(arr,sep){
  if(!arr||!arr.length)return raw('');
  const s=sep==null?'':_renderHtmlVal(sep);
  return raw(arr.map(_renderHtmlVal).join(s));
}
export function setHtml(el,content){
  const node=typeof el==='string'?$(el):el;
  if(!node)return;
  if(content==null||content===''||content===false){node.textContent='';return;}
  /* eslint-disable-next-line no-restricted-syntax */
  node.innerHTML=_renderHtmlVal(content);
}

// 有界等待的 JSON 请求：连同响应体读取一起限时。AbortController 可用时真正中止请求；
// 不可用时靠计时器竞速，调用方也一定能在 ms 内拿到结果或异常，轮询不会被挂死。
// 非 2xx 不读响应体，返回 {ok:false,status}；网络错误、超时、JSON 解析失败一律 reject。
export function fetchJsonTimeout(url,ms){
  const ctrl=typeof AbortController!=='undefined'?new AbortController():null;
  let timer=null;
  const req=(async()=>{
    const r=await fetch(url,ctrl?{signal:ctrl.signal}:undefined);
    if(!r||!r.ok)return {ok:false,status:(r&&r.status)||0,data:null};
    return {ok:true,status:r.status,data:await r.json()};
  })();
  req.catch(()=>{});  // 超时胜出后请求再失败，别变成未处理的 rejection
  const timeout=new Promise((_,reject)=>{
    timer=setTimeout(()=>{
      if(ctrl)ctrl.abort();
      const e=new Error('请求超时');e.name='TimeoutError';reject(e);
    },ms);
  });
  return Promise.race([req,timeout]).finally(()=>clearTimeout(timer));
}

export function mask(p){return p.length===11?p.slice(0,3)+'****'+p.slice(7):p;}
export function fy(n){const v=Math.round((n||0)*100)/100;return Number.isInteger(v)?String(v):v.toFixed(2);}
export function awFmt(mb){return mb>=1024?(mb/1024).toFixed(2)+'GB':((mb||0)?Math.round(mb)+'MB':'0MB');}
export function ymd(d){const p=n=>String(n).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate());}
export function todayLocal(){return ymd(new Date());}
export function fmtNum(v){return v==null?'—':v;}

export function last7(map){
  const out=[];
  for(let i=6;i>=0;i--){
    const d=new Date();d.setDate(d.getDate()-i);const k=ymd(d);
    out.push(map[k]||{date:k,flow_mb:0,tasks:0,feeds:0});
  }
  return out;
}

export function minsAgo(mdhm){
  const m=/^(\d{1,2})-(\d{1,2}) (\d{1,2}):(\d{2})$/.exec(String(mdhm||''));
  if(!m)return null;
  const now=new Date();
  const d=new Date(now.getFullYear(),+m[1]-1,+m[2],+m[3],+m[4]);
  if(d-now>864e5)d.setFullYear(d.getFullYear()-1);
  return (now-d)/60000;
}

export function sessLeftMin(x){
  if(x&&x.expires_at){
    const t=new Date(String(x.expires_at).replace(' ','T'));
    if(!isNaN(t.getTime()))return Math.round((t.getTime()-Date.now())/60000);
  }
  return x?x.left_min:null;
}

export function tokState(a,s){
  const STATE=store.state||{};
  s=s||a.stats||(STATE.stats||{})[a.stats_key||(a.plat+':'+a.key)]||(STATE.stats||{})[a.key]||{};
  if(a.token_state==='empty')return 'empty';
  const field=a.plat==='qwhdhub'?'token_qwhd':'token_bass';
  const st=s[field]||'unchecked';
  const ages=[s[field+'_at'],s.last_run].map(minsAgo).filter(v=>v!==null);
  const age=ages.length?Math.min(...ages):null;
  if(st==='ok'&&age!==null&&age>(TOKEN_TTL_MIN[a.plat]||TOKEN_TTL_MIN.qwhdhub))return 'stale';
  return st;
}

export function tokenBadge(s){
  if(s==='ok')return html`<span class="badge ok">凭证有效</span>`;
  if(s==='expired')return html`<span class="badge bad">凭证已过期</span>`;
  if(s==='empty')return html`<span class="badge na">凭证未配置</span>`;
  if(s==='stale')return html`<span class="badge warn" title="超过凭证有效期没有新的验证，上次结论不可直接当作当前有效">待复验</span>`;
  return html`<span class="badge na">凭证未校验</span>`;
}

export function signedBadge(date){
  return date===todayLocal()?html`<span class="badge signed">今日已签</span>`:html`<span class="badge na">今日未签</span>`;
}

export function fillSelKV(id,items){
  const s=$(id);if(!s)return;const cur=s.value;
  setHtml(s,items.map(it=>html`<option value="${it.v}">${it.t}</option>`));
  if(items.some(it=>it.v===cur))s.value=cur;
}

export function colorize(l){
  if(/✓|OK |成功|已签/.test(l))return 'ok';
  if(/\[INFO\].*回落\s*appTokenLogin/.test(l))return 'dim';
  if(/✗|!!|ERROR|失败|过期|异常/.test(l))return 'err';
  if(/▶|■|——|警告|⚠/.test(l))return 'hl';
  if(String(l).startsWith('$'))return 'dim';
  return '';
}

export function copyText(txt,okMsg){
  if(!txt){toast('没有可复制的内容，请先运行任务或清空过滤条件',true);return;}
  if(navigator.clipboard&&navigator.clipboard.writeText){
    navigator.clipboard.writeText(txt).then(()=>toast(okMsg||'已复制')).catch(()=>fallbackCopy(txt,okMsg));
  }else fallbackCopy(txt,okMsg);
}

function fallbackCopy(txt,okMsg){
  const ta=document.createElement('textarea');
  ta.value=txt;ta.className='sr-copy';
  document.body.appendChild(ta);ta.select();
  try{document.execCommand('copy');toast(okMsg||'已复制');}catch(_){toast('复制失败，请手动选中复制',true);}
  document.body.removeChild(ta);
}

// ---------------- Toast / 顶部错误栏 ----------------
let toastTimer=null;
export function toast(m,bad){
  const t=$('toast');if(!t)return;
  t.textContent=m;t.classList.toggle('bad',!!bad);t.classList.add('on');
  clearTimeout(toastTimer);toastTimer=setTimeout(()=>t.classList.remove('on'),bad?6000:2600);
  if(toastTimer&&typeof toastTimer.unref==='function')toastTimer.unref();
}

export function showErr(m){
  const b=$('errBox');if(!b)return;
  setHtml(b,html`<button type="button" class="err-x" data-act="clear-err">✕ 关闭</button>${m}`);
  b.classList.add('on');
}
export function clearErr(){const b=$('errBox');if(b){b.classList.remove('on');setHtml(b,'');}}

// ---------------- 弹层模态：背景 inert（Tab 走不出去，鼠标也点不到） ----------------
// aria-modal="true" 只是声明，DOM 上要真的拦住才成立：背景加 inert 后既不可聚焦也不响应点击。
// 确认框（z-index 130）叠在详情弹层（100）之上时，详情弹层本身也要一并 inert。
// 背景区：外壳 + 底部日志 dock。账号详情抽屉（右侧）同样算模态层，打开时背景一并 inert。
const _MODAL_BG=['.shell','#logDrawer'];
function syncInert(){
  const cfmOn=!!($('cfmModal')&&$('cfmModal').classList.contains('on'));
  const modalOn=!!($('modal')&&$('modal').classList.contains('on'));
  const drawerOn=!!($('drawerScrim')&&$('drawerScrim').classList.contains('on'));
  _MODAL_BG.forEach(sel=>{const el=document.querySelector(sel);if(el)el.toggleAttribute('inert',cfmOn||modalOn||drawerOn);});
  const m=$('modal');if(m)m.toggleAttribute('inert',cfmOn);
}

// ---------------- 自定义确认框 & 详情弹层 ----------------
let _cfmRes=null,_cfmPrevFocus=null;
export function closeCfm(ok){
  const m=$('cfmModal');if(!m||!m.classList.contains('on'))return;
  m.classList.remove('on');
  syncInert();
  const res=_cfmRes, prev=_cfmPrevFocus;
  _cfmRes=null;_cfmPrevFocus=null;
  if(prev&&typeof prev.focus==='function'&&document.contains(prev)){try{prev.focus();}catch(_){}}
  if(res)res(!!ok);
}

export function askConfirm(msg,opts){
  opts=opts||{};
  const m=$('cfmModal');if(!m)return Promise.resolve(false);
  if(_cfmRes)closeCfm(false);
  _cfmPrevFocus=document.activeElement;
  $('cfmTitle').textContent=opts.title||'确认操作';
  $('cfmMsg').textContent=msg;
  const okBtn=$('cfmOk'), cancelBtn=$('cfmCancel');
  okBtn.textContent=opts.okText||'确定';
  okBtn.className='btn '+(opts.danger?'danger-pri':'pri');
  m.classList.add('on');
  syncInert();
  try{(opts.danger?cancelBtn:okBtn).focus();}catch(_){}
  return new Promise(resolve=>{
    _cfmRes=resolve;
    okBtn.onclick=()=>closeCfm(true);
    cancelBtn.onclick=()=>closeCfm(false);
  });
}
export function cf(msg,fn,opts){askConfirm(msg,opts||{danger:true}).then(ok=>{if(ok)fn();});}

let _modalPrevFocus=null;
export function openModal(title,content){
  _modalPrevFocus=document.activeElement;
  $('mTitle').textContent=title;setHtml('mBody',content);$('modal').classList.add('on');
  syncInert();
  const x=$('modal').querySelector('.bh .x');if(x)try{x.focus();}catch(_){}
}
export function closeModal(){
  const m=$('modal');if(!m||!m.classList.contains('on'))return;
  m.classList.remove('on');setHtml('mBody','');
  syncInert();
  const prev=_modalPrevFocus;_modalPrevFocus=null;
  if(prev&&typeof prev.focus==='function'&&document.contains(prev)){try{prev.focus();}catch(_){}}
}
export function syncModalInert(){syncInert();}

// ---------------- 外观弹出层：主题切换 + rem 根字号缩放 ----------------
export function closeAppear(){
  const pop=$('appearPop'), btn=$('btnAppear');
  if(pop)pop.classList.remove('on');
  if(btn)btn.setAttribute('aria-expanded','false');
}
export function toggleAppear(ev){
  if(ev)ev.stopPropagation();
  const pop=$('appearPop'), btn=$('btnAppear');
  if(!pop)return;
  const open=!pop.classList.contains('on');
  pop.classList.toggle('on',open);
  if(btn)btn.setAttribute('aria-expanded',open?'true':'false');
}

export function applyTheme(theme){
  document.documentElement.dataset.theme=theme;
  const b=$('btnTheme');
  if(b)b.textContent=theme==='light'?'☾ 切换为深色主题':'☀ 切换为浅色主题';
}
function _storedTheme(){
  try{const t=localStorage.getItem('cmcc_theme');return (t==='light'||t==='dark')?t:'';}catch(_){return '';}
}
function _systemTheme(){
  try{return window.matchMedia&&window.matchMedia('(prefers-color-scheme: light)').matches?'light':'dark';}catch(_){return 'dark';}
}
export function toggleTheme(){
  const cur=document.documentElement.dataset.theme==='light'?'light':'dark';
  const nxt=cur==='light'?'dark':'light';
  try{localStorage.setItem('cmcc_theme',nxt);}catch(_){}
  applyTheme(nxt);
  toast('已切换为'+(nxt==='light'?'浅色主题':'深色主题'));
}

let ZOOM=1;
export function applyZoom(){
  document.documentElement.style.fontSize=(16*ZOOM)+'px';
  document.documentElement.style.setProperty('--ui-scale',String(ZOOM));
  const zv=$('zoomVal');if(zv)zv.textContent=Math.round(ZOOM*100)+'%';
}
export function zoomBy(d){
  ZOOM=Math.min(1.6,Math.max(0.8,Math.round((ZOOM+d)*10)/10));
  try{localStorage.setItem('cmcc_zoom',String(ZOOM));}catch(_){}
  applyZoom();toast('字号 '+Math.round(ZOOM*100)+'%');
}
export function zoomReset(){
  ZOOM=1;
  try{localStorage.setItem('cmcc_zoom','1');}catch(_){}
  applyZoom();toast('字号已重置 100%');
}

let _coreUiBound=false;
export function initCoreUi(){
  // 本地没有明确选择过主题时，首屏跟随系统 prefers-color-scheme；手动切换后由 toggleTheme 持久化
  applyTheme(_storedTheme()||_systemTheme());
  try{ZOOM=Math.min(1.6,Math.max(0.8,Number(localStorage.getItem('cmcc_zoom'))||1));}catch(_){ZOOM=1;}
  applyZoom();
  if(_coreUiBound)return;
  _coreUiBound=true;
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'){
      if($('cfmModal')&&$('cfmModal').classList.contains('on'))closeCfm(false);
      else if($('modal')&&$('modal').classList.contains('on'))closeModal();
      else if($('drawerScrim')&&$('drawerScrim').classList.contains('on'))hooks.closeDrawer();
      else closeAppear();
    }
  });
  document.addEventListener('click',e=>{
    if(e.target&&e.target.id==='modal')closeModal();
    if(e.target&&e.target.id==='cfmModal')closeCfm(false);
    if(e.target&&e.target.id==='drawerScrim')hooks.closeDrawer();
    const pop=$('appearPop');
    if(pop&&pop.classList.contains('on')&&(!e.target||!e.target.closest||!e.target.closest('.popwrap'))){
      closeAppear();
    }
  });
}

// ---------------- 忙态管理 & 统一 API Action ----------------
export const TASK_ACTIONS=new Set([
  'refresh_status','run_all','qwhd_run','bass_run','bass_probe',
  'luck_run','xunbao_run','seckill_run','games_run','voucher_run','xxl_run','xxl_all',
  'sched_query','sched_reg','sched_apply_all','sched_unreg_all','sched_unreg'
]);

export function setBusy(running,label){
  document.querySelectorAll('.content .btn, .topbar .btn, .drawer .btn').forEach(b=>{
    if(b.hasAttribute('data-nobusy'))return;
    b.disabled=!!running;
  });
  const txt=running?('运行中 · '+(label||'')):'空闲';
  const pt=$('taskPillTop'), ptt=$('taskPillTxt');
  if(ptt)ptt.textContent=txt+(running?' ▾':'');
  else if(pt)pt.textContent=txt+(running?' ▾':'');
  if(pt)pt.classList.toggle('run',!!running);
  const ldt=$('ldTitle');
  if(ldt)ldt.textContent=running?('实时日志 · '+(label||'运行中')):'实时日志（最近 10 行）';
  const s=$('btnStop');if(s)s.disabled=!running;
}

export async function act(body,after){
  let r;
  try{
    const resp=await fetch('/api/action',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    r=await resp.json();
  }catch(e){r={ok:false,err:'连不上控制台服务（'+(e&&e.message||e)+'），请确认程序仍在运行后刷新页面'};}
  if(!r.ok){const m=r.err||'操作失败，请稍后重试或到「日志」页查看详情';toast(m,true);showErr(m);}
  else{clearErr();if(r.msg)toast(r.msg);}
  if(after)after(r);
  if(r&&r.ok&&TASK_ACTIONS.has(body&&body.action)){
    await Promise.all([hooks.pullLogs(),hooks.pullState(true)]);
    hooks.kickPoll(true);
  }else{
    await hooks.pullState(true);
  }
  return r;
}
