# UI v2 · Quiet Signal — 设计契约、参考源与验收记录

> 本次只重建表现层。`server.py`、`aijia/`、所有 `/api/*` 与 `/streams/*` 契约未改动；旧前端完整备份并打了 Git 标签。

## 1. 旧界面盘点与功能契约（必须 100% 保留）

旧栈：Python 标准库 HTTP 服务 + 原生 HTML/CSS/JS（无构建步骤）+ 本地 hls.js 1.5.20 + qrcode-generator 1.4.4 + FFmpeg 转码。目标：当前 Chrome / Edge / Firefox / Safari，桌面与移动视口，跟随系统深浅色。

| 页面 / 区域 | 功能、数据接口 | 交互与边界状态 |
|---|---|---|
| 访问密码 `#gate` | `POST /api/auth/login`；会话 Cookie + CSRF | 空密码、密码错误、限速、密码显隐、提交中、401 回门、键盘 Enter |
| 扫码绑定 `#link` | `POST /api/account/qr`、`GET /api/account/qr/{id}` | 生成中、等待扫码、确认成功、二维码过期、生成失败、刷新、锁定 |
| 监控台外壳 | `GET /api/auth/status`、`POST /api/auth/logout`、`POST /api/account/logout` | 账号脱敏手机号、刷新设备、锁定、退出确认、移动端更多菜单、Esc/方向键 |
| 设备与统计 | `GET /api/cameras` | 骨架加载、0 台空状态、读取失败+重试、在线/离线、总数/在线/观看数、状态更新时间 |
| 摄像头画面 | `POST /api/cameras/{id}/live`、`GET/POST /api/streams/{id}[/stop]`、同源 `/streams/{id}/index.m3u8` 与分片 | idle → connecting → live ↔ buffering → error/idle；自动首路、单路观看/停止/重试、全部播放/停止、静音、全屏、HLS fatal 恢复、自动停止与保活 |
| 云台 | `POST /api/cameras/{id}/ptz` | 仅支持机型且当前路直播中显示；按住 450ms 重复、松开即停、键盘 Enter/Space、失败提示 |
| 云回放 `<dialog>` | `GET /api/cameras/{id}/playback?start&end`、`POST /api/cameras/{id}/playback` | 日期切换、查询骨架、空录像、查询失败、选中片段、载入/播放/中断/结束、停止、Esc/关闭按钮/点遮罩 |
| 全局反馈 | 页面内 toast、内联错误、按钮 busy、`aria-live` | 成功/信息/错误、可关闭、悬停或聚焦暂停计时、最多 3 条、不抢焦点 |
| 危险确认 `<dialog>` | 退出爱家账号前确认 | `role=alertdialog`、初始焦点取消、Tab 陷阱、Esc 取消、提交中禁用双按钮、成功后清除并进入扫码 |

回滚点：Git 标签 `ui-v1-baseline` → `702e10a5482f843f58ffcb433aa6e2ad71314a2b`；本地备份 `reverse/ui-v1-backup/{index.html,styles.css,app.js}`。新文件从零重写，没有旧选择器补丁。

## 2. 三个参考源的实际读取与兼容结论

### 2.1 UI/UX Pro Max（已安装，可检索）

- 上游：<https://github.com/nextlevelbuilder/ui-ux-pro-max-skill>，MIT，核查时 `main` 最新提交 `3e3f09bd45`（2026-12-21）。
- 本机：`~/.agents/skills/ui-ux-pro-max` → `~/.claude/skills/ui-ux-pro-max`，含 `SKILL.md`、`scripts/search.py`、`data/`、`references/`。实际清点：styles 89 行、colors 194、typography 74、ux-guidelines 141、products 194、icons 105、ui-reasoning 194。
- 真实执行 `python3 .../scripts/search.py ... --design-system`、`--domain style/color/typography/product/ux`、`--persist --tokens dtcg`。生成物：[MASTER.md](../design-system/aijia-web/MASTER.md)、[tokens.json](../design-system/aijia-web/tokens.json)。
- 第一次宽查询给出 App Shell + OLED；第二次产品查询给出 Glassmorphism + Real-Time/Operations Landing；最终用“minimalism swiss style smart home security monitoring dashboard precise calm”并设 `variance=3, motion=2, density=6`，命中 **Minimalism & Swiss Style（Light supported / Dark supported）**。产品库把 Glassmorphism 列为 Smart Home 首选，但其“多层透明、vibrant background”与用户要求的克制玻璃边界冲突，因此只把玻璃降为功能层材质，不混搭成第二种主风格。
- 工具无 `html` 纯原生栈；`html-tailwind` 也不匹配（本项目无 Tailwind）。因此采用其通用 UX 规则 + 原生 CSS 实现，未伪称运行了框架栈检索。

