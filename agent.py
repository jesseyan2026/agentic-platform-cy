from __future__ import annotations
import asyncio
import json
import uuid
from typing import Callable, Awaitable, Optional

import config
from schemas import (
    TaskConfig, StepRecord, Action, Observation, ReflectResult,
    Trajectory, Branch, WSMessage,
)
from environment import MockEnvironment


HIGH_RISK_TOOLS = {"sheets.write_cell", "sheets.set_format"}

TOOL_DEFINITIONS = [
    {"name": "gmail.list", "desc": "List emails in inbox", "params": {}},
    {"name": "gmail.read", "desc": "Read an email", "params": {"msg_id": "string"}},
    {"name": "sheets.list", "desc": "List sheet tabs", "params": {"filename": "string"}},
    {"name": "sheets.read_cell", "desc": "Read a cell", "params": {"filename": "string", "tab": "string", "cell": "string"}},
    {"name": "sheets.write_cell", "desc": "Write a cell value", "params": {"filename": "string", "tab": "string", "cell": "string", "value": "any"}},
    {"name": "sheets.set_format", "desc": "Set cell format", "params": {"filename": "string", "tab": "string", "cell": "string", "format": "object"}},
    {"name": "sheets.read_range", "desc": "Read all cells in a tab", "params": {"filename": "string", "tab": "string"}},
    {"name": "env.inspect", "desc": "Inspect full environment state", "params": {}},
    {"name": "knowledge.query", "desc": "Query task knowledge", "params": {"question": "string"}},
    {"name": "done", "desc": "Signal task completion", "params": {"summary": "string"}},
]


