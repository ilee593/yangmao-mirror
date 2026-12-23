# 签到控制台 Web 前端跨平台设计规范

> 适用范围：`static/index.html`、`static/app.css`、`static/app.js`、`static/js/*.js` 及桌面壳 `app_desktop.py`。
> 目标运行环境：Windows（Edge WebView2 / 浏览器）、macOS（WKWebView / Safari / Chrome）、Linux（WebKitGTK / Firefox / Chrome）及手机浏览器（iOS Safari / Android Chrome）。
> **2026-12-23 v3.3 更新**：控制台已从旧版 8 页收拢为 **4 页**（`workspace` 工作台 / `activities` 活动中心 / `insights` 收益与日志 / `settings` 自动化与设置），采用 4 格收益 KPI、按号码聚合卡片 + 右侧详情抽屉、到账台账默认仅本月 + 按天/号/来源合并；下文第 2–5 节的 Token、组件、响应式与 A11y 规范继续适用，**凡涉及旧 8 页 ID/5 KPI 的历史章节以第 1.2 节 v3.3 契约为准**。设计稿中的交互原型文件不随仓库发布。
>
> 本文档为当前视觉与交互审查基线，不删减任何现有功能与数据展示项。

---

## 1. 设计原则与工程约束

### 1.1 视觉基调
- **工具优先、克制冷静**：控制台服务于日常状态巡检与任务调度，界面以中性深浅灰底色承载信息，仅在主操作与状态语义处使用饱和色。
- **去除无意义装饰**：移除无信息含义的背景径向渐变（`--bg-grad`）、导航选中态横向渐变、KPI 卡片顶部三色渐变细线以及过重的金属立体阴影；用清晰的表面层级、1px 边框与排版权重建立层次。
- **数据可读优先**：数字默认启用 `font-variant-numeric: tabular-nums`；状态不能只靠颜色表达，需配合文案或图标/符号。
- **单一主视觉焦点**：同一视口内仅保留 1 个高强调主按钮（Primary），卡片内与待办行内操作使用次级（Secondary）或低强调主色（Subtle Primary），避免单屏同时出现 4~6 个高饱和实心蓝块。

### 1.2 v3.3 界面结构与测试契约

后续样式与结构改造不得破坏以下单测及冒烟测试契约（见 `tests/test_ui.py`、`tests/frontend/*.test.mjs`、`tests/browser_smoke.py`）：
- **4 个页面路由**：`data-p` / `#p-<page>` 为 `workspace`、`activities`、`insights`、`settings`；旧 8 页入口（`dash`、`token`、`bass`、`seckill`、`games`、`sched`、`logs`、`xxl` 等）映射到新页面 + 子 Tab。
- **子标签**：活动中心 `#actTabs`（`data-at`：`daily / manual / luck / xunbao / flowbank / xxl / seckill / extra`，默认 `daily`）；收益与日志 `#insTabs`（`data-it`：`ledger / runs / logs`）；自动化与设置 `#setTabs`（`data-st`：`sched / policy / notify / har / about`）。子 Tab 支持 `ArrowLeft/ArrowRight/Home/End` 漫游。
- **工作台首屏顺序**：`#todoBox`（现在需要你做什么）→ `#metricsHost`（4 张 `.metric` KPI：本月流量 / 本日流量 / 本月话费 / 本日话费；流量拆月包/券包/日包，话费拆大额/碎券）→ `#phoneHost`（按紧急度排序的号码卡片 `.pcard`，卡片/列表/按设备三视图，支持 `/` 聚焦 `#acctSearch`）→ 最近到账 `#miniAwards` / 最近运行 `#miniRuns` → 折叠的 `#acctPanel`（`#credStrip` + `#acctBox` 双槽账号表 + 页面级短信入口）。工作台不再展示饲料余额（饲料只在活动中心）。
- **右侧详情抽屉**：`#drawerScrim` / `#drBody`，点卡片打开；含同设备互踢预警、最近失败原因、短信验证码登录（`#drSmsCode` / `#drBtnSend` / `#drBtnLogin`，验证码只内存不落盘）、单号 4 项收益 + 7 天柱图、单号快捷操作、查看该号台账。
- **收益与日志**：台账 `#ledgerTable` 默认仅本月 + 按天/号/来源合并，可切近 600 条/逐条明细，按号码胶囊 `#awAcctChips` / 类型 `#awFilterKind` / 来源 `#awFilterSrc` 筛选；`#awSubSum` 动态小计按流水现算并与工作台 KPI 对平（含历史已删配置号码）；`#awSrcBar` 来源占比随号码联动；不出现「待兑」。
- **根字号缩放**：`html` 根 `font-size: 16 * ZOOM` 与 `--ui-scale`（`0.8` ~ `1.6`），所有布局与字号优先使用 `rem`；`#appearPop` 外观弹层含主题/缩放/版本入口。
- **主题机制**：`:root[data-theme="light"]` / `:root[data-theme="dark"]` 与 `localStorage['cmcc_theme']`。
- **忙态控制**：`.content .btn:not([data-nobusy])` 置灰、`#btnStop` 与 `#taskPillTop` 状态联动；底部 `#logDrawer` 可折叠展开。
- **弹层隔离**：`#modal` / `#cfmModal` / `#drawerScrim` 打开时背景 `.shell` 与 `#logDrawer` 保持 `inert`，`Esc` 与遮罩点击可关闭；弹层内错误槽 `#mErr` 不被遮罩挡住。
- **安全渲染**：无内联事件属性；除 `core.js` 的 `setHtml` 唯一实现外禁止裸 `.innerHTML/.outerHTML/insertAdjacentHTML/.style.display/.style.color`；所有动态文案经 `html` 模板或 `esc()` 转义。
- **减少动态效果**：保留 `@media (prefers-reduced-motion: reduce)` 规则并同步约束 JS 滚动动画。

---

## 2. 设计 Token（CSS 变量表）

为降低重构风险，现有变量名可作为别名保留或直接平滑替换；新增 token 统一收敛圆角、阴影、字体栈、日志独立色板与层级。

### 2.1 表面、边框、文字与强调色

