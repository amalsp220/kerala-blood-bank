import json
import os
import random
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)


BASE_DIR = Path(__file__).resolve().parent
DATABASE_PATH = BASE_DIR / "data" / "blood_bank.sqlite3"
LOCATION_PATH = BASE_DIR / "data" / "kerala_locations.json"
BLOOD_GROUPS = ["A+", "A-", "B+", "B-", "AB+", "AB-", "O+", "O-"]
COOLDOWN_DAYS = 90
SQLITE_BACKEND = "sqlite"
POSTGRES_BACKEND = "postgres"


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.getenv("SECRET_KEY", "kerala-blood-bank-demo-secret")
    app.config["DATABASE_URL"] = resolve_database_url()
    app.config["DATABASE_BACKEND"] = detect_database_backend(app.config["DATABASE_URL"])
    app.config["LOCATIONS"] = load_locations()
    app.config["LOCATION_INDEX"] = build_location_index(app.config["LOCATIONS"])
    app.config["COOLDOWN_DAYS"] = COOLDOWN_DAYS

    with app.app_context():
        init_db()

    @app.before_request
    def load_logged_in_donor():
        donor_id = session.get("donor_id")
        g.current_donor = get_donor_by_id(donor_id) if donor_id else None

    @app.teardown_appcontext
    def close_connection(_exception):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.context_processor
    def inject_globals():
        return {
            "blood_groups": BLOOD_GROUPS,
            "current_year": date.today().year,
            "current_donor": g.get("current_donor"),
            "cooldown_days": COOLDOWN_DAYS,
        }

    @app.template_filter("pretty_date")
    def pretty_date(value):
        if not value:
            return "Not recorded"
        parsed = parse_iso_date(value)
        if not parsed:
            return value
        return parsed.strftime("%d %b %Y")

    @app.route("/")
    def home():
        donors = fetch_all("SELECT * FROM donors ORDER BY created_at DESC")
        stats = {
            "total_donors": len(donors),
            "eligible_donors": sum(1 for donor in donors if donor_is_searchable(donor)),
            "active_requests": fetch_one(
                "SELECT COUNT(*) AS count FROM blood_requests WHERE status = 'active'"
            )["count"],
            "covered_districts": len({donor["district"] for donor in donors}),
        }
        recent_requests = fetch_all(
            """
            SELECT * FROM blood_requests
            WHERE status = 'active'
            ORDER BY CASE WHEN priority = 'urgent' THEN 0 ELSE 1 END, created_at DESC
            LIMIT 3
            """
        )
        return render_template("home.html", stats=stats, recent_requests=recent_requests)

    @app.route("/register", methods=["GET", "POST"])
    def register():
        pending = session.get("pending_registration")
        form_data = pending["data"] if pending else {}

        if request.method == "POST":
            step = request.form.get("step", "details")
            if step == "details":
                form_data = extract_registration_form(request.form)
                errors, notices = validate_registration_form(
                    form_data, app.config["LOCATION_INDEX"]
                )
                if errors:
                    for error in errors:
                        flash(error, "error")
                else:
                    otp_code = generate_otp()
                    session["pending_registration"] = {
                        "otp": otp_code,
                        "data": form_data,
                        "created_at": datetime.now().isoformat(timespec="seconds"),
                    }
                    session.modified = True
                    flash(
                        f"Demo OTP generated for {mask_phone(form_data['phone'])}. "
                        f"Use {otp_code} to complete verification.",
                        "success",
                    )
                    for notice in notices:
                        flash(notice, "info")
                    return redirect(url_for("register"))
                for notice in notices:
                    flash(notice, "info")

            if step == "verify":
                pending = session.get("pending_registration")
                entered_otp = request.form.get("otp", "").strip()
                if not pending:
                    flash("The verification session expired. Please submit the form again.", "error")
                elif entered_otp != pending["otp"]:
                    flash("That OTP is incorrect. Please try again.", "error")
                else:
                    donor_id = create_donor(pending["data"])
                    session.pop("pending_registration", None)
                    session["donor_id"] = donor_id
                    flash("Registration complete. Your donor dashboard is now active.", "success")
                    return redirect(url_for("dashboard"))

        return render_template(
            "register.html",
            form_data=form_data,
            has_pending_registration=bool(session.get("pending_registration")),
            otp_hint=session.get("pending_registration", {}).get("otp"),
        )

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            phone = normalize_phone(request.form.get("phone", ""))
            dob = request.form.get("date_of_birth", "").strip()
            donor = fetch_one("SELECT * FROM donors WHERE phone = ?", (phone,))
            if not donor or donor["date_of_birth"] != dob:
                flash("Phone number and date of birth did not match our records.", "error")
            else:
                session["donor_id"] = donor["id"]
                flash(f"Welcome back, {donor['full_name']}.", "success")
                return redirect(url_for("dashboard"))
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out safely.", "success")
        return redirect(url_for("home"))

    @app.route("/dashboard")
    @login_required
    def dashboard():
        donor = get_donor_by_id(session["donor_id"])
        history = fetch_all(
            """
            SELECT * FROM donation_history
            WHERE donor_id = ?
            ORDER BY donation_date DESC, created_at DESC
            """,
            (donor["id"],),
        )
        summary = build_donor_summary(donor, history)
        matching_requests = fetch_all(
            """
            SELECT * FROM blood_requests
            WHERE status = 'active' AND patient_blood_group = ?
            ORDER BY CASE WHEN priority = 'urgent' THEN 0 ELSE 1 END, created_at DESC
            LIMIT 5
            """,
            (donor["blood_group"],),
        )
        matching_requests = [
            item
            for item in matching_requests
            if item["district"] == donor["district"] or item["taluk"] == donor["taluk"]
        ]
        return render_template(
            "dashboard.html",
            donor=donor,
            history=history,
            summary=summary,
            matching_requests=matching_requests,
        )

    @app.post("/dashboard/availability")
    @login_required
    def update_availability():
        donor = get_donor_by_id(session["donor_id"])
        status = request.form.get("availability_status", "available")
        if status not in {"available", "unavailable"}:
            flash("Invalid availability status.", "error")
            return redirect(url_for("dashboard"))
        execute_query(
            "UPDATE donors SET availability_status = ? WHERE id = ?",
            (status, donor["id"]),
        )
        flash("Availability status updated.", "success")
        return redirect(url_for("dashboard"))

    @app.post("/dashboard/donate")
    @login_required
    def mark_donated_today():
        donor = get_donor_by_id(session["donor_id"])
        today_value = date.today().isoformat()
        if donor["last_donation_date"] == today_value:
            flash("Today's donation is already recorded.", "info")
            return redirect(url_for("dashboard"))

        execute_query(
            """
            INSERT INTO donation_history (donor_id, donation_date, notes, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                donor["id"],
                today_value,
                "Marked from donor dashboard",
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        execute_query(
            "UPDATE donors SET last_donation_date = ? WHERE id = ?",
            (today_value, donor["id"]),
        )
        flash(
            "Donation saved. Your profile will automatically reappear in search after the 90-day cooldown.",
            "success",
        )
        return redirect(url_for("dashboard"))

    @app.route("/search")
    def search():
        filters = {
            "blood_group": request.args.get("blood_group", "").strip(),
            "district": request.args.get("district", "").strip(),
            "taluk": request.args.get("taluk", "").strip(),
            "village": request.args.get("village", "").strip(),
        }
        donors = []
        if any(filters.values()):
            donors = search_donors(filters)
            if not donors:
                flash("No eligible donors matched the current filters.", "info")
        return render_template("search.html", filters=filters, donors=donors)

    @app.route("/requests", methods=["GET", "POST"])
    def requests_board():
        form_data = {}
        if request.method == "POST":
            form_data = extract_request_form(request.form)
            errors = validate_request_form(form_data, app.config["LOCATION_INDEX"])
            if errors:
                for error in errors:
                    flash(error, "error")
            else:
                notified_count = count_matching_donors(
                    form_data["patient_blood_group"],
                    form_data["district"],
                    form_data["taluk"],
                    form_data["village"],
                )
                execute_query(
                    """
                    INSERT INTO blood_requests (
                        requester_name,
                        requester_phone,
                        patient_blood_group,
                        units_needed,
                        district,
                        taluk,
                        village,
                        hospital_name,
                        notes,
                        priority,
                        status,
                        alert_recipient_count,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        form_data["requester_name"],
                        form_data["requester_phone"],
                        form_data["patient_blood_group"],
                        form_data["units_needed"],
                        form_data["district"],
                        form_data["taluk"],
                        form_data["village"],
                        form_data["hospital_name"],
                        form_data["notes"],
                        form_data["priority"],
                        notified_count,
                        datetime.now().isoformat(timespec="seconds"),
                    ),
                )
                if form_data["priority"] == "urgent":
                    flash(
                        f"Urgent request posted. {notified_count} eligible donors matched the alert radius.",
                        "success",
                    )
                else:
                    flash("Blood request posted to the community board.", "success")
                return redirect(url_for("requests_board"))

        requests_list = fetch_all(
            """
            SELECT * FROM blood_requests
            WHERE status = 'active'
            ORDER BY CASE WHEN priority = 'urgent' THEN 0 ELSE 1 END, created_at DESC
            """
        )
        return render_template(
            "requests.html",
            form_data=form_data,
            requests_list=requests_list,
        )

    @app.route("/api/locations")
    def locations_api():
        return jsonify(app.config["LOCATIONS"])

    @app.route("/health")
    def health():
        return jsonify({"status": "ok"}), 200

    return app


