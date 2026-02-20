"""
Web Config UI for 3D Printer Monitor
Flask app with SQLite version history and .env management
"""

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from dotenv import dotenv_values
from flask import Flask, flash, jsonify, redirect, render_template, request, url_for

# ── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).parent
ENV_PATH = BASE_DIR / ".env"
DB_PATH  = BASE_DIR / "config.db"

# ── Field / Section Definitions ──────────────────────────────────────────────
FIELDS = [
    {"col": "ws_url",                   "env": "WS_URL",                    "type": "text",     "label": "WebSocket URL",          "section": "printer",  "wide": True},
    {"col": "line_token",               "env": "LINE_CHANNEL_ACCESS_TOKEN", "type": "password", "label": "Channel Access Token",   "section": "line",     "wide": True},
    {"col": "line_target_id",           "env": "LINE_TARGET_ID",            "type": "text",     "label": "Target ID (User/Group)", "section": "line",     "wide": False},
    {"col": "spool_size_g",             "env": "SPOOL_SIZE_G",              "type": "number",   "label": "Spool Size (g)",         "section": "filament", "wide": False},
    {"col": "spool_used_before_g",      "env": "SPOOL_USED_BEFORE_G",       "type": "number",   "label": "Used Before (g)",        "section": "filament", "wide": False},
    {"col": "filament_diameter_mm",     "env": "FILAMENT_DIAMETER_MM",      "type": "number",   "label": "Diameter (mm)",          "section": "filament", "wide": False},
    {"col": "filament_density_g_cm3",   "env": "FILAMENT_DENSITY_G_CM3",    "type": "number",   "label": "Density (g/cm³)",        "section": "filament", "wide": False},
    {"col": "material",                 "env": "MATERIAL",                  "type": "select",   "label": "Material",               "section": "filament", "wide": False},
    {"col": "filament_sensor_name",     "env": "FILAMENT_SENSOR_NAME",      "type": "text",     "label": "Sensor Name",            "section": "filament", "wide": False},
    {"col": "alert_filament_min_g",     "env": "ALERT_FILAMENT_MIN_G",      "type": "number",   "label": "Filament Min (g)",       "section": "alerts",   "wide": False},
    {"col": "alert_bed_temp_drop_c",    "env": "ALERT_BED_TEMP_DROP_C",     "type": "number",   "label": "Bed Temp Drop (°C)",     "section": "alerts",   "wide": False},
    {"col": "alert_nozzle_temp_drop_c", "env": "ALERT_NOZZLE_TEMP_DROP_C",  "type": "number",   "label": "Nozzle Temp Drop (°C)",  "section": "alerts",   "wide": False},
    {"col": "alert_print_only",         "env": "ALERT_PRINT_ONLY",          "type": "checkbox", "label": "Print-only alerts",      "section": "alerts",   "wide": False},
    {"col": "alert_cooldown_minutes",   "env": "ALERT_COOLDOWN_MINUTES",    "type": "number",   "label": "Cooldown (minutes)",     "section": "alerts",   "wide": False},
]

SECTIONS = [
    {"key": "printer",  "icon": "🖨️",  "title": "Printer"},
    {"key": "line",     "icon": "💬",  "title": "LINE Messaging API"},
    {"key": "filament", "icon": "🧵",  "title": "Filament"},
    {"key": "alerts",   "icon": "🔔",  "title": "Alert Thresholds"},
]

MATERIALS = ["PLA", "ABS", "PETG", "TPU", "ASA", "Nylon"]

COL_NAMES = [f["col"] for f in FIELDS]

# ── SQLite helpers ────────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    cols_ddl = ",\n    ".join(f"{c} TEXT" for c in COL_NAMES)
    sql = f"""
    CREATE TABLE IF NOT EXISTS config_versions (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        label      TEXT DEFAULT '',
        is_active  INTEGER NOT NULL DEFAULT 0,
        {cols_ddl}
    )
    """
    with get_db() as conn:
        conn.execute(sql)
        conn.commit()


def row_to_dict(row) -> dict:
    return dict(row) if row else {}


def get_all_versions() -> list[dict]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM config_versions ORDER BY id DESC"
        ).fetchall()
    return [row_to_dict(r) for r in rows]


def get_version(version_id: int) -> dict:
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM config_versions WHERE id = ?", (version_id,)
        ).fetchone()
    return row_to_dict(row)


# ── .env helpers ─────────────────────────────────────────────────────────────

def read_env() -> dict:
    """Read .env using python-dotenv (handles inline comments correctly)."""
    if not ENV_PATH.exists():
        return {}
    return dict(dotenv_values(ENV_PATH))