| 分类 | Token | 深色主题（默认） | 浅色主题 | 用途说明 |
|---|---|---|---|---|
| 表面 | `--bg` | `#0b0d12` | `#f3f5f9` | 页面画布底色（纯色，去除渐变） |
| 表面 | `--side` | `#080a0f` | `#fafbfd` | 左侧导航栏背景 |
| 表面 | `--topbar-bg` | `#0b0d12` | `#f3f5f9` | 顶部固定状态栏背景 |
| 表面 | `--card` | `#13161f` | `#ffffff` | 一级面板、KPI 卡、弹层、弹出菜单底色 |
| 表面 | `--card2` | `#1a1e2a` | `#f5f7fb` | 嵌套子卡、输入框、次级按钮、表格悬停底色 |
| 表面 | `--card-hover` | `#222838` | `#ebf0f7` | 按钮、列表项悬停底色 |
| 边框 | `--line` | `rgba(255, 255, 255, .08)` | `#e2e7f0` | 常规分割线与卡片边框 |
| 边框 | `--line-strong` | `rgba(255, 255, 255, .16)` | `#c9d3e1` | 输入框、按钮、弹层、表头强调边框 |
| 文本 | `--txt` | `#edf0f7` | `#141b2d` | 主标题、正文、核心数值 |
| 文本 | `--sub` | `#98a2b3` | `#535e73` | 次级说明、表头、时间戳、标签 |
| 文本 | `--sub-muted` | `#8490a6` | `#5e6a80` | 侧栏分组名、页脚说明（不再叠加 `opacity`） |
| 强调 | `--acc` | `#6397f5` | `#1d5bd6` | 链接、焦点环、当前选中态、图标高亮 |
| 强调 | `--acc-soft` | `rgba(99, 151, 245, .14)` | `rgba(29, 91, 214, .09)` | 选中导航项、已签徽章、Subtle 按钮底色 |
| 强调 | `--acc-bd` | `rgba(99, 151, 245, .36)` | `rgba(29, 91, 214, .28)` | 强调边框、Subtle 按钮边框 |
| 主按钮 | `--pri-bg` | `#2563eb` | `#1d5bd6` | Primary 按钮默认填充 |
| 主按钮 | `--pri-bg-hover` | `#3370f0` | `#174bb5` | Primary 按钮悬停填充 |
| 主按钮 | `--pri-bg-active` | `#1e54cc` | `#133f99` | Primary 按钮按下填充 |
| 主按钮 | `--pri-bd` | `#3b76f2` | `#1d5bd6` | Primary 按钮边框 |
| 主按钮 | `--pri-txt` | `#ffffff` | `#ffffff` | Primary 按钮文字 |
| 危险按钮 | `--danger-bg` | `#c93b44` | `#c81e1e` | Danger-Primary 确认删除/执行按钮填充 |
| 危险按钮 | `--danger-bg-hover` | `#b8323b` | `#ad1919` | Danger-Primary 悬停填充 |
| 危险按钮 | `--danger-bg-active` | `#a12b33` | `#941515` | Danger-Primary 按下填充 |

### 2.2 状态语义色

| 状态 | Token | 深色主题 | 浅色主题 | 用途 |
|---|---|---|---|---|
| 成功 | `--ok` | `#3fc286` | `#157347` | 凭证有效、已注册、成功文本 |
| 成功 | `--ok-soft` | `rgba(63, 194, 134, .14)` | `rgba(21, 115, 71, .09)` | 成功徽章背景 |
| 成功 | `--ok-bd` | `rgba(63, 194, 134, .34)` | `rgba(21, 115, 71, .28)` | 成功提示框边框 |
| 警告 | `--warn` | `#e5ae49` | `#a14a07` | 待复验、剩余会话、伪造提醒、更新提示 |
| 警告 | `--warn-soft` | `rgba(229, 174, 73, .14)` | `rgba(161, 74, 7, .09)` | 警告徽章与未保存胶囊背景 |
| 警告 | `--warn-bd` | `rgba(229, 174, 73, .34)` | `rgba(161, 74, 7, .28)` | 警告框边框 |
| 警告 | `--warn-bg` / `--warn-txt` | `rgba(229, 174, 73, .09)` / `#f0c472` | `rgba(161, 74, 7, .07)` / `#8a3e05` | `.warnbox` 背景与文字 |
| 错误 | `--bad` | `#eb6f74` | `#c81e1e` | 过期、失败、危险描边按钮 |
| 错误 | `--bad-soft` | `rgba(235, 111, 116, .14)` | `rgba(200, 30, 30, .08)` | 错误徽章背景 |
| 错误 | `--bad-bd` | `rgba(235, 111, 116, .36)` | `rgba(200, 30, 30, .28)` | 错误边框 |
| 错误 | `--err-bg` / `--err-txt` | `rgba(235, 111, 116, .11)` / `#f7b2b5` | `rgba(200, 30, 30, .07)` / `#991b1b` | `.errbar` / `.envbar` / 错误 Toast |
| 信息 | `--info-bg` / `--info-bd` / `--info-txt` | `rgba(99, 151, 245, .10)` / `rgba(99, 151, 245, .30)` / `#bfd5ff` | `rgba(29, 91, 214, .06)` / `rgba(29, 91, 214, .22)` / `#1e3a8a` | `.infobox` 与筛选激活态 |
| 中性徽章 | `--badge-na-bg` | `rgba(255, 255, 255, .07)` | `#e9eef5` | 未校验、普通账号、无次数 |
| 全球通 | `--go-bg` / `--go-bd` / `--go-txt` | `rgba(229, 174, 73, .16)` / `rgba(229, 174, 73, .45)` / `#f3cb74` | `#fef6dc` / `#d9aa3b` / `#6e4c00` | 全球通身份标识（扁平克制，取代金属渐变块） |

### 2.3 日志终端独立色板（与页面主题解耦）

`.console`、`.outbox`、`.log-drawer .ld-body`、`.modal .log-pre` 在深浅主题下统一采用深色终端背景，因此**禁止复用**会随浅色主题变暗的 `--ok` / `--warn` / `--bad` / `--sub`，必须使用独立变量：

| Token | 建议值（深浅主题一致） | 对比度（相对 `--cons-bg: #0d111a`） | 用途 |
|---|---|---|---|
| `--cons-bg` | `#0d111a` | — | 日志区主体背景 |
| `--cons-head-bg` | `#151b28` | — | `.outbox-head` 头部条背景 |
| `--cons-head-txt` | `#cbd5e1` | `12.6:1` | `.outbox-head` 标题与统计文字 |
| `--cons-line` | `rgba(255, 255, 255, .10)` | — | 终端容器与头部分割线 |
| `--cons-txt` | `#d8e1f2` | `14.5:1` | 普通日志正文 |
| `--cons-dim` | `#94a3b8` | `7.36:1` | 时间戳 `.t`、命令行 `$`、辅助行 `.dim` |
| `--cons-ok` | `#4ade80` | `10.84:1` | 成功日志 `.ok` |
| `--cons-warn` | `#fbbf24` | `11.31:1` | 警告与分段标记 `.hl` |
| `--cons-err` | `#f87171` | `6.83:1` | 异常与错误日志 `.err` |

### 2.4 遮罩、阴影、滚动条与层级

