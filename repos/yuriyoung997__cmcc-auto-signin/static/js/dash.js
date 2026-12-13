import {
  $, store, PLAT_CN, html, joinHtml, setHtml, setHidden,
  mask, fy, awFmt, todayLocal, fmtNum, last7, sessLeftMin,
  tokState, tokenBadge, signedBadge, fillSelKV,
} from './core.js';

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
// 后端每项带 enabled（开发者用 CMCC_ENABLE_WIP 显式开启）：enabled=true 的功能视为已放开，
// 不再进「开发中」清单，对应的 data-wip 按钮由 applyWipLocks 自动解锁。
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

// ---------------- 环境栏 & 导航 / 福建子标签角标 ----------------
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
  const accts=STATE.raw_accounts||[];
  const hasEmpty=accts.some(a=>a.token_state==='empty');
  setNavBadge('token',hasEmpty?'bad':'',hasEmpty?'有账号凭证为空，请到「凭证与账号」导入抓包文件':'');

  const hasFr=Object.values(STATE.daily||{}).some(v=>v&&v.feed_reward);
  const hasDailyOpen=Object.values(STATE.daily||{}).some(v=>v&&v.sign&&v.sign.open&&!v.sign.today);
  const hasXbChest=Object.values(STATE.xunbao||{}).some(v=>v&&v.treasure_claim_required);
  const hasXxlReady=Object.values(STATE.xxl||{}).some(v=>v&&!v.reached_limit&&typeof v.stamina==='number'&&v.stamina>0);
  const bassTips=[];
  if(hasFr)bassTips.push('有投喂累计奖励待领');
  if(hasXbChest)bassTips.push('有寻宝宝箱待开');
  if(hasXxlReady)bassTips.push('消消乐有体力可跑');
  setNavBadge('bass',bassTips.length?'warn':'',bassTips.join(' · '));

  const btDaily=$('bt-dot-daily'), btPlay=$('bt-dot-play'), btXxl=$('bt-dot-xxl');
  setTabDot(btDaily,hasFr||hasDailyOpen,hasFr?'有投喂累计奖励待领':'今日签到还没做');
  setTabDot(btPlay,hasXbChest,'有寻宝宝箱待开');
  setTabDot(btXxl,hasXxlReady,'消消乐有体力可跑');

  const ss=STATE.seckill_sessions||[];
  const hasDeadSess=ss.some(x=>{const l=sessLeftMin(x);return l!=null&&l<=0;});
  setNavBadge('seckill',hasDeadSess?'warn':'',hasDeadSess?'秒杀活动会话已过期，重新执行全国签到即可重建':'');

  const sch=STATE.sched||[];
  const hasFail=sch.some(x=>x.code!=null&&x.code!==0&&x.code!==267011&&x.code!==267009&&x.code!==267014&&x.code!==267010);
  const noSched=(STATE.sched_read_ok===true&&sch.length===0);
  setNavBadge('sched',hasFail?'bad':(noSched?'warn':''),hasFail?'有计划任务上次执行失败，请点「看日志」排查':(noSched?'尚未配置计划任务，请到「定时任务」一键配置':''));

  const running=!!((STATE.task&&STATE.task.running)||store.lastRunning);
  setNavBadge('logs',running?'run':'',running?'正在输出实时日志':'');
}

