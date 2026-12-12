/* Верхнее меню: группы «Куда сходить» и «Полезное» — это <details>, они открываются и без скрипта.
   Скрипт только закрывает лишнее: другую открытую группу, клик мимо меню, Esc. */
(function () {
  "use strict";
  var menus = Array.prototype.slice.call(document.querySelectorAll(".topics__menu"));
  if (!menus.length) return;
  menus.forEach(function (menu) {
    menu.addEventListener("toggle", function () {
      if (!menu.open) return;
      menus.forEach(function (other) { if (other !== menu) other.open = false; });
    });
  });
  document.addEventListener("click", function (e) {
    menus.forEach(function (menu) { if (menu.open && !menu.contains(e.target)) menu.open = false; });
  });
  document.addEventListener("keydown", function (e) {
    if (e.key !== "Escape") return;
    menus.forEach(function (menu) {
      if (menu.open) { menu.open = false; menu.querySelector("summary").focus(); }
    });
  });
})();
