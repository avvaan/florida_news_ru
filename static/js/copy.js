// Кнопка «Скопировать» у готовых текстов в гайдах (блок «>>» в разметке). Без JS кнопка скрыта.
document.querySelectorAll("[data-copy]").forEach((btn) => {
  if (!navigator.clipboard) return;
  btn.hidden = false;
  btn.addEventListener("click", async () => {
    const text = btn.parentElement.querySelector("blockquote").innerText.trim();
    try {
      await navigator.clipboard.writeText(text);
      btn.textContent = "Скопировано ✓";
    } catch {
      btn.textContent = "Не удалось — выделите текст";
    }
    setTimeout(() => { btn.textContent = "Скопировать"; }, 2500);
  });
});