| 分类 | Token | 深色主题 | 浅色主题 | 用途 |
|---|---|---|---|---|
| 遮罩 | `--scrim` | `rgba(4, 6, 12, .68)` | `rgba(15, 23, 42, .42)` | `.modal` 背景遮罩 |
| 阴影 | `--shadow-sm` | `0 1px 2px rgba(0, 0, 0, .28)` | `0 1px 2px rgba(15, 23, 42, .05)` | 常规卡片微抬升 |
| 阴影 | `--shadow-md` | `0 8px 24px rgba(0, 0, 0, .44)` | `0 8px 24px rgba(15, 23, 42, .12)` | 弹出层、抽屉、Toast |
| 阴影 | `--shadow-lg` | `0 16px 40px rgba(0, 0, 0, .56)` | `0 16px 40px rgba(15, 23, 42, .16)` | 模态弹窗 `.modal .box` |
| 提示框 | `--tip-bg` / `--tip-txt` | `#05070b` / `#ffffff` | `#141b2d` / `#ffffff` | 7 日柱状图 Tooltip |
| 滚动条 | `--scroll-thumb` | `rgba(148, 163, 184, .28)` | `rgba(100, 116, 139, .30)` | 滚动条滑块默认态 |
| 滚动条 | `--scroll-thumb-hover` | `rgba(148, 163, 184, .46)` | `rgba(100, 116, 139, .50)` | 滚动条滑块悬停态 |
| 层级 | `--z-topbar` | `20` | `20` | 吸顶顶栏（含移动吸顶导航） |
| 层级 | `--z-popover` | `50` | `50` | 顶栏外观弹出层 |
| 层级 | `--z-drawer` | `80` | `80` | 底部迷你实时日志抽屉 |
| 层级 | `--z-modal` | `100` | `100` | 详情 / 编辑 / 任务日志弹层 |
| 层级 | `--z-confirm` | `130` | `130` | 二次确认弹层（可覆盖 `--z-modal`） |
| 层级 | `--z-toast` | `140` | `140` | 轻提示 Toast |

### 2.5 字体、字号、间距、圆角与动效

```css
:root {
  /* 跨平台无衬线字体：按 macOS → Windows → Android/鸿蒙 → Linux 优先匹配 */
  --font-ui: "Inter", -apple-system, BlinkMacSystemFont, "SF Pro Text",
             "Segoe UI Variable Text", "Segoe UI",
             "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei",
             "HarmonyOS Sans SC", "Noto Sans CJK SC", "Source Han Sans SC",
             "WenQuanYi Micro Hei", system-ui, sans-serif;

  /* 统一等宽字体：日志、配置文件名、时间戳与命令回显共用 */
  --font-mono: ui-monospace, "SFMono-Regular", "Cascadia Mono", "JetBrains Mono",
               Consolas, "Liberation Mono", "Noto Sans Mono CJK SC", monospace;

  /* 字号阶梯（rem，随根字号 --ui-scale 0.8~1.6 等比缩放） */
  --fs-12: 0.75rem;    /* 12px：徽章、时间戳、表内辅助说明、图例 */
  --fs-13: 0.8125rem;  /* 13px：按钮、输入框、表格、次级正文、页头说明 */
  --fs-14: 0.875rem;   /* 14px：正文默认字号、侧栏导航、卡片小标题 */
  --fs-16: 1rem;       /* 16px：面板标题 h3、账号手机号、指标子卡主值 */
  --fs-20: 1.25rem;    /* 20px：页面主标题 h2、统计条主值 */
  --fs-kpi: 1.75rem;   /* 28px：顶部 6 张 KPI 卡片主数值 */

  /* 行高与字重 */
  --lh-tight: 1.25;
  --lh-base: 1.5;
  --lh-relaxed: 1.65;
  --fw-normal: 400;
  --fw-medium: 500;
  --fw-bold: 600;

  /* 间距阶梯（4px 基准） */
  --sp-1: 0.25rem;  /* 4px */
  --sp-2: 0.5rem;   /* 8px */
  --sp-3: 0.75rem;  /* 12px */
  --sp-4: 1rem;     /* 16px */
  --sp-5: 1.25rem;  /* 20px */
  --sp-6: 1.5rem;   /* 24px */
  --sp-8: 2rem;     /* 32px */

  /* 圆角阶梯（全站收敛为 4 级，替代原有 10 种零散圆角） */
  --radius-sm: 0.375rem;  /* 6px：小按钮、输入框、下拉框、标签、滚动条 */
  --radius-md: 0.5rem;    /* 8px：常规按钮、内嵌子卡、提示框、导航项、子标签 */
  --radius-lg: 0.75rem;   /* 12px：面板、账号卡、KPI 卡、弹层、弹出菜单 */
  --radius-pill: 9999px;  /* 胶囊：状态徽章、运行胶囊、进度条、圆点 */

  /* 动效 */
  --dur-fast: 120ms;
  --dur-base: 160ms;
  --ease-out: cubic-bezier(0.2, 0, 0, 1);

  /* 控件最小尺寸（桌面默认；移动端 / pointer:coarse 自动放大） */
  --ctrl-h-sm: 1.875rem;  /* 30px */
  --ctrl-h-md: 2.25rem;   /* 36px */
}
```

---

## 3. 深浅色方案与原生控件一致性

### 3.1 对比度基线（WCAG 2.1 AA）
所有正文与可交互文本必须满足 **≥ 4.5:1**，大号指标（≥ 24px 或 ≥ 18.67px 加粗）满足 **≥ 3:1**：

| 组合 | 深色对比度 | 浅色对比度 | 说明 |
|---|---:|---:|---|
| `--txt` / `--card` | `15.8:1` | `17.2:1` | 主正文与标题 |
| `--sub` / `--card` | `7.0:1` | `6.4:1` | 次级文案与说明 |
| `--sub-muted` / `--side` | `6.1:1` | `5.3:1` | 替代原 `opacity: .72/.75` 写法，消除低对比度 |
| `--pri-txt` / `--pri-bg` | `5.17:1` | `5.97:1` | Primary 主按钮 |
| `--ok` / `--ok-soft`（卡片内） | `6.3:1` | `5.17:1` | 成功徽章（原浅色 4.33:1 → 达标） |
| `--warn` / `--warn-soft`（卡片内） | `6.8:1` | `5.27:1` | 警告徽章（原浅色 4.32:1 → 达标） |
| `--bad` / `--bad-soft`（卡片内） | `5.0:1` | `5.03:1` | 错误徽章（原浅色 4.14:1 → 达标） |
| `--acc` / `--acc-soft`（卡片内） | `5.1:1` | `5.23:1` | 选中与已签徽章 |
| `--cons-ok/warn/err` / `--cons-bg` | `10.8 / 11.3 / 6.8:1` | 同左 | 浅色模式彻底消除 3.60:1 暗绿/暗红问题 |

