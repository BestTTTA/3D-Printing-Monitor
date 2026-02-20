"""
3D Printer Realtime Monitor — Klipper / Moonraker WebSocket
LINE Messaging API + .env config + Docker/TTY support

รัน:          python monitor.py
Docker:       docker-compose up -d
"""
import asyncio
import json
import math
import datetime
import sys
import logging
import os
from concurrent.futures import ThreadPoolExecutor

from dotenv import load_dotenv
import websockets

# ── .env ─────────────────────────────────────────────────────────────────────
load_dotenv()

# ── Config ───────────────────────────────────────────────────────────────────
WS_URL                   = os.environ["WS_URL"]
LINE_TOKEN               = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "")
LINE_TARGET              = os.getenv("LINE_TARGET_ID", "")
SPOOL_SIZE_G             = float(os.getenv("SPOOL_SIZE_G", "1000"))
SPOOL_USED_BEFORE_G      = float(os.getenv("SPOOL_USED_BEFORE_G", "0"))
FILAMENT_DIAMETER_MM     = float(os.getenv("FILAMENT_DIAMETER_MM", "1.75"))
FILAMENT_DENSITY_G_CM3   = float(os.getenv("FILAMENT_DENSITY_G_CM3", "1.24"))
MATERIAL                 = os.getenv("MATERIAL", "PLA")
FILAMENT_SENSOR_NAME     = os.getenv("FILAMENT_SENSOR_NAME", "")
ALERT_FILAMENT_MIN_G     = float(os.getenv("ALERT_FILAMENT_MIN_G", "100"))
ALERT_BED_TEMP_DROP_C    = float(os.getenv("ALERT_BED_TEMP_DROP_C", "5"))
ALERT_NOZZLE_TEMP_DROP_C = float(os.getenv("ALERT_NOZZLE_TEMP_DROP_C", "10"))
ALERT_PRINT_ONLY         = os.getenv("ALERT_PRINT_ONLY", "true").lower() == "true"
ALERT_COOLDOWN_MINUTES   = float(os.getenv("ALERT_COOLDOWN_MINUTES", "5"))

# ── TTY detection ─────────────────────────────────────────────────────────────
IS_TTY = sys.stdout.isatty()

# ── Logging (always configured; used as primary output in non-TTY/Docker mode)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("monitor")

# ── Rich (TTY only) ───────────────────────────────────────────────────────────
if IS_TTY:
    from rich.live import Live
    from rich.table import Table
    from rich.panel import Panel
    from rich.layout import Layout
    from rich.columns import Columns
    from rich.console import Console
    from rich import box

# ── State ─────────────────────────────────────────────────────────────────────
state: dict = {
    "extruder":         {"temperature": 0.0, "target": 0.0, "power": 0.0},
    "heater_bed":       {"temperature": 0.0, "target": 0.0, "power": 0.0},
    "heater_bed1":      {"temperature": 0.0},
    "heater_bed2":      {"temperature": 0.0},
    "heater_bed3":      {"temperature": 0.0},
    "print_stats":      {
        "state": "unknown", "total_duration": 0.0,
        "print_duration": 0.0, "filename": "", "filament_used": 0.0,
    },
    "gcode_move":       {"gcode_position": [0.0, 0.0, 0.0, 0.0]},
    "motion_report":    {"live_position": [0.0, 0.0, 0.0, 0.0], "live_extruder_velocity": 0.0},
    "system_stats":     {"cputime": 0.0, "memavail": 0},
    "filament_sensor":  {"filament_detected": True, "enabled": True},
    "last_gcode":       "",
    "connected":        False,
    "prev_print_state": "",
    "active_alerts":    [],
    "blink":            False,
}

last_alert: dict[str, datetime.datetime] = {}
_executor    = ThreadPoolExecutor(max_workers=2)
_first_connect = True

# ── Subscribe message ──────────────────────────────────────────────────────────
def build_subscribe_msg() -> dict:
    objects: dict = {
        "heater_bed":                 None,
        "heater_generic heater_bed1": None,
        "heater_generic heater_bed2": None,
        "heater_generic heater_bed3": None,
        "extruder":                   None,
        "print_stats":                None,
        "system_stats":               None,
        "gcode_move":                 None,
        "motion_report":              None,
    }
    if FILAMENT_SENSOR_NAME:
        objects[f"filament_switch_sensor {FILAMENT_SENSOR_NAME}"] = None
    return {
        "jsonrpc": "2.0",
        "method":  "printer.objects.subscribe",
        "params":  {"objects": objects},
        "id": 1,
    }

