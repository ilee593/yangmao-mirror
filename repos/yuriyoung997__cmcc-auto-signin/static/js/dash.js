import {
  $, store, PLAT_CN, html, joinHtml, setHtml,
  mask, todayLocal, ymd, minsAgo, sessLeftMin,
  tokState, TOKEN_TTL_MIN, toast, hooks, syncModalInert,
} from './core.js';
import {
  deviceMetaOf, editAccount, deleteAccount,
  smsSendTo, smsLoginTo, smsCountdownLeft, smsCodeOk,
} from './activities.js';

// ======================================================================
// v3.3 控制台：工作台（4 格 KPI / 号码卡 / 抽屉）与收益页（台账）
// 数据口径全部来自 /api/state 的 v3 字段；后端没给 v3 时按 awards.recent 现算兜底。
// ======================================================================

// ---------------- 开发中（WIP）功能清单 ----------------
// 兜底口径：后端 state.wip_features（[{id,name,scripts,platforms,enabled}]）已接入，
// 有后端数据就以后端为准；WIP_IDS / WIP_NAMES 只在后端没给（例如旧版本）时兜底。
// id 与后端 state.wip_features 的取值保持一致。
export const WIP_IDS=['coclucky','cut','fjclock','coc','qqt','satisfaction'];
const WIP_NAMES={
  coclucky:'幸运三日签',
  cut:'福建砍价',
  fjclock:'天天打卡',
  coc:'周三充值日 7 日打卡（COC）',
  qqt:'全球通',
  satisfaction:'满意度',
};
const WIP_NOTE='脚本已写但接口还没跑通，现在不能执行、不能注册定时任务、不能一键配置；跑通后会在这里直接放开。';

// 统一出口：优先用后端给的 wip_features，没有才回落到上面的常量。
export function wipList(){
  const norm=x=>{
    if(typeof x==='string'){const id=x.trim();return id?{id,name:WIP_NAMES[id]||id,enabled:false}:null;}
    if(!x||typeof x!=='object')return null;
    const id=String(x.id||'').trim();
    if(!id)return null;
    return {id,name:String(x.name||'').trim()||WIP_NAMES[id]||id,enabled:x.enabled===true};
  };
  const raw=(store.state||{}).wip_features;
  const fromBackend=Array.isArray(raw)?raw.map(norm).filter(Boolean):[];
  if(fromBackend.length)return fromBackend.filter(f=>!f.enabled);
  return WIP_IDS.map(norm).filter(Boolean);
}
export function isWip(id){
  return wipList().some(x=>x.id===id);
}
export function wipBadge(id){
  return isWip(id)?html`<span class="badge wip" title="${WIP_NOTE}">开发中</span>`:'';
}

// 标了 data-wip 的按钮：开发中就锁死（挂 data-nobusy 让忙态逻辑别把它重新放开），
// 后端把该功能移出 wip_features 后自动恢复成普通可点按钮。
function applyWipLocks(){
  document.querySelectorAll('[data-wip]').forEach(el=>{
    if(isWip(el.dataset.wip)){el.setAttribute('data-nobusy','');el.disabled=true;}
    else{el.removeAttribute('data-nobusy');el.disabled=false;}
  });
  document.querySelectorAll('[data-wip-tag]').forEach(el=>{
    setHtml(el,wipBadge(el.dataset.wipTag));
  });
}

export function renderWipPanel(){
  applyWipLocks();
  const box=$('wipBox'); if(!box)return;
  const list=wipList();
  setHtml(box,list.length
    ? html`<div class="tablewrap" tabindex="0" role="region" aria-label="开发中的功能"><table class="fbtab"><caption class="sr-only">开发中的功能：名称、状态与当前不可用的操作</caption><thead><tr><th scope="col">功能</th><th scope="col" class="col-state">状态</th><th scope="col" class="col-ops">当前不可用的操作</th></tr></thead><tbody>${
        list.map(f=>html`<tr><td>${f.name}</td><td><span class="badge wip">开发中</span></td>
          <td class="col-ops"><button type="button" class="btn sm" data-nobusy disabled title="${WIP_NOTE}">运行</button>
            <button type="button" class="btn sm" data-nobusy disabled title="${WIP_NOTE}">注册定时</button>
            <button type="button" class="btn sm" data-nobusy disabled title="${WIP_NOTE}">一键配置</button></td></tr>`)
      }</tbody></table></div>
      <div class="muted mt-8">${WIP_NOTE}</div>`
    : html`<div class="empty">没有开发中的功能。</div>`);
}

// ---------------- 环境栏 & 导航角标 ----------------
export function renderEnv(){
  const STATE=store.state||{};
  const env=STATE.env||{};
  setHtml('envBox',env.ok===false
    ? html`<div class="envbar"><b>任务暂时跑不了</b>\n${env.msg}</div>` : '');
  $('hsub').textContent=`${(STATE.accounts||[]).length} 个号码 · ${(STATE.raw_accounts||[]).length} 份配置`;
  // 手机端侧栏底部整块被隐藏，版本号与更新入口改由外观弹层里的这一枚承担
  const pop=$('verBadgePop');
  if(pop)pop.textContent=STATE.version?('v'+STATE.version):'查看版本与更新';
}

function setNavBadge(p,cls,tip){
  const el=$('nb-'+p);if(!el)return;
  el.className='nav-badge'+(cls?' '+cls:'');
  if(tip)el.title=tip; else el.removeAttribute('title');
  // 角标原本只有一个色点，屏幕阅读器读不出状态，补一段视觉隐藏文案
  setHtml(el,tip?html`<span class="sr-only">${tip}</span>`:'');
}

function setTabDot(el,on,txt){
  if(!el)return;
  el.classList.toggle('on',!!on);
  setHtml(el,on?html`<span class="sr-only">${txt}</span>`:'');
}

export function renderNavBadges(){
  const STATE=store.state;
  if(!STATE)return;
  const models=v3View().accounts.map(acctModel);
  const bad=models.filter(m=>m.isBad).length;
  setNavBadge('workspace',bad?'bad':'',bad?`${bad} 个号码需要处理（凭证过期 / 未配置 / 待复验）`:'');

  const hasFr=Object.values(STATE.daily||{}).some(v=>v&&v.feed_reward);
  const hasDailyOpen=Object.values(STATE.daily||{}).some(v=>v&&v.sign&&v.sign.open&&!v.sign.today);
  const hasLuck=Object.values(STATE.luck||{}).some(v=>v&&typeof v.surplus==='number'&&v.surplus>0);
  const hasXbChest=Object.values(STATE.xunbao||{}).some(v=>v&&v.treasure_claim_required);
  const hasXxlReady=Object.values(STATE.xxl||{}).some(v=>v&&!v.reached_limit&&typeof v.stamina==='number'&&v.stamina>0);
  const actTips=[];
  if(hasFr)actTips.push('有投喂累计奖励待领');
  if(hasXbChest)actTips.push('有寻宝宝箱待开');
  if(hasXxlReady)actTips.push('消消乐有体力可跑');
  const ss=STATE.seckill_sessions||[];
  const hasDeadSess=ss.some(x=>{const l=sessLeftMin(x);return l!=null&&l<=0;});
  if(hasDeadSess)actTips.push('秒杀活动会话已过期，重新执行全国签到即可重建');
  setNavBadge('activities',actTips.length?'warn':'',actTips.join(' · '));

  setTabDot($('at-dot-daily'),hasFr||hasDailyOpen,hasFr?'有投喂累计奖励待领':'今日签到还没做');
  setTabDot($('at-dot-luck'),hasLuck,'大转盘有免费次数可抽');
  setTabDot($('at-dot-xunbao'),hasXbChest,'有寻宝宝箱待开');
  setTabDot($('at-dot-xxl'),hasXxlReady,'消消乐有体力可跑');

  const running=!!((STATE.task&&STATE.task.running)||store.lastRunning);
  setNavBadge('insights',running?'run':'',running?'正在输出实时日志':'');

  const sch=STATE.sched||[];
  const hasFail=sch.some(x=>x.code!=null&&x.code!==0&&x.code!==267011&&x.code!==267009&&x.code!==267014&&x.code!==267010);
  const noSched=(STATE.sched_read_ok===true&&sch.length===0);
  setNavBadge('settings',hasFail?'bad':(noSched?'warn':''),hasFail?'有计划任务上次执行失败，请点「看日志」排查':(noSched?'尚未配置计划任务，请到「定时任务」一键配置':''));
}

