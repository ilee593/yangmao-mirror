import {
  $, store, registerHooks, TITLES, html, setHtml,
  toast, clearErr, toggleAppear, toggleTheme,
  zoomBy, zoomReset, initCoreUi, setBusy, act, cf, sessLeftMin, fetchJsonTimeout,
} from './js/core.js';
import {
  renderEnv, renderNavBadges, renderTodo, renderWorkspace, renderLedger, renderEff,
  renderWipPanel, v3View, openDrawer, closeDrawer, renderDrawer,
  drawerSmsSend, drawerSmsLogin, drawerEdit, drawerDelete,
  setAcctFilter, setAcctView, setAcctQuery,
  setLedgerScope, setLedgerMode, setLedgerAcct,
} from './js/dash.js';
import {
  renderSelects, updateBassFodder, renderAccounts, openNewAccount, saveNewAccount,
  editAccount, saveAccount, deleteAccount, clearNotify, setActTab, initActTab,
  renderLuck, renderXunbao, renderDaily, renderFlowbank, renderSkWindow, renderSeckillInfo, renderXxl,
  openSmsLogin, smsSend, smsLogin, smsPageSend, smsPageLogin, closeSmsModal,
  clearSmsPageHint, syncSmsPage,
} from './js/activities.js';
import {
  updSched, refreshSched, applyAllSched, unregAllSched, regSched, unregSched,
  openLog, toggleModalErr, copyModalLog, renderPolicy, feedAllToggle, savePolicy,
  renderSettings, saveSettings, mailProvider, saveMail, gotoSettings, afterHar, initHarDrop,
  importHar, importHarPaste, initDirtyForms, hasDirtyForm,
} from './js/ops.js';
import {
  getCap, copyCapBox, runBass, runBassProbe, runLuck, runXunbao, pickStage, initManualBass,
  runGames, runXxl, runXxlAll, xxlQuery, detectLevel, runSeckill, seckillQuery, seckillOnce,
  runAll, voucherRun, refreshStatus,
} from './js/runner.js';
import {
  setLogLevel, renderLogList, scrollLogsBottom, copyLogs, toggleDrawer, clearConsole, pullLogs, initLogs,
} from './js/logs.js';
import { renderVersion, gotoAbout, checkUpdate, skipUpdate, toggleAutoUpdate, initUpdate } from './js/update.js';

// 面包屑拆成「前缀 + 当前页名」两段：手机端由 CSS 隐藏前缀，桌面端保持完整文案
export function setPageTitle(p){
  const pt=$('pageTitle');
  if(!pt)return;
  const pre=document.createElement('span');
  pre.className='crumb-prefix';pre.textContent='签到控制台 / ';
  const cur=document.createElement('span');
  cur.textContent=TITLES[p]||'';
  pt.textContent='';pt.appendChild(pre);pt.appendChild(cur);
}

// ---------------- 页面路由 & 分片按需渲染 ----------------
export function nav(b){
  if(!b)return;
  document.querySelectorAll('nav button').forEach(x=>{x.classList.remove('on');x.removeAttribute('aria-current');});
  b.classList.add('on');
  b.setAttribute('aria-current','page');
  document.querySelectorAll('.page').forEach(p=>p.classList.remove('on'));
  const p=b.dataset.p;
  store.activePage=p;
  $('p-'+p).classList.add('on');
  setPageTitle(p);
  flushPage(p);
  try{history.replaceState(null,'','#'+p);}catch(_){}
}

// 旧 8 页入口 → 新 4 页 + 子 Tab 的兼容映射（hash / banner / 旧按钮都能落到位）
const LEGACY_PAGES={
  dash:['workspace'],
  token:['workspace','accounts'],
  bass:['activities','daily'],
  seckill:['activities','seckill'],
  games:['activities','extra'],
  xxl:['activities','xxl'],
  sched:['settings','sched'],
  logs:['insights','logs'],
  ledger:['insights','ledger'],
  runs:['insights','runs'],
  settings:['settings'],
};
const TAB_BARS={insights:{bar:'insTabs',prefix:'it'},settings:{bar:'setTabs',prefix:'st'}};

