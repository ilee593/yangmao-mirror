// v3.3 四页控制台：工作台 / 抽屉短信双出 / 到账台账（真实 v3 数据结构）。
// 独立 JSDOM + fetch mock，与 ui.test.mjs 的旧样例数据无关。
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

let apiCalls = [];
let mockState = null;
let mockAction = null;

globalThis.fetch = async (url, init = {}) => {
  const u = String(url);
  if (u.startsWith('/api/state')) {
    return { ok: true, status: 200, json: async () => structuredClone(mockState) };
  }
  if (u.startsWith('/api/logs')) {
    return { ok: true, status: 200, json: async () => ({ lines: [], running: false, label: '' }) };
  }
  if (u.startsWith('/api/action')) {
    const body = JSON.parse(init.body || '{}');
    apiCalls.push(body);
    return { json: async () => (mockAction ? mockAction(body) : { ok: true, msg: 'ok' }) };
  }
  if (u.startsWith('/api/check_update')) {
    return { json: async () => ({ current: '1.0', latest: '1.0', has_update: false }) };
  }
  throw new Error('Unexpected fetch: ' + u);
};

const { boot, navTo, pullState } = await import('../../static/app.js');
boot({ autoPoll: false });

const p2 = (n) => String(n).padStart(2, '0');
const now = new Date();
const TODAY = `${now.getFullYear()}-${p2(now.getMonth() + 1)}-${p2(now.getDate())}`;
const MONTH = TODAY.slice(0, 7);
const PREV = new Date(now.getFullYear(), now.getMonth() - 1, 15);
const PREV_DAY = `${PREV.getFullYear()}-${p2(PREV.getMonth() + 1)}-${p2(PREV.getDate())}`;
const mdhm = (offsetMin = 5) => {
  const d = new Date(Date.now() - offsetMin * 60000);
  return `${p2(d.getMonth() + 1)}-${p2(d.getDate())} ${p2(d.getHours())}:${p2(d.getMinutes())}`;
};
const P1 = '13800003239';
const P2 = '13900004167';
const HIST = '13700009999';
const mask = (p) => p.slice(0, 3) + '****' + p.slice(7);

function raw(key, file, plat, phone, extra = {}) {
  return { key, file, plat, phone, token_state: 'filled', account_type: 'normal',
           has_bark: false, has_sendkey: false, has_pushplus: false,
           device_group: '', device_model: '', xk_shared_with: [], stats: {}, ...extra };
}

