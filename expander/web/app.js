"use strict";
const $ = (selector) => document.querySelector(selector);
const number = (value) => Number(value).toLocaleString();
const steps = ["upload", "scale", "review", "results"];
let environment = null,
  templates = {},
  busy = false,
  backendAvailable = false,
  backends = [],
  defaultBackend = "gateway",
  currentStep = "upload";
function selectedBackend() {
  return environment?.recipe.backend || defaultBackend;
}
function sourceLabel(source) {
  return (
    {
      schema: "From database",
      documented: "From docs",
      inferred: "AI suggestion",
      manual: "Custom",
    }[source] || "Custom"
  );
}
function generatorDescription(gen) {
  return {
    sequence: "new unique values",
    sample: "reuse existing values",
    reference: `link to ${gen.target_table}`,
    integer: "random whole numbers",
    number: "random decimals",
    choice: gen.values?.every((v) => v === null)
      ? "leave empty"
      : "pick from a list",
    date: "random dates",
    text: "AI-generated text",
    model: "joint AI generation",
    derived: "calculated from other fields",
    bound: "set by a reviewed relationship",
  }[gen.kind];
}
function ruleDescription(r) {
  if (r.template === "range")
    return `${r.table}.${r.field} ${r.min !== null && r.min !== undefined ? "≥ " + r.min : ""}${r.min !== null && r.min !== undefined && r.max !== null && r.max !== undefined ? " and " : ""}${r.max !== null && r.max !== undefined ? "≤ " + r.max : ""}`;
  if (r.template === "allowed_values")
    return `${r.table}.${r.field} must be one of: ${(r.values || []).join(", ")}`;
  if (r.template === "relationship")
    return `${r.table}.${r.field} must reference ${r.target_table}.${r.target_field}`;
  if (r.template === "field_order")
    return `${r.table}.${r.field} ${r.operator || "<"} ${r.other}`;
  if (r.template === "capacity")
    return `${r.table} allocations must stay within ${r.target_table} capacity`;
  return `AI review: ${r.table} data should be plausible`;
}
function syncBackend() {
  const backend = backends.find((item) => item.name === selectedBackend());
  backendAvailable = backend?.available || false;
  $("#backend-select").value = selectedBackend();
  $("#backend-status").textContent = backendAvailable
    ? (selectedBackend() === "gateway" ? "Configured on server" : "Installed on server")
    : (selectedBackend() === "gateway" ? "Not configured on server" : "Not installed on server");
  $("#recommend-button").textContent =
    `Suggest with ${backend?.label || selectedBackend()}`;
}
function totals() {
  if (!environment) return { before: 0, after: 0, added: 0, tables: 0 };
  const before = environment.schema.tables.reduce((sum, t) => sum + t.count, 0),
    after = environment.recipe.entities.reduce(
      (sum, e) => sum + e.target_count,
      0,
    );
  return {
    before,
    after,
    added: after - before,
    tables: environment.recipe.entities.filter(
      (e) =>
        e.target_count >
        environment.schema.tables.find((t) => t.name === e.table).count,
    ).length,
  };
}
function persist() {
  if (!environment) return;
  environment.step = currentStep;
  try {
    localStorage.setItem("expander-draft-v1", JSON.stringify(environment));
    $("#draft-state").textContent = "Draft saved locally";
  } catch {
    $("#draft-state").textContent = "Browser storage full. Export your recipe.";
  }
}
function change(action, rerender = false) {
  action();
  persist();
  if (rerender) renderRecipe();
  refreshReadiness();
}
function activate(step) {
  if (!steps.includes(step)) return;
  if (step !== "upload" && !environment) return;
  if (step === "results" && !environment?.lastResult) return;
  currentStep = step;
  for (const name of steps) $(`#${name}-view`).hidden = name !== step || busy;
  if (environment) {
    if (step === "scale") renderScale();
    if (step === "review") renderRecipe();
    if (step === "results") renderResults(environment.lastResult, false);
    persist();
  }
  refreshReadiness();
  window.scrollTo({ top: 0, behavior: "instant" });
}
function setBusy(value) {
  busy = value;
  for (const name of steps)
    $(`#${name}-view`).hidden = value || name !== currentStep;
  $("#running-panel").hidden = !value;
  for (const selector of [
    "#database-file",
    "#docs-file",
    "#tools-file",
    "#demo-button",
    "#start-over",
    "#backend-select",
    "#load-recipe",
    "#save-recipe",
  ])
    $(selector).disabled = value;
  refreshReadiness();
}
function refreshReadiness() {
  const total = totals();
  for (const button of document.querySelectorAll("[data-step]")) {
    const step = button.dataset.step;
    button.disabled =
      busy ||
      (step !== "upload" && !environment) ||
      (step === "results" && !environment?.lastResult) ||
      (step === "review" && !total.added);
    button.classList.toggle("current", step === currentStep);
    button.classList.toggle(
      "done",
      steps.indexOf(step) < steps.indexOf(currentStep),
    );
    if (step === currentStep) button.setAttribute("aria-current", "step");
    else button.removeAttribute("aria-current");
  }
  $("#import-submit").disabled = busy || !$("#database-file").files.length;
  if (!environment) return;
  $("#review-button").disabled =
    busy ||
    total.added <= 0 ||
    [...document.querySelectorAll("#scale-tables input")].some(
      (input) => !input.checkValidity(),
    );
  $("#scale-total").replaceChildren(
    node(
      "strong",
      total.added > 0
        ? `${number(total.added)} new rows across ${total.tables} ${total.tables === 1 ? "table" : "tables"}`
        : "Choose at least one table to expand.",
    ),
  );
  $("#scale-total").append(
    node(
      "p",
      `${number(total.before)} existing → ${number(total.after)} final rows`,
    ),
  );
  $("#review-summary").replaceChildren(
    node(
      "strong",
      `${number(total.before)} existing + ${number(total.added)} new = ${number(total.after)} final rows`,
    ),
  );
  $("#review-summary").append(
    node(
      "p",
      `${total.tables} ${total.tables === 1 ? "table will" : "tables will"} grow. Original records and database structure stay intact.`,
    ),
  );
  const blockers = [];
  const pending = environment.recipe.rules.filter(
    (rule) =>
      !rule.confirmed &&
      !(
        environment.recipe.unresolved_policy === "skip_inferred" &&
        rule.source === "inferred"
      ),
  );
  if (pending.length)
    blockers.push(
      `${pending.length} ${pending.length === 1 ? "rule needs" : "rules need"} your review. Check the settings, then tick “Reviewed and ready to use” for each rule you accept.`,
    );
  if (total.added <= 0)
    blockers.push("No new rows selected. Go back to Choose the size.");
  for (const entity of environment.recipe.entities) {
    const table = environment.schema.tables.find(
      (t) => t.name === entity.table,
    );
    if (entity.target_count <= table.count) continue;
    if (table.columns.some((c) => !c.hidden && c.opaque)) {
      blockers.push(`${entity.table} contains opaque binary data. Keep it at its original size.`);
      continue;
    }
    for (const [field, gen] of Object.entries(entity.generators)) {
      const col = table.columns.find((c) => c.name === field);
      if (gen.kind === "sample" && col?.non_null_count === 0)
        blockers.push(
          `${entity.table}.${field} has no existing values to copy. Open Customize fields and choose another generator, or ask AI for settings.`,
        );
    }
  }
  const usesModel =
    environment.recipe.entities.some(
      (e) =>
        e.target_count >
          environment.schema.tables.find((t) => t.name === e.table).count &&
        Object.values(e.generators).some((g) => ["text", "model"].includes(g.kind)),
    ) ||
    environment.recipe.rules.some(
      (r) => r.template === "plausibility" && r.confirmed,
    );
  if (usesModel && !backendAvailable)
    blockers.push(
      `This recipe needs ${selectedBackend()}, but its CLI is not installed on the server. Choose an available model or remove AI-only settings.`,
    );
  if (
    environment.recipe.mess_rate > 0 &&
    !environment.recipe.mess_targets.length
  )
    blockers.push(
      "Select at least one text field for missing values, or set the missing-value percentage to zero.",
    );
  $("#build-status").textContent = blockers.length
    ? "Review these settings first."
    : "Ready to create a larger copy?";
  $("#build-hint").textContent =
    blockers[0] || "We validate new rows before publishing the result.";
  $("#review-blockers").textContent = blockers.join(" ");
  $("#build-button").disabled = busy || blockers.length > 0;
  $("#recommend-button").disabled = busy || !backendAvailable;
  for (const section of document.querySelectorAll(".rule")) {
    const rule = environment.recipe.rules.find(
      (r) => r.id === section.dataset.ruleId,
    );
    if (rule)
      section.querySelector(".rule-title").textContent = ruleDescription(rule);
  }
}
function installEnvironment(value) {
  environment = {
    ...value,
    sourceName: value.sourceName || "Imported database",
  };
  $("#source-info").hidden = false;
  $("#source-name").textContent = environment.sourceName;
  $("#source-detail").textContent =
    `${environment.schema.tables.length} tables · ${number(environment.schema.tables.reduce((sum, t) => sum + t.count, 0))} existing rows`;
  renderData();
  activate("scale");
  notice("Database read successfully. Choose what to expand below.");
}
function renderScale() {
  const root = $("#scale-tables");
  root.replaceChildren();
  const head = node("div", undefined, "scale-head");
  for (const label of ["Table", "Existing", "Rows to add", "Final"])
    head.append(node("span", label));
  root.append(head);
  $("#database-summary").textContent =
    `${environment.schema.tables.length} tables found in ${environment.sourceName}`;
  for (const entity of environment.recipe.entities) {
    const table = environment.schema.tables.find(
        (t) => t.name === entity.table,
      ),
      row = node("div", undefined, "scale-row"),
      opaque = table.columns.some((c) => c.opaque && !c.hidden);
    const title = node("div"),
      label = node("label", undefined, "table-toggle"),
      checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.checked = entity.target_count > table.count;
    checkbox.disabled = opaque && !checkbox.checked;
    checkbox.setAttribute("aria-label", `Expand ${entity.table}`);
    label.append(checkbox, node("strong", entity.table));
    title.append(label);
    const note = node(
      "p",
      opaque ? "Binary columns are preserved" : table.foreign_keys.length ? "Relationships detected" : "",
      "table-note",
    );
    if (note.textContent) title.append(note);
    const current = node("span", number(table.count), "current-count"),
      final = node("span", number(entity.target_count), "final-count"),
      input = node("input");
    input.type = "number";
    input.min = 0;
    input.max = 100000;
    input.step = 1;
    input.value = entity.target_count - table.count;
    input.disabled = !checkbox.checked || opaque;
    input.setAttribute("aria-label", `New rows for ${entity.table}`);
    checkbox.onchange = () => {
      entity.target_count = checkbox.checked
        ? table.count + Math.min(100000, Math.max(1, table.count))
        : table.count;
      persist();
      renderScale();
      refreshReadiness();
    };
    input.oninput = () => {
      if (input.value !== "" && input.checkValidity()) {
        entity.target_count = table.count + Number(input.value);
        final.textContent = number(entity.target_count);
        persist();
      }
      refreshReadiness();
    };
    row.append(title, current, input, final);
    root.append(row);
  }
}
function node(tag, text, className) {
  const result = document.createElement(tag);
  if (text !== undefined) result.textContent = text;
  if (className) result.className = className;
  return result;
}
function notice(message, error = false, running = false) {
  const target = $("#notice");
  target.hidden = !message;
  target.textContent = message;
  target.className = error ? "error" : running ? "running" : "";
}
async function api(path, body) {
  const response = await fetch(
    path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  const value = await response.json();
  if (!response.ok)
    throw new Error(
      typeof value.detail === "string"
        ? value.detail
        : JSON.stringify(value.detail),
    );
  return value;
}
function field(label, value, update, options = {}) {
  const wrapper = node("label", label);
  const input = node(
    options.choices ? "select" : options.multiline ? "textarea" : "input",
  );
  input.setAttribute("aria-label", label);
  if (options.choices) {
    for (const item of options.choices) {
      const [key, text] = Array.isArray(item) ? item : [item, item];
      const option = node("option", text);
      option.value = key;
      input.append(option);
    }
  } else if (!options.multiline) input.type = options.number ? "number" : "text";
  input.value = options.json ? JSON.stringify(value ?? [], null, options.multiline ? 2 : undefined) : (value ?? "");
  if (options.number) input.step = "any";
  input.addEventListener("change", () => {
    try {
      let next = options.json
        ? JSON.parse(input.value)
        : options.number
          ? input.value === ""
            ? null
            : Number(input.value)
          : input.value;
      if (options.json && !Array.isArray(next))
        throw new Error("Enter a JSON array");
      if (options.number && next !== null && !Number.isFinite(next))
        throw new Error("Enter a finite number");
      input.setCustomValidity("");
      update(next);
    } catch (error) {
      input.setCustomValidity(error.message);
      input.reportValidity();
    }
  });
  wrapper.append(input);
  return wrapper;
}
function tableNames() {
  return environment.schema.tables.map((t) => t.name);
}
function columnNames(table) {
  return (
    environment.schema.tables
      .find((t) => t.name === table)
      ?.columns.map((c) => c.name) || []
  );
}
function renderRecipe() {
  const expanded = new Set(
    [...document.querySelectorAll(".entity details[open]")].map(
      (el) => el.dataset.table,
    ),
  );
  syncBackend();
  const recipe = environment.recipe;
  $("#recipe-name").value = recipe.name;
  $("#seed").value = recipe.seed;
  $("#batch-size").value = recipe.batch_size;
  $("#policy").value = recipe.unresolved_policy;
  $("#mess-rate").value = recipe.mess_rate * 100;
  const entities = $("#entity-list");
  entities.replaceChildren();
  for (const entity of recipe.entities) {
    const section = node("div", undefined, "entity"),
      head = node("div", undefined, "entity-head");
    const seed = environment.schema.tables.find((t) => t.name === entity.table);
    head.append(
      node("h3", entity.table),
      node("span", `${seed?.count ?? "?"} existing rows`),
    );
    head.append(
      node(
        "span",
        `${number(entity.target_count - seed.count)} new rows · ${number(entity.target_count)} final`,
      ),
    );
    section.append(head);
    const details = node("details");
    const description = node(
      "p",
      Object.entries(entity.generators)
        .map(([name, gen]) => `${name}: ${generatorDescription(gen)}`)
        .join(" · "),
      "generator-summary",
    );
    section.append(description);
    details.dataset.table = entity.table;
    details.open = expanded.has(entity.table);
    const summary = node(
      "summary",
      `Customize ${Object.keys(entity.generators).length} fields`,
    );
    details.append(summary);
    for (const [name, gen] of Object.entries(entity.generators)) {
      const row = node("div", undefined, "field-row");
      row.append(node("span", name, "field-name"));
      if (gen.kind === "bound") {
        row.append(node("span", "Set by a reviewed relationship"));
        details.append(row);
        continue;
      }
      row.append(
        field(
          "Generator",
          gen.kind,
          (value) =>
            change(() => {
              const next = {
                kind: value,
                min: 0,
                max: 100,
                start: "2026-01-01",
                days: 365,
                prefix: "expanded-",
                values: [],
                guidance: "",
                sampling: "frequency",
                unique: false,
                value_format: "none",
                reference_scope: "all",
                weights: [],
                operation: "sum",
                precision: 2,
                inputs: [],
              };
              if (value === "choice") next.values = ["value"];
              if (value === "reference") {
                next.target_table = tableNames()[0];
                next.target_field = columnNames(next.target_table)[0];
              }
              entity.generation_groups = (entity.generation_groups || [])
                .map((group) => ({ ...group, fields: group.fields.filter((f) => f !== name) }))
                .filter((group) => group.fields.length);
              if (value === "model") {
                let group = entity.generation_groups.find((g) => (g.mode || "model") === "model");
                if (!group) {
                  group = { mode: "model", fields: [], guidance: "Generate these related fields consistently.", axes: {} };
                  entity.generation_groups.push(group);
                }
                group.fields.push(name);
              }
              if (value === "derived") next.inputs = seed.columns
                .filter((c) => c.name !== name && entity.generators[c.name] && /INT|REAL|FLOA|DOUB|NUMERIC|DECIMAL/i.test(c.type))
                .map((c) => c.name).slice(0, 1);
              entity.generators[name] = next;
            }, true),
          {
            choices: [
              ["sample", "Reuse existing values"],
              ["sequence", "New unique values"],
              ["integer", "Random whole number"],
              ["number", "Random decimal"],
              ["choice", "Pick from a list"],
              ["reference", "Link to another table"],
              ["text", "AI-generated text"],
              ["model", "Joint AI generation"],
              ["derived", "Calculate from other fields"],
              ["date", "Random date"],
            ],
          },
        ),
      );
      const params = node("div", undefined, "generator-params");
      const add = (key, label, options = {}) =>
        params.append(
          field(
            label,
            gen[key] ?? ({ sampling: "frequency", value_format: "none", reference_scope: "all", operation: "sum" }[key]),
            (value) => change(() => (gen[key] = value)),
            options,
          ),
        );
      if (["integer", "number"].includes(gen.kind)) {
        add("min", "Minimum", { number: true });
        add("max", "Maximum", { number: true });
        if (gen.kind === "number") add("precision", "Decimal places", { number: true });
      }
      if (gen.kind === "choice") {
        add("values", "Values (JSON array)", { json: true });
        add("weights", "Relative weights (JSON array, empty for uniform)", { json: true });
        add("sampling", "Sampling", { choices: [["frequency", "Sample with the selected probabilities"], ["coverage", "Balance distinct choices"]] });
      }
      if (gen.kind === "sequence") {
        const column = seed.columns.find((c) => c.name === name);
        if (/INT|REAL|FLOA|DOUB|NUMERIC|DECIMAL/i.test(column?.type || "")) {
          params.append(
            node("p", "Continues numeric values above the existing maximum."),
          );
        } else add("prefix", "Prefix for new text values");
      }
      if (["text", "model"].includes(gen.kind)) {
        add("guidance", "Text generation guidance");
        add("value_format", "Required format", { choices: ["none", "email", "date", "datetime", "json"] });
        const label = node("label", "Require new, unique text values");
        const checkbox = node("input");
        checkbox.type = "checkbox";
        checkbox.checked = gen.unique === true;
        checkbox.addEventListener("change", () =>
          change(() => (gen.unique = checkbox.checked)),
        );
        label.prepend(checkbox);
        params.append(label);
      }
      if (gen.kind === "derived") {
        add("operation", "Calculation", { choices: ["sum", "product", "difference"] });
        add("inputs", "Input fields (JSON array)", { json: true });
        add("precision", "Decimal places", { number: true });
      }
      if (gen.kind === "date") {
        add("start", "Start date (YYYY-MM-DD)");
        add("days", "Date range in days", { number: true });
      }
      if (gen.kind === "reference") {
        params.append(
          field(
            "Target table",
            gen.target_table,
            (value) =>
              change(() => {
                gen.target_table = value;
                gen.target_field = columnNames(value)[0];
              }, true),
            { choices: tableNames() },
          ),
        );
        add("target_field", "Target field", {
          choices: columnNames(gen.target_table),
        });
        add("reference_scope", "Link targets", { choices: [["all", "All records"], ["generated", "New records only"]] });
      }
      if (gen.kind === "sample") {
        add("sampling", "Sampling", { choices: [["frequency", "Preserve seed frequencies"], ["coverage", "Balance distinct seed values"]] });
      }
      row.append(params);
      details.append(row);
    }
    details.append(field("Related field groups (JSON array)", entity.generation_groups || [],
      (value) => change(() => (entity.generation_groups = value)), { json: true, multiline: true }));
    details.append(field("Diversity targets (JSON array)", entity.diversity || [],
      (value) => change(() => (entity.diversity = value)), { json: true, multiline: true }));
    section.append(details);
    entities.append(section);
  }
  const rules = $("#rules-list");
  rules.replaceChildren();
  $("#rule-count").textContent = recipe.rules.length;
  if (!recipe.rules.length)
    rules.append(
      node(
        "p",
        "No additional rules. Existing SQLite constraints still apply.",
      ),
    );
  for (const rule of recipe.rules) {
    const section = node("div", undefined, "rule"),
      top = node("div", undefined, "rule-top");
    const heading = node("div", undefined, "rule-heading");
    heading.append(node("strong", ruleDescription(rule), "rule-title"));
    section.dataset.ruleId = rule.id;
    section.append(heading);
    const ruleEditor = node("details");
    ruleEditor.open = !rule.confirmed;
    ruleEditor.append(node("summary", "Edit rule parameters"));
    top.append(
      field("Rule ID", rule.id, (value) => change(() => (rule.id = value))),
    );
    top.append(
      field(
        "Template",
        rule.template,
        (value) =>
          change(() => {
            const base = {
              id: rule.id,
              template: value,
              table: rule.table,
              source: "manual",
              confirmed: false,
              evidence: "",
            };
            Object.assign(rule, emptyRule(value, rule.table), base);
          }, true),
        {
          choices: Object.entries(templates).map(([key, t]) => [key, t.label]),
        },
      ),
    );
    top.append(
      field(
        "Table",
        rule.table,
        (value) =>
          change(() => {
            rule.table = value;
            for (const key of ["field", "other", "group_field", "amount_field"])
              if (rule[key]) rule[key] = columnNames(value)[0];
            rule.confirmed = false;
            rule.source = "manual";
            rule.evidence = "Configured in recipe editor.";
          }, true),
        { choices: tableNames() },
      ),
    );
    const remove = node("button", "Remove", "remove");
    remove.title =
      "Remove this additional rule; SQLite constraints remain enforced";
    remove.addEventListener("click", () =>
      change(() => recipe.rules.splice(recipe.rules.indexOf(rule), 1), true),
    );
    top.append(remove);
    ruleEditor.append(top);
    const params = node("div", undefined, "rule-params");
    for (const key of templates[rule.template].params) {
      let options = {},
        label = key.replaceAll("_", " ");
      if (["field", "other", "group_field", "amount_field"].includes(key))
        options.choices = columnNames(rule.table);
      if (key === "status_field")
        options.choices = [
          ["", "No status filter"],
          ...columnNames(rule.table),
        ];
      if (key === "target_table") options.choices = tableNames();
      if (["target_field", "capacity_field"].includes(key))
        options.choices = columnNames(rule.target_table);
      if (key === "operator") options.choices = ["<", "<=", ">", ">=", "=="];
      if (["min", "max"].includes(key)) options.number = true;
      if (["values", "statuses"].includes(key)) {
        options.json = true;
        label += " (JSON array)";
      }
      if (key === "guidance") options.multiline = true;
      params.append(
        field(
          label,
          rule[key],
          (value) =>
            change(() => {
              rule[key] = value === "" && key === "status_field" ? null : value;
              rule.confirmed = false;
              rule.source = "manual";
              rule.evidence = "Configured in recipe editor.";
              if (key === "target_table") {
                rule.target_field = columnNames(value)[0];
                rule.capacity_field = columnNames(value)[0];
              }
              if (key === "status_field" && !value) rule.statuses = [];
              section.querySelector(".review-line input").checked = false;
              section.querySelector(".source").textContent = "Custom";
              const evidence = section.querySelector(".evidence");
              if (evidence) evidence.textContent = rule.evidence;
            }, ["target_table", "status_field"].includes(key)),
          options,
        ),
      );
    }
    ruleEditor.append(params);
    const review = node("div", undefined, "review-line"),
      label = node("label", "Reviewed and ready to use"),
      checkbox = node("input");
    checkbox.type = "checkbox";
    checkbox.checked = rule.confirmed;
    checkbox.addEventListener("change", () =>
      change(() => (rule.confirmed = checkbox.checked)),
    );
    label.prepend(checkbox);
    review.append(node("span", sourceLabel(rule.source), "source"), label);
    section.append(review);
    if (rule.evidence) section.append(node("p", rule.evidence, "evidence"));
    section.append(ruleEditor);
    rules.append(section);
  }
  const targets = $("#mess-targets");
  targets.replaceChildren();
  for (const table of environment.schema.tables)
    for (const col of table.columns) {
      if (
        col.notnull ||
        col.pk ||
        col.hidden ||
        !col.type.toUpperCase().includes("TEXT") ||
        table.foreign_keys.some((f) => f.from === col.name)
      )
        continue;
      const value = `${table.name}.${col.name}`,
        label = node("label", value),
        checkbox = node("input");
      checkbox.type = "checkbox";
      checkbox.checked = recipe.mess_targets.includes(value);
      checkbox.addEventListener("change", () =>
        change(() => {
          recipe.mess_targets = checkbox.checked
            ? [...recipe.mess_targets, value]
            : recipe.mess_targets.filter((v) => v !== value);
        }),
      );
      label.prepend(checkbox);
      targets.append(label);
    }
  if (!targets.children.length)
    targets.append(node("p", "No nullable text fields available."));
}
function emptyRule(template, table) {
  const columns = columnNames(table),
    target = tableNames()[0],
    targetColumns = columnNames(target);
  return {
    id: `rule-${Date.now()}`,
    template,
    table,
    field: columns[0],
    other: columns[1] || columns[0],
    operator: "<",
    min: template === "range" ? 0 : null,
    max: null,
    values: template === "allowed_values" ? ["value"] : [],
    target_table: target,
    target_field: targetColumns[0],
    capacity_field: targetColumns[0],
    group_field: columns[0],
    amount_field: columns[1] || columns[0],
    status_field: null,
    statuses: [],
    guidance:
      template === "plausibility"
        ? "Review whether generated records are consistent with the documented domain."
        : "",
    source: "manual",
    confirmed: false,
    evidence: "",
  };
}
function dataTable(columns, rows) {
  const wrapper = node("div", undefined, "data-table"),
    table = node("table"),
    head = node("tr");
  columns.forEach((c) => head.append(node("th", c)));
  const thead = node("thead");
  thead.append(head);
  table.append(thead);
  const body = node("tbody");
  rows.forEach((values) => {
    const row = node("tr");
    values.forEach((v) => {
      const cell = node("td", v === null ? "NULL" : String(v));
      cell.title = cell.textContent;
      row.append(cell);
    });
    body.append(row);
  });
  table.append(body);
  wrapper.append(table);
  return wrapper;
}
function renderData() {
  const root = $("#seed-tables");
  root.replaceChildren();
  for (const table of environment.schema.tables) {
    root.append(node("h3", table.name, "data-title"));
    const columns = table.columns.map((c) => c.name);
    root.append(
      dataTable(
        columns,
        table.samples.map((row) => columns.map((c) => row[c])),
      ),
    );
    const detail = node("details"),
      summary = node("summary", "View schema");
    detail.append(summary, node("pre", table.sql));
    root.append(detail);
  }
}

async function pollJob(jobId, label) {
  $("#running-title").textContent = label;
  $("#running-detail").textContent =
    "Generating and validating data on the server. AI requests may take a few minutes.";
  const started = Date.now();
  setBusy(true);
  try {
    while (true) {
      $("#elapsed").textContent =
        `${Math.floor((Date.now() - started) / 1000)} seconds elapsed`;
      const job = await api(`/api/jobs/${jobId}`);
      if (job.status === "failed") throw new Error(job.error);
      if (job.status === "complete") return job.result;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  } finally {
    setBusy(false);
  }
}
async function runJob(path, body, label) {
  $("#running-title").textContent = label;
  $("#running-detail").textContent =
    "Working on the server. AI requests may take a few minutes.";
  $("#elapsed").textContent = "";
  setBusy(true);
  try {
    const { job_id } = await api(path, body);
    environment.pendingJob = {
      id: job_id,
      label,
      kind: path.endsWith("/recommend") ? "recommend" : "build",
    };
    persist();
    return await pollJob(job_id, label);
  } finally {
    delete environment.pendingJob;
    persist();
    setBusy(false);
  }
}
function renderResults(result, goToResults = true) {
  const root = $("#results-content"),
    report = result.report;
  root.replaceChildren();
  const summary = node("div", undefined, "result-summary");
  summary.append(
    node("div", "✓", "success-icon"),
    node("h1", "Your expanded database is ready."),
    node(
      "p",
      "The clean database passed its hard checks. Original records were preserved.",
    ),
  );
  root.append(summary);
  const downloads = node("div", undefined, "downloads");
  for (const [file, label, cls] of [
    ["clean.sqlite", "Download expanded database (.sqlite)", "primary"],
    ["environment.zip", "Full package + audit report", ""],
    ["messy.sqlite", "Database with missing values", ""],
  ]) {
    if (file === "messy.sqlite" && !environment.lastBuildMessRate) continue;
    const link = node("a", label, cls);
    link.href = `/api/outputs/${result.id}/${file}`;
    link.download = file;
    downloads.append(link);
  }
  root.append(
    downloads,
    node(
      "p",
      "Use the downloaded database with your existing app or evaluation tools. Keep your source file as the original.",
      "result-note",
    ),
  );
  root.append(
    dataTable(
      ["Table", "Original rows", "New rows", "Final rows"],
      report.tables.map((t) => [t.table, t.before, t.accepted, t.after]),
    ),
  );
  const details = node("details", undefined, "result-audit");
  details.append(node("summary", "See validation details and AI reviews"));
  details.append(
    dataTable(
      ["Rule", "Check", "Violations", "Status"],
      report.clean_audit.checks.map((c) => [
        c.id,
        c.template,
        c.violations,
        c.status === "pending_review"
          ? report.semantic_reviews.find((r) => r.id === c.id)?.status ||
            "not run"
          : c.status,
      ]),
    ),
  );
  for (const review of report.semantic_reviews) {
    details.append(
      node("h3", review.id, "data-title"),
      node("pre", JSON.stringify(review, null, 2)),
    );
  }
  if (!report.semantic_reviews.length)
    details.append(
      node(
        "p",
        "No AI review was configured. Structural checks passed; semantic realism was not assessed.",
        "result-note",
      ),
    );
  if (report.skipped_rules.length)
    details.append(
      node(
        "p",
        `Skipped inferred rules: ${report.skipped_rules.join(", ")}`,
        "result-note",
      ),
    );
  const messy = node("details");
  messy.append(
    node("summary", "Audit after deliberate missing values"),
    node("pre", JSON.stringify(report.messy_audit, null, 2)),
  );
  details.append(messy);
  for (const limitation of report.limitations)
    details.append(node("p", limitation, "result-note"));
  root.append(details);
  const next = node("div", undefined, "result-next"),
    again = node("button", "Change size and run again");
  again.onclick = () => activate("scale");
  next.append(
    again,
    node(
      "p",
      "You can also export the saved recipe from Review & generate to repeat these settings.",
    ),
  );
  root.append(next);
  if (goToResults) activate("results");
}
function selectedFile() {
  const file = $("#database-file").files[0];
  $("#selected-file").hidden = !file;
  $("#selected-file").textContent = file
    ? `${file.name} · ${(file.size / 1024 / 1024).toFixed(2)} MB`
    : "";
  $("#import-error").textContent =
    file && file.size > 20000000
      ? "This file is larger than 20 MB. Upload a smaller standalone snapshot."
      : "";
  refreshReadiness();
}
$("#database-file").onchange = selectedFile;
const dropzone = $("#dropzone");
for (const eventName of ["dragenter", "dragover"])
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!busy) dropzone.classList.add("dragging");
  });
