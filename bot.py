"""Discord server setup bot.

Run /setup in a server to instantly create roles, categories and channels
from a JSON template (template_*.json in this folder).

Needs the bot to have Manage Roles + Manage Channels (Administrator is easiest).
"""
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import discord
from discord import app_commands

HERE = Path(__file__).parent
DELAY = 0.35  # seconds between API calls, keeps us clear of rate limits


def load_templates() -> dict:
    out = {}
    for p in sorted(HERE.glob("template_*.json")):
        out[p.stem.removeprefix("template_")] = json.loads(p.read_text(encoding="utf-8"))
    return out


TEMPLATES = load_templates()


class SetupBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        # Optional: also back up which members had which roles (needs the Server Members Intent)
        if os.environ.get("BACKUP_MEMBERS") == "1":
            intents.members = True
        super().__init__(intents=intents)
        self.track_members = intents.members
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()


bot = SetupBot()


def parse_color(value):
    if not value:
        return discord.Colour.default()
    return discord.Colour(int(value.lstrip("#"), 16))


def build_overwrites(spec, guild, roles):
    """Turn private_to / read_only keys into permission overwrites."""
    private_to = spec.get("private_to")
    read_only = spec.get("read_only")
    writers = spec.get("writers", [])
    if not private_to and not read_only:
        return None
    ow = {}
    everyone = guild.default_role
    if private_to:
        ow[everyone] = discord.PermissionOverwrite(view_channel=False)
        for name in private_to:
            if name in roles:
                # In a read-only channel, viewers can look but not post (writers excepted)
                ow[roles[name]] = discord.PermissionOverwrite(
                    view_channel=True, send_messages=not read_only, connect=True
                )
    if read_only:
        base = ow.get(everyone, discord.PermissionOverwrite())
        base.send_messages = False
        base.add_reactions = True
        ow[everyone] = base
        for name in writers:
            if name in roles:
                po = ow.get(roles[name], discord.PermissionOverwrite())
                po.send_messages = True
                if private_to:
                    po.view_channel = True
                ow[roles[name]] = po
    return ow


async def wipe(guild: discord.Guild, keep_channel_id: int):
    me = guild.me
    stats = {"channels": 0, "roles": 0, "skipped_channels": [], "skipped_roles": []}
    for ch in list(guild.channels):
        if ch.id == keep_channel_id:
            continue
        try:
            await ch.delete(reason="Server setup bot: wipe")
            stats["channels"] += 1
        except discord.HTTPException:
            # e.g. the rules / updates channels Discord requires while Community is on
            stats["skipped_channels"].append(ch.name)
        await asyncio.sleep(DELAY)
    for role in list(guild.roles):
        if role.is_default():
            continue
        if role.managed or role >= me.top_role:
            stats["skipped_roles"].append(role.name)
            continue
        try:
            await role.delete(reason="Server setup bot: wipe")
            stats["roles"] += 1
        except discord.HTTPException:
            stats["skipped_roles"].append(role.name)
        await asyncio.sleep(DELAY)
    return stats


