# 产品设计

## 目标与形态

为已跟踪的 App 分配出口，并通过归属到 App 的新连接核对结果。AppKit 提供原生窗口、菜单和 Dock 图标，WKWebView 显示工作台。浏览器入口共享同一界面和业务规则。每次启动默认使用模拟数据。

## 主屏和操作

- 使用「设计预览/淡紫新版」的淡紫侧栏（`#f1e9fa`）、浅紫主区（`#faf6fe`）和紫色操作色（`#6139c8`）。侧栏直达应用分流、连接检查、代理资源、桌面应用和连接设置，底部保留外观切换。连接模式始终显示在页头。
- 首页汇总已分配、待核对和快照中的活动连接数。连接检查可按应用、协议或关键词过滤，详情显示目标、进程路径、建立时间、规则和代理链。自动刷新由用户开启，限定在活动连接页可见时每五秒读取一次。
- 规则顺序展示模拟或本机 Mihomo 快照中的顶层规则，筛选保留原序号。连接详情可按类型与匹配条件查找当前对应条目。免 Mihomo 转发只提供活动连接视图。
- 应用分流首屏显示分流表与观察工具栏，情景编辑紧随表格，首次配置、管理和备份可展开。窄窗口改为顶部导航，应用分流表可横向滚动，资源类型移到名称下方以保留分配入口。
- 代理资源复用当前内核快照，支持按名称和类型查找，显示当前选用条目。分配入口只提供已有专用组且允许选择该资源的条目，一次预览一个条目的变更，复用现有确认、回读、观测及撤回。
- 自定义情景允许另存、改名、保存目标修改和删除，操作收在「管理当前情景」，不增加独立页面。保存目标与应用代理分开；草案可恢复为已保存目标。
- 每个 App 一行，列出 App、选定策略、最近实际节点（最近观测）和验证状态。选择应用后，宽窗口在右侧显示证据，窄窗口在该行下方展开。首层显示规则、最近新连接和代理链，具体诊断和操作可继续展开。应用分流的刷新时间可在刷新按钮处查看，切换记录放在情景区。
- 选定策略回读成功即表示已应用。验证出口要看切换后新建且能归属该 App 的连接。旧连接不算，缺少新样本、App 归属不明或节点无法确认时显示「未验证」。节点与选定策略不一致时，在行内明确显示「不一致」。
- UDP 后续规则命中只在规则和节点能力证据充足时说明，证据不足时只展示可确认的观察结果。Mihomo 连接链记录无法证明实测公网出口 IP。
- 指定节点异常时不得静默直连。无法确认 App 绑定独立策略组时，应说明原因并阻止把它当作已生效。
- 诊断详情依次展示规则配置、新连接和实际分流。包内已识别的进程路径用于归属，专用规则的覆盖情况单独核对。较早的 MATCH 标为可能抢先匹配，实际路径由样本确认。
- 在资源名称下展开内核快照路径、UDP 和已有测速记录。自动选择与按连接分配的策略须说明变化范围。规则草案分块复制，保留现有配置内容与规则优先级。

## 范围

首版不主动添加自动切换、订阅管理、账号池或全局接管。Antigravity（反重力）手动切号是独立操作，首版未实现在面板内切号，仍由用户在原应用完成。

## 第二版交付范围

- 主线为「保存或加载目标 → 预览 → 应用并回读 → 观察实际连接 → 必要时撤回」。本机代理写入必须确认。90 秒后预览失效，提交前一起核对涉及的组；撤回确认与所示差异绑定。
- 应用后最多观察一分钟，区分等待新连接、已有样本但出口不明、不一致和读取过期。只轮询本机界面已有数据，不发送探测流量。「本次切换记录」是内存状态，不是长期活动日志。
- 情景允许从草案或当前选择创建，可改名/更新/删除；备份明确只含情景名称和目标。导入跳过同名，不触发切换。继续保持 Codex 和 Antigravity 两行、一个主屏，不加入账号、订阅、后台自动切换或全局代理接管。

## 桌面 App 通用扩展

