/* Карта раздела «Живая музыка». Leaflet и тайлы OpenStreetMap загружаются только по кнопке «Показать на карте»:
   без неё страница не тянет ни скриптов, ни запросов к сторонним серверам. Метки — места из текущего списка
   (с фильтрами): жёлтые играют сегодня, светлые — без точного адреса (центр города). Своё местоположение
   («Рядом со мной», livemusic-near.js) показываем только здесь, в браузере. */
(function () {
  "use strict";
  var button = document.querySelector("[data-lm-map]");
  var box = document.getElementById("lm-map");
  var data = document.getElementById("lm-points");
  if (!button || !box || !data) return;
  var points = JSON.parse(data.textContent || "[]");
  var legend = document.querySelector("[data-lm-legend]");
  var map = null, L = null, me = null, meMarker = null;

  function load(tag, attrs) {
    return new Promise(function (resolve, reject) {
      var el = document.createElement(tag);
      Object.keys(attrs).forEach(function (k) { el[k] = attrs[k]; });
      el.onload = resolve;
      el.onerror = reject;
      document.head.appendChild(el);
    });
  }

  function line(text, cls) {
    var el = document.createElement("div");
    el.textContent = text;
    if (cls) el.className = cls;
    return el;
  }

  function popup(p) {
    var wrap = document.createElement("div");
    wrap.className = "lm-map__popup";
    var link = document.createElement("a");
    link.href = p.url;
    link.textContent = p.name;
    link.addEventListener("click", function () { if (map) map.closePopup(); });
    wrap.appendChild(link);
    if (p.when) wrap.appendChild(line(p.when));
    if (p.today) {
      var today = button.dataset.today || "";
      wrap.appendChild(line(p.today_time ? today + ", " + (button.dataset.from || "") + " " + p.today_time : today,
                            "lm-map__today"));
    }
    wrap.appendChild(line(p.city + (p.exact ? "" : " · " + (button.dataset.approx || ""))));
    return wrap;
  }

  // Места без точного адреса стоят в центре города — разводим совпадающие метки по маленькому кругу.
  function spread(list) {
    var seen = {};
    return list.map(function (p) {
      var key = p.lat.toFixed(4) + "," + p.lng.toFixed(4);
      var n = seen[key] = (seen[key] || 0) + 1;
      if (n === 1) return [p.lat, p.lng];
      var angle = n * 2.4, r = 0.0025 * Math.sqrt(n);
      return [p.lat + r * Math.sin(angle), p.lng + r * Math.cos(angle)];
    });
  }

  function showMe() {
    if (!map || !me) return;
    if (meMarker) meMarker.setLatLng(me);
    else meMarker = L.circleMarker(me, { radius: 7, weight: 3, color: "#ffffff", fillColor: "#0f2433", fillOpacity: 1 })
      .bindTooltip(button.dataset.you || "", { direction: "top" }).addTo(map);
  }

  function draw() {
    L = window.L;
    map = L.map(box, { scrollWheelZoom: false });
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 18,
      // Сайт отдаёт Referrer-Policy: same-origin, а тайлы OSM без Referer блокирует («Access blocked»):
      // для тайлов сообщаем только адрес сайта, без страницы (правила OSM: operations.osmfoundation.org/policies/tiles).
      referrerPolicy: "strict-origin-when-cross-origin",
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
    }).addTo(map);
    var spots = spread(points);
    points.forEach(function (p, i) {
      L.circleMarker(spots[i], {
        radius: p.today ? 9 : 8, weight: 2, color: p.today ? "#0f2433" : "#07524f",
        fillColor: p.today ? "#ffc93c" : (p.exact ? "#0b7a75" : "#7fd1c7"), fillOpacity: 0.95
      }).bindPopup(popup(p)).addTo(map);
    });
    if (spots.length === 1) map.setView(spots[0], 13);
    else map.fitBounds(spots, { padding: [24, 24], maxZoom: 13 });
    showMe();
  }

  document.addEventListener("livemusic:located", function (e) {
    me = [e.detail.lat, e.detail.lng];
    showMe();
  });

  button.addEventListener("click", function () {
    var open = box.hidden;
    box.hidden = !open;
    if (legend) legend.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    if (!open) return;
    if (map) { map.invalidateSize(); return; }
    button.disabled = true;
    Promise.all([
      load("link", { rel: "stylesheet", href: button.dataset.css }),
      window.L ? Promise.resolve() : load("script", { src: button.dataset.js })
    ]).then(draw).catch(function () {
      box.textContent = button.dataset.error || "";
    }).then(function () { button.disabled = false; });
  });
})();