export function activateTab(page,tab){
  if(!tab)return;
  if(page==='activities'){setActTab(tab);return;}
  const set=TAB_BARS[page]; if(!set)return;
  const bar=$(set.bar); if(!bar)return;
  let hit=false;
  bar.querySelectorAll('.subtab').forEach(b=>{
    const on=b.dataset[set.prefix]===tab;
    if(on)hit=true;
    b.classList.toggle('on',on);
    b.setAttribute('aria-selected',on?'true':'false');
    b.setAttribute('tabindex',on?'0':'-1');
  });
  if(!hit)return;
  document.querySelectorAll('#p-'+page+' .tab-panel').forEach(p=>{
    p.classList.toggle('on',p.id===set.prefix+'-'+tab);
  });
}

function openAcctPanel(){
  const d=$('acctPanel');
  if(!d)return;
  d.open=true;
  try{d.scrollIntoView({behavior:'auto',block:'start'});}catch(_){}
}

export function navTo(p,sub){
  const map=LEGACY_PAGES[p]||[p];
  const page=map[0], tab=sub||map[1];
  const b=document.querySelector('nav button[data-p="'+page+'"]');
  if(b)nav(b);
  activateTab(page,tab);
  if(p==='token')openAcctPanel();
}

let _builtOnce=false,_sig={},_dirtyPages={};

// 渲染切片表：key → 依赖字段 → 渲染函数。page 为 null 表示与当前页无关，任何时候都刷新；
// 有 page 的切片只在切到该页时才渲染，否则只打脏标记，切回来由 flushPage 补。
const SLICES=[
  {key:'env',page:null,
    deps:S=>[S.env,(S.accounts||[]).length,(S.raw_accounts||[]).length],fn:renderEnv},
  {key:'badges',page:null,
    deps:S=>[S.v3,S.raw_accounts,S.daily,S.luck,S.xunbao,S.xxl,S.seckill_sessions,S.sched,S.sched_read_ok,S.task],fn:renderNavBadges},
  {key:'selects',page:null,
    deps:S=>(S.raw_accounts||[]).map(a=>[a.key,a.file,a.plat,a.phone]),fn:renderSelects},
  // 工作台（含右侧抽屉）任何时候都刷新：抽屉可能开着，状态一变就要重画
  {key:'workspace',page:null,
    deps:S=>[S.v3,S.raw_accounts,S.stats,S.awards,S.eff,S.sched,S.sched_cn],fn:renderWorkspace},
  {key:'todo',page:'workspace',
    deps:S=>[S.raw_accounts,S.seckill_sessions,S.daily,S.accounts,S.sched,S.sched_cn],fn:renderTodo},
  {key:'accounts',page:'workspace',deps:S=>[S.raw_accounts,S.stats],fn:renderAccounts},
  {key:'activities',page:'activities',
    deps:S=>[S.luck,S.daily,S.flowbank,S.xunbao,S.xxl,S.stats,S.policy&&S.policy.xxl,
             S.seckill_sessions,S.policy&&S.policy.seckill],
    fn:()=>{updateBassFodder();renderFlowbank();renderDaily();renderLuck();renderXunbao();renderXxl();renderPolicy();renderSeckillInfo();}},
  {key:'ledger',page:'insights',deps:S=>[S.v3,S.awards],fn:renderLedger},
  {key:'runs',page:'insights',deps:S=>S.eff,fn:renderEff},
  {key:'settings',page:'settings',
    deps:S=>[S.policy,S.settings,S.mail,S.sched,S.sched_read_ok],fn:()=>{renderPolicy();renderSettings();updSched();}},
  {key:'wip',page:'settings',deps:S=>S.wip_features,fn:renderWipPanel},
];

function sigOf(s,STATE){
  const val=s.deps(STATE);
  return JSON.stringify(val===undefined?null:val);
}

export function render(){
  const STATE=store.state;
  if(!STATE)return;
  _dirtyPages={};
  SLICES.forEach(s=>{s.fn();_sig[s.key]=sigOf(s,STATE);});
  _builtOnce=true;
}