// ---------------- 总览：现在需要你做什么（带直达操作） ----------------
export function renderTodo(){
  const STATE=store.state||{};
  const box=$('todoBox'); if(!box)return;
  const items=[];
  if(!(STATE.raw_accounts||[]).length)
    items.push(['bad',html`<b>还没有账号</b> → 去「凭证与账号」点「新建账号」填手机号，再导入一次抓包文件`,
      html`<button type="button" class="btn sm subtle todo-act" data-nobusy data-act="nav-new-account">去新建账号</button>`]);
  const ss=STATE.seckill_sessions||[];
  const dead=ss.filter(x=>{const l=sessLeftMin(x);return l!=null&&l<=0;});
  if(dead.length)items.push(['warn',html`秒杀会话已过期（${joinHtml(dead.map(x=>mask(x.phone||'')||x.file),'、')}）—— 晨间一站式任务（11:40）会重建，前提是那一刻票据还活着`,
    html`<button type="button" class="btn sm todo-act" data-nobusy data-act="nav-to" data-p="seckill">查看秒杀页</button>`]);
  const frs=Object.entries(STATE.daily||{}).filter(([,v])=>v&&v.feed_reward);
  if(frs.length){
    const frBtn=frs.length===1
      ? html`<button type="button" class="btn sm subtle todo-act" data-act="bass-claim" data-key="${frs[0][0]}">立即领取</button>`
      : html`<button type="button" class="btn sm subtle todo-act" data-nobusy data-act="nav-to" data-p="bass">去福建活动领取</button>`;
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
    html`<button type="button" class="btn sm todo-act" data-nobusy data-act="nav-to" data-p="sched">查看任务</button>`]);
  const lvCls=items.some(x=>x[0]==='bad')?'lv-bad':(items.some(x=>x[0]==='warn')?'lv-warn':'lv-ok');
  const LV_CN={bad:'需立即处理',warn:'需注意',sub:'提示',acc:'提示'};
  setHtml(box,html`<div class="todo ${lvCls}"><div class="th">现在需要你做什么<span class="todo-cnt">${items.length} 项</span></div>${
    items.map(([lv,t,actHtml])=>html`<div class="it"><span class="dot lv-${lv}"></span><span class="sr-only">${LV_CN[lv]||''}：</span><span class="txt">${t}</span>${actHtml||''}</div>`)
  }</div>`);
}

