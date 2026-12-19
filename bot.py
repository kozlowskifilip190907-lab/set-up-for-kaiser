"""Discord server setup bot.

Run /setup in a server to instantly create roles, categories and channels
from a JSON template (template_*.json in this folder).

Needs the bot to have Manage Roles + Manage Channels (Administrator is easiest).
"""
import asyncio
import json
import os
from pathlib import Path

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
        super().__init__(intents=discord.Intents.default())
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
    for ch in list(guild.channels):
        if ch.id == keep_channel_id:
            continue
        try:
            await ch.delete(reason="Server setup bot: wipe")
        except discord.HTTPException:
            pass
        await asyncio.sleep(DELAY)
    for role in list(guild.roles):
        if role.is_default() or role.managed or role >= me.top_role:
            continue
        try:
            await role.delete(reason="Server setup bot: wipe")
        except discord.HTTPException:
            pass
        await asyncio.sleep(DELAY)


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
        await wipe(guild, interaction.channel_id)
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
    await interaction.followup.send("Done! You can delete this channel if you don't need it.", ephemeral=True)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} | templates: {', '.join(TEMPLATES)}")


if __name__ == "__main__":
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set the DISCORD_TOKEN environment variable first.")
    bot.run(token)
