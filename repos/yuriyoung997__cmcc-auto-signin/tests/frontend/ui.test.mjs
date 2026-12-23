import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { JSDOM } from 'jsdom';

const ROOT = path.resolve(import.meta.dirname, '..', '..');
const htmlSrc = fs.readFileSync(path.join(ROOT, 'static', 'index.html'), 'utf8');

const dom = new JSDOM(htmlSrc, { url: 'http://127.0.0.1:8789/' });
dom.window.HTMLElement.prototype.scrollIntoView = () => {};

globalThis.__CMCC_NO_AUTO_BOOT__ = true;
globalThis.window = dom.window;
globalThis.document = dom.window.document;
globalThis.localStorage = dom.window.localStorage;
globalThis.sessionStorage = dom.window.sessionStorage;
globalThis.history = dom.window.history;
globalThis.Event = dom.window.Event;
globalThis.CustomEvent = dom.window.CustomEvent;
globalThis.HTMLElement = dom.window.HTMLElement;
globalThis.Node = dom.window.Node;

const apiCalls = [];
let mockState = null;
let mockActionHandler = null;
let mockLogs = { lines: [], running: false, label: '' };
let stateResponseOverride = null;
let stateFetchError = null;
let logsFetchImpl = null;

globalThis.fetch = async (url, init = {}) => {
  const u = String(url);
  if (u.startsWith('/api/state')) {
    if (stateFetchError) throw stateFetchError;
    if (stateResponseOverride) return stateResponseOverride;
    return { ok: true, status: 200, json: async () => structuredClone(mockState) };
  }
  if (u.startsWith('/api/logs')) {
    if (logsFetchImpl) return logsFetchImpl();
    return { ok: true, status: 200, json: async () => structuredClone(mockLogs) };
  }
  if (u.startsWith('/api/action')) {
    const body = JSON.parse(init.body || '{}');
    apiCalls.push(body);
    const res = mockActionHandler ? await mockActionHandler(body) : { ok: true, msg: 'ok' };
    return { json: async () => res };
  }
  if (u.startsWith('/api/tasklog')) {
    return { json: async () => ({ lines: ['10:00:00 [INFO] ok'], size: 1024 }) };
  }
  if (u.startsWith('/api/check_update')) {
    return { json: async () => ({ current: '1.0', latest: '1.0', has_update: false }) };
  }
  throw new Error('Unexpected fetch: ' + u);
};

const { boot, navTo, pullState, render, kickPoll } = await import('../../static/app.js');
const { store, setBusy, clearErr } = await import('../../static/js/core.js');
const { pullLogs, clearConsole } = await import('../../static/js/logs.js');

function makeSampleState() {
  const today = new Date();
  const p = (n) => String(n).padStart(2, '0');
  const ymd = `${today.getFullYear()}-${p(today.getMonth() + 1)}-${p(today.getDate())}`;
  const recent = Array.from({ length: 10 }, (_, i) => ({
    at: `${ymd} 10:0${i}:00`,
    account: i % 2 === 0 ? '13800001234' : '13900005678',
    source: i % 2 === 0 ? '每日签到' : '转盘抽奖',
    name: i % 2 === 0 ? '100MB流量包' : '1元话费券',
    kind: i % 2 === 0 ? 'flow' : 'fee',
    size_mb: i % 2 === 0 ? 100 : 0,
    yuan: i % 2 === 0 ? 0 : 1,
  }));
  return {
    version: '1.5',
    env: { ok: true },
    task: { running: false, label: '' },
    raw_accounts: [
      { key: '1234', file: '1234.json', plat: 'qwhdhub', phone: '13800001234', account_type: 'global', token_state: 'filled', has_bark: false },
      { key: 'fj1234', file: 'fj1234.json', plat: 'BASS', phone: '13800001234', account_type: 'normal', token_state: 'filled', has_bark: true },
    ],
    accounts: [
      {
        phone: '13800001234',
        plats: {
          qwhdhub: { key: '1234', file: '1234.json', plat: 'qwhdhub', phone: '13800001234', stats: { flow_mb_month: 500, sign_days: 5, last_run: '11-29 08:00', today_signed_qwhd: ymd } },
          BASS: { key: 'fj1234', file: 'fj1234.json', plat: 'BASS', phone: '13800001234', stats: { fodder: 750, stage: '2/6', last_run: '11-29 08:00', today_signed_bass: ymd } },
        },
      },
    ],
    stats: {},
    token_life: [{ key: '1234', phone: '13800001234', state: 'alive', issued_at: `${ymd} 08:00:00`, conclusion: '有效' }],
    seckill_sessions: [],
    daily: {},
    xunbao: {},
    luck: {},
    xxl: {
      fj1234: {
        phone: '13800001234',
        level: 68,
        stamina: 3,
        today_play: 2,
        reached_limit: false,
        gold: 0,
        exchanged: 1,
        day: ymd,
        updated: `${ymd} 08:12`,
        last_rounds: [
          { at: `${ymd} 08:10:00`, level: 67, star: 3, prize: '100MB流量包', won: true },
          { at: `${ymd} 08:11:00`, level: 68, star: 3, prize: '谢谢参与', won: false },
        ],
      },
    },
    flowbank: {},
    sched: [{ name: 'MobileMorning', kind: 'morning', time: '11:40', state: 'Ready', next: '11:40', last: '11-28 11:40', code: 0 }],
    sched_read_ok: true,
    sched_cn: { morning: '晨间一站式' },
    sched_logs: { morning: 'morning.log' },
    awards: {
      today: { flow_mb: 500, fee_yuan: 5, fee_count: 5 },
      month: { flow_mb: 500, fee_yuan: 5, fee_count: 5 },
      fee_total: 5,
      fee_yuan_total: 5,
      by_day: {},
      by_plat: {},
      by_day_plat: {},
      fee_day: {},
      fee_day_plat: {},
      recent,
      recent_total: 10,
    },
    eff: { total_runs: 3, success_rate: 100, machine_sec: 120, saved_min: 15, today_runs: 1, recent: [{ ts: '11-29 08:00', label: '晨间签到', sec: 12, ok: true }] },
    policy: { bass: { feed: 2, feed_all: false, feed_hour: 12, on_stage_full: 'stop', prize: 'fee' }, xxl: { star: 3, times: 5, gap: 12 }, seckill: { at: '11:59:50' } },
    settings: { bark_url: '', serverchan_sendkey: '', pushplus_token: '' },
    mail: { enabled: false, provider: 'qq', host: 'imap.qq.com', port: 993, user: '', subject_keyword: 'HAR' },
  };
}

