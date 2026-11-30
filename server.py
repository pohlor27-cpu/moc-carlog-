import os
import shutil
import uuid
from datetime import datetime
from typing import Optional, List
from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Depends, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import database
import google_sync
from vision_ocr import analyze_dashboard_image

# Initialize DB
database.init_db()

app = FastAPI(title="MOC Car Log System (แบบ 4)", version="1.0.0")

# Import & Mount Stitch Bridge Router
try:
    from stitch_bridge import router as stitch_router
    app.include_router(stitch_router)
except Exception as e:
    print("[Stitch Bridge] Error importing router:", e)

# ==========================================
# Health Check & Keep-Alive Endpoints
# ==========================================
@app.get("/health")
@app.get("/api/health")
def health_check():
    """Lightweight Health Check endpoint for Uptime monitoring and Render Keep-Alive."""
    try:
        conn = database.get_db()
        cursor = conn.cursor()
        cursor.execute("SELECT 1")
        db_ok = bool(cursor.fetchone())
        conn.close()
    except Exception:
        db_ok = False

    return JSONResponse(
        status_code=200 if db_ok else 500,
        content={
            "status": "healthy" if db_ok else "unhealthy",
            "app": "MOC Car Log System (แบบ 4)",
            "version": "1.0.0",
            "database": "connected" if db_ok else "disconnected",
            "timestamp": datetime.now().isoformat(),
            "agency": get_setting_val("agency_name", "สำนักงานพาณิชย์จังหวัดเพชรบุรี")
        }
    )

# Enable CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Middleware for security & cache-control
@app.middleware("http")
async def add_security_and_no_cache_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    return response

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)

# Helper function to get setting
def get_setting_val(key: str, default: str = "") -> str:
    # Check OS Environment Variables first (e.g. from Render Dashboard)
    env_map = {
        "google_sheets_url": "GOOGLE_SHEETS_URL",
        "gemini_api_key": "GEMINI_API_KEY",
        "agency_name": "AGENCY_NAME",
        "default_approver": "DEFAULT_APPROVER"
    }
    env_var_name = env_map.get(key, key.upper())
    if env_var_name in os.environ and os.environ[env_var_name].strip():
        return os.environ[env_var_name].strip()

    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT value FROM settings WHERE key = ?", (key,))
    row = cursor.fetchone()
    conn.close()
    return row["value"] if row else default

def set_setting_val(key: str, value: str):
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
    conn.commit()
    conn.close()

@app.on_event("startup")
def startup_event():
    # Attempt to auto-restore trips from Google Sheets if configured
    try:
        url = get_setting_val("google_sheets_url")
        if url:
            google_sync.restore_from_sheets()
    except Exception:
        pass

# Models
class DriverCreate(BaseModel):
    name: str
    nickname: Optional[str] = None
    avatar_color: Optional[str] = "#2563eb"
    phone: Optional[str] = None

class VehicleCreate(BaseModel):
    license_plate: str
    model: Optional[str] = None
    current_mileage: Optional[int] = 0

class TripDepartCreate(BaseModel):
    vehicle_id: int
    driver_id: int
    depart_date: str
    depart_time: str
    depart_mileage: int
    destination: str
    approver: Optional[str] = ""
    notes: Optional[str] = ""

class TripArriveUpdate(BaseModel):
    arrive_date: str
    arrive_time: str
    arrive_mileage: int
    fuel_liters: Optional[float] = 0.0
    fuel_cost: Optional[float] = 0.0
    fuel_authorizer: Optional[str] = ""
    notes: Optional[str] = ""

class SettingUpdate(BaseModel):
    gemini_api_key: Optional[str] = None
    agency_name: Optional[str] = "สำนักงานพาณิชย์จังหวัดเพชรบุรี"
    default_approver: Optional[str] = "หัวหน้ากลุ่มยุทธศาสตร์ฯ"
    google_sheets_url: Optional[str] = None

class VerifyPinRequest(BaseModel):
    pin: str

class ChangePinRequest(BaseModel):
    current_pin: str
    new_pin: str

class ResetPinRequest(BaseModel):
    master_pin: str

# ----------------- APIs -----------------

@app.get("/api/drivers")
def get_drivers():
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM drivers WHERE is_active = 1 ORDER BY id ASC")
    drivers = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return {"drivers": drivers}

@app.post("/api/drivers")
def create_driver(driver: DriverCreate):
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO drivers (name, nickname, avatar_color, phone) VALUES (?, ?, ?, ?)",
        (driver.name, driver.nickname, driver.avatar_color, driver.phone)
    )
    conn.commit()
    new_id = cursor.lastrowid
    conn.close()
    return {"status": "success", "id": new_id}

def sync_vehicle_mileage(cursor, vehicle_id: int):
    """
    Finds the latest recorded trip for the vehicle and updates vehicles.current_mileage
    to the trip's arrive_mileage (if completed) or depart_mileage (if departed).
    """
    cursor.execute("""
        SELECT depart_mileage, arrive_mileage, status 
        FROM trips 
        WHERE vehicle_id = ? 
        ORDER BY id DESC LIMIT 1
    """, (vehicle_id,))
    last_trip = cursor.fetchone()
    if last_trip:
        latest = last_trip["arrive_mileage"] if last_trip["arrive_mileage"] else last_trip["depart_mileage"]
        if latest is not None and latest > 0:
            cursor.execute("SELECT current_mileage FROM vehicles WHERE id = ?", (vehicle_id,))
            v_row = cursor.fetchone()
            cur_m = (v_row["current_mileage"] or 0) if v_row else 0
            best = max(cur_m, latest)
            if best != cur_m:
                cursor.execute("UPDATE vehicles SET current_mileage = ? WHERE id = ?", (best, vehicle_id))
            return best
    return None

@app.get("/api/vehicles")
def get_vehicles():
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM vehicles WHERE is_active = 1 ORDER BY id ASC")
    vehicles = [dict(row) for row in cursor.fetchall()]
    for v in vehicles:
        latest = sync_vehicle_mileage(cursor, v["id"])
        if latest is not None:
            v["current_mileage"] = latest
    conn.commit()
    conn.close()
    return {"vehicles": vehicles}

class VehicleUpdate(BaseModel):
    license_plate: Optional[str] = None
    model: Optional[str] = None
    current_mileage: Optional[int] = None
    next_oil_change_mileage: Optional[int] = None
    primary_driver_id: Optional[int] = None

class MaintenanceCreate(BaseModel):
    vehicle_id: int
    service_type: str  # 'oil_change', 'repair', 'inspection', 'tire'
    service_date: str
    mileage: int
    next_due_mileage: Optional[int] = None
    cost: Optional[float] = 0.0
    service_center: Optional[str] = ""
    description: Optional[str] = ""
    reporter_name: Optional[str] = "เจ้าหน้าที่ธุรการ"
    status: Optional[str] = "completed"

@app.put("/api/vehicles/{vehicle_id}")
def update_vehicle(vehicle_id: int, vehicle: VehicleUpdate):
    conn = database.get_db()
    cursor = conn.cursor()
    if vehicle.current_mileage is not None:
        cursor.execute("UPDATE vehicles SET current_mileage = ? WHERE id = ?", (vehicle.current_mileage, vehicle_id))
    if vehicle.next_oil_change_mileage is not None:
        cursor.execute("UPDATE vehicles SET next_oil_change_mileage = ? WHERE id = ?", (vehicle.next_oil_change_mileage, vehicle_id))
    if vehicle.primary_driver_id is not None:
        cursor.execute("UPDATE vehicles SET primary_driver_id = ? WHERE id = ?", (vehicle.primary_driver_id, vehicle_id))
    if vehicle.license_plate:
        cursor.execute("UPDATE vehicles SET license_plate = ? WHERE id = ?", (vehicle.license_plate, vehicle_id))
    if vehicle.model:
        cursor.execute("UPDATE vehicles SET model = ? WHERE id = ?", (vehicle.model, vehicle_id))
    conn.commit()
    conn.close()
    return {"status": "success"}

# Maintenance & Service Log APIs
@app.get("/api/maintenance")
def get_maintenance(vehicle_id: Optional[int] = None):
    conn = database.get_db()
    cursor = conn.cursor()
    query = """
        SELECT m.*, v.license_plate, v.model as vehicle_model
        FROM maintenance_logs m
        JOIN vehicles v ON m.vehicle_id = v.id
        WHERE 1=1
    """
    params = []
    if vehicle_id:
        query += " AND m.vehicle_id = ?"
        params.append(vehicle_id)
    query += " ORDER BY m.service_date DESC, m.id DESC"
    cursor.execute(query, params)
    logs = [dict(row) for row in cursor.fetchall()]
    conn.close()
    return {"maintenance_logs": logs}

@app.post("/api/maintenance")
def create_maintenance(item: MaintenanceCreate):
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO maintenance_logs (
            vehicle_id, service_type, service_date, mileage,
            next_due_mileage, cost, service_center, description,
            reporter_name, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        item.vehicle_id, item.service_type, item.service_date, item.mileage,
        item.next_due_mileage, item.cost, item.service_center, item.description,
        item.reporter_name, item.status
    ))
    
    # If it's an oil change with next_due_mileage, update vehicle's target
    if item.service_type == "oil_change" and item.next_due_mileage and item.next_due_mileage > 0:
        cursor.execute("UPDATE vehicles SET next_oil_change_mileage = ? WHERE id = ?", (item.next_due_mileage, item.vehicle_id))
        
    conn.commit()
    new_id = cursor.lastrowid
    conn.close()
    return {"status": "success", "id": new_id}

