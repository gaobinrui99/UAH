# Freeze record · 2026-12-13

**Development Paused — Open for Community Contributions**

| Area | Evidence at freeze | Limit |
| --- | --- | --- |
| Pi status and registry | Host readings, device metadata, naming, presence, disable/restore, events | No general peripheral access. The Windows panel is excluded. |
| Virtual lamp | Round-trip values through a software loop | No physical light or serial device was controlled. |
| Chinese guide | Seven scripted scenarios, in-memory state, local citations and candidate plans | Small synthetic corpus. No live printer, unrestricted language understanding or durable cross-device session. |
| Model work | Mock routing and budgeting, two isolated local candidates tested on Pi | No production model integration, automatic switch, independent authorization or live cloud path. |
| Reliability | Grouped loads with unload checks | Continuous residency, long-term recovery and unattended operation remain unverified. |

## Original milestones and possible reuse

The [historical design](PLAN.zh-CN.md#gates) records the intended acceptance criteria. A0 would compare rules, local models and an approved cloud path. A would check a real printer from a phone. B would measure reuse on another device. C would carry a task across interfaces and test endurance. **None of the four gates was signed off.** Pending A0-12, A0-13 and all subsequent development work were cancelled. Partial experiments retain their original results.

原计划的四阶段依次关注基础能力、首台真机、第二台设备复用和跨终端连续使用。手机、语音、蓝牙、多端协作与长期稳定性均无完整验收。这里没有正在执行的开发排期。

If an independent fork resumes research, a reproducible starting point is the gap between a valid simulated receipt and an invalid model explanation. Compare the seven replay scenes with the [failure report](EXPERIMENTS.md) before drawing conclusions about device readiness. This is an open research question. No follow-up work is scheduled.

## Scope

The archive includes the Python application and its unit tests, example settings, requirements, selected design text and summarized measurements. It excludes installation helpers tied to the original host, administrative scripts, dashboard, raw experiment harness and logs, model files, local databases, private plans and prior Git history. The historical benchmarks cannot be rerun in full using this snapshot alone.
