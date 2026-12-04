/*
 * Datas no formato brasileiro (dd/mm/aaaa).
 *
 * O <input type="date"> do navegador mostra a data no idioma do navegador/Windows
 * (em inglês vira mm/dd/aaaa) e a página não consegue mudar isso. Aqui cada campo
 * de data vira um campo de texto com máscara dd/mm/aaaa, e o campo original fica
 * escondido guardando o valor em ISO (aaaa-mm-dd) — então o servidor e os scripts
 * das páginas continuam lendo/gravando `.value` como sempre.
 */
(function () {
  var getSet = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  var pad = function (n) { return String(n).padStart(2, '0'); };

  function paraBR(iso) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || '');
    return m ? m[3] + '/' + m[2] + '/' + m[1] : '';
  }

  function paraISO(br) {
    var m = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(br);
    if (!m) return null;
    var d = +m[1], mo = +m[2], y = +m[3];
    var dt = new Date(y, mo - 1, d);
    if (dt.getFullYear() !== y || dt.getMonth() !== mo - 1 || dt.getDate() !== d) return null;
    return y + '-' + pad(mo) + '-' + pad(d);
  }

  document.querySelectorAll('input[type="date"]').forEach(function (el) {
    var min = el.getAttribute('min') || '';
    var max = el.getAttribute('max') || '';
    var txt = document.createElement('input');
    txt.type = 'text';
    txt.inputMode = 'numeric';
    txt.maxLength = 10;
    txt.placeholder = 'dd/mm/aaaa';
    txt.autocomplete = 'off';
    txt.className = el.className;
    txt.style.cssText = el.style.cssText;
    txt.required = el.required;
    txt.value = paraBR(getSet.get.call(el));
    el.after(txt);

    el.type = 'hidden';
    el.removeAttribute('required');

    function sincronizar() {
      if (!txt.value) {
        getSet.set.call(el, '');
        txt.setCustomValidity('');
        return;
      }
      var iso = paraISO(txt.value);
      if (!iso || (min && iso < min) || (max && iso > max)) {
        getSet.set.call(el, '');
        txt.setCustomValidity(iso && min && iso < min ? 'Essa data já passou.' : 'Data inválida. Use dd/mm/aaaa.');
        return;
      }
      txt.setCustomValidity('');
      getSet.set.call(el, iso);
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }

    txt.addEventListener('input', function () {
      var d = txt.value.replace(/\D/g, '').slice(0, 8);
      if (d.length > 4) txt.value = d.slice(0, 2) + '/' + d.slice(2, 4) + '/' + d.slice(4);
      else if (d.length > 2) txt.value = d.slice(0, 2) + '/' + d.slice(2);
      else txt.value = d;
      sincronizar();
    });

    // Scripts da página que fazem `campo.value = 'aaaa-mm-dd'` continuam funcionando.
    Object.defineProperty(el, 'value', {
      configurable: true,
      get: function () { return getSet.get.call(el); },
      set: function (v) {
        getSet.set.call(el, v);
        txt.value = paraBR(v);
        txt.setCustomValidity('');
      }
    });

    // Esconder/mostrar o campo original (classe d-none) vale para o novo também.
    function espelharClasse() { txt.classList.toggle('d-none', el.classList.contains('d-none')); }
    new MutationObserver(espelharClasse).observe(el, { attributes: true, attributeFilter: ['class'] });
    espelharClasse();
  });

  /*
   * Data e hora juntos (<input type="datetime-local">): o navegador mostra AM/PM conforme o
   * Windows. Vira dois campos de texto, "dd/mm/aaaa" e "HH:MM" (24h, máscara do mascaras.js),
   * e o original fica escondido guardando "aaaa-mm-ddTHH:MM" para o servidor e os scripts.
   */
  var getSetDT = getSet;
  document.querySelectorAll('input[type="datetime-local"]').forEach(function (el) {
    var caixa = document.createElement('div');
    caixa.className = 'd-flex gap-2 dt-br';
    var dia = document.createElement('input');
    dia.type = 'text'; dia.inputMode = 'numeric'; dia.maxLength = 10; dia.placeholder = 'dd/mm/aaaa';
    dia.autocomplete = 'off'; dia.className = el.className; dia.style.flex = '1 1 60%';
    var hora = document.createElement('input');
    hora.type = 'text'; hora.inputMode = 'numeric'; hora.maxLength = 5; hora.placeholder = '14:00';
    hora.autocomplete = 'off'; hora.className = el.className; hora.style.flex = '1 1 40%';
    hora.setAttribute('data-mascara', 'hora');
    dia.required = hora.required = el.required;
    caixa.appendChild(dia); caixa.appendChild(hora);
    el.after(caixa);
    el.type = 'hidden';
    el.removeAttribute('required');

    function mostrar(v) {
      var m = /^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})/.exec(v || '');
      dia.value = m ? paraBR(m[1]) : '';
      hora.value = m ? m[2] : '';
      dia.setCustomValidity(''); hora.setCustomValidity('');
    }
    function sincronizar() {
      if (!dia.value && !hora.value) { getSetDT.set.call(el, ''); dia.setCustomValidity(''); return; }
      var iso = paraISO(dia.value);
      var h = /^([01]\d|2[0-3]):[0-5]\d$/.test(hora.value) ? hora.value : null;
      dia.setCustomValidity(iso ? '' : 'Data inválida. Use dd/mm/aaaa.');
      if (!iso || !h) { getSetDT.set.call(el, ''); return; }
      getSetDT.set.call(el, iso + 'T' + h);
      el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
    }
    mostrar(getSetDT.get.call(el));
    dia.addEventListener('input', function () {
      var d = dia.value.replace(/\D/g, '').slice(0, 8);
      if (d.length > 4) dia.value = d.slice(0, 2) + '/' + d.slice(2, 4) + '/' + d.slice(4);
      else if (d.length > 2) dia.value = d.slice(0, 2) + '/' + d.slice(2);
      else dia.value = d;
      sincronizar();
    });
    hora.addEventListener('input', sincronizar);
    hora.addEventListener('change', sincronizar);
    hora.addEventListener('blur', function () { setTimeout(sincronizar, 0); });
    if (el.form) el.form.addEventListener('submit', sincronizar, true);

    Object.defineProperty(el, 'value', {
      configurable: true,
      get: function () { return getSetDT.get.call(el); },
      set: function (v) { getSetDT.set.call(el, v); mostrar(v); }
    });
    function espelharClasse() { caixa.classList.toggle('d-none', el.classList.contains('d-none')); }
    new MutationObserver(espelharClasse).observe(el, { attributes: true, attributeFilter: ['class'] });
    espelharClasse();
  });
})();
