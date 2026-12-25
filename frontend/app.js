// =====================================================================
// 1. Helpers
// =====================================================================
const $ = (id) => document.getElementById(id);
const rs = (paise) => "₹" + (paise / 100).toFixed(2);               // 49900 -> ₹499.00
const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>             // stops text from becoming HTML (XSS)
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let tokens = JSON.parse(localStorage.getItem("tokens") || "null");  // { access, refresh }
let me = null;                                                      // { id, email, role }

function say(text, isError = false) {
  $("msg").textContent = text;
  $("msg").className = isError ? "error" : "ok";
}

// Turns the API's error shapes into one readable line.
function errorText(data, status) {
  const d = data && data.detail;
  if (!d) return "Error " + status;
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((e) => e.loc.slice(1).join(".") + ": " + e.msg).join("; ");
  return d.message + " " + JSON.stringify(d.items || "");          // stock error
}

// ONE function that talks to the backend. Adds the login token, handles errors,
// and if the token expired (401) it uses the refresh token once and retries.
async function api(method, path, body, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (tokens) headers.Authorization = "Bearer " + tokens.access;

  let payload;
  if (body && opts.form) payload = new URLSearchParams(body);       // login needs form data
  else if (body) { headers["Content-Type"] = "application/json"; payload = JSON.stringify(body); }

  const res = await fetch(path, { method, headers, body: payload });

  if (res.status === 401 && tokens && !opts.retried && (await refreshTokens()))
    return api(method, path, body, { ...opts, retried: true });

  if (res.status === 204) return null;
  const data = await res.json().catch(() => null);
  if (!res.ok) throw new Error(errorText(data, res.status));
  return data;
}

// Runs an action and shows any error in the message bar.
async function run(fn) {
  try { await fn(); } catch (e) { say(e.message, true); }
}

// =====================================================================
// 2. Login / register / logout
// =====================================================================
function saveTokens(data) {
  tokens = { access: data.access_token, refresh: data.refresh_token };
  localStorage.setItem("tokens", JSON.stringify(tokens));
}

async function refreshTokens() {
  const res = await fetch("/auth/refresh", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ refresh_token: tokens.refresh }),
  });
  if (!res.ok) { logout(); return false; }
  saveTokens(await res.json());
  return true;
}

function doLogin() {
  run(async () => {
    tokens = null;                                                  // don't send an old token
    saveTokens(await api("POST", "/auth/login",
      { username: $("email").value, password: $("password").value }, { form: true }));
    say("");
    await start();
  });
}

function doRegister() {
  run(async () => {
    await api("POST", "/auth/register", { email: $("email").value, password: $("password").value });
    say("Registered. Logging you in…");
    doLogin();
  });
}

function logout() {
  tokens = null; me = null;
  localStorage.removeItem("tokens");
  $("app").hidden = true; $("who").hidden = true; $("authBox").hidden = false;
}

// Called after login (or on page load if we already have a token).
async function start() {
  me = await api("GET", "/auth/me");
  $("whoText").textContent = `${me.email} (${me.role})`;
  $("authBox").hidden = true; $("who").hidden = false; $("app").hidden = false;
  $("navStaff").hidden = !["support", "admin"].includes(me.role);   // staff tab: support + admin
  $("navAdmin").hidden = me.role !== "admin";                       // admin tab: admin only
  show("shop");
}

// =====================================================================
// 3. Tabs
// =====================================================================
const loaders = { shop: loadProducts, cart: loadCart, orders: loadOrders, staff: loadTickets, chat: () => {}, admin: () => {} };

