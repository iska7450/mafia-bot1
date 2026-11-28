import os
import asyncio
import random
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, BotCommand

TOKEN = os.getenv("BOT_TOKEN")
bot = Bot(token=TOKEN)
dp = Dispatcher()

games = {}

DEFAULT_SETTINGS = {
    "max_fouls": 3,
    "speech_time": 120,
    "night_time": 60,
    "auto_foul_silence": True,
    "delete_offturn": True,
    "foul_reasons": [
        "Разговор не в свою минуту",
        "Оскорбления / мат",
        "Жестикуляция / флуд",
        "Нарушение правил стола"
    ]
}

def get_game(chat_id: int):
    if chat_id not in games:
        games[chat_id] = {
            "status": "idle",
            "thread_id": None,
            "players": [],
            "settings": DEFAULT_SETTINGS.copy(),
            "day_num": 0,
            "speech_order": [],
            "current_speaker": None,
            "speaker_spoke": False,
            "speech_msg_id": None,
            "speech_task": None,
            "night_task": None,
            "nominees": [],
            "votes": {},
            "night_actions": {},
            "replace_target": None
        }
    return games[chat_id]

def mention_player(p: dict) -> str:
    if p.get("username"):
        safe_user = p["username"].replace("_", "\\_")
        return f"@{safe_user}"
    safe_name = p["name"].replace("_", "\\_").replace("*", "\\*")
    return f"[{safe_name}](tg://user?id={p['id']})"

async def send_game_msg(chat_id: int, text: str, reply_markup=None):
    game = get_game(chat_id)
    return await bot.send_message(
        chat_id=chat_id,
        text=text,
        message_thread_id=game["thread_id"],
        reply_markup=reply_markup,
        parse_mode="Markdown"
    )

async def delete_speech_prompt(chat_id: int):
    game = get_game(chat_id)
    if game.get("speech_msg_id"):
        try:
            await bot.delete_message(chat_id, game["speech_msg_id"])
        except Exception:
            pass
        game["speech_msg_id"] = None

async def is_admin(chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in ["administrator", "creator"]
    except Exception:
        return False

def get_player_by_num(game: dict, num: int):
    for p in game["players"]:
        if p["num"] == num:
            return p
    return None

def get_player_by_id(game: dict, user_id: int):
    for p in game["players"]:
        if p["id"] == user_id:
            return p
    return None

async def check_win(chat_id: int) -> bool:
    game = get_game(chat_id)
    if game["status"] == "idle":
        return True
    alive = [p for p in game["players"] if p["alive"]]
    mafia = [p for p in alive if "Дон" in p["role"] or "Черный" in p["role"]]
    town = [p for p in alive if "Красный" in p["role"] or "Шериф" in p["role"]]
    winner = None
    if len(mafia) == 0:
        winner = "🍎 **ПОБЕДА КРАСНЫХ!** Все черные игроки выведены из игры!"
    elif len(mafia) >= len(town):
        winner = "🔫 **ПОБЕДА ЧЕРНЫХ!** Мафия захватила город!"
    if winner:
        if game["speech_task"]:
            game["speech_task"].cancel()
        if game["night_task"]:
            game["night_task"].cancel()
        await delete_speech_prompt(chat_id)
        game["status"] = "idle"
        roles_reveal = "\n".join([f"№{p['num']} {p['name']} — {p['role']} ({'жив' if p['alive'] else 'выбыл'})" for p in game["players"]])
        await send_game_msg(chat_id, f"🏁 **ИГРА ОКОНЧЕНА!**\n\n{winner}\n\n🎭 **Роли игроков:**\n{roles_reveal}")
        return True
    return False

async def give_foul(chat_id: int, num: int, reason: str):
    game = get_game(chat_id)
    p = get_player_by_num(game, num)
    if not p or not p["alive"]:
        return
    p["fouls"] += 1
    max_f = game["settings"]["max_fouls"]
    await send_game_msg(
        chat_id,
        f"⚠️ **Фол №{p['fouls']}/{max_f}** получает Игрок **№{p['num']}** ({mention_player(p)}).\nПричина: *{reason}*"
    )
    if p["fouls"] >= max_f:
        p["alive"] = False
        await send_game_msg(chat_id, f"🚫 Игрок **№{p['num']}** ({mention_player(p)}) удален из игры за перебор фолов!")
        if await check_win(chat_id):
            return
        if game["status"] in ["day_speech", "popil_speech"] and game["current_speaker"] == num:
            if game["speech_task"]:
                game["speech_task"].cancel()
            await delete_speech_prompt(chat_id)
            await next_speaker(chat_id)

def settings_kb(settings: dict) -> InlineKeyboardMarkup:
    auto_foul = "✅ Вкл" if settings["auto_foul_silence"] else "❌ Выкл"
    del_off = "✅ Вкл" if settings["delete_offturn"] else "❌ Выкл"
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"Макс. фолов: {settings['max_fouls']} (1–6)", callback_data="set_fouls")],
        [InlineKeyboardButton(text=f"Время на речь: {settings['speech_time']} сек", callback_data="set_time")],
        [InlineKeyboardButton(text=f"Время ночи: {settings.get('night_time', 60)} сек", callback_data="set_night_time")],
        [InlineKeyboardButton(text=f"Авто-фол за молчание: {auto_foul}", callback_data="set_autofoul")],
        [InlineKeyboardButton(text=f"Фол/удаление не в свою минуту: {del_off}", callback_data="set_deloff")],
        [InlineKeyboardButton(text="📋 Список причин фолов", callback_data="show_reasons")],
        [InlineKeyboardButton(text="Закрыть настройки", callback_data="close_settings")]
    ])

