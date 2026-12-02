const scenarios = document.querySelector("#scenarios");
const status = document.querySelector("#status");
const run = document.querySelector("#run");
const billCard = document.querySelector("#bill");
const result = document.querySelector("#result");
const trace = document.querySelector("#trace");

const providers = { lesco: "LESCO", ke: "K-Electric", sngpl: "SNGPL" };
const toolNames = {
  load_demo_bill: "Read the sample bill",
  verify_bill_sanity: "Check meter readings and charges",
  audit_and_project_slabs: "Apply the published tariff",
  calculate_household_split: "Split the amount due",
  schedule_due_reminder: "Schedule the sample reminder",
  draft_dispute_message: "Draft a billing complaint",
};

const rupees = new Intl.NumberFormat("en-PK", {
  style: "currency", currency: "PKR", currencyDisplay: "code", minimumFractionDigits: 2, maximumFractionDigits: 2,
});
const dates = new Intl.DateTimeFormat("en-PK", { dateStyle: "medium", timeZone: "UTC" });

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function sessionId() {
  const key = "hisaabagent-demo-session";
  let saved;
  try {
    saved = sessionStorage.getItem(key);
  } catch {
    // The demo also works when the browser blocks session storage.
  }
  if (saved) return saved;
  const id = crypto.randomUUID();
  try {
    sessionStorage.setItem(key, id);
  } catch {
    // Retain the ID in memory for calendar downloads during this visit.
  }
  return id;
}

function showStatus(message, error = false) {
  status.textContent = message;
  status.toggleAttribute("data-error", error);
}

function showBill(bill) {
  const usage = bill.provider === "sngpl" ? `${bill.gas_volume_hm3} Hm³` : `${bill.units_consumed} kWh`;
  const due = dates.format(new Date(`${bill.due_date}T00:00:00Z`));
  billCard.replaceChildren(
    element("strong", `${providers[bill.provider]} sample bill`),
    element("p", `${usage} used · ${rupees.format(bill.payable_within_due_date)} due ${due}`),
  );
  billCard.hidden = false;
}

function rows(entries) {
  const list = element("dl", undefined, "rows");
  for (const [label, value] of entries) {
    const row = element("div");
    row.append(element("dt", label), element("dd", value));
    list.append(row);
  }
  return list;
}

function action(label, perform, success) {
  const button = element("button", label, "action");
  button.type = "button";
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      await perform();
      showStatus(success);
    } catch (error) {
      showStatus(error.message, true);
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

function expandable(label, content) {
  const details = element("details");
  details.append(element("summary", label), content);
  return details;
}

async function downloadCalendar(url, session) {
  const response = await fetch(url, { headers: { "X-Session-ID": session } });
  if (!response.ok) throw new Error("The sample calendar could not be downloaded. Try again.");
  const objectUrl = URL.createObjectURL(await response.blob());
  const link = element("a");
  link.href = objectUrl;
  link.download = "hisaab-sample-reminder.ics";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function showResult({ scenario, analysis, result: outcome }, session) {
  const summaryUr = element("p", analysis.summary.ur);
  summaryUr.lang = "ur";
  summaryUr.dir = "rtl";
  result.replaceChildren(element("p", analysis.summary.en));
  if (outcome && scenario.action === "split") {
    result.append(rows(outcome.shares.map(({ name, amount }) => [name, rupees.format(amount)])));
    result.append(expandable("View WhatsApp draft", element("p", outcome.whatsapp_text, "draft")));
    if (navigator.clipboard) {
      result.append(action("Copy split", () => navigator.clipboard.writeText(outcome.whatsapp_text), "Split copied."));
    }
  } else if (outcome && scenario.action === "reminder") {
    const projection = analysis.projection;
    const change = projection.subtotal_delta ?? projection.energy_cost_delta;
    result.prepend(element("p", `+${rupees.format(change)} before taxes and adjustments`, "amount"));
    result.append(rows([
      ["What-if usage", `${projection.baseline.usage} → ${projection.projected.usage} kWh`],
      ["Room under protected limit", `${projection.safe_units} kWh`],
      ["Sample reminder", "3 days and 1 day before the due date"],
    ]));
    result.append(action("Download calendar reminder", () => downloadCalendar(outcome.calendar_url, session), "Calendar downloaded."));
  } else if (outcome && scenario.action === "dispute") {
    result.append(rows([
      ["Billed reading", Number(analysis.bill.meter_reading_curr).toLocaleString("en-PK")],
      ["Reading you provided", Number(analysis.actual_meter_reading).toLocaleString("en-PK")],
    ]));
    result.append(expandable("View complaint draft", element("p", outcome.text_en, "draft")));
    const draftUr = element("p", outcome.text_ur, "draft");
    draftUr.lang = "ur";
    draftUr.dir = "rtl";
    result.append(expandable("View Urdu complaint draft", draftUr));
    if (navigator.clipboard) {
      result.append(action("Copy complaint draft", () => navigator.clipboard.writeText(outcome.text_en), "Complaint draft copied."));
    }
  } else if (analysis.projection_error) {
    result.append(element("p", analysis.projection_error.message));
  }
  result.append(expandable("Read summary in Urdu", summaryUr));
}

async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator;
      while ((separator = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, separator).split("\n");
        buffer = buffer.slice(separator + 2);
        const label = frame.find((line) => line.startsWith("event: "));
        const data = frame.find((line) => line.startsWith("data: "));
        if (label && data) onEvent(label.slice(7), JSON.parse(data.slice(6)));
      }
      if (done) return;
    }
  } finally {
    await reader.cancel();
    reader.releaseLock();
  }
}