// ======================================================================
// v3 数据归一：优先 state.v3，缺失时按 awards.recent 现算（同一套口径）
// ======================================================================
const EMPTY_METRICS={
  flow_mb:0,month_pkg_mb:0,pack_mb:0,day_mb:0,
  fee_count:0,fee_yuan:0,fee_big_count:0,fee_big_yuan:0,fee_small_count:0,fee_small_yuan:0,
};
const FLOW_KEY={month:'month_pkg_mb',pack:'pack_mb',day:'day_mb'};

function metricsOf(m){
  const o={...EMPTY_METRICS};
  if(m&&typeof m==='object'){
    Object.keys(EMPTY_METRICS).forEach(k=>{const v=Number(m[k]);if(Number.isFinite(v))o[k]=v;});
  }
  return o;
}

function bucketOfName(name){
  const n=String(name||'');
  if(n.includes('月包'))return 'month';
  if(n.includes('日包'))return 'day';
  return 'pack';
}

// 一条到手记录：v3 记录与旧 awards.recent 记录都归一到同一个形状
function normRecord(r){
  if(!r||typeof r!=='object')return null;
  const kind=r.kind==='fee'?'fee':'flow';
  const name=String(r.name||'');
  const phone=String((r.phone!=null&&r.phone!=='')?r.phone:(r.account||''));
  const mb=kind==='flow'?(Number(r.mb!=null?r.mb:r.size_mb)||0):0;
  const yuan=kind==='fee'?(Number(r.yuan)||0):0;
  const bucket=r.bucket||(kind==='fee'?'fee':bucketOfName(name));
  return {
    at:String(r.at||''), phone, tail:phone.slice(-4),
    src:String((r.src!=null&&r.src!=='')?r.src:(r.source||'其他')),
    name, kind, mb, yuan, bucket,
    voucher:(r.voucher!=null)?!!r.voucher:name.includes('券'),
  };
}

function normAccount(a){
  const e=(a&&a.earn)||{};
  const num=k=>{const v=Number(e[k]);return Number.isFinite(v)?v:0;};
  const phone=String(a.phone||'');
  return {
    id:String(a.id||phone.slice(-4)||a.key||''),
    key:String(a.key||''),
    phone, tail:String(a.tail||phone.slice(-4)),
    region:String(a.region||''),
    type:String(a.type||'normal'),
    device_group:String(a.device_group||''),
    device_model:String(a.device_model||''),
    shared_with:Array.isArray(a.shared_with)?a.shared_with.map(String):[],
    has_nat:!!a.has_nat, has_bass:!!a.has_bass,
    has_bark:!!a.has_bark, has_sendkey:!!a.has_sendkey, has_pushplus:!!a.has_pushplus,
    nat_file:String(a.nat_file||''), bass_file:String(a.bass_file||''),
    nat_key:String(a.nat_key||''), bass_key:String(a.bass_key||''),
    last_run:String(a.last_run||''),
    last_error:String(a.last_error||''),
    earn:{
      month_mb:num('month_mb'), month_pkg_mb:num('month_pkg_mb'), pack_mb:num('pack_mb'),
      day_mb:num('day_mb'), today_mb:num('today_mb'),
      month_yuan:num('month_yuan'), month_fee_n:num('month_fee_n'),
      today_yuan:num('today_yuan'), today_fee_n:num('today_fee_n'),
    },
    hist:Array.isArray(a.hist)?a.hist.map(v=>Number(v)||0):[0,0,0,0,0,0,0],
  };
}

function mixOf(counter){
  return Object.keys(counter)
    .map(k=>({name:k,mb:Math.round(counter[k]*10)/10}))
    .sort((a,b)=>(b.mb-a.mb)||(a.name<b.name?-1:1));
}

function addMetric(acc,rec){
  if(rec.kind==='flow'){
    acc.flow_mb+=rec.mb;
    acc[FLOW_KEY[rec.bucket]||'pack_mb']+=rec.mb;
  }else{
    acc.fee_count+=1;acc.fee_yuan+=rec.yuan;
    if(rec.yuan>=1){acc.fee_big_count+=1;acc.fee_big_yuan+=rec.yuan;}
    else{acc.fee_small_count+=1;acc.fee_small_yuan+=rec.yuan;}
  }
}

// 后端没给 v3 时的兜底：口径与 dashboard._v3_view 对齐（月包 / 券包 / 日包 + 大额 / 碎券）
function deriveV3(STATE){
  const today=todayLocal(), month=today.slice(0,7);
  const recs=(((STATE.awards||{}).recent)||[]).map(normRecord).filter(r=>r&&r.at);
  const kM={...EMPTY_METRICS}, kT={...EMPTY_METRICS};
  const byTailM={}, byTailT={}, srcAll={}, srcByPhone={}, histByTail={};
  const histIdx={};
  for(let i=0;i<7;i++){const d=new Date();d.setDate(d.getDate()-(6-i));histIdx[ymd(d)]=i;}
  recs.forEach(r=>{
    if(r.at.startsWith(month)){
      addMetric(kM,r);
      addMetric(byTailM[r.tail]||(byTailM[r.tail]={...EMPTY_METRICS}),r);
      if(r.kind==='flow'){
        srcAll[r.src]=(srcAll[r.src]||0)+r.mb;
        if(r.phone){
          const d=srcByPhone[r.phone]||(srcByPhone[r.phone]={});
          d[r.src]=(d[r.src]||0)+r.mb;
        }
      }
    }
    if(r.at.startsWith(today)){
      addMetric(kT,r);
      addMetric(byTailT[r.tail]||(byTailT[r.tail]={...EMPTY_METRICS}),r);
    }
    const day=r.at.slice(0,10);
    if(r.kind==='flow'&&day in histIdx){
      const h=histByTail[r.tail]||(histByTail[r.tail]=[0,0,0,0,0,0,0]);
      h[histIdx[day]]+=r.mb;
    }
  });
  const rawAccts=STATE.raw_accounts||[];
  const accounts=(STATE.accounts||[]).map(g=>{
    const plats=(g&&g.plats)||{};
    const nat=plats.qwhdhub, bass=plats.BASS;
    const base=nat||bass||{};
    const phone=String((g&&g.phone)||base.phone||'');
    const tail=phone.slice(-4);
    const devSrc=[nat,bass].find(x=>x&&String(x.device_group||''))||base;
    const dev=deviceMetaOf(devSrc,rawAccts);
    const mm=byTailM[tail]||EMPTY_METRICS, tm=byTailT[tail]||EMPTY_METRICS;
    const lastRuns=[nat,bass].filter(Boolean).map(x=>String((x.stats||{}).last_run||'')).filter(Boolean);
    return normAccount({
      id:tail||String(base.key||phone), key:String(base.key||tail),
      phone, tail, region:String(base.region||''), type:String(base.account_type||'normal'),
      device_group:dev?dev.group:'', device_model:dev?dev.model:'',
      shared_with:dev?dev.shared:[],
      has_nat:!!nat, has_bass:!!bass,
      has_bark:!!((nat&&nat.has_bark)||(bass&&bass.has_bark)),
      has_sendkey:!!((nat&&nat.has_sendkey)||(bass&&bass.has_sendkey)),
      has_pushplus:!!((nat&&nat.has_pushplus)||(bass&&bass.has_pushplus)),
      nat_file:nat?String(nat.file||''):'', bass_file:bass?String(bass.file||''):'',
      nat_key:nat?String(nat.key||''):'', bass_key:bass?String(bass.key||''):'',
      last_run:lastRuns.sort().pop()||'',
      last_error:'',
      earn:{
        month_mb:mm.flow_mb, month_pkg_mb:mm.month_pkg_mb, pack_mb:mm.pack_mb, day_mb:mm.day_mb,
        today_mb:tm.flow_mb, month_yuan:mm.fee_yuan, month_fee_n:mm.fee_count,
        today_yuan:tm.fee_yuan, today_fee_n:tm.fee_count,
      },
      hist:(histByTail[tail]||[0,0,0,0,0,0,0]).map(v=>Math.round(v*10)/10),
    });
  });
  const byPhone={};
  Object.keys(srcByPhone).forEach(p=>{byPhone[p]=mixOf(srcByPhone[p]);});
  return {
    month, today,
    kpi:{month:kM,today:kT},
    accounts,
    records:recs,
    source_mix:{all:mixOf(srcAll),by_phone:byPhone},
    derived:true,
  };
}