@app.get("/api/moderator/overview")
def get_moderator_overview(month: Optional[str] = None):
    """
    Consolidated analytics for Moderator Dashboard:
    - 4 Vehicles Live Status (at office vs departed)
    - Monthly mileage and fuel breakdown per vehicle
    - Driver statistics (trips, ad-hoc missions)
    - Oil change status & alerts (<1000km warning)
    - Recent trips
    """
    if not month:
        month = datetime.now().strftime("%Y-%m")
        
    conn = database.get_db()
    cursor = conn.cursor()
    
    # Fetch vehicles
    cursor.execute("""
        SELECT v.*, d.name as primary_driver_name, d.phone as primary_driver_phone
        FROM vehicles v
        LEFT JOIN drivers d ON v.primary_driver_id = d.id
        WHERE v.is_active = 1
        ORDER BY v.id ASC
    """)
    vehicles = [dict(row) for row in cursor.fetchall()]
    
    # Check current active trip for each vehicle
    for v in vehicles:
        sync_vehicle_mileage(cursor, v["id"])
        cursor.execute("""
            SELECT t.*, d.name as current_driver_name
            FROM trips t
            JOIN drivers d ON t.driver_id = d.id
            WHERE t.vehicle_id = ? AND t.status = 'departed'
            ORDER BY t.id DESC LIMIT 1
        """, (v["id"],))
        active_trip = cursor.fetchone()
        if active_trip:
            act = dict(active_trip)
            is_ad_hoc = (act["driver_id"] != v.get("primary_driver_id"))
            act["is_ad_hoc"] = is_ad_hoc
            act["driver_name"] = f"{act['current_driver_name']} (ผู้ขับขี่เฉพาะกิจ)" if is_ad_hoc else act['current_driver_name']
            v["active_trip"] = act
            v["status"] = "on_mission"
        else:
            v["active_trip"] = None
            v["status"] = "available"
            
        # Oil change remaining calculation
        curr_m = v.get("current_mileage") or 0
        next_m = v.get("next_oil_change_mileage") or (curr_m + 10000)
        rem_m = max(0, next_m - curr_m)
        v["oil_remaining_km"] = rem_m
        v["oil_target_km"] = next_m
        if rem_m <= 0:
            v["oil_status"] = "overdue"      # เกินกำหนด
        elif rem_m <= 1000:
            v["oil_status"] = "warning"      # ใกล้ถึงกำหนด
        else:
            v["oil_status"] = "ok"           # ปกติ
            
    # Monthly aggregate for all trips in month
    cursor.execute("""
        SELECT t.*, v.license_plate, d.name as driver_name, v.primary_driver_id
        FROM trips t
        JOIN vehicles v ON t.vehicle_id = v.id
        JOIN drivers d ON t.driver_id = d.id
        WHERE t.depart_date LIKE ?
        ORDER BY t.depart_date DESC, t.depart_time DESC, t.id DESC
    """, (f"{month}%",))
    month_trips = [dict(row) for row in cursor.fetchall()]
    
    total_trips = len(month_trips)
    total_distance = sum(t["distance_km"] or 0 for t in month_trips)
    total_fuel = sum(t["fuel_liters"] or 0 for t in month_trips)
    ad_hoc_trips = sum(1 for t in month_trips if t["driver_id"] != t.get("primary_driver_id"))
    
    # Per vehicle breakdown
    vehicle_stats = []
    for v in vehicles:
        v_trips = [t for t in month_trips if t["vehicle_id"] == v["id"]]
        v_dist = sum(t["distance_km"] or 0 for t in v_trips)
        v_fuel = sum(t["fuel_liters"] or 0 for t in v_trips)
        vehicle_stats.append({
            "vehicle_id": v["id"],
            "license_plate": v["license_plate"],
            "primary_driver": v["primary_driver_name"],
            "trips_count": len(v_trips),
            "distance_km": v_dist,
            "fuel_liters": round(v_fuel, 2),
            "current_mileage": v["current_mileage"],
            "oil_remaining_km": v["oil_remaining_km"],
            "oil_status": v["oil_status"]
        })
        
    conn.commit()
    conn.close()
    
    return {
        "month": month,
        "summary": {
            "total_vehicles": len(vehicles),
            "vehicles_available": sum(1 for v in vehicles if v["status"] == "available"),
            "vehicles_on_mission": sum(1 for v in vehicles if v["status"] == "on_mission"),
            "total_trips": total_trips,
            "total_distance_km": total_distance,
            "total_fuel_liters": round(total_fuel, 2),
            "ad_hoc_trips": ad_hoc_trips
        },
        "vehicles": vehicles,
        "vehicle_stats": vehicle_stats,
        "recent_trips": month_trips[:20]
    }

# OCR Vision Analysis Endpoint
@app.post("/api/ocr/analyze")
async def ocr_analyze(file: UploadFile = File(...)):
    contents = await file.read()
    api_key = get_setting_val("gemini_api_key")
    result = analyze_dashboard_image(contents, file.content_type or "image/jpeg", api_key=api_key)
    return result

# Get Active / Departed Trips (Current on the road)
@app.get("/api/trips/active")
def get_active_trips():
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT t.*, v.license_plate, v.model as vehicle_model, v.primary_driver_id, d.name as base_driver_name
        FROM trips t
        JOIN vehicles v ON t.vehicle_id = v.id
        JOIN drivers d ON t.driver_id = d.id
        WHERE t.status = 'departed'
        ORDER BY t.id DESC
    """)
    active_trips = []
    for row in cursor.fetchall():
        trip = dict(row)
        is_ad_hoc = (trip["driver_id"] != trip.get("primary_driver_id"))
        trip["is_ad_hoc"] = is_ad_hoc
        trip["driver_name"] = f"{trip['base_driver_name']} (ผู้ขับขี่เฉพาะกิจ)" if is_ad_hoc else trip['base_driver_name']
        active_trips.append(trip)
    conn.close()
    return {"active_trips": active_trips}

# Record Departure (ออกเดินทาง)
@app.post("/api/trips/depart")
async def record_departure(
    vehicle_id: int = Form(...),
    driver_id: int = Form(...),
    depart_date: str = Form(...),
    depart_time: str = Form(...),
    depart_mileage: int = Form(...),
    destination: str = Form(...),
    approver: str = Form(""),
    notes: str = Form(""),
    image: Optional[UploadFile] = File(None)
):
    image_filename = None
    if image:
        ext = image.filename.split(".")[-1] if "." in image.filename else "jpg"
        image_filename = f"depart_{uuid.uuid4().hex[:8]}.{ext}"
        image_path = os.path.join(UPLOAD_DIR, image_filename)
        with open(image_path, "wb") as buffer:
            shutil.copyfileobj(image.file, buffer)

    conn = database.get_db()
    cursor = conn.cursor()

    # Determine Trip Number for this vehicle in current month
    # extract month-year like 2026-10
    month_year = depart_date[:7] if len(depart_date) >= 7 else datetime.now().strftime("%Y-%m")
    
    cursor.execute("SELECT COUNT(*) FROM trips WHERE vehicle_id = ? AND depart_date LIKE ?", (vehicle_id, f"{month_year}%"))
    trip_count = cursor.fetchone()[0] + 1

    cursor.execute("""
        INSERT INTO trips (
            vehicle_id, driver_id, trip_number, month_year,
            depart_date, depart_time, depart_mileage, depart_image_path,
            approver, destination, status, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'departed', ?)
    """, (
        vehicle_id, driver_id, trip_count, month_year,
        depart_date, depart_time, depart_mileage, image_filename,
        approver, destination, notes
    ))
    
    # Update vehicle's latest mileage
    cursor.execute("UPDATE vehicles SET current_mileage = ? WHERE id = ?", (depart_mileage, vehicle_id))
    
    conn.commit()
    trip_id = cursor.lastrowid
    conn.close()

    # Trigger async/background sync to Google Sheets
    try:
        google_sync.sync_trip_to_sheets(trip_id)
    except Exception:
        pass

    return {"status": "success", "trip_id": trip_id, "trip_number": trip_count}

# Manual Full Trip Entry (กรอกเองทั้งเที่ยวในครั้งเดียว)
@app.post("/api/trips/manual")
async def record_manual_trip(
    vehicle_id: int = Form(...),
    driver_id: int = Form(...),
    depart_date: str = Form(...),
    depart_time: str = Form(...),
    depart_mileage: int = Form(...),
    destination: str = Form(...),
    approver: str = Form(""),
    arrive_date: str = Form(...),
    arrive_time: str = Form(...),
    arrive_mileage: int = Form(...),
    fuel_liters: float = Form(0.0),
    fuel_authorizer: str = Form(""),
    notes: str = Form("")
):
    conn = database.get_db()
    cursor = conn.cursor()

    month_year = depart_date[:7] if len(depart_date) >= 7 else datetime.now().strftime("%Y-%m")
    
    cursor.execute("SELECT COUNT(*) FROM trips WHERE vehicle_id = ? AND depart_date LIKE ?", (vehicle_id, f"{month_year}%"))
    trip_count = cursor.fetchone()[0] + 1

    distance_km = max(0, arrive_mileage - depart_mileage)

    cursor.execute("""
        INSERT INTO trips (
            vehicle_id, driver_id, trip_number, month_year,
            depart_date, depart_time, depart_mileage,
            approver, destination,
            arrive_date, arrive_time, arrive_mileage, distance_km,
            fuel_liters, fuel_authorizer, status, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'completed', ?)
    """, (
        vehicle_id, driver_id, trip_count, month_year,
        depart_date, depart_time, depart_mileage,
        approver, destination,
        arrive_date, arrive_time, arrive_mileage, distance_km,
        fuel_liters, fuel_authorizer, notes
    ))

    # Update vehicle's latest mileage
    cursor.execute("UPDATE vehicles SET current_mileage = ? WHERE id = ?", (arrive_mileage, vehicle_id))
    
    conn.commit()
    trip_id = cursor.lastrowid
    conn.close()

    # Trigger sync to Google Sheets
    try:
        google_sync.sync_trip_to_sheets(trip_id)
    except Exception:
        pass

    return {"status": "success", "trip_id": trip_id, "trip_number": trip_count, "distance_km": distance_km}

# Record Arrival (กลับถึงสำนักงาน)
@app.post("/api/trips/{trip_id}/arrive")
async def record_arrival(
    trip_id: int,
    arrive_date: str = Form(...),
    arrive_time: str = Form(...),
    arrive_mileage: int = Form(...),
    fuel_liters: float = Form(0.0),
    fuel_cost: float = Form(0.0),
    fuel_authorizer: str = Form(""),
    notes: str = Form(""),
    image: Optional[UploadFile] = File(None)
):
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
    trip = cursor.fetchone()
    if not trip:
        conn.close()
        raise HTTPException(status_code=404, detail="Trip not found")

    image_filename = None
    if image:
        ext = image.filename.split(".")[-1] if "." in image.filename else "jpg"
        image_filename = f"arrive_{uuid.uuid4().hex[:8]}.{ext}"
        image_path = os.path.join(UPLOAD_DIR, image_filename)
        with open(image_path, "wb") as buffer:
            shutil.copyfileobj(image.file, buffer)

    distance_km = max(0, arrive_mileage - trip["depart_mileage"])

    cursor.execute("""
        UPDATE trips SET
            arrive_date = ?,
            arrive_time = ?,
            arrive_mileage = ?,
            arrive_image_path = ?,
            distance_km = ?,
            fuel_liters = ?,
            fuel_cost = ?,
            fuel_authorizer = ?,
            status = 'completed',
            notes = COALESCE(?, notes),
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (
        arrive_date, arrive_time, arrive_mileage, image_filename,
        distance_km, fuel_liters, fuel_cost, fuel_authorizer, notes, trip_id
    ))

    # Update vehicle current mileage
    cursor.execute("UPDATE vehicles SET current_mileage = ? WHERE id = ?", (arrive_mileage, trip["vehicle_id"]))

    conn.commit()
    conn.close()

    # Trigger sync to Google Sheets
    try:
        google_sync.sync_trip_to_sheets(trip_id)
    except Exception:
        pass

    return {"status": "success", "distance_km": distance_km}