@dp.message(Command("settings"))
async def cmd_settings(message: types.Message):
    if message.chat.type == "private":
        return
    if not await is_admin(message.chat.id, message.from_user.id):
        return await message.answer("⛔ Только для админов.")
    game = get_game(message.chat.id)
    await message.answer("⚙️ **Настройки игры:**", reply_markup=settings_kb(game["settings"]), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("set_"))
async def cb_settings(callback: types.CallbackQuery):
    if not await is_admin(callback.message.chat.id, callback.from_user.id):
        return await callback.answer("Только для админов!", show_alert=True)
    game = get_game(callback.message.chat.id)
    s = game["settings"]
    if callback.data == "set_fouls":
        s["max_fouls"] = (s["max_fouls"] % 6) + 1
    elif callback.data == "set_time":
        times = list((60, 120, 180, 240, 300, 360, 420, 480))
        idx = (times.index(s["speech_time"]) + 1) % len(times) if s["speech_time"] in times else 0
        s["speech_time"] = times[idx]
    elif callback.data == "set_night_time":
        ntimes = list((30, 45, 60, 90, 120))
        cur = s.get("night_time", 60)
        idx = (ntimes.index(cur) + 1) % len(ntimes) if cur in ntimes else 0
        s["night_time"] = ntimes[idx]
    elif callback.data == "set_autofoul":
        s["auto_foul_silence"] = not s["auto_foul_silence"]
    elif callback.data == "set_deloff":
        s["delete_offturn"] = not s["delete_offturn"]
    await callback.message.edit_reply_markup(reply_markup=settings_kb(s))
    await callback.answer()
@dp.callback_query(F.data == "show_reasons")
async def cb_show_reasons(callback: types.CallbackQuery):
    game = get_game(callback.message.chat.id)
    reasons = "\n".join([f"• {r}" for r in game["settings"]["foul_reasons"]])
    await callback.message.answer(f"📋 **Причины фолов:**\n{reasons}\n\nДобавить новую: `/add_reason Текст`", parse_mode="Markdown")
    await callback.answer()

@dp.message(Command("add_reason"))
async def cmd_add_reason(message: types.Message):
    if not await is_admin(message.chat.id, message.from_user.id):
        return
    reason = message.text.replace("/add_reason", "").strip()
    if reason:
        get_game(message.chat.id)["settings"]["foul_reasons"].append(reason)
        await message.answer(f"✅ Причина «{reason}» добавлена!")

@dp.callback_query(F.data == "close_settings")
async def cb_close_settings(callback: types.CallbackQuery):
    await callback.message.delete()

def reg_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Участвую", callback_data="join_game"),
         InlineKeyboardButton(text="➖ Выйти", callback_data="leave_game")],
        [InlineKeyboardButton(text="▶️ Начать игру", callback_data="start_game")]
    ])

def get_reg_text(players: list) -> str:
    p_list = "\n".join([f"{i+1}. {p['name']}" for i, p in enumerate(players)]) if players else "Пока пусто..."
    return f"🎭 **Набор на игру в Мафию!**\n\nУчастники ({len(players)}):\n{p_list}\n\n❗️ *Нажмите /start в личке бота перед входом!*"

@dp.message(Command("mafia"))
async def cmd_mafia(message: types.Message):
    if message.chat.type == "private":
        return
    game = get_game(message.chat.id)
    if game["speech_task"]:
        game["speech_task"].cancel()
    if game["night_task"]:
        game["night_task"].cancel()
    game["status"] = "reg"
    game["thread_id"] = message.message_thread_id
    game["players"] = []
    game["day_num"] = 0
    await message.answer(get_reg_text([]), reply_markup=reg_kb(), parse_mode="Markdown")

@dp.callback_query(F.data == "join_game")
async def cb_join(callback: types.CallbackQuery):
    game = get_game(callback.message.chat.id)
    if game["status"] != "reg":
        return await callback.answer("Регистрация закрыта!", show_alert=True)
    user = callback.from_user
    if any(p["id"] == user.id for p in game["players"]):
        return await callback.answer("Вы уже в игре!")
    try:
        await bot.send_chat_action(user.id, "typing")
    except Exception:
        bot_info = await bot.get_me()
        return await callback.answer(f"Сначала напишите /start боту @{bot_info.username} в личку!", show_alert=True)
    game["players"].append({
        "id": user.id,
        "name": user.full_name,
        "username": user.username,
        "role": None,
        "fouls": 0,
        "alive": True,
        "num": 0,
        "checks": []
    })
    await callback.message.edit_text(get_reg_text(game["players"]), reply_markup=reg_kb(), parse_mode="Markdown")
    await callback.answer("Вы в игре!")