for (const eventName of ["dragleave", "drop"])
  dropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    dropzone.classList.remove("dragging");
  });
dropzone.addEventListener("drop", (event) => {
  if (busy || !event.dataTransfer.files.length) return;
  const transfer = new DataTransfer();
  transfer.items.add(event.dataTransfer.files[0]);
  $("#database-file").files = transfer.files;
  selectedFile();
});
$("#import-form").onsubmit = async (event) => {
  event.preventDefault();
  if (busy) return;
  $("#import-error").textContent = "";
  $("#running-title").textContent = "Reading your database…";
  $("#running-detail").textContent =
    "Finding tables, relationships, and starter settings.";
  $("#elapsed").textContent = "";
  setBusy(true);
  try {
    const file = $("#database-file").files[0];
    if (!file) throw new Error("Choose a SQLite database first.");
    if (file.size > 20000000) throw new Error("Database exceeds 20 MB.");
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = "";
    for (let offset = 0; offset < bytes.length; offset += 8192)
      binary += String.fromCharCode(...bytes.subarray(offset, offset + 8192));
    const docs = $("#docs-file").files[0],
      tools = $("#tools-file").files[0];
    const result = await api("/api/import", {
      database: btoa(binary),
      docs: docs ? await docs.text() : "",
      tools: tools ? JSON.parse(await tools.text()) : {},
    });
    installEnvironment({ ...result, sourceName: file.name });
  } catch (error) {
    $("#import-error").textContent = error.message;
    notice("Could not read this database. " + error.message, true);
  } finally {
    setBusy(false);
  }
};
$("#demo-button").onclick = async () => {
  $("#running-title").textContent = "Loading the example…";
  $("#running-detail").textContent =
    "Preparing a small database of vehicles and bookings.";
  $("#elapsed").textContent = "";
  setBusy(true);
  try {
    installEnvironment({
      ...(await api("/api/demo", {})),
      sourceName: "car-rental.sqlite",
    });
    notice(
      "Example loaded. Suggested row counts are filled in. Review them, then continue.",
    );
  } catch (error) {
    notice(error.message, true);
  } finally {
    setBusy(false);
  }
};
for (const button of document.querySelectorAll("[data-step]"))
  button.onclick = () => activate(button.dataset.step);
