const $ = (id) => document.getElementById(id);
let demo, selected, database, lastTrace;
const executions = new Map();
const currency = (value) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(
    value,
  );
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
async function api(path, options) {
  const response = await fetch(`/api/ptc${path}`, options);
  const data = await response.json();
  if (!response.ok)
    throw new Error(data.detail || "The request failed. Please try again.");
  return data;
}
function highlight(code) {
  const target = $("code");
  target.replaceChildren();
  const pattern =
    /("[^"\n]*"|'[^'\n]*'|\b(?:if|else|True|False|None)\b|\b(?:search_vehicles|quote_rental|book_vehicle)\b)/g;
  let end = 0;
  for (const match of code.matchAll(pattern)) {
    target.append(document.createTextNode(code.slice(end, match.index)));
    const token = match[0];
    const type = /^["']/.test(token)
      ? "string"
      : /^(if|else|True|False|None)$/.test(token)
        ? "keyword"
        : "function";
    target.append(element("span", type, token));
    end = match.index + token.length;
  }
  target.append(document.createTextNode(code.slice(end)));
}
function emptyOutput() {
  const empty = element("div", "empty");
  empty.append(
    element("span", "empty-icon", "↳"),
    element("h3", "", "Ready when you are."),
    element(
      "p",
      "",
      "Run this program to see the actual tool calls and database result.",
    ),
  );
  $("execution").replaceChildren(empty);
  $("execution-status").textContent = "READY";
  $("result-bar").hidden = true;
  lastTrace = null;
}
function selectTask(task) {
  selected = task;
  const index = demo.tasks.indexOf(task);
  document
    .querySelectorAll("#tasks button")
    .forEach((button) =>
      button.setAttribute(
        "aria-current",
        String(button.dataset.id === task.id),
      ),
    );
  $("task-label").textContent = `TASK ${String(index + 1).padStart(2, "0")}`;
  $("scenario").textContent =
    index < 4 ? "Booking request" : "No-match request";
  $("task-title").textContent =
    `Find a ${task.category} under ${currency(task.max_daily_rate)} / day`;
  $("request-text").textContent = task.request;
  $("parameters").replaceChildren(
    element("span", "", `${task.start_date} → ${task.end_date}`),
    element("span", "", `Budget ${currency(task.max_daily_rate)} / day`),
  );
  highlight(demo.programs[task.id]);
  $("run").disabled = false;
  if (executions.has(task.id)) renderExecution(executions.get(task.id));
  else emptyOutput();
}
function renderExecution(trace) {
  lastTrace = trace;
  const host = $("execution");
  host.replaceChildren();
  trace.tool_calls.forEach((call, index) => {
    const row = element("div", "call");
    const top = element("div", "call-top");
    top.append(
      element("span", "call-index", String(index + 1).padStart(2, "0")),
      element("span", "call-name", call.tool),
      element("span", "call-done", "✓"),
    );
    let summary;
    if (call.tool === "search_vehicles") {
      summary = call.result.length
        ? `${call.result.length} available. Cheapest: vehicle ${call.result[0].id} at ${currency(call.result[0].daily_rate)} / day.`
        : "No available vehicle meets this budget.";
    } else if (call.tool === "quote_rental") {
      summary = `Vehicle ${call.result.vehicle_id} · ${call.result.days} days · ${currency(call.result.total)} total`;
    } else {
      summary = `Booking ${call.result.id} confirmed for vehicle ${call.result.vehicle_id}.`;
    }
    const details = element("details");
    details.append(
      element("summary", "", "Inspect arguments & output"),
      element(
        "pre",
        "",
        JSON.stringify(
          { arguments: call.arguments, output: call.result },
          null,
          2,
        ),
      ),
    );
    row.append(top, element("p", "", summary), details);
    host.append(row);
  });
  const passed = trace.verification.passed;
  $("execution-status").textContent = passed ? "EXECUTED ✓" : "FAILED";
  $("result-label").textContent = passed
    ? "VERIFIED RESULT"
    : "VERIFICATION FAILED";
  $("result-bar").classList.toggle("failed", !passed);
  if (!passed) {
    $("result-text").textContent = trace.verification.errors.join(" · ");
    $("result-detail").textContent =
      "Inspect the downloaded trace for details.";
  } else if (trace.result.status === "booked") {
    $("result-text").textContent =
      `Booking ${trace.result.booking_id} confirmed. ${currency(trace.result.total)} total.`;
    $("result-detail").textContent =
      `Verified in SQLite · Vehicle ${trace.persisted_booking.vehicle_id} · Correct dates, lowest price, original records preserved`;
  } else {
    $("result-text").textContent = "No matching vehicle within this budget.";
    $("result-detail").textContent =
      "Verified in SQLite · No booking created · Original records preserved";
  }
  $("result-bar").hidden = false;
}
$("run").addEventListener("click", async () => {
  const task = selected;
  $("run").disabled = true;
  $("run").textContent = "Running…";
  document.querySelectorAll("#tasks button").forEach((button) => {
    button.disabled = true;
  });
  $("execution-status").textContent = "RUNNING";
  $("result-bar").hidden = true;
  const busy = element("div", "empty running");
  busy.append(
    element("span", "empty-icon", "↳"),
    element("h3", "", "Executing tools…"),
    element("p", "", "Using a fresh copy of the rental database."),
  );
  $("execution").replaceChildren(busy);
  try {
    const trace = await api(`/tasks/${task.id}/run`, { method: "POST" });
    executions.set(task.id, trace);
    renderExecution(trace);
  } catch (error) {
    $("execution-status").textContent = "ERROR";
    const box = element("div", "empty");
    box.append(
      element("h3", "", "Could not run this task."),
      element("p", "", error.message),
    );
    $("execution").replaceChildren(box);
  } finally {
    $("run").disabled = false;
    $("run").replaceChildren(
      document.createTextNode("Run again "),
      element("span", "", "↗"),
    );
    document.querySelectorAll("#tasks button").forEach((button) => {
      button.disabled = false;
    });
  }
});
$("download-trace").addEventListener("click", () => {
  if (!lastTrace) return;
  const url = URL.createObjectURL(
    new Blob([JSON.stringify(lastTrace, null, 2)], {
      type: "application/json",
    }),
  );
  const link = element("a");
  link.href = url;
  link.download = `${lastTrace.task.id}-trajectory.json`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
function showTable(name) {
  $("show-vehicles").setAttribute("aria-pressed", String(name === "vehicles"));
  $("show-bookings").setAttribute("aria-pressed", String(name === "bookings"));
  const rows = database[name];
  const table = element("table");
  const caption = element(
    "caption",
    "sr-only",
    `${name}: ${rows.length} records`,
  );
  const head = element("thead");
  const heading = element("tr");
  const columns = Object.keys(rows[0] || {});
  columns.forEach((key) => {
    const th = element("th", "", key);
    th.scope = "col";
    heading.append(th);
  });
  head.append(heading);
  const body = element("tbody");
  rows.forEach((row) => {
    const tr = element("tr");
    columns.forEach((key) => tr.append(element("td", "", row[key] ?? "null")));
    body.append(tr);
  });
  table.append(caption, head, body);
  $("data-table").replaceChildren(table);
}
$("explore").addEventListener("click", async () => {
  $("explore").disabled = true;
  try {
    database = database || (await api("/data"));
    showTable("vehicles");
    $("database").showModal();
  } catch (error) {
    $("load-error").textContent = error.message;
    $("load-error").hidden = false;
  } finally {
    $("explore").disabled = false;
  }
});
$("show-vehicles").addEventListener("click", () => showTable("vehicles"));
$("show-bookings").addEventListener("click", () => showTable("bookings"));
$("close-database").addEventListener("click", () => $("database").close());
async function init() {
  try {
    demo = await api("");
    const scripted = demo.report.mode === "scripted";
    $("provenance").textContent = scripted
      ? "Scripted reference programs"
      : `Saved ${{ grok: "Grok", claude: "Claude", gateway: "Gateway" }[demo.report.backend] || demo.report.backend} programs`;
    $("program-label").textContent = scripted
      ? "Scripted reference program"
      : "Model-written program";
    $("vehicle-count").textContent = demo.report.dataset.vehicles;
    $("booking-count").textContent = demo.report.dataset.bookings;
    $("task-count").textContent = String(demo.tasks.length).padStart(2, "0");
    demo.tasks.forEach((task, index) => {
      const button = element("button");
      button.dataset.id = task.id;
      const text = element("span");
      text.append(
        element(
          "span",
          "task-name",
          `${task.category === "suv" ? "SUV" : task.category[0].toUpperCase() + task.category.slice(1)} rental`,
        ),
        element("span", "task-sub", `${currency(task.max_daily_rate)} / day`),
      );
      button.append(
        element("span", "task-number", String(index + 1).padStart(2, "0")),
        text,
        element("span", "task-arrow", "↗"),
      );
      button.addEventListener("click", () => selectTask(task));
      $("tasks").append(button);
    });
    if (!demo.tasks.length) throw new Error("The saved run contains no tasks.");
    selectTask(demo.tasks[0]);
    $("explore").disabled = false;
  } catch (error) {
    $("load-error").textContent = error.message;
    $("load-error").hidden = false;
    $("task-title").textContent = "Demo unavailable";
    $("provenance").textContent = "No saved programs loaded";
  } finally {
    $("workspace").setAttribute("aria-busy", "false");
  }
}
init();
