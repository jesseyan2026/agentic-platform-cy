from __future__ import annotations
from pydantic import BaseModel, Field
from typing import Optional, Any
from enum import Enum


# ── Task Definition ──────────────────────────────────────────

class JudgePolicy(str, Enum):
    STRICT_ASSERTION = "strict_assertion"
    LLM_ONLY = "llm_only"
    HYBRID = "hybrid"
    VOTING = "voting"


class AssertionCriterion(BaseModel):
    type: str  # spreadsheet_cell_match, spreadsheet_cell_format, no_unintended_mutations
    target: str  # e.g. "dept_budget_q3.xlsx:Summary:B3"
    expected: Optional[Any] = None
    format: Optional[dict] = None
    exclude: Optional[list[str]] = None


class SemanticCheck(BaseModel):
    aspect: str
    prompt: str
    threshold: float = 4.0


class SuccessCriteria(BaseModel):
    judge_policy: JudgePolicy = JudgePolicy.HYBRID
    assertions: list[AssertionCriterion] = []
    semantic_checks: list[SemanticCheck] = []
    voting_config: Optional[dict] = None


class InitStateItem(BaseModel):
    type: str  # "inbox" | "sheets"
    data: dict


class EnvironmentSpec(BaseModel):
    template: str
    runtime: str = "mock"
    init_state: list[InitStateItem] = []


class KnowledgeSpec(BaseModel):
    inline: list[str] = []
    max_retrieval_rounds: int = 3


class TaskConfig(BaseModel):
    id: str
    category: str = "general"
    plugin: str = "office_automation"
    difficulty: int = 1
    estimated_steps: list[int] = [3, 6]
    instruction: str
    environment_spec: EnvironmentSpec
    success_criteria: SuccessCriteria
    knowledge_spec: Optional[KnowledgeSpec] = None


# ── Execution ────────────────────────────────────────────────

class Action(BaseModel):
    tool: str
    params: dict = {}


class Observation(BaseModel):
    structured: Any = None
    visual: Optional[str] = None


class ReflectResult(BaseModel):
    triggered: bool = False
    reason: Optional[str] = None
    decision: str = "continue"  # "continue" | "rollback"
    rollback_to: Optional[str] = None


class StepRecord(BaseModel):
    step: int
    thought: str = ""
    action: Action
    observation: Observation
    checkpoint_ref: str
    reflect: Optional[ReflectResult] = None


class Branch(BaseModel):
    from_checkpoint: str
    branch_id: str
    is_main: bool = True
    abandoned_reason: Optional[str] = None
    steps: list[StepRecord] = []


class Trajectory(BaseModel):
    task_id: str
    trajectory_id: str
    verdict: str = "PENDING"  # PENDING | PASS | FAIL | PARTIAL
    trajectory: list[StepRecord] = []
    branches: list[Branch] = []
    metadata: dict = {}


# ── Judge Result ─────────────────────────────────────────────

class AssertionResult(BaseModel):
    criterion: str
    target: str
    passed: bool
    detail: str = ""


class SemanticResult(BaseModel):
    aspect: str
    score: float
    reason: str = ""


class JudgeResult(BaseModel):
    task_id: str
    trajectory_id: str
    verdict: str = "PENDING"
    judge_policy: str = ""
    assertion_results: list[AssertionResult] = []
    semantic_results: list[SemanticResult] = []
    aggregation: str = ""
    process_score: float = 0.0
    total_steps: int = 0


# ── API Models ───────────────────────────────────────────────

class RunRequest(BaseModel):
    task_id: str
    agent_mode: str = "scripted"  # "llm" | "scripted"


class RunInfo(BaseModel):
    run_id: str
    task_id: str
    status: str  # pending | running | completed | failed
    agent_mode: str = ""
    created_at: str = ""
    step_count: int = 0
    verdict: str = "PENDING"


class WSMessage(BaseModel):
    type: str  # step | reflect | rollback | judge | done | error
    data: Any = None
