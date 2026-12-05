# Test the bot from your own Telegram account

This is the operator check for PR 13. You enrol your own Telegram account as a tester, message the real bot, then remove yourself and confirm the bot goes silent. It is the first run against the real Bot API.

A tester is you, not a student. The tester's `learner_key` starts with `tst_`, so research analysis can exclude it. Students stay synthetic until the storage question in `docs/brief.md` is answered.

## Before you start

- The bot runs on the Mac mini with a real `TELEGRAM_BOT_TOKEN` in `.env`. See `docs/ops.md`.
- Your Telegram user ID is a number. Send any message to a bot such as `@userinfobot` to read it. Telegram IDs are personal data: keep yours out of commits, chat, issues and shell history.
- `ADMIN_TELEGRAM_IDS` lives only in `.env`. Never commit that file, and never pass an ID on a command line.

## Enrol yourself

1. Edit `.env` and set the list. Separate several IDs with commas.

   ```
   ADMIN_TELEGRAM_IDS=<your Telegram ID>
   ```

2. Enrol.

   ```
   uv run sidis enrol-testers
   ```

   The command reads the list from `.env`, takes no arguments, and prints `learner_key` values only. The first run prints `created tst_...`. Run it again and it prints `no changes`.

3. Restart the bot so it loads the list.

   ```
   launchctl kickstart -k gui/$(id -u)/dev.sidis
   ```

4. Send any message to the bot from your account.

   Pass when the stub reply arrives. A message from any other account gets nothing.

## Remove yourself

1. Delete your ID from `ADMIN_TELEGRAM_IDS` in `.env`, then restart the bot as above. Do not run `enrol-testers` yet.
2. Send another message. Pass when no reply arrives. The gateway serves a tester only while the ID is in the list loaded at startup, so access ends at the restart.
3. Run `uv run sidis enrol-testers`. It prints `revoked tst_...`. It sets `revoked_at` on your identity mapping and `withdrawn_at` on your consent record.

Adding the ID again and rerunning `enrol-testers` prints `reactivated tst_...`. It reuses the same `learner_key` and writes a new consent record. The withdrawn one stays as history.

## If something looks wrong

- No reply after enrolling: check that the bot was restarted after the `.env` edit, and that `uv run sidis enrol-testers` did not fail.
- The log shows `ignored unlisted tester sender=<hash>`: your ID is not in the list the running bot loaded.
- The log never contains your Telegram ID, only a keyed hash. If you find the ID in a log or in CLI output, stop and report it.
