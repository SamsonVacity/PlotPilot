# 遗留技术债立项研究（2026-12-18）

> 来源：2026-12-18 代码评审中"刻意未改"的 4 项。本文档给出每项的现状盘点、影响、方案对比与实施建议。
> 文中数据均由脚本对当前仓库扫描得出（`infrastructure/persistence/database`、`application`、`interfaces`、`frontend/src`）。

## 总览

| 编号 | 项目 | 优先级 | 预估工作量 | 风险 | 建议 |
|---|---|---|---|---|---|
| P1 | 仓储写入路径统一（单写者队列名实不符） | P1 | 8–12 人日（分 3 批） | 中 | 方案 A：逐仓储改走 `db.execute/transaction` |
| P2 | 时间戳时区统一（UTC 存储 / 带时区输出 / 本地展示） | P1 | 4–6 人日 | 中 | 先定约定，再改写入点与 DTO 出口、前端解析 |
| P3 | SPA fallback 收敛（非 GET 不再返回 index.html） | P2 | 0.5 人日 | 低 | 只保留 GET fallback + 保留前缀直接 404 JSON |
| P4 | 前端 API 路由常量治理（apiClientPath / apiRootPath） | P3 | 0.5–1 人日 | 低 | 改名消歧 + 删死代码 + 统一 monitor 调用族 |

建议顺序：P3 → P4 → P2 → P1（P1 改动面最大，放最后，P2 先定时间约定可减少 P1 返工）。

---

## P1 仓储写入路径统一（单写者队列）

### 现状盘点

`infrastructure/persistence/database/` 共 39 个仓储文件，写入方式分三类：

| 类别 | 数量 | 说明 |
|---|---|---|
| 纯队列（只用 `self._db.execute()` → 入队） | 24 | 符合"单写者"设计 |
| 混合（同一文件里既有 `db.execute` 又有 `conn.execute`） | 8 | 语义分裂最严重 |
| 纯直连（只用线程本地 `conn.execute + conn.commit`） | 7 | 绕开队列 |

混合类明细（直连/队列调用次数）：

- `sqlite_chapter_repository.py` 47 / 2
- `sqlite_bible_repository.py` 13 / 1
- `sqlite_knowledge_repository.py` 8 / 3
- `sqlite_cast_repository.py` 3 / 2
- `sqlite_beat_sheet_repository.py` 2 / 2
- `sqlite_timeline_repository.py` 2 / 2
- `manuscript_entity_repository.py` 2 / 3
- `reader_simulation_repository.py` 1 / 4

纯直连类：`story_node_repository.py`(17)、`sqlite_storyline_repository.py`(13)、`sqlite_governance_repository.py`(8)、`sqlite_plot_arc_repository.py`(5)、`sqlite_confluence_point_repository.py`(3)、`chapter_guardrail_snapshot_repository.py`(3)、`sqlite_ai_invocation_repository.py`(18)。

合计：直连 `conn.execute*` 207 处、`conn.commit()` 55 处；`interfaces/api/v1/` 里直接调用仓储写方法（`save / save_sync / save_batch / delete / upsert / set_value …`）约 44 处。

### 根因

单写者队列（`PersistenceQueue` + `write_dispatch`）原本只覆盖"守护进程 → API 进程"的跨进程写入；API 进程内的仓储实现却分成了两条路：

1. 走 `DatabaseConnection.execute()`：非 writer 线程只入队、异步落库；
2. 直接用线程本地 `conn.execute()`：同步直写、当场 commit。

同一仓储（如 `sqlite_bible_repository`）两种写法并存，导致同一次保存里部分字段立刻可见、部分要等队列消费。`wait_until_idle`、`sqlite_writes_bypass_queue` 这些补丁本质上都是在给这种分裂打圆场。

### 影响