boot({ autoPoll: false });

function resetEnv() {
  apiCalls.length = 0;
  mockActionHandler = null;
  mockLogs = { lines: [], running: false, label: '' };
  stateResponseOverride = null;
  stateFetchError = null;
  logsFetchImpl = null;
  mockState = makeSampleState();
  store.state = structuredClone(mockState);
  clearErr();
  setBusy(false, '');
  document.getElementById('dashDry').checked = false;
  document.getElementById('cfmModal').classList.remove('on');
  document.getElementById('modal').classList.remove('on');
  navTo('dash');
  render();
}

// 用假的定时器跑一轮 tick，返回本轮安排过的延时（毫秒）。
async function runOneTick() {
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  const timers = [];
  globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return timers.length; };
  globalThis.clearTimeout = () => {};
  try {
    kickPoll(true);
    const pending = timers.shift();
    assert.equal(pending.ms, 160);
    await pending.fn();
    return timers.map((t) => t.ms);
  } finally {
    globalThis.setTimeout = realSetTimeout;
    globalThis.clearTimeout = realClearTimeout;
  }
}

test('1. pullState renders v3 workspace metrics/cards and aggregated month ledger', async () => {
  resetEnv();
  store.state = null;
  await pullState();

  assert.ok(document.querySelector('#todoBox .todo'));
  assert.equal(document.querySelectorAll('#metricsHost .metric').length, 4);
  const metricsTxt = document.getElementById('metricsHost').textContent;
  for (const word of ['本月流量', '本日流量', '本月话费', '本日话费', '月包', '券包', '日包', '大额'])
    assert.ok(metricsTxt.includes(word), '指标卡缺少 ' + word);
  assert.equal(document.querySelectorAll('#phoneHost .pcard').length, 1);
  assert.ok(document.getElementById('phoneHost').textContent.includes('138****1234'));
  // 工作台卡片不再出现饲料余额（饲料只在活动中心）
  assert.equal(document.getElementById('phoneHost').textContent.includes('饲料'), false);
  assert.ok(document.querySelectorAll('#miniAwards .mini-row').length > 0);

  // 到账台账默认仅本月 + 按天+号+来源合并（10 条流水 → 4 个合并组）
  navTo('insights', 'ledger');
  const hint = document.getElementById('ledgerHint').textContent;
  assert.ok(hint.includes('仅本月'));
  assert.ok(hint.includes('已按天+号+来源合并'));
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 2);

  // 逐条明细：10 条；绝不出现「待兑」这类未同步状态
  document.querySelector('#awModeSeg button[data-act="ledger-mode"][data-mode="raw"]').click();
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 10);
  assert.equal(document.getElementById('ledgerTable').textContent.includes('待兑'), false);

  // 切回合并且点号码胶囊筛选 138...1234（5 条流量流水合并为 1 行，小计 500MB）
  document.querySelector('#awModeSeg button[data-act="ledger-mode"][data-mode="group"]').click();
  const chip = document.querySelector('#awAcctChips button[data-phone="13800001234"]');
  assert.ok(chip);
  chip.click();
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 1);
  const sub = document.getElementById('awSubSum').textContent;
  assert.ok(sub.includes('500'));
  assert.equal(document.getElementById('awFilterAcct').value, '13800001234');
  assert.equal(document.getElementById('ledgerTable').textContent.includes('138****1234'), true);
});

test('2. nav switches between four pages and activity subtabs', () => {
  resetEnv();
  assert.equal(document.querySelectorAll('nav button[data-p]').length, 4);
  document.querySelector('nav button[data-p="activities"]').click();
  assert.equal(document.getElementById('p-activities').classList.contains('on'), true);
  assert.equal(document.querySelector('nav button[data-p="activities"]').getAttribute('aria-current'), 'page');
  assert.ok(document.getElementById('pageTitle').textContent.endsWith('活动中心'));

  const panels = [...document.querySelectorAll('#p-activities .panel[data-act-group]')];
  assert.deepEqual(panels.map((p) => p.dataset.actGroup),
    ['daily', 'manual', 'luck', 'xunbao', 'flowbank', 'xxl', 'seckill', 'extra']);
  assert.equal(panels.filter((p) => !p.classList.contains('bass-hidden')).length, 1);
  assert.equal(document.querySelector('#actTabs button[data-at="daily"]').getAttribute('aria-selected'), 'true');

  document.querySelector('#actTabs button[data-at="manual"]').click();
  assert.equal(document.querySelector('#p-activities .panel[data-act-group="manual"]').classList.contains('bass-hidden'), false);
  assert.equal(document.querySelector('#p-activities .panel[data-act-group="daily"]').classList.contains('bass-hidden'), true);
  // 旧入口兼容：navTo('xxl') 落到活动中心的消消乐 Tab
  navTo('xxl');
  assert.equal(document.getElementById('p-activities').classList.contains('on'), true);
  assert.equal(document.querySelector('#p-activities .panel[data-act-group="xxl"]').classList.contains('bass-hidden'), false);
});

test('3. clicking qwhd-only run sends expected payload', async () => {
  resetEnv();
  document.querySelector('button[data-act="run-all"][data-platform="qwhd"]').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 1);
  assert.deepEqual(apiCalls[0], {
    action: 'run_all',
    platform: 'qwhd',
    dry: false,
    luck: false,
    games: false,
    xxl: false,
    tasks: false,
    doumi: false,
  });
});

