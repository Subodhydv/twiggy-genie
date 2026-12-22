// Genie web client. No framework and no build step. All text goes in through textContent.
const $ = (s, root = document) => root.querySelector(s);
const ALLERGENS = { dairy: "Dairy", egg: "Egg", gluten: "Gluten", peanut: "Peanut", shellfish: "Shellfish", soy: "Soy", tree_nut: "Tree nuts" };
const DIETS = { veg: "Vegetarian", jain: "Jain", eggetarian: "Eggetarian", nonveg: "Non-vegetarian" };
const STAGES = { PLACED: "Placed", ACCEPTED: "Accepted", PREPARING: "Preparing", OUT_FOR_DELIVERY: "On the way", DELIVERED: "Delivered" };
const rupees = (n) => "₹" + n.toLocaleString("en-IN");
let me = null, conversation = null, busy = false;

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((c) => c != null && c !== false));
  return node;
}

async function api(path, options = {}) {
  const { json, ...rest } = options;
  const res = await fetch(path, { ...rest, ...(json && { body: JSON.stringify(json), headers: { "Content-Type": "application/json" } }) });
  if (res.status === 204) return null;
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && me) showWelcome();
    throw new Error(body.error?.message || "Something went wrong. Please try again.");
  }
  return body;
}

// ------------------------------------------------------------ profile form

function profileForm(root, values = { city: "Bengaluru", diet: "veg", allergens: [], address: "" }) {
  root.replaceChildren($("#profile-fields").content.cloneNode(true));
  let spot = values.address && !values.address.endsWith("city centre") ? { lat: values.lat, lng: values.lng } : {};
  const custom = values.allergens.filter((a) => !(a in ALLERGENS));
  for (const [key, label] of [...Object.entries(ALLERGENS), ...custom.map((a) => [a, a.replaceAll("_", " ")])])
    $(".checks", root).append(el("label", {}, el("input", { type: "checkbox", value: key, checked: values.allergens.includes(key) }), el("span", { textContent: label })));
  for (const name of ["city", "diet", "budget"]) if (values[name]) $(`[name=${name}]`, root).value = values[name];
  $("[name=address]", root).value = values.address?.endsWith("city centre") ? "" : values.address || "";
  $("[name=city]", root).onchange = () => { spot = {}; };
  const locate = $(".locate", root);
  locate.hidden = !navigator.geolocation;
  locate.onclick = () => navigator.geolocation.getCurrentPosition(
    (p) => { spot = { lat: p.coords.latitude, lng: p.coords.longitude }; locate.textContent = "Location added"; },
    () => { locate.textContent = "Location not available. Using the city centre."; });
  return () => ({
    name: values.name || "", city: $("[name=city]", root).value, diet: $("[name=diet]", root).value,
    allergens: [...root.querySelectorAll(".checks input:checked")].map((i) => i.value),
    budget: Number($("[name=budget]", root).value) || null, address: $("[name=address]", root).value, ...spot,
  });
}

// ------------------------------------------------------------ welcome

let authMode = "guest";
const readAuthProfile = profileForm($("#auth-profile"));

function setAuthMode(mode) {
  authMode = mode;
  for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", b.dataset.mode === mode);
  $("#credentials").hidden = mode === "guest";
  $("#auth-profile").hidden = mode === "login";
  $("#pwhint").hidden = mode === "login";
  $("#auth [name=password]").autocomplete = mode === "login" ? "current-password" : "new-password";
  $("#auth [type=submit]").textContent = { guest: "Start ordering", signup: "Create account", login: "Log in" }[mode];
  $("#auth .error").textContent = "";
}
for (const b of document.querySelectorAll(".tabs button")) b.onclick = () => setAuthMode(b.dataset.mode);

$("#auth").onsubmit = async (e) => {
  e.preventDefault();
  const form = e.target, button = $("[type=submit]", form);
  const login = { email: form.email.value.trim(), password: form.password.value };
  const body = { guest: readAuthProfile, login: () => login, signup: () => ({ ...login, ...readAuthProfile() }) }[authMode]();
  button.disabled = true;
  try {
    me = await api(`/api/auth/${authMode}`, { method: "POST", json: body });
    form.password.value = "";
    await showApp();
  } catch (err) {
    $(".error", form).textContent = err.message;
  } finally { button.disabled = false; }
};

function showWelcome() {
  me = conversation = null;
  $("#app").hidden = true;
  $("#welcome").hidden = false;
}

