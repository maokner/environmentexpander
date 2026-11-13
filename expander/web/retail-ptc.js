(() => {
  let data,
    mode = "ptc",
    timer;
  function render() {
    const report = data.conditions[mode],
      complete = report.status === "complete";
    $("retail-direct").setAttribute("aria-pressed", String(mode === "direct"));
    $("retail-program").setAttribute("aria-pressed", String(mode === "ptc"));
    $("retail-replay").disabled = !complete;
    $("retail-replay-result").hidden = true;
    $("retail-ptc-status").textContent = complete
      ? report.outcome.passed
        ? "COMPLETED"
        : "CHECK FAILED"
      : report.status.toUpperCase();
    $("retail-ptc-metrics").replaceChildren();
    $("retail-ptc-changes").replaceChildren();
    $("retail-ptc-trace").replaceChildren();
    if (complete) {
      $("retail-ptc-metrics").append(
        metric(
          "Outcome",
          report.outcome.passed ? "Passed" : "Failed",
          "Derived scenario checks",
        ),
        metric(
          "Policy turns",
          report.model_calls,
          `${report.provider_model_calls} provider calls · ${report.programs} programs`,
        ),
        metric(
          "Underlying tools",
          report.tool_calls,
          `${report.tool_errors} tool errors · ${report.execution_errors} program errors`,
        ),
        metric(
          "Reported tokens",
          report.reported_tokens.toLocaleString(),
          "Includes cached input",
        ),
        metric(
          "Wall time",
          `${report.wall_seconds.toFixed(1)} s`,
          "One fresh attempt",
        ),
        metric(
          "Refund total",
          money(report.outcome.expected_refund),
          `${report.changes.length} changed records`,
        ),
      );
      for (const change of report.changes) {
        const article = node("article", "change");
        article.append(node("h3", "", change.id));
        article.append(
          node(
            "p",
            "transition",
            `${change.before.status || "profile"} → ${change.after.status || "profile"}`,
          ),
        );
        const details = node("details");
        details.append(
          node("summary", "", "Inspect before / after"),
          node("pre", "", JSON.stringify(change, null, 2)),
        );
        article.append(details);
        $("retail-ptc-changes").append(article);
      }
      $("retail-ptc-changes").append(
        node(
          "p",
          "note",
          `Database matches expected outcome: ${report.outcome.database_matches_expected ? "yes" : "no"}. Reported order IDs and refund total match: ${report.outcome.answer_matches ? "yes" : "no"}.`,
        ),
      );
    }
    for (const [index, entry] of (report.transcript || []).entries()) {
      const article = node("article", "transcript-entry"),
        decision = entry.decision;
      const heading = node("div", "entry-heading");
      heading.append(
        node("span", "", String(index + 1).padStart(2, "0")),
        node(
          "strong",
          "",
          decision.kind === "program"
            ? "MODEL-WRITTEN PROGRAM"
            : decision.kind === "tool"
              ? "DIRECT TOOL CALL"
              : decision.kind === "message"
                ? "CONFIRMATION REQUEST"
                : "FINAL ANSWER",
        ),
      );
      article.append(heading);
      if (decision.kind === "program") {
        const code = node("pre", "", decision.code);
        const expand = node(
          "button",
          "record-link program-expand",
          "Expand full program",
        );
        expand.setAttribute("aria-expanded", "false");
        expand.addEventListener("click", () => {
          const expanded = code.classList.toggle("expanded-program");
          expand.textContent = expanded
            ? "Collapse program"
            : "Expand full program";
          expand.setAttribute("aria-expanded", String(expanded));
        });
        article.append(code, expand);
      } else if (decision.kind === "tool")
        article.append(
          node(
            "pre",
            "",
            JSON.stringify(
              { tool: decision.tool, arguments: decision.arguments },
              null,
              2,
            ),
          ),
        );
      else article.append(node("p", "", decision.message));
      if (decision.kind === "message")
        article.append(
          node("p", "customer-reply", `Customer: ${entry.output}`),
        );
      else if (decision.kind !== "finish") {
        const output = node("details");
        output.append(
          node("summary", "", "Result returned to the model"),
          node("pre", "", JSON.stringify(entry.output, null, 2)),
        );
        article.append(output);
      }
      if (entry.calls.length) {
        const calls = node("details");
        calls.append(
          node(
            "summary",
            "",
            `${entry.calls.length} actual tool calls · inspect arguments and results`,
          ),
          node("pre", "", JSON.stringify(entry.calls, null, 2)),
        );
        article.append(calls);
      }
      if (entry.execution_error)
        article.append(node("p", "program-failure", entry.execution_error));
      $("retail-ptc-trace").append(article);
    }
    if (!complete)
      $("retail-ptc-trace").append(
        node(
          "p",
          "pending",
          "The fresh model run is in progress. Recorded decisions appear here automatically.",
        ),
      );
  }
  function chart() {
    const host = $("ptc-comparison-chart"),
      reports = data.conditions;
    host.replaceChildren();
    if (!Object.values(reports).every((r) => r.status === "complete")) return;
    const legend = node("div", "legend");
    for (const [index, label] of [
      "Direct tools",
      "Programmatic tools",
    ].entries()) {
      const item = node("span");
      item.append(
        node("i", index ? "green" : ""),
        document.createTextNode(label),
      );
      legend.append(item);
    }
    host.append(legend);
    for (const [label, field, suffix] of [
      ["Policy turns", "model_calls", ""],
      ["Tool calls", "tool_calls", ""],
      ["Reported tokens", "reported_tokens", ""],
      ["Wall time", "wall_seconds", " s"],
    ]) {
      const row = node("div", "chart-row"),
        bars = node("div", "bars");
      row.append(node("span", "", label));
      const maximum = Math.max(reports.direct[field], reports.ptc[field], 1);
      for (const [index, report] of [reports.direct, reports.ptc].entries()) {
        const r = node("div", "bar-row"),
          bar = node("div", `bar ${index ? "expanded" : ""}`);
        bar.style.width = `${(report[field] / maximum) * 75}%`;
        r.append(
          bar,
          node("span", "", `${report[field].toLocaleString()}${suffix}`),
        );
        bars.append(r);
      }
      row.append(bars);
      host.append(row);
    }
    const matching = reports.direct.initial_hash === reports.ptc.initial_hash;
    const sameModel =
      JSON.stringify(reports.direct.reported_models) ===
      JSON.stringify(reports.ptc.reported_models);
    $("ptc-comparison-note").textContent =
      `One fresh attempt per interface. ${matching ? "Identical starting database." : "Starting databases differ."} Provider-reported model identities ${sameModel ? "match" : "differ"}. Both use the same policy and execution limits. Runs may overlap, so latency is descriptive and can include provider contention. Token totals include cached input. This is an execution example, not a benchmark-wide speedup or learning result.`;
  }
  async function load() {
    try {
      data = await api("/ptc-comparison");
      if (!data.available) return;
      $("retail-ptc").hidden = false;
      $("ptc-request").textContent = data.scenario.request;
      const count = Object.values(data.scenario.order_statuses).reduce(
        (a, b) => a + b,
        0,
      );
      $("ptc-scenario").textContent =
        `${data.scenario.customer_name} · ${count} orders: ${Object.entries(
          data.scenario.order_statuses,
        )
          .map(([status, n]) => `${n} ${status}`)
          .join(
            ", ",
          )}. Twelve additional orders make the expansion relevant to this customer's workload. Original benchmark records and the source snapshot remain intact.`;
      $("retail-policy-change").textContent =
        data.scenario.scope +
        " Original rule: " +
        data.scenario.policy_change.original +
        " Adapted rule: " +
        data.scenario.policy_change.adapted;
      chart();
      render();
      clearTimeout(timer);
      if (Object.values(data.conditions).some((r) => r.status !== "complete"))
        timer = setTimeout(load, 5000);
    } catch (error) {
      $("retail-ptc").hidden = false;
      $("retail-ptc-status").textContent = error.message;
    }
  }
  $("retail-direct").addEventListener("click", () => {
    mode = "direct";
    render();
  });
  $("retail-program").addEventListener("click", () => {
    mode = "ptc";
    render();
  });
  $("retail-replay").addEventListener("click", async () => {
    $("retail-replay").disabled = true;
    $("retail-replay-result").hidden = false;
    $("retail-replay-result").textContent =
      "Executing saved decisions on a fresh database copy…";
    try {
      const result = await api(`/ptc-comparison/${mode}/replay`, {
        method: "POST",
      });
      $("retail-replay-result").textContent =
        `${result.outcome.passed && result.matches_recorded_state ? "Passed" : "Failed"}: ${result.tool_calls} tool calls executed. ${result.mode}.`;
    } catch (error) {
      $("retail-replay-result").textContent = error.message;
    } finally {
      $("retail-replay").disabled = false;
    }
  });
  load();
})();
