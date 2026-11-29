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

    // เริ่มต้นระบบ Firebase
    async function initFirebase() {
        if (!window.isFirebaseConfigured()) return false;
        if (isInitialized) return true;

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

            // เข้าสู่ระบบแบบไม่เปิดเผยตัวตน (Anonymous Auth) หากเปิดใช้งานในคอนโซล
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
            return false;
        }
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

        // 3. Drivers Endpoints
        if (path === "/api/drivers") {
            const snap = await fbDb.collection("drivers").where("is_active", "==", true).get();
            let drivers = [];
            snap.forEach(d => drivers.push(d.data()));
            drivers.sort((a, b) => a.id - b.id);
            return mockResponse(drivers);
        }

        // 4. Vehicles Endpoints
        if (path === "/api/vehicles") {
            const snap = await fbDb.collection("vehicles").where("is_active", "==", true).get();
            let vehicles = [];
            snap.forEach(d => vehicles.push(d.data()));
            vehicles.sort((a, b) => a.id - b.id);
            return mockResponse(vehicles);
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
            return mockResponse(trips);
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
                .where("vehicle_id", "==", vehicle_id)
                .where("month_year", "==", month_year)
                .get();
            const trip_number = countSnap.size + 1;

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
                status: "arrived",
                updated_at: new Date().toISOString()
            };
            if (approver) updateData.approver = approver;
            if (notes) updateData.notes = notes;

            await tripRef.set(updateData, { merge: true });

            // อัปเดตเลขไมล์รถ
            if (trip.vehicle_id) {
                await fbDb.collection("vehicles").doc(String(trip.vehicle_id)).set({
                    current_mileage: arrive_mileage
                }, { merge: true });
            }

            return mockResponse({
                success: true,
                message: `บันทึกการเดินทางกลับเรียบร้อย รวมระยะทาง ${distance_km} กม.`,
                distance_km: distance_km
            });
        }

        // 8. Trips: Get single trip or Delete
        const singleTripMatch = path.match(/^\/api\/trips\/(\d+)$/);
        if (singleTripMatch) {
            const tripId = singleTripMatch[1];
            if (method === "GET") {
                const doc = await fbDb.collection("trips").doc(tripId).get();
                if (!doc.exists) return mockResponse({ detail: "Trip not found" }, 404);
                return mockResponse(doc.data());
            }
            if (method === "DELETE") {
                await fbDb.collection("trips").doc(tripId).delete();
                return mockResponse({ success: true, message: "ลบรายการสำเร็จ" });
            }
        }

        // 9. Trips: Query trips
        if (path === "/api/trips" && method === "GET") {
            const vehicleId = params.get("vehicle_id");
            const month = params.get("month");
            const limit = parseInt(params.get("limit") || "50");

            let query = fbDb.collection("trips");
            if (vehicleId) query = query.where("vehicle_id", "==", parseInt(vehicleId));
            if (month) query = query.where("month_year", "==", month);

            const snap = await query.limit(limit).get();
            let trips = [];
            snap.forEach(d => trips.push(d.data()));
            trips.sort((a, b) => b.id - a.id);
            return mockResponse(trips);
        }

        // 10. Report: Form 4 (แบบฟอร์ม 4 ทางราชการ)
        if (path === "/api/report/form4" && method === "GET") {
            const vehicleId = parseInt(params.get("vehicle_id") || "1");
            const month = params.get("month") || new Date().toISOString().slice(0, 7);

            // ดึงข้อมูลรถ
            const vDoc = await fbDb.collection("vehicles").doc(String(vehicleId)).get();
            const vehicle = vDoc.exists ? vDoc.data() : { license_plate: "ขก 225 นนทบุรี" };

            // ดึงทริปทั้งหมดของคันนี้ในเดือนนี้
            const snap = await fbDb.collection("trips")
                .where("vehicle_id", "==", vehicleId)
                .where("month_year", "==", month)
                .get();

            let trips = [];
            let total_distance = 0;
            let total_fuel_liters = 0;
            let total_fuel_cost = 0;

            snap.forEach(d => {
                const t = d.data();
                trips.push(t);
                total_distance += (t.distance_km || 0);
                total_fuel_liters += (t.fuel_liters || 0);
                total_fuel_cost += (t.fuel_cost || 0);
            });

            // เรียงลำดับตามวันที่ออกและ trip_number
            trips.sort((a, b) => {
                const diff = (a.depart_date || "").localeCompare(b.depart_date || "");
                return diff !== 0 ? diff : (a.trip_number || 0) - (b.trip_number || 0);
            });

            // แบ่งหน้า 10 รายการต่อหน้า
            const pageSize = 10;
            const pages = [];
            for (let i = 0; i < trips.length; i += pageSize) {
                pages.push(trips.slice(i, i + pageSize));
            }
            if (pages.length === 0) pages.push([]);

            // แปลงเดือนเป็นภาษาไทย
            const parts = month.split("-");
            const y = parseInt(parts[0]) + 543;
            const thaiMonths = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"];
            const monthName = thaiMonths[parseInt(parts[1])] || "";

            return mockResponse({
                vehicle: vehicle,
                month: month,
                thai_month: `${monthName} ${y}`,
                total_trips: trips.length,
                total_distance: total_distance,
                total_fuel_liters: total_fuel_liters,
                total_fuel_cost: total_fuel_cost,
                pages: pages,
                total_pages: pages.length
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
            const vSnap = await fbDb.collection("vehicles").where("is_active", "==", true).get();
            let vehicles = [];
            vSnap.forEach(d => vehicles.push(d.data()));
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
            const dSnap = await fbDb.collection("drivers").where("is_active", "==", true).get();
            let drivers = [];
            dSnap.forEach(d => drivers.push(d.data()));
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