async def build(guild: discord.Guild, template: dict):
    roles = {}
    denies = {}  # role -> permission names denied in every channel (e.g. a Muted role)
    valid = discord.Permissions.VALID_FLAGS
    # New roles land just above @everyone, so creating top-to-bottom keeps the template's order
    for r in template.get("roles", []):
        wanted = r.get("permissions", [])
        unknown = [p for p in wanted if p not in valid]
        if unknown:
            print(f"[{r['name']}] skipping unknown permissions: {', '.join(unknown)}")
        perms = discord.Permissions(**{p: True for p in wanted if p in valid})
        role = await guild.create_role(
            name=r["name"],
            colour=parse_color(r.get("color")),
            hoist=r.get("hoist", False),
            mentionable=r.get("mentionable", False),
            permissions=perms,
            reason="Server setup bot",
        )
        roles[r["name"]] = role
        if r.get("deny"):
            denies[role] = [p for p in r["deny"] if p in valid]
        await asyncio.sleep(DELAY)

    def add_denies(ow):
        ow = dict(ow or {})
        for role, names in denies.items():
            po = ow.get(role, discord.PermissionOverwrite())
            for n in names:
                setattr(po, n, False)
            ow[role] = po
        return ow

    for cat_spec in template.get("categories", []):
        cat_ow = add_denies(build_overwrites(cat_spec, guild, roles))
        category = await guild.create_category(
            cat_spec["name"], overwrites=cat_ow or {}, reason="Server setup bot"
        )
        await asyncio.sleep(DELAY)

        for ch in cat_spec.get("channels", []):
            # Channels inherit the category's private_to / writers unless they set their own
            spec = dict(ch)
            for key in ("private_to", "writers"):
                if key not in spec and key in cat_spec:
                    spec[key] = cat_spec[key]
            ow = add_denies(build_overwrites(spec, guild, roles))
            kind = ch.get("type", "text")
            name = ch["name"]
            if kind == "voice":
                await guild.create_voice_channel(
                    name, category=category, overwrites=ow,
                    user_limit=ch.get("user_limit", 0), reason="Server setup bot",
                )
            elif kind == "stage":
                await guild.create_stage_channel(name, category=category, overwrites=ow, reason="Server setup bot")
            elif kind == "announcement":
                try:
                    await guild.create_text_channel(
                        name, category=category, overwrites=ow, topic=ch.get("topic"),
                        news=True, reason="Server setup bot",
                    )
                except discord.HTTPException:
                    # Community isn't enabled on this server, so fall back to a normal text channel
                    await guild.create_text_channel(
                        name, category=category, overwrites=ow, topic=ch.get("topic"), reason="Server setup bot"
                    )
            elif kind == "forum":
                try:
                    await guild.create_forum(name, category=category, overwrites=ow, topic=ch.get("topic"), reason="Server setup bot")
                except discord.HTTPException:
                    # Same fallback: forums need Community enabled
                    await guild.create_text_channel(
                        name, category=category, overwrites=ow, topic=ch.get("topic"), reason="Server setup bot"
                    )
            else:
                await guild.create_text_channel(
                    name, category=category, overwrites=ow, topic=ch.get("topic"), reason="Server setup bot"
                )
            await asyncio.sleep(DELAY)


class ConfirmWipe(discord.ui.View):
    def __init__(self, author_id: int):
        super().__init__(timeout=30)
        self.author_id = author_id
        self.confirmed = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.author_id

    @discord.ui.button(label="Yes, wipe it", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, _):
        self.confirmed = True
        await interaction.response.edit_message(content="Wiping and rebuilding...", view=None)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, _):
        self.confirmed = False
        await interaction.response.edit_message(content="Cancelled.", view=None)
        self.stop()