### 3.2 原生控件与系统主题联动
1. **声明 `color-scheme`**：
   - `:root` 默认设置 `color-scheme: dark;`
   - `:root[data-theme="light"]` 设置 `color-scheme: light;`
   - 解决 Windows WebView2 / macOS WKWebView / Linux WebKitGTK 下未选中复选框渲染为纯白方块、原生 `<select>` 弹出菜单在深色模式下刺眼发白、以及默认滚动条不跟随主题的问题。
2. **首次主题策略**：
   - 若 `localStorage.getItem('cmcc_theme')` 为空，首屏内联脚本读取 `window.matchMedia('(prefers-color-scheme: light)').matches` 决定初始主题，用户手动切换后再持久化。
   - 外观弹出层可在后续迭代支持「跟随系统 / 深色 / 浅色」三段切换；同时保持 `data-theme="light" | "dark"` 的 DOM 契约以兼容单测。
3. **桌面壳启动防闪烁**：
   - `app_desktop.py` 中 `webview.create_window(..., background_color="#0b0d12")` 固定深色底。保持与默认深色 `--bg` 同步即可；若后续桌面壳支持读取用户主题偏好，可根据配置切换为 `#f3f5f9`。

---

## 4. 组件规范

### 4.1 布局外壳（`.shell` / `.sidebar` / `.topbar` / `.content`）
- **桌面侧边栏**：固定宽 `13.75rem`（220px），紧凑桌面（`<= 1120px`）收窄至 `12rem`（192px），背景 `--side`，右侧 `1px solid var(--line)`。
- **品牌标识 `.brand-mark`**：改用纯色 `--pri-bg` + `--radius-md`，去除双色渐变与外发光阴影，保持图标清晰干练。
- **导航项 `nav button`**：
  - 最小高度 `var(--ctrl-h-md)`（36px），内边距 `var(--sp-2) var(--sp-3)`，圆角 `var(--radius-md)`。
  - 选中态 `.on`：纯色底 `var(--acc-soft)` + 文字 `var(--txt)` + 左侧 `3px solid var(--acc)` 指示线（去掉 `linear-gradient(90deg, ...)`）。
  - 所有 `<svg>` 图标添加 `aria-hidden="true"`；`.nav-badge` 除颜色点外附带 `.sr-only` 状态文案（如「有异常」「待处理」「运行中」）。
- **顶栏 `.topbar`**：
  - 高度紧凑（约 `3.25rem`），吸顶 `position: sticky; top: 0; z-index: var(--z-topbar)`，纯色背景 `var(--topbar-bg)` + 底边框 `1px solid var(--line)`。
  - 面包屑在桌面端只显示当前定位（弱化），移动端省略冗余前缀「签到控制台 / 」仅保留当前页名或直接由导航高亮承担，释放首屏空间。
- **版本徽章 `#verBadge`**：
  - 桌面端位于侧栏底部 `.side-foot`；**移动端禁止连同 `.side-foot` 一并彻底隐藏**，应将版本状态（特别是有新版本 `.ver-badge.up` 时）保留在顶栏或外观弹层底部，确保手机浏览器不丢失更新提示入口。

### 4.2 按钮体系（`.btn`）
建立清晰且克制的 5 级按钮语义，统一高度与内边距：

| 变体 | 类名建议 | 视觉样式 | 使用约束 |
|---|---|---|---|
| 主操作 Primary | `.btn.pri` | 实心 `--pri-bg`、白字、无扩散光晕阴影 | **单屏最多 1 个**（如总览「签到领福利」、当前面板「保存」/「执行」） |
| 轻强调 Subtle | `.btn.subtle`（新增） | 底 `--acc-soft`、字 `--acc`、边框 `--acc-bd` | 账号卡内「签到 / 签到领饲料」、待办行内直达主操作，替代多处滥用 `.btn.pri` |
| 次操作 Secondary | `.btn` | 底 `--card2`、字 `--txt`、边框 `--line-strong` | 常规功能操作（只读检查、刷新状态、查看、复制） |
| 危险描边 Danger | `.btn.danger` | 底 `--card2`、字 `--bad`、边框 `--line-strong`（悬停 `--bad` / `--bad-soft`） | 停止、删除、注销、清除推送 |
| 危险确认 Danger-Primary | `.btn.danger-pri` | 实心 `--danger-bg`、白字 | 仅用于二次确认弹层内的不可逆/高风险确认按钮 |

- **尺寸规范**：
  - 常规 `.btn`：`min-height: var(--ctrl-h-md)`（桌面 36px / 移动 42px），`padding: 0 var(--sp-4)`，`border-radius: var(--radius-md)`。
  - 紧凑 `.btn.sm`：`min-height: var(--ctrl-h-sm)`（桌面 30px / 移动 38px），`padding: 0 var(--sp-3)`，`border-radius: var(--radius-sm)`。
  - 禁用态 `[disabled]`：不使用过低 `opacity: .42`（浅色下对比度跌至 2.61:1），改为降饱和边框 `--line` + 弱化文字 `--sub` + `opacity: .6` + `cursor: not-allowed`。

### 4.3 徽章与状态胶囊（`.badge` / `.pill`）
- **通用 `.badge`**：必须显式设置 `white-space: nowrap; flex-shrink: 0; border-radius: var(--radius-pill)`，内边距 `0.125rem var(--sp-2)`，字号 `var(--fs-12)`，行高 `1.4`。
- **全球通 `.badge.go`**：
  - 移除三段金属渐变与双层阴影，改用 `--go-bg` / `--go-bd` / `--go-txt` 扁平徽章；保留小型菱形前缀与 `white-space: nowrap`，且将账号表 `.col-type` 放宽至 `6.25rem`，彻底杜绝「全球 / 通」折行。
- **运行状态胶囊 `#taskPillTop`（`.pill.pill-btn`）**：
  - 高度与顶栏 `.btn.sm` 对齐（桌面 ≥ 30px，移动 ≥ 38px），补充 `aria-expanded` 与 `aria-controls="logDrawer"`。

### 4.4 KPI 卡片、统计条与微图表（`.kpis` / `.strip` / `.stats` / `.bars`）
- **KPI 卡片 `.kpi`**：
  - 移除 `::before` 顶部 2px 渐变彩条，改用统一的 `1px solid var(--line)` + `--radius-lg` + `--shadow-sm`；通过标题行右侧极小语义点（或微图表色）区分流量（`--acc`）与话费（`--ok`）。
  - 网格列数使用自适应方案（见第 5 节），避免 140% 字号缩放时 6 列挤成窄条导致大面积换行。
