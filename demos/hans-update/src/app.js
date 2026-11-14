"use strict";
const $ = (id) => document.getElementById(id);
const state = {
  domain: "retail",
  data: null,
  overview: null,
  customers: [],
  page: 0,
  pageSize: 20,
  view: "data",
};
const money = (value) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    value,
  );
const cents = (value) => Math.round(Number(value) * 100);
const pretty = (value) => JSON.stringify(value, null, 2);
function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}
async function api(path, payload) {
  const response = await fetch(
    "/api/" + path,
    payload
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-Demo-Action": "1" },
          body: JSON.stringify(payload),
        }
      : {},
  );
  if (!response.ok) {
    let detail;
    try {
      detail = (await response.json()).detail;
    } catch {
      detail = response.statusText;
    }
    throw new Error(typeof detail === "string" ? detail : pretty(detail));
  }
  return response.json();
}
function error(message) {
  $("global-error").textContent = message;
  $("global-error").hidden = false;
}
async function action(button, work) {
  $("global-error").hidden = true;
  $("global-error").textContent = "";
  button.disabled = true;
  const label = button.textContent;
  button.textContent = "Running…";
  try {
    await work();
  } catch (e) {
    error(e.message);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}
function result(id, headline, detail, tone = "pass") {
  const host = $(id);
  host.className = "result " + tone;
  host.replaceChildren(node("strong", headline));
  if (detail) host.append(node("small", detail));
}
function inspect(title, content) {
  $("inspector-title").textContent = title;
  $("inspector-content").textContent =
    typeof content === "string" ? content : pretty(content);
  $("inspector").showModal();
}
function disclosure(title, value) {
  const element = node("details");
  element.append(
    node("summary", title),
    node("pre", typeof value === "string" ? value : pretty(value), "code"),
  );
  return element;
}
function inventory(host, rows) {
  $(host).replaceChildren(
    ...rows.map(([label, description, status]) => {
      const row = node("div", undefined, "inventory-row");
      row.append(
        node("strong", label),
        node("p", description),
        node(
          "span",
          status,
          "tag " + (/pending|plan|proposal/i.test(status) ? "pending-tag" : ""),
        ),
      );
      return row;
    }),
  );
}
function bar(label, value, max) {
  const row = node("div", undefined, "bar-row"),
    track = node("div", undefined, "bar-track"),
    fill = node("div", undefined, "bar-fill");
  fill.style.width = (100 * value) / Math.max(max, 1) + "%";
  track.append(fill);
  row.append(node("span", label), track, node("span", value.toLocaleString()));
  return row;
}
async function documentView(name) {
  const doc = await api("documents/" + name);
  inspect(doc.path, doc.content);
}
document.addEventListener("click", (event) => {
  const button = event.target.closest("[data-doc]");
  if (button) action(button, () => documentView(button.dataset.doc));
});
function showView(view) {
  if (
    ![
      "data",
      "rollouts",
      "training",
      "sandbox",
      "quality",
      "evidence",
    ].includes(view)
  )
    view = "data";
  state.view = view;
  for (const section of document.querySelectorAll(".view"))
    section.hidden = section.id !== "view-" + view;
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.view === view)
      button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  history.replaceState(null, "", "#" + view);
  const navigation = document.querySelector("nav");
  const current = navigation.querySelector('[aria-current="page"]');
  if (current && navigation.scrollWidth > navigation.clientWidth) {
    navigation.scrollTo({
      left: current.offsetLeft - navigation.offsetLeft - 8,
      behavior: "smooth",
    });
  }
  window.scrollTo({ top: 0, behavior: "instant" });
  if (view === "rollouts" && !$("gateway-pilot").children.length)
    loadPilot().catch((e) => error(e.message));
}
for (const button of document.querySelectorAll("nav button"))
  button.onclick = () => showView(button.dataset.view);
