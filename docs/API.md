# 05 · 接口文档

> 设计契约，编码以此为准。所有接口前置 `/api`；明文 JSON 统一包裹
> `{ "code": 1, "message": "ok", "data": ... }`；code=1 成功，非 0 失败。

## 0. 通用约定

- **鉴权**：除 `/auth/register`、`/auth/login` 外，请求头必须带 `Authorization: Bearer <JWT>`；
  缺失/失效 → HTTP 401，`code: 40100`
- **错误码**：

| code | 含义 |
| --- | --- |
| 1 | 成功 |
| 40010 | 参数缺失/格式错误（message 指明字段） |
| 40100 | 未认证 / token 失效 |
| 40301 | 无权限（访问他人资源） |
| 40401 | 资源不存在 |
| 41301 | 文件超过大小上限（20MB） |
| 50060 | 预留（解析失败走上传响应的 status=FAILED 字段，HTTP 仍 200） |
| 50202 | 上游模型服务异常（全局映射预留；问答链路实际上游失败走 SSE error 帧，见第 5 节） |
| 50000 | 系统错误 |

- **分页**：`?page=1&size=10` → `data: { total, page, size, list: [...] }`

## 1. 认证 /auth

### POST /auth/register —— 注册

入参 body：

```json
{ "username": "frank", "password": "abc123456" }
```

返回：

```json
{ "code": 1, "message": "ok", "data": { "id": 1, "username": "frank" } }
```

用户名重复 → 40010（message: "用户名已存在"）。

### POST /auth/login —— 登录

入参：`{ "username": "frank", "password": "abc123456" }`

返回：`data: { "token": "eyJ...", "exp": 1774000000 }`

### GET /auth/me —— 当前用户（含偏好）

返回：

```json
{ "data": { "id": 1, "username": "frank", "goal": "减脂", "allergies": ["牛奶"] } }
```

## 2. 偏好 /preference

### GET /preference

返回：`data: { "goal": "减脂", "allergies": ["牛奶"], "targetWeight": 78, "strengthGoals": [ {"name": "深蹲", "value": 100} ] }`
（未设置时 goal=null、allergies=[]、targetWeight=null、strengthGoals=[]）

### PUT /preference

入参：`{ "goal": "增肌", "allergies": ["花生", "牛奶"], "targetWeight": 80, "strengthGoals": [ {"name": "卧推", "value": 120}, {"name": "深蹲", "value": 140} ] }`
所有字段均可选，省略字段时保留原值。旧客户端显式传 `targetWeight: null` 或空的 `strengthGoals` 时归档该类目标，非空的 `strengthGoals` 替换未归档力量目标列表。新客户端通过 `/goals` 单条管理目标。

返回：更新后的完整偏好对象。

### /goals —— 独立的体重与力量目标

- `GET /goals` 返回 `data.goals`。加 `?includeArchived=true` 查看归档记录。目标条目含 `id`、`kind`、`target`、`direction`、`exerciseId`、`exerciseName`、`status`、`current`、`remaining` 和 `archivedAt`。
- `POST /goals` 接受体重目标 `{"kind":"weight","target":75,"direction":"at_most"}` 或力量目标 `{"kind":"strength","target":80,"exerciseName":"卧推"}`。体重方向用 `at_most` 或 `at_least`。同一用户重复创建未归档的同类体重目标或同动作力量目标时返回 409。
- `PATCH /goals/{id}` 修改指定目标的 `target`、体重 `direction` 或力量 `exerciseName`。 `DELETE /goals/{id}` 归档并返回该目标。
- `status` 为 `active`、`achieved`、`needs_direction` 或 `archived`。体重按最近一次称重计算，力量按该动作的历史最高负重计算。旧体重目标补选方向后开始判断是否达标。

## 3. 资料 /documents（训练计划、营养等文档）

### POST /documents —— 上传（同步处理）

Content-Type: `multipart/form-data`

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| file | 是 | PDF / Word / MD / TXT，≤20MB；扩展名白名单 + 文件头/编码校验 |
| category | 否 | `plan` / `diet` / `other` |

校验失败（扩展名不在白名单、文件头与扩展名不符、文本非 UTF-8）→ 40010，message 指明原因。

返回（三个分支）：

