/**
 * MOC Car Log - Universal 24-Hour Time Picker (No AM/PM confusion)
 * Replaces all <input type="time"> elements with synchronized 24h (00-23 : 00-59) selectors
 * while preserving the original element IDs and `.value` ("HH:MM") getter/setter contract.
 */
(function () {
    function pad2(n) {
        return String(n).padStart(2, "0");
    }

    function upgradeTimeInput(orig) {
        if (!orig || orig.dataset.upgraded24h) return;
        orig.dataset.upgraded24h = "1";

        const id = orig.id;
        const required = orig.required;
        const initialVal = orig.value || "";

        const hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.id = id;
        if (orig.name) hidden.name = orig.name;
        if (required) hidden.required = true;

        const wrap = document.createElement("div");
        wrap.className = "time24-wrap";
        wrap.style.cssText = "display:flex;align-items:center;gap:6px;width:100%;";

        const selHour = document.createElement("select");
        selHour.className = "form-input time24-hour";
        selHour.style.cssText = "flex:1;font-size:1.05rem;font-weight:700;text-align:center;padding:8px 6px;";
        selHour.setAttribute("aria-label", "ชั่วโมง (24 ชม.)");

        const optEmptyH = document.createElement("option");
        optEmptyH.value = "";
        optEmptyH.textContent = "-- ชม. --";
        selHour.appendChild(optEmptyH);
        for (let h = 0; h < 24; h++) {
            const o = document.createElement("option");
            o.value = pad2(h);
            o.textContent = pad2(h) + " น.";
            selHour.appendChild(o);
        }

        const colon = document.createElement("span");
        colon.textContent = ":";
        colon.style.cssText = "font-weight:800;font-size:1.15rem;color:#475569;";

        const selMin = document.createElement("select");
        selMin.className = "form-input time24-min";
        selMin.style.cssText = "flex:1;font-size:1.05rem;font-weight:700;text-align:center;padding:8px 6px;";
        selMin.setAttribute("aria-label", "นาที");

        const optEmptyM = document.createElement("option");
        optEmptyM.value = "";
        optEmptyM.textContent = "-- นาที --";
        selMin.appendChild(optEmptyM);
        for (let m = 0; m < 60; m++) {
            const o = document.createElement("option");
            o.value = pad2(m);
            o.textContent = pad2(m);
            selMin.appendChild(o);
        }

        const badge = document.createElement("span");
        badge.textContent = "24ชม.";
        badge.style.cssText = "font-size:0.72rem;font-weight:700;color:#0369a1;background:#e0f2fe;padding:3px 6px;border-radius:6px;white-space:nowrap;";

        let currentVal = "";
        function syncFromSelects() {
            if (selHour.value !== "" && selMin.value !== "") {
                currentVal = selHour.value + ":" + selMin.value;
            } else if (selHour.value !== "" && selMin.value === "") {
                selMin.value = "00";
                currentVal = selHour.value + ":00";
            } else {
                currentVal = "";
            }
            hidden.setAttribute("value", currentVal);
            hidden.dispatchEvent(new Event("change", { bubbles: true }));
        }

        function setTimeValue(val) {
            const str = (val || "").trim();
            const m = str.match(/^(\d{1,2}):(\d{2})/);
            if (m) {
                const hh = pad2(Math.min(23, Math.max(0, parseInt(m[1], 10))));
                const mm = pad2(Math.min(59, Math.max(0, parseInt(m[2], 10))));
                selHour.value = hh;
                selMin.value = mm;
                currentVal = hh + ":" + mm;
            } else {
                selHour.value = "";
                selMin.value = "";
                currentVal = "";
            }
            hidden.setAttribute("value", currentVal);
        }

        Object.defineProperty(hidden, "value", {
            get: function () { return currentVal; },
            set: function (v) { setTimeValue(v); },
            configurable: true
        });

        selHour.addEventListener("change", syncFromSelects);
        selMin.addEventListener("change", syncFromSelects);

        wrap.appendChild(selHour);
        wrap.appendChild(colon);
        wrap.appendChild(selMin);
        wrap.appendChild(badge);
        wrap.appendChild(hidden);

        orig.parentNode.replaceChild(wrap, orig);
        if (initialVal) setTimeValue(initialVal);
    }

    function initAll24hTimeInputs() {
        document.querySelectorAll('input[type="time"]').forEach(upgradeTimeInput);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", initAll24hTimeInputs);
    } else {
        initAll24hTimeInputs();
    }
})();

