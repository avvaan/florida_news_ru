// Фото к постам ленты: открываются поверх страницы, а не в новой вкладке.
// Листать — стрелками, кнопками или свайпом; закрыть — крестиком, Esc или кликом мимо фото.
(function () {
  "use strict";
  let dialog, img, counter, prevBtn, nextBtn, items = [], index = 0, startX = null;

  function build(gallery) {
    dialog = document.createElement("dialog");
    dialog.className = "lightbox";
    dialog.innerHTML =
      '<button type="button" class="lightbox__close"></button>' +
      '<button type="button" class="lightbox__nav lightbox__nav--prev">‹</button>' +
      '<figure class="lightbox__figure"><img class="lightbox__img" alt=""></figure>' +
      '<button type="button" class="lightbox__nav lightbox__nav--next">›</button>' +
      '<p class="lightbox__counter" aria-live="polite"></p>';
    img = dialog.querySelector(".lightbox__img");
    counter = dialog.querySelector(".lightbox__counter");
    prevBtn = dialog.querySelector(".lightbox__nav--prev");
    nextBtn = dialog.querySelector(".lightbox__nav--next");
    const close = dialog.querySelector(".lightbox__close");
    close.textContent = "×";
    close.setAttribute("aria-label", gallery.dataset.lClose || "Close");
    prevBtn.setAttribute("aria-label", gallery.dataset.lPrev || "Previous");
    nextBtn.setAttribute("aria-label", gallery.dataset.lNext || "Next");
    close.addEventListener("click", () => dialog.close());
    prevBtn.addEventListener("click", () => show(index - 1));
    nextBtn.addEventListener("click", () => show(index + 1));
    // клик по тёмному фону (не по фото и не по кнопкам) закрывает
    dialog.addEventListener("click", (e) => {
      if (e.target === dialog || e.target.classList.contains("lightbox__figure")) dialog.close();
    });
    dialog.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") show(index - 1);
      if (e.key === "ArrowRight") show(index + 1);
    });
    dialog.addEventListener("touchstart", (e) => { startX = e.touches[0].clientX; }, { passive: true });
    dialog.addEventListener("touchend", (e) => {
      if (startX === null) return;
      const dx = e.changedTouches[0].clientX - startX;
      startX = null;
      if (Math.abs(dx) > 50) show(index + (dx < 0 ? 1 : -1));
    });
    dialog.addEventListener("close", () => { document.documentElement.classList.remove("lightbox-open"); img.src = ""; });
    document.body.appendChild(dialog);
  }

  function show(i) {
    if (!items.length) return;
    index = (i + items.length) % items.length;
    const a = items[index];
    img.src = a.href;
    img.alt = (a.querySelector("img") || {}).alt || "";
    const many = items.length > 1;
    prevBtn.hidden = nextBtn.hidden = counter.hidden = !many;
    counter.textContent = many ? (index + 1) + " / " + items.length : "";
  }

  document.addEventListener("click", (e) => {
    const link = e.target.closest(".post-pics[data-lightbox] a");
    if (!link || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const gallery = link.closest(".post-pics");
    if (!dialog) build(gallery);
    if (typeof dialog.showModal !== "function") return; // очень старый браузер — откроется по ссылке
    e.preventDefault();
    items = Array.from(gallery.querySelectorAll("a"));
    show(items.indexOf(link));
    document.documentElement.classList.add("lightbox-open");
    dialog.showModal();
  });
})();
