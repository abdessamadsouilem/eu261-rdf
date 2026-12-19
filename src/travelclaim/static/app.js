// Shared helpers for both pages. All server text is inserted as text nodes, never as HTML.
const $ = (selector) => document.querySelector(selector);

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else if (value !== false && value != null) node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child != null && child !== false) node.append(child.nodeType ? child : String(child));
  }
  return node;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new Error("The server did not answer. Is it still running?");
  }
  const data = await response.json().catch(() => ({ error: `Unexpected answer (${response.status}).` }));
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

async function busy(button, label, work) {
  const original = button.textContent;
  button.disabled = true;
  button.textContent = label;
  try {
    return await work();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

function statusTone(status) {
  if (status === "due" || status.startsWith("claim")) return "good";
  if (status.startsWith("not due") || status.startsWith("unlikely")) return "bad";
  return "warn";
}

function renderVerdict(verdict) {
  if (!verdict.claims.length) {
    return [el("div", { class: "notice" },
      "No rule in the dataset gives a claim for this journey. Common reasons: the flight arrived less than 3 hours late, or it is outside the scope of EU261.")];
  }
  const cards = verdict.claims.map((claim, index) => el("div", { class: "card" },
    el("p", { class: "eyebrow" }, `Claim ${index + 1} · from the ${claim.against}`),
    el("h3", {}, claim.purpose),
    el("p", { class: "muted small" }, claim.rule),
    el("div", { class: "row" },
      el("span", { class: "amount" }, `€${claim.amount_eur.toFixed(2)}`),
      el("span", { class: `pill ${statusTone(claim.status)}` }, claim.status)),
    el("ul", { class: "small" }, claim.reasons.map((reason) => el("li", {}, reason))),
    claim.evidence.length ? el("div", { class: "evidence" },
      el("p", { class: "eyebrow" }, "Evidence checked"),
      el("ul", {}, claim.evidence.map((item) => el("li", {}, item)))) : null,
    claim.cases.length ? el("p", { class: "muted small" }, `Case law: ${claim.cases.join("; ")}`) : null,
    claim.source ? el("p", { class: "small" },
      el("a", { href: claim.source, target: "_blank", rel: "noopener" }, "Read the legal text")) : null,
  ));
  const euro = (value) => `€${value.toFixed(2)}`;
  const total = verdict.total;
  const many = verdict.claims.length > 1;
  const summary = total.max_eur === 0
    ? el("div", { class: "summary" }, el("strong", {}, "Nothing is due under the rules checked."), el("p", { class: "muted small" }, "The reasons are listed below."))
    : el("div", { class: "summary" },
        el("strong", {}, total.deduction_possible
          ? `You can claim between ${euro(total.min_eur)} and ${euro(total.max_eur)} in total.`
          : `You can claim ${euro(total.max_eur)} in total.`),
        many ? el("p", { class: "muted small" }, "These are separate claims for different losses, not alternative answers. One is a fixed sum for the delay; the other repays money you lost because of it.") : null,
        total.deduction_possible ? el("p", { class: "muted small" }, "The lower figure applies if the airline deducts the fixed sum from the repayment of your losses, which EU261 Art. 12 allows.") : null);
  return [summary, el("div", { class: "cards" }, cards), el("p", { class: "muted small" }, verdict.disclaimer)];
}