// 统一视图：{month,today,kpi,accounts,records,source_mix,derived}
export function v3View(){
  const STATE=store.state||{};
  const v=STATE.v3;
  if(v&&typeof v==='object'&&Array.isArray(v.accounts)){
    const mix=v.source_mix||{};
    return {
      month:String(v.month||todayLocal().slice(0,7)),
      today:String(v.today||todayLocal()),
      kpi:{month:metricsOf(v.kpi&&v.kpi.month),today:metricsOf(v.kpi&&v.kpi.today)},
      accounts:v.accounts.map(normAccount),
      records:(((v.ledger||{}).records)||[]).map(normRecord).filter(r=>r&&r.at),
      source_mix:{
        all:Array.isArray(mix.all)?mix.all.map(x=>({name:String(x.name||''),mb:Number(x.mb)||0})):[],
        by_phone:mix.by_phone&&typeof mix.by_phone==='object'?mix.by_phone:{},
      },
      derived:false,
    };
  }
  return deriveV3(STATE);
}

// ======================================================================
// 单号状态模型：全国 / 福建双槽 + 今日完成度 + 紧急度
// ======================================================================
// 短信登录后被顶掉的同设备号码：本地即时标「待复验」，直到状态刷新给出新的结论。
const KICK_TTL_MS=10*60*1000;
const kickMarks=new Map();   // phone → 到期时间戳

export function markKicked(phones){
  const until=Date.now()+KICK_TTL_MS;
  (phones||[]).forEach(p=>{const s=String(p||'').trim();if(s)kickMarks.set(s,until);});
}
function isKicked(phone){
  const s=String(phone||'');
  if(!s||!kickMarks.has(s))return false;
  if(kickMarks.get(s)<Date.now()){kickMarks.delete(s);return false;}
  return true;
}

function findRaw(raws,a,plat){
  const file=plat==='qwhdhub'?a.nat_file:a.bass_file;
  const key=plat==='qwhdhub'?a.nat_key:a.bass_key;
  return raws.find(x=>x&&x.plat===plat&&file&&String(x.file||'')===file)
    || raws.find(x=>x&&x.plat===plat&&key&&String(x.key||'')===key)
    || raws.find(x=>x&&x.plat===plat&&a.phone&&String(x.phone||'')===a.phone)
    || null;
}

function fmtLeft(min){
  if(min==null)return '';
  if(min>=60){
    const h=Math.floor(min/60), m=Math.round(min%60);
    return m?`${h}h${String(m).padStart(2,'0')}m`:`${h}h`;
  }
  return `${Math.max(0,Math.round(min))} 分钟`;
}

function slotOf(a,plat){
  const raws=((store.state||{}).raw_accounts)||[];
  const raw=findRaw(raws,a,plat);
  if(!raw){
    return {st:'missing',msg:plat==='qwhdhub'?'缺全国配置（需 HAR）':'未配置 BASS',left:null,signed:false,raw:null,kicked:false,lastRun:''};
  }
  const s=raw.stats||{};
  let st=tokState(raw,s);
  const kicked=plat==='qwhdhub'&&isKicked(a.phone);
  if(kicked&&st==='ok')st='stale';
  const field=plat==='qwhdhub'?'token_qwhd':'token_bass';
  const sDate=plat==='qwhdhub'?s.today_signed_qwhd:s.today_signed_bass;
  const ages=[s[field+'_at'],s.last_run].map(minsAgo).filter(v=>v!==null);
  const age=ages.length?Math.min(...ages):null;
  const ttl=TOKEN_TTL_MIN[plat]||TOKEN_TTL_MIN.qwhdhub;
  const left=(st==='ok'&&age!=null)?Math.max(0,ttl-age):null;
  let msg;
  if(st==='ok')msg=left!=null?`有效 · 剩 ${fmtLeft(left)}`:'有效';
  else if(st==='expired')msg='已过期 · 可短信续登';
  else if(st==='stale')msg=kicked?'同设备重登 · 待复验':'超过有效期未复验';
  else if(st==='empty')msg='凭证未配置 · 需 HAR';
  else msg='未校验';
  return {st,msg,left,signed:sDate===todayLocal(),raw,kicked,lastRun:String(s.last_run||'')};
}

const BAD_STATES=['expired','stale','empty','missing'];

export function acctModel(a){
  const q=slotOf(a,'qwhdhub'), b=slotOf(a,'BASS');
  const isBad=BAD_STATES.includes(q.st)||BAD_STATES.includes(b.st);
  let sev=3;
  if(q.st==='expired'||b.st==='expired')sev=0;
  else if(q.st==='stale'||b.st==='stale')sev=1;
  else if(q.st==='empty'||q.st==='missing'||b.st==='empty'||b.st==='missing')sev=2;
  const total=(a.has_nat?1:0)+(a.has_bass?1:0);
  const done=(a.has_nat&&q.signed?1:0)+(a.has_bass&&b.signed?1:0);
  const canSms=!!(a.has_nat&&q.st!=='empty'&&q.st!=='missing');
  return {a,q,b,isBad,sev,total,done,canSms};
}

// 最近失败原因：优先后端 v3.accounts[].last_error，否则按凭证状态给诚实兜底文案
function lastErrorOf(m){
  const e=String(m.a.last_error||'').trim();
  if(e)return e;
  if(m.q.st==='expired')return '全国 app_token 已过期，可短信续登';
  if(m.b.st==='expired'&&m.q.st!=='expired')return '福建 BASS 凭证已过期，可短信续登（一次双出）';
  if(m.q.st==='stale')return m.q.kicked?'同设备其它号码刚登录，本号会话待复验':'全国票据超过有效期未再验证';
  if(m.q.st==='empty'||m.q.st==='missing')return '缺少全国配置（device / xk），需先导入一次 HAR';
  if(m.b.st==='empty'||m.b.st==='missing')return '未配置福建 BASS';
  return '';
}

// ---------------- 展示用格式化 ----------------
function mbPlain(mb){
  const v=Number(mb)||0;
  return v>=1024?`${+(v/1024).toFixed(2)} GB`:`${Math.round(v)} MB`;
}
function mbShort(mb){
  const v=Number(mb)||0;
  return v>=1024?`${+(v/1024).toFixed(1)}G`:`${Math.round(v)}M`;
}
function mbBig(mb){
  const v=Number(mb)||0;
  return v>=1024?html`${(v/1024).toFixed(1)}<small>GB</small>`:html`${Math.round(v)}<small>MB</small>`;
}
function yuan(v){return '¥'+(Number(v)||0).toFixed(2);}
function pctOf(a,b){
  const t=Number(b)||0;
  return t>0?Math.max(0,Math.min(100,(Number(a)||0)/t*100)):0;
}

// ======================================================================
// 工作台
// ======================================================================
let filterBadOnly=false;
let viewMode='cards';     // cards | list | device
let acctQuery='';

export function setAcctFilter(f){filterBadOnly=(f==='bad');renderWorkspace();}
export function setAcctView(v){viewMode=['cards','list','device'].includes(v)?v:'cards';renderWorkspace();}
export function setAcctQuery(q){acctQuery=String(q||'');renderWorkspace();}

function paintSeg(id,key,val){
  const box=$(id); if(!box)return;
  box.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset[key]===val));
}

function setTxt(id,txt){
  const el=$(id); if(el)el.textContent=txt;
}

function renderMetrics(V){
  const host=$('metricsHost'); if(!host)return;
  const m=V.kpi.month, t=V.kpi.today;
  setHtml(host,html`
    <div class="metric">
      <div class="k">本月流量</div>
      <div class="v">${mbBig(m.flow_mb)}</div>
      <div class="c">月包 ${mbShort(m.month_pkg_mb)} · 券包 ${mbShort(m.pack_mb)} · 日包 ${mbShort(m.day_mb)}</div>
      <div class="pbar tri" role="img" aria-label="月包 ${pctOf(m.month_pkg_mb,m.flow_mb).toFixed(1)}%，券包 ${pctOf(m.pack_mb,m.flow_mb).toFixed(1)}%，日包 ${pctOf(m.day_mb,m.flow_mb).toFixed(1)}%">
        <i class="seg-month" style="width:${pctOf(m.month_pkg_mb,m.flow_mb).toFixed(1)}%"></i>
        <i class="seg-pack" style="width:${pctOf(m.pack_mb,m.flow_mb).toFixed(1)}%"></i>
        <i class="seg-day" style="width:${pctOf(m.day_mb,m.flow_mb).toFixed(1)}%"></i>
      </div>
    </div>
    <div class="metric"><div class="k">本日流量</div><div class="v">${mbBig(t.flow_mb)}</div><div class="c">今天全账号发放合计</div></div>
    <div class="metric"><div class="k">本月话费</div><div class="v">${yuan(m.fee_yuan)}<small>${m.fee_count} 张</small></div>
      <div class="c">大额 ≥¥1：${m.fee_big_count} 张 ¥${m.fee_big_yuan.toFixed(2)} · 碎券 ${m.fee_small_count} 张 ¥${m.fee_small_yuan.toFixed(2)}</div></div>
    <div class="metric"><div class="k">本日话费</div><div class="v">${yuan(t.fee_yuan)}<small>${t.fee_count} 张</small></div><div class="c">无门槛话费券（不含加赠）</div></div>`);
}