```json
// 成功：
{ "data": { "docId": 7, "filename": "腿部计划.pdf", "status": "READY", "chunkCount": 24, "dedup": false, "failReason": null } }
// 秒传（同用户同 MD5 且 READY）：
{ "data": { "docId": 3, "filename": "腿部计划.pdf", "status": "READY", "chunkCount": 24, "dedup": true, "failReason": null } }
// 解析失败：
{ "data": { "docId": 8, "filename": "x.pdf", "status": "FAILED", "failReason": "无法提取文本（疑似扫描件）" } }
```

### GET /documents —— 列表

Query：`page, size, category?`

返回：`data: { total, list: [ { docId, filename, category, status, chunkCount, sizeBytes, createdAt } ] }`

### GET /documents/{id} —— 详情

返回：与列表项同字段（含 failReason）。

### POST /documents/{id}/retry —— 失败重试

入参无。返回同上传成功/失败分支（重新解析入库）。

### DELETE /documents/{id} —— 删除

先置 `DELETED` 软标记（立刻从列表消失）→ 清磁盘原件/切片/向量 → 删记录；
中途失败由启动扫描兜底补删，幂等可重试。
返回：`{ "code": 1, "data": null }`。删除后相关问答 → "知识库中没有相关内容"。

## 4. 记录 /workouts、/metrics、/diets

### POST /workouts —— 记一次训练

入参：

```json
{
  "date": "2026-11-02",
  "exercises": [
    { "name": "卧推", "groups": [{ "weight": 60, "sets": 2, "reps": 8 }, { "weight": 65, "sets": 1, "reps": 6 }] },
    { "name": "引体向上" }
  ],
  "note": "状态不错"
}
```

简易录入接受动作层的 `weight`、`sets`、`reps`，也可以只填 `name`。分组录入使用 `groups`。可附 UUID `requestId`，同一用户重试相同内容会复用训练，内容不同或原训练已删除时返回 409。

返回训练详情和 `version`。 `exerciseDetails` 按动作分组，`exercises` 展平组次供旧客户端读取。训练量累加每个完整组的重量 × 组数 × 次数。缺少完整组次时 `recordedVolume` 为 `null`，旧字段 `volume` 为 0。

### GET /workouts?from=&to= —— 区间训练

返回：

```json
{ "data": { "totalVolume": 12000, "records": [ { "id": 12, "date": "2026-11-02",
  "volume": 3500, "exercises": [...], "note": "..." } ] } }
```

### GET /workouts/{id} —— 训练详情

返回一条训练的动作、组次和版本。

### PUT /workouts/{id} —— 编辑一条训练记录

提交与 POST 相同的完整训练内容。分组编辑同时提交详情返回的 `version`，过期时返回 409。
仅限本人，记录不存在返回 404，他人记录返回 403。

### DELETE /workouts/{id} —— 删除一条训练记录

仅限本人。可传 `?version=` 防止删除已被修改的记录。删除成功的 `data` 为 `null`。

### POST /metrics —— 记体重/体征

入参：`{ "date": "2026-11-02", "weight": 72.3, "bodyFat": null, "sleepHours": 7.5, "soreness": 3 }`

`weight`（kg）、`bodyFat`（%）、`sleepHours`（小时）、`soreness`（1–5）至少提供一项。
例如仅记录睡眠可以提交 `{ "date": "2026-11-02", "sleepHours": 7.5 }`。

返回：`data: { "id": 5 }`

### GET /metrics?from=&to=

`data` 包含以下字段。

- `records` 是区间内的全部体征记录，每条包含 `id`、`date`、`weight`、`bodyFat`、`sleepHours`、`soreness`。
- `series` 是含体重的记录序列，每条保留 `date`、`weight`、`sleepHours`、`soreness`。
- `latest` 是序列最后一条，没有称重记录时为 `null`。
- `delta` 是区间内末次称重减首次称重，保留一位小数。称重少于两次时为 `null`。

### PUT /metrics/{id} —— 编辑一条体征记录

提交与 POST 相同的完整体征内容。返回 `data` 中更新后的记录，字段同 `records` 的单项。
仅限本人，记录不存在返回 404，他人记录返回 403。

### DELETE /metrics/{id} —— 删除一条体征记录