@dp.callback_query(F.data == "leave_game")
async def cb_leave(callback: types.CallbackQuery):
    game = get_game(callback.message.chat.id)
    if game["status"] == "reg":
        game["players"] = [p for p in game["players"] if p["id"] != callback.from_user.id]
        await callback.message.edit_text(get_reg_text(game["players"]), reply_markup=reg_kb(), parse_mode="Markdown")
    await callback.answer()

def generate_roles(count: int) -> list:
    if count <= 5:
        roles = ["Дон 🎩", "Шериф ⭐️"] + ["Красный 🍎"] * (count - 2)
    elif 6 <= count <= 9:
        roles = ["Дон 🎩", "Черный 🔫", "Шериф ⭐️"] + ["Красный 🍎"] * (count - 3)
    else:
        roles = ["Дон 🎩", "Черный 🔫", "Черный 🔫", "Шериф ⭐️"] + ["Красный 🍎"] * (count - 4)
    random.shuffle(roles)
    return roles

@dp.callback_query(F.data == "start_game")
async def cb_start_game(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    players = game["players"]
    if len(players) < 4:
        return await callback.answer("Минимум 4 игрока!", show_alert=True)

    random.shuffle(players)
    roles = generate_roles(len(players))
    mafia_team = []
    for i, p in enumerate(players):
        p["num"] = i + 1
        p["role"] = roles[i]
        if "Дон" in p["role"] or "Черный" in p["role"]:
            mafia_team.append(f"№{p['num']} {p['name']} ({p['role']})")

    for p in players:
        msg = f"🎭 **Игра началась!**\nВаш номер: **№{p['num']}**\nВаша роль: **{p['role']}**"
        if "Дон" in p["role"] or "Черный" in p["role"]:
            msg += "\n\n🤝 **Команда мафии:**\n" + "\n".join(mafia_team)
        await bot.send_message(p["id"], msg, parse_mode="Markdown")

    await callback.message.edit_text("🎲 **Роли розданы в личные сообщения!** Игра начинается.", parse_mode="Markdown")
    await start_day(chat_id)

async def start_day(chat_id: int):
    game = get_game(chat_id)
    if await check_win(chat_id):
        return
    game["day_num"] += 1
    game["status"] = "day_speech"
    game["nominees"] = []

    alive_nums = [p["num"] for p in game["players"] if p["alive"]]
    shift = (game["day_num"] - 1) % len(alive_nums)
    game["speech_order"] = alive_nums[shift:] + alive_nums[:shift]

    seating_lines = []
    for n in game["speech_order"]:
        pl = get_player_by_num(game, n)
        seating_lines.append(f"**№{n}** — {pl['name']} (фолов: {pl['fouls']}/{game['settings']['max_fouls']})")

    await send_game_msg(
        chat_id,
        f"☀️ **ДЕНЬ {game['day_num']}!**\n\n🪑 **Рассадка и порядок речей:**\n" + "\n".join(seating_lines)
    )
    await next_speaker(chat_id)

def speech_kb(speaker_num: int, is_popil: bool = False) -> InlineKeyboardMarkup:
    buttons = []
    if not is_popil:
        buttons.append([InlineKeyboardButton(text="👉 Выставить на голосование", callback_data=f"nom_menu_{speaker_num}")])
    buttons.append([InlineKeyboardButton(text="⏭ Закончил речь (Пас)", callback_data=f"pass_{speaker_num}")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

async def next_speaker(chat_id: int):
    game = get_game(chat_id)
    is_popil = (game["status"] == "popil_speech")

    if not game["speech_order"]:
        return await start_voting(chat_id, is_popil=is_popil)

    num = game["speech_order"].pop(0)
    p = get_player_by_num(game, num)
    if not p or not p["alive"]:
        return await next_speaker(chat_id)

    game["current_speaker"] = num
    game["speaker_spoke"] = False
    sec = max(30, game["settings"]["speech_time"] // 2) if is_popil else game["settings"]["speech_time"]
    prefix = "⚖️ **Оправдательная речь (Попил)!**" if is_popil else "🎙 **Минута игрока!**"

    msg = await send_game_msg(
        chat_id,
        f"{prefix}\nСлово предоставляется Игроку **№{num}** ({mention_player(p)}).\n⏱ Время: **{sec} сек.** (Фолов: {p['fouls']}/{game['settings']['max_fouls']})",
        reply_markup=speech_kb(num, is_popil=is_popil)
    )
    game["speech_msg_id"] = msg.message_id
    game["speech_task"] = asyncio.create_task(speech_timer(chat_id, num, sec))

async def speech_timer(chat_id: int, num: int, sec: int):
    await asyncio.sleep(sec)
    game = get_game(chat_id)
    if game["status"] in ["day_speech", "popil_speech"] and game["current_speaker"] == num:
        await delete_speech_prompt(chat_id)
        await send_game_msg(chat_id, f"⏰ Время Игрока **№{num}** истекло!")
        if not game["speaker_spoke"] and game["settings"]["auto_foul_silence"] and game["status"] == "day_speech":
            await give_foul(chat_id, num, "Молчание в свою минуту (не написал речь)")
        if game["status"] in ["day_speech", "popil_speech"] and game["current_speaker"] == num:
            await next_speaker(chat_id)

@dp.callback_query(F.data.startswith("pass_"))
async def cb_pass(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    num = int(callback.data.split("_").pop())
    p = get_player_by_num(game, num)

    if game["status"] not in ["day_speech", "popil_speech"] or game["current_speaker"] != num:
        return await callback.answer("Эта речь уже завершена!", show_alert=True)
    if callback.from_user.id != p["id"]:
        return await callback.answer("⛔ Закончить речь может только сам говорящий игрок!", show_alert=True)

    if game["speech_task"]:
        game["speech_task"].cancel()
    await delete_speech_prompt(chat_id)
    await callback.answer("Речь завершена")
    await next_speaker(chat_id)

@dp.message(Command("skip"))
async def cmd_skip(message: types.Message):
    if message.chat.type == "private" or not await is_admin(message.chat.id, message.from_user.id):
        return
    game = get_game(message.chat.id)
    if game["status"] in ["day_speech", "popil_speech"] and game["current_speaker"]:
        if game["speech_task"]:
            game["speech_task"].cancel()
        await delete_speech_prompt(message.chat.id)
        await send_game_msg(message.chat.id, f"⏭ Админ пропустил речь Игрока **№{game['current_speaker']}**.")
        await next_speaker(message.chat.id)
    elif game["status"] == "last_word" and game["current_speaker"]:
        if game["speech_task"]:
            game["speech_task"].cancel()
        await send_game_msg(message.chat.id, f"⏭ Админ пропустил прощальную речь Игрока **№{game['current_speaker']}**.")
        await next_last_word(message.chat.id)

@dp.callback_query(F.data.startswith("nom_menu_"))
async def cb_nom_menu(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    num = int(callback.data.split("_").pop())
    p = get_player_by_num(game, num)

    if game["status"] != "day_speech" or game["current_speaker"] != num or callback.from_user.id != p["id"]:
        return await callback.answer("Выставлять можно только во время своей речи!", show_alert=True)

    buttons = []
    for target in game["players"]:
        if target["alive"] and target["num"] not in game["nominees"]:
            buttons.append([InlineKeyboardButton(text=f"Выставить №{target['num']} ({target['name']})", callback_data=f"nominate_{target['num']}")])
    if not buttons:
        return await callback.answer("Все живые игроки уже выставлены!", show_alert=True)

    await callback.message.answer("👇 Выберите игрока для выставления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))
    await callback.answer()

@dp.callback_query(F.data.startswith("nominate_"))
async def cb_nominate(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    if game["status"] != "day_speech":
        return await callback.answer()
    speaker = get_player_by_num(game, game["current_speaker"])
    if callback.from_user.id != speaker["id"]:
        return await callback.answer("Сейчас не ваша очередь!", show_alert=True)

    target_num = int(callback.data.split("_").pop())
    if target_num not in game["nominees"]:
        game["nominees"].append(target_num)
        t_player = get_player_by_num(game, target_num)
        await callback.message.edit_text(f"👉 Игрок **№{speaker['num']}** выставил на голосование Игрока **№{target_num} ({t_player['name']})**!", parse_mode="Markdown")
    await callback.answer()
def render_vote_text(game: dict, is_popil: bool) -> str:
    title = "⚖️ **ПОВТОРНОЕ ГОЛОСОВАНИЕ (ПОПИЛ)!**" if is_popil else "🗳 **ДНЕВНОЕ ГОЛОСОВАНИЕ!**"
    cands = ", ".join([f"№{n}" for n in game["nominees"]])
    lines = [f"{title}\nКандидаты: {cands}\nГолосуют только живые игроки!\n"]
    if game["votes"]:
        lines.append("📋 **Кто куда проголосовал:**")
        for voter_id, target_num in game["votes"].items():
            voter = get_player_by_id(game, voter_id)
            if voter:
                lines.append(f"• №{voter['num']} {voter['name']} ➔ **№{target_num}**")
    return "\n".join(lines)

async def start_voting(chat_id: int, is_popil: bool = False):
    game = get_game(chat_id)
    game["current_speaker"] = None

    if not is_popil:
        if game["day_num"] == 1 and len(game["nominees"]) <= 1:
            await send_game_msg(chat_id, "⚖️ В первый день выставлено меньше двух кандидатур — голосование не проводится. Город засыпает!")
            return await start_night(chat_id)
        if not game["nominees"]:
            await send_game_msg(chat_id, "⚖️ Никто не выставлен на голосование. Город засыпает!")
            return await start_night(chat_id)

    game["status"] = "popil_vote" if is_popil else "day_vote"
    game["votes"] = {}

    buttons = []
    for n in game["nominees"]:
        p = get_player_by_num(game, n)
        buttons.append([InlineKeyboardButton(text=f"Против №{n} ({p['name']}) — 0", callback_data=f"vote_{n}")])
    buttons.append([InlineKeyboardButton(text="🛑 Завершить голосование (Админ)", callback_data="end_vote")])

    await send_game_msg(
        chat_id,
        render_vote_text(game, is_popil),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons)
    )

@dp.callback_query(F.data.startswith("vote_"))
async def cb_vote(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    if game["status"] not in ["day_vote", "popil_vote"]:
        return await callback.answer("Голосование не идет!", show_alert=True)

    voter = get_player_by_id(game, callback.from_user.id)
    if not voter or not voter["alive"]:
        return await callback.answer("Голосовать могут только живые игроки!", show_alert=True)

    target_num = int(callback.data.split("_").pop())
    game["votes"][voter["id"]] = target_num
    is_popil = (game["status"] == "popil_vote")

    counts = {n: 0 for n in game["nominees"]}
    for v_target in game["votes"].values():
        if v_target in counts:
            counts[v_target] += 1

    buttons = []
    for n in game["nominees"]:
        p = get_player_by_num(game, n)
        buttons.append([InlineKeyboardButton(text=f"Против №{n} ({p['name']}) — {counts[n]}", callback_data=f"vote_{n}")])
    buttons.append([InlineKeyboardButton(text="🛑 Завершить голосование (Админ)", callback_data="end_vote")])

    await callback.message.edit_text(
        render_vote_text(game, is_popil),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="Markdown"
    )
    await callback.answer(f"Ваш голос против №{target_num} учтен!")

    alive_count = len([p for p in game["players"] if p["alive"]])
    if len(game["votes"]) >= alive_count:
        await finish_voting(chat_id, callback.message)

@dp.callback_query(F.data == "end_vote")
async def cb_end_vote(callback: types.CallbackQuery):
    if not await is_admin(callback.message.chat.id, callback.from_user.id):
        return await callback.answer("Только админ!", show_alert=True)
    await finish_voting(callback.message.chat.id, callback.message)

async def finish_voting(chat_id: int, msg: types.Message):
    game = get_game(chat_id)
    if game["status"] not in ["day_vote", "popil_vote"]:
        return
    was_popil = (game["status"] == "popil_vote")
    await msg.edit_reply_markup(reply_markup=None)

    if not game["votes"]:
        await send_game_msg(chat_id, "🤷‍♂️ Никто не проголосовал. Все остаются в игре.")
        return await start_night(chat_id)

    counts = {n: 0 for n in game["nominees"]}
    for v_target in game["votes"].values():
        counts[v_target] += 1
    max_votes = max(counts.values())
    leaders = [n for n, c in counts.items() if c == max_votes]
    alive_count = len([p for p in game["players"] if p["alive"]])

    if len(leaders) > 1:
        if not was_popil:
            game["nominees"] = leaders
            game["speech_order"] = leaders.copy()
            game["status"] = "popil_speech"
            names = ", ".join([f"№{n}" for n in leaders])
            await send_game_msg(chat_id, f"⚖️ **ПОПИЛ!** Голоса разделились: {names}.\nИм дается укороченная речь, затем повторное голосование!")
            return await next_speaker(chat_id)
        else:
            if len(leaders) >= alive_count:
                await send_game_msg(chat_id, "⚖️ Голоса вновь разделились между всеми игроками за столом! Автоночь — город засыпает.")
                return await start_night(chat_id)

            game["nominees"] = leaders
            game["status"] = "kick_vote"
            game["votes"] = {}
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="🔨 Поднять всех — 0", callback_data="kv_kick")],
                [InlineKeyboardButton(text="🕊 Оставить всех — 0", callback_data="kv_stay")],
                [InlineKeyboardButton(text="🛑 Завершить (Админ)", callback_data="end_kv")]
            ])
            names = ", ".join([f"№{n}" for n in leaders])
            await send_game_msg(chat_id, f"⚖️ **ПОВТОРНАЯ НИЧЬЯ!** Решаем судьбу: {names}.", reply_markup=kb)
            return
    else:
        eliminated = get_player_by_num(game, leaders.pop())
        eliminated["alive"] = False
        await send_game_msg(chat_id, f"🔨 Город покидает Игрок **№{eliminated['num']}** ({mention_player(eliminated)})!")
        await start_last_word(chat_id, [eliminated["num"]], next_phase="night")

@dp.callback_query(F.data.startswith("kv_"))
async def cb_kick_vote(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    if game["status"] != "kick_vote":
        return await callback.answer("Голосование не идет!", show_alert=True)
    voter = get_player_by_id(game, callback.from_user.id)
    if not voter or not voter["alive"]:
        return await callback.answer("Голосуют только живые!", show_alert=True)

    choice = callback.data.split("_").pop()
    game["votes"][voter["id"]] = choice

    kicks = sum(1 for v in game["votes"].values() if v == "kick")
    stays = sum(1 for v in game["votes"].values() if v == "stay")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"🔨 Поднять всех — {kicks}", callback_data="kv_kick")],
        [InlineKeyboardButton(text=f"🕊 Оставить всех — {stays}", callback_data="kv_stay")],
        [InlineKeyboardButton(text="🛑 Завершить (Админ)", callback_data="end_kv")]
    ])
    await callback.message.edit_reply_markup(reply_markup=kb)
    await callback.answer("Голос учтен!")

    alive_count = len([p for p in game["players"] if p["alive"]])
    if len(game["votes"]) >= alive_count:
        await finish_kick_vote(chat_id, callback.message)

@dp.callback_query(F.data == "end_kv")
async def cb_end_kv(callback: types.CallbackQuery):
    if not await is_admin(callback.message.chat.id, callback.from_user.id):
        return await callback.answer("Только админ!", show_alert=True)
    await finish_kick_vote(callback.message.chat.id, callback.message)

async def finish_kick_vote(chat_id: int, msg: types.Message):
    game = get_game(chat_id)
    if game["status"] != "kick_vote":
        return
    await msg.edit_reply_markup(reply_markup=None)

    kicks = sum(1 for v in game["votes"].values() if v == "kick")
    stays = sum(1 for v in game["votes"].values() if v == "stay")

    if kicks > stays:
        kicked_nums = game["nominees"].copy()
        for n in kicked_nums:
            p = get_player_by_num(game, n)
            if p:
                p["alive"] = False
        names = ", ".join([f"№{n}" for n in kicked_nums])
        await send_game_msg(chat_id, f"🔨 Большинство за подъем! Игру покидают: **{names}**!")
        await start_last_word(chat_id, kicked_nums, next_phase="night")
    else:
        await send_game_msg(chat_id, "🕊 Большинство за то, чтобы оставить игроков (или ничья). Все остаются за столом!")
        await start_night(chat_id)
async def start_last_word(chat_id: int, nums: list, next_phase: str):
    game = get_game(chat_id)
    if await check_win(chat_id):
        return
    game["status"] = "last_word"
    game["lw_queue"] = nums.copy()
    game["lw_next"] = next_phase
    await next_last_word(chat_id)

async def next_last_word(chat_id: int):
    game = get_game(chat_id)
    if not game["lw_queue"]:
        if game["lw_next"] == "night":
            return await start_night(chat_id)
        else:
            return await start_day(chat_id)

    num = game["lw_queue"].pop(0)
    p = get_player_by_num(game, num)
    game["current_speaker"] = num
    sec = game["settings"]["speech_time"]
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⏭ Закончить прощальную речь", callback_data=f"passlw_{num}")]
    ])
    msg = await send_game_msg(
        chat_id,
        f"🕯 **Прощальная речь!** Слово дается выбывшему Игроку **№{num}** ({mention_player(p)}). У вас {sec} сек.",
        reply_markup=kb
    )
    game["speech_msg_id"] = msg.message_id
    game["speech_task"] = asyncio.create_task(lw_timer(chat_id, num, sec))