function makeState() {
  const r1q = raw('3239', 'configs/3239.json', 'qwhdhub', P1, {
    device_group: 'A', device_model: 'iPhone18,2', xk_shared_with: ['4167'],
    account_type: 'global', has_bark: true,
    stats: { token_qwhd: 'ok', token_qwhd_at: mdhm(), last_run: mdhm(),
             today_signed_qwhd: TODAY, today_signed_bass: TODAY },
  });
  const r1b = raw('3239', 'configs_fj/3239.json', 'BASS', P1, {
    has_bark: true,
    stats: { token_bass: 'ok', token_bass_at: mdhm(), last_run: mdhm(), today_signed_bass: TODAY },
  });
  const r2q = raw('4167', 'configs/4167.json', 'qwhdhub', P2, {
    device_group: 'A', device_model: 'iPhone18,2', xk_shared_with: ['3239'],
    stats: { token_qwhd: 'ok', token_qwhd_at: mdhm(), last_run: mdhm(), today_signed_qwhd: TODAY },
  });
  const rawAccounts = [r1q, r1b, r2q];
  const records = [
    { at: `${TODAY} 10:00`, phone: P1, tail: '3239', src: '环闽寻宝', name: '7GB流量券包', kind: 'flow', mb: 7168, yuan: 0, bucket: 'pack', voucher: true },
    { at: `${TODAY} 10:01`, phone: P1, tail: '3239', src: '游戏币', name: '100MB流量日包券', kind: 'flow', mb: 100, yuan: 0, bucket: 'day', voucher: true },
    { at: `${TODAY} 10:02`, phone: P1, tail: '3239', src: '游戏币', name: '100MB流量日包券', kind: 'flow', mb: 100, yuan: 0, bucket: 'day', voucher: true },
    { at: `${TODAY} 10:03`, phone: P1, tail: '3239', src: '游戏币', name: '0.1元话费兑换券', kind: 'fee', mb: 0, yuan: 0.1, bucket: 'fee', voucher: true },
    { at: `${TODAY} 10:04`, phone: P1, tail: '3239', src: '累计签到', name: '5GB流量月包券', kind: 'flow', mb: 5120, yuan: 0, bucket: 'month', voucher: true },
    { at: `${TODAY} 10:05`, phone: P1, tail: '3239', src: '游戏币', name: '7元无门槛话费券', kind: 'fee', mb: 0, yuan: 7, bucket: 'fee', voucher: true },
    { at: `${TODAY} 10:06`, phone: P2, tail: '4167', src: '游戏币', name: '100MB流量日包', kind: 'flow', mb: 100, yuan: 0, bucket: 'day', voucher: false },
    { at: `${TODAY} 10:07`, phone: HIST, tail: '9999', src: '游戏币', name: '2GB流量日包券', kind: 'flow', mb: 2048, yuan: 0, bucket: 'day', voucher: true },
    { at: `${PREV_DAY} 09:00`, phone: HIST, tail: '9999', src: '游戏币', name: '1GB流量月包券', kind: 'flow', mb: 1024, yuan: 0, bucket: 'month', voucher: true },
  ];
  return {
    version: '1.9',
    env: { ok: true },
    task: { running: false, label: '' },
    raw_accounts: rawAccounts,
    accounts: [
      { phone: P1, plats: { qwhdhub: r1q, BASS: r1b } },
      { phone: P2, plats: { qwhdhub: r2q } },
    ],
    stats: {},
    seckill_sessions: [],
    daily: {}, xunbao: {}, luck: {}, xxl: {}, flowbank: {},
    sched: [], sched_read_ok: true, sched_cn: {},
    awards: { today: {}, month: {}, recent: [], recent_total: 0 },
    eff: { total_runs: 1, success_rate: 100, machine_sec: 10, saved_min: 1, today_runs: 1,
           recent: [{ ts: `${TODAY} 10:00`, label: '晨间签到', sec: 10, ok: true }] },
    policy: {}, settings: {}, mail: {},
    v3: {
      month: MONTH, today: TODAY,
      kpi: {
        month: { flow_mb: 14636, month_pkg_mb: 5120, pack_mb: 7168, day_mb: 2348,
                 fee_count: 2, fee_yuan: 7.1, fee_big_count: 1, fee_big_yuan: 7,
                 fee_small_count: 1, fee_small_yuan: 0.1 },
        today: { flow_mb: 14636, month_pkg_mb: 5120, pack_mb: 7168, day_mb: 2348,
                 fee_count: 2, fee_yuan: 7.1, fee_big_count: 1, fee_big_yuan: 7,
                 fee_small_count: 1, fee_small_yuan: 0.1 },
      },
      accounts: [
        { id: '4167', key: '4167', phone: P2, tail: '4167', region: '福建·厦门', type: 'normal',
          device_group: 'A', device_model: 'iPhone18,2', shared_with: [P1],
          has_nat: true, has_bass: false, has_bark: false, has_sendkey: false, has_pushplus: false,
          nat_file: 'configs/4167.json', bass_file: '', nat_key: '4167', bass_key: '',
          last_run: mdhm(), last_error: '福建 BASS 未配置；全国 app_token 有效',
          earn: { month_mb: 100, month_pkg_mb: 0, pack_mb: 0, day_mb: 100, today_mb: 100,
                  month_yuan: 0, month_fee_n: 0, today_yuan: 0, today_fee_n: 0 },
          hist: [0, 0, 0, 0, 0, 0, 100] },
        { id: '3239', key: '3239', phone: P1, tail: '3239', region: '福建·福州', type: 'global',
          device_group: 'A', device_model: 'iPhone18,2', shared_with: [P2],
          has_nat: true, has_bass: true, has_bark: true, has_sendkey: false, has_pushplus: false,
          nat_file: 'configs/3239.json', bass_file: 'configs_fj/3239.json',
          nat_key: '3239', bass_key: '3239', last_run: mdhm(), last_error: '',
          earn: { month_mb: 12488, month_pkg_mb: 5120, pack_mb: 7168, day_mb: 200, today_mb: 12488,
                  month_yuan: 7.1, month_fee_n: 2, today_yuan: 7.1, today_fee_n: 2 },
          hist: [0, 0, 0, 0, 0, 0, 12488] },
      ],
      ledger: { records },
      source_mix: {
        all: [{ name: '环闽寻宝', mb: 7168 }, { name: '累计签到', mb: 5120 }, { name: '游戏币', mb: 2348 }],
        by_phone: {
          [P1]: [{ name: '环闽寻宝', mb: 7168 }, { name: '累计签到', mb: 5120 }, { name: '游戏币', mb: 300 }],
          [P2]: [{ name: '游戏币', mb: 100 }],
          [HIST]: [{ name: '游戏币', mb: 2048 }],
        },
      },
    },
  };
}