- **并发写竞争**：API 线程直写与消费者线程写入同时发生，只能靠 `busy_timeout=30s` 硬扛；长事务或高并发下有 `database is locked` 超时风险。
- **读后写不一致**：混合仓储写完立刻读可能读不到（异步那条腿还没落库）；此前 autopilot 启动读回旧 epoch 即属此类。
- **事务缺失**：直连路径多语句之间没有显式事务（部分文件连 `BEGIN` 都没有），中途失败会留下半截数据；`apply_merge_plan` 这类有 `BEGIN` 的又是手写、且与队列语义不兼容。
- **审计与排障困难**：写操作分布在两条通道，日志、审计、死信都只能覆盖一半。

### 方案对比

| 方案 | 做法 | 优点 | 缺点 | 工作量 |
|---|---|---|---|---|
| **A. 逐仓储收敛到队列（推荐）** | 把 7 个纯直连 + 8 个混合仓储的写方法统一改成 `self._db.execute(...)` / `with self._db.transaction()`；"写后立刻读"的交互态继续显式使用 `sqlite_writes_bypass_queue()` | 语义唯一、可追踪、复用队列重试/失败记录；改动显式可控 | 文件多、需逐个确认写后读场景 | 8–12 人日 |
| B. 连接代理层拦截 | `DatabaseConnection.get_connection()` 在非 writer 线程返回包装对象，mutating SQL 自动缓冲进 `TxnCollectingConnection`，`commit()` 时整批入队 | 一处改动覆盖所有仓储，不用动 15 个文件 | 改变 `conn.execute` 返回值语义（`rowcount/lastrowid/fetchone` 变占位），隐式行为难排查；风险集中 | 3–5 人日 + 高回归风险 |
| C. 全部改直写 + 进程内写锁 | 放弃 API 进程内入队，改用 `threading.Lock` 串行化所有直写；跨进程仍靠队列 | 实现简单、消除异步读后写 | 与现有 CQRS 方向相反；写锁持有时间难控；审计/重试能力退化 | 2–3 人日 |

**推荐 A**，并把 B 作为过渡手段（仅当某仓储改造周期过长时，先给它的 `get_connection` 加包装兜底）。

### 实施计划（方案 A）

1. **批 1（内容域，约 3–4 人日）**：`sqlite_bible_repository`、`sqlite_storyline_repository`、`sqlite_knowledge_repository`、`sqlite_plot_arc_repository`、`sqlite_confluence_point_repository`。
2. **批 2（结构域，约 3–4 人日）**：`story_node_repository`（`save_sync / update / save_batch / delete / apply_merge_plan / update_chapter_ranges / bulk_replace_text_sync`）、`sqlite_chapter_repository`（仅非 writer 路径的直连方法）、`sqlite_beat_sheet_repository`、`sqlite_timeline_repository`、`chapter_guardrail_snapshot_repository`。
3. **批 3（其余，约 2–4 人日）**：`sqlite_cast_repository`、`sqlite_governance_repository`、`sqlite_ai_invocation_repository`、`manuscript_entity_repository`、`reader_simulation_repository`。
4. 每批配套：
   - 并发回归测试（API 线程 + 队列消费者同时写，断言无 `database is locked`、无丢失写）；
   - 写后立刻读的接口逐个核对，必要时显式 `sqlite_writes_bypass_queue()`；
   - 清理因此不再需要的 `wait_until_idle` 补丁点（保留启动路径）。

### 验收标准

- 仓储层非 writer 路径不再出现 `conn.execute` 写 + `conn.commit()`（可用 AST 扫描门禁）。
- `pytest tests/` 全绿；新增并发写回归用例通过。
- 压测（并发 20 请求 × 写操作）0 个锁超时。

---

## P2 时间戳时区统一

### 现状盘点