function dotCls(st){
  if(st==='ok')return 'ok';
  if(st==='expired')return 'bad';
  if(st==='stale'||st==='empty')return 'warn';
  return '';
}

function slotHtml(title,s){
  return html`<div class="slot"><span class="dot ${dotCls(s.st)}"></span>
    <div class="slot-txt"><b>${title}</b><span>${s.msg}</span></div></div>`;
}

function stateTag(m){
  if(m.q.st==='expired'||m.b.st==='expired')return html`<span class="tag bad">需续登</span>`;
  if(m.q.kicked||m.q.st==='stale'||m.b.st==='stale')return html`<span class="tag warn">待复验</span>`;
  if(m.q.st==='empty'||m.q.st==='missing')return html`<span class="tag warn">需 HAR</span>`;
  return html`<span class="tag ok">在线</span>`;
}

function signChip(m){
  if(!m.total)return '';
  if(m.done===m.total)return html`<span class="tag ok">今日 ${m.done}/${m.total} 已签</span>`;
  if(m.done>0)return html`<span class="tag warn">今日 ${m.done}/${m.total}</span>`;
  return html`<span class="tag dim">今日未签</span>`;
}

function devTagOf(a){
  if(a.shared_with.length)return html`<span class="tag warn">⚠ 共用 · ${a.device_model||'设备'}</span>`;
  if(a.device_model)return html`<span class="tag ok">独立 · ${a.device_model}</span>`;
  return html`<span class="tag dim">设备待录入</span>`;
}

function primaryBtn(m){
  const a=m.a;
  if(m.canSms&&m.isBad){
    return html`<button type="button" class="btn sm pri" data-nobusy data-act="open-dr" data-id="${a.id}" data-sms="1">短信续登（双出）</button>`;
  }
  if(!m.canSms){
    return html`<button type="button" class="btn sm warn-soft" data-nobusy data-act="nav-to" data-p="settings" data-sub="har">导入 HAR 补全</button>`;
  }
  return html`<button type="button" class="btn sm soft" data-act="dr-run" data-kind="qwhd" data-key="${a.nat_key}">${m.q.signed?'再跑一次全国':'签到（全国）'}</button>`;
}

function cardHtml(m){
  const a=m.a, e=a.earn;
  const cls=['pcard',m.isBad?(m.sev===0?'is-bad':'is-warn'):''].filter(Boolean).join(' ');
  const err=lastErrorOf(m);
  return html`<article class="${cls}" data-act="open-dr" data-id="${a.id}">
    <div class="pcard-head">
      <div class="pcard-title">
        <div class="pcard-phone">${a.phone?mask(a.phone):'（未填手机号）'}${a.type==='global'?html`<span class="tag gold">全球通</span>`:''}</div>
        <div class="pcard-meta"><span>${a.region||'地区未识别'}</span>${devTagOf(a)}${signChip(m)}</div>
      </div>
      <div class="pcard-state">${stateTag(m)}</div>
    </div>
    ${err&&m.isBad?html`<div class="fail-line">✗ ${err}</div>`:''}
    <div class="health-row">${slotHtml('全国签到',m.q)}${slotHtml('福建 BASS',m.b)}</div>
    <div class="pcard-stats">
      <div class="ps"><div class="k">本月流量</div><div class="v">${mbPlain(e.month_mb)}</div><div class="s">${e.month_pkg_mb?`月包 ${mbShort(e.month_pkg_mb)}`:'无月包'}</div></div>
      <div class="ps"><div class="k">本日流量</div><div class="v ${e.today_mb?'ok':''}">${mbPlain(e.today_mb)}</div><div class="s">今日发放</div></div>
      <div class="ps"><div class="k">本月话费</div><div class="v ${e.month_yuan?'fee':''}">${yuan(e.month_yuan)}</div><div class="s">${e.month_fee_n} 张</div></div>
      <div class="ps"><div class="k">本日话费</div><div class="v ${e.today_yuan?'fee':''}">${yuan(e.today_yuan)}</div><div class="s">${e.today_fee_n} 张</div></div>
    </div>
    <div class="pcard-foot">
      <span class="time">上次运行 ${a.last_run||'从未运行'}</span>
      ${primaryBtn(m)}
      <button type="button" class="btn sm ghost" data-nobusy data-act="open-dr" data-id="${a.id}">详情 →</button>
    </div>
  </article>`;
}

function listHtml(list){
  return html`<div class="phone-list-card"><div class="tablewrap" tabindex="0" role="region" aria-label="号码列表"><table class="plist">
    <thead><tr><th scope="col">号码 / 地区</th><th scope="col">今日</th><th scope="col">全国 / BASS</th>
      <th scope="col">本月流量</th><th scope="col">本日流量</th><th scope="col">本月话费</th><th scope="col">本日话费</th>
      <th scope="col">状态</th><th scope="col">操作</th></tr></thead>
    <tbody>${list.map(m=>{
      const a=m.a, e=a.earn;
      return html`<tr data-act="open-dr" data-id="${a.id}">
        <td><b>${a.phone?mask(a.phone):'（未填手机号）'}</b>${a.type==='global'?html` <span class="tag gold">全球通</span>`:''}
          <div class="hint-txt">${a.region||'地区未识别'}${a.shared_with.length?' · 共用设备':''}</div></td>
        <td>${signChip(m)}</td>
        <td><span class="cell-inline"><span class="dot ${dotCls(m.q.st)}"></span><span class="hint-txt">${m.q.msg}</span></span>
          <span class="cell-inline"><span class="dot ${dotCls(m.b.st)}"></span><span class="hint-txt">${m.b.msg}</span></span></td>
        <td><b>${mbPlain(e.month_mb)}</b>${e.month_pkg_mb?html`<div class="hint-txt">月包 ${mbShort(e.month_pkg_mb)}</div>`:''}</td>
        <td>${mbPlain(e.today_mb)}</td>
        <td class="fee">${yuan(e.month_yuan)}</td>
        <td>${yuan(e.today_yuan)}</td>
        <td>${stateTag(m)}</td>
        <td>${primaryBtn(m)} <button type="button" class="btn sm ghost" data-nobusy data-act="open-dr" data-id="${a.id}">详情</button></td>
      </tr>`;
    })}</tbody></table></div></div>`;
}

function deviceHtml(list){
  const groups=new Map();
  list.forEach(m=>{
    const key=m.a.device_group?('G:'+m.a.device_group):'NONE';
    if(!groups.has(key))groups.set(key,{key,model:m.a.device_model||'未录入设备',items:[]});
    groups.get(key).items.push(m);
  });
  const ordered=[...groups.values()].sort((x,y)=>{
    const rank=g=>(g.key!=='NONE'&&g.items.length>1)?0:(g.key==='NONE'?2:1);
    return rank(x)-rank(y);
  });
  return joinHtml(ordered.map(g=>{
    const shared=g.key!=='NONE'&&g.items.length>1;
    const label=g.key==='NONE'
      ? `未录入设备指纹（${g.items.length} 个 · 需首次导入 HAR）`
      : (shared
        ? `⚠ 设备组 ${g.key.slice(2)} · ${g.model}（${g.items.length} 个号共用 · 短信登录会互踢）`
        : `✓ 独立设备组 ${g.key.slice(2)} · ${g.model}（单号隔离）`);
    return html`<section class="dev-group ${shared?'is-shared':''}">
      <div class="dev-group-head"><span>${label}</span></div>
      <div class="phone-grid">${joinHtml(g.items.map(cardHtml),'')}</div>
    </section>`;
  }),'');
}