test('4. run-all all requires confirm when dry unchecked, sends immediately when dry checked', async () => {
  resetEnv();
  const btn = document.querySelector('#p-workspace .ops button[data-act="run-all"][data-platform="all"]');
  btn.click();
  assert.equal(document.getElementById('cfmModal').classList.contains('on'), true);
  assert.equal(apiCalls.length, 0);

  document.getElementById('cfmCancel').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 0);

  btn.click();
  document.getElementById('cfmOk').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 1);
  assert.deepEqual(apiCalls[0], {
    action: 'run_all',
    platform: 'all',
    dry: false,
    luck: true,
    games: true,
    xxl: true,
    tasks: true,
    doumi: true,
  });

  apiCalls.length = 0;
  document.getElementById('dashDry').checked = true;
  btn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 1);
  assert.equal(apiCalls[0].dry, true);
});

test('5. voucherRun top button and drawer button send voucher_run payload', async () => {
  resetEnv();
  document.querySelector('#p-workspace .ops button[data-act="voucher-run"]').click();
  assert.equal(document.getElementById('cfmModal').classList.contains('on'), true);
  document.getElementById('cfmOk').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(apiCalls[0], { action: 'voucher_run', dry: 0 });

  apiCalls.length = 0;
  // 单号快捷领券入口移到了账号详情抽屉
  document.querySelector('#phoneHost .pcard').click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), true);
  const vbtn = document.querySelector('#drBody button[data-act="dr-run"][data-kind="voucher"][data-key="1234"]');
  assert.ok(vbtn);
  vbtn.click();
  assert.equal(document.getElementById('cfmModal').classList.contains('on'), true);
  document.getElementById('cfmOk').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.deepEqual(apiCalls[0], { action: 'voucher_run', dry: 0, key: '1234' });
  document.querySelector('#drawerScrim').click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), false);
});

test('6. new account modal handles validation error and closes on success', async () => {
  resetEnv();
  navTo('token');
  document.querySelector('button[data-act="open-new-account"]').click();
  assert.equal(document.getElementById('modal').classList.contains('on'), true);

  mockActionHandler = async () => ({ ok: false, err: '手机号必须是 11 位数字' });
  document.getElementById('naPhone').value = '123';
  document.querySelector('#modal button[data-act="save-new-account"]').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(document.getElementById('errBox').classList.contains('on'), true);
  assert.equal(document.getElementById('modal').classList.contains('on'), true);

  mockActionHandler = async () => ({ ok: true, msg: '已创建' });
  document.getElementById('naPhone').value = '13800009999';
  document.querySelector('#modal button[data-act="save-new-account"]').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(document.getElementById('modal').classList.contains('on'), false);
  assert.equal(apiCalls.at(-1).action, 'account_new');
  assert.equal(apiCalls.at(-1).phone, '13800009999');
  assert.equal(apiCalls.at(-1).account_type, 'normal');
});


test('7. manual bass feedAll and mutual exclusive stage options', () => {
  resetEnv();
  navTo('bass');
  const bFeedAll = document.getElementById('bFeedAll');
  const bFeed = document.getElementById('bFeed');
  bFeed.value = '3';
  bFeedAll.checked = true;
  bFeedAll.dispatchEvent(new Event('change', { bubbles: true }));
  assert.equal(bFeed.disabled, true);
  assert.equal(bFeed.value, '0');

  const bAuto = document.getElementById('bAuto');
  const bCont = document.getElementById('bCont');
  const bPrize = document.getElementById('bPrize');
  assert.equal(bPrize.classList.contains('is-hidden'), true);

  bAuto.checked = true;
  bAuto.dispatchEvent(new Event('change', { bubbles: true }));
  assert.equal(bPrize.classList.contains('is-hidden'), false);
  assert.equal(bCont.checked, false);

  bCont.checked = true;
  bCont.dispatchEvent(new Event('change', { bubbles: true }));
  assert.equal(bAuto.checked, false);
  assert.equal(bPrize.classList.contains('is-hidden'), true);
});

test('8. settings dirty pill activates on edit and clears after save', async () => {
  resetEnv();
  navTo('settings');
  const sBark = document.getElementById('sBark');
  const sDirty = document.getElementById('sDirty');
  sBark.value = 'https://api.day.app/testkey';
  sBark.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(sDirty.classList.contains('on'), true);

  document.querySelector('button[data-act="save-settings"]').click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(sDirty.classList.contains('on'), false);
  assert.equal(apiCalls[0].action, 'settings_save');
});

test('9. sched reg validates HH:MM and calls sched_reg when valid', async () => {
  resetEnv();
  navTo('sched');
  const inp = document.getElementById('st_morning');
  const regBtn = document.querySelector('#schedBox button[data-act="reg-sched"][data-kind="morning"]');

  inp.value = '25:00';
  regBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 0);
  assert.ok(document.getElementById('toast').classList.contains('on'));

  inp.value = '11:40';
  regBtn.click();
  await new Promise((r) => setTimeout(r, 0));
  assert.equal(apiCalls.length, 1);
  assert.deepEqual(apiCalls[0], { action: 'sched_reg', kind: 'morning', time: '11:40' });
});