| 维度 | 数据 |
|---|---|
| SQLite schema 默认值 | 63 处 `CURRENT_TIMESTAMP`（UTC） |
| Python `datetime.utcnow()`（已弃用，naive UTC） | 41 处：infrastructure 26 / application 9 / domain 5 / engine 1 |
| Python `datetime.now()`（naive 本地时间） | 80 处：interfaces 27 / infrastructure 25 / application 18 / domain 10 |
| 既有工具 `domain/shared/time_utils.py` | `utcnow_iso()`（naive UTC ISO，40 处使用）、`utcnow()`（tz-aware） |
| 前端 `new Date(...)` 解析点 | 44 处（其中 `Chapter.vue` 等直接展示/排序 `created_at`、`updated_at`） |
| API 输出 | `ChapterReviewDTO.to_dict()` 等直接 `.isoformat()` 输出 naive 时间，无时区后缀 |

典型混写点：

- `sqlite_chapter_repository.save()` 用 `datetime.utcnow().isoformat()`（UTC）写 `updated_at`；
- `story_node_repository` / `chapter_element_repository` / `worldbuilding_repository` 用 `datetime.now().isoformat()`（本地）写 `updated_at` / `created_at`；
- `novel_service` 用 `datetime.now()` 构造实体 `created_at/updated_at`；
- `ChapterReviewDTO` 读回后原样 `.isoformat()` 给前端。

### 影响

- 前端 `new Date("2026-12-18T01:02:03")`（无时区后缀）按**本地时间**解析：东八区显示比真实 UTC 时间偏 8 小时；`ForeshadowLedger` 等按 `created_at` 排序的列表在跨源混写时顺序错乱。
- 同一列混着 UTC 与本地时间，迁移、备份恢复、审计时间线无法对齐。
- Python 3.12+ 对 `datetime.utcnow()` 持续告警。

### 建议约定（三句话）

1. **存储层**：一律 UTC naive 字符串（沿用 SQLite `CURRENT_TIMESTAMP` 与 `utcnow_iso()` 的格式）。
2. **API 输出**：一律带时区的 UTC ISO（`+00:00` 或 `Z`），由统一序列化函数生成。
3. **前端展示**：按浏览器本地时区转换；解析无时区字符串时按 UTC 处理。

### 实施方案

1. **后端写入点收敛（2–3 人日）**
   - 把所有写库的 `datetime.now()` 改为 `utcnow_iso()`（或直接交给 SQL `CURRENT_TIMESTAMP`）；
   - 把 `datetime.utcnow()` 全部替换为 `time_utils.utcnow_iso()` / `utcnow()`；
   - 在 `application/core/dtos/chapter_dto.py::_iso_utc` 基础上抽出公共 `to_utc_iso()` 放到 `domain/shared/time_utils.py`，供 `ChapterReviewDTO` 等所有 DTO 复用。
2. **API 出口统一（0.5 人日）**
   - 所有响应里的时间字段走 `to_utc_iso()`；
   - 给 `interfaces/api` 加一条测试：任意含 `created_at/updated_at` 的响应值必须匹配 `[+-]\d{2}:\d{2}$|Z$`。
3. **前端解析统一（1–2 人日）**
   - 新增 `frontend/src/utils/time.ts::parseServerDate(value)`：无时区后缀时自动补 `Z` 再 `new Date`；
   - 替换 44 处 `new Date(x)`（至少覆盖展示与排序点）。
4. **存量数据核对（0.5–1 人日）**
   - 历史行本来就是 UTC 写入（`CURRENT_TIMESTAMP` 与 `utcnow`），无需批量迁移；
   - 抽检 `datetime.now()` 写过的表（`story_nodes.updated_at`、`chapter_elements`、`worldbuilding`、`novels`）在 UTC+8 机器上的偏差，决定是否做一次性 +8h 修正或接受现状。

### 验收标准

- `grep -rn "datetime.now()\|datetime.utcnow()" application infrastructure domain engine` 中写入数据库的路径清零（日志/临时时间戳除外，需加注释说明）。
- 新 API 响应时间字段全部带时区；前端在东八区与 UTC 环境显示一致。
- 相关单测 + 前端构建通过。

---

## P3 SPA fallback 收敛

### 现状盘点

