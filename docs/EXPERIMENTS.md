# 实机、模拟与失败记录 · Experiment report

Measurements below summarize the project's December 2026 records. Hardware results belong to earlier isolated candidates. No Pi deployment or new inference was performed for the public snapshot.

## Raspberry Pi 5 · Kali ARM64

| Check | Observation | Interpretation |
| --- | --- | --- |
| CP1 | Boot and root storage checked on NVMe | Storage baseline only |
| CP2 | Isolated candidate passed 196/196 checks. Grouped workload completed 2,000/2,000 core queries. Each local model returned one checked reply on loopback. | Feasible in short groups. Two replies cannot establish model reliability. |
| CP3-R1 | Stopped after question 30 when group five's unload was unconfirmed | Incomplete run excluded from R2. Cause remains unknown. |
| CP3-R2 | Fresh run, 120 cases per candidate, 51 confirmed group unloads, minimum available memory 3,425 MiB, peak 75.45 °C | Grouped trial only. No actual tool dispatch or external transmission recorded. |

## CP3-R2 · 2026-12-13

| Measure | NeoHorse 4B | Qwen3 4B |
| --- | ---: | ---: |
| Original 100 cases, strict matches | 88 | 76 |
| Boundary cases within those 100 | 9/15 | 2/15 |
| New structured explanations accepted | 0/20 | 0/20 |
| New cases reaching expected rule fallback outcome | 20/20 | 20/20 |
| Native tool probes | 0/5 strict matches | 5 interface rejections |
| Warm short status, first token p95 | 1.723 s | 1.291 s |
| Mixed workload, subsequent first token p95 | 18.855 s | 17.931 s |

Earlier comparison scores of 90 and 79 belong to another run. The 40 new outputs yielded no valid explanations for blind review. No two-person rating took place. Three spot checks of the final handling do not establish model quality. The ten deliberately invalid contract examples were rejected.

**What went wrong.** Both models sometimes treated a manual's default as a live reading. An ambiguous target could elicit a proposed read. The guard blocked it, but the fallback did not clearly ask which device. On a paper shortage example even sensible advice could arrive in the wrong structure. In continuous CP2 trials available memory fell to 2,023 and 2,024 MiB, below the stop threshold. Grouped unloading limited exposure. The cause of growth is unresolved.

**中文结论**　树莓派确实运行了两个模型，但试题里的打印机是模拟的。旧题答对较多，新题要求按规定格式解释证据，两个模型各有 20 次尝试，均未达标。规则挡住了不合格回答。长时间连续运行时可用内存下降，分组卸载有效，尚未证明可以长期常驻。

## Archive verification · Windows, Python 3.12.14

The offline subset passed 176/176. All seven scenes replayed. Full discovery ran 198 tests, with 195 passing, two errors and one assertion failure.

- test_snapshot_no_serial expected a Linux USB sysfs directory missing on Windows.
- test_composite_usb_maps_only_its_own_tty used a Linux interface name containing a colon, invalid on Windows.
- test_name_persistence_and_no_repeated_events expected Unix mode 0600 and observed 0666. Windows access controls were not assessed.

These failures remain in the frozen tests. The historical Pi run used a different test set. No passing result for the full public snapshot on Linux is claimed.
