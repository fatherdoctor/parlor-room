"""The part of the terminal gate that reads the last look: screen hints, the Stop test and the menu keys."""


CLAUDE_MENU_STATUS = {kind: f"Claude has a {kind} open. Your message goes when it is answered."
                      for kind in ("question", "plan")}


def terminal_status(gate, menu, can_send, phase, stop, status, provider, picture_left):
    """Describe the terminal state in the session snapshot."""
    if menu is not None:
        status = CLAUDE_MENU_STATUS[menu] + (" Stop says no and ends the turn." if stop else "")
    elif can_send:
        if gate.get("reason") == "dialog" or (stop and gate.get("question") is True):
            # It blocks nothing: a message still sends, and the question stays open. A question
            # with a Stop to offer is named also when the word of its screen is `busy`.
            status = "A question is open in the terminal."
        elif gate.get("attached") is True:
            status = picture_left
        else:
            status = "Working" if phase == "busy" else "Connected"
    else:
        status = (picture_left if gate.get("attached") is True
                  and gate.get("reason") in ("draft", "busy", "ready") else {
            "terminal_attached": "Terminal attached. Send from there or detach it.",
            "off": "Browser input is off.",
            "draft": "The terminal has a draft.",
            "dialog": "Respond to the dialog in the terminal.",
            "busy": "Working",
            "unknown": "Terminal state is unknown. Send from the terminal.",
            "unavailable": "Terminal unavailable.",
        }.get(gate.get("reason"), status))
        if gate.get("reason") == "unknown" and provider == "gemini":
            status += " " + str(gate.get("detail") or "The reviewed Gemini screen could not be verified.")
    return status


