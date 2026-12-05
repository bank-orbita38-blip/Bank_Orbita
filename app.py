import os
import sqlite3
import requests
from datetime import datetime, timedelta
from flask import Flask, render_template, request, jsonify, session

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "bank-orbita-secret-key-2026")

ORBITA_URL = os.environ.get("ORBITA_URL", "https://orbita-production-4549c989.up.railway.app")
DB_PATH = "bank_orbita.db"

# Kredit cədvəli (Max 5000 WON, min 10% faiz, 4 həftəlik ödəniş)
LOAN_TABLE = {
    500:  {"rate": 10, "total": 550,  "weekly": 137.5},
    1000: {"rate": 11, "total": 1110, "weekly": 277.5},
    1500: {"rate": 12, "total": 1680, "weekly": 420.0},
    2000: {"rate": 13, "total": 2260, "weekly": 565.0},
    2500: {"rate": 14, "total": 2850, "weekly": 712.5},
    3000: {"rate": 15, "total": 3450, "weekly": 862.5},
    3500: {"rate": 16, "total": 4060, "weekly": 1015.0},
    4000: {"rate": 17, "total": 4680, "weekly": 1170.0},
    4500: {"rate": 18, "total": 5310, "weekly": 1327.5},
    5000: {"rate": 19, "total": 5950, "weekly": 1487.5},
}

