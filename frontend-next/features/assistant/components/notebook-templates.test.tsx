// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { NotebookTemplates } from "@/features/assistant/components/notebook-templates";
import { AssistantWorkflows } from "@/features/assistant/components/workflows";

const { call } = vi.hoisted(() => ({ call: vi.fn() }));
vi.mock("@/features/assistant/lib/api", () => ({
  call,
  post: (body: unknown) => ({ method: "POST", body: JSON.stringify(body) }),
  getWorkflows: () => call("workflows", { body: "{}" }),
}));

type Recipe = { kind: string; title: string; sections: string[]; schedule: string };
type Reply = (body: Record<string, unknown>) => unknown;
const recipe = (over: Partial<Recipe> = {}): Recipe => ({ kind: "notebook", title: "Sample note", sections: ["breadth", "leaders"], schedule: "manual", ...over });
const template = (over: Record<string, unknown> = {}) => ({ id: "t1", version: 1, recipe: recipe(), paused: false, next_run: null, last_run: null, last_status: null, ...over });

let items: unknown[];
let replies: Record<string, Reply>;
const bodies = (path: string) => call.mock.calls.filter(([p]) => p === path).map(([, init]) => JSON.parse(init.body));
const click = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const clickSoon = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));
const disabled = (name: string) => (screen.getByRole("button", { name }) as HTMLButtonElement).disabled;
const listed = () => within(screen.getByRole("list", { name: "Sections" })).getAllByRole("listitem").map((li) => li.querySelector("span")?.textContent);

beforeEach(() => {
  items = [];
  replies = {
    "notebook-templates/preview": (b) => ({ preview_id: "p1", next_run: null, recipe: b.recipe, sample: { summary: "Sample summary", snapshots: [], gaps: ["Events unavailable"] } }),
  };
  call.mockReset();
  call.mockImplementation(async (path: string, init?: { body: string }) =>
    path === "notebook-templates" ? { items } : replies[path](JSON.parse(init!.body)));
});
afterEach(cleanup);

test("loads templates when opened", async () => {
  render(<NotebookTemplates onOpen={vi.fn()} />);
  await screen.findByText("No templates yet.");
});

test("a suggested schedule saves as manual first and needs its own preview and confirm", async () => {
  replies["notebook-templates/suggest"] = () => ({ recipe: recipe({ schedule: "monthly" }), gaps: ["No sector section"] });
  replies["notebook-templates/confirm"] = () => template({ version: 3 });
  render(<NotebookTemplates onOpen={vi.fn()} />);
  click("New template");
  screen.getByText(/sends only the text above to DeepSeek/);
  fireEvent.change(screen.getByLabelText("Describe a template (optional)"), { target: { value: "breadth and leaders monthly" } });
  expect(bodies("notebook-templates/suggest")).toEqual([]);
  click("Suggest format");
  await screen.findByText("No sector section");
  expect(bodies("notebook-templates/suggest")).toEqual([{ instruction: "breadth and leaders monthly" }]);
  click("Preview sample");
  await screen.findByText("Events unavailable");
  expect(bodies("notebook-templates/preview")).toEqual([{ recipe: recipe() }]);
  expect(bodies("notebook-templates/confirm")).toEqual([]);

  click("Save template");
  await clickSoon("Set schedule");
  screen.getByText("Runs after the close on the last trading day of the month.");
  click("Preview sample");
  await screen.findByRole("button", { name: "Confirm schedule" });
  expect(bodies("notebook-templates/preview")[1]).toEqual({ recipe: recipe({ schedule: "monthly" }), workflow_id: "t1", version: 3 });
  expect(bodies("notebook-templates/confirm")).toHaveLength(1);
});

test("an unsupported suggestion changes nothing", async () => {
  replies["notebook-templates/suggest"] = () => ({ recipe: recipe({ sections: ["breadth", "week"] }), gaps: [] });
  render(<NotebookTemplates onOpen={vi.fn()} />);
  click("New template");
  fireEvent.change(screen.getByLabelText("Describe a template (optional)"), { target: { value: "anything" } });
  click("Suggest format");
  expect((await screen.findByRole("alert")).textContent).toContain("not a supported format");
  expect(listed()).toEqual(["Breadth"]);
  expect((screen.getByLabelText("Title") as HTMLInputElement).value).toBe("");
});

