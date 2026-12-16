/* Считаем нажатия на телефон, e-mail и сайт специалиста: только «кто» и «куда», без данных о посетителе. */
(function (d) {
  "use strict";
  d.addEventListener("click", function (e) {
    var a = e.target.closest && e.target.closest("[data-ex-click]");
    if (!a) return;
    var body = JSON.stringify({ e: a.dataset.ex, k: a.dataset.exClick });
    if (!(navigator.sendBeacon && navigator.sendBeacon("/eksperty/klik/", body)) && window.fetch) {
      fetch("/eksperty/klik/", { method: "POST", body: body, keepalive: true });
    }
  });
})(document);
