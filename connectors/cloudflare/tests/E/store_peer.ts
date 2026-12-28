/** Another process that writes one receipt and is killed before it can write the end. Used by `store.test.ts`. */
import { MonitorStore } from "../../automation/store.ts";
import type { Receipt } from "../../automation/engine.ts";
import { OWNER } from "./world.ts";

const [path = "", text = ""] = process.argv.slice(2);
await new MonitorStore(path, OWNER).write(JSON.parse(text) as Receipt);
process.kill(process.pid, "SIGKILL");