// ---------------- 总览：KPI + 双平台账号卡片 ----------------
export function renderKpiAndCards(){
  const STATE=store.state||{};
  const S=STATE.stats||{}, accts=STATE.raw_accounts||[], aw=STATE.awards||{};
  let okTok=0,flowM=0;
  const days={};
  accts.forEach(a=>{const s=a.stats||S[a.stats_key||(a.plat+':'+a.key)]||S[a.key]||{};
    flowM+=s.flow_mb_month||0;
    if(tokState(a,s)==='ok')okTok++;
    (s.history||[]).forEach(h=>{days[h.date]=Math.max(days[h.date]||0,h.flow_mb||0);});});
  // 并入到账台账按日流量（含转盘/寻宝/领奖），取较大值避免重复叠加也不漏抽奖
  Object.values(aw.by_day||{}).forEach(map=>{
    Object.keys(map||{}).forEach(d=>{days[d]=Math.max(days[d]||0,map[d]||0);});
  });
  const dks=Object.keys(days).sort().slice(-7);
  const spark=(map,keys,colorVar)=>{const vals=keys.map(d=>map[d]||0);
    if(vals.length<2||!vals.some(v=>v>0))return '';
    const mx=Math.max(...vals),n=vals.length;
    const ptsArr=vals.map((v,i)=>`${(i*100/(n-1)).toFixed(1)},${(24-21*v/mx).toFixed(1)}`);
    const pts=ptsArr.join(' ');
    const area=`0,27 ${pts} 100,27`;
    return html`<svg class="spark" viewBox="0 0 100 28" preserveAspectRatio="none" aria-hidden="true"><polygon class="spark-area" fill="var(--${colorVar})" points="${area}"/><polyline points="${pts}"/></svg>`;};
  const spF=spark(days,dks,'acc');
  const awFlowM=((aw.month)||{}).flow_mb||0;
  const flowMShow=Math.max(flowM,awFlowM);
  const awMonth=(aw.month||{});
  const feeM=awMonth.fee_count||0;
  const feeYuan=awMonth.fee_yuan||0;
  const feeAll=aw.fee_total||0;
  const feeYuanAll=aw.fee_yuan_total||0;
  const feeDay=aw.fee_day||{};
  const fdk=Object.keys(feeDay).sort().slice(-7);
  const spFee=spark(feeDay,fdk,'ok');
  // 本日已得：单独做成和「本月已得」一样的卡片，放在隔壁一一对应
  const awToday=((STATE.awards||{}).today)||{};
  const dayFlow=awToday.flow_mb||0;
  const dayFee=awToday.fee_yuan||0, dayFeeCnt=awToday.fee_count||0;
  // 日均按本月已过天数算（话费券是零星几张，日均没有参考价值，只给流量算）
  const avgFlowTxt=awFmt(flowMShow/Math.max(1,new Date().getDate()));
  const noAcct=!accts.length;
  setHtml('sumbar',html`
    <div class="kpi kpi-flow" title="签到 / 领奖 / 转盘合计（付费流量包不计入）"><div class="k">本月已得流量</div><div class="v">${flowMShow>=1024?html`${(flowMShow/1024).toFixed(2)}<small>GB</small>`:html`${flowMShow.toFixed(0)}<small>MB</small>`}</div><div class="c">签到 / 领奖 / 转盘合计 · 日均 ${avgFlowTxt}</div>${spF}</div>
    <div class="kpi kpi-flow" title="今天到手的流量，含签到 / 领奖 / 转盘"><div class="k">本日已得流量</div><div class="v">${dayFlow>=1024?html`${(dayFlow/1024).toFixed(2)}<small>GB</small>`:html`${dayFlow.toFixed(0)}<small>MB</small>`}</div><div class="c">今天到手（含抽奖）</div></div>
    <div class="kpi kpi-fee" title="无门槛话费券合计，话费手气红包不计入"><div class="k">本月已得话费</div><div class="v">${fy(feeYuan)}<small>元</small></div><div class="c">共 ${feeM} 张 · 历史 ${feeAll} 张 / ¥${fy(feeYuanAll)}</div>${spFee}</div>
    <div class="kpi kpi-fee" title="今天无门槛话费券合计，话费手气红包不计入"><div class="k">本日已得话费</div><div class="v">${fy(dayFee)}<small>元</small></div><div class="c">今日共 ${dayFeeCnt} 张无门槛券</div></div>
    <div class="kpi kpi-sys"><div class="k">凭证可用</div><div class="v">${okTok}<small>/ ${accts.length} 份</small></div><div class="c">${noAcct?'还没有账号，先到「凭证与账号」新建':'每号两份（全国 + 福建）· 过期需重新抓包导入'}</div></div>`);
  // 运行记录统计条（分组渲染账号卡）
  setHtml('cards',(STATE.accounts||[]).map(g=>{
    const platEntries=Object.entries(g.plats||{});
    let qSigned=false, bSigned=false, okCount=0;
    const plats=platEntries.map(([plat,a])=>{
      const s=a.stats||{};
      const isQ=plat==='qwhdhub';
      const tkState=tokState(a,s);
      if(tkState==='ok')okCount++;
      const sDate=isQ?s.today_signed_qwhd:s.today_signed_bass;
      if(sDate===todayLocal()){if(isQ)qSigned=true;else bSigned=true;}
      const hmap={}; (s.history||[]).forEach(h=>{hmap[h.date]={...h};});
      const tail=(a.phone||'').slice(-4);
      const awP=((aw.by_plat||{})[tail]||{})[plat]||{};
      const awD=((aw.by_day_plat||{})[tail]||{})[plat]||{};
      const awFD=((aw.fee_day_plat||{})[tail]||{})[plat]||{};
      Object.keys(awD).forEach(d=>{
        const row=hmap[d]||{date:d,flow_mb:0,tasks:0,feeds:0};
        row.flow_mb=Math.max(row.flow_mb||0,awD[d]||0);
        hmap[d]=row;});
      Object.keys(awFD).forEach(d=>{
        const row=hmap[d]||{date:d,flow_mb:0,tasks:0,feeds:0};
        row.fee_yuan=Math.max(row.fee_yuan||0,awFD[d]||0);
        hmap[d]=row;});
      const hist=last7(hmap);
      const hasData=hist.some(h=>(h.flow_mb||0)>0||(h.fee_yuan||0)>0);
      const maxF=Math.max(1,...hist.map(h=>h.flow_mb||0));
      const bars=hist.map(h=>{
        const f=h.flow_mb||0, fee=h.fee_yuan||0;
        const hgt=f>0?Math.max(10,(f/maxF)*100):(fee>0?45:0);
        const parts=[];
        if(f)parts.push(f+'MB');
        if(fee)parts.push('¥'+fy(fee));
        const tip=`${h.date.slice(5)} · ${parts.length?parts.join(' · '):'无记录'}`;
        const cls=(f>0||fee>0)?'bar':'bar off';
        return html`<div class="${cls}" role="img" tabindex="0" aria-label="${tip}" style="height:${hgt}%"><span class="tip">${tip}</span></div>`;
      });
      const dates=hist.map(h=>html`<span>${h.date.slice(8)}</span>`);
      return html`<div class="plat">
        <div class="pt">${isQ?'全国签到':'福建活动'} ${tokenBadge(tkState)}
          ${signedBadge(sDate)}
          <span class="stamp" title="这些数字是上次运行脚本时记下的，不是实时值">数据截至 ${s.last_run||'从未运行'}</span></div>
        <div class="stats">
          ${isQ?html`
          <div class="stat"><div class="k">本月已得</div><div class="v">${awFmt(Math.max(s.flow_mb_month||0,awP.flow_mb||0))}<small class="sum">签到 / 秒杀</small></div></div>
          <div class="stat"><div class="k">本月话费</div><div class="v">¥${fy(awP.fee_yuan||0)}<small class="sum">${awP.fee_count||0} 张无门槛券</small></div></div>
          <div class="stat"><div class="k">连签天数</div><div class="v">${fmtNum(s.sign_days)}</div></div>
          <div class="stat"><div class="k">最近奖品</div><div class="v wrap">${s.last_reward||'—'}</div></div>`
          :html`
          <div class="stat"><div class="k">本月已得</div><div class="v">${awFmt(awP.flow_mb||0)}<small class="sum">${awP.fee_count?`¥${fy(awP.fee_yuan)} · ${awP.fee_count} 张券`:'养成 / 转盘 / 寻宝'}</small></div></div>
          <div class="stat"><div class="k">饲料余额</div><div class="v y">${fmtNum(s.fodder)}</div></div>
          <div class="stat"><div class="k">流量可兑</div><div class="v">${s.fb_exchange||'—'}</div></div>
          <div class="stat"><div class="k">阶段进度</div><div class="v wrap">${s.stage||'—'}</div></div>`}
        </div>
        <div class="acts">
          ${isQ?html`<button type="button" class="btn sm subtle" data-act="qwhd-run" data-key="${a.key}">签到</button>
            <button type="button" class="btn sm" data-act="qwhd-run" data-key="${a.key}" data-dry="1">只读检查</button>
            <button type="button" class="btn sm" data-act="qwhd-run" data-key="${a.key}" data-claim="1">签到+领奖</button>
            <button type="button" class="btn sm" data-act="voucher-run" data-key="${a.key}" title="领券中心：按开放时间领未领的免费券">领券</button>`
           :html`<button type="button" class="btn sm subtle" data-act="bass-card-run" data-key="${a.key}" title="养成游戏签到，奖励饲料（600→900→1200g 累进），不是流量">签到领饲料</button>
            <button type="button" class="btn sm" data-act="bass-card-run" data-key="${a.key}" data-dry="1">只读检查</button>
            <button type="button" class="btn sm" data-act="bass-card-run" data-key="${a.key}" data-claim="1" data-roll="1">领奖+骰子</button>`}
        </div>
        ${hist.length&&hasData?html`<div class="hist"><div class="t">近 7 天记录（流量 / 话费）</div><div class="bars" role="group" aria-label="近 7 天流量与话费记录">${bars}</div><div class="bardates" aria-hidden="true">${dates}</div></div>`:html`<div class="hist"><div class="t">近 7 天</div><div class="empty">暂无记录</div></div>`}
      </div>`;
    });
    const totalP=platEntries.length;
    const headBadges=[
      totalP?html`<span class="badge ${okCount===totalP?'ok':(okCount>0?'warn':'bad')}">${okCount}/${totalP} 凭证就绪</span>`:'',
      (qSigned||bSigned)?html`<span class="badge signed">今日已有签到</span>`:''
    ];
    return html`<div class="acct">
      <div class="acct-head"><span class="phone" title="${g.phone}">${mask(g.phone)}</span><div class="acct-meta">${headBadges}</div></div>
      <div class="acct-body">${plats.length?plats:html`<div class="plat"><div class="empty">未配置任何平台，请到「凭证与账号」新建账号并导入抓包文件</div></div>`}</div>
    </div>`;
  }));
  // 开发中清单与总览同属一页，挂在这一片里渲染，省得再动 app.js 的切片表
  renderWipPanel();
}

