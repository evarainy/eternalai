# E-Mobile 内网试点连接进程

工作台使用 `emobile-interop@0.2.8` 的两个公开入口。将本目录的 `connector.mjs` 放在内网私有运行目录，从获准的制品源把候选包解压到同目录的 `node_modules/emobile-interop`。保留版本配套 profile、消息类型目录、锁文件和依赖许可证。当前工作版制品 `emobile-interop-0.2.8-avatar.tgz` 的 SHA-256 为 `c733397211e4d0ce2e8217b31a7df2de0d555dcf20c730aec3ad8b08d1bdf7d1`。

试点使用具备 WebSocket 和 Web Crypto 的 Node，候选导入检查使用 Node 24.15.0。连接进程与工作台 API 使用同一个服务账户，Unix socket 放在该账户独享的目录。由已有服务管理器启动一份进程。连接进程和 API worker 都能访问同一路径时，两个标签的请求会落到同一个 SDK 实例。

```sh
EMOBILE_CONNECTOR_CONFIG=/srv/eternalai/private/emobile-connector.json node /srv/eternalai/private/connector.mjs
```

在工作台启动配置将 `EMOBILE_SOCKET_PATH` 指向连接进程的 `socketPath`。无此设置时工作台仅使用现有渠道。配置文件需提供四项。

| 配置 | 来源 |
| --- | --- |
| `socketPath` | 服务账户私有目录中的绝对 Unix socket 路径 |
| `sdk` | 站点根地址 `baseUrl`，以及确有需要的 SDK 连接参数。默认要求 HTTPS/WSS |
| `runtime` | 单位部署批准的 `appVersion`、`userAgent` |
| `siteModule` | 经试点维护人员核实字段后提供的站点模块绝对路径 |

本站仅旧端联系人的头像使用 SDK 的 `getContactAvatar`。0.2.8 按返回字节识别图片格式，复用媒体读取上限。按随包 `CONTACT-AVATAR-0.2.6.md` 在 `sdk` 配置部署方核准的 `avatarRedirectOrigin` 和 `avatarRedirectUserAgent`。工作台会自动读取本连接已核实可见的旧端单聊联系人头像。已映射人员沿用 Zulip 头像。群标题、群成员和文件下载按各自合同处理。

本站单聊列表可能返回以逗号连接两个人员编号的会话 ID。连接器用已核验的当前账号识别另一端，将对端人员编号传给旧端的目录取图、历史查询和单聊发送入口。单聊核身和发权检查使用同一个对端编号。历史和能用消息编号关联的本人发送回显显示在工作台所选的会话中。

仅在获准的 HTTP＋WS 内网试点中，设置固定的 HTTP `baseUrl`、完整的 WS `xmppUrl`、`allowInsecureHttp: true`、`allowInsecureWs: true` 和 `passwordLoginMode: "native"`。SDK 会比对下发消息入口和固定地址。该链路无 TLS，试点配置使用隔离环境和获准账号。

站点模块仅在连接进程内加载，按当前租户的实际响应投影所需字段。OA 账号密码由服务端在用户连接时从本人绑定读取，配置与模块中无需填写账号密码。

- `matchesOwner(client, messageUserId, { username, tenantId, directoryUserId })` 返回布尔值。消息 ID 与查询键已证实一致的站点，用同一 SDK 实例的 `directory('user', { id: messageUserId })` 核对。编号体系不一致的站点用单位已有的权威对应。缺少唯一证明时返回 `false`。
- `conversations(client, raw, tenantId)` 返回 `{ items, nextCursor }`，`contacts(client, raw, tenantId)` 返回 `items`。每项提供 `targetId`、`isGroup`、`title`、`timestamp`、`personKey`。时间为毫秒或 `null`。单聊的 `personKey` 是与工作台已验证绑定一致的目录人员键，缺少对应时为 `null`。群使用原 ID。会话游标按已经核实的服务端日期规则生成。
- 会话首次未读基线优先用站点投影的非负整数 `unread`，其次用 SDK `conversations` 或 `conversationPage` 回包中同原生路由、未删除的 `conversations[].unreadcount`。实际站点的字段和路由匹配仍需现场确认。连接器保留列表请求开始后的来信，原端聚合数与实时事件重叠时可能多计。
- `messageTime(value)` 按站点证实的单位返回毫秒或 `null`。
- `target(client, { targetId, isGroup }, tenantId)` 为首次来信中的原生路由读取当前人有权访问的联系人或群，返回同样的窄字段。收到可见旧群的消息时，同一入口也按消息的发件人 ID 查询姓名，使用返回的 `title`。试点人员详情的 `base_user_id` 和 `userlist[].userid` 均匹配原 ID 时，使用 `userlist[].name`。资料不足时返回 `null`。
- `historyFacts(client, target, page)` 返回 `{ emptyConfirmed, coversFrom }`。有对应的服务端证据时，分别确认指定会话无可见消息，或确认最新历史覆盖到某个毫秒时间。可证覆盖全部可见历史时填 `coversFrom: 0`。未确认时用 `false` / `null`。
- `resolvePerson(client, personKey, tenantId)` 可接站点权威人员目录。明确有旧账号时返回 `{ target }`，明确只有新版时返回 `{ newOnly: true }`。查询失败或无结论时保留未知状态。
- `nativeDirectTextAllowed(owner, targetId)` 只在站点已确认该本人和原生目标可由原生文字提交裁决时返回 `true`。单聊文字需要预查时调用 `directory('chatRight', { id: targetId })`，SDK 成功返回即满足数字 `errcode === 0`。单独发送群文字沿用站点的 `canSendGroup(client, targetId, tenantId)`。
- 文件和图片上传由旧端服务裁决。单聊使用已经核实的原生对端，已配置的 `canShareDirectFiles(client, owner, targetId, files)` 须允许本次附件。群聊按原群 ID 读取当前账号的 `directory('group', { groupid })`。连接器核对返回的 `groupid`、有效状态 `status === 1` 和本人仍在 `memberlist[].base_user_id` 内，用这份成员名单设置上传收件人。上传与消息提交之间名单变化会保留草稿。

