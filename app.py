import os
import io
import csv
import json
import secrets
from datetime import datetime, date, timedelta
from decimal import Decimal
from functools import wraps

from flask import (
    Flask, render_template, request, redirect, url_for,
    flash, jsonify, session, g, send_from_directory, Response
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, init_db, _USE_PG

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", secrets.token_hex(32))

# ---------- helpers ----------

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def get_current_user():
    if "user_id" in session:
        db = get_db()
        return db.execute("SELECT * FROM users WHERE id=?", (session["user_id"],)).fetchone()
    return None


@app.before_request
def before_request():
    g.user = get_current_user()


@app.teardown_appcontext
def close_db(exc):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()


# ---------- auth ----------

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        db = get_db()
        user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            return redirect(url_for("dashboard"))
        flash("Kullanıcı adı veya şifre hatalı.", "error")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------- dashboard ----------

@app.route("/")
@login_required
def dashboard():
    db = get_db()
    uid = session["user_id"]
    now = date.today()

    client_count = db.execute("SELECT COUNT(*) FROM clients WHERE user_id=?", (uid,)).fetchone()[0]

    month_start = now.replace(day=1).isoformat()
    invoice_count = db.execute("""
        SELECT COUNT(*) FROM invoices i
        JOIN clients c ON i.client_id=c.id
        WHERE c.user_id=? AND i.created_at >= ?
    """, (uid, month_start)).fetchone()[0]

    green = db.execute("SELECT COUNT(*) FROM clients WHERE user_id=? AND score_color='green'", (uid,)).fetchone()[0]
    yellow = db.execute("SELECT COUNT(*) FROM clients WHERE user_id=? AND score_color='yellow'", (uid,)).fetchone()[0]
    red = db.execute("SELECT COUNT(*) FROM clients WHERE user_id=? AND score_color='red'", (uid,)).fetchone()[0]

    current_month = now.month
    upcoming = db.execute("""
        SELECT * FROM tax_calendar
        WHERE is_active=1 AND months LIKE ?
        ORDER BY day_of_month
        LIMIT 5
    """, (f"%{current_month}%",)).fetchall()

    upcoming_items = []
    for item in upcoming:
        try:
            deadline = now.replace(day=item["day_of_month"])
        except ValueError:
            continue
        days_left = (deadline - now).days
        if days_left < 0:
            continue
        upcoming_items.append({
            "name": item["name"],
            "deadline": deadline.strftime("%d.%m.%Y"),
            "days_left": days_left,
            "urgent": days_left <= 3
        })

    return render_template("dashboard.html",
        client_count=client_count,
        invoice_count=invoice_count,
        green=green, yellow=yellow, red=red,
        upcoming=upcoming_items
    )


# ---------- clients ----------

@app.route("/clients")
@login_required
def clients():
    db = get_db()
    uid = session["user_id"]
    rows = db.execute("SELECT * FROM clients WHERE user_id=? ORDER BY name", (uid,)).fetchall()
    return render_template("clients.html", clients=rows)


@app.route("/clients/add", methods=["POST"])
@login_required
def client_add():
    db = get_db()
    uid = session["user_id"]
    name = request.form.get("name", "").strip()
    if not name:
        flash("Firma adı zorunludur.", "error")
        return redirect(url_for("clients"))

    code = request.form.get("client_code", "").strip()
    if not code:
        code = secrets.token_hex(3).upper()

    db.execute("""
        INSERT INTO clients (user_id, name, tax_id, phone, email, telegram_chat_id, client_code, notes)
        VALUES (?,?,?,?,?,?,?,?)
    """, (
        uid, name,
        request.form.get("tax_id", "").strip(),
        request.form.get("phone", "").strip(),
        request.form.get("email", "").strip(),
        request.form.get("telegram_chat_id", "").strip(),
        code,
        request.form.get("notes", "").strip(),
    ))
    db.commit()
    flash(f"{name} eklendi.", "success")
    return redirect(url_for("clients"))


@app.route("/clients/<int:cid>")
@login_required
def client_detail(cid):
    db = get_db()
    uid = session["user_id"]
    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (cid, uid)).fetchone()
    if not client:
        flash("Müşteri bulunamadı.", "error")
        return redirect(url_for("clients"))

    invoices = db.execute("""
        SELECT * FROM invoices WHERE client_id=? ORDER BY CASE WHEN status='unverified' THEN 0 ELSE 1 END, invoice_date DESC
    """, (cid,)).fetchall()

    now = date.today()
    months_data = []
    for i in range(3):
        m = now.month - i
        y = now.year
        if m <= 0:
            m += 12
            y -= 1
        month_start = f"{y}-{m:02d}-01"
        if m == 12:
            month_end = f"{y+1}-01-01"
        else:
            month_end = f"{y}-{m+1:02d}-01"

        gelen = db.execute("""
            SELECT COALESCE(SUM(kdv_amount),0) as kdv, COALESCE(SUM(total_amount),0) as total
            FROM invoices WHERE client_id=? AND invoice_type='gelen'
            AND invoice_date >= ? AND invoice_date < ?
        """, (cid, month_start, month_end)).fetchone()

        giden = db.execute("""
            SELECT COALESCE(SUM(kdv_amount),0) as kdv, COALESCE(SUM(total_amount),0) as total
            FROM invoices WHERE client_id=? AND invoice_type='giden'
            AND invoice_date >= ? AND invoice_date < ?
        """, (cid, month_start, month_end)).fetchone()

        months_data.append({
            "label": f"{y}-{m:02d}",
            "gelen_kdv": gelen["kdv"],
            "giden_kdv": giden["kdv"],
            "gelen_total": gelen["total"],
            "giden_total": giden["total"],
            "net_kdv": giden["kdv"] - gelen["kdv"],
        })

    forecast = None
    if len(months_data) >= 2:
        avg_kdv = sum(m["net_kdv"] for m in months_data) / len(months_data)
        forecast = {"estimated_kdv": round(avg_kdv, 2)}

    return render_template("client_detail.html",
        client=client, invoices=invoices,
        months_data=months_data, forecast=forecast
    )


@app.route("/clients/<int:cid>/edit", methods=["POST"])
@login_required
def client_edit(cid):
    db = get_db()
    uid = session["user_id"]
    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (cid, uid)).fetchone()
    if not client:
        flash("Müşteri bulunamadı.", "error")
        return redirect(url_for("clients"))

    db.execute("""
        UPDATE clients SET name=?, tax_id=?, phone=?, email=?, telegram_chat_id=?, notes=?
        WHERE id=? AND user_id=?
    """, (
        request.form.get("name", client["name"]).strip(),
        request.form.get("tax_id", "").strip(),
        request.form.get("phone", "").strip(),
        request.form.get("email", "").strip(),
        request.form.get("telegram_chat_id", "").strip(),
        request.form.get("notes", "").strip(),
        cid, uid
    ))
    db.commit()
    flash("Müşteri güncellendi.", "success")
    return redirect(url_for("client_detail", cid=cid))


