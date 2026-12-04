/* 座席表: 階ごとに SVG で描く。縮小表示中のタップは拡大、拡大後のタップで席を選ぶ。 */
(function () {
  "use strict";
  var cfg = window.SEATMAP;
  var svg = document.getElementById("seatmap");
  var NS = "http://www.w3.org/2000/svg";
  var seats = [], byId = {}, selected = [], zone = "1", view = null, full = null;
  var PITCH = 6.5, MIN_PITCH_PX = 20, ZOOM_PITCH_PX = 28;  // 席の間隔が画面上でこれより狭いとき、タップは拡大になる
  try { selected = JSON.parse(document.getElementById("seat-selected").textContent) || []; } catch (e) { selected = []; }
  var zoneLabels = {};
  try { zoneLabels = JSON.parse(document.getElementById("zone-labels").textContent); } catch (e) { zoneLabels = {}; }

  function label(s) {
    var sec = s.section === "LB" ? "バルコニー左 " : s.section === "RB" ? "バルコニー右 " : "";
    return s.floor + "階 " + sec + s.row + "列 " + s.number + "番";
  }

  function load() {
    fetch(cfg.dataUrl, {credentials: "same-origin"}).then(function (r) { return r.json(); }).then(function (d) {
      seats = d.seats.map(function (a) {
        return {id: a[0], floor: a[1], section: a[2], row: a[3], number: a[4], x: a[5], y: a[6], st: a[7], zone: a[8]};
      });
      byId = {};
      seats.forEach(function (s) { byId[s.id] = s; });
      selected = selected.filter(function (id) { return byId[id] && byId[id].st === "free"; });
      // 確認画面から「座席を選び直す」で戻ったとき: 前の選択が残っていることを知らせる
      document.getElementById("selkept").hidden = !selected.length;
      if (selected.length) zone = byId[selected[0]].zone;
      drawOverview();
      setTab();
      draw();
      updateSel();
      buildList();
    });
  }

  function floorSeats() { return seats.filter(function (s) { return s.zone === zone; }); }

  function draw() {
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    var fs = floorSeats();
    var xs = fs.map(function (s) { return s.x; }), ys = fs.map(function (s) { return s.y; });
    var minx = Math.min.apply(null, xs) - 14, maxx = Math.max.apply(null, xs) + 14;
    var miny = Math.min.apply(null, ys) - 26, maxy = Math.max.apply(null, ys) + 12;
    full = fitAspect({x: minx, y: miny, w: maxx - minx, h: maxy - miny});
    view = {x: full.x, y: full.y, w: full.w, h: full.h};
    // ステージの方向 (上)
    var cx = (minx + maxx) / 2;
    // ステージの方向の表示は、表示範囲の幅に合わせた大きさにする
    var sw = Math.min(120, full.w * 0.45), sh = Math.min(18, full.w * 0.07), fsize = sh * 0.75;
    var st = document.createElementNS(NS, "rect");
    st.setAttribute("x", cx - sw / 2); st.setAttribute("y", miny + 2); st.setAttribute("width", sw); st.setAttribute("height", sh);
    st.setAttribute("rx", 3); st.setAttribute("class", "stage"); svg.appendChild(st);
    var tl = document.createElementNS(NS, "text");
    tl.setAttribute("x", cx); tl.setAttribute("y", miny + 2 + sh * 0.78); tl.setAttribute("text-anchor", "middle");
    tl.setAttribute("font-size", fsize); tl.setAttribute("class", "stage-label");
    tl.textContent = zone === "1" ? "ステージ" : "ステージ方向"; svg.appendChild(tl);
    // 列の記号 (各列のいちばん左の席の左)
    var rows = {};
    fs.forEach(function (s) {
      var k = s.section + s.row;
      if (!rows[k] || s.x < rows[k].x) rows[k] = s;
    });
    Object.keys(rows).forEach(function (k) {
      var s = rows[k];
      var t = document.createElementNS(NS, "text");
      t.setAttribute("x", s.x - 6); t.setAttribute("y", s.y + 2); t.setAttribute("text-anchor", "end");
      t.setAttribute("class", "rowlabel"); t.textContent = (s.section ? s.section + " " : "") + s.row;
      svg.appendChild(t);
    });
    fs.forEach(function (s) {
      var c = document.createElementNS(NS, "circle");
      c.setAttribute("cx", s.x); c.setAttribute("cy", s.y); c.setAttribute("r", 2.9);
      c.setAttribute("class", "seat " + (selected.indexOf(s.id) >= 0 ? "sel" : s.st));
      c.setAttribute("data-id", s.id);
      var title = document.createElementNS(NS, "title");
      title.textContent = label(s) + (s.st === "free" ? "" : s.st === "taken" ? "（申込済み）" : "（選べません）");
      c.appendChild(title);
      svg.appendChild(c);
      s.el = c;
    });
    applyView();
  }

  // 表示範囲を座席表の枠と同じ縦横比に広げる。
  // 縦長の区分 (2階バルコニーなど) で縦長のまま拡大すると、幅の下限で止まって席が大きくならず、選べなくなっていた
  function fitAspect(b) {
    var r = svg.getBoundingClientRect();
    if (!r.width || !r.height) return b;
    var a = r.width / r.height;
    if (b.w / b.h < a) { var w = b.h * a; return {x: b.x - (w - b.w) / 2, y: b.y, w: w, h: b.h}; }
    var h = b.w / a;
    return {x: b.x, y: b.y, w: b.w, h: h};
  }

  function applyView() { svg.setAttribute("viewBox", [view.x, view.y, view.w, view.h].join(" ")); }

  function zoomAt(px, py, factor) {
    var nw = Math.max(30, Math.min(full.w, view.w * factor));  // 30pt ≒ 席5つ分まで拡大できる
    var nh = nw * (view.h / view.w);
    view.x = px - (px - view.x) * (nw / view.w);
    view.y = py - (py - view.y) * (nh / view.h);
    view.w = nw; view.h = nh;
    clamp(); applyView();
  }

  function clamp() {
    if (view.w >= full.w) { view.x = full.x; view.y = full.y; view.w = full.w; view.h = full.h; return; }
    view.x = Math.max(full.x, Math.min(view.x, full.x + full.w - view.w));
    view.y = Math.max(full.y, Math.min(view.y, full.y + full.h - view.h));
  }

  function toSvg(ev) {
    var r = svg.getBoundingClientRect();
    // preserveAspectRatio=xMidYMid meet を考慮
    var scale = Math.min(r.width / view.w, r.height / view.h);
    var ox = (r.width - view.w * scale) / 2, oy = (r.height - view.h * scale) / 2;
    return {x: view.x + (ev.clientX - r.left - ox) / scale, y: view.y + (ev.clientY - r.top - oy) / scale, scale: scale};
  }

  // ドラッグで移動、2本指で拡大縮小、短いタップで選択/拡大
  var pointers = {}, drag = null, pinch = null, moved = false;
  svg.addEventListener("pointerdown", function (ev) {
    svg.setPointerCapture(ev.pointerId);
    pointers[ev.pointerId] = {x: ev.clientX, y: ev.clientY};
    var ids = Object.keys(pointers);
    moved = false;
    if (ids.length === 1) drag = {x: ev.clientX, y: ev.clientY, vx: view.x, vy: view.y};
    if (ids.length === 2) {
      var a = pointers[ids[0]], b = pointers[ids[1]];
      pinch = {d: Math.hypot(a.x - b.x, a.y - b.y), w: view.w, c: toSvg({clientX: (a.x + b.x) / 2, clientY: (a.y + b.y) / 2})};
      drag = null;
    }
  });
  svg.addEventListener("pointermove", function (ev) {
    if (!pointers[ev.pointerId]) return;
    pointers[ev.pointerId] = {x: ev.clientX, y: ev.clientY};
    var ids = Object.keys(pointers);
    if (pinch && ids.length === 2) {
      var a = pointers[ids[0]], b = pointers[ids[1]];
      var d = Math.hypot(a.x - b.x, a.y - b.y);
      zoomAt(pinch.c.x, pinch.c.y, (pinch.w / view.w) * (pinch.d / d));
      moved = true;
    } else if (drag) {
      var sc = toSvg(ev).scale;
      var dx = (ev.clientX - drag.x) / sc, dy = (ev.clientY - drag.y) / sc;
      if (Math.abs(ev.clientX - drag.x) + Math.abs(ev.clientY - drag.y) > 8) moved = true;
      if (moved) { view.x = drag.vx - dx; view.y = drag.vy - dy; clamp(); applyView(); }
    }
  });
  function up(ev) {
    var wasTap = !moved && Object.keys(pointers).length === 1;
    delete pointers[ev.pointerId];
    if (Object.keys(pointers).length < 2) pinch = null;
    if (!Object.keys(pointers).length) drag = null;
    if (wasTap && ev.type === "pointerup") tap(ev);
  }
  svg.addEventListener("pointerup", up);
  svg.addEventListener("pointercancel", up);
  svg.addEventListener("wheel", function (ev) {
    ev.preventDefault();
    var p = toSvg(ev);
    zoomAt(p.x, p.y, ev.deltaY > 0 ? 1.25 : 0.8);
  }, {passive: false});

  function tap(ev) {
    var p = toSvg(ev);
    if (p.scale * PITCH < MIN_PITCH_PX) { zoomAt(p.x, p.y, p.scale * PITCH / ZOOM_PITCH_PX); return; }
    // いちばん近い席 (半径 5pt 以内)
    var best = null, bd = 25;
    floorSeats().forEach(function (s) {
      var d = (s.x - p.x) * (s.x - p.x) + (s.y - p.y) * (s.y - p.y);
      if (d < bd) { bd = d; best = s; }
    });
    if (best) toggle(best);
  }

  function toggle(s) {
    var i = selected.indexOf(s.id);
    if (i >= 0) selected.splice(i, 1);
    else {
      if (s.st !== "free") return;
      if (selected.length >= cfg.max) { alertMsg("選べるのは " + cfg.max + " 枚までです。"); return; }
      selected.push(s.id);
    }
    if (s.el) s.el.setAttribute("class", "seat " + (selected.indexOf(s.id) >= 0 ? "sel" : s.st));
    updateSel();
    buildListSeats();
    markOverview();
  }

  function alertMsg(t) {
    var el = document.getElementById("sellist");
    el.textContent = t;
    setTimeout(updateSel, 2500);
  }

  function updateSel() {
    var list = document.getElementById("sellist"), inputs = document.getElementById("selinputs");
    inputs.innerHTML = "";
    if (!selected.length) list.textContent = "まだ選んでいません";
    else {
      list.innerHTML = "";
      selected.map(function (id) { return byId[id]; }).sort(function (a, b) {
        return a.floor - b.floor || a.section.localeCompare(b.section) || a.row.localeCompare(b.row) || a.number - b.number;
      }).forEach(function (s) {
        var span = document.createElement("span"); span.className = "seat-pill"; span.textContent = label(s);
        list.appendChild(span);
      });
    }
    selected.forEach(function (id) {
      var inp = document.createElement("input"); inp.type = "hidden"; inp.name = "seat"; inp.value = id; inputs.appendChild(inp);
    });
    document.getElementById("selcount").textContent = selected.length;
    document.getElementById("selnext").disabled = !selected.length;
    document.getElementById("selclear").hidden = !selected.length;
    if (!selected.length) document.getElementById("selkept").hidden = true;
  }

  // 選択をすべて解除 (多く選んだあとで1席ずつ外さなくてよいように)
  document.getElementById("selclear").addEventListener("click", function () {
    selected = [];
    floorSeats().forEach(function (s) { if (s.el) s.el.setAttribute("class", "seat " + s.st); });
    updateSel();
    buildListSeats();
    markOverview();
  });

  // ホール全体の図: 全席を小さな点で描き、表示区分ごとの枠を重ねる。枠を押すとその区分に切り替える
  var ov = document.getElementById("overview");
  function drawOverview() {
    if (!ov) return;
    while (ov.firstChild) ov.removeChild(ov.firstChild);
    var xs = seats.map(function (s) { return s.x; }), ys = seats.map(function (s) { return s.y; });
    var x0 = Math.min.apply(null, xs) - 20, x1 = Math.max.apply(null, xs) + 20;
    var y0 = Math.min.apply(null, ys) - 50, y1 = Math.max.apply(null, ys) + 12;
    ov.setAttribute("viewBox", [x0, y0, x1 - x0, y1 - y0].join(" "));
    // ステージ (1階の上)
    var f1 = seats.filter(function (s) { return s.floor === 1; });
    var f1x = f1.map(function (s) { return s.x; }), f1y = f1.map(function (s) { return s.y; });
    var cx = (Math.min.apply(null, f1x) + Math.max.apply(null, f1x)) / 2, top = Math.min.apply(null, f1y);
    var st = document.createElementNS(NS, "rect");
    st.setAttribute("x", cx - 110); st.setAttribute("y", top - 48); st.setAttribute("width", 220); st.setAttribute("height", 38);
    st.setAttribute("rx", 4); st.setAttribute("class", "ov-stage"); ov.appendChild(st);
    var stl = document.createElementNS(NS, "text");
    stl.setAttribute("x", cx); stl.setAttribute("y", top - 19); stl.setAttribute("text-anchor", "middle");
    stl.setAttribute("class", "ov-label"); stl.textContent = "ステージ"; ov.appendChild(stl);
    seats.forEach(function (s) {
      var c = document.createElementNS(NS, "circle");
      c.setAttribute("cx", s.x); c.setAttribute("cy", s.y); c.setAttribute("r", 3);
      ov.appendChild(c); s.ovEl = c;
    });
    // 押した場所にいちばん近い席の区分に切り替える
    ov.addEventListener("click", function (ev) {
      var r = ov.getBoundingClientRect(), vb = ov.viewBox.baseVal;
      var sc = Math.min(r.width / vb.width, r.height / vb.height);
      var px = vb.x + (ev.clientX - r.left - (r.width - vb.width * sc) / 2) / sc;
      var py = vb.y + (ev.clientY - r.top - (r.height - vb.height * sc) / 2) / sc;
      var best = null, bd = 30 * 30;
      seats.forEach(function (s) { var d = (s.x - px) * (s.x - px) + (s.y - py) * (s.y - py); if (d < bd) { bd = d; best = s; } });
      if (best) { zone = best.zone; setTab(); draw(); buildList(); document.getElementById("seatmap").scrollIntoView({block: "nearest"}); }
    });
    // 階の名前
    [1, 2, 3].forEach(function (fl) {
      var fs2 = seats.filter(function (s) { return s.floor === fl && !s.section; });
      if (!fs2.length) return;
      var minx = Math.min.apply(null, fs2.map(function (s) { return s.x; }));
      var maxy = Math.max.apply(null, fs2.map(function (s) { return s.y; }));
      var t = document.createElementNS(NS, "text");
      t.setAttribute("x", (minx + Math.max.apply(null, fs2.map(function (s) { return s.x; }))) / 2); t.setAttribute("y", maxy + 34);
      t.setAttribute("text-anchor", "middle"); t.setAttribute("class", "ov-label"); t.textContent = fl + "階";
      ov.appendChild(t);
    });
    markOverview();
  }
  function markOverview() {
    seats.forEach(function (s) {
      if (s.ovEl) s.ovEl.setAttribute("class", "ov-seat " + (selected.indexOf(s.id) >= 0 ? "sel" : s.zone === zone ? "now" : "other"));
    });
    var nz = document.getElementById("now-zone");
    if (nz) nz.textContent = "表示中: " + (zoneLabels[zone] || zone);
  }

  function setTab() {
    document.querySelectorAll(".zone-tabs button").forEach(function (b) {
      b.setAttribute("aria-selected", String(b.dataset.zone === zone));
    });
    markOverview();
  }
  document.querySelectorAll(".zone-tabs button").forEach(function (b) {
    b.addEventListener("click", function () { zone = b.dataset.zone; setTab(); draw(); buildList(); });
  });
  document.getElementById("zin").addEventListener("click", function () { zoomAt(view.x + view.w / 2, view.y + view.h / 2, 0.6); });
  document.getElementById("zout").addEventListener("click", function () { zoomAt(view.x + view.w / 2, view.y + view.h / 2, 1.6); });

  // 一覧から選ぶ (キーボード・読み上げ向け)
  var rowSel = document.getElementById("list-row");
  function buildList() {
    var rows = {};
    floorSeats().forEach(function (s) { if (s.st === "free" || selected.indexOf(s.id) >= 0) rows[s.section + "|" + s.row] = 1; });
    rowSel.innerHTML = "";
    Object.keys(rows).sort().forEach(function (k) {
      var p = k.split("|"), o = document.createElement("option");
      var f0 = floorSeats()[0]; o.value = k; o.textContent = (f0 ? f0.floor : "") + "階 " + (p[0] === "LB" ? "バルコニー左 " : p[0] === "RB" ? "バルコニー右 " : "") + p[1] + "列";
      rowSel.appendChild(o);
    });
    buildListSeats();
  }
  function buildListSeats() {
    var box = document.getElementById("list-seats");
    box.innerHTML = "";
    var k = rowSel.value; if (!k) return;
    var p = k.split("|");
    floorSeats().filter(function (s) { return s.section === p[0] && s.row === p[1] && (s.st === "free" || selected.indexOf(s.id) >= 0); })
      .sort(function (a, b) { return a.number - b.number; }).forEach(function (s) {
        var lab = document.createElement("label");
        lab.style.display = "inline-block"; lab.style.margin = "4px 12px 4px 0"; lab.style.fontWeight = "400";
        var cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = selected.indexOf(s.id) >= 0;
        cb.addEventListener("change", function () { toggle(s); });
        lab.appendChild(cb); lab.appendChild(document.createTextNode(" " + s.number + "番"));
        box.appendChild(lab);
      });
  }
  rowSel.addEventListener("change", buildListSeats);
  load();
})();
