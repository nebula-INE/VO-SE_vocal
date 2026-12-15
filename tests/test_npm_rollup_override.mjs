import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const packageJson = JSON.parse(
  await readFile(new URL("../package.json", import.meta.url), "utf8")
);

test("Rollup is pinned to a published version for reproducible npm installs", () => {
  assert.equal(packageJson.overrides?.rollup, "4.70.2");
});