BANK_TERMS = [
    "1. Bütün əməliyyatlar ORBİTA ekosisteminin virtual WON balı üzərində aparılır; real pul və real kart məlumatı istifadə edilmir.",
    "2. Maksimum kredit məbləği 5,000 WON-dur. Minimum kredit faizi 10%-dir və məbləğ artdıqca 19%-ə qədər dəyişir. Kreditlər 4 həftəlik planla ödənilir.",
    "3. Əmanət (yatırım) 100 WON və üzəri məbləğlərdə açılır (500–5,000 WON cədvəli üzrə hər həftə sonu +1% WON gəlir). Razılaşdırılmış müddət bitdikdən sonra üzərinə əlavə faiz gəlmir.",
    "4. Aktiv (ödənilməmiş) krediti olan istifadəçi hesabdan çıxa və ya hesabını silə bilməz.",
    "5. Əgər istifadəçi tətbiqi silərsə/bağlayarsa, ORBİTA-da oyundan qazandığı ballar avtomatik olaraq ödənilməmiş kredit borcundan çıxılır.",
    "6. NİT KOİN yüksək riskli oyundur: qoyulan WON arta da bilər, sıfırlana da bilər."
]


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            code_pin TEXT NOT NULL,
            won_balance REAL DEFAULT 0,
            orbita_points REAL DEFAULT 0,
            nit_koin REAL DEFAULT 0,
            loan_remaining REAL DEFAULT 0,
            loan_weekly REAL DEFAULT 0,
            loan_weeks_left INTEGER DEFAULT 0,
            deposit_amount REAL DEFAULT 0,
            deposit_weekly_gain REAL DEFAULT 0,
            deposit_end_at TEXT DEFAULT NULL,
            is_deleted INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)
    cur.execute("""
        CREATE TABLE IF NOT EXISTS history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            category TEXT NOT NULL,
            description TEXT NOT NULL,
            amount REAL NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def add_history(username, category, description, amount):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO history (username, category, description, amount, created_at) VALUES (?, ?, ?, ?, ?)",
        (username, category, description, round(float(amount), 2), datetime.now().strftime("%d.%m.%Y %H:%M"))
    )
    conn.commit()
    conn.close()


def fetch_orbita_points(username):
    """ORBİTA platformasından istifadəçinin balını çəkməyə çalışır."""
    endpoints = [
        f"{ORBITA_URL}/api/user/{username}",
        f"{ORBITA_URL}/api/points/{username}",
        f"{ORBITA_URL}/api/balance/{username}",
    ]
    for url in endpoints:
        try:
            resp = requests.get(url, timeout=2)
            if resp.status_code == 200:
                data = resp.json()
                for key in ["points", "won", "balance", "score", "orbita_points"]:
                    if key in data and isinstance(data[key], (int, float)):
                        return float(data[key])
        except Exception:
            pass
    return None


def settle_expired_deposit(user):
    """Əmanət müddəti bitibsə, həftəlik faizləri hesablayıb balansa əlavə edir və müddət bitəndən sonra faizi dayandırır."""
    if user["deposit_amount"] > 0 and user["deposit_end_at"]:
        end_dt = datetime.fromisoformat(user["deposit_end_at"])
        now_dt = datetime.now()
        effective_now = min(now_dt, end_dt)
        start_dt = end_dt - timedelta(days=28)
        elapsed_days = max(0, (effective_now - start_dt).days)
        weeks_earned = min(4, elapsed_days // 7)

        if weeks_earned > 0:
            total_gain = round(weeks_earned * user["deposit_weekly_gain"], 2)
            new_balance = round(user["won_balance"] + user["deposit_amount"] + total_gain, 2)
            conn = get_db()
            cur = conn.cursor()
            cur.execute("""
                UPDATE users
                SET won_balance = ?, deposit_amount = 0, deposit_weekly_gain = 0, deposit_end_at = NULL
                WHERE id = ?
            """, (new_balance, user["id"]))
            conn.commit()
            conn.close()
            add_history(
                user["username"],
                "ƏMANƏT",
                f"Əmanət müddəti tamamlandı ({weeks_earned} həftə faiz: +{total_gain} WON). Müddət bitdiyi üçün əlavə faiz yazılmadı.",
                round(user["deposit_amount"] + total_gain, 2)
            )


def get_user_payload(username):
    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        return None
    settle_expired_deposit(user)
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    logs = cur.execute(
        "SELECT * FROM history WHERE username = ? ORDER BY id DESC LIMIT 30", (username,)
    ).fetchall()
    conn.close()

    return {
        "user": {
            "username": user["username"],
            "won_balance": round(user["won_balance"], 2),
            "orbita_points": round(user["orbita_points"], 2),
            "nit_koin": round(user["nit_koin"], 4),
            "loan_remaining": round(user["loan_remaining"], 2),
            "loan_weekly": round(user["loan_weekly"], 2),
            "loan_weeks_left": user["loan_weeks_left"],
            "deposit_amount": round(user["deposit_amount"], 2),
            "deposit_weekly_gain": round(user["deposit_weekly_gain"], 2),
            "deposit_end_at": user["deposit_end_at"],
            "is_deleted": bool(user["is_deleted"]),
        },
        "history": [dict(r) for r in logs],
        "loan_table": LOAN_TABLE,
        "terms": BANK_TERMS,
        "orbita_url": ORBITA_URL,
    }


@app.route("/")
def index():
    return render_template("index.html", orbita_url=ORBITA_URL)


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(force=True)
    username = (data.get("username") or "").strip()
    code_pin = (data.get("code_pin") or "").strip()
    synced_points = data.get("orbita_points")

    if not username or not code_pin:
        return jsonify({"ok": False, "message": "Ad və kodu daxil edin!"}), 400

    remote_pts = fetch_orbita_points(username)
    pts_value = float(remote_pts) if remote_pts is not None else (
        float(synced_points) if isinstance(synced_points, (int, float)) else 0.0
    )

    conn = get_db()
    cur = conn.cursor()
    existing = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if existing:
        if existing["is_deleted"]:
            conn.close()
            return jsonify({"ok": False, "message": "Bu hesab əvvəllər birdəfəlik silinib."}), 403
        if existing["code_pin"] != code_pin:
            conn.close()
            return jsonify({"ok": False, "message": "Kod (PIN) yanlışdır!"}), 401

        # ORBİTA-dan yeni bal gəlibsə balansa/oyun balına əlavə et
        new_orbita_pts = max(existing["orbita_points"], pts_value)
        diff = round(new_orbita_pts - existing["orbita_points"], 2)
        new_balance = existing["won_balance"]
        new_loan = existing["loan_remaining"]

        if diff > 0:
            if new_loan > 0:
                deduct = min(new_loan, diff)
                new_loan = round(new_loan - deduct, 2)
                rem = round(diff - deduct, 2)
                new_balance = round(new_balance + rem, 2)
                add_history(username, "BORC ÇIXIMI", f"ORBİTA balından {deduct} WON kredit borcundan çıxıldı.", -deduct)
            else:
                new_balance = round(new_balance + diff, 2)
                add_history(username, "ORBİTA SİNXRON", f"ORBİTA hesabından +{diff} WON bal köçürüldü.", diff)

        cur.execute(
            "UPDATE users SET won_balance = ?, orbita_points = ?, loan_remaining = ? WHERE id = ?",
            (new_balance, new_orbita_pts, new_loan, existing["id"])
        )
        conn.commit()
        conn.close()
    else:
        cur.execute("""
            INSERT INTO users (username, code_pin, won_balance, orbita_points, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (username, code_pin, pts_value, pts_value, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        add_history(username, "QEYDİYYAT", f"BANK Orbita hesabı açıldı (ORBİTA balı: {pts_value} WON).", pts_value)

    session["username"] = username
    return jsonify({"ok": True, "data": get_user_payload(username)})


@app.route("/api/state", methods=["GET"])
def api_state():
    username = session.get("username") or request.args.get("username", "").strip()
    if not username:
        return jsonify({"ok": False, "logged_in": False})
    payload = get_user_payload(username)
    if not payload or payload["user"]["is_deleted"]:
        return jsonify({"ok": False, "logged_in": False})
    return jsonify({"ok": True, "logged_in": True, "data": payload})


@app.route("/api/loan/take", methods=["POST"])
def api_take_loan():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun."}), 401

    data = request.get_json(force=True)
    amount = int(data.get("amount", 0))
    if amount not in LOAN_TABLE:
        return jsonify({"ok": False, "message": "Kredit məbləği 500 ilə 5,000 WON arasında 500-lük addımla olmalıdır."}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user["loan_remaining"] > 0:
        conn.close()
        return jsonify({"ok": False, "message": "Mövcud kredit borcunuz bağlanmadan yeni kredit verilmir."}), 400

    spec = LOAN_TABLE[amount]
    new_balance = round(user["won_balance"] + amount, 2)
    cur.execute("""
        UPDATE users
        SET won_balance = ?, loan_remaining = ?, loan_weekly = ?, loan_weeks_left = 4
        WHERE id = ?
    """, (new_balance, spec["total"], spec["weekly"], user["id"]))
    conn.commit()
    conn.close()

    add_history(
        username,
        "KREDİT",
        f"{amount} WON kredit götürüldü ({spec['rate']}% faiz, ümumi: {spec['total']} WON, həftəlik: {spec['weekly']} WON).",
        amount
    )
    return jsonify({"ok": True, "message": f"{amount} WON kredit hesabınıza köçürüldü!", "data": get_user_payload(username)})


@app.route("/api/loan/pay-weekly", methods=["POST"])
def api_pay_weekly():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun."}), 401

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user["loan_remaining"] <= 0:
        conn.close()
        return jsonify({"ok": False, "message": "Aktiv kredit borcunuz yoxdur."}), 400

    pay_amt = min(user["loan_remaining"], user["loan_weekly"])
    if user["won_balance"] < pay_amt:
        conn.close()
        return jsonify({"ok": False, "message": f"Balansınızda {pay_amt} WON yoxdur!"}), 400

    new_balance = round(user["won_balance"] - pay_amt, 2)
    new_rem = max(0.0, round(user["loan_remaining"] - pay_amt, 2))
    new_weeks = 0 if new_rem <= 0 else max(0, user["loan_weeks_left"] - 1)

    cur.execute("""
        UPDATE users
        SET won_balance = ?, loan_remaining = ?, loan_weekly = ?, loan_weeks_left = ?
        WHERE id = ?
    """, (new_balance, new_rem, 0 if new_rem <= 0 else user["loan_weekly"], new_weeks, user["id"]))
    conn.commit()
    conn.close()

    add_history(username, "KREDİT ÖDƏNİŞİ", f"Kredit üzrə {pay_amt} WON ödənildi. Qalan borc: {new_rem} WON.", -pay_amt)
    return jsonify({"ok": True, "message": f"{pay_amt} WON kredit ödənişi qəbul edildi.", "data": get_user_payload(username)})


@app.route("/api/deposit/create", methods=["POST"])
def api_create_deposit():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun."}), 401

    data = request.get_json(force=True)
    amount = float(data.get("amount", 0))
    if amount < 100 or amount > 5000:
        return jsonify({"ok": False, "message": "Əmanət məbləği minimum 100 WON, maksimum 5,000 WON olmalıdır."}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user["deposit_amount"] > 0:
        conn.close()
        return jsonify({"ok": False, "message": "Artıq aktiv əmanətiniz var. Bitməsini gözləyin."}), 400
    if user["won_balance"] < amount:
        conn.close()
        return jsonify({"ok": False, "message": "Balansınızda kifayət qədər WON yoxdur!"}), 400

    # Hər 100 WON-a həftəlik +1 WON (1%)
    weekly_gain = round((amount / 100.0) * 1.0, 2)
    end_at = (datetime.now() + timedelta(days=28)).isoformat()
    new_balance = round(user["won_balance"] - amount, 2)

    cur.execute("""
        UPDATE users
        SET won_balance = ?, deposit_amount = ?, deposit_weekly_gain = ?, deposit_end_at = ?
        WHERE id = ?
    """, (new_balance, amount, weekly_gain, end_at, user["id"]))
    conn.commit()
    conn.close()

    add_history(
        username,
        "ƏMANƏT YATIRILDI",
        f"{amount} WON əmanətə qoyuldu (həftəlik +{weekly_gain} WON, 4 həftəlik razılaşma; bitəndən sonra faiz gəlmir).",
        -amount
    )
    return jsonify({"ok": True, "message": f"{amount} WON əmanətə yerləşdirildi!", "data": get_user_payload(username)})


@app.route("/api/nitkoin/trade", methods=["POST"])
def api_nitkoin_trade():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun."}), 401

    data = request.get_json(force=True)
    action = data.get("action")  # "buy" və ya "sell"
    amount = float(data.get("amount", 0))
    price = float(data.get("price", 1.0))

    if amount <= 0 or price <= 0:
        return jsonify({"ok": False, "message": "Düzgün məbləğ və qiymət daxil edin."}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    if action == "buy":
        if user["won_balance"] < amount:
            conn.close()
            return jsonify({"ok": False, "message": "NİT KOİN-ə qoymaq üçün kifayət qədər WON yoxdur!"}), 400
        coins_bought = round(amount / price, 4)
        new_balance = round(user["won_balance"] - amount, 2)
        new_coins = round(user["nit_koin"] + coins_bought, 4)
        cur.execute("UPDATE users SET won_balance = ?, nit_koin = ? WHERE id = ?", (new_balance, new_coins, user["id"]))
        conn.commit()
        conn.close()
        add_history(username, "NİT KOİN AL", f"{amount} WON ilə {coins_bought} NİT KOİN alındı (qiymət: {price} WON).", -amount)
        return jsonify({"ok": True, "message": f"{coins_bought} NİT KOİN alındı! Qalxacaq ya batacaq? 🤣", "data": get_user_payload(username)})

    elif action == "sell":
        if user["nit_koin"] <= 0:
            conn.close()
            return jsonify({"ok": False, "message": "Satmaq üçün əlinizdə NİT KOİN yoxdur!"}), 400
        sell_coins = min(user["nit_koin"], amount)
        won_received = round(sell_coins * price, 2)
        new_coins = round(user["nit_koin"] - sell_coins, 4)
        new_balance = round(user["won_balance"] + won_received, 2)
        cur.execute("UPDATE users SET won_balance = ?, nit_koin = ? WHERE id = ?", (new_balance, new_coins, user["id"]))
        conn.commit()
        conn.close()
        add_history(username, "NİT KOİN SAT", f"{sell_coins} NİT KOİN satıldı və +{won_received} WON balansa əlavə edildi.", won_received)
        return jsonify({"ok": True, "message": f"+{won_received} WON balansınıza əlavə olundu!", "data": get_user_payload(username)})

    conn.close()
    return jsonify({"ok": False, "message": "Naməlum əməliyyat."}), 400


@app.route("/api/orbita/game-reward", methods=["POST"])
def api_orbita_game_reward():
    """ORBİTA-da oyundan qazanılan balı qəbul edir; borc varsa borcdan çıxır, yoxsa balansa əlavə edir."""
    data = request.get_json(force=True)
    username = (data.get("username") or session.get("username") or "").strip()
    points = float(data.get("points", 0))
    if not username or points <= 0:
        return jsonify({"ok": False, "message": "İstifadəçi adı və müsbət bal lazımdır."}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "message": "İstifadəçi tapılmadı."}), 404

    new_orbita_pts = round(user["orbita_points"] + points, 2)
    loan_rem = user["loan_remaining"]
    balance = user["won_balance"]

    if loan_rem > 0:
        deduct = min(loan_rem, points)
        loan_rem = round(loan_rem - deduct, 2)
        leftover = round(points - deduct, 2)
        balance = round(balance + leftover, 2)
        msg = f"ORBİTA oyunundan {points} bal gəldi: {deduct} WON kredit borcundan çıxıldı" + (f", +{leftover} WON balansa əlavə edildi." if leftover > 0 else ".")
    else:
        balance = round(balance + points, 2)
        msg = f"ORBİTA oyunundan +{points} WON balansınıza əlavə edildi!"

    cur.execute("""
        UPDATE users
        SET won_balance = ?, orbita_points = ?, loan_remaining = ?
        WHERE id = ?
    """, (balance, new_orbita_pts, loan_rem, user["id"]))
    conn.commit()
    conn.close()

    add_history(username, "ORBİTA OYUN BALI", msg, points)
    return jsonify({"ok": True, "message": msg, "data": get_user_payload(username)})


@app.route("/api/account/action", methods=["POST"])
def api_account_action():
    """3 nöqtə menyusundan 'Hesabdan çıx' və 'Hesabı sil' əməliyyatları."""
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Hesab tapılmadı."}), 401

    data = request.get_json(force=True)
    action = data.get("action")  # "logout" və ya "delete"

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "message": "İstifadəçi tapılmadı."}), 404

    # QEYD: Kredit götürən şəxs hesabdan çıxa və ya hesabı silə bilməz!
    if user["loan_remaining"] > 0:
        conn.close()
        return jsonify({
            "ok": False,
            "blocked_by_loan": True,
            "message": f"DİQQƏT..! SİZİN KREDİTİNİZ VAR ({user['loan_remaining']} WON). ÖDƏNİLMƏMİŞ HESAB SİLİNMİR və hesabdan çıxılmır!"
        }), 400

    if action == "logout":
        session.pop("username", None)
        conn.close()
        return jsonify({"ok": True, "message": "Hesabdan uğurla çıxıldı."})

    if action == "delete":
        cur.execute("UPDATE users SET is_deleted = 1, won_balance = 0 WHERE id = ?", (user["id"],))
        conn.commit()
        conn.close()
        add_history(username, "HESAB SİLİNDİ", "İstifadəçi hesabını birdəfəlik sildi.", 0)
        session.pop("username", None)
        return jsonify({"ok": True, "deleted": True, "message": "Hesabınız 1 dəfəlik silindi."})

    conn.close()
    return jsonify({"ok": False, "message": "Yanlış əməliyyat."}), 400


@app.route("/api/app/uninstalled", methods=["POST"])
def api_app_uninstalled():
    """Tətbiq silindikdə/bağlandıqda ORBİTA oyun balını kredit borcundan çıxır."""
    data = request.get_json(force=True)
    username = (data.get("username") or session.get("username") or "").strip()
    game_points = float(data.get("game_points", 0))

    if not username:
        return jsonify({"ok": False}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False}), 404

    # Tətbiq silinəndə ORBİTA oyun balını birləşdirib kredit borcundan çıx
    available_points = max(game_points, user["orbita_points"])
    deducted = 0.0
    new_loan = user["loan_remaining"]

    if new_loan > 0 and available_points > 0:
        deducted = min(new_loan, available_points)
        new_loan = round(new_loan - deducted, 2)
        cur.execute(
            "UPDATE users SET loan_remaining = ?, orbita_points = 0 WHERE id = ?",
            (new_loan, user["id"])
        )
        conn.commit()
        add_history(
            username,
            "TƏTBİQ SİLİNDİ / BORC AZALDI",
            f"Tətbiq bağlandı/silindi: ORBİTA oyunundan {deducted} WON kredit borcundan çıxıldı. Qalan borc: {new_loan} WON.",
            -deducted
        )

    conn.close()
    return jsonify({"ok": True, "deducted": deducted, "loan_remaining": new_loan})


init_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=True)
