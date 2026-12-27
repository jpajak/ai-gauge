from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any, Callable
from urllib.parse import urlparse

from PyQt6.QtCore import QObject

from ..models import SnapshotStatus, UsageMetric, UsageSnapshot
from ._common import (
    has_usage_page_signal,
    idle_session_weekly_metrics,
    is_security_verification_page,
    normalize_percent,
    page_text,
)
from ._scrape_runner import ScrapeRunner
from .codex import _parse_reset_text  # reuse the same heuristic parser
from .base import Provider
from .diagnostics import log_page_diagnosis
from .idle import idle_reset_state

CLAUDE_USAGE_URL = "https://claude.ai/settings/usage"
# Claude redirects the direct Usage URL to the app shell. Start at the shell
# and open the visible Usage item in its account menu.
CLAUDE_SCRAPE_URL = "https://claude.ai/new"
_EXPECTED_ROWS = ("session", "weekly_all")
log = logging.getLogger("aigauge.providers.claude")

# Claude's usage dialog renders rows like:
#   "Current session  Resets in 2 hr 59 min  [bar]  64% used"
#   "All models       Resets in 6 hr 29 min  [bar]  30% used"
# We locate each row by its label text, then read the % and reset string.
#
# If Claude lands in the signed-in app shell before the usage dialog has
# hydrated, the extractor asks the scraper to poll again in-page rather than
# failing on sidebar/chat text. It waits for the Session/Weekly rows, not just
# any percent text elsewhere in the shell.
EXTRACTOR_JS = r"""
(() => {
  const ROW_LABEL_GROUPS = [
    ['Current session'],
    // Claude renamed these rows in September 2026. Keep the old labels for
    // accounts that have not received the new usage-dialog rollout yet.
    ['All models', 'This week'],
    ['Fable this week', 'Fable'],
    ['Daily included routine runs']
  ];

  // December 2026: each bar carries a pace marker, "Now: day 4 of 7" on the
  // weekly rows and "Now: 4 hr 50 min of 5 hr" on the session. Left in, it
  // runs on from the reset caption ("Monday 5:00 PM Now: day 4 of 7") and no
  // reset time parses. Where text arrives glued (no child nodes), "day 4 of
  // 7" + "32%" reads as 732%, so the day form's total is the week's 7 days,
  // matched literally: a looser number would swallow the reading's leading
  // digits. The time form ends in a unit, so it cannot.
  const PACE_MARKER = /Now:\s*(?:day\s+\d+\s+of\s+7(?:\s*days?)?|(?:\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m)\s*)+of\s+\d+(?:\.\d+)?\s*(?:hours?|hrs?|h|minutes?|mins?|m))/gi;

  // An element's text with a space wherever one element's text meets the
  // next's. textContent runs them together, so a number in one element fused
  // with the reading in the next ("7" + "32%" = 732%), and captions fused with
  // the words after them ("22% usedLimit resets"). Text nodes of one element
  // still join as they stand, so "48" + "%" from one template stays 48%.
  function spacedText(el) {
    if (!el.childNodes) return el.textContent || '';
    const parts = [];
    let lastParent = null;
    const walk = (node) => {
      for (const child of Array.from(node.childNodes)) {
        if (child.nodeType === 3) {
          if (lastParent !== null && child.parentNode !== lastParent) parts.push(' ');
          parts.push(child.nodeValue || '');
          lastParent = child.parentNode;
        } else if (child.nodeType === 1) {
          walk(child);
        }
      }
    };
    walk(el);
    return parts.join('');
  }

  function norm(el) {
    return spacedText(el).replace(PACE_MARKER, ' ').replace(/\s+/g, ' ').trim();
  }

  // Claude's Usage panel can render inside an open shadow root or same-origin
  // iframe. Walk those roots explicitly because document queries and body text
  // stop at their host elements.
  let cachedQueryRoots = null;

  function queryRoots() {
    if (cachedQueryRoots) return cachedQueryRoots;
    const roots = [document];
    for (let i = 0; i < roots.length; i++) {
      const root = roots[i];
      for (const host of Array.from(root.querySelectorAll('*'))) {
        if (host.shadowRoot) roots.push(host.shadowRoot);
        if (String(host.tagName || '').toUpperCase() === 'IFRAME') {
          try {
            if (host.contentDocument) roots.push(host.contentDocument);
          } catch (_) {}
        }
      }
    }
    cachedQueryRoots = roots;
    return roots;
  }

  function deepQueryAll(selector) {
    const found = [];
    for (const root of queryRoots()) {
      found.push(...Array.from(root.querySelectorAll(selector)));
    }
    return found;
  }

  function deepText() {
    const parts = queryRoots().map(root =>
      root.body ? root.body.textContent || '' : root.textContent || ''
    );
    return parts.join(' ').replace(/\s+/g, ' ').trim();
  }

  // The time in a reset caption, and only the time: "Resets at 1:00 PM",
  // "Resets Monday 5:00 PM", "Resets Dec 21, 5:00 PM", "Resets in 2 hr 59 min".
  // The December 2026 holiday promo put a "2x" badge on the session and weekly
  // rows, and both lost their reset time while the unbadged Fable row kept
  // its own. Words the page adds before or after the caption are left out, and
  // a "reset" with no time straight after it ("a free reset until Jan 3") is
  // passed over.
  const CLOCK = '\\d{1,2}:\\d{2}(?:\\s*[ap]m)?';
  const WEEKDAY = '(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*';
  const MONTH_DAY = '(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\\.?\\s+\\d{1,2}(?:,?\\s+\\d{4})?';
  const COUNTDOWN = '(?:\\d+\\s*(?:days?|hours?|hrs?|minutes?|mins?|seconds?|secs?|[dhms]\\b)\\s*)+';
  const RESET_TIME = new RegExp(
    'Resets\\s+(?:in\\s+)?(' +
      '(?:' + WEEKDAY + ',?\\s+)?' + MONTH_DAY + ',?\\s+(?:at\\s+)?' + CLOCK + '|' +
      WEEKDAY + ',?\\s+(?:at\\s+)?' + CLOCK + '|' +
      '(?:at\\s+)?' + CLOCK + '|' +
      COUNTDOWN +
    ')', 'i');

  function resetTime(text) {
    const match = text.match(RESET_TIME);
    return match ? match[1].trim() : null;
  }

  function lastPercent(text) {
    const matches = Array.from(text.matchAll(/(\d+(?:\.\d+)?)\s*%/g));
    return matches.length ? parseFloat(matches[matches.length - 1][1]) : null;
  }

  // A label only counts when it actually heads a usage row — i.e. it is
  // followed by the reset text or the percentage. Claude's usage page also
  // mentions model names in prose banners ("Fable 5 is still included with
  // your Max plan"), and a container holding such a banner plus a *different*
  // row would otherwise be read as that model's row, reporting the neighbour's
  // percentage. Every occurrence is checked, so a wrapper holding both the
  // banner and the real row still qualifies.
  function labelTailMatches(text, label, predicate) {
    const lower = text.toLowerCase();
    const needle = label.toLowerCase();
    let i = lower.indexOf(needle);
    while (i !== -1) {
      const after = text.slice(i + needle.length).trim();
      if (predicate(after)) return true;
      i = lower.indexOf(needle, i + 1);
    }
    return false;
  }

  function withoutVersion(after) {
    // Absorb a row renamed to "Fable 5". The prose banner starts "Fable 5 is
    // still included…", which does not match any valid row tail below.
    return after.replace(/^\d+(?:\.\d+)?\s+/, '');
  }

  function isIdleRowTail(after) {
    const tail = withoutVersion(after);
    return /^resets?\s+when\b/i.test(tail) ||
      /^starts\s+when\b.*\bmessage\b/i.test(tail) ||
      /^starts\s+with\b.*\b(?:first\s+)?message\b/i.test(tail) ||
      /^you\s+haven['’]t\s+used\b.*\byet\b/i.test(tail);
  }

  function hasUsageValue(after) {
    // The prose between a row label and its value changes fairly often. Treat
    // the percentage as the stable signal instead of enumerating every status
    // sentence (for example "Paused until your week resets"). rowText() below
    // keeps the match inside this row, so a neighbouring percentage cannot
    // make an otherwise unrelated label look valid.
    return /\d+(?:\.\d+)?\s*%(?:\s*(?:used|remaining))?/i.test(after) ||
      /\b(?:used|remaining)\s*:?\s*\d+(?:\.\d+)?\s*%/i.test(after);
  }

  // A usage reading proper: a percentage tied to "used" or "remaining", or
  // (December 2026) "19% of Fable limit". Unlike hasUsageValue this rejects
  // promo copy such as "Up to 30% off", and the row's own cap caption "Up to
  // 50% of your weekly limit". No \b after "used" or "limit": textContent glues
  // the next node on ("22% usedLimit resets").
  function hasUsageReading(after) {
    return /\d+(?:\.\d+)?\s*%\s*(?:used|remaining)/i.test(after) ||
      /\b(?:used|remaining)\s*:?\s*\d+(?:\.\d+)?\s*%/i.test(after) ||
      /\d+(?:\.\d+)?\s*%\s*of\s+fable\s+(?:\d+(?:\.\d+)?\s+)?limit/i.test(after);
  }

  function headsARow(text, label) {
    // The bare "Fable" label also appears in prose (the "Fable reset" credit
    // card, the banner), and the text after it can run on into a promo such as
    // "Up to 30% off". It needs a real usage reading; every other label keeps
    // the lenient bare-percentage rule.
    const needsReading = label.toLowerCase() === 'fable';
    return labelTailMatches(text, label, (after) => {
      const tail = withoutVersion(after);
      // A standalone label or reset caption is not a hydrated row. The value
      // may live in a parent element, which will be considered separately.
      return isIdleRowTail(after) ||
        (needsReading ? hasUsageReading(tail) : hasUsageValue(tail));
    });
  }

  function hasIdleRowCopy(text, label) {
    return labelTailMatches(text, label, isIdleRowTail);
  }

  function isEmbeddedLabel(text, index, label) {
    const lower = label.toLowerCase();
    // "This week" is also part of the distinct "Fable this week" label.
    // Do not let the Fable row stand in for the all-model weekly row.
    if (lower === 'this week') {
      return text.slice(Math.max(0, index - 6), index).toLowerCase() === 'fable ';
    }
    // "Fable" inside the row's own reading ("19% of Fable limit") does not
    // start another row; cutting there would drop the reading from the row.
    if (lower === 'fable') {
      return /^\s*(?:\d+(?:\.\d+)?\s+)?limit/i.test(text.slice(index + label.length));
    }
    return false;
  }

  function nextRowLabel(text, start) {
    const lower = text.toLowerCase();
    let end = text.length;
    for (const group of ROW_LABEL_GROUPS) {
      for (const label of group) {
        let index = lower.indexOf(label.toLowerCase(), start);
        while (index !== -1 && isEmbeddedLabel(text, index, label)) {
          index = lower.indexOf(label.toLowerCase(), index + 1);
        }
        if (index !== -1 && index < end) end = index;
      }
    }
    return end;
  }

  function rowText(text, labels) {
    const lower = text.toLowerCase();
    let best = null;
    for (const label of labels) {
      let index = lower.indexOf(label.toLowerCase());
      while (index !== -1) {
        if (!isEmbeddedLabel(text, index, label)) {
          const afterLabel = index + label.length;
          const candidate = text.slice(index, nextRowLabel(text, afterLabel)).trim();
          if (headsARow(candidate, label) && (!best || candidate.length < best.length)) {
            best = candidate;
          }
        }
        index = lower.indexOf(label.toLowerCase(), index + 1);
      }
    }
    return best;
  }

  function findRowByLabels(labels) {
    const candidates = deepQueryAll('div, section, li, article, [role="row"]');
    let best = null;
    let bestScore = Infinity;
    for (const el of candidates) {
      const t = norm(el);
      const row = rowText(t, labels);
      if (!row) continue;
      let score = row.length;
      // Prefer actual row-ish containers over large sections or page wrappers.
      const rect = el.getBoundingClientRect();
      if (rect.height > 140) score += 5000;
      if (score < bestScore) {
        best = row;
        bestScore = score;
      }
    }
    return best;
  }

  // The shortest match can be a copy of the row holding only its label and
  // reading ("This week 3%"). Take the time from another row-sized element
  // with the same label and the same reading; never from a page wrapper, where
  // the caption could belong to a different limit.
  function resetTimeBeside(labels, percent) {
    for (const el of deepQueryAll('div, section, li, article, [role="row"]')) {
      if (el.getBoundingClientRect().height > 140) continue;
      const row = rowText(norm(el), labels);
      if (!row || lastPercent(row) !== percent) continue;
      const time = resetTime(row);
      if (time) return time;
    }
    return null;
  }

  function readRow(labels) {
    const text = findRowByLabels(labels);
    if (!text) return null;
    const percent = lastPercent(text);
    const idle = labels.some(label => hasIdleRowCopy(text, label));
    const remaining = /remaining/i.test(text);
    const used = /used/i.test(text);
    const resetMatch = text.match(/Resets?\s+(?:in\s+)?(.+?)(?=\s*$|\s+(?:Daily|Weekly|All|Current|Claude|Fable|You)\b|\s*\d+%)/i);
    const pausedMatch = text.match(/\b((?:paused|unavailable|blocked)\b.+?\b(?:resets?|renews?))(?=\s*\d+%|\s*$)/i);
    let resetText = null;
    if (pausedMatch) {
      // A paused sentence can itself contain "resets"; preserve the whole
      // status instead of treating the words after that verb as a countdown.
      resetText = pausedMatch[1].trim();
    } else {
      resetText = resetTime(text) ||
        (idle || percent === null ? null : resetTimeBeside(labels, percent)) ||
        (resetMatch ? resetMatch[1].trim() : null);
    }
    return {
      raw: text.slice(0, 400),
      // The label-specific idle copy is more authoritative than a percentage
      // or "remaining" word inherited from a larger wrapper around other rows.
      percent: idle ? 0 : percent,
      kind: idle ? 'used' : (remaining ? 'remaining' : (used ? 'used' : 'unknown')),
      reset_text: resetText,
    };
  }

  const bodyText = deepText();
  const isLoggedOut =
    (location.hostname === 'claude.ai' &&
      (/^\/(?:login|logout)(?:\/|$)/.test(location.pathname) ||
        /^Sign in\s*[-–—]\s*Claude$/i.test(document.title))) ||
    (!!deepQueryAll('a[href*="/login"]').length &&
      !/Plan usage limits|Your usage/i.test(bodyText));

  const session = readRow(ROW_LABEL_GROUPS[0]);
  const weeklyAll = readRow(ROW_LABEL_GROUPS[1]);
  // Max-plan accounts only. Never gate readiness on this row — Pro/Free
  // accounts have no Fable row and would retry until timeout.
  const weeklyFable = readRow(ROW_LABEL_GROUPS[2]);

  // Claude's empty-usage page can omit "Current session" entirely. Accept
  // this as a zero session only with explicit idle text and a valid 0% weekly
  // row on the usage route. Do not convert partially loaded panels into zeros.
  // textContent joins adjacent elements without spaces: for example,
  // <h2>Your usage</h2><span>Ultra</span> becomes 'Your usageUltra'.
  // Prefer the usage component's semantic marker when present, but retain
  // text matching for legacy layouts that do not expose that marker.
  const usagePageVisible = !!deepQueryAll('[data-usage-bars="usage_page"]').length ||
    /Your usage/i.test(bodyText);
  const emptySession = !session && !!weeklyAll && weeklyAll.percent === 0 &&
    weeklyAll.kind === 'used' && onUsageRoute() && usagePageVisible &&
    /No usage yet\.\s*100%\s+of your weekly limit is available/i.test(bodyText);
  const sessionResult = session || (emptySession ? {
    raw: 'No usage yet', percent: 0, kind: 'used', reset_text: null
  } : null);

  function onUsageRoute() {
    return /\/settings\/usage/.test(location.pathname) ||
      /settings\/usage/i.test(location.hash);
  }

  function attr(el, name) {
    return el && typeof el.getAttribute === 'function' ? (el.getAttribute(name) || '') : '';
  }

  function visible(el) {
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && attr(el, 'aria-hidden') !== 'true';
  }

  function controlLabel(el) {
    return (attr(el, 'aria-label') || attr(el, 'title') || norm(el))
      .replace(/\s+/g, ' ').trim();
  }

  function controls() {
    return deepQueryAll(
      'button, [role="button"], [role="menuitem"], [role="tab"], a[href]'
    ).filter(el => visible(el) && !el.disabled);
  }

  function exactMenuControl(pattern) {
    const matches = controls().filter(el => pattern.test(controlLabel(el)));
    if (matches.length === 1) return matches[0];
    const menuItems = matches.filter(el => attr(el, 'role') === 'menuitem');
    return menuItems.length === 1 ? menuItems[0] : null;
  }

  function activateControl(el) {
    if (!el) return;
    if (typeof el.dispatchEvent !== 'function' ||
        typeof globalThis.MouseEvent !== 'function') {
      if (typeof el.click === 'function') el.click();
      return;
    }
    const rect = el.getBoundingClientRect();
    const init = {
      bubbles: true, cancelable: true, composed: true, view: globalThis,
      button: 0, buttons: 1,
      clientX: rect.left + rect.width / 2,
      clientY: rect.top + rect.height / 2,
    };
    try { el.focus({ preventScroll: true }); } catch (_) {}
    if (typeof globalThis.PointerEvent === 'function') {
      el.dispatchEvent(new globalThis.PointerEvent('pointerdown', Object.assign({}, init, {
        pointerId: 1, pointerType: 'mouse', isPrimary: true,
      })));
    }
    el.dispatchEvent(new globalThis.MouseEvent('mousedown', init));
    if (typeof globalThis.PointerEvent === 'function') {
      el.dispatchEvent(new globalThis.PointerEvent('pointerup', Object.assign({}, init, {
        buttons: 0, pointerId: 1, pointerType: 'mouse', isPrimary: true,
      })));
    }
    el.dispatchEvent(new globalThis.MouseEvent(
      'mouseup', Object.assign({}, init, { buttons: 0 })
    ));
    el.dispatchEvent(new globalThis.MouseEvent(
      'click', Object.assign({}, init, { buttons: 0, detail: 1 })
    ));
  }

  function accountMenuTrigger() {
    const buttons = controls().filter(el => {
      if (!/^(?:BUTTON|A)$/.test(String(el.tagName || '').toUpperCase()) &&
          attr(el, 'role') !== 'button') return false;
      return true;
    });
    const hinted = buttons.filter(el =>
      /(?:account|profile|user[- ]?menu)/i.test(
        [attr(el, 'aria-label'), attr(el, 'title'), attr(el, 'data-testid')].join(' ')
      )
    );
    if (hinted.length === 1) return hinted[0];
    if (hinted.length > 1) return null;

    const lowerLeft = buttons.filter(el => {
      if (attr(el, 'aria-haspopup') !== 'menu') return false;
      const rect = el.getBoundingClientRect();
      const viewportWidth = Number(globalThis.innerWidth) || 1280;
      const viewportHeight = Number(globalThis.innerHeight) || 900;
      return rect.left >= 0 && rect.left < viewportWidth * 0.3 &&
        rect.bottom > viewportHeight * 0.75;
    });
    return lowerLeft.length === 1 ? lowerLeft[0] : null;
  }

  function navigationCounts() {
    const visibleControls = controls();
    const label = (el) => controlLabel(el);
    const countLabels = (pattern) =>
      visibleControls.filter(el => pattern.test(label(el))).length;
    const rowElements = deepQueryAll(
      'div, section, li, article, [role="row"]'
    );
    const weeklyLabelNodes = rowElements.filter(el => /\bthis week\b/i.test(norm(el)));
    const weeklyRowNodes = rowElements.filter(el =>
      !!rowText(norm(el), ROW_LABEL_GROUPS[1])
    ).length;
    const sessionRowNodes = rowElements.filter(el =>
      !!rowText(norm(el), ROW_LABEL_GROUPS[0])
    ).length;
    const roots = queryRoots();
    const openShadowRoots = roots.filter(root => root !== document && !root.body).length;
    const frames = deepQueryAll('iframe');
    const frameBodies = roots
      .filter(root => root !== document && root.body)
      .map(root => root.body.textContent || '');
    const accessibleFrames = frameBodies.filter(text => !!text).length;
    const lowerLeftMenuButtons = visibleControls.filter(el => {
      const rect = el.getBoundingClientRect();
      const viewportWidth = Number(globalThis.innerWidth) || 1280;
      const viewportHeight = Number(globalThis.innerHeight) || 900;
      return attr(el, 'aria-haspopup') === 'menu' &&
        rect.left >= 0 && rect.left < viewportWidth * 0.3 &&
        rect.bottom > viewportHeight * 0.75;
    });
    return {
      controls: visibleControls.length,
      menuitems: visibleControls.filter(el => attr(el, 'role') === 'menuitem').length,
      usage: visibleControls.filter(el => /^Usage(?:\s+\d+(?:\.\d+)?\s*%)?$/i.test(label(el))).length,
      settings: visibleControls.filter(el => /^Settings(?:\s*\([^)]*\))?$/i.test(label(el))).length,
      usage_mentions: countLabels(/\busage\b/i),
      settings_mentions: countLabels(/\bsettings?\b/i),
      billing_mentions: countLabels(/\b(?:billing|subscription)\b/i),
      plan_mentions: countLabels(/\bplan\b/i),
      help_mentions: countLabels(/\b(?:help|support)\b/i),
      dialogs: deepQueryAll('[role="dialog"], [aria-modal="true"]').length,
      usage_markers: deepQueryAll('[data-usage-bars="usage_page"]').length,
      weekly_label_nodes: weeklyLabelNodes.length,
      weekly_percent_nodes: weeklyLabelNodes.filter(el =>
        /\d+(?:\.\d+)?\s*%/.test(norm(el))
      ).length,
      weekly_row_nodes: weeklyRowNodes,
      session_row_nodes: sessionRowNodes,
      open_shadow_roots: openShadowRoots,
      frames: frames.length,
      accessible_frames: accessibleFrames,
      frame_text_chars: frameBodies.reduce((total, text) => total + text.length, 0),
      frame_has_this_week_text: Number(frameBodies.some(text => /\bthis week\b/i.test(text))),
      frame_has_percent_text: Number(frameBodies.some(text => /\d+(?:\.\d+)?\s*%/.test(text))),
      has_this_week_text: Number(/\bthis week\b/i.test(bodyText)),
      has_current_session_text: Number(/\bcurrent session\b/i.test(bodyText)),
      account_hints: visibleControls.filter(el =>
        /(?:account|profile|user[- ]?menu)/i.test(
          [attr(el, 'aria-label'), attr(el, 'title'), attr(el, 'data-testid')].join(' ')
        )
      ).length,
      lower_left_menu_buttons: lowerLeftMenuButtons.length,
    };
  }

  const navigation = navigationCounts();

  function ensureUsageRoute() {
    if (onUsageRoute() || (session && weeklyAll)) return null;
    if (location.hostname !== 'claude.ai') return null;
    if (/Plan usage limits|Your usage/i.test(bodyText) && /Current session/i.test(bodyText)) return null;

    const usage = exactMenuControl(/\bUsage\b/i);
    if (usage && !globalThis.__aigaugeClaudeUsageClicked) {
      globalThis.__aigaugeClaudeUsageClicked = true;
      activateControl(usage);
      return 'opened usage dialog';
    }

    if (globalThis.__aigaugeClaudeMenuOpened) {
      const settings = exactMenuControl(/\bSettings?\b/i);
      if (settings && !globalThis.__aigaugeClaudeSettingsClicked) {
        globalThis.__aigaugeClaudeSettingsClicked = true;
        activateControl(settings);
        return 'opened settings';
      }
      return null;
    }

    const trigger = accountMenuTrigger();
    if (!trigger) return null;
    globalThis.__aigaugeClaudeMenuOpened = true;
    activateControl(trigger);
    return 'opened account menu';
  }

  const routeReason = !isLoggedOut ? ensureUsageRoute() : null;
  if (routeReason) {
    return {
      __retry_after_ms: 1200,
      __retry_reason: routeReason,
      logged_out: false,
      session: null,
      weekly_all: null,
      weekly_fable: null,
      url: location.href,
      title: document.title,
      body_text: bodyText.slice(0, 8000),
      navigation,
    };
  }

  // The current Claude UI opens usage as a shell/dialog route. Percent text
  // elsewhere in the shell is not enough. Newer plans can omit Current session,
  // so a valid weekly row plus a confirmed Usage panel is ready on its own.
  const usagePanelSignals = /Plan usage limits|Your usage|Current session|All models|This week/i.test(bodyText);
  const idleUsagePanel = /Plan usage limits|Your usage/i.test(bodyText) &&
    /Current session/i.test(bodyText) &&
    /All models|This week/i.test(bodyText) &&
    !/%/.test(bodyText);
  const requiredRowsReady = !!weeklyAll && (
    !!sessionResult || (onUsageRoute() && usagePageVisible)
  );
  if (!isLoggedOut && (onUsageRoute() || usagePanelSignals) && !requiredRowsReady && !idleUsagePanel) {
    return {
      __retry_after_ms: 1200,
      __retry_reason: 'usage dialog not ready',
      logged_out: false,
      session: null,
      weekly_all: null,
      weekly_fable: null,
      url: location.href,
      title: document.title,
      body_text: bodyText.slice(0, 8000),
      navigation,
    };
  }

  // Claude now hides the Fable row inside a collapsed "This week" disclosure;
  // while collapsed the row is not in the DOM. Expand it once and let the
  // scraper rerun us in this same document (the flag survives between reruns,
  // and a second click would collapse it again). Never wait on the row beyond
  // that one expand: Pro accounts have no Fable row at all.
  if (!isLoggedOut && onUsageRoute() && requiredRowsReady && !weeklyFable) {
    const toggle = document.querySelector('button[data-testid="pace-week-toggle"]') ||
      deepQueryAll('button[data-testid="pace-week-toggle"]').find(
        b => typeof b.getAttribute === 'function' &&
          b.getAttribute('data-testid') === 'pace-week-toggle'
      ) ||
      deepQueryAll('button[aria-expanded="false"]').find(
        b => typeof b.getAttribute === 'function' && /^This week\W*$/i.test(norm(b))
      );
    if (toggle && typeof toggle.getAttribute === 'function' &&
        toggle.getAttribute('aria-expanded') === 'false' &&
        !globalThis.__aigaugeWeekToggleClicked) {
      globalThis.__aigaugeWeekToggleClicked = true;
      toggle.click();
      return {
        __retry_after_ms: 600,
        __retry_reason: 'expanded weekly breakdown',
        logged_out: false,
        session: null,
        weekly_all: null,
        weekly_fable: null,
        url: location.href,
        title: document.title,
        body_text: bodyText.slice(0, 8000),
      navigation,
      };
    }
  }

  return {
    logged_out: isLoggedOut,
    session: sessionResult,
    weekly_all: weeklyAll,
    weekly_fable: weeklyFable,
    url: location.href,
    title: document.title,
    body_text: bodyText.slice(0, 8000),
    navigation,
  };
})();
"""


