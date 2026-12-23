"""The friend's settings form, run by node with just enough of a page for it."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

FORM = Path(__file__).resolve().parent.parent / "settings_form" / "configuration.mjs"
PAGE = """
const node = tag => ({
  tag, children: [], value: "",
  append(...added) { this.children.push(...added); },
  replaceChildren(...added) { this.children = added; },
  reset() {},
  querySelectorAll(wanted) {
    return this.children.flatMap(
      child => [...(child.tag === wanted ? [child] : []), ...child.querySelectorAll(wanted)]);
  },
});
globalThis.document = { createElement: node };
const { mountConfiguration } = await import(process.argv[1]);
const [fields, typed] = JSON.parse(process.argv[2]);
let saved;
const form = mountConfiguration(node("div"), { environmentVariables: fields },
                                async values => { saved = values; });
const required = {};
for (const row of form.children.find(child => child.tag === "div").children) {
  const [key, value] = row.querySelectorAll("input");
  value.value = typed[key.value] ?? "";
  required[key.value] = value.required;
}
await form.onsubmit({ preventDefault() {} });
console.log(JSON.stringify({ saved, required }));
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_blank_optional_setting_is_not_sent():
    fields = [dict(key=key, label=key, source="USER", type="string", sensitive=False,
                   required=required)
              for key, required in [("HOST", True), ("PAGE_SIZE", False), ("REGION", False)]]
    run = subprocess.run(
        ["node", "--input-type=module", "-e", PAGE, FORM.as_uri(),
         json.dumps([fields, {"HOST": "db", "REGION": "west"}])],
        capture_output=True, text=True, timeout=30)
    assert (run.returncode, run.stderr) == (0, "")
    result = json.loads(run.stdout)
    # An empty text would replace the default that the code has for PAGE_SIZE.
    assert result["saved"] == {"HOST": "db", "REGION": "west"}
    # The browser itself refuses a blank required setting.
    assert result["required"] == {"HOST": True, "PAGE_SIZE": False, "REGION": False}
