"""The click fallback: a checkbox or radio whose own label or box would receive the click.

Playwright refuses a click when another element covers the target. Styled checkboxes and radios are often
covered by their own label or by a small box that toggles them, where a person's click lands and works. For a
plain left click on such a control the fallback clicks with the mouse at the centre of the target, checks that
the control changed as a click changes it, and returns the result an ordinary click returns. A control covered
by anything else (an overlay, a dialog, another control's label, a large container) keeps its error.
"""
from __future__ import annotations

import json
import re
from typing import Any, Awaitable, Callable, Mapping

from duplexcua.envs.web.snapshot import PAGE_HEADER

INTERCEPTED = "intercepts pointer events"  # Playwright: another element would receive the click
EVALUATE_TOOL = "browser_evaluate"
SNAPSHOT_TOOL = "browser_snapshot"
ERROR_CHARS = 600  # how much of the refused click's error a report carries
CHECK_ERROR_CHARS = 300

# Runs on the target of a refused click. Does the element a click at the target's centre lands on belong to the
# control itself? Only for an enabled checkbox or radio in the top frame. The element at the point (hit) is the
# input; or it is inside one of the input's labels; or it is inside the control's own box: the nearest ancestor
# that holds both, at most WRAPPER_LEVELS up, no larger than WRAPPER_AREA times the input with its labelling
# elements (labels, aria-labelledby), with no other native or ARIA control in it. Between hit and that label or
# box, both included, there must be no dialog, aria-modal, fixed-position or overlay-named element, and the box
# itself is no control.
OWN_HIT = """(el) => {
  const WRAPPER_LEVELS = 3, WRAPPER_AREA = 8;  // Nextcloud's button-style radio box: 4.1x
  const CONTROLS = 'input:not([type=hidden]), select, textarea, button, a[href], '
      + '[contenteditable]:not([contenteditable=false]), [role=button], [role=checkbox], [role=radio], [role=switch], '
      + '[role=link], [role=menuitem], [role=menuitemcheckbox], [role=menuitemradio], [role=option], [role=tab], '
      + '[role=slider], [role=combobox], [role=textbox], [role=spinbutton], [role=searchbox]';
  const OVERLAY = /(^|[\\s_-])(overlay|mask|backdrop|modal|dimmer|popover|tooltip|popper)([\\s_-]|$)/i;
  const name = n => n ? n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') + (typeof n.className === 'string'
      && n.className.trim() ? '.' + n.className.trim().split(/\\s+/).slice(0, 2).join('.') : '') : null;
  const r = el.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
  const out = {url: location.href, x, y, role: el.type, checked_before: el.checked ?? null, own: false};
  if (window.top !== window) return {...out, reason: 'in a frame'};
  if (!(el instanceof HTMLInputElement) || !['checkbox', 'radio'].includes(el.type))
    return {...out, reason: 'not a checkbox or radio'};
  if (el.disabled) return {...out, reason: 'disabled'};
  if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return {...out, reason: 'outside the viewport'};
  const hit = document.elementFromPoint(x, y);
  out.hit = name(hit);
  if (!hit) return {...out, reason: 'nothing at the click point'};
  if (hit === el) return {...out, own: true, via: 'input'};
  const blocker = top => {  // an overlay from hit up to the label / box, that one included
    for (let n = hit; n; n = n.parentElement) {
      if (n.matches('[role=dialog], [role=alertdialog], [aria-modal=true]') || getComputedStyle(n).position === 'fixed'
          || OVERLAY.test(typeof n.className === 'string' ? n.className : '')) return name(n);
      if (n === top) return null;
    }
    return null;
  };
  const ctl = hit.closest(CONTROLS);
  const label = [...(el.labels || [])].find(l => l.contains(hit));
  if (label) {
    out.owner = name(label);
    if (ctl && ctl !== el && label.contains(ctl))  // the label itself included
      return {...out, reason: 'covered by another control in the label'};
    const over = blocker(label);
    if (over) return {...out, reason: 'covered by an overlay in the label: ' + over};
    return {...out, own: true, via: 'label'};
  }
  let box = el.parentElement, levels = 1;
  while (box && !box.contains(hit)) { box = box.parentElement; levels++; }
  out.owner = name(box);
  out.levels = levels;
  if (!box || box === document.body || box === document.documentElement)
    return {...out, reason: 'covered by an element outside the control'};
  if (levels > WRAPPER_LEVELS) return {...out, reason: 'covered by an element outside the control'};
  if (box.matches(CONTROLS)) return {...out, reason: 'covered by a box that is itself a control'};
  if ([...box.querySelectorAll(CONTROLS)].some(c => c !== el))
    return {...out, reason: 'covered inside a box that holds other controls'};
  const refs = [el, ...(el.labels || []), ...(el.getAttribute('aria-labelledby') || '').split(/\\s+/)
      .map(id => id && document.getElementById(id)).filter(Boolean)].map(n => n.getBoundingClientRect());
  const area = q => Math.max(q.right - q.left, 0) * Math.max(q.bottom - q.top, 0);
  const ref = area({left: Math.min(...refs.map(q => q.left)), top: Math.min(...refs.map(q => q.top)),
                    right: Math.max(...refs.map(q => q.right)), bottom: Math.max(...refs.map(q => q.bottom))});
  out.area_ratio = Math.round(area(box.getBoundingClientRect()) / Math.max(ref, 1) * 100) / 100;
  if (out.area_ratio > WRAPPER_AREA) return {...out, reason: 'covered inside a box much larger than the control'};
  const over = blocker(box);
  if (over) return {...out, reason: 'covered by an overlay inside the box: ' + over};
  return {...out, own: true, via: 'wrapper'};
}"""
CHECKED = "(el) => el.checked"
EVAL_RESULT = re.compile(r"### Result\n(.*?)(?:\n### |\Z)", re.S)
# A fallback click answers with the sections of an ordinary click result: the code the server writes for a click
# on the element (by the role and name of its snapshot line), then the page state after it.
CLICK_CODE = "### Ran Playwright code\n```js\nawait page.getByRole('{role}'{name}).click();\n```\n"
SNAPSHOT_LINE = r'(checkbox|radio) "((?:[^"\\]|\\.)*)"[^\n]*\[ref={ref}\]'