- **7 日柱状图 `.bars` / `.bar`**：
  - 柱体填充改为纯色 `var(--acc)`（移除写死的 `rgba(94,146,243,.55)` 渐变），默认 `opacity: .72`，悬停/聚焦 `opacity: 1`。
  - **禁止移除 `:focus-visible` 轮廓**，键盘聚焦时显示 `outline: 2px solid var(--acc); outline-offset: 2px`。
  - 针对首日（`:first-child`）和末日（`:last-child`）柱体的 `.tip`，改为左对齐（`left: 0; transform: none`）与右对齐（`left: auto; right: 0; transform: none`），防止被外层 `.acct { overflow: hidden }` 裁切。

### 4.5 待办行动中心（`.todo`）
- 桌面端保持左侧 `3px` 状态色条 + 单行「圆点 + 说明文案 + 右侧直达按钮」；行内按钮使用 `.btn.sm.subtle` 或 `.btn.sm`，避免抢夺页头 Primary 按钮焦点。
- **窄屏（`<= 640px`）统一步调**：将 `.todo .it` 改为一致的纵向两段布局（上方「圆点 + 文案」占满整行，下方按钮统一靠左或撑满操作行），或使用 CSS Grid `grid-template-columns: auto 1fr`，彻底消除当前「短文案按钮在右、长文案按钮掉到左下」的参差跳动。

### 4.6 表单控件与设置页布局（`.frow` / `.inp` / `.chk` / `.dropzone`）
- **标签与字段归属**：
  - 仅在有明确 `for` 指向唯一控件时使用 `<label>`；分组前缀（「选项」「伪造类」「天天大转盘」「自动查找」等）改用 `<span class="flbl">` 或 `<fieldset><legend>`。
  - 修复 `static/index.html` L423-424 两个 `<label for="sAt">` 重复指向同一输入框的问题。
- **桌面表单对齐**：设置页与手动执行区中，标签列固定统一宽度 `6.5rem`（移动端自动 `100%` 置顶）；复杂混合行（如「邮箱收 HAR」和「自动策略」）按逻辑子组分行，避免勾选框、下拉框、数字框和说明文本无规律挤在一行。
- **移动端归属间距（格式塔邻近性）**：在 `<= 640px` 下，字段项内部（标签 → 输入框 → 辅助说明）间距为 `var(--sp-1)`（4px），相邻 `.frow` 之间间距扩大到 `var(--sp-4)`（16px）或增加浅分隔线，明确区分每一条说明文字归属哪个输入框。
- **iOS 防放大**：在 `<= 640px` 或 `@media (pointer: coarse)` 下，`.inp` 与 `select.inp` 字号强制 `font-size: max(1rem, var(--fs-14))`（≥ 16px），防止 iOS Safari 聚焦输入框时触发页面自动缩放。
- **统一 `<select>` 样式**：保持原生下拉可用性，统一自定义右侧箭头图标（使用 `currentColor` SVG）与内边距，避免 Windows / macOS / Linux 三端箭头距右边距不一致。
- **HAR 拖拽区 `.dropzone`**：增加明确键盘焦点态与拖拽激活态（`border-style: solid; border-color: var(--acc)`），移动端文案自然适配点击选择。

### 4.7 表格与横向滚动容器（`.tablewrap` / `.stab` / `.fbtab` / `.runtab` / `#ledgerTable`）
- `.tablewrap` 增加 `tabindex="0"` 与 `role="region" aria-label="<表名>"`，让纯键盘用户可左右滚动宽表格。
- `.tablewrap` 发生横向溢出时，在左右边缘增加轻量阴影指示或明确显示 `.scrollhint`（目前 `.scrollhint` 仅在定时任务页有一处且只在 `<= 640px` 显示，账号表、台账表、流量银行表在平板或 140% 缩放下也会横向滚动，应统一机制）。
- 表格表头采用 `font-weight: var(--fw-medium)`，数字列统一 `.num` 右对齐与 `tabular-nums`，状态徽章列统一不换行。

### 4.8 弹层、弹出菜单、抽屉与轻提示（`.modal` / `.popover` / `.log-drawer` / `.toast`）
- **右侧账号详情抽屉 `#drawerScrim`（`.drawer`）**：移动端全宽、桌面端贴右；打开时背景 inert；内部短信登录区与同设备互踢预警见 1.2。
- **外观弹出层 `#appearPop`（`.popover`）**：
  - 桌面端保持相对 `#btnAppear` 右对齐；
  - **移动端（`<= 640px`）改为固定视口安全定位**：`position: fixed; left: var(--sp-3); right: var(--sp-3); top: auto; width: auto;`（或限制 `max-width: calc(100vw - 1.5rem)` 并动态/固定贴右），彻底解决 390px 屏幕上 `left: -18px` 左侧被裁切的问题。
- **模态弹层 `.modal` / `.modal.cfm`**：
  - 补充 `-webkit-backdrop-filter: blur(4px)` 兼容 macOS WKWebView / iOS Safari。
  - `max-height: 84vh; max-height: 84dvh;` 防止移动浏览器地址栏遮挡。
  - `<= 640px` 时外边距缩至 `var(--sp-3)`，内边距缩至 `var(--sp-4)`，底部预留 `env(safe-area-inset-bottom)`。
  - **弹层内错误反馈**：在 `.modal .bb` 顶部预留轻量行内错误槽（或令表单校验错误同步呈现在弹层内），避免打开弹层提交非法手机号时错误条渲染在被遮罩覆盖的 `#errBox` 后面。
- **底部迷你日志抽屉 `#logDrawer`**：
  - 移动端底部增加 `padding-bottom: env(safe-area-inset-bottom)`；
  - 展开时若 `.toast` 触发，移动端 `.toast` 优先位于顶部安全区（`top: calc(var(--sp-3) + env(safe-area-inset-top))`），避免与底部 `.log-drawer`（`z-index: 80`）在屏幕底端视觉重叠。

### 4.9 福建活动子标签（`.subtabs`）与折叠指引（`details.guide`）
- **`.subtabs`**：桌面端保持分段标签条；移动端（`<= 640px`）改为单行横向平滑滚动（`display: flex; width: 100%; flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none`），避免折成 4+2 两行侵占首屏。
- **WAI-ARIA Tabs 键盘支持**：`#actTabs` / `#insTabs` / `#setTabs` 配合 `ArrowLeft` / `ArrowRight` / `Home` / `End` 方向键切换焦点并更新 `tabindex="0/-1"`（旧 `#bassTabs` 已由 `#actTabs` 取代，保留 `setBassTab()` 兼容别名）。
- **`details.guide summary` / `.act-details summary`**：设置 `min-height` 与上下内边距（移动端 ≥ 36~40px），并显式提供 `:focus-visible` 圆角焦点框。