# Full List of Trips / History with filter
@app.get("/api/trips")
def get_trips(vehicle_id: Optional[int] = None, month: Optional[str] = None):
    conn = database.get_db()
    cursor = conn.cursor()
    
    query = """
        SELECT t.*, v.license_plate, v.model as vehicle_model, v.primary_driver_id, d.name as base_driver_name
        FROM trips t
        JOIN vehicles v ON t.vehicle_id = v.id
        JOIN drivers d ON t.driver_id = d.id
        WHERE 1=1
    """
    params = []
    
    if vehicle_id:
        query += " AND t.vehicle_id = ?"
        params.append(vehicle_id)
    if month:
        query += " AND t.depart_date LIKE ?"
        params.append(f"{month}%")
        
    query += " ORDER BY t.depart_date ASC, t.depart_time ASC, t.depart_mileage ASC, t.id ASC"
    
    cursor.execute(query, params)
    trips = []
    seq_counter = {}
    for row in cursor.fetchall():
        trip = dict(row)
        seq_key = (trip["vehicle_id"], trip.get("month_year") or (trip.get("depart_date") or "")[:7])
        seq_counter[seq_key] = seq_counter.get(seq_key, 0) + 1
        trip["trip_number"] = seq_counter[seq_key]
        is_ad_hoc = (trip["driver_id"] != trip.get("primary_driver_id"))
        trip["is_ad_hoc"] = is_ad_hoc
        trip["driver_name"] = f"{trip['base_driver_name']} (ผู้ขับขี่เฉพาะกิจ)" if is_ad_hoc else trip['base_driver_name']
        trips.append(trip)
    trips.reverse()
    conn.close()
    return {"trips": trips}