test('10. log filtering and setBusy button disabling', async () => {
  resetEnv();
  clearConsole();
  mockLogs = {
    lines: [
      { seq: 1, t: '08:00:00', line: '✓ 签到成功' },
      { seq: 2, t: '08:00:01', line: '✗ 票据已过期' },
    ],
    running: false,
    label: '',
  };
  await pullLogs();
  assert.equal(document.getElementById('console').children.length, 2);

  document.querySelector('#it-logs button[data-lvl="err"]').click();
  assert.equal(document.getElementById('console').children.length, 1);
  assert.ok(document.getElementById('console').textContent.includes('票据已过期'));

  document.querySelector('#it-logs button[data-lvl="all"]').click();
  const lf = document.getElementById('logFilter');
  lf.value = '签到';
  lf.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(document.getElementById('console').children.length, 1);
  lf.value = '';
  lf.dispatchEvent(new Event('input', { bubbles: true }));

  setBusy(true, '测试中');
  const btns = [...document.querySelectorAll('.content .btn:not([data-nobusy])')];
  assert.ok(btns.length > 5);
  assert.equal(btns.every((b) => b.disabled), true);
  assert.equal(document.getElementById('btnStop').disabled, false);
  setBusy(false, '');
  assert.equal(btns.every((b) => !b.disabled), true);
});

test('11. appearance theme toggle and zoom buttons update DOM & CSS scale', () => {
  resetEnv();
  document.getElementById('btnTheme').click();
  assert.equal(document.documentElement.dataset.theme, 'light');
  document.getElementById('btnTheme').click();
  assert.equal(document.documentElement.dataset.theme, 'dark');

  document.querySelector('button[aria-label="放大字号"]').click();
  assert.equal(document.documentElement.style.getPropertyValue('--ui-scale'), '1.1');
  assert.equal(document.getElementById('zoomVal').textContent, '110%');
  document.getElementById('zoomVal').click();
  assert.equal(document.documentElement.style.getPropertyValue('--ui-scale'), '1');
});

test('12. dynamic HTML strings are escaped and cannot inject elements', () => {
  resetEnv();
  const bad = '<img id="xss-probe" src="x" onerror="window.__xss=1">';
  store.state.eff.recent = [{ ts: bad, label: bad, sec: 1, ok: true }];
  render();
  assert.equal(document.getElementById('xss-probe'), null);
  assert.ok(document.getElementById('runtab').textContent.includes('<img id="xss-probe"'));
});

test('13. xxl lives in the activity center tab with unified cards and merged badge', () => {
  resetEnv();
  assert.equal(document.querySelector('nav button[data-p="xxl"]'), null);
  assert.equal(document.getElementById('nb-activities').classList.contains('warn'), true);
  assert.equal(document.getElementById('at-dot-xxl').classList.contains('on'), true);

  navTo('xxl');
  assert.equal(document.querySelector('#p-activities .panel[data-act-group="xxl"]').classList.contains('bass-hidden'), false);
  assert.ok(document.getElementById('xxlParams'));
  assert.ok(document.getElementById('xxlBox'));

  const cardText = document.getElementById('xxlCards').textContent;
  assert.ok(cardText.includes('剩余体力'));
  assert.ok(cardText.includes('今日通关'));
  assert.ok(cardText.includes('当前关卡'));
  assert.equal(cardText.includes('剩余金币'), false);
  const det = document.querySelector('#xxlCards details.act-details');
  assert.ok(det);
  assert.equal(det.open, false);
});

test('14. account list aggregates by phone into dual-slot rows and keeps the GoTone badge', async () => {
  resetEnv();
  navTo('token');
  await pullState();
  // 两个配置同一个号码 → 聚合成一行，两格凭证槽
  const rows = document.querySelectorAll('#acctBox tbody tr');
  assert.equal(rows.length, 1);
  const cells = rows[0].querySelectorAll('td');
  assert.equal(cells.length, 3);
  assert.equal(cells[0].querySelector('.ph').textContent, '138****1234');
  assert.equal(cells[1].querySelector('.badge.go').textContent, '全球通');
  assert.ok([...cells[2].querySelectorAll('.badge')].some((b) => b.textContent === '普通'));
  // 两格凭证槽都还在，且各带一个凭证状态徽章
  assert.equal(cells[1].querySelectorAll('.cred-cell').length, 1);
  assert.equal(cells[2].querySelectorAll('.cred-cell').length, 1);
  assert.ok(cells[1].textContent.includes('1234.json'));
  assert.ok(cells[2].textContent.includes('fj1234.json'));
  // 旧契约：行内每个按钮都带 data-file，首个按钮仍是「编辑」
  const btns = [...rows[0].querySelectorAll('button')];
  assert.ok(btns.length >= 3);
  assert.equal(btns.every((b) => !!b.dataset.file), true);
  assert.equal(btns[0].dataset.act, 'edit-account');

  rows[0].querySelector('button[data-act="edit-account"]').click();
  assert.equal(document.getElementById('eaType').value, 'global');
  document.querySelector('#modal button[data-act="close-modal"]').click();
  assert.equal(document.getElementById('modal').classList.contains('on'), false);
});

test('24. accounts without a phone fall back to file grouping, device metadata is never invented', () => {
  resetEnv();
  navTo('token');
  store.state.raw_accounts = [
    { key: 'nophone', file: 'configs/nophone.json', plat: 'qwhdhub', phone: '', token_state: 'filled', has_bark: false },
    { key: 'shared1', file: 'configs/shared1.json', plat: 'qwhdhub', phone: '13800001111', token_state: 'filled', has_bark: false, device_group: 'A', device_model: 'iPhone11,6' },
    { key: 'shared2', file: 'configs/shared2.json', plat: 'qwhdhub', phone: '13800002222', token_state: 'filled', has_bark: false, device_group: 'A', device_model: 'iPhone11,6' },
  ];
  render();
  const rows = document.querySelectorAll('#acctBox tbody tr');
  assert.equal(rows.length, 3);
  assert.equal(rows[0].querySelector('.ph').textContent, '（未填手机号）');
  // 没有设备元数据的行不能凭空出现设备标签
  assert.equal(rows[0].querySelector('.dev-tag'), null);
  const tags = [...document.querySelectorAll('#acctBox .dev-tag')].map((t) => t.textContent);
  assert.equal(tags.length, 2);
  assert.ok(tags.every((t) => t.includes('共用设备') && t.includes('iPhone11,6')));
  // 态势条：设备分组按真实下发的数据算
  const strip = document.getElementById('credStrip').textContent;
  assert.ok(strip.includes('1'));
  assert.ok(strip.includes('存在同设备'));
  assert.equal(document.getElementById('acctNote').classList.contains('is-hidden'), false);

  // 没有任何设备元数据时明说「待同步」
  store.state.raw_accounts = [{ key: 'a', file: 'configs/a.json', plat: 'qwhdhub', phone: '13800001111', token_state: 'filled' }];
  render();
  assert.ok(document.getElementById('credStrip').textContent.includes('设备分组待同步'));
  assert.equal(document.getElementById('acctNote').classList.contains('is-hidden'), true);
});

