/* «Рядом со мной» на странице «Живая музыка»: сортирует списки по расстоянию от посетителя.
   Местоположение используется только здесь, в браузере: никуда не отправляется и не сохраняется.
   Нет геолокации или посетитель отказал — кнопка не появляется или страница остаётся как была. */
(function () {
  "use strict";
  var button = document.querySelector("[data-near]");
  if (!button || !("geolocation" in navigator) || !window.isSecureContext) return;
  var status = document.querySelector("[data-near-status]");
  button.hidden = false;

  function say(text) { if (status) status.textContent = text || ""; }

  function plural(n) {
    var forms = (button.dataset.units || "mile,miles,miles").split(",");
    var mod10 = n % 10, mod100 = n % 100;
    if (mod10 === 1 && mod100 !== 11) return forms[0];
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return forms[1];
    return forms[2];
  }

  function miles(lat1, lng1, lat2, lng2) {
    var rad = Math.PI / 180, r = 3958.8;
    var dLat = (lat2 - lat1) * rad, dLng = (lng2 - lng1) * rad;
    var a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
            Math.cos(lat1 * rad) * Math.cos(lat2 * rad) * Math.sin(dLng / 2) * Math.sin(dLng / 2);
    return 2 * r * Math.asin(Math.sqrt(a));
  }

  function describe(distance, approx) {
    var n = Math.round(distance);
    var text = n < 1 ? button.dataset.less : "≈ " + n + " " + plural(n);
    return approx ? text + " " + button.dataset.approx : text;
  }

  function sortLists(lat, lng) {
    document.querySelectorAll("[data-near-list]").forEach(function (list) {
      var items = Array.prototype.slice.call(list.children);
      items.forEach(function (item) {
        var hasPoint = item.dataset.lat && item.dataset.lng;
        item._near = hasPoint ? miles(lat, lng, parseFloat(item.dataset.lat), parseFloat(item.dataset.lng)) : Infinity;
        var out = item.querySelector("[data-near-dist]");
        if (out && hasPoint) {
          out.textContent = " · " + describe(item._near, item.dataset.approx === "1");
          out.hidden = false;
        }
      });
      items.sort(function (a, b) { return a._near - b._near; });  // без координат — в конце, порядок сохраняется
      items.forEach(function (item) { list.appendChild(item); });
    });
  }

  button.addEventListener("click", function () {
    button.disabled = true;
    say(button.dataset.busy);
    navigator.geolocation.getCurrentPosition(function (pos) {
      sortLists(pos.coords.latitude, pos.coords.longitude);
      // карта (livemusic-map.js) покажет точку «Вы здесь» — тоже только в браузере
      document.dispatchEvent(new CustomEvent("livemusic:located",
        { detail: { lat: pos.coords.latitude, lng: pos.coords.longitude } }));
      button.disabled = false;
      button.setAttribute("aria-pressed", "true");
      say(button.dataset.done);
    }, function () {
      button.disabled = false;
      say(button.dataset.denied);
    }, { enableHighAccuracy: false, timeout: 15000, maximumAge: 300000 });
  });
})();
