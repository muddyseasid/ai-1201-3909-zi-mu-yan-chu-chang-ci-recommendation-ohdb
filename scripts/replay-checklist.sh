#!/usr/bin/env bash
# 重放迟到修订样例并打印订座推荐交付清单的保留/等待/剔除依据。
# 仅使用 Python 标准库；原始 JSON 写入临时文件，摘要打印到标准输出。
set -euo pipefail

ROOT="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
cd "$ROOT"

if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="$ROOT/.venv/bin/python"
else
  PY="$(command -v python3)"
fi
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

REPLAY="$(mktemp -t captionspot-replay.XXXXXX.json)"
trap 'rm -f "$REPLAY"' EXIT
"$PY" -m captionspot demo --degraded > "$REPLAY"

"$PY" - "$REPLAY" <<'PYEOF'
import json
import sys

with open(sys.argv[1], encoding='utf-8') as handle:
    replay = json.load(handle)

print('订座推荐交付清单 · 样例重放（demo --degraded）')
headline = replay.get('checklist') or {}
print(f"代际 epoch={headline.get('epoch')} 版本 version={headline.get('version')} "
      f"at={headline.get('at')} 汇总={headline.get('summary')}")

for stage in replay['delivery_replay']['stages']:
    print(f"\n== {stage['stage']} | epoch={stage['epoch']} version={stage['version']} "
          f"| 入列 items={stage['items']} | 汇总={stage['summary']}")
    if stage.get('note'):
        print(f"   场景：{stage['note']}")
    for entry in stage['entries']:
        print(f"   [{entry['label']}] {entry['key']}@r{entry['revision']}  "
              f"{entry['code']}")
        print(f"        依据：{entry['basis_text']}")
PYEOF
