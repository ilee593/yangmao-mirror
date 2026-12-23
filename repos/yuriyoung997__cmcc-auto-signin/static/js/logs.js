import {
  $, store, hooks, html, setHtml, setHidden, colorize, copyText, setBusy, fetchJsonTimeout,
} from './core.js';
import { getCap, capPush, capEnd } from './runner.js';

// ---------------- 日志过滤 / 复制 / 迷你抽屉 ----------------
const getCons=()=>$('console');
let LOG_ITEMS=[], _logLevel='all', _drawerOpen=false;

export function makeLogNode(l){
  const d=document.createElement('div');
  setHtml(d,html`<span class="t">${l.t}</span><span></span>`);
  d.lastChild.textContent=l.line;
  if(l.cls)d.lastChild.className=l.cls;
  return d;
}
export function matchLogItem(it){return _match(it,_filterKw());}
function _filterKw(){
  const el=$('logFilter');
  return el?el.value.trim().toLowerCase():'';
}
// 批量过滤时把关键字取一次即可：逐行读 DOM 取 value 会在 1500 行日志上放大成 1500 次读取
function _match(it,kw){
  if(_logLevel==='err'&&it.cls!=='err')return false;
  if(_logLevel==='ok'&&it.cls!=='ok')return false;
  if(kw&&!(it.line.toLowerCase().includes(kw)||it.t.toLowerCase().includes(kw)))return false;
  return true;
}
function _updateLogCount(shownLen){
  const el=$('logCount'), cons=getCons();if(!el)return;
  if(!LOG_ITEMS.length){el.textContent='';return;}
  const n=(shownLen==null)?(cons?cons.children.length:0):shownLen;
  el.textContent=n===LOG_ITEMS.length?`共 ${LOG_ITEMS.length} 行`:`筛选 ${n} / ${LOG_ITEMS.length} 行`;
}
export function setLogLevel(lvl,btn){
  _logLevel=lvl;
  document.querySelectorAll('#it-logs .flt').forEach(b=>b.classList.toggle('on',b===btn));
  renderLogList();
}
export function renderLogList(){
  const cons=getCons();
  if(!cons)return;
  const matched=LOG_ITEMS.filter(it=>_match(it,_filterKw()));
  const shown=matched.slice(-1200);
  const frag=document.createDocumentFragment();
  shown.forEach(it=>frag.appendChild(makeLogNode(it)));
  setHtml(cons,'');cons.appendChild(frag);
  cons.scrollTop=cons.scrollHeight;
  updateLogJump();
  _updateLogCount(matched.length);
  setHidden('consoleEmpty',LOG_ITEMS.length>0);
}
export function updateLogJump(){
  const btn=$('logJump'), cons=getCons();if(!btn||!cons)return;
  const away=cons.scrollHeight-cons.scrollTop-cons.clientHeight>=50;
  btn.classList.toggle('on',away&&cons.children.length>0);
}
export function scrollLogsBottom(){const cons=getCons();if(cons){cons.scrollTop=cons.scrollHeight;updateLogJump();}}
export function copyLogs(){
  const kw=_filterKw();
  const txt=LOG_ITEMS.filter(it=>_match(it,kw)).map(it=>`${it.t} ${it.line}`).join('\n');
  copyText(txt,'已复制控制台日志');
}
export function renderDrawer(){
  const dr=$('logDrawer'), bd=$('ldBody');
  if(!dr||!bd||!_drawerOpen)return;
  const recent=LOG_ITEMS.slice(-10);
  if(!recent.length){setHtml(bd,html`<div>（暂无输出）</div>`);return;}
  const frag=document.createDocumentFragment();
  recent.forEach(it=>frag.appendChild(makeLogNode(it)));
  setHtml(bd,'');bd.appendChild(frag);
  bd.scrollTop=bd.scrollHeight;
}
export function toggleDrawer(force){
  const dr=$('logDrawer');if(!dr)return;
  _drawerOpen=(force===undefined)?!_drawerOpen:!!force;
  dr.classList.toggle('on',_drawerOpen);
  // 顶栏运行胶囊同步展开态，屏幕阅读器能知道它控制的是日志抽屉
  const pill=$('taskPillTop');
  if(pill){
    pill.setAttribute('aria-expanded',_drawerOpen?'true':'false');
    if(!pill.hasAttribute('aria-controls'))pill.setAttribute('aria-controls','logDrawer');
  }
  if(_drawerOpen)renderDrawer();
}
export function clearConsole(){
  const cons=getCons();
  LOG_ITEMS=[];
  if(cons)setHtml(cons,'');
  setHidden('consoleEmpty',false);
  _updateLogCount(0);
  updateLogJump();
  renderDrawer();
}

let _logsInFlight=false;
const LOGS_TIMEOUT_MS=10000;
export async function pullLogs(){
  if(_logsInFlight)return;
  _logsInFlight=true;
  const cons=getCons();
  try{
    let r;
    try{
      const res=await fetchJsonTimeout('/api/logs?since='+store.logSeq,LOGS_TIMEOUT_MS);
      if(!res.ok)return;
      r=res.data;
    }catch(_){return;}
    if(!r||typeof r!=='object')return;
    if(Array.isArray(r.lines)&&r.lines.length){
      const atBottom=cons?(cons.scrollHeight-cons.scrollTop-cons.clientHeight<45):true;
      const kw=_filterKw();
      const hasFilter=_logLevel!=='all'||!!kw;
      // 先攒进 fragment 再一次性插入：一批几十行时只触发一次重排
      const frag=document.createDocumentFragment();
      let appended=0;
      r.lines.forEach(l=>{
        store.logSeq=l.seq;capPush(l.line);
        const it={t:l.t,line:l.line,cls:colorize(l.line)};
        LOG_ITEMS.push(it);
        if(!hasFilter&&cons&&_match(it,kw)){frag.appendChild(makeLogNode(it));appended++;}
      });
      if(appended&&cons)cons.appendChild(frag);
      if(LOG_ITEMS.length>1500)LOG_ITEMS=LOG_ITEMS.slice(-1500);
      if(hasFilter)renderLogList();
      else if(cons){
        while(cons.children.length>1200)cons.removeChild(cons.firstChild);
        if(atBottom)cons.scrollTop=cons.scrollHeight;
        updateLogJump();
        _updateLogCount(LOG_ITEMS.length);
      }
      setHidden('consoleEmpty',true);
      if(_drawerOpen)renderDrawer();
    }
    const wasRunning=store.lastRunning; store.lastRunning=!!r.running;
    const cap=getCap();
    if(cap&&(r.running||(r.lines&&r.lines.length)))cap.seenActivity=true;
    setBusy(r.running,r.label);
    hooks.renderNavBadges();
    if(!r.running){
      const curCap=getCap();
      if(curCap&&curCap.armed&&(curCap.seenActivity||Date.now()-curCap.startedAt>1500)){
        capEnd();
      }
      if(wasRunning){
        hooks.pullState(true);
        if(store.pendingSchedRefresh){store.pendingSchedRefresh=false;hooks.refreshSched(true);}
      }
    }
  }finally{_logsInFlight=false;}
}

export function initLogs(){
  const cons=getCons();
  if(cons&&!cons.dataset.scrollBound){
    cons.dataset.scrollBound='1';
    cons.addEventListener('scroll',updateLogJump,{passive:true});
  }
}
