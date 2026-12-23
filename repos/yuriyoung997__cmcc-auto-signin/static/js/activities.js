import {
  $, V, store, PLAT_CN, html, setHtml, setHidden,
  mask, ymd, todayLocal, sessLeftMin, tokState, tokenBadge,
  fillSelKV, openModal, closeModal, act, cf, toast, hooks,
} from './core.js';

// ---------------- 下拉框 & 饲料实时提示 ----------------
export function renderSelects(){
  const STATE=store.state||{};
  const accts=STATE.raw_accounts||[];
  const bassItems=accts.filter(a=>a.plat==='BASS').map(a=>({v:a.file,t:`${a.key} · ${mask(a.phone)}`}));
  fillSelKV('xxlFile',bassItems);
  fillSelKV('bassRunKey',accts.filter(a=>a.plat==='BASS').map(a=>({v:a.key,t:`${a.key} · ${mask(a.phone)}`})));
  const qItems=accts.filter(a=>a.plat==='qwhdhub').map(a=>({v:a.file,t:`${a.key} · ${mask(a.phone)}`}));
  fillSelKV('skFile',qItems);
  fillSelKV('gmFile',qItems);
  const hk=$('harKey');
  if(hk){
    const cur=hk.value, seen=new Set();
    const opts=accts.filter(a=>{if(!a.phone||seen.has(a.phone))return false;seen.add(a.phone);return true;})
      .map(a=>html`<option value="${a.key}">${a.key} · ${mask(a.phone)}</option>`);
    setHtml(hk,html`<option value="">自动识别（按文件里的号码）</option>${opts}`);
    if(Array.from(hk.options).some(o=>o.value===cur))hk.value=cur;
  }
  fillSmsTarget();
  updateBassFodder();
}

export function updateBassFodder(){
  const STATE=store.state;
  const bf=$('bFodder');if(!bf||!STATE)return;
  const bs=$('bassRunKey'), k=bs?bs.value:'';
  const a=(STATE.raw_accounts||[]).find(x=>x.plat==='BASS'&&x.key===k);
  const st=(a&&a.stats)||(STATE.stats||{})['BASS:'+k]||(STATE.stats||{})[k]||{};
  bf.textContent=st.fodder!=null?(`当前 ${st.fodder}g`+(st.stage?` · ${st.stage}`:'')):'';
}

// ---------------- 弹层内错误槽（错误条不再被遮罩挡在 #errBox 后面） ----------------
export function clearModalErr(){
  const b=$('mErr'); if(!b)return;
  b.classList.remove('on');setHtml(b,'');
}
export function showModalErr(msg){
  const b=$('mErr'); if(!b)return;
  setHtml(b,msg||'操作失败，请稍后重试或到「日志」页查看详情');
  b.classList.add('on');
}

// ---------------- 账号管理（按手机号聚合的双槽视图 / 新建 / 改手机号 / 单账号推送） ----------------
// 设备元数据（device_group / device_model / xk_shared_with）由后端下发；没有就明说「待同步」，
// 绝不凭空编造设备号或共享组。
export function deviceMetaOf(a,accts){
  if(!a)return null;
  const group=(a.device_group!=null&&String(a.device_group)!=='')?String(a.device_group):'';
  const model=a.device_model?String(a.device_model):'';
  const byKey=new Map();
  (accts||[]).forEach(x=>{if(x&&x.key)byKey.set(String(x.key),x);});
  const sharedSet=new Set();
  const addPeer=raw=>{
    const s=String(raw==null?'':raw).trim();
    if(!s)return;
    // 后端 xk_shared_with 给的是 key（如 "5056"），统一解析为 phone || key 再去重
    const hit=byKey.get(s);
    const canon=hit?(hit.phone||hit.key):s;
    if(a.phone&&canon===a.phone)return;
    if(a.key&&canon===a.key)return;
    if(hit&&a.phone&&hit.phone===a.phone)return;
    sharedSet.add(canon);
  };
  const xk=a.xk_shared_with;
  if(Array.isArray(xk))xk.forEach(addPeer);
  else if(typeof xk==='string'&&xk.trim())addPeer(xk);
  if(group){
    (accts||[]).forEach(x=>{
      if(x===a)return;
      if(x.device_group!=null&&String(x.device_group)===group){
        addPeer(x.phone||x.key);
      }
    });
  }
  const others=Array.from(sharedSet);
  if(!group&&!model&&!others.length)return null;
  return {group,model,shared:others};
}

function devTag(dev){
  if(!dev)return '';
  const model=dev.model?html` · ${dev.model}`:'';
  return dev.shared.length
    ? html`<span class="dev-tag shared" title="与其它号码共用设备指纹 / xk，短信登录可能互踢">⚠ 共用设备${model}</span>`
    : html`<span class="dev-tag solo" title="该号码的设备指纹未被其它号码共用">✓ 独立设备${model}</span>`;
}

// 按手机号聚合；没填手机号的按配置文件 / key 兜底，保证一行都不丢。
function groupAccounts(accts){
  const groups=new Map();
  (accts||[]).forEach(a=>{
    const id=a.phone?('p:'+a.phone):('f:'+(a.file||a.key));
    let g=groups.get(id);
    if(!g){g={id,phone:a.phone||'',members:[],q:null,b:null};groups.set(id,g);}
    g.members.push(a);
    if(a.plat==='qwhdhub'&&!g.q)g.q=a;
    if(a.plat==='BASS'&&!g.b)g.b=a;
  });
  return Array.from(groups.values());
}

function notifyBadge(a){
  return (a.has_bark||a.has_sendkey||a.has_pushplus)
    ? html`<span class="badge ok">推送已配置</span>` : html`<span class="badge na">推送未配置</span>`;
}

function typeBadge(a){
  return a.account_type==='global'
    ? html`<span class="badge go" title="中国移动全球通">全球通</span>`
    : html`<span class="badge na">普通</span>`;
}

// 地区来自抓包导入（App 自己发的登录请求）；没识别就明说，不猜
function regionBadge(a){
  const local=(a.regional_activities||[]).join('、');
  return a.region
    ? html`<span class="meta-item col-region" title="${local?'本地活动：'+local:'暂无本地专属活动'}">${a.region}</span>`
    : html`<span class="badge na col-region" title="导入一次抓包即可自动识别省份和地市">地区未识别</span>`;
}

function credCell(a,opts){
  opts=opts||{};
  if(!a){
    return html`<td class="col-cred" data-label="${opts.label||''}"><div class="cred-cell is-empty">
      <div class="cred-info"><div class="cred-top"><span class="badge na">未配置</span></div>
      <div class="cred-sub">${opts.emptyHint||''}</div></div></div></td>`;
  }
  const st=tokState(a);
  const tone=st==='ok'?'ok':(st==='expired'?'bad':(st==='stale'?'warn':''));
  const last=(a.stats&&a.stats.last_run)?String(a.stats.last_run):'';
  return html`<td class="col-cred" data-label="${opts.label||''}"><div class="cred-cell ${tone}">
    <div class="cred-info">
      <div class="cred-top">${tokenBadge(st)}${typeBadge(a)}</div>
      <div class="cred-sub"><code>${a.file}</code>${last?html` · 上次运行 ${last}`:''}</div>
      <div class="cred-top">${notifyBadge(a)}</div>
    </div>
    <div class="cred-ops">${opts.buttons||''}</div>
  </div></td>`;
}

