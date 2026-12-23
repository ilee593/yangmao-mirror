# -*- coding: utf-8 -*-
"""浏览器冒烟测试（手动跑，不在 unittest discover 里）。

    python tests/browser_smoke.py

需要 playwright 与一个可用浏览器（优先本机 Edge，无需下载 chromium）：
    pip install playwright

它在真实浏览器里打开控制台，抓 **JS 运行时错误**、首屏耗时、手机端横向溢出、
忙态置灰、弹层与回填等静态断言查不出来的问题。
**不触发任何真实签到请求**：只点只读/校验类交互，忙态用 setBusy 模拟。

截图落在 .qwen/tmp/shot_*.png。退出码非 0 表示有检查项失败。
"""
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("CMCC_DASH_PORT", "8799")
import dashboard  # noqa: E402

OUT = ROOT / ".qwen" / "tmp"
OUT.mkdir(parents=True, exist_ok=True)
fails = []


def check(name, cond, extra=""):
    print(("  OK  " if cond else " FAIL ") + name + (("  " + str(extra)) if extra else ""))
    if not cond:
        fails.append(name)


srv, err = dashboard.make_server()
assert srv is not None, err
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = "http://127.0.0.1:%d" % srv.server_address[1]

from playwright.sync_api import sync_playwright  # noqa: E402