@bot.tree.command(name="setup", description="Build this server's roles, categories and channels from a template")
@app_commands.describe(template="Which template to use", wipe_first="Delete existing channels and roles first (asks to confirm)")
@app_commands.choices(template=[app_commands.Choice(name=n, value=n) for n in TEMPLATES])
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def setup(interaction: discord.Interaction, template: app_commands.Choice[str], wipe_first: bool = False):
    guild = interaction.guild
    stats = None
    backup_name = None
    perms = guild.me.guild_permissions
    if not (perms.administrator or (perms.manage_channels and perms.manage_roles)):
        await interaction.response.send_message("I need Manage Channels and Manage Roles (or Administrator).", ephemeral=True)
        return

    if wipe_first:
        view = ConfirmWipe(interaction.user.id)
        await interaction.response.send_message(
            "This deletes every channel (except this one) and every role below mine. Continue?",
            view=view, ephemeral=True,
        )
        await view.wait()
        if not view.confirmed:
            return
        backup_name = save_backup(await snapshot(guild)).name  # safety net before deleting anything
        stats = await wipe(guild, interaction.channel_id)
    else:
        await interaction.response.send_message("Building...", ephemeral=True)

    try:
        await build(guild, TEMPLATES[template.value])
    except discord.Forbidden:
        await interaction.followup.send("Missing permissions. Make sure my role is high enough in the role list.", ephemeral=True)
        return
    except discord.HTTPException as e:
        await interaction.followup.send(f"Discord rejected something: {e}", ephemeral=True)
        return
    msg = "Done! You can delete this channel if you don't need it."
    if backup_name:
        msg += f"\nYour old setup was backed up first ({backup_name}). Run /restore to bring it back."
    if stats:
        msg += f"\nDeleted {stats['roles']} old roles and {stats['channels']} old channels."
        if stats["skipped_roles"]:
            names = ", ".join(stats["skipped_roles"][:20])
            more = len(stats["skipped_roles"]) - 20
            msg += (f"\nCouldn't delete {len(stats['skipped_roles'])} roles (above my role, or managed by a bot/integration): "
                    f"{names}{f' and {more} more' if more > 0 else ''}. "
                    "Move my role to the top of the role list and run it again to clear the rest.")
        if stats["skipped_channels"]:
            msg += f"\nCouldn't delete these channels: {', '.join(stats['skipped_channels'][:20])}."
    await interaction.followup.send(msg, ephemeral=True)


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------
BACKUP_DIR = HERE / "backups"
RESTORE_REASON = "Server setup bot: restore"


def _overwrites_to_json(channel):
    out = []
    for target, po in channel.overwrites.items():
        allow, deny = po.pair()
        out.append({
            "type": "role" if isinstance(target, discord.Role) else "member",
            "id": target.id,
            "allow": allow.value,
            "deny": deny.value,
        })
    return out


def _channel_to_json(ch):
    d = {"name": ch.name, "overwrites": _overwrites_to_json(ch)}
    if ch.type == discord.ChannelType.voice:
        d.update(type="voice", user_limit=ch.user_limit, bitrate=ch.bitrate)
    elif ch.type == discord.ChannelType.stage_voice:
        d.update(type="stage")
    elif ch.type == discord.ChannelType.forum:
        d.update(type="forum", topic=ch.topic, nsfw=ch.nsfw)
    elif ch.type == discord.ChannelType.news:
        d.update(type="announcement", topic=ch.topic, nsfw=ch.nsfw)
    else:
        d.update(type="text", topic=getattr(ch, "topic", None), nsfw=getattr(ch, "nsfw", False),
                 slowmode_delay=getattr(ch, "slowmode_delay", 0))
    return d


async def snapshot(guild: discord.Guild) -> dict:
    """Capture roles, categories, channels and permission overwrites (and optionally member roles)."""
    roles = [
        {"id": r.id, "name": r.name, "color": r.colour.value, "hoist": r.hoist,
         "mentionable": r.mentionable, "permissions": r.permissions.value}
        for r in sorted(guild.roles, key=lambda r: r.position, reverse=True)  # top of the list first
        if not r.is_default() and not r.managed
    ]
    categories = [
        {"name": c.name, "overwrites": _overwrites_to_json(c),
         "channels": [_channel_to_json(ch) for ch in c.channels]}
        for c in guild.categories
    ]
    loose = sorted(
        (c for c in guild.channels if c.category is None and not isinstance(c, discord.CategoryChannel)),
        key=lambda c: (c.type == discord.ChannelType.voice, c.position),
    )
    data = {
        "version": 1,
        "guild_id": guild.id,
        "guild_name": guild.name,
        "created": datetime.now(timezone.utc).isoformat(),
        "roles": roles,
        "categories": categories,
        "uncategorized": [_channel_to_json(c) for c in loose],
    }
    if bot.track_members:
        await guild.chunk()
        data["members"] = {
            str(m.id): [r.id for r in m.roles if not r.is_default() and not r.managed]
            for m in guild.members
            if any(not r.is_default() and not r.managed for r in m.roles)
        }
    return data


def count_channels(data: dict) -> int:
    return sum(len(c["channels"]) for c in data.get("categories", [])) + len(data.get("uncategorized", []))