test("editing sections drops the preview and a period format limits the schedule", async () => {
  items = [template({ recipe: recipe({ schedule: "morning" }) })];
  render(<NotebookTemplates onOpen={vi.fn()} />);
  await clickSoon("Edit");
  click("Preview sample");
  await screen.findByRole("button", { name: "Confirm schedule" });
  click("Move Leaders up");
  expect(screen.queryByRole("button", { name: "Confirm schedule" })).toBeNull();
  click("Add India events");
  click("Hide Breadth");
  expect(listed()).toEqual(["Leaders", "India events"]);
  click("Hide Leaders");
  expect(disabled("Hide India events")).toBe(true);

  fireEvent.change(screen.getByLabelText("Format"), { target: { value: "week" } });
  const schedule = screen.getByLabelText("Schedule") as HTMLSelectElement;
  expect(schedule.value).toBe("manual");
  expect([...schedule.options].map((o) => o.value)).toEqual(["manual", "weekly"]);
});

test("changes only is sent only when checked and only offered for filterable sections", async () => {
  render(<NotebookTemplates onOpen={vi.fn()} />);
  click("New template");
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Sample note" } });
  const box = () => screen.queryByRole("checkbox", { name: "Changes only" });
  fireEvent.click(box()!);
  screen.getByText(/5 or more, out of the same 50/);
  screen.getByText(/last two verified trading closes, even when scheduled weekly/);
  click("Add India events");
  screen.getByText("India events are always included, unfiltered.");
  click("Preview sample");
  await screen.findByText("Changes only · India events unfiltered");
  fireEvent.click(box()!);
  click("Preview sample");
  await screen.findByRole("button", { name: "Save template" });
  const [on, off] = bodies("notebook-templates/preview");
  expect(on.recipe.changes_only).toBe(true);
  expect(off.recipe).not.toHaveProperty("changes_only");

  fireEvent.click(box()!);
  click("Hide Breadth"); // only events remain
  expect(box()).toBeNull();
  click("Add Leaders");
  expect((box() as HTMLInputElement).checked).toBe(false);
  fireEvent.change(screen.getByLabelText("Format"), { target: { value: "day" } });
  expect(box()).toBeNull();
});

test.each([
  [true, false, true],
  [undefined, false, false],
  [undefined, true, true],
])("a suggestion with changes_only %s and a box ticked %s leaves it %s", async (fromServer, ticked, checked) => {
  replies["notebook-templates/suggest"] = () => ({ recipe: { ...recipe(), changes_only: fromServer }, gaps: ["Suggestion done"] });
  render(<NotebookTemplates onOpen={vi.fn()} />);
  click("New template");
  const box = () => screen.getByRole("checkbox", { name: "Changes only" }) as HTMLInputElement;
  if (ticked) fireEvent.click(box());
  // The words alone decide nothing here. The server reads them.
  fireEvent.change(screen.getByLabelText("Describe a template (optional)"), { target: { value: "changes only" } });
  click("Suggest format");
  await screen.findByText("Suggestion done");
  expect(box().checked).toBe(checked);
});

test("changes only can still be ticked and previewed after a suggestion fails", async () => {
  replies["notebook-templates/suggest"] = () => { throw new Error("Suggestions unavailable"); };
  render(<NotebookTemplates onOpen={vi.fn()} />);
  click("New template");
  fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Sample note" } });
  fireEvent.change(screen.getByLabelText("Describe a template (optional)"), { target: { value: "changes only" } });
  click("Suggest format");
  await screen.findByText("Suggestions unavailable");
  fireEvent.click(screen.getByRole("checkbox", { name: "Changes only" }));
  click("Preview sample");
  await screen.findByRole("button", { name: "Save template" });
  expect(bodies("notebook-templates/preview")[0].recipe.changes_only).toBe(true);
});

