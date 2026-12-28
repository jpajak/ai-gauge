"""Provider verification targets.

Kept free of any QtWebEngine import so callers can ask *whether* a provider
has a verification target without pulling Chromium — and its GL requirement —
into the process (issue #7).
"""

from __future__ import annotations

# Load the provider's actual usage page and check for text that only renders for
# a signed-in user. If the cookie is good the page renders inline; if not it
# either redirects to /login or shows an interstitial.
VERIFY_TARGETS = {
    "claude": (
        "https://claude.ai/new",
        r"""(() => {
          const roots = [document];
          for (let i = 0; i < roots.length; i++) {
            const root = roots[i];
            if (typeof root.querySelectorAll !== 'function') continue;
            for (const host of Array.from(root.querySelectorAll('*'))) {
              if (host.shadowRoot) roots.push(host.shadowRoot);
            }
          }
          const text = roots.map(root => {
            const body = root.body;
            return body
              ? body.innerText || body.textContent || ''
              : root.innerText || root.textContent || '';
          }).join(' ').replace(/\s+/g, ' ').trim();
          const usageVisible = /Plan usage limits|Your usage|Current session|All models|This week/i.test(text);
          const loginVisible = /Log in to Claude|Sign in to Claude|Create an account/i.test(text);
          const appShellVisible = /How can I help you today\?/i.test(text) ||
            (/\bNew\b/i.test(text) && /\bProjects\b/i.test(text) &&
              /\b(?:Artifacts|Chats and tasks)\b/i.test(text));
          const authenticatedRoute = location.pathname === '/new' ||
            location.pathname === '/settings/usage' ||
            /settings\/usage/i.test(location.hash);
          const onClaude = location.hostname === 'claude.ai';
          return onClaude && authenticatedRoute && !loginVisible &&
            (usageVisible || appShellVisible);
        })()""",
    ),
    "codex": (
        "https://chatgpt.com/settings/usage?tab=overview",
        r"""(() => {
          const visibleText = el => ((el && (el.innerText || el.textContent)) || '').replace(/\s+/g, ' ').trim();
          const text = visibleText(document.body);
          const limitsText = text.split(/\bPlan limits\b/i).pop()
            .split(/\bCredits\b|\bUsage limit resets\b|\bCredit usage history\b/i)[0];
          if (/Weekly limit/i.test(limitsText) && /\d+(?:\.\d+)?\s*%\s*left\b/i.test(limitsText)) {
            return true;
          }
          const labels = Array.from(document.querySelectorAll('button,a,[role="tab"],[role="button"]'));
          const label = labels.find(el => visibleText(el).toLowerCase() === 'overview');
          const target = label && (label.closest('button,a,[role="tab"],[role="button"]') || label);
          if (target) target.click();
          return false;
        })()""",
    ),
    # The Console keeps its URL and title when signed out, so the page text
    # proves nothing. The predicate asks the Console's own JSON route instead:
    # a signed-out session answers 403 where a signed-in one lists its
    # organizations. The first poll starts the fetch and later polls read the
    # outcome, which lives on window under a namespaced key.
    "claude_api": (
        "https://platform.claude.com/settings/billing",
        r"""(() => {
          if (location.hostname !== 'platform.claude.com') return false;
          const key = '__aigaugeClaudeApiVerify';
          const state = window[key];
          if (!state) {
            window[key] = { done: false, ok: false };
            const result = window[key];
            fetch('/api/organizations', { headers: { accept: 'application/json' } })
              .then(response => response.status === 200
                ? response.json().then(body => Array.isArray(body))
                : false)
              .catch(() => false)
              .then(ok => { result.ok = ok === true; result.done = true; });
            return false;
          }
          return state.done === true && state.ok === true;
        })()""",
    ),
}
