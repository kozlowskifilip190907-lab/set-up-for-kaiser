# Discord Server Setup Bot

Run `/setup` and the bot builds your roles, categories and channels from a template.

## Setup

1. Go to https://discord.com/developers/applications, create an application, add a Bot, and copy its token.
2. Invite it with the `bot` and `applications.commands` scopes and the Administrator permission (or Manage Roles + Manage Channels).
3. In Server Settings > Roles, drag the bot's role to the top so it can manage the roles it creates.
4. Install and run:

```
pip install -r requirements.txt
export DISCORD_TOKEN=your-token-here      # Windows: set DISCORD_TOKEN=your-token-here
python bot.py
```

## Using it

- `/setup template:community`: adds everything from the template.
- `/setup template:gaming wipe_first:True`: asks for confirmation, then deletes existing channels (except the one you ran it in) and roles below the bot, then rebuilds.

Only administrators can see the commands.

## Backup and restore

- `/setup ... wipe_first:True` saves a backup of the current server first, so you can undo it.
- `/backup` saves a snapshot any time (roles, permissions, categories, channels, channel permissions).
- `/restore` rebuilds the newest backup. Pick an older one from the `backup` dropdown. Add `wipe_first:True` to clear the current setup first (it backs that up too).
- Backups are JSON files in the `backups` folder next to `bot.py`. Keep that folder safe, and don't delete it if you might want to restore.
- Restoring skips anything that already exists, so running it twice won't duplicate everything.

What a backup does **not** include: messages, server settings (name, icon, emojis, Community), webhooks, and roles owned by other bots.

**Member roles:** deleting a role removes it from everyone who had it. To bring that back too, turn on the *Server Members Intent* (Developer Portal > your app > Bot > Privileged Gateway Intents) and start the bot with `BACKUP_MEMBERS=1`. Backups made that way also save who had which role, and `/restore` gives the roles back. Without it, only the roles themselves are restored.

## Templates

Any file named `template_<name>.json` in this folder shows up as a choice. Restart the bot after adding one.

- Roles: `name`, `color` (hex), `hoist`, `mentionable`, `permissions` (discord.py permission names such as `kick_members`).
- Roles can also have `deny`: permissions blocked for that role in every channel (used by the `Muted` role). Unknown permission names are skipped with a warning in the console.
- Roles are created top to bottom, so the first role in the file ends up highest in the role list.
- Categories: `name`, optional `private_to` (list of role names), optional `writers` (roles that can still post in `read_only` channels), and `channels`. Channels inherit the category's `private_to` and `writers` unless they set their own.
- Channels: `name`, `type` (`text` default, `announcement`, `voice`, `stage`, `forum`), optional `topic`, `read_only`, `private_to`, and `user_limit` for voice channels.
- Announcement and forum channels need Community enabled (Server Settings > Enable Community). Without it, the bot creates them as normal text channels instead.

## Notes

- Calls are paced to stay inside Discord's rate limits, so a big template takes a few seconds rather than being instant.
- Don't run this against a server you care about without trying it on a test server first.
