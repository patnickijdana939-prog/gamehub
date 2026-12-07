import os, time, json, hmac, hashlib, urllib.parse, threading, random
from datetime import datetime, timezone
import requests
from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__, static_folder="static")
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "").strip().rstrip("/")
API = f"https://api.telegram.org/bot{BOT_TOKEN}" if BOT_TOKEN else ""
BOT_ID = -1
START_BALANCE = 1000
ALLOWED_BETS = (50, 100, 250, 500)
users, games, queue, active_games = {}, {}, [], {}
lock = threading.RLock()


def tg(method, payload=None, timeout=25):
    if not API: return {}
    try:
        return requests.post(f"{API}/{method}", json=payload or {}, timeout=timeout).json()
    except Exception as exc:
        print("Telegram API error:", exc)
        return {}


def ensure_user(tg_user):
    uid = int(tg_user["id"])
    name = (tg_user.get("first_name") or "Игрок")
    if tg_user.get("last_name"): name += " " + tg_user["last_name"]
    if uid not in users:
        users[uid] = {"id": uid, "name": name, "balance": START_BALANCE, "daily": [], "streak": 0, "rating": 1000, "wins": 0, "losses": 0, "draws": 0}
    else: users[uid]["name"] = name
    return users[uid]


def validate_init_data(init_data):
    if not BOT_TOKEN or not init_data: return None
    try:
        vals = dict(urllib.parse.parse_qsl(init_data, keep_blank_values=True))
        received_hash = vals.pop("hash", "")
        if not received_hash: return None
        data_check = "\n".join(f"{k}={v}" for k, v in sorted(vals.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret, data_check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash): return None
        if time.time() - int(vals.get("auth_date", "0")) > 86400: return None
        return json.loads(vals["user"])
    except Exception: return None


def user_from_request():
    data = request.get_json(silent=True) or {}
    tg_user = validate_init_data(data.get("initData", ""))
    return ensure_user(tg_user) if tg_user else None


def public_game(g, uid):
    other = g["p2"] if uid == g["p1"] else g["p1"]
    return {"id": g["id"], "type": g["type"], "status": g["status"],
            "opponent": "GameHub Бот" if other == BOT_ID else users.get(other, {}).get("name", "Соперник"),
            "bot": g["bot"], "turn": g.get("turn"), "board": g.get("board"),
            "moves": g.get("moves", {}), "result": ("Ты победил! Банк: " + str(g["bet"] * 2) + " монет." if g.get("winner") == uid else "Ничья! Ставки возвращены." if g.get("winner") is None and g.get("status") == "finished" else "Ты проиграл. Попробуй ещё раз!" if g.get("status") == "finished" else None), "winner": g.get("winner"),
            "my_symbol": "X" if uid == g["p1"] else "O", "bet": g["bet"],
            "my_dice": g.get("dice", {}).get(uid), "opponent_dice": g.get("dice", {}).get(other),
            "shots": g.get("shots"), "last_shot": g.get("last_shot"), "result_detail": g.get("result_detail"),
            "my_number": g.get("moves", {}).get(uid), "opponent_number": g.get("moves", {}).get(other),
            "treasure_found": g.get("treasure_found")}


def settle(g, winner):
    if g["status"] == "finished": return
    g["status"], g["winner"] = "finished", winner
    p1, p2, bet = g["p1"], g["p2"], g["bet"]
    if winner is None:
        for uid in (p1, p2):
            if uid in users:
                users[uid]["balance"] += bet
                users[uid]["draws"] = users[uid].get("draws", 0) + 1
                users[uid]["rating"] = users[uid].get("rating", 1000) + 5
        g["result"] = "Ничья! Ставки возвращены. Рейтинг +5."
    else:
        if winner in users:
            users[winner]["balance"] += bet * 2
            users[winner]["wins"] = users[winner].get("wins", 0) + 1
            users[winner]["rating"] = users[winner].get("rating", 1000) + 25
            loser = p2 if winner == p1 else p1
            if loser in users:
                users[loser]["losses"] = users[loser].get("losses", 0) + 1
                users[loser]["rating"] = max(0, users[loser].get("rating", 1000) - 10)
            g["result"] = "Ты победил! Банк " + str(bet * 2) + " монет. Рейтинг +25."
        else:
            if p1 in users:
                users[p1]["losses"] = users[p1].get("losses", 0) + 1
                users[p1]["rating"] = max(0, users[p1].get("rating", 1000) - 10)
            g["result"] = "В этот раз победил соперник. Рейтинг −10."


def create_game(uid1, uid2=None, kind="rps", bot=False, bet=50):
    gid = str(int(time.time() * 1000)) + str(random.randint(100, 999))
    p2 = BOT_ID if bot else uid2
    g = {"id": gid, "type": kind, "p1": uid1, "p2": p2, "bot": bot,
         "status": "playing", "bet": bet, "created": time.time(), "moves": {},
         "board": [""] * 9 if kind == "ttt" else None, "turn": uid1, "dice": {},
         "shots": {uid1: {"attempts": 0, "score": 0}, p2: {"attempts": 0, "score": 0}} if kind == "basketball" else None}
    users[uid1]["balance"] -= bet
    if not bot: users[uid2]["balance"] -= bet
    games[gid] = g
    active_games[uid1] = gid
    if not bot: active_games[uid2] = gid
    if kind == "dice":
        g["dice"] = {uid1: random.randint(1, 6), p2: random.randint(1, 6)}
        if g["dice"][uid1] == g["dice"][p2]: settle(g, None)
        else: settle(g, uid1 if g["dice"][uid1] > g["dice"][p2] else p2)
    elif bot and kind == "rps": g["moves"][p2] = random.choice(["rock", "paper", "scissors"])
    elif bot and kind == "coin": g["moves"][p2] = random.choice(["heads", "tails"])
    elif bot and kind == "number": g["moves"][p2] = random.randint(1, 10)
    elif bot and kind == "duel": g["moves"][p2] = random.choice(["attack", "defend", "feint"])
    elif kind == "treasure":
        g["treasure_cell"] = random.randint(0, 8)
    elif kind == "basketball" and bot:
        g["shots"][p2] = {"attempts": 5, "score": sum(random.random() < .62 for _ in range(5))}
    return g


def has_playing_game(uid):
    gid = active_games.get(uid)
    game = games.get(gid) if gid else None
    return bool(game and game.get("status") == "playing")


def match_queue():
    while queue:
        first = queue[0]
        uid, kind, bet, started = first["uid"], first["type"], first["bet"], first["started"]
        if uid not in users or has_playing_game(uid):
            queue.pop(0); continue
        idx = None if kind == "treasure" else next((i for i, x in enumerate(queue[1:], 1) if x["uid"] != uid and x["type"] == kind and x["bet"] == bet and x["uid"] in users and not has_playing_game(x["uid"])), None)
        if idx is None: break
        second = queue.pop(idx); queue.pop(0)
        if users[uid]["balance"] >= bet and users[second["uid"]]["balance"] >= bet:
            create_game(uid, second["uid"], kind, False, bet)
    now = time.time()
    for item in list(queue):
        if now - item["started"] >= 10:
            queue.remove(item)
            uid = item["uid"]
            if uid in users and not has_playing_game(uid) and users[uid]["balance"] >= item["bet"]:
                create_game(uid, kind=item["type"], bot=True, bet=item["bet"])


def check_winner(board):
    lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
    for a,b,c in lines:
        if board[a] and board[a] == board[b] == board[c]: return board[a]
    return None


def choose_bot_cell(board):
    empty = [i for i,v in enumerate(board) if not v]
    for symbol in ("O", "X"):
        for i in empty:
            test = board[:]; test[i] = symbol
            if check_winner(test): return i
    if 4 in empty: return 4
    return random.choice(empty)


@app.get("/")
def home(): return send_from_directory("static", "index.html")

@app.get("/health")
def health(): return jsonify({"ok": True})


@app.post("/api/auth")
def auth():
    u = user_from_request()
    if not u: return jsonify({"error": "Открой игру через Telegram-бота."}), 401
    with lock: return jsonify({"user": {"id":u["id"],"name":u["name"],"balance":u["balance"],"rating":u.get("rating",1000)}})


@app.post("/api/state")
def state():
    u = user_from_request()
    if not u: return jsonify({"error": "Ошибка авторизации"}), 401
    with lock:
        gid = active_games.get(u["id"]); g = games.get(gid) if gid else None
        waiting = any(x["uid"] == u["id"] for x in queue)
        return jsonify({"user":{"id":u["id"],"name":u["name"],"balance":u["balance"],"rating":u.get("rating",1000)},"game":public_game(g,u["id"]) if g else None,"searching":waiting})


@app.post("/api/leaderboard")
def leaderboard():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    with lock:
        rows = sorted(users.values(), key=lambda x: (x.get("rating",1000), x.get("wins",0)), reverse=True)[:20]
        return jsonify({"players":[{"name":x["name"],"rating":x.get("rating",1000),"wins":x.get("wins",0),"is_me":x["id"]==u["id"]} for x in rows]})


@app.post("/api/calendar")
def calendar():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    now = datetime.now(timezone.utc)
    rewards = [100, 150, 200, 250, 300, 400, 500]
    today = now.date().isoformat()
    return jsonify({"year":now.year,"month":now.month,"claimed":u["daily"],"streak":u["streak"],"rewards":rewards,"today_claimed":today in u["daily"],"rating":u.get("rating",1000)})


@app.post("/api/daily")
def daily():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    today = datetime.now(timezone.utc).date().isoformat()
    yesterday = (datetime.now(timezone.utc).date()).fromordinal(datetime.now(timezone.utc).date().toordinal()-1).isoformat()
    with lock:
        if today in u["daily"]: return jsonify({"ok":False,"message":"Награда за сегодня уже получена.","balance":u["balance"]})
        u["streak"] = (u["streak"] % 7) + 1 if yesterday in u["daily"] else 1
        rewards = [100, 150, 200, 250, 300, 400, 500]
        reward = rewards[min(u["streak"] - 1, 6)]
        u["daily"].append(today); u["balance"] += reward
        return jsonify({"ok":True,"message":f"+{reward} монет! День серии: {u['streak']}","balance":u["balance"],"reward":reward,"streak":u["streak"]})


@app.post("/api/search")
def search():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    data = request.get_json(silent=True) or {}; kind = data.get("type", "rps")
    try: bet = int(data.get("bet", 50))
    except (ValueError, TypeError): bet = 0
    if kind not in ("dice","rps","coin","ttt","basketball","number","duel","treasure"): return jsonify({"error":"Неизвестная игра"}), 400
    if bet not in ALLOWED_BETS: return jsonify({"error":"Выбери одну из доступных ставок."}), 400
    with lock:
        if has_playing_game(u["id"]): return jsonify({"error":"Сначала заверши текущую игру."}), 400
        active_games.pop(u["id"], None)
        if u["balance"] < bet: return jsonify({"error":"Недостаточно монет для этой ставки."}), 400
        queue[:] = [x for x in queue if x["uid"] != u["id"]]
        queue.append({"uid":u["id"],"type":kind,"bet":bet,"started":time.time()})
        match_queue()
        gid = active_games.get(u["id"]); g = games.get(gid) if gid else None
        return jsonify({"ok":True,"game":public_game(g,u["id"]) if g else None,"balance":u["balance"],"rating":u.get("rating",1000)})


@app.post("/api/cancel-search")
def cancel_search():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    with lock: queue[:] = [x for x in queue if x["uid"] != u["id"]]
    return jsonify({"ok":True})


@app.post("/api/status")
def status():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    with lock:
        match_queue(); gid=active_games.get(u["id"]); g=games.get(gid) if gid else None
        return jsonify({"user":{"id":u["id"],"name":u["name"],"balance":u["balance"],"rating":u.get("rating",1000)},"game":public_game(g,u["id"]) if g else None,"searching":any(x["uid"]==u["id"] for x in queue)})


@app.post("/api/move")
def move():
    u = user_from_request()
    if not u: return jsonify({"error":"Ошибка авторизации"}), 401
    data=request.get_json(silent=True) or {}; value=data.get("move")
    with lock:
        gid=active_games.get(u["id"]); g=games.get(gid) if gid else None
        if not g or g["status"]!="playing": return jsonify({"error":"Игра не найдена"}),404
        kind=g["type"]; opponent=g["p2"] if u["id"]==g["p1"] else g["p1"]
        if kind in ("rps","coin","duel"):
            if u["id"] in g["moves"]: return jsonify({"error":"Твой выбор уже принят. Ожидай соперника."}),400
            allowed=["rock","paper","scissors"] if kind=="rps" else (["heads","tails"] if kind=="coin" else ["attack","defend","feint"])
            if value not in allowed: return jsonify({"error":"Неверный ход"}),400
            g["moves"][u["id"]]=value
            if g["bot"]:
                botmove=g["moves"][BOT_ID]
                if kind in ("rps", "duel"):
                    rules = [("rock","scissors"),("paper","rock"),("scissors","paper")] if kind=="rps" else [("attack","feint"),("feint","defend"),("defend","attack")]
                    winner=None if value==botmove else (u["id"] if (value,botmove) in rules else BOT_ID)
                    labels={"rock":"камень","paper":"бумага","scissors":"ножницы","attack":"атака","defend":"защита","feint":"обманный манёвр"}
                    g["result_detail"]=f"Твой выбор: {labels[value]}. Бот: {labels[botmove]}."
                else:
                    toss=random.choice(["heads","tails"]); winner=u["id"] if value==toss else BOT_ID
                    g["result_detail"]=f"Выпало: {'орёл' if toss=='heads' else 'решка'}."
                settle(g,winner)
            elif len(g["moves"])==2:
                a,b=g["p1"],g["p2"]; ma,mb=g["moves"][a],g["moves"][b]
                if kind in ("rps", "duel"):
                    rules = [("rock","scissors"),("paper","rock"),("scissors","paper")] if kind=="rps" else [("attack","feint"),("feint","defend"),("defend","attack")]
                    winner=None if ma==mb else (a if (ma,mb) in rules else b)
                    labels={"rock":"камень","paper":"бумага","scissors":"ножницы","attack":"атака","defend":"защита","feint":"обманный манёвр"}
                    g["result_detail"]=f"Твой выбор: {labels[ma]}. Соперник: {labels[mb]}."
                else:
                    toss=random.choice(["heads","tails"]); ca=a if ma==toss else None; cb=b if mb==toss else None
                    winner=ca if ca and not cb else cb if cb and not ca else None
                    g["result_detail"]=f"Монета показала: {'орёл' if toss=='heads' else 'решка'}."
                settle(g,winner)
        elif kind=="ttt":
            if not isinstance(value,int) or value<0 or value>8: return jsonify({"error":"Неверная клетка"}),400
            if g["turn"]!=u["id"] or g["board"][value]: return jsonify({"error":"Сейчас не твой ход"}),400
            g["board"][value]="X" if u["id"]==g["p1"] else "O"
            win=check_winner(g["board"])
            if win: settle(g,u["id"])
            elif all(g["board"]): settle(g,None)
            else:
                g["turn"]=opponent
                if g["bot"] and g["turn"]==BOT_ID:
                    cell=choose_bot_cell(g["board"]); g["board"][cell]="O"
                    if check_winner(g["board"]): settle(g,BOT_ID)
                    elif all(g["board"]): settle(g,None)
                    else: g["turn"]=u["id"]
        elif kind=="basketball":
            if value!="shoot": return jsonify({"error":"Сделай бросок"}),400
            if not g["bot"] and g["turn"]!=u["id"]: return jsonify({"error":"Сейчас ход соперника"}),400
            shot=g["shots"][u["id"]]
            if shot["attempts"]>=5: return jsonify({"error":"Все броски уже выполнены"}),400
            shot["attempts"]+=1
            scored=random.random()<.62; shot["score"]+=int(scored)
            g["last_shot"]="Влучив! 🏀" if scored else "Мимо кольца!"
            if g["bot"]:
                if shot["attempts"]==5:
                    bs=g["shots"][BOT_ID]["score"]
                    settle(g,u["id"] if shot["score"]>bs else BOT_ID if shot["score"]<bs else None)
            else:
                if shot["attempts"]==5 and g["shots"][opponent]["attempts"]==5:
                    settle(g,u["id"] if shot["score"]>g["shots"][opponent]["score"] else opponent if shot["score"]<g["shots"][opponent]["score"] else None)
                else: g["turn"]=opponent
        elif kind=="treasure":
            if u["id"] in g["moves"]: return jsonify({"error":"Ты уже открыл клетку."}),400
            try: cell=int(value)
            except (ValueError,TypeError): cell=-1
            if cell < 0 or cell > 8: return jsonify({"error":"Выбери одну из девяти клеток."}),400
            g["moves"][u["id"]]=cell
            g["treasure_found"] = cell == g.get("treasure_cell")
            if g["treasure_found"]:
                g["result_detail"]="Ты нашёл сундук с сокровищами!"
                settle(g,u["id"])
            else:
                g["result_detail"]="В этой клетке ловушка. Попробуй ещё раз в следующем раунде!"
                settle(g,BOT_ID)
        elif kind=="number":
            if u["id"] in g["moves"]: return jsonify({"error":"Твоё число уже принято. Ожидай соперника."}),400
            try: number=int(value)
            except (ValueError,TypeError): number=0
            if number<1 or number>10: return jsonify({"error":"Выбери число от 1 до 10"}),400
            g["moves"][u["id"]]=number
            if g["bot"]:
                secret=random.randint(1,10); botn=g["moves"][BOT_ID]
                diff=abs(number-secret); botdiff=abs(botn-secret)
                settle(g,u["id"] if diff<botdiff else BOT_ID if botdiff<diff else None)
                g["result_detail"]=f"Загаданное число: {secret}. Ты выбрал {number}, бот — {botn}."
            elif len(g["moves"])==2:
                secret=random.randint(1,10); a,b=g["p1"],g["p2"]
                da,db=abs(g["moves"][a]-secret),abs(g["moves"][b]-secret)
                settle(g,a if da<db else b if db<da else None)
                g["result_detail"]=f"Загаданное число: {secret}. Ваши числа: {g['moves'][a]} и {g['moves'][b]}."
        return jsonify({"ok":True,"game":public_game(g,u["id"]),"balance":u["balance"],"rating":u.get("rating",1000)})


def poll_updates():
    offset=None
    while True:
        try:
            params={"timeout":25}
            if offset is not None: params["offset"]=offset
            data=requests.get(f"{API}/getUpdates",params=params,timeout=35).json()
            for upd in data.get("result",[]):
                offset=upd["update_id"]+1; msg=upd.get("message",{}); chat=msg.get("chat",{}).get("id")
                if not chat: continue
                txt=msg.get("text","")
                if txt.startswith("/start"):
                    keyboard={"inline_keyboard":[[{"text":"🎮 Открыть GameHub","web_app":{"url":WEBAPP_URL}}]]} if WEBAPP_URL.startswith("https://") else None
                    payload={"chat_id":chat,"text":"Добро пожаловать в GameHub! Нажми кнопку ниже, чтобы открыть игры."}
                    if keyboard: payload["reply_markup"]=keyboard
                    else: payload["text"]+="\nМини-приложение ещё настраивается. Проверь WEBAPP_URL."
                    tg("sendMessage",payload)
                elif txt.startswith("/help"): tg("sendMessage",{"chat_id":chat,"text":"Нажми /start, чтобы открыть GameHub."})
        except Exception as exc:
            print("Polling error:",exc); time.sleep(5)


if BOT_TOKEN:
    threading.Thread(target=poll_updates,daemon=True).start()

if __name__=="__main__": app.run(host="0.0.0.0",port=int(os.getenv("PORT","10000")))
