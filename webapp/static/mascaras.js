/*
 * Máscaras automáticas em todo o sistema (equipe, portal do tutor e pré-cadastro).
 *
 *   CPF        000.000.000-00        (com mais de 11 dígitos vira CNPJ 00.000.000/0000-00)
 *   Celular    (83) 99666-6285       (10 dígitos: (83) 3222-1100)
 *   CEP        58000-000
 *   Horário    sempre 24h: digitou "14" e saiu do campo → 14:00; "930" → 09:30; "1430" → 14:30
 *
 * Reconhece o campo pelo nome (cpf, celular, telefone, fone, phone, mobile, whatsapp, cep,
 * hora, horario, *_hora, *_time), pelo type ("tel", "time") ou por data-mascara="cpf|fone|cep|hora".
 * data-mascara="nao" desliga. Funciona também nos campos criados depois que a página abriu.
 * O <input type="time"> vira texto com máscara: ele segue o idioma do Windows e pode
 * mostrar AM/PM; o valor enviado continua "HH:MM".
 */
(function () {
  function dig(v) { return String(v || '').replace(/\D/g, ''); }

  function cpf(v) {
    var d = dig(v).slice(0, 14);
    if (d.length <= 11) {
      return d.replace(/^(\d{3})(\d)/, '$1.$2').replace(/^(\d{3})\.(\d{3})(\d)/, '$1.$2.$3')
              .replace(/\.(\d{3})(\d{1,2})$/, '.$1-$2');
    }
    return d.replace(/^(\d{2})(\d)/, '$1.$2').replace(/^(\d{2})\.(\d{3})(\d)/, '$1.$2.$3')
            .replace(/\.(\d{3})(\d)/, '.$1/$2').replace(/(\d{4})(\d{1,2})$/, '$1-$2');
  }

  function fone(v) {
    var d = dig(v);
    if (d.length > 11 && d.indexOf('55') === 0) d = d.slice(2);   // +55 colado
    d = d.slice(0, 11);
    if (!d) return '';
    if (d.length <= 2) return '(' + d;
    var ddd = d.slice(0, 2), r = d.slice(2);
    if (r.length <= 4) return '(' + ddd + ') ' + r;
    var corte = r.length === 9 ? 5 : 4;            // 9 dígitos: celular; 8: fixo
    return '(' + ddd + ') ' + r.slice(0, corte) + '-' + r.slice(corte);
  }

  function cep(v) {
    var d = dig(v).slice(0, 8);
    return d.length > 5 ? d.slice(0, 5) + '-' + d.slice(5) : d;
  }

  // Enquanto digita: só números e ":"; coloca ":" depois da hora.
  function horaDigitando(v) {
    var s = String(v || '').replace(/[^\d:hH]/g, '').replace(/[hH]/g, ':');
    if (s.indexOf(':') === -1) {
      var d = dig(s).slice(0, 4);
      if (d.length <= 2) return d;
      // 3 dígitos: "143" → 14:3 (vai virar 14:30); "930" → 9:30 (93 não é hora)
      if (d.length === 3 && +d.slice(0, 2) > 23) return d[0] + ':' + d.slice(1);
      return d.slice(0, 2) + ':' + d.slice(2);
    }
    var p = s.split(':'), h = dig(p[0]), m = dig(p.slice(1).join(''));
    if (h.length === 2 && +h > 23) { var t = h + m; return t[0] + ':' + t.slice(1, 3); }   // "93:0" → 9:30
    return h.slice(0, 2) + ':' + m.slice(0, 2);
  }

  // Ao sair do campo: completa para HH:MM ("14" → 14:00, "9" → 09:00, "930" → 09:30).
  function horaFinal(v) {
    var s = String(v || '').trim();
    if (!s) return { txt: '', ok: true };
    var h, m;
    if (s.indexOf(':') !== -1) {
      var p = s.split(':'); h = dig(p[0]); m = dig(p.slice(1).join(''));
      if (h.length === 2 && +h > 23) { var t = h + m; h = t[0]; m = t.slice(1, 3); }   // "93:0" → 09:30
      if (m.length === 1) m = m + '0';
    } else {
      var d = dig(s);
      if (d.length <= 2) { h = d; m = '00'; }
      else if (d.length === 3) { h = d.slice(0, 1); m = d.slice(1); }
      else { h = d.slice(0, 2); m = d.slice(2, 4); }
    }
    if (!m) m = '00';
    if (h === '' || +h > 23 || +m > 59) return { txt: s, ok: false };
    return { txt: ('0' + (+h)).slice(-2) + ':' + ('0' + (+m)).slice(-2), ok: true };
  }

  var RE = {
    cpf: /(^|_)(cpf|cpf_cnpj|documento)($|_|\[)/i,
    fone: /(celular|telefone|fone|phone|mobile|whats)/i,
    cep: /(^|_)(cep|zip_code|zip)($|_)/i,
    hora: /(^|_)(hora|horario|time)($|_|\[)|_hora$|hora_/i
  };

  function tipo(el) {
    if (!el || el.tagName !== 'INPUT') return null;
    var m = el.getAttribute('data-mascara');
    if (m === 'nao') return null;
    if (m) return m;
    var t = (el.getAttribute('type') || 'text').toLowerCase();
    if (t === 'time') return 'hora';
    if (['text', 'tel', 'search', ''].indexOf(t) === -1) return null;
    var n = (el.name || el.id || '');
    if (RE.cpf.test(n)) return 'cpf';
    if (RE.cep.test(n)) return 'cep';
    if (t === 'tel' || RE.fone.test(n)) return 'fone';
    if (RE.hora.test(n)) return 'hora';
    return null;
  }

  function preparar(el) {
    var k = tipo(el);
    if (!k || el.__mascara) return;
    el.__mascara = k;
    if (k === 'hora' && (el.getAttribute('type') || '').toLowerCase() === 'time') {
      var v = el.value;
      el.setAttribute('type', 'text');
      el.value = v ? v.slice(0, 5) : '';
      if (!el.placeholder) el.placeholder = '14:00';
    }
    el.setAttribute('inputmode', 'numeric');
    if (k === 'hora') { el.setAttribute('maxlength', '5'); el.setAttribute('autocomplete', 'off'); }
    if (k === 'cpf') el.setAttribute('maxlength', '18');
    if (k === 'fone') el.setAttribute('maxlength', '16');
    if (k === 'cep') el.setAttribute('maxlength', '9');
    // Formata o que já veio preenchido do banco.
    if (el.value) {
      if (k === 'cpf') el.value = cpf(el.value);
      else if (k === 'fone') el.value = fone(el.value);
      else if (k === 'cep') el.value = cep(el.value);
      else if (k === 'hora') { var r = horaFinal(el.value); if (r.ok) el.value = r.txt; }
    }
  }

  function aplicar(el, final) {
    var k = el.__mascara;
    if (!k) return;
    var antes = el.value, depois;
    if (k === 'cpf') depois = cpf(antes);
    else if (k === 'fone') depois = fone(antes);
    else if (k === 'cep') depois = cep(antes);
    else if (k === 'hora') {
      if (final) {
        var r = horaFinal(antes);
        depois = r.txt;
        el.classList.toggle('is-invalid', !r.ok);
        el.setCustomValidity(r.ok ? '' : 'Horário de 00:00 a 23:59, ex.: 14:00');
      } else {
        depois = horaDigitando(antes);
        el.classList.remove('is-invalid');
        el.setCustomValidity('');
      }
    }
    if (depois !== antes) {
      el.value = depois;
      try { el.setSelectionRange(depois.length, depois.length); } catch (e) {}
      if (final) el.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }

  function varrer(raiz) {
    (raiz || document).querySelectorAll('input').forEach(preparar);
  }

  document.addEventListener('focusin', function (e) { preparar(e.target); });
  document.addEventListener('input', function (e) {
    preparar(e.target);
    if (e.target.__mascara && !(e.inputType || '').startsWith('delete')) aplicar(e.target, false);
  });
  document.addEventListener('focusout', function (e) { if (e.target.__mascara) aplicar(e.target, true); });
  // Antes de enviar, completa os horários que ainda estão em foco ("14" → 14:00).
  document.addEventListener('submit', function (e) {
    e.target.querySelectorAll && e.target.querySelectorAll('input').forEach(function (el) {
      if (el.__mascara === 'hora') aplicar(el, true);
    });
  }, true);

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function () { varrer(); });
  else varrer();
  new MutationObserver(function (ms) {
    ms.forEach(function (m) { m.addedNodes.forEach(function (n) { if (n.nodeType === 1) varrer(n); }); });
  }).observe(document.documentElement, { childList: true, subtree: true });

  window.Mascaras = { cpf: cpf, fone: fone, cep: cep, hora: function (v) { return horaFinal(v).txt; } };
})();
