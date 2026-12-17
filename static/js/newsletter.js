/* Форма рассылки: берёт одноразовый ключ, когда читатель начал её заполнять (newsletter/guard.py).
   Боты, которые отправляют форму без браузера, ключа не получают. */
(function () {
  var WAIT = 2200; // сервер принимает ключ не раньше чем через 2 секунды
  var FRESH = 60 * 60 * 1000;
  var TIMEOUT = 8000;

  function setup(form) {
    if (form.dataset.ready) return;
    form.dataset.ready = "1";
    var button = form.querySelector("button[type=submit]");
    var request = null;
    var requestedAt = 0;

    function ask() {
      if (request && Date.now() - requestedAt < FRESH) return request;
      requestedAt = Date.now();
      request = navigator.webdriver ? Promise.reject(new Error("webdriver")) : Promise.race([
        fetch(form.dataset.keyUrl, {
          method: "POST",
          credentials: "same-origin",
          headers: { "X-CSRFToken": form.csrfmiddlewaretoken.value }
        }).then(function (r) {
          if (!r.ok) throw new Error(r.status);
          return r.json();
        }),
        new Promise(function (_, reject) { setTimeout(reject, TIMEOUT); })
      ]).then(function (data) {
        form.elements.key.value = data.key;
        return Date.now();
      });
      request.catch(function () { request = null; });
      return request;
    }

    form.addEventListener("focusin", ask);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (button.disabled) return;
      button.disabled = true;
      try { form.elements.vid.value = localStorage.getItem("fr_vid") || ""; } catch (e) { /* хранилище закрыто */ }
      function send() { form.submit(); } // без ключа сервер вернёт форму с объяснением
      ask().then(function (gotAt) {
        setTimeout(send, Math.max(0, WAIT - (Date.now() - gotAt)));
      }, send);
    });
    // Вернулись кнопкой «Назад»: прежний ключ уже использован
    window.addEventListener("pageshow", function (event) {
      if (!event.persisted) return;
      request = null;
      form.elements.key.value = "";
      button.disabled = false;
    });
  }

  document.querySelectorAll(".newsletter-form").forEach(setup);
})();