# Rows already reported as having no readable reset time, digits removed, so a
# page change is logged once and not on every refresh.
_unread_resets_logged: dict[tuple[str, str], str] = {}


def _log_unread_reset(account_id: str, key: str, card: dict[str, Any]) -> None:
    """Keep the text of a used row whose reset time could not be read."""
    raw = str(card.get("raw"))
    shape = re.sub(r"\d+", "#", raw)
    if _unread_resets_logged.get((account_id, key)) == shape:
        return
    _unread_resets_logged[(account_id, key)] = shape
    log.warning(
        "claude row without a reset time provider=%s key=%s reset_text=%r raw=%r",
        account_id,
        key,
        card.get("reset_text"),
        raw,
    )


def _is_claude_usage_url(url: str) -> bool:
    parsed = urlparse(url)
    if parsed.netloc and parsed.netloc != "claude.ai":
        return False
    return (
        parsed.path in ("/new", "/settings/usage")
        or "settings/usage" in parsed.fragment
    )


def _looks_like_empty_signed_in_usage(payload: dict[str, Any]) -> bool:
    # Snapshot.raw is persisted and may be used to rebuild metrics after a
    # setting changes. Keep this derived bit so an intentionally empty page
    # remains distinguishable after its page text has been discarded.
    if payload.get("empty_usage_confirmed") is True:
        return True
    if not _is_claude_usage_url(str(payload.get("url") or "")):
        return False
    title = str(payload.get("title") or "").strip()
    if re.search(r"(?:^|[-–—]\s*)Claude$", title, re.IGNORECASE) is None:
        return False
    body = str(payload.get("body_text") or "").lower()
    # Require positive evidence the usage panel actually rendered. Without
    # this, a partially-loaded page (sidebar only, main pane still fetching)
    # gets misclassified as idle and shown as 0/0.
    if "plan usage limits" not in body and "your usage" not in body:
        return False
    # If percent text is on the page but the row extractor missed it, that's
    # a layout change — not idle.
    if "%" in body:
        return False
    # A visible heading can arrive before either usage row hydrates. Require
    # the explicit copy Claude uses for a genuinely unused limit before
    # synthesizing zero rows from this fallback.
    if re.search(
        r"resets\s+when\s+you\s+next\s+use\s+this\s+limit|"
        r"starts\s+(?:when|with)\b|you\s+haven['’]t\s+used\b.*\byet\b",
        body,
        re.IGNORECASE,
    ) is None:
        return False
    return True


