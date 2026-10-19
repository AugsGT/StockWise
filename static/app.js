// Small page behaviour shared by all screens. Pages work without it, apart from adding rows.
(function () {
  "use strict";

  // Small screens: the menu opens from a button. Without scripts it is always shown.
  document.documentElement.classList.add("js");
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-menu]");
    if (!button) return;
    const open = document.getElementById("menu").classList.toggle("open");
    button.setAttribute("aria-expanded", String(open));
  });

  // Mark the menu entry for the current section: the longest address that this page starts with.
  let current = null;
  let length = 0;
  document.querySelectorAll(".menu .menu-group a").forEach((link) => {
    [link.getAttribute("href"), link.dataset.also].forEach((path) => {
      if (!path) return;
      const matches = path === "/" ? location.pathname === "/" : location.pathname.startsWith(path);
      if (matches && path.length > length) {
        current = link;
        length = path.length;
      }
    });
  });
  if (current) current.setAttribute("aria-current", "page");

  // Ask before a consequential action. data-confirm goes on a button or a form.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-confirm]");
    if (button && !window.confirm(button.dataset.confirm)) event.preventDefault();
  });

  document.addEventListener("submit", (event) => {
    const question = event.target.dataset.confirm;
    if (question && !window.confirm(question)) event.preventDefault();
  });

  document.addEventListener("click", (event) => {
    if (event.target.closest("[data-print]")) window.print();
  });

  // A form that costs money to send is sent once.
  document.addEventListener("submit", (event) => {
    if (!event.target.matches("form[data-once]")) return;
    if (event.target.dataset.sent) event.preventDefault();
    event.target.dataset.sent = "yes";
    event.target.querySelector("button").disabled = true;
    const working = document.querySelector("[data-working]");
    if (working) working.hidden = false;
  });

  // Repeating form lines: add an empty row, copy a row for another batch, or remove one.
  document.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-row]");
    if (!button) return;
    const form = button.closest("form");
    const body = form.querySelector("table.rows tbody");
    const action = button.dataset.row;
    const row = action === "add" ? body.lastElementChild : button.closest("tr");
    if (action === "remove") {
      if (body.children.length > 1) row.remove();
      else row.querySelectorAll("input:not([type=hidden]), select").forEach((item) => { item.value = ""; });
      return;
    }
    const copy = row.cloneNode(true);
    const keep = action === "copy" ? ["line-po_line_id", "line-product_id", "line-unit_cost"] : [];
    copy.querySelectorAll("input, select").forEach((item) => {
      if (keep.includes(item.name)) item.value = row.querySelector("[name='" + item.name + "']").value;
      else item.value = "";
    });
    row.after(copy);
  });
})();
