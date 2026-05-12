# Typing into the M365 Copilot Lexical composer

The M365 Copilot composer is a [Lexical](https://lexical.dev) rich-text
editor. It does **not** behave like a normal `<input>`/`<textarea>`. Most
browser automation tools fail on it silently. This recipe is the only one
known to work reliably with the `cursor-ide-browser` MCP.

## What does NOT work

- `browser_fill(ref=<composer>, value="...")` — silently no-ops, no event fires.
- `browser_type(ref=<composer>, text="...")` (without `slowly: true`) — sometimes inserts the text but Lexical's keyboard handlers don't run, so the Send button stays disabled.
- Clicking the composer by aria-`ref` from `browser_snapshot` — the click target is often intercepted by an overlay (presence indicator, attachment chrome). The element exists in the DOM tree but is not the actual input surface.
- Using starter prompt cards as a substitute — they work but bypass the typing path entirely; they tell you nothing about whether free-form input is broken.

## The recipe that works

```text
1. browser_take_screenshot()                      # fresh viewport, REQUIRED
2. browser_mouse_click_xy(x=<center_x>, y=<center_y>)
        # Use the textbox center from the screenshot.
        # The composer is the wide rounded rectangle near the bottom of the viewport,
        # roughly y = (viewport_height - 80) and x = viewport_width / 2.
3. browser_type(text="<verbatim prompt>",
                slowly=true,
                clear=true,
                submit=true)
```

Why each flag matters:

- `slowly: true` — types character-by-character with brief pauses between events. This is what makes Lexical's `KEY_DOWN` / `INSERT_TEXT_COMMAND` handlers actually fire and update the editor state. Without it, the textbox shows the characters but the Send button stays disabled.
- `clear: true` — clears any prior content (e.g. a leftover starter-card prompt). Cheap insurance.
- `submit: true` — presses Enter at the end. Equivalent to clicking the Send button. The button is hidden by the Lexical wrapper so we never have to find it.

## Sequencing constraints

- The `browser_take_screenshot` MUST be the immediately previous tool call before `browser_mouse_click_xy`. Any other browser tool call (snapshot, scroll, navigate) invalidates the screenshot's coordinate cache. If you need to inspect the snapshot first, take the screenshot AFTER the snapshot.
- After `browser_type` with `submit: true`, do NOT issue another action for ~1.5 s. Lexical's submit triggers a network request and a DOM rerender; immediate follow-up actions race the rerender and pick up stale refs.

## Verifying the message was sent

After ~2 s, take a fresh `browser_snapshot`. The composer should be empty
(or contain placeholder text). A new `paragraph` node containing the
prompt should appear in the message list above the composer, marked as the
user's message. The bot's "thinking" indicator (animated dots) should
appear directly below it.

## Failure recovery

If the typed text never appears in the composer:

1. Press Escape to dismiss any modal/overlay (`browser_press_key(key="Escape")`).
2. Click on a neutral region of the chat history (e.g. the message list area).
3. Re-take the screenshot and re-target the composer center.
4. Retry the recipe.

If after two retries the message still doesn't go through, surface the
failure to the user with the screenshots — do NOT keep retrying. This is
the "stop after 4 failed attempts" rule from the `cursor-ide-browser`
guidance.