function renderPhones(V,models){
  const host=$('phoneHost'); if(!host)return;
  const q=acctQuery.trim().toLowerCase();
  const sorted=[...models].sort((x,y)=>x.sev-y.sev);
  const list=sorted.filter(m=>{
    const a=m.a;
    if(filterBadOnly&&!m.isBad)return false;
    if(!q)return true;
    return a.tail.toLowerCase().includes(q)
      || a.phone.toLowerCase().includes(q)
      || a.region.toLowerCase().includes(q)
      || (a.device_model||'').toLowerCase().includes(q);
  });
  paintSeg('filterSeg','flt',filterBadOnly?'bad':'all');
  paintSeg('viewSeg','view',viewMode);
  if(!list.length){
    setHtml(host,html`<div class="card empty-card">${q?`未找到匹配「${q}」的号码。`:'当前没有异常号码。'}</div>`);
    return;
  }
  if(viewMode==='list')setHtml(host,listHtml(list));
  else if(viewMode==='device')setHtml(host,deviceHtml(list));
  else setHtml(host,html`<div class="phone-grid">${joinHtml(list.map(cardHtml),'')}</div>`);
}

function renderMinis(V){
  const aw=$('miniAwards');
  if(aw){
    const rows=V.records.filter(r=>r.at.startsWith(V.month)).slice(0,4);
    setHtml(aw,rows.length
      ? joinHtml(rows.map(r=>html`<div class="mini-row"><span class="who">${r.phone?mask(r.phone):(r.tail||'—')}</span>
          <span class="nm">${r.name} <span class="hint-txt">· ${r.src}</span></span>
          <span class="val ok">${r.kind==='fee'?yuan(r.yuan):mbShort(r.mb)}</span></div>`),'')
      : html`<div class="empty">本月还没有到账记录。</div>`);
  }
  const rn=$('miniRuns');
  if(rn){
    const runs=(((store.state||{}).eff)||{}).recent||[];
    setHtml(rn,runs.length
      ? joinHtml(runs.slice(0,4).map(r=>html`<div class="mini-row"><span class="who">${String(r.ts||'').slice(5)}</span>
          <span class="nm">${r.label||''}</span>
          <span class="val ${r.ok?'ok':'bad'}">${r.ok?('✓ '+(r.sec!=null?r.sec+'秒':'')):(r.partial?`◐ ${r.partial[0]}/${r.partial[1]}`:'✗ 失败')}</span></div>`),'')
      : html`<div class="empty">暂无运行记录。</div>`);
  }
  const nh=$('nextTaskHint');
  if(nh){
    const STATE=store.state||{};
    const nx=(STATE.sched||[]).filter(x=>x.next&&x.name!=='MobileMailWatch').sort((a,b)=>(a.next<b.next?-1:1))[0];
    nh.textContent=nx?`下次任务 ${nx.next} · ${(STATE.sched_cn||{})[nx.kind]||nx.name}`:'';
  }
}

export function renderWorkspace(){
  const V=v3View();
  const models=V.accounts.map(acctModel);
  setTxt('cntAll',String(models.length));
  setTxt('cntBad',String(models.filter(m=>m.isBad).length));
  renderMetrics(V);
  renderPhones(V,models);
  renderMinis(V);
  if(activeDrawerId)renderDrawer();
}

// ======================================================================
// 右侧账号详情抽屉
// ======================================================================
let activeDrawerId=null,_drawerPrevFocus=null,_drawerSmsMsg=null;

function setDrawerMsg(msg){_drawerSmsMsg=msg;renderDrawer();}

export function closeDrawer(){
  const sc=$('drawerScrim'); if(!sc||!sc.classList.contains('on'))return;
  sc.classList.remove('on');
  activeDrawerId=null;_drawerSmsMsg=null;
  syncModalInert();
  const prev=_drawerPrevFocus;_drawerPrevFocus=null;
  if(prev&&typeof prev.focus==='function'&&document.contains(prev)){try{prev.focus();}catch(_){}}
}

export function openDrawer(id,focusSms){
  const a=v3View().accounts.find(x=>String(x.id)===String(id));
  if(!a)return;
  const sameAccount=activeDrawerId===String(id);
  _drawerPrevFocus=document.activeElement;
  activeDrawerId=String(id);
  _drawerSmsMsg=null;
  const sc=$('drawerScrim'); if(!sc)return;
  sc.classList.add('on');
  renderDrawer({keepCode:sameAccount});
  syncModalInert();
  const target=focusSms?$('drSmsCode'):$('btnDrClose');
  if(target)try{target.focus();}catch(_){}
}

function smsBlock(m){
  const a=m.a;
  if(!a.has_nat){
    return html`<div class="dr-sec"><h4>短信验证码登录不可用</h4>
      <div class="inline-warn">该号码没有全国签到配置（缺 device / xk）。请先点下方「导入 HAR 兜底」录入一次全国配置，之后即可短信双出。</div></div>`;
  }
  if(m.q.st==='empty'){
    return html`<div class="dr-sec"><h4>空壳配置 · 待首次抓包</h4>
      <div class="inline-info">这份全国配置还没有设备指纹（device / xk），无法直接发短信。请先导入一份包含该号码登录请求的 HAR。</div></div>`;
  }
  const cd=smsCountdownLeft('drBtnSend');
  const file=a.nat_file||'';
  const msg=_drawerSmsMsg;
  return html`<div class="dr-sec accent">
    <h4>短信验证码登录（一次双出） <span class="tag acc">全国 + BASS</span></h4>
    <div class="inline-err ${msg&&msg.bad?'on':''}" id="drSmsErr">${msg&&msg.bad?msg.text:''}</div>
    <div id="drSmsOk">${msg&&!msg.bad?html`<div class="${msg.warn?'inline-warn':'inline-ok'}">${msg.text}</div>`:''}</div>
    <div class="form-row">
      <input class="inp code" id="drSmsCode" type="text" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="6 位验证码">
      <button type="button" class="btn sm" id="drBtnSend" data-nobusy data-act="dr-sms-send" data-file="${file}" ${cd>0?'disabled':''}>${cd>0?cd+'s 后重发':'获取验证码'}</button>
    </div>
    <div class="form-row">
      <button type="button" class="btn sm pri" id="drBtnLogin" data-nobusy data-act="dr-sms-login" data-file="${file}">验证并登录（刷新双票）</button>
      <span class="hint-txt">按 <span class="kbd">Enter</span> 提交 · 验证码只留在输入框，不落盘</span>
    </div>
  </div>`;
}

function drawerBody(m){
  const a=m.a, e=a.earn;
  const err=lastErrorOf(m);
  const shared=a.shared_with.length
    ? html`<div class="inline-warn">⚠ 与 <b>${a.shared_with.map(p=>mask(String(p))).join('、')}</b> 共用设备指纹${a.device_model?html`（${a.device_model}）`:''}。在本号执行短信登录后，对方现有会话会被标记为「待复验」。</div>`
    : '';
  const hist=(a.hist&&a.hist.length)?a.hist:[0,0,0,0,0,0,0];
  const maxH=Math.max(1,...hist);
  const bars=hist.map((v,i)=>html`<div class="hist7-col"><i class="${v?'':'off'}" style="height:${v?Math.max(12,Math.round(v/maxH*100)):8}%"></i><span>D-${hist.length-1-i}</span></div>`);
  return html`${shared}
    ${err?html`<div class="fail-line">✗ 最近失败原因：${err}</div>`:''}
    ${smsBlock(m)}
    <div class="dr-sec">
      <h4>平台健康与单号操作 <span class="hint-txt ml-auto">数据截至 ${a.last_run||'从未运行'}</span></h4>
      <div class="health-row">${slotHtml('全国签到',m.q)}${slotHtml('福建 BASS',m.b)}</div>
      <div class="form-row">
        ${a.has_nat?html`<button type="button" class="btn sm soft" data-act="dr-run" data-kind="qwhd" data-key="${a.nat_key}">只跑全国</button>`:''}
        ${a.has_nat?html`<button type="button" class="btn sm soft" data-act="dr-run" data-kind="voucher" data-key="${a.nat_key}">领券</button>`:''}
        ${a.has_bass?html`<button type="button" class="btn sm" data-act="dr-run" data-kind="bass" data-key="${a.bass_key}">跑福建</button>`:''}
      </div>
    </div>
    <div class="dr-sec">
      <h4>该号本月收益 <button type="button" class="btn sm ghost ml-auto" data-nobusy data-act="dr-ledger" data-id="${a.id}">查看该号台账 →</button></h4>
      <div class="pcard-stats">
        <div class="ps"><div class="k">本月流量</div><div class="v">${mbPlain(e.month_mb)}</div></div>
        <div class="ps"><div class="k">本日流量</div><div class="v ${e.today_mb?'ok':''}">${mbPlain(e.today_mb)}</div></div>
        <div class="ps"><div class="k">本月话费</div><div class="v ${e.month_yuan?'fee':''}">${yuan(e.month_yuan)}</div></div>
        <div class="ps"><div class="k">本日话费</div><div class="v ${e.today_yuan?'fee':''}">${yuan(e.today_yuan)}</div></div>
      </div>
      <div class="pbar tri" role="img" aria-label="月包 ${pctOf(e.month_pkg_mb,e.month_mb).toFixed(1)}%，券包 ${pctOf(e.pack_mb,e.month_mb).toFixed(1)}%，日包 ${pctOf(e.day_mb,e.month_mb).toFixed(1)}%">
        <i class="seg-month" style="width:${pctOf(e.month_pkg_mb,e.month_mb).toFixed(1)}%"></i>
        <i class="seg-pack" style="width:${pctOf(e.pack_mb,e.month_mb).toFixed(1)}%"></i>
        <i class="seg-day" style="width:${pctOf(e.day_mb,e.month_mb).toFixed(1)}%"></i>
      </div>
      <div class="hint-txt">月包 ${mbPlain(e.month_pkg_mb)} · 券包 ${mbPlain(e.pack_mb)} · 日包 ${mbPlain(e.day_mb)}</div>
    </div>
    <div class="dr-sec">
      <h4>近 7 天流量（MB）</h4>
      <div class="hist7">${bars}</div>
    </div>
    <div class="dr-sec">
      <h4>账号管理</h4>
      <div class="form-row">
        <button type="button" class="btn sm" data-nobusy data-act="dr-edit" data-file="${a.nat_file||a.bass_file}">编辑 / 推送设置</button>
        <button type="button" class="btn sm" data-nobusy data-act="dr-har">导入 HAR 兜底</button>
        <button type="button" class="btn sm bad-soft" data-nobusy data-act="dr-del" data-file="${a.nat_file||a.bass_file}">删除账号</button>
      </div>
    </div>`;
}