async function runScenario(preset, selected, session) {
  const buttons = scenarios.querySelectorAll("button");
  for (const button of buttons) {
    button.disabled = true;
    button.setAttribute("aria-pressed", String(button === selected));
  }
  trace.replaceChildren();
  result.replaceChildren();
  billCard.hidden = true;
  run.hidden = false;
  showStatus("Running the sample…");
  const start = performance.now();
  const steps = new Map();
  let complete = false;

  try {
    const response = await fetch("/api/chat/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Session-ID": session },
      body: JSON.stringify({ action: "demo", request: { demo_id: preset.id } }),
    });
    if (!response.ok) throw new Error("The sample could not start. Choose it again to retry.");
    await readEvents(response, (kind, data) => {
      if (kind === "tool_call") {
        const item = element("li", toolNames[data.tool] ?? data.tool);
        const state = element("span", "Running…");
        item.append(state);
        steps.set(data.tool, { item, state });
        trace.append(item);
      } else if (kind === "tool_result") {
        const step = steps.get(data.tool);
        if (step) {
          step.state.textContent = data.error ? "Needs review" : "Complete";
          step.item.toggleAttribute("data-done", !data.error);
        }
        if (data.tool === "load_demo_bill") showBill(data.result);
      } else if (kind === "final_response") {
        showResult(data, session);
        complete = true;
        const seconds = ((performance.now() - start) / 1000).toFixed(2);
        showStatus(data.result ? `Sample complete in ${seconds} s.` : "The sample needs review.");
      } else if (kind === "error") {
        throw new Error(data.message);
      }
    });
    if (!complete) throw new Error("The sample ended early. Choose it again to retry.");
  } catch (error) {
    for (const { state } of steps.values()) {
      if (state.textContent === "Running…") state.textContent = "Interrupted";
    }
    showStatus(error.message, true);
  } finally {
    for (const button of buttons) button.disabled = false;
  }
}

try {
  const response = await fetch("/api/demos");
  if (!response.ok) throw new Error("The sample bills could not be loaded. Reload this page to try again.");
  const session = sessionId();
  for (const preset of await response.json()) {
    const button = element("button", undefined, "scenario");
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    button.append(
      element("span", providers[preset.provider], "provider"),
      element("strong", preset.label),
      element("span", preset.prompt, "prompt"),
    );
    button.addEventListener("click", () => runScenario(preset, button, session));
    scenarios.append(button);
  }
  showStatus("");
} catch (error) {
  showStatus(error.message, true);
}