async function showApp() {
  conversation = null;
  $("#welcome").hidden = true;
  $("#app").hidden = false;
  $("#log").replaceChildren();
  $("#chips").hidden = false;
  paintProfile();
  genieSays(`Hi${me.name ? " " + me.name : ""}! What would you like to eat?`);
  const [cart, orders] = await Promise.all([api("/api/cart"), api("/api/orders"), loadChips()]);
  paintCart(cart);
  paintHistory(orders);
  const active = orders.find((o) => !["DELIVERED", "CANCELLED"].includes(o.status));
  if (active) orderCard(active);
}

function paintProfile() {
  const avoid = me.allergens.map((a) => (ALLERGENS[a] || a.replaceAll("_", " ")).toLowerCase());
  $("#profile-chip").textContent = [me.city, DIETS[me.diet], avoid.length && "no " + avoid.join(", "), me.budget && "about " + rupees(me.budget)].filter(Boolean).join(" · ");
}

async function loadChips() {
  const { prompts } = await api("/api/suggestions");
  $("#chips").replaceChildren(...prompts.map((p) => el("button", { textContent: p, onclick: () => send(p) })));
}

// ------------------------------------------------------------ chat

const log = $("#log");
const toBottom = () => { log.scrollTop = log.scrollHeight; };

function genieSays(text = "") {
  const say = el("div", { className: "say", textContent: text });
  const box = el("div", { className: "genie" }, say);
  log.append(box);
  toBottom();
  return { box, say };
}

