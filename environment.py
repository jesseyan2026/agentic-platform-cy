from __future__ import annotations
import copy
from schemas import InitStateItem, Observation


class MockEnvironment:
    def __init__(self):
        self.emails: dict = {}
        self.sheets: dict = {}
        self._snapshots: dict[str, dict] = {}
        self._knowledge: list[str] = []
        self._init_state: dict = {}

    def init_from_spec(self, init_state_items: list[InitStateItem], knowledge: list[str] | None = None):
        for item in init_state_items:
            if item.type == "inbox":
                for eid, edata in item.data.items():
                    self.emails[eid] = copy.deepcopy(edata)
            elif item.type == "sheets":
                for fname, tabs in item.data.items():
                    self.sheets[fname] = copy.deepcopy(tabs)
        self._knowledge = knowledge or []
        self._init_state = self._capture()

    def snapshot(self, checkpoint_id: str) -> dict:
        state = self._capture()
        self._snapshots[checkpoint_id] = copy.deepcopy(state)
        return state

    def restore(self, checkpoint_id: str):
        state = self._snapshots.get(checkpoint_id)
        if state is None:
            raise ValueError(f"Checkpoint {checkpoint_id} not found")
        self.emails = copy.deepcopy(state["emails"])
        self.sheets = copy.deepcopy(state["sheets"])

    def get_init_state(self) -> dict:
        return copy.deepcopy(self._init_state)

    def get_current_state(self) -> dict:
        return self._capture()

    def get_state_diff(self) -> dict:
        cur = self._capture()
        diff = {"emails": {}, "sheets": {}}
        for eid in set(list(cur["emails"].keys()) + list(self._init_state["emails"].keys())):
            c = cur["emails"].get(eid)
            p = self._init_state["emails"].get(eid)
            if c != p:
                diff["emails"][eid] = {"before": p, "after": c}
        for fname in set(list(cur["sheets"].keys()) + list(self._init_state["sheets"].keys())):
            for tab in set(
                list(cur["sheets"].get(fname, {}).keys())
                + list(self._init_state["sheets"].get(fname, {}).keys())
            ):
                c = cur["sheets"].get(fname, {}).get(tab, {})
                p = self._init_state["sheets"].get(fname, {}).get(tab, {})
                if c != p:
                    diff["sheets"].setdefault(fname, {})[tab] = {"before": p, "after": c}
        return diff

    # ── Tools ────────────────────────────────────────────────

    def gmail_list(self) -> dict:
        return {
            "emails": [
                {
                    "id": eid,
                    "from": e.get("from", ""),
                    "subject": e.get("subject", ""),
                    "read": e.get("read", False),
                }
                for eid, e in self.emails.items()
            ]
        }

    def gmail_read(self, msg_id: str) -> dict:
        email = self.emails.get(msg_id)
        if not email:
            return {"error": f"Email {msg_id} not found"}
        email["read"] = True
        return {
            "from": email.get("from", ""),
            "subject": email.get("subject", ""),
            "body": email.get("body", ""),
            "date": email.get("date", ""),
        }

    def sheets_list(self, filename: str) -> dict:
        if filename not in self.sheets:
            return {"error": f"File {filename} not found"}
        return {"tabs": list(self.sheets[filename].keys())}

    def sheets_read_cell(self, filename: str, tab: str, cell: str) -> dict:
        try:
            cell_data = self.sheets[filename][tab].get(cell, {"value": None, "format": {}})
            return {"cell": cell, "value": cell_data.get("value"), "format": cell_data.get("format", {})}
        except KeyError:
            return {"cell": cell, "value": None, "format": {}}

    def sheets_write_cell(self, filename: str, tab: str, cell: str, value) -> dict:
        if filename not in self.sheets:
            return {"error": f"File {filename} not found"}
        if tab not in self.sheets[filename]:
            return {"error": f"Tab {tab} not found in {filename}"}
        self.sheets[filename][tab].setdefault(cell, {"format": {}})
        self.sheets[filename][tab][cell]["value"] = value
        return {"cell": cell, "value": value, "status": "OK"}

    def sheets_set_format(self, filename: str, tab: str, cell: str, fmt: dict) -> dict:
        if filename not in self.sheets:
            return {"error": f"File {filename} not found"}
        if tab not in self.sheets[filename]:
            return {"error": f"Tab {tab} not found in {filename}"}
        self.sheets[filename][tab].setdefault(cell, {"value": None})
        self.sheets[filename][tab][cell]["format"] = fmt
        return {"cell": cell, "format": fmt, "status": "OK"}

    def sheets_read_range(self, filename: str, tab: str) -> dict:
        if filename not in self.sheets:
            return {"error": f"File {filename} not found"}
        if tab not in self.sheets[filename]:
            return {"error": f"Tab {tab} not found in {filename}"}
        return {"cells": self.sheets[filename][tab]}

    def env_inspect(self) -> dict:
        return {"emails": copy.deepcopy(self.emails), "sheets": copy.deepcopy(self.sheets)}

    def knowledge_query(self, question: str) -> dict:
        return {"question": question, "knowledge": self._knowledge}

    # ── Dispatcher ───────────────────────────────────────────

    def execute_tool(self, tool_name: str, params: dict) -> dict:
        dispatch = {
            "gmail.list": lambda: self.gmail_list(),
            "gmail.read": lambda: self.gmail_read(params.get("msg_id", "")),
            "sheets.list": lambda: self.sheets_list(params.get("filename", "")),
            "sheets.read_cell": lambda: self.sheets_read_cell(
                params.get("filename", ""), params.get("tab", ""), params.get("cell", "")
            ),
            "sheets.write_cell": lambda: self.sheets_write_cell(
                params.get("filename", ""), params.get("tab", ""), params.get("cell", ""), params.get("value")
            ),
            "sheets.set_format": lambda: self.sheets_set_format(
                params.get("filename", ""), params.get("tab", ""), params.get("cell", ""), params.get("format", {})
            ),
            "sheets.read_range": lambda: self.sheets_read_range(
                params.get("filename", ""), params.get("tab", "")
            ),
            "env.inspect": lambda: self.env_inspect(),
            "knowledge.query": lambda: self.knowledge_query(params.get("question", "")),
        }
        handler = dispatch.get(tool_name)
        if handler:
            return handler()
        return {"error": f"Unknown tool: {tool_name}"}

    # ── Helpers ──────────────────────────────────────────────

    def _capture(self) -> dict:
        return {"emails": copy.deepcopy(self.emails), "sheets": copy.deepcopy(self.sheets)}

    def make_observation(self, tool_name: str, result: dict) -> Observation:
        structured = result
        visual = self._render_visual(tool_name, result)
        return Observation(structured=structured, visual=visual)

    def _render_visual(self, tool_name: str, result: dict) -> str:
        if "error" in result:
            return f"[错误] {result['error']}"
        if tool_name.startswith("gmail."):
            if tool_name == "gmail.list":
                lines = ["收件箱:"]
                for e in result.get("emails", []):
                    marker = "  " if e["read"] else "[未读]"
                    lines.append(f"  {marker} {e['id']}: {e['subject']} (来自: {e['from']})")
                return "\n".join(lines)
            if tool_name == "gmail.read":
                return f"来自: {result.get('from','')}\n主题: {result.get('subject','')}\n\n{result.get('body','')}"
        if tool_name.startswith("sheets."):
            if tool_name == "sheets.read_range":
                return self._render_sheet_table(result.get("cells", {}))
            if tool_name == "sheets.read_cell":
                return f"单元格 {result.get('cell','')}: 值={result.get('value')}, 格式={result.get('format',{})}"
            if tool_name == "sheets.write_cell":
                return f"单元格 {result.get('cell','')}: 写入成功 (值={result.get('value')})"
            if tool_name == "sheets.set_format":
                return f"单元格 {result.get('cell','')}: 格式设置成功"
            if tool_name == "sheets.list":
                return f"工作表标签页: {', '.join(result.get('tabs', []))}"
        if tool_name == "env.inspect":
            parts = []
            for fname, tabs in result.get("sheets", {}).items():
                for tab, cells in tabs.items():
                    parts.append(f"--- {fname} / {tab} ---")
                    parts.append(self._render_sheet_table(cells))
            return "\n\n".join(parts)
        if tool_name == "knowledge.query":
            knowledge = result.get("knowledge", [])
            if knowledge:
                return "领域知识:\n" + "\n".join(f"  - {k}" for k in knowledge)
            return "无可用领域知识。"
        return str(result)

    def _render_sheet_table(self, cells: dict) -> str:
        if not cells:
            return "(空)"
        refs = sorted(cells.keys(), key=_cell_sort_key)
        if not refs:
            return "(空)"
        max_col = max(_cell_col(r) for r in refs)
        max_row = max(_cell_row(r) for r in refs)
        lines = []
        for row in range(1, max_row + 1):
            vals = []
            for col_idx in range(max_col):
                col_letter = chr(ord("A") + col_idx)
                ref = f"{col_letter}{row}"
                cell = cells.get(ref, {})
                v = cell.get("value", "") if isinstance(cell, dict) else cell
                fmt = cell.get("format", {}) if isinstance(cell, dict) else {}
                bg = fmt.get("bg_color", "")
                s = str(v) if v is not None else ""
                if bg == "#FFFF00":
                    s = f"[标黄]{s}"
                vals.append(s)
            lines.append(" | ".join(vals))
        return "\n".join(lines)


def _cell_col(ref: str) -> int:
    col = 0
    for c in ref:
        if c.isalpha():
            col = col * 26 + (ord(c.upper()) - ord("A") + 1)
        else:
            break
    return col


def _cell_row(ref: str) -> int:
    num = ""
    for c in ref:
        if c.isdigit():
            num += c
    return int(num) if num else 0


def _cell_sort_key(ref: str) -> tuple:
    return (_cell_row(ref), _cell_col(ref))