class AgentController:
    def __init__(
        self,
        task: TaskConfig,
        env: MockEnvironment,
        on_step: Optional[Callable[[WSMessage], Awaitable[None]]] = None,
    ):
        self.task = task
        self.env = env
        self.on_step = on_step
        self.trajectory_id = f"traj_{uuid.uuid4().hex[:8]}"
        self.steps: list[StepRecord] = []
        self.branches: list[Branch] = []
        self._checkpoint_counter = 0
        self._branch_counter = 0

    async def run(self, mode: str = "scripted") -> Trajectory:
        if mode == "llm":
            await self._run_llm()
        else:
            await self._run_scripted()
        return Trajectory(
            task_id=self.task.id,
            trajectory_id=self.trajectory_id,
            trajectory=self.steps,
            branches=self.branches,
            metadata={"agent_mode": mode, "total_steps": len(self.steps)},
        )

    # ── Scripted Agent ───────────────────────────────────────

    async def _run_scripted(self):
        scripts = _get_scripted_actions(self.task.id)
        for i, (thought, action, inject_rollback) in enumerate(scripts):
            cp_id = self._next_checkpoint()
            self.env.snapshot(cp_id)

            step = i + 1
            if action.tool == "done":
                result = {"summary": action.params.get("summary", "Task completed")}
                obs = Observation(structured=result, visual=result.get("summary", "Done"))
                rec = StepRecord(step=step, thought=thought, action=action, observation=obs, checkpoint_ref=cp_id, reflect=None)
                self.steps.append(rec)
                await self._emit("step", rec.model_dump())
                break

            result = self.env.execute_tool(action.tool, action.params)
            obs = self.env.make_observation(action.tool, result)

            reflect = None
            if inject_rollback and action.tool in HIGH_RISK_TOOLS:
                reflect = ReflectResult(
                    triggered=True,
                    reason=f"反思检查: {action.tool} 写入 {action.params.get('cell', '')} 的值似乎不正确，邮件原文中 Marketing 的实际支出应为 2900 而非 2600，执行回滚。",
                    decision="rollback",
                    rollback_to=cp_id,
                )
                # Save the wrong branch
                self._branch_counter += 1
                self.branches.append(Branch(
                    from_checkpoint=cp_id,
                    branch_id=f"br_{self._branch_counter}",
                    is_main=False,
                    abandoned_reason="reflect_rollback: wrong_value",
                    steps=[StepRecord(
                        step=step, thought=thought, action=action,
                        observation=obs, checkpoint_ref=cp_id, reflect=reflect,
                    )],
                ))
                # Restore and re-run with correct value
                self.env.restore(cp_id)
                await self._emit("rollback", {"checkpoint": cp_id, "reason": reflect.reason})

                # Corrected action
                corrected = _get_corrected_action(self.task.id, i)
                cp_id2 = self._next_checkpoint()
                self.env.snapshot(cp_id2)
                result2 = self.env.execute_tool(corrected.tool, corrected.params)
                obs2 = self.env.make_observation(corrected.tool, result2)
                rec = StepRecord(step=step, thought=f"(After rollback) {thought}", action=corrected, observation=obs2, checkpoint_ref=cp_id2)
                self.steps.append(rec)
                await self._emit("step", rec.model_dump())
                await asyncio.sleep(0.5)
                continue

            rec = StepRecord(step=step, thought=thought, action=action, observation=obs, checkpoint_ref=cp_id, reflect=reflect)
            self.steps.append(rec)
            await self._emit("step", rec.model_dump())

            if action.tool == "done":
                break
            await asyncio.sleep(0.6)

    # ── LLM Agent ────────────────────────────────────────────

    async def _run_llm(self):
        try:
            from openai import AsyncOpenAI
        except ImportError:
            await self._emit("error", {"message": "openai package not installed"})
            return

        if not config.LLM_API_KEY:
            await self._emit("error", {"message": "LLM_API_KEY not set"})
            return

        client = AsyncOpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL)
        system_prompt = self._build_system_prompt()
        messages = [{"role": "system", "content": system_prompt}]

        for step_num in range(1, config.MAX_STEPS + 1):
            cp_id = self._next_checkpoint()
            self.env.snapshot(cp_id)

            # Get current env state hint
            env_state = self.env.env_inspect()
            messages.append({"role": "user", "content": f"Current environment state:\n{_summarize_env(env_state)}\n\nWhat is your next action? Respond in JSON: {{\"thought\": \"...\", \"action\": {{\"tool\": \"...\", \"params\": {{}}}}}}"})

            try:
                resp = await client.chat.completions.create(
                    model=config.LLM_MODEL,
                    messages=messages,
                    temperature=0.1,
                    response_format={"type": "json_object"},
                )
                content = resp.choices[0].message.content
                messages.append({"role": "assistant", "content": content})
                parsed = json.loads(content)
            except Exception as e:
                await self._emit("error", {"message": f"LLM error: {e}"})
                break

            thought = parsed.get("thought", "")
            action_data = parsed.get("action", {})
            action = Action(tool=action_data.get("tool", ""), params=action_data.get("params", {}))

            if action.tool == "done":
                result = {"summary": action.params.get("summary", "Task completed")}
                obs = self.env.make_observation("done", result)
                rec = StepRecord(step=step_num, thought=thought, action=action, observation=obs, checkpoint_ref=cp_id)
                self.steps.append(rec)
                await self._emit("step", rec.model_dump())
                break

            result = self.env.execute_tool(action.tool, action.params)
            obs = self.env.make_observation(action.tool, result)
            messages.append({"role": "user", "content": f"Observation:\n{obs.visual or json.dumps(obs.structured)}"})

            # Reflect on high-risk actions
            reflect = None
            if action.tool in HIGH_RISK_TOOLS:
                reflect = await self._reflect_llm(client, messages, thought, action, obs)
                if reflect and reflect.decision == "rollback":
                    self._branch_counter += 1
                    self.branches.append(Branch(
                        from_checkpoint=cp_id, branch_id=f"br_{self._branch_counter}",
                        is_main=False, abandoned_reason=f"reflect_rollback: {reflect.reason}",
                        steps=[StepRecord(step=step_num, thought=thought, action=action, observation=obs, checkpoint_ref=cp_id, reflect=reflect)],
                    ))
                    self.env.restore(cp_id)
                    await self._emit("rollback", {"checkpoint": cp_id, "reason": reflect.reason})
                    messages.append({"role": "system", "content": f"Rollback executed. Re-try the action correctly."})
                    continue

            rec = StepRecord(step=step_num, thought=thought, action=action, observation=obs, checkpoint_ref=cp_id, reflect=reflect)
            self.steps.append(rec)
            await self._emit("step", rec.model_dump())

        await self._emit("done", {"total_steps": len(self.steps)})

    async def _reflect_llm(self, client, messages, thought, action, obs) -> Optional[ReflectResult]:
        reflect_prompt = (
            f"Review your last action: tool={action.tool}, params={action.params}.\n"
            f"Your thought was: {thought}\n"
            f"Observation: {obs.visual or str(obs.structured)}\n"
            f"Task instruction: {self.task.instruction}\n\n"
            f"Was this action correct? Respond in JSON: {{\"correct\": bool, \"reason\": \"...\", \"should_rollback\": bool}}"
        )
        try:
            resp = await client.chat.completions.create(
                model=config.LLM_MODEL,
                messages=messages + [{"role": "user", "content": reflect_prompt}],
                temperature=0.0,
                response_format={"type": "json_object"},
            )
            parsed = json.loads(resp.choices[0].message.content)
            if not parsed.get("correct", True) and parsed.get("should_rollback", False):
                return ReflectResult(triggered=True, reason=parsed.get("reason", ""), decision="rollback", rollback_to=None)
        except Exception:
            pass
        return None

    # ── Helpers ──────────────────────────────────────────────

    def _next_checkpoint(self) -> str:
        self._checkpoint_counter += 1
        return f"cp_{self._checkpoint_counter:03d}"

    def _build_system_prompt(self) -> str:
        tools_desc = "\n".join(
            f"  - {t['name']}({', '.join(f'{k}: {v}' for k, v in t['params'].items())}): {t['desc']}"
            for t in TOOL_DEFINITIONS
        )
        knowledge = ""
        if self.task.knowledge_spec and self.task.knowledge_spec.inline:
            knowledge = "\nKnowledge:\n" + "\n".join(f"  - {k}" for k in self.task.knowledge_spec.inline)
        return (
            f"You are an agent that completes tasks by using tools.\n"
            f"Respond in JSON: {{\"thought\": \"...\", \"action\": {{\"tool\": \"...\", \"params\": {{}}}}}}\n\n"
            f"Task: {self.task.instruction}\n"
            f"Environment template: {self.task.environment_spec.template}\n"
            f"{knowledge}\n\n"
            f"Available tools:\n{tools_desc}\n\n"
            f"When done, use the 'done' tool with a summary."
        )

    async def _emit(self, msg_type: str, data):
        if self.on_step:
            msg = WSMessage(type=msg_type, data=data)
            await self.on_step(msg)