export function flushPage(p){
  const STATE=store.state;
  if(!STATE||!_dirtyPages[p])return;
  delete _dirtyPages[p];
  SLICES.forEach(s=>{
    if(s.page!==p)return;
    const sig=sigOf(s,STATE);
    if(_sig[s.key]===sig)return;
    _sig[s.key]=sig;s.fn();
  });
}

export function renderSmart(){
  const STATE=store.state;
  if(!STATE)return;
  if(!_builtOnce){render();return;}
  SLICES.forEach(s=>{
    // 非当前页且已标脏的切片不必再算签名：切回来时 flushPage 会按最新状态比对
    if(s.page&&s.page!==store.activePage&&_dirtyPages[s.page])return;
    const sig=sigOf(s,STATE);
    if(_sig[s.key]===sig)return;
    if(!s.page||store.activePage===s.page){_sig[s.key]=sig;s.fn();}
    else{_dirtyPages[s.page]=true;}
  });
}

// ---------------- 统一轮询调度 + 自愈 ----------------
let _stateFail=0,_stateSig='',_pollTimer=null,_stateInFlight=false,_pollGen=0;
const FAIL_RELOAD_KEY='cmcc_fail_reloaded';
const STATE_TIMEOUT_MS=10000;

function schedulePoll(ms){_pollGen++;clearTimeout(_pollTimer);_pollTimer=setTimeout(tick,ms);}
export function kickPoll(fast){schedulePoll(fast?160:1200);}

// 失败自愈：非 2xx、返回体缺 task、超时与网络异常都走这里，保留上次有效状态。
function stateFailed(reason){
  _stateFail++;
  _stateSig='';
  setHtml('envBox',html`<div class="envbar">连不上控制台服务（${reason}），请确认程序仍在运行后刷新页面。</div>`);
  let reloaded=false;
  try{reloaded=sessionStorage.getItem(FAIL_RELOAD_KEY)==='1';}catch(_){}
  if(_stateFail>=5&&!reloaded){
    try{sessionStorage.setItem(FAIL_RELOAD_KEY,'1');}catch(_){}
    location.reload();
  }
}

function authFailed(status){
  _stateSig='';
  setHtml('envBox',html`<div class="envbar">控制台拒绝访问（HTTP ${status}），请检查访问地址或令牌后手动刷新页面。</div>`);
}

export async function pullState(){
  if(_stateInFlight)return;
  _stateInFlight=true;
  let rawData;
  try{
    let res;
    try{res=await fetchJsonTimeout('/api/state',STATE_TIMEOUT_MS);}
    catch(e){stateFailed((e&&e.message)||String(e));return;}
    // 401/403 是访问被拒（Host/Origin/令牌不对），刷新页面也好不了：
    // 单独提示、不计入自愈次数，避免 sessionStorage 不可用时反复自动刷新。
    if(res.status===401||res.status===403){authFailed(res.status);return;}
    // 非 2xx 的响应体也可能是合法 JSON，不校验会把它当状态写进 store，
    // 随后 rawData.task.running 直接抛 TypeError。
    if(!res.ok){stateFailed('HTTP '+res.status);return;}
    rawData=res.data;
    if(!rawData||typeof rawData!=='object'||!rawData.task||typeof rawData.task!=='object'){
      stateFailed('返回数据异常');
      return;
    }
    _stateFail=0;
    try{sessionStorage.removeItem(FAIL_RELOAD_KEY);}catch(_){}
    const sig=JSON.stringify(rawData);
    store.state=rawData;
    renderVersion();
    if(sig===_stateSig){
      setBusy(rawData.task.running,rawData.task.label);
      return;
    }
    _stateSig=sig;
    renderSmart();
    setBusy(rawData.task.running,rawData.task.label);
  }finally{_stateInFlight=false;}
}