export function renderAccounts(){
  const STATE=store.state||{};
  const box=$('acctBox'); if(!box)return;
  const accts=STATE.raw_accounts||[];
  renderCredStrip();
  const note=$('acctNote');
  if(!accts.length){
    setHtml(box,html`<div class="empty">还没有账号。点工作台右上角「新建账号」填手机号，再导入一次抓包文件即可。</div>`);
    if(note)setHidden(note,true);
    return;
  }
  const groups=groupAccounts(accts);
  const rows=groups.map(g=>{
    const primary=g.q||g.b;
    const dev=deviceMetaOf(primary,accts);
    const reg=regionBadge(primary);
    const qBtns=g.q?html`<button type="button" class="btn sm subtle" data-nobusy data-act="open-sms-login" data-file="${g.q.file}" title="一次登录双出：同时刷新全国票据与福建 BASS">短信续登（双出）</button>`:'';
    const bBtns=g.b&&g.q
      ? html`<button type="button" class="btn sm" data-nobusy data-act="edit-account" data-file="${g.b.file}">编辑</button>
         <button type="button" class="btn sm danger" data-nobusy data-act="delete-account" data-file="${g.b.file}">删除</button>`
      : '';
    return html`<tr>
      <td class="acct-id" data-label="号码">
        <div class="ph">${g.phone?mask(g.phone):'（未填手机号）'}</div>
        <div class="meta">${reg}${devTag(dev)}</div>
        <div class="acct-ops">
          <button type="button" class="btn sm" data-nobusy data-act="edit-account" data-file="${primary.file}">编辑</button>
          <button type="button" class="btn sm danger" data-nobusy data-act="delete-account" data-file="${primary.file}">删除</button>
        </div>
      </td>
      ${credCell(g.q,{label:'全国票据 (app_token)',buttons:qBtns,
        emptyHint:'该号码还没有全国签到配置，需先用 HAR 导入'})}
      ${credCell(g.b,{label:'福建活动 (BASS)',buttons:bBtns,
        emptyHint:'还没有福建活动配置；短信登录后可一并换出 BASS 票'})}
    </tr>`;
  });
  setHtml(box,html`<div class="tablewrap" tabindex="0" role="region" aria-label="账号列表"><table class="accttab">
    <caption class="sr-only">账号列表：按手机号聚合，每行显示号码、地区、设备指纹，以及全国票据与福建 BASS 两格凭证和操作</caption>
    <thead><tr>
      <th scope="col" class="col-id">号码 / 地区 / 设备</th>
      <th scope="col">全国票据（app_token）· 可短信续登</th>
      <th scope="col">福建活动（BASS）· 随短信登录双出</th>
    </tr></thead><tbody>${rows}</tbody></table></div>`);

  // 同设备互踢提醒：只在后端真的下发了设备分组时显示，不凭印象编
  const shared=groups.map(g=>deviceMetaOf(g.q||g.b,accts)).filter(d=>d&&d.shared.length);
  if(note){
    if(shared.length){
      const who=Array.from(new Set([].concat(...shared.map(d=>d.shared)))).map(p=>mask(String(p))).join(' / ');
      setHtml(note,html`<span>⚠</span><span><b>同设备互踢提示：</b>${who} 与当前号码共用设备指纹${shared[0].model?html`（${shared[0].model}）`:''}。短信登录是真实登录（非续期），在同一设备上登录新号可能顶掉对方现有会话；需要长期并存请分别从独立设备导入一次 HAR。</span>`);
      setHidden(note,false);
    }else setHidden(note,true);
  }
}

// 顶部 3 格态势条：全国票据 / 福建 BASS / 设备分组。全部按 raw_accounts 现算，不编造。
export function renderCredStrip(){
  const box=$('credStrip'); if(!box)return;
  const accts=(store.state||{}).raw_accounts||[];
  const q=accts.filter(a=>a.plat==='qwhdhub');
  const b=accts.filter(a=>a.plat==='BASS');
  const cnt=(list,st)=>list.filter(a=>tokState(a)===st).length;
  const parts=(list)=>[['有效',cnt(list,'ok')],['已过期',cnt(list,'expired')],['待复验',cnt(list,'stale')],
    ['未配置',cnt(list,'empty')],['未校验',cnt(list,'unchecked')]].filter(x=>x[1]>0)
    .map(x=>`${x[0]} ${x[1]}`).join(' · ')||'—';
  const metas=accts.map(a=>deviceMetaOf(a,accts)).filter(Boolean);
  let devCell;
  if(!metas.length){
    devCell=html`<div class="cstat">
      <div class="k"><span>设备指纹分组（xk）</span><span class="badge na">设备分组待同步</span></div>
      <div class="v">待同步</div>
      <div class="c">后端尚未下发设备分组（device_group / xk_shared_with），暂时无法判断哪些号码共用设备、短信登录会不会互踢。</div>
    </div>`;
  }else{
    const groups=new Set(metas.map(m=>m.group).filter(Boolean));
    const sharedPhones=new Set();
    metas.forEach(m=>m.shared.forEach(p=>sharedPhones.add(p)));
    const warn=sharedPhones.size>0;
    devCell=html`<div class="cstat${warn?' is-warn':''}">
      <div class="k"><span>设备指纹分组（xk）</span>${warn?html`<span class="badge warn">⚠ 存在同设备</span>`:html`<span class="badge ok">全部独立</span>`}</div>
      <div class="v">${groups.size?groups.size:'—'}<small>组设备${sharedPhones.size?` · ${sharedPhones.size} 个号码共用`:''}</small></div>
      <div class="c">${warn?'共用设备指纹的号码同时短信登录会互踢，先确认再登。':'已下发的设备分组里没有发现共用。'}</div>
    </div>`;
  }
  setHtml(box,html`
    <div class="cstat">
      <div class="k"><span>全国票据（app_token）</span><span class="badge signed">支持短信续登</span></div>
      <div class="v">${cnt(q,'ok')}<small>/ ${q.length} 份有效</small></div>
      <div class="c">${parts(q)}</div>
    </div>
    <div class="cstat">
      <div class="k"><span>福建活动（BASS）</span><span class="badge signed">短信登录可双出</span></div>
      <div class="v">${cnt(b,'ok')}<small>/ ${b.length} 份有效</small></div>
      <div class="c">${parts(b)}；登录成功后的新鲜窗口内换票并写入 configs_fj/，过期需重登。</div>
    </div>
    ${devCell}`);
}

