#!/usr/bin/env python3
"""
MOC Car Log - Autonomous Firestore-First Cloud & Cross-Node Live Backup Daemon
สำนักงานพาณิชย์จังหวัดเพชรบุรี

หน้าที่:
1. ดึงข้อมูลทั้งหมดจาก Cloud Firestore (moc-car-log) อัตโนมัติทุก 10 นาที
2. เมื่อตรวจพบการเปลี่ยนแปลง จะอัปเดตลง SQLite โลคอล (car_log.db) + สร้าง Snapshot ใน backups/
3. ส่งข้อมูลทริปที่เปลี่ยนแปลงไปอัปเดตบน Render (https://moc-carlog.onrender.com) แบบคู่ขนาน
4. Commit & Push ขึ้น GitHub และ Mirror ไปยัง Drive D: บนเครื่องไอ้ตี้ (192.168.1.37) อัตโนมัติ
"""

import os
import sys
import time
import json
import sqlite3
import hashlib
import logging
import subprocess
import requests
from datetime import datetime

# Setup paths
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "car_log.db")
BACKUPS_DIR = os.path.join(BASE_DIR, "backups")
LOG_PATH = os.path.join(BASE_DIR, "auto_backup.log")
LAST_FS_HASH_PATH = os.path.join(BACKUPS_DIR, ".last_firestore_hash")
RENDER_BASE_URL = os.environ.get("RENDER_URL", "https://moc-carlog.onrender.com").rstrip("/")
FIREBASE_PROJECT_ID = "moc-car-log"
FIRESTORE_BASE_URL = f"https://firestore.googleapis.com/v1/projects/{FIREBASE_PROJECT_ID}/databases/(default)/documents"
FIREBASE_TOKEN_PATH = os.path.expanduser("~/.config/configstore/firebase-tools.json")

