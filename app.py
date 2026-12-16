import os, json, time, random, secrets, threading, urllib.request
from flask import Flask, jsonify, request, send_from_directory
import chess

app = Flask(__name__)
ROOMS, LOCK = {}, threading.Lock()
SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "")  # opsiyonel: Google Apps Script kayıt servisi
PROMO = {"q": chess.QUEEN, "r": chess.ROOK, "b": chess.BISHOP, "n": chess.KNIGHT}


# ---------------------------------------------------------------- bilgisayar (motor)
MATE = 100000
VAL = {1: 100, 2: 320, 3: 330, 4: 500, 5: 900, 6: 0}
# seviye: (maks derinlik, maks süre sn, hata payı puan, rastgele hamle ihtimali)
LEVELS = {1: (1, 1.0, 120, 0.35), 2: (2, 2.0, 30, 0.08), 3: (3, 4.0, 0, 0),
          4: (4, 7.0, 0, 0), 5: (6, 12.0, 0, 0)}


class Stop(Exception):
    pass


def tick(ctx):
    ctx["n"] += 1
    if ctx["n"] % 200 == 0 and time.time() > ctx["end"]:
        raise Stop


def evaluate(b):
    s, pm = 0, b.piece_map()
    endg = len(pm) <= 12
    for q, p in pm.items():
        f, r = chess.square_file(q), chess.square_rank(q)
        c = 3.5 - max(abs(f - 3.5), abs(r - 3.5))
        adv = r if p.color else 7 - r
        t, v = p.piece_type, VAL[p.piece_type]
        if t == 1: v += adv * 8 + c * 6
        elif t in (2, 3): v += c * 12
        elif t == 4: v += 10 if adv == 6 else 0
        elif t == 5: v += c * 3
        else: v += c * 10 if endg else -c * 10 + (15 if adv == 0 else 0)
        s += v if p.color else -v
    return s if b.turn else -s


def order(b, moves):
    def key(m):
        s = 0
        if b.is_capture(m):
            v, a = b.piece_at(m.to_square), b.piece_at(m.from_square)
            s = 10000 + 10 * (VAL[v.piece_type] if v else 100) - VAL[a.piece_type]
        if m.promotion:
            s += 9000
        return -s
    return sorted(moves, key=key)


def quiesce(b, alpha, beta, d, ctx):
    tick(ctx)
    stand = evaluate(b)
    if d == 0 or stand >= beta:
        return stand
    alpha = max(alpha, stand)
    for m in order(b, [m for m in b.legal_moves if b.is_capture(m) or m.promotion]):
        b.push(m)
        s = -quiesce(b, -beta, -alpha, d - 1, ctx)
        b.pop()
        if s >= beta:
            return s
        alpha = max(alpha, s)
    return alpha


def negamax(b, d, alpha, beta, ply, ctx):
    tick(ctx)
    if b.halfmove_clock >= 100 or b.is_insufficient_material():
        return 0
    if d <= 0:
        if b.is_check() and not any(b.legal_moves):
            return -MATE + ply
        return quiesce(b, alpha, beta, 4, ctx)
    moves = list(b.legal_moves)
    if not moves:
        return -MATE + ply if b.is_check() else 0
    best = -MATE
    for m in order(b, moves):
        b.push(m)
        s = -negamax(b, d - 1, -beta, -alpha, ply + 1, ctx)
        b.pop()
        best = max(best, s)
        alpha = max(alpha, s)
        if alpha >= beta:
            break
    return best


def best_move(board, level):
    depth, secs, noise, rnd = LEVELS[level]
    b = board.copy(stack=False)
    moves = order(b, list(b.legal_moves))
    if random.random() < rnd:
        return random.choice(moves)
    ctx = {"n": 0, "end": time.time() + secs}
    scored = [(0, m) for m in moves]
    for d in range(1, depth + 1):
        cur, top = [], -MATE
        try:
            for m in moves:
                lo = -MATE if noise else top
                b.push(m)
                s = -negamax(b, d - 1, -MATE, -lo, 1, ctx)
                b.pop()
                cur.append((s, m))
                top = max(top, s)
        except Stop:
            break
        scored = cur
        moves = [m for s, m in sorted(cur, key=lambda x: -x[0])]
    top = max(s for s, _ in scored)
    if noise:
        return random.choice([m for s, m in scored if s >= top - noise])
    return max(scored, key=lambda x: x[0])[1]


def maybe_ai(code, r):
    """Sıra bilgisayardaysa arka planda hamle hesaplat. LOCK altında çağrılır."""
    b = r["board"]
    if not r["ai"] or r["thinking"] or b.is_game_over():
        return
    if r["players"].get("w" if b.turn else "b") != r["aipid"]:
        return
    r["thinking"] = True
    threading.Thread(target=run_ai, args=(code, b.copy(), r["ai"]), daemon=True).start()


def run_ai(code, board, level):
    try:
        mv = best_move(board, level)
    except Exception:
        mv = random.choice(list(board.legal_moves))
    with LOCK:
        r = ROOMS.get(code)
        if not r:
            return
        r["thinking"] = False
        b = r["board"]
        if len(b.move_stack) == len(board.move_stack) and mv in b.legal_moves:
            r["moves"].append(b.san(mv))
            b.push(mv)
            end_check(code, r)