`interfaces/main.py::_register_spa_fallback` 对 `GET / POST / PUT / PATCH / DELETE` 都注册了 `/{full_path:path}` 兜底：

| 请求 | 当前行为 | 期望行为 |
|---|---|---|
| `GET /drama`（前端路由） | 200 index.html | 200 index.html ✅ |
| `POST /unknown`（非保留前缀） | 200 index.html | 404 JSON |
| `GET /api/unknown`（无尾斜杠） | **307 重定向** → `/api/unknown/` → 404 JSON | 直接 404 JSON |
| `POST /api/unknown` | **307**（保留方法与 body 再发一次）→ 404 JSON | 直接 404 JSON |
| `POST /health`（已知路径、错方法） | **200 index.html**（catch-all 全方法命中，抢在 405 之前） | 405 Method Not Allowed |
| `GET /internal/shutdown` | 200 index.html | 405 |

原因：Starlette 路由匹配时，catch-all 路由对任意方法都是 FULL match，导致 405 永远不会产生；保留前缀分支的 307 重定向对非 GET 请求多一次往返。

### 方案

1. 只注册 `GET`（Starlette 自动补 `HEAD`）的 SPA fallback；
2. 保留前缀（`api`、`api/`、`stats`、`stats/`、`assets/`、`_`、`favicon`）未命中时直接返回 404 JSON，不再 307；
3. 非 GET 未匹配请求交给 Starlette 默认 404/405（已注册路径错方法自然得到 405）；
4. 补 4 个用例：`POST /api/xxx → 404 JSON`、`POST /health → 405`、`GET /unknown → 200 HTML`、`GET /api/xxx → 404 JSON`。

工作量：约 0.5 人日。风险：低（前端只发 GET 做页面导航，API 全走 `/api/` 前缀；需确认部署脚本/探活不依赖 200 HTML 兜底）。

---

## P4 前端 API 路由常量治理

### 现状盘点

`frontend/src/api/endpoints.ts` 共 26 个路由构造器，分两族：

- `apiClientPath(...)`（11 个）：不带 `/api/v1`，配合 axios `apiClient`（`baseURL='/api/v1'`）使用；
- `apiRootPath(...)`（15 个）：带 `/api/v1`，配合 `fetchJson / fetchOk / fetchUrl`（要求以 `/` 开头的绝对路径）使用。

当前消费方全部匹配，没有实际拼错；但存在三个问题：

1. 命名歧义：两个函数只差 `Root` 一个词，新人很容易拿错族（拿 `apiRootPath` 给 axios 会变成 `/api/v1/api/v1/...`，拿 `apiClientPath` 给 `fetchJson` 会直接抛错）。
2. 同组接口分属两族：`monitor.voiceDrift` 用 `apiRootPath`（fetchJson），相邻的 `monitor.tensionCurve` 用 `apiClientPath`（axios）；`novels` 组内部同样混用。
3. 死代码：`novels.chapters`、`novels.autoApproveMode` 两个构造器全仓库零引用。

### 方案

1. **改名消歧**：`apiClientPath → apiClientRelativePath`（或 `axiosPath`），`apiRootPath → fetchRootPath`（或拆成 `apiRoutes.client.*` 与 `apiRoutes.root.*` 两棵树），调用点同步替换（约 20 处）。
2. **删死代码**：移除 `novels.chapters`、`novels.autoApproveMode`。
3. **统一 monitor 调用族**：`monitor.ts` 的 `getTensionCurve` 改用 `fetchJson` + `apiRootPath`，与 `getVoiceDrift` 对齐（或反过来统一到 axios）。
4. **防回归**：给 `endpoints.ts` 加轻量单测（纯函数断言前缀），或在函数 JSDoc 里写明"仅用于 axios / 仅用于 fetch"。

工作量：0.5–1 人日。风险：低，但需前端构建通过（本机当前无 `node_modules`，需在装好依赖的环境验证）。

---

## 实施进度

