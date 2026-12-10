import asyncio
from datetime import datetime, timezone
import json
import os
import random
import re
import threading
import time
import discord
from discord.ext import commands
from flask import Flask

# --- CONFIGURAZIONE ---
TOKEN = os.getenv("DISCORD_TOKEN") or os.getenv("TOKEN") or "INSERISCI_QUI_IL_TUO_TOKEN"
RUOLO_JOIN_ID = 1575567518863728793               # Ruolo dato in automatico all'ingresso
RUOLO_PREMIO_ID = 123456789012345678                # Ruolo base (es. 2 inviti, opzionale)
RUOLO_5_INVITI_ID = 1580697841767161916             # Ruolo a 5 inviti validi
RUOLO_20_INVITI_ID = 1580697870070325278            # Ruolo a 20 inviti validi
RUOLO_50_INVITI_ID = 1580697896280653905            # Ruolo a 50 inviti validi
RUOLO_GIVEAWAY_WINNER_ID = 1580584601527525406      # Ruolo dato al vincitore del giveaway

CANALE_LOG_ID = 1580693528366026773               # ID del canale log degli inviti, entrate e alt kick
CANALE_CMD_ID = 1580693031449919528               # ID del canale dove usare !invites

CATEGORIA_REDEEM_ID = 1580694891909091419           # Categoria ticket REDEEM BOTS
CATEGORIA_SUPPORT_ID = 1580694946782912693          # Categoria ticket SUPPORT
CATEGORIA_SHOP_ID = 1580695003540226048             # Categoria ticket PURCHASE (SHOP)

RUOLO_STAFF_ID = 1575567840591741029                # Ruolo staff taggato quando viene aperto un ticket

CANALE_REACTION_ROLE_ID = 1579454332716458056     # Canale dove reagire con ❌
RUOLO_REACTION_X_ID = 1579479165361459261         # Ruolo dato all'autore del messaggio se reagisci con ❌

INVITI_RICHIESTI = 2
BOT_PER_RICHIESTA = 3
DATA_FILE = "invites.json"

# --- ANTI-ALT CONFIG ---
ALT_KICK_ENABLED = True
MIN_ACCOUNT_AGE_DAYS = 7                          # Kicka account creati da meno di X giorni
SAME_INVITER_WINDOW_SECONDS = 300                   # Finestra in secondi (es. 300s = 5 min)
MAX_SAME_INVITER_IN_WINDOW = 2                    # Se lo stesso inviter porta più di X utenti nella finestra, kicka i successivi
# ----------------------

app = Flask("")
file_lock = threading.Lock()


@app.route("/")
def home():
    return "BOT 2 INVITES = 3 BOTS ATTIVO!"


def run():
    app.run(host="0.0.0.0", port=8080)


def keep_alive():
    threading.Thread(target=run, daemon=True).start()


def load_data():
    default_payload = {
        "user_invites": {},
        "invited_by_map": {},
        "redeemed_bots": {},
        "purchased_bots": {},
        "ticket_owners": {},
        "shop_items": [],
        "giveaways": {},
    }
    if not os.path.exists(DATA_FILE):
        return default_payload
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        saved_shop = raw.get("shop_items")
        if not isinstance(saved_shop, list):
            saved_shop = []
        saved_giveaways = raw.get("giveaways")
        if not isinstance(saved_giveaways, dict):
            saved_giveaways = {}
        return {
            "user_invites": {int(k): int(v) for k, v in raw.get("user_invites", {}).items()},
            "invited_by_map": {int(k): int(v) for k, v in raw.get("invited_by_map", {}).items()},
            "redeemed_bots": {int(k): int(v) for k, v in raw.get("redeemed_bots", {}).items()},
            "purchased_bots": {int(k): int(v) for k, v in raw.get("purchased_bots", {}).items()},
            "ticket_owners": {int(k): int(v) for k, v in raw.get("ticket_owners", {}).items()},
            "shop_items": saved_shop,
            "giveaways": saved_giveaways,
        }
    except (json.JSONDecodeError, OSError, ValueError):
        return default_payload


def save_data():
    payload = {
        "user_invites": {str(k): v for k, v in user_invites.items()},
        "invited_by_map": {str(k): v for k, v in invited_by_map.items()},
        "redeemed_bots": {str(k): v for k, v in redeemed_bots.items()},
        "purchased_bots": {str(k): v for k, v in purchased_bots.items()},
        "ticket_owners": {str(k): v for k, v in ticket_owners.items()},
        "shop_items": shop_items,
        "giveaways": giveaways,
    }
    with file_lock:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)


def upsert_shop_item(name: str, price: str, description: str = ""):
    clean_name = name.strip().upper()
    clean_price = price.strip().upper()
    clean_desc = description.strip().upper()
    for item in shop_items:
        if item["name"].upper() == clean_name:
            item["price"] = clean_price
            item["description"] = clean_desc
            save_data()
            return "UPDATED"
    shop_items.append({"name": clean_name, "price": clean_price, "description": clean_desc})
    save_data()
    return "ADDED"


intents = discord.Intents.default()
intents.members = True
intents.invites = True
intents.message_content = True
intents.reactions = True