def save_backup(data: dict) -> Path:
    BACKUP_DIR.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = BACKUP_DIR / f"{data['guild_id']}-{stamp}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def list_backups(guild_id: int):
    """Newest first."""
    return sorted(BACKUP_DIR.glob(f"{guild_id}-*.json"), reverse=True)


def _siblings(guild, category):
    if category is not None:
        return category.channels
    return [c for c in guild.channels if c.category is None and not isinstance(c, discord.CategoryChannel)]


async def _create_channel(guild, spec, category, ow):
    kind = spec.get("type", "text")
    name = spec["name"]
    if kind == "voice":
        return await guild.create_voice_channel(
            name, category=category, overwrites=ow, user_limit=spec.get("user_limit") or 0,
            bitrate=min(spec.get("bitrate") or 64000, guild.bitrate_limit), reason=RESTORE_REASON,
        )
    if kind == "stage":
        try:
            return await guild.create_stage_channel(name, category=category, overwrites=ow, reason=RESTORE_REASON)
        except discord.HTTPException:
            return await guild.create_voice_channel(name, category=category, overwrites=ow, reason=RESTORE_REASON)
    kw = dict(category=category, overwrites=ow, topic=spec.get("topic"), nsfw=spec.get("nsfw", False),
              reason=RESTORE_REASON)
    if kind == "forum":
        try:
            return await guild.create_forum(name, **kw)
        except discord.HTTPException:
            pass  # forums need Community; fall back to a text channel
    elif kind == "announcement":
        try:
            return await guild.create_text_channel(name, news=True, **kw)
        except discord.HTTPException:
            pass
    return await guild.create_text_channel(name, slowmode_delay=spec.get("slowmode_delay") or 0, **kw)


async def restore(guild: discord.Guild, data: dict) -> dict:
    """Rebuild a snapshot. Anything that already exists (same role id, same category/channel name) is left alone."""
    stats = {"roles": 0, "categories": 0, "channels": 0, "members": 0}
    id_map = {}

    for r in data.get("roles", []):
        existing = guild.get_role(r["id"])
        if existing is not None and not existing.is_default():
            id_map[r["id"]] = existing
            continue
        id_map[r["id"]] = await guild.create_role(
            name=r["name"], colour=discord.Colour(r["color"]), hoist=r["hoist"],
            mentionable=r["mentionable"], permissions=discord.Permissions(r["permissions"]),
            reason=RESTORE_REASON,
        )
        stats["roles"] += 1
        await asyncio.sleep(DELAY)

    def decode(raw):
        ow = {}
        for o in raw:
            if o["type"] == "role":
                if o["id"] == data["guild_id"]:
                    target = guild.default_role
                else:
                    target = id_map.get(o["id"]) or guild.get_role(o["id"])
            else:
                target = guild.get_member(o["id"])
            if target is not None:
                ow[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(o["allow"]), discord.Permissions(o["deny"])
                )
        return ow

    async def add_channels(specs, category):
        for spec in specs:
            if any(x.name == spec["name"] for x in _siblings(guild, category)):
                continue
            await _create_channel(guild, spec, category, decode(spec["overwrites"]))
            stats["channels"] += 1
            await asyncio.sleep(DELAY)

    for c in data.get("categories", []):
        category = discord.utils.get(guild.categories, name=c["name"])
        if category is None:
            category = await guild.create_category(c["name"], overwrites=decode(c["overwrites"]), reason=RESTORE_REASON)
            stats["categories"] += 1
            await asyncio.sleep(DELAY)
        await add_channels(c["channels"], category)
    await add_channels(data.get("uncategorized", []), None)

    for mid, rids in data.get("members", {}).items():
        try:
            member = guild.get_member(int(mid)) or await guild.fetch_member(int(mid))
        except discord.HTTPException:
            continue  # left the server
        roles = [id_map[x] for x in rids if x in id_map and id_map[x] not in member.roles]
        if roles:
            try:
                await member.add_roles(*roles, reason=RESTORE_REASON)
                stats["members"] += 1
            except discord.HTTPException:
                pass
            await asyncio.sleep(DELAY)
    return stats


