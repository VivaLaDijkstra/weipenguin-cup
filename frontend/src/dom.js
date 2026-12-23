// 极简 DOM 构造器：所有文本一律通过 textContent / createTextNode 写入，绝不使用 innerHTML。
// 这样任何来自 API 的用户昵称、自我介绍、举报说明都会被当作纯文本渲染（XSS 防护）。

const BOOL_PROPS = new Set([
  "checked",
  "disabled",
  "selected",
  "required",
  "readOnly",
  "hidden",
  "multiple",
  "noValidate",
]);

function isNode(value) {
  return Boolean(value) && typeof value === "object" && typeof value.nodeType === "number";
}

function appendChildren(node, children) {
  for (const child of children) {
    if (child === null || child === undefined || child === false || child === true) continue;
    if (Array.isArray(child)) {
      appendChildren(node, child);
      continue;
    }
    if (isNode(child)) node.append(child);
    else node.append(document.createTextNode(String(child)));
  }
}

/**
 * Create an element.
 * - attrs.class sets className; attrs.text sets textContent.
 * - on* function attrs become event listeners (e.g. onclick -> "click").
 * - boolean props (checked/disabled/hidden/required/readOnly/noValidate/…) use properties.
 * - all other attrs go through setAttribute (including data-*, aria-*, id, name, href…).
 */
export function el(tag, attrs = null, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === undefined || value === null || value === false) continue;
      if (key === "class") {
        node.className = String(value);
        continue;
      }
      if (key === "text") {
        node.textContent = String(value);
        continue;
      }
      if (key === "dataset" && value && typeof value === "object") {
        for (const [dk, dv] of Object.entries(value)) {
          if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
        }
        continue;
      }
      if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
        continue;
      }
      if (BOOL_PROPS.has(key)) {
        node[key] = Boolean(value);
        continue;
      }
      if (key === "value" && (tag === "input" || tag === "textarea" || tag === "select")) {
        node.value = value === null || value === undefined ? "" : String(value);
        continue;
      }
      if (value === true) {
        node.setAttribute(key, "");
        continue;
      }
      node.setAttribute(key, String(value));
    }
  }
  appendChildren(node, children);
  return node;
}

export function clear(node) {
  if (node) node.replaceChildren();
  return node;
}