bot = commands.Bot(command_prefix="!", case_insensitive=True, intents=intents)

data = load_data()
invites_cache = {}
user_invites = data["user_invites"]
invited_by_map = data["invited_by_map"]
redeemed_bots = data["redeemed_bots"]
purchased_bots = data["purchased_bots"]
ticket_owners = data["ticket_owners"]
shop_items = data["shop_items"]
giveaways = data["giveaways"]
recent_joins_by_inviter = {}
scheduled_giveaway_tasks = set()


def parse_duration(raw: str) -> int | None:
    cleaned = raw.strip().lower()
    match = re.fullmatch(r"(\d+)\s*([smhd]?)", cleaned)
    if not match:
        return None
    val = int(match.group(1))
    unit = match.group(2) or "m"
    if val <= 0:
        return None
    multipliers = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return val * multipliers[unit]


def get_alt_reason(member: discord.Member, inviter: discord.User | discord.Member | None) -> str | None:
    if not ALT_KICK_ENABLED:
        return None

    now_dt = datetime.now(timezone.utc)
    age_days = (now_dt - member.created_at).total_seconds() / 86400
    if age_days < MIN_ACCOUNT_AGE_DAYS:
        return f"NEW ACCOUNT ({age_days:.1f}D < {MIN_ACCOUNT_AGE_DAYS}D)"

    if inviter is not None:
        now_ts = time.time()
        timestamps = recent_joins_by_inviter.get(inviter.id, [])
        timestamps = [t for t in timestamps if now_ts - t <= SAME_INVITER_WINDOW_SECONDS]
        timestamps.append(now_ts)
        recent_joins_by_inviter[inviter.id] = timestamps

        if len(timestamps) > MAX_SAME_INVITER_IN_WINDOW:
            return f"RAPID INVITES BY SAME INVITER ({len(timestamps)} IN {SAME_INVITER_WINDOW_SECONDS}S)"

    return None


def build_invites_embed(target: discord.User | discord.Member) -> discord.Embed:
    valid_count = user_invites.get(target.id, 0)
    redeemed_count = redeemed_bots.get(target.id, 0)
    purchased_count = purchased_bots.get(target.id, 0)
    available_from_invites = max(
        0, (valid_count // INVITI_RICHIESTI) * BOT_PER_RICHIESTA - redeemed_count
    )

    return discord.Embed(
        description=(
            f"### 📨 • INVITES\n\n"
            f"👤 USER: {target.mention}\n"
            f"✅ VALID INVITES: **{valid_count}**\n"
            f"🤖 REDEEMED: **{redeemed_count}**\n"
            f"🎁 AVAILABLE FROM INVITES: **{available_from_invites}**\n"
            f"💳 PURCHASED BOTS: **{purchased_count}**"
        ),
        color=0x2B2D31,
    )


def build_shop_embed() -> discord.Embed:
    if not shop_items:
        items_text = "🛒 NO ITEMS CONFIGURED YET.\n⚙️ CLICK **CONFIGURE SHOP** BELOW TO ADD ITEMS."
        footer_text = ""
    else:
        lines = []
        for item in shop_items:
            desc = item.get("description", "").upper()
            entry = f"🤖 **• {item['name'].upper()}** — 💰 `{item['price'].upper()}`"
            if desc:
                entry += f"\n📝 {desc}"
            lines.append(entry)
        items_text = "\n\n".join(lines)
        footer_text = "\n\n🎟️ CHOOSE AN ITEM BELOW TO OPEN A PURCHASE TICKET"

    return discord.Embed(
        description=(
            f"### 🛒 • SHOP\n\n"
            f"{items_text}"
            f"{footer_text}"
        ),
        color=0x2B2D31,
    )


def build_giveaway_embed(gw: dict, ended: bool = False, winner_mentions: list[str] | None = None) -> discord.Embed:
    prize = gw["prize"].upper()
    winners_count = int(gw["winners"])
    end_ts = int(gw["end_ts"])
    entries_count = len(gw.get("entries", []))

    if not ended:
        return discord.Embed(
            description=(
                f"### 🎉 • GIVEAWAY\n\n"
                f"🎁 PRIZE: **{prize}**\n"
                f"🏆 WINNERS: **{winners_count}**\n"
                f"👥 ENTRIES: **{entries_count}**\n"
                f"⏳ ENDS: <t:{end_ts}:R> (<t:{end_ts}:f>)\n\n"
                f"✨ CLICK THE BUTTON BELOW TO ENTER"
            ),
            color=0x2B2D31,
        )

    winners_str = ", ".join(winner_mentions) if winner_mentions else "❌ NO VALID ENTRIES"
    return discord.Embed(
        description=(
            f"### 🏁 • GIVEAWAY ENDED\n\n"
            f"🎁 PRIZE: **{prize}**\n"
            f"🏆 WINNERS: {winners_str}\n"
            f"👥 TOTAL ENTRIES: **{entries_count}**"
        ),
        color=0x2B2D31,
    )


async def apply_join_role(member: discord.Member):
    ruolo_join = member.guild.get_role(RUOLO_JOIN_ID)
    if ruolo_join and ruolo_join not in member.roles:
        try:
            await member.add_roles(ruolo_join)
        except discord.Forbidden:
            pass


async def sync_roles(guild: discord.Guild, inviter_id: int, valid_count: int):
    membro = guild.get_member(inviter_id)
    if not membro:
        return

    milestone_roles = [
        (INVITI_RICHIESTI, RUOLO_PREMIO_ID),
        (5, RUOLO_5_INVITI_ID),
        (20, RUOLO_20_INVITI_ID),
        (50, RUOLO_50_INVITI_ID),
    ]

    for soglia, ruolo_id in milestone_roles:
        ruolo = guild.get_role(ruolo_id)
        if not ruolo:
            continue
        try:
            if valid_count >= soglia and ruolo not in membro.roles:
                await membro.add_roles(ruolo)
            elif valid_count < soglia and ruolo in membro.roles:
                await membro.remove_roles(ruolo)
        except discord.Forbidden:
            pass


async def create_user_ticket(
    interaction: discord.Interaction,
    prefix: str,
    title: str,
    extra_lines: list[str],
    category_id: int | None = None,
):
    guild = interaction.guild
    user = interaction.user
    channel_name = f"ticket-{prefix}-{user.name}".lower()[:90]

    existing = discord.utils.get(guild.text_channels, name=channel_name)
    if existing:
        await interaction.response.send_message(
            f"⚠️ YOU ALREADY HAVE AN OPEN TICKET: {existing.mention}",
            ephemeral=True,
        )
        return

    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        user: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        ),
        guild.me: discord.PermissionOverwrite(
            view_channel=True, send_messages=True, manage_channels=True
        ),
    }

    staff_role = guild.get_role(RUOLO_STAFF_ID) if RUOLO_STAFF_ID else None
    if staff_role:
        overwrites[staff_role] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True, read_message_history=True
        )

    category = guild.get_channel(category_id) if category_id else None
    if not isinstance(category, discord.CategoryChannel):
        category = None

    ticket_channel = await guild.create_text_channel(
        name=channel_name,
        overwrites=overwrites,
        category=category,
    )

    ticket_owners[ticket_channel.id] = user.id
    save_data()

    body = "\n".join(extra_lines)
    embed = discord.Embed(
        description=(
            f"### 🎫 • {title}\n\n"
            f"{body}\n\n"
            f"💬 STAFF WILL ASSIST YOU SHORTLY."
        ),
        color=0x2B2D31,
    )

    mention_parts = [user.mention]
    if RUOLO_STAFF_ID:
        mention_parts.append(f"<@&{RUOLO_STAFF_ID}>")

    await ticket_channel.send(
        content=" ".join(mention_parts),
        embed=embed,
        view=CloseTicketView(),
        allowed_mentions=discord.AllowedMentions(users=True, roles=True),
    )
    await interaction.response.send_message(
        f"✅ TICKET CREATED: {ticket_channel.mention}",
        ephemeral=True,
    )


