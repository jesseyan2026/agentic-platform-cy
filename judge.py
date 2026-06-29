from __future__ import annotations
import json
from schemas import (
    TaskConfig, Trajectory, JudgeResult, AssertionResult, SemanticResult,
    JudgePolicy,
)
from environment import MockEnvironment
import config


class JudgeEngine:
    def __init__(self, task: TaskConfig, env: MockEnvironment, trajectory: Trajectory):
        self.task = task
        self.env = env
        self.trajectory = trajectory

    async def judge(self) -> JudgeResult:
        policy = self.task.success_criteria.judge_policy
        if policy == JudgePolicy.STRICT_ASSERTION:
            return await self._judge_assertion_only()
        elif policy == JudgePolicy.LLM_ONLY:
            return await self._judge_llm_only()
        elif policy == JudgePolicy.HYBRID:
            return await self._judge_hybrid()
        elif policy == JudgePolicy.VOTING:
            return await self._judge_voting()
        return JudgeResult(task_id=self.task.id, trajectory_id=self.trajectory.trajectory_id, judge_policy=policy)

    # ── Assertion Only ───────────────────────────────────────

    async def _judge_assertion_only(self) -> JudgeResult:
        results = await self._run_assertions()
        all_pass = all(r.passed for r in results)
        verdict = "PASS" if all_pass else "FAIL"
        return JudgeResult(
            task_id=self.task.id,
            trajectory_id=self.trajectory.trajectory_id,
            verdict=verdict,
            judge_policy="strict_assertion",
            assertion_results=results,
            aggregation="all_pass" if all_pass else "has_failure",
            total_steps=len(self.trajectory.trajectory),
        )

    # ── LLM Only ────────────────────────────────────────────

    async def _judge_llm_only(self) -> JudgeResult:
        results = await self._run_llm_checks()
        thresholds = {sc.aspect: sc.threshold for sc in self.task.success_criteria.semantic_checks}
        all_pass = all(r.score >= thresholds.get(r.aspect, 4.0) for r in results) if results else True
        verdict = "PASS" if all_pass else "FAIL"
        return JudgeResult(
            task_id=self.task.id,
            trajectory_id=self.trajectory.trajectory_id,
            verdict=verdict,
            judge_policy="llm_only",
            semantic_results=results,
            aggregation="all_pass" if all_pass else "has_failure",
            total_steps=len(self.trajectory.trajectory),
        )

    # ── Hybrid ──────────────────────────────────────────────

    async def _judge_hybrid(self) -> JudgeResult:
        assertion_results = await self._run_assertions()
        semantic_results = await self._run_llm_checks()
        all_assertion_pass = all(r.passed for r in assertion_results)
        thresholds = {sc.aspect: sc.threshold for sc in self.task.success_criteria.semantic_checks}
        all_semantic_pass = all(r.score >= thresholds.get(r.aspect, 4.0) for r in semantic_results) if semantic_results else True

        if all_assertion_pass and all_semantic_pass:
            verdict, aggregation = "PASS", "all_pass"
        elif not all_assertion_pass:
            verdict, aggregation = "FAIL", "assertion_failure"
        elif all_assertion_pass and not all_semantic_pass:
            verdict, aggregation = "PARTIAL", "semantic_shortfall"
        else:
            verdict, aggregation = "FAIL", "mixed_failure"

        return JudgeResult(
            task_id=self.task.id,
            trajectory_id=self.trajectory.trajectory_id,
            verdict=verdict,
            judge_policy="hybrid",
            assertion_results=assertion_results,
            semantic_results=semantic_results,
            aggregation=aggregation,
            process_score=self._calc_process_score(),
            total_steps=len(self.trajectory.trajectory),
        )

    # ── Voting ──────────────────────────────────────────────

    async def _judge_voting(self) -> JudgeResult:
        r1 = await self._judge_assertion_only()
        r2 = await self._judge_hybrid()
        votes_pass = sum(1 for r in [r1, r2] if r.verdict == "PASS")
        verdict = "PASS" if votes_pass >= 2 else "FAIL"
        return JudgeResult(
            task_id=self.task.id,
            trajectory_id=self.trajectory.trajectory_id,
            verdict=verdict,
            judge_policy="voting",
            assertion_results=r2.assertion_results,
            semantic_results=r2.semantic_results,
            aggregation=f"voting_{votes_pass}_of_2",
            process_score=r2.process_score,
            total_steps=len(self.trajectory.trajectory),
        )

    # ── Assertion Checkers ──────────────────────────────────

    async def _run_assertions(self) -> list[AssertionResult]:
        results = []
        for crit in self.task.success_criteria.assertions:
            if crit.type == "spreadsheet_cell_match":
                results.append(self._check_cell_match(crit))
            elif crit.type == "spreadsheet_cell_format":
                results.append(self._check_cell_format(crit))
            elif crit.type == "no_unintended_mutations":
                results.append(self._check_no_unintended_mutations(crit))
            else:
                results.append(AssertionResult(criterion=crit.type, target=crit.target, passed=False, detail=f"Unknown criterion type: {crit.type}"))
        return results

    def _check_cell_match(self, crit) -> AssertionResult:
        parts = crit.target.split(":")
        if len(parts) == 3:
            filename, tab, cell = parts
        elif len(parts) == 2:
            filename, tab = parts
            cell = None
        else:
            return AssertionResult(criterion=crit.type, target=crit.target, passed=False, detail="Invalid target format")

        try:
            cell_data = self.env.sheets.get(filename, {}).get(tab, {}).get(cell, {})
            actual = cell_data.get("value") if isinstance(cell_data, dict) else cell_data
            passed = actual == crit.expected
            return AssertionResult(
                criterion=crit.type, target=crit.target, passed=passed,
                detail=f"expected={crit.expected}, actual={actual}",
            )
        except Exception as e:
            return AssertionResult(criterion=crit.type, target=crit.target, passed=False, detail=str(e))

    def _check_cell_format(self, crit) -> AssertionResult:
        parts = crit.target.split(":")
        if len(parts) != 3:
            return AssertionResult(criterion=crit.type, target=crit.target, passed=False, detail="Invalid target format")
        filename, tab, cell = parts
        try:
            cell_data = self.env.sheets.get(filename, {}).get(tab, {}).get(cell, {})
            actual_fmt = cell_data.get("format", {}) if isinstance(cell_data, dict) else {}
            passed = all(actual_fmt.get(k) == v for k, v in (crit.format or {}).items())
            return AssertionResult(
                criterion=crit.type, target=crit.target, passed=passed,
                detail=f"expected_format={crit.format}, actual_format={actual_fmt}",
            )
        except Exception as e:
            return AssertionResult(criterion=crit.type, target=crit.target, passed=False, detail=str(e))

    def _check_no_unintended_mutations(self, crit) -> AssertionResult:
        diff = self.env.get_state_diff()
        exclude = crit.exclude or []
        mutations = []
        for fname, tabs in diff.get("sheets", {}).items():
            for tab, change in tabs.items():
                for cell_ref in set(list(change.get("before", {}).keys()) + list(change.get("after", {}).keys())):
                    target_key = f"{fname}:{tab}:{cell_ref}"
                    if not any(target_key.startswith(ex) for ex in exclude):
                        mutations.append(target_key)
        passed = len(mutations) == 0
        return AssertionResult(
            criterion=crit.type, target=crit.target, passed=passed,
            detail=f"unintended_mutations={mutations}" if mutations else "no unintended mutations",
        )

    # ── LLM Judge ───────────────────────────────────────────

    async def _run_llm_checks(self) -> list[SemanticResult]:
        if not config.LLM_API_KEY:
            return [SemanticResult(aspect=sc.aspect, score=0.0, reason="LLM_API_KEY not configured, skipping semantic check") for sc in self.task.success_criteria.semantic_checks]

        try:
            from openai import AsyncOpenAI
        except ImportError:
            return [SemanticResult(aspect=sc.aspect, score=0.0, reason="openai not installed") for sc in self.task.success_criteria.semantic_checks]

        client = AsyncOpenAI(api_key=config.LLM_API_KEY, base_url=config.LLM_BASE_URL)
        results = []
        for sc in self.task.success_criteria.semantic_checks:
            action_summary = "\n".join(
                f"  Step {s.step}: {s.thought} → {s.action.tool}({s.action.params})"
                for s in self.trajectory.trajectory
            )
            prompt = (
                f"Task instruction: {self.task.instruction}\n\n"
                f"Agent actions:\n{action_summary}\n\n"
                f"Evaluate: {sc.prompt}\n"
                f"Respond in JSON: {{\"score\": 1-5, \"reason\": \"...\"}}"
            )
            try:
                resp = await client.chat.completions.create(
                    model=config.LLM_MODEL,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.0,
                    response_format={"type": "json_object"},
                )
                parsed = json.loads(resp.choices[0].message.content)
                results.append(SemanticResult(aspect=sc.aspect, score=float(parsed.get("score", 0)), reason=parsed.get("reason", "")))
            except Exception as e:
                results.append(SemanticResult(aspect=sc.aspect, score=0.0, reason=f"LLM error: {e}"))
        return results

    # ── Process Score ────────────────────────────────────────

    def _calc_process_score(self) -> float:
        if not self.trajectory.trajectory:
            return 0.0
        rollback_count = sum(1 for s in self.trajectory.trajectory if s.reflect and s.reflect.decision == "rollback")
        total = len(self.trajectory.trajectory)
        efficiency = max(0.0, 1.0 - rollback_count / max(total, 1))
        return round(efficiency, 2)
