"""交付清单构建：把修订比对、许可版本绑定、现场冻结与截票余量汇成
每条场次的 ``保留 / 等待 / 剔除`` 裁决及可审计依据。"""

from collections import Counter

from ..model import ContractError, identifier
from ..matinee_cutoff.contracts import Window, region_visible, has_role
from ..matinee_cutoff.clearance import permit_override
from ..matinee_cutoff.handover import cutoff_reason
from ..matinee_cutoff.service import validate as validate_guard
from .contracts import (
    RETAIN, WAIT, REMOVE, LABELS,
    RETAIN_EXACT_PERMIT, RETAIN_OLD_PERMIT_UNCHANGED,
    WAIT_REVIEW_RELEASE_CHANGED, WAIT_APPROVED_BASELINE_MISSING,
    WAIT_LIVE_HOLD, WAIT_RELEASE_NOT_OPEN,
    REMOVE_CANCELLED, REMOVE_AUDIENCE_DENIED, REMOVE_OUTSIDE_VALIDITY,
    REMOVE_CUTOFF_MISSED, REMOVE_HANDOVER_EXCEEDED,
    REMOVE_UNVERIFIED_CLEARANCE, REMOVE_INVALID_DATA,
    changed_release_fields, changed_other_fields, basis_text,
)


def _cutoff_info(row, request, lead, margin):
    latest = row['ends'] - lead - margin
    return {
        'at': request.at,
        'starts': row['starts'],
        'ends': row['ends'],
        'lead': lead,
        'handover_margin': margin,
        'latest_decision_at': latest,
        'remaining_seconds': row['ends'] - request.at - lead - margin,
        'deadline_ok': row['ends'] - request.at - lead - margin > 0,
    }


def _entry(key, row, disposition, code, basis, text, *, via=None, permit=None,
           cutoff=None, changed=None, other_changed=None, admit=False):
    return {
        'key': key,
        'title': (row or {}).get('title', '') if isinstance(row, dict) else '',
        'revision': (row or {}).get('revision'),
        'disposition': disposition,
        'label': LABELS[disposition],
        'code': code,
        'basis': basis,
        'basis_text': text,
        'via': via,
        'admit': admit,
        'permit': permit,
        'cutoff': cutoff,
        'changed_release_fields': changed or [],
        'changed_other_fields': other_changed or [],
    }


def _permit_info(label, row, requirement):
    return {
        'name': label,
        'revision': row['revision'],
        'pinned_revision': requirement.current,
        'release_at': requirement.cutoff,
        'lead': requirement.lead,
        'roles': list(requirement.roles),
        'regions': list(requirement.regions),
        'handover_lead': requirement.handover_lead,
    }


def _cutoff_disposition(code):
    if code == 'ACCESS_HANDOVER_EXCEEDED':
        return REMOVE_HANDOVER_EXCEEDED
    if code == 'MISSED_RELEASE_CUTOFF':
        return REMOVE_CUTOFF_MISSED
    return REMOVE_UNVERIFIED_CLEARANCE


def _check_timing(key, permit, row, request, requirement, handover):
    """在旧许可条件下复核截票/交接余量/放行窗口，失败返回剔除条目。"""
    margin = handover.margin_for(request, requirement)
    cutoff = _cutoff_info(row, request, requirement.lead, margin)
    code = cutoff_reason(request.at, row['ends'], requirement.lead, margin)
    if code is not None:
        reason_code = _cutoff_disposition(code)
        return _entry(key, row, REMOVE, reason_code,
                      [reason_code, f'cutoff_code={code}', f'margin={margin}'],
                      basis_text(REMOVE, reason_code, permit=permit,
                                 margin=margin, deadline=cutoff['latest_decision_at']),
                      permit=permit, cutoff=cutoff)
    content = row.get('attributes') or {}
    if permit_override(content.get('release_exceptions', []), requirement, request):
        return _entry(key, row, REMOVE, REMOVE_UNVERIFIED_CLEARANCE,
                      [REMOVE_UNVERIFIED_CLEARANCE, 'RELEASE_EXCEPTION_WITHHELD'],
                      '许可的修订级例外在当前时刻扣留放行，按未核准内容剔除。',
                      permit=permit, cutoff=cutoff)
    if restriction := content.get('release_window'):
        if not Window.parse(restriction).includes(request.at):
            return _entry(key, row, REMOVE, REMOVE_UNVERIFIED_CLEARANCE,
                          [REMOVE_UNVERIFIED_CLEARANCE, 'RELEASE_WINDOW_CLOSED'],
                          '内容声明的放行窗口不包含当前时刻，剔除。',
                          permit=permit, cutoff=cutoff)
    return None