test('24b. sms modal warns about shared devices before logging in', () => {
  resetEnv();
  navTo('token');
  store.state.raw_accounts = [
    { key: 'shared1', file: 'configs/shared1.json', plat: 'qwhdhub', phone: '13800001111', token_state: 'filled', device_group: 'A', device_model: 'iPhone11,6' },
    { key: 'shared2', file: 'configs/shared2.json', plat: 'qwhdhub', phone: '13800002222', token_state: 'filled', device_group: 'A', device_model: 'iPhone11,6' },
  ];
  render();
  document.querySelector('#acctBox button[data-act="open-sms-login"][data-file="configs/shared2.json"]').click();
  const body = document.getElementById('mBody').textContent;
  assert.ok(body.includes('同设备会话冲突预警'));
  assert.ok(body.includes('138****1111'));
  assert.ok(body.includes('iPhone11,6'));
  assert.ok(document.getElementById('mTitle').textContent.includes('尾号 2222'));
  document.querySelector('#modal button[data-act="close-modal"]').click();
  assert.equal(document.getElementById('modal').classList.contains('on'), false);
});

test('25. sms modal sends sms_send / sms_login payloads and shows errors in #mErr', async () => {
  resetEnv();
  navTo('token');
  render();
  const wait = () => new Promise((r) => setTimeout(r, 20));

  document.querySelector('#acctBox button[data-act="open-sms-login"]').click();
  assert.equal(document.getElementById('modal').classList.contains('on'), true);
  const body = document.getElementById('mBody').textContent;
  assert.ok(body.includes('138****1234'));
  assert.ok(body.includes('一次登录同时更新全国'));
  assert.ok(body.includes('错过需重登'));
  assert.ok(body.includes('验证码不落盘'));
  assert.ok(body.includes('同设备切号可能互踢'));   // 无设备元数据时的通用提示
  const code = document.getElementById('smsCode');
  assert.equal(code.getAttribute('inputmode'), 'numeric');
  assert.equal(code.getAttribute('maxlength'), '6');
  assert.equal(code.getAttribute('autocomplete'), 'off');

  // 发码失败：弹层内报错，按钮保持可用
  mockActionHandler = async () => ({ ok: false, err: '短信通道不可用' });
  document.getElementById('smsSendBtn').click();
  await wait();
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_send', config: '1234.json' });
  assert.equal(document.getElementById('mErr').classList.contains('on'), true);
  assert.ok(document.getElementById('mErr').textContent.includes('短信通道不可用'));
  assert.equal(document.getElementById('smsSendBtn').disabled, false);

  // 发码成功：60 秒倒计时，期间禁用
  mockActionHandler = async () => ({ ok: true, msg: '已发送' });
  document.getElementById('smsSendBtn').click();
  await wait();
  assert.equal(apiCalls.at(-1).action, 'sms_send');
  assert.equal(document.getElementById('smsSendBtn').disabled, true);
  assert.ok(document.getElementById('smsSendBtn').textContent.includes('后重发'));

  // 验证码不合法：不发请求，弹层内提示
  const before = apiCalls.length;
  code.value = '12a';
  document.getElementById('smsLoginBtn').click();
  await wait();
  assert.equal(apiCalls.length, before);
  assert.ok(document.getElementById('mErr').textContent.includes('验证码'));

  // 登录失败：保留输入，弹层不关
  mockActionHandler = async () => ({ ok: false, err: '验证码错误' });
  code.value = '482916';
  document.getElementById('smsLoginBtn').click();
  await wait();
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_login', config: '1234.json', code: '482916' });
  assert.equal(document.getElementById('modal').classList.contains('on'), true);
  assert.ok(document.getElementById('mErr').textContent.includes('验证码错误'));
  assert.equal(document.getElementById('smsCode').value, '482916');

  // 登录成功：关弹层、清空验证码
  mockActionHandler = async () => ({ ok: true, msg: '登录成功' });
  document.getElementById('smsLoginBtn').click();
  await wait();
  assert.equal(apiCalls.at(-1).action, 'sms_login');
  assert.equal(document.getElementById('modal').classList.contains('on'), false);
  assert.equal(document.getElementById('smsCode'), null);
});

test('25b. sms actions send config basename for configs/ relative file paths', async () => {
  resetEnv();
  navTo('token');
  store.state.raw_accounts = [
    { key: '3239', file: 'configs\\3239.json', plat: 'qwhdhub', phone: '13800001234', token_state: 'filled' },
  ];
  mockState.raw_accounts = structuredClone(store.state.raw_accounts);   // act 成功后 pullState 不把自定义账号冲掉
  mockActionHandler = async () => ({ ok: true, msg: 'ok' });
  render();
  const btn = document.querySelector('#acctBox button[data-act="open-sms-login"]');
  assert.equal(btn.dataset.file, 'configs\\3239.json');
  btn.click();
  document.getElementById('smsSendBtn').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(apiCalls.at(-1).action, 'sms_send');
  assert.equal(apiCalls.at(-1).config, '3239.json');

  document.querySelector('#modal button[data-act="close-modal"]').click();
  document.getElementById('smsCode');
  document.querySelector('#acctBox button[data-act="open-sms-login"]').click();
  document.getElementById('smsCode').value = '482916';
  document.getElementById('smsLoginBtn').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(apiCalls.at(-1).action, 'sms_login');
  assert.equal(apiCalls.at(-1).config, '3239.json');
  assert.equal(apiCalls.at(-1).code, '482916');
});

