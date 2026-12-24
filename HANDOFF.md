# 代理分配 · 桌面 App 版交接

## LANE 第三阶段 · 网络诊断、共享与配置迁移（2026-12-20）

沿用桌面 `feat/frontend-react` 和第二阶段源码包。四个 Codex 分工均已完成。保留六页结构、现有组件和配色，六份 CSS 与第二阶段逐字节一致。设置页和网络测试页在窄窗口复用现有换行样式。当前行为以本节和 README 顶部为准。日常应用与旧归档均保留。

### 修复 17–20

- **17、18**　自定义测试站点最多 6 个，可按本次或本机保存。含查询或片段的站点限本次。自动探测默认开启，可在网络测试页切到仅手动，已发出的请求不能撤回。面板的解析、代理、TLS、HTTP 结果独立展示，403、405 说明对方有响应。仍拒绝非公网和 Fake-IP 目标。面板探测无法证明业务可用性或某个 App 的出口。演示配置随临时目录清除。
- **19**　普通与服务内核都只监听回环，控制走 Unix Socket。已配对桌面在「端口设置」预览网络和范围，60 秒内凭单次令牌确认后，由普通权限进程临时转发 TCP。只允许主接口 IPv4 私网单机或 /24 到 /32。默认关闭，无密码认证和 UDP。换网、重载或退出关闭。检测有延迟，相同网络标识无法区分，只应在可信网络使用。出站的局域网直连与此开关相互独立。
- **服务升级**　协议升至 4。若使用旧版 TUN 服务，请在设置页更新并按系统提示授权。协议 3 的系统代理接管记录仍能用于恢复。普通启动与日常应用共用数据目录，请先退出旧版并备份。保存应用例外后规则文件升至版本 2，回退前先用新版移除例外或恢复旧配置。
- **20**　4.0.0（14），macOS 13+ arm64，运行时依赖 Python 3.9+。构建核对版本、锁文件、架构和内核摘要。开发包临时签名，无在线更新。正式发布须先核实并写入 `LANEUpdateTeamID`，按 README 分开执行预构建、Developer ID 签名、公证、装订与归档校验。沿用原包的固定内核，构建记录标明 `vcs.modified=true`，摘要只能确认与该副本一致。

### 现有入口的扩展

- **订阅和分流**　「查看影响」列出当前依赖。手动刷新单项或全部前按选路、预设、来源和配置核对，涉及依赖时须确认。下载前无法知道具体增删。每个已启用订阅提供一个以来源 ID 命名的限定备用组，仅引用该来源和拒绝兜底。原来源失效后，旧预设只列同类型候选，即便只有一个也要重选并保存。固定节点、全局故障转移与限定备用范围不同。
- **规则**　应用分流、分流规则和订阅三处共用编辑器。指定应用的例外仅允许精确路径和可独占的 Helper 等路径，按域名、后缀或关键字直连或拒绝。按作用范围移动、启停、编辑或删除，支持单步撤销。确认前核对版本。候选解释只按已保存规则推断，真实命中仍需连接证据。
- **活动连接**　「断开筛选结果」预览前 20 条，确认处理该快照全部命中项，每批 24 条。按来源、ID 和原始开始时间核对，跳过重复或缺失身份。控制器最终只能按 ID 删除，复核和删除之间仍有很短的并发窗口。
- **备份**　「订阅 → 导入节点」保留本机策略。「导入配置」和「设置 → 导入备份」共用 LANE JSON 预览。支持完整备份 v1/v2，不执行脚本或任意 Mihomo YAML。`routing_backup.py` 负责解析、冲突判断和计划，服务端锁内核对，90 秒内凭一次性令牌确认。保留本机同名项，跳过关联冲突。全新机器仅在未保存过应用配置、同组且路径验证通过时补全默认应用占位。写入异常尝试回滚，无法覆盖进程中断。
- **迁移边界**　新版备份含规则、应用、情景、手动服务器、四项偏好、测试站点首页与订阅名称和 ID。路径、域名、用户名和服务器地址为明文。不会迁移密码、订阅链接、控制密钥、实际选路、监听端口、共享或接管状态。需重新添加来源、填写密码并核对预设。新增恢复站点后自动探测关闭。

### 隔离验收与复现

- 临时副本运行 `python3 -B -m unittest discover -v`，250 项通过，含本阶段 47 项。Swift 纯值测试 `ProxyLeaseTests` 59 项、`AppUpdaterTests` 51 项断言通过。TypeScript、Vite、Swift 编译、Python 3.9 语法、脚本语法、plist、差异空白检查通过。
- 回环模拟的 Chromium 六页交互覆盖应用域名例外、预设来源、跨页导入、预览取消与确认、恢复后自动开关。100、1,000、5,000 条模拟连接均首批显示 100 条。打开筛选确认框后修改搜索词仍只提交原连接。订阅、设置和网络测试页关键区域在 420、600、820、1,100 像素下检查无横向溢出。
- 在独立目录按 README 使用 `--dev --offline` 构建，不覆盖原包。解压后用 `codesign --verify --strict --deep` 和资源逐文件比对。原生模拟验收时用 `SMOKE_DIR=$(mktemp -d "${TMPDIR%/}/proxy-panel-smoke.XXXXXX")` 创建临时目录，运行解压应用内的 `Contents/MacOS/ProxyPanel --smoke-directory "$SMOKE_DIR"`，核对目录内 `result.json` 和 `window.png`。普通启动会使用真实配置。
- 交付为 `dist/LANE-phase3-*` 下的开发包、源码包、模拟截图与 SHA256 清单。源码不带内核、依赖目录和用户数据。未启动真实内核或日常程序，未读真实凭据、改系统网络、安装服务或发布。实际授权、原生文件选择器交互、订阅更新、真实子规则、DNS、UDP、故障转移和局域网接入仍需单独联调。

## LANE 第二阶段 · 应用分流与来源核对（2026-12-19）

沿用桌面 `feat/frontend-react` 六页工作目录，基线为 `dist/LANE-phase1-source.zip`。本轮处理路线图 05–10、13–16。三位 Codex 并行处理切换与预设、规则与 Helper、运行模式，主控整合观测、订阅身份、前端和验收。六份 CSS 与第一阶段逐字节一致。未改旧工作树、日常 App 和原版归档。测试授权仅覆盖隔离模拟。

### 行为和升级

