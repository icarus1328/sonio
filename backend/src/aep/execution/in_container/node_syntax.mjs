// Says which JavaScript and TypeScript files cannot be parsed. It reads text and never runs it.
// With a folder as argument it reads the files in it, prints the problems and ends with exit code 1 if there are any.
// Without, the input is {"path": "source"} on stdin, and the output {"path": "problem"}.
import { readdirSync, readFileSync } from "node:fs";
import { stripTypeScriptTypes } from "node:module";
import vm from "node:vm";

const firstLines = (error) => String(error.stack ?? error).split("\n    at ")[0].trim().slice(0, 600);
const parses = (make) => {
  try {
    make();
    return null;
  } catch (error) {
    return error instanceof SyntaxError || error.code ? firstLines(error) : null;
  }
};

const SKIPPED = new Set(["node_modules", "dist", "build", "out", "coverage", "vendor"]);

function* sources(folder) {
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const path = folder === "." ? entry.name : `${folder}/${entry.name}`;
    if (entry.isDirectory()) {
      if (!SKIPPED.has(entry.name) && !entry.name.startsWith(".")) yield* sources(path);
    } else if (/\.[cm]?[jt]s$/.test(entry.name) && !/\.(min|d)\.[cm]?[jt]s$/.test(entry.name)) {
      yield [path, readFileSync(path, "utf8")];
    }
  }
}

async function given() {
  let input = "";
  for await (const part of process.stdin) input += part;
  return Object.entries(JSON.parse(input));
}

const folder = process.argv[2];
const problems = {};
for (const [path, text] of folder ? sources(folder) : await given()) {
  let source = text.replace(/^#!.*/, "");
  if (/\.[cm]?ts$/.test(path)) {
    const problem = parses(() => (source = stripTypeScriptTypes(source)));
    if (problem) {
      problems[path] = problem;
      continue;
    }
  }
  const asModule = parses(() => new vm.SourceTextModule(source, { identifier: path }));
  // Older code is no module, and allows some things that a module does not.
  if (asModule && (/^\s*(import|export)\b/m.test(source) || parses(() => new vm.Script(`(function () {${source}\n})`, { filename: path })))) {
    problems[path] = asModule;
  }
}
if (folder) {
  for (const [path, problem] of Object.entries(problems)) console.log(problem.includes(path) ? problem : `${path}: ${problem}`);
  process.exitCode = Object.keys(problems).length ? 1 : 0;
} else {
  process.stdout.write(JSON.stringify(problems));
}
