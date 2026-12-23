// Mount inside the trusted frontend. Supply a callback to the backend only.
export function mountConfiguration(container, schema, save) {
  const el = (tag, text = "") => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  const form = el("form");
  form.autocomplete = "off";
  form.append(el("h2", schema.resourceName));
  const rows = el("div");
  form.append(rows);
  function add(field) {
    const row = el("section");
    const label = el("label", field?.label || "Additional setting");
    const key = el("input");
    key.required = true;
    key.placeholder = "SETTING_NAME";
    key.pattern = "[A-Za-z_][A-Za-z0-9_]*";
    if (field) {
      key.value = field.key;
      key.readOnly = true;
    }
    const value = el("input");
    value.type = !field || field.sensitive ? "password" : field.type === "integer" ? "number" : "text";
    value.required = field?.required ?? true;
    value.autocomplete = "off";
    value.placeholder = field?.sensitive ? "Enter securely" : "Enter value";
    if (field?.validation) {
      value.min = field.validation.min;
      value.max = field.validation.max;
    }
    label.append(value);
    row.append(key, label);
    if (!field) {
      const remove = el("button", "Remove");
      remove.type = "button";
      remove.onclick = () => row.remove();
      row.append(remove);
    }
    rows.append(row);
  }
  for (const field of schema.environmentVariables) if (field.source === "USER") add(field);
  if (schema.allowAdditionalKeys) {
    const extra = el("button", "Add setting");
    extra.type = "button";
    extra.onclick = () => add();
    form.append(extra);
  }
  const submit = el("button", save ? "Save configuration" : "Validate example");
  const status = el("p");
  status.role = "status";
  form.append(submit, status);
  form.onsubmit = async event => {
    event.preventDefault();
    const values = Object.create(null);
    const keys = new Set();
    for (const row of rows.children) {
      const [key, value] = row.querySelectorAll("input");
      if (keys.has(key.value.toUpperCase())) {
        status.textContent = "Each setting needs a unique name.";
        return;
      }
      keys.add(key.value.toUpperCase());
      // A blank optional setting stays out: empty text would replace the code's default.
      if (value.value !== "" || value.required) values[key.value] = value.value;
    }
    if (!save) {
      status.textContent = "Example validated locally. No settings were saved or sent.";
      return;
    }
    submit.disabled = true;
    try {
      await save(values);
      form.reset();
      status.textContent = "Configuration saved.";
    } catch {
      status.textContent = "Could not save settings. Check your permissions and try again.";
    } finally {
      submit.disabled = false;
    }
  };
  container.replaceChildren(form);
  return form;
}