os.makedirs(BACKUPS_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_PATH, encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("AutoBackupDaemon")


def get_firebase_token(force_refresh=False):
    if force_refresh:
        logger.info("Refreshing Firebase CLI OAuth token...")
        subprocess.run(
            ["firebase", "projects:list", "--json"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    if not os.path.exists(FIREBASE_TOKEN_PATH):
        raise FileNotFoundError(f"Firebase token file not found: {FIREBASE_TOKEN_PATH}")
    with open(FIREBASE_TOKEN_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    tok = data.get("tokens", {}).get("access_token", "")
    if not tok:
        raise RuntimeError("No access_token found in firebase-tools.json")
    return tok


def from_firestore_value(v):
    if "nullValue" in v:
        return None
    if "booleanValue" in v:
        return bool(v["booleanValue"])
    if "integerValue" in v:
        return int(v["integerValue"])
    if "doubleValue" in v:
        return float(v["doubleValue"])
    if "stringValue" in v:
        return v["stringValue"]
    if "timestampValue" in v:
        return v["timestampValue"]
    if "arrayValue" in v:
        return [from_firestore_value(x) for x in v["arrayValue"].get("values", [])]
    if "mapValue" in v:
        return {k: from_firestore_value(val) for k, val in v["mapValue"].get("fields", {}).items()}
    return None


def fetch_firestore_collection(col_name, token):
    docs = {}
    page_token = None
    headers = {"Authorization": f"Bearer {token}"}
    while True:
        params = {"pageSize": 300}
        if page_token:
            params["pageToken"] = page_token
        res = requests.get(f"{FIRESTORE_BASE_URL}/{col_name}", headers=headers, params=params, timeout=20)
        if res.status_code == 401:
            raise PermissionError("Firestore token expired (401)")
        if res.status_code != 200:
            raise RuntimeError(f"Firestore GET {col_name} failed: HTTP {res.status_code} {res.text[:200]}")
        payload = res.json()
        for doc in payload.get("documents", []):
            doc_id = doc["name"].split("/")[-1]
            fields = {k: from_firestore_value(v) for k, v in doc.get("fields", {}).items()}
            docs[doc_id] = fields
        page_token = payload.get("nextPageToken")
        if not page_token:
            break
    return docs


def pull_all_from_firestore():
    collections = [
        "settings",
        "drivers",
        "vehicles",
        "trips",
        "maintenance_logs",
        "driver_monthly_logs",
        "driver_timesheet_logs",
        "driver_verification_logs",
        "driver_monthly_approvals",
    ]
    token = get_firebase_token(force_refresh=False)
    try:
        return {col: fetch_firestore_collection(col, token) for col in collections}
    except PermissionError:
        token = get_firebase_token(force_refresh=True)
        return {col: fetch_firestore_collection(col, token) for col in collections}


def update_local_sqlite(fs_data):
    trips = fs_data.get("trips", {})
    if not trips:
        logger.warning("Firestore returned 0 trips; aborting local DB overwrite for safety.")
        return False

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    # 1. Settings
    sys_settings = fs_data.get("settings", {}).get("system", {})
    for k, v in sys_settings.items():
        cur.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(k), "" if v is None else str(v)),
        )

    # 2. Drivers
    for doc_id, d in fs_data.get("drivers", {}).items():
        did = d.get("id") or int(doc_id)
        is_act = 1 if (d.get("is_active") in (1, True, None)) else 0
        cur.execute(
            """
            INSERT INTO drivers (id, name, nickname, avatar_color, phone, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name=excluded.name, nickname=excluded.nickname,
                avatar_color=excluded.avatar_color, phone=excluded.phone, is_active=excluded.is_active
            """,
            (did, d.get("name", ""), d.get("nickname", ""), d.get("avatar_color", "#2563eb"), d.get("phone", ""), is_act),
        )

    # 3. Vehicles
    for doc_id, v in fs_data.get("vehicles", {}).items():
        vid = v.get("id") or int(doc_id)
        is_act = 1 if (v.get("is_active") in (1, True, None)) else 0
        cur.execute(
            """
            INSERT INTO vehicles (id, license_plate, model, current_mileage, is_active, primary_driver_id, next_oil_change_mileage)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                license_plate=excluded.license_plate, model=excluded.model,
                current_mileage=excluded.current_mileage, is_active=excluded.is_active,
                primary_driver_id=excluded.primary_driver_id, next_oil_change_mileage=excluded.next_oil_change_mileage
            """,
            (
                vid,
                v.get("license_plate", ""),
                v.get("model", ""),
                int(v.get("current_mileage") or 0),
                is_act,
                int(v.get("primary_driver_id") or 1),
                int(v.get("next_oil_change_mileage") or 60000),
            ),
        )

    # 4. Trips (upsert + remove deleted trips)
    fs_trip_ids = set()
    for doc_id, t in trips.items():
        tid = int(t.get("id") or doc_id)
        fs_trip_ids.add(tid)
        status = t.get("status") or ("completed" if t.get("arrive_mileage") else "departed")
        if status == "arrived":
            status = "completed"
        cur.execute(
            """
            INSERT INTO trips (
                id, vehicle_id, driver_id, trip_number, month_year,
                depart_date, depart_time, depart_mileage, depart_image_path,
                approver, destination,
                arrive_date, arrive_time, arrive_mileage, arrive_image_path, distance_km,
                fuel_liters, fuel_cost, fuel_authorizer, status, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                vehicle_id=excluded.vehicle_id, driver_id=excluded.driver_id,
                trip_number=excluded.trip_number, month_year=excluded.month_year,
                depart_date=excluded.depart_date, depart_time=excluded.depart_time,
                depart_mileage=excluded.depart_mileage, approver=excluded.approver,
                destination=excluded.destination, arrive_date=excluded.arrive_date,
                arrive_time=excluded.arrive_time, arrive_mileage=excluded.arrive_mileage,
                distance_km=excluded.distance_km, fuel_liters=excluded.fuel_liters,
                fuel_cost=excluded.fuel_cost, fuel_authorizer=excluded.fuel_authorizer,
                status=excluded.status, notes=excluded.notes, updated_at=excluded.updated_at
            """,
            (
                tid,
                int(t.get("vehicle_id") or 1),
                int(t.get("driver_id") or 1),
                int(t.get("trip_number") or 1),
                t.get("month_year") or (t.get("depart_date") or "")[:7],
                t.get("depart_date") or "",
                t.get("depart_time") or "",
                int(t.get("depart_mileage") or 0),
                t.get("depart_image_path"),
                t.get("approver") or "",
                t.get("destination") or "",
                t.get("arrive_date"),
                t.get("arrive_time"),
                int(t["arrive_mileage"]) if t.get("arrive_mileage") is not None else None,
                t.get("arrive_image_path"),
                int(t.get("distance_km") or 0),
                float(t.get("fuel_liters") or 0.0),
                float(t.get("fuel_cost") or 0.0),
                t.get("fuel_authorizer") or "",
                status,
                t.get("notes") or "",
                t.get("created_at") or datetime.now().isoformat(),
                t.get("updated_at") or datetime.now().isoformat(),
            ),
        )

    cur.execute("SELECT id FROM trips")
    local_ids = {r[0] for r in cur.fetchall()}
    for del_id in local_ids - fs_trip_ids:
        cur.execute("DELETE FROM trips WHERE id = ?", (del_id,))

    # 5. Driver monthly logs, timesheet logs, verification logs, approvals, maintenance
    for _, l in fs_data.get("driver_monthly_logs", {}).items():
        if "driver_id" in l and "report_month" in l and "day_num" in l:
            cur.execute(
                """
                INSERT INTO driver_monthly_logs (driver_id, report_month, day_num, work_detail, is_manual_edit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(driver_id, report_month, day_num) DO UPDATE SET
                    work_detail=excluded.work_detail, is_manual_edit=excluded.is_manual_edit, updated_at=excluded.updated_at
                """,
                (int(l["driver_id"]), l["report_month"], int(l["day_num"]), l.get("work_detail", ""), int(l.get("is_manual_edit") or 1), l.get("updated_at", "")),
            )

    for _, ts in fs_data.get("driver_timesheet_logs", {}).items():
        if "driver_id" in ts and "report_month" in ts and "day_num" in ts:
            cur.execute(
                """
                INSERT INTO driver_timesheet_logs (driver_id, report_month, day_num, time_in, time_out, remarks, is_manual_edit, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(driver_id, report_month, day_num) DO UPDATE SET
                    time_in=excluded.time_in, time_out=excluded.time_out, remarks=excluded.remarks,
                    is_manual_edit=excluded.is_manual_edit, updated_at=excluded.updated_at
                """,
                (int(ts["driver_id"]), ts["report_month"], int(ts["day_num"]), ts.get("time_in", ""), ts.get("time_out", ""), ts.get("remarks", ""), int(ts.get("is_manual_edit") or 1), ts.get("updated_at", "")),
            )

    for _, vl in fs_data.get("driver_verification_logs", {}).items():
        if "driver_id" in vl and "report_month" in vl and "day_num" in vl:
            cur.execute(
                """
                INSERT INTO driver_verification_logs (driver_id, report_month, day_num, is_verified, officer_notes, verified_by, verified_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(driver_id, report_month, day_num) DO UPDATE SET
                    is_verified=excluded.is_verified, officer_notes=excluded.officer_notes,
                    verified_by=excluded.verified_by, verified_at=excluded.verified_at
                """,
                (int(vl["driver_id"]), vl["report_month"], int(vl["day_num"]), int(vl.get("is_verified") or 0), vl.get("officer_notes", ""), vl.get("verified_by", ""), vl.get("verified_at", "")),
            )

    for _, ap in fs_data.get("driver_monthly_approvals", {}).items():
        if "driver_id" in ap and "report_month" in ap:
            cur.execute(
                """
                INSERT INTO driver_monthly_approvals (driver_id, report_month, is_approved, inspector_name, inspector_position, approval_date, officer_comment, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(driver_id, report_month) DO UPDATE SET
                    is_approved=excluded.is_approved, inspector_name=excluded.inspector_name,
                    inspector_position=excluded.inspector_position, approval_date=excluded.approval_date,
                    officer_comment=excluded.officer_comment, updated_at=excluded.updated_at
                """,
                (int(ap["driver_id"]), ap["report_month"], int(ap.get("is_approved") or 0), ap.get("inspector_name", ""), ap.get("inspector_position", ""), ap.get("approval_date", ""), ap.get("officer_comment", ""), ap.get("updated_at", "")),
            )

    for doc_id, m in fs_data.get("maintenance_logs", {}).items():
        mid = int(m.get("id") or doc_id)
        cur.execute(
            """
            INSERT INTO maintenance_logs (id, vehicle_id, service_type, service_date, mileage, next_due_mileage, cost, service_center, description, reporter_name, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                vehicle_id=excluded.vehicle_id, service_type=excluded.service_type,
                service_date=excluded.service_date, mileage=excluded.mileage,
                next_due_mileage=excluded.next_due_mileage, cost=excluded.cost,
                service_center=excluded.service_center, description=excluded.description,
                reporter_name=excluded.reporter_name, status=excluded.status
            """,
            (mid, int(m.get("vehicle_id") or 1), m.get("service_type", "repair"), m.get("service_date", ""), int(m.get("mileage") or 0), m.get("next_due_mileage"), float(m.get("cost") or 0), m.get("service_center", ""), m.get("description", ""), m.get("reporter_name", ""), m.get("status", "completed")),
        )

    conn.commit()
    conn.close()
    return True


def sync_firestore_trips_to_render(fs_data):
    """Push any new/changed trips from Firestore to Render so Render stays in parallel sync."""
    try:
        res = requests.get(f"{RENDER_BASE_URL}/api/backup/export-full", timeout=25)
        if res.status_code != 200:
            logger.warning(f"Render export-full returned HTTP {res.status_code}")
            return
        render_trips = {int(t["id"]): t for t in res.json().get("tables", {}).get("trips", [])}
        fs_trips = {int(t.get("id") or k): t for k, t in fs_data.get("trips", {}).items()}

        synced = 0
        for tid, t in sorted(fs_trips.items()):
            rt = render_trips.get(tid)
            fields_to_check = ("vehicle_id", "driver_id", "depart_date", "depart_time", "depart_mileage", "destination", "approver", "arrive_date", "arrive_time", "arrive_mileage", "fuel_liters", "fuel_authorizer")
            needs_sync = (rt is None) or any(str(rt.get(k) or "") != str(t.get(k) or "") for k in fields_to_check)
            if not needs_sync:
                continue

            form_payload = {
                "vehicle_id": str(t.get("vehicle_id") or 1),
                "driver_id": str(t.get("driver_id") or 1),
                "depart_date": t.get("depart_date") or "",
                "depart_time": t.get("depart_time") or "",
                "depart_mileage": str(t.get("depart_mileage") or 0),
                "destination": t.get("destination") or "",
                "approver": t.get("approver") or "",
                "arrive_date": t.get("arrive_date") or (t.get("depart_date") or ""),
                "arrive_time": t.get("arrive_time") or "",
                "arrive_mileage": str(t.get("arrive_mileage") or 0),
                "fuel_liters": str(t.get("fuel_liters") or 0),
                "fuel_authorizer": t.get("fuel_authorizer") or "",
                "notes": t.get("notes") or "",
            }
            if rt is not None:
                r = requests.put(f"{RENDER_BASE_URL}/api/trips/{tid}", data=form_payload, timeout=15)
            else:
                r = requests.post(f"{RENDER_BASE_URL}/api/trips/manual", data=form_payload, timeout=15)
            if r.status_code == 200:
                synced += 1
        if synced > 0:
            logger.info(f"Synced {synced} trip(s) from Firestore -> Render.")
    except Exception as e:
        logger.warning(f"Render parallel sync skipped: {e}")


def mirror_to_aitii():
    """Mirror to aitii (PC) D:\\moc_phetchaburi_agent if online."""
    try:
        res = subprocess.run(
            ["ssh", "-o", "ConnectTimeout=2", "-p", "22", "pohlor27@192.168.1.37", "echo online"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if res.returncode == 0 and "online" in res.stdout:
            logger.info("aitii PC is online. Mirroring car_log.db to D:\\moc_phetchaburi_agent...")
            scp_res = subprocess.run(
                ["scp", "-o", "ConnectTimeout=3", "-P", "22", DB_PATH, "pohlor27@192.168.1.37:D:/moc_phetchaburi_agent/car_log.db"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if scp_res.returncode == 0:
                logger.info("Successfully mirrored car_log.db to aitii PC!")
    except Exception as e:
        logger.debug(f"Aitii mirror check skipped: {e}")


def sync_and_backup():
    logger.info("Starting Firestore-first sync cycle...")
    try:
        fs_data = pull_all_from_firestore()
        trip_count = len(fs_data.get("trips", {}))
        canonical = json.dumps(fs_data, sort_keys=True, ensure_ascii=False)
        fs_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        old_hash = ""
        if os.path.exists(LAST_FS_HASH_PATH):
            with open(LAST_FS_HASH_PATH, "r", encoding="utf-8") as f:
                old_hash = f.read().strip()

        if fs_hash == old_hash:
            logger.info(f"Firestore is unchanged (Total Trips: {trip_count}). No backup needed.")
            return True

        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        snap_json = os.path.join(BACKUPS_DIR, f"firestore_backup_{ts}.json")
        with open(snap_json, "w", encoding="utf-8") as f:
            json.dump(fs_data, f, ensure_ascii=False, indent=2)

        if update_local_sqlite(fs_data):
            snap_db = os.path.join(BACKUPS_DIR, f"car_log_backup_{ts}.db")
            subprocess.run(["cp", DB_PATH, snap_db], check=False)
            logger.info(f"Local SQLite updated from Firestore (Trips: {trip_count}) & snapshot saved: {snap_db}")

        with open(LAST_FS_HASH_PATH, "w", encoding="utf-8") as f:
            f.write(fs_hash)

        # Sync updates to Render in parallel
        sync_firestore_trips_to_render(fs_data)

        # Git commit & push
        try:
            subprocess.run(["git", "add", "car_log.db"], cwd=BASE_DIR, check=True)
            commit_msg = f"Auto-Backup Firestore Sync: {ts} (Total Trips: {trip_count})"
            commit_res = subprocess.run(
                ["git", "commit", "-m", commit_msg],
                cwd=BASE_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            if "nothing to commit" not in commit_res.stdout:
                push_res = subprocess.run(
                    ["git", "push", "origin", "main"],
                    cwd=BASE_DIR,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                if push_res.returncode == 0:
                    logger.info("Successfully pushed Firestore backup to GitHub!")
                else:
                    logger.error(f"Git push failed: {push_res.stderr}")
        except Exception as e:
            logger.error(f"Git auto-push error: {e}")

        mirror_to_aitii()
        return True
    except Exception as e:
        logger.error(f"Sync cycle failed: {e}")
        return False


def main():
    logger.info("=== MOC Car Log Firestore-First Auto Backup Daemon Started ===")
    sync_and_backup()
    while True:
        try:
            time.sleep(600)
            sync_and_backup()
        except KeyboardInterrupt:
            logger.info("Daemon stopped by user.")
            break
        except Exception as e:
            logger.error(f"Unexpected loop error: {e}")
            time.sleep(60)


if __name__ == "__main__":
    main()