async def lw_timer(chat_id: int, num: int, sec: int):
    await asyncio.sleep(sec)
    game = get_game(chat_id)
    if game["status"] == "last_word" and game["current_speaker"] == num:
        await delete_speech_prompt(chat_id)
        await send_game_msg(chat_id, f"⏰ Время прощальной речи Игрока **№{num}** вышло.")
        await next_last_word(chat_id)

@dp.callback_query(F.data.startswith("passlw_"))
async def cb_pass_lw(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    num = int(callback.data.split("_").pop())
    p = get_player_by_num(game, num)
    if game["status"] != "last_word" or game["current_speaker"] != num:
        return await callback.answer("Уже неактуально!", show_alert=True)
    if callback.from_user.id != p["id"]:
        return await callback.answer("⛔ Завершить может только сам игрок!", show_alert=True)
    if game["speech_task"]:
        game["speech_task"].cancel()
    await delete_speech_prompt(chat_id)
    await callback.answer("Прощальная речь окончена")
    await next_last_word(chat_id)

async def start_night(chat_id: int):
    game = get_game(chat_id)
    if await check_win(chat_id):
        return
    game["status"] = "night"
    game["current_speaker"] = None
    game["night_actions"] = {"kill": None, "don": None, "sheriff": None}
    alive = [p for p in game["players"] if p["alive"]]
    night_sec = game["settings"].get("night_time", 60)

    await send_game_msg(chat_id, f"🌃 **ГОРОД ЗАСЫПАЕТ на {night_sec} сек.!**\nМафия, Дон и Шериф делают выбор в личке бота (черные могут общаться между собой через бота)...")

    don_alive = any("Дон" in p["role"] for p in alive)
    shooter_assigned = False

    for p in alive:
        if "Дон" in p["role"]:
            kb_kill = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"🔫 Убить №{t['num']} ({t['name']})", callback_data=f"n_kill_{chat_id}_{t['num']}")] for t in alive])
            await bot.send_message(p["id"], "🔫 **Ночь! Вы (Дон) выбираете жертву мафии:**\n💬 *Напишите сообщение в этот чат — оно перешлется напарникам!*", reply_markup=kb_kill, parse_mode="Markdown")
            kb_don = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"🎩 Проверить на Шерифа №{t['num']}", callback_data=f"n_don_{chat_id}_{t['num']}")] for t in alive if t["id"] != p["id"]])
            await bot.send_message(p["id"], "🎩 **Кого проверяем на Шерифа?**", reply_markup=kb_don, parse_mode="Markdown")
        elif "Черный" in p["role"]:
            if not don_alive and not shooter_assigned:
                shooter_assigned = True
                kb_kill = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"🔫 Убить №{t['num']} ({t['name']})", callback_data=f"n_kill_{chat_id}_{t['num']}")] for t in alive])
                await bot.send_message(p["id"], "🔫 **Дон выбыл, выстрел перешел к вам!**\n💬 *Пишите сюда, чтобы общаться с черными ночью.*", reply_markup=kb_kill, parse_mode="Markdown")
            else:
                await bot.send_message(p["id"], "🌑 **Наступила ночь!** Жертву выбирает Дон.\n💬 *Напишите сообщение в этот чат — оно перешлется всей черной команде!*", parse_mode="Markdown")
        elif "Шериф" in p["role"]:
            kb_sh = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"⭐️ Проверить №{t['num']} ({t['name']})", callback_data=f"n_sh_{chat_id}_{t['num']}")] for t in alive if t["id"] != p["id"]])
            await bot.send_message(p["id"], "⭐️ **Ночь! Кого проверяем на цвет?**", reply_markup=kb_sh, parse_mode="Markdown")

    game["night_task"] = asyncio.create_task(night_timer(chat_id, night_sec))