export function renderDrawer(opts){
  const keepCode=!opts||opts.keepCode!==false;
  const sc=$('drawerScrim'); if(!sc||!sc.classList.contains('on'))return;
  const a=v3View().accounts.find(x=>String(x.id)===String(activeDrawerId));
  if(!a){closeDrawer();return;}
  const m=acctModel(a);
  setHtml('drTitle',html`${a.phone?mask(a.phone):'（未填手机号）'}${a.type==='global'?html` <span class="tag gold">全球通</span>`:''}`);
  const sub=$('drSub');
  if(sub){
    sub.textContent=`${a.region||'地区未识别'} · ${a.shared_with.length?'共用设备':(a.device_model?'独立设备':'未录入设备')}`
      +(a.device_model?` ${a.device_model}`:'');
  }
  const prev=keepCode?$('drSmsCode'):null;
  const keep=prev?prev.value:'';
  setHtml('drBody',drawerBody(m));
  const now=$('drSmsCode');
  if(now&&keep)now.value=keep;   // 仅在同一账号失败重试/轮询重绘时保留已输入的验证码
  if(now&&!now.dataset.bound){
    now.dataset.bound='1';
    now.addEventListener('keydown',e=>{
      if(e.key!=='Enter')return;
      e.preventDefault();
      const b=$('drBtnLogin');
      if(b&&!b.disabled)b.click();
    });
  }
}

// 抽屉里的真实短信动作：发码（60s 倒计时）/ 登录（成功、部分成功、互踢联动）
export function drawerSmsSend(file){
  _drawerSmsMsg=null;
  return smsSendTo(file,'drBtnSend',msg=>setDrawerMsg({bad:true,text:msg}));
}

export function drawerSmsLogin(file){
  const inp=$('drSmsCode');
  const code=String((inp&&inp.value)||'').trim();
  if(!smsCodeOk(code)){
    setDrawerMsg({bad:true,text:'请输入短信验证码（4~8 位数字）'});
    return Promise.resolve();
  }
  _drawerSmsMsg=null;
  return smsLoginTo(file,'drSmsCode','drBtnLogin',
    msg=>setDrawerMsg({bad:true,text:msg}),
    r=>onDrawerLoginOk(r));
}

function onDrawerLoginOk(r){
  const codeEl=$('drSmsCode');
  if(codeEl)codeEl.value='';
  const a=v3View().accounts.find(x=>String(x.id)===String(activeDrawerId));
  const kicked=(Array.isArray(r&&r.kicked)&&r.kicked.length)?r.kicked:(a?a.shared_with:[]);
  if(kicked.length)markKicked(kicked);
  const names=kicked.map(p=>mask(String(p))).join('、');
  const serverMsg=(r&&typeof r.msg==='string')?r.msg.trim():'';
  if(r&&r.partial){
    setDrawerMsg({bad:false,warn:true,
      text:'部分成功：'+(serverMsg||'全国 app_token 已刷新，但福建 BASS 换票失败（超出登录新鲜窗口）。请趁热再登一次或走 HAR 兜底。')});
    toast('部分成功：全国已更新，BASS 未刷新（可重登或 HAR 兜底）',true);
  }else if(r&&r.bass_ok===true){
    setDrawerMsg({bad:false,text:(serverMsg||'双出成功：全国 app_token 与福建 BASS 已刷新')+(names?`；已标记 ${names} 待复验`:'')});
    toast(`短信登录成功${names?`（已标记 ${names} 待复验）`:''}`);
  }else if(r&&r.bass_ok===false){
    setDrawerMsg({bad:false,warn:true,text:(serverMsg||'全国票据已更新；福建 BASS 未写入，可重登或走 HAR 兜底')+(names?`；已标记 ${names} 待复验`:'')});
    toast('全国票据已更新；福建 BASS 未写入',true);
  }else{
    setDrawerMsg({bad:false,text:(serverMsg||'短信登录成功：全国票据已更新')+(names?`；已标记 ${names} 待复验`:'')});
    toast(`短信登录成功${names?`（已标记 ${names} 待复验）`:''}`);
  }
  renderWorkspace();
  hooks.kickPoll(true);
}

// 抽屉里的账号管理：编辑 / 删除复用凭证与账号那套弹层，HAR 兜底跳设置页
export function drawerEdit(file){if(file)editAccount(file);}
export function drawerDelete(file){
  if(!file)return;
  closeDrawer();
  deleteAccount(file);
}

// ======================================================================
// 收益页：到账台账（默认仅本月 + 按天/号/来源合并）
// ======================================================================
let ledgerScope='month';   // month | all
let ledgerMode='group';    // group | raw

export function setLedgerScope(s){ledgerScope=(s==='all')?'all':'month';renderLedger();}
export function setLedgerMode(m){ledgerMode=(m==='raw')?'raw':'group';renderLedger();}
export function getLedgerScope(){return ledgerScope;}
export function getLedgerMode(){return ledgerMode;}

const SRC_COLORS=['#60a5fa','#34d399','#a78bfa','#fbbf24','#38bdf8','#f472b6','#6e7a94','#fb7185','#2dd4bf'];

function bucketTag(r){
  if(r.kind==='fee')return r.yuan>=1?html`<span class="tag gold">大额话费</span>`:html`<span class="tag dim">碎券</span>`;
  if(r.bucket==='month')return html`<span class="tag ok">月包</span>`;
  if(r.bucket==='pack')return html`<span class="tag acc">券包</span>`;
  return html`<span class="tag dim">日包</span>`;
}
function formTag(r){
  return r.voucher
    ? html`<span class="tag warn" title="名称含券；手厅是否已兑 / 已过期目前无法同步">券类（手厅是否已兑未同步）</span>`
    : html`<span class="tag ok">直充包</span>`;
}

function fillLedgerSelects(V){
  const ac=$('awFilterAcct');
  if(ac){
    const cur=ac.value;
    const phones=[...new Set(V.records.map(r=>r.phone).filter(Boolean))];
    setHtml(ac,html`<option value="">全部号码</option>${phones.map(p=>html`<option value="${p}">${mask(p)}</option>`)}`);
    ac.value=phones.includes(cur)?cur:'';
  }
  const sr=$('awFilterSrc');
  if(sr){
    const cur=sr.value;
    const srcs=[...new Set(V.records.map(r=>r.src).filter(Boolean))];
    setHtml(sr,html`<option value="">全部来源</option>${srcs.map(s=>html`<option value="${s}">${s}</option>`)}`);
    sr.value=srcs.includes(cur)?cur:'';
  }
}

function ledgerFilters(){
  const ac=$('awFilterAcct'), kd=$('awFilterKind'), sr=$('awFilterSrc');
  return {acct:ac?ac.value:'',kind:kd?kd.value:'',src:sr?sr.value:''};
}