# --- SISTEMA GIVEAWAY ---

async def finish_giveaway(msg_id_str: str):
    gw = giveaways.get(msg_id_str)
    if not gw or gw.get("ended"):
        return

    gw["ended"] = True
    save_data()

    guild = bot.get_guild(int(gw["guild_id"]))
    if not guild:
        return

    channel = guild.get_channel(int(gw["channel_id"]))
    if not isinstance(channel, discord.TextChannel):
        return

    valid_members = []
    for uid in gw.get("entries", []):
        m = guild.get_member(int(uid))
        if m and not m.bot:
            valid_members.append(m)

    winners_count = min(int(gw["winners"]), len(valid_members))
    winners = random.sample(valid_members, winners_count) if winners_count > 0 else []

    winner_role = guild.get_role(RUOLO_GIVEAWAY_WINNER_ID)
    for w in winners:
        if winner_role and winner_role not in w.roles:
            try:
                await w.add_roles(winner_role)
            except discord.Forbidden:
                pass

    winner_mentions = [w.mention for w in winners]

    try:
        msg = await channel.fetch_message(int(msg_id_str))
        await msg.edit(
            embed=build_giveaway_embed(gw, ended=True, winner_mentions=winner_mentions),
            view=GiveawayEndedView(),
        )
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass

    if winners:
        await channel.send(
            f"🎉 CONGRATULATIONS {', '.join(winner_mentions)}! YOU WON **{gw['prize'].upper()}**! 🏆",
            allowed_mentions=discord.AllowedMentions(users=True),
        )
    else:
        await channel.send(f"😔 GIVEAWAY FOR **{gw['prize'].upper()}** ENDED WITH NO VALID ENTRIES.")


async def giveaway_timer(msg_id_str: str):
    if msg_id_str in scheduled_giveaway_tasks:
        return
    scheduled_giveaway_tasks.add(msg_id_str)
    try:
        gw = giveaways.get(msg_id_str)
        if not gw or gw.get("ended"):
            return
        remaining = int(gw["end_ts"]) - int(time.time())
        if remaining > 0:
            await asyncio.sleep(remaining)
        await finish_giveaway(msg_id_str)
    finally:
        scheduled_giveaway_tasks.discard(msg_id_str)