# ── Helpers ───────────────────────────────────────────────────────────────────
def mm_to_grams(mm: float) -> float:
    r = FILAMENT_DIAMETER_MM / 2
    return (math.pi * r ** 2 * mm / 1000) * FILAMENT_DENSITY_G_CM3


def fmt_duration(seconds: float) -> str:
    sec = max(0, int(seconds))
    h, rem = divmod(sec, 3600)
    m, s   = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def bar(ratio: float, width: int = 18) -> str:
    filled = int(min(ratio, 1.0) * width)
    return "█" * filled + "░" * (width - filled)


def temp_color(current: float, target: float) -> str:
    if target <= 0:
        return "white"
    diff = abs(current - target)
    return "bright_green" if diff < 2 else ("yellow" if diff < 15 else "red")


def filament_calc() -> tuple[float, float]:
    """Return (remaining_g, total_used_g)."""
    used_this = mm_to_grams(state["print_stats"].get("filament_used", 0.0))
    total     = SPOOL_USED_BEFORE_G + used_this
    remaining = max(0.0, SPOOL_SIZE_G - total)
    return remaining, total

# ── LINE Messaging API ────────────────────────────────────────────────────────
def _send_line_sync(text: str):
    """Blocking LINE push — called in thread pool to avoid blocking asyncio."""
    if not LINE_TOKEN or not LINE_TARGET:
        return
    import requests
    try:
        resp = requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={"Authorization": f"Bearer {LINE_TOKEN}"},
            json={"to": LINE_TARGET, "messages": [{"type": "text", "text": text}]},
            timeout=10,
        )
        if resp.status_code != 200:
            log.warning("LINE API %d: %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        log.warning("LINE send error: %s", exc)


async def send_line(text: str):
    loop = asyncio.get_event_loop()
    await loop.run_in_executor(_executor, _send_line_sync, text)

# ── Alert cooldown ────────────────────────────────────────────────────────────
def cooldown_ok(key: str) -> bool:
    now  = datetime.datetime.now()
    last = last_alert.get(key)
    if last is None or (now - last).total_seconds() > ALERT_COOLDOWN_MINUTES * 60:
        last_alert[key] = now
        return True
    return False

# ── Alert checker ─────────────────────────────────────────────────────────────
async def check_alerts() -> tuple[float, float]:
    """Check thresholds, send LINE alerts with cooldown. Returns (remaining_g, total_used_g)."""
    ps           = state["print_stats"]
    is_printing  = ps.get("state", "") == "printing"
    should_check = (not ALERT_PRINT_ONLY) or is_printing

    remaining_g, total_used_g = filament_calc()
    new_alerts: list[dict] = []

    # ── Filament Low
    if remaining_g < ALERT_FILAMENT_MIN_G:
        new_alerts.append({
            "type": "filament_low",
            "msg":  f"Filament เหลือน้อย: {remaining_g:.0f}g (threshold: {ALERT_FILAMENT_MIN_G:.0f}g)",
        })
        if cooldown_ok("filament_low"):
            await send_line(f"⚠️ Filament เหลือน้อย: {remaining_g:.0f}g\nSpool: {SPOOL_SIZE_G:.0f}g")

    # ── Filament Runout (sensor)
    if not state["filament_sensor"].get("filament_detected", True):
        new_alerts.append({
            "type": "filament_runout",
            "msg":  "เส้นหมด! filament runout sensor triggered",
        })
        if cooldown_ok("filament_runout"):
            await send_line("🚨 เส้นหมด! printer หยุดแล้ว")

    if should_check:
        # ── Bed temp drop
        bed_temp   = state["heater_bed"]["temperature"]
        bed_target = state["heater_bed"].get("target", 0.0)
        if bed_target > 0 and bed_temp < bed_target - ALERT_BED_TEMP_DROP_C:
            new_alerts.append({
                "type": "bed_temp",
                "msg":  f"Bed เย็นเกิน: {bed_temp:.1f}°C (target {bed_target:.0f}°C)",
            })
            if cooldown_ok("bed_temp"):
                await send_line(f"⚠️ Bed เย็นเกิน: {bed_temp:.1f}°C (target {bed_target:.0f}°C)")

        # ── Nozzle temp drop
        nozzle_temp   = state["extruder"]["temperature"]
        nozzle_target = state["extruder"].get("target", 0.0)
        if nozzle_target > 0 and nozzle_temp < nozzle_target - ALERT_NOZZLE_TEMP_DROP_C:
            new_alerts.append({
                "type": "nozzle_temp",
                "msg":  f"Nozzle เย็นเกิน: {nozzle_temp:.1f}°C (target {nozzle_target:.0f}°C)",
            })
            if cooldown_ok("nozzle_temp"):
                await send_line(f"⚠️ Nozzle เย็นเกิน: {nozzle_temp:.1f}°C (target {nozzle_target:.0f}°C)")

    # ── Print state change
    ps_state = ps.get("state", "")
    prev     = state["prev_print_state"]
    if ps_state != prev:
        filename = ps.get("filename") or "—"
        duration = fmt_duration(ps.get("total_duration", 0))
        if ps_state == "printing":
            await send_line(f"🖨️ เริ่ม print: {filename}")
        elif ps_state == "complete":
            await send_line(f"✅ Print เสร็จแล้ว: {filename}\nเวลา: {duration}")
        elif ps_state == "paused":
            await send_line(f"⏸️ Print หยุดชั่วคราว: {filename}")
        elif ps_state == "error":
            await send_line(f"❌ Print error: {filename}")
        state["prev_print_state"] = ps_state

    # ── Merge with existing (preserve timestamps)
    existing = {a["type"]: a for a in state["active_alerts"]}
    merged   = []
    for a in new_alerts:
        if a["type"] in existing:
            a["since"] = existing[a["type"]]["since"]
        else:
            a["since"] = datetime.datetime.now()
        merged.append(a)
    state["active_alerts"] = merged
    state["blink"] = not state["blink"]

    return remaining_g, total_used_g

# ── State update ───────────────────────────────────────────────────────────────
def apply_update(data: dict):
    KEY_MAP = {
        "extruder":                   "extruder",
        "heater_bed":                 "heater_bed",
        "heater_generic heater_bed1": "heater_bed1",
        "heater_generic heater_bed2": "heater_bed2",
        "heater_generic heater_bed3": "heater_bed3",
        "print_stats":                "print_stats",
        "system_stats":               "system_stats",
        "gcode_move":                 "gcode_move",
        "motion_report":              "motion_report",
    }
    for api_key, state_key in KEY_MAP.items():
        if api_key in data:
            state[state_key].update(data[api_key])

    # Dynamic filament sensor key
    if FILAMENT_SENSOR_NAME:
        sensor_key = f"filament_switch_sensor {FILAMENT_SENSOR_NAME}"
        if sensor_key in data:
            state["filament_sensor"].update(data[sensor_key])

# ── Rich display (TTY) ────────────────────────────────────────────────────────
def make_display(remaining_g: float, total_used_g: float):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ps  = state["print_stats"]
    ext = state["extruder"]
    bed = state["heater_bed"]
    al  = state["active_alerts"]

    conn = "[bold bright_green]● CONNECTED[/]" if state["connected"] else "[bold red]● DISCONNECTED[/]"
    header = Panel(
        f"[bold white]3D Printer Realtime Monitor[/]   {conn}   [dim]{now}[/]",
        style="on dark_blue", box=box.HORIZONTALS, padding=(0, 1),
    )

    # ── Temperatures
    temp_t = Table(title="[bold cyan]Temperatures[/]", box=box.ROUNDED, expand=True, show_lines=True)
    temp_t.add_column("Heater",  style="cyan", no_wrap=True, min_width=10)
    temp_t.add_column("Current", justify="right", min_width=9)
    temp_t.add_column("Target",  justify="right", min_width=8)
    temp_t.add_column("Power",   justify="right", min_width=6)
    temp_t.add_column("Bar",     min_width=18)

    alert_types = {a["type"] for a in al}

    def add_temp(label, current, target, power=None, alert_type=None):
        color = temp_color(current, target)
        t_str = f"{target:.0f}°C" if target > 0 else "—"
        p_str = f"{power * 100:.0f}%" if power is not None else "—"
        b_str = (
            f"[{color}]{bar(current / target if target > 0 else 0)}[/]"
            if target > 0 else "[dim]──────────────────[/]"
        )
        warn = " [blink bold red]⚠[/]" if alert_type and alert_type in alert_types else ""
        temp_t.add_row(f"{label}{warn}", f"[{color}]{current:.1f}°C[/]", t_str, p_str, b_str)

    add_temp("Nozzle", ext["temperature"], ext.get("target", 0.0), ext.get("power"), "nozzle_temp")
    add_temp("Bed",    bed["temperature"], bed.get("target", 0.0), bed.get("power"), "bed_temp")
    add_temp("Zone 1", state["heater_bed1"]["temperature"], 0)
    add_temp("Zone 2", state["heater_bed2"]["temperature"], 0)
    add_temp("Zone 3", state["heater_bed3"]["temperature"], 0)

    # ── Filament
    used_pct   = min(total_used_g / SPOOL_SIZE_G * 100, 100) if SPOOL_SIZE_G > 0 else 0
    rem_pct    = 100 - used_pct
    used_mm    = ps.get("filament_used", 0.0)
    fil_color  = "bright_green" if rem_pct > 25 else ("yellow" if rem_pct > 10 else "red")
    fil_filled = int(used_pct / 100 * 18)
    fil_bar    = (
        f"[dim][[/][{fil_color}]{'█' * fil_filled}[/]"
        f"[dim]{'░' * (18 - fil_filled)}[/][dim]][/]"
    )
    rem_color  = "bright_green" if remaining_g > ALERT_FILAMENT_MIN_G else "bold red"
    fil_alert  = (
        " [blink bold red]⚠[/]"
        if "filament_low" in alert_types or "filament_runout" in alert_types else ""
    )

    fil_t = Table(title=f"[bold cyan]Filament ({MATERIAL})[/]", box=box.ROUNDED, expand=True, show_lines=True)
    fil_t.add_column("", style="cyan", no_wrap=True)
    fil_t.add_column("", justify="right")
    fil_t.add_row("Spool",             f"{SPOOL_SIZE_G:.0f} g")
    fil_t.add_row("ก่อนหน้า (offset)", f"{SPOOL_USED_BEFORE_G:.1f} g")
    used_this_g = total_used_g - SPOOL_USED_BEFORE_G
    fil_t.add_row("ใช้ print นี้",    f"{used_this_g:.1f} g  ({used_mm:.0f} mm)")
    fil_t.add_row("รวมใช้ไป",         f"{total_used_g:.1f} g  ({used_pct:.1f}%)")
    fil_t.add_row(f"เหลือ{fil_alert}", f"[{rem_color}]{remaining_g:.1f} g  ({rem_pct:.1f}%)[/]")
    fil_t.add_row("Alert threshold",   f"< {ALERT_FILAMENT_MIN_G:.0f} g")
    fil_t.add_row("Progress",          fil_bar)

    # ── Print Status
    printer_state = ps.get("state", "unknown")
    s_color = {
        "printing": "bright_green", "paused": "yellow",
        "complete": "cyan",         "error":  "red",
    }.get(printer_state, "white")
    filename = ps.get("filename") or "—"
    if len(filename) > 32:
        filename = "…" + filename[-31:]

    stats_t = Table(title="[bold cyan]Print Status[/]", box=box.ROUNDED, expand=True, show_lines=True)
    stats_t.add_column("", style="cyan", no_wrap=True)
    stats_t.add_column("", justify="right")
    stats_t.add_row("State",      f"[{s_color}]{printer_state}[/]")
    stats_t.add_row("File",       filename)
    stats_t.add_row("Total Time", fmt_duration(ps.get("total_duration", 0)))
    stats_t.add_row("Print Time", fmt_duration(ps.get("print_duration", 0)))
    stats_t.add_row("GCode",      state["last_gcode"][:40] if state["last_gcode"] else "—")

    # ── Position & Motion
    gpos = state["gcode_move"].get("gcode_position", [0.0, 0.0, 0.0, 0.0])
    vel  = state["motion_report"].get("live_extruder_velocity", 0.0)

    def safe(lst, i):
        try:    return float(lst[i])
        except: return 0.0

    pos_t = Table(title="[bold cyan]Position & Motion[/]", box=box.ROUNDED, expand=True, show_lines=True)
    pos_t.add_column("", style="cyan", no_wrap=True)
    pos_t.add_column("", justify="right")
    pos_t.add_row("X",          f"{safe(gpos, 0):.2f} mm")
    pos_t.add_row("Y",          f"{safe(gpos, 1):.2f} mm")
    pos_t.add_row("Z",          f"{safe(gpos, 2):.2f} mm")
    pos_t.add_row("E velocity", f"{vel:.2f} mm/s")
    pos_t.add_row("Sys Mem",    f"{state['system_stats'].get('memavail', 0) / 1024:.0f} MB")

    # ── Alerts panel
    if al:
        blink = state["blink"]
        lines = [
            f"[{'bold red' if blink else 'red'}]⚠  {a['msg']}[/]"
            f"  [dim](since {a['since'].strftime('%H:%M:%S')})[/]"
            for a in al
        ]
        alert_body, alert_style, alert_title = "\n".join(lines), "red", "[bold red]⚠  ALERTS  ⚠[/]"
    else:
        alert_body  = "[bright_green]✓  ระบบปกติ — ไม่มี alert[/]"
        alert_style = "green"
        alert_title = "[bold green]Alerts[/]"

    alert_panel = Panel(alert_body, title=alert_title, border_style=alert_style, box=box.ROUNDED, padding=(0, 1))

    layout = Layout()
    layout.split_column(
        Layout(header,                         name="header", size=3),
        Layout(Columns([temp_t, fil_t]),       name="row1",   size=11),
        Layout(Columns([stats_t, pos_t]),      name="row2",   size=9),
        Layout(alert_panel,                    name="alerts", size=max(3, len(al) + 2)),
    )
    return layout

# ── Log display (Docker / non-TTY) ────────────────────────────────────────────
def log_status(remaining_g: float, total_used_g: float):
    ps  = state["print_stats"]
    ext = state["extruder"]
    bed = state["heater_bed"]
    log.info(
        "state=%s file=%s nozzle=%.1f/%.0f°C bed=%.1f/%.0f°C filament_remain=%.0fg",
        ps.get("state", "unknown"),
        ps.get("filename") or "—",
        ext["temperature"], ext.get("target", 0.0),
        bed["temperature"], bed.get("target", 0.0),
        remaining_g,
    )

# ── WebSocket monitor loop ────────────────────────────────────────────────────
async def monitor():
    global _first_connect
    subscribe_msg = build_subscribe_msg()

    live = None
    if IS_TTY:
        console = Console()
        remaining_g, total_used_g = filament_calc()
        live = Live(
            make_display(remaining_g, total_used_g),
            refresh_per_second=4, screen=True, console=console,
        )
        live.start()

    try:
        while True:
            try:
                async with websockets.connect(
                    WS_URL, ping_interval=20, ping_timeout=10, open_timeout=10
                ) as ws:
                    state["connected"] = True
                    is_first = _first_connect
                    _first_connect = False

                    await ws.send(json.dumps(subscribe_msg))

                    suffix = "" if is_first else " (reconnect)"
                    if not IS_TTY:
                        log.info("✅ เชื่อมต่อ printer แล้ว%s", suffix)
                    await send_line(f"✅ เชื่อมต่อ printer แล้ว{suffix}")

                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except json.JSONDecodeError:
                            continue

                        method = msg.get("method", "")
                        params = msg.get("params", [])

                        if method == "notify_status_update" and params:
                            apply_update(params[0])
                        elif method == "notify_gcode_response" and params:
                            state["last_gcode"] = params[0]

                        remaining_g, total_used_g = await check_alerts()
                        if live:
                            live.update(make_display(remaining_g, total_used_g))
                        else:
                            log_status(remaining_g, total_used_g)

            except Exception as exc:
                state["connected"] = False
                if not IS_TTY:
                    log.warning("⚠️ ขาดการเชื่อมต่อ: %s", exc)
                await send_line(f"⚠️ ขาดการเชื่อมต่อ printer\n{exc}")

                if live:
                    remaining_g, total_used_g = filament_calc()
                    live.update(make_display(remaining_g, total_used_g))
                await asyncio.sleep(5)

    finally:
        if live:
            live.stop()

# ── Startup LINE check ────────────────────────────────────────────────────────
def send_line_startup_check():
    """Verify LINE credentials by sending a startup message synchronously."""
    if not LINE_TOKEN or not LINE_TARGET:
        log.warning("LINE_CHANNEL_ACCESS_TOKEN or LINE_TARGET_ID not set — notifications disabled")
        return
    import requests
    try:
        resp = requests.post(
            "https://api.line.me/v2/bot/message/push",
            headers={"Authorization": f"Bearer {LINE_TOKEN}"},
            json={"to": LINE_TARGET, "messages": [{"type": "text", "text": "🚀 Printer Monitor เริ่มทำงานแล้ว"}]},
            timeout=10,
        )
        if resp.status_code != 200:
            log.warning("LINE startup check failed %d: %s", resp.status_code, resp.text[:200])
        else:
            log.info("LINE startup message sent OK")
    except Exception as exc:
        log.warning("LINE startup check error: %s", exc)

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    if FILAMENT_SENSOR_NAME:
        log.info("Filament sensor: filament_switch_sensor %s", FILAMENT_SENSOR_NAME)
    else:
        log.warning("FILAMENT_SENSOR_NAME not set — filament runout detection disabled")

    send_line_startup_check()

    try:
        asyncio.run(monitor())
    except KeyboardInterrupt:
        log.info("Monitor หยุดแล้ว")