async def reply(interaction: discord.Interaction, msg: str):
    """Follow up privately; if the 15 minute interaction window has passed, post in the channel instead."""
    try:
        await interaction.followup.send(msg, ephemeral=True)
    except discord.HTTPException:
        if interaction.channel:
            await interaction.channel.send(msg)


@bot.tree.command(name="backup", description="Save a snapshot of this server's roles and channels")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def backup_cmd(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    data = await snapshot(interaction.guild)
    path = save_backup(data)
    note = "" if "members" in data else "\nMember role assignments were not saved (see BACKUP_MEMBERS in the README)."
    await interaction.followup.send(
        f"Saved {path.name}: {len(data['roles'])} roles, {count_channels(data)} channels. "
        f"Use /restore to bring it back.{note}", ephemeral=True,
    )


@bot.tree.command(name="restore", description="Bring back a saved backup of this server's roles and channels")
@app_commands.describe(backup="Which backup to restore (defaults to the newest)",
                       wipe_first="Delete the current channels and roles first (asks to confirm)")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def restore_cmd(interaction: discord.Interaction, backup: Optional[str] = None, wipe_first: bool = False):
    guild = interaction.guild
    perms = guild.me.guild_permissions
    if not (perms.administrator or (perms.manage_channels and perms.manage_roles)):
        await interaction.response.send_message("I need Manage Channels and Manage Roles (or Administrator).", ephemeral=True)
        return

    files = list_backups(guild.id)
    path = (BACKUP_DIR / Path(backup).name) if backup else (files[0] if files else None)
    if path is None or not path.exists() or path not in files:
        await interaction.response.send_message("I don't have a backup for this server yet. Run /backup first.", ephemeral=True)
        return
    data = json.loads(path.read_text(encoding="utf-8"))

    wipe_stats = None
    if wipe_first:
        view = ConfirmWipe(interaction.user.id)
        await interaction.response.send_message(
            "This deletes every channel (except this one) and every role below mine, then restores "
            f"{path.name}. I'll back up the current setup first. Continue?",
            view=view, ephemeral=True,
        )
        await view.wait()
        if not view.confirmed:
            return
        save_backup(await snapshot(guild))
        wipe_stats = await wipe(guild, interaction.channel_id)
    else:
        await interaction.response.send_message("Restoring...", ephemeral=True)

    try:
        stats = await restore(guild, data)
    except discord.Forbidden:
        await reply(interaction, "Missing permissions. Make sure my role is high enough in the role list.")
        return
    except discord.HTTPException as e:
        await reply(interaction, f"Discord rejected something: {e}")
        return

    msg = (f"Restored from {path.name}: {stats['roles']} roles, {stats['categories']} categories, "
           f"{stats['channels']} channels. Anything that already existed was left alone.")
    if "members" in data:
        msg += f"\nRe-added roles to {stats['members']} members."
    else:
        msg += "\nThis backup has no member role assignments, so members will need their roles given again."
    if wipe_stats and wipe_stats["skipped_roles"]:
        msg += f"\nCouldn't delete {len(wipe_stats['skipped_roles'])} old roles (above my role or managed by an integration)."
    await reply(interaction, msg)


@restore_cmd.autocomplete("backup")
async def backup_autocomplete(interaction: discord.Interaction, current: str):
    out = []
    for p in list_backups(interaction.guild_id)[:25]:
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            when = datetime.strptime(p.stem.split("-", 1)[1], "%Y%m%d-%H%M%S").strftime("%d %b %Y %H:%M UTC")
        except (ValueError, OSError):
            continue
        label = f"{when} | {len(d.get('roles', []))} roles, {count_channels(d)} channels"
        if current.lower() in label.lower():
            out.append(app_commands.Choice(name=label, value=p.name))
    return out


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} | templates: {', '.join(TEMPLATES)}")


if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set the DISCORD_TOKEN environment variable first.")
    bot.run(token)
