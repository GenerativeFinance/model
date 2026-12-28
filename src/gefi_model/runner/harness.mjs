// Runs named node:test cases inside the guest and writes /out/tests.json. A test is named `file::suite > test`.
//
// Each named test gets its own process, so one test cannot edit another's result in memory. As with harness.py, the
// report is a claim by the guest: the code under test runs as the same user. The host checks it against the manifest
// and the exit code.
//
// The file has two parts. Started directly it starts one Node process per test, and in that process Node loads this
// file again as the reporter.
import { spawnSync } from "node:child_process";
import { chmodSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

// Not 0: a file that ends the process early, for example with process.exit(0), must not count as a pass.
const PASSED = 90, FAILED = 1, SKIPPED = 91, NOT_RUN = 92;
const NAMES = new Map([[PASSED, "passed"], [SKIPPED, "skipped"], [NOT_RUN, "not_run"]]);
const VARIABLE = "GEFI_TEST_NAME";
const FILE = /^(?:[A-Za-z0-9_.@()[\]+][A-Za-z0-9_.@()[\]+-]*\/)*[A-Za-z0-9_.@()[\]+][A-Za-z0-9_.@()[\]+-]*\.(?:mjs|cjs|js|mts|cts|ts)$/;

/** The reporter. Node reports a test after its children, so names are completed from the inside to the outside. */
export default async function* report(events) {
  const wanted = process.env[VARIABLE];
  const waiting = new Map(); // nesting -> results whose outer names are not known yet
  const found = [];
  let broken = false, failures = 0;
  for await (const { type, data } of events) {
    if (type !== "test:pass" && type !== "test:fail") continue;
    const inner = waiting.get(data.nesting + 1) ?? [];
    waiting.delete(data.nesting + 1);
    const mine = inner.map((item) => ({ ...item, name: `${data.name} > ${item.name}` }));
    if (type === "test:fail" && data.details?.error?.failureType === "hookFailed") broken = true;
    if (type === "test:fail") failures++;
    if (data.details?.type !== "suite") {
      const aside = data.skip !== undefined || data.todo !== undefined;
      mine.push({ name: data.name, code: type === "test:fail" && !aside ? FAILED : aside ? SKIPPED : PASSED });
    }
    if (data.nesting === 0) found.push(...mine);
    else waiting.set(data.nesting, [...(waiting.get(data.nesting) ?? []), ...mine]);
    const error = data.details?.error;
    yield `${type} ${data.name}${error ? `\n${String(error.cause?.stack ?? error.message)}` : ""}\n`;
  }
  const hits = found.filter((item) => item.name === wanted);
  const code = hits.length === 1 ? hits[0].code : NOT_RUN; // absent, a suite, or two tests of one name
  // A hook that fails after the last test, or an error that nobody waited for, belongs to no test. For the first one Node
  // can even end with 0. Neither may turn into a pass. A failure of another test with the same last name explains itself.
  process.on("exit", (status) => {
    const loose = failures === 0 && (process.exitCode ?? status) !== 0;
    process.exitCode = code === PASSED && (broken || loose) ? FAILED : code;
  });
}

function one(id) {
  const [file, name, ...rest] = id.split("::");
  if (!FILE.test(file) || file.split("/").includes("..") || !name || rest.length > 0) return NOT_RUN;
  const pattern = name.split(" > ").join(" ").replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
  const reporter = fileURLToPath(import.meta.url);
  const done = spawnSync(
    process.execPath,
    [`--test-reporter=${reporter}`, "--test-reporter-destination=stdout", `--test-name-pattern=^${pattern}$`, `./${file}`],
    { cwd: "/work", stdio: ["ignore", "inherit", "inherit"], env: { ...process.env, [VARIABLE]: name } },
  );
  return done.status ?? FAILED;
}

/**
 * End what a test left running. Only process 1 of a guest does this: nothing inside can kill it. Node cannot wait for
 * processes that are not its own, so it waits a moment for them to finish the call in which the signal met them.
 */
function alone() {
  if (process.pid !== 1) return;
  try { process.kill(-1, "SIGKILL"); } catch { return; } // there was nobody
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 50);
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const REPORT = "/out/tests.json";
  try {
    const outcomes = Object.create(null);
    for (const id of JSON.parse(readFileSync("/in/tests.json", "utf8"))) {
      outcomes[id] = NAMES.get(one(id)) ?? "failed";
      alone();
    }
    if (process.pid === 1) chmodSync("/out", 0o700); // a test may have closed it
    rmSync(REPORT, { force: true });
    writeFileSync(REPORT, JSON.stringify(outcomes), { flag: "wx" });
    process.exitCode = Object.values(outcomes).every((item) => item === "passed" || item === "skipped") ? 0 : 1;
  } catch (error) {
    console.error(error);
    process.exitCode = 3; // A report in /out may now come from a test. The host reads none after this code.
  }
}