class GiveawayJoinView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="ENTER GIVEAWAY",
        emoji="🎉",
        style=discord.ButtonStyle.secondary,
        custom_id="giveaway_enter_btn",
    )
    async def enter_giveaway(self, interaction: discord.Interaction, button: discord.ui.Button):
        msg_id_str = str(interaction.message.id)
        gw = giveaways.get(msg_id_str)
        if not gw or gw.get("ended"):
            await interaction.response.send_message("🏁 THIS GIVEAWAY HAS ALREADY ENDED.", ephemeral=True)
            return

        entries = gw.setdefault("entries", [])
        uid = interaction.user.id
        if uid in entries:
            entries.remove(uid)
            save_data()
            await interaction.message.edit(embed=build_giveaway_embed(gw, ended=False), view=self)
            await interaction.response.send_message("👋 YOU LEFT THE GIVEAWAY.", ephemeral=True)
            return

        entries.append(uid)
        save_data()
        await interaction.message.edit(embed=build_giveaway_embed(gw, ended=False), view=self)
        await interaction.response.send_message("🎉 YOU ENTERED THE GIVEAWAY!", ephemeral=True)


class GiveawayEndedView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="GIVEAWAY ENDED",
        emoji="🏁",
        style=discord.ButtonStyle.secondary,
        disabled=True,
        custom_id="giveaway_ended_btn",
    )
    async def ended_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        pass


class GiveawayConfigModal(discord.ui.Modal, title="🎉 CONFIGURE GIVEAWAY"):
    prize_input = discord.ui.TextInput(
        label="PRIZE",
        placeholder="EX: 3 BOTS",
        required=True,
        max_length=100,
    )
    duration_input = discord.ui.TextInput(
        label="DURATION (30S, 10M, 2H, 1D)",
        placeholder="EX: 1H",
        required=True,
        max_length=15,
    )
    winners_input = discord.ui.TextInput(
        label="NUMBER OF WINNERS",
        placeholder="EX: 1",
        default="1",
        required=True,
        max_length=3,
    )
    channel_input = discord.ui.TextInput(
        label="CHANNEL ID (LEAVE EMPTY FOR CURRENT)",
        placeholder="OPTIONAL CHANNEL ID",
        required=False,
        max_length=25,
    )

    async def on_submit(self, interaction: discord.Interaction):
        seconds = parse_duration(str(self.duration_input.value))
        if seconds is None:
            await interaction.response.send_message(
                "❌ INVALID DURATION. USE FORMAT LIKE `30S`, `10M`, `2H`, `1D`.",
                ephemeral=True,
            )
            return

        try:
            winners_count = int(str(self.winners_input.value).strip())
            if winners_count < 1 or winners_count > 50:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "❌ WINNERS MUST BE A NUMBER BETWEEN 1 AND 50.",
                ephemeral=True,
            )
            return

        target_channel = interaction.channel
        raw_ch = str(self.channel_input.value).strip()
        if raw_ch:
            if not raw_ch.isdigit():
                await interaction.response.send_message("❌ INVALID CHANNEL ID.", ephemeral=True)
                return
            ch = interaction.guild.get_channel(int(raw_ch))
            if not isinstance(ch, discord.TextChannel):
                await interaction.response.send_message("❌ TEXT CHANNEL NOT FOUND.", ephemeral=True)
                return
            target_channel = ch

        end_ts = int(time.time()) + seconds
        gw_data = {
            "guild_id": interaction.guild.id,
            "channel_id": target_channel.id,
            "prize": str(self.prize_input.value).strip().upper(),
            "winners": winners_count,
            "end_ts": end_ts,
            "entries": [],
            "ended": False,
        }

        msg = await target_channel.send(
            embed=build_giveaway_embed(gw_data, ended=False),
            view=GiveawayJoinView(),
        )

        msg_id_str = str(msg.id)
        giveaways[msg_id_str] = gw_data
        save_data()
        asyncio.create_task(giveaway_timer(msg_id_str))

        await interaction.response.send_message(
            f"🎉 GIVEAWAY STARTED IN {target_channel.mention}!",
            ephemeral=True,
        )