test("a saved changes only template shows it, keeps it on edit and rejects a preview that drops it", async () => {
  items = [template({ recipe: { ...recipe(), changes_only: true } })];
  replies["notebook-templates/preview"] = () => ({ preview_id: "p1", next_run: null, recipe: recipe(), sample: { summary: "", snapshots: [], gaps: [] } });
  render(<NotebookTemplates onOpen={vi.fn()} />);
  await screen.findByText("Changes only");
  click("Edit");
  expect((screen.getByRole("checkbox", { name: "Changes only" }) as HTMLInputElement).checked).toBe(true);
  click("Preview sample");
  expect((await screen.findByRole("alert")).textContent).toContain("did not match");
  expect(bodies("notebook-templates/preview")[0].recipe.changes_only).toBe(true);
  expect(screen.queryByRole("button", { name: "Save template" })).toBeNull();
});

test("a retried run keeps its request id, opens the note and the next run gets a new id", async () => {
  items = [template()];
  const path = "notebook-templates/t1/run";
  const onOpen = vi.fn();
  replies[path] = () => { throw new TypeError("Failed to fetch"); };
  render(<NotebookTemplates onOpen={onOpen} />);
  await clickSoon("Run now");
  await screen.findByRole("button", { name: "Retry run" });
  replies[path] = () => ({ id: "n1" });
  click("Retry run");
  await clickSoon("Open note");
  expect(onOpen).toHaveBeenCalledWith("n1");
  await clickSoon("Run now");
  await waitFor(() => expect(bodies(path)).toHaveLength(3));
  const [first, retry, next] = bodies(path);
  expect(retry).toEqual(first);
  expect(first.version).toBe(1);
  expect(next.request_id).not.toBe(first.request_id);
});

test("archive needs an explicit confirmation", async () => {
  items = [template()];
  replies["workflows/t1/archive"] = () => { items = []; };
  render(<NotebookTemplates onOpen={vi.fn()} />);
  await clickSoon("Archive");
  click("Keep");
  click("Archive");
  expect(bodies("workflows/t1/archive")).toEqual([]);
  click("Confirm archive");
  await screen.findByText("No templates yet.");
  expect(bodies("workflows/t1/archive")).toEqual([{ version: 1 }]);
});

test.each([undefined, "updates", "rankings"] as const)("regular workflows leave out notebook templates in section %s", async (section) => {
  const kind = section === "rankings" ? "screen" : "nifty";
  const at = "2025-01-03T10:30:00Z";
  replies.workflows = () => ({
    workflows: [template(), template({ id: "t2", recipe: { kind, title: "Regular item", schedule: "morning" } })],
    notices: [{ id: "r1", workflow_id: "t1", version: 1, logical_at: at, summary: "Notebook result" }, { id: "r2", workflow_id: "t2", version: 1, logical_at: at, summary: "Regular result" }],
  });
  render(<AssistantWorkflows section={section} />);
  await screen.findByText("Regular item");
  screen.getByText(/Regular result/);
  expect(screen.queryByText("Sample note")).toBeNull();
  expect(screen.queryByText(/Notebook result/)).toBeNull();
});

test("pause and resume use the workflow endpoints with the listed version", async () => {
  const scheduled = { recipe: recipe({ schedule: "close" }) };
  items = [template(scheduled)];
  replies["workflows/t1/pause"] = () => { items = [template({ ...scheduled, version: 2, paused: true })]; };
  replies["workflows/t1/resume"] = () => { items = [template({ ...scheduled, version: 3 })]; };
  render(<NotebookTemplates onOpen={vi.fn()} />);
  await clickSoon("Pause");
  await clickSoon("Resume");
  await screen.findByRole("button", { name: "Pause" });
  expect(bodies("workflows/t1/pause")).toEqual([{ version: 1 }]);
  expect(bodies("workflows/t1/resume")).toEqual([{ version: 2 }]);
});