// 删除账号：二次确认，删完刷新状态（历史到账台账保留，见后端 account_delete）
export function deleteAccount(file){
  const a=(store.state?.raw_accounts||[]).find(x=>x.file===file);
  const who=a&&a.phone?mask(a.phone):file;
  cf(`确定删除账号 ${who}（${file}）吗？\n\n将删除配置文件、凭证状态与死号标记；历史到账台账保留。此操作不可撤销。`,
     ()=>{
       act({action:'account_delete',file:file}).then(r=>{
         if(r&&r.ok){toast('已删除 '+file);}
       });
     },{okText:'确认删除',danger:true});
}

export function openNewAccount(){
  clearModalErr();
  openModal('新建账号',html`
    <div class="infobox">先建一份空配置，再导入抓包文件，凭证会自动填进去。文件名默认用手机号尾号，方便认。账号类型只决定它属不属于全球通：普通账号一律不跑全球通任务，全球通任务入口本身还在开发中，暂时不能执行。</div>
    <div class="frow"><label for="naPlat">平台</label>
      <select class="inp inp-md" id="naPlat">
        <option value="qwhdhub">全国签到（签到领流量）</option>
        <option value="BASS">福建活动（养成游戏）</option>
      </select></div>
    <div class="frow"><label for="naType">账号类型</label><select class="inp inp-md" id="naType"><option value="normal">普通账号</option><option value="global">全球通</option></select></div>
    <div class="frow"><label for="naPhone">手机号</label><input class="inp inp-md" id="naPhone" placeholder="11 位手机号"></div>
    <div class="frow"><label for="naName">文件名</label><input class="inp inp-md" id="naName" placeholder="留空则用尾号，如 3239"></div>
    <div class="frow mt-12"><button type="button" class="btn pri" data-act="save-new-account">创建</button>
      <button type="button" class="btn" data-act="close-modal">取消</button></div>`);
}
export async function saveNewAccount(){
  const r=await act({action:'account_new',plat:V('naPlat'),phone:V('naPhone'),name:V('naName'),account_type:V('naType')});
  if(r&&r.ok)closeModal();
  else showModalErr(r&&r.err);
}

export function editAccount(file){
  const STATE=store.state||{};
  const a=(STATE.raw_accounts||[]).find(x=>x.file===file)||{};
  clearModalErr();
  openModal('编辑账号 · '+file,html`
    <div class="infobox">手机号用于把抓包文件里的凭证归到正确的号上。推送配好后，任一账号失败会通知到手机。<b>推送框留空 = 不修改</b>；要清除请点「清除推送配置」。</div>
    <div class="frow"><label for="eaType">账号类型</label><select class="inp inp-md" id="eaType"><option value="normal" ${a.account_type!=='global'?'selected':''}>普通账号</option><option value="global" ${a.account_type==='global'?'selected':''}>全球通</option></select></div>
    <div class="frow"><label for="eaPhone">手机号</label><input class="inp inp-md" id="eaPhone" value="${a.phone||''}"></div>
    <div class="frow"><label for="eaBark">Bark 地址</label><input class="inp inp-lg" id="eaBark"
      placeholder="${a.has_bark?'已配置（留空则不修改）':'https://api.day.app/你的key'}"></div>
    <div class="frow"><label for="eaKey">Server酱</label><input class="inp inp-lg" id="eaKey"
      placeholder="${a.has_sendkey?'已配置（留空则不修改）':'SendKey'}"></div>
    <div class="frow"><label for="eaPushplus">PushPlus</label><input class="inp inp-lg" id="eaPushplus"
      placeholder="${a.has_pushplus?'已配置（留空则不修改）':'32 位十六进制令牌'}"></div>
    <div class="frow mt-12"><button type="button" class="btn pri" data-act="save-account" data-file="${file}">保存</button>
      <button type="button" class="btn" data-act="close-modal">取消</button>
      ${(a.has_bark||a.has_sendkey||a.has_pushplus)?html`<button type="button" class="btn danger" data-act="clear-notify" data-file="${file}">清除推送配置</button>`:''}</div>`);
}
export async function saveAccount(file){
  const body={action:'account_save',file:file,phone:V('eaPhone'),account_type:V('eaType')};
  if(V('eaBark'))body.bark_url=V('eaBark');
  if(V('eaKey'))body.serverchan_sendkey=V('eaKey');
  if(V('eaPushplus'))body.pushplus_token=V('eaPushplus');
  const r=await act(body);
  if(r&&r.ok)closeModal();
  else showModalErr(r&&r.err);
}
export async function clearNotify(file){
  const r=await act({action:'account_save',file:file,bark_url:'',serverchan_sendkey:'',pushplus_token:''});
  if(r&&r.ok)closeModal();
  else showModalErr(r&&r.err);
}

// ---------------- 短信验证码登录（一次双出：全国 app_token + 福建 BASS bearer_token） ----------------
// 契约：/api/action 的 sms_send / sms_login，config 传全国签到配置文件（file）。
// 验证码只活在内存 / input 里：不写 localStorage / sessionStorage / cookie，也不进日志。
const SMS_RESEND_SEC=60;
const SMS_SEND_BTN='smsSendBtn', SMS_LOGIN_BTN='smsLoginBtn';
const PAGE_SEND_BTN='btnSmsPageSend', PAGE_LOGIN_BTN='btnSmsPageLogin', PAGE_CODE='smsPageCode';
const _smsCd=new Map();   // 按钮 id → {left, timer}
let _smsBusy=false,_smsModalFile='',_smsPageMsg=null;

function _smsBtn(id){
  const el=$(id);
  return el&&document.contains(el)?el:null;
}

function _paintSmsSendBtn(id){
  const btn=_smsBtn(id); if(!btn)return;
  const cd=_smsCd.get(id);
  if(cd&&cd.left>0){btn.disabled=true;btn.textContent=cd.left+'s 后重发';}
  else{btn.disabled=false;btn.textContent='获取验证码';}
}

export function stopSmsCountdown(id){
  const ids=id?[id]:Array.from(_smsCd.keys());
  ids.forEach(k=>{
    const cd=_smsCd.get(k);
    if(cd&&cd.timer)clearInterval(cd.timer);
    _smsCd.delete(k);
    _paintSmsSendBtn(k);
  });
}

// 抽屉每次重绘都要按当前倒计时重新画按钮：返回剩余秒数（0 = 可发）
export function smsCountdownLeft(id){
  const cd=_smsCd.get(id);
  return cd&&cd.left>0?cd.left:0;
}

export function startSmsCountdown(id,sec){
  stopSmsCountdown(id);
  _smsCd.set(id,{left:sec,timer:null});
  _paintSmsSendBtn(id);
  const timer=setInterval(()=>{
    try{
      const cd=_smsCd.get(id);
      if(!cd)return;
      // 弹层已关 / 页面已重绘：自己收摊，不留悬挂计时器
      if(!_smsBtn(id)){stopSmsCountdown(id);return;}
      cd.left-=1;
      if(cd.left<=0){stopSmsCountdown(id);return;}
      _paintSmsSendBtn(id);
    }catch(_){stopSmsCountdown(id);}
  },1000);
  if(timer&&typeof timer.unref==='function')timer.unref();
  const cd=_smsCd.get(id);
  if(cd)cd.timer=timer;
}