def adjudicate_row(key, row, request, rules, hold, lineage):
    controls, baseline_lead, handover = rules
    if hold.get('blocked'):
        reason = hold.get('reason') or '现场冻结'
        return _entry(key, row, WAIT, WAIT_LIVE_HOLD,
                      [WAIT_LIVE_HOLD, f"hold_revision={hold.get('revision')}", reason],
                      basis_text(WAIT, WAIT_LIVE_HOLD, hold_reason=reason))
    if not Window(row['starts'], row['ends']).includes(request.at):
        return _entry(key, row, REMOVE, REMOVE_OUTSIDE_VALIDITY,
                      [REMOVE_OUTSIDE_VALIDITY, f"window=[{row['starts']},{row['ends']})",
                       f'at={request.at}'],
                      basis_text(REMOVE, REMOVE_OUTSIDE_VALIDITY))
    content = row.get('attributes') or {}
    try:
        label = content.get('clearance')
        if label is None:
            margin = handover.margin_for(request)
            cutoff = _cutoff_info(row, request, baseline_lead, margin)
            code = cutoff_reason(request.at, row['ends'], baseline_lead, margin)
            if code is None:
                return _entry(key, row, RETAIN, RETAIN_EXACT_PERMIT,
                              [RETAIN_EXACT_PERMIT, 'BASELINE_LEAD'],
                              '无专项放票许可，按统一截票提前量校验通过，保留。',
                              via='baseline_lead', cutoff=cutoff, admit=True)
            reason_code = _cutoff_disposition(code)
            return _entry(key, row, REMOVE, reason_code,
                          [reason_code, f'cutoff_code={code}', f'margin={margin}'],
                          basis_text(REMOVE, reason_code, margin=margin,
                                    deadline=cutoff['latest_decision_at'], lead=baseline_lead),
                          cutoff=cutoff)
        label_code = identifier(label, 'clearance key')
        requirement = controls.get(label_code)
        if requirement is None:
            return _entry(key, row, REMOVE, REMOVE_UNVERIFIED_CLEARANCE,
                          [REMOVE_UNVERIFIED_CLEARANCE, f'unknown_clearance={label_code}'],
                          basis_text(REMOVE, REMOVE_UNVERIFIED_CLEARANCE))
        permit = _permit_info(label_code, row, requirement)
        if requirement.roles and not set(requirement.roles).issubset(request.roles):
            return _entry(key, row, REMOVE, REMOVE_AUDIENCE_DENIED,
                          [REMOVE_AUDIENCE_DENIED, 'permit_roles',
                           f"required={list(requirement.roles)}"],
                          basis_text(REMOVE, REMOVE_AUDIENCE_DENIED), permit=permit)
        if requirement.regions and request.region not in requirement.regions:
            return _entry(key, row, REMOVE, REMOVE_AUDIENCE_DENIED,
                          [REMOVE_AUDIENCE_DENIED, 'permit_regions',
                           f"required={list(requirement.regions)}", f"region={request.region}"],
                          basis_text(REMOVE, REMOVE_AUDIENCE_DENIED), permit=permit)
        if request.at < requirement.cutoff:
            return _entry(key, row, WAIT, WAIT_RELEASE_NOT_OPEN,
                          [WAIT_RELEASE_NOT_OPEN, f"release_at={requirement.cutoff}",
                           f'at={request.at}'],
                          basis_text(WAIT, WAIT_RELEASE_NOT_OPEN, permit=permit), permit=permit)
        if row['revision'] != requirement.current:
            return _adjudicate_revision_change(key, row, request, requirement, permit,
                                               handover, lineage)
        timing_failure = _check_timing(key, permit, row, request, requirement, handover)
        if timing_failure is not None:
            return timing_failure
        margin = handover.margin_for(request, requirement)
        cutoff = _cutoff_info(row, request, requirement.lead, margin)
        return _entry(key, row, RETAIN, RETAIN_EXACT_PERMIT,
                      [RETAIN_EXACT_PERMIT, f"permit_revision={requirement.current}"],
                      basis_text(RETAIN, RETAIN_EXACT_PERMIT, permit=permit),
                      via='exact', permit=permit, cutoff=cutoff, admit=True)
    except ContractError as error:
        return _entry(key, row, REMOVE, REMOVE_INVALID_DATA,
                      [REMOVE_INVALID_DATA, str(error)],
                      f'许可字段不合法，按未核准内容剔除：{error}')