class GiveawaySetupView(discord.ui.View):
    def __init__(self, author_id: int):
        super().__init__(timeout=300)
        self.author_id = author_id

    @discord.ui.button(
        label="CONFIGURE & START",
        emoji="⚙️",
        style=discord.ButtonStyle.success,
        custom_id="open_giveaway_modal_btn",
    )
    async def open_modal(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.author_id and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("⛔ ONLY ADMINS CAN CONFIGURE THIS.", ephemeral=True)
            return
        await interaction.response.send_modal(GiveawayConfigModal())


# --- MENU A TENDINA UTENTE PER !INVITES ---

class InviteUserSelect(discord.ui.UserSelect):
    def __init__(self):
        super().__init__(
            placeholder="👤 USER",
            min_values=1,
            max_values=1,
            custom_id="invites_user_select",
        )

    async def callback(self, interaction: discord.Interaction):
        if interaction.channel_id != CANALE_CMD_ID:
            await interaction.response.send_message(
                f"⚠️ THIS COMMAND CAN ONLY BE USED IN <#{CANALE_CMD_ID}>.",
                ephemeral=True,
            )
            return

        selected_user = self.values[0]
        embed = build_invites_embed(selected_user)
        await interaction.response.edit_message(embed=embed, view=InviteLookupView())


class InviteLookupView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(InviteUserSelect())


# --- SISTEMA SHOP + CONFIGURAZIONE DA TASTO ---

class ShopAddItemModal(discord.ui.Modal, title="🛒 ADD / UPDATE SHOP ITEM"):
    item_name_input = discord.ui.TextInput(
        label="ITEM NAME",
        placeholder="EX: 3 BOTS",
        required=True,
        max_length=80,
    )
    item_price_input = discord.ui.TextInput(
        label="PRICE",
        placeholder="EX: 2.50 EUR",
        required=True,
        max_length=40,
    )
    item_desc_input = discord.ui.TextInput(
        label="DESCRIPTION (OPTIONAL)",
        placeholder="EX: FAST DELIVERY",
        required=False,
        max_length=100,
    )

    def __init__(self, panel_message: discord.Message | None = None):
        super().__init__()
        self.panel_message = panel_message

    async def on_submit(self, interaction: discord.Interaction):
        status = upsert_shop_item(
            str(self.item_name_input.value),
            str(self.item_price_input.value),
            str(self.item_desc_input.value),
        )
        msg = self.panel_message or interaction.message
        if msg:
            try:
                await msg.edit(embed=build_shop_embed(), view=ShopPanelView())
            except discord.HTTPException:
                pass
        await interaction.response.send_message(
            f"✅ ITEM {status}: **{str(self.item_name_input.value).strip().upper()}** — 💰 `{str(self.item_price_input.value).strip().upper()}`",
            ephemeral=True,
        )


class ShopRemoveItemModal(discord.ui.Modal, title="🗑️ REMOVE / CLEAR SHOP"):
    target_input = discord.ui.TextInput(
        label="ITEM NAME OR TYPE CLEAR",
        placeholder="EX: 3 BOTS  OR  CLEAR",
        required=True,
        max_length=80,
    )

    def __init__(self, panel_message: discord.Message | None = None):
        super().__init__()
        self.panel_message = panel_message

    async def on_submit(self, interaction: discord.Interaction):
        val = str(self.target_input.value).strip().upper()
        msg = self.panel_message or interaction.message

        if val == "CLEAR":
            shop_items.clear()
            save_data()
            if msg:
                try:
                    await msg.edit(embed=build_shop_embed(), view=ShopPanelView())
                except discord.HTTPException:
                    pass
            await interaction.response.send_message("🧹 SHOP CLEARED.", ephemeral=True)
            return

        before = len(shop_items)
        shop_items[:] = [i for i in shop_items if i["name"].upper() != val]
        if len(shop_items) == before:
            await interaction.response.send_message(f"❌ ITEM NOT FOUND: **{val}**", ephemeral=True)
            return

        save_data()
        if msg:
            try:
                await msg.edit(embed=build_shop_embed(), view=ShopPanelView())
            except discord.HTTPException:
                pass
        await interaction.response.send_message(f"🗑️ REMOVED ITEM: **{val}**", ephemeral=True)


class ShopConfigActionsView(discord.ui.View):
    def __init__(self, panel_message: discord.Message):
        super().__init__(timeout=180)
        self.panel_message = panel_message

    @discord.ui.button(
        label="ADD / EDIT ITEM",
        emoji="➕",
        style=discord.ButtonStyle.success,
    )
    async def add_edit_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ShopAddItemModal(panel_message=self.panel_message))

    @discord.ui.button(
        label="REMOVE / CLEAR",
        emoji="🗑️",
        style=discord.ButtonStyle.danger,
    )
    async def remove_clear_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ShopRemoveItemModal(panel_message=self.panel_message))


class ShopSelect(discord.ui.Select):
    def __init__(self):
        options = []
        for idx, item in enumerate(shop_items[:25]):
            desc = item.get("description", "").upper() or "OPEN PURCHASE TICKET"
            options.append(
                discord.SelectOption(
                    label=f"{item['name'].upper()} - {item['price'].upper()}"[:100],
                    emoji="🛍️",
                    description=desc[:100],
                    value=str(idx),
                )
            )
        if not options:
            options.append(
                discord.SelectOption(
                    label="NO ITEMS AVAILABLE",
                    emoji="🛒",
                    description="SHOP NOT CONFIGURED YET",
                    value="none",
                )
            )

        super().__init__(
            placeholder="🛒 CHOOSE AN ITEM TO BUY",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="shop_select_menu",
        )

    async def callback(self, interaction: discord.Interaction):
        val = self.values[0]
        if val == "none":
            await interaction.response.send_message("🛒 NO SHOP ITEMS CONFIGURED.", ephemeral=True)
            return

        idx = int(val)
        if idx < 0 or idx >= len(shop_items):
            await interaction.response.send_message("❌ ITEM NOT FOUND. REOPEN !SHOP.", ephemeral=True)
            return

        item = shop_items[idx]
        await create_user_ticket(
            interaction=interaction,
            prefix="shop",
            title="PURCHASE",
            extra_lines=[
                f"👤 USER: {interaction.user.mention}",
                f"🤖 ITEM: **{item['name'].upper()}**",
                f"💰 PRICE: **{item['price'].upper()}**",
            ],
            category_id=CATEGORIA_SHOP_ID,
        )


class ShopPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ShopSelect())

    @discord.ui.button(
        label="CONFIGURE SHOP",
        emoji="⚙️",
        style=discord.ButtonStyle.secondary,
        custom_id="shop_configure_btn",
    )
    async def configure_shop(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("⛔ ONLY ADMINS CAN CONFIGURE THE SHOP.", ephemeral=True)
            return
        await interaction.response.send_message(
            "⚙️ **SHOP CONFIGURATION** — CHOOSE AN ACTION:",
            view=ShopConfigActionsView(panel_message=interaction.message),
            ephemeral=True,
        )


# --- SISTEMA TICKET (MENU A TENDINA IN MAIUSCOLO) ---

class CloseTicketView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="CLOSE TICKET",
        emoji="🔒",
        style=discord.ButtonStyle.danger,
        custom_id="close_ticket_btn",
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        ticket_owners.pop(interaction.channel.id, None)
        save_data()
        await interaction.response.send_message("🔒 CLOSING TICKET...", ephemeral=True)
        await interaction.channel.delete()


class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(
                label="REDEEM BOTS",
                emoji="🤖",
                description="USE YOUR INVITES TO REDEEM BOTS",
                value="redeem_bots",
            ),
            discord.SelectOption(
                label="SUPPORT",
                emoji="🛠️",
                description="ASK A QUESTION OR GET HELP",
                value="support",
            ),
        ]
        super().__init__(
            placeholder="🎫 CHOOSE AN OPTION",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="ticket_select_menu",
        )

    async def callback(self, interaction: discord.Interaction):
        user = interaction.user
        scelta = self.values[0]
        valid_count = user_invites.get(user.id, 0)

        if scelta == "redeem_bots" and valid_count < INVITI_RICHIESTI:
            await interaction.response.send_message(
                f"⚠️ YOU NEED AT LEAST **{INVITI_RICHIESTI} VALID INVITES** TO REDEEM BOTS. "
                f"YOUR CURRENT VALID INVITES: **{valid_count}**.",
                ephemeral=True,
            )
            return

        if scelta == "redeem_bots":
            prefix = "redeem"
            titolo = "REDEEM BOTS"
            target_category = CATEGORIA_REDEEM_ID
        else:
            prefix = "support"
            titolo = "SUPPORT"
            target_category = CATEGORIA_SUPPORT_ID

        await create_user_ticket(
            interaction=interaction,
            prefix=prefix,
            title=titolo,
            extra_lines=[
                f"👤 USER: {user.mention}",
                f"📨 VALID INVITES: **{valid_count}**",
            ],
            category_id=target_category,
        )


class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())


# --- EVENTI BOT ---

@bot.event
async def on_ready():
    bot.add_view(TicketPanelView())
    bot.add_view(CloseTicketView())
    bot.add_view(ShopPanelView())
    bot.add_view(GiveawayJoinView())
    bot.add_view(GiveawayEndedView())

    for msg_id_str, gw in list(giveaways.items()):
        if not gw.get("ended"):
            asyncio.create_task(giveaway_timer(msg_id_str))

    print(f"BOT CONNESSO COME {bot.user.name}")
    await bot.change_presence(activity=discord.Game(name="🤖 2 INVITES = 3 BOTS!"))
    for guild in bot.guilds:
        try:
            invites_cache[guild.id] = await guild.invites()
        except discord.Forbidden:
            print(f"PERMESSI MANCANTI PER LEGGERE GLI INVITI IN: {guild.name}")


@bot.event
async def on_invite_create(invite):
    invites_cache[invite.guild.id] = await invite.guild.invites()


@bot.event
async def on_invite_delete(invite):
    invites_cache[invite.guild.id] = await invite.guild.invites()


@bot.event
async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
    if payload.channel_id != CANALE_REACTION_ROLE_ID:
        return
    if payload.guild_id is None:
        return
    if str(payload.emoji) != "❌":
        return

    guild = bot.get_guild(payload.guild_id)
    if not guild:
        return

    reactor = guild.get_member(payload.user_id)
    if not reactor or reactor.bot:
        return

    if not (reactor.guild_permissions.administrator or reactor.guild_permissions.manage_roles):
        return

    channel = guild.get_channel(payload.channel_id)
    if not isinstance(channel, discord.TextChannel):
        return

    try:
        message = await channel.fetch_message(payload.message_id)
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        return

    if message.author.bot:
        return

    target_member = guild.get_member(message.author.id)
    if not target_member:
        return

    role = guild.get_role(RUOLO_REACTION_X_ID)
    if role and role not in target_member.roles:
        try:
            await target_member.add_roles(role)
        except discord.Forbidden:
            pass


