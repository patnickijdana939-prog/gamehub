import os, json, time, hmac, hashlib, asyncio, random, logging
from urllib.parse import parse_qsl
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo

logging.basicConfig(level=logging.INFO)
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip()
COMMISSION = 0.05
users = {}
queues = {}       # (game_type, bet) -> list of user ids
games = {}        # game_id -> game data
user_games = {}   # user_id -> game_id
user_queue = {}   # user_id -> queue key
next_game_id = 1

bot = Bot(BOT_TOKEN) if BOT_TOKEN else None
dp = Dispatcher()

@dp.message(CommandStart())
async def start(message: Message):
    if not WEBAPP_URL:
        await message.answer("GameHub пока не настроен. Администратору нужно добавить WEBAPP_URL.")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🎮 Открыть GameHub", web_app=WebAppInfo(url=WEBAPP_URL))
    ]])
    await message.answer(
        "Добро пожаловать в GameHub! Играй с другими игроками или с ботом. "
        "Все монеты в приложении виртуальные.",
        reply_markup=kb
    )

@asynccontextmanager
async def lifespan(app: FastAPI):
    task = None
    if bot:
        task = asyncio.create_task(dp.start_polling(bot))
    yield
    if task:
        await dp.stop_polling()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await bot.session.close()

app = FastAPI(title="GameHub", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")

@app.get("/")
async def index():
    return FileResponse("static/index.html")

@app.get("/health")
async def health():
    return {"ok": True, "service": "GameHub"}

def validate_init_data(init_data: str):
    if not BOT_TOKEN:
        raise HTTPException(503, "На сервере не задан BOT_TOKEN")
    if not init_data:
        raise HTTPException(401, "Открой приложение через Telegram")
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True))
        received_hash = data.pop("hash", None)
        if not received_hash:
            raise ValueError("missing hash")
        auth_date = int(data.get("auth_date", "0"))
        if time.time() - auth_date > 86400:
            raise ValueError("expired initData")
        check_string = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret_key, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            raise ValueError("bad signature")
        user_data = json.loads(data["user"])
        return int(user_data["id"]), user_data.get("first_name", "Игрок")
    except Exception:
        raise HTTPException(401, "Не удалось проверить Telegram. Закрой и снова открой Mini App.")

def current_user(x_telegram_init_data: str = Header(default="")):
    uid, name = validate_init_data(x_telegram_init_data)
    if uid not in users:
        users[uid] = {"id": uid, "name": name, "balance": 1000, "last_daily": 0}
    else:
        users[uid]["name"] = name
    return users[uid]

class SearchRequest(BaseModel):
    game_type: str
    bet: int

class MoveRequest(BaseModel):
    move: str

def create_game(uid1, uid2, game_type, bet, is_bot=False):
    global next_game_id
    if users[uid1]["balance"] < bet:
        raise HTTPException(400, "Недостаточно монет")
    if not is_bot and users[uid2]["balance"] < bet:
        raise HTTPException(400, "У соперника недостаточно монет")
    users[uid1]["balance"] -= bet
    if not is_bot:
        users[uid2]["balance"] -= bet
    gid = next_game_id
    next_game_id += 1
    # -1 is the internal ID of the bot opponent; None is reserved for a draw.
    players = [uid1, -1 if is_bot else uid2]
    game = {
        "id": gid, "type": game_type, "bet": bet, "players": players,
        "bot_game": is_bot, "moves": {}, "board": [""] * 9,
        "turn": uid1, "winner": None, "status": "playing",
        "created": time.time()
    }
    games[gid] = game
    user_games[uid1] = gid
    if not is_bot:
        user_games[uid2] = gid
    if game_type == "dice":
        a, b = random.randint(2, 12), random.randint(2, 12)
        game["dice"] = {str(uid1): a, str(uid2): b}
        finish_game(game, uid1 if a > b else uid2 if b > a else None)
    elif is_bot and game_type == "rps":
        game["moves"][str(uid2)] = random.choice(["rock", "paper", "scissors"])
    elif is_bot and game_type == "coin":
        game["moves"][str(uid2)] = random.choice(["heads", "tails"])
    return game

