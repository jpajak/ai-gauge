# Last good values after a restart

**Status:** plan only, nothing built (written 2026-11-27).

**Trigger to build:** John's call. The case for building now: the natural
reaction to a row of errors is to restart the app, and that restart is what
turns "old numbers, marked stale" into "no numbers at all". The app also
starts at sign-in, when the PC is at its busiest.

**Size:** three commits (the store, the wiring, the age on screen).

## Problem

On 2026-11-27 the PC ran with all 24 logical CPUs at 100% (a Playwright e2e
run in another project, on top of a VirtualBox VM and three stuck `claude.exe`
processes). The embedded browser could not finish loading a usage page inside
the scraper's 25 s limit, so from 21:47 EST every Claude, Claude API and Codex
scrape ended as `timeout` or `page failed to load`. Network, sign-ins and
cookies were all fine: the same sites answered in under 0.8 s from outside the
app, and OpenRouter (a plain API call) kept working.

The app handles that case already. An error that arrives with no metrics
inherits the previous snapshot's metrics, the tile says `error · stale`, and a
recovery refresh runs one minute later. By the code, that is what the widget
showed from 21:48 to 21:52.

Then the app was restarted in the middle of the spell:

| Time (EST) | Log |
|---|---|
| 21:52:23 | `qt aboutToQuit uptime_s=304882` |
| 21:54:38 | `ai-gauge 0.8.7 starting` |
| 21:55:32 | `scrape fail provider=claude ... error=timeout` |
| 21:55:59 | `scrape fail provider=claude_api ... error=page failed to load` |
| 21:56:24 | `scrape fail provider=codex ... error=timeout` |

The last good values live only in memory, so the restart dropped them. The
first cycle after the start failed, there was nothing to inherit, and the
widget showed three bare rows: `error · timeout`, `error · load failed`,
`error · timeout`. The numbers from 21:42, fourteen minutes old and still
right, were gone until the PC calmed down.

Two smaller gaps sit next to it:

- **No age on stale values.** The merged snapshot keeps the error's
  `fetched_at`, so nothing on screen says how old the numbers under
  `error · stale` are.
- **Stale values outlive their reset.** Metrics are carried from error to
  error with no limit, so a session bar can stay at its old value after the
  session window has reset.

## Current wiring

- `src/aigauge/app.py:189-206` `_preserve_error_metrics`: an `ERROR` snapshot
  with no metrics and no `config_error` takes the metrics of the previous
  snapshot when that one was `OK` or `ERROR` and had metrics. It keeps the
  error's own `fetched_at`.
- `src/aigauge/app.py:247` `self._snapshots` starts as an empty dict. Nothing
  loads it from disk.
- `src/aigauge/app.py:345` the first refresh runs 500 ms after start.
- `src/aigauge/app.py:624-641` `_on_snapshot`: replaces a snapshot for a
  cleared session with `AUTH_REQUIRED`, calls `_preserve_error_metrics` with
  `self._snapshots.get(provider)`, then stores the result.
- `src/aigauge/app.py:548-555` and `:83`: an error that still has metrics
  brings the next refresh forward to one minute.
- `src/aigauge/app.py:642-643` and `:359-362`: `mcp-usage.json` is written only
  when MCP is enabled and is deleted on quit, on purpose, so the MCP guard
  never reads numbers from an app that is not running.
- `src/aigauge/usage_cache.py:39-104` the MCP projection and its atomic write
  (own temporary file, `os.replace`, retry on `PermissionError`).
- `src/aigauge/history.py:69-75` and `:160-189`: `current.json` holds one
  `PeriodRecord` per `provider::label` with `peak_pct`, `resets_at`,
  `started_at` and `last_seen_at`. It is a peak tracker, not the last reading.
- `src/aigauge/models.py:13-40` `UsageMetric` and `UsageSnapshot`.
- `src/aigauge/widget.py:1286-1300` an `ERROR` tile shows `error · stale` when
  the snapshot has metrics, otherwise `_short_error_reason`
  (`src/aigauge/widget.py:357-381`). The tooltip carries the real reason.
- `src/aigauge/webview/scraper.py:95-96` scrape limit 25 s, one attempt by
  default; the Claude provider asks for two (`src/aigauge/providers/claude.py:520-521`).

## Recommended approach

Keep each account's last good snapshot in a small file, and let the first
error after a start inherit from it exactly as a later error inherits from
memory.

### 1. A last-good store (commit 1)

New module `src/aigauge/last_good.py`, file `last-good.json` in the app data
folder.

- `save(provider, snapshot)`: called for every `OK` snapshot that has metrics.
  Writes `schema_version`, and per account `fetched_at` plus the metric fields
  the tile needs: `label`, `percent_used`, `resets_at`, `reset_label`, `note`,
  `window` (seconds), `tag`, `guard_eligible`, `in_header`. Never `raw`: it can
  hold page text.
- `load(known_accounts)`: returns `dict[str, UsageSnapshot]` with status `OK`.
  Drops accounts that are no longer configured, any metric whose `resets_at`
  has passed, and any snapshot older than 24 hours. A missing, oversized or
  unreadable file gives an empty dict and one log line.
- `forget(provider)`: removes one account's entry.
- Reuse the atomic write from `usage_cache.py:76-104`. Move it to a shared
  helper rather than copying it.