// ---------------- 总览：到账台账折叠 / 筛选 ----------------
export const AW_PAGE=8;          // 默认只显示最近 8 条，避免台账占满首屏
let awExpanded=false;
export function onAwFilter(){awExpanded=false;renderAwTable();}
export function toggleAwAll(){awExpanded=!awExpanded;renderAwTable();}

export function renderAwSection(){
  const STATE=store.state||{};
  const aw=STATE.awards||{}, awT=aw.today||{};
  // 本月口径已在顶部 KPI；这里只留今日，避免同一屏重复两遍
  if($('awSum'))setHtml('awSum',html`
    <div class="cell"><div class="k">今日已得流量</div><div class="v">${awFmt(awT.flow_mb||0)}</div></div>
    <div class="cell"><div class="k">今日已得话费</div><div class="v">¥${fy(awT.fee_yuan)}<small> · ${awT.fee_count||0} 张</small></div></div>`);
  renderAwFilters();
  renderAwTable();
}

export function renderAwFilters(){
  const STATE=store.state||{};
  const rows=((STATE.awards||{}).recent)||[];
  const phones=[...new Set(rows.map(r=>r.account).filter(Boolean))];
  const sources=[...new Set(rows.map(r=>r.source).filter(Boolean))];
  fillSelKV('awAcct',[{v:'',t:'全部号码'}].concat(phones.map(a=>({v:a,t:mask(a)}))));
  fillSelKV('awSource',[{v:'',t:'全部来源'}].concat(sources.map(s=>({v:s,t:s}))));
}