@app.route("/clients/<int:cid>/delete", methods=["POST"])
@login_required
def client_delete(cid):
    db = get_db()
    uid = session["user_id"]
    db.execute("DELETE FROM invoices WHERE client_id=?", (cid,))
    db.execute("DELETE FROM clients WHERE id=? AND user_id=?", (cid, uid))
    db.commit()
    flash("Müşteri silindi.", "success")
    return redirect(url_for("clients"))


# ---------- invoices ----------

@app.route("/invoices")
@login_required
def invoices():
    db = get_db()
    uid = session["user_id"]
    client_filter = request.args.get("client_id", "")
    type_filter = request.args.get("type", "")
    month_filter = request.args.get("month", "")

    query = """
        SELECT i.*, c.name as client_name FROM invoices i
        JOIN clients c ON i.client_id=c.id
        WHERE c.user_id=?
    """
    params = [uid]
    if client_filter:
        query += " AND i.client_id=?"
        params.append(int(client_filter))
    if type_filter:
        query += " AND i.invoice_type=?"
        params.append(type_filter)
    if month_filter:
        query += " AND i.invoice_date >= ? AND i.invoice_date < ?"
        y, m = month_filter.split("-")
        y, m = int(y), int(m)
        params.append(f"{y}-{m:02d}-01")
        if m == 12:
            params.append(f"{y+1}-01-01")
        else:
            params.append(f"{y}-{m+1:02d}-01")
    query += " ORDER BY CASE WHEN i.status='unverified' THEN 0 ELSE 1 END, i.invoice_date DESC"

    rows = db.execute(query, params).fetchall()
    client_list = db.execute("SELECT id, name FROM clients WHERE user_id=? ORDER BY name", (uid,)).fetchall()

    months_q = "SELECT substr(i.invoice_date, 1, 7) as m, COUNT(*) as cnt FROM invoices i JOIN clients c ON i.client_id=c.id WHERE c.user_id=?"
    m_params = [uid]
    if client_filter:
        months_q += " AND i.client_id=?"
        m_params.append(int(client_filter))
    months_q += " GROUP BY m ORDER BY m DESC"
    available_months = [(r["m"], r["cnt"]) for r in db.execute(months_q, m_params).fetchall()]

    return render_template("invoices.html", invoices=rows, clients=client_list,
                           client_filter=client_filter, type_filter=type_filter,
                           month_filter=month_filter, available_months=available_months)