export function setLedgerAcct(phone){
  const ac=$('awFilterAcct');
  if(ac){
    if(phone&&!Array.from(ac.options).some(o=>o.value===phone)){
      setHtml(ac,html`<option value="">全部号码</option><option value="${phone}">${mask(phone)}</option>`);
    }
    ac.value=phone||'';
  }
  ledgerScope='month';
  renderLedger();
}

export function renderLedger(){
  const tb=$('ledgerTable'); if(!tb)return;
  const V=v3View();
  fillLedgerSelects(V);
  const f=ledgerFilters();
  const af=f.acct, kf=f.kind, sf=f.src;

  const scopeBox=$('awScopeSeg'), modeBox=$('awModeSeg');
  if(scopeBox)scopeBox.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.scope===ledgerScope));
  if(modeBox)modeBox.querySelectorAll('button').forEach(b=>b.classList.toggle('on',b.dataset.mode===ledgerMode));

  // 账号胶囊：全部号码 / 当前配置号码 / 只在台账里出现的历史号码（已删配置也要能查、能对平账）
  const chips=$('awAcctChips');
  if(chips){
    const chipPhones=[];
    const seenPhones=new Set();
    V.accounts.forEach(a=>{
      if(!a.phone||seenPhones.has(a.phone))return;
      seenPhones.add(a.phone);chipPhones.push({phone:a.phone,tail:a.tail,hist:false});
    });
    const seenTails=new Set(chipPhones.map(c=>c.tail));
    V.records.forEach(r=>{
      if(!r.phone||seenPhones.has(r.phone))return;
      const tail=r.phone.length>=4?r.phone.slice(-4):r.phone;
      if(seenTails.has(tail))return;   // 同一尾号只留一个胶囊（完整号 / 历史裸尾号不重复）
      const hasMonth=V.records.some(x=>x.phone===r.phone&&x.at.startsWith(V.month)
        &&(x.kind==='fee'||x.mb>0));
      if(!hasMonth)return;
      seenPhones.add(r.phone);seenTails.add(tail);
      chipPhones.push({phone:r.phone,tail,hist:true});
    });
    if(af&&!seenPhones.has(af))chipPhones.push({phone:af,tail:af.slice(-4),hist:true});
    setHtml(chips,joinHtml([
      html`<button type="button" class="chip ${af?'':'on'}" data-nobusy data-act="ledger-acct" data-phone="">全部号码</button>`,
      ...chipPhones.map(c=>html`<button type="button" class="chip ${af===c.phone?'on':''}" data-nobusy data-act="ledger-acct" data-phone="${c.phone}"${c.hist?' title="台账里的历史号码（当前未配置）"':''}>尾号 ${c.tail}${c.hist?' · 历史':''}</button>`),
    ],''));
  }

  // 动态 4 项小计：按台账口径现算（含已删除配置的历史号码），全部时与顶部 KPI 完全对平。
  const recMatch=r=>!af||r.phone===af
    ||(r.phone.length!==11&&r.tail===af.slice(-4));
  const mSum={...EMPTY_METRICS}, tSum={...EMPTY_METRICS};
  V.records.forEach(r=>{
    if(!recMatch(r))return;
    if(r.at.startsWith(V.month))addMetric(mSum,r);
    if(r.at.startsWith(V.today))addMetric(tSum,r);
  });
  const subSum=$('awSubSum');
  if(subSum){
    setHtml(subSum,html`
      <div><div class="k">${af?`尾号 ${af.slice(-4)} `:''}本月流量</div><div class="v">${mbPlain(mSum.flow_mb)}</div><div class="s">月包 ${mbShort(mSum.month_pkg_mb)} · 券包 ${mbShort(mSum.pack_mb)} · 日包 ${mbShort(mSum.day_mb)}</div></div>
      <div><div class="k">本日流量</div><div class="v">${mbPlain(tSum.flow_mb)}</div><div class="s">今日发放</div></div>
      <div><div class="k">本月话费</div><div class="v fee">${yuan(mSum.fee_yuan)}</div><div class="s">${mSum.fee_count} 张</div></div>
      <div><div class="k">本日话费</div><div class="v fee">${yuan(tSum.fee_yuan)}</div><div class="s">${tSum.fee_count} 张</div></div>`);
  }

  // 流量来源占比条：全部 + 单号联动
  const srcBar=$('awSrcBar');
  if(srcBar){
    const mix=af?((V.source_mix.by_phone||{})[af]||[]):(V.source_mix.all||[]);
    const total=mix.reduce((s,x)=>s+(Number(x.mb)||0),0);
    setHtml(srcBar,mix.length&&total>0
      ? html`<div class="src-bar-head"><span>${af?`尾号 ${af.slice(-4)} `:'全账号'}本月流量来源占比</span><span>${mbPlain(total)}</span></div>
          <div class="src-bar">${joinHtml(mix.map((x,i)=>html`<i style="width:${pctOf(x.mb,total).toFixed(1)}%;background:${SRC_COLORS[i%SRC_COLORS.length]}" title="${x.name} ${mbPlain(x.mb)}"></i>`),'')}</div>
          <div class="src-legend">${joinHtml(mix.map((x,i)=>html`<span><i class="src-dot" style="background:${SRC_COLORS[i%SRC_COLORS.length]}"></i>${x.name} <b>${Math.round(pctOf(x.mb,total))}%</b></span>`),'')}</div>`
      : html`<div class="src-bar-head"><span>本月流量来源占比</span><span>暂无数据</span></div>`);
  }

  const rows=V.records.filter(r=>{
    if(ledgerScope==='month'&&!r.at.startsWith(V.month))return false;
    if(!recMatch(r))return false;
    if(sf&&r.src!==sf)return false;
    if(kf==='month'&&r.bucket!=='month')return false;
    if(kf==='pack'&&r.bucket!=='pack')return false;
    if(kf==='day'&&r.bucket!=='day')return false;
    if(kf==='fee'&&r.kind!=='fee')return false;
    if(kf==='big'&&!(r.mb>=1024||r.yuan>=1))return false;
    return true;
  });

  const hint=$('ledgerHint');
  const scopeTxt=ledgerScope==='month'?`仅本月 ${V.month}`:'近 600 条';

  if(ledgerMode==='group'){
    const map=new Map();
    rows.forEach(r=>{
      const key=`${r.at.slice(0,10)}|${r.phone}|${r.src}`;
      let g=map.get(key);
      if(!g){
        g={day:r.at.slice(5,10),phone:r.phone,src:r.src,items:new Map(),mb:0,yuan:0,hasMonth:false,hasBig:false};
        map.set(key,g);
      }
      g.mb+=r.mb;g.yuan+=r.yuan;
      if(r.bucket==='month')g.hasMonth=true;
      if(r.yuan>=1)g.hasBig=true;
      g.items.set(r.name,(g.items.get(r.name)||0)+1);
    });
    const groups=[...map.values()];
    if(hint){
      hint.textContent=`${scopeTxt} · 已按天+号+来源合并 · ${rows.length} 条发放合并为 ${groups.length} 组`;
    }
    setHtml(tb,html`<caption class="sr-only">到账台账（合并视图）：按天、号码与来源合并</caption>
      <thead><tr><th scope="col">日期</th><th scope="col">号码</th><th scope="col">来源</th><th scope="col">合并内容</th><th scope="col" class="num">小计</th></tr></thead>
      <tbody>${groups.length?joinHtml(groups.map(g=>{
        const sumTxt=[...g.items.entries()].map(([n,c])=>c>1?`${n} ×${c}`:n).join('、');
        const tot=[g.mb?mbPlain(g.mb):'',g.yuan?yuan(g.yuan):''].filter(Boolean).join(' + ');
        return html`<tr><td class="muted">${g.day}</td><td>${g.phone?mask(g.phone):'—'}</td><td>${g.src}</td>
          <td>${sumTxt} ${g.hasMonth?html`<span class="tag ok">含月包</span>`:''}${g.hasBig?html`<span class="tag gold">大额</span>`:''}</td>
          <td class="num"><span class="tag ok">${tot||'—'}</span></td></tr>`;
      }),''):html`<tr><td colspan="5" class="td-empty">无匹配记录</td></tr>`}</tbody>`);
  }else{
    if(hint){
      hint.textContent=`${scopeTxt} · 逐条明细 · 共 ${rows.length} 条发放`;
    }
    setHtml(tb,html`<caption class="sr-only">到账台账（逐条明细）：时间、号码、来源、奖品、分类与面额</caption>
      <thead><tr><th scope="col">时间</th><th scope="col">号码</th><th scope="col">来源</th><th scope="col">奖品</th><th scope="col">分类 / 形式</th><th scope="col" class="num">面额 / 流量</th></tr></thead>
      <tbody>${rows.length?joinHtml(rows.map(r=>html`<tr>
        <td class="muted">${r.at.slice(5)}</td><td>${r.phone?mask(r.phone):'—'}</td><td>${r.src}</td><td>${r.name}</td>
        <td>${bucketTag(r)} ${formTag(r)}</td>
        <td class="num"><span class="tag ok">${r.kind==='fee'?yuan(r.yuan):mbPlain(r.mb)}</span></td></tr>`),'')
        :html`<tr><td colspan="6" class="td-empty">无匹配记录</td></tr>`}</tbody>`);
  }
}

