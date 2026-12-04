# Application security checklist

**Status: owners not yet assigned.** Security controls are mostly architectural (see `CLAUDE.md`). This checklist covers the rest. Fill in each owner before the pilot.

| Item | Rule | Owner |
| --- | --- | --- |
| Secrets | Live only in `.env` on the Mac mini; never committed; rotated if the machine is shared or lost | TBD |
| Admin bot access | Only whitelisted Telegram user IDs; read-only plus kill switch; cannot change prompts or rules | TBD |
| Log access | Raw conversations and IdentityMap readable only by named researchers; Telegram IDs never in plain logs | TBD |
| Leak response | Who is told, within what time, if student data leaks; who contacts the institution | TBD |
| Prompt injection | Handled by the input and output guards and by limiting what each node may do, not by the Sentinel | Built in |