async function tick(){
  const gen=_pollGen;
  try{
    await Promise.all([pullState(), pullLogs()]);
  }catch(_){
    // 渲染或解析抛错都不能让轮询停摆：下面照常安排下一轮
  }
  // 等待期间已有更新的调度（切回可见时的 kickPoll、操作后的刷新），旧一轮不再覆盖它
  if(gen!==_pollGen)return;
  // 可见性在请求返回后再读：隐藏时发出的一轮，不能拿过期的「隐藏」去停掉轮询
  const hidden=document.visibilityState==='hidden';
  const STATE=store.state, cap=getCap();
  const running=!!((STATE&&STATE.task&&STATE.task.running)||store.lastRunning||(cap&&cap.armed));
  if(hidden&&!running){clearTimeout(_pollTimer);return;}  // 页面隐藏且无任务：停止轮询，切回可见时 kickPoll 恢复
  schedulePoll(hidden?60000:(running?1000:15000));
}

// ---------------- 集中式事件委托 ----------------
const CLICK_ACTIONS={
  'nav':(el)=>nav(el),
  'nav-to':(el,ev)=>{if(ev&&el.tagName==='A')ev.preventDefault();navTo(el.dataset.p,el.dataset.sub);},
  'nav-new-account':()=>openNewAccount(),
  'goto-about':()=>gotoAbout(),
  'goto-settings':()=>gotoSettings(),
  'toggle-drawer':(el)=>toggleDrawer(el.dataset.force==='0'?false:undefined),
  'nav-drawer-logs':()=>{navTo('insights','logs');toggleDrawer(false);},
  'toggle-appear':(_el,ev)=>toggleAppear(ev),
  'toggle-theme':()=>toggleTheme(),
  'zoom':(el)=>zoomBy(Number(el.dataset.delta)),
  'zoom-reset':()=>zoomReset(),
  'refresh-status':()=>refreshStatus(),
  'stop-task':()=>act({action:'stop'}),
  'clear-err':()=>clearErr(),
  'close-modal':()=>closeSmsModal(),
  'open-sms-login':(el)=>openSmsLogin(el.dataset.file||el.dataset.key||''),
  'sms-send':(el)=>smsSend(el.dataset.file),
  'sms-login':(el)=>smsLogin(el.dataset.file),
  'sms-page-send':()=>smsPageSend(),
  'sms-page-login':()=>smsPageLogin(),
  'run-all':(el)=>runAll(el.dataset.platform),
  'voucher-run':(el)=>voucherRun(el.dataset.key||undefined),
  'bass-claim':(el)=>act({action:'bass_run',key:el.dataset.key,claim:1}),
  // 工作台：筛选 / 视图 / 卡片与抽屉
  'acct-filter':(el)=>setAcctFilter(el.dataset.flt),
  'acct-view':(el)=>setAcctView(el.dataset.view),
  'open-dr':(el)=>openDrawer(el.dataset.id,el.dataset.sms==='1'),
  'close-drawer':()=>closeDrawer(),
  'dr-sms-send':(el)=>drawerSmsSend(el.dataset.file),
  'dr-sms-login':(el)=>drawerSmsLogin(el.dataset.file),
  'dr-run':(el)=>{
    const kind=el.dataset.kind, key=el.dataset.key;
    if(!key){toast('这个号码没有对应的配置，无法执行',true);return;}
    if(kind==='qwhd')return act({action:'qwhd_run',key});
    if(kind==='bass')return act({action:'bass_run',key});
    if(kind==='voucher')return voucherRun(key);
    return undefined;
  },
  'dr-edit':(el)=>drawerEdit(el.dataset.file),
  'dr-del':(el)=>drawerDelete(el.dataset.file),
  'dr-har':()=>{closeDrawer();navTo('settings','har');},
  'dr-ledger':(el)=>{
    const a=v3View().accounts.find(x=>String(x.id)===String(el.dataset.id));
    closeDrawer();
    navTo('insights','ledger');
    setLedgerAcct(a?a.phone:'');
  },
  // 子 Tab
  'act-tab':(el)=>setActTab(el.dataset.at),
  'ins-tab':(el)=>activateTab('insights',el.dataset.it),
  'set-tab':(el)=>activateTab('settings',el.dataset.st),
  // 台账
  'ledger-scope':(el)=>setLedgerScope(el.dataset.scope),
  'ledger-mode':(el)=>setLedgerMode(el.dataset.mode),
  'ledger-acct':(el)=>setLedgerAcct(el.dataset.phone),
  // 账号管理
  'open-new-account':()=>openNewAccount(),
  'save-new-account':()=>saveNewAccount(),
  'edit-account':(el)=>editAccount(el.dataset.file),
  'save-account':(el)=>saveAccount(el.dataset.file),
  'delete-account':(el)=>deleteAccount(el.dataset.file),
  'clear-notify':(el)=>clearNotify(el.dataset.file),
  'import-har':()=>importHar(),
  'import-har-paste':()=>importHarPaste(),
  'har-scan':(el)=>act({action:'har_import',...(el.dataset.latest?{latest:1}:{})},afterHar),
  // 活动
  'run-luck':(el)=>runLuck(el.dataset.mode),
  'run-bass':()=>runBass(),
  'run-bass-probe':()=>runBassProbe(),
  'run-xunbao':(el)=>runXunbao(el.dataset.mode),
  'run-xxl':()=>runXxl(),
  'run-xxl-all':()=>runXxlAll(),
  'xxl-query':()=>xxlQuery(),
  'detect-level':()=>detectLevel(),
  'run-seckill':()=>runSeckill(),
  'seckill-query':()=>seckillQuery(),
  'seckill-once':()=>seckillOnce(),
  'run-games':(el)=>runGames(el.dataset.mode),
  // 定时任务 / 设置
  'apply-all-sched':()=>applyAllSched(),
  'unreg-all-sched':()=>cf('注销全部计划任务？注销后电脑不再自动签到。',unregAllSched),
  'refresh-sched':()=>refreshSched(),
  'reg-sched':(el)=>regSched(el.dataset.kind),
  'unreg-sched':(el)=>cf(`注销「${el.dataset.cn}」？注销后它不再自动运行。`,()=>unregSched(el.dataset.name)),
  'open-log':(el)=>openLog(el.dataset.kind),
  'toggle-modal-err':()=>toggleModalErr(),
  'copy-modal-log':()=>copyModalLog(),
  'save-settings':()=>saveSettings(),
  'save-mail':()=>saveMail(),
  'save-policy':()=>savePolicy(),
  'act-simple':(el)=>act({action:el.dataset.action}),
  'check-update':()=>checkUpdate(true),
  'skip-update':()=>skipUpdate(),
  'copy-logs':()=>copyLogs(),
  'clear-console':()=>clearConsole(),
  'log-level':(el)=>setLogLevel(el.dataset.lvl,el),
  'scroll-logs-bottom':()=>scrollLogsBottom(),
  'copy-cap-box':(el)=>copyCapBox(el),
};