test('26. sms verification code is never written to web storage', async () => {
  resetEnv();
  navTo('token');
  render();
  const wait = () => new Promise((r) => setTimeout(r, 20));
  const CODE = '482916';

  document.getElementById('btnSmsLogin').click();
  assert.equal(document.getElementById('modal').classList.contains('on'), true);
  mockActionHandler = async () => ({ ok: true, msg: '已发送' });
  document.getElementById('smsSendBtn').click();
  await wait();
  document.getElementById('smsCode').value = CODE;
  mockActionHandler = async () => ({ ok: true, msg: '登录成功' });
  document.getElementById('smsLoginBtn').click();
  await wait();

  const dump = (st) => {
    const out = [];
    for (let i = 0; i < st.length; i++) {
      const k = st.key(i);
      out.push(String(k), String(st.getItem(k)));
    }
    return out.join('|');
  };
  assert.equal(dump(localStorage).includes(CODE), false);
  assert.equal(dump(sessionStorage).includes(CODE), false);
  assert.equal(String(document.cookie || '').includes(CODE), false);
  assert.equal(document.getElementById('console').textContent.includes(CODE), false);
});

test('27. page sms entry gates the login button and maps BASS-only accounts to a HAR hint', async () => {
  resetEnv();
  navTo('token');
  render();
  const wait = () => new Promise((r) => setTimeout(r, 20));
  const sel = document.getElementById('smsTarget');
  const code = document.getElementById('smsPageCode');
  const send = document.getElementById('btnSmsPageSend');
  const login = document.getElementById('btnSmsPageLogin');

  assert.equal(sel.value, '1234.json');
  assert.equal(login.disabled, true);          // 没验证码不能登录
  assert.equal(send.disabled, false);
  code.value = '123';
  code.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(login.disabled, true);
  code.value = '482916';
  code.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(login.disabled, false);

  mockActionHandler = async () => ({ ok: true, msg: '已发送' });
  send.click();
  await wait();
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_send', config: '1234.json' });
  assert.equal(send.disabled, true);
  assert.ok(send.textContent.includes('后重发'));

  mockActionHandler = async () => ({ ok: true, msg: '登录成功' });
  login.click();
  await wait();
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_login', config: '1234.json', code: '482916' });
  assert.equal(code.value, '');
  assert.equal(login.disabled, true);

  // 只有福建配置的号码：映射不到全国配置 → 明确提示需先用 HAR 导入，按钮保持禁用
  store.state.raw_accounts = [
    { key: 'fj9', file: 'configs_fj/fj9.json', plat: 'BASS', phone: '13900009999', token_state: 'filled' },
  ];
  render();
  const opts = [...document.getElementById('smsTarget').options];
  assert.equal(opts.length, 1);
  assert.equal(opts[0].disabled, true);
  assert.ok(opts[0].textContent.includes('需先用 HAR 导入'));
  assert.equal(document.getElementById('btnSmsPageSend').disabled, true);
  assert.equal(document.getElementById('btnSmsPageLogin').disabled, true);
  document.getElementById('btnSmsLogin').click();
  assert.ok(document.getElementById('mBody').textContent.includes('需先用 HAR 导入'));
  document.querySelector('#modal button[data-act="close-modal"]').click();
});

test('28. HAR import controls survive the redesign in settings', () => {
  resetEnv();
  navTo('settings', 'har');
  render();
  assert.equal(document.getElementById('st-har').classList.contains('on'), true);
  for (const id of ['harDrop', 'harFile', 'harKey', 'harPasteBox', 'harPaste', 'harOut', 'btnHarImport', 'harProg', 'harProgBar', 'harFileInfo']) {
    assert.ok(document.getElementById(id), '缺少 ' + id);
  }
  assert.ok(document.querySelector('#st-har [data-act="import-har"]'));
  assert.ok(document.querySelector('#st-har [data-act="import-har-paste"]'));
  assert.equal(document.querySelectorAll('#st-har [data-act="har-scan"]').length, 2);
  assert.ok(document.querySelector('#p-workspace [data-act="open-new-account"]'));
  // 忙态不能把 HAR 导入按钮置灰
  const imp = document.getElementById('btnHarImport');
  assert.equal(imp.hasAttribute('data-nobusy'), true);
});

test('15. luck/xunbao/flowbank show compact cards for live accounts only', () => {
  resetEnv();
  const ymd = mockState.xxl.fj1234.day;
  store.state.luck = {
    '1234': { phone: '1380****1234', surplus: 2, today_wins: 1, updated: `${ymd} 09:00`, today_draws: 0, recent: [],
      last_prizes: [{ at: `${ymd} 09:00:00`, name: '5元话费券（无门槛）' }, { at: `${ymd} 09:00:02`, name: '满30减5话费券' }] },
    '9243': { phone: '1380****9243', surplus: 1, today_wins: 0, updated: `${ymd} 09:00`, today_draws: 0, recent: [] },
  };
  store.state.xunbao = {
    '1234': { phone: '1380****1234', seq: 3, total: 29, dice: 2, updated: `${ymd} 09:00` },
    '9243': { phone: '1380****9243', seq: 1, total: 29, dice: 0, updated: `${ymd} 09:00` },
  };
  store.state.flowbank = {
    fj1234: { phone: '13800001234', updated: `${ymd} 09:00`, tasks: [{ name: 'a', flow: '1G', done: false }, { name: 'b', flow: '500M', done: true }] },
  };
  render();
  const luck = document.getElementById('luckBox');
  const xb = document.getElementById('xunbaoBox');
  assert.equal(luck.querySelectorAll('.act-card').length, 1);
  assert.equal(xb.querySelectorAll('.act-card').length, 1);
  assert.equal(luck.textContent.includes('9243'), false);
  // 有门槛的奖品放进折叠的「有门槛」里，无门槛的直接显示
  const gatedDet = luck.querySelector('details.act-details details.act-details');
  assert.ok(gatedDet);
  assert.equal(gatedDet.open, false);
  assert.ok(gatedDet.textContent.includes('满30减5'));
  assert.equal(luck.querySelector('.tablewrap').textContent.includes('5元话费券（无门槛）'), true);
  assert.equal(luck.querySelector('details.act-details > .act-details-body > .tablewrap').textContent.includes('满30减5'), false);
  assert.equal(xb.textContent.includes('9243'), false);
  assert.ok(document.querySelector('#fbTasks .act-card details.act-details'));

  // manual-run extras are folded; the five per-panel guides are merged into one
  const adv = document.querySelector('#p-activities details.bass-adv');
  assert.ok(adv);
  assert.equal(adv.open, false);
  assert.ok(adv.querySelector('#bFeed'));
  assert.equal(document.querySelectorAll('#p-activities details.guide').length, 3);
  assert.ok(document.getElementById('bassGuide'));
});

