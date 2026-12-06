import os
import time
import json
import hmac
import hashlib
import urllib.parse
import threading
import random
import requests
from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__, static_folder="static")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""

users = {}
games = {}
queue = []
active_games = {}
lock = threading.RLock()
BOT_ID = -1
START_BALANCE = 1000
BET = 50

def tg(method, payload=None, timeout=25):
    if not API:
        return {}
    try:
        r = requests.post(f"{API}/{method}", json=payload or {}, timeout=timeout)
        return r.json()
    except Exception as e:
        print("Telegram API error:", e)
        return {}

def ensure_user(tg_user):
    uid = int(tg_user["id"])
    name = (tg_user.get("first_name") or "Гравець")
    if tg_user.get("last_name"):
        name += " " + tg_user["last_name"]
    if uid not in users:
        users[uid] = {"id": uid, "name": name, "balance": START_BALANCE, "daily": 0}
    else:
        users[uid]["name"] = name
    return users[uid]

def validate_init_data(init_data):
    if not BOT_TOKEN or not init_data:
        return None
    try:
        vals = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = vals.pop("hash", "")
        if not received_hash:
            return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(vals.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        auth_date = int(vals.get("auth_date", "0"))
        if time.time() - auth_date > 86400:
            return None
        return json.loads(vals["user"])
    except Exception:
        return None

def user_from_request():
    data = request.get_json(silent=True) or {}
    tg_user = validate_init_data(data.get("initData", ""))
    if not tg_user:
        return None
    return ensure_user(tg_user)

def public_game(game, uid):
    other = game["p2"] if uid == game["p1"] else game["p1"]
    return {
        "id": game["id"], "type": game["type"], "status": game["status"],
        "opponent": "GameHub Бот" if other == BOT_ID else users.get(other, {}).get("name", "Суперник"),
        "bot": game["bot"], "turn": game.get("turn"), "board": game.get("board"),
        "moves": game.get("moves", {}), "result": game.get("result"),
        "winner": game.get("winner"), "my_symbol": "X" if uid == game["p1"] else "O",
        "bet": game["bet"], "my_dice": game.get("dice", {}).get(uid),
        "opponent_dice": game.get("dice", {}).get(other)
    }

def settle(game, winner):
    if game["status"] == "finished":
        return
    game["status"] = "finished"
    game["winner"] = winner
    p1, p2, bet = game["p1"], game["p2"], game["bet"]
    if winner is None:
        if p1 in users: users[p1]["balance"] += bet
        if p2 in users: users[p2]["balance"] += bet
        game["result"] = "Нічия. Ставки повернено."
    else:
        if winner in users: users[winner]["balance"] += bet * 2
        game["result"] = "Ти переміг!" if winner in users else "Переміг суперник."
    for uid in (p1, p2):
        if uid in users:
            active_games.pop(uid, None)

def create_game(uid1, uid2=None, kind="rps", bot=False):
    gid = str(int(time.time() * 1000)) + str(random.randint(100, 999))
    p2 = BOT_ID if bot else uid2
    g = {"id": gid, "type": kind, "p1": uid1, "p2": p2, "bot": bot,
         "status": "playing", "bet": BET, "created": time.time(),
         "moves": {}, "board": [""] * 9 if kind == "ttt" else None,
         "turn": uid1, "dice": {}}
    users[uid1]["balance"] -= BET
    if not bot:
        users[uid2]["balance"] -= BET
    games[gid] = g
    active_games[uid1] = gid
    if not bot:
        active_games[uid2] = gid
    if kind == "dice":
        g["dice"][uid1] = random.randint(1, 6)
        g["dice"][p2] = random.randint(1, 6)
        if g["dice"][uid1] == g["dice"][p2]: settle(g, None)
        else: settle(g, uid1 if g["dice"][uid1] > g["dice"][p2] else p2)
    elif bot and kind in ("rps", "coin"):
        g["moves"][p2] = random.choice(["rock", "paper", "scissors"] if kind == "rps" else ["heads", "tails"])
    return g

def match_queue():
    while queue:
        uid, kind, started = queue[0]
        if uid not in users or uid in active_games:
            queue.pop(0)
            continue
        opponent_index = next((i for i, item in enumerate(queue[1:], 1)
                              if item[0] != uid and item[1] == kind and item[0] in users
                              and item[0] not in active_games), None)
        if opponent_index is None:
            break
        uid2, _, _ = queue.pop(opponent_index)
        queue.pop(0)
        if users[uid]["balance"] >= BET and users[uid2]["balance"] >= BET:
            create_game(uid, uid2, kind, False)
        else:
            if users[uid]["balance"] >= BET: queue.insert(0, (uid, kind, time.time()))
            if users[uid2]["balance"] >= BET: queue.append((uid2, kind, time.time()))
    now = time.time()
    for item in list(queue):
        uid, kind, started = item
        if now - started >= 10:
            queue.remove(item)
            if uid in users and uid not in active_games and users[uid]["balance"] >= BET:
                create_game(uid, kind=kind, bot=True)

@app.get("/")
def home():
    return send_from_directory("static", "index.html")

@app.get("/health")
def health():
    return jsonify({"ok": True})

@app.post("/api/auth")
def auth():
    u = user_from_request()
    if not u: return jsonify({"error": "Не вдалося перевірити Telegram. Відкрий гру через бота в Telegram."}), 401
    with lock:
        return jsonify({"user": {"id": u["id"], "name": u["name"], "balance": u["balance"]}})

@app.post("/api/state")
def state():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    with lock:
        gid = active_games.get(u["id"])
        g = games.get(gid) if gid else None
        waiting = any(x[0] == u["id"] for x in queue)
        return jsonify({"user": {"id": u["id"], "name": u["name"], "balance": u["balance"]},
                        "game": public_game(g, u["id"]) if g else None, "searching": waiting})

@app.post("/api/daily")
def daily():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    with lock:
        now = int(time.time())
        if now - u["daily"] < 86400:
            return jsonify({"ok": False, "message": "Бонус уже отримано. Повертайся завтра.", "balance": u["balance"]})
        u["daily"] = now
        u["balance"] += 100
        return jsonify({"ok": True, "message": "+100 монет отримано!", "balance": u["balance"]})

@app.post("/api/search")
def search():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    data = request.get_json(silent=True) or {}
    kind = data.get("type", "rps")
    if kind not in ("dice", "rps", "coin", "ttt"): return jsonify({"error": "Невідома гра"}), 400
    with lock:
        if u["id"] in active_games: return jsonify({"ok": True})
        if u["balance"] < BET: return jsonify({"error": "Недостатньо монет. Забери щоденний бонус."}), 400
        queue[:] = [x for x in queue if x[0] != u["id"]]
        queue.append((u["id"], kind, time.time()))
        match_queue()
        return jsonify({"ok": True})

@app.post("/api/cancel-search")
def cancel_search():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    with lock:
        queue[:] = [x for x in queue if x[0] != u["id"]]
    return jsonify({"ok": True})

@app.post("/api/status")
def status():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    with lock:
        match_queue()
        gid = active_games.get(u["id"])
        g = games.get(gid) if gid else None
        return jsonify({"user": {"id": u["id"], "name": u["name"], "balance": u["balance"]},
                        "game": public_game(g, u["id"]) if g else None,
                        "searching": any(x[0] == u["id"] for x in queue)})

@app.post("/api/move")
def move():
    u = user_from_request()
    if not u: return jsonify({"error": "Помилка авторизації"}), 401
    data = request.get_json(silent=True) or {}
    move_value = data.get("move")
    with lock:
        gid = active_games.get(u["id"])
        g = games.get(gid) if gid else None
        if not g or g["status"] != "playing": return jsonify({"error": "Гру не знайдено"}), 404
        kind = g["type"]
        if kind in ("rps", "coin"):
            allowed = ["rock", "paper", "scissors"] if kind == "rps" else ["heads", "tails"]
            if move_value not in allowed: return jsonify({"error": "Неправильний хід"}), 400
            g["moves"][u["id"]] = move_value
            if g["bot"]:
                bot_move = g["moves"][BOT_ID]
                if kind == "rps":
                    if move_value == bot_move: winner = None
                    elif (move_value, bot_move) in [("rock","scissors"),("paper","rock"),("scissors","paper")]: winner = u["id"]
                    else: winner = BOT_ID
                    g["result"] = f"Твій вибір: {move_value}. Бот: {bot_move}."
                else:
                    result = random.choice(["heads", "tails"])
                    winner = u["id"] if move_value == result else BOT_ID
                    g["result"] = f"Випало: {'орел' if result == 'heads' else 'решка'}."
                settle(g, winner)
            elif len(g["moves"]) == 2:
                a, b = g["p1"], g["p2"]
                ma, mb = g["moves"][a], g["moves"][b]
                if kind == "rps":
                    if ma == mb: winner = None
                    elif (ma, mb) in [("rock","scissors"),("paper","rock"),("scissors","paper")]: winner = a
                    else: winner = b
                    g["result"] = f"{users[a]['name']}: {ma}; {users[b]['name']}: {mb}."
                else:
                    winner = a if ma == mb else b
                    g["result"] = f"Вибір гравців: {ma} / {mb}."
                settle(g, winner)
        elif kind == "ttt":
            if not isinstance(move_value, int) or move_value < 0 or move_value > 8: return jsonify({"error": "Неправильна клітинка"}), 400
            if g["turn"] != u["id"] or g["board"][move_value]: return jsonify({"error": "Зараз не твій хід"}), 400
            symbol = "X" if u["id"] == g["p1"] else "O"
            g["board"][move_value] = symbol
            win = check_winner(g["board"])
            if win:
                settle(g, u["id"])
            elif all(g["board"]):
                settle(g, None)
            else:
                g["turn"] = g["p2"] if u["id"] == g["p1"] else g["p1"]
                if g["bot"] and g["turn"] == BOT_ID:
                    bot_cell = choose_bot_cell(g["board"])
                    g["board"][bot_cell] = "O"
                    win = check_winner(g["board"])
                    if win: settle(g, BOT_ID)
                    elif all(g["board"]): settle(g, None)
                    else: g["turn"] = u["id"]
        return jsonify({"ok": True, "game": public_game(g, u["id"]), "balance": u["balance"]})

def check_winner(b):
    lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    for a,b1,c in lines:
        if b[a] and b[a] == b[b1] == b[c]: return b[a]
    return None

def choose_bot_cell(board):
    empty = [i for i, v in enumerate(board) if not v]
    for symbol in ("O", "X"):
        for i in empty:
            copy = board[:]
            copy[i] = symbol
            if check_winner(copy): return i
    if 4 in empty: return 4
    return random.choice(empty)

def poll_updates():
    offset = None
    while True:
        try:
            params = {"timeout": 25}
            if offset is not None: params["offset"] = offset
            data = requests.get(f"{API}/getUpdates", params=params, timeout=35).json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message", {})
                chat = msg.get("chat", {}).get("id")
                if not chat: continue
                text_msg = msg.get("text", "")
                if text_msg.startswith("/start"):
                    keyboard = {"inline_keyboard": [[{"text": "🎮 Відкрити GameHub", "web_app": {"url": WEBAPP_URL}}]]} if WEBAPP_URL.startswith("https://") else None
                    payload = {"chat_id": chat, "text": "Ласкаво просимо до GameHub! Натисни кнопку нижче, щоб відкрити ігри."}
                    if keyboard: payload["reply_markup"] = keyboard
                    else: payload["text"] += "\nМіні-застосунок ще налаштовується. Спробуй пізніше."
                    tg("sendMessage", payload)
                elif text_msg.startswith("/help"):
                    tg("sendMessage", {"chat_id": chat, "text": "Натисни /start, щоб відкрити GameHub."})
        except Exception as e:
            print("Polling error:", e)
            time.sleep(5)

if BOT_TOKEN:
    threading.Thread(target=poll_updates, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
