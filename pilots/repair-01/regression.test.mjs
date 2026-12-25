// Written for this pilot from issue.md. It states behaviour only and does not depend on the wording of a message.
import assert from "node:assert/strict";
import { test } from "node:test";
import { baselineDraft, reportBundle } from "../m8/model-workspace.ts";
import { calculateRunwayForm } from "./runway-inputs.ts";

const MONEY = ["A-01", "A-02", "A-05"];
const RATES = ["A-03", "A-04", "A-06"];
const calculate = (changes) => calculateRunwayForm({ ...baselineDraft(), ...changes }, 1);
const valueOf = (result, id) => reportBundle(result.run).assumptions.find((a) => a.id === id).value;

function refused(id, text) {
  const result = calculate({ [id]: text });
  assert.equal(result.ok, false, `${id} accepted ${JSON.stringify(text)}`);
  assert.ok(result.errors[id], `${id} has no error of its own`);
  assert.equal("run" in result, false);
}

test("a comma in a rate is refused", () => {
  for (const id of RATES) for (const text of ["2,5", "0,5", "1,000", "2,50%"]) refused(id, text);
});

test("a space inside a number is refused", () => {
  for (const id of RATES) for (const text of ["2 .5", "2 5", "2\t5", "2\u00a05"]) refused(id, text);
  for (const id of MONEY) for (const text of ["5 400 000", "5\u202f400\u202f000"]) refused(id, text);
});

test("commas in a dollar amount must group digits in threes", () => {
  for (const id of MONEY) for (const text of ["5,40,000", "54,00,000", "5,4", ",400", "1.234,56", "1,234.5,6"]) refused(id, text);
});

test("values that were read correctly keep their meaning", () => {
  const cases = [["A-01", "5400000", 5400000], ["A-01", "5,400,000", 5400000], ["A-05", " 1,234.50 ", 1234.5],
    ["A-02", "0", 0], ["A-03", "2.5", 0.025], ["A-03", " 2.5% ", 0.025], ["A-06", "-1", -0.01], ["A-04", "72", 0.72]];
  for (const [id, text, expected] of cases) {
    const result = calculate({ [id]: text });
    assert.ok(result.ok, `${id} refused ${JSON.stringify(text)}`);
    assert.equal(valueOf(result, id), expected, `${id} misread ${JSON.stringify(text)}`);
  }
  assert.equal(calculate({ "A-03": "" }).ok, false);
  assert.equal(calculate({ "A-01": "-1" }).ok, false);
});