async def night_timer(chat_id: int, sec: int):
    await asyncio.sleep(sec)
    game = get_game(chat_id)
    if game["status"] != "night":
        return

    victim_num = game["night_actions"].get("kill")
    if victim_num:
        victim = get_player_by_num(game, victim_num)
        victim["alive"] = False
        await send_game_msg(chat_id, f"🌅 **ГОРОД ПРОСЫПАЕТСЯ!**\nЭтой ночью был убит Игрок **№{victim['num']}** ({mention_player(victim)})! 💀")
        await start_last_word(chat_id, [victim["num"]], next_phase="day")
    else:
        await send_game_msg(chat_id, "🌅 **ГОРОД ПРОСЫПАЕТСЯ!**\nЭтой ночью никто не погиб!")
        await start_day(chat_id)

@dp.callback_query(F.data.startswith("n_"))
async def cb_night_action(callback: types.CallbackQuery):
    data = callback.data.split("_")
    action = data.pop(1)
    chat_id = int(data.pop(1))
    target_num = int(data.pop(1))
    game = get_game(chat_id)

    if game["status"] != "night":
        return await callback.answer("Ночь уже закончилась!", show_alert=True)
    target = get_player_by_num(game, target_num)
    actor = get_player_by_id(game, callback.from_user.id)

    if action == "kill":
        game["night_actions"]["kill"] = target_num
        await callback.message.edit_text(f"🔫 Выстрел назначен на Игрока **№{target_num} ({target['name']})**.", parse_mode="Markdown")
    elif action == "don":
        game["night_actions"]["don"] = target_num
        is_sh = "ДА, это Шериф! ⭐️" if "Шериф" in target["role"] else "Нет, это не Шериф."
        actor["checks"].append(f"Ночь {game['day_num']}: №{target_num} — {is_sh}")
        await callback.message.edit_text(f"🎩 Проверка №{target_num}: **{is_sh}**", parse_mode="Markdown")
    elif action == "sh":
        game["night_actions"]["sheriff"] = target_num
        color = "ЧЕРНЫЙ (Мафия) 🔫" if ("Черный" in target["role"] or "Дон" in target["role"]) else "КРАСНЫЙ (Мирный) 🍎"
        actor["checks"].append(f"Ночь {game['day_num']}: №{target_num} — {color}")
        await callback.message.edit_text(f"⭐️ Проверка №{target_num}: **{color}**", parse_mode="Markdown")
    await callback.answer()

