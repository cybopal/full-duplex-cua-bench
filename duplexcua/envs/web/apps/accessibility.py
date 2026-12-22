"""Origin-scoped accessibility repairs for the pinned applications.

These scripts only describe existing controls. They never fill fields, click controls,
change application data, or call an application API. Install before the first navigation
so reloads, SPA renders, frames and new tabs receive the same repairs.
"""
import json
import os

from duplexcua.envs.web.urls import APP_HOST, app_url

MAIL = r"""
for (const original of document.querySelectorAll('[data-recipient-input]')) {
    const list = original.nextElementSibling;
    if (!list || !list.matches('ul.recipient-input')) continue;
    const input = list.querySelector('li.input input');
    if (!input) continue;
    // Elastic keeps this offscreen field for submission and focus forwarding. In
    // particular a textarea's textContent can still contain its initial recipient.
    // Do not touch its value/defaultValue, event handlers, or associated label.
    attr(original, 'aria-hidden', 'true');
    const names = {_to: 'To', _cc: 'Cc', _bcc: 'Bcc',
                   _replyto: 'Reply-To', _followupto: 'Followup-To'};
    const name = names[original.id] || original.labels?.[0]?.textContent.trim();
    if (name) {
        attr(input, 'aria-label', name);
        attr(list, 'aria-label', name + ' recipients');
    }
    for (const remove of list.querySelectorAll('li.recipient a.remove')) {
        attr(remove, 'role', 'button');
        attr(remove, 'aria-label', 'Remove recipient');
    }
}
"""

ANSWER = r"""
// The app already supplies the bookmark tooltip; the icon/count otherwise wins
// accessible-name computation. Copy the tooltip, preserving the displayed count.
for (const button of document.querySelectorAll('button[title]')) {
    const title = button.getAttribute('title').trim();
    if (/bookmark/i.test(title)) {
        const count = button.textContent.replace(/[\uE000-\uF8FF]/g, '').trim();
        attr(button, 'aria-label', title + (count ? ' (' + count + ')' : ''));
    }
}
"""

FINANCE = r"""
// IDs are generated per split by the Firefly transaction form. Do not label
// unrelated search boxes or infer account roles from their current values.
for (const input of document.querySelectorAll('input[id]')) {
    const match = /^(description|source|dest)_(\d+)$/.exec(input.id);
    if (!match) continue;
    const name = {description: 'Description', source: 'Source account',
                  dest: 'Destination account'}[match[1]];
    attr(input, 'aria-label', name);
    // Only the clear icon inside this field's own input group, never its picker.
    const group = input.closest('.input-group');
    if (!group) continue;
    for (const button of group.querySelectorAll('button')) {
        if (button.querySelector('.bi-trash, .bi-trash3, .bi-x, .bi-x-circle, .fa-times, .fa-times-circle, .fa-xmark') ||
            /^clear\b/i.test(button.getAttribute('title') || '')) {
            attr(button, 'aria-label', 'Clear ' + name.toLowerCase());
        }
    }
}
"""

PEERTUBE = r"""
if (/^\/my-library\/video-playlists\//.test(location.pathname)) {
    for (const row of document.querySelectorAll('.cdk-drag')) {
        if (row.matches('.cdk-drag-disabled, .cdk-drag-preview, .cdk-drag-placeholder')) continue;
        // The pinned client makes the whole row draggable; its position marker
        // provides a small, stable pointer target instead of the row's centre.
        const grip = row.querySelector('.cdk-drag-handle, .position');
        const title = row.querySelector('.video-info-name')?.textContent.trim();
        if (!grip || !title) continue;
        attr(grip, 'role', 'img');
        attr(grip, 'aria-roledescription', 'drag handle');
        attr(grip, 'aria-label', 'Drag ' + title + ' (position ' + grip.textContent.trim() + ')');
    }
}
if (!document.getElementById('duplexcua-peertube-controls')) {
    const style = document.createElement('style');
    style.id = 'duplexcua-peertube-controls';
    // Override idle hiding only. Keep menus, disabled controls, loading and
    // pre-playback hiding under the player's control.
    style.textContent = `.video-js.vjs-has-started.vjs-user-inactive .vjs-control-bar {
        visibility: visible !important; opacity: 1 !important;
        pointer-events: auto !important; transition: none !important;
    }`;
    document.head?.appendChild(style);
}
"""


def init_script() -> str:
    """One init script for all applications; a repair runs only on its application's exact origin."""
    scripts = {
        f"http://{APP_HOST}:{os.environ.get('DUPLEXCUA_WEB_MAIL_HTTP_PORT', '18680')}": MAIL,
        app_url("answer"): ANSWER,
        app_url("finance"): FINANCE,
        app_url("peertube"): PEERTUBE,
    }
    # Embed function bodies directly: no eval/new Function (works under app CSP).
    patches = ",\n".join(json.dumps(origin) + ": () => {\n" + body + "\n}"
                           for origin, body in scripts.items())
    return r"""(() => {
        const attr = (node, key, value) => {
            if (node.getAttribute(key) !== value) node.setAttribute(key, value);
        };
        const patches = {PATCHES};
        const patch = patches[location.origin];
        if (!patch) return;
        const start = () => {
            patch();
            new MutationObserver(patch).observe(document.documentElement, {
                subtree: true, childList: true, characterData: true, attributes: true,
                attributeFilter: ['class', 'id', 'title', 'aria-label', 'aria-hidden',
                                  'data-recipient-input']
            });
        };
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', start, {once: true});
        } else start();
    })();""".replace("PATCHES", patches)


async def install(context) -> None:
    """Add the repairs to a browser context; call before its first navigation."""
    await context.add_init_script(script=init_script())