function smsCodeOk(v){return /^\d{4,8}$/.test(String(v==null?'':v).trim());}
export { smsCodeOk };

// 状态里的 file 是相对数据根的路径（如 configs/3239.json，Windows 可能带反斜杠）；
// /api/action 的 sms_send / sms_login 只收 configs 下的纯文件名，这里统一取 basename。
function smsConfigName(file){
  return String(file==null?'':file).split(/[\\/]/).pop()||'';
}
export { smsConfigName };

// 目标账号：有手机号的都列；福建 BASS 项映射到同号码的全国配置，
// 同号码没有全国配置时明说「需先用 HAR 导入」，不让用户点了没反应。
function smsTargetOptions(){
  const accts=(store.state||{}).raw_accounts||[];
  const natByPhone=new Map();
  accts.forEach(a=>{if(a.plat==='qwhdhub'&&a.phone&&!natByPhone.has(a.phone))natByPhone.set(a.phone,a);});
  const seen=new Set(),out=[];
  accts.forEach(a=>{
    if(!a.phone)return;
    const nat=natByPhone.get(a.phone);
    const tail=String(a.phone).slice(-4);
    if(a.plat==='qwhdhub'){
      if(seen.has(a.file))return; seen.add(a.file);
      out.push({v:a.file,t:`尾号 ${tail} · ${PLAT_CN.qwhdhub} · ${a.file}`});
    }else{
      const k='bass:'+a.phone;
      if(seen.has(k))return; seen.add(k);
      if(nat)out.push({v:nat.file,t:`尾号 ${tail} · ${PLAT_CN.BASS}（登录用同号全国配置 ${nat.file}）`});
      else out.push({v:'',t:`尾号 ${tail} · ${PLAT_CN.BASS} · 需先用 HAR 导入全国配置`,disabled:true});
    }
  });
  return out;
}

export function fillSmsTarget(){
  const sel=$('smsTarget'); if(!sel)return;
  const cur=sel.value;
  const opts=smsTargetOptions();
  setHtml(sel,opts.length
    ? html`${opts.map(o=>html`<option value="${o.v}" ${o.disabled?'disabled':''}>${o.t}</option>`)}`
    : html`<option value="">还没有可登录的账号（先新建账号并导入 HAR）</option>`);
  if(cur&&opts.some(o=>o.v===cur&&!o.disabled))sel.value=cur;
  else{const first=opts.find(o=>o.v&&!o.disabled);if(first)sel.value=first.v;}
  syncSmsPage();
}

function resolveSmsTarget(arg){
  const accts=(store.state||{}).raw_accounts||[];
  let a=null;
  if(arg){
    a=accts.find(x=>x.file===arg)||accts.find(x=>x.key===arg)||accts.find(x=>x.phone&&x.phone===arg)||null;
  }
  if(!a)a=accts.find(x=>x.plat==='qwhdhub'&&x.phone)||accts.find(x=>x.phone)||null;
  if(!a)return {file:'',phone:'',acct:null};
  if(a.plat==='qwhdhub')return {file:a.file,phone:a.phone||'',acct:a};
  const nat=accts.find(x=>x.plat==='qwhdhub'&&x.phone&&x.phone===a.phone);
  return nat?{file:nat.file,phone:nat.phone,acct:nat}:{file:'',phone:a.phone||'',acct:a};
}

export function clearSmsPageHint(){
  _smsPageMsg=null;
  const el=$('smsPageHint');
  if(el){el.textContent='';el.classList.remove('tone-bad');}
}

function setSmsPageHint(msg,bad){
  _smsPageMsg=msg||null;
  const el=$('smsPageHint'); if(!el)return;
  el.textContent=msg||'';
  el.classList.toggle('tone-bad',!!bad);
}

// 页面双栏入口的按钮可用态：没目标 / 验证码不合法时「验证并登录」保持禁用
export function syncSmsPage(){
  const sel=$('smsTarget'),code=$(PAGE_CODE),send=$(PAGE_SEND_BTN),login=$(PAGE_LOGIN_BTN);
  if(!sel||!code||!send||!login)return;
  const file=sel.value||'';
  const cd=_smsCd.get(PAGE_SEND_BTN);
  const cooling=!!(cd&&cd.left>0);
  send.disabled=cooling||_smsBusy||!file;
  login.disabled=_smsBusy||!file||!smsCodeOk(code.value);
  if(!_smsPageMsg){
    const hint=$('smsPageHint');
    if(hint){
      const opt=sel.options[sel.selectedIndex];
      hint.textContent=file?`目标：${opt?opt.textContent:''}`:'请先选一个已导入全国配置的账号';
    }
  }
}

async function doSmsSend(file,btnId,onErr){
  if(_smsBusy)return;
  if(!file){onErr('请先选择要登录的账号（需要已有全国签到配置）');return;}
  _smsBusy=true;
  const btn=_smsBtn(btnId); if(btn)btn.disabled=true;
  let r=null;
  try{r=await act({action:'sms_send',config:smsConfigName(file)});}
  finally{_smsBusy=false;}
  if(r&&r.ok){
    clearModalErr();
    startSmsCountdown(btnId,SMS_RESEND_SEC);
    if(!r.msg)toast('验证码已发送，请查看短信');
  }else{
    onErr((r&&(r.err||r.msg))||'发送验证码失败');
    _paintSmsSendBtn(btnId);   // 失败保持按钮可用，让用户重试
  }
  syncSmsPage();
}

async function doSmsLogin(file,codeId,btnId,onErr,onOk){
  if(_smsBusy)return;
  const inp=$(codeId);
  const code=String((inp&&inp.value)||'').trim();
  if(!file){onErr('请先选择要登录的账号（需要已有全国签到配置）');return;}
  if(!smsCodeOk(code)){onErr('请输入短信验证码（4~8 位数字）');return;}
  _smsBusy=true;
  const btn=_smsBtn(btnId); if(btn)btn.disabled=true;
  let r=null;
  try{r=await act({action:'sms_login',config:smsConfigName(file),code});}
  finally{_smsBusy=false;}
  if(r&&r.ok){
    // act() 返回前会触发 pullState()→renderDrawer() 重建输入框，这里必须同时清掉实时节点
    const live=$(codeId);
    if(inp)inp.value='';
    if(live)live.value='';
    stopSmsCountdown();
    onOk(r);
  }else{
    onErr((r&&(r.err||r.msg))||'登录失败');
    const b=_smsBtn(btnId); if(b)b.disabled=false;   // 保留输入，让用户重试
  }
  syncSmsPage();
}

// 弹层里的「获取验证码」/「验证并登录」
export function smsSend(file){
  return doSmsSend(file||_smsModalFile,SMS_SEND_BTN,m=>showModalErr(m));
}
export function smsLogin(file){
  return doSmsLogin(file||_smsModalFile,'smsCode',SMS_LOGIN_BTN,
    m=>showModalErr(m),
    r=>{
      clearModalErr();
      closeModal();
      if(!r.msg)toast('短信登录成功：全国票据与福建 BASS 已更新');
      hooks.kickPoll(true);
    });
}