@dp.message(F.chat.type == "private")
async def private_mafia_chat(message: types.Message):
    if not message.text or message.text.startswith("/"):
        return
    user_id = message.from_user.id
    for game in games.values():
        if game["status"] == "night":
            sender = get_player_by_id(game, user_id)
            if sender and sender["alive"] and ("Дон" in sender["role"] or "Черный" in sender["role"]):
                role_label = "дон" if "Дон" in sender["role"] else "черный"
                mafia_mates = [
                    p for p in game["players"]
                    if p["alive"] and ("Дон" in p["role"] or "Черный" in p["role"])
                ]
                for mate in mafia_mates:
                    tag = f"{sender['name']}(ты)" if mate["id"] == user_id else f"{sender['name']}({role_label})"
                    try:
                        await bot.send_message(mate["id"], f"🌑 **{tag}** {message.text}", parse_mode="Markdown")
                    except Exception:
                        pass
                return

@dp.message(Command("foul"))
async def cmd_foul(message: types.Message):
    if message.chat.type == "private" or not await is_admin(message.chat.id, message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) < 2 or not parts.pop().isdigit():
        return await message.answer("Пример: `/foul 3`", parse_mode="Markdown")
    num = int(message.text.split().pop())
    game = get_game(message.chat.id)
    p = get_player_by_num(game, num)
    if not p or not p["alive"]:
        return await message.answer("Игрок не найден или уже выбыл.")
    buttons = [[InlineKeyboardButton(text=r, callback_data=f"givefoul_{num}_{i}")] for i, r in enumerate(game["settings"]["foul_reasons"])]
    await message.answer(f"⚠️ Причина фола для Игрока **№{num} ({p['name']})**:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons), parse_mode="Markdown")

@dp.callback_query(F.data.startswith("givefoul_"))
async def cb_givefoul(callback: types.CallbackQuery):
    if not await is_admin(callback.message.chat.id, callback.from_user.id):
        return await callback.answer("Только админ!", show_alert=True)
    parts = callback.data.split("_")
    num_str = parts.pop(1)
    idx_str = parts.pop(1)
    game = get_game(callback.message.chat.id)
    reason = game["settings"]["foul_reasons"][int(idx_str)]
    await callback.message.delete()
    await give_foul(callback.message.chat.id, int(num_str), reason)
    await callback.answer()

@dp.message(Command("replace"))
async def cmd_replace(message: types.Message):
    if message.chat.type == "private" or not await is_admin(message.chat.id, message.from_user.id):
        return
    parts = message.text.split()
    if len(parts) < 2 or not parts.pop().isdigit():
        return await message.answer("Пример: `/replace 4`", parse_mode="Markdown")
    num = int(message.text.split().pop())
    game = get_game(message.chat.id)
    p = get_player_by_num(game, num)
    if not p or not p["alive"]:
        return await message.answer("Игрок не найден или выбыл.")
    game["replace_target"] = num
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=f"🔄 Занять место Игрока №{num}", callback_data=f"do_replace_{num}")]])
    await send_game_msg(message.chat.id, f"📢 Требуется замена для Игрока **№{num} ({p['name']})**!", reply_markup=kb)