@bot.event
async def on_member_join(member):
    if member.bot:
        return

    guild = member.guild
    invites_before = invites_cache.get(guild.id, [])
    try:
        invites_after = await guild.invites()
    except discord.Forbidden:
        invites_after = invites_before

    inviter = None
    for invite in invites_after:
        for old_invite in invites_before:
            if invite.code == old_invite.code and invite.uses > old_invite.uses:
                inviter = invite.inviter
                break
        if inviter:
            break

    invites_cache[guild.id] = invites_after

    alt_reason = get_alt_reason(member, inviter)
    if alt_reason:
        canale_log = guild.get_channel(CANALE_LOG_ID)
        inviter_display = inviter.mention if inviter else "UNKNOWN"
        try:
            await member.kick(reason=f"ALT ACCOUNT DETECTED: {alt_reason}")
            if canale_log:
                embed = discord.Embed(
                    description=(
                        f"### 🛡️ • ALT KICKED\n\n"
                        f"👤 MEMBER: `{member.name}`\n"
                        f"📨 INVITED BY: {inviter_display}\n"
                        f"⚠️ REASON: `{alt_reason}`"
                    ),
                    color=0x2B2D31,
                )
                await canale_log.send(embed=embed)
        except discord.Forbidden:
            if canale_log:
                await canale_log.send(
                    f"⚠️ MISSING KICK PERMISSION FOR ALT ACCOUNT `{member.name}` ({alt_reason})."
                )
        return

    await apply_join_role(member)

    canale_log = guild.get_channel(CANALE_LOG_ID)

    if not inviter or inviter.id == member.id:
        if canale_log:
            embed = discord.Embed(
                description=(
                    f"### 📥 • MEMBER JOINED\n\n"
                    f"👤 MEMBER: {member.mention} (`{member.name}`)\n"
                    f"📨 INVITED BY: `UNKNOWN`"
                ),
                color=0x2B2D31,
            )
            await canale_log.send(embed=embed)
        return

    if member.id not in invited_by_map:
        invited_by_map[member.id] = inviter.id
        user_invites[inviter.id] = user_invites.get(inviter.id, 0) + 1
        save_data()

    valid_count = user_invites.get(inviter.id, 0)
    await sync_roles(guild, inviter.id, valid_count)

    if canale_log:
        embed = discord.Embed(
            description=(
                f"### 📥 • MEMBER JOINED\n\n"
                f"👤 MEMBER: {member.mention} (`{member.name}`)\n"
                f"📨 INVITED BY: {inviter.mention}\n"
                f"✅ VALID INVITES: **{valid_count}**"
            ),
            color=0x2B2D31,
        )
        await canale_log.send(embed=embed)