def _adjudicate_revision_change(key, row, request, requirement, permit, handover, lineage):
    approved = lineage(key, requirement.current) if callable(lineage) else None
    if approved is None or approved.get('revision') != requirement.current:
        return _entry(key, row, WAIT, WAIT_APPROVED_BASELINE_MISSING,
                      [WAIT_APPROVED_BASELINE_MISSING, f"pinned_revision={requirement.current}"],
                      basis_text(WAIT, WAIT_APPROVED_BASELINE_MISSING, permit=permit),
                      permit=permit)
    changed = changed_release_fields(row, approved)
    other = changed_other_fields(row, approved)
    if changed:
        return _entry(key, row, WAIT, WAIT_REVIEW_RELEASE_CHANGED,
                      [WAIT_REVIEW_RELEASE_CHANGED, *[f'changed:{field}' for field in changed]],
                      basis_text(WAIT, WAIT_REVIEW_RELEASE_CHANGED, permit=permit, changed=changed),
                      permit=permit, changed=changed, other_changed=other)
    timing_failure = _check_timing(key, permit, row, request, requirement, handover)
    if timing_failure is not None:
        timing_failure['changed_release_fields'] = []
        timing_failure['changed_other_fields'] = other
        return timing_failure
    margin = handover.margin_for(request, requirement)
    cutoff = _cutoff_info(row, request, requirement.lead, margin)
    return _entry(key, row, RETAIN, RETAIN_OLD_PERMIT_UNCHANGED,
                  [RETAIN_OLD_PERMIT_UNCHANGED, 'RELEASE_TERMS_UNCHANGED',
                   *[f'other_changed:{field}' for field in other]],
                  basis_text(RETAIN, RETAIN_OLD_PERMIT_UNCHANGED, permit=permit,
                             changed=changed, other_changed=other),
                  via='old_permit', permit=permit, cutoff=cutoff,
                  changed=changed, other_changed=other, admit=True)


def build_checklist(snapshot, request, *, lineage=None):
    """生成交付清单。返回体含每条场次的处置、依据与可直接并入召回的键。"""
    rules = validate_guard(snapshot.policy)
    entries = []
    admitted_keys = []
    for key in sorted(getattr(snapshot, 'cancellations', {}) or {}):
        stamp = snapshot.cancellations[key]
        if key in snapshot.rows and snapshot.rows[key].get('revision', 0) > stamp['revision']:
            continue
        entries.append({
            'key': key,
            'title': stamp.get('title') or key,
            'revision': stamp['revision'],
            'disposition': REMOVE,
            'label': LABELS[REMOVE],
            'code': REMOVE_CANCELLED,
            'basis': [REMOVE_CANCELLED, f"tombstone_revision={stamp['revision']}",
                      f"cancel_epoch={stamp['epoch']}", f"operator={stamp.get('operator','')}"],
            'basis_text': basis_text(REMOVE, REMOVE_CANCELLED),
            'via': 'tombstone_ledger',
            'admit': False,
            'permit': None,
            'cutoff': None,
            'changed_release_fields': [],
            'changed_other_fields': [],
            'cancel_epoch': stamp['epoch'],
            'survives_rollback': True,
        })
    for key in sorted(snapshot.rows):
        row = snapshot.rows[key]
        if not region_visible(row, request) or not has_role(row, request):
            # 与召回前排除一致：角色/区域不可见的条目不进入交付清单正文。
            continue
        entry = adjudicate_row(key, row, request, rules,
                               snapshot.holds.get(key, {}), lineage)
        entries.append(entry)
        if entry['disposition'] == RETAIN and entry.get('admit'):
            admitted_keys.append(key)
    counts = Counter(entry['disposition'] for entry in entries)
    return {
        'epoch': snapshot.epoch,
        'version': snapshot.version,
        'at': request.at,
        'request_id': request.request_id,
        'summary': {'total': len(entries),
                    RETAIN: counts.get(RETAIN, 0),
                    WAIT: counts.get(WAIT, 0),
                    REMOVE: counts.get(REMOVE, 0)},
        'admitted_keys': admitted_keys,
        'entries': entries,
    }