def write_env(env_map: dict):
    """Rewrite .env with section comments, preserving unknown keys at bottom."""
    # Collect keys we manage
    managed_env_keys = {f["env"] for f in FIELDS}

    # Read existing to preserve unknown keys
    existing = read_env()
    unknown_keys = {k: v for k, v in existing.items() if k not in managed_env_keys}

    lines = []

    section_fields: dict[str, list] = {}
    for f in FIELDS:
        section_fields.setdefault(f["section"], []).append(f)

    for sec in SECTIONS:
        lines.append(f"# ── {sec['title']} {'─' * max(1, 50 - len(sec['title']))}")
        for f in section_fields.get(sec["key"], []):
            val = env_map.get(f["env"], "")
            lines.append(f'{f["env"]}={val}')
        lines.append("")

    if unknown_keys:
        lines.append("# ── Other ──────────────────────────────────────────")
        for k, v in unknown_keys.items():
            lines.append(f"{k}={v}")
        lines.append("")

    ENV_PATH.write_text("\n".join(lines), encoding="utf-8")


# ── Flask app ─────────────────────────────────────────────────────────────────
app = Flask(__name__)
app.secret_key = os.urandom(24)


def _form_to_env(form) -> dict:
    """Convert form data to {ENV_KEY: value} dict."""
    result = {}
    for f in FIELDS:
        if f["type"] == "checkbox":
            result[f["env"]] = "true" if form.get(f["col"]) else "false"
        else:
            result[f["env"]] = form.get(f["col"], "")
    return result


def _form_to_cols(form) -> dict:
    """Convert form data to {col_name: value} dict for SQLite."""
    result = {}
    for f in FIELDS:
        if f["type"] == "checkbox":
            result[f["col"]] = "true" if form.get(f["col"]) else "false"
        else:
            result[f["col"]] = form.get(f["col"], "")
    return result


@app.route("/")
def index():
    versions = get_all_versions()
    current_env = read_env()
    # Build pre-filled form values from current .env (for initial load)
    form_values = {f["col"]: current_env.get(f["env"], "") for f in FIELDS}
    return render_template(
        "index.html",
        fields=FIELDS,
        sections=SECTIONS,
        materials=MATERIALS,
        versions=versions,
        form_values=form_values,
        current_env=current_env,
        env_path=str(ENV_PATH),
    )


@app.route("/save", methods=["POST"])
def save():
    activate = request.form.get("activate") == "1"
    label = request.form.get("label", "").strip()
    cols = _form_to_cols(request.form)

    placeholders = ", ".join("?" for _ in COL_NAMES)
    col_list = ", ".join(COL_NAMES)
    values = [cols[c] for c in COL_NAMES]

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with get_db() as conn:
        if activate:
            conn.execute("UPDATE config_versions SET is_active = 0")

        cursor = conn.execute(
            f"INSERT INTO config_versions (created_at, label, is_active, {col_list}) "
            f"VALUES (?, ?, ?, {placeholders})",
            [now, label, 1 if activate else 0] + values,
        )
        conn.commit()
        new_id = cursor.lastrowid

    if activate:
        env_map = _form_to_env(request.form)
        write_env(env_map)
        flash(f"Version #{new_id} saved and activated. Restart monitor to apply changes.", "success")
    else:
        flash(f"Version #{new_id} saved as draft.", "info")

    return redirect(url_for("index"))


@app.route("/activate/<int:version_id>", methods=["POST"])
def activate(version_id: int):
    ver = get_version(version_id)
    if not ver:
        flash("Version not found.", "error")
        return redirect(url_for("index"))

    with get_db() as conn:
        conn.execute("UPDATE config_versions SET is_active = 0")
        conn.execute("UPDATE config_versions SET is_active = 1 WHERE id = ?", (version_id,))
        conn.commit()

    # Build env_map from version row
    env_map = {f["env"]: ver.get(f["col"], "") or "" for f in FIELDS}
    write_env(env_map)
    flash(f"Version #{version_id} activated. Restart monitor to apply changes.", "success")
    return redirect(url_for("index"))


@app.route("/api/version/<int:version_id>")
def api_version(version_id: int):
    ver = get_version(version_id)
    if not ver:
        return jsonify({"error": "not found"}), 404
    return jsonify(ver)


@app.route("/delete/<int:version_id>", methods=["POST"])
def delete(version_id: int):
    ver = get_version(version_id)
    if not ver:
        flash("Version not found.", "error")
        return redirect(url_for("index"))

    if ver.get("is_active"):
        flash(f"Cannot delete active version #{version_id}. Activate another version first.", "error")
        return redirect(url_for("index"))

    with get_db() as conn:
        conn.execute("DELETE FROM config_versions WHERE id = ?", (version_id,))
        conn.commit()

    flash(f"Version #{version_id} deleted.", "info")
    return redirect(url_for("index"))


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    print(f"Config DB : {DB_PATH}")
    print(f"Env file  : {ENV_PATH}")
    app.run(host="0.0.0.0", port=5000, debug=True)