async function loadState(state) {
  mockState = state || makeState();
  apiCalls = [];
  mockAction = null;
  navTo('workspace');
  await pullState();
}

function cardOf(phone) {
  const card = [...document.querySelectorAll('#phoneHost .pcard')]
    .find((el) => (el.querySelector('.pcard-phone')?.textContent || '').includes(mask(phone)));
  assert.ok(card, `缺少号码 ${phone} 的卡片`);
  return card;
}

test('v3 工作台：4 格真实分层 KPI + 异常置顶卡片 + 单号收益 + 搜索/列表/设备视图', async () => {
  await loadState();

  const metrics = [...document.querySelectorAll('#metricsHost .metric')];
  assert.equal(metrics.length, 4);
  const mtext = document.getElementById('metricsHost').textContent;
  assert.ok(mtext.includes('14.3') && mtext.includes('GB'), mtext);
  assert.ok(mtext.includes('月包 5G · 券包 7G · 日包 2.3G'), mtext);
  assert.ok(mtext.includes('¥7.10') && mtext.includes('2 张'), mtext);
  assert.ok(mtext.includes('大额 ≥¥1：1 张 ¥7.00 · 碎券 1 张 ¥0.10'), mtext);

  const cards = [...document.querySelectorAll('#phoneHost .pcard')];
  assert.equal(cards.length, 2);
  // 异常/缺失项排前：4167 缺 BASS → 排在正常号 3239 前面
  assert.ok(cards[0].querySelector('.pcard-phone').textContent.includes('139****4167'));
  assert.ok(cards[0].textContent.includes('共用'));
  assert.ok(cards[0].textContent.includes('iPhone18,2'));
  assert.ok(cards[0].textContent.includes('3 项') === false);
  const c2 = cards[1];
  assert.ok(c2.textContent.includes('138****3239'));
  assert.ok(c2.textContent.includes('全球通'));
  assert.ok(c2.textContent.includes('12.2'));
  assert.ok(c2.textContent.includes('¥7.10'));
  // 工作台不显示饲料余额
  assert.equal(document.getElementById('phoneHost').textContent.includes('饲料'), false);

  // 搜索
  const search = document.getElementById('acctSearch');
  search.value = '福州';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(document.querySelectorAll('#phoneHost .pcard').length, 1);
  search.value = '';
  search.dispatchEvent(new Event('input', { bubbles: true }));
  assert.equal(document.querySelectorAll('#phoneHost .pcard').length, 2);

  // 列表视图
  document.querySelector('#viewSeg button[data-view="list"]').click();
  assert.equal(document.querySelectorAll('#phoneHost .plist tbody tr').length, 2);
  assert.ok(document.getElementById('phoneHost').textContent.includes('本月流量'));

  // 按设备视图：A 组共用被标出且聚在一起
  document.querySelector('#viewSeg button[data-view="device"]').click();
  const devText = document.getElementById('phoneHost').textContent;
  assert.ok(devText.includes('共用'));
  assert.ok(devText.includes('iPhone18,2'));
  assert.equal(document.querySelectorAll('#phoneHost .dev-group').length, 1);
  document.querySelector('#viewSeg button[data-view="cards"]').click();
});