仅限本人（他人记录 403）。返回 `{ "code": 1, "data": null }`。

### POST /diets —— 记一餐饮食

入参：`{ "date": "2026-11-02", "meal": "午餐", "content": "鸡胸肉+糙米+西兰花" }`
前端记录饮食时在早餐、午餐、晚餐、夜宵中选一项。接口接受省略 `meal` 的旧请求。`avoid` 为历史兼容字段，长期忌口通过偏好接口保存。

可以附上 `items: [{ "foodId": "usda-171477", "grams": 150 }]`，也可以只填写食物名和克数，例如 `{"name":"自制拌面","grams":180}`。`grams` 为食用时的可食重量，烹调过的食物填熟重。新明细使用生原料条目时返回 400。只传明细时，后端生成饮食文字摘要。
公共库有唯一匹配时按每 100 克的营养值计算；库外食物由模型尝试估算。模型不可用、超时或缺少估算值时，对应字段留空，饮食仍然保存。`requestId` 为预览回传的 UUID，同一用户以同一 UUID 重试相同内容时返回原记录，内容不一致或原记录已删除时返回 409。

返回 `data: { "id": 3, "nutrition": { "kcal": 247.5, "proteinG": 46.53 }, "itemsMissingNutrition": 0 }`。只有已知值参与合计，两个营养值都缺失时 `nutrition` 为 `null`。

### GET /diets/foods —— 查询食物库

返回当前数据库中启用的 `data.foods`，每项包含 `id`、`name`、`aliases`、`kcalPer100g`、`proteinPer100g` 和 `source`。首次初始化导入 `material/food_catalog.csv`。运行 `python -m scripts.import_food_catalog [CSV路径]` 校验后续版本，附加 `--apply` 时在事务内导入。CSV 中停用或省略的条目退出新记录选择器，历史明细保留保存时的营养值和来源。

### POST /diets/preview —— 识别并预览饮食

提交 `{ "date": "2026-11-02", "content": "午饭吃了150克熟鸡胸肉和100克米饭" }`，可选 `meal`。返回用于确认的 `requestId`、`date`、`meal`、`content`、`items` 和 `nutrition`。每项含 `name`、`portion`（原文份量）、`grams`、`foodId`、`candidates`，识别到生重时附 `rawWeight: true` 且 `grams` 为 `null`，由用户补填熟重。食物需确认或原文份量无法换算时，对应的 `foodId` 或 `grams` 为 `null`，整餐 `nutrition` 也为 `null`。此接口只预览，调用 `POST /diets` 后才生成记录。

### GET /diets?from=&to=

`data.records` 每条含 `id`、`date`、`meal`、`content`、`avoid`、`items`、`nutrition` 和 `itemsMissingNutrition`。明细含 `itemId`、食物名、克数、实际份量的 `kcal` 和 `proteinG`。来源为 `catalog`（公共库）、`ai`（模型估算）、`manual`（用户填写）或 `null`。`data.nutritionByDate` 按天返回营养合计、已计算和未计算的记录数，以及待补的食物项数。

### PUT /diets/{id} —— 编辑一条饮食记录

提交饮食日期、餐次和内容，返回更新后的记录。省略 `items` 时保留现有营养明细，传空数组可清除明细。编辑已有明细时，传该项的 `itemId` 和食物、克数，并在需要时附上本次份量的 `kcal` 或 `proteinG`。省略的营养字段保留；显式传 `null` 清空对应字段。更改食物或克数时，新明细重新查库或估算，用户显式提交的值优先。
省略兼容字段 `avoid` 时保留原值。仅限本人，记录不存在返回 404，他人记录返回 403。

### DELETE /diets/{id} —— 删除一条饮食记录

仅限本人（他人记录 403）。返回：`{ "code": 1, "data": null }`。

## 5. 问答 /chat（SSE）

### POST /chat

入参：

```json
{ "question": "我最近一周训练进步了吗？", "conversationId": 2, "documentIds": [7] }
```

- `conversationId` 可选。不传时新建会话，响应 done 事件里回传。
- `documentIds` 可选：限定检索范围；不传则检索本人文档 + 公共知识库

响应 `text/event-stream`，事件序列：