@app.route("/invoices/add", methods=["POST"])
@login_required
def invoice_add():
    db = get_db()
    uid = session["user_id"]
    client_id = int(request.form.get("client_id", 0))

    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_id, uid)).fetchone()
    if not client:
        flash("Müşteri bulunamadı.", "error")
        return redirect(url_for("invoices"))

    amount = float(request.form.get("amount", 0) or 0)
    kdv_rate = float(request.form.get("kdv_rate", 20) or 20)
    kdv_amount = round(amount * kdv_rate / 100, 2)
    total = round(amount + kdv_amount, 2)
    is_stopaj = 1 if request.form.get("is_stopaj") in ("1", "on", "true") else 0
    stopaj_rate = float(request.form.get("stopaj_rate", 0) or 0) if is_stopaj else 0

    db.execute("""
        INSERT INTO invoices (client_id, invoice_type, invoice_date, amount, kdv_amount, kdv_rate,
            total_amount, counterparty_name, counterparty_tax_id, description, source, is_stopaj, stopaj_rate)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        client_id,
        request.form.get("invoice_type", "gelen"),
        request.form.get("invoice_date", date.today().isoformat()),
        amount, kdv_amount, kdv_rate, total,
        request.form.get("counterparty_name", "").strip(),
        request.form.get("counterparty_tax_id", "").strip(),
        request.form.get("description", "").strip(),
        "manual", is_stopaj, stopaj_rate
    ))
    db.commit()
    _update_client_score(db, client_id)
    flash("Fatura eklendi.", "success")
    return redirect(url_for("invoices"))


@app.route("/invoices/<int:inv_id>/edit", methods=["POST"])
@login_required
def invoice_edit(inv_id):
    db = get_db()
    uid = session["user_id"]
    inv = db.execute("""SELECT i.* FROM invoices i
        JOIN clients c ON i.client_id=c.id
        WHERE i.id=? AND c.user_id=?""", (inv_id, uid)).fetchone()
    if not inv:
        flash("Fatura bulunamadi.", "error")
        return redirect(url_for("invoices"))

    toplam = float(request.form.get("total_amount", 0) or 0)
    matrah = float(request.form.get("amount", 0) or 0)
    kdv = float(request.form.get("kdv_amount", 0) or 0)
    kdv_rate = float(request.form.get("kdv_rate", 0) or 0)

    if toplam > 0 and kdv_rate > 0 and matrah == 0 and kdv == 0:
        kdv = round(toplam - (toplam / (1 + kdv_rate / 100)), 2)
        matrah = round(toplam - kdv, 2)
    elif matrah > 0 and kdv > 0:
        toplam = round(matrah + kdv, 2)

    db.execute("""UPDATE invoices SET
        invoice_type=?, invoice_date=?, counterparty_name=?,
        counterparty_tax_id=?, receipt_no=?, kdv_rate=?,
        amount=?, kdv_amount=?, total_amount=?,
        status='verified', description=?
        WHERE id=?""", (
        request.form.get("invoice_type", "gelen"),
        request.form.get("invoice_date", ""),
        request.form.get("counterparty_name", "").strip(),
        request.form.get("counterparty_tax_id", "").strip(),
        request.form.get("receipt_no", "").strip(),
        kdv_rate, matrah, kdv, toplam,
        "Musavir tarafindan kontrol edildi",
        inv_id
    ))
    db.commit()
    flash("Fatura guncellendi.", "success")
    return redirect(request.form.get("redirect_to") or url_for("invoices"))


def _update_client_score(db, client_id):
    now = date.today()
    month_start = now.replace(day=1).isoformat()
    count = db.execute("""
        SELECT COUNT(*) FROM invoices WHERE client_id=? AND created_at >= ?
    """, (client_id, month_start)).fetchone()[0]

    prev_month = (now.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat()
    prev_count = db.execute("""
        SELECT COUNT(*) FROM invoices WHERE client_id=? AND created_at >= ? AND created_at < ?
    """, (client_id, prev_month, month_start)).fetchone()[0]

    if now.day <= 10:
        color = "gray"
        score = 50
    elif count == 0:
        color = "red"
        score = 10
    elif prev_count > 0 and count >= prev_count * 0.7:
        color = "green"
        score = 90
    elif prev_count > 0 and count >= prev_count * 0.4:
        color = "yellow"
        score = 50
    else:
        color = "red"
        score = 20

    db.execute("UPDATE clients SET score_color=?, score_value=? WHERE id=?", (color, score, client_id))
    db.commit()


# ---------- declarations ----------

@app.route("/declarations")
@login_required
def declarations():
    db = get_db()
    uid = session["user_id"]
    client_list = db.execute("SELECT id, name FROM clients WHERE user_id=? ORDER BY name", (uid,)).fetchall()

    client_filter = request.args.get("client_id", "")
    available_months = []
    if client_filter:
        months_q = """SELECT substr(i.invoice_date, 1, 7) as m, COUNT(*) as cnt
                      FROM invoices i WHERE i.client_id=?
                      GROUP BY m ORDER BY m DESC"""
        available_months = [(r["m"], r["cnt"]) for r in db.execute(months_q, (int(client_filter),)).fetchall()]

    return render_template("declarations.html", clients=client_list,
                           client_filter=client_filter, available_months=available_months)


@app.route("/api/declarations/calculate", methods=["POST"])
@login_required
def api_declarations_calculate():
    db = get_db()
    uid = session["user_id"]
    data = request.get_json()
    client_id = int(data.get("client_id", 0))
    period = data.get("period", "")
    decl_type = data.get("type", "kdv")

    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_id, uid)).fetchone()
    if not client:
        return jsonify({"error": "Müşteri bulunamadı"}), 404

    year, month = period.split("-") if "-" in period else (date.today().year, date.today().month)
    year, month = int(year), int(month)

    if decl_type == "all":
        results = {}
        for t in ["kdv", "babs", "muhtasar", "gecici"]:
            results[t] = _calc_declaration(db, client_id, year, month, t)
        return jsonify({"type": "all", "period": period, "results": results})

    result = _calc_declaration(db, client_id, year, month, decl_type)
    if result is None:
        return jsonify({"error": "Bilinmeyen beyanname türü"}), 400
    result["type"] = decl_type
    result["period"] = period if decl_type != "gecici" else result.get("period", period)
    return jsonify(result)


def _calc_declaration(db, client_id, year, month, decl_type):
    month_start = f"{year}-{month:02d}-01"
    if month == 12:
        month_end = f"{year+1}-01-01"
    else:
        month_end = f"{year}-{month+1:02d}-01"

    if decl_type == "kdv":
        giden = db.execute("""
            SELECT COALESCE(SUM(kdv_amount),0) as hesaplanan,
                   COALESCE(SUM(total_amount),0) as toplam,
                   COUNT(*) as adet
            FROM invoices WHERE client_id=? AND invoice_type='giden'
            AND invoice_date >= ? AND invoice_date < ?
        """, (client_id, month_start, month_end)).fetchone()

        gelen = db.execute("""
            SELECT COALESCE(SUM(kdv_amount),0) as indirilecek,
                   COALESCE(SUM(total_amount),0) as toplam,
                   COUNT(*) as adet
            FROM invoices WHERE client_id=? AND invoice_type='gelen'
            AND invoice_date >= ? AND invoice_date < ?
        """, (client_id, month_start, month_end)).fetchone()

        odenecek = giden["hesaplanan"] - gelen["indirilecek"]
        return {
            "type": "kdv",
            "period": f"{year}-{month:02d}",
            "hesaplanan_kdv": round(giden["hesaplanan"], 2),
            "indirilecek_kdv": round(gelen["indirilecek"], 2),
            "odenecek_kdv": round(max(odenecek, 0), 2),
            "devreden_kdv": round(abs(min(odenecek, 0)), 2),
            "giden_fatura_sayisi": giden["adet"],
            "gelen_fatura_sayisi": gelen["adet"],
        }

    elif decl_type == "babs":
        threshold = 5000
        gelen_list = db.execute("""
            SELECT MAX(counterparty_name) as counterparty_name, counterparty_tax_id,
                   SUM(total_amount) as toplam, COUNT(*) as adet
            FROM invoices WHERE client_id=? AND invoice_type='gelen'
            AND invoice_date >= ? AND invoice_date < ?
            GROUP BY counterparty_tax_id
            HAVING SUM(total_amount) >= ?
        """, (client_id, month_start, month_end, threshold)).fetchall()

        giden_list = db.execute("""
            SELECT MAX(counterparty_name) as counterparty_name, counterparty_tax_id,
                   SUM(total_amount) as toplam, COUNT(*) as adet
            FROM invoices WHERE client_id=? AND invoice_type='giden'
            AND invoice_date >= ? AND invoice_date < ?
            GROUP BY counterparty_tax_id
            HAVING SUM(total_amount) >= ?
        """, (client_id, month_start, month_end, threshold)).fetchall()

        return {
            "type": "babs",
            "period": f"{year}-{month:02d}",
            "ba_list": [dict(r) for r in gelen_list],
            "bs_list": [dict(r) for r in giden_list],
            "ba_total": sum(r["toplam"] for r in gelen_list),
            "bs_total": sum(r["toplam"] for r in giden_list),
        }

    elif decl_type == "muhtasar":
        stopaj_rows = db.execute("""
            SELECT MAX(counterparty_name) as counterparty_name, counterparty_tax_id, stopaj_rate,
                   SUM(amount) as matrah, SUM(amount * stopaj_rate / 100) as stopaj_tutari,
                   COUNT(*) as adet
            FROM invoices WHERE client_id=? AND is_stopaj=1
            AND invoice_date >= ? AND invoice_date < ?
            GROUP BY counterparty_tax_id, stopaj_rate
        """, (client_id, month_start, month_end)).fetchall()

        return {
            "type": "muhtasar",
            "period": f"{year}-{month:02d}",
            "rows": [dict(r) for r in stopaj_rows],
            "total_matrah": sum(r["matrah"] for r in stopaj_rows),
            "total_stopaj": round(sum(r["stopaj_tutari"] for r in stopaj_rows), 2),
        }

    elif decl_type == "gecici":
        q_start_month = ((month - 1) // 3) * 3 + 1
        q_start = f"{year}-{q_start_month:02d}-01"
        q_end_month = q_start_month + 3
        q_end_year = year
        if q_end_month > 12:
            q_end_month = 1
            q_end_year = year + 1
        q_end = f"{q_end_year}-{q_end_month:02d}-01"

        gelir = db.execute("""
            SELECT COALESCE(SUM(amount),0) as total FROM invoices
            WHERE client_id=? AND invoice_type='giden'
            AND invoice_date >= ? AND invoice_date < ?
        """, (client_id, q_start, q_end)).fetchone()["total"]

        gider = db.execute("""
            SELECT COALESCE(SUM(amount),0) as total FROM invoices
            WHERE client_id=? AND invoice_type='gelen'
            AND invoice_date >= ? AND invoice_date < ?
        """, (client_id, q_start, q_end)).fetchone()["total"]

        kar = gelir - gider
        vergi_orani = 0.25
        vergi = round(max(kar * vergi_orani, 0), 2)

        return {
            "type": "gecici",
            "period": f"{year} Q{(month-1)//3+1}",
            "gelir": round(gelir, 2),
            "gider": round(gider, 2),
            "kar": round(kar, 2),
            "vergi_orani": vergi_orani * 100,
            "tahmini_vergi": vergi,
        }

    return None


AY_ISIMLERI = {1:'Ocak',2:'Şubat',3:'Mart',4:'Nisan',5:'Mayıs',6:'Haziran',
               7:'Temmuz',8:'Ağustos',9:'Eylül',10:'Ekim',11:'Kasım',12:'Aralık'}

@app.route("/declarations/download")
@login_required
def declarations_download():
    db = get_db()
    uid = session["user_id"]
    client_id = int(request.args.get("client_id", 0))
    period = request.args.get("period", "")
    decl_type = request.args.get("type", "kdv")

    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_id, uid)).fetchone()
    if not client:
        flash("Müşteri bulunamadı.", "error")
        return redirect(url_for("declarations"))

    y, m = period.split("-")
    y, m = int(y), int(m)
    data = _calc_declaration(db, client_id, y, m, decl_type)
    if not data:
        flash("Beyanname hesaplanamadı.", "error")
        return redirect(url_for("declarations"))

    ay = AY_ISIMLERI.get(m, str(m))
    buf = io.StringIO()
    buf.write('\ufeff')
    w = csv.writer(buf, delimiter=';')

    if decl_type == "kdv":
        w.writerow(["KDV BEYANNAME TASLAĞI"])
        w.writerow(["Müşteri", client["name"]])
        w.writerow(["VKN", client.get("tax_id", "")])
        w.writerow(["Dönem", f"{ay} {y}"])
        w.writerow([])
        w.writerow(["Hesaplanan KDV (Satış)", f'{data["hesaplanan_kdv"]:.2f}'])
        w.writerow(["İndirilecek KDV (Alış)", f'{data["indirilecek_kdv"]:.2f}'])
        w.writerow(["Ödenecek KDV", f'{data["odenecek_kdv"]:.2f}'])
        w.writerow(["Devreden KDV", f'{data["devreden_kdv"]:.2f}'])
        w.writerow([])
        w.writerow([f'{data["giden_fatura_sayisi"]} satış, {data["gelen_fatura_sayisi"]} alış faturası'])
        fname = f"KDV_{y}_{m:02d}.csv"

    elif decl_type == "babs":
        w.writerow(["BA/BS FORMU TASLAĞI"])
        w.writerow(["Müşteri", client["name"]])
        w.writerow(["Dönem", f"{ay} {y}"])
        w.writerow([])
        w.writerow(["BA (ALIŞ) BİLDİRİMİ"])
        w.writerow(["Firma", "VKN", "Toplam (TL)"])
        for r in data.get("ba_list", []):
            w.writerow([r["counterparty_name"], r["counterparty_tax_id"], f'{r["toplam"]:.2f}'])
        w.writerow(["BA TOPLAM", "", f'{data["ba_total"]:.2f}'])
        w.writerow([])
        w.writerow(["BS (SATIŞ) BİLDİRİMİ"])
        w.writerow(["Firma", "VKN", "Toplam (TL)"])
        for r in data.get("bs_list", []):
            w.writerow([r["counterparty_name"], r["counterparty_tax_id"], f'{r["toplam"]:.2f}'])
        w.writerow(["BS TOPLAM", "", f'{data["bs_total"]:.2f}'])
        fname = f"BABS_{y}_{m:02d}.csv"

    elif decl_type == "muhtasar":
        w.writerow(["MUHTASAR BEYANNAME TASLAĞI"])
        w.writerow(["Müşteri", client["name"]])
        w.writerow(["Dönem", f"{ay} {y}"])
        w.writerow([])
        w.writerow(["Firma", "VKN/TCKN", "Oran (%)", "Matrah (TL)", "Stopaj (TL)"])
        for r in data.get("rows", []):
            w.writerow([r["counterparty_name"], r["counterparty_tax_id"],
                        f'{r["stopaj_rate"]:.0f}', f'{r["matrah"]:.2f}', f'{r["stopaj_tutari"]:.2f}'])
        w.writerow([])
        w.writerow(["TOPLAM MATRAH", "", "", f'{data["total_matrah"]:.2f}', ""])
        w.writerow(["TOPLAM STOPAJ", "", "", "", f'{data["total_stopaj"]:.2f}'])
        fname = f"Muhtasar_{y}_{m:02d}.csv"

    elif decl_type == "gecici":
        w.writerow(["GEÇİCİ VERGİ BEYANNAME TASLAĞI"])
        w.writerow(["Müşteri", client["name"]])
        w.writerow(["Dönem", data.get("period", "")])
        w.writerow([])
        w.writerow(["Gelir (Satışlar)", f'{data["gelir"]:.2f}'])
        w.writerow(["Gider (Alışlar)", f'{data["gider"]:.2f}'])
        w.writerow(["Dönem Karı", f'{data["kar"]:.2f}'])
        w.writerow([f'Vergi Oranı %{data["vergi_orani"]:.0f}'])
        w.writerow(["Tahmini Vergi", f'{data["tahmini_vergi"]:.2f}'])
        fname = f"GeciciVergi_{y}_Q{(m-1)//3+1}.csv"
    else:
        flash("Bilinmeyen beyanname türü.", "error")
        return redirect(url_for("declarations"))

    output = buf.getvalue()
    return Response(output, mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={fname}"})


# ---------- tax calendar ----------

@app.route("/calendar")
@login_required
def tax_calendar():
    db = get_db()
    entries = db.execute("SELECT * FROM tax_calendar WHERE is_active=1 ORDER BY day_of_month").fetchall()
    now = date.today()
    calendar_data = []
    for e in entries:
        months = [int(m) for m in e["months"].split(",")]
        if now.month in months:
            try:
                deadline = now.replace(day=e["day_of_month"])
            except ValueError:
                continue
            days_left = (deadline - now).days
            calendar_data.append({
                "id": e["id"],
                "name": e["name"],
                "description": e["description"],
                "deadline": deadline.strftime("%d.%m.%Y"),
                "days_left": days_left,
                "passed": days_left < 0,
                "urgent": 0 <= days_left <= 3,
                "reminder_days": e["reminder_days_before"],
            })
    return render_template("calendar.html", calendar=calendar_data, now=now)


# ---------- risk ----------

@app.route("/risk")
@login_required
def risk():
    db = get_db()
    uid = session["user_id"]
    checks = db.execute("""
        SELECT * FROM risk_checks ORDER BY check_date DESC LIMIT 50
    """).fetchall()
    client_list = db.execute("SELECT id, name FROM clients WHERE user_id=? ORDER BY name", (uid,)).fetchall()
    return render_template("risk.html", checks=checks, clients=client_list)


@app.route("/api/risk/check", methods=["POST"])
@login_required
def api_risk_check():
    db = get_db()
    data = request.get_json()
    tax_id = data.get("tax_id", "").strip()
    if not tax_id:
        return jsonify({"error": "Vergi numarası gerekli"}), 400

    risk_level = "low"
    notes_parts = []

    if len(tax_id) == 10:
        notes_parts.append("Tüzel kişi (10 haneli VKN)")
    elif len(tax_id) == 11:
        notes_parts.append("Gerçek kişi (11 haneli TCKN)")
    else:
        risk_level = "high"
        notes_parts.append("Geçersiz numara uzunluğu")

    existing = db.execute("""
        SELECT COUNT(*) as cnt, MAX(check_date) as last_check
        FROM risk_checks WHERE tax_id=?
    """, (tax_id,)).fetchone()

    if existing["cnt"] > 3:
        notes_parts.append(f"Daha önce {existing['cnt']} kez sorgulanmış")

    db.execute("""
        INSERT INTO risk_checks (tax_id, company_name, is_efatura, risk_level, notes)
        VALUES (?,?,?,?,?)
    """, (tax_id, data.get("company_name", ""), None, risk_level, "; ".join(notes_parts)))
    db.commit()

    return jsonify({
        "tax_id": tax_id,
        "risk_level": risk_level,
        "notes": "; ".join(notes_parts),
        "is_efatura": None,
        "message": "Temel kontrol yapıldı. Luca bağlantısı aktif olduğunda e-fatura mükellefiyeti de sorgulanacak."
    })


@app.route("/api/risk/scan-client", methods=["POST"])
@login_required
def api_risk_scan_client():
    db = get_db()
    uid = session["user_id"]
    data = request.get_json()
    client_id = int(data.get("client_id", 0))

    client = db.execute("SELECT * FROM clients WHERE id=? AND user_id=?", (client_id, uid)).fetchone()
    if not client:
        return jsonify({"error": "Müşteri bulunamadı"}), 404

    counterparties = db.execute("""
        SELECT DISTINCT counterparty_tax_id, counterparty_name,
               SUM(total_amount) as toplam, COUNT(*) as fatura_sayisi
        FROM invoices WHERE client_id=? AND counterparty_tax_id IS NOT NULL AND counterparty_tax_id != ''
        GROUP BY counterparty_tax_id
    """, (client_id,)).fetchall()

    results = []
    for cp in counterparties:
        tid = cp["counterparty_tax_id"]
        risk = "low"
        notes = []
        if len(tid) not in (10, 11):
            risk = "high"
            notes.append("Geçersiz VKN/TCKN uzunluğu")
        if cp["toplam"] > 100000:
            notes.append(f"Yüksek işlem hacmi: {cp['toplam']:,.0f} TL")
            if risk != "high":
                risk = "medium"

        db.execute("""
            INSERT INTO risk_checks (tax_id, company_name, risk_level, notes)
            VALUES (?,?,?,?)
        """, (tid, cp["counterparty_name"], risk, "; ".join(notes)))

        results.append({
            "tax_id": tid,
            "name": cp["counterparty_name"],
            "total": cp["toplam"],
            "invoice_count": cp["fatura_sayisi"],
            "risk_level": risk,
            "notes": "; ".join(notes),
        })
    db.commit()
    return jsonify({"client": client["name"], "results": results})


# ---------- features page ----------

@app.route("/features")
@login_required
def features():
    return render_template("features.html")


# ---------- settings ----------

@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings():
    db = get_db()
    if request.method == "POST":
        for key in ("telegram_bot_token", "anthropic_api_key", "luca_username", "luca_password", "check_day", "reminder_days"):
            val = request.form.get(key, "").strip()
            if val:
                db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)", (key, val))
        db.commit()
        flash("Ayarlar kaydedildi.", "success")
    rows = db.execute("SELECT * FROM settings").fetchall()
    current = {r["key"]: r["value"] for r in rows}
    return render_template("settings.html", settings=current)


# ---------- telegram webhook ----------

@app.route("/api/telegram/webhook", methods=["POST"])
def telegram_webhook():
    data = request.get_json(silent=True)
    if not data:
        return "ok"

    message = data.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    if not chat_id:
        return "ok"
    photo = message.get("photo")
    document = message.get("document")
    text = message.get("text", "")

    db = get_db()

    if text == "/start":
        return _webhook_reply(chat_id, "Mali Asistan'a hos geldiniz!\n\nMali musavirinizin size verdigi kodu su sekilde gonderin:\n/kod ABC123\n\nKod girildikten sonra fatura veya fis fotograflarinizi dogrudan buraya gonderebilirsiniz.")

    if text.startswith("/kod "):
        code = text.replace("/kod ", "").strip()
        client = db.execute("SELECT * FROM clients WHERE LOWER(client_code)=LOWER(?)", (code,)).fetchone()
        if client:
            db.execute("UPDATE clients SET telegram_chat_id=? WHERE id=?", (str(chat_id), client["id"]))
            db.commit()
            return _webhook_reply(chat_id, f"Hesabiniz {client['name']} firmasina baglandi. Artik fatura fotograflarinizi gonderebilirsiniz.")
        else:
            return _webhook_reply(chat_id, "Bu kod gecersiz. Mali musavirinizden dogru kodu isteyin.")

    if photo:
        client = db.execute("SELECT * FROM clients WHERE telegram_chat_id=?", (str(chat_id),)).fetchone()
        if not client:
            return _webhook_reply(chat_id, "Once mali musavirinizin verdigi kodu /kod ABCDEF seklinde gonderin.")

        file_id = photo[-1]["file_id"]
        cursor = db.execute("""
            INSERT INTO invoices (client_id, invoice_type, invoice_date, source, photo_path, status, description)
            VALUES (?,?,?,?,?,?,?)
        """, (client["id"], "gelen", date.today().isoformat(), "telegram", file_id, "pending", "Bot uzerinden gonderildi, okuma bekliyor"))
        db.commit()
        invoice_id = cursor.lastrowid
        _update_client_score(db, client["id"])
        try:
            ocr_result = _read_invoice_photo(file_id, invoice_id, db)
        except Exception as ocr_err:
            ocr_result = None
            return _webhook_reply(chat_id, f"[HATA-1] {type(ocr_err).__name__}: {ocr_err}")
        if ocr_result:
            if ocr_result.get("mukerrer"):
                return _webhook_reply(chat_id, f"Bu fis zaten kayitli (fis no: {ocr_result.get('belge_no','?')}, tarih: {ocr_result.get('tarih','?')}, tutar: {ocr_result.get('toplam','?')} TL). Tekrar eklenmedi.")
            msg = f"Fatura okundu!\n\nSatici: {ocr_result.get('satici','?')}\nMatrah: {ocr_result.get('matrah','?')} TL\nKDV: {ocr_result.get('kdv','?')} TL\nToplam: {ocr_result.get('toplam','?')} TL\nTarih: {ocr_result.get('tarih','?')}"
            if ocr_result.get("belge_no"):
                msg += f"\nBelge No: {ocr_result['belge_no']}"
            if ocr_result.get("uyari"):
                msg += f"\n\n⚠ {ocr_result['uyari']}"
            return _webhook_reply(chat_id, msg)
        return _webhook_reply(chat_id, "Fatura alindi ama okunamadi. Detay icin /api/ocr-test adresine bakin.")

    if document:
        mime = (document.get("mime_type") or "").lower()
        if mime == "application/pdf":
            client = db.execute("SELECT * FROM clients WHERE telegram_chat_id=?", (str(chat_id),)).fetchone()
            if not client:
                return _webhook_reply(chat_id, "Once mali musavirinizin verdigi kodu /kod ABCDEF seklinde gonderin.")

            file_id = document["file_id"]
            cursor = db.execute("""
                INSERT INTO invoices (client_id, invoice_type, invoice_date, source, photo_path, status, description)
                VALUES (?,?,?,?,?,?,?)
            """, (client["id"], "gelen", date.today().isoformat(), "pdf", file_id, "pending", "PDF belgesi, okuma bekliyor"))
            db.commit()
            invoice_id = cursor.lastrowid
            _update_client_score(db, client["id"])
            try:
                ocr_result = _read_invoice_pdf(file_id, invoice_id, db)
            except Exception as ocr_err:
                ocr_result = None
                return _webhook_reply(chat_id, f"[HATA-PDF] {type(ocr_err).__name__}: {ocr_err}")
            if ocr_result:
                if ocr_result.get("mukerrer"):
                    return _webhook_reply(chat_id, f"Bu belge zaten kayitli (belge no: {ocr_result.get('belge_no','?')}, tarih: {ocr_result.get('tarih','?')}, tutar: {ocr_result.get('toplam','?')} TL). Tekrar eklenmedi.")
                src = "e-fatura" if ocr_result.get("belge_no", "").startswith(("GIB", "e-", "E-", "FTR", "SMM")) else "pdf"
                db.execute("UPDATE invoices SET source=? WHERE id=?", (src, invoice_id))
                db.commit()
                msg = f"PDF fatura okundu!\n\nSatici: {ocr_result.get('satici','?')}\nMatrah: {ocr_result.get('matrah','?')} TL\nKDV: {ocr_result.get('kdv','?')} TL\nToplam: {ocr_result.get('toplam','?')} TL\nTarih: {ocr_result.get('tarih','?')}"
                if ocr_result.get("belge_no"):
                    msg += f"\nBelge No: {ocr_result['belge_no']}"
                if ocr_result.get("uyari"):
                    msg += f"\n\n⚠ {ocr_result['uyari']}"
                return _webhook_reply(chat_id, msg)
            return _webhook_reply(chat_id, "PDF alindi ama okunamadi. Detay icin /api/ocr-test adresine bakin.")
        else:
            return _webhook_reply(chat_id, "Sadece PDF dosyasi veya fotograf gonderin. Diger dosya turleri desteklenmiyor.")

    return _webhook_reply(chat_id, "Fatura veya fis fotografi ya da PDF gonderin. Yardim icin /start yazin.")


def _webhook_reply(chat_id, text):
    return jsonify({"method": "sendMessage", "chat_id": chat_id, "text": text})


@app.route("/api/ocr-test")
def ocr_test():
    import requests as req
    import base64
    steps = []
    openai_key = os.environ.get("OPENAI_API_KEY", "")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    steps.append(f"0. DB: {'PostgreSQL' if _USE_PG else 'SQLite (VERI KALICI DEGIL!)'}")
    steps.append(f"1. OPENAI_API_KEY: {'VAR (' + openai_key[:10] + '...)' if openai_key else 'YOK'}")
    steps.append(f"2. TELEGRAM_BOT_TOKEN: {'VAR' if bot_token else 'YOK'}")

    db = get_db()
    invoices = db.execute("SELECT id, status, photo_path, amount FROM invoices ORDER BY id DESC LIMIT 3").fetchall()
    if not invoices:
        steps.append("3. Veritabaninda fatura yok.")
        return "<br>".join(steps)

    for inv in invoices:
        steps.append(f"3. Fatura #{inv['id']}: durum={inv['status']}, tutar={inv['amount']}, file_id={str(inv['photo_path'])[:25]}...")

        if inv['photo_path'] and inv['status'] == 'pending':
            try:
                fi = req.get(f"https://api.telegram.org/bot{bot_token}/getFile?file_id={inv['photo_path']}", timeout=10).json()
                fp = fi.get("result", {}).get("file_path", "")
                steps.append(f"   4. getFile: ok={fi.get('ok')} path={fp}")
                if not fp:
                    steps.append("   HATA: Telegram dosya yolu bos")
                    continue

                pd = req.get(f"https://api.telegram.org/file/bot{bot_token}/{fp}", timeout=15).content
                b64 = base64.b64encode(pd).decode("utf-8")
                steps.append(f"   5. Foto indirildi: {len(pd)} byte")

                resp = req.post("https://api.openai.com/v1/chat/completions", headers={
                    "Authorization": f"Bearer {openai_key}", "Content-Type": "application/json"
                }, json={
                    "model": "gpt-4o-mini",
                    "messages": [{"role": "user", "content": [
                        {"type": "text", "text": 'Bu faturanin satici, tutar, kdv, toplam ve tarih bilgilerini JSON olarak ver. Sadece JSON dondur.'},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
                    ]}], "max_tokens": 300
                }, timeout=45)
                rj = resp.json()
                if "error" in rj:
                    steps.append(f"   6. OpenAI HATA: {rj['error']}")
                    continue

                raw = rj['choices'][0]['message']['content'].strip()
                steps.append(f"   6. OpenAI ham cevap: {raw[:400]}")

                if "```" in raw:
                    raw = raw.split("```")[1]
                    if raw.startswith("json"):
                        raw = raw[4:]
                    raw = raw.strip()
                elif "{" in raw:
                    raw = raw[raw.index("{"):raw.rindex("}") + 1]

                data = json.loads(raw)
                if "fatura" in data:
                    data = data["fatura"]
                steps.append(f"   7. JSON parsed: {data}")

                def _pf(val):
                    if val is None: return 0
                    if isinstance(val, (int, float)): return float(val)
                    s = str(val).replace("TL","").replace("\u20ba","").strip().replace(".","").replace(",",".")
                    try: return float(s)
                    except: return 0

                satici = data.get("satici") or data.get("satirci") or ""
                toplam_raw = _pf(data.get("toplam"))
                kdv_raw = _pf(data.get("kdv"))
                kdv_dahil = data.get("kdv_dahil", True)

                if kdv_raw > 0 and toplam_raw > 0:
                    if kdv_dahil:
                        matrah = round(toplam_raw - kdv_raw, 2)
                        toplam = toplam_raw
                        kdv = kdv_raw
                    else:
                        matrah = toplam_raw
                        kdv = kdv_raw
                        toplam = round(toplam_raw + kdv_raw, 2)
                else:
                    matrah = toplam_raw
                    kdv = 0
                    toplam = toplam_raw

                steps.append(f"   7b. Hesaplama: matrah={matrah} kdv={kdv} toplam={toplam} kdv_dahil={kdv_dahil}")

                db.execute("""UPDATE invoices SET
                    amount=?, kdv_amount=?, total_amount=?,
                    counterparty_name=?, counterparty_tax_id=?,
                    invoice_date=COALESCE(?, invoice_date),
                    status='read', description=?
                    WHERE id=?""", (
                    matrah, kdv, toplam, satici,
                    data.get("vkn") or "", data.get("tarih"),
                    "Otomatik okundu", inv['id']
                ))
                db.commit()
                steps.append(f"   8. VERITABANI GUNCELLENDI: matrah={matrah} kdv={kdv} toplam={toplam}")
            except Exception as e:
                import traceback
                steps.append(f"   HATA: {type(e).__name__}: {e}")
                steps.append(f"   {traceback.format_exc()[:300]}")

    return "<br>".join(steps)


def _read_invoice_photo(file_id, invoice_id, db):
    import requests as req
    import base64
    import sys

    openai_key = os.environ.get("OPENAI_API_KEY", "")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not openai_key or not bot_token:
        print(f"[OCR] Anahtar eksik openai={bool(openai_key)} bot={bool(bot_token)}", file=sys.stderr)
        return None

    try:
        file_info = req.get(f"https://api.telegram.org/bot{bot_token}/getFile?file_id={file_id}", timeout=10).json()
        print(f"[OCR] getFile yanit: {file_info}", file=sys.stderr)
        file_path = file_info.get("result", {}).get("file_path", "")
        if not file_path:
            return None

        photo_data = req.get(f"https://api.telegram.org/file/bot{bot_token}/{file_path}", timeout=15).content
        b64_image = base64.b64encode(photo_data).decode("utf-8")
        print(f"[OCR] Fotograf indirildi, {len(photo_data)} byte", file=sys.stderr)

        resp = req.post("https://api.openai.com/v1/chat/completions", headers={
            "Authorization": f"Bearer {openai_key}",
            "Content-Type": "application/json"
        }, json={
            "model": "gpt-4o-mini",
            "messages": [{
                "role": "system",
                "content": 'Fatura veya fis fotograflarindan bilgi cikarirsin. Cevabinda YALNIZCA tek bir JSON nesnesi dondur, hicbir aciklama veya markdown ekleme. Ornek: {"satici":"ABC Ltd","vkn":"1234567890","belge_no":"FIS-001","toplam":120.00,"topkdv":20.00,"kdv_pilar":[{"oran":20,"kdv":20.00}],"kdv_dahil":true,"tarih":"2026-01-15"}. toplam: belgede yazan nihai tutar. topkdv: toplam KDV tutari. belge_no: fis numarasi, Z rapor no, fatura no veya belge uzerindeki benzersiz numara. kdv_pilar: her KDV orani icin ayri kayit, oran yuzde olarak (1, 10, 20 gibi), kdv o orandaki KDV tutari. Birden fazla oran varsa hepsini listele. kdv_dahil: yazarkasa fisi veya KDV dahil belgelerde true, KDV haric faturalarda false.'
            }, {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Bu fatura/fis fotografindaki bilgileri cikar."},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}}
                ]
            }],
            "max_tokens": 300
        }, timeout=45)

        resp_json = resp.json()
        print(f"[OCR] OpenAI yanit: {str(resp_json)[:500]}", file=sys.stderr)

        if "error" in resp_json:
            return None

        content = resp_json["choices"][0]["message"]["content"].strip()
        print(f"[OCR] Ham icerik: {content[:300]}", file=sys.stderr)
        data = _parse_openai_content(content)
        print(f"[OCR] Okunan veri: {data}", file=sys.stderr)

        return _process_ocr_data(data, invoice_id, db)
    except Exception as e:
        import traceback
        app.config["LAST_OCR_ERROR"] = f"{type(e).__name__}: {e}\n{traceback.format_exc()}"
        print(f"[OCR] Hata: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return None


def _para_to_float(val):
    if val is None:
        return 0
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).replace("TL", "").replace("₺", "").strip()
    s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return 0


def _process_ocr_data(data, invoice_id, db):
    import sys
    satici = data.get("satici") or data.get("satirci") or ""
    toplam_raw = _para_to_float(data.get("toplam"))
    topkdv_raw = _para_to_float(data.get("topkdv")) or _para_to_float(data.get("kdv"))
    kdv_dahil = data.get("kdv_dahil", True)
    kdv_pilar = data.get("kdv_pilar") or []
    vkn = data.get("vkn") or ""
    tarih = data.get("tarih")
    belge_no = data.get("belge_no") or data.get("fis_no") or ""
    dogrulandi = True
    uyari = ""

    if kdv_pilar and toplam_raw > 0:
        hesaplanan_kdv = 0
        for p in kdv_pilar:
            oran = _para_to_float(p.get("oran")) / 100.0
            if oran > 0 and kdv_dahil:
                p_kdv = round(toplam_raw - (toplam_raw / (1 + oran)), 2) if len(kdv_pilar) == 1 else round(_para_to_float(p.get("kdv_matrah", toplam_raw)) - (_para_to_float(p.get("kdv_matrah", toplam_raw)) / (1 + oran)), 2)
                hesaplanan_kdv += p_kdv
            elif oran > 0:
                p_kdv = round(toplam_raw * oran, 2)
                hesaplanan_kdv += p_kdv
            else:
                hesaplanan_kdv += _para_to_float(p.get("kdv"))

        fark = abs(hesaplanan_kdv - topkdv_raw)
        if fark > 0.10:
            dogrulandi = False
            uyari = f"KDV tutari dogrulanamadi (okunan={topkdv_raw}, hesaplanan={hesaplanan_kdv}, fark={fark:.2f})"
            print(f"[OCR] UYARI: {uyari}", file=sys.stderr)
        kdv = round(hesaplanan_kdv, 2)
    elif toplam_raw > 0 and topkdv_raw > 0:
        kdv = topkdv_raw
    else:
        kdv = 0

    if kdv_dahil and toplam_raw > 0:
        matrah = round(toplam_raw - kdv, 2)
        toplam = toplam_raw
    elif toplam_raw > 0:
        matrah = toplam_raw
        toplam = round(toplam_raw + kdv, 2)
    else:
        matrah = 0
        toplam = 0

    kdv_pilar_str = ""
    if kdv_pilar:
        parcalar = [f"%{int(p.get('oran',0))}: {_para_to_float(p.get('kdv',0)):.2f}" for p in kdv_pilar]
        kdv_pilar_str = " | ".join(parcalar)

    status = "read" if dogrulandi else "unverified"
    aciklama = "Otomatik okundu"
    if not dogrulandi:
        aciklama = f"DOGRULANMADI - kontrol gerekli. {uyari}"
    if kdv_pilar_str:
        aciklama += f" [KDV: {kdv_pilar_str}]"

    print(f"[OCR] Hesaplama: matrah={matrah} kdv={kdv} toplam={toplam} dogrulandi={dogrulandi} belge_no={belge_no}", file=sys.stderr)

    mukerrer = False
    if belge_no and tarih and toplam > 0:
        client_id_row = db.execute("SELECT client_id FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        if client_id_row:
            dup = db.execute("""SELECT id FROM invoices
                WHERE client_id=? AND receipt_no=? AND invoice_date=? AND total_amount=? AND id!=?""",
                (client_id_row["client_id"], belge_no, tarih, toplam, invoice_id)).fetchone()
            if dup:
                mukerrer = True
                db.execute("DELETE FROM invoices WHERE id=?", (invoice_id,))
                db.commit()
                print(f"[OCR] MUKERRER: fis {belge_no} zaten kayitli (mevcut id={dup['id']})", file=sys.stderr)
                return {"mukerrer": True, "belge_no": belge_no, "tarih": tarih, "toplam": toplam}

    db.execute("""UPDATE invoices SET
        amount=?, kdv_amount=?, total_amount=?,
        counterparty_name=?, counterparty_tax_id=?,
        invoice_date=COALESCE(?, invoice_date),
        receipt_no=?, status=?, description=?
        WHERE id=?""", (
        matrah, kdv, toplam, satici, vkn, tarih,
        belge_no, status, aciklama,
        invoice_id
    ))
    db.commit()
    print(f"[OCR] Fatura {invoice_id} guncellendi", file=sys.stderr)
    result = {"satici": satici, "matrah": matrah, "kdv": kdv, "toplam": toplam, "tarih": tarih, "belge_no": belge_no}
    if not dogrulandi:
        result["uyari"] = uyari
    return result


def _parse_openai_content(content):
    if "```" in content:
        content = content.split("```")[1]
        if content.startswith("json"):
            content = content[4:]
        content = content.strip()
    elif "{" in content:
        content = content[content.index("{"):content.rindex("}") + 1]
    data = json.loads(content)
    if "fatura" in data:
        data = data["fatura"]
    return data


def _read_invoice_pdf(file_id, invoice_id, db):
    import requests as req
    import base64
    import sys
    from io import BytesIO

    openai_key = os.environ.get("OPENAI_API_KEY", "")
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not openai_key or not bot_token:
        return None

    try:
        file_info = req.get(f"https://api.telegram.org/bot{bot_token}/getFile?file_id={file_id}", timeout=10).json()
        file_path = file_info.get("result", {}).get("file_path", "")
        if not file_path:
            return None

        pdf_data = req.get(f"https://api.telegram.org/file/bot{bot_token}/{file_path}", timeout=30).content
        print(f"[PDF] Indirildi, {len(pdf_data)} byte", file=sys.stderr)

        pdf_text = ""
        try:
            from PyPDF2 import PdfReader
            reader = PdfReader(BytesIO(pdf_data))
            for page in reader.pages:
                t = page.extract_text() or ""
                pdf_text += t + "\n"
        except Exception as pdf_err:
            print(f"[PDF] PyPDF2 hatasi: {pdf_err}", file=sys.stderr)

        pdf_text = pdf_text.strip()
        print(f"[PDF] Metin katmani: {len(pdf_text)} karakter", file=sys.stderr)

        system_prompt = 'Fatura veya fis bilgilerini cikarirsin. Cevabinda YALNIZCA tek bir JSON nesnesi dondur, hicbir aciklama veya markdown ekleme. Ornek: {"satici":"ABC Ltd","vkn":"1234567890","belge_no":"FIS-001","toplam":120.00,"topkdv":20.00,"kdv_pilar":[{"oran":20,"kdv":20.00}],"kdv_dahil":true,"tarih":"2026-01-15"}. toplam: belgede yazan nihai tutar. topkdv: toplam KDV tutari. belge_no: fatura no veya belge uzerindeki benzersiz numara. kdv_pilar: her KDV orani icin ayri kayit, oran yuzde olarak (1, 10, 20 gibi), kdv o orandaki KDV tutari. Birden fazla oran varsa hepsini listele. kdv_dahil: KDV dahil belgelerde true, KDV haric faturalarda false.'

        if len(pdf_text) > 50:
            print(f"[PDF] Metin katmani bulundu, metin olarak gonderiliyor", file=sys.stderr)
            user_content = f"Bu e-fatura/belge metninden bilgileri cikar:\n\n{pdf_text[:4000]}"
            resp = req.post("https://api.openai.com/v1/chat/completions", headers={
                "Authorization": f"Bearer {openai_key}",
                "Content-Type": "application/json"
            }, json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content}
                ],
                "max_tokens": 400
            }, timeout=45)
        else:
            print(f"[PDF] Metin katmani yok, goruntu olarak gonderiliyor", file=sys.stderr)
            b64_pdf = base64.b64encode(pdf_data).decode("utf-8")
            resp = req.post("https://api.openai.com/v1/chat/completions", headers={
                "Authorization": f"Bearer {openai_key}",
                "Content-Type": "application/json"
            }, json={
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": [
                        {"type": "text", "text": "Bu fatura/belge PDF goruntusundeki bilgileri cikar."},
                        {"type": "image_url", "image_url": {"url": f"data:application/pdf;base64,{b64_pdf}"}}
                    ]}
                ],
                "max_tokens": 400
            }, timeout=45)

        resp_json = resp.json()
        print(f"[PDF] OpenAI yanit: {str(resp_json)[:500]}", file=sys.stderr)
        if "error" in resp_json:
            return None

        content = resp_json["choices"][0]["message"]["content"].strip()
        print(f"[PDF] Ham icerik: {content[:300]}", file=sys.stderr)
        data = _parse_openai_content(content)
        print(f"[PDF] Okunan veri: {data}", file=sys.stderr)

        return _process_ocr_data(data, invoice_id, db)
    except Exception as e:
        import traceback
        app.config["LAST_OCR_ERROR"] = f"[PDF] {type(e).__name__}: {e}\n{traceback.format_exc()}"
        print(f"[PDF] Hata: {type(e).__name__}: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
        return None


@app.route("/api/ocr-error")
def ocr_error():
    err = app.config.get("LAST_OCR_ERROR", "Hata yok")
    return f"<pre>{err}</pre>"


# ---------- startup ----------

init_db()

# Tek seferlik temizlik: eski yanlis BAL PET SHOP kayitlari
try:
    _cdb = get_db()
    _cdb.execute("DELETE FROM invoices WHERE counterparty_name LIKE ? AND kdv_amount IN (33.15, 33.13)", ("%BAL PET%",))
    _cdb.commit()
    _cdb.close()
except Exception:
    pass

# ---------- run ----------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5050))
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("FLASK_DEBUG", "0") == "1")