export function renderAwTable(){
  const STATE=store.state||{};
  const tb=$('awTab');if(!tb)return;
  const ac=$('awAcct'), sc=$('awSource');
  const af=ac?ac.value:'', sf=sc?sc.value:'';
  const aw=STATE.awards||{};
  const rawRows=(aw.recent)||[];
  const allTotal=rawRows.length;
  let rows=rawRows.slice();
  if(af)rows=rows.filter(r=>(r.account||'')===af);
  if(sf)rows=rows.filter(r=>(r.source||'')===sf);
  const total=rows.length;
  const shown=awExpanded?rows:rows.slice(0,AW_PAGE);
  setHtml(tb,shown.length
    ? html`<caption class="sr-only">到账台账：到手时间、号码、来源、到手内容、面额与折合流量</caption><tr><th scope="col">到手时间</th><th scope="col">号码</th><th scope="col">来源</th><th scope="col">到手内容</th><th scope="col" class="num">面额</th><th scope="col" class="num">折合流量</th></tr>${
        shown.map(r=>html`<tr>
          <td class="muted">${(r.at||'').slice(5,16)}</td>
          <td>${r.account?mask(r.account):'—'}</td>
          <td title="${r.source||''}">${r.source||''}</td>
          <td>${r.name||''}${r.kind==='fee'?html` <span class="tag">话费券</span>`:''}</td>
          <td class="num">${(r.yuan||0)>0?'¥'+fy(r.yuan):'—'}</td>
          <td class="num">${(r.size_mb||0)>0?awFmt(r.size_mb):'—'}</td></tr>`)
      }`
    : html`<caption class="sr-only">到账台账：当前没有可显示的记录</caption><tr><td colspan="6" class="td-empty">${allTotal?'当前筛选没有记录（可重置上方下拉框查看全部）':'还没有到账记录 —— 领到流量或券会自动出现在这里'}</td></tr>`);
  const btn=$('awMoreBtn');
  if(btn){btn.textContent=awExpanded?'收起':'展开全部';setHidden(btn,total<=AW_PAGE);}
  const hint=$('awHint');
  if(hint){
    const recTotal=aw.recent_total||allTotal;
    const capNote=(recTotal>allTotal)?`（共 ${recTotal} 条，仅展示最近 ${allTotal} 条）`:'';
    hint.textContent=(total>AW_PAGE?`最近 ${shown.length} / ${total} 条`:`共 ${total} 条`)+capNote;
  }
}

// ---------------- 总览：运行记录 & 效率 ----------------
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