def get_db():
    if "db" not in g:
        backend = get_database_backend()
        if backend == SQLITE_BACKEND:
            g.db = sqlite3.connect(get_database_url())
            g.db.row_factory = sqlite3.Row
        else:
            from psycopg import connect
            from psycopg.rows import dict_row

            g.db = connect(get_database_url(), row_factory=dict_row)
    return g.db


def init_db():
    if get_database_backend() == SQLITE_BACKEND:
        init_sqlite_db()
    else:
        init_postgres_db()


def fetch_one(query, params=()):
    cursor = get_db().execute(adapt_query(query), params)
    return cursor.fetchone()


def fetch_all(query, params=()):
    cursor = get_db().execute(adapt_query(query), params)
    return cursor.fetchall()


def execute_query(query, params=()):
    db = get_db()
    cursor = db.execute(adapt_query(query), params)
    db.commit()
    return cursor


def insert_and_get_id(sqlite_query, postgres_query, params=()):
    db = get_db()
    if get_database_backend() == SQLITE_BACKEND:
        cursor = db.execute(sqlite_query, params)
        db.commit()
        return cursor.lastrowid

    cursor = db.execute(adapt_query(postgres_query), params)
    inserted = cursor.fetchone()
    db.commit()
    return inserted["id"]


def load_locations():
    with LOCATION_PATH.open(encoding="utf-8") as handle:
        return json.load(handle)


