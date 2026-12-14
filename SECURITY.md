# Security and responsible use

This alpha is paused. There is no supported production release or promised patch schedule. Use the offline demo with synthetic data. Keep the prototype off public interfaces and run without elevated privileges.

- Only inspect hardware and systems you own or have explicit permission to inspect. Registration never grants control. Keep model suggestions separate from execution.
- Linux inventory can read USB and network metadata. Some bridge modes create or refresh ~/pi-agent/data/devices.sqlite3 even during a demo. Use an isolated account with a disposable home. Protect the database, event history, paths and diagnostic output. A hashed identifier can still link observations.
- The optional adapter talks to a fixed loopback service. Leave it disabled. Do not introduce credentials or send real conversations to a model. The offline guide needs neither.
- Never publish keys, network settings, serials, screenshots of live data or real logs. If a secret escapes, revoke or rotate it at the issuer and review access records.

## Report privately

On GitHub use **Security → Report a vulnerability** if available. If that option is missing, open an issue titled “Private security contact requested” with no technical details and wait for a private channel. Do not attach a proof of concept or personal data in public. Privately provide the version, affected module, expected boundary and a minimal synthetic reproduction. No response time is guaranteed.

中文提示：仅在明确授权的环境使用。发现漏洞请优先私密报告。若入口未开放，只公开请求私下联系，勿贴漏洞细节或真实数据。