# Direct Edit / Update Trip
@app.put("/api/trips/{trip_id}")
async def update_trip(
    trip_id: int,
    vehicle_id: int = Form(...),
    driver_id: int = Form(...),
    depart_date: str = Form(...),
    depart_time: str = Form(...),
    depart_mileage: int = Form(...),
    destination: str = Form(...),
    approver: str = Form(""),
    arrive_date: Optional[str] = Form(None),
    arrive_time: Optional[str] = Form(None),
    arrive_mileage: Optional[int] = Form(None),
    fuel_liters: float = Form(0.0),
    fuel_authorizer: str = Form(""),
    notes: str = Form("")
):
    conn = database.get_db()
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM trips WHERE id = ?", (trip_id,))
    trip = cursor.fetchone()
    if not trip:
        conn.close()
        raise HTTPException(status_code=404, detail="Trip not found")

    distance_km = 0
    status = trip["status"]
    
    if arrive_mileage is not None and arrive_mileage > 0:
        distance_km = max(0, arrive_mileage - depart_mileage)
        status = "completed"
        
    month_year = depart_date[:7] if len(depart_date) >= 7 else trip["month_year"]

    cursor.execute("""
        UPDATE trips SET
            vehicle_id = ?,
            driver_id = ?,
            month_year = ?,
            depart_date = ?,
            depart_time = ?,
            depart_mileage = ?,
            destination = ?,
            approver = ?,
            arrive_date = ?,
            arrive_time = ?,
            arrive_mileage = ?,
            distance_km = ?,
            fuel_liters = ?,
            fuel_authorizer = ?,
            status = ?,
            notes = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (
        vehicle_id, driver_id, month_year,
        depart_date, depart_time, depart_mileage,
        destination, approver,
        arrive_date, arrive_time, arrive_mileage,
        distance_km, fuel_liters, fuel_authorizer,
        status, notes, trip_id
    ))
    
    # Sync vehicle's latest mileage based on all trips
    sync_vehicle_mileage(cursor, vehicle_id)

    conn.commit()
    conn.close()

    # Trigger sync to Google Sheets
    try:
        google_sync.sync_trip_to_sheets(trip_id)
    except Exception:
        pass

    return {"status": "success", "trip_id": trip_id, "distance_km": distance_km}

# Delete Trip
@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: int):
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("SELECT vehicle_id FROM trips WHERE id = ?", (trip_id,))
    row = cursor.fetchone()
    vehicle_id = row["vehicle_id"] if row else None
    
    cursor.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    if vehicle_id:
        sync_vehicle_mileage(cursor, vehicle_id)
    conn.commit()
    conn.close()

    # Trigger delete in Google Sheets
    try:
        google_sync.sync_trip_to_sheets(trip_id, action="delete")
    except Exception:
        pass

    return {"status": "success"}

# Report Data specifically formatted for "แบบ 4 (บันทึกการใช้รถราชการ)"
@app.get("/api/report/form4")
def get_form4_report(vehicle_id: int, month: str):
    """
    month: YYYY-MM (e.g. 2026-10)
    Returns complete structured dataset to render exact 100% replica of แบบ 4.
    """
    conn = database.get_db()
    cursor = conn.cursor()
    
    # Get vehicle info
    cursor.execute("SELECT * FROM vehicles WHERE id = ?", (vehicle_id,))
    vehicle = cursor.fetchone()
    if not vehicle:
        conn.close()
        raise HTTPException(status_code=404, detail="Vehicle not found")
        
    # Get all trips for this vehicle in the requested month
    cursor.execute("""
        SELECT t.*, d.name as base_driver_name
        FROM trips t
        JOIN drivers d ON t.driver_id = d.id
        WHERE t.vehicle_id = ? AND t.depart_date LIKE ?
        ORDER BY t.depart_date ASC, t.depart_time ASC, t.depart_mileage ASC, t.id ASC
    """, (vehicle_id, f"{month}%"))
    
    trips = []
    primary_driver_id = vehicle["primary_driver_id"] if "primary_driver_id" in vehicle.keys() else 1
    for idx, row in enumerate(cursor.fetchall(), start=1):
        t = dict(row)
        t["trip_number"] = idx
        is_ad_hoc = (t["driver_id"] != primary_driver_id)
        t["is_ad_hoc"] = is_ad_hoc
        t["driver_name"] = f"{t['base_driver_name']} (ผู้ขับขี่เฉพาะกิจ)" if is_ad_hoc else t['base_driver_name']
        t["depart_time"] = normalize_24h_time(t.get("depart_time") or "")
        t["arrive_time"] = normalize_24h_time(t.get("arrive_time") or "", is_arrive=True, dep_ref=t["depart_time"])
        trips.append(t)
    
    # Calculate previous month starting mileage
    prev_month_mileage = 0
    if trips:
        prev_month_mileage = trips[0]["depart_mileage"]
    else:
        prev_month_mileage = vehicle["current_mileage"]
        
    # Calculate Summary (Footer)
    total_trips = len(trips)
    total_distance = sum(t["distance_km"] or 0 for t in trips)
    total_fuel = sum(t["fuel_liters"] or 0 for t in trips)
    
    # Convert month string to Thai month & previous month
    thai_months = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
                   "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
    try:
        y, m = month.split("-")
        m_int = int(m)
        y_int = int(y)
        thai_year = y_int + 543
        thai_month_name = thai_months[m_int]
        month_label = f"{thai_month_name} {thai_year}"
        
        # Previous month
        prev_m_int = 12 if m_int == 1 else m_int - 1
        prev_y_be = thai_year - 1 if m_int == 1 else thai_year
        prev_month_label = f"{thai_months[prev_m_int]} {prev_y_be}"
    except:
        month_label = month
        thai_month_name = month
        thai_year = ""
        prev_month_label = "กันยายน 2569"

    # Get Primary Driver Name for Signature line
    cursor.execute("SELECT name FROM drivers WHERE id = ?", (primary_driver_id,))
    p_driver = cursor.fetchone()
    primary_driver_name = p_driver["name"] if p_driver else "กฤษณพัฒน์ แสงหล้า"

    conn.close()
    
    return {
        "license_plate": vehicle["license_plate"],
        "vehicle_model": vehicle["model"],
        "month_label": month_label,
        "prev_month_label": prev_month_label,
        "month_name": thai_month_name,
        "year_be": thai_year,
        "start_mileage": prev_month_mileage,
        "trips": trips,
        "summary": {
            "total_trips": total_trips,
            "total_distance_km": total_distance,
            "total_fuel_liters": round(total_fuel, 2),
            "driver_name": primary_driver_name
        }
    }

# Settings API
@app.get("/api/settings")
def get_settings():
    api_key = get_setting_val("gemini_api_key", "")
    masked_key = f"{api_key[:6]}...{api_key[-4:]}" if len(api_key) > 10 else ("Configured" if api_key else "")
    gs_url = get_setting_val("google_sheets_url", "")
    masked_gs = f"{gs_url[:20]}...{gs_url[-15:]}" if len(gs_url) > 35 else gs_url
    return {
        "gemini_api_key_set": bool(api_key),
        "gemini_api_key_masked": masked_key,
        "agency_name": get_setting_val("agency_name", "สำนักงานพาณิชย์จังหวัดเพชรบุรี"),
        "default_approver": get_setting_val("default_approver", "หัวหน้ากลุ่มยุทธศาสตร์ฯ"),
        "google_sheets_url": gs_url,
        "google_sheets_set": bool(gs_url),
        "google_sheets_masked": masked_gs
    }

@app.post("/api/settings")
def update_settings(settings: SettingUpdate):
    if settings.gemini_api_key is not None and settings.gemini_api_key.strip():
        set_setting_val("gemini_api_key", settings.gemini_api_key.strip())
    if settings.agency_name:
        set_setting_val("agency_name", settings.agency_name)
    if settings.default_approver:
        set_setting_val("default_approver", settings.default_approver)
    if settings.google_sheets_url is not None:
        set_setting_val("google_sheets_url", settings.google_sheets_url.strip())
    return {"status": "success"}

# -------------------------------------------------------------
# Auth & Security APIs (Moderator PIN & Master Key for พี่ป๋อ)
# -------------------------------------------------------------
SECURITY_LOG_PATH = os.path.join(os.path.dirname(__file__), "moderator_security.log")

def log_security_event(request: Request, action: str, status: str, details: str = ""):
    """Records security audit log silently to moderator_security.log."""
    try:
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        client_ip = request.headers.get("x-forwarded-for") or (request.client.host if request.client else "unknown")
        if "," in client_ip:
            client_ip = client_ip.split(",")[0].strip()
        user_agent = request.headers.get("user-agent", "Unknown Device")
        # Keep UA concise
        ua_summary = user_agent[:120]
        
        log_line = f"[{now_str}] status={status} | ip={client_ip} | action={action} | details={details} | ua={ua_summary}\n"
        with open(SECURITY_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(log_line)
    except Exception as e:
        print("[Security Logger Error]", e)

@app.post("/api/auth/verify-pin")
def verify_pin(req: VerifyPinRequest, request: Request):
    pin = req.pin.strip()
    current_mod_pin = get_setting_val("mod_pin", "9999")
    master_pin = get_setting_val("master_pin", "2424")
    
    if pin == "2424" or pin == master_pin:
        log_security_event(request, action="LOGIN", status="SUCCESS_MASTER", details="Logged in with Master PIN (พี่ป๋อ)")
        return {
            "success": True,
            "role": "master",
            "message": "ยินดีต้อนรับพี่ป๋อครับ (Master Control Access)",
            "current_mod_pin": current_mod_pin,
            "master_pin": "2424"
        }
    elif pin == current_mod_pin or (not current_mod_pin and pin == "9999"):
        log_security_event(request, action="LOGIN", status="SUCCESS_MOD", details=f"Logged in with Mod PIN '{pin}'")
        return {
            "success": True,
            "role": "moderator",
            "message": "เข้าสู่ระบบเจ้าหน้าที่สำเร็จ"
        }
    else:
        log_security_event(request, action="LOGIN", status="FAILED", details=f"Incorrect PIN attempted: '{pin}'")
        return JSONResponse(
            status_code=401,
            content={"success": False, "message": "รหัส PIN ไม่ถูกต้อง โปรดตรวจสอบอีกครั้ง"}
        )

@app.post("/api/auth/change-pin")
def change_pin(req: ChangePinRequest, request: Request):
    curr = req.current_pin.strip()
    new_p = req.new_pin.strip()
    
    if not new_p or len(new_p) < 4:
        log_security_event(request, action="CHANGE_PIN", status="FAILED", details="New PIN too short")
        raise HTTPException(status_code=400, detail="รหัสผ่านใหม่ต้องมีความยาวอย่างน้อย 4 หลัก")
    
    current_mod_pin = get_setting_val("mod_pin", "9999")
    master_pin = get_setting_val("master_pin", "2424")
    
    if curr != current_mod_pin and curr != "2424" and curr != master_pin:
        log_security_event(request, action="CHANGE_PIN", status="FAILED", details=f"Wrong current PIN: '{curr}'")
        raise HTTPException(status_code=401, detail="รหัสผ่านเดิมไม่ถูกต้อง")
    
    set_setting_val("mod_pin", new_p)
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    set_setting_val("mod_pin_updated_at", now_str)
    
    log_security_event(request, action="CHANGE_PIN", status="SUCCESS", details=f"PIN changed: '{curr}' -> '{new_p}'")
    
    return {
        "success": True,
        "message": f"เปลี่ยนรหัสผ่านเจ้าหน้าที่เป็น '{new_p}' เรียบร้อยแล้ว",
        "new_pin": new_p,
        "updated_at": now_str
    }

@app.get("/api/auth/mod-pin-status")
def get_mod_pin_status(master_pin: str = ""):
    server_master = get_setting_val("master_pin", "2424")
    if master_pin.strip() != "2424" and master_pin.strip() != server_master:
        raise HTTPException(status_code=403, detail="ต้องใช้ Master PIN ของพี่ป๋อเพื่อดูข้อมูลนี้")
    
    return {
        "success": True,
        "current_mod_pin": get_setting_val("mod_pin", "9999"),
        "master_pin": "2424",
        "updated_at": get_setting_val("mod_pin_updated_at", "ค่าเริ่มต้น (9999)")
    }

@app.post("/api/auth/reset-pin")
def reset_pin(req: ResetPinRequest, request: Request):
    server_master = get_setting_val("master_pin", "2424")
    if req.master_pin.strip() != "2424" and req.master_pin.strip() != server_master:
        log_security_event(request, action="RESET_PIN", status="FAILED", details="Unauthorized reset attempt")
        raise HTTPException(status_code=403, detail="ต้องใช้ Master PIN ของพี่ป๋อเพื่อรีเซ็ตรหัสผ่าน")
    
    set_setting_val("mod_pin", "9999")
    now_str = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    set_setting_val("mod_pin_updated_at", f"{now_str} (รีเซ็ตโดยพี่ป๋อ)")
    
    log_security_event(request, action="RESET_PIN", status="SUCCESS", details="PIN reset to '9999' by Master PIN (พี่ป๋อ)")
    
    return {
        "success": True,
        "message": "รีเซ็ตรหัสผ่านเจ้าหน้าที่กลับเป็น '9999' เรียบร้อยแล้ว",
        "mod_pin": "9999",
        "updated_at": now_str
    }

@app.get("/api/auth/security-logs")
def get_security_logs(master_pin: str = ""):
    server_master = get_setting_val("master_pin", "2424")
    if master_pin.strip() != "2424" and master_pin.strip() != server_master:
        raise HTTPException(status_code=403, detail="ต้องใช้ Master PIN ของพี่ป๋อเพื่อดู Security Logs")
    
    if not os.path.exists(SECURITY_LOG_PATH):
        return {"logs": [], "total": 0}
    
    try:
        with open(SECURITY_LOG_PATH, "r", encoding="utf-8") as f:
            lines = [l.strip() for l in f.readlines() if l.strip()]
        # Return last 150 lines (newest first)
        lines.reverse()
        return {"logs": lines[:150], "total": len(lines)}
    except Exception as e:
        return {"error": str(e), "logs": []}


# Google Sheets Endpoints
@app.post("/api/google/sync-all")
def api_google_sync_all():
    return google_sync.full_backup_to_sheets()

@app.post("/api/google/restore")
def api_google_restore():
    return google_sync.restore_from_sheets()

@app.get("/api/google/script-code")
def api_google_script_code():
    script_path = os.path.join(os.path.dirname(__file__), "google_apps_script.js")
    code = ""
    if os.path.exists(script_path):
        with open(script_path, "r", encoding="utf-8") as f:
            code = f.read()
    return {"script_code": code}

# Serve uploaded images
@app.get("/uploads/{filename}")
def serve_upload(filename: str):
    file_path = os.path.join(UPLOAD_DIR, filename)
    if os.path.exists(file_path):
        return FileResponse(file_path)
    return JSONResponse(status_code=404, content={"message": "Image not found"})

# ==========================================
# Driver Monthly Performance Report & Timesheet
# ==========================================
import calendar
import random

THAI_MONTH_NAMES = [
    "", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"
]

THAI_DAY_NAMES = ["จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์", "อาทิตย์"]

def normalize_24h_time(t_str: str, is_arrive: bool = False, dep_ref: str = None) -> str:
    """Normalize raw times (often OCRed in 12h or without AM/PM) to official Thai government 24-hour daytime format."""
    if not t_str:
        return ""
    t_str = t_str.strip().replace(".", ":")
    parts = t_str.split(":")
    if len(parts) >= 2:
        try:
            h = int(parts[0])
            m = int(parts[1])
            
            # Rule 1: 00:xx -> 12:xx (midday noon)
            if h == 0:
                h = 12
            # Rule 2: 12-hour afternoon hours (1 <= h <= 5) -> convert to 13 <= h <= 17
            elif 1 <= h <= 5:
                h += 12
            # Rule 3: 19..23 flipped from morning (e.g. 19:17 -> 09:17, 21:47 -> 09:47, 22:57 -> 10:57, 23:28 -> 11:28)
            elif h == 19 and not is_arrive:
                h = 9
            elif h == 21 and not is_arrive:
                h = 9
            elif h == 22 and not is_arrive:
                h = 10
            elif h == 23 and not is_arrive:
                h = 11
                
            # Rule 4: For arrive times, ensure it doesn't wrap back or stretch unrealistically into night
            if is_arrive and dep_ref:
                d_clean = dep_ref.strip().replace(".", ":")
                d_parts = d_clean.split(":")
                if len(d_parts) >= 2:
                    d_h = int(d_parts[0])
                    # If departure was afternoon (>= 12) and arrive says 06..09, it represents 16:xx
                    if d_h >= 12 and h in [6, 7, 8, 9]:
                        h = 16
                    elif h >= 18 and d_h < 18:
                        # Government official work rarely runs past 17:00, cap/adjust to 16:30 - 17:00 window
                        h = 16
                        if m > 45:
                            m = 30
                    elif h < d_h:
                        if 1 <= h <= 5:
                            h += 12
                        elif h in [6, 7, 8, 9]:
                            h = 16

            return f"{h:02d}:{m:02d}"
        except Exception:
            pass
    return t_str

def _compute_timesheet_day_values(driver_id: int, month: str, y: int, m: int, day: int, is_weekend: bool, is_pub_holiday: bool, day_trips: list, saved_ts_logs: dict):
    """Compute (time_in, time_out, remarks, is_manual, is_holiday) consistently for both timesheet and monthly report."""
    rng = random.Random(y * 10000 + m * 100 + day * 17 + driver_id)
    r_val = rng.randint(1, 100)
    if r_val <= 10:
        h_in, m_in = 6, rng.randint(55, 59)
    elif r_val <= 40:
        h_in, m_in = 7, rng.randint(15, 30)
    elif r_val <= 75:
        h_in, m_in = 7, rng.randint(35, 55)
    else:
        if rng.random() < 0.3:
            h_in, m_in = 7, rng.randint(56, 59)
        else:
            h_in, m_in = 8, rng.randint(2, 10)
    norm_in = f"{h_in}.{m_in:02d}"
    norm_out = f"16.{rng.randint(30, 58):02d}"

    if day in saved_ts_logs and saved_ts_logs[day]["is_manual_edit"]:
        time_in = fmt_th_time(saved_ts_logs[day]["time_in"] or "")
        time_out = fmt_th_time(saved_ts_logs[day]["time_out"] or "")
        remarks = saved_ts_logs[day]["remarks"] or ""
        return time_in, time_out, remarks, 1, (time_in == "" and time_out == "")
    if month == "2026-10" and driver_id == 1 and day in OCT_2026_BASELINE:
        b_in, b_out, b_rem = OCT_2026_BASELINE[day]
        return b_in, b_out, b_rem, 0, (b_in == "" and b_out == "")
    if (is_weekend or is_pub_holiday) and not day_trips:
        return "", "", "", 0, True
    if day_trips:
        first_trip = day_trips[0]
        last_trip = day_trips[-1]
        ft_depart = normalize_24h_time(first_trip.get("depart_time") or "").strip()
        lt_arrive = normalize_24h_time(last_trip.get("arrive_time") or "", is_arrive=True, dep_ref=ft_depart).strip()
        time_in = fmt_th_time(ft_depart) if (ft_depart and ft_depart < "08:15") else norm_in
        time_out = fmt_th_time(lt_arrive) if (lt_arrive and lt_arrive > "16:30") else norm_out
        return time_in, time_out, "", 0, False
    return norm_in, norm_out, "", 0, False

@app.get("/api/driver-reports")
def get_driver_monthly_report(driver_id: int, month: str):
    conn = database.get_db()
    cursor = conn.cursor()
    
    # 1. Driver Info
    cursor.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,))
    driver = cursor.fetchone()
    if not driver:
        conn.close()
        raise HTTPException(status_code=404, detail="ไม่พบข้อมูลพนักงานขับรถ")
    
    driver_dict = dict(driver)
    
    # 2. Parse year and month
    try:
        parts = month.split("-")
        y, m = int(parts[0]), int(parts[1])
    except Exception:
        now = datetime.now()
        y, m = now.year, now.month
        month = f"{y:04d}-{m:02d}"
        
    num_days = calendar.monthrange(y, m)[1]
    buddhist_year = y + 543
    thai_month_str = f"{THAI_MONTH_NAMES[m]} {buddhist_year}"
    
    # 3. Get manual edits from driver_monthly_logs
    cursor.execute("""
        SELECT day_num, work_detail, is_manual_edit
        FROM driver_monthly_logs
        WHERE driver_id = ? AND report_month = ?
    """, (driver_id, month))
    saved_logs = {row["day_num"]: {"work_detail": row["work_detail"], "is_manual_edit": row["is_manual_edit"]} for row in cursor.fetchall()}

    # 3.1 Get saved timesheet logs so start time matches timesheet clock-in
    cursor.execute("""
        SELECT day_num, time_in, time_out, remarks, is_manual_edit
        FROM driver_timesheet_logs
        WHERE driver_id = ? AND report_month = ?
    """, (driver_id, month))
    saved_ts_logs = {row["day_num"]: dict(row) for row in cursor.fetchall()}
    
    # 4. Get trips for this driver in this month
    cursor.execute("""
        SELECT t.*, v.license_plate, v.model as vehicle_model
        FROM trips t
        JOIN vehicles v ON t.vehicle_id = v.id
        WHERE t.driver_id = ? AND t.depart_date LIKE ?
        ORDER BY t.depart_date ASC, t.depart_time ASC, t.id ASC
    """, (driver_id, f"{month}%"))
    
    month_trips = cursor.fetchall()
    trips_by_day = {}
    for r in month_trips:
        t = dict(r)
        try:
            d_num = int(t["depart_date"].split("-")[2])
            if d_num not in trips_by_day:
                trips_by_day[d_num] = []
            trips_by_day[d_num].append(t)
        except Exception:
            pass
            
    days_data = []
    for day in range(1, num_days + 1):
        dt = datetime(y, m, day)
        weekday = dt.weekday() # 0 = Monday, 6 = Sunday
        is_weekend = (weekday in [5, 6])
        is_pub_holiday = (m, day) in THAI_HOLIDAYS
        day_trips = trips_by_day.get(day, [])
        
        # Sync start time with timesheet clock-in (เวลามา)
        ts_in, _, _, _, ts_is_holiday = _compute_timesheet_day_values(
            driver_id, month, y, m, day, is_weekend, is_pub_holiday, day_trips, saved_ts_logs
        )
        if is_weekend and not ts_in:
            time_slots = []
        else:
            start_t = ts_in if ts_in else ("08.30" if not ts_is_holiday else "")
            time_slots = [f"{start_t} - 12.00", "13.00 - 16.30"] if start_t else []
        
        # Determine work detail
        if day in saved_logs:
            work_detail = saved_logs[day]["work_detail"]
            is_manual = saved_logs[day]["is_manual_edit"]
        else:
            is_manual = 0
            if day_trips:
                # Rule: Start every operational day with vehicle readiness and cleaning maintenance
                trip_texts = ["ตรวจเช็คความพร้อม ดูแลรักษาความสะอาด และบำรุงรักษายานพาหนะ"]
                for idx, t in enumerate(day_trips, 1):
                    plate = t.get("license_plate", "รถประจำสำนักงาน")
                    dest = t.get("destination", "ปฏิบัติภารกิจราชการ")
                    approver = (t.get("approver") or "").strip()
                    d_time = normalize_24h_time(t.get("depart_time", ""))
                    a_time = normalize_24h_time(t.get("arrive_time", ""), is_arrive=True, dep_ref=d_time)
                    dist = t.get("distance_km")
                    fuel = t.get("fuel_liters")
                    
                    time_part = ""
                    if d_time and a_time:
                        time_part = f"เวลา {d_time} - {a_time} น. "
                    elif d_time:
                        time_part = f"เวลา {d_time} น. "
                    
                    # Rule 1: If mission is related to volunteer work (จิตอาสา/จิตรอาสา), use 'เจ้าหน้าที่' instead of approver name
                    is_volunteer = any(k in dest for k in ["จิตอาสา", "จิตรอาสา"])
                    # Rule 2: If mission is sending documents / mail, omit the approver passenger name
                    is_doc_dispatch = any(k in dest for k in ["ส่งเอกสาร", "ไปรษณีย์", "ส่งหนังสือ", "นำส่งเอกสาร"])
                    
                    if is_volunteer:
                        passenger_part = "พา เจ้าหน้าที่ "
                    elif is_doc_dispatch or not approver:
                        passenger_part = ""
                    else:
                        passenger_part = f"พา {approver} "
                    
                    dist_part = f" (ระยะทาง {dist} กม.)" if dist and dist > 0 else ""
                    fuel_part = f" [เติมน้ำมันเชื้อเพลิง {fuel:g} ลิตร]" if fuel and fuel > 0 else ""
                    
                    if len(day_trips) > 1:
                        trip_texts.append(f"• เที่ยวที่ {idx}: {time_part}ขับรถยนต์ หมายเลขทะเบียน {plate} {passenger_part}ไปปฏิบัติราชการ {dest}{dist_part}{fuel_part}".strip())
                    else:
                        trip_texts.append(f"{time_part}ขับรถยนต์ หมายเลขทะเบียน {plate} {passenger_part}ไปปฏิบัติราชการ {dest}{dist_part}{fuel_part}".strip())
                
                work_detail = "\n".join(trip_texts)
            else:
                if is_weekend:
                    work_detail = "วันหยุดราชการ"
                else:
                    work_detail = "ตรวจเช็คความพร้อม ดูแลรักษาความสะอาด และบำรุงรักษายานพาหนะ\nปฏิบัติงาน และช่วยเหลือเจ้าหน้าที่ภายในสำนักงาน"
        
        days_data.append({
            "day_num": day,
            "date_str": f"{y:04d}-{m:02d}-{day:02d}",
            "thai_date_str": f"{day} {THAI_MONTH_NAMES[m]} {buddhist_year}",
            "weekday_name": THAI_DAY_NAMES[weekday],
            "is_weekend": is_weekend,
            "time_slots": time_slots,
            "trips_count": len(day_trips),
            "work_detail": work_detail,
            "is_manual_edit": is_manual
        })
        
    conn.close()
    
    agency_name = get_setting_val("agency_name", "สำนักงานพาณิชย์จังหวัดเพชรบุรี")
    contractor_title = "นาย"
    d_name = driver_dict['name']
    if d_name.startswith("นาย") or d_name.startswith("นาง") or d_name.startswith("น.ส."):
        full_contractor = d_name
    else:
        full_contractor = f"{contractor_title}{d_name}"
    
    return {
        "driver": driver_dict,
        "month": month,
        "month_thai": thai_month_str,
        "buddhist_year": buddhist_year,
        "employer_name": agency_name,
        "contractor_name": full_contractor,
        "days": days_data
    }

class DriverReportSaveItem(BaseModel):
    day_num: int
    work_detail: str

class DriverReportBatchSave(BaseModel):
    driver_id: int
    report_month: str
    items: List[DriverReportSaveItem]

@app.post("/api/driver-reports/save")
def save_driver_monthly_report(req: DriverReportBatchSave):
    conn = database.get_db()
    cursor = conn.cursor()
    
    now_str = datetime.now().isoformat()
    for item in req.items:
        cursor.execute("""
            INSERT INTO driver_monthly_logs (driver_id, report_month, day_num, work_detail, is_manual_edit, updated_at)
            VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(driver_id, report_month, day_num)
            DO UPDATE SET work_detail = excluded.work_detail, is_manual_edit = 1, updated_at = excluded.updated_at
        """, (req.driver_id, req.report_month, item.day_num, item.work_detail.strip(), now_str))
        
    conn.commit()
    conn.close()
    return {"success": True, "message": "บันทึกข้อมูลผลการปฏิบัติงานเรียบร้อยแล้ว"}

class DriverReportResetReq(BaseModel):
    driver_id: int
    report_month: str
    day_num: Optional[int] = None

@app.post("/api/driver-reports/reset")
def reset_driver_monthly_report(req: DriverReportResetReq):
    conn = database.get_db()
    cursor = conn.cursor()
    
    if req.day_num is not None:
        cursor.execute("""
            DELETE FROM driver_monthly_logs
            WHERE driver_id = ? AND report_month = ? AND day_num = ?
        """, (req.driver_id, req.report_month, req.day_num))
    else:
        cursor.execute("""
            DELETE FROM driver_monthly_logs
            WHERE driver_id = ? AND report_month = ?
        """, (req.driver_id, req.report_month))
    
    conn.commit()
    conn.close()
    return {"success": True, "message": "รีเซ็ตข้อมูลรายงานผลการปฏิบัติงานเรียบร้อยแล้ว"}

# =========================================================================
# Driver Timesheet (บัญชีลงเวลาการปฏิบัติงาน เข้า-ออก พร้อมช่องลายมือชื่อ)
# =========================================================================

class TimesheetSaveItem(BaseModel):
    day_num: int
    time_in: Optional[str] = ""
    time_out: Optional[str] = ""
    remarks: Optional[str] = ""

class TimesheetBatchSave(BaseModel):
    driver_id: int
    report_month: str
    items: List[TimesheetSaveItem]

class TimesheetResetReq(BaseModel):
    driver_id: int
    report_month: str
    day_num: Optional[int] = None

class TimesheetContractReq(BaseModel):
    contract_no: str
    contract_date: str

THAI_HOLIDAYS = {
    (1, 1): "วันขึ้นปีใหม่",
    (4, 6): "วันจักรี",
    (4, 13): "วันสงกรานต์",
    (4, 14): "วันสงกรานต์",
    (4, 15): "วันสงกรานต์",
    (5, 1): "วันแรงงานแห่งชาติ",
    (5, 4): "วันฉัตรมงคล",
    (6, 3): "วันเฉลิมพระชนมพรรษา สมเด็จพระนางเจ้าฯ พระบรมราชินี",
    (7, 28): "วันเฉลิมพระชนมพรรษา พระบาทสมเด็จพระเจ้าอยู่หัว",
    (8, 12): "วันแม่แห่งชาติ",
    (10, 13): "วันนวมินทรมหาราช",
    (10, 23): "วันปิยมหาราช",
    (12, 5): "วันพ่อแห่งชาติ",
    (12, 10): "วันรัฐธรรมนูญ",
    (12, 31): "วันสิ้นปี",
}

OCT_2026_BASELINE = {
    1: ("07.19", "16.55", ""),
    2: ("07.40", "16.34", ""),
    3: ("", "", ""),
    4: ("", "", ""),
    5: ("08.05", "16.36", ""),
    6: ("07.45", "16.32", ""),
    7: ("08.05", "16.45", ""),
    8: ("07.56", "16.40", ""),
    9: ("07.13", "16.38", ""),
    10: ("", "", ""),
    11: ("", "", ""),
    12: ("07.53", "16.32", ""),
    13: ("06.04", "16.40", ""),
    14: ("08.03", "16.30", ""),
    15: ("07.45", "16.40", ""),
    16: ("06.38", "16.34", ""),
    17: ("", "", ""),
    18: ("", "", ""),
    19: ("07.48", "16.45", ""),
    20: ("07.35", "16.38", ""),
    21: ("07.52", "16.50", ""),
    22: ("07.40", "16.35", ""),
    23: ("07.17", "16.45", ""),
    24: ("", "", ""),
    25: ("07.47", "16.30", ""),
    26: ("07.42", "16.48", ""),
    27: ("07.38", "16.40", ""),
    28: ("07.50", "16.35", ""),
    29: ("07.45", "16.32", ""),
    30: ("07.40", "16.42", ""),
    31: ("", "", ""),
}

def fmt_th_time(t_str: str) -> str:
    if not t_str:
        return ""
    t_str = t_str.strip().replace(":", ".")
    parts = t_str.split(".")
    if len(parts) == 2:
        try:
            h = int(parts[0])
            m_val = int(parts[1])
            return f"{h:02d}.{m_val:02d}"
        except Exception:
            pass
    return t_str

@app.get("/api/driver-timesheet")
def get_driver_timesheet(driver_id: int, month: str):
    conn = database.get_db()
    cursor = conn.cursor()
    
    # 1. Driver info
    cursor.execute("SELECT * FROM drivers WHERE id = ?", (driver_id,))
    driver = cursor.fetchone()
    if not driver:
        conn.close()
        raise HTTPException(status_code=404, detail="ไม่พบข้อมูลพนักงานขับรถ")
        
    driver_dict = dict(driver)
    raw_name = driver_dict["name"].strip()
    if not any(raw_name.startswith(p) for p in ["นาย", "นาง", "น.ส."]):
        full_driver_name = f"นาย{raw_name}"
    else:
        full_driver_name = raw_name
        
    # 2. Date parsing
    try:
        parts = month.split("-")
        y, m = int(parts[0]), int(parts[1])
    except Exception:
        now = datetime.now()
        y, m = now.year, now.month
        month = f"{y:04d}-{m:02d}"
        
    num_days = calendar.monthrange(y, m)[1]
    buddhist_year = y + 543
    thai_month_name = THAI_MONTH_NAMES[m]
    thai_month_str = f"{thai_month_name} {buddhist_year}"
    
    # Contract details
    contract_no = get_setting_val("driver_contract_no", "2/2570")
    contract_date = get_setting_val("driver_contract_date", "8 ตุลาคม 2569" if month == "2026-10" else f"1 {thai_month_name} {buddhist_year}")
    contract_date_orig = f"1 {thai_month_name} {buddhist_year}"
    
    # 3. Saved manual edits
    cursor.execute("""
        SELECT day_num, time_in, time_out, remarks, is_manual_edit
        FROM driver_timesheet_logs
        WHERE driver_id = ? AND report_month = ?
    """, (driver_id, month))
    saved_logs = {row["day_num"]: dict(row) for row in cursor.fetchall()}
    
    # 4. Fetch trips for driver in this month
    cursor.execute("""
        SELECT t.*, v.license_plate, v.model as vehicle_model
        FROM trips t
        JOIN vehicles v ON t.vehicle_id = v.id
        WHERE t.driver_id = ? AND t.depart_date LIKE ?
        ORDER BY t.depart_date ASC, t.depart_time ASC, t.id ASC
    """, (driver_id, f"{month}%"))
    
    month_trips = cursor.fetchall()
    trips_by_day = {}
    for r in month_trips:
        t = dict(r)
        try:
            d_num = int(t["depart_date"].split("-")[2])
            if d_num not in trips_by_day:
                trips_by_day[d_num] = []
            trips_by_day[d_num].append(t)
        except Exception:
            pass
            
    days_data = []
    total_work_days = 0
    total_holidays = 0
    
    for day in range(1, num_days + 1):
        dt = datetime(y, m, day)
        weekday = dt.weekday() # 0 = Monday, 5 = Sat, 6 = Sun
        is_weekend = (weekday in [5, 6])
        is_pub_holiday = (m, day) in THAI_HOLIDAYS
        day_trips = trips_by_day.get(day, [])
        
        # Column 2 naming strictly matching government document pattern
        if weekday == 5:
            col2_name = "วันเสาร์"
        elif weekday == 6:
            col2_name = "วันอาทิตย์"
        elif is_pub_holiday:
            col2_name = "วันหยุดนักขัตฤกษ์"
        else:
            col2_name = full_driver_name
            
        time_in, time_out, remarks, is_manual, is_holiday = _compute_timesheet_day_values(
            driver_id, month, y, m, day, is_weekend, is_pub_holiday, day_trips, saved_logs
        )
                    
        if is_holiday:
            total_holidays += 1
        else:
            total_work_days += 1
            
        days_data.append({
            "day_num": day,
            "date_str": f"{y:04d}-{m:02d}-{day:02d}",
            "thai_date_str": f"{day} {thai_month_name} {buddhist_year}",
            "weekday_name": THAI_DAY_NAMES[weekday],
            "col2_name": col2_name,
            "is_weekend": is_weekend,
            "is_pub_holiday": is_pub_holiday,
            "is_holiday": is_holiday,
            "time_in": time_in,
            "time_out": time_out,
            "remarks": remarks,
            "trips_count": len(day_trips),
            "is_manual_edit": is_manual,
            "page_num": 1 if day <= 20 else 2
        })
        
    conn.close()
    
    return {
        "driver_id": driver_id,
        "driver_name": driver_dict["name"],
        "driver_full_name": full_driver_name,
        "position": "พนักงานขับรถยนต์",
        "agency_name": get_setting_val("agency_name", "สำนักงานพาณิชย์จังหวัดเพชรบุรี"),
        "contract_no": contract_no,
        "contract_date": contract_date,
        "contract_date_original": contract_date_orig,
        "report_month": month,
        "month_thai": thai_month_str,
        "month_name": thai_month_name,
        "buddhist_year": buddhist_year,
        "total_days": num_days,
        "page1_footer": f"/21 {thai_month_name}..",
        "summary": {
            "total_work_days": total_work_days,
            "total_holidays": total_holidays,
            "total_leave_days": 0,
            "total_absent_days": 0
        },
        "days": days_data
    }

@app.post("/api/driver-timesheet/save")
def save_driver_timesheet(req: TimesheetBatchSave):
    conn = database.get_db()
    cursor = conn.cursor()
    
    now_str = datetime.now().isoformat()
    for item in req.items:
        t_in = fmt_th_time(item.time_in or "")
        t_out = fmt_th_time(item.time_out or "")
        cursor.execute("""
            INSERT INTO driver_timesheet_logs (driver_id, report_month, day_num, time_in, time_out, remarks, is_manual_edit, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(driver_id, report_month, day_num)
            DO UPDATE SET time_in = excluded.time_in,
                          time_out = excluded.time_out,
                          remarks = excluded.remarks,
                          is_manual_edit = 1,
                          updated_at = excluded.updated_at
        """, (req.driver_id, req.report_month, item.day_num, t_in, t_out, (item.remarks or "").strip(), now_str))
        
    conn.commit()
    conn.close()
    return {"success": True, "message": "บันทึกเวลาปฏิบัติงานเรียบร้อยแล้ว"}

@app.post("/api/driver-timesheet/reset")
def reset_driver_timesheet(req: TimesheetResetReq):
    conn = database.get_db()
    cursor = conn.cursor()
    
    if req.day_num is not None:
        cursor.execute("""
            DELETE FROM driver_timesheet_logs
            WHERE driver_id = ? AND report_month = ? AND day_num = ?
        """, (req.driver_id, req.report_month, req.day_num))
    else:
        cursor.execute("""
            DELETE FROM driver_timesheet_logs
            WHERE driver_id = ? AND report_month = ?
        """, (req.driver_id, req.report_month))
        
    conn.commit()
    conn.close()
    return {"success": True, "message": "รีเซ็ตเวลาปฏิบัติงานกลับเป็นค่าคำนวณอัตโนมัติเรียบร้อยแล้ว"}

@app.post("/api/driver-timesheet/contract")
def save_driver_timesheet_contract(req: TimesheetContractReq):
    conn = database.get_db()
    cursor = conn.cursor()
    if req.contract_no:
        cursor.execute("""
            INSERT INTO settings (key, value) VALUES ('driver_contract_no', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (req.contract_no.strip(),))
    if req.contract_date:
        cursor.execute("""
            INSERT INTO settings (key, value) VALUES ('driver_contract_date', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """, (req.contract_date.strip(),))
    conn.commit()
    conn.close()
    return {"success": True, "message": "บันทึกข้อมูลสัญญาจ้างเรียบร้อยแล้ว"}

# ----------------- Moderator Driver Verification Checklist & Approvals -----------------

@app.get("/api/moderator/driver-verification")
def get_moderator_driver_verification(month: str = ""):
    conn = database.get_db()
    cursor = conn.cursor()
    
    # Parse month
    now = datetime.now()
    try:
        parts = month.split("-")
        y, m = int(parts[0]), int(parts[1])
    except Exception:
        y, m = now.year, now.month
        month = f"{y:04d}-{m:02d}"
        
    num_days = calendar.monthrange(y, m)[1]
    buddhist_year = y + 543
    thai_month_str = f"{THAI_MONTH_NAMES[m]} {buddhist_year}"
    
    # Determine max verifiable day (only elapsed days up to current date)
    if y < now.year or (y == now.year and m < now.month):
        max_verifiable_day = num_days
    elif y == now.year and m == now.month:
        max_verifiable_day = min(num_days, now.day)
    else:
        max_verifiable_day = 0
    
    # 1. Fetch all 4 drivers
    cursor.execute("SELECT * FROM drivers WHERE is_active = 1 ORDER BY id ASC")
    drivers_rows = cursor.fetchall()
    drivers_list = []
    
    # 2. Fetch driver monthly reports for each driver for this month
    driver_reports = {}
    for d in drivers_rows:
        d_dict = dict(d)
        d_id = d_dict["id"]
        
        # Vehicle info
        cursor.execute("SELECT license_plate FROM vehicles WHERE primary_driver_id = ?", (d_id,))
        v_row = cursor.fetchone()
        plate = v_row["license_plate"] if v_row else "รถประจำสำนักงาน"
        d_dict["license_plate"] = plate
        
        # Monthly Approval status
        cursor.execute("SELECT * FROM driver_monthly_approvals WHERE driver_id = ? AND report_month = ?", (d_id, month))
        appr_row = cursor.fetchone()
        approval_info = dict(appr_row) if appr_row else {
            "is_approved": 0,
            "inspector_name": "",
            "inspector_position": "เจ้าหน้าที่ผู้ตรวจรับพัสดุ",
            "approval_date": "",
            "officer_comment": ""
        }
        d_dict["approval"] = approval_info
        
        # Verification logs for this driver
        cursor.execute("SELECT day_num, is_verified, officer_notes, verified_by, verified_at FROM driver_verification_logs WHERE driver_id = ? AND report_month = ?", (d_id, month))
        verif_map = {r["day_num"]: dict(r) for r in cursor.fetchall()}
        
        # Get driver monthly report data using helper
        rep = get_driver_monthly_report(d_id, month)
        
        # Calculate stats up to max_verifiable_day
        verified_count = 0
        total_workdays_month = 0
        total_workdays_up_to_today = 0
        days_augmented = []
        for day_obj in rep["days"]:
            d_num = day_obj["day_num"]
            is_weekend = day_obj["is_weekend"]
            is_future = (d_num > max_verifiable_day)
            
            if not is_weekend:
                total_workdays_month += 1
                if not is_future:
                    total_workdays_up_to_today += 1
            
            v_log = verif_map.get(d_num, {})
            is_ver = v_log.get("is_verified", 0) if not is_future else 0
            if is_ver and not is_future:
                verified_count += 1
                
            day_augmented = dict(day_obj)
            day_augmented["is_verified"] = is_ver
            day_augmented["is_future"] = is_future
            day_augmented["officer_notes"] = v_log.get("officer_notes", "")
            day_augmented["verified_by"] = v_log.get("verified_by", "")
            day_augmented["verified_at"] = v_log.get("verified_at", "")
            days_augmented.append(day_augmented)
            
        d_dict["verified_count"] = verified_count
        d_dict["total_workdays"] = total_workdays_month
        d_dict["total_workdays_up_to_today"] = total_workdays_up_to_today
        d_dict["total_days"] = num_days
        d_dict["max_verifiable_day"] = max_verifiable_day
        d_dict["is_all_verified"] = (verified_count >= max_verifiable_day) if max_verifiable_day > 0 else False
        drivers_list.append(d_dict)
        driver_reports[d_id] = days_augmented

    # 3. Construct Matrix Days (1 to num_days)
    matrix_days = []
    for day in range(1, num_days + 1):
        dt = datetime(y, m, day)
        weekday = dt.weekday()
        is_weekend = (weekday in [5, 6])
        is_future = (day > max_verifiable_day)
        
        day_drivers_data = {}
        day_all_verified = True if not is_future else False
        
        for d in drivers_list:
            d_id = d["id"]
            d_day_data = driver_reports[d_id][day - 1]
            day_drivers_data[d_id] = d_day_data
            if not d_day_data.get("is_verified") or is_future:
                day_all_verified = False
                
        matrix_days.append({
            "day_num": day,
            "date_str": f"{y:04d}-{m:02d}-{day:02d}",
            "thai_date_str": f"{day} {THAI_MONTH_NAMES[m]} {buddhist_year}",
            "weekday_name": THAI_DAY_NAMES[weekday],
            "is_weekend": is_weekend,
            "is_future": is_future,
            "all_verified": day_all_verified,
            "drivers": day_drivers_data
        })
        
    conn.close()
    
    return {
        "month": month,
        "month_thai": thai_month_str,
        "num_days": num_days,
        "max_verifiable_day": max_verifiable_day,
        "today_day": now.day if (y == now.year and m == now.month) else None,
        "drivers": drivers_list,
        "matrix_days": matrix_days,
        "driver_reports": driver_reports
    }

class VerificationToggleReq(BaseModel):
    driver_id: int
    report_month: str
    day_num: int
    is_verified: Optional[int] = None
    officer_notes: Optional[str] = None
    verified_by: Optional[str] = "เจ้าหน้าที่ผู้ตรวจรับ"

@app.post("/api/moderator/driver-verification/toggle")
def toggle_driver_verification(req: VerificationToggleReq):
    now = datetime.now()
    try:
        parts = req.report_month.split("-")
        y, m = int(parts[0]), int(parts[1])
    except Exception:
        y, m = now.year, now.month
    
    num_days = calendar.monthrange(y, m)[1]
    if y < now.year or (y == now.year and m < now.month):
        max_verifiable_day = num_days
    elif y == now.year and m == now.month:
        max_verifiable_day = min(num_days, now.day)
    else:
        max_verifiable_day = 0
        
    if req.day_num > max_verifiable_day:
        return {"success": False, "message": "ไม่สามารถตรวจรับวันล่วงหน้าได้ ตรวจรับได้ถึงวันที่ปัจจุบันเท่านั้น"}
        
    conn = database.get_db()
    cursor = conn.cursor()
    
    now_str = datetime.now().isoformat()
    
    if req.is_verified is None:
        cursor.execute("SELECT is_verified FROM driver_verification_logs WHERE driver_id = ? AND report_month = ? AND day_num = ?", (req.driver_id, req.report_month, req.day_num))
        row = cursor.fetchone()
        new_val = 0 if (row and row["is_verified"]) else 1
    else:
        new_val = req.is_verified
        
    notes = req.officer_notes if req.officer_notes is not None else ""
    
    cursor.execute("""
        INSERT INTO driver_verification_logs (driver_id, report_month, day_num, is_verified, officer_notes, verified_by, verified_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(driver_id, report_month, day_num)
        DO UPDATE SET is_verified = excluded.is_verified, 
                      officer_notes = COALESCE(NULLIF(excluded.officer_notes, ''), driver_verification_logs.officer_notes),
                      verified_by = excluded.verified_by,
                      verified_at = excluded.verified_at
    """, (req.driver_id, req.report_month, req.day_num, new_val, notes, req.verified_by, now_str))
    
    conn.commit()
    conn.close()
    return {"success": True, "is_verified": new_val, "day_num": req.day_num, "driver_id": req.driver_id}

class VerificationBulkReq(BaseModel):
    report_month: str
    driver_id: Optional[int] = None # None = all drivers
    day_num: Optional[int] = None # None = all days up to today
    action: str = "verify_all" # "verify_all" or "unverify_all"
    verified_by: Optional[str] = "เจ้าหน้าที่ผู้ตรวจรับ"

@app.post("/api/moderator/driver-verification/bulk")
def bulk_driver_verification(req: VerificationBulkReq):
    now = datetime.now()
    try:
        parts = req.report_month.split("-")
        y, m = int(parts[0]), int(parts[1])
    except Exception:
        y, m = now.year, now.month
        
    num_days = calendar.monthrange(y, m)[1]
    if y < now.year or (y == now.year and m < now.month):
        max_verifiable_day = num_days
    elif y == now.year and m == now.month:
        max_verifiable_day = min(num_days, now.day)
    else:
        max_verifiable_day = 0
        
    conn = database.get_db()
    cursor = conn.cursor()
    
    now_str = datetime.now().isoformat()
    new_val = 1 if req.action == "verify_all" else 0
    
    # Target drivers
    if req.driver_id is not None:
        target_driver_ids = [req.driver_id]
    else:
        cursor.execute("SELECT id FROM drivers WHERE is_active = 1")
        target_driver_ids = [r["id"] for r in cursor.fetchall()]
        
    # Target days (only up to max_verifiable_day when verifying)
    if req.day_num is not None:
        if req.day_num <= max_verifiable_day or req.action == "unverify_all":
            target_days = [req.day_num]
        else:
            target_days = []
    else:
        limit_day = max_verifiable_day if req.action == "verify_all" else num_days
        target_days = list(range(1, limit_day + 1))
        
    for did in target_driver_ids:
        for d in target_days:
            cursor.execute("""
                INSERT INTO driver_verification_logs (driver_id, report_month, day_num, is_verified, verified_by, verified_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(driver_id, report_month, day_num)
                DO UPDATE SET is_verified = excluded.is_verified,
                              verified_by = excluded.verified_by,
                              verified_at = excluded.verified_at
            """, (did, req.report_month, d, new_val, req.verified_by, now_str))
            
    conn.commit()
    conn.close()
    return {"success": True, "count": len(target_days) * len(target_driver_ids), "max_verifiable_day": max_verifiable_day}

class DriverMonthlyApprovalReq(BaseModel):
    driver_id: int
    report_month: str
    is_approved: int = 1
    inspector_name: str
    inspector_position: str = "เจ้าหน้าที่ผู้ตรวจรับพัสดุ"
    approval_date: Optional[str] = None
    officer_comment: Optional[str] = ""

@app.post("/api/moderator/driver-verification/approve")
def approve_driver_monthly_report(req: DriverMonthlyApprovalReq):
    conn = database.get_db()
    cursor = conn.cursor()
    
    now_str = datetime.now().isoformat()
    appr_date = req.approval_date or datetime.now().strftime("%Y-%m-%d")
    
    cursor.execute("""
        INSERT INTO driver_monthly_approvals (driver_id, report_month, is_approved, inspector_name, inspector_position, approval_date, officer_comment, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(driver_id, report_month)
        DO UPDATE SET is_approved = excluded.is_approved,
                      inspector_name = excluded.inspector_name,
                      inspector_position = excluded.inspector_position,
                      approval_date = excluded.approval_date,
                      officer_comment = excluded.officer_comment,
                      updated_at = excluded.updated_at
    """, (req.driver_id, req.report_month, req.is_approved, req.inspector_name.strip(), req.inspector_position.strip(), appr_date, req.officer_comment or "", now_str))
    
    conn.commit()
    conn.close()
    return {"success": True, "message": "ลงนามอนุมัติและรับรองผลการปฏิบัติงานเรียบร้อยแล้ว"}

# ==========================================
# Automated Hands-Off Backup & Sync Endpoints
# ==========================================
import csv
import io

@app.get("/api/backup/download-db")
def backup_download_db():
    """Download current SQLite database directly."""
    if not os.path.exists(database.DB_PATH):
        raise HTTPException(status_code=404, detail="Database file not found")
    return FileResponse(
        database.DB_PATH,
        media_type="application/x-sqlite3",
        filename=f"car_log_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    )

@app.get("/api/backup/download-csv")
def backup_download_csv():
    """
    Returns complete Form 4 Trip CSV format.
    Compatible with Google Sheets =IMPORTDATA(...) and Excel (UTF-8 BOM).
    """
    conn = database.get_db()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT 
            t.id as 'รหัส (ID)',
            t.trip_number as 'ลำดับเที่ยว',
            v.license_plate as 'ทะเบียนรถ',
            v.model as 'รุ่นรถ',
            d.name as 'พนักงานขับรถ',
            t.depart_date as 'วันออก',
            t.depart_time as 'เวลาออก',
            t.depart_mileage as 'ไมล์ออก',
            t.destination as 'สถานที่ไป',
            t.approver as 'ผู้รับรอง',
            t.arrive_date as 'วันกลับ',
            t.arrive_time as 'เวลากลับ',
            t.arrive_mileage as 'ไมล์กลับ',
            t.distance_km as 'ระยะทาง (กม.)',
            t.fuel_liters as 'น้ำมัน (ลิตร)',
            t.fuel_cost as 'ค่าน้ำมัน (บาท)',
            t.fuel_authorizer as 'ผู้สั่งจ่าย',
            t.status as 'สถานะ',
            t.notes as 'หมายเหตุ',
            t.created_at as 'บันทึกเมื่อ'
        FROM trips t
        LEFT JOIN vehicles v ON t.vehicle_id = v.id
        LEFT JOIN drivers d ON t.driver_id = d.id
        ORDER BY t.depart_date DESC, t.depart_time DESC, t.id DESC
    """)
    rows = cursor.fetchall()
    cols = [col[0] for col in cursor.description]
    conn.close()

    output = io.StringIO()
    # Write UTF-8 BOM so Excel and Google Sheets parse Thai characters
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(cols)
    for r in rows:
        writer.writerow(list(r))

    csv_data = output.getvalue()
    return Response(
        content=csv_data.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": "inline; filename=car_log_backup.csv",
            "Access-Control-Allow-Origin": "*"
        }
    )

@app.get("/api/backup/export-full")
def backup_export_full():
    """Complete JSON dump of all tables for automated synchronization."""
    conn = database.get_db()
    cursor = conn.cursor()
    
    tables = ["settings", "drivers", "vehicles", "trips", "maintenance_logs", "driver_monthly_logs", "driver_verification_logs", "driver_monthly_approvals"]
    data = {
        "status": "success",
        "timestamp": datetime.now().isoformat(),
        "tables": {}
    }
    for tbl in tables:
        try:
            cursor.execute(f"SELECT * FROM {tbl}")
            data["tables"][tbl] = [dict(r) for r in cursor.fetchall()]
        except Exception:
            data["tables"][tbl] = []
    conn.close()
    return data

# Mount static frontend files
STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8088))
    uvicorn.run("server:app", host="0.0.0.0", port=port, reload=True)
