# Architecture of the frozen source

All paths below are relative to [pi-agent](../pi-agent). The diagram separates entry points. Arrows within a row show how information flows. There is no automatic handoff from a simulated plan to hardware.

```text
中文演示   uah.demo → context + goals → planner + knowledge → views
本机规则   bridge → agent → host readings / simulated blink
设备登记   bridge → registry → local SQLite
模型实验   router (simulation)       providers/local (isolated loopback)
```

## Trace “又打不出来了”

1. [demo.py](../pi-agent/uah/demo.py) supplies the scenes and Guide. [goals.py](../pi-agent/uah/goals.py) represents a request and possible targets. If the target is ambiguous, the guide asks which printer.
2. [context.py](../pi-agent/uah/context.py) keeps scoped state and revisions in memory. A previous reading is historical evidence. It cannot establish today's device state.
3. [planner.py](../pi-agent/uah/planner.py) checks proposed steps against a mock catalog and restrictions. [knowledge](../pi-agent/uah/knowledge/__init__.py) retrieves synthetic passages using SQLite full text search or keywords. A manual describes possibilities. Only a matching receipt can support the simulated observation.
4. [views.py](../pi-agent/uah/views.py) presents the result. Compare the missing and timeout scenes with normal. A suggestion to check paper and a verified paper shortage require different evidence.

## Separate experiments

[agent.py](../pi-agent/agent.py) accepts a fixed set of requests. [bridge.py](../pi-agent/bridge.py) also handles a virtual serial loop and reads Linux metadata. [registry.py](../pi-agent/registry.py) stores presence, labels and events. Disabling an entry changes registry state. It does not power off hardware.

[models.py](../pi-agent/uah/models.py) tests explanation contracts. [router.py](../pi-agent/uah/router.py) simulates selection and fallback. [local.py](../pi-agent/uah/providers/local.py) checks fixed runtime identities and replies. [resources.py](../pi-agent/uah/resources.py) and [storage.py](../pi-agent/uah/storage.py) model limits. These components were tested separately. The original [six-layer plan](PLAN.zh-CN.md#layers) also describes components that were never built.
