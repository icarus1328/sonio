import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test, vi } from "vitest";
import RequirementGenerator from "@/app/requirements/page";
import { CloudModels } from "@/components/CloudModels";
import { ModelLibrary } from "@/components/ModelLibrary";
import { DeleteProject } from "@/components/DeleteProject";
import { GitHub } from "@/components/GitHub";
import { RunProgram } from "@/components/RunProgram";
import { NewWork } from "@/components/NewWork";
import { TeamChoice } from "@/components/TeamChoice";
import { OwnAgent } from "@/components/OwnAgent";
import { PullRequest } from "@/components/PullRequest";
import { Stages } from "@/components/Stages";
import { Dialogue } from "@/components/workspace/Dialogue";
import { splitDiff } from "@/components/workspace/Code";
import { Timeline } from "@/components/workspace/Timeline";
import { Agents } from "@/components/workspace/Execution";
import { ApprovalCard, Criteria, Phases } from "@/components/workspace/Overview";
import { criticalPath, duration, phaseIndex, tone, unwrap, words } from "@/lib/format";
import type { AgentDefinition, RequirementMessage, Task, WorkflowDetail } from "@/lib/types";

const push = vi.fn();
let query = "";
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }), useSearchParams: () => new URLSearchParams(query) }));

const reply = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });
const fetchMock = vi.fn();
beforeEach(() => {
  fetchMock.mockReset();
  push.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

const workflow = (over: Partial<WorkflowDetail>) =>
  ({ status: "RUNNING", stage: "lead", criteria: [], ...over }) as WorkflowDetail;

test("a cloud provider is connected in a pop-up and its models are chosen there", async () => {
  let connected = false;
  const provider = () => ({
    id: "openai", name: "OpenAI", models: "GPT", key_page: "https://platform.openai.com/api-keys", needs_url: false, url: "",
    connected, key_hint: connected ? "…WXYZ" : "", chosen: 0, problem: null,
  });
  const offered = [
    { ref: "big", chosen: false, tools: true, max_context: 400000 },
    { ref: "plain", chosen: false, tools: false, max_context: null },
  ];
  fetchMock.mockImplementation(async (url: string, request: RequestInit) => {
    if (url.endsWith("/cloud")) return reply([provider()]);
    if (url.endsWith("/models")) return reply({ ok: true });
    if (String(request.body).includes("wrong")) return reply({ error: { message: "OpenAI rejected the API key." } }, 502);
    connected = true;
    return reply(offered);
  });
  const changed = vi.fn();
  render(<CloudModels onChanged={changed} />);
  await userEvent.click(await screen.findByRole("button", { name: /OpenAI/ }));
  expect(screen.getByRole("dialog", { name: "Connect OpenAI" })).toBeVisible();
  expect(screen.getByText(/send your requests, project code/)).toBeVisible();
  const field = screen.getByLabelText("API key");
  expect(field).toHaveAttribute("type", "password");
  expect(field).toHaveFocus();
  await userEvent.type(field, "wrong");
  await userEvent.click(screen.getByRole("button", { name: "Check and save" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("rejected the API key");
  await userEvent.clear(field);
  await userEvent.type(field, "good");
  await userEvent.click(screen.getByRole("button", { name: "Check and save" }));
  expect(await screen.findByRole("checkbox", { name: /plain/ })).toBeDisabled(); // agents need tools
  await userEvent.click(screen.getByRole("checkbox", { name: /big/ }));
  await userEvent.click(screen.getByRole("button", { name: "Use 1 model" }));
  await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  const last = fetchMock.mock.calls.find(([url]) => url.endsWith("/cloud/openai/models"))!;
  expect(JSON.parse(last[1].body)).toEqual({ models: ["big"] });
  expect(changed).toHaveBeenCalled();
});

test("the library shows what runs here, downloads a model and reports progress", async () => {
  const model = (name: string, placement: string, abilities = ["tools"]) => ({
    name, description: `About ${name}`, abilities, sizes: [{ label: "8b", placement }], pulls: "1M", updated: null, installed: false,
  });
  const library = {
    models: [model("fits", "gpu"), model("huge", "too_large"), model("chatty", "gpu", [])],
    machine: { gpu: "GPU", gpu_mb: 16384, ram_mb: 65536, ram_free_mb: 30000, disk_free: 5e10 },
    runtime: { ok: true, detail: "" },
  };
  const variant = {
    ref: "fits:8b", bytes: 5.2e9, context: "40K", inputs: "Text", main: true, installed: false, outdated: false,
    fit: { placement: "gpu", message: "Fits." },
  };
  let downloads: unknown[] = [];
  fetchMock.mockImplementation(async (url: string, request: RequestInit) => {
    if (url.endsWith("/library")) return reply(library);
    if (url.endsWith("/library/fits")) return reply([variant]);
    if (request.method === "POST") downloads = [{ ref: "fits:8b", total: 5.2e9, done: 1.3e9, status: "downloading", detail: "" }];
    return reply(downloads);
  });
  render(<ModelLibrary installed={1} onChanged={vi.fn()} />);
  await userEvent.click(await screen.findByRole("button", { name: /fits.*Runs well/ }));
  expect(screen.queryByRole("button", { name: /huge/ })).toBeNull(); // hidden until asked for
  expect(screen.queryByRole("button", { name: /chatty/ })).toBeNull();
  await userEvent.click(await screen.findByRole("button", { name: "Download" }));
  expect(JSON.parse(fetchMock.mock.calls.find(([, r]) => r.method === "POST")![1].body)).toEqual({ model: "fits:8b" });
  expect(await screen.findByText("1.3 GB of 5.2 GB")).toBeVisible();
  expect(screen.queryByRole("dialog")).toBeNull();
  await userEvent.click(screen.getByLabelText("Runs on this computer"));
  expect(screen.getByRole("button", { name: /huge.*Too large/ })).toBeVisible();
});

test("formatting", () => {
  expect(words("AWAITING_APPROVAL")).toBe("Awaiting approval");
  expect([duration(900), duration(1500), duration(125_000), duration(3_900_000)]).toEqual(["900 ms", "1.5 s", "2 min 5 s", "1 h 5 min"]);
});

test("wrapped instructions are joined, lists and paragraphs stay", () => {
  expect(unwrap("Do this\nnow.\n- one\n  more\n- two\n\nNext\npart\n")).toBe("Do this now.\n- one more\n- two\n\nNext part");
});

test("an unverified result never looks good", () => {
  for (const status of ["NOT_VERIFIED", "PARTIALLY_VERIFIED", "FAILED", "BLOCKED", "SOMETHING_NEW"]) {
    expect(tone(status)).not.toBe("good");
  }
});

test("phases follow the recorded stage", () => {
  expect(phaseIndex({ stage: "verify", status: "RUNNING" })).toBe(2);
  render(<Phases workflow={workflow({})} />);
  expect(screen.getByText("Build")).toHaveAttribute("aria-current", "step");
  expect(screen.getByText("The lead and its agents are at work")).toBeInTheDocument();
});

test("critical path is the longest dependency chain", () => {
  const task = (id: string, number: number, depends_on: string[]) => ({ id, number, depends_on }) as Task;
  const path = criticalPath([task("a", 1, []), task("b", 2, ["a"]), task("c", 3, []), task("d", 4, ["b", "c"])]);
  expect([...path]).toEqual(["a", "b", "d"]);
});

test("criteria show their evidence", () => {
  const criteria = [{ id: "1", requirement_id: "r", number: 1, statement: "Adds", status: "FAILED" as const, evidence: "Failed: test_ac_1" }];
  render(<Criteria workflow={workflow({ criteria })} />);
  expect(screen.getByText("Failed: test_ac_1")).toBeInTheDocument();
  expect(screen.getByText("Failed")).toHaveAttribute("data-tone", "bad");
});

test("diffs are split by file", () => {
  const diff = "diff --git a/x.py b/x.py\nnew file\n--- /dev/null\n+++ b/x.py\n@@ -0,0 +1 @@\n+a\ndiff --git a/y b/y\nBinary files differ\n";
  expect([...splitDiff(diff)]).toEqual([["x.py", ["@@ -0,0 +1 @@", "+a"]], ["y", []]]);
});

test("starting work creates the project, then the workflow", async () => {
  fetchMock.mockImplementation(async () => reply({ id: "p1" }));
  render(<NewWork />);
  await userEvent.type(screen.getByLabelText("Project name"), "Demo");
  await userEvent.type(screen.getByLabelText("What should be built?"), "Build a small calculator");
  expect(screen.getByLabelText("Agents at the same time")).toHaveValue("4"); // in parallel, unless the developer wants something else
  await userEvent.selectOptions(screen.getByLabelText("Agents at the same time"), "2");
  await userEvent.click(screen.getByRole("button", { name: "Start work" }));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p1"));
  expect(fetchMock.mock.calls.map((c) => `${c[1].method} ${new URL(c[0]).pathname}`)).toEqual([
    "POST /api/projects", "PATCH /api/projects/p1/settings", "POST /api/projects/p1/workflows",
  ]);
  expect(JSON.parse(fetchMock.mock.calls[1]![1].body)).toEqual({ parallel: 2 });
});

test("the developer chooses how many agents work at the same time", async () => {
  const onChange = vi.fn();
  render(<TeamChoice value={{ parallel: 3 }} onChange={onChange} />);
  await userEvent.selectOptions(screen.getByLabelText("Agents at the same time"), "One at a time");
  expect(onChange).toHaveBeenLastCalledWith({ parallel: 1 });
});

test("agents of one role that work at the same time get a lane each", () => {
  const run = (id: string, from: string, to: string) => ({
    id, role: "backend_engineer", status: "FINISHED", purpose: `Part ${id}`, model_ref: "m", skills: [], summary: null, error: null,
    inference_calls: 1, prompt_tokens: 1, completion_tokens: 1, inference_ms: 1, created_at: `2026-01-01T10:${from}:00Z`, finished_at: `2026-01-01T10:${to}:00Z`,
  });
  render(<Timeline workflow={workflow({ agent_runs: [run("1", "00", "04"), run("2", "01", "05"), run("3", "04", "08")] })} />);
  expect(screen.getByText("Leibniz (Backend Engineer) 2")).toBeInTheDocument();
  expect(screen.queryByText("Leibniz (Backend Engineer) 3")).toBeNull(); // the third one starts when the first has finished
  expect(screen.getByText(/3 runs, up to 2 at the same time/)).toBeInTheDocument();
});

test("a project can consist of several repositories", async () => {
  const user = userEvent.setup();
  let body: { sources: unknown } | null = null;
  fetchMock.mockImplementation(async (_: string, init?: RequestInit) => {
    if (init?.body) body ??= JSON.parse(String(init.body));
    return reply({ id: "p1" }, 201);
  });
  render(<NewWork />);
  await user.click(screen.getByLabelText("Existing repositories"));
  expect(screen.queryByLabelText("Folder in the project")).toBeNull(); // pointless for a single one
  await user.click(screen.getByRole("button", { name: "Add another repository" }));
  await user.click(screen.getByRole("button", { name: "Add another repository" }));
  await user.click(screen.getByRole("button", { name: "Remove repository 2" }));
  const [first, second] = screen.getAllByLabelText("GitHub link or folder");
  await user.type(first!, "https://github.com/o/shop-api");
  await user.type(second!, "https://github.com/o/shop-site");
  await user.type(screen.getAllByLabelText("Folder in the project")[0]!, "backend");
  await user.type(screen.getByLabelText("Project name"), "Shop");
  await user.type(screen.getByLabelText("What should change?"), "Add a discount code");
  await user.click(screen.getByRole("button", { name: "Start work" }));
  await waitFor(() => expect(push).toHaveBeenCalledWith("/projects/p1"));
  expect(body!.sources).toEqual([
    { location: "https://github.com/o/shop-api", folder: "backend" },
    { location: "https://github.com/o/shop-site", folder: "" },
  ]);
});

test("a rejected repository shows the reason and stays on the page", async () => {
  fetchMock.mockImplementation(async () => reply({ error: { message: "That folder is not the root of a Git repository." } }, 422));
  render(<NewWork />);
  await userEvent.click(screen.getByLabelText("Existing repositories"));
  await userEvent.type(screen.getByLabelText("Project name"), "Demo");
  await userEvent.type(screen.getByLabelText("GitHub link or folder"), "D:\\x");
  await userEvent.type(screen.getByLabelText("What should change?"), "Fix the broken parser");
  await userEvent.click(screen.getByRole("button", { name: "Start work" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("not the root of a Git repository");
  expect(push).not.toHaveBeenCalled();
});

const project = {
  id: "p1", name: "Shop", objective: "Sell", origin: "imported" as const, base_branch: "main", toolchain: "python", sources: [], settings: {},
  created_at: "2026-01-01T00:00:00Z", latest_workflow: null,
};

test("deleting a project takes a second step that says what is lost", async () => {
  const done = vi.fn();
  fetchMock.mockImplementation(async () => new Response(null, { status: 204 }));
  render(<DeleteProject project={project} onDone={done} />);
  await userEvent.click(screen.getByRole("button", { name: "Delete Shop" }));
  expect(screen.getByText(/cannot be undone/)).toHaveTextContent("copied from are not touched");
  expect(fetchMock).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Delete for good" }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  expect(fetchMock.mock.calls.map((c) => `${c[1].method} ${new URL(c[0]).pathname}`)).toEqual(["DELETE /api/projects/p1"]);
});

test("a project with active work cannot be deleted", async () => {
  render(<DeleteProject project={{ ...project, latest_workflow: workflow({ status: "RUNNING" }) }} onDone={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: "Delete Shop" }));
  expect(screen.getByText(/still being built/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Delete for good" })).toBeNull();
});

test("a GitHub account is chosen in Protocols and its repositories are offered", async () => {
  let account: string | null = null;
  fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
    if (url.endsWith("/github/repositories")) return reply([{ name: "alice/shop", url: "https://github.com/alice/shop", private: true }]);
    if (init?.method === "PUT") account = (JSON.parse(String(init.body)) as { account: string }).account;
    return reply({ available: true, accounts: ["alice"], account, signing_in: false, error: null });
  });
  const { unmount } = render(<GitHub />);
  await userEvent.click(await screen.findByRole("button", { name: "Use alice" }));
  expect(await screen.findByRole("button", { name: "Disconnect" })).toBeInTheDocument();
  unmount();
  const { container } = render(<NewWork />);
  await userEvent.click(screen.getByLabelText("Existing repositories"));
  expect(await screen.findByText("Type to search the repositories of alice.")).toBeInTheDocument();
  await waitFor(() => expect(container.querySelector("datalist option")).toHaveTextContent("alice/shop (private)"));
});

test("a run shows the skill that it used", () => {
  const run = {
    id: "r1", role: "qa_engineer", purpose: "Test it", status: "FINISHED", model_ref: "m", summary: null, error: null, inference_calls: 1,
    prompt_tokens: 1, completion_tokens: 2, inference_ms: 3, created_at: "2026-01-01T00:00:00Z", finished_at: null,
  };
  render(<Agents workflow={workflow({ agent_runs: [{ ...run, skills: ["systematic-debugging"] }, { ...run, id: "r2", skills: [] }] })} />);
  expect(screen.getAllByText(/model calls/).map((e) => e.textContent?.includes("skill systematic-debugging"))).toEqual([false, true]);
});

const requirement: RequirementMessage = {
  id: "m2", chat_id: "c1", role: "assistant", status: "DONE", stage: null, text: "# Badge log\n", error: null, attachments: [],
  document: {
    reply: "Here it is.", title: "Badge log", overview: "Records visitors.", edge_cases: [], requirements: ["System MUST log"], entities: [],
    stories: [{ title: "Sign in", priority: "P1", journey: "The desk signs somebody in.", scenarios: [{ given: "a", when: "b", then: "c" }] }],
    success: ["Fast"], assumptions: [], questions: [{ question: "Who may see it?", options: ["Desk", "All"], assumed: "Only the desk" }],
  },
};

describe("requirement generator", () => {
  let sent: FormData | null;
  let messages: RequirementMessage[];
  beforeEach(() => {
    sent = null;
    messages = [];
    vi.stubGlobal("EventSource", class { close() {} });
    Element.prototype.scrollIntoView = vi.fn();
    URL.createObjectURL = () => "blob:x";
    URL.revokeObjectURL = () => undefined;
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      if (init?.body instanceof FormData) {
        sent = init.body;
        messages = [{ ...requirement, id: "m1", role: "user", text: "A badge log", document: null }, requirement];
        return reply(requirement, 202);
      }
      if (url.endsWith("/chats") && init?.method === "POST") return reply({ id: "c1" }, 201);
      if (url.endsWith("/messages")) return reply(messages);
      return reply(messages.length ? [{ id: "c1", title: "Badge log", created_at: "2026-01-01T00:00:00Z" }] : []);
    });
  });

  test("a wish with a file becomes a requirement that can be copied and sent on", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText");
    const { container } = render(<RequirementGenerator />);
    const generate = screen.getByRole("button", { name: "Forge blueprint" });
    expect(generate).toBeDisabled();
    await user.upload(container.querySelector<HTMLInputElement>("input[type=file]")!, [
      new File(["x"], "sketch.png", { type: "image/png" }),
      new File(["y"], "wrong.pdf", { type: "application/pdf" }),
    ]);
    await user.click(screen.getByRole("button", { name: "Remove wrong.pdf" }));
    await user.type(screen.getByLabelText("What do you want to develop?"), "A badge log");
    await user.click(generate);
    expect(await screen.findByText("System MUST log")).toBeInTheDocument();
    expect(sent!.get("text")).toBe("A badge log");
    expect((sent!.getAll("files") as File[]).map((f) => f.name)).toEqual(["sketch.png"]);
    await user.click(screen.getByRole("button", { name: "Copy" }));
    expect(writeText).toHaveBeenCalledWith("# Badge log\n");
    await user.click(screen.getByRole("button", { name: "Desk" }));
    expect(screen.getByLabelText("What do you want to develop?")).toHaveValue("Who may see it? Desk");
    await user.click(screen.getByRole("button", { name: "Hand to Taskforce" }));
    expect(push).toHaveBeenCalledWith("/?requirement=m2");
  });

  test("a refused message goes back into the box and leaves no empty conversation", async () => {
    const user = userEvent.setup();
    const calls: string[] = [];
    fetchMock.mockImplementation(async (url: string, init?: RequestInit) => {
      calls.push(`${init?.method ?? "GET"} ${new URL(url).pathname}`);
      if (init?.body instanceof FormData) return reply({ error: { message: "Only PDF files can be attached." } }, 422);
      if (init?.method === "POST") return reply({ id: "c1" }, 201);
      if (init?.method === "DELETE") return new Response(null, { status: 204 });
      return reply([]);
    });
    const { container } = render(<RequirementGenerator />);
    const many = Array.from({ length: 6 }, (_, i) => new File(["x"], `${i}.png`, { type: "image/png" }));
    await user.upload(container.querySelector<HTMLInputElement>("input[type=file]")!, many);
    expect(screen.getByRole("alert")).toHaveTextContent("Not added: 5.png");
    await user.type(screen.getByLabelText("What do you want to develop?"), "A badge log");
    await user.click(screen.getByRole("button", { name: "Forge blueprint" }));
    expect(await screen.findByText("Only PDF files can be attached.")).toBeInTheDocument();
    expect(screen.getByLabelText("What do you want to develop?")).toHaveValue("A badge log");
    expect(screen.getByText("0.png")).toBeInTheDocument();
    expect(calls).toContain("DELETE /api/requirements/chats/c1");
  });

  test("a failed answer can be written again", async () => {
    messages = [{ ...requirement, status: "FAILED", document: null, error: "The model is not reachable." }];
    render(<RequirementGenerator />);
    await userEvent.click(await screen.findByRole("button", { name: "Try again" }));
    expect(fetchMock.mock.calls.some((c) => c[0].endsWith("/messages/m2/retry") && c[1].method === "POST")).toBe(true);
  });

  test("a requirement fills the Command Centre but starts nothing", async () => {
    query = "requirement=m2";
    fetchMock.mockImplementation(async () => reply(requirement));
    render(<NewWork />);
    await waitFor(() => expect(screen.getByLabelText("What should be built?")).toHaveValue("# Badge log\n"));
    expect(screen.getByLabelText("Project name")).toHaveValue("Badge log");
    expect(fetchMock.mock.calls.every((c) => c[1].method === "GET")).toBe(true);
    expect(push).not.toHaveBeenCalled();
    query = "";
  });
});

test("the timeline shows when every agent worked", async () => {
  const run = (id: string, role: string, status: string, from: string, to: string | null, purpose = "Work") => ({
    id, role, status, purpose, model_ref: "m", skills: [], summary: null, error: null, inference_calls: 1, prompt_tokens: 1,
    completion_tokens: 1, inference_ms: 1, created_at: `2026-01-01T00:${from}Z`, finished_at: to && `2026-01-01T00:${to}Z`,
  });
  const agent_runs = [
    run("1", "product_analyst", "FINISHED", "00:00", "05:00"),
    run("2", "qa_engineer", "FAILED", "05:00", "10:00", "Write tests"),
    run("3", "qa_engineer", "INTERRUPTED", "10:00", "59:00"), // the end is the time of the next start
  ];
  render(<Timeline workflow={workflow({ agent_runs })} />);
  const [first, second, lost] = screen.getAllByRole("button");
  expect(first).toHaveStyle({ left: "0%", width: "50%" });
  expect(second).toHaveStyle({ left: "50%", width: "50%" });
  expect(lost).toHaveStyle({ left: "100%", width: "0%" }); // so nobody knows when it ended
  await userEvent.hover(second!);
  expect(screen.getByText(/^Popper \(QA Engineer\): Write tests. Failed, 5 min 0 s/)).toBeInTheDocument();
  await userEvent.hover(lost!);
  expect(screen.getByText(/Interrupted, end unknown/)).toBeInTheDocument();
});

test("a long pause does not squeeze the timeline", () => {
  const run = (id: string, from: string, to: string) => ({
    id, role: "qa_engineer", status: "FINISHED", purpose: "Work", model_ref: "m", skills: [], summary: null, error: null, inference_calls: 1,
    prompt_tokens: 1, completion_tokens: 1, inference_ms: 1, created_at: `2026-01-0${from}:00Z`, finished_at: `2026-01-0${to}:00Z`,
  });
  render(<Timeline workflow={workflow({ agent_runs: [run("1", "1T10:00", "1T10:10"), run("2", "2T10:00", "2T10:10")] })} />);
  expect(screen.getAllByRole("button")[1]).toHaveStyle({ left: "50%", width: "50%" });
  expect(screen.getByText(/Pauses are not drawn: 23 h 50 min/)).toBeInTheDocument();
});

test("the play button starts the program, shows its output and passes on input", async () => {
  let state = { state: "running", output: "Name? ", length: 6, exit_code: null as number | null, outcome: null as string | null, address: null };
  fetchMock.mockImplementation(async (url: string, request?: RequestInit) => {
    if (url.endsWith("/run/programs")) return reply([{ title: "app/main.py", web: false, first: true }]);
    if (!request?.method || request.method === "GET") return reply(url.endsWith("since=0") ? state : { ...state, output: "" });
    return reply({});
  });
  const sent = (method: string, end: string) =>
    fetchMock.mock.calls.filter((c) => c[1]?.method === method && String(c[0]).endsWith(end)).map((c) => c[1].body && JSON.parse(c[1].body));
  Element.prototype.scrollTo = (() => Promise.resolve()) as unknown as typeof Element.prototype.scrollTo; // as browsers do
  render(<RunProgram projectId="p1" projectName="Greeter" />);
  await userEvent.click(screen.getByRole("button", { name: "Run the program" }));
  await waitFor(() => expect(screen.getByLabelText("Output")).toHaveTextContent("Name?"));
  expect(sent("POST", "/p1/run")).toEqual([{ program: "app/main.py", arguments: "" }]);
  await userEvent.type(screen.getByLabelText("Type to the program"), "Ada{Enter}");
  expect(sent("POST", "/run/input")).toEqual([{ program: "app/main.py", text: "Ada" }]);
  state = { ...state, state: "ended", outcome: "exited", exit_code: 2 };
  expect(await screen.findByText("Ended with an error, exit code 2")).toBeInTheDocument();
  await waitFor(() => expect(sent("POST", "/p1/run")[1]).toEqual({ program: "app/main.py", arguments: "--help" })); // by itself, once
  await waitFor(() => expect(screen.getByLabelText("Output")).toHaveTextContent("> app/main.py Name? > app/main.py --help Name?"));
  await userEvent.type(screen.getByLabelText("Arguments for app/main.py"), "list{Enter}");
  await waitFor(() => expect(sent("POST", "/p1/run")).toHaveLength(3));
  expect(sent("POST", "/p1/run")[2]).toEqual({ program: "app/main.py", arguments: "list" });
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(sent("DELETE", "/p1/run")).toHaveLength(1));
});

test("the play button starts a server and its pages together", async () => {
  const addresses: Record<string, string> = { "api/main.py": "http://127.0.0.1:8000", "npm run dev in web": "http://localhost:5173" };
  fetchMock.mockImplementation(async (url: string, request?: RequestInit) => {
    if (url.endsWith("/run/programs")) {
      return reply([...Object.keys(addresses).map((title) => ({ title, web: true, first: true })), { title: "seed.py", web: false, first: false }]);
    }
    if (request?.method && request.method !== "GET") return reply({});
    const title = new URL(url, "http://x").searchParams.get("program")!;
    const output = url.endsWith("since=0") ? `output of ${title}` : "";
    return reply({ state: "running", output, length: 5, exit_code: null, outcome: null, address: addresses[title] ?? null });
  });
  const sent = (end: string) => fetchMock.mock.calls.filter((c) => c[1]?.method === "POST" && String(c[0]).endsWith(end)).map((c) => JSON.parse(c[1].body));
  render(<RunProgram projectId="p1" projectName="Shop" />);
  await userEvent.click(screen.getByRole("button", { name: "Run the program" }));
  expect(await screen.findByRole("link", { name: "Open npm run dev in web" })).toHaveAttribute("href", "http://localhost:5173");
  expect(await screen.findByRole("link", { name: "Open api/main.py" })).toHaveAttribute("href", "http://127.0.0.1:8000");
  expect(sent("/p1/run").map((s) => s.program)).toEqual(Object.keys(addresses)); // and not the other one
  expect(screen.getByRole("button", { name: /^seed\.py/ })).toHaveTextContent("Not started");
  await userEvent.click(screen.getByRole("button", { name: /^npm run dev in web/ }));
  expect(screen.getAllByLabelText("Output").find((e) => !e.closest("[hidden]"))).toHaveTextContent("output of npm run dev in web");
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  await waitFor(() => expect(sent("/run/stop")).toEqual([{ program: "npm run dev in web" }]));
});

test("a project without a program says so", async () => {
  fetchMock.mockImplementation(async () => reply([]));
  render(<RunProgram projectId="p1" projectName="Library" />);
  await userEvent.click(screen.getByRole("button", { name: "Run the program" }));
  expect(await screen.findByText(/Nothing here can be started by itself/)).toBeInTheDocument();
});

test("durations never show sixty seconds", () => {
  expect([duration(59_960), duration(119_700), duration(44_000)]).toEqual(["1 min 0 s", "2 min 0 s", "44.0 s"]);
});

test("approval sends the decision", async () => {
  fetchMock.mockImplementation(async () => reply({}));
  const done = vi.fn();
  render(<ApprovalCard approval={{ id: "a1", kind: "plan", title: "Approve", details: {}, status: "pending" }} onDone={done} />);
  await userEvent.click(screen.getByRole("button", { name: "Reject and cancel" }));
  await waitFor(() => expect(done).toHaveBeenCalled());
  expect(JSON.parse(fetchMock.mock.calls[0]![1].body)).toEqual({ approved: false });
});

const sent = (method: string) => {
  const call = fetchMock.mock.calls.find(([, request]) => request?.method === method)!;
  return [String(call[0]).replace(/^.*\/api/, ""), JSON.parse(call[1].body)];
};
const task = { id: "t1", number: 2, title: "Store", kind: "implementation", role: "backend_engineer", state: "PLANNED", crew: [], race: null } as unknown as Task;

test("the developer tells one task something, and nothing once the work is over", async () => {
  fetchMock.mockImplementation(async () => reply({}));
  const said = { id: "i1", task_id: null, text: "Use short names", done: null, outcome: null };
  const at = { id: "w1", stage: "implement", tasks: [task], instructions: [said] };
  const { rerender } = render(<Dialogue workflow={workflow(at)} onDone={vi.fn()} />);
  expect(screen.getByText("Passed on")).toBeVisible();
  await userEvent.type(screen.getByPlaceholderText("Use SQLite instead."), "Use SQLite");
  await userEvent.selectOptions(screen.getByLabelText("For"), "t1");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(sent("POST")).toEqual(["/workflows/w1/messages", { text: "Use SQLite", task_id: "t1" }]);
  rerender(<Dialogue workflow={workflow({ ...at, status: "COMPLETED" })} onDone={vi.fn()} />);
  expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  expect(screen.getByText("Not confirmed")).toBeVisible();
});

test("an agent is copied with wishes of its own", async () => {
  fetchMock.mockImplementation(async () => reply({}));
  const agent = { role: "backend_engineer", title: "Leibniz (Backend Engineer)", base_role: null, extra: null, copyable: true };
  render(<OwnAgent agent={agent as unknown as AgentDefinition} onDone={vi.fn()} />);
  await userEvent.click(screen.getByRole("button", { name: /Make a copy/ }));
  await userEvent.type(screen.getByLabelText(/^Name/), "Ada");
  await userEvent.type(screen.getByLabelText(/only this agent/), "Keep it short");
  await userEvent.click(screen.getByRole("button", { name: "Make the copy" }));
  expect(sent("POST")).toEqual(["/agents", { base_role: "backend_engineer", name: "Ada", extra: "Keep it short" }]);
});

test("a pull request says what it publishes before it does", async () => {
  const shown = { possible: true, repository: "alice/tool", base: "main", branch: "sonio/1", account: "alice", commits: 2, title: "Add search", body: "Text", url: null, reason: null };
  fetchMock.mockImplementation(async () => reply(shown));
  render(<PullRequest workflowId="w1" url={null} onDone={vi.fn()} />);
  expect(fetchMock).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Open a pull request" }));
  expect(await screen.findByText(/publishes 2 commits as the branch sonio\/1 in alice\/tool/)).toBeVisible();
  expect(fetchMock.mock.calls.every(([, request]) => request.method === "GET")).toBe(true);
  await userEvent.click(screen.getByRole("button", { name: "Publish the pull request" }));
  expect(sent("POST")).toEqual(["/workflows/w1/pull-request", { title: "Add search", body: "Text" }]);
});

test("the stages of an application show where the build is, and it goes on after a stop", async () => {
  fetchMock.mockImplementation(async () => reply({ workflow: null }));
  const stage = (number: number, status: string | null, merged = false, verdict: string | null = null) =>
    ({ number, title: `Story ${number}`, criteria: 4, workflow_id: status ? `w${number}` : null, status, verdict, merged });
  const stages = [stage(1, "COMPLETED", true, "VERIFIED"), stage(2, "FAILED"), stage(3, null)];
  const choose = vi.fn();
  const { rerender } = render(<Stages projectId="p1" stages={stages} busy={false} current="w2" onChoose={choose} onDone={vi.fn()} />);
  expect(screen.getByRole("heading", { name: "Stages: 1 of 3 built" })).toBeVisible();
  expect(screen.getByText("Story 3").tagName).toBe("SPAN");
  await userEvent.click(screen.getByRole("button", { name: "Story 1" }));
  expect(choose).toHaveBeenCalledWith("w1");
  await userEvent.click(screen.getByRole("button", { name: "Build stage 2 again" }));
  const posted = fetchMock.mock.calls.find(([, request]) => request?.method === "POST")!;
  expect(String(posted[0])).toMatch(/\/projects\/p1\/stages\/continue$/);
  const open = [{ number: 3, statement: "Tasks survive a restart", evidence: "Verify agent: the list was empty" }];
  const waiting = [stages[0]!, { ...stage(2, "COMPLETED", false, "PARTIALLY_VERIFIED"), unconfirmed: open }, stages[2]!];
  rerender(<Stages projectId="p1" stages={waiting} busy={false} current="w2" onChoose={choose} onDone={vi.fn()} />);
  expect(screen.getByText(/Stage 2 is finished but was not merged/)).toBeVisible();
  const list = screen.getByRole("list", { name: "Not confirmed" });
  expect(list).toHaveTextContent("AC 3: Tasks survive a restart");
  expect(list).toHaveTextContent("the list was empty");
  fetchMock.mockClear();
  await userEvent.click(screen.getByRole("button", { name: "Merge stage 2 as it is" }));
  expect(String(fetchMock.mock.calls[0]![0])).toMatch(/\/workflows\/w2\/accept$/);
  await userEvent.click(screen.getByRole("button", { name: "Build stage 2 again" }));
  expect(String(fetchMock.mock.calls.at(-1)![0])).toMatch(/\/projects\/p1\/stages\/continue\?again=true$/);
  rerender(<Stages projectId="p1" stages={[]} busy={false} current={null} onChoose={choose} onDone={vi.fn()} />);
  expect(screen.queryByRole("heading")).toBeNull();
});

test("the cost of work is shown next to its budget, with the part that came from the cache", async () => {
  const { Spent } = await import("@/components/Spent");
  const spent = {
    usd: 4.2, minutes: 12.4, tokens: 1_250_000, input_tokens: 1_200_000, cached_tokens: 900_000,
    cache_write_tokens: 100_000, output_tokens: 50_000, unpriced: [],
  };
  const { container, rerender } = render(<Spent spent={spent} settings={{ budget_usd: 5, budget_minutes: 60 }} />);
  expect(container.textContent).toBe("$4.20 of $5.00, 12 of 60 min, 1.3M tokens, 75% cached");
  expect(container.querySelector(".spent.near")).not.toBeNull(); // more than four fifths of the money are gone
  rerender(<Spent spent={{ ...spent, usd: 0, unpriced: ["deepseek-v4.1-flash"] }} settings={{}} />);
  expect(container.textContent).toBe("$0.00, 1.3M tokens, 75% cached, price unknown");
  expect(container.querySelector(".spent")?.getAttribute("title")).toContain("No price is known for deepseek-v4.1-flash");
});