旧端普通文件和图片沿原发送按钮进入传输，每次 POST 一件，工作台上限为每件原件 20 MiB、每次 10 件。图片默认使用内嵌缩略图。浏览器生成一张小缩略图，与原件在同一二进制请求中送入宿主。宿主使用 SDK 构造普通文件或图片封套，按原顺序先排队文字，再逐件上传和提交。回包中断后，同一草稿在当前连接内可以续接，结果未知的部分保留提示，继续处理其余可证尚未提交的部分。连接变化或 15 分钟后无法续查时，原操作保持待确认。

文件和图片按泛微 20260909 发行包的格式提交。XML 的 `id` 和附件的 `extra.msg_id` 共用同一 UUID，`senderid` 取当前绑定的消息账号，`receiverids` 取提交时再次核实的上传收件人。日志 `media_receipt` / `matched` 表示旧端回执与当前连接、会话和已排队的附件 ID 匹配。

组合草稿的 `media_caption` 日志中，`queued` 表示附言已入队，`receipt` 和 `message-error` 表示收到与附言 ID 匹配的原端回执或消息错误。用户正常读取原端历史时，只有同一会话里本人发出的文字 ID 与附言匹配才记 `archived`。关联只在当前连接保有该草稿记录时有效。

连接器优先采用站点的 `canSendGroup` 确认群发权。未提供时，群草稿可发送文件和图片，带文字的草稿会保留并提示。连接器从 SDK 已认证的 `getinit` 成功响应读取 `msg_info.group_chat_disabled`，按原端约定将有效 `msg_info` 里的缺省值视作 0。只有确认本站未启用群禁言时才继续。同一 HTTP 登录会话刷新消息令牌后沿用该结论，重新登录或会话结束时清除。重连后仍须重新核实本人和目标群。群详情、收件人和禁言开关的字段来自泛微 20260909 公开发行包。试点的群发权及双端实收须在获准会话验证。[泛微发行页](https://emobile.weaver.com.cn/emp/download/download.html?v=20240229)

工作台为当前账号可见的实时及历史消息提供附件入口。连接器用 SDK 的 `getChatAttachment` 取指定变体，群聊传入原群 ID，远端读取权限由 E-Mobile 裁决。按随包 `MEDIA.md` 配置本站确需的 `attachmentRedirectOrigin` 和 `attachmentRedirectUserAgent`，配置与头像读取分别管理。工作台消息行可展示原生内嵌或远端缩略图，点开原图或 PDF 预览，文件卡提供原件下载。

工作台在原消息入口启动已装配的插槽。后端根据同一人在两端的来信和历史覆盖范围确定普通草稿去向。用户从旧消息点回复时，连接进程核对该代可见的原消息和原目标。SDK 入队后，仍需通过真实收件证据确认送达。

当前待现场确认有效消息账号与目录查询键的关系、本人和联系人的唯一对应字段、会话日期字段和指定联系人历史覆盖语义。部署时另行确认真实服务基址、获准私有制品源和试点对象。通过工作台 `/messages` 验证双向单聊、原群、翻页、双标签和换号。若站点要求验证码，当前界面保留草稿并提示挑战，提交同一次挑战仍需本人认证入口接线。

### 单聊逐条已读

站点已启用原端单聊已读时，在连接进程私有配置设置 `readReceipts.enabled` 为 `true`。实时 `FW:CountMsg`、历史回执和对端历史消息中的 `extra.countids` 只更新同一连接代次、同一对端、原生消息编号匹配的本人单聊文字、图片和文件。历史补查还需在 `readReceipts.namespace` 提供本站核实的阅读名单 IQ 命名空间。每次只查本次时间线历史页已有权限的本人消息，从名单确认对端已读或未读。状态单独显示在本人发出的旧端单聊消息下方，缺少可用回执且名单无法确认时显示「阅读状态待确认」。

### 系统与协同应用通知

会话范围继续由站点模块的 `conversations` 投影决定。原生列表行 `targettype` 为 `101`、`102`、`103`、`111` 或 `112` 且与投影目标匹配时，连接器将其归为通知会话。`targettype` 为 `0` 的应用行，以及会话列表中尚未出现的新应用，分别由站点模块的 `conversations` 和 `target` 在明确核实该账号有权看到该应用时返回 `isNotification: true`。`targetId` 使用原生应用消息身份，`isGroup` 为 `false`，可选 `summary` 提供短摘要。`target` 入口可提供已确认的 `targetType`，已读到原生会话行时以该行的类型为准。

工作台把可见的通知来源汇集到只读的「系统消息」会话。历史和实时消息沿各自的原生目标读取，按时间合并，保留应用名称与通知正文。应用类型 `111` 的首屏历史为空时，连接器会用类型 `0` 补查同一个目标。只有返回可确认属于该应用的通知后，才沿这个类型继续翻页。历史暂未返回消息时，工作台可显示原端会话列表带回的最新通知摘要。正文、摘要和协同卡片以去除导航地址的文字展示，转发卡片留在原单聊或群聊。`FW:SysMsg` 属于原端客户端控制协议。试点需用获准的单聊及现有应用通知验收实时回执、名单补查、应用归属、计数和历史。站点专用计数、详情跳转与反向回执还需核实目标部署协议和操作授权。
