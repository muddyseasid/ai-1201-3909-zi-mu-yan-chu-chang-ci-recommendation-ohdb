> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 字幕演出场次推荐

无障碍购票顾问在处理带听障字幕偏好和替代剧名的订座搜索时，需要获得注明观演视线来源和开演截止的场次队列。本服务包含样本登记、变更发布、查询裁决和运行回执，适合在本地进行班次重放。

## 运行演示

使用 Python 3.11。从项目根目录运行以下命令。

```sh
export PYTHONPATH=src
python3 -m captionspot demo
python3 -m captionspot demo --degraded
python3 -m unittest
```

第二条演示发布迟到修订、隔离坏行和撤回旧条目，输出前后决定、采用的版本和退化原因。`--degraded` 重放还会沿交付清单走完五个班次阶段：迟到修订的放票条件比对（微调沿用旧许可 / 改动条件等待重审）、交接冻结、无障碍设备交接余量（余量内保留、超出拒绝）、回退旧版后停办场不复活；输出中的 `checklist` 与 `delivery_replay.stages[].entries` 逐条给出 `保留 / 等待 / 剔除` 处置、机器码依据和中文说明。演示使用临时目录。若环境已预置 pytest，可再运行 `pytest -q`。日常操作可用 `publish`、`hold`、`rollback`、`outcome`、`recommend-seat` 和 `checklist` 子命令，参数接受 JSON 文件或标准输入；`checklist` 只裁决交付清单，不写回执。

交付清单的裁决口径（详见 [接口契约](docs/SPEC.md) 与 [模块与故障回归](docs/DEPTH.md)）：

- 放票许可 `guard.clearances.<name>.revision` 绑定核准修订号。新版修订与核准版比对 `starts/ends/region/roles`、`attributes.clearance/release_window/release_exceptions` 等放票条件：未变（如只刷新预报、核验数据或文案）时 `保留` 并沿用旧许可，条目以 `clearance_retain` 证据回到推荐队列；任一放票条件变化时 `等待` 重审换绑，旧许可不得自动覆盖。
- 请求带 `devices[]` 或 `facets.caption_receiver` 等等无障碍设备信号时，截票在统一 `lead` 之外叠加 `guard.handover`（或许可级 `handover_lead`）交接余量；`at + lead + margin >= ends` 即 `ACCESS_HANDOVER_EXCEEDED`，清单判 `剔除`。
- `remove[]` 登记的停办场写入独立的 `cancellation` 台账（墓碑水位），回滚到旧代际后仍被过滤，进程重启同样生效；只有以更高修订号重新登记才会再次可见。

## HTTP

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:18208/healthz
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/register.json http://127.0.0.1:18208/releases
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/request.json http://127.0.0.1:18208/recommend-seat
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/request.json http://127.0.0.1:18208/checklist
```

`GET /routes` 列出入口（含 `POST /checklist` 与等价的 `POST /delivery-checklist`）。两个本地 SQLite 数据库使用 WAL，容器将状态写入专用数据卷；宿主机端口仅监听本机。HTTP 面向受信任的运营调用方，角色声明由受信任的调用方提供，服务部署在受保护的本地网络中。调用方需先核验用户身份再传入相应角色。`GET /activity` 可查看代际和当天最近的决定编号。

- [接口契约](docs/SPEC.md)
- [模块与故障回归](docs/DEPTH.md)