@dp.callback_query(F.data.startswith("do_replace_"))
async def cb_do_replace(callback: types.CallbackQuery):
    chat_id = callback.message.chat.id
    game = get_game(chat_id)
    num = int(callback.data.split("_").pop())
    if game["replace_target"] != num:
        return await callback.answer("Замена уже неактуальна!", show_alert=True)
    user = callback.from_user
    if any(pl["id"] == user.id for pl in game["players"]):
        return await callback.answer("Вы уже в игре!", show_alert=True)
    try:
        await bot.send_chat_action(user.id, "typing")
    except Exception:
        bot_info = await bot.get_me()
        return await callback.answer(f"Сначала нажмите /start в личке у @{bot_info.username}!", show_alert=True)

    p = get_player_by_num(game, num)
    old_name = p["name"]
    p["id"], p["name"], p["username"] = user.id, user.full_name, user.username
    game["replace_target"] = None

    info = f"🔄 **Вы заменили игрока!**\nНомер: **№{p['num']}**\nРоль: **{p['role']}**\nФолы: **{p['fouls']}/{game['settings']['max_fouls']}**"
    if "Дон" in p["role"] or "Черный" in p["role"]:
        team = [f"№{x['num']} {x['name']} ({x['role']})" for x in game["players"] if "Дон" in x["role"] or "Черный" in x["role"]]
        info += "\n\n🤝 **Мафия:**\n" + "\n".join(team)
    if p["checks"]:
        info += "\n\n🔍 **Проверки:**\n" + "\n".join(p["checks"])
    await bot.send_message(user.id, info, parse_mode="Markdown")
    await callback.message.edit_text(f"✅ Замена! Место **№{num}** ({old_name}) занял **{user.full_name}**!", parse_mode="Markdown")
    await callback.answer("Вы в игре!")