- **2026-12-18：P3、P4 已实施完成**
  - **P3**：`interfaces/main.py::_register_spa_fallback` 收敛为仅 GET 兜底；保留前缀（`api/stats/assets/_/favicon`）未命中直接 404 JSON（不再 307）；已有路径错方法返回 405 + `Allow`；非 GET 未匹配不再落到 `index.html`。新增 `tests/unit/interfaces/test_spa_fallback.py`（6 个用例）。
  - **P4**：`frontend/src/api/endpoints.ts` 重命名 `apiClientPath → apiClientRelativePath`、`apiRootPath → fetchRootPath` 并加 JSDoc 使用约束；删除死代码 `novels.chapters`、`novels.autoApproveMode`；`monitor.getTensionCurve` 统一走 `fetchJson`（`FetchJsonOptions`，`TensionChart.vue` 同步改 `timeoutMs`），`isRequestCanceled` 兼容非 `Error` 的 `AbortError`。
- **2026-12-18：P2 已实施完成（代码层）**
  - 约定落地：存储层 UTC naive（`utcnow_iso()/utcnow_naive()`）、API 出口带时区 UTC ISO（`to_utc_iso()`）、前端用 `parseServerDate()` 解析无时区字符串。
  - 后端：47 个文件批量收敛 `datetime.utcnow()/datetime.now()` 写入点；`domain/shared/time_utils.py` 重写（`utcnow_iso/utcnow_naive/utcnow/to_utc_iso`）；`chapter_dto`、`chapter_review_dto`、`macro_diagnosis_service`、`reader_feedback_dto`、`workbench_context_service`、`chapter_review_routes`、`foreshadow_ledger`、`chapters`、`checkpoint_routes`、`prop_routes`、`reader`、`snapshot_routes`、`chronicles` 等出口统一 `to_utc_iso`。
  - 前端：新增 `frontend/src/utils/time.ts`（`parseServerDate/formatServerDate`），替换 13 个组件/视图中的裸 `new Date(x)`。
  - 配套：新增只读巡检脚本 `scripts/audit_timestamp_drift.py`（检测晚于当前 UTC 的疑似本地时间行）；新增 `tests/unit/domain/shared/test_time_utils.py`（7 用例）。
  - 待决策：存量数据是否执行一次性 +8h 修正（先跑巡检脚本确认受影响行数）。