function renderProgress() {
  const domains = state.overview.domains,
    completed = Object.values(domains).every((d) => d.is_scaled),
    host = $("generation-progress");
  host.hidden = completed;
  if (completed) return;
  const title = node(
      "strong",
      "Larger generation run: 1,000 new customers per domain",
    ),
    bars = node("div", undefined, "progress-bars");
  for (const domain of ["retail", "airline"]) {
    const data = domains[domain],
      count = data.is_scaled
        ? data.report.counts_added.users
        : data.progress?.counts_added.users || 0,
      column = node("div");
    column.append(
      node(
        "span",
        `${domain[0].toUpperCase() + domain.slice(1)} · ${count.toLocaleString()} / 1,000 accepted customers`,
      ),
    );
    const track = node("div", undefined, "bar-track"),
      fill = node("div", undefined, "bar-fill");
    fill.style.width = count / 10 + "%";
    track.append(fill);
    column.append(track);
    bars.append(column);
  }
  host.replaceChildren(
    title,
    bars,
    node(
      "p",
      "Generation is stopped for customer-quality review. The explorer shows the last completed frozen dataset for each domain. Accepted checkpoints and rejected proposals are retained.",
    ),
  );
}
async function loadOverview() {
  state.overview = await api("overview");
  renderProgress();
  $("download-bundle").hidden = !state.overview.bundle_available;
  if (
    state.data &&
    !state.data.is_scaled &&
    state.requestedDomain === state.domain &&
    state.overview.domains[state.domain].is_scaled
  ) {
    await loadDomain();
  }
}
async function loadDomain(domain = state.domain) {
  state.requestedDomain = domain;
  const data = await api("environments/" + domain);
  if (domain !== state.requestedDomain) return;
  state.domain = domain;
  state.data = data;
  state.page = 0;
  $("customer-search").value = "";
  $("retail-tab").setAttribute("aria-pressed", String(domain === "retail"));
  $("airline-tab").setAttribute("aria-pressed", String(domain === "airline"));
  const report = data.report;
  $("data-metrics").replaceChildren();
  for (const table of Object.keys(report.counts_original)) {
    const element = node("div", undefined, "metric"),
      small = node("small"),
      before = report.counts_original[table],
      after = report.counts_expanded[table];
    small.append(
      node("em", "+" + report.counts_added[table].toLocaleString() + " new"),
      document.createTextNode(" · original records preserved"),
    );
    element.append(
      node("span", table, "metric-label"),
      node("strong", `${before.toLocaleString()} → ${after.toLocaleString()}`),
      small,
    );
    $("data-metrics").append(element);
  }
  $("cohort-title").textContent =
    `${report.counts_added.users.toLocaleString()} generated customers · ${Object.entries(
      report.counts_added,
    )
      .filter(([name, count]) => name !== "users" && count > 0)
      .map(([name, count]) => `${count.toLocaleString()} ${name}`)
      .join(" · ")}`;
  $("data-status").textContent =
    (data.is_scaled ? "Larger batch" : "Initial pilot") +
    " · human review pending";
  $("email-presentation").textContent = data.email_presentation || "";
  renderCustomers();
  const entries = Object.entries(data.status_distribution),
    max = Math.max(...entries.map(([, count]) => count), 1);
  $("coverage-chart").replaceChildren(
    ...entries.map(([label, count]) =>
      bar(label.replaceAll("_", " "), count, max),
    ),
  );
  $("data-check-result").replaceChildren();
}
function filteredCustomers() {
  const query = $("customer-search").value.toLowerCase().trim();
  return Object.entries(state.data.additions.users).filter(
    ([id, user]) =>
      !query ||
      [
        id,
        user.name.first_name,
        user.name.last_name,
        user.email,
        user.address.city,
        user.address.state,
      ].some((value) => String(value).toLowerCase().includes(query)),
  );
}
function renderCustomers() {
  const filtered = filteredCustomers(),
    start = state.page * state.pageSize,
    visible = filtered.slice(start, start + state.pageSize),
    host = $("customers");
  host.replaceChildren();
  $("result-count").textContent =
    filtered.length.toLocaleString() + " customers";
  $("customer-page").textContent = filtered.length
    ? `${start + 1}-${Math.min(start + state.pageSize, filtered.length)} / ${filtered.length}`
    : "0 results";
  $("previous-customers").disabled = state.page === 0;
  $("next-customers").disabled = start + state.pageSize >= filtered.length;
  for (const [id, user] of visible) {
    const button = node("button", undefined, "customer-button");
    button.dataset.uid = id;
    button.setAttribute("aria-pressed", "false");
    button.append(
      node("strong", user.name.first_name + " " + user.name.last_name),
      node("small", user.email),
    );
    button.onclick = () => showCustomer(id);
    host.append(button);
  }
  if (visible.length) showCustomer(visible[0][0]);
  else
    $("customer-detail").replaceChildren(
      node("p", "No generated customers match this search.", "empty"),
    );
}
function ledger(entries) {
  const host = node("div", undefined, "ledger");
  for (const [label, value] of entries) {
    const item = node("span", label);
    item.append(node("strong", String(value)));
    host.append(item);
  }
  return host;
}
function showCustomer(id) {
  const additions = state.data.additions,
    user = additions.users[id],
    table = state.domain === "retail" ? "orders" : "reservations",
    host = $("customer-detail");
  host.replaceChildren();
  for (const button of $("customers").querySelectorAll("button"))
    button.setAttribute("aria-pressed", String(button.dataset.uid === id));
  const heading = node("div", undefined, "customer-heading"),
    identity = node("div"),
    button = node("button", "Inspect customer JSON ↗", "text-button");
  identity.append(
    node("h2", user.name.first_name + " " + user.name.last_name),
    node("p", `${user.email} · ${user.address.city}, ${user.address.state}`),
  );
  button.onclick = () => inspect(id, user);
  heading.append(identity, button);
  host.append(heading);
  for (const key of user[table]) {
    const record = additions[table][key],
      article = node("article", undefined, "record"),
      top = node("div", undefined, "record-head");
    top.append(
      node("span", key, "record-id"),
      node(
        "span",
        (record.status || record.cabin || "active").replaceAll("_", " "),
        "tag " + (record.status === "cancelled" ? "pending-tag" : ""),
      ),
    );
    article.append(top);
    if (state.domain === "retail") {
      const basket = node("div", undefined, "basket");
      for (const item of record.items) {
        const element = node("div", item.name, "basket-item");
        element.append(
          node("small", Object.values(item.options).join(" · ")),
          node("span", money(item.price)),
        );
        basket.append(element);
      }
      article.append(basket);
      const paid =
          record.payment_history
            .filter((p) => p.transaction_type === "payment")
            .reduce((sum, p) => sum + cents(p.amount), 0) / 100,
        refunded =
          record.payment_history
            .filter((p) => p.transaction_type === "refund")
            .reduce((sum, p) => sum + cents(p.amount), 0) / 100;
      article.append(
        ledger([
          [
            "Basket",
            money(
              record.items.reduce((sum, item) => sum + cents(item.price), 0) /
                100,
            ),
          ],
          ["Paid", money(paid)],
          ["Refunded", money(refunded)],
          ["Shipments", record.fulfillments.length],
        ]),
      );
    } else {
      article.append(
        node("div", record.origin + " → " + record.destination, "route"),
        node(
          "p",
          `${record.passengers.length} passenger${record.passengers.length === 1 ? "" : "s"} · ${record.flights.map((f) => f.date).join(", ")}`,
          "note",
        ),
      );
      article.append(
        ledger([
          [
            "Fares",
            money(
              record.flights.reduce(
                (sum, f) => sum + f.price * record.passengers.length,
                0,
              ),
            ),
          ],
          ["Baggage", money(50 * record.nonfree_baggages)],
          [
            "Insurance",
            money(
              record.insurance === "yes" ? 30 * record.passengers.length : 0,
            ),
          ],
          [
            "Paid",
            money(record.payment_history.reduce((sum, p) => sum + p.amount, 0)),
          ],
        ]),
      );
      for (const flight of record.flights)
        article.append(
          disclosure(
            "Linked flight " +
              flight.flight_number +
              " · routes, dates and remaining seats",
            additions.flights[flight.flight_number],
          ),
        );
    }
    article.append(disclosure("Inspect complete record", record));
    host.append(article);
  }
}
$("customer-search").oninput = () => {
  state.page = 0;
  renderCustomers();
};
$("previous-customers").onclick = () => {
  state.page--;
  renderCustomers();
};
$("next-customers").onclick = () => {
  state.page++;
  renderCustomers();
};
for (const domain of ["retail", "airline"])
  $(domain + "-tab").onclick = () =>
    action($(domain + "-tab"), async () => {
      await loadDomain(domain);
    });
