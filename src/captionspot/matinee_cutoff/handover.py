"""无障碍设备的截票交接余量。

普通观众沿用许可上统一的 ``lead`` 提前量；当请求携带字幕接收器、轮椅等
无障碍设备时，截票时刻还要额外留出设备交接时间。余量超出可支配窗口时
由截票裁决返回 ``ACCESS_HANDOVER_EXCEEDED``，交付清单据此给出剔除依据。
"""

from dataclasses import dataclass

from ..model import ContractError, integer, mapping


DEVICE_ALIASES = {
    'caption_receiver': 'caption_receiver',
    'receiver': 'caption_receiver',
    'caption-receiver': 'caption_receiver',
    'caption receiver': 'caption_receiver',
    '字幕接收器': 'caption_receiver',
    '接收器': 'caption_receiver',
    'wheelchair': 'wheelchair',
    '轮椅': 'wheelchair',
    'wheelchair_device': 'wheelchair',
    'hearing_loop': 'hearing_loop',
    'hearing-loop': 'hearing_loop',
    'induction_loop': 'hearing_loop',
    '助听环': 'hearing_loop',
}


def canonical_device(name):
    if not isinstance(name, str):
        raise ContractError('device: INVALID_IDENTIFIER')
    key = name.strip().casefold().replace('_', '-')
    return DEVICE_ALIASES.get(key, DEVICE_ALIASES.get(name.strip(), name.strip()))


def device_kinds(request):
    """归一化请求携带的无障碍设备种类，保持出现顺序并去重。

    设备来源有两处：请求体显式的 ``devices[]``，以及运营入口在
    ``facets`` 中沿用既有约定声明的接收器/辅助设备信号。
    """
    kinds = []

    def add(raw):
        kind = canonical_device(raw)
        if kind and kind not in kinds:
            kinds.append(kind)

    for device in getattr(request, 'devices', ()) or ():
        add(device)
    facets = getattr(request, 'facets', {}) or {}
    if facets.get('caption_receiver') is not None:
        add('caption_receiver')
    for key in ('access_devices', 'devices'):
        value = facets.get(key)
        if isinstance(value, str):
            for part in value.replace('，', ',').replace('、', ',').split(','):
                if part.strip():
                    add(part.strip())
    for key in ('access_device', 'device', 'wheelchair'):
        if facets.get(key) is not None:
            add('wheelchair' if key == 'wheelchair' else facets[key])
    return tuple(kinds)


@dataclass(frozen=True)
class HandoverPolicy:
    margins: dict
    default: int = 0
    global_lead: int = 0

    @classmethod
    def parse(cls, guard):
        raw = guard.get('handover', guard.get('access_handover'))
        margins = {}
        default = 0
        if raw is not None:
            table = mapping(raw, 'handover')
            for name, value in table.items():
                if name == 'default':
                    default = integer(value, 'handover.default', 0, 86400)
                else:
                    margins[canonical_device(name)] = integer(
                        value, f'handover.{name}', 0, 86400)
        global_lead = integer(
            guard.get('handover_lead', guard.get('access_handover_lead', 0)),
            'handover lead', 0, 86400)
        return cls(margins, default, global_lead)

    def margin_for(self, request, requirement=None):
        """返回本次请求需要的交接余量秒数；不带设备时为 0（截票仍统一）。"""
        kinds = device_kinds(request)
        if not kinds:
            return 0
        total = self.global_lead
        for kind in kinds:
            total += self.margins.get(kind, self.default)
        extra = getattr(requirement, 'handover_lead', 0) or 0
        return min(86400, total + extra)


def cutoff_reason(at, ends, lead, margin):
    """与既有闭开区间一致的截票裁决；余量同样在 ``ends`` 侧收紧。"""
    if at + lead >= ends:
        return 'MISSED_RELEASE_CUTOFF'
    if margin > 0 and at + lead + margin >= ends:
        return 'ACCESS_HANDOVER_EXCEEDED'
    return None