with sync_playwright() as p:
    try:
        browser = p.chromium.launch(headless=True, channel="msedge")
    except Exception as e:
        print("msedge 不可用（%s），改用自带 chromium" % str(e)[:80])
        browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={"width": 1440, "height": 920})
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append("pageerror: " + str(e)))
    page.on("console", lambda m: errors.append("console." + m.type + ": " + m.text)
            if m.type == "error" else None)

    t0 = time.time()
    page.goto(URL, wait_until="load")
    page.wait_for_selector("#todoBox .todo", timeout=20000)
    paint = time.time() - t0
    check("首屏 3 秒内渲染", paint < 3.0, "%.2fs" % paint)
    page.wait_for_selector("#schedBox .stab", state="attached", timeout=20000)
    page.wait_for_timeout(600)
    check("无 JS 运行时错误（首屏）", not errors, errors[:3])

    has_acct = page.evaluate("()=>(__cmcc.state.raw_accounts||[]).length>0")
    check("待办条有内容", page.eval_on_selector("#todoBox", "e=>e.innerText.trim().length") > 10)
    check("4 格 KPI", page.eval_on_selector_all("#metricsHost .metric", "e=>e.length") == 4)
    check("定时任务表已建", page.eval_on_selector_all("#schedBox .stab tbody tr", "e=>e.length") == 4)
    if has_acct:
        check("账号卡片渲染", page.eval_on_selector_all("#phoneHost .pcard", "e=>e.length") >= 1)
        check("卡片带数据时间", "上次运行" in page.inner_text("#phoneHost"))
        check("账号表已建", page.eval_on_selector_all("#acctBox tbody tr", "e=>e.length") >= 1)
    else:
        check("空状态给出下一步", "新建账号" in page.inner_text("#todoBox"))
    page.screenshot(path=str(OUT / "shot_dash.png"), full_page=True)

    # 到账台账：默认仅本月 + 合并视图；来源/号码/类型筛选可用；不出现未同步的「待兑」
    page.click('nav button[data-p="insights"]')
    page.wait_for_selector('#ledgerTable tbody tr', state='attached', timeout=20000)
    page.wait_for_timeout(300)
    hint = page.inner_text("#ledgerHint")
    check("台账默认本月合并", "仅本月" in hint and "合并" in hint, hint)
    check("台账有数据行", page.eval_on_selector_all('#ledgerTable tbody tr', "e=>e.length") >= 1)
    check("台账不出现待兑", "待兑" not in page.inner_text("#it-ledger"))
    check("台账有号码/类型/来源筛选",
          all(page.eval_on_selector(s, "e=>e.length") == 1
              for s in ("#awFilterAcct", "#awFilterKind", "#awFilterSrc")))
    check("台账有来源占比/小计/号码胶囊",
          page.eval_on_selector_all("#awAcctChips .chip", "e=>e.length") >= 1
          and page.eval_on_selector("#awSubSum", "e=>e.innerText.trim().length") > 10)
    grouped = page.eval_on_selector_all('#ledgerTable tbody tr', "e=>e.length")
    page.click('#awModeSeg button[data-mode="raw"]')
    raw_n = page.eval_on_selector_all('#ledgerTable tbody tr', "e=>e.length")
    check("逐条明细不少于合并组", raw_n >= grouped, "raw=%d group=%d" % (raw_n, grouped))
    page.click('#awModeSeg button[data-mode="group"]')
    page.click('#awScopeSeg button[data-scope="all"]')
    page.wait_for_timeout(200)
    check("切近 600 条提示更新", "近 600 条" in page.inner_text("#ledgerHint"))
    page.click('#awScopeSeg button[data-scope="month"]')
    page.wait_for_timeout(200)
    page.screenshot(path=str(OUT / "shot_ledger.png"), full_page=True)

    check("侧边栏已移除独立消消乐", page.eval_on_selector_all('nav button[data-p="xxl"]', "e=>e.length") == 0)
    for key, title in [("workspace", "工作台"), ("activities", "活动中心"),
                       ("insights", "收益与日志"), ("settings", "自动化与设置")]:
        page.click('nav button[data-p="%s"]' % key)
        page.wait_for_timeout(250)
        got = page.inner_text("#pageTitle")
        check("页面标题 " + key, got.endswith(title), got)
    check("切页无 JS 错误", not errors, errors[:3])

    # 定时任务页：提示条不堆叠（连渲染 5 次）
    page.click('nav button[data-p="settings"]')
    page.click('#setTabs button[data-st="sched"]')
    page.evaluate("()=>{for(let i=0;i<5;i++)__cmcc.render();}")
    n = page.eval_on_selector_all("#schedBox .schedtip", "e=>e.length")
    check("提示条最多一条", n <= 1, "count=%d" % n)
    page.screenshot(path=str(OUT / "shot_sched.png"), full_page=True)

    # 日志弹层（只读本地文件）
    page.click('#schedBox button[data-act="open-log"][data-kind="morning"]')
    page.wait_for_timeout(700)
    check("日志弹层打开", page.eval_on_selector("#modal", "e=>e.classList.contains('on')"))
    check("日志有内容或明确说明", len(page.inner_text("#mBody")) > 10)
    page.screenshot(path=str(OUT / "shot_log.png"))
    page.click('#modal .bh button')
    page.wait_for_timeout(200)
    check("弹层可关闭", not page.eval_on_selector("#modal", "e=>e.classList.contains('on')"))

    # 新建账号：非法手机号必须被挡住，且不落盘
    page.click('nav button[data-p="workspace"]')
    page.click('#p-workspace button[data-act="open-new-account"]')
    page.wait_for_timeout(200)
    page.fill("#naPhone", "123")
    page.click('button[data-act="save-new-account"]')
    page.wait_for_timeout(600)
    check("非法手机号被拒", "11 位" in page.inner_text("#errBox"), page.inner_text("#errBox")[:60])
    check("错误条可见（不只 toast）",
          page.eval_on_selector("#errBox", "e=>getComputedStyle(e).display") != "none")
    page.click('#modal .bh button')

    if has_acct:
        page.evaluate("()=>{const d=document.getElementById('acctPanel');if(d)d.open=true;}")
        page.click('#acctBox tbody tr:first-child button[data-act="edit-account"]')
        page.wait_for_timeout(250)
        check("编辑弹层打开", page.eval_on_selector("#modal", "e=>e.classList.contains('on')"))
        check("手机号输入框存在", page.eval_on_selector_all("#eaPhone", "e=>e.length") == 1)
        page.screenshot(path=str(OUT / "shot_edit.png"))
        page.click('#modal .bh button')

    # 空闲时停止按钮置灰；直接调接口也要有明确反馈
    check("停止按钮空闲时禁用", page.eval_on_selector("#btnStop", "e=>e.disabled"))
    page.evaluate("()=>__cmcc.act({action:'stop'})")
    page.wait_for_timeout(600)
    check("空闲停止有反馈", "没有正在运行" in page.inner_text("#toast"), page.inner_text("#toast"))

    # 忙态：按钮置灰 + 顶栏 pill（不真的跑任务）
    page.evaluate("()=>__cmcc.setBusy(true,'测试任务')")
    dis = page.eval_on_selector_all('.content .btn:not([data-nobusy])', "es=>es.filter(e=>e.disabled).length")
    tot = page.eval_on_selector_all('.content .btn:not([data-nobusy])', "es=>es.length")
    check("忙时动作按钮全部置灰", dis == tot and tot > 5, "%d/%d" % (dis, tot))
    check("顶栏显示运行中", "运行中" in page.inner_text("#taskPillTop"))
    check("忙时停止可点", not page.eval_on_selector("#btnStop", "e=>e.disabled"))
    page.evaluate("()=>__cmcc.setBusy(false,'')")
    check("空闲后恢复可点",
          page.eval_on_selector_all('.content .btn:not([data-nobusy])', "es=>es.every(e=>!e.disabled)"))

    # 消消乐（活动中心子标签）：关卡改为自动读取，展示参数、结果区与状态卡片
    page.click('nav button[data-p="activities"]')
    page.wait_for_timeout(150)
    page.click('#actTabs button[data-at="xxl"]')
    page.wait_for_timeout(200)
    check("消消乐参数区显示自动读取", "关卡自动读取" in page.inner_text("#xxlParams"))
    check("不再保留手填关卡输入框", page.eval_on_selector_all("#xLevel", "e=>e.length") == 0)
    check("消消乐结果区存在", page.eval_on_selector_all("#xxlBox", "e=>e.length") == 1)
    check("消消乐状态卡片区存在", page.eval_on_selector_all("#xxlCards", "e=>e.length") == 1)
    page.click('#actTabs button[data-at="manual"]')

    # 喂到用完：勾上就置灰轮数框，不用手填。
    # 「高级选项」默认折叠（details.bass-adv），先展开才能点到里面的 #bFeedAll / #bFeed
    page.wait_for_timeout(150)
    page.click("details.bass-adv summary")
    page.wait_for_timeout(150)
    check("高级选项已展开", page.eval_on_selector("details.bass-adv", "e=>e.open"))
    page.check("#bFeedAll")
    check("喂到用完置灰轮数框", page.eval_on_selector("#bFeed", "e=>e.disabled"))
    page.uncheck("#bFeedAll")
    check("取消后轮数框恢复", not page.eval_on_selector("#bFeed", "e=>e.disabled"))

    page.click('#actTabs button[data-at="seckill"]')
    page.wait_for_timeout(200)
    check("秒杀结果区存在", page.eval_on_selector_all("#skBox", "e=>e.length") == 1)
    page.screenshot(path=str(OUT / "shot_seckill.png"), full_page=True)

    # 字号缩放（顶栏「外观」弹层内触发，基于根节点 rem 与 --ui-scale）
    page.click('#btnAppear')
    page.wait_for_timeout(150)
    page.click('button[aria-label="放大字号"]')
    page.wait_for_timeout(200)
    z = page.evaluate("()=>document.documentElement.style.getPropertyValue('--ui-scale')")
    check("字号可放大", str(z) == "1.1", z)
    page.click('button[aria-label="缩小字号"]')
    page.wait_for_timeout(200)
    check("字号可缩回", str(page.evaluate("()=>document.documentElement.style.getPropertyValue('--ui-scale')")) == "1")
    page.click('#btnAppear')

    # 动态内容转义：伪造一份带 HTML 的 STATE，只重绘，不触发任何任务。
    # 注入的 img 若被当成元素插入，onerror 会置 window.__xss。
    page.evaluate("""() => {
        window.__origState = JSON.parse(JSON.stringify(__cmcc.state));
        const bad = '<img id="xss-probe" src="x" onerror="window.__xss=1">';
        const S = JSON.parse(JSON.stringify(__cmcc.state));
        const k = (S.raw_accounts && S.raw_accounts[0] && S.raw_accounts[0].key) || 'probe';
        S.eff = S.eff || {};
        S.eff.recent = [{ts: bad, label: bad, sec: 1, ok: true}];
        S.stats = S.stats || {};
        S.stats[k] = Object.assign({}, S.stats[k] || {},
            {last_reward: bad, fb_exchange: bad, stage: bad});
        S.luck = {probe: {last_prizes: [{at: '2026-11-22 15:00:00', name: bad, life: bad}]}};
        S.flowbank = {probe: {updated: bad, tasks: {1: {title: bad, cycle: 0, flow: 1,
            unit: 'MB', status: '0', last_done: bad}}}};
        S.daily = {probe: {tiers: [{name: bad, fodder: bad, at: '2026-11-22 15:00:00',
            status: 'PENDING', current: true, limit_at: bad}],
            feed_reward: {fodder: bad, expire: bad}}};
        S.seckill_sessions = [{phone: '', file: bad, at: bad, left_min: 1}];
        S.raw_accounts = [{key: 'probe', file: bad, plat: 'qwhdhub',
            phone: '13800001234', token_state: 'filled'}];
        S.accounts = [{phone: '13800001234', plats: {qwhdhub: {
            key: 'probe', file: 'configs/probe.json', plat: 'qwhdhub',
            phone: '13800001234', stats: S.stats[k]}}}];
        __cmcc.state = S;
        __cmcc.render();
    }""")
    check("动态文本不会注入 HTML",
          page.evaluate("()=>!document.getElementById('xss-probe') && !window.__xss"))
    check("转义后原文仍完整可见",
          '<img id="xss-probe"' in page.inner_text("#runtab"),
          page.inner_text("#runtab")[:100])
    check("编辑按钮的 data-file 参数完整且无内联事件",
          page.evaluate("()=>[...document.querySelectorAll('#acctBox button')].every("
                        "b=>b.dataset.file && b.dataset.file.includes('xss-probe'))"
                        " && document.querySelectorAll('[onclick]').length === 0"))
    page.evaluate("()=>{__cmcc.state=window.__origState;__cmcc.render();}")

    # 手机端
    m = ctx.new_page()
    merr = []
    m.on("pageerror", lambda e: merr.append(str(e)))
    m.set_viewport_size({"width": 390, "height": 844})
    m.goto(URL, wait_until="load")
    m.wait_for_selector("#todoBox .todo", timeout=20000)
    m.wait_for_timeout(600)
    ow = m.evaluate("()=>({sw:document.documentElement.scrollWidth,iw:window.innerWidth})")
    check("手机端无整页横向溢出", ow["sw"] <= ow["iw"] + 1, ow)
    check("手机端能看到运行状态",
          m.eval_on_selector("#taskPillTop", "e=>getComputedStyle(e).display") != "none")
    check("手机导航可横向滑动", m.eval_on_selector(".sidebar nav", "e=>e.scrollWidth>e.clientWidth"))
    m.screenshot(path=str(OUT / "shot_mobile.png"), full_page=True)
    m.click('nav button[data-p="settings"]')
    m.click('#setTabs button[data-st="sched"]')
    m.wait_for_selector("#schedBox .tablewrap", timeout=20000)
    m.wait_for_timeout(400)
    ow2 = m.evaluate("()=>({sw:document.documentElement.scrollWidth,iw:window.innerWidth})")
    check("手机端定时任务页不溢出", ow2["sw"] <= ow2["iw"] + 1, ow2)
    check("表格在自己的容器里滚动",
          m.eval_on_selector("#schedBox .tablewrap", "e=>e.scrollWidth>e.clientWidth"))
    m.screenshot(path=str(OUT / "shot_mobile_sched.png"), full_page=True)
    check("手机端无 JS 错误", not merr, merr[:3])

    check("全程无 console 错误", not errors, errors[:5])
    browser.close()

srv.shutdown()
srv.server_close()
print("\n==== %s ====" % ("全部通过" if not fails else "失败 %d 项: %s" % (len(fails), fails)))
sys.exit(1 if fails else 0)