// 右侧账号抽屉里的「获取验证码」/「验证并登录」：错误与成功文案由调用方（dash.js）自己画，
// 走的是同一套真实 /api/action sms_send / sms_login 契约（config 只传 basename）。
export function smsSendTo(file,btnId,onErr){
  return doSmsSend(file,btnId,m=>{if(onErr)onErr(m);});
}
export function smsLoginTo(file,codeId,btnId,onErr,onOk){
  return doSmsLogin(file,codeId,btnId,m=>{if(onErr)onErr(m);},r=>{if(onOk)onOk(r);});
}

// 页面双栏入口里的「获取验证码」/「验证并登录」
export function smsPageSend(){
  const sel=$('smsTarget');
  return doSmsSend(sel?sel.value:'',PAGE_SEND_BTN,m=>setSmsPageHint(m,true));
}
export function smsPageLogin(){
  const sel=$('smsTarget');
  return doSmsLogin(sel?sel.value:'',PAGE_CODE,PAGE_LOGIN_BTN,
    m=>setSmsPageHint(m,true),
    r=>{
      setSmsPageHint(r&&r.msg?r.msg:'登录成功：全国票据与福建 BASS 已更新',false);
      if(!r.msg)toast('短信登录成功：全国票据与福建 BASS 已更新');
      hooks.kickPoll(true);
    });
}

// 关弹层时顺手收掉倒计时（Esc / 点遮罩走 core 的 closeModal，计时器自己也会收）
export function closeSmsModal(){
  stopSmsCountdown();
  closeModal();
}

export function openSmsLogin(fileOrPhone){
  stopSmsCountdown();
  clearModalErr();
  const accts=(store.state||{}).raw_accounts||[];
  const t=resolveSmsTarget(fileOrPhone);
  const dev=deviceMetaOf(t.acct,accts);
  const tail=t.phone?String(t.phone).slice(-4):'';
  const title=t.phone?`短信续登 · 尾号 ${tail}（全国 + 福建 BASS 一次双出）`:'短信验证码登录';
  const warn=(dev&&dev.shared.length)
    ? html`<div class="warnbox"><b>⚠ 同设备会话冲突预警</b><br>此账号与 ${dev.shared.map(p=>mask(String(p))).join(' / ')} 共用设备指纹${dev.model?html`（${dev.model}）`:''}。继续短信登录会生成新会话，可能顶掉对方现有的全国票据与秒杀会话。</div>`
    : html`<div class="warnbox">短信登录是<b>真实登录</b>（不是续期），同设备切号可能互踢；需要长期并存请分别从独立设备导入一次 HAR。</div>`;
  _smsModalFile=t.file;
  const body=t.file
    ? html`${warn}
      <div class="frow"><span class="flbl">登录号码</span><span class="sms-phone">${t.phone?mask(t.phone):'（未填手机号）'}</span>${devTag(dev)}</div>
      <div class="frow"><label for="smsCode">短信验证码</label>
        <div class="code-group">
          <input class="inp inp-code" id="smsCode" type="text" inputmode="numeric" maxlength="6" autocomplete="off" placeholder="短信里的 6 位数字">
          <button type="button" class="btn" id="${SMS_SEND_BTN}" data-nobusy data-act="sms-send" data-file="${t.file}">获取验证码</button>
        </div></div>
      <div class="infobox">一次登录同时更新全国 <code>app_token</code> + 福建 BASS <code>bearer_token</code>；BASS 仅在刚登录后的几分钟窗口内可换，错过需重登；验证码不落盘、不写日志。</div>
      <div class="frow mt-12">
        <button type="button" class="btn pri" id="${SMS_LOGIN_BTN}" data-nobusy data-act="sms-login" data-file="${t.file}">验证并登录（双出）</button>
        <button type="button" class="btn" data-nobusy data-act="close-modal">取消</button>
      </div>`
    : html`${warn}
      <div class="frow"><span class="flbl">登录号码</span><span class="sms-phone">${t.phone?mask(t.phone):'（未填手机号）'}</span></div>
      <div class="warnbox">${t.acct?'该号码还没有全国签到配置，<b>需先用 HAR 导入</b>一次才能短信登录。':'还没有账号，请先「新建账号」并导入一次 HAR。'}</div>
      <div class="frow mt-12"><button type="button" class="btn" data-nobusy data-act="close-modal">关闭</button></div>`;
  openModal(title,body);
}

// ---------------- 活动中心子标签控制（8 个子 Tab，默认每日养成） ----------------
// 旧的福建活动 6 个子标签（all / daily / manual / play / flowbank / xxl）在这里做兼容映射，
// 这样旧入口 / 旧 hash 跳过来仍然落在正确的子 Tab 上。
const ACT_TABS=['daily','manual','luck','xunbao','flowbank','xxl','seckill','extra'];
const LEGACY_ACT_TABS={all:'daily',play:'luck'};
const ACT_TAB_KEY='cmcc_act_tab';
let _actTab='daily';

export function getActTab(){return _actTab;}

export function setActTab(tab){
  const t=LEGACY_ACT_TABS[tab]||tab;
  _actTab=ACT_TABS.includes(t)?t:'daily';
  try{sessionStorage.setItem(ACT_TAB_KEY,_actTab);}catch(_){}
  document.querySelectorAll('#actTabs .subtab').forEach(b=>{
    const on=b.dataset.at===_actTab;
    b.classList.toggle('on',on);
    b.setAttribute('aria-selected',on?'true':'false');
    b.setAttribute('tabindex',on?'0':'-1');   // roving tabindex：整组只占一个 Tab 停靠点
  });
  document.querySelectorAll('#p-activities .panel[data-act-group]').forEach(p=>{
    p.classList.toggle('bass-hidden',p.dataset.actGroup!==_actTab);
  });
}

// 兼容旧调用点（navTo('xxl') 等）
export function setBassTab(tab){setActTab(tab);}

// WAI-ARIA Tabs：方向键 / Home / End 在组内漫游并即时切换
let _actKeysBound=false;
function bindActTabKeys(){
  if(_actKeysBound)return;
  const box=$('actTabs'); if(!box)return;
  _actKeysBound=true;
  box.addEventListener('keydown',e=>{
    if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight'&&e.key!=='Home'&&e.key!=='End')return;
    const tabs=Array.from(box.querySelectorAll('.subtab'));
    const cur=tabs.findIndex(b=>b.dataset.at===_actTab);
    if(cur<0||!tabs.length)return;
    const nxt=e.key==='ArrowLeft'?(cur-1+tabs.length)%tabs.length
      :(e.key==='ArrowRight'?(cur+1)%tabs.length:(e.key==='Home'?0:tabs.length-1));
    e.preventDefault();
    setActTab(tabs[nxt].dataset.at);
    try{tabs[nxt].focus();}catch(_){}
  });
}