@bot.event
async def on_member_remove(member):
    if member.bot:
        return

    guild = member.guild
    inviter_id = invited_by_map.pop(member.id, None)
    if inviter_id is None:
        return

    current = user_invites.get(inviter_id, 0)
    new_count = max(0, current - 1)
    user_invites[inviter_id] = new_count
    save_data()

    await sync_roles(guild, inviter_id, new_count)

    inviter = guild.get_member(inviter_id)
    inviter_display = inviter.mention if inviter else f"<@{inviter_id}>"

    canale_log = guild.get_channel(CANALE_LOG_ID)
    if canale_log:
        embed = discord.Embed(
            description=(
                f"### 📤 • MEMBER LEFT\n\n"
                f"👤 MEMBER: `{member.name}`\n"
                f"📨 INVITED BY: {inviter_display}\n"
                f"✅ VALID INVITES: **{new_count}**"
            ),
            color=0x2B2D31,
        )
        await canale_log.send(embed=embed)


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, (commands.MissingPermissions, commands.CheckFailure)):
        await ctx.send("⛔ YOU NEED ADMINISTRATOR PERMISSIONS TO USE THIS COMMAND.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("⚠️ MISSING COMMAND ARGUMENTS. CHECK YOUR INPUT AND TRY AGAIN.")
    elif isinstance(error, commands.BadArgument):
        await ctx.send("⚠️ INVALID ARGUMENT PROVIDED (CHECK USER OR NUMBER).")


# --- COMANDI ---

@bot.command(name="giveaway")
@commands.has_permissions(administrator=True)
async def giveaway_panel(ctx):
    embed = discord.Embed(
        description=(
            "### 🎉 • GIVEAWAY SETUP\n\n"
            "⚙️ CLICK THE BUTTON BELOW TO CONFIGURE AND START A NEW GIVEAWAY"
        ),
        color=0x2B2D31,
    )
    await ctx.send(embed=embed, view=GiveawaySetupView(ctx.author.id))


@bot.command(name="gend")
@commands.has_permissions(administrator=True)
async def giveaway_end_now(ctx, message_id: int):
    msg_id_str = str(message_id)
    if msg_id_str not in giveaways:
        await ctx.send("❌ GIVEAWAY NOT FOUND.")
        return
    await finish_giveaway(msg_id_str)
    await ctx.send("🏁 GIVEAWAY ENDED.")


@bot.command(name="greroll")
@commands.has_permissions(administrator=True)
async def giveaway_reroll(ctx, message_id: int):
    msg_id_str = str(message_id)
    gw = giveaways.get(msg_id_str)
    if not gw or not gw.get("ended"):
        await ctx.send("❌ ENDED GIVEAWAY NOT FOUND.")
        return

    valid_members = [
        ctx.guild.get_member(int(uid))
        for uid in gw.get("entries", [])
        if ctx.guild.get_member(int(uid)) and not ctx.guild.get_member(int(uid)).bot
    ]
    if not valid_members:
        await ctx.send("❌ NO VALID ENTRIES TO REROLL.")
        return

    winner = random.choice(valid_members)
    winner_role = ctx.guild.get_role(RUOLO_GIVEAWAY_WINNER_ID)
    if winner_role and winner_role not in winner.roles:
        try:
            await winner.add_roles(winner_role)
        except discord.Forbidden:
            pass

    await ctx.send(
        f"🎉 NEW WINNER FOR **{gw['prize'].upper()}**: {winner.mention}! 🏆",
        allowed_mentions=discord.AllowedMentions(users=True),
    )


@bot.command(name="ticket")
@commands.has_permissions(administrator=True)
async def send_ticket_panel(ctx):
    embed = discord.Embed(
        description=(
            "### 🎫 • BOTS REDEEM\n\n"
            "🤖 **2 INVITES = 3 BOTS**\n"
            "✨ CHOOSE AN OPTION BELOW TO OPEN A TICKET"
        ),
        color=0x2B2D31,
    )
    await ctx.send(embed=embed, view=TicketPanelView())


@bot.command(name="shop")
@commands.has_permissions(administrator=True)
async def send_shop_panel(ctx):
    await ctx.send(embed=build_shop_embed(), view=ShopPanelView())


@bot.command(name="addshop")
@commands.has_permissions(administrator=True)
async def add_shop_item(ctx, *, raw_item: str):
    parts = [p.strip() for p in raw_item.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        await ctx.send("⚠️ FORMAT: `!addshop ITEM NAME | PRICE | DESCRIPTION`")
        return

    name = parts[0].upper()
    price = parts[1].upper()
    description = parts[2].upper() if len(parts) >= 3 and parts[2] else ""
    status = upsert_shop_item(name, price, description)
    await ctx.send(f"✅ SHOP ITEM {status}: **{name}** — 💰 `{price}`")


@bot.command(name="delshop")
@commands.has_permissions(administrator=True)
async def del_shop_item(ctx, *, item_name: str):
    target = item_name.strip().upper()
    before = len(shop_items)
    shop_items[:] = [i for i in shop_items if i["name"].upper() != target]
    if len(shop_items) == before:
        await ctx.send(f"❌ ITEM NOT FOUND: **{target}**")
        return

    save_data()
    await ctx.send(f"🗑️ SHOP ITEM REMOVED: **{target}**")


@bot.command(name="clearshop")
@commands.has_permissions(administrator=True)
async def clear_shop_items(ctx):
    shop_items.clear()
    save_data()
    await ctx.send("🧹 SHOP CLEARED.")


@bot.command(name="invites", aliases=["inviti"])
async def check_invites(ctx, member: discord.Member = None):
    if ctx.channel.id != CANALE_CMD_ID:
        await ctx.send(f"⚠️ THIS COMMAND CAN ONLY BE USED IN <#{CANALE_CMD_ID}>.")
        return

    target = member or ctx.author
    embed = build_invites_embed(target)
    await ctx.send(embed=embed, view=InviteLookupView())


@bot.command(name="purchased")
@commands.has_permissions(administrator=True)
async def purchased_cmd(ctx, amount: int = BOT_PER_RICHIESTA):
    owner_id = ticket_owners.get(ctx.channel.id)
    if owner_id is None:
        await ctx.send("⚠️ THIS COMMAND CAN ONLY BE USED INSIDE AN ACTIVE TICKET CHANNEL.")
        return

    user_invites[owner_id] = 0
    purchased_bots[owner_id] = purchased_bots.get(owner_id, 0) + max(0, amount)
    save_data()
    await sync_roles(ctx.guild, owner_id, 0)

    owner_member = ctx.guild.get_member(owner_id)
    owner_display = owner_member.mention if owner_member else f"<@{owner_id}>"
    await ctx.send(
        f"✅ VALID INVITES FOR {owner_display} RESET TO **0** AND PURCHASED BOTS UPDATED TO **{purchased_bots[owner_id]}**."
    )


@bot.command(name="addinvites")
@commands.has_permissions(administrator=True)
async def add_invites(ctx, member: discord.Member, amount: int):
    new_count = max(0, user_invites.get(member.id, 0) + amount)
    user_invites[member.id] = new_count
    save_data()
    await sync_roles(ctx.guild, member.id, new_count)
    await ctx.send(f"✅ VALID INVITES DI {member.mention}: **{new_count}**")


@bot.command(name="setredeemed")
@commands.has_permissions(administrator=True)
async def set_redeemed(ctx, member: discord.Member, amount: int):
    redeemed_bots[member.id] = max(0, amount)
    save_data()
    await ctx.send(f"✅ REDEEMED DI {member.mention}: **{redeemed_bots[member.id]}**")


@bot.command(name="setpurchased")
@commands.has_permissions(administrator=True)
async def set_purchased(ctx, member: discord.Member, amount: int):
    purchased_bots[member.id] = max(0, amount)
    save_data()
    await ctx.send(f"✅ PURCHASED BOTS DI {member.mention}: **{purchased_bots[member.id]}**")


if __name__ == "__main__":
    keep_alive()
    bot.run(TOKEN)