### 2.2 Liquid Glass 文档（已直接读取，实际组件不兼容当前栈）

- 直接抓取并读取：`/docs`、`/llms.txt`、`/docs/introduction.md`、`installation.md`、`layout.md`、`ai.md`、`button.md`、`button-group.md`、`tabs.md`、`dialog.md`、`popover.md`、`toast.md`、`input.md`、`card.md`、`select.md`。站点页脚版本 **v3.4 Beta**。
- 实际覆盖 21 项：GlassButton、GlassActionButton、GlassTabs、GlassBadge、GlassSlideToConfirm、GlassCard、RangeSlider、Switch、Checkbox、GlassSelect、GlassButtonGroup、GlassDropdownMenu、GlassPopover、GlassMenu、GlassSearch、GlassInput、GlassDialog、GlassAccordion、GlassToaster、GlassDateReel、sweepPage。
- 文档原文事实：组件是 **React 组件**，由 **WebGL2** 单引擎在 canvas 绘制玻璃；要求 **React 19、Tailwind CSS v4、`@/` 别名**，通过 shadcn CLI 或手拷 `components/liquid-glass/`，没有 npm 包；行为依赖 beta 的 `@ui-sdk/core`、`@ui-sdk/react`。无 WebGL2 或首帧前回退普通 CSS；reduced motion 下弹簧静止；Dark mode 读取最近不透明背景与自身颜色。
- 兼容判断：本项目是 Python 标准库 + 原生 HTML/CSS/JS，无 React 19 / Tailwind v4 / 构建链。**不安装这些组件依赖，不伪造 `GlassDialog` 等导入**。只借鉴文档中的视觉与交互规则，用 CSS `backdrop-filter` 做功能性玻璃近似；无 WebGL 折射/色散/弹簧引擎。
- 采用的文档条目：
  - `layout.md`：**“Glass on the controls, plain panels”**——玻璃只给控件/工具栏，侧栏、画面、卡片、表单保持实底；**“One height per row”**——按钮/工具统一 44px 触控高度；**“Icons for actions, words for choices”**——播放/静音/全屏/关闭用 SVG 图标并带可访问名称，选择用文字；**“Pick what opens by what it holds”**——整页任务用 Dialog，动作溢出用 Dropdown/Menu，瞬态消息用 Toaster。
  - `card.md` / `dialog.md`：对话框为 frosted pane + 页面 dim；不把 GlassCard 当布局盒。文档默认 `tint 0.6 / blur 10.25` 是组件参数，不是复制 Demo；本项目令牌取 `dialog fill 0.88 / blur 20px / saturate 1.25 / scrim 0.34(light)·0.58(dark)` 保证文字。
  - `toast.md`：瞬态、不抢焦点、live region 播报、reduced motion 只淡入。
  - `popover.md` / `menu.md` / `dropdown-menu.md`：仅移动端更多操作的小浮层，Esc/外点关闭、焦点归还。
- 明确不用：GlassCard、GlassInput、GlassSearch、GlassSelect、GlassTabs、GlassAccordion、GlassBadge、GlassSlideToConfirm、GlassDateReel、sweepPage、GlassActionButton；不把视频画面、侧栏、卡片、密码表单、回放列表、统计条做成玻璃；不采用 WebGL2 引擎、不引入 React/Tailwind。

### 2.3 Apple Design（已安装，作为审查尺）

- 上游：<https://github.com/dickwu/apple-design-skill>，MIT，本机 `~/.agents/skills/apple-design` 为 Git 仓库，HEAD `eb3fb3a`（与上游 main 一致），131 个参考文件。
- 已读：`SKILL.md`、`web-build.md`、`tokens.md`、`hig/liquid-glass.md`、`materials.md`、`accessibility.md`、`layout.md`、`typography.md`、`color.md`、`dark-mode.md`、`buttons.md`、`toolbars.md`、`loading.md`、`feedback.md`、`alerts.md`、`modality.md`、`writing.md`、`code-audit.md` 的玻璃部分。
- 实际运行其 `scripts/contrast.mjs` 的 `parseColor/composite/contrastRatio`：**57 组文字/背景（含玻璃最坏透底）全部 ≥4.5:1**，明细 [qa/apple-contrast-audit.txt](qa/apple-contrast-audit.txt)。

