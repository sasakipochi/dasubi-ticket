/* 受付: カメラで QR を読み、サーバーで消込む。同じ QR の連続読み取りは数秒間無視する。 */
(function () {
  "use strict";
  var video = document.getElementById("video"), canvas = document.createElement("canvas"), ctx = canvas.getContext("2d", {willReadFrequently: true});
  var resultBox = document.getElementById("result"), startBtn = document.getElementById("start");
  var csrf = document.querySelector("[name=csrfmiddlewaretoken]").value;
  var device = localStorage.getItem("checkin-device") || ("端末" + Math.floor(Math.random() * 900 + 100));
  localStorage.setItem("checkin-device", device);
  var devInput = document.getElementById("device");
  devInput.value = device;
  devInput.addEventListener("change", function () { device = devInput.value.slice(0, 40); localStorage.setItem("checkin-device", device); });
  var last = "", lastAt = 0, busy = false, detector = null, stream = null;
  if ("BarcodeDetector" in window) { try { detector = new BarcodeDetector({formats: ["qr_code"]}); } catch (e) { detector = null; } }

  function show(d) {
    resultBox.className = "result " + d.class;
    resultBox.innerHTML = "";
    var m = document.createElement("div"); m.textContent = d.message; resultBox.appendChild(m);
    if (d.seat) { var s = document.createElement("div"); s.className = "sub"; s.textContent = d.seat + "　" + (d.holder || ""); resultBox.appendChild(s); }
    if (d.result === "already" && d.checked_in_at) {
      var a = document.createElement("div"); a.className = "sub"; a.textContent = "受付 " + d.checked_in_at + "（" + (d.checked_in_device || "") + "）"; resultBox.appendChild(a);
    }
    if (navigator.vibrate) navigator.vibrate(d.class === "ok" ? 80 : [200, 100, 200]);
  }

  function post(body) {
    busy = true;
    body.device = device;
    return fetch("/staff/checkin/scan/", {method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json", "X-CSRFToken": csrf}, body: JSON.stringify(body)})
      .then(function (r) { if (r.status === 403 || r.redirected) { location.href = "/staff/login/?next=/staff/checkin/"; } return r.json(); })
      .then(show).catch(function () { show({class: "ng", message: "通信できません。回線を確認してください"}); })
      .finally(function () { busy = false; });
  }
  window.checkinPost = post;

  function onCode(text) {
    var now = Date.now();
    if (busy || (text === last && now - lastAt < 4000)) return;
    last = text; lastAt = now;
    post({qr: text});
  }

  function tick() {
    if (!stream) return;
    if (video.readyState >= 2 && !busy) {
      if (detector) {
        detector.detect(video).then(function (codes) { if (codes.length) onCode(codes[0].rawValue); }).catch(function () {});
      } else if (window.jsQR) {
        var w = video.videoWidth, h = video.videoHeight, sc = Math.min(1, 640 / w);
        canvas.width = w * sc; canvas.height = h * sc;
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        var img = ctx.getImageData(0, 0, canvas.width, canvas.height);
        var c = window.jsQR(img.data, img.width, img.height, {inversionAttempts: "dontInvert"});
        if (c && c.data) onCode(c.data);
      }
    }
    setTimeout(tick, 150);
  }

  startBtn.addEventListener("click", function () {
    if (stream) { stream.getTracks().forEach(function (t) { t.stop(); }); stream = null; startBtn.textContent = "カメラを起動"; return; }
    navigator.mediaDevices.getUserMedia({video: {facingMode: "environment"}, audio: false}).then(function (s) {
      stream = s; video.srcObject = s; video.setAttribute("playsinline", ""); video.play();
      startBtn.textContent = "カメラを止める"; tick();
    }).catch(function () { show({class: "ng", message: "カメラを使えません（HTTPS とカメラの許可が必要です）"}); });
  });

  // 手動検索
  var q = document.getElementById("q"), rows = document.getElementById("rows");
  document.getElementById("sform").addEventListener("submit", function (ev) {
    ev.preventDefault();
    fetch("/staff/checkin/search/?q=" + encodeURIComponent(q.value), {credentials: "same-origin"}).then(function (r) { return r.json(); }).then(function (d) {
      rows.innerHTML = "";
      if (!d.rows.length) { rows.innerHTML = "<tr><td>該当なし</td></tr>"; return; }
      d.rows.forEach(function (r) {
        var tr = document.createElement("tr");
        var td = document.createElement("td");
        td.innerHTML = "<strong></strong><br><span class=small></span>";
        td.querySelector("strong").textContent = r.seat + "（" + r.status_label + "）";
        td.querySelector("span").textContent = r.holder + " / 申込 " + r.buyer + " / " + r.order + " / " + r.code;
        var td2 = document.createElement("td");
        if (r.status === "valid") {
          var b = document.createElement("button"); b.className = "btn small"; b.textContent = "入場";
          b.addEventListener("click", function () { post({ticket_id: r.id}).then(function () { document.getElementById("sform").dispatchEvent(new Event("submit")); }); });
          td2.appendChild(b);
        }
        tr.appendChild(td); tr.appendChild(td2); rows.appendChild(tr);
      });
    });
  });
})();