- Codex、Antigravity 只是默认示例；跟踪集合由用户选择，可以添加任意可识别的本地 .app，最多同时跟踪 64 个条目。识别基于 [Apple Bundle 元数据及可执行文件布局](https://developer.apple.com/documentation/bundleresources/placing-content-in-a-bundle)，不从应用显示名猜测进程。
- 真实绑定使用 [Mihomo 精确进程路径和 MATCH 规则](https://wiki.metacubex.one/en/config/rules/)。添加条目和生成合并草案不等于应用真实配置。精确证据缺失时不得宣称已确认；UDP 在节点不支持时仍可能继续匹配，需实测核对。
- 系统兜底只是在 Mihomo 内独立选择默认组。首页另设 macOS 系统代理和 Mihomo TUN 开关。实际切换须确认并回读，模拟模式中的开关只影响模拟状态。

## 设计参考

- Cockpit Tools 是 2.2 版导航层级和代理管理分页的参考。
- 拾音 TrackFold 参考紧凑的行状态。 [拾音 TrackFold](https://github.com/xiaoyoumi9924/TrackFold)
- ProxyRouter 参考按 App 分配出口，落在本面板的行内操作。 [ProxyRouter](https://github.com/kogodm/proxyrouter-macos)
- ZeroOmega 参考把常用策略组合为情景的思路。 [ZeroOmega](https://github.com/zero-peak/ZeroOmega)
- MClash 的分流证据与嵌套路径、ProxyBridge 的排查顺序、ClashBar 的测速记录、Clash Verge Rev 的前置规则分别作为 2.3 版参考。 [MClash](https://github.com/leaperone/MClash) · [ProxyBridge](https://proxybridge.interceptsuite.com/docs/macos-troubleshooting/) · [ClashBar](https://github.com/Sitoi/clashbar) · [Clash Verge Rev](https://www.clashverge.dev/guide/rules.html)
- 侧栏保持顶级导航，工具栏优先摆放当前页面的高频操作。 [Apple HIG：侧边栏](https://developer.apple.com/design/human-interface-guidelines/sidebars) · [Apple HIG：工具栏](https://developer.apple.com/design/human-interface-guidelines/toolbars)
- 连接证据和路由规则的含义以 Mihomo 文档及源码为准。 [控制接口](https://wiki.metacubex.one/api/) · [路由规则](https://wiki.metacubex.one/config/rules/) · [连接记录](https://github.com/MetaCubeX/mihomo/blob/Meta/tunnel/statistic/tracker.go)

## 2.4 版增强范围

- **按 App 清理旧连接**：仅在用户明确确认后调用 `DELETE /connections/:id` 关闭归属于当前 App 且早于策略切换时刻的活动连接，绝不清全量连接，也不影响其他应用或已新建的连接。
- **短时流式观察与多样本摘要**：观察期内支持本机 Mihomo WebSocket `/connections`（65 秒上限、纯内存不落盘，保留轮询降级）；行内保留最近 8 条切换后样本并标记「一致／不一致混合」异常。
- **未归属进程发现与包外 CLI 支持**：只读汇总快照里未归属的 `processPath`/`process`，允许用户手工挂载到现有应用或作为独立 `cli:` 可执行文件跟踪，同时继续遵循精确 `PROCESS-PATH` 原则。
- **内核环境透出与 Unix Socket 接入**：只读展示 `tun.enable`、`tun.stack`、`mixed-port` 与连接通道，支持 `unix:///` 本机套接字及「试探内核并反推绑定」；规则草案新增 Clash Verge / Clash Party Merge YAML 与 JS 扩展脚本输出。
- **单次手工测速与原生桌面效率**：资源页支持按 UDP / 可用状态筛选与按延迟排序，测速仅由用户单次显式确认触发；原生端提供菜单栏状态菜单、快速情景切换（仍须主窗口预览确认）、窗口置顶（Pin）、深色外观、真实应用图标及快捷键。

## 2.5 版增强范围

- **切换联动断旧连接与缓存排查**：预览确认弹窗可选「同时断开受影响应用的现有连接」（仅断本次变更 App 的切换前连接，切换失败不关闭）；内核摘要透出 `dns.enhanced-mode`（FakeIP / Redir-Host），并在用户确认后单次触发 `POST /cache/fakeip/flush` 与 `POST /cache/dns/flush`。
- **抢先规则精准定位**：当观测连接未走专用组而被更早规则截走时，对照当前 `GET /rules` 列表定位排在专用规则之前的具体规则序号、类型、匹配值和转发目标（模拟演示新增 `preempted` 场景）。
- **多入站端口与规则草案强化**：支持生成 `listeners`（独立本地回环 `mixed` 端口）+ `IN-NAME` 规则及终端代理命令、可选 `DIRECT`/`REJECT` 内置策略、`SUB-RULE` 应用内私有局域网直连，以及带版本号路径的 `PROCESS-PATH-WILDCARD` 参考提示；内核绑定与连接归属同步兼容 `IN-NAME` / `inboundName`。
- **按组单次批量测速与完整代理链**：显式确认后调用 `GET /group/:name/delay` 一次测出某策略组内候选节点延迟；对超过两跳的代理链明确标注最终落地出口。
- **以应用为中心的内存态活跃流量与域名分布**：复用当前快照汇总每个 App 的活跃连接数、实时上传/下载字节与主要目标域名及其命中节点（纯内存不落盘，便于排查同应用内部分域名走偏）。

## 2.6 版增强范围（免 Mihomo 直连转发）

- **直接添加上游代理服务器与「不代理的地址列表」**：支持在面板直接配置多台 `HTTP / HTTPS / SOCKS5` 上游代理服务器（地址、端口、可选账号密码、SOCKS5 远程 DNS 开关以及 `<local>`、`*.example.com`、`.example.com`、CIDR 网段、通配符等 Bypass 规则），与「模拟模式」「本机 Mihomo」并列作为第三种运行模式。
- **内置纯标准库本地混合代理转发器**：面板为每个已跟踪的非系统应用开启独立的 `127.0.0.1` 回环转发端口（同时入站支持 HTTP/HTTPS 与 SOCKS5），运行期切换目标服务器或 `DIRECT` / `REJECT` 无需重启已接入的应用，且实时将连接与字节流量反馈至现有 `Panel` 观测与撤回引擎；命中不代理列表自动直连并计为「一致」。
- **跨平台凭据抽象层与代理启动器**：磁盘配置 `.direct-proxies.json` 绝不保存明文密码；通过 `credentials.CredentialStore` 在 macOS 走钥匙串（`/usr/bin/security` stdin 模式）、Linux 走 `secret-tool`、无桌面环境降级内存，并为 Windows DPAPI 预留统一接口；应用证据侧栏支持一键复制终端代理环境变量及带本地端口环境启动应用（不向子进程暴露上游账号密码）。

协作规则见 [AGENTS.md](AGENTS.md)，接手入口见 [HANDOFF.md](HANDOFF.md)。
