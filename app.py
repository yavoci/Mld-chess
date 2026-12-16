import os, json, time, random, secrets, threading, urllib.request
from flask import Flask, jsonify, request, send_from_directory
import chess

app = Flask(__name__)
ROOMS, LOCK = {}, threading.Lock()
SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "")  # opsiyonel: Google Apps Script kayıt servisi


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
        "fen": b.fen(), "turn": "w" if b.turn else "b", "you": you,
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
    with LOCK:
        for c in [c for c, r in ROOMS.items() if time.time() - r["t"] > 6 * 3600]:
            del ROOMS[c]
        code = f"{random.randint(0, 999999):06d}"
        while code in ROOMS:
            code = f"{random.randint(0, 999999):06d}"
        pid = secrets.token_hex(8)
        ROOMS[code] = {"board": chess.Board(), "players": {"w": pid}, "t": time.time(), "moves": [], "logged": False}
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
        promo = chess.QUEEN if p and p.piece_type == chess.PAWN and chess.square_rank(to) in (0, 7) else None
        mv = chess.Move(fr, to, promo)
        if mv not in b.legal_moves:
            return jsonify(error="Geçersiz hamle"), 400
        r["moves"].append(b.san(mv))
        b.push(mv)
        if b.is_game_over() and not r["logged"]:
            r["logged"] = True
            log_game(d["code"], b.result(), " ".join(r["moves"]))
    return jsonify(ok=True)


@app.post("/api/rematch")
def rematch():
    d = request.get_json(silent=True) or {}
    with LOCK:
        r = room_of(d.get("code"))
        if r and d.get("pid") in r["players"].values() and r["board"].is_game_over():
            r["board"], r["moves"], r["logged"] = chess.Board(), [], False
            r["players"] = {("b" if k == "w" else "w"): v for k, v in r["players"].items()}
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 5000)), debug=True)