@dp.message(F.chat.type.in_({"group", "supergroup"}))
async def chat_guard(message: types.Message):
    if message.from_user.is_bot or (message.text and message.text.startswith("/")):
        return
    game = get_game(message.chat.id)
    if game["status"] in ["idle", "reg"]:
        return
    if message.message_thread_id != game["thread_id"]:
        return

    sender = get_player_by_id(game, message.from_user.id)
    if not sender or not sender["alive"]:
        if not await is_admin(message.chat.id, message.from_user.id):
            try:
                await message.delete()
            except Exception:
                pass
        return

    if game["status"] in ["day_speech", "popil_speech", "last_word"]:
        if sender["num"] == game["current_speaker"]:
            game["speaker_spoke"] = True
        else:
            if game["settings"]["delete_offturn"]:
                try:
                    await message.delete()
                except Exception:
                    pass
                if game["status"] != "last_word":
                    await give_foul(message.chat.id, sender["num"], "Разговор не в свою минуту")

@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    if message.chat.type == "private":
        await message.answer("👋 Привет! Я бот-ведущий для Мафии.")

async def setup_commands():
    commands = [
        BotCommand(command="mafia", description="Начать набор игроков в Мафию"),
        BotCommand(command="settings", description="Настройки игры (фолы, таймер)"),
        BotCommand(command="skip", description="Пропустить речь зависшего игрока (Админ)"),
        BotCommand(command="foul", description="Выдать фол игроку (/foul номер)"),
        BotCommand(command="replace", description="Заменить игрока (/replace номер)"),
        BotCommand(command="add_reason", description="Добавить причину фола")
    ]
    await bot.set_my_commands(commands)

async def main():
    await setup_commands()
    print("Бот-ведущий Мафии запущен!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