$("check-data").onclick = () =>
  action($("check-data"), async () => {
    const data = await api("checks/data", {
      domain: state.domain,
      fault: $("data-fault").value,
    });
    result(
      "data-check-result",
      data.passed
        ? "PASSED · Python validation"
        : "REJECTED · Python validation",
      data.errors.length
        ? data.errors.join("\n")
        : `Customer ownership, references and accounting passed. Original records preserved: ${data.original_records_preserved}. Expanded state equals original + additions: ${data.expanded_matches_additive_merge}.`,
      data.passed ? "pass" : "reject",
    );
  });
function renderTimeline(report) {
  const host = node("div", undefined, "timeline");
  for (const [index, entry] of report.transcript.entries()) {
    const item = node("div", undefined, "timeline-row"),
      heading = node("div"),
      decision = entry.decision;
    heading.append(
      node("span", String(index + 1).padStart(2, "0"), "step-index"),
      node(
        "strong",
        {
          program: "Program execution",
          tool: "Direct tool call",
          message: "Confirmation request",
          finish: "Finish",
        }[decision.kind],
      ),
      node("span", entry.calls.length + " underlying calls", "tag muted-tag"),
    );
    item.append(heading);
    if (decision.kind === "program")
      item.append(node("pre", decision.code, "code"));
    else if (decision.kind === "tool")
      item.append(
        node(
          "pre",
          pretty({ tool: decision.tool, arguments: decision.arguments }),
          "code",
        ),
      );
    else if (decision.message) item.append(node("p", decision.message));
    item.append(
      disclosure("Observation returned by the environment", entry.output),
    );
    if (entry.calls.length)
      item.append(
        disclosure("Actual underlying calls and results", entry.calls),
      );
    if (entry.execution_error)
      item.append(node("p", entry.execution_error, "note"));
    host.append(item);
  }
  return host;
}
function showRolloutDetail(pair, mode) {
  const host = $("rollout-detail"),
    head = node("div", undefined, "trace-switch"),
    title = node(
      "h3",
      mode === "ptc" ? "PTC execution trace" : "Direct-tool execution trace",
    ),
    switcher = node("div", undefined, "segmented");
  for (const selected of ["direct", "ptc"]) {
    const button = node("button", selected === "direct" ? "Direct" : "PTC");
    button.setAttribute("aria-pressed", String(selected === mode));
    button.onclick = () => showRolloutDetail(pair, selected);
    switcher.append(button);
  }
  head.append(title, switcher);
  host.replaceChildren(head, renderTimeline(pair[mode]));
}
$("run-rollout").onclick = () =>
  action($("run-rollout"), async () => {
    result(
      "rollout-status",
      "Executing two fresh local episodes…",
      "Scripted actions, real original tools. No model call.",
      "",
    );
    const pair = await api("checks/rollout", {
        mode: "paired",
        control: $("rollout-control").value,
      }),
      host = $("rollout-comparison"),
      comparison = node("div", undefined, "comparison");
    for (const mode of ["direct", "ptc"]) {
      const report = pair[mode],
        panel = node("div"),
        metrics = node("div", undefined, "comparison-metrics");
      panel.append(
        node("h3", mode === "direct" ? "Direct tools" : "Programmatic tools"),
      );
      for (const [label, value] of [
        ["Reward", report.result.reward],
        ["Policy turns", report.result.policy_turns],
        ["Tool calls", report.result.underlying_tool_calls],
      ]) {
        const metric = node("div");
        metric.append(node("strong", value), node("small", label));
        metrics.append(metric);
      }
      panel.append(
        metrics,
        bar(
          "Policy turns",
          report.result.policy_turns,
          Math.max(
            pair.direct.result.policy_turns,
            pair.ptc.result.policy_turns,
          ),
        ),
        bar(
          "Tool calls",
          report.result.underlying_tool_calls,
          Math.max(
            pair.direct.result.underlying_tool_calls,
            pair.ptc.result.underlying_tool_calls,
          ),
        ),
        node(
          "p",
          `Reset restored input: ${report.reset_restores_initial ? "yes" : "no"} · Input file unchanged: ${report.input_file_unchanged ? "yes" : "no"}`,
          "note",
        ),
      );
      comparison.append(panel);
    }
    host.replaceChildren(comparison);
    result(
      "rollout-status",
      pair.direct.result.reward === 1
        ? "Both executions passed"
        : "Control rejected with zero reward",
      `Same initial state: ${pair.same_initial}. Same final state: ${pair.same_final}. ${pair.ptc.changes.length} changed orders. Actions are scripted; this is an adapter demonstration, not a model performance result.`,
      $("rollout-control").value === "success" ? "pass" : "reject",
    );
    showRolloutDetail(pair, "ptc");
  });