export function initActTab(){
  let saved='';
  try{saved=sessionStorage.getItem(ACT_TAB_KEY)||'';}catch(_){}
  setActTab(ACT_TABS.includes(saved)?saved:'daily');   // 默认每日养成
  bindActTabKeys();
}
export function initBassTab(){initActTab();}

// ---------------- 福建活动各模块渲染 ----------------
// 抽奖/寻宝状态按手机号后 4 位存；账号已删除时历史状态还留在文件里，界面只显示现有福建账号。
function liveStateKeys(map){
  const tails=new Set(((store.state||{}).raw_accounts||[])
    .filter(a=>a.plat==='BASS').map(a=>String(a.phone||'').replace(/\*/g,'').slice(-4)).filter(Boolean));
  return Object.keys(map).filter(k=>tails.has(k));
}

// 有使用门槛的券（满 X 可用 / 满 X 减 Y 等）默认折叠；「无门槛」不算门槛。
export function hasThreshold(name){
  const n=String(name||'').replace(/无门槛/g,'');
  return /满\s*\d|门槛/.test(n);
}

// 各活动卡片统一的时间戳口径：只显示「月-日 时:分」，没查过就显示破折号
function stampOf(a){
  const u=(a&&a.updated)||'';
  return u?u.slice(5):'—';
}

export function renderLuck(){
  const STATE=store.state||{};
  const box=$('luckBox'); if(!box)return;
  const lk=STATE.luck||{};
  const keys=liveStateKeys(lk);
  if(!keys.length){
    setHtml(box,html`<div class="empty">还没有记录。点「只查状态」看剩余次数，或直接「刷任务并抽奖」。</div>`);
    return;
  }
  const today=todayLocal();
  setHtml(box,html`<div class="act-cards">${keys.map(k=>{
    const a=lk[k]||{};
    const ps=a.last_prizes||[];
    const rowOf=p=>{
      const isWin=p.name&&p.name.indexOf('谢谢')<0;
      return html`<tr><td>${p.at?p.at.slice(11):''}</td>
        <td class="${isWin?'tone-ok':'tone-sub'}">${isWin?'★ ':''}${p.name||'—'}</td>
        <td class="num">${p.life?p.life+' 天':''}</td></tr>`;
    };
    const thead=html`<thead><tr><th scope="col" class="col-time-sm">时间</th><th scope="col">奖品</th><th scope="col" class="col-num num">有效期</th></tr></thead>`;
    const free=ps.filter(p=>!hasThreshold(p.name)), gated=ps.filter(p=>hasThreshold(p.name));
    const title=`${k}${a.phone?' · '+mask(a.phone):''}`;
    if(a.surplus==null&&!ps.length){
      return html`<article class="act-card compact is-empty"><div class="act-card-head"><span class="acct-name">${title}</span><div class="acct-right"><span class="badge na">未查询</span></div></div></article>`;
    }
    const dayOn=a.day===today;
    const draws=dayOn?(a.day_draws||0):0, wins=dayOn?(a.day_wins||0):(a.last_wins||0);
    const sur=a.surplus;
    const badge=draws?html`<span class="badge ok">今日已抽 ${draws} 次</span>`
      :(sur>0?html`<span class="badge warn">可抽</span>`:html`<span class="badge na">无次数</span>`);
    const got=ps.filter(p=>p.name&&p.name.indexOf('谢谢')<0).length;
    return html`<article class="act-card compact">
      <div class="act-card-head"><span class="acct-name">${title}</span><div class="acct-right">${badge}<span>${stampOf(a)}</span></div></div>
      <div class="act-line">剩 <b>${sur!=null?sur:'—'}</b> 次 · ${dayOn?'今日':'上次'}中奖 <b>${wins}</b> 次</div>
      ${ps.length?html`<details class="act-details">
        <summary>奖品明细（最近 ${ps.length} 次${got?`，中 ${got} 次`:''}）</summary>
        <div class="act-details-body">${free.length?html`<div class="tablewrap" tabindex="0" role="region" aria-label="无门槛奖品明细"><table class="fbtab"><caption class="sr-only">无门槛奖品明细：时间、奖品与有效期</caption>${thead}<tbody>${free.map(rowOf)}</tbody></table></div>`:html`<div class="muted">没有无门槛奖品</div>`}
          ${gated.length?html`<details class="act-details"><summary>有门槛（${gated.length}）</summary><div class="tablewrap" tabindex="0" role="region" aria-label="有门槛奖品明细"><table class="fbtab"><caption class="sr-only">有门槛奖品明细：时间、奖品与有效期</caption>${thead}<tbody>${gated.map(rowOf)}</tbody></table></div></details>`:''}</div>
      </details>`:''}
    </article>`;
  })}</div>`);
}

export function renderXunbao(){
  const STATE=store.state||{};
  const box=$('xunbaoBox'); if(!box)return;
  const xb=STATE.xunbao||{};
  const keys=liveStateKeys(xb);
  if(!keys.length){
    setHtml(box,html`<div class="empty">还没有记录。点「只查进度」看走到第几格。</div>`);
    return;
  }
  const today=todayLocal();
  setHtml(box,html`<div class="act-cards">${keys.map(k=>{
    const a=xb[k]||{};
    const title=`${k}${a.phone?' · '+mask(a.phone):''}`;
    // 与抽奖 / 消消乐保持一致：从未查过的账号显示「未查询」，而不是「第 0/29 格」
    if(!a.updated&&a.seq==null&&a.dice==null&&!(a.last_prizes||[]).length&&!(a.tasks||[]).length){
      return html`<article class="act-card compact is-empty"><div class="act-card-head"><span class="acct-name">${title}</span><div class="acct-right"><span class="badge na">未查询</span></div></div></article>`;
    }
    const seq=a.seq||0, total=a.total||29;
    const pct=total?Math.min(100,Math.round(seq/total*100)):0;
    const dayRolls=(a.day===today)?(a.day_rolls||0):0;
    const ps=(a.last_prizes||[]);
    const tasks=(a.tasks||[]);
    const pend=tasks.filter(t=>!t.done).map(t=>t.name);
    const free=ps.filter(n=>!hasThreshold(n)), gated=ps.filter(n=>hasThreshold(n));
    const badge=a.treasure_claim_required?html`<span class="badge warn">★ 宝箱待开</span>`
      :(a.dice>0?html`<span class="badge signed">可投 ${a.dice} 次</span>`:html`<span class="badge na">骰子用尽</span>`);
    return html`<article class="act-card compact">
      <div class="act-card-head"><span class="acct-name">${title}</span><div class="acct-right">${badge}<span>${stampOf(a)}</span></div></div>
      <div class="act-line">第 <b>${seq}</b>/${total} 格 · 骰子 <b>${a.dice!=null?a.dice:'—'}</b> · 今日投 <b>${dayRolls}</b></div>
      <div class="pbar"><div class="pbar-fill ok" style="width:${pct}%"></div></div>
      ${pend.length?html`<div class="muted">待做任务：${pend.join('、')}</div>`:''}
      ${ps.length?html`<details class="act-details"><summary>最近到手（${ps.length}${gated.length?`，其中 ${gated.length} 有门槛`:''}）</summary>
        <div class="act-details-body">${free.length?free.map(n=>html`<div class="act-detail-row"><span>${n}</span></div>`):html`<div class="muted">没有无门槛奖品</div>`}
          ${gated.length?html`<details class="act-details"><summary>有门槛（${gated.length}）</summary>${gated.map(n=>html`<div class="act-detail-row"><span>${n}</span></div>`)}</details>`:''}</div></details>`:''}
    </article>`;
  })}</div>`);
}

