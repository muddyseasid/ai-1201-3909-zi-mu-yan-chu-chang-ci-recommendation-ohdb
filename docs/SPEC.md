# 字幕演出场次推荐接口契约

## 请求与状态

`at`、`starts`、`ends` 使用同一时钟的整数秒，区间包含开始、不包含结束。`region` 与 `roles` 由运营入口提供。`actor` 表示业务主体，`request_id` 是一次决定的幂等键，在同一个激活代际内必须绑定相同请求体。

`records[]` 是登记的完整修订，含 `key`、`revision`、`title`、`body`、有效区间、敏感角色、展示分组、标签、分面和业务属性。删除写入 `remove[]`，元素只需业务键和新修订号。发版、回滚和实时冻结均比较 `expected_epoch`。固定 `version` 标识内容版本，`epoch` 则在激活内容版本或实时冻结变化时前进。

## 决策

- 匹配现场或公开发放许可的版本与角色，并计算最迟可领时间。
- 最长词典匹配保留字符跨度，候选按二元片段覆盖和近似短语排序。
- 兼容百分比与带置信度的新格式，使用过去的核验数据保守兜底。在线得分是候选相关性与信号权重之积。`signals.origins` 声明各信号来源及退化原因计数。
- 核验步行通道和字幕视角并投影遮挡平面。通过的条目在 `operator_check` 证据中附带该场景的计算结果。
- 按分数和修订号稳定排序，翻页游标绑定代际与请求身份（含 `devices`）。候选分数必须有限，`selection_metrics` 来自当前可见集合及最终展示条目。
- 交付清单按改版是否影响放票条件裁决每条场次：放票许可绑定 `guard.clearances.<name>.revision`；将当前修订与许可所钉核准修订的 `starts`、`ends`、`region`、`roles`、`attributes.clearance`、`attributes.release_window`、`attributes.release_exceptions` 逐字段比对。未变化判 `retain`（保留，`via=old_permit` 时沿用旧许可并以 `clearance_retain` 证据回到推荐队列）；任一条件变化或找不到核准基线判 `wait`（等待重审，不并入召回）；停办墓碑、角色/区域不符、区间外、截票超时、交接余量超出、许可缺失判 `remove`（剔除）。每条目含 `code`、中文 `label`、`basis` 码序列与 `basis_text` 依据，以及 `permit` 与 `cutoff` 计算明细。
- 无障碍交接余量：请求体可选 `devices[]`（如 `caption_receiver`、`wheelchair`、`hearing_loop`），或在 `facets` 中给 `caption_receiver`、`access_devices`、`access_device` 等信号。`guard.handover` 以设备种类映射秒数（`default` 兜底），`guard.handover_lead` 与许可级 `handover_lead` 为附加量；不带设备时余量为 0，截票仍对所有观众统一。裁决式为 `at + lead + margin >= ends` 时返回 `ACCESS_HANDOVER_EXCEEDED`（与既有 `MISSED_RELEASE_CUTOFF` 同样按结束端排他）。
- 停办台账：`remove[]` 提交时在独立的 `cancellation` 表写入业务键、墓碑修订号、当时 epoch 与标题；`Catalog.read` 以墓碑修订为水位过滤重建结果。该台账不随版本血统回滚，故回退旧版后停办场不复活、重启不丢失；仅当同键以高于水位的修订号重新登记时才重新可见。实时冻结 `restriction` 表同理跨回滚生效。

## 交付清单入口

- `POST /checklist` 与等价的 `POST /delivery-checklist` 接受与 `/recommend-seat` 相同的请求体，返回 `{epoch, version, at, request_id, summary:{total,retain,wait,remove}, admitted_keys, entries[]}`；CLI 对应 `python3 -m captionspot checklist <request.json>`。
- `/recommend-seat` 响应额外携带 `checklist` 字段；被旧许可保留的修订条目在 `items[].evidence` 中带 `{"type":"clearance_retain",...}`。
- `python3 -m captionspot demo --degraded` 的 `delivery_replay.stages[]` 按 `late_revision_adjudication`、`handover_freeze`、`access_handover_with_margin`、`access_handover_exceeded`、`rollback_old_edition` 五阶段重放，顶层 `checklist` 为迟到修订阶段的清单。

## 返回状态

- `ready` 返回可执行的条目，`no_match` 返回空列表和解释字段。
- 发布回执中的 `rejected` 标识未进入状态的坏行，歧义变更与陈旧输入分别返回 422 与 409。
- 不可见的条目由后台在召回前排除。实时冻结在回滚时继续生效。已提交的决定可以通过原来相同条件重试，当前登记代际变化后使用新状态重新求值。

## 本地样本

`register.json` 初始化在班记录以及策略（含 `guard.handover` 交接余量与字幕接收器库存），`request.json` 重放带听障字幕偏好和替代剧名的订座搜索，`late_changes.json` 同时携带修订（`first` 仅更新预报格式与核验数据、放票条件不变）、撤回（`unrelated` 修订 2 停办）和期限上下界颠倒的坏行。`hold.json` 适合交接时临时冻结备用项（其 `expected_epoch=2` 对应迟到变更发布后的代际）。