## 3. 锁定的设计系统

**一句话论点：** 监控台像一间安静、精确的值班室——画面是唯一鲜艳的东西；界面用瑞士网格、墨色/纸白表面和唯一一枚“信号绿”建立秩序。签名元素是登录页的同心镜头环，以及只有视频真正开始播放才亮起的绿色 LIVE 信号。

| 语义令牌 | 浅色 | 深色 | 来源 / 用途 |
|---|---|---|---|
| canvas | `#F1F5F9` | `#0F172A` | 深色背景取自库内 Smart Home/IoT 调色板；浅色作同色系纸白延伸 |
| surface | `#FFFFFF` | `#1B2336` | 库内 Card；侧栏、摄像头卡、弹窗内表单表面 |
| subtle | `#E2E8F0` | `#272F42` | 库内 Muted；骨架、次级填充 |
| text-1 | `#0F172A` | `#F8FAFC` | 库内 Background/Foreground 角色复用为主文字 |
| text-2 | `#475569` | `#94A3B8` | 库内 Muted Foreground；说明、标签 |
| accent / on-accent | `#15803D` / `#FFFFFF` | `#22C55E` / `#0F172A` | 库内 Accent `#22C55E`；浅色压深为 `#15803D` 才达到白字 5.02:1 |
| accent-hover | `#166534` | `#4ADE80` | 可访问 hover 变体 |
| danger / on-danger | `#B91C1C` / `#FFFFFF` | `#DC2626` / `#FFFFFF` | 库内 Destructive 语义；退出确认唯一实心危险动作 |
| focus-ring | `#15803D` | `#86EFAC` | 所有键盘焦点 2px outline + 3px offset |

- **字体**：Plus Jakarta Sans（UI/UX 工具 typography 命中：Smart Home controls / minimal tools / aesthetic dashboards），自托管 `static/fonts/` 可变 woff2（OFL），拉丁与数字用 Plus Jakarta Sans，中文回落到 PingFang SC / Microsoft YaHei / Noto Sans SC 系统字体；正文 16px/1.6、常规 400，控件 650，标题 700–750；小字最小 11px 只用于 badge/计时，说明最低 12px，避免细字重。
- **尺度**：间距 4/8/12/16/20/24/32/48/64；圆角 8 控件、12 内容、16 分组、22 浮层/胶囊；动效 150/200/250ms `cubic-bezier(.22,.8,.26,1)`，只用于 hover/入场/toast，不做滚动视差；工具生成的 GSAP Scroll Reveal 未引入（无 GSAP、无营销滚动动画，符合“subtle/ops”取舍）。
- **表面纪律**：纸白/墨色实底承载全部阅读与视频；无全站渐变、无霓虹描边、无嵌套透明卡片；阴影仅 1px 环境 + 低扩散层次。旧版的渐变大字、发光光斑、营销信息条、圆角玻璃卡片全部移除。

### 3.1 玻璃边界与降级

| 采用位置 | 材质映射 | 理由 |
|---|---|---|
| 顶部浮动工具栏 `.glass-bar` | regular：`--glass-bar-bg` light `rgba(255,255,255,.76)` / dark `rgba(15,23,42,.72)`，blur 24px，saturate 1.25，1px 半透明边 + 顶部内高光，radius 22 | 唯一常驻功能层；滚动时画面从下方经过，工具栏始终可读 |
| 云回放 / 危险确认 `<dialog>` | regular frosted：fill light `rgba(248,250,252,.88)` / dark `rgba(11,18,32,.88)`，blur 20px，saturate 1.25，scrim 34%/58% | 整页等待的短任务，内容区仍为实底输入/列表/视频 |
| Toast | transient：fill light `.92` / dark `rgba(15,23,42,.92)`，blur 16px，saturate 1.2 | 短暂到达，不抢焦点 |
| 移动端更多菜单 | compact menu：fill light `.94` / dark `rgba(15,23,42,.94)`，blur 18px | 只在手机溢出时出现，Esc/外点关闭 |