export function nextDailyTime(tiers){
  const cur=tiers.find(t=>t.current&&t.status!=='RECEIVED');
  if(!cur)return '';
  if(cur.limit_at)return `今天 ${cur.limit_at}`;
  const last=[...tiers].reverse().find(t=>t.status==='RECEIVED'&&t.at);
  if(!last||!cur.interval)return '可领';
  const d=new Date(last.at.replace(' ','T'));
  if(isNaN(d.getTime()))return '可领';
  d.setMinutes(d.getMinutes()+cur.interval);
  const hh=String(d.getHours()).padStart(2,'0'), mm=String(d.getMinutes()).padStart(2,'0');
  return ymd(d)===todayLocal()?`今天 ${hh}:${mm}`:`${ymd(d)} ${hh}:${mm}`;
}

export function renderDaily(){
  const STATE=store.state||{};
  const box=$('dailyBox'); if(!box)return;
  const dd=STATE.daily||{};
  const keys=Object.keys(dd).filter(k=>dd[k]&&((dd[k].tiers&&dd[k].tiers.length)||dd[k].sign));
  if(!keys.length){
    setHtml(box,html`<div class="empty">还没有记录。在工作台点「只跑福建活动」或在「手动执行」跑一次后，这里会显示三档奖励的领取状态和福袋进度。</div>`);
    return;
  }
  setHtml(box,keys.map(k=>{
    const a=dd[k], tiers=a.tiers||[];
    const got=tiers.filter(t=>t.status==='RECEIVED').length;
    const nt=nextDailyTime(tiers);
    const chips=tiers.map(t=>{
      const ok=t.status==='RECEIVED', cur=t.current&&!ok;
      const tone=ok?'tone-ok':(cur?'tone-warn':'tone-sub');
      const mark=ok?'✓':(cur?'●':'○');
      return html`<span class="daily-chip ${tone}">${mark} ${t.name} ${t.fodder}饲料${t.at?html` <code>${t.at.slice(11)}</code>`:''}</span>`;
    });
    const lk=a.lucky||{};
    const sg=a.sign||{};
    const fr=a.feed_reward;
    const frLine=fr?html`<div class="warnbox fr-warn">⚑ 投喂累计奖励 <b>${fr.fodder}</b> 饲料可领未领 · ${fr.expire} 过期（运行一次福建活动即可领取）</div>`:'';
    const pct=lk.need?Math.min(100,Math.round((lk.current/lk.need)*100)):0;
    const bar=lk.need?html`<div class="pbar"><div class="pbar-fill${lk.triggered?' ok':''}" style="width:${pct}%"></div></div>`:'';
    const signLine=sg.cycle!=null?html`<div class="daily-sign">
        <span class="${sg.today?'tone-ok':(sg.open?'tone-warn':'tone-sub')}">${sg.today?'✓ 今日已签':(sg.open?'● 待签':'○ 未到签到时间')}</span>
        　连签第 <b>${sg.cycle}</b> 天${sg.today_fodder?`　今日 ${sg.today_fodder}g`:''}${sg.next_fodder?` · 明日 ${sg.next_fodder}g`:''}${sg.begin_hour?html`　<code>${sg.begin_hour}:00</code> 开放`:''}
      </div>`:'';
    return html`<div class="mb-16">
      <div class="fbhead"><span>${k} · 已领 ${got}/${tiers.length} 档</span><span>${nt?html`下一档 <b class="tone-warn">${nt}</b>`:'今日已领完'}</span></div>
      ${frLine}
      ${signLine}
      <div class="daily-chips">${chips}</div>
      <div class="muted mt-8">福袋 ${lk.current||0}/${lk.need||0}${lk.more!=null?`　还差 ${lk.more} 次喂食`:''}${lk.triggered?html`　<b class="tone-ok">已触发！</b>`:''}</div>
      ${bar}
    </div>`;
  }));
}

export function nextRun(cycle,lastDone){
  if(!lastDone)return '—';
  if(cycle===0)return '不限';
  const d=new Date(lastDone.replace(' ','T'));
  if(isNaN(d.getTime()))return '—';
  if(cycle===2){
    const wd=(d.getDay()+6)%7;
    d.setDate(d.getDate()-wd+7);
  } else if(cycle===1){
    d.setMonth(d.getMonth()+1,1);
  } else return '—';
  const k=ymd(d);
  return k<=todayLocal()?html`<span class="tone-ok">今天可做</span>`:k;
}

export function renderFlowbank(){
  const STATE=store.state||{};
  const box=$('fbTasks'); if(!box)return;
  const fb=STATE.flowbank||{};
  const keys=Object.keys(fb).filter(k=>fb[k]&&fb[k].tasks&&Object.keys(fb[k].tasks).length);
  if(!keys.length){
    setHtml(box,html`<div class="empty">还没有记录。在「手动执行一次」里勾上「流量银行任务」跑一次，这里就会列出每个任务的周期、奖励和下次可做时间。</div>`);
    return;
  }
  const badge=s=>s==='1'?html`<span class="badge ok">已完成</span>`
    :(s==='2'?html`<span class="badge warn">进行中</span>`
    :html`<span class="badge signed">可做</span>`);
  setHtml(box,html`<div class="act-cards">${keys.map(k=>{
    const acc=fb[k]||{},tasks=acc.tasks||{};
    const ids=Object.keys(tasks).sort((a,b)=>((tasks[a].cycle||9)-(tasks[b].cycle||9)));
    const rows=ids.map(id=>{
      const t=tasks[id];
      const cyc=t.cycle===1?'每月一次':(t.cycle===2?'每周一次':'不限');
      const flow=t.flow?(`+${t.flow}${t.unit==='M'?'MB':t.unit}`):'—';
      return html`<tr><td>${t.title||('#'+id)}</td><td>${cyc}</td><td>${flow}</td>
        <td>${badge(t.status)}</td><td><code>${t.last_done||'—'}</code></td><td>${nextRun(t.cycle,t.last_done)}</td></tr>`;
    });
    const todo=ids.filter(id=>tasks[id].status!=='1');
    const mb=todo.reduce((n,id)=>{const t=tasks[id],v=Number(t.flow)||0;return n+(t.unit==='G'?v*1024:v);},0);
    const mbTxt=mb>=1024?`${+(mb/1024).toFixed(1)}G`:`${mb}MB`;
    const phone=((STATE.raw_accounts||[]).find(a=>a.plat==='BASS'&&a.key===k)||{}).phone;
    const done=ids.length-todo.length;
    return html`<article class="act-card">
      <div class="act-card-head"><span class="acct-name">${k}${phone?' · '+mask(phone):''}</span>
        <div class="acct-right"><span class="badge ${todo.length?'signed':'ok'}">${todo.length?`可做 ${todo.length} 项`:'全部完成'}</span><span>${stampOf(acc)}</span></div></div>
      <div class="muted">已完成 ${done}/${ids.length}${todo.length?html` · 可得 <b>+${mbTxt}</b>`:''}</div>
      <details class="act-details"><summary>任务明细（${ids.length} 项）</summary>
        <div class="tablewrap" tabindex="0" role="region" aria-label="流量银行任务明细"><table class="fbtab"><caption class="sr-only">流量银行任务明细：任务、周期、奖励、状态、上次完成与下次可做时间</caption><thead><tr><th scope="col">任务</th><th scope="col" class="col-state">周期</th><th scope="col" class="col-num">奖励</th><th scope="col" class="col-state">状态</th><th scope="col" class="col-ts">上次完成</th><th scope="col" class="col-time">下次可做</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
        <div class="scrollhint">← 表格可左右滑动，查看周期、奖励与下次可做时间 →</div></details></article>`;
  })}</div>`);
}

