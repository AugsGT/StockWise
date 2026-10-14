// Point of sale. The server prices and validates everything; this only collects the cart.
(function () {
  "use strict";

  const root = document.getElementById("pos");
  const csrf = root.querySelector("input[name=csrfmiddlewaretoken]").value;
  const pendingKey = "pos-pending-" + root.dataset.user;
  const el = (id) => document.getElementById(id);

  let cart = [];        // {product_id, name, qty, discount, step}
  let quote = null;     // the server's prices for exactly the current cart
  let quoteNumber = 0;  // ignores answers to older quote requests
  let pending = null;   // a sale that was sent but not confirmed: {key, body}
  let busy = false;

  function show(text, kind) {
    const box = el("pos-message");
    box.textContent = text;
    box.className = "message " + (kind || "");
    box.hidden = !text;
  }

  // Throws {network: true} when we cannot know whether the server acted.
  async function api(path, body, headers) {
    const options = { credentials: "same-origin", headers: Object.assign({}, headers) };
    if (body) {
      options.method = "POST";
      options.body = JSON.stringify(body);
      options.headers["Content-Type"] = "application/json";
      options.headers["X-CSRFToken"] = csrf;
    }
    let response, data;
    try {
      response = await fetch("/api/v1" + path, options);
      data = await response.json();
    } catch (error) {
      throw { network: true, message: "No answer from the server." };
    }
    if (!response.ok) {
      const problem = data.error || { message: "The request failed." };
      problem.network = response.status >= 500;
      throw problem;
    }
    return data;
  }

  function node(tag, text, className) {
    const item = document.createElement(tag);
    if (text !== undefined) item.textContent = text;
    if (className) item.className = className;
    return item;
  }

  function input(value, label, onChange) {
    const item = node("input");
    item.value = value;
    item.size = 7;
    item.inputMode = "decimal";
    item.setAttribute("aria-label", label);
    item.disabled = Boolean(pending);
    item.addEventListener("change", () => onChange(item.value.trim()));
    return item;
  }

  function draw() {
    const body = el("cart");
    body.replaceChildren();
    cart.forEach((line, index) => {
      const priced = quote && quote.lines[index];
      const row = node("tr");
      row.append(node("td", line.name));
      row.append(node("td", priced ? priced.unit_price : "…", "num"));
      const qty = node("td");
      qty.append(input(line.qty, "Quantity of " + line.name, (value) => { line.qty = value; changed(); }));
      row.append(qty);
      const discount = node("td");
      discount.append(input(line.discount, "Discount on " + line.name, (value) => { line.discount = value; changed(); }));
      row.append(discount);
      row.append(node("td", priced ? priced.line_total : "…", "num"));
      const remove = node("button", "Remove", "plain");
      remove.type = "button";
      remove.disabled = Boolean(pending);
      remove.addEventListener("click", () => { cart.splice(index, 1); changed(); });
      const last = node("td");
      last.append(remove);
      row.append(last);
      body.append(row);
    });
    el("empty").hidden = cart.length > 0;
    el("subtotal").textContent = quote ? quote.subtotal : "0.00";
    el("discount-total").textContent = quote ? quote.discount_total : "0.00";
    el("tax-total").textContent = quote ? quote.tax_total : "0.00";
    el("tax-label").textContent = quote && quote.prices_include_tax ? "Tax (included)" : "Tax";
    el("grand-total").textContent = quote ? quote.grand_total : "0.00";
    el("pay").disabled = busy || Boolean(pending) || !quote || cart.length === 0;
    el("retry").hidden = !pending;
    el("retry").disabled = busy;
    el("scan").disabled = Boolean(pending);
    drawChange();
  }

  function payments() {
    const rows = Array.from(root.querySelectorAll(".payment"));
    return rows.map((row) => ({
      method: row.querySelector(".method").value,
      amount: row.querySelector(".amount").value.trim() || (rows.length === 1 && quote ? quote.grand_total : ""),
      reference: row.querySelector(".reference").value.trim(),
    })).filter((payment) => payment.amount !== "");
  }

  // Money is compared in whole cents so that rounding cannot creep in.
  const cents = (text) => Math.round(Number(text) * 100);

  function drawChange() {
    const box = el("change");
    box.hidden = true;
    if (!quote || !cart.length) return;
    const paid = payments().reduce((sum, p) => sum + cents(p.amount), 0);
    const change = paid - cents(quote.grand_total);
    if (Number.isFinite(change) && change > 0) {
      box.textContent = "Change: " + (change / 100).toFixed(2);
      box.hidden = false;
    }
  }

  async function changed() {
    quote = null;
    const mine = ++quoteNumber;
    draw();
    if (!cart.length) { show(""); return; }
    try {
      const result = await api("/sales/quote", {
        lines: cart.map((line) => ({ product_id: line.product_id, qty: line.qty, discount: line.discount })),
      });
      if (mine !== quoteNumber) return;
      quote = result;
      show("");
    } catch (error) {
      if (mine !== quoteNumber) return;
      show(error.message, "error");
    }
    draw();
  }

  function add(product) {
    el("results").replaceChildren();
    if (product.status !== "ACTIVE" && product.status !== "DISCONTINUED") {
      show(product.name + " is not on sale.", "error");
      return;
    }
    const line = cart.find((item) => item.product_id === product.id);
    // A second scan of a counted item adds one; weighed items are edited by hand.
    if (line && product.decimal_places === 0) {
      line.qty = String((Number(line.qty) || 0) + 1);
    } else if (!line) {
      cart.push({ product_id: product.id, name: product.name, qty: "1", discount: "" });
    }
    el("scan").value = "";
    el("scan").focus();
    changed();
  }

  function listResults(items) {
    const list = el("results");
    list.replaceChildren();
    items.forEach((product) => {
      const button = node("button", product.name + " (" + product.sku + ") " + product.sell_price +
        ", " + Number(product.available) + " " + product.unit + " available", "plain");
      button.type = "button";
      button.addEventListener("click", () => add(product));
      const item = node("li");
      item.append(button);
      list.append(item);
    });
  }

  el("scan-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = el("scan").value.trim();
    if (!text || pending) return;
    // Take the code now, so the next scan starts with an empty box.
    el("scan").value = "";
    show("Searching…");
    try {
      try {
        add(await api("/products/lookup?code=" + encodeURIComponent(text)));
        return;
      } catch (error) {
        if (error.code !== "NOT_FOUND") throw error;
      }
      const found = await api("/products?status=ACTIVE&q=" + encodeURIComponent(text));
      if (found.items.length === 0) {
        el("results").replaceChildren();
        show("Nothing matches “" + text + "”.", "error");
        return;
      }
      show("");
      listResults(found.items);
    } catch (error) {
      show(error.message, "error");
    }
  });

  function newKey() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
  }

  function remember(sale) {
    pending = sale;
    try {
      if (sale) sessionStorage.setItem(pendingKey, JSON.stringify(sale));
      else sessionStorage.removeItem(pendingKey);
    } catch (error) { /* retry still works until the page is closed */ }
  }

  async function send() {
    busy = true;
    show("Saving the sale…");
    draw();
    try {
      const sale = await api("/sales", pending.body, { "Idempotency-Key": pending.key });
      remember(null);
      window.location.assign("/sales/" + sale.id + "/receipt/");
      return;
    } catch (error) {
      if (error.network) {
        show(error.message + " The sale may or may not be saved. Press “Try the same sale again”: " +
          "it cannot be recorded twice.", "error");
      } else {
        // The server refused it, so nothing was saved.
        remember(null);
        busy = false;
        if (error.code === "PRICE_CHANGED") await changed();
        show(error.message, "error");
      }
    }
    busy = false;
    draw();
  }

  el("pay").addEventListener("click", () => {
    if (!quote || busy || pending) return;
    remember({
      key: newKey(),
      body: {
        lines: cart.map((line, index) => ({
          product_id: line.product_id, qty: line.qty, discount: line.discount,
          expected_price: quote.lines[index].unit_price,
        })),
        payments: payments(),
      },
    });
    send();
  });

  el("retry").addEventListener("click", () => { if (pending && !busy) send(); });

  el("clear").addEventListener("click", () => {
    if (pending && !window.confirm("This sale may already be saved. Check Sales before selling it again. Clear anyway?")) return;
    if (!pending && cart.length && !window.confirm("Clear the cart?")) return;
    remember(null);
    cart = [];
    el("results").replaceChildren();
    changed();
  });

  el("add-payment").addEventListener("click", () => {
    const first = root.querySelector(".payment");
    const copy = first.cloneNode(true);
    copy.querySelectorAll("input").forEach((item) => { item.value = ""; });
    const remove = node("button", "Remove payment", "plain");
    remove.type = "button";
    remove.addEventListener("click", () => { copy.remove(); drawChange(); });
    copy.append(remove);
    el("add-payment").before(copy);
    root.querySelectorAll(".amount").forEach((item) => { item.placeholder = "Amount"; });
  });

  el("payments").addEventListener("input", drawChange);

  try {
    pending = JSON.parse(sessionStorage.getItem(pendingKey));
  } catch (error) {
    pending = null;
  }
  if (pending) {
    show("A sale was sent but not confirmed. Press “Try the same sale again” to finish it.", "error");
  }
  draw();
})();