def _snapshot_raw(payload: dict[str, Any]) -> dict[str, Any]:
    """Keep the small extractor result; never persist full Claude page text."""
    raw = {key: value for key, value in payload.items() if key != "body_text"}
    raw["empty_usage_confirmed"] = _looks_like_empty_signed_in_usage(payload)
    return raw


def _is_logged_out_payload(payload: dict[str, Any]) -> bool:
    url = str(payload.get("url") or "").lower()
    return bool(payload.get("logged_out")) or "/logout" in url or "/login" in url


def _is_load_failed_payload(payload: dict[str, Any]) -> bool:
    if has_usage_page_signal(payload):
        return False
    text = page_text(payload)
    return (
        "can't reach claude" in text
        or "check your connection" in text
        or ("try again" in text and "claude" in text)
    )


def _build_snapshot(
    payload: dict[str, Any],
    *,
    account_id: str = "claude",
    show_fable: bool = False,
) -> UsageSnapshot:
    if _is_logged_out_payload(payload):
        log_page_diagnosis(
            log,
            provider=account_id,
            classification="logged_out",
            payload=payload,
            expected_rows=_EXPECTED_ROWS,
        )
        return UsageSnapshot(
            provider=account_id,
            status=SnapshotStatus.AUTH_REQUIRED,
            error="Not signed in to Claude.",
            raw=_snapshot_raw(payload),
        )
    if _is_load_failed_payload(payload):
        log_page_diagnosis(
            log,
            provider=account_id,
            classification="load_failed",
            payload=payload,
            expected_rows=_EXPECTED_ROWS,
            level=logging.WARNING,
        )
        return UsageSnapshot(
            provider=account_id,
            status=SnapshotStatus.ERROR,
            error="Claude page load failed. Check your connection and try again.",
            raw=_snapshot_raw(payload),
        )
    if is_security_verification_page(payload):
        log_page_diagnosis(
            log,
            provider=account_id,
            classification="security_verification",
            payload=payload,
            expected_rows=_EXPECTED_ROWS,
        )
        return UsageSnapshot(
            provider=account_id,
            status=SnapshotStatus.AUTH_REQUIRED,
            error="Claude security verification required. Click Connect and complete the browser check.",
            raw=_snapshot_raw(payload),
        )

    rows = (
        ("session", "Session", timedelta(hours=5)),
        ("weekly_all", "Weekly", timedelta(days=7)),
    )
    # Max plans expose a separate weekly Fable limit. Other plans have no such
    # row, and the loop below skips missing cards, so an enabled toggle on a
    # Pro account is a no-op rather than an error.
    if show_fable:
        rows += (("weekly_fable", "Fable", timedelta(days=7)),)
    metrics: list[UsageMetric] = []
    for key, label, reset_window in rows:
        card = payload.get(key)
        if not card:
            continue
        percent = normalize_percent(card.get("percent"), card.get("kind", ""))
        if percent is None:
            continue
        if percent > 100:
            # Most likely the page changed and a nearby number was read into
            # the reading (December 2026: 32% read as 732%). Keep the row's
            # text in the log so the next such change can be diagnosed.
            log.warning(
                "claude row over 100%% key=%s percent=%s raw=%r",
                key,
                percent,
                card.get("raw"),
            )
        resets_at = _parse_reset_text(card.get("reset_text"))
        if resets_at is None and 0 < percent <= 100 and card.get("raw"):
            _log_unread_reset(account_id, key, card)
        resets_at, reset_label, idle_note = idle_reset_state(
            percent=percent,
            resets_at=resets_at,
            window=reset_window,
        )
        metrics.append(
            UsageMetric(
                label=label,
                percent_used=percent,
                resets_at=resets_at,
                reset_label=reset_label,
                note=idle_note or card.get("reset_text"),
                window=reset_window,
            )
        )

    if not metrics:
        if _looks_like_empty_signed_in_usage(payload):
            log_page_diagnosis(
                log,
                provider=account_id,
                classification="empty_signed_in_usage",
                payload=payload,
                expected_rows=_EXPECTED_ROWS,
            )
            metrics = idle_session_weekly_metrics()
        else:
            log_page_diagnosis(
                log,
                provider=account_id,
                classification="layout_changed",
                payload=payload,
                expected_rows=_EXPECTED_ROWS,
                level=logging.WARNING,
            )
            return UsageSnapshot(
                provider=account_id,
                status=SnapshotStatus.ERROR,
                error="Could not read usage from page (layout may have changed).",
                raw=_snapshot_raw(payload),
            )

    return UsageSnapshot(
        provider=account_id,
        status=SnapshotStatus.OK,
        metrics=metrics,
        raw=_snapshot_raw(payload),
    )


class ClaudeProvider(Provider):
    name = "claude"
    display_name = "Claude"

    def __init__(
        self,
        parent: QObject | None = None,
        account_id: str = "claude",
        show_fable: bool = False,
    ):
        self._parent = parent
        self._account_id = account_id
        self._show_fable = show_fable
        self._runner: ScrapeRunner | None = None  # held to prevent GC

    def refresh(self, on_done: Callable[[UsageSnapshot], None]) -> None:
        def _build(payload: dict[str, Any]) -> UsageSnapshot:
            return _build_snapshot(
                payload,
                account_id=self._account_id,
                show_fable=self._show_fable,
            )

        self._runner = ScrapeRunner(
            account_id=self._account_id,
            url=CLAUDE_SCRAPE_URL,
            extractor_js=EXTRACTOR_JS,
            build=_build,
            log=log,
            wait_ms=7000,
            transport_max_attempts=2,
            build_max_attempts=2,
            parent=self._parent,
        )
        self._runner.run(on_done)
