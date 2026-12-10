// The kwizlet editor works as a plain Django formset without JavaScript.
// This adds an "Add a card" button that clones the empty row, and a new
// row whenever the last one gets typed in, so it reads like a long list.
(() => {
  const rows = document.getElementById("card-rows");
  const template = document.getElementById("card-template");
  const total = document.getElementById("id_cards-TOTAL_FORMS");
  const add = document.getElementById("add-card");
  if (!rows || !template || !total || !add) return;

  function number() {
    rows.querySelectorAll("[data-card-row]").forEach((row, i) => {
      row.querySelector(".card-number").textContent = i + 1;
    });
  }

  function addRow(focus) {
    const index = Number(total.value);
    const html = template.innerHTML.replaceAll("__prefix__", String(index));
    rows.insertAdjacentHTML("beforeend", html);
    total.value = index + 1;
    number();
    const row = rows.lastElementChild;
    if (focus) row.querySelector("textarea").focus();
    return row;
  }

  add.hidden = false;
  add.addEventListener("click", () => addRow(true));
  // Typing into the last row's definition opens a fresh row below it.
  rows.addEventListener("input", (e) => {
    const row = e.target.closest("[data-card-row]");
    if (row && row === rows.lastElementChild && e.target.value) addRow(false);
  });
  // Ticking "Remove" greys the row out, so it's clear what will go.
  rows.addEventListener("change", (e) => {
    if (e.target.matches("input[type=checkbox][name$=-DELETE]")) {
      e.target.closest("[data-card-row]").classList.toggle("removing", e.target.checked);
    }
  });
  if (!rows.children.length) addRow(false);
  number();
})();