const CHANGE_ACTIONS={
  'ledger-filter':()=>renderLedger(),
  'bass-fodder':()=>updateBassFodder(),
  'sms-target':()=>{clearSmsPageHint();syncSmsPage();},
  'feed-all':(el)=>feedAllToggle(el.dataset.prefix),
  'pick-stage':(el)=>pickStage(el.dataset.which),
  'mail-provider':()=>mailProvider(),
  'auto-update':(el)=>toggleAutoUpdate(el.checked),
};

const INPUT_ACTIONS={
  'acct-search':(el)=>setAcctQuery(el.value),
  'log-filter':()=>renderLogList(),
  'sms-code':()=>{clearSmsPageHint();syncSmsPage();},
  'sched-dirty':(el)=>{el.dataset.dirty='1';},
};

let _eventsBound=false;
export function bindEvents(){
  if(_eventsBound)return;
  _eventsBound=true;
  document.addEventListener('click',e=>{
    const el=e.target&&e.target.closest?e.target.closest('[data-act]'):null;
    if(!el||el.disabled)return;
    const fn=CLICK_ACTIONS[el.dataset.act];
    if(fn)fn(el,e);
  });
  document.addEventListener('change',e=>{
    const el=e.target&&e.target.closest?e.target.closest('[data-change]'):null;
    if(!el)return;
    const fn=CHANGE_ACTIONS[el.dataset.change];
    if(fn)fn(el,e);
  });
  document.addEventListener('input',e=>{
    const el=e.target&&e.target.closest?e.target.closest('[data-input]'):null;
    if(!el)return;
    const fn=INPUT_ACTIONS[el.dataset.input];
    if(fn)fn(el,e);
  });
  // 「/」聚焦工作台搜索（不在输入框里、且没有弹层/抽屉开着时才生效）
  document.addEventListener('keydown',e=>{
    if(e.key!=='/'||e.ctrlKey||e.metaKey||e.altKey)return;
    const tag=(e.target&&e.target.tagName)||'';
    if(tag==='INPUT'||tag==='TEXTAREA'||tag==='SELECT')return;
    const blocked=['modal','cfmModal','drawerScrim'].some(id=>{const n=$(id);return n&&n.classList.contains('on');});
    if(blocked)return;
    e.preventDefault();
    navTo('workspace');
    const s=$('acctSearch');
    if(s)try{s.focus();}catch(_){}
  });
}