async function loadPilot() {
  const data = await api("gateway-pilot"),
    host = $("gateway-pilot"),
    tabs = node("div", undefined, "case-tabs"),
    detail = node("div");
  function show(index) {
    for (const [i, button] of [...tabs.children].entries())
      button.setAttribute("aria-pressed", String(i === index));
    const trajectory = data.trajectories[index];
    detail.replaceChildren(
      node("p", trajectory.task.request, "section-description"),
      node(
        "span",
        trajectory.verification.passed
          ? "Execution passed"
          : "Execution failed",
        "tag",
      ),
      node("pre", trajectory.code, "code"),
      disclosure("Recorded tool calls and results", trajectory.tool_calls),
      disclosure("Independent verification result", trajectory.verification),
      node(
        "p",
        "Final response provenance: " +
          trajectory.final_response_origin +
          ". " +
          trajectory.final_response,
        "note",
      ),
    );
  }
  for (const [i, trajectory] of data.trajectories.entries()) {
    const button = node(
      "button",
      trajectory.task.id +
        (trajectory.result.status === "no_match"
          ? " · no match"
          : " · booking"),
    );
    button.onclick = () => show(i);
    tabs.append(button);
  }
  host.replaceChildren(tabs, detail);
  show(0);
}
$("run-admission").onclick = () =>
  action($("run-admission"), async () => {
    const data = await api("checks/admission", {
      control: $("admission-control").value,
    });
    result(
      "admission-result",
      data.accepted ? "ACCEPTED · split rule" : "REJECTED · contract rule",
      data.reason.replace(/[.!?]$/, "") + ". " + data.fixture,
      data.accepted ? "pass" : "reject",
    );
  });