function show(tab) {
  document.querySelectorAll("main > section").forEach((s) => (s.hidden = s.id !== "tab-" + tab));
  document.querySelectorAll("nav button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  run(loaders[tab]);
}

// =====================================================================
// 4. Shop (products)  ->  GET /products
// =====================================================================
async function loadProducts() {
  const products = await api("GET", "/products");
  const isAdmin = me.role === "admin";
  $("products").innerHTML = products.length ? `<table>
    <tr><th>Name</th><th>Price</th><th>In stock</th><th></th></tr>
    ${products.map((p) => `<tr>
      <td>${esc(p.name)}</td><td>${rs(p.price_paise)}</td><td>${p.stock}</td>
      <td>
        <input id="q${p.id}" type="number" value="1" min="1">
        <button onclick="addToCart(${p.id})">Add to cart</button>
        ${isAdmin ? `<button class="ghost" onclick="setStock(${p.id})">Set stock</button>
                     <button class="danger" onclick="removeProduct(${p.id})">Remove</button>` : ""}
      </td></tr>`).join("")}
  </table>` : "<p>No products yet.</p>";
}

function addToCart(id) {
  run(async () => {
    await api("POST", "/cart/items", { product_id: id, quantity: +$("q" + id).value });
    say("Added to cart.");
  });
}

function setStock(id) {                                             // admin: PATCH /products/{id}
  const stock = prompt("New stock amount?");
  if (stock === null) return;
  run(async () => { await api("PATCH", "/products/" + id, { stock: +stock }); say("Stock updated."); loadProducts(); });
}

function removeProduct(id) {                                        // admin: DELETE /products/{id}
  if (!confirm("Remove this product?")) return;
  run(async () => { await api("DELETE", "/products/" + id); say("Product removed."); loadProducts(); });
}

// =====================================================================
// 5. Cart + checkout  ->  /cart, POST /checkout
// =====================================================================
async function loadCart() {
  const cart = await api("GET", "/cart");
  if (!cart.items.length) { $("cart").innerHTML = "<p>Your cart is empty.</p>"; return; }
  $("cart").innerHTML = `<table>
    <tr><th>Item</th><th>Price</th><th>Qty</th><th>Total</th><th></th></tr>
    ${cart.items.map((i) => `<tr>
      <td>${esc(i.name)}</td><td>${rs(i.unit_price_paise)}</td>
      <td><input id="c${i.product_id}" type="number" min="1" value="${i.quantity}"></td>
      <td>${rs(i.line_total_paise)}</td>
      <td><button class="ghost" onclick="updateQty(${i.product_id})">Update</button>
          <button class="danger" onclick="removeFromCart(${i.product_id})">Remove</button></td></tr>`).join("")}
    <tr><th colspan="3">Total</th><th colspan="2">${rs(cart.total_paise)}</th></tr>
  </table>
  <div class="row" style="margin-top:12px">
    <button id="checkoutBtn" onclick="checkout()">Checkout</button>
    <button class="ghost" onclick="clearCart()">Empty cart</button>
  </div>`;
}

const updateQty = (id) => run(async () => { await api("PATCH", "/cart/items/" + id, { quantity: +$("c" + id).value }); loadCart(); });
const removeFromCart = (id) => run(async () => { await api("DELETE", "/cart/items/" + id); loadCart(); });
const clearCart = () => run(async () => { await api("DELETE", "/cart"); loadCart(); });

// The Idempotency-Key identifies ONE checkout attempt. We keep the same key until it succeeds,
// so a double click or a retry after a network error can never create two orders.
let checkoutKey = null;
const newKey = () => (crypto.randomUUID ? crypto.randomUUID() : Date.now() + "-" + Math.random().toString(36).slice(2));

function checkout() {
  const btn = $("checkoutBtn");
  btn.disabled = true;                                              // stop double clicks
  checkoutKey = checkoutKey || newKey();
  run(async () => {
    const order = await api("POST", "/checkout", {}, { headers: { "Idempotency-Key": checkoutKey } });
    checkoutKey = null;                                             // success: next checkout gets a new key
    say(`Order #${order.id} placed (${rs(order.total_paise)}). Waiting for payment.`);
    show("orders");
  }).finally(() => (btn.disabled = false));
}

// =====================================================================
// 6. Orders  ->  GET /orders, POST /orders/{id}/cancel
// =====================================================================
async function loadOrders() {
  const orders = await api("GET", "/orders");
  $("orders").innerHTML = orders.length ? orders.map((o) => `
    <div class="order">
      <p><b>Order #${o.id}</b> <span class="badge ${o.status}">${o.status.replace("_", " ")}</span>
         &nbsp; ${rs(o.total_paise)} &nbsp; <small>${new Date(o.created_at).toLocaleString()}</small></p>
      <p>${o.items.map((i) => `${i.quantity} × ${esc(i.name)}`).join(", ")}</p>
      ${o.status === "pending_payment" ? `
        <p class="hint">The payment provider confirms payment by webhook. To simulate it, run:<br>
        <code>docker compose exec api python scripts/simulate_provider.py pay ${esc(o.payment_ref)} ${o.total_paise}</code></p>` : ""}
      ${["pending_payment", "paid"].includes(o.status)
        ? `<button class="danger" onclick="cancelOrder(${o.id})">${o.status === "paid" ? "Cancel &amp; refund" : "Cancel"}</button>` : ""}
      <button class="ghost" onclick="loadOrders()">Refresh</button>
    </div>`).join("") : "<p>No orders yet.</p>";
}

function cancelOrder(id) {
  if (!confirm("Cancel order #" + id + "?")) return;
  run(async () => {
    const o = await api("POST", `/orders/${id}/cancel`);
    say(`Order #${id} is now ${o.status}.`);
    loadOrders();
  });
}

// =====================================================================
// 7. Support chat  ->  POST /support/chat
// =====================================================================
function bubble(text, cls) {
  $("chatLog").insertAdjacentHTML("beforeend", `<div class="bubble ${cls}">${esc(text)}</div>`);
  $("chatLog").scrollTop = $("chatLog").scrollHeight;
}

function sendChat() {
  const text = $("chatInput").value.trim();
  if (!text) return;
  $("chatInput").value = "";
  bubble(text, "me");
  run(async () => {
    const r = await api("POST", "/support/chat", { message: text });
    bubble(r.reply, "bot");
    if (r.escalated) bubble(`👤 A human agent will review this (ticket #${r.ticket_id}).`, "alert");
  });
}

// =====================================================================
// 8. Staff: human review queue  ->  /support/tickets
// =====================================================================
async function loadTickets() {
  const tickets = await api("GET", "/support/tickets");
  $("tickets").innerHTML = tickets.length ? tickets.map((t) => `
    <div class="order">
      <p><b>Ticket #${t.id}</b> <span class="badge">${esc(t.source)}</span>
         &nbsp; user ${t.user_id}${t.order_id ? `, order #${t.order_id}` : ""}</p>
      <p>${esc(t.reason)}</p>
      <div class="row">
        <input id="note${t.id}" placeholder="Note (optional)">
        ${t.order_id ? `<button onclick="resolveTicket(${t.id}, true)">Approve refund</button>` : ""}
        <button class="ghost" onclick="resolveTicket(${t.id}, false)">Close</button>
      </div>
    </div>`).join("") : "<p>No open tickets 🎉</p>";
}

function resolveTicket(id, approve) {
  run(async () => {
    await api("POST", `/support/tickets/${id}/resolve`, { approve_refund: approve, note: $("note" + id).value });
    say(`Ticket #${id} resolved${approve ? " and refunded" : ""}.`);
    loadTickets();
  });
}

// =====================================================================
// 9. Admin  ->  POST /products, PATCH /auth/users/{id}/role
// =====================================================================
function addProduct() {
  run(async () => {
    await api("POST", "/products", {
      name: $("pName").value,
      price_paise: Math.round(parseFloat($("pPrice").value) * 100),  // ₹ -> paise
      stock: +$("pStock").value,
    });
    say("Product added.");
    ["pName", "pPrice", "pStock"].forEach((id) => ($(id).value = ""));
  });
}

function setRole() {
  run(async () => {
    const u = await api("PATCH", `/auth/users/${$("roleUserId").value}/role`, { role: $("roleValue").value });
    say(`${u.email} is now ${u.role}.`);
  });
}

// =====================================================================
// 10. Start: if we already have a token, log straight in
// =====================================================================
if (tokens) run(start).then(() => { if (!me) logout(); });
