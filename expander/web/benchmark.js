const $ = (id) => document.getElementById(id);
let evidence,
  condition = "expanded",
  loading = false;
const money = (n) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    n,
  );
function node(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
async function api(path, options) {
  const r = await fetch(`/api/benchmark${path}`, options);
  const data = await r.json();
  if (!r.ok) throw new Error(data.detail || "Request failed");
  return data;
}
function metric(label, value, detail) {
  const e = node("div", "metric");
  e.append(
    node("span", "", label),
    node("strong", "", value),
    node("small", "", detail),
  );
  return e;
}
function check(label, pass, value) {
  const e = node("div", "check-row");
  e.append(node("span", "", label), node("strong", pass ? "" : "fail", value));
  return e;
}
function renderOverview() {
  const p = evidence.preparation;
  $("preserved").textContent =
    `${p.original_records_preserved.toLocaleString()} / ${p.original.total_records.toLocaleString()}`;
  $("task-instruction").textContent = evidence.task.instruction;
  $("task-source").href =
    `https://github.com/sierra-research/tau-bench/blob/${evidence.task.revision}/tau_bench/envs/retail/tasks_test.py`;
  $("revision").textContent =
    `Upstream revision ${evidence.task.revision.slice(0, 12)} · Retail test #${evidence.task.index}`;
  $("expansion-method").textContent = p.method;
  if (p.baseline_reused_from)
    $("rollout-provenance").textContent =
      "1 original benchmark task · Original rollout reused after exact data comparison · Expanded rollout recorded separately";
  const chart = $("size-chart");
  chart.replaceChildren();
  const legend = node("div", "legend");
  for (const label of ["original", "expanded"]) {
    const l = node("span");
    l.append(
      node("i", label === "expanded" ? "green" : ""),
      document.createTextNode(label[0].toUpperCase() + label.slice(1)),
    );
    legend.append(l);
  }
  chart.append(legend);
  const maximum = Math.max(...Object.values(p.expanded.counts));
  for (const table of ["users", "orders", "products"]) {
    const row = node("div", "chart-row"),
      bars = node("div", "bars");
    row.append(node("span", "", table[0].toUpperCase() + table.slice(1)));
    for (const label of ["original", "expanded"]) {
      const barRow = node("div", "bar-row"),
        bar = node("div", `bar ${label}`);
      bar.style.width = `${(p[label].counts[table] / maximum) * 85}%`;
      barRow.append(
        bar,
        node("span", "", p[label].counts[table].toLocaleString()),
      );
      bars.append(barRow);
    }
    row.append(bars);
    chart.append(row);
  }
}
function renderCondition() {
  ["original", "expanded"].forEach((c) =>
    $(c).setAttribute("aria-pressed", String(c === condition)),
  );
  $("replay-result").hidden = true;
  const r = evidence.conditions[condition];
  $("trace").replaceChildren();
  $("changes").replaceChildren();
  $("checks").replaceChildren();
  $("metrics").replaceChildren();
  if (r.status !== "complete") {
    $("trace-status").textContent = r.status.toUpperCase();
    $("replay").disabled = true;
    $("trace").append(
      node(
        "p",
        "pending",
        `This rollout is ${r.status}. ${r.turns || 0} turns recorded so far. This page refreshes the evidence automatically.`,
      ),
    );
    return;
  }
  $("replay").disabled = false;
  $("trace-status").textContent = r.failure
    ? "RUN ERROR"
    : r.completed
      ? "COMPLETED"
      : "TURN LIMIT";
  $("metrics").append(
    metric(
      "State reward",
      `${r.official_check.reward} / 1`,
      "Upstream checker",
    ),
    metric("Tool calls", r.tool_calls, `${r.tool_errors} tool errors`),
    metric("Changed records", r.changed_records, "Exact database diff"),
    metric("Refund total", money(r.refund_total), "Original payment methods"),
    metric(
      "Wall time",
      `${r.wall_seconds.toFixed(1)} s`,
      "Includes agent + user models",
    ),
    metric(
      "Reported cost",
      `$${r.reported_cost_usd.toFixed(3)}`,
      `${r.model_calls.agent + r.model_calls.user} model calls`,
    ),
  );
  for (const [i, entry] of r.transcript.entries()) {
    const e = node("article", "transcript-entry"),
      heading = node("div", "entry-heading");
    heading.append(
      node("span", "", String(i + 1).padStart(2, "0")),
      node(
        "strong",
        "",
        entry.kind === "program"
          ? "AGENT PROGRAM"
          : entry.kind === "assistant"
            ? "AGENT"
            : "SIMULATED USER",
      ),
    );
    e.append(heading);
    if (entry.kind === "program") {
      e.append(node("pre", "", entry.code));
      for (const call of entry.calls) {
        const details = node("details");
        details.append(
          node(
            "summary",
            "",
            `${call.name} · ${entry.execution_ms.toFixed(1)} ms · inspect arguments & result`,
          ),
          node("pre", "", JSON.stringify(call, null, 2)),
        );
        e.append(details);
      }
    } else e.append(node("p", "", entry.content));
    $("trace").append(e);
  }
  for (const change of r.changes) {
    const e = node("div", "change");
    e.append(
      node("h3", "", `${change.table} · ${change.key}`),
      node(
        "p",
        "transition",
        `${change.before.status || "record"} → ${change.after.status || "updated"}`,
      ),
    );
    const refunds =
      change.after.payment_history
        ?.slice(change.before.payment_history?.length || 0)
        .filter((p) => p.transaction_type === "refund") || [];
    refunds.forEach((refund) =>
      e.append(
        node(
          "p",
          "",
          `${money(refund.amount)} refunded to ${refund.payment_method_id}`,
        ),
      ),
    );
    const details = node("details");
    details.append(
      node("summary", "", "Inspect before / after"),
      node(
        "pre",
        "",
        JSON.stringify({ before: change.before, after: change.after }, null, 2),
      ),
    );
    e.append(details);
    $("changes").append(e);
  }
  if (!r.changes.length)
    $("changes").append(node("p", "note", "No records changed."));
  $("checks").append(
    check(
      "Official final-state reward",
      r.official_check.reward === 1,
      String(r.official_check.reward),
    ),
    check(
      "No-op control",
      r.noop_control.reward === 0,
      `Reward ${r.noop_control.reward}`,
    ),
    check(
      "Only one order cancelled",
      r.partial_control.reward === 0,
      `Reward ${r.partial_control.reward}`,
    ),
    check(
      "Orphan order owners",
      evidence.preparation[condition].orphan_order_users === 0,
      String(evidence.preparation[condition].orphan_order_users),
    ),
    check(
      "Missing customer-order links",
      evidence.preparation[condition].missing_user_order_links === 0,
      String(evidence.preparation[condition].missing_user_order_links),
    ),
  );
  $("checks").append(
    node(
      "p",
      "note",
      `${r.reported_tokens.toLocaleString()} total reported tokens across agent and user calls, including cached input as reported by the CLI. Costs are provider-reported, not independently billed measurements.`,
    ),
  );
  if (r.failure) $("checks").append(node("p", "note", r.failure));
}
async function load() {
  if (loading) return;
  loading = true;
  try {
    evidence = await api("");
    renderOverview();
    renderCondition();
    $("error").hidden = true;
  } catch (e) {
    $("error").textContent = e.message;
    $("error").hidden = false;
  } finally {
    loading = false;
  }
}
["original", "expanded"].forEach((c) =>
  $(c).addEventListener("click", () => {
    condition = c;
    renderCondition();
  }),
);
$("replay").addEventListener("click", async () => {
  $("replay").disabled = true;
  $("replay-result").hidden = false;
  $("replay-result").textContent =
    "Executing the saved programs against a fresh environment…";
  try {
    const r = await api(`/${condition}/replay`, { method: "POST" });
    $("replay-result").textContent =
      `Official state reward: ${r.official_check.reward} / 1. Recorded state matched: ${r.matches_recorded_state ? "yes" : "no"}. ${r.tool_calls.length} actual tool calls in ${r.execution_ms.toFixed(1)} ms. No model call was made.`;
  } catch (e) {
    $("replay-result").textContent = e.message;
  } finally {
    $("replay").disabled = false;
  }
});
setInterval(() => {
  if (
    evidence &&
    Object.values(evidence.conditions).some((r) => r.status !== "complete")
  )
    load();
}, 10000);

let dbOffset = 0,
  dbTotal = 0,
  dbSequence = 0;
const dbLimit = 25;
function dbColumns(table) {
  return table === "users"
    ? ["Name", "Email", "City", "Orders"]
    : table === "orders"
      ? ["Customer", "Status", "Items", "Paid"]
      : ["Name", "Variants"];
}
function dbValues(table, r) {
  if (table === "users")
    return [
      `${r.name?.first_name || ""} ${r.name?.last_name || ""}`,
      r.email,
      r.address?.city,
      r.orders?.length || 0,
    ];
  if (table === "orders")
    return [
      r.user_id,
      r.status,
      r.items?.length || 0,
      money(
        (r.payment_history || [])
          .filter((p) => p.transaction_type === "payment")
          .reduce((n, p) => n + p.amount, 0),
      ),
    ];
  return [r.name, Object.keys(r.variants || {}).length];
}
async function inspectRecord(id, condition, table) {
  try {
    const r = await api(
      `/record/${condition}/${table}/${encodeURIComponent(id)}`,
    );
    $("record-title").textContent = id;
    $("record-origin").textContent =
      `${condition.toUpperCase()} · ${table.toUpperCase()} · ${r.origin.toUpperCase()}`;
    $("record-json").textContent = JSON.stringify(r.record, null, 2);
    $("record-comparison").hidden = true;
    if (r.origin === "original") {
      $("record-description").textContent = r.matches_original
        ? "This original record is preserved exactly."
        : "This original record has changed.";
      $("record-comparison-title").textContent =
        "Record in the original database";
      $("record-original-json").textContent = JSON.stringify(
        r.original_record,
        null,
        2,
      );
      $("record-comparison").hidden = false;
    } else if (r.matching_template_count) {
      $("record-description").textContent =
        `Added order. Its status and ordered items match ${r.matching_template_count} original order template(s). This is a content match, not proof of exact generation lineage.`;
      $("record-comparison-title").textContent =
        `Matching original content · ${r.matching_original_order_templates[0].id}`;
      $("record-original-json").textContent = JSON.stringify(
        r.matching_original_order_templates[0].record,
        null,
        2,
      );
      $("record-comparison").hidden = false;
    } else
      $("record-description").textContent =
        "Added record. This ID does not exist in the original database.";
    $("record-dialog").showModal();
  } catch (error) {
    $("db-status").textContent = error.message;
  }
}
async function loadDatabase() {
  const sequence = ++dbSequence,
    table = $("db-table").value;
  $("db-prev").disabled = true;
  $("db-next").disabled = true;
  $("db-status").textContent = "Loading SQLite records…";
  $("db-table-content").replaceChildren(node("p", "note", "Loading records…"));
  const params = new URLSearchParams({
    origin: $("db-origin").value,
    q: $("db-search").value,
    offset: dbOffset,
    limit: dbLimit,
  });
  try {
    const data = await api(
      `/database/${$("db-condition").value}/${table}?${params}`,
    );
    if (sequence !== dbSequence) return;
    dbTotal = data.total;
    const tableElement = node("table"),
      head = node("thead"),
      heading = node("tr"),
      body = node("tbody");
    for (const label of [
      "ID · inspect record",
      "Origin",
      ...dbColumns(table),
    ]) {
      const th = node("th", "", label);
      th.scope = "col";
      heading.append(th);
    }
    head.append(heading);
    for (const row of data.rows) {
      const tr = node("tr"),
        td = node("td"),
        button = node("button", "record-link", row.id);
      button.addEventListener("click", () =>
        inspectRecord(row.id, data.condition, data.table),
      );
      td.append(button);
      tr.append(
        td,
        node(
          "td",
          row.origin === "generated" ? "origin-tag added" : "origin-tag",
          row.origin === "generated" ? "Added" : "Original",
        ),
      );
      dbValues(table, row.record).forEach((value) =>
        tr.append(node("td", "", value ?? "null")),
      );
      body.append(tr);
    }
    tableElement.append(head, body);
    $("db-table-content").replaceChildren(tableElement);
    if (!data.rows.length)
      $("db-table-content").append(
        node("p", "note", "No records match these filters."),
      );
    $("db-status").textContent = data.total
      ? `${dbOffset + 1}–${Math.min(dbOffset + dbLimit, dbTotal)} of ${dbTotal.toLocaleString()} matching ${table}`
      : "0 matching records";
    $("db-prev").disabled = dbOffset === 0;
    $("db-next").disabled = dbOffset + dbLimit >= dbTotal;
  } catch (error) {
    if (sequence === dbSequence) {
      $("db-status").textContent = error.message;
      $("db-table-content").replaceChildren();
    }
  }
}
["db-condition", "db-table", "db-origin"].forEach((id) =>
  $(id).addEventListener("change", () => {
    if (id === "db-condition" && $(id).value === "original")
      $("db-origin").value = "all";
    dbOffset = 0;
    loadDatabase();
  }),
);
let searchTimer;
$("db-search").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    dbOffset = 0;
    loadDatabase();
  }, 250);
});
$("db-prev").addEventListener("click", () => {
  dbOffset = Math.max(0, dbOffset - dbLimit);
  loadDatabase();
});
$("db-next").addEventListener("click", () => {
  dbOffset += dbLimit;
  loadDatabase();
});
$("close-record").addEventListener("click", () => $("record-dialog").close());
function renderDiversity(q) {
  const cohorts = q.customer_diversity,
    added = cohorts.generated;
  const paymentNames = {
    credit_card: "Credit card",
    gift_card: "Gift card",
    paypal: "PayPal",
  };
  $("identity-coverage").textContent =
    `${added.email_domain_count} domains · ${added.email_format_count} formats`;
  $("basket-coverage").textContent =
    `${q.distinct_generated_baskets.toLocaleString()} / ${q.generated_orders.toLocaleString()}`;
  $("diversity-scope").textContent = q.diversity_scope;
  $("profile-metrics").replaceChildren(
    metric(
      "Full-name combinations",
      added.distinct_full_names,
      `${added.distinct_first_names} first names, ${added.distinct_last_names} last names`,
    ),
    metric(
      "Geographic groups",
      added.geographic_groups,
      "City, state, and ZIP kept together",
    ),
    metric(
      "Payment types",
      Object.keys(added.payment_types).length,
      Object.keys(added.payment_types)
        .map((type) => paymentNames[type] || type)
        .join(", "),
    ),
    metric(
      "Emails without numbers",
      `${added.without_numeric_suffix} / ${added.users}`,
      `${added.duplicate_emails} repeated addresses; ${added.invalid_emails} invalid`,
    ),
  );
  for (const [id, field] of [
    ["domain-chart", "email_domains"],
    ["format-chart", "email_formats"],
  ]) {
    const host = $(id),
      legend = node("div", "legend");
    host.replaceChildren();
    for (const [index, label] of [
      "Original customers",
      "Added customers",
    ].entries()) {
      const entry = node("span");
      entry.append(
        node("i", index ? "green" : ""),
        document.createTextNode(label),
      );
      legend.append(entry);
    }
    host.append(legend);
    const distributions = {};
    for (const [label, cohort] of Object.entries(cohorts)) {
      distributions[label] = { ...cohort[field] };
      if (field === "email_formats" && cohort.other_email_formats)
        distributions[label].other = cohort.other_email_formats;
    }
    for (const value of [
      ...new Set(Object.values(distributions).flatMap((d) => Object.keys(d))),
    ].sort()) {
      const row = node("div", "chart-row"),
        bars = node("div", "bars");
      row.append(node("span", "", value));
      for (const [index, label] of ["original", "generated"].entries()) {
        const count = distributions[label][value] || 0;
        const share = cohorts[label].users ? count / cohorts[label].users : 0;
        const barRow = node("div", "bar-row"),
          bar = node("div", `bar ${index ? "expanded" : ""}`);
        bar.style.width = `${share * 75}%`;
        barRow.append(
          bar,
          node("span", "", `${count} · ${(share * 100).toFixed(1)}%`),
        );
        bars.append(barRow);
      }
      row.append(bars);
      host.append(row);
    }
  }
  const table = node("table"),
    heading = node("tr"),
    head = node("thead"),
    body = node("tbody");
  for (const label of [
    "Customer · inspect",
    "Email",
    "Format",
    "Location",
    "Order · inspect",
    "Basket",
  ])
    heading.append(node("th", "", label));
  head.append(heading);
  for (const example of q.diversity_examples) {
    const row = node("tr"),
      user = node("td"),
      order = node("td");
    const userLink = node(
      "button",
      "record-link",
      example.name || example.user_id,
    );
    userLink.addEventListener("click", () =>
      inspectRecord(example.user_id, "expanded", "users"),
    );
    user.append(userLink);
    const orderLink = node("button", "record-link", example.status);
    orderLink.addEventListener("click", () =>
      inspectRecord(example.order_id, "expanded", "orders"),
    );
    order.append(orderLink);
    const basket = example.items
      .map((item) => `${item.name} (${Object.values(item.options).join(", ")})`)
      .join("; ");
    const basketCell = node("td", "", basket);
    basketCell.title = basket;
    row.append(
      user,
      node("td", "", example.email),
      node("td", "", example.email_format),
      node("td", "", [example.city, example.state].filter(Boolean).join(", ")),
      order,
      basketCell,
    );
    body.append(row);
  }
  table.append(head, body);
  $("diversity-examples").replaceChildren(table);
}
async function loadQuality() {
  try {
    const q = await api("/quality");
    const version = q.generation?.version || 1;
    renderDiversity(q);
    const healthy =
      q.preservation_rate === 1 &&
      q.relationship_violation_totals.expanded === 0 &&
      q.tracking.expanded.identifiers_shared_across_orders === 0;
    $("quality-verdict").classList.toggle(
      "healthy",
      healthy && q.novel_basket_rate > 0.95,
    );
    $("quality-verdict").textContent =
      `Generator v${version}. ${q.preserved_records.toLocaleString()} original records preserved; ${q.relationship_violation_totals.expanded} invalid references; ${q.tracking.expanded.identifiers_shared_across_orders} shared tracking IDs. ${(q.novel_basket_rate * 100).toFixed(1)}% of added baskets have product-and-option combinations absent from the seed data. This uses the existing catalog; it does not introduce new product types or establish overall semantic realism.`;
    $("quality-metrics").replaceChildren(
      metric(
        "Original preservation",
        `${(q.preservation_rate * 100).toFixed(0)}%`,
        `${q.preserved_records.toLocaleString()} / ${q.original_records.toLocaleString()} records unchanged`,
      ),
      metric(
        "New basket combinations",
        `${(q.novel_basket_rate * 100).toFixed(1)}%`,
        "Ignores IDs, prices, status, and item sequence",
      ),
      metric(
        "Distinct added baskets",
        `${q.distinct_generated_baskets} / ${q.generated_orders}`,
        `${(q.duplicate_basket_rate * 100).toFixed(1)}% repeats beyond first occurrence`,
      ),
      metric(
        "Product mix shift",
        `${(q.product_total_variation_distance * 100).toFixed(1)}%`,
        "Total variation distance from seed product choices",
      ),
    );
    $("signature-definition").textContent =
      q.basket_signature_definition +
      " Legacy status-and-items metric: " +
      q.signature_definition;
    $("quality-checks").replaceChildren(
      check(
        "SQLite integrity (both files)",
        Object.values(q.sqlite_integrity).every((v) => v === "ok"),
        Object.values(q.sqlite_integrity).every((v) => v === "ok")
          ? "OK"
          : "Failed",
      ),
      check(
        "SQLite matches benchmark JSON",
        Object.values(q.sqlite_payload_matches_json).every(Boolean),
        Object.values(q.sqlite_payload_matches_json).every(Boolean)
          ? "Exact match"
          : "Mismatch",
      ),
      check(
        "Invalid relationships",
        q.relationship_violation_totals.expanded === 0,
        String(q.relationship_violation_totals.expanded),
      ),
      check(
        "Duplicate email values",
        q.duplicate_email_values.expanded === 0,
        String(q.duplicate_email_values.expanded),
      ),
      check(
        "Shared shipment tracking IDs",
        q.tracking.expanded.identifiers_shared_across_orders === 0,
        String(q.tracking.expanded.identifiers_shared_across_orders),
      ),
    );
    if (q.generation) {
      const g = q.generation,
        n = Object.values(g.validation.errors).reduce((a, b) => a + b, 0);
      $("quality-checks").append(
        check("Payment / refund / shipment violations", n === 0, String(n)),
        check(
          "Original-tool behavior probes",
          g.behavior_probes.failures.length === 0,
          `${g.behavior_probes.total - g.behavior_probes.failures.length} / ${g.behavior_probes.total}`,
        ),
      );
      $("quality-checks").append(
        node(
          "p",
          "note",
          "Behavior probes check generated orders with the original tools. These are deterministic checks, not extra agent attempts or benchmark tasks.",
        ),
      );
    }
    $("version-comparison").hidden = !q.previous_version;
    if (q.previous_version) {
      const previous = q.previous_version,
        host = $("version-chart");
      host.replaceChildren();
      const legend = node("div", "legend");
      for (const [index, label] of [
        "Previous snapshot",
        `Current v${version}`,
      ].entries()) {
        const e = node("span");
        e.append(
          node("i", index ? "green" : ""),
          document.createTextNode(label),
        );
        legend.append(e);
      }
      host.append(legend);
      for (const [label, field] of [
        ["New baskets ↑", "novel_basket_rate"],
        ["Repeat baskets ↓", "duplicate_basket_rate"],
        ["Status shift ↓", "status_total_variation_distance"],
        ["Product mix shift ↓", "product_total_variation_distance"],
        ["Orders/customer shift ↓", "orders_per_user_total_variation_distance"],
      ]) {
        const row = node("div", "chart-row"),
          bars = node("div", "bars");
        row.append(node("span", "", label));
        for (const [index, data] of [previous, q].entries()) {
          const r = node("div", "bar-row"),
            bar = node("div", `bar ${index ? "expanded" : ""}`);
          bar.style.width = `${data[field] * 80}%`;
          r.append(bar, node("span", "", `${(data[field] * 100).toFixed(1)}%`));
          bars.append(r);
        }
        row.append(bars);
        host.append(row);
      }
      $("version-note").textContent =
        `Shared tracking IDs: ${previous.tracking.expanded.identifiers_shared_across_orders} previously; ${q.tracking.expanded.identifiers_shared_across_orders} currently. Both snapshots are retained. Rollout provenance is recorded with each run.`;
      if (!$("db-condition").querySelector('option[value="previous"]')) {
        const opt = node("option", "", "Expanded (previous)");
        opt.value = "previous";
        $("db-condition").append(opt);
      }
      $("db-condition").querySelector('option[value="expanded"]').textContent =
        `Expanded v${version} (current)`;
    }
    const host = $("status-chart"),
      legend = node("div", "legend");
    host.replaceChildren();
    for (const label of ["original", "generated"]) {
      const e = node("span");
      e.append(
        node("i", label === "generated" ? "green" : ""),
        document.createTextNode(
          label === "generated" ? "Added orders" : "Original orders",
        ),
      );
      legend.append(e);
    }
    host.append(legend);
    for (const status of [
      ...new Set([
        ...Object.keys(q.status_distribution.original),
        ...Object.keys(q.status_distribution.generated),
      ]),
    ].sort()) {
      const row = node("div", "chart-row"),
        bars = node("div", "bars");
      row.append(node("span", "", status));
      for (const label of ["original", "generated"]) {
        const total = Object.values(q.status_distribution[label]).reduce(
            (a, b) => a + b,
            0,
          ),
          share = (q.status_distribution[label][status] || 0) / total;
        const r = node("div", "bar-row"),
          bar = node("div", `bar ${label === "generated" ? "expanded" : ""}`);
        bar.style.width = `${share * 160}%`;
        r.append(bar, node("span", "", `${(share * 100).toFixed(1)}%`));
        bars.append(r);
      }
      row.append(bars);
      host.append(row);
    }
    $("status-distance").textContent =
      `Status shift: ${(q.status_total_variation_distance * 100).toFixed(1)}% TVD. Basket-size shift: ${(q.basket_size_total_variation_distance * 100).toFixed(1)}%. Orders-per-customer shift: ${(q.orders_per_user_total_variation_distance * 100).toFixed(1)}%. TVD is 0% for identical proportions and 100% for disjoint distributions; it does not measure semantic realism.`;
  } catch (error) {
    $("quality-verdict").textContent = error.message;
  }
}
Promise.all([load(), loadDatabase(), loadQuality()]).then(() => {
  const anchor = document.getElementById(location.hash.slice(1));
  if (anchor) anchor.scrollIntoView({ block: "start" });
});