---

## 5. 响应式断点与跨平台适配方案

### 5.1 断点体系

结合桌面 WebView 默认尺寸（`1440×920`）、最小尺寸（`1000×680`）、平板/分屏与主流手机浏览器（`360px ~ 430px`），定义 4 档主断点，并辅以自适应网格应对 `rem` 根字号缩放（`80% ~ 160%`）：

| 档位 | 视口宽度 | 典型场景 | 导航形态 | 4 格 KPI `.metrics` | 号码卡 `.phone-grid` | 活动卡 `.act-cards` |
|---|---|---|---|---|---|---|
| **Wide** | `>= 1280px` | 桌面默认窗口（1440px）、常规显示器 | 左侧固定栏 `13.75rem` | 4 列 × 1 行 | 2 列 | 2 列 |
| **Compact Desktop** | `1000px ~ 1279px` | pywebview 最小窗口 `1000×680`、小屏笔记本 | 左侧紧凑栏 `12rem` | 2 列 × 2 行（`<=1180px`） | 2 列 | 2 列 |
| **Tablet / Split** | `641px ~ 999px` | 平板竖屏、桌面半屏分屏 | 左侧紧凑栏 `10.75rem` | 2 列 × 2 行 | 单列堆叠 | 1 列 |
| **Mobile** | `<= 640px` | 手机浏览器（360~430px） | 顶部吸顶单行可滑标签栏 | 2 列 × 2 行（`repeat(2,minmax(0,1fr))`） | 单列堆叠 | 1 列 |

> **关键改进说明**：
> 1. **v3.3 四格 KPI**：`.metrics` 固定 `本月流量 / 本日流量 / 本月话费 / 本日话费` 4 张卡片；Wide 4 列一行，`<=1180px` 折成 2×2，并收紧卡片内边距（`var(--sp-3)`）与主字号（`1.375rem`），首屏信息效率更高。
> 2. **账号卡片与抽屉**：`.phone-grid` 桌面 2 列，`<=999px` 单列；右侧详情抽屉 `<=640px` 占满视口。旧版「6 列 KPI / `.kpis` / `.kpi-sys` 凭证卡」已随 v3.3 移除。

### 5.2 跨平台 WebView 引擎适配清单

| 平台 / 引擎 | 已知差异与风险 | 规范要求 |
|---|---|---|
| **Windows (Edge WebView2)** | 深色模式未声明 `color-scheme` 时复选框发白；`1000×680` 最小窗口主区较窄 | 强制声明 `color-scheme: dark / light`；优化 `1000px` 断点内边距（`.content` 左右从 `2rem` 降为 `1.25rem`） |
| **macOS (WKWebView / Safari)** | 需 `-webkit-backdrop-filter`；`PingFang SC` 优先级被 `Microsoft YaHei` 压制；`Consolas` 缺失回退到 `Courier New` | 补齐 `-webkit-backdrop-filter`；调整 `--font-ui` 与 `--font-mono` 顺序；使用 `-webkit-font-smoothing: antialiased` |
| **Linux (WebKitGTK / Firefox)** | 无 `Inter` / `Segoe UI` / `YaHei` 时易回退低质量字体；`::-webkit-scrollbar` 在 Firefox 无效；旧版 WebKitGTK 对 `:has()` 支持有限 | `--font-ui` 补齐 `Noto Sans CJK SC` / `Source Han Sans SC` / `WenQuanYi Micro Hei`；补充标准 `scrollbar-width: thin; scrollbar-color: var(--scroll-thumb) transparent`；`.act-card:has(details[open])` 视为渐进增强，不依赖其保证可读性 |
| **手机浏览器 (iOS Safari / Android Chrome)** | `100vh` 含地址栏；`<input>` < 16px 自动缩放；`background-attachment: fixed` 滚动掉帧；触控热区偏小；刘海屏/底栏遮挡 | `100dvh` 渐进覆盖 `100vh`；`viewport-fit=cover` + `env(safe-area-inset-*)`；移除 `background-attachment: fixed`；表单字号 `>= 16px`；`@media (pointer: coarse)` 提升触控高度至 `>= 40px`；修复 `#appearPop` 左侧溢出；压缩移动端顶部三层头部高度并将导航与顶栏协同吸顶 |

---

## 6. 可访问性（A11y）检查基线

1. **地标与跳链**：将 `<div class="main">` 或其内部 `.content` 外包改为 `<main id="mainContent">`，在 `<body>` 顶部增加视觉隐藏、聚焦可见的「跳到主内容」链接。
2. **表单语义**：消除无 `for` 的 `<label>` 与重复 `for="sAt"`；为无可见标签的输入框（如表格内 `#st_<kind>` 触发时刻输入框、日志过滤框 `#logFilter`）补充 `aria-label`。
3. **焦点可见性**：全局保留 `:focus-visible { outline: 2px solid var(--acc); outline-offset: 2px; }`，删除 `.bar:focus-visible { outline: none }`。
4. **状态同步**：
   - `#taskPillTop` 同步 `aria-expanded` 与 `aria-controls="logDrawer"`。
   - `.nav-badge` 与 `.tab-dot` 同步可供屏幕阅读器读出的文本描述，而非仅依赖 `title` 和颜色圆点。
   - 重要表单校验错误（如时刻格式错误、弹窗内手机号非法）除 Toast 外需在就近区域或 `role="alert"` 节点稳定展示。
5. **减少动态效果**：除保留现有 CSS `@media (prefers-reduced-motion: reduce)` 外，JS 中 `scrollIntoView`（`static/js/runner.js` L15、`static/js/update.js` L37）在检测到 `prefers-reduced-motion: reduce` 时改为 `behavior: 'auto'`。

---

## 7. 需改进的具体问题清单

按优先级排序，所有条目均已结合源码与实际渲染截图（深色/浅色、1440px、1000×680、140% 缩放、390×844 手机端）验证。

### P0：阻断可读性或明显布局破损