class GateScreen:
    """Methods of `terminal_gate.Gate`, which is the only class that inherits them. They use what `Gate` sets and
    defines: `automatic`, `look`, `pane`, `call`, `pane_condition` and `remaining`. None of them reads the clock."""

    def screen_hints(self):
        markers = list(self.default_modal_markers)
        extra = self.automatic.get("modal_markers")
        if isinstance(extra, (list, tuple)):
            markers.extend(item for item in extra if isinstance(item, str) and item.strip())
        empty_rows = []
        cursor_x = None
        profiles = self.automatic.get("profiles")
        if isinstance(profiles, dict):
            for reviewed in profiles.values():
                composer = reviewed.get("composer") if isinstance(reviewed, dict) else None
                if not isinstance(composer, dict):
                    continue
                group = composer.get("modal_markers")
                if isinstance(group, (list, tuple)):
                    markers.extend(item for item in group if isinstance(item, str) and item.strip())
                rows = composer.get("empty_rows")
                if isinstance(rows, (list, tuple)):
                    empty_rows.extend(item for item in rows if isinstance(item, str) and item.strip())
                if cursor_x is None and type(composer.get("cursor_x")) is int and composer["cursor_x"] >= 0:
                    cursor_x = composer["cursor_x"]
        return tuple(markers), tuple(dict.fromkeys(empty_rows)) or None, cursor_x

    # Import terminal_gate inside methods because it imports GateScreen at startup.
    def classify_screen(self, lines, cursor_x, cursor_y):
        from . import terminal_gate

        markers, empty_rows, prompt_cursor_x = self.screen_hints()
        return terminal_gate.classify_terminal(
            lines, cursor_x, cursor_y,
            modal_markers=markers, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x,
        )

    # Stop

    def open_menu(self):
        """The kind of Claude menu open in the last look (`"question"` or `"plan"`), or None."""
        if self.look is None:
            return None
        from . import terminal_gate

        _, lines, cursor_x, cursor_y, _ = self.look
        return terminal_gate.claude_menu(lines, cursor_x, cursor_y)

    def at_question(self):
        """True when the last look shows a question of Claude Code that Escape answers with no (`on_question`).

        The word of the look is `dialog` or `busy` for these screens, by the words that the classifier knows. All
        pane fields, the cursor too, were equal before and after the capture: `press_stop` names that cursor to
        tmux.
        """
        if self.look is None:
            return False
        from . import terminal_gate

        reason, lines, cursor_x, cursor_y, steady = self.look
        return reason in ("dialog", "busy") and steady is True and terminal_gate.on_question(lines, cursor_x, cursor_y)

    def stop_word(self):
        """None when the last look allows one Escape for the turn at work, else the word of the refusal.

        Escape is allowed on two screens, and on no other one.

        The first: the look says `busy`, with the cursor on an empty prompt row and a rule line under it. `busy`
        is also the word of a pager, a question and an unknown menu, where Escape answers something else.

        The second: a question of Claude Code that `at_question` knows, with the word `dialog` or `busy`. Such a
        question is open only inside a turn, and the turn waits for its answer. Escape there says no: nothing of
        the asked action runs, and the turn ends (the trial with Claude Code 2.1.356 in
        docs/designs/stop-a-turn.md, section 6: 10 of 10). It never says yes. A screen that only looks like such
        a question, and every other menu, refuses as before.

        The page offers Stop by this same test.
        """
        if self.look is None:
            return "unknown"
        from . import terminal_gate

        reason, lines, cursor_x, cursor_y, _ = self.look
        if reason == "ready":
            return "ended"
        if self.at_question():
            return None
        if reason != "busy":
            return reason if reason in ("dialog", "draft") else "unknown"
        _, empty_rows, prompt_cursor_x = self.screen_hints()
        if not terminal_gate.on_empty_prompt(lines, cursor_x, cursor_y, empty_rows=empty_rows, prompt_cursor_x=prompt_cursor_x):
            return "dialog"
        # The rows where `classify_terminal` looks for a dialog. In vim INSERT, Escape changes only the mode.
        band = lines[max(0, cursor_y - 3):]
        if any(badge in row for row in band for badge in terminal_gate.VIM_BADGES):
            return "unknown"
        if any("compacting" in row.casefold() for row in band):
            return "unknown"
        return None

    def guarded_key(self, state, x, y, key, deadline, *, enable=False, rows=None):
        from . import terminal_gate

        condition = self.pane_condition(terminal_gate.CURSOR_FORMAT, f"{state[0]}:{x}:{y}", state[2])
        if rows is not None:
            prompt = terminal_gate.rows_condition(rows, (y,))
            if prompt is None:
                return b"stale"
            condition = f"#{{&&:{condition},{prompt}}}"
        restore = f"select-pane -e -t {self.pane} ; " if enable else ""
        word = {"C-u": "cleared", "Enter": "sent", "C-s": "swapped"}[key]
        return self.call("if-shell", "-F", "-t", self.pane, condition,
                         f"{restore}send-keys -t {self.pane} {key} ; display-message -p {word}",
                         f"{restore}display-message -p stale", timeout=self.remaining(deadline)).strip()

    # The number of one row of a menu

    def pane_size(self):
        """`(columns, rows)` of the pane, or None."""
        from . import terminal_gate

        found = terminal_gate.re.fullmatch(r"([1-9][0-9]{0,4}):([1-9][0-9]{0,4})",
                             self.call("display-message", "-p", "-t", self.pane, terminal_gate.SIZE_FORMAT).decode().strip())
        return (int(found[1]), int(found[2])) if found else None

    # `look` is the look in which the places were counted. Without it that is the last one.

    def menu_condition(self, state, size, places, *, look=None):
        """The condition that the pane, its size, the cursor of the look, the program, the tag and the rows `places`
        of that look are as they were, or None."""
        look = self.look if look is None else look
        if look is None or not look[4]:
            return None
        from . import terminal_gate

        _, rows, x, y, _ = look
        shown = terminal_gate.rows_condition(rows, places)
        if shown is None:
            return None
        pane = self.pane_condition(f"{terminal_gate.CURSOR_FORMAT}:{terminal_gate.SIZE_FORMAT}", f"{state[0]}:{x}:{y}:{size[0]}:{size[1]}", state[2])
        return f"#{{&&:{pane},{shown}}}"

    def menu_stands(self, state, size, places, *, look=None):
        """True when tmux itself finds these rows at their places. It presses nothing. A tmux that does not know the
        search says no."""
        condition = self.menu_condition(state, size, places, look=look)
        return condition is not None and self.call(
            "if-shell", "-F", "-t", self.pane, condition, "display-message -p stands",
            "display-message -p stale").strip() == b"stands"

    def press_number(self, state, size, places, place, number, deadline, *, look=None):
        """Type the one digit `number` as text: `pressed`, `stale` (no key left) or `unclear` (it may have left).

        `place` is the row of the look that starts with this number. The function reads that row itself: a row with
        another number, with "always" or with "Persist", and every text that is not one digit from 1 to 9, gets no key.
        `places` are the rows to compare beside it, and may name it too. One tmux command compares all of them and types
        the digit. No other place types a number, and nothing here does it twice."""
        from . import terminal_gate

        look = self.look if look is None else look
        if look is None or not isinstance(number, str) or not terminal_gate.re.fullmatch("[1-9]", number):
            return "stale"
        rows = look[1]
        row = rows[place] if 0 <= place < len(rows) else ""
        found = terminal_gate.NUMBER_ROW.fullmatch(row)
        if found is None or found[1] != number or any(word in row.casefold() for word in terminal_gate.NEVER_PRESSED):
            return "stale"
        condition = self.menu_condition(state, size, dict.fromkeys((*places, place)), look=look)
        if condition is None:
            return "stale"
        try:
            timeout = self.remaining(deadline)
        except TimeoutError:
            return "stale"
        try:
            result = self.call("if-shell", "-F", "-t", self.pane, condition,
                               f"send-keys -l -t {self.pane} {number} ; display-message -p pressed",
                               "display-message -p stale", timeout=timeout).strip()
        except (OSError, terminal_gate.subprocess.SubprocessError):
            return "unclear"
        return {b"pressed": "pressed", b"stale": "stale"}.get(result, "unclear")
