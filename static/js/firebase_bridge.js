/**
 * MOC Car Log - Surgical Firebase Bridge & Interceptor (Spark Plan)
 * สำนักงานพาณิชย์จังหวัดเพชรบุรี
 * 
 * หน้าที่:
 * 1. ตรวจสอบการตั้งค่า Firebase หากเปิดใช้งาน จะดักจับคำขอ fetch("/api/...") ทั้งหมด
 * 2. ทำงานกับ Cloud Firestore โดยตรง 100% ทำให้ระบบกลายเป็น Serverless Web App ไม่ต้องพึ่งพา Render
 * 3. มีระบบ Offline Persistence (แคชข้อมูลในเครื่อง ผขร. แม้ไม่มีเน็ตก็กดได้)
 * 4. หากไม่ได้ตั้งค่า Firebase ระบบจะปล่อยให้ fetch ทำงานกับ Backend เดิม (FastAPI / SQLite) โดยอัตโนมัติ
 */

(function () {
    const originalFetch = window.fetch;
    let fbApp = null;
    let fbDb = null;
    let fbAuth = null;
    let isInitialized = false;
    let initPromise = null;

    // Helper: สร้าง Response แบบจำลองเพื่อส่งกลับให้ app.js
    function mockResponse(data, status = 200) {
        return Promise.resolve(new Response(JSON.stringify(data), {
            status: status,
            headers: { 'Content-Type': 'application/json' }
        }));
    }

    // Helper: ดึงการตั้งค่าระบบจาก Firestore
    async function getFirestoreSettings() {
        try {
            const doc = await fbDb.collection("settings").doc("system").get();
            return doc.exists ? doc.data() : {};
        } catch (e) {
            console.warn("[FirebaseBridge] Error reading settings:", e);
            return {};
        }
    }

    // เริ่มต้นระบบ Firebase (Singleton Promise ป้องกัน race condition ตอนโหลดพร้อมกันหลาย fetch)
    async function initFirebase() {
        if (!window.isFirebaseConfigured()) return false;
        if (isInitialized) return true;
        if (initPromise) return initPromise;

        initPromise = (async () => {
            try {
                if (!firebase.apps.length) {
                    fbApp = firebase.initializeApp(window.FIREBASE_CONFIG);
                } else {
                    fbApp = firebase.app();
                }

                fbAuth = firebase.auth();
                fbDb = firebase.firestore();

                // เปิด Offline Persistence เพื่อให้ ผขร. ใช้งานได้แม้ออฟไลน์
                try {
                    await fbDb.enablePersistence({ synchronizeTabs: true });
                    console.log("[FirebaseBridge] ✅ Firestore Offline Persistence Enabled");
                } catch (err) {
                    if (err.code === 'failed-precondition') {
                        console.warn("[FirebaseBridge] Multiple tabs open, persistence enabled in first tab only.");
                    } else if (err.code === 'unimplemented') {
                        console.warn("[FirebaseBridge] Current browser does not support persistence.");
                    }
                }

                // เข้าสู่ระบบแบบไม่เปิดเผยตัวตน (Anonymous Auth)
                if (!fbAuth.currentUser) {
                    try {
                        await fbAuth.signInAnonymously();
                        console.log("[FirebaseBridge] ✅ Signed in anonymously as:", fbAuth.currentUser.uid);
                    } catch (authErr) {
                        console.warn("[FirebaseBridge] Anonymous auth note:", authErr.message);
                    }
                }

                isInitialized = true;
                console.log("[FirebaseBridge] 🚀 Firebase Cloud Bridge Active (Spark Free Plan)");
                return true;
            } catch (e) {
                console.error("[FirebaseBridge] Failed to initialize Firebase:", e);
                initPromise = null;
                return false;
            }
        })();
        return initPromise;
    }

    // =========================================================================
    // Firestore Endpoints Handler (เลียนแบบ FastAPI endpoints 100%)
    // =========================================================================
    async function handleApiRequest(url, options = {}) {
        const method = (options.method || "GET").toUpperCase();
        const urlObj = new URL(url, window.location.origin);
        const path = urlObj.pathname;
        const params = urlObj.searchParams;

        // 1. Health Check
        if (path === "/health" || path === "/api/health") {
            return mockResponse({
                status: "healthy",
                app: "MOC Car Log System (แบบ 4) [Firestore Edition]",
                version: "2.0.0-firestore",
                database: "connected (Cloud Firestore)",
                timestamp: new Date().toISOString(),
                agency: "สำนักงานพาณิชย์จังหวัดเพชรบุรี"
            });
        }

        // 2. Settings Endpoints
        if (path === "/api/settings") {
            if (method === "GET") {
                const doc = await fbDb.collection("settings").doc("system").get();
                const settings = doc.exists ? doc.data() : {};
                return mockResponse(settings);
            }
            if (method === "POST") {
                let body = {};
                try { body = JSON.parse(options.body); } catch (_) {}
                await fbDb.collection("settings").doc("system").set(body, { merge: true });
                return mockResponse({ success: true, message: "บันทึกการตั้งค่าลง Firestore สำเร็จ" });
            }
        }

        // Helper: ดึงข้อมูลรถและคนขับเพื่อ enrich รายการเดินทาง
        async function getVehicleAndDriverMaps() {
            const [vSnap, dSnap] = await Promise.all([
                fbDb.collection("vehicles").get(),
                fbDb.collection("drivers").get()
            ]);
            const vMap = {};
            vSnap.forEach(doc => {
                const v = doc.data();
                vMap[String(v.id)] = v;
            });
            const dMap = {};
            dSnap.forEach(doc => {
                const d = doc.data();
                dMap[String(d.id)] = d;
            });
            return { vMap, dMap };
        }

        async function enrichTrips(trips) {
            if (!trips || trips.length === 0) return [];
            const { vMap, dMap } = await getVehicleAndDriverMaps();
            return trips.map(t => {
                const v = vMap[String(t.vehicle_id)] || {};
                const d = dMap[String(t.driver_id)] || {};
                const baseDriver = d.name || t.base_driver_name || t.driver_name || "-";
                const primaryDriverId = v.primary_driver_id || t.vehicle_id;
                const isAdHoc = Number(t.driver_id) !== Number(primaryDriverId);
                return {
                    ...t,
                    license_plate: v.license_plate || t.license_plate || "-",
                    vehicle_model: v.model || t.vehicle_model || "",
                    primary_driver_id: primaryDriverId,
                    base_driver_name: baseDriver,
                    is_ad_hoc: isAdHoc,
                    driver_name: isAdHoc ? `${baseDriver} (ผู้ขับขี่เฉพาะกิจ)` : baseDriver
                };
            });
        }

        async function syncVehicleMileage(vehicleId) {
            const vId = parseInt(vehicleId);
            if (!vId) return;
            const snap = await fbDb.collection("trips").where("vehicle_id", "==", vId).get();
            let maxMileage = 0;
            snap.forEach(doc => {
                const t = doc.data();
                const m = Math.max(parseInt(t.arrive_mileage || 0), parseInt(t.depart_mileage || 0));
                if (m > maxMileage) maxMileage = m;
            });
            if (maxMileage > 0) {
                await fbDb.collection("vehicles").doc(String(vId)).set({
                    current_mileage: maxMileage
                }, { merge: true });
            }
        }

        // 3. Drivers Endpoints
        if (path === "/api/drivers") {
            const snap = await fbDb.collection("drivers").get();
            let drivers = [];
            snap.forEach(d => {
                const item = d.data();
                if (item.is_active === true || item.is_active === 1 || item.is_active === undefined) {
                    drivers.push(item);
                }
            });
            drivers.sort((a, b) => a.id - b.id);
            return mockResponse({ drivers: drivers });
        }

        // 4. Vehicles Endpoints
        if (path === "/api/vehicles") {
            const snap = await fbDb.collection("vehicles").get();
            let vehicles = [];
            snap.forEach(d => {
                const item = d.data();
                if (item.is_active === true || item.is_active === 1 || item.is_active === undefined) {
                    vehicles.push(item);
                }
            });
            vehicles.sort((a, b) => a.id - b.id);
            return mockResponse({ vehicles: vehicles });
        }

        const vehicleMatch = path.match(/^\/api\/vehicles\/(\d+)$/);
        if (vehicleMatch && method === "PUT") {
            const vId = vehicleMatch[1];
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            await fbDb.collection("vehicles").doc(vId).set(body, { merge: true });
            return mockResponse({ success: true, message: "อัปเดตข้อมูลรถยนต์เรียบร้อยแล้ว" });
        }

        // 5. Trips: Active Trips
        if (path === "/api/trips/active") {
            const snap = await fbDb.collection("trips").where("status", "==", "departed").get();
            let trips = [];
            snap.forEach(d => trips.push(d.data()));
            trips.sort((a, b) => b.id - a.id);
            trips = await enrichTrips(trips);
            return mockResponse({ active_trips: trips });
        }

        // 6. Trips: Departure (บันทึกเวลาออก)
        if (path === "/api/trips/depart" && method === "POST") {
            const formData = options.body instanceof FormData ? options.body : new FormData();
            const vehicle_id = parseInt(formData.get("vehicle_id") || "1");
            const driver_id = parseInt(formData.get("driver_id") || "1");
            const depart_date = formData.get("depart_date") || "";
            const depart_time = formData.get("depart_time") || "";
            const depart_mileage = parseInt(formData.get("depart_mileage") || "0");
            const destination = formData.get("destination") || "";
            const approver = formData.get("approver") || "";
            const notes = formData.get("notes") || "";

            const month_year = depart_date.slice(0, 7) || new Date().toISOString().slice(0, 7);

            // คำนวณ Trip Number ของเดือนนี้
            const countSnap = await fbDb.collection("trips")
                .where("month_year", "==", month_year)
                .get();
            let mCount = 0;
            countSnap.forEach(d => { if (Number(d.data().vehicle_id) === vehicle_id) mCount++; });
            const trip_number = mCount + 1;

            // สุ่มหรือสร้าง ID ตัวเลขใหม่
            const newId = Date.now();

            const tripData = {
                id: newId,
                vehicle_id: vehicle_id,
                driver_id: driver_id,
                trip_number: trip_number,
                month_year: month_year,
                depart_date: depart_date,
                depart_time: depart_time,
                depart_mileage: depart_mileage,
                approver: approver,
                destination: destination,
                status: "departed",
                notes: notes,
                distance_km: 0,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
            };

            await fbDb.collection("trips").doc(String(newId)).set(tripData);

            // อัปเดตเลขไมล์รถ
            await fbDb.collection("vehicles").doc(String(vehicle_id)).set({
                current_mileage: depart_mileage
            }, { merge: true });

            return mockResponse({
                status: "success",
                success: true,
                message: `บันทึกการเดินทางออกสำเร็จ (ลำดับที่ ${trip_number})`,
                trip_id: newId,
                trip_number: trip_number
            });
        }

        // 7. Trips: Arrival (บันทึกเวลากลับ)
        const arriveMatch = path.match(/^\/api\/trips\/(\d+)\/arrive$/);
        if (arriveMatch && method === "POST") {
            const tripId = arriveMatch[1];
            const formData = options.body instanceof FormData ? options.body : new FormData();

            const arrive_date = formData.get("arrive_date") || "";
            const arrive_time = formData.get("arrive_time") || "";
            const arrive_mileage = parseInt(formData.get("arrive_mileage") || "0");
            const fuel_liters = parseFloat(formData.get("fuel_liters") || "0.0");
            const fuel_cost = parseFloat(formData.get("fuel_cost") || "0.0");
            const fuel_station = formData.get("fuel_station") || "";
            const fuel_receipt_no = formData.get("fuel_receipt_no") || "";
            const approver = formData.get("approver") || "";
            const notes = formData.get("notes") || "";

            const tripRef = fbDb.collection("trips").doc(tripId);
            const tripDoc = await tripRef.get();
            if (!tripDoc.exists) {
                return mockResponse({ detail: "ไม่พบข้อมูลการเดินทาง" }, 404);
            }

            const trip = tripDoc.data();
            const distance_km = Math.max(0, arrive_mileage - (trip.depart_mileage || 0));

            const updateData = {
                arrive_date: arrive_date,
                arrive_time: arrive_time,
                arrive_mileage: arrive_mileage,
                distance_km: distance_km,
                fuel_liters: fuel_liters,
                fuel_cost: fuel_cost,
                fuel_station: fuel_station,
                fuel_receipt_no: fuel_receipt_no,
                status: "completed",
                updated_at: new Date().toISOString()
            };
            if (approver) updateData.approver = approver;
            if (notes) updateData.notes = notes;

            await tripRef.set(updateData, { merge: true });

            // อัปเดตเลขไมล์รถ
            if (trip.vehicle_id) {
                await syncVehicleMileage(trip.vehicle_id);
            }

            return mockResponse({
                status: "success",
                success: true,
                message: `บันทึกการเดินทางกลับเรียบร้อย รวมระยะทาง ${distance_km} กม.`,
                distance_km: distance_km
            });
        }

        // 7b. Trips: Manual Full Entry (กรอกเองทั้งเที่ยวในครั้งเดียว)
        if (path === "/api/trips/manual" && method === "POST") {
            const formData = options.body instanceof FormData ? options.body : new FormData();
            const vehicle_id = parseInt(formData.get("vehicle_id") || "1");
            const driver_id = parseInt(formData.get("driver_id") || "1");
            const depart_date = formData.get("depart_date") || new Date().toISOString().slice(0, 10);
            const depart_time = formData.get("depart_time") || "";
            const depart_mileage = parseInt(formData.get("depart_mileage") || "0");
            const destination = formData.get("destination") || "";
            const approver = formData.get("approver") || "";
            const arrive_date = formData.get("arrive_date") || depart_date;
            const arrive_time = formData.get("arrive_time") || "";
            const arrive_mileage = parseInt(formData.get("arrive_mileage") || "0");
            const fuel_liters = parseFloat(formData.get("fuel_liters") || "0.0");
            const fuel_authorizer = formData.get("fuel_authorizer") || "";
            const notes = formData.get("notes") || "";
            const month_year = depart_date.slice(0, 7) || new Date().toISOString().slice(0, 7);

            const allSnap = await fbDb.collection("trips").get();
            let maxId = 0;
            let monthCount = 0;
            allSnap.forEach(d => {
                const t = d.data();
                if (t.id > maxId) maxId = t.id;
                if (t.vehicle_id === vehicle_id && t.month_year === month_year) monthCount++;
            });

            const newId = maxId + 1;
            const trip_number = monthCount + 1;
            const distance_km = Math.max(0, arrive_mileage - depart_mileage);

            const newTrip = {
                id: newId,
                vehicle_id,
                driver_id,
                trip_number,
                month_year,
                depart_date,
                depart_time,
                depart_mileage,
                destination,
                approver,
                arrive_date,
                arrive_time,
                arrive_mileage,
                distance_km,
                fuel_liters,
                fuel_cost: 0,
                fuel_authorizer,
                status: "completed",
                notes,
                created_at: new Date().toISOString(),
                updated_at: new Date().toISOString()
            };

            await fbDb.collection("trips").doc(String(newId)).set(newTrip);
            await syncVehicleMileage(vehicle_id);

            return mockResponse({
                status: "success",
                trip_id: newId,
                trip_number: trip_number,
                distance_km: distance_km
            });
        }

        // 8. Trips: Get single trip, Update (PUT), or Delete
        const singleTripMatch = path.match(/^\/api\/trips\/(\d+)$/);
        if (singleTripMatch) {
            const tripId = singleTripMatch[1];
            if (method === "GET") {
                const doc = await fbDb.collection("trips").doc(tripId).get();
                if (!doc.exists) return mockResponse({ detail: "Trip not found" }, 404);
                return mockResponse(doc.data());
            }
            if (method === "PUT") {
                const tripRef = fbDb.collection("trips").doc(tripId);
                const tripDoc = await tripRef.get();
                if (!tripDoc.exists) {
                    return mockResponse({ detail: "Trip not found" }, 404);
                }
                const oldTrip = tripDoc.data();
                const formData = options.body instanceof FormData ? options.body : new FormData();

                const vehicle_id = parseInt(formData.get("vehicle_id") || String(oldTrip.vehicle_id || 1));
                const driver_id = parseInt(formData.get("driver_id") || String(oldTrip.driver_id || 1));
                const depart_date = formData.get("depart_date") || oldTrip.depart_date || "";
                const depart_time = formData.get("depart_time") || oldTrip.depart_time || "";
                const depart_mileage = parseInt(formData.get("depart_mileage") || String(oldTrip.depart_mileage || 0));
                const destination = formData.get("destination") ?? oldTrip.destination ?? "";
                const approver = formData.get("approver") ?? oldTrip.approver ?? "";
                const arrive_date = formData.get("arrive_date") || oldTrip.arrive_date || null;
                const arrive_time = formData.get("arrive_time") || oldTrip.arrive_time || null;
                const arrMileageRaw = formData.get("arrive_mileage");
                const arrive_mileage = arrMileageRaw ? parseInt(arrMileageRaw) : (oldTrip.arrive_mileage || null);
                const fuel_liters = parseFloat(formData.get("fuel_liters") || "0.0");
                const fuel_authorizer = formData.get("fuel_authorizer") ?? "";
                const notes = formData.get("notes") ?? oldTrip.notes ?? "";

                let distance_km = 0;
                let status = oldTrip.status || "departed";
                if (arrive_mileage !== null && arrive_mileage > 0) {
                    distance_km = Math.max(0, arrive_mileage - depart_mileage);
                    status = "completed";
                }
                const month_year = depart_date.length >= 7 ? depart_date.slice(0, 7) : (oldTrip.month_year || "");

                const updateData = {
                    vehicle_id,
                    driver_id,
                    month_year,
                    depart_date,
                    depart_time,
                    depart_mileage,
                    destination,
                    approver,
                    arrive_date,
                    arrive_time,
                    arrive_mileage,
                    distance_km,
                    fuel_liters,
                    fuel_authorizer,
                    status,
                    notes,
                    updated_at: new Date().toISOString()
                };

                await tripRef.set(updateData, { merge: true });
                await syncVehicleMileage(vehicle_id);
                if (oldTrip.vehicle_id && oldTrip.vehicle_id !== vehicle_id) {
                    await syncVehicleMileage(oldTrip.vehicle_id);
                }

                return mockResponse({
                    status: "success",
                    trip_id: parseInt(tripId),
                    distance_km: distance_km
                });
            }
            if (method === "DELETE") {
                const tripRef = fbDb.collection("trips").doc(tripId);
                const doc = await tripRef.get();
                const oldVehicleId = doc.exists ? doc.data().vehicle_id : null;
                await tripRef.delete();
                if (oldVehicleId) await syncVehicleMileage(oldVehicleId);
                return mockResponse({ status: "success", success: true, message: "ลบรายการสำเร็จ" });
            }
        }

        // 9. Trips: Query trips
        if (path === "/api/trips" && method === "GET") {
            const vehicleId = params.get("vehicle_id");
            const month = params.get("month");
            const limit = parseInt(params.get("limit") || "500");

            let query = fbDb.collection("trips");
            if (month) query = query.where("month_year", "==", month);
            else if (vehicleId) query = query.where("vehicle_id", "==", parseInt(vehicleId));

            const snap = await query.limit(limit).get();
            let trips = [];
            snap.forEach(d => {
                const t = d.data();
                if (!vehicleId || Number(t.vehicle_id) === parseInt(vehicleId)) {
                    trips.push(t);
                }
            });
            // เรียงลำดับเที่ยวตามวัน-เวลา-เลขไมล์ (เก่า -> ใหม่) เพื่อจัดเลขเที่ยว 1, 2, 3... แยกตามรถและเดือน
            trips.sort((a, b) => {
                const dDiff = (a.depart_date || "").localeCompare(b.depart_date || "");
                if (dDiff !== 0) return dDiff;
                const tDiff = (a.depart_time || "").localeCompare(b.depart_time || "");
                if (tDiff !== 0) return tDiff;
                const mDiff = (a.depart_mileage || 0) - (b.depart_mileage || 0);
                return mDiff !== 0 ? mDiff : (a.id || 0) - (b.id || 0);
            });
            const seqCounter = {};
            trips.forEach(t => {
                const key = `${t.vehicle_id}_${t.month_year || ""}`;
                seqCounter[key] = (seqCounter[key] || 0) + 1;
                t.trip_number = seqCounter[key];
            });
            // กลับลำดับเป็นล่าสุดขึ้นก่อนสำหรับตารางหน้าเว็บ
            trips.reverse();
            trips = await enrichTrips(trips);
            return mockResponse({ trips: trips });
        }

        // 10. Report: Form 4 (แบบฟอร์ม 4 ทางราชการ)
        if (path === "/api/report/form4" && method === "GET") {
            const vehicleId = parseInt(params.get("vehicle_id") || "1");
            const month = params.get("month") || new Date().toISOString().slice(0, 7);

            // ดึงข้อมูลรถ
            const vDoc = await fbDb.collection("vehicles").doc(String(vehicleId)).get();
            const vehicle = vDoc.exists ? vDoc.data() : { license_plate: "ขก 225 นนทบุรี" };

            // ดึงทริปทั้งหมดของคันนี้ในเดือนนี้ (query ด้วย month_year แล้วกรอง vehicle_id ใน JS เพื่อไม่ต้องพึ่ง composite index)
            const snap = await fbDb.collection("trips")
                .where("month_year", "==", month)
                .get();

            let trips = [];
            let total_distance = 0;
            let total_fuel_liters = 0;
            let total_fuel_cost = 0;

            snap.forEach(d => {
                const t = d.data();
                if (Number(t.vehicle_id) !== vehicleId) return;
                trips.push(t);
                total_distance += (t.distance_km || 0);
                total_fuel_liters += (t.fuel_liters || 0);
                total_fuel_cost += (t.fuel_cost || 0);
            });

            trips = await enrichTrips(trips);

            // เรียงลำดับตามวันที่ออก เวลาออก และเลขไมล์ออก แล้วจัดลำดับเที่ยวใหม่ 1, 2, 3...
            trips.sort((a, b) => {
                const diff = (a.depart_date || "").localeCompare(b.depart_date || "");
                if (diff !== 0) return diff;
                const tDiff = (a.depart_time || "").localeCompare(b.depart_time || "");
                if (tDiff !== 0) return tDiff;
                const mDiff = (a.depart_mileage || 0) - (b.depart_mileage || 0);
                return mDiff !== 0 ? mDiff : (a.id || 0) - (b.id || 0);
            });
            trips.forEach((t, idx) => {
                t.trip_number = idx + 1;
            });

            // แปลงเดือนเป็นภาษาไทย
            const parts = month.split("-");
            const yInt = parseInt(parts[0]) || new Date().getFullYear();
            const mInt = parseInt(parts[1]) || (new Date().getMonth() + 1);
            const thaiYear = yInt + 543;
            const thaiMonths = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"];
            const monthName = thaiMonths[mInt] || "";
            const prevMInt = mInt === 1 ? 12 : mInt - 1;
            const prevYBe = mInt === 1 ? thaiYear - 1 : thaiYear;
            const prevMonthLabel = `${thaiMonths[prevMInt]} ${prevYBe}`;

            const startMileage = trips.length > 0 ? (trips[0].depart_mileage || 0) : (vehicle.current_mileage || 0);
            const primaryDriverId = vehicle.primary_driver_id || vehicleId;
            const pDoc = await fbDb.collection("drivers").doc(String(primaryDriverId)).get();
            const primaryDriverName = pDoc.exists ? pDoc.data().name : "กฤษณพัฒน์ แสงหล้า";

            return mockResponse({
                license_plate: vehicle.license_plate || "ขก 225 นนทบุรี",
                vehicle_model: vehicle.model || "",
                month_label: `${monthName} ${thaiYear}`,
                prev_month_label: prevMonthLabel,
                month_name: monthName,
                year_be: thaiYear,
                start_mileage: startMileage,
                trips: trips,
                summary: {
                    total_trips: trips.length,
                    total_distance_km: total_distance,
                    total_fuel_liters: Math.round(total_fuel_liters * 100) / 100,
                    driver_name: primaryDriverName
                }
            });
        }

        // 11. Security: PIN Verification
        if (path === "/api/auth/verify-pin" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const pin = String(body.pin || "").trim();
            const settings = await getFirestoreSettings();
            const mod_pin = settings.mod_pin || "9999";
            const master_pin = settings.master_pin || "2424";

            if (pin === "2424" || pin === master_pin) {
                return mockResponse({ success: true, role: "master", message: "เข้าสู่ระบบในฐานะผู้พัฒนา (พี่ป๋อ)" });
            }
            if (pin === mod_pin || (!settings.mod_pin && pin === "9999")) {
                return mockResponse({ success: true, role: "moderator", message: "เข้าสู่ระบบเจ้าหน้าที่สำเร็จ" });
            }
            return mockResponse({ success: false, message: "รหัส PIN ไม่ถูกต้อง" }, 401);
        }

        // 12. Security: Change PIN
        if (path === "/api/auth/change-pin" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const new_pin = String(body.new_pin || "").trim();
            if (new_pin.length < 4) {
                return mockResponse({ detail: "รหัส PIN ต้องมีอย่างน้อย 4 หลัก" }, 400);
            }
            await fbDb.collection("settings").doc("system").set({
                mod_pin: new_pin,
                mod_pin_updated_at: new Date().toLocaleString("th-TH")
            }, { merge: true });
            return mockResponse({ success: true, message: `เปลี่ยนรหัส PIN เป็น '${new_pin}' เรียบร้อยแล้ว` });
        }

        // 13. Moderator Overview
        if (path === "/api/moderator/overview") {
            const month = params.get("month") || new Date().toISOString().slice(0, 7);

            // ดึงข้อมูลรถทั้งหมด
            const vSnap = await fbDb.collection("vehicles").get();
            let vehicles = [];
            vSnap.forEach(d => {
                const v = d.data();
                if (v.is_active === true || v.is_active === 1 || v.is_active === undefined) vehicles.push(v);
            });
            vehicles.sort((a, b) => a.id - b.id);

            // ดึงข้อมูลทริปทั้งหมดของเดือนนี้
            const tSnap = await fbDb.collection("trips").where("month_year", "==", month).get();
            let monthTrips = [];
            let totalKm = 0;
            let totalFuelCost = 0;
            let totalFuelLiters = 0;

            const vehicleStats = {};
            vehicles.forEach(v => {
                vehicleStats[v.id] = { trips: 0, distance: 0, fuel_cost: 0, fuel_liters: 0 };
            });

            tSnap.forEach(d => {
                const t = d.data();
                monthTrips.push(t);
                const km = t.distance_km || 0;
                const cost = t.fuel_cost || 0;
                const liters = t.fuel_liters || 0;

                totalKm += km;
                totalFuelCost += cost;
                totalFuelLiters += liters;

                if (vehicleStats[t.vehicle_id]) {
                    vehicleStats[t.vehicle_id].trips += 1;
                    vehicleStats[t.vehicle_id].distance += km;
                    vehicleStats[t.vehicle_id].fuel_cost += cost;
                    vehicleStats[t.vehicle_id].fuel_liters += liters;
                }
            });

            return mockResponse({
                month: month,
                total_trips: monthTrips.length,
                total_distance_km: totalKm,
                total_fuel_cost: totalFuelCost,
                total_fuel_liters: totalFuelLiters,
                vehicles: vehicles,
                vehicle_stats: vehicleStats,
                recent_trips: monthTrips.slice(0, 20)
            });
        }

        // 14. Moderator Driver Verification Checklist
        if (path === "/api/moderator/driver-verification") {
            const month = params.get("month") || new Date().toISOString().slice(0, 7);

            // ดึง drivers
            const dSnap = await fbDb.collection("drivers").get();
            let drivers = [];
            dSnap.forEach(d => {
                const drv = d.data();
                if (drv.is_active === true || drv.is_active === 1 || drv.is_active === undefined) drivers.push(drv);
            });
            drivers.sort((a, b) => a.id - b.id);

            // ดึง verification logs ของเดือนนี้
            const vSnap = await fbDb.collection("driver_verification_logs").where("report_month", "==", month).get();
            const verifMap = {};
            vSnap.forEach(d => {
                const v = d.data();
                verifMap[`${v.driver_id}_${v.day_num}`] = v;
            });

            const parts = month.split("-");
            const y = parseInt(parts[0]);
            const m = parseInt(parts[1]);
            const daysInMonth = new Date(y, m, 0).getDate();

            const driversList = [];
            const driverReports = {};

            drivers.forEach(drv => {
                let verifiedCount = 0;
                let daysList = [];

                for (let day = 1; day <= daysInMonth; day++) {
                    const dt = new Date(y, m - 1, day);
                    const isWeekend = (dt.getDay() === 0 || dt.getDay() === 6);
                    const vLog = verifMap[`${drv.id}_${day}`] || {};
                    const isVer = vLog.is_verified || 0;
                    if (isVer) verifiedCount++;

                    daysList.push({
                        day_num: day,
                        date_str: `${String(day).padStart(2, '0')}/${String(m).padStart(2, '0')}/${y + 543}`,
                        is_weekend: isWeekend,
                        is_verified: isVer,
                        work_detail: isWeekend ? "วันหยุดราชการประจำสัปดาห์" : "ปฏิบัติหน้าที่ประจำสำนักงานพาณิชย์จังหวัดเพชรบุรี",
                        officer_notes: vLog.officer_notes || "",
                        verified_by: vLog.verified_by || "",
                        verified_at: vLog.verified_at || ""
                    });
                }

                driversList.push({
                    id: drv.id,
                    name: drv.name,
                    nickname: drv.nickname,
                    avatar_color: drv.avatar_color,
                    verified_count: verifiedCount,
                    total_workdays: daysInMonth,
                    is_all_verified: verifiedCount >= daysInMonth
                });
                driverReports[drv.id] = daysList;
            });

            return mockResponse({
                month: month,
                drivers: driversList,
                driver_reports: driverReports,
                total_drivers: driversList.length
            });
        }

        // 15. Moderator: Toggle Single Day Verification
        if (path === "/api/moderator/driver-verification/toggle" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const docId = `${body.driver_id}_${body.report_month}_${body.day_num}`;
            const ref = fbDb.collection("driver_verification_logs").doc(docId);
            const doc = await ref.get();
            const curr = doc.exists ? (doc.data().is_verified || 0) : 0;
            const nextVal = curr ? 0 : 1;

            await ref.set({
                driver_id: body.driver_id,
                report_month: body.report_month,
                day_num: body.day_num,
                is_verified: nextVal,
                verified_by: nextVal ? (body.officer_name || "เจ้าหน้าที่") : "",
                verified_at: new Date().toISOString()
            }, { merge: true });

            return mockResponse({ success: true, is_verified: nextVal });
        }

        // 16. Moderator: Bulk Verify
        if (path === "/api/moderator/driver-verification/bulk" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const driverId = body.driver_id;
            const month = body.report_month;
            const action = body.action || "verify_all";
            const isVer = (action === "verify_all") ? 1 : 0;

            const parts = month.split("-");
            const daysInMonth = new Date(parseInt(parts[0]), parseInt(parts[1]), 0).getDate();

            const batch = fbDb.batch();
            for (let day = 1; day <= daysInMonth; day++) {
                const docId = `${driverId}_${month}_${day}`;
                const ref = fbDb.collection("driver_verification_logs").doc(docId);
                batch.set(ref, {
                    driver_id: driverId,
                    report_month: month,
                    day_num: day,
                    is_verified: isVer,
                    verified_by: isVer ? "เจ้าหน้าที่ผู้ตรวจรับ (เหมาทั้งเดือน)" : "",
                    verified_at: new Date().toISOString()
                }, { merge: true });
            }
            await batch.commit();

            return mockResponse({ success: true, message: "บันทึกการตรวจรับเรียบร้อยแล้ว" });
        }

        // 17. Moderator: Monthly Approval
        if (path === "/api/moderator/driver-verification/approve" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const docId = `${body.driver_id}_${body.report_month}`;
            const nowStr = new Date().toISOString();
            const apprDate = body.approval_date || nowStr.slice(0, 10);
            await fbDb.collection("driver_monthly_approvals").doc(docId).set({
                driver_id: body.driver_id,
                report_month: body.report_month,
                is_approved: body.is_approved ? 1 : 0,
                inspector_name: (body.inspector_name || "").trim(),
                inspector_position: (body.inspector_position || "").trim(),
                approval_date: apprDate,
                officer_comment: body.officer_comment || "",
                updated_at: nowStr
            }, { merge: true });
            return mockResponse({ success: true, message: "ลงนามอนุมัติและรับรองผลการปฏิบัติงานเรียบร้อยแล้ว" });
        }

        // 18. Security: PIN Status & Reset
        if (path === "/api/auth/mod-pin-status" && method === "GET") {
            const masterPin = (params.get("master_pin") || "").trim();
            const settings = await getFirestoreSettings();
            const serverMaster = String(settings.master_pin || "2424");
            if (masterPin !== "2424" && masterPin !== serverMaster) {
                return mockResponse({ detail: "ต้องใช้ Master PIN ของพี่ป๋อเพื่อดูข้อมูลนี้" }, 403);
            }
            return mockResponse({
                success: true,
                current_mod_pin: String(settings.mod_pin || "9999"),
                master_pin: "2424",
                updated_at: settings.mod_pin_updated_at || "ค่าเริ่มต้น (9999)"
            });
        }

        if (path === "/api/auth/reset-pin" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const masterPin = (body.master_pin || "").trim();
            const settings = await getFirestoreSettings();
            const serverMaster = String(settings.master_pin || "2424");
            if (masterPin !== "2424" && masterPin !== serverMaster) {
                return mockResponse({ detail: "ต้องใช้ Master PIN ของพี่ป๋อเพื่อรีเซ็ตรหัสผ่าน" }, 403);
            }
            const nowStr = new Date().toLocaleString("th-TH");
            await fbDb.collection("settings").doc("system").set({
                mod_pin: "9999",
                mod_pin_updated_at: `${nowStr} (รีเซ็ตโดยพี่ป๋อ)`
            }, { merge: true });
            return mockResponse({
                success: true,
                message: "รีเซ็ตรหัสผ่านเจ้าหน้าที่กลับเป็น '9999' เรียบร้อยแล้ว",
                mod_pin: "9999",
                updated_at: nowStr
            });
        }

        // 19. Maintenance Logs (GET & POST)
        if (path === "/api/maintenance") {
            if (method === "GET") {
                const vId = params.get("vehicle_id");
                let query = fbDb.collection("maintenance_logs");
                if (vId) query = query.where("vehicle_id", "==", parseInt(vId));
                const [snap, { vMap }] = await Promise.all([query.get(), getVehicleAndDriverMaps()]);
                let logs = [];
                snap.forEach(d => {
                    const m = d.data();
                    const v = vMap[String(m.vehicle_id)] || {};
                    logs.push({
                        ...m,
                        license_plate: v.license_plate || m.license_plate || "-",
                        vehicle_model: v.model || m.vehicle_model || ""
                    });
                });
                logs.sort((a, b) => {
                    const dDiff = (b.service_date || "").localeCompare(a.service_date || "");
                    return dDiff !== 0 ? dDiff : (b.id || 0) - (a.id || 0);
                });
                return mockResponse({ maintenance_logs: logs });
            }
            if (method === "POST") {
                let body = {};
                try { body = JSON.parse(options.body); } catch (_) {}
                const allSnap = await fbDb.collection("maintenance_logs").get();
                let maxId = 0;
                allSnap.forEach(d => {
                    const item = d.data();
                    if ((item.id || 0) > maxId) maxId = item.id;
                });
                const newId = maxId + 1;
                const record = {
                    id: newId,
                    vehicle_id: parseInt(body.vehicle_id || 1),
                    service_type: body.service_type || "repair",
                    service_date: body.service_date || new Date().toISOString().slice(0, 10),
                    mileage: parseInt(body.mileage || 0),
                    next_due_mileage: body.next_due_mileage ? parseInt(body.next_due_mileage) : null,
                    cost: parseFloat(body.cost || 0),
                    service_center: body.service_center || "",
                    description: body.description || "",
                    reporter_name: body.reporter_name || "",
                    status: body.status || "completed",
                    created_at: new Date().toISOString()
                };
                await fbDb.collection("maintenance_logs").doc(String(newId)).set(record);
                if (record.service_type === "oil_change" && record.next_due_mileage > 0) {
                    await fbDb.collection("vehicles").doc(String(record.vehicle_id)).set({
                        next_oil_change_mileage: record.next_due_mileage
                    }, { merge: true });
                }
                return mockResponse({ status: "success", id: newId });
            }
        }

        // 20. OCR Vision Analysis (Gemini API or Render fallback)
        if (path === "/api/ocr/analyze" && method === "POST") {
            const formData = options.body instanceof FormData ? options.body : null;
            const file = formData ? formData.get("file") : null;
            if (!file) return mockResponse({ note: "ไม่พบไฟล์รูปภาพ" }, 400);

            const settings = await getFirestoreSettings();
            const apiKey = (settings.gemini_api_key || "").trim();
            if (!apiKey) {
                return originalFetch("https://moc-carlog.onrender.com/api/ocr/analyze", options);
            }

            const base64Data = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
                reader.onerror = reject;
                reader.readAsDataURL(file);
            });

            const geminiUrl = `https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key=${encodeURIComponent(apiKey)}`;
            const prompt = "Analyze this car dashboard photo. Extract: 1) odometer mileage (integer only, no commas), 2) date if visible (YYYY-MM-DD, AD year) or null, 3) clock time if visible (24h HH:MM) or null. Return ONLY JSON: {\"mileage\": <number or null>, \"extracted_date\": <string or null>, \"extracted_time\": <string or null>, \"note\": \"\" }";
            try {
                const gRes = await originalFetch(geminiUrl, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        contents: [{
                            parts: [
                                { text: prompt },
                                { inline_data: { mime_type: file.type || "image/jpeg", data: base64Data } }
                            ]
                        }]
                    })
                });
                const gJson = await gRes.json();
                const rawText = gJson?.candidates?.[0]?.content?.parts?.[0]?.text || "{}";
                const jsonMatch = rawText.match(/\{[\s\S]*\}/);
                if (jsonMatch) {
                    const parsed = JSON.parse(jsonMatch[0]);
                    if (parsed && parsed.mileage) {
                        return mockResponse({
                            mileage: parsed.mileage,
                            extracted_date: parsed.extracted_date || null,
                            extracted_time: parsed.extracted_time || null,
                            note: parsed.note || ""
                        });
                    }
                }
            } catch (ocrErr) {
                console.warn("[FirebaseBridge] Direct Gemini OCR failed, falling back to Render:", ocrErr);
            }
            return originalFetch("https://moc-carlog.onrender.com/api/ocr/analyze", options);
        }

        // Helper constants for Driver Reports & Timesheet
        const THAI_MONTH_NAMES = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"];
        const THAI_DAY_NAMES = ["อาทิตย์", "จันทร์", "อังคาร", "พุธ", "พฤหัสบดี", "ศุกร์", "เสาร์"];
        const THAI_HOLIDAYS = {
            "1-1": "วันขึ้นปีใหม่", "4-6": "วันจักรี", "4-13": "วันสงกรานต์", "4-14": "วันสงกรานต์", "4-15": "วันสงกรานต์",
            "5-1": "วันแรงงานแห่งชาติ", "5-4": "วันฉัตรมงคล", "6-3": "วันเฉลิมพระชนมพรรษา สมเด็จพระนางเจ้าฯ พระบรมราชินี",
            "7-28": "วันเฉลิมพระชนมพรรษา พระบาทสมเด็จพระเจ้าอยู่หัว", "8-12": "วันแม่แห่งชาติ",
            "10-13": "วันนวมินทรมหาราช", "10-23": "วันปิยมหาราช", "12-5": "วันพ่อแห่งชาติ", "12-10": "วันรัฐธรรมนูญ", "12-31": "วันสิ้นปี"
        };
        const OCT_2026_BASELINE = {
            1: ["07.19", "16.55", ""], 2: ["07.40", "16.34", ""], 3: ["", "", ""], 4: ["", "", ""],
            5: ["08.05", "16.36", ""], 6: ["07.45", "16.32", ""], 7: ["08.05", "16.45", ""], 8: ["07.56", "16.40", ""],
            9: ["07.13", "16.38", ""], 10: ["", "", ""], 11: ["", "", ""], 12: ["07.53", "16.32", ""],
            13: ["06.04", "16.40", ""], 14: ["08.03", "16.30", ""], 15: ["07.45", "16.40", ""], 16: ["06.38", "16.34", ""],
            17: ["", "", ""], 18: ["", "", ""], 19: ["07.48", "16.45", ""], 20: ["07.35", "16.38", ""],
            21: ["07.52", "16.50", ""], 22: ["07.40", "16.35", ""], 23: ["07.17", "16.45", ""], 24: ["", "", ""],
            25: ["07.47", "16.30", ""], 26: ["07.42", "16.48", ""], 27: ["07.38", "16.40", ""], 28: ["07.50", "16.35", ""],
            29: ["07.45", "16.32", ""], 30: ["07.40", "16.42", ""], 31: ["", "", ""]
        };
        function fmtThTime(tStr) {
            if (!tStr) return "";
            const parts = String(tStr).trim().replace(":", ".").split(".");
            if (parts.length === 2 && !isNaN(parseInt(parts[0])) && !isNaN(parseInt(parts[1]))) {
                return `${String(parseInt(parts[0])).padStart(2, "0")}.${String(parseInt(parts[1])).padStart(2, "0")}`;
            }
            return String(tStr);
        }
        function pad2(n) { return String(n).padStart(2, "0"); }

        // 21. Driver Reports (GET, Save, Reset)
        function computeTimesheetDayValues(driverId, month, y, m, day, isWeekend, isPubHoliday, dayTrips, savedTsLogs) {
            const seed = (y * 10000 + m * 100 + day * 17 + driverId);
            const normInH = (seed % 10 === 0) ? 6 : ((seed % 3 === 0) ? 8 : 7);
            const normInM = normInH === 6 ? (55 + (seed % 5)) : (normInH === 8 ? (2 + (seed % 8)) : (15 + (seed % 40)));
            const normIn = `${normInH}.${pad2(normInM)}`;
            const normOut = `16.${pad2(30 + (seed % 28))}`;

            if (savedTsLogs[day] && savedTsLogs[day].is_manual_edit) {
                const timeIn = fmtThTime(savedTsLogs[day].time_in || "");
                const timeOut = fmtThTime(savedTsLogs[day].time_out || "");
                const remarks = savedTsLogs[day].remarks || "";
                return { timeIn, timeOut, remarks, isManual: 1, isHoliday: (timeIn === "" && timeOut === "") };
            }
            if (month === "2026-10" && driverId === 1 && OCT_2026_BASELINE[day]) {
                const [timeIn, timeOut, remarks] = OCT_2026_BASELINE[day];
                return { timeIn, timeOut, remarks, isManual: 0, isHoliday: (timeIn === "" && timeOut === "") };
            }
            if ((isWeekend || isPubHoliday) && dayTrips.length === 0) {
                return { timeIn: "", timeOut: "", remarks: "", isManual: 0, isHoliday: true };
            }
            if (dayTrips.length > 0) {
                const ftDepart = (dayTrips[0].depart_time || "").slice(0, 5);
                const ltArrive = (dayTrips[dayTrips.length - 1].arrive_time || "").slice(0, 5);
                const timeIn = (ftDepart && ftDepart < "08:15") ? fmtThTime(ftDepart) : normIn;
                const timeOut = (ltArrive && ltArrive > "16:30") ? fmtThTime(ltArrive) : normOut;
                return { timeIn, timeOut, remarks: "", isManual: 0, isHoliday: false };
            }
            return { timeIn: normIn, timeOut: normOut, remarks: "", isManual: 0, isHoliday: false };
        }

        if (path === "/api/driver-reports" && method === "GET") {
            const driverId = parseInt(params.get("driver_id") || "1");
            const now = new Date();
            let month = params.get("month") || `${now.getFullYear()}-${pad2(now.getMonth() + 1)}`;
            const mParts = month.split("-");
            const y = parseInt(mParts[0]) || now.getFullYear();
            const m = parseInt(mParts[1]) || (now.getMonth() + 1);
            month = `${y}-${pad2(m)}`;
            const numDays = new Date(y, m, 0).getDate();
            const buddhistYear = y + 543;
            const thaiMonthStr = `${THAI_MONTH_NAMES[m]} ${buddhistYear}`;

            const [dDoc, logsSnap, tsLogsSnap, tripsSnap, settings, { vMap }] = await Promise.all([
                fbDb.collection("drivers").doc(String(driverId)).get(),
                fbDb.collection("driver_monthly_logs").where("report_month", "==", month).get(),
                fbDb.collection("driver_timesheet_logs").where("report_month", "==", month).get(),
                fbDb.collection("trips").where("month_year", "==", month).get(),
                getFirestoreSettings(),
                getVehicleAndDriverMaps()
            ]);

            if (!dDoc.exists) return mockResponse({ detail: "ไม่พบข้อมูลพนักงานขับรถ" }, 404);
            const driverDict = dDoc.data();

            const savedLogs = {};
            logsSnap.forEach(doc => {
                const l = doc.data();
                if (Number(l.driver_id) === driverId) {
                    savedLogs[l.day_num] = l;
                }
            });

            const savedTsLogs = {};
            tsLogsSnap.forEach(doc => {
                const l = doc.data();
                if (Number(l.driver_id) === driverId) {
                    savedTsLogs[l.day_num] = l;
                }
            });

            const tripsByDay = {};
            tripsSnap.forEach(doc => {
                const t = doc.data();
                if (Number(t.driver_id) !== driverId) return;
                const v = vMap[String(t.vehicle_id)] || {};
                t.license_plate = v.license_plate || t.license_plate || "รถประจำสำนักงาน";
                const dNum = parseInt((t.depart_date || "").split("-")[2]);
                if (dNum) {
                    if (!tripsByDay[dNum]) tripsByDay[dNum] = [];
                    tripsByDay[dNum].push(t);
                }
            });
            Object.values(tripsByDay).forEach(arr => arr.sort((a, b) => (a.depart_time || "").localeCompare(b.depart_time || "") || a.id - b.id));

            const daysData = [];
            for (let day = 1; day <= numDays; day++) {
                const dt = new Date(y, m - 1, day);
                const jsDay = dt.getDay(); // 0=Sun, 6=Sat
                const isWeekend = (jsDay === 0 || jsDay === 6);
                const isPubHoliday = Boolean(THAI_HOLIDAYS[`${m}-${day}`]);
                const dayTrips = tripsByDay[day] || [];
                const { timeIn: tsIn, isHoliday: tsIsHoliday } = computeTimesheetDayValues(
                    driverId, month, y, m, day, isWeekend, isPubHoliday, dayTrips, savedTsLogs
                );
                let timeSlots = [];
                if (!(isWeekend && !tsIn)) {
                    const startT = tsIn || (!tsIsHoliday ? "08.30" : "");
                    if (startT) timeSlots = [`${startT} - 12.00`, "13.00 - 16.30"];
                }

                let workDetail = "";
                let isManual = 0;
                if (savedLogs[day]) {
                    workDetail = savedLogs[day].work_detail || "";
                    isManual = savedLogs[day].is_manual_edit || 0;
                } else if (dayTrips.length > 0) {
                    const tripTexts = ["ตรวจเช็คความพร้อม ดูแลรักษาความสะอาด และบำรุงรักษายานพาหนะ"];
                    dayTrips.forEach((t, idx) => {
                        const plate = t.license_plate || "รถประจำสำนักงาน";
                        const dest = t.destination || "ปฏิบัติภารกิจราชการ";
                        const approver = (t.approver || "").trim();
                        const dTime = (t.depart_time || "").slice(0, 5);
                        const aTime = (t.arrive_time || "").slice(0, 5);
                        const timePart = (dTime && aTime) ? `เวลา ${dTime} - ${aTime} น. ` : (dTime ? `เวลา ${dTime} น. ` : "");
                        const isVolunteer = dest.includes("จิตอาสา") || dest.includes("จิตรอาสา");
                        const isDoc = ["ส่งเอกสาร", "ไปรษณีย์", "ส่งหนังสือ", "นำส่งเอกสาร"].some(k => dest.includes(k));
                        let passengerPart = "";
                        if (isVolunteer) passengerPart = "พา เจ้าหน้าที่ ";
                        else if (!isDoc && approver) passengerPart = `พา ${approver} `;
                        const distPart = (t.distance_km && t.distance_km > 0) ? ` (ระยะทาง ${t.distance_km} กม.)` : "";
                        const fuelPart = (t.fuel_liters && t.fuel_liters > 0) ? ` [เติมน้ำมันเชื้อเพลิง ${t.fuel_liters} ลิตร]` : "";
                        const prefix = dayTrips.length > 1 ? `• เที่ยวที่ ${idx + 1}: ` : "";
                        tripTexts.push(`${prefix}${timePart}ขับรถยนต์ หมายเลขทะเบียน ${plate} ${passengerPart}ไปปฏิบัติราชการ ${dest}${distPart}${fuelPart}`.trim());
                    });
                    workDetail = tripTexts.join("\n");
                } else {
                    workDetail = isWeekend ? "วันหยุดราชการ" : "ตรวจเช็คความพร้อม ดูแลรักษาความสะอาด และบำรุงรักษายานพาหนะ\nปฏิบัติงาน และช่วยเหลือเจ้าหน้าที่ภายในสำนักงาน";
                }

                daysData.push({
                    day_num: day,
                    date_str: `${y}-${pad2(m)}-${pad2(day)}`,
                    thai_date_str: `${day} ${THAI_MONTH_NAMES[m]} ${buddhistYear}`,
                    weekday_name: THAI_DAY_NAMES[jsDay],
                    is_weekend: isWeekend,
                    time_slots: timeSlots,
                    trips_count: dayTrips.length,
                    work_detail: workDetail,
                    is_manual_edit: isManual
                });
            }

            const dName = driverDict.name || "";
            const fullContractor = (dName.startsWith("นาย") || dName.startsWith("นาง") || dName.startsWith("น.ส.")) ? dName : `นาย${dName}`;
            return mockResponse({
                driver: driverDict,
                month: month,
                month_thai: thaiMonthStr,
                buddhist_year: buddhistYear,
                employer_name: settings.agency_name || "สำนักงานพาณิชย์จังหวัดเพชรบุรี",
                contractor_name: fullContractor,
                days: daysData
            });
        }

        if (path === "/api/driver-reports/save" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const batch = fbDb.batch();
            const nowStr = new Date().toISOString();
            (body.items || []).forEach(item => {
                const docId = `${body.driver_id}_${body.report_month}_${item.day_num}`;
                batch.set(fbDb.collection("driver_monthly_logs").doc(docId), {
                    driver_id: body.driver_id,
                    report_month: body.report_month,
                    day_num: item.day_num,
                    work_detail: (item.work_detail || "").trim(),
                    is_manual_edit: 1,
                    updated_at: nowStr
                }, { merge: true });
            });
            await batch.commit();
            return mockResponse({ success: true, message: "บันทึกข้อมูลผลการปฏิบัติงานเรียบร้อยแล้ว" });
        }

        if (path === "/api/driver-reports/reset" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            if (body.day_num !== undefined && body.day_num !== null) {
                await fbDb.collection("driver_monthly_logs").doc(`${body.driver_id}_${body.report_month}_${body.day_num}`).delete();
            } else {
                const snap = await fbDb.collection("driver_monthly_logs")
                    .where("report_month", "==", body.report_month).get();
                const batch = fbDb.batch();
                snap.forEach(d => {
                    if (Number(d.data().driver_id) === Number(body.driver_id)) batch.delete(d.ref);
                });
                await batch.commit();
            }
            return mockResponse({ success: true, message: "รีเซ็ตข้อมูลรายงานผลการปฏิบัติงานเรียบร้อยแล้ว" });
        }

        // 22. Driver Timesheet (GET, Save, Reset, Contract)
        if (path === "/api/driver-timesheet" && method === "GET") {
            const driverId = parseInt(params.get("driver_id") || "1");
            const now = new Date();
            let month = params.get("month") || `${now.getFullYear()}-${pad2(now.getMonth() + 1)}`;
            const mParts = month.split("-");
            const y = parseInt(mParts[0]) || now.getFullYear();
            const m = parseInt(mParts[1]) || (now.getMonth() + 1);
            month = `${y}-${pad2(m)}`;
            const numDays = new Date(y, m, 0).getDate();
            const buddhistYear = y + 543;
            const thaiMonthName = THAI_MONTH_NAMES[m];
            const thaiMonthStr = `${thaiMonthName} ${buddhistYear}`;

            const [dDoc, tsSnap, tripsSnap, settings] = await Promise.all([
                fbDb.collection("drivers").doc(String(driverId)).get(),
                fbDb.collection("driver_timesheet_logs").where("report_month", "==", month).get(),
                fbDb.collection("trips").where("month_year", "==", month).get(),
                getFirestoreSettings()
            ]);

            if (!dDoc.exists) return mockResponse({ detail: "ไม่พบข้อมูลพนักงานขับรถ" }, 404);
            const driverDict = dDoc.data();
            const rawName = (driverDict.name || "").trim();
            const fullDriverName = (rawName.startsWith("นาย") || rawName.startsWith("นาง") || rawName.startsWith("น.ส.")) ? rawName : `นาย${rawName}`;

            const savedLogs = {};
            tsSnap.forEach(doc => {
                const l = doc.data();
                if (Number(l.driver_id) === driverId) {
                    savedLogs[l.day_num] = l;
                }
            });

            const tripsByDay = {};
            tripsSnap.forEach(doc => {
                const t = doc.data();
                if (Number(t.driver_id) !== driverId) return;
                const dNum = parseInt((t.depart_date || "").split("-")[2]);
                if (dNum) {
                    if (!tripsByDay[dNum]) tripsByDay[dNum] = [];
                    tripsByDay[dNum].push(t);
                }
            });
            Object.values(tripsByDay).forEach(arr => arr.sort((a, b) => (a.depart_time || "").localeCompare(b.depart_time || "") || a.id - b.id));

            let totalWorkDays = 0;
            let totalHolidays = 0;
            const daysData = [];

            for (let day = 1; day <= numDays; day++) {
                const dt = new Date(y, m - 1, day);
                const jsDay = dt.getDay();
                const isWeekend = (jsDay === 0 || jsDay === 6);
                const isPubHoliday = Boolean(THAI_HOLIDAYS[`${m}-${day}`]);
                const dayTrips = tripsByDay[day] || [];

                let col2Name = fullDriverName;
                if (jsDay === 6) col2Name = "วันเสาร์";
                else if (jsDay === 0) col2Name = "วันอาทิตย์";
                else if (isPubHoliday) col2Name = "วันหยุดนักขัตฤกษ์";

                const { timeIn, timeOut, remarks, isManual, isHoliday } = computeTimesheetDayValues(
                    driverId, month, y, m, day, isWeekend, isPubHoliday, dayTrips, savedLogs
                );

                if (isHoliday) totalHolidays++; else totalWorkDays++;
                daysData.push({
                    day_num: day,
                    date_str: `${y}-${pad2(m)}-${pad2(day)}`,
                    thai_date_str: `${day} ${thaiMonthName} ${buddhistYear}`,
                    weekday_name: THAI_DAY_NAMES[jsDay],
                    col2_name: col2Name,
                    is_weekend: isWeekend,
                    is_pub_holiday: isPubHoliday,
                    is_holiday: isHoliday,
                    time_in: timeIn,
                    time_out: timeOut,
                    remarks: remarks,
                    trips_count: dayTrips.length,
                    is_manual_edit: isManual,
                    page_num: day <= 20 ? 1 : 2
                });
            }

            const contractNo = settings.driver_contract_no || "2/2570";
            const contractDate = settings.driver_contract_date || (month === "2026-10" ? "8 ตุลาคม 2569" : `1 ${thaiMonthName} ${buddhistYear}`);
            return mockResponse({
                driver_id: driverId,
                driver_name: driverDict.name,
                driver_full_name: fullDriverName,
                position: "พนักงานขับรถยนต์",
                agency_name: settings.agency_name || "สำนักงานพาณิชย์จังหวัดเพชรบุรี",
                contract_no: contractNo,
                contract_date: contractDate,
                contract_date_original: `1 ${thaiMonthName} ${buddhistYear}`,
                report_month: month,
                month_thai: thaiMonthStr,
                month_name: thaiMonthName,
                buddhist_year: buddhistYear,
                total_days: numDays,
                page1_footer: `/21 ${thaiMonthName}..`,
                summary: { total_work_days: totalWorkDays, total_holidays: totalHolidays, total_leave_days: 0, total_absent_days: 0 },
                days: daysData
            });
        }

        if (path === "/api/driver-timesheet/save" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const batch = fbDb.batch();
            const nowStr = new Date().toISOString();
            (body.items || []).forEach(item => {
                const docId = `${body.driver_id}_${body.report_month}_${item.day_num}`;
                batch.set(fbDb.collection("driver_timesheet_logs").doc(docId), {
                    driver_id: body.driver_id,
                    report_month: body.report_month,
                    day_num: item.day_num,
                    time_in: fmtThTime(item.time_in || ""),
                    time_out: fmtThTime(item.time_out || ""),
                    remarks: (item.remarks || "").trim(),
                    is_manual_edit: 1,
                    updated_at: nowStr
                }, { merge: true });
            });
            await batch.commit();
            return mockResponse({ success: true, message: "บันทึกเวลาปฏิบัติงานเรียบร้อยแล้ว" });
        }

        if (path === "/api/driver-timesheet/reset" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            if (body.day_num !== undefined && body.day_num !== null) {
                await fbDb.collection("driver_timesheet_logs").doc(`${body.driver_id}_${body.report_month}_${body.day_num}`).delete();
            } else {
                const snap = await fbDb.collection("driver_timesheet_logs")
                    .where("report_month", "==", body.report_month).get();
                const batch = fbDb.batch();
                snap.forEach(d => {
                    if (Number(d.data().driver_id) === Number(body.driver_id)) batch.delete(d.ref);
                });
                await batch.commit();
            }
            return mockResponse({ success: true, message: "รีเซ็ตเวลาปฏิบัติงานกลับเป็นค่าคำนวณอัตโนมัติเรียบร้อยแล้ว" });
        }

        if (path === "/api/driver-timesheet/contract" && method === "POST") {
            let body = {};
            try { body = JSON.parse(options.body); } catch (_) {}
            const upd = {};
            if (body.contract_no) upd.driver_contract_no = body.contract_no.trim();
            if (body.contract_date) upd.driver_contract_date = body.contract_date.trim();
            if (Object.keys(upd).length > 0) {
                await fbDb.collection("settings").doc("system").set(upd, { merge: true });
            }
            return mockResponse({ success: true, message: "บันทึกข้อมูลสัญญาจ้างเรียบร้อยแล้ว" });
        }

        // หากเป็นคำขออื่นที่ไม่ตรงกับเงื่อนไขข้างต้น ให้ปล่อยผ่านไปยัง fetch เดิม
        return originalFetch(url, options);
    }

    // =========================================================================
    // Fetch Interception
    // =========================================================================
    window.fetch = async function (url, options) {
        const urlStr = typeof url === 'string' ? url : (url.url || '');

        // ดักจับเฉพาะคำขอที่ขึ้นต้นด้วย /api/ หรือ /health
        if (urlStr.startsWith('/api/') || urlStr.startsWith('/health')) {
            const hasFirebase = await initFirebase();
            if (hasFirebase) {
                try {
                    return await handleApiRequest(urlStr, options);
                } catch (e) {
                    console.error("[FirebaseBridge] Intercepted request failed, falling back:", e);
                }
            }
        }

        // Fallback ส่งต่อไปยัง API Server เดิม
        return originalFetch(url, options);
    };

    console.log("[FirebaseBridge] 🔌 Bridge loaded and standing by.");
})();