async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  busy = true;
  $("#send").disabled = true;
  $("#chips").hidden = true;
  window.speechSynthesis?.cancel();
  retireButtons();
  log.append(el("div", { className: "me", textContent: text }));
  const { box, say } = genieSays();
  say.classList.add("wait");
  let trace = null, spoken = "";
  const steps = {};

  const handlers = {
    start: (d) => { conversation = d.conversation_id; },
    delta: (d) => { say.classList.remove("wait"); spoken += d.text; say.textContent = spoken.trimStart(); },
    tool_start: (d) => {
      if (!trace) {
        trace = el("details", { className: "trace", open: true }, el("summary", { textContent: "Working" }), el("ol"));
        box.prepend(trace);
      }
      const args = Object.entries(d.args).map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : v}`).join("  ");
      steps[d.id] = el("li", {}, el("code", { textContent: d.name }), " ", el("b", { textContent: "…" }), args && el("span", { className: "args", textContent: args }));
      $("ol", trace).append(steps[d.id]);
      $("summary", trace).textContent = `${d.id} ${d.id === 1 ? "step" : "steps"}`;
    },
    tool_end: (d) => { steps[d.id].classList.toggle("bad", !d.ok); $("b", steps[d.id]).textContent = `${d.summary} (${d.ms} ms)`; },
    cart: (d) => paintCart(d.cart),
    preview: (d) => previewCard(d.preview, box),
    order: (d) => { retireButtons(); orderCard(d.order); },
    error: (d) => { say.classList.remove("wait"); say.textContent = d.message; },
    done: (d) => {
      if (trace) trace.open = false;
      if (d.awaiting_confirmation && !$(".actions", box)) box.append(yesNo("Yes, place it"));
      speak(spoken);
    },
  };

  try {
    const res = await fetch("/api/chat", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ message: text, conversation_id: conversation }) });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error?.message);
    await readEvents(res, (event, data) => { handlers[event]?.(data); toBottom(); });
  } catch (err) {
    say.textContent = err.message && err.name !== "TypeError" ? err.message : "I lost the connection. Check your cart before trying again.";
  }
  say.classList.remove("wait");
  busy = false;
  $("#send").disabled = false;
  toBottom();
}

async function readEvents(res, handle) {
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const parts = buffer.split("\n\n");
    buffer = parts.pop();
    for (const part of parts) {
      const event = part.match(/^event: (.+)$/m)?.[1], data = part.match(/^data: (.+)$/m)?.[1];
      if (event && data) handle(event, JSON.parse(data));
    }
  }
}

$("#composer").onsubmit = (e) => { e.preventDefault(); if (busy) return; send($("#message").value); $("#message").value = ""; };

// ------------------------------------------------------------ cards

const mark = (type) => el("span", { className: `mark ${type}`, title: { veg: "Vegetarian", egg: "Contains egg", nonveg: "Non-vegetarian" }[type] });
const line = (i) => el("li", {}, i.veg_type ? mark(i.veg_type) : el("span"), el("span", { textContent: `${i.quantity} × ${i.name}` }), el("span", { className: "num", textContent: rupees(i.price * i.quantity) }));

function yesNo(label) {
  return el("div", { className: "actions" },
    el("button", { className: "primary", textContent: label, onclick: () => send("yes") }),
    el("button", { className: "quiet", textContent: "Not yet", onclick: () => send("no") }));
}

function retireButtons() {
  for (const a of log.querySelectorAll(".actions")) { a.closest(".ticket")?.classList.add("done"); a.remove(); }
}

function previewCard(p, box) {
  box.append(el("section", { className: "ticket" },
    el("h3", { textContent: p.cart.restaurant_name }),
    el("ul", { className: "lines" }, ...p.cart.items.map(line)),
    el("div", { className: "total" }, el("span", { textContent: "Total" }), el("span", { className: "num", textContent: rupees(p.cart.total) })),
    el("p", { className: "meta", textContent: `To ${p.deliver_to}, in about ${p.cart.eta_minutes} minutes. Free delivery.` }),
    ...p.cart.warnings.map((w) => el("p", { className: "warn", textContent: w })),
    yesNo("Yes, place it")));
}

function orderCard(order) {
  const stages = el("ol", { className: "stages" }), status = el("p", { className: "meta" }), cancel = el("button", { className: "quiet", textContent: "Cancel order" });
  const card = el("section", { className: "ticket" },
    el("h3", { textContent: order.restaurant_name }), stages, status,
    el("ul", { className: "lines" }, ...order.items.map(line)), cancel);
  log.append(el("div", { className: "genie" }, card));
  const names = Object.keys(STAGES);
  const paint = (o) => {
    const at = names.indexOf(o.status);
    stages.hidden = o.status === "CANCELLED";
    stages.replaceChildren(...names.map((n, i) => el("li", { className: i < at || o.status === "DELIVERED" ? "past" : i === at ? "now" : "", textContent: STAGES[n] })));
    status.textContent = o.status === "CANCELLED" ? `Order ${o.order_id} was cancelled.` : o.status === "DELIVERED" ? `Order ${o.order_id} has been delivered. Enjoy!` : `Order ${o.order_id}. About ${o.eta_minutes} minutes in all.`;
    cancel.hidden = !o.can_cancel;
    card.classList.toggle("done", o.status === "CANCELLED");
    if (["DELIVERED", "CANCELLED"].includes(o.status)) { source.close(); api("/api/orders").then(paintHistory).catch(() => {}); loadChips().then(() => { $("#chips").hidden = false; }).catch(() => {}); }
  };
  const source = new EventSource(`/api/orders/${order.order_id}/events`);
  source.addEventListener("order", (e) => paint(JSON.parse(e.data)));
  cancel.onclick = async () => {
    cancel.disabled = true;
    try { paint(await api(`/api/orders/${order.order_id}/cancel`, { method: "POST" })); } catch (err) { status.textContent = err.message; cancel.disabled = false; }
  };
  paint(order);
  toBottom();
}

// ------------------------------------------------------------ cart panel

const history = el("section", { className: "past-orders" });

function paintCart(cart) {
  const count = cart.items.reduce((n, i) => n + i.quantity, 0);
  $("#cart-toggle").replaceChildren(el("span", { textContent: count ? `Cart: ${count} ${count === 1 ? "item" : "items"}` : "Your cart is empty" }), el("span", { className: "num", textContent: count ? rupees(cart.total) : "" }));
  const change = async (item, quantity) => {
    try { paintCart(await api("/api/cart/items", { method: "POST", json: { dish_id: item.dish_id, quantity, mode: "set" } })); }
    catch (err) { note.textContent = err.message; }
  };
  const note = el("p", { className: "error", role: "alert" });
  $("#cart-body").replaceChildren(...[
    el("h2", { textContent: "Your cart" }),
    ...(count ? [
      el("p", { className: "meta", textContent: `${cart.restaurant_name}, about ${cart.eta_minutes} minutes` }),
      el("ul", { className: "lines" }, ...cart.items.map((i) => el("li", {}, mark(i.veg_type),
        el("div", {}, i.name, el("div", { className: "qty" },
          el("button", { textContent: "−", ariaLabel: `One less ${i.name}`, onclick: () => change(i, i.quantity - 1) }),
          el("span", { className: "num", textContent: i.quantity }),
          el("button", { textContent: "+", ariaLabel: `One more ${i.name}`, onclick: () => change(i, i.quantity + 1) }))),
        el("span", { className: "num", textContent: rupees(i.line_total) })))),
      el("div", { className: "total" }, el("span", { textContent: "Total" }), el("span", { className: "num", textContent: rupees(cart.total) })),
      ...cart.warnings.map((w) => el("p", { className: "warn", textContent: w })), note,
      el("button", { className: "primary", textContent: "Review order", onclick: () => send("checkout") }),
    ] : [el("p", { className: "meta", textContent: "Ask Genie for something and it will show up here." })]),
    history]);
}

function paintHistory(orders) {
  const past = orders.filter((o) => ["DELIVERED", "CANCELLED"].includes(o.status)).slice(0, 4);
  history.replaceChildren(...(past.length ? [el("h3", { textContent: "Past orders" }), ...past.map((o) => el("p", { className: "meta", textContent: `${o.items.map((i) => i.name).join(", ")} from ${o.restaurant_name}, ${o.status === "CANCELLED" ? "cancelled" : rupees(o.total)}` }))] : []));
}

$("#cart-toggle").onclick = () => $("#cart-toggle").setAttribute("aria-expanded", $("#cart").classList.toggle("open"));

// ------------------------------------------------------------ voice, in the browser

const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
const mic = $("#mic"), speaker = $("#speak");
let speakReplies = false, listening = null;

if (Recognition) {
  mic.hidden = false;
  mic.onclick = () => {
    if (listening) return listening.stop();
    const r = (listening = new Recognition());
    r.lang = "en-IN"; // understands Indian English and most Hinglish
    r.interimResults = true;
    let heard = "";
    r.onresult = (e) => { heard = [...e.results].map((x) => x[0].transcript).join(" "); $("#message").value = heard; };
    r.onerror = (e) => { if (e.error === "not-allowed") genieSays("I need microphone permission to listen. You can type instead."); };
    r.onend = () => { listening = null; mic.classList.remove("live"); $("#message").value = ""; send(heard); };
    mic.classList.add("live");
    setSpeaking(true);
    r.start();
  };
}
function setSpeaking(on) { speakReplies = on && "speechSynthesis" in window; speaker.setAttribute("aria-pressed", speakReplies); if (!on) window.speechSynthesis?.cancel(); }
if ("speechSynthesis" in window) { speaker.hidden = false; speaker.onclick = () => setSpeaking(!speakReplies); }
function speak(text) {
  if (!speakReplies || !text.trim()) return;
  const u = new SpeechSynthesisUtterance(text.replaceAll("₹", "rupees ").replaceAll("×", ""));
  u.lang = /[\u0900-\u097F]/.test(text) ? "hi-IN" : "en-IN";
  speechSynthesis.speak(u);
}

// ------------------------------------------------------------ dialogs

for (const b of document.querySelectorAll("dialog .close")) b.onclick = () => b.closest("dialog").close();

$("#profile-chip").onclick = () => {
  const dialog = $("#profile-dialog"), form = $("form", dialog), read = profileForm($("#edit-profile"), me);
  $(".error", form).textContent = "";
  form.onsubmit = async (e) => {
    e.preventDefault();
    try {
      me = await api("/api/me", { method: "PUT", json: read() });
      paintProfile();
      dialog.close();
      paintCart(await api("/api/cart"));
    } catch (err) { $(".error", form).textContent = err.message; }
  };
  dialog.showModal();
};

$("#connect").onclick = () => { $("#mcp-url").value = location.origin + "/mcp"; $("#mcp-config").value = ""; $("#mcp-token").value = ""; $("#connect-dialog").showModal(); };
$("#make-token").onclick = async () => {
  const { token } = await api("/api/mcp-token", { method: "POST" });
  $("#mcp-token").value = token;
  $("#mcp-config").value = JSON.stringify({ mcpServers: { twiggy: { command: "npx", args: ["-y", "mcp-remote", location.origin + "/mcp", "--header", "Authorization:${AUTH}"], env: { AUTH: "Bearer " + token } } } }, null, 2);
};
$("#logout").onclick = async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); showWelcome(); };

// ------------------------------------------------------------ start

setAuthMode("guest");
try { me = await api("/api/me"); await showApp(); } catch { showWelcome(); }
