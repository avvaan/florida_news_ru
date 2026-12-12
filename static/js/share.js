// «Поделиться» под заметкой: на телефоне — системное меню (navigator.share), иначе копирование ссылки.
document.querySelectorAll(".share__copy").forEach((btn) => {
  const url = btn.dataset.url;
  const title = btn.dataset.title;
  if (!navigator.share && !navigator.clipboard) return;
  btn.hidden = false;
  if (navigator.share) btn.textContent = document.documentElement.lang === "uk" ? "Інші застосунки" : "Другие приложения";
  btn.addEventListener("click", async () => {
    if (navigator.share) {
      try { await navigator.share({ url, title }); } catch (e) { /* отмена — не ошибка */ }
      return;
    }
    await navigator.clipboard.writeText(url);
    btn.textContent = btn.dataset.done;
  });
});
