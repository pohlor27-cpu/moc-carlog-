// =========================================================================
// MOC Car Log - Firebase Client Configuration (Spark Plan Free Tier)
// สำนักงานพาณิชย์จังหวัดเพชรบุรี
// =========================================================================

window.FIREBASE_CONFIG = {
    apiKey: "AIzaSyCw85jyQSfsKx-oXpRjM_KfwoMRVqVHl0o",
    authDomain: "moc-car-log.firebaseapp.com",
    projectId: "moc-car-log",
    storageBucket: "moc-car-log.firebasestorage.app",
    messagingSenderId: "338974095035",
    appId: "1:338974095035:web:79f318d5266e65252b1b9e",
    measurementId: "G-TKQVCG96MD"
};

// ตรวจสอบว่าใส่ Config จริงแล้วหรือยัง และเปิด Bridge เฉพาะบน Firebase Hosting เท่านั้น
window.isFirebaseConfigured = function() {
    var host = (window.location && window.location.hostname) || "";
    var isFirebaseHost = host.endsWith(".web.app") || host.endsWith(".firebaseapp.com");
    return isFirebaseHost &&
           window.FIREBASE_CONFIG && 
           window.FIREBASE_CONFIG.apiKey && 
           !window.FIREBASE_CONFIG.apiKey.startsWith("YOUR_");
};