$("#start-over").onclick = () => activate("upload");
$("#edit-size").onclick = () => activate("scale");
for (const button of document.querySelectorAll("[data-multiplier]"))
  button.onclick = () => {
    for (const entity of environment.recipe.entities) {
      const table = environment.schema.tables.find(
        (t) => t.name === entity.table,
      ), count = table.count;
      const added = count ? count * (Number(button.dataset.multiplier) - 1) : 1;
      entity.target_count = table.columns.some((c) => c.opaque && !c.hidden)
        ? count
        : count + Math.min(100000, added);
    }
    persist();
    renderScale();
    refreshReadiness();
  };
$("#clear-scale").onclick = () => {
  for (const entity of environment.recipe.entities)
    entity.target_count = environment.schema.tables.find(
      (t) => t.name === entity.table,
    ).count;
  persist();
  renderScale();
  refreshReadiness();
};
$("#review-button").onclick = async () => {
  try {
    environment.recipe = await api(
      `/api/environments/${environment.id}/validate`,
      environment.recipe,
    );
    activate("review");
    notice(
      "Review the generation settings below before creating your expanded database.",
    );
  } catch (error) {
    notice(error.message, true);
  }
};
$("#backend-select").onchange = (event) => {
  defaultBackend = event.target.value;
  if (environment) {
    environment.recipe.backend = defaultBackend;
    persist();
  }
  syncBackend();
  refreshReadiness();
};
$("#recommend-button").onclick = async () => {
  const targets = new Map(
    environment.recipe.entities.map((e) => [e.table, e.target_count]),
  );
  try {
    const recipe = await runJob(
      `/api/environments/${environment.id}/recommend`,
      { backend: selectedBackend() },
      `Getting suggestions from ${selectedBackend()}…`,
    );
    for (const entity of recipe.entities)
      entity.target_count = targets.get(entity.table);
    environment.recipe = recipe;
    persist();
    renderRecipe();
    refreshReadiness();
    notice(
      "Suggestions ready. Your row counts are unchanged. Review the suggested rules and mark the ones you accept.",
    );
  } catch (error) {
    notice(
      "Suggestions failed. Your previous settings are still available. " +
        error.message,
      true,
    );
  }
};
$("#build-button").onclick = async () => {
  try {
    environment.recipe = await api(
      `/api/environments/${environment.id}/validate`,
      environment.recipe,
    );
    const result = await runJob(
      `/api/environments/${environment.id}/build`,
      { recipe: environment.recipe, allow_model: true },
      "Creating your expanded database…",
    );
    environment.lastResult = result;
    environment.lastBuildMessRate = environment.recipe.mess_rate;
    persist();
    renderResults(result);
    notice("Your download is ready. The original database was not changed.");
  } catch (error) {
    notice(
      "The build did not complete. Your original database is unchanged. " +
        error.message,
      true,
    );
  }
};
$("#add-rule").onclick = () => {
  change(
    () => environment.recipe.rules.push(emptyRule("range", tableNames()[0])),
    true,
  );
  $("#rules-list").lastElementChild.scrollIntoView({ block: "nearest" });
};
for (const [selector, key, convert] of [
  ["#recipe-name", "name", String],
  ["#seed", "seed", Number],
  ["#batch-size", "batch_size", Number],
  ["#policy", "unresolved_policy", String],
  ["#mess-rate", "mess_rate", (v) => Number(v) / 100],
])
  $(selector).onchange = (event) =>
    change(() => (environment.recipe[key] = convert(event.target.value)));