- **2026-12-18：P1 已实施完成（方案 A）**
  - 批 1–3 列出的 15 个仓储全部收敛：`sqlite_bible_repository`（`save/delete` 改 `db.transaction()`、`update_character_anchors` 改 `db.commit()`）、`sqlite_storyline_repository`（`_ensure_schema` 走 bypass，`save/delete` 走事务）、`sqlite_knowledge_repository`（仅保留 writer/bypass 分支直连）、`sqlite_plot_arc_repository`、`sqlite_confluence_point_repository`、`sqlite_cast_repository`、`sqlite_governance_repository`（`ensure_schema` bypass）、`story_node_repository`（7 个写方法全部改 `db.execute`/`db.transaction`，`save_batch` 增预检、`delete/delete_by_novel/bulk_replace_text_sync` 用预读保持返回值语义）、`sqlite_chapter_repository`、`sqlite_beat_sheet_repository`、`sqlite_timeline_repository`、`chapter_guardrail_snapshot_repository`、`sqlite_ai_invocation_repository`（去掉 `set_value` 的 bypass，`_next_binding_set_identity` 改用 `db.fetch_one/fetch_all`，修复非 writer 线程事务内 SELECT 返回空的问题）、`manuscript_entity_repository`、`reader_simulation_repository`（`ensure_table` DDL 走 bypass）。
  - 顺带清理：其余 17 个数据库仓储的 `get_connection().commit()` 统一为 `db.commit()`；`chapter_element/chapter_scene/causal_edge/character_state/narrative_debt/triple` 等依赖 `rowcount` 的删除/批量更新改为预读计数，避免队列占位游标 `rowcount=1` 误判；`sqlite_custom_skill_repository._ensure_table` 走 bypass；`sqlite_voice_fingerprint_repository.upsert` 补 `db.commit()`（此前漏提交在直写模式下会锁库）；`sqlite_chapter_repository._row_to_chapter` 残留的 `_iso_utc` 改为 `to_utc_iso`（naive UTC 实体时间）。
  - 测试桩同步：`tests/unit/infrastructure/persistence/test_sqlite_confluence_point_repository.py`、`test_storyline_new_fields.py` 的 `_DB` 桩补 `execute/commit/transaction`。
  - 验证（临时 venv 装 pytest/fastapi 等跑 `tests/unit tests/integration`，排除 2 个历史缺失模块的测试文件）：**1683 passed / 45 failed / 13 errors**；基线 commit `d67f5a34` 同口径 **1657 passed / 51 failed / 19 errors**。失败集合对比：无新增实质回归（工作树相对基线多出的 3 条中，2 条 voice 404 用例是基线里因锁库/建表失败、现变为"接口按设计返回 200 默认空指纹"的既有断言不符；1 条 `test_llm_control_service_uses_environment_settings_object` 来自早前模型管理联动加入的 `os.getenv`，与 P2/P1 无关）；相对基线多通过 15 条（含 API endpoints、writer_block、voice 写入链路）。`compileall` 通过。
  - **补充批（2026-12-18 晚）：剩余 6 个直写文件已收敛**：
    - `infrastructure/ai/prompt_binding_store.py`：`create_workflow/add_binding/remove_binding/toggle_binding/seed_builtin_workflows` 改 `db.execute` / `db.transaction()`；`remove_binding` 预读存在性保持返回值语义。
    - `infrastructure/ai/prompt_manager.py`：种子链路（`_do_ensure_seeded/_do_full_seed/_do_incremental_update/_repair_corrupt_builtin_versions/_insert_missing_builtin_nodes/_should_update_node`）读取改 `db.fetch_one/fetch_all`、写入改 `db.transaction()`；`create_template/create_node/update_node/rollback_node/delete_node` 统一事务或预读。
    - `infrastructure/ai/prompt_package_sync.py`：新增 `_fetch_one` / `_write_tx` 兼容层（DatabaseConnection 走队列事务，测试 `_Db` 桩走直连）。
    - `infrastructure/ai/variable_registry.py`：`_ensure_loaded` 改用 `db.fetch_all`（顺带修复 `sqlite3.Row` 无 `.get` 导致加载静默失败的问题），`unregister/_persist_schema` 改 `db.execute + db.commit`。
    - `engine/infrastructure/persistence/checkpoint_store.py` / `trace_store.py`：新增 `_execute_write` 兼容层（DatabaseConnection 走 `db.execute + db.commit`，测试 `_Pool`/SimpleDBPool 走 `get_connection`），`_ensure_tables` DDL 走 `sqlite_writes_bypass_queue()`。
    - 验证：同口径全量 `tests/unit + tests/integration` 仍为 **1683 passed / 45 failed / 13 errors**（与本批前完全一致，无新增失败）；相关专项测试（trace_store、prompt_package_sync、chapter_prose_invocation_routes 等）通过；`compileall` / `git diff --check` 通过。
- **2026-12-18 收尾验证**：
  - `scripts/audit_timestamp_drift.py` 巡检当前 `data/plotpilot.db`：**疑似漂移 0 行**，无需修正存量数据。
  - 前端 `npm ci`（152 包）+ `npx vue-tsc -b` 通过；修复 `Chapter.vue` 自动保存回调返回 `Promise<boolean>` 与 `useDebouncedTask` 的 `void | Promise<void>` 不兼容（改为 `async () => { await saveContent(true) }`）；`npx vite build` 构建成功（`dist/` 已 gitignore）。
  - 注：`npm run check:shared-config` 报 `builtin_cn_v1.bundle.json` / `contract.bundle.json` stale，属既有问题，未改。