| 编号 | 维度 | 文件与定位 | 现状问题（实测证据） | 改进方案 |
|---|---|---|---|---|
| **P0-1** | 深浅色 / A11y | `static/app.css:73, 396, 408, 546, 561, 572`<br>`.console .ok/.err/.hl`、`.outbox-body`、`.outbox-head`、`.log-drawer .ld-body`、`.modal .log-pre` | 浅色主题下日志终端仍为深底 `--cons-bg: #111622`，却复用为白底调暗的 `--ok/#15803d`、`--bad/#dc2626`、`--warn/#b45309` 与 `--sub/#5b657a`，实测对比度仅 **3.60:1 / 3.74:1 / 3.60:1 / 3.09:1**（远低于 WCAG AA 4.5:1），浅色模式下日志几乎糊成暗色。 | 引入独立终端语义 token（`--cons-ok/#4ade80`、`--cons-warn/#fbbf24`、`--cons-err/#f87171`、`--cons-dim/#94a3b8`、`--cons-head-bg`、`--cons-head-txt`），深浅主题统一使用。 |
| **P0-2** | 组件 / 布局 | `static/app.css:336, 343-353, 381`<br>`.badge`、`.badge.go`、`.col-type` | `.badge` 未设 `white-space: nowrap` 且 `.col-type` 宽仅 `5.5rem`；在账号列表中「全球通」被挤压折成两行（「全球 / 通」），把胶囊撑成金色椭圆块。 | `.badge` 添加 `white-space: nowrap; flex-shrink: 0;`；`.col-type` 放宽至 `6.25rem`；`.badge.go` 改为扁平克制 token（`--go-bg/bd/txt`）。 |
| **P0-3** | 手机适配 | `static/app.css:181-188`<br>`.popwrap`、`.popover`（`#appearPop`） | 390px 手机端顶栏换行后 `#btnAppear` 位于居中偏左（`right: 230px`），`.popover` 固定 `width: 15.5rem`（248px）且 `right: 0`，实测弹出后 `left: -18px`，左侧 18px 直接被视口裁切。 | `<= 640px` 改为固定视口安全定位（`position: fixed; left: var(--sp-3); right: var(--sp-3); width: auto;`）并紧贴顶栏下方弹出。 |
| **P0-4** | 手机适配 | `static/app.css:501-510`<br>`.inp`、`select.inp` | 输入框与下拉框字号为 `var(--fs-13)`（13px），在 iOS Safari 聚焦时会强制触发整页自动放大。 | 在 `<= 640px` 或 `@media (pointer: coarse)` 下将 `.inp` 字号设为 `max(1rem, var(--fs-14))`（≥ 16px）。 |

### P1：显著跨平台差异、交互体验与可访问性缺陷

| 编号 | 维度 | 文件与定位 | 现状问题（实测证据） | 改进方案 |
|---|---|---|---|---|
| **P1-1** | 跨平台 / 主题 | `static/app.css:1-82`<br>`:root`、`:root[data-theme="light"]`、`static/index.html:7`、`static/js/core.js:289` | 未声明 `color-scheme`，Windows Edge/WebView2 深色模式下未勾选的 `<input type="checkbox">` 呈现刺眼白方块、原生 `<select>` 菜单与滚动条发白；且首次访问未遵循 `prefers-color-scheme`。 | 在 `:root` 与 `[data-theme="light"]` 分别声明 `color-scheme: dark / light`；无本地存储记录时按 `prefers-color-scheme` 初始化。 |
| **P1-2** | 手机适配 / 触控 | `static/app.css:165, 250, 256, 523, 622-640`<br>`.btn.sm`、`.pill.pill-btn`、`.ver-badge`、`details summary` | 390px 手机端实测单页存在 **16~22 个高度 < 32px** 的可点控件（`#taskPillTop` 26px、`.btn.sm` 28px、`summary` 18~23px），触屏误触率高。 | 通过 `@media (pointer: coarse)` 与 `<= 640px` 将可交互控件最小点击高度提升至 `38px~44px`。 |
| **P1-3** | 手机适配 / 功能入口 | `static/app.css:629`<br>`.sidebar .brand, .side-foot { display: none }` | 手机端隐藏 `.side-foot` 连带隐藏了 `#verBadge` 与 `#hsub`，导致手机浏览器看不到版本号与新版本「↑」更新入口。 | 移动端将 `#verBadge`（或仅更新态提示）移入外观弹层或顶栏合适位置，保证功能入口全端可达。 |
| **P1-4** | 手机适配 / 布局 | `static/app.css:319-322`<br>`.todo .it`、`.todo .it .txt` | `.todo .it .txt` 设 `min-width: 13.75rem`（220px）配合 `flex-wrap: wrap`，390px 手机端待办行内短文案按钮在右、长文案按钮折到左下，视觉跳动杂乱。 | `<= 640px` 统一改为纵向两段布局或固定对齐栅格，按钮位置全部一致。 |
| **P1-5** | 手机适配 / 表单 | `static/app.css:496-499, 622-640`<br>`.frow`、`.frow label` | 移动端 `.frow` 内部 `gap: var(--sp-2)` 与行间 `margin-bottom: var(--sp-2)` 均为 8px，导致设置页中每个输入框下方的 `.muted` 说明文字在视觉上与下一行标题等距，归属模糊。 | 移动端 `.frow` 改为字段块布局：块内 `gap: var(--sp-1)`，块间 `margin-bottom: var(--sp-4)`，并令标签 `min-width: 100%`。 |
| **P1-6** | 手机适配 / 信息密度 | `static/app.css:622-638`<br>`.sidebar`、`.topbar`、`.phead`、`.kpis` | 手机端导航+顶栏+页头操作三层叠加吃掉首屏前 ~330px，且 `.kpis` 设为单列 `1fr` 拉长至一屏高度；同时 `.sidebar` 为 `position: static` 滚动即消失，长页切页需滚回顶部。 | 移动端精简顶栏冗余标题前缀、导航与精简顶栏协同吸顶、`.kpis` 改为 `repeat(2, minmax(0, 1fr))` 成对展示；`.subtabs` 改为单行横向滑动。 |
| **P1-7** | 手机适配 / 视口 | `static/index.html:5`、`static/app.css:94, 106, 112, 540, 564, 639`<br>`body`、`.shell`、`.sidebar`、`.modal .box`、`.log-drawer`、`.toast` | 缺少 `viewport-fit=cover`、`100dvh` 渐进增强与 `env(safe-area-inset-*)`；手机端底部 `.toast`（`bottom: 1rem`）与底部 `.log-drawer` 易重叠；`.modal` 手机端 `padding: 1.5rem` 偏大压缩内容。 | 使用 `dvh` 渐进增强与安全区边距；移动端 `.toast` 放顶部安全区避免与抽屉打架；`.modal` 在 `<= 640px` 收窄边距。 |
| **P1-8** | 对比度 / A11y | `static/app.css:58-69, 129, 154, 336-341`<br>浅色 `.badge.ok/warn/bad`、`.nav-group`、`.side-foot-sub` | 浅色模式软底徽章对比度仅 **4.14~4.33:1**；`.nav-group`（`opacity: .75`）与 `.side-foot-sub`（`opacity: .72`）在浅色下仅 **3.14~3.33:1**、深色下 **3.84~4.08:1**。 | 略加深浅色语义前景色并微调 soft 底透明度（全线 ≥ 5.0:1）；删除 `opacity` 二次衰减，改用 `--sub-muted`。 |
| **P1-9** | 视觉装饰 / 性能 | `static/app.css:3, 48, 88-89, 119-120, 143, 286-289, 428`<br>`body`、`.brand-mark`、`nav button.on`、`.kpi::before`、`.bar` | `body` 使用双径向渐变 + `background-attachment: fixed`（移动端掉帧）；导航选中态、KPI 顶线、柱状图存在无意义装饰渐变且混用深色硬编码 RGB。 | 移除 `body` 背景渐变与 `background-attachment: fixed`；导航选中、品牌徽标、KPI 卡片与柱状图全部改为纯色 token。 |
| **P1-10** | 跨平台 / WebView | `static/app.css:44, 103, 301-304, 404, 538, 544, 557, 569`<br>`--font-ui`、`.console`、`.modal`、`::-webkit-scrollbar` | `--font-ui` 缺 `-apple-system` 与 Linux 中文字体；等宽字体不统一（`.console` 缺 `ui-monospace` 退化为 `Courier New`）；`.modal` 缺 `-webkit-backdrop-filter`；缺少标准 `scrollbar-color/width`。 | 统一 `--font-ui` 与 `--font-mono`；补齐 `-webkit-backdrop-filter` 与标准滚动条属性。 |
| **P1-11** | A11y / 键盘 | `static/app.css:432`、`static/index.html:12, 43, 47, 167-174, 423-424`、`static/js/activities.js` | `.bar:focus-visible { outline: none }` 抹除焦点环；缺少 `<main>` 地标与 Skip Link；`#sAt` 存在两个 `<label for="sAt">`；多处无关联 `<label>`；`#actTabs`（旧 `#bassTabs`）缺方向键漫游；`.tablewrap` 不可键盘滚动；`#taskPillTop` 缺 `aria-expanded`；弹层提交报错被遮罩挡在背后 `#errBox`。 | 恢复焦点环、补齐语义地标与 ARIA 属性、清理无效/重复 `<label>`、在弹层内同步显示校验错误。 |

