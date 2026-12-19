import { expect, test } from "@playwright/test";

test("a wish with a PDF becomes a requirement that fills the Command Centre", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveTitle("Sonio");
  await page.getByRole("link", { name: "Blueprint" }).click();
  await page.locator("input[type=file]").setInputFiles("../backend/tests/files/visitors.pdf");
  await page.getByLabel("What do you want to develop?").fill("A log of visitors with badges");
  await page.getByRole("button", { name: "Forge blueprint" }).click();
  await expect(page.getByText("System MUST record a badge number between 1 and 250")).toBeVisible({ timeout: 90_000 });
  await page.getByRole("button", { name: "Hand to Taskforce" }).click();
  await expect(page.getByLabel("What should be built?")).toHaveValue(/^# Badge log\n[\s\S]*FR-001/);
  await expect(page.getByLabel("Project name")).toHaveValue("Badge log");
  await expect(page.getByText("No projects yet.")).toBeVisible(); // nothing starts by itself
  await page.getByRole("link", { name: "Blueprint" }).click();
  await expect(page.getByText("System MUST record a badge number")).toBeVisible(); // the conversation is kept
  page.on("dialog", (d) => void d.accept());
  await page.getByRole("button", { name: "Delete" }).click();
  await expect(page.getByText("Describe what you want to develop.")).toBeVisible();
});

test("a request becomes verified, reviewable, mergeable work", async ({ page }) => {
  test.setTimeout(500_000); // the Python environment alone can take a minute
  const problems: string[] = [];
  page.on("pageerror", (e) => problems.push(e.message));
  page.on("console", (m) => m.type() === "error" && problems.push(`${m.text()} ${m.location().url}`));

  await page.goto("/");
  await expect(page.getByText("No projects yet.")).toBeVisible();
  await page.getByLabel("Project name").fill("Calculator");
  await page.getByLabel("What should be built?").fill("Build a calculator that adds two numbers");
  await page.getByLabel("Let me check the plan and choose the team before coding").check();
  await page.getByRole("button", { name: "Start work" }).click();

  await expect(page.getByRole("heading", { name: "Calculator" })).toBeVisible();
  await expect(page.getByRole("button", { name: "Approve" })).toBeVisible({ timeout: 180_000 });
  await expect(page.getByText("Awaiting approval")).toBeVisible();
  await expect(page.getByText("Not verified")).toHaveCount(2); // nothing is claimed before it is proven

  await page.getByRole("tab", { name: "Plan" }).click();
  await page.getByText("Implement app/calc.py", { exact: true }).click();
  await page.getByRole("button", { name: "Add an agent that competes" }).click();
  await expect(page.getByText(/2 agents compete/)).toBeVisible();
  await page.screenshot({ path: "test-results/team.png", fullPage: true });
  await page.getByRole("button", { name: "Remove agent 2" }).click(); // the scripted model has answers for one
  await expect(page.getByText(/2 agents compete/)).toBeHidden();
  await page.getByPlaceholder("Use SQLite instead.").fill("Use short names");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText("Passed on")).toBeVisible();
  await page.getByRole("button", { name: "Approve" }).click();

  await expect(page.getByRole("button", { name: "Merge into main" })).toBeVisible({ timeout: 240_000 });
  await page.getByRole("tab", { name: "Overview" }).click();
  await expect(page.getByText("2 of 2 verified")).toBeVisible();
  await expect(page.getByText("The agents knew it when they did their work.")).toBeVisible();
  const opened = page.waitForEvent("popup");
  await page.getByRole("link", { name: "Proof report" }).click();
  await expect((await opened).getByText("2 of 2 criteria confirmed")).toBeVisible();

  await page.getByRole("tab", { name: "Agents" }).click();
  await page.getByText("Implement app/calc.py", { exact: true }).click();
  await expect(page.getByText("write_file").first()).toBeVisible();
  await page.getByRole("tab", { name: "Execution" }).click();
  await expect(page.getByText("Isolation: container").first()).toBeVisible();
  await page.getByRole("tab", { name: "Changes" }).click();
  await expect(page.getByText("+def add(a, b):")).toBeVisible();

  await page.getByRole("button", { name: "Run the program" }).click();
  await expect(page.getByText("Nothing here can be started by itself")).toBeVisible(); // it is only a function
  await page.getByRole("button", { name: "Close" }).click();

  await page.getByRole("button", { name: "Merge into main" }).click();
  await expect(page.locator("header").getByText("Merged into main")).toBeVisible();
  await page.getByRole("tab", { name: "Files" }).click();
  await page.getByRole("button", { name: "app/calc.py", exact: true }).click();
  await expect(page.getByText("raise TypeError")).toBeVisible();

  await page.reload();
  await expect(page.locator("header").getByText("Merged into main")).toBeVisible(); // state lives in the database
  await page.getByRole("link", { name: "Command Centre" }).click();
  await expect(page.getByRole("link", { name: /Calculator/ })).toContainText("Verified");

  await page.getByRole("button", { name: "Delete Calculator" }).click();
  await page.getByRole("button", { name: "Keep it" }).click();
  await expect(page.getByRole("link", { name: /Calculator/ })).toBeVisible();
  await page.getByRole("button", { name: "Delete Calculator" }).click();
  await page.getByRole("button", { name: "Delete for good" }).click();
  await expect(page.getByText("No projects yet.")).toBeVisible();
  expect(problems).toEqual([]);
});

