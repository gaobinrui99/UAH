# UAH · v0.6.0-alpha

**Development Paused — Open for Community Contributions**

[简体中文](README.zh-CN.md) · [Run locally](docs/RUN.md) · [What works](docs/STATUS.md) · [Pi experiments](docs/EXPERIMENTS.md)

UAH explores how a non-specialist could ask for technical help in everyday Chinese. It was designed around a Raspberry Pi 5. This archive is for learning and research. The original development schedule is cancelled.

Try the question “又打不出来了” (“It won't print again”). The offline guide asks which printer you mean. In one simulated conversation a fresh receipt says paper is missing. In another, the check times out. Compare what the guide can responsibly say in each case.

After [installing the dependencies](docs/RUN.md), run these commands from the repository root.

```sh
cd pi-agent
python -X utf8 -m uah.demo normal
python -X utf8 -m uah.demo timeout
```

The Chinese demo uses synthetic evidence. It needs no account, model, printer or Pi. The Linux inventory code is a separate path. It can record local device metadata. Read [SECURITY.md](SECURITY.md) before using it.

The prototype includes a rules-based agent, SQLite inventory, virtual lamp, bounded conversation state, local search, proposal validation, simulated provider selection and an isolated local model adapter. **No end-to-end printer diagnosis, live cloud integration or autonomous device control was accepted.** Both Pi model candidates failed the new explanation format on all 20 cases each. The fallback came from rules.

## Explore the archive

- [Architecture](docs/ARCHITECTURE.md) traces a request through the source.
- [Status and omissions](docs/STATUS.md) separates shipped code from historical experiments.
- [Results and failure analysis](docs/EXPERIMENTS.md) includes the Windows test exceptions.
- [Historical design, in Chinese](docs/PLAN.zh-CN.md) preserves the original milestones and diagrams. They describe proposals.
- [Contributing](CONTRIBUTING.md) covers independent reproductions. [MIT](LICENSE) covers original material. [Dependency notes](docs/DEPENDENCIES.md) explain the distribution boundary.

This is a clean source snapshot. Deployment scripts, the private console, raw logs, databases and model files are excluded.