```text
event: citations
data: [{"idx":1,"docTitle":"腿部训练计划","source":"第2章","text":"深蹲日安排……"}]

event: message
data: {"delta":"你本周训练量"}

event: message
data: {"delta":" 12000kg，体重下降 0.6kg [1]"}

event: done
data: {"conversationId":2,"messageId":9}
```

| event | 触发 | data |
| --- | --- | --- |
| citations | 首个 token 前 | 引用数组 `[{idx, docTitle, source, text(前80字)}]` |
| diet_preview | Agent 生成饮食营养草稿后 | 与 `POST /diets/preview` 的 `data` 相同，前端打开卡片供用户确认 |
| message | 固定管道逐 token，Agent 在流程结束时返回正文 | `{delta}` |
| done | 结束 | `{conversationId, messageId}` |
| error | 上游失败 | `{message}` |

固定管道（`AGENT_MODE=off`）用本轮问题检索 topK 文档块，并聚合业务库里的个人记录，拼装本轮的【资料】和【我的数据】。

工具调用模式（`AGENT_MODE=on`）由 LangGraph 组织，读取本人当前会话的近期历史，最多 6 轮、合计 6000 字符，
并注入最新的业务记录。需要知识或引用时，模型可调用 `search_knowledge`，每轮最多执行 2 次检索，范围仍由请求中的 `documentIds` 和账号权限决定。
`preview_diet` 生成待确认的饮食营养草稿，纯文字饮食可通过 `log_diet` 直接记录。
如果写入已经成功、后续模型调用失败，Agent 直接返回工具回执。

## 6. 会话与反馈

| 方法 | 路径 | 入参 | 返回 |
| --- | --- | --- | --- |
| GET | /conversations?page=&size= | — | `{total, page, size, list:[{id,title,createdAt}]}` |
| GET | /conversations/{id}/messages | — | `{list:[{id,role,content,citations,feedback,createdAt}]}`（feedback 为当前用户的反馈：true/false，未反馈 null） |
| DELETE | /conversations/{id} | — | `{ "code": 1, "data": null }` |
| POST | /messages/{id}/feedback | `{ "positive": true }`（true 有帮助 / false 没帮助 / null 取消） | `{ "code": 1, "data": null }` |

### GET /stats

`data` 保留原有的 `docCount`、`logDays`、`qaCount`、`positiveRate`、`latestWeight` 和 `weekVolume`，并增加 `progress`，供首页展示周复盘、体重与恢复。

```json
{
  "training": {
    "recent7": { "startDate": "2026-11-26", "endDate": "2026-12-02", "sessions": 3, "sessionsWithVolume": 2, "volume": 4200 },
    "previous7": { "startDate": "2026-11-19", "endDate": "2026-11-25", "sessions": 2, "sessionsWithVolume": 2, "volume": 3800 },
    "recent30": { "startDate": "2026-11-03", "endDate": "2026-12-02", "sessions": 8, "sessionsWithVolume": 7, "volume": 12300 },
    "sessionsDelta": 1,
    "volumeDelta": 400
  },
  "weight": {
    "latest": { "value": 72.3, "date": "2026-12-02" },
    "recordedDays": 2,
    "firstDate": "2026-11-10",
    "lastDate": "2026-12-02",
    "delta": -0.6
  },
  "recovery": {
    "sleep": { "averageHours": 7.5, "recordedDays": 2, "latestDate": "2026-12-01" },
    "soreness": { "value": 2, "date": "2026-11-30" }
  }
}
```

- 近 7 天含今天，前 7 天为紧接在前的七个自然日。每条训练记录计作一次，同日多练可分别计数。负重总量只累加重量、组数、次数齐全的动作，保留至多两位小数。区间内无可计算数据时 `volume` 为 `null`，两段都有可计算数据时才提供 `volumeDelta`。兼容字段 `weekVolume` 在 `volume` 为 `null` 时继续返回 `0`。
- `weight.latest` 是最近一次实际称重，允许早于近 30 天。其余体重字段只统计近 30 天，`recordedDays` 按不同日期计数，`delta` 需要至少两条称重记录。
- 睡眠按近 7 天中有记录的日期计算，每天取最后一条含睡眠的记录。没有睡眠记录时，`averageHours` 和 `latestDate` 为 `null`。`soreness` 是最近一条记录的评分和日期，没有记录时为 `null`。