def resolve_database_url():
    raw_url = os.getenv("DATABASE_URL", "").strip()
    if not raw_url:
        return str(DATABASE_PATH)
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql://", 1)
    return raw_url


def detect_database_backend(database_url):
    return POSTGRES_BACKEND if database_url.startswith("postgresql://") else SQLITE_BACKEND


def get_database_url():
    return current_app.config["DATABASE_URL"]


def get_database_backend():
    return current_app.config["DATABASE_BACKEND"]


def adapt_query(query):
    if get_database_backend() == POSTGRES_BACKEND:
        return query.replace("?", "%s")
    return query


def init_sqlite_db():
    db = get_db()
    db.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS donors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            phone TEXT NOT NULL UNIQUE,
            date_of_birth TEXT NOT NULL,
            age INTEGER NOT NULL,
            weight INTEGER NOT NULL,
            district TEXT NOT NULL,
            taluk TEXT NOT NULL,
            village TEXT NOT NULL,
            last_donation_date TEXT,
            availability_status TEXT NOT NULL DEFAULT 'available',
            otp_verified INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS donation_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            donor_id INTEGER NOT NULL,
            donation_date TEXT NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (donor_id) REFERENCES donors(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS blood_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            requester_name TEXT NOT NULL,
            requester_phone TEXT NOT NULL,
            patient_blood_group TEXT NOT NULL,
            units_needed INTEGER NOT NULL,
            district TEXT NOT NULL,
            taluk TEXT NOT NULL,
            village TEXT NOT NULL,
            hospital_name TEXT NOT NULL,
            notes TEXT,
            priority TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            alert_recipient_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_donor_group_location
        ON donors (blood_group, district, taluk, village);

        CREATE INDEX IF NOT EXISTS idx_request_group_location
        ON blood_requests (patient_blood_group, district, taluk, village);
        """
    )
    db.commit()


def init_postgres_db():
    statements = [
        """
        CREATE TABLE IF NOT EXISTS donors (
            id BIGSERIAL PRIMARY KEY,
            full_name TEXT NOT NULL,
            blood_group TEXT NOT NULL,
            phone TEXT NOT NULL UNIQUE,
            date_of_birth TEXT NOT NULL,
            age INTEGER NOT NULL,
            weight INTEGER NOT NULL,
            district TEXT NOT NULL,
            taluk TEXT NOT NULL,
            village TEXT NOT NULL,
            last_donation_date TEXT,
            availability_status TEXT NOT NULL DEFAULT 'available',
            otp_verified BOOLEAN NOT NULL DEFAULT TRUE,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS donation_history (
            id BIGSERIAL PRIMARY KEY,
            donor_id BIGINT NOT NULL REFERENCES donors(id) ON DELETE CASCADE,
            donation_date TEXT NOT NULL,
            notes TEXT,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS blood_requests (
            id BIGSERIAL PRIMARY KEY,
            requester_name TEXT NOT NULL,
            requester_phone TEXT NOT NULL,
            patient_blood_group TEXT NOT NULL,
            units_needed INTEGER NOT NULL,
            district TEXT NOT NULL,
            taluk TEXT NOT NULL,
            village TEXT NOT NULL,
            hospital_name TEXT NOT NULL,
            notes TEXT,
            priority TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            alert_recipient_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        )
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_donor_group_location
        ON donors (blood_group, district, taluk, village)
        """,
        """
        CREATE INDEX IF NOT EXISTS idx_request_group_location
        ON blood_requests (patient_blood_group, district, taluk, village)
        """,
    ]
    db = get_db()
    for statement in statements:
        db.execute(statement)
    db.commit()


def build_location_index(locations):
    index = {}
    for district in locations:
        index[district["name"]] = {
            taluk["name"]: set(taluk["villages"]) for taluk in district["taluks"]
        }
    return index


def validate_location(location_index, district, taluk, village):
    if district not in location_index:
        return False
    if taluk not in location_index[district]:
        return False
    if village not in location_index[district][taluk]:
        return False
    return True


def normalize_phone(value):
    digits = "".join(ch for ch in value if ch.isdigit())
    if digits.startswith("91") and len(digits) == 12:
        digits = digits[2:]
    return digits[-10:]


def mask_phone(value):
    digits = normalize_phone(value)
    if len(digits) < 4:
        return "Hidden"
    return f"******{digits[-4:]}"


def parse_iso_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def calculate_age(dob_text):
    dob = parse_iso_date(dob_text)
    if not dob:
        return None
    today = date.today()
    years = today.year - dob.year
    if (today.month, today.day) < (dob.month, dob.day):
        years -= 1
    return years


def next_eligible_date(last_donation):
    donation_date = parse_iso_date(last_donation)
    if not donation_date:
        return None
    return donation_date + timedelta(days=COOLDOWN_DAYS)


def is_within_cooldown(last_donation):
    eligible_on = next_eligible_date(last_donation)
    return bool(eligible_on and date.today() < eligible_on)


def donor_is_searchable(donor):
    return donor["availability_status"] == "available" and not is_within_cooldown(
        donor["last_donation_date"]
    )


def build_donor_summary(donor, history):
    next_date = next_eligible_date(donor["last_donation_date"])
    if next_date and next_date <= date.today():
        next_date = None
    searchable = donor_is_searchable(donor)
    return {
        "searchable": searchable,
        "manual_status": donor["availability_status"],
        "is_in_cooldown": is_within_cooldown(donor["last_donation_date"]),
        "next_eligible_date": next_date.isoformat() if next_date else None,
        "donation_count": len(history),
        "last_donation_label": donor["last_donation_date"],
    }


def generate_otp():
    return str(random.randint(100000, 999999))


def extract_registration_form(form):
    return {
        "full_name": form.get("full_name", "").strip(),
        "blood_group": form.get("blood_group", "").strip(),
        "phone": normalize_phone(form.get("phone", "")),
        "date_of_birth": form.get("date_of_birth", "").strip(),
        "weight": form.get("weight", "").strip(),
        "district": form.get("district", "").strip(),
        "taluk": form.get("taluk", "").strip(),
        "village": form.get("village", "").strip(),
        "last_donation_date": form.get("last_donation_date", "").strip(),
    }


def validate_registration_form(form_data, location_index):
    errors = []
    notices = []

    if not form_data["full_name"]:
        errors.append("Full name is required.")
    if form_data["blood_group"] not in BLOOD_GROUPS:
        errors.append("Please choose a valid blood group.")
    if len(form_data["phone"]) != 10:
        errors.append("Please enter a valid 10-digit phone number.")
    if fetch_one("SELECT id FROM donors WHERE phone = ?", (form_data["phone"],)):
        errors.append("This phone number is already registered.")

    age = calculate_age(form_data["date_of_birth"])
    if age is None:
        errors.append("Please enter a valid date of birth.")
    elif age < 18 or age > 65:
        errors.append("Donor age must be between 18 and 65 years.")
    form_data["age"] = age

    try:
        weight = int(form_data["weight"])
    except ValueError:
        weight = 0
    if weight < 50:
        errors.append("Minimum donor weight is 50 kg.")
    form_data["weight"] = weight

    if not validate_location(
        location_index,
        form_data["district"],
        form_data["taluk"],
        form_data["village"],
    ):
        errors.append("Please choose a valid district, taluk, and village combination.")

    last_donation_date = parse_iso_date(form_data["last_donation_date"])
    if form_data["last_donation_date"] and not last_donation_date:
        errors.append("Last donation date is invalid.")
    elif last_donation_date and last_donation_date > date.today():
        errors.append("Last donation date cannot be in the future.")
    elif last_donation_date and is_within_cooldown(last_donation_date.isoformat()):
        notices.append(
            f"Registration will continue, but this donor will stay hidden until "
            f"{next_eligible_date(last_donation_date.isoformat()).strftime('%d %b %Y')}."
        )

    return errors, notices


def create_donor(form_data):
    donor_id = insert_and_get_id(
        (
            """
            INSERT INTO donors (
                full_name,
                blood_group,
                phone,
                date_of_birth,
                age,
                weight,
                district,
                taluk,
                village,
                last_donation_date,
                availability_status,
                otp_verified,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', 1, ?)
            """
        ),
        (
            """
            INSERT INTO donors (
                full_name,
                blood_group,
                phone,
                date_of_birth,
                age,
                weight,
                district,
                taluk,
                village,
                last_donation_date,
                availability_status,
                otp_verified,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available', TRUE, ?)
            RETURNING id
            """
        ),
        (
            form_data["full_name"],
            form_data["blood_group"],
            form_data["phone"],
            form_data["date_of_birth"],
            form_data["age"],
            form_data["weight"],
            form_data["district"],
            form_data["taluk"],
            form_data["village"],
            form_data["last_donation_date"] or None,
            datetime.now().isoformat(timespec="seconds"),
        ),
    )

    if form_data["last_donation_date"]:
        execute_query(
            """
            INSERT INTO donation_history (donor_id, donation_date, notes, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                donor_id,
                form_data["last_donation_date"],
                "Imported during registration",
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    return donor_id


def get_donor_by_id(donor_id):
    if not donor_id:
        return None
    return fetch_one("SELECT * FROM donors WHERE id = ?", (donor_id,))


def search_donors(filters):
    query = "SELECT * FROM donors WHERE 1 = 1"
    params = []

    if filters["blood_group"]:
        query += " AND blood_group = ?"
        params.append(filters["blood_group"])
    if filters["district"]:
        query += " AND district = ?"
        params.append(filters["district"])
    if filters["taluk"]:
        query += " AND taluk = ?"
        params.append(filters["taluk"])
    if filters["village"]:
        query += " AND village = ?"
        params.append(filters["village"])

    query += " ORDER BY created_at DESC"
    donors = fetch_all(query, tuple(params))
    return [donor for donor in donors if donor_is_searchable(donor)]


def extract_request_form(form):
    return {
        "requester_name": form.get("requester_name", "").strip(),
        "requester_phone": normalize_phone(form.get("requester_phone", "")),
        "patient_blood_group": form.get("patient_blood_group", "").strip(),
        "units_needed": form.get("units_needed", "").strip(),
        "district": form.get("district", "").strip(),
        "taluk": form.get("taluk", "").strip(),
        "village": form.get("village", "").strip(),
        "hospital_name": form.get("hospital_name", "").strip(),
        "notes": form.get("notes", "").strip(),
        "priority": form.get("priority", "normal").strip(),
    }


def validate_request_form(form_data, location_index):
    errors = []
    if not form_data["requester_name"]:
        errors.append("Requester name is required.")
    if len(form_data["requester_phone"]) != 10:
        errors.append("Please enter a valid requester phone number.")
    if form_data["patient_blood_group"] not in BLOOD_GROUPS:
        errors.append("Please choose a valid blood group.")
    try:
        units_needed = int(form_data["units_needed"])
    except ValueError:
        units_needed = 0
    if units_needed < 1:
        errors.append("Units needed must be at least 1.")
    form_data["units_needed"] = units_needed
    if form_data["priority"] not in {"normal", "urgent"}:
        errors.append("Invalid priority value.")
    if not form_data["hospital_name"]:
        errors.append("Hospital name is required.")
    if not validate_location(
        location_index,
        form_data["district"],
        form_data["taluk"],
        form_data["village"],
    ):
        errors.append("Please choose a valid district, taluk, and village combination.")
    return errors


def count_matching_donors(blood_group, district, taluk, village):
    return len(
        search_donors(
            {
                "blood_group": blood_group,
                "district": district,
                "taluk": taluk,
                "village": village,
            }
        )
    )


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if not session.get("donor_id"):
            flash("Please log in to access the donor dashboard.", "info")
            return redirect(url_for("login"))
        return view(**kwargs)

    return wrapped_view