// ======================================================================
// 现在需要你做什么（带直达操作）
// ======================================================================
const SMS_TODO_MAX=3;    // 待办里最多摆几个续登按钮，号码多了只给数量提示
const SMS_NAMES_MAX=5;   // 文案里最多列几个号码

function nationalAccounts(){
  return ((store.state||{}).raw_accounts||[]).filter(a=>a&&a.plat==='qwhdhub'&&a.file);
}

function smsWho(a){
  if(!a)return '';
  if(typeof a.phone==='string'&&a.phone)return mask(a.phone);
  return String(a.key||a.file||'');
}

function smsNames(list){
  const head=list.slice(0,SMS_NAMES_MAX).map(smsWho).join('、');
  return list.length>SMS_NAMES_MAX?`${head} 等 ${list.length} 个`:head;
}

function smsLoginBtn(file,text,title){
  return html`<button type="button" class="btn sm subtle todo-act" data-nobusy data-act="open-sms-login" data-file="${file}"${title?html` title="${title}"`:''}>${text||'短信续登'}</button>`;
}

function smsTodoItem(list,lv,head,extra){
  const more=list.length>SMS_TODO_MAX?'，其余到下方「凭证与账号」逐个处理':'';
  return [lv,html`<b>${list.length} 个账号${head}</b>（${smsNames(list)}）—— ${extra}${more}`,
    joinHtml(list.slice(0,SMS_TODO_MAX).map(a=>smsLoginBtn(a.file)),'')];
}

export function renderTodo(){
  const STATE=store.state||{};
  const box=$('todoBox'); if(!box)return;
  const items=[];
  if(!(STATE.raw_accounts||[]).length)
    items.push(['bad',html`<b>还没有账号</b> → 先点右上角「新建账号」填手机号，再导入一次抓包文件`,
      html`<button type="button" class="btn sm subtle todo-act" data-nobusy data-act="nav-new-account">去新建账号</button>`]);
  // 全国票据不可用：过期 / 未配置都能直接短信续登（福建 BASS 随登录一起双出），不必重新抓包
  const nat=nationalAccounts();
  const qExpired=nat.filter(a=>tokState(a)==='expired');
  if(qExpired.length)items.push(smsTodoItem(qExpired,'bad','全国票据已过期','可直接短信续登，不必重新抓包'));
  const qEmpty=nat.filter(a=>tokState(a)==='empty');
  if(qEmpty.length)items.push(smsTodoItem(qEmpty,'warn','全国凭证未配置','短信登录可一次补齐全国 + 福建 BASS；首次录设备指纹仍需抓包导入'));
  const ss=STATE.seckill_sessions||[];
  const dead=ss.filter(x=>{const l=sessLeftMin(x);return l!=null&&l<=0;});
  if(dead.length)items.push(['warn',html`秒杀会话已过期（${joinHtml(dead.map(x=>mask(x.phone||'')||x.file),'、')}）—— 晨间一站式任务（11:40）会重建，前提是那一刻票据还活着`,
    html`<button type="button" class="btn sm todo-act" data-nobusy data-act="nav-to" data-p="activities" data-sub="seckill">查看秒杀页</button>`]);
  const frs=Object.entries(STATE.daily||{}).filter(([,v])=>v&&v.feed_reward);
  if(frs.length){
    const frBtn=frs.length===1
      ? html`<button type="button" class="btn sm subtle todo-act" data-act="bass-claim" data-key="${frs[0][0]}">立即领取</button>`
      : html`<button type="button" class="btn sm subtle todo-act" data-nobusy data-act="nav-to" data-p="activities" data-sub="daily">去活动中心领取</button>`;
    items.push(['warn',html`<b>投喂累计奖励可领未领</b>：${joinHtml(frs.map(([k,v])=>html`${k} ${v.feed_reward.fodder} 饲料（${v.feed_reward.expire} 过期）`),'、')} —— 当晚作废，可运行福建活动领取`,frBtn]);
  }
  const noSign=[];
  (STATE.accounts||[]).forEach(g=>Object.entries(g.plats||{}).forEach(([plat,a])=>{
    const st=a.stats||{};
    const signed=plat==='qwhdhub'?st.today_signed_qwhd:st.today_signed_bass;
    if(signed!==todayLocal())noSign.push(`${mask(g.phone)}（${PLAT_CN[plat]||plat}）`);
  }));
  if(noSign.length)items.push(['sub',html`今日还没签到：${joinHtml(noSign,'、')} —— 晨间一站式任务（11:40）会自动补，也可在下方卡片手动点`,
    html`<button type="button" class="btn sm subtle todo-act" data-act="run-all" data-platform="all">立即签到领福利</button>`]);
  const nx=(STATE.sched||[]).filter(x=>x.next&&x.name!=='MobileMailWatch')
    .sort((a,b)=>(a.next<b.next?-1:1))[0];
  if(nx)items.push(['acc',html`下一个自动任务：<b>${(STATE.sched_cn||{})[nx.kind]||nx.name}</b> ${nx.next}`,
    html`<button type="button" class="btn sm todo-act" data-nobusy data-act="nav-to" data-p="settings" data-sub="sched">查看任务</button>`]);
  const lvCls=items.some(x=>x[0]==='bad')?'lv-bad':(items.some(x=>x[0]==='warn')?'lv-warn':'lv-ok');
  const LV_CN={bad:'需立即处理',warn:'需注意',sub:'提示',acc:'提示'};
  setHtml(box,html`<div class="todo ${lvCls}"><div class="th">现在需要你做什么<span class="todo-cnt">${items.length} 项</span></div>${
    items.map(([lv,t,actHtml])=>html`<div class="it"><span class="dot lv-${lv}"></span><span class="sr-only">${LV_CN[lv]||''}：</span><span class="txt">${t}</span>${actHtml||''}</div>`)
  }</div>`);
}

// ---------------- 运行记录 & 效率 ----------------
export function renderEff(){
  const STATE=store.state||{};
  const e=STATE.eff||{}, mins=e.saved_min||0;
  setHtml('effbar',html`
    <div class="cell"><div class="k">累计运行</div><div class="v">${e.total_runs||0}<small> 次</small></div></div>
    <div class="cell"><div class="k">成功率</div><div class="v">${e.success_rate==null?'—':html`${e.success_rate}<small> %</small>`}</div></div>
    <div class="cell"><div class="k">机器工时</div><div class="v">${e.machine_sec>=3600?html`${(e.machine_sec/3600).toFixed(1)}<small> 小时</small>`:html`${Math.round((e.machine_sec||0)/60)}<small> 分钟</small>`}</div></div>
    <div class="cell"><div class="k">节省人工（估）</div><div class="v">${mins>=60?html`${(mins/60).toFixed(1)}<small> 小时</small>`:html`${mins}<small> 分钟</small>`}</div></div>`);
  $('effHint').textContent=`今日已运行 ${e.today_runs||0} 次 · 节省时间按人工每轮约 5 分钟估算`;
  const runs=e.recent||[];
  setHtml('runtab',runs.length
    ? html`<caption class="sr-only">运行记录：时间、任务、耗时与结果</caption><tr><th scope="col">时间</th><th scope="col">任务</th><th scope="col" class="num">耗时</th><th scope="col">结果</th></tr>${runs.map(r=>html`<tr>
        <td class="muted">${r.ts}</td><td>${r.label}</td>
        <td class="num">${r.sec>=60?Math.floor(r.sec/60)+'分'+Math.round(r.sec%60)+'秒':r.sec+'秒'}</td>
        <td class="${r.ok?'ok':(r.partial?'warn':'bad')}">${r.ok?'✓ 成功':(r.partial?`◐ 部分成功 ${r.partial[0]}/${r.partial[1]}`:'✗ 失败')}</td></tr>`)}`
    : html`<caption class="sr-only">运行记录：当前没有记录</caption><tr><td class="td-empty">暂无运行记录 — 跑一次签到或刷新状态后自动记录</td></tr>`);
}