### 2. Wiring (commit 2)

- `App.__init__`: `self._last_good = last_good.load(...)` next to
  `self._snapshots` (`app.py:247`). It is a separate dict. `self._snapshots`
  stays empty until a real snapshot arrives.
- `_on_snapshot` (`app.py:637-640`): pass
  `self._snapshots.get(p) or self._last_good.get(p)` as `previous`.
- After the merge: on `OK` with metrics, update `self._last_good[p]` and save.
  On `AUTH_REQUIRED`, on a `config_error`, when a session is cleared and when
  an account is removed, forget the entry. That mirrors what memory does today
  (`app.py:202` does not inherit from `AUTH_REQUIRED`), so a signed-out
  account's numbers cannot come back after a restart.
- `_preserve_error_metrics`: skip inherited metrics whose `resets_at` has
  passed. This closes the "outlive their reset" gap for the in-memory path in
  the same place.

### 3. Age on screen (commit 3)

- Add `stale_since: datetime | None = None` to `UsageSnapshot`.
  `_preserve_error_metrics` sets it to the previous snapshot's `stale_since`,
  or its `fetched_at` when the previous one was `OK`.
- Widget: `error · stale 14m` on the tile, and "Last successful values are
  from 21:42" in the tooltip (`widget.py:1286-1300`). The summary strings at
  `widget.py:2404-2410` and `:2500-2516` stay as they are.
- Changelog entry (use the `changelog-style` skill).

## Alternatives considered

- **Seed `self._snapshots` from the file.** Rejected. `_snapshots` feeds the
  MCP cache, history, the ratio tracker and reset scheduling, and each would
  take a reading from before the restart as a fresh `OK` one. A separate dict
  that only `_preserve_error_metrics` reads touches none of them.
- **Rebuild from `current.json`.** Rejected. It stores the peak of a period,
  not the last reading, and has no balances, notes, tags or header metrics.
- **Keep `mcp-usage.json` across a quit and read it back.** Rejected. Deleting
  it on quit is what stops the MCP guard from trusting a dead app, it exists
  only when MCP is on, and it lacks the display fields.
- **A longer scrape limit or more attempts.** Rejected as the fix. Pages stood
  at 21 to 31% after 25 s with every core busy, so the limit would have to grow
  several times over, and a cycle is serial: three failing accounts already
  take about two minutes. It also does nothing for the restart.
- **Detect a starved PC and say "PC busy".** Not in this plan. It names the
  cause but restores no numbers. Worth a look only if these spells keep
  happening after the stuck processes are gone.
- **Leave it.** A restart during a bad spell showed up once in the eight days
  of logs on hand (two starts, one of them failing). Cheap to live with, but it
  fails at the moment the gauge is being looked at.

## Risks

- **Old numbers read as current.** The 24 hour cap, the reset filter and the
  age on the tile are the guards. Without commit 3 the first two still hold.
- **`reset_label` is text made at scrape time.** If a provider writes a
  relative phrase there ("resets in 3 hr"), it goes stale with the values.
  Not checked per provider. Check `providers/claude.py:450` and
  `providers/codex.py:456` before building; if relative, drop `reset_label` on
  load and let the widget format from `resets_at`.
- **Tiles that draw from `raw`.** Copilot and OpenRouter re-render from
  `cached.raw` (`app.py:1352-1368`). Those paths read `self._snapshots` and
  require `OK`, so the store does not reach them, but a restored tile for such
  a provider may show less than a live one. Confirm in the widget tests.
- **A write on every good snapshot.** A few hundred bytes per account every
  refresh. The atomic write already copes with a reader holding the file.
- **Account ids.** Entries are keyed by account id (`opencode_go-<8 hex>`);
  pruning unknown ids on load covers removed and renamed accounts.

## Test strategy

Run with `.venv\Scripts\python.exe` and `QT_QPA_PLATFORM=offscreen`.

- `tests/test_last_good.py` (new): save then load round-trips every metric
  field including `window` and `in_header`; a metric past its `resets_at` is
  dropped; a snapshot older than 24 hours is dropped; an unknown account is
  dropped; a corrupt file, an oversized file and an unknown `schema_version`
  each give an empty dict; `raw` never reaches the file.
- `tests/test_app.py`, beside the existing case at `:690-706`:
  - an `ERROR` first snapshot with a stored last-good entry comes out with
    that entry's metrics and its `stale_since`;
  - `self._snapshots` is empty after start even when the file has entries;
  - `AUTH_REQUIRED`, `config_error`, a cleared session and a removed account
    each forget the entry;
  - an inherited metric past its reset is not carried.
- `tests/test_widget.py`: the stale tile shows the age; a bare error with no
  metrics is unchanged.
- `tests/test_mcp_server.py`: after a start with a stored entry and no refresh
  yet, the MCP cache has no account entry for it.
- By hand: note the numbers, quit, unplug the network, start. Each scraped
  tile should show `error · stale` with the noted numbers and their age.
  Plug back in: the next refresh clears it.

## Checklist

- [ ] Check `reset_label` per provider (see Risks)
- [ ] `last_good.py` and shared atomic write, with tests
- [ ] Wire load, save and forget into `App`; reset filter in
      `_preserve_error_metrics`
- [ ] `stale_since`, tile text and tooltip
- [ ] Changelog entry
- [ ] Hand check with the network unplugged
