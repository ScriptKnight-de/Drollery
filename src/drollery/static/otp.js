// A six-digit code that arrives in one go (pasted, or filled in by the password manager or the phone) is sent at once.
// Typed digit by digit it is not: backup codes are longer and can begin with six digits, so those still want Enter.
(function () {
  document.querySelectorAll("input[autocomplete=one-time-code]").forEach(function (field) {
    var before = field.value.length;
    field.addEventListener("input", function () {
      var whole = before === 0 && /^\s*\d{3} ?\d{3}\s*$/.test(field.value);
      before = field.value.length;
      if (whole && field.form.requestSubmit) field.form.requestSubmit();
    });
  });
})();