test('v3 抽屉：同设备互踢预警 + 单号收益 + SMS 动作用 basename + 部分成功提示', async () => {
  await loadState();
  // 打开 3239 抽屉
  cardOf(P1).click();
  assert.equal(document.getElementById('drawerScrim').classList.contains('on'), true);
  const dr = document.getElementById('drBody');
  assert.ok(dr.textContent.includes('共用设备指纹'));
  assert.ok(dr.textContent.includes('139****4167'));
  assert.ok(dr.textContent.includes('该号本月收益'));
  assert.ok(dr.textContent.includes('7 GB') && dr.textContent.includes('月包 5 GB'));
  assert.ok(document.querySelector('#drBody .hist7'));

  // 发码：config 只发 basename
  mockAction = () => ({ ok: true, msg: '验证码已发送，请查收短信（验证码不要发给任何人）', status: 200 });
  document.getElementById('drBtnSend').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_send', config: '3239.json' });
  assert.ok(document.getElementById('drBtnSend').disabled);
  assert.ok(document.getElementById('drBtnSend').textContent.includes('后重发'));
  assert.equal(localStorage.length, 0);

  // 正常双出：带 kicked=[P2] → P2 卡即刻标「待复验」
  mockAction = () => ({ ok: true, msg: '已更新全国票据；已同步福建 BASS', app_ok: true,
                        bass_ok: true, partial: false, kicked: [P2] });
  document.getElementById('drSmsCode').value = '123456';
  document.getElementById('drBtnLogin').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_login', config: '3239.json', code: '123456' });
  const okTxt = document.getElementById('drSmsOk').textContent;
  assert.ok(okTxt.includes('已更新全国票据') && okTxt.includes('已同步福建 BASS'));
  assert.ok(okTxt.includes('已标记 139****4167 待复验'), okTxt);
  assert.equal(JSON.stringify(localStorage).includes('123456'), false);
  assert.equal(JSON.stringify(sessionStorage).includes('123456'), false);
  const p2card = cardOf(P2);
  assert.ok(p2card.textContent.includes('待复验'), p2card.textContent);

  // 部分成功：全国已更新，BASS 换票失败 → 抽屉明确标黄，不谎报双出成功
  mockAction = () => ({ ok: true, msg: '已更新全国票据；福建 BASS 换取失败，需重新登录；全国票据已可用',
                        app_ok: true, bass_ok: false, partial: true, kicked: [P2] });
  document.getElementById('drBtnSend').click();
  await new Promise((r) => setTimeout(r, 20));
  document.querySelector('#drBody').click(); // noop keep drawer open
  const inp = document.getElementById('drSmsCode');
  inp.value = '654321';
  document.getElementById('drBtnLogin').click();
  await new Promise((r) => setTimeout(r, 20));
  assert.deepEqual(apiCalls.at(-1), { action: 'sms_login', config: '3239.json', code: '654321' });
  assert.ok(document.getElementById('drSmsOk').textContent.includes('部分成功'));
  assert.ok(document.getElementById('drSmsOk').querySelector('.inline-warn'));
  document.getElementById('btnDrClose').click();
});

