# 更新日志

本文件记录 Ya-TG 的每个正式版本。版本标签遵循 `vX.Y.Z`，每个版本都会同步发布到：
- GitHub Releases：`https://github.com/Abson2/ya-tg/releases`
- DockerHub：`abson2/ya-tg:vX.Y.Z`

> 文档分工：`README.md` 只讲功能、部署与使用；逐版本的变更与修复细节统一写在这里，不写进 README。

## v2.1.89 (2026-12-19)

> 本版治**分享中心调度每 5 秒一轮烧满 1 核 + skipped 任务持续产生**（2026-12-19
> 线上真机：`skipped: maximum number of running instances reached` 刷屏、CPU 100%）。
> 之前是在容器里手工把周期改成 60 秒并删了 19.1 万条 skipped —— 改的是容器可写层，
> 重建即丢，本版把根治落回源码并随镜像发布。

### 一、根因（线上实测 2026-12-19）
1. **周期硬编码 5 秒**：`main.py` lifespan 里
   `scheduler.add_job(_job_share_center, "interval", seconds=5, ...)`。而分享中心单轮
   含建分享/提交等联网操作，耗时远超 5 秒（整轮硬上限 180 秒）→ 每 5 秒被 APScheduler
   判一次「上一轮还在跑，本轮跳过」并空烧 CPU。容器内改 60 秒后日志立刻干净、
   CPU 回落到 2.8%–30.9%。
2. **skipped 的残余产生源（19.1 万条的凑数机制）**：plan 侧 `_SlotIndex` 与 dispatch
   侧「已 sent = 永不重发」判据不同源：
   - plan 判「旧队列 sent 但分享已失效 / 有作废记录」→ 名额空闲 → revive 建新任务；
   - dispatch 判「旧队列 sent 且无 v2 失效证据」→ skip（v2.1.6 泰迪熊2防双推红线）；
   - skipped 不占名额、不进 `ACTIVE_TASK_STATUS` → 下一轮 plan 又建一条 → 永不收敛，
     每周期 1 条 skipped，5 秒一轮即一天 1.7 万条。
   另外 v2.1.86 的「失效证据」只认 `published + 链接失效`，用户点「取消任务 / 清理任务 /
   无效推送」产生的 `cancelled / cleaned / invalid` 一律不认 —— 取消和清理同样会空转。

### 二、修法
1. **周期可配 + 热更新**（默认 60 秒，下限 10 秒）：
   - `runtime_config.DEFAULTS` 新增 `share_center_interval_seconds`（默认 `60`）；
   - 新增 `_share_center_trigger(db)` / `_schedule_share_center_job(trigger)`（`replace_existing=True`，
     同 `_schedule_queue_worker` 范式），lifespan 不再硬编码 `seconds=5`；
   - `/api/queue/schedule` GET 增返回 `sc_interval_seconds` / 默认值与下限；
     POST 增可选字段 `sc_interval_seconds`（不传=不改，兼容旧调用方），保存即热更新；
   - 设置页「推送调度」卡片新增「分享中心每 N 秒」输入框（默认 60、最小 10）。
2. **判据同源（skipped 空转闭环）**：
   - `_legacy_sent_blocked_pairs(db)`：批量算出「旧队列 `status='sent'` 且无 v2 失效证据」
     的 `(work_key, chat_id)`，`_SlotIndex` 判 `SLOT_VALID`（名额占用）—— plan 不再为
     注定被 skip 的组合建任务；
   - `_work_has_invalid_share_evidence` 把用户主动作废三态 `VOID_TASK_STATUSES`
     （`cancelled` / `cleaned` / `invalid`）纳入证据：取消任务 / 清理任务后 dispatch
     放行重推（与 `_SlotIndex` 四态判定同源），不再 plan 放、dispatch 拦。
   - 红线不变：**没有任何 v2 任务**的老库作品（只有旧系统 sent 行）不算失效证据，
     照旧不自动重推（泰迪熊2双推红线）；需要时走手动推送（端点会先重置旧队列行）。

### 三、口径变化（如实说明）
- 旧链（只有 `push_queue sent`、无任何 v2 任务）的作品，在分享标记已失效时此前每 5 秒
  建一条任务再被 skip（实际从未重推）；现在 plan 直接判名额占用，**实际推送行为不变，
  只是不再空转**。`tests/test_v2116_queue_reset.py` 对应 4 条用例按统一口径更新
  （新增一条 v2 作废证据后照样可 revive 的正向用例）；`tests/test_v2125` 排期预测用例
  去掉构造用的 sent 行（该组合不再是可排期候选）。
- 有 v2 作废记录的作品（取消/清理/无效推送）恢复「可重排」的真实生效路径。

### 四、验证
- 新增 `tests/test_v2189_share_center_interval_and_skip_loop.py` 15 项：默认 60 / 读数 /
  下限夹逼 / 非法回落 / 源码无硬编码 / 热更新同 job_id / 保存生效 / 不传不改 / 前端字段；
  blocked_pairs 四态、`_SlotIndex` 拦截 revive 空转、反证关掉即退回 `SLOT_INVALID`→revive、
  有失效证据仍可 revive。
- 相关回归 120 passed；全量 pytest **2735 passed, 14 warnings**（v2.1.88 为 2719，
  本版 +16；14 warnings 为既有 AsyncMock 警告）。
- 前端 `npm run build` 通过。

### 五、部署与回滚
- 升级：`IMAGE_TAG=v2.1.89` 重建容器。回滚 `IMAGE_TAG=v2.1.88`。
- 升级后验证：容器日志不再出现 `maximum number of running instances reached`、
  `share_center` 单轮耗时 < 60 秒；「分享中心任务」不再按周期新增 skipped；CPU 回落。
- 已堆积的 skipped 历史行不随本版自动清（只归档不物理删的口径不变，需要时用「批量清理」）。

## v2.1.88 (2026-12-12)

> 本版治**刷新/进页面要很久才出数据**（2026-12-12 线上首屏实测）。前端首屏逻辑
> 已在 v2.1.59/60 做过渐进赋值 + 关键接口优先 + idle 补，本次瓶颈全在后端两个聚合接口。

### 一、线上实测（2026-12-12 容器内 handler 逐项计时）
- 首屏 8 个 GET：`overview` 46ms、`scan-task` 3ms、`resources` 5ms、
  `library/series` **1588ms**、`review` 3ms、`queue` 6ms、templates <1ms —— 只有 library/series 重。
- 分享中心 `api_overview` **3649ms**：分段为 `ensure_defaults` 535ms、
  `_aggregate_trend` **2649ms**、`_aggregate_share_stats` 37ms、其余 <70ms。

### 二、两处根因与修法（同源病根：全表实体化后在 Python 里过滤）
1. **library/series**（`main.py`）：v2 分享角标预加载 `select(SCPublishTask)` 全表拉回，
   真机 108469 行中 106240 行 skipped（12-09 死循环产物）对「已建链/已推送」判定零贡献。
   修法：把同一判据（有 active 链接 OR published）下推到 SQL WHERE，108469 → 2001 行；
   Python 二次判据原样保留。**实测数据源 541ms → 62ms**。
2. **`_aggregate_trend`**（`share_center_v2.py`）：`select(SCPublishTask)` 全表实体化再逐行看
   status，而趋势只要 published/failed 两态 + 4 个时间列（返回体才 1.4 KB）。
   修法：status 过滤 + 4 列投影下推到 SQL，不再建 ORM 实体；分桶口径（时区 / day 视窗 /
   moment 三字段 fallback）逐字不变。**实测数据源 3228ms → 48ms**（108545 → 1685 行）。

### 三、口径不变
- 两处都保留原 Python 判据作二次确认（防脏值），结果逐字一致，不编造、不漏算。
- `ensure_defaults`（535ms）是幂等初始化、有写库副作用、调度 job 也依赖，本版不动。
- 前端未改：v2.1.59/60 的渐进赋值/立即放行/关键接口优先已到位，慢的是后端聚合本身。

### 四、验证
- 新增 `tests/test_v2188_first_paint.py` 3 项 + `tests/test_v2188_trend_perf.py` 2 项：
  有效任务不被 SQL 过滤误伤、海量 skipped 不污染角标、趋势只算两态、源码级锁过滤下推。
- 相关回归（资源库角标/分类、趋势时区、分享中心总览）68 + 43 passed；
- 全量 pytest **2719 passed, 14 warnings**（v2.1.87 为 2714，本版 +5）；前端 `npm run build` 通过。
  14 warnings 为既有 AsyncMock 警告，与本版无关。

### 五、部署与回滚
- 升级：`IMAGE_TAG=v2.1.88` 重建容器。回滚 `IMAGE_TAG=v2.1.87`。
- 升级后验证：刷新/登录进页面作品墙与分享中心概览明显变快；角标（已分享/已推送）与趋势曲线
  数值与升级前一致（口径不变）；无需数据迁移。

## v2.1.87 (2026-12-12)

> 本版修**纯数字片名（《12 12 12》）英文名永远为空、B 库文件名留中文**的问题
> （2026-12-12 线上排查：全库 787 部，仅此 1 部 `english_title` 双空）。

### 一、线上根因（2026-12-12 容器内只读实测 + 代码）
- 作品 `12 12 12 (2026) {tmdb-254630}`（mirror_media id=784）：`tmdb_id=None`、
  `english_title=''`、`english_source=''`、`status=synced`；6 个集文件已同步到 B 库
  （`target_file_id` 有值）但 `target_name=''`、`rename_status=''`——未改名。
- TMDB 官方片名本身就是纯数字 `12 12 12`（[themoviedb.org/tv/254630](https://www.themoviedb.org/tv/254630)，
  en-US name/original_name 均无拉丁字母）；`resources.original_title='12 12 12'`。
- 三层翻译全落空：① `tmdb.english_title()` 要求 `re.search([A-Za-z])` → 纯数字返回空；
  ② `sanitize_english_title('12 12 12')` 同样因不含字母返回空，resource 路径也用不上；
  ③ `pinyin_title()` 首句 `if not _CN.search(text): return ''` —— 纯数字无中文直接空。
  → `eng=''`，命中 `_resolve_english_title` 的 `if not eng: untranslated += 1; continue`，跳过改名。
- 性质：不是误判，是「英文名必须含拉丁字母」清洗口径 + 「拼音兜底只认中文」在纯数字片名上留的空档。

### 二、修法（`file_naming.py` + `mirror.py`）
1. 新增零依赖 `digit_words_title()`：仅当片名**不含中文、不含字母、但含数字**时，
   逐数字 token 转英文数词（`12 12 12` → `Twelve Twelve Twelve`，`2026` → `Two Thousand Twenty-Six`）。
   支持 0–999,999,999,999（thousand/million/billion 分段），中文片名/含字母片名一律拒绝进入，
   混进不可读符号则放弃不猜。
2. `_resolve_english_title` 追加最后一层兜底：TMDB → AI → 拼音 → **数词**，
   命中记 `english_source='digits'`；零网络、仅纯数字片名触发，其它作品零影响（缓存命中即返回）。

### 三、验证
- 新增 `tests/test_v2187_digit_title.py` 9 项：数词转换逐态、过 sanitize、中文/含字母/混合符号反证、
  旧逻辑对纯数字必为空的对照、改名链路真实替换、端到端走 digits 分支、源码级接线锁。
- 相关回归（英文名/改名/推送门禁）27 passed；全量 pytest **2714 passed, 14 warnings**
  （v2.1.86 为 2705，本版 +9）；14 warnings 为既有 AsyncMock 警告，与本版无关。

### 四、部署与自愈
- 升级：`IMAGE_TAG=v2.1.87` 重建容器。回滚 `IMAGE_TAG=v2.1.86`。
- **存量这一部需手动触发一次**：点「镜像同步 → 重新解析英文名并改名」（`force=true`），
  清掉空的 `english_title` 缓存重跑，即可落到 `Twelve Twelve Twelve` 并把 B 库文件名改成英文。
  不重新复制、不动 A 库。
- 无需数据迁移；不影响其它 786 部作品（已有英文名走缓存）。

## v2.1.86 (2026-12-09)

> 本版治**失效回池作品每 5 秒 revive→skip 空转死循环**（2026-12-09 线上事故：
> 全天 31096 条 skipped、0 发布，全卡在仙逆 / 大主宰两部，CPU 61% 单飞锁卡死）。
> 不物理删除任何数据：skipped 本就是归档终态，4 条假可推清单项由新代码走重推闭环自愈。

### 一、线上根因（2026-12-09 容器内只读实测）
- 今日 `sc_publish_tasks` 31096 条 100% 是 `skipped`（error 全为
  「该资源在此渠道已推送过，跳过重复投递」），0 条 `published`；
  集中在 4 条 11-28 老清单项：仙逆 869/870、大主宰 855/856（各 ~7774 条跳过）。
- 两部作品的 first 来源 `published` 任务 link_state 全是 `cleaned` / `inactive`
  （v2.1.80 链接失效检测 / B 库删除事件标的）。
- 根因是两条口径打架：
  - plan 侧 `_SlotIndex.state()` 见 `published + link ∈ INVALID_LINK_STATES` → 无有效链接 →
    `SLOT_INVALID` → `first_dedup_plan` 返回 `revive` → 复活旧清单项建新 `planned` 任务；
  - dispatch 侧 `already_sent`（v2.1.6 泰迪熊2双推防线）只看旧表 `push_queue.status == 'sent'`，
    而链接失效只改 v2 任务 link_state、**从不回写旧队列行** → 仍判已投递 → skip；
  - `skipped` 不在 `ACTIVE_TASK_STATUS`、不占名额 → 下一轮 `_SlotIndex` 又判 SLOT_INVALID →
    再 revive → 每 5 秒一条，无限空转。
- 雪上加霜：`_SlotIndex._build()` 的 outerjoin 把全部 first 清单项的任务（含累计 8 万+
  条 skipped）一次性实体化，每 5 秒加载一遍 → uvicorn 进程 CPU 61%、`_job_share_center`
  持续 `maximum number of running instances reached`，整轮调度饿死。
- 说明：v2.1.85 的「skipped 不占额度」已生效，本次不是额度问题——是作品根本没被真正投递。

### 二、死循环治本（三处，判据同源）
1. 新增 `_work_has_invalid_share_evidence()`：判「失效回池」必须有**v2 明确判失效的证据**
   （published 任务 link_state ∈ INVALID_LINK_STATES 且无有效链接），判据与 `_SlotIndex`
   的 `link_ok` 逐字同源。老库作品（如泰迪熊2）从未建过 v2 链接、只有旧系统 sent 行 →
   无失效证据 → 照旧 skip，防双推红线不破。
2. `dispatch_ready_tasks` 两处 `already_sent`（建链前 + submit 并发兜底）叠加新判据：
   有失效证据才放行重建重推；submit 处 `exclude_task_id` 排除当前任务刚建的新链，
   避免把自己误认成「另一轮已投递」而漏推。放行时写一条
   `revived_invalid_link` 执行留痕。
3. `_SlotIndex._build()` 在 join 层排除零贡献终态 `LOW_SIGNAL_TASK_STATUSES`
   = {skipped, cancelled, cleaned}（保留 invalid：它有 cooling 退避语义）。判定结论
   逐字不变，索引规模骤降，CPU 卡死根治。`skipped` 堆积再多也不再进索引。

### 三、存量数据处置（不物理删）
- 5.8 万条 `skipped`：本身已是归档终态，模型无独立归档字段；新代码在索引 join 层已过滤，
  不影响性能与判定。按「清理一律归档不物理删」红线**保留原样**，不物理删除。
- 4 条假可推清单项：新代码会走「失效回池 → 重建链接 → 重推」闭环自愈，一旦发布成功
  （link_state 回 active）闭环自然终止；手动归档反而会阻止自愈，故不动。

### 四、验证
- 新增 `tests/test_v2186_revive_skip_loop.py` 13 项：失效证据判据逐态、反证（老库无 v2
  链接不算失效）、混合有效链接不重推、submit 排除自己、源码级锁两处判据、零贡献过滤
  与在途任务不被误伤。
- 相关回归（防双推 / force 链接三态 / 名额回收）65 passed；全量 pytest
  **2705 passed, 14 warnings**（v2.1.85 为 2691，本版 +14）；前端 `npm run build` 通过。
- 反证：旧口径「只看 push_queue sent」会把失效回池误判成 skip（3 万条 skipped 的来源），
  新判据必须叠加失效证据才放行，泰迪熊2双推场景仍 skip。

### 五、部署与回滚
- 升级：`IMAGE_TAG=v2.1.86` 重建容器。
- 升级后观察：share_center 不再每 5 秒刷 skipped；仙逆 / 大主宰重新建链重推一次后停止；
  CPU 从 61% 回落，bot_poll / 镜像 / 改名等定时任务不再饿死；容器日志不再刷
  `maximum number of running instances reached`。
- 回滚：`IMAGE_TAG=v2.1.85`（回滚后死循环会复现，仅作兜底）。
- 无需数据迁移；无需人工清理存量 skipped。

## v2.1.85 (2026-12-08)

> 本版修分享中心计数口径：**跳过投递不占额度**；「待推送清单」与「推送队列」同一谓词，
> 跨天在途另列「跨天卡住」。缺海报 / 目录不规范经容器内只读实测不是门禁代码 bug，
> 属于存量数据未补齐，未在本版自动回填。

### 一、线上根因（2026-12-08 容器内只读实测）
- 活动版本 `day_max=500`。今日新建任务 500 条，其中真实 `published` 14 条（7 部 × 2 渠道），
  `skipped` 486 条：390 条「该资源在此渠道已推送过，跳过重复投递」，48 + 48 条
  「同作品同渠道已由任务 #2620 / #2619 发出，本次重复投递跳过」。
- 旧口径把 `skipped` 计入日额度，14 + 486 = 500 正好触顶，于是误报
  「今日推送部数已达发布规则上限」——实际只推了 7 部。
- 旧 `pending_list=8` 是**跨天、含失败**的全量 KPI（2 条 12-07 `submitted`，
  6 条 11-28 `planned`）；推送队列只取「当天 + 在途」，所以队列为空。两侧不是同一集合。

### 二、跳过不占额度（用户口径 2026-12-08）
- 新增 `QUOTA_VOID_TASK_STATUSES = VOID_TASK_STATUSES | {"skipped"}`，
  专用于**额度统计**；`VOID_TASK_STATUSES` 原样保留，仍用于去重判定。
  这样被顶掉 / 跳过的作品不会回到池子重复投递，但也不再吃掉当日、分类、小时额度。
- `share_center_v2.py` 中 5 处额度统计全部改用新集合：日额度门禁、分类当日计数、
  周期额度门禁、分类可推量、均匀方案已用量。
- 反证：`skipped` 仍在 `VOID_TASK_STATUSES` 之外；把跳过改回已推后额度门禁仍能拦住。

### 三、待推送清单与推送队列对齐
- `pending_list` 改为「今日 + `ACTIVE_TASK_STATUS` + `coalesce(scheduled_at, created_at)`」
  的任务条数，与 `/sc/overview` 的 `views.queue` 用同一集合、同一时间谓词。
- 跨天仍在途的任务不再混进清单，另给两个字段：`stuck_pending`（按作品去重，便于阅读）
  与 `stuck_pending_items`（条数，与明细行数一致）。
- `/sc/tasks` 新增两个视图筛选：`today_queue` / `stuck`，查询谓词与 KPI 完全相同；
  前端「待推送清单」点击改跳 `today_queue`，状态下拉增加「今日待推送」「跨天卡住」两档。
  `planned` / `submitted` 等原状态档保留，未删任何入口。

### 四、缺海报 / 目录不规范：不是代码 bug
- `work:蝉`：海报 / 元数据 / 识别 / 文件名英文四项都过，只有 `dir_marked=False`；
  `title_mirror=蝉 (2026) {tmdb-285250}` 无段间分隔符，`MirrorDir.status=mapped`
  而非 `created_fallback`。属存量目录未按命名约定整理，门禁判定与规则一致。
- `work:老坎客栈`、`work:青岛大学学生毕业典礼`：资源已识别、有标题、目录已带 `·`、
  文件名英文已过，但所有资源 `poster_path` 为空，所以 `poster=False`。属元数据缺失。
- 本版不改门禁判据、不自动回填数据。后续如需处理，走重扫 / 补海报 / 人工整理目录，
  不要为了清掉计数去放宽门禁。

### 五、验证
- 新增 `tests/test_v2185_quota_skip_and_counts.py` 9 项：额度排除集合、日 / 分类 / 小时
  额度跳过不计数、真实任务仍能拦、5 处源码用量、KPI 同谓词、明细筛选同谓词、反证旧口径。
- 相关回归 **50 passed**；全量 **2691 passed, 14 warnings, 414.97s**；前端 `npm run build` 成功。
- 反证：跨天卡住行不计入今日清单；失败行不混进卡住统计；把跳过改回已推后日额度仍会触顶。

### 六、部署与验证
- 升级 `IMAGE_TAG=v2.1.85` 重建容器，无需改配置、无需动数据。回滚 `IMAGE_TAG=v2.1.84`。
- 升级后验证：今日大量 `skipped` 时不再报推送上限；「待推送清单」数字与推送队列条数一致；
  跨天 8 条在「跨天卡住」筛选里可见；历史 `skipped` 不追溯改写，只影响后续额度统计。

## v2.1.84 (2026-12-08)

> 本版按用户口径把求片 / 投稿收紧为「必须 TMDB 关联、一条记录一部作品、不接受自定义提交」，
> 同时修复 Bot 菜单里「官方频道 / 交流群组」点击后变成推送目标 chat_id 的问题。

### 一、TMDB 强制关联（用户口径 2026-12-08）
- 四条绕过路径全部关闭：
  - `/求片 剧名` 无候选不再裸落库 → 明确拒绝；
  - `/投稿 剧名 链接` 无候选不再用用户剧名落库 → 明确拒绝；
  - 候选键盘移除「跳过 TMDB，手动填写」，skip 回调改为拒绝提示；
  - 后台 `POST /api/media-requests` 不再接受 `title`，`tmdb_id` 改为必填。
- 新增 `resolve_official_work()`：按 TMDB ID 反查官方详情，**手填 ID 也用 TMDB 官方名覆盖**；
  TMDB 未配置 / 限流 / 超时 / 404 一律返回 `None`，明确拒绝，不降级裸落库。
- 只给剧名时先列候选并由用户点选；TMDB 搜索多候选时系统不替用户猜第一部。
- 只给分享链接的投稿无法关联 TMDB，明确拒绝；流程内「先发链接再选片」仍支持，但必须点选候选后才落库。
- 候选必须带有效 `tmdb_id`，缺 ID 的候选拒绝提交。

### 二、后台与前端
- 后台「加入监控」改为「搜索 TMDB 候选 → 点选 → 提交 `tmdb_id`」，
  标题、年份、类型全部以 TMDB 官方详情为准，用户输入的自定义文本不入库。
- 前端新增 TMDB 候选点选弹窗与卡片样式；无候选 / 搜索失败明确提示「未加入监控」。
- v2.1.83 的单作品标题校验继续保留，作为 TMDB 入口之外的第二道兜底。

### 三、Bot 菜单频道 / 群跳转修复（用户截图反馈）
- 根因：`_menu_text()` 的 `CB_CHANNELS / CB_GROUPS` 分支读 `push_whitelist()` 的推送目标 chat_id，
  数字 ID 无法生成 t.me 链接，用户看到 `-1003749901817` 这类数字。
- 修法：新增 `_menu_link()`，优先读 `bot_required_channel_link` / `bot_required_group_link`，
  为空再退到 `tg_channel_link` / `tg_group_link`；命中后返回 inline URL 按钮。
- 无配置链接时才退回显示推送目标 ID，并把文案改成「未配置跳转链接，仅显示推送目标 ID」。

### 四、验证
- 新增 `tests/test_v2184_tmdb_required.py` 10 项：ID 反查官方名、限流拒绝、多候选不自动选、
  `/求片` 无候选拒绝、带 ID 用官方名、`/投稿` 只给链接拒绝、后台必须 `tmdb_id`、
  后台用官方名、菜单频道 / 群链接来自配置。
- 反证：旧逻辑「无候选也落库」确实会写 `tmdb_id=None` 记录；底层 `upsert_media_request()` 也确实会接收整段文本——入口 TMDB 门禁不可撤。
- 更新旧回归 10 项，断言从「无 TMDB 裸落库」改为「TMDB 关联后才落库」，保留用户回复不泄管理员错误、投稿记录用户账号等原有验证目的。
- 相关回归 **73 passed**；全量 **2681 passed, 1 skipped, 14 warnings, 417.30s**；前端 `npm run build` 成功。

### 五、部署与验证
- 升级 `IMAGE_TAG=v2.1.84` 重建容器，无需改配置、无需动数据。回滚 `IMAGE_TAG=v2.1.83`。
- 升级后验证：Bot `/求片` 整段目录被拒绝；`/投稿 剧名 链接` 无候选被拒绝；
  带正确 TMDB ID 的求片落库标题为官方名；后台加入监控必须先选候选；
  菜单「官方频道 / 交流群组」点击后跳 t.me 链接而不是数字 ID。
- 存量 3 条垃圾求片（id=1/2/3）**未动数据**，升级后可继续用批量清理按钮清掉。

## v2.1.83 (2026-12-07)

> 本版合并两件事：①「我想看」页面内容堆叠治本——求片 / 投稿一条只能一个作品；
> ②求片 / 投稿 / 留言三张表加勾选与批量清理，并明确「清理」与「删除」语义不同。

### 一、内容堆叠根因（线上只读实测，2026-12-07 23:05）
- `media_requests` 只有 3 条，`title` 长 341–379 字，内容是用户从手机复制的整段网盘目录
  （状态栏 `22:12 x KB/s 4G 4G 31` + 路径 + `更新时间` + 十余部作品名与时间）。
- 三条 `tmdb_id` 全空、`review_status` 全 pending → 候选没匹配上，Bot 按原文登记。
- 入口 `bot_listener.py` 的 `/求片` 把消息按空格拆开后所有非数字片段拼回 title，无长度与格式校验。
- 前端标题列原样输出，且全局 `.el-table .cell{overflow-wrap:anywhere;word-break:break-word}`
  无高度限制，180px 宽的列被撑成十几行，视觉上像"很多条堆叠"。
- 业务风险：采纳时 `upsert_keyword(title=r.title)` 会把整段垃圾写进 TgtoDrive 白名单。

### 二、一条一个作品
- 新增 `validate_single_work_title()`：标题上限 60 字；拦 `tmdb-xxx`、日期时间、
  `KB/MB/GB/s` 网速、`〈〉<>` 路径符号、"更新时间"字样；两个以上纯中文作品名挤一条
  （如"傲风 牧神记 仙逆"）也拦。空标题放行给"只给链接"的投稿。
- 三入口全部接入：Bot `/求片`、Bot `/投稿`、后台"加入监控"。
  拒绝时不落库，直接回"一次只提交一部作品 + 例子"，绝不静默截断。

### 三、前端省略兜底
- 求片 / 投稿标题列、留言板正文与回复统一改单行省略 + 悬停看全文。
- 新增 `.el-table .single-line-ellipsis` 带前缀，压过全局强制换行规则。

### 四、勾选批量清理（清理 ≠ 删除）
- 三张表加勾选列、`row-key="id"` 与"批量清理"按钮，选中后确认再执行，提示实际清理条数。
- 新增三个批量接口：`POST /api/media-requests/batch-clean`、`/api/contributions/batch-clean`、
  `/api/feedback/batch-clean`；单次最多 100 条，自动去重并过滤非法 id。
- **语义区分（用户口径）**：
  - **清理**：只删 ya-tg 本地记录，`action` 记 `*_cleaned`；**不动 TgtoDrive 白名单、
    不连带删投稿转存记录**。
  - **删除**：保留原有单条删除的全部联动语义（求片移除白名单规则、投稿连带转存记录）。
- 前端确认文案明确写出这一区别，避免误用。

### 五、验证
- `tests/test_v2183_single_work_submit.py` 14 项：正常剧名通过、线上真实批量文本被拦、
  7 类批量特征、三入口拒绝且不落库；反证——校验退回"永远通过"后同一段文本照旧落库。
- `tests/test_v2183_batch_clean.py` 6 项：三类批量清理、去重上限、缺号容错、
  审计 action、以及**清理不联动 / 单条删除仍联动**的反证。
- 相关回归 65 passed；全量 **2672 passed / 14 warnings / 416.97s**（v2.1.82 为 2652，+20）。
- 前端 `npm run build` 成功。

### 六、部署与验证
- 升级 `IMAGE_TAG=v2.1.83` 重建容器，无需改配置、无需动数据。回滚 `IMAGE_TAG=v2.1.82`。
- 升级后验证：把整段网盘目录发给 Bot `/求片` 应被拒绝并提示一次一部；
  三张表勾选后"批量清理"只清本地记录；单条"删除"仍联动移除白名单；
  留言板长文本单行省略、悬停显示全文。
- 存量 3 条垃圾求片（id=1/2/3）**未动数据**，可用批量清理按钮直接清掉。

## v2.1.82 (2026-12-07)

> v2.1.81 升级后一键 AI 调度仍无队列，只读排查发现第二层卡点：均匀排期方案按
> **在库总数**分配额度，把「已推成功、链接仍有效」的作品也算成待排，额度全押在
> 已经推完的分类上；真正有货的动画 / 科幻奇幻 / 战争政治配额为 0，被均匀排期
> 直接挡掉，整小时空转。本版把权重改为**真可首推量**，并在方案与实际库存脱节时
> 自动重算，不再需要人工反复点调度。

### 一、根因（线上只读实测，2026-12-07 14:51）
- 容器内已确认 `app.main.version == 2.1.81`，`category_rotation_index` 已推进到 20，
  分类轮转本身在正常工作，因此不是上一版没生效。
- 今日 14 条任务全部是升级前 02:29–06:05 建的；14:51 之后新增 0 条，forecast 未来 10 小时全 0。
- 当前窗口内 20 个分类的在库总数有 600 多部，但逐作品判首推名额后：剧情 300、动作 62、
  喜剧 43、犯罪 27、悬疑 25 等**真能推的全部为 0**（已推过且链接仍有效）。
- 真正还能首推的只有动画 2 部、科幻奇幻 13 部、战争政治 10 部，共 25 部。
- 本小时 `even_plan` 配额是 `{动作:7, 冒险:1, 奇幻:1, 真人秀:1}`：这四类可推量全为 0，
  有货的三类不在配额字典里，被 `_even_allows` 判 0，整小时因此建不出任务。
- 这 25 部位于**当前窗口内**，v2.1.81 的「窗口外有货才移窗」不会触发，所以永久为 0。

### 二、均匀排期权重治本
- 新增 `_category_actionable_backlog()`：按最新快照 + 在库 + 首推四态，只统计
  **真能首推**的部数；与 `_category_backlog()`（在库总数）并存，口径互不替代。
- 新增 `_category_has_actionable()`：判断某个分类本轮是否还有可首推作品。
- `build_even_plan` 的配额权重、`room_works` 判定、时段重排（`_retime_schedules_by_stock`）
  全部改用可推量；`backlog_snapshot` 保留原库存做对照，新增 `actionable_snapshot`，
  页面能同时看到「在库 62 部 / 可推 0 部」，不会再被库存数误导。
- 没有可首推作品的分类不再进入配额字典，避免额度继续押在已推完的分类上。

### 三、方案脱节自愈
- 新增 `_even_quota_stale_for_hour()`：整轮 0 产出、且配额内的分类全都已无可首推作品时，
  判定当前方案与实际库存脱节。
- 新增 `_rebuild_even_plan_throttled()`：按可推量重算方案，**10 分钟限频**，
  避免每 5 秒调度周期都全库重算；重算后下一轮即可出货。
- 只在本轮确实 0 产出时才触发，正常出货的轮次不重算，均匀节奏不受影响。

### 四、文案修正
- 分类无货的跳过原因由「当前没有在库待排作品」改为
  「当前没有可首推作品（都已推过或链接仍有效）」，避免把「已经推完」误报成「库里没货」。

### 五、验证
- 新增 `tests/test_v2182_even_plan_actionable.py`（5 项）：权重按可推量分配、
  已推完分类不再拿配额、方案脱节自动重算、限频生效、可推量为 0 时不虚报库存。
- 相关回归 160 passed；全量 **2652 passed / 14 warnings**
  （v2.1.81 为 2647，新增 5 项）。
- 反证两条均成立：权重退回「在库总数」旧口径后，额度照样落在已推完的分类；
  关掉自动重算后，同一数据连续三轮仍为 0 任务。

### 六、部署与验证
- 升级 `IMAGE_TAG=v2.1.82` 重建容器，无需改配置、无需动数据。
- 升级后旧方案会在下一次 0 产出时自动重算（10 分钟限频），也可以直接再点一次
  「一键 AI 调度」立即生成按可推量分配的新方案。
- 升级后观察：分享中心恢复出货；`forecast` 中 `actionable_snapshot` 能反映各分类真可推部数；
  原先配额为 0 的动画 / 科幻奇幻 / 战争政治作品进入推送清单与任务。
- 回滚 `IMAGE_TAG=v2.1.81`。

## v2.1.81 (2026-12-07)

> 排查「今天为什么没有推送排期」：线上启用分类 28 个、发布规则 `category_limit=20`，
> 调度只遍历前 20 个分类；当时仅剩的 29 部可推作品全在真人秀 / 科幻奇幻 / 战争政治，
> 永远进不了调度，今日任务因此为 0。本版做**分类轮转**治本：上限数字仍只由发布规则
> 决定，存量 20 不回写；窗口起点按实际可推作品自动移动，保证被截断分类也会轮到。

### 一、根因（线上只读实测，2026-12-07）
- 启用分类 28 个，发布规则 `category_limit=20`。
- `plan_engine` / `forecast_schedule` / `build_even_plan` 三处都固定
  `all_cats[:category_limit]`，排在后面的 8 个分类连遍历都进不去。
- 当时仍可推的 29 部作品全部落在 `genre:真人秀` / `genre:科幻奇幻` /
  `genre:战争政治`，所以不是性能、不是卡死、也不是游标空转，而是分类窗口永远截断。
- 重启只能清掉调度实例堆积，不能改变窗口选择，因此重启后任务仍为 0。

### 二、分类轮转治本
- 新增 `category_rotation_index`：它只是**本轮从哪个分类开始取**的调度状态，
  **不是新的上限**；`category_limit` 仍只从发布规则 `config_json` 读，存量值一字不改。
- 新增 `_category_window()`：从轮转起点连续取 `category_limit` 个分类（环形），
  返回时仍按原优先级顺序排列；窗口外分类继续如实上报。
- `plan_engine` / `forecast_schedule` / `build_even_plan` 共用同一窗口，避免预测与实跑
  各算一套。forecast 仍对当前窗口外分类输出 `blocked`，不因“以后会轮到”而隐藏当前卡点。
- 本轮 0 产出且窗口外真有可推作品时，`plan_engine` 自动把窗口起点移到该分类；
  下一个调度周期从新窗口出货，不一次性打乱所有分类。
- 有均匀排期方案时，窗口切换会同步重建方案；否则新轮入分类会被旧方案的零配额继续挡死。
- 新计划版本的默认 `category_limit` 改为随官方分类字典 + 未分类自适应；
  已有发布规则不回写，避免替用户改配置。

### 三、游标复核
- 正常批次（非 `from_head`）即使整批作品都因名额占用被 skip，也会把游标推进到本批队尾，
  不会卡在队头反复空转；新增测试锁定。
- `from_head` 全 skip 时不推进是刻意保留：v2.1.80 链接失效作品不一定经过
  `rewind_cursor_for_work`，若在这里强行推进，可能把待复活作品永久越过。

### 四、验证
- 新增 `tests/test_v2181_category_rotation.py`（5 项）：窗口轮转不放大上限、
  默认上限自适应、0 产出自动移窗、forecast 仍如实上报、均匀方案随窗重建、
  整批 skip 游标推进。
- 相关回归 80 passed；全量 **2647 passed / 14 warnings / 413.07s**
  （v2.1.80 为 2642，新增 5 项）。
- 反证：把窗口临时退回旧逻辑“永远取前 N”，同一数据连续两轮仍 0 任务；
  新逻辑第二轮从被截断分类出货，证明测试确实覆盖根因。

### 五、部署与验证
- 升级 `IMAGE_TAG=v2.1.81` 重建容器，无需改配置、无需动数据。
- 升级后观察：分享中心调度恢复出货；`forecast` 的 `config.category_rotation_index`
  会随 0 产出自动变化；原先被截断分类的作品进入推送清单与任务。
- 存量发布规则 `category_limit=20` 保持不变；如果希望一次覆盖更多分类，可在发布规则里
  自行调大上限，本版不替用户改。
- 回滚 `IMAGE_TAG=v2.1.80`。

## v2.1.80 (2026-12-07)

> 三件事：① 分享链接失效但分享管理仍显示有效（仙逆）；② 双段中文剧名只翻前半
> （与君初相识·恰似故人归）；③ 手动推送遇到失效链接仍复用坏链。前两者做治本——
> 加入**光鸭链接实际有效性检测**，失效作品重新定义为未分享、回轮巡池按规则重推
> （不一次性群推），并修替换规则；第三件把手动推送的链接决策改成三态：失效重建、
> 未失效复用、无链自动建。

### 一、链接失效治本（用户口径 2026-12-07）
- 事故：仙逆 `work:仙逆` 链接 `1973606512617029648` 于 2026-11-30 收到 `b_library_removed`
  删除事件（share_ids 点名该链接），但 v2 的 4 条任务 `link_state` 仍全 active，分享管理显示有效，
  追更还复用坏链。根因：删除事件只写旧表 `share_records`（仙逆在旧表无记录 → 空转），
  从不写分享管理页读的 `sc_publish_tasks.link_state`。
- 新增 `link_check.py`：用光鸭已取证接口 `/userres/v1/get_share_access_token`（转存在用）实测链接，
  业务码 200/201/202/203/209 判失效，网络/鉴权/限流一律 unknown 不误杀。
- 两阶段确认：`active → suspicious（第1次）→ inactive（第2次）`，中间有效则回 active；
  用户口径「每天巡检 + 连续2次」。cron 每天 4:30，升级后 90 秒补跑一次；间隔可配
  `link_check_interval_days`（默认1）。
- `INVALID_LINK_STATES` 加入 `inactive`：dispatch 不再复用坏链；`_SlotIndex.link_ok` 判失效 →
  `SLOT_INVALID → revive`，作品回轮巡池按规则节奏重新建链推送，不一次性群推。
- 删除事件路径（merge_update_windows）按 payload 的 share_ids 精准把 v2 任务置 inactive，
  不再只写旧表。`published` 状态保持不动（历史推送事实），只改 link_state。
- 新增 tests/test_v2180_link_validity.py（16 项）：失效/提取码/网络/鉴权判定、两阶段确认、
  有效回退、unknown 不动、按 share_ids 精准、到期间隔、回轮巡池 revive 对照，以及
  「每日 20 条复活名额」判定、顺延不复活、25 条只放 20 条回池的批量对照。
  反证：① 去掉 INVALID_LINK_STATES 的 inactive 后「门禁」「revive 回轮巡池」2 项变红；
  ② 删掉 should_hold_suspicious 分批或让 apply_verdict 忽略 hold，各 3 项变红（25 条全放），
  恢复后全绿。巡检只改状态不推送；失效作品由排期节奏逐部重推，不一次性群发。

### 二、双段中文剧名整段替换
- 事故：与君初相识·恰似故人归（tmdb-136973）英文名 `The Blue Whisper`（TMDB 官方名正确），
  但 40 个文件只翻成 `The Blue Whisper·恰似故人归`——后半留中文。
- 根因：`work_core_title` 把 `·` 全删得到 core=`与君初相识恰似故人归`，而 A 库文件名是
  `与君初相识·恰似故人归`（段间一个·）；`_core_variants` 只有「每字插·」和「无·」变体，
  没有「段间一个·」→ 兜底只取第一个中文连续段 → 只翻前半。
- 修复：`_core_variants` 补「中文段之间插单个 ·/*」的双段变体（只在中文字间插，
  不碰数字/后缀），整段替换；集数「第N集」等后缀中文照旧保留。
- 新增 tests/test_v2180_middle_dot_rename.py（6 项）：双段 ·、段间 *、九州·海上牧云记、
  后缀中文保留、每字·与单片名回归。反证旧代码 3 red（双段只翻前半），修复后 6/6 green。

### 三、手动推送链接三态（用户口径 2026-12-07）
- 口径：手动推送时，**失效链接自动重新建链接，未失效的复用，无链接自动建**。
- 断链点：`register_force_tasks` 原来只看 `Resource.share_status == 'active'`；而
  link_check 实测失效与 B 库删除事件只改 `sc_publish_tasks.link_state`、**从不回写
  Resource** —— 于是失效链接仍被当成有效缓存带进 dispatch。dispatch 的目录级兜底
  `_existing_share_on_dir` 同样只看 Resource，会把坏链再捡回来。
- 修复：`_force_reusable_share_url()` 三态决策——先按作品维度取 v2 仍有效的链接
  （未失效 → 复用），没有再退到 Resource 缓存；Resource 缓存若被 v2 标
  inactive/cleaned/invalid 则不认 → 空链进 dispatch，building 分支真正新建；
  本来无链接同样空链自动建。`suspicious`（第1次未确认）按未失效处理，防抖。
- `_reusable_dir_share_url()`：目录级兜底链接被 v2 标失效时返回空，不再把坏链捡回。
  只决定「带不带链接进 dispatch」，建链仍只在 dispatch 侧发生（真实网盘副作用）。
- 新增 tests/test_v2180_force_link.py（9 项）：v2/Resource 有效链接复用、suspicious 复用、
  三种失效态不复用、无链接空链、目录兜底滤失效、端到端 dispatch 重建。
  反证：force 判据退回只看 Resource → 4 项红；目录兜底退回旧封装 → 端到端拿到旧坏链
  而非新建链接；恢复后全绿。

### 四、验证与部署
- 相关存量回归：分享中心/手动推送/改名 81 passed；全量 2642 passed（v2.1.79 为 2611，+31）。
- **推送节奏（用户口径）**：巡检只改链接状态、不建任务不推送；失效作品由 `_SlotIndex` 判 `SLOT_INVALID`
  后走 `first_dedup_plan → revive`，当作「未推送过」回首推排期池，按分类时段 / 每小时上限 /
  `INSTANT_ROUND_LIMIT=20` 逐部重推，**不会因为一次检测就全量群发**。
- 升级 `IMAGE_TAG=v2.1.80` 重建容器，无需改配置/动数据。
- 验证：升级 90 秒后链接巡检自动跑一次——仙逆链接实测失效→第1次 suspicious；次日起每天巡检，
  第2次确认→inactive→分享管理显示「已失效」、作品回轮巡池等待规则重新分享推送。
  双段剧名修复对新改名生效；存量 40 个文件如需回刷，点「按英文规范改名」（force）重跑。
  手动推送验证：对已标 inactive 的作品点推送，任务应空链进 building、日志出现新建分享，
  分享管理里换上新链接；对 active 作品点推送，链接不变、不新建；无链接作品自动建链。
- 回滚 `IMAGE_TAG=v2.1.79`。
## v2.1.79 (2026-12-06)

> 排查「镜像同步模块仍挂 3 个待改名（百炼成神 tmdb-213791 等）」。线上只读实测确认：这 3 个文件
> 在 B 库早已按英文名改名成功，只是 `mirror_files.target_name` 为空、`rename_status` 卡在
> `pending_visible`，是**状态未回写的假待办**。根子在可见性判据只按文件名查、不认已改名的
> `target_file_id`，导致行被提前剔除，永远走不到自愈分支。本版让可见性判据认 B 库实列里的
> fileId，命中后落回已有的自愈逻辑，不重复发改名请求。

### 一、事故现场（线上只读实测，2026-12-06 复核）
- 3 行：`mirror_files` id 1275/1276（media 198 百炼成神 S01E42/E36）、14269（media 477 纳妾记 S03E17）。
- 共性：`target_name=''`、`rename_status='pending_visible'`、
  `rename_error='B 库列目录暂未命中该文件（可能尚未可见），下一轮自动重试'`，updated_at 停在 11-24/11-26。
- 按 `target_file_id` 查 `resources`：3 个 B 库文件都在，实际名已是英文名
  `Apotheosis.2022.S01E36/E42...`、`Legend of the Concubinage.2015.S03E17...`，
  `identify_status=identified`、`clean_state=''`。即「已改名成功，DB 状态没跟上」，不是缺文件。

### 二、根因
- `mirror.py` 的 `visible_rows` / `_visible_b_candidates` 只用 `_lookup_b_file()` 按
  `target_name`/`file_name` 查 B 库列目录；这 3 行 `target_name` 空、`file_name` 还是 A 库中文名，
  而 B 库实际已是英文名 → 判 invisible 标 `pending_visible`，被提前剔除。
- 因此永远走不到 `mirror.py` 里「`cur == 目标名 → _mark_rename_done` 自愈」分支，假待办长期挂起。
- 属于长期状态机边角，非 v2.1.78 引入。

### 三、修复：可见性判据认 fileId，落回已有自愈
- 新增 `_b_file_visible()`：可见 = 名字命中 **或** 该行 `target_file_id` 命中本次 B 库实列
  （`candidates.values()`）；只认本次真实列目录里的 fileId，过期 ID 不冒险、不瞎发改名请求。
- `_visible_b_candidates` 与 `rename_mirror_files` 的 visible/invisible 分流各替换 1 处；
  `_lookup_b_file` 本体不动，避免影响回填等其它调用方。
- 命中后落回已有的 `_mark_rename_done` 自愈分支：回写 `target_name` + `rename_status=done` + 清错误位，
  不发重复 rename；fileId 仍中文时照常改名，目标名被占用时走冲突后缀不抢占。

### 四、验证（含反证）
- 新增 tests/test_v2179_pending_visible_by_file_id.py（5 项）：按 fileId 命中自愈 done 不发 rename /
  fileId 不在实列仍 pending / 命中仍中文照常 rename / 目标名被占不抢占 / 纯名字查找确实 miss。
- 反证：旧代码（未加 `_b_file_visible`）下 `test_pending_visible_by_file_id_self_heals_done` 1 red
  （`rename_status='pending_visible'` ≠ `done`），其余 4 项 green；修复后 5/5 green。
- 改名存量回归 86 passed；全量 2611 passed, 14 warnings（v2.1.78 为 2606，新增 5）。

### 五、部署与验证
- 升级 `IMAGE_TAG=v2.1.79` 重建容器。无需改任何配置、无需动线上数据。
- 验证方式：后台「待改名复查」下一轮自动把这 3 行自愈为 done——观察镜像同步模块待改名数归零、
  这 3 行 `target_name` 回写英文名、`rename_status=done`，且光鸭日志无这 3 个 fileId 的重复 rename 请求。
- 回滚 `IMAGE_TAG=v2.1.78`。
## v2.1.78 (2026-12-06)

> 排查「古乐风华录剧集更新后没有再次推送」。线上只读实测确认：识别事件、版本快照、窗口合并都正常，
> 但 identified 事件被 `merge_update_windows()` 合并进 `sc_update_windows` 后就被标记 consumed，
> 而 `sc_update_window_push_enabled=false` 让窗口没有转成 update 任务，因此没有再次推送。
> 冲突策略保持 `prefer_release`（用户确认此前「新入库优先」是记错），不改口径。本版只让**本轮新产生的
> 更新事件**即时转成追更并复用分享链接；存量 open 窗口仍默认不推，避免 6272 条历史窗口群推。

### 一、事故现场（线上只读实测，2026-12-06 13:20–21:48 CST）
- `resources` 28021/28022 = 古乐风华录 S01E18/E17，13:20:06 入库；identified 事件 29632/29635 带频道+群目标。
- `sc_library_versions` id 1361 于 13:20:11 把 28021/28022 纳入快照。
- 两条事件合并为 `sc_update_windows` id 6273（13:20:11→13:30:11），13:34 查询仍 `open`。
- `sc_publish_tasks` 只有 11-29 两条 `first/published`，没有 `update`；`push_queue` 按 28021/28022 查询 0 行。
- 生效配置：`sc_conflict_policy=prefer_release`、`sc_update_window_push_enabled=false`、`sc_update_window_push_batch=5`。

### 二、根因与边界
- v2.1.76 已补「到期窗口 → update 任务」消费端，但默认关，专门防 6235 条存量窗口升级瞬间群推。
- v2 链上 identified 事件没有走旧链 `process_change_events` 的追更复活队列通道，导致新事件也只落在窗口里。
- 全库窗口此时 6273 条均为 open/overdue，古乐窗口 id 6273 排最尾；直接开全局开关不能解决本次，反而先推历史存量。

### 三、修复：新事件即时追更，存量窗口不动
- `share_center_v2.py` 抽出 `_dispatch_update_window()`，统一「代表资源 → 复用有效分享链接 → update 任务 + 队列项 → 窗口 consumed」。
- `merge_update_windows()` 只对本轮 `touched_keys`（identified/restored 事件落到的窗口）当轮即时消费；
  新窗口不必等 `window_end`，也不受 `sc_update_window_push_enabled` 影响。
- `dispatch_update_windows()` 继续只处理到期存量窗口，仍受开关 + batch 约束；本次不改存量口径。
- `prefer_backlog` 仍整条停用追更；无可复用分享链接时窗口 consumed + skipped，不新建分享、不建任务。

### 四、验证（含反证与线上定向补推）
- 新增 tests/test_v2178_identified_update_push.py（6 项）：开关关闭仍即时追更、复用链接、同批多事件只推一次、
  prefer_backlog 拦截、存量窗口不碰、无链接跳过。
- 反证：把即时分支改成 `if False` 后 5 red / 1 green；恢复后相关 15 passed。
- 全量 2606 passed, 14 warnings（v2.1.77 为 2600，新增 6）；前端 build 通过。
- 线上窗口 6273 已定向补推并验证投递：update 任务 2285/2286 published，队列 1354/1355 sent，
  Telegram message_id 1268/886；复用原首推链接，未新建分享，未碰其余窗口。

### 五、部署与验证
- 升级 `IMAGE_TAG=v2.1.78` 重建容器。无需改 `sc_conflict_policy`，无需打开 `sc_update_window_push_enabled`。
- 验证方式：新增剧集识别后，观察 `sc_update_windows` 新窗口为 `consumed`，`sc_publish_tasks` 出现 `kind=update`，
  队列项 `push_reason=sc_v2` 并 sent，分享链接复用且不新增。
- 回滚 `IMAGE_TAG=v2.1.77`。
## v2.1.77 (2026-12-06)

> 排查「镜像同步卡住」，线上只读定位到根因是**API 连接池被镜像长任务打满**，不是镜像逻辑死锁：
> 手动「立即同步」是几十分钟的联网长任务，却用 `Depends(get_db)`（API 池），整轮持有 API 池连接；
> 前端一次 load 的 20+ 并发请求抢同一池 → 打满 → 同步自身拿不到连接失败、页面 `/api/sc/*` 全 503。
> 本版把 6 个镜像长任务端点改走 job 池，与定时镜像口径一致，两池真正隔离。

### 一、事故现场（线上只读实测，2026-12-06 17:40 CST）
- 诊断日志原文：`POST /api/mirror/run pool={'job': {'checkedout': 1}, 'api': {'checkedout': 20, 'overflow': 20, 'timeout': 5}}`
  —— job 池几乎空闲，API 池 10+20 全满、5 秒超时。
- 随后 6 个 `/api/sc/*` 页面请求全部 `checkedout=19/overflow=19` → 503；页面表现为「同步卡住 + 看板打不开」。
- 同步自身失败栈：`mirror.py:3447 sync_rule` 读 `rule.batch_status` 时 `QueuePool limit of size 10 overflow 20 reached`；
  逐作品「处理异常（已跳过）」后整轮「镜像同步异常」。`mirror_tasks` 停在 12-05 20:51，104/114 条 `mirror_events` 未消费。
- 排除项：py-spy 12 秒 590 采样 0 错误、73% worker 空闲，无死循环/线程泄漏；`_job_share_center` 的 skipped 是并发表现非根因。

### 二、根因：同一条镜像逻辑，定时走 job 池、手动走 API 池（不对称）
- 定时镜像 `_scheduled_mirror` 用 `SessionLocal()`（job 池），长任务不影响页面。
- 手动 `/api/mirror/run` 及 retry/rename/poll/cleanup 用 `Depends(get_db)`（API 池，10+20/5s），
  几十分钟联网长任务一直占着 API 池连接，把专供前端快速请求的池耗尽。

### 三、修复：新增 `get_job_db()`，6 个镜像长任务端点改走 job 池
- `db.py` 新增 `get_job_db()`（bind `SessionLocal`/job 池，finally close），与 `get_db`（API 池）分工明确。
- `main.py` 6 个持 `_mirror_guard()` 的端点 `Depends(get_db)` → `Depends(get_job_db)`：
  `/api/mirror/run`、`/api/mirror/retry/files`、`/api/mirror/retry/dirs`、`/api/mirror/rename`、
  `/api/mirror/tasks/poll`、`/api/mirror/cleanup`。
- 短查询端点（mirror_status / batch_status / config / overview 等）保持 `get_db`（API 池）不变。
- 前端契约不变，无需改页面。

### 四、验证（含反证）
- 新增 `tests/test_v2177_mirror_long_task_pool.py`（7 项）：get_job_db 走 job 池、退出必 close、
  get_db 仍在 API 池、6 个长任务端点均用 get_job_db、短查询端点仍用 get_db、导入与计数守门。
- 反证：回退源码后 5 项变红（get_job_db 不存在 / 长任务端点仍用 get_db / 计数为 0），
  另 2 项「短查询仍用 API 池」本就不受改动影响、保持绿；恢复后相关 31 项全绿。
- 全量 2600 passed（v2.1.76 的 2593 + 新增 7）；前端 build 通过。

### 五、部署与验证
- 升级 `IMAGE_TAG=v2.1.77` 重建容器。改动只在长任务入口的会话来源，**需重新触发一次镜像同步**才验证效果
  （当前页面看到的「卡住」是历史失败结果，发布不自动补跑失败轮次）。
- 观察点：点「立即同步」期间再用页面，API 池不再被打满（`/api/sc/*` 全 200、无 503）；
  诊断日志 `pool=` 里 API 池 checkedout 远低于 20；镜像同步正常跑完，`mirror_tasks` 出现新记录。
- 回滚 `IMAGE_TAG=v2.1.76`。
## v2.1.76 (2026-12-01)

> 排查「两京十五日（新上映）有更新却没重新推送」，线上只读定位到一条**完整断裂的链路**：
> 资源事件 → 更新窗口（`SCUpdateWindow`）这一步是通的，但**没有任何代码把窗口转成推送任务**，
> 全库 6235 个窗口全部停在 `status=open`。本版补上「窗口到期消费」，把补集/追更信号真正变成
> 一次追更推送，并给足防群推护栏（默认关闭 + 每轮限量 + 幂等）。

### 一、事故现场（线上只读实测，2026-12-01 12:30-21:35）
- 两京十五日 `work:两京十五日`：`tv/returning`，`release=2026-11-20`、`last_air=2026-11-23`，
  距 last_air 8 天 < 30 天 → 按 `_new_release_state` **仍算新上映**，会进 instant 候选。
- 作品有 14 个版本（v1 11-24 → v14 11-30 16:08）；逐版 diff：v11 补 E1-18 多源、
  v12 补 E19-20、v13 补 E21-26、v14 删 16 个重复源（v2.1.74 清理）。**补集是真更新**。
- `resources` 46 个成员（26 活动 E1-26 + 16 归档）；`resource_events` 46 条 =
  45 identified + 1 removed，12-01 09:16 又识别 3 个新集，全部 consumed。
- `distribution_events` **全库 0 条**；6 轮 scan_done 的 `change_events` 全 0 —— 追更事件通道没触发。
- `sc_publish_tasks` 仅 2 条 `kind=first`（11-29 03:04 published，priority=900 新上映插队），
  **无 kind=update**；`push_queue` 2 条 sent 已归档。

### 二、根因：更新窗口是死胡同（四段链路逐环验证）
1. 补集新集识别成功 → `emit_resource_event(type=identified)` → 分享中心 v2 的
   `merge_update_windows` 按 `(作品, 10 分钟)` 合并成 `SCUpdateWindow`，把事件 consumed。
2. 两京留下 **15 个窗口**（11-26~12-01），11-29 14:55 那次 E21-26 六集合并成 1 个窗口
   （keys=6）——**合并逻辑本身正确**，正是「按批次一次推」想要的效果。
3. 但全库 6235 个窗口 `status` 全为 `open`，**没有任何代码读窗口生成推送任务**。
   `run_cycle` 只做 sync → merge → plan → dispatch，窗口合并完就被遗忘。
4. 新上映 instant 通道只建 `kind=first`（dedup=`work_key:channel:first`），
   两京已首推 → skip；存量轮转 `_SlotIndex` 也只认 first。已推作品的补集因此永不重推。

### 三、修复：窗口到期消费 `dispatch_update_windows`（share_center_v2.py）
- 扫描 `status=open AND window_end<=now` 的窗口，按 id 正序（老的先）；每轮限量
  （`sc_update_window_push_batch` 默认 5），防止 6235 条存量一次性群推。
- 每窗口建一条 `kind=update` 任务（复用该作品仍有效的首推链接，不建新分享、不占首推名额），
  建 `QueueItem(status=pending, status_ext=submitted, push_reason=sc_v2, event_id=task.id)`，
  投递与终态回写沿用 publisher 现成链路。
- 代表资源按最新快照 `resource_ids_json` 取，复用 `_pick_representative` 挑「已识别+有海报」。
- 纯 removed/deleted 窗口、无代表资源、无可复用链接 → 跳过并标 consumed，不空转。
- 窗口处理完标 `status=consumed`，天然幂等；另有 `dedup_key=update-window:<窗口id>:<渠道>` 兜底。
- **默认关闭**：`sc_update_window_push_enabled=false`，升级后需显式开启才推——
  这是防「升级瞬间把 6235 条老窗口全部推出去」的总闸。开与限量均可在页面配置。

### 四、B 口径说明（用户确认的另一种「更新」）
「TMDB 出了新集但库里还没同步」→ 库里无新文件、物理上无可推内容，不该单独触发推送；
正确路径是等 A 库同步 → 镜像搬到 B → 识别成功 → 走本版窗口通道重推。B 是 A 的前置信号。

### 五、验证（含反证）
- 新增 `tests/test_v2176_update_window_push.py`（9 项）：默认关不推、到期推 update+队列项、
  未到期跳过、每轮限量、纯 removed 不推、无链接跳过、重复消费幂等、版本锁。
- **反证三轮全成功**：撤销默认关→`test_default_disabled_no_push` 红；撤销 consumed 标记→
  `test_due_window_pushes_update_task` 红；撤销限量→`test_batch_limit` 红（3 窗口一次性全推）。
  另注：幂等是双保险——即使不标 consumed，dedup_key 兜底也拦住重复建任务。
- 全量 2593 passed（v2.1.75 的 2584 + 新增 9）；前端 build 通过。

### 六、部署与验证
- 升级 `IMAGE_TAG=v2.1.76` 重建容器后，**默认不会推**。要启用追更重推，在配置里把
  `sc_update_window_push_enabled` 设为 true，并按需要调 `sc_update_window_push_batch`（默认 5）。
- 观察点：审计/`sc_publish_tasks` 出现 `kind=update` 任务；`sc_update_windows` 的
  `status=consumed` 增长；publisher 日志出现对应渠道的追更投递；`resources` 无新增分享链接。
- 存量 6235 个 open 窗口按每轮 5 个逐步消化（约 1247 轮），publisher 侧有节奏限流兜底，
  不会瞬间炸 TG。如需只推新窗口、存量全作废，把存量窗口批量标 consumed 即可（本次未做）。
- 回滚 `IMAGE_TAG=v2.1.75`。
## v2.1.75 (2026-11-30)

> v2.1.74 升级后**清理确实生效**——仙逆 218 个多余版本被真删（审计 files 26240→26022，
> B 库体积与 A 库差从 0.5T 收敛到 0.1T 内）。但线上验证时发现「删了却看不到」：
> docker logs 零条删除日志、审计与页面都没有 removed 数字、resources 台账行残留导致
> 每轮重复候选。本版专治这三项**可观测性 / 残留**问题，不动清理判据、不新增开关。

### 一、事故现场（线上只读实测，2026-11-30 18:13-18:19）
- `/api/health` = 2.1.74，三闸全开（mirror_mode=full / purge_extra_versions=true /
  max=100 / source_gone=true / prepass_enabled=true）。
- 仙逆季目录 `1972326710110773328` 实列 **169** 条（与 A 库 169 一致），旧 AAC
  `1972326725331632152` 不在、新 DDP `1974149369337790498` 在，E166 只剩 1 份；
  此前 252 条→169 条正好少 83，与台账外空态行 83 吻合。
- 最新 mirror_run 审计（10:19:30 UTC）`files` 26240→**26022**，净减 **218** 个文件，
  与 v2.1.71 dry-run 清单「218 个剧集配对可删」精确对上。
- 但 `docker logs | grep mirror1.1` **零条**；审计 detail 只写 media/new/done/unknown/
  renamed/pipeline；last_message 不回显 removed；resources 仍有 27799 空态行。

### 二、根因：三条观察通道全被堵死
1. **日志级别**：容器内 root logger = WARNING、handlers=[]、app.mirror effective=WARNING；
   清理成功那行用 `logger.info("[mirror1.1] 多余版本已删…")`，INFO 被级别直接过滤，
   `docker logs` 永远看不到。删除发生但日志零条。
2. **审计 / 页面不回显**：mirror_run 审计 detail 与 last_message 都不含
   `extra_version.removed` / `resources_orphan_purge.removed`，删了也没有项目内数字记录。
3. **台账行残留**：v2.1.74 删除只调 `api.delete_files`，不回写 resources 行；这些
   「文件已删、行还在且 clean_state=''」的条目下一轮又被 `_resources_orphan_candidates`
   当候选，每轮白列举（安全但浪费）。

### 三、实现（三项，均不动清理判据 / 开关）
1. **审计 + 页面回显**：mirror_run 审计 detail 新增 `purge` 段（extra_removed /
   resources_orphan_removed / source_gone_removed / resources_marked / dry_run）；
   last_message 新增「已清理多余版本 N 个文件」，dry-run 时回显候选部数避免「啥都没发生」错觉。
2. **日志升 warning**：两处「多余版本已删」（主循环 extra_version + 资源清单定位）
   `logger.info` → `logger.warning`，root=WARNING 下可见；删除低频，日志量可控。
3. **删后回写台账**：新增 `_mark_resources_purged(db, file_ids)`，删 B 库文件成功后把
   对应 `clean_state=''` 的 resources 行批量标 `cleaned` + 专门 reason
   「B库多余版本已删（资源清单定位）」，返回标记条数进统计。顶层 + setdefault 两处
   stat 均注册 `marked` 字段（吸取 v2.1.73 缺键 KeyError 教训）。
   - 用 `cleaned` 而非新造 `purged`：全局归档过滤器隐藏 cleaned 行（页面不显示幽灵）；
     `_resources_orphan_candidates` 只查 `== ''`（自动退出候选）；幽灵目录清理只认
     `clean_reason like 'B库内容已%'`（本处 reason 以「B库多余版本」开头，不误触）；
     v2.1.66 归档复活只认 source_name 命中 A 库 live（已删文件 A 库没有，不误复活）。

### 四、验证（反证做过）
- 新增 `tests/test_v2175_observability_and_purge_mark.py`（10 项）：只标空态台账外行、
  空输入 no-op、标记后退出候选、reason 不误触幽灵目录、不被 v2.1.66 复活、端到端删除
  后回写 + marked 统计、审计 detail 含 purge、last_message 回显、日志 warning、版本锁。
- **反证三轮**：① 把 `_mark_resources_purged` 改成 no-op → 3 项变红（回写 / 退出候选 /
  端到端）；② 审计 detail 去掉 purge 段 → `test_audit_detail_contains_purge` 变红；
  ③ 日志降回 info → `test_delete_logs_are_warning` 变红。三次恢复后全绿。
- 全量 **2584 passed**（v2.1.74 为 2574，新增 10 项正好对上）；前端 build 通过。

### 五、部署
- 升级：改 `IMAGE_TAG=v2.1.75` 重建容器。回滚 `IMAGE_TAG=v2.1.74`。
- 本版只改可观测性与台账回写，**不改变清理结果**；存量已删文件对应的 resources 行
  不会自动回填（v2.1.75 只对「本版之后新删」的行做标记），如需清理历史残留行另行处理。
- 观察点：删除时 `docker logs` 出现 `[mirror1.1] 多余版本已删 …归档 N 条资源行`；
  审计 detail 的 `purge.extra_removed` / `resources_marked` > 0；页面 last_message 出现
  「已清理多余版本 N 个文件」；下一轮 `_resources_orphan_candidates` 候选数下降。

## v2.1.74 (2026-11-30)

> v2.1.73 的两个 bug 确实修好了（镜像轮跑完、日志 0 异常），但**清理依然没触发**——
> 真正卡点浮出水面：extra 清理挂在 `probe_ids = all_medias[:50]`（按 id 硬切片、
> 无轮转），731 部作品里仙逆 id=200（第199位）这类后排作品永远扫不到。
> 用户拍板改用「**资源清单差集定位异常作品**」：不盲扫前 50 部，零网络全库精确定位。

### 一、事故现场与方案（线上只读实测，2026-11-30 17:21-17:26）
- 线上 v2.1.73 升级重跑：`last_run` 09:25 UTC（北京17:25）success，全程 mirror1.1
  日志 0 条——既无 `int+list` 也无 `max_pairing_rate` 异常（前两版 bug 确实修好），
  但也**没有一个「多余版本已删」**。
- 根因=覆盖缺口，非 bug：`probe_ids` 按 `all_medias[:50]` 硬切片、无轮转；仙逆 id=200
  排第199位，永远在窗口外。v2.1.71 文档里「靠滚动50部覆盖」的假设与代码不符。
- 用户方案：**用映射清单（resources 差集）快速定位异常作品，再对异常作品定位清理**。
  拍板判据=「台账配对+实列确认」（最安全），不采用「直接删」也不采用「先出清单」。

### 二、数据核查（纯只读，2026-11-30）
- resources 台账外空态行（`clean_state=''` 且 file_id 不在 `mirror_files.target_file_id`）
  共 **1781 行**；file_id 确为 B 库句柄（仙逆 E166 旧 AAC 实测在 resources 且真实存在于 B 库）。
- 关联路径：`dir_chain_json[1]`（作品根）= `mirror_media.target_dir_id`。勿用 parent_id
  （季目录）或 share_dir_id（时而是季目录）——都不稳定。仙逆 chain[1]=1972326699209797657
  命中 media id=200；完美世界同理。
- 502 行可关联到 15 部有台账作品（含仙逆 83、完美世界）；1279 行作品根无台账（整部
  没镜像的历史孤儿，如封神英雄榜），没有台账正主，护栏本就会拦，不碰。
- 抽查列 B 库：仙逆目录实列 252 条（台账外 83），台账台账外文件确实真实存在。

### 三、实现
- 新增纯函数 `_resources_orphan_candidates(db, rule, limit)`：纯 SQL + dir_chain 解析，
  按作品根关联 mirror_media，全库定位候选作品（残留多的优先），零网络。无台账正主的
  历史孤儿直接排除。
- prepass 新增独立清理段（source_gone 之后、ghost 之前）：对每个候选作品
  ① `_collect_b_listing` 列 B 库**二次确认**（列不完整一律跳过），
  ② 复用 `_plan_extra_version_purge` 判据（正主实存 + 集号配对 + anomaly 护栏），
  ③ 只对配对成功的 to_delete 执行 `api.delete_files`。
- 不新增开关：复用 `mirror_purge_extra_versions` + `mirror_purge_extra_versions_max`；
  真删仍受 `mirror_mode=full` + `complete` + 非 anomaly 三闸；显式 false 退回 dry-run。
- 顶层 prepass 初始化注册 `resources_orphan_purge` 全字段（吸取 v2.1.73 缺键教训）。
- removed 同步累加进 `extra_version.removed`，兼容既有看板字段。

### 四、验证（反证做过）
- 新增 `tests/test_v2174_resources_orphan_purge.py`（8 项）：dir_chain 关联、无台账排除、
  归档/台账内排除、排序限量、**端到端**（候选→列B库确认→配对删除，正主不删）、
  反证正主实存护栏、dry-run、版本锁。
- **反证**：把实现改成「绕过判据直接用 resources orphan_files 删」（即用户没选的方案），
  `test_no_live_keeper_blocks_delete` 立即变红（唯一副本 OLD166 被误删），恢复复绿。
- 全量 **2574 passed**（v2.1.73 为 2566，新增 8 项正好对上）；前端 build 通过。

### 五、部署
- 升级：改 `IMAGE_TAG=v2.1.74` 重建容器。回滚 `IMAGE_TAG=v2.1.73`。
- 重建后下一轮同步或启动补跑即按资源清单定位清理，无需改开关。
- 观察点：日志出现 `[mirror1.1] 多余版本已删 <作品>：N 个文件（资源清单定位）`，
  `prepass.resources_orphan_purge.candidate_works≈15 / removed>0`；
  仙逆 B 库文件数从 252 降到约 169。1279 行无台账历史孤儿不自动删（进人工清单）。
- 安全不变：真删仍受 full + 完整 A 树 + 非 anomaly 三闸 + 正主实存判据。

## v2.1.73 (2026-11-30)

> 热修：v2.1.71 引入、v2.1.72 暴露的**第二处同类 bug** —— 观测字段缺键再次在
> 删除动作之前抛异常被吞。用户升级 v2.1.72 重建后跑了一轮，日志仍只有一条：
> `[mirror1.1] 多余版本判定异常（不阻断同步）work:蜘蛛侠崭新之日：'max_pairing_rate'`。
> 本版补齐初始化键 + 读取加防御，并用**行为级端到端测试**锁死删除路径。

### 一、事故现场（线上只读实测，2026-11-30 17:03）
- 线上 `/api/health`=v2.1.72，容器 healthy、Up 7 min；`last_run` 09:02 UTC（=北京17:02）
  `last_status=success` —— 用户"刚才运行的一次"确实跑完了镜像轮。
- 但近 20 分钟 `[mirror1.1]` 清理日志仍只有 1 条，且是异常：
  `多余版本判定异常 work:蜘蛛侠崭新之日：'max_pairing_rate'`（KeyError）。
- 结论：v2.1.72 修好了 unresolved 类型错，但暴露出下一处——真删**依旧一次都没执行**。

### 二、根因（同一模式的第二处）
- v2.1.71 加的观测字段 `max_pairing_rate` / `max_extra_ratio` 只写进了
  `prepass.setdefault("extra_version", {...})` 的**默认值**，而 prepass 顶层初始化
  的 `extra_version` 字典漏了这两个键。
- `stats["prepass"]` 一开始就带着这份顶层 dict，`setdefault` 返回的是已存在的旧
  dict（无这两个键）→ `_xv_stat["max_pairing_rate"]` 读取即 KeyError。
- 该行仍位于删除动作 `await api.delete_files()` **之前** → 异常被外层 except 吞成
  "不阻断同步"，任何有 extra 的作品都走不到删除。

### 三、修复（两处，防御式）
- 顶层 `extra_version` 初始化补齐 `max_pairing_rate` / `max_extra_ratio`（=0.0）；
- 读取改用 `_xv_stat.get("max_pairing_rate", 0.0)`，兼容任何历史/外部注入的缺键字典。
- 判据/护栏/开关/删除动作/三道总闸一字未动。

### 四、验证（行为级端到端 + 反证）
- 新增 `tests/test_v2173_observability_keys_crash.py`（3 项）：**真正调用**
  `reconcile_mappings_prepass` 走 extra_version 分支，构造 B 库正主 + extra 双版本，
  断言 `api.delete_files` 被调用、extra 文件在删除列表、`removed>=1`、观测键存在。
  这是 v2.1.72 锚点式测试漏掉的那类 bug —— 端到端测试任何删除前的异常都会让它红。
- **反证**：临时撤销两处修复 → 日志重现线上那条 `'max_pairing_rate'`，端到端测试
  立即变红且 `api.delete_files` 未被调用；恢复后复绿。
- 全量 **2566 passed**（v2.1.72 为 2563，新增 3 项正好对上）；
  前端 `npm run build` 通过，产物含 v2.1.73。

### 五、部署
- 升级：改 `IMAGE_TAG=v2.1.73` 重建容器。回滚 `IMAGE_TAG=v2.1.72`。
- 重建后下一轮同步或启动补跑即可真删，无需改任何开关。
- 观察点：日志出现 `[mirror1.1] 多余版本已删 <作品>：N 个文件`，且**不再**出现
  `多余版本判定异常`；`prepass.extra_version.removed > 0`。
- 安全不变：真删仍受 `mirror_mode=full` + 完整 A 树 + 非 anomaly 三闸；配对成功率
  护栏防误删唯一副本；显式设开关 false 仍可退回 dry-run。

## v2.1.72 (2026-11-30)

> 热修：v2.1.70 引入、v2.1.71 继承的**致命 bug** —— 多余版本真删功能从上线起
> 一个文件都没删成。用户升级 v2.1.71 重启后发现日志只有一条
> `多余版本判定异常：unsupported operand type(s) for +=: 'int' and 'list'`，
> 仙逆等作品重复集纹丝不动。本版只修这一处，不动判据/开关/护栏/页面。

### 一、事故现场（线上只读实测，2026-11-30 16:3x）
- 线上 `/api/health` = v2.1.71，容器 healthy；两清理开关 runtime_config 实测均为 true，
  `mirror_mode=full`、`mirror_prepass_enabled=true`。镜像轮确实在跑：
  `last_run` 从 08:53 UTC 前一轮推进到 08:35→（补跑）→ 已更新，`last_status=success`。
- 但近 60 分钟镜像日志里 `[mirror1.1]` 清理标记只有 1 条，且是异常：
  `[mirror1.1] 多余版本判定异常（不阻断同步）work:蜘蛛侠崭新之日：`
  `unsupported operand type(s) for +=: 'int' and 'list'`。
- 结论：自动清理的“触发”没问题，是”执行”环节一进判定就崩，被 except 吞成
  “不阻断同步”，所以 v2.1.70/.71 两版的 B 库多 0.5t 治理实际零效果。

### 二、根因（一行类型错配，藏了两版）
- `_plan_extra_version_purge()` 返回的 `out["unresolved"]` 是**明细 dict 列表**
  （`[]` 初始化 + `.append({file_id,name,size,reason})`）。
- prepass 累加器 `_xv_stat["unresolved"]` 是 **int 计数口径**（初始化为 0，
  供看板显示“无法判定的条目数”）。
- v2.1.70 在 `for _k in ("files_total","extra","candidates","no_ep",
  "unresolved","truncated"): _xv_stat[_k] += _xv[_k]` 这条循环里把 unresolved
  一并 `+=`，等于 `0 += [{...}, ...]` → `TypeError: int + list`。
- 该循环位于真正删除动作 `await api.delete_files(_ids)` **之前**，异常被外层
  `except Exception` 吞成“不阻断同步”并 `continue` 到下一部 → 任何一部只要有
  extra 文件，就永远走不到删除。v2.1.70 默认 false 时无人察觉，v2.1.71 开真删后
  问题暴露为“开关开了却一个都不删”。

### 三、修复（一处）
- `mirror.py` prepass 累加：把 `unresolved` 从 `+=` 循环里摘出，改为
  `_xv_stat["unresolved"] += len(_xv["unresolved"])`，保持 prepass 的 int 计数口径；
  其余字段累加不变。判据、护栏、开关、删除动作、总闸一字未动。

### 四、验证（反证做过）
- 新增 `tests/test_v2172_unresolved_purge_crash.py`（4 项）：
  ① 旧写法 `int += list` 必抛 TypeError（复刻线上那条异常）；
  ② 修复后按 len 累加不崩、计数口径正确；
  ③ 源码锚点确认 unresolved 不再混进 `+=` 循环、且 len 累加行在删除动作之前；
  ④ 端到端：有 extra + unresolved 的作品能产出 to_delete 且累加不抛异常。
- **反证**：把源码临时改回旧的 `+=` 写法 → 2 项守护测试立刻变红（源码锚点 +
  删除可达性），还原后复绿。
- 全量 **2563 passed**（v2.1.71 为 2559，新增 4 项正好对上）；
  前端 `npm run build` 通过，产物含 v2.1.72。

### 五、部署
- 升级：改 `IMAGE_TAG=v2.1.72` 重建容器。回滚 `IMAGE_TAG=v2.1.71`。
- 重建后下一轮镜像同步（或启动补跑）即可真正开删，无需再改任何开关。
- 观察点：日志出现 `[mirror1.1] 多余版本已删 <作品>：N 个文件`，且不再出现
  `多余版本判定异常`；`prepass.extra_version.removed > 0`。
- 安全不变：真删仍受 `mirror_mode=full` + 完整 A 树 + 非 anomaly 三闸；
  配对成功率护栏照旧防误删唯一副本；显式设开关 false 仍可退回 dry-run。

## v2.1.71 (2026-11-30)

> 彻底解决 v2.1.70 遗留的「B 库多 0.5t」：**止血 + 防复发一起做**。
> 用户拍板「换版本即删旧文件」+「两件事一起发一个版」。只改镜像清理链路，
> 不动门禁/队列/分享/页面；真删仍受 `mirror_mode=full` + 完整轮次 + anomaly 护栏三闸约束。

### 一、事故现场（线上只读实测，2026-11-30）

| 项 | 实测 |
|---|---|
| 线上版本 | `/api/health` 实读 **v2.1.70**（已部署），当天 06:53 跑过一轮成功同步 |
| A 库 vs B 库体积 | A **63.6868 TiB**（26096 文件）vs B **64.0985 TiB**（26240 文件），多约 0.5t |
| 孤儿文件 | **222 个**「B 有、台账 `mirror_files.target_file_id` 无、`resources.clean_state` 空」的旧版本，469.59 GiB（实时列举 + 台账差集实测） |
| E166 铁证 | A 仅 1 份中文名 1.38GiB；B 有 2 份——新版 `...DDP 2.0.mkv` 1.38GiB（台账 id 26104）、旧版 `...AAC 2.0-ColorWEB.mp4` 1.18GiB（**台账命中 0 行**）。旧版 first_seen 11-24，新版 11-29 重建 |
| 集中分布 | 仙逆 84 集 97.57GiB、繁华落尽 66 个 111.7GiB、两京十五日 16 个 54.9GiB 等约 15 部作品 |

### 二、根因（v2.1.70 为什么清不动）

v2.1.70 内置了 `_plan_extra_version_purge`（同集多版本清理），但两处让它形同虚设：

1. **开关默认 `false`**：`mirror_purge_extra_versions` / `mirror_purge_source_gone` 都只统计不删；
2. **护栏误伤**：`extra>20 且占比>50%` 整部跳过——繁华落尽 66/100=66% 全是真实多版本，
   被误判成「列目录异常」永远清不掉（111.7GiB）；
3. **上限过低**：`max_delete=20`/部，仙逆一部 84 个要 5 轮；
4. 旧版本落在三不管盲区：C 类按作品级判（整部还在不动）、A 类只判「B 少」、归档对账看
   `clean_state`（旧版本是空态正常行）。

### 三、收口（本版改动）

**① 护栏改用配对成功率（止血核心）**
`_plan_extra_version_purge` 的 anomaly 护栏从「extra 占比>50% 直接跳过」改为
「**配对成功率 >= 80%**」：extra 里能解析集号、且每集都配到「台账 synced 正主且正主实存于
B 库」的比例够高，就判定真实多版本（占比再高也清）；配不上才判异常整部跳过。
旧护栏的本意（防列目录出错误删唯一副本）由「配对成功率 + 正主实存」双重保留。
真机覆盖率实测：222 个孤儿中 **218 个（406GiB）可判**、4 个解析不出集号进人工清单、
0 个无正主；繁华落尽 66 个、仙逆 83 个均可判。

**② 默认值口径反转（防复发）**
`mirror_purge_extra_versions` / `mirror_purge_source_gone` 默认 `false → true`：完全镜像模式下
自动回收「A 已删源、B 留旧版本」的三不管文件。真删**仍需** `mirror_mode=full` + A 树完整
（`complete=True`）+ 非 anomaly 三闸同时成立；半镜像模式恒不删；想先观察可显式设 false 退回 dry-run。
`mirror_purge_extra_versions_max` 默认 `20 → 100`（仙逆一部 84 个一轮清完）。

**③ 观测字段**：`prepass.extra_version` 新增 `pairing_rate` / `max_pairing_rate` /
`max_extra_ratio`，日志可核对护栏是否按新口径生效。

**不做全库覆盖**：提高 `mirror_prepass_max_media`（50→100）会让每轮 B 库列目录请求翻倍
（线上已 1479 次/轮），有接口风暴风险。改为靠每轮滚动的 50 部预算自然覆盖——
孤儿集中约 15 部作品，几轮内清完，零额外接口开销。

### 四、验证

- 新增 `tests/test_v2171_purge_guard_and_defaults.py`（10 项）：繁华落尽 66/100 可判、
  仙逆 84 集一轮清完、配对成功率字段、低配对成功率反证、正主不在 B 实列反证、
  默认值口径、full+complete 总闸、dry-run 退路、版本锁。
- **反证做过**：把护栏临时改回旧「占比>50% 直接跳过」，`test_fanhuajian_66_of_100_is_purgeable`
  立即变红（误报「配对成功率不足(100%)」），还原后复绿——证明测试真覆盖护栏缺陷。
- `tests/test_v2170_extra_version_purge.py::test_switches_default_off` 改为
  `test_switches_default_on_in_full_mirror`（跟随 v2.1.71 口径反转，历史背景留 docstring）。
- 前端 `npm run build` 通过；全量 **2559 passed, 0 failed, 0 error**（分块 ALL_GREEN）。

### 五、边界与回滚

- **部署后先 dry-run 核对再真删**：发版后不立即重建容器；先用只读实测的 222 个孤儿清单
  给用户核对（作品/集数/体积/A 是否有源），确认后才重建容器触发自动清理；分批放量。
- 护栏始终生效：源已删候选占比过高、或多版本配对成功率不足时，本轮一条都不删。
- 半镜像模式（`mirror_mode=half`）下任何删 B 库动作都不执行，只统计。
- 回滚：`IMAGE_TAG=v2.1.70`（回滚后清理开关回到默认 false，不会再自动删）。

---

## v2.1.70 (2026-11-30)

> 用户口径：「A 库已不存在的多版本文件也需要做清理」。
> 补两条此前**没有任何代码路径覆盖**的清理。默认都只统计不删（dry-run），
> 先看清单再决定动手。

### 一、问题：三条清理路径交叉盲区（真机实锤）

仙逆 E166 在 B 库有两份，A 库只剩一份：

| | A 库 | B 库·新版 | B 库·旧版 |
|---|---|---|---|
| 文件 | `仙逆.2023.S01E166…` | `Renegade Immortal…DDP 2.0.mkv` | `Renegade Immortal…AAC 2.0-ColorWEB.mp4` |
| 体积 | 1.38 GiB | 1.38 GiB | **1.18 GiB** |
| 台账 | 有源 | 有行（正确） | **命中 0 行** |

三条路径全部绕过它：

1. **C 类按作品级判定**（`mirror.py` `if complete and not in_a and wk not in a_work_keys`）——
   整部作品还在 A 库就整段不进；
2. **A 类缺集判定只判「B 少」**（`b_file_count < len(synced_a_rows)`）——
   B 库文件数 **多于**台账时直接不判，多出来的那份没有任何分支接住；
3. **归档对账按 `clean_state` 走** —— 旧版本在资源库里是空态，不会被标记。

结果：文件无人引用、永久占盘。同类作品实测 45 个目录 / 44 部作品存在该现象。

### 二、新增两条清理（判据各自独立）

| | 清理一：A 源已删的台账行 | 清理二：B 库同集多版本 |
|---|---|---|
| 覆盖 | 单集源文件在 A 库消失、但作品还在 | A 库只剩一份、B 库留了两份 |
| 判据 | `status=synced` 且 `source_file_id ∉ A 树` 且 `target_file_id` 非空 | B 库实存文件不在台账，且**该集在台账已有可用正主** |
| 动作 | 删 B 文件 + 行标 `superseded`（不物理删行） | 只删多余那份，台账认的正主不动 |
| 开关 | `mirror_purge_source_gone`（默认 **false**） | `mirror_purge_extra_versions`（默认 **false**） |
| 预算 | `mirror_purge_source_gone_max`（默认 200） | `mirror_purge_extra_versions_max`（默认 20，单部作品） |

### 三、防误删设计（本版重点，缺一不删）

**清理二的三重判据**：
1. 该 B 文件不在台账 `target_file_id` 里（否则它才是正主，不能动）；
2. 能解析出集号（解析不出 → 只进人工清单，绝不猜）；
3. **台账里该集已有 synced 行，且那一行的 `target_file_id` 确实存在于 B 库实列中** ——
   这一步防的是「台账记着一个早已不存在的 fileId，而眼前这份才是真身」。
   台账失效时删掉眼前这份，就是把唯一副本删了。

**两道比例护栏（与开关无关、始终生效）**：
- 清理一：候选占参与判定行数 **超三成** → 疑似 A 树枚举不完整，本轮一条都不删；
- 清理二：多余文件占实存 **过半且超过 20 个** → 疑似列目录出错或台账大面积没回填，整部跳过。

**其它总闸**：`mirror_mode=full`（半镜像下只管统计）、`complete=True`（A 树完整）、
`verified=True`（B 库列目录完整可信）。任一条不满足都只统计不动手。

### 四、重构：B 库列举拆成两层（严格等价）

`_b_file_candidates` 拆为 `_collect_b_listing`（递归列目录，返回**未去重的原始文件条目**）
+ `_candidates_from_items`（压成查表）。原因：`candidates` 是
`{归一化名:size → fileId}` 的字典，**同名同 size 会互相覆盖**，做「B 库到底有哪些文件」
的对账时会丢信息。

`_b_file_candidates` 对外行为一字不变，prepass 与清理二共用同一次遍历，**接口开销与改前相同**。

新增 `tests/test_v2170_extra_version_purge.py`（16 项），覆盖拆分等价性、两条清理的判据、
五道护栏与 dry-run 默认值。判据本身写成纯函数 `_plan_extra_version_purge` /
`_plan_source_gone_purge`（不碰网络、不写库），测试直接对拍它们的返回结构。

全量 **2549 passed / 0 failed**（v2.1.69 为 2533，本版新增 16）。

**反证（逐项回退 → 必须报红 → 还原）**：
| 回退项 | 结果 |
|---|---|
| 去掉「台账正主必须实存于 B 库」校验 | `test_extra_version_requires_live_keeper` 红 |
| 去掉「源已删超三成」护栏 | `test_source_gone_anomaly_guard` 红 |
| 去掉「多余文件占比过半」护栏 | `test_extra_version_anomaly_guard_blocks_mass_delete` 红 |
| `_b_file_candidates` 塞回自己的遍历实现 | `test_b_file_candidates_is_pure_delegation` 红 |
| 两个清理开关默认改成 true | `test_switches_default_off` 红 |

### 五、怎么用（先 dry-run）

1. 部署后先跑一轮同步，看准备页/同步结果里的两个统计：
   - 「源已删 · 候选 N」——A 库源文件已消失、B 库文件仍留着的行数；
   - 「多余版本 · 候选 N / 待人工确认 M」——B 库同集多份里可自动判定的与需人工看的。
2. 核对无误后再把 `mirror_purge_source_gone` / `mirror_purge_extra_versions` 设为 `true`。
3. 想先看清单不动手，保持默认 `false` 即可，统计照常输出。

回滚：`IMAGE_TAG=v2.1.69`。

## v2.1.69 (2026-11-29)

> 第二轮审计收口，用户口径：「1、2、3 一起完成后再发版」——
> ① 冗余/低效代码**等价**优化 ② 全局 0 调用死代码清理 ③ 安全低危三项修复。
> 三项都做在同一版里，**全部经等价性证明 + 反证**；只有登录限流与两处脱敏是
> 用户明确要求的行为加固（前者只在连续输错时生效，正确密码任何时候都能登）。

### 一、冗余/低效代码的等价优化（7 项）

审计清单里 8 项，实际改 7 项、2 项经核实无需改动（见本节末）。

| # | 位置 | 原写法 | 改成 | 等价性 / 收益 |
|---|---|---|---|---|
| 1 | `publisher.py` 已发送项预载 | 查已发送队列项后**逐条 `db.get(Resource)`** 再算作品键 | 一次 `JOIN` 取「目录 / TMDB / 类型 / id」四列直接算键 | 真机每轮 **469 次单行查询 → 1 次**。`if sres:` 本就在丢弃「资源已不存在/已归档」，INNER JOIN 丢的是同一批行（`db.get` 对归档行返回 `None` 已实测） |
| 2 | `main.process_change_events` | 为找几部作品把**整张 resources 表**实例化成实体 | 先 6 列投影建「作品键 → id」索引，事件命中才按 id 取实体 | 真机 27462 行 × ≈5 KiB → 一次性峰值 **+120 MiB** 变几百 KB；分组内容、成员顺序、代表资源判定逐项相同 |
| 3 | `main._recheck_gated_push` | 同上全表实体化（每次改名批次后都跑） | 同一索引，先剔除已入队作品再按 id 取实体 | 同上；真正需要实体的只剩「未入队且门禁可能已通过」的那几部 |
| 4 | `main.batch_library` `set_finish` | 全表实体化写在 **`for rid in p.ids` 循环体内** → 选 N 部就 N 遍全表 | 整批复用同一份投影索引，按作品键取成员 | **O(n²) → O(n)**；批量勾选几十部时不再把内存顶穿 |
| 5 | `main.mirror_level_detail` | 每行一次 `query(MirrorFile).count()`（limit=500 → 最多 500 次往返） | 一次 `GROUP BY media_id` 同时取「文件总数」与「失败数」 | 500 次往返 → **1 次**；两条谓词与原来逐字相同 |
| 6 | `share_center_v2.recompute_version_metadata` | `select(SCLibraryVersion)` 把**全部版本行连 `metadata_json` 一起**实例化 | 3 列窄投影先定位「每作品最新版本 id」，再按 id 取实体 | 1238 条实体 → 692 条；判断逻辑（取 version_no 最大、并列保留先出现）与键顺序逐字不变 |
| 7 | `push_gate.find_mirror_media` 标题兜底 | 为按标题匹配把**整张映射表**实例化成实体 | 2 列投影先筛 id，再按 id 取实体返回 | 726 行实体 → 2 列；返回值仍是实体列表，命中结果不变 |

**核实后不改的 2 项**（审计清单有、实际不成立）：
- `main.mirror_status` 的「全表补名字」已在 **v2.1.54** 改成两列投影，本版无需再动；
- `push_gate._files_english_ok` 的 `select(MirrorFile)` 带 `media_id == media.id` 谓词，
  是逐作品查询、**不是全表扫描**（真机每部约 35 行）。改它属于重写门禁取值路径，
  收益小、风险大，不做。

**新增 `tests/test_v2169_audit_round2.py`（17 项）**，做法是把「旧写法」原样重写在
测试里，用真实数据同时跑新旧两条路径断言全等——谁把新写法改坏，对比当场就红。
- `_work_group_key` 三个分支（目录 / TMDB / 文件）+ 空值 0 值全等；
- 已发送项预载：JOIN 版 vs 逐条 `db.get` 版映射全等（含「归档行两边都必须丢弃」）；
- `_work_member_index` / `_work_members_by_key` vs 全表实体分组全等（含**成员顺序**）；
- `mirror_level_detail` 的 files / failed_files vs 逐行 `count()` 全等；
- `recompute_version_metadata`：只改最新版本、历史版本一字不动。

**反证（逐项回到旧写法 → 必须报红 → 还原）**：
| 回退项 | 结果 |
|---|---|
| `_recheck_gated_push` 改回全表实体 | 静态守护 1 红 |
| `batch_library` 改回循环体内全表 | 静态守护 1 红（同上一条用例） |
| `publisher` 改回逐条 `db.get(Resource, srid)` | AST 守护 1 红 |
| `mirror_level_detail` 改回逐行 `count()` | 1 红 |
| `recompute_version_metadata` 改回整表实体 | 1 红 |

> **一处自我纠错（如实记录）**：`recompute_version_metadata` 这条用例第一版写的是
> 「`checked == 2`」，但旧实现逐条更新后 `len(latest)` 同样是作品数 —— 新旧都等于 2，
> **根本区分不出优劣**，属于假反证（实测把代码改回旧写法仍然全绿）。已改为直接检查
> 真实 SQL：凡是查 `sc_library_versions` 且带 `metadata_json` 的语句**必须带 WHERE**，
> 旧写法没有 WHERE，回归立刻报红。其余 4 条反证一次即红，未发现同类问题。

### 二、死代码清理（10 处，全仓调用数确认为 0）

| 模块 | 符号 |
|---|---|
| `db.py` | `rowdict` |
| `mirror.py` | `_resolve_b_dir`、`_work_dir_of` |
| `share_center_v2.py` | `_fallback_window`、`_assign_peak_windows`（自 v2.1.53 起段位改由 `_assign_category_windows` 决定，旧口径废弃） |
| `tmdb.py` | `genre_label`、`identify_by_filename` |
| `share_link.py` | `mark_manual_review` |
| `main.py` | `_normalize_work_name` |
| `tg_stats.py` | `close_client` |

**核实方式**：全仓 `grep`（含 `tests/`、前端、脚本、CI 配置）+ 排除字符串/`getattr`
动态引用后，这 10 个符号只剩定义行本身。两处「疑似引用」经核实是**测试函数名子串巧合**
（`test_assign_peak_windows_by_preference` 实际调的是 `_assign_category_windows`，
`test_normalize_work_name_memoized...` 调的是 `utils.normalize_work_name`），不是调用。

**删除后复查**：`PEAK_SEGMENT_ORDER` / `_target_children_cached` / `_window_overlaps_quiet` /
`LINK_MANUAL_REVIEW` / `_CLIENT_LOCK` / `_session_path` 等相邻符号仍有其它调用方，
**没有**因这次删除产生新的孤立代码。

### 三、安全低危三项收口

| # | 问题 | 处理 |
|---|---|---|
| 1 | `custom_bot_token` 明文回显 | `/api/tg/extra-config` 读取与保存的响应**都不再吐 token**（固定空串），另给 `custom_bot_token_set` 供页面判断「历史上配过」。该键自 v0.9.2 起已不参与发送、保存时本就清空，存量旧值此前会被原样送到浏览器 |
| 2 | `str(exc)` 直出 | 新增 `utils.scrub_secrets()`（抹 `token` / `api_key` / `password` / `Bearer xxx` 等凭据 + 截断 300 字），与既有 `scrub_upstream_internals()`（去上游服务名/接口路径）串联成 `_safe_error_text()`，应用于光鸭授权 / 短信登录 / OpenAPI 验证 / `tmdb.test_connection`。**保留「说了什么事」**，只抹敏感值 |
| 3 | 登录无失败限流 | `/api/auth/login` 增加进程内滑动窗口：同一来源 **5 分钟内失败满 5 次 → 429**，锁定期间给出剩余秒数；**登录成功立刻清零**。只统计「真的比对过密码且失败」，弱口令/占位符的 503 不计（那是部署没配好，不该让正常用户等冷却）。限流键取 `X-Forwarded-For` 首段（隧道/反代场景），键数上限 1024 防被随机头撑爆 |

### 四、验证与回滚

- 全量 **2533 passed / 0 failed**（2516 + 新增 17）。
- 前端 `npm run build` 通过；本版**未改任何前端逻辑**（只跟随版本号联动构建产物）。
- 测试夹具补一处加固：`conftest` 的 autouse 清理里加入 `_login_fails.clear()`，
  避免「前一个用例连输错几次」把后面正常登录的用例挡成 429（跨用例假红）。
- **回滚**：`IMAGE_TAG=v2.1.68`。本版**无数据库结构变更、无配置项变更、无接口契约变更**
  （唯一可见差异：登录连续输错 5 次会返回 429；`custom_bot_token` 不再回显）。

## v2.1.68 (2026-11-29)

> 一次全面代码审计的收口：**修两个「功能写了却从未执行」的致命 bug** + **四项
> 100% 等价的性能/安全优化**。用户口径：「100% 不影响功能的前提下优化；能 100%
> 保证功能不变就直接发版，有功能变化由我决策」——两个 bug 修复经用户拍板一起发。
> 只改后端 3 个文件 + 补测试，不动前端、不动页面、不动任何业务判据。

### 一、两个「从未执行」的 bug（真机反射实证，2026-11-29 容器 v2.1.67）

| # | 位置 | 问题 | 后果 |
|---|---|---|---|
| 1 | `mirror.py:1348` | `from .db import include_archived`，但函数定义在 `models.py` | 每轮 `ImportError` 被外层 `except` 吞成「不阻断同步」→ v2.1.67 声称的**存量幽灵目录清理从未执行过** |
| 2 | `main.py:849/4740` | 调裸名 `recompute_version_metadata(...)`，但 main.py 从未导入（定义在 `share_center_v2`） | 两处 `NameError` 被 `except` 吞掉 → v2.1.57 的**作品元数据回填两条链路都没跑过** |

**运行时反射实证**：`hasattr(main,'recompute_version_metadata')=False`、
`hasattr(share_center_v2,'recompute_version_metadata')=True`、main 的 import 绑定集合无该符号。
`recompute_version_metadata(dry_run=True)` 修复后实测：**692 个版本里 595 个需要修正**
（快照标题仍是单集文件名 / 季目录），印证功能确实从未生效。

**收口**：
- `mirror.py` 改 `from .models import include_archived`。
- `main.py` 两处改模块限定调用 `share_center_v2.recompute_version_metadata`（与既有
  `test_v2157` 的口径一致，不新增名字绑定）。
- 新增 `tests/test_v2168_dead_feature_fixes.py`（6 项）：静态 AST 断言「无裸名调用、
  模块限定计数=2、import 正确」+ 运行时反射「能解析到真函数」，**防再次断链**。
  反证：回退任一处 → 3 项精准变红。

> 说明（用户已知）：这两处修复属**功能启用**而非等价改动——幽灵清理会在下一轮镜像
> 扫描探测 6 个归档目录、确认空壳才删（默认真删）；元数据回填首次执行会改写 595 个
> 版本快照的展示元数据（只改 `metadata_json`，不造新版本、不动指纹、不删数据）。

### 二、四项 100% 等价优化（功能不变，全量 2516 passed）

| 项 | 位置 | 优化 | 等价性证据 |
|---|---|---|---|
| **sync 循环 N+1 消灭** | `share_center_v2.py` | 三类逐作品只读判定改 `_sync_preload()` 一次性预载 | 容器实测：**2076 次查询 → 2 次，834.7 ms → 18.6 ms，提速 44.9x**；测试用乱序多版本数据证明索引与逐条查询结果全等 |
| **ensure_defaults 双调用去重** | `main.py` cycle 线程 | 删掉外层那次（`run_cycle` 内已有同一幂等调用） | 两次紧邻、同 session、纯幂等；只省每轮 27+ 查询，初始化语义不变 |
| **`_work_key` 重复计算** | `main.py:5766` | 纯函数 `_work_key(x)` 从 2.5 万行列表推导里提到循环外 | 判据不变，省 2.5 万次无谓调用 |
| **鉴权恒定时间比较** | `main.py` `check_admin` 回退路径 | `!=` → `hmac.compare_digest`（与登录接口口径一致） | 比较结果完全相同，只消除时序侧信道 |

**新增 `tests/test_v2168_sync_preload_equiv.py`（3 项）**：两个独立内存库分别跑
逐条版与批量版，比对 ownership（含 ORM 身份可写回）/ 指纹判重 / 最大版本号全等。
反证：把 `max` 改成取首条 → 等价性测试立刻抓到（latest_no 1 vs 3）。

### 三、验证与回滚

- 全量 **2516 passed / 0 failed**（含新增 11 项）；两处 bug 修复均做过反证（回退→变红→还原）。
- **回滚**：`IMAGE_TAG=v2.1.67`。本版无数据库结构变更、无配置项变更。

## v2.1.67 (2026-11-28)

> 把 B 库空目录壳清理**内置为项目自身能力**，废弃 v2.1.66 的独立脚本。
> 用户口径：「不是要单独的清理脚本，我需要让项目本身有这种能力」；拍板「镜像同步轮 C 类里」+
> 「默认开真删」+「C 类与存量幽灵都做」。只改镜像同步链路，不动门禁/队列/分享/页面。
> 按用户指令「并入另一个任务一起发版」，本版同时合并另一路**内存优化**（热路径窄投影、
> SQLite 连接池 page cache 回退、glibc 堆回收、GC 冻结），两路一次发版。

### 一、事故现场（线上只读探针 + 容器实测，2026-11-28 23:5x）

| 项 | 实测 |
|---|---|
| 线上版本 | `/api/health` 实读 **v2.1.66**（已部署），但诉讼女王 B 库空壳仍在 |
| 脚本进不了容器 | `/app/scripts/purge_empty_archived_dirs.py` **不存在**——Dockerfile 只 COPY 了 `docker-entrypoint.sh`，从不 COPY scripts/ 目录（v2.1.58 的 rebuild_work_shares.py 同样进不去） |
| 复活没触发 | 容器 23:38 才启动；定时扫描 cron `0 */6 * * *`，`last_run=14:48` 在部署前；批次 283 仍 running、对账门槛未满足 → 日志无任何复活记录 |
| C 类覆盖缺口 | 诉讼女王 `mirror_media=0`、无任何映射指向其 B 目录；24 个归档 B 目录中 **22 个无映射幽灵**，C 类遍历 `select(MirrorMedia)` 100% 扫不到 |

### 二、根因

1. v2.1.66 把清理做成独立脚本 + Dockerfile 不打包 scripts/ → 脚本发版了但容器里跑不了。
2. C 类删除只处理有 mirror_media 映射的作品，存量无映射幽灵目录（诉讼女王）进不了 C 类。

### 三、收口（本版改动）

**内置清理函数 `mirror._purge_empty_b_dir_tree(db, api, root_dir_id)`**
- 递归列举整棵子树（≤4 层）确认**文件数恰好为 0** 才判空；列举失败 / 超深 / 未知 resType 一律整棵跳过。
- 后序删（子目录先、父目录后），每删一个前**重新列举确认该层仍为空**，防运行期新写入误删。
- 删后轮询 taskId=status=2 且 detail.code=0 才算删成；单目录失败只记录、不中断整轮。
- 开关 `runtime_config.mirror_purge_empty_dirs` **默认 true（真删）**，设 false 只统计不删（dry-run）。
- 只动网盘目录，不改库内任何行（归档历史、mirror_media、mirror_files 都不碰）。

**两处调用（共用同一函数）**
- **C 类（防新增残留）**：删完 B 库文件后，**先轮询删除任务落地**再判空目录（否则撞上未删完的文件误判非空），
  再对 `media.target_dir_id` 调清理；target_dir_id 在清清单前捕获。
- **存量幽灵扫描（清历史遗留）**：prepass 里用已归档行（`clean_state=cleaned` + clean_reason 前缀匹配）
  的 distinct `share_dir_id` 作候选，要求完整 A 树 + 完整轮次（complete），数量上限
  `mirror_purge_ghost_dirs_max` 默认 50；覆盖诉讼女王这类无映射存量。

**废弃**：删除 `scripts/purge_empty_archived_dirs.py` 与其测试（逻辑已内置，避免两套并存）；
Dockerfile 不改（无需脚本进镜像）。v2.1.66 的复活逻辑 `main._revive_archived_with_a_source()` 保留有效。

### 四、合并内存优化（另一路任务并入本版，按用户指令一次发版）

**现场数据**（另一路任务容器内实测，2026-11-29，记录于 `tests/test_v2167_memory_projection.py`
文件头）：v2.1.66 容器跑 17 分钟 RSS 1.33 GB / VmHWM 1.36 GB / RssAnon 1.28 GB
（RssFile 仅 28 MB，说明几乎全是 Python 堆）/ CPU 38%，日志里 `_job_share_center`
每 5 秒都是 "maximum number of running instances reached"。定位到三个叠加来源，
逐项对照如下：

| 来源 | 实测 | 本版收口 |
|---|---|---|
| `sync_library_versions` 每 5 秒整表实例化 2.59 万行 `Resource` 实体 | 单次常驻 134.8 MiB / 峰值 147.9 MiB，连跑 8 轮 RSS 每轮 +2.2 MiB 单调上涨 | `share_center_v2.py` 改 `_SYNC_VERSION_COLS` 窄投影：同批数据 14.8 MiB、8 轮零增长、快近一倍 |
| SQLite 连接池 `cache_size=-8192`（8 MiB/连接） | 每条连接实吃 9.5 MiB 且归还后只回 2.9 MiB；46 条上限约 171 MiB 常驻。库文件仅 139 MB，OS page cache 已兜住读放大 | `db.py` 回退到 `-2048`（2 MiB 默认） |
| allocator 碎片不还 OS | `gc.collect()` 只回 11.6 MiB；`malloc_trim(0)` 一次回 45.7 MiB（连续再 trim 无额外收益） | 新增 `mem_trim.py`，按 60 轮节流接在调度周期 `finally` |

**具体改动**
- `share_center_v2.py`：`sync_library_versions()` / `recompute_work_categories()` 改用
  `_SYNC_VERSION_COLS` 列投影（覆盖分组键、稳定序、`_primary_category`、`work_display_meta`
  与快照元数据全部下游读取点）；`_RepResolver._build()` 保留 ORM 实体但用 `load_only`
  排掉确定不读的三个大文本 `dir_chain_json` / `thumbnail` / `identify_note`，
  `overview` / `genres` / `origin_country` / `share_url` 必须保留（publisher 会读）。
- `publisher.py`：`_build_message()` 用 `_EPISODE_STAT_COLS`（14 列）投影替代整表实体，
  整剧统计判据仍是 `work_group_key(s) == key` 精确比对，不退化成目录名粗匹配。
- `db.py`：`PRAGMA cache_size` 回退 `-2048`；**池容量故意不动**
  （`POOL_KW_JOB=8+8`、`POOL_KW_API=10+20`）——缩池只省约 30 MiB，却会让前端 23 个并发请求撞 5 秒超时。
- `mem_trim.py`（新增）：ctypes 惰性探测 glibc `malloc_trim`，macOS / musl 无此符号时
  静默返回 False、绝不抛异常；`trim_every(n)` 按轮数节流。`main.py` 接在
  `_run_share_center_v2_cycle_in_thread()` 的 `finally`（成功 / 超时 / 异常都回收），
  5 秒周期 × 60 轮 ≈ 5 分钟一次。
- `Dockerfile`：`ENV MALLOC_ARENA_MAX=2`，限制 glibc arena 数量，收敛多线程交错分配碎片。
- `main.py`：`lifespan` 在 `yield` 之前 `gc.freeze()`，把启动期长期存活对象升为永久代，
  缩短每轮 gen2 扫描；只影响扫描与否，不改变可达性，异常静默跳过。

**等价性保证**：`test_projection_equals_entity_on_same_rows` 在同一批行上分别用实体版与
投影版计算分组键、分类、指纹、展示元数据与兄弟行筛选，结果逐项相同——换的只是取数方式，
不是业务判据。

### 五、验证

- 新增 `tests/test_v2167_mirror_purge_empty_dirs.py`（8 项）：判空逻辑（真空壳/有文件/列举失败/未知项）、
  dry-run 开关、空目录 id 跳过、删前二次确认、后序删除、源码锚点反证（C 类+存量两处调用、默认开、
  轮询等待、不改库内行）。复活测试拆为 `tests/test_v2166_revive_archived.py`（4 项，保留）。
- `tests/test_v2166_purge_empty_dirs.py` 的脚本测试部分删除（脚本已废弃）。
- 新增 `tests/test_v2167_memory_projection.py`（13 项）：投影覆盖完整性、等价性比对、
  cache_size 口径锁（`-2048`、不许回 `-8192`）、池容量不许缩、`malloc_trim` 跨平台静默降级、
  节流计数、`finally` 接线、`gc.freeze()` 位置反证。
- `tests/test_v2164_mirror_identity_by_source.py::test_sqlite_cache_size_set` 同步改为新口径
  `-8192` → `-2048`，避免全量假红（历史背景保留在 docstring）。
- 前端 `npm run build` 通过；合并后全量 **2505 passed, 0 failed, 0 error**（分块 ALL_GREEN）。

### 六、边界与回滚

- 清理只删实时确认 0 文件的目录壳，默认开真删；如需先观察可设 `mirror_purge_empty_dirs=false`
  走 dry-run（日志看候选/跳过统计），确认后再打开。
- 存量扫描只在完整 A 树 + 完整轮次跑，接口抖动/目录截断时不动刀；数量上限防接口风暴。
- 复活仍由定时扫描对账触发（本版不动），需下一次扫描轮（cron `0 */6 * * *`）跑完才生效。
- 内存优化边界：窄投影**只换取数方式不改判据**（有逐项等价性测试兜底）；池容量不动是为了前端并发不超时；
  `malloc_trim` 在无 glibc 平台静默降级；`MALLOC_ARENA_MAX=2` 是进程级 ENV，必须重建容器才生效。
- 内存收益数字来自另一路任务的容器内实测（2026-11-29），**本版发版前未在用户线上环境复测**，
  部署后按「部署后验证」口径实读 RSS / VmHWM 再定论。
- 回滚：`IMAGE_TAG=v2.1.66`（同时回退清理与内存两路改动）。

---

## v2.1.66 (2026-11-28)

> 两件同源问题：**① 已归档作品的 B 库空目录壳删不掉；② 归档行在 A 库还有文件时仍挂着异常标记**。
> 用户拍板「1+2+3」= 只清「已归档 + B 库实时确认为空」的目录壳 + 手动 dry-run 先行 + 脚本发版；
> 复活口径选「按 A 源文件精确匹配」+「定时扫描对账时」触发。只新增清理路径与复活步骤，
> 不动镜像同步、门禁、队列、分享链接、存量数据。

### 一、事故现场（线上只读探针，2026-11-28）

| 项 | 实测 |
|---|---|
| 诉讼女王 B 库 | 作品目录 `1973626330418212961` 仍在，下面 `Season 2` **0 文件**（文件已删净，只剩空壳）；A 源对应目录也已空 |
| 6 个归档目录递归文件数 | MobLand / 缅北-纪录片 / 缅北-剧集 / 诉讼女王 = **0**（真空壳）；完美世界 = **200**、不为人知的故事 = **8**（已归档但 B 库仍有内容，必须跳过） |
| 归档行并存 | 21 部作品「归档行 + 正常行并存」（如完美世界 284+284，fileId 全不同），因 B 库重建产生新 fileId，旧归档行留着 |
| 归档行 A 源字段 | 1571 条归档行**全部**带 `source_name`/`source_title`/`path_hint`；`source_name` 精确命中 `mirror_files.file_name`（A 源原名、synced/done、有 source_file_id）**1559 条**；归档 source_name 与正常 name 交集 **0** |

### 二、根因

1. C 类删除 `mirror.py:1148` 只调 `api.delete_files(b_ids)` 删文件；网盘 `delete_file` 虽支持传目录 id
   （HAR 实证 w.har entry #37 create_dir → #39 delete_file 删 resType=2 目录、status=2 完成），
   但项目无任何「识别空壳目录 → 删它」的上层动作，且这些作品 `mirror_media=0`、C 类遍历
   `select(MirrorMedia)` 根本扫不到。
2. `find_resource_by_file_id` 复活只在**同 fileId** 命中归档行时生效；B 库重建产生新 fileId →
   INSERT 新行，旧归档行永远留着 `cleaned`，历史/审计视角看是异常遗留。

### 三、收口（本版改动）

**A. B 库空目录壳清理脚本 `scripts/purge_empty_archived_dirs.py`（手动、dry-run 默认）**
- 候选只来自 `resources` 里 `clean_state='cleaned'` + `clean_reason` 精确匹配的 distinct `share_dir_id`；
  绝不扫描正常目录、不硬编码线上 id。
- 「空」判据 = 递归列举整棵子树（≤4 层）后**文件数恰好为 0**；列举失败 / 超深 / 未知 resType 一律 skip。
  实测反证：完美世界 200 文件、不为人知的故事 8 文件均被自动跳过。
- 删除后序（子目录先、父目录后），每删一个前**重新列举确认仍为空**（防运行期新写入误删）；
  删后轮询 taskId=status=2 才算完成；单目录失败只记录继续。
- `--apply` 才写，`--limit`/`--work`/`--sleep` 可调节；只删网盘目录壳，不改库内归档行（历史保留）。

**B. 对账前复活「A 库仍有源文件」的归档行 `main._revive_archived_with_a_source()`**
- 判据：归档行 `source_name` 精确命中 `mirror_files.file_name`，且该 mirror_file
  `status in (synced, done)`、`source_file_id` 非空——A 库确实还有该文件。
  不用「作品名粗匹配」（会误复活 A 库已删部分集的行）。两类归档原因（手动清理 / 已移除）都复活。
- 放在 `_reconcile_library` 归档判定**之前**（不能放之后：归档会取消分享、归档队列、清 share_status，
  复活只清三字段无法撤销副作用）；复活行 file_id 纳入 `seen`，本轮不被当作「B 库已无」重新归档——
  B 库缺集交给镜像同步补，资源库不当删除。A 库源真删后 mirror_file 转 failed/清句柄，判据不成立，闭环。
- 批量 UPDATE（1568 行不逐行实例化 ORM），只清 `clean_state/cleaned_at/clean_reason` 三字段；
  读归档行用 `include_archived()`（归档过滤钩子连 Core table 查询也递归覆盖，实测）。
- 返回值新增 `revived` 计数。

### 四、验证

- 新增 `tests/test_v2166_purge_empty_dirs.py`（18 项）：判空逻辑（真空壳/有文件/列举失败/未知项/超深）、
  删前二次确认、后序删除、taskId 轮询、dry-run 零写、非空跳过、精确复活、非 synced 不复活、
  无标题复活、源码锚点反证。
- 线上只读预演复活判据：1559 条可复活、file_id 重复风险 0、两类归档原因分布符合预期。
- 前端 `npm run build` 通过；全量 **2498 passed, 0 failed, 0 error**（分块 ALL_GREEN）。

### 五、边界与回滚

- 空目录清理**只删实时确认 0 文件的目录壳**，从不碰有内容的目录；默认 dry-run，需用户显式 `--apply`。
- 复活只按 A 源文件精确匹配，不猜、不改 mirror_files、不碰正常行、不物理删除任何行；
  纯数据标记变更，`--apply` 前建议先在只读探针核对清单。
- 回滚：`IMAGE_TAG=v2.1.65`（复活是标记变更、脚本独立运行，回滚代码不影响已改数据，但不再自动复活）。

---

## v2.1.65 (2026-11-28)

> 一件真机问题：**李卫当官推送信息不全——只有标题和文件名，没有海报、TMDB、简介**。
> 用户拍板「两个一起做」：① 代表资源优先选已识别有海报；② 快照 metadata 补 `poster_path` 回填。
> 只改「挑哪条资源当代表」与「回填哪些字段」，不动门禁、不动队列、不动分享链接。

### 一、事故现场（线上只读探针，2026-11-28）

| 项 | 实测 |
|---|---|
| 李卫当官资源 | 62 条全部 `identified`，`poster_path=/48Q7HqaOOrq2SV4BnBNguPzcbh0.jpg`、`tmdb_id=87590`、简介齐全 |
| 快照 | `sc_library_versions` id 832，`metadata_json.poster_path=""`、title 是文件名、`tmdb_id=null` |
| 代表资源 | 快照 `resource_ids_json` 第一个 id 10669：`identify_status=unidentified` / `poster_path=""` / `media_title=""` |
| 全库影响 | 1186 部中 **365 部**代表资源命中这类未识别空壳行，**886 部**快照 meta 无海报，其中 **89 部**组内确有海报可救 |

### 二、根因

1. `_RepResolver.resolve()` 取快照 `resource_ids_json` **第一个存在的 id** 当代表；快照按 file_id 排序，
   第一条恰是未识别空壳行。`publisher` 按 `res.poster_path` 决定 `sendPhoto` / `sendMessage`，
   海报空就退化成纯文字，TMDB 与简介也跟着空——数据层明明齐全，推送却是半残。
2. `recompute_version_metadata()` 的回填字段列表漏了 `poster_path`：识别补出的海报永远进不了
   快照 `metadata_json`，即使重算也填不回。

### 三、收口（本版改动）

**A. 代表资源优先已识别有海报**
- 新增 `_pick_representative(rows)`，四级优先：① 已识别 + 有海报 → ② 已识别 → ③ 有海报 →
  ④ 退回传入顺序第一条（老行为，**绝不返回 None**）。
- `_RepResolver.resolve()` 快照分支改为一次 `IN` 查询取回全部成员（顺带消除逐条 `db.get` 的 N+1），
  再按上述优先级挑代表。
- `_RepResolver._build()` 实时回退分支同样改用该函数，不再盲目取 file_id 最小那条。
- `rows` 用 `getattr` 读属性，Resource ORM 与 `SimpleNamespace` 通用；不改任何数据、不造版本、不动指纹。

**B. poster_path 回填快照**
- `recompute_version_metadata()` 字段列表补 `poster_path`，仍守「判不出就不动」：空海报不写、
  保留旧值，绝不抹掉、绝不猜。

### 四、验证

- 新增 `tests/test_v2165_representative_has_poster.py`（10 项）：四级优先级、快照场景选有海报资源、
  源码反证、`poster_path` 回填/不造版本/幂等/空海报不抹掉。
- 前端 `npm run build` 通过；全量 **2480 passed, 0 failed, 0 error**（分块 ALL_GREEN）。

### 五、边界与回滚

- 只改代表资源选择与快照元数据回填，不动门禁、队列、分享链接，不改存量数据。
- 已发出的半残推送不回溯；存量快照需在下次 metadata 重算时才补回海报（重算入口不变）。
- 回滚：`IMAGE_TAG=v2.1.64`。

---

## v2.1.64 (2026-11-28)

> 真机三项排查的治本与优化：**① 37 部同名重拍剧永远镜像不上；② 被删作品 B 库目录残留；
> ③ 运行内存稳态偏高**。用户拍板「镜像源目录身份治本」+「纳入镜像覆盖」+「不影响性能的内存优化」。
> 全局 `work_key` 语义不动（推送/分享/排期照旧共用），只改镜像层的作品身份。

### 一、事故现场（线上只读探针，2026-11-28）

| 项 | 实测 |
|---|---|
| A 库作品 / 已映射 / 未镜像 | 718 / 681 / **37** |
| 37 部成因 | 全是同名重拍剧（英雄 2001/2002、倚天屠龙记多版）——`normalize_work_name` 剥掉年份/TMDB 后撞同一个 `work:xxx`，被唯一约束 `uq_mirror_rule_work(rule_id, work_key)` 吞掉后到的版本 |
| 被删作品 B 库残留 | 诉讼女王等 B 库有目录、`resources` 有文件，但 `mirror_media=0`，C 类删除只扫有映射行的作品 → 扫不到 |
| 镜像几小时无复制 | 非缺陷：681 media / 24021 files 全 `synced`、930 tasks 全 `done`，跑的是核对/识别/推送 |
| 内存（PID 1 uvicorn） | VmRSS ≈ 499–508 MiB、VmHWM ≈ 550–565 MiB，稳态非尖峰；多处 `select(Resource)` 全实体加载 24k 行（含 overview 等大 Text） |

### 二、根因

1. 镜像层作品身份误用全局 `work_key`：重拍剧归一后同键，唯一约束让第二版永远建不进映射，
   选批/去重又都按 work_key 判「已镜像」→ 37 部反复被当成已处理、排不上。
2. 幽灵目录（B 库有、无映射）不在 C 类删除的 `all_medias` 循环里，full 镜像也清不掉。
3. 推送链路 `_push_gate_passed` / `_enqueue_ready` 每次按作品圈成员都 `select(Resource)` 全实体
   加载 24k 行；实测 24k 行全实体峰值 116.9 MiB、投影仅 24.6 MiB（省 79%）。

### 三、收口（本版改动）

**A. 镜像身份治本（全局 work_key 不动）**
- `MirrorMedia` 唯一身份从 `(rule_id, work_key)` 改为 `(rule_id, source_dir_id)`：
  A 源目录 fileId 才是作品真实身份；`work_key` 照旧写规范键供全局共用。
- `sync_rule` 建映射查重锚点 `work_key` → `source_dir_id`（同名重拍剧各自建映射）。
- `plan_work_batch` 新增可选 `mapped_source_ids`：判「是否已镜像」按 source_dir_id，
  **游标仍用 work_key 持久化**（语义不动），传 None 时旧版行为零变化。
- `run_queue` 三段去重锚点 work_key → source_dir_id（同名版本不再互相跳过整部）。
- `unmapped_total` / `new_works` 统计口径同步改为 source_dir_id。

**B. 幽灵目录纳入覆盖**
- 未镜像作品按 source_dir_id 判「未镜像优先」，A 源还有文件的幽灵目录在轮到时补建
  `MirrorMedia` 纳入正常镜像管理，随之可被 C 类对账与后续同步覆盖。

**C. 内存优化（判据零变化）**
- 推送链路两处高频全实体加载改列投影 + `SimpleNamespace`（与 v2.1.59 library/series 同范式）：
  `_RESOURCE_LIGHT_COLS` 只含 work_group_key / 门禁三项 / 镜像兜底实际读到的列；大 Text 字段不进投影。
- SQLite 两个连接池统一加 `PRAGMA cache_size=-8192`（8 MiB 页缓存，默认仅 2 MiB）。

**D. 旧库迁移（一次性、幂等、防御）**
- `migrate()` 在 ALTER 补列之后、任何同步之前调 `_migrate_mirror_media_unique_by_source()`：
  检测旧唯一约束才重建 `mirror_media` 表（`CREATE 新表 → INSERT SELECT → DROP → RENAME`），
  保留 id（子表 `mirror_files.media_id` 引用不变）与两个普通索引。
- 已是新约束 → 返回 0 不动；`source_dir_id` 有重复 → 记 error 跳过、绝不猜/改存量；
  异常整笔回滚、旧表原样保留、不阻断启动。

### 四、验证

- 新增 `tests/test_v2164_mirror_identity_by_source.py`（16 项）：迁移旧→新/幂等/重复守卫/子表保留/
  同名共存、模型约束、选批身份、源码锚点反证、投影判据列完整、cache_size、迁移顺序。
- 适配 6 个老测试夹具（MirrorMedia 补唯一 source_dir_id，测试意图不变）。
- tracemalloc 实测 24k 行：全实体 116.9 MiB → 投影 24.6 MiB（-79%）。
- 前端 `npm run build` 通过；全量 **2470 passed, 0 failed, 0 error**（分块 ALL_GREEN）。

### 五、边界与回滚

- **存量 26 部双分享链接**：按用户决定仍不处理（v2.1.63 口径）。
- **A 源已删除、B 库残留、且无任何映射行的幽灵目录**：本次身份治本覆盖不到（无映射行可改），
  如需清理须单独做「B 库目录树扫描比对」并真删 B 库文件，属写操作，未在本版擅自加入。
- 迁移若因重复 source_dir_id 跳过：日志会打 `[db] mirror_media 存在重复 ...`，此时 37 部问题不解决，
  需人工核实重复行后再启动；服务本身不受影响。
- 回滚：`IMAGE_TAG=v2.1.63`（库表已重建为 source_dir_id 唯一约束，回滚到旧版代码会按 work_key 查映射，
  重拍剧仍各自有映射行、不会数据丢失；但旧版不会再用 source_dir_id 身份）。

---

## v2.1.63 (2026-11-28)

> 一件真机问题：**同一部作品被建了两条分享链接**（网盘「我的分享」里同剧两条）。
> 收口口径：**一部作品只生成一条分享链接，无论哪个渠道推送都复用这一条**。
> 只改作品级链接复用一处，不动门禁、不动队列、不动按钮。

### 一、事故现场（线上只读探针，2026-11-28）

| 项 | 实测 |
|---|---|
| 有推送清单的作品 | 439 部，**每部都配 2 个群渠道**（`chat_id` 只有两个） |
| 按作品 distinct 分享链接 | 1 条 = 321 部，**2 条 = 26 部** |
| 26 部双链的时间 | 全部 11-28 当天首建；11-21~11-27 首建的 382 部**全是 1 条** |
| 双链作品的建链时间 | 两条任务 `created_at` 相差 0.5ms（同一轮 dispatch），pub 相差 20–30s，各建一条不同链接 |

### 二、根因（代码 + git 钉死）

1. v2.1.57 新增 `_existing_share_on_dir()`，想建链前按 `Resource` 表复用同目录链接；
   但作品级建链成功后**只写 `task.share_url`，从不写回 `Resource`**（git 确认
   v2.1.56/57 都没有写回代码）→ 该复用路径恒不命中。
2. `dispatch` 的 `reuse_link` 只认**当前 task 自己**的 `share_url`。同轮两条渠道任务：
   第一条建链并 commit，第二条进来时自己的链接仍为空、`Resource` 又查不到 →
   又 `create_share_parsed` 建了第二条。
3. 资源侧铁证：三喜临门成员 10/10 `not_created` + 空 URL；全库 25373 行
   `not_created` 里仅 25 行有 URL。

### 三、收口（本版改动）

- 新增 `_existing_work_share_url(db, work_key, exclude_task_id)`：按作品维度跨 task
  查已建的有效链接（`link_state` 不在 `cleaned`/`invalid`），取 `id` 最小那条
  （即最早建、已发出去那条）。
- `dispatch_ready_tasks` 的复用判定改为：自己的链接有效 → `reused`；自己没有但
  同作品有 → 复用并写 `task.share_url` / `link_state=active`、计 `linked`；
  都没有 → 才走新建（保留 v2.1.57 的目录级兜底）。
- **覆盖范围**：首推两群渠道 + 手动强推 `force`（同一 dispatch 管道）都走新逻辑；
  追更任务本就复制已有链接且不进 dispatch，不受影响。
- **不写回 Resource**：保持 v2.1.57 现状，避免动 2.4 万行；作品级 task 复用已足够
  达成「一条作品一条链接」。
- **存量不处理**：新逻辑只阻止**新增**双链；线上已建的 26 部多余链接保留在网盘，
  本次不清理（涉及网盘删除操作，另行拍板）。

### 四、验证

- 新增 `tests/test_v2163_work_share_reuse.py`（6 项）：复用自己作品链接、跳过失效态、
  全失效返回空、不同作品不串台、空 key 与排除自己、源码判定反证。
- 相关旧测试 79 项无回归；前端 `npm run build` 通过；全量 **2454 passed**。

### 五、回滚

- 回滚镜像：`IMAGE_TAG=v2.1.62`。本版无接口变化、无数据迁移；存量 26 部双链保持原状。

---

## v2.1.62 (2026-11-28)

> 纯代码清理，**零行为变化**：删掉 `App.vue` 的 `<script setup>` 里 6 个「定义了
> 但模板和脚本里一次都没引用」的标识符。其中 `filteredResources` 是按 `resources`
> （只有最新 100 行）过滤的单集列表——哪天真拿它当数据源，就会踩 v2.1.61
> 「代表资源查不到」的同款坑。

### 一、删除清单（全部只删定义）

| 标识符 | 为什么是死的 | 现在谁负责 |
|---|---|---|
| `viewMode` | 视图切换入口早已不存在，值永远停在 `'series'` | 作品视图是唯一视图 |
| `scGenreOptions` | 分类下拉已不存在 | 选项直接写在模板里 |
| `scLinkStateLabel` | 分享管理页改消费后端下发的 `link_status_label` | `mediaLinkLabel`（资源库卡片）+ 后端标签 |
| `filteredResources` | 单集列表视图自 v0.6.4 起已取消 | `filteredSeries`（作品视图） |
| `repIdOf` | 一行函数，早已被 `selectedRepIds` 取代 | `selectedRepIds()` |
| `scSchedName` | 排期表直接用目录里的 `name` | 目录字段 |

### 二、红线核对（删了代码，没删能力）

- **中文映射函数一个都没少**：资源库卡片的状态角标仍走 `mediaLinkLabel`，页面
  不许出现 `link_state` / `suspicious` / `cleaned` 这类后端状态码；分享中心仍用
  后端下发的 `link_status_label`。删除后重新核对了一遍模板里所有 `link_state`
  插值，全部是「过映射函数」或「计数展示」。
- **按钮零删减**：9 个 tab、分享中心 4 个子页、所有按钮原样保留（本版没碰模板结构）。
- 版本锁断言随版本号同步（`scLinkStateLabel` 唯一那条守护断言改为指向
  实际在用的 `mediaLinkLabel`，守护的不变量「必须有中文映射、不许渲染裸状态码」不变）。

### 三、验证

- 新增 `tests/test_v2162_dead_code_cleanup.py`（4 项）：6 个标识符确已消失、
  替代物都在、分享中心不许出现裸 `link_state` 插值、版本锁。
- 前端 `npm run build` 通过；全量 **2447 passed**。

### 四、回滚

- 回滚镜像：`IMAGE_TAG=v2.1.61`。本版无接口变化、无数据迁移、无行为变化。

---

## v2.1.61 (2026-11-28)

> 一件真机问题：资源库卡片上**点「推送」没反应**——不报错、不提示、什么都不发生。
> 只改前端取「代表资源」的方式，不动接口、不动后端判据、不删任何按钮。

### 一、事故现场

| 项 | 实测 |
|---|---|
| 资源库作品数 | 678 部 |
| `/api/resources` 默认条数 | `limit=100`（上限 500） |
| 卡片「推送」 | 点了无任何反应，控制台也无报错 |

### 二、根因

1. `seriesRepresentative(g)` = `resources.value.find(r => r.id === g.representative_id)`，
   查不到就 `return null`。而 `resources` 只装最新 100 行，678 部作品里**绝大多数**
   的代表作都不在里面。
2. 四个按钮**各写一份兜底**：「分享 / 取消分享 / 识别 / 手动修正」都有
   `|| {id, name}` 还能用；唯独「推送」写成 `seriesRepresentative(g) && publishResource(...)`
   —— `null` 被短路，于是唯一没兜底的按钮正好是唯一会**静默失败**的按钮。

### 三、收口（本版改动）

- **`seriesRepresentative(g)` 永不返回 `null`**：查得到就合并 A 库映射（v2.1.11 口径
  不变）；查不到就用**作品组上已有的字段**拼一个（`representative_id` / 剧名 / 类型 /
  海报 / 影视号）。四个操作（推送 / 分享 / 取消分享 / 识别）全都只依赖 `row.id`，
  手动修正需要的剧名、类型、影视号组上本来就有。
- **模板四处操作统一走 `seriesRepresentative(g)`**，删掉 `|| {...}` 与 `&&` 两种内联
  兜底——同一件事只留一个数据来源，以后加按钮不会再静默失效。
- `path_hint` 拿不到就给空串，**绝不编造路径**；手动修正窗口退回用作品名搜索
  （作品名比 B 库英文名或单集文件名更准）。
- **按钮零删减**：两组卡片墙各 5 个入口（推送 / 分享或取消分享 / 识别 / 手动修正 /
  完结状态下拉）全部保留。

### 四、验证

- 新增 `tests/test_v2161_card_actions.py`（6 项）：`seriesRepresentative` 永不返回
  `null`、兜底对象字段齐全、推送不再短路、四处操作单一数据源、按钮一个不少、版本锁。
- 前端 `npm run build` 通过；全量 **2443 passed**。

### 五、回滚

- 回滚镜像：`IMAGE_TAG=v2.1.60`。本版是纯前端改动，无接口契约变化、无数据迁移。

---

## v2.1.60 (2026-11-28)

> 承 v2.1.59：刷新与登录已经好转，但**进入页面后各项数据仍要等很久**才出来。
> 本版只做「让数据快点出来」，**不改任何业务判据**、不删任何功能。

### 一、事故现场

容器内读同一份生产库，逐接口计时（2026-11-28）：

| 接口 | 实测 | 返回体 |
|---|---|---|
| `GET /api/mirror/status` | **2845 ms** | 145 KB |
| `GET /api/library/series` | **1258 ms** | **1168 KB** |
| `GET /api/overview` | 44 ms | 1 KB |
| 其余 7 个（scan-task / resources / queue / audit / diagnostics / logs / schedule） | 均 < 30 ms | — |

数据规模：资源 24,096 行、作品 678 部、镜像映射 678 部、镜像文件 23,997 行。

### 二、根因（三条互相独立）

1. **`/api/mirror/status` 里有三处「逐部 COUNT」**。`_invalid_media_rows` 对 678 部
   映射每部发一条 `count()`；`media` 清单（200 行）与 `invalid_media` 清单又各发一条。
   一次请求串行近千条 COUNT，接口被查询往返拖到 2.8 秒。
2. **`/api/library/series` 读了不该读的列**。`Resource.overview`（每行约 700 字节）
   被一起读出来又原样返回：24,096 行多读约 16 MB，返回体里**简介一项占 465 KB /
   39.8%**，而资源库卡片**从不渲染简介**。另外 `work_group_key` 与 genres 解析对
   每行重算一遍，而 678 部剧的 N 集这几列完全一样（实测 226 ms + 110 ms）。
3. **前端把 678 张卡一次性挂出来**。两个视图都是 `v-for` 直出全部作品，每张卡含
   `el-image` + 6 个 `el-button` + `el-dropdown` + 8 个角标，约 **5,400 个
   Element Plus 组件**一次挂载，主线程被占住数秒。同时 `load()` 一次发 23 个 GET
   抢浏览器 6 个同源连接，之后还**串行** `await` 6 个模块（白等 6 个来回）。

### 三、收口（本版改动）

- **mirror/status 去 N+1**：新增 `_synced_media_ids()`（一条 `DISTINCT`）与
  `_file_counts_by_media()`（一条 `GROUP BY`）；`_invalid_media_rows` 改集合判据，
  两张清单的 `files` 取自同一个字典，`invalid` 角标从 `any()` 遍历改集合判定。
  判据与返回字段一字不动。**刻意不吞异常**：查询失败就让调用方看到错误，绝不拿空
  集合冒充「查到了 0 条」——那会把所有映射判成无文件而可清。
- **library/series 瘦身**：投影去掉 `Resource.overview`（返回体 1168 KB → 696 KB）；
  `normalize_work_name` 加 `lru_cache`（纯函数，上限 8192 防扫描期顶内存）；
  genres 解析改按原始串记忆化的 `_genre_pair()`，仍**只走 `tmdb.genre_name_cn`
  这一个归一入口**（v2.1.54 红线不动）。
- **刻意不加结果缓存**：本接口在每次写操作后都会被 `load()` 重拉一次，而任何写入
  都会让缓存失效，命中率极低；缓存 700 KB × N 份反而顶高内存。真机瓶颈是「读列
  太多 + 重复计算 + 返回体太大」，不是「算得太多」。
- **卡片墙分批渲染**：首屏 60 张，滚到视口下方 800 px 由 `IntersectionObserver`
  自动追加一批；**不做分页器、不加点击**，观感仍是整面海报墙。分组视图按「整组
  优先」取舍，尽量不把某个分类切一半；筛选/排序变化回到首批。
- **请求分批**：`load()` 前 8 项（overview / scan-task / resources / library-series /
  review / queue / templates / presets）先发并 `await`，其余 15 项与 6 个模块在
  `requestIdleCallback` 里补；6 个模块此前是串行 `await`，改为并发发起，每个都挂
  `.catch` 兜底——单个模块失败依然不会把 `load()` 抛出去（v2.1.58 的约定不变）。
- **功能零删减**：9 个 tab、分享中心 4 个子页、所有按钮全部保留。

### 四、验证

真机实测（容器内同一份生产库，补丁代码与线上代码先后跑同一组探针）：

| 接口 | 改前 | 改后 | 返回体 |
|---|---|---|---|
| `mirror/status` | 2765 ms | **409 ms** | 145 KB → 145 KB |
| `library/series` | 1379 ms | **1090 ms** | 1168 KB → **696 KB** |

判据等价核对（同一次运行内）：`invalid_media` 期望 0 实得 0；`_file_counts_by_media`
抽检 5 部与逐部 `count()` 完全一致；678 部作品的分组数、分类非空数（652）、作品级
识别状态分布均与改前一致。

新增 `tests/test_v2160_perf_and_render.py`（**12 项**），覆盖：两条聚合查询与逐部
COUNT 的等价性、`overview` 不再返回而 `ids` 保留、genre 归一唯一入口、`normalize_work_name`
记忆化、卡片墙分批且所有按钮仍在、`load()` 分批且串行 `await` 不再回来。同步更新
`test_v2159`（`await` 范围收窄到首屏 8 项）与 `test_v2158`（6 个模块改为 `.catch`
兜底）里锁定旧结构的断言，保留其真正守护的不变量：单模块失败不许把 `load()` 抛出去。

前端 `npm run build` 通过；全量 **2435 passed**（分块独立进程跑同一套测试，规避本机
内存限制，结果口径与单进程一致）。

### 五、同车改动：已推送卡片链接修复脚本（scripts/fix_pushed_links.py）

- 背景：存量分享重建后库里 `share_url` 已指向作品级新链，但**群里已经发出去的**
  几百条卡片，按钮里还是旧链接（点开 `code=201 已失效`）。
- 口径（真机探针确认）：默认 `tg_link_style=button`，正文里的纯文本链接在推送时
  就被剥掉了，链接落在「获取资源」按钮上 → **只改按钮**（`editMessageReplyMarkup`），
  与消息是 `sendPhoto` 还是 `sendMessage` 无关，正文一个字都不动。
- 判定分层：正文/按钮里的分享 id 与当前 id 不一致时**不直接判旧**——同一作品可能
  同时存在两条合法分享，先探测根目录那一项是不是该作品目录：是 → `ok_other`（不动），
  打不开 → `stale`（要改），探测失败 → `probe_error`（不改，报出来）。
- 正文样式（plain）的历史卡片不在本版自动改，只报数，等确认再做。
- 本项只加脚本与测试（`tests/test_v2160_fix_pushed_links.py`），**不动线上消息**；
  真要改由用户显式跑 `--apply`。

### 六、回滚

- 回滚镜像：`IMAGE_TAG=v2.1.59`。
- 本版只改查询形态、返回字段与前端渲染节奏，无数据迁移、无表结构变更，
  不改任何业务判据，回滚无数据风险。

---

## v2.1.59 (2026-11-28)

> 纯体验与内存优化，不改变任何业务判据：
> **①** 刷新要盯着「正在恢复会话」等几秒才进；
> **②** 登录输完密码后不是立即响应，要等加载跑完；
> **③** 进页面后数据一片空，要等很久才一次性冒出来；
> **④** 内存短时冲到 1G —— `/api/library/series` 全表实例化 2.5 万行 ORM。

### 一、事故现场

| 项 | 实测 |
|---|---|
| 启动 | `onMounted` 里 `await withTimeout(load(), 12s)` 之后才落 `authed=true`，全量加载完才放行 |
| 登录 | `login()` 里 `await load()` 之后才 `authed.value=true` + 弹成功提示 |
| 加载 | `load()` = `Promise.allSettled(23 个接口)`，**全部落定后**才统一赋值 |
| 内存 | 主进程 `VmRSS=953MB`、`VmHWM=1031MB`；cgroup peak 1128MB；`resources` 表 25,663 行 |

### 二、根因

1. **放行被全量加载阻塞**。`authed` 落定排在 `await load()` 之后，而 `load()` 要等 23 个
   接口全部返回（最慢的 `/logs/overview`、`/library/series`、`/audit` 是重查询），
   于是刷新/登录都要等最慢那个。v2.1.58 的 12 秒总闸只是「上限保护」，不是「秒开」。
2. **统一赋值导致数据全空**。赋值语句全排在 `await Promise.allSettled(...)` 之后，
   快接口（`/overview` 100ms 就好）的值也要等最慢接口回来才被赋上 → 页面一片空。
3. **全表 ORM 实体化**。`/api/library/series` 用 `select(Resource)` 把 25,663 行全部
   实例化成 ORM 对象（单实体约 5 KiB → 一次请求峰值 +120 MiB），而这个接口前端每次
   刷新/登录都打。对照 `/api/resources` 有 `limit(min(limit,500))` 保护，不爆。

### 三、收口（本版改动）

- **启动立即放行**：有 token 先 `authed.value=true`（再 `await nextTick()` 渲染一帧），
  `load()` 丢后台跑；总闸保留，只用于收敛后台任务。会话真失效仍由 `api()` 的
  401 → `forceSessionExpired` 落 `false` 回登录页——超时/断网不再把有效会话踢掉。
- **登录立即响应**：token 落盘后立即放行 + 弹「登录成功」，`load()` 后台跑并带总闸兜底。
- **逐接口回填**：`load()` 新增 `applyLoadItem(i, v)`，每个接口 fulfilled 即回填自己那块
  ref（失败按原口径降级），快模块先显示、慢模块各自转，互不阻塞。完成语义不变
  （仍 `await Promise.allSettled` 供总闸收敛）。
- **内存投影**：`/api/library/series` 改**列投影 + `SimpleNamespace`**，只取聚合实际
  读到的 25 列，不再全实体化；`ShareRecord`/`SCPublishTask` 两处查询同样改投影。
  与 v2.1.56 对账红线同款做法，禁止退回全量 ORM 实体。
- `loadSc()` 的 `allSettled` 暂不改：其内部 `hw` 依赖 `ov.active_version_id` 有交叉时序，
  且它在主界面之后串行加载，不影响首屏；留待后续单独处理。

### 四、验证

- 新增 `tests/test_v2159_ux_and_memory.py`（6 项）：启动/登录放行顺序、逐接口回填、
  投影断言、投影后聚合语义不变；**双向反证**：把投影退回 `select(Resource)`、
  把登录改回 `await load()` 后置放行，对应用例均变红，已还原。
- 同步更新 `test_v2158_boot_and_identify.py` / `test_v2129_login_no_flicker_and_mobile_430.py`
  里锁定旧结构（必须 `await` 总闸 / 启动块内必须落 false）的断言，保留其真正守护的
  不变量：authed 绝不停在 null、会话失效必须有落 false 的路径。
- 前端 `npm run build` 通过。
- 全量 **2415 passed**（分块独立进程跑同一套测试，规避本机内存限制；结果口径与单进程一致）。

### 五、同车修复：存量分享重建脚本 `is_dir` 误判（scripts/rebuild_work_shares.py）

- 真机 2026-11-28 跑 `--apply` 时发现：`get_share_page_files_list` 返回的 `isDir` 是
  `null`，而 `share_root_files` 只认 `True/1/"1"` → `is_dir` 恒为 False。
- 第一版判据把「`is_dir` 为真」当必要条件，于是 317 部作品**全部**被判成「需要新建」，
  白建 300 多条分享、老链接被删。**判据改为只看「根目录恰好一项 + 该项 file_id ==
  作品目录 id」**，不再看 `is_dir`（file_id 相同即证明分享的就是那个目录）。
- 新增回归用例 `test_prober_ignores_is_dir_flag` /
  `test_prober_rejects_other_dir_even_if_dir_flag_true` / `test_decide_renames_when_title_differs`
  / `test_token_error_detection` / `test_pick_filters_by_work_keys`。
- 本项只改脚本与测试，**不动线上数据**；被误删的老链接需按现场实际情况人工确认后再重建。

### 六、回滚

- 回滚镜像：`IMAGE_TAG=v2.1.58`（本版无数据迁移、无表结构变更，回退即恢复旧行为）。
- 本版只改前端加载时序与后端查询形态，不改任何业务判据，回滚无数据风险。

---

## v2.1.58 (2026-11-28)

> 两件真机问题 + 一件遗留问题：
> **①** 刷新页面偶发**永久**停在「正在恢复会话…」，必须硬刷才能进；
> **②** 识别明明跑完了，`浴血红颜`/`大宅门` 却一直躺在「待识别」里；
> **③** v2.1.57 把老分享的**标题**改成了作品名，但**内容还是单集**，
> 其中 3 部保留的那条甚至是**已失效**链接（清理按「保留最早」选中了死链）。
> ①② 是代码缺陷，③ 需要按作品目录重建，脚本随镜像一起走。

### 一、事故现场

| 项 | 实测 |
|---|---|
| 刷新后的三态 | `authed===null` 显示「正在恢复会话」、`false` 登录页、`true` 主界面 |
| 启动加载 | `load()` = 23 个接口的 `Promise.allSettled` |
| 请求封装默认超时 | `timeoutMs = 0`，**不建 AbortController**（等于不设超时） |
| `load()` 尾部 | 前三个 `await` 有 `try/catch`，最后三个 `await loadAuth()/loadTmdb()/loadAi()` **裸奔** |
| 浴血红颜 | 48 集（40 识别 + 8 漏识别），组内首行 `id=13367` 是 `failed` |
| 大宅门 | 72 集（59 识别 + 13 漏识别），组内首行 `id=11150` 是 `failed` |
| 存量分享 | 274 部作品保留链接「能改名、token 能发，但根目录列不出文件」；3 部保留的是 `code=201` 死链 |

关键点：「日志里全是 200」与这个卡死并不矛盾 —— **没完成的请求不留完成日志**。

### 二、根因

1. **请求没有超时兜底**。`api()` 的 `timeoutMs` 默认 0 → 23 个请求里只要有一个
   pending 不返回（连接池被长任务占住时就会），`allSettled` 永不落定 →
   `onMounted` 的 `await load()` 永不返回 → `authed` 停在 `null` → 永久骨架屏。
   抛错反而没事（`catch` 会落 `false`），**只有挂起无解**。
2. **`load()` 尾部三个裸 `await`** 让「加载失败」与「加载成功」两种口径混在一条链上。
3. **作品级识别状态照抄首行**。`library/series` 的聚合按 `id desc` 取行，首行是
   **最新入库那一集**；那一集恰好 `failed`，整部剧就被前端判据
   （`identify_status !== 'identified'`）收进「待识别」，40/48 已识别也显示成识别失败。
4. **改标题改不了分享内容**。v2.1.57 的存量清理只调 `update_share` 改名，
   分享里被封的还是那一集；而「保留最早一条」这条规则**不看链接是否还活着**，
   于是 3 部作品选中了死链、好链被当重复删掉。

### 三、改动

- **`api()` 默认 30 秒超时**（`API_TIMEOUT_MS`）。超时抛「请求超时（30 秒未返回）：path」；
  长任务照旧在调用点显式放宽（`/mirror/run`、`/mirror/rename` 300s，
  `/mirror/tasks/poll`、`/library/finish-check` 120s）。原「扫描仍在进行中」文案废弃 ——
  它是扫描专用口径，套给所有接口只会误导排查。
- **`load()` 尾部三个 `await` 加兜底**，与 `loadSc`/`loadTgExtra`/`loadPushStats` 同口径。
- **启动总闸 `withTimeout(load(), 12000)`**，并且落定规则改成：
  **只有会话真的失效才回登录页**（`api()` 里 401 → `forceSessionExpired` 会清 token）；
  超时/断网不再把有效会话踢成登录页，也不允许停在 `null`。
- **作品级识别状态改成「任一成员 identified 即 identified」**，且**粘性**
  （后续 `failed` 成员覆盖不回来）；一集都没成功时保留首个失败状态供角标显示。
  后端 `identify_status=` 过滤与前端 tab 判据读同一份组内值，不存在「计数与明细两套口径」。
- **新增 `scripts/rebuild_work_shares.py`（默认 dry-run）**：把存量分享按作品目录重建。
  判据只有一个 —— 分享根目录**恰好一个条目且就是目标目录**（`file_id == dir_id` 且 `is_dir`）
  才算「已经是作品级」；有一条作品级就保留它并改名，一条都没有就按作品目录新建、
  库内引用全部改指新链接、旧链再删。**先回写库、后删旧链**，建失败时旧链原样保留。
  支持 `--skip-probe`（不碰网盘，只列作品→目录→名字）、`--limit N`（先试水几部）。

### 四、验证

- 全量 **2408 passed**（v2.1.57 的 2392 + 新增 16 项：启动与识别 9 项 + 重建脚本 7 项）。
- 反证两处，都是真红：把作品级判据改回「取首行」→ 3 项立刻红（报错 `failed != identified`）；
  把 `api()` 默认超时改回 `0` → 1 项红。改完均已还原并 `diff -q` 确认文件一致。
- 前端 `npm run build` 通过（`dist/assets/index-*.js` 1.23 MB），版本六处与 7 个版本锁同步。

### 五、回滚

`IMAGE_TAG=v2.1.57` 重建容器。本版无库结构变更、无数据迁移；
`rebuild_work_shares.py` 默认 dry-run，不传 `--apply` 不会动任何分享。

---

## v2.1.57 (2026-11-28)

> 这一版只有一个主题，但贯穿三条链路：**分享、推送、快照都必须是作品级**，
> 不许按季、不许按集。真机证据是用户两次贴图：群里推出来的标题与 hashtag 是
> 单集文件名（`#TheLegendofCrazyMonk.2010.S01E07….mp4`），网盘「我的分享」里
> 一条条也全是单集名，同一部剧还挂着 2–7 条链接。

### 一、事故现场（线上只读复核）

| 项 | 实测 |
|---|---|
| 版本快照 title 是文件名的 | **873 / 1166** |
| 版本快照 `share_dir_name` 为空 | **880 / 1166** |
| 版本快照目录 id 指着季目录 | **641 / 1166** |
| 有分享的作品 | 246 部，**每一部都有 ≥2 条链接**（待删 364 条） |
| 单集行还没识别（`identify_round=0`） | 7647 行（活佛济公 176、家有儿女 676） |

`活佛济公` 的对照最直白：资源行里 `share_dir_id=1973331643253776389`（作品目录）、
`share_dir_name=活·佛·济·公 (2010) {tmdb-111097}`、`media_title=活佛济公`，而版本快照
v1138 里是 `title=活佛济公.2010.S01E07…mp4`、`share_dir_name=''`、
`share_dir_id=1973331655262064654`（**S01 季目录**）。

### 二、根因

1. **快照抄了「代表资源行」那一刻的空值**。`sync_library_versions` 用 `ordered[0]` 的
   `media_title / share_dir_name / share_dir_id` 生成 metadata，而扫描入库那一刻它们
   还没回填（`share_dir_id` 还是季目录）。指纹只由 `file_id:size` 决定，之后不变 →
   `if exists: continue` → **永不重算**，回填也只改 `resources`。
2. **推送与建分享各自再抄一遍**。`publisher._build_message` 用
   `res.media_title or res.name`，建分享用 `metadata.title` + `metadata.share_dir_id`。
3. **建分享从不查同目录有没有现成链接**。同作品每个渠道一条任务，各自建各的 →
   246 部作品全部重复。
4. **未识别的单集行 `share_scope` 停在默认 `file`**，那条路径就给每一集各建一个分享。

### 三、改动

- **作品级元数据解析器**（`utils.work_display_meta`）：标题取多数派 `media_title` →
  清理后的作品目录名（剥 `{tmdb-…}`、防和谐分隔符、尾随年份）→ 留空；
  目录取多数派 `share_dir_id`，**排除任何成员的 `parent_id`（季目录）**，
  同分时按 **TMDB 编号**取（同名不同剧不会串）；判不出**留空，绝不猜**。
- **`recompute_version_metadata`**：按实时资源重算**最新版本**的 metadata_json。
  不造新版本、不动 `fingerprint` / `version_no` / `change_type`（造版本＝伪造追更）、
  幂等、支持 `dry_run`；接在定时扫描与手动扫描的识别之后。
- **推送标题收口**（`publisher._work_title`）：快照作品名 → 清理目录名 → 识别名 →
  去扩展名的文件名，**任何一步都不许把 `.mp4` 推给用户**；标题与 hashtag 都用它。
- **建分享收口**（`_share_target` + `_existing_share_on_dir`）：目录换掉季目录、
  名字用作品名、**同目录已有 active 链接就复用**，不再重复建。
- **手动分享**（`main.create_share`）：只认 `share_scope=series_dir` 且目录不等于
  `parent_id`；标题不再拼「第 N 季」。
- **未识别不按集分享**（`publisher.ShareNotReady`）：多集作品的单集行若还没识别，
  本轮不推、30 分钟后再看 —— 不再给用户刷一串没有入口的单集卡片。
- **存量清理脚本**（`/tmp/ya_share_cleanup.py`，默认 dry-run）：同作品只留最早一条、
  删其余、保留那条改名成作品名、库里指向被删链接的行统一改指保留链接。

### 四、验证

- 全量 **2392 passed**（v2.1.56 的 2376 + 新增 16 项）。
- 反证：去掉「目录排除成员 `parent_id`」这一行 → `test_share_target_replaces_season_dir_
  and_file_title` 立刻变红（`dir-season != dir-work`），确认这条规则真被覆盖。
- 存量 dry-run：246 部作品、待删 364 条、改名 246 条，交叉校验**无**一条链接被多个
  作品共用。

### 五、回滚

`IMAGE_TAG=v2.1.56` 重建容器。本版无库结构变更；存量清理是对网盘分享的删除与改名，
不可逆，已按「保留最早一条」口径执行并留 plan 日志。

---

## v2.1.56 (2026-11-28)

> 这一版三批，都是真机反馈：
> **①**「定时扫描到 B 库没有了，是需要将资源库中的内容移除」—— 长期口径反转，定时扫描
> 也要对账归档（此前只管发现、不动资源库）。
> **②** 对账本身太胖：一次对账把整个 `resources` 表按 ORM 实体拉进内存（实测 +120.8 MiB），
> 与「稳定 ≤300M」的内存目标直接冲突，顺手投影化。
> **③** TMDB「新上映」判据错判：《王保长后传》（2005 年播完）被永久标成「新上映」，
> 因为 `returning` 分支永不过期。

### 一、定时扫描对账（用户口径反转）

用户原话（2026-11-28）：「定时扫描到 B 库没有了是需要将资源库中的内容移除」。

此前这条路径是**只发现、不删除**：`_scheduled_scan` 扫完就交给识别，资源库里 B 库早已
没有的作品会一直留着。现在 `run_scan` 之后立刻按**本次实际扫到的 file_id 集合**对账：

- 本次没扫到的行 → 归档（`clean_state=cleaned` + `cleaned_at` + 原因文案），
  **不物理删除**（红线：清理用归档）；
- 定时扫描传 `allow_empty=False`：预扫描 `complete=False`、或扫描结果为空时**一律不动**，
  避免「扫崩了把整库当已删除清空」；
- 对账失败只回滚对账这一步，当轮识别与推送照旧继续（新增用例专门锁这条）。

真机闭环证据：用户 15:52 手动触发的扫描在 16:04:01 完成，16:04:05 审计写入
`library_reconciled {"removed": 292, "archived": true}`，随后资源库里那 6 条 B 库已删的
作品全部 `clean_state=cleaned`，面板不再显示、历史行仍在。

### 二、对账投影化（内存）

| 项 | 改前 | 改后 |
|---|---|---|
| 查询方式 | `db.scalars(select(Resource)).all()` 全量实体 | 8 列投影 + `SimpleNamespace` |
| 2.4 万行实测开销 | **+120.8 MiB**（单实体 5.14 KiB） | 8 个标量字段，量级差一到两个数量级 |
| 归档写法 | 逐行 `db.delete()` / 逐行改属性 | 一条 `UPDATE ... WHERE id IN (...)` |

`_reconcile_library` 是定时扫描的每轮必经之路，原先等于每轮都把整库实体化一遍；
现在只取判定要用的窄列，且没有任何 `Resource` 实体被实例化（用例从源码层锁死，
防止有人退回 `select(Resource)`）。

### 三、TMDB「新上映」判据：`returning` 不再永不过期

真机反例（用户 2026-11-28 排查记录）：

| 作品 | tmdb | `finish_status` | `last_air_date` | 改前判定 |
|---|---|---|---|---|
| 王保长后传 | 225764 | `returning` | 2005-06-11 | **新上映**（永久） |
| 王保长歪传 | —— | `ended` | 2005 年 | 存量排期 |

两部的唯一差别就是 TMDB 的 `status` 字段。原判据里 `returning` 分支只判「上映日是不是
未来」，等于无条件信任 TMDB —— 于是一部 **21 年前**就播完的老剧长期占着「新上映」的
插队通道，压着真新片抢排期。

改法（判据侧根治）：`returning` 分支补一层停更兜底 ——

- 声称仍在更新、但最后一集播出日距今 **超过 `RETURNING_STALE_DAYS`（30 天）** → 按存量处理；
- 播出日在 30 天内（哪怕首播是很多年前）→ 仍是新上映，**不误伤真在更新的剧**；
- `last_air_date` 拿不到（空 / 解析不出）→ 保持原行为算新上映，**绝不猜一个日期**；
- `ended` 分支与电影 30 天窗口口径**一个字没动**。

判据仍然只有一份实现：`_instant_candidates` 的 SQL 预筛**故意不按播出日收紧**
（否则就有两套阈值，改一处忘一处会出现「标签说存量、插队说新上映」的分裂），
精确判定只由 `_new_release_state` 做。

### 四、验证

- 全量 **2376 passed**（v2.1.55 为 2358，新增 18 项：定时扫描对账 5 项、
  新上映判据 12 项、v087 口径反转 1 项）；
- 反证：把 `(today - air).days > RETURNING_STALE_DAYS` 临时改成恒不成立 → **5 项变红**，
  其中端到端那条报错正是真机症状（《王保长后传》本该 `backlog`，实际变回 `new_release`）；
- 前端 `npm run build` 通过（本版前端只改版本号）。

### 五、回滚

`IMAGE_TAG=v2.1.55` 重建容器即可。本版无库结构变更（对账只写既有列）。

---

## v2.1.55 (2026-11-27)

> 这一版两批，都是真机反馈：
> **①**「清理无效影视映射」点了像没反应 —— 用户报 `黑帮领地 (2025)` 与
> `缅北电诈覆灭纪实 (2026)` 清不掉。改完复查确认：**不是判据不认它们，是删除动作
> 被排在了最慢那一步之后**。
> **②** 分类-时间排期配置界面的 6 条不满（去掉「添加排期规则」、改成配时段、无作品
> 自动关排期、勾选被清空、恢复默认保留内置单段、表格加库存列）。

### 一、事故现场（2026-11-27，线上只读复核）

用户报「这两部清理不了」。只读查库得到的实际状态：

| 项 | 实测值 |
|---|---|
| `mirror_media` 总行数 | 680（`synced` 678 + `failed` 2） |
| 这两部的行 | 都在，`status=failed`、`mirror_files` **0 行**、`rule_id=1` |
| 按本地判据（无 synced 文件且非进行中）命中 | **恰好就是这 2 行**，全库仅此 2 条 |
| 它们在 `id desc` 里的排名 | 第 **419** / **461** 位 |
| 单部递归列 B 库耗时（取样 5 部实测） | **0.50 秒** / 部 → 200 部约 **1.7 分钟** |

结论：判据认它们、按判据必然命中，但**一次点击并没有删掉**。审计里当时没有任何清理
记录，之后用户再点一次才成功（`{"b_deleted": 0, "local_media": 2, "media": 2, "files": 0}`）。

### 二、根因：三个数字叠在一起

1. **联网核对只扫最新 200 部**。`prune_missing_media_rows` 是 `medias[:max_media]`
   （`max_media=200`，`mirror.py`），按 `id desc` 取前 200。库里 680 部 → 这两部排
   419 / 461，**从来没被联网核对过**。
2. **唯一能删它们的本地判据，被排在整批核对之后**。`_invalid_media_rows` 在
   `prune_missing_media_rows` 之后才执行，删除在更后面。整批核对要跑完才轮到它。
3. **前端一次点击要跑两遍，而且第一遍没有 loading**。`runMirrorCleanup` 先
   `dry_run:true` 预览、确认后再执行，两遍都是完整核对 → 约 3.5 分钟；而
   `mirrorBusy.value = true` 写在**确认框之后**，最慢那一分钟里按钮毫无变化。
   用户只能以为「点了没反应」，于是反复点（线上日志可见同一动作被连点多次）。

### 三、改动（后端）

- **本地判据提到联网核对之前，并立即 `commit()`**。删除集合与改序前**完全相同**：
  原先是 `B ∪ S1`（S1 = 无 synced 文件且非进行中，B = 联网核对判定整部为空）；
  现在先删 S1、再对幸存行求 B，并集仍是 `B ∪ S1`，不多删也不漏删。
  收益是这类「零文件的僵尸映射行」**点下去毫秒级删掉**，而且联网那步即使整段抛异常，
  本地删除也已经落库（新增用例专门反证这一条）。
- **新增 `deep` 开关**（`MirrorCleanupInput.deep`，默认 true）。`deep=false` 只做本地
  判据、立即返回；`deep=true` 才逐部核对 B 库。前端据此拆成两步。
- **`scope=media` 开始认 `ids`**。此前这个分支完全忽略入参 `ids`，媒体清单只能整批扫，
  用户勾了行也白勾。现在 `_invalid_media_rows` 与 `prune_missing_media_rows` 都支持
  `ids`；后者另加 `skip_ids`（调用方已按本地判据处理过的行别再核一遍）。
- **`skip_ids` 在 `max_media` 截断之前排除**，否则被跳过的行会白占 200 个名额，
  真正该核的反而扫不到。
- **dry_run 不再重复计数**。原先同一行会被「本地判据」和「联网核对」各计一次，
  预览数字虚高；现在预览与真实删除的数字一致。

### 四、改动（前端）

- `runMirrorCleanup`：**预览阶段就置 `mirrorBusy`**（之前写在确认框之后），
  联网类 scope 预览完给一句「已核对 B 库，确认后才会真正执行」。
- `clearInvalidMedia` 拆成三步：① `dry_run + deep:false` 秒级预览本地可清几条 →
  ② 确认框说清「先清本地、再逐部核对 B 库，约 1–2 分钟，期间请勿重复点击」→
  ③ `deep:false` 真删并**立刻刷新页面**，再 `deep:true` 慢慢扫 B 库。
  用户取消则一步都不写库。
- 清理按钮在整个过程保持 loading，不再出现「按钮毫无变化」的空窗。

### 五、改动（分类-时间排期配置界面，同批）

1. **去掉「添加排期规则」入口与整个弹窗**；分类固定为 TMDB 官方 27 项全集，不再由用户增删。
   需要多时段就走行内「+ 时段」。
2. **勾选立刻被取消的根因**：模板里写 `:data="scPrefSortRows(scSchedRows)"`，每次重渲染
   都返回新数组，el-table 认为数据换源 → 清空选中。改为 `computed` + `row-key="ref"` +
   `:reserve-selection="true"`。
3. **无作品自动关排期、有货自动开**：新增 `SCCategorySchedule.auto_disabled` 列区分
   「系统因无库存关的」（=1，有货时系统可自动打开）与「用户手工关的」（=0，系统不擅自动）。
   `_apply_stock_enabled` 三条边界：全库零库存时一个都不关、只开系统关的、只碰
   `enabled` / `auto_disabled`。
4. **恢复默认 = 内置单段 + 清空额外时段**。`_ensure_schedules` 改为只写内置单段、
   且**不碰**带 `extra_windows` 的行（那是 AI 调度/批量采纳的产物）—— 否则每次 GET 都
   把「恢复默认」刚清掉的多时段又写回来，用户视角就是「默认点了没用」。
5. **表格新增「库存」列**，数字取 `_category_stock`（与调度同源），点数字打开
   `/sc/category-works` 的**同谓词明细**（v2.1.36 红线：每个计数都要有同一条谓词能取出明细，
   计数只用 count 不用 len）。启用列对自动关闭的分类标注「无作品，已自动关闭」。

### 六、同一轮里发现的另一处并发缺陷：手动扫描不参与流水线锁

排查清理问题的同一天，用户报「容器内存到 1G，正常应该稳定在 1–200M」。只读实测：

| 项 | 实测值 |
|---|---|
| 内存归属 | 全部在 uvicorn 单进程（pid 1）：RSS **1019 MiB**、峰值 **1169 MiB**，非页缓存 |
| 进程/线程 | 容器内只有 5 个进程、11 个线程，没有多进程泄漏 |
| 同时运行的扫描 | **266 号（15:52:09 手动启动）与 267 号（16:00:00 整点定时）两个批次同时 `running`** |
| 更早的同现象 | 264 号（12:41）至今挂在 `running` 永不结束，与 263 号同一时段 |

根因：流水线闸门 `_mirror_lock` 只有 `_scheduled_scan`（定时扫描）、`_job_rename_pending`、
定时镜像三处拿锁，**手动扫描的四个入口一个都没拿**（`_run_async_scan` 的 scan/rescan/refresh
三个 mode，加三个同步端点）。于是「两个 `run_scan` 同时各持一份全量目录树 + 2.4 万资源行」
在真机上确实发生了 —— 内存翻倍、CPU 100%+、BLOCK I/O 累计 1.47GB（两边抢写
`scan_cursors`）。并发还会互相覆盖游标，让批次判不完整、对账读到错的 seen，
**这也是「明明重新扫描了，B 库已删的作品却还在资源库里」的另一半原因**。

改动：
- `_run_async_scan` 在动手之前 `await _mirror_lock.acquire_async(...)`，阶段先显示
  「等待上一轮任务结束」；等不到（`PIPELINE_WAIT_SECONDS`）就如实写「超时放弃」，**一次都不扫**。
  无论成败 `finally` 一定 `release()`。
- `/api/scan-now`、`/api/library/rescan`、`/api/library/refresh` 三个同步入口改为
  非阻塞抢锁，抢不到直接 **409** 并给中文提示，不再插进去并发扫。

### 七、验证

- 新增 `tests/test_v2155_cleanup_order.py`（10 项）：本地判据先于联网核对并 `skip_ids`
  生效、联网核对整段抛异常时本地删除仍生效、`deep=false` 一次列目录都不发、`ids` 定向、
  `dry_run` 不重复计数、`skip_ids` 不占 200 名额、前端预览阶段即置 busy、
  `clearInvalidMedia` 的 `confirmBox` 在写库之前。
- 做了两次反证：把 `skip_ids` 去掉 → `test_dry_run_counts_each_row_once` 变红
  （`2 != 1`）；把 busy 移到请求之后 → `test_preview_stage_sets_busy_before_request`
  变红。确认用例不是空转。
- 排期那批见 `tests/test_v2155_stock_and_defaults.py`（17 项）。
- 扫描锁见 `tests/test_v2155_scan_lock.py`（7 项）：后台扫描先拿锁再动手且必 release、
  等锁超时一次都不扫、三个同步入口锁被占时 409、四个手动入口源码级都出现锁操作、
  定时扫描那条仍是同一把锁。
- 全量 **2358 passed**；前端 `npm run build` 通过。

### 八、回滚

`IMAGE_TAG=v2.1.54`。`auto_disabled` 与 `extra_windows` 两列留着不影响旧代码
（旧代码不读它们）；回滚后清理按钮会退回「先联网核对 200 部、再删本地」的老顺序，
又会变成点一次等一两分钟；手动扫描也会退回「不参与流水线锁、可与定时扫描并发」。

---

## v2.1.54 (2026-11-27)

> 这一版两件事，一前一后：
> **①** 堵一次**真实的整站假死** —— 容器活着、31 个进程都在、CPU 0%，但连 `/docs` 都打不开，
> 用户只能对着白屏。根因不在某个接口慢，在连接池的**结构**。
> **②** 同一轮里用户上报的三个业务问题 —— 586 部作品「未分类」、排期表大面积空档、
> 批量采纳/一键调度不看库存。这三条与 ① **没有因果关系**，是两条独立的线，
> 只是恰好在同一版里一起发。

### 一、事故现场（2026-11-27，线上只读排查）

| 时间（CST） | 现象 |
|---|---|
| 21:44 起 | `_job_share_center` 开始每 5 秒 `skipped: maximum number of running instances reached (1)` —— 上一轮从此不再结束 |
| 22:21 起 | `_job_rename_pending` 也被拖下水，每 2 分钟 skipped |
| 07:58 | 镜像锁「手动同步 / 改名」持有 5296 秒、1800 秒无心跳，被判残留强制接管 |
| 09:14 起 | 调度器大面积停摆：`process_queue`、`token_refresh`、`mirror_task_poll`、`_scheduled_mirror` 全部 `missed by`（定时镜像漏了 1 小时 11 分） |
| 10:50 | 容器 `Up 19 hours (unhealthy)`；宿主 `curl /api/health` 15 秒超时（`code=000`）；容器内 `/api/health`、`/docs` 全超时 |

日志里唯一的直接报错是：

```
sqlalchemy.exc.TimeoutError: QueuePool limit of size 5 overflow 10 reached,
connection timed out, timeout 30.00
```

ASGI 堆栈落在 `dispatch_ready_tasks` 第一句 `runtime_config.get(db, "publish_paused")` ——
连读一个配置都拿不到连接。同一时段前端（192.168.2.246）每秒 2–3 条
`GET /api/mirror/status`、`/api/mirror/batch/status`，还夹着
`level/detail?limit=200` 这种重查询。

### 二、根因是结构，不是某一行

1. **所有 HTTP 请求与所有后台 job 共用同一个连接池** —— `create_engine` 没指定
   `pool_size` / `max_overflow` / `pool_timeout`，走 SQLAlchemy 默认 5 + 10 = 15、等 30 秒。
   这意味着**任何一方都能把另一方拖死**：一个卡住的 job 占满池，用户连"打开页面看看
   什么卡了"都做不到；反过来前端刷得凶，同步流程一样被饿死。
2. **`pool_timeout` 默认 30 秒** —— 池一满，每个请求都要干等满 30 秒才抛错，
   页面表现为完全无响应，而不是明确报错。
3. **池满时只有一句 TimeoutError** —— 看不出是 job 池还是 API 池、谁占的、占了多少。
4. **没有整轮硬上限** —— `dispatch_ready_tasks` 的 60 秒预算只在"开始下一个任务前"检查，
   一旦某个 await 本身不返回，预算检查根本轮不到，于是那一轮可以挂 10 小时。

### 三、改动（四处）

1. **连接池拆成两个**（`db.py`）
   - job 池：`pool_size=8, max_overflow=8, pool_timeout=15`（容量 16 ≥ 改动前的 15，不缩）
   - API 池：`pool_size=10, max_overflow=20, pool_timeout=5`
   - `get_db()` 改为 `ApiSessionLocal()`（bind 到 `api_engine`），**只改这一处就隔离了全站请求**
   - 两个池都装 `PRAGMA busy_timeout / synchronous / WAL`，漏一个池就等于那个池没有等待保护
   - **归档过滤必须给两个 maker 都装**：`_install_archive_filter(maker)` 改成带参数，
     `SessionLocal` 与 `ApiSessionLocal` 各装一次。漏装的那个池会把已归档行漏给页面
     （被重新识别、重新入队推送）—— 这是 v2.1.11 定的红线，新用例专门守这道门。
2. **池耗尽快速失败**（`main.py`）：注册 `PoolTimeoutError` 异常处理器，
   返回 503「服务繁忙」并打一行带两个池 `checkedout / overflow / timeout` 的 ERROR。
   用户看到明确报错，而不是白屏等 30 秒；日志里留下"谁把连接占光了"的线索。
3. **分享中心单轮硬上限**（`main.py`）：`asyncio.wait_for(run_cycle(...), timeout=180)`。
   超时后协程被取消、函数返回、`with SessionLocal()` 退出 → **连接一定归还**；
   任务状态原样留在库里，下一轮自然会被重新捞起（不是业务失败，只是本轮放弃）。
4. `db.pool_status()`：一次给出两个池的实时占用，供上面的日志与排查使用。

### 四、长任务不再整轮持着连接

池隔离解决了"页面被拖死"，但**连接被长任务长期占着**这件事本身还在——那才是水位上涨的源头。
审计下来，问题点比预想集中：`sync_rule` 一共 944 行，**中间只有一个 `db.commit()`，在函数末尾**。
于是「读几行配置 → 递归列目录几十分钟 → 再写库」这个顺序，会让一条连接被整轮攥住。
`poll_pending_tasks`、`backfill_target_file_ids`、预扫描、两个 `prune_*` 是同一个毛病。

改法统一：**在每个网络 await 之前收口事务**，让连接先还给池。

| 位置 | 网络段 | 一轮能占多久 |
|---|---|---|
| `sync_rule` → `_walk_source` 前 | 递归列目录 | 轻量轮几分钟、全量轮几十分钟 |
| `poll_pending_tasks` → `_poll_task` 前 | 单任务 5 轮 × (sleep 2s + 网络) | 每任务 10 秒起，tasks 一多就几分钟 |
| `backfill_target_file_ids` → `_b_file_candidates` 前 | 每部列一次 B 库 | 几十部 = 几分钟 |
| `reconcile_mappings_prepass` → `api_b_candidates_safe` 前 | 每部反查 B 库 | 同上 |
| `prune_stale_mappings` / `prune_missing_media_rows` | 每部列 B 库 | 整批 `max_media` 部 |

**必须配的一个开关**：`db.expire_on_commit = False`。默认 commit 会把所有 ORM 对象标脏，
紧接着 `rule.source_root_id` 一取值就隐式 SELECT —— 刚归还的连接立刻被抢回来，前面那次 commit
等于白做。这条不是推理出来的，是 `test_v2154_conn_not_held` 用真实连接池计数抓出来的
（第一版只加 commit 时它就红了，报"仍持有 1 条"）。

### 五、分类名归一到一个入口（资源库 / 分享中心 / 排期配置 显示一致）

用户口径（第 1 条）：资源库里 `Sci-Fi & Fantasy`、`War & Politics` 两个分类要显示成中文，
和「分类-时间排期配置」里一致。

**根因是 TMDB 只漏翻了两个 TV 分类**：`zh-CN` 对这两个名字原样返回英文，旧代码又直接把
名字拿去 `normalize_work_name()` 拼 key，于是得到 `genre:scifi&fantasy` / `genre:war&politics`
—— 都不在 27 项官方字典里。后果不只是显示英文：**排期表里没有这两行**，这两个分类的作品
在排期视角下等于不存在，永远排不出去。

线上实测（2026-11-27 只读）：`resources` 里 26 个唯一 genre 名，**只有这 2 个是英文**，
分别覆盖 2438 / 1408 条资源。

改法：`tmdb.genre_name_cn()` 作为**唯一归一入口**，指纹是「小写 + 去掉 `[\s\-_.,·:：&]+`」，
27 个中文名和 27 个英文名都登记在指纹表里；**认不出来原样返回，绝不猜**（不认识的分类名
宁可保持原样当未知，也不能硬塞进相近的分类）。

三处共用同一个函数：资源库（`library_series`）、分享中心归类（`_primary_category`）、
排期配置显示名（`_category_display_name`）。硬约束：后端**只许有这一份实现** ——
`test_backend_has_no_second_genre_normalizer` 扫源码，禁止任何地方再写一份
「英文字面量 → 中文」的映射表。

### 六、归类不再只写一次（586 部「未分类」的真正成因）

用户口径（第 4 条）：「资源中心分类的问题（unknown 586 部）」。

线上实测：`sc_work_categories` 678 部里 **586 部是 unknown（86.4%）**。但其中
**504 部的资源本身是带 genres 的** —— 不是没有分类数据，是没被判出来。
「识别晚于归类」的时序假设也排掉了：`朱雀堂` 识别 05:48:34、归类 05:48:38，识别还早 4 秒。

真正的两个 bug 都在写库那段：

1. **`rep = ordered[0]`** —— 只看代表资源那一条。代表那条恰好没 genre 就整部判 unknown，
   而后面几百条同作品的资源明明有分类。
2. **`if exists: continue` + `if not ownership`** —— 指纹没变整段跳过、归属只在首轮写。
   于是**错了就永远错**：后来 TMDB 补了数据、或者代表资源换了，都不会自愈。
   这也解释了为什么线上三个页面能显示三个不同的分类 —— 判据有两份实现。

改法：

- `_work_category(rows)` **扫全部资源**，取第一个能判出非 unknown 的分类（严格取第一个，
  不做投票 —— 投票会让同一部作品在两次同步之间来回跳分类）。
- 归类重算挪到**指纹判断之前**，每轮都算；只写真正变了的行（`categories_updated`），
  没变的行连 `assigned_at` 都不动。
- `migrate_legacy_category_keys()` 迁三张表的脏键（分类字典 / 分类排期 / 作品归属）。
  判定**不硬编码清单**，而是「拿键过一遍 `genre_name_cn`，归一后拼出来和自己不一样 = 脏键」——
  将来 TMDB 再漏翻别的分类，这一步自动收掉。目标键已存在时删影子行、保目标行；幂等。
- `recompute_work_categories()` 只动归属表，**不生成 `SCLibraryVersion`** ——
  生成版本会造出一次「更新」事件，被当成追更推送出去。
- 用户拍板口径：**全部重算 + 同步修脏键**，不是只修新入库的。
  首次启动会把 586 部按真实 genres 重判；判不出来的仍留 unknown，**不猜**。

### 七、排期按库存分配，一个分类可以占多个时段

用户口径（第 2 条）：结合资源库各分类的作品数量均匀排期，空档时段太多，
作品多的分类允许占多个时段；把全部 TMDB 分类做成下拉，允许加行添加「分类 + 时段」。

先把空档的账算清：27 个分类里 **15 个零库存，却各自占着一个 2 小时段** ——
那 15 段必然一个作品都排不出来，这就是「空档太多」的主要来源。

**为什么不做「同分类多行」**：`sc_category_schedules` 上有 `(plan_version_id, category_key)`
唯一约束，SQLite 要改约束得重建整表，项目史上没有先例，风险不对等。
改为新增 `extra_windows` 列（TEXT 存 JSON `[[起,止],…]`），主段仍是 `window_start/end`。
**老行该列为空 = 单段，行为与改前完全一致**，所以历史数据不需要回填。

分配规则三条：

- **段数按库存**：`_largest_remainder(库存权重, 12)` —— 复用「名额按部」那套最大余数法，
  12 段刚好分完不浪费；库存 0 的分类**一段都不给**。实现上 `idx` 必须逐段递增，
  写成 `idx += n` 会让同一分类的每一段都取到同一个段（这个错真写出来过，测试直接抓到）。
- **段位按热门**：白天段 + 夜间段拼成偏好序，先拿白天段，热门分类排前面。
- **只挑落在推送窗口内的段**：`_stock_segment_pool` 先剔静默，再**优先挑完全落在主推送
  窗口内**的段 —— 只覆盖一半的段会让那个分类有一半小时根本推不出去。

判定统一到一处：`_hour_in_window` 处理跨午夜和全天；`_sched_allows_core` 是
「主段 + 额外段任一命中即放行」，但**小时 / 日上限照旧** —— 加时段不等于加额度。

前端：配置时间段那一列加了额外时段 chip（可增可删）；新增「添加排期规则」弹窗，
分类下拉是 27 项官方全集（可搜索），已配过的分类**直接更新那一段**而不是重复建行。
下拉选项在脚本区就拆成中性的「显示名 / 提交值」，模板区不出现后端字段名（v2.1.4 红线）。

### 八、批量采纳 / 一键 AI 调度开始看库存

用户口径（第 3 条）：把「批量采纳 AI 建议」和「一键 AI 调度」升级。

- **一键 AI 调度**（`build_even_plan`）：先按库存重排各分类时段，再算每小时配额 ——
  这样空档是从**配置层**消掉的，不再只靠 v2.1.53 的运行时补位打补丁。
  重排**只改时段**，不动启用状态、不动上限、不动已建任务（已建任务的推送时间是既成事实）。
  页面会弹「本次调度重排了这些分类的时段」列明细。
- **批量采纳**：
  - 库存 0 的分类跳过，并给中文原因（不是静默丢弃）。**前提是库里有货**：全库库存为 0
    （资源库还没同步过）时不做这个过滤，照 v2.1.6 口径全量采纳 —— 否则点一次批量采纳
    什么都不发生，又退回当年用户反馈的「有的按钮是灰的」那种体验。
  - 实测时段撞静默保护 → **退回库存分配的段**，而不是跳过这个分类（跳过等于让它彻底排不出东西）。
  - 库存多的分类拿额外时段，一天可以推多个时段。
  - 采纳完做一次**覆盖校验**：算出哪些小时一个启用分类都盖不到，用库存最多的分类补上，
    如实回显「补了哪几个小时、由谁补的」。

### 九、关掉假死期的两个放大器（轮询频率 + 状态查询）

这一条来自用户自己贴的内存分析：1.12G 是**假死态虚高**，不是无界泄漏（RSS 30 秒采样
1121→1132MB 稳定、单进程）。但它点出了两个放大器 —— 不制造假死，却让假死来得更快：

1. **前端进度轮询固定 2 秒、24 小时不停**，代码注释却写着「空闲时降为 5 秒」——
   实际根本没有降频逻辑。池一满，每次请求还要干等 30 秒才失败，几十条这样的请求叠起来
   就是连接与内存一起涨。
2. **`mirror_status` 和明细接口为了给几十行补作品名，执行 `select(MirrorMedia).all()`**，
   把整张映射表的 **ORM 实体**都建出来塞进 identity map。前者是每 2 秒被调一次的接口。

改法：

- 轮询改**自排程**：任务运行中 2 秒（要看清进度），空闲 10 秒；页面切到后台
  **完全不发请求**，切回来立刻补一次。用 `clearTimeout` 自排程而不是 `setInterval` ——
  固定间隔在慢响应时会叠加请求，那正是假死期最怕的。
- 名字查询改**两列投影**（`id → title_standard`），不再实例化实体。语义完全一致，
  三条行为用例（失败明细 / 待复制明细 / 待办清单）守着名字不许退化成空串，
  另有一条守「映射行被删掉的孤儿文件给空串而不是 500」。
- 顺手纠正一处陈旧文案：页面上「空闲每 2 秒刷新」改成与真实行为一致的「空闲每 10 秒刷新」。

**这一版没做的**：把投影再收成 `media_id in_ (…)` 只查真正用到的那批 id。
那需要把几十行明细的构建顺序整体前移，属于结构性重排 —— 在急救版本里不值得冒这个险。
投影化已经把最贵的部分（实体与 identity map）去掉了。

### 十、验证

- 全量 **2323 passed**（池隔离那批是 2273：`test_v2154_pool_isolation.py` 11 项 +
  `test_v2154_conn_not_held.py` 3 项；本次合并新增 50 项 =
  `test_v2154_category_normalize.py` 21 项 + `test_v2154_schedule_by_stock.py` 17 项 +
  `test_v2154_poll_and_status_light.py` 12 项）。
- **连接池那半（问题 ①）的反证四轮全部变红**：
  ① `get_db` 退回 job 池 → 1 条红；
  ② 漏装 API 池的归档过滤 → 2 条红（红线守门）；
  ③ 去掉整轮硬超时 → 2 条红（**这一轮耗时 30.49 秒，正好复现「一轮真的卡住」**）；
  ④ 摘掉 `_walk_source` / `_poll_task` / `_b_file_candidates` 前的事务边界 → 各 1 条红。
- `test_v2154_conn_not_held` 的做法值得留着：不检查代码长什么样，只在**网络调用真正发生的
  那一刻**读 `engine.pool.checkedout()`。0 = 事务已收口，>0 = 手里还攥着连接。
- **业务改动那半（问题 ②）的反证五轮，全部变红**：

  | 反证动作 | 结果 |
  |---|---|
  | `_work_category` 退回只看代表资源一条 | 2 条红 |
  | 归属退回「只写一次」 | 1 条红 |
  | 脏键迁移整个变空操作 | 3 条红（三表迁移 / 幂等 / dry_run 各一条） |
  | `_sched_allows_core` 退回只认主时段 | 1 条红（额外段放行那条） |
  | 按库存重排整个变空操作 | 4 条红（只改时段 / 清零库存额外段 / 尊重主窗口 / 回显） |

  恢复后 55 项新用例全绿。
- **放大器那两条的反证**：
  ① 空闲间隔改回 2 秒 → 1 条红（`test_frontend_poll_intervals_busy_and_idle`）；
  ② 名字查询退回整表实体 → 1 条红（`test_status_endpoints_use_two_column_projection`）；
     同一轮里三条行为用例仍然绿 —— 说明它们守的是**名字取得对不对**，不是代码长什么样。
- 一个真机才会暴露的坑：轮询判据最初命名 `mirrorBusy()`，与页面已有的
  「按钮 loading」ref `mirrorBusy` 重名，`npm run build` 直接
  `Identifier 'mirrorBusy' has already been declared`。已改名 `mirrorPollBusy`，
  并加一条用例禁止再出现同名函数 —— 这条也说明**前端必须先 build 再跑全量**，
  否则单测全绿、镜像里的前端是坏的。
- 三条用例被判为**旧口径固化**而按新口径重写，原因记在这里免得以后又改回去：
  - `test_v200` 断言推进游标的分类是 `genre:drama` —— 那正是英文键 bug 本身，改为 `genre:剧情`。
  - `test_v2146` 两条：一条断言「方案不会排到 8-10 以外」、一条断言「时段一行都不许动」——
    与「按库存重排 + 多时段」直接冲突，改为「分类 × 小时必须落在该分类自己的主段 + 额外段内」
    和「只许改时段、8 列上限不许动」。
  - `test_v2153` 补了 autouse fixture 把按库存重排打回空操作，让**运行时补位**单独被验证 ——
    否则配置层先把空档消掉了，那批用例就测不到运行时补位到底还活着没有。
- 与 ① 那条线（连接池）的关系：业务改动与假死**没有因果**，是同一轮里两条独立的线。
  但两者在线上会互相放大 —— 池满时「立即扫描」跑不完（`run_scan` 在 `_save_cursor`
  就拿不到连接），对账因此短路，已删作品永远等不到 `cleaned`。池修好之后，
  扫描跑完 → 对账才真正会执行。
- 真机复测口径（假死那半）：部署后如果 job 又卡住，页面应**仍能打开**（可能顶部报「服务繁忙」），
  日志里应出现 `[db] 连接池耗尽，快速失败：GET /api/xxx pool={...}`，能直接看出是哪个池满；
  `[share_center_v2] 单轮超过 180s 硬上限，本轮放弃` 出现后，下一轮应能正常跑。
  更根本的观察点：`last_message` 里镜像一轮的耗时应明显下降，且同步进行中页面不再卡。
- 真机复测口径（业务那半）：资源库里那两个分类应显示中文、不再出现「未分类」大片；
  分类-时间排期表里库存多的分类应出现多个时段（chip 可点开看），库存 0 的分类不再占段；
  排期表上「待排作品」列不再全「—」；点「批量采纳」时被跳过的分类会弹出中文原因。

### 十一、回滚

`IMAGE_TAG=v2.1.53`。回滚后池合并回一个 15 连接池、长任务又整轮持连接，假死风险随之回来；
`extra_windows` 列留着不影响旧代码（旧代码不读它），586 部的归类重判结果也仍然有效
（那是数据修正，不是代码行为）。

---

## v2.1.53 (2026-11-26)

> 这一版解决的是**排期表上空着的小时**：方案算出来某个时段一个分类都排不出货，
> 那个小时就整块荒着。现在改让库存最多的分类跨时段补上，但**你手动关掉的时段一律不占**。

### 一、空档时段由库存最多的分类补位

真机（2026-11-26，用户上报）：AI 一键调度生效、额度 60、18 个时段、88 部作品都落了库，
但当天 15 点落在「空档时段」—— 那一刻绑定时段的分类当天一部也推不出，计划里就没有 15 点
这一条，于是这个小时什么都不推。

要先说清一个前提：**同一时段内让位早就有了**（v2.1.47 的 `_fit_quota_to_backlog`，谁库存
不够就把名额让给同段里还有货的分类）。缺的只有一种情况：**整个时段一个分类都出不了货**。

补位要连过三道门，少改任何一道，那个小时还是建不出任务：

| 门 | 位置 | 不改会怎样 |
|---|---|---|
| ① 单分类缩表 | `plan_engine` 的 `_current_hour_window` 把候选压成当班那一个分类 | 补位时段仍只有那个没货的分类在跑 |
| ② 分类自己的时段窗口 | `_sched_allows_core` 里 `hour` 不在该分类 `ws–we` 内直接拒 | 补位分类即使有库存也被「不是我的时段」挡掉 |
| ③ 小时配额表 | `even_hour_quota` + `_even_allows`：小时不在 `items` 里直接返回空表、上限为 0 | 配额表里根本没这个小时，全拒 |

三条边界：

- **只补当前小时到 24 点** —— 不回溯、不补已经过去的小时（补过去只白耗库存，没有任何意义）；
- **绝不突破你手动关掉的时段** —— `_hour_open_for_borrow` 同时校验主推送窗口与静默保护，
  落在里面的一律不补；
- **不发明额度** —— `_borrow_quota` 用的是同一套 `_largest_remainder` + `_fit_quota_to_backlog`，
  额度仍然只有 `cap` 这一份，只是换了个分配对象；`SCCategorySchedule` 一行都不写（保持只读）。

补位的小时会记进方案的 `borrowed_hours`，`plan_engine` 与 `forecast_schedule` 用的是**同一份**
`_borrowed_hours(plan)` 放行 —— 预测和实跑必须同源（v2.1.19 红线）。老方案没有这个字段时
返回空集，行为与改前完全一致；新增运行时配置 `sc_even_borrow_enabled`，默认 `true`，
关掉即回到原样。页面状态条会写「其中 N 点原本没有有货的分类，已改由库存最多的分类补位」，
明细弹窗里还会说明「你自己关掉的时段不会被补位占用」。

### 二、顺手修的一个独立回显 bug

排期明细里「待排作品」整列显示「—」：`api_even_plan` 的 detail 漏写了 `backlog` 字段，
前端按 `backlog != null ? 值 : '—'` 渲染，就整列落到了「—」。数据本来就在 `backlog_snapshot`
里，不是算不出来，只是没往响应里放。已补上（同时补上 `borrowed_hours`）。

### 三、验证

- 全量 **2259 passed**（v2.1.52 为 2242，新增 17 项，见 `test_v2153_even_plan_borrow.py`）。
- 反证三轮**每一轮都变红**：共 7 次红、覆盖 5 条不同用例 —— `test_empty_slot_gets_borrowed_quota`
  与 `test_even_plan_api_exposes_borrowed_hours` 在第②③轮各红一次，所以「7 次」不等于「7 条」。
  ① 让 `check_window` 形同虚设 → **1 条红**（`test_check_window_only_skips_the_window_gate`）；
  ② 去掉「只补当前之后」→ **3 条红**（`test_empty_slot_gets_borrowed_quota` /
  `test_borrow_never_touches_past_hours` / `test_even_plan_api_exposes_borrowed_hours`）；
  ③ 回到改前行为 → **3 条红**（`test_empty_slot_gets_borrowed_quota` /
  `test_even_plan_api_exposes_borrowed_hours` / 端到端 `test_engine_actually_builds_tasks_in_borrowed_hour`，
  它变红说明 15 点原本是真的建不出任务，不是测试凑出来的绿）。
- 新增用例用 `clock_1500` 把时间冻结到当天 15:00（上海），否则深夜跑全量必然假红。
- 真机复测口径：空档小时（如 15 点）当轮应真的建出任务；状态条出现补位提示；
  主推送窗口外与静默保护内没有被补位占用；「待排作品」列不再全是「—」。
- 回滚 `IMAGE_TAG=v2.1.52`。回滚后只是空档小时重新荒着，不新增表、不改库结构。

---

## v2.1.52 (2026-11-26)

> 这一版修一个**安静得吓人**的问题：A 库换了源，B 库几天不动，界面上全是绿的。
> 根因不在 utime 判据，而在「每轮必列哪几层」被写死成了**层数**。

### 一、轻量扫描的「必列」改按业务角色判，不再按层数

真机（2026-11-26，用户上报）：`庶女 (2026) {tmdb-342038}` 的 A 库 S01E01–E06 整批换源 ——
fileId 全新、size 从 3–5 亿涨到 15–21 亿、清晰度升到 `2160p.HDR Vivid.60fps`，而 B 库与
映射表还是旧版，几天不动。只读排查坐实：A 库季目录 utime 已变，DB 缓存里是旧的；
**作品根目录自身的 utime 没变**。

`MANIFEST_ALWAYS_LIST_DEPTH = 2` 的注释写的是「0=源根、1=分类目录、2=作品目录」，
这个前提只在**分类只有一级**时成立。结构一旦是 `A根/国产剧/古装/庶女/Season 1`，
作品根落到第 3 层 → 走「缓存可复用」分支 → 缓存里季目录的旧 utime 被原样带进 A 树
→ 季目录也判「未变」→ 换源产生的新 fileId 永远进不了 A 树，增量检测无从发现。
唯一能补的通道只剩 24 小时深度兜底，于是「换了源要等一天才动」。

修法**不加深层数、不提高全量频率**，而是把必列判据换成业务角色。新增
`always_list_dirs()` 算出这份「必列名单」：

- **已知作品目录**（已有映射的作品在 A 库的目录）每轮必列 —— 列它的唯一目的就是拿到
  季目录的**实时 utime**（作品目录自身 utime 不会变，这正是常量注释里那条实测结论）；
- 这些目录的**分类祖先链**也每轮必列 —— 多级分类层不列，分类里新增的作品同样看不见。
  祖先链靠清单里的 parent 内存追溯，**零接口请求**。

两条硬边界：

- **只列这一层，绝不向下传染** —— 传染就等于对这些作品做全量下探，轻量扫描直接废掉；
  季/集目录仍然只按 utime 变化与深度兜底下探；
- **单级分类结构下调用量一个请求都不多** —— 作品根本来就在第 2 层必列范围内，这一版
  只对原本漏掉的多级分类补齐。

新增运行时配置 `mirror_always_list_works`：留空 / `all` = 全部每轮必列（默认）；
`off` / `0` = 关闭（退回旧判据）；填 N = 每轮取「最久没核查过」的 N 部，N 轮覆盖全库。
`last_message` 会回显「含 N 个作品或分类目录的定点补查」，多列了多少能被核对。

### 二、验证

- 全量 **2242 passed**（v2.1.51 为 2225，新增 17 项，见
  `test_v2152_always_list_by_role.py`）。
- 反证两轮全部变红：摘掉必列分支 → 4 条红（含端到端「换源没被发现」）；
  让必列向下传染 → 3 条红（含「单级分类调用量不许增加」这条守门）。
- 真机复测口径：多级分类下的作品换源后，下一轮同步当轮就应出现新文件行、旧行落到
  「被替代」；`last_message` 里的「列目录 N 个」只应比改前多出多级分类那几层。
- 回滚 `IMAGE_TAG=v2.1.51`。回滚后只是又变回「换源要等深度兜底」，不新增表、不改库结构。

---

## v2.1.51 (2026-11-25)

> 这一版只做一件事：**把「明明修好了、看着却还挂着」的残留清干净**，顺带把单轮时长
> 收进可预期范围。四条都是 2.1.50 真机跑起来之后才暴露的。

### 一、作品状态自愈巡检（补 2.1.50 的残余盲区）

2.1.50 把「作品状态由谁定」收成唯一判据，但**重算只在作品被扫到、被轮询或被重试时
发生**。真机证据（2.1.50 已在跑）：某部作品 284 行全部已同步、改名也全部完成，作品级
`status` 停在 `failed`，看板「作品级·镜像失败」一直挂着它 —— 而它因为历史清单损坏
一直不进本轮 works 清单，于是没有任何路径去重算它。

新增 `reconcile_stale_media_status()`：一条 SQL 找出「**有**文件行、且**不存在**任何
非终态文件行、状态却不是 `synced`」的作品，逐个走唯一写入口 `reconcile_media_status`
纠正。两条硬边界：

- **一条文件行都没有的作品绝不碰** —— 目录都没建出来就翻成「已同步」是骗人；
- 判据仍然只有 `media_status_from` 一份，巡检只负责挑候选。

纯 DB、不联网，挂在同步收尾与轮询收尾两条路径上（后者不经过 `sync_rule`），
新增 `status_healed` 计数。

### 二、轮询失败先核对 B 库再判死

光鸭 `task_status != 2` 有三种原因：真失败、轮询次数用完、超时。后两种文件可能已经
落到 B 库了。旧写法一律 `mark_file_failed`，代价是：页面先显示失败、白耗一次自动尝试
次数（提前触发「已停止自动重试」的文案）、还要等下一轮全局回填才救回来。

改为先用与定向重试同一个 `_backfill_ids_for_media` 核对，已找到的行跳过判死；
任务的 `failed` 计数口径不变 —— 任务本身失败仍然是事实。

### 三、待重试作品批设上限并按「最久未处理」轮转

这类作品是**追加**进队列、不占单轮名额的（2.1.9 为修「89 条文件永远卡 pending」而
设计）。失败作品一多，单轮实际处理部数就没有上限：每部作品至少 N 个文件 ×
`MIN_FILE_IDLE_SECONDS` 的节流，单轮可能长到跨过下一个调度周期；一旦被外部超时
打断，整轮白跑、`last_run` 不更新，反而把 2.1.9 要修的病放大。

改为按 `last_synced_at` 升序取前 N 部（默认**等于单轮名额**，可用
`mirror_retry_works_max` 覆盖，0 = 不限即旧行为）。**没有按目录顺序硬截** —— 那样排在
后面的失败作品永远轮不到，是比原问题更坏的回归。新增 `retry_capped_out` 如实报
「因上限本轮没排上」的数量。

### 四、待改名口径唯一化

真机反馈：看板「待改名 2」，而那两条实际早已改名。核对发现这条口径有 **5 份**实现：

| 位置 | 算几种状态 |
|---|---|
| 看板文件级 `rename_todo` | `""` / `pending_visible` / `NULL` |
| 明细「文件待改名」 | 同上 |
| 后台复查 job 计数 | 上面 3 种 + `failed` |
| `rename_mirror_files` 选批 | 上面 3 种 + `failed` |
| `stats["remaining"]` | `!= "done"`，把 `skipped_ascii` / `skipped_legacy` 也算成待改 → 永远归零不了 |

收敛成 `RENAME_PENDING_STATUSES = ("", "pending_visible", "failed")` +
`rename_pending_filter()`（SQL）/ `rename_is_pending()`（对象判据），五处全改走它。
跳过类终态（本来就没有中文名要换 / 历史行默认不回刷）不再计入待改名。

### 五、验证

新增 `tests/test_v2151_status_heal_and_retry_cap.py`（22 项），覆盖：自愈巡检的
四类边界（无文件行 / 还有活行 / 卡在 syncing / 规则隔离）、轮询失败两条分支
（B 库有 → 判成功且不耗次数；B 库无 → 照旧失败）、重试批的上限与轮转（含
「第二轮不许还是同一批」的反证）、待改名判据的 SQL 版与对象版同源。

反证已做：六处改回缺陷版**全部变红**（截断改回不截、去掉轮转排序、巡检不排除还有
活行、巡检不要求有文件行、轮询不回填、轮询不跳过已救回行）。

顺带修掉两条**时间性假红**：`test_forecast_reflects_even_plan` 与
`test_forecast_quota_is_in_works` 依赖「今天的未来整点」，23:00 之后跑全量时剩下只有
当前那一小时，必然假红（本机 23:02 发版撞上，22:47 同一套代码全绿）。新增
`conftest.forecast_at_noon` fixture，把预测侧读的时钟冻结到当天上海正午，造数仍用真实
时间。

全量 **2225 passed**（v2.1.50 为 2203，新增 22 项）。回滚 `IMAGE_TAG=v2.1.50`。

---

## v2.1.50 (2026-11-25)

> 三件事凑到了一版，都是真机上「明明修好了，看着却没好」的那类问题：
>
> ① 阅读量采集要人工收手机验证码才能在服务器上登录，太费劲；
> ② 推送卡片点一下到底有多少人感兴趣，以前完全看不到；
> ③ 定向重试把整部作品 284 行全改成已同步了，作品在页面上还挂着「失败」。

### 一、阅读量采集：登录从「两步人工」变成「零步」

真机痛点：登录 tgapi 太费劲 —— 换号要重新收码、验证码超时就失败、
还要在服务器上长期养一个真人账号的会话。

关键事实（实测 + 本轮核对）：**Bot 走 MTProto 一样能读到 `Message.views`**。
`getHistory`（拉历史）对 Bot 会被服务端拒，但我们本来就只需要按 message_id 精确取一条，
`get_messages(ids=...)` 是放行的。于是整条链路改成只用推送 Bot 自己的令牌：

- 会话文件 `tg_bot_<bot_id>.session`（此前按手机号派生），换 Bot 等于换会话，不串号；
- 令牌直接复用「Bot 管理」里那一条密文，不再另存；
- **首次采集自动签入**（`_ensure_authorized` 发现未授权就当场 `sign_in(bot_token=...)`），
  人工零操作；管理页那个按钮退化成「测试连接」，不点也能用。

### 二、手机号 + 验证码彻底下线

`request_login_code` / `complete_login` / `_PENDING_LOGIN` / `tg_phone` 配置键、
`/stats/login/code` 与 `/stats/login/verify` 两个接口、页面上的手机号输入框与验证码输入框
**全部删除**，不留半套（留一半只会让人以为还能用）。新增 `/stats/login/bot` 一个入口。

顺带修掉一处必炸项：`TelegramClient(..., api_base=...)` —— telethon 1.44 没有这个参数，
传了就是 `TypeError`，采集链路一进来就崩。现已删除（需要自建 DC 时走 telethon 自己的
`connection` 参数，不在这里拼）。

### 三、推送卡片「想看」按钮 → 点击人数（新指标）

- 推送卡片在「📥 获取资源」下面加一行「👍 想看」，回调数据 `pc.<队列号>`；
- Bot 收到后按 `(队列号, 用户)` **去重**落库，回一句短提示，**不编辑消息**（卡片必须保持原样）；
- 只给真正推出去的卡片加：Bot 搜索结果不传队列号，因此没有这个按钮 —— 搜索不是推送，
  计入点击会污染口径。

**口径单列**：阅读量是 Telegram 给的累计**次数**，点击是我们自己数的**人**。
两者不同源、单位不同、也不保证同向（刷屏会让阅读涨，但不会让点击人数涨），
所以报表里单列「想看人数」，**不得相加、不得互相替代**。

### 四、作品级状态收敛成唯一判据

真机现象：某部作品 284 行全部 `已同步` + 改名完成，作品在页面上仍是「失败」。

根因不是某一行算错，而是「作品状态由谁定」有**四套实现、口径各不同**：
扫描轮看全部文件行（唯一正确的那套）、任务轮询按「最后一个任务」定生死、
定向重试**根本不重算**只写 `last_synced_at`、复制轮只看本轮 `copy_jobs` 有没有失败。

收敛办法：

- 判据只留一个 `media_status_from(rows)`：任一行不在 `已同步/被取代` 就是「失败」；
- 写入口只留一个 `reconcile_media_status()`，四个调用点全走它；
- 定向重试收尾补上与正常同步同一套动作：列一次 B 库回填 `target_file_id`
  （光鸭复制接口只回 taskId，这一步以前在重试路径里根本不存在），再重算作品状态。

### 五、验证

新增 `tests/test_v2150_bot_stats_and_clicks.py`（24 项）与
`tests/test_v2150_media_status_reconcile.py`（16 项）：bot 令牌登录与自动签入、
手机号入口确已删除、`api_base` 不再出现在客户端构造里、推送卡片与搜索卡片按钮差异、
点击按人去重且不改消息、点击人数与阅读量分列、接口不泄露内部键、
作品状态唯一判据与四处调用点、重试成功后翻「已同步」并补回文件 ID、
轮询不再按最后任务定生死、同步轮不掩盖历史失败行。
全量 **2203 passed**（其中本版新增 40 项）。
反证已做：各自撤掉对应实现后，两个新文件分别变红（14 项 / 收集期直接报错），恢复后全绿。

- 回滚：`IMAGE_TAG=v2.1.49`。回滚后新增的 `telegram_push_clicks` 表没人读写，
  多余一列不影响旧版；采集会退回「需要手机号登录」的旧链路。

---

## v2.1.49 (2026-11-25)

> 真机现象（用户原话）：「20 点整条 0 任务，额度白白作废」。
>
> 排查结论：`build_even_plan` 分配每小时名额时**只看在库待排量，不看今天还能不能推**。
> ① 某分类当日已到「单分类每日上限」，调度侧的 `_sched_allows_core` 会直接拒掉它，
> 可方案里照样写着「这个分类这个小时能出 N 部」—— 额度分出去了，一部也排不出来；
> ② 排期表里还可能有一行「动作冒险」这类**没有任何作品归属的分类键**
> （TMDB 官方分类只有「动作」「冒险」两条，不存在合并的那种），它有排期行、库存恒为 0，
> 同样白占名额，页面上还被显示成「未分类」。

### 一、名额只分给「今天真能推」的分类

`build_even_plan` 分配前先算每个分类今天还能推几部：

    可排部数 = min(在库待排作品数, (单分类每日上限 − 今日已推条数) ÷ 启用渠道数)

- 已达当日上限的分类**不进方案**，名额全部让给还有余量的分类；
- 权重与「这一小时能排几部」都用这个可排部数 —— 临近上限的分类权重自然变小；
- 折算要除渠道数：一部作品对每个启用渠道各建一条任务，日额度是**条**、名额是**部**。
  单渠道部署时除数为 1，与旧版行为完全一致（不会因为这次改动多排或少排）；
- 作废任务照旧不吃额度（沿 v2.1.47 口径）。

### 二、排不上的分类不再静默消失

方案里新增两份回显数据，都用中文分类名，**不带任何内部键**：

- `capacity`：每个分类今天真能推的部数（解释「为什么它只分到这么多」）；
- `skipped`：没分到名额的分类 + 一句可读原因（「今日已达单分类每日上限」
  / 「当前没有在库待排作品」）。

状态条上加一行「另有 N 个分类今天排不出作品、没分到名额」，明细弹窗底部按行列出
分类名与原因。这样「动作冒险那行白占名额」这类问题一眼能看见，不用去猜。

### 三、全部排不出时如实拒绝，不给假方案

- 所有分类都到顶 / 没库存 → 直接拒绝，并说清「N 个已到当日上限、M 个当前没有在库作品」；
- 单日推送总上限（`day_max`）已用尽 → 直接拒绝，提示明天再点或调大上限
  （调度侧 `_cycle_quota_gate` 本来也会整轮拒绝，给一份假分配没有意义）。

### 四、刻意不做逐小时扣减

方案是「每小时最多排几部」的**上限**，不是全天预算切片。逐小时扣减（把分出去的部数
从总量里减掉）会把下午之后的小时写成 0 —— 而用户的排期本来就与入库交替进行
（排完一批又入库），那样只会造成「下午起再也排不出东西」的假象。这条用测试锁住了：
库存 2 部、每小时额度 6 部时，每个可排小时的配额必须一样，不能随时间递减。

### 五、刻意不动

- 分类时段、周维度时段、时段 AI 建议一行没改（`SCCategorySchedule` 只读）；
- `plan_engine` / `forecast_schedule` 的消费方式没改，实跑与预测仍吃同一份 `even_plan`；
- 名额单位、作废口径、库存漂移提示全部沿用 v2.1.47。

### 六、验证

新增 `tests/test_v2149_even_plan_daily_room.py`（13 项）：触顶分类不进方案、
权重按剩余额度、双渠道日额度折部数、排期行引用了不存在的分类键时进 `skipped`、
全部排不出与总额度用尽的拒绝文案、作废不吃额度、**不逐小时扣减**（反证）、
回显不露内部键、前端确实消费 `skipped`、源码守门。
全量 **2163 passed**（其中本版新增 13 项）。
反证已做：撤掉后端改动后本文件 9 项变红，恢复后全绿。

- 回滚：`IMAGE_TAG=v2.1.48`。回滚后 `even_plan` 里多出的 `skipped` / `room_works`
  两段没人读，不影响调度；旧版会重新按「只看库存」分配名额（即本版修掉的那个问题）。

---

## v2.1.48 (2026-11-25)

> 真机事故：「完美世界(2021)」A 库 184 个文件（24 个视频），B 库目录建出来了，但 184 行
> 全部失败（「B库未找到已同步文件」），该作品既不在 A 库作品清单里、也查不到映射行。
>
> 根因是一条链：`save_dir_manifest` 把 `files_json` **按字符硬截**到 20 万字符 →
> 这个目录序列化后恰好 20 万字符，截断点落在 JSON 中间 → 落库的是**非法 JSON** →
> 下一轮 `load_dir_manifest` 解析失败后 `except: files = []`，当成「这个目录没有文件」→
> `_has_video` 判「没有视频」→ `_discover_works` 跳过整个目录 → **作品从 A 库消失**，
> 而且不会自愈（清单 utime 没变，轻量扫描一直复用这份坏清单）。

### 一、清单落库：JSON 永远合法，绝不切字符

`save_dir_manifest` 改为「预算内**完整装下整条**」：逐条累加，装不下就停在**条目边界**上，
绝不切字符串。装了多少条留在 `files_json`，**真实条数另存 `n_files`** ——
`n_files > len(files)` 就是「清单被截」，不新增列也能判断。

预算单位是**字节**（老代码是字符；中文按 3 字节算，同样的字符数折成字节会更小），
所以默认给到 **1 MB**：184 集这种目录必须一条不落地装下 —— 丢一条就是少镜像一集。
两个键可在运行时配置里调：`mirror_manifest_max_files_kb`、`mirror_manifest_max_children_kb`。

### 二、坏行不再是「空目录」：强制重列自愈 + 作品不许消失

- `load_dir_manifest`：解析失败不再静默返回空列表，而是标 `files_broken=True`
  并把内存里的 `utime` 归 0 → 轻量扫描的「缓存可用」判据必然不成立 → **本轮强制重列
  这个目录**，重列后写回合法 JSON，坏行自动修好；
- `_has_video`：清单**看不全**（坏行，或 `n_files` 大于实际存下的条数）时，只要
  `n_files > 0` 就按「有视频」处理 —— 看不全 ≠ 没有视频。真正的空目录（`n_files=0`）
  照旧判空，分类目录照旧下探，不会被误当成一部作品；
- 缓存复用的目录把 `n_files` / `files_broken` 一起带进节点，避免「从缓存还原出来的
  目录」又退化成空目录。

### 三、可见性：清单看不全必须报出来

同步汇总（`last_message`）新增一行：`⚠ N 个目录的清单看不全（老版按字符硬截留下的坏行
本轮已强制重列）`。落库时若某目录超过体积上限也会写一条 warning 并计入
`walk_manifest_saved.truncated`。这条口径的底线是：**作品可能漏采这件事，不许静默**。

### 四、修完之后，那 184 行怎么恢复

升级后先等一轮同步：作品会重新出现在 A 库清单、映射行也回来。但这 184 行的失败次数已经
用满（v2.1.42 起试满上限的失败行不再自动重排，归人工处理），所以到
**「镜像同步 → 待重试文件」** 里选中它们点**重试**即可补齐；也可以对这部作品单独点
「重试整部」。不需要清库、不需要重建 B 库目录。

### 五、刻意不动

- 轻量扫描的判据（`MANIFEST_ALWAYS_LIST_DEPTH=2`、utime 比较、深度兜底周期）一行没改；
- 「不把没扫到当成已删除」的清理红线照旧（`tree_ok` 逻辑未动）；
- A 库目录清单表的**结构没变**（不新增列、不做 ALTER 迁移），老库直接可用。

### 六、验证

- 全量 **2150 passed**（v2.1.47 为 2134，新增 16 项）；新增
  `tests/test_v2148_manifest_never_truncated.py`（16 项），含两条反证：
  ① 同一份 184 条数据，老写法截断后 `json.loads` **必然抛错**（事故现场固化），新写法
  完整装下且可解析；
  ② 树里放一个「清单坏掉、但 `n_files=184`」的作品目录：改前作品消失
  （`_discover_works` 返回空）、改后作品在；同时验证真空目录仍然判空。
- 升级：`docker compose pull && docker compose up -d`。
- 回滚：`IMAGE_TAG=v2.1.47`。

---

## v2.1.47 (2026-11-25)

> 用户两条口径：「1、已作废不算任务条数」「3、继续优化优化调度逻辑」。
>
> 查下来是三个各自独立的缺陷，都只关于**额度怎么算**，一处也没碰分类时段配置：
> 作废的任务一直在吃额度、均匀排期的名额单位算成了「条」而不是「部」、
> 名额是生成那一刻的静态数字（小分类用不完的名额全天空转）。

### 一、作废任务不再吃额度

「每日推送总上限」「单分类每日上限」「均匀排期的每小时名额」这三处统计此前都是
`count(任务行)`、**不看状态**，于是用户取消（`cancelled`）、清理归档（`cleaned`）、
判为无效推送（`invalid`：链接作废 / 资源已移除 / 建链失败）的任务照样占额度。
真机表现就是「明明没推出去几条，当日额度却满了」。

现在统一排除这三类（`VOID_TASK_STATUSES`）。**`skipped`（已跳过投递）故意不排除**：
它有两种来源——同一部已发过、这次按去重跳过（确实没发），以及孤儿在途任务归档
（进程中断，无法确认到底发没发）。后者有真的发出去的可能，宁可让它继续占额度，
也不凭猜疑多放一个名额。失败任务（`failed`）同样保留，它确实尝试投递过。

额度单位不变，仍是**条**——页面上「单日推送总上限」「单分类每日上限」写的就是条数。

### 二、均匀排期的名额按「部」计

名额是「每个时段排几部作品」，但消费侧此前比的是**任务条数**。一部作品推频道 + 群
是两条任务，于是「配额 2 部」在双渠道部署下只排得出 1 部——实排永远只有配额的一半。

改法：新增作品级计数 `category_work_counts`（实跑）与 `cat_works`（预测），
`_category_hour_counts` 改 `count(distinct work_key)`；原先按条计数的
`category_task_counts` / `cat_counts` 保留，继续服务「单分类每小时上限」与总额度
（那些本来就是条）。两个计数器单位不同，注释里写死了不许互相顶替。
这与「时段匀速」的分母口径一致——那处早就是按部数算间隔，不是按条数。

### 三、名额夹到库存以内，用不完的回流

只有一个「按存量权重分」的静态名额时：一部只有 2 部作品的小分类，也按权重拿到
每小时 1–2 部，可排小时数 × 名额远大于它的库存，剩下的名额全天空转；作品多的分类
反被自己的配额卡住。

新增 `_fit_quota_to_backlog(quotas, room)`：名额先夹到该分类「这一小时真能排几部」
（在库存量与单分类每小时上限取小），削下来的部数按**剩余余量**为权重回流给还有货
的分类。回流总量 = 被削掉的部数，所以总和只会 ≤ 发布规则给的上限，**绝不因为回流
多排一部**；所有分类都到顶时，剩余名额就如实空着。

另外，资源库空着时不再生成一份「每小时 X 部」的假方案，如实回「没有在库作品」。

### 四、页面看得到「排期后又入库了」

方案里新存 `backlog_snapshot`（生成那一刻的在库作品数）。状态条在库存变化时多一行
橙色提示：`库存已变化 +N 部（生成时 A 部 → 现在 B 部），建议重新点一次「一键 AI 调度」`。
只报差额、不猜「差几部才该重算」，也不自动改方案——重不重算由用户按按钮决定。
库存读不到时不提示（不编数字）。

### 五、刻意不动

- **分类-时间排期**的时段、周维度、单分类上下限、「推荐时间段」的 AI 建议：一个字段
  都没改。生成逻辑对 `SCCategorySchedule` 仍然只读，测试里逐字段比对。
- **撤销**仍旧一键清空方案，回到「按优先级顺序吃满额度」的老行为；`even_plan` 为空时
  实跑与预测仍然全部短路。
- 额度值仍只来自配置（每小时推送上限 → 周期计划小时上限），代码不写死任何数字。

### 六、验证

- 全量 **2134 passed**（v2.1.46 为 2112，新增 22 项）。
- 新增 `tests/test_v2147_quota_void_and_even_refine.py`，含两条反证：
  ① 4 条作废 + 4 条已推、`day_max=6` 时不拦；把这 8 条全当已推（＝旧口径不看状态）
  则必拦，证明放行是排除了作废而不是门禁失效；
  ② 配额 2 部 + 双渠道下实排 **2 部作品 / 4 条任务**；并断言老口径（一部作品吃两个
  计数）在第 1 部之后必然把配额判满，只排得出 1 部。
- 升级：`docker compose pull && docker compose up -d`。
- 回滚：`IMAGE_TAG=v2.1.46`。

---

## v2.1.46 (2026-11-25)

> 用户反馈：「作品排期可能不够均匀（比如每个分类下的作品数量不一致，有的分类作品很多、
> 有的很少，有些分类可能不全，而且我们的排期是排期完成后又入库的）」，要求在发布规则里
> 增加**一键 AI 调度**的均匀排期。本轮范围由用户划定：**先只做「调整每个时段排的作品
> 数量」这一件事，不能影响原有的分类时段和时段的 AI 建议，逻辑不能冲突**。
>
> 查下来病根不在时段配置，而在**同一小时内的名额分配**：`plan_engine` 按
> `SCCategory.priority desc` 遍历分类，每个分类只要在窗口内就一路建任务直到
> `hour_max` 用完——于是优先级最高的那个分类把整点额度吃光，排在后面的分类每小时
> 都拿 0 部。排期表上看到的就是「少数几个分类占满整天、其余分类整天没有」。

### 一、一键 AI 调度：把每小时的名额分匀

「发布规则 → 分类时间排期」新增绿色按钮 **「一键 AI 调度」**（在「一键恢复默认」「批量
采纳 AI 建议」旁边）。点一下做三件事：

1. 读每类**在库待排作品数**（最新的在库快照，与调度同一份在库口径）；
2. 用**最大余额法**把该小时的额度按这个权重分给「这一小时里有窗口」的分类，
   每类至少 1 部（额度够时），作品多的多给、作品少的少给，谁也不至于被前排吃光；
3. 把结果存进活动版本的 `config_json.even_plan`，由调度与预测**同一份**数据消费。

配套三条边界：

- **额度不发明**：每小时额度先取「每小时推送上限」，没配再取周期计划的「小时」上限；
  两个都是 0（＝不限）时如实返回「没有可分配的每小时额度」，**绝不编一个数字**；
- **时段只读不写**：分配只读 `SCCategorySchedule` 的窗口、静默保护与主推送窗口，
  生成前后分类排期行**一个字段都不变**（时段、周维度、AI 建议全部原样保留）；
- **可撤销**：状态条上的「撤销」清掉方案，调度立刻回到「按分类优先级顺序吃满额度」的
  原行为。

### 二、调度侧：作品级再判一次（关键）

只在分类入口判一次是不够的——`_sched_allows` 每轮每分类只调一次，判的时候这个分类的
计数还是 0，一个分类照样能把整点额度吃光。所以配额**在作品级**又判了一刀：

- `plan_engine`：每部作品建之前先比「本小时库里已建 + 本轮已建」与配额，到顶就 `break`，
  把剩余名额让给排在后面的分类；
- `forecast_schedule`：同一位置、同一判据（`_even_allows`），保证「今日推送排期」与实跑
  算的是同一笔账（v2.1.19 红线）。

`even_plan` 为空（没生成过 / 已撤销）时两处全部短路，`_even_allows` 恒 `True`，
老行为零变化。

### 三、页面回显与明细

「分类-时间排期」卡片下方新增状态条：

- 生效时：`每小时 N 部（额度来自…）· 覆盖 M 个分类、K 个时段 · 合计 S 部 · 生成于…`，
  外加 **「按分类看明细（N）」** 与 **「撤销」**；
- 未生效时：说明怎么开，不给假数字。

明细弹窗一行一个分类：分类名 / 待排作品 / 覆盖时段 / 每小时 / 合计部数。状态条的数字与
弹窗条数出自**同一份方案**，点得开、对得上（v2.1.36 红线：每个计数都要有同谓词明细）。
回显里分类一律用中文名，`genre:` 这类后端键形态不出现在页面上。

### 四、刻意不动

- **分类-时间排期表**（`window_start/end`、`week_windows`、`hourly_limit`、
  `ai_window_*`、`ai_week_windows`、`ai_adopted`）与「推荐时间段」的 AI 建议：
  一行都没改，生成逻辑对它们只读不写（源码级用例守门）。
- 周期计划（小时/日度配额、静默保护、主推送窗口）、分类上限、
  「上新即时推送」插队通道：全部原样。
- 12 个 tab / 分享中心 4 个子页 / 所有按钮一个不删。

### 五、验证

新增 `tests/test_v2146_even_schedule.py`（27 项）：

- 算法：总和恒等于额度、额度够时每类至少 1 部、额度不足时按权重取前 N、
  作品多的分类拿得多、作品少的至少 1 部；
- 不发明数字：两个每小时上限都是 0 → `ok=false` 且**不往配置里写任何东西**；
- 只读时段：生成前后 `SCCategorySchedule` 全部字段逐一比对不变 + 源码级守门
  （生成函数里不出现任何排期字段赋值）；
- 调度真的分匀（反证）：先确认「没有方案」时第一个分类吃满 3 部、第二个 0 部，
  再断言生成方案后两个分类各有着落、总数不超额度；方案里名额为 0 的分类一部都不建；
- 预测与实跑消费同一份方案（同一判据、同一取配额入口）；
- 落库 / 撤销 / 回显不露后端名词；前端按钮、状态条、明细、撤销、额度来源齐全。

全量 **2112 passed**（v2.1.45 为 2085，本版新增 27 项）；前端已 `npm run build` 通过。

### 六、升级与回滚

- 升级：直接拉新镜像，无数据库迁移（方案存在 `config_json` 里，不新增表/列）。
- 行为变化：**只有点过「一键 AI 调度」才生效**；不点等于没这个功能。
  生效后排期会更均匀，总量仍受每小时上限约束，不会变多。
- 回滚：`IMAGE_TAG=v2.1.45`。回滚后 `even_plan` 是一段没人读的配置，不影响任何逻辑；
  也可以在页面上点「撤销」把它清掉。

---

## v2.1.45 (2026-11-25)

> 承接 v2.1.42「周/月限额下线」留下的半截状态。用户在看「周期计划管理」时发现：
> 周度、月度两个子页还在，各挂一个开关（周度休闲窗口 / 月度休刊）。这两个开关对应
> 后端 `_cycle_quota_gate` 里的 `week_rest_enabled` / `month_rest_enabled` 判定——
> 一旦库里旧值是 `true`，普通排期会在每周固定那天整段停排、或在月末整天停排，
> 而页面上再也找不到原因。用户原话：**「避免后续被规则卡住，而不知情」**。
> 本版把这两档从界面到后端判定一次性撤干净，并把历史遗留键在保存时清掉。

### 一、前端：周期计划只剩小时 / 日度

「周期计划管理」子页签从 `['小时','日度','周度','月度']` 收敛为 `['小时','日度']`：

- 「周度」页上的「周度休闲窗口」开关、「月度」页上的「月度休刊」开关整体删除；
- 卡片副标题从「小时/日/周/月度配额与静默保护」改为「小时 / 日度配额与静默保护」；
- 日度页补一句口径说明：推送量只按**日上限**控，一周推多少由每天的日上限自然累计，
  没有周闸门也没有月闸门；
- 前端 `scCyclePlan` 不再持有 `week_rest_enabled` / `month_rest_enabled` 字段，
  保存时不会再把这两个死键写回配置。

小时页（`hour_max` / `category_hour_max` / 静默保护三件套）与日度页
（`day_max` / `category_day_max` / 主推送窗口）**一项未动**。

### 二、后端：休止窗口判定删除，不留死代码

`_cycle_quota_gate` 里两段休止判定直接删除，同时删掉配套的死代码：

| 删除项 | 原行为 |
|---|---|
| `week_rest_enabled` 分支 | 命中「周 X 的 Y 点后」→ 返回 `weekly_rest`，整段停排 |
| `month_rest_enabled` 分支 | 命中「月末最后一天」→ 返回 `monthly_rest`，整天停排 |
| `period_start()` 的 `week` / 月分支 | 只剩日度后已无调用方，留着一个能按周/月统计的死分支 |
| 预测侧原因码 `weekly_rest` / `monthly_rest` | 前端「今日推送排期」会显示「已到本周休止时段」这类文案 |

保留的是**日度那一层**：`checks = (("day_max", "day"),)`、窗口固定上海自然日一天、
额度值来自发布规则。`summary` 侧 `day_quota` 文案不变。

### 三、历史遗留键：回显过滤 + 保存清理

新增模块常量 `RETIRED_CYCLE_KEYS = ("week_rest_enabled", "week_rest_day",
"week_rest_hour", "month_rest_enabled")`，两处生效：

- `GET /sc/cycle-plan`：回显时过滤掉这些键——配置里残留 `true` 也不会看起来「还管用」；
- `POST /sc/cycle-plan`：写回前 `pop` 掉这些键，下次保存就把它们从
  `config_json.cycle_plan` 里彻底清走。

周/月**限额**键（`week_max` / `month_max`）不在清理范围内：它们自 v2.1.42 起就没有
任何判定分支、也不接受写入，是纯数字、拦不住任何东西，且 `test_v2135` 的契约是
「代码里连字面量都别出现」，故不碰。

### 四、刻意不动

- `hour_max` / `category_hour_max` / `day_max` / `category_day_max` / 静默保护 / 主推送窗口
  全部保留，默认值不变（`hour_max=60`、`day_max=180` 等）。
- 分类-时间排期表（`window_start/end`、`week_windows`、`pref_rank`）与「时段 AI 建议」
  （`suggest_start/end`、`suggest_source`）完全未改。
- `diagnostics` 的「规则体检」早在 v2.1.42 就只回显 `quota_scope: "day_only"`，本版无需改动。

### 五、验证

新增 `tests/test_v2145_retire_week_month_period.py`（11 项）：

- 行为侧：休止开关全开 + 日额度不限 → `_cycle_quota_gate` 返回 `(False, "")`，
  与今天是不是休止日无关；日额度那层仍真实拦截（`day_quota`）；
- 反证：复刻 v2.1.44 的周休止分支，确认「同一组参数在旧代码下 100% 会被拦」，
  再断言新实现下 `plan_engine` 照常排期且 `quota` 不再是 `weekly_rest` / `monthly_rest`；
- 预测侧文案不含「休止 / 休刊」；
- 默认值/下线清单/原因码/保存夹逼四处源码契约；
- 接口：回显隐藏遗留键、保存清理遗留键（含「旧页面带死键回写」的模拟）；
- 前端：子页只剩 `['小时','日度']`、无两个开关、小时与日度九项配置一个不少。

同时更新：`test_v2142`（三处契约从「保留休止窗口」翻转为「必须没有」）、
`test_v141` / `test_v143` / `test_v144` / `test_v2143` 的版本锁（2.1.44 → 2.1.45）。

全量 **2085 passed**（v2.1.44 为 2073，本版新增 12 项）；前端已 `npm run build` 通过。

### 六、升级与回滚

- 升级：直接拉新镜像，无数据库迁移、无新增列。
- 行为变化：原先已被「周度休闲窗口 / 月度休刊」拦下的时段，升级后会正常排期。
  想恢复「某天停排」，改用周期计划的**静默保护**或**主推送窗口**（都还在）。
- 回滚：`IMAGE_TAG=v2.1.44`。回滚后那几个键虽已从配置里清走，但默认值都是 `False`，
  等同「不启用休止」，不会出现行为突变。

---

## v2.1.44 (2026-11-25)

> 承接 v2.1.43 的真机复盘：用户质疑「每轮说处理 20 部、实际只复制 2 部，A 库 713 部
> 却只映射 261 部」。逐行核代码后确认质疑成立：`plan_work_batch` 只按游标切 20 部、
> **不看作品是否已镜像过**，切到的多是早已同步的老片，指纹全命中 `synced_rows` 后
> `unchanged += 1; continue`，一部不复制，名额白白吃掉，452 部未镜像作品排在游标
> 后面永远轮不上。本版修掉这个口径，并严格守住用户两条硬要求。

### 一、单轮名额严格等于配置值

`plan_work_batch` 新增可选参数 `mapped_keys`（已镜像作品的 `work_key` 集合）。
传入时从**游标之后**的环形顺序里先收未镜像作品，收不满 `max_works` 再用已镜像存量
按目录顺序补位，**总长绝不超过 `max_works`**。

- 名额来源：`rule.max_works_per_run`（规则配置），代码不写死数字。
- 不再另开「不占名额」的旁路批——初版实现曾把新作品做成独立优先批，会让单轮实际
  变成 2× 配置量，本版已删掉该旁路（`select_new_works` 函数移除）。
- `mapped_keys=None`（默认）时**完全保持 v0.9.0 旧语义**，其他调用点零影响；
  映射清单查询失败即降级为 `None`，本轮退回纯游标轮转，**绝不**把全库当新片重刷。

### 二、每轮接着上一轮的游标往后走

游标取**本轮批里最后处理完的那一部**（与 v0.9.0 同义），下一轮从它之后接着走：

- 不重复扫目录头部——真机量级模拟（713 部 / 261 已映射 / 名额 20）连跑 25 轮，
  游标位置 280 → 300 → 320 …逐轮后移，零重复；
- 头阻塞消除——某部作品反复复制不成功（始终未镜像）也不会卡在队首反复占名额；
- 无永久跳过——走到目录末尾自然回绕，全部作品最终都会被轮到；
- 452 部未镜像作品在 23 轮内全部覆盖，单轮最大批始终 = 20。

### 三、回显

`last_message` 在「本轮限额 N 部 / 实处理 N 部」之后补一句
`· 其中新作品 M 部（余 K 部未镜像，按目录顺序接着上一轮往后做）`，
让用户能直接确认未镜像库存在往前推，而不是只看「处理了 20 部」。

### 四、看板补上 A 库一侧，整体镜像进度可见

用户追加反馈：「看板里面只有 B 库的没有 A 库的，整体镜像进度看不到」。

**根因（确定性 bug）**：`_write_pipeline_snapshot` 有 10 个调用点，其中
`stage=copy / skipped / failed` 等多处**不传 `a_works`**，默认值 0 会把上一份快照里的
「A 库作品总数」直接覆盖成 0。于是作品级分母退化成映射清单条数（纯 B 侧数），
页面只剩 B 库的数字，整体进度无从谈起。

**修法**：
- 快照写入时，本轮没采到 `a_works` 就**沿用上一份快照**的值，绝不回写 0。
- 作品级分母改为**从 A 库目录清单重建**：用 `mirror._discover_works` 对
  `mirror_dir_scan` 重建作品清单（复用同步同一份判定逻辑，不另写近似 SQL），
  带 120 秒进程内缓存，避免前端轮询时反复重建目录树。
- `levels` 新增 `overall` 块：A 库作品数 / 已镜像 / 未镜像 / 完成度 / 分母口径。
  作品级 items 前面加「A 库作品」「未镜像作品」两项，A 侧数字在页面上是**看得见的数**。
- 「未镜像作品」的明细用**同一个清单**过滤已映射的 `source_dir_id` 得到，
  页面数字与点开条数必然一致；目录清单还没建立时，明细接口明确返回 409
  「先执行一次同步」，**不编造、不拿 B 库条数冒充 A 库规模**。
- 前端在「同步状态」顶部新增「整体镜像进度」：进度条 + 已镜像 / A 库共 / 未镜像
  三个数字 + 分母口径说明；清单未建立时显示「待采集」并给黄色提示。

### 五、刻意不动的部分

- `rule.works_cursor` 字段与持久化语义不变，只改切批时的取数口径。
- 增量批（有新增/变化的老片优先）、缺集补丁、待重试三条修补通道口径不变：它们是
  「已镜像作品的修补」，与「从未镜像过的新作品」不是一回事，仍不占存量名额。
- C/B 类判定仍由 prepass 覆盖全量作品，不依赖本批是否切到。

### 六、验证

- 新增 `tests/test_v2144_unmapped_first.py`（29 项）：名额硬约束、游标连续、
  未镜像优先、存量补位、回绕取头部未镜像、头阻塞消除、老 bug 反证、接线与降级，
  以及看板 A 库侧（整体进度取值、A 库数字与明细同源、清单缺失时如实报错、
  真造一棵 A 库目录树验证作品清单与未镜像数确实从清单算出来）。
- 旧 `tests/test_v090_work_cap.py`（8 项）全绿，证明 `mapped_keys=None` 时旧语义未被改动。
- 反证：`test_old_bug_scenario_now_picks_new_works` 构造「20 部已映射老片在前 +
  20 部未镜像新片在后」，老口径只切到老片（复现真机病根），新口径在同一名额内取到新片。
- 反证：`test_snapshot_a_works_not_wiped_by_stage_frames` 锁住「快照不得把 A 库分母
  抹成 0」；`test_levels_fall_back_honestly_without_a_library` 锁住「没有 A 库数据时
  必须标成映射清单作品，不许冒充 A 库」。
- 全量 **2073 passed**（前端已重新 build）。
- 真机量级模拟（713 部 / 261 已映射 / 名额 20）：连跑 25 轮，单轮最大批 = 20、
  游标位置 280 → 300 → 320 逐轮后移、零重复，452 部未镜像在 23 轮内全部覆盖。

### 七、升级与回滚

- 无需迁移、无新增依赖、无前端交互改动。
- 回滚：`IMAGE_TAG=v2.1.43`。

---

## v2.1.43 (2026-11-25)

> 用户升级 v2.1.41 后跑了一轮，反馈「处理流程里复制到 B 库显示 2、同步状态影视映射作品数
> 也没有增加」，并提三项看板优化；随后又追加一项「资源库按入库时间排序」。本版一次做完：
> **① A 库目录清单 + 轻量扫描**（不再每轮全盘扫，避免触发网盘风控）；
> **② 同步状态分作品级 / 目录级 / 文件级三栏**；**③ 处理流程只展示本轮作品级 + 文件级**；
> **④ 资源库按入库时间正序 / 倒序排序**。
>
> 回滚 `IMAGE_TAG=v2.1.42`。

### 一、A 库目录清单缓存 + 轻量扫描（不再每轮整盘全扫）

**为什么改**（用户原话：「第一次生成镜像同步 A、B 对比目录清单，后续每轮做轻量扫描，
比如只比较有变化的目录，避免每轮全盘扫描触发光鸭风控」）：
A 库真实目录数 ≥1436，v2.1.41 虽然把「静默截断」修好了，但代价是**每轮都要把整棵树列一遍**
——1400+ 次列目录请求，既慢又容易触发网盘限流（code=127）。

**判据（2026-11-25 线上只读实测）**：网盘目录条目本身带 `utime` / `ctime`，而且
「日韩演唱会」目录的 utime 与其直接子项最大 utime **完全一致** → 目录 utime 会随直接子项增删改更新。
所以可以缓存目录树 + 直属文件清单，下一轮只看 utime 变没变。

同时实测到一条反例：「国产演唱会」作品目录 utime 是 06:23，而它子目录（季）内容 18:21 才变
→ **作品目录的 utime 不随孙级变化更新**，所以「作品层」必须每轮照列（那一层正是用来发现
季目录 utime 变化的），这就是 `MANIFEST_ALWAYS_LIST_DEPTH = 2` 的由来。

**改法**：
- 新表 `mirror_dir_scan`（`MirrorDirScan`）：一规则一目录唯一（`uq_mirror_dir_scan`），
  存 `utime` / `ctime` / `files_json`（直属文件）/ `children_json`（子目录 id，顺序即网盘返回序）/
  `n_files` / `n_dirs` / `first_seen_at` / `last_seen_at` / `last_listed_at`；
- `load_dir_manifest()` / `save_dir_manifest()`：一次查询读进内存、零接口调用；
  **只有本轮真列过的目录**才刷新 `files_json` / `children_json` / `last_listed_at`，
  缓存复用的目录只刷 `last_seen_at` 与新的 utime（否则会把旧内容冒充成新采样）；
- `_walk_source()` 新增 `manifest` / `light` / `force_dirs` / `listed_out` 四个参数：
  · `light=True` 时，**根 + 分类 + 作品（层级 0/1/2）一律照列**，更深的季/集/子目录先看缓存：
    utime 与缓存一致 → 不下探，直接把缓存子树补进结果（`stats["walk_cached_dirs"]` 计数）；
    utime 变了 / 没有缓存 / 在 `force_dirs` 里 → 照常列；
  · `force_dirs` = **有未完成文件的作品目录**（`pending_work_dirs()`），且命中后**向下传染**：
    该作品整棵子树都实列，避免「季目录新列了、集目录还在用旧缓存」的半新半旧状态；
  · `listed_out` 回传「本轮真的发过列目录请求」的目录 id，只用来刷新清单的采样时刻；
- `plan_light_scan()` 决定本轮模式，**三种情况必须全量**：① 清单为空（第一次生成，建清单）；
  ② 到了**深度兜底周期**（新运行时配置 `mirror_manifest_depth_fallback_minutes`，缺省 `1440`
  分钟 = 一天一次全量核对）——轻量扫描只信目录 utime，万一个别目录网盘没更新 utime，
  那一支会被缓存永久挡住，周期全量是唯一的自愈通道；③ 调用方显式要求；
- 同步结果的 `last_message` 如实回显
  `本轮轻量扫描：实查 N 个目录，另 M 个沿用上次清单（X 部有未完成文件的作品已强制重查）`，
  或 `本轮全量核对：…` —— 用户提轻量扫描就是为了少打接口，这行必须能核对。

### 二、同步状态改成「作品级 / 目录级 / 文件级」三栏

**为什么改**（用户原话：「同步状态中需要按照实际的任务、库内的作品显示：分 3 个栏目」）：
原来四组小格子（文件传输 / 英文改名 / 目录 / 任务风控）是**按功能**切的，
看不出「A 库 713 部里镜像了多少、目录映射到哪一步、文件卡在哪一层」。

**改法**：`/api/mirror/status` 新增 `levels`，三组各带 `total`（分母）+ `percent`（完成度）+ 状态项：
- **作品级**（单位「部」）：镜像完成 / 镜像中 / 待镜像 / 镜像失败 / 目录已映射 /
  英文名已翻译 / 待翻译 / 已忽略翻译 / 含失败文件的作品；分母优先取「A 库上次扫描到的作品总数」
  （快照 `a_works`），缺失时退化为映射清单条数，并在页面上标明是哪个口径；
- **目录级**（单位「个」）：已映射 / 自动创建 / 降级命名创建 / 待创建 / 已清理待重建；
  分母取本轮目录清单里的目录数，没有清单时退化为目录映射登记条数；
- **文件级**（单位「项」）：已复制 / 复制中 / 待复制 / 待确认 / 复制失败 / 已停止自动重试 /
  已改英文名 / 改名失败 / 待改名 / 已归档 / 被替代。

**数字必须点得开**：新增 `GET /api/mirror/level/detail?level=&scope=`，与计数**共用同一份查询表**
（`_mirror_level_queries`），所以「数字说 N，点开就是 N 条」——计数一律 `count()`，不用
`len(截断后的清单)`。前端点任一数字弹出明细表（作品：分类/状态/文件数/失败文件/英文名；
目录：分类路径/状态/B 库目录/说明；文件：作品/文件/状态/已试次数/说明），超过 200 条时标注。

### 三、「处理流程与进度」只展示本轮作品级 + 文件级

**为什么改**（用户原话：「只展示本轮任务的作品级和文件级数量、翻译、映射进度、失败等状态」）：
这一块本来就是本轮口径，但只有 5 个节点（复制/改名/识别/分享/入队），看不到「这轮到底动了多少部、
多少文件」，只能靠 `last_message` 的一行文字猜。

**改法**：快照新增 `round` 块（`_round_stats_from_sync()` 从 `sync_rule` 返回值折算，只收白名单字段）：
- 本轮作品级：扫描作品 / 排队处理 / 已处理 / 增量优先 / 翻译作品 / 映射目录 / 异常跳过；
- 本轮文件级：提交复制 / 复制成功 / 复制失败 / 待确认 / 跳过 / 改名成功 / 改名失败。

页面在这 5 个节点下方多出「本轮作品级」「本轮文件级」两张卡；没有快照时明说「本轮还没有任务记录」，
不再拿历史累计冒充。

**顺带修掉真机上的口径病**（`works_done=28 > works_total=20`）：
`works_total` 原来取 `stats["batch_size"]`（存量轮转那一批），而 `works_done` 取 `stats["media"]`
（**整个队列**处理掉的作品数，含增量批次与待重试补齐）—— 增量一多，分子就超过分母。
现在分子分母都取本轮三段队列去重后的实际排队数（`queue_size`），两侧同源。
手动同步与定时同步两处快照都改了。

### 四、资源库按入库时间排序（用户追加需求）

**为什么改**（用户原话：「资源库增加一个作品排序功能：按照入库时间的顺序和倒序」）。

**改法**：
- `resources` 新增 `first_seen_at`（**首次入库时间**，老库启动时 `ALTER TABLE` 补列，并用当时的
  `scanned_at` 一次性回填，只跑一次）。刻意与 `scanned_at` 分开：`scanned_at` 在文件内容变化
  （size 变）时会被刷新，它其实是「最近一次变化时间」—— 拿它排序会出现「老剧补了一集就跳到最新」；
  `first_seen_at` 只在**新建行时写一次**，此后永不修改；
- `/api/library/series` 每个作品返回 `first_seen_at`（= 组内最早那一集的首次入库时间，
  归一成 UTC 时间戳再转 ISO，避免 naive/aware 混比报错）；取不到时给空串，**不填假时间**；
- 资源库工具栏新增「排序」下拉：`默认排序` / `入库时间：新 → 旧` / `入库时间：旧 → 新`。
  默认保持既有观感（不改默认行为）；空时间的作品一律排最后，不参与比大小。

### 五、其他

- 新增运行时配置 `mirror_manifest_depth_fallback_minutes`（缺省 `1440`，填 `0` = 关闭周期兜底）。
- 版本号六处同步 2.1.43；三处版本锁测试同步更新。

### 六、验证

- 新增 `tests/test_v2143_light_scan_and_levels_board.py`（31 项）：清单读写往返与「只刷真列过的目录」、
  轻量模式缓存复用 / utime 变了就下探、强制下探向下传染、首次全量 / 深度兜底 / 待处理作品强制、
  三层看板计数与明细同源、本轮快照字段与 works_total 同源、首次入库时间只在新建时写入、
  前端三栏与排序控件是否存在。
- 五项反证（改坏对应实现后用例必须变红）：深度常量 2 改 1、缓存复用也刷清单、
  `works_total` 回退 `batch_size`、明细 total 偏移 1、首次入库时间不写 —— 全部变红，
  确认这批用例真能拦住回退。
- 全量 **2044 passed**（前端先 `npm run build`）。

---

## v2.1.42 (2026-11-25)

> 两件按用户拍板改的口径：**① 复制失败的文件改成「重复 3 次即停、转人工」**，
> 不再无限自动重试；**② 周 / 月推送限额功能砍掉，只保留日度限额**。
>
> 回滚 `IMAGE_TAG=v2.1.41`。

### 一、自动复制试满 3 次就停手，交人工处理

**为什么改**（用户原话：「改成重复 3 次则不再自动处理，由人工介入处理」）：
每轮开工前，系统会把「有文件没复制成功」的作品**全部**挑出来插到队首重做，且不受单轮
部数限制。如果某个文件是永久性失败（源文件已被删、B 库拒收、重名冲突），它就一直挂在
「待重试」里 —— 那部作品**每轮都排第一、每轮重做一遍**：重新列一遍 A 目录、列一遍 B 目录、
再交一次复制请求，而汇总里的「重试 N」永远不归零。

**改法**：
- `mirror_files` 新增 `attempts` 列（老库启动时自动 `ALTER TABLE` 补列，默认 0）；
- 新增运行时配置 `mirror_max_file_attempts`（缺省 `3`，0/负数按 1 处理）；
- 所有**自动**失败出口统一走 `mark_file_failed()`：累加次数、写失败原因，
  第 N 次（默认第 3 次）失败时在原因后面直接写清
  `已自动尝试 3 次仍未成功，已停止自动重试，需人工处理`＋下一步该点哪个按钮；
- 试满的行**不再进自动重试池**（`retry_rows` 排掉），也**不再让所属作品每轮无条件排队**
  （`_works_with_pending_files` 排掉）—— 这才是「不再自动处理」的实质；
- **限流不算失败**：被网盘限流打回的行只标「待复制」，不吃这 3 次额度，下一轮照常重试；
- **人工介入有两条路**：勾选后「批量重试选中」→ **清零已尝试次数、重新给满额度**；
  「清理选中」→ 归档（不删文件，源文件放回来自动恢复）；
- 同步结果的 `last_message` 追加 `已停止自动重试 N 项（自动试满 3 次，等人工处理…）`，
  不让它们只是从数字里消失、让人以为已自愈。

**页面**：「待重试文件」面板新增「自动重试」列（显示已试几次 / `已停止自动处理` 标签），
标题旁给出「N 项已停止自动重试」；面板说明补了「为什么会停、两种走法、限流不算失败」。
诊断接口新增 `counts.files_auto_stopped`，与明细同源（明细里 `auto_stopped=true` 的那些行）。

### 二、周 / 月限额下线，只保留日度限额

**为什么改**（用户原话：「直接将周、月点限量功能砍掉，只保留日度限额」）：
日 / 周 / 月三层闸门并排拦截，周月额度长期远未触顶（实测本周用量约占周额度 38%、
本月占 12%），却让「到底被哪一层拦了」变得难解释，还要维护三套口径。

**改法**：
- `_cycle_quota_gate()` 的判定只剩 `day_max` 一层，统计窗口固定为「一天」；
  周窗口的 `timedelta(days=7)` 与月窗口分支一并删除，不留死代码；
- `CYCLE_PLAN_DEFAULTS` / 保存夹逼 / 规则体检（`rules_in_effect`，改为 `quota_scope=day_only`）
  全部去掉 `week_max` / `month_max`；
- 预测侧的原因文案去掉「本周 / 本月已达上限」两条；
- **库里已保存的 `week_max` / `month_max` 原样保留**（历史配置不删、不清零），只是不再生效；
- **休止窗口不是限额，保留**：周度休闲窗口、月度休刊两个开关照旧有效。

**页面**：周期计划里「每周推送总配额」「月度推送总量配额」两个输入框撤掉，
两个页签各留一句说明「已下线，只按日上限控量」——不留空壳输入框假装还能配。

### 三、验证

- 新增 `tests/test_v2142_retry_limit_and_day_quota.py` 15 项：次数累加与第 3 次改人工、
  试满行退出自动重试池、不再拖作品进队列、限流不吃额度、人工重试清零、
  `last_message` 回显、诊断计数与明细同源、前端列与文案、周月默认值与门禁与保存夹逼、
  预测文案。
- `tests/test_v2135_caps_from_publish_rule.py`：原「周/月额度也来自规则」两条改为
  「已下线、配了也不拦」，源码契约断言改为「只剩日度一层 + 无周窗口」。
- 反证：把 `_works_with_pending_files` 的过滤条件改成恒真 → `1 红`；
  把 `checks` 加回 `week_max` / `month_max` → `2 红`。
- 全量 **2013 passed**（前端先 `npm run build`）。

---

## v2.1.41 (2026-11-25)

> 一件真机反馈：**A 库 62T，镜像出来只有 11T，系统只处理了一部分文件，没有全量有序镜像**。
> 根因是遍历 A 树时有一道**静默的目录数上限**（400），撞上就截断、还报「完整」。
>
> 回滚 `IMAGE_TAG=v2.1.40`。

### 一、A 树遍历不再静默截断：默认全量、并发、带重试

**现象**：`mirror_rules.last_message` 长期显示

```
列目录 400 个/400 次请求 · A库文件 3993 · 本轮限额 20 部 / 实处理 20 部
（A 库共 241 部，余 221 部下轮继续）
```

400 这个数字每轮都一样，而 A 库远不止 400 个目录。

**根因**（实测，不是推测）：`sync_rule` 调 `_walk_source(api, rule.source_root_id)`，
函数签名的默认值是 `max_dirs: int = 400`，调用点没有覆盖 → 每轮只列前 400 个目录就停。
更糟的是返回的 `complete` 只表示「列目录请求是否都成功」，**与树有没有走完毫无关系**，
所以撞上限时 `if not complete: raise WebFileError(...)` 根本不触发，整轮把残缺的 A 树
当成全集继续往下走。

实测证据（2026-11-25，线上只读并发枚举，带退避、0 次失败）：
- 已列出 **741** 个目录时，待展开队列里还剩 **695** 个 → A 库真实目录数 **≥ 1436**；
- 400 个目录只覆盖约 **28%**，且每轮都从同一个起点重新走，**永远只镜像最前面那一小片**；
- 一次不做重试的并发枚举只看到 139 个目录 / 393 个文件，伴随 49 次限流失败 →
  光放开上限不够，必须同时加退避重试，否则限流会把枚举打成另一种残缺。

**修法**：
- `_walk_source(api, root_id, max_dirs=0, stats=None, *, concurrency=3, retries=3)`：
  `max_dirs=0` 表示**不限**（默认值从 400 改成 0）；BFS 逐层并发列目录
  （`asyncio.Semaphore` 控并发，`asyncio.gather` 收结果）；
- 新增 `_list_dir_retry()`：网络异常 / 限流 / 分页失败一律指数退避重试
  （`min(8.0, 0.5 * 2**i)`，默认 3 次），重试耗尽才上抛；
- 新增 `stats["walk_truncated"]`：**撞上限被截断时明确记账**，不再伪装成完整；
- 两个新运行时配置（`runtime_config.DEFAULTS`）：`mirror_walk_max_dirs` 默认 `"0"`、
  `mirror_walk_concurrency` 默认 `"3"`，`sync_rule` 从运行时配置读，不写死数字。

**配套红线（关键）**：截断的树**不是全集**。因此 `tree_ok = complete and not walk_truncated`，
`tree_ok` 为假时：
- C 类（A 库已无该作品）**整类暂停** —— 不清映射清单、不删 B 库文件；
- 「A 库源文件已删」的收敛判定**也暂停** —— 不把「没扫到」当成「已删除」；
- `last_message` 追加告警文案：`A 库目录数超过单轮上限，本轮只扫了一部分，「已无作品」的清理判定已暂停（不要把没扫到当成已删除）`；
- 定向重试单部作品（`max_dirs=80`）同样认截断，撞上限一律判失败并保留原状态。

### 二、每轮先查增量、再做修补、最后推存量（用户口径三步）

用户给的目标顺序：① 先按要求的顺序镜像 A 库全量作品；② **每轮开始时优先检查已复制的作品
有没有增量或变化**，有就优先处理，没有才继续复制存量；③ 完全的新作品按目录原有既定顺序进入。

**修法**：
- 新增 `detect_increments(db, rule, works, nodes) -> (work_key 列表, stats)`：
  **纯内存 + 一次行查询、零接口调用**，A 树里的 fileId 不在映射清单 → 新增；
  同一 fileId 但 `size` 段变了 → 内容变化。只比 `size` 段（`_fp_size`），
  不看 `utime` —— 否则网盘侧元数据抖动会造成假追更（v2.1.31 红线）；
- 口径边界：**只算「已经镜像过的作品」**。从没建过映射的新作品不算增量，走存量轮转；
  `superseded` / `archived` 的行不计入「已知」，所以「已手动清理」之后源文件回归
  会自然变成新增；映射清单里有这部作品但一行已知文件都没有时，也按「全算新增」处理，
  否则复活只能干等轮转；
- 执行队列改成三段拼装、统一去重：`incr_works`（增量优先）→ `priority_works`
  （缺集补丁 / 待重试，不占部数预算）→ `batch`（存量与新作品，受 `max_works` 轮转限制）。
  同一部作品绝不允许在一轮里被处理两次；
- 增量批次本身也受单轮上限约束（最多先做 `max_works` 部），且**不占存量轮转的部数预算**，
  库在活跃更新时存量仍然每轮推进；
- `stock_left` 扣掉「增量批次里已被本轮处理、但不在存量批次里」的部分，
  「余 N 部下轮继续」不再虚高；
- `last_message` 追加：`增量优先 N 部（新增 X 项 · 变化 Y 项）`。

### 三、验证

- 新增 `tests/test_v2141_walk_full_and_increment_first.py` 18 项：全量遍历、
  截断记账、每目录只列一次、瞬时失败重试、重试耗尽上抛、默认不限、
  运行时配置读取、截断时停掉「已无作品」判定、三段队列顺序、增量批次上限、
  `last_message` 告警、截断时不清映射，以及 `detect_increments` 的
  新增集 / 内容变化 / 仅 utime 抖动不算 / 跳过从没镜像过的作品 /
  已归档行按新增处理 / 忽略非视频文件。
- 反证：把 `max_dirs` 默认值改回 400 → 全量遍历与默认值两条用例变红；
  把全量遍历里的 `_list_dir_retry` 换回裸 `_list_dir` → 瞬时失败重试用例变红；
  把 `detect_increments` 的 `_fp_size` 换成整串指纹比对 → 仅 utime 抖动等 3 条用例变红。
- 全量 **1998 passed**。

---

## v2.1.40 (2026-11-25)

> 两件真机反馈：**① 整部作品从 A 库消失后，系统只对「最老入库的 50 部」有保护**，
> 线上 260 部里 210 部裸奔；**② 「已手动清理」的记录只增不减**，没有任何入口能删。
>
> 回滚 `IMAGE_TAG=v2.1.39`。

### 一、A 库整部作品消失：C 类预扫描现在覆盖全库

**现象**：「缅北电诈覆灭纪实」的源文件被删掉后，那 2 条文件记录挂在「待复制」整整一周，
每轮同步都跑、但从来没被收敛，页面也从来没告诉用户「这部作品的源文件已经没了」。

**根因**（实测，不是推测）：`reconcile_mappings_prepass` 取作品写的是

```python
order_by(MirrorMedia.id).all()[:max_media]
```

`mirror_prepass_max_media` 默认 50。这个配置本意是**抑制 B 库反查的接口风暴**
（`runtime_config.py` 原文：「性能护栏，防接口风暴」），但它和 C 类判定套在同一个切片上，
于是 C 类（A 库已无该作品）也只剩前 50 部、而且**永不轮转**。线上 260 部 → 覆盖率 19%，
被保护的那 50 部恰好是最不可能被删的老片。

实测证据（2026-11-25）：
- 该作品 `mirror_media.id = 220`，按 id 排是第 220 位，远在 `LIMIT 50` 之外；
- A 库目录 `1955014968956665857` **仍在但已空**（列表接口成功、0 项）→ 已不被
  `_discover_works` 识别为作品 → 正是 C 类该处理的情形，但永远扫不到。

**修法**：
- C 类判定遍历**全库**作品 —— 它的判定只用 A 树事实集（`a_file_ids` / `a_work_keys`，
  纯内存 set），**一次接口都不打**，本来就不该被接口护栏限制；
- `max_media` 只继续限制 B/A 类（那才需要逐部反查 B 库），语义不变；
- **幂等**：已经处理干净的作品（行都在终态且 B 库句柄已清）不再重复计数、不再重复写库。
  否则覆盖全库后「A库已无作品 N 部」会每轮虚报，且每部作品一次 commit；
- **单轮清理额度**：一次最多对 `max_media` 部「已无作品」动 B 库文件，超出的整部留到下一轮。
  关键是**暂缓时不清 B 库句柄** —— 先清再删的话 `target_file_id` 没了，B 库文件永久残留；
- **异常护栏**：一轮命中超过 `max(10, 全库 20%)` 时判定为「A 库枚举出错」而非「用户真删了
  这么多片」，本轮**一律不动数据**，只在同步结果里告警。full 镜像下 C 类会真删 B 库文件，
  这个护栏是必要的。
- 计数口径拆开：`c_candidates`=本轮识别到几部（无状态、每轮都算），
  `c_deleted_a`=本轮实际处置几部（幂等）。

### 二、「已手动清理」的记录可以彻底删除了

**现象**：v2.1.38 的「清理选中」是把记录**归档**（行保留、源文件回来自动复活），红线要求不能
物理删历史行。但归档之后就永远躺在「已手动清理」面板里，只增不减 —— 用户确认这些片再也不会
回来了，也没有任何入口能把这几条清掉。

**修法**：该面板加勾选列与「删除选中记录」按钮（`POST /api/mirror/cleanup`
`scope=purge_archive`）：
- **只允许删 `archived` 状态的行**；已同步 / 待复制 / 复制失败等其他状态一律跳过，
  绝不借这个入口误删正常映射或待处理项；
- 不删任何物理文件、不动 A 库与 B 库、不动资源 / 分享 / 队列 / 执行记录；
- 纯 DB 操作，**不申请镜像互斥锁**（与 v2.1.38 归档同口径，长任务在跑时也能点动）；
- 有审计记录（`mirror_files_purged`）；
- 行删掉后源文件若放回 A 库，下一轮同步按**新行**重建复制，不会撞唯一键。

### 验证

- 新增 `tests/test_v2140_prepass_all_media_and_purge.py`（15 项）：
  覆盖 `max_media` 之外的整部消失必须被收敛、B/A 类仍受限额、幂等、单轮额度与暂缓不清句柄、
  两个异常护栏、小批量命中照常处理、purge 只删 archived / 不跨规则 / dry_run。
- 反证：把 `for media in all_medias` 改回 `[:max_media]` → 3 红（覆盖、额度、B 类超额）；
  把 purge 的状态条件去掉 → 2 红（误删已同步与失败行）。
- 全量 1980 项通过（v2.1.39 的 1965 + 本版 15）。
- 口径调整（同版本内）：`test_v148` 半镜像用例、`test_v2138` 归档不被翻回用例，
  断言从 `c_deleted_a` 改为 `c_candidates`（见上文计数口径拆分），行为本身未变。

---

## v2.1.39 (2026-11-25)

> 修 v2.1.38 排查时发现的真 bug：**一轮任务已经结束，页面的「处理流程」却永远停在「进行中」**。
>
> 回滚 `IMAGE_TAG=v2.1.38`。

### 一、现象

定时镜像跑完（规则状态是成功、批次已空闲），但流水线快照还是「复制中、复制 0 项」。
页面上看起来还有任务在跑，实际早就结束了；而且和规则状态自相矛盾 —— 一边显示成功，
一边显示进行中，用户无法判断到底该不该等。

### 二、根因

定时路径的中间帧（「复制中 / 进行中」）是**先落库**的，但**终态帧只在两条正常分支里写**：

- 正常路径：写完「入库识别中」再写「完成」，没问题；
- **任何一步抛异常**：异常分支只写了「失败原因」，**没有把「进行中」归位** → 快照永久停在
  「复制中」，直到下一轮成功才被覆盖；
- **规则被停用 / A、B 库目录 ID 被清空**：这一轮什么都不做，同样没人归位。

对照：手动「立即同步」的两个异常分支一直有这一帧，定时路径漏了，属疏漏。

### 三、修法

- 异常分支补写终态帧（阶段=失败、进行中=否），与手动路径口径一致；
- 规则停用 / 未配目录时，若旧快照确实是「进行中」→ 补一帧「已跳过」归位；
- **只在旧快照确实还在进行中时才归位**：否则会把上一轮成功快照的计数一起清零，
  看板倒退回 0，比显示「进行中」更误导（已写反向断言锁住）。

部署后点一次「立即同步」（或等下一轮定时）即可让线上那条残留快照归位。

### 四、验证

- 反证三处：异常帧不归位 → **2 红**；停用/未配目录不归位 → **2 红**；
  归位时不判断旧快照 → **1 红**（成功快照被清零）；恢复后 **6 项全绿**
  （`tests/test_v2139_pipeline_snapshot_finish.py`）；
- 全量 **1965 passed**（v2.1.38 基线 1959 + 6 项新增）；前端 `npm run build` 通过。

---

## v2.1.38 (2026-11-25)

> 承接 v2.1.37：**给「已知源文件被删」的待处理记录一个手动清理入口**。
> 系统兜底负责自动收敛，用户确认过的重复项由用户一键收掉。
>
> 回滚 `IMAGE_TAG=v2.1.37`。

### 一、需求

真机反馈原话：「除开系统兜底外能否增加手动清理按钮，用户知道文件被删除了，手动清除报错的任务」。

上一版已把「补复制等不到源文件」的行自动收敛成「复制失败 + 明确原因」，但用户**明明知道**
片在 A 库被删了 —— 补复制客观上不可能成功，这条记录只会一直待在「问题诊断 → N 项待处理」里，
每轮同步重算一次、每轮报警一次。此前唯一的清理入口是「清理无效影视映射」：整部作品 + 联网
核对 B 库，颗粒度太粗，也容易被接口抖动卡住。

### 二、做法：归档，不删除

「待重试文件」面板新增 **「清理选中 (N)」** 按钮，走统一清理端点 `scope=archive`：

- 只处理**待处理**的四个状态（待复制 / 复制中 / 复制失败 / 状态待确认），**已同步的记录一律不动**
  —— 绝不允许这个按钮把正常映射清掉；
- 归档 = 状态标记为「已手动清理」，**记录本身保留在库里**，并**保留原来的失败原因**再追加
  「已确认 A 库源文件被删除，用户手动清理归档」；
- **不删行、不删 B 库文件、不动 A 库、不动资源 / 分享 / 队列**；
- **不联网**：纯本地记录操作，点一下立即生效，不受光鸭接口抖动影响，也不占用同步互斥锁。

### 三、口径

- **不再计入「待处理」**：归档后不在待处理集合里，问题诊断的数字如实下降，也不再每轮同步
  被优先排进队列重算 —— 这是本版顺带解决的 v2.1.37 遗留（失败态仍属待重试，每轮重复处理）。
- **不会从库里消失**：新增「已手动清理（源文件已删除）」面板，逐条可查（含原原因），
  与「每个数字都必须有一份同谓词明细」的口径一致。
- **可恢复**：把源文件放回 A 库原目录，下一轮「立即同步」会自动认出它，按**同一行**复活重新
  复制（不新建行，避免撞 `(作品, 源文件, 指纹)` 唯一键），成功后变「已同步」。
- **保护**：A 库整部作品消失时，预扫描不得把已归档的行翻回失败 —— 否则用户清完下一轮又冒出来。

### 四、验证

- 反证先行：撤 C 类归档跳过 → **1 红**；撤归档复活 → **1 红**（真机表现是唯一键冲突 500）；
  把归档算回诊断数字 → **1 红**；归档不区分状态 → **1 红**；恢复后 **9 项全绿**；
- 全量 **1959 passed**（v2.1.37 基线 1950 + 9 项新增）；前端 `npm run build` 通过。

### 五、顺带：被镜像锁挡住时也有了出路

真机反馈：定时镜像持锁 457 秒时点「批量重试选中」被 409 挡住（提示「另有 1 个定时任务排队」）。
「清理选中」**刻意不申请镜像互斥锁** —— 它只改本地记录、不碰 A/B 库、不写外部接口，
没有任何理由等这一轮跑完；被锁挡住的报错文案也补了这条指引。

---

## v2.1.37 (2026-11-25)

> 承接 v2.1.36 的同一处真机反馈，收两件事：**勾上就被取消** 与
> **A 库源文件被删后补复制无限空转**。
>
> 回滚 `IMAGE_TAG=v2.1.36`。

### 一、勾上之后又被自动取消，「批量重试选中」永远是 (0)

现象：待重试文件这一版能看到了，但勾选之后按钮又回到「(0)」，等于没有重试入口。

根因：镜像页每 2 秒拉一次 `/api/mirror/status` 并**整体替换** `mirrorStatus`。
表格数据换引用时，表格组件会把选中清空并派发一次「空选中」事件，前端把这个空数组
直接写回状态 —— 用户看到的就是「勾了又被取消」。

修法：三张需要勾选的表（待创建目录 / 已清理待重建 / 待重试文件）都改为**按行记住选中**
（`reserve-selection` + 行键），轮询刷新不再影响已勾选项，「批量重试选中 (N)」稳定可见可用。

### 二、A 库源文件被删 → 补复制在物理上不可能成功，却一直挂在「待复制」

用户线下核实：这两集的 **A 库源文件已经删除**。定性因此改变 —— 不是「重试机制有 bug」，
而是补复制客观上做不到，系统却把映射行留在待复制里空转。

两条自动路径都没有识别「源文件不存在」：

- **作品目录还在、个别集被删**：每轮核对 B 库发现文件不见了 → 把行打回待复制，
  然后要等 A 库**再次枚举到同一个 (fileId, 指纹)** 才重新入队。源文件被删就永远枚举不到，
  循环结束无人处理 → 一直待复制；
- **整部作品从 A 库消失**（预扫描「A 类：A 库已无该作品」）：清映射时统一重置成待复制，
  同样永远挂着。

而手动「定向重试」早就有这个兜底：找不到源文件直接标失败 + 写清原因。
**两条路径行为不一致，就是问题根子。**

修法：把手动那条兜底补到自动路径：

- 主循环里，本轮 A 库枚举**完整**时，仍未被认领的补复制行 → 失败 + 如实原因，
  并区分「源文件已删」与「源文件内容已变」；`last_message` 回显「A库源文件已删 N 项」；
- 预扫描 C 类 → 直接失败 +「A 库已无该作品（源文件已被删除）…」，
  `last_message` 回显「A库已无作品 N 部」；
- **保护不变**：A 库分页取不全时整轮直接中止，绝不把「没扫到」判成「已删除」；
- **恢复路径不变**：源文件放回 A 库后，下一轮同步会重新建行并复制（不拉黑、不写死）。

### 三、这两条会不会从「待处理」里消失（口径说明）

**不会自动消失**，这是刻意的：失败态本身也是「需要你处理」的一项，与 v2.1.36 定的
「一个数字对应一份明细」保持一致。现在它们显示为「复制失败 · A 库未找到源文件
（可能已被移动或删除）」，点「批量重试选中」会立刻给出同样的明确原因；
把源文件放回 A 库再同步一次即可自动恢复。

若希望「失败单独算一类、不计入待处理」，把折叠头拆成「N 项待处理 · M 项失败」即可，
这条口径待确认后再改。

### 四、验证

- 反证先行：撤掉两处后端兜底 → **3 项红**；去掉勾选保留 → **1 项红**；恢复后 **5 项全绿**；
- 全量 **1950 passed**（v2.1.36 基线 1945 + 5 项新增）；
- 前端 `npm run build` 通过。

---

## v2.1.36 (2026-11-25)

> 一条真机反馈的收口：**「问题诊断」说有 2 项待处理，点开却只有已完成的复制任务**。
> 现在每个数字都能点开看到对应明细，待重试文件也有了重处理入口。
>
> 回滚 `IMAGE_TAG=v2.1.35`。

### 一、现象与真因

现象：镜像同步页「问题诊断」标题挂着「2 项待处理」，展开后只有一张全是
「已完成」的复制任务表，既看不到是哪两项，也没有重处理按钮。

线上只读复算（DB 时间 UTC，北京 = UTC+8）：`diagCount` 逐项相加 = 2，
**全部来自「可重试文件」这一项**，其余各项为 0。这 2 条是 `mirror_files` 里
`status='pending'` 的两集，原因写着「B 库未找到已同步文件，自动重新复制」。

真因是**计数口径与展示口径不同源**，三处叠加：

- 「可重试文件」的计数用的是 `pending / copying / failed / unknown` 四态的**并集**，
  而面板里的清单只查 `failed` —— 待复制的文件被算进数字、却没有任何明细可点开；
- 前端 `diagCount` 又把 `failed / copying / unknown` 三个子计数**逐项加了一遍**，
  而它们本来就包含在上面那个并集里，同一个文件被算两次以上；
- 另有多处用「清单长度」当计数，而清单都有条数上限 —— 条数一多，数字又会小于真实值。

### 二、修法：一个数字对应一份明细

- 后端新增 `retryable_files`：与计数**同一集合、同一条谓词**（`RETRYABLE_FILE_STATUS`）
  的明细，带中文状态（待复制 / 复制中 / 复制失败 / 状态待确认）、作品、文件名、
  任务 ID 与原因，上限 100 条；
- 面板「文件复制失败 / 待重试」改成「待重试文件」，数据源换成上面这份明细、加状态列，
  标题数字改用全表计数；超过 100 条时明确标注「仅显示最近 100 条」；
- 前端 `diagCount` 只累加**后端全表计数**，并去掉 `failed / copying / unknown`
  三个重复项；任务侧同理；
- 任务侧新增 `task_issues`（失败 / 状态待确认 / 跳过本序列 / 已取消，上限 50 条）
  与「需处理任务」面板 —— 此前这四类只体现在数字里，「复制任务」表只显示最近 30 条
  全状态混排，终态任务被挤出去后同样只剩一个数字。

重处理入口复用既有的「批量重试选中」：勾选后只扫这些文件所属作品的 A 库目录、
不扫整个源头库，B 库已存在的直接回填不重复复制，成功后自动走入库→识别→推送入队。

### 三、那 2 项为什么会出现在这里

不是报错，是**设计中的自愈**，面板与文案里都写清了：每轮同步会只读核对 B 库，
某条记录标着已同步、但 B 库里找不到对应文件时，系统会把这条打回「待复制」并
自动重新入复制队列（`mirror.py` 里 `synced → pending` 那一段），原因列留
「B 库未找到已同步文件，自动重新复制」。正常情况下下一轮会自己补上。

**若它反复出现**，说明 B 库那边确实没落地（文件被删 / B 库换了目录 / 复制没完成），
这才是需要人工介入的信号 —— 点「批量重试选中」定向重发即可。

### 四、验证

- 反证先行：撤掉新增明细与去重口径后 **4 项红**（两个明细清单 + 重复计数契约 +
  任务明细），恢复后 **7 项全绿**；
- 全量 **1945 passed**（v2.1.35 基线 1938 + 7 项新增）；
- 前端 `npm run build` 通过，产物含「待重试文件」「需处理任务」「仅显示最近」。

---

## v2.1.35 (2026-11-25)

> 两条真机反馈的收口，外加一处口径补全：**推送类型三张表只剩一个词**，
> **「全天排期很空」的根因（死快照吃名额）修掉**，**日/周/月推送上限在预测侧也如实生效**。
>
> 回滚 `IMAGE_TAG=v2.1.34`。

### 一、推送类型统一叫「首次」（真机反馈）

现象：推送历史写「首次」，推送队列写「首次推送」，两处不一致。

实际不止两处——`scKindLabel` 给 `first` 留了长短两套（`short` 形态给「首次」、
默认形态给「首次发布」），于是「推送任务」页与任务详情写的是「首次发布」，
「推送队列」里待排期那一行还单独写死了「首次发布」。

改法：`first` 合并成**唯一一种写法「首次」**，`short` 形参保留只为不动既有调用点，
**不再影响文案**；待排期行的专用分支也改成「首次」。三张表（推送历史 / 推送队列 /
推送失败）从此同一个词。

### 二、「全天排期很空」的根因：候选名额被死快照吃掉（真机反馈）

现象：今日推送排期和推送队列都排到晚上，而中午一大片空白。

根因不在调度节奏，在**候选集**：

- `SCLibraryVersion` / `SCWorkCategory` **不会随资源库清理而删除**。作品被移出
  资源库后这两张表的记录还在，成了「死快照」；
- 候选查询原先只按 `id` 升序、**无过滤**地取 `work_limit` 条，死快照照样占名额；
- 循环里的 `work_key not in live_keys` 判断在**这道 SQL 之后**才执行。于是前 50 条
  恰好都是死快照时，本轮一个任务都建不出来；预测侧每小时 +50 往后爬，上千条死快照
  要十几小时才爬得过去——用户看到的就是「排期很空」。

改法：把在库过滤提到 **SQL 层**（`plan_engine` 的 `base_q` 与 `forecast_schedule` 的
`_candidates` 各加一处 `.where(SCLibraryVersion.work_key.in_(live_keys))`），
`work_limit` 的名额才真正落在在库作品上。`live_keys` 仍是 `_live_work_keys` 实时扫
`Resource` 派生的唯一事实依据，**不新增任何记录状态字段**。

循环内的二次校验**原样保留**（并发兜底）；`live_keys` 为空时 `in_([])` 生成恒假条件
返回空，这是正确行为，不做特判。游标回退（`rewind_cursor_for_work`）一行没动。

### 三、上限一律来自发布规则 —— 把日/周/月额度门禁接到预测侧（用户口径）

口径：「时、日、周、月和分类的推送上限是由发布规则定，不是写死的值」。

核对结果：所有上限都从发布规则读，代码里没有写死任何一个数字——
`hour_max` / `category_hour_max` / `category_day_max` / `day_max` / `week_max` /
`month_max` 全部来自 `version.config_json` 的 `cycle_plan`，`category_limit` /
`work_limit` 来自同一份 `config_json`，每小时匀速额度来自运行时配置。

但发现一处真实的**同口径缺口**：`plan_engine` 每轮开头用 `_cycle_quota_gate` 拦
日/周/月额度与休止窗口，`forecast_schedule` **没接这道门禁**。实测 `day_max=1`
且今天已建 1 条任务时，实跑返回 0 部，而排期表照旧预测出 2 部——同一屏又自相矛盾。

改法：预测侧复用**同一个** `_cycle_quota_gate`。额度满/休止命中时不再往下预测，
已建任务照常显示，卡在哪用中文说清（「今日推送部数已达发布规则上限」等），
不把 `day_quota` 这类后端名词漏到页面上。

### 四、附带评估：`rewind_cursor_for_work` 不需要改

原担心：「回退目标已不在 `live_keys`，退回去又卡死」。

结论：**加完 SQL 层在库过滤后这个隐患自动消失**——候选 SQL 直接跳过整片死区，
回退到哪儿都只命中在库作品；已建的不会重复建（`_SlotIndex` 仍按名额判占）。

不改成「回退目标跳过死快照」的理由：那需要在回退时算一遍 `live_keys`（全表扫
`Resource`），而它在批量清理里被循环调用，会把一次轻量 UPDATE 变成 N 次全表扫，
**性能倒退且换不来正确性**。已用回归测试把「回退到死区后任务集合一模一样」锁住。

### 五、验证

- 反证先行：两处候选过滤、预测侧额度门禁都先写测试，**未改代码时必须红**
  （实测去掉过滤后 3 项红、短路门禁后 3 项红），改完全绿；
- 全量 **1938 passed**（v2.1.34 基线 1922 + 16 项新增）；
- 前端 `npm run build` 通过，产物里「首次发布」0 处、「首次」5 处。

---

## v2.1.34 (2026-11-25)

> 一条真机反馈的收口：**「今日推送排期」与「推送队列」不再是两套数据**。
> 排期表里现在能直接看到当天已经排着的任务（绿色「已建」），时刻与队列逐字一致。
>
> 回滚 `IMAGE_TAG=v2.1.33`。

### 一、修复：今日推送排期与推送队列影视不一致（真机反馈）

现象：排期表 `02:00` 那一行是「蜘蛛侠：崭新之日（02:00）/ 2001 太空漫游（02:40）/
阿凡达火与烬（03:20）」，而下面的推送队列显示的是 `00:09 百变星君`、`00:18 望夫成龙`——
同一屏里两份完全不同的清单，且 `00:00` 那一行是空的。

根因不是数据坏了，是**两张表在回答不同的问题**：

- 「今日推送排期」只做**预测**：从分类游标往后模拟「还能排什么」。当天这批任务一旦
  建成、游标前移，它们就再也不会出现在预测里；
- 「推送队列」给的是**真实在途任务**。

所以 `00:00` 行看着空，恰恰是因为那一小时的额度已经被百变星君 / 望夫成龙占掉了、
预测里没东西可排——逻辑自洽，但读起来就是「排期丢了」。v2.1.33 只补了一句空态提示，
没动口径，问题原样还在。

### 二、同源的具体做法

新增一道「在途任务回填」，把当天队列里那批任务按小时灌进排期表：

- **时刻用同一个函数算**：`_mark_expect_release` 既给队列算预计放行时刻，也给排期表算，
  两边逐字一致（有实际发送时间就用它，没有才用预计放行，再没有才退回原口径）；
- **同一部作品只算一部**：群 + 频道是两条任务，排期表按「部」说话，条数另记；
- **不占预测额度**：额度已经在「本小时已提交部数」里扣过，重复扣会把本小时的预测挤成 0，
  又变回「有队列、排期表空」；
- **已建作品不再参与预测**：否则同一部剧占两行、顶部「N 部作品」也双计；
- **起始小时往前退**到当天最早一条在途任务所在的钟点，过去的小时**有任务才占一行**——
  没有就整行不出现，避免凌晨打开多出一整屏空行。

顶部统计同步修正：「N 部作品」「M 条推送」都把已建任务算进去，不再比表里少。

### 三、两个刻意的取舍

**分类列不造新词。** 已建批次在分类列显示的是作品**自己的 TMDB 题材**，靠「已建」前缀
和绿色区分，而不是新造一个「已排期任务」的分类——分类列只放题材，这是 v2.1.25 定过的口径，
不能因为要区分来源就把状态词塞进去。

**预测能力不退。** 未来时段仍然显示「还会排什么」，只是当前及过去时段补上了真实任务。
排期表回答的问题从此是「今天几点推哪部」，而不是「未来可能推什么」。

### 四、顺手清掉两条只在深夜现形的测试

两条都与本版功能无关，但都是**用真实「现在」造相对时间**的老坑，只在深夜跑全量时红：

- 推送历史「当天行数上限」那条：基准时刻取当前时间再往前减 10/20/30 分钟，
  在 `00:00–00:30` 会退到昨天，被「只给当天」正当地滤掉；
- 推送趋势「日视图补零桶」那条：日视图的桶是「今天 00:00 到当前小时」，
  在 `00:xx` 时只有 1 个桶，`多于 1 个` 必然不成立。

两条都已改成冻结的固定时刻（当天正午）。同类问题在 v2.1.32、v2.1.33 各出现过一次，
都挑发版当晚撞上。

### 五、测试

- 新增 14 项，覆盖：只取在途任务、只给当天、多渠道合并成一部、
  **与队列时刻逐字同源**（对同一行单独跑队列那个函数做比对）、
  排期表含已建项且分类是真题材、已建作品不被预测重复排（反证）、
  过去小时有则出无则不占行、均分回填不碰已建时间且不计部数、前端「已建」标记。
- 全量 **1922 项通过**（v2.1.33 的 1908 + 新增 14）。

## v2.1.33 (2026-11-24)

> 全是真机反馈的收口：**同一部剧推群和频道不再差半小时**、**推送队列显示的是
> 真的要发出去的时刻**（不是建任务那一刻）、**后台手动搜索不再被批量识别挤掉**、
> 排期表为空时会说清「任务已建成，看推送队列」。另外补上 Reply 键盘的自动刷新。
>
> 回滚 `IMAGE_TAG=v2.1.32`。

### 一、修复：同一部作品推「频道 + 群」时间差很大（真机 #4）

现象：同一部影视推送到群和频道，两条消息时间差较大，没有同步。

根因在**额度按「条」算**，而一部剧推两个目标是两条任务：

- 「上新即时推送每小时上限」（默认 3）原来数的是任务条数：第 1 条占掉一个名额，
  第 2 条立刻被判超额并 `break` 掉整轮，要等下一个匀速放行点（第 20 分钟）才出去；
- 「时段匀速」的 `_period_released` 数的是**部数**（口径本来是对的），但判断落在
  每一条任务上——同一部剧的第 2 条渠道看着「部数已满」就被判超额，同样 `break`。

两处都改成**按部计量 + 同作品豁免**：

- 小时额度改数 `distinct work_key`，同一部剧的第二条渠道不占额外名额；
- 时段匀速改成「已放行作品集合」，三步判断：本作品已放行 → 直接放行不占名额；
  本作品已被挡 → 同作品其余渠道一起跳过；否则按部数判额度，满了只把**该作品**
  记进 blocked，不再 `break` 整轮；
- 被挡时的 `break` 一律改 `continue`，否则后面同作品的那条被一并停掉。

### 二、修复：推送队列的时间不精准（真机 #3）

现象：22 点推送的任务，队列显示 22:00，实际 22:30 才发。

根因是**时间列取错字段**：`scheduled_at` 写的是建任务那一刻（`utcnow()`），
不是「计划什么时候推」。现在队列时间列分三种取值：

- 已发出去 → 实际发送时间；
- 还没发 → 后端按匀速节奏反推的**预计放行时刻**
  （时段起点 + (本时段已放行部数 + 该作品在待发队列里的序号) × 间隔）；
- 本时段没算出节奏 → 退回原口径，不瞎编。

### 三、修复：后台手动搜索被批量识别挤掉（真机 #2）

现象：批量识别在跑的时候，管理员在后台点一次手动搜索就报「TMDB 调用过于频繁」，
而 TMDB 那边什么都没发生。

根因是手动搜索走的是**资源库识别那一档**（0.2 秒 / 60 次 60 秒），和批量识别
共用同一份配额。现在新增独立的**手动搜索档**（默认 1 秒 / 30 次）：

- 后台的「手动搜索」「重新识别」「应用匹配」「多语搜索」全部切到这一档；
- 不与批量识别互相挤占，管理器里三档各有自己的输入框与「当前生效」提示；
- 限流报错文案改成中文场景名（「TMDB 手动搜索调用过于频繁」），
  不再把内部场景键拼给用户看。

> 不照搬 Bot 档的 3 秒 / 20 次：那个数字是防脚本刷的，用在后台自己人手上
> 就变成「每搜一次干等 3 秒」。

### 四、改进：排期表为空时给出解释（真机 #1）

现象：22 点时段明明有排期队列，「今日推送排期」里却是空的。

真因不是调度坏了——排期表只预测「还没建任务、还排得进来的作品」，22:00 这一批
一旦建成任务、游标前移，本时段在预测里就自然为空；任务本身在下面的推送队列里。
调度逻辑不动，只补空态文案：有在途任务时显示
「本时段没有待建排期了：任务已建成（在途 N 条），见下方「推送队列」」。

### 五、修复：Reply 键盘加了按钮但老用户看不到

现象：v2.1.32 加了第 5 个按钮「建议/反馈」，真机上 Reply 键盘里没有它。

根因是 Telegram 的 Reply 键盘是**客户端本地状态**：每个 chat 只记住最后一次
收到的键盘，Bot 这边改了内容，已存在的会话不会自动更新。原来只有 `/start` 和
`/help` 会重新下发，于是「加一个按钮」对老用户等于没发生。

- 任意一条**私聊**普通回复都会把最新主菜单刷回去，用户不必知道要重发 `/start`；
- 顺带补上两个同源缺口：`/帮助`（中文）原来拿不到键盘；`/start xxx` 因精确比较漏掉；
- 群聊/频道**不带** Reply 键盘（会把群的输入区顶开，且 selective 只对 @Bot 的人生效）。

### 六、测试

新增 `tests/test_v2133_pacing_sync_and_manual_rate.py`（26 项）：

- 同作品两条渠道同轮出去（端到端跑一轮 dispatch，反证「部数满就 break」的旧写法）；
- 小时额度按部计、被挡时用 `continue` 不用 `break`；
- 预计放行时刻的算术（+30 分 / +60 分）、已放行作品不排后面、无节奏时不瞎编；
- 手动档与批量档**双向**互不挤占（两个方向都做反证）；
- 限流文案不含内部场景键；手动端点全部显式传档；
- Reply 键盘 3+2 布局、`/帮助` 带键盘、私聊普通回复刷新键盘、群聊不带键盘、
  按钮文字能被指令匹配器认出来；
- 排期空态文案指向推送队列且不露后端名词。

全量 **1908 passed**（v2.1.32 的 1882 + 26）。

---

## v2.1.32 (2026-11-24)

> 三件事：Bot 多一个**「建议/反馈」**指令、点它要先答一道**算术验证码**、
> 后台「分发与互动中心」b 板块多一张**用户留言板**（管理员的回复会私聊发回给本人）。
>
> 回滚 `IMAGE_TAG=v2.1.31`。

### 一、Bot：第 5 个内置指令「建议/反馈」

- `BUILTIN_COMMANDS` 从 4 项扩到 5 项，指令名是 `建议`，别名收 `反馈` / `建议/反馈` / `feedback`
  —— 用户点的是按钮文字「建议/反馈」，用键盘打的可能是 `/反馈`，三种写法都要命中。
- **Reply 键盘按 3 + 2 两行排**：`求片 投稿 搜索` / `打赏 建议/反馈`。
  Telegram 的 Reply 键盘是按行渲染的，5 个按钮排成 4+1 会剩下一个按钮被拉满整行宽，
  看着像两个不同来源的键盘；3+2 两行长度接近，视觉上才是「一套菜单」。
- inline 主菜单同步多一个「💬 建议反馈」（与「💝 打赏支持」同一行），点它直接出验证码。
- 帮助文本 `/help`、未识别内容的纠正提示、后台「内置指令速查」卡片（`固定四项` → `固定五项`）
  三处文案同步改——只改一处用户就找不到入口。

### 二、防刷：文本算术验证码

- 用户点「建议/反馈」后，Bot 先出一道 `a + b` 或 `a - b` 的题（操作数 2–19，减法保证不出负数），
  用户把答案当数字发回来，答对才允许输入正文。
- **为什么是文本题、不是图片验证码**：后端 `requirements.txt` 只有 9 个包、没有 Pillow，
  为一张验证码引入图像依赖不划算（CI 也约定只跑纯标准库脚本）。文本题对真人两秒，
  对付批量脚本够用——它要挡的是「无脑刷」，不是图形学级别的对抗。
- **为什么验证码一律不落库**：它是「这一次对话」的临时凭据，服务重启就该失效，
  用户重发一次指令就能重新拿题，没有任何恢复价值；落库反而要多建一张表加一个清理 job。
  验证码只存在进程内存里（`_captcha_sessions`），答案绝不出现在题面文本或日志里。
- 四档行为都是刻意的：
  - 答错 → **换一道新题**（同一题反复问等于给脚本送暴力穷举的机会），剩 2 次；
  - 发来一句话而不是数字 → **不扣次数**、原题重问（打错一个符号就被扣次数太粗暴）；
  - 连错 3 次 → 直接退出、清空会话，要重来就重新点按钮；
  - 发「结束」→ 会话与验证码一起作废。
- 全角数字（中文输入法常见）也能答对，否则用户会以为验证码坏了。
- 顺手做对的一处：`/建议 内容` 这种**指令里已经写了正文**的，正文先当草稿存着，
  验证通过直接落库，不让用户把同一段话再打一遍。

### 三、后台：b 板块第三张卡「用户留言板」

- `.two-col` 改成 `.three-col`（这个类本来就有），「用户求片」「用户投稿」右边并列第三张卡。
  ≤1100px 的统一媒体查询早就把 `.three-col` 降成单列，手机端不会挤；
  1101–1400px 之间三列偏窄，靠 `.table-scroll` 横向滚动兜住。
- 列：留言内容（用户原文按原样换行、限高 64px）/ 用户 / 状态 / 提交时间 / 操作。
  已回复的留言在正文下面压一行浅色块显示回复内容，一眼分得清「用户说的」和「我们回的」。
- 状态只有**「待回复 / 已回复」两态**，页面绝不出现 `pending` / `replied` 原文
  （`feedbackStatusLabel` 负责映射，与投稿/求片同一套做法）。
- 动作只有**「回复」和「删除」**——留言不需要审核通过才成立，所以不做「拒绝」这个态。
- 回复走 `ElMessageBox.prompt` 收一段文本，落库成功后调 `bot_listener.notify_user()`
  私聊发回给留言人；回执里引用用户原话，用户能看出回的是哪一条。
- **回复链路严格「先 commit 再 await 外部网络」**：TG 发不出去（用户屏蔽了 Bot / Token 没配）
  只回 `notified=false`，前端给一条黄色提示让管理员稍后重试，**绝不回滚已经写好的回复**
  —— 与求片审核回信同一条纪律。
- 删除是管理侧清垃圾：行删掉，但 `audit_logs` 留 `feedback_deleted` 痕迹。
  与「投稿 / 求片」的删除同一语义（都是删管理侧的登记行），不是资源库那种「只归档不删」。

### 四、新表 `user_feedback`

```
id / tg_user_id / tg_username / content / status(pending|replied)
reply_text / replied_at / tg_chat_id / tg_message_id / created_at
```

- 表由 `create_all` 新建，老库升级不需要手工 ALTER。
- 不做去重合并：同一个人连发三条就是三条（管理员要看原话，合并会丢信息）。
- `tg_chat_id` / `tg_message_id` 记留言来自哪条消息，排障时用；`handle_text` 为此新增两个
  可选入参，其它指令不传也不受影响。

### 五、测试

- 新增 `tests/test_v2132_feedback_board.py`（23 项）：留言全链路、验证码四档行为各配反证
  （裸文字一个字都不落库 / 答错不落库 / 连错 3 次退出不落库 / 验证码不落库且库里没有验证码表）、
  草稿复用、同人两条不合并、回复落库 + 回执文案、**发不出去也绝不回滚回复**（反证）、
  空回复 400 / 不存在 404、删除留审计、状态筛选与计数、五按钮 3+2 排版、三处文案同步、
  页面不露枚举名、b 板块三列且窄屏降单列。
- 改了三处既有测试（都是产品口径变化，不是放宽断言）：
  `test_v097` 的 Reply 键盘由 4 个按钮改为 5 个；
  `test_v141` / `test_v143` / `test_v144` 三个版本锁改到 2.1.32。
- 修了一处**时间性 flaky**（与本版功能无关，但会挡发版）：`test_v2119` 的
  `test_forecast_times_are_paced_not_all_at_the_top` 把「现在」冻结在当前小时第 40 分钟，
  于是每天 22:00 之后跑全量时，2 小时时段（22:00–24:00）的三格正好是 `22:40 / 23:20 / 00:00`，
  而它用 `b - a` 直接算间隔，会把 `00:00` 算成 0 分钟得到 `-1400`，
  看着像「节奏坏了」，其实是断言自己没处理跨日。已改成「后一个点比前一个小就补 1440 分钟」。
  这类缺陷只在特定时段出现，最容易在发版当晚才撞上。
- `conftest.py` 的模块级内存态清理里登记了 `_captcha_sessions`：它比缓存更「粘」，
  上一个用例里已验证通过的 uid 会让下一个用例跳过验证码直接落库而假绿。

### 六、回归

- 全量 **1882 passed / 0 failed**（上版 1859 + 本版 23）。
- 功能零删减：9 个 tab、分享中心 4 个子页、b 板块原有两张表与所有按钮全部保留。

---

## v2.1.31 (2026-11-24)

> 两件事：**不再把没更新的作品推成「追更」**、**不再有任务永远停在「已提交」假装没推成功**。
> 两条根因都不在「推送失败」，都在记录口径上。
>
> 回滚 `IMAGE_TAG=v2.1.30`。

### 现场（地道战，只读核对过数据）

- 6 条推送任务，其中 2 条永远停在「已提交」，看起来像「点了没推出去」；
- 其余被标成「追更」，但作品的内容其实没变过。

### 根因一：一条队列行只能记住一条任务，前一条永远等不到回执

- `push_queue` 是按 `(resource_id, channel_id)` **唯一**的（`uq_resource_channel`），一行同时只能存一个 `q.event_id`。
- 同一部作品在同一渠道既有首推又有追更时，**后提交的那条把 `q.event_id` 顶掉**，前一条任务就永远收不到回写，一直挂在「已提交」。
- 真机数据：队列项 115 带 `event_id=804`、116 带 `event_id=656`，于是 655（首推）与 802（追更）双双卡死 —— 消息其实**两个都发出去了**（636 / 267），只是记录没回来。
- 修法两段：
  - **往后不再产生**：`mark_result` 成功时，把同「作品 × 渠道」还停在已提交的兄弟任务归档为「已跳过投递」（语义沿用 v2.1.6：本渠道已发出，不重复投递），并写一条 `superseded_by` 执行记录留痕。失败时**不动**兄弟任务 —— 队列行会原地重试，得留着等结果。
  - **存量一次收干净**：手动扫描新增一步「归档重复投递」，判据三条同时成立才命中 —— 还停在已提交 / 同渠道已有成功兄弟 / 那条兄弟是本任务入队**之后**才投出去的。宁可漏，不可错杀在途任务。归档只改状态、不删行，历史与执行记录全保留。

### 根因二：mirror 的文件指纹含 `utime`，时间一抖就重拷，B 库 fileId 跟着变 → 假追更

- 判定「作品有没有更新」这条链有三个入口，前两个早就按「内容身份 = 文件 + 大小」判了：scanner（v2.1.25）、作品快照（v2.1.6）。
- 但 `mirror` 的文件指纹一直是 `大小:修改时间`。`utime` 是网盘侧的元数据时间，任何一次重扫/触碰都可能让它单独跳一下 → 指纹命中不了 → 把文件当「A 库新内容」重新复制一份到 B 库 → B 库 fileId 变 → 作品快照指纹变 → **新版本 → 假追更**。这是绕开前两道防线的第三个独立入口。
- 修法：**指纹落库格式一个字符都没改**（还是 `大小:修改时间`）—— 库里 `mirror_files.fingerprint` 存的就是它，改格式会让全部存量行与新值对不上，被当成「A 库新文件」整库重拷一遍。剔除 `utime` 只发生在**比较时**：新增 `_fp_size()` 只取大小段，三个比较点（变化计数、已同步索引、待重试索引）统一改用它。
- **代价说清楚**：只比大小意味着「大小一样但内容被换掉」的替换检测不到。这是全站既定口径 —— scanner（v2.1.25）与作品快照（v2.1.6）本来就是 size-only，本版只是把 mirror 这个漏掉的入口对齐，不是新引入的取舍。

### 顺手**没**改的一处（记录在案，不是漏了）

- `push_queue.event_id` 这一列实际存的是 `sc_publish_tasks.id`（任务 id），列名叫 event 但语义是 task。改列名要动迁移与全部读写点，与本版两个缺陷无因果关系，暂不动；已在代码注释里写明，避免下一个人再被名字误导。

### 测试

- 新增 `tests/test_v2131_orphan_task_and_fake_update.py`（15 项）：
  - 成功收口兄弟任务 + 留 `superseded_by` 执行记录；**反证**：失败时兄弟任务必须原样留着等重试；**范围反证**：换渠道 / 换作品都不许被顺手收掉；**幂等反证**：重复回执不重复计数。
  - 孤儿三条判据各配一条反证（兄弟早于本任务投出、没有成功兄弟、状态不是已提交）；体检只报数不写库；执行时归档不删行。
  - 指纹口径：`_fp_size` 取大小段、兼容老格式；**反证**：`_fingerprint` 输出格式必须仍是 `大小:修改时间`（一改就整库重拷）；utime 单独变不算变化、大小变了才算；源码级断言三个比较点都走 `_fp_size`，且整指纹比较的老写法不许残留。
  - 前端把两个新数字摊给用户看，且用中文叫法、不夹带内部枚举名。
  - **老测试 `test_v080_mirror_and_interaction` 改了一处断言，理由写在这**：它的假 A 库只有一个 `fp` 变量、且被塞进 `utime`，用「utime 变了」冒充「内容变了」—— 换个说法，那条断言本身把假追更的 bug 固化住了。已拆成两个独立变量（`size` / `fp`），并补一条反证：只改 utime → 不得重拷；改 size → 必须重拷一次、旧行标 `superseded` 不删除。
  - **另修一处发版期踩到的 flaky（测试隔离缺陷，不是业务缺陷）**：`test_v098_tmdb_candidates` 里有三条用例经 `_handle_pick → _edit_or_send → _api` 真发 `editMessageText` 到 Telegram（token 是假值），本地网络正常时请求很快被驳回、照过；外网一抖就整条抛 `httpx.ConnectTimeout`。本版发版时真踩到一次，全量跑了两遍才定位。已加 `_offline()` 统一切断这三处的网络出口 —— 它们只验证「会话态是否清掉 / 业务是否落库」，不验证网络。
  - **由此暴露的产品侧隐患（本版不动，已记待办）**：`bot_listener._api()` 对 httpx 网络异常没有任何兜底，真机上 Telegram 一抖动，回调链就会把异常抛上去。`notify_user` 自己兜了，但 `_edit_or_send` 等调用点没兜。改 `_api` 会波及全部调用点的语义，需要单独一版评。
- 版本锁 3 处。

回归：全量 **1859 passed / 0 failed**。
功能零删减：10 个 tab、分享中心 4 个子页、所有按钮全部保留。

---

## v2.1.30 (2026-11-24)

> 一件事：**全局 UI 以分享中心为基准统一** —— 布局、按钮、展示方式全部收敛到同一套 token，功能一行不动。
>
> 回滚 `IMAGE_TAG=v2.1.29`。

### 为什么是「一套样式」而不是「重排 10 个页面的模板」

- 现象：分享中心是 v2.0 起新做的观感，其余 9 个页面还是旧的那套 —— 同一屏里能同时看到「30px 软紫底图标块 + 15px 标题」和「24px 深紫渐变方块 + 16px 标题」，按钮一页 12px 字一页 14px 字，筛选一页像胶囊一页像标签。
- 关键判断：`.panel` 42 处、`.panel-head` 38 处、`.field` 54 处、`.hint` 91 处 —— **这些原语是全站共用的**。改一次样式 10 个页面同时对齐；而重排 176KB 模板才是碰坏功能的主要风险来源。
- 所以本版的做法是：**在样式表末尾追加一个统一层**（旧原语与分享中心原语收敛到同一套 token），**模板一个标签没改、JS 一行没动**。

### 具体统一了什么

| 维度 | 统一前 | 现在 |
| --- | --- | --- |
| 页标题 | 旧页 23px + 左侧 5px 渐变竖条；分享中心 23px 无竖条 | 两边同为 21px/770，竖条撤掉 |
| 卡片头 | 旧页 16px/720 + 24px 深紫渐变方块；分享中心 15px/750 + 30px 软底块 | 两边同为 15px/750 + 30px 软紫底（中心一粒主色点） |
| 统计数字 | 概览 30px，分享中心 KPI 27px | 都是 27px |
| 筛选条 | 「标签墙」+ 选中实心主色 | 浅槽胶囊组 + 选中主色软底（与 `.sc-tab` 同款） |
| 文字按钮 | 任务中心自有一套 | 与 `.sc-link-btn` 合并成一套 |
| 按钮字号 | default 14px / small 12px 混用 | 12.5px / 12px 两档 |
| 表格 | 表头底色写死、hover 无色 | 表头走 `--yg-bg`、hover 走 `--yg-tone-blue-bg`，深色主题自动跟随 |
| 弹窗/抽屉 | 圆角与标题字号各页不同 | 圆角 16px、标题 15px/750 |

- 卡片头图标块：伪元素放不了字符图标（分享中心是用 `.sc-ico` 塞字符），所以旧页那枚**深紫渐变方块 + 白点**改成「主色软底 + 中心主色实心点」，与 `.sc-ico` 同一家族观感，不显得是空块。

### 一个必须注意的坑

- 统一层写在所有媒体查询**之后**，同特异度会覆盖 ≤680 的旧窄屏值。所以统一层内部**自己重申了一遍窄屏值**（`.panel{padding:15px}`、页标题 19px、筛选条 6px 等）。不重述就等于把上一版刚做好的手机端适配改回 PC 值 —— 已加断言锁死。

### 测试

- 新增 `tests/test_v2130_global_ui_unify.py`（13 项）：统一层存在且在最后 → 页标题/卡片头/统计数字与分享中心**数值完全相等**（不是「差不多」，分享中心改了这边没跟上就会红）→ 筛选条胶囊化、文字按钮合并 → 空态明确不改（反向断言，见下）→ 表格 token、控件圆角 → 窄屏重申 → 反证：10 个页面都在、旧原语仍在用（模板没被重排）、分享中心自己的原语没被改坏。
- **一处「不该统一」的地方（被旧守卫抓了个现行）**：第一版把 `.empty` 也加进统一层改成 12.5px，全量立刻被 `test_v216_global_ui_refactor.py::test_empty_states_unified` 判红 —— v2.1.6 设过一条「`.empty` 只许定义一次」的守卫，专防「后定义胜出」的隐性覆盖。查下来 `.empty` 本来就是全站唯一一份（分享中心三表用的也是它），最统一的状态就是**不动它**；再补一条等于拿统一层去改基准。已撤回，并把「不许重复定义 `.empty`」写成反向断言留在新用例里。
- 版本锁 3 处。

回归：全量 **1844 passed / 0 failed**。
功能零删减：10 个 tab、分享中心 4 个子页、所有按钮全部保留。

---

## v2.1.29 (2026-11-24)

> 两件事：**刷新页面不再闪一下登录页**、**全局手机按 iPhone 15 Pro（393×852）+ Edge 手机版重做适配**。
>
> 回滚 `IMAGE_TAG=v2.1.28`。

### ① 刷新瞬间先闪登录页

- 现场：按 F5 或从后台切回来，先看到登录页一瞬再跳到工作台；有时反过来「先进界面再被弹回登录页」。
- 根因：`authed` 初值恒为 `false`，而会话恢复写在 `onMounted` 里且要 `await` —— 首帧渲染时 token 还没验证完，页面必然先走「未登录」分支，等 `await load()` 回来才切成主界面。
- 修法：`authed` 由布尔改**三态** —— `null` = 恢复中 / `true` = 已登录 / `false` = 未登录。恢复期只渲染中性骨架屏（与登录页同一套背景渐变，视觉上原地不动），落定后只切一次。
- 初值按「本地有没有 token」分别给：**没 token 直接 `false`**（首帧就是登录页，不再抖）；**有 token 给 `null`**（避免先按未登录渲染一帧再跳）。
- 恢复失败分支**必须显式落 `false`**：旧布尔版靠初值兜底，三态版漏写就会永远停在骨架屏（比闪烁更糟），已加测试锁死。

### ② 手机适配（iPhone 15 Pro 393×852 / Edge 手机版）

- 基准：iPhone 15 Pro CSS 视口 393×852（15 Pro Max 430×932），新增 `@media (max-width:430px)` 一档，**只调布局尺寸、不动结构** —— 9 个 tab、4 个子页、三表 6 列、每个按钮全部保留，不隐藏任何入口。
- `index.html` 的 viewport 加 `viewport-fit=cover`，配合 `env(safe-area-inset-*)` 让顶部避开灵动岛、底部避开 Home 指示条；**不写 `user-scalable=no`**（保留双指放大）。
- 高度单位补 `100dvh`（前面先写 `100vh` 兜底）—— 移动浏览器里 `100vh` 永远按地址栏收起后的最大高度算，底部会被截掉一截。
- 顶栏在手机上改为随页面滚走，只留导航吸顶：原先侧栏横条与顶栏都 `sticky`，叠在一起白吃约 160px 竖屏空间。
- 六 KPI / 统计卡在 ≤430 一律两列；趋势图固定 132px、环形图与图例改竖排，避免三张卡被撑成三屏。
- 三表：卡片内边距与字号收紧，6 列合计 436px 靠表格自身横向滑动，「资源名称」仍保留 92px 可读宽度（不至于只剩省略号）。
- 触控：`el-button--small` / 输入框统一抬到 32-34px 高（Element Plus 默认 24px，手指点不准）；分页器按钮 30×30。
- 分享管理里内联写死 `width:280px` / `130px` 的控件在 393px 会横向溢出，窄屏下强制各占一整行（`!important` 压过内联 style，PC 端宽度原样不动）。
- 弹窗宽 94%、抽屉 92%、登录卡片撑满整宽，不再留空白挤内容；详情仍是隐藏式弹窗，没有改成页面。

---

## v2.1.28 (2026-11-24)

> 两件事：**三表「资源名称」不再挂三类标签（与排期类型列重复）**、**「排期类型」里的「新入库」绿色高亮**。
>
> 现场：推送队列每行是 `新入库 杨… | 分次 | 新入库 | 待排期` —— 同一信息一行里出现两次，标签还把剧名挤成了「杨…」。回滚 `IMAGE_TAG=v2.1.27`。

### ① 资源名称前的三类标签撤掉

- 三张卡（推送历史 / 推送队列 / 推送失败）的「资源名称」列不再渲染「新入库 / 新上映 / 存量排期」标签。
- 理由：v2.1.26 已经给了独立的「排期类型」列，剧名前再挂一枚就是同一信息在同一行出现两次，还占掉本来就窄的列宽（截图里剧名被截成「杨…」）。
- **功能没删**：三类标签仍保留在「推送任务」列表与「今日推送排期」里，那里没有排期类型列，标签仍是唯一标识。

### ② 「新入库」在排期类型列绿色高亮

- 排期类型新增 `schedule_kind_key`（`new_release` / `new_library` / `backlog` / 空），前端**按 key 映射颜色**——不比对中文文案：文案一改颜色就静默失效，而中文字符串散在前端等于第二套口径。
- `新入库` 用主题绿色变量 `--yg-tone-green-fg` 加粗显示，与原先那枚绿标签同一观感，只是位置换到它该在的列；`新上映` / `存量排期` 保持默认文字色（三档各一个颜色反而看不出重点）。

---


## v2.1.27 (2026-11-24)

> 一件事：**Bot 搜索拿到的资源卡片，分享链接改成按钮，与频道/群推送一致**。
>
> 现场：私聊 `/搜索 鹿鼎记` 返回的卡片，正文最后一行是裸链接 `https://www.guangyapan.com/s/…`；而同一个机器人在频道/群里推这条资源时，链接是 `📥 获取资源` 按钮、正文里没有裸链接。同一个机器人两个样子。回滚 `IMAGE_TAG=v2.1.26`。

### 搜索卡片的分享链接不是按钮

- 根因：`publisher._send_telegram`（频道/群）里那段「按 `tg_link_style` 决定按钮 + 剥掉正文末尾纯文本链接」的逻辑，**只写在这一条发送路径上**。Bot 搜索走的是 `bot_listener._send_search_cards` → `_send_photo`，根本没经过它 —— 于是正文带着裸链接、手上没有键盘。
- 修法：把这段判定抽成 `publisher.share_link_presentation(db, res, caption)`，返回「处理后的正文 + inline 键盘」，**频道/群推送与搜索卡片共用同一个函数**（`tg_link_style` 一处配置，两处生效）：
  - `button`（默认）：正文末尾那行纯文本链接剥掉，改由 `📥 获取资源` 按钮承载；
  - `plain`：不造按钮，正文链接原样保留（客户端会自动识别成可点链接）；
  - 没有分享链接：两条路都不凭空造按钮。
- `bot_listener._send_photo` 新增 `reply_markup` 参数，正常发送与**降级发文字**两条路都带上按钮 —— 否则图片拉不到时又会退回裸链接，同一个入口还是两种形态。

---


## v2.1.26 (2026-11-24)

> 六件事：**刚入库不再被当成追更、存量排期模式不再推追更**、**「分类」列不再混着「追更」**、**分享中心海报与资源库统一**、**三张卡只看当天（0-24 点）**、**三表表头统一成六列**、**时间列不再带日期**。
>
> 上一版把排期表、模板和镜像定时做完，这一版的起点是三个「看着不对」的现场：库里刚进来的片子被当成追更又推了一遍；队列的「分类」列里既有「追更」又有「动作」；同一部《银河护卫队2》在资源库和分享中心是两张不同的海报。三件事都不是显示错，是判定口径和取数顺序错。回滚 `IMAGE_TAG=v2.1.24`。

### ① 刚入库被当追更、存量排期还推送

- 现象：新入库的作品在推送历史里被标成「追更」；冲突处理选「存量排期优先」时，本来说好「不推新片」，追更却照推。
- 根因（两层）：
  - **判定层**：扫描用 `size:utime` 当内容指纹，网盘侧的 utime 只要抖 96 秒就判成「内容更新」。真机全量 252 条更新事件里，**141 条是这种假追更**，真正的连载剧更新只有 2 条。
  - **通道层**：追更走的是 `process_change_events` 把队列项**复活**的独立通道，它不经过 dispatch，所以 `conflict_policy` 的排序与门禁全都管不到它 —— 存量模式拦不住追更，是结构问题，不是漏了个 if。
- 修法（两道防线，缺一道都会复发）：
  - 指纹改成**只看 size**（`sha256(file_id:size)` 同口径，v2.1.6 的作品级指纹早就是这个口径）。utime 仍会刷新，但**不参与「是否变化」判定** —— 真实内容变化（重压 / 换源 / 补集）必然伴随 size 变化，只改 mtime 不是内容变化。
  - `process_change_events` 增加门禁：冲突策略为「存量排期优先」时，**整条追更通道停用**（不复活队列项、不建旧链任务、不登记 v2 追更任务、不占首推名额），并用 `queue_id = -1` 给被拦事件打标记，避免每轮扫描反复捞起来重算。读配置失败时按「不拦」处理 —— 宁可多推一条真追更，也不能因为一次读配置失败让整批追更消失。
  - 另两档（新上映优先 / 新入库优先）追更照旧即时推，闸门不是「永远关」。

### ② 「分类」列里混着「追更」与 TMDB 分类

- 现象：推送队列的「分类」列，有的行写「追更」，有的行写「动作」。
- 根因：前端把 `kind`（推送类型：首次/追更/手动）和 `category_name`（TMDB 分类）拼进了同一格，同一个单元格装两种维度。**不是数据错**。
- 修法：拆成两个字段、两列，全站口径统一 —— **分类只取 TMDB 分类**（`_work_categories` / `_task_category_names`），取不到显示「—」，绝不拿推送类型顶替；推送类型只有三态：首次发布 / 追更 / 手动推送。五个模块（队列 / 历史 / 失败 / 任务列表 / 分享管理）一并改，分享管理里原先那套「电影/剧」（媒体形态当类型）也删掉了。

### ③ 资源库与分享中心海报不一致

- 现场：《银河护卫队2》资源库里是 `/1vN…`，分享中心显示的是 `/9RT…`。
- 根因：`_work_posters` 按版本倒序取**第一个非空的快照登记值**，命中旧快照就停 —— 而 B 库重建期间资源 id 换过三轮，旧快照登记的是早就归档的旧资源。资源库读的是当前资源行，两者自然不同。
- 修法：取数顺序翻转为「**实时资源优先 → 快照兜底 → `file:` / `tmdb:` 前缀回退**」，按版本倒序用快照自己登记的 `resource_ids_json` 反查实时 `Resource.poster_path`。资源真被归档了才退回快照值。

### ④ 三张卡只看当天（0-24 点）

- 推送历史 / 推送队列 / 推送失败三张卡，只展示**上海自然日当天**的数据。跨天的旧记录在这三张卡里没有行动价值，还会把注意力从「今天」拉走；完整记录仍在「推送任务」「分享记录」两页，不丢数据。
- 判日口径 = 各表**时间列显示的那个字段**，页面看到几点就是按几点判日：历史看推送成功时间（没有退最后更新）、队列看计划时间（没有退创建时间）、失败看最后失败时间。
- 排序键与筛选键统一到同一个字段。顺带修掉一个真缺陷：队列行的时间白名单里一直漏了 `scheduled_at`，所以「计划时间优先」从来没生效过，前端只能退回创建时间。
- 表里**绝不拿昨天的行补位**：今天只有一条就只有一行。

### ⑤ 三表表头统一成六列

- 表头：`时间 | 资源名称 | 分类 | 推送类型 | 排期类型 | 状态`。三张卡一字不差。
- 新增第四列维度「**排期类型**」：新上映 / 新入库 / 存量排期，与「今日推送排期」按标签归列同序（一部作品只归一档）。判不出就留空显示「—」，不默认标成存量。
- 它与资源名称旁的标签**不是同一件事**：标签回答「**现在**还算不算新」（失效就消失），排期类型回答「这条**当时**按哪一档排上的」——所以历史记录也看得出它是新上映来的还是存量轮转来的。
- 失败表把「失败原因」并入「状态」列（失败 + 原因同格），重试按钮保留。

### ⑥ 时间列只给时刻

- 三张卡的时间列统一成 `HH:mm`，不再一个带日期一个不带。数据既然已经限定当天，日期就是纯冗余。

---


## v2.1.24 (2026-11-24)

> 五件事：**今日推送排期改成与「推送队列」同一套表格、一次给全天**、**内置模板去掉「👤 分享:」并把影视信息 / 剧集更新 / 简介改成折叠展示**、**修掉「未推送 / 已推送」筛选标签点了没反应**、**队列时间统一成「同天只给时刻」**、**修掉镜像定时同步从来不跑**。
>
> 上一版把匀速推送和标签有效期做完了，这一版解决「看着不对」：排期表里「18:24–18:42」这种跨小时跨度跟左侧钟点不是一套坐标，看着就是错位；排期要一页页点「加载下一时段」才能看全；消息模板比参考图多了三行没折起来的内容。回滚 `IMAGE_TAG=v2.1.23`。

### ① 镜像定时同步：默认 1 秒宽限把每一轮都丢了

- 现象：同步间隔设 15 分钟，`last_run` 却停在几个小时前不动，页面上一直「同步执行中」；**手动点「立即同步」完全正常**。
- 根因：APScheduler 3.11 的 `job_defaults` 是 `{'misfire_grace_time': 1, ...}` —— **只晚到 1 秒以上，这次触发就被当「过期」直接丢掉**，日志里只留一行 `Run time of job ... was missed by ...`。本容器里镜像一轮要跑几十分钟、事件循环还被同步 DB 调用占着，晚到几秒是常态，于是定时那一轮轮轮被丢。手动同步不经过调度器，所以完全正常 —— 这个差异正是判断依据。
- 修法：定时镜像显式给 `misfire_grace_time`（下限 300 秒，与间隔同宽但封顶 1 小时；`coalesce=True` 保证堆积的多次触发只补跑一轮）。镜像同步是幂等全量比对，晚一小时跑也完全无害。定时扫描（`global_scan`）同一类问题一并堵住。
- 附带三处可观测性，避免下次还是「查不到」：
  - 启动注册失败不再 `except Exception: pass` 静默吞掉 → 必落 `logger.error` + 审计 `mirror_schedule_failed`；
  - 保存配置时注册失败 → 配置照存，但把 `schedule_error` 如实回给前端（原来要么静默、要么直接 500）；
  - 「等锁超时、本轮放弃」从 `INFO` 升 `WARNING`，并带上占用者与已占用秒数。
- 停机期间错过的窗口**启动时补跑一轮**（`_mirror_missed_window`：`last_run + 间隔 <= now` 就补，从未跑过也补）。原来 `IntervalTrigger` 从启动时刻重新计时，「重启一次 = 往后顺延一个间隔」。
- 状态接口新增 `schedule`（`registered` / `next_run_at` / `interval_minutes` / `enabled`），镜像页显示「下次自动同步 2026-11-24 15:02:00（每 15 分钟一次）」；**未注册时明确告警**，不再让「定时没注册」和「刚跑过」在页面上长得一样。

### ② 今日推送排期：一次给全天 + 五列表格

- **取消分时段加载**（`paged` / `from_hour` / `page.next_hour` 整套删除）。用户实测「点一下才多两小时」比滚动条更麻烦，现在一次从当前小时算到 24 点，长度交给固定高度的滚动区。
- 打开页面/刷新后**自动把当前时段滚到表格顶部**，跨整点时再滚一次；用户手动往上翻不会被每分钟拽回去（只在小时真的变了才动）。
- 表格换成**与「推送队列」同一套** `el-table + stripe + size=small + max-height`：观感、行高、斑马纹、tooltip 行为自动一致。列＝`时间 / 分类 / 新上映 / 新入库 / 存量排期`，存量列最宽（承载绝大多数作品）。当前小时整行加底色。
- 时间列不再报「18:24–18:42 · 每 6 分钟 1 部」这种跨度，只给钟点 + **「每 N 分钟 1 部」**（后端新增 `hours[].pace_minutes`，按 2 小时时段与 `_period_pace` 同源计算，同一时段内的小时共用一个值；整段没排到东西时为 0，前端据此不显示）。
- 每部作品后面直接跟推送时刻：`黑豹2（18:12）`。
- 作品按标签归列：新上映 > 新入库 > 存量排期（一部只出现一次，不重复占位）；没有标签的（既无入库时间也无上映信息）归存量列，但不改变「判不出就留空」的口径。

### ③ 内置模板：去掉分享行，影视信息 / 剧集更新 / 简介折叠

- 版式：`🎬 标题 / 📺 TMDB / ⭐ 评分 / 📽 影视信息（折叠）/ 📡 剧集更新（折叠）/ 📖 简介（折叠）/ 🏷 标签 / 链接`。
- 去掉 `👤 分享:` 这一行（`{{share_code}}` 变量仍保留，供自定义模板使用）；分享链接本身仍在最后一行。
- 折叠用 Telegram 的 `<blockquote expandable>` —— Bot API 里唯一的折叠手段，没有别的写法。
- 「影视信息」的内容由 `publisher` 在 ctx 侧合成一个 `spec_line`（技术规格 · 大小）。不在模板里拼，是因为渲染器只支持 `{{#if}}`、没有 `{{else}}`，「有版本没大小」这种组合要写两层嵌套。
- **截断补齐**：消息超 1000 字截断时，一旦切点落在折叠块内，`</blockquote>` 就丢了 —— Telegram 会以 `can't parse entities` **整条拒发**。新增 `_clip_html()` 用栈还原嵌套顺序并逆序补闭合（不是按固定顺序补，那样在 `<blockquote><a>` 这类嵌套下会补出非法结构）。
- 存量模板升级：指纹换成 `CURRENT_DEFAULT_MARK = "<blockquote expandable>"`（`🏷 标签:` 在 v2.1.24 版式里**还在**，用它判定会让存量库永远不升级 —— v2.1.23 踩过 `🎞 版本:` 同款坑）。`_needs_template_upgrade` 新增 v2.1.24 分支：`🏷 标签:` + （`👤 分享: {{share_code}}` 或 `【{{episode_status}}】`）→ 升级。用户自己删了分享行也能升上来。

### ④ 推送任务：「未推送 / 已推送」筛选标签无效

- 根因**不是**状态集合写错，而是过滤逻辑写在了另一个 computed（`scFilteredTasks`）里，而「推送任务」表用的是 `scTaskViewRows` —— 按钮点了当然没反应（渲染的永远是全量）。
- 修法：把过滤搬进 `scTaskViewRows`，删掉 `scFilteredTasks`，**只留一处实现**。二分档与状态、渠道、链接筛选是「与」关系；「清除筛选」一并复位。

### ⑤ 队列时间维度统一

- 原来「待排期」行给 `18:00`、在途任务行给 `2026-11-24 18:00`，同一列两种维度，左边对不齐也没法按时间比先后。
- 新增 `fmtClock()`：**同一天只给 `HH:mm`，跨天才补 `MM-DD`**。新增 `scQueueClock()` 作为队列时间列的唯一入口：待排期行直接透出时刻；任务行取**计划时间**优先（队列问的是「什么时候推」），没有计划时间才退到创建时间。

---

## v2.1.23 (2026-11-24)

> 七件事一次做完：**排期表不再堆一屏重复时间**、**推送任务能按「已推送 / 未推送」筛**、**三类标签按期失效**、**时段内匀速推送**、**消息模板只能有一条默认**、**内置模板对齐参考版式**、**标签挪到剧名左侧 + 排期按时段分批加载**。
>
> 上一版把三类标签和插队做完了，这一版解决「看得懂」与「按节奏」：原来一个时段几十部作品的时刻用「、」连成一长串（18:00、18:00、18:00……），排期表看着像乱码；原来到点是一起蜂拥推送，现在按「时段分钟 ÷ 部数」均匀铺开。回滚 `IMAGE_TAG=v2.1.22`。

### ① 今日推送排期：只报跨度与节奏，不再堆时刻

- 根因：排期项的 `times` 是一串整点（同一小时内全部同一个时刻），前端用「、」`join` 出来就是几十个重复时间，把剧名挤到屏幕外。
- 现在一行只报两件事：**时段跨度 + 节奏**——`18:00–19:30 · 每 10 分钟 1 部`；只有一条时直接给 `18:00`。每部作品自己的时刻放到下面逐部那一行（标签 → 剧名 → 时刻）。
- 卡片顶部加一条节奏说明：「每 2 小时为一个时段，本时段每 N 分钟推 1 部（共 M 部）」，数字由后端算好，前端不自己算第二套。

### ② 推送任务：已推送 / 未推送二分档

- 新增独立控件「推送进度」：全部 / 未推送 / 已推送。**不塞进状态下拉**——那正是上一版刚去重掉的毛病（同一状态两个选项）。
- 已推送 = 已成功；未推送 = 待发布 / 待推送 / 建链中 / 已提交 / 已领取 / 推送中 / **失败**。失败归「未推送」，因为它确实没进群。
- 与状态筛选叠加生效；点「清除筛选」一并复位。

### ③ 三类标签的有效期：新上映按 TMDB 完结日，新入库按当天

- **新上映**由 `_new_release_state()` 三态判定（True / False / None，None = 无从判断）：
  - 剧集 + `returning`（仍在更新）→ 只要已开播就一直算，不会过期；
  - 剧集 + `ended`（已完结）→ 以 TMDB `last_air_date`（最后一集播出日）为准，**播出日次日 0 点**转存量；
  - 电影 → 沿用 30 天上映窗口（电影没有连载概念）；
  - 还没上映（日期在未来）→ 不算；完结但拿不到 `last_air_date` → 不算，也**不猜**一个日期。
- 新增 `resources.last_air_date` 列：TMDB 识别时写入，`/maintenance/backfill` 一并回填存量行。
- **新入库**从「最近 7 天」改成**上海自然日当天**：今天入库才算，跨过 0 点即转存量。
- 标签失效后自动消失：判定是实时的，历史记录里的「新上映」过了完结日就不再显示。**终态记录也不显示「存量排期」**——那条标签描述的是「还没推的原因」，套在早就推完的记录上没有信息量，留空显示「—」。

### ④ 时段匀速：每 2 小时一段，段内均匀铺开

- 时段粒度 `HOUR_SEGMENT_HOURS = 2`（24 ÷ 2 = 12 段），与分类时间排期的分段粒度同一个常量。
- `_period_pace()` 算当前时段：`n_works` = 段内已建任务覆盖的作品数（distinct work_key）、`interval = 四舍五入(时段分钟 ÷ 部数)`、`due = floor(已过分钟 ÷ interval) + 1`。
- 分母取**部数**不是条数：同一部剧推频道 + 群是两条任务，但用户认知里是「一部剧」，混着算会让间隔白白减半。
- 举例：2 小时 4 部 → 120 / 4 = **30 分钟一部**；7 部 ≈ 17 分钟；9 部 = 13 分钟；部数超过时段分钟数时下限 1 分钟。
- `dispatch_ready_tasks` 加闸门：本时段已放行数 ≥ `due` 就停，单独记 `stats["paced"]`（不并进 `throttled`，否则和每小时额度混成一团看不出原因）。
- 闸门放在**确认真要发一条消息之前**：早前草案放在循环最前面，会把「已 sent 跳过 / 无效推送 / 门禁未过」这些不消耗额度的分支一起挡掉，页面上看到的是 paced 而不是 skipped。
- 「今日推送排期」的预计时间同步改成段内均分（`_respread_forecast_times`）：锚点是**现在**而不是时段起点（起点可能已经过去），间隔按整段长度算。预测与实跑共用同一套算法，不会算出差。

### ⑤ 消息模板：默认只能有一条

- 根因不在写、在**读**：库里若残留两条 `is_default=True`（历史版本各勾过一次），接口把两条都报成 True，界面上就是两个「默认」标签。
- `_pick_default_keeper()` 成为唯一规则，写路径（`_ensure_single_default_template`）与读路径（`/api/templates`）共用：恰好一条 → 就是它；多条 → 优先内置、其次最早；一条都没有 → 优先内置，其次第一条启用的。
- 读路径发现多余默认时**当场归一**并落库；写不进去也不让「看模板列表」整个 500，只留一条 warning。
- 前端把「设为默认」做成**单选**语义：打开某条的开关，原默认立刻让位（不必再点保存）；想关掉当前默认会被拒绝并提示「默认模板只能有一条」。

### ⑥ 内置消息版式对齐参考图

- 逐行对齐：🎬 标题 / 📺 TMDB / ⭐ 评分 / 💿 画质 / 🎞 版本 / 💾 大小 / 👤 分享码 / 【季集状态】/ 📝 简介 / 🏷 标签 / 链接。
- 入口链接行补一个 `⚡` 前缀——用户口径是「频道 · 投稿·求片 这几个标签前面要加个符号，与上方的内容对齐」。
- 升级指纹换成 `🏷 标签:`。旧的 `🎞 版本:` 对**新老两版都成立**，升级判定会直接返回「无需升级」，存量库永远停在旧版式上。另加一条特征匹配（`🆔 TMDB` + `🖥 画质` + `📦 大小` + `🏷 {{tags}}` 同时命中才动），把 v2.1.22 那版内置图文也升上来；用户自定义的模板不碰。
- 预览换成真实剧集示例（《罪案之法》`S01E04 · 完结` + 真实字段），并按真机语义**逐轮裁掉空字段所在的整行**——预览看见什么样，群里就是什么样。
- 参考图里的豆瓣评分没有数据源，不放这一行（已知缺口，不是漏做）。

### ⑦ 标签挪到剧名左侧 + 排期按时段分批加载

- 四个模块（推送历史 / 推送队列 / 推送失败 / 推送任务）加上排期逐部行，统一成「标签 → 剧名 → 时刻」一行结构（`.sc-title-row`），不再「剧名一行、标签另起一行」。
- 排期分批：`GET /sc/forecast?paged=1` 只排**当前时段**（不早于当前整点，终点对齐时段末尾），返回 `page.next_hour` / `has_more`；前端按钮写明下一段钟点（`加载下一时段 16:00–18:00`），点一下追加并**按小时去重合并**，不重排已加载的段。
- 分批时**不报**「排不进今天 N 条」与存量总数——后面的时段还没算，报出去就是假数字；改在提示里写「已排到 16:00，后面还有 4 个时段」，排到最后一段才给真值。
- **推送队列仍看全天**：首屏那段出来之后，后台再静默拉一次全天预测专喂队列（不碰排期卡片的分段视图）。上一版刚把队列改成「在途 + 今日待排期」，只给一段会让队列莫名变短；拉不到就退回用已加载的段，不冒充全天。
- **推送本身不分页**：`plan_engine` 照旧把当日任务建满，`dispatch` 照旧连续往外发。分页只影响「看」的范围。早前「一页推完再翻页」的方案经确认作废，相关死代码（`_category_has_unfinished` / `PAGE_HOLD_MAX_HOURS`）一并删除。

### ⑧ 测试

- 新增 `tests/test_v2123_pacing_and_layout.py`（25 项）：新上映五态（returning / ended 按播出日 / ended 缺日期不猜 / 电影窗口 / 数据不足）、日期解析拒绝垃圾值、匀速间隔（120÷4=30、120÷7=17、120÷9=13、120÷8=15、500 部下限 1 分钟）、段内铺时刻、时段边界对齐、终态标签裁剪、段内均分回写（跨小时、同刻去重、过去时段留空）、`from_hour` 只缩取数范围、分页三段（单段范围 / `next_hour` 逐段推进不重叠 / 末段收尾 / 不报半截 overflow）、五处前端契约（标签在剧名左侧、推送进度二分档、真实示例预览、分段加载按钮、队列全天兜底）。
- 既有 8 处断言按新契约更新：三类标签改「当天入库」口径（并补反证「前天入库不算新入库」）、终态行 `tags` 为空、`api_tasks` 用例改用仍在途的状态、排期时间断言从「整点堆叠」改为「间隔 40 分钟 + `pace.interval_minutes == 40`」、模板版式四处、版本锁三处。
- 时段匀速会把「一次推多条」的用例节流成 1 条（假红）：`conftest.freeze_at_period_end()` 统一把时钟冻到**时段最后一分钟**，不再各用例自己算「本小时第 59 分」。
- 全量 **1726 passed / 0 failed**。

---

## v2.1.22 (2026-11-24)

> 三件事一次做完：**推送记录加三类标签**、**推送任务状态筛选去重**、**消息模板收敛成「内置一套 + 用户自定义」**，外加把「上新即时推送」的三档语义真正落到调度里，并让**有更新的作品可以反复推送而不重复建分享链接**。
>
> 之前「冲突处理」只是 dispatch 里的同批次排序，救不了「新片落在几百部存量后面排不出去」；「有更新」的推送也没有进 v2 账本，三个卡片里看不到。回滚 `IMAGE_TAG=v2.1.21`。

### ① 推送记录三类标签：新入库 / 新上映 / 存量排期

- 判定只有一个来源 `share_center_v2._work_push_tags()`，四个模块（推送历史 / 推送队列 / 推送失败 / 推送任务）加上「今日推送排期」全部从它取，不会出现同一部作品两处标签不一致。
- **新入库**：该作品**首次**登记进资源库的时间落在 7 天内（取最早一条快照的登记时间，快照缺失时退到资源的网盘创建时间）。老片昨天更新了一版**不算**新入库。
- **新上映**：TMDB 上映日期落在最近 30 天内且**已经上映**。未来日期一律不算——还没上映的作品不能标成上映了。
- **存量排期**：前两条都不成立时给。两个标签可同时出现（刚入库又刚上映）；「存量排期」只在没有其他标签时出现。
- **拿不到就留空**：入库时间与上映日期都不可判定时返回空标签，页面显示「—」，**不猜成「存量排期」**。

### ② 上新即时推送：三档语义真正生效

开关不启用 → 资源库内影视全部当作存量排期持续轮转，不插队。启用后按「冲突处理」三档：

| 档位 | 行为 |
| --- | --- |
| 新上映优先（默认） | 新上映的作品入库完插队立即推（优先级 900）；其余按排期轮转 |
| 新入库优先 | 新上映仍插队立即推（900）；**新入库按资源库入库顺序**优先排队（优先级 800）；存量按排期轮转 |
| 存量排期优先 | 等同开关关闭，全量按排期轮转 |

- 插队**只跳过「分类时段窗口」**（那是排期自己的约束），仍受每小时上限（按分钟匀速放行）、单轮上限与 Telegram 发送节奏约束，不会一次性灌爆群组。
- 插队任务 `priority ≥ 800` 在 `_conflict_sort_key` 里**短路**——否则冲突策略按 `scheduled_at` 排序会把刚插队的任务洗回队尾，「即时推送」等于没开。
- 「今日推送排期」也模拟了插队通道：预测里会出现「上新即时推送」一行并先占当前小时额度。只模拟存量轮转的话，预测说「今天推老片」而实跑先推新片，等于骗用户。
- 顺带修掉一个既有缺陷：`hour_max`（周期计划小时上限）此前只在渠道循环末尾 `break`，作品级循环继续跑，`hour_max=1` 实际仍能建出 N 部。现在作品级也拦一刀。

### ③ 有更新可以反复推，但不重复建分享链接

- 新增 `share_center_v2.register_update_task()`：把一次内容更新登记成 v2 的任务行（`kind="update"`、`source_kind="update"`），状态直接落 `submitted`——真实投递由更新事件那条已被置回 `pending` 的队列项完成，任务行只负责记账。**不落 `planned`**，否则 dispatch 会再发一遍，变成双推。
- **复用原分享链接**：抄该作品当前仍有效的 `share_url`（`link_state=active`），绝不重新建链，网盘里不会堆废分享。
- **不占首推名额**：`_SlotIndex` 只认 `source_kind="first"`，同一部作品可以随更新一推再推，不会把它的首推名额永久吃掉。
- `dispatch_ready_tasks` 显式排除 `kind="update"`：万一用户手动把它重置成 `planned`，也不该被当首推再走一遍建链。
- 登记后 `push_queue` 那条行标成 `push_reason="sc_v2"`、`event_id=<v2 任务 id>`、`share_task_id=0`，publisher 据此把发送结果（成功 / 失败 / 重试）回写到任务行。
- 三个卡片都看得见：`submitted` 属于在途状态，所以「推送队列」有它；`_aggregate_views` 与 `api_tasks` 都带同一套标签与封面。

### ④ 推送任务状态筛选：去重、去掉无效项

- 原下拉把 `pending` 和具体状态混着列，出现重复项，还带着点了必然空表的项。现在收敛为「阶段档 + 单项各出现一次」：待处理（待发布 + 待推送）/ 发送中（建链 / 提交 / 领取 / 推送）/ 已成功 / 失败 / 已取消 / 已跳过投递 / 无效推送。
- 计数为 0 的档位不再出现在下拉里（列表默认也不返回那些状态，点了只会看到空表）。
- `cleaned`（已清理）补上中文兜底——此前后端会返回这个状态而前端没有标签，直接漏出裸枚举名。

### ⑤ 消息模板：内置只保留一套，默认配置只能有一条

- 内置模板收敛为「默认图文」**一套**（`builtin=True`，不可删除——系统要靠它兜底渲染）。需要换样式就改内容，或另存为自定义模板；要还原点「载入默认模板」。
- **默认配置同时只能有一条**：`migrate()` 与 `_ensure_single_default_template()` 双重保证。多默认时优先保留内置那条；一条默认都没有时把内置的补上。恰好一条时**一律不动**——用户把某条自定义设为默认是合法状态。
- 消息版式按参考图重写：标题 / TMDB / 评分 / 画质 / 版本 / 大小 / 分享码 / 分集 / 简介 / 标签，缺值的行整行消失（靠 `{{#if}}`，不留空标签）。参考图里的豆瓣评分没有数据源，不放这一行——这是已知缺口，不是漏做。
- 新增 `{{share_code}}`（分享码，从分享链接尾段取），消息里可以直接给提取码。
- 存量默认模板按特征识别升级；用户自定义的模板**不会被覆盖**。

### ⑥ 测试

- 新增 `tests/test_v2122_push_tags.py`（11 项）：三条判定的成立/边界（窗口天数、未来上映日不算、超窗算存量）、两项都判不出时留空不猜、「推送任务」与三视图与排期都真的带上标签。
- 新增 `tests/test_v2122_instant_push.py`（24 项）：开关关闭 / 存量排期优先都等价 `off`、默认档是 `prefer_release`、非法值回落、新上映按上映日倒序、未来与超窗不算、新上映优先档不收新入库、新入库按首次入库升序、老片新版本不算新入库、插队优先级 900/800、**插队不受分类时段窗口约束（带对照组）**、`hour_max` 夹逼、冲突策略不把插队洗回队尾（带存量对照）、追更记账复用链接且落 `submitted`、同一事件幂等、三个视图看得见、`dispatch` 跳过追更（普通首推照常推进作对照）。
- 新增 `tests/test_v2122_template_single_default.py`（15 项）与 `tests/test_v2122_task_status_filter.py`（6 项）。
- 既有 10 处断言按新契约更新（旧版式、旧标签文案、旧筛选写法），并补反证/边界。
- 全量 **1698 passed / 0 failed**。

---

## v2.1.21 (2026-11-24)

> 修一个「推了但页面上没有」的问题：手动推送的鹿鼎记没进推送任务、推送历史。
>
> 推送本身是成功的——`push_queue` 13/14 两条都 `sent`、`push_sent` 审计 6191/6192 都在、消息真的发出去了。断在**记录写错了表**：手动推送入口还在调 `share_center.shadow_register(kind="force")`，写的是旧链的 `share_tasks`；而「推送任务 / 推送历史 / 推送队列」三个卡片读的是 `sc_publish_tasks`。双写期两张表没打通，手动推送的记录永远不出现在这三个模块里（自动推送走 v2，所以能在历史看到）。
>
> 现在 force 也写 v2 的两张表，交给 v2 的 dispatch / publisher 接管。回滚 `IMAGE_TAG=v2.1.20`。

### ① 手动推送改登记 v2 的 force 任务

- 新增 `share_center_v2.register_force_tasks(db, resource, channel_ids)`：建一条 `sc_push_list_items`（`source_kind="force"`）+ 每个目标渠道一条 `sc_publish_tasks`（`kind="force"`，`priority=1000` 排最前）。
- `main.publish_resource` 不再调 `shadow_register`，改调它；响应新增 `tasks_registered`（本次登记了几条，如实回显，查不到快照就是 0 而不是编一个数）。
- 手动强推用的清单按自然日复用一条（`force:YYYYMMDD`），不会每点一次就堆一条空清单。
- 同一作品反复手动推送时**复活同一条清单项**——`dedup_key` 有唯一约束，另插会撞键；任务行各自新建，历史互不覆盖。
- 旧表 `share_tasks` 只保留历史行，不再新增 force 记录（清理只归档、不物理删除的规矩不变）。

### ② force 不占首推名额，但绕过推送门禁

- **不占名额**：`_SlotIndex` 只载入 `source_kind="first"` 的清单项，force 项不进索引。所以手动推过的作品之后仍会按发布规则正常排首推，不会被这次手动动作永久占掉名额。
- **绕过门禁**：手动是用户明确的动作，海报 / 资料 / 识别 / 目录 / 英文名这几项不拦（这是 v0.9.11 起手动推送的既有口径）。自动任务照旧逐项受约束。
- **不受每小时上限约束**：`sc_quick_publish_hourly_limit` 只夹自动任务，手动点了就要在当下发出去。
- **重推靠端点保证，不靠 dispatch 开例外**：`publish_resource` 在建 force 任务**之前**先把同 (资源, 渠道) 的队列行重置为 `pending`，dispatch 的「已 sent 永不重发」于是天然不会拦住手动动作。**没有**给 force 开「已 sent 可重发」的口子——一旦开了，任何卡在 `planned` 的 force 任务都会在下一次周期把已发出的消息再推一遍（泰迪熊2 双推就是这个形状）。

### ③ 队列项不再挂旧链

- `_ensure_pending_q` 重置队列行时一并把 `share_task_id` 归零。残留的旧链 id 会让 publisher 把它当「分享中心项」、要求 `status_ext=accepted` 才发——手动强推就永远发不出去（v1.5.1 真机同款卡点）。
- dispatch 提交时照旧写 `push_reason="sc_v2"` + `event_id=task.id`，publisher 据此把发送结果回写到任务行，`published_at` / `error` / 执行记录全部可见。

### ④ 前端：推送类型从二选一改成三态

- 全站原先写死 `kind === 'first' ? '首次' : '追更'`——手动强推会被当成「追更」显示，语义直接错。收敛成 `scKindLabel()`：首次发布 / 追更 / 手动推送。
- 「推送类型」筛选补一项「手动推送」，页面仍不出现任何后端代码名词。

### ⑤ 测试

- 新增 `tests/test_v2121_force_task_v2.py`（16 项）：写进 v2 两张表 / 旧表不再新增 force 行 / 队列视图与历史视图都看得到 / 反复推送复用清单项不撞唯一键 / `_SlotIndex` 仍判「从未首推」且 `plan_engine` 之后照常排首推 / force 绕过门禁而自动任务仍被拦 / 提交到队列时是 v2 语义（`push_reason=sc_v2`、`event_id`、`share_task_id=0`）/ 多渠道各一条 / 缓存链接复用与空值不编造 / 拿不到快照时零行 / **端点级**：`publish_resource` 之后三个卡片真有这条。
- **反证**：把登记换回旧实现（`shadow_register` 写 `share_tasks`），三个视图立刻全空、`sc_publish_tasks` 零行、旧表多一条——正是线上「推了但看不到」的形状，证明这组断言确实覆盖了缺陷。

---

## v2.1.20 (2026-11-24)

> 两个「看得见但对不上」的问题：① 有海报的作品在「推送任务」「分享管理」里显示「无封面」；② 「推送队列」一条数据都没有，而旁边的「今日推送排期」明明列着一堆作品。本版把取图逻辑修好，并把队列与排期并成同一条口径。回滚 `IMAGE_TAG=v2.1.19`。

### ① 有海报却显示「无封面」：`_work_posters` 两条路同时落空

以「小气鬼」为例，它其实**有海报**：资源表 `poster_path` 有值，旧快照 v1 的元数据里也有。但界面上就是没有，因为取图函数两条路都没走到：

- **路一（快照元数据）**：原实现用 `seen` 集合，读到**第一条版本**就把该作品锁死——哪怕那条的 `poster_path` 是空的。而这部作品最新快照 v2 的 `poster_path` 恰好为空，旧快照 v1 的非空海报再也读不到。
- **路二（实时资源兜底）**：原实现只对 `file:` / `tmdb:` 前缀的聚合键回查 `Resource`。而绝大多数作品的键是 `work:<归一化名>`，**一个都不回查**——资源表里那张海报等于废的。

**修法**：

- 路一改为按版本倒序遍历、取**第一个非空** poster，不再被一条空记录挡住；
- 路二补 `work:` 路径：用快照自己登记的 `resource_ids_json` 反查 `Resource.poster_path`。用快照记的资源 id 而不是按作品名匹配，避免同名作品串台。

这是**通用缺陷**——任何「最新快照海报为空」的作品都会中招，小气鬼只是当前被推到、看得见的那一个。

### ② 推送队列为空：它和排期本来就不是同一批数据

「推送队列」定义为 `sc_publish_tasks` 里**已建出来且在途**的任务；「今日推送排期」是内存预测（计划还没到点、任务还没建）。所以「排期有 10 部、队列 0 条」不是 bug，是两者本就不同步——但放在一起看就像口径打架。

**修法**：队列改为「**在途任务 + 今日待排期**」合并展示。

- 排期的每个小时项新增结构化 `works`（`work_key` / `title` / `cover` / `time`），队列才拿得到可渲染的作品项；旧字段 `titles` 保留，排期面板不受影响。
- 前端合并：同一作品已在途时以任务行为准，不重复占两行；待排期行显示「预计 HH:MM」与「待排期」标签。
- 标题与封面都走 `_work_titles` / `_work_posters`（与「推送任务」「分享管理」同一套函数），三个模块对同一部作品给出同样的名字和同一张海报。

### ③ 顺带修掉：发布总览三张表根本没有海报字段

「推送历史 / 推送队列 / 推送失败」三张表的行数据里此前**没有 `cover` 字段**（只有标题），而前端一直在渲染 `row.cover`——所以即便取图逻辑修好了，这三张表也永远显示「无封面」。现在补上，与「推送任务」同源。

### ④ 升级注意

- 海报走 TMDB 图片域名，**容器需要能访问 `image.tmdb.org`**；内网直连不通时表现为「有海报路径但图加载不出来」，与本次修复无关。
- 「推送队列」现在会把今天还没建任务的作品也列进来，并标「待排期」。若只想看已建单在途任务，看「推送任务」页按状态筛选。
- 已归档（清理过）的资源不参与海报兜底——资源没了就不显示海报，不做「拿归档行凑图」。

---

## v2.1.19 (2026-11-24)

> 用户口径：**发布规则不只是分流规则，而是调动资源库存量、有序推送的中枢**；**每时段的推送任务应当均匀分配，不能时间一到就一股脑全推完**。本版就做这两件事：把推送节奏从「整点突发」改成「匀速摊开」，并新增「今日推送排期」让你提前看到今天接下来推什么、几点推。回滚 `IMAGE_TAG=v2.1.18`。

### ① 每小时额度：整点突发 → 按分钟匀速

- **病根**：`dispatch_ready_tasks` 用的是 `submitted_this_hour >= hourly_cap`。`hourly_cap` 默认 **3**，而这个判断只在本小时**已提交数**上做减法——于是整点一到，3 部立刻全推出去，之后 59 分钟静默。用户看到的就是「一到点全推」。
- **修法**：新增纯函数 `_hourly_due(cap, minute)`，按分钟线性放行：到第 m 分钟，累计只允许 `ceil(cap*(m+1)/60)` 部。`cap=3` 落在第 **0 / 20 / 40** 分钟各 1 部；`cap=60` 每分钟 1 部；`cap=0` 仍是不限。
- **不是新增节流**：同一个 `cap`、同一份配置，只是从「整点一次性放完」摊成「匀速」。中途卡住后恢复时会自动追赶（额度按时间进度补），不会因为前面落后就永久少推。
- 配套 `_uniform_minute(cap, index)` 反推时间点，排期预测与真实发送用**同一套算法**，不另写一套。

### ② 新增「今日推送排期」：`GET /sc/forecast`

发布总览此前只有「推送历史 / 推送队列 / 推送失败」三张表，而「推送队列」只显示**已经建出来的任务**——计划还没生成的（未来要排的）完全不可见。所以从界面上看，「发布规则」像是个分流开关，不像中枢。

新增 `forecast_schedule()`（只读模拟）+ `GET /sc/forecast`，回答四件事：

- **今天接下来推什么、几点推**：逐小时列出分类、作品名、预计时间点；
- **还能推多少**：今天预计推 N 部作品 / M 条推送（作品 × 渠道）；
- **推不完的有多少**：`overflow` —— 今天排不进去的存量；
- **卡在哪**：`blocked` —— 哪个分类、多少部作品因为分类上限而根本进不了调度。

**口径与真实调度同源**，不是估算：复刻 `_current_hour_window` 全局窗口 → 小时窗口是否绑定单一分类 → `category_limit` 分类截断 → `_sched_allows_core` 分类时段/上限 → `_SlotIndex` 名额四态 → `live_keys` 在库过滤 → 游标有序推进 → `_hourly_due` 匀速额度。判定内核 `_sched_allows_core` 从 `plan_engine` 的闭包里提出来，**实跑与预测共用同一份**——两套判据算出差，预测就等于骗人。

**只读**：不写库、不建任务、不发消息。游标推进与「已排过」都在内存里模拟，有测试守着（调用前后库内容逐字段一致）。

### ③ 顺带查清：存量影视为什么排不进队列（**待线上数据确认**）

排查中发现一个比「时段窗口」更可能的原因，已在代码层面确认、**尚未用线上数据验证**：

- `_ensure_schedules` 只给 TMDB 的 27 个 genre 建排期行，**不给 `genre:unknown` 建**；而 `_sched_allows` 对没有排期行的分类是**直接放行**。所以「未分类」本来不该被时段挡住。
- 真正的卡点更可能是 `category_limit`（默认 **20**）对分类的硬截断：`select(SCCategory).where(enabled).order_by(priority desc, id)[:category_limit]`。而 `_ensure_category` 一旦发现分类下有真实作品，就把 `priority` 从 `-1` 抬到 `0`，与 27 个 genre 同级；`genre:unknown` 是后建的、id 最大，排在最后。
- 结果：只要「有作品的分类」超过 20 个，排在后面的分类**连 for 循环都进不去**，作品永远不产任务——等多久都不会恢复，与时段窗口无关。
- 排期面板的 `blocked` 字段就是用来暴露这件事的。**要不要改 `category_limit` 的默认值或排序语义，等拿到线上数据再定**（改默认值会影响所有用户）。

### ④ 手动扫描每次点都报「清理无效链接 22 条」（bug1）

- **现象**：点一次报「清理无效链接 22 条」，再点还是 22 条，永远清不完。
- **病根**：`_scan_invalid_links` 的候选集只按「有 `share_url`」取，**不看 `link_state`**；而清理只写 `task.link_state = cleaned`，不动 `status` / `error` / `work_key`。四条判据里 ①②（链接已判失效 / 无效推送）会随 `cleaned` 消失，但 ③（资源已从资源库移除，看 `error`）与 ④（作品已不在资源库，看 `work_key`）**与 `link_state` 无关** → 同一批记录每次都被重新扫出、重新清理一次。
- **附带损失**：每点一次都重复回退一次游标、重复清一次「已分享」标记（`rewind_cursor_for_work` / `reset_share_marks_for_works`），等于把首推名额反复搅动。
- **修法**：候选循环里遇到 `link_state == cleaned` 直接跳过。`total` 语义保持不变（范围内带链接的任务总数，前端拿它当分母），只跳过判定。
- **另一个按钮为什么没这个问题**：`_scan_invalid_tasks` 的候选集是 `status in (failed, cancelled, invalid)`，清理把 `status` 改成 `cleaned` 后自然退出候选，本来就幂等。只有链接这条路漏了。
- 测试 `tests/test_v2119_cleanup_idempotent.py`（9 项）：逐判据验证「清理一次 → 第二次 0 条」，并反向守住「归档后若状态被显式改回失效，仍必须能扫出」——幂等不等于永久忽略。

### ⑤ 推送趋势不随真实推送变化（bug2）

三个缺陷叠在一起，只修其中一个仍然看不到变化：

- **时区**：库里是 `DateTime(timezone=True)`，但 SQLite 不保存 tzinfo，读回来是 naive 的 **UTC**。旧代码 `dt.replace(tzinfo=sh)` 只是贴上 +8 标签、不做换算 —— 北京时间 08:01 的 8 条推送全被画进 `00:00` 桶。改为 `utils.as_utc(...).astimezone(sh)`（naive 一律视为 UTC，与全仓口径一致）。同病另两处一并修掉（`_peak_hour` 与「推荐时段」的历史样本分桶），它们此前直接对 naive 值 `astimezone`，结果取决于容器 TZ。
- **可视窗口**：「日」视图此前把**全部历史**按小时混桶，`sorted()` 之后字符串最大的 8 个恒为 `16:00~23:00`，而前端只画最后 8 个 —— 早上、中午推的东西永远进不了画面。现在「日」= 今天 `00:00` 到**当前小时**的连续桶，当前小时必在末尾。
- **失败口径**：此前除 `published` 外一律记 `failed`，把在途（planned/building/ready/submitted/accepted/publishing）、用户取消、已归档全算成失败，制造出与真实故障无关的高峰。现在只有 `failed` / `invalid` 计入失败线。
- **空库仍是空态**：今天一条数据都没有时返回空 `series`，前端照旧显示「暂无发布记录」，不会画一条贴底的假曲线。
- 测试 `tests/test_v2119_trend_timezone_fix.py`（19 项），含**反证**：把时区改回旧写法，核心用例立即变红。

### ⑥ 升级注意

- 本版的节奏变更**只影响新提交的任务**：已经在队列里的任务照常按新节奏放行，不会重排、不会丢。
- 想让排期更均匀，确认「每小时上限」不是 0。为 0 时后端如实提示「会一到位就推出去」——这不是警告文案，是真会发生。
- 排期面板是**按当前配置的预测**，实际还会受网盘限流、建链失败重试影响；数字对不上时先看面板顶部的提示，它会把「分类上限截断」「未配时段」「静默保护」这类卡点直接写出来。
- **升级后第一次点「手动扫描」仍会清一次存量**（此前被反复重扫的那批），第二次起应显示 `0 条`。若仍恒定不变，说明又出现了「清理不改变判据输入」的新路径，按 `_scan_invalid_links` 的四条判据逐条对。
- 推送趋势的「日」视图现在是**今天 00:00 到当前小时**；此前那根「早上的推送长在 00:00」的柱子会消失，属修正，不是丢数据。

---

## v2.1.18 (2026-11-24)

> 两个独立问题，都出在「手动」这条路上：① 资源库页面点「立即推送」直接 500；② 分享中心「手动扫描」名不副实——它只跑一轮调度，不清无效、不动游标，有东西卡着的时候点了没用。回滚 `IMAGE_TAG=v2.1.17`。

### ① 手动推送 500：同一请求内重复入队撞唯一键（已探针复现）

- **报错**：`POST /api/resources/1372/publish → 500`，`sqlalchemy.exc.IntegrityError: UNIQUE constraint failed: push_queue.resource_id, push_queue.channel_id`。
- **病根**：`publish_resource` 有「目录路由」与「启用规则」两个入队分支。Session 是 `autoflush=False`，路由分支 `db.add` 之后没有 flush，规则分支的 `db.scalar` 就看不见刚加的行 → 同一对「(资源, 渠道)」被 add 两次 → 函数末尾统一 flush 时撞唯一键。
- **实测触发条件**（变体反证，不是推断）：
  - 目录路由（频道 + 群）+ 启用规则指向某个路由渠道 → **撞键**（线上正是这套配置，所以几乎每次手动推送都中）；
  - 只有路由、无规则 → 正常（入队 2 条）；规则指向路由之外的第三渠道 → 正常（入队 3 条）；
  - **两条启用规则指向同一渠道 → 也撞键**（rules 循环内部同样漏查）。
- **修法**：一个跨分支、跨循环的 `seen_channels` 去重集合 + 统一 helper `_ensure_pending_q()`，两个分支都走它。只补一处 flush 治不干净——循环内部的重复它挡不住。
- **升级前临时规避**：把那条指向路由渠道的规则停用、或改指到路由之外的渠道，手动推送立刻恢复；频道仍被路由覆盖，功能不损失。

### ② 手动扫描升级：体检 → 自愈 → 重排 → 推送

以前点「手动扫描」只是调 `/sc/run` 跑一轮 `run_cycle`。新增 `POST /sc/repair`（`repair_cycle`），一次点击串完四件事：

- **清理无效链接 / 清理失败任务**：复用两个清理端点**同一套判据**（新抽 `_scan_invalid_links` / `_scan_invalid_tasks`），只清「重试也不会成功」的；网络抖动、限流这类临时失败留着重试，不误清。
- **在库作品重新排队**：分类游标归零 + 被清作品的「已分享」标记归零，下一轮 `plan_engine` 按发布规则把仍在库的作品重新排进队列。
- **按发布规则推送**：`sync → plan → dispatch`，与自动调度**同一条链路、同一把锁**（拿不到锁就明确告知，绝不与自动推送重复建链）。

### ③ 游标为什么全量归零

用户要的是「资源库里现在有的都重新排一遍」。只回退被清理的作品不够——兜不住外部删库、旧版本遗留这类不经过回退入口的卡死（与「重建首推任务」同一口径）。归零**不会重复首推**：名额判定照样挡住「已推且链接仍有效」与在途任务。

### ④ 体检默认开、且零写入

`/sc/repair` 的 `dry_run` 默认 **true**：先出体检报告（在册作品、可清理链接/任务、待排队目标、已推且有效不重推的数量、当前时段是否命中排期窗口），前端把数字摊给用户看过、确认后才带 `dry_run=false` 执行。默认值故意选安全侧——这个动作会写库并真的发消息，不能因为前端漏传参数就默默执行。

### ⑤ 清理与排期解耦

首版把「没有生效计划版本」写成了提前返回，测试立刻红：没配计划的用户会永远清不掉无效链接与失败任务。修正为——清理照做，只有「归零游标 + 排期 + 推送」这一段才需要版本与渠道；报告里如实说明缺什么。

### ⑥ 前端

「手动扫描」按钮保留，行为改为「先体检 → 确认弹窗列明四类数字 → 执行 → 结果如实报清理数、标记数、重排数」。页面仍不出现任何后端代码名词（源码级守卫只检查该函数体，避免误伤内部数据键）。

### ⑦ 回归

- 新增 `tests/test_v2118_manual_publish_dedup.py`（9 项）：线上现场不再 500、两条规则同渠道只入队 1 条、路由与规则无交集不丢渠道、已有行复位而非新增、归档行复活而非新增、计数等于去重后渠道数。
- 新增 `tests/test_v2118_manual_scan_repair.py`（13 项）：dry_run 零写入且默认开、无效链接与永久失败被清、**临时失败不许误清**、一行不删、游标归零、**端到端——清理后在库作品真被重新排进队列**、链接仍有效时不重复首推、无计划版本时仍能清理（反证）、体检计数与库内实际一致。
- 分享中心既有契约 54 项全过（判据重构未改行为）。

---

## v2.1.17 (2026-11-24)

> v2.1.16 把「失败」治成了「安静地失败」，本版补上**总源头**：推送标记在清空/清理之后没有真正作废，作品被历史记录永久判成「已经推过」。
>
> 两段症状其实是同一条链的两处没打通：①**资源库有影视却一个推送任务都没有**——旧队列判据只排除「已取消」，于是「分享已归零」「建链失败」都被当成「推送仍生效」，名额被一条历史 `push_sent` 永久占死；②**清理推送任务只是清空了列表**——cleanup 只动任务与清单项，完全没动资源行上的 `share_status / share_id / share_url`，清完照样排不回来。此外 `mirror_restructure` 清空 B 库时只联动了旧版分享中心，v2 四张表没碰。回滚 `IMAGE_TAG=v2.1.16`。

### ① 旧队列判据收紧：只有「分享仍 active 且确实有链接」才算推过

- **现场**：「资源库有影视，推送任务一个都没有」。探针实测：资源库里 `work:show` 在、`share_status=not_created`、`share_url` 为空、分享早已不存在，但库里有一条历史 `push_sent` 审计 → `_valid_legacy_push_pairs` 仍把它判为生效 → `_SlotIndex` 判 **valid** → 这部作品永远排不进队列。
- **病根**：判据写的是 `share_status != "cancelled"`。`share_status` 实际取值是 `not_created / active / cancelled / failed`，只排除 `cancelled` 等于把「从没建过分享」「建链失败」也算成有效。
- **修法**：判据改为 `share_status == "active"` **且** `share_url` 非空。真正决定「这条推送还有效吗」的是**分享链接还在不在**，不是它的历史状态名。清空 B 库会把 `share_status` 归一为 `not_created`，这些历史记录因此自动作废，作品重新可排。

### ② 清理要真正清干净：任务 + 清单项 + 资源标记一起清

- 「推送标记」分散在三处，此前 cleanup 只清了前两处，第三处**一直没清**：`SCPublishTask.status`（已清）、`SCPushListItem.status`（v2.1.14 已联动）、`Resource.share_status / share_id / share_url`（**没清**）。
- 第③处不清的后果正是用户说的「清了列表还是没任务」：旧队列判据看的就是它。
- 新增 `reset_share_marks_for_works()`，接入三个入口：清理无效任务、清理分享链接、清空重整的联动作废。只改标记——不动 B 库文件、不删任何行；历史靠任务行保留的 `share_url` 与执行记录追溯。
- 三个入口的返回值都带 `marks_reset`，前端清理提示如实报「同步清除 N 条作品的已分享标记」。

### ③ 缺口：清空 B 库只归位了旧版分享中心

- 现场（2026-11-23 线上）：`mirror_cleanup scope=all` / audit 6033 把资源库 97%（1275/1315）归档；v2 侧 490 条清单项仍 `planned`，一批任务仍在重试。
- 建链路径 `create_share_parsed(share_dir_id or rep.file_id)` 依赖 B 库文件实体；实体已被清掉，自动与手动必然同时失败。**不是调度 bug，是失效数据还在队列里**。

### ④ 新增 `invalidate_for_works()`：联动作废，只改状态不删行

接在 `mirror_restructure` 的 ④ 层之后（新增 ④b 段）：

- **未终结任务**（planned / building / ready / failed …）→ `invalid`（无效推送），有 `share_url` 的一律 `link_state=cleaned`。
- **已 published** 状态**保持不动**（历史事实，「已推送」里还要看得到），但同样把 `link_state` 置 `cleaned`——它的分享确实已经指向不存在的文件。
- **已 cancelled** 跳过：那是用户主动取消，语义要留着，不能被重整改写成「无效推送」。
- **清单项不动**：`_SlotIndex` 会把「有历史行但无一有效」判成 `SLOT_INVALID`，名额自动回收，作品恢复后走 revive 复用旧行（`dedup_key` 唯一约束）。
- **分类游标归零**：下一轮从队头完整重扫；重建时 `plan_engine` 的 `live_keys` 会挡住已从资源库移除的作品，不会又造一批僵尸任务。
- **一行都不删**（红线：历史行与执行记录必须保留）。`scope=library` 传 `None` 表示全量；`scope=dir` 传受影响作品键集合。**空集合是安全阀——直接返回零，绝不误伤全量。**

### ⑤ 一个测试逼出来的修正：已 `invalid` 的任务也要清退避

首版实现把「已经是 `invalid`」的跳过了，测试立刻红：这类任务如果还挂着**未来的 `next_retry_at`**，`_SlotIndex` 会判成「冷却中」→ `SLOT_ACTIVE` → **继续占名额**。于是 B 库恢复后这部作品还要白等一个退避窗口才排得回来。

修正：`invalid` 的状态与**原失败原因都保留**（可追溯），但退避、租约、`lease_expires_at` 一律清空。它们的退避理由是「建链暂时失败」，B 库清空后这个理由已经不成立。

### ⑥ 前端：把「清理/重整到底动了什么」说清楚

- 重整确认弹窗补一句：推送任务中还没推完的一律置为「无效推送」、已推过的记录保留但链接标记失效、队列从头重扫。
- 预览弹窗新增「推送任务 N 个将置为无效推送 · M 个分类队列从头重扫」——此前 `dry_run` 只看得到旧版分享中心的数字，用户根本不知道 v2 侧还有几百条任务会被留下。
- 执行结果提示补 v2 三项计数。
- 清理无效任务的确认弹窗如实说明「会把这些作品身上的『已分享』标记一并清掉，否则它们会被历史记录一直判成已经推过」，成功提示补「同步清除 N 条作品的已分享标记」。
- 页面仍不出现任何后端代码名词（有源码级守卫）。

### ⑦ 回归

- 新增 `tests/test_v2117_restructure_links.py`（21 项）：在途任务三类全部作废 / published 保状态但链接标废 / cancelled 不动 / **退避与租约清空且名额转为可回收** / 恢复后 revive 旧行 / 游标归零与可关闭 / `scope=dir` 不误伤其它作品 / **空集合是安全阀** / 一行不删 / **资源标记归零（含幂等与不越界）** / **三个入口都联动清标记** / **清理后旧队列不再判「已推送过」的端到端** / 端点接线与计数 / 前端文案不泄后端名词。
- 反证（未入库脚本）：同一份数据下，不作废时 dispatch 本轮会捞起 2 条任务反复建链、游标停在 99、名额判定 `active` 占死；作废后候选 0 条、游标 0、名额 `invalid` 可回收。旧队列判据反证：修复前 `not_created` 也判生效 → `_SlotIndex` = `valid`（永不排任务），修复后判作废。
- `test_v2116_queue_reset.py` 同步更新：旧队列用例补 `share_url` 前置，并新增 `not_created` / `failed` / `active 但空链接` 三种「必须放行」的用例。
- 分享中心相关 8 个测试文件 `91 passed`；全量 `1534 passed / 0 failed`（前端先 build 再跑，避免 dashboard 对齐用例假 skip）。

---

## v2.1.16 (2026-11-24)

> 本版推翻 v2.1.14/15 的一条底层假设：**「已推送」被当成永久历史闸**。旧的 `_ever_published()` 一旦命中，该作品在该渠道就**永不重排**——取消推送任务不算、取消分享链接也不算、连作品从资源库删掉再放回来都不算。结果是「资源库里有影视，队列里却没有它」，只能靠人工点重建。
>
> 改为**状态可回收**模型：名额占不占，取决于「此刻是否还有一条有效的推送」；推送作废（取消 / 清理 / 链接失效 / 资源移除）名额立刻释放，并在下一轮优先补排。同时把队列生成从「水位游标 + 环形轮转」改成**有序队列 + 写时回退游标**，让用户看到的先后顺序始终等于「分类优先序 → 分类内入库先后」。另修一个把 TgtoDrive OpenAPI 打死在 401 的凭证掩码回写缺陷。回滚 `IMAGE_TAG=v2.1.15`。

### ① 名额语义：从「永久历史闸」改为四态可回收

- **病根**：`_ever_published()` 只看「历史上是否推成功过」，且判据是两个**永久**来源——分享中心 `published` 任务 + 旧队列 233 条 `push_sent` 审计。于是「取消任务」「取消分享链接」「清理记录」「资源移出资源库」这些用户主动作废的动作，**一个都不释放名额**，作品永远排不回来。
- **修法**：删掉 `_ever_published()` / `_item_still_owns_first()` / `_pushed_pairs_from_audit()`，新增 `_SlotIndex` 索引类，把「是否占用首推名额」判成四态：
  - `active` —— 任务在途（`queued/building/ready/pushing`，以及 `failed`：dispatch 候选集含 `failed`，会在原地重试，不占位就会另建一条重复任务）；
  - `valid` —— 已推成功 **且** `link_state` 不在 `{cleaned, invalid}` **且** 作品仍在资源库；或旧推送队列里仍生效的记录；
  - `invalid` —— 有历史行但无一有效（取消 / 清理 / 链接作废 / 资源移除）→ **名额可回收**；
  - `none` —— 从未建过。
- `invalid` 走 **revive 旧行**而不是新建：`dedup_key` 有唯一约束，另插会撞键，且必然重复首推。`first_dedup_plan()` 保留原签名，内部改为对 `_SlotIndex` 薄封装，老调用点不用改。
- **老库兼容**：v2.1 之前写过「清单项 `status=published` 但完全没有任务行」的形态。这种项虽无任务、却确实推过，判 `valid` 不重推；项无任务且状态非 `published`（如 `planned`）则落到 `invalid` 回收。

### ② 旧推送队列 233 条：从「一律算推过」改为「看队列行自身是否仍有效」

- v2.1.15 为防重复首推，把这 233 条 `push_sent` 审计**一律**算作推过。副作用是同一条永久闸：作品在旧队列里被清理过、分享被取消过，仍然永远不再排。
- 本版 `_valid_legacy_push_pairs()` 只把审计当**关系还原**用（`resource_id → 作品`、`channel_id → 渠道 chat_id`），是否仍有效**看队列行自己**：`QueueItem.clean_state != 'cleaned'` 且 `Resource.share_status != 'cancelled'`。读取归档行需 `with include_archived():`，否则清理过的行查不到、会被误判成「仍有效」。
- 解析不出归属的审计行继续跳过，不冒充结论。

### ③ 队列生成：有序队列 + 队尾自愈，游标降级为「队头进度」

- **候选顺序**：分类之间 `priority desc → id`（外层循环），分类内部 `SCLibraryVersion.id asc`（= 入库先后）；每部作品只取**最新快照**（`select(max(id)).group_by(work_key)` 子查询）。
- **游标语义变更**：`last_library_version_id` 从「水位线（越过永不回头）」改为「**队头已消化到哪儿**」。正常推进时前移；`id > 游标` 取空时**从队头补扫一批做自愈**，但**只有真建出任务才前移游标**（`built_in_batch`），全是被去重跳过时原地不动——否则每轮空转都会把游标乱推，等于又造一条水位线。
- **为什么不选环形轮转**：纯轮转的下一个位置完全由游标停在哪里决定，取消一部作品后要等转完一整圈才补得上，用户看到的顺序说不清。有序队列 + 队尾自愈两者兼得：顺序恒定，且失效作品不需要等一圈。
- **性能**：`_live_work_keys()` 改为只取 `file_id/path_hint/share_dir_name/media_title/tmdb_id/media_type` 六列 Row，不再全量加载实体（`overview`/`genres`/`dir_chain_json` 是大文本）。该函数每 5 秒一轮必跑。

### ④ 写时回退游标：让「归到初始状态」真的立刻生效

新增 `rewind_cursor_for_work(db, work_key)`：把游标回退到 `min(该作品所有快照 id) - 1`。

只释放名额是不够的——游标可能早已越过这部作品，光靠队尾自愈要等很久才被捡起。回退后它下一轮就**优先补排**。接入三个入口：

1. `POST /sc/tasks/{id}/cancel`：`status=cancelled`，若有 `share_url` 则 `link_state=cleaned`（旧消息不撤回，但链接失效），随后 rewind。
2. `POST /sc/tasks/cleanup`：候选集加 `invalid`；`reason` 增「无效推送」分支；收集受影响作品后逐个 rewind。
3. `POST /sc/share-records/cleanup`：同上，`reason` 增「无效推送」分支；作品键取 `task.work_key or item.work_key` 后 rewind。

### ⑤ 推送执行：复用仍有效的链接，建链失败落「无效推送」

- **复用**：`share_url` 非空且 `link_state` 不在 `{cleaned, invalid}` 时直接 `status=ready`、`stats.reused += 1`，**不再调** `create_share_parsed`。旧实现每次 dispatch 都重建链接，在网盘侧反复刷废分享。
- **无效推送**：建链抛错 → `status=invalid`、`link_state=invalid`、`share_url=""`、`next_retry_at = now + 30 分钟`（`INVALID_RETRY_SECONDS`）、`stats.invalid += 1`。清单项 / 资源版本 / 代表资源缺失同样落 `invalid`，不再留在 `building` 僵死。
- 新增 `_is_future(now, value)` 容忍 SQLite 取出的 naive datetime——aware/naive 直接比较会抛 `TypeError`，把整轮 dispatch 打断。

### ⑥ 手动扫描即触发推送队列

`_refresh_library_from_b()`（顶部刷新 / 立即扫描 / 重新扫描库三个入口共用）末尾 `db.commit()` 后 `await asyncio.to_thread(_run_share_center_v2_cycle_in_thread)`，结果写入 `out["share_cycle"]`。

必须走线程 + 独立 Session：`run_cycle` 内含同步 commit，在主协程跑会冻结事件循环。先 commit 结束本会话的写事务，避免两个会话抢 SQLite 写锁。

### ⑦ TgtoDrive OpenAPI 恒 401：凭证掩码被当真值写回（根治）

- **事故链**（2026-11-23 线上实测）：后端 GET 用 `runtime_config.masked()` 把 `mask_secret()` 的产物当字段值回显 → `mask_secret` 规则是 `value[:4] + 6 个星号 + value[-4:]`，真 token 被回显成 `tgto******4ifI`（14 字符）→ 前端只判「非空」就提交（`if (c.tgto_api_key)`，输入框 label 写的是「留空保持原值」，设计本意就是别回显）→ `set_many()` 把掩码加密落库 → TgtoDrive 查不到该凭据，恒 401。**「每次升级完就出问题」= 升级后打开配置页顺手保存了一次配置，把掩码固化了。**
- **三层防线**：
  1. `security.is_masked_secret()`——整串星号或含连续 6 星即判掩码，全仓库唯一判据；
  2. GET 对凭证 key **一律返回空串**，只给 `*_configured` / `*_needs_reset` 状态；
  3. POST 丢弃任何形如掩码的提交（旧前端 / 浏览器缓存旧 JS / 手工调 API 同样拦住），响应与审计带 `ignored_masked`。
- **自愈检测**：已被污染的库按 `configured=false / needs_reset=true` 上报，页面用红字直说「当前存的不是真 Token（是历史掩码），TgtoDrive 会一直 401」。否则页面显示「已配置」，用户永远不知道该重填。
- 401 文案补一句「保存成功后输入框会重新变空属正常，不要在看不到 Token 时重复保存」。
- **影响面**：遍历 `runtime_config.DEFAULTS` 全部键、按 `\*{4,}` 检测，仅 `tgto_api_key` 1 个中招，范围收敛到单点。

### ⑧ 前端

- 任务状态新增「无效推送」（`invalid`），筛选下拉、统计条、清理原因同步。
- 取消推送任务的确认文案如实说明：名额立即释放、回到待推送、排期轮到时会重新生成分享链接再推一次、已发旧消息不撤回但链接将失效、历史记录与执行日志全部保留。
- 凭证输入框改三态提示（已配置不回显 / 存的是掩码需重填 / 尚未配置），不回显这件事在界面上说清楚。
- 页面仍不出现任何后端代码名词（有源码级守卫用例）。

### ⑨ 回归

- 新增 `tests/test_v2116_queue_reset.py`（20 项）：名额回收五种路径 / 旧队列三种有效性 / **游标已越过仍能建任务（反证 v2.1.15 第三道锁已根除）** / `work_limit=1` 两轮覆盖全部作品 / 资源移出库不排 / 取消端点作废链接且可 revive / dispatch 复用与失败落 invalid / 手动扫描触发周期 / 前端文案不泄后端名词。
- 新增 `tests/test_v2116_credential_masking.py`（12 项）：掩码形态与线上假值逐字符一致 / GET 零回显 / 污染库判 needs_reset / POST 丢弃掩码且不动原值 / 真值正常写入 / 前端剔除与三态提示 / 401 文案。
- 重写 `tests/test_v2115_rebuild_first.py`：随名额语义调整，「已推送且链接有效才跳过」；第三道锁的反证迁至 `test_v2116_queue_reset.py`。
- `tests/test_v2114_pagination_and_dedup.py` 一项语义更新：无任务行的清单项改为 revive 而非保守阻断。
- 全量回归 `1510 passed / 0 failed`。

---

## v2.1.15 (2026-11-23)

> 复查发现 v2.1.14 之后仍不出任务，45 分钟零变化——不是「还没到时间」，而是还有**第三道锁**没解：`plan_engine` 只取 `SCLibraryVersion.id > 游标`，而分类游标在卡死那段时间里**已经被推进到全部快照之后**。去重就算修好，也永远不再回头看那批历史快照，所以「等一等」不会自愈。
>
> 本版给这条死路补上**恢复通道**（先预演、再把游标归零重扫），并把「已推送过不重复首推」的判据从只看分享中心任务，扩到**历史推送审计**——真机库里 233 条 `push_sent` 属于旧推送队列，只写审计、不写任务状态，只按 `published` 判重会漏掉它们，重建时就会把早已推过的作品再推一遍。回滚 `IMAGE_TAG=v2.1.14`。

### ① 第三道锁：轮转游标已越过全部快照，且永不回退

- **现场对照**（22:35 → 23:21 完全一致）：推送任务 492 条仍 100% 是 cleaned、停在 04:00；清单项 492 条仍 planned；作品快照 486 个停在 14:17；待推送队列空。系统每 5 秒跑一次分享周期，45 分钟没建出任何新任务。
- **病根**：`plan_engine` 按分类取候选时是 `SCLibraryVersion.id > cursor.last_library_version_id`。每处理一部作品（**包括因去重被跳过的那 227 部**）都会把游标推进到它的 id。于是 486 个快照被扫过一轮之后，游标停在末尾——**即使去重规则换成完全放行，也没有任何一条快照会再被选中**。这是「修了 dedup 却还是没任务」的原因。
- **修法：给一条显式恢复通道**。新增 `POST /sc/plan/rebuild-first`：
  - `dry_run=true`（默认）只预演，不写任何数据，返回「可重排 N 条 / 已推送过跳过 M 条 / 仍在途跳过 K 条」，以及当前时段命中的分类；
  - `dry_run=false` 把该计划版本下所有分类游标**归零**，然后立刻跑一轮 `plan_engine`，让历史快照重新进入候选；
  - **只归零游标，不删任何清单项、任务行或执行记录**；去重与防重复首推照旧生效。
- **边界如实说明**：归零之后本轮只会处理**当前时段命中的分类**（真机 23 点只命中动画、犯罪），其余分类要到各自排期窗口才建任务——这是排期设计，不是缺陷。所以「可重排 N 条」不等于「立刻生成 N 个任务」，页面文案与接口返回都如实分开报这两个数。

### ② 防重复首推：判据扩到历史推送审计

- **你担心的那条风险确实存在**：库里 233 条历史 `push_sent`，很多作品其实早已成功推送过；如果简单地删掉 cleaned 首推项重建，会重复首推。
- **关键补充**：这 233 条由**旧的推送队列**写入，`audit_logs.detail` 里只有 `{resource_id, channel_id, message_id}`，**不会**产生 `SCPublishTask.status='published'`。所以只按 `published` 判重会漏掉它们。
- **修法：精确归属，不做粗判**。新增 `_pushed_pairs_from_audit()`，把每条审计按 `resource_id → 作品`、`channel_id → 渠道 chat_id` 还原成「(作品, 渠道) 已推送过」集合；`_ever_published()` 同时查**两个来源**（分享中心 `published` 任务 + 历史审计）。同一作品推到别的渠道**不算重复**；解析不出归属的审计行跳过、不冒充结论。
- **为什么不用另外两种口径**：
  - 不用「只按 published」——会漏掉旧队列那 233 条，正是你指出的重复风险；
  - 不用「一律删清单项重建」——`dedup_key` 是唯一约束，另插会撞键，且必然重复首推。
- 因此本版默认口径是：**已推送过（任一路径、同一渠道）就跳过；从未推过的才排首推**。

### ③ 前端入口：先预演，再确认执行

- 「推送队列 → 任务」区块在「清理无效任务」旁新增「**重建首推任务**」按钮。
- 点击先跑预演，弹窗如实给出：可重排多少条（其中多少条是复用历史清单项）、已推送过而跳过多少条、仍在处理中而跳过多少条，以及当前时段是否命中排期；确认后才真正执行，执行完提示本轮生成的任务数。
- 页面文案不出现任何后端名词（有源码级守卫用例）。

### ④ 回归

- 新增 `tests/test_v2115_rebuild_first.py`（10 项）：审计精确归属（同渠道才算推过）/ 缺字段不冒充 / `published` 同样挡 / **游标越过时 0 任务的直接反证 + 归零后真的建出任务** / 预演默认不写库 / 已推过的一条都不重推 / 重建不删历史行 / 前端必须先预演且不泄漏后端名词。
- 全量回归 `1481 passed / 1 skipped / 0 failed`。

---

## v2.1.14 (2026-11-23)

> 本版修一个**「已入库的影视一个推送任务都不生成」的真机死锁**，并给目录映射 / 影视映射两张清单补上翻页。
>
> 先纠正一个认知：根因**不是「新入库优先」这个开关**——它在 v2.1.6 之前是只存不读的死配置，之后只作用于**已生成任务的排序**，压根不负责建任务。真正的问题是**首推去重（dedup）被历史遗留的「已清理」清单项卡死**：系统一直以为「这些作品的首推已经存在」，新入库的作品因此永远建不出推送任务。
>
> 另把 TgtoDrive 401 的提示从一句「Token 无效」改成**可操作的排查指引**（真机根因是 Token 错配，不是被撤销）。回滚 `IMAGE_TAG=v2.1.13`。

### ① 推送任务建不出来：首推名额被「已清理」的僵尸项占死

- **真机证据**：resources 1315 条、作品快照 486 个且在正常更新（14:17 刚更新一批），但推送任务 492 条 **100% 是 cleaned**、最新停在 04:00——那批新快照**一个任务都没建出来**。逐层比对后定位：**227 个最新作品快照被已清理的旧首推项挡住**；只有 23 个作品没有首推项。
- **病根**：`plan_engine` 建任务时有两道去重——新 dedup（`作品:频道:first`）与老格式兜底（`作品 + 频道 + source_kind=first`），**两句都不看任务状态**。而「清理无效推送任务」只把 `SCPublishTask` 标成 `cleaned`，对应的 `SCPushListItem` 仍是 `planned`。于是兜底查询一查「这作品有没有首推项」——有（虽然任务早已清理）——直接跳过。
- **修法一：去重决策收敛到一处**。新增 `first_dedup_plan()`，只在「该首推项下**还有未被清理的任务**」时才判定占用名额；已清理的旧项不再挡路。失败但**未清理**（仍可重试）的首推行为不变，仍占用名额；没有任何任务的残留项**保守视为占用**，宁可少建也不重复推。
- **修法二：复活旧行，而不是新插一行**。`SCPushListItem.dedup_key` 是**唯一约束**，旧行还在就按同一 dedup 另插一条会直接撞唯一键、整轮计划失败。现在复用旧行（更新清单指针与状态），**历史任务行与执行记录一条不动**；老格式 dedup 的历史行同样按这套规则复活。
- **修法三：重建前先挡重复首推**。`_ever_published()` 显式检查「该作品在该渠道是否曾真正推送成功」，命中就不再排首推，避免历史脏数据把已推过的作品再推一遍。
- **修法四：清理时清单项状态跟着走**。清理任务后，若该清单项下**所有任务都已清理**，就把清单项一并标 `cleaned`（不再显示成「待推送」）；仍有在途任务的项绝不动。这里顺带踩掉一个坑：本项目 Session 是 `autoflush=False`，不先 `flush()` 的话，「还有没有未清理任务」这句查询读不到刚刚在会话里改的 cleaned，清单项永远不会被更新。
- **不算缺陷、无需改的部分**：那 23 个没有首推项的作品，是因为它们的分类排期窗口（`genre:unknown` 12-14 点、科幻 2-4 点、家庭 4-6 点）与当时时间（22:32，只命中动画/犯罪窗口）不匹配——**到点就会建任务**，这是排期设计本身。

### ② 目录映射 / 影视映射清单：默认每页 5 条，可自定义每页条数

- **用户口径**：两张清单没有翻页，清单过长、使用体验不好。
- 新增 `useLocalPager()` 做**前端本地分页**：默认每页 **5** 条，可切换每页 5 / 10 / 20 / 50 / 100 条，带总数、页码与跳页。数据仍由 `/api/mirror/status` 一次返回，**不新增接口、不改后端口径、不造假数**。
- 改每页条数自动回到第一页；清理或重载导致数据变少时，页码自动夹回有效范围，不会停在空白页。移动端分页条允许换行，不会被挤出屏幕。

### ③ TgtoDrive 401：从「Token 无效」改成可操作的指引

- **真因（两容器交叉核对，非推测）**：本机保存的 Token 与 TgtoDrive 端 `name=yatg` 的有效凭据**不是同一个值**——前缀与 sha256 均不同。TgtoDrive 在 11-20 08:12 重新生成过该凭据，而本机配置写入于 11-19 16:30，之后未同步新值。服务端对「不存在的凭据」和「随便编的假 Token」返回的是**同一个 401**，所以看起来像「凭据有效却一直 401」。
- **代码只改文案**：新增 `TOKEN_401_HINT`（读取与回写两条链路共用同一来源），直接点出「本机 Token 与对端当前有效凭据不一致」并给出回填与「测试连接」的操作路径。
- **仍需你手动做的一步**：到 TgtoDrive「实用工具 → OpenAPI」复制该凭据的**最新完整 Token**，回填到本页 TgtoDrive 配置保存，再点「测试连接」。代码无法替你拿到对端的新 Token。
- **「每次升级就坏」的因果链仍未 100% 锁定**（诚实分级）：已确认为事实是——DB 走 bind mount 持久化、`APP_SECRET` 在容器 Env、当前可正常解密（非密钥漂移）、升级脚本不碰 `app_config`、代码也没有启动回填 Token 的逻辑。「升级后复现」最可能是某环节把 `tgto_api_key` 退回旧值，或与对端重新生成 Token 的时间点重合；要对证，需在升级前后各比一次两边 Token 的 sha256。

### ④ 回归

- 新增 `tests/test_v2114_pagination_and_dedup.py`（19 项）：dedup 复活 / 唯一约束不撞键 / 曾推送成功不再首推 / 渠道与作品互不影响 / 清理联动清单项 / 清理绝不物理删行 / 前端分页与条数切换 / 401 文案双链路覆盖。
- 全量回归 `1471 passed / 1 skipped / 0 failed`。

---

## v2.1.13 (2026-11-23)

> 本版只做一件事：把**「严格顺序引擎」这个额外配置整体移除**。v2.1.12 已把处理顺序固定为光鸭网盘自身的文件名升序（#296），引擎里「保证顺序」那一块职责随之多余；本版把剩下两块职责（批次控制、续跑锚点）里的**批次控制下沉到唯一的复制路径**，然后删掉引擎本体与前端开关。
>
> 过程中查出一个此前没人发现的真缺口：`strict` 默认是**关**的，而 5 个批次控制按钮全部写着 `:disabled="!mirrorStrict || ..."` —— **生产上这批按钮一直是灰的、点了没反应**；默认复制路径里也**完全没有** `consume_control` 调用。本版一并修掉这个「有按钮无效果」。
>
> 用户口径（原话）：「比如国产剧、电影的文件夹下各有 5 部影视作品，镜像复制、改名、翻译操作的先后顺序按照光鸭的文件名排序升序进行，使整体操作有规律，而不是随机进行，有了这个逻辑后就可以去掉『严格顺序引擎』这个额外的配置」。回滚 `IMAGE_TAG=v2.1.12`。

### ① 批次控制下沉到唯一复制路径

- **病根**：「暂停 / 恢复 / 跳过当前 / 取消批次」四个动作的唯一生效路径在严格引擎里（`mirror_batch.consume_control` 全项目唯一调用点）。而 `sync_rule(strict=False)` 是默认值、前端 `mirrorStrict` 也默认关 —— 于是**生产实际走的默认复制路径一次都没消费过控制指令**，`batch_status` 永远是 `idle`，`request_control` 一律回「只有运行中的批次才能… 」。5 个按钮等于死按钮。
- **修法一：检查点搬到桶边界**。默认路径本来就是「按 B 库目标目录分桶 → 每桶一次批量复制 → 统一轮询」，现在在每个桶开始前消费一次控制指令：`pause` 停在本桶之前、`cancel` 终止余下任务、`skip` 整桶不复制、兜底再看一眼 `batch_status` 是否已被外部改成暂停/取消。语义与旧严格引擎完全一致，**仍然只在桶与桶之间看指令，绝不打断在途的 copy_file 与轮询**。
- **修法二：skip 要有据可依**。整桶跳过时按文件各落一条 `skipped` 序列行并把 `cursor_sequence` 往前推，否则「恢复被跳过项」永远回「本批次没有被跳过的任务」，又是一个死按钮。
- **修法三：收尾对所有路径生效**。此前只有 strict 才调 `finish_batch`；现在只要起了批次就收尾（`paused` / `cancelled` 保留状态供恢复与展示，其余回 `idle`）。
- **修法四：暂停即停整轮**。一部作品处理完立刻检查暂停/取消标记，命中就结束本轮，不再继续推进后续作品。

### ② 删除严格顺序引擎（-257 行）

- 删掉 `_copy_jobs_strict()`（约 230 行：逐文件占位序列、逐文件 `_wait_one_task` 确认、游标续跑）与随之独用的 `_wait_one_task()`（27 行），以及 `if strict: ... else: ...` 的整对双分支，只留一条路径。
- `sync_rule(..., strict=...)` 这个**入参保留但已废弃**，显式 `_ = strict` 忽略 —— 旧前端 `?strict=1`、旧脚本、旧调用方仍然能调通，行为与默认完全一致（有回归用例锁定）。
- 顺带说明为什么可以放心删：`confirm 完再提交下一个` 的唯一收益是「顺序确定」，而顺序已由网盘 `orderBy/sortType` 唯一决定；反而它把 N 个文件拆成 N 次请求 + N 轮串行轮询，是纯粹的耗时放大器。

### ③ 前端：去掉开关，5 个批次按钮常态可用

- 「严格顺序」开关（`mirrorStrict`）、它的请求参数、任务中心里的「严格顺序」指标全部移除。
- 5 个批次按钮（暂停 / 恢复 / 跳过当前任务 / 取消批次 / 恢复被跳过项）改由 `batchCan(...)` **按批次真实状态**决定可用性，不再统一挂在开关上。
- 页面文案一并清理：不再出现该名词（含说明段落），批次控制那行改成「按光鸭文件名升序逐个目录推进，可在目录边界暂停 / 恢复 / 跳过 / 取消」。

### ④ 回归与不变量

- 新增/改写用例按「单一路径」新契约校准：`tests/test_v100_strict_sequence.py`（重写为 6 项，含 `strict` 兼容入参仍可调通、且 `_copy_jobs_strict` / `_wait_one_task` 必须**不存在**的反证）、`tests/test_v105_fault_injection.py`（续跑依据改为 `MirrorTask.status`，并用 `poll_pending_tasks` 实跑验证能拾取未确认终态）；前端守卫改为「5 个按钮全在 + 开关必须消失」。
- **功能零删减**：9 个 tab、分享中心 4 个原有子页、所有按钮与操作入口全部保留（含 5 个批次控制按钮与三个清理端点，老端点一律保留为薄封装）。
- 全量回归 `1452 passed / 1 skipped / 0 failed`。

---

## v2.1.12 (2026-11-23)

> 本版修掉三个「看起来像功能坏了、其实是判定/覆盖/顺序出了问题」的真机故障。**根因一：一次上游 RPC 超时被误判成「登录失效」**——鉴权判定用裸子串 `token`，命中上游方法名 `CheckSafeBoxAccessToken`，于是服务端 6 秒内部超时直接判死、零重试，连续 5 次就熔断整轮改名；**根因二：识别批次是「最新 N 条」的固定窗口**——真机上最新 50/500 条恰好全是同一部剧的集数，库里另外上千条资源从来没被任何识别入口碰到过；**根因三：处理顺序被本地重排覆盖**——网页里看到的顺序和系统实际处理的顺序不是同一个。
>
> 本版按用户口径落地：**① 瞬时故障显式打标、退避重试、不计熔断、退回待处理**；**② 识别按「作品」分层轮转 + 轮次推进，手动/自动/后台补跑同一套**；**③ 处理顺序固定为光鸭网盘自身的文件名升序**，本地不再重排。回滚 `IMAGE_TAG=v2.1.11`。

### ① 改名：上游 RPC 超时不再被判成「掉登录」（#295）

- **真机报障**：网页端 `/userres/v1/file/rename` 失败，`msg=rpc timeout: timeout=6s, to=nd.svcuserres.s, method=CheckSafeBoxAccessToken`。用户侧看到的是「手动重试后数量不进同步看板」「整轮改名全废」。
- **病根**：`_post_web` / `list_files` 的鉴权启发式用**裸子串** `"token"` 判断登录态失效，而上游方法名 `CheckSafeBoxAccessToken` 里正好含 `token`。于是一次**服务端内部 6 秒 RPC 超时**被判成「登录失效」→ 立即 raise、**零重试** → 单次抖动即算「真实失败」→ 连续 5 次触发熔断，整轮改名停摆。
- **修法一：鉴权判定收紧**。只认业务码 `401/116/117` 与**明确**的登录文案（`unauthorized` / `未授权` / `请重新登录` / `invalid token` / `token expired` …），不再出现裸 `token` 匹配。`117` 仍保留在「立即抛」里——刷新一次后依旧无效必须带 code 抛出，否则真实掉登录会被降级成普通失败。
- **修法二：瞬时故障退避重试**。服务端 RPC 超时 / 5xx / 429 / 408 / 499 / 网络抖动统一按「可重试的瞬时故障」处理（对齐官方客户端的 `retryable` 语义），内层指数退避重试 3 次。
- **修法三：重试耗尽时显式打标**。新增 `TRANSIENT_FAULT_MARK`，在瞬时重试**耗尽那一刻**打在异常 message 开头。此前上层靠错误文案里的关键词猜「抖动还是真失败」，文案一变就判错；现在上层只认标记，上游只回一句 `internal error` 也能正确分类。
- **修法四：三分支严格互斥**。`160`（名已存）不可重试、走幂等收敛；`127`（限流）走阶梯退避；**瞬时故障不计失败、不计熔断、不进失败作品清单**，只把文件退回「待处理」，下一轮自动重试。用户可见提示走「正常进度」而不是「错误」，不再把一次抖动报成改名失败。
- **修法五：手动改名的数量进看板**。手动「按英文规范改名」此前**从不写流水线快照**，任务中心「本轮改名」永远停在上一轮镜像同步的数字。现在补写一轮「只改名」快照，并给看板加了对应口径——只改名的一轮显示「本轮改名 N 项」，不再读成「本轮复制 0 项」。

### ② 识别：按作品分散 + 轮次推进，存量不再被漏掉

- **真机报障**：「按目录重识别点了没生效」「资源库只自动识别了手动重试的那部剧，之前出来的剧没有自动识别」。
- **病根**：识别批次是 `order_by(id.desc()).limit(N)` 的**固定窗口**。真机上最新 50 条（手动）/ 500 条（自动）恰好全是同一部剧的集数，窗口每轮都被它占满；库里另外 1215 条（含其它所有剧）**从来没被任何识别入口碰到过**。识别算法本身没坏——`path_hint`、`source_title` 空值均为 0，最新 60 条全部靠 `{tmdb-}` 标记识别成功。
- **修法一：按「作品」分层轮转选批**。新增 `identify_batch.select_identify_batch()`，把候选按下挂目录聚成「作品」，一批里跨作品分散取，作品内部**新内容优先**；每条记一个识别轮次号，跨轮自动推进到还没轮到过的那批，天然公平轮转、不会饿死旧数据。
- **修法二：手动 / 自动 / 后台补跑共用同一套**。手动「按目录重识别」每次处理最新一批并如实提示「本次处理 N 项（覆盖 M 部作品）」；自动管线每轮都能推进到不同的作品；另新增**后台补跑**（`POST /api/resources/identify-all/async`），分批多轮扫完整个待识别池并实时回显进度与剩余量，前端不再需要一次点一次等。
- **修法三：限流不再把整批写成失败**。发请求前先看配额，差得太多就**中止本轮**（不写失败），配额恢复后自动继续。

### ③ 顺序：固定为光鸭网盘自身的文件名升序（#296）

- **用户口径**（原话）：「建议将顺序固定按光鸭网盘自身的文件名排序升序排列进行修改逻辑」。
- **病根**：本地对目录和文件各做了一次 `natural_key()` 自然序重排（4 处）。这等于用我们自己的规则**覆盖**网盘返回的顺序——网页里看到的顺序和系统实际处理的顺序不是同一个，用户无法预判「下一部会处理谁」。
- **修法一：撤掉本地重排**。`_walk_source` / `_discover_works` / `_media_files` 一律按接口返回顺序处理，目录先于子树这条结构不变。`natural_key()` 作为公共工具函数保留（展示层仍可用），只是不再参与镜像遍历顺序。
- **修法二：顺序参数收敛为唯一真源**。`orderBy` / `sortType` 提成 `guangya.LIST_ORDER_BY` / `LIST_SORT_TYPE` 两个模块常量，改一处全局生效。这两个值的语义（3 = 按文件名、1 = 升序）依据抓包与参数命名推得，**尚待真机逐条比对**——若核对结果不同，只改这两个常量即可，`mirror` 侧不必再动。
- **修法三：翻页去重兜底**。顺序完全交给网盘后，「翻页期间顺序变动」会导致同一条目在两页各出现一次，进而同一文件被提交两次复制/改名。`_list_dir` 现在按 `fileId` 去重并如实报告批次完整性。

### ④ 严格顺序引擎的去留（#297；v2.1.13 已改为「移除」）

> **后续修订（v2.1.13）**：下面这段「保留」的结论已被推翻并落地为**移除**。用户进一步明确了口径——顺序由光鸭文件名升序决定即可，不需要这个额外配置。核实中还发现：`strict` 默认关闭，导致 5 个批次按钮在生产上一直是灰的；把控制检查点下沉到唯一复制路径后，引擎即可整体删除。详见 [v2.1.13](#v2113-2026-11-23)。

- 用户提问：「顺序固定按网盘文件名升序后，严格顺序引擎是不是可以不要了，若多余则去掉。」
- **核实结论：不能整块去掉**。它在 #296 之后**只有「顺序」这一块职责变多余**，另外两块无可替代：
  - **控制职责**：`pause` / `resume` / `skip` / `cancel` 四个批次按钮的唯一生效路径在严格引擎里（`mirror_batch.consume_control` 全项目唯一调用点）。删掉等于删功能。
  - **崩溃续跑职责**：`cursor_sequence` 提供「中断后从上次位置继续」的锚点，非严格路径是「一次性提交 + 统一轮询」，没有续跑依据。
- 因此本版**保留**严格引擎，并把上述分工写进代码注释。不做「控制检查点下沉到公共路径」的改造：那要动生产实际走的默认复制路径，收益只是少一个开关，风险是把两条路径的回归全打乱。

### ⑤ 展示层：上游内部标识一律不外泄

- **红线**：「页面不得体现后端代码名词」同样覆盖**上游服务的内部标识**。
- 真机报错原文带 `nd.svcuserres.s`（内网服务名）、`CheckSafeBoxAccessToken`（RPC 方法名）、`/userres/v1/file/rename`（接口路径）、`code=xxx`（业务码）——这些都是内部契约，用户看不懂也不该看到。
- 现在统一经 `utils.scrub_upstream_internals()` 清洗，并覆盖到三条会直接上屏的链路：改名失败原因标签、改名接口的错误提示、同步状态里那行「首个改名错误」。原始文本仍完整保留在数据库里供排查。

### ⑥ 回归

- 新增 `tests/test_v2112_rename_transient_fault.py`（15 项）锁定瞬时故障四类契约：不误判鉴权 / 显式打标 / 不计熔断且退回待处理 / 文案不泄漏上游标识。
- 新增 `tests/test_v2112_identify_batch_coverage.py`（20 项）锁定识别批次覆盖与轮转公平性。
- 改写 `tests/test_v100_natural_sort.py` 为「顺序 = 网盘返回顺序」，并补翻页去重与「顺序参数单一真源」两条契约。
- 全量回归 `1448 passed / 1 skipped / 0 failed`。

---

## v2.1.11 (2026-11-23)

> 本版把镜像模块的两个结构性病根一次拔掉。**根因一：状态口径「四套并行无权威」**——`last_status` / `last_pipeline_json` / `batch_status` / `_mirror_lock.busy` 四个来源各说各话，进度条显示的数字和文字描述经常对不上；**根因二：操作逻辑「同名不同义 + 有按钮无效果」**——「清理无效」有三个语义重叠的按钮，各自定义径、是否联网、是否物理删除都不一样，用户点之前根本预判不出会发生什么。
>
> 本版按用户口径落地：**① 状态一处定义、一处展示**；**② 三个清理动作合并成一个端点**（`scope` 区分范围 + `dry_run` 先预览 + `rule_id` 过滤）；**③ 批次四按钮按真实状态禁用并给真实反馈**；**④ 问题诊断计数补齐所有失败态**；**⑤ 5 种「跳过」在 UI 上改成不同词**。
>
> 另按需求 1 新增 **B 库被手动清空后的端到端重整流程**（`/api/mirror/restructure`）——四层状态一次性归位，**清理动作不联动镜像同步**，重建完全交给下一次定时镜像同步任务自然开始。回滚 `IMAGE_TAG=v2.1.10`。
>
> **发版实体**：feature commit `9860303` · release commit `d8253d5` · tag `v2.1.11` → `d8253d5` · CI run `45132661331`（tag）+ `45132656814`（main）**双绿** · Release id `455113592`（[Ya-TG v2.1.11](https://github.com/Abson2/ya-tg/releases/tag/v2.1.11)）· asset id `782015056`（`Ya-TG-2.1.11.zip`，1661196 字节，顶层 `ya-tg/`，238 文件）· 镜像 `abson2/ya-tg:v2.1.11`（amd64，75205654 字节）· 全量 `1414 passed / 0 failed`。

### ① 状态与进度：一处定义、一处展示（消除「四套并行无权威」）

- **病根**：`last_status`（英文枚举串）、`last_pipeline_json`（快照 JSON）、`batch_status`（批次状态）、`_mirror_lock.busy`（闸门占用）四套状态源各自渲染，进度条和文字描述经常自相矛盾。
- **修法一：后端出唯一口径**。`/api/mirror/status` 现在返回两个互不重叠的结构：
  - `state {code,label,running,stage,stage_label,owner,result}` —— 状态**只有一处定义**，`label` 是后端算好的中文；
  - `progress {percent,done,total,unit,label,running,stage,stage_label,owner}` —— 进度**只有一处定义**，`label` 是可直接上屏的一句话。
  - 前端**不再自己拼数字**，进度条渲染 `progress.label`、状态标签渲染 `state.label`，两处同源。
- **修法二：拆掉同名字段漂移**。快照里 `total_files` 此前在不同帧塞过两种完全不同的东西（复制任务数 / 扫描文件数）——同一字段名两种口径，前端只能靠猜。现在改为互不重叠的 `copy_tasks`（复制任务数，分子分母同口径，进度条用它）与 `scan_files`（B 库扫描文件数，入库口径，只做展示）；**输入端保留 `total_files` 兼容别名**，既有调用与回归测试都不破坏。老快照仍带 `total_files`，读侧保留兼容回退，升级后历史快照不退化显示空进度。
- **修法三：补部数口径**。用户口径里「部」才是主单位（`max_works_per_run` 按部、分享/推送按 TMDB 作品去重按部），此前部数只存在于 `last_message` 文本里，前端拿不到。新增 `works_total` / `works_done`。
- **修法四：定时路径与手动路径同口径**。此前定时镜像只在整轮结束时写一帧快照，且 `copied/renamed` 硬编码 0——页面看定时同步时进度条全程停在「复制 0 项」，与手动同步表现完全不同（同一套 UI 两套口径）。现在定时路径补齐中间帧（复制 → 改名 → 入库识别 → 收尾），并在门禁拦截/异常路径也写终态帧（此前那条分支不写终态 → 进度条永远停在「入库识别中」，页面看着像还在跑，实际早就结束了）。
- **修法五：状态列中文标签**。此前页面把 `MirrorMedia.status` / `MirrorDir.status` / `MirrorTask.status` 的英文码（synced / failed / missing / pending / unknown…）直接渲染到表格里，违反「页面不得体现后端代码名词」。现由后端统一出 `status_label`（已同步 / 同步失败 / 有阻断项 / 待同步 / 待创建 / 跳过本序列…），前端只渲染标签。

### ② 清理动作合并成一个端点（消除「同名不同义 + 有按钮无效果」）

- **病根**：管理页有「清理无效映射」「清空已清理映射」「清理无效影视映射」三个语义重叠的按钮，各自的口径、是否联网、是否物理删除都不同——用户点之前无法预判会发生什么。
- **修法一：统一端点 `POST /api/mirror/cleanup`**，入参 `MirrorCleanupInput{scope, dry_run, rule_id, ids}`：
  - `scope=file` 清理失效的文件映射（只读核对 B 库，重置为待同步，**保留 A 库锚点**，不删行）；
  - `scope=dir` 清理失效的目录映射（置为「待重建」，不删行，下轮同步自动重建）；
  - `scope=pruned` 彻底移除「已清理待重建」的僵尸目录行；
  - `scope=media` 清理无效影视映射行（只读核对 B 库，整部已无文件的行才处理）；
  - `scope=all` 文件段 + 目录段一起清（老端点原语义）。
  - 通用参数：`dry_run=true` 只返回预览清单不写库；`rule_id` 限定镜像规则（0 = 当前生效规则）；`ids` 限定只处理这些行。
- **修法二：老端点一个不删**。`/api/mirror/mappings/prune`、`/api/mirror/mappings/clear-pruned`、`/api/mirror/media/clear-invalid` 全部保留为薄封装转发到统一端点——**端点不删，只是实现换了地方**。新增守卫用例 `test_backend_prune_endpoint_still_exists` 锁死这条。
- **修法三：确认文案按 scope 分化**。此前三个按钮共用一段「只会被重置为待同步」的话术，但其中两个实际是**物理删行**——用户点之前看到的描述与真实后果不一致。现在每个 scope 有各自的后果说明（重置 / 重建 / 物理移除分别说清），并先跑 `dry_run` 预览再执行。
- **修法四：`[pruned]` 行可勾选重建**。此前「已清理待重建」的目录行只能整批清空，不能定向重建；现在可勾选后直接调 `/mirror/retry/dirs` 定向重建，不必等下一轮同步。

### ③ 批次四按钮：按真实状态禁用 + 给真实反馈 + 补 skip 恢复路径

- **病根**：「有按钮无效果」——无论后端有没有真的执行，前端都无条件弹「批次指令已下发」。
- **修法一**：后端 `request_control()` 返回 `applied`（这条指令到底有没有生效）+ `reason`（没生效的原因），前端据此给**真实反馈**（成功 / 「未生效」+ 原因），不再假装成功。
- **修法二**：四个按钮按 `batchInfo.status` 真实禁用（暂停/跳过/取消仅运行中可用，恢复仅暂停中/取消中可用）。
- **修法三：补 skip 的恢复路径**（`reopen_skipped`）。严格顺序引擎的 skip 此前是**不可逆终态**——桶内成员一旦落 `skipped`，就再也不会被本批次重新拾取，用户点错一次「跳过当前」，这批文件就永远不在本轮被复制，界面上也没有任何提示。现在可把被跳过的任务改回待处理，下次同步重新拾取。
- **修法四：恢复 resume 的撤销语义**。`resume` 在 running 状态下同样会清掉**尚未被消费的一次性指令**（skip / cancel / pause）——指令在任务边界才消费，在此之前一直挂着，用户可以反悔。v2.1.11 改造中一度把清理挪到「仅 paused/cancelling」分支，导致 running 下的 resume 变成空操作、用户无法撤销误点的跳过，此处已恢复并有回归用例锁死。

### ④ 问题诊断：计数补齐所有失败态 + 渲染真实清单

- **计数补齐**：此前「问题诊断」的折叠头只算 4 项，页面「同步状态」里显示「失败任务 3」但折叠头写「无待处理项」，用户根本不知道该不该点进去。现在补齐所有失败/待处理态（文件失败、复制中、状态待确认、可重试、改名失败、任务失败/待确认/跳过/取消、无效映射、未映射目录）。
- **清单渲染**：新增两张表——`tasks[]`（复制任务清单）与 `invalid_media[]`（无效影视映射清单），状态列用后端中文标签。
- **折叠组独立**：三处折叠组此前共用同一个 `mirrorDiagOpen`，展开一个会收起另一个——用户刚展开「问题诊断」又发现「清单」被关掉了。现在各用独立 v-model。

### ⑤ 命名：5 种「跳过」在 UI 上改成不同词

此前「跳过」在页面里有 5 种完全不同的含义，却都叫「已跳过」，用户以为是同一件事。现在各说各的：

| 含义 | 旧 | 新 |
|---|---|---|
| 英文名解析被用户标记忽略 | 已忽略解析 | **忽略翻译** |
| 改名时已达标 / 无中文而跳过 | 已达标跳过 / 无中文跳过 | **改名跳过(已达标) / 改名跳过(无中文)** |
| 严格顺序引擎跳过本序列 | 已跳过 | **跳过本序列** |
| 投递环节被跳过 | 已跳过 | **已跳过投递** |

### ⑥ 需求 1：B 库被用户手动清空后的端到端重整（`/api/mirror/restructure`）

- **用户场景（原话）**：「当资源库扫描时发现：B 库或个别子目录被清空时，应该如何清理现有日志、流程、关联任务、映射等，重新梳理下流程，重点是镜像同步、资源库、分享中心等推送、分享任务等（重新镜像同步任务执行不联动，仍然等镜像同步任务开始，场景是用户手动清理了存量文件，准备重新整理）」。
- **★ 硬红线：清理动作不联动镜像同步**。绝不调用 `sync_rule`、绝不启动任何镜像任务、绝不碰 A 库。重建完全交给下一次定时镜像同步任务自然开始。
- **四层处理**（每层只归档/归零，**不物理删除**——历史行与执行记录必须保留）：
  1. **镜像映射层**：`MirrorFile` 重置为待同步并**保留 A 库锚点**（`file_name` / `source_file_id` / `fingerprint`）——下轮同步靠它判断「这个文件还没复制过」，清了就变成永远复制不回来；`MirrorMedia` 状态归零；`MirrorDir` 置为「待重建」并打 `[pruned]` 标记。
  2. **镜像任务层**：本规则下未终结的复制任务全部终态化（置 cancelled），避免旧任务被轮询领走后指向已不存在的 B 库文件。
  3. **资源库层**：命中的 `Resource` 行**归档**（`clean_state='cleaned'`），推送队列行同样归档并终态化，分享态归零——归档行不出现在资源库面板、不再被识别、不再被推送，但历史可查。
  4. **分享中心层**：未终结的分享任务置为已取消，当前有效分享记录作废（保留历史行）——避免下一轮推送复用一个已失效的分享链接。
  5. **日志层**：镜像规则的 `last_status` / `last_message` / `last_pipeline_json` 归零，进度条与状态标签回到「尚未同步」，不再显示上一轮的陈旧结果。
- **参数**：`scope=library`（整个 B 库被清空，默认）/ `scope=dir`（只有个别子目录被清空，按 A 库目录 ID 圈定）/ `dry_run=true`（只出预览清单，不写库）。批次运行中/暂停中一律 **409 拒绝**（用户点错了会毁掉正在进行的同步）。
- **关联口径必须精确，不能靠作品名猜**：
  - 资源库行 ↔ 文件映射行用 **B 库文件 ID**（`Resource.file_id == MirrorFile.target_file_id`）——不能用作品名，`MirrorMedia.work_key` 是「A 库目录名」归一化、`work_group_key(resource)` 是「B 库资源名」归一化，两套口径，名字对不上时会漏掉整部作品（实测踩过）。
  - 分享中心行 ↔ 资源库行用 `work_group_key(resource)`——分享任务本来就是从资源行建出来的，这套键在分享中心内部自洽。
- **配套：归档机制**。`Resource` / `QueueItem` 新增 `clean_state` / `cleaned_at` / `clean_reason` 三列；清理类操作一律**归档不物理删除**（红线），历史行与执行记录必须保留。
- **配套：归档唯一键闭环**。新增 `backend/app/archive.py` 集中实现 `find_resource_by_file_id` / `find_queue_item`，命中归档行时**复活复用**（避免 `UNIQUE constraint failed: resources.file_id` 让整批扫描崩掉）。

### 测试与门禁

- **新增 `tests/test_v211_b_library_restructure.py`（10 项）**：四层重置生效、不删行、**绝不触发同步**、批次运行中拒绝、`scope=dir` 只动该目录、`scope=dir` 必须带 ids、非法 scope 拒绝、`dry_run` 不改数据、归档后重建复用同一行不触发唯一键冲突、归档行对业务查询不可见。
- **★ 修复一个结构性缺陷：归档过滤漏掉 `count()` / `exists()` / 子查询**。归档过滤此前只检查 statement **顶层**的 from 子句；而 `Query.count()` 走 `_legacy_from_self()` 把查询包成匿名子查询，真正的 `resources` 表在**里层** → 归档行照样被算进 count。实测 `db.query(Resource).count()` 返回 2（应为 1），而 `.all()` 返回 1（正确）——**同一张表两个口径**。修法：把过滤改为「递归下钻 + 自内向外逐层打补丁」（`visitors.iterate` 找全部 Select → 判定该层是否引用目标表且未打补丁 → 每轮只处理「内层已收敛」的那一层 → `replacement_traverse` 替换 → 循环至收敛）。已用 15 项行为探针全通过验证（count / all / scalar / exists 子查询 / in 子查询 / order+limit / join 计数 / filter 精确 / 幂等不叠加 / `include_archived()` 旁路 / 非归档表不受影响）。
- **同步被新契约推翻的旧断言**（共 8 个文件）：①`test_v098` 清理端点断言改为统一端点（老端点后端仍在）；②`test_v100` 的 resume 语义恢复「running 下也清指令」；③`test_v216` 跳过措辞改为「已跳过投递」；④`test_v217` 统计卡标题改为「忽略翻译」；⑤`test_v088` 改名跳过措辞改为「改名跳过(已达标)/改名跳过(无中文)」；⑥`test_v089_mapping_prune` 补「老端点仍在」守卫；⑦`test_v089_no_deadlock` 补「统一端点持锁 / 老端点不持锁」归属守卫；⑧`test_v098_mirror_progress` 进度断言改为 v2.1.11 唯一口径（`counts.synced` / `progress.percent` / `progress.label`）。
- **全量**：`1409 passed / 0 failed`（本版新增 10 项）。
- **版本号六处一致升级到 v2.1.11**（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`），版本断言测试 `test_v141`（5 处）/ `test_v143`（3 处）/ `test_v144`（5 处）同步。
- **文档**：新增 `docs/B库清空重整流程.md`——九章流程文档（四层处理明细表、关联口径表、scope 用法、重建路径 8 步、代码索引）。

---

## v2.1.10 (2026-11-23)

> 本版把「镜像一轮任务」的口径彻底理顺，并修掉真机上 **20 部影视镜像复制成功、资源库里却一条都没有**的根因。四条主线：**① 流水线互斥串行**（上一轮没跑完，下一轮定时任务不启动）；**② 光鸭 160「假失败」幂等收敛**（文件其实早已改名成功，过程与展示不得自相矛盾）；**③ 改名门禁收敛到作品级**（一部剧的假失败不得拖垮同轮 19 部健康作品）；**④ 资源库识别与展示改用「映射回 A 库」的正确剧名与影视号，并锁定电影/剧集类型**。回滚 `IMAGE_TAG=v2.1.9`。
>
> **发版实体**：release commit `8f359f0` · tag `v2.1.10` → `8f359f0d316` · CI run `45112731805`（tag）+ `45112728308`（main）**双绿** · Release id `454990013`（[Ya-TG v2.1.10](https://github.com/Abson2/ya-tg/releases/tag/v2.1.10)）· asset id `781540396`（`Ya-TG-2.1.10.zip`，1611449 字节，顶层 `ya-tg/`，233 文件）· 全量 `1403 passed / 0 failed`。

### ① 流水线互斥串行：一轮 = 复制 → 改名 → 翻译 → 识别 → 入库（用户口径）

- **用户口径（原话）**：「镜像复制、改名、翻译，若第一轮时间内的任务没有跑完，第二轮的任务就不启动，直到上一轮任务完全结束，才按照新的时间定时启动新一轮的任务，避免任务冲突」；「准确的说应该是：复制、改名、翻译、识别直到入库到资源库才算第一轮任务完结」。
- **根因**：此前镜像轮次与定时扫描轮次**各跑各的**。定时扫描（扫描入库 → 识别 → 推送）此前**完全没有锁**——它一边按旧名入库，镜像轮次一边改 B 库文件名，于是「资源库里名字对不上 / 这轮看不到」成为常态；更糟的是两条链路会并发碰同一批文件。
- **修法**：新增等待式闸门 `_TimedMirrorLock.acquire_async(owner, timeout)`——**等待而不是并发**，用 `asyncio.sleep(1.0)` 轮询（**不冻结事件循环**），FIFO 票据保证先到先得，`info()["waiting"]` 如实暴露等待数，超时放弃本轮（不丢轮次，下一轮再来），stale 持有者可被接管。
- **接入入口**：定时镜像、定时扫描、后台改名复查、复制任务轮询——**四个入口全部纳入同一把闸门**。手动端点 `_mirror_guard()` 保持 409 明确拒绝（用户主动点的时候要立刻知道「有任务在跑」，而不是排队）。
- **一轮的完结口径**：本版的入库链路（`扫描 → 映射回填 → 识别 → 入库`）与镜像链路（`复制 → 改名`）**串成一条**，「入库到资源库」才算这一轮完结。

### ② 光鸭 code=160「假失败」幂等收敛（真实缺陷：文件早已改名成功，却报失败并露出矛盾状态）

- **根因（真机取证）**：63 条 code=160 集中在大唐双龙传（25）/ 大军师司马懿（22）/ 大唐迷雾（16）。160 的语义是**目标名已存在**，与 code=127（瞬时限流）是**两回事**：127 该退避重试，160 **重试无用**，只能幂等收敛。此前二者被混为一谈。
- **语义二分**：① 同一 fileId 已经是该名 → 改名**早已生效**，幂等收敛为「已完成」；② 别的文件占了该名 → 真冲突，走冲突后缀重试。
- **展示与过程**：160 的错误文案改为中性表述（「目标英文名已被占用（多为重复改名，系统会自动核对并重试）」），**不露 code 值**；收敛后清掉两个错误位，不留「已完成却仍带错误」的矛盾状态。127 保持「网盘请求过于频繁（已自动退避重试）」。
- **不退避**：160 不做退避重试（重试对「名字已存在」无意义，只会加剧风控）；127 仍按既定红线用「间隔 + 退避」根治，**不降并发到 1**。

### ③ 改名门禁收敛到作品级（真实缺陷：1 部剧的假失败让 20 部全没入库）

- **根因（真机诊断）**：20 部影视镜像复制成功、英文名齐全，但 `resources` 表命中全为 0。v2.1.0 的「改名硬门禁」是 `rename_failed = bool(rn.errors) or int(rn.failed) > 0`——**任一文件改名失败即整轮跳过入库 → 识别 → 推送**；触发点就是「大军师司马懿」那 1 个 code=160 假失败，于是 1 部剧的 1 个假失败拖累了 20 部。
- **修法**：整轮拦截默认关闭（`RENAME_GATE_BLOCK_WHOLE_ROUND = False`，一行可回退旧口径）；「英文名没改对不推群/频道」这条原意改由**推送侧的作品级闸门**兜底——只拦改名未完成的那几部作品，其余作品照常入库识别推送。
- **诊断可见**：受影响作品清单来自后端统计（`failed_works`），不是前端猜；镜像规则状态与消息里如实显示「N 部作品改名未完成（作品名…）」。

### ④ 资源库识别与展示改用「映射回 A 库」的剧名与影视号 + 电影/剧集类型锁定（用户口径）

- **用户口径（原话）**：「资源库识别和展示都是要用映射的A库正确的影视名和tmdb影视号（包含手动修正的输入窗口展示等），别用映射后的B库等名称等可能会识别不出来」；「电影、电视剧要做判断识别，以免相同影号的影视识别串了」。
- **根因**：B 库改过名——单集名是英文译名、影视主目录带 `·` 标记。资源库拿这些名字去 TMDB 搜，**几乎必然零命中**，用户看到的就是「资源库里识别不出来」。
- **修法一：新增 A 库映射字段**（`resources` 表加 5 列，老库自动 ALTER 补齐）：`source_title`（A 库正确作品名，保留年份、去掉 `{tmdb-}` 标记）、`source_name`（A 库原文件名）、`source_tmdb_id`（A 库影视号）、`source_media_type`（类型）、`source_category`（A 库分类目录链）。关联链是 `Resource.file_id == MirrorFile.target_file_id`（B 库 fileId 一一对应）→ `MirrorFile.media_id` → `MirrorMedia`。
- **修法二：识别线索改口径**（`utils.source_query_hint`）：文件名用 **A 库原名**（季集线索从中解析）；目录线索 = B 库目录链 + **A 库分类目录链** + **A 库作品名置于末尾**（`parse_media_name` 取路径链里最后一个非季目录段作作品名，放末尾即可让作品名用 A 库口径）；影视号用 A 库映射的号。**没有 A 库映射时行为与改造前完全一致**。
- **修法三：类型锁定防串台（核心）**：TMDB 的 **movie / tv 是两套完全独立的 ID 命名空间**，同一个数字在两个空间里是完全不同的作品（`movie/283995` =《银河护卫队2》，`tv/283995` = 印度剧《Indrani》）。A 库的 `{tmdb-135646}` 标记**只有数字没有类型**，直接喂给识别会跨命名空间试探 → 电影被认成同名剧集。故：
  - `tmdb.identify()` 新增 `forced_tmdb_id` / `forced_type`：**ID 匹配阶段锁定该命名空间**（只查一种类型，404 就当没有，**绝不换类型试探**）；**名称搜索阶段同样锁定**（此前只锁了 ID 阶段，名称阶段落到「双路搜索」分支——那是串台的第二个入口，现已一并堵住）。
  - 类型判定三级：**A 库文件身份（`MirrorFile.identity` 的第二段，同步时按 A 库原文件名 + A 库完整路径判定，已含季集号/分类目录/名称关键词）→ A 库分类目录链（「电影/剧集」等词）→ 作品自身类型字段**。**判不出就留空，绝不猜**——猜错类型会把作品整个认错（比不认更糟）。
- **修法四：回填接入全链路**：镜像后管线、定时扫描、资源库刷新三条路径都是「扫描入库 → **回填映射** → 识别」的顺序（顺序错了识别仍用旧线索）；另有启动时一次性回填老库存量 + 每 10 分钟补一次新入库未匹配上映射的行（幂等，只补空映射）。回填用**单条 JOIN 一次取齐**，不做逐行 N+1 查询；只在主库侧 `flush`，跨会话场景由调用方提交。
- **修法五：展示层同步**（含**手动修正的输入窗口**）：作品聚合的标题与类型改用 A 库口径（识别成功的 TMDB 正名优先）；手动修正窗口的搜索词**优先预填 A 库正确剧名**、类型**优先用 A 库映射的类型**，并在窗口里展示「原库剧名 · 影视号 · 电影/剧集」——**只给中性文案，不露任何后端字段名**。
- **四处识别入口统一**：批量识别、单资源自动识别、`/api/tmdb/candidates/{rid}`（手动匹配窗口候选）、`/api/resources/identify-all` 全部走 A 库线索；其中**手动与 force 走绕过缓存的路径**（红线：force 才重解析）。识别缓存的 key 同步纳入影视号与类型，避免不同号/类型互相污染。

### 测试与门禁

- **新增 `tests/test_v220a_source_mapping.py`（26 项）**：模型与迁移列齐全；回填取 A 库作品名（去标记留年份）/原文件名/影视号/类型；类型三级判定（identity → 分类目录 → media_type）与**判不出留空不猜**；回填幂等与无匹配不动；识别线索用 A 库口径、无映射时退回原行为；**类型锁定绝不跨命名空间**（锁 movie 时 tv 命名空间一次都没被查）、404 不换类型试探、A 库影视号覆盖目录里解析出的号、名称阶段同锁、无映射时保持旧行为；四个识别入口统一 + 手动/force 绕过缓存 + 缓存 key 含号与类型；回填接在识别之前；启动即回填老库存量；展示用 A 库口径且回传映射字段；前端预填与窗口展示 A 库剧名/影视号且不露后端字段名。
- **新增 `tests/test_v220_rename_name_exists.py`（14 项）**：160 与 127 严格分开、160 不退避重试、127 仍退避、160 收敛为完成且清两个错误位、真冲突走 pending_visible、6 连 160 不触发熔断、批量列目录 ≤2 次、准备阶段幂等闸、完成行不留残留错误、改名状态一致性迁移、门禁作品级静态守卫、`failed_works` 统计。
- **新增 `tests/test_v220_pipeline_serial.py`（17 项）**：闸门互斥、下一轮绝不与上一轮并发、等待中的轮次不丢、等待不冻结事件循环、FIFO、超时放弃、`info()["waiting"]`、stale 接管、四个定时入口静态守卫、闸门对象同一性、手动端点仍 409、作品级推送闸门仍拦得住未翻译作品。
- **反证**：三条关键断言逐条做了反证——①撤掉名称阶段的类型锁定 → 「名称搜索阶段必须锁 tv」用例变红；②类型判定改回「恒 movie」→ 5 个回填/展示用例变红；③批量识别入口改回直接用 B 库文件名调 `tmdb.identify` → 入口守卫用例变红。恢复后全绿——不是假绿门禁。
- **同步被新契约推翻的旧断言**：①`test_v210`/`test_v086`/`test_v089` 的改名门禁断言从「整轮拦截」改为「作品级门禁 + 整轮拦截默认关闭」；②`test_v100` 的复制任务轮询假锁补上 `acquire`/`release`（该 job 现在自己也持闸门）；③`test_v089` 的互斥锁守卫适配等待式闸门（`acquire(blocking=False, owner=…)` + `acquire_async`）；④`test_v071`/`test_v219` 的 `fake_identify` 替身签名补上 `forced_tmdb_id` / `forced_type`（替身签名必须与真实函数一致）。
- **A 库映射回填函数放在 `main.py` 而非 `mirror.py`**：`mirror.py` 是红线模块，其内不允许出现 `db.flush()`（会重新引入跨 await 写事务，见 `test_v089`）；回填是纯同步 DB 操作、不跨 await，放在 `main.py` 侧安全。类型判定与影视号解析仍复用 `mirror` 的同一口径（`identity_tmdb` / `source_media_type` / `tmdb_tag_id`），两处不重复实现。
- **全量**：`1403 passed / 0 failed`（本版新增 57 项：26 + 14 + 17）。
- **版本号六处一致升级到 v2.1.10**（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`），版本断言测试 `test_v141`（5 处）/ `test_v143`（3 处）/ `test_v144`（5 处）同步。

---

## v2.1.9 (2026-11-23)

> **本版为合并发布**：v2.1.8 原定内容（Telegram 阅读量报表口径修正 + 定时采集，#241 补强）从未单独发版、也没有对应的版本标签，已整体并入本版。下面「v2.1.8 原定内容」小节是本版的一部分，不是另一个已发布的版本。

**三个真机报障的系统性修复**：本版修的都是用户真机上真实存在的故障，不是预防性加固。三条主线各自独立、互不耦合：**① TMDB 限流被当成「识别失败」永久放弃**（1656 个资源）；**② 分享中心小时窗口永不迁移 + 分类时段死区**（0-8 点全天封死、19 个分类挤在凌晨）；**③ 镜像复制撞光鸭风控后整批失败、且整轮调度被带崩**（196 个 failed、89 个 pending 卡死、任务看似停摆）。回滚 `IMAGE_TAG=v2.1.7`。

### ① TMDB 限流不再写死「识别失败」（真实缺陷：1656 个资源被永久放弃）

- **根因（真机取证）**：资源库 3714 条里 `identified` 344 / `failed` 1656 / `unidentified` 1714，而 **1656 个 failed 的 `identify_note` 100% 是限流文案**。识别循环此前用 `except Exception` 把限流与真失败一视同仁，一律写 `identify_status="failed"`——而待识别集合本来就含 `"failed"`，于是每次重试都立刻再撞限流再写 failed，**等于永久放弃重试**；页面同时把这些资源显示成「识别失败」，把可恢复的瞬时状态误报成不可恢复的结论。
- **修法一：新增独立状态 `rate_limited`（前端显示「待重试」）**：限流是**可恢复的瞬时状态**，不是「这个资源识别不出来」。新状态加入待识别集合 → 下一轮有额度时自动重选；前端识别状态标签与筛选下拉同步补「待重试」，**只出现中文标签、不露后端状态码**。
- **修法二：分帧排队（发请求前先看配额，不撞墙）**：新增 `tmdb.rate_limit_wait_seconds()`——滑动窗口调用数 + 最小调用间隔双约束，取较严者算出「还要等多久」。识别循环每发一个请求前先查：等 ≤3 秒就等；**超过 3 秒直接中止本轮**（`IDENTIFY_RATE_LIMIT_WAIT_MAX`），剩余资源保持原状、下一轮再来。中止是关键——继续跑只会把后面所有资源也写成限流。
- **修法三：一次性回滚迁移**：线上那 1656 个被误标的行按 `identify_note` 文案判据（`已被限流` / `调用过于频繁` / `rate limit` / `too many requests`）回滚为「待重试」；**真失败（无候选 / 404 / 其它异常）一律不动**。判据基于文案而非状态，所以只救得回限流误标那一批。迁移用 `AppConfig` 标记保证**只跑一次**。
- **口径不变**：真失败仍然是 `failed`；限流耗尽只是**中止本轮**、绝不把整批打成失败。

### ② 小时窗口迁移判定写错 + 分类时段死区（真实缺陷：0-8 点全天封死）

- **根因一（真机取证）**：线上库的 `sc_hour_windows` 只有**一行** 8-24（段长 16 小时）。迁移的 pristine 判定要求「段长 == 1 小时」→ 对这一行恒为 False → **永远不迁移**，0-8 点全天封死。铁证：当日 `push_sent` 只有 3 条，时间全是 UTC 00:00-00:01（= 北京 08:00-08:01）——**8 点才开工，8 点前零产出**。
- **修法一：pristine 改为按形态判定**：所有行未绑定分类 + 配额为 0（用户没手工配过），且每行的 `(start_hour, end_hour)` 都命中「系统曾分配过的形态」——v2.1.1 的 16 段整点模板（段长 1 小时）+ v2.1.2 之后的 `SYSTEM_ASSIGNED_WINDOWS`（12 段高峰 / (8,24) / (0,8) / 全天窗口）。再加**幂等保护**：已铺满 0-24 且已是 2 小时粒度 → 不重写。**实测**：单行 8-24 → 重建为 12 段 0-24、覆盖完整；二次迁移返回 False。
- **根因二（真机取证）**：分类时段分配的溢出池只有 3 个夜间段 → **19 个分类挤在 0-8 点**（用户报 17 个，量级一致），白天 9 段各只占 1 个分类。致命后果：全局总闸一旦封死 0-8，这 19 个分类（恐怖/科幻/悬疑/犯罪等）**配置上彻底死掉、永不出货**；12-16 黄金段只有 2 个分类覆盖。
- **修法二：溢出池改为全部可用段**：溢出分类按段序**循环复用全部可用段**（白天段同样参与），优先保证「每段至少一个分类」不空转；热门分类仍拿白天段、3 个冷门仍拿夜间段（用户口径「热门白天、冷门夜间」不变）。**实测对比**：0-8 分类数 19 → **8**；12-16 覆盖 2 → **6**；每段 2-3 个分类；覆盖 0-24 无空洞。
- **修法三：存量排期自动迁移**：`_ensure_schedules` 此前只在 3 个 API 端点触发（`adopt-ai-all` / `apply-defaults` / `GET category-schedules`），**启动与调度路径不跑** → 线上存量排期永远不会自动收敛。新增 `_migrate_category_windows()` 挂在 `ensure_defaults()`（每轮调度都调）上，**只重排已存在行**的时段归属。
  - **分工写死**（v2.1.9 全量门禁抓到的真实副作用）：`_ensure_schedules` 是「补齐 + 回填」语义，会为尚未存在的分类**新建启用行**；若直接挂到 `ensure_defaults`，① 新库每个分类被限死在 2 小时窗口内 → `plan_engine` 整轮 items 归零；② 端点侧再插同一 `category_key` 撞 UNIQUE 约束。**排期行「存在与否」是用户侧语义**（页面上能逐行编辑），系统只重排、不替用户造行。新迁移函数因此不新建行、不改上限、不动用户手工行（`window_auto=False` 与非系统时段形态一律跳过）。
  - **调用顺序陷阱**：必须排在**分类字典种子之后**——`_category_preference` 从 `SCCategory` 读偏好，字典没种下时 `windows` 为空 → 全部退化成全天窗口 (0,24)，反而把「每分类 2 小时颗粒度」的口径破坏掉（已实测踩过）。
- **旧口径断言的更新说明**：`test_v212` / `test_v216` 原先断言「溢出分类必须落在夜间段」——那是 v2.1.6 的**实现副产品**，恰是本轮要修的病根。断言改为守住真正要守的红线：**不得退化成全天窗口 0-24 + 每分类恒 2 小时颗粒度**，并新增「溢出不得全堆 0-8」「12-16 黄金段至少 3 个溢出分类覆盖」。

### ③ 镜像复制撞光鸭风控后整批失败 + 整轮调度被带崩（真实缺陷：196 failed / 89 pending 卡死）

- **根因一（真机取证）**：`mirror_files` 4408 行中 `synced` 4123 / `failed` 196 / `pending` 89，而 **196 个 failed 的 error 100% 是 `/userres/v1/file/copy_file` 失败 code=127「操作过于频繁」**。失败集中在 6 部长剧（包青天 50、吸血鬼日记 44、书剑情侠柳三变 33、刁蛮公主 33、中国刑侦一号案 23、绝命毒师 13），**每部在同一秒批量建失败行**（包青天 50 个在 0.07 秒内）——典型的批量请求瞬时打满风控。根因不是网盘容量或目录问题，是批量复制撞光鸭**写接口**风控，而复制代码**没有像改名那样做 127 退避**：改名路径 `_rename_one_with_backoff` 早有完整指数退避（1/2/4/8/8 秒），复制路径（常规批量 / strict 批量 / 定向重试三处）一律直接写 failed、**整批 50 个文件瞬间全标 failed 且永不重试**。
- **修法一：`_copy_file_with_backoff`** —— 与改名路径同口径：仅对 127 重试，指数退避 1/2/4/8/8 秒（上限 8 秒防单窗口阻塞过久），真实失败立即返回不重试。**三处 copy_file 调用点全部接入**（此前只有改名路径有这层保护——该红线没落到 copy_file）。
- **修法二：限流耗尽标 `pending` 而不是 `failed`**：限流是瞬时状态，下一轮有额度就该再试；只有真失败才写 `failed`。这直接解决 89 条卡在 pending 的存量。
- **修法三：作品级异常隔离（整轮不再崩，`last_run` 必更新）**：`sync_rule` 的作品主循环**整段没有任何 try/except**（唯一的一个在靠后位置）→ 任何一步抛异常都会让 `sync_rule` 直接抛出 → `rule.last_run = utcnow()`（在循环外）**永不执行** → 看起来像**定时任务停摆**（真机：规则 interval=120 分钟，last_run 停在 9.5 小时前），后续作品全不处理，上一轮遗留的 pending 永远卡住。修法：作品循环整体包 try/except，**单部失败只跳过这一部**（`db.rollback()` + 记 `work_errors` 计数 + `last_message` 回显「异常跳过 N 部」），整轮继续跑完并正常落 `last_run`。
- **修法四：待重试作品优先于轮转游标**：新增 `_works_with_pending_files()` 按 `MirrorFile.status ∈ RETRYABLE_FILE_STATUS` 归集所属作品键，这些作品**无条件**排进本轮优先队列，不受 `max_works_per_run` 与 `works_cursor` 限制（与 A 类缺集补丁批次同口径，不占部数预算）——不再等游标转到它。
- **口径不变**：仍按既定红线用「间隔 + 退避」根治 code=127，**不降并发到 1**；批间 idle 维持 2.0 秒。

### 本版顺带修掉的两处自身缺陷（门禁抓出）

- **`batch` 变量先读后写（v2.1.9 引入，全量门禁抓到）**：待重试优先逻辑最初写在切批之前 → `batch` 尚未赋值就被读取 → `UnboundLocalError` → **整轮直接崩**，反而制造出本版要修的「整轮停摆」症状。已把该逻辑移到切批之后，并加 AST 级断言「`batch` 在赋值前不得被读取」。
- **`_upgrade_hour_windows` 形态判定漏掉 1 小时整点段**：改按形态判定后，v2.1.1 的 16 段整点模板（每段 `(h, h+1)`）不在 `SYSTEM_ASSIGNED_WINDOWS` 里 → 老库模板被误判成「用户手工配过」→ 永不迁移（真实回归）。已把「段长 1 小时」补回系统形态判定。

### 测试与门禁

- **新增 `tests/test_v219_rate_limit_window_mirror_fixes.py`（26 项）**：覆盖限流判别（类型 + 文案兜底、真失败不误判）、限流 → `rate_limited` 且**中止本轮**（后续资源状态不被污染）、`identify_all` 端点同口径、分帧排队（配额不足时**零请求**发出）、一次性回滚迁移（只救限流误标 / 真失败不动 / 只跑一次）、单行 8-24 → 12 段 0-24 的迁移与幂等、用户手工行不被迁移、分类时段分布均衡（0-8 ≤ 8 / 12-16 ≥ 6 / 无全天窗口）、迁移只重排不新建且不动用户手工行、`_copy_file_with_backoff` 的 127 退避序列 1/2/4/8/8 与上限、真失败不重试、三处 copy_file 调用点全部接入退避、作品循环异常隔离（AST 级）、`batch` 赋值顺序守卫、待重试作品归集、前端「待重试」中文标签与不露后端状态码。
- **反证**：六条关键断言逐条做了反证——把代码改回缺陷版本（限流写死 failed / pristine 改回「段长==1 小时」/ 溢出池改回夜间 3 段 / copy_file 改回直调 / 撤掉作品循环 try-except / 待重试逻辑移回切批之前），确认对应用例**真的变红**，恢复后全绿——不是假绿门禁。其中「溢出池改回夜间 3 段」的反证精确复现了线上症状：**0-8 点分类数 19**（与真机一致）。
- **修掉 v2.1.8 遗留的三处门禁假红**：①三个用例依赖 pytest 的 `tmp_path` fixture，沙箱下 pytest 在系统临时根建 `pytest-of-<user>` 目录与既有目录撞 EEXIST → PermissionError 直接 ERROR（与被测行为无关）——按项目内既有约定改用 `tempfile.mkdtemp(dir="/tmp")` 自建临时目录；②容器可写性用例用 `entry.split("chown")[1][:80]` 取片段，而**注释里**也出现 "chown" 字样 → 取到注释片段假红——改为按命令行判定；③版本断言同步到 v2.1.9。
- **全量**：`1345 passed / 1 skipped / 0 failed`（修复前为 `1326 passed / 16 failed / 3 errors`）。
- **发版实体**：commit `fe3987a`，tag `v2.1.9`，CI run `45099848758`（tag）+ `45099845700`（main）双绿，Release id `454918512`，源码包 asset `781218607`（`Ya-TG-2.1.9.zip`，1569957 字节，顶层 `ya-tg/`，230 文件）。**本版为合并发布**：v2.1.8 原定内容并入本版段内的 `### v2.1.8 原定内容` 子小节，Release body 与本地 `scripts/changelog_for_release.py` 生成结果**逐字节一致**（22427 字节）。
- **版本号六处一致升级到 v2.1.9**（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`；`require-directory@2.1.1` 第三方依赖未被误改），版本断言测试 `test_v141_rate_limit_backoff.py`（5 处）/ `test_v143_bot_poll_no_write_lock.py`（3 处）/ `test_v144_budget_drain_fix.py`（5 处）同步。

---

---

### v2.1.8 原定内容（2026-11-23 · 未单独发版，已并入 v2.1.9）

**Telegram 阅读量报表口径修正 + 定时采集（#241 补强）**：v2.1.7 把阅读量功能整体交付了，但**趋势这条主线当时是断的**——本版发现并修掉 3 处真实的数据口径缺陷、补上 1 处功能缺口、堵掉 1 处会冻结整个进程的隐患。回滚 `IMAGE_TAG=v2.1.7`。

- **#241 按天分桶的日期归属错误（真实缺陷：折线图读不出趋势）**：`trend_report()` 遍历快照行做按天分桶时，用的是 `_sh_now()`（**当前日期**）而不是各行自己的 `collected_at`。一次查询覆盖多天窗口时，**所有快照的消息数全被归到同一根柱子**（最后一天），而增量维度却按各自的快照时间分散在各天——**两条口径对不上**，折线图上「每天有多少条消息」永远是错的。修法：每行按自身快照时间（转上海时区）归桶。
- **#241 推送目标的消息数按快照数虚高（真实缺陷）**：目标维度聚合遍历的是**快照行**，而 `messages += 1` 是逐快照累加——同一条消息每轮采集都会再落一份快照，于是「各推送目标表现」的消息数**随采集轮数线性虚高**（采了 5 轮就显示 5 条）。修法：按 `(chat_id, kind, message_id)` 去重后计数（累计值仍取最新快照）。
- **#241 最近采集明细重复列出同一消息（真实缺陷）**：`recent_items()` 的文档写着「每条消息取最新一条快照」，实现却只是按时间倒序 `limit` 截断——消息少时整页都是同一条消息的历次快照。修法：按消息去重只保留最新快照，去重**之后**再受 limit 约束。
- **#241 定时采集（真实缺口：趋势的前提）**：阅读量是**累计值**，趋势必须靠相邻快照求差。只靠页面上的「立即采集」按钮，首次采集没有前值 → 不计增量 → **趋势图永远只有一个数据点**，「每日新增阅读」这类口径根本无法成立。本版新增按间隔自动采集：新增配置键 `tg_stats_collect_interval_hours`（0 = 关闭，仅手动；上限 168 小时）、新增 `due_for_collect()` 到点判定（看**最近一次采集记录的开始时间**，失败也算「试过了」，否则失败间隔会一直重试把接口打满）、新增 APScheduler 任务 `tg_stats_collect`（固定 10 分钟 tick 唤醒，实际是否采集按配置的间隔判断——**间隔改了下一轮就生效**，因为固定 tick + 查 DB 的做法不把间隔写死在调度器里）。管理页新增「自动采集间隔」配置项，并在就绪状态条上如实显示当前采集方式（「每 N 小时自动采集一次」/「仅手动采集」）。
- **#241 堵掉会冻结整个进程的隐患（真实隐患）**：采集过程有 6 处**同步 `db.commit()`**，而 SQLite 只有单写者、`busy_timeout=30000`——一旦碰上写锁竞争，这句同步 commit 会在**事件循环线程**里干等最长 30 秒，整个进程的所有 HTTP 请求都被冻住（六轮死锁教训明令禁止的场景）。修法：新增 `collect_once_threaded()` 入口，在**工作线程 + 独立事件循环**里跑完整轮采集（`asyncio.run()`），后台 job 与手动采集端点**都**走这个入口（端点走 `asyncio.to_thread`）。**实测验证**：把 `Session.commit` 换成慢版模拟写锁等待后，未隔离时采集窗口内事件循环心跳 **0 个**（完全冻结），隔离后 **20 个**（正常）——这条写成了会失败的断言。
- **#241 顺带清理的死代码**：`tg_stats_service.py` 里 `MTProtoStop` 类被**重复定义 3 次**（Python 同名重复定义后者覆盖前者），`_delta_map()` 的 `prev` 变量赋值后从未使用。一并清除。
- **#241 定时采集的会话跨线程复用（真实隐患：Session 不是线程安全对象）**：定时采集最初写成「在 async job 里 `with SessionLocal() as db:` 建会话，再把这个会话丢给工作线程用」——SQLAlchemy Session **不是线程安全对象**，跨线程复用同一实例是隐患，且与项目里 `_bot_poll_in_thread` / `_reap_stale_mirror_tasks_in_thread` / `_run_share_center_v2_cycle_in_thread` 一贯的「**会话在线程内创建**」做法不一致。本版把采集体抽成 `_tg_stats_collect_in_thread()`：**会话在**工作线程内**创建**，事件循环线程只负责加锁与 `to_thread`，全程零 SQLite 锁等待。已写成会失败的断言（job 函数体内出现 `SessionLocal()` 即红）。
- **#241 只读状态查询的写盘副作用（真实缺陷）**：`tg_stats.status()` 是纯读接口，但它经 `_session_dir()` 顺带 `mkdir` ——「看一眼是否已登录」会在服务器上凭空造出 `./data/tg_session` 目录，测试也会在仓库里留垃圾目录。本版拆成 `_session_dir()`（**只算路径，不建目录**）与 `_ensure_session_dir()`（**登录 / 建客户端时才建**），只读路径彻底无副作用。
- **#241 容器里会话目录建不出来 → 登录功能静默失败（真实缺陷：真机必现）**：容器主进程经 `gosu yatg` 以 UID 10001 运行，而 `/app` 属主是 root——Dockerfile 当时只 `mkdir/chown` 了 `/app/db` 与 `/app/logs`，**没有 `/app/data`**。于是运行期 `mkdir /app/data/tg_session` 抛 `PermissionError`，而 `_ensure_session_dir()` 里的 `except Exception: pass` **把异常吞掉** → 目录建不出来，函数仍返回那个路径 → Telethon 写 session 文件失败 → **页面永远显示「未就绪」且不报任何错**。本版三处一起修：①Dockerfile 增加 `mkdir -p /app/data` 并纳入 chown；②`docker-entrypoint.sh` 启动时 `mkdir -p /app/data` 并 chown 给 yatg（覆盖存量容器）；③两个 compose 文件挂出 `./data:/app/data`，容器重建 / 升级不必重新走验证码登录。已写成会失败的断言。
- **#241 门禁失效修复（真实缺陷：远端改动引入）**：`tests/test_v0912_bot_search_donate.py` 把 README 的打赏金额硬编码成「花了80大洋购买token」，而 README 里的金额已随作者续费改成 270 → 该用例必然失败。根因是**断言钉死了具体数字**而非结构。修法：改为正则断言「有打赏说明且金额已填」（`花了\d+大洋购买token`）——作者改金额不再打红门禁，但金额缺失仍会红（已反证）。
- **#241 凭据入库防线（安全红线）**：Telegram 会话文件 `.session` 承载 MTProto 登录态，**等同账号凭据**。v2.1.7 引入该能力时 `.gitignore` 并未排除它——一旦有人用 `git add -A`（v1.5.1 曾踩过）或手工补加，账号即等于泄露进公开仓库。本版 `.gitignore` 补 `*.session` 与 `data/`，源码包过滤条件也补上 `.session` / `*.db*` / `.har`，并加会失败的断言同时检查「忽略规则存在」与「当前 git 索引里没有这类文件」。
- **#241 README 补齐部署说明（真实可用性缺口）**：v2.1.7 交付了阅读量功能，但 README 里 `telethon` / `MTProto` / `api_id` / `api_hash` **一个字都没有**——用户按 README 走完 5 步配置，完全不知道阅读量为什么用不了，也无从申请凭证。本版在 README 新增「阅读量统计怎么开启」小节：说明**为什么必须用 Telegram 用户账号而非 Bot**（Bot 接口不返回浏览量，这是平台能力边界）、my.telegram.org 申请 api_id/api_hash 的步骤、两步登录流程、以及三条用户最容易误解的口径（**阅读量是累计值、趋势靠相邻快照求差所以必须定期采集**；**群聊不提供浏览量，页面显示「不适用」而非 0**，频道与群分开统计；**读不到就如实标注「暂不可采集」，绝不用 0 冒充**）。同时明确 `telethon` 已内置在镜像里用户无需自行安装、会话文件等同账号凭据只落本地、以及未配置时不影响其它任何功能。
- **测试与门禁**：新增 `tests/test_v218_tg_stats_fixes.py`（**38 项**）——覆盖按天分桶的日期归属、目标消息数去重、明细去重与 limit 时序、频道与群分列、间隔配置键注册、到点判定的 5 种情形（从未采过 / 未到间隔 / 已到期 / 间隔为 0 / 失败也算试过）、job 注册与到点判断、线程隔离的**实测**（心跳计数 + 执行线程）与静态守卫（含「job 不得在事件循环线程建会话」这条新红线）、只读状态查询无写盘副作用、**容器里会话目录可写**（Dockerfile chown / entrypoint mkdir / compose 挂载三处一起守）、**凭据文件不入库**（`.gitignore` 规则 + 当前 git 索引实查）、前端间隔配置项与「页面不得出现后端字段名」红线、阅读量 loader 不混进主加载。**关键的几条修复都做了反证**：把代码改回缺陷版本，对应用例会真的变红（改回原样后恢复全绿）——不是假绿门禁。
- **版本号六处一致升级到 v2.1.8**（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`；`require-directory@2.1.1` 第三方依赖未被误改），版本断言测试 `test_v141_rate_limit_backoff.py`（5 处）/ `test_v143_bot_poll_no_write_lock.py`（3 处）/ `test_v144_budget_drain_fix.py`（5 处）同步。

---

## v2.1.7 (2026-11-23)

> **本版为合并发布**：v2.1.6 原定内容（#243 ~ #248）从未单独发版、也没有对应的版本标签，已整体并入本版。下面「v2.1.6 原定内容」小节是本版的一部分，不是另一个已发布的版本。

**Telegram 阅读量采集与趋势报表（分享中心新增「阅读量」子页）**：本版新增一个此前完全缺失的能力——已推送作品的**阅读量 / 转发 / 回应**数据采集与趋势分析。此前系统只能确认「消息发出去了」，看不到「有多少人看、有多少人转」。技术路线选的是 **MTProto 用户账号**而非 Bot API：Telegram 的 Bot API **根本没有消息浏览量字段**，只有 MTProto 的 `messages.GetHistory` 返回的消息对象才带 `views`（浏览量）/ `forwards`（转发）/ `reactions`（回应）。这意味着必须用一个**用户账号**登录才能采集，Bot 账号做不到——这是能力边界的硬约束，不是实现取舍。回滚 `IMAGE_TAG=v2.1.5`。

- **#241 三条不可越界口径（本版最需要写进文档的部分）**：
  - **① 群聊不暴露浏览量**：Telegram 只对**频道**帖计数，超级群（megagroup）的消息**没有浏览量**概念。强行把群当频道算会得出「0 浏览」的假数据——本版**不这么算**：采集器判定实体是否为频道时优先读 `megagroup` 属性（`False` 即频道，`True` 即群），群聊条目在页面上显示「**不适用**」而不是 0。目标聚合键用 `(chat_id, kind)` 复合键——同一个 id 既登记为频道又登记为群时**必须分列**，否则「群无浏览量」的口径会被「频道有浏览量」污染。
  - **② 阅读量是累计值**：Telegram 只给当前总数，从不给增量。直接拿两次快照的绝对值画折线会画出一堆直线（看起来「涨了 8000」其实是纹丝未动）。本版的「期间新增」一律由**相邻快照求差**得出：首条快照无前值则**不计入增量**（不假装从 0 开始涨），差值为负说明消息被删或计数回退，**夹到 0**而不是显示负数。
  - **③ 读不到就如实标记，绝不填 0**：消息被删、账号无权访问、消息号格式非法等情况下，本版在采集结果里写明**不可采集及原因**，页面对应显示「暂不可采集」并挂说明气泡。**任何情况下都不用 0 冒充「没有阅读量」**——0 与「读不到」是两件完全不同的事，混淆会直接让报表结论出错。
- **#241 采集客户端（`backend/app/tg_stats.py`）**：封装 Telethon 客户端，负责「把当前总数取回来」，不碰存储与报表。登录需 `api_id`（数字）+ `api_hash`（32 位十六进制）+ 手机号 + 验证码；**验证码一次性、绝不落库**，登录中间态只存模块内存（进程重启即失效，需重走两步登录）；session 以本地 `.session` 文件存放于可配置目录。客户端实例做模块级缓存并带**跨事件循环检测**（检测到 loop 变化即重建，避免旧 loop 上的连接失效）。依赖缺失（未装 telethon）时**降级为「依赖缺失」状态而非抛异常**，不拖累主链。
- **#241 采集与报表（`backend/app/tg_stats_service.py`）**：采集 job 只挑 `status=sent`、有 `telegram_message_id`、且 `sent_at` 落在回溯窗口内的队列项，按 `sent_at` **从老到新**排序采集（先补历史缺口），并受「单轮上限」护栏约束避免一次性打满 API。趋势报表按目标聚合、按作品聚合、产出「每日新增阅读」与「作品新增阅读榜」。采集任务的语义顺序被测试固化：**开关未开 → `disabled`**；开关已开但依赖缺失 → `dependency_missing`**；**任何情况下都不抛异常**。
- **#241 HTTP 接口（`backend/app/tg_stats_api.py`）**：10 个端点挂在 `/api/sc` 前缀下，走既有**管理会话鉴权**——就绪状态、配置读写、登录两步、退出登录、立即采集、趋势、明细、采集记录、AI 摘要。**响应字段名全部用中性展示词**（如 `reads_shown` / `reads_total` / `shares_total` / `reactions_total`），**不暴露任何后端字段名与状态枚举**（`views_available` / `queue_id` / `target_kind` 等一律不出现在接口契约与页面上）。
- **#241 存储**：新增 2 张表——消息级快照表（唯一约束 `queue_id + message_id + collected_at`，保证同一条消息同一时刻不重复落快照）与采集任务记录表（状态 / 扫描数 / 采集数 / 跳过数 / 回溯窗口 / 起止时间 / 错误）。**既有表一个没动，只增不改**。
- **#241 凭证存储**：新增 8 个凭证键（`tg_api_id` / `tg_api_hash` / `tg_phone` / `tg_session_dir` / `tg_stats_enabled` / `tg_stats_lookback_hours` / `tg_stats_max_per_run` / `tg_api_base`），走既有 **Fernet 加密 + 数据库存储**链路（`.env` 优先），密钥全部注册进 `runtime_config.DEFAULTS` 白名单——**新键未注册会被静默丢弃**，这是既有约定不是新增约束。凭证在页面上以密码框输入，保存后**立即清空页面状态**，明文不留在前端。
- **#241 前端：分享中心第 5 个子页「阅读量」**（原 4 个子页与 9 个 tab **一个不删**）：页面含就绪状态条、采集配置区、四数统计条（期间新增阅读 / 转发 / 回应 / 已统计消息数）、每日新增阅读折线、各推送目标表现、作品新增阅读榜、最近采集明细、采集记录。**口径在页面上的表达**：群聊目标显示「不适用」而非 0；不可采集的条目显示「暂不可采集」并挂原因说明；状态一律用中文标签，不露枚举名。
- **#241 辅助能力不得拖累主链**：阅读量数据加载走**独立 loader**，**不混进发布中心的整体加载流程**——采集功能出错、凭证未配、telethon 未装，都**绝不影响发布中心其余四个子页的正常使用**。子页采用**按需加载**（切到「阅读量」时才拉数据），首屏不承担采集开销。
- **#241 依赖**：新增 `telethon==1.44.0`（取保守 pin，非最新主版本，避免上游大版本变更带来的 API 漂移）。
- **#241 测试与门禁**：新增 `tests/test_v217_tg_read_stats.py`（**43 项**）覆盖——表结构与唯一约束、候选筛选（只取已发出且有消息号且在窗口内）、三条口径（频道有阅读量 / 群聊无 / 读不到如实标记）、快照落库时间戳一致、趋势求差（首条无增量、负差夹 0、群不进浏览量口径）、凭证加密不落库、状态接口不泄露明文、接口字段名为中性词、依赖缺失时主链不受影响；新增 `tests/test_v217_tg_read_stats_frontend.py`（**25 项**）覆盖——子页挂载、原 4 子页与 9 tab 零删减、**页面不得出现后端字段名**、群聊显示「不适用」不是 0、不可采集标记、期间新增口径命名、配置项齐全、凭证密码类型、保存后清空、登录两步、采集按钮、未就绪禁用、**阅读量端点不得混进主加载**、深色覆盖存在且位于浅色规则之后（同特异度后者胜出，顺序反了整条规则静默失效）、状态中文标签。**合计 68 项新增测试全绿**；连同既有测试，本版全量 **1282 passed / 0 failed**。
- **#241 本版顺带修掉的三处真实代码缺陷**：①频道判定原先用「类名字符串 == Channel」，对测试替身与未来 Telethon 版本改名都脆弱 → 改为**优先读 `megagroup` 属性**，其次 `broadcast`，都没有才判非频道；②消息号格式非法（如历史脏数据）时采集直接抛 `ValueError` → 改为捕获后**如实标记「编号格式无效，无法定位」**，不把异常抛到调用方；③目标聚合原先只用 `chat_id` 做键，会把同一 id 的频道与群**合并成一行** → 改为 `(chat_id, kind)` 复合键。
- **版本号六处一致升级到 v2.1.7**（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`；`require-directory@2.1.1` 第三方依赖未被误改），版本断言测试 `test_v141_rate_limit_backoff.py`（5 处）/ `test_v143_bot_poll_no_write_lock.py`（3 处）/ `test_v144_budget_drain_fix.py`（5 处）同步。

---

### v2.1.6 原定内容（2026-11-22 · 未单独发版，已并入 v2.1.7）

**发布总览卡片尺寸对齐 + 资源库按 TMDB 分类折叠 + 全局 UI 按分享中心风格重构（深色模式缺口根治）+ 发布规则与推送渠道按用户口径重做 + TMDB 跨类型串台根治 + 重复首推根治**：本版收敛六件事——①分享中心「发布总览」页同一行三张卡高度参差、KPI 六卡被压成「缩小版」（#243）；②资源库作品无法按 TMDB 官方分类归组查看（#244）；③全站 9 个页面各有各的容器/数据卡/空态/间距，且**深色模式下大面积失配**（#245）；④发布规则页的冲突处理是**死配置**、分类时间排期按周维度网格且部分分类**无任何建议**（采纳按钮置灰）、推送渠道展示错乱（#246）；⑤识别时把电影串成剧集（#247）；⑥同一作品被连续推送两次、每次还双发频道+群（#248）。回滚 `IMAGE_TAG=v2.1.5`。

- **#243 发布总览卡片尺寸对齐（`.sc-dash-three` 等高化）**：发布总览页三张并列卡此前显式 `align-items:start` → 每张卡**各自按内容高度收缩**，上下边缘参差不齐（趋势图固定 160px / 占比图 130px / 热门候选随行数变），用户看到的正是「尺寸与页面不符、比例失调」的观感。修法三层：①同行卡片改 `align-items:stretch` 等高；②卡片改纵向 flex（`.sc-dash-three>.sc-card{display:flex;flex-direction:column}`），卡头 `flex:none` 固定、趋势图区 / 占比图区 / 热门候选列表各自 `flex:1` 撑满剩余高度（「热门候选」列表垂直居中，「查看候选详情」按钮 `margin-top:auto` 贴卡片底部与三表行底部对齐）；③底部三表行的空态提示 `flex:1` + `place-items:center` 占满剩余高度。**反向守卫**：不得给 `el-table` 加 `flex:1`（el-table 依赖显式 height 才撑内部滚动区，强行 flex:1 会让短表格塌陷）——已写成会失败的断言。
- **#243 KPI 六卡不再压成「缩小版」**：`.sc-kpi-six .sc-kpi` 此前被压到 `padding:14px` / 图标 38px / 数字 21px，与页面其它卡片的视觉体量不一致。本版改为 `padding:16px;gap:11px;min-height:76px` / 图标 40px / 数字 24px，与基础 `.sc-kpi` 对齐（六列并排仍不换行，但不再做「缩小版」处理）。
- **#244 资源库按 TMDB 分类展示与折叠**：后端 `GET /api/library/series` 新增两个作品级字段——`primary_genre`（**主分类**：严格取 `Resource.genres` 列表的**第一个**，与分享中心 `share_center_v2._primary_category` 完全同口径，即使首项不在官方 genre 字典里，主分类仍是它，避免同一作品两处归类不同）与 `genre_names`（**全部分类**：只收 `tmdb.py::TMDB_GENRES` 27 项官方分类里的中文名，接口偶发的其它写法不入组，**不编造分类**）。前端资源库海报墙新增**分组视图 / 平铺视图双轨**：分组视图按主分类归组，分类头可单独折叠，支持「折叠所有 / 展开所有」一键切换，「未分类」永远排最后；平铺视图保留原有平铺形态。两种视图下的操作入口完全一致。
- **#245 全局 UI 按分享中心风格重构**：审计确认全站有 **5 套主体容器**（`.panel` / `.bot-card` / `.media-card` / `.method-card` / 裸 div）、**4 套数据卡**、**4 种空态写法**、**三套间距**，圆角从 10px 到 20px 各写各的。本版以分享中心 `.sc-card` 为唯一基准收敛：主体面板一律 `var(--yg-radius)` 圆角 + `var(--yg-surface)` 底 + `var(--yg-shadow)` 阴影 + `padding:20px 22px`；数据卡（`.auth-summary-item` / `.mini-stat` / `.cmd-item` / `.cstep` / `.method-card` / `.media-card`）统一走 `var(--yg-surface)` + `var(--yg-radius-sm)` + `var(--yg-shadow)`；空态统一为一套（`.empty` 基础态 + `.empty.big` 仅放大留白，`.empty-hint` 保留类名复用基础态口径）。**功能零删减**：9 个 tab 一个不删、所有按钮与操作入口保留、只改样式层。
- **#245 深色模式缺口根治（本次最大的一处修复）**：审计发现**分享中心 `.sc-*` 体系零条 `html.dark` 覆盖**——它作为旗舰页却是全站深色模式失配最严重的地方：卡片底色、徽标、标签、状态点全部写死浅色，切到深色主题后整页是浅底与不可读文字的组合。修法：**① 建立语义色 token 体系**（新增 7 组「底色 + 字色」成对 token：`--yg-tone-blue/green/amber/red/violet/teal/slate-bg|-fg`，浅色写在主 `:root`、深色写在 `html.dark`），把原先散落 **20+ 处**的硬编码浅色（`#eef0ff` / `#e7f8f0` / `#fff3e2` / `#fdecef` / `#f0ebff` / `#e6f7f7` 等）全部 token 化——**换主题只改一处**，且「浅底 + 深字」的成对关系在深色下自动翻转为「深底 + 亮字」，对比度不塌；**② 补齐 `.sc-*` 的结构性深色覆盖**（卡片容器、表格、次级导航、时段格、详情 KV、海报占位等）；**③ 补齐其余页面的带底色容器**（`.connect-hero` / `.credential-bar` / `.restrict-card` / `.device-panel` / `.match-path` / `.match-card` / `.step-head` / `.cstep b` / `.batch-control-row` / `.mirror-lock-tip` / `.login-screen` / `.card-check` 等）；**④ 修掉一处真实 bug**：`--yg-panel` 变量被 `.sc-week-cell` / `.sc-inline-detail` 引用却**从未定义**，那两处背景声明一直不生效，本次补上浅色与深色两套值。
- **#245 深色模式仍是附加层**：浅色默认样式**逐字不变**（`--yg-bg:#f5f6fb` 原样保留），删掉 `html.dark` 即回到原样；浅色兜底变量 `--yg-border` / `--yg-panel-soft` 从「深色段里的 `:root`」上移到主 `:root`，深色段只留覆盖值，消除语义混淆。
- **#246 冲突处理从死配置改为三档真实生效（真实缺陷修复）**：`sc_conflict_policy` 此前只有 `pause_normal` / `prefer_new` 两档且语义重复，**后端从头到尾没有消费过这个键**——存进配置对调度毫无影响，用户以为能控优先级其实不能。本版按用户口径改为三档**互斥且真实生效**：`prefer_release`（新上映优先，`release_date` 落在近 30 天上映窗口内的作品先发）/ `prefer_new`（新入库优先，`scanned_at` 最新的先发）/ `prefer_backlog`（存量排期优先，已排期更久的存量作品先发）。三档只决定**同一批次内的先后顺序**，不改变任何配额上限（上限仍由周期计划统一约束）。落地方式：新增 `_conflict_sort_key()` 排序键，`dispatch_ready_tasks()` 真实调用并按其排序出队；旧值（`pause_normal` 等）经 `_normalize_conflict_policy()` 归一化到新档位，非法值回落默认档——老库升级后无需手工改配置。
- **#246 分类时间排期默认时间表重做（真实缺陷修复：22-24 点整段零产出）**：默认时段此前有 **11 段（22 小时）**，22:00-24:00 是**空洞**——没有任何分类的排期窗口覆盖这一小时，而它恰是晚间黄金档，`plan_engine` 的分类过滤会把所有分类都筛掉 → **整个 22-24 点零产出**。本版把段池补齐为 **12 段 × 2 小时恰好铺满 0-24 互不重叠**（白天 9 段覆盖 6:00-24:00，夜间 3 段覆盖 0:00-6:00），并按用户口径改为「**热门分类排白天、冷门分类排夜间**」（取代 v2.1.2 的「第 1 名放 20-22 黄金档」口径）。另修两处连带缺陷：①**兜底窗口不得与静默区间重叠**——此前兜底用全天窗口 0-24，静默开启（如 0-7）时它必然覆盖静默区间，等于「一键恢复默认」把分类排到永远推不出去的小时；②**每个分类都必须拿到 2 小时颗粒度的时段**——此前段用完后直接退化为全天窗口，27 个分类里 15 个的时段是「00:00-24:00」，既不是 2 小时颗粒度，又让长尾分类全天与热门分类抢同一批小时；改为冷门**循环复用夜间段**，每个分类拿到的都是实打实的 2 小时段。
- **#246 分类推荐时段从周维度网格改为单一时间段（真实缺陷修复：采纳按钮部分置灰）**：档位偏好与 AI 建议此前各占一列，且 AI 建议是**按周维度**的网格；用户反馈「采纳操作有的按钮是灰色」。根因有两层：①**「有没有建议」被用起点数值真伪判定**——夜间段 `00:00-02:00` 的起点是 `0`（合法值），用 `assert suggest_start` / `!suggest_start` 判定会把这类建议**误判成无建议**并置灰按钮；②**部分分类根本没有建议**。本版改为：①只推荐**单一时间段**（2 小时颗粒度），去掉周维度列；②**每个分类都必有建议**——实测历史优先，无实测时用「习惯基线」兜底；③来源用独立标记 `suggest_source` 判定（`history` / `habit` / 空），**不用起点数值真伪**；④兜底来源必须标 `habit`（通用作息基线），**绝不冒充实测历史**；⑤采纳按钮只在「完全没有建议」时置灰。
- **#246 推送渠道展示格式纠正（真实缺陷修复：频道被当成群）**：`channels` 表把频道登记为 `kind='channel'`，但推送清单项的 `target_type` 全部写成 `group`——旧实现按 `target_type` 判定，**把频道误判成群**。本版改为**以 `Channel.kind` 为准**（清单项写错时不再误判），真实群名/频道名取自 Bot 发现台账（`DiscoveredChat.title`），标识优先取 `@用户名`、无则回退 id；展示格式统一为「**群：名称（群id或用户名）**」「**频道：名称（频道id或用户名）**」，`route:group:xxx` 这类内部占位名不再露出。
- **#246 批量操作改为按勾选生效**：一键恢复默认 / 批量采纳 AI 建议 / 保存三类批量操作**全部按勾选分类生效**，请求体带 `category_keys`；语义为「未勾选 = 全选」或「全勾选 = 全部」。同时按用户口径下线两个无效功能：分类后的**复制按钮**、**「按偏好分配时间段」**按钮；分类级「每小时上限 / 日上限」退出调度判定（改由周期计划的 `category_hour_max` / `category_day_max` 统一约束），但**保存排期时不清零库中原值**（不携带即保留）。
- **#246 发布规则页布局**：周期计划管理卡片只在「基础规则」tab 常驻，分类时间排期 tab 不再重复露出；「上新即时推送」与「周期计划管理」两张卡片改为**单列竖排**对齐，分类排期表独占整行。
- **#247 TMDB 跨类型串台根治（真实缺陷修复：电影被识别成剧集）**：TMDB 的 `movie` / `tv` 是**两套完全独立的 ID 命名空间**，同一个数字在两个空间里是完全不同的作品——`movie/283995` 是《银河护卫队2》(2017)，`tv/283995` 是印度剧《Indrani》(2022, 265 集)。旧实现的 `detail_by_id_any()` 是「每个类型 try detail … except Exception: continue」——**首选 movie 那次调用若抛任何异常（限流 / 网络超时 / HTTP 5xx），异常被静默吞掉后自动回退到 `tv/283995`**，命中 Indrani 并以「剧集」写死。真机证据：同一资源 11-21 曾被识别成「书剑恩仇录」、12:25 重扫变 Indrani，识别结果反复漂移，而容器内复跑同一输入完全正确（说明是瞬态失败，非必然错误）。本版引入 `TmdbNotFound` 异常并确立新语义：**①只有 HTTP 404**（该类型命名空间里没这个 ID）才允许换另一种类型继续试；**②限流 / 网络 / HTTP 5xx 等瞬态失败一律在同一类型上重试**，重试仍失败则**向上抛**，宁可本次识别失败也**绝不换类型**——不能把电影串成剧集写进库。另：`identify()` 在 `type_hint` 明确（`movie`/`tv`）时**完全锁死类型**，连 404 也不换（该命名空间里确实没有 → 本次不识别）；仅类型未知（老标记不带类型）时才允许换类型试。
- **#248 重复首推根治（真实缺陷修复：泰迪熊2 被连续推送两次）**：「泰迪熊2」（resource id=23 / `work:泰迪熊2` / TMDB 214756）在 2026-11-22 被**真实推送两次**——每次都在频道和群各发一条，共 4 条消息（`audit_logs` 的 `push_sent` 两批：11:06:33/11:06:58 → 消息 514 频道、200 群；12:26:33/12:26:58 → 消息 515 频道、201 群）；`push_queue` 全表仅 2 行（resource_id=23，created 11:06 / sent 12:26）→ **同一条队列被发了两遍**，不是两批独立推送。根因是「**指纹过敏 + 队列复活**」两级缺陷叠加：①`sync_library_versions()` 的版本指纹 = `sha256(file_id:size:utime)`，**utime 抖动即指纹变**——12:25:26 定时扫描读到该文件 utime 从 1795345465 变成 1795345530（+65 秒）、size 完全不变，仍被判为「新版本」（指纹 55f429…），生成 v3；②`plan_engine` 的 dedup_key = `work_key:fingerprint:channel_id`，**指纹变即绕过去重**，重建 kind=first 任务（实测两批任务 265/266 基于版本 v2、267/268 基于版本 v3，四个不同 dedup_key）；③submit 入队时按 `(resource_id, channel_id)` 找到已 sent 的旧队列后**无条件重置** `status=pending` / `attempts=0` 再推 → 旧队列「复活」二次发送，且这一步恰好**绕过了 publisher 层的整剧去重保险**（`publisher.py` 每轮从 DB 实时重建 `sent_keys_by_channel[channel_id][work_key]`，队列被重置为 pending 后该行从映射中消失）。**这是系统性缺陷而非个例**——长江七号、逃学威龙3、陆小凤 1-6、道士下山等均有 4-6 条 first 任务。本版从三个层面同时封堵：①**治触发源**——版本指纹去掉 utime，只由 `file_id:size` 排序拼接（size 未变即不产生新版本，utime 抖动不再被当成内容变更）；②**dedup 去掉 fingerprint**——首推 dedup_key 改为 `work_key:channel_id:first`，**首推一次即锁**，并附历史兼容兜底查询（`work_key + chat_id + source_kind='first'`）拦住老格式键；③**治本——submit 幂等**——同 `(resource_id, channel_id)` 若已有 `sent` 记录则**直接跳过、不再重置**，任务置 `skipped` 并写一条 `SCPublishExecution(stage='submit', status='skipped')` 执行记录（页面显示「已跳过」，不暴露后端枚举名）。另把幂等检查**前移到建分享之前**——已投递过的作品不再白建一个光鸭分享链接（建链接是真实副作用：会在网盘多出一条分享记录），submit 阶段保留一次并发兜底重查。已投递行的 `attempts` 不清零、状态不回退。
- **测试与门禁**：新增 `tests/test_v216_dashboard_card_alignment.py`（9 项）锁定三卡等高、内容区撑满、底部按钮贴底、KPI 六卡不再是缩小版、以及「不得给 el-table 加 flex:1」的反向守卫；新增 `tests/test_v216_library_category_groups.py`（13 项）锁定后端 `primary_genre` / `genre_names` 契约（含「主分类严格取列表第一个，即使首项不是官方分类名」）与前端分组/折叠双视图；新增 `tests/test_v216_global_ui_refactor.py`（19 项）锁定语义色 token 体系（浅深两套齐全）、`--yg-panel` 真正被定义、硬编码浅色清零、主体容器统一到 `.sc-card` 基准、空态唯一化、分享中心深色覆盖存在、以及「9 个 tab + 分享中心 4 子页 + 危险操作二次确认 + 镜像批次控制」功能零回归；新增 `tests/test_v216_rule_page_and_channels.py`（38 项）按用户口径逐条固化——冲突三档定义/别名归一化/**真实排序**（三种策略各一个用例）、默认段池 2 小时颗粒度且**恰好铺满 0-24 无空洞**、热门白天冷门夜间、溢出分类不退化为全天窗口、静默避让、每分类必有建议且来源区分实测/习惯基线、批量操作按勾选生效、分类级上限退出调度、推送渠道以 `Channel.kind` 为准且名称取自发现台账、格式为「群：名称（id或用户名）」、前端勾选列/合并后推荐时间段列/下线复制与按偏好分配按钮；新增 `tests/test_v216_dedup_and_tmdb_namespace.py`（19 项）锁定 #248 与 #247 两组缺陷——指纹忽略 utime（size 不变则不生成新版本）、size 真变仍生成新版本、dedup 键不含指纹、utime 抖动/换指纹后不新建第二条 first 项、老格式 dedup 被兼容兜底拦住、submit 遇已 sent 队列则跳过且 `attempts` 不清零、**幂等检查前移后不再白建分享链接**、未投递资源照常 submitted、publisher 整剧去重保险不再被绕过（及其静态守卫），以及 TMDB 瞬态失败不得回退 tv、限流直接上抛、仅 404 允许换类型、`identify()` 类型锁定、unknown 类型仍可跨命名空间、前端 `skipped` 中文映射、`skipped` 不计入 unfinished。版本号六处一致升级到 v2.1.6（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`；`require-directory@2.1.1` 第三方依赖未被误改），版本断言测试 `test_v141_rate_limit_backoff.py`（5 处）/ `test_v143_bot_poll_no_write_lock.py`（3 处）/ `test_v144_budget_drain_fix.py`（5 处）同步。
- **门禁自身的两处假红修复**（静态复核发现，非产品缺陷）：① `test_built_css_keeps_stretch` 校验构建产物 CSS，但 `frontend/dist` 里是**上一版**的产物（其中 `.sc-dash-three` 正是 `align-items:start`），改源码未重新 build 就会假红——补 mtime 守卫（产物比源码旧则跳过），与 `test_v216_global_ui_refactor.py` 同款口径；② `test_frontend_group_actions_identical_to_flat` 的平铺视图结束边界原本依赖 `<!-- 作品视图 -->` 注释作锚点，而该注释已被 `_strip_comments` 剥除 → 边界恒退化为文件末尾（含整个 `<style>` 块），把「按钮被删了」这类真实回退稀释掉——改用代码内可见锚点 `v-if="showScanPanel"`，三个索引统一到同一坐标系，并在锚点失效时**显式失败**而非静默放宽边界。
- **测试环境缺陷根治（门禁可信度修复，非产品缺陷）**：`tests/conftest.py` 此前只删除测试库**主文件**、漏删 SQLite 的 `-wal` / `-shm` 旁文件，且所有测试共用同一个库路径。后果有两个：①孤立 WAL 被 SQLite 当成当前库的一部分 → 报 `database disk image is malformed` / `disk I/O error`，表现为大批量 ERROR + failed；②两个 pytest 进程并发时，后启动的会在导入期删掉前一个正在用的库，前一个随即崩库。**症状极具迷惑性——单跑某个文件完全正常、全量跑却大批量失败**，极易被误判成代码回归。v2.1.6 发版前实测踩中：全量报 `473 errors / 81 failed`；在 v2.1.5 基线 worktree 上跑同一命令，失败模式与数量几乎完全一致，据此判定为**既有测试环境缺陷**而非本轮回归。修法：①主库与 `-wal` / `-shm` / `-journal` **三件套一起删除**；②库文件名加**进程号**唯一化（`guangya_pytest_<pid>.db`），并发跑全量从此安全。修复后**连续两次全量 1214 passed / 0 failed**，与修复前同机同命令对比差异明确。

---

## v2.1.5 (2026-11-22)

**分享中心「缩小版」布局回归根治**：v2.1.4 发布后的真机反馈——「2.14 版本分享中心里面，除开总览整体页面是铺满了，其余页面均是缩小版，尺寸与页面不符，比例失调」。本版把发布规则 / 推送任务 / 分享管理三页的**宽度根因**彻底挖掉并修好，同时把「层叠顺序」这条隐性陷阱固化成可执行的门禁测试。回滚 `IMAGE_TAG=v2.1.4`。

- **根因一：满宽规则因 CSS 层叠顺序完全失效**：v2.1.4 为三页新增的满宽修饰类 `.sc-board-full{grid-template-columns:minmax(0,1fr)}` 定义在 **4516 行**，而它要覆盖的 `.sc-board{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px;align-items:start}` 定义在 **4576 行**——两者**同特异度**（都是单类选择器 0,1,0），**后定义者胜出** → 满宽规则被完全覆盖，三页仍旧被塞进两列 Grid 的半格子里，只占约 1/2 页宽。**总览页为什么正常**：它用 `.sc-dash{display:flex;flex-direction:column;gap:18px}` 直接挂在 `.sc-workspace` 下，**根本不经过 Grid**，因此不受这条规则影响——这也印证了根因定位正确（同一容器、同一 `.content` 上限、唯独经过 Grid 的三页被切半）。
- **根因二：发布规则页页内二次收缩**：发布规则页在半幅容器内**又套了一层** `.sc-rule-layout{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))}`（基础规则 / 周期计划并列）→ 每列实际只剩 **1/4 页宽**，卡片被压成「缩小版」，这就是用户看到的「尺寸与页面不符、比例失调」。分享管理页与推送任务页虽然页内是单栏（`.sc-share-layout,.sc-task-layout{display:block}`），但它们同样被 Grid 切半，表格列被迫挤在一起。
- **修法：把三页移出 Grid，与总览页平级**：不再靠「修饰类覆盖 Grid 列数」这种脆弱手法，而是**从结构上让三页不再经过任何 Grid 容器**——新增 `.sc-subpage{display:block;width:100%;min-width:0}`，三页（连同总览页）统一挂在 `.sc-workspace` 下、各自独占整行满宽；页内需要并排时由各页自己的内部容器负责（发布规则页保留 `.sc-rule-layout` 两列 + 排期表 `grid-column:1/-1` 整行，窄屏 `@media(max-width:1100px)` 降级单列）。同时把 `.sc-board` 本身从「默认两列 Grid」改为「默认单列满宽」，并**彻底删除 `.sc-board-full`**——它已无存在意义，留着只会诱导下一个人再挂回 Grid 重蹈覆辙。
- **层叠顺序陷阱固化为可执行门禁**：新增 `tests/test_v215_share_center_layout.py`，把这次的真机教训写成**会失败**的断言而不是注释——①三页必须挂在 `.sc-subpage` 下、不得再出现 `class="sc-board sc-board-full"`；②`.sc-subpage` 满宽定义存在、`.sc-board` 不得再含 `repeat(2`；③**层叠顺序守卫**：若将来有人重新引入 `.sc-board-full` 同特异度修饰类，断言会检查它是否定义在 `.sc-board` **之后**（或已提高特异度），否则直接判红；④**构建产物校验**：若 `frontend/dist` 存在，产出 CSS 中不得再出现 `sc-board-full`、`.sc-board` 不得仍是两列——这条守住「源码改对了但产物没同步」的缝隙。同时把 v2.1.4 三个测试文件（`test_v214_rule_page.py` / `test_v215_task_page.py` / `test_v216_share_manage_page.py`）里断言旧满宽实现的契约改为新口径。
- **测试编写口径修正（避免假红）**：新增的守卫测试第一版用 `r"\.sc-board-full[^{]*\{"` 匹配选择器，`[^{]*` 会一路吞过注释结束符直到撞上下一个 `{`，把源码注释里的历史根因说明**误判成选择器定义**而误报。已改为先剥除 `/* */` 与 `<!-- -->` 注释再匹配（`r"\.sc-board-full\s*\{"`），既消除假红，又让「将来真引入时仍能正确触发层叠顺序断言」这一意图保持有效。
- **版本与门禁**：版本号六处一致升级到 v2.1.5（`main.py` 的 `app` version + health `version`、`App.vue` 页脚、`package.json`、`package-lock.json` 顶层两处、`README.md`；`require-directory@2.1.1` 第三方依赖未被误改），版本断言测试 `test_v141_rate_limit_backoff.py`（5 处）/ `test_v143_bot_poll_no_write_lock.py`（3 处）/ `test_v144_budget_drain_fix.py`（5 处）同步。前端 build 通过（1450 modules）。

---

## v2.1.4 (2026-11-22)

**发布规则页重做 + 推送任务页与分享管理页排版与信息补全 + 镜像「清空待处理清单」永久拉黑根治**：按用户五组截图反馈一次性收敛分享中心三页的可读性与可操作性——「发布规则页右边留空较多、内容拥挤在左侧」「配置时间段默认值应该跟偏好档位推荐值一样」「AI 建议时间段要按周维度生成」「整个表按配置时间段自动排序」「启用静默时间后配置时间不能选静默内的时间」「推送任务页的 failed 标签用户看不懂」「增加推送渠道展示频道和群」「分享内容最前面和详情内页要展示 TMDB 海报」「分享管理页右边留空较多、也要加海报」，外加真机反馈的镜像事故——「清空待处理清单」后重新同步**永远不再翻译**。回滚 `IMAGE_TAG=v2.1.3`。

- **镜像「ignored」从永久拉黑改为「本轮跳过」（真机事故根治）**：用户 07:10 点过「清空待处理清单」，之后重新同步的 10 部作品全部 `english_source='ignored'`、永远没有英文名。根因链逐环核实：`main.mirror_clear_untranslated` 把英文名为空的作品批量置 `ignored` → `mirror._resolve_english_title` 对 `ignored` **直接短路**（`force=False` 时 `return "", "ignored"`，TMDB / AI / 拼音三级兜底全部跳过）→ `english_title` 永远为空 → `push_gate` 的「单文件名称已翻译为英文」门禁永远不通过 → **该作品永远进不了推送队列**。而所有自动路径（立即同步 / 定时镜像 / 后台改名复查 / 继续轮询）都 `force=False`，唯一解除路径是手动「重新解析英文名并改名」，等于把作品永久拉黑。修法：①`mirror.sync_rule` 新增 `has_new_source_file` 标记（A 库文件指纹未命中即置位），作品级检测到新文件时用 **Core UPDATE + 立即 commit** 解除 `ignored`（不污染 ORM 对象，避免 flush 时把读快照升级为写事务——这正是本模块反复出现 `database is locked` 的根因），并计入 `stats["unignored"]`。**`ignored` 的语义由此收敛为「本轮没有新内容时跳过解析」**，A 库一有新集就自动恢复解析。②`main.mirror_clear_untranslated` 补 `rule_id` 过滤（此前查全表 `MirrorMedia`，多规则场景会误清其它规则的作品）、规则缺失时返回 400、并返回 `note` 说明恢复路径。③`GET /api/mirror/status` 的 `counts.works_without_english` **改为排除 `ignored`**（此前不排除，用户清空后待处理清单已空、红字「待翻译作品」却仍显示旧数字，造成「清了没生效 / 翻译再也不会发生」的误解），另加 `counts.works_english_ignored` 透明计数。④前端「清空待处理清单」二次确认改为「**会发生什么 / 不会发生什么 / 怎么恢复**」三段，明说「A 库若出现新集会自动恢复解析」；**该按钮不再随清单为空自动消失**（此前清空后按钮隐藏，用户再也无法从界面手动恢复，只剩强制的 force 一条路），清单为空时改为禁用；新增「已忽略解析」统计卡与橙色提示条，明确「不会被永久拉黑」。
- **发布规则页满宽 + 内部两列布局**：发布规则 / 推送任务 / 分享管理三页此前**各自是 `.sc-board`（两列 Grid）的直接子元素**（用 `v-show` 互斥显示）→ 同一时刻只有一个可见 → 只占半幅 → PC 端右侧大片留白、内容挤在左侧。这是三页**共同的根因**，本版统一修掉：新增 `.sc-board-full{grid-template-columns:minmax(0,1fr)}` 让三页各自跨满整行；发布规则页内部再按「基础规则 + 周期计划」两列并列、分类排期表独占整行。
- **配置时间段默认值 = 偏好档位推荐值（修复「保存全部冻结偏好跟踪」）**：`api_upsert_category_schedule` 此前**无条件**置 `row.window_auto = False`，而前端「保存全部」会逐行 POST **所有**行（含用户根本没碰过的行）→ 点一次保存，全表都变成「用户手工设定」→ 此后「按偏好分配时段」对所有行永久失效 → 配置时段与偏好推荐值从此脱钩。修法：只有当提交的时段**确实不等于**偏好推荐值时才判定为用户手工设定。
- **系统托管判据改用「时段形态」**：`_is_system_managed_schedule` 此前判据是「上限恰为媒体类型默认档」，与 v2.1.2 的 `_is_untouched_schedule` 判据不一致，且**牵连上限**——用户把上限从 5/30 改成 3/15 时段就不该跟着偏好走。改为「`window_auto` 为真且 `(window_start, window_end)` 落在 `SYSTEM_ASSIGNED_WINDOWS` 内（12 段高峰 + 全天 0-24 + 昼夜两档 8-24/0-8）」：老库 ALTER 补 `window_auto` 时 DEFAULT 1 会让用户手工设的时段（如 21:00–23:00）也拿到 1，用「时段形态」这道闸精确覆盖该风险，且不牵连上限。
- **AI 建议时段改周维度（工作日/周末作息不同，单一小时窗口表达不了）**：`SCCategorySchedule` 新增 `ai_week_windows`（建议）与 `week_windows`（已采纳配置）两列（JSON，键为 ISO 星期 1=周一…7=周日）。建议由 `_ai_suggest_week_windows` 双来源生成并**逐日标注来源**：①**实测**（`source='history'`）——该分类在该星期几已发布任务的真实小时分布，取最密集连续 2 小时段；②**通用习惯**（`source='habit'`）——该星期几无真实样本时用国人观影作息基线兜底（工作日晚间黄金档为主，周末 20-22 + 10-12 + 14-16 双峰）。**采纳只认「实测」**：通用习惯是作息规律不是本分类的实测数据，采纳它等于把规律当结论写进配置；无任何实测时采纳端点返回「该分类暂无历史发布数据，无真实建议可采纳」，前端采纳按钮同步禁用。落库后 `plan_engine._sched_allows` 按当天 `isoweekday` 取 `week_windows` 当天值判定是否允许推送，无周维度配置时回退单时段 `window_start/window_end`（向后兼容）。
- **整表按配置时间段升序**：发布规则页排期表前端 `scPrefSortRows` 与后端 `api_category_schedules` 同步按 `window_start → window_end → 偏好排名 → 引用名` 排序，整表自动呈现为 0-2、2-4、4-6… 的时间序列。
- **静默区间与配置时段互斥**：`_quiet_window(cycle)` 取静默区间（未启用或首尾相同返回 None），`_window_overlaps_quiet` 把两个区间都展开成**小时集合**求交集，**天然支持跨午夜**（止 < 起）；配置时段本身**不支持跨午夜**（后端 `we = max(ws + 1, min(24, ...))` 夹逼）。前端「配置时间段」由数字输入改为下拉，落在静默区间的小时**不可选**（已选中的标红提示），后端保存时同样校验并拒绝重叠。**校验必须先于任何写库动作**——否则拒绝路径上残留的待提交行（session `autoflush=False`，后续查询看不到它）会在下一次提交时触发唯一约束冲突。
- **推送任务页：状态筛选全中文 + 推送渠道列 + 海报缩略图**：状态筛选此前直出内部枚举名（`failed` 等用户看不懂），改为走 `scTaskStatusLabel` 中文化（待发布 / 待推送 / 建链中 / 已提交 / 已领取 / 推送中 / 已成功 / 失败 / 已取消）；新增「推送渠道」列与频道/群筛选（频道名、群名取自 `Channel` 表，未登记的退化为 ID），后端新增 `_task_channel_info` 汇总；表格首列改「作品」列，含 **TMDB 海报缩略图**（`image.tmdb.org/t/p/w185`）+ 作品名 + 类型，详情抽屉内页展示大图（`w342`）。
- **分享管理页：海报缩略图 + 渠道 + 状态中文化**：后端 `api_share_records` 新增 `cover`（TMDB 海报相对路径，中性字段名）、`link_status_label`（链接状态中文标签）、`link_tone`（视觉态 ok / muted / warn / bad）、`channel_names` / `group_names` / `target_summary`（推送渠道可读汇总），并新增模块级 `LINK_STATUS_LABELS` / `LINK_STATUS_TONES` / `_link_status_label()` / `_link_tone()`；前端表格首列改「作品」列（含海报 + 作品名 + 类型·分类），分享详情弹窗加海报（`w342`）与「所属分类」「推送渠道」两行，链接状态列改用后端下发的中文标签 + 视觉态（页面不再出现 `link_state` 取值）。顺带补上 CSS 缺口：`.sc-dot-state` 此前只有 `published` / `failed` 两档，链接状态全部落回灰底灰字、「有效」与「疑似失效」在页面上看不出区别，本版补齐 `ok` / `muted` / `warn` / `bad` 四档。
- **中性展示字段与页面不外泄后端名词**：新增 `ref`（中性引用名）、`cover`（海报）、`link_label` / `link_status_label`（建链状态中文）、`target_summary`（渠道汇总）、`channel_names` / `group_names`（描述性字段）；页面模板区不得直出 `work_key` / `link_state` / `poster_path` / `chat_id` / `target_type` / `list_item_id` / `dedup_key`。
- **测试与门禁**：新增 `test_v214_rule_page.py`（28 项）锁定周维度建议的真实派生与习惯兜底、采纳只认真实样本、调度按当天星期取窗口、无周维度回退单时段、静默冲突的保存/周维度/采纳/跨午夜/关闭放行/列表标记、配置时段跟随偏好推荐、改上限仍跟随、手工行保护、老库 `window_auto=1` 手工行保护、「保存全部」不冻结偏好跟踪、列表按时间排序、偏好分配新建行按媒体类型上限，以及六条前端契约；新增 `test_v215_task_page.py`（12 项）锁定任务列表与详情的渠道返回、频道/群区分、海报解析与缺失回落、中性引用名，以及状态中文化 / 渠道列与筛选 / 表格与详情海报 / 满宽 / 不泄漏内部字段五条前端契约；新增 `test_v216_share_manage_page.py`（16 项）锁定分享记录的海报返回与缺失回落、六种链接状态的中文标签与视觉态、未知态回落、标签不含内部枚举、频道/群归类，以及作品列海报 / 详情海报 / 模板不泄漏内部字段 / 四档视觉态 CSS / 满宽五条前端契约；新增 `test_v217_mirror_ignored_recovery.py`（10 项）锁定 clear 端点按 `rule_id` 过滤不误清其它规则、返回恢复路径说明、**端到端真实调用 `sync_rule` 验证「新文件 → 解除 ignored」与「无新文件 → 保持 ignored」两个方向**、`_resolve_english_title` 的 ignored 短路兜底不变、counts 口径与清单对齐及已忽略计数，以及二次确认说明后果 / 按钮不再消失 / 已忽略计数展示三条前端契约。全量 pytest **1107 passed**，前端 build 通过。

---

## v2.1.3 (2026-11-22)

**推送门禁严格执行（黑豹2 事故） + 后台 job 双死锁根治 + 时间显示简化 + 资源库标签同步**：真机事故——「黑·豹·2 (2022) {tmdb-505642}」在**未取到英文名、未改名**的状态下被推送到频道与群聊；`_job_share_center`（5 秒周期）与 `process_queue`（60 秒周期）连续 24 小时报 `maximum number of running instances reached (1)`，队列停滞但容器 healthy；07:23 之后入库的 56 部作品集体没有英文名。用户结论：「这次不是设计口径，是真机事故——后台 job 双双死锁 + 英文名解析链路整体停摆。黑豹2 只是受害者。」本版把推送门禁收敛成**一处判定**、根治四层死锁，并修掉时间显示与资源库标签两处一致性缺陷。回滚 `IMAGE_TAG=v2.1.2`。

- **推送门禁五项，缺一不进队列**：新增 `backend/app/push_gate.py`，把「已获取 TMDB 海报 / 已获取影片资料 / 识别成功 / B 库影视主目录已按 `·` 约定整理 / 单文件名称已翻译为英文」收敛成**一处作品级判定**（`evaluate_push_gate`），由分享中心 v2 的 `dispatch_ready_tasks` 与旧链 `main._enqueue_ready` **共用同一套规则**——此前两条入队路径各写各的、且都不完整，v2 链完全不看这五项，任何缺项作品都能直接被推出去。判定粒度是**作品级**（推送粒度是「一部作品一条推送」）：前三项按「作品内存在一个已识别、且有海报、且有标题的成员」判定，后两项只对**镜像链路**作品（存在 `mirror_media` 记录）生效，非镜像链路作品不存在「影视目录 / 单文件改名」这回事，按前三项判定即可；网盘拒绝带 `·` 时的降级（`mirror_dir.status='created_fallback'`）视为已整理，不阻塞推送。门禁未过的任务**不建分享、不入队、不算失败**——保持 `planned` 并设 60 秒后重试，中文原因写进任务备注（页面不出现任何后端字段名）。
- **门禁与改名链路的闭环回边**：`_enqueue_ready` 门禁未过时直接不入队，而「单文件改名为英文」只有镜像改名 job 会做——改名完成后若不补这一跳，作品就永久停在门禁之外（漏推）。新增 `main._recheck_gated_push(db)`，由 `_job_rename_pending` 在改名完成后调用，把现已满足条件的作品重新入队；已入队的作品一律跳过（用户主动取消过的不该被重新推出去），`resource_decoupled_enabled` 开启时直接返回 0（分享中心 v2 自带按分钟重试，避免重复建任务造成重复推送）。函数整体 try/except 绝不抛异常（调用方 except 会把改名成功误报为失败）。
- **死锁四层根因与三道防线**：逐环验证源码后确认根因链——①分享中心周期有**两个驱动入口**（`main._job_share_center` 与 `publisher._process_queue_impl`），两者都在各自线程里 `asyncio.run` 同一轮 `run_cycle`，无单飞锁时并发写同一批任务（**重复 dispatch**）并互抢 SQLite 写锁；②`run_cycle` 前三步是同步写库、第四步 dispatch 里有网络 await；③单轮 dispatch **无任何时间预算**（一个建分享最坏 3 次重试 × 20s 超时 + 退避 ≈ 63s，limit=20 → 单轮 21 分钟），而 `_job_share_center` 周期只有 5 秒且 `max_instances=1` → 上一轮永不结束，每 5 秒都打那条日志；④`publisher._process_queue_impl` 在**主协程线程**做同步 `db.commit()`，撞上分享中心周期线程持有的写锁 → `busy_timeout=30s` **冻结整个 event loop** → APScheduler 所有 job 一起饿死 → 定时镜像 / 后台改名复查全部不执行。防线：**A 进程级单飞锁**（`_CYCLE_LOCK = threading.Lock()`，非阻塞获取，拿不到就返回 `skipped`，绝不让第二个入口排队等锁）；**B 单轮时间预算**（建分享 `asyncio.wait_for` 硬超时 45 秒 + 整轮墙钟预算 60 秒，超预算把剩余任务留给下一轮）；**C `building` 僵尸回收**（超过 600 秒仍卡在建链中的任务放回 `planned`——dispatch 的候选集不含 `building`，不放回就等于永久漏推；旧链有僵尸自愈，v2 链此前漏了）。
- **改名链路与镜像同步锁解耦**：真机上英文名解析停摆的直接原因是**改名与镜像复制抢同一把 `_mirror_lock`**——镜像同步（119 部作品的大轮次）长时间持锁 → `_job_rename_pending` 每 120 秒都 `acquire(blocking=False)` 失败直接 return → 07:23 后 56 部作品集体无英文名。而「复制」（动 A→B 文件流向）与「改名」（只改 B 库已有文件的名称）本就互不冲突，不该用同一把锁互相饿死。新增独立 `_rename_lock`，改名复查与镜像同步可并行，仍与「手动改名」互斥，非阻塞获取、抢不到就跳过本轮。
- **publisher 整轮队列处理挪到工作线程**：拆为 `_process_queue_in_thread`（工作线程 + 独立 Session + 独立事件循环）+ `_process_queue_core`（原实现体）+ `_process_queue_impl`（保留 async 契约的薄包装 `await asyncio.to_thread(...)`）——主协程零写库、零阻塞，与 `_run_share_center_v2_in_thread` / `_consume_resource_events_in_thread` 同款既定根治模式。另加 `SEND_ROUND_BUDGET_SECONDS=120` 单轮发送墙钟闸门（此前一轮 20 条 × (节流 + 建分享 + 发 TG) 可达数分钟，队列 worker 周期 30~60 秒 + `max_instances=1` 同样会永久 skipped）。
- **时间显示简化（消除「T01 未知字符」）**：分享中心、推送任务页、分享管理页的时间列原先显示 `2026-11-22T01:00:17.123456`——中间的 `T` 是用户完全看不懂的「未知字符」，带微秒与时区后缀还顶满列宽。后端新增 `_display_time`，统一输出 **`YYYY-MM-DD HH:mm:ss`（Asia/Shanghai 本地时间）**：SQLite 的 `DateTime(timezone=True)` 读回是 **naive UTC**，若直接 `isoformat()` 会让浏览器按本地时区解读而整体偏 8 小时，现在按 UTC 解读再转上海时区。前端新增 `fmtTime`（表格收敛到分钟精度，详情保留秒）与 `fmtDuration`（毫秒 → 人类可读），全部时间渲染点改走统一函数，「耗时(ms)」这类工程口径一并中文化。
- **资源库「已分享」与「已推送」标签同步**：真机现象是卡片上「已推」亮着、却没有「已分享」。根因：「已分享」只看 legacy `Resource.share_status`，而**分享中心 v2 建链从不回写该字段**——v2 建好的链接只落在 `sc_publish_tasks.share_url`。现在两个标签由**同一份真相**派生：已分享 = 任一成员有 `share_url` 或 v2 任务已建链（`active` + 有链接）；已推送 = 任一成员有实际发送记录（`sent_at` 非空）或 v2 任务已 `published`；已推送必然经过建链，故不再出现「已推但未分享」的矛盾组合。顺带把卡片上的链接状态从**暴露原始 `link_state` 值**（会出现「链接suspicious」这种内部码）改为中文（链接疑似失效 / 已失效 / 已清理 / 已退役 / 待人工），分享状态筛选下拉与卡片标签统一为「已分享 / 未分享」。
- **测试与门禁**：新增 `test_v213_push_gate.py`（26 项）锁定门禁五项逐项判定、非镜像链路放行后两项、黑豹2 回归、v2 dispatch 门禁未过保持 `planned` + 60 秒重试且不建分享、门禁通过正常建链提交、`building` 僵尸回收、单飞锁跳过语义、旧链 `_enqueue_ready` 拦截、`_recheck_gated_push` 补偿重入队与去重，以及六项静态守卫（门禁早于建分享 / 单飞锁非阻塞 / 硬超时与预算 / 改名锁与镜像锁分离 / publisher 线程化 / 门禁文案不含后端字段名）；新增 `test_v214_time_display.py`（10 项）锁定时间格式、naive UTC 解读、端点返回可读时间、前端统一格式化函数与全部时间列走该函数；新增 `test_v215_library_badge_sync.py`（9 项）锁定 v2 建链/推送标签同步、legacy 口径不回归、前端文案中文化。顺带修掉一条**墙钟依赖的假红**：`test_v212_peak_segment_windows.py::test_night_hour_plan_engine_not_blocked_by_quiet` 依赖真实上海小时（仅 UTC 16:00–23:00 成立），改为固定时钟后与运行时刻无关。全量 pytest **1041 passed**，前端 build 通过。

---

## v2.1.2 (2026-11-21)

**资源名去内部键前缀 + 分类时段改 12 段高峰独占 + 详情改隐藏式弹窗 + 无效任务/链接清理入口 + 批量采纳 AI 建议**：按用户五张截图反馈一次性收敛分享中心的可读性与可操作性——「资源名称多了 work: 前缀」「发布规则页排版有问题且默认分类时间配置要按 12 个分类均匀铺满 24 小时、观看多的分类排观影高峰」「推送任务/分享管理排版被详情面板挤压、详情要隐藏式弹窗、各加一个清理无效项的按钮」，外加追加的「分类时间排期要能批量采纳 AI 建议」。回滚 `IMAGE_TAG=v2.1.1`。

- **资源名称剥离内部聚合键**：新增 `_work_titles(db, work_keys)` 批量把作品聚合键翻译成可读标题，解析顺序为「`SCLibraryVersion.metadata_json.title`（资源库版本表登记的真实作品名，同键取最新版本）→ `work:` 剥前缀 → `tmdb:`/`file:` 回查 `Resource` 取 `media_title`→`share_dir_name`→`name`」，查不到时给「未知作品」中性占位。贯通总览三表（推送历史/队列/失败）、`GET /sc/tasks`、`GET /sc/tasks/{id}`、`GET /sc/share-records` 四个返回点，前端三表 + 任务表 + 详情抽屉 + 详情弹窗 + CSV 导出全部改渲染 `title`。聚合键本身（展示、分享、推送三处共用的唯一键）不变，仅在**展示层**翻译。顺带修掉 `tmdb:`/`file:` 形态解析不出的缺陷——键在初始化时已被置成空串，`setdefault` 不会覆盖，导致回查结果被丢弃。
- **默认分类时段改 12 段高峰独占**：由 v2.1.1 的「昼夜两档」（白天 8–24 / 夜间 0–8）升级为**固定高峰序列** `PEAK_SEGMENT_ORDER`（20-22 黄金档 → 18-20 晚高峰 → 22-24 深夜档 → 12-14 午休 → 傍晚 → 下午 → 上午 → 早间 → 凌晨共 12 段），恰好覆盖 0–24 全天且互不重叠。用户口径「观看用户多的倾向分类排在观影高峰时段」「不要只分白天、夜间，太宽泛了」；高峰**顺序固定为默认**（观影作息是稳定规律，不随真实数据波动），真实推送量只决定「谁排前面」。前 12 名各占一个互不重叠的 2 小时段，第 13 名及以后保持**全天窗口** 0–24（不限时段），保证长尾分类仍有产出。`GET /sc/preference` 新增 `peak_segments`/`full_day_window`/`period`/`peak_rank`，前端「偏好档位」列同步显示「第 N 名 · 高峰 H:00–H:00」/「第 N 名 · 全天」。
- **用户手工设定的时段不被系统刷新**：`window_auto` 列是 v2.1.1 才新增的，老库 ALTER 补列时 DEFAULT 1——**v2.1.0 时代用户手工改过的行也会拿到 window_auto=1**，单看该列会把用户手工时段当成系统托管并覆盖。本版补两道闸：`_is_untouched_schedule` 增加「时段必须是系统曾用过的窗口形态」（`SYSTEM_ASSIGNED_WINDOWS`：12 段高峰 + 全天 + v2.1.1 昼夜两档），`_is_system_managed_schedule` 增加「上限恰为媒体类型默认档」（电视 5/30、电影 3/20）指纹；用户自己配过上限的行一律按手工设定保护。
- **详情改隐藏式弹窗，表格不再被挤压**：推送任务页与分享管理页删除常驻右侧详情面板（`.sc-task-aside` / `.sc-share-aside`），两页布局由两列 Grid 改为 `display:block`，表格获得全宽；点击「详情」才弹出（推送任务用 `el-drawer`，分享管理用 `el-dialog`）。
- **清理无效任务 / 清理无效链接**（归档语义，不物理删除）：新增 `POST /sc/tasks/cleanup` 与 `POST /sc/share-records/cleanup`。判据全部实时派生：任务为「已取消」/ 错误文案命中永久性失败标记（作品资源已从资源库移除等）/ 作品已不在当前资源库（`_live_work_keys` 按 `utils.work_group_key` 实时扫描 `Resource` 派生）；链接为「本地状态机已判失效（suspicious/inactive）」/ 同样命中永久性失败 / 作品已不在资源库。命中后置 `status='cleaned'` / `link_state='cleaned'`——**只从管理视图移除，不抹掉历史行**，推送历史、统计口径与执行记录天然保留（与旧 `share_link.cleanup_link` 的「只归档不删资源」语义一致）；默认列表排除归档项，`include_archived=true` 可查回。分享管理统计的 `total` 与列表同口径同步排除。
- **批量采纳 AI 建议**：新增 `POST /sc/category-schedules/adopt-ai-all` 与前端「批量采纳 AI 建议」按钮（此前只有每行的「采纳建议」）。建议时段仍由 `_ai_suggest_window` 按该分类**已发布任务的真实小时分布**派生，无历史数据的分类跳过而不编造；采纳后写 `ai_adopted=True` 且 `window_auto=False`（属用户手工动作）。
- **分类名安全展示**：新增 `_category_display_name`（命中 TMDB 官方 genre → 官方中文名；`genre:unknown` → 「未分类」；其它键 → 「未分类」，**不回显 key 本身**）与 `_category_safe_name`（优先用户自定义名，但拒绝回显 `genre:` 形态，回落可读名），应用到分类占比、`/sc/share-records` 的 `category_name` 与 `/sc/category-schedules` 的 `name`；新建字典行的 name 也从 `category_key` 改为可读名。发布规则页排期表同步加横向滚动容器 + 首末列 fixed + 列宽重排。
- **测试与门禁**：`test_v211_preference_day_night.py` 重命名为 `test_v212_peak_segment_windows.py` 并整体改写为高峰独占段口径（12 段铺满不重叠、高峰顺序固定、时段门禁放行/拦截、`day_window`/`night_window` 不得残留）；`test_v211_share_center_polish.py` 的默认档与一键应用/恢复默认断言改为动态取偏好窗口，新增老库 `window_auto` 默认值场景的保护用例；新增 `test_v212_share_center_polish.py`（22 项）锁定 `_work_titles` 四种解析形态、四个返回点的 title 贯通、分类名不外泄、两个清理端点的三类判据与归档语义、`include_archived` 可查回、统计口径同步排除、批量采纳 AI 的采纳/跳过行为，以及前端契约（不渲染 `prop="work_key"`、无常驻侧栏、两个清理按钮、批量采纳入口、布局非两列 Grid）。全量 pytest **996 passed**，前端 build 通过。

---

## v2.1.1 (2026-11-21)

**排期时段改 0-24 点每 2 小时一段，分类按偏好分昼夜 + 排期内置默认建议值**：用户口径两条——「排期要内置默认建议值避免流程跑不通」与「时间改成 0-24 点，每两个小时为一段，按照用户偏好高的分类排在白天，偏好低的分类排在夜间」。此前时段是 08:00–24:00 每小时一段共 16 段，且排期上限全为 0（=不限）等于形同虚设。本版把全天切成 12 段、把「偏好高低」变成可追溯的真实派生并落到分类时段上，同时修掉三个会让新口径在真机彻底空转的阻塞点。回滚 `IMAGE_TAG=v2.1.0`。

- **全天 12 段、每 2 小时一段**：`SCHourWindow` 默认模板由 16 段整点（8–23）改为 12 段（0-2, 2-4, …, 22-24），段长真实落库为 2 小时——此前 `end_hour=start+1` 硬编码导致每段只有 1 小时，夜间 0–8 点根本没有任何窗口命中，`_current_hour_allowed` 直接 False、整轮空转。老库残留的 16 段整点模板在 `ensure_defaults` 中**幂等自动升级**（仅当全部时段未绑定分类、未改配额时；用户自定义过的时段保持不动，由页面「恢复默认模板」处理）。
- **偏好真实派生、分层排序**：偏好分由「分类字典人工优先级（主）+ 该分类已成功推送任务数（次）」两层构成，`priority=-1` 是「尚未参与轮转」的哨兵值、按 0 处理而非算成负分。**人工设定永远压过历史推送量**——若把两项加权求和，管理员明确排在前面的分类会被累计推送量挤到夜间；分层排序保证热度只在其内部分配先后。分界取中位数（前一半白天、后一半夜间），分类数量变化时无需改代码。
- **白天 / 夜间两段恰好铺满全天且互不重叠**：偏好高的分类排 08:00–24:00 白天段（8 段，含 22–24 黄金档），偏好低的排 00:00–08:00 夜间段（4 段）。此前设想的 8–24 与 22–8 在 22–24 重叠，已修正为严格互补。
- **`window_auto` 标记列真正生效**（`sc_category_schedules` 新列 + 老库 ALTER 补列）：1 = 时段由系统按偏好自动分配，0 = 用户手工设定。手工保存单行、采纳 AI 建议、复制到其它分类都会置 0（此后永不被自动分配覆盖）；「一键应用默认建议」「恢复默认」置 1（交还系统托管）。此前该列只写不读，且「按偏好分配」用「从未配置过」指纹判定，指纹在回填默认建议值后即失效，导致该接口永远跳过所有行、分配形同虚设——现改为按 `window_auto` 判定。
- **排期内置默认建议值（补齐流程跑不通）**：分类排期行新建时直接写入按 TMDB 媒体类型分档的默认档（电视 5 条/时 / 30 条每日，电影 3 条/时 / 20 条每日）并默认启用；存量「从未配置过」的行（上限全 0 且时段仍是初始 8–24）回填默认档并启用；用户已改过的行保持原样。速率上限不再出现 0/0。
- **解除夜间段的两个阻塞点**：周期计划静默保护默认改为**关闭**（此前默认开启 0:00–7:00，把夜间段 0–8 点整段掐死，「偏好低的排夜间」在真机上一条都推不出去），时间范围保留 0–7 供用户按需开启；周期计划主推送窗口由 8–24 放宽为 0–24，与全天分段口径一致。
- **新增端点与前端接入**：`GET /sc/preference` 返回偏好排名（含排名、人工优先级、推送条数、应分配时段、昼夜标识）与分段信息；`POST /sc/preference/assign` 一键按偏好重排时段（只改时段不动上限，跳过手工设定行，`force=true` 可强制覆盖）。前端「分类-时间排期配置」新增偏好档位列（表格按偏好排名排序、显示「第 N 名 · 白天/夜间」）与「按偏好分配时段」按钮，「恢复默认模板」确认文案同步为 00:00–24:00 共 12 段。
- **测试与门禁**：新增 `test_v211_preference_day_night.py`（22 项）锁定 12 段模板与段长、偏好派生与分层排序、人工优先级压过推送量、`-1` 哨兵处理、白天/夜间铺满全天不重叠、两个新端点、`window_auto` 保护与 force 覆盖、静默默认关闭、老库 16 段自动升级与用户自定义时段不被覆盖、前端接线；`test_v211_share_center_polish.py`（22 项）锁定默认建议值与上一版五项根因修复；`test_v203` 时段断言同步到新口径。全量 pytest **972 passed**，前端 build 通过。

---

## v2.1.0 (2026-11-21)

**分享中心分流层收敛为单一生产者 + 四板块规则全量消费 + 改名硬门禁**：v2.0.5 已把四页 UI 按设计稿重做并对接真实数据，但存在两处根子问题——一是 publisher 无论 v2 开关与否都额外驱动旧链 `run_cycle`，新旧两条链同时写 `push_queue` 有双推/状态覆盖风险；二是 v2 发布规则（`SCCategorySchedule`、周期计划、更新检测窗口、即时推送上限、链接失效联动）大量只落库未真正消费。本版按用户四项决策（推倒重写分流层 / 全量打通规则 / 改名改硬门禁 / 加诊断端点）落地。回滚 `IMAGE_TAG=v2.0.5`。

- **单一分流层，切断双推**：`publisher._process_queue_impl` 改为 v2/legacy/off 三态互斥——v2 开启时只驱动新增的 `_run_share_center_v2_in_thread`（sync→plan→dispatch 一轮，独立线程 + 独立 Session，延续第六次死锁防护），旧链 `consume_resource_events + run_cycle` 绝不再并行；仅 v2 关闭时才回退旧链。杜绝两条链同时按 `(resource_id,channel_id)` 复用同一 `push_queue` 行互相覆盖 `push_reason/share_task_id/event_id`。
- **v2 规则全量真实消费**：`SCCategorySchedule` 真正驱动 `plan_engine`（分类时段窗口过滤 + 分类级 hourly/daily 限流）；周期计划 `day_max/week_max/month_max` 配额与周/月休止窗口真实夹逼；`sc_update_detect_minutes` 作为更新窗口长度（默认 10 分钟）；`sc_quick_publish_hourly_limit` 作为即时推送每小时提交上限；resource 的 `removed/deleted` 事件联动 `share_link` 标记 suspicious 并二次确认转 inactive、回写共享记录退役。此前这些键只落库不生效。
- **改名硬门禁（用户决策）**：手动 `mirror_run` 与定时 `_scheduled_mirror` 统一口径——改名任一文件失败或整体异常即视为本轮单任务未完成，`rename_gate_blocked=True`，跳过「入库→识别→推送」，杜绝英文名没改对就先推群/频道；复制照常落库，等人工处理或下一轮重试。翻译粒度保持作品级（英文名解析后拼单集文件名，不逐集翻译）。
- **只读诊断端点 `GET /api/sc/diagnostics`**：暴露当前生效链路（v2/legacy/off）、关键开关、规则生效状态与段间积压计数（resource_events 待消费、发布任务按状态、push_queue 待发、计划版本状态），纯 SELECT 不改配置不触发周期，用于核实四板块门禁是否真按配置执行。
- **前端严禁照搬流程图**：按用户明确反馈删除 v2.0.5 中把流程图直接做成页面组件的三处元素——分享总览顶部 `sc-pipeline` 资源→识别→TG 流程条、"各模块运作流程"纵向流程图、"四级计划"月→周→日→小时流程图；保留全部真实数据展示与交互（六 KPI / 趋势 / 占比 / 热门榜 / 三表 / 推送清单三视图 / 基础规则 / 分类时间排期 / 分享管理 / 推送任务）。参考图只取展示、按钮、窗口、表格列与排版，示例数字与虚构分类一律不照搬。
- **测试与门禁**：新增 test_v210（6 项）锁定单一生产者、事件链接失效、排期消费、更新窗口读基础规则、诊断端点只读、改名硬门禁静态守卫；同步更新 4 个过时断言到新契约（test_flow 改验 Resource.share_url 真相源、test_v086/v089 改名失败改验门禁拦截、test_v203 反向锁定流程图已移除）。全量 pytest 928 passed，前端 build 通过。

---

## v2.0.5 (2026-11-21)

**分享中心四页按设计稿重做，全部对接真实数据（非壳）**：v2.0.4 的 tab 控制台结构已对，但四页内容与设计稿差距大，且设计稿里「连续剧/院线电影/综艺」并非 TMDB 官方分类、「热度 98.2」无真实数据源。本版按用户两项决策落地——分类口径改用 TMDB 官方 genre 全集（27 项），无源数据一律改真实数据榜，不伪造校验态。所有趋势、占比、热门榜、排期、规则、计划、任务详情均来自 `/api/sc/*` 真实聚合，`sc_category_schedules` 新表持久化。回滚 `IMAGE_TAG=v2.0.4`。

- **影视分类统一 TMDB 官方 genre**：`_tmdb_genre_catalog()` 直接派生 `tmdb.py::TMDB_GENRES`（27 项，含电影 19 + 电视 8），`ensure_defaults()` 幂等种子入库；设计稿的「连续剧/院线电影/综艺」不作为官方字典项。分类 key 沿用 `genre:<规范化中文名>` 与主归类口径一致，不产生分裂；`GET /sc/categories/catalog` 对外暴露字典与来源声明。
- **发布总览（图1）**：顶部运作流程条 + 六 KPI（待推送/今日已推送/自动配送/成功率/本周AI候选/失败待处理）；推送趋势折线图按 `published_at`/`created_at` 真实分桶（日/周/月粒度可切，空库画空态）；分类推送占比环图走已发布任务主分类真实聚合；「本周热门候选」改为按已落库 `Resource.vote_average`（TMDB 评分）排序的真实榜，明确标注「非设计稿示例热度 98.2」；推送历史/队列/失败三表全部真实任务行。链接健康来源披露保留，明示 v2 只写 active/unknown、不伪装旧链校验态（修复 v2.0.4 重做时丢失的来源标注）。
- **发布规则（图2）**：拆「基础规则 / 分类时间排期」两个子 tab。基础规则（上新即时推送、更新检测分钟、每小时上限、冲突策略）写入 `runtime_config`/`app_config` 真实持久化；分类-时间排期表每 TMDB 分类一行（时间段/每小时上限/日上限/AI建议时段/采纳/启用），`GET|POST /sc/category-schedules`、`/adopt-ai`、`/copy` 全真实写库；AI 建议时段由该分类已发布任务的真实小时分布派生，无历史数据返回「暂无建议」不编造。
- **周期计划真实生效**：`GET|POST /sc/cycle-plan` 把小时/日/周/月配额与静默保护持久化到活动版本 `config_json.cycle_plan`，`plan_engine()` 命中静默时段直接空转不产任务、`hour_max` 夹逼单轮任务数（0=不限），数值输入全部边界夹逼防非法值。
- **分享管理（图3）与推送任务（图4）**：左右布局（列表 + 详情面板），搜索/状态筛选/批量分享·取消·清理/详情/重试/取消/分发日志均接真实端点；分享管理只用 v2 真实 `link_state`（active/unknown），不读旧 `ShareRecord` 校验态，UI 明示「无校验态（老链字段不读）」。
- **测试与门禁**：新增 test_v205（193 行，6 项）锁定官方分类种子、真实聚合、非虚构热度、排期 CRUD/采纳/复制、规则与周期计划持久化、静默真实拦截、前端端点接线；版本断言统一升 2.0.5。全量 pytest 922 passed，前端 build 通过。

## v2.0.4 (2026-11-21)

**分享中心按开发计划书重排为 tab 控制台**：v2.0.3 用左侧子导航且留了空的「系统设置」，与计划书和参考图不符。本版改为顶部 4 个 tab（发布总览 / 发布规则 / 推送任务 / 分享管理），合并原「发布队列」到「推送任务」，删除空设置页；发布总览补推送清单三视图与各模块运作流程，发布规则补四级计划与小时分类排期；所有计数/分类/排期仍走 `/api/sc/*` 真实数据，无 mock。回滚 `IMAGE_TAG=v2.0.3`。

- **tab 布局**：左侧子导航改顶部 tab，顺序为发布总览 → 发布规则 → 推送任务 → 分享管理；删除空的「系统设置」；原「发布队列」并入「推送任务」（KPI/链接健康点击统一跳此 tab 并按真实状态筛选）。
- **发布总览**：新增推送清单三视图（待首次分享 / 更新待推送 / 已完成首次推送，计数由 `/sc/overview` 按 `kind × status` 真实派生）与各模块运作流程（资源库+A/B映射+TMDB → 统一推送清单 → 计划/AI → 调度引擎 → 首次分享/更新推送 → TG 推送及回写）。
- **发布规则**：新增四级计划流程（月控总量 / 周控分类配额与顺序 / 日控当天任务 / 小时控实际执行）与小时分类排期——08:00–24:00 共 16 段整点窗口，每段可选真实 `SCCategory` 绑定、配额、启用开关，支持「保存全部」与「恢复模板」。
- **小时分类排期真实持久化与调度联动**：`SCHourWindow` 新增 `category_key`（老库 `ALTER` 补列）；前端选择真实分类后写库，`plan_engine()` 读取当前小时命中窗口的分类绑定——绑定真实启用分类时只为该分类生成任务，分类被停用/留空则退回全局轮转，不产空清单。默认模板分类留空（不编造 PRD 设计稿示例分类，真实分类 key 由资源 TMDB genres 派生）。新增 `POST /sc/hour-windows/reset-template` 幂等恢复模板。
- **分享管理**：分类周期管理（新增/保存分类、重新归类）与智能建议（生成 / 应用 / 忽略，AI 只出建议不直接建链或推送）归入同一 tab。
- **测试与门禁**：新增 test_v203 tab 布局/流程图/三视图/小时排期持久化/迁移列断言；修复历史 test_v141 版本号断言残留 2.0.2 的漏改（v2.0.3 发版遗留）。全量 pytest 通过，前端 build 通过。

## v2.0.3 (2026-11-21)

**分享中心从「看板」升级为「可操作控制台」**：v2.0.2 的 8 张卡片只是只读展示，缺勾选/下拉/保存/批量/详情等真实交互。本版按发布总览参考图重做左侧子导航 + 仪表盘，并把后端已存在但前端未接的能力全部接通。所有可视化数字来自 `/api/sc/overview` 真实聚合，不使用参考图示例值。回滚 `IMAGE_TAG=v2.0.2`。

- **发布总览仪表盘**：左侧 5 项子导航（发布总览/发布队列/分享管理/推送任务/发布规则）；顶部运行中/已暂停状态徽标 + 手动扫描主按钮；4 个 KPI 卡（待发布/有效分享/待建链/推送中，点击跳转发布队列并按真实状态筛选）；调度总览按 `kind` 展示完成率进度条（真实 published/total）；最近发布动态表（最近 8 条任务，详情走真实端点）；链接健康四宫格（link_state 真实分布，点击筛选）。
- **数据真实性**：`/sc/overview` 新增 `kpi`/`link_state_counts`/`kind_counts`/`schedule`/`windows`/`recent_tasks`，pacing 补 `max_per_minute`。链接健康如实标注——v2 发布任务只写 active/unknown，suspicious/inactive/cleaned 属旧链接核验链路，显示 0 即真实结果，不编造参考图的 1286/45% 等示例值。
- **补齐真实交互**：发布清单/作品分类（新增保存分类、重新归类）、发布计划（新建计划/新建版本/激活）、时段窗口（保存、恢复默认模板）、智能建议（生成/应用/忽略）、推送节奏（保存间隔）、发布任务（状态+链接态下拉筛选、勾选、批量重试/取消、详情抽屉展示执行记录）。全部接后端已存在的 `/api/sc/*` 端点，无假按钮。
- **测试**：新增 test_v203（仪表盘字段真实性 + 交互端点 + 无示例数字 + KPI 语义）；全量 pytest 913 passed，前端 build 通过。

## v2.0.2 (2026-11-21)

**移除旧分享中心 HTTP 路径**：v2.0.1 只移除了前端旧模块调用，后端 15 个旧 `/api/share/*` 端点仍登记在路由表。本版把这些已零调用的旧路径从路由层彻底删除，分享中心只剩 `/api/sc/*` 一套路径。回滚 `IMAGE_TAG=v2.0.1`。

- **删除的旧路径**：`/api/share/tasks`、`/tasks/{tid}/cancel|rebuild`、`/schedule`(GET/POST)、`/records`、`/link/{work_key}`、`/link/review`、`/link/cleanup`、`/followups`、`/run`、`/publish-overview`、`/rules`(GET/POST)、`/center/status` 共 15 个。
- **保留项**：`/api/share/status`（光鸭分享会话状态，前端「光鸭授权」页在用，与分享中心无关）；`share_center.py` / `share_link.py` 模块内部函数（发送核心队列 worker、资源事件消费、B库删除联动、手动推送 force 注册仍依赖，路径删除不影响这些内部调用）；`/api/sc/pause` 急停端点（v2.0.1 已提供）。
- **测试**：test_v106 改为锁定旧路径 404 + 新路径 200 + 光鸭 status 保留；test_v120/task 契约改为新体系端点；test_v153 死锁守卫转为直接守 `_run_share_cycle_in_thread` helper 与调度器。全量 pytest 通过。

## v2.0.1 (2026-11-21)

**分享中心旧模块移除 + 全卡片化改造**：v2.0.0 把新体系以追加分页方式挂在旧链 5 页之后，旧模块未真正移除、标题仍带 V2 开发命名。本版把整个分享中心重做为全卡片化工作台，彻底移除旧 5 页及其脚本状态与旧链端点调用，模块标题统一为规范业务名；只保留新 `sc_*` 数据体系，发送核心不变。回滚 `IMAGE_TAG=v2.0.0`。

- **移除旧模块**：删除发布总览 / 发布队列 / 分享管理 / 推送任务 / 发布规则 5 个旧分页及 `share*` 状态、`/share/tasks|status|schedule|followups|records|publish-overview|rules|link/*` 前端调用；急停、配额、追更、链接生命周期等能力由新体系承接（急停走新增 `/api/sc/pause`，读写与 dispatch 同一 `publish_paused` 键）。
- **全卡片化**：分享中心改为 8 张业务卡片网格（调度总览 / 发布清单 / 作品分类 / 发布计划 / 时段窗口 / 智能建议 / 推送节奏 / 发布任务），清单明细改为卡片内展开交互，响应式布局。
- **规范命名**：模块标题与脚本状态统一去掉 V2/`scV2`/`v2 调度` 等开发命名，改为中文业务名；前端不承载计划、不启定时器、无 Mock、无 localStorage 业务态。
- **后端补强**：`/api/sc/overview` 返回新增 `paused`（急停状态）与 `versions`（作品版本数）计数，卡片统计与暂停开关状态真实来自后端。
- **测试**：新增暂停端点与 overview 计数验收，前端守卫同步到卡片化命名与 `/api/sc/*` 端点；全量 pytest 通过。

## v2.0.0 (2026-11-21)

**分享中心全面重构（全新 sc_* 数据体系）**：旧分享中心功能边界不保留，新模块全部使用新数据；推送清单、TMDB 主分类、四级计划、分类游标、作品级资源版本、10 分钟更新合并、任务租约、AI 周度建议与频道/群独立推送节奏一次性落地。旧库数据不迁移、不读取、不物理删除；发送核心 `_send_telegram/_build_message/process_queue` 业务语义不变。回滚 `IMAGE_TAG=v1.5.2`。

- **新数据体系**：新增 16 张 `sc_*` 表，覆盖分类字典、作品唯一主归属、作品级资源版本、推送清单/清单项、计划/计划版本/小时窗口、分类游标、更新合并窗口、发布任务/执行记录、AI 建议/审计、推送节奏规则/状态。
- **计划与清单**：`share_center_v2.py` 实现资源事实 → 作品版本 → 主分类 → 分类游标 → 推送清单 → 发布任务的完整链路；计划版本不可变，切换只改 active 标记；08:00–24:00 小时窗口与日/周/月计划共用引擎。
- **防重复与更新合并**：同一作品同资源指纹不重复建版本；清单项按 `work_key:fingerprint:target` 唯一；`ResourceEvent` 按 10 分钟窗口合并为一次 update 意图。
- **频道/群推送节奏**：新增 `sc_push_pacing_rules` / `sc_push_pacing_state`。频道默认 2s、硬下限 1s；群默认 4s、硬下限 3s（Telegram Bot FAQ：群聊 20 条/分钟）。配置优先级 chat > bot+type > global；用户可调大，后端强制夹逼不得低于官方下限；`retry_after` 覆盖静态间隔并在重启后保留。
- **模块耦合**：资源库提供资源事实，镜像同步提供 A/B 映射，TMDB 提供分类元数据，分享中心 v2 负责清单/计划/状态，分发与互动中心负责消息发送与节奏，AI 只生成建议、审核/自动应用写审计，不直接推送。
- **前端**：分享中心内新增 V2总览、推送清单、清单明细、分类管理、周期计划、小时排期、AI调度、V2任务八个管理页；所有按钮直连 `/api/sc/*` 真实后端，无 Mock、无 localStorage 业务态、无前端定时器排程。
- **测试**：新增 `test_v200_share_center_v2.py` 8 项，覆盖新表、分类唯一归属、10 分钟合并、清单/游标、推送间隔下限、AI 本地降级、前端真实 API、publisher 节奏接线。

---

## v1.5.2 (2026-11-21)

**手动推送 "skipped is not iterable" 契约覆盖 P0 修复**：真机点「道士下山」资源库手动推送报 JS `TypeError: (f.skipped || []) is not iterable`。这是后端返回契约被内部标志覆盖的 bug，与资源本身无关。触发条件：手动推送时恰好有另一轮队列处理持有 `_queue_lock`（定时 worker 或上次推送未结束）——队列越堵越易触发。全量 pytest **899 passed**，前端 build 通过。回滚 `IMAGE_TAG=v1.5.1`。

- **根因**：`main.publish_resource` 初始化 `skipped=[]`（字符串数组，前端要展开），末尾 `return {..., "skipped": skipped, **result}` 把 `result` 放在最后展开；`publisher.process_queue` 锁冲突分支返回 `{"skipped": True}`（bool），同名键覆盖数组 → 前端 `[...(d.skipped||[])]` 展开布尔抛 TypeError。
- **后端根治（`publisher.py`）**：锁冲突标志从 `skipped` 改为独立语义键 `queue_busy`，并带可读 `reason`，不再污染端点数组契约。
- **后端契约（`main.py`）**：先 `payload = dict(result)` 展开，再 `pop("skipped")` 摘掉内部标志、`pop("reason")` 提取原因并并进 `detail` 作为普通提示，最后才写自身 `ok/queued/detail/skipped`——`skipped` 恒为数组。
- **前端兜底（`App.vue`）**：`skipped` / `detail` 均做 `Array.isArray` 归一化 + `.filter(Boolean)`，锁冲突显示「另一次队列处理进行中」正常提示而非 JS 异常；即使后端将来又往 result 塞 skipped 也不会崩。
- **测试**：新增 `test_v158_skipped_contract` 4 项（真实占锁调用返回 queue_busy 无 skipped、main 契约顺序、模拟覆盖后 skipped 仍数组、前端归一化守卫）；历史 `test_v102_queue_lock` 断言适配新键名，互斥语义保留。

> 说明：本版只修契约 bug，不动存量队列数据。真机当前队列仍有 building 僵尸、ext='' 老项与 accepted 未 sent 积压，是锁冲突高频触发的根；契约修复后手动推送不再报错，但队列消费健康度需另行观察/处理。

---

## v1.5.1 (2026-11-21)

**v1.5.0 真机试跑 P0 修复（三项）**：v1.5.0 上线后真机连续暴露全局推送停摆、TG 发送循环卡死、缺集不自动补三类 P0。本版逐项根治，均为保守修复，不改发送核心、不改镜像 full/half 模式语义、不动默认开关。全量 pytest **895 passed**，前端 build 通过。回滚 `IMAGE_TAG=v1.5.0`。

- **P0 全局推送停摆 + building 僵尸（`95d81ab`）**：真机「我不是药神」q49 频道发出、q50 群聊 pending 从未领取，全局群聊 40 条 pending 仅 1 条发出。根因两处叠加：①`build_share` 进入 building 时先 `commit()` 落盘，后续异常 `rollback()` 救不回，而 `run_cycle` 候选不扫 building → task 卡死成僵尸（attempts 累至 1354）；②队列取样每轮只取前 20 条，`status_ext=''` 且带 `share_task_id` 的交接态僵尸项既不被 `claim_tasks` 领取、又被 publisher 交接闸门过滤，永久占满队头。修复：`ShareTask.building_at` + `share_building_timeout_minutes`(默认 5) 每轮自愈重置超时 building、异常降级清 building_at；队列取样窗口扩大到 `max(limit*10, 200)` 并按「可消费优先」排序，最终发送仍截断 limit 防一次刷屏；手动 retry 端点同步重置 `status_ext=submitted`。
- **P0 第七次 TG 发送循环卡死 + 资源库手动推送推不出去（`74e4a1f`）**：真机「英雄连 / 让子弹飞 / 赌侠」队列项全部 `accepted` 但 `sent_at` 为空、`accepted_at` 同毫秒——worker 批量领取后卡在单条 TG 网络等待，整轮不退出。取证 `_send_telegram` 硬编码 `timeout=20`、sendPhoto 失败再回退 sendMessage（单条最坏约 40s）、逐条串行 + 全局 `_queue_lock` 整轮持有。修复：`telegram_http_timeout_seconds`(默认 8) / `telegram_send_hard_limit_seconds`(默认 12) 可配，HTTP 超时按配置注入，`asyncio.wait_for` 给单条发送加硬上限、超时按失败退避重试，保留 `_queue_lock` 防重复消费。资源库手动推送按钮保留，修复入队后未设 `status_ext` 导致变空 ext 僵尸被闸门过滤的问题——现同步置 `status_ext=submitted`。
- **P0 缺集不自动补（`ead9def`）**：真机「我不是大师」S01E23 在 B 库真缺失但映射仍标 synced。取证主循环 v0.8.7 本就具备「synced 但 B 缺集 → 复用同一行补复制」能力，断链在 prepass 未识别缺集、且按部轮转下缺集剧排在尾部要等多轮。`reconcile_mappings_prepass` 新增缺集识别（synced 且 A 仍在、B 逐集反查不到、`b_file_count < 已同步数` 排除 name_mismatch 误伤），返回 `missing_keys` → `sync_rule` 抽成 `priority_works` 先于正常批次同轮执行、**不占 `max_works` 部数预算**；预扫描只登记不预改映射（补复制仍交主循环复用同一行），full/half 删除语义不变。
- **测试**：新增 `test_v155_push_stall_building_zombie`(7) / `test_v156_tg_send_timeout`(5) / `test_v157_manual_publish_status_ext`(2)，`test_v148_mirror_prepass` 补缺集 3 项；全量 895 passed 零回归。

> 真机验收重点：①building 僵尸不再复现、群聊队列恢复消费；②accepted 项能真正发出、不再同毫秒领取后停滞；③资源库手动推送生效；④B 库缺集在下一轮镜像自动补回（`last_message` 显示「另优先补齐 N 部缺集（不占限额）」）。

---

## v1.5.0 (2026-11-21)

**资源库 / 分享中心重构阶段二~六全落地 + 镜像同步 1.1 + 三处死锁根治**：按《Ya-TG 资源库优化与分享中心重新设计开发建议书》推进，遵循「资源库唯一管理入口、分享中心唯一发布入口、分发与互动中心唯一发送入口、B 库为实际存在状态最终依据」。全程不改发送核心（`_send_telegram` / `_build_message` / `process_queue`），默认全部保守值（自动发布 / 自动清理 / 资源解耦均关）。版本号四处一致升至 1.5.0；全量 pytest **878 passed**，前端 build 通过。回滚 `IMAGE_TAG=v1.4.4`。

- **阶段二 资源库解耦（切决策不切链路）**：识别入口只发资源事件（payload 携带 `channel_targets`），推送决策交分享中心新链；灰度开关 `resource_decoupled_enabled` 默认 false，旧链保留可回滚。`Resource.share_*` 收敛为只读缓存，A 库原名回溯 + 识别缓存。
- **阶段三 事件体系补齐**：镜像事件不转资源事件（id 无可靠映射，强转=虚构），只归档；`emit_resource_event` 加 fingerprint 扩幂等键，补 5 类事件常量。
- **阶段四 分享中心生命周期**：`claim_tasks` 改条件 UPDATE 真原子 + worker 回查（多进程互斥）；建分享解析收敛 `create_share_parsed`；跨季 S01/S02 一剧一链接语义由测试固化，9 态任务状态机保持。
- **阶段五 链接校验与清理（决策 1）**：有效性权威 = 本地元数据 + B 库删除事件驱动，**不虚构光鸭分享状态接口**。新增 `share_link.py` 8 态状态机（unknown/active/suspicious/inactive/retired/replaced/cleaned/manual_review）；删除事件 → suspicious，`verify_fail_count>=2` 且两次间隔 ≥30min → inactive；清理只置 cleaned + `current_flag=0` 归档，绝不删 B 库 / 历史 / 队列。`can_publish` 接 link_state 门禁，失效链接不再复用。ShareRecord 幂等增列 `link_state/verified_result/verify_fail_count/cleaned_at/clean_state`。默认 `auto_cleanup_enabled=false`。
- **阶段六 分享中心前端 5 页全重做**：发布总览 / 发布队列 / 分享管理 / 推送任务 / 发布规则，`el-tabs` 内层切换、nav key 保留兼容。新增真实急停 `publish_paused`（默认关，只拦新一轮建分享、不撤销在途、不碰发送核心）、`GET /api/share/publish-overview`（配额进度/待处理事件/链接分布）、`GET/POST /api/share/rules`（保守默认值白名单热更新）；分享管理列表补 link_state，核验 / 清理按钮直连阶段五真实端点（清理二次确认）；资源卡加「已推」「链接{state}」角标（本地推断，不虚构光鸭状态）。所有按钮走真实后端，无空壳。
- **镜像同步 1.1 查漏补缺**：单轮开始跑 `reconcile_mappings_prepass()` 做 A 树 / B 树 / 映射清单三方对比。a 单文件变化只统计补复制不计部数；b 整部在 B 缺失只登记 `reprocess_keys` 重排进本批、不预重置（补复制与计数交既有主循环，避免破坏 name_mismatch 保护）；c A 库已删按镜像模式处理；d 无变化轮转。新增 `mirror_prepass_enabled`(true) / `mirror_prepass_max_media`(50)。
- **镜像模式（默认全镜像）**：C 类 A 已删由 `mirror_mode` 决定（旧键 `mirror_delete_b_on_a_missing` 移除）。`full` 全镜像 = 预扫描自动删 B 库对应文件 + 清清单；`half` 半镜像 = B 文件与映射清单都保留。**边界始终是 A 库只读**。前端镜像设置页下拉，经 `/api/mirror/config` 读写。
- **第六次死锁根治（P0）**：容器 healthy 但 `queue_worker` 的 `process_queue` 卡死、群聊队列积压（唐伯虎 q46 未推）。真凶：`publisher._process_queue_impl` 主协程直接 `await _sc.run_cycle(db)`，内部同步 `db.commit()` 撞写锁 → 主线程等 30s 冻结 event loop → `_queue_lock` / APScheduler job 不释放。修复：publisher 走 `to_thread` + 独立 Session；`share_center.run_cycle` 异常分支先 rollback 再写（防 PendingRollbackError 连锁）；`POST /api/share/run` 同源漏网点复用线程化 helper。加静态守卫测试（禁裸 `await _sc.run_cycle(db`）防再漏。
- **测试**：新增 `test_v151_queue_lock_fix` / `test_v152_link_lifecycle`（9 项）/ `test_v153_publish_center_frontend`（10 项）等；镜像 1.1 / 阶段五 / 阶段六各阶段独立回归零失败。

> 发版门禁：自动发布 / 自动清理 / 资源解耦默认关闭状态下先发版；真机跑稳后由用户逐项放开。请先真机验证识别→事件→分享→推送全链、跨季一剧一链、B 库删文件→链接失效、清理不动 B 库、镜像 full/half、以及第六次死锁后队列不再停滞与唐伯虎 q46 发出。

---

## v1.4.4 (2026-11-21)

**P0 改名按部收敛 + 断流根治**：v1.4.3 把五轮死锁彻底修好（容器 healthy、零 `database is locked`、零 job missed、零 127/160，事件 #10 已消费）、英文名解析完全正常（书剑/The Book and the Sword、开封府/The Legend of Kaifeng 均 tmdb 命中）。但暴露一个此前被死锁掩盖的 P0：开封府 58 集改名落盘恒为 0，与锁、限流、翻译都无关。

- **根因（源码 mirror.py 两处叠加）**：
  1. **断流**：阶段一（准备 jobs）遍历单集到 `attempts + len(jobs) >= file_budget` 时设 `stop_reason="file_budget"; break`；阶段二（发 `rename_file`）旧代码 `if stop_reason: break` 直接退出，把已收集 jobs 全部作废——一个网络请求都不发。后台复查 job 传 `max_files=10`，58 集剧永远只准备到 10 就断流 → `renamed=0`；手动 `max_files=100` 则 58 集全改完（真机 2026-11-21 11:03：10 → 0，100 → 58/failed=0/rate_limited=0）。
  2. **预算单位错**：改名用「单集数」预算，与用户口径不符。
- **用户口径（2026-11-21 拍板）**：前端「单轮最多整理整部剧 / 电影（部）」`max_works_per_run` 对**复制、翻译都生效**，按部的目录级收敛——每轮最多 N 部，选中的每部**所有单集文件全部改完**（部内不设单集数 / 时间上限，靠已有 127 退避 + 并发节奏兜风控）。用户选项确认：部内全改不设上限、每轮部数跟随 `max_works_per_run`（当前 10）。
- **修复**（`mirror.py` / `main.py`）：
  1. `rename_mirror_files` 新增 `max_works` 参数（不传则读 `rule.max_works_per_run`）。>0 时按部选批：每轮最多 `max_works` 部、部内全部单集一次改完；改完的部不再 pending，下一轮自动选下一批——天然轮转，不碰复制阶段共用的 `works_cursor`。
  2. 按部模式下部内不再被 `max_files` / `time_budget` 逐文件截断；连续失败熔断（真实止损）保留；127 尾部二次排队也不再被单集预算阻断。
  3. 断流修复：阶段二不再被「预算类」`stop_reason` 阻断，先把已收集 jobs 发完；只有 `db_error`（事务已坏）才立即中断。
  4. 后台复查 job 去掉 `max_files=10` / `max_seconds=20` 的单集截断，改走按部预算。
  5. `max_works<=0` 退回旧单集 / 时间预算（向后兼容手动 force 全量）。
- 新增 `tests/test_v144_budget_drain_fix.py` 6 项：一部 20 集全改完、两部按 max_works 轮转续改、从 rule 读取部数、mode 0 兼容、`db_error` 立即中断护栏、版本一致。版本号四处一致升至 1.4.4。全量 pytest + 前端 build 通过。

> 真机已由用户手动 `rename_mirror_files(max_files=100, only_pending=True)` 把开封府 58/58 改完止血；本版修复保证今后任何集数 > 旧预算的作品按部全量改完，不再卡 0。

---

## v1.4.3 (2026-11-21)

**P0 第五次死锁根治**：真机完整堆栈抓到真正的持锁源——不是 share_center（v1.4.2 确认已修好，事件 #10 已消费、书剑恩仇录 40 文件 done），而是 `_job_bot_poll` 每 10 秒无条件写 `app_config`。翻译本身完全正常（三家全部解析成功），卡的是「改名落盘」：bot_poll 的 `set_many` 与改名 job 的 58 次 `rename_status` 更新抢同一把 SQLite 写锁，双方互相饿死，容器持续 unhealthy。

- **取证（真机堆栈）**：`_job_bot_poll`(main.py) → `bot_listener.poll_once` → `runtime_config.set_many` → `UPDATE app_config SET value_enc=?` → `database is locked`。`poll_once` 每轮无条件 `set_many(offset + err_key="")` + `db.commit()`，即使无新消息；异常分支另有 4 处 set_many。`contribution_update_offset` 只被 poll_once 读写、`bot_poll_error_*` 只被 poll_once 写 / status 端点读——读写面窄，可安全内存化。
- **根治（去 DB 化 + 线程化）**（`bot_listener.py` / `main.py`）：
  1. offset/error 改**进程内存态**（`_poll_state`，key=bot_id，有界清理）——轮询热路径零 DB 写；内存优先、DB 种子初始化（首次/重启）。重启 offset 回退安全：`ProcessedUpdate` 幂等台账跳过重复投递的 update（v0.9.15 #276 保证），不重复登记。
  2. `poll_once` 只在**真有新消息**（ProcessedUpdate 新增）时才 `db.commit()`；空轮询/异常分支零写。
  3. 新增 `flush_poll_state()`：优雅退出（lifespan shutdown `scheduler.shutdown` 后）低频落库一次。附带修复：`bot_poll_error_<id>` 动态 key 不在 DEFAULTS 白名单，旧版 `set_many` 一直跳过（status 端点 poll_error 恒空）——现在直接写 AppConfig，该状态真正可用。
  4. `_job_bot_poll` 整体走 `asyncio.to_thread`（线程内 `asyncio.run` + 独立 Session），主线程零 SQLite 锁等待。
- **澄清**：`_safe_rename`/`rename_mirror_files` 的写库是短事务、网络 await 不持锁，是受害者不是持锁源；本次不动它。至此五轮死锁的持锁源（share_center 毒事件计数→run_cycle→bot_poll）已逐个根除。
- 新增 `tests/test_v143_bot_poll_no_write_lock.py` 7 项（内存态读写/flush 落库/空轮询零 config 写/错误分支零写/to_thread 护栏/shutdown flush/版本一致）。版本号四处一致升至 1.4.3。全量 pytest + 前端 build 通过。

> 升级后开封府等未改名文件，由不再被饿死的 `_job_rename_pending` 后台复查 job 自动续改。

---

## v1.4.2 (2026-11-21)

**P0 第四次死锁根治**：v1.4.0/v1.4.1 的分享中心修复仍有两个洞，真机重启 40 分钟后复发——事件 #10 卡 `database is locked`、所有 APScheduler job missed、`_job_rename_pending` 跑不起来，3 部剧只有 1 部改好（开封府 58 文件没改名）。本版从根因断开死锁链，不再靠重启续命。

- **洞1：毒事件失败计数的"解药用了毒药通道"**（`share_center.py`）。v1.4.0 把 `fail_n` 写进 `payload_json._consume_fail` 再 `db.commit()`，但真机写锁被占时这个**恢复事务自己也等 30s→失败→rollback→计数没落库**，下次重读还是 0 → `fail_n` 永远停在「第 1 次」，到不了 3 次强制跳过阈值，毒事件永久占队头。修复：失败计数改**进程内存态**（`_EVENT_FAIL_COUNT`，有界清理），全程不写 DB、恢复路径零写操作；成功消费或强制跳过后清计数；`mark_consumed` 若因锁失败，下次累加继续重试直到锁释放，计数不丢。附带：payload 不再被恢复逻辑改写。
- **洞2：run_cycle 仍在主协程做同步写**（`main.py`）。v1.4.0 只把"事件消费"挪进 `to_thread`，但 `_job_share_center` 后半段 `await run_cycle()` 留在主协程，其内部 `submit_to_dispatch`/`can_publish`/`_pace_after` 的 `db.commit()` 是同步写，撞上被占写锁就在主线程等 30s → 冻结整个事件循环 → 所有 job missed + API 全超时。修复：新增 `_run_share_cycle_in_thread()`，线程内用 `asyncio.run()` 驱动完整 `run_cycle`（含网络 await 与全部 commit）+ 独立 Session；`_job_share_center` 两段都走 `to_thread`，主线程全程零 SQLite 锁等待。
- **取证澄清**：`build_share` 的 db 事务边界本身守得住（`client.create()` 网络 await 前已 commit），不是本次根因；真凶是上面两处。测试从"理想业务异常"改为"模拟写锁连 rollback/commit 都失败"的贴近真机场景。
- 更新 `tests/test_v141_share_event_deadlock.py`：失败计数改内存态断言（不再写 payload）、锁异常下计数仍能累加到阈值并强制跳过、run_cycle 走线程驱动护栏。版本号四处一致升至 1.4.2。

> 说明：本次仅根治分享中心这条死锁链（持锁源头）。开封府等未改名的文件，升级后由修复好的 `_job_rename_pending` 后台复查 job 自动续改；无需再靠重启+手动 force 续命。

---

## v1.4.1 (2026-11-21)

v1.4.0 真机验收后遗留问题的代码侧根治：光鸭 `code=127「操作过于频繁」`改名限流。死锁已确认解除（health/status 200、token 117 消失、事件 #6 消费完、镜像锁空闲、force 改名 15 成功），本版只处理限流与一处配置告警瑕疵，不动主链逻辑。

- **127 专用指数退避 + 同集自动重试**（`mirror.py`）：新增 `_is_rate_limit_error()` 精确识别 127（结构化 `code` 优先、错误文本兜底兼容旧对象）；`_rename_one_with_backoff()` 遇 127 按 1/2/4/8/8 秒退避重试同一文件（上限 8 秒防单窗口阻塞），成功即标 done、用户无感；重试耗尽才带 `RENAME_RATE_LIMIT_MARK` 标记返回失败。**只有 127 触发重试，真实失败（锁冲突/网络错误）立即返回**，不掩盖真问题。
- **不误伤熔断 + 本轮尾部二次排队**：主循环把 127 与真实失败分流——127 不计入「连续 5 次熔断」（否则一次风控误停整轮），先标 failed 可追溯，同时收集到 `requeue` 在本轮改名任务尾部再发一轮（受 `file_budget`/`time_budget` 约束），不必干等下一轮 120s job；二次成功则把 failed 计回 renamed。`guangya.py` 让 `_post_web` 对 `code=127` 显式抛 `WebFileError(last_error, 127)`，不再只留文本。
- **默认安全值（不消极降吞吐）**：`rename_idle_seconds` 默认 0.3 → **0.5**（≈6 req/s 配合并发 3，给光鸭风控留余量），`rename_concurrency` 仍保持 **3**（不降到 1）；用户明确要求「并发保持风控内较大值、间隔留余量、靠退避重试根治」。运维仍可在管理页按真机情况微调。
- **数值型配置明文不再误告警**（`security.py`）：`file_idle_seconds` 等数值配置被手工明文写入（如 `"2"`）时，纯数字不可能是 Fernet 密文（密文恒以 `gAAAAA` 开头），直接按明文返回、不再触发「凭证解密失败」warning；真正密文损坏仍告警。
- 版本号四处一致升至 1.4.1；新增 `tests/test_v141_rate_limit_backoff.py` 9 项（127 识别/退避序列/上限/真实失败不重试/重试开关/默认安全值/明文不告警/版本一致），更新 v140 默认值断言。

---

## v1.4.0 (2026-11-21)

三块改动：① strict 严格顺序引擎升级为目录级批量复制；② 英文名改名并发提速（默认开）；③ **P0 修复资源事件消费死锁导致的全局饿死**。全量 pytest **790 passed, 3 warnings**，零回归。

### ① strict 目录级批量（用户拍板 skip 目录级）
- `_copy_jobs_strict()` 网络层从「逐文件 copy_file + 逐文件轮询 + 逐文件 idle」改为「按 B 库目标目录分桶 → 每桶一次 `copy_file(fids[], parent)`（`COPY_BATCH_SIZE=50` 分片）→ 统一 `_poll_tasks_batch` → 按名+大小回填副本 ID」。40 集单目录剧的复制请求从 40 次降到 1 次，分钟级→十几秒级。
- sequence 顺序记录、`cursor_sequence` 续跑游标、pause/resume/skip/cancel 全部保留；**唯一语义变化**：skip/cancel 粒度从单文件升为目录桶（复制前只读列目录 1 次，不再每文件列一次）。`stats["done"/"failed"]` 仍按文件计数，口径不变。
- 复制前一次、复制后一次列 B 库（整部 2 次，取代逐文件 N 次）；`unknown` 任务 status 复位供续跑。

### ② 改名并发提速（用户拍板默认开）
- **取证**：光鸭技能包 `rename` 是单文件单目标（`remote_id`+`new_name`），`operations[]` 只是把多个单项打包、服务端仍逐个执行，**没有批量改名/正则替换接口**。提速只能靠并发网络窗口，不能靠批量 API。
- `rename_idle_seconds`（默认 0.3，下限 0.2）与复制 `file_idle_seconds` 解耦；40 集纯等待从 39 秒降到约 12 秒。
- `rename_concurrency`（默认 3，上限 8，填 1 退回串行）：`_rename_concurrent` 用 `asyncio.gather` 并发发 `rename_file`；**写库仍在主协程串行**，网络协程绝不碰 db（防 SQLite 写锁/读快照升级，沿用 v1.3 教训）。冲突后缀 `with_conflict_suffix` 在准备阶段串行占位，防并发撞名；单文件失败就地转 failed，不中断同批。
- 新增运行期配置 `rename_idle_seconds` / `rename_concurrency`，可在管理页调整；遇光鸭风控把并发度调 1 即降级串行。

### ③ P0 全局饿死修复（真机事故，根因逐环验证）
- **现象**：资源事件 `identified|work:开封府`（#6）卡 8 小时 `consumed_at=NULL`；APScheduler 所有 job `missed by 0:30+`；管理页 API timeout；122 文件全 synced 但 `rename_status` 全空（改名 job 被饿死）。
- **根因链**：`_job_share_center` 是 async 协程却在事件循环线程**同步**调 `consume_resource_events`（main.py），`ensure_task` 的 `db.flush()` 撞 SQLite 写锁 → `busy_timeout=30s` 阻塞冻结整个 asyncio loop → 所有 job + API 一起饿死；毒事件失败后未 mark_consumed、无失败计数，`pending_resource_events` 按 id 升序使其永远排队头 → 死亡螺旋。对照：项目其它 DB 密集 job（`_job_mirror_task_reap`/`_job_log_prune`）早已用 `asyncio.to_thread`（A-07），唯独此处遗漏。
- **修复 A**：同步事件消费改 `asyncio.to_thread(_consume_resource_events_in_thread)`（线程内独立 Session），锁等待不再冻结事件循环；async 段 `run_cycle` 保持 await。
- **修复 B**：`consume_resource_events` 加毒事件隔离——每条独立 try，失败只 rollback 自己并继续下一条；失败计数写进 `payload_json._consume_fail`（不加列），连续失败 `MAX_EVENT_CONSUME_FAILURES=3` 次强制 mark_consumed 跳过（事件不删、可追溯，下游有定时全量对账兜底），队头不再永久卡死。存量卡住的事件部署后 3 个周期内自动清理，无需手工 SQL。

### 验证
- 新增 `tests/test_v140_strict_bulk_and_rename_fast.py` 7 项（跨目录分桶、目录级 skip、并发网络隔离、配置默认值与解耦、写库护栏、不虚构批量接口）。
- 新增 `tests/test_v141_share_event_deadlock.py` 4 项（to_thread 护栏、毒事件阈值跳过、队头失败不阻断后续、失败计数持久化）。
- 更新 v100/v105/v086 历史测试断言到目录级/并发新语义，保留控制生效、终态落库、错误可诊断等质量红线。
- 全量 pytest **790 passed, 3 warnings**；前端仅版本号变更，build 验证见发版记录。
- 回滚见 `ROLLBACK.md`（可切回 `IMAGE_TAG=v1.3.0`）。

## v1.3.0 (2026-11-21)

修复真机"改英文名性能瓶颈 / 系统卡死"。用户提示借鉴 TgtoDrive v8.8.25；核查该 release notes 并无英文命名加速方法（仅命名语言偏好 + 中文名优化），可借鉴的是其"**已入库名称继续沿用、不重复解析**"思想。全量 pytest **779 passed**，零回归。

### 取证与决策（不盲从）
- `walkingddd/TgtoDrive` v8.8.25 release notes（GitHub API 原文）命名相关只有两条：① 优化中文名称选择（Slow horses→流人）；② 重命名策略新增语言偏好（默认中文优先、可切英文优先），注明"**已入库的文件名会继续沿用，不重复解析**"。该 commit（884c685）仅改 8 张 png，无性能优化代码。因此**不虚构不存在的加速算法**。
- 借鉴"名称沿用"：本项目 `_resolve_english_title` 早有 `english_title` DB 缓存（命中零网络，仅 force 重解析），已对齐该思想；本版用测试锁定，不再额外加激进的"按 DB 状态整段跳过"——后者会漏掉"DB 标 done 但 B 库文件被回滚/补复制成中文仍需改名"的合法场景（v088/v097 回归证明），冒进必漏改。

### 卡死真因修复（本地源码审计）
- **事件循环冻结（主因）**：`_persist_english_title` 原在 async 链路用同步 `time.sleep(0.05*2**attempt)` 做写锁退避（8 次最坏 6.35 秒），跑在事件循环线程上会冻结所有 HTTP 请求（管理页 / 健康检查 / 其它任务一起停摆）＝用户感知"系统卡死"。改为 `_persist_english_title_async`：用 `await asyncio.sleep` 退避 + `asyncio.to_thread` 跑独立 Session 的 Core UPDATE，等待期间事件循环照常服务。同步版 `_persist_english_title` 保留兼容单测。
- **写锁反复触发（次因）**：v1.1 的写回成功后会回刷调用方 Session 的 ORM 对象，把它标脏；调用方后续 `db.commit()` flush 时再次把读快照升级为写事务，重新引入 `SQLITE_BUSY_SNAPSHOT`。改为只写独立 Session、**不回刷调用方对象**，缓存值由下一轮读 DB 获得。

### 验证
- 新增 `tests/test_v130_rename_perf.py` 4 项（缓存命中零网络、force 重解析、async 退避不阻塞事件循环、写回不污染调用方 Session）。
- 全量 pytest **779 passed, 3 warnings**；前端未改逻辑（仅版本号），无需重建。
- 回滚见 `ROLLBACK.md`（可切回 `IMAGE_TAG=v1.2.0`）。

## v1.2.0 (2026-11-21)

两项功能增强：① 镜像按 B 库目录「最大单元」批量复制提速；② 分享中心补全分享管理。全量 pytest **775 passed**、前端 build 通过。

### ① 镜像最大单元批量复制
- **先扫描文件树**：沿用 `_walk_source`（A 树）/ `_b_file_candidates`（B 树）扫描结果，先把整部作品的 B 库目录骨架逐层建好（`_ensure_child`），再进入复制阶段。
- **按目标目录批量复制**：旧路径把同一 B 库目标父目录下的所有待复制文件合并成一次 `copy_file(fids[], parent)`，把「逐文件 N 次请求 + N 次 idle 等待」降为「按目录 M 次请求 + M 次 idle」(M≪N)，显著提速；单目录超 `COPY_BATCH_SIZE=50` 再分片。
- **光鸭 API 边界**：`copy_file` 只支持「多文件→同一 parent」，不支持复制整个目录、也不返回副本文件 ID，故「最大单元」在 API 能力内落地为「按目录批量」，目录骨架由 create_dir 建、副本 ID 由 `backfill_target_file_ids` 按名+大小回填。
- **已存在目录逐层补齐**：作品级 `_b_file_candidates` 只读核验 B 库实际文件，DB 标 synced 但 B 库缺失的自动重置重新复制（复用同一行、不新建、不删旧文件），已存在目录逐层复用不重复建。strict 模式因需逐任务确认暂停/恢复/跳过/取消，保持逐文件不变。
- 统计新增 `stats["copy_batches"]`（本轮批量批次数）。

### ② 分享中心分享管理（设计文档 §5.6/§5.7）
- **任务列表增强**：`GET /api/share/tasks` 新增 `work_key` 模糊过滤，返回 `priority`/`channel_targets`（推送目标数）/`share_dir_id`/`share_scope`/`scheduled_at`；前端加作品搜索框与推送目标列。
- **重建分享**：新增 `POST /api/share/tasks/{tid}/rebuild`，任务打回 planned、作废旧分享记录（历史保留）、清空链接/重试次数/错误、撤销未发送队列项，下一轮重新建链接并推送；前端任务表加「重建」按钮。
- **发布节奏配置**：新增 `GET/POST /api/share/schedule`，可配 `share_release_interval_seconds`（相邻任务释放间隔）+ 三队列当日配额 + 总分享/推送上限；run_cycle 按间隔顺延 `scheduled_at` 实现「按节奏释放」，0=不限（v1.1 行为不变）。
- **追更管理**：新增 `GET /api/share/followups`，按作品聚合「已推 N 次 / 更新 M 次 / 当前分享链接 / 最近推送」，前端加追更管理面板。
- **分享记录管理**：新增 `GET /api/share/records`，`share_records` 真相源当前/历史记录列表（作废原因/核验时间），前端加分享记录面板。
- 新增 `runtime_config` 键 `share_release_interval_seconds`（默认 0）。

### 验证与状态
- 全量 pytest **775 passed, 3 warnings**；新增 `tests/test_v120_bulk_copy_and_share_manage.py` 6 项（按目录批量合并、分片上限、rebuild 重建、追更聚合、节奏配置往返、work_key 过滤契约）；前端 build 通过。
- 升级前备份 `./db` 与 `./logs`；回滚见 `ROLLBACK.md`（可切回 `IMAGE_TAG=v1.1.0`）。

## v1.1.0 (2026-11-20)

按《四大模块重构开发设计与实施任务书》**100% 落地主链**：v1.0.0 只是「界面改名 + 影子登记 + 默认关闭」，本版推翻灰度模式，让分享中心真正接管发布主链，并修复真机 P0。用户已清空历史影视数据，本版不兼容旧灰度状态，升级后走全新机制。

### 真机 P0 修复
- **SQLite `database is locked` 根治**：`mirror.py` 英文名解析原在同一 Session 先 SELECT 建读快照、`await` TMDB/AI 网络、再 UPDATE 升级写事务，快照过期触发 `SQLITE_BUSY_SNAPSHOT`。改为网络 `await` 前 `commit()` 释放读事务，最终写入走 `_persist_english_title()`：独立短 Session + Core `UPDATE` + 8 次写锁退避重试，成功后回刷调用方 ORM 对象。
- **「先复制后批量改名」提速**：复制与改名彻底分阶段，`sync_rule()` 只负责 A→B 复制，英文名解析/批量改名在复制完成后的独立阶段执行，消除「边复制边改」观感与串行慢速。
- **strict skip/cancel 落库**：`mirror_batch.mark_sequence_status()` / `cancel_remaining()` 让暂停/跳过/取消在序列任务表留终态，不再只改统计。

### 四模块主链接管（默认启用）
- **`share_center_enabled` 默认 `true`**：分享中心从影子模式转为发布主链。生产者（`_enqueue_ready` / `process_change_events` / `publish_resource`）与消费者（publisher）全部走新链，任务接收确认 `submitted→accepted` 原子领取保留。
- **真相源 `share_records` 表**：同一 `work_key` 仅一条 `current_flag=1`（部分唯一索引），历史记录可保留多条；追更/恢复优先复用当前分享记录，不重复建分享。
- **三类队列**：`stock` 存量 / `fresh` 全新 / `followup` 追更，`ShareTask.queue_type` 归属 + 前端三队列筛选与总览卡片。
- **发布门禁与配额**：`can_publish()` 校验资源存在/识别状态/海报/追更原分享有效性/当日配额；配额按队列读 `stock|fresh|followup_daily_quota` 与 `push_daily_limit`；`force` 手动强推绕过海报门禁保持既有语义。
- **分享失败降级**：建分享失败不阻断推送，任务置 `ready` + 空链接仍提交分发中心，分享与推送彻底解耦。
- **事件总线 `events.py`**：新增 `mirror_events` / `resource_events` 持久化表，幂等生产/消费（MIRROR_COMPLETED/UPDATED/RESTORED/DELETED/FAILED、RESOURCE_NEW/EPISODE_ADDED/FILE_UPDATED/REMOVED/RESTORED）；`share_center` 后台 job 5s 一轮，`consume_resource_events()` 驱动下游刷新。
- **publisher 自驱动**：`process_queue` 内主动 `consume_resource_events()` + `run_cycle()`，「立即推送」不依赖定时 job 也能走新链。

### 两条锁定业务规则闭环
- **规则1 追更复用原链接**：`update/restore` 为独立 `ShareTask`（含 `parent_task_id`/`parent_event_id`），`share_url` 复用当前有效分享记录，不重建分享但再次推送。
- **规则2 B 库删除闭环**：`_reconcile_library` 对账删除时 `delete_share` + 取消 active ShareTask + `retire_share_record()` + 产 `RESOURCE_REMOVED`；A 库仍存在则镜像补齐 B 库，重新入库 `_enqueue_ready` 复活 cancelled first 任务重建分享推送。

### API / 前端
- 新增 `/api/share/center/status`（原 `/api/share/status` 与光鸭会话状态冲突已改名）返回 `counts`/`queues`/`share_records`；`/api/share/tasks` 返回 `queue_type`。
- 前端分享中心上移，加全新/存量/追更/有效分享四总览卡 + 三队列筛选；分页与状态周结合并。

### 验证与状态
- 全量 pytest **769 passed**；新增 `tests/test_v110_four_module_mainchain.py` 10 项（写锁独立 Session、三队列、ShareRecord 单例、门禁配额、追更复用、B库删除作废、cancelled 复活、事件幂等）；前端 build 通过。
- 升级前请备份 `./db` 与 `./logs`；回滚见 `ROLLBACK.md`（可切回 `IMAGE_TAG=v1.0.0`）。真机验收见 `VERIFICATION_CHECKLIST.md`。

## v1.0.0 (2026-11-20)

重大版本：从 v0.9.20 跨越式升级，合并「全项目整改（阶段一~七）」+「四模块重构」两批改动。所有高风险变更均为**可选/默认关闭**，灰度开关保证生产行为与 v0.9.20 一致。

### 全项目整改（阶段一~七）
- **严格顺序镜像引擎（路线 B）**：`sync_rule(strict=True)` 走 natural_key 自然排序 + DFS + 逐文件核验复制；批次/序列持久化；暂停/恢复/跳过/取消四操作；60s job 自动续跑。**默认 `strict=False` 走旧批量引擎，零回归**。控制 API `/api/mirror/batch/status|control`、`/api/mirror/run?strict=true`。
- **安全加固**：SPA 路径穿越封死（realpath 归属校验）；镜像锁 fencing token 防误接管；锁进度心跳 + 僵尸任务 5min 自愈；队列/转存进程锁；审计日志与 Bearer token 脱敏；弱口令拒绝；CI 最小权限 + Docker 非 root；后台 job 静默异常补日志。
- **性能**：N+1 → 批量 map（日志统计 28→7 次 SQL）；`runtime_config` 批量读取；前端 `load()` 并行；缓存 TTL + GC。10000 文件排序 <10ms。
- **业务闭环**：扫描状态落 DB + 重启恢复；求片 TMDB 元数据缓存；Bot 401/403 永久错误不重试、429 退避；投稿转存 30min 悬挂自愈。
- **UI**：深色主题（附加层，浅色默认不变）；任务中心第 10 入口（8 类任务纯聚合，零新增 API、不造假数）。9 个原 tab 全保留。

### 四模块重构（新链，默认关闭）
- **职责边界**：镜像同步（A→B 一致性）/ 资源库（识别入库出库，不分享）/ 分享中心（原推送队列前移：分享生命周期+排序+节奏+追更+推送准入+任务调度）/ 分发与互动中心（保持不动，只接收合格任务）。
- **数据层**：新增 `share_tasks` 表 + `push_queue` 6 交接列 + `distribution_events` 2 溯源列，幂等迁移不删旧列。
- **分享中心** `share_center.py`：任务状态机 planned→ready→submitted→accepted→published；first 整剧唯一、update 复用原链接但独立任务 ID、force 不去重；`submitted→accepted` 原子领取（任务接收确认）。
- **两条锁定规则**：① 一部剧只建一次整剧目录分享，更新复用原链接但再次推送；② B 库删除→取消分享出库→镜像补齐→重入库→重新分享推送。
- **灰度开关 `share_center_enabled=false`**：默认走旧链，行为与 v0.9.20 完全一致；真机验证后开启才切新链。
- 前端「推送队列」改名「分享中心」上移；新 API `/api/share/tasks|run|center/status|{id}/cancel`。

### 验证与状态
- 全量 pytest **758 passed ×2 稳定**；前端 build 通过；ASGI 端到端验证 health / share API 鉴权 / 路径穿越封死；真机验证阶段修复 `/api/share/status` 与光鸭会话状态端点的路由冲突（改名 `center/status`）。
- **真机验证（用户 NAS/Docker + 真实光鸭/TG）未随本版执行**，见 `VERIFICATION_CHECKLIST.md` 第 7 章（新链 10 项 P0）。因所有重大变更默认关闭，生产风险可控；真机通过后开启新链，如有问题发 v1.0.1 补丁。
- 升级前请备份 `./db` 与 `./logs`；回滚见 `ROLLBACK.md`（可切回 `IMAGE_TAG=v0.9.20`）。

## v0.9.21 (2026-11-20)

镜像同步卡死 / 英文名改不动的**根因修复与自愈加固**（源码验证阶段，未升版）。针对真机「新济公活佛尚未解析到英文剧名、148 个僵尸任务、改名端点 409」的诊断，逐条核对代码后**只修确实成立的 3 项**，纠正 1 项过时诊断，明确 2 项不动。

### 诊断核对（不盲从）
- **P0-1 token 快照竞态 code=117 — 诊断基于旧代码，当前已免疫，不改**。`guangya.py` 在 v0.9.15 #267 已实现：`_fresh_headers()` 每次请求用独立短会话从 DB 读最新 token（绕开 ORM identity map 缓存）、`headers` 改动态 property、遇 117 强制 refresh 重试一次；`create_dir`/`copy_file`/`rename_file` 全走 `_post_web`（每请求重建 header + 117 刷新），`list_files` 同样。用户建议的两种修法**正是现有实现**。148 个僵尸任务与 117 无当前代码因果，按僵尸自愈处理。
- **不建议动的两项 — 保持**：英文名解析链路（缓存→Resource→TMDB→AI→拼音四层兜底、6s/10s 硬超时、单作品只解析一次）实测三部剧均出英文，健壮；「按名+大小回填 fileId」设计正确（真实 HAR 证实复制响应不回传副本 ID）。

### 修复（3 项）
- **P0-2 镜像锁加进度心跳**：`_TimedMirrorLock` 的 `STALE_SECONDS` 语义从「持有起点」改为「距最后心跳」；新增 `heartbeat()`，长任务在复制/改名/轮询推进阶段打点，超过阈值无进展才判残留接管。`info()` 保留 `held_seconds`（前端契约不变）并新增 `idle_seconds`。**附带修正原并发 bug**：残留回收分支旧实现先 `release()` 再覆盖 owner，导致锁实际 unlocked、新持有者不互斥、`info()` 空 owner、finally release 抛 RuntimeError；改为直接覆盖状态接管、保持 locked。心跳经 `mirror.set_progress_heartbeat()` 注入，避免循环依赖。
- **P1-3 僵尸任务自愈**：新增 `reap_stale_mirror_tasks(db, stale_minutes)` + 后台 job `_job_mirror_task_reap`（每 5 分钟），把超过 30 分钟仍未终结的 `pending/running/unknown` 复制任务标 failed 并写明原因、回填 finished_at；镜像锁正被占用时跳过本轮避免误伤；幂等。
- **P1-4 报错文案区分状态**：新增纯函数 `untranslated_reason(lock_info, tmdb_ok, ai_ok)`，待翻译项原因按「被镜像任务占用（带 owner + held/idle 秒）> 配置缺失 > 部分配置 > 配置正常待重跑」分级，不再一律甩锅「补齐 TMDB/AI 配置」把排查带偏。

### 验证
- 新增 `tests/test_v0921_mirror_lock_and_zombie.py` 8 项（心跳防误收 / 无心跳回收 / 未持锁打点 / 僵尸标 failed / 未超时不误伤 / 幂等 / pending+unknown 覆盖 / 文案四态 + 诊断静态检查）。
- 全量 pytest **614 passed，1 warning**；专项与 v0.9.6 锁回归 20 passed。前端未改动。
- **状态**：源码验证阶段（commit `[skip ci]`，未升版未打 tag），等待用户真机验证 / 发版指令。

## v0.9.20 (2026-11-20)

管理后台登录安全：**修复「浏览器永久明文保存管理员密码、永不失效」的风险**，改为会话 token 登录 + 未活跃自动过期。用户选择 2 小时未活跃有效期、浏览器只存 token 不存明文密码。

### 问题
- 旧实现：`localStorage.setItem('ya_tg_password', 密码)` 永久明文保存，页面加载自动登录；后端每次请求只做 `X-Admin-Password` 明文比对，无会话、无过期、无法强制下线。浏览器/设备遗留的密码长期有效。

### 改造
- 新增 `admin_session.py`：内存会话表（token → last_active，monotonic 时钟），`create/read/touch/destroy/clear_all`。
  - 登录用 `ADMIN_PASSWORD` 换随机 token（`secrets.token_urlsafe(32)`），新增 `POST /api/auth/login`。
  - 受保护端点走 `X-Admin-Session`：每次请求 `touch` 刷新活跃时间；`GET /api/auth/session` **只读不续期**（避免前端轮询把会话永久保活，这正是 idle 语义的关键）。
  - `POST /api/auth/logout` 立即失效；`clear_all` 供改密码/重启强制全部下线。
  - 未活跃超时（`ADMIN_IDLE_MINUTES`，默认 120 分钟，范围 1~1440）后 token 服务端强制 401「登录已过期，请重新输入密码」。
- `check_admin` 改为双通道：token 主通道（带 idle 校验）+ 明文密码 `X-Admin-Password` 兼容通道（脚本/API/旧测试不破坏）。
- 前端：移除明文密码持久化（挂载时清理历史 `ya_tg_password`），只把 token 存 `localStorage`；`api()` 统一识别 401 会话过期 → 清 token 回登录页提示重新输入；登录框输密码后即清空内存变量；顶栏显示会话剩余时间（<5 分钟标红）；30s 只读轮询续显示、不续期。

### 验证
- 新增 `tests/test_v0920_admin_session.py` 13 项（登录换 token、token 访问、idle 到期 401、只读轮询不续期、登出失效、明文兼容、clear_all、idle 边界、前端静态）。
- 全量 pytest **607 passed，1 warning**；前端 build 成功。
- 并发 / 多实例提示：会话为进程内存态，进程重启需重新登录（安全预期）；多副本部署各实例会话不共享，需 sticky 会话或改共享存储（当前单进程部署不受影响）。

### 前端布局优化（同批）
- 「分发与互动中心」c 板块（TgtoDrive 项目联动）与 d 板块（投稿转存）从上下堆叠改为**左右并排两列**：CSS Grid `.link-modules`（`1fr 1fr`，gap 18px），列内表单单列、panel 不限宽；窄屏（<1100px）自动堆叠回单列。依据用户真机截图反馈「c、d 两个模块做并排更美观」。纯布局改动，不动任何配置/状态逻辑。

### v0.9.19 转存真机验证反馈
- 用户 2026-11-20 真机反馈「测试了转存跑通了」——v0.9.19 光鸭原生 API 转存链路已在真机跑通。用户未细述具体分享场景（他人分享 / 自建分享），此处按反馈如实记录，不擅自断言为「跨账号成功路径已闭环」。

## v0.9.19 (2026-11-20)

投稿转存路线纠偏：**去掉 v0.9.18 的 TGtoDrive 分发通道（中转群 / OpenAPI），改为审核通过后直接调用光鸭自身转存 API，把用户投稿保存到配置的目标目录 ID**。不再经过 TgtoDrive、不再依赖 Telegram Bot 转发。审核态与转存态仍然分离。

### 路线纠偏（用户拍板）
- 用户判定 v0.9.18「绕路了」：投稿本来就是光鸭分享链接，光鸭自己就有转存接口，没必要绕 TGtoDrive 中转群或个人账号万能转发。
- 彻底删除：`contribution_dispatch.py`、`ContributionDispatch` 表、`contribution_dispatch_mode`/`contribution_relay_chat_id`/`contribution_relay_template` 配置、旧 `tgto_contribute_bot_chat_id`（投稿转存监控 Bot chat_id）与 `forward_contribution_to_tgto()` Bot 私聊函数——这是 `USER_BOT_TO_BOT_DISABLED` 的根因链路。
- 新增 `ContributionRestore` 表 + `contribution_restore.py`：一条投稿至多一条转存任务（contribution_id 唯一），重复点通过不新建、success 不重跑、失败可重试、后台 job 30s 续跑（重启恢复）、删除投稿连带清理。

### 光鸭原生转存（接口契约全部来自取证，不猜测）
- 链路：`parse_share_reference()` 解析 `/s/<shareId>[_后缀]` → `POST /userres/v1/get_share_access_token {shareId,code}` → `POST /userres/v1/get_share_page_files_list {accessToken,cursor,...}` 列分享根文件 → `POST /userres/v1/restore_share {accessToken,fileIds,parentId,shareCode}` 转存到目标目录。
- 错误码按光鸭技能真实契约处理：200/201/202=分享失效、203/209=提取码错误、**204=SHARE_SELF_RESTORE（当前账号自建分享不可自转存，retryable=false）**；均给管理员可读提示，不静默吞、不盲目重试。
- **提交成功 ≠ 落库成功**：转存后分页列目标目录，按「文件名 + 大小」核对分享根文件全部到位才标 success；核对不到标 failed 并写明缺哪几项。重试前先核对，避免响应丢失导致重复转存。
- 修正 `contribution_links.py` 正则：真实分享链接 `/s/1970558251383148604_aey8...` 的 shareId 含下划线，旧正则会误判为非法链接。

### 配置 / 前端
- 在「分发与互动中心」TgtoDrive 联动模块旁新增独立「投稿转存」模块：`contribution_restore_enabled`（开关）+ `contribution_restore_target_dir_id`（目标目录 fileId）。
- 投稿表格「分发状态/分发方式」改为「转存状态/转存时间/尝试」，记录/重试按钮走 `/api/contributions/{cid}/restore[/retry]`；审核回执字段改为 `restore_ok/restore_result/restore_status`。
- TgtoDrive 板块只保留求片白名单联动，移除所有投稿分发/中转群/监控 chat_id UI 与文案。

### 验证
- 新增 `tests/test_v0919_contribution_restore.py` 15 项（含**真实 API 请求体契约测试**，验证非猜测参数）；删除 `tests/test_v0918_contribution_dispatch.py`；适配 v0913/v0916 两条旧转发断言。
- 全量 pytest **594 passed，1 warning**；前端 build 成功。
- 仍待真机：跨账号他人分享转存成功路径（手上无可信他人分享样本，取证文档已标注未验证）；当前账号自建分享按 `SHARE_SELF_RESTORE` 明确拒绝。

## v0.9.18.1 (2026-11-20)

发现列表「删除」语义修正（真机反馈：删除对群有效、对频道无效，且批量删除按钮缺失）。**纯交互修正，不动推送闸门/认证/白名单逻辑**。

### 删除语义纠正
- 真机现象：点删除提示「已删除」，但白名单里的频道（截图 `-1003749901817`）仍在列表；两条相同 ID 只删一条。
- 根因①：`discover_delete_chat` 删除时**错误地**把目标移出白名单路由、停用 Channel——与「删除只影响本列表」的语义冲突。
- 根因②：删掉 DiscoveredChat 行后，`discover_chats` 的白名单兜底 `_whitelist_configured_chats` 看到该频道仍在路由/Channel 配置里，又把它重新落库 → 表现为「删不掉」。
- 修复：`DiscoveredChat` 新增 `hidden` 标记（轻量迁移）。删除改为**打 hidden 标记**，同一 chat_id 的多行（不同 Bot / auto+whitelist 重复）一起隐藏；**绝不触碰白名单路由、Channel、Bot 已加入的 Telegram 群/频道**。`discover_chats` 隐藏 hidden 行且兜底不再复活它们。删除持久生效——普通新消息事件不自动恢复显示，只有管理员手动重新添加（或白名单里删掉后再次确认加入）才恢复，避免活跃频道来一条消息就复活。

### 批量删除按钮
- 新增 `POST /api/discover/chats/batch-delete`，勾选多行批量从列表移除（仅隐藏台账、不动白名单）。
- 前端工具栏加「批量从列表移除」按钮；删除确认文案改为「仅从此列表移除，不影响推送白名单与 Bot 已加入的群/频道；之后可手动输入 ID 或刷新重新加入」。

### 白名单按钮（逻辑不变，回归确认）
- 「加入/移出白名单」开关仍只作用于本项目推送路由与 Channel，与「从列表移除」彻底解耦；专项回归确认两条链路互不干扰。

### 验证
- 新增 `tests/test_v09181_discover_remove_semantics.py` 7 项（频道删后不被兜底复活、不动白名单/Channel、同 ID 多行一起隐藏、手动恢复、批量删除、白名单仍独立、前端按钮文案）。
- 更新 `test_v0914_discover_groups.py` 旧断言（旧逻辑断言删除会移出路由，现改为仅隐藏且路由保留）。
- 全量 pytest **596 passed，1 warning**；前端 build 成功。

## v0.9.18 (2026-11-20)

投稿链路重构：修复「审核已通过但转发被 Telegram 拒绝 `USER_BOT_TO_BOT_DISABLED`」，把**审核态与分发态彻底分离**，对用户投稿链接做**光鸭域名强校验**，分发支持**中转群（默认）/ OpenAPI** 双通道、失败可重试、重启可续处理。**不改推送闸门、不改认证、不虚构 TGtoDrive 能力**。

### 一、报错根因与修复方向
- 真机报错：`Bad Request: USER_BOT_TO_BOT_DISABLED`——旧 `forward_contribution_to_tgto()` 用交互 Bot 向 `tgto_contribute_bot_chat_id` **私聊**发消息，当该 chat 是 TGtoDrive Bot 私聊时，Telegram 禁止 Bot→Bot 通信直接拒绝。
- 结论：**不再 Bot→Bot 私聊**。改为两条通道（见第四节），旧函数保留仅作兼容、不再被审核流程调用。
- OpenAPI 能力核查：本地导出的完整 `tgto-openapi.json`（248 路径）**没有「提交光鸭分享链接即处理」的专用接口**；`/api/media/resources/transfer` 是「把已检索媒体资源转存到网盘」，入参 `candidate_item_id/slug/provider`、`share_url` 仅可选字段且标注 `inferred`（静态推导、未真机验证）。按需求决策树 → **无对应接口 → 默认走中转群**；OpenAPI 通道落地但需真机验证后再启用。

### 二、光鸭分享链接强校验
- 新增独立模块 `contribution_links.py`：仅接受 `guangyapan.com/s/<code>`（允许 `www.`/`m.`/裸域 + 查询串）；非光鸭链接不进入投稿后台、给用户明确提示「仅接受 guangyapan.com 的 /s/ 分享链接」。
- 覆盖投稿三条路径：`/投稿 剧名 链接`、Reply 会话态补链接、TMDB 候选点选后补链接。只给剧名（无链接）不误判，仍走候选流程。

### 三、审核态与分发态分离（核心）
- 新增 `ContributionDispatch` 表：`contribution_id` 唯一（一条投稿至多一条任务），状态 `pending/sending/submitted/failed/retry_wait`，独立于投稿 `status`。
- 审核通过：`handle_contribution` 先把投稿 `status=approved` **单独 commit**（分发成败绝不回退审核态），再幂等建任务并即时执行一次；重复点「通过」不新建、已 `submitted` 不自动重跑。
- 分发结果只回显管理员（`"分发未完成…可在分发列手动重试"`），**不写投稿备注、不发投稿用户**；用户只收到审核结论通知。
- off 模式：仅审核不建任务。删除投稿连带清理分发任务。

### 四、双通道分发 + 重试 + 续处理
- **relay（默认）**：交互 Bot 发消息到配置的中转群 chat_id（群内有 TGtoDrive 个人账号 + 万能转发），消息模板只含唯一投稿编号 `YATG-C-<id>`/资源名/链接/提取码，不含投稿人隐私；`ok=false` 如实判失败并提示「chat_id 必须是群，不要填 Bot 私聊」。
- **openapi**：调 `POST {tgto_base_url}/api/media/resources/transfer`（Bearer Token，仅传 `share_url`+`source`，不猜 `candidate_item_id/slug`），记录返回任务 id；HTTP 200 但 `success:false` 也判失败。原始响应脱敏（抹 token）后落 `last_response`。
- 新增端点：`GET /api/contributions/{cid}/dispatch`（分发记录+历史）、`POST /api/contributions/{cid}/dispatch/retry`（手动重试，已提交不重跑）。
- 后台 job `_job_contribution_dispatch`（30s）扫 `pending/retry_wait` 续跑，**进程重启后可恢复未完成任务**；进程内锁避免并发抢写。

### 五、后台界面与配置
- 投稿表格新增列：审核状态、分发状态（带错误 tooltip）、分发方式/时间；操作加「记录」「重试（失败时）」按钮。
- TgtoDrive 联动配置新增：分发方式（relay/openapi/off）、中转群 chat_id、中转消息模板（占位符 `{ref}/{title}/{share_url}/{code}`），随「保存 TgtoDrive 配置」生效。旧 `tgto_contribute_bot_chat_id` 标注弃用。

### 六、验证
- 新增 `tests/test_v0918_contribution_dispatch.py` **15 项**（强校验三路径、审核/分发分离、幂等防重复、中转成功无隐私、OpenAPI payload、重试、重启续处理、删除清理、前端静态等），覆盖需求 10 条验收点。
- 更新老测试假链接（`pan.example`/`alipan.com`/`share.example`）为合法光鸭链接（测试意图是投稿入库，与域名无关）；v089 guard 计数随 v0.9.17.2 两个定向重试端点从 4→6。
- 全量 pytest **589 passed，1 warning**；前端 build 成功（JS 1,098.96 kB）。
- 真机待验（🟡）：中转群送达 + TGtoDrive 个人账号万能转发识别光鸭链接、OpenAPI transfer 接口真实字段/响应——本机连不上用户 TGtoDrive 实例（502），须在真机确认后再决定长期走哪条通道。

## v0.9.17.1 (2026-11-20)

v0.9.17 上线后真机反馈三项交互问题：白名单开关状态错乱、已退出目标仍可选推送、求片列表同影视重复。**不改推送闸门、不改认证、不虚构能力**。

### 一、白名单开关无效 / 点删除反而触发开关（#282）
- 真机反馈：发现列表点白名单开关无反应/弹回；点同行的「删除」反而让开关状态跳变。
- 根因①（传值相反）：`el-switch` 用 `v-model` 绑定 `row.in_whitelist`，`@change` 触发时 v-model 已翻转成新值，但处理函数内 `const prev = c.in_whitelist`（已是新值）后又发 `!prev`（旧值）给后端——后端收到的永远是相反状态，开关自然弹回。
- 根因②（DOM 复用错位）：`el-table` 未设 `row-key`，删除/筛选重排后 Vue 按数组索引复用行组件，`el-switch` 内部状态残留到别的行，视觉上像「删除触发了开关」。
- 修复：开关改受控绑定 `:model-value` + `@change="v => toggleDiscoverWhitelist(row, v)"`，显式用新值发请求、成功以回执为准、失败回滚；表格加 `row-key="id"`；同作品目标键改用真实 id 不按索引。

### 二、已退出 / Bot 不在群的目标仍可选推送（#283）
- 真机反馈：勾了「显示已退出」后，「光鸭云盘资源分享群」显示 `成员状态=已退出`、`权限=Bot 不在群`，但下方目录路由「额外推送目标」下拉仍能选中它推送。
- 修复①（前端）：下拉 `el-option` 只列 `isPushableDisc()` 为真的目标——过滤 `active=false`、`member_status in (left,kicked)`、`perm_status=not_member`。
- 修复②（后端护栏）：新增 `_inactive_discover_reason()`，`discover_set_whitelist` 加入分支与 `discover_test_push` 对**明确**已退出/不在群的目标直接拒绝并给可操作提示（生成授权链接加回 Bot / 频道设管理员）；`unknown`（尚未检查权限/从配置落库）放行，不误伤新目标。

### 三、求片列表同影视重复（#284）
- 真机反馈：求片列表同一条影视重复显示。
- 修复：与投稿去重对称——新增 `upsert_media_request()`，dedup_key 复用 `tgto.keyword_id()`（与白名单规则 id 一一对应），重复求片不新增行、`submit_count+1`、刷新最近提交用户与时间；保留 `review_status`/`status`（已采纳/已拒绝/已同步不被冲掉）；后台列表 `×N` 标记、用户侧提示「已合并登记（累计 N 次）」。新增 4 字段（`submit_count/last_tg_user_id/last_tg_username/last_submitted_at`）走 `db.py` 轻量迁移。

### 四、验证
- 专项 `tests/test_v0916_bot_message_guard_and_discover.py` 增至 **34 项**（新增白名单拦截/测试推送拦截/去重计数/前端源码断言等 7 项）。
- 全量 pytest **564 passed，1 warning**；前端 build 成功。

## v0.9.17 (2026-11-20)

v0.9.16 真机热修合集：修复「发现/刷新」白名单目标点操作报「目标不存在」、成员状态与权限自相矛盾、白名单开关弹回、投稿审核通过不转发监控 Bot、求片参数未写入 TgtoDrive、投稿同作品多条待审批。**不重构、不改推送闸门、不改认证、不虚构扫描能力**。

### 一、白名单兜底目标落库为真实记录（#279 热修）
- 真机反馈：发现列表出现 `route-group:-1003708133864` 这类目标，点任一操作按钮报「目标不存在」。根因是 v0.9.16 的 `discover_chats()` 把白名单/目录路由里配置的目标以**虚拟行 `id=0`** 返回，前端带着 id=0 调 `/api/discover/chats/{cid}/permission|whitelist|test|DELETE`，后端 `db.get(DiscoveredChat, 0)` 恒为 None → 404。
- 修复：这些目标改为**真正落库** `DiscoveredChat`（`source=whitelist`，bot_id=主交互 Bot），用 `db.flush()` 取真实主键后返回；`bot_id+chat_id` 唯一保证重复发现不重复落库、不覆盖真实标题；按 `chat_id` 去重。`permission` / `whitelist` / `test` / `delete` 四个端点按真实 id 正常工作。
- 标题清理：目录路由 target_name 的占位串（`route-group:<id>` 等 `route-` 前缀或等于 chat_id）不再当展示名，留空由前端回退显示 chat_id。
- 无需数据迁移：v0.9.16 未落库的虚拟行在升级后首次打开发现页时自动补落库。

### 二、成员状态与权限状态一致性
- 真机反馈：目标「成员状态=已加入」却同时提示「Bot 不在群」（用户已设 Bot 为管理员、测试消息可通）。
- 修复：`check_chat_permission()` 回传 `member_status`；`discover_check_permission()` 在判 `not_member` 时同步 `member_status=left`，拿到真实 ChatMember.status 时回写；`_discovered_row()` 展示层以权限为准校正成员状态（不改库，事件更新后自然恢复）。

### 三、白名单开关打开后弹回关闭
- 根因：路由表硬上限 10 条（`push_routes_raw()` 只读 `raw[:10]`），从发现页加第 11 条被静默截断，列表校正把 `in_whitelist` 改回 false。
- 修复：加入白名单时优先并入已有 `dir_id=""` 的整库通配路由 targets；无通配且已满 10 条时明确返回 400 与可操作提示；前端 `toggleDiscoverWhitelist()` 失败回滚开关。

### 四、投稿审核通过未转发到监控 Bot（#279 后续）
- 根因：`handle_contribution()` 用 `except: pass` 吞掉转发异常、`forward_contribution_to_tgto()` 未检查 Telegram `ok=false`，用户「备注无任何字样」。
- 修复：转发成功/失败/异常一律写 note 并随回执回显；检查 `ok=false` 并带出 `description`；前端审核通过时展示转发结果或失败原因。

### 五、求片审核通过参数未写入 TgtoDrive（#280）
- 真机反馈：求片采纳后前端提示成功，去 TgtoDrive 却发现规则没变/缺年份。
- 定位：① 前端 `handleMediaRequest` 采纳后无条件弹成功，完全忽略后端 `sync` 诊断；② 命令式 `/求片 剧名 ID` 登记不带年份、`_tmdb_meta()` 不补 year，真机规则 `year=""`/`include_year=False`；③ 真机样本 `kw_297253_1` 的 `source=tmdb`，`upsert_keyword()` 对非 `ya-tg` 来源直接 conflict 不写（护栏，保留）——但原因被前端吞掉。
- 修复：`_tmdb_meta()` 补 `year` 并在写入前用它补全；`upsert_keyword()` 回执带 `status/applied` 参数快照与 conflict `detail`；`handle_media_request()` 把真实成功/失败原因写 note 并回传 `sync_ok/sync/sync_note/applied`；前端按 `sync_ok` 分别展示写入参数或失败原因。

### 六、投稿同作品去重合并计数（#281）
- 真机反馈：同一影视被多人投稿，后台出现多条待审批。
- 修复：新增 `upsert_contribution()` 统一三处投稿入口——按 `dedup_key`（优先 `tmdb:ID:类型`，无 TMDB 回退规范化标题）去重；重复投稿不新增行，`submit_count+1`、刷新最新链接/投稿人，pending 行保持待审批、已结案行不动原审批结论；用户侧提示「已合并登记（累计 N 次）」。新增字段 `dedup_key/submit_count/last_share_url/last_tg_user_id/last_submitted_at`（`db.py` 轻量迁移，老库默认 1/空）；后台列表显示 `×N` 合并标记。
- 决策点：已结案投稿被重复投时**不重开审批**（只计数）；如需改为重开，把 `upsert_contribution()` 命中分支改为重置 `status=pending` 即可。

### 七、验证
- 专项 `tests/test_v0916_bot_message_guard_and_discover.py` 增至 **27 项**：新增白名单落库/幂等、成员状态一致性、路由满额弹回、Telegram `ok=false`、转发异常写 note、TMDB year 补全、upsert 参数快照、conflict 回显、去重键逻辑、重复投稿合并计数、结案状态保持、API 计数回显。
- 全量 pytest **557 passed，1 warning**；前端 build 成功。

## v0.9.16 (2026-11-20)

v0.9.15 真机反馈三项修复：Bot 交互边界收紧（非指令内容不再误登记投稿）、Bot 用户名自动读取与复制兼容、群/频道发现列表兜底与诚实诊断。**不重构、不改推送闸门、不改认证、不虚构扫描能力**。

### 一、非指令内容不得自动登记投稿（#277）
- 真机反馈：用户发送 startgroup 授权链接或任意分享链接给 Bot，被回复「已收到资源并登记投稿」。根因是 `handle_text()` 末尾无条件 `if _SHARE_URL.search(raw): _register_link_contribution()`，把任意裸链接当投稿落库。
- 修复：删除「裸链接自动投稿」分支及废弃的 `_register_link_contribution()`。新增统一常量 `_UNRECOGNIZED_HINT`，非指令/非会话态内容一律回 `unrecognized` 纠正提示（点菜单或发 /求片 /投稿 /搜索 /打赏 /help，交互中按提示输入，回复「结束」退出），并附主菜单键盘。投稿仅保留三条合法路径：`/投稿 剧名 [链接]`、Reply 投稿会话态输入、`_pick` TMDB 候选点选后补链接。菜单 CB_CONTRIB 文案同步去掉「直接发链接自动登记」引导。

### 二、Bot 用户名自动读取与复制失败（#278）
- 真机反馈：①「Bot 用户名」输入框留空不自动读取，自动发现 Bot 下拉需先手填用户名才有选项；②复制用户名/授权链接报「复制失败」。
- 修复①：`POST /api/discover/invite-link` 的 `getMe` 成功后把权威 username 回写 `interaction_bot_username` 配置（前端生成链接后回填输入框显示）；前端 `load()` 加载交互配置后立即 `syncDiscBots()`，下拉初次进入即有选项，不再依赖手填用户名。
- 修复②：`copyText()` 增加 `document.execCommand('copy')`（隐藏 textarea）fallback，局域网 HTTP 访问不再因 `navigator.clipboard` 不可用而失败；异步 Clipboard API 作为次选，两者都失败才提示手动选中。

### 三、群/频道已有消息却发现不到（#279）
- 真机反馈：群内 10:05/10:06/11:26 有消息且 @Bot，点「发现/刷新」仍显示「新增发现 0 个目标」、列表空。
- 诚实定位：Telegram `getUpdates` 只下发未确认的新事件，后台 `_job_bot_poll` 每 10 秒已消费并推进 offset，历史消息无法重放；隐私模式下普通群消息不下发。**Telegram 无「列出 Bot 已加入全部群」接口，无法真正回溯历史成员**——不虚构扫描发现数。
- 修复①：`discover_chats()` 增加 `_whitelist_configured_chats()`，把已在 channels 表、目录路由 targets、旧版配置白名单里登记的**真实 chat_id**（管理员确认过、正在推送的目标）合并进统一列表（`source=whitelist`、`in_whitelist=true`），已发现记录优先、按 chat_id 去重，避免对着空列表反复点刷新。
- 修复②：`discover_refresh()` 在未新增发现且无手动添加时返回 `diagnosis` 字段，按未配置 Token / 409 冲突 / 轮询异常 / 正常无新事件分类说明原因与操作路径（群内 @Bot 发消息、设管理员、私有群发 /id），前端用单一提示链如实展示，不再弹「新增发现 0」误导。

### 四、验证
- 新增专项 `tests/test_v0916_bot_message_guard_and_discover.py`（12 项）：裸 startgroup 链接/裸分享链接/裸文字不投稿、纠正提示含菜单引导、会话态投稿与候选补链接仍可用、getMe 用户名回写与 @ 剥离、copy fallback 源码、白名单目标合并、诊断字段返回。
- 专项 12 passed；全量 pytest 542 passed；前端 build 成功。

## v0.9.15 (2026-11-20)

大批量剧集任务稳定性专项：修复光鸭写接口 `code=117 无效token` 竞态、TgtoDrive 白名单规则缺 TMDB 元数据、推理模型 AI 翻译失败三个根因，剧集未翻译是前两者的连锁后果。**不改 A→B 镜像主链路语义、不改认证协议、不改推送闸门，海报仍优先**。

### 一、WebFiles token 快照竞态 → code=117（#267）
- 真机反馈：长同步任务几十分钟内 `create_dir` / `copy_file` 大面积 `code=117 无效token`，降级标准名仍失败；但当前 DB token 实测 `list_files("*")` 成功、审计显示每 60 秒定时刷新从未中断。根因不是登录失效，而是 `GuangYaWebFiles.__init__` 把 token 快照进 `self.headers`，长任务跨过后台 `_job_token_refresh` 刷新点后，光鸭签发新 token 使旧 token 作废，运行中的对象 header 停在旧值 → 写接口全 117。
- 修复：token 不再快照。`_fresh_headers()` 每次请求前用**独立短会话**从库里读最新凭证重建 header，绕开长任务 session 的 ORM identity map 缓存（直接 `db.get(AuthToken,1)` 会命中旧对象）；`headers` 只读属性保留兼容旧调用，同样每次取最新值。
- `list_files` / `_post_web` 遇 `code=117` 时调 `_refresh_token()`（独立短会话 `refresh(force=True)`，不污染长任务未提交事务）强制刷新并重建 header 重试，**只重试一次**避免循环；刷新后仍 117 则按登录失效抛错。

### 二、TgtoDrive 白名单规则缺 TMDB 元数据（#268）
- 真机反馈：求片审核写入的规则在 TgtoDrive 前端显示「正在匹配 TMDB」，手动添加的显示「已匹配」。根因是 `tgto.build_rule()` 把 `poster_path/poster_url/backdrop_path/backdrop_url/overview/original_title` 写死空串，从不查详情；TgtoDrive 前端据这些字段是否为空判定匹配状态。
- 修复：`build_rule()` 新增六个可选元数据参数（默认空串，旧调用兼容）；`upsert_keyword()` 写入前调 `_tmdb_meta()` 用 `tmdb.detail()`（SCAN 场景限流）补全海报/背景/简介/原名，并拼好 `poster_url`（w500）/ `backdrop_url`（w780）；更新已有规则时同步覆盖这些字段。TMDB 未配密钥或查询失败一律安全降级为空串，不阻断求片审核入库。存量规则需重新采纳一次（或 TgtoDrive 后台补跑匹配）才会补上元数据。

### 三、推理模型 AI 翻译失败（#269）
- 真机反馈：配置 `deepseek-v4.1-flash` 后「测试连接」成功，但翻译报「AI 未返回 JSON 结果，已降级到本地识别」。根因是推理模型先烧 `reasoning_tokens`，`translate_title` 硬编码 `max_tokens=200` 被推理吃光，`content` 为空；连接测试用极简提示+独立调用不经过这条路径所以能过。
- 修复：`_chat()` 取内容时 `content` 为空则回退 `message.reasoning_content` 再抽 JSON，兼容纯推理模型；token 预算默认 300→600、消歧 180→600、翻译 200→600。

### 四、剧集未翻译（bug 3，连锁）
- 无需单独代码改动：新入库作品 english_title 全空、Resource 未识别，是 bug 1&2（117 卡住复制 → B 库无实体 → 走不到改名/识别）叠加 `ai_enabled=false` 的连锁后果。修复 117 与 AI 推理模型后，改名链路（TMDB en-US → AI 直译 → 拼音兜底）即可自愈；存量空 english_title 通过「重新解析英文名并改名」(force) 清掉缓存重跑补齐。

### 五、自动发现增强：事件驱动 + /id + 智能添加 + 官方加群（#271-#276，与三处根治修复合并发版）
- 背景：上一版只能从普通群消息发现，私有群/无公开用户名群拿不到 Chat ID、点「发现」看不到已入群目标。本次改为事件驱动登记并补齐手动与加群入口。**保持单主交互 Bot 轮询**（用户确认「主bot即可」），发现记录仍按 bot_id 隔离；Telegram 无「列出已加入全部群」接口，不做历史枚举、不虚构扫描成功数。
- `allowed_updates` 补齐 `my_chat_member` / `channel_post`（原代码读了 channel_post 却未声明，实际收不到）；新增 `ProcessedUpdate` 幂等表（update_id + bot_id），**处理成功后才推进 offset**，失败/重复事件不冒进，服务重启续处理、重复投递不重复记录；409 Conflict / 429 限流 / 5xx 分类记录到 `bot_poll_error_<bot_id>`，不输出 token。
- `my_chat_member`：Bot 被拉入普通群/超级群/频道即登记 chat ID / 名称 / 类型 / 成员状态 / Bot 归属 / 发现时间；被移出或退出只标记 `left`/`kicked`、保留历史不删，并即时把发送权限置为 not_member。
- `channel_post`：频道新消息自动发现频道并更新最后活动；`message`：群消息更新最后活动。
- 私有群 `/id`（含 `/id@BotUsername`）：群内发 `/id` 即按当前 Bot 关联登记群信息并回复「群组名称/ID/类型/Bot」，不自动加白名单；即使 Bot 无发送权限也先落库。**修复**：`/id` 消息统一由 `_handle_id_command` 登记，`poll_once` 跳过通用登记，避免 autoflush=False 下双 pending 行触发 (bot_id,chat_id) UNIQUE 冲突。
- 智能添加：数字 ID / `@username` / `https://t.me/xxx` 调 `getChat` 拿真实元数据落库；`t.me/+xxx` / `t.me/joinchat/xxx` 私有邀请链接明确提示用 `/id`、不解析不写入；错误按 ID 格式 / Bot 无权 / 目标不存在 / API 失败分类回显。
- startgroup 官方授权链接（#276）：Bot API 无「主动加群」接口、邀请链接只对真人有效，唯一合规机制是 `https://t.me/<bot_username>?startgroup=<payload>`。`get_bot_username()` 调 `getMe` 动态取 Bot 用户名（可配置 `interaction_bot_username` 兜底），payload=`yg_<时间36进制>_<8位随机>`（短期随机、不含 token）；`POST /api/discover/invite-link` 支持指定 bot_id 多 Bot 独立生成，返回授权链接/用户名/有效期/频道引导。用户点链接在 Telegram 自选群添加，Bot 入群后由 my_chat_member 自动登记，**不自动加白名单**。频道不走 startgroup，前端提供「添加 Bot 为管理员并授予发布权限」引导。
- 发现页 UI：手动智能输入框（提示「群组 ID / @用户名 / Telegram 链接」）、类型/Bot 筛选 + 关键词搜索、全选 + 批量加入/移出白名单、Username / 成员状态 / 权限 / 最后活动列、空状态文案改为「暂无发现记录。请确保 Bot 已加入群组，并等待收到成员状态变化或新消息事件。」、409 轮询冲突提示、加群/频道双引导卡 + 复制用户名/授权链接。
- 数据库迁移：`discovered_chats` 新增 `member_status` / `bot_username` / `last_update_id` / `updated_at` 列（`db.py` 的 `_COLUMNS` 自动补列），新增 `processed_updates` 表（`Base.metadata.create_all` 自动建表），均不清空既有数据。

### 六、验证
- 新增专项测试 `tests/test_v0915_discover_enhance.py`（26 项）：覆盖 my_chat_member 入群（普通群/超级群/频道）、被移出只标记不删、私有群 /id 登记、智能添加三种输入、私有邀请链接拒绝、update_id 幂等、多 Bot 同群隔离、一个 Bot 退出不影响其它、offset 成功后才推进、409 不推进、allowed_updates 完整、channel_post 发现、startgroup URL/payload/getMe/多 Bot/兜底/无 Token/频道引导。
- 全量 pytest 与前端 build 门禁见下方版本收尾记录。

## v0.9.14 (2026-11-20)

新增「自动发现群组 / 统一推送目标管理」：Bot 收到群消息自动记录群 ID / 名称 / 类型，管理员在页面勾选即可加入推送白名单、检查 Bot 发送权限、测试推送；目录路由支持一个目录绑定多个频道/群。**不改 A→B 镜像主链路、不改认证协议、不改推送闸门语义，海报仍优先**。

### 一、自动发现群组（#256）
- 新增 `discovered_chats` 表（bot_id + chat_id 唯一）：记录 chat_id、群/频道名称、Telegram 原生 chat_type（group/supergroup/channel）、公开用户名、来源（auto/manual）、权限检查缓存、首次/末次出现时间与消息数。
- `bot_listener.poll_once()` 收到群/超级群/频道消息即 upsert 进发现池（放在使用限制检查之前，被限制用户的群也会被记录）；私聊不记录。发现写入 `flush=False`，由 poll_once 末尾统一 commit，避免跨 await 持写事务触发 `database is locked`。
- `record_discovered_chat()` 同一 bot+chat 幂等，累加消息数、刷新名称，`manual` 来源不被自动流水覆盖。
- **Telegram 客观边界**：官方无「列出 Bot 已加入全部群」接口，只能从更新里的新消息发现；自动发现需 Bot 已入群 + 群内有新消息，开了隐私模式需设 Bot 为管理员或 @Bot 发言。管理页已明确提示。

### 二、Bot 发送权限检查（#256）
- `check_chat_permission()` 用 `getChatMember(chat_id, Bot 自身 ID)` 判定：Bot ID 从 token 冒号前解析，异常时回退 `getMe`。频道需 creator/administrator 且 `can_post_messages`；群的 creator 必可发、administrator/member 缺省可发（Telegram `ChatMemberMember` 不带 `can_send_messages` 字段，不能因缺字段误判为无权限）、restricted 才严格看 `can_send_messages`，left/kicked 判为不在群。结果带缓存回写 `discovered_chats`。
- 检查失败一律返回 unknown/no_permission，不误判为有权限；「检查权限」按钮单独触发，`/api/discover/chats/{id}/permission`。

### 三、统一推送目标管理（#258）
- `GET /api/discover/chats` 统一列表（发现 + 手动 + 权限/白名单状态），白名单状态以目录路由表实际引用为准实时校正，避免台账与真相源不一致。
- `POST /api/discover/refresh` 触发一次 poll_once 拉取更新（复用 offset 不丢消息），并可手动登记 ID 或 @用户名/公开链接（归一为 @username 形式，Telegram sendMessage 原生支持）。
- `POST /api/discover/chats/{id}/whitelist` 勾选加入/移出：加入时确保有启用 Channel 落点并向路由表追加目标；移出时从所有路由移除、停用 Channel。`DELETE` 删除目标并联动清理。`POST .../test` 直接向该群/频道发测试消息（复用现有测试链）。
- 管理页新增「自动发现群组 · 统一推送目标」卡片：表格统一显示目标 / 类型徽章（普通群·超级群·频道）/ 来源 / Bot / 权限状态 / 白名单开关 / 检查·测试·删除操作。

### 四、目录路由多目标（#257）
- 路由项新增 `targets:[{kind, chat_id, name}]`，一个目录可同时绑定多个频道/群；`push_routes_raw` / `push_routes` 优先展开 targets，缺 targets 时回退老的 channel_id/group_id 双字段，老数据与老前端兼容。
- `push_routes_save` 归一化 targets、跨路由按 chat_id 复用 Channel；管理页路由卡新增「+ 添加推送目标（多目标）」，可从已发现目标下拉选取或手填 chat_id。

### 五、验证与新配置项
- 新增专项测试 `tests/test_v0914_discover_groups.py`（18 项）：发现幂等/类型过滤、poll_once 接入、getChatMember 权限判定（群/频道/离开、普通成员缺省可发）、多目标展开与兼容、白名单勾选/删除联动、前端 UI 静态断言。
- 无新增运行时配置项（发现台账落库、权限检查按需触发）。全量 pytest 与前端 build 门禁见下方版本收尾记录。

## v0.9.13 (2026-11-20)

6 项优化合集：搜索卡片 HTML 外泄修复、项目图标进浏览器/管理页、手机端卡片防溢出、刷新保持当前页、删除无用审核中心，以及 TgtoDrive 频道监控白名单联动（求片审核写入 / 删单联动移除 / 投稿审核转发）。**不改 A→B 镜像主链路、不改认证协议，海报仍优先**。

### 一、Bot 搜索卡片 HTML 代码外泄修复
- 真机反馈：私聊搜索返回的卡片把 `<b>片名</b>`、`<a href="...">频道</a>` 等标签当纯文本显示，海报却正常。根因是搜索卡片复用 `publisher._build_message()` 渲染出 HTML，但 `bot_listener._send_photo()` 的 `sendPhoto` 未带 `parse_mode: HTML`（正式推送的 `_send_telegram()` 已带）。
- 修复：`_send_photo()` 新增 `parse_mode` 参数，`_send_search_cards()` 传 `HTML`；无海报降级 `sendMessage`、图片失败降级纯文字两条分支都保留 parse_mode。打赏 caption 是纯文本，保持默认不带 parse_mode，避免文案里的 `< >` 触发 Telegram 解析错误。

### 二、项目图标接入浏览器 / 管理页
- `frontend/public/` 新增 `logo.svg` / `logo.png` / `favicon.png`（由 `assets/` 复制），`index.html` 加 `<link rel="icon">`（SVG + PNG 兜底）+ `apple-touch-icon`，theme-color 改光鸭橙 `#FF6800`。
- 管理页侧栏品牌区与登录页的 `YT` 文字标记换成 `<img class="brand-logo" src="/logo.svg">`，并补响应式尺寸（窄屏 30px）。

### 三、手机端卡片防溢出
- grid 子项默认 `min-width:auto` 会被内容撑破：统一给 `.stats-cards / .pipeline-flow / .manage-grid / .stat-grid / .media-grid / .form-grid / .two-col / .three-col` 及其子项加 `min-width:0`，面板/统计卡 `overflow:hidden`，长文本 `overflow-wrap:anywhere`。
- 5 列统计/进度条在 ≤1100px 降为 3 列、≤680px 降为 2 列，表格统一横向滚动，不再顶出屏幕。

### 四、刷新保持当前页面
- `tab` 从 `ref('概览')` 改为 localStorage（`ya_tg_current_tab`）读写，统一走 `setTab()`；导航点击与 TMDB 报错跳转都改为 `setTab()`。历史残留的「审核中心」值自动回退到概览。

### 五、删除审核中心模块
- 删除「分发与互动」导航组的「审核中心」项与对应 section（该模块已无用）；后端 `/api/review/*` 与概览队列分布计数保留，不影响现有数据。

### 六、TgtoDrive 频道监控白名单联动（核心）
参考 embyhub `tg_whitelist_sync` 插件实测契约（`docs/tg-whitelist-sync-design.md` 4.5/4.5.1/第九节）移植，确认频道监控白名单即 `visual-filter` 的 `ENV_FILTER_GUANGYA` 场景规则。
- **字段契约**：分辨率 `resolution`（4k/1080p/720p/all）、画面效果 `effect`（all/dolby/hdr/sdr）、必含关键词 `required_keyword` + 开关 `include_required_keyword`（值+开关必须同时写，否则后端不编译进正则）。真机样本确认 `resolution` 取 `4k`/`all`、`effect` 取 `all`。提供中文下拉值→真机英文值的归一化映射。
- **求片联动（审核通过才写）**：改动此前"提交即写白名单"的行为——Bot 提交 / 候选点选只登记 `pending`，白名单写入后移到管理员「采纳」时执行，携带 a/b/c 字段；拒绝时若此前已同步则联动移除本项目规则。同步成功/失败只写后台 note，绝不发给用户。
- **删单联动**：删除求片端点改为 async，联动移除白名单。安全护栏对齐 embyhub：只删 `source=ya-tg` 且 id 匹配 `kw_<tmdb>_<season>` 的规则，GET 失败/结构未知/未命中一律不 POST，绝不覆盖/清空 TgtoDrive 原有关键词。
- **投稿联动**：管理员「通过」投稿后，把分享链接转发到配置的 TgtoDrive 绑定 Bot chat_id（用交互 Bot 发送），由监控 Bot 转存；未配置或失败只写后台 note，不影响审核与用户通知。
- **OpenAPI 边界**：`POST /api/media/resources/transfer` 字段由静态分析推导、未验证必填性，本版不直接调用，走"转发给监控 Bot"路径；真实端点以真机为准。
- 新增配置项：`tgto_rule_resolution` / `tgto_rule_effect` / `tgto_rule_required_keyword` / `tgto_contribute_bot_chat_id`（管理页 c 板块填入 + 独立「保存 TgtoDrive 配置」按钮）。
- **待真机验证**：白名单写入与投稿转发需连真实 TgtoDrive 实例验证；沙箱内只用模拟契约测试覆盖，需求矩阵标 🟡。

### 七、测试
- 新增 `tests/test_v0913_front_fixes_tgto_link.py`（13 项）：parse_mode、图标/favicon、tab 持久化、审核中心删除、响应式、a/b/c 字段契约与配置注入、删单联动护栏、审核/删除/投稿钩子。
- 更新 `test_v080`（提交改 pending）、`test_v098_heal_b`（删除端点改 async、提交态断言）、`test_v098_tmdb_candidates`（补 flush）。
- 全量 pytest 476 passed；前端 build 成功。

### 镜像

v0.9.11 发布后的全量优化合集：低风险性能精简、消息跳转标签化 + 图标 + 文档开源声明，以及 Bot 搜索/打赏交互升级。**不改 A→B 镜像主链路、不改认证协议、不私聊刷屏，海报仍优先**。

### 一、低风险性能精简（全链路体检后，不改任何功能行为）
基于真机全链路体检（两天 106 批扫描、识别 0、入队 0）做两项纯内部优化，**输出与语义完全不变**：
- **scanner 扫描写放大**：`_upsert_resource()` 把 `scanned_at` 从每轮无条件写入改为仅「新建或指纹（size:utime）变化」时更新。该字段全项目只写不读，未变文件不再被标记 dirty，稳定态不再产生 N 条无效 UPDATE（真机约 3400 次/两天），WAL 膨胀随之收敛；thumbnail 等字段照常刷新、变更事件/revision 逻辑不变。
- **队列作品去重 O(N·M)→O(N)**：`process_queue()` 原对每条 pending 都按 `channel_id` 扫全部 sent、逐条 `db.get(Resource)`+算作品键；改为轮开始一次性预构建「本频道 sent 的作品键→队列 id」映射，循环内 O(1) 命中。作品键只依赖 `share_dir_id/tmdb_id/id`（识别阶段固定、发送阶段只写 share_url），本轮新发出的项即时写回映射，**保证同一轮内后续同作品单集仍命中去重、不重复推送**。
- **明确未做**（会改变行为或零收益，不属"不影响功能"）：合并 global_scan 与镜像定时调度（会连带丢内容更新群推，需先做发布决策解耦）；扫描目录 mtime 指纹跳过（漏判会漏新文件）；finish_status 回填缓存（会延迟"连载→完结"状态更新）；分页 100→50 统一（终止条件与页大小绑定且真机仅 32 文件不翻页，改动有漏扫风险）；idle 风控参数下调（需真机 429 数据支撑）。
- 新增 `tests/test_v09111_lowrisk_optimizations.py`（4 项，含"同轮新 sent 可见性"防重复推送回归锁）。

### 二、消息跳转改标签超链接 + 项目图标 + 文档开源声明
- **跳转按钮改标签式超链接**：用户真机截图反馈——「频道 / 群聊 / 投稿·求片」三个灰底 inline 按钮观感重，改成正文里可点击的标签式文字。`_build_message()` 对所有模板统一追加三个 `<a href>` 标签（新文案「频道 / 群聊 / 投稿·求片」，用 `·` 同一行分隔、留空不输出）；`_send_telegram()` 的 inline 键盘只保留「📥 获取资源」。回滚 v0.9.11 的并排按钮方案，测试同步更新。
- **项目图标**：参考光鸭 logo 的品牌基因（橙色圆角方块 + 暖色渐变），融合 Telegram 纸飞机（推送）与播放三角（影视），新增 `assets/logo.svg`（矢量源）+ `logo.png`（512）+ `favicon-128.png`，README 顶部展示。
- **管理页 GitHub 链接**：侧边栏版本号处增加项目 GitHub 仓库链接（新窗口打开）。
- **README 重写**：从 428 行精简到约 150 行——去掉塞在功能表里的逐版本小更新，改为精简功能概览 + 快速开始 + 常见问题的结构；新增显眼的「开源许可与版权声明」（版权所有、严禁商业用途、个人非商用允许），置顶 logo。版本历史仍指向 CHANGELOG。

### 三、Bot 搜索会话化 + 转发已推送卡片
- 用户反馈：用户界面「搜索」仍要打 `/搜索 关键词`，没有像求片那样直接输入；搜索结果只有文件名，不返回之前推送过的卡片。
- 修复：新增 `FLOW_SEARCH`，点 Reply 键盘「搜索」或 inline「搜索资源」即进入会话态，随后直接输入文字即搜索，回复「结束」或点「结束交互」退出；裸 `/搜索` 同样进入会话。`_do_search()` 查询 `QueueItem.status=sent` 且 `Resource.share_url` 非空的资源，按 `share_dir_id / tmdb_id / 文件 id` 收敛同一作品，最多 5 条，按最近推送优先。
- `poll_once()` 收到 `search_cards:<ids>` 后，复用 `publisher._build_message()` 渲染原卡片正文与海报，用 `sendPhoto` 逐个发给发起搜索的用户自己的 chat——不重建分享、不改队列、不私聊刷屏。海报缺失时降级为纯文字卡片。

### 四、打赏图片直发 + 配置窗合并
- 用户反馈：打赏只会吐出配置好的网址，不会直接发赞赏码图片；打赏模块有两个打赏链接填写窗，多余。
- 修复：新增 `donate_photo:<url>` 动作，`poll_once()` 调 `sendPhoto` 把图片直接发给用户，说明文字作 caption；inline「💝 打赏支持」点击后同样直发图片；图片发送失败降级为纯文字说明。管理页删除重复的「赞赏码（图片 URL 或文字说明）」输入框和「单独保存打赏」按钮，只保留「赞赏码图片地址（直接发给用户）」，与其余互动配置共用顶部统一保存。

### 五、README 支持章节
- 新增「支持」章节，按用户指定文案展示 Star 引导与自愿赞赏说明，并附赞赏码图片 `assets/reward-qr.jpg`。

---

## v0.9.11 (2026-11-19)

真机实测定位的两处推送根因 + 进度看板实时化。**不改 A→B 镜像主链路、不改认证协议、不私聊刷屏，海报仍优先**。

### 一、识别后不自动分享/推送：路由 dir_id 填了 B 库根目录 ID
- 根因（用户实测）：`resource.parent_id` 是季子目录、`dir_chain_json` 不含 B 库目标根目录（scanner 把扫描根的链初始化成 `[]`，子目录链只到剧/季目录），而路由 `dir_id` 填的是 B 库根 ID → `match_push_routes()` 32/32 全不匹配 → `skip_route_no_match` → 一个都不入队。此前几版都在发送层找原因，方向错了。
- 修复：`bot_listener.match_push_routes()` 新增 `root_ids`，`dir_id` 命中任一「B 库根 / 扫描根」时视为整库通配（等价用户直觉「我填 B 库根就是整库推」）；新增 `scan_root_ids()` 从 `MirrorRule.target_root_id` + `ScanTask.root_id` 收集。`_enqueue_after_identify()` 与手动推送都传入。dir_id 留空仍是通配，精确 parent_id / 目录链匹配不变。

### 二、手动「立即推送」只推频道不推群
- 根因（用户实测）：`publish_resource()`（`POST /api/resources/{rid}/publish`）只读旧 `Rule` 表，那张表只有频道 Channel；群目标只存在于 `push_routes`（目录路由），只有 `_enqueue_after_identify` 消费，因此被上面第一条拦死后，群永远收不到。发送层无问题（测试消息能到群、白名单 gate 全 True）。
- 修复：`publish_resource()` 增加目录路由分支——按 `match_push_routes`（含 root_ids）匹配频道+群，`_ensure_route_channel()` 取目标，强制 pending 入队后立即 `process_queue`；无规则但配了路由也能用。前端即时结果按实际入队数回显。

### 三、进度看板实时化 + 作品部数口径
- 用户反馈：卡片显示有延迟；没完成生成分享/推送就显示 100%；入库识别/生成分享/推送入队应显示剧集/电影部数而非集数。
- 修复：后端 `_write_pipeline_snapshot()` 增加 `stage/running/works`，`_do_mirror_run()` 在复制→改名→识别各阶段边界写快照并立即落盘，异常/完成都归位 `running`；`_post_scan_identify()` 按 `(media_type, tmdb_id)` 去重收集识别/入队作品键，`mirror_status()` 三节点显示「剧集 N 部 · 电影 M 部」。进度条只有「非运行 + 分享队列清空」才 100%，否则封顶 99%。前端 `setInterval(pollMirrorStatus, 2000)` 只轮询 `/api/mirror/status`，卸载时清理；加 `stageLabel()` 显示当前阶段。老快照（无 works/stage）保留旧条数与 copied/files 进度，升级兼容。

### 四、消息模板三跳转改并排按钮 + 简介缩短
- 用户实测截图：「官方频道/交流群/机器人」灰底按钮要改为「频道/群聊/投稿·求片」三个并排同一行。
- 修复：`_send_telegram()` 在第二行 inline 键盘放三个并排跳转按钮（取自 `tg_channel_link`/`tg_group_link`/`tg_bot_link`，留空不生成），「📥 获取资源」仍在第一行单独显示；正文不再追加三行文字链接。compact 简介从 110 字压到 70 字。消息模板页三张卡片改名并同步提示文案。

### 五、群聊推送健壮性加固（非本次主因，顺带修）
- `_ensure_route_channel()` 命中已有路由 Channel 时运行时强制同步 `bot_id` 到全局 Bot（v0.9.10 只在保存端点同步，存量数据不会自愈）。
- `process_queue()` 白名单 deny 不再 `next_retry_at=None` 永久卡死，改计退避重试到上限转 failed。
- `_send_telegram()` sendPhoto 回退补 `HTTP 200 + ok=false` 场景（429 仍不回退）。

---

## v0.9.10 (2026-11-19)

真机 6 项反馈 + 消息模板诉求 + 群聊推送根因修复。**不改 A→B 镜像主链路、不改认证协议、不写死推送规则、不私聊刷屏**。海报仍优先发送（只在 Telegram 拉不到图时回退纯文字），确保「海报别漏」。

### 一、影视映射清单清理真正生效（B 库核对口径）
- 根因：旧口径只看本地 `MirrorFile.status==synced`，截图里映射行全是 synced+有文件，清理永远返回 0；前端按钮还被 `media_invalid` 禁用，看起来「只加按钮没动作」。
- 修复：新增 `mirror.prune_missing_media_rows()` 联网只读核对 B 库，`verified=True` 且整部无文件的行判为「B 库文件已删」僵尸映射，删 `MirrorMedia` 及子 `MirrorFile`，每条立即 commit、列目录不可信一律跳过。端点 `mirror_media_clear_invalid_async()` 先跑 B 库核对再清本地僵尸，返回 `b_checked/b_deleted/skipped_has_files` 统计。
- 前端清理按钮 disabled 从 `media_invalid` 改为「映射清单是否为空」；删除「X 条无效」与表格「无效待清理」标签，反馈显示核对统计。

### 二、手动扫库改后台异步（Failed to fetch 卡死）
- 根因：手动扫描是分钟级同步 HTTP 请求，浏览器/网关断连后前端 `Failed to fetch`、后端仍在跑并抢写锁。
- 修复：新增 `POST /api/scan/async`（启动后立即返回）+ `GET /api/scan/async`（轮询状态），后台任务跑完前端自动 `load()`；`refreshAll/scan/rescanLibrary` 三入口统一走异步，扫描按钮 loading 绑定 `asyncScanRunning`。

### 三、重新同步镜像 Internal Server Error（database is locked）
- 根因：真机日志 `DELETE FROM push_queue` 报 `database is locked`——`process_queue()` 整轮 for 只在末尾 commit 一次，20 条 ×（2s 节流 + 建分享 + 发 TG）让一个写事务持锁几十秒，其它请求撞锁 500。
- 修复：每条队列项开头/各 `continue` 分支/网络 await 前/发送结果后都立即 `db.commit()`，绝不跨 `asyncio.sleep`/光鸭网络/TG 网络持写事务。

### 四、进度节点只显示本轮任务量（去掉历史累计）
- 根因：进度节点用全库累计（MirrorFile 总数 / Resource 已识别总数 / QueueItem 总数）冒充进度，用户要求只看当前任务。
- 修复：`MirrorRule` 新增 `last_pipeline_json` 列（含迁移）；`_write_pipeline_snapshot()` 在每轮任务写本轮各节点处理量，`mirror_status()` 只读快照，无快照时全节点 `idle/0` + 「尚无任务记录」。同步状态去掉「失效影视」数字。

### 五、群聊推送收不到（测试能收、正常推送收不到）
- 结构性差异：测试推送直发 `sendMessage`（无图、不建分享）；正常推送入队强制带海报→`sendPhoto`，且① `sendPhoto` 拉不到 `image.tmdb.org` 图片时无回退、② 建分享失败直接 `continue` 跳过发送、③ 路由 Channel 换 Bot 后 `bot_id` 不更新（旧条件跳过 `route:` 前缀）导致测试用新 Bot、正常用旧 bot_id。任一命中都会让群/频道一条都收不到。
- 修复：`_send_telegram()` 在 sendPhoto 失败（HTTP<500）时自动回退 `sendMessage`，文字照常送达；`process_queue()` 建分享失败不再阻断发送（正文无链接、error 标 `[已送达·无资源链接]`）；`push_routes_save()` 路由 Channel 统一同步全局 Bot `bot_id`。

### 六、消息模板统一跳转链接（所有模板）
- 用户诉求：默认图文模板的频道文字改为跳转频道/群/Bot 的文字链接，下方按钮只留「获取资源」；所有模板、渲染层统一处理。
- 修复：`_build_message()` 把 `buttons_text` 置空，渲染层统一在正文末尾（`share_url` 之前）追加三行带链接文字（📢官方频道/👥交流群/🤖机器人），取自 `tg_channel_link`/`tg_group_link`/`tg_bot_link`，留空不输出；`_send_telegram()` inline 按钮只保留「📥 获取资源」，去掉福袋/频道/群按钮。新增配置 `tg_bot_link`（含 runtime_config 默认值与交互配置读写），消息模板页跳转卡片改三列并加「机器人跳转」。

### 七、投稿审核状态展示与删除
- 真机反馈：投稿列表状态列直接显示英文原始值（approved），且没有删除按钮（求片已有）。
- 修复：后端新增 `DELETE /api/contributions/{cid}`（只删登记行、不动用户与 TgtoDrive）；前端投稿状态列改中文标签带颜色（待处理/已通过/已拒绝/已转存），操作列加「删除」按钮（确认后调用端点）。
- 投稿标题即资源链接：有 `share_url` 时剧名渲染为可点击超链接（新窗口打开），无链接保持纯文本；加 `safeHttpUrl` 协议白名单防 `javascript:` 注入。

### 八、文档与测试
- 新增 `tests/test_v0910_four_fixes.py`（6 项）、`tests/test_v0910_group_push.py`（8 项）、`tests/test_v0910_contribution_review.py`（3 项），更新 `test_v098_mirror_progress.py`/`test_v098_media_clear.py` 及两处前端文案断言。修复测试间 `interaction_bot_id` 配置残留污染（heal_a/v097 fixture 补清理）。全量测试 + 前端构建通过。

---

## v0.9.9 (2026-11-19)

真机 6 项反馈集中补修。核心是「消息模板换成用户指定样式」与「识别成功却没入队/没推送」的可观测性根因修复。**不改 A→B 镜像主链路、不改认证协议、不写死推送规则、不私聊刷屏**；海报发送逻辑保持不变（`_send_telegram` 仍以 TMDB 海报图为消息主体）。

### 一、镜像页布局
- A / B 库设置与同步状态两张卡片改为并排（`.two-col mirror-two-col` + `.mirror-col` 取消窄宽限制），窄屏自动回退单列。

### 二、识别成功却未入队 / 未推送（#201/#206，第 2、4、6 项同一根因）
- 根因：`_enqueue_after_identify` 有 4 道拦截（无海报 / 目录路由未匹配 / 目标 Channel 缺失 / 无启用目标）全静默 `continue`，用户只看到「有入库、有识别、队列 0 项」，测试消息因直发不过入队所以能收到。
- 修复：`_ensure_route_channel()` 在路由目标 Channel 缺失时用全局 Bot 现场补建并启用，保证「配了路由就能推」；`_enqueue_after_identify(db, x, diag)` 收集每道拦截计数，`_post_scan_identify` 汇总进 `enqueue_diag` 并写入同步状态 `last_message`。
- 概览/镜像页「⑤ 推送入队」节点 detail 直接显示上次拦截原因（无海报闸门 / 目录路由未匹配 / 未配置推送目标等），不再是一个孤立的 0。

### 三、消息模板换成用户指定样式（#202，第 3 项）
- 默认模板改为用户提供的「十万狂花入梦来」样式：标题🖼️ / 类型 / 🆔 TMDB ID / 📅 上映时间 / ⭐️评分丨💿来源 / 📺画质 / 🎞️编码丨🔊音频 / 📋季集范围 / 📦大小 / 📝简介 / 🏷️标签 / 📢频道👥群组🔍投稿·搜索（纯文字标签，用户 choice「仅文字标签」）。
- 新增渲染变量：来源/画质细项/编码/音频由 `utils.parse_tech_spec()` 从文件名解析（Web-DL、2160p|10bit|60fps|SDR、H265、AAC）；上映时间取 TMDB `release_date`（新增 `Resource.release_date` 列，无则回退文件名年份）；季集范围 `S01 E01-E13`、季数、评分整数态。
- **存量库模板升级**：`_needs_template_upgrade()` 识别 v0.8.9 旧默认模板（🎬+📡+🔗 TMDB 骨架、无新样式特征）并升级到新样式——这是此前反复「改了模板没生效」的根因（旧判定见 `{{episode_status}}` 就 return False，存量库永远停在旧版）；用户自定义模板不动。
- 海报不变：`_send_telegram` 仍以 TMDB 海报图为消息主体，模板仅控制文字。

### 四、影视映射无效清理生效（#205，第 5 项）
- 判定口径放宽：从「仅 failed/blocked 且无 synced」改为「无任何 synced 文件且非进行中（copying/syncing/pending）」，覆盖 synced 但 B 库文件已删、unknown、空状态等历史僵尸行。
- 去掉端点上的 `_mirror_lock`：清理只删本地映射行、不联网不写 B 库，不再因后台「改名复查」持锁报「有任务在进行」。

### 五、Bot 三项真机反馈（#207/#208/#209）
- **#207 旧 `/` 指令栏自动清空**：`setMyCommands` 是 Telegram 服务端持久状态，其它项目经 BotFather 设过的旧指令（/bind /unbind /profile /register /code /renew）不覆盖就一直在，用户不点管理页按钮永远显示。改为每个 token 首次轮询按 SHA-256 指纹自动清空一次（进程内集合 + `runtime_config.bot_commands_cleared_fp` 双保险），重启后自动生效；用户真机重启已确认旧菜单消失。管理页手动「同步/清空指令栏」按钮保留。
- **#208 投稿不再暴露后台状态**：裸「投稿」不再产出「未命名投稿」——无剧名先提示补名称或链接，有剧名优先走 TMDB 候选拿规范中文名/年份/影号；纯链接以链接本身为标题落库。用户回执只给「投稿已登记…我们会尽快处理」，「转存接口待验证 / 暂不自动入库 / 管理员审核后处理」等一律只写后台 `note`；菜单引导文案同步软化。
- **#209 会话态直接输入文字**：点 Reply 键盘「求片 / 投稿」即进入文字会话态（内存态 + 10 分钟过期），后续直接发剧名/链接即可，不必再加 `/` 命令；提供 inline「✅ 结束交互 / 返回主菜单」按钮与中英文结束词随时退出，`poll_once` 在会话态回复附结束键盘、退出后回主 Reply 键盘；进入 TMDB 候选点选即自动退出文字会话态，避免后续无关消息被误判为求片/投稿。

### 六、文档与测试
- 新增 `tests/test_v099_six_fixes.py`（13 项）与 `tests/test_v0910_bot_flow_fixes.py`（12 项，覆盖指令栏指纹去重/会话态直输/结束交互/投稿后台信息不外泄）。全量 415 passed + 前端构建通过。

---

## v0.9.8 (2026-11-19)

真机 12 项反馈的集中补修 + 新增 TMDB 分场景限流。**不改 A→B 镜像主链路、不改认证协议、不写死推送规则、不私聊刷屏**。

### 一、消息模板与 Bot 指令栏
- 默认图文模板可删除：删默认后自动提升其它启用模板、全删光则重建内置默认；`publisher._template()` / `reset_default_template()` 由 `db.scalar()` 改 `scalars().first()`，修复历史库多条默认模板导致的 `MultipleResultsFound` 500。
- 消息模板页「官方频道 / 交流群跳转」合并进同一张「推送消息 · 跳转按钮」卡片，保存按钮移入 panel-foot，整体性问题修复。
- Telegram 指令栏可同步/清空（用户改口径，推翻 v0.9.2「不注册」红线）：`POST /api/bot/commands/menu` 注册当前项目 6 个英文指令或清空，覆盖其它项目残留；Reply 键盘不受影响。

### 二、求片 / 投稿用户侧与后台
- 用户回复边界：求片只回「已登记，我们会尽快处理」，TgtoDrive 未配置/不可达等管理员错误只写后台 note，不再发给用户。
- 求片审核态与同步态解耦：`MediaRequest.review_status`（pending/adopted/rejected）+ 采纳/拒绝（可填原因反馈用户）/重置/删除；后台不再把同步 failed 当业务态。
- 投稿/求片均记录 `tg_user_id` / `tg_username`，后台列表可见，便于回访。
- **TMDB 候选多轮交互**（用户确认「完整多轮候选选择」）：只给剧名时调 TMDB 中文候选、inline 键盘点选；求片点选即落库，投稿点选后补光鸭链接再落库；落库记录最终影号/中文名/年份/类型。带 TMDB ID 或带链接的旧用法保持兼容；TMDB 未配置/限流/无结果时自动降级为直接登记。会话按用户内存态 + 10 分钟过期。
- 推送白名单修复：频道 ID / 群 ID 改为两个独立字段、可只填其一或两个都填（原单选错误）；一条路由展开为多个目标，下游匹配/群发逻辑不变。

### 三、影视映射清理与统计报表
- 影视映射清单新增「清理无效影视映射」：判定 failed/blocked 且无 synced 文件的历史僵尸行，清理映射登记及子文件映射，不动资源/分享/队列/B 库文件。
- **推送效果报表**（用户确认「只做能拿到的指标」，后按反馈移至首页概览）：`GET /api/push-stats?period=day|week|month&days=N` 按时间桶聚合发送成功/失败/成功率/重试/分发更新；首页概览纯 SVG 柱状图 + 指标卡 + 明细表。阅读数/点击数/转存数因 Telegram 不回传、光鸭无转存回调，明确标注不可得及原因，**不造假数**。

### 四、镜像同步进度与增量透明
- 同步进度与流程节点：镜像同步页/首页概览新增「复制到 B 库 → 英文改名 → 入库识别 → 生成分享 → 推送入队」五节点流程条 + 同步进度百分比，用户可看出卡在哪一步；说明推送由定时调度消费队列（非本轮立即发出）。
- 入库识别→分享→推送链路核查确认已接线（v0.8.5 起）：识别成功且有海报才入队、队列按需建目录分享；可观测性补齐而非改动推送红线。
- 增量口径透明：`_walk_source` 回显本轮列目录数/列目录请求数/A 库文件数，写入同步状态 last_message；用户可确认「慢在列目录（必要开销）、文件复制是增量的」，复制仍以 source_file_id + fingerprint 跳过未变文件。

### 五、TMDB 按场景独立限流（新增需求）
- `tmdb.py` 新增场景限流：scan（资源库识别）与 bot（私聊求片/投稿候选）各自滑动窗口，间隔 + 频次双限、线程安全；默认 bot 3 秒/20 次、scan 0.2 秒/60 次、窗口 60 秒（bot 明显更保守，防恶意刷导致 TMDB 账号风控）。
- 被限流时本次不发出 TMDB 请求，bot 候选搜索自动降级为直接登记。TMDB 设置页新增「调用限流」面板可配两场景参数，留空保持默认、非法值忽略、保存即刻生效。

### 六、文档与测试
- README 修正「精简」口径（指剧情简介 compact/full 约 110 字截断，非文档瘦身）；需求追踪矩阵补 v0.9.8 真机验证清单。
- 新增回归：test_v098_heal_a/b、media_clear、routes_dual_target、tmdb_candidates、push_stats、mirror_progress、mirror_incremental_diag；更新旧契约测试（求片回复文案、默认模板可删、_mirror_guard 计数、setMyCommands、跳转卡片）。全量 377 passed + 前端构建通过。

---

## v0.9.7 (2026-11-19)

v0.9.6 真机反馈的集中补修与配置口径修正。**不改 A→B 镜像主链路、不改认证协议、不写 push_queue / 不私聊刷屏**。

### 一、历史清理与镜像改名
- 历史无效目录映射：运行期同时识别新 `[pruned]` 标记和 v0.8.9 无标记旧文案；启动时一次性补标记，历史僵尸行也能从「待创建目录」排除、被「清空已清理映射」删除。新增独立的「已清理待重建目录映射」面板。
- 后台改名复查：从全局锁长任务收紧为短任务（只看待办、最多 5 部作品 / 10 文件 / 20 秒），409 文案说明「复查最多约 20 秒」，不再出现持续 134 秒且重启无效的假占用。
- 单集改名可见性闸门由「整部全可见才改」改为「可见的先改、不可见的等复查」，避免一集暂不可见卡住整部剧。
- **历史单集名不回刷（用户修正口径）**：旧版只改文件夹、不改单集；升级前未完成改名的行一次性标 `skipped_legacy`，默认不再回刷英文单集名，只有新同步文件自动改名。确需处理历史行时点「重新解析英文名并改名」显式解除。

### 二、消息模板与 Bot 配置
- 模板切换：新增显式「设为默认」按钮，并说明「只保存不设默认不改变推送」；修复「载入默认模板」缺 id 导致重复新建的问题。回归确认设为默认后 `publisher._template()` 确实切换。
- Bot Token 可删除：新增独立清除端点与红色按钮；留空保存仍表示不改，删除必须显式确认。只清凭证、停用 Bot，保留路由 / 频道 / 队列 / 互动配置。
- 分发与互动中心统一保存：Bot Token、目录路由、使用限制、打赏由顶部一个按钮统一保存；删掉页底重复按钮。路由为空时也能保存使用限制，不再被「至少一条推送目标」挡住。
- 打赏模块移入「内置指令速查」卡（/reward），推送消息官方频道 / 交流群跳转移入「消息模板」页两张并列卡片，留空即不生成对应按钮、不注入变量。使用限制跳转与推送跳转两套字段保持独立。

### 三、TG Bot 用户侧与管理员通知
- 私聊菜单按用户确认改为 Telegram 私聊输入框上方的 **Reply 键盘**：`/start` 后常驻 `求片 / 投稿 / 搜索 / 打赏` 四个按钮；不调用 `/setMyCommands`，保留「不注册 Telegram 底部指令栏」红线。
- Bot 面向普通用户，管理员测试私聊入口已撤销。管理页改为「管理员自定义群发通知」：只发目录路由表里的频道 / 群，不私聊用户、不进队列、不改资源 / 分享 / Channel。

### 四、验证与文档
- 新增 `tests/test_v097_history_and_rename.py`；全量 336 passed、前端 vite build 1448 modules 通过。
- `docs/需求追踪矩阵.md` 追加 v0.9.6.1 / v0.9.7 真机验证清单（历史清理、锁、回刷、可见性、模板、Bot、统一保存、私聊菜单、群发通知）。

---

## v0.9.6 (2026-11-19)

按用户六条真机反馈集中修复交互与诊断问题。**不改 A→B 镜像主链路、不改推送口径**（仍由全局单 Bot 推到频道/群聊）、不改认证协议。

### 一、扫码登录「立即刷新凭证」不再 invalid_grant
- 根因：扫码登录（flow=webqr）后，「一键连接光鸭」卡的「立即刷新凭证」按钮无条件走短信刷新通道（硬编码 `aMe` client_id），去刷 webqr 公开 client_id 签发的 refresh_token → 光鸭判 invalid_grant。
- 修复：新增 `refreshCredential()` 按实际登录 flow 分流（sms/tgto → `/api/sms/refresh`，webqr → `/api/auth/refresh`），「立即刷新凭证」与「网页分享会话 → 立即刷新」两个入口都改走它。
- 边界：本修复解决 client_id 串台；webqr 后端刷新通道按常规 OAuth 推断实现、仍未经真机验证。若换正确端点后仍 invalid_grant，需抓 `/api/auth/refresh` 请求与光鸭返回另定契约，可临时改用短信登录。

### 二、「立即同步」误报有任务 / 占用原因可见
- 根因：后台改名复查每 120 秒静默持锁（分钟级长任务），界面看不到它，用户点「立即同步」撞上后只看到一句「有任务在运行」，误以为无任务。
- 修复：`threading.Lock` 升级为带「持有者 + 时间戳」的 `_TimedMirrorLock`（超过 30 分钟的残留判定失效自动回收）；409 文案明确写出占用者与已运行时长；`/api/mirror/status` 暴露 `lock`（busy/owner/held_seconds），管理页出现「后台任务运行中」提示条。四个长任务入口仍共用一把锁，契约不变。

### 三、目录映射清单不再被「已清理」僵尸行刷屏
- 修复：`清理无效映射`(prune) 写回的目录行打 `[pruned]` 标记；这类「B 库已不存在、映射已清、下轮从 A 库重建」的僵尸行不再占用「待创建目录」清单，在「目录映射清单」状态列显示「待重建」；新增「清空已清理映射」按钮可彻底删除这些行。
- 红线不变：自动 prune 仍只重置映射、不删行（兼容既有回归）；删除只在用户确认后由新端点执行，且 A 库是权威源，目录仍在时下轮同步会原样重建，不删资源/分享/队列。

### 四、英文改名待处理清单可清空、不再反复出现
- 修复：新增「清空待处理清单」按钮，把英文名为空的历史映射标 `ignored`（不删映射/文件）；清单查询排除 ignored，非强制解析遇到 ignored 直接跳过，不再每轮同步都冒出来；日后点「重新解析英文名并改名」(force) 会清掉标记重新解析，可随时恢复。

### 五、推送白名单目录路由增加备注
- 每条目录路由的目录 ID 旁新增「备注」输入框（最多 120 字），随配置保存/回显，便于肉眼区分不同目录；备注仅作展示，不参与匹配与推送逻辑，最多 10 条约束不变。

### 六、TG 配置收敛 + 消息模板优化
- 删除整个「TG 推送配置」卡：推送方式（已是只读说明）与福袋 Bot 输入框（福袋入口已并入打赏/消息跳转配置）均从 UI 移除。
- 「分享链接样式」「详情篇幅」迁入「消息模板」页的「推送渲染选项」区，后端 `tg_link_style` / `tg_detail_level` 逻辑与契约保持不变。
- 模板模块：内置 4 套模板（默认图文 / 精简卡片 / 追更剧集 / 纯文本分享）下拉一键载入、可改可另存；模板列表可点击载入编辑、非默认模板可删除；新增「新建空模板」；migrate 自动去除重复的「默认图文模板」（保留默认那条）；默认模板禁删，避免无模板可用。

### 七、回归
- 新增 `tests/test_v096_fixes.py` 13 项（刷新分流 / 锁超时回收 / prune 标记与清空 / ignored 语义 / 路由备注 / 模板预设与去重），全套 319 passed；前端 vite build 1448 modules 通过。
- 验证清单（22 条可执行核对项）见 `docs/需求追踪矩阵.md` v0.9.6 节；扫码后端刷新通道仍列真机待验证项。

---

## v0.9.5 (2026-11-19)

按用户反馈修复「扫码登录后凭证调用未生效、镜像同步报错」，并完成分发与互动中心最后一轮语义重构。不改 A→B 镜像主链路、不改推送口径（仍由全局单 Bot 推到频道/群聊）。

### 一、登录：二选一都能跑通完整业务（关键修复）
- 根因：扫码登录（webqr）写入 `AuthToken(id=1)` 时未补 `did`，且 flow=webqr 不被业务客户端认可，`GuangYaWebFiles` 直接抛 401「尚未用短信登录」，导致扫码登录后镜像/扫描/分享全部失效。
- 修复：`guangya_auth._save_token()` 对 webqr 补本地 did（与短信登录一致，业务接口只校验非空、不绑定 client_id）；`GuangYaWebFiles` / `GuangYaShareClient` / `scanner` / 连接验证的业务 flow 白名单纳入 webqr；`guangya_auth.refresh()` 对 webqr 走网页端设备码专属 base + 公开 client_id。现在短信与扫码二选一，登录后都能扫描、镜像、建分享、推送。
- 刷新显示：`auth/status` 与 `sms/status` 把 webqr 计入 configured / has_refresh_token / auto_refresh；扫码成功前端同时刷新 auth 与 sms 凭证卡。
- 删除 Device Code 授权与 Web OAuth 2.0 + PKCE 两套登录方式的前后端端点、函数、状态与入口，管理页只保留短信登录 + 扫码登录。

### 二、推送白名单改为「目录路由表」
- 新配置 `push_routes_json`（默认 1 条、最多 10 条）：每条 = 影视库 B 的下属目录 ID（空=根目录通配）+ 频道 ID 或群 ID（任填其一）。不同目录经同一 Bot 推到不同频道/群。
- 入队链路 `_enqueue_after_identify()` 优先按目录路由匹配资源（精确 parent_id 或命中目录链），路由表为空时回退旧分发规则，保持升级兼容；同一作品同一目标仍只入一条。
- 新增 `GET/POST /api/push/routes`：保存路由表时自动同步维护启用 Channel（按 chat_id 复用，标记 `route:` 前缀仅清理路由自创目标，不碰老数据），并在一次请求里更新全局单 Bot token。

### 三、使用限制独立 + 跳转
- 使用限制改为独立开关 `bot_restrict_enabled`，与推送白名单不再二选一；「关注的频道 ID / 加入的群 ID」任填其一即可（OR 语义，满足任一候选即放行，不再要求全部满足）。
- 未满足限制的用户使用 Bot 时，回复带「关注官方频道 / 交流群」跳转按钮的消息；链接填 @用户名 或 t.me 地址（`bot_required_channel_link` / `bot_required_group_link`）。

### 四、推送消息频道/群跳转（与打赏配置合并）
- 打赏配置卡扩展为「打赏与消息跳转配置」：新增 `tg_channel_link` / `tg_group_link`，推送消息加「📢 官方频道」「👥 交流群」inline 按钮。
- 消息模板新增 `{{channel_link}}` / `{{group_link}}` 变量，与按钮共用同一份配置；按钮模式/纯文本模式都可显示跳转。

### 五、前端「分发与互动中心」收敛
- 删除重复的 Bot 管理、推送目标、分发规则三个表格与统一弹窗；保留并增强「交互 Bot 与推送配置」（token 填写 / 验证 / 测试推送 / 管理）。
- a 板块重排为：交互 Bot 与推送配置 → 推送白名单（目录路由）→ 内置指令速查 → 使用限制 → 打赏与消息跳转；b 板块投稿求片、c 板块 TgtoDrive 保持。

### 六、回归
- 新增 `test_v095_push_routes.py`（目录路由匹配/归一/上限、OR 限制、t.me 链接归一、模板变量、路由保存端点同步 Channel 与 Bot），并为扫码补 did 与 WebFiles 可用性断言。全套 306 passed，前端 vite build 通过。

## v0.9.4 (2026-11-19)

按用户反馈把「分发与互动中心」里功能重复的六个模块融合成一张配置卡，并做数据去重：同一份 Bot Token、同一份推送目标不再重复填写。不改 A→B 镜像主链路、不改推送口径（仍由 Bot 推到频道/群聊）、不改白名单/限制二选一语义。

### 一、数据去重（后端）
- 交互 Bot Token 复用 Bot 管理：新增 `interaction_bot_id` 引用 bots 表 id；`bot_listener.effective_token()` 取所选 Bot 的解密 token 用于监听私聊指令与事务性回复，未选/停用回退旧 `contribution_bot_token`（老配置兼容）。管理页只选 Bot，不再单填 token。
- 推送白名单复用推送目标：`push_whitelist()` 改为读 channels 表 enabled 记录，按新增的 `Channel.kind`（channel/group，仅菜单分类用）分频道/群聊；channels 为空时回退旧 `bot_push_*_json`。publisher 闸门 `is_push_allowed()`、私聊菜单「官方频道/交流群组」都随之读同一份数据。
- 老库轻量迁移：channels 表补 `kind TEXT DEFAULT 'channel'`；老库未选交互 Bot 时行为不变。
- 兼容：`/api/interaction/config` 回显 `interaction_bot_id` 与 `bot_options`（token 仅掩码）；保存可写入/清空 bot 引用，非法 id 返回 400。add_channel 归一化 kind。

### 二、UI 融合为一张卡（前端）
- 交互 Bot、推送目标（频道/群聊）、分发规则、推送白名单、使用限制合并到同一张「交互 Bot 与推送配置」卡：选 Bot 下拉（复用 Bot 管理 token）、限制方式二选一、白名单来源说明（=推送目标启用记录）。
- 删除重复的「交互 Bot Token」输入框与「推送白名单 ID」textarea；推送目标表新增「类型」列（频道/群），添加目标时可选类型。
- 使用限制（关注/加群）保留为其 membership 分支，内置指令速查、TG 推送配置、推送调度、打赏、投稿求片、TgtoDrive 联动维持原位置。

### 验证
- 全套 pytest 297 passed（新增 `test_v094_merge_config.py` 11 项锁死去重红线），前端 vite build 1448 modules 通过。

---

## v0.9.3 (2026-11-19)

v0.9.2 发版后的两处收尾：后台扫码二维码渲染修复、分发与互动中心 UI 三板块重构。不改后端主链路、不改推送口径、不改认证协议。

### 一、后台扫码登录二维码修复
- 现象：光鸭授权页点扫码登录只显示授权码，没有二维码图。
- 原因：后端 `/api/auth/webqr/start` 已返回 `verification_uri_complete`，前端只取了 `user_code` 文本，没渲染二维码。
- 改法：前端引入 `qrcode@^1.5.4`，用 `verification_uri_complete` 生成 PNG DataURL 渲染在授权页；二维码只能用光鸭 App 扫一扫，不能用浏览器打开。短信登录保留。

### 二、分发与互动中心 UI 重构为三板块
- 删除「分发配置 / 互动设置」二级切换（`distSub` 及 `.sub-tabs` 全部移除），只保留一个「分发与互动中心」页面，原分发配置功能全部并入。
- a 板块「交互 Bot · 频道 / 群聊 · 推送白名单 · 打赏」：限制方式二选一、推送白名单、使用限制、交互 Bot（Token / 指令监听 / 内置指令速查）、Bot 管理 / 推送目标（频道·群聊）/ 分发规则三卡、TG 推送配置、推送调度 + 链路自检 + Telegram API 地址、打赏配置。
- b 板块「用户投稿 · 用户求片」：用户投稿审核表、我想看关键词（求片同步）。
- c 板块「TgtoDrive 联动」：只保留地址 / 场景名 / OpenAPI Token / 测试连接；Bot Token 归入 a 板块交互 Bot，打赏配置归入 a 板块，TgtoDrive 卡内不再出现这两项。
- 打赏说明改用文本 `reward_code` 变量（原模板里 `{{reward_code}}` 会被 Vue 当插值消费，已修正）。

### 验证
- 全套 pytest 286 passed，前端 vite build 通过（1448 modules）。二维码真机扫码、A/B 真实环境联调仍需真实环境确认。

---

## v0.9.2 (2026-11-19)

基于 v0.9.1 的继续完善：B 库改名断层修复、Bot 真交互菜单、限制方式二选一、推送口径统一，以及后台扫码登录。均不改 A→B 镜像主链路。

### 一、B 库单文件改名断层修复
- 根因：复制任务 `done` 后，B 库文件在网盘列表中的可见性有秒级延迟；旧逻辑列目录一次没命中就凭 DB 状态判断，出现「文件已复制但没改名」。
- 改法：改名只认 B 库只读列目录实际命中的 fileId，最多只读复查 2 次（仍走 `file_idle_seconds` 风控间隔，不增加写接口）；全部待改文件可见才发改名，否则整部标 `pending_visible`、本轮跳过。
- 新增后台短任务每 120 秒复查 `pending_visible`/`failed`/未处理行，拿不到镜像互斥锁就跳过，不与手动同步抢写锁。专项 11 项回归通过。

### 二、Bot 真交互菜单
- `poll_once` 新增 `callback_query` 处理：/start 弹两列 inline 按钮（频道 / 群组 / 投稿求片 / 搜索 / 打赏），点击走 callback 路由（answerCallbackQuery + editMessageText），授权地址仅 App 内授权、不私聊刷屏。
- 投稿 / 求片审核后在管理页点「通过/拒绝/转存」时，Bot 主动回复用户一次（事务性通知，非推送）。

### 三、使用限制与推送白名单二选一
- 新增 `bot_gate_mode`：whitelist（默认，只按白名单过滤推送）/ membership（只校验关注频道或加群）/ off（都不拦截）。空值兼容旧 `bot_restrict_enabled`。
- 频道与群聊两类不必都配；推送闸门与用户限制按所选模式各自生效，不再双重要求。

### 四、推送口径统一：由 Bot 推送到频道 / 群聊
- 删除 `custom_bot_group` 全局覆盖分支：`_send_telegram` 恒用该 Channel 所属 Bot 的 token 发到该 Channel 的 chat_id，频道与群聊走完全相同路径，都过白名单。
- 配置端把旧 `push_mode` 归一为 `bot_channel` 并清空 `tg_custom_*`（存量升级自动迁移）；UI 推送方式改只读说明，「频道管理」改「推送目标（频道 / 群聊）」并显示 chat_id。

### 五、后台扫码登录（与 TG 无关）
- 后台「光鸭授权」页新增网页端扫码登录：复用官方 Skill 的设备码协议（公开 client_id，无需开放平台应用凭证 / 签名 / IP 白名单），光鸭 App 扫一扫确认即可。短信登录保留。
- 端点 `POST /api/auth/webqr/start`、`/poll`；Token 落 `flow=webqr`。二维码地址仅供 App 内授权，不能用浏览器打开。

### 验证与边界
- 全套 pytest 286 passed，前端 vite build 通过；版本号四处一致（package.json / main.py / App.vue / README）。
- 不含任何用户数据：投稿、求片、Token、HAR、网盘目录均不进入仓库 / Release / 外部服务。A/B 真实环境联调、投稿转存闭环仍需真实数据与 HAR。

---

## v0.9.1 (2026-11-19)

v0.9.0 发版后的三项收尾：剧集状态格式改为季集标签、镜像同步单轮作品上限、分发规则并入 Bot 交互中心。均为 v0.9.0 遗留项的继续，不涉及主链路改动。

### 一、推送模板剧集状态改为季集标签
- `episode_status` 由「更新至第 N 集 / 共 M 集 · 连载中」「全 M 集 · 已完结」改为用户要求的 **「更新至 S01E07 · 连载中」/「S01E24 · 完结」**。季号取本地已收录最后一集所在季（多季剧取最后一季），集号取该季最大集号。
- 总集数 / 进度不再塞进状态文案，仍由 `episode_progress`（N/M）与 `episode_count`（本地已收录）单独承载，信息不重复。未标连载 / 完结时只输出「更新至 SxxExx」，不臆断状态。
- 同步更新默认模板注释、消息模板页变量说明与相关测试断言；单集文件名仍需隐藏，只保留季集进度标签（进度标签不是文件名泄漏）。

### 二、镜像同步单轮作品上限（防止一次整理过多）
- 用户诉求：「限制单次扫描整理的整部剧 / 电影数量，处理完等下一次定时继续；第一部剧不要间断，整理完再休息」。
- `MirrorRule` 新增 `max_works_per_run`（0=不限量，默认）与 `works_cursor`（轮转游标），配置页可手调（0~1000）。
- `mirror.plan_work_batch()` 把作品列表按「上限 + 游标」切批：从上次最后一部之后接着取，到末尾回绕，保证每部作品都会轮到、同一部剧不会被拆到两轮（sync_rule 对单部作品是文件复制 + 批量轮询的原子处理）。到上限即停，剩余留给下一次定时同步。
- `sync_rule()` 的 `last_message` 追加「本轮限额 N 部 / 实处理 M 部…余 K 部下轮继续」；镜像状态页同步显示生效上限。测试 9 项（切批 / 回绕 / 旧游标 / 不限量 / 作品级原子 / 配置回显）。

### 三、分发规则并入 Bot 交互中心
- 侧栏「分发规则」与「Bot 交互中心」两个入口合并为单一「分发与互动中心」，页内二级切换两子页：**互动设置**（指令 / 推送白名单 / 使用限制 / 投稿搜索求片打赏）与**分发配置**（Bot → 频道 → 规则三卡 + 推送间隔 + TG 配置 + 赞赏码）。
- 推送间隔（检查队列秒数 / Cron / 每条消息间隔）提升为分发配置页顶部独立卡片，原链路自检面板里的重复控件移除。
- 四点 Bot 口径不变：所有推送由 Bot 发起且只推白名单内频道 / 群聊、不私聊刷屏；内置四指令固定 + 后台自定义；使用限制（关注频道 / 加群 + 缓存）；推送白名单（频道需管理员 / 群聊无需）。

### 四、A/B 真实环境联调清单
- `docs/需求追踪矩阵.md` 追加可执行联调清单：10 项冒烟（含新上限的验证步骤）、5 类需抓包材料、`source/mode` 数据层隔离缺口验证方法、离线已覆盖范围、结论回填口径。明确**离线无法代跑真实网盘 / 账号 / Token**，不把未实测项标成通过。

---

## v0.9.0 (2026-11-19)

按用户「UI 是全体重构、不是只处理 bot」「分发中心和互动中心做在一起」的要求，本版完成全站视觉语言统一 + Bot 交互中心落地，并随版交付 v0.8.9.1 改名修复。功能口径不变，只重构界面、整合入口与补齐交互配置。

### 一、全站 UI 视觉重构（参考 embyhub，覆盖每个页面）
- 把原先只在 Bot 中心使用的 embyhub 卡片语言提升为**全局标准**：所有 `.panel` 标题带渐变图标块、大圆角（20px）、柔和双层阴影与悬浮反馈；`.page-head` 主标题加双色竖条；`.stat-card` 图标放大、数字加粗、悬浮抬升。
- 全站统一组件圆角与留白：顶栏阴影、表格表头浅底、输入框 / 按钮 / Tag 圆角、二级数据卡（授权摘要 / 凭证条 / 方法卡）圆角对齐主卡。背景改为固定淡紫 + 淡绿径向渐变。
- 概览、光鸭授权、资源库、分发规则、审核、队列、TMDB、消息模板、操作审计等所有页面共享同一套卡片语言，不再是「只有 Bot 页换了皮」。

### 二、分发与互动合并 + Bot 交互中心
- 侧栏导航由「分发中心 / 系统 / 互动中心」三段合并为「工作台 / 光鸭资源 / 分发与互动 / 系统」四组；分发规则、Bot 交互中心、审核中心、推送队列归入同一组。
- Bot 交互中心改为 embyhub 风格卡片：**内置指令速查**（求片 / 投稿 / 搜索 / 打赏固定四项 + 后台自定义「收到指令→固定文本」）、**使用限制**（关注频道 / 加入群聊 + 校验缓存秒数，浅绿卡）、**推送白名单**（频道需管理员 / 群聊无需管理员）、Bot Token / TgtoDrive / 打赏折叠收纳。
- 后端新增 7 个运行时配置 key（`bot_commands_json` / `bot_push_channels_json` / `bot_push_groups_json` / `bot_restrict_enabled` / `bot_restrict_cache_seconds` / `bot_required_channels_json` / `bot_required_groups_json`），`/api/interaction/config` 保存与回显；`publisher.process_queue()` 增加白名单闸门——Bot 只向白名单内频道 / 群聊推送，不私聊用户刷屏，白名单为空时保持兼容全放行。
- 最终口径：**所有推送由 Bot 发起且只推白名单内会话**；签到 / 抽奖 / 注册 / 积分等只作 embyhub 视觉参考，不实现。

### 三、镜像同步页信息治理
- 「同步状态」原本 15 个数字挤成一排，改为**文件传输 / 英文改名 / 目录 / 任务风控**四个语义分组卡片，每组独立小网格。
- 「生效配置 / 已确认接口 / 待验证接口」三大段长串小字改为结构化 chip 与 `code` 标签列表，开关状态用绿 / 红色高亮，不再堆满一屏。
- `/api/mirror/status` 新增 `pending_items` 聚合（目录待建 + 待复制 / 复制中 + 待改名 + 待确认任务统一成一张待办表），配合原有映射清单构成「映射清单 + 待办清单」两个清单。

### 四、随版修复与版本
- 交付 v0.8.9.1 单集 / 电影中文名改英文名失效修复（详见下节），全套 246 passed。
- 前后端版本统一升至 0.9.0（三处声明：FastAPI app、health、package.json）；前端构建 1399 modules 通过。

---

## v0.8.9.1 修复（未单独发版，随 v0.9.0 交付）：单集 / 电影中文名改英文名失效

用户实测：「v0.8.9 单集、单电影中文名替换英文的能力又丢了」「翻译没成功」，现场是**文件名仍是中文**、状态页有「尚未解析到英文剧名」提示，且**只配了 TMDB、没配 AI**。

根因（v0.8.9 引入的两处回退，均已在 `_resolve_english_title()` 修复）：
- **TMDB ID 取不到**：`tid` 只从 A 库目录的 `{tmdb-}` 标记或已识别 `Resource` 取。镜像阶段目录名未必带标记、资源尚未入库，于是 `tid=None` → `if tid` 整段 TMDB 查询被跳过 → 直接落到未配置的 AI / 拼音，文件名保持中文。修复：从 `MirrorFile.identity`（镜像时已写入 `tmdb:135646:tv:...`）补出 TMDB ID。
- **剧集类型判断错**：`MirrorMedia` 在镜像阶段不写 `media_type`（默认空），v0.8.9 写死 `else "movie"`，所有电视剧用 `/movie/{id}` 查 en-US 英文名，必然查不到。v0.8.8 是 movie + tv 都试才有英文名。修复：从 `MirrorFile.identity` 的 `:tv:` / `:movie:` 推断类型；类型仍未知时 movie + tv 各查一次补回覆盖率。
- 卡死红线不破坏：双查**每次仍带 6 秒硬超时**，最坏 12 秒且绝不重试，仍由 `_bounded()` 包裹。

新增 3 项回归（`test_v089_no_deadlock.py`）：identity 补 TMDB ID、identity 补剧集类型、已知 ID 未知类型双端点补查。全套 246 passed。

---

## v0.8.9 (2026-11-18)

按用户实测反馈「整理剧集，修改名称的过程中，后台管理页面卡死，打不开了」和
「在 tmdb 上找不到英文名称的剧集卡死了，找不到英文名称的剧集直接使用直译」修复。
两者是同一条链路上的三个叠加缺陷，本版一次收口。

### 一、TMDB 找不到英文名时卡住整轮同步（用户直接指向的根因）
- `_resolve_english_title()` 对 `media_type` 未知的作品会**串行查 TMDB movie + tv 两次**（`httpx` 单次超时 20 秒），再等 AI 兜底；一部剧就能卡几十秒，剧集多了整轮同步几分钟不返回。查不到又只缓存空值，于是每轮重查，正是「第一次不成功、多点几次才成功」的来源。
- 修复：TMDB **只查一次**并加 6 秒硬超时；AI 直译加 10 秒硬超时；所有外部调用经 `_bounded()` 包裹，超时 / 异常一律当作「没查到」立刻进入下一层，**绝不等待、绝不重试**。
- **用户口径「找不到就直接直译」**：TMDB 无官方英文名 → 立即用 AI 直译中文剧名 → AI 未配置 / 超时 / 模型不给结果时用 `file_naming.pinyin_title()` 本地拼音直译（纯 Python、零网络），保证永远有可用 ASCII 剧名。改名结果新增 `literal_ai` / `literal_pinyin` 计数，管理页提示带「无官方英文名·直译 N 部 · 拼音兜底 N 部」。
- 拼音是音译、AI 是语义直译，AI 可用时优先；仅作最后一层兜底，避免某部剧没有官方英文名就把整个同步卡住。`backend/requirements.txt` 新增 `pypinyin==0.55.0`（纯 Python 依赖）。

### 二、改名 / 复制循环跨 `await` 持有 SQLite 写事务（页面打不开的直接原因）
- v0.8.8 只在 `scanner.run_scan()` 修过「写事务跨网络 await」；`mirror.py` 全链路仍用 `db.flush()` 不提交。复制/改名每个文件之间都有 `await asyncio.sleep(idle)`、HTTP 请求与任务轮询，写事务一持就是几十秒。SQLite 只有一个写者，叠加 v0.8.8 的 30 秒 `busy_timeout`，管理页所有要写库的请求全部排队 → 页面卡死打不开。
- 修复：`mirror.py` 里 9 处 `db.flush()` 全部改为 `db.commit()`（`_record_dir` / media 创建 / MirrorFile / MirrorTask / 英文名缓存 / 改名成功与跳过分支），**任何 `await` 之前都不留未提交写事务**；模块头新增第 8 条设计红线，并加回归禁止再出现 `db.flush()`。
- 用独立 SQLite 连接 `BEGIN IMMEDIATE` 探针，在每次 `await rename_file()` 时验证写锁可立即获取，锁死这条红线。

### 三、重复点击叠加多个分钟级长任务
- 手动「立即同步」、「按英文规范改名」、「继续轮询任务」与定时镜像之间没有任何互斥，用户等不及连点就会并发跑多个长任务，互相抢写锁并成倍放大列目录 / rename 请求。
- 修复：`main.py` 增加进程内 `threading.Lock` 与 `_mirror_guard()`；三个手动端点共用，拿不到锁立刻返回 409「已有镜像同步 / 改名任务正在运行，请等当前任务结束后再操作」，**不让请求排队堆积**；定时镜像拿不到锁直接跳过本轮并记录日志。前端按钮补 `:disabled="mirrorBusy"`，运行期间不可重复点。

### 四、主链路边界：改名永远不阻断复制 / 入库 / 分享 / 推送
- 不在「入库识别管线」之后补跑英文名解析（会再次触发 TMDB / AI 网络等待）；改名环节自身已快速直译兜底。
- `_safe_rename()` 继续隔离整体异常，异常只记日志与 `rename.errors`；复制 → 回填映射 → 改名 → 刷新入库 → 识别 → 按分发规则推送的链路照常走完。新增回归锁死「改名整体抛异常时管线仍被调用」。
- `rename_mirror_files()` 的「英文名待处理」现在只在三层兜底全部失败时才会出现（有拼音后极少），文案明确写出「已跳过改名，复制、入库、分享与推送不受影响」。

### 五、升级与验证
- **升级后直接点一次「立即同步」即可**：TMDB 查不到英文名的剧集会当轮直译改名，不需要连点多次；管理页在同步期间保持可打开。
- 若之前已经卡死：先 `docker compose restart ya-tg`。已改名成功的文件与 A→B 映射都已逐条提交落库，不会丢；重启后按 B 库实际文件名自动纠正状态，不需要清库或重建数据库。
- 新增 `tests/test_v089_no_deadlock.py` 10 项（拼音纯函数、TMDB 只查一次、硬超时兜底、AI 优先、直译改名计数、写锁探针、禁止 flush、互斥 409、四入口上锁、改名异常不阻断管线）；`tests/test_v086_file_rename.py` 的「无英文名整部跳过」用例改为断言拼音直译生效。

### 六、长剧集改名分批与断点续改
- 用户反馈「剧集太长容易出现改名失败，比如中国通史，实际上改了一部分」：一轮连发上百次 rename，叠加每文件 `idle` 秒节流与 429/5xx 三次退避，单轮会超过前端 300 秒超时，界面报失败但文件其实已改了一部分。
- `rename_mirror_files()` 增加三重预算：`RENAME_MAX_FILES=50`、`RENAME_MAX_SECONDS=90`、`RENAME_MAX_CONSECUTIVE_FAILURES=5`；每个文件改名后立即 `db.commit()`，单文件异常（含 `db.commit()` 写冲突）只影响当前文件，绝不中断整部剧。
- 预算触发后本轮提前结束，后续作品不再空跑 TMDB / AI 解析；剩余量按「同规则下 `status=synced` 且 `rename_status != done`」一次性统计，写入 `remaining` / `truncated_reason` 与 `notices[]`（**不是 errors**，前端不会误报失败），提示「剩余 N 个文件下一轮自动续改」。B 库列目录暂未找到的文件标 `pending_visible`，下一轮自动重试，不再一次性判死。

### 七、推送模板增加剧集状态与集数进度变量
- 用户反馈「推送的模版增加剧集状态比如更新至多少集，或者当前集/总集数」。
- `Resource` 新增 `total_episodes`（TMDB `tv.number_of_episodes`，由 `_apply_identification()` 回填，电影恒为 0），与已有的 `episode_count`（本地已收录集数）刻意分开，追更剧两者不等才有意义。
- `_build_message()` 新增 5 个上下文变量：`episode_status`（如「更新至第 12 集 / 共 24 集 · 连载中」/「全 24 集 · 已完结」）、`episode_progress`（`12/24`）、`updated_to_episode`、`current_episode`、`total_episodes`；电影时全部为空，配合 `{{#if}}` 自动不渲染。
- 默认模板补「📡 状态」「🔢 进度」两行，集数行改为「本地已收录：共 N 集」以区分官方总集数；`_needs_template_upgrade()` 用「旧版集数行原句 + 默认骨架」精确识别 v0.6.5~v0.8.8 存量默认模板并自动升级，**用户自定义模板一律不动**。前端变量面板与说明同步补齐。
- 新增 `tests/test_v089_episode_status.py` 9 项。

### 八、目录映射清单「清理无效映射」与镜像同步页分区
- 用户反馈「目录映射清单没有清理无效的按钮」「镜像同步模块的界面优化，信息乱七八糟」。
- 新增 `POST /api/mirror/mappings/prune`（支持 `dry_run=true` 预览）与 `mirror.prune_stale_mappings()`：只读核对 B 库实际内容，清理其中已不存在的 `MirrorFile.target_file_id` / `MirrorDir.target_dir_id`。**只重置映射不删行**，保留 A 库 `file_name` / `source_file_id` / `fingerprint`，下一轮「立即同步」自动补复制并改名；不动 `Resource`、分享链接与推送队列。列目录不可信、分页截断或整部作品 B 库为空时一律跳过并计数，绝不误清。该端点与同步 / 改名 / 任务轮询共用同一把互斥锁。
- 镜像同步页把「配置说明 / 生效配置 / 问题诊断 / 映射清单」收进折叠分区，问题诊断标题带待处理数量角标；目录映射清单新增「清理无效映射」按钮并回显清理数量与跳过原因。
- 新增 `tests/test_v089_mapping_prune.py` 9 项。

### 九、验证
- 全套 `243 passed, 1 warning`；前端 `vite build` 通过（1399 modules）。
- 真实环境待验证：拼音剧名对审核的接受度、`pypinyin` 在镜像里的加载耗时、TMDB / AI 硬超时在慢网络下是否偏紧（可在 `mirror.py` 的两个常量调整）、分批改名的 50 文件 / 90 秒预算在超长剧集上的轮数。

---

## v0.8.8 (2026-11-18)

按用户实测反馈「现在文件是有了，不过影视单集、电影文件汉字名称没有翻译」修复改名链路。
现场同步结果是「重试 4 · 完成 4 · **改名 0 · 待翻译作品 0 · 改名失败 0**」——
v0.8.7 的空目录补复制已经生效，但改名整批没执行。

### 一、头号根因：补复制回来的是中文原名，DB 却记着「已改名」
- v0.8.7 把 DB 标记 `synced` 但 B 库实际缺失的文件**复用同一行**重新复制；复制回来的是 **A 库中文原名**。但该行只重置了 `target_file_id`，`rename_status=done` / `target_name=英文名` / `rename_error` 残留。
- `rename_mirror_files()` 旧逻辑用 `row.target_name == target and row.rename_status == "done"` 判幂等 → 整批 `skipped`，一次 `rename_file` 都不调。前端提示只显示「改名 / 待翻译 / 改名失败」三项，恰好全是 0，形成诊断黑洞。
- 修复 ①：`sync_rule()` 的补复制分支同步清空 `target_name` / `rename_status` / `rename_error`，新复制的文件一律视为「待改名」。
- 修复 ②（更根本）：`rename_mirror_files()` 改为**以 B 库实际文件名为准**，与 v0.8.7「DB 状态不等于网盘实际」同一红线。列目录后建立 `fileId → 实际（归一化）文件名` 反查：B 库当前名已是目标英文名才跳过（并顺手把 DB 状态纠正为 `done`）；否则无论 DB 写的是什么都重新改名。`fileId` 也优先取 B 库列目录命中值，DB 的 `target_file_id` 只在列目录失败时兜底（可能是补复制前的旧 ID）。
- 列目录失败 / 分页不完整时 `verified=False`，仍退回 DB 幂等判断，防接口抖动误改。冲突加 `-vN`、文件间 `file_idle_seconds` 风控、`file_name` 恒为 A 原名、A 库只读、B 库分类目录 / 影视主目录 / 季目录名不动等既有红线全部不变。
- 用户现场文件名 `小黄人大眼萌 (2015) - 2160p.BluRay REMUX.HDR.TrueHD 7.1 Atmos-DreamHD.mkv` 已补纯函数回归：命名规则本身没问题，问题只在状态机。

### 二、诊断补齐：不再出现「三个零」
- `rename_mirror_files()` 新增 `no_rows`（没有 `status=synced` 文件的作品数）；`_safe_rename()` 整体异常返回同样带该字段。
- `POST /api/mirror/run` 把 `rename.errors[]` 首条追加到 `rule.last_message`，刷新「同步状态」页仍能看到「文件改名未执行：…」或单文件真实报错，不再只留在本次响应里。
- 管理页同步结果提示改为「改名 N · **已达标跳过 N · 无中文跳过 N** · 待翻译作品 N · 改名失败 N」，并带出「无待改名文件 N 部」「首个改名错误：…」；开关关闭或未返回统计时明确写出原因；有改名错误时提示降级为 warning。

### 三、SQLite `database is locked` 并发写冲突（用户「失败一直重试中」）

现场报错：`sqlite3.OperationalError: database is locked`，SQL 为 `UPDATE resources SET thumbnail=?, scanned_at=? WHERE resources.id = ?`。两层根因：

- **连接层**：`db.py` 的 SQLite 连接既没开 WAL，也没放宽写等待（pysqlite 默认约 5 秒）。后台 job（3 秒 Token 轮询 / 10 秒 Bot 轮询 / 30 秒队列 worker）、定时扫描、定时镜像与手动「立即同步」都在同一事件循环里并发写库，短写事务撞上扫描的长事务就立刻报错。
- **扫描层（更关键）**：`scanner.run_scan()` 在 `db.flush()` 插入 `ResourceScanBatch` 后，直接 `await api.list_files()` 发网络请求——**写事务跨 await 持有**，把持锁时间从毫秒级放大成一整次网络往返。

修复：① `db.py` 给 SQLite 连接设 `timeout=30`，并在 `connect` 事件里执行 `PRAGMA journal_mode=WAL` / `busy_timeout=30000` / `synchronous=NORMAL`（内存库等不支持场景静默跳过）；② 扫描批次插入后先 `flush()` 取 ID、再**立即 `commit()`**，绝不跨网络 await 持有写事务；③ 锁错误落可操作中文提示到 `ResourceScanBatch.error` / `ScanCursor.error` / `ScanTask.last_message` 与 502 响应——「请确认只运行一个容器实例、没有两个 compose 项目共用同一个 `./db`」，避免用户在「失败 → 重试 → 又失败」里空转。扫描的对账 / 断点语义不变：异常仍标 `failed`、保留现场，下一轮全量重扫。

### 四、升级与验证
- **升级后点一次「立即同步」即可自愈改名**：新逻辑按 B 库实际文件名发现中文名并重新改成英文剧名，不需要清库、不需要重新复制、不需要重建数据库。也可直接点「镜像同步 → 按英文规范改名」（或「重新解析英文名并改名」）立刻处理存量。
- **数据库写冲突**：升级后重启一次容器让 WAL 生效；若仍报 `database is locked`，先确认只有一个容器实例、没有两个 compose 项目共用同一个 `./db` 目录。
- 新增 `tests/test_v088_rename_after_recopy.py` 9 项 + `tests/test_v088_sqlite_concurrency.py` 5 项（WAL / busy_timeout 生效、批次在网络 await 前已提交、锁错误落中文提示、502 带可操作提示）。另补两项发版前加固回归：三条 PRAGMA 各自独立执行（`journal_mode` 自身抛 `database is locked` 时不会连带吞掉最关键的 30 秒写等待）、`last_message` 为 NULL 时追加改名诊断不会把整次同步拖成 failed。
- 全套 `215 passed, 1 warning`；v0.8.6 的 18 项改名回归与 v0.8.7 的 17 项空目录回归全部保持通过；前端 `vite build` 通过（1399 modules）。
- 真实环境待验证：`rename` 对中文→英文长文件名（含 `BluRay REMUX` / `TrueHD 7.1 Atmos` 等空格与点号）的接受度、TMDB en-US 对中文作品的英文名覆盖率、改名后审核是否通过、多容器实例下的写等待表现。

---

## v0.8.7 (2026-11-18)

按用户实测反馈「又出现之前的问题，B库内影视文件夹下为空目录」修掉 v0.8.4 只补了一半的根因，
并按两条追加口径重建资源库刷新语义与多层分类树镜像：
「资源库里面刷新定义为读取最新的B库内容，B库文件夹已无该影视则清理出面板」、
「目录结构未来可能会是：影视-电视剧-国产剧-侠客行（2001），这里目录树也需要参考一起镜像，只改动侠客行文件夹及单集」。
选项确认：刷新入口 = 三个入口统一重建；空目录处理 = 补复制 + 清理面板。

### 一、头号根因：DB 标记 `synced` 不等于 B 库真的有文件
- v0.8.4 只修了 `copying/failed/unknown` 被当成 `unchanged` 永久跳过；本版补上另一半：文件在 B 库被删、B 库换目录、复制任务报告成功却没落地时，`MirrorFile.status` 永远停在 `synced`，再点几次「立即同步」都判 unchanged，作品目录永远是空的。
- `sync_rule()` 每部作品只读递归列一次 B 库目录树，核对已同步记录是否真实存在；`_b_file_candidates()` 由返回单一映射改为返回 `(候选映射, 列目录是否完整可信)`。
- 只有「列目录完整可信 + 确实找不到」才把 `synced` 重置为 `pending`，**复用同一行**重新复制，不新建记录、不碰 A 库、不改任何目录名；`file_name` 仍是 A 原名，A→B 映射不丢。
- 三道防误判闸门：① 列目录异常 / 分页不完整 / 目录层级超 60 层 → `verified=False`，一律不动 `synced`；② B 库文件数不少于已同步记录数 → 绝不重置（多半只是网盘改名或重名加了后缀），只记 `name_mismatch`；③ 命中 `target_name` 优先反查，v0.8.6 改过英文名的文件不会被误判丢失。
- 列目录由「主目录 + 一层直属子目录」改为递归遍历，修 `作品/Season 1/1080p/` 这类多层结构被误判成「B 库空」而重复复制整部作品。
- 计数与诊断：新增 `missing_in_b` / `name_mismatch` 进 `stats` 与 `rule.last_message`，文件级错误进 `file_errors`，管理页同步结果可直接看到补复制了几集。补复制同样走 `file_idle_seconds`（硬下限 0.5 秒）风控。

### 二、资源库「刷新」= 读取最新 B 库内容并按实际内容重建
- 顶部「刷新」、资源库「立即扫描」、「重新扫描库」三个入口统一走新增的 `main._refresh_library_from_b()`：`run_scan(B 库, resume=False)` → `_reconcile_library` → `_post_scan_identify` → `process_change_events`。新增 `POST /api/library/refresh`；`POST /api/scan-now` 的 `resume` 参数仅为兼容旧调用保留，统一为全量扫描。
- 旧 `_reconcile_library()` 在 `seen=[]` 时一律跳过对账，导致「B 库一个视频都没有」时旧作品卡片永远清不掉。新增 `allow_empty=True`，但只允许**可信空批次**清库：`status=success` + `complete` + 非断点续扫 + **确实扫到了目录**（`directories>0`）+ `seen_count=0`。
- B 库根目录都读不到（`directories=0`）、批次不完整 / 失败 / 断点续扫时仍返回 `empty_scan_untrusted` / `batch_not_allowed`，接口抖动不会误清整个资源库。审计记录新增 `empty_seen_allowed`，返回值带同名字段，前端提示「B 库为空，面板已按实际内容清空」。
- **定时扫描与镜像后管线不走这条重建路径**，继续保持「不自动删数据」；镜像完成仍只推本轮识别成功且有海报的影视，不群推、不批量补推历史内容变化事件。

### 三、多层分类目录树 1:1 镜像与边界修正
- 端到端验证 `影视/电视剧/国产剧/侠客行（2001）/Season 1/E01.mkv`：三层分类目录逐层按 A 库原名建，只有作品主目录按 `·` 约定命名，`Season 1` 同名镜像；`MirrorMedia.category_path` 记录完整分类链；共享分类链的多部作品复用缓存，不重复建目录。
- 修边界 bug：作品目录**不带年份 / `{tmdb-}` 标记**且直属子目录是 `Season N` 时，旧 `_discover_works()` 会继续下探，把 `Season 1` 当成作品主目录、分类链多一层。新增 `_SEASON_DIR` 正则与 `has_season_child` 判断，此类目录直接判定为作品主目录。
- A 库全程只读：所有 `create_dir` 的 parent 必须是 B 库目录；分类目录不改名；复制目标是最内层的 `Season 1` 而非分类目录。

### 四、升级与验证
- 升级后**点一次「立即同步」**即可自愈历史空目录（按 B 库实际内容补复制，不动已存在文件）；想按 B 库实际内容重建面板，点顶部「刷新」。无需清库、无需重建数据库、无需重新复制已存在的整部作品。
- 新增 `tests/test_v087_empty_b_dir.py` 17 项：空目录自动补复制 / 有文件绝不重复制 / 列目录失败与分页不全不误判 / 深层目录不误判为空 / 名称不符但文件数够时不重置 / 复用同一行且 A 原名不变 / 可信空批次清面板 / 未显式放行仍跳过 / 无目录不信任 / 批次失败不完整断点都不清 / 三入口统一 allow_empty / 定时扫描不对账 / 多层分类链逐层原名 / 只改作品目录与单集 / Season 子目录边界 / 无年份作品分类链完整 / 多作品共享分类链不重复建。
- `tests/test_v080_mirror_and_interaction.py` 的假 API 补齐「复制落地后 B 库真的有文件」并重置类变量，避免 v0.8.7 的存在性核对被旧假数据误判。
- 全套 `201 passed, 1 warning`；前端 `vite build` 通过。真实环境待验证：递归列目录在超多季 / 超多文件作品上的接口耗时、网盘对重名后缀的实际行为。

---

## v0.8.6 (2026-11-18)

按用户实测反馈「目前看流程正常，能推送，不过影视文件的审核没通过，需要对剧集中的每一集、电影文件也进行改名，将中文翻译为英文剧名」实现 B 库文件级英文改名。
用户同时划死边界：**A 库仍然保持不动，B 库影视文件夹还是保持之前的命名，本次是对单集、单电影文件进行命名优化，别忘记，仍然需要和 A 库保持映射关系，便于后期对比变量更新**。
选项确认：英文名来源 = TMDB en-US + AI 兜底；命名格式 = 只换中文片名段；存量处理 = 立即批量改名。

### 一、边界（红线）
- 只对 **B 库单集 / 单电影文件** 调 `POST /userres/v1/file/rename`；A 源头库全程只读，绝不传 A 的 `fileId`。
- B 库分类目录（A 原名 1:1）、影视主目录（v0.8.3 起 `·` 命名）、季目录一律不改名。
- 不重新复制文件、不写 Resource、不建分享、不入推送队列；改名赶在「扫描入库」之前完成。
- 解析不到英文剧名时**绝不瞎猜改名**，作品列入「英文名待处理」清单。

### 二、命名规则与英文名来源
- 新增 `backend/app/file_naming.py` 纯函数：`work_core_title()` / `sanitize_english_title()` / `english_file_name()` / `with_conflict_suffix()`；无网络、无 DB，可单测。
- 只替换中文片名段，季集号 / 年份 / 画质 / 编码 / 压制组 / 扩展名（含其中文）原样保留。示例：`大醉侠 第04集 2160p.WEB-DL.H.265.mkv` → `The Drunk Hero 第04集 2160p.WEB-DL.H.265.mkv`。
- `_resolve_english_title()` 每部作品只解析一次：优先取已识别 `Resource.original_title`（纯 ASCII），再走新增的 `tmdb.english_title(id, type, db)`（`language=en-US`，只接受纯 ASCII 且含拉丁字母的 `name` / `title` / `original_*`），最后用 `ai_assist.translate_title()` 翻译中文剧名；缓存到 `MirrorMedia.english_title` / `english_source`（`tmdb` / `ai` / `resource`）。日韩作品 `original_*` 非拉丁文字会被判为不可用，交给 AI。
- 目标名先过网盘非法字符清洗（`* ? : / \ " < > |`）；B 库已有同名且非同一 `fileId` 时追加 ASCII `-vN`，避免 A 库内容更新后的新旧版本互相覆盖。
- 文件之间沿用 `file_idle_seconds`（硬下限 0.5 秒）节流，与复制 / 建目录共用同一风控口径。

### 三、A→B 映射不丢（本版核心约束）
- `MirrorFile.file_name` 永远保存 **A 库原名**，改名结果另存新增的 `target_name`；增量比对仍只用 `source_file_id + fingerprint(size:utime)`，与两边文件名无关，因此改名不影响「后期对比变量更新」。
- 新增 `rename_status`（`""` / `done` / `failed` / `skipped_ascii`）与 `rename_error`，失败原因落库、刷新页面仍在。
- `_b_names()` / `_lookup_b_file()` 让「重试前核对 B 库」与 `backfill_target_file_ids()` **优先按 `target_name` 反查** B 库 `fileId`；改名后下一轮不会被误判为文件不存在、也不会重复复制。
- 只处理 `status == "synced"` 的文件；已改过且目标名未变直接跳过（幂等）。

### 四、入口与管理页
- 新增开关 `MirrorRule.rename_files`（默认开）；`POST /api/mirror/run`、定时镜像、`POST /api/mirror/tasks/poll` 都在扫描入库前调用 `rename_mirror_files()`。
- 新增 `POST /api/mirror/rename?force=`：存量已同步文件一键批量改名；`force=true` 重新解析英文剧名；**即使关闭自动开关，手动按钮仍可用**。
- `/api/mirror/run` 返回 `rename_enabled` 与 `rename{works, renamed, skipped, ascii, untranslated, failed, errors, untranslated_works, idle_seconds}`；`/api/mirror/status` 回显 `rename_errors` / `untranslated_works` 与 `files_renamed` / `files_rename_failed` / `works_without_english` 计数。
- 管理页新增「B 库单集/电影文件英文改名」开关、「按英文规范改名」与「重新解析英文名并改名」按钮；同步结果提示带「改名 N · 待翻译作品 N · 改名失败 N」；状态卡新增「英文名待处理 / 改名失败」两张清单。
- `db.py` 补列：`mirror_rules.rename_files`、`mirror_media.english_title/english_source`、`mirror_files.target_name/rename_status/rename_error`；老库升级自动 ALTER，不用重建数据库。

### 五、测试与交付
- 新增 `tests/test_v086_file_rename.py` 18 项：只换中文片名段、ASCII/非法英文名不改、TMDB 优先且映射保持、AI 兜底、无英文名不改并列清单、幂等、改名后仍能反查 B 库且不重复复制、单文件失败隔离并持久化、冲突加 `-vN`、文件间风控间隔、**A 库与 B 库目录名零改动**、关闭开关时手动端点仍可用、开关与状态回显、版本与 UI 契约、**改名整体异常不阻断手动 / 定时同步管线（2 项）**。
- 全套 `184 passed`，前端 `vite build` 通过。
- **隔离保护**：新增 `main._safe_rename()`，手动 / 定时同步 / 任务轮询里的改名整体异常只记日志与 `rename.errors`，绝不阻断已完成的复制与后续入库识别推送；两项专项测试锁死这条边界。
- **升级提示**：存量已同步文件不会自动改名（改名随后续同步 / 任务轮询发生），升级后到「镜像同步」点一次「按英文规范改名」即可，不重新复制文件。真实网盘 `rename` 对中文→英文文件名的接受度与审核结果仍需真实环境确认。

---

## v0.8.5 (2026-11-18)

按用户三轮明确口径接通「镜像完成 → 刷新入库 → 识别 → 只推本轮识别成功影视」链路：
「同步完没有自动触发资源库扫描入库」→「扫描入库完，识别成功（获取到海报），自动按照 tg 分发规则推送」→
「**镜像完成不是群推送**，镜像完成，触发资源库入库刷新，识别影视，识别成功的影视就推送」。

本版**反转**了 v0.8.0~v0.8.4 写死的 V2.0 第十章「镜像完成不自动推送 Telegram」红线，
但没有放开两道防群推闸门（见第二节）。

### 一、`auto_identify` 是死配置（头号根因）
- `MirrorRule.auto_identify` 在 v0.8.0 就已经存库、`/api/mirror/config` 也回显，前端初始 state 里也有 `auto_identify: true`，但 `mirror_run()` 与 `_scheduled_mirror()` **从未读取它**；保存开关后不产生任何运行时效果。
- 前端「立即同步」硬编码 `runMirror(false)` → `/mirror/run?post_identify=false`，永不扫描；「同步并识别（不推送）」传 `true`，但 `mirror_run()` 强制 `publish_after_identify=False`。
- 定时镜像 `_scheduled_mirror()` 只有 `sync_rule()` + `backfill_target_file_ids()`，完全没有扫描。
- 修：新增共享管线 `_mirror_post_sync_pipeline()`，手动与定时两条路径统一调用；开关默认开启。

### 二、管线边界（防群推红线）
- 管线只做三件事：① `run_scan(_effective_scan_root(), resume=False)` 刷新 B 库入库；② `_post_scan_identify(db, publish_after_identify=True, limit=500)` 识别待识别资源；③ 本轮识别成功且有海报的影视按启用规则入队（`_enqueue_after_identify` → `_enqueue_ready`）。
- **不调用** `process_change_events(db, publish=True)`：v0.8.0~v0.8.4 刻意积压了 `queue_id=0` 的内容变化事件，在此放开会一次性批量补推历史更新。返回值里的 `changes_pending` 只是只读计数。
- 不做对账删除、不重建/取消分享、不回溯推送历史已识别资源；`_enqueue_ready` 的作品级去重保证同作品同频道已推过就不再入队。
- 内容变化更新仍由用户主动的「立即扫描 / 重新扫描库 / 定时扫描」按既有机制处理。

### 三、手动与定时两条路径
- `/api/mirror/run` 的 `post_identify` 改为 `bool | None = None`：不传 = 遵循 `auto_identify`；`false` = 仅同步；`true` = 开关关闭也强制执行。
- 返回 `pipeline_enabled` 与 `pipeline{files, directories, complete, root_source, identify, queued, changes_pending}`。
- 定时镜像按开关走同一管线；`last_message` **追加**「[自动入库] …」而不是覆盖，保留 v0.8.4 的文件级复制错误诊断。

### 四、管理页
- 镜像设置新增「同步后自动入库识别并推送」开关；同步状态「生效配置」回显 `auto_identify`。
- 按钮改为「立即同步」（遵循开关）、「强制入库识别」、「仅同步」、「继续轮询任务」，删除语义冲突的「同步并识别（不推送）」。
- 同步结果提示追加「自动入库 N 文件 · 识别成功 N · 入队 N · 内容变化待处理 N」。
- `/api/mirror/config` 的 `note` 修正：v0.8.1 文案仍写 `* 命名` 与「镜像完成不会自动推送 Telegram」，两处均已过时。

### 五、测试与交付
- 新增 `tests/test_v085_post_sync_pipeline.py` 14 项：手动/定时两条路径都读开关、显式 `true/false` 覆盖开关、识别失败与无海报不入队、历史已识别资源不回溯推送、同作品已有队列项不重复入队、**历史 `queue_id=0` 事件保持原样且 `process_change_events` 零调用**、管线不做对账、配置与版本口径一致。
- 全套 `166 passed`，前端 `vite build` 通过。
- **行为变更提示**：升级后默认开启自动链路。若不想让镜像同步触发推送，到「镜像同步」关闭开关，或只用「仅同步」按钮；`queue_id=0` 的历史内容变化事件**不会**被本版补推。

---

## v0.8.4 (2026-11-18)

按用户实测反馈「**影视目录的文件夹创建正常、命名正常，对应的文件没有镜像过去**」修复文件复制链路。v0.8.2 解决的是「建目录失败看不到原因」，本版解决的是「目录建好了但文件没过去、且反复同步无效」。

### 一、未完成的文件被永久跳过（头号根因）
- `sync_rule()` 旧版把该作品下**所有** `MirrorFile` 塞进 `existing = {(source_file_id, fingerprint): row}`，只要键命中就判 `unchanged` 跳过。上一轮 `copy_file` 抛异常或任务未确认时留下的是 `copying` / `failed` / `unknown`，文件根本没到 B 库，下一轮却被当成「已存在」，永远不再发起复制。
- 修：只有 `status == "synced"` 才算已到位；`pending` / `copying` / `failed` / `unknown` 归入 `RETRYABLE_FILE_STATUS`，**复用同一行重新发起复制**（不新建行，避免唯一键冲突与历史留痕膨胀），统计新增「重试」计数。
- **防重复复制**：重试前先只读列 B 库该作品目录（含直属子目录），按「归一化文件名 + 大小」核对。任务其实已成功、只是轮询超时的，直接回填 `target_file_id` 并标 `synced`，不再重发 `copy_file`——需求明确禁止「先删旧再复制」。`backfill_target_file_ids()` 同步复用这个核对逻辑，失败/未确认记录若已在 B 库存在也会纠正为 `synced`。

### 二、复制任务失败被误记成「待确认」
- 前端 JS `index.4998cfbcbd.js` 的轮询函数 `p5` 给出确切语义：`status=2` 且 `detail.code !== 0` → 失败（如 157 云盘空间不足）；`status=3` → 失败；只有 `status=2` 且无错误码才是成功。旧版 `get_task_status()` 丢掉了 `data.detail`，且只认 `status=2` 为完成，其余一律记 `unknown`。
- 修：`get_task_status()` 原样返回 `detail`；新增 `_task_outcome()` 区分 `done` / `failed` / `pending`；失败时把 `MirrorTask.status`、`MirrorFile.status` 标 `failed` 并写入可读错误（含 `detail.msg`），下一轮自动重试。`poll_pending_tasks()` 也按同一语义处理。

### 三、文件级错误是新的诊断黑洞
- v0.8.2 只把 `create_dir` 的真实报错落库回显；文件复制的 `stats["errors"]` 仅存在于 `POST /api/mirror/run` 的**那一次响应**里，刷新页面即丢，`rule.last_message` 也只有计数，界面会显示「已同步」而 B 库是空目录。
- 修：`MirrorFile.error` / `MirrorTask.error` 持久化；`last_message` 追加「复制失败 N · 首个文件错误：…」；`GET /api/mirror/status` 新增 `counts.files_failed` / `files_copying` / `files_unknown` / `files_retryable` / `tasks_failed` 与 `file_errors[]`（最近 50 条，含作品名、文件名、任务 ID、真实报错）。管理页镜像同步新增「文件复制失败 / 待重试」清单、状态卡新增失败计数，「立即同步」与「轮询任务」提示显式带出失败数与首个错误。还有未完成文件时不把作品标 `synced`。

### 四、列目录请求体与分页判定对齐抓包
- `w.har` 中网页端 `get_file_list` 的真实请求体是 `{pageSize:50, orderBy:3, sortType:1, parentId, page:0}`，响应 `data.total` / `data.list`。旧版自造了 `needSubFolderStat` 字段、发 `pageSize:100`，且用 `page*100 >= total` 判完整——接口实际每页返回不足 100 条时会提前结束并误判为「分页不完整」，整轮镜像直接中止或漏掉文件层条目。
- 修：请求体按抓包对齐（`LIST_PAGE_SIZE=50` + `orderBy` / `sortType`），分页改用「累计条数 vs total」判定，短页但 `total` 更大时明确判不完整。`scanner.py` 的分页不受影响，仍用独立逻辑。

### 五、接口取证口径更正（重要）
- 复查原始 `w.har`：54 条请求里**没有任何一次 `copy_file` 真实请求**，抓到的写请求只有 `create_dir` / `rename` / `delete_file` / `get_task_status`。`copy_file {fileIds, parentId} → data.taskId` 来自前端 JS 的 `onCopyTo` 调用代码，**不是抓包响应**。
- 因此把 `copy_file` 从「抓包已确认」改标为「仅前端 JS 契约，待 HAR 复核」，并加入 `UNVERIFIED_ENDPOINTS`。这与用户现象一致：抓包确认的建目录能用，只有 JS 契约的复制接口需要进一步取证。**请在网页端手动执行一次「复制到」并抓包**，重点看 `data.taskId`、错误码（如 157 空间不足）与鉴权差异。

### 六、验证与仍待确认
- `pytest tests -q`：**152 passed, 1 warning**（新增 `tests/test_v084_file_copy.py` 10 项；更新 `test_v081_mirror_dirs.py` 的待验证接口契约断言）；`vite build` 通过；`py_compile` / `git diff --check` 通过。
- **仍待用户实测**：升级后点「立即同步」，确认 B 库空目录里的文件被补上；看「文件复制失败 / 待重试」清单是否给出 `copy_file` 或 `get_task_status` 的真实报错；若全部卡在 `copy_file`，按第五节补抓 HAR。投稿分享转存 HAR、`QueueItem` / `DistributionEvent` 的 `source/mode` 数据层隔离仍未闭环，**本版不宣称全面功能实现**。

---

## v0.8.3 (2026-11-18)

按用户「库的复制已实现」后的三条实测反馈修复：**命名字符、扫描根目录、日志膨胀**。

### 一、网盘拒绝 `*`，B 库影视主目录改用 `·`
- 真实环境 `POST /userres/v1/file/create_dir` 返回 `code=141 msg=文件夹名包含非法字符: *`，v0.8.2 只能降级成不带标记的标准影视名。本版按用户要求把标记换成 `·`：`大醉侠 (2002) {tmdb-135646}` → `大·醉·侠 (2002) {tmdb-135646}`（中文按字符、英文按单词，括号年份与 TMDB 标记原样）。
- `standard_media_name()` / `normalize_work_name()` 同时识别 `*` 与 `·`：旧带 `*` 名称就地转换；v0.8.2 已降级创建的**无标记目录被归一化命中复用**，不重复建目录、不改存量目录名；A/B/无标记三种写法仍落到同一作品键。
- 分类目录改为直传 A 库原名，原名里带中点也不会被剥离（新增 `动画·电影` 1:1 回归）。
- 保底降级仍在：只有网盘连 `·` 也拒绝时，才自动降级为无标记标准影视名，`created_fallback` 与真实报错照常落库回显。

### 二、资源库定时配置不再有目录 ID 输入框
- 删除「扫描根目录（自动引用，无需填写）」输入框与 `rootSourceLabel`，界面只保留一句「自动引用镜像同步 B 库 ID」说明。
- `ScanConfig` 移除 `root_id`，保存扫描计划不再把 B 库 ID 写进 `ScanTask` 形成第二份配置；扫描（含定时任务）统一由 `_effective_scan_root()` 实时取值，改 B 库 ID 立即生效。

### 三、日志保留策略（自动清理 + 手动清空 + 容器限额）
- 此前 `AuditLog`、`ResourceScanBatch`、`MirrorTask`、`ResourceVersion`、`DistributionEvent`、`QueueItem`、`MirrorFile(superseded)` 全部只增不减，SQLite 与界面列表会无限膨胀。
- 新增 `log_retention.py`：保留天数（默认 30）+ 每表条数上限（默认 5000）+ 自动清理开关；管理页「操作审计 → 日志保留与清理」可配置、可「立即清理」、可「清空全部日志」（需二次确认）。
- **绝不误删业务关键行**：running 扫描批次、pending/running 镜像任务、`queue_id=0` 待处理分发事件、pending/retry/review 队列项、非 `superseded` 文件映射一律保留；资源、目录映射、分享链接不在清理范围。
- 自动清理在启动时与每天 03:30（Asia/Shanghai）各跑一次；两个 compose 文件给 stdout 日志加 `json-file` 限额 `3 × 10MB`。
- 配置走运行时加密落库（`log_retention_days` / `log_max_rows` / `log_auto_prune`），不新增 `.env` 项；API：`GET /api/logs/overview`、`POST /api/logs/config|prune|clear`。

### 四、回归
- `pytest tests -q`：**142 passed**（新增 `tests/test_v083_fixes.py` 11 项；`test_v082_mirror_diagnostics.py` 补 1 项 `code=141` 回归；v0.8.0 / v0.8.1 / v0.8.2 命名契约断言同步更新）。
- `vite build` 通过、`py_compile` 通过、`git diff --check` 通过。
- **仍待真实环境确认**：`·` 是否被该网盘接受、已复制库的无标记目录是否按预期复用、日志自动清理在真实数据量下的耗时；投稿转存 HAR 与 `QueueItem`/`DistributionEvent` 的 `source/mode` 数据层隔离仍未做。

---

## v0.8.2 (2026-11-18)

按用户实测「镜像库同步并没有成功」修复：42 部作品全部 `missing` / `blocked` / 文件数 0，而界面只显示通用文案「请在 B 库该父目录下建立此目录后重新同步」，**真实错误被吞掉，无法判断根因**。

### 一、诊断黑洞（定位根因的前提）
- `mirror_status()` 原先把 `missing_dirs[].tip` **硬编码**成通用建议，覆盖了 `sync_rule()` 里记录的 create_dir 真实报错。现在 `MirrorDir` 新增 `error` 列，失败原因持久化并原样返回，管理页「待创建目录 → 失败原因」直接显示接口报错。
- `_target_children_cached()` 原先把「B 库访问失败」吞成「B 库是空目录」，接着对每部作品各调一次 create_dir 全部失败。现在异常向上抛，且 `sync_rule()` 开头**预检 B 库根目录可读**：不可读时直接中止并给出含目录 ID 与接口错误的明确提示，不会留下 42 条无意义的 missing。
- 同步结果 `last_message` 带首个建目录错误；`/api/mirror/status` 回显 `config`（`auto_create_dirs` / `star_naming` / A/B 目录 ID / 空闲时间），一眼看出自动创建是否被关掉。
- 容器日志新增 `[mirror]` 建目录失败与同步异常记录，便于 `docker compose logs` 排查。

### 二、让同步真正能成功
- 网盘若拒绝带 `*` 的目录名，`create_dir` 失败后自动用**不带 `*` 的标准影视名**重试一次；成功后整轮后续作品直接用标准名，并记录 `MirrorDir.status=created_fallback`、`MirrorMedia.title_mirror` 更新为实际名称。归一化键不变，下次同步仍能复用同一目录。
- 关闭自动创建时，失败原因明确写「自动创建目录已关闭：请在管理页开启」，不再伪装成「请手工建立」。
- `auto_create_dirs` 为 NULL 时按开启处理（列本身 NOT NULL，仅防御异常数据；也已排除 NULL 是本次根因）。

### 三、回归
- `pytest tests -q`：**130 passed**（新增 `tests/test_v082_mirror_diagnostics.py` 6 项：真实报错持久化与回显、B 库根目录不可访问明确中止、带 `*` 名称失败自动降级、开关关闭原因、配置回显、生效配置一致性）。
- `vite build` 通过。

### 升级后请做一次诊断
点「立即同步」，看「同步状态 → 生效配置」与「待创建目录 → 失败原因」：
- 提示 **B 镜像库根目录不可访问** → 核对镜像设置里的 B 库目录 ID 与光鸭登录态；
- 提示**目录名非法 / 名称不允许包含星号** → v0.8.2 已自动降级为不带 `*` 的标准名，同步应能完成；
- 提示其它接口报错（权限、会员、限频等）→ 把容器日志 `docker compose logs --no-color --since 1h ya-tg > ya-tg.log` 发来，按真实报错处理。

---

## v0.8.1 (2026-11-18)

按用户实测反馈修复 A/B 镜像与分享粒度，并把抓包 HAR 里已确认的写接口落地。HAR 原始凭证已脱敏，取证结论见 `docs/光鸭接口取证.md`。

### 一、分类目录识别与 B 库 1:1 镜像
- `mirror._discover_works()` 不再把 A 根目录的直接子目录一律当作影视主目录：结合目录名线索、子树是否直接含视频文件、是否像作品名，逐层找到真正的作品主目录，并记录分类目录链 `category_path`。
- B 库按 A 库结构自动建目录：
  - **分类目录**（如「动画电影 / 国产电影 / 欧美电影 / 日韩电影」）按**原名** 1:1 创建，不改名、不加 `*`；
  - **影视主目录**按 `*` 约定创建；
  - **子目录**（如 `Season 1`）按原名创建。
- 新增 `mirror_dirs` 表记录每个目录的 A→B 映射（`kind=category/work/season`、`status=mapped/created/missing`）。`GET /api/mirror/status` 返回 `dirs` 与 `missing_dirs` 清单，管理页可直接查看。
- 开启「B 库缺目录自动创建」时不再要求手工预建；关闭时只登记 `missing_dirs`、作品标 `blocked`（**不是 failed**），不再把 47 部作品一次性打成失败。旧版误判留下的空 `failed` 记录会被清理。

### 二、B 库 `*` 命名规则纠正
- 用户纠正：**括号里的年份与 TMDB 标记不加 `*`**。
  ```
  大醉侠 (2002) {tmdb-135646}  →  大*醉*侠 (2002) {tmdb-135646}
  ```
- 括号段整体保持原样，括号前只保留一个空格；纯英文片名改为按「单词」插 `*`（中文仍按字符），避免生成 `S*p*i*d*e*r` 式乱码目录名。

### 三、HAR 取证后的写接口
`GuangYaWebFiles` 新增三个已确认写接口，URL / 请求体 / 响应体均有契约测试锁死：

```http
POST /userres/v1/file/create_dir   {"parentId":"...","dirName":"..."} → data.fileId
POST /userres/v1/file/rename       {"fileId":"...","newName":"..."}
POST /userres/v1/file/delete_file  {"fileIds":["...","..."]}          → data.taskId
POST /userres/v1/get_task_status   {"taskId":"..."}                     → data.status（2 = 完成）
```

- `delete_file` 支持批量 `fileIds`，返回 `taskId` 后需轮询；没有 `taskId` 直接报错，不假装成功。
- 前端 JS bundle 里还出现 `move_file` / `recycle_file` / `clear_recycle_bin` 等路径，但**没有请求体证据，不实现、不猜参数**。
- 需求文档 8.6 的待验证清单现在只剩「投稿分享转存（TgtoDrive 侧接口，未抓包）」。

### 四、文件操作风控节流
- `MIN_FILE_IDLE_SECONDS = 0.5`：来自官方 OpenAPI v1.3 §10 写接口 2 次/秒限频，是**硬下限，人为不可调低**，前端 `min` 与后端 400 校验双重约束。
- `MirrorRule.file_idle_seconds` 可在管理页调高（默认 1.0 秒，上限 60 秒），每次 `copy_file` / `create_dir` / 变化更新前按 `max(配置值, 0.5)` 等待；`get_task_status` 另有 0.2 秒轮询保护。
- 任务轮询改为**批量**提交后再统一等待，避免逐条阻塞放大同步耗时。

### 五、电影按作品目录分享
- 旧逻辑只有 `media_type == "tv"` 才计算 `share_dir_id`，电影一律 `share_scope="file"`，导致电影分享的是单文件而不是对应目录。
- `series_dir_info(..., media_type="movie")` 现在把**电影主目录 = 直接父目录**，电影也走目录分享；若电影文件直接散放在分类目录下（父目录名像分类且无年份 / TMDB 标记），退化为按文件分享，避免误把整个分类目录当成一部作品。
- `create_share()` 与 `publisher.ensure_share()` 改以 `bool(dir_id)` 判断是否按目录分享，不再按媒体类型写死；识别与入队时若缺 `share_dir_id` 会现场补算。

### 六、扫描设置合并到资源库
- 删除侧栏独立的「扫描设置」页与独立 section；扫描计划 / 断点 / 批次保护折叠进「资源库」，页头新增「立即扫描」「扫描计划」按钮。
- **扫描根目录 ID 不再重复填写**：`_effective_scan_root()` 优先引用「镜像同步」里已填的 B 库目录 ID（`ScanTask.root_id` / `.env` 仅作兜底）；`GET /api/scan-task` 返回 `effective_root_id` 与 `root_source`，前端只读展示。`scan_now` / `rescan_library` / 定时扫描统一走有效根目录。

### 七、诊断与界面
- `POST /api/mirror/run` 异常不再吞成笼统 502：保留异常类型与消息并写入 `MirrorRule.last_status=failed` / `last_message`。
- 同步状态新增「目录已映射 / 自动创建目录 / 待创建目录 / 文件操作下限」计数，新增「待创建目录」「目录映射清单」两张表与影视清单的「分类目录」列。
- 同步结果提示合并成一条，不连弹多个提示。

### 八、取证工具随仓库交付
- 新增 `scripts/har_extract.py`：HAR 脱敏提取、base64 响应解码、前端 JS 接口路径汇总、凭证残留自检；`.gitignore` 禁止 `*.har` 入库，避免原始登录凭证外泄。补抓「投稿转存」的步骤见 `docs/光鸭接口取证.md` 第七节。

### 回归
- `pytest tests -q`：**124 passed**（v0.8.0 为 110，新增 `tests/test_v081_mirror_dirs.py` 14 项）。
- `vite build` 通过。旧用例 `test_mirror_missing_target_dir_is_skipped_not_created` 改为 `..._when_auto_create_off`，显式关闭自动建目录后断言 `missing_dirs` 与 `blocked`。

---

## v0.8.0 (2026-11-18)

按《tg-gy 最终版项目开发需求文档》的全局架构推进第二批：A/B 镜像同步、扫描批次表、内容变化检测、完结校验与手动打标、用户互动/TgtoDrive 对接。同时把扫描设置页改成文档要求的时间间隔按钮。

### 需求2：A 源头库 → B 镜像库
- 新增 `mirror_rules` / `mirror_media` / `mirror_files` / `mirror_tasks` 四张映射表；A/B fileId 不同，映射单独保存，绝不把 A 的目录链或 `share_dir_id` 搬到 B。
- `GuangYaWebFiles` 实现文档第八章**已确认**的两个接口，URL 与请求体按原文实现并有契约测试锁死：
  ```http
  POST /userres/v1/file/copy_file      {"fileIds":["..."],"parentId":"..."} → data.taskId
  POST /userres/v1/get_task_status    {"taskId":"..."}                     → data.status
  ```
  只把 `status=2` 当完成；其它取值原样记录 `raw_status` 并标记 `unknown`，不猜成功/失败，可继续轮询。
- 增量同步：只读遍历 A 库 → 按作品主目录分组 → 用 `size:utime` 指纹比对 → 只复制新增/变化文件 → 轮询任务 → **单部影视完成即提交入库**。身份用 `TMDB ID + 类型 + 季 + 集`，不明确时只允许新增、禁止自动替换。
- 禁止「先删旧再复制」：内容变化时旧 B 文件保留并标记 `superseded`，只新增复制记录。
- **B 库带 `*` 命名**：`normalize_work_name()` 剥掉 `*` 与 `{tmdb-}` 标记，A/B 同剧归一到同一作品键；`standard_media_name()` 保证资源库、分享标题、TG 推送一律用标准影视名。带 `*` 的目录名只存在于网盘。
- **镜像完成禁止自动推 TG**：镜像模块不写 `push_queue`、不调用任何入队函数；`POST /api/mirror/run?post_identify=true` 可额外做 B 库扫描+识别，但强制 `publish_after_identify=False`。
- 管理页新增「镜像同步」：A/B 目录 ID、间隔按钮、启停、立即同步、继续轮询、同步状态与影视映射清单。

### 扫描批次保护与扫描设置
- 新增 `resource_scan_batches` 表；`run_scan()` 每轮写批次（`complete` / `resumed` / `seen_json` / `reconcile_allowed`）。`_reconcile_library()` 传入 `batch_id` 时以批次表为**唯一权威信号**，批次未授权一律跳过。管理页新增批次列表。
- 扫描周期改成按钮预设（10/15/30 分钟、1/2/6/12 小时、每天），保留可折叠的高级自定义 Cron。

### 需求3：完结/追更手动修正与内容变化
- `Resource.finish_locked` + `POST /api/library/batch` 新 action `set_finish`：按整部作品标记 `ended` / `returning` / 清空 / `auto`（恢复自动）。手动标记后 TMDB 自动回填与手动重新识别都不得覆盖，卡片角标显示「·手动」。批量操作条与作品卡下拉均可操作。
- 新增 `GET /api/library/finish-check`：TMDB 季数/已播出集数与本地实际文件比对，给出「应有集/本地集/缺集/建议」，只读核对不自动改状态。`tmdb._normalize()` 补回 `number_of_seasons` / `number_of_episodes` / `tmdb_status`。
- 修复一个会导致裂卡的真实缺陷：`_apply_identification()` 在缺目录链时会把「Season 1」写进 `share_dir_name`，旧作品键直接拿它当作品名，导致识别前后同一部剧裂成两张卡。`work_group_key()` 现跳过季目录/通用目录名。
- 新增 `resource_versions` / `distribution_events`：扫描发现 `size/utime` 变化时只留版本，**不重建分享、不取消再创建**；同一批变化按作品合并成唯一一条「内容更新」事件，只重置一条队列项为待发送，不逐集重复推送。无变化不产生事件。

### 需求4：用户互动 / TgtoDrive
- 新增 `user_contributions` / `media_requests`；新增 Bot `getUpdates` 轮询（Telegram 官方 API，无需抓包）：`/want`、`/contribute`、`/donate`、`/help`。管理页「互动中心」可配置、测试连接、审核投稿、手工添加想看关键词、设置打赏。
- TgtoDrive OpenAPI 按本地实证结构实现「GET 全量 → 内存合并 → POST 回写 → 回读校验」，Bearer 鉴权；只按幂等 id `kw_<tmdb>_<season>` 新增/更新 `source=ya-tg` 的规则，同 id 属其它来源直接返回 `conflict` 且一次都不写回，绝不覆盖原有关键词与其它项目规则。
- 凭证类配置继续走运行时加密落库（`tgto_*` / `contribution_*` / `donation_*`），已登记到 `DEFAULTS`，不会出现保存被静默忽略。

### 明确边界：仍待验证的光鸭接口（文档 8.6，未实现、未猜测）
创建文件夹、重命名文件夹（B 库自动加 `*`）、删除 B 库文件、删除/批量删除目录、投稿分享转存。因此：B 库影视目录需先在光鸭网页端手工建立；镜像不会自动改名或删旧文件；投稿只登记与审核，不自动转存入库。管理页会直接列出这份待验证清单。

### 升级提示
- 升级后在「镜像同步」填 A/B 目录 ID 并保存，再到「资源库」点一次「重新扫描库」补齐批次与目录链。
- 「完结校验」是只读的；确认识别有误后在作品卡「完结状态」下拉里手动标记并锁定。

### 测试
- 新增 `tests/test_v080_mirror_and_interaction.py`（15 项）：带 `*` 归一化、身份置信度、间隔预设往返、复制接口契约、增量/无变化/变化/未知状态/缺少目标目录、镜像不推 TG、手动完结锁定与解锁、批次权威、变化事件合并与分享复用、完结校验、TgtoDrive 合并与冲突、Bot 投稿/想看。
- 全套 **110 项通过**，前端 `vite build` 通过。

### 镜像
```bash
docker pull abson2/ya-tg:v0.8.0
```

---

## v0.7.1 (2026-11-18)

需求3 补漏修复版：把 v0.7.0 里「代码写了但链路没通」的四项真正接起来，并按最终版需求文档第 12.2 节补齐扫描批次保护。**本版仍不含** A/B 镜像同步（需求2）与投稿/TgtoDrive 对接（需求4第二批），这两项按全局架构分阶段推进，不因本版发版而标记为完成。

### 用户反馈的四项修复
- **推送集数/大小显示不对**：根因是 `publisher._build_message()` 只用 `share_dir_id` / `tmdb_id` 找同剧成员，而这两个字段只有识别成功才写入，未识别单集被整批漏算；且集号只读 DB 的 `season/episode`，同样识别后才有。现统一改用 `utils.work_group_key()` 圈定同剧全部单集，用 `is_video_file()` 排除字幕/nfo，用 `work_episode_numbers()` 在 DB 缺字段时从文件名现场解析季集号。36 集里仅 1 集识别成功的复现场景，由「共 1 集 / 2.0GB」修正为「共 36 集 / 72.0GB」。
- **作品键裂卡**：`normalize_work_name()` 的括号噪声正则补上 `{}`，并去掉裸 `tmdb-` / `imdb-` 标记。A/B 库标准目录名 `侠客行 (2001) {tmdb-135646}` 与已识别单集的 `share_dir_name=侠客行` 现归一到同一作品键，不再一部剧拆成两张卡。展示（`/api/library/series`）、分享、推送三处共用 `work_group_key()`，且只依赖扫描阶段就有的字段。
- **完结标签没实现**：`tmdb._normalize()` 与 `Resource.finish_status` 在 v0.7.0 已有，但存量已识别资源从未回填。新增 `_post_scan_identify()` 的回填分支：对已识别、有 `tmdb_id`、缺 `finish_status` 的剧集回查 TMDB detail 补 `ended/returning`，按 TMDB ID 去重请求、限量 60 条/轮。TMDB 未配置/401 时静默降级，不阻断扫描。
- **扫描后不自动识别 / 没有重新扫描库**：
  - `POST /api/library/rescan` + 资源库页「重新扫描库」按钮：全量重扫 → 对账移除 B 库已不存在的影视（删除前先取消分享、清队列）→ 自动识别 → 完结回填，一次返回统计。前端对全量重扫单独放宽请求超时到 180 秒。
  - `POST /api/scan-now` 增加 `auto_identify` 参数，扫描完成后默认自动识别；Cron 定时扫描改走 `_scheduled_scan()`，同样自动识别，但**不做对账删除**，避免接口抖动误删。
  - `scanner.run_scan()` 新增返回 `seen_file_ids` 与 `complete`，供对账判断。

### 扫描批次保护（最终版需求文档 12.2）
- `_reconcile_library()` 强制三重条件同时满足才允许清理：全量扫描（非断点续扫）、全部分页读取成功、`seen_file_ids` 非空；否则返回 `skipped` 原因（`incomplete_pages` / `resumed_incomplete_seen` / `empty_seen`），一条数据都不删。
- `run_scan()` 按目录累计实际抓取条数与接口 `total` 比对；覆盖「total=150、第 2 页提前返回空页」这类 `page*100 >= total` 但实际少读数据的隐蔽不完整批次。API 异常则直接抛出，调用方走 502，不进入对账。

### 镜像同步的推送隔离预埋
- `_post_scan_identify()` 增加 `publish_after_identify` 开关：镜像同步复用识别管线时传 `False`，识别与回填照常进行但绝不自动入队推送 TG，满足「镜像完成禁止自动推送」的隔离要求。
- **边界说明**：这是调用层开关，不是完整隔离。数据层独立状态（`QueueItem` 的 source/mode）、`mirror_rules` / `mirror_media` / `mirror_files` / `mirror_tasks` / `resource_scan_batches` 映射表、网页端 `copy_file` / `get_task_status` 客户端均尚未实现；8.6 列出的创建文件夹、重命名、删除、投稿转存接口仍待抓包验证，不会凭猜测落地。

### 升级提示
- 升级后建议在资源库点一次「重新扫描库」：全量重扫会补齐旧资源缺失的目录链，自动回填完结状态，并清理网盘里已删除的旧记录。
- 该按钮会取消被移除资源的光鸭分享链接，属预期行为；若本轮分页不完整，按钮会显示「对账已跳过」并保留全部数据。

### 测试
- 新增 `tests/test_v071_scan_pipeline.py`（9 项）：`{tmdb-}` 归一化、36 集整剧统计、非视频文件排除、文件名现场解析 `S01E28`、扫描后自动识别与完结回填、`publish_after_identify=False` 不入队、TMDB 失败降级、批次保护三类跳过、完整批次对账清理、短分页批次判定、重扫端点返回统计。
- 全套 **95 项通过**，前端 `vite build` 通过。

### 镜像
```bash
docker pull abson2/ya-tg:v0.7.1
```

---

## v0.7.0 (2026-11-18)

四大需求分批交付的第一批：授权脱敏、资源库重构与批量管理、TG 分发配置升级（纯本地功能）。镜像库复制（需求2）与投稿/TgtoDrive 对接（需求4第二批）按计划放下一版。

### 需求1：光鸭授权账号脱敏
- 新增 `utils.mask_account()`：`/api/sms/status` 的 `account`、`/api/auth/status` 的 `sub` 返回前已打码（手机号 `138****5678`，其它 ID 保留头尾）
- 前端「用户 ID」标注「已脱敏」。Token 本就加密落库，本次堵住展示层泄露

### 需求3：资源库重构与批量管理
- TMDB `_normalize()` 补 `finish_status`（剧集 status → ended/returning），`Resource` 加 `finish_status` 列并随识别落库；`library_series()` 返回 finish_status/share_duration，并支持 `finish/identify_status/share_status` 筛选参数
- 资源库加一级状态栏（识别：全部/已识别/待识别；类型：全部/电影/剧集/完结/追更），参考用户海报墙布局；分享状态/效期/完结追更作角标
- 新增 `POST /api/library/batch`：批量设置效期（1/7/30天/永久）、取消分享、重新分享、批量重识别；按作品代表资源整剧处理，单个失败不影响其余
- 前端作品卡支持勾选/全选、批量操作条；**移除单集卡片/单集列表视图**，统一为整部作品海报墙

### 需求4第一批：TG 分发配置升级（纯本地）
- 新增运行时配置与端点：`GET/POST /api/tg/extra-config`（推送模式 channel/bot_channel/custom_bot_group、自定义 bot token+群聊、福袋 bot 用户名、链接样式、详情篇幅）、`GET/POST /api/reward/config`（赞赏码）
- 分享链接按钮化：`tg_link_style=button` 时用 Telegram inline_keyboard 显示「📥 获取资源」按钮 + 可选「🎁 福袋/入库」跳转（福袋 bot `?start=library`），并从正文去掉纯文本链接
- 精简详情：`tg_detail_level=compact` 时简介压到 110 字
- `custom_bot_group` 模式用自定义 bot token/群聊覆盖发送；新增模板变量 `{{reward_code}}`

### 下一版待办（需求2 + 需求4第二批）
- 需求2 镜像库复制：光鸭官方 OpenAPI 无 copy 接口、写接口默认关闭(123)且需 VIP(430)+开放平台应用；用户选择抓包网页端复制接口后实现
- 需求4 投稿模块（投稿转存/我想增加关键词监控）依赖 TgtoDrive（用户确认已配光鸭）+ 新增 bot 接收消息(getUpdates)模块；关键词监控复刻 embyhub 的 `kw_<tmdb>_<season>` 幂等方案，不覆盖原有规则

### 测试
- 新增 `tests/test_v070_features.py`（8 项）：脱敏、TMDB 完结状态、落库、批量取消/设效期、状态筛选、TG 配置、消息精简
- 全套 **86 项通过**，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.7.0
```

---

## v0.6.5 (2026-11-18)

重构推送触发链路：扫描只入库，识别成功且有 TMDB 海报后才入队；同一作品（整剧）只推一条，不再一集一条；资源库展示与推送共用同一作品键；补齐整剧大小/集数与逐条发送节流。

### 问题（用户反馈）
- 推送从扫描就开始了，新剧一入库就一集一条推，太不优雅；要求「扫描只入库，识别完成拿到海报后才推」
- 已升级到最新版仍一集一集推；识别成功的会分享剧目录，但同剧显示两张卡，集数显示 `E25-E25`
- 虽然分享是剧文件夹链接，但 TG 消息里文件大小、剧集信息都是错的（单集大小/无集数）
- 推送间隔没起作用，要手动可调，避免 TG 风控

### 分享粒度修正：剧集一律按文件夹（逐集推送的根因）
- 根因：`series_dir_info()` 在缺目录链（旧数据/未重扫）时 `scope="file"` 退化为按单集分享；手动「分享」端点 `create_share()` 更是一直直接用 `x.file_id` 按单集建链。单集分享 → 单集链接 → 逐集推送
- `series_dir_info()`：只要有父目录（parent_id）就按目录分享，缺目录链时用 parent_id 兜底，绝不退化成单集（仅连父目录都没有才无法按目录分享）
- 手动「分享」端点改为按剧集目录建链：目录 fileId + 标题带季，同目录已有分享直接复用，新分享同步给同目录所有单集，返回 `scope`/`members`
- 旧剧集入队前现场补算：已识别剧集若缺 `share_dir_id`，`_enqueue_ready()` 调 `series_dir_info` 现场补齐，保证推送也走整剧目录分享

### 推送重构：识别后才入队 + 整剧单条
- 扫描链路 `scanner.py` 移除规则加载与入队逻辑，`run_scan` 只负责把文件落库
- 新增 `_enqueue_ready()` / `_enqueue_after_identify()`：只有 `identify_status=identified` 且 `poster_path` 非空才入队；`identify` / `auto_identify` / `identify_all` 识别成功后统一触发
- 同一作品同一频道只入一条：作品键优先归一化作品名/目录，展示与推送共用 `_series_group_key()`，保证「一张卡 = 一条推送」
- 修复批量识别去重失效的真实 bug：`Session` 为 `autoflush=False`，入队后未 `flush` 导致前一条队列项对后续同剧单集不可见，36 集全部重复入队
- `_enqueue_existing()`（保存规则回溯）同步遵守「已识别 + 有海报 + 同作品一条」，未识别资源不再被补入队列
- 一次性数据收敛：升级时同频道同作品的旧队列残留只保留最早一条未发送项（配置标记确保只跑一次），已 sent/failed 历史不动

### 资源库作品聚合修正
- 作品键从「TMDB ID 优先」改为「归一化作品名/目录优先」，已识别与未识别的同剧单集不再裂成两张卡
- `episode_label` 修正：单集显示「已识别 E25」，多集连续才显示 `E01-E36`，不再出现 `E25-E25`
- 作品卡片补回「手动修正」按钮（LitePan 风格手动匹配窗口）

### TG 模板整剧信息
- 文件大小改为同作品所有单集 `size` 之和；季 label 取整剧/多季范围，不再取代表单集
- 新增模板变量 `{{episode_count}}`，默认模板增加「📼 集数：共 N 集」，消息不再出现单集文件名
- 模板迁移从精确字符串匹配改为特征识别：v0.5.x 老模板、v0.6.4 整剧模板（含 🎬 但缺集数行）都会自动升级到 v0.6.5；用户自定义模板不动。解决了「已升级但模板没变」

### 推送节流
- 新增运行时配置 `telegram_send_delay`（每条 TG 消息之间的间隔秒数，默认 2，范围 0-60），`process_queue()` 逐条发送时 sleep，规避风控
- 分发规则 UI 拆分「检查队列间隔」与「每条间隔」两个可调项；修复失败分支退避秒数覆盖节流变量的 bug

### 手机浏览器适配
- 新增三档响应式断点（≤900 / ≤680 / ≤400px）：侧栏在窄屏从左侧竖排改为顶部横向可滚动导航，主区占满宽度；顶栏隐藏时钟、 Compress 内边距
- 多列 grid（统计卡/凭证栏/键值栏/变量栏/光标盒）在手机降为两列或单列；海报墙保持两列竖版卡片，按钮缩小
- 固定宽度内联输入/下拉在窄屏强制换行占满；调度设置、搜索工具栏、匹配控件 flex 换行；弹窗宽度 92% 适配小屏；表格可横向滚动不撑破布局
- 修正侧栏版本号长期显示 v0.6.1 的遗留 bug

### 测试
- 新增 `tests/test_v065_push_logic.py`（13 项）：识别后才入队、同剧单条、作品归一不裂卡、单集集数 label、整剧大小求和、模板分代迁移、旧队列收敛、回溯只入已识别、节流配置、手动分享按目录、旧剧集入队补目录、worker 运行期去重
- 更新 `tests/test_flow.py`、`tests/test_v061_fixes.py`（回溯契约）、`tests/test_v063_series_share.py`（缺链按父目录分享）
- 全套 78 项通过，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.5
```

---

## v0.6.4 (2026-11-18)

修复分发规则弹窗 bug；资源库按作品聚合并重做海报墙界面；推送模板改为整剧风格；新增推送调度间隔/Cron 设置与取消分享、清空扫描结果。

### 问题（用户反馈）
- 添加分发规则弹窗点「取消」「保存」关不掉，只能点右上角 ×；刷新后又弹，保存后还提示"请填写规则名称"
- 资源库仍按单集散落呈现，没有按剧集聚合；界面杂乱、不美观，参考 STRM 刮削海报墙布局
- 手动推送成功了，但模板推送的是单集文件名（资源：The.Silent.Storm.S01E04...），要求改成整剧风格
- 追加：分发规则页要能设置 Telegram 推送的 Cron 时间间隔；资源库要能取消分享、清空当前扫描结果

### 分发规则弹窗 bug
- 根因：`el-dialog` 的 `v-model` 绑了字符串状态，Element Plus 关闭时写回 boolean false，导致内容区 `v-if` 全部失效、取消/保存按钮无法关闭弹窗
- 修复：`v-model` 改用 boolean `manageDialog`，表单类型用独立 `manageKind` 判断；保存成功直接关弹窗刷新，无多余提示

### 资源库按作品聚合 + 海报墙
- 新增 `GET /api/library/series`：按「TMDB ID → 剧集目录 fileId → 父目录名」三级 key 把同剧 N 个单集聚合成一张作品卡，带海报、年份、季/集范围、识别与分享汇总
- 资源库默认「作品视图」：紧凑竖版海报墙（2:3 海报 + 绿色已分享对勾 + 集数角标 + 标题/类型/年份/集范围），可切换单集卡片/列表视图
- 新增 `POST /api/library/clear`：一键清空资源、推送队列、审核项与扫描断点，保留 Bot/频道/规则/模板/凭证与已建分享，避免旧识别失败/重试残留干扰重扫
- 取消分享按钮：`DELETE /api/resources/{id}/share` 现在会同步清空共用同一分享的所有剧集单集的 share_url/share_id，不再残留失效链接

### 推送模板整剧风格
- 默认模板改为参考「保镖恋人」风格：🎬 标题(年份) / 📺 季 / 🔗 TMDB / ⭐ 评分 / 📐 画质 / 🎞 版本 / 💾 大小 / 📖 简介 / 🏷 标签 / 分享链接，**不再输出单集文件名**
- 新增模板变量 `{{version}}`（从文件名提取 2160p · WEB-DL · H.265 · 10bit · DoVi · Atmos 规格串）与 `{{season_label}}`（第N季）
- 存量默认模板（v0.5.x / v0.6.0 原版、用户未改过）启动时自动升级；用户自定义模板不动

### 推送调度设置
- 分发规则「链路自检」新增推送间隔（秒）与 Cron 表达式设置，Cron 为 5 段（分 时 日 月 周，北京时间），非空时优先于间隔
- 新增 `GET/POST /api/queue/schedule`，保存后立即热更新定时任务，无需重启容器；非法 Cron 给中文错误提示

### 测试
- 新增 `tests/test_v064_library_ui.py`（7 项）；全套 65 项通过，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.4
```

---

## v0.6.3 (2026-11-17)

修复剧集分享粒度（此前只推单集链接），让「立即推送」可反复点击，并去掉两处多余弹窗提示。

### 问题（用户反馈）
- 剧集推送出去的分享链接全是单集，没有整剧/季目录链接
- 剧集存放分两种：未整理时每集的父目录就是整剧目录；整理后（`剧名/Season N/单集`）要上上层才是剧集目录。用户常态是已整理，但要求兼容未整理
- 「立即推送」点第一次有效，之后再点显示「已入队 0 条」，用户以为按钮坏了
- 推送失败弹模态框、规则保存后再弹提示，都是多余打扰

### 剧集目录级分享
- 扫描新增目录 fileId 链 `dir_chain_json`（`[父, 祖父, ...]`），并持久化到 `scan_cursors.dir_chains_json`，断点续扫后仍能定位层级
- 新增 `utils.series_dir_info()` 判定分享目标：未整理取直接父目录；已整理（`Season N` / `第N季`）取上上层剧名目录；无目录链（升级前老资源）退化为按单集分享
- 识别为剧集后自动打上 `share_scope/share_dir_id/share_dir_name`；电影仍按单集
- `ensure_share()` 对剧集用**剧集目录 fileId** 建分享，标题为「剧名 第N季」；同目录只建一个分享，兄弟单集复用同一 `share_url`，不再每集一条链接

### 推送与界面
- 「立即推送」对已存在队列项 ANY 状态（含 `sent`/`retry`）强制重置为 `pending` 并立即重推，不再出现「已入队 0 条」
- `publish_resource()` 返回 `skipped`：规则的目标频道/Bot 停用、目录或关键词不匹配时给出明确原因
- 推送失败由模态弹窗改为轻提示；规则保存成功后不再弹「规则已保存」，直接关弹窗并刷新列表

### 升级注意
- 老资源需先点「立即扫描」，再「按目录重识别」，才会补上目录分享标记；已有单集分享链接的资源保持幂等，不会自动重建

### 测试
- 新增 `tests/test_v063_series_share.py`（8 项）；全套 58 项通过，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.3
```

---

## v0.6.2 (2026-11-17)

修复三项实测问题：发布组目录下剧集散落、分发规则管理界面杂乱、推送失败原因不可见。

### 问题（用户截图与反馈）
- 光鸭目录 `推广专用 > [高清剧集网发布 www.THDT...]` 下的 `Tian.Xian.Pei.S01E28.2007...` 等整批剧集在资源库「散落」：v0.6.1 把发布组名当作品名搜 TMDB，必然无结果；英文/拼音文件名又被当作「备用」一律转人工，永远识别不出来
- 分发规则页是「填一个表单、下面存一条」的三列布局，管理 Bot / 频道 / 规则时混乱
- 资源点「立即推送」看不到结果；审核中心与推送队列看似无内容，实际是建分享/Telegram 失败的队列项变 retry 后用户不知道卡在哪

### 识别：发布组目录不干扰作品名
- `utils.parse_media_name` 新增站点/发布组目录识别：`www.`、`.com/.net`、「发布 / 剧集网 / 影视网 / 字幕组 / 高清 / 推广 / 专用 / 分享」等目录段直接跳过，不当作品名
- 新增 `dir_unreliable` 标记：目录线索不可信而回退到文件名时，文件名（如 `Tian Xian Pei`）就是唯一可靠作品名，TMDB 命中允许自动落库；真实「中文目录剧名 + 英文单集名」组合仍按 v0.6.1 转人工，防误配保护不回退

### 界面：分发规则三卡片
- 分发规则页重构为「Bot 管理 / 频道管理 / 规则管理」三个独立卡片，各自表格显示已有项与启停状态，新增统一走弹窗，不再表单与列表混排
- 链路自检新增「最近失败原因」直接展示，retry 状态计入阻塞项，避免显示「链路完整」却收不到消息

### 推送链路可观测
- `POST /api/resources/{rid}/publish` 返回 `detail`（本次队列项的状态与错误），前端用弹窗明确显示「建分享失败 / Telegram 失败」原因，不再只显示「已入队 N 条」
- `GET /api/diagnostics` 新增 `last_error` 与 retry 阻塞提示

### 测试
- 新增 `tests/test_v062_fixes.py`（4 项）；全套通过，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.2
```

---

## v0.6.1 (2026-11-17)

修复 4 个实测 bug，并按追加需求补齐「目录剧名识别 / 中文剧名 / 多语翻译搜索 / Bot 与频道独立启停」。

### 问题（用户截图与反馈）
- `谷雨 (2026)(1) > Season 1 > The.Silent.Storm.S01E04.2026.2160p...` 被识别成「寂静之噪」TMDB #314531：旧版只拿英文单集文件名去搜 TMDB，父目录里的中文剧名完全没用上
- 识别后没有推送到 TG Bot/频道：规则保存失败 → 无队列项；且保存规则不会回溯已入库资源、`auto_publish` 默认关闭会停在「人工审核」
- 「分发规则」保存弹出 `[object Object]`：前端把 FastAPI 422 的 `detail`（数组）直接 `Error()` 字符串化；真实原因是未选目标频道
- Bot 的「验证」只调 `getMe`，不发送任何 Telegram 消息；频道行在未添加频道时根本不存在
- 追加：频道、Bot 均独立运行，未配置则不启用，两者要有启用/关闭按钮
- 追加：手动识别支持输入中文标题，自动译成英/日/韩等外语标题搜索并返回带海报的电影/剧集；识别剧名优先中文

### 识别：目录名优先 + 中文剧名
- 扫描时把目录显示名链写入 `Resource.path_hint`（如 `谷雨 (2026)(1)/Season 1`），并存入 `ScanCursor.dir_paths_json` 支持断点续扫；兼容网页端/官方接口的多种目录名字段
- `parse_media_name` 新增 `_dir_clues()`：跳过 `Season 1` / `第1季` 等季目录与「电影/剧集/影视」等通用目录，取最后一个作品目录；清洗网盘重名后缀 `(1)`、年份与 TMDB 标记
- 新增输出 `primary_title` / `dir_title` / `file_title` / `alt_title` / `title_source` / `has_chinese`；季目录同样是 tv 硬线索
- TMDB 所有请求统一带 `language=zh-CN`；`_normalize` 与 `_localize_best` 优先中文展示名。中文剧名主搜命中但 TMDB 返回英文标题时做分数补偿，避免误判成「匹配存疑」
- **英文文件名只作备用且绝不自动落库**：中文剧名搜不到时，英文候选一律标 `ambiguous` 转人工，不再把剧集单集认成别的作品
- 新增 `POST /api/resources/identify-all?force=true`：批量按目录重识别，用于修正升级前已经误配的资源

### 中文标题多语翻译搜索
- `ai_assist.translate_title()`：用已配置的 OpenAI 兼容接口把中文剧名译成英/日/韩/原名；未启用 AI 或调用失败静默降级，仍按中文原名搜索
- `tmdb.search_multilingual()`：中文 + 外语标题依次搜索，按 `(类型, TMDB ID)` 去重，候选带 `poster_url`，并返回 `translated` 与 `tried`
- 新增 `POST /api/tmdb/translate-search`；手动匹配窗口默认填入中文目录剧名，展示翻译结果与尝试过的查询词，可直接凭海报选择
- 自动识别在中文剧名未命中时，先尝试 AI 译出的外语标题，最后才考虑英文文件名

### 分发链路：从「识别」走到「推送」
- `POST /api/rules` 保存规则时**回溯已入库资源**补建队列项并返回 `queued`；`auto_publish` 默认改为 `true`，关闭时明确提示需到审核中心逐条通过
- `RuleInput.channel_id` 允许缺省，后端给中文 400；前端 `api()` 新增 `errText()` 规范化 dict/数组 `detail`，不再出现 `[object Object]`；保存前校验 Bot/频道/目标频道并给引导
- 新增 `POST /api/queue/run`（立即处理队列）、`POST /api/resources/{id}/publish`（单资源入队并立即推送）、`GET /api/diagnostics`（链路自检：Bot/频道/规则/待审/失败/已推送数量与阻塞原因）
- 「分发规则」页新增链路自检面板与「立即推送队列」按钮；资源库新增「按目录重识别」「立即推送」按钮并显示目录线索

### Telegram 测试推送与独立启停
- 新增 `POST /api/bots/{id}/test-message`：Bot 行「测试推送」真实发一条 `sendMessage`；chat_id 留空自动取该 Bot 下第一个频道，未配置频道时提示手填。原「验证」改名「验证 Token」并说明不发消息
- 新增 `PUT /api/bots/{id}` / `PUT /api/channels/{id}`：Bot 与频道各自独立启停，未配置/停用即不启用该链路
- `process_queue` 遇到停用的 Bot/频道跳过队列项、不计失败、不消耗重试次数、不影响其它链路；重新启用后下一轮自动继续
- Telegram API 地址改为运行时配置（管理页「分发规则 → 链路自检」可填反代），`main` 与 `publisher` 共用；连接超时/失败给出「国内网络请配置反向代理」等可操作中文提示

### 测试
- 新增 `tests/test_v061_fixes.py`（8 项）；全套 **46 项通过**，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.1
```

---

## v0.6.0 (2026-11-17)

媒体识别重构：电影/剧集分类判定、TMDB 标签打标、AI 辅助识别、手动匹配窗口，并补齐 Bot/频道的测试与删除，顺带修掉「验证连接」的 `code=120`。

### 问题
- 用户截图：`The.Silent.Storm.S01E04.2026.2160p...` 被识别成 1930 年代电影 `Cavalcade d'amour`（TMDB #279155）。旧逻辑把 `S01E04` 留在搜索词里，`/search/tv` 无结果后回退到 `/search/multi`，把电影候选当第一名直接落库
- 推送消息没有 TMDB 分类标签；模板变量只有 8 个，条件块不支持嵌套
- 识别失败只能「输一个 TMDB ID」且强制按 movie 处理，没有按类型搜索、看海报选择、标记无匹配的能力
- 「分发规则」页添加完 Bot/频道后无法验证是否可用，也没有删除入口
- 顶栏「验证连接」误调官方 OpenAPI `/openapi/v1/user/get_user_info`，短信登录凭证没有开放平台应用 ID → `code=120 msg=缺少clientId`（v0.5.3 修扫描时漏掉的同类错配）

### 识别策略（借鉴 TgtoDrive，不依赖其运行时）
来源：[walkingddd/TgtoDrive README](https://github.com/walkingddd/TgtoDrive) 的「根据 TMDB 识别作品与季集」「需要 AI 回退识别时再配置 AI 辅助识别及对应整理开关」，其 OpenAPI 含 `/api/ai-media-parser/config`、`test-connection`、`/api/organize-history/recognize-test`、`/api/media/details/tmdb/tv/{id}/season/{n}`；本地 `tgto plugin.py` 的规则 ID `tmdb_movie_<id>` / `tmdb_tv_<id>_<season>` 与「优先 ProviderIds.Tmdb 精确匹配，兜底按 名称+年份」。
- `utils.parse_media_name` 重写：输出 `type_hint`（tv/movie/unknown）、`type_source`、`clean_title`、`tmdb_id`、季集号；扩展技术噪声清理（DDP5.1 / 10bit / Season 2 / 第N集 等），兼容传入完整路径与目录线索
- `tmdb.identify` 决策链：**ID 精确匹配 → 类型硬约束（剧集绝不回退电影）→ 类型未知时 tv/movie 双路搜索 + 片名相似度/年份/热度评分 → 分数接近标 ambiguous 不自动落库 → AI 兜底**
- 支持 `(tmdb-206484)`、`{tmdb=206484}` 等 ID 标记；`detail()` 补全 `genres` / `origin_country` / `vote_average` / `original_title`
- 资源新增 `identify_status`（identified / ambiguous / failed / none / unidentified）、`identify_source`、`identify_note`、`season`、`episode`、`genres`、`origin_country`、`vote_average`、`original_title`，SQLite 轻量迁移自动补列

### 消息模板打标
- 新增模板变量 `type`、`type_label`、`origin_country`、`origin_country_code`、`genres`、`tags`、`vote_average`、`original_title`、`season`、`episode`、`episode_tag`、`media_type`
- `tags` 按「片名 · 类型 · 地区 · 分类」生成，示例 `#保镖恋人 #电影 #西班牙 #爱情 #惊悚`；默认模板含 `type={{type}} · origin_country={{origin_country}} · genres={{genres}}` 一行
- 默认模板升级：老用户若没改过 v0.5.x 默认模板，`migrate()` 自动换成新版；也可在「消息模板」页点「载入 v0.6.0 默认模板」
- `render_template` 改为递归解析，条件块 `{{#if}}...{{/if}}` 支持嵌套

### AI 辅助识别（可选）
- `ai_assist.py`：任意 OpenAI 兼容 `/chat/completions`，用户自定义 Base URL / API Key / 模型 / 补充提示词 / 超时；密钥加密落库、DB 优先 `.env` 兜底
- 只用于文件名解析、主搜索失败时提供备用片名、候选接近时消歧；季集硬证据不会被 AI 推翻，任何异常静默降级
- 端点 `GET /api/ai/status`、`POST /api/ai/config`、`POST /api/ai/test`、`POST /api/ai/parse`（识别测试）；管理页「TMDB 设置 → AI 辅助识别」

### 手动匹配（参考 LitePan）
来源：[Ponphil/LitePan](https://github.com/Ponphil/LitePan) 与 [LitePan-old](https://github.com/Ponphil/LitePan-old) 的「重新匹配元数据」窗口、按「已刮削/匹配存疑/缺失」与「电影/剧集」双维筛选、目录 `(tmdb-206484)` 标记。
- 资源库「手动」改为弹窗：类型下拉（剧集/电影）+ 片名或 TMDB ID + 搜索 + 海报候选（标题/年份/类型/TMDB ID/分类）+「应用匹配」/「无匹配」
- 后端 `GET /api/tmdb/search?q=&media_type=`（纯数字或 `tmdb-123` 按 ID 直取）、`POST /api/resources/{id}/identify`、`POST /api/resources/{id}/match-none`、`GET /api/tmdb/candidates/{id}` 返回结构化决策（含 hint / reason / ai）
- 自动识别不再瞎猜：ambiguous/failed 时前端引导跳转手动匹配；资源库可按媒体类型与识别状态筛选

### Bot / 频道 / 规则管理
- `POST /api/bots/{id}/test`：Telegram `getMe` 验证 Bot Token；`POST /api/channels/{id}/test`：真实发一条测试消息，失败给可操作提示（频道 ID / Bot 未入频道 / Token 失效 / 429 限流）
- `DELETE /api/bots/{id}`、`DELETE /api/channels/{id}`、`DELETE /api/rules/{id}`；删除 Bot/频道级联清理关联频道、分发规则与队列项，返回值明确列出清理数量，前端确认框提前展示，资源本身保留

### 修复：验证连接 code=120
- `/api/auth/openapi/verify` 按 `AuthToken.flow` 分流：短信登录用网页端 `POST /userres/v1/file/get_file_list`（pageSize=1）做轻量探测；官方 Device/PKCE 才调 `get_user_info`
- `GuangYaOpenAPI._call` 增加前置防护：网页端凭证且无开放平台 `client_id` 时直接抛带中文说明的 `code=120`，杜绝其余残留调用
- 返回 `channel` 字段，前端「验证连接」提示区分网页端与官方通道

### 测试
- 新增 `tests/test_identify_v060.py`、`tests/test_verify_channel.py`、`tests/test_manage_v060.py`；全套 **38 项通过**，前端 `vite build` 通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.6.0
```

---

## v0.5.4 (2026-11-17)

修复资源库识别报 `HTTP 401 Invalid API key`，并把 TMDB 密钥改成管理页可配置。登录、扫描、建分享、推送链路不受影响。

### 问题
- 用户填了无效密钥、或把 v4 Read Access Token 当成 v3 API Key 填（旧版按字段名死板判断），TMDB 返回 `status_code:7 Invalid API key`，前端弹出原始英文 401，且资源库看起来"无法识别"
- 旧版密钥只能写 `.env` 并重启容器才能改；部分识别端点没把 `db` 传给 TMDB 模块，导致管理页配置读不到
- 明确一点：TMDB 只负责海报/简介，**publisher 只读本地已存字段、不发起 TMDB 请求**，所以 401 从未阻断资源入库、建分享和推送

### 修复
- `tmdb.py`：按值特征自动识别凭证类型（v4 `eyJ...` → Bearer；v3 32位hex → api_key），填错框也能纠正；修正两个字段填相同值时的来源误判；新增 `auth_status()` / `test_connection()` / `TmdbAuthError`
- 401/403 与未配置统一转成**可操作的中文提示**（含 v3/v4 格式说明与「测试连接」引导），不再抛原始 `TMDB 请求失败 HTTP 401`
- `runtime_config` 增加 `tmdb_api_key` / `tmdb_bearer_token` / `tmdb_language`，密钥加密落库、DB 优先 `.env` 兜底
- 新增管理端点 `GET /api/tmdb/status`、`POST /api/tmdb/config`、`POST /api/tmdb/test`；所有识别/搜索端点（candidates、identify、auto-identify、search）都传 `db`，凭证问题返回 400 而非 502
- 前端新增「TMDB 设置」页：状态展示、密钥输入、保存、测试连接、TMDB 申请链接；概览健康检查反映真实配置状态；资源库识别失败时弹窗引导跳转设置页，并说明"不影响推送"
- 文档：`.env.example` 与 README 补管理页配置说明和 401 FAQ

### 测试
- 新增 `tests/test_tmdb_config.py`：v3/v4 自动纠正、同值不误判、未配置/401 的中文提示、配置端点与 400 引导；全套 23 项通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.5.4
```

## v0.5.3 (2026-11-17)

修复扫描报 `code=120 缺少clientId`：短信登录用户改用光鸭网页端文件接口，真正实现零配置扫描。

### 问题
- 扫描走官方 OpenAPI `/openapi/v1/file/get_file_list`，官方要求 `x-client-id` 为**开放平台分配的应用 ID**（与 project_id/sign_secret 配套，错误码 120 = 应用 ID/参数错误）；普通用户短信登录拿的是网页端凭证，不含该应用 ID，导致扫描失败
- 官方 curl 示例：`--header 'x-client-id: {client_id}' --header 'Authorization: Bearer {access_token}'`，其中 client_id 由开放平台分配，不是网页公开标识

### 修复
- 逆向光鸭网页前端确认网页端文件列表接口：`POST https://api.guangyapan.com/userres/v1/file/get_file_list`，body `{page,pageSize,parentId,...}`（根目录 `parentId="*"`），认证为 `Bearer + did + dt=4`，与短信登录/分享完全同一套，无需 client_id
- 新增 `GuangYaWebFiles` 客户端：复用短信登录的 token + did + dt 调网页端接口；登录态失效（401/116/117/登录失效文案）直接提示重新登录
- `scanner.run_scan()` 按登录通道分流：`flow in (sms,tgto)` 走网页端接口，官方 Device/PKCE 授权仍走官方 OpenAPI；两种接口返回字段一致，扫描解析逻辑零改动
- 网页端接口返回字段已核实：`fileId/fileName/fileSize/ext/ctime/utime/resType(=2 为目录)/parentId/thumbnail`，与原 scanner 完全兼容

### 测试
- 新增 `tests/test_web_files.py`：验证网页端请求带 Bearer+did+dt、**不含 x-client-id**、根目录映射 `*`、非短信登录被拒；全套 18 项通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.5.3
```

## v0.5.2 (2026-11-17)

修复"短信登录后页面一刷新就显示未授权/凭证掉了"的问题，并把凭证有效期与自动刷新状态做成可见信息。功能链路不变，凭证本身一直安全存在库中。

### 修复
- 根因：SQLite 的 `DateTime(timezone=True)` 读回会丢 tzinfo（naive UTC），而 `/api/auth/status` 用 aware 的 `utcnow()` 与之比较，抛 `TypeError: can't compare offset-naive and offset-aware datetimes` 导致 500；前端把三个状态请求放在同一 `try`，一处失败就连 `sms/status` 一起跳过，页面显示"未授权、用户 ID —、过期时间 —"，看起来像凭证掉了
- 新增 `utils.as_utc()` 统一归一化所有从库读出的时间，修复 `guangya_auth.status`、`poll_device`、`refresh`、`_job_token_refresh` 等全部 naive/aware 比较点，定时刷新任务不再有崩溃隐患
- 前端 `loadAuth()` 拆成三个独立请求，任一端点失败不再拖垮其余状态
- 页面刷新后按 `/sms/status` 的真实登录态自动恢复向导到"已连接"，不再回到第 1 步的假象

### 新增（凭证可视化）
- `/api/sms/status` 增加 `expires_in_seconds`（剩余秒数）、`auto_refresh`（是否可自动续期）、`needs_refresh`（是否临近到期）字段；`expires_at` 改为带 `Z` 的 UTC 时间，前端显示无歧义
- 管理页"光鸭授权"新增凭证状态栏：**到期倒计时**（每秒刷新）、**自动刷新开关状态**、**北京时间过期时间**，以及"置顶已连接"状态标签；临近到期会提示正在自动刷新

### 配置
- `docker-compose.yml` / `docker-compose.build.yml` 及文档示例的 `env_file` 由 `[.env]` 改为块列表 `- ./.env`，消除不同 compose 版本的解析歧义

### 测试
- 新增 `tests/test_status_consistency.py`：锁定"短信登录后所有状态端点均 200 且数据一致"、倒计时字段、naive 时间归一化；全套 16 项通过

### 镜像
```bash
docker pull abson2/ya-tg:v0.5.2
```

## v0.5.1 (2026-11-17)

**纯文档修正版本**，功能与镜像行为同 v0.5.0。修正上一版文档中仍残留、会误导普通用户填写光鸭凭证的内容，与自研短信登录的实际使用方式对齐。

### 修正
- `.env.example` 精简：普通用户只需修改 `ADMIN_PASSWORD`、`APP_SECRET` 两项；所有 `GUANGYA_*` 高级凭证移到文件末尾并全部注释，明确"光鸭凭证由管理页手机号+短信验证码一键登录自动获取、加密保存、到期自动刷新，无需申请应用或抓包"
- `README.md` 同步：`.env` 示例删除光鸭凭证空项；配置表改为"光鸭凭证不用在 .env 填"；分享失败 FAQ 从"重新抓包更新 .env"改为"管理页重新短信登录"
- 版本号统一更新到 0.5.1

### 镜像
```bash
docker pull abson2/ya-tg:v0.5.1
```

## v0.5.0 (2026-11-17)

把短信登录**改为 Ya-TG 自研实现**，彻底移除对外部项目 TgtoDrive 的运行时依赖；同时按用户习惯统一数据库目录为 `db`。两个项目从此完全独立、互不干扰。

### 变更
- 短信登录不再经 TgtoDrive 网关：内置光鸭网页端账号服务接口（captcha/init → verification → verify → signin），借鉴开源客户端契约自行实现，零外部依赖
- 移除 `tgto_bridge.py`、`TGTO_BASE_URL` / `TGTO_API_TOKEN` 配置、`extra_hosts` 与全部 `/api/tgto/*` 端点
- 新增 `/api/sms/status`、`/api/sms/send`、`/api/sms/verify`、`/api/sms/refresh`
- 短信登录的 Token、Refresh Token、设备 ID（did）加密落库；到期/401 经 `/v1/auth/token` 自动刷新
- 建分享自动复用短信登录的 Token + did + dt，无需单独抓包会话凭证
- 数据库目录由 `./data` 统一为 `./db`：`DATABASE_URL=sqlite:////app/db/ya-tg.db`、卷 `./db:/app/db`，README/.env/.gitignore 同步

### 新增
- `AuthToken.device_id` 字段与轻量迁移
- `guangya_sms.py` 自研短信登录模块与 mock 单测

### 升级注意
- 从 v0.4.x 升级：若此前数据在 `./data/ya-tg.db`，请先复制到 `./db/ya-tg.db` 再启动；全新安装无此问题
- 已短信登录用户需重新登录一次（登录方式变更，flow 从 tgto 改为 sms）

### 镜像
```bash
docker pull abson2/ya-tg:v0.5.0
```

## v0.4.0 (2026-11-17)

新增**光鸭一键连接**：普通用户不用再申请/填写开放平台应用凭证或抓包会话凭证，在管理页用手机号+短信验证码即可自动完成全部光鸭配置。

### 新增
- 「一键连接光鸭」向导：管理页填手机号 → 收短信验证码 → 登录，自动获取并加密保存光鸭凭证
- 接入 TgtoDrive 作为光鸭认证网关（`TGTO_BASE_URL` / `TGTO_API_TOKEN`），复用其成熟的短信登录与 Token 刷新能力
- 运行时凭证配置层（`app_config` 表）：页面注入的凭证加密落库，优先级高于 `.env`，业务模块自动读取
- 光鸭凭证到期由定时任务经网关自动刷新，失败记入审计；`flow=tgto` 与官方 Device/PKCE 通道自动分流
- 新增 API：`/api/tgto/status`、`/api/tgto/connect`、`/api/tgto/sms/send`、`/api/tgto/sms/verify`、`/api/tgto/refresh`
- 原 Device Code / PKCE 直连方式保留为「高级方式」，供已有开放平台应用的进阶用户使用

### 变更
- `auth/status`、`share/status` 增加凭证来源标识（管理页一键登录 / `.env` 手工配置）
- 网页分享会话、扫描接口的 client_id 均改为从运行时配置读取，页面改配置即时生效
- 新增依赖无：复用现有 httpx / cryptography

### 说明
- 一键连接需在 NAS 上已部署 TgtoDrive（默认 `http://127.0.0.1:12366`）并在其「开放接口」页生成项目令牌，填入管理页一次即可
- 凭证全程加密落库、不写日志、不写仓库；管理页仅展示配置来源与掩码

### 镜像
```bash
docker pull abson2/ya-tg:v0.4.0
```

## v0.3.0 (2026-11-16)

品牌由 GuangYa TG Publisher 统一为 **Ya-TG**，管理界面重做，发布链路补齐。

### 新增
- 全新管理界面：深色侧栏、渐变概览卡、系统健康面板、队列分布、操作时间线
- 资源库支持海报网格与表格双视图，可按状态筛选与关键词搜索
- 光鸭授权页：Device Code 与 Web OAuth PKCE 双方案步骤引导，授权码一键复制
- 消息模板：变量一键插入、条件块、默认模板标记
- GitHub Actions 自动构建镜像并创建 GitHub Release，DockerHub 仓库自动设为 Public
- `docker-compose.yml` 直接拉取 DockerHub 镜像部署，普通用户无需源码或构建（另提供 `docker-compose.build.yml` 供源码构建）
- 一键发布脚本 `scripts/release.sh` 与更新脚本 `scripts/update.sh`

### 变更
- 容器名与镜像名改为 `ya-tg`，数据库改为 `ya-tg.db`
- FastAPI 标题与 `/api/health` 版本信息更新为 Ya-TG 0.3.0
- 保留 `guangya_*` 模块名与 `GUANGYA_*` 环境变量（光鸭官方命名）

### 修复
- 扫描后队列 worker 未自动建分享导致推送必然失败的问题
- 退避 jitter 突破上限、新库首次启动 ScanTask 未重载导致的崩溃

### 镜像
```bash
docker pull abson2/ya-tg:v0.3.0
```

---

## v0.2.0 (2026-11-16)

代码底座升级为可联调版本，打通完整业务链路。

### 新增
- 光鸭 Device Code 授权（后端 sign_secret 签名申请设备码）与 Web OAuth 2.0 + PKCE
- refresh_token 自动刷新、定时刷新、Token 无效（117）自动刷新重试一次
- Access/Refresh Token 与 Bot Token 使用 Fernet 加密落库，管理端仅显示掩码
- 队列 worker 推送前自动创建光鸭分享并保存 share_url，幂等防重复
- TMDB 文件名解析（年份/分辨率/SxxEexx）、电影电视剧决策、自动与手动识别
- Telegram 有海报走 sendPhoto、无海报回退 sendMessage，支持自定义消息模板
- 指数退避 + next_retry_at、429 Retry-After、人工审核队列、全量操作审计
- 扫描断点游标（已访问目录/待扫栈/页码）、失败续扫、utime/size 更新检测

### 镜像
该版本未发布到 DockerHub，请从源码构建。

---

## v0.1.0 (2026-11-16)

初始工程基线（GuangYa TG Publisher）。

### 包含
- FastAPI 后端 + Vue 3 中文管理界面 + SQLite + Docker Compose
- 北京时间 Cron 调度、光鸭文件列表递归扫描、fileId 去重
- 分享创建/修改/取消，1天/7天/30天/永久期限
- 多 Bot、多频道、分发规则、人工审核队列、TMDB 搜索封装、Telegram 文本推送

### 状态
可运行开发基线，非生产验收版本。