def finish_game(game, winner):
    game["winner"] = winner
    game["status"] = "finished"
    pot = game["bet"] * 2
    fee = int(pot * COMMISSION)
    if winner is None:
        for uid in game["players"]:
            if uid in users:
                users[uid]["balance"] += game["bet"]
        game["payout"] = game["bet"]
        game["fee"] = 0
    else:
        if winner in users:
            users[winner]["balance"] += pot - fee
        game["payout"] = pot - fee
        game["fee"] = fee
    for uid in game["players"]:
        if uid in user_games and user_games[uid] == game["id"]:
            del user_games[uid]

def bot_ttt_move(board, bot_symbol):
    # Win if possible, block if needed, otherwise take center/corner/side.
    human_symbol = "O" if bot_symbol == "X" else "X"
    lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    for symbol in (bot_symbol, human_symbol):
        for line in lines:
            vals = [board[i] for i in line]
            if vals.count(symbol) == 2 and vals.count("") == 1:
                return line[vals.index("")]
    for i in [4,0,2,6,8,1,3,5,7]:
        if board[i] == "":
            return i
    return None

def check_ttt(board):
    lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    for a,b,c in lines:
        if board[a] and board[a] == board[b] == board[c]:
            return board[a]
    return "draw" if all(board) else None

def game_for(uid):
    gid = user_games.get(uid)
    return games.get(gid) if gid else None

def public_state(game, uid):
    other = game["players"][1] if game["players"][0] == uid else game["players"][0]
    opponent_name = "GameHub Бот" if game["bot_game"] else users.get(other, {}).get("name", "Игрок")
    state = {
        "id": game["id"], "type": game["type"], "bet": game["bet"],
        "opponent": opponent_name, "bot_game": game["bot_game"],
        "status": game["status"], "winner": game["winner"],
        "my_move": game["moves"].get(str(uid)),
        "opponent_move": game["moves"].get(str(other)),
        "board": game["board"], "turn": game["turn"],
        "my_symbol": "X" if game["players"][0] == uid else "O",
        "payout": game.get("payout"), "fee": game.get("fee"),
        "dice": game.get("dice"),
        "my_dice": game.get("dice", {}).get(str(uid)),
        "opponent_dice": game.get("dice", {}).get(str(other))
    }
    return state

