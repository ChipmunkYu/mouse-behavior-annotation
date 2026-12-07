# 标注网站前端（frontend）

多小鼠社会行为标注网站的前端实现：Vite + React 18 + TypeScript + React Router。
对应后端 `../backend`（FastAPI，接口见 `../backend/README.md`）。

> 当前界面与文档术语遵循[项目术语表](../项目术语表.md)；全站分类见[文档地图](../docs/README.md)。

## 功能

- **登录** `/login`：demo/demo123 开发账号提示、表单校验、错误态；登录后 token 与用户信息存入 localStorage。
- **项目列表** `/projects`：展示当前用户成员项目、`owner/admin/member` 角色和审核能力，支持创建项目及输入邀请码加入项目。创建表单复用类别方案编辑器，默认预填 RFID-CV 规范 12 类并允许编辑，但至少一个类别的名称、分组、颜色、参与对象模式及对应数量/角色完整前不能提交；创建成功后进入未锁定的项目管理页复核，永久锁定仍需 owner 另行确认。
- **视频库** `/projects/:projectId/videos`：
  - **全局上传任务管理器与上传任务栏**：上传面板只创建任务；任务由登录后全局布局持有，在同一 SPA 会话内关闭面板、切换页面或跨项目导航时继续运行。首个及后续新任务入队时，常驻上传任务栏都会自动展开；用户可手动收起，并通过顶栏带活跃/失败数量的明显入口重新展开。任务栏持续展示文件或批次名、项目、具体阶段、真实总进度、错误和取消清理状态；全局最多 2 个任务并发。排队/运行任务可直接取消，失败任务的操作随真实清理状态变化（见下条），成功任务可单项确认或一键确认；正常退出登录先中止请求并清理未完成批次。桌面固定右下，窄屏为底部全宽可滚动区域。刷新、关闭标签页、跨设备恢复及断点续传不在范围内。
  - **失败详情与清理**：单项失败仍先 GET 核实批次，再受保护清理本项并继续后项；成功或 processing 批次不删除，状态查询不确定时保留批次，401 处理不变。清理成功/确认 404 后设置 `batchCleaned=true` 并清空 batchId，显示「该失败项已清理，可重试」，不显示取消按钮，重试直接新建批次；清理失败保留 batchId 并提示清理待重试，重试仍先 GET，避免误删已成功数据。未创建服务端批次就失败的任务可重试或「移除本地任务」，移除不发服务端请求。失败名称汇总保留。JSON 与 multipart 均保留 ApiError 原始 detail；上传任务只展示 `code/message/msg/path/field/loc` 和嵌套 `validation_errors/detail` 的白名单诊断，兼容字符串/数组/对象，隐藏绝对路径，不展开 input/context 等任意对象；依赖类错误提示联系管理员修复环境，未知结构安全兜底。后端新增依赖错误应继续提供稳定 `detail.code/message`，不要求前端同步生成特定 code 枚举。
  - **三文件导入批次**（主操作）：每个任务独占服务端批次，固定按 `tracks → metadata → video` 上传后校验；总进度按三文件字节计算。取消即调用批次删除清理，401 时本地任务停止并由后端 24 小时未活动回收兜底。视频可先完成入库，结构化数据配对通过后启用 track 功能。已有视频支持补传/替换检测结果。
  - 保留单视频上传 `POST /api/projects/:projectId/videos/upload`（multipart field `file`，Bearer）。
    - 支持 mp4 / mov / avi / mkv / webm / m4v / wmv / mpeg / mpg；不设前端大小上限，实际受服务器磁盘空间约束。
    - XMLHttpRequest 真实上传进度（百分比 + 已传/总大小）、可取消（`xhr.abort`）；401 行为与全局 client 一致。
    - 状态：排队 → 上传中（进度条）→ 成功 / 失败；取消后任务移除。成功会刷新对应项目视频列表，并在上传任务栏中保留至用户确认。
    - 失败友好提示：507 磁盘不足有专属文案，其余提取后端 `detail`（403/404/409/422 附带补充说明）。
    - 201 返回 Video；不兼容格式后端可能返回 `status = "needs_transcode"` —— 卡片明确标注「已上传，待转码，当前浏览器可能无法播放」，不提供进入标注，仅可查看元数据。
  - 搜索 + 视频工作流状态筛选；筛选字段严格为 `workflow_status`，不是媒体 `status` 或单条 `Annotation.review_status`。列表卡片显示时长 / 帧率 / 分辨率 / 媒体状态徽标与审核工作流状态（`workflow_status` + 修订号 + 提交/通过时间）。
  - 分工提供“我的任务 / 待领取 / 全部”三视图；“待领取”固定只显示未分配 `draft`，页签使用 `claimable`“可领取数”，与管理统计的全部未分配 `unassigned` 区分。项目成员可单个或批量自领待领取视频，当前负责人可在“我的任务”释放 draft 视频，owner/admin 可按负责人筛选并事务批量分配、改派或清空。
  - owner/admin 在三个视图均可通过 checkbox、场景全选标签和桌面框选管理可分配/改派卡片；member 与 `member + can_review` 仅在“待领取”启用选择，全选入口替换为“每批数量 + 批量选中”，规则见[批量领取说明第9节](../docs/设计/视频列表批量领取与入口精简改动说明.md#9-2026-12-07决策与实现待领取定量批量选中)。批量栏只提供“领取所选”和“取消选择”，不显示负责人管理能力。普通单击替换选择，Shift 追加，Ctrl/Cmd 切换，checkbox 逐项切换，并支持 Esc 取消和边缘自动滚动。
  - 视频卡片仅“我的任务”显示“进入标注”，并按条件显示“释放”；“待领取”只显示“领取任务”；“全部”不显示分工或标注主操作，仅提供独立原始视频预览，包括未分工视频。选中卡片只保留左上 checkbox 勾、边框和浅背景，不显示第二个生成勾。
  - 粗指针或 `≤760px` 关闭框选和卡片单击选择，保留 checkbox 与对应角色的选择工具；触屏关键目标扩大。工具栏、两类批量栏和管理员全选短标签防内部换行，长用户名省略、文件名保持两行截断，中窄屏允许按逻辑顺序换行或堆叠。
  - 单视频上传和三文件导入完成时，owner/admin 可从精简负责人目录选择负责人；不选择则进入未分配状态。
  - **批次 4**：approved 卡片额外显示一行「片段生成概要」（就绪 x/y / 处理中 / 失败），仅挂载时拉取一次，不做每卡高频轮询；详情进入审核 / 标注页查看。
  - **审核入口**：owner/admin 或 `can_review=true` 的 member 显示「✓ 审核工作台」入口。
  - **独立视频预览**：视频卡片预览不依赖全局上传任务或上传任务栏状态；展示源由后端统一资源选择器决定。
  - **开发用**：页面底部折叠区可录入 Mock 视频元数据（不经过真实上传，仅本地调试，不抢主操作）。
- **标注工作台** `/projects/:projectId/annotate/:videoId`：
  - **启发式结果判断**：按视频来源自动进入判断面板，不提供人工/启发式切换，不展示原始建议。沿用人工页 `annotate-body/main/side` 布局：桌面左侧视频、右侧独立滚动工作栏，右栏顶部沿用 `workspace-tabs`，默认「行为信息」（类别、参与鼠、角色、保存状态），切到「Track 修正」才挂载共享 ID 修正控件与预览/确认/撤销；两面板互斥，切换保留草稿，窄屏才上下堆叠。默认通过现有 `DetectionOverlay` 加载并叠加当前帧所有鼠框，参与选择只高亮、不裁掉其他鼠；播放器挂载后才启动共享媒体加载。前一帧/后一帧在左主区靠左，「通过 / 不可用」在同一行靠右，窄屏换行。判断页「通过」保存当前合法类别/参与关系，再用保存返回的 CAS 提交复核，绝非最终 approved；失败保留选择，写操作防重入，终态只读。
  - **启发式复核唯一决策区**：视频控制行右侧只提供一组「通过 / 不可用 / 退回」，意见输入就在其下方，退回原因必填；复用 ConfirmDialog 确认。通过/退回先以当前快照及 decision revision 保存唯一行为的裁决，再用返回的 revision 调用现有 `POST .../review` 最终发布 approved/rejected；不可用直接调用同一 review API 的 `result=unusable`，不撤回、不伪造单条退回，不进入导出。动作前重查快照 CAS，有未保存编辑/身份预览、忙态或终态时禁用；冲突只刷新、不自动重试，部分请求成功不假报最终结果。左栏只保留导航/状态/历史，不显示原视频发布控件或第二套行为决定列表；右栏只编辑行为/Track，在行为信息内「保存修改并刷新快照」。manual 审核原左栏发布与右侧逐条裁决均不变。需使用支持 `ReviewCreate.result=unusable` 的配套后端，生成类型来自当前 OpenAPI。
  - 人工与启发式共用 `components/AnnotationTrackPanels.tsx` 的参与对象、角色槽位和 track 修正布局、`useRoleAssignment` 的角色解锁/容量/跨角色确认/移除待分配逻辑，以及 `identityEditPreview` 的身份预检与冲突拦截；判断页保留既有 identity API/CAS 和歧义参与关系显式确认，不开放新增行为、起止编辑、crop、抑制或人工页快捷键。
  - 视频播放使用共享完整下载契约：带 Bearer 发起完整 GET，流式读取响应并显示真实下载进度，完整累积 Blob 后创建 object URL；无文件时显示空态。
  - OverlayLayer 按当前帧显示 YOLO 检测框与修正后 track ID，并可切换关键点和骨架；叠加坐标随播放器缩放映射。
  - 点击检测框或 track ID 列表选择参与对象，按对象数量范围保存到行为标注 `mouse_ids`；没有 detection import 时仍可创建 `needs_mouse_ids` 草稿，前端省略 `mouse_ids` 和检测结果导入/track 修正修订，导入后补选，补齐前不能提交审核或进入正式导出。
  - track 修正模式支持 Split、Merge 和“忽略整个 track”。当前页面会话内可按实际完成顺序统一撤销具有可靠操作 ID 的三类操作；刷新后不恢复统一历史。整轨 suppression 通过 `GET .../detection-suppressions` 加载当前 active import 未撤销项，刷新后仍可通过记录旁入口单独撤销；旧 import 项不展示且撤销返回 409。`mouse_ids` 是语义与目标种类无关的历史兼容字段名。整轨忽略属于检测抑制，原始检测保持不可变；当前不提供单框创建能力，历史 `scope=detection` 仅兼容。
  - 行为类别按 `group` 动态分组展示（绝不硬编码类别），类别颜色仅用于区分。
  - 选择类别后按 **S** / 按钮设起点，**D** / 按钮设终点并 POST 保存。
  - **Space** 播放/暂停，**←/→** 步进一帧（输入框聚焦时不触发）。
  - 时间轴按 duration 显示彩色标注区间，点击 / 键盘可跳转。
  - 行为标注列表支持 PATCH 类别/时间、DELETE 删除；行为行精简为仅行为身份（类别、时间、参与对象），不再渲染帧号 / 标注者 / 可信度 / 审核状态元数据，也不用彩色底色强调已通过 / 需修改状态；「编辑 / 删除」为显眼且可访问的原生按钮，仅保留角色待补全 / Track 失效等待处理提示。
  - **直接编辑现有行为标注**（含退回后修改）：进入编辑时类别、起止帧与参与对象同步到共享编辑状态，类别数字键、S/D、参与对象键盘选择（T / ↑ / ↓ / Enter）、Space 与 ←/→ 传输控制继续生效；Ctrl+Enter 与「保存编辑 [Ctrl+Enter]」按钮 PATCH 保存当前标注，而不是新建草稿。输入框聚焦保护与 Esc 取消编辑不变，Delete / Ctrl+Z / ? 及裸 Tab 模式切换在编辑态不触发；已通过并锁定的行为标注仍不可编辑，切换视频仍走确认。
  - 标注页不再提供单视频“导出 JSON”下载按钮；legacy `GET .../annotations/export`、前端 API wrapper 与类型继续保留以兼容既有调用，但不替代正式项目 ZIP 导出页。
  - 保存中 / 已保存 / 失败状态提示。
  - **批次 3 审核工作流**：顶部清晰显示视频工作流状态与行为标注版本（草稿 / 待审核 / 已通过 / 已退回，即 `draft/submitted/approved/rejected`，以及提交/通过时间）；`draft/rejected` 可「提交审核」（至少一条标注、有 detection import、无 `needs_mouse_ids`，有确认），`submitted` 显示「等待审核」，`approved` 显示「已通过」。最近一次审核结果为退回，且视频为 `rejected` 或开始修改后变回 `draft` 时，标注工作台主区播放器之前的退回面板持续展示该次退回意见、审核人和时间；正文超出固定可读高度时仅在面板内纵向滚动，重新提交为 `submitted`、通过或后续审核已覆盖该退回结果时隐藏。单条行为标注的 `review_status` 是独立的 `pending/approved/rejected`，不得与视频工作流混用。标注 CRUD 的非草稿失效与 track 修正的细粒度失效范围不同：track 修正后全部 Annotation 被重校验，有效项推进修订，无效项 `needs_mouse_ids`；仅实际受影响的 approved 单条标注改 pending，视频仅在 submitted/approved 时退回 draft，不声称全部审核状态重置。
  - **退回意见 / 退回行为面板**：面板回到 `annotate-main` 常规文档流、固定位于播放器之前，具有固定可见高度且仅面板体内部纵向滚动，不覆盖视频、时间轴与主控件，窄屏随主区堆叠；它不再是右侧侧栏，`annotate-side` 不承载该面板。存在逐条 `feedback_items` 时以「退回行为」列出每条退回时的版本、当前快照、`comparison` 对照标签、审核人和时间；无逐条记录时回退展示最近一次视频退回意见。面板只有两个用户操作：点击条目（原生 button）用该条退回行为替换当前唯一选中，选中对应实时行为并把播放头跳到其起点、时间轴同步高亮，行为列表与时间轴因此至多一个选中行为；行为已删除时不改变当前选中，仅提示无法定位、不选中幽灵 ID；以及「标记已修改」。标记是独立于 `comparison=modified` 的人工标记（界面文案分别为「标记已修改」与对照标签「已修改」），任意可访问该视频的 active 项目成员均可标记；标记幂等并保留首次标记时间，不改变提交门禁。标记后条目乐观地按「未标记在前、已标记在后（组内按标记时间）」下沉到列表底部，失败回滚本地乐观标记。定位不自动进入编辑。
  - **批次 4 媒体状态**：approved 视频在侧栏只读展示「媒体片段生成」面板（总数/就绪/处理中/待处理/失败、aria 进度条、最近任务状态；无生成 / 重试按钮），仅在任务进行中轮询，任务落定或离开页面即停止。
- **审核工作台** `/projects/:projectId/review`：
  - 桌面端为三列审核台：窄左栏放视频导航与视频级裁决，中间固定播放器和时间轴，右栏在视频旁独立纵向滚动完整行为列表与单条意见；任何意见输入都不会覆盖播放器。
  - 左栏顶部在「待审核队列 / 查找历史/复核视频」间切换；历史/复核列表使用 `view=all` 保留 approved、rejected 以及当前投影为 draft 的 withdrawn 提交，并支持文件名查找。顶部不再重复提供视频下拉框。窄桌面保持播放器与右侧行为列表并排并把左栏移到上方，移动端视频导航为抽屉、行为列表堆叠展示。
  - 意见输入 + 「通过 / 退回」（退回须填意见，均有确认）；审核历史默认折叠。审核页不展示或轮询视频片段生成状态，但审核通过后后台生成能力保持不变。
  - 键盘可用：Space 播放/暂停、←/→ 步进一帧（输入框聚焦时不触发）。
  - 审核时只读展示 `mouse_ids`、修正后叠加层及 annotation/detection import/identity 三类修订，避免审核旧身份结果。
  - owner/admin 和具备审核能力的 member 可裁决，允许审核自己负责或参与标注的视频。
- **片段库** `/projects/:projectId/clips`（**批次 5**，全部项目成员可见）：
  - 数据来自 `GET /api/projects/:pid/clips`（分页 + 类别/视频筛选 + 关键词搜索）与 `GET /api/projects/:pid/clips/categories`（类别计数 chips）；库内仅含「标注 approved 且视频 approved」的有效片段。
  - **类别计数 chips 筛选**（全部 + 各类别计数，颜色来自类别 API）+ **搜索框**（按文件名 / 类别名，服务端过滤，300ms 防抖，输入限长 128 与后端一致）+ **视频选择器**；分页固定 20 条/页，筛选 / 搜索变化自动回到第 1 页，页码超出实际页数时自动回落。
  - **顶部共享预览区**：点击片段后通过共享完整 GET/Blob 能力加载，跳转到片段 `start_time`，播放范围限制在 `[start_time, end_time]`（到点自动暂停并提示）；一次只播放一个，绝不批量预加载视频。切换片段会终止旧媒体世代并撤销旧 object URL。范围条高亮片段区间，点击 / 键盘（←/→）自由跳转。
  - **「跳转到标注」**回 `/projects/:pid/annotate/:vid?t=start`，标注工作台读取 `?t=` 自动定位播放头。
  - 片段卡片：仅在 `clip_id` 存在且 `media_status=ready` 时经 `/api/projects/{pid}/clips/{clipId}/thumbnail` 以 Bearer 拉取缩略图；失败时回退 SVG 占位。卡片身份使用服务端不透明 `item_key`，生成状态完全由 `media_status` 驱动，不读取磁盘路径。
  - **轮询**：仅当当前页存在「待生成」片段时每 5s 静默刷新（不闪 loading），任务落定或离开页面 / 切换筛选即停止。
  - 空态（暂无片段 / 筛选无结果）、加载、错误态齐全；卡片为按钮（Enter / Space 选择预览），全部控件原生可聚焦。
- **导出** `/projects/:projectId/export`（**批次 6**，owner / admin 可见）：
  - **统计摘要**：可导出总数（审核通过行为标注）/ 就绪视频片段 / 缺失视频片段 + 就绪进度条（aria progressbar）；缺失明细显示类别、视频文件名和标注 ID。导出页面本身只创建并监控后台任务，不同步调用 ffmpeg；项目导出 worker 会在打包前尝试补生成缺失的已通过视频片段，任一补生成失败则不发布 ZIP。
  - **导出范围**：按类别多选 chips（复用 `GET .../clips/categories` 计数 + `GET .../categories` 取色；「全部」= 不传 `category_ids`）；「开始导出 ZIP」按钮仅 owner / admin 可见，非导出角色显示角色提示。
  - **导出内容预览**：按冻结类别展示每个 `SubmissionAnnotation` 的独立目录；目录固定为 `clip.mp4`、`annotation.json`、`tracks.json`、`metadata.json`，不展示或生成集中索引、manifest 或 `corrected_tracks/`。预览不声称任务已执行。
  - **导出任务**：`POST /api/projects/:pid/export`（body `{category_ids?:number[]}`）发起后轮询 `GET /api/projects/:pid/export/status`（与媒体面板同规则：仅任务进行中每 4s 轮询，落定 / 离开页面即停止）；处理中显示 Job 进度与状态（排队 / 处理中 / 已完成 / 失败 / 已取消），成功提供「下载导出 ZIP」+ 7 天保留提醒（`expires_at` 存在时显示具体保留截止时间），409 冲突提示「上一个导出仍在进行中」。
  - **下载**：`GET /api/projects/:pid/export/download` 与视频流同理用带 Bearer 的请求拉取 blob，文件名以 Content-Disposition 为准（缺失时回退 `project-{pid}-export.zip`），下载时提示文件名与有效期。
  - 1366×768 双列布局（统计 / 范围 / 任务 | 内容预览），窄屏自动堆叠为单列。
- **项目管理** `/projects/:projectId/manage`：owner 可复核创建时原子保存的完整类别方案并另行永久锁定；类别方案 GET/PUT/lock/audit 为 active owner-only。owner/admin 另可管理非 owner 成员的 `admin/member` 角色和 member 审核能力，查看/复制/重置项目邀请码，并查看项目及逐负责人的分工统计；仍负责视频的成员须先改派或清空才能移除。页面另含「行为统计表」（每个行为类别一行：已通过 / 待审核 / 退回 / 可能总数，来自 `GET .../behavior-stats`，含零值类别，失败只影响该区块）；行为统计表、项目邀请码、成员表、类别方案、方案历史均可折叠并用 localStorage 记住开合状态；统计仅在挂载、标签页重新可见 / 窗口重新获得焦点或点击「刷新」时手动拉取，不做定时轮询。行为统计表标题栏在「刷新」按钮左侧显示「当前结果统计截至 YYYY-MM-DD HH:mm」（北京时间，UTC+8，与机器时区无关）。
- **项目内导航**：视频库 / 片段库 / 审核 / 导出 / 项目管理；审核入口按有效审核能力显示，导出和项目管理仅 owner/admin，片段库全员可见。
- **鉴权**：ProtectedRoute 路由守卫；任一 API 返回 401 自动清除登录态并回到登录页。

## 技术要点

- 无额外状态管理库与 UI 框架，仅 React 内置能力。
- 四个视频入口（视频库预览、片段库、审核工作台、标注工作台）共用媒体能力层：完整认证 GET → 流式进度 → 完整 Blob → `URL.createObjectURL()`；存在 `Content-Length` 时显示确定进度，否则显示实际已加载字节和不确定进度，不存在页面级原生 Range 开关或独立播放分支。
- 媒体能力统一处理四入口的加载世代、AbortController、晚到响应屏蔽和 object URL 回收。后端代理 pending/failed 的 409 由共享层统一转成可操作状态。
- `DISPLAY_PROXIES_ENABLED` 是后端唯一源选择开关：false 时后端返回原片，true 时严格只返回 ready 代理；前端不实现 fallback。片段、Submission 与导出是否读取原片属于后端业务权威契约，不由播放器决定。
- API 封装与类型集中在 `src/api/`：后端提交 `backend/openapi.json`，`openapi-typescript` 生成 `generated/schema.d.ts`；`types.ts` 只保留生成类型别名和纯前端组合类型，关键请求函数直接绑定 generated operation。`client.ts` 继续统一 fetch + Bearer + 401 和友好错误处理。
- 导出页面 `src/pages/ExportPage.tsx`：统计摘要 + 类别多选范围 + 独立四文件目录预览 + 任务轮询（仅导出中轮询，组件卸载即清理）与下载（blob object URL 延迟回收）。
- 片段库页面 `src/pages/ClipsPage.tsx`：预览区接入共享媒体能力，缩略图仍经 `fetchClipThumbnailUrl`（Bearer blob，失败回退占位）；轮询仅在有「待生成」片段时进行，组件卸载即清理。
- 媒体状态面板 `src/components/MediaStatusPanel.tsx`：完整面板（审核 / 标注工作台共用，`retryable` 控制是否可重试）与行内概要（视频库卡片，一次性拉取）；轮询仅在有未完成任务时进行，组件卸载即清理。
- 文件上传走 `client.ts` 的 `uploadFile`（XMLHttpRequest，支持进度/取消/507 文案）；`src/upload/` 的全局管理器负责 2 任务并发调度、跨项目生命周期、上传任务栏、重试、确认、取消和退出清理，页面不持有请求生命周期。
- 视频库框选状态机集中在 `src/hooks/useVideoMarqueeSelection.ts`，处理阈值、中心点命中、组合键集合、pointer capture、自动滚动、Esc/取消清理及设备降级；页面负责可选资格、筛选后选择清理和 aria-live 反馈。
- 认证上下文在 `src/auth/`（AuthContext / ProtectedRoute / storage / 401 事件及 logout 协调器）。
- 确认对话框：`src/components/ConfirmDialog.tsx` 的 `useConfirm()`（键盘可达，Esc / 遮罩取消，焦点归还）。
- 时间轴：共享组件 `src/components/Timeline.tsx`（标注 / 审核共用，含键盘 ←/→）。
- 深浅中性色 + 紧凑桌面布局，窄屏自动堆叠；类别颜色只用于行为区分。
- 上传面板与卡片元数据折叠区均使用原生可键盘操作元素（button / details / summary）。

## 快速开始

```bash
cd frontend
npm install

# 按需覆盖后端地址（默认 http://localhost:8000/api）
copy .env.example .env

# 开发（默认 http://localhost:5173，已在后端 CORS 白名单内）
npm run dev

# 生产构建
npm run api:check
npm run typecheck
npm run build
npm run preview

# 后端契约变更后更新生成类型
npm run api:generate

# 单元测试
npm test -- --run
```

四入口共享完整 Blob 下载已包含在已推送的最终服务器候选 `ba99fc9cae6acb90e94e7d1bdbe0428f5839f4d2` 中，但尚未部署或上线。Node 22 测试暴露的 Blob 测试可移植性问题已由 `0c01101` 修复，服务器前端 `15 passed` 及 `api:check`、typecheck、build 均通过。FFmpeg/ffprobe 4.4.2 的 3 秒短样本代理闭环已通过；秋采长视频及时间轴、真实 ENOSPC、并发 CPU/内存/I/O、Chrome/Edge/Firefox 目标大 Blob 和生产维护窗口演练仍是上线门禁。

## 目录结构

```
frontend/
├── index.html
├── package.json / package-lock.json
├── vite.config.ts
├── tsconfig.json / tsconfig.app.json / tsconfig.node.json
├── .env.example / .gitignore
├── README.md
└── src/
    ├── main.tsx / App.tsx / vite-env.d.ts
 ├── api/ # client.ts（fetch + XHR 上传封装）+ index.ts（接口）+ types.ts（类型）
 ├── auth/ # AuthContext / ProtectedRoute / storage / 401 事件
 ├── hooks/ # useVideoMarqueeSelection 视频库桌面框选状态机
 ├── components/ # AppLayout（顶栏 + 项目导航 + 上传任务栏）/ ui.tsx（徽标、空态、卡片等）/ VideoUploadPanel / Timeline / ConfirmDialog / MediaStatusPanel
 ├── upload/ # 全局上传任务模型、2 并发调度、执行状态机与 UploadTaskTray
 ├── pages/ # LoginPage / ProjectsPage / VideosPage / ProjectManagementPage / AnnotatePage / ReviewPage / ClipsPage / ExportPage
    ├── styles/global.css
    └── utils/format.ts # 时间/帧/文件大小格式化
```

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `VITE_API_BASE` | `http://localhost:8000/api` | 后端 API 根地址 |

视频展示源不由 Vite 环境变量选择；统一由后端 `DISPLAY_PROXIES_ENABLED` 在运行时决定。
