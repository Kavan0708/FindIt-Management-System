from flask import Flask, render_template, request, redirect, url_for, jsonify
from werkzeug.utils import secure_filename
import sqlite3
import os
from datetime import datetime
import uuid

app = Flask(__name__)
DATABASE = "findit.db"
UPLOAD_FOLDER = os.path.join("static", "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

os.makedirs(UPLOAD_FOLDER, exist_ok=True)


def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn


def add_column_if_missing(conn, table, column, definition):
    columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in columns:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def create_database():
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_name TEXT NOT NULL,
            item_type TEXT NOT NULL,
            location TEXT NOT NULL,
            description TEXT,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    add_column_if_missing(conn, "reports", "image_path", "TEXT")
    add_column_if_missing(conn, "reports", "contact_email", "TEXT")
    add_column_if_missing(conn, "reports", "reporter_name", "TEXT")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient_email TEXT,
            title TEXT NOT NULL,
            message TEXT NOT NULL,
            notification_type TEXT DEFAULT 'match',
            is_read INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT UNIQUE,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            sender TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            report_id INTEGER,
            rating INTEGER,
            comment TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_uploaded_image(file):
    if not file or not file.filename:
        return None
    if not allowed_file(file.filename):
        return None
    original = secure_filename(file.filename)
    stamp = datetime.now().strftime("%Y%m%d%H%M%S%f")
    filename = f"{stamp}_{original}"
    file.save(os.path.join(app.config["UPLOAD_FOLDER"], filename))
    return f"uploads/{filename}"


def make_notification(conn, recipient_email, title, message, notification_type="match"):
    conn.execute("""
        INSERT INTO notifications
        (recipient_email, title, message, notification_type, is_read, created_at)
        VALUES (?, ?, ?, ?, 0, ?)
    """, (
        recipient_email or "",
        title,
        message,
        notification_type,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ))


def calculate_match(lost, found):
    score = 0
    reasons = []

    lost_name = lost["item_name"].strip().lower()
    found_name = found["item_name"].strip().lower()
    if lost_name == found_name:
        score += 50
        reasons.append("same item name")
    elif lost_name in found_name or found_name in lost_name:
        score += 30
        reasons.append("similar item name")

    if lost["item_type"].strip().lower() == found["item_type"].strip().lower():
        score += 20
        reasons.append("same type")

    if lost["location"].strip().lower() == found["location"].strip().lower():
        score += 30
        reasons.append("same location")

    # A photo is useful evidence, but this demo does not claim to do AI image recognition.
    if lost["image_path"] and found["image_path"]:
        score += 5
        reasons.append("both reports have photos")

    return min(score, 100), reasons


def build_matches(lost_items, found_items):
    matches = []
    for lost in lost_items:
        for found in found_items:
            score, reasons = calculate_match(lost, found)
            if score >= 50:
                matches.append({
                    "lost_id": lost["id"],
                    "found_id": found["id"],
                    "lost_item": lost["item_name"],
                    "found_item": found["item_name"],
                    "location": found["location"],
                    "score": score,
                    "reasons": reasons,
                    "lost_image": lost["image_path"],
                    "found_image": found["image_path"]
                })
    return sorted(matches, key=lambda x: x["score"], reverse=True)


def create_match_notifications(conn):
    lost_items = conn.execute("SELECT * FROM reports WHERE status = 'Lost'").fetchall()
    found_items = conn.execute("SELECT * FROM reports WHERE status = 'Found'").fetchall()

    for lost in lost_items:
        for found in found_items:
            score, _ = calculate_match(lost, found)
            if score < 50:
                continue

            already = conn.execute("""
                SELECT id FROM notifications
                WHERE message LIKE ? OR message LIKE ?
                LIMIT 1
            """, (
                f"%lost report #{lost['id']}%found report #{found['id']}%",
                f"%found report #{found['id']}%lost report #{lost['id']}%"
            )).fetchone()
            if already:
                continue

            lost_email = lost["contact_email"] or ""
            found_email = found["contact_email"] or ""
            make_notification(
                conn,
                lost_email,
                "Possible owner match found 🔔",
                f"A found item may match your lost '{lost['item_name']}'. Review the photo/details and verify ownership. (lost report #{lost['id']} / found report #{found['id']})",
                "match"
            )
            make_notification(
                conn,
                found_email,
                "Possible owner located 🔔",
                f"Your found '{found['item_name']}' may belong to someone who reported it lost. Review the match and use safe verification. (found report #{found['id']} / lost report #{lost['id']})",
                "match"
            )


def log_activity(conn, action, details=""):
    conn.execute("INSERT INTO activity_logs (action, details, created_at) VALUES (?, ?, ?)",
                 (action, details, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))


def chatbot_reply(message, conn):
    """Privacy-friendly local AI-style assistant using intent/keyword matching and live DB data.
    It does not send user data to an external service and never asks for passwords, PINs or card details.
    """
    text = (message or "").strip().lower()
    lost = conn.execute("SELECT COUNT(*) FROM reports WHERE status='Lost'").fetchone()[0]
    found = conn.execute("SELECT COUNT(*) FROM reports WHERE status='Found'").fetchone()[0]
    returned = conn.execute("SELECT COUNT(*) FROM reports WHERE status='Returned'").fetchone()[0]
    unread = conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read=0").fetchone()[0]

    if not text:
        return "Hi! I'm FindIt AI Assistant. Ask me about reporting an item, matching, notifications, safety, or your dashboard."
    if any(k in text for k in ["hello", "hi", "hey", "namaste"]):
        return "Hi! 👋 I’m FindIt AI Assistant. How can I help with your lost & found report?"
    if "how" in text and any(k in text for k in ["report", "lost", "found"]):
        return "To report an item, click Report Lost or Report Found, enter the item name, type and location, then optionally add a photo and safe contact details."
    if any(k in text for k in ["match", "matching", "ai"]):
        return "FindIt compares item name, type, location, description and photo availability to find possible matches. A match is only a suggestion—not proof of ownership."
    if any(k in text for k in ["notification", "notify", "alert"]):
        return f"You currently have {unread} unread notification(s). Notifications are created when FindIt detects a possible lost/found connection."
    if any(k in text for k in ["privacy", "safe", "security", "password", "pin", "cvv"]):
        return "For safety, never share passwords, PINs, CVVs, full card numbers or banking credentials. Use private ownership clues and let a person/admin confirm ownership."
    if any(k in text for k in ["status", "dashboard", "statistics", "stats", "count"]):
        return f"Dashboard status: {lost} lost, {found} found, {returned} returned reports."
    if "photo" in text or "image" in text:
        return "You can upload PNG, JPG, JPEG, WEBP or GIF photos up to 5 MB. A photo helps a human review a possible match."
    if "database" in text or "data" in text:
        return "Your FindIt app stores reports, notifications, chatbot messages, feedback, users and activity logs in SQLite (findit.db)."
    if "delete" in text:
        return "Use the delete action on a report when you want to remove it. Keep only information that is needed for the lost & found process."
    if "thank" in text:
        return "You're welcome! 😊"
    return "I can help with reports, AI matches, photos, notifications, database data, privacy and dashboard stats. Try: ‘How do I report a lost item?’"


def dashboard_data():
    conn = get_db()
    lost_count = conn.execute("SELECT COUNT(*) FROM reports WHERE status = 'Lost'").fetchone()[0]
    found_count = conn.execute("SELECT COUNT(*) FROM reports WHERE status = 'Found'").fetchone()[0]
    returned_count = conn.execute("SELECT COUNT(*) FROM reports WHERE status = 'Returned'").fetchone()[0]
    total_count = conn.execute("SELECT COUNT(*) FROM reports").fetchone()[0]
    reports = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 50").fetchall()
    lost_items = conn.execute("SELECT * FROM reports WHERE status = 'Lost'").fetchall()
    found_items = conn.execute("SELECT * FROM reports WHERE status = 'Found'").fetchall()
    matches = build_matches(lost_items, found_items)
    recent = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 5").fetchall()
    notifications = conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT 30").fetchall()
    unread_notifications = conn.execute("SELECT COUNT(*) FROM notifications WHERE is_read = 0").fetchone()[0]
    conn.close()
    return lost_count, found_count, returned_count, total_count, reports, recent, matches, notifications, unread_notifications


@app.route("/")
def dashboard():
    data = dashboard_data()
    return render_template(
        "dashboard.html",
        lost_count=data[0], found_count=data[1], returned_count=data[2], total_count=data[3],
        reports=data[4], recent=data[5], matches=data[6], notifications=data[7],
        unread_notifications=data[8]
    )


def save_report(status):
    item_name = request.form.get("item_name", "").strip()
    item_type = request.form.get("item_type", "").strip()
    location = request.form.get("location", "").strip()
    description = request.form.get("description", "").strip()
    contact_email = request.form.get("contact_email", "").strip()
    reporter_name = request.form.get("reporter_name", "").strip() or "FindIt user"

    if not item_name or not item_type or not location:
        return "Please fill Item Name, Item Type and Location.", 400

    image_path = save_uploaded_image(request.files.get("item_photo"))
    conn = get_db()
    conn.execute("""
        INSERT INTO reports
        (item_name, item_type, location, description, status, created_at, image_path, contact_email, reporter_name)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item_name, item_type, location, description, status,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"), image_path,
        contact_email, reporter_name
    ))
    log_activity(conn, f"Created {status.lower()} report", f"reporter={reporter_name}; item={item_name}")
    conn.commit()

    # Immediately check whether this new report connects to an existing report.
    create_match_notifications(conn)
    conn.commit()
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/report-lost", methods=["POST"])
def report_lost():
    return save_report("Lost")


@app.route("/report-found", methods=["POST"])
def report_found():
    return save_report("Found")


@app.route("/delete/<int:report_id>", methods=["POST"])
def delete_report(report_id):
    conn = get_db()
    conn.execute("DELETE FROM reports WHERE id = ?", (report_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/returned/<int:report_id>", methods=["POST"])
def mark_returned(report_id):
    conn = get_db()
    conn.execute("UPDATE reports SET status = 'Returned' WHERE id = ?", (report_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("dashboard"))


@app.route("/notifications/read", methods=["POST"])
def read_notifications():
    conn = get_db()
    conn.execute("UPDATE notifications SET is_read = 1")
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.route("/api/search")
def api_search():
    query = request.args.get("q", "").strip()
    conn = get_db()
    if query:
        rows = conn.execute("""
            SELECT * FROM reports
            WHERE item_name LIKE ? OR item_type LIKE ? OR location LIKE ? OR description LIKE ?
            ORDER BY id DESC
        """, tuple([f"%{query}%"] * 4)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 50").fetchall()
    data = [dict(row) for row in rows]
    conn.close()
    return jsonify(data)


@app.route("/api/chat", methods=["POST"])
def api_chat():
    payload = request.get_json(silent=True) or {}
    message = str(payload.get("message", "")).strip()
    session_id = str(payload.get("session_id") or uuid.uuid4())
    if not message:
        return jsonify({"ok": False, "error": "Message is required."}), 400
    conn = get_db()
    conn.execute("INSERT INTO chat_messages (session_id, sender, message, created_at) VALUES (?, 'user', ?, ?)",
                 (session_id, message, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    reply = chatbot_reply(message, conn)
    conn.execute("INSERT INTO chat_messages (session_id, sender, message, created_at) VALUES (?, 'assistant', ?, ?)",
                 (session_id, reply, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    log_activity(conn, "Chatbot message", f"session={session_id}")
    conn.commit()
    conn.close()
    return jsonify({"ok": True, "reply": reply, "session_id": session_id})


@app.route("/api/chat/history")
def chat_history():
    session_id = request.args.get("session_id", "").strip()
    if not session_id:
        return jsonify([])
    conn = get_db()
    rows = conn.execute("SELECT sender, message, created_at FROM chat_messages WHERE session_id=? ORDER BY id ASC LIMIT 100", (session_id,)).fetchall()
    conn.close()
    return jsonify([dict(row) for row in rows])


@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    payload = request.get_json(silent=True) or {}
    rating = int(payload.get("rating", 0) or 0)
    rating = max(1, min(5, rating))
    report_id = payload.get("report_id")
    comment = str(payload.get("comment", "")).strip()[:1000]
    conn = get_db()
    conn.execute("INSERT INTO feedback (report_id, rating, comment, created_at) VALUES (?, ?, ?, ?)",
                 (report_id, rating, comment, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
    conn.commit()
    conn.close()
    return jsonify({"ok": True})


@app.errorhandler(413)
def too_large(_error):
    return "Photo is too large. Please upload an image smaller than 5 MB.", 413


if __name__ == "__main__":
    create_database()
    app.run(debug=True, host="127.0.0.1", port=5000)