### P2：视觉层级、信息密度与工程收敛

| 编号 | 维度 | 文件与定位 | 现状问题（实测证据） | 改进方案 |
|---|---|---|---|---|
| **P2-1** | 视觉层级 | `static/index.html:78`、`static/js/dash.js:72-83, 188-194`<br>`.btn.pri` 分布 | 总览单屏同时出现 5 个以上高饱和蓝色 `.btn.pri`（页头 1、待办 2、各账号卡每平台 1），弱化主操作视觉锚点。 | 仅保留页头主操作为 `.btn.pri`，待办行与账号卡内操作改为 `.btn.sm.subtle`（轻强调）。 |
| **P2-2** | 缩放适应 | `static/app.css:279, 610-620`<br>`.kpis`、`.sidebar` | 1440px 视口在 140% 字号缩放时因仍 > 1200px，`.kpis` 死守 6 列导致单卡仅 ~165px 宽，文案多行折断；`1000×680` WebView 最小窗口 `.content` 两侧留白仍为 32px。 | `.kpis` 采用 `auto-fit` / `minmax(11.5rem, 1fr)`（桌面限最多 6 列）；在 `<= 1200px` 收紧 `.content` 横向内边距至 `var(--sp-5)`。 |
| **P2-3** | 圆角与间距收敛 | `static/app.css:117-595`<br>10 种零散圆角与 L582-590 硬编码 px 工具类 | 混用 `.25rem/.3125rem/.375rem/.4375rem/.5rem/.5625rem/.625rem/.6875rem/.75rem/99px` 共 10 种圆角，以及 `14px/16px/7px/6px/4px` 硬编码间距。 | 全部收敛为 `--radius-sm/md/lg/pill` 4 级圆角与 `--sp-1..8` 间距 token。 |
| **P2-4** | Tooltip 边界 | `static/app.css:326, 433`<br>`.acct`、`.bar .tip` | `.acct { overflow: hidden }` 会裁切 7 日柱状图首日与末日居中定位的 `.tip`。 | `:first-child .tip` 左对齐、`:last-child .tip` 右对齐，或将 `.acct` 改为仅头部切圆角、允许内部浮层不裁切。 |
| **P2-5** | 硬编码色值 | `static/app.css:302-303, 408, 538, 546, 560-561, 571-572` | `#8b96b8`、`rgba(0,0,0,.64)`、`rgba(130,140,160,.3)`、`rgba(255,255,255,.03)` 散落多处未入 token。 | 统一收口为 `--cons-dim`、`--scrim`、`--scroll-thumb`、`--cons-head-bg`。 |
| **P2-6** | 动效一致 | `static/js/runner.js:15`、`static/js/update.js:37` | `scrollIntoView({ behavior: 'smooth' })` 未尊重系统 `prefers-reduced-motion: reduce`。 | 封装滚动辅助函数，检测减少动态偏好时使用 `behavior: 'auto'`。 |
| **P2-7** | 禁用态可读性 | `static/app.css:244`<br>`.btn[disabled]` | 浅色模式下 `opacity: .42` 使按钮文字对比度降至 **2.61:1**，辨识吃力。 | 调整禁用态为 `--sub` 文字 + `--line` 边框 + `opacity: .6`。 |

---

## 8. 后续实施与回归验证清单

当进入 `static/` 代码改造阶段时，建议按以下顺序推进并验收：
1. **第一批（Token 与主题基线）**：落地第 2 节完整 CSS 变量、独立日志终端色板（P0-1）、`color-scheme` 与跨平台字体栈（P1-1、P1-10）、去除无意义渐变（P1-9）。
2. **第二批（组件与响应式修复）**：修复全球通徽章折行（P0-2）、移动端 `#appearPop` 裁切（P0-3）、iOS 16px 防缩放（P0-4）、触控热区与待办/表单/KPI 移动布局（P1-2~P1-7）、按钮层级收敛（P2-1）。
3. **第三批（A11y 与细节打磨）**：补齐语义地标、`<label>` 修复、焦点环与键盘导航（P1-11）、Tooltip 边界与 JS 减少动态效果（P2-4、P2-6）。
4. **必跑验证**：
   - `npm run lint:js` 与 `npm run test:js`（前端单测与 DOM 契约）
   - `python -m unittest discover -s tests -v`（含 `tests/test_ui.py`）
   - `python tests/browser_smoke.py`（补充检查浅色模式、1000×680、140% 缩放及 390px 移动端 `#appearPop` 不越界与零横向溢出）