**不用玻璃：** 视频画面与播放工具（用深色实底叠加，保证对比与解码性能）、摄像头卡、侧栏、统计条、PTZ 控制坞、回放列表、输入框、按钮（主按钮实心绿；次按钮实底）。全屏同时常驻的 CSS 模糊表面只有顶部栏；弹窗/菜单/Toast 均为瞬态。

**降级：** ① `@supports not (backdrop-filter)` → 全部玻璃类变 `--bg-surface` 实底、`--text-1`、实边；② `prefers-reduced-transparency: reduce` → 同上且无 blur；③ `prefers-contrast: more` → 不透明表面 + 2px 边框 + 加强文字/焦点；④ `prefers-reduced-motion: reduce` → 动画/过渡压到 0.01ms、取消脉冲/扫描/骨架移动、**不自动起播首路**，用户仍可手动播放；⑤ 无硬件检测 API：只使用 4 个小型表面，无 WebGL/逐帧 canvas，低端机主要成本仍是视频转码而非模糊。

## 4. 模块 → 令牌 / UX 准则 / 参考项

| 模块 | 设计令牌与组件 | UI/UX Pro Max 准则（实际检索） | Liquid Glass / Apple 参考 |
|---|---|---|---|
| 访问密码 | canvas 右栏 + ink story 左栏；input 52px、可见 label、错误贴近字段、实心绿按钮 52px | “loading feedback matches expected wait”；“error summary/inline errors”；touch ≥44；body contrast | Apple `accessibility.md › Vision/Mobility`, `writing.md`；不用玻璃（长表单/登录实底） |
| 扫码绑定 | 同 split；QR 纯白静区；骨架/过期遮罩；文字步骤 | empty/loading feedback；skeleton；next action；focus | Liquid `GlassDialog` 不适用，QR 属内容层实底；Apple `loading.md` |
| 顶栏 | `.glass-bar` regular；单行 44px 控件；移动端 3 个动作收入菜单 | nav hierarchy、toolbar items deliberate、min touch、focus | Liquid `layout.md` Glass on controls；Apple `toolbars.md` 减少 toolbar 背景/颜色、`liquid-glass.md` regular |
| 侧栏/通道导航 | surface 实底、当前项 accent-soft、索引/名称/型号/状态文字+圆点 | current location visually indicated；信息层级；不靠颜色单独传意 | Apple `layout.md › Visual hierarchy`, `color.md › Inclusive color`；Liquid `layout.md` plain panels |
| 状态条 | 实底 surface 卡内数字 tabular；更新时间来自最近成功 `/api/cameras` | Real-Time/Ops：telemetry 仅在真实数据时标 live，显示更新时间；数据密度 6 | Apple `typography.md` hierarchy；无玻璃（数据展示区） |
| 摄像头卡/画面 | surface + 12 radius + 低阴影；画面始终深色；标题 h2；状态 pill 图标+文字 | skeleton → content；reserve space；44px；reduced motion；无 emoji；SVG | Apple `layout.md`, `loading.md`, `dark-mode.md`（媒体沉浸暗场）；Liquid `GlassCard` 明确不用，内容层 |
| 观看工具 | 深色实底 44px 图标按钮；`aria-label`；播放中才显示 LIVE | transport icons not words；visible focus；not color alone | Liquid `layout.md` Icons for actions；Apple `buttons.md › Content/Best practices` |
| PTZ 控制坞 | 当前直播且支持云台的上下文实底条；44px 十字键；按下 accent 填充 | touch target 44 + 8 spacing；pointer/keyboard alternatives；状态反馈 | Liquid `GlassButtonGroup` 的 toolbar 分组/单行高度思路，但保持实底避免多玻璃；Apple `accessibility.md › Mobility` |
| 云回放 Dialog | `dialog.showModal()` frosted regular；内部列表/视频实底；22 radius | modal escape/focus trap；empty list guidance；loading feedback；error recovery | Liquid `GlassDialog` frosted pane + dim、`GlassCard` 仅作为 pane 材质不承载长文；Apple `modality.md`, `alerts.md`, `liquid-glass.md` |
| 退出确认 | 原生 alertdialog 玻璃；初始焦点取消；danger 实心红；提交 busy | destructive confirm + Cancel；clear button titles；feedback accessible | Liquid `GlassDialog alert` 思路；Apple `alerts.md › Best practices/Buttons`, `feedback.md` |
| Toast | 右下（手机底部）单列；图标+短消息+44关闭；悬停/聚焦暂停 | status feedback near context；live region；timers pause | Liquid `GlassToaster` 的瞬态/不抢焦点/reduced-motion 淡入；Apple `feedback.md` |
| 移动端更多 | 44px `aria-haspopup=menu`；ArrowUp/Down、Esc 返回；compact glass | predictable overflow; keyboard; focus return | Liquid `GlassDropdownMenu`/`GlassMenu`；Apple `toolbars.md` overflow |
| 骨架/空/错/过期 | 骨架卡 aria-busy + aria-hidden；空/错面板实底+重试；二维码深色遮罩 | loading feedback; empty state message+action; error as close as possible | Apple `loading.md`, `writing.md`；无玻璃 |

