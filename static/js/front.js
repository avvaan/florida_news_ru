/* Главная: под главной темой — несколько свежих заметок, чтобы не было пустоты рядом с колонкой справа.
   Оставляем столько, сколько целиком помещается по высоте колонки; остальные переносим в начало ленты.
   На узком экране колонки идут одна под другой — тогда все заметки уходят в ленту. */
(function () {
  "use strict";
  var list = document.querySelector(".lead .lead-more");
  var spill = document.querySelector(".lead-more--spill");
  if (!list || !spill) return;

  function place() {
    var front = list.closest(".front");
    var oneColumn = !front || getComputedStyle(front).gridTemplateColumns.split(" ").length < 2;
    var limit = list.getBoundingClientRect().top + list.clientHeight;
    var items = Array.prototype.slice.call(list.children);
    var moved = items.filter(function (li) {
      return oneColumn || li.getBoundingClientRect().bottom > limit + 1;
    });
    // Не влез один — не влезут и следующие: переносим хвост целиком, порядок сохраняем.
    var cut = moved.length ? items.indexOf(moved[0]) : items.length;
    items.slice(cut).forEach(function (li) { spill.appendChild(li); });
    if (spill.children.length) spill.hidden = false;
    if (!list.children.length) list.hidden = true;
  }

  if (document.fonts && document.fonts.ready) document.fonts.ready.then(place);
  else place();
})();