$("run-interpreter").onclick = () =>
  action($("run-interpreter"), async () => {
    const data = await api("checks/interpreter", {
      control: $("interpreter-control").value,
    });
    $("interpreter-code").textContent = data.code;
    result(
      "interpreter-result",
      data.blocked
        ? "BLOCKED · interpreter restriction"
        : "EXECUTED · supported program",
      data.blocked ? data.reason : "Result: " + pretty(data.result),
      data.blocked ? "reject" : "pass",
    );
  });
function renderInventory() {
  inventory("training-inventory", [
    [
      "Framework investigation",
      "TRL for SFT/GRPO; verl if the lab already operates it or needs distributed serving.",
      "Documented",
    ],
    [
      "Benchmark interfaces",
      "AppWorld lifecycle and maintained tau release investigated with source pins and Python compatibility notes.",
      "Documented",
    ],
    [
      "Retail rollout adapter",
      "Fresh state, direct/PTC actions, confirmation, termination and hidden terminal outcome checks. Earlier derived tau-bench format.",
      "Runnable / tested",
    ],
    [
      "Episode + dataset contract",
      "Versioned artifact envelope, byte hashes, lineage/split checks, full-bundle review and solver assertions.",
      "Runnable / tested",
    ],
    [
      "Loss masks + checkpoints",
      "Assistant-only SFT masks, RL sampled IDs and log probabilities, weight/optimizer/RNG checkpoint requirements.",
      "Plan / pending",
    ],
    [
      "Trainer execution",
      "Checkpoint, tested dependency lock, benchmark worker, token masks, first optimizer update and held-out evaluation.",
      "Pending",
    ],
  ]);
  inventory("sandbox-features", [
    [
      "No external networking",
      "--network=none. No host credentials or training weights mounted.",
      "Builder tested",
    ],
    [
      "Unprivileged worker",
      "Non-root UID/GID, read-only root, dropped capabilities, no-new-privileges.",
      "Builder tested",
    ],
    [
      "Resource limits",
      "1 CPU, 512 MiB RAM, 32 PIDs, bounded tmpfs, file descriptors and no core dumps.",
      "Builder tested",
    ],
    [
      "Immutable image",
      "Digest required; image pulls disabled. The demo digest is illustrative.",
      "Builder tested",
    ],
    [
      "Supervisor + worker",
      "Parent deadline, bounded streams, cancellation, kill/removal and OS isolation tests.",
      "Pending",
    ],
  ]);
  inventory("evidence-inventory", [
    [
      "DeepSeek environment generation",
      "Complete linked records, source preservation, relationship and financial checks, rejected-proposal logs.",
      "Implemented",
    ],
    [
      "Gateway program pilot",
      "Six model-written programs executed; six passed and six no-op controls rejected. Deterministically expanded rental environment.",
      "Recorded evidence",
    ],
    [
      "Training scaffold checks",
      "20 synthetic tests from the combined review: reset, reward, authentication, interpreter, hashes, splits, review binding and command restrictions.",
      "Tested",
    ],
    [
      "Live demonstrations",
      "This server now executes the adapter, interpreter, admission checks and Python data validator through fixed controls.",
      "Runnable",
    ],
    [
      "Real training or solver validation",
      "No trained weights. Separate reference tests of the new environments still require human acceptance.",
      "Pending",
    ],
  ]);
  const titles = {
    framework: "Framework decision",
    interfaces: "Benchmark interfaces",
    contract: "Episode contract",
    validation: "Validation receipts",
    adapter: "Rollout adapter",
    sandbox: "Sandbox command builder",
    admission: "Admission + split checks",
    config: "Proposed training config",
    generator: "DeepSeek expansion generator",
    gateway: "Gateway adapter",
    tests: "Synthetic scaffold tests",
  };
  $("document-list").replaceChildren(
    ...Object.entries(titles).map(([name, title]) => {
      const button = node("button");
      button.dataset.doc = name;
      button.append(node("span", title), node("small", "Inspect source ↗"));
      return button;
    }),
  );
}
$("close-inspector").onclick = () => $("inspector").close();
$("inspector").onclick = (event) => {
  if (event.target === $("inspector")) $("inspector").close();
};
(async () => {
  try {
    renderInventory();
    showView(location.hash.slice(1) || "data");
    await loadOverview();
    await loadDomain();
    const profile = await api("sandbox-profile");
    $("sandbox-command").textContent = profile.argv
      .map((value) => (value.includes(" ") ? JSON.stringify(value) : value))
      .join(" \\\n  ");
    $("interpreter-code").textContent =
      "rows=[{'amount':4},{'amount':6}]\ntotal=0\nfor row in rows:\n    total += row['amount']\nresult={'total':total}";
    setInterval(() => loadOverview().catch(() => {}), 15000);
  } catch (e) {
    error(e.message);
  }
})();

document.querySelector(".brand").onclick = (event) => {
  event.preventDefault();
  showView("data");
};