test('v3 到账台账：默认本月合并、历史已删号可查且小计与 KPI 对平、不出现待兑', async () => {
  await loadState();
  navTo('insights', 'ledger');
  const hint = document.getElementById('ledgerHint').textContent;
  assert.ok(hint.includes('仅本月') && hint.includes('已按天+号+来源合并') && hint.includes('8 条发放合并为 5 组'), hint);
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 5);
  assert.equal(document.getElementById('it-ledger').textContent.includes('待兑'), false);

  // 全部号码小计 = 顶部 KPI（含历史已删除配置的号）
  document.querySelector('#awAcctChips button[data-phone=""]').click();
  const allSub = document.getElementById('awSubSum').textContent;
  assert.ok(allSub.includes('14.29 GB'), allSub);
  assert.ok(allSub.includes('月包 5G · 券包 7G · 日包 2.3G'), allSub);
  assert.ok(allSub.includes('¥7.10') && allSub.includes('2 张'), allSub);

  // 历史号码 9999（不在当前配置里）也能点选、有历史标记，小计正确
  const histChip = document.querySelector('#awAcctChips button[data-phone="13700009999"]');
  assert.ok(histChip, '台账应列出历史号码胶囊');
  assert.ok(histChip.textContent.includes('9999') && histChip.textContent.includes('历史'));
  histChip.click();
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 1);
  assert.ok(document.getElementById('awSubSum').textContent.includes('2 GB'));
  assert.ok(document.getElementById('awSubSum').textContent.includes('2048 MB') === false);
  assert.ok(document.getElementById('awSrcBar').textContent.includes('尾号 9999'));
  assert.ok(document.getElementById('awSrcBar').textContent.includes('游戏币'));

  document.querySelector('#awAcctChips button[data-phone=""]').click();
  // 逐条明细 8 条；月包 / 券类 / 直充包标签
  document.querySelector('#awModeSeg button[data-mode="raw"]').click();
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 8);
  const rawTxt = document.getElementById('ledgerTable').textContent;
  assert.ok(rawTxt.includes('100MB流量日包券') && rawTxt.includes('券类（手厅是否已兑未同步）'));
  assert.ok(rawTxt.includes('100MB流量日包') && rawTxt.includes('直充包'));
  assert.equal(rawTxt.includes('待兑'), false);

  // 逐条 + 周期筛选：仅月包
  const kindSel = document.getElementById('awFilterKind');
  kindSel.value = 'month';
  kindSel.dispatchEvent(new Event('change', { bubbles: true }));
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 1);
  assert.ok(document.getElementById('ledgerTable').textContent.includes('5GB流量月包券'));
  kindSel.value = '';
  kindSel.dispatchEvent(new Event('change', { bubbles: true }));

  // 切到「近 600 条」把上月记录也放出来（合并后 6 行）
  document.querySelector('#awScopeSeg button[data-scope="all"]').click();
  document.querySelector('#awModeSeg button[data-mode="group"]').click();
  assert.equal(document.querySelectorAll('#ledgerTable tbody tr').length, 6);
  assert.ok(document.getElementById('ledgerHint').textContent.includes('近 600 条'));
});

test('v3 收益来源占比条：全部 / 单号联动；搜索快捷键 "/" 聚焦', async () => {
  await loadState();
  navTo('insights', 'ledger');
  const bar = document.getElementById('awSrcBar');
  assert.ok(bar.textContent.includes('全账号本月流量来源占比'));
  assert.ok(bar.textContent.includes('环闽寻宝'));
  document.querySelector('#awAcctChips button[data-phone="' + P2 + '"]').click();
  assert.ok(bar.textContent.includes('尾号 4167'));
  assert.ok(bar.textContent.includes('游戏币'));
  assert.equal(bar.textContent.includes('环闽寻宝'), false);
  // Ctrl+/ 或输入框内不抢焦；普通 / 回到工作台聚焦搜索
  navTo('settings', 'har');
  const ev = new dom.window.KeyboardEvent('keydown', { key: '/', bubbles: true });
  document.dispatchEvent(ev);
  assert.equal(document.getElementById('p-workspace').classList.contains('on'), true);
  assert.equal(document.activeElement && document.activeElement.id, 'acctSearch');
});

test('v3 抽屉验证码：登录成功后与切到另一账号时都必须清空', async () => {
  await loadState();
  // 1) 抽屉登录成功后（act 内部会先触发 pullState→renderDrawer 重建节点），新节点仍为空
  cardOf(P1).click();
  document.getElementById('drSmsCode').value = '123456';
  mockAction = () => ({ ok: true, app_ok: true, bass_ok: true, partial: false, kicked: [], msg: '双出成功' });
  document.getElementById('drBtnLogin').click();
  await new Promise((r) => setTimeout(r, 30));
  assert.equal(document.getElementById('drSmsCode').value, '');

  // 2) 直接切换到另一个账号的抽屉时，不能带过上一个账号输入的验证码
  document.getElementById('drSmsCode').value = '654321';
  cardOf(P2).click();
  assert.equal(document.getElementById('drSmsCode').value, '');
});