// ---------------- 秒杀状态与时间窗口提醒 ----------------
export function renderSkWindow(){
  const el=$('skWindow'); if(!el)return;
  const n=new Date(), mins=n.getHours()*60+n.getMinutes();
  const show=mins>=13*60||mins<11*60;
  setHidden(el,!show);
  if(show){
    setHtml(el,mins>=13*60
      ? html`今天的场次（12:00~13:00）已结束。现在点「等到点自动抢」会<b>立刻出手并被拒</b>，请明天再来，或交给 11:40 的晨间一站式计划任务。`
      : html`现在距开抢还早。点「等到点自动抢」会一直占用运行槽等到 12:00，期间别的操作都做不了；建议交给 11:40 的晨间一站式计划任务。`);
  }
}

export function renderSeckillInfo(){
  const STATE=store.state||{};
  const skS=$('skSess');
  if(skS){
    const ss=(STATE.seckill_sessions||[]);
    if(!ss.length){setHtml(skS,html`<span class="tone-warn">暂无会话 —— 请先到工作台点「只跑全国签到」建立会话</span>`);}
    else{
      setHtml(skS,ss.map(x=>{
        const t=x.at?x.at.replace('T',' ').slice(5,16):'?';
        let tail=html`<span class="muted">未知</span>`;
        const left=sessLeftMin(x);
        if(left!==null&&left!==undefined){
          if(left<=0) tail=html`<span class="sk-left tone-bad" data-exp-at="${x.expires_at||''}">已过期</span>`;
          else if(left<60) tail=html`<span class="sk-left tone-warn" data-exp-at="${x.expires_at||''}">剩 ${left} 分钟</span>`;
          else tail=html`<span class="sk-left tone-ok" data-exp-at="${x.expires_at||''}">剩 ${Math.round(left/60)} 小时</span>`;
        }
        return html`<span class="pill sk-pill">${x.phone?mask(x.phone):x.file} · ${t} · ${tail}</span>`;
      }));
    }
  }
  renderSkWindow();
}

// ---------------- 消消乐状态卡片 ----------------
export function renderXxl(){
  const STATE=store.state||{};
  const box=$('xxlCards'); if(!box)return;
  const xxlMap=STATE.xxl||{};
  const bassAccts=(STATE.raw_accounts||[]).filter(a=>a.plat==='BASS');
  const list=bassAccts;
  if(!list.length){
    setHtml(box,html`<div class="empty">还没有福建活动账号，请先在工作台「凭证与账号」里添加。</div>`);
    return;
  }
  const today=todayLocal();
  setHtml(box,html`<div class="act-cards">${list.map(acc=>{
    const x=xxlMap[acc.key];
    const phone=acc.phone||(x&&x.phone)||'';
    const title=`${acc.key}${phone?' · '+mask(phone):''}`;
    if(!x){
      return html`<article class="act-card is-empty">
        <div class="act-card-head"><span class="acct-name">${title}</span><div class="acct-right"><span class="badge na">未查询</span></div></div>
        <div class="act-card-metrics">
          <div class="act-metric"><div class="k">剩余体力</div><div class="v muted">—</div></div>
          <div class="act-metric"><div class="k">今日通关</div><div class="v muted">—</div></div>
          <div class="act-metric"><div class="k">当前关卡</div><div class="v muted">—</div></div>
        </div>
        <div class="act-details">选中此账号并点「只读查剩余次数」后显示实时体力与关卡。</div>
      </article>`;
    }
    const isToday=x.day===today;
    const stamina=x.stamina;
    const todayPlay=isToday?(x.today_play!=null?x.today_play:0):0;
    const level=x.level;
    let badge=html`<span class="badge na">已查询</span>`;
    if(isToday&&x.reached_limit)badge=html`<span class="badge ok">今日已满</span>`;
    else if(typeof stamina==='number'&&stamina>0)badge=html`<span class="badge warn">可跑 ${stamina} 局</span>`;
    else if(stamina===0)badge=html`<span class="badge na">体力用尽</span>`;

    const rounds=x.last_rounds||[];
    const notes=[];
    if(x.exchanged>0)notes.push(`本次换体力 +${x.exchanged} 点`);
    if(x.gold>0)notes.push(`剩余金币 ${x.gold}`);
    if(!isToday&&x.day)notes.push(`上次记录 ${x.day}`);
    const hasDetails=rounds.length>0||notes.length>0;
    const summaryTxt=rounds.length?`展开明细（最近 ${rounds.length} 局）`:'展开明细';
    return html`<article class="act-card">
      <div class="act-card-head">
        <span class="acct-name">${title}</span>
        <div class="acct-right">${badge}<span>${stampOf(x)}</span></div>
      </div>
      <div class="act-card-metrics">
        <div class="act-metric"><div class="k">剩余体力</div><div class="v${typeof stamina==='number'&&stamina>0?' tone-warn':''}">${stamina!=null?html`${stamina}<small> 点</small>`:'—'}</div></div>
        <div class="act-metric"><div class="k">今日通关</div><div class="v${isToday&&x.reached_limit?' tone-ok':''}">${html`${todayPlay}<small> 局</small>`}</div></div>
        <div class="act-metric"><div class="k">当前关卡</div><div class="v">${level!=null?html`第 ${level}<small> 关</small>`:'—'}</div></div>
      </div>
      ${hasDetails?html`<details class="act-details">
        <summary>${summaryTxt}</summary>
        <div class="act-details-body">
          ${rounds.map(r=>html`<div class="act-detail-row"><span>${(r.at||'').slice(11,16)} · 第 ${r.level} 关（${r.star}★）</span><span class="${r.won?'tone-ok':''}">${r.won?'★ ':''}${r.prize||'谢谢参与'}</span></div>`)}
          ${notes.length?html`<div>${notes.join(' · ')}</div>`:''}
        </div>
      </details>`:''}
    </article>`;
  })}</div>`);
}