ToolCaller = Callable[[str, dict], Awaitable[tuple[str, bool]]]  # (tool, arguments) -> (result text, is error)


def _evaluated(result: str, failed: bool) -> re.Match | None:
    return None if failed else EVAL_RESULT.search(result)


async def click_fallback(args: Mapping[str, Any], error: str, *, call: ToolCaller, browser: Any,
                         inline: Callable[[str], str], report: Callable[[dict], None]) -> tuple[str, bool]:
    """Try the fallback for a click that was refused with ``error``; returns ``(result text, is error)``.

    ``call`` reaches the tool server, ``browser`` is the trial's browser (its active page gets the mouse
    click), ``inline`` expands a snapshot link. ``report`` is called exactly once with what was checked and
    whether the click was applied: ``target``, ``element``, ``applied``, the fields of the page check, and
    ``reason`` when it was not applied. When it is not applied the original error is returned.
    """
    target = args.get("target")
    plain = not (args.get("doubleClick") or args.get("modifiers") or args.get("button", "left") != "left")
    event: dict[str, Any] = {"target": target, "element": args.get("element"), "applied": False}
    if not target or not plain:
        report({**event, "reason": "not a plain left click on a target"})
        return error, True
    result, failed = await call(EVALUATE_TOOL, {"target": target, "function": OWN_HIT})
    match = _evaluated(result, failed)
    hit = json.loads(match.group(1)) if match else {"reason": f"check failed: {result[:CHECK_ERROR_CHARS]}"}
    page = browser.active_page()
    event.update(hit)
    if hit.get("own") and (page is None or page.url != hit["url"]):
        event["reason"] = "harness page is not the page of the target"
    elif hit.get("own"):
        await page.mouse.click(hit["x"], hit["y"])
        await browser.settle()
        after, failed = await call(EVALUATE_TOOL, {"target": target, "function": CHECKED})
        match = _evaluated(after, failed)
        event.update(clicked=True, checked_after=json.loads(match.group(1)) if match else None)
        # the click must have done what a click on the control does: a checkbox flips, a radio is checked
        expected = True if hit["role"] == "radio" else not hit["checked_before"]
        event["applied"] = event["checked_after"] == expected
        if not event["applied"]:
            event["reason"] = "the control's state did not change as a click changes it"
    report({**event, "error": error[:ERROR_CHARS]})
    if not event["applied"]:
        return error, True
    snapshot, failed = await call(SNAPSHOT_TOOL, {})
    line = re.search(SNAPSHOT_LINE.format(ref=re.escape(target)), inline(snapshot))
    name = re.sub(r"\\(.)", r"\1", line.group(2)) if line else ""
    name = name and ", { name: '%s' }" % name.replace("\\", "\\\\").replace("'", "\\'")
    code = CLICK_CODE.format(role=line.group(1) if line else hit["role"], name=name)
    page_at = -1 if failed else snapshot.find(PAGE_HEADER)
    return code + (snapshot[page_at:] if page_at >= 0 else ""), False