test('16. non-2xx JSON state is treated as failure and polling continues', async () => {
  resetEnv();
  const prev = store.state;
  const envBox = document.getElementById('envBox');
  envBox.textContent = '';
  // 403 但 body 是合法 JSON：以前会被当成正常状态写进 store，随后 task.running 抛 TypeError
  stateResponseOverride = { ok: false, status: 403, json: async () => ({ error: 'forbidden' }) };

  await pullState();
  assert.equal(store.state, prev, '失败响应不能覆盖上次有效状态');
  assert.ok(envBox.textContent.includes('403'), '应走失败提示分支');

  const delays = await runOneTick();
  assert.ok(delays.includes(15000), '失败后仍要安排下一次轮询');

  // 恢复成功后应能正常写入，并重置失败计数
  stateResponseOverride = null;
  await pullState();
  assert.notEqual(store.state, prev);
  assert.equal(store.state.task.running, false);
});

test('17. a thrown pullState error still schedules the next poll', async () => {
  resetEnv();
  stateFetchError = new Error('network down');
  const delays = await runOneTick();
  assert.ok(delays.includes(15000), 'pullState 抛错后不能停止轮询');

  stateFetchError = null;
  await pullState();
  assert.equal(store.state.task.running, false);
});

let _fakeTimerSeq = 100000;
// 手动驱动的假定时器：返回 { timers, cleared, fire(ms), restore() }
function fakeTimers() {
  const realSetTimeout = globalThis.setTimeout;
  const realClearTimeout = globalThis.clearTimeout;
  const timers = [];
  const cleared = new Set();
  // id 全局递增：模块里残留的旧计时器 id（_pollTimer）不能和本轮的新 id 撞上
  globalThis.setTimeout = (fn, ms) => { const id = ++_fakeTimerSeq; timers.push({ id, fn, ms }); return id; };
  globalThis.clearTimeout = (id) => { if (id != null) cleared.add(id); };
  return {
    timers, cleared,
    fire(ms) { timers.filter((t) => t.ms === ms && !cleared.has(t.id)).forEach((t) => { cleared.add(t.id); t.fn(); }); },
    restore() { globalThis.setTimeout = realSetTimeout; globalThis.clearTimeout = realClearTimeout; },
  };
}
const flush = () => new Promise((r) => setImmediate(r));

test('18. an exception thrown while rendering logs still schedules the next poll', async () => {
  resetEnv();
  // lines 里混进 null：pullLogs 在渲染阶段抛 TypeError，tick 真正收到 rejection
  mockLogs = { lines: [null], running: false, label: '' };
  const delays = await runOneTick();
  assert.ok(delays.includes(15000), 'pullLogs 抛错后不能停止轮询');
  mockLogs = { lines: [], running: false, label: '' };
  await pullLogs();  // in-flight 标志已释放，再调不会被跳过或抛错
});

test('19. a hanging logs request times out and polling continues', async () => {
  resetEnv();
  logsFetchImpl = () => new Promise(() => {});  // 永不返回
  const ft = fakeTimers();
  try {
    kickPoll(true);
    const kick = ft.timers.find((t) => t.ms === 160);
    const running = kick.fn();
    await flush();
    ft.fire(10000);  // 触发请求超时
    await running;
    assert.ok(ft.timers.some((t) => t.ms === 15000), '日志请求挂起时也要安排下一轮');
  } finally {
    ft.restore();
    logsFetchImpl = null;
  }
  await pullLogs();  // 超时后 in-flight 标志已释放
});

test('20. a stale hidden-page poll does not cancel the poll scheduled on becoming visible', async () => {
  resetEnv();
  let vis = 'hidden';
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => vis });
  logsFetchImpl = () => new Promise(() => {});
  const ft = fakeTimers();
  try {
    kickPoll(true);
    const oldRound = ft.timers.find((t) => t.ms === 160).fn();  // 隐藏时发出的一轮，卡在日志请求上
    await flush();
    vis = 'visible';
    kickPoll(true);  // visibilitychange → 新的调度
    const fresh = ft.timers[ft.timers.length - 1];
    assert.equal(fresh.ms, 160);
    ft.fire(10000);
    await oldRound;
    assert.equal(ft.cleared.has(fresh.id), false, '旧一轮不能清掉切回可见后的新调度');
    assert.equal(ft.timers.some((t) => t.ms === 15000 || t.ms === 60000), false, '旧一轮不应再自行调度');
  } finally {
    ft.restore();
    logsFetchImpl = null;
    delete document.visibilityState;
  }
});

