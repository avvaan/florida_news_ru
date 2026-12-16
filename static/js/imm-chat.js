/* Иммиграционный помощник как чат: лента прокручена к последнему сообщению, Enter отправляет (Shift+Enter —
   новая строка), после отправки сразу видно свой вопрос и «Помощник печатает…», пока сервер готовит ответ. */
(function () {
  var log = document.querySelector("[data-chat-log]");
  var form = document.querySelector("[data-chat-form]");
  if (!log || !form) return;
  var box = form.querySelector("textarea");
  var send = form.querySelector(".imm-ask__send");

  if (!location.hash || location.hash === "#chat") log.scrollTop = log.scrollHeight;
  else {
    var target = document.getElementById(location.hash.slice(1));
    if (target && log.contains(target)) log.scrollTop = target.offsetTop - log.offsetTop - 8;
  }

  function bubble(cls, text) {
    var row = document.createElement("div");
    row.className = "imm-row imm-row--" + cls;
    var p = document.createElement("p");
    p.className = "imm-bubble imm-bubble--" + cls;
    p.textContent = text;
    row.appendChild(p);
    log.appendChild(row);
    return p;
  }

  box.addEventListener("keydown", function (e) {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      if (form.requestSubmit) form.requestSubmit(send); else send.click();
    }
  });

  form.addEventListener("submit", function () {
    var text = box.value.trim();
    if (!text) return;
    bubble("me", text);
    var typing = bubble("bot", form.dataset.typing || "…");
    typing.classList.add("imm-bubble--typing");
    log.scrollTop = log.scrollHeight;
    send.disabled = true;
    box.readOnly = true;
  });
})();
