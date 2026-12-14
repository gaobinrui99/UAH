# Run the offline guide · 安装与运行

Use CPython 3.12 with SQLite and a fresh virtual environment. Run from the repository root in a UTF-8 terminal. Package installation can contact your configured package index. For an offline install, use a trusted local wheel directory with pip's --no-index and --find-links options.

Windows PowerShell

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Linux or macOS

```sh
python3.12 -m venv .venv
. .venv/bin/activate
```

Then on either platform

```sh
cd pi-agent
python -m pip install "pydantic>=2.10,<3" "pyserial==3.5"
python -X utf8 -m uah.demo normal
python -X utf8 -m uah.demo timeout
python -X utf8 -m uah.demo --chat
```

输入“又打不出来了”，再输入“书房”和“查一次”。输入“退出”结束。对话用预设中文和模拟回执。无需配置密钥。Use normal, history, duplicate, missing, timeout, model_timeout or cancel as a scene name. The --json option exports all seven synthetic replays.

## Checks

```sh
python -B -X utf8 -m unittest test_context test_goals test_knowledge test_local_provider test_planner test_resources test_router test_storage test_uah test_views
```

For historical environment parity, use a separate virtual environment and run the following from pi-agent. The lock contains tooling and optional packages, including those queried by the environment command. Review the versions before installing. If unavailable, the minimal demo above is independent of the full lock.

```sh
python -m pip install -r requirements.lock
python -B -X utf8 -m unittest
```

The full suite reads local system metadata and expects Linux sysfs, symbolic links and Unix file modes. See [observed failures](EXPERIMENTS.md). The archival run reused local packages. A fresh download was not tested. Windows users who cannot activate a script can invoke the virtual environment's python.exe directly.

只体验模拟对话时请使用第一组安装命令。完整测试有 Linux 环境要求。无需运行 bridge.py 或启动模型。退出虚拟环境可用 deactivate。