## 5. Apple Design 前置预审与强制返工

### 5.1 改代码前对旧版的预审（驱动整体推翻）

- 旧版首屏是“渐变大字 hero + 统计 + 营销条”，监控画面退居其次 → `layout.md › Visual hierarchy` 先内容后装饰；新版删除 hero/信息条，标题“监控”+ 一行状态+画面。
- 旧版深色底上的 `--faint #607985`、11px 标签、32px 图标按钮偏小偏灰 → `accessibility.md › Vision/Mobility`；新版实底对比全部实测 ≥4.58:1，控件 ≥44px。
- 旧版几乎每块都是半透明渐变卡片 → `liquid-glass.md › Review checklist` 层纪律/克制；新版仅功能层四处。
- 旧版用 `window.confirm`，退出确认样式/焦点/提交中状态不可控 → `alerts.md`；改原生 `<dialog role=alertdialog>`，默认焦点取消。
- 旧版 live 徽标在视频真正播放前出现、无缓冲态 → UI/UX Real-Time 规则“live only when backed by current source”；新版 `playing` 才 live，`waiting/stalled` 进 buffering，错误不显示 LIVE。

### 5.2 实际返工记录（发现 → 规范 → 修复 → 复测）

| # | 发现（证据） | 对应规范 | 修复 | 复测结果 |
|---|---|---|---|---|
| 0 | 预计算：暗色顶栏次文字 `#94A3B8` 在玻璃最坏白底上仅 **2.78:1**；浅色玻璃强调字 `#15803D` 最坏黑底 **3.65:1** | Apple `accessibility.md › Vision`, `color.md › Best practices`；`liquid-glass.md › Accessibility states` | 单独映射 `--glass-bar-text-2:#E2E8F0`；`--glass-dialog-accent:#166534`；深色 dialog 使用更实 `.88` | Apple 脚本 57 对全部通过；最弱玻璃对 4.71:1，顶栏 5.78/5.80:1 |
| 1 | 首轮真实渲染：直播卡因内嵌 PTZ 高 572px，闲置卡 451px，第二列底部出现约 **141px 空洞**，两列不齐 | Apple `layout.md › Visual hierarchy`（对齐/分组）、`liquid-glass.md` 控制与内容分层 | 彻底移除卡内 PTZ，改为“当前通道”的上下文实底 PTZ dock；卡片等高等宽 | 1440 桌面三卡均 451px，前两张 y=379 对齐；820 平板均 585px；390 手机均 367px |
| 2 | 移动端首次进入扫码页：二维码卡 y=596，刷新按钮底部 1042 > 844 视口，主要任务在首屏之外 | Apple `layout.md › Visual hierarchy`（重要内容靠前）、`loading.md` 立即显示 | 手机断点隐藏重复的长导语/步骤（二维码标题下保留操作说明），压缩 QR 内边距，锁定按钮回文档流 | 390×844：二维码卡 y=396、底部 822；刷新按钮 763–807 完整在首屏；页面仅底部说明需 44px 滚动 |
| 3 | axe：`#toasts` 用 `aria-label` 但无 role；摄像头标题 h1→h3 跳级 | Apple `accessibility.md`；语义结构 | `role="region"`；摄像头标题改 h2 | axe 最终 7 个状态 0 violations |
| 4 | 状态实测：加载失败/空列表面板同时带 `hidden` 类与 `hidden=false`，实际仍 `display:none` | Apple `feedback.md`（错误需可操作）、`writing.md`（空态下一步） | 统一只用 `HTMLElement.hidden`，移除冲突类 | 空态/读取失败面板真实可见，重试按钮 144×44，错误文案含原因+下一步 |
| 5 | 预审：toast 关闭按钮原 32×32，低于移动触控目标 | Apple `accessibility.md › Mobility`、`tokens.md` 44pt | 提到 44×44，保留视觉紧凑 | 所有测试视口可见 button/input 最小边均 ≥44px（tiny=[]） |
| 6 | 第二轮手机审查：375×667 时首屏大部分是标题/统计/快捷 chips，首路画面只露出顶部 | Apple `layout.md › Visual hierarchy/Adaptability`、`toolbars.md › Best practices` 避免拥挤 | 手机隐藏重复 kicker/描述与通道 chips（平板保留），压缩统计条、PTZ dock 只留名称+十字键，主标题降为 24px | 375×667：首卡 y=391，16:9 画面 y=460–652 **完整落入 667 首屏**；390×844 画面 460–660，同样完整；无横向溢出 |

