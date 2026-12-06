import os
import sqlite3
import requests
from datetime import datetime
from flask import Flask, render_template, request, jsonify, session

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "bank-orbita-secret-key-2026")

ORBITA_URL = os.environ.get("ORBITA_URL", "https://orbita-production-4549c989.up.railway.app").rstrip("/")
DB_PATH = "bank_orbita.db"

# Kredit cədvəli (500 - 5000 WON)
LOAN_TABLE = {
    500: {"rate": 10, "total": 550, "weekly": 137.5},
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
    "1. Bütün əməliyyatlar ORBİTA ekosisteminin virtual WON balansı üzərində aparılır; real pul və real kart məlumatı istifadə edilmir.",
    "2. Giriş zamanı ORBİTA ilə eyni istifadəçi adı və kod (PIN) tələb olunur; yalnız ORBİTA-da açılmış hesablar bankda işləyir.",
    "3. Maksimum kredit məbləği 5,000 WON-dur. Faiz 10%-dən başlayır və məbləğ artdıqca 19%-ə qədər dəyişir.",
    "4. Əmanət (yatırım) 100 WON və üzəri məbləğlərdə açılır və hər həftə əlavə gəlir gətirir.",
    "5. Aktiv (ödənilməmiş) krediti olan istifadəçi nə hesabdan çıxa, nə də hesabını silə bilər — qırmızı xəbərdarlıq göstərilir.",
    "6. Əgər istifadəçi bank tətbiqini/hesabını silsə və ya borcu qalsa, ORBİTA-da oyundan qazandığı ballar kredit borcundan çıxılır."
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
            loan_remaining REAL DEFAULT 0,
            loan_weekly REAL DEFAULT 0,
            loan_weeks_left INTEGER DEFAULT 0,
            deposit_amount REAL DEFAULT 0,
            deposit_weekly_gain REAL DEFAULT 0,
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
    cur.execute("""
        INSERT INTO history (username, category, description, amount, created_at)
        VALUES (?, ?, ?, ?, ?)
    """, (username, category, description, round(float(amount), 2), datetime.now().strftime("%Y-%m-%d %H:%M")))
    conn.commit()
    conn.close()


def call_orbita_sync(username, code_pin="", action="check", amount=0.0):
    """ORBİTA əsas tətbiqindəki /api/bank/sync ilə hesab, kod və WON balansını yoxlayır/yeniləyir."""
    try:
        r = requests.post(
            f"{ORBITA_URL}/api/bank/sync",
            json={
                "username": username,
                "code_pin": code_pin,
                "action": action,
                "amount": round(float(amount), 2),
            },
            timeout=2.5,
        )
        data = r.json() if r.content else {}
        if r.status_code == 200 and isinstance(data, dict) and data.get("ok") is True:
            return data, None, False
        msg = (data.get("message") if isinstance(data, dict) else None) or "Bu ad ORBİTA-da yoxdur və ya kod yanlışdır!"
        # ORBİTA cavab verib, amma hesab və ya kod uyğun deyil
        return None, msg, False
    except Exception:
        # ORBİTA servisinə ümumiyyətlə çatmaq olmur (network_down = True)
        return None, "ORBİTA ilə əlaqə qurulmadı!", True


def sync_orbita_points_to_loan(user_row, new_pts):
    old_pts = float(user_row["orbita_points"] or 0)
    won_bal = float(user_row["won_balance"] or 0)
    loan_rem = float(user_row["loan_remaining"] or 0)
    loan_weekly = float(user_row["loan_weekly"] or 0)
    loan_weeks = int(user_row["loan_weeks_left"] or 0)

    if new_pts > old_pts:
        earned = round(new_pts - old_pts, 2)
        if loan_rem > 0:
            deduct = min(loan_rem, earned)
            loan_rem = round(loan_rem - deduct, 2)
            rem_after = round(earned - deduct, 2)
            if loan_rem <= 0:
                loan_rem = 0
                loan_weekly = 0
                loan_weeks = 0
            add_history(
                user_row["username"],
                "KREDİT BORCUNDAN ÇIXILDI",
                f"ORBİTA-dan qazanılan {deduct} bal kredit borcundan silindi",
                -deduct
            )
            if rem_after > 0:
                won_bal = round(won_bal + rem_after, 2)
                add_history(
                    user_row["username"],
                    "ORBİTA SİNXRON",
                    f"Borc bağlandıqdan sonra qalan {rem_after} WON balansa əlavə edildi",
                    rem_after
                )
        else:
            won_bal = new_pts

    return round(won_bal, 2), max(new_pts, old_pts), loan_rem, loan_weekly, loan_weeks


def get_user_payload(username):
    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    hist = cur.execute(
        "SELECT category, description, amount, created_at FROM history WHERE username = ? ORDER BY id DESC LIMIT 25",
        (username,)
    ).fetchall()
    conn.close()
    if not user:
        return None
    return {
        "username": user["username"],
        "won_balance": round(float(user["won_balance"] or 0), 2),
        "orbita_points": round(float(user["orbita_points"] or 0), 2),
        "loan_remaining": round(float(user["loan_remaining"] or 0), 2),
        "loan_weekly": round(float(user["loan_weekly"] or 0), 2),
        "loan_weeks_left": int(user["loan_weeks_left"] or 0),
        "deposit_amount": round(float(user["deposit_amount"] or 0), 2),
        "deposit_weekly_gain": round(float(user["deposit_weekly_gain"] or 0), 2),
        "history": [dict(h) for h in hist],
        "terms": BANK_TERMS,
        "loan_table": LOAN_TABLE,
    }


@app.route("/")
def index():
    return render_template("index.html", orbita_url=ORBITA_URL)


@app.route("/api/login", methods=["POST"])
def api_login():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "").strip()
    code_pin = (data.get("code_pin") or "").strip()
    synced_points = data.get("orbita_points")

    if not username or not code_pin:
        return jsonify({"ok": False, "message": "Zəhmət olmasa həm adı, həm də kodu daxil edin!"}), 400

    conn = get_db()
    cur = conn.cursor()
    existing = cur.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (username,)).fetchone()

    orb_data, orb_err, network_down = call_orbita_sync(username, code_pin=code_pin, action="check")

    if orb_err:
        if not network_down:
            conn.close()
            return jsonify({"ok": False, "message": orb_err}), 401

        # ORBİTA servisi cavab vermirsə, yerli bazadakı hesabı yoxla
        if existing:
            if existing["is_deleted"]:
                conn.close()
                return jsonify({"ok": False, "message": "Bu hesab silinib."}), 403
            if existing["code_pin"] != code_pin:
                conn.close()
                return jsonify({"ok": False, "message": "Kod (PIN) yanlışdır!"}), 401
            pts_val = float(synced_points) if isinstance(synced_points, (int, float)) else float(existing["orbita_points"] or 0)
            won_bal, new_pts, loan_rem, loan_weekly, loan_weeks = sync_orbita_points_to_loan(existing, pts_val)
            cur.execute("""
                UPDATE users
                SET won_balance = ?, orbita_points = ?, loan_remaining = ?, loan_weekly = ?, loan_weeks_left = ?
                WHERE id = ?
            """, (won_bal, new_pts, loan_rem, loan_weekly, loan_weeks, existing["id"]))
            conn.commit()
            conn.close()
            session["username"] = existing["username"]
            return jsonify({"ok": True, "data": get_user_payload(existing["username"])})

        pts_val = float(synced_points) if isinstance(synced_points, (int, float)) else 0.0
        cur.execute("""
            INSERT INTO users (username, code_pin, won_balance, orbita_points, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (username, code_pin, pts_val, pts_val, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        add_history(username, "QEYDİYYAT", f"BANK Orbita hesabı açıldı (Bal: {pts_val})", pts_val)
        session["username"] = username
        return jsonify({"ok": True, "data": get_user_payload(username)})

    real_name = (orb_data.get("username") or username).strip()
    orbita_won = float(orb_data.get("won_balance", orb_data.get("orbita_points", 0)) or 0)
    existing = cur.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (real_name,)).fetchone()

    if existing:
        if existing["is_deleted"]:
            loan_rem = float(existing["loan_remaining"] or 0)
            if loan_rem > 0 and orbita_won > 0:
                deduct = min(loan_rem, orbita_won)
                loan_rem = round(loan_rem - deduct, 2)
                call_orbita_sync(real_name, code_pin=code_pin, action="sub_won", amount=deduct)
                add_history(real_name, "KREDİT BORCUNDAN ÇIXILDI", f"Silinmiş hesab üzrə ORBİTA-dan {deduct} WON çıxıldı", -deduct)
            if loan_rem > 0:
                conn.close()
                return jsonify({
                    "ok": False,
                    "message": f"DİQQƏT..! SİZİN KREDİTİNİZ VAR ({loan_rem} WON)! ÖDƏNİLMƏMİŞ HESAB BƏRPA EDİLMİR."
                }), 403

            cur.execute("""
                UPDATE users
                SET username = ?, code_pin = ?, is_deleted = 0, won_balance = ?, orbita_points = ?,
                    loan_remaining = 0, loan_weekly = 0, loan_weeks_left = 0
                WHERE id = ?
            """, (real_name, code_pin, orbita_won, orbita_won, existing["id"]))
            conn.commit()
            conn.close()
            add_history(real_name, "HESAB BƏRPASI", "BANK Orbita hesabı yenidən aktivləşdirildi", 0)
            session["username"] = real_name
            return jsonify({"ok": True, "data": get_user_payload(real_name)})

        won_bal, new_pts, loan_rem, loan_weekly, loan_weeks = sync_orbita_points_to_loan(existing, orbita_won)
        if loan_rem == 0 and float(existing["loan_remaining"] or 0) == 0:
            won_bal = orbita_won

        cur.execute("""
            UPDATE users
            SET username = ?, code_pin = ?, won_balance = ?, orbita_points = ?,
                loan_remaining = ?, loan_weekly = ?, loan_weeks_left = ?
            WHERE id = ?
        """, (real_name, code_pin, won_bal, new_pts, loan_rem, loan_weekly, loan_weeks, existing["id"]))
        conn.commit()
        conn.close()
    else:
        cur.execute("""
            INSERT INTO users (username, code_pin, won_balance, orbita_points, created_at)
            VALUES (?, ?, ?, ?, ?)
        """, (real_name, code_pin, orbita_won, orbita_won, datetime.now().isoformat()))
        conn.commit()
        conn.close()
        add_history(real_name, "QEYDİYYAT", f"ORBİTA hesabı ilə BANK Orbita açıldı (WON: {orbita_won})", orbita_won)

    session["username"] = real_name
    return jsonify({"ok": True, "data": get_user_payload(real_name)})


@app.route("/api/transfer", methods=["POST"])
def api_transfer():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun!"}), 401

    data = request.get_json(force=True) or {}
    to_user = (data.get("to") or "").strip()
    amount = float(data.get("amount") or 0)

    if not to_user or amount <= 0:
        return jsonify({"ok": False, "message": "Alan adı və düzgün məbləğ daxil edin!"}), 400
    if to_user.lower() == username.lower():
        return jsonify({"ok": False, "message": "Özünüzə WON göndərə bilməzsiniz!"}), 400

    conn = get_db()
    cur = conn.cursor()
    sender = cur.execute("SELECT * FROM users WHERE username = ? AND is_deleted = 0", (username,)).fetchone()
    receiver = cur.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(?) AND is_deleted = 0", (to_user,)).fetchone()

    if not sender:
        conn.close()
        return jsonify({"ok": False, "message": "Hesab tapılmadı!"}), 404
    if not receiver:
        conn.close()
        return jsonify({"ok": False, "message": f"'{to_user}' adlı BANK Orbita hesabı tapılmadı!"}), 404
    if float(sender["won_balance"] or 0) < amount:
        conn.close()
        return jsonify({"ok": False, "message": "Balansda kifayət qədər WON yoxdur!"}), 400

    _, sub_err, net_down = call_orbita_sync(username, code_pin=sender["code_pin"], action="sub_won", amount=amount)
    if sub_err and not net_down:
        conn.close()
        return jsonify({"ok": False, "message": sub_err}), 400

    call_orbita_sync(receiver["username"], code_pin=receiver["code_pin"], action="add_won", amount=amount)

    new_sender_bal = round(float(sender["won_balance"]) - amount, 2)
    new_recv_bal = round(float(receiver["won_balance"] or 0) + amount, 2)

    cur.execute("UPDATE users SET won_balance = ?, orbita_points = ? WHERE id = ?", (new_sender_bal, new_sender_bal, sender["id"]))
    cur.execute("UPDATE users SET won_balance = ?, orbita_points = ? WHERE id = ?", (new_recv_bal, new_recv_bal, receiver["id"]))
    conn.commit()
    conn.close()

    add_history(username, "KÖÇÜRMƏ (ÇIXIŞ)", f"{receiver['username']} hesabına WON göndərildi", -amount)
    add_history(receiver["username"], "KÖÇÜRMƏ (MƏDAXİL)", f"{username} hesabından WON qəbul edildi", amount)

    return jsonify({"ok": True, "message": f"{amount} WON {receiver['username']} hesabına göndərildi!", "data": get_user_payload(username)})


@app.route("/api/loan/take", methods=["POST"])
def api_take_loan():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun!"}), 401

    data = request.get_json(force=True) or {}
    amount = int(data.get("amount") or 0)
    if amount not in LOAN_TABLE:
        return jsonify({"ok": False, "message": "Kredit məbləği 500-dən 5000-ə qədər (500 addımla) olmalıdır!"}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ? AND is_deleted = 0", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "message": "Hesab tapılmadı!"}), 404
    if float(user["loan_remaining"] or 0) > 0:
        conn.close()
        return jsonify({"ok": False, "message": "Ödənilməmiş aktiv kreditiniz var!"}), 400

    _, add_err, net_down = call_orbita_sync(username, code_pin=user["code_pin"], action="add_won", amount=amount)
    if add_err and not net_down:
        conn.close()
        return jsonify({"ok": False, "message": add_err}), 400

    spec = LOAN_TABLE[amount]
    new_bal = round(float(user["won_balance"] or 0) + amount, 2)
    cur.execute("""
        UPDATE users
        SET won_balance = ?, orbita_points = ?, loan_remaining = ?, loan_weekly = ?, loan_weeks_left = 4
        WHERE id = ?
    """, (new_bal, new_bal, spec["total"], spec["weekly"], user["id"]))
    conn.commit()
    conn.close()

    add_history(username, "KREDİT", f"{amount} WON kredit götürüldü ({spec['rate']}% faiz, ümumi: {spec['total']} WON)", amount)
    return jsonify({"ok": True, "message": f"{amount} WON kredit balansınıza köçürüldü!", "data": get_user_payload(username)})


@app.route("/api/loan/pay", methods=["POST"])
def api_pay_loan():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun!"}), 401

    data = request.get_json(force=True) or {}
    pay_amt = float(data.get("amount") or 0)
    if pay_amt <= 0:
        return jsonify({"ok": False, "message": "Ödəniş məbləğini düzgün daxil edin!"}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ? AND is_deleted = 0", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "message": "Hesab tapılmadı!"}), 404

    loan_rem = float(user["loan_remaining"] or 0)
    won_bal = float(user["won_balance"] or 0)
    if loan_rem <= 0:
        conn.close()
        return jsonify({"ok": False, "message": "Aktiv kredit borcunuz yoxdur!"}), 400

    actual_pay = min(pay_amt, loan_rem)
    if won_bal < actual_pay:
        conn.close()
        return jsonify({"ok": False, "message": "Kredit ödəmək üçün WON balansınız kifayət deyil!"}), 400

    _, sub_err, net_down = call_orbita_sync(username, code_pin=user["code_pin"], action="sub_won", amount=actual_pay)
    if sub_err and not net_down:
        conn.close()
        return jsonify({"ok": False, "message": sub_err}), 400

    new_bal = round(won_bal - actual_pay, 2)
    new_loan = round(loan_rem - actual_pay, 2)
    new_weeks = 0 if new_loan <= 0 else max(1, int(user["loan_weeks_left"] or 1))
    new_weekly = 0 if new_loan <= 0 else round(new_loan / new_weeks, 2)

    cur.execute("""
        UPDATE users
        SET won_balance = ?, orbita_points = ?, loan_remaining = ?, loan_weekly = ?, loan_weeks_left = ?
        WHERE id = ?
    """, (new_bal, new_bal, new_loan, new_weekly, new_weeks, user["id"]))
    conn.commit()
    conn.close()

    add_history(username, "KREDİT ÖDƏNİŞİ", f"Kredit borcundan {actual_pay} WON ödənildi", -actual_pay)
    return jsonify({"ok": True, "message": f"{actual_pay} WON kredit borcundan ödənildi!", "data": get_user_payload(username)})


@app.route("/api/deposit/open", methods=["POST"])
def api_open_deposit():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun!"}), 401

    data = request.get_json(force=True) or {}
    amt = float(data.get("amount") or 0)
    if amt < 100:
        return jsonify({"ok": False, "message": "Minimum əmanət məbləği 100 WON-dur!"}), 400

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ? AND is_deleted = 0", (username,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"ok": False, "message": "Hesab tapılmadı!"}), 404
    if float(user["won_balance"] or 0) < amt:
        conn.close()
        return jsonify({"ok": False, "message": "Balansda kifayət qədər WON yoxdur!"}), 400

    _, sub_err, net_down = call_orbita_sync(username, code_pin=user["code_pin"], action="sub_won", amount=amt)
    if sub_err and not net_down:
        conn.close()
        return jsonify({"ok": False, "message": sub_err}), 400

    weekly_gain = round(amt * 0.05, 2)
    new_bal = round(float(user["won_balance"]) - amt, 2)
    new_dep = round(float(user["deposit_amount"] or 0) + amt, 2)
    new_gain = round(float(user["deposit_weekly_gain"] or 0) + weekly_gain, 2)

    cur.execute("""
        UPDATE users
        SET won_balance = ?, orbita_points = ?, deposit_amount = ?, deposit_weekly_gain = ?
        WHERE id = ?
    """, (new_bal, new_bal, new_dep, new_gain, user["id"]))
    conn.commit()
    conn.close()

    add_history(username, "ƏMANƏT", f"{amt} WON əmanətə yerləşdirildi (həftəlik +{weekly_gain} WON gəlir)", -amt)
    return jsonify({"ok": True, "message": f"{amt} WON əmanətə qoyuldu!", "data": get_user_payload(username)})


@app.route("/api/account/logout", methods=["POST"])
def api_logout():
    username = session.get("username")
    if not username:
        session.clear()
        return jsonify({"ok": True})

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    conn.close()

    if user and float(user["loan_remaining"] or 0) > 0:
        return jsonify({
            "ok": False,
            "blocked": True,
            "message": f"DİQQƏT..! SİZİN KREDİTİNİZ VAR ({user['loan_remaining']} WON)! ÖDƏNİLMƏMİŞ HESABDAN ÇIXIŞ QADAĞANDIR!"
        }), 403

    session.clear()
    return jsonify({"ok": True, "message": "Hesabdan çıxış edildi."})


@app.route("/api/account/delete", methods=["POST"])
def api_delete_account():
    username = session.get("username")
    if not username:
        return jsonify({"ok": False, "message": "Əvvəlcə daxil olun!"}), 401

    data = request.get_json(force=True) or {}
    orbita_earned_pts = float(data.get("orbita_points") or 0)

    conn = get_db()
    cur = conn.cursor()
    user = cur.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        session.clear()
        return jsonify({"ok": True})

    loan_rem = float(user["loan_remaining"] or 0)
    if loan_rem > 0:
        pts_to_check = max(orbita_earned_pts, float(user["orbita_points"] or 0))
        if pts_to_check > 0:
            deduct = min(loan_rem, pts_to_check)
            loan_rem = round(loan_rem - deduct, 2)
            cur.execute("UPDATE users SET loan_remaining = ? WHERE id = ?", (loan_rem, user["id"]))
            conn.commit()
            add_history(username, "KREDİT BORCUNDAN ÇIXILDI", f"ORBİTA ballarından {deduct} WON kredit borcundan silindi", -deduct)

        if loan_rem > 0:
            conn.close()
            return jsonify({
                "ok": False,
                "blocked": True,
                "message": f"DİQQƏT..! SİZİN KREDİTİNİZ VAR ({loan_rem} WON)! ÖDƏNİLMƏMİŞ HESAB SİLİNMİR!"
            }), 403

    cur.execute("UPDATE users SET is_deleted = 1, won_balance = 0 WHERE id = ?", (user["id"],))
    conn.commit()
    conn.close()
    session.clear()
    return jsonify({"ok": True, "message": "Hesab bir dəfəlik silindi."})


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)