$("#save-recipe").onclick = () => {
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(environment.recipe, null, 2)], {
      type: "application/json",
    }),
  );
  const a = node("a");
  a.href = url;
  a.download = "recipe.json";
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("#load-recipe").onclick = () => $("#recipe-file").click();
$("#recipe-file").onchange = async (event) => {
  try {
    const file = event.target.files[0];
    if (!file) return;
    environment.recipe = await api(
      `/api/environments/${environment.id}/validate`,
      JSON.parse(await file.text()),
    );
    persist();
    renderRecipe();
    refreshReadiness();
    notice(
      "Saved recipe loaded. Review its size and settings before generating.",
    );
  } catch (error) {
    notice(error.message, true);
  }
  event.target.value = "";
};
(async () => {
  try {
    const info = await api("/api/templates");
    templates = info.templates;
    backends = info.backends;
    defaultBackend = info.backend.name;
    for (const backend of backends) {
      const option = node("option", backend.label);
      option.value = backend.name;
      $("#backend-select").append(option);
    }
    try {
      const saved = JSON.parse(localStorage.getItem("expander-draft-v1"));
      if (saved?.id && saved?.schema && saved?.recipe) {
        await api(`/api/environments/${saved.id}`);
        installEnvironment(saved);
        notice(`Restored your saved expansion for ${environment.sourceName}.`);
        activate(
          saved.step && steps.includes(saved.step) ? saved.step : "scale",
        );
        if (saved.pendingJob) {
          const result = await pollJob(
            saved.pendingJob.id,
            saved.pendingJob.label,
          );
          if (saved.pendingJob.kind === "build") {
            environment.lastResult = result;
            environment.lastBuildMessRate = environment.recipe.mess_rate;
            renderResults(result);
          } else {
            const counts = new Map(
              environment.recipe.entities.map((e) => [e.table, e.target_count]),
            );
            for (const entity of result.entities)
              entity.target_count = counts.get(entity.table);
            environment.recipe = result;
            activate("review");
          }
          delete environment.pendingJob;
          persist();
        }
      }
    } catch (error) {
      if (!environment) {
        localStorage.removeItem("expander-draft-v1");
        notice(
          "Your previous upload is no longer available. Choose a database to start again.",
        );
      } else {
        delete environment.pendingJob;
        persist();
        notice("Could not restore the previous run. " + error.message, true);
      }
    }
    syncBackend();
    refreshReadiness();
  } catch (error) {
    notice(
      "Could not connect to the workbench. Refresh the page to try again. " +
        error.message,
      true,
    );
  }
})();