@app.post("/api/auth")
async def auth(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    return {"id": user["id"], "name": user["name"], "balance": user["balance"]}

@app.get("/api/me")
async def me(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    return {"id": user["id"], "name": user["name"], "balance": user["balance"]}

@app.post("/api/daily")
async def daily(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    now = int(time.time())
    if now - user["last_daily"] < 86400:
        raise HTTPException(400, "Ежедневный бонус уже получен. Приходи завтра!")
    user["last_daily"] = now
    user["balance"] += 300
    return {"balance": user["balance"], "message": "Ты получил 300 монет!"}

@app.post("/api/search")
async def search(req: SearchRequest, x_telegram_init_data: str = Header(default="")):
    global queues
    user = current_user(x_telegram_init_data)
    uid = user["id"]
    if req.game_type not in ("dice", "rps", "coin", "ttt"):
        raise HTTPException(400, "Неизвестная игра")
    if req.bet not in (50, 100, 250, 500, 1000):
        raise HTTPException(400, "Недопустимая ставка")
    if user["balance"] < req.bet:
        raise HTTPException(400, "Недостаточно монет")
    if uid in user_games:
        raise HTTPException(400, "Сначала закончи текущую игру")
    if uid in user_queue:
        old_key = user_queue.pop(uid)
        queues[old_key] = [x for x in queues.get(old_key, []) if x != uid]
        queue_started.pop(uid, None)
    key = (req.game_type, req.bet)
    waiting = [x for x in queues.get(key, []) if x != uid and x in users and users[x]["balance"] >= req.bet]
    if waiting:
        opponent = waiting.pop(0)
        queues[key] = waiting
        user_queue.pop(opponent, None)
        queue_started.pop(opponent, None)
        game = create_game(opponent, uid, req.game_type, req.bet)
        return {"status": "matched", "game": public_state(game, uid)}
    queues.setdefault(key, []).append(uid)
    user_queue[uid] = key
    return {"status": "searching", "expires_in": 10}

@app.post("/api/cancel")
async def cancel(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    uid = user["id"]
    if uid in user_queue:
        key = user_queue.pop(uid)
        queues[key] = [x for x in queues.get(key, []) if x != uid]
        queue_started.pop(uid, None)
    return {"ok": True}

@app.get("/api/status")
async def status(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    uid = user["id"]
    game = game_for(uid)
    if game:
        return {"status": "matched", "game": public_state(game, uid)}
    if uid in user_queue:
        key = user_queue[uid]
        # Locate queue time using queue_started map.
        started = queue_started.get(uid, time.time())
        if time.time() - started >= 10:
            queues[key] = [x for x in queues.get(key, []) if x != uid]
            user_queue.pop(uid, None)
            queue_started.pop(uid, None)
            game = create_game(uid, None, key[0], key[1], is_bot=True)
            return {"status": "matched", "game": public_state(game, uid)}
        return {"status": "searching", "remaining": max(0, 10 - int(time.time() - started))}
    return {"status": "idle"}

queue_started = {}

# Wrap search endpoint to record queue start time without changing client flow.
_original_search = search
@app.post("/api/search-start")
async def unused_search_start():
    return {"ok": True}

@app.post("/api/move")
async def move(req: MoveRequest, x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    uid = user["id"]
    game = game_for(uid)
    if not game or game["status"] != "playing":
        raise HTTPException(400, "Активной игры нет")
    other = game["players"][1] if game["players"][0] == uid else game["players"][0]
    if game["type"] in ("rps", "coin"):
        allowed = ["rock", "paper", "scissors"] if game["type"] == "rps" else ["heads", "tails"]
        if req.move not in allowed:
            raise HTTPException(400, "Неверный ход")
        if str(uid) in game["moves"]:
            raise HTTPException(400, "Ты уже сделал ход")
        game["moves"][str(uid)] = req.move
        if len(game["moves"]) == 2:
            a, b = game["players"]
            ma, mb = game["moves"][str(a)], game["moves"][str(b)]
            if game["type"] == "coin":
                winner = a if ma == mb else None
                # In coin toss, random side determines result, players select prediction.
                outcome = random.choice(["heads", "tails"])
                game["coin_result"] = outcome
                if ma == outcome and mb == outcome:
                    winner = None
                else:
                    winner = a if ma == outcome else b if mb == outcome else None
            else:
                beats = {"rock": "scissors", "scissors": "paper", "paper": "rock"}
                winner = None if ma == mb else a if beats[ma] == mb else b
            finish_game(game, winner)
    elif game["type"] == "ttt":
        try:
            idx = int(req.move)
        except ValueError:
            raise HTTPException(400, "Неверная клетка")
        if idx < 0 or idx > 8 or game["board"][idx] != "":
            raise HTTPException(400, "Эта клетка уже занята")
        if game["turn"] != uid:
            raise HTTPException(400, "Сейчас ход соперника")
        symbol = "X" if game["players"][0] == uid else "O"
        game["board"][idx] = symbol
        result = check_ttt(game["board"])
        if result:
            finish_game(game, None if result == "draw" else uid)
        else:
            game["turn"] = other
            if game["bot_game"]:
                bot_symbol = "O" if symbol == "X" else "X"
                bot_idx = bot_ttt_move(game["board"], bot_symbol)
                if bot_idx is not None:
                    game["board"][bot_idx] = bot_symbol
                result = check_ttt(game["board"])
                if result:
                    finish_game(game, None if result == "draw" else other)
                else:
                    game["turn"] = uid
    return {"game": public_state(game, uid)}

@app.get("/api/game")
async def get_game(x_telegram_init_data: str = Header(default="")):
    user = current_user(x_telegram_init_data)
    game = game_for(user["id"])
    return {"game": public_state(game, user["id"]) if game else None}

# Record queue start after each new queue entry.
@app.middleware("http")
async def queue_time_middleware(request, call_next):
    response = await call_next(request)
    if request.url.path == "/api/search" and response.status_code == 200:
        # The current user is resolved from Telegram initData.
        raw = request.headers.get("x-telegram-init-data", "")
        try:
            uid, _ = validate_init_data(raw)
            if uid in user_queue and uid not in queue_started:
                queue_started[uid] = time.time()
        except Exception:
            pass
    return response