- **05、15、16**　应用行的「查看新连接」展示主进程、Helper 和附加路径的最新记录，辅以最近 8 条样本。每应用最多保留 64 个进程键，同一进程键只保留最新一条单独记录。无样本保持待验证。列表和菜单栏共用 `routeVerdict`，区分单条结果和混合样本。菜单栏显示快照时间，详情显示连接时间。活跃字节会随连接消失而下降。网络测试只代表面板请求。
- **共享观测**　按适配器共享最长 1.25 秒的展示快照。应用、撤回和打开证据触发最长 65 秒的短时观察，间隔约 1 秒。流量轮询也摄取样本，迟到的旧观察帧会被拒绝。写操作和断开前复核使用新快照。列表按 100 条展开，搜索和「断开全部」覆盖整份快照。失联更换来源标识，清空旧证据、撤回与预览，保留进程控制和恢复入口。
- **06、13**　预设按服务端预览冻结方案、来源、差异、断开选项和候选连接。确认只提交令牌和确认标志，90 秒过期。订阅刷新前后作废旧预览与清理记录。切换与撤回先抓取身份，再逐应用记录观测起点。按来源、操作、应用、连接 ID、原始开始时间等核对仍存在的连接。联动最多 64 条，手动每次最多 20 条。最终删除仅支持按 ID，复核与删除间仍有极短的外部并发窗口。
- **07、08、10**　共享规则目标排除应用专用组。旧规则经确认改到默认 `PROXY`，原有顺序和启停保留。局域网直连先于独立路径规则生成，覆盖括号路径、旧进程名、IPv4 和 IPv6。新增应用遇到无法写入的 Helper 时提示，已有条目继续沿用可用路径。手动服务器在内置模式隐藏本机转发专用选项并保留原值。
- **09**　内置订阅按来源 ID 给节点加 `〔sub:…〕` 后缀，展示名优先标注订阅名。旧版裸名称无法恢复时保留原意愿并阻断，需要重新选择固定出口。旧预设先明确选择并保存来源，再预览和确认。外部同名节点依赖位置对齐的 `providerChains` 补证，候选来源或历史缓存不足以确认。来源不明时不计入任何一家订阅的用量统计。
- **14**　普通启动区分运行、已停止、启动失败、失联，外部、本机转发和显式演示单独标识。仅 `--demo` 和 `--smoke-directory` 使用一次性目录与内存凭据。显式演示拒绝接入真实控制器、启动本机转发和修改系统代理、服务、更新及登录项，主题与置顶不写日常偏好。
- 静态对照随包内核构建标注的上游提交，包括[来源链](https://github.com/MetaCubeX/mihomo/blob/ae374f615d9dad45b87284385aaf361283d7479d/adapter/outbound/base.go#L235-L237)、[节点后缀](https://github.com/MetaCubeX/mihomo/blob/ae374f615d9dad45b87284385aaf361283d7479d/adapter/provider/override.go#L20-L21)和[进程匹配](https://github.com/MetaCubeX/mihomo/blob/ae374f615d9dad45b87284385aaf361283d7479d/rules/common/process.go#L59-L64)。随包二进制标注 `vcs.modified=true`，沿用第一阶段内核且校验值相同。实际正则、来源链和订阅后缀行为待真实内核验证。

### 隔离验收

- 在临时目录、假数据和回环模拟服务下运行 `python3 -B -m unittest discover -v`，203 项通过，其中第二阶段新增 47 项。Swift `ProxyLeaseTests` 57 项纯值断言通过。Python 3.9 语法检查、TypeScript、Vite、脚本语法、plist、桌面与服务 Swift 编译及 `git diff --check` 通过。
- Chromium 覆盖六页、模拟刷新提示、切换与撤回、预设令牌、同名预设保存不提交、主进程与 Helper 结果相反、同名来源补证前后计数、启动失败禁用更新。独立校验 `test_browser.py --measure-list` 覆盖分页展开、搜索第 5,000 条和全量确认，未执行断开全部。
- `benchmark_phase2.py` 用 60 秒虚拟时钟模拟三条轮询路径。前台按 4、1.6、5 秒请求，隐藏且无观察时不排轮询，观察时每秒送一帧。每档 40 条长 400 毫秒的短连接，固定相位下前台捕获 10 条，短时观察捕获 20 条，隐藏无观察为 0。观测增加传输量，极短连接仍可能漏采。下表流量为模拟控制器未压缩 JSON 体积，耗时为本机一次 Chromium 测量和五次 Python 状态处理的中位数，无法外推为 WKWebView 性能或实际功耗。

| 模拟活动连接 | 前台读取和体积 | 观察帧和体积 | 前台 Python 状态处理 | Chromium 首屏主线程，分批前 → 分批后 |
| --- | --- | --- | --- | --- |
| 100 | 37 次，1.18 MiB | 60 帧，1.91 MiB | 0.46 ms | 27.4 → 27.3 ms |
| 1,000 | 37 次，11.79 MiB | 60 帧，19.11 MiB | 4.33 ms | 70.0 → 22.3 ms |
| 5,000 | 37 次，59.07 MiB | 60 帧，95.79 MiB | 20.75 ms | 298.9 → 25.3 ms |

- 临时副本构建时跳过 Launch Services 注册。应用版本仍为 3.1.1（13），arm64 本机临时签名，未公证。ZIP 解压后 `codesign --verify --strict --deep` 通过，9 个 Python 模块、HTML 和两份图标与源码一致。解压包以 `--smoke-directory` 启动，AppKit / WKWebView 显示模拟演示、两条应用和四张首页卡片，本地 POST 通过，应用与后端均已退出。
- 交付为 `dist/LANE-phase2-macOS-arm64.zip`、`LANE-phase2-source.zip`、`LANE-phase2-preview.png`、`LANE-phase2-evidence.png` 及 `LANE-phase2-SHA256SUMS.txt`。源码不含依赖目录、凭据和内核二进制。普通启动与日常版本共用数据目录，请先退出旧版。未运行真实内核、读取真实凭据、安装服务、改动系统代理或 TUN，未提交、推送或发布。

## LANE 第一阶段 · 断网与配置恢复（2026-12-19）

- 基线为桌面 `代理分配/proxy-panel` 的 `feat/frontend-react` 分支，起点 `c204af4` 加本地六页 React 源码与其他未提交改动。保留原本的导航、卡片、布局和样式。旧的「功能开发」工作树没有同步覆盖。没有提交、发布或替换日常应用。
- **退出与换网**　开启前准备一次性快照。原生写锁内核对网络服务 ID、完整原值和接管记录。普通路径与服务路径共用用户目录下的 `.proxy-leases-v3.plist`，系统服务另存独立凭据记录。关闭窗口继续留在菜单栏。正常退出和更新重启先尝试归还代理并回读，遇到冲突可以取消退出。菜单栏「网络恢复检查」可检查遗留记录并经确认恢复。旧版不完整记录、未确认写入和第三方改动保留供核对，不按同端口推断归属。
- **内核与 TUN**　服务协议升为 3，使用旧服务时需要在设置中更新。变更前校验配置，先写运行配置再停同一运行方式的旧进程。首页安装服务后走一次 TUN 切换。核对端口、控制通道和 TUN，失败回退原运行方式和选路。快照失联时可在设置中独立检查，进程状态未知时禁用重复启动。健康摘要不含订阅内容。监听检查限本机 TCP 连通及控制器配置匹配，不能证明外网出口。
- **选路**　内置选择器将 REJECT 放在首位，恢复时按应用 ID、默认组与 GLOBAL 分别回读。明确指定的 DIRECT 保留。仅订阅场景为智能组追加末位阻断来源，兼容缺少空组回退选项的内核。目标名称消失时保留原意愿，显示阻断或偏差。多订阅同名时标记来源未确认，尚未实现跨订阅按唯一身份锁定节点。外部内核和未经过面板的流量不受这套配置保护。停用、删除或改名涉及已选线路或预设时二次确认，90 秒内重核影响。
- **配置**　手动服务器和备份合并按步骤回滚，更新或清空密码会更换服务器 ID，最后清理旧凭据。若回滚未确认且仍可能引用新凭据，保留并提示核对。凭据校验受存储后端缓存限制。订阅、规则、设置和手动服务器已有文件损坏会阻止启动或覆盖，先保留原文件，再修复提示的文件或从可信副本恢复。运行中选路保存失败有常驻提示和「重试保存」。异常回滚不保证断电或强制终止时跨文件原子性。
- **隔离验收**　用户本轮授权仅限隔离模拟。临时目录中运行 `python3 -B -m unittest -v test_panel test_phase1_storage test_phase1_runtime`，156 项通过。`macOS/tests/ProxyLeaseTests.swift` 使用纯值和临时文件，57 项断言通过。TypeScript、Vite 生产构建、六页 Chromium 交互、两份 Swift 目标编译、ZIP 解压后 `codesign --verify --strict --deep`、打包资源比对和 AppKit / WKWebView 的 `--smoke-directory` 模拟启动通过。未启动真实 Mihomo，未读取真实凭据、安装系统服务、修改系统代理或 TUN。真实管理员授权、网络切换、退出后动态回读及外网选路还需另行授权验证。
- **交付**　`dist/LANE-phase1-macOS-arm64.zip` 是独立本机临时签名包，沿用 3.1.1（13）版本信息。应用内核沿用上次本地包，静态构建信息标注 `ae374f615d9dad45b87284385aaf361283d7479d` 且 `vcs.modified=true`。完整包及内核校验值见 `dist/LANE-phase1-SHA256SUMS.txt`。修复前后源码归档仅含项目文件，重建时依赖前端依赖包和匹配架构的 Mihomo。先前的 `dist/代理分配.app` 未替换。

## LANE 功能修复与模拟回归（2026-12-16）

- 用户恢复测试授权。本轮仅用临时目录、模拟控制器与本机回环服务，未接真实内核，未更改系统代理、TUN 或用户订阅，未重启日常实例，未发布或推送。
- 修复首页、应用分流、预设和节点分配的旧状态、重复提交与撤回反馈。提交后即使响应丢失也会重新读取。统一出口 IP 缓存，模式变化时忽略旧结果，探测失败清除过期数据。系统代理指向其他配置时提示核对，避免误关。
- 修复配置重载失败后的持久化回退、全局策略恢复、自定义规则与默认组的兼容性，以及旧版应用补全进程路径后原匹配丢失的问题。
- `python3 -B -m unittest -v test_panel` 共 105 项通过。其中一项按固定种子模拟 1,000 次提交尝试，包含 200 次故障回退、400 次撤回及 800 次并发读取。生产版 `test_browser.py` 连续两轮通过，覆盖六页、接口失败、旧响应延迟、提交后丢失响应及模拟原生回调。Swift 手动代理端点解析用 10 组输入复核。
- 已重建 `dist/代理分配.app`，另存本轮本地副本 `dist/LANE-functional-fix.zip`。构建产物和解压副本严格签名、资源比对及 AppKit / WKWebView 模拟启动通过。桌面同步可能重新附加 FinderInfo，严格复验可用 ZIP 解压到临时目录。真实出口、系统接管和 TUN 等待单独授权验证。

## LANE 第二版定稿实装与模拟验收（2026-12-16）

- 用户选定第二版 02，首页下排改为左侧应用分流、右侧网络与代理。React 源码在 `frontend/src`，由构建生成 `index.html`。首页支持默认与全局策略切换、单应用切换、节点测速和可展开的流量历史，流量按实际采样时间保存最近十分钟。
- 节点列表右栏合并详情与单应用确认分配。添加弹窗通过已发现的应用 ID 取本地图标，提取失败时用备用图。网络测试保留混合端口 IP、离线地图和网站测速，移除手查 IP 与应用观测区。混合端口结果不能证明某个应用的实际出口。
- 内置模式中，未保存系统条目时将配置已生成的 MATCH 组映射为临时系统行，不改写跟踪清单。沿用原绑定校验、预览、应用与撤销。为图标和默认组新增回归测试，并同步更新 `test_browser.py` 和原生 `--smoke-directory` 的页面选择器。
- 本轮按用户授权完成类型检查、生产构建、34 项定向 Python 测试、Chromium 本地模拟回归和独立临时目录下的 AppKit / WKWebView 启动检查。未接真实内核或改系统网络。相同示例数据下，Chromium 的 2200×1500 首页与调整下排后的参考图仅在三个原生窗口按钮处有差异。
- `dist/代理分配.app` 已更新。桌面同步可能自动附加 FinderInfo，影响原地严格签名检查。已另将不含扩展属性的 ZIP 和截图放在桌面 `LANE-实装验收`，解压到临时目录后严格签名校验、资源比对和模拟启动均通过。未覆盖历史发布 ZIP，未发布或推送。

## macOS App 3.1.1（全站四页极简视觉升级与一屏化精修，2026-12-09）

- **首页（方案 A · 经典双行等高版，`index.html`）**：
  - 统一四张卡片纯文字标题，移除页头「验证出口」、网络设置 TUN 徽标、代理模式「最近观测」与实时流量图例。
  - 右上「代理模式」下方改为 50px 等高「当前分流」摘要条（全局模式下无缝切换为「全局出口」选择器），与左侧「系统代理 / 虚拟网卡模式 (TUN)」双行严丝合缝对齐。
  - 精简应用分流卡片：移除冗余「桌面应用」字样与重复状态文本，正常一致态改为极简绿点（异常/待绑定保留醒目标签），单行展示出口与延迟胶囊，底部「+ 添加应用分流」独立吸底。
- **应用分流 / 代理连接 / 设置全页精简（`index.html`、`test_browser.py`）**：
  - **应用分流**：状态筛选收口为「全部 / 异常」两段 + 搜索框，移除底部「分流方案」重交互入口（保留菜单栏快捷情景桥接），页脚精简为观测时间戳与轻提示。
  - **代理连接**：节点筛选栏精简为「全部地区 + 延迟优先 + 搜索框」（仅多来源时自动展示来源下拉），固定美观三列网格卡片（每页 9 张），移除「仅可用 / 支持 UDP / 卡片列表切换」及分流规则页冗余「返回活跃连接」按钮。
  - **设置**：移除双引擎切换与本机转发工作台，专注内置代理内核；「通用」去掉三行副标题与括号说明，「维护与更新」去掉重复的上游服务器入口并合并「运行日志与缓存」为单行，整页刚好一屏装下，浅/深双主题全同步。
- **验证与发布（v3.1.1 Build 13）**：
  - 静态检查（`node --check`、247 静态 ID / 219 `$()` 引用零缺失零重复、`py_compile`、`xcrun swiftc -typecheck`、`plutil -lint`、`bash -n`）全部通过。
  - `bash build-macos.sh --release` 重建并深度验签 `dist/代理分配.app`、`dist/LANE-macOS.zip` 与 `dist/SHA256SUMS.txt`，推送至 `xiaoyoumi9924/LANE` 并发布 `v3.1.1` Release（旧版 v3.1.0 可直接通过设置页「检查更新」一键直更）。

## macOS App 3.1.0（界面简洁化精修、默认关窗收起菜单栏与 GitHub Releases 直更器，2026-12-09）

- **5 处界面精简与微调（`index.html`、`test_browser.py`）**：
  - 移除设置页「关闭窗口后保留菜单栏」开关及对应 JS 绑定；移除首页「实时流量」底栏右侧「复制终端命令 / 运行设置」并改为左右均衡展示端口与总流量。
  - 移除首页「网络设置」中「系统代理」与「虚拟网卡模式 (TUN)」旁的信息图标 `(i)` 及两行说明小字，微调单行高度与垂直居中留白，与右侧「代理模式」保持对称协调。
  - 移除设置页「高级内核参数」折叠栏及表单绑定（后端仍保持默认混合端口 `17890`、Mixed TUN、Fake-IP 与国内直连）；同步更新 `test_browser.py` 断言。
  - 将设置页「关于 LANE」升级为「检查更新」行：展示当前版本胶囊、动态检查状态与纤细进度条，发现新版本后切换主色「立即更新」按钮，弹窗展示版本号、包大小与更新日志，确认后下载、校验并自动替换重启。
- **macOS 原生关窗驻留与自动更新器（`macOS/ProxyPanel.swift`、`macOS/AppUpdater.swift`、`macOS/Info.plist`、`build-macos.sh`）**：
  - 默认固化 `applicationShouldTerminateAfterLastWindowClosed` 返回 `false`（关闭主窗口收起到顶部菜单栏，点 Dock 或菜单栏重新唤起，`Cmd+Q` 或「退出代理分配」退出），同步从状态栏菜单移除对应开关；`showMainWindow()` 支持自动还原最小化窗口；`--smoke-directory` 收尾改为 `NSApp.terminate(nil)` 避免挂起。
  - 新增零依赖 `macOS/AppUpdater.swift` 并通过 `WKScriptMessageHandlerWithReply` 通道 `updater` 接入：请求 GitHub Releases API（`Info.plist` 新增 `LANEUpdateRepository = xiaoyoumi9924/LANE`），语义化比对版本、限制 HTTPS GitHub 域名（含重定向校验）、流式下载并回传进度、支持 `SHA256SUMS.txt` 校验、`ditto` 解压、核验 `CFBundleIdentifier` 与 `codesign --verify --strict --deep`，通过独立 `/bin/sh` 原子备份替换与失败回滚脚本完成重启更新。
  - `build-macos.sh` 加入 `macOS/AppUpdater.swift` 编译并新增 `--release` 选项同步打包 `dist/LANE-macOS.zip` 与 `dist/SHA256SUMS.txt`（避免 GitHub Releases 将中文文件名重命名为 `default.zip`）；新增 `.gitignore` 严格排除本地运行态、凭据与构建产物。
- **验证状态（静态检查、打包签验与首发仓库建仓通过）**：
  - `xcrun swiftc -typecheck`（含 `ProxyPanel.swift`、`SystemProxy.swift`、`ServiceManager.swift`、`AppUpdater.swift` 及 `ProxyPanelService.swift`）、`plutil -lint macOS/Info.plist`、`bash -n build-macos.sh`、`node --check`（内嵌 JS）、HTML ID 与 `$()` 引用完整性校验、`py_compile` 全部通过。
  - `bash build-macos.sh --release` 成功构建并严格验签 `dist/代理分配.app`、打包 `dist/LANE-macOS.zip` 并生成 `dist/SHA256SUMS.txt`；已创建公开仓库 `https://github.com/xiaoyoumi9924/LANE` 并发布 `v3.1.0` Release。

## macOS App 3.1.0（前端架构整理、双引擎自适应与回归验收，2026-12-09）

- **前端信息架构与操作提效（`index.html`、`server.py`、`macOS/ProxyPanel.swift`）**：
  - 移除设置页「外部 Mihomo」入口，保留 **内置内核** 与 **本机转发** 双引擎模式，顶部两栏 Tab 增加运行态绿点标识；将低频内核参数（混合端口、TUN 协议栈、DNS 模式、国内直连、局域网共享）收进可折叠的「高级内核参数」，日志弹窗升级为 760px 宽弹窗。
  - **首页双引擎自适应与空闲态**：移除首页页头重复状态徽标（左下侧栏状态胶囊改为可点击直达设置）；引擎未运行时展示一键启动引导条（「启动内置内核 / 启动本机转发」）；运行「本机转发」时首页上半屏自动切换为「本机转发服务 + 应用转发端口」工作台；补全应用卡片不足 4 项时的宽幅「+ 添加应用分流」入口并整理流量卡片单行页脚。
  - **清理历史遗留与统一规则管理**：下线隐藏第 5 页 `#desktop`、过期 `#setupGuide` 与 Clash Verge YAML/JS 草案流；未归属活动进程收口至「应用分流」上下文提示条 + 宽弹窗；「代理连接 → 分流规则」在内置内核模式下页内支持自定义规则 CRUD + 规则顺序查看，在本机转发模式下页内编辑不代理白名单。
  - **Operate 效率升级与暗色修复**：单应用切换节点、首页切换代理模式/全局出口及单节点测速改为即时生效并弹出右下角可操作轻提示条（支持一键撤回 / 断开旧连接）；简化「添加应用分流」为「本机应用 / 手动路径」双段选择；拆分节点页「仅可用 / 支持 UDP」独立筛选胶囊并细分「异常 / 待验证 / 已一致」分流状态；同步 `@media (prefers-color-scheme: dark)` 与 `:root[data-theme="dark"]` 全量语义变量并修复 `#addRouteDialog` 深色阴影。
- **回归验证与打包交付**：
  - 同步更新 `test_browser.py` 选择器并通过 `py_compile`、`node --check`、298 HTML ID / 44 API 路由对齐与 `impeccable detect` 静态检查。
  - 单元测试：`python3 -B -m unittest -v test_panel` **81 / 81** 全部通过（`OK`，耗时 `23.270s`）。
  - 隔离桌面 App 冒烟：`dist/代理分配.app` `--smoke-directory` 通过（`mode: 引擎未运行`、`rows: 2`、`windowVisible: true`、`localPost: true`，退出后进程完全回收），更新 `dist/模拟工作台.png` 并重打签名版 `dist/代理分配.zip`（12MB）。

## macOS App 3.1.0（Clash 级完整日常体验升级，2026-12-08）

- **智能策略组、订阅兼容与国内外分流（`mihomo_config.py`、`adapter.py`、`storage.py`）**：
  - 自动生成 `⚡ 自动选择`（`url-test`，50ms 容差自动选最快节点）与 `🛡 故障转移`（`fallback`）策略组，注入所有应用专用组与 `PP-System` 默认组。
  - `proxy-providers` 默认附加 `header: { User-Agent: ["clash.meta"] }` 提升机场订阅兼容性；`RealAdapter.proxy_providers()` 解析并返回 `subscriptionInfo`（已用流量 / 总量 / 到期时间），前端来源列表直观展示。
  - 内置「国内常见域名与局域网直连」规则块（`chinaDirect`，默认开启，排在应用精确规则与自定义规则之后、`MATCH` 之前）；新增 `.custom-rules.json` 持久化自定义分流规则（支持 `DOMAIN`/`DOMAIN-SUFFIX`/`DOMAIN-KEYWORD`/`IP-CIDR`/`IP-CIDR6`/`PROCESS-NAME`，严格校验防逗号/换行注入）。
- **内核参数可编辑与实时日志（`mihomo_runtime.py`、`server.py`、`macOS/ProxyPanelService.swift`）**：
  - 新增 `POST /api/embedded-settings`（热重载混合端口、TUN 协议栈 `mixed`/`system`/`gvisor`、DNS 模式 `fake-ip`/`redir-host`、局域网共享 `allowLan`、国内直连 `chinaDirect`）、`GET/POST /api/custom-rules` 与 `GET /api/kernel-logs`。
  - `UserMihomoRunner` 与 root 守护服务 `ProxyPanelService` 均扩充线程安全 250 行环形日志缓冲并支持 `"action": "logs"`；`ProxyPanelService` 保持强制锁死 `external-controller: ""` 与 Unix Socket 控制通道的同时，允许已认证用户按需开启代理端口 `allow-lan`。
- **macOS 原生菜单栏 Clash 化与开机自启（`macOS/ProxyPanel.swift`、`index.html`）**：
  - 顶部状态栏菜单升级展示内置内核运行态（服务/用户模式）、混合端口与 TUN 状态，新增 **代理模式** 子菜单（规则/全局/直连一键切换）、**复制终端代理命令** 与 **开机自启（登录时启动）**（用户级 `~/Library/LaunchAgents/local.proxypanel.login.plist`，无需 root 授权且在 `--smoke-directory` 隔离禁用）。
  - 首页流量卡补充「复制终端命令」快捷按钮；设置页新增内核参数表单、自定义分流规则管理弹窗、内核运行日志查看弹窗与开机自启开关。
- **全量回归与构建验收（v3.1.0 Build 12）**：
  - 静态检查（`py_compile`、`node --check`、315 HTML ID + 47 API 路由对齐、Swift 双目标 `-typecheck`、`plutil -lint`、`bash -n`）全部通过。
  - 单元测试：`python3 -B -m unittest -v test_panel` **81 / 81** 全部通过（`OK`，耗时 `23.306s`）。
  - 实机内置 Mihomo 验证：验证 `⚡ 自动选择` / `🛡 故障转移` 智能组、自定义规则 `openai.com → ⚡ 自动选择`、`cn → DIRECT`、内核参数热重载与实时日志全部生效。
  - 重建 `dist/代理分配.app` 与 `dist/代理分配.zip` 并解压通过 `codesign --verify --strict --deep`，隔离 `--smoke-directory` 冒烟通过（`windowVisible: true`、`rows: 2`）。

## macOS App 3.0.0（方案 B：内置 Mihomo 内核 + 原生 root 守护服务免密 TUN，2026-12-08）

- **内置内核与零手写配置合成（`mihomo_config.py`、`mihomo_runtime.py`、`storage.py`）**：
  - 新增 `mihomo_config.py`：纯标准库动态生成完整 Mihomo 运行配置（`mixed-port: 17890`、`bind-address: 127.0.0.1`、`allow-lan: false`、`external-controller-unix`、DNS FakeIP、可选 TUN、`proxy-providers` 机场订阅、手动 `proxies`、按跟踪应用自动生成独立 `Selector` 策略组与精确 `PROCESS-PATH` / 括号安全 `SUB-RULE` / `MATCH` 兜底规则），零第三方 YAML 依赖。
  - 新增 `mihomo_runtime.py`：封装 `UserMihomoRunner`（普通用户子进程 + 日志排空环形缓冲 + `<104` 字节 Unix Socket 路径回退 + `PUT /configs?force=true` 热重载）、`ServiceMihomoRunner`（`/var/run/proxypanel-service.sock` 行分隔 JSON IPC + `.service-token` 鉴权）与统一调度器 `EmbeddedMihomoManager`。
  - 扩展 `storage.py`：`write_json_atomic(..., private=True)` 原子 `0o600` 写入、本地订阅持久化（`.subscriptions.json`，`0o600`，自动排除在 JSON 完整备份之外）与面板设置存储（向后兼容 `load_last_endpoint` / `save_last_endpoint`）。
- **后端路由与自动热重载（`server.py`）**：
  - 正常启动自动尝试拉起内置 Mihomo（优先已运行服务模式，否则无密码用户模式）；新增 `--demo` 参数供隔离冒烟与演示保留模拟模式。
  - 新增 `GET /api/embedded-status`、`GET/POST /api/subscriptions`（增/改/启停/删）、`POST /api/embedded-connect`、`POST /api/embedded-stop`；在添加/修改应用、订阅、手动服务器或导入备份时自动热重载内置内核并尽量保留现有节点选择；`route_app_options()` 在内置模式下直接返回自动策略组与全部可选节点；`_api_tun` 在内置用户模式下自动校验并提示 `SERVICE_REQUIRED` 或无缝升级至运行中的服务模式。
- **macOS 原生提权守护服务与安装器（`macOS/ProxyPanelService.swift`、`macOS/ServiceManager.swift`、`macOS/ProxyPanel.swift`）**：
  - 新增独立 Swift root 守护进程 `ProxyPanelService`：监听 `/var/run/proxypanel-service.sock`，通过 `getpeereid` 校验调用方 UID 与常量时间 32 字节 Bearer Token 比对防本机提权；仅启动 root 拥有且非符号链接的 `/Library/Application Support/ProxyPanelService/mihomo`；强制覆写安全配置项并将 Mihomo 控制 Unix Socket `chown` 为 `allowedUid:allowedGid` `0600`；优雅处理 `SIGTERM`/`SIGINT`。
  - 新增 `ServiceManager.swift` 并挂载 WKWebView `service` 异步回复桥（严格校验 `isMainFrame`、`panelURL` 与 `isKeyWindow`），通过一次管理员授权安装或彻底卸载 `/Library/LaunchDaemons/local.proxypanel.service.plist` 与辅助目录。
- **前端三模式与零配置体验（`index.html`，保留 LANE 2.6.4 浅/深双主题视觉）**：
  - 设置页升级为三段模式切换：**内置内核** / **外部 Mihomo** / **本机转发**；新增内置内核状态卡（端口、运行方式、订阅数、启停内核）与系统守护服务管理区（状态、一键安装/更新、一键卸载）。
  - 首页「虚拟网卡模式 (TUN)」开关在内置模式下自动识别服务状态：未安装时弹窗引导一次授权安装并开启 TUN，已安装后点击即免密切换；「添加代理 / 管理订阅与来源」在内置模式下直接保存并热重载机场订阅与手动服务器，支持在线启停与删除。
- **构建打包与全量验证（`build-macos.sh`、`macOS/Info.plist`、`test_panel.py`、`test_browser.py`）**：
  - `macOS/Info.plist` 升级至 `3.0.0`（构建 `11`）；`build-macos.sh` 编译 `ProxyPanel`（含 `ServiceManager.swift`）与 `ProxyPanelService`（`-parse-as-library`），自动探测并打包匹配架构的 `Contents/Resources/mihomo`（实机 `arm64` 30MB），深度重签并通过 `codesign --verify --strict --deep`。
  - 静态检查（`py_compile`、`node --check`、301 HTML ID + 44 API 路由对齐、Swift 双目标 `-typecheck`、`plutil -lint`、`bash -n`）全部通过。
  - 单元测试：`python3 -B -m unittest -v test_panel` **80 / 80** 全部通过（`OK`，耗时 `22.294s`，含新增 `V300EmbeddedMihomoTests` 4 项）。
  - 实机内核自举验证：使用打包后的 `dist/代理分配.app/Contents/Resources/mihomo` 在隔离临时目录完成真实 Mihomo 用户模式启动、Unix Socket 控制通信、手动代理与 CLI 应用动态热重载与干净退出（`REAL MIHOMO LIVE TEST PASSED`）。
  - 隔离原生 App 冒烟与安装包验收：`--smoke-directory` 通过（`mode: 模拟模式`、`rows: 2`、`windowVisible: true`，退出后进程与端口干净回收），重打 `dist/代理分配.zip`（12MB）并解压通过 `codesign --verify --strict --deep`。未在后台自动安装 `LaunchDaemon` 或修改真实系统代理（留待用户在界面内按需确认）。

## macOS App 2.6.4（全栈缺陷排查与 1→2→3 阶段修复，2026-12-08）

- **阶段 1（P0 阻塞与核心稳定性修复）**：
  - `macOS/ProxyPanel.swift`：`selectSceneFromMenu` 与 `sendPreferences` 改为 `callAsyncJavaScript` 传参（修复点击状态栏「快速打开情景」对顶层 `String` 调用 `JSONSerialization` 触发 ObjC 异常闪退）；启动完成后保持子进程 `stdout`/`stderr` 持续排空（`stderr` 保留 4KB 环形缓冲），防止管道满导致 Python 后端永久阻塞；统一校验所有 `desktop` 桥消息来源 URL、修复 `openClashVerge` 失焦静默丢弃、后端崩溃时同步清空状态栏菜单、通用化下载失败提示，并补充 CommandLineTools Python 路径探测。
  - `adapter.py`：`RealAdapter` 废弃 `threading.local` + 无限增长 `_open_conns`，重构为有界共享空闲连接池（上限 16、空闲 30s 淘汰）+ `_active_conns` 追踪，彻底消除 `ThreadingHTTPServer` 每请求线程退出后的 Socket FD 持续泄漏；`close()` 对活跃连接仅 `shutdown(SHUT_RDWR)` 而不跨线程置空 `conn.sock`，并校验 `_closed` 与 macOS `AF_UNIX` 104 字节路径上限、规范化 HTTP 端点尾部 `/`。
  - `core.py`：`_start()` 规范化 Go `RFC3339Nano` 任意位数小数秒为 6 位微秒，修复 Python 3.9/3.10 下真实 Mihomo 连接被静默丢弃的问题；`Panel.state()` 引入单调快照序号防止并发慢快照覆写新状态并误清空采样证据，测速操作递增 `_mutation_epoch`。
- **阶段 2（前端样式、主题与交互精修，`index.html`）**：
  - 修正设置页雪碧图 `.terminal`（`-94.25px`）/ `.system`（`-123.25px`）错位坐标及节点卡片 `.node-flag` 高度（`29px` 消除底边露图）。
  - 将旧版全局 `button:hover` 降权为 `:where(button, select):hover` 并限定 `.side-nav button:not([aria-current=page]):hover`，修复侧栏选中项悬停变灰、首页关闭态开关悬停消失及危险/链接按钮悬停样式污染。
  - 补齐深色模式 `.route-tabs` 计数徽章与 `.proxy-tabs` / `#proxyActiveTab` 对比度（≥ 4.5:1）、统一全页侧栏太阳图标、修复深色弹窗按钮悬停变暗，并增加 `@media (prefers-color-scheme: dark)` 首帧回退防止非持久 WKWebView 闪白。
  - 修正 751px–1000px `.route-grid` 末列对齐、增大信息/眼睛图标热区、为首页与设置页开关标题绑定 `<label for>`、错误提示动态切换 `role="alert"`、移除添加代理弹窗关闭按钮 `autofocus` 使焦点落入首个输入框，并清理过时引导与提示文案。
  - 统一快捷键为 `Cmd+1..4`（不再劫持 `Cmd+0` 或跳入旧 `desktop` 页）且与原生 `Cmd+R` 共享页感知刷新 `refreshCurrentView()`；延后 WKWebView 备份导出 `URL.revokeObjectURL` 至 120s；为 `ask()` 加防重入关闭、为 `openClashVerge` 加 10s 超时兜底与粘贴反馈；为观察流加 `watchSeq` 并在切页/弹窗期间停止或避让轮询；修正模拟模式浏览器系统代理开关、系统代理弹窗 89s 到期、全局节点下拉延迟刷新、统一延迟警告阈值（200ms）、`leaveInspection` 清空 `#ruleSearch`、服务器测试期间支持取消关闭、完整备份封装后大小校验与首页待绑定磁贴内联跳转。
- **阶段 3（后端、转发器、凭据、规则生成与原生系统代理加固）**：
  - `adapter.py` / `core.py` / `storage.py` / `server.py`：修复 `legacy` 条目挂载 `extraPaths` 后绑定失效并补齐 `PROCESS-NAME` 跨组冲突校验；安全防护非 `dict` 的 `rule["extra"]`；缩短 `_provider_catalog` 错误退避并在 `test_delay` 404 时强制刷新一次；完善 `_udp_reason` 对策略组/`DIRECT`/大小写/`IN-NAME` 的支持与 `_preempting_rule` 链校验及精确规则行号；`storage.py` 严格校验导入路径格式与跨应用 `paths` 冲突、捕获损坏 JSON 并以 `0o600` 原子预建 SQLite；`server.py` 设 `daemon_threads = True`、收窄耗时网络路由的 `LocalPanel.lock` 避免阻塞读接口、修复 `/api/demo` 确认保护、WS 停流主动 `shutdown` 与 epoch 校验、直连服务器更新密码写盘失败回滚、`MockAdapter` 重建保留状态，以及统一补全 `Cross-Origin-Resource-Policy: same-origin`、`Sec-Fetch-Site` 校验、非 HTML 响应严紧 CSP 与稳健 `Cookie` 解析。
  - `direct_proxy.py` / `credentials.py` / `desktop_apps.py`：重构 `_relay` 为全双工双向非阻塞缓冲循环消除写死锁；跨线程中止连接仅 `shutdown` 并将 `close()` 唯一所有权留给处理线程；补齐握手总超时 `deadline`、IDN `idna` 编码、IPv6 `Host` 方括号、端口 `0` 校验、`Upgrade` 头保留、SOCKS5 严格 UTF-8 域名与认证版本校验、`socks5h://` 及更多 Chromium 浏览器识别；`credentials.py` 拆分为按 key 细粒度锁并放宽超时至 25s、循环清理重复钥匙串条目；`desktop_apps.py` 将 Helper 扫描改为 BFS、`sips` 改为 `-Z 64`、允许 `.app` 软链发现、防护 `SUB-RULE` 路径括号并规范 `listenersYaml` 缩进。
  - `macOS/SystemProxy.swift` / `macOS/Icon.swift` / `启动面板.command` / `test_panel.py`：显式请求 `system.preferences.network` 权限并区分取消授权、`SCPreferencesLock` 短重试、持久化原代理备份至 `UserDefaults`、默认绕过补齐 `*.local` 与 `169.254/16`；加固 `Icon.swift` 与 `启动面板.command`；同步更新 `test_panel.py` 拷贝清单与 `/api/demo` 确认断言。
- **额外捕获并修复的深层问题（通过运行单元测试暴露）**：
  - `adapter.py` / `direct_proxy.py`：`MockAdapter` / `RealAdapter` / `DirectAdapter` 初始化 `self.app_specs` 改为 `copy.deepcopy(...)`，修复此前浅引用导致跨会话/测试原地污染模块级常量 `DEFAULT_APPS` 的隐蔽缺陷。
  - `server.py`：`manage_direct_servers()` 在免 Mihomo 转发运行期间先调用 `self.adapter.current_selections()` 同步最新内存选路，修复重命名服务器时旧选路覆盖当前选路的缺陷。
  - `direct_proxy.py`：`close_connection()` 与 `remove_profile()` 在 `shutdown(SHUT_RDWR)` 中断连接前同步从 `self._active` 弹出条目并结算流量，既不跨线程 `close()` 套接字又保证断开后回读快照立即归零。
- **前端瘦身、E2E 升级与原生冒烟验收（2026-12-08）**：
  - 清理 `index.html` 中 13 个零引用旧版死 CSS 类；同步升级 `test_browser.py` 覆盖 LANE 2.6.4 首页开关/模式/全局出口、应用分流与添加弹窗、代理连接节点/视图切换/添加代理焦点/活动连接/规则顺序、深浅主题切换、完整配置备份导入导出及免 Mihomo 转发启停（本机未安装 Python `playwright`，已通过 `py_compile` 静态验证）。
  - 执行隔离原生 App 冒烟（`--smoke-directory`）：`dist/代理分配.app` 正常拉起并退出（`exit=0`，`mode: 模拟模式`、`rows: 2`、`dockPolicyRegular: true`、`localPost: true`、`windowVisible: true`），关窗后 Python 后端进程与回环端口均干净关闭；已将实机截图更新至 `dist/模拟工作台.png`。
  - 只读环境探测：本机 `discover()` 识别到 134 个应用（含 `Clash Verge`、`Antigravity`、`Google Chrome`、`Terminal`），当前系统代理启用 `PAC` / `自动发现`，常见 Mihomo 控制端口/Socket 当时未运行（未接触任何真实配置、凭据或密钥）。
- **模拟回归与桌面构建验收结果（已获用户确认执行）**：
  - 静态检查：`py_compile`、`plutil -lint`、`bash -n build-macos.sh`、`sh -n 启动面板.command`、`xcrun swiftc -typecheck`、内嵌 JS `node --check`、HTML ID 去重与引用核验、前后端 API 路由 1:1 对齐校验 **全部通过**。
  - 单元测试：`cd proxy-panel && python3 -B -m unittest -v test_panel` 全部 **76 项**通过（`OK`，耗时 `22.009s`，含新增 `V264AuditFixesTests` 9 项）。
  - 桌面构建与验签：`bash build-macos.sh` 重建 `dist/代理分配.app` 并同步重打 `dist/代理分配.zip`，独立临时目录解压后 `codesign --verify --strict` 通过，包内全部 10 项资源文件与源码逐字节一致。真实 Mihomo 与系统代理联调仍待另行确认。

## macOS App 2.6.4（首页网络开关，2026-12-08）

- 首页右侧的系统代理和 TUN 使用同款按钮外观。模拟模式只更新模拟数据，真实操作在确认后执行。
- macOS 系统代理由原生 SystemConfiguration 桥管理。开启前确认主网络服务及 Mihomo 本机 HTTP 或混合端口。关闭只处理确认时的主服务，对配置变化做复核，应用后读取实际代理状态。
- TUN 通过 Mihomo `PATCH /configs` 切换并回读。静态检查、桌面构建和 App／ZIP 严格验签通过。真实系统代理和已运行的 Mihomo 保持暂停联调。

## macOS App 2.6.3（补齐现有界面操作，2026-12-08）

- 保留现有页面、导航和双主题。首页全局模式提供出口选择，确认后复核当前模式和原出口并回读结果。系统代理和 TUN 齿轮可打开对应客户端设置，状态仍从原有接口读取。
- 订阅弹窗可通过原生桥将链接交给本机 Clash Verge Rev。来源列表显示节点和更新时间并可筛到对应节点。Mihomo 适配器合并内核策略与订阅节点，独立订阅节点通过来源级接口测速。同名多来源节点可查看，单节点测速须先在客户端区分节点名。
- 手动服务器测试复用本机转发的协议握手，支持 HTTP、HTTPS 和 SOCKS5。模拟模式只进行输入校验。添加应用弹窗可管理当前来源、切换到连接设置、保存待绑定条目，也能在新增手动服务器后刷新当前候选。活动连接增加 TCP／UDP 筛选，读取失败时清除旧速率。
- Python、内嵌 JavaScript 和 Swift 静态检查通过。重建 `dist/代理分配.app` 与 `dist/代理分配.zip`，解压后的应用通过严格签名校验，包内代码和资源与源码一致。功能测试继续暂停。订阅导入、真实 Mihomo、第三方代理和系统设置尚未联调。

## LANE 添加代理弹窗（2026-12-08）

- 采用用户最后发来的「手动服务器」和「添加订阅」两张定稿。点击「添加代理」打开双色主题弹窗，本机 Mihomo 默认显示「添加订阅」。订阅表单只需一条 HTTP(S) 链接，使用域名作为草案名称，WKWebView 的「粘贴」按钮走 macOS 原生粘贴操作。
- 手动表单共用现有服务器输入控件。本机 Mihomo 生成 SOCKS5 节点 YAML 草案，免 Mihomo 转发沿用 HTTP／HTTPS／SOCKS5 保存流程。服务器测试经确认后只检查单个 TCP 端口的连通性，模拟模式不发起网络探测。 [Mihomo SOCKS 配置](https://wiki.metacubex.one/config/proxies/socks/)
- 验证范围为离线画面对照、静态检查和本地构建验签。真实剪贴板、Mihomo 与外部代理均未参与验证。

## macOS App 2.6.2（后端可靠性加固、原生壳优化与前端小修，2026-12-08）

- **免 Mihomo 转发器与凭据存储（`direct_proxy.py`、`credentials.py`）**：
  - 修复 `_handle_socks5()` / `_handle_http()` 拨号成功后在后续 `sendall` 失败时未关闭 `upstream` 的套接字泄漏；在 `_handle_http()` 校验 HTTP 方法/版本/请求目标防请求行注入并安全捕获异常 URL 端口返回 `400`。
  - 强化 `clean_server()`、`_validate_target()` 与 `_parse_host_port()` 对非法冒号主机名和畸形端口的校验；`matches_bypass()` 支持剥离域名末尾点（如 `localhost.`）并解包 IPv4-mapped IPv6（`::ffff:127.0.0.1`）。
  - `DirectAdapter` 增加启动失败回滚关闭、`_closed` 态防护阻止关闭后延迟注册连接、`close()` 先 `shutdown(SHUT_RDWR)` 再 `close()`、按服务器 `id` 自动迁移重命名后的选路与延迟历史，并将 `test_group_delay()` 改为并发探测（最多 6 并发）。
  - 修复 `launch_app_with_proxy()` 将 `ALL_PROXY`/`all_proxy` 统一为 `socks5://` 并重定向子进程 `stdin/stdout/stderr` 至 `DEVNULL`（避免继承桌面端监督管道）。
  - `MacKeychainStore.delete()` / `LinuxSecretServiceStore.delete()` 成功删除后写入空负缓存，减少紧随其后的重复子进程探测；扩展 `security -i` 错误检测关键词。
- **Mihomo 适配与核心引擎（`adapter.py`、`core.py`）**：
  - `RealAdapter` 增加 `_closed` 态防连接泄漏、新增轻量 `get_proxies()`（避免测速校验重复拉取大体积 `/rules` 与 `/configs`）并优化 HTTP 408/504 测速超时文案。
  - `core.py` 修复 `_owner()` 在 macOS 上对旧版 `PROCESS-NAME` / `.app/Contents/` 的大小写敏感归属缺陷；新增 `Panel.drop_app()` 并在 `_state()` 清理已移除条目防止重加应用复活旧证据；统一抽取并发 `_close_ids()` 服务 `apply(close_old=True)` / `close_old_connections()` / `close_active_connections()`（并补齐 `_mutation_epoch` 递增）；精简 `_run()` 回滚阶段冗余快照读取。
- **持久化、应用识别与服务路由（`storage.py`、`desktop_apps.py`、`server.py`）**：
  - `storage.py` 为原子 JSON 写入补充 `flush` + `fsync`，新建 SQLite 情景库设置 `0600` 权限，友好封装损坏 JSON / 空数据库 / `sqlite3.Error`。
  - `desktop_apps.py` 扩展 `bundle_icon_png()` 支持 `.png` 图标与 `CFBundleIconName` 回退及负缓存 LRU 淘汰；新增只读 `is_app_running()`（基于 `/bin/ps -axo comm=`）。
  - `server.py` 在 `manage_direct_servers()` 实现重命名同步更新选路、先持久化后删凭据、失败回滚；在 `_api_direct_connect()` / `_api_connect()` / `change_profiles()` 补全异常分支关闭新适配器；将 `/api/route-app-options` 改为 `locked=False` 并返回 `availableGroups`、`groupOptions` 与 `running` 字段；新增 `GET /api/backup` 与 `POST /api/import-backup`（`proxy-panel-backup` v1 非敏感完整备份，含情景、应用列表与手动服务器，不含任何密码与密钥，跳过重复项不覆盖现有配置）。
- **macOS 原生壳（`macOS/ProxyPanel.swift`）**：
  - 状态栏 `status` 消息按排序 JSON 签名去重，避免后台轮询无变化时反复重建打开中的菜单；`terminationHandler` 改用后台线程 `Darwin.poll(50ms)` 排空 `stderr` 避免主线程阻塞；退出时在 `applicationWillTerminate` 最多等待 1 秒回收后端子进程（超时回退 `SIGKILL`）。
- **前端最小化交互微调（`index.html`，视觉与布局不变）**：
  - 添加应用弹窗接入真实「正在运行」绿点状态、支持在「策略分组」挑选空闲 Mihomo Selector 组并联动刷新候选来源/节点、为「订阅节点 / 手动服务器」补充点击提示。
  - 应用分流展开证据区补齐行内「修改专用组…」「移除应用…」，页脚在可撤回时显示快捷「撤回上次切换」入口。
  - 代理连接补齐「规则顺序」标签入口（免 Mihomo 模式自动隐藏）、节点延迟排序/仅可用/支持 UDP 筛选及手动服务器卡片「编辑服务器」入口，并扩展地区筛选常见地区识别。
  - 设置页「配置备份与恢复」对接完整非敏感备份导入/导出（同时兼容旧版情景备份 JSON），「关于 LANE」在双模式下均可见，转发端口卡片补齐快捷复制终端代理命令与带代理启动按钮。
- **回归用例与静态核验（`test_panel.py`）**：
  - 新增 `V262HardeningTests`（11 项用例，累计 67 项）。
  - 遵循 `AGENTS.md` 暂停执行测试约定，本轮仅执行静态与语法核验：`py_compile`、AST、内嵌 JS 语法检查、前后端路由/DOM/按钮 1:1 绑定核验、`xcrun swiftc -typecheck`、`plutil -lint` 与 `bash -n build-macos.sh` **全部通过**；单元测试（67 项）与 `bash build-macos.sh` 重打包待用户确认后执行。

## macOS App 2.6.1（后端、转发器与原生壳稳定性修复，2026-12-08）

- **前端保持不变**：`index.html` 与样式/视觉资产零改动，完整兼容现有接口契约。
- **凭据存储与免 Mihomo 转发器（`credentials.py`、`direct_proxy.py`）**：
  - `MacKeychainStore` / `LinuxSecretServiceStore` 校验 `service` 标识、对明确不存在条目（`security` 退出码 `44` / `secret-tool` 退出码 `1` 且无 stderr）做负缓存避免每次连接反复起子进程，并检测 `security -i` 的 `stderr` 报错防止静默写入失败。
  - `DirectAdapter._route_decision()` 将 `matches_bypass()` 与凭据读取移出 `self._lock`，避免热路径阻塞；为每个监听端口增加单应用并发上限（128）与 `_relay()` 300 秒空闲超时 / 30 秒写阻塞超时。
  - 修复 `_relay()` 在 HTTPS 上游代理（`ssl.SSLSocket`）下的 `pending()` 缓冲区滞留与 `SSLWantReadError` 错选可写事件导致的忙等；补全 SOCKS5/HTTP 入站与上游拨号的目标主机/端口合法性校验（阻断 CRLF 注入与越界端口 `struct.error`），并计入初始握手附带字节。
  - 清洗 `DirectAdapter.test_delay()` 错误文案、转义 PowerShell `NO_PROXY` 单引号并统一 `ALL_PROXY` 为 `socks5://`；`launch_app_with_proxy()` 增加后台子进程回收线程避免僵尸进程。
  - 新增 `DirectAdapter` 原地热更新方法（`remove_profile`、`update_group`、`add_system_profile`），在 `server.py` 中覆盖 `remove`/`group`/`add-path`/`remove-path` 全操作，修改单个应用不再重置其他应用的回环端口或断开活跃连接。
- **Mihomo 内核适配、并发锁与状态一致性（`adapter.py`、`core.py`、`server.py`、`desktop_apps.py`）**：
  - `RealAdapter` 增加线程局部 HTTP Keep-Alive 连接复用（仅对幂等 `GET` 复用并自动重连一次，`close()` 统一回收）、轻量 `routing_snapshot()`/`get_proxy()` 与事务期 `batch_routing()`，将多应用切换时的 `/rules` 全量拉取降至仅预检与终检两次；`test_group_delay()` 与测试夹具 `FakeController` 统一过滤 `RESERVED` 内置策略（修复此前模拟组纳入 `DIRECT` 后触发的 2 项回归）；补充 `AdapterProtocol` 协议定义与 `MockAdapter` 线程锁。
  - `Panel` 引入 `_mutation_epoch` 防过期快照覆盖，只读查询与慢网络接口（`/api/state`、`/api/traffic`、`/api/connections`、`/api/rules`、`/api/proxy-providers`、`/api/connect`、`/api/refresh-proxy-provider`、`/api/discover-apps`、`/api/mac-proxy-status`）不再长时间持有 `server.lock`；修复 `switch_proxy_mode()` 失败前误清证据与 `_preempting_rule()` 在多条进程规则（含 Helper）下漏检中间抢先规则的问题。
  - `server.py` 为静态图标读取补充 `OSError` 兜底、改用异步信号安全管道处理 `SIGTERM` 与桌面 `stdin` 关闭触发优雅 `server.shutdown()`/`server_close()`；`desktop_apps.py` 为图标缓存加锁、改为每根目录独立扫描预算、补齐 `lanDirect` 的 IPv4 链路本地与 IPv6 私有网段。
- **macOS 原生壳与版本同步（`macOS/ProxyPanel.swift`、`macOS/Info.plist`、`README.md`）**：
  - Python 候选探测按 `>= 3.9` 实际版本过滤，避免旧版框架 Python 遮蔽新版 Homebrew Python；捕获启动期有界 `stderr` 的安全诊断行辅助定位配置损坏；退出时先发 `SIGTERM` 再关 `stdin`；同步应用版本至 `2.6.1`（build `7`）。
- **后端结构拆分（`storage.py`、`server.py`、`build-macos.sh`、`test_browser.py`、`test_panel.py`）**：
  - 新增 `storage.py` 承接全部本地持久化与校验（原子 JSON 写入、`.tracked-apps.json`、`.panel-settings.json`、`.direct-proxies.json` 及 `.saved-scenes.sqlite3` 读写导入），全部通过显式路径参数调用，零模块级可变状态，向下兼容 `SCENE_FILE`/`APP_FILE` 测试 patch 与 `--desktop-data`。
  - `server.py` 用声明式 `GET_ROUTES` / `POST_ROUTES`（`GetRoute` / `PostRoute`）单一路由表统一管理 9 个 GET 接口与 29 个 POST 接口的处理器、锁策略和请求体上限，消除了原有的多处重复白名单与超长分支链，并同步将 `storage.py` 纳入打包与隔离测试拷贝列表。
- **隔离模拟验收结果（已获用户确认执行）**：
  - 静态检查：`py_compile`、AST、`plutil -lint`、`swiftc -typecheck` 全部通过。
  - 单元测试：`cd proxy-panel && python3 -B -m unittest -v test_panel` 全部 **56 项**通过（`OK`，耗时 `17.407s`，含新增 `V261HardeningTests` 6 项）。
  - 原生 App 冒烟：`bash build-macos.sh` 重建纳入 `storage.py` 的 `dist/代理分配.app` 后以 `--smoke-directory` 隔离运行通过（`mode: 模拟模式`、`rows: 2`、`dockPolicyRegular: true`、`localPost: true`、`windowVisible: true`），关窗后原生进程与 Python 后端均正常退出且回环端口已关闭；已同步重打 `dist/代理分配.zip` 并在独立临时目录解压通过 `codesign --verify --strict`，包内资源与源码逐字节一致。
  - 浏览器脚本：`test_browser.py` 未运行（本机无 Python `playwright` 包且当前环境无法在线安装，现有 Google Chrome 位于 `/Applications/Google Chrome.app`；后续装好 `playwright` 后可配合 `--chromium` 直接运行）。真实 Mihomo 与直连上游联调仍待另行确认。
- **产品定位确认与本地旧版本清理（2026-12-08）**：
  - 用户明确确认本项目**仅做 macOS 桌面 App（`代理分配.app`），不做 Web 网页版，也不做手机/移动端版本**（已同步写入 `AGENTS.md`）。
  - 清理了本地遗留旧版本副本与临时目录（`dist/.build.*` 含 `2.5.0` 旧 App、`/private/tmp/proxy-lavender-*`、`/private/tmp/proxy-panel-preview.*`、`/private/tmp/lane-preview-*`），从 LaunchServices 注销已失效的旧路径（含原 `~/proxy-panel-macos-v1/...` build 3.0 幽灵记录）并执行 `-gc` 回收与仅注册唯一最新版 `dist/代理分配.app`（`2.6.1`, build `7`）。
  - 改进 `build-macos.sh` 将构建暂存目录迁至 `${TMPDIR:-/tmp}` 并写入 `.metadata_never_index`，避免后续打包在 iCloud Desktop 与 Spotlight 中反复残留 `.build.*` 或重复图标。

## LANE 夜间模式（2026-12-08）

- 以双主题 v3 包中 `previews/dark` 的四张定稿及 `design-tokens.json` 的深色配置为参考。首页、应用分流、代理连接节点和本机 Mihomo 设置采用曜石紫画布、淡紫细描边、紫色激活态和对应语义色。活动连接、免 Mihomo 设置和弹窗复用同一套深色变量。
- 深色图标使用 `lane-dark-icons.png`，侧栏太阳按钮切换到浅色。「自动」随系统外观变化，桌面偏好仍由原生设置保存。
- 按既有约定做离线画面对照、静态检查和本地打包验签。功能测试与真实内核联调继续暂停。

## LANE 设置（2026-12-08）

- 按 `../前端设计` 中的两张设置定稿实现本机 Mihomo 和免 Mihomo 转发视图。切换标签仅浏览对应选项。连接、启动、停止及缓存清理需确认。控制地址支持 HTTP 回环和 Unix Socket；同地址重连可沿用当前会话密钥。
- 设置页接入 AppKit 的菜单栏保留、窗口置顶和外观偏好。设定保存在 macOS 应用偏好中；浏览器保留自己的外观设置。原生菜单与设置页同步。
- 备份文件沿用情景 JSON。免 Mihomo 页提供端口复制、上游服务器管理及按服务器修改白名单，关于页面读取实际包版本。按既有约定只做静态检查、离线画面对照及本地打包验签。

## LANE 代理连接（2026-12-08）

- 按 `../前端设计/04_代理连接_节点.png` 和 `../前端设计/05_代理连接_活动连接.png` 合并节点与活动连接。节点支持来源、地区和关键词筛选、卡片／列表切换、详情、批量延迟探测和预览式分配。
- 活动连接以两次累计字节快照计算速率。可以暂停刷新，按应用和节点筛选，或从详情跳转到命中规则。单条及批量断开均先确认，再匹配快照里的连接标识与建立时间。
- 订阅来源面板可更新 Mihomo 已配置的远程来源。新增订阅生成可合并的 [Mihomo 配置草案](https://wiki.metacubex.one/en/config/proxy-providers/)，手动服务器沿用本机转发与现有凭据存储。真实内核和功能用例继续暂停。

## LANE 应用分流（2026-12-08）

- 按 `../前端设计/02_应用分流.png` 实现行卡、状态筛选和节点搜索。行内选择复用现有预览与确认流程，证据在应用行内展开。规则抢先时可定位对应规则或确认断开该应用的切换前旧连接。原情景编辑、保存、撤回、备份及首次引导收在页脚「方案预设」。
- 按 `../前端设计/03_添加应用分流弹窗.png` 实现本地应用识别、手动 .app / CLI 路径、出口选择及确认式测速。仅在能核对专用策略组和候选出口时提供可应用的节点；缺少规则和绑定的应用保存为待绑定。新增本机转发条目时保留其他应用的端口及连接。
- 只执行静态检查、离线渲染和本地签名打包。真实 Mihomo 联调和功能用例继续暂停。

## LANE 首页（2026-12-08）

- 以 `../前端设计/01_首页.png` 为准实现启动首页和四项主导航。首页展示网络设置、代理模式、应用分流和实时流量。现有应用管理、资源与连接列表仍可从对应导航或快捷入口进入。
- 分流磁贴读取当前已跟踪应用的策略、连接证据和延迟，最多显示四项。首页可以观察点击之后建立的新连接。规则、全局、直连三挡接入模拟控制器及本机 Mihomo，本机切换须确认并回读；免 Mihomo 转发仍按应用选择出口。系统代理和 TUN 在首页为只读状态。
- 首页流量按当前内核或本机转发器累计字节采样，最近两分钟趋势只保存在页面内存。启动仍使用模拟模式。按项目约定仅做静态检查、离线渲染和本地打包，运行及功能测试继续暂停。

## 淡紫界面与连接检查（2026-12-07）

- 以 `设计预览/淡紫新版` 为视觉参考，正式入口采用淡紫侧栏和工作区，保留深色外观。首页新增已分配、待核对和活动连接摘要，应用证据可直达对应连接。
- 新增只读 `GET /api/connections` 和 `GET /api/rules`。连接检查使用现有连接快照，支持搜索、按应用和协议过滤、展开代理链和可选自动刷新。规则顺序保留内核快照原序号，支持从连接按类型和匹配条件查找。直连转发模式提供连接快照。
- 修复初始化阶段无法访问 `resetDirectForm` 的作用域错误。Python 和 JavaScript 语法检查通过，使用固定示例数据离线查看默认、窄窗和深色布局。已重建 `dist/代理分配.app`。桌面同步目录会自动添加 FinderInfo，另提供 `dist/代理分配.zip`，在独立临时目录解压后通过严格签名检查，包内源文件与项目一致。项目功能测试继续暂停，未接入真实 Mihomo。

## macOS App 2.6.0（路线 B：免 Mihomo 直连转发 + 跨平台凭据抽象）

- **新增模块与核心机制**：
  - `credentials.py`：跨平台凭据存储抽象层（`CredentialStore`、`MemoryCredentialStore`、`MacKeychainStore` 通过 `/usr/bin/security -i` stdin + Base64 安全读写钥匙串、`LinuxSecretServiceStore` 通过 `secret-tool`，并预留 Windows DPAPI 扩展入口）。
  - `direct_proxy.py`：纯标准库本地混合代理转发器（`_AppListener`，每条非系统应用一个 `127.0.0.1` 回环端口，自动识别 HTTP/HTTPS `CONNECT` 与 SOCKS5 入站）、上游拨号器（支持 `HTTP` / `HTTPS` Basic 鉴权与 `SOCKS5` 无认证 / RFC 1929 账密 + 远程 DNS 解析）、通配符/CIDR/`<local>` 不代理地址匹配（`matches_bypass`）、`DirectAdapter`（无缝接入 `Panel` 预览/切换/撤回/测速/连接观测与断旧连接）以及跨平台应用代理启动器 `launch_app_with_proxy()`。
  - `core.py`：`Panel.__init__` 自动订阅 `set_observer` 实时沉淀短连接样本；`_ingest_connections()` 将命中 `Bypass` 的 `DIRECT` 连接判定为「一致」并附带命中规则说明；`_state()` 透出 `direct` 状态摘要。
  - `server.py`：新增 `.direct-proxies.json` 非敏感配置读写（绝不落盘密码）；新增 `GET/POST /api/direct-servers`、`POST /api/direct-connect`、`POST /api/launch-app`；支持直连模式下在线增删跟踪应用/CLI、情景切换与资源页延迟探测，并在退出或切回模式时自动关闭所有回环监听端口。
  - `index.html`：「连接设置」页新增「免 Mihomo 直连转发」服务器管理面板与模式切换按钮；证据详情区新增本地回环转发入口、「复制终端代理命令」及「带代理启动应用…」确认按钮；页头环境徽章、内核摘要和引导文案同步适配直连模式。
  - `build-macos.sh` / `test_browser.py` / `test_panel.py` / `DESIGN.md`：同步纳入 `credentials.py` 与 `direct_proxy.py`；`test_panel.py` 修复旧测试里已更名的「代理管理」文案断言为「应用分流」，并新增 `DirectForwardTests`（4 项用例，全部使用 `MemoryCredentialStore` 与回环夹具）。
- **验证状态**：
  - 静态检查：`py_compile` 与内嵌 JS `node --check` 全部通过。
  - 单元测试：`cd proxy-panel && python3 -B -m unittest -v test_panel` 全部 **50 项**通过（`OK`，耗时 `15.859s`）。
  - 桌面打包：`cd proxy-panel && bash build-macos.sh` 编译、签名、严格验签通过，已更新 `dist/代理分配.app`。

## 应用分流界面精简（2026-12-06）

- 主导航直接进入四个页面。应用分流页头移去说明文字，刷新时间移到刷新按钮。情景区并排显示当前与目标策略，预览按钮显示变更数，切换记录和备份入口放在情景下方。
- 应用行可通过键盘或点击查看证据。宽窗口在右侧显示详情，窄窗口在应用行下方展开。命中规则、新连接和代理链作为摘要，连接诊断、测速和断开旧连接收进详情。使用原有模拟与 Mihomo 接口。
- 已通过前端脚本语法检查，并用固定示例数据在 1240 px 和 420 px 宽度离线渲染查看。已重建 `dist/代理分配.app`，包内页面与源码一致，签名校验通过。应用未启动，功能测试继续暂停。

## macOS App 2.5.1（功能硬伤修复）

- **本轮静态排查与修复内容**：
  - `server.py`：在 `Handler.do_POST` 白名单补全 `/api/test-group-delay` 与 `/api/flush-cache`（修复点击即 404）；改用 `threading.RLock()`、放宽请求超时至 20 秒并将 `/api/probe-mihomo`、`/api/test-delay`、`/api/test-group-delay` 移出全局锁避免测速阻塞其它接口；移除 `change_profiles()` 仅限模拟模式的限制，支持在真实 Mihomo 模式下直接挂载未归属进程/添加 CLI 并原子刷新快照；新增非敏感的本机控制地址记忆（`.panel-settings.json`，绝不落盘 `secret`）与连接成功后同步专用组名到 `.tracked-apps.json`。
  - `desktop_apps.py`：修正 `rule_plan(lanDirect=True)` 的子规则末尾为 `MATCH,PASS` 并紧接精确 `PROCESS-PATH,<path>,<group>` 规则，使生成规则与 `adapter.bindings_for()` 完全自洽；同时将 `listeners` 与 `IN-NAME` 规则同步注入 `mergeYaml` 与 `overrideJs`。
  - `adapter.py`：`RealAdapter.__init__` 保留 `self.endpoint`，`stream_connections()` 统一封装 `_recv_exact()` 修复多字节长度及分片跨超时边界的读取问题。
  - `core.py`：`Panel.test_delay` 与 `Panel.test_group_delay` 解除对 `self.lock` 的长时间占用。
  - `index.html`：解除真实模式下对「挂载到应用…」「添加独立进程」「设置专用组」「移除」的按钮禁用；自动回填记忆的控制地址并在连接后刷新显示同步后的专用组名；更新 `subRules` 提示文案。
  - `test_panel.py`：新增 `V251FunctionalFixTests`（5 项用例），覆盖真实 HTTP POST 路由、子规则与 `bindings_for` 自洽、`listeners` 覆写草案、真实模式下挂载与添加 CLI、重连记忆地址与组名（含无密钥落盘校验）。
- **验证状态（模拟单元测试与本地打包已通过）**：
  - `python3 -B -m unittest -v test_panel`：全部 **46 项**（含新增 `V251FunctionalFixTests` 5 项）通过（`OK`，耗时 `10.292s`）。
  - `bash build-macos.sh`：构建、ad-hoc 签名与 `codesign --verify --strict` 全部通过，已更新 `dist/代理分配.app`。
  - 浏览器端到端脚本（`test_browser.py`）与真实本机 Mihomo 联调仍待后续按需验证。

## macOS App 2.5.0

- **Clash / Mihomo 应用分流核心机制对齐**：
  - `desktop_apps.py` 新增 `listener_name()`、`rule_plan()` 可选参数（`includeBuiltins` 纳入 `DIRECT`/`REJECT`、`lanDirect` 生成私有网段直连 `SUB-RULE`、`listenerBasePort` 生成多端口 `listeners` + `IN-NAME` 规则与终端环境变量示例）以及 `_versioned_wildcard()` 带版本号路径通配提示 `wildcardHints`。
  - `adapter.py` 扩展 `_kernel_info()` 透出 `dns.enhanced-mode`（`dnsMode`）、`process_identity()` 与 `bindings_for()` 识别 `IN-NAME` 绑定、`RealAdapter` 与 `MockAdapter` 分别实现 `flush_cache()`（`POST /cache/fakeip|dns/flush`）和 `test_group_delay()`（`GET /group/:name/delay`），`MockAdapter.scenario` 新增 `preempted` 场景并在模拟连接中附带示例字节计数。
  - `core.py` 新增 `_preempting_rule()` 抢先规则精准定位、`_owner()` 支持 `inboundName` 归属、`_ingest_connections()` 聚合内存态活跃连接数/上下载字节及主要域名节点分布（`traffic`），`Panel.apply(..., close_old=False)` 支持切换成功后仅清理本次涉及 App 的切换前连接，新增 `Panel.flush_cache()` 与 `Panel.test_group_delay()`。
  - `server.py` 与 `index.html` 对接上述能力：应用预览支持勾选联动断开旧连接；行展开证据展示抢先规则位置、多跳代理链最终落地、按组批量测速按钮以及活跃流量与域名分布（标记不同节点域名）；规则草案支持 `SUB-RULE` / `listeners` / `DIRECT`/`REJECT` / 通配提示；连接设置展示 DNS 模式并提供确认式 FakeIP / DNS 缓存清理；资源页策略组支持「测组内延迟」。
  - `macOS/Info.plist` 版本升至 `2.5.0`（build `5`）；`test_panel.py` 修复 `FakeController` 查询参数解析（`urlsplit`）、无 secret 的 Unix Socket 认证放行及测试固件细节，并新增 `V250ClashAlignmentTests`（5 项用例）。
  - `build-macos.sh` 在 `codesign` 前增加 `xattr -cr "$app"` 清除复制产物上的 Finder/iCloud 扩展属性，避免 `resource fork, Finder information, or similar detritus not allowed` 签名失败。
- **验证状态（模拟单元测试与本地打包已通过）**：
  - `python3 -B -m unittest -v test_panel`：全部 **41 项**（含 `V240EnhancementTests` 6 项 + `V250ClashAlignmentTests` 5 项）通过（`OK`）。
  - `bash build-macos.sh`：构建并严格验签成功，生成 `dist/代理分配.app`（`CFBundleShortVersionString = 2.5.0`，`CFBundleVersion = 5`）。
  - `python3 -B test_browser.py`：**未运行**（当前环境及常见虚拟环境路径均未安装 `playwright` Python 包）。
  - 待后续补充：在单独虚拟环境安装 `playwright` 与 Chromium 后执行 `python3 -B test_browser.py`；并经用户单独确认后在真实 Mihomo 与 `dist/代理分配.app` 窗口中验收。

## macOS App 2.4.0

- **真实接入与验证增强（A 类）**：
  - `adapter.py` 新增本机 `unix:///` Socket 传输（`_UnixHTTPConnection`）、`DELETE /connections/:id` 单连接关闭、单节点延迟测速（`GET /proxies/:name/delay`）、纯标准库 WebSocket `/connections` 观察流（`stream_connections`，65 秒硬上限）、内核元数据只读摘要（`tun.enable`、`tun.stack`、`mixed-port`、`find-process-mode`）以及 `probe()` 只读反推规则绑定建议。
  - `core.py` 新增多条样本沉淀（单 App 最多 8 条展示）、混合不一致提示（`mixedSamples`）、切换前旧连接统计与严格权限边界的 `close_old_connections()`、未归属活动进程聚合 `unattributed`，以及 `observe_connections()` 实时沉淀流样本。
  - `desktop_apps.py` 新增 `inspect_executable()`（`cli:` 独立可执行文件跟踪）、`clean_extra_paths()`（包外路径挂载持久化）、`bundle_icon_png()`（只读 `/usr/bin/sips` 提取 `.app` 图标并内存缓存），以及 `rule_plan()` 新增 `mergeYaml` 与 `overrideJs` 覆写草案格式。
  - `server.py` 新增 `/api/app-icon`、`/api/close-connections`、`/api/watch`、`/api/probe-mihomo`、`/api/test-delay`，`.tracked-apps.json` 向下兼容扩展 `executable` 与 `extraPaths`，`MockAdapter.scenario` 新增 `unattributed` 场景。
- **桌面原生体验与操作效率（B 类）**：
  - `macOS/ProxyPanel.swift` 新增 `NSStatusItem` 菜单栏（展示当前模式、各 App 策略与状态、快速打开情景、可选「关闭窗口后保留菜单栏」默认关闭以保持退出契约）、窗口置顶（`.floating` + `Cmd+Shift+P`）、`WKScriptMessageHandler` 双向状态桥接与 `Cmd+R` 刷新观测；`Info.plist` 升至 `2.4.0`（build `4`）。
  - `index.html` 适配系统深色模式与三态外观切换、行内真实 `.app` 图标（失败自动回退 SVG）、旧连接清理确认弹窗、多样本列表、目标下拉延迟/UDP 提示、代理资源 UDP/可用筛选与延迟排序/单次测速、未归属进程挂载卡片、节点自动填充与覆写草案切换、内核环境摘要及 `Cmd+1..4 / K / R / Shift+U` 快捷键。
- **验证状态（按协作规则暂停执行测试与构建）**：
  - 本轮仅执行静态检查：`py_compile`、`node --check`（脚本语法提取校验）、`xcrun swiftc -typecheck` 与 `plutil -lint`，未运行 `unittest`、`test_browser.py`、`build-macos.sh` 或启动 `dist/代理分配.app`。
  - 恢复测试授权后按顺序验收：
    1. `python3 -B -m unittest -v test_panel`（覆盖原有 29 项 + `V240EnhancementTests` 6 项新增用例）。
    2. `python3 -B test_browser.py`（检查原有 E2E 流程无回归，补测断旧连接、未归属挂载、资源筛选测速、暗黑模式与窄屏布局）。
    3. `bash build-macos.sh` 重新打包 `dist/代理分配.app`，并在真实窗口核对菜单栏图标、窗口置顶、真实应用图标及关闭行为。

## macOS App 2.3.0

- 分流证据按规则配置、新连接、实际分流展示。读取当前规则位置、进程匹配开关和精确路径覆盖。可识别但尚未命中专用规则的包内 Helper 也能参与连接归属，共享或归属不明的连接不计入验证。
- 代理资源点名称可展开内核快照路径、UDP、可用标记及最近的已有测速记录。自动选择、负载均衡和缺失引用分别提示。没有加主动测速或额外的 Mihomo 请求。
- 规则草案可分别复制策略组、进程规则与可选 MATCH，并附已有配置的合并位置和 Clash Verge Rev 前置规则指引。
- 按协作规则暂停执行用例。恢复后在隔离模拟与合成 App 中核对 Helper 漏配、较早的 MATCH、进程匹配关闭、资源路径循环或缺失成员、旧草案失效，以及原有应用与撤回。

## macOS App 2.2.0

- 代理管理新增「应用分流」「代理资源」两页。浅色侧栏整理主入口和连接设置，窄窗口采用顶部导航。
- 代理资源复用现有 Mihomo 状态快照，仅向页面提供名称和类型等展示字段。查找与类型筛选在本地完成。分配时仅列出匹配专用组的条目，并将单项变更交给现有预览、应用和撤回流程。应用后回到分流页观察新连接。
- 按当前协作规则暂停运行测试。恢复验收时补查资源过滤、不可分配提示、单项预览不纳入已有情景草案、确认与撤回，以及窄窗口的分流表滚动和资源分配入口。

## macOS App 2.1.0

- `bash build-macos.sh` 生成 `dist/代理分配.app`。当前产物为 Apple Silicon，部署目标 macOS 13，采用本机 ad hoc 签名。运行需要已安装的 Python 3.9 或更新版。本机验收使用 macOS 27.2.1 与 Python 3.14.4。
- AppKit 负责窗口、Dock、菜单和启动错误。WKWebView 显示工作台，导航限于本次回环地址。Python 监听随机端口，以一次性会话握手保护桌面接口，原有 Origin 与请求头检查继续生效。关闭窗口或退出时结束本地服务，父进程意外退出也会关闭监督管道。
- 桌面数据使用 `~/Library/Application Support/ProxyPanel/`，浏览器版继续使用原先进程入口与项目数据。桌面 App 每次从模拟状态启动，旧数据可通过手动情景备份导入。
- 新界面优先显示应用分流表和观察工具栏，保留情景筛选、预览到期、切换与撤回、证据、规则草案及备份。首次引导和次级情景管理放在可展开区。
- 隔离模拟验收通过原有 29 项 Python 用例及新增 1 项桌面会话用例。Playwright 1.65.3 用现有 Google Chrome 跑通原有流程、筛选保留、预览失效、草案复制回退、引导聚焦和 420px 局部表格滚动。以 Finder 等效方式启动原生窗口，确认模拟模式、两条示例记录、本地 POST、关窗后两个进程退出且端口拒绝连接。截图为 `dist/模拟工作台.png`。真实 Mihomo 接入和较旧 macOS 版本未验收。

## 通用桌面 App 交付

- desktop_apps.py 扫描常用安装目录，支持指定其他位置的 .app，读 Bundle 标识和真实主程序路径，收集可识别包内 Helper。应用目录仅在点击识别时主动扫描。面板支持添加、移除和指定独立组；重启只重新读取已跟踪条目的信息。
- 跟踪配置保存在 .tracked-apps.json，只含应用标题、路径和组名。支持任意已识别条目，不是自动接管所有流量。命名情景可仅包含部分条目，原有两项情景兼容。新增系统默认组、合并草案及独立的 macOS 代理只读入口。
- 不自动写代理文件、不开启 TUN 或更改系统代理。真实接入前需确认客户端把流量送入 Mihomo，组和规则已存在。已写合成 .app、Helper、规则冲突、系统 MATCH 和持久化用例，未执行。
- 恢复验收后先用模拟及合成应用跑回归，再经确认用两个不同桌面 App 和一个可识别 Helper 验证真实流量；共享系统服务及不经过内核的流量不作承诺。

## 已保留的第二版流程

- 第二版以本 Mac 项目目录为准。主流程已实现：另存目标、命名情景维护、备份导入导出、预览与确认、回读、短时观测和撤回。
- 预览 90 秒有效；提交前复核涉及的全部策略组。中途失败尝试恢复并回读；页面显示回读结果与新连接证据，两者不混用。撤回需确认具体差异；会话最多保留 8 条操作结果，不写磁盘。
- 新连接观察在页面可见时工作，最多一分钟；读取失败显示上次证据已过期，不显示为当前确认。内置示例在模拟模式出厂即可演示；真实模式不猜测用户的节点。
- 情景只保存在本地，导入不覆盖同名。导入的策略与当前环境不匹配时，载入后提示且不应用。备份没有密钥、配置、订阅或连接日志。
- 本轮未启动程序、未运行任何测试、未连接真实 Mihomo。先前 Mac 上的 18 项通过记录属于首版历史，不能作为第二版通过的凭证。已有首版 ZIP 也不能替代现在的 Mac 源码。

## 本轮源码收口（2026-12-05）

- 在「代理管理」新增可收起的首次配置引导：明确已有 Mihomo、独立策略组、应用绑定与新连接验证的前置条件；按模拟演示／已读本机内核／读取失败及“已配置但未验证／已有新连接证据”展示状态。引导按钮仅导航或聚焦现有区域，不自动扫描、联网或切换代理。
- 情景目标增加单一节点名筛选框：仅过滤候选，保留当前编辑目标及键盘下拉；无匹配时明确提示，清空恢复全量。预览补充涉及 App 数量及模拟/本机标识，仍逐项展示旧→新。
- 预览确认加入保守的本地到期提示与点击时拦截：只作用于预览，服务端期限仍是最终来源；关闭后可重新预览，旧定时器会清理。
- 规则草案增加用户触发的复制及选中文本回退；节点或跟踪配置变化会标记旧草案失效，异步生成遇到变化也不展示结果。
- 后续优先级：恢复授权后静态补核长列表/无结果键盘路径；测试恢复后验证筛选不改变预览提交范围。
- 本轮隔离回归：`python3 -B -m unittest -v test_panel` 共 29 项通过；补充浏览器验收使用临时 venv 的 Playwright 1.65.3 和现有 Google Chrome，原有流程、新增节点筛选保留草案、预览过期拦截、规则草案复制失败回退/配置变化失效、首次引导导航聚焦且不启动观察、420px 窄窗口表格检查均通过。未接入真实 Mihomo。

- 已静态复核 `core.py`、`adapter.py`、`desktop_apps.py`、`server.py`、`index.html`：多条 App 变更仍按全部组预检、逐组回读、失败逆序恢复并在恢复不确定时阻止撤回；真实适配器仍只在明确确认后写专用 Selector，配置草案保持只读。
- 修正规则草案输入边界：节点或策略名不得含首尾空白或逗号，避免拼接 `PROCESS-PATH` / `MATCH` 文本时产生歧义；保留重复节点的去重行为。
- 修正桌面 App 状态文案：展示主进程及可识别 Helper 数量，帮助区分 Helper 归属证据；应用后的提示改为“策略选择已回读确认”，明确实际出口仍须新连接验证。
- 补齐静态边界：无可识别进程路径的旧预置或失效应用显示“未识别进程路径”，与系统 MATCH 兜底区分；解析后的可执行路径及草案生成末端均拒绝逗号或不可打印字符，避免无效 `PROCESS-PATH` 静默漏配。
- 未发现需要扩展账号、订阅、后台自动切换或全局接管范围的源码问题；未覆盖已有运行数据或配置文件。
- 本轮仍未启动程序、未执行任何测试或浏览器运行验收，未读取凭据、未接入真实 Mihomo、未改系统代理或真实配置。源码完成不等于功能已验收。

## 只读分流排查

- 参考 MClash 的路由证据与 Clash Party 的筛选思路，只使用现有状态增加「待核对／已观测一致」筛选及按原因的排查提示。筛选不会缩小实际切换范围，过期观测不会计为一致。
- 没有新增后端接口、日志留存、主动探测或真实配置写入；本轮未执行测试。

## 版本验收顺序

1. 先运行 README 的模拟自动用例。确认预览过期、外部策略漂移、撤回确认和中途失败回滚；再检查保存草案、重启读回、重复备份导入和整批拒绝无效格式。
2. 用隔离的浏览器脚本验收页面，涉及记录、目标保存和本地备份。手工补核：旧连接不算、超时无新样本、控制器读失败/恢复、页面可见性暂停观察、同名编辑和跨标签冲突、导入目标不可用提示。
3. 真实环境是独立阶段。只有用户另行确认，才读取现有 Mihomo 组、规则和新连接；切换真实策略仍走预览、明确确认和回读。未验证真实辅助进程归属、外部节点或公网出口，不能当作日常代理已接管。

## 文件入口

- README.md：启动、操作手册、判断证据、验收命令。
- DESIGN.md：产品边界、主流程和参考设计。
- server.py / index.html：控制入口、页面和本地情景保存。
- core.py / adapter.py / desktop_apps.py：策略切换、证据、回环控制与模拟、桌面应用识别。
- test_panel.py / test_browser.py：回归用例；浏览器用例复制源文件到独立临时目录，不写真实情景库。

## 换账号接手

同一台 Mac 打开现有项目目录，按 AGENTS.md、DESIGN.md、HANDOFF.md、README.md 顺序读，再看相应源码。同一个目录无需搬文件。若需单独搬迁情景，使用面板的 JSON 备份。真实接入另行验收。