let _lastActivity=Date.now(), _timersBound=false;
export function boot(opts={}){
  registerHooks({pullLogs,pullState,kickPoll:opts.autoPoll===false?()=>{}:kickPoll,navTo,renderNavBadges,refreshSched,closeDrawer});
  initCoreUi();
  initActTab();
  initDirtyForms();
  initHarDrop();
  initManualBass();
  initLogs();
  bindEvents();

  const h=(typeof location!=='undefined'&&location.hash)?location.hash.slice(1):'';
  if(h)navTo(h);
  else setPageTitle(store.activePage||'workspace');   // 无 hash 直达时也要拆好面包屑（手机端隐藏前缀）

  if(typeof window!=='undefined'){
    window.__cmcc={
      get state(){return store.state;},
      set state(v){store.state=v;},
      render,renderSmart,setBusy,act,navTo,pullState,pullLogs,openDrawer,closeDrawer,renderDrawer,
    };
  }

  if(opts.autoPoll!==false&&!_timersBound){
    _timersBound=true;
    ['click','keydown','mousemove','wheel'].forEach(ev=>
      document.addEventListener(ev,()=>{_lastActivity=Date.now();},{passive:true}));
    document.addEventListener('visibilitychange',()=>{
      if(document.visibilityState==='visible')kickPoll(true);
    });
    tick();
    initUpdate({autoCheck:true});
    setInterval(()=>{
      if(!store.state)return;
      document.querySelectorAll('.sk-left[data-exp-at]').forEach(el=>{
        const l=sessLeftMin({expires_at:el.dataset.expAt});
        if(l==null)return;
        if(l<=0){el.textContent='已过期';el.classList.remove('tone-warn','tone-ok');el.classList.add('tone-bad');}
        else if(l<60){el.textContent='剩 '+l+' 分钟';el.classList.remove('tone-bad','tone-ok');el.classList.add('tone-warn');}
        else{el.textContent='剩 '+Math.round(l/60)+' 小时';el.classList.remove('tone-bad','tone-warn');el.classList.add('tone-ok');}
      });
      renderSkWindow();
    },30000);
    setInterval(()=>{
      const STATE=store.state;
      if(STATE&&STATE.task&&STATE.task.running)return;
      if(Date.now()-_lastActivity<60000)return;
      if(hasDirtyForm())return;
      location.reload();
    },6*60*60*1000);
    window.addEventListener('error',e=>{
      try{toast('页面脚本出错（'+(e.message||'未知')+'），请刷新页面重试；若反复出现请重启程序',true);}catch(_){}
    });
  }else if(opts.autoPoll===false){
    initUpdate({autoCheck:false});
  }
}

// 秒杀会话剩余时间在 activities.js 里渲染，这里只负责定时刷新（见上方 setInterval）

if(!globalThis.__CMCC_NO_AUTO_BOOT__)boot();