# ---------------------------------------------------------------- oda mantığı
def log_game(code, result, moves):
    if not SCRIPT_URL:
        return
    def send():
        try:
            data = json.dumps({"room": code, "result": result, "moves": moves}).encode()
            urllib.request.urlopen(urllib.request.Request(SCRIPT_URL, data, {"Content-Type": "text/plain"}), timeout=10)
        except Exception:
            pass
    threading.Thread(target=send, daemon=True).start()


def end_check(code, r):
    b = r["board"]
    if b.is_game_over() and not r["logged"]:
        r["logged"] = True
        log_game(code, b.result(), " ".join(r["moves"]))


def room_of(code):
    r = ROOMS.get(code or "")
    if r:
        r["t"] = time.time()
    return r


def sq(s):
    return chess.square_name(s)


def view(r, pid):
    b = r["board"]
    you = next((c for c, p in r["players"].items() if p == pid), None)
    legal = {}
    for m in b.legal_moves:
        legal.setdefault(sq(m.from_square), []).append(sq(m.to_square))
    pinned = [sq(s) for s in chess.SQUARES
              if (p := b.piece_at(s)) and p.color == b.turn and b.is_pinned(b.turn, s)]
    result = "mat" if b.is_checkmate() else ("berabere" if b.is_game_over() else None)
    return {
        "fen": b.fen(), "turn": "w" if b.turn else "b", "you": you, "ai": r["ai"],
        "waiting": len(r["players"]) < 2, "legal": legal, "pinned": pinned,
        "kingSq": sq(b.king(b.turn)) if b.is_check() else None,
        "result": result,
        "last": [sq(b.peek().from_square), sq(b.peek().to_square)] if b.move_stack else [],
    }


@app.get("/")
def index():
    return send_from_directory(app.root_path, "index.html")


ASSETS = {"favicon.svg", "favicon.ico", "apple-touch-icon.png", "icon-192.png",
          "icon-512.png", "icon-maskable-512.png", "manifest.json"}


@app.get("/<name>")
def asset(name):
    if name in ASSETS:
        return send_from_directory(app.root_path, name)
    return "", 404


@app.post("/api/create")
def create():
    d = request.get_json(silent=True) or {}
    with LOCK:
        for c in [c for c, r in ROOMS.items() if time.time() - r["t"] > 6 * 3600]:
            del ROOMS[c]
        code = f"{random.randint(0, 999999):06d}"
        while code in ROOMS:
            code = f"{random.randint(0, 999999):06d}"
        pid = secrets.token_hex(8)
        r = {"board": chess.Board(), "players": {"w": pid}, "t": time.time(), "moves": [],
             "logged": False, "ai": 0, "aipid": None, "thinking": False}
        lvl = d.get("ai")
        if isinstance(lvl, int) and lvl in LEVELS:
            r["ai"], r["aipid"] = lvl, secrets.token_hex(8)
            r["players"]["b"] = r["aipid"]
        ROOMS[code] = r
    return jsonify(code=code, pid=pid)


@app.post("/api/join")
def join():
    d = request.get_json(silent=True) or {}
    with LOCK:
        r = room_of(str(d.get("code", "")))
        if not r:
            return jsonify(error="Böyle bir oda yok. Kodu kontrol et.")
        if "b" in r["players"]:
            return jsonify(error="Oda dolu.")
        pid = secrets.token_hex(8)
        r["players"]["b"] = pid
    return jsonify(code=d["code"], pid=pid)


@app.get("/api/state/<code>")
def state(code):
    with LOCK:
        r = room_of(code)
        if not r:
            return jsonify(error="yok"), 404
        return jsonify(view(r, request.args.get("pid")))


@app.post("/api/move")
def move():
    d = request.get_json(silent=True) or {}
    with LOCK:
        r = room_of(d.get("code"))
        if not r:
            return jsonify(error="Oda yok"), 404
        b = r["board"]
        c = "w" if b.turn else "b"
        if len(r["players"]) < 2 or r["players"].get(c) != d.get("pid"):
            return jsonify(error="Sıra sende değil"), 400
        try:
            fr, to = chess.parse_square(d["from"]), chess.parse_square(d["to"])
        except Exception:
            return jsonify(error="Geçersiz kare"), 400
        p = b.piece_at(fr)
        last = p and p.piece_type == chess.PAWN and chess.square_rank(to) in (0, 7)
        promo = PROMO.get(str(d.get("promo", "")), chess.QUEEN) if last else None
        mv = chess.Move(fr, to, promo)
        if mv not in b.legal_moves:
            return jsonify(error="Geçersiz hamle"), 400
        r["moves"].append(b.san(mv))
        b.push(mv)
        end_check(d["code"], r)
        maybe_ai(d["code"], r)
    return jsonify(ok=True)


@app.post("/api/rematch")
def rematch():
    d = request.get_json(silent=True) or {}
    with LOCK:
        r = room_of(d.get("code"))
        if r and d.get("pid") in r["players"].values() and r["board"].is_game_over():
            r["board"], r["moves"], r["logged"] = chess.Board(), [], False
            r["players"] = {("b" if k == "w" else "w"): v for k, v in r["players"].items()}
            maybe_ai(d["code"], r)
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=True)