test("a server and its pages run together, in a container", async ({ page, request }) => {
  const { id } = await (await request.post("http://127.0.0.1:8401/test/shop")).json();
  await page.goto(`/projects/${id}`);
  await page.getByRole("button", { name: "Run the program" }).click();
  const link = page.getByRole("link", { name: "Open npm start in web" });
  await expect(link).toBeVisible({ timeout: 90_000 }); // the first time, programs are copied for containers
  await expect(page.getByRole("link", { name: "Open npm start in api" })).toBeVisible({ timeout: 30_000 });
  await expect(page.getByText("api ready")).toBeVisible();
  await page.getByRole("button", { name: /^npm start in web/ }).click();
  await expect(page.getByText("web ready")).toBeVisible();
  await expect(page.getByText("api ready")).toBeHidden();
  await page.screenshot({ path: "test-results/together.png" });
  const opened = page.waitForEvent("popup");
  await link.click();
  await expect((await opened).getByText("3 apples")).toBeVisible(); // the page reached the other program
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(link).toBeHidden();
  await expect(page.getByRole("link", { name: "Open npm start in api" })).toBeVisible();
  await page.getByRole("button", { name: "Close" }).click();
  await request.delete(`http://127.0.0.1:8401/api/projects/${id}`);
});

test("an invalid repository is refused with a reason", async ({ page }) => {
  await page.goto("/");
  await page.getByLabel("Existing repositories").check();
  await page.getByLabel("Project name").fill("Nothing");
  await page.getByLabel("GitHub link or folder").fill("C:\\does-not-exist");
  await page.getByLabel("What should change?").fill("Change something in it");
  await page.getByRole("button", { name: "Start work" }).click();
  await expect(page.getByRole("main").getByRole("alert")).not.toBeEmpty();
});

test("the library lists models with what runs here", async ({ page }) => {
  await page.goto("/models");
  await expect(page.getByText("Downloading needs Ollama")).toBeVisible(); // the tests run without it
  await page.getByRole("button", { name: /^single/ }).click();
  const dialog = page.getByRole("dialog", { name: "single" });
  await expect(dialog.getByText("single:latest")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "Download" })).toBeDisabled();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
});

test("a cloud model is added with a key, chosen and removed", async ({ page }) => {
  await page.goto("/models");
  await page.getByRole("button", { name: /Another service/ }).click();
  const dialog = page.getByRole("dialog");
  await dialog.getByLabel("Address").fill("http://127.0.0.1:8402/v1");
  await dialog.getByLabel(/API key/).fill("wrong");
  await dialog.getByRole("button", { name: "Check and save" }).click();
  await expect(dialog.getByRole("alert")).toContainText("rejected the API key");
  await dialog.getByLabel(/API key/).fill("test-key-for-the-browser-test");
  await dialog.getByRole("button", { name: "Check and save" }).click();
  await dialog.getByRole("checkbox", { name: /cloud-large/ }).check();
  await dialog.getByRole("button", { name: "Use 1 model" }).click();
  await expect(dialog).toBeHidden();
  const row = page.getByRole("row", { name: /cloud-large/ });
  await expect(row).toContainText("Cloud");
  const choose = row.getByRole("button", { name: "Make default" });
  await choose.click(); // only the developer decides that
  await expect(choose).toBeHidden();
  expect(await page.content()).not.toContain("test-key-for-the-browser-test");

  await page.getByRole("button", { name: /Another service/ }).click();
  await dialog.getByRole("button", { name: "Remove" }).click();
  await dialog.getByRole("button", { name: "Delete the key and its models" }).click();
  await expect(row).toBeHidden();
  await expect(page.getByRole("row", { name: /scripted-model default/ })).toBeVisible();
});

test("every page fits a phone and works by keyboard", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 800 });
  for (const path of ["/", "/requirements", "/agents", "/models", "/settings"]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await page.waitForLoadState("load");
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(overflow, path).toBeLessThanOrEqual(0);
  }
  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.tagName)).toBe("A");
});
