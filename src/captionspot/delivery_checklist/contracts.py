"""交付清单的处置词汇与“放票条件”修订比对。

放票许可（``guard.clearances``）绑定修订号：许可只核准它所钉住的那版
内容的放票条件。临演急改时，只有比对新旧修订的放票条件字段，才能区分：

- 微调（预报、核验、文案等）不影响放票条件 -> 沿用旧许可，保留推荐；
- 改动了时间窗、受众角色、许可标识或放行窗口 -> 旧许可不再覆盖 -> 等待重审；
- 停办墓碑、角色不符、截票（含无障碍交接余量）超出 -> 剔除。
"""

from ..model import encoded


RETAIN = 'retain'
WAIT = 'wait'
REMOVE = 'remove'

LABELS = {
    RETAIN: '保留',
    WAIT: '等待',
    REMOVE: '剔除',
}

# 清单依据码（机器可读，同时在 basis_text 中给出中文说明）
RETAIN_EXACT_PERMIT = 'RETAIN_EXACT_PERMIT'
RETAIN_OLD_PERMIT_UNCHANGED = 'RETAIN_OLD_PERMIT_UNCHANGED_CONDITIONS'
WAIT_REVIEW_RELEASE_CHANGED = 'WAIT_REVIEW_RELEASE_CONDITION_CHANGED'
WAIT_APPROVED_BASELINE_MISSING = 'WAIT_APPROVED_REVISION_NOT_FOUND'
WAIT_LIVE_HOLD = 'WAIT_LIVE_HOLD_HANDOVER_CONFIRMATION'
WAIT_RELEASE_NOT_OPEN = 'WAIT_RELEASE_NOT_OPEN'
REMOVE_CANCELLED = 'REMOVE_SHOW_CANCELLED_TOMBSTONE'
REMOVE_AUDIENCE_DENIED = 'REMOVE_AUDIENCE_DENIED'
REMOVE_OUTSIDE_VALIDITY = 'REMOVE_OUTSIDE_VALIDITY'
REMOVE_CUTOFF_MISSED = 'REMOVE_MISSED_RELEASE_CUTOFF'
REMOVE_HANDOVER_EXCEEDED = 'REMOVE_ACCESS_HANDOVER_EXCEEDED'
REMOVE_UNVERIFIED_CLEARANCE = 'REMOVE_UNVERIFIED_CLEARANCE'
REMOVE_INVALID_DATA = 'REMOVE_INVALID_ELIGIBILITY_DATA'


# 构成“放票条件”的内容侧字段：任一变化都意味着旧许可不能自动覆盖新版。
RELEASE_TOP_FIELDS = ('starts', 'ends', 'region', 'roles')
RELEASE_ATTR_FIELDS = ('clearance', 'release_window', 'release_exceptions')


def _canonical(value):
    if isinstance(value, str):
        return value
    return encoded(value)


def release_terms(row):
    """抽取一版登记行中参与放票裁决的条件快照。"""
    attributes = row.get('attributes') or {}
    terms = {name: row.get(name) for name in RELEASE_TOP_FIELDS}
    terms['roles'] = tuple(sorted(row.get('roles', ()) or ()))
    for name in RELEASE_ATTR_FIELDS:
        terms['attributes.' + name] = attributes.get(name)
    return terms


def changed_release_fields(current, approved):
    """返回新旧两版之间发生变化的放票条件字段路径（有序）。"""
    current_terms = release_terms(current)
    approved_terms = release_terms(approved)
    changed = []
    for path in sorted(set(current_terms) | set(approved_terms)):
        if _canonical(current_terms.get(path)) != _canonical(approved_terms.get(path)):
            changed.append(path)
    return changed


def changed_other_fields(current, approved):
    """列出放票条件之外的变化字段，用于说明“只是微调”。"""
    changed = []
    for name in ('key', 'title', 'body', 'group', 'tags', 'facets'):
        if _canonical(current.get(name)) != _canonical(approved.get(name)):
            changed.append(name)
    cur_attrs = current.get('attributes') or {}
    old_attrs = approved.get('attributes') or {}
    for name in sorted(set(cur_attrs) | set(old_attrs)):
        if name in RELEASE_ATTR_FIELDS:
            continue
        if _canonical(cur_attrs.get(name)) != _canonical(old_attrs.get(name)):
            changed.append('attributes.' + name)
    return changed


def basis_text(disposition, code, *, key=None, permit=None, changed=None,
               other_changed=None, hold_reason=None, margin=0, deadline=None, lead=0):
    """生成可直接展示给运营的中文依据。"""
    if code == RETAIN_EXACT_PERMIT:
        return (f"当前修订与放票许可 {permit['name']} 核准的修订号 "
                f"{permit['pinned_revision']} 一致，截票条件满足，按现行许可保留。")
    if code == RETAIN_OLD_PERMIT_UNCHANGED:
        tail = f"；同步变化的仅为 {('、'.join(other_changed) or '非放票字段')}"
        return (f"新版修订号 {permit['revision']} 虽高于许可绑定的 "
                f"{permit['name']}@{permit['pinned_revision']}，但比对未发现放票条件变化"
                f"（{('、'.join(changed) or 'starts/ends/region/roles/clearance/放行窗口')} 均一致）"
                f"{tail}，沿用旧许可保留推荐。")
    if code == WAIT_REVIEW_RELEASE_CHANGED:
        return (f"新版修订改动了放票条件（{ '、'.join(changed) }），旧许可 "
                f"{permit['name']}@{permit['pinned_revision']} 不再覆盖；"
                f"在重新核准并换绑修订号前等待重审，不予放票。")
    if code == WAIT_APPROVED_BASELINE_MISSING:
        return (f"许可 {permit['name']} 绑定修订 {permit['pinned_revision']}，"
                f"但历史中找不到该核准版本可比对；未核对改版前等待重审。")
    if code == WAIT_LIVE_HOLD:
        return f"现场冻结中：{hold_reason or '当班人员临时冻结'}，交接确认前等待，不进入可执行清单。"
    if code == WAIT_RELEASE_NOT_OPEN:
        return f"当前时刻早于许可 {permit['name']} 的放票开始时间 {permit['release_at']}，等待放票。"
    if code == REMOVE_CANCELLED:
        return "该场已登记停办（删除墓碑）；停办台账独立于版本回滚，回退旧版后仍保持剔除。"
    if code == REMOVE_AUDIENCE_DENIED:
        return '请求身份不满足该场的角色或区域许可，按观众范围剔除。'
    if code == REMOVE_OUTSIDE_VALIDITY:
        return '当前时刻不在该场有效区间（含结束端排他），剔除。'
    if code == REMOVE_CUTOFF_MISSED:
        return f"已超过统一截票时刻（需提前 {permit.get('lead', lead) if permit else lead} 秒），剔除。"
    if code == REMOVE_HANDOVER_EXCEEDED:
        return (f"携带无障碍设备需预留 {margin} 秒交接余量，计入后截票截止 "
                f"{deadline} 已不晚于当前裁决时刻，交接余量超出，拒绝出票。")
    if code == REMOVE_UNVERIFIED_CLEARANCE:
        return '放票许可缺失、未核准或被例外扣留，按未核准内容剔除。'
    return '数据不合法，剔除。'