### 5.3 最终验收矩阵

| 项目 | 方式 | 结果 |
|---|---|---|
| 真实浏览器渲染 | Chromium headless（Playwright 1.65）1440×1000 / 820×1100 / 390×844 / 375×667 | 全部实际截图；页面/模态/菜单均真实布局 |
| 浅色 / 深色 | `colorScheme` 分别运行；计算样式确认 body `rgb(241,245,249)` vs `rgb(15,23,42)` | 两套完整；无应用内主题开关，跟随系统 |
| 玻璃透底 | 滚动 430px，使直播 VIDEO 位于顶栏下方（elementsFromPoint 确认）；截图逐像素统计顶栏内带 | 非不透明：浅色顶栏采样 RGB 随视频变化、亮度 std 14.5；深色 std 16.8；理论最坏对全部 ≥4.71:1 |
| 正常流程 | 两路 HLS 同时播放，video readyState 4 / 1280×720 / currentTime 递增；PTZ 键盘+指针各触发 2 次；回放列表 3 段并播放成功；Esc 关闭 | 桌面、平板、手机浅深色通过，无 console error |
| 状态覆盖 | 延迟 API 骨架、空列表、读取 502、直播流 error、connecting、waiting→buffering→playing、二维码过期→刷新恢复、toast 关闭、退出确认 Tab/Esc/提交中 | 全部通过；状态不伪造 LIVE，buffering 时 viewing 归 0 |
| 键盘/读屏 | Tab/Shift+Tab、Enter/Space PTZ、Esc 关闭、ArrowDown 菜单、焦点归还、原生 dialog 焦点陷阱 | 通过；axe-core 4.10.2 WCAG 2 A/AA/2.1/2.2 + best-practice **0 violations**（7 个状态）；incomplete：skip-link 离屏、video caption、玻璃 alpha 由人工公式补测 |
| 偏好降级 | CDP 模拟 `prefers-reduced-transparency: reduce` + `prefers-contrast: more`；`reducedMotion: reduce` | 顶栏/弹窗/Toast/菜单 `backdrop-filter:none`、实底、强边；reduced motion 自动起播被跳过、动画 0.01ms |
| 对比度 | Apple `contrast.mjs` 导出函数，实底 + 玻璃最坏透底 57 对 | 0 失败；范围 4.58–17.85:1（实底最弱 4.58，玻璃最弱 4.71） |
| 后端回归 | `make check && make test`，真实 `queryLgToken` 探针 | Python/JS 语法通过；9 项测试通过（网络探针默认 skip，单独开启通过）；后端未修改 |
| 视觉局限 | 当前模型没有图像输入能力，无法对 PNG 做人工目视审美复核 | **已真实渲染并截图、做了 DOM/计算样式/像素统计实测；审美层面的“好看”属于代码与度量审查，不宣称目视验收。** 截图随仓库供人工复核 |

测试截图（均为本地合成测试流与演示数据，不含真实账号）：[dashboard light](screenshots/dashboard.png)、[dashboard dark](screenshots/dashboard-dark.png)、[playback](screenshots/cloud-playback.png)、[mobile](screenshots/mobile.png)。