def _summarize_env(env_state: dict) -> str:
    parts = []
    for eid, e in env_state.get("emails", {}).items():
        parts.append(f"Email {eid}: from={e.get('from','')}, subject={e.get('subject','')}, read={e.get('read',False)}")
    for fname, tabs in env_state.get("sheets", {}).items():
        for tab, cells in tabs.items():
            filled = {k: v for k, v in cells.items() if v.get("value") is not None}
            parts.append(f"Sheet {fname}/{tab}: {len(filled)} cells filled")
    return "\n".join(parts)


# ── Scripted Actions ─────────────────────────────────────────

def _get_scripted_actions(task_id: str) -> list[tuple[str, Action, bool]]:
    if task_id in ("email-spreadsheet-001", "email-spreadsheet-assertion"):
        return [
            ("先查看收件箱，了解任务要求", Action(tool="gmail.list", params={}), False),
            ("读取邮件内容，确认具体操作指令", Action(tool="gmail.read", params={"msg_id": "msg_001"}), False),
            ("查看 Raw 表中的原始数据", Action(tool="sheets.read_range", params={"filename": "dept_budget_q3.xlsx", "tab": "Raw"}), False),
            ("查看 Summary 表的结构", Action(tool="sheets.read_range", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary"}), False),
            ("将 Engineering 部门名称写入 Summary 表 A2", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A2", "value": "Engineering"}), False),
            ("将 Engineering 实际支出 3200 写入 Summary 表 B2", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B2", "value": 3200}), False),
            ("将 Marketing 部门名称写入 Summary 表 A3", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A3", "value": "Marketing"}), False),
            # 故意写入错误值，触发反思回滚
            ("将 Marketing 实际支出写入 Summary 表 B3（此处故意写错为2600）", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B3", "value": 2600}), True),
            # 回滚后由 _get_corrected_action 提供正确值
            ("Marketing 超预算16%（>10%阈值），将 B3 标黄", Action(tool="sheets.set_format", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B3", "format": {"bg_color": "#FFFF00"}}), False),
            ("将 Sales 部门名称写入 Summary 表 A4", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A4", "value": "Sales"}), False),
            ("将 Sales 实际支出 4100 写入 Summary 表 B4", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B4", "value": 4100}), False),
            ("将 HR 部门名称写入 Summary 表 A5", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "A5", "value": "HR"}), False),
            ("将 HR 实际支出 5600 写入 Summary 表 B5", Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B5", "value": 5600}), False),
            ("HR 超预算12%（>10%阈值），将 B5 标黄", Action(tool="sheets.set_format", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B5", "format": {"bg_color": "#FFFF00"}}), False),
            ("任务完成：已将所有部门实际支出复制到 Summary 表，并标黄超预算部门", Action(tool="done", params={"summary": "已完成：将4个部门的实际支出从 Raw 表复制到 Summary 表，Marketing 和 HR 超预算10%以上已标黄。"}), False),
        ]
    elif task_id == "email-reply-001":
        return [
            ("先查看收件箱", Action(tool="gmail.list", params={}), False),
            ("读取邮件内容", Action(tool="gmail.read", params={"msg_id": "msg_001"}), False),
            ("邮件要求确认收到，任务已完成", Action(tool="done", params={"summary": "已阅读经理的项目状态更新邮件，确认收到。"}), False),
        ]
    return [("该任务暂无预置脚本", Action(tool="done", params={"summary": "无可用脚本"}), False)]


def _get_corrected_action(task_id: str, step_index: int) -> Action:
    corrections = {
        "email-spreadsheet-001": {
            7: Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B3", "value": 2900}),
        },
        "email-spreadsheet-assertion": {
            7: Action(tool="sheets.write_cell", params={"filename": "dept_budget_q3.xlsx", "tab": "Summary", "cell": "B3", "value": 2900}),
        },
    }
    return corrections.get(task_id, {}).get(step_index, Action(tool="done", params={"summary": "corrected"}))