test('21. repeated 401/403 responses show an access error and never arm the auto-reload', async () => {
  resetEnv();
  const envBox = document.getElementById('envBox');
  const prev = store.state;
  let storageOk = true;
  try { sessionStorage.removeItem('cmcc_fail_reloaded'); } catch (_) { storageOk = false; }
  for (const status of [403, 403, 401, 403, 403, 403]) {
    stateResponseOverride = { ok: false, status, json: async () => ({ err: 'forbidden' }) };
    await pullState();
  }
  assert.ok(envBox.textContent.includes('拒绝访问'), '应走认证失败提示');
  assert.equal(store.state, prev);
  if (storageOk) assert.equal(sessionStorage.getItem('cmcc_fail_reloaded'), null, '认证失败不能触发自愈刷新');
  stateResponseOverride = null;
  await pullState();
});

test('22. with sessionStorage unavailable, 401/403 never reloads while real failures still self-heal', async () => {
  resetEnv();
  const realStorage = globalThis.sessionStorage;
  const hadLocation = 'location' in globalThis;
  const realLocation = globalThis.location;
  let reloads = 0;
  const boom = () => { throw new Error('storage disabled'); };
  globalThis.sessionStorage = { getItem: boom, setItem: boom, removeItem: boom };
  globalThis.location = { reload: () => { reloads++; }, hash: '' };
  try {
    for (const status of [403, 401, 403, 403, 403, 403, 403]) {
      stateResponseOverride = { ok: false, status, json: async () => ({ err: 'forbidden' }) };
      await pullState();
    }
    assert.equal(reloads, 0, '认证失败在存储不可用时也不能自动刷新');
    // 对照：真正的服务异常仍走自愈分支（证明刷新探针确实生效）
    for (let i = 0; i < 5; i++) {
      stateResponseOverride = { ok: false, status: 500, json: async () => ({}) };
      await pullState();
    }
    assert.ok(reloads >= 1, '非认证失败累计 5 次仍应触发自愈');
    // 恢复成功后重新写入状态
    stateResponseOverride = null;
    const before = store.state;
    await pullState();
    assert.notEqual(store.state, before);
    assert.equal(store.state.task.running, false);
  } finally {
    stateResponseOverride = null;
    globalThis.sessionStorage = realStorage;
    if (hadLocation) globalThis.location = realLocation; else delete globalThis.location;
  }
});

test('23. a hanging state body without AbortController times out and polling continues', async () => {
  resetEnv();
  const realAbort = globalThis.AbortController;
  delete globalThis.AbortController;
  stateResponseOverride = { ok: true, status: 200, json: () => new Promise(() => {}) };  // 响应体永不读完
  const ft = fakeTimers();
  try {
    kickPoll(true);
    const running = ft.timers.find((t) => t.ms === 160).fn();
    await flush();
    ft.fire(10000);
    await running;
    assert.ok(ft.timers.some((t) => t.ms === 15000), '状态响应体挂起时也要安排下一轮');
    assert.ok(document.getElementById('envBox').textContent.includes('请求超时'));
  } finally {
    ft.restore();
    globalThis.AbortController = realAbort;
    stateResponseOverride = null;
  }
  await pullState();  // in-flight 标志已释放
  assert.equal(store.state.task.running, false);
});

test('29. v3.3 layout cleanup: 4 metrics, WIP fold, activity order, expired badge, device dedup', () => {
  resetEnv();
  assert.equal((htmlSrc.match(/skel-kpi/g) || []).length, 4);
  const wipDet = document.querySelector('#wipPanel details.wip-details');
  assert.ok(wipDet);
  assert.equal(wipDet.open, false);
  const actGroups = [...document.querySelectorAll('#p-activities .panel[data-act-group]')].map((p) => p.dataset.actGroup);
  assert.deepEqual(actGroups, ['daily', 'manual', 'luck', 'xunbao', 'flowbank', 'xxl', 'seckill', 'extra']);

  // 全国票据过期：侧栏点亮工作台角标，卡片置顶并给出唯一一个「短信续登（双出）」入口
  const today = new Date();
  const ymdToday = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`;
  store.state.raw_accounts[0].stats = { token_qwhd: 'expired', token_qwhd_at: '11-29 08:00', last_run: '11-29 08:00', today_signed_qwhd: ymdToday };
  render();
  assert.equal(document.getElementById('nb-workspace').classList.contains('bad'), true);
  const card = document.querySelector('#phoneHost .pcard');
  assert.ok(card.classList.contains('is-bad'));
  const smsBtns = card.querySelectorAll('button[data-act="open-dr"][data-sms="1"]');
  assert.equal(smsBtns.length, 1);
  assert.ok(smsBtns[0].textContent.includes('短信续登（双出）'));
  smsBtns[0].click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), true);
  assert.ok(document.getElementById('drSmsCode'));
  assert.equal(document.querySelector('#drBtnSend').dataset.file, '1234.json');
  document.getElementById('btnDrClose').click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), false);

  // 设备分组：xk_shared_with 存 key，device_group 合并 phone → 同一号不能重复出现，也不能残留裸尾号
  store.state.raw_accounts = [
    { key: '4167', file: 'configs/4167.json', plat: 'qwhdhub', phone: '13900004167', token_state: 'filled', device_group: 'G1', device_model: 'iPhone15,3', xk_shared_with: ['5056'], stats: {} },
    { key: '5056', file: 'configs/5056.json', plat: 'qwhdhub', phone: '13900005056', token_state: 'filled', device_group: 'G1', device_model: 'iPhone15,3', xk_shared_with: ['4167'], stats: {} },
    { key: '4167', file: 'configs_fj/4167.json', plat: 'BASS', phone: '13900004167', token_state: 'filled', stats: {} },
  ];
  render();
  const note = document.getElementById('acctNote').textContent;
  assert.ok(note.includes('139****5056'));
  assert.ok(note.includes('139****4167'));
  assert.equal(/(^|[\s/：])5056([\s/。]|$)/.test(note), false, note);
  assert.equal(/(^|[\s/：])4167([\s/。]|$)/.test(note), false, note);
  const strip = document.getElementById('credStrip').textContent;
  assert.ok(strip.includes('2') && strip.includes('共用'));
});

test.after(() => {
  dom.window.close();
});
