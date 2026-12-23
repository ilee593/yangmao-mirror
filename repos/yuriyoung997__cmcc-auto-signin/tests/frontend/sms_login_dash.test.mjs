// 总览页（#p-dash）短信续登联动：待办项 + 账号卡片上的「短信续登」入口。
// 与 ui.test.mjs 各自独立启动一份 JSDOM + fetch mock，互不影响。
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

let mockState = null;

globalThis.fetch = async (url) => {
  const u = String(url);
  if (u.startsWith('/api/state')) {
    return { ok: true, status: 200, json: async () => structuredClone(mockState) };
  }
  if (u.startsWith('/api/logs')) {
    return { ok: true, status: 200, json: async () => ({ lines: [], running: false, label: '' }) };
  }
  if (u.startsWith('/api/action')) {
    return { json: async () => ({ ok: true, msg: 'ok' }) };
  }
  if (u.startsWith('/api/check_update')) {
    return { json: async () => ({ current: '1.0', latest: '1.0', has_update: false }) };
  }
  throw new Error('Unexpected fetch: ' + u);
};

const { boot, pullState, navTo } = await import('../../static/app.js');

boot({ autoPoll: false });

const today = new Date();
const p2 = (n) => String(n).padStart(2, '0');
const YMD = `${today.getFullYear()}-${p2(today.getMonth() + 1)}-${p2(today.getDate())}`;
// tokState 用「MM-DD HH:MM」判断凭证年龄，超过有效期就降级成 stale；正常号必须给新鲜时间戳
const mdhm = (offsetMin = 0) => {
  const d = new Date(Date.now() - offsetMin * 60000);
  return `${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
};

// 全国配置的文件名以后端 scan_accounts 的口径为准：configs/<尾号>.json
const Q_FILE = 'configs/3239.json';
const Q_KEY = '3239';
const FJ_FILE = 'configs_fj/fj3239.json';
const FJ_KEY = 'fj3239';
const ORPHAN_PHONE = '13900009001';   // 只有福建 BASS、没有全国配置
const ORPHAN_FJ_FILE = 'configs_fj/fj9001.json';
const OK_PHONE = '13700001111';       // 两份凭证都正常，不该出现任何续登按钮

function rawAcct({ key, file, plat, phone, token_state = 'filled', stats = {} }) {
  return {
    key, file, plat, phone, token_state,
    account_type: 'normal', has_bark: false,
    stats_key: `${plat}:${key}`,
    stats,
  };
}

function makeState() {
  const qExpired = rawAcct({
    key: Q_KEY, file: Q_FILE, plat: 'qwhdhub', phone: '13800003239',
    stats: { token_qwhd: 'expired', last_run: '11-29 08:00', today_signed_qwhd: YMD },
  });
  const fjExpired = rawAcct({
    key: FJ_KEY, file: FJ_FILE, plat: 'BASS', phone: '13800003239',
    stats: { token_bass: 'expired', last_run: '11-29 08:00', today_signed_bass: YMD },
  });
  const fjOrphan = rawAcct({
    key: 'fj9001', file: ORPHAN_FJ_FILE, plat: 'BASS', phone: ORPHAN_PHONE,
    stats: { token_bass: 'expired', last_run: '11-29 08:00', today_signed_bass: YMD },
  });
  const qOk = rawAcct({
    key: '1111', file: 'configs/1111.json', plat: 'qwhdhub', phone: OK_PHONE,
    stats: { token_qwhd: 'ok', token_qwhd_at: mdhm(10), last_run: mdhm(10), today_signed_qwhd: YMD },
  });
  const fjOk = rawAcct({
    key: 'fj1111', file: 'configs_fj/fj1111.json', plat: 'BASS', phone: OK_PHONE,
    stats: { token_bass: 'ok', token_bass_at: mdhm(10), last_run: mdhm(10), today_signed_bass: YMD },
  });
  const raw = [qExpired, fjExpired, fjOrphan, qOk, fjOk];
  return {
    version: '1.8',
    env: { ok: true },
    task: { running: false, label: '' },
    raw_accounts: raw,
    accounts: [
      { phone: '13800003239', plats: { qwhdhub: qExpired, BASS: fjExpired } },
      { phone: ORPHAN_PHONE, plats: { BASS: fjOrphan } },
      { phone: OK_PHONE, plats: { qwhdhub: qOk, BASS: fjOk } },
    ],
    stats: {},
    seckill_sessions: [],
    daily: {}, xunbao: {}, luck: {}, xxl: {}, flowbank: {},
    sched: [], sched_read_ok: true, sched_cn: {},
    awards: { today: {}, month: {}, by_day: {}, by_plat: {}, by_day_plat: {}, fee_day: {}, fee_day_plat: {}, recent: [], recent_total: 0 },
    eff: { total_runs: 0, recent: [] },
    policy: {}, settings: {}, mail: {},
  };
}

async function loadState(state) {
  mockState = state;
  navTo('dash');
  await pullState();
}

const maskLocal = (p) => (String(p).length === 11 ? p.slice(0, 3) + '****' + p.slice(7) : String(p));
const cardOf = (phone) => {
  const card = [...document.querySelectorAll('#phoneHost .pcard')]
    .find((el) => (el.querySelector('.pcard-phone')?.textContent || '').includes(maskLocal(phone)));
  assert.ok(card, `缺少号码 ${phone} 的账号卡片`);
  return card;
};

test('todo 列出过期的全国票据，并给出指向全国配置的短信续登按钮', async () => {
  await loadState(makeState());

  const todo = document.getElementById('todoBox');
  assert.ok(todo.textContent.includes('全国票据已过期'), '待办应提示全国票据已过期');
  assert.ok(todo.textContent.includes('138****3239'), '待办应列出脱敏号码');

  const btn = todo.querySelector(`button[data-act="open-sms-login"][data-file="${Q_FILE}"]`);
  assert.ok(btn, '待办里应有该号码的短信续登按钮');
  assert.equal(btn.textContent.trim(), '短信续登');
  assert.equal(btn.hasAttribute('data-nobusy'), true);
  // 绝不能把福建配置当成登录目标
  assert.equal(todo.querySelector(`button[data-act="open-sms-login"][data-file="${FJ_FILE}"]`), null);
  // 没有内联事件
  assert.equal(todo.querySelector('[onclick]'), null);
});

test('过期卡通过抽屉短信续登：data-file 指向全国配置，孤儿号只引导导 HAR', async () => {
  await loadState(makeState());

  const card = cardOf('13800003239');
  const btn = card.querySelector('button[data-act="open-dr"][data-sms="1"]');
  assert.ok(btn, '过期卡应给出短信续登入口');
  assert.ok(btn.textContent.includes('双出'));
  btn.click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), true);
  assert.ok(document.getElementById('drSmsCode'));
  assert.equal(document.querySelector('#drBtnSend').dataset.file, Q_FILE,
    '必须指向全国配置，而不是 configs_fj');
  assert.equal(document.querySelector('#drBtnLogin').dataset.file, Q_FILE);
  assert.ok(document.getElementById('drBody').textContent.includes('一次双出'));
  document.getElementById('btnDrClose').click();

  // 只有福建、没有全国配置：不能给出会调用错误文件的续登按钮，只引导导入 HAR
  const orphan = cardOf(ORPHAN_PHONE);
  assert.equal(orphan.querySelector('[data-act="open-dr"][data-sms="1"]'), null);
  assert.ok(orphan.textContent.includes('导入 HAR 补全'));
  orphan.click();
  assert.ok(document.getElementById('drBody').textContent.includes('没有全国签到配置'));
  assert.equal(document.getElementById('drSmsCode'), null);
  document.getElementById('btnDrClose').click();
});

test('凭证正常的号码不出现短信续登入口；4 格 KPI 仍带真实分层', async () => {
  await loadState(makeState());

  const okCard = cardOf(OK_PHONE);
  assert.equal(okCard.querySelector('[data-act="open-dr"][data-sms="1"]'), null, '正常号不该有续登入口');
  assert.equal(okCard.textContent.includes('需 HAR'), false);
  const quick = okCard.querySelector('button[data-act="dr-run"][data-kind="qwhd"]');
  assert.ok(quick, '正常卡保留单号快捷执行按钮');
  assert.equal(quick.dataset.key, '1111');
  assert.equal(document.getElementById('phoneHost').textContent.includes('饲料'), false);

  const metrics = document.querySelectorAll('#metricsHost .metric');
  assert.equal(metrics.length, 4);
  const text = document.getElementById('metricsHost').textContent;
  for (const word of ['本月流量', '本日流量', '本月话费', '本日话费', '月包', '券包', '日包', '大额'])
    assert.ok(text.includes(word), '缺少 ' + word);
});

test('过期号码很多时待办只摆前几个按钮，其余给数量提示', async () => {
  const state = makeState();
  const many = Array.from({ length: 6 }, (_, i) => {
    const tail = String(5000 + i);
    return rawAcct({
      key: tail, file: `configs/${tail}.json`, plat: 'qwhdhub', phone: `1380000${tail}`,
      stats: { token_qwhd: 'expired', last_run: '11-29 08:00', today_signed_qwhd: YMD },
    });
  });
  state.raw_accounts = many;
  state.accounts = [{ phone: '13800005000', plats: { qwhdhub: many[0] } }];
  await loadState(state);

  const todo = document.getElementById('todoBox');
  const btns = todo.querySelectorAll('button[data-act="open-sms-login"]');
  assert.ok(btns.length > 0 && btns.length <= 3, `待办按钮数量应受限：${btns.length}`);
  assert.ok(todo.textContent.includes('等 6 个'), '文案应给出其余数量提示');
});

test('没有过期数据时不误报：待办不出现续登入口', async () => {
  const state = makeState();
  state.raw_accounts = state.raw_accounts.filter((a) => a.phone === OK_PHONE);
  state.accounts = state.accounts.filter((g) => g.phone === OK_PHONE);
  await loadState(state);

  const todo = document.getElementById('todoBox');
  assert.equal(todo.querySelector('button[data-act="open-sms-login"]'), null);
  assert.equal(todo.textContent.includes('全国票据已过期'), false);
  assert.equal(todo.textContent.includes('全国凭证未配置'), false);
});

test.after(() => {
  dom.window.close();
});
